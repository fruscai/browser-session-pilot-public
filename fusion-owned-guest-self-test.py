"""Exercise the owned Chromium command's read-only preflight without booting a guest."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import runpy
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from guest_fixture_store import fixture_profile


HERE = Path(__file__).resolve().parent
COMMAND = HERE / "fusion-owned-guest.py"
HEADERS = "Name Version Rev Tracking Publisher Notes\n"


def synthetic_snap(root):
    snap = root / "snap"
    launcher = root / "chromium"
    revision = root / "revisions/832"
    active = revision.parent / "current"
    (revision / "meta").mkdir(parents=True)
    (revision / "meta/snap.yaml").touch()
    active.symlink_to(revision.name, target_is_directory=True)
    launcher.symlink_to(snap.name)
    calls = root / "inventory-reads"
    listing = root / "listing.txt"
    listing.write_text(HEADERS + "chromium 140.0.0 832 latest/stable canonical** -\n")
    snap.write_text('#!/bin/sh\nset -eu\ntest "$#" = 2\ntest "$1" = list\ntest "$2" = chromium\n'
                    f'printf "x\\n" >> {shlex.quote(str(calls))}\ncat {shlex.quote(str(listing))}\n')
    snap.chmod(0o700)
    return {"SNAP": snap, "CHROMIUM": launcher, "CHROMIUM_MOUNT": active}, listing, calls


def test_preflight():
    main = runpy.run_path(str(COMMAND))["main"]
    helpers = runpy.run_path(str(HERE / "gui-guest.py"))
    with TemporaryDirectory(prefix="owned-browser-preflight-") as directory:
        root = Path(directory).resolve()
        data = root / "profile"
        data.mkdir(mode=0o700)
        cert, key = root / "cert.pem", root / "key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=owned-preflight-test", "-out", str(cert), "-keyout", str(key)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=10)
        settings, listing, calls = synthetic_snap(root)
        base = [str(COMMAND), "--workspace", "alpha", "--inventory-id", "inventory-a", "--endpoint-id", "endpoint-a",
                "--workspace-data", str(data), "--bind", "127.0.0.1", "--port", "0",
                "--cert", str(cert), "--key", str(key), "--client-ca", str(cert)]

        def check(*extra, args=base, exit_code=0):
            output = StringIO()
            with patch.object(sys, "argv", [*args, *extra]), redirect_stdout(output):
                assert main() == exit_code
            raw = output.getvalue()
            assert all(value not in raw for value in (str(root), "endpoint-a", "inventory-a", "private guest input"))
            report = json.loads(raw)
            assert report["browser_and_display_verified"] is False
            assert report["ready_for_launch_checks"] is (exit_code == 0)
            return report

        with patch("platform.system", return_value="Darwin"):
            report = check("--preflight", exit_code=2)
            assert report["platform"] == "unsupported" and not calls.exists() and not list(data.iterdir())

        settings["geteuid"] = lambda: 12345
        with patch.dict(main.__globals__, settings), patch("platform.system", return_value="Linux"), \
                patch("shutil.which", return_value="/usr/bin/fixture-test"), patch("ctypes.CDLL"):
            ready = check("--preflight")
            assert ready["chromium_package"] == "installed" and ready["workspace_data"] == "empty"
            assert ready["tls_material"] == "configured" and calls.read_text() == "x\n"
            assert ready["workflow_mode"] == "gui_fallback"
            assert check("--preflight", "--api-save")["workflow_mode"] == "api_save"
            assert not list(data.iterdir()), "Preflight initialized private workspace storage"

            def present(revision="832", publisher="canonical**", notes="-"):
                listing.write_text(HEADERS + f"chromium 140.0.0 {revision} latest/stable {publisher} {notes}\n")

            present(notes="devmode")
            assert check(exit_code=2)["chromium_package"] == "installation_not_eligible"
            present(revision="900")
            assert check("--preflight", exit_code=2)["chromium_package"] == "selected_revision_unconfirmed"
            present(revision="x1", publisher="-")
            assert check("--preflight", exit_code=2)["chromium_package"] == "installation_not_eligible"
            present()

            expected = helpers["MIXED_TEXT"]["mixed-a"]
            with fixture_profile(data, "mixed-a", "inventory-a", "endpoint-a", expected) as profile:
                assert check("--preflight", exit_code=2)["workspace_data"] == "in_use"
                profile.save(expected)
            previous = {path.name: path.read_bytes() for path in data.iterdir()}
            assert check("--preflight")["workspace_data"] == "saved"
            enrollment = root / "guest-material"
            enrollment.mkdir(mode=0o700)
            manifest = enrollment / "worker.json"
            manifest.write_text(json.dumps({"workspace": "alpha", "inventory_id": "inventory-a",
                                            "endpoint_id": "endpoint-a", "address": "192.168.58.20", "port": 8745}))
            for name, source in (("server.pem", cert), ("server.key", key), ("client.pem", cert)):
                (enrollment / name).write_bytes(source.read_bytes())
            for item in enrollment.iterdir():
                item.chmod(0o600)
            enrolled = [str(COMMAND), "--enrollment", str(enrollment), "--workspace-data", str(data), "--preflight"]
            assert check(args=enrolled)["workspace_data"] == "saved"

            def reject(*extra):
                with patch.object(sys, "argv", [*enrolled, *extra]), redirect_stderr(StringIO()):
                    try:
                        main()
                    except SystemExit as error:
                        assert error.code == 2
                    else:
                        raise AssertionError("Unsafe enrollment passed")

            reject("--endpoint-id", "unexpected")
            manifest.chmod(0o644)
            reject()
            manifest.chmod(0o600)
            prior_manifest = manifest.read_text()
            manifest.write_text(prior_manifest.replace("endpoint-a", "different-id"))
            assert check(args=enrolled, exit_code=2)["workspace_data"] == "unavailable_or_crossed"
            crossed = base.copy()
            crossed[crossed.index("endpoint-a")] = "wrong"
            assert check(args=crossed, exit_code=2)["workspace_data"] == "unavailable_or_crossed"
            wrong_key = base.copy()
            wrong_key[wrong_key.index(str(key))] = str(cert)
            assert check("--preflight", args=wrong_key, exit_code=2)["tls_material"] == "unavailable"
            assert previous == {path.name: path.read_bytes() for path in data.iterdir()}
    print("PASS: the owned Chromium entry distinguished installed, ineligible and stale Snap revisions, "
          "busy and crossed storage, retained saves and invalid TLS. Preflight created no worker or listener.")
    print("PASS: the guest enrollment entry reopened its own profile and rejected overrides, public files and crossed identities.")


def test_held_input_scope():
    service = runpy.run_path(str(HERE / "fusion-guest-status.py"))
    record = runpy.run_path(str(HERE / "native_input.py"))["record_event"]
    with TemporaryDirectory() as work:
        proof = Path(work) / "proof"
        run = {"workspace": "mixed-a", "run_id": "1" * 32}
        observer = service["HeldInput"](proof, run["workspace"], run["run_id"])
        peer, token = b"approved-client", "a" * 64

        def deny(who, grant):
            try:
                observer.sample(who, grant)
            except PermissionError:
                return
            raise AssertionError("Guest disclosed an input hold to a crossed or inactive scope")

        deny(peer, token)
        with observer.input_scope(peer, token):
            with observer.hold("pointer", "primary"):
                assert observer.sample(peer, token) is None
                record(proof, run, json.dumps(["pointerdown", "primary", "", 10]))
                down = observer.sample(peer, token)
                assert down["kind"] == "pointer" and down["browser_start_us"] == 10
                assert observer.sample(peer, token) == down
                deny(b"other-client", token)
                deny(peer, "b" * 64)
            assert observer.sample(peer, token) is None
            with observer.hold("pointer", "primary"):
                assert observer.sample(peer, token) is None
        deny(peer, token)
    print("PASS: held input required the matching active token and client, a fresh browser press and an open dispatch window.")


if __name__ == "__main__":
    test_preflight()
    test_held_input_scope()
