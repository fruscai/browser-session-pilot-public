"""Check held-input evidence and optionally reopen owned fixtures over loopback."""
import argparse
import base64
from contextlib import contextmanager
from copy import deepcopy
import fcntl
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import platform
from pathlib import Path
import runpy
import subprocess
import struct
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from unittest.mock import patch
import zlib

from native_input import SAVED_SELECTIONS, WORKFLOWS, begin_run, mixed_browser_holds, record_readback, write_selection


def test_native_target_inventory():
    root = Path(__file__).resolve().parent
    command = [sys.executable, "-B", str(root / "native-preflight.py")]
    inventory = json.loads((root / "evidence/native-preflight/2026-11-26-input.json").read_text())
    inventory["live_cloud_desktop_inventory_available"] = True
    eligible = dict.fromkeys(("attached", "native_computer_use", "isolated_from_mac", "fixture_authorized"), True)
    alpha = dict(eligible, desktop_id="alpha", native_input_id="private-native-alpha")
    beta = dict(eligible, desktop_id="beta", native_input_id="private-native-beta")

    def check(rows, expected, **gaps):
        normalized = {**inventory, "observed_desktops": rows}
        result = subprocess.run(command, input=json.dumps(normalized), capture_output=True,
                                text=True, check=True, timeout=4)
        assert "private-native-" not in result.stdout
        report = json.loads(result.stdout)
        assert report["eligible_distinct_native_desktops"] == expected
        assert report["missing_eligible_native_desktops"] == 2 - len(expected)
        assert report["ready_for_native_test"] is (len(expected) == 2)
        assert report["unique_saved_cloud_configurations"] == 1
        for lane, gap in gaps.items():
            assert gap in report["observed_desktop_gaps"][lane]

    check([alpha, beta, dict(alpha)], ["alpha", "beta"])
    check([dict(eligible, desktop_id="alpha"), beta], ["beta"], alpha="native_input_id")
    check([dict(alpha, native_input_id=True), beta], ["beta"], alpha="native_input_id")
    shared = dict(beta, native_input_id=alpha["native_input_id"])
    check([alpha, shared], [], alpha="independent_input_target", beta="independent_input_target")
    check([alpha, beta, dict(alpha, native_input_id="private-native-other")], ["beta"],
          alpha="consistent_input_target")
    check([alpha, beta, dict(alpha, fixture_authorized=False)], ["beta"], alpha="fixture_authorized")
    check([alpha, beta, dict(alpha, desktop_id=None, source="unidentified-observation")], ["beta"],
          alpha="independent_input_target")
    check(inventory["observed_desktops"], [], **{"shared-mac": "native_input_id"})
    print("PASS: native target preflight requires independent input handles and rejects shared, missing, or conflicting observations")


def write_log(folder, role, offset, run_id, clock_offset=0):
    folder.mkdir(exist_ok=True)
    run = {"workspace": role, "run_id": run_id}
    (folder / "proof.native-run").write_text(json.dumps(run))
    queries, readback = WORKFLOWS[role]
    write_selection(folder / "proof", run, SAVED_SELECTIONS[role])
    record_readback(folder / "proof", run, readback)
    prefixes = [query[:i] for query in queries for i in range(1, len(query) + 1)]
    (folder / "proof.inputs").write_text("".join(
        json.dumps({"run_id": run_id, "at_ns": i, "value": value}) + "\n"
        for i, value in enumerate(prefixes, start=1)
    ))
    events = [[role, run_id, "pointerdown", "primary", "", 1_000],
              [role, run_id, "pointerup", "primary", "", 21_000]]
    for index, key in enumerate("".join(queries)):
        start = 30_000 + offset + index * 20_000
        code = "Space" if key == " " else "Key" + key.upper()
        events.extend([[role, run_id, "keydown", code, key, start], [role, run_id, "keyup", code, key, start + 4_000]])
    # Emulate HTTP receipts that arrived out of order.
    for event in events:
        event[-1] += clock_offset
    (folder / "proof.native-events").write_text("".join(json.dumps(row) + "\n" for row in reversed(events)))


def test_evidence():
    with TemporaryDirectory(prefix="native-held-input-test-") as directory:
        a, b = (Path(directory) / part for part in ("a", "b"))
        argv = [sys.executable, str(Path(__file__).with_name("native_input.py")), str(a), str(b),
                "--clock-error-ms", "1"]
        write_log(a, "native-directory", 0, "a" * 32)
        for offset, expected in ((0, True), (3_000, False), (10_000, False)):
            write_log(b, "native-jobs", offset, "b" * 32)
            result = subprocess.run(argv, capture_output=True, text=True, check=False)
            assert result.returncode == (0 if expected else 1)
            report = json.loads(result.stdout)
            assert report["both_held_inputs_overlap"] is expected
            assert report["same_run_readbacks_verified"] is True
            assert report["persisted_selections_verified"] is True
            assert report["overlap_lower_bound_ms"]["pointer"] == "18"
            assert report["native_provider_provenance_verified"] is False
            assert "recorded_native_targets_match_runs" not in report

        eligibility = dict.fromkeys(("attached", "native_computer_use", "isolated_from_mac", "fixture_authorized"), True)
        assignments = {
            role: {"run_id": run_id, "desktop_id": desktop, "native_input_id": "private-native-" + desktop}
            for role, run_id, desktop in (("native-directory", "a" * 32, "alpha"), ("native-jobs", "b" * 32, "beta"))
        }
        inventory = {
            "cloud_environments": [], "live_cloud_desktop_inventory_available": True, "browser_providers": [],
            "observed_desktops": [{**eligibility, "desktop_id": record["desktop_id"],
                                   "native_input_id": record["native_input_id"]} for record in assignments.values()],
            "workspaces": assignments,
        }
        target_file = Path(directory) / "targets.json"
        target_file.write_text(json.dumps(inventory))
        with_targets = [*argv, "--target-inventory", str(target_file)]
        write_log(b, "native-jobs", 0, "b" * 32)
        result = subprocess.run(with_targets, capture_output=True, text=True, check=True, timeout=4)
        report = json.loads(result.stdout)
        assert report["recorded_native_targets_match_runs"] and report["both_held_inputs_overlap"]
        assert report["native_provider_provenance_verified"] is False
        assert "private-native-" not in result.stdout
        for change, message in (
            (lambda data: data["workspaces"]["native-jobs"].update(run_id="c" * 32), "different run"),
            (lambda data: data["workspaces"]["native-jobs"].update(native_input_id="private-native-alpha"), "crossed"),
            (lambda data: data["workspaces"]["native-jobs"].update(
                desktop_id="alpha", native_input_id="private-native-alpha"), "select one native desktop"),
            (lambda data: data["observed_desktops"][1].update(native_input_id="private-native-alpha"), "eligible"),
            (lambda data: data["observed_desktops"][1].update(fixture_authorized=False), "eligible"),
            (lambda data: data["workspaces"].pop("native-jobs"), "both fixture workspaces"),
        ):
            changed = deepcopy(inventory)
            change(changed)
            target_file.write_text(json.dumps(changed))
            failure = subprocess.run(with_targets, capture_output=True, text=True, timeout=4)
            assert failure.returncode == 1 and message in failure.stderr and not failure.stdout
            assert "private-native-" not in failure.stderr
        target_file.write_text(json.dumps(inventory))
        write_log(b, "native-jobs", 10_000, "b" * 32)
        result = subprocess.run(with_targets, capture_output=True, text=True, timeout=4)
        assert result.returncode == 1 and not json.loads(result.stdout)["both_held_inputs_overlap"]
        print("PASS: native overlap review cross-checked both exact run and desktop records without claiming provider provenance")

        previous = Path(directory) / "previous"
        write_log(previous, "native-jobs", 0, "c" * 32)
        for name, message in (("proof.native-result", "different run"), ("proof.inputs", "different run"),
                              ("proof.native-state", "different workspace or run"),
                              ("proof.native-events", "different workspace or run")):
            write_log(b, "native-jobs", 0, "b" * 32)
            (b / name).write_bytes((previous / name).read_bytes())
            failure = subprocess.run(argv, capture_output=True, text=True, check=False)
            assert failure.returncode == 1 and message in failure.stderr
        write_log(b, "native-jobs", 0, "b" * 32)
        write_selection(b / "proof", {"workspace": "native-jobs", "run_id": "b" * 32}, [])
        failure = subprocess.run(argv, capture_output=True, text=True, check=False)
        assert failure.returncode == 1 and "Persisted fixture selection differs" in failure.stderr

        write_log(b, "native-directory", 0, "b" * 32)
        failure = subprocess.run(argv, capture_output=True, text=True, check=False)
        assert failure.returncode == 1 and "different workspace" in failure.stderr
        try:
            begin_run(b / "proof", "native-directory")
        except ValueError:
            pass
        else:
            raise AssertionError("The native fixture reused existing proof")

        # The job browser clock runs two seconds ahead of the directory browser.
        clock_file = Path(directory) / "clock.json"
        argv = argv[:-2] + ["--clock-evidence", str(clock_file)]
        evidence = {"reference": "test-reference", "workspaces": {}}
        for role, run_id, bias in (("native-directory", "a" * 32, 1_000_000),
                                   ("native-jobs", "b" * 32, 3_000_000)):
            evidence["workspaces"][role] = {
                "run_id": run_id, "allowance_us": 100,
                "before": [100, 150 + bias, 200],
                "after": [1_000_000, 1_000_050 + bias, 1_000_100],
            }
        clock_file.write_text(json.dumps(evidence))
        write_log(a, "native-directory", 0, "a" * 32, 1_000_000)
        for offset, expected in ((0, True), (4_000, False)):
            write_log(b, "native-jobs", offset, "b" * 32, 3_000_000)
            result = subprocess.run(argv, capture_output=True, text=True, check=False)
            assert result.returncode == (0 if expected else 1), result.stderr
            report = json.loads(result.stdout)
            assert report["overlap_lower_bound_ms"] == {
                "pointer": "19.7", "keyboard": "3.7" if expected else "-0.3",
            }
            assert report["native_provider_provenance_verified"] is False
        job_clock = evidence["workspaces"]["native-jobs"]
        for key, value, message in (
            ("run_id", "c" * 32, "different run"),
            ("allowance_us", True, "measured resolution and drift"),
            ("before", [200, 3_000_150, 100], "Invalid reference clock bracket"),
            ("after", [1_000_000, 3_030_000, 1_000_100], "must bracket all held inputs"),
            ("after", [1_000_000, 4_050_000, 1_000_100], "disagree with the measured full-run allowance"),
        ):
            previous = job_clock[key]
            job_clock[key] = value
            clock_file.write_text(json.dumps(evidence))
            failure = subprocess.run(argv, capture_output=True, text=True, check=False)
            assert failure.returncode == 1 and message in failure.stderr, failure.stderr
            job_clock[key] = previous
    print("PASS: paired hold overlap, conservative clock bounds, serialized keys, and crossed fixture rejection")
    print("PASS: exact receipts and input traces from an older run of the same role cannot be mixed into a fresh run")
    print("PASS: common-reference brackets account for browser clock offsets and reject stale or invalid samples")


@contextmanager
def fixture(role, folder, *options):
    port = folder / "proof.port"
    port.unlink(missing_ok=True)
    command = [sys.executable, "-B", str(Path(__file__).with_name("social-fixture.py")),
               role, str(folder / "proof"), *options]
    process = subprocess.Popen(command)
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and process.poll() is None:
            if port.exists() and (value := port.read_text()) != "":
                yield f"http://127.0.0.1:{int(value)}"
                return
            time.sleep(0.02)
        raise AssertionError(f"{role} fixture failed to publish a loopback port")
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def request(url, path, *, fields=None, expected=200):
    try:
        with urlopen(url + path, data=None if fields is None else urlencode(fields).encode(), timeout=3) as reply:
            assert reply.status == expected
            return reply.read().decode()
    except HTTPError as response:
        with response:
            assert response.code == expected, response.code


def save_without_following(worker, url, text):
    save = Request(url + "/save", data=urlencode({"description": text}).encode())
    try:
        worker["fixture_urlopen"](save, timeout=3)
    except HTTPError as redirect:
        with redirect:
            assert redirect.code == 303 and redirect.headers["Location"] == "/?edit=1"
    else:
        raise AssertionError("Owned fixture save did not require a separate reopen")


def test_reopen():
    with TemporaryDirectory(prefix="native-fixture-reopen-") as temporary:
        alpha, beta = (Path(temporary) / role for role in WORKFLOWS)
        for folder in (alpha, beta):
            folder.mkdir()
        with fixture("native-directory", alpha) as directory, fixture("native-jobs", beta) as jobs:
            for name in SAVED_SELECTIONS["native-directory"]:
                request(directory, "/follow", fields={"person": name})
            request(directory, "/")
            request(jobs, "/shortlist", fields={"job": "atlas"})
            request(jobs, "/?application=atlas")
        paths = [folder / name for folder in (alpha, beta)
                 for name in ("proof", "proof.native-result", "proof.native-state", "proof.native-run")]
        saved = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in paths}
        with fixture("native-directory", alpha, "--reopen") as directory, fixture("native-jobs", beta, "--reopen") as jobs:
            page = request(directory, "/")
            assert "Read-only saved state" in page
            assert page.count(">Following</strong>") == 2
            assert "Pax Briarbell</strong><div class=\"role\">Lantern Conductor</div></div><span>Not following" in page
            job_page = request(jobs, "/?application=atlas")
            assert "Shortlisted: Atlas Curator (AT-17)" in job_page
            assert "/shortlist" not in job_page
            request(directory, "/follow", fields={"person": "Pax Briarbell"}, expected=405)
            request(jobs, "/shortlist", fields={"job": "atlas"}, expected=405)
            assert all((path.read_bytes(), path.stat().st_mtime_ns) == prior for path, prior in saved.items())
            (beta / "proof.native-state").write_bytes((alpha / "proof.native-state").read_bytes())
            request(jobs, "/?application=atlas", expected=409)
            assert request(directory, "/") == page
    print("PASS: two restarted fixture processes render exact separate saved state, reject writes and isolate a crossed record")


def test_owned_profile_restart():
    from guest_fixture_store import fixture_profile, persist

    worker = runpy.run_path(str(Path(__file__).with_name("gui-guest.py")))
    texts = worker["MIXED_TEXT"]
    with TemporaryDirectory(prefix="owned-profile-restart-") as temporary:
        root = Path(temporary).resolve()
        alpha_data, beta_data, alpha_run, beta_run, reopened, pending = (
            root / name for name in ("alpha-data", "beta-data", "alpha-run", "beta-run", "reopened", "pending"))
        for directory in (alpha_data, beta_data, alpha_run, beta_run, reopened, pending):
            directory.mkdir(mode=0o700)
        alpha_args = ("--workspace-data", str(alpha_data), "alpha-inventory", "alpha-endpoint")
        beta_args = ("--workspace-data", str(beta_data), "beta-inventory", "beta-endpoint")
        with fixture("mixed-b", beta_run, *beta_args) as beta:
            request(beta, "/save", fields={"description": texts["mixed-b"]})
            request(beta, "/?edit=1")
            beta_before = request(beta, "/fixture-api/result")
            with fixture("mixed-a", alpha_run, *alpha_args) as alpha:
                try:
                    with fixture_profile(alpha_data, "mixed-a", *alpha_args[-2:], texts["mixed-a"]):
                        raise AssertionError("Two workers acquired the same saved profile")
                except ValueError as error:
                    assert "Another fixture worker" in str(error)
                request(alpha, "/save", fields={"description": texts["mixed-b"]}, expected=409)
                save_without_following(worker, alpha, texts["mixed-a"])
                request(alpha, "/fixture-api/result", expected=409)
                assert not (alpha_run / "proof").exists()
            profile_path = alpha_data / "fixture-profile.json"
            committed = profile_path.read_bytes()
            assert json.loads(committed)["description"] == texts["mixed-a"]
            try:
                with fixture_profile(alpha_data, "mixed-b", *beta_args[-2:], texts["mixed-b"]):
                    raise AssertionError("A crossed lane opened another profile")
            except ValueError as error:
                assert "does not match" in str(error)
            with fixture("mixed-a", reopened, *alpha_args) as alpha:
                request(alpha, "/fixture-api/result", expected=409)
                assert texts["mixed-a"] in request(alpha, "/?edit=1")
                task = json.loads(request(alpha, "/fixture-api/task"))
                result = json.loads(request(alpha, "/fixture-api/result"))
                assert result == {"workspace": "mixed-a", "readback": "saved-and-reopened: " + texts["mixed-a"]}
                manifest = worker["fixture_startup_manifest"]("mixed-a", "alpha-endpoint", "new-session", ":90",
                                                              task, result, True, allow_saved=True)
                assert manifest["fixture_ready"] and manifest["fixture_readback_verified"]
                attempt = worker["attempt_fixture_api"](alpha + "/fixture-api", "mixed-a", reopened / "proof")
                assert attempt["api_state"] == "saved" and attempt["save_status"] is None and not attempt["gui_allowed"]
                request(alpha, "/save", fields={"description": texts["mixed-a"]}, expected=409)
                assert profile_path.read_bytes() == committed and request(beta, "/fixture-api/result") == beta_before

        def interrupted_persist(*args):
            persist(*args)
            raise OSError("fixture interrupted after replace")

        with fixture_profile(pending, "mixed-a", *alpha_args[-2:], texts["mixed-a"]) as state:
            with patch("guest_fixture_store.persist", interrupted_persist):
                try:
                    state.save(texts["mixed-a"])
                except OSError:
                    assert state.write_uncertain
                else:
                    raise AssertionError("An interrupted write was acknowledged")
            try:
                state.save(texts["mixed-a"])
            except OSError:
                pass
            else:
                raise AssertionError("An unconfirmed write was repeated in the same worker")
        with fixture_profile(pending, "mixed-a", *alpha_args[-2:], texts["mixed-a"]) as state:
            assert state.description == texts["mixed-a"]
    print("PASS: committed fixture state survived abrupt worker exit, reopened exactly, and refused crossed or duplicate writes")


def test_fresh_api_save():
    root = Path(__file__).resolve().parent
    worker = runpy.run_path(str(root / "gui-guest.py"))
    capture = runpy.run_path(str(root / "fusion-guest-status.py"))["capabilities"]
    texts = worker["MIXED_TEXT"]

    def raw_save(url, task, expected):
        command = Request(url + "/fixture-api/save", json.dumps(task).encode(), {"Content-Type": "application/json"})
        try:
            with urlopen(command, timeout=3) as response:
                assert response.status == expected
        except HTTPError as error:
            with error:
                assert error.code == expected

    with TemporaryDirectory(prefix="owned-fixture-first-api-save-") as temp:
        directory = Path(temp).resolve()
        alpha_data, beta_data, alpha_run, beta_run, reopened = (
            directory / name for name in ("alpha-data", "beta-data", "alpha-run", "beta-run", "reopened"))
        for path in (alpha_data, beta_data, alpha_run, beta_run, reopened):
            path.mkdir(mode=0o700)
        alpha_options = ("--api-save", "--workspace-data", str(alpha_data), "vm-alpha", "endpoint-alpha")
        alpha_identity = {"workspace": "alpha", "inventory_id": "vm-alpha", "endpoint_id": "endpoint-alpha"}
        beta_options = ("--workspace-data", str(beta_data), "vm-beta", "endpoint-beta")
        alpha_expected = {"workspace": "mixed-a", "readback": "saved-and-reopened: " + texts["mixed-a"]}
        beta_expected = {"workspace": "mixed-b", "readback": "saved-and-reopened: " + texts["mixed-b"]}
        alpha_record = alpha_data / "fixture-profile.json"

        with fixture("mixed-b", beta_run, *beta_options) as beta:
            with fixture("mixed-a", alpha_run, *alpha_options) as alpha:
                port = int(alpha.rsplit(":", 1)[1])
                args = (alpha_identity, port, "mixed-a", texts["mixed-a"])
                assert capture(*args)["fixture_readback_verified"] is False
                raw_save(alpha, {"workspace": "mixed-b", "description": texts["mixed-b"]}, 400)
                request(alpha, "/save", fields={"description": texts["mixed-a"]}, expected=405)
                assert json.loads(alpha_record.read_text())["description"] is None
                result = worker["attempt_fixture_api"](alpha + "/fixture-api", "mixed-a", alpha_run / "proof")
                assert result["save_status"] == 204 and result["api_state"] == "saved" and not result["gui_allowed"]
                assert capture(*args)["fixture_readback_verified"] is True
                assert json.loads(request(alpha, "/fixture-api/result")) == alpha_expected
                assert not (alpha_run / "proof").exists()
                before = (alpha_record.read_bytes(), alpha_record.stat().st_mtime_ns)
                raw_save(alpha, result["task"], 409)
                assert (alpha_record.read_bytes(), alpha_record.stat().st_mtime_ns) == before
                fallback = worker["attempt_fixture_api"](beta + "/fixture-api", "mixed-b", beta_run / "proof")
                assert fallback["save_status"] == 405 and fallback["gui_allowed"]
                assert json.loads(request(beta, "/fixture-api/result"))["readback"] is None
                request(beta, "/save", fields={"description": texts["mixed-b"]})
                assert json.loads(request(beta, "/fixture-api/result")) == beta_expected
                assert json.loads(request(alpha, "/fixture-api/result")) == alpha_expected
            with fixture("mixed-a", reopened, *alpha_options) as alpha:
                assert json.loads(request(alpha, "/fixture-api/result")) == alpha_expected
                assert worker["attempt_fixture_api"](alpha + "/fixture-api", "mixed-a")["save_status"] is None
                assert (alpha_record.read_bytes(), alpha_record.stat().st_mtime_ns) == before
                alpha_record.write_text(json.dumps(dict(json.loads(before[0]), endpoint_id="endpoint-beta")))
                request(alpha, "/fixture-api/result", expected=503)
                assert json.loads(request(beta, "/fixture-api/result")) == beta_expected
    print("PASS: first API write saved and reopened only its owned profile without input; "
          "the other fixture required GUI fallback. Wrong, duplicate and crossed saves/readbacks were refused.")


def test_api_timing():
    root = Path(__file__).resolve().parent
    guest = runpy.run_path(str(root / "gui-guest.py"))
    attempt = guest["attempt_fixture_api"]
    read_result = guest["read_fixture_api_result"]
    matches = runpy.run_path(str(root / "gui-codex-smoke.py"))["mixed_timing_matches"]
    with TemporaryDirectory(prefix="mixed-guest-api-receipts-") as temporary:
        for lane, peer in (("mixed-a", "mixed-b"), ("mixed-b", "mixed-a")):
            folder = Path(temporary) / lane
            folder.mkdir()
            proof = folder / "proof"
            with fixture(lane, folder) as url:
                base = url + "/fixture-api"
                api = attempt(base, lane, proof)
                assert api["gui_allowed"] and api["save_status"] == 405 and not proof.exists()
                blank = read_result(base, lane, None)
                start = time.monotonic_ns()
                # The direct synthetic fixture save stands in for the input here.
                request(url, "/save", fields={"description": api["task"]["description"]})
                request(url, "/?edit=1")
                actions = [{"action": "click", "workspace": lane, "start_ns": start,
                            "end_ns": time.monotonic_ns()}]
                saved = "saved-and-reopened: " + api["task"]["description"]
                exact = read_result(base, lane, saved)
                assert proof.read_text() == saved and exact["api_readback"]["readback"] == saved
                assert matches(lane, actions, api, exact)
                assert not matches(lane, actions, api, blank)
                assert not matches(lane, actions, {"gui_allowed": True}, exact)
                earlier = [dict(actions[0], start_ns=api["api_write_capture"]["started_ns"] - 1)]
                assert not matches(lane, earlier, api, exact)
                assert not matches(peer, actions, api, exact)
                assert not attempt(base, lane, proof)["gui_allowed"]
    print("PASS: real owned API timestamps place the no-write reply before the fixture save and exact readback")
    print("PASS: early, absent and wrong-lane timing records fail mixed trace validation")


def test_owned_browser_entry():
    source = Path(__file__).with_name("gui-guest.py")
    worker = runpy.run_path(str(source), init_globals={"WIDTH": 800, "HEIGHT": 600})
    run_batch = worker["run_fixture_input"]
    original_read = worker["fixture_api_result"]
    texts = worker["MIXED_TEXT"]
    with TemporaryDirectory(prefix="owned-browser-entry-") as temporary:
        root = Path(temporary).resolve()
        for lane, heading in (("mixed-a", "Edit Experience"), ("mixed-b", "Edit exhibit note")):
            runtime, storage = root / lane, root / (lane + "-data")
            runtime.mkdir(mode=0o700)
            storage.mkdir(mode=0o700)
            proof = runtime / "proof"
            with fixture(lane, runtime, "--workspace-data", str(storage), "vm-" + lane, "endpoint-" + lane) as url:
                port = int(url.rsplit(":", 1)[1])
                assert worker["fixture_browser_entry"](port, owned=False) == url + "/"
                entry = worker["fixture_browser_entry"](port, owned=True)
                with urlopen(entry, timeout=3) as response:
                    initial = response.read().decode()
                assert heading in initial and texts[lane] in initial and "Saved and reopened." not in initial
                assert 'data-record-input' in initial and "Save description" in initial
                base = url + "/fixture-api"
                assert worker["attempt_fixture_api"](base, lane, proof)["gui_allowed"]
                actions = [{"name": "click", "x": 40, "y": 160}, {"name": "type", "value": texts[lane]},
                           {"name": "click", "x": 50, "y": 360}]
                dispatched = []
                pending_reads = []

                def dispatch(action):
                    dispatched.append(action)
                    if len(dispatched) == len(actions):
                        save_without_following(worker, url, texts[lane])
                        assert not proof.exists()

                def read_after_browser_redirect(base, workspace):
                    try:
                        return original_read(base, workspace)
                    except HTTPError as error:
                        assert error.code == 409 and not pending_reads
                        pending_reads.append(error.code)
                        assert "Saved and reopened." in request(url, "/?edit=1")
                        raise

                with patch.dict(run_batch.__globals__, {"fixture_api_result": read_after_browser_redirect}):
                    assert run_batch(base, lane, proof, dispatch, actions)
                assert pending_reads == [409] and dispatched == actions
                assert proof.read_text() == "saved-and-reopened: " + texts[lane]
    print("PASS: both owned browser entries expose their assigned editor and wait for reopen without submitting twice")


def test_api_first_decisions():
    root = Path(__file__).resolve().parent
    guest = runpy.run_path(str(root / "gui-guest.py"))
    workspace = "mixed-a"
    description = guest["MIXED_TEXT"][workspace]
    saved = "saved-and-reopened: " + description
    unsupported = {"workspace": workspace, "code": "gui_only", "write_applied": False}
    cases = (
        (405, unsupported, None, None, "gui_only"),
        (405, dict(unsupported, write_applied=0), None, None, "blocked"),
        (405, {"workspace": workspace, "code": "gui_only"}, None, None, "blocked"),
        (405, dict(unsupported, workspace="mixed-b"), None, None, "blocked"),
        (405, unsupported, None, saved, "saved"),
        (403, unsupported, None, None, "blocked"),
        (503, unsupported, None, None, "blocked"),
        (302, unsupported, None, None, "blocked"),
        (200, {}, None, None, "blocked"),
        (200, {}, None, saved, "saved"),
        (200, {}, saved, saved, "saved"),
    )

    class FixtureAPI(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/task":
                self.reply(200, {"workspace": workspace, "description": description})
            elif self.path == "/result":
                self.reply(200, {"workspace": workspace, "readback": self.server.readback})
            elif self.path == "/redirect":
                self.server.redirects += 1
                self.reply(405, unsupported)
            else:
                self.send_error(404)

        def do_POST(self):
            assert self.path == "/save"
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert payload == {"workspace": workspace, "description": description}
            self.server.calls += 1
            self.server.readback = self.server.after
            self.reply(self.server.write_status, self.server.outcome)

        def reply(self, status, data):
            body = json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            if status == 302:
                self.send_header("Location", "/redirect")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    with HTTPServer(("127.0.0.1", 0), FixtureAPI) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        try:
            for status, outcome, before, after, decision in cases:
                server.write_status, server.outcome, server.readback, server.after = status, outcome, before, after
                server.calls = server.redirects = 0
                result = guest["attempt_fixture_api"](f"http://127.0.0.1:{server.server_port}", workspace)
                assert result["api_state"] == decision and result["gui_allowed"] is (decision == "gui_only"), result
                assert server.calls == (1 if before is None else 0)
                assert server.redirects == 0
        finally:
            server.shutdown()
            thread.join()
    print("PASS: only a literal unsupported/no-write reply with blank readback allowed fallback; exact saves did not")


def test_whole_input_batch_validation():
    root = Path(__file__).resolve().parent
    worker = runpy.run_path(str(root / "gui-guest.py"), init_globals={"WIDTH": 800, "HEIGHT": 600})
    expected = worker["MIXED_TEXT"]["mixed-a"]
    first = {"name": "click", "x": 20, "y": 30}
    typed = {"name": "type", "value": expected}
    dispatches = []
    rejected = (
        [first, typed, {"name": "click", "x": 800, "y": 10}],
        [first, dict(typed, value=worker["MIXED_TEXT"]["mixed-b"])],
        [first, typed, {"name": "hotkey", "keys": "Ctrl+L"}],
        [first, typed, typed],
    )
    for batch in rejected:
        try:
            worker["run_fixture_input"]("", "mixed-a", None, dispatches.append, batch)
        except ValueError:
            assert not dispatches
        else:
            raise AssertionError("An invalid trailing action admitted partial input")
    print("PASS: crossed text, out-of-range coordinates and invalid shortcuts dispatch zero actions")


def test_input_grant_expiry_and_peer():
    source = Path(__file__).with_name("fusion-guest-status.py")
    guest = runpy.run_path(str(source))
    handler = object.__new__(guest["Handler"])
    dispatches = []
    errors = []
    handler.send_error = errors.append
    handler.server = SimpleNamespace(run_fixture_input=dispatches.append)
    token = "a" * 64
    assigned_peer = b"fixture peer"
    request_body = {"session_id": "fixture", "input_grant": token, "actions": []}
    for lifetime, peer in ((-1, assigned_peer), (5, b"other peer")):
        handler.server.input_grant = (token, assigned_peer, time.monotonic() + lifetime)
        handler.coordinate_input(request_body, peer)
    assert errors == [409, 409] and dispatches == []
    print("PASS: an expired grant and a different authenticated peer dispatch zero actions")


def test_owned_input_holds():
    worker = runpy.run_path(str(Path(__file__).with_name("gui-guest.py")), init_globals={"WIDTH": 800, "HEIGHT": 600})
    action = worker["owned_coordinate_action"]
    environment = {"DISPLAY": ":90", "XAUTHORITY": "disposable-authority"}
    calls = []

    def command(*args, env):
        assert env is environment
        calls.append(args[1:])

    def delay(seconds):
        calls.append(seconds)

    with patch.dict(action.__globals__, {"command": command, "time": SimpleNamespace(sleep=delay)}):
        action({"name": "click", "x": 10, "y": 40}, environment)
        assert calls == [("mousemove", "10", "40"), ("mousedown", "1"), 0.45, ("mouseup", "1")]
        for value in worker["MIXED_TEXT"].values():
            calls.clear()
            action({"name": "type", "value": value}, environment)
            key = value[0].lower()
            assert calls == [("keydown", "Shift_L"), ("keydown", key), 0.50, ("keyup", key),
                             ("keyup", "Shift_L"), ("type", "--delay", "12", "--", value[1:])]
    for event in ({"name": "click", "x": 10, "y": 40}, {"name": "type", "value": worker["MIXED_TEXT"]["mixed-a"]}):
        calls.clear()
        with patch.dict(action.__globals__, {"command": command,
                                             "time": SimpleNamespace(sleep=lambda _: None)}):
            def fail_after_down(*args, env):
                command(*args, env=env)
                if args[1:] in (("keydown", "a"), ("mousedown", "1")):
                    raise OSError("The guest input command exited without confirming its result")

            with patch.dict(action.__globals__, {"command": fail_after_down}):
                try:
                    action(event, environment)
                except OSError:
                    pass
                else:
                    raise AssertionError("Uncertain hold was accepted")
        release = [("mouseup", "1")] if event["name"] == "click" else [("keyup", "a"), ("keyup", "Shift_L")]
        assert calls[-len(release):] == release and not any(call[0] == "type" for call in calls)
    print("PASS: the production owned-display commands hold pointer and printable key, "
          "and release pointer, key and modifier after an uncertain dispatch.")


def test_mixed_browser_capture():
    with TemporaryDirectory(prefix="mixed-browser-capture-") as temporary:
        folder = Path(temporary)
        proof = folder / "proof"
        identity = "a" * 32
        with fixture("mixed-a", folder, "--capture-holds", identity) as url:
            assert '/native-input.js' in request(url, "/?edit=1")
            assert "event.isTrusted" in request(url, "/native-input.js")
            assert identity in request(url, "/native-clock")
            def post(event):
                with urlopen(url + "/native-input", data=json.dumps(event).encode(), timeout=3) as reply:
                    assert reply.status == 204

            for event in (("pointerdown", "primary", "", 100), ("pointerup", "primary", "", 160),
                          ("keydown", "KeyA", "A", 200), ("keyup", "KeyA", "A", 280)):
                post(event)
            result = mixed_browser_holds(proof, "mixed-a", identity, "A.")
            assert result["holds"] == {"pointer": [(100, 160)], "keyboard": [(200, 280)]}
            for scope in (("mixed-a", "b" * 32, "A."), ("mixed-b", identity, "A."), ("mixed-a", identity, "B.")):
                try:
                    mixed_browser_holds(proof, *scope)
                except ValueError:
                    pass
                else:
                    raise AssertionError("Crossed or inconsistent mixed event evidence passed")
            post(("keydown", "KeyA", "A", 300))
            try:
                mixed_browser_holds(proof, "mixed-a", identity, "AA.")
            except ValueError as error:
                assert "Incomplete browser input holds" in str(error)
            else:
                raise AssertionError("Open key hold passed")
    print("PASS: mixed browser records are session-bound and require complete measurable input holds")


def test_mixed_overlap():
    root = Path(__file__).resolve().parent
    review = runpy.run_path(str(root / "gui-codex-smoke.py"))["review_browser_holds"]
    readiness = runpy.run_path(str(root / "fusion-owner.py"))["readiness"]
    projection = {"reference": "fixture-host", "workspaces": {}}
    summary = {"runs": []}
    evidence = {"reference": "fixture-host", "workspaces": {}}
    for workspace, session, offset in (("mixed-a", "a" * 32, 2_000_000), ("mixed-b", "b" * 32, 8_000_000)):
        projection["workspaces"][workspace] = {
            "session_id": session, "api": {"observed_at_ms": 1200, "clock_error_ms": 1},
            "api_readback": {"observed_at_ms": 1800, "clock_error_ms": 1},
        }
        receipt = {"workspace": workspace, "session_id": session, "clock": "chromium_epoch_us",
                   "holds": {"pointer": [[1_300_000 + offset, 1_350_000 + offset]],
                             "keyboard": [[1_400_000 + offset, 1_500_000 + offset]]}}
        summary["runs"].append({"workspace": workspace, "fixture_browser_holds": receipt})
        evidence["workspaces"][workspace] = {
            "run_id": session, "allowance_us": 100,
            "before": [1_099_950, 1_100_000 + offset, 1_100_050],
            "after": [1_899_950, 1_900_000 + offset, 1_900_050],
        }
    assert review(summary, projection, evidence) == {
        "overlap_lower_bound_us": {"pointer": 49_700, "keyboard": 99_700},
        "both_held_inputs_overlap": True,
    }
    serial = deepcopy(summary)
    serial["runs"][1]["fixture_browser_holds"]["holds"]["keyboard"] = [[9_510_000, 9_600_000]]
    assert review(serial, projection, evidence)["both_held_inputs_overlap"] is False
    for selected, calibration in (
        (summary, dict(evidence, reference="other")),
        (summary, dict(evidence, workspaces=dict(evidence["workspaces"], **{
            "mixed-a": dict(evidence["workspaces"]["mixed-a"], run_id="b" * 32)}))),
    ):
        try:
            review(selected, projection, calibration)
        except ValueError:
            pass
        else:
            raise AssertionError("Crossed mixed clock evidence passed")
    early = deepcopy(projection)
    early["workspaces"]["mixed-b"]["api"]["observed_at_ms"] = 1350
    try:
        review(summary, early, evidence)
    except ValueError as error:
        assert "no-write reply" in str(error)
    else:
        raise AssertionError("Input preceding the API no-write reply passed")
    with TemporaryDirectory(prefix="mixed-overlap-cli-") as temporary:
        folder = Path(temporary)
        for selected in (summary, serial):
            for row in selected["runs"]:
                workspace = row["workspace"]
                session = projection["workspaces"][workspace]["session_id"]
                common = {"workspace": workspace, "session_id": session, "reference": "fixture-host"}
                marks = {
                    stage: dict(common, challenge=token * 32, guest_ns=str(stamp),
                                host_before_ns=str(stamp - 50_000), host_after_ns=str(stamp + 50_000))
                    for stage, token, stamp in (("before", "c", 1_100_000_000), ("after", "d", 1_900_000_000))
                }
                clock = {"workspace": workspace, "clock": "guest_monotonic"}
                row.update(
                    verified=True, fixture_startup={"workspace": workspace, "session_id": session},
                    final="raw transcript must stay out of the owner bundle",
                    fixture_clock_samples=dict(marks, reference="fixture-host"),
                    fixture_api={"gui_allowed": True, "saved_before_gui": False, "save_status": 405,
                                 "api_write_capture": dict(clock, started_ns=1_195_000_000,
                                                           observed_ns=1_200_000_000)},
                    fixture_readback_capture=dict(clock, started_ns=1_795_000_000, observed_ns=1_800_000_000),
                )
            path, clocks = folder / "summary.json", folder / "clocks.json"
            path.write_text(json.dumps(selected))
            clocks.write_text(json.dumps(evidence))
            command = [sys.executable, "-B", str(Path(__file__).with_name("gui-codex-smoke.py")),
                       "--review-mixed-clocks", str(path), "100000", "100000",
                       "--browser-clock-evidence", str(clocks)]
            result = subprocess.run(command, capture_output=True, text=True, timeout=5)
            assert result.returncode == (0 if selected is summary else 1), result.stderr
            report = json.loads(result.stdout)
            assert report["browser_holds"]["both_held_inputs_overlap"] is (selected is summary)
            assert report["live_acceptance_verified"] is False
            exported = subprocess.run(command + ["--owner-bundle"], capture_output=True, text=True, timeout=5)
            assert exported.returncode == result.returncode, exported.stderr
            assert "raw transcript" not in exported.stdout
            bundle_path = folder / "owner.json"
            bundle_path.write_text(exported.stdout)
            owner = readiness(bundle_path)
            assert owner["provenance"] == "mixed_browser_component"
            assert owner["browser_component"] == report["browser_holds"]
            assert owner["checks_passed"] is owner["live_acceptance_verified"] is False
            forged = json.loads(exported.stdout)
            forged["browser_clock_evidence"]["workspaces"]["mixed-a"]["run_id"] = "b" * 32
            forged.update(live_acceptance_verified=True, checks_passed=True, browser_component=report["browser_holds"])
            bundle_path.write_text(json.dumps(forged))
            rejected = readiness(bundle_path)
            assert "browser_component" not in rejected and not rejected["live_acceptance_verified"]
    print("PASS: calibrated mixed overlap rejects serial keys, crossed clocks and input before the no-write reply")


def test_guest_status_source():
    root = Path(__file__).resolve().parent
    scenario = runpy.run_path(str(root / "fusion-guest-status.py"))
    expected = runpy.run_path(str(root / "gui-guest.py"))["MIXED_TEXT"]
    with TemporaryDirectory(prefix="guest-status-source-") as temporary:
        for slot, workspace in (("alpha", "mixed-a"), ("beta", "mixed-b")):
            folder = Path(temporary) / slot
            folder.mkdir()
            with fixture(workspace, folder) as url:
                port = int(url.rsplit(":", 1)[1])
                identity = {"workspace": slot, "inventory_id": f"vm-{slot}", "endpoint_id": f"guest-{slot}"}
                capture = scenario["capabilities"]
                blank = capture(identity, port, workspace, expected[workspace])
                assert blank["fixture_api_verified"] is True and blank["fixture_readback_verified"] is False
                request(url, "/save", fields={"description": expected[workspace]})
                request(url, "/?edit=1")
                saved = capture(identity, port, workspace, expected[workspace])
                assert saved["fixture_readback_verified"] is True
                assert saved["display_verified"] is saved["input_verified"] is False
                assert expected[workspace] not in json.dumps(saved)
                try:
                    capture(identity, port, "other-fixture", expected[workspace])
                except ValueError:
                    pass
                else:
                    raise AssertionError("Guest status accepted a crossed fixture")
    print("PASS: read-only guest status reported exact local API readback and rejected a crossed fixture")


def test_guest_preview_publisher():
    root = Path(__file__).resolve().parent
    code = runpy.run_path(str(root / "fusion-guest-preview.py"))
    read_preview = runpy.run_path(str(root / "fusion-guest-status.py"))["fixture_preview"]
    run_path = runpy.run_path

    def screenshot_data(color):
        def chunk(tag, data):
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))
        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 800, 600, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress((b"\0" + bytes(color) * 800) * 600)) + chunk(b"IEND", b""))

    def launch(display, authority, frame, image, *, should_exit=False):
        argv = ["fusion-guest-preview.py", "--display", display, "--xauthority", str(authority),
                "--frame", str(frame), "--once"]
        def capture(desktop):
            assert desktop.display == os.environ["DISPLAY"] == display
            assert desktop.authority == Path(os.environ["XAUTHORITY"]) == authority
            return base64.b64encode(image)

        def load(path, **kwargs):
            return {"screenshot": capture} if Path(path).name == "gui-guest.py" else run_path(path, **kwargs)

        with patch.object(sys, "argv", argv), patch.object(platform, "system", return_value="Linux"), \
                patch.dict(os.environ), patch.object(runpy, "run_path", side_effect=load):
            try:
                code["main"]()
            except SystemExit as result:
                assert should_exit and result.code == 1
            else:
                assert not should_exit

    with TemporaryDirectory(prefix="owned-preview-publisher-") as temporary:
        directory = Path(temporary).resolve()
        frames = {}
        for slot, display, color in (("alpha", ":90", (30, 50, 70)), ("beta", ":91", (70, 50, 30))):
            lane = directory / slot
            lane.mkdir(mode=0o700)
            auth = lane / "authority"
            auth.touch(mode=0o600)
            frame = lane / "preview.png"
            png = screenshot_data(color)
            launch(display, auth, frame, png)
            assert frame.read_bytes() == png and frame.stat().st_mode & 0o077 == 0
            receipt = read_preview(frame, {"workspace": slot}, "a" * 32)
            assert receipt["workspace"] == slot and base64.b64decode(receipt["png_base64"]) == png
            frames[slot] = (frame, png)
        beta, previous = frames["beta"]
        launch(":91", beta.parent / "authority", beta, b"bad image", should_exit=True)
        assert beta.read_bytes() == previous and frames["alpha"][0].read_bytes() == frames["alpha"][1]
        with beta.with_suffix(".preview-lock").open("r+b") as active:
            fcntl.flock(active.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            launch(":91", beta.parent / "authority", beta, screenshot_data((1, 2, 3)), should_exit=True)
        assert beta.read_bytes() == previous
        assert not list(directory.glob("*/.preview-*"))
    print("PASS: owned preview publication preserves private atomic output across failed capture or duplicate writer")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--http", action="store_true", help="also run owned fixture processes on temporary loopback ports")
    options = parser.parse_args()
    test_native_target_inventory()
    test_evidence()
    test_mixed_overlap()
    test_guest_preview_publisher()
    test_whole_input_batch_validation()
    test_input_grant_expiry_and_peer()
    test_owned_input_holds()
    if options.http:
        test_reopen()
        test_owned_profile_restart()
        test_fresh_api_save()
        test_api_timing()
        test_owned_browser_entry()
        test_api_first_decisions()
        test_mixed_browser_capture()
        test_guest_status_source()
