"""Test the actual Codex App Server handshake and the isolated status relay."""
import argparse
import base64
import binascii
from contextlib import ExitStack, closing, contextmanager
import hashlib
from http.client import HTTPSConnection
import json
import os
from pathlib import Path
import runpy
import select
import shutil
import signal
import socket
import ssl
import stat
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread, Timer, current_thread, main_thread
import time
from types import SimpleNamespace
from urllib.parse import urlencode, urlsplit
from urllib.request import urlopen
from unittest.mock import patch
import zlib

from codex_binding import (
    API_FIRST_TOOL, AVF_PREVIEW_TOOL, FIXTURE_INPUT_TOOL, FIXTURE_PREVIEW_TOOL, Denied, Identity, MAX_LINE, Registry,
)
from codex_binding_self_test import frame, lifecycle, request
from codex_stdio import CodexStdio, STATUS_TOOL, guest_status_relay, paired_avf_owner_view, paired_owner_view
from owner import Session, workspace_ids


@contextmanager
def child(argv, *, cwd, env=None):
    with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, cwd=cwd, env=env) as process:
        try:
            yield process
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)


def check_installed_provider(executable, root, registry, session):
    # Pass only the documented disposable profile and binary search path to this child.
    profile = root / "isolated-profile"
    profile.mkdir(mode=0o700)
    env = {"PATH": os.environ["PATH"], "CODEX_HOME": str(profile)}
    argv = [executable, "app-server", "--listen", "stdio://",
            "-c", 'cli_auth_credentials_store="file"']
    with child(argv, cwd=root, env=env) as process:
        connection = CodexStdio(process, registry, "fixture-provider",
                                lambda route: session.read_bound_status(route.workspace, route.desktop))
        initialized = connection.initialize()
        assert "parallel_browser" in initialized["userAgent"]
        assert Path(initialized["codexHome"]).resolve() == profile.resolve()
        process.stdin.write(b'{"id":99,"method":"thread/loaded/list","params":{}}\n')
        process.stdin.flush()
        connection.deadline = time.monotonic() + 10
        for _ in range(16):
            response = json.loads(connection.readline(MAX_LINE + 1))
            if response.get("id") == 99:
                assert response["result"]["data"] == []
                break
            assert "id" not in response and isinstance(response.get("method"), str)
        else:
            raise AssertionError("No loaded-thread response from the installed provider")
        try:
            connection.owner_principal(profile)
        except Denied:
            pass
        else:
            raise AssertionError("The empty Codex profile supplied an authenticated owner")
        thread_id = "00000000-0000-4000-8000-000000000001"
        identity = Identity("codex", "fixture-provider", thread_id)
        desktop = session.desktop_ids["alpha"]
        registry.redeem(registry.issue(identity, "alpha", desktop, endpoint="guest-alpha"), identity, "alpha", desktop)
        try:
            connection.pin_loaded_workspace(thread_id=thread_id, workspace="alpha", desktop=desktop, endpoint="guest-alpha")
        except Denied:
            assert not connection.binding.routes and not connection.binding.closed
        else:
            raise AssertionError("App Server pinned a chat missing from its disposable profile")
        registry.revoke("alpha")
        process.stdin.close()
        assert process.wait(timeout=5) == 0
        for _ in range(16):
            if not connection.relay_one():
                break
        else:
            raise AssertionError("Installed provider pipe did not close")
    print("PASS: installed Codex App Server returned zero loaded threads and denied the missing chat and signed-out owner")


def check_status_relay(root, registry, session):
    authority = "fixture-provider"
    for thread_id, lane in (("fixture-a", "alpha"), ("fixture-b", "beta")):
        identity = Identity("codex", authority, thread_id)
        desktop = session.desktop_ids[lane]
        registry.redeem(registry.issue(identity, lane, desktop, endpoint="guest-" + lane), identity, lane, desktop)

    frames = (
        (lifecycle("fixture-a"), None),
        (lifecycle("fixture-b", "turn-b"), None),
        (request(threadId="fixture-b"), False),
        (request(arguments={"workspace": "beta"}), False),
        (request(), {"workspace": "alpha", "state": "idle"}),
        (request(threadId="fixture-b", turnId="turn-b"), {"workspace": "beta", "state": "idle"}),
        (frame("thread/closed", {"threadId": "fixture-a"}), None),
        (lifecycle("fixture-a", "late-alpha"), None),
        (request(turnId="late-alpha", callId="closed-alpha"), False),
        (request(threadId="fixture-b", turnId="turn-b", callId="beta-after-alpha-closed"),
         {"workspace": "beta", "state": "idle"}),
        (request(threadId="fixture-b", turnId="turn-b", callId="revoked"), False),
    )
    program = '''
import json, sys
start = json.loads(sys.stdin.buffer.readline())
assert start['method'] == 'initialize' and start['params']['capabilities']['experimentalApi'] is True
print(json.dumps({'id': start['id'], 'result': {'userAgent': 'fixture'}}), flush=True)
assert json.loads(sys.stdin.buffer.readline()) == {'method': 'initialized'}
for expected, returned, status, ephemeral, detaching in (
    ('fixture-a', 'fixture-b', 'idle', False, False),
    ('fixture-a', 'fixture-a', 'notLoaded', False, False),
    ('fixture-a', 'fixture-a', 'active', False, False),
    ('fixture-a', 'fixture-a', 'idle', True, False),
    ('fixture-a', 'fixture-a', 'idle', False, True),
    ('fixture-a', 'fixture-a', 'idle', False, False),
    ('fixture-b', 'fixture-b', 'idle', False, False),
):
    call = json.loads(sys.stdin.buffer.readline())
    assert call['method'] == 'thread/read' and call['params'] == {'threadId': expected, 'includeTurns': False}
    if detaching:
        print(json.dumps({'method': 'thread/status/changed',
                          'params': {'threadId': expected, 'status': {'type': 'notLoaded'}}}), flush=True)
    thread = {'id': returned, 'status': {'type': status}, 'ephemeral': ephemeral}
    print(json.dumps({'id': call['id'], 'result': {'thread': thread}}), flush=True)
for frame, expected in json.loads(sys.argv[1]):
    print(frame, end='', flush=True)
    if expected is not None:
        response = json.loads(sys.stdin.buffer.readline())
        assert response['id'] == 1
        result = response['result']
        assert result['success'] is (expected is not False)
        if expected is not False:
            assert json.loads(result['contentItems'][0]['text']) == expected
sys.stdout.write('{"incomplete":')
sys.stdout.flush()
'''
    argv = [sys.executable, "-c", program, json.dumps([(frame.decode(), expected) for frame, expected in frames])]
    with child(argv, cwd=root) as process:
        connection = CodexStdio(process, registry, authority,
                                lambda route: session.read_bound_status(route.workspace, route.desktop))
        assert connection.initialize()["userAgent"] == "fixture"
        for endpoint in (None, "guest-beta"):
            try:
                connection.pin_loaded_workspace(thread_id="fixture-a", workspace="alpha",
                                                desktop=session.desktop_ids["alpha"], endpoint=endpoint)
            except Denied:
                assert connection.request_id == 1 and not connection.binding.routes
            else:
                raise AssertionError("Endpoint mismatch admitted to the provider pipe")
        for _ in range(5):
            try:
                connection.pin_loaded_workspace(thread_id="fixture-a", workspace="alpha",
                                                desktop=session.desktop_ids["alpha"], endpoint="guest-alpha")
            except Denied:
                assert not connection.binding.routes and not connection.binding.active
            else:
                raise AssertionError("Pinned a crossed, unloaded, detaching, active, or ephemeral provider chat")
        for thread_id, lane in (("fixture-a", "alpha"), ("fixture-b", "beta")):
            connection.pin_loaded_workspace(thread_id=thread_id, workspace=lane,
                                            desktop=session.desktop_ids[lane], endpoint="guest-" + lane)
        for _ in frames[:-1]:
            assert connection.relay_one()
        registry.revoke("beta")
        identity = Identity("codex", authority, "fixture-b")
        desktop = session.desktop_ids["beta"]
        replacement = registry.issue(identity, "beta", desktop, endpoint="guest-replaced-beta")
        registry.redeem(replacement, identity, "beta", desktop)
        assert connection.relay_one()
        try:
            connection.relay_one()
            raise AssertionError("Partial frame accepted")
        except ValueError:
            assert connection.binding.closed and not connection.binding.active
        assert process.wait(timeout=3) == 0
    print("PASS: private OS pipes pinned two exact idle provider identities and refused crossed, unloaded, detaching, active and ephemeral reads")
    print("PASS: missing and crossed endpoints never reached the provider pipe")
    print("PASS: closed Alpha dispatched no status while Beta continued; a replaced endpoint and partial frames failed closed")


@contextmanager
def headless_chrome(executable, root):
    profile = root / "disposable-browser"
    argv = [str(executable), "--headless=new", "--no-first-run", "--no-default-browser-check",
            "--disable-background-networking", "--disable-sync", "--disable-component-update",
            "--proxy-server=http://127.0.0.1:1", f"--user-data-dir={profile}",
            "--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0", "about:blank"]
    with (root / "headless.log").open("wb") as diagnostics, subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=diagnostics, stderr=diagnostics, start_new_session=True) as browser:
        try:
            port_file = profile / "DevToolsActivePort"
            deadline = time.monotonic() + 7
            while not port_file.is_file():
                assert browser.poll() is None and time.monotonic() < deadline, "Disposable Chrome did not start"
                time.sleep(0.03)
            yield port_file.read_text().splitlines()[0]
        finally:
            try:
                os.killpg(browser.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                browser.wait(timeout=3)
            except subprocess.TimeoutExpired:
                os.killpg(browser.pid, signal.SIGKILL)
                browser.wait(timeout=3)


def fixture_png(width, height, shade, *, compression=6):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", binascii.crc32(kind + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">2I5B", width, height, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress((b"\0" + bytes([shade]) * width) * height, level=compression))
            + chunk(b"IEND", b""))


def check_avf_owner_view(root):
    authority = "owned-avf-provider"
    mapping, db = root / "avf-map.json", root / "avf-routes.sqlite"
    marker = root / "avf-requests-complete"
    threads = {"alpha": "owned-avf-alpha", "beta": "owned-avf-beta"}
    images = {lane: fixture_png(640, 480, shade) for lane, shade in (("alpha", 73), ("beta", 161))}
    digests = {lane: hashlib.sha256(image).hexdigest() for lane, image in images.items()}
    program = """
import base64, hashlib, json, sys
from pathlib import Path
def read():
    return json.loads(sys.stdin.readline())
def reply(value):
    print(json.dumps(value), flush=True)
start = read()
assert start["method"] == "initialize"
reply({"id": start["id"], "result": {"userAgent": "owned AVF fixture"}})
assert read() == {"method": "initialized"}
selected, requests, completion = json.loads(sys.argv[1])
for thread in selected:
    call = read()
    assert call["method"] == "thread/read" and call["params"] == {"threadId": thread, "includeTurns": False}
    record = {"id": thread, "ephemeral": False, "status": {"type": "idle"}}
    reply({"id": call["id"], "result": {"thread": record}})
for payload, expected in requests:
    print(payload, end="", flush=True)
    if expected is not None:
        result = read()["result"]
        assert result["success"] is (expected is not False)
        if isinstance(expected, str):
            image, = result["contentItems"]
            prefix = "data:image/png;base64,"
            assert image["type"] == "inputImage" and image["imageUrl"].startswith(prefix)
            assert hashlib.sha256(base64.b64decode(image["imageUrl"][len(prefix):])).hexdigest() == expected
        elif expected is not False:
            assert json.loads(result["contentItems"][0]["text"]) == expected
Path(completion).touch()
assert not sys.stdin.read()
"""

    def verify_with(selected, wanted, previews):
        marker.unlink(missing_ok=True)
        requests = []
        for lane, thread in threads.items():
            requests.extend([(lifecycle(thread, "avf-turn"), None),
                             (request(threadId=thread, turnId="avf-turn"), wanted.get(lane, False)),
                             (request(threadId=thread, turnId="avf-turn", tool=AVF_PREVIEW_TOOL, callId="frame"),
                              previews.get(lane, False)),
                             (request(threadId=thread, turnId="avf-turn", tool=AVF_PREVIEW_TOOL, callId="frame"), False),
                             (request(threadId=thread, turnId="avf-turn", tool=AVF_PREVIEW_TOOL,
                                      callId="crossed-frame", arguments={"workspace": "other"}), False),
                             (request(threadId=thread, turnId="avf-turn", tool=FIXTURE_INPUT_TOOL,
                                      callId="disabled-input", arguments={"actions": []}), False)])
        args = json.dumps((selected, [(payload.decode(), expected) for payload, expected in requests], str(marker)))
        return child([sys.executable, "-c", program, args], cwd=root)

    def owner_state(view, stage="idle"):
        with urlopen(f"http://127.0.0.1:{view.server_port}/status", timeout=4) as response:
            payload = response.read()
        assert not any(item in payload for item in (authority.encode(), *[item.encode() for item in threads.values()],
                                                      view.session.route_session_id.encode(), b"avf-owner-"))
        state = json.loads(payload)
        assert state["stage"] == stage and not state["binding_verified"]
        return state["provider_status"]

    def wait_for_requests(process):
        cutoff = time.monotonic() + 4
        while not marker.is_file():
            assert process.poll() is None and time.monotonic() < cutoff
            time.sleep(0.01)

    with closing(Registry(db)) as registry:
        with workspace_ids(mapping) as (ids, lease):
            session = Session(root, root / "unused.iso", desktop_ids=ids, workspace_lease=lease)
            for lane, thread in threads.items():
                identity = Identity("codex", authority, thread)
                desktop = ids[lane]
                code = registry.issue(identity, lane, desktop, endpoint=session.bound_endpoint(lane))
                registry.redeem(code, identity, lane, desktop)
                (root / (lane + "-before.png")).write_bytes(images[lane])
            session.worker = SimpleNamespace(poll=lambda: None)
            wanted = {lane: {"workspace": lane, "state": "running"} for lane in threads}
            with verify_with(list(threads.values()), wanted, digests) as process, paired_avf_owner_view(
                    process, authority, session, threads, db, enable_preview=True) as (view, attached):
                wait_for_requests(process)
                assert attached == {"alpha": True, "beta": True}
                assert owner_state(view, "ready") == {"state": "connected", "workspaces": ["alpha", "beta"],
                                                      "recent_status_reads": ["alpha", "beta"]}
                expired = time.time() - 10
                os.utime(root / "beta-before.png", (expired, expired))
                beta = SimpleNamespace(workspace="beta", desktop=ids["beta"], endpoint=session.bound_endpoint("beta"))
                try:
                    session.read_provider_preview(beta)
                except PermissionError:
                    pass
                else:
                    raise AssertionError("Accepted a stale AVF frame")
                registry.revoke("alpha")
                assert owner_state(view, "ready") == {"state": "connected", "workspaces": ["beta"],
                                                      "recent_status_reads": ["beta"]}
                alpha = Identity("codex", authority, threads["alpha"])
                code = registry.issue(alpha, "alpha", ids["alpha"], endpoint="different-owned-endpoint")
                registry.redeem(code, alpha, "alpha", ids["alpha"])
                assert owner_state(view, "ready")["workspaces"] == ["beta"]
            session.worker = None
            assert view.socket.fileno() == -1 and session.worker is None
        with workspace_ids(mapping) as (reopened, lease):
            assert ids == reopened
            session = Session(root, root / "unused.iso", desktop_ids=reopened, workspace_lease=lease)
            idle = {"beta": {"workspace": "beta", "state": "idle"}}
            with verify_with([threads["beta"]], idle, {}) as process, paired_avf_owner_view(
                    process, authority, session, threads, db, enable_preview=True) as (view, attached):
                wait_for_requests(process)
                assert attached == {"alpha": False, "beta": True}
                assert owner_state(view) == {"state": "connected", "workspaces": ["beta"],
                                             "recent_status_reads": ["beta"]}
                process.stdin.close()
                assert process.wait(timeout=3) == 0
                assert owner_state(view) == {"state": "disconnected", "workspaces": [], "recent_status_reads": []}
            assert view.socket.fileno() == -1 and session.worker is None
    print("PASS: the AVF owner view sent separate scoped previews and refused stale, replayed and crossed reads")
    print("PASS: the AVF owner view refused a changed endpoint and kept Beta after restart without reusing its old frame")


def check_guest_status_relay(root, browser_executable=None):
    source = Path(__file__).resolve().parents[1]
    expected = "Owned pairing status"
    authority = "fixture-fusion"
    db, config = root / "fusion.sqlite", root / "guest-config.json"
    owner = runpy.run_path(str(source / "fusion-owner.py"))
    preview_digests = {}
    for lane, shade in (("alpha", 68), ("beta", 172)):
        # A valid, intentionally uncompressed test PNG exceeds a small pipe
        # frame. Each lane has distinct pixels, with no screen capture needed.
        image = fixture_png(320, 216, shade, compression=0)
        assert len(image) > MAX_LINE
        (root / (lane + "-preview")).write_text(base64.b64encode(image).decode("ascii"))
        preview_digests[lane] = hashlib.sha256(image).hexdigest()
    recorder = '''
import json, runpy, select, subprocess, sys, time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen
source, root, cert, key, client_ca, port, tls_port, proof, session_id, lane, overlap, *browser_port = sys.argv[1:]
source, root, proof = Path(source), Path(root), Path(proof)
service = runpy.run_path(str(source / "fusion-guest-status.py"))
worker = runpy.run_path(str(source / "gui-guest.py"), init_globals={"WIDTH": 800, "HEIGHT": 600})
identity = {"workspace": lane, "inventory_id": "vm-" + lane, "endpoint_id": "guest-" + lane,
            "session_id": session_id}
variant = {"alpha": "mixed-a", "beta": "mixed-b"}[lane]
address = f"http://127.0.0.1:{port}/"
typed = None
browser = None
rendered_input = False
if browser_port:
    browser = subprocess.Popen(
        ["node", str(source / "avf-alpha-fixture" / "rendered-lane-self-test.mjs"), browser_port[0],
         worker["fixture_browser_entry"](port, owned=True), worker["MIXED_TEXT"][variant]],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
    )

    def browser_reply():
        if not select.select([browser.stdout], [], [], 5)[0]:
            raise RuntimeError("Rendered fixture did not respond")
        return json.loads(browser.stdout.readline())

    def browser_action(action):
        browser.stdin.write(json.dumps(action).encode() + b"\\n")
        browser.stdin.flush()
        return browser_reply()

    browser_ready = browser_reply()
    (Path(overlap) / (lane + "-browser.json")).write_text(json.dumps(browser_ready))

def dispatch(action):
    global typed, rendered_input
    with ((Path(overlap) if overlap else root) / (lane + "-actions.jsonl")).open("a") as log:
        print(json.dumps(action), file=log)
    if browser is not None:
        rendered_input = True
        if browser_action(action) != {"ok": True}:
            raise RuntimeError("Rendered fixture input was not acknowledged")
        return
    if action["name"] == "type":
        typed = action["value"]
    if action == {"name": "hotkey", "keys": "Ctrl+R"} and typed:
        with urlopen(address + "save", data=urlencode({"description": typed}).encode(), timeout=3):
            pass
        with urlopen(address + "?edit=1", timeout=3):
            pass
def run(actions):
    if overlap:
        stamp = time.time_ns() // 1000
        marks = Path(overlap)
        other = "beta" if lane == "alpha" else "alpha"
        (marks / (lane + ".begin")).write_text(str(time.monotonic_ns()))
        deadline = time.monotonic() + 4
        while not ((marks / (other + ".begin")).is_file() and (marks / "owner-checked").is_file()):
            if time.monotonic() >= deadline:
                raise RuntimeError("Parallel input or owner check did not arrive")
            time.sleep(0.01)
        time.sleep(0.04)
    saved = worker["run_fixture_input"](address + "fixture-api", variant, proof, dispatch, actions)
    if overlap and saved and browser is None:
        # Synthetic input records for the real TLS export path. No X11 input.
        record = runpy.run_path(str(source / "native_input.py"))["record_event"]
        run_id = dict(workspace=variant, run_id=session_id)
        record(proof, run_id, json.dumps(["pointerdown", "primary", "", stamp]))
        record(proof, run_id, json.dumps(["pointerup", "primary", "", stamp + 75]))
        for value in worker["MIXED_TEXT"][variant]:
            if value == ".":
                continue
            stamp += 200
            code = "Space" if value == " " else ("Key" + value.upper())
            record(proof, run_id, json.dumps(["keydown", code, value, stamp]))
            record(proof, run_id, json.dumps(["keyup", code, value, stamp + 100]))
    if overlap and saved:
        (marks / (lane + ".end")).write_text(str(time.monotonic_ns()))
    return saved
def capture():
    if browser is not None:
        return (browser_action({"name":"screenshot"}) if rendered_input else browser_ready)["image"]
    if overlap:
        return (root / (lane + "-preview")).read_text()
    return "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/BgkAAAAASUVORK5CYII="
with urlopen(address + "?edit=1", timeout=3):
    pass
with service["fixture_server"](("127.0.0.1", int(tls_port)), cert, key, client_ca, identity=identity,
                               fixture_port=int(port), api_first=True, proof=proof,
                               run_fixture_input=run, capture_frame=capture, browser_clock=bool(overlap)) as server:
    print(f"https://127.0.0.1:{server.server_port}/v1/fixture/capabilities", flush=True)
    server.serve_forever()
'''
    with ExitStack() as resources:
        browser_port = resources.enter_context(headless_chrome(browser_executable, root)) if browser_executable else None
        registry = resources.enter_context(closing(Registry(db)))
        rows, loopback = [], {}
        guest_processes, guest_commands, fixture_processes = {}, {}, {}
        profiles = {lane: root / (lane + "-data") for lane in ("alpha", "beta")}
        for directory in profiles.values():
            directory.mkdir(mode=0o700)

        def start_fixture(lane, variant, proof, *, directory=None, capture_session=None):
            port_file = proof.with_suffix(".port")
            command = [sys.executable, "-B", str(source / "social-fixture.py"), variant, str(proof)]
            if capture_session is not None:
                command.extend(("--capture-holds", capture_session))
            command.extend(("--workspace-data", str((directory or profiles[lane]).resolve()), "vm-" + lane, "guest-" + lane))
            api = resources.enter_context(child(command, cwd=root))
            resources.callback(api.terminate)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and api.poll() is None:
                if port_file.exists() and (port := port_file.read_text()).isdecimal():
                    fixture_processes[lane] = api
                    return port
                time.sleep(0.02)
            raise AssertionError("Owned fixture API did not publish its port")

        def start_service(command):
            guest = resources.enter_context(child(command, cwd=root))
            resources.callback(guest.terminate)
            assert select.select([guest.stdout], [], [], 5)[0], "Owned guest status service timed out"
            listening = guest.stdout.readline().decode().strip()
            assert listening.startswith("https://127.0.0.1:"), listening
            return guest, urlsplit(listening).port

        recorder_commands = {}
        for i, (lane, variant) in enumerate((("alpha", "mixed-a"), ("beta", "mixed-b")), 11):
            ip = f"192.168.58.{i}"
            key, cert = root / (lane + ".key"), root / (lane + ".pem")
            subprocess.run(["openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048", "-days", "1",
                            "-subj", "/CN=" + expected, "-addext", "subjectAltName=IP:" + ip,
                            "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True, timeout=5)
            client_key, client_cert = root / (lane + "-client.key"), root / (lane + "-client.pem")
            subprocess.run(["openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048", "-days", "1",
                            "-subj", "/CN=owned-" + lane, "-addext", "extendedKeyUsage=clientAuth",
                            "-keyout", str(client_key), "-out", str(client_cert)],
                           check=True, capture_output=True, timeout=5)
            proof = root / lane
            port = start_fixture(lane, variant, proof)
            address = f"http://127.0.0.1:{port}/"
            if lane == "beta":
                with urlopen(address + "fixture-api/task", timeout=3) as response:
                    description = json.load(response)["description"]
                with urlopen(address + "save", data=urlencode({"description": description}).encode(), timeout=3):
                    pass
                with urlopen(address + "?edit=1", timeout=3):
                    pass
            command = [sys.executable, "-B", str(source / "fusion-guest-status.py"), "--workspace", lane,
                       "--inventory-id", "vm-" + lane, "--endpoint-id", "guest-" + lane,
                       "--fixture-port", str(urlsplit(address).port), "--cert", str(cert), "--key", str(key),
                       "--fixture-api-first", "--client-ca", str(client_cert)]
            recorder_commands[lane] = [sys.executable, "-B", "-c", recorder, str(source), str(root), str(cert),
                                       str(key), str(client_cert)]
            if lane == "alpha":
                launch_command = [*recorder_commands[lane], port, "0", str(proof), "disposable-alpha-session", lane, ""]
            else:
                launch_command = [*command, "--port", "0"]
            guest, port = start_service(launch_command)
            guest_processes[lane] = guest
            guest_commands[lane] = [*command, "--port", str(port)]
            loopback[(ip, port)] = lane
            identity = Identity("codex", authority, "fixture-" + lane)
            registry.redeem(registry.issue(identity, lane, "vm-" + lane, endpoint="guest-" + lane),
                            identity, lane, "vm-" + lane)
            rows.append(dict(workspace=lane, inventory_id="vm-" + lane, endpoint_id="guest-" + lane,
                             address=ip, port=port, ca_file=str(cert), client_cert=str(client_cert),
                             client_key=str(client_key),
                             codex_authority=authority, codex_thread_id=identity.session))
        config.write_text(json.dumps(rows))
        attempts = []
        revoke_mid_read = False
        cancellation_entered = None
        cancellation_released = Event()
        cancellation_dials = []
        staged_dials = None
        watch_status_dial = Event()
        status_dial = Event()
        release_status = Event()

        connect = socket.create_connection

        def dial(address, *args, **kwargs):
            if address[0] == "127.0.0.1":
                return connect(address, *args, **kwargs)
            lane = loopback[address]
            if staged_dials is not None:
                staged_dials.append(lane)
            if watch_status_dial.is_set() and not status_dial.is_set():
                status_dial.set()
                assert release_status.wait(4), "Owner status read was not released"
            if cancellation_entered is not None:
                cancellation_dials.append(lane)
                if lane == "alpha":
                    cancellation_entered.touch()
                    assert cancellation_released.wait(5), "Beta was held behind Alpha"
                else:
                    cancellation_released.set()
            connection = connect(("127.0.0.1", address[1]), *args, **kwargs)
            if current_thread() is main_thread():
                attempts.append(lane)
                if revoke_mid_read and lane == "alpha":
                    registry.revoke("alpha")
            return connection

        peer = '''
import base64, hashlib, json, sys, time
from pathlib import Path
def read():
    return json.loads(sys.stdin.readline())
def write(value):
    print(json.dumps(value), flush=True)
start = read()
assert start["method"] == "initialize"
write({"id": start["id"], "result": {"userAgent": "owned fixture peer"}})
assert read() == {"method": "initialized"}
loads, batches, exit_after, gate, completed = json.loads(sys.argv[1])
for lane in loads:
    call = read()
    expected = "fixture-" + lane
    assert call["method"] == "thread/read" and call["params"]["threadId"] == expected
    record = {"id": expected, "status": {"type": "idle"}, "ephemeral": False}
    write({"id": call["id"], "result": {"thread": record}})
for batch in batches:
    expected_replies = {}
    for payload, expected in batch:
        if payload == "wait-for-alpha":
            deadline = time.monotonic() + 5
            while not Path(gate).is_file():
                assert time.monotonic() < deadline
                time.sleep(0.01)
            continue
        print(payload, end="", flush=True)
        if expected is not None:
            expected_replies[json.loads(payload)["id"]] = expected
    while expected_replies:
        message = read()
        expected = expected_replies.pop(message["id"])
        reply = message["result"]
        assert reply["success"] is (expected is not False)
        if isinstance(expected, dict) and ("preview_sha256" in expected or expected.get("preview") is True):
            image, = reply["contentItems"]
            assert image["type"] == "inputImage"
            prefix = "data:image/png;base64,"
            assert image["imageUrl"].startswith(prefix)
            if expected["large_preview"]:
                assert len(image["imageUrl"]) > 65_536
            actual = base64.b64decode(image["imageUrl"][len(prefix):], validate=True)
            assert actual.startswith(bytes.fromhex("89504e470d0a1a0a"))
            if "preview_sha256" in expected:
                assert hashlib.sha256(actual).hexdigest() == expected["preview_sha256"]
                # Echo the verified image as the installed protocol permits.
                write({"method": "item/completed", "params": {"threadId": expected["thread"],
                       "turnId": expected["turn"], "item": {"id": "preview", "namespace": "parallel_browser",
                       "type": "dynamicToolCall", "tool": "workspace_fixture_preview", "arguments": {},
                       "status": "completed", "success": True, "durationMs": 5, "contentItems": [image]}}})
        elif expected is not False:
            assert json.loads(reply["contentItems"][0]["text"]) == expected
if completed:
    Path(completed).touch()
if not exit_after:
    assert not sys.stdin.read()
'''
        def launch(loads, frames):
            return launch_batches(loads, [[item] for item in frames])

        def launch_batches(loads, batches, *, exit_after=False, gate=None, completed=None):
            encoded_batches = [[(value.decode(), reply) for value, reply in batch] for batch in batches]
            payload = json.dumps((loads, encoded_batches, exit_after, str(gate) if gate else None,
                                  str(completed) if completed else None))
            return child([sys.executable, "-c", peer, payload], cwd=root)

        alpha = dict(workspace="alpha", state="available", fixture_readback_verified=False)
        beta = dict(workspace="beta", state="available", fixture_readback_verified=True)
        opens = [
            (lifecycle("fixture-alpha", "a"), None),
            (lifecycle("fixture-beta", "b"), None),
            (request(threadId="fixture-beta", turnId="a"), False),
            (request(threadId="fixture-alpha", turnId="a", arguments={"workspace": "beta"}), False),
            (request(threadId="fixture-alpha", turnId="a"), alpha),
            (request(threadId="fixture-alpha", turnId="a"), False),
            (request(threadId="fixture-beta", turnId="b"), beta),
        ]
        api_actions = [
            (request(tool=API_FIRST_TOOL, threadId="fixture-alpha", turnId="b", callId="wrong-api-turn"), False),
            (request(tool=API_FIRST_TOOL, threadId="fixture-alpha", turnId="a", callId="api-alpha"),
             {"workspace": "alpha", "api_state": "gui_only"}),
            (request(tool=API_FIRST_TOOL, threadId="fixture-alpha", turnId="a", callId="api-alpha"), False),
            (request(tool=API_FIRST_TOOL, threadId="fixture-alpha", turnId="a", callId="api-alpha-again"), False),
            (request(tool=API_FIRST_TOOL, threadId="fixture-beta", turnId="b", callId="api-beta"),
             {"workspace": "beta", "api_state": "saved"}),
        ]
        text = runpy.run_path(str(source / "gui-guest.py"))["MIXED_TEXT"]["mixed-a"]
        gesture = [{"name": "click", "x": 12, "y": 34}, {"name": "type", "value": text},
                   {"name": "click", "x": 54, "y": 32}, {"name": "hotkey", "keys": "Ctrl+R"}]
        input_actions = [
            (request(tool=FIXTURE_INPUT_TOOL, threadId="fixture-beta", turnId="b", callId="saved-beta",
                     arguments={"actions": gesture}), False),
            (request(tool=FIXTURE_INPUT_TOOL, threadId="fixture-alpha", turnId="b", callId="crossed-turn",
                     arguments={"actions": gesture}), False),
            (request(tool=FIXTURE_INPUT_TOOL, threadId="fixture-alpha", turnId="a", callId="input-alpha",
                     arguments={"actions": gesture, "workspace": "beta"}), False),
            (request(tool=FIXTURE_INPUT_TOOL, threadId="fixture-alpha", turnId="a", callId="input-before-preview",
                     arguments={"actions": gesture}), False),
            (request(tool=FIXTURE_PREVIEW_TOOL, threadId="fixture-alpha", turnId="a", callId="input-preview"),
             {"preview": True, "large_preview": False, "thread": "fixture-alpha", "turn": "a"}),
            (request(tool=FIXTURE_INPUT_TOOL, threadId="fixture-alpha", turnId="a", callId="input-alpha",
                     arguments={"actions": gesture}), {"workspace": "alpha", "api_state": "gui_saved"}),
            (request(tool=FIXTURE_INPUT_TOOL, threadId="fixture-alpha", turnId="a", callId="input-alpha-again",
                     arguments={"actions": gesture}), False),
        ]
        revoke_actions = [
            (request(tool=API_FIRST_TOOL, threadId="fixture-alpha", turnId="a", callId="in-flight"), False),
            (request(threadId="fixture-alpha", turnId="a", callId="revoked"), False),
            (request(threadId="fixture-beta", turnId="b", callId="beta-after-revoke"), beta),
        ]
        viewer = resources.enter_context(owner["HTTPServer"](("127.0.0.1", 0), owner["Handler"]))
        server_thread = Thread(target=viewer.serve_forever, kwargs={"poll_interval": 0.05})
        server_thread.start()
        resources.callback(server_thread.join)
        resources.callback(viewer.shutdown)

        def owner_status():
            with urlopen(f"http://127.0.0.1:{viewer.server_port}/status", timeout=6) as response:
                body = response.read().decode()
            assert not any(marker in body for marker in ("vm-alpha", "guest-beta", "fixture-fusion", "fixture-beta"))
            status = json.loads(body)
            assert status["input_endpoint_verified"] is status["launch_authorized"] is status["ready"] is False
            return status

        def get(server, path):
            with urlopen(f"http://127.0.0.1:{server.server_port}/{path}", timeout=5) as response:
                return json.load(response)

        def lanes_shown():
            return set(owner_status()["recent_provider_reads"])

        def api_shown():
            return {lane: attempt["state"] for lane, attempt in owner_status()["recent_api_attempts"].items()}

        with patch.object(socket, "create_connection", dial):
            row = rows[0]
            context = ssl.create_default_context(cafile=row["ca_file"])
            with closing(HTTPSConnection(row["address"], row["port"], context=context, timeout=3)) as client:
                try:
                    client.request("GET", "/v1/fixture/capabilities")
                    client.getresponse()
                except ssl.SSLError:
                    pass
                else:
                    raise AssertionError("API-enabled guest status accepted a caller without its client certificate")
            context.load_cert_chain(row["client_cert"], row["client_key"])
            hold_path = "/v1/fixture/input-evidence"
            hold_challenge = "a" * 32
            holds_url = hold_path + "?challenge=" + hold_challenge
            with closing(HTTPSConnection(row["address"], row["port"], context=context, timeout=3)) as client:
                client.request("GET", holds_url)
                assert client.getresponse().status == 403
            with closing(HTTPSConnection(row["address"], row["port"], context=context, timeout=3)) as client:
                body = json.dumps({"session_id": "prior-guest-session"})
                client.request("POST", "/v1/fixture/api-first", body, {"Content-Type": "application/json"})
                assert client.getresponse().status == 409
            attempts.clear()
            with launch(["alpha", "beta"], opens + api_actions + input_actions + revoke_actions) as process, guest_status_relay(
                    process, authority, config, db, enable_fixture_api=True, enable_fixture_input=True) as (relay, pinned):
                assert pinned == {"alpha": True, "beta": True}
                viewer.snapshot = owner["guest_status_snapshot"](config, db, relay=relay)
                for _ in opens[:4]:
                    assert relay.relay_one(timeout=4)
                assert lanes_shown() == set()
                for _ in opens[4:]:
                    assert relay.relay_one(timeout=4)
                assert attempts == ["alpha", "beta"]
                assert lanes_shown() == {"alpha", "beta"}
                for _ in api_actions:
                    assert relay.relay_one(timeout=8)
                assert attempts == ["alpha", "beta", "alpha", "alpha", "alpha", "alpha", "beta", "beta"]
                assert not (root / "alpha").exists() and (root / "beta").is_file()
                assert api_shown() == {"alpha": "gui_only", "beta": "saved"}
                preview = owner_status()["previews"]
                assert set(preview) == {"alpha"} and preview["alpha"]["provenance"] == "owned_fixture_preview"
                beta_before = (root / "beta").read_bytes()
                log_path = root / "alpha-actions.jsonl"
                for _ in input_actions[:4]:
                    assert relay.relay_one(timeout=8)
                assert len(attempts) == 8 and not log_path.exists()
                current_grant = relay.binding._input_grants["fixture-alpha"]
                session, grant = current_grant.session, current_grant.token
                for attempt_session, attempt_grant in (("stale", grant), (session, "0" * 64), (session, grant)):
                    with closing(HTTPSConnection(row["address"], row["port"], context=context, timeout=3)) as client:
                        body = json.dumps({"session_id": attempt_session, "input_grant": attempt_grant,
                                           "actions": gesture})
                        client.request("POST", "/v1/fixture/input", body, {"Content-Type": "application/json"})
                        assert client.getresponse().status == 409
                assert not log_path.exists()
                for attempt_session, attempt_grant in (("stale", grant), (session, "0" * 64)):
                    with closing(HTTPSConnection(row["address"], row["port"], context=context, timeout=3)) as client:
                        body = json.dumps({"session_id": attempt_session, "input_grant": attempt_grant,
                                           "challenge": hold_challenge})
                        client.request("POST", "/v1/fixture/input-preview", body, {"Content-Type": "application/json"})
                        assert client.getresponse().status == 409
                assert relay.relay_one(timeout=8)
                with closing(HTTPSConnection(row["address"], row["port"], context=context, timeout=3)) as client:
                    body = json.dumps({"session_id": session, "input_grant": grant, "challenge": hold_challenge})
                    client.request("POST", "/v1/fixture/input-preview", body, {"Content-Type": "application/json"})
                    assert client.getresponse().status == 409
                for _ in input_actions[5:]:
                    assert relay.relay_one(timeout=15)
                assert [json.loads(line) for line in log_path.read_text().splitlines()] == gesture
                assert (root / "alpha").read_text() == "saved-and-reopened: " + text
                assert (root / "beta").read_bytes() == beta_before
                with closing(HTTPSConnection(row["address"], row["port"], context=context, timeout=3)) as client:
                    body = json.dumps({"session_id": session, "input_grant": grant, "actions": gesture})
                    client.request("POST", "/v1/fixture/input", body, {"Content-Type": "application/json"})
                    assert client.getresponse().status == 409
                assert [json.loads(line) for line in log_path.read_text().splitlines()] == gesture
                assert api_shown() == {"alpha": "gui_saved", "beta": "saved"}
                assert "guest_input_holds" not in owner_status()["recent_api_attempts"]["alpha"]
                monotonic_ns = time.monotonic_ns
                with patch.object(time, "monotonic_ns", lambda: monotonic_ns() + 11_000_000_000):
                    assert lanes_shown() == set()
                guest_processes["beta"].terminate()
                guest_processes["beta"].wait(timeout=4)
                restarted_beta = resources.enter_context(child(guest_commands["beta"], cwd=root))
                resources.callback(restarted_beta.terminate)
                assert select.select([restarted_beta.stdout], [], [], 5)[0]
                assert restarted_beta.stdout.readline().startswith(b"https://127.0.0.1:")
                assert lanes_shown() == {"alpha"}
                assert api_shown() == {"alpha": "gui_saved"}
                stored = profiles["alpha"] / "fixture-profile.json"
                alpha_before = stored.read_bytes()
                for process_to_restart in (guest_processes["alpha"], fixture_processes["alpha"]):
                    process_to_restart.terminate()
                    process_to_restart.wait(timeout=4)
                reopened_proof = root / "alpha-reopened"
                reopened_port = start_fixture("alpha", "mixed-a", reopened_proof)
                restarted_session = "restarted-alpha-session"
                _, actual_port = start_service([*recorder_commands["alpha"], reopened_port, str(row["port"]),
                                                str(reopened_proof), restarted_session, "alpha", ""])
                assert actual_port == row["port"] and stored.read_bytes() == alpha_before
                assert reopened_proof.read_text() == "saved-and-reopened: " + text
                status = owner_status()
                assert status["saved_pairings"] == {"alpha": "matched", "beta": "matched"}
                assert set(status["fixture_status"]) == {"alpha", "beta"}
                assert all(item["readback_verified"] for item in status["fixture_status"].values())
                assert not status["recent_api_attempts"] and not status["recent_provider_reads"]
                for token_session in (session, restarted_session):
                    with closing(HTTPSConnection(row["address"], row["port"], context=context, timeout=3)) as client:
                        body = json.dumps({"session_id": token_session, "input_grant": grant, "actions": gesture})
                        client.request("POST", "/v1/fixture/input", body, {"Content-Type": "application/json"})
                        assert client.getresponse().status == 409
                with closing(HTTPSConnection(row["address"], row["port"], context=context, timeout=3)) as client:
                    body = json.dumps({"session_id": restarted_session})
                    client.request("POST", "/v1/fixture/api-first", body, {"Content-Type": "application/json"})
                    reply = client.getresponse()
                    persisted = json.loads(reply.read())
                    assert reply.status == 200 and persisted["api_state"] == "saved" and "input_grant" not in persisted
                assert [json.loads(line) for line in log_path.read_text().splitlines()] == gesture
                assert (root / "beta").read_bytes() == beta_before and stored.read_bytes() == alpha_before
                revoke_mid_read = True
                for _ in revoke_actions[:2]:
                    assert relay.relay_one(timeout=4)
                assert lanes_shown() == set()
                assert api_shown() == {}
                identity = Identity("codex", authority, "fixture-alpha")
                code = registry.issue(identity, "alpha", "vm-alpha", endpoint="guest-alpha")
                registry.redeem(code, identity, "alpha", "vm-alpha")
                assert lanes_shown() == set()
                registry.revoke("alpha")
                assert relay.relay_one(timeout=4)
                assert lanes_shown() == {"beta"}
                process.stdin.close()
                assert process.wait(timeout=4) == 0
                assert lanes_shown() == set()
                assert not relay.relay_one(timeout=4) and process.wait(timeout=4) == 0
            reopened = [
                (lifecycle("fixture-alpha", "late-a"), None),
                (lifecycle("fixture-beta", "reopened-b"), None),
                (request(threadId="fixture-alpha", turnId="late-a"), False),
                (request(threadId="fixture-beta", turnId="reopened-b"), beta),
            ]
            with launch(["beta"], reopened) as process, guest_status_relay(process, authority, config, db) as (relay, pinned):
                assert pinned == {"alpha": False, "beta": True}
                viewer.snapshot = owner["guest_status_snapshot"](config, db, relay=relay)
                assert lanes_shown() == set()
                for _ in reopened:
                    assert relay.relay_one(timeout=4)
                assert lanes_shown() == {"beta"}
                process.stdin.close()
                assert not relay.relay_one(timeout=4) and process.wait(timeout=4) == 0
                assert lanes_shown() == set()
            assert attempts[-3:] == ["alpha", "beta", "beta"] and len(attempts) == 26, attempts
            revoke_mid_read = False
            identity = Identity("codex", authority, "fixture-alpha")
            registry.redeem(registry.issue(identity, "alpha", "vm-alpha", endpoint="guest-alpha"),
                            identity, "alpha", "vm-alpha")
            alpha_only = root / "alpha-only.json"
            alpha_only.write_text(json.dumps([rows[0]]))
            staged_dials = []
            staged_requests = [
                (lifecycle("fixture-alpha", "first-guest"), None),
                (lifecycle("fixture-beta", "wrong-guest"), None),
                (request(threadId="fixture-beta", turnId="wrong-guest", callId="unconfigured"), False),
                (request(threadId="fixture-alpha", turnId="first-guest", callId="alpha-read"),
                 {"workspace": "alpha", "state": "available", "fixture_readback_verified": True}),
            ]
            staged_reads_done = root / "first-guest-reads"
            with launch_batches(["alpha"], [[item] for item in staged_requests], completed=staged_reads_done) as process:
                with paired_owner_view(process, authority, alpha_only, db) as (first_view, pinned):
                    assert pinned == {"alpha": True}
                    cutoff = time.monotonic() + 4
                    while not staged_reads_done.is_file():
                        assert process.poll() is None and time.monotonic() < cutoff
                        time.sleep(0.01)
                    status = get(first_view, "status")
                    assert status["workspaces"] == {"alpha": "verified", "beta": "unconfigured"}
                    assert status["saved_pairings"] == {"alpha": "matched", "beta": "unconfigured"}
                    assert set(status["recent_provider_reads"]) == set(status["previews"]) == {"alpha"}
                    activity = get(first_view, "controller-activity")
                    assert activity["loaded_workspaces"] == ["alpha"] and activity["verified_overlap_us"] is None
                    assert not status["ready"] and not status["launch_authorized"]
                    rejected_capture = root / "single-guest-capture.json"
                    try:
                        first_view.capture_input_evidence(rejected_capture)
                    except ValueError:
                        assert not rejected_capture.exists()
                    else:
                        raise AssertionError("The first guest was accepted as a paired evidence run")
                    process.stdin.close()
                    assert process.wait(timeout=3) == 0
            assert staged_dials and set(staged_dials) == {"alpha"}
            staged_dials = None
            parallel = root / "parallel"
            parallel.mkdir(mode=0o700)
            texts = runpy.run_path(str(source / "gui-guest.py"))["MIXED_TEXT"]
            paired_actions = {}
            sessions = {"alpha": "a" * 32, "beta": "b" * 32}
            clock_peer = """
import assert from 'node:assert/strict';
const base = new URL(process.argv[1]);
const fetchLocal = fetch;
const page = await fetchLocal(base).then(response => response.text());
assert.match(page, /src=".fixture-clock.js"/);
const source = await fetchLocal(new URL('/fixture-clock.js', base)).then(response => response.text());
globalThis.fetch = (path, ...options) => fetchLocal(new URL(path, base), ...options);
console.log('clock script loaded');
await eval(source);
"""
            for row, variant in zip(rows, ("mixed-a", "mixed-b"), strict=True):
                lane = row["workspace"]
                data = parallel / (lane + "-data")
                data.mkdir(mode=0o700)
                renewed_proof = parallel / lane
                port = start_fixture(lane, variant, renewed_proof, directory=data, capture_session=sessions[lane])
                if browser_port is None:
                    browser_peer = resources.enter_context(child(
                        ["node", "--input-type=module", "-e", clock_peer, f"http://127.0.0.1:{port}/"], cwd=root))
                    resources.callback(browser_peer.terminate)
                    assert select.select([browser_peer.stdout], [], [], 5)[0]
                    assert browser_peer.stdout.readline().strip() == b"clock script loaded"
                _, status_port = start_service([*recorder_commands[lane], port, "0", str(renewed_proof),
                                                sessions[lane], lane, str(parallel),
                                                *([browser_port] if browser_port is not None else [])])
                row["port"] = status_port
                loopback[(row["address"], status_port)] = lane
                if browser_port is None:
                    paired_actions[lane] = [dict(action, value=texts[variant]) if action["name"] == "type"
                                             else action for action in gesture]
                else:
                    browser_ready = json.loads((parallel / (lane + "-browser.json")).read_text())
                    pixels = base64.b64decode(browser_ready["image"], validate=True)
                    assert pixels.startswith(b"\x89PNG\r\n\x1a\n")
                    preview_digests[lane] = hashlib.sha256(pixels).hexdigest()
                    paired_actions[lane] = [{"name": "click", **browser_ready["field"]},
                                            {"name": "hotkey", "keys": "Ctrl+A"},
                                            {"name": "type", "value": texts[variant]},
                                            {"name": "click", **browser_ready["save"]}]
            assert preview_digests["alpha"] != preview_digests["beta"]
            config.write_text(json.dumps(rows))
            alpha_loaded = {"workspace": "alpha", "state": "available", "fixture_readback_verified": True}
            bursts = [
                [(request(20, threadId="fixture-alpha", turnId="parallel-a"), False)],
                [(lifecycle("fixture-alpha", "parallel-a"), None), (lifecycle("fixture-beta", "parallel-b"), None)],
                [(request(26, tool=FIXTURE_PREVIEW_TOOL, threadId="fixture-alpha", turnId="parallel-a",
                          callId="before-api"), False)],
                [(request(21, tool=API_FIRST_TOOL, threadId="fixture-alpha", turnId="parallel-a", callId="api"),
                  {"workspace": "alpha", "api_state": "gui_only"}),
                 (request(22, tool=API_FIRST_TOOL, threadId="fixture-beta", turnId="parallel-b", callId="api"),
                  {"workspace": "beta", "api_state": "gui_only"})],
                [(request(27, tool=FIXTURE_PREVIEW_TOOL, threadId="fixture-alpha", turnId="parallel-b",
                          callId="wrong-preview-turn"), False),
                 (request(28, tool=FIXTURE_PREVIEW_TOOL, threadId="fixture-alpha", turnId="parallel-a",
                          callId="crossed-preview", arguments={"workspace": "beta"}), False),
                 *[(request(rpc, tool=FIXTURE_PREVIEW_TOOL, threadId="fixture-" + lane, turnId=turn,
                            callId="preview"), {"preview_sha256": preview_digests[lane],
                                                "large_preview": browser_port is None,
                                                "thread": "fixture-" + lane, "turn": turn})
                   for rpc, lane, turn in ((29, "alpha", "parallel-a"), (30, "beta", "parallel-b"))],
                 (request(34, tool=FIXTURE_PREVIEW_TOOL, threadId="fixture-alpha", turnId="parallel-a",
                          callId="replayed-preview"), False)],
                [(request(23, tool=FIXTURE_INPUT_TOOL, threadId="fixture-alpha", turnId="parallel-a", callId="input",
                          arguments={"actions": paired_actions["alpha"]}), {"workspace": "alpha", "api_state": "gui_saved"}),
                 (request(24, threadId="fixture-alpha", turnId="parallel-a", callId="read-behind-input"), alpha_loaded),
                 (request(25, tool=FIXTURE_INPUT_TOOL, threadId="fixture-beta", turnId="parallel-b", callId="input",
                          arguments={"actions": paired_actions["beta"]}), {"workspace": "beta", "api_state": "gui_saved"})],
            ]
            replies_saved = parallel / "provider-replies"
            capture_path = parallel / "paired-input.json"

            def wait_for_files(*paths):
                cutoff = time.monotonic() + 5
                while not all(path.is_file() for path in paths):
                    assert time.monotonic() < cutoff, f"Expected fixture markers: {paths}"
                    time.sleep(0.01)

            def wait_for_state(server, expected):
                cutoff = time.monotonic() + 3
                snapshot = get(server, "controller-activity")
                while snapshot["provider_state"] != expected:
                    assert time.monotonic() < cutoff, snapshot
                    time.sleep(0.01)
                    snapshot = get(server, "controller-activity")
                return snapshot

            with launch_batches(["alpha", "beta"], bursts, completed=replies_saved) as process, paired_owner_view(
                    process, authority, config, db, receipt_bundle=capture_path,
                    enable_fixture_api=True, enable_fixture_input=True) as (paired_view, pinned):
                assert pinned == {"alpha": True, "beta": True}
                assert paired_view.server_address[0] == "127.0.0.1"
                with urlopen(f"http://127.0.0.1:{paired_view.server_port}", timeout=5) as response:
                    assert b'id="controller-activity"' in response.read()

                status = []
                def read_status():
                    status.append(get(paired_view, "status"))

                status_reader = Thread(target=read_status)
                try:
                    wait_for_files(parallel / "alpha.begin", parallel / "beta.begin")
                    watch_status_dial.set()
                    status_reader.start()
                    assert status_dial.wait(3), "Owner status did not start its independent guest read"
                    active = get(paired_view, "controller-activity")
                    assert set(active) == {"source", "in_flight", "verified_overlap_us", "observed_at_ms",
                                           "provider_state", "loaded_workspaces"}
                    assert active["source"] == "controller_input_requests" and active["provider_state"] == "connected"
                    assert active["loaded_workspaces"] == ["alpha", "beta"]
                    assert active["in_flight"] == ["alpha", "beta"] and active["verified_overlap_us"] is None
                    assert status_reader.is_alive() and not status
                finally:
                    release_status.set()
                    (parallel / "owner-checked").touch()
                    if status_reader.ident is not None:
                        status_reader.join(timeout=5)
                assert len(status) == 1 and status[0]["input_endpoint_verified"] is False
                wait_for_files(replies_saved)
                verified = get(paired_view, "controller-activity")
                controller_overlap = verified["verified_overlap_us"]
                assert verified["in_flight"] == [] and type(controller_overlap) is int and controller_overlap >= 20_000
                assert paired_view.capture_input_evidence(capture_path) == capture_path
                raw_file = capture_path.read_bytes()
                assert stat.S_IMODE(capture_path.stat().st_mode) == 0o600
                emitted = json.loads(raw_file)
                assert set(emitted["workspaces"]) == {"alpha", "beta"}
                assert all(identifier not in raw_file for identifier in (b"fixture-alpha", b"guest-beta", b"input_grant"))
                try:
                    paired_view.capture_input_evidence(capture_path)
                except FileExistsError:
                    assert capture_path.read_bytes() == raw_file
                else:
                    raise AssertionError("A private receipt was overwritten")
                saved = get(paired_view, "status")
                assert "chromium_epoch_us" not in json.dumps(saved)
                assert saved["readiness"]["provenance"] == "paired_browser_input_capture"
                assert saved["readiness"]["live_acceptance_verified"] is False
                expired_view_output = parallel / "after-status-expiry.json"
                monotonic_ns = time.monotonic_ns
                with patch.object(time, "monotonic_ns", lambda: monotonic_ns() + 11_000_000_000):
                    assert not get(paired_view, "status")["recent_api_attempts"]
                    assert paired_view.capture_input_evidence(expired_view_output) == expired_view_output
                assert expired_view_output.read_bytes() == raw_file
                for row, variant in zip(rows, ("mixed-a", "mixed-b"), strict=True):
                    lane = row["workspace"]
                    receipt_summary = saved["recent_api_attempts"][lane]
                    counts = receipt_summary["guest_input_holds"]
                    assert counts == {"pointer": 1 if browser_port is None else 2, "keyboard": len(texts[variant]) - 1}
                    assert receipt_summary["guest_browser_clock_sampled"] is True
                    trust = ssl.create_default_context(cafile=row["ca_file"])
                    trust.load_cert_chain(row["client_cert"], row["client_key"])
                    with closing(HTTPSConnection(row["address"], row["port"], context=trust, timeout=3)) as client:
                        client.request("GET", holds_url)
                        response = client.getresponse()
                        receipt = json.loads(response.read())
                        assert response.status == 200 and receipt["challenge"] == hold_challenge
                        assert receipt["workspace"] == lane and receipt["session_id"] == sessions[lane]
                        assert receipt["browser_holds"]["workspace"] == variant
                alpha = rows[0]
                trace = parallel / "alpha.native-events"
                correct_trace = trace.read_bytes()
                try:
                    trace.write_bytes(correct_trace.replace(b'"mixed-a"', b'"mixed-b"', 1))
                    with closing(HTTPSConnection(alpha["address"], alpha["port"], context=context, timeout=3)) as client:
                        client.request("GET", holds_url)
                        assert client.getresponse().status == 503
                finally:
                    trace.write_bytes(correct_trace)
                with closing(Registry(db)) as monitor_registry:
                    monitor_registry.revoke("alpha")
                    try:
                        revoked = get(paired_view, "controller-activity")
                        assert revoked["loaded_workspaces"] == ["beta"] and revoked["verified_overlap_us"] is None
                        assert set(get(paired_view, "status")["recent_api_attempts"]) == {"beta"}
                        wrong = parallel / "revoked-capture.json"
                        try:
                            paired_view.capture_input_evidence(wrong)
                        except ValueError:
                            assert not wrong.exists()
                        else:
                            raise AssertionError("Exported a revoked workspace")
                    finally:
                        monitor_registry.redeem(
                            monitor_registry.issue(identity, "alpha", "vm-alpha", endpoint="guest-alpha"),
                            identity, "alpha", "vm-alpha")
                renewed = get(paired_view, "controller-activity")
                assert renewed["loaded_workspaces"] == ["beta"] and renewed["verified_overlap_us"] is None
                process.stdin.close()
                assert process.wait(timeout=3) == 0
                inactive = wait_for_state(paired_view, "disconnected")
                assert inactive["in_flight"] == inactive["loaded_workspaces"] == [] and inactive["verified_overlap_us"] is None
                assert get(paired_view, "status")["launch_authorized"] is False
            assert paired_view.socket.fileno() == -1
            assert capture_path.read_bytes() == raw_file
            with child([sys.executable, "-B", str(source / "fusion-owner.py"),
                        "--receipt-bundle", str(capture_path)], cwd=root) as reopened:
                try:
                    assert select.select([reopened.stdout], [], [], 5)[0]
                    view_url = reopened.stdout.readline().decode().strip()
                    assert view_url.startswith("http://127.0.0.1:")
                    with urlopen(view_url + "status", timeout=5) as response:
                        summary = json.load(response)
                    assert summary["readiness"]["provenance"] == "paired_browser_input_capture"
                    assert summary["readiness"]["live_acceptance_verified"] is False
                    assert "chromium_epoch_us" not in json.dumps(summary)
                finally:
                    reopened.terminate()

            command = [sys.executable, "-B", str(source / "paired-browser-evidence.py")]
            flags = ["--alpha-allowance-us", "5", "--beta-allowance-us", "5"]
            review = subprocess.run([*command, str(capture_path), *flags], capture_output=True, timeout=4)
            assert review.returncode in (0, 1) and json.loads(review.stdout)["live_acceptance_verified"] is False
            if browser_port is not None:
                # Deliberately synchronized test holds. This allowance only
                # belongs to the controlled headless test on the same host.
                rendered = subprocess.run(
                    [*command, str(capture_path), "--alpha-allowance-us", "5000", "--beta-allowance-us", "5000"],
                    capture_output=True, timeout=4)
                bracket_widths = {}
                for lane, record in emitted["workspaces"].items():
                    brackets = record["browser_clock_brackets"]
                    bracket_widths[lane] = [brackets[when][2] - brackets[when][0] for when in ("before", "after")]
                assert rendered.returncode == 0, (rendered.stdout, bracket_widths)
                measured = json.loads(rendered.stdout)["overlap_lower_bound_us"]
                print(f"PASS: two independent rendered Chromium contexts had at least "
                      f"{measured['pointer'] / 1000:.3f} ms pointer and "
                      f"{measured['keyboard'] / 1000:.3f} ms key overlap with the 5 ms test allowance per context")
                print("Rendered test clock bracket widths (us):", bracket_widths)
            # Independent mathematical controls around the actual exported shape.
            a, b = [emitted["workspaces"][lane] for lane in ("alpha", "beta")]
            for record in (a, b):
                record["browser_clock_brackets"].pop("companion_samples", None)
                record["browser_clock_brackets"].update(before=[1000, 10000, 1010], after=[4000, 13000, 4010])
                record["controller_workflow"] = {"api_no_write_us": 800, "input_started_us": 1020,
                                                 "input_finished_us": 3000, "saved_readback_us": 3100}
            a["holds"] = {"pointer": [[10100, 10600]], "keyboard": [[10120, 10600]]}
            b["holds"] = {"pointer": [[10300, 10900]], "keyboard": [[10360, 10700]]}
            control = parallel / "timing-control.json"
            control.write_text(json.dumps(emitted))
            result = subprocess.run([*command, str(control), *flags], capture_output=True, timeout=4)
            assert result.returncode == 0
            reviewed = json.loads(result.stdout)
            assert reviewed["overlap_lower_bound_us"] == {"pointer": 280, "keyboard": 220}
            assert reviewed["workflow_order_verified"] == {"alpha": True, "beta": True}
            b["holds"]["keyboard"] = [[10680, 10900]]
            control.write_text(json.dumps(emitted))
            result = subprocess.run([*command, str(control), *flags], capture_output=True, timeout=4)
            assert result.returncode == 1
            assert json.loads(result.stdout)["overlap_lower_bound_us"] == {"pointer": 280, "keyboard": -100}
            b["browser_clock_brackets"]["reference"] = "controller-monotonic-us-" + ("9" * 32)
            control.write_text(json.dumps(emitted))
            assert subprocess.run([*command, str(control), *flags], capture_output=True, timeout=4).returncode == 2
            assert subprocess.run([*command, str(capture_path)], capture_output=True, timeout=4).returncode == 2

            with launch_batches(["alpha", "beta"], [[(b"{malformed}\n", None)]]) as process, paired_owner_view(
                    process, authority, config, db) as (error_view, pinned):
                assert pinned == {"alpha": True, "beta": True}
                failed = wait_for_state(error_view, "protocol_error")
                assert failed["in_flight"] == failed["loaded_workspaces"] == [] and failed["verified_overlap_us"] is None
                assert process.poll() is None and get(error_view, "status")["input_endpoint_verified"] is False
            assert error_view.socket.fileno() == -1
            assert process.returncode == 0
            with launch_batches(["alpha", "beta"], []) as process:
                with paired_owner_view(process, authority, config, db) as (reopened_view, pinned):
                    assert pinned == {"alpha": True, "beta": True}
                    reopened = get(reopened_view, "controller-activity")
                    assert reopened["loaded_workspaces"] == ["alpha", "beta"] and reopened["verified_overlap_us"] is None
                assert reopened_view.socket.fileno() == -1 and process.poll() is None
            starts = [int((parallel / (lane + ".begin")).read_text()) for lane in ("alpha", "beta")]
            ends = [int((parallel / (lane + ".end")).read_text()) for lane in ("alpha", "beta")]
            overlap = min(ends) - max(starts)
            assert overlap >= 20_000_000
            for lane, variant in (("alpha", "mixed-a"), ("beta", "mixed-b")):
                recorded = [json.loads(line) for line in (parallel / (lane + "-actions.jsonl")).read_text().splitlines()]
                assert recorded == paired_actions[lane]
                assert (parallel / lane).read_text() == "saved-and-reopened: " + texts[variant]
            cancellation_entered = parallel / "alpha-capability-request"
            cancellation = [[
                (lifecycle("fixture-alpha", "cancel-a"), None), (lifecycle("fixture-beta", "cancel-b"), None),
                (request(31, tool=API_FIRST_TOOL, threadId="fixture-alpha", turnId="cancel-a", callId="check"), False),
                (request(32, threadId="fixture-alpha", turnId="cancel-a", callId="queued"), False),
                (b"wait-for-alpha", None),
                (lifecycle("fixture-alpha", "cancel-a", status="interrupted"), None),
                (request(33, threadId="fixture-beta", turnId="cancel-b", callId="unaffected"), beta),
            ]]
            with (
                launch_batches(["alpha", "beta"], cancellation, exit_after=True, gate=cancellation_entered) as process,
                guest_status_relay(process, authority, config, db, enable_fixture_api=True) as (relay, pinned),
            ):
                assert pinned == {"alpha": True, "beta": True}
                stop = Event()
                deadline = Timer(12, stop.set)
                deadline.start()
                try:
                    relay.relay_parallel(stop=stop)
                    assert not stop.is_set() and process.wait(timeout=3) == 0
                finally:
                    deadline.cancel()
            assert cancellation_dials == ["alpha", "beta"]
    print("PASS: exact provider routes read two owned TLS fixtures; wrong, replayed and revoked routes returned no guest status")
    print("PASS: actual owner /status cleared individual read evidence on session restart, pairing renewal, expiry and provider disconnect")
    print("PASS: the first guest loaded independently; the owner showed Beta unconfigured, with no Beta network requests or paired proof")
    print("PASS: paired API-first tool reported explicit no-write for Alpha and an exact existing save for Beta; duplicates were refused")
    print("PASS: the current Alpha grant dispatched one exact batch and read back its saved marker; Beta stayed unchanged")
    print("PASS: restarted fixture and TLS worker restored Alpha exactly, rejected the prior input grant and left Beta saved")
    print(f"PASS: one provider pipe overlapped two fixture input requests by {overlap / 1_000_000:.3f} ms and preserved the queued Alpha read")
    print(f"PASS: owner activity returned both lanes during a blocked guest status read, verified {controller_overlap / 1000:.3f} ms of POST overlap after save, and cleared on re-pair and disconnect")
    print("PASS: paired owner entry point kept read-only status after provider EOF or malformed frames and closed its own listener")
    print("PASS: both fallback turns received their own PNGs; provider echoes and crossed or repeated previews were checked")
    print("PASS: both paired saves delivered authenticated browser input records; the guest rejected crossed traces and the viewer omitted timestamps")
    print("PASS: two isolated fixture scripts provided before/after clock samples through their own mutual-TLS paths")
    print("PASS: private input export survived viewer close, refused overwrite and revocation, and offline review distinguished overlapped and serial keys")
    print("PASS: the viewer removed revoked Alpha while Beta stayed loaded and reopened both current pins without prior overlap")
    print("PASS: the parallel relay observed an ended turn before POST, denied its queued request and kept Beta moving")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--headless-chrome", type=Path, help="Use this existing Chrome binary in a disposable profile")
    params = parser.parse_args()
    tool = STATUS_TOOL["tools"][0]
    assert STATUS_TOOL["type"] == "namespace" and tool["inputSchema"]["additionalProperties"] is False
    executable = shutil.which("codex")
    if not executable:
        raise SystemExit("The installed Codex CLI is required for the provider handshake test")
    with TemporaryDirectory(prefix="parallel-browser-stdio-") as temporary:
        root = Path(temporary).resolve()
        session = Session(root, root / "owned.iso")
        with closing(Registry(root / "pairing.sqlite")) as registry:
            check_installed_provider(executable, root, registry, session)
            check_status_relay(root, registry, session)
        check_avf_owner_view(root)
        check_guest_status_relay(root, browser_executable=params.headless_chrome)


if __name__ == "__main__":
    main()
