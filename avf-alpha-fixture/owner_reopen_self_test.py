"""Exercise lane recovery through the owner session with disposable worker callbacks."""
import argparse
from contextlib import nullcontext
import json
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
from unittest.mock import patch
from urllib.request import urlopen

from codex_stdio_self_test import headless_chrome
from owner import Session, owner_server
from owner_receipts import ReceiptStore
from owner_reopen import run_owner_lanes


def wait_for(read, condition):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        state = read()
        if condition(state):
            return state
        time.sleep(0.02)
    raise AssertionError("Expected owner state did not appear")


class Worker:
    status = None

    def poll(self):
        return self.status


def main():
    with TemporaryDirectory(prefix="owner-reopen-test-") as temp:
        root = Path(temp).resolve()
        desktop_ids = {"alpha": "a" * 32, "beta": "b" * 32}
        directory = root / "receipts"
        directory.mkdir(mode=0o700)
        receipts = ReceiptStore(directory, desktop_ids)
        owner = Session(root, root / "owned.iso", desktop_ids=desktop_ids, receipts=receipts)
        worker_receipts = ReceiptStore.for_worker(root)
        owner.worker = Worker()
        alpha_requested = Event()
        beta_done = Event()
        release_readback = Event()
        verified = []
        reopened = []
        alpha, beta = ("alpha", "beta")
        signature = b"\x89PNG\r\n\x1a\n"
        (root / "beta-before.png").write_bytes(signature + b"beta")

        def start(lane):
            if lane == beta:
                assert beta_done.wait(3)
                return False
            (root / "alpha-after.png").write_bytes(signature + b"alpha")
            (root / "alpha-api-verified").touch()
            (root / "alpha-saved").touch()
            return True

        def reopen(lane):
            reopened.append(lane)
            (root / "alpha-reopened.png").write_bytes(signature + b"new capture")
            alpha_requested.set()
            assert release_readback.wait(3)
            return True

        def verify(lane):
            verified.append(lane)
            return lane + " private guest input"

        def run():
            completed = run_owner_lanes(root, (alpha, beta), start, reopen, verify, archive=worker_receipts.record)
            owner.worker.status = 0 if completed == {alpha, beta} else 1

        runner = Thread(target=run)
        runner.start()
        try:
            ready = wait_for(owner.snapshot, lambda state: state["lanes"][0]["reopen_ready"])
            assert ready["lanes"][1]["input_ready"]
            assert not owner.action("/reopen-beta") and not owner.action("/reopen")
            assert owner.action("/reopen-alpha") and not owner.action("/reopen-alpha")
            assert alpha_requested.wait(3)
            mid = owner.snapshot()["lanes"]
            assert mid[0]["reopening"] and not mid[0]["reopened_verified"]
            assert mid[0]["retained_result"] is None
            assert mid[0]["frame"] == ready["lanes"][0]["frame"]
            assert mid[1]["input_ready"] and mid[1]["frame"] == ready["lanes"][1]["frame"]
            assert owner.read_bound_status(beta, owner.desktop_ids[beta])["state"] == "running"
        finally:
            beta_done.set()
            release_readback.set()
            runner.join(timeout=4)

        final = owner.snapshot()
        assert not runner.is_alive() and final["stage"] == "partial"
        assert final["lanes"][0]["reopened_verified"] and final["lanes"][1]["failed"]
        assert not final["lanes"][1]["reopened_verified"]
        assert reopened == [alpha] and verified == [alpha, alpha]
        marker = final["lanes"][0]["retained_result"]
        assert marker["marker"] == "alpha private guest input"
        assert receipts.path(alpha).stat().st_mode & 0o077 == 0
        # Copy an authentic record under Beta's filename to simulate a crossed archive.
        receipts.path(beta).touch(mode=0o600)
        receipts.path(beta).write_bytes(receipts.path(alpha).read_bytes())
        restart = root / "restart"
        restart.mkdir(mode=0o700)
        reopened_session = Session(restart, root / "owned.iso", desktop_ids=desktop_ids,
                                   receipts=ReceiptStore(directory, desktop_ids))
        history = reopened_session.snapshot()
        assert history["stage"] == "idle" and not history["binding_verified"]
        assert history["lanes"][0]["retained_result"] == marker
        assert history["lanes"][1]["retained_result"] is None and history["lanes"][1]["archive_failed"]
        assert all(not lane["reopen_ready"] and not lane["running"] and lane["frame"] is None for lane in history["lanes"])
    print("PASS: independent reopen retained Alpha only after readback, and a fresh dashboard refused a crossed receipt")


def test_staged_launch():
    with TemporaryDirectory(prefix="owner-staged-launch-test-") as temp:
        root = Path(temp).resolve()
        owner = Session(root, root / "owned.iso")
        with patch("owner.subprocess.Popen", return_value=Worker()) as spawn:
            assert owner.action("/start-alpha")
            assert "--staged-launch" in spawn.call_args.args[0]
        assert not owner.action("/start-alpha") and not owner.action("/start")
        assert not owner.action("/input-beta")
        assert owner.read_bound_status("beta", owner.desktop_ids["beta"])["state"] == "idle"

        starts = []
        release = Event()

        def boot(lane):
            starts.append(lane)
            assert release.wait(3)
            return False

        runner = Thread(target=run_owner_lanes,
                        args=(root, ("alpha", "beta"), boot, None, None),
                        kwargs={"launch_window": 2})
        runner.start()
        try:
            wait_for(lambda: starts.copy(), lambda started: started == ["alpha"])
            assert owner.snapshot()["lanes"][1]["launch_ready"]
            assert not (root / "run-start-beta").exists()
            assert owner.action("/start-beta") and not owner.action("/start-beta")
            wait_for(lambda: starts.copy(), lambda started: started == ["alpha", "beta"])
            assert not owner.snapshot()["lanes"][1]["launch_ready"]
        finally:
            release.set()
            runner.join(timeout=4)
        assert not runner.is_alive()

    with TemporaryDirectory(prefix="owner-launch-expiry-test-") as temp:
        root = Path(temp)
        (root / "run-start-alpha").touch()
        starts.clear()
        run_owner_lanes(root, ("alpha", "beta"), starts.append, None, None, launch_window=0.1)
        assert starts == ["alpha"] and (root / "beta-launch-expired").is_file()
    print("PASS: staged launch waited for each lane's own request and expired unrequested Beta")


def test_manual_input_isolation():
    with TemporaryDirectory(prefix="owner-manual-input-test-") as temp:
        root = Path(temp)
        owner = Session(root, root / "owned.iso")
        owner.worker = Worker()
        for lane in ("alpha", "beta"):
            (root / f"{lane}-before.png").write_bytes(b"\x89PNG\r\n\x1a\nidentical")
        alpha, beta = owner.snapshot()["lanes"]
        assert alpha["capture_id"] != beta["capture_id"]
        choice = {"x": 155, "y": 126, "text": "alpha private guest input", "capture_id": alpha["capture_id"]}
        for invalid in ({"x": True}, {"y": 480}, {"text": "beta private guest input"}):
            try:
                owner.action("/manual-alpha", choice | invalid)
            except ValueError:
                pass
            else:
                raise AssertionError("Invalid manual input was accepted")
        assert not owner.action("/manual-alpha", choice | {"capture_id": beta["capture_id"]})
        assert not list(root.glob("manual-*"))
        assert owner.action("/manual-alpha", choice)
        assert json.loads((root / "manual-alpha.json").read_text()) == choice
        assert not owner.action("/manual-alpha", choice) and not owner.action("/input")
        assert owner.snapshot()["lanes"][1]["input_ready"] and not (root / "manual-beta.json").exists()
    print("PASS: stale and crossed frame IDs, invalid coordinates and peer markers dispatch zero input")


def test_paired_manual_input():
    with TemporaryDirectory(prefix="owner-paired-manual-test-") as temp:
        root = Path(temp)
        owner = Session(root, root / "owned.iso")
        owner.worker = Worker()
        for lane in ("alpha", "beta"):
            (root / f"{lane}-before.png").write_bytes(b"\x89PNG\r\n\x1a\nidentical")
        choices = {
            lane["name"]: {"x": 155 + index * 50, "y": 126, "text": lane["name"] + " private guest input",
                           "capture_id": lane["capture_id"]}
            for index, lane in enumerate(owner.snapshot()["lanes"])
        }
        crossed = choices | {"beta": choices["beta"] | {"capture_id": choices["alpha"]["capture_id"]}}
        assert not owner.action("/manual-pair", crossed)
        assert owner.snapshot()["pair_ready"] and not list(root.glob("manual-*"))
        assert owner.action("/manual-pair", choices)
        assert json.loads((root / "manual-pair.json").read_text()) == choices
        assert not list(root.glob("manual-*.pending"))
        assert not owner.action("/manual-pair", choices)
        assert not owner.action("/manual-beta", choices["beta"]) and not owner.action("/input")
        assert all(not lane["input_ready"] for lane in owner.snapshot()["lanes"])
    print("PASS: two valid choices are queued together, a crossed choice queues neither, and the grant cannot be repeated")


def test_mixed_fixture_admission():
    with TemporaryDirectory(prefix="owner-mixed-lanes-test-") as temp:
        root = Path(temp)
        owner = Session(root, root / "owned.iso")
        owner.worker = Worker()
        frame = b"\x89PNG\r\n\x1a\nfixture"
        (root / "alpha-before.png").write_bytes(frame)
        assert not owner.action("/input-mixed") and not (root / "run-mixed").exists()
        (root / "beta-before.png").write_bytes(frame)
        assert owner.action("/input-mixed") and (root / "run-mixed").is_file()
        assert not owner.action("/input-mixed") and not owner.action("/input-beta")
        assert not owner.snapshot()["pair_ready"]
        assert owner.snapshot()["paired_input_overlap"] is None
        for lane, receipt in (("alpha", "api-saved"), ("beta", "api-verified")):
            (root / f"{lane}-{receipt}").touch()
            (root / f"{lane}-saved").touch()
            (root / f"{lane}-reopen-ready").touch()
            (root / f"{lane}-after.png").write_bytes(frame)
        alpha, beta = owner.snapshot()["lanes"]
        assert alpha["saved"] and alpha["api_save_verified"] and not alpha["api_no_write_verified"]
        assert beta["saved"] and beta["api_no_write_verified"] and not beta["api_save_verified"]
        (root / "alpha-api-verified").touch()
        assert not owner.snapshot()["lanes"][0]["saved"]
    print("PASS: both lanes are required for the mixed grant and conflicting API receipts fail closed")


def test_paired_host_overlap(chrome=None):
    with TemporaryDirectory(prefix="owner-host-overlap-test-") as temp:
        root = Path(temp).resolve()
        owner = Session(root, root / "owned.iso")
        owner.worker = Worker()
        (root / "run-input").touch()
        for lane in ("alpha", "beta"):
            for mark in ("api-verified", "saved", "reopen-ready"):
                (root / f"{lane}-{mark}").touch()
            (root / f"{lane}-after.png").write_bytes(b"\x89PNG\r\n\x1a\nfixture")

        def save_holds(lane, pointer, keyboard, *, workspace=None):
            path = root / f"{lane}-held-input.json"
            receipt = {
                "workspace": workspace or lane,
                "holds": {kind: {"downAckNs": start * 1_000_000, "releaseReadyNs": end * 1_000_000}
                          for kind, (start, end) in (("pointer", pointer), ("keyboard", keyboard))},
            }
            path.touch(mode=0o600)
            path.write_text(json.dumps(receipt))

        with owner_server(owner) as server:
            origin = f"http://127.0.0.1:{server.server_port}"
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
            thread.start()
            try:
                def read_overlap():
                    with urlopen(origin + "/status", timeout=3) as response:
                        state = json.load(response)
                    assert all(lane["saved"] for lane in state["lanes"]) and not state["binding_verified"]
                    return state["paired_input_overlap"]

                save_holds("alpha", (100, 350), (700, 960))
                assert read_overlap() == {"state": "unconfirmed"}
                save_holds("beta", (400, 650), (1000, 1300))
                assert read_overlap() == {"state": "unconfirmed"}
                save_holds("beta", (200, 400), (837, 1120))
                assert read_overlap() == {"state": "unconfirmed"}
                save_holds("beta", (200, 400), (835, 1120), workspace="alpha")
                assert read_overlap() == {"state": "unconfirmed"}
                save_holds("beta", (200, 400), (835, 1120))
                expected = {"state": "verified", "lower_bound_ms": {"pointer": 150, "keyboard": 125}}
                assert read_overlap() == expected
                with headless_chrome(chrome, root) if chrome else nullcontext() as port:
                    if port:
                        driver = Path(__file__).with_name("owner_status_check_render_self_test.mjs")

                        def verify_rendered(mode):
                            result = run(["node", str(driver), port, origin, mode],
                                         capture_output=True, text=True, timeout=10)
                            assert result.returncode == 0, result.stderr
                            assert result.stdout.splitlines() == ["waiting", "verified"]

                        verify_rendered("avf-overlap")
                        save_holds("beta", (400, 650), (1000, 1300))
                        verify_rendered("avf-overlap-unconfirmed")
            finally:
                server.shutdown()
                thread.join(timeout=3)
        assert not thread.is_alive()
    print("PASS: AVF owner compared both saved guest hold windows, reporting 150 ms pointer and 125 ms keyboard "
          "for the disposable inputs. Missing, serial, insufficient and crossed timing left both lane saves available.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--headless-chrome")
    args = parser.parse_args()
    main()
    test_staged_launch()
    test_manual_input_isolation()
    test_paired_manual_input()
    test_mixed_fixture_admission()
    test_paired_host_overlap(args.headless_chrome)
