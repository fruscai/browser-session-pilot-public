"""Exercise the registry from disposable trusted-adapter test identities."""
from contextlib import closing, redirect_stderr, redirect_stdout
import importlib.util
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

spec = importlib.util.spec_from_file_location(
    "pairing", Path(__file__).with_name("workspace-pairing.py"))
pairing = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pairing)


def reject(action, *args, **kwargs):
    try:
        action(*args, **kwargs)
    except pairing.Denied:
        return
    raise AssertionError("Unexpected authorization")


def main():
    a = pairing.Identity("fixture", "issuer", "session-a")
    b = pairing.Identity("fixture", "issuer", "session-b")
    foreign_issuer = pairing.Identity("fixture", "foreign", "session-a")
    now = [100]
    captured = StringIO()
    with TemporaryDirectory() as directory, redirect_stdout(captured), redirect_stderr(captured):
        path = Path(directory) / "registry.sqlite"
        with closing(pairing.Registry(path, lambda: now[0])) as registry:
            expired = registry.issue(a, "alpha", "desktop-a", 10)
            now[0] += 10
            reject(registry.redeem, expired, a, "alpha", "desktop-a")
            code = registry.issue(a, "alpha", "desktop-a")
            reject(registry.issue, b, "beta", "desktop-a")
            other = registry.issue(b, "beta", "desktop-b", endpoint="guest-beta")
            reject(registry.resolve, a, "alpha", "desktop-a")
            reject(registry.redeem, code, foreign_issuer, "alpha", "desktop-a")
            reject(registry.redeem, code, a, "beta", "desktop-b")
            assert all(secret.encode() not in path.read_bytes() for secret in (expired, code, other))
            registry.redeem(code, a, "alpha", "desktop-a")
            registry.redeem(other, b, "beta", "desktop-b")

        with closing(pairing.Registry(path)) as registry:
            assert registry.resolve(a, "alpha", "desktop-a") == "desktop-a"
            reject(registry.revision, a, "alpha", "desktop-a", endpoint="guest-alpha")
            assert registry.revision(b, "beta", "desktop-b", endpoint="guest-beta")
            reject(registry.revision, b, "beta", "desktop-b", endpoint="guest-alpha")
            reject(registry.redeem, code, a, "alpha", "desktop-a")
            reject(registry.resolve, b, "alpha", "desktop-a")
            reject(registry.resolve, a, "alpha", "desktop-b")
            reject(registry.resolve, a, "alpha", "mac")
            registry.revoke("alpha")
            reject(registry.resolve, a, "alpha", "desktop-a")
            reject(registry.redeem, code, a, "alpha", "desktop-a")
            assert registry.resolve(b, "beta", "desktop-b") == "desktop-b"
            reject(registry.issue, a, "alpha", "desktop-a", endpoint="guest-beta")
            code = registry.issue(a, "alpha", "desktop-a", endpoint="guest-alpha")
            registry.redeem(code, a, "alpha", "desktop-a")
        with closing(pairing.Registry(path)) as registry:
            assert registry.revision(a, "alpha", "desktop-a", endpoint="guest-alpha")
            assert registry.revision(b, "beta", "desktop-b", endpoint="guest-beta")
    assert captured.getvalue() == ""
    print("PASS: expiry, one use, reopen, identity and target isolation, revocation, no secret output")
    print("PASS: endpoint-less and crossed routes cannot become endpoint bindings; explicit renewals persist")


if __name__ == "__main__":
    main()
