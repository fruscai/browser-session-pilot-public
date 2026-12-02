"""Exercise the Chromium owner command with a disposable provider and two TLS fixtures."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, ExitStack, nullcontext
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import runpy
import secrets
import select
import signal
import socket
import ssl
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Thread
import time
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import UUID

from browser_host_pointer import HostPointerWitness
from browser_workflow import OwnerBrowserRuns
from codex_binding import API_FIRST_TOOL, FIXTURE_INPUT_TOOL, FIXTURE_PREVIEW_TOOL, Identity, NAMESPACE, Registry, WorkspaceRoute
from codex_stdio_self_test import child, fixture_png, headless_chrome
from owner_provider_self_test import start_owner
from owner_fusion_inventory import MEDIA_TYPE
from owner_pairing import TOOL_PROBE_ARGUMENTS, TOOL_PROBE_PROMPT
from owner_status_check import CHECK_DISABLED_FEATURES
from owner_status_check_self_test import click_rendered_buttons, wait_for


HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
AUTHORITY = "owned-browser-fixture"
VARIANTS = {"alpha": "mixed-a", "beta": "mixed-b"}
SHADES = {"alpha": 35, "beta": 90}


def provider():
    profile = Path(os.environ["CODEX_HOME"])
    assert profile == Path.cwd() and profile.name == "private-peer"
    expected = ["app-server", "--listen", "stdio://", "-c", 'cli_auth_credentials_store="file"', "-c", 'web_search="disabled"']
    for feature in CHECK_DISABLED_FEATURES:
        expected.extend(["--disable", feature])
    assert sys.argv[1:] == expected
    reopen_review = (profile / "reopen-review-mode").is_file()
    single = ("alpha",) if (profile / "alpha-only-mode").is_file() else (
        ("beta",) if (profile / "reopened-mode").is_file() else ())
    reopened = reopen_review or bool(single)
    selected = single or tuple(VARIANTS)
    changed_account = (profile / "changed-account").is_file()
    turns = {}

    def read():
        return json.loads(sys.stdin.readline())

    def emit(message):
        print(json.dumps(message), flush=True)

    def reply(message, result):
        emit({"id": message["id"], "result": result})

    def chat(lane):
        return "fixture-chat-" + lane

    def lifecycle(lane, status):
        emit({"method": "turn/started" if status == "inProgress" else "turn/completed",
              "params": {"threadId": chat(lane), "turn": {"id": turns[lane], "status": status}}})

    def call(id_, lane, tool, args, *, turn=None):
        emit({"id": id_, "method": "item/tool/call", "params": {
            "threadId": chat(lane), "turnId": turn or turns[lane], "callId": id_,
            "namespace": NAMESPACE, "tool": tool, "arguments": args,
        }})

    reply(read(), {"userAgent": "test peer"})
    assert read() == {"method": "initialized"}
    config = read()
    assert config["method"] == "config/read" and config["params"]["cwd"] == str(profile)
    reply(config, {"config": {"features": dict.fromkeys(CHECK_DISABLED_FEATURES, False),
                              "web_search": "disabled", "mcp_servers": {}}})
    pairing_file = profile / "pair-command.json"
    pairing = json.loads(pairing_file.read_text()) if pairing_file.is_file() else None

    def account_response(request, *, different=False):
        assert request["method"] == "account/read" and request["params"] == {"refreshToken": False}
        if pairing is not None and pairing["fault"] == "signed_out":
            reply(request, {"account": None, "requiresOpenaiAuth": True})
        else:
            reply(request, {"account": {"type": "chatgpt", "email": "synthetic@example.invalid", "planType": "unknown"},
                            "userId": "owner-fixture-other" if changed_account or different else "owner-fixture-selected",
                            "workspaceRouting": {"chatgptAccountId": "synthetic-workspace",
                                                 "backendOrigin": "https://fixture.invalid"}})

    account_response(read())
    chat_check_file = profile / "chat-check-mode.json"
    if chat_check_file.is_file():
        checks = json.loads(chat_check_file.read_text())
        for lane, phase in checks["lanes"].items():
            request = read()
            assert request["method"] == "thread/read"
            assert request["params"] == {"threadId": chat(lane), "includeTurns": False}
            session = chat("crossed") if phase == "crossed" else chat(lane)
            status = phase if phase in ("idle", "notLoaded", "active") else "idle"
            reply(request, {"thread": {"id": session, "ephemeral": phase == "ephemeral",
                                      "canAcceptDirectInput": False if phase == "restricted" else None,
                                      "status": {"type": status}}})
        account_response(read(), different=checks["account_changed"])
        assert not sys.stdin.read(), "The read-only chat check resumed a chat or started a turn"
        (profile / "chat-check-closed").touch()
        return
    if pairing is not None:
        lane = pairing["lane"]
        while line := sys.stdin.readline():
            request = json.loads(line)
            if request["method"] == "account/read":
                account_response(request)
                continue
            assert request["method"] == "thread/read"
            assert request["params"] == {"threadId": chat(lane), "includeTurns": False}
            session = "fixture-chat-crossed" if pairing["fault"] == "crossed_chat" else chat(lane)
            restricted = pairing["fault"] == "direct_input_disabled"
            reply(request, {"thread": {"id": session, "ephemeral": False,
                                      "canAcceptDirectInput": False if restricted else None,
                                      "status": {"type": "idle" if restricted else "notLoaded"}}})
        return
    tool_probe = profile / "chat-tool-probe"
    if tool_probe.is_file():
        request = read()
        assert request["method"] == "thread/read" and request["params"] == {
            "threadId": chat("alpha"), "includeTurns": False,
        }
        reply(request, {"thread": {"id": chat("alpha"), "ephemeral": False, "status": {"type": "idle"}}})
        request = read()
        assert request["method"] == "turn/start" and request["params"] == {
            "threadId": chat("alpha"), "input": [{"type": "text", "text": TOOL_PROBE_PROMPT}],
            "cwd": str(profile), "environments": [], "approvalPolicy": "never",
            "sandboxPolicy": {"type": "readOnly", "networkAccess": False},
        }
        turns["alpha"] = "owned-probe-turn"
        reply(request, {"turn": {"id": turns["alpha"], "status": "inProgress"}})
        call("probe-before-start", "alpha", API_FIRST_TOOL, {})
        assert read()["result"]["success"] is False
        lifecycle("alpha", "inProgress")
        call("probe-crossed", "beta", API_FIRST_TOOL, {}, turn=turns["alpha"])
        assert read()["result"]["success"] is False
        call("probe-wrong-turn", "alpha", API_FIRST_TOOL, {}, turn="different-turn")
        assert read()["result"]["success"] is False
        emit({"id": "probe-approval", "method": "item/commandExecution/requestApproval", "params": {}})
        assert read()["error"]["code"] == -32601
        expected = list(TOOL_PROBE_ARGUMENTS.items())
        if tool_probe.read_text() == "partial":
            expected.pop()
        for tool, args in expected:
            call(tool, "alpha", tool, args)
            result = read()
            assert result["result"]["success"] is True
            assert result["result"]["contentItems"][0]["text"] == "Tool request observed. Guest handlers are disabled."
            if tool == API_FIRST_TOOL:
                emit({"id": "probe-replay", "method": "item/tool/call", "params": {
                    "namespace": NAMESPACE, "threadId": chat("alpha"), "turnId": turns["alpha"],
                    "callId": tool, "tool": FIXTURE_PREVIEW_TOOL, "arguments": {},
                }})
                assert read()["result"]["success"] is False
        lifecycle("alpha", "completed")
        assert not sys.stdin.read(), "The tool check started another turn"
        return
    if changed_account:
        assert not sys.stdin.read(), "A changed account reached an existing chat"
        return
    if (profile / "managed-mode").is_file():
        loaded = set()
        held_attach = None
        for line in sys.stdin:
            request = json.loads(line)
            method = request["method"]
            if method == "account/read":
                account_response(request)
                continue
            thread = request["params"]["threadId"]
            assert thread in {chat(lane) for lane in VARIANTS}
            if method == "turn/start":
                assert thread == chat("beta") and not turns and (profile / "managed-beta-run").is_file()
                assert request["params"]["input"] == [{"type": "text", "text": OwnerBrowserRuns.prompt}]
                turns["beta"] = "fixture-live-beta-turn"
                reply(request, {"turn": {"id": turns["beta"], "status": "inProgress"}})
                lifecycle("beta", "inProgress")
                if held_attach is not None:
                    reply(held_attach, {"thread": {"id": chat("beta"), "ephemeral": False, "status": {"type": "idle"}}})
                    held_attach = None
                continue
            if method == "thread/resume":
                assert request["params"] == {"threadId": thread, "excludeTurns": True}
                assert thread not in loaded
                loaded.add(thread)
                reply(request, {"thread": {"id": thread, "ephemeral": False}})
                continue
            assert method == "thread/read", method
            assert request["params"] == {"threadId": thread, "includeTurns": False}
            phase = "idle" if thread in loaded else "notLoaded"
            session = thread
            direct_input = None
            if str(request["id"]).startswith("owner-attach-") and thread == chat("alpha"):
                fault = profile / "attach-fault"
                if fault.is_file():
                    case = fault.read_text()
                    if case == "wrong-chat":
                        session = chat("beta")
                    elif case == "active":
                        phase = "active"
                    elif case == "direct-input-disabled":
                        phase = "idle"
                        direct_input = False
                    elif case == "detached":
                        emit({"method": "thread/closed", "params": {"threadId": thread}})
                        phase = "idle"
                    elif case == "wait-for-beta":
                        assert held_attach is None
                        held_attach = request
                        (profile / "managed-alpha-waiting").touch()
                        continue
                    else:
                        raise AssertionError(case)
            reply(request, {"thread": {"id": session, "ephemeral": False,
                                      "canAcceptDirectInput": direct_input, "status": {"type": phase}}})
        return

    for lane in selected:
        request = read()
        assert request["method"] == "thread/read"
        assert request["params"] == {"threadId": chat(lane), "includeTurns": False}
        if reopened:
            reply(request, {"thread": {"id": chat(lane), "ephemeral": False, "status": {"type": "notLoaded"}}})
            resume = read()
            assert resume["method"] == "thread/resume" and resume["params"] == {"threadId": chat(lane), "excludeTurns": True}
            reply(resume, {"thread": {"id": chat(lane), "ephemeral": False}})
            request = read()
            assert request["method"] == "thread/read" and request["params"]["threadId"] == chat(lane)
        reply(request, {"thread": {"id": chat(lane), "ephemeral": False, "status": {"type": "idle"}}})

    if reopen_review:
        assert not sys.stdin.read(), "The reopen check started a provider operation"
        (profile / "reopen-review-closed").touch()
        return
    if (profile / "account-update-mode").is_file():
        wait_for(lambda: (profile / "account-update").is_file())
        emit({"method": "account/updated", "params": {"authMode": "chatgpt", "planType": "unknown"}})
        assert not sys.stdin.read(), "An account update left the provider accepting actions"
        return

    for _ in selected:
        request = read()
        assert request["method"] == "turn/start"
        params = request["params"]
        lane = params["threadId"].removeprefix("fixture-chat-")
        assert lane in selected and lane not in turns
        assert params["input"] == [{"type": "text", "text": OwnerBrowserRuns.prompt}]
        assert params["environments"] == [] and params["approvalPolicy"] == "never"
        assert params["sandboxPolicy"] == {"type": "readOnly", "networkAccess": False}
        turns[lane] = "fixture-turn-" + lane
        reply(request, {"turn": {"id": turns[lane], "status": "inProgress"}})
        lifecycle(lane, "inProgress")
    if (profile / "mixed-owner-run").is_file():
        def expect(call_id, lane, state):
            result = read()
            assert result["id"] == call_id and result["result"]["success"] is True
            assert json.loads(result["result"]["contentItems"][0]["text"]) == {"workspace": lane, "api_state": state}

        call("mixed-alpha-api", "alpha", API_FIRST_TOOL, {})
        expect("mixed-alpha-api", "alpha", "gui_only")
        call("mixed-alpha-preview", "alpha", FIXTURE_PREVIEW_TOOL, {})
        preview = read()
        assert preview["id"] == "mixed-alpha-preview" and preview["result"]["success"] is True
        picture = preview["result"]["contentItems"][0]["imageUrl"].split(",", 1)[1]
        mixed_text = runpy.run_path(str(ROOT / "gui-guest.py"))["MIXED_TEXT"][VARIANTS["alpha"]]
        editor = profile / "alpha-editor.json"
        if editor.is_file():
            geometry = json.loads(editor.read_text())
            assert hashlib.sha256(base64.b64decode(picture)).hexdigest() == geometry["preview_sha256"]
            actions = [{"name": "click", **geometry["field"]}, {"name": "hotkey", "keys": "Ctrl+A"},
                       {"name": "type", "value": mixed_text}, {"name": "click", **geometry["save"]}]
        else:
            assert base64.b64decode(picture) == fixture_png(800, 600, SHADES["alpha"])
            actions = [{"name": "click", "x": 120, "y": 160}, {"name": "type", "value": mixed_text},
                       {"name": "click", "x": 90, "y": 350}, {"name": "hotkey", "keys": "Ctrl+R"}]
        call("mixed-alpha-input", "alpha", FIXTURE_INPUT_TOOL, {"actions": actions})
        wait_for((profile / "mixed-alpha-clicked").is_file)
        call("mixed-beta-api", "beta", API_FIRST_TOOL, {})
        expect("mixed-beta-api", "beta", "saved")
        lifecycle("beta", "completed")
        expect("mixed-alpha-input", "alpha", "gui_saved")
        lifecycle("alpha", "completed")
        assert not sys.stdin.read(), "The mixed workflow queued an extra turn"
        return
    stop_mode = profile / "stop-mode.json"
    if stop_mode.is_file():
        hold_attempt = json.loads(stop_mode.read_text())["hold_attempt"]
        (profile / "stop-both-active").touch()
        expected = {"stop-alpha-late": False, "stop-beta-api": True}
        if hold_attempt:
            wait_for(lambda: (profile / "stop-attempt-alpha").is_file())
            call("stop-alpha-waiting", "alpha", API_FIRST_TOOL, {})
            expected["stop-alpha-waiting"] = False
        command = read()
        assert command["method"] == "turn/interrupt" and command["params"] == {
            "threadId": chat("alpha"), "turnId": turns["alpha"],
        }
        reply(command, {})
        (profile / "stop-acknowledged").touch()
        call("stop-alpha-late", "alpha", FIXTURE_PREVIEW_TOOL, {})
        call("stop-beta-api", "beta", API_FIRST_TOOL, {})
        while expected:
            result = read()
            assert result["result"]["success"] is expected.pop(result["id"])
            if result["id"] == "stop-beta-api":
                assert json.loads(result["result"]["contentItems"][0]["text"]) == {"workspace": "beta", "api_state": "saved"}
                (profile / "stop-beta-saved").touch()
        wait_for(lambda: (profile / "stop-complete-alpha").is_file())
        lifecycle("alpha", "interrupted")
        command = read()
        assert command["method"] == "turn/start" and command["params"]["threadId"] == chat("alpha")
        turns["alpha"] = "fixture-turn-alpha-recovered"
        reply(command, {"turn": {"id": turns["alpha"], "status": "inProgress"}})
        lifecycle("alpha", "inProgress")
        (profile / "recovery-started-alpha").touch()
        wait_for(lambda: (profile / "recovery-release-alpha").is_file())
        call("recovered-alpha-api", "alpha", API_FIRST_TOOL, {})
        result = read()
        assert result["id"] == "recovered-alpha-api" and result["result"]["success"] is True
        assert json.loads(result["result"]["contentItems"][0]["text"]) == {"workspace": "alpha", "api_state": "saved"}
        lifecycle("alpha", "completed")
        lifecycle("beta", "completed")
        assert not sys.stdin.read(), "A stale owner request was dispatched again"
        (profile / "stop-provider-closed").touch()
        return
    if reopened:
        lane, = selected
        (profile / "reopened-started").touch()
        wait_for(lambda: (profile / "reopened-release").exists())
        call("api-single", lane, API_FIRST_TOOL, {})
        result = read()
        saved_mode = (profile / "saved-mode").is_file()
        assert result["id"] == "api-single" and result["result"]["success"] is saved_mode
        if saved_mode:
            assert json.loads(result["result"]["contentItems"][0]["text"]) == {"workspace": lane, "api_state": "saved"}
        lifecycle(lane, "completed")
        assert not sys.stdin.read()
        (profile / "reopened-closed").touch()
        return
    (profile / "both-started").touch()
    wait_for(lambda: (profile / "release").exists())
    drift_file = profile / "fusion-drift"
    drift = drift_file.read_text() if drift_file.is_file() else None

    call("crossed", "beta", API_FIRST_TOOL, {}, turn=turns["alpha"])
    assert read()["result"]["success"] is False
    for lane in VARIANTS:
        call("api-" + lane, lane, API_FIRST_TOOL, {})
    for _ in VARIANTS:
        result = read()
        assert result["result"]["success"] is (drift != "api")
        if drift != "api":
            assert json.loads(result["result"]["contentItems"][0]["text"]) == {
                "workspace": result["id"].removeprefix("api-"), "api_state": "gui_only",
            }
    if drift == "api":
        for lane in VARIANTS:
            lifecycle(lane, "completed")
        assert not sys.stdin.read()
        return
    for lane in VARIANTS:
        call("preview-" + lane, lane, FIXTURE_PREVIEW_TOOL, {})
    rendered = {}
    for _ in VARIANTS:
        result = read()
        image = result["result"]["contentItems"][0]["imageUrl"].split(",", 1)[1]
        lane = result["id"].removeprefix("preview-")
        fixture = profile / f"{lane}-editor.json"
        if fixture.is_file():
            rendered[lane] = json.loads(fixture.read_text())
            assert hashlib.sha256(base64.b64decode(image)).hexdigest() == rendered[lane]["preview_sha256"]
        else:
            assert base64.b64decode(image) == fixture_png(800, 600, SHADES[lane])
    expected_text = runpy.run_path(str(ROOT / "gui-guest.py"))["MIXED_TEXT"]
    for lane, variant in VARIANTS.items():
        actions = [
            {"name": "click", "x": 120, "y": 160}, {"name": "type", "value": expected_text[variant]},
            {"name": "click", "x": 90, "y": 350}, {"name": "hotkey", "keys": "Ctrl+R"},
        ]
        if lane in rendered:
            actions = [{"name": "click", **rendered[lane]["field"]}, {"name": "hotkey", "keys": "Ctrl+A"},
                       {"name": "type", "value": expected_text[variant]}, {"name": "click", **rendered[lane]["save"]}]
        call("input-" + lane, lane, FIXTURE_INPUT_TOOL, {"actions": actions})
        if lane == "alpha":
            wait_for(lambda: (profile / "release-beta-input").is_file())
    for _ in VARIANTS:
        result = read()
        lane = result["id"].removeprefix("input-")
        assert result["result"]["success"] is (drift != "input")
        if drift != "input":
            assert json.loads(result["result"]["contentItems"][0]["text"]) == {
                "workspace": lane, "api_state": "gui_saved",
            }
        lifecycle(lane, "completed")
    assert not sys.stdin.read()
    if drift is None:
        (profile / "closed").touch()


def owner_main():
    """Redirect only disposable fixture endpoints to loopback before the actual CLI runs."""
    import socket

    routes = set()
    if "--guest-status-config" in sys.argv:
        path = Path(sys.argv[sys.argv.index("--guest-status-config") + 1])
        routes = {(row["address"], row["port"]) for row in json.loads(path.read_text())}
    if "--check-chat-tools" in sys.argv:
        routes.clear()
    if "--fusion-inventory-config" in sys.argv:
        inventory = Path(sys.argv[sys.argv.index("--fusion-inventory-config") + 1])
        routes.add(("127.0.0.1", json.loads(inventory.read_text())["port"]))
    staging = "--staging-registration-config" in sys.argv
    if staging:
        inventory = Path(sys.argv[sys.argv.index("--staging-registration-config") + 1])
        routes.add(("127.0.0.1", json.loads(inventory.read_text())["port"]))
    connect = socket.create_connection

    def dial(address, *args, **kwargs):
        assert address in routes, "Unexpected dial from the test owner process"
        if address[0] == os.environ.get("FORBID_TEST_GUEST_ADDRESS"):
            assert Path(os.environ["ALLOW_FIXTURE_TLS_REPROBE"]).is_file(), "Unavailable lane tried to connect"
        return connect(("127.0.0.1", address[1]), *args, **kwargs)

    with ExitStack() as test_scope:
        test_scope.enter_context(patch.object(socket, "create_connection", dial))
        if staging or "--check-fusion-registration" in sys.argv:
            flag = "--staging-only" if staging else "--check-fusion-registration"
            mount = Path(sys.argv[sys.argv.index(flag) + 1])
            test_scope.enter_context(patch.object(Path, "is_mount", lambda path: path == mount))
            test_scope.enter_context(patch("subprocess.Popen", side_effect=AssertionError("Registration launched a process")))
        entrypoint = ROOT / "fusion-owner.py" if staging else HERE / "paired_chromium_owner.py"
        runpy.run_path(str(entrypoint), run_name="__main__")


def test_dashboard_pairings(command, env, profile, db, browser_port):
    managed = [*command[:-2], "--manage-pairings"]
    managed[managed.index("--pairing-db") + 1] = str(db)
    mode = profile / "managed-mode"
    mode.touch()

    def get(path):
        with urlopen(url + path, timeout=4) as response:
            return response.read()

    def status():
        raw = get("browser-runs")
        for private_value in (b"fixture-chat-", b"endpoint-", b"owner-fixture-", b"synthetic-workspace"):
            assert private_value not in raw
        return json.loads(raw)

    def post(path, code, *, revision=None, origin=None, token=None, data=b""):
        headers = {"Origin": origin if origin is not None else url.rstrip("/"),
                   "X-Owner-Action": token if token is not None else status()["token"]}
        if revision is not None:
            headers["X-Owner-Pairing-Revision"] = revision
        request = Request(url + path, data=data, method="POST", headers=headers)
        try:
            with urlopen(request, timeout=6) as response:
                assert response.status == code
        except HTTPError as error:
            assert error.code == code, (path, error.code, code)

    try:
        assert not db.exists()
        with start_owner(managed, env) as url:
            page = get("")
            assert b"Approve Alpha pairing" in page and b"Approve Beta pairing" in page
            empty = dict.fromkeys(VARIANTS, {"state": "approval_needed"})
            assert status()["pairings"] == empty
            assert stat.S_IMODE(db.stat().st_mode) == 0o600
            post("browser-pair-alpha", 403, origin="http://127.0.0.1:1")
            post("browser-pair-alpha", 403, token="wrong")
            post("browser-pair-alpha", 400, data=b'{"threadId":"unapproved"}')
            post("browser-run-alpha", 409)
            changed_account = profile / "changed-account"
            changed_account.touch()
            try:
                post("browser-pair-alpha", 409)
                assert status()["pairings"] == empty
            finally:
                changed_account.unlink()
            if browser_port:
                with click_rendered_buttons(browser_port, url.rstrip("/"), "pair-approve"):
                    pass
            else:
                for lane in VARIANTS:
                    post("browser-pair-" + lane, 200)
            saved = status()
            assert all(row["state"] == "saved_attach" for row in saved["pairings"].values())
            assert not any(row["can_check"] for row in saved["workspaces"].values())
            revision = {lane: item["revoke_token"] for lane, item in saved["pairings"].items()}
            post("browser-attach-alpha", 409, revision=revision["beta"])
            post("browser-attach-beta", 200, revision=revision["beta"])
            beta_run = profile / "managed-beta-run"
            beta_run.touch()
            try:
                fault = profile / "attach-fault"
                waiting = profile / "managed-alpha-waiting"
                try:
                    fault.write_text("wait-for-beta")
                    with ThreadPoolExecutor(max_workers=1) as pending:
                        alpha_attempt = pending.submit(post, "browser-attach-alpha", 409,
                                                       revision=revision["alpha"])
                        wait_for(waiting.is_file)
                        assert status()["pairings"]["alpha"]["state"] == "updating"
                        post("browser-run-beta", 200)
                        wait_for(lambda: status()["workspaces"]["beta"]["state"] == "checking")
                        alpha_attempt.result(timeout=3)
                    for case in ("wrong-chat", "active", "direct-input-disabled", "detached"):
                        fault.write_text(case)
                        post("browser-attach-alpha", 409, revision=revision["alpha"])
                        during = status()
                        assert during["workspaces"]["alpha"]["can_check"] is False
                        assert during["workspaces"]["beta"]["state"] == "checking"
                        assert during["pairings"]["alpha"] == saved["pairings"]["alpha"]
                finally:
                    fault.unlink(missing_ok=True)
                    waiting.unlink(missing_ok=True)
                if browser_port:
                    with click_rendered_buttons(browser_port, url.rstrip("/"), "pair-attach"):
                        pass
                else:
                    post("browser-attach-alpha", 200, revision=revision["alpha"])
                after_attach = status()
                assert after_attach["pairings"]["alpha"]["state"] == "attached"
                assert after_attach["workspaces"]["alpha"]["can_read_saved"]
                assert after_attach["workspaces"]["beta"]["state"] == "checking"
                post("browser-attach-alpha", 409, revision=revision["alpha"])
            finally:
                beta_run.unlink()

        with start_owner(managed, env) as url:
            attached = status()
            assert all(row["state"] == "attached" for row in attached["pairings"].values())
            assert all(row["can_check"] for row in attached["workspaces"].values())
            alpha = attached["pairings"]["alpha"]["revoke_token"]
            beta = attached["pairings"]["beta"]["revoke_token"]
            post("browser-revoke-alpha", 409, revision=beta)
            post("browser-revoke-alpha", 409, revision=saved["pairings"]["alpha"]["revoke_token"])
            assert status()["pairings"] == attached["pairings"]
            if browser_port:
                with click_rendered_buttons(browser_port, url.rstrip("/"), "pair-revoke"):
                    pass
            else:
                post("browser-revoke-alpha", 200, revision=alpha)
            post("browser-revoke-alpha", 409, revision=alpha)
            post("browser-run-alpha", 409)
            current = status()
            assert current["pairings"]["alpha"] == {"state": "approval_needed"}
            assert current["pairings"]["beta"] == attached["pairings"]["beta"]
            assert not current["workspaces"]["alpha"]["can_check"] and current["workspaces"]["beta"]["can_check"]
            post("browser-pair-alpha", 200)
            new_alpha = status()["pairings"]["alpha"]["revoke_token"]
            assert new_alpha != alpha
            post("browser-attach-alpha", 409, revision=alpha)
            post("browser-attach-alpha", 200, revision=new_alpha)
            assert status()["workspaces"]["alpha"]["can_read_saved"]
            post("browser-revoke-alpha", 200, revision=new_alpha)

        with start_owner(managed, env) as url:
            current = status()
            assert current["pairings"]["alpha"] == {"state": "approval_needed"}
            assert current["pairings"]["beta"]["state"] == "attached"
    finally:
        mode.unlink()
    print("PASS: owner dashboard approved both isolated routes, restored them after reopen, rejected a changed "
          "account and expired or crossed revoke tokens, and revoked only the selected lane across restart.")
    print("PASS: owner dashboard reconnected and resumed Alpha on the current pipe while Beta's turn stayed active, "
          "rejected crossed, active, detached and stale attachments, and restored a newly approved revision.")


def test_prepare_routes(root, env, config, enrollments, rows):
    assignments = root / "initial-chat-assignments.json"
    assignments.touch(mode=0o600)
    chats = {row["workspace"]: row["codex_thread_id"] for row in rows}
    assignments.write_text(json.dumps(chats))
    alpha, beta = (enrollments[lane] for lane in VARIANTS)

    def prepare(output, routes, expected, *, with_chats=False, exit_code=0):
        command = [sys.executable, "-B", str(HERE / "paired_chromium_owner.py"), "--prepare-routes", str(output)]
        for path in routes:
            command.extend(("--enrolled-route", str(path)))
        if with_chats:
            command.extend(("--authority", AUTHORITY, "--chat-assignments", str(assignments)))
        result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=6)
        assert result.returncode == exit_code, (result.stdout, result.stderr)
        assert not any(value in result.stdout + result.stderr for value in (str(root), AUTHORITY, "fixture-chat-", "endpoint-"))
        if exit_code:
            assert not result.stdout
        else:
            assert json.loads(result.stdout) == {"workspaces": expected, "chat_assignments_included": with_chats,
                    "guest_routes_verified": False, "codex_binding_verified": False}
            assert stat.S_IMODE(output.stat().st_mode) == 0o600

    transport = root / "prepared-alpha-transport.json"
    prepare(transport, (alpha,), ["alpha"])
    assert transport.read_bytes() == alpha.read_bytes()
    prepare(config, (beta, alpha), ["alpha", "beta"], with_chats=True)
    assert json.loads(config.read_text()) == rows
    original = config.read_bytes()
    prepare(config, (alpha, beta), None, with_chats=True, exit_code=2)
    assert config.read_bytes() == original
    rejected = root / "rejected-config.json"
    prepare(rejected, (alpha, alpha), None, exit_code=2)
    assert not rejected.exists()
    assignments.write_text(json.dumps({"alpha": chats["alpha"]}))
    prepare(rejected, (alpha, beta), None, with_chats=True, exit_code=2)
    assert not rejected.exists()
    beta_bytes = beta.read_bytes()
    alpha_route, = json.loads(alpha.read_text())
    beta_route, = json.loads(beta_bytes)
    try:
        beta.write_text(json.dumps([{**beta_route, "client_cert": alpha_route["client_cert"]}]))
        prepare(rejected, (alpha, beta), None, exit_code=2)
        beta.write_text(json.dumps([{**beta_route, "inventory_id": alpha_route["inventory_id"]}]))
        prepare(rejected, (alpha, beta), None, exit_code=2)
    finally:
        beta.write_bytes(beta_bytes)
    beta_client = Path(beta_route["client_cert"])
    original_cert = beta_client.read_bytes()
    try:
        beta_client.write_bytes(Path(alpha_route["client_cert"]).read_bytes())
        prepare(rejected, (alpha, beta), None, exit_code=2)
    finally:
        beta_client.write_bytes(original_cert)
    assert not rejected.exists()
    print("PASS: owner setup prepared a private first-lane plan and exact two-lane dashboard config, "
          "rejecting replacement, duplicate inventory, copied or crossed certificates and mismatched chat assignments.")


def test_host_press_witness():
    with TemporaryDirectory(prefix="owner-host-press-") as work:
        root = Path(work).resolve()
        ref = "controller-monotonic-us-" + "a" * 32
        evidence = runpy.run_path(str(ROOT / "paired-browser-evidence.py"))
        witness = HostPointerWitness(root, ref, evidence)
        press = "b" * 32
        with patch("browser_host_pointer.time.monotonic_ns", side_effect=[100000, 120000, 140000, 190000]):
            attempt = witness.handle("start", "", None)["attempt"]
            first = witness.handle("pulse", attempt, None, press)
            last = witness.handle("pulse", attempt, None, press)
            witness.handle("sample", attempt, None)
        rows = [[1020, first["clock_us"], 1025, first["tag"]], [1140, last["clock_us"], 1145, last["tag"]]]
        body = {"marker": "owner-pointer-ok", "press": press, "pulses": rows,
                "hold": [1010, 1170], "before": [1001, 100, 1003], "after": [1200, 190, 1201]}
        for bad in ({**body, "press": "c" * 32}, {**body, "hold": [1010, 1145]}, {**body, "pulses": rows[::-1]}):
            try:
                witness.handle("save", attempt, bad)
            except ValueError:
                pass
            else:
                raise AssertionError("Owner accepted a crossed, late or reversed press observation")
            assert not witness.destination.exists()
        witness.handle("save", attempt, body)
        receipt = evidence["read_private_receipt"](witness.destination, 4096)
        assert receipt["controller_hold_us"] == [120, 140]
        assert "pulses" not in receipt and "press" not in receipt
    print("PASS: signed owner pointer samples matched one press and were discarded after bounded private readback.")


@contextmanager
def fusion_inventory_fixture(root, rows):
    root.mkdir()
    config = root / "inventory.json"
    ca = root / "fusion.pem"
    key = root / "fusion.key"
    user, password = "fixture-user", secrets.token_hex(16)
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-keyout", str(key), "-out", str(ca), "-subj", "/CN=Fusion fixture",
                    "-addext", "subjectAltName=IP:127.0.0.1"],
                   check=True, capture_output=True, timeout=10)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(ca, key)
    expected_auth = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
    vmx = {}
    records = []
    responses = {}
    calls = []
    for row in rows:
        lane = row["workspace"]
        vm = root / f"{lane}.vmwarevm" / "desktop.vmx"
        vm.parent.mkdir()
        vm.touch()
        vmx[lane] = str(vm)
        records.append({"id": "inventory-" + lane, "path": str(vm)})
        responses[f"/api/vms/inventory-{lane}/power"] = (200, {"power_state": "poweredOn"})
        responses[f"/api/vms/inventory-{lane}/ip"] = (200, {"ip": row["address"]})
    records.append({"id": "outside-scope", "path": str(root / "outside.vmx")})
    responses["/api/vms"] = (200, records)

    class Inventory(BaseHTTPRequestHandler):
        def do_GET(self):
            calls.append(self.path)
            status, data = responses.get(self.path, (404, {}))
            if self.headers.get("Authorization") != expected_auth or self.headers.get("Accept") != MEDIA_TYPE:
                status, data = 401, {}
            self.send_response(status)
            self.send_header("Content-Type", MEDIA_TYPE)
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())

        def log_message(self, *_args):
            pass

    with ExitStack() as resources:
        server = resources.enter_context(HTTPServer(("127.0.0.1", 0), Inventory))
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        resources.callback(thread.join)
        resources.callback(server.shutdown)
        settings = dict(root=str(root), port=server.server_port, ca_file=str(ca),
                        username=user, password=password, vmx=vmx)
        config.touch(mode=0o600)
        config.write_text(json.dumps(settings))
        yield config, settings, responses, records, calls, (user, password, expected_auth)


def test_fusion_inventory(root, check_guest_routes, rows):
    with fusion_inventory_fixture(root / "inventory-cli", rows) as (config, settings, responses, records, calls, hidden):
        def check(alpha, beta, **options):
            config.write_text(json.dumps({**settings, **options}))
            calls.clear()
            check_guest_routes(0 if alpha == beta == "matched" else 1, strict=True,
                               inventory=(config, alpha, beta), hidden=hidden)
            assert not any("outside-scope" in path for path in calls)

        check("matched", "matched")
        assert calls == ["/api/vms", "/api/vms/inventory-alpha/power", "/api/vms/inventory-alpha/ip",
                         "/api/vms/inventory-beta/power", "/api/vms/inventory-beta/ip"]
        beta_ip = "/api/vms/inventory-beta/ip"
        with patch.dict(responses, {beta_ip: (200, {"ip": rows[0]["address"]})}):
            check("matched", "guest_address_mismatch")
        with patch.dict(responses, {"/api/vms/inventory-beta/power": (200, {"power_state": "suspended"})}):
            check("matched", "vm_not_powered_on")
            assert beta_ip not in calls
        with patch.dict(responses, {"/api/vms": (200, [records[0], records[2]])}):
            check("matched", "vm_not_registered")
        with patch.dict(responses, {"/api/vms": (200, [records[0], {**records[1], "id": records[0]["id"]}])}):
            check("ambiguous_vm_identity", "ambiguous_vm_identity")
            assert calls == ["/api/vms"]
        check("access_refused", "access_refused", password="wrong-password")
        check("tls_unverified", "tls_unverified", ca_file=rows[0]["ca_file"])
        assert calls == []
        config.write_text(json.dumps(settings))
    check_guest_routes(1, strict=True, inventory=(config, "api_unavailable", "api_unavailable"))
    print("PASS: the owner preflight matched both Fusion records using loopback HTTPS GET only. "
          "Crossed addresses, suspended or missing VMs, duplicate IDs, refused auth, and unavailable TLS failed closed.")


def test_fusion_registration(root, rows):
    mount = root / "registration-mount"
    mount.mkdir()
    with fusion_inventory_fixture(mount / "Parallel Browser VMs", rows) as (config, settings, responses, records, calls, hidden):
        command = [sys.executable, "-B", str(Path(__file__).resolve()), "--owner-child",
                   "--check-fusion-registration", str(mount), "--fusion-inventory-config", str(config)]
        alpha_power = "/api/vms/inventory-alpha/power"
        beta_power = "/api/vms/inventory-beta/power"
        responses[alpha_power] = responses[beta_power] = (200, {"power_state": "poweredOff"})

        def check(code, alpha=None, beta=None, expected_calls=(), **options):
            config.write_text(json.dumps({**settings, **options}))
            calls.clear()
            result = subprocess.run(command, capture_output=True, text=True, timeout=7)
            assert result.returncode == code, result.stderr
            assert calls == list(expected_calls)
            assert not any(value in result.stdout + result.stderr
                           for value in (*hidden, str(root), "inventory-alpha", "inventory-beta"))
            if code == 2:
                assert not result.stdout
            else:
                assert json.loads(result.stdout) == {
                    "fusion_registration": {"alpha": alpha, "beta": beta},
                    "guest_boot_verified": False, "launch_authorized": False,
                }

        paths = ("/api/vms", alpha_power, beta_power)
        off = "registered_powered_off"
        check(0, off, off, paths)
        check(0, off, "unconfigured", paths[:2], vmx={"alpha": settings["vmx"]["alpha"]})
        with patch.dict(responses, {beta_power: (200, {"power_state": "suspended"})}):
            check(1, off, "registered_suspended", paths)
        with patch.dict(responses, {"/api/vms": (200, [records[0], records[2]])}):
            check(1, off, "vm_not_registered", paths[:2])
        with patch.dict(responses, {"/api/vms": (200, [records[0], {**records[1], "id": records[0]["id"]}])}):
            check(1, "ambiguous_vm_identity", "ambiguous_vm_identity", paths[:1])
        check(2, root=str(root))
        check(2, vmx=dict.fromkeys(("alpha", "beta"), settings["vmx"]["alpha"]))

        staging = [*command[:4], "--staging-only", str(mount), settings["vmx"]["alpha"],
                   "--staging-registration-config", str(config)]

        def staged_view(expected):
            with start_owner(staging, os.environ.copy(), stop_signal=signal.SIGINT) as url:
                for _ in range(2):
                    with urlopen(url + "status", timeout=4) as response:
                        raw = response.read()
                    assert not any(value.encode() in raw for value in (*hidden, str(root), "inventory-alpha"))
                    view = json.loads(raw)
                    assert view["fusion_registration_at_startup"] == {"alpha": expected, "beta": "unconfigured"}
                    assert view["workspaces"] == {"alpha": "staged", "beta": "unconfigured"}
                    assert not view["ready"] and not view["launch_authorized"] and not view["guest_inventory_queried"]
                request = Request(url + "fixture-lifecycle", method="POST", data=b'{"action":"Launch"}')
                try:
                    urlopen(request, timeout=3).close()
                except HTTPError as error:
                    assert error.code == 404
                else:
                    raise AssertionError("Staging enabled a launch")

        config.write_text(json.dumps({**settings, "vmx": {"alpha": settings["vmx"]["alpha"]}}))
        calls.clear()
        staged_view(off)
        assert calls == list(paths[:2])
        config.write_text(json.dumps({**settings, "vmx": {"alpha": settings["vmx"]["beta"]}}))
        calls.clear()
        staged_view("configuration_unavailable")
        assert not calls

    print("PASS: the owner CLI verified powered-off registrations for one or two staged bundles without guest IP queries, "
          "rejected the wrong or aliased directory, and kept Alpha's result visible with Beta suspended or missing.")
    print("PASS: the actual staging viewer queried the approved registration once, blocked writes and withheld inventory "
          "when its exact selection differed from the private config.")


def test_owner(chrome):
    service = runpy.run_path(str(ROOT / "fusion-guest-status.py"))
    display = runpy.run_path(str(ROOT / "linux-desktops.py"))
    worker = runpy.run_path(str(ROOT / "gui-guest.py"), init_globals=display)
    both_inputs = Barrier(2, timeout=6)
    entered = set()
    intervals = {}
    output = {}
    endpoints = {}
    endpoint_controls = {}
    with TemporaryDirectory(prefix="owned-paired-chromium-") as work, ExitStack() as resources:
        root = Path(work).resolve()
        profile = root / "private-peer"
        profile.mkdir(mode=0o700)
        evidence_dir = root / "evidence"
        evidence_dir.mkdir(mode=0o700)
        browser_port = resources.enter_context(headless_chrome(chrome, root)) if chrome else None
        config, db = root / "routes.json", root / "pairs.db"
        rows = []
        enrollments = {}
        boot_ids = {"alpha": UUID(int=1), "beta": UUID(int=2)}

        def guest(lane, variant, address, *, api_save=False, suffix="", after_first_action=None):
            scratch = root / ((lane + "-api-save" if api_save else lane) + suffix)
            scratch.mkdir(mode=0o700)
            enrollment = scratch / "enrollment"
            with socket.socket() as selected:
                selected.bind(("127.0.0.1", 0))
                api_port = selected.getsockname()[1]
            enroll_command = [sys.executable, "-B", str(ROOT / "fusion-owned-guest-enrollment.py"),
                              "--output", str(enrollment), "--workspace", lane,
                              "--inventory-id", "vm-" + lane, "--endpoint-id", "endpoint-" + lane,
                              "--address", address, "--port", str(api_port), "--days", "1"]
            result = subprocess.run(enroll_command, capture_output=True, text=True, timeout=12)
            assert result.returncode == 0, result.stderr
            assert json.loads(result.stdout) == {"workspace": lane, "enrollment": "prepared", "guest_route_verified": False}
            owner, guest_material = enrollment / "owner", enrollment / "guest"
            enrollments[lane] = owner / "route.json"
            assert {file.name for file in owner.iterdir()} == {"server.pem", "client.pem", "client.key", "route.json"}
            assert {file.name for file in guest_material.iterdir()} == {"server.pem", "server.key", "client.pem", "worker.json"}
            assert all(stat.S_IMODE(file.stat().st_mode) == 0o600 for folder in (owner, guest_material) for file in folder.iterdir())
            with patch.object(sys, "path", [str(ROOT), *sys.path]):
                load = runpy.run_path(str(ROOT / "fusion-owned-guest.py"))["load_enrollment"]
            options = load(guest_material)
            route, = json.loads((owner / "route.json").read_text())
            identity = {field: options[field] for field in ("workspace", "inventory_id", "endpoint_id")}
            assert all(route[field] == value for field, value in identity.items())
            assert (options["bind"], options["port"]) == (route["address"], route["port"]) == (address, api_port)
            if lane == "alpha":
                original = {file: file.read_bytes() for folder in (owner, guest_material) for file in folder.iterdir()}
                repeat = subprocess.run(enroll_command, capture_output=True, text=True, timeout=12)
                assert repeat.returncode == 1 and not repeat.stdout
                assert all(file.read_bytes() == content for file, content in original.items())
                invalid = scratch / "unapproved"
                enroll_command[enroll_command.index("--output") + 1] = str(invalid)
                enroll_command[enroll_command.index("--address") + 1] = "203.0.113.41"
                public = subprocess.run(enroll_command, capture_output=True, text=True, timeout=12)
                assert public.returncode == 1 and not public.stdout and not invalid.exists()
            proof = scratch / "proof"
            data = scratch / "data"
            data.mkdir(mode=0o700)
            session_id = secrets.token_hex(16)
            renders_input = bool(browser_port) and not api_save
            api = resources.enter_context(child([
                sys.executable, "-B", str(ROOT / "social-fixture.py"), variant, str(proof),
                *(["--api-save"] if api_save else []),
                *(["--capture-holds", session_id] if renders_input else []),
                "--workspace-data", str(data), "vm-" + lane, "endpoint-" + lane,
            ], cwd=scratch))
            resources.callback(api.terminate)
            port_file = proof.with_suffix(".port")
            port = int(wait_for(lambda: port_file.read_text() if port_file.is_file() else None))
            base = f"http://127.0.0.1:{port}/"
            with urlopen(base + "?edit=1", timeout=3):
                pass
            seen = []
            editor = None
            if renders_input:
                browser = resources.enter_context(child([
                    "node", str(HERE / "rendered-lane-self-test.mjs"), browser_port,
                    base + "?edit=1", worker["MIXED_TEXT"][variant],
                ], cwd=scratch))

                def from_browser():
                    assert select.select([browser.stdout], [], [], 6)[0], "Rendered workspace timed out"
                    return json.loads(browser.stdout.readline())

                editor = from_browser()
                geometry = {name: editor[name] for name in ("field", "save")}
                geometry["preview_sha256"] = hashlib.sha256(base64.b64decode(editor["image"])).hexdigest()
                (profile / f"{lane}-editor.json").write_text(json.dumps(geometry))

            def dispatch(action, observe_hold=None):
                seen.append(action)
                if editor is not None:
                    def browser_action(payload):
                        browser.stdin.write(json.dumps(payload).encode() + b"\n")
                        browser.stdin.flush()
                        assert from_browser() == {"ok": True}

                    kind = action.get("name")
                    if observe_hold and kind in ("click", "type"):
                        group = "pointer" if kind == "click" else "keyboard"
                        code = "primary" if kind == "click" else "Key" + action["value"][0].upper()
                        try:
                            with observe_hold(group, code):
                                browser_action({**action, "phase": "press"})
                                time.sleep(0.45 if kind == "click" else 0.50)
                        finally:
                            browser_action({**action, "phase": "release"})
                    else:
                        browser_action(action)
                    return
                if action.get("name") == "type":
                    assert action["value"] == worker["MIXED_TEXT"][variant]
                if action == {"name": "hotkey", "keys": "Ctrl+R"}:
                    with urlopen(base + "save", urlencode({"description": seen[1]["value"]}).encode(), timeout=3):
                        pass
                    with urlopen(base + "?edit=1", timeout=3):
                        pass

            def run(actions, *, observe_hold=None):
                begin = time.monotonic_ns()
                entered.add(lane)
                if after_first_action is None:
                    both_inputs.wait()

                def send(action):
                    dispatch(action, observe_hold)
                    if after_first_action is not None and len(seen) == 1:
                        after_first_action()

                saved = worker["run_fixture_input"](base + "fixture-api", variant, proof, send, actions)
                intervals[lane] = (begin, time.monotonic_ns())
                return saved

            listener = resources.enter_context(ExitStack())

            def open_endpoint(session):
                endpoint = listener.enter_context(service["fixture_server"](
                    ("127.0.0.1", api_port), options["cert"], options["key"], options["client_ca"],
                    identity={**identity, "session_id": session}, fixture_port=port,
                    api_first=True, proof=proof, run_fixture_input=run,
                    capture_frame=lambda: editor["image"] if editor is not None else base64.b64encode(fixture_png(800, 600, SHADES[lane])).decode(),
                    browser_clock=renders_input, observe_holds=renders_input, boot_id=lambda: boot_ids[lane],
                ))
                thread = Thread(target=endpoint.serve_forever, kwargs={"poll_interval": 0.05})
                thread.start()
                listener.callback(thread.join)
                listener.callback(endpoint.shutdown)
                endpoints[lane] = endpoint

            open_endpoint(session_id)
            endpoint_controls[lane] = (listener.close, lambda: open_endpoint(secrets.token_hex(16)))
            chat = Identity("codex", AUTHORITY, "fixture-chat-" + lane)
            rows.append({**route, "codex_authority": AUTHORITY, "codex_thread_id": chat.session})
            output[lane] = (proof, data, seen)

        for index, (lane, variant) in enumerate(VARIANTS.items(), 20):
            guest(lane, variant, f"192.168.58.{index}")
        executable = root / "codex"
        executable.write_text(f"#!{sys.executable} -B\nimport sys\nsys.path.insert(0, {str(HERE)!r})\n"
                              "from paired_chromium_owner_self_test import provider\nprovider()\n")
        executable.chmod(0o700)
        env = dict(os.environ, PATH=f"{root}{os.pathsep}{os.environ.get('PATH', os.defpath)}")
        test_prepare_routes(root, env, config, enrollments, rows)
        command = [sys.executable, "-B", str(Path(__file__).resolve()), "--owner-child", "--codex-home", str(profile),
                   "--authority", AUTHORITY, "--guest-status-config", str(config), "--pairing-db", str(db),
                   "--evidence-dir", str(evidence_dir)]

        def check_guest_routes(expected, alpha="verified", beta="verified", *,
                               peer_trust=("peer_rejected", "peer_rejected"), boots=None, strict=False,
                               inventory=None, hidden=()):
            flags = ["--require-distinct-guest-boots"] if strict else []
            if inventory is not None:
                flags.extend(("--fusion-inventory-config", str(inventory[0])))
            run = subprocess.run([*command[:4], "--guest-status-config", str(config), "--check-guest-routes", *flags],
                                 env=env, capture_output=True, text=True, timeout=8)
            assert run.returncode == expected, (run.stdout, run.stderr)
            assert not any(value in run.stdout + run.stderr for value in
                           ("fixture-chat-", "endpoint-", str(root), AUTHORITY, "inventory-alpha",
                            "inventory-beta", *(row["address"] for row in rows), *hidden))
            report = json.loads(run.stdout)
            assert report["workspaces"] == {"alpha": alpha, "beta": beta}, report
            assert report["peer_client_trust"] == dict(zip(VARIANTS, peer_trust)), report
            assert report["paired_client_isolation_verified"] is (
                alpha == beta == "verified" and peer_trust == ("peer_rejected", "peer_rejected"))
            assert report["saved_fixture_readback"] == {
                lane: False for lane, result in report["workspaces"].items() if result == "verified"
            }
            assert report["codex_binding_verified"] is False and report["guest_input_verified"] is False
            if boots is None:
                boots = ("not_applicable" if "unconfigured" in (alpha, beta)
                         else "distinct_boots" if report["paired_client_isolation_verified"] else "unconfirmed")
            assert report["paired_linux_boots"] == boots, report
            assert all(str(boot_id) not in run.stdout for boot_id in boot_ids.values())
            if inventory is not None:
                assert report["fusion_inventory"] == dict(zip(VARIANTS, inventory[1:])), report

        check_guest_routes(0, strict=True)
        test_fusion_inventory(root, check_guest_routes, rows)
        test_fusion_registration(root, rows)
        with patch.dict(boot_ids, beta=boot_ids["alpha"]):
            check_guest_routes(1, boots="same_boot")
            check_guest_routes(1, boots="same_boot", strict=True)
        sample_boot = endpoints["beta"].boot_identity
        first, second = sample_boot("3" * 32), sample_boot("4" * 32)
        assert first["digest"] != second["digest"] and str(boot_ids["beta"]) not in json.dumps(first)
        with patch.object(endpoints["beta"], "boot_identity", lambda challenge: {**sample_boot(challenge), "challenge": "5" * 32}):
            check_guest_routes(1, boots="unconfirmed", strict=True)
        with patch.object(endpoints["beta"], "boot_identity", lambda challenge: {**sample_boot(challenge), "session_id": "stale"}):
            check_guest_routes(1, boots="unconfirmed", strict=True)
        with patch.object(endpoints["beta"], "boot_identity", None):
            check_guest_routes(0, boots="unconfirmed")
            check_guest_routes(1, boots="unconfirmed", strict=True)
        config.write_text(json.dumps(rows[:1]))
        check_guest_routes(0, beta="unconfigured", peer_trust=("not_applicable", "not_applicable"))
        check_guest_routes(1, beta="unconfigured", peer_trust=("not_applicable", "not_applicable"), strict=True)
        beta = rows[1]
        config.write_text(json.dumps(rows[1:]))
        check_guest_routes(0, alpha="unconfigured", peer_trust=("not_applicable", "not_applicable"))
        transport_rows = [{key: value for key, value in row.items() if not key.startswith("codex_")} for row in rows]
        config.write_text(json.dumps(transport_rows))
        check_guest_routes(0)
        missing_client = {key: val for key, val in beta.items() if key not in ("client_cert", "client_key")}
        config.write_text(json.dumps([rows[0], missing_client]))
        check_guest_routes(1, beta="client_material_missing", peer_trust=("unconfirmed", "unconfirmed"))
        for key in ("client_key", "ca_file"):
            config.write_text(json.dumps([rows[0], dict(beta, **{key: str(root / "absent-tls.pem")})]))
            check_guest_routes(1, beta="tls_material_unavailable", peer_trust=("unconfirmed", "unconfirmed"))
        crossed_client = dict(beta, client_cert=rows[0]["client_cert"], client_key=rows[0]["client_key"])
        config.write_text(json.dumps([rows[0], crossed_client]))
        check_guest_routes(1, beta="tls_unverified", peer_trust=("peer_accepted", "unconfirmed"))
        with socket.socket() as unserved:
            unserved.bind(("127.0.0.1", 0))
            config.write_text(json.dumps([rows[0], dict(beta, port=unserved.getsockname()[1])]))
            check_guest_routes(1, beta="unreachable", peer_trust=("peer_rejected", "unconfirmed"))
        beta_proof = output["beta"][0]
        beta_server_key = beta_proof.parent / "enrollment/guest/server.key"
        with ExitStack() as no_client_certificate:
            endpoint = no_client_certificate.enter_context(service["fixture_server"](
                ("127.0.0.1", 0), Path(beta["ca_file"]), beta_server_key, None,
                identity=dict(endpoints["beta"].identity), fixture_port=int(beta_proof.with_suffix(".port").read_text()),
            ))
            capture = endpoint.capture
            endpoint.capture = lambda: {**capture(), "api_first_enabled": True}
            thread = Thread(target=endpoint.serve_forever, kwargs={"poll_interval": 0.05})
            thread.start()
            no_client_certificate.callback(thread.join)
            no_client_certificate.callback(endpoint.shutdown)
            config.write_text(json.dumps([rows[0], dict(beta, port=endpoint.server_port)]))
            check_guest_routes(1, beta="client_certificate_requirement_unverified",
                               peer_trust=("peer_rejected", "unconfirmed"))
        shared_trust = root / "shared-test-trust.pem"
        shared_trust.write_bytes(Path(rows[0]["client_cert"]).read_bytes() + Path(beta["client_cert"]).read_bytes())
        with ExitStack() as shared_client_certificates:
            endpoint = shared_client_certificates.enter_context(service["fixture_server"](
                ("127.0.0.1", 0), Path(beta["ca_file"]), beta_server_key, shared_trust,
                identity=dict(endpoints["beta"].identity), api_first=True, proof=beta_proof,
                fixture_port=int(beta_proof.with_suffix(".port").read_text()),
            ))
            thread = Thread(target=endpoint.serve_forever, kwargs={"poll_interval": 0.05})
            thread.start()
            shared_client_certificates.callback(thread.join)
            shared_client_certificates.callback(endpoint.shutdown)
            config.write_text(json.dumps([rows[0], dict(beta, port=endpoint.server_port)]))
            check_guest_routes(1, peer_trust=("peer_rejected", "peer_accepted"))
            assert not endpoint.api_attempted and endpoint.input_grant is None
        config.write_text(json.dumps(rows))
        beta_identity = endpoints["beta"].identity
        original_session = beta_identity["session_id"]
        try:
            beta_identity["session_id"] = endpoints["alpha"].identity["session_id"]
            check_guest_routes(1, "aliased_guest_session", "aliased_guest_session")
        finally:
            beta_identity["session_id"] = original_session
        assert not db.exists() and all(not item.api_attempted for item in endpoints.values())
        print("PASS: the read-only owner route check distinguished unreachable, wrong TLS, missing client auth and "
              "aliased sessions, and admitted independent first-lane setup without Codex or guest input.")
        print("PASS: both private TLS routes rejected the other lane's certificate. When Beta trusted both clients, "
              "both ordinary status reads still verified and the paired preflight failed without dispatching input.")
        print("PASS: strict TLS route preflight verified distinct reported boots and refused identical, stale, crossed or missing samples.")
        print("PASS: generated owner and guest files connected both owned fixtures and refused replacement or a non-private address.")

        assignments = root / "assigned.json"
        assignments.touch(mode=0o600)
        check_mode = profile / "chat-check-mode.json"
        checked = profile / "chat-check-closed"
        chat_check = [sys.executable, "-B", str(HERE / "paired_chromium_owner.py"),
                      "--codex-home", str(profile), "--check-chats", str(assignments)]

        def check_chats(phases, expected, code, *, account_changed=False):
            assignments.write_text(json.dumps({lane: "fixture-chat-" + lane for lane in phases}))
            check_mode.write_text(json.dumps({"lanes": phases, "account_changed": account_changed}))
            checked.unlink(missing_ok=True)
            try:
                result = subprocess.run(chat_check, env=env, capture_output=True, text=True, timeout=9)
            finally:
                check_mode.unlink()
            assert result.returncode == code and checked.is_file(), (result.stdout, result.stderr)
            assert not any(value in result.stdout + result.stderr for value in
                           ("fixture-chat-", "synthetic@example.invalid", "owner-fixture-", str(root)))
            if code == 2:
                assert not result.stdout and "account changed" in result.stderr
            else:
                assert json.loads(result.stdout) == {"workspaces": expected, "account_verified": True,
                    "fixture_tool_registration": "unverified", "guest_binding_verified": False}

        check_chats({"alpha": "idle"}, {"alpha": "idle", "beta": "unconfigured"}, 0)
        check_chats({"alpha": "idle", "beta": "notLoaded"}, {"alpha": "idle", "beta": "stored_unloaded"}, 0)
        check_chats({"alpha": "restricted", "beta": "active"}, {"alpha": "direct_input_disabled", "beta": "busy"}, 1)
        check_chats({"alpha": "crossed", "beta": "ephemeral"}, {"alpha": "unavailable", "beta": "unavailable"}, 1)
        check_chats({"alpha": "idle"}, None, 2, account_changed=True)
        assignments.write_text('{"alpha":"fixture-chat-alpha","beta":"fixture-chat-alpha"}')
        checked.unlink()
        duplicate = subprocess.run(chat_check, env=env, capture_output=True, text=True, timeout=9)
        assert duplicate.returncode == 2 and not duplicate.stdout and not checked.exists()
        assert not db.exists() and all(not item.api_attempted for item in endpoints.values())
        print("PASS: the exact chat preflight reported idle and unloaded stored chats, refused crossed, ephemeral, "
              "busy, restricted and duplicate assignments or an account change, and never resumed a chat or started a turn.")

        first_config = root / "first-startup-route.json"
        first_config.touch(mode=0o600)
        first_config.write_text(json.dumps(rows[:1]))
        first_db = root / "first-startup-pairing.db"
        managed = profile / "managed-mode"
        managed.touch()
        try:
            with fusion_inventory_fixture(root / "first-startup-inventory", rows[:1]) as startup:
                startup_config, _, startup_responses, _, startup_calls, startup_private = startup
                first_owner = [*command[:-2], "--manage-pairings", "--fusion-inventory-config", str(startup_config)]
                first_owner[first_owner.index("--guest-status-config") + 1] = str(first_config)
                first_owner[first_owner.index("--pairing-db") + 1] = str(first_db)
                with start_owner(first_owner, env) as startup_url:
                    with urlopen(startup_url + "browser-controls", timeout=3) as response:
                        token = json.load(response)["token"]

                    def first_post(path, code=200, *, origin=None, revision=None, data=b""):
                        headers = {"Origin": origin or startup_url.rstrip("/"), "X-Owner-Action": token}
                        if revision is not None:
                            headers["X-Owner-Pairing-Revision"] = revision
                        request = Request(startup_url + path, data=data, method="POST", headers=headers)
                        try:
                            with urlopen(request, timeout=5) as response:
                                assert response.status == code
                                return response.read()
                        except HTTPError as error:
                            assert error.code == code

                    def first_status(guest, fusion, chat):
                        body = first_post("browser-check-startup")
                        for value in (*startup_private, "fixture-chat-alpha", "inventory-alpha", rows[0]["address"], str(root)):
                            assert value.encode() not in body
                        assert json.loads(body) == {"workspaces": {
                            "alpha": {"guest": guest, "fusion": fusion, "chat": chat},
                            "beta": dict.fromkeys(("guest", "fusion", "chat"), "unconfigured"),
                        }}

                    before = first_db.read_bytes()
                    first_post("browser-check-startup", 403, origin="http://127.0.0.1:1")
                    first_post("browser-check-startup", 400, data=b'{"workspace":"beta"}')
                    assert not startup_calls
                    with patch.dict(startup_responses, {"/api/vms/inventory-alpha/power": (
                        200, {"power_state": "poweredOff"},
                    )}):
                        first_status("verified", "vm_not_powered_on", "unattached")
                    with patch.dict(endpoints["alpha"].identity, endpoint_id="crossed-endpoint"):
                        first_status("owned_capability_unverified", "matched", "unattached")
                    first_status("verified", "matched", "unattached")
                    assert first_db.read_bytes() == before
                    if browser_port:
                        with click_rendered_buttons(browser_port, startup_url.rstrip("/"), "startup-alpha"):
                            pass
                    assert all(not item.api_attempted for item in endpoints.values()) and not entered
                    first_post("browser-pair-alpha")
                    with urlopen(startup_url + "browser-controls", timeout=3) as response:
                        revision = json.load(response)["pairings"]["alpha"]["revoke_token"]
                    first_post("browser-attach-alpha", revision=revision)
                    attached = first_db.read_bytes()
                    first_status("verified", "matched", "attached_idle")
                    assert first_db.read_bytes() == attached
                    assert not any("inventory-beta" in request for request in startup_calls)
                    assert all(not item.api_attempted for item in endpoints.values()) and not entered
        finally:
            managed.unlink()
        print("PASS: the Alpha startup check distinguished a powered-off VM, a wrong guest route, and an unattached chat. "
              "The attached readback left the registry unchanged and never requested Beta or guest input.")

        test_dashboard_pairings(command, env, profile, root / "managed.db", browser_port)
        assert all(not item.api_attempted for item in endpoints.values())

        def pair(lane, outcome, *, fault=None):
            mode = profile / "pair-command.json"
            mode.write_text(json.dumps({"lane": lane, "fault": fault}))
            try:
                result = subprocess.run([*command[:-2], "--pair", lane], env=env, capture_output=True, text=True, timeout=9)
            finally:
                mode.unlink()
            assert not any(value in result.stdout + result.stderr for value in
                           ("synthetic@example.invalid", "owner-fixture-", "synthetic-workspace", "fixture-chat-", str(root)))
            if outcome is None:
                assert result.returncode == 2 and not result.stdout, result
            else:
                assert result.returncode == 0, result.stderr
                assert json.loads(result.stdout) == {"workspace": lane, "pairing": outcome, "provider_tool_use_verified": False}

        pair("alpha", None, fault="signed_out")
        pair("alpha", None, fault="crossed_chat")
        pair("alpha", None, fault="direct_input_disabled")
        alpha_identity = endpoints["alpha"].identity
        alpha_endpoint = alpha_identity["endpoint_id"]
        alpha_identity["endpoint_id"] = "crossed-endpoint"
        pair("alpha", None)
        alpha_identity["endpoint_id"] = alpha_endpoint
        assert not db.exists() and all(not item.api_attempted for item in endpoints.values())
        pair("alpha", "paired")
        alpha = Identity("codex", AUTHORITY, "fixture-chat-alpha")
        with closing(Registry(db, read_only=True)) as reader:
            original_revision = reader.revision(alpha, "alpha", "vm-alpha", endpoint="endpoint-alpha")
        pair("alpha", "already_paired")
        pair("beta", "paired")
        assert stat.S_IMODE(db.stat().st_mode) == 0o600
        assert not any(value in db.read_bytes() for value in
                       (b"synthetic@example.invalid", b"owner-fixture-selected", b"synthetic-workspace"))
        registry = resources.enter_context(closing(Registry(db)))
        assert registry.revision(alpha, "alpha", "vm-alpha", endpoint="endpoint-alpha") == original_revision
        probe_mode = profile / "chat-tool-probe"
        registry_before_probe = db.read_bytes()
        for scenario in ("complete", "partial"):
            probe_mode.write_text(scenario)
            try:
                observed_tools = subprocess.run([*command[:-2], "--check-chat-tools", "alpha"],
                                                env=env, capture_output=True, text=True, timeout=8)
            finally:
                probe_mode.unlink()
            complete = scenario == "complete"
            assert observed_tools.returncode == (0 if complete else 1), observed_tools.stderr
            assert json.loads(observed_tools.stdout) == {"workspace": "alpha", "tool_calls_verified": complete,
                "observed": {API_FIRST_TOOL: True, FIXTURE_PREVIEW_TOOL: True, FIXTURE_INPUT_TOOL: complete}}
            assert not any(value in observed_tools.stdout + observed_tools.stderr for value in
                           ("fixture-chat-", "endpoint-", "owned-probe-turn", str(root)))
            assert db.read_bytes() == registry_before_probe
            assert not entered and all(not item.api_attempted and item.input_grant is None for item in endpoints.values())
        print("PASS: the exact existing chat probe verified three tool calls or reported a missing call, "
              "rejected pre-start, crossed, replayed and approval requests, and never contacted a guest.")
        changed_account = profile / "changed-account"
        changed_account.touch()
        try:
            pair("alpha", None)
            with start_owner(command, env) as mismatch_url:
                with urlopen(mismatch_url + "browser-runs", timeout=3) as response:
                    mismatch = json.load(response)["workspaces"]
                assert set(mismatch) == set(VARIANTS) and all(state["state"] == "unavailable" for state in mismatch.values())
        finally:
            changed_account.unlink()
        update_mode = profile / "account-update-mode"
        update_mode.touch()
        with start_owner(command, env) as update_url:
            def owner_state():
                with urlopen(update_url + "browser-runs", timeout=3) as response:
                    return json.load(response)

            running_state = owner_state()
            assert all(lane["can_check"] for lane in running_state["workspaces"].values())
            (profile / "account-update").touch()
            wait_for(lambda: all(lane["state"] == "unavailable" for lane in owner_state()["workspaces"].values()))
            request = Request(update_url + "browser-run-alpha", data=b"", method="POST", headers={
                "Origin": update_url.rstrip("/"), "X-Owner-Action": running_state["token"],
            })
            try:
                urlopen(request, timeout=3).close()
            except HTTPError as error:
                assert error.code == 409
            else:
                raise AssertionError("An account update left the old route accepting input")
        update_mode.unlink()
        assert all(not item.api_attempted for item in endpoints.values())
        with fusion_inventory_fixture(root / "inventory-dispatch", rows) as dispatch_inventory:
            config_path, _, responses, records, calls, _ = dispatch_inventory
            drift_file = profile / "fusion-drift"
            owner_command = [*command, "--require-distinct-guest-boots", "--fusion-inventory-config", str(config_path)]
            crossed = {"/api/vms/inventory-beta/ip": (200, {"ip": rows[0]["address"]})}
            replacement = {
                "/api/vms": (200, [records[0], {**records[1], "id": "replacement-beta"}, records[2]]),
                "/api/vms/replacement-beta/power": responses["/api/vms/inventory-beta/power"],
                "/api/vms/replacement-beta/ip": responses["/api/vms/inventory-beta/ip"],
            }
            for phase, drift, expected in (
                ("api", crossed, "guest_address_mismatch"),
                ("input", crossed, "guest_address_mismatch"),
                ("api", replacement, "assignment_changed"),
                ("input", replacement, "assignment_changed"),
            ):
                drift_file.write_text(phase)
                try:
                    with start_owner(owner_command, env) as dispatch_url:
                        def state(path):
                            with urlopen(dispatch_url + path, timeout=3) as response:
                                return json.load(response)

                        token = state("browser-controls")["token"]
                        request = Request(dispatch_url + "browser-run-pair", data=b"", method="POST", headers={
                            "Origin": dispatch_url.rstrip("/"), "X-Owner-Action": token,
                        })
                        with urlopen(request, timeout=3) as response:
                            assert json.load(response) == {"accepted": True}
                        wait_for(lambda: (profile / "both-started").is_file())
                        assert state("browser-controls")["fusion_inventory"] == dict.fromkeys(VARIANTS, "matched")
                        if phase == "input":
                            (profile / "release").touch()
                            wait_for(lambda: state("browser-controls")["paired_input_waiting"] is True)
                            assert all(item.api_attempted and item.previewed_input_grant for item in endpoints.values())
                        calls.clear()
                        with patch.dict(responses, drift):
                            (profile / ("release" if phase == "api" else "release-beta-input")).touch()
                            wait_for(lambda: all(row["state"] == "inconclusive"
                                                 for row in state("browser-runs")["workspaces"].values()))
                            assert state("browser-controls")["fusion_inventory"] == {
                                "alpha": "matched", "beta": expected,
                            }
                        assert calls.count("/api/vms") == (2 if phase == "api" else 1)
                        assert all(item.api_attempted is (phase == "input") for item in endpoints.values())
                        if phase == "input":
                            assert all(item.input_grant is item.previewed_input_grant and item.input_grant
                                       for item in endpoints.values())
                        assert not entered and not list(evidence_dir.iterdir())
                        for proof, data, seen in output.values():
                            assert not seen and not proof.exists()
                            assert json.loads((data / "fixture-profile.json").read_text())["description"] is None
                finally:
                    for name in ("both-started", "release", "release-beta-input"):
                        (profile / name).unlink(missing_ok=True)
                    # Re-arm only the disposable test workers for the independent success case.
                    for item in endpoints.values():
                        item.api_attempted = False
                        item.input_grant = item.previewed_input_grant = None
            drift_file.unlink()
        print("PASS: a Fusion route changed after paired admission. Both API POSTs were withheld before the write, "
              "and a later drift after both previews withheld both input batches at one shared check.")
        print("PASS: replacement of Fusion registration at the same VMX and address withheld both API and cursor writes.")
        inventory = resources.enter_context(fusion_inventory_fixture(root / "inventory-viewer", rows))
        with start_owner([
            *command, "--require-distinct-guest-boots", "--fusion-inventory-config", str(inventory[0]),
        ], env) as url:
            _, _, inventory_responses, vm_records, inventory_calls, inventory_private = inventory
            replacement = {
                "/api/vms": (200, [vm_records[0], {**vm_records[1], "id": "replacement-beta"}, vm_records[2]]),
                "/api/vms/replacement-beta/power": inventory_responses["/api/vms/inventory-beta/power"],
                "/api/vms/replacement-beta/ip": inventory_responses["/api/vms/inventory-beta/ip"],
            }
            origin = url.rstrip("/")

            def get(path):
                with urlopen(url + path, timeout=3) as response:
                    return response.read()

            def runs():
                raw = get("browser-runs")
                assert not any(value in raw for value in (b"fixture-chat-", b"fixture-turn-", b"fixture-desktop-"))
                return json.loads(raw)["workspaces"]

            token = json.loads(get("browser-runs"))["token"]

            def post(path, code, *, action_token=token, data=b"", run_request=""):
                request = Request(url + path, data=data, method="POST",
                                  headers={"Origin": origin, "X-Owner-Action": action_token, "X-Owner-Run": run_request})
                try:
                    with urlopen(request, timeout=3) as response:
                        assert response.status == code
                        return json.load(response)
                except HTTPError as error:
                    assert error.code == code

            def click(lane, code, **kwargs):
                post("browser-run-" + lane, code, **kwargs)

            def stale_export():
                assert json.loads(get("browser-runs"))["evidence"]["state"] == "ready"
                identity = endpoints["alpha"].identity
                original = identity["session_id"]
                identity["session_id"] = secrets.token_hex(16)
                try:
                    post("browser-evidence", 409)
                    assert not list(evidence_dir.glob("paired-browser-*.json"))
                finally:
                    identity["session_id"] = original
                with patch.dict(boot_ids, beta=boot_ids["alpha"]):
                    post("browser-evidence", 409)
                    assert not list(evidence_dir.glob("paired-browser-*.json"))
                with patch.object(endpoints["beta"], "boot_identity", None):
                    post("browser-evidence", 409)
                    assert not list(evidence_dir.glob("paired-browser-*.json"))
                with patch.dict(inventory_responses, replacement):
                    post("browser-evidence", 409)
                    assert not list(evidence_dir.glob("paired-browser-*.json"))
                    assert json.loads(get("browser-controls"))["fusion_inventory"] == {
                        "alpha": "matched", "beta": "assignment_changed",
                    }
                assert all(item["state"] == "passed" for item in runs().values())

            page = get("")
            assert b"Run Alpha fixture" in page and b"Run Beta fixture" in page and b"Save paired input evidence" in page
            assert b"Fusion routes will be checked when a run is requested." in page
            assert b"Approve Alpha pairing" not in page
            post("browser-pair-alpha", 404)
            assert b"/browser-controls" in get("browser-workflow.js")
            alpha_capture = endpoints["alpha"].capture
            alpha_started, allow_alpha = Event(), Event()

            def block_alpha_status():
                alpha_started.set()
                if not allow_alpha.wait(timeout=5):
                    raise OSError("Test delayed Alpha until its status request expired")
                return alpha_capture()

            endpoints["alpha"].capture = block_alpha_status
            try:
                with ThreadPoolExecutor(max_workers=1) as updater:
                    alpha_view = updater.submit(get, "browser-lane-alpha")
                    try:
                        assert alpha_started.wait(timeout=2)
                        beta_view = json.loads(get("browser-lane-beta"))
                        assert beta_view["guest"]["workspaces"] == {"beta": "verified"}
                        assert set(beta_view["guest"]["previews"]) == {"beta"}
                        assert beta_view["workflow"]["can_check"]
                        assert "workspaces" not in json.loads(get("browser-controls"))
                        if browser_port:
                            with click_rendered_buttons(browser_port, origin, "isolated-dashboard"):
                                pass
                    finally:
                        allow_alpha.set()
                    assert "beta" not in json.loads(alpha_view.result(timeout=3))["guest"]["workspaces"]
            finally:
                endpoints["alpha"].capture = alpha_capture
            assert all(not item.api_attempted for item in endpoints.values())
            print("PASS: Beta's scoped frame and owner check remained available during a held Alpha status read.")
            assert all(item["can_check"] for item in runs().values())
            assert post("browser-read-alpha", 200) == {"readback": "unverified"}
            post("browser-read-alpha", 403, action_token="wrong")
            post("browser-read-alpha", 400, data=b'{"workspace":"beta"}')
            assert all(not item.api_attempted for item in endpoints.values())
            click("alpha", 403, action_token="wrong")
            click("alpha", 400, data=b'{"workspace":"beta"}')
            post("browser-run-pair", 403, action_token="wrong")
            post("browser-run-pair", 400, data=b'{"workspace":"alpha"}')
            assert inventory_calls == []

            def inventory_state(expected):
                body = get("browser-controls")
                assert not any(value.encode() in body for value in (*inventory_private, str(root), "inventory-beta",
                                                                    *(row["address"] for row in rows)))
                assert json.loads(body)["fusion_inventory"] == {"alpha": "matched", "beta": expected}

            with patch.dict(inventory_responses, {"/api/vms/inventory-beta/ip": (200, {"ip": rows[0]["address"]})}):
                if browser_port:
                    with click_rendered_buttons(browser_port, origin, "fusion-crossed"):
                        pass
                else:
                    post("browser-run-pair", 409)
                inventory_state("guest_address_mismatch")
                click("beta", 409)
                assert runs()["alpha"]["can_check"]
                assert post("browser-read-alpha", 200) == {"readback": "unverified"}
            with patch.dict(inventory_responses, {"/api/vms": (200, [vm_records[0], vm_records[2]])}):
                post("browser-run-pair", 409)
                inventory_state("vm_not_registered")
            beta_vmx = Path(vm_records[1]["path"])
            beta_vmx.unlink()
            try:
                inventory_calls.clear()
                post("browser-run-pair", 409)
                inventory_state("vm_config_unavailable")
                assert not any("inventory-beta" in request for request in inventory_calls)
            finally:
                beta_vmx.touch()
            assert all(not item.api_attempted for item in endpoints.values()) and not entered
            print("PASS: the owner GUI reported crossed or missing Fusion Beta inventory and queued neither pair nor Beta. "
                  "Alpha's independent read remained available.")
            beta_identity = endpoints["beta"].identity
            original = beta_identity["endpoint_id"]
            beta_identity["endpoint_id"] = "crossed-endpoint"
            try:
                post("browser-run-pair", 409)
                assert not any(item.api_attempted for item in endpoints.values())
                assert all(item["can_check"] for item in runs().values())
            finally:
                beta_identity["endpoint_id"] = original
            with patch.dict(boot_ids, beta=boot_ids["alpha"]):
                post("browser-run-pair", 409)
                assert json.loads(get("browser-controls"))["paired_linux_boots"] == "same_boot"
                if browser_port:
                    with click_rendered_buttons(browser_port, origin, "boot-shared"):
                        pass
            with patch.object(endpoints["beta"], "boot_identity", None):
                post("browser-run-pair", 409)
                assert json.loads(get("browser-controls"))["paired_linux_boots"] == "unconfirmed"
            assert all(item["can_check"] for item in runs().values())
            assert not any(item.api_attempted for item in endpoints.values()) and not entered
            post("browser-evidence", 403, action_token="wrong")
            post("browser-evidence", 400, data=b'{"path":"unexpected.json"}')
            post("browser-evidence", 409)
            click_context = (click_rendered_buttons(browser_port, origin, "browser-evidence", before_save=stale_export)
                             if browser_port else nullcontext())
            with click_context:
                if not browser_port:
                    post("browser-run-pair", 200)
                wait_for(lambda: (profile / "both-started").is_file())
                inventory_state("matched")
                assert json.loads(get("browser-controls"))["paired_linux_boots"] == "distinct_boots"
                assert all(item["state"] == "checking" for item in runs().values())
                assert all(not item["can_read_saved"] for item in runs().values())
                post("browser-read-alpha", 409)
                click("alpha", 409)
                post("browser-run-pair", 409)
                (profile / "release").touch()
                wait_for(lambda: json.loads(get("browser-runs"))["paired_input_waiting"] is True)
                assert not entered, "The first batch arrived at a guest before the second one was ready"
                (profile / "release-beta-input").touch()
                wait_for(lambda: all(item["state"] == "passed" for item in runs().values()))
            evidence_public = json.loads(get("browser-runs"))["evidence"]
            captured = None
            host_file = None
            if browser_port:
                assert evidence_public["state"] == "saved"
                captured, = evidence_dir.glob("paired-browser-*.json")
                host_file, = evidence_dir.glob("host-pointer-*.json")
                assert captured.name == evidence_public["file"]
                assert stat.S_IMODE(captured.stat().st_mode) == stat.S_IMODE(host_file.stat().st_mode) == 0o600
                host_original = host_file.read_bytes()
                post("browser-host-start", 409)
                assert host_file.read_bytes() == host_original
                before_duplicate = captured.read_bytes()
                assert json.loads(before_duplicate)["paired_linux_boots"] == "distinct_boots"
                fusion_seals = json.loads(before_duplicate)["fusion_assignment_seals"]
                assert set(fusion_seals) == set(VARIANTS) and len(set(fusion_seals.values())) == 2
                assert all(str(identifier).encode() not in before_duplicate for identifier in boot_ids.values())
                post("browser-evidence", 409)
                assert list(evidence_dir.glob("paired-browser-*.json")) == [captured] and captured.read_bytes() == before_duplicate
                assert not any(value in before_duplicate for value in (
                    b"fixture-chat-", b"endpoint-", b"input_grant", b"png_base64", b"inventory-alpha", b"inventory-beta",
                    str(root).encode(), *(row["address"].encode() for row in rows),
                ))
            else:
                assert evidence_public == {"state": "waiting", "file": None}
                post("browser-evidence", 409)
                assert not list(evidence_dir.iterdir())
            overlap = min(end for _, end in intervals.values()) - max(begin for begin, _ in intervals.values())
            assert overlap > 0
            for lane, (proof, data, seen) in output.items():
                expected = worker["MIXED_TEXT"][VARIANTS[lane]]
                assert len(seen) == 4 and proof.read_text() == "saved-and-reopened: " + expected
                saved = json.loads((data / "fixture-profile.json").read_text())
                assert saved["endpoint_id"] == "endpoint-" + lane and saved["description"] == expected
            state = json.loads(get("status"))
            assert {lane: v["state"] for lane, v in state["recent_api_attempts"].items()} == dict.fromkeys(VARIANTS, "gui_saved")
            assert not state["launch_authorized"] and not state["readiness"]["live_acceptance_verified"]
            endpoints["alpha"].identity["session_id"] = "fixture-desktop-alpha-restarted"
            assert runs()["alpha"]["state"] == "recheck_saved" and runs()["beta"]["state"] == "passed"
        assert (profile / "closed").is_file()
        if captured is not None:
            (profile / "reopen-review-mode").touch()
            # Both fixtures report fresh boots and sessions under the original bindings.
            boot_ids.update(alpha=UUID(int=3), beta=UUID(int=4))
            endpoints["beta"].identity["session_id"] = "fixture-desktop-beta-restarted"
            for endpoint in endpoints.values():
                endpoint.api_attempted = False
            saved_contents = {data: (data / "fixture-profile.json").read_bytes() for _, data, _ in output.values()}
            unguarded_reopen = [*command[:-2], "--reopen-evidence", str(captured)]
            reopen_command = [*command[:-2], "--fusion-inventory-config", str(inventory[0]),
                              "--reopen-evidence", str(captured)]
            timing_options = ["--clock-allowances-us", "5000", "5000",
                              "--host-witness", str(host_file), "--host-allowance-us", "5000"]
            incomplete = subprocess.run([*reopen_command, *timing_options[:-2]], cwd=root, env=env,
                                        capture_output=True, text=True, timeout=6)
            assert incomplete.returncode == 2 and not incomplete.stdout and "together" in incomplete.stderr
            with start_owner([*reopen_command, "--host-witness", str(host_file)], env) as url:
                origin = url.rstrip("/")
                direct_token = json.loads(get("browser-controls"))["token"]
                direct_reopen = post("browser-check-reopen", 200, action_token=direct_token)
                assert direct_reopen["workspaces"] == dict.fromkeys(VARIANTS, "verified")
                assert direct_reopen["paired_linux_boots"] == "distinct_boots"
                assert direct_reopen["paired_fusion_assignments"] == "matched"
                assert "browser_component" not in direct_reopen["timing_review"]
                direct_bounds = direct_reopen["timing_review"]["host_controller_review"]["overlap_lower_bound_us"]
                assert set(direct_bounds) == {"pointer", "keyboard"} and all(value > 0 for value in direct_bounds.values())
                assert not direct_reopen["timing_review"]["live_acceptance_verified"]
                with patch.dict(boot_ids, beta=boot_ids["alpha"]):
                    assert post("browser-check-reopen", 200, action_token=direct_token) == {
                        "workspaces": direct_reopen["workspaces"], "paired_linux_boots": "same_boot", "timing_review": None,
                        "paired_fusion_assignments": "matched",
                    }
                    with click_rendered_buttons(browser_port, origin, "browser-reopen-shared-boot"):
                        pass
                with patch.object(endpoints["beta"], "boot_identity", None):
                    assert post("browser-check-reopen", 200, action_token=direct_token) == {
                        "workspaces": direct_reopen["workspaces"], "paired_linux_boots": "unconfirmed", "timing_review": None,
                        "paired_fusion_assignments": "matched",
                    }
                with patch.dict(inventory_responses, replacement):
                    with patch.object(endpoints["beta"], "capture", wraps=endpoints["beta"].capture) as beta_reads:
                        changed = post("browser-check-reopen", 200, action_token=direct_token)
                        beta_reads.assert_not_called()
                    assert changed == {
                        "workspaces": {"alpha": "verified", "beta": "fusion_assignment_changed"},
                        "paired_linux_boots": "not_checked", "paired_fusion_assignments": "assignment_changed",
                        "timing_review": None,
                    }
                    with click_rendered_buttons(browser_port, origin, "browser-reopen-fusion-changed"):
                        pass
                crossed_address = inventory_responses["/api/vms/inventory-alpha/ip"]
                with patch.dict(inventory_responses, {"/api/vms/inventory-beta/ip": crossed_address}):
                    with patch.object(endpoints["beta"], "capture", wraps=endpoints["beta"].capture) as beta_reads:
                        crossed = post("browser-check-reopen", 200, action_token=direct_token)
                        beta_reads.assert_not_called()
                    assert crossed == {
                        "workspaces": {"alpha": "verified", "beta": "fusion_unconfirmed"},
                        "paired_linux_boots": "not_checked", "paired_fusion_assignments": "unconfirmed",
                        "timing_review": None,
                    }
                with ThreadPoolExecutor(max_workers=1) as pending:
                    beta_capture = endpoints["beta"].capture
                    captured_beta, release_beta = Event(), Event()
                    def held_fusion_readback():
                        status = beta_capture()
                        captured_beta.set()
                        assert release_beta.wait(timeout=3)
                        return status
                    with patch.object(endpoints["beta"], "capture", side_effect=held_fusion_readback):
                        check = pending.submit(post, "browser-check-reopen", 200, action_token=direct_token)
                        try:
                            assert captured_beta.wait(timeout=2)
                            with patch.dict(inventory_responses, replacement):
                                release_beta.set()
                                assert check.result(timeout=4) == changed
                        finally:
                            release_beta.set()
                    assert post("browser-check-reopen", 200, action_token=direct_token) == direct_reopen
                with patch.dict(inventory_responses, {"/api/vms": (503, {})}):
                    assert post("browser-check-reopen", 200, action_token=direct_token) == {
                        "workspaces": dict.fromkeys(VARIANTS, "fusion_unconfirmed"), "paired_linux_boots": "not_checked",
                        "paired_fusion_assignments": "unconfirmed", "timing_review": None,
                    }
            with start_owner(unguarded_reopen, env) as url:
                origin = url.rstrip("/")
                unguarded_token = json.loads(get("browser-controls"))["token"]
                assert post("browser-check-reopen", 200, action_token=unguarded_token) == {
                    "workspaces": dict.fromkeys(VARIANTS, "fusion_unconfirmed"), "paired_linux_boots": "not_checked",
                    "paired_fusion_assignments": "unconfirmed", "timing_review": None,
                }
            for field in ("paired_linux_boots", "fusion_assignment_seals"):
                crossed_capture = json.loads(captured.read_bytes())
                crossed_capture.pop(field)
                tampered = root / ("without-" + field + ".json")
                tampered.touch(mode=0o600)
                tampered.write_text(json.dumps(crossed_capture))
                with start_owner([*reopen_command[:-1], str(tampered)], env) as url:
                    origin = url.rstrip("/")
                    tampered_token = json.loads(get("browser-controls"))["token"]
                    assert post("browser-check-reopen", 200, action_token=tampered_token) == {
                        "workspaces": dict.fromkeys(VARIANTS, "binding_unconfirmed"),
                        "paired_linux_boots": "not_checked", "paired_fusion_assignments": "not_checked",
                        "timing_review": None,
                    }
            legacy = json.loads(captured.read_bytes())
            legacy.pop("fusion_assignment_seals")
            evidence_api = runpy.run_path(str(ROOT / "paired-browser-evidence.py"))
            legacy_records, _ = evidence_api["paired_records"](legacy)
            principal = hashlib.sha256(json.dumps(["codex-owner-v1", str(profile), "owner-fixture-selected",
                                                   "synthetic-workspace", "https://fixture.invalid"]).encode()).hexdigest()
            for lane in VARIANTS:
                identity = Identity("codex", AUTHORITY, "fixture-chat-" + lane)
                desktop, endpoint = "vm-" + lane, "endpoint-" + lane
                revision = registry.owner_revision(identity, lane, desktop, endpoint, principal)
                route = WorkspaceRoute(identity, lane, desktop, revision, endpoint)
                legacy["restart_binding_seals"][lane] = evidence_api["binding_seal"](
                    route, principal, legacy_records[lane], paired_boots="distinct_boots")
            legacy_path = root / "legacy-paired-capture.json"
            legacy_path.touch(mode=0o600)
            legacy_path.write_text(json.dumps(legacy))
            for launch, expected in ((unguarded_reopen, None), (reopen_command, "capture_unconfirmed")):
                with start_owner([*launch[:-1], str(legacy_path), "--host-witness", str(host_file)], env) as url:
                    origin = url.rstrip("/")
                    legacy_token = json.loads(get("browser-controls"))["token"]
                    observed = post("browser-check-reopen", 200, action_token=legacy_token)
                    expected_lanes = (direct_reopen["workspaces"] if expected is None else
                                      dict.fromkeys(VARIANTS, "fusion_capture_unconfirmed"))
                    assert observed["workspaces"] == expected_lanes
                    assert observed.get("paired_fusion_assignments") == expected
                    assert (observed["timing_review"] is None) is (expected is not None)
            with start_owner([*reopen_command, *timing_options], env) as url:
                origin = url.rstrip("/")
                new_token = json.loads(get("browser-controls"))["token"]
                post("browser-check-reopen", 403, action_token=token)
                post("browser-check-reopen", 400, action_token=new_token, data=b"{}")
                verified = post("browser-check-reopen", 200, action_token=new_token)
                assert verified["workspaces"] == dict.fromkeys(VARIANTS, "verified")
                assert verified["paired_linux_boots"] == "distinct_boots"
                assert verified["paired_fusion_assignments"] == "matched"
                timing = verified["timing_review"]
                assert not timing["live_acceptance_verified"] and timing["browser_component"]["both_held_inputs_overlap"]
                assert set(timing["controller_observed_overlap_us"]) == {"pointer", "keyboard"}
                assert all(value > 0 for value in timing["controller_observed_overlap_us"].values()), timing
                assert timing["host_controller_review"] == {"state": "reviewed", "overlap_lower_bound_us": direct_bounds}
                assert timing["host_pointer_review"]["state"] == "reviewed"
                assert all(value > 0 for value in timing["host_pointer_review"]["overlap_lower_bound_us"].values())
                assert not any(value in json.dumps(timing) for value in
                               ("session_id", "reference", "fixture-chat-", "owner-pointer-ok", str(root)))
                assert b"Verify pairings and saved results after reopening" in get("")
                with click_rendered_buttons(browser_port, origin, "browser-reopen"):
                    pass
                beta_session = endpoints["beta"].identity["session_id"]
                endpoints["beta"].identity["session_id"] = endpoints["alpha"].identity["session_id"]
                try:
                    assert post("browser-check-reopen", 200, action_token=new_token) == {
                        "workspaces": dict.fromkeys(VARIANTS, "aliased_guest_session"),
                        "paired_linux_boots": "not_checked", "timing_review": None,
                        "paired_fusion_assignments": "not_checked",
                    }
                finally:
                    endpoints["beta"].identity["session_id"] = beta_session
                endpoints["alpha"].identity["endpoint_id"] = "crossed-endpoint"
                try:
                    assert post("browser-check-reopen", 200, action_token=new_token) == {
                        "workspaces": {"alpha": "readback_unconfirmed", "beta": "verified"},
                        "paired_linux_boots": "not_checked", "timing_review": None,
                        "paired_fusion_assignments": "not_checked",
                    }
                finally:
                    endpoints["alpha"].identity["endpoint_id"] = "endpoint-alpha"
                with ThreadPoolExecutor(max_workers=1) as pending:
                    alpha_capture = endpoints["alpha"].capture
                    captured_alpha, release_alpha = Event(), Event()
                    def held_readback():
                        status = alpha_capture()
                        captured_alpha.set()
                        assert release_alpha.wait(timeout=3)
                        return status
                    endpoints["alpha"].capture = held_readback
                    check = pending.submit(post, "browser-check-reopen", 200, action_token=new_token)
                    try:
                        assert captured_alpha.wait(timeout=2)
                        registry.revoke("alpha")
                        assert post("browser-read-beta", 200, action_token=new_token) == {"readback": "exact"}
                    finally:
                        release_alpha.set()
                        endpoints["alpha"].capture = alpha_capture
                    after_revocation = {"workspaces": {"alpha": "binding_unconfirmed", "beta": "verified"}}
                    blocked = {**after_revocation, "paired_linux_boots": "not_checked",
                               "paired_fusion_assignments": "not_checked", "timing_review": None}
                    assert check.result(timeout=3) == blocked
                with click_rendered_buttons(browser_port, origin, "browser-reopen-revoked"):
                    pass
            assert (profile / "reopen-review-closed").is_file()
            (profile / "reopen-review-closed").unlink()
            pair("alpha", "paired")
            assert registry.revision(alpha, "alpha", "vm-alpha", endpoint="endpoint-alpha") != original_revision
            with start_owner(reopen_command, env) as url:
                origin = url.rstrip("/")
                assert runs()["alpha"]["state"] == "ready"
                new_token = json.loads(get("browser-controls"))["token"]
                assert post("browser-check-reopen", 200, action_token=new_token) == blocked
            assert (profile / "reopen-review-closed").is_file()
            registry.revoke("alpha")
            assert not any(endpoint.api_attempted for endpoint in endpoints.values())
            assert all((data / "fixture-profile.json").read_bytes() == old for data, old in saved_contents.items())
            (profile / "reopen-review-mode").unlink()
            print("PASS: the reopened owner GUI verified both original bindings and exact saves without writes, "
                  "refused aliased sessions and crossed endpoints, and preserved Beta across Alpha revocation and renewal.")
            print("PASS: the reopened owner GUI showed same-capture timing after both verified readbacks and withheld it "
                  "on aliased sessions, crossed endpoints or a revoked binding.")
            print("PASS: paired save and reopen rechecked guest boots, refused shared and unavailable boot reports, "
                  "and authenticated the saved comparison across fresh reported boots without affecting individual readbacks.")
            print("PASS: paired save refused a replacement Fusion VM, and reopen authenticated the original assignments. "
                  "A replacement, unavailable inventory, missing inventory option, or removed assignment seals withheld timing.")
        else:
            # The non-browser run has no saved timing receipt. Retain the independent revoke/read test.
            (profile / "reopen-review-mode").touch()
            with start_owner(command, env) as url:
                origin = url.rstrip("/")
                new_token = json.loads(get("browser-controls"))["token"]
                alpha_capture = endpoints["alpha"].capture
                captured_alpha, release_alpha = Event(), Event()

                def delayed_alpha():
                    result = alpha_capture()
                    captured_alpha.set()
                    assert release_alpha.wait(timeout=3)
                    return result

                endpoints["alpha"].capture = delayed_alpha
                try:
                    with ThreadPoolExecutor(max_workers=1) as pending:
                        read = pending.submit(post, "browser-read-alpha", 409, action_token=new_token)
                        try:
                            assert captured_alpha.wait(timeout=2)
                            registry.revoke("alpha")
                            assert post("browser-read-beta", 200, action_token=new_token) == {"readback": "exact"}
                        finally:
                            release_alpha.set()
                        read.result(timeout=3)
                finally:
                    endpoints["alpha"].capture = alpha_capture
                assert runs()["alpha"]["state"] == "unavailable"
                click("alpha", 409, action_token=new_token)
                post("browser-read-alpha", 409, action_token=new_token)
            assert (profile / "reopen-review-closed").is_file()
            (profile / "reopen-review-mode").unlink()
        if captured is not None:
            verified = subprocess.run([
                sys.executable, "-B", str(ROOT / "paired-browser-evidence.py"), str(captured),
                "--alpha-allowance-us", "5000", "--beta-allowance-us", "5000",
            ], cwd=root, capture_output=True, text=True, timeout=6)
            assert verified.returncode == 0, (verified.stdout, verified.stderr)
            result = json.loads(verified.stdout)
            assert result["both_held_inputs_overlap"] and not result["live_acceptance_verified"]
            assert result["workflow_order_verified"] == {"alpha": True, "beta": True}, result
            observations = result["clock_observations"]
            assert set(observations) == set(VARIANTS)
            assert all(info["sample_count"] == 4 and info["widest_bracket_us"] > 0
                       and 0 <= info["offset_separation_us"] <= 5000 for info in observations.values())
            with_host = subprocess.run([
                sys.executable, "-B", str(ROOT / "paired-browser-evidence.py"), str(captured),
                "--alpha-allowance-us", "5000", "--beta-allowance-us", "5000",
                "--host-witness", str(host_file), "--host-allowance-us", "5000",
            ], cwd=root, capture_output=True, text=True, timeout=6)
            assert with_host.returncode == 0, (with_host.stdout, with_host.stderr)
            host_review = json.loads(with_host.stdout)
            host_bounds = host_review["host_pointer_overlap_lower_bound_us"]
            assert all(value > 0 for value in host_bounds.values()) and not host_review["live_acceptance_verified"]
            assert timing["browser_component"] == result
            assert timing["host_pointer_review"]["overlap_lower_bound_us"] == host_bounds
            review_command = [sys.executable, "-B", str(ROOT / "fusion-owner.py"), "--receipt-bundle", str(captured)]
            with start_owner(review_command, env, stop_signal=signal.SIGINT) as review_url:
                with urlopen(review_url + "status", timeout=3) as response:
                    review = json.load(response)["readiness"]
                assert review["provenance"] == "paired_browser_input_capture" and not review["live_acceptance_verified"]
                assert review["controller_observed_overlap_us"] == timing["controller_observed_overlap_us"]
            original = captured.read_bytes()

            def read_review(url):
                with urlopen(url + "status", timeout=3) as response:
                    raw = response.read()
                assert not any(value in raw for value in
                               (b"session_id", b"reference", b"fixture-chat-", b"owner-pointer-ok", str(root).encode()))
                return json.loads(raw)["readiness"]

            with start_owner([*review_command, "--clock-allowances-us", "5000", "5000"], env,
                             stop_signal=signal.SIGINT) as review_url:
                review = read_review(review_url)
                assert review["provenance"] == "paired_browser_input_review" and not review["live_acceptance_verified"]
                assert review["browser_component"] == result
                with click_rendered_buttons(browser_port, review_url.rstrip("/"), "clock-review"):
                    pass
            with start_owner([*review_command, "--clock-allowances-us", "1000000", "1000000"], env,
                             stop_signal=signal.SIGINT) as review_url:
                review = read_review(review_url)
                assert review["provenance"] == "paired_browser_input_review" and not review["live_acceptance_verified"]
                assert not review["browser_component"]["both_held_inputs_overlap"]
                assert review["browser_component"]["workflow_order_verified"] == dict.fromkeys(VARIANTS, False)
            saved = json.loads(original)
            reviewer = runpy.run_path(str(ROOT / "paired-browser-evidence.py"))
            host = reviewer["read_private_receipt"](host_file, 4096)
            assert host["marker"] == "owner-pointer-ok"
            assert host["before"][1] < host["controller_hold_us"][0] < host["controller_hold_us"][1] < host["after"][1]
            owner_clock_review = [*review_command, "--clock-allowances-us", "5000", "5000"]

            def host_command(receipt):
                return [*owner_clock_review, "--host-witness", str(receipt), "--host-allowance-us", "5000"]

            with start_owner(host_command(host_file), env, stop_signal=signal.SIGINT) as review_url:
                review = read_review(review_url)
                assert review["browser_component"] == result and not review["live_acceptance_verified"]
                assert review["host_pointer_review"] == {"state": "reviewed", "overlap_lower_bound_us": host_bounds}
                with click_rendered_buttons(browser_port, review_url.rstrip("/"), "host-clock-review"):
                    pass
            late_host = {**host, **{name: [stamp + 120_000_000 for stamp in host[name]]
                                    for name in ("hold", "before", "after", "controller_hold_us")}}
            late_review = reviewer["review"](saved, dict.fromkeys(VARIANTS, 5000), host=late_host, host_allowance_us=5000)
            assert all(value <= 0 for value in late_review["host_pointer_overlap_lower_bound_us"].values())
            alternate_host = root / "alternate-host.json"
            alternate_host.touch(mode=0o600)
            alternate_host.write_text(json.dumps(late_host))
            with start_owner(host_command(alternate_host), env, stop_signal=signal.SIGINT) as review_url:
                review = read_review(review_url)
                assert review["host_pointer_review"] == {
                    "state": "reviewed", "overlap_lower_bound_us": late_review["host_pointer_overlap_lower_bound_us"],
                }
                assert review["browser_component"] == result and not review["live_acceptance_verified"]
                assert all(value <= 0 for value in review["host_controller_review"]["overlap_lower_bound_us"].values())
                with click_rendered_buttons(browser_port, review_url.rstrip("/"), "host-clock-late"):
                    pass
            alternate_host.write_text(json.dumps({**host, "reference": "another-controller"}))
            with start_owner(host_command(alternate_host), env, stop_signal=signal.SIGINT) as review_url:
                review = read_review(review_url)
                assert review["host_pointer_review"] == {"state": "receipt_unverified"}
                assert review["host_controller_review"] == {"state": "receipt_unverified"}
                assert review["browser_component"] == result and not review["live_acceptance_verified"]
                with click_rendered_buttons(browser_port, review_url.rstrip("/"), "host-clock-rejected"):
                    pass
            missing_host = subprocess.run([*owner_clock_review, "--host-witness", str(host_file)], cwd=root,
                                          capture_output=True, text=True, timeout=6)
            assert missing_host.returncode == 2 and not missing_host.stdout
            boundary_host = {**host, "hold": [19000, 20050], "before": [16000, 6000, 16200],
                             "after": [23000, 13000, 23200]}
            boundary_host.pop("controller_hold_us")
            intervals = {kind: [(10000, 12000)] for kind in ("pointer", "keyboard")}
            boundary = reviewer["host_overlap_bounds"](boundary_host, 1, host["reference"],
                                                      [intervals, intervals], [(0, 0), (0, 0)])
            assert boundary == {"pointer": -151, "keyboard": -151}
            try:
                reviewer["review"](saved, dict.fromkeys(VARIANTS, 5000), host={**host, "reference": "other-controller"},
                                   host_allowance_us=5000)
            except ValueError as error:
                assert "does not match" in str(error)
            else:
                raise AssertionError("The host review accepted another controller's pointer evidence")
            legacy = json.loads(original)
            for lane in VARIANTS:
                legacy["workspaces"][lane].pop("controller_workflow")
                legacy["workspaces"][lane].pop("controller_observed_holds")
                legacy["workspaces"][lane]["browser_clock_brackets"].pop("companion_samples")
            legacy_review = reviewer["review"](legacy, dict.fromkeys(VARIANTS, 5000))
            assert legacy_review["both_held_inputs_overlap"] and not any(legacy_review["workflow_order_verified"].values())
            assert "clock_observations" not in legacy_review
            assert all(bound <= legacy_review["overlap_lower_bound_us"][kind]
                       for kind, bound in result["overlap_lower_bound_us"].items())
            direct = json.loads(original)
            for lane in VARIANTS:
                bracket = direct["workspaces"][lane]["browser_clock_brackets"]
                direct["workspaces"][lane]["browser_clock_brackets"] = {"reference": bracket["reference"]}
            records, _ = reviewer["paired_records"](direct)
            assert reviewer["observed_overlap"](records) == timing["controller_observed_overlap_us"]
            no_clock_capture = root / "controller-only.json"
            no_clock_capture.write_text(json.dumps(direct))
            with start_owner([*review_command[:-1], str(no_clock_capture), "--host-witness", str(host_file)],
                             env, stop_signal=signal.SIGINT) as review_url:
                review = read_review(review_url)
                assert review["host_controller_review"] == timing["host_controller_review"]
                assert "browser_component" not in review and "host_pointer_review" not in review
                assert not review["live_acceptance_verified"]
                with click_rendered_buttons(browser_port, review_url.rstrip("/"), "host-controller-review"):
                    pass
            corrupt = direct["workspaces"]["beta"]["controller_observed_holds"]["pointer"]
            corrupt["browser_start_us"] += 1
            try:
                reviewer["paired_records"](direct)
            except ValueError as error:
                assert "first saved input" in str(error)
            else:
                raise AssertionError("The owner accepted a controller witness for a different press")
            segment = saved["workspaces"]["alpha"]["controller_workflow"]
            segment["api_no_write_us"] = segment["input_finished_us"]
            try:
                reviewer["paired_records"](saved)
            except ValueError as error:
                assert "out of order" in str(error)
            else:
                raise AssertionError("The review accepted an API decision after input")
            shifted = json.loads(original)
            shifted["workspaces"]["beta"]["browser_clock_brackets"]["companion_samples"][0][1] -= 200000
            try:
                reviewer["review"](shifted, dict.fromkeys(VARIANTS, 5000))
            except ValueError as error:
                assert "Additional clock samples exceed" in str(error) and "beta" in str(error)
            else:
                raise AssertionError("The review accepted a companion clock sample outside the allowance")
            drift_capture = root / "out-of-bounds.json"
            drift_capture.write_text(json.dumps(shifted))
            with start_owner([*review_command[:-1], str(drift_capture), "--clock-allowances-us", "5000", "5000"],
                             env, stop_signal=signal.SIGINT) as review_url:
                review = read_review(review_url)
                assert review["provenance"] == "paired_browser_input_capture" and "browser_component" not in review
                assert any("disagree with the declared allowances" in failure for failure in review["failures"])
            assert captured.read_bytes() == original
            bounds = {kind: round(value / 1000, 3) for kind, value in result["overlap_lower_bound_us"].items()}
            print(f"PASS: the owner GUI reopened the unchanged private capture and displayed conservative overlap in ms {bounds}. "
                  "Wide and inconsistent timing bounds did not establish acceptance.")
            print(f"PASS: real fixture TLS clock challenges saved four samples per lane {observations}. "
                  "A drifting companion sample invalidated review, and the additional bounds never increased overlap.")
            print(f"PASS: the controller independently observed both browser press types over their private routes "
                  f"{timing['controller_observed_overlap_us']}. Removing guest clock samples preserved this proof.")
            print(f"PASS: the reopened dashboard matched the owner pointer against both guests using the controller clock "
                  f"{direct_bounds} without guest clock samples or allowances.")
            print("PASS: the capture proved API no-write before input and exact readback afterward per lane. "
                  "Reordered evidence was refused and legacy or wide timing left workflow order unconfirmed.")
            print(f"PASS: the rendered owner pointer task saved its exact marker with positive three-way fixture bounds {host_bounds}. "
                  "Host activity outside the run or from another controller could not pass.")
            print("PASS: read-only dashboard reopened both saved receipts, matched the CLI host bounds, and preserved guest evidence "
                  "when the host receipt was crossed or outside the paired run.")
        (profile / "reopened-mode").touch()
        (profile / "reopen-review-mode").touch()
        with start_owner(command, env) as url:
            origin = url.rstrip("/")
            token = json.loads(get("browser-runs"))["token"]
            assert runs()["alpha"]["state"] == "unavailable" and runs()["beta"]["state"] == "ready"
            saved = json.loads(get("status"))["fixture_status"]
            assert saved["beta"]["readback_verified"] is True
            view = json.loads(get("browser-lane-beta"))["workflow"]
            assert view == {"state": "recheck_saved", "can_check": False, "can_read_saved": True,
                            "can_stop": False, "can_retry": False}
            endpoints["beta"].api_attempted = False
            endpoints["beta"].identity["endpoint_id"] = "crossed-endpoint"
            try:
                post("browser-read-beta", 409, action_token=token)
            finally:
                endpoints["beta"].identity["endpoint_id"] = "endpoint-beta"
            post("browser-read-alpha", 409, action_token=token)
            if browser_port:
                with click_rendered_buttons(browser_port, origin, "browser-read"):
                    pass
            else:
                assert post("browser-read-beta", 200, action_token=token) == {"readback": "exact"}
            assert not endpoints["beta"].api_attempted and not (profile / "reopened-started").exists()
            assert len(output["beta"][2]) == 4
            click("alpha", 409, action_token=token)
            click("beta", 409, action_token=token)
            assert not endpoints["beta"].api_attempted and len(output["beta"][2]) == 4
        assert not (profile / "reopened-started").exists()
        (profile / "reopen-review-mode").unlink()
        previous_records = {
            data / "fixture-profile.json": (data / "fixture-profile.json").read_bytes()
            for _, data, _ in output.values()
        }
        guest("beta", VARIANTS["beta"], rows[-1]["address"], api_save=True)
        config.write_text(json.dumps([row for row in rows[:-1] if row["workspace"] != "beta"] + [rows[-1]]))
        proof, data, seen = output["beta"]
        fresh_profile = data / "fixture-profile.json"
        assert json.loads(fresh_profile.read_text())["description"] is None
        with start_owner(command[:-2], env) as url:
            origin = url.rstrip("/")
            token = json.loads(get("browser-runs"))["token"]
            click("beta", 200, action_token=token)
            wait_for(lambda: (profile / "reopened-started").is_file())
            original_session = endpoints["beta"].identity["session_id"]
            endpoints["beta"].identity["session_id"] = "fixture-desktop-beta-restarted"
            (profile / "reopened-release").touch()
            wait_for(lambda: runs()["beta"]["state"] == "inconclusive")
            assert not endpoints["beta"].api_attempted and not seen
            assert json.loads(fresh_profile.read_text())["description"] is None
            endpoints["beta"].identity["session_id"] = original_session
        assert (profile / "reopened-closed").is_file()
        for filename in ("reopened-started", "reopened-release", "reopened-closed"):
            (profile / filename).unlink()
        (profile / "saved-mode").touch()
        with start_owner(command[:-2], env) as url:
            origin = url.rstrip("/")
            owner_state = json.loads(get("browser-runs"))
            token = owner_state["token"]
            assert "evidence" not in owner_state and b"Save paired input evidence" not in get("")
            post("browser-evidence", 404, action_token=token)
            click("beta", 200, action_token=token)
            wait_for(lambda: (profile / "reopened-started").is_file())
            (profile / "reopened-release").touch()
            wait_for(lambda: runs()["beta"]["state"] == "passed")
            assert endpoints["beta"].api_attempted and endpoints["beta"].input_grant is None
            assert not seen and not proof.exists()
            assert json.loads(get("status"))["recent_api_attempts"]["beta"]["state"] == "saved"
            assert post("browser-read-beta", 200, action_token=token) == {"readback": "exact"}
        assert json.loads(fresh_profile.read_text())["description"] == worker["MIXED_TEXT"][VARIANTS["beta"]]
        assert all(path.read_bytes() == initial for path, initial in previous_records.items())
        assert (profile / "reopened-closed").is_file()
        for filename in ("saved-mode", "reopened-started", "reopened-release", "reopened-closed"):
            (profile / filename).unlink()

        guest("beta", VARIANTS["beta"], rows[-1]["address"], api_save=True, suffix="-receipt-lost")
        config.write_text(json.dumps([rows[0], rows[-1]]))
        proof, data, seen = output["beta"]
        endpoint = endpoints["beta"]
        save = endpoint.try_api_first
        endpoint.try_api_first = lambda: {**save(), "save_status": None}
        with start_owner(command[:-2], env) as url:
            origin = url.rstrip("/")
            token = json.loads(get("browser-runs"))["token"]
            click("beta", 200, action_token=token)
            wait_for(lambda: (profile / "reopened-started").is_file())
            (profile / "reopened-release").touch()
            wait_for(lambda: runs()["beta"]["state"] == "inconclusive")
            assert endpoint.api_attempted and endpoint.input_grant is None and not seen and not proof.exists()
            assert post("browser-read-beta", 200, action_token=token) == {"readback": "exact"}
            assert json.loads(get("browser-lane-beta"))["workflow"]["state"] == "recheck_saved"
            click("beta", 409, action_token=token)
        assert (profile / "reopened-closed").is_file()
        assert json.loads((data / "fixture-profile.json").read_text())["description"] == worker["MIXED_TEXT"][VARIANTS["beta"]]

        (profile / "reopened-mode").unlink()
        addresses = {row["workspace"]: row["address"] for row in rows}
        for lane in VARIANTS:
            guest(lane, VARIANTS[lane], addresses[lane], api_save=True, suffix="-stop")
        config.write_text(json.dumps(rows[-2:]))
        pair("alpha", "paired")
        alpha_revision = registry.revision(alpha, "alpha", "vm-alpha", endpoint="endpoint-alpha")
        stop_mode = profile / "stop-mode.json"
        stop_mode.write_text(json.dumps({"hold_attempt": browser_port is None}))
        alpha_waiting, release_alpha, capture_returned = Event(), Event(), Event()
        finish_alpha = profile / "stop-complete-alpha"
        finish_retry = profile / "recovery-release-alpha"
        with start_owner(command[:-2], env) as url:
            origin = url.rstrip("/")
            token = json.loads(get("browser-controls"))["token"]
            post("browser-stop-alpha", 409, action_token=token)
            for lane in VARIANTS:
                click(lane, 200, action_token=token)
            wait_for(lambda: (profile / "stop-both-active").is_file())
            initial = runs()
            assert all(row["can_stop"] for row in initial.values())
            request_id = initial["alpha"]["run_request"]
            alpha_endpoint = endpoints["alpha"]
            capture = alpha_endpoint.capture

            def held_capability():
                status = capture()
                alpha_waiting.set()
                assert release_alpha.wait(timeout=4)
                capture_returned.set()
                return status

            try:
                post("browser-stop-alpha", 403, action_token="wrong")
                if not browser_port:
                    alpha_endpoint.capture = held_capability
                    (profile / "stop-attempt-alpha").touch()
                    assert alpha_waiting.wait(timeout=2)
                    started = time.monotonic()
                    post("browser-stop-alpha", 200, action_token=token, run_request=request_id)
                    release_alpha.set()
                    assert capture_returned.wait(timeout=0.5) and time.monotonic() - started < 0.8
                context = click_rendered_buttons(browser_port, origin, "browser-stop") if browser_port else nullcontext()
                with context:
                    wait_for(lambda: (profile / "stop-acknowledged").is_file())
                    assert runs()["alpha"]["state"] == "stopping"
                    post("browser-stop-alpha", 409, action_token=token, run_request=request_id)
                    wait_for(lambda: (profile / "stop-beta-saved").is_file())
                    assert runs()["alpha"]["state"] == "stopping"
                    assert not alpha_endpoint.api_attempted and alpha_endpoint.input_grant is None
                    finish_alpha.touch()
                    wait_for(lambda: runs()["alpha"]["state"] == "stopped")
                    assert post("browser-read-alpha", 200, action_token=token) == {"readback": "unverified"}
                    assert runs()["beta"]["state"] == "checking"
                alpha_endpoint.capture = capture
                assert json.loads((output["alpha"][1] / "fixture-profile.json").read_text())["description"] is None
                if not browser_port:
                    assert post("browser-retry-alpha", 200, action_token=token, run_request=request_id) == {
                        "state": "fresh_worker_required"}
                close_endpoint, reopen_endpoint = endpoint_controls["alpha"]
                close_endpoint()
                assert post("browser-retry-alpha", 200, action_token=token, run_request=request_id) == {
                    "state": "blank_unconfirmed"}
                assert json.loads(get("browser-lane-alpha"))["guest"]["workspaces"] == {"alpha": "unavailable"}
                assert runs()["beta"]["state"] == "checking"
                reopen_endpoint()
                assert endpoints["alpha"].identity["session_id"] != alpha_endpoint.identity["session_id"]
                post("browser-retry-alpha", 409, action_token=token, run_request=initial["beta"]["run_request"])
                if not browser_port:
                    assert post("browser-retry-alpha", 200, action_token=token, run_request=request_id) == {"state": "queued"}
                context = click_rendered_buttons(browser_port, origin, "browser-retry") if browser_port else nullcontext()
                with context:
                    wait_for(lambda: (profile / "recovery-started-alpha").is_file())
                    assert runs()["alpha"]["run_request"] != request_id and runs()["beta"]["state"] == "checking"
                    post("browser-stop-alpha", 409, action_token=token, run_request=request_id)
                    post("browser-retry-alpha", 409, action_token=token, run_request=request_id)
                    finish_retry.touch()
                    wait_for(lambda: all(row["state"] == "passed" for row in runs().values()))
                    assert post("browser-read-alpha", 200, action_token=token) == {"readback": "exact"}
                    assert post("browser-read-beta", 200, action_token=token) == {"readback": "exact"}
            finally:
                release_alpha.set()
                finish_alpha.touch(exist_ok=True)
                finish_retry.touch(exist_ok=True)
                alpha_endpoint.capture = capture
        assert (profile / "stop-provider-closed").is_file()
        stop_mode.unlink()
        assert registry.revision(alpha, "alpha", "vm-alpha", endpoint="endpoint-alpha") == alpha_revision
        for lane, variant in VARIANTS.items():
            assert json.loads((output[lane][1] / "fixture-profile.json").read_text())["description"] == worker["MIXED_TEXT"][variant]
        print("PASS: Stop Alpha interrupted only its exact turn, left pairing unchanged, withheld Alpha input and API writes, "
              "and let Beta save before Alpha's terminal event.")
        print("PASS: Alpha refused recovery while unavailable and ran once after its authenticated listener restarted. "
              "Beta kept running, stale stop and retry requests were refused, and both exact results were retained.")

        def hold_after_alpha_click():
            (profile / "mixed-alpha-clicked").touch()
            wait_for((profile / "release-mixed-alpha").is_file)

        guest("alpha", VARIANTS["alpha"], addresses["alpha"], suffix="-mixed-owner", after_first_action=hold_after_alpha_click)
        guest("beta", VARIANTS["beta"], addresses["beta"], suffix="-mixed-owner", api_save=True)
        config.write_text(json.dumps(rows[-2:]))
        mixed_mode = profile / "mixed-owner-run"
        mixed_mode.touch()
        mixed_flags = ["--require-distinct-guest-boots", "--fusion-inventory-config", str(inventory[0])]
        with start_owner([*command, *mixed_flags], env) as url:
            origin = url.rstrip("/")
            token = json.loads(get("browser-controls"))["token"]
            post("browser-run-both", 403, action_token="wrong")
            post("browser-run-both", 400, action_token=token, data=b'{"workspace":"beta"}')
            post("browser-mixed-evidence", 409, action_token=token)
            context = click_rendered_buttons(browser_port, origin, "browser-mixed") if browser_port else nullcontext()
            try:
                with context:
                    if not browser_port:
                        post("browser-run-both", 200, action_token=token)
                    wait_for((profile / "mixed-alpha-clicked").is_file)
                    wait_for(lambda: runs()["beta"]["state"] == "passed")
                    assert runs()["alpha"]["state"] == "checking" and len(output["alpha"][2]) == 1
                    assert not json.loads(get("browser-controls"))["paired_input_waiting"]
                    assert not endpoints["beta"].input_grant and not output["beta"][2]
                    assert post("browser-read-beta", 200, action_token=token) == {"readback": "exact"}
                    post("browser-read-alpha", 409, action_token=token)
                    post("browser-run-both", 409, action_token=token)
                    post("browser-mixed-evidence", 409, action_token=token)
                    (profile / "release-mixed-alpha").touch()
                    wait_for(lambda: runs()["alpha"]["state"] == "passed")
                    assert post("browser-read-alpha", 200, action_token=token) == {"readback": "exact"}
                    if not browser_port:
                        assert post("browser-mixed-evidence", 200, action_token=token)["state"] == "saved"
                mixed_capture, = evidence_dir.glob("mixed-browser-*.json")
                original_capture = mixed_capture.read_bytes()
                assert stat.S_IMODE(mixed_capture.stat().st_mode) == 0o600
                post("browser-mixed-evidence", 409, action_token=token)
                assert mixed_capture.read_bytes() == original_capture
            finally:
                (profile / "release-mixed-alpha").touch(exist_ok=True)
        mixed_mode.unlink()
        saved_mixed = {}
        for lane, variant in VARIANTS.items():
            _, data, actions = output[lane]
            assert len(actions) == (4 if lane == "alpha" else 0)
            path = data / "fixture-profile.json"
            saved_mixed[path] = path.read_bytes()
            assert json.loads(saved_mixed[path])["description"] == worker["MIXED_TEXT"][variant]
        (profile / "reopen-review-mode").touch()
        reopen_mixed = [*command[:-2], *mixed_flags, "--reopen-evidence"]
        with start_owner([*reopen_mixed, str(mixed_capture)], env) as url:
            origin = url.rstrip("/")
            token = json.loads(get("browser-controls"))["token"]
            for lane in VARIANTS:
                assert post("browser-read-" + lane, 200, action_token=token) == {"readback": "exact"}
            saved = post("browser-check-reopen", 200, action_token=token)
            assert saved["workspaces"] == dict.fromkeys(VARIANTS, "verified")
            assert saved["paired_fusion_assignments"] == "matched"
            review = saved["timing_review"]
            assert review["methods"] == {"alpha": "cursor_fallback", "beta": "api"}
            assert review["controller_workflow_overlap_us"] > 0
            assert not any(value in json.dumps(review) for value in ("session_id", "controller_reference", str(root)))
            if browser_port:
                with click_rendered_buttons(browser_port, origin, "browser-mixed-reopen"):
                    pass
        mixed_bundle = json.loads(original_capture)
        assert not any(value in original_capture for value in (b"fixture-chat-", b"input_grant", b"inventory-alpha", str(root).encode()))
        saved_windows = mixed_bundle["workspaces"]
        last_input = saved_windows["alpha"]["controller_window_us"][1]
        saved_windows["beta"]["controller_window_us"] = [last_input + 1, last_input + 4]
        evidence_api = runpy.run_path(str(ROOT / "paired-browser-evidence.py"))
        assert evidence_api["mixed_workflow_review"](mixed_bundle)["controller_workflow_overlap_us"] == 0
        tampered_mixed = root / "tampered-mixed-receipt.json"
        tampered_mixed.touch(mode=0o600)
        tampered_mixed.write_text(json.dumps(mixed_bundle))
        with start_owner([*reopen_mixed, str(tampered_mixed)], env) as url:
            origin = url.rstrip("/")
            token = json.loads(get("browser-controls"))["token"]
            rejected = post("browser-check-reopen", 200, action_token=token)
            assert rejected["workspaces"] == {"alpha": "verified", "beta": "binding_unconfirmed"}
            assert rejected["timing_review"] is None
        assert all(path.read_bytes() == body for path, body in saved_mixed.items())
        print("PASS: Run both workflows saved Beta through the API while Alpha's first GUI action was held. "
              "Only Alpha received input. The mixed receipt verified both methods and overlap after owner restart "
              "and withheld paired timing after a saved Beta timestamp was changed.")

        (profile / "reopen-review-mode").unlink()
        for name in ("reopened-started", "reopened-release", "reopened-closed"):
            (profile / name).unlink(missing_ok=True)
        (profile / "alpha-only-mode").touch()
        (profile / "saved-mode").touch()
        guest("alpha", VARIANTS["alpha"], addresses["alpha"], suffix="-peer-tls-missing", api_save=True)
        beta = rows[-2]
        restored_key = root / "pending-beta-key.pem"
        allow_reprobe = root / "allow-fixture-tls-reprobe"
        config.write_text(json.dumps([rows[-1], dict(beta, client_key=str(restored_key))]))
        recovery_env = dict(env, FORBID_TEST_GUEST_ADDRESS=beta["address"],
                            ALLOW_FIXTURE_TLS_REPROBE=str(allow_reprobe))
        with start_owner(command[:-2], recovery_env) as url:
            origin = url.rstrip("/")
            token = json.loads(get("browser-controls"))["token"]
            state = json.loads(get("status"))
            assert state["workspaces"] == {"alpha": "verified", "beta": "tls_material_unavailable"}
            assert state["saved_pairings"]["beta"] == "guest_unverified"
            assert not state["launch_authorized"]
            startup = post("browser-check-startup", 200, action_token=token)["workspaces"]
            assert startup["beta"]["guest"] == "tls_material_unavailable" and startup["beta"]["chat"] == "unattached"
            assert runs()["alpha"]["can_check"] and not runs()["beta"]["can_check"]
            click("beta", 409, action_token=token)
            post("browser-run-pair", 409, action_token=token)
            click("alpha", 200, action_token=token)
            wait_for((profile / "reopened-started").is_file)
            original_run = runs()["alpha"]["run_request"]

            # Files are restored by the owner. Polling alone must not acquire the route.
            restored_key.touch(mode=0o600)
            restored_key.write_text("invalid fixture key")
            invalid_files = post("browser-check-startup", 200, action_token=token)["workspaces"]
            assert invalid_files["beta"]["guest"] == "tls_material_unavailable"
            restored_key.write_bytes(Path(beta["client_key"]).read_bytes())
            assert json.loads(get("status"))["workspaces"]["beta"] == "tls_material_unavailable"
            allow_reprobe.touch()
            with patch.dict(endpoints["beta"].identity, endpoint_id="crossed-beta"):
                crossed = post("browser-check-startup", 200, action_token=token)["workspaces"]
                assert crossed["beta"]["guest"] == "owned_capability_unverified"
            assert json.loads(get("status"))["workspaces"]["beta"] == "tls_material_unavailable"
            with patch.dict(endpoints["beta"].identity, session_id=endpoints["alpha"].identity["session_id"]):
                aliased = post("browser-check-startup", 200, action_token=token)["workspaces"]
                assert {lane["guest"] for lane in aliased.values()} == {"aliased_guest_session"}
            assert json.loads(get("status"))["workspaces"]["beta"] == "tls_material_unavailable"
            restored = post("browser-check-startup", 200, action_token=token)["workspaces"]
            assert restored["beta"]["guest"] == "verified" and restored["beta"]["chat"] == "unattached"
            assert restored["alpha"]["chat"] == "attached_busy"
            assert runs()["alpha"]["state"] == "checking" and runs()["alpha"]["run_request"] == original_run
            state = json.loads(get("status"))
            assert state["workspaces"]["beta"] == "verified" and state["saved_pairings"]["beta"] == "matched"
            assert state["fixture_status"]["beta"]["readback_verified"] is True
            post("browser-read-beta", 409, action_token=token)
            click("beta", 409, action_token=token)
            (profile / "reopened-release").touch()
            wait_for(lambda: runs()["alpha"]["state"] == "passed")
            assert post("browser-read-alpha", 200, action_token=token) == {"readback": "exact"}
            assert not output["alpha"][2] and endpoints["alpha"].input_grant is None
        assert json.loads((output["alpha"][1] / "fixture-profile.json").read_text())["description"] == worker["MIXED_TEXT"][VARIANTS["alpha"]]
        assert all(path.read_bytes() == body for path, body in saved_mixed.items())
        print("PASS: the owner recovered restored Beta TLS in place, rejecting malformed, crossed and aliased attempts. "
              "Alpha's ongoing turn saved and read back exactly. Beta remained unattached.")
    print("PASS: existing saves refused a new turn, and a durable write without its acknowledgment required readback "
          "without counting as a new run, issuing input or retrying.")
    print(f"PASS: the owner command ran two scoped fixtures through mutual TLS, measured {overlap / 1e6:.3f} ms "
          "of handler overlap, verified both persisted results, restored only the authorized chat on restart, "
          "declined a guest session change before API write, and committed a fresh API save without GUI input.")
    print("PASS: owner saved-result readback verified the reopened guest without a provider turn or write, "
          "refused crossed bindings and an in-flight revocation, and kept the other lane readable.")
    print("PASS: the paired owner command rejected a crossed guest before starting either turn, "
          "and sent no input until both authenticated batches reached the barrier.")
    print("PASS: the owner admitted independent lane controls but refused to queue a strict paired run until both reported boots differed.")


if __name__ == "__main__":
    if "--owner-child" in sys.argv:
        sys.argv.remove("--owner-child")
        owner_main()
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--headless-chrome", type=Path)
        test_host_press_witness()
        test_owner(parser.parse_args().headless_chrome)
