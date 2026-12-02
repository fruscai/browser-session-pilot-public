"""Exercise the owner action against a disposable provider and two fixture lanes."""
import argparse
from contextlib import closing, contextmanager, nullcontext
import json
import os
from pathlib import Path
import select
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

from codex_binding import Identity, NAMESPACE, Registry, TOOL
from codex_stdio_self_test import fixture_png, headless_chrome
from owner import Session, workspace_ids
from owner_provider import provider_view
from owner_status_check import CHECK_DISABLED_FEATURES, DiagnosticConfigError


THREADS = {"alpha": "fixture-chat-alpha", "beta": "fixture-chat-beta"}
AUTHORITY = "fixture-check-authority"


def wait_for(read):
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        result = read()
        if result:
            return result
        time.sleep(0.015)
    raise AssertionError("The expected owner check state did not arrive")


def run_provider():
    expected = ["app-server", "--listen", "stdio://", "-c", 'cli_auth_credentials_store="file"',
                "-c", 'web_search="disabled"']
    for feature in CHECK_DISABLED_FEATURES:
        expected.extend(["--disable", feature])
    assert sys.argv[1:] == expected
    root = Path(os.environ["CODEX_HOME"])
    assert root == Path.cwd() and root.name == "fixture-provider"
    turns = {}
    replies = {}
    expected_replies = {"status-alpha", "status-beta", "crossed", "replay", "handoff"}
    started = []

    def emit(message):
        print(json.dumps(message), flush=True)

    def result(message, payload):
        emit({"id": message["id"], "result": payload})

    def lifetime(thread, turn, status):
        method = "turn/started" if status == "inProgress" else "turn/completed"
        emit({"method": method, "params": {"threadId": thread, "turn": {"id": turn, "status": status}}})

    def call(id_, thread, turn):
        emit({"id": id_, "method": "item/tool/call", "params": {
            "threadId": thread, "turnId": turn, "callId": id_,
            "namespace": NAMESPACE, "tool": TOOL, "arguments": {},
        }})

    for line in sys.stdin:
        message = json.loads(line)
        method = message.get("method")
        if method == "initialize":
            result(message, {"userAgent": "fixture-provider"})
        elif method == "initialized":
            continue
        elif method == "config/read":
            assert message["params"] == {"cwd": str(root), "includeLayers": False}
            result(message, {"config": {"features": dict.fromkeys(CHECK_DISABLED_FEATURES, False),
                                       "web_search": "disabled", "mcp_servers": {}}})
        elif method == "thread/read":
            thread = message["params"]["threadId"]
            assert thread in THREADS.values()
            result(message, {"thread": {"id": thread, "ephemeral": False, "status": {"type": "idle"}}})
        elif method == "turn/start":
            params = message["params"]
            thread = params["threadId"]
            assert thread in THREADS.values()
            assert params["cwd"] == str(root)
            assert params["environments"] == [] and params["approvalPolicy"] == "never"
            assert params["sandboxPolicy"] == {"type": "readOnly", "networkAccess": False}
            assert len(params["input"]) == 1 and TOOL in params["input"][0]["text"]
            started.append(thread)
            turn = f"fixture-turn-{len(started)}"
            turns[thread] = turn
            if len(started) == 1:
                lifetime(thread, turn, "inProgress")
            result(message, {"turn": {"id": turn, "status": "inProgress"}})
            if len(started) != 1:
                lifetime(thread, turn, "inProgress")
            if len(started) == 2:
                (root / "both-started").touch()
                wait_for(lambda: (root / "release").exists())
                alpha, beta = THREADS.values()
                call("crossed", beta, turns[alpha])
                for lane, name in THREADS.items():
                    call("status-" + lane, name, turns[name])
                call("replay", alpha, turns[alpha])
                emit({"id": "handoff", "method": "item/commandExecution/requestApproval", "params": {}})
            elif len(started) == 3:
                lifetime(thread, turn, "completed")
            else:
                assert len(started) == 1
        elif method is None:
            rpc_id = message["id"]
            assert rpc_id in expected_replies and rpc_id not in replies
            if rpc_id == "handoff":
                assert message["error"]["code"] == -32601
            elif rpc_id in ("crossed", "replay"):
                assert message["result"]["success"] is False
            else:
                lane = rpc_id.removeprefix("status-")
                assert message["result"]["success"] is True
                text = message["result"]["contentItems"][0]["text"]
                assert json.loads(text) == {"workspace": lane, "state": "running"}
            replies[rpc_id] = True
            if set(replies) == expected_replies:
                for name, turn in turns.items():
                    lifetime(name, turn, "completed")
        else:
            raise AssertionError("Unexpected provider message")
    (root / "stopped.json").write_text(json.dumps(started))


@contextmanager
def click_rendered_buttons(browser_port, origin, mode=None, *, before_save=None):
    script = Path(__file__).with_name("owner_status_check_render_self_test.mjs")
    command = ["node", str(script), browser_port, origin]
    if mode:
        command.append(mode)
    with subprocess.Popen(command, stdin=subprocess.PIPE if before_save else None,
                          stdout=subprocess.PIPE, text=True) as driver:
        try:
            assert select.select([driver.stdout], [], [], 8)[0], "Owner buttons did not reach the waiting state"
            assert driver.stdout.readline().strip() == "waiting"
            yield
            if before_save:
                assert select.select([driver.stdout], [], [], 7)[0], "Evidence button did not become ready"
                assert driver.stdout.readline().strip() == "save-ready"
                before_save()
            remaining, _ = driver.communicate("save\n" if before_save else None, timeout=7)
            assert driver.returncode == 0 and remaining.strip() == "verified"
        finally:
            if driver.poll() is None:
                driver.kill()
                driver.wait()


def test_owner(chrome):
    with TemporaryDirectory(prefix="owned-avf-status-check-") as directory:
        root = Path(directory).resolve()
        profile = root / "fixture-provider"
        profile.mkdir(mode=0o700)
        db, config = root / "pairs.db", root / "provider.json"
        config.write_text(json.dumps({"codex_home": str(profile), "pairing_db": str(db), "authority": AUTHORITY,
                                      "threads": THREADS, "enable_status_check": True}))
        config.chmod(0o600)
        executable = root / "codex"
        source = Path(__file__).resolve()
        executable.write_text(f"#!{sys.executable} -B\nimport runpy, sys\nsys.path.insert(0, {str(source.parent)!r})\n"
                              f"runpy.run_path({str(source)!r}, run_name='fixture_peer')['run_provider']()\n")
        executable.chmod(0o700)
        path = f"{root}{os.pathsep}{os.environ.get('PATH', os.defpath)}"

        with workspace_ids(root / "map.json") as (desktops, lease), closing(Registry(db)) as registry:
            db.chmod(0o600)
            session = Session(root, root / "unused.iso", desktops, workspace_lease=lease)
            for lane, thread in THREADS.items():
                endpoint = session.bound_endpoint(lane)
                identity = Identity("codex", AUTHORITY, thread)
                code = registry.issue(identity, lane, desktops[lane], endpoint=endpoint)
                registry.redeem(code, identity, lane, desktops[lane])

            with patch.dict(os.environ, {"PATH": path}), provider_view(session, config) as view:
                origin = f"http://127.0.0.1:{view.server_port}"

                def status():
                    with urlopen(origin + "/status", timeout=2) as response:
                        raw = response.read()
                    assert not any(v.encode() in raw for v in (AUTHORITY, *THREADS.values(), "fixture-turn-"))
                    report = json.loads(raw)
                    assert not report["binding_verified"]
                    return report["provider_checks"]

                def click(lane, code, *, token=None, body=b""):
                    req = Request(origin + "/check-codex-" + lane, body, method="POST", headers={
                        "Origin": origin, "X-AVF-Action": session.token if token is None else token,
                    })
                    try:
                        with urlopen(req, timeout=2) as response:
                            assert response.status == code
                    except HTTPError as exc:
                        assert exc.code == code

                assert status()["alpha"] == {"state": "unavailable", "can_check": False}
                click("alpha", 409)
                click("alpha", 403, token="wrong")
                click("alpha", 400, body=b'{"threadId":"crossed"}')
                session.worker = SimpleNamespace(poll=lambda: None)
                for index, lane in enumerate(THREADS):
                    (root / f"{lane}-before.png").write_bytes(fixture_png(640, 480, 42 + index))
                assert all(item["can_check"] for item in status().values())
                with headless_chrome(chrome, root) if chrome else nullcontext() as port:
                    for lane in THREADS:
                        (root / f"{lane}-before.png").touch()
                    with click_rendered_buttons(port, origin) if port else nullcontext():
                        if port is None:
                            click("alpha", 200)
                            click("beta", 200)
                        wait_for(lambda: (profile / "both-started").is_file())
                        click("alpha", 409)
                        assert all(item == {"state": "checking", "can_check": False} for item in status().values())
                        (profile / "release").touch()
                        wait_for(lambda: all(item["state"] == "passed" for item in status().values()))
                for lane in THREADS:
                    (root / f"{lane}-before.png").touch()
                click("alpha", 200)
                wait_for(lambda: status()["alpha"]["state"] == "inconclusive")
                assert status()["beta"]["state"] == "passed"
                registry.revoke("beta")
                assert status()["beta"] == {"state": "unavailable", "can_check": False}
                click("beta", 409)
                assert not any(root.glob("run-*"))
            assert json.loads((profile / "stopped.json").read_text()) == [*THREADS.values(), THREADS["alpha"]]
    print("PASS: two owner checks reached independent scoped reads concurrently. Crossed, replayed, revoked, "
          "unconfirmed and approval requests provided no check proof or guest input.")


def test_installed_config():
    with TemporaryDirectory(prefix="owned-avf-installed-config-") as directory:
        root = Path(directory).resolve()
        profile = root / "empty-profile"
        profile.mkdir(mode=0o700)
        config, db = root / "provider.json", root / "pairs.db"
        config.write_text(json.dumps({"codex_home": str(profile), "pairing_db": str(db), "authority": AUTHORITY,
                                      "threads": THREADS, "enable_status_check": True}))
        config.chmod(0o600)
        with closing(Registry(db)):
            db.chmod(0o600)
        with workspace_ids(root / "map.json") as (desktops, lease):
            session = Session(root, root / "unused.iso", desktops, workspace_lease=lease)
            with provider_view(session, config) as view:
                assert all(not lane["can_check"] for lane in view.provider_checks().values())
            (profile / "config.toml").write_text('[mcp_servers.owned_disabled_example]\n'
                                                'command = "/usr/bin/false"\nenabled = false\n')
            try:
                with provider_view(session, config):
                    raise AssertionError("The installed provider exposed a viewer despite additional MCP configuration")
            except DiagnosticConfigError as error:
                assert str(profile) not in str(error)
    print("PASS: the installed App Server accepted the reduced empty profile and refused the profile with an MCP entry.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--headless-chrome", type=Path, help="Run both real viewer buttons in a disposable profile")
    parser.add_argument("--installed-app-server", action="store_true", help="Check effective config using an empty local profile")
    args = parser.parse_args()
    test_owner(args.headless_chrome)
    if args.installed_app_server:
        test_installed_config()
