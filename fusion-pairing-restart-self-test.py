"""Exercise real process reconstruction with a disposable SQLite workspace store."""
from contextlib import closing
import io
import json
from pathlib import Path
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent
VM = ("/tmp/fixture-alpha.vmx", "/tmp/fixture-beta.vmx")
NAMES = ("alpha", "beta")


def worker(folder, phase):
    owner = runpy.run_path(str(ROOT / "fusion-owner.py"))
    listing = f"Total running VMs: 2\n{VM[0]}\n{VM[1]}\n"
    ids = owner["PREFLIGHT"]["verify_pair"](*VM, listing)["assignments"]
    routes = {slot: {"inventory_id": inv, "endpoint_id": "guest-" + slot,
                     "provider_binding_id": "thread-" + slot} for slot, inv in ids.items()}
    path = folder / "pairings.sqlite"

    identity_mode = "fixture"

    def authenticate(slot, inv, expected, epoch, *, timeout):
        value = proofs[slot]
        if slot == "alpha":
            if identity_mode == "absent":
                return None
            if identity_mode == "metadata":
                return {"id": expected, "kind": "codex", "hostId": "local",
                        "updatedAt": time.time()}
            if identity_mode == "foreign":
                return dict(value, identity=identity("beta"))
            if identity_mode == "stale":
                return dict(value, identity=identity(slot), observed_at_ms=0)
        return dict(value, identity=identity(slot))

    endpoints = {slot: route["endpoint_id"] for slot, route in routes.items()}
    verifier = owner["FixturePairingVerifier"](path, authenticate, endpoints)
    pairing = verifier.pairing

    def identity(slot):
        return pairing["Identity"]("fixture", "owned", "thread-" + slot)

    def renew(registry, slot):
        code = registry.issue(identity(slot), slot, ids[slot], endpoint=endpoints[slot])
        registry.redeem(code, identity(slot), slot, ids[slot])

    def proof(registry, slot):
        return dict(workspace=slot, inventory_id=ids[slot],
                    provider_binding_id=routes[slot]["provider_binding_id"],
                    epoch=verifier.epoch, authenticated=True, observed_at_ms=time.time_ns()//1_000_000,
                    endpoint_id=endpoints[slot],
                    pairing_revision=registry.revision(identity(slot), slot, ids[slot],
                                                       endpoint=endpoints[slot]))

    if phase == "seed":
        with closing(pairing["Registry"](path)) as registry:
            for slot in NAMES:
                renew(registry, slot)
            proofs = {slot: proof(registry, slot) for slot in NAMES}
        (folder / "old-proofs.json").write_text(json.dumps(proofs))
        return

    proofs = json.loads((folder / "old-proofs.json").read_text())
    dispatched = []

    def guest(slot, inv, endpoint, *, timeout):
        common = dict(workspace=slot, inventory_id=inv, verified=True, revoked=False,
                      observed_at_ms=time.time_ns()//1_000_000)
        return dict(endpoint_id=endpoint, lifecycle=dict(common, state="stopped", generation=1))

    snapshots = []

    def status():
        handler = object.__new__(owner["Handler"])
        handler.path = "/status"
        handler.wfile = io.BytesIO()
        handler.send_response = lambda _: None
        handler.send_header = lambda *_: None
        handler.end_headers = lambda: None
        handler.server = SimpleNamespace(snapshot=lambda: owner["lane_state"](
            VM, lambda *a, **kw: SimpleNamespace(stdout=listing),
            fixture_routes=routes, guest_probe=guest, binding_verifier=verifier))
        handler.do_GET()
        result = json.loads(handler.wfile.getvalue())
        assert not result["ready"] and result["capability_source"] == "offline_fixture"
        snapshots.append(result)
        return [row["capabilities"]["binding"] for row in result["workspaces"]]

    def launch(slot):
        return owner["fixture_lifecycle"]({"workspace": slot, "operation": "launch"},
                                          routes, guest, verifier,
                                          lambda *args: dispatched.append(args))["state"]

    assert status() == ["rejected", "rejected"]
    assert launch("alpha") == launch("beta") == "blocked" and dispatched == []
    with closing(pairing["Registry"](path)) as registry:
        proofs["alpha"] = proof(registry, "alpha")
        assert status() == ["fixture_verified", "rejected"]
        for identity_mode in ("absent", "metadata", "foreign", "stale"):
            assert status() == ["rejected", "rejected"], identity_mode
            assert launch("alpha") == "blocked" and dispatched == [], identity_mode
        identity_mode = "fixture"
        assert launch("beta") == "blocked" and dispatched == []
        registry.revoke("alpha")
        assert status() == ["rejected", "rejected"]
        assert launch("alpha") == "blocked" and dispatched == []
        renew(registry, "alpha")
        assert status() == ["rejected", "rejected"]
        assert launch("alpha") == "blocked" and dispatched == []
        proofs["alpha"] = proof(registry, "alpha")
        assert status() == ["fixture_verified", "rejected"]
        assert launch("alpha") == "unconfirmed"
    assert dispatched == [("alpha", "guest-alpha", "launch")]
    dispatched.clear()
    with closing(pairing["Registry"](path)) as registry:
        proofs["beta"] = proof(registry, "beta")
        proofs["alpha"]["endpoint_id"] = endpoints["beta"]
        assert status() == ["rejected", "fixture_verified"]
        assert launch("alpha") == "blocked" and not dispatched
        del proofs["alpha"]["endpoint_id"]
        assert status() == ["rejected", "fixture_verified"]
        assert launch("alpha") == "blocked" and not dispatched
        beta_revision = proofs["beta"]["pairing_revision"]
        registry.revoke("alpha")
    with closing(pairing["Registry"](path, clock=lambda: 100)) as registry:
        expired = registry.issue(identity("alpha"), "alpha", ids["alpha"], ttl=1,
                                 endpoint=endpoints["alpha"])
        registry.clock = lambda: 101
        try:
            registry.redeem(expired, identity("alpha"), "alpha", ids["alpha"])
        except pairing["Denied"]:
            pass
        else:
            raise AssertionError("Expired code accepted")
        assert status() == ["rejected", "fixture_verified"]
        assert launch("alpha") == "blocked" and not dispatched
        renew(registry, "alpha")
    with closing(pairing["Registry"](path)) as registry:
        proofs["alpha"] = proof(registry, "alpha")
        assert status() == ["fixture_verified", "fixture_verified"]
        assert registry.revision(identity("beta"), "beta", ids["beta"],
                                 endpoint=endpoints["beta"]) == beta_revision
    print(json.dumps(snapshots[-3:]))



def main():
    if len(sys.argv) == 3:
        worker(Path(sys.argv[1]), sys.argv[2])
        return
    with TemporaryDirectory() as tmp:
        for phase in ("seed", "restart"):
            result = subprocess.run([sys.executable, "-B", __file__, tmp, phase],
                                    check=True, capture_output=True, text=True)
            if phase == "restart" and "--snapshots" in sys.argv:
                print(result.stdout.strip())
    print("PASS: restart, revocation, crossed or missing endpoint, absent or foreign identity and stale proof fail closed")


if __name__ == "__main__":
    main()
