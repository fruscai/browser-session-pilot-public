"""Run the real owner command against an expendable stdio provider and workspace map."""
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.request import urlopen

from codex_binding import Identity, Registry
from owner import Session, workspace_ids


HERE = Path(__file__).resolve().parent
AUTHORITY = "fixture-authority"
THREADS = {"alpha": "fixture-chat-A", "beta": "fixture-chat-B"}


def run_provider():
    assert sys.argv[1:] == ["app-server", "--listen", "stdio://", "-c", 'cli_auth_credentials_store="file"']
    profile = Path(os.environ["CODEX_HOME"])
    assert profile == Path.cwd() and profile.name == "profile"
    scenario = json.loads((profile / "scenario.json").read_text())
    observed = []
    resumed = set()
    for line in sys.stdin:
        message = json.loads(line)
        method = message["method"]
        if method == "initialized":
            assert observed == [["initialize", ""]]
            observed.append([method, ""])
            continue
        params = message["params"]
        thread = params.get("threadId", "")
        observed.append([method, thread])
        if method == "initialize":
            assert params["capabilities"] == {"experimentalApi": True}
            result = {"userAgent": "fixture-app-server"}
        elif method == "thread/read":
            assert params == {"threadId": thread, "includeTurns": False}
            state = "idle" if thread in resumed else scenario[thread]
            if state == "crossed":
                state = "notLoaded"
            result = {"thread": {"id": thread, "ephemeral": False, "status": {"type": state}}}
        elif method == "thread/resume":
            assert params == {"threadId": thread, "excludeTurns": True}
            assert scenario[thread] in ("notLoaded", "crossed") and thread not in resumed
            if scenario[thread] == "crossed":
                result = {"thread": {"id": "wrong-chat", "ephemeral": False}}
            else:
                resumed.add(thread)
                result = {"thread": {"id": thread, "ephemeral": False}}
        else:
            raise AssertionError("Unexpected provider request")
        print(json.dumps({"id": message["id"], "result": result}), flush=True)
    (profile / "stopped.json").write_text(json.dumps(observed))


@contextmanager
def start_owner(command, env, *, stop_signal=signal.SIGTERM):
    with subprocess.Popen(command, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        try:
            assert select.select([process.stdout], [], [], 8)[0], "Owner never announced its loopback URL"
            url = process.stdout.readline().strip()
            assert url.startswith("http://127.0.0.1:") and url.endswith("/"), f"Invalid owner URL: {url!r}"
            yield url
        finally:
            if process.poll() is None:
                process.send_signal(stop_signal)
            try:
                _, error = process.communicate(timeout=6)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
                raise
        assert process.returncode == 0, error


def test_owner():
    with TemporaryDirectory(prefix="owned-avf-provider-test-") as temp:
        root = Path(temp).resolve()
        iso, mapping, db, config = (root / name for name in ("dummy.iso", "workspaces.json", "pairs.db", "provider.json"))
        iso.touch()
        profile = root / "profile"
        profile.mkdir(mode=0o700)
        scenario_path, stopped = (profile / name for name in ("scenario.json", "stopped.json"))
        executable = root / "codex"
        executable.write_text(f"#!{sys.executable} -B\nimport runpy, sys\nsys.path.insert(0, {str(HERE)!r})\n"
                              f"runpy.run_path({str(Path(__file__).resolve())!r}, "
                              "run_name='provider_test_child')['run_provider']()\n")
        executable.chmod(0o700)
        config.write_text(json.dumps({"codex_home": str(profile), "pairing_db": str(db),
                                      "authority": AUTHORITY, "threads": THREADS, "enable_preview": True}))
        config.chmod(0o600)
        with workspace_ids(mapping) as (ids, lease), closing(Registry(db)) as registry:
            db.chmod(0o600)
            session = Session(root, iso, desktop_ids=ids, workspace_lease=lease)
            for lane, thread in THREADS.items():
                identity = Identity("codex", AUTHORITY, thread)
                code = registry.issue(identity, lane, ids[lane], endpoint=session.bound_endpoint(lane))
                registry.redeem(code, identity, lane, ids[lane])

        env = dict(os.environ, PATH=f"{root}{os.pathsep}{os.environ.get('PATH', os.defpath)}")
        command = [sys.executable, "-B", str(HERE / "owner.py"), str(iso), "--workspace-map", str(mapping),
                   "--provider-config", str(config)]
        alpha, beta = THREADS.values()

        def check(scenario, loaded, calls):
            stopped.unlink(missing_ok=True)
            scenario_path.write_text(json.dumps(scenario))
            with start_owner(command, env) as url:
                with urlopen(url, timeout=2) as response:
                    assert b"Parallel Browser Workspaces" in response.read()
                with urlopen(url + "status", timeout=2) as response:
                    raw = response.read()
                assert all(value.encode() not in raw for value in (AUTHORITY, alpha, beta, str(profile), "avf-owner-"))
                status = json.loads(raw)
                assert status["provider_status"] == {"state": "connected", "workspaces": loaded, "recent_status_reads": []}
                assert status["stage"] == "idle" and not status["binding_verified"]
                assert all(not lane["launch_requested"] for lane in status["lanes"])
            assert json.loads(stopped.read_text()) == [["initialize", ""], ["initialized", ""], *calls]

        alpha_resume = [["thread/read", alpha], ["thread/resume", alpha], ["thread/read", alpha]]
        check({alpha: "notLoaded", beta: "active"}, ["alpha"], [*alpha_resume, ["thread/read", beta]])
        check({alpha: "notLoaded", beta: "idle"}, ["alpha", "beta"], [*alpha_resume, ["thread/read", beta]])
        check({alpha: "crossed", beta: "idle"}, ["beta"], [*alpha_resume[:2], ["thread/read", beta]])
        with closing(Registry(db)) as registry:
            registry.revoke("alpha")
        check({beta: "idle"}, ["beta"], [["thread/read", beta]])

        config.chmod(0o644)
        result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=5)
        assert result.returncode == 2 and not result.stdout and "provider config must be private" in result.stderr
        assert str(profile) not in result.stderr
        print("Owner CLI restored exact idle chat scopes across four fixture launches. Active, crossed, revoked, "
              "and non-private inputs stayed unavailable. No fixture guest started and each provider exited.")


if __name__ == "__main__":
    test_owner()
