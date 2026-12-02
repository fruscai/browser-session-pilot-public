"""Exercise persisted pairing and lifecycle checks with synthetic provider frames."""
from contextlib import closing, ExitStack
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from codex_binding import API_FIRST_TOOL, FIXTURE_INPUT_TOOL, FIXTURE_PREVIEW_TOOL, CodexBinding, Identity, NAMESPACE, Registry, TOOL
from fixture_pairing import Denied, fixture_pairing
from owner import Session, workspace_ids


def frame(method, params, **extra):
    return json.dumps({"method": method, "params": params, **extra}).encode() + b"\n"


def request(rpc_id=1, **overrides):
    params = {"threadId": "fixture-a", "turnId": "turn-a", "callId": "call-a",
              "namespace": NAMESPACE, "tool": TOOL, "arguments": {}}
    params.update(overrides)
    return frame("item/tool/call", params, id=rpc_id)


def lifecycle(thread, turn="turn-a", *, status="inProgress", **extra):
    method = "turn/started" if status == "inProgress" else "turn/completed"
    return frame(method, {"threadId": thread, "turn": {"id": turn, "status": status}}, **extra)


def main():
    with TemporaryDirectory(prefix="owned-codex-route-") as temporary:
        path = Path(temporary) / "pairs.sqlite"
        authority = "fixture-provider"
        with closing(Registry(path)) as registry:
            for suffix, workspace in (("a", "alpha"), ("b", "beta")):
                identity = Identity("codex", authority, "fixture-" + suffix)
                desktop = workspace + "-desktop"
                registry.redeem(registry.issue(identity, workspace, desktop), identity, workspace, desktop)
        calls = []

        def read(route):
            calls.append((route.workspace, route.desktop))
            return {"workspace": route.workspace, "state": "running", "secret": "never forward"}

        with closing(Registry(path)) as registry:
            pipe = BytesIO(b"".join((
                request(),
                lifecycle("fixture-a", id=8),
                request(),
                lifecycle("fixture-a"),
                lifecycle("fixture-b", "turn-b"),
                request(arguments={"workspace": "beta"}),
                request(threadId="fixture-b"),
                request(),
                request(),
                lifecycle("fixture-a", status="completed"),
                lifecycle("fixture-a"),
                request(callId="replayed-turn"),
                lifecycle("fixture-a", "turn-next"),
                request(threadId="fixture-b", turnId="turn-b"),
                request(threadId="fixture-b", turnId="turn-b", callId="after-revoke"),
                request(turnId="turn-next", callId="after-repair"),
            )))
            bridge = CodexBinding(registry, authority, pipe, read)
            bridge.pin_workspace(thread_id="fixture-a", workspace="alpha", desktop="alpha-desktop")
            bridge.pin_workspace(thread_id="fixture-b", workspace="beta", desktop="beta-desktop")
            assert not bridge.next_request()["result"]["success"]
            assert bridge.next_request() is None
            assert not bridge.next_request()["result"]["success"]
            assert bridge.next_request() is None
            assert bridge.next_request() is None
            assert not bridge.next_request()["result"]["success"]
            assert not bridge.next_request()["result"]["success"]
            assert not calls
            first = bridge.next_request()["result"]
            assert first["success"]
            assert json.loads(first["contentItems"][0]["text"]) == {"workspace": "alpha", "state": "running"}
            assert not bridge.next_request()["result"]["success"]
            assert bridge.next_request() is None
            assert bridge.next_request() is None
            assert not bridge.next_request()["result"]["success"]
            assert bridge.next_request() is None
            assert bridge.next_request()["result"]["success"]
            with closing(Registry(path)) as owner:
                owner.revoke("beta")
                owner.revoke("alpha")
                identity = Identity("codex", authority, "fixture-a")
                code = owner.issue(identity, "alpha", "alpha-desktop")
                owner.redeem(code, identity, "alpha", "alpha-desktop")
            assert not bridge.next_request()["result"]["success"]
            assert not bridge.next_request()["result"]["success"]
            assert calls == [("alpha", "alpha-desktop"), ("beta", "beta-desktop")]
            assert bridge.next_request() is None
            assert bridge.closed and not bridge.active

        with closing(Registry(path)) as registry:
            fresh = CodexBinding(registry, authority, BytesIO(
                request() + lifecycle("fixture-a", "turn-reopened")
                + request(turnId="turn-reopened") + b"{malformed}\n"
                + lifecycle("fixture-a", "unexpected")), read)
            fresh.pin_workspace(thread_id="fixture-a", workspace="alpha", desktop="alpha-desktop")
            assert not fresh.next_request()["result"]["success"]
            assert fresh.next_request() is None
            assert fresh.next_request()["result"]["success"]
            try:
                fresh.next_request()
            except ValueError:
                assert fresh.closed and not fresh.active
            else:
                raise AssertionError("Malformed provider frame did not fail closed")
            assert fresh.next_request() is None

            def crossed_result(_route):
                return {"workspace": "beta", "state": "running"}

            crossed = CodexBinding(registry, authority,
                                   BytesIO(lifecycle("fixture-a") + request()), crossed_result)
            crossed.pin_workspace(thread_id="fixture-a", workspace="alpha", desktop="alpha-desktop")
            assert crossed.next_request() is None
            assert not crossed.next_request()["result"]["success"]

        # Exercise the real owner state adapter without launching any guests.
        session = Session(Path(temporary), Path("fixture.iso"))
        owner_db = Path(temporary) / "owner.sqlite"
        with closing(Registry(owner_db)) as registry:
            identity = Identity("codex", authority, "fixture-a")
            alpha = session.desktop_ids["alpha"]
            registry.redeem(registry.issue(identity, "alpha", alpha), identity, "alpha", alpha)
            pipe = BytesIO(lifecycle("fixture-a") + request())
            bridge = CodexBinding.for_owner_session(registry, authority, pipe, session)
            bridge.pin_workspace(thread_id="fixture-a", workspace="alpha", desktop=alpha)
            assert bridge.next_request() is None
            result = bridge.next_request()["result"]
            assert result["success"]
            assert json.loads(result["contentItems"][0]["text"]) == {"workspace": "alpha", "state": "idle"}
            second_session = Session(Path(temporary), Path("fixture.iso"))
            wrong_pipe = BytesIO(lifecycle("fixture-a") + request())
            wrong = CodexBinding.for_owner_session(registry, authority, wrong_pipe, second_session)
            wrong.pin_workspace(thread_id="fixture-a", workspace="alpha", desktop=alpha)
            assert wrong.next_request() is None
            assert not wrong.next_request()["result"]["success"]
            try:
                session.read_bound_status("beta", alpha)
            except PermissionError:
                pass
            else:
                raise AssertionError("Crossed owner lane accepted")
    print("PASS: read-only route used actual owner status and denied crossed or replaced dashboard sessions")
    print("PASS: provider lifecycle, crossed route, closed turn, replay, revocation, re-pair and reconnect")


def test_private_workspace_map():
    with TemporaryDirectory(prefix="owned-workspace-map-") as temp:
        root = Path(temp).resolve()
        path = root / "lanes.json"
        database = root / "pairing.sqlite"
        with workspace_ids(path) as (first, _lease):
            assert len(set(first.values())) == 2
            assert path.stat().st_mode & 0o077 == 0
            try:
                with workspace_ids(path):
                    raise AssertionError("Concurrent dashboard acquired the same map")
            except ValueError:
                pass
            with closing(Registry(database)) as registry:
                identity = Identity("codex", "fixture-provider", "fixture-a")
                code = registry.issue(identity, "alpha", first["alpha"])
                registry.redeem(code, identity, "alpha", first["alpha"])
        with workspace_ids(path) as (reopened, _lease):
            assert reopened == first
            service = Session(root, root / "owned.iso", desktop_ids=reopened)
            with closing(Registry(database)) as registry:
                pipe = BytesIO(lifecycle("fixture-a") + request())
                router = CodexBinding.for_owner_session(registry, "fixture-provider", pipe, service)
                router.pin_workspace(thread_id="fixture-a", workspace="alpha", desktop=first["alpha"])
                assert router.next_request() is None
                result = router.next_request()["result"]
                assert result["success"]
                assert json.loads(result["contentItems"][0]["text"]) == {"workspace": "alpha", "state": "idle"}
        symlink = root / "alias.json"
        symlink.symlink_to(path)
        try:
            with workspace_ids(symlink):
                raise AssertionError("Symlink accepted")
        except OSError:
            pass
        path.write_text(json.dumps({"alpha": first["alpha"], "beta": first["alpha"]}))
        try:
            with workspace_ids(path):
                raise AssertionError("Duplicate lane IDs accepted")
        except ValueError:
            pass
    print("PASS: private lane map survives reopen and refuses concurrent, symlinked and duplicate maps")


def test_worker_retains_workspace_lease():
    with TemporaryDirectory(prefix="workspace-worker-lease-") as temp:
        root = Path(temp).resolve()
        path = root / "lanes.json"
        (root / "run.py").write_text("import time\ntime.sleep(30)\n")
        with ExitStack() as child:
            with workspace_ids(path) as (ids, lease):
                session = Session(root, root / "owned.iso", desktop_ids=ids, workspace_lease=lease)
                child.callback(session.close)
                with patch("owner.HERE", root):
                    assert session.action("/start")
            assert session.worker.poll() is None
            try:
                with workspace_ids(path):
                    raise AssertionError("A second owner process acquired a running worker's workspace map")
            except ValueError:
                pass
        with workspace_ids(path):
            pass
    print("PASS: the original worker retains its workspace lease after dashboard teardown")


def test_fixture_owner_pairing():
    with TemporaryDirectory(prefix="owner-fixture-pairing-") as temp:
        root = Path(temp).resolve()
        map_path = root / "workspaces.json"
        database = root / "pairings"
        database.mkdir(mode=0o700)
        assert not Session(root, root / "owned.iso").action("/fixture-pair-alpha")
        with workspace_ids(map_path) as (first, _lease), fixture_pairing(database, first) as pairs:
            owner = Session(root, root / "owned.iso", desktop_ids=first, fixture_pairs=pairs)
            try:
                with fixture_pairing(database, first):
                    raise AssertionError("Two dashboards acquired the fixture pairing database")
            except ValueError:
                pass
            assert owner.action("/fixture-pair-alpha") and not owner.action("/fixture-pair-alpha")
            assert owner.action("/fixture-pair-beta")
            assert [lane["fixture_chat"] for lane in owner.snapshot()["lanes"]] == ["fixture-alpha", "fixture-beta"]
            assert not owner.snapshot()["binding_verified"]
            assert pairs.registry.resolve(pairs.identity("alpha"), "alpha", first["alpha"]) == first["alpha"]
            for identity, lane, desktop in ((pairs.identity("alpha"), "beta", first["beta"]),
                                             (Identity("codex", "owner-dashboard", "fixture-alpha"), "alpha", first["alpha"])):
                try:
                    pairs.registry.resolve(identity, lane, desktop)
                except Denied:
                    pass
                else:
                    raise AssertionError("Synthetic registry accepted crossed or real provider identity")
        with workspace_ids(map_path) as (reopened, _lease), fixture_pairing(database, reopened) as pairs:
            assert reopened == first
            owner = Session(root, root / "owned.iso", desktop_ids=reopened, fixture_pairs=pairs)
            assert [lane["fixture_chat"] for lane in owner.snapshot()["lanes"]] == ["fixture-alpha", "fixture-beta"]
            assert owner.action("/fixture-revoke-alpha") and not owner.action("/fixture-revoke-alpha")
            assert pairs.chat("beta") == "fixture-beta"
        with workspace_ids(root / "other-lanes.json") as (other, _lease), fixture_pairing(database, other) as pairs:
            assert pairs.chat("beta") is None
            assert not pairs.revoke("beta") and not pairs.pair("beta")
        with workspace_ids(map_path) as (restored, _lease), fixture_pairing(database, restored) as pairs:
            assert pairs.chat("alpha") is None and pairs.chat("beta") == "fixture-beta"
    print("PASS: dashboard test pairings restore exact workspaces; revoked, replacement, crossed and real-provider routes stay unavailable")


def test_input_grant_scope():
    authority = "fixture-provider"
    identity = Identity("codex", authority, "fixture-a")
    gestures = {"actions": [{"name": "click", "x": 15, "y": 20}, {"name": "type", "value": "Synthetic"}]}
    with TemporaryDirectory(prefix="owned-input-grant-") as root, closing(Registry(Path(root) / "binding.sqlite")) as registry:
        for invalidation in ("revoke", "finish-turn"):
            registry.revoke("alpha")
            code = registry.issue(identity, "alpha", "vm", endpoint="endpoint")
            registry.redeem(code, identity, "alpha", "vm")
            followup_turn = "turn-a" if invalidation == "revoke" else "turn-new"
            reads = []
            pipe = BytesIO(lifecycle("fixture-a") + request(tool=API_FIRST_TOOL)
                           + request(tool=FIXTURE_PREVIEW_TOOL, callId="preview")
                           + (b"" if invalidation == "revoke" else
                              lifecycle("fixture-a", status="completed") + lifecycle("fixture-a", "turn-new"))
                           + request(tool=FIXTURE_INPUT_TOOL, turnId=followup_turn, arguments=gestures, callId="input"))

            def api(route, check):
                check(route)
                return {"api_state": "gui_only", "guest_session": "fixture-session", "input_grant": "f" * 64}

            def input_batch(*args):
                reads.append(args)
                return "gui_saved", None

            def preview(route, session, token):
                assert route.identity == identity and session == "fixture-session" and token == "f" * 64
                return "data:image/png;base64,fixture"

            bridge = CodexBinding(registry, authority, pipe, lambda _: {}, try_api_first=api,
                                  run_fixture_input=input_batch, read_fixture_preview=preview)
            bridge.pin_workspace(thread_id="fixture-a", workspace="alpha", desktop="vm", endpoint="endpoint")
            assert bridge.next_request() is None
            proof = bridge.next_request()["result"]
            assert proof["success"] and "fixture-session" not in json.dumps(proof) and "f" * 64 not in json.dumps(proof)
            assert bridge.next_request()["result"]["success"] is True
            if invalidation == "revoke":
                registry.revoke("alpha")
            else:
                assert bridge.next_request() is None and bridge.next_request() is None
            assert bridge.next_request()["result"]["success"] is False
            assert reads == []
    print("PASS: a previously verified input grant dispatches zero input after revocation or turn completion")


if __name__ == "__main__":
    main()
    test_private_workspace_map()
    test_worker_retains_workspace_lease()
    test_fixture_owner_pairing()
    test_input_grant_scope()
