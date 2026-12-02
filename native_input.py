"""Record or verify held input in the owned directory and job-board fixtures."""
import argparse
from decimal import Decimal
import json
from pathlib import Path
import re
import runpy
import secrets
from tempfile import NamedTemporaryFile
from threading import Condition


WORKFLOWS = {
    "native-directory": (("Lantern",), "Mira Copperfern=Following; Ivo Starglass=Following; Pax Briarbell=Follow; reloaded"),
    "native-jobs": (("Atlas Curator", "Atlas Curator"), "shortlisted-and-reopened: Atlas Curator (AT-17)"),
}
SAVED_SELECTIONS = {
    "native-directory": ["Ivo Starglass", "Mira Copperfern"],
    "native-jobs": ["atlas"],
}
SELECTABLE = {
    "native-directory": {*SAVED_SELECTIONS["native-directory"], "Pax Briarbell"},
    "native-jobs": set(SAVED_SELECTIONS["native-jobs"]),
}
EVENT_SCRIPT = """
for (const kind of ['pointerdown', 'pointerup', 'keydown', 'keyup']) {
  window.addEventListener(kind, event => {
    if (!event.isTrusted) return;
    const key = kind.startsWith('key');
    if (key && (!event.target.matches?.('[data-record-input]') || event.repeat
        || event.ctrlKey || event.altKey || event.metaKey || !/^[A-Za-z ]$/.test(event.key))) return;
    if (!key && (event.button !== 0 || !event.isPrimary)) return;
    const at = Math.round((performance.timeOrigin + event.timeStamp) * 1000);
    navigator.sendBeacon('/native-input', JSON.stringify([kind, key ? event.code : 'primary', key ? event.key : '', at]));
  }, true);
}
"""
CLOCK_SCRIPT = """
document.querySelector('button').addEventListener('click', event => {
  if (!event.isTrusted) return;
  document.querySelector('output').value =
    Math.round((performance.timeOrigin + event.timeStamp) * 1000);
});
"""
FIXTURE_CLOCK_SCRIPT = """
async function reportFixtureClock() {
  let previous = "";
  while (true) {
    try {
      const response = await fetch('/fixture-clock/wait?after=' + previous, {cache:'no-store'});
      if (response.status === 204) continue;
      if (!response.ok) return;
      const {challenge} = await response.json();
      if (!/^[0-9a-f]{32}$/.test(challenge)) return;
      previous = challenge;
      const browser_us = Math.round((performance.timeOrigin + performance.now()) * 1000);
      await fetch('/fixture-clock/sample', {method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({challenge, browser_us})});
    } catch {
      return;
    }
  }
}
reportFixtureClock();
"""


def valid_clock_challenge(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{32}", value) is not None


class FixtureBrowserClock:
    """Exchange a fresh sample with the already-open owned fixture page."""

    def __init__(self):
        self.changed = Condition()
        self.challenge = None
        self.sample = None

    def measure(self, challenge):
        if not valid_clock_challenge(challenge):
            raise ValueError("Invalid browser clock challenge")
        with self.changed:
            if self.challenge is not None:
                raise ValueError("Browser clock challenge already pending")
            self.challenge = challenge
            self.changed.notify_all()
            try:
                if not self.changed.wait_for(lambda: self.sample is not None, timeout=0.6):
                    raise TimeoutError("Owned browser did not answer its clock challenge")
                return self.sample
            finally:
                self.challenge = None
                self.sample = None

    def wait(self, previous):
        if previous != "" and not valid_clock_challenge(previous):
            raise ValueError("Invalid previous browser clock challenge")
        with self.changed:
            ready = self.changed.wait_for(
                lambda: self.challenge is not None and self.challenge != previous and self.sample is None,
                timeout=0.75,
            )
            return self.challenge if ready else None

    def record(self, challenge, browser_us):
        if (not valid_clock_challenge(challenge) or type(browser_us) is not int
                or not 0 < browser_us <= 2**53 - 1):
            raise ValueError("Invalid browser clock sample")
        with self.changed:
            if challenge != self.challenge or self.sample is not None:
                raise ValueError("Browser clock challenge unavailable")
            self.sample = browser_us
            self.changed.notify_all()


def event_fields(record):
    if not isinstance(record, list) or len(record) != 4:
        raise ValueError("Invalid native event shape")
    kind, code, key, time = record
    if type(time) is not int or time <= 0:
        raise ValueError("Invalid browser event timestamp")
    if kind in ("pointerdown", "pointerup") and code == "primary" and key == "":
        return kind, code, key, time
    if (kind in ("keydown", "keyup") and isinstance(code, str) and re.fullmatch(r"Key[A-Z]|Space", code)
            and isinstance(key, str) and re.fullmatch(r"[A-Za-z ]", key)):
        return kind, code, key, time
    raise ValueError("Unsupported native fixture input")


def begin_run(proof, workspace):
    evidence = (proof, *(proof.with_suffix(suffix) for suffix in
                         (".inputs", ".native-events", ".native-result", ".native-state")))
    if any(path.exists() or path.is_symlink() for path in evidence):
        raise ValueError("Start the native fixture with fresh evidence files")
    run = {"workspace": workspace, "run_id": secrets.token_hex(16)}
    with proof.with_suffix(".native-run").open("x", encoding="utf-8") as manifest:
        json.dump(run, manifest)
    write_selection(proof, run, [])
    return run


def read_run(proof, workspace):
    run = json.loads(proof.with_suffix(".native-run").read_text())
    if (not isinstance(run, dict) or set(run) != {"workspace", "run_id"} or run["workspace"] != workspace
            or type(run["run_id"]) is not str or not re.fullmatch(r"[0-9a-f]{32}", run["run_id"])):
        raise ValueError("Fixture manifest belongs to a different workspace or has no run ID")
    return run


def write_json(path, data):
    with NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as output:
        pending = Path(output.name)
        try:
            json.dump(data, output)
            output.flush()
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


def write_selection(proof, run, selected):
    write_json(proof.with_suffix(".native-state"), {**run, "selection": sorted(selected)})


def read_selection(proof, run):
    state = json.loads(proof.with_suffix(".native-state").read_text())
    selected = state.get("selection") if isinstance(state, dict) else None
    if state != {**run, "selection": selected}:
        raise ValueError("Saved selection belongs to a different workspace or run")
    if (not isinstance(selected, list)
            or any(not isinstance(item, str) or item not in SELECTABLE[run["workspace"]] for item in selected)
            or selected != sorted(set(selected))):
        raise ValueError("Invalid saved fixture selection")
    return selected


def record_readback(proof, run, readback):
    proof.write_text(readback, encoding="utf-8")
    write_json(proof.with_suffix(".native-result"), {**run, "readback": readback})


def record_event(proof, run, body):
    event = event_fields(json.loads(body))
    with proof.with_suffix(".native-events").open("a", encoding="utf-8") as log:
        print(json.dumps([run["workspace"], run["run_id"], *event]), file=log)


def verify_result(directory, workspace):
    proof = directory / "proof"
    run = read_run(proof, workspace)
    queries, expected = WORKFLOWS[workspace]
    if read_selection(proof, run) != SAVED_SELECTIONS[workspace]:
        raise ValueError("Persisted fixture selection differs from the assigned workflow")
    result = json.loads((directory / "proof.native-result").read_text())
    if result != {**run, "readback": expected} or (directory / "proof").read_text() != expected:
        raise ValueError("Exact saved readback is missing or belongs to a different run")
    with (directory / "proof.inputs").open() as log:
        prefixes = [json.loads(line) for line in log]
    if any(not isinstance(row, dict) or row.get("run_id") != run["run_id"]
           or type(row.get("at_ns")) is not int or row["at_ns"] <= 0 for row in prefixes):
        raise ValueError("Typing trace belongs to a different run")
    prefixes.sort(key=lambda row: row["at_ns"])
    if [row.get("value") for row in prefixes] != [q[:i] for q in queries for i in range(1, len(q) + 1)]:
        raise ValueError("Typing trace differs from the assigned workflow")
    return run["run_id"]


def read_browser_events(proof, workspace, run_id):
    events = []
    with proof.with_suffix(".native-events").open(encoding="utf-8") as log:
        for line in log:
            row = json.loads(line)
            if not isinstance(row, list) or len(row) != 6 or row[:2] != [workspace, run_id]:
                raise ValueError("Browser event belongs to a different workspace or run")
            events.append(event_fields(row[2:]))
    return events


def pair_browser_events(events):
    # Beacon receipt order can differ from the order inside Chromium.
    events.sort(key=lambda row: row[3])
    held = {}
    keys = []
    intervals = {"pointer": [], "keyboard": []}
    for kind, code, key, time in events:
        group = "pointer" if code == "primary" else "keyboard"
        if kind.endswith("down"):
            if code in held:
                raise ValueError("Second down event before release")
            held[code] = time
            if group == "keyboard":
                keys.append(key)
        else:
            start = held.pop(code, None)
            if start is None:
                raise ValueError("Up event without a matching down event")
            intervals[group].append((start, time))
    if held or any(not rows for rows in intervals.values()):
        raise ValueError("Incomplete browser input holds")
    return "".join(keys), intervals


def read_holds(directory, workspace):
    run_id = verify_result(directory, workspace)
    keys, intervals = pair_browser_events(read_browser_events(directory / "proof", workspace, run_id))
    if keys != "".join(WORKFLOWS[workspace][0]):
        raise ValueError(f"Incomplete or crossed input sequence in {workspace}")
    return run_id, intervals


def mixed_browser_holds(proof, workspace, session_id, expected):
    keys, holds = pair_browser_events(read_browser_events(proof, workspace, session_id))
    if keys != "".join(re.findall(r"[A-Za-z ]", expected)):
        raise ValueError("Browser key evidence does not match the assigned synthetic text")
    if any(not any(start < end for start, end in spans) for spans in holds.values()):
        raise ValueError("No measurable browser pointer or key hold")
    return {"workspace": workspace, "session_id": session_id, "clock": "chromium_epoch_us",
            "holds": holds}


def checked_mixed_browser_holds(receipt, workspace, session_id):
    """Validate the portable hold intervals carried by an owned guest reply."""
    if (not isinstance(receipt, dict) or receipt.get("workspace") != workspace
            or receipt.get("session_id") != session_id or receipt.get("clock") != "chromium_epoch_us"):
        raise ValueError("Crossed Chromium input receipt")
    holds = receipt.get("holds")
    if not isinstance(holds, dict) or set(holds) != {"pointer", "keyboard"}:
        raise ValueError("Expected pointer and keyboard holds")
    for spans in holds.values():
        if (not isinstance(spans, list) or not 1 <= len(spans) <= 128
                or any(not isinstance(span, (list, tuple)) or len(span) != 2
                       or any(type(value) is not int for value in span)
                       or not 0 < span[0] <= span[1] <= 2**53 - 1 for span in spans)
                or not any(start < end for start, end in spans)):
            raise ValueError("Invalid Chromium input interval")
    return holds


def checked_clock_brackets(before, after, intervals):
    for sample in (before, after):
        if (not isinstance(sample, list) or len(sample) != 3
                or any(type(value) is not int or not 0 < value <= 2**53 - 1 for value in sample)
                or sample[0] > sample[2]):
            raise ValueError("Invalid reference clock bracket")
    if (before[2] >= after[0] or before[1] >= min(start for holds in intervals.values() for start, _ in holds)
            or after[1] <= max(end for holds in intervals.values() for _, end in holds)):
        raise ValueError("Clock probes must bracket all held inputs")
    return before, after


def clock_offsets(evidence, runs, workspaces=WORKFLOWS):
    if (not isinstance(evidence, dict) or not isinstance(evidence.get("reference"), str)
            or not evidence["reference"].strip() or not isinstance(evidence.get("workspaces"), dict)
            or set(evidence["workspaces"]) != set(workspaces)):
        raise ValueError("Clock evidence must identify one common reference and both workspace runs")
    offsets = []
    for workspace, (run_id, intervals) in zip(workspaces, runs):
        clock = evidence["workspaces"][workspace]
        if not isinstance(clock, dict) or clock.get("run_id") != run_id:
            raise ValueError(f"Clock evidence belongs to a different run in {workspace}")
        allowance = clock.get("allowance_us")
        if type(allowance) is not int or not 0 < allowance <= 2**53 - 1:
            raise ValueError(f"Provide a positive measured resolution and drift allowance in {workspace}")
        samples = checked_clock_brackets(clock.get("before"), clock.get("after"), intervals)
        low = [browser - hi for _, browser, hi in samples]
        high = [browser - lo for lo, browser, _ in samples]
        if max(low) - min(high) > allowance:
            raise ValueError(f"Clock samples disagree with the measured full-run allowance in {workspace}")
        offsets.append((min(low) - allowance, max(high) + allowance))
    return offsets


def held_overlap_us(interval_sets, offsets):
    a, b = interval_sets
    (lo_a, hi_a), (lo_b, hi_b) = offsets
    return {group: max(min(end_a - hi_a, end_b - hi_b) - max(start_a - lo_a, start_b - lo_b)
                       for start_a, end_a in a[group] for start_b, end_b in b[group])
            for group in a}


def check_target_assignments(path, runs):
    try:
        inventory = json.loads(path.read_text())
        preflight = runpy.run_path(str(Path(__file__).with_name("native-preflight.py")))["preflight"]
        eligible = set(preflight(inventory)["eligible_distinct_native_desktops"])
        assignments = inventory["workspaces"]
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, AttributeError):
        raise ValueError("Invalid normalized native target inventory") from None
    if not isinstance(assignments, dict) or assignments.keys() != WORKFLOWS.keys():
        raise ValueError("Native inventory must assign both fixture workspaces")

    selected = set()
    for workspace, (run_id, _) in zip(WORKFLOWS, runs):
        record = assignments[workspace]
        if not isinstance(record, dict) or record.keys() != {"run_id", "desktop_id", "native_input_id"}:
            raise ValueError(f"Invalid native target assignment for {workspace}")
        if record["run_id"] != run_id:
            raise ValueError(f"Native target assignment belongs to a different run in {workspace}")
        desktop = record["desktop_id"]
        handle = record["native_input_id"]
        if (type(desktop) is not str or desktop not in eligible or type(handle) is not str
                or not any(row.get("desktop_id") == desktop and row.get("native_input_id") == handle
                           for row in inventory["observed_desktops"])):
            raise ValueError(f"Missing or crossed eligible native input target for {workspace}")
        if desktop in selected:
            raise ValueError("Both fixture runs select one native desktop")
        selected.add(desktop)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory_fixture", type=Path)
    parser.add_argument("job_fixture", type=Path)
    clock_source = parser.add_mutually_exclusive_group(required=True)
    clock_source.add_argument("--clock-error-ms", type=Decimal,
                              help="independent UTC error bound per browser, including event-clock uncertainty")
    clock_source.add_argument("--clock-evidence", type=Path, help="same-run samples bracketing both browser clocks")
    parser.add_argument("--target-inventory", type=Path,
                        help="Cross-check both run IDs against the observed native desktop assignments")
    args = parser.parse_args()
    error = args.clock_error_ms
    if args.directory_fixture.resolve() == args.job_fixture.resolve():
        parser.error("Provide separate fixture exports")
    if error is not None and (not error.is_finite() or error < 0):
        parser.error("Provide a finite nonnegative per-browser clock error")
    try:
        runs = [read_holds(path, role) for path, role in zip((args.directory_fixture, args.job_fixture), WORKFLOWS)]
        if runs[0][0] == runs[1][0]:
            raise ValueError("Expected two different fixture run IDs")
        if args.target_inventory is not None:
            check_target_assignments(args.target_inventory, runs)
        if args.clock_evidence is None:
            error_us = 1000 * error
            offsets = [(-error_us, error_us)] * 2
        else:
            offsets = clock_offsets(json.loads(args.clock_evidence.read_text()), runs)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Browser input evidence rejected: {error}\n")
    bounds = {group: Decimal(value) / 1000 for group, value in
              held_overlap_us([intervals for _, intervals in runs], offsets).items()}
    passed = all(value > 0 for value in bounds.values())
    report = {"overlap_lower_bound_ms": {key: str(value) for key, value in bounds.items()},
              "both_held_inputs_overlap": passed, "same_run_readbacks_verified": True,
              "persisted_selections_verified": True, "native_provider_provenance_verified": False}
    if args.target_inventory is not None:
        report["recorded_native_targets_match_runs"] = True
    print(json.dumps(report, indent=2))
    raise SystemExit(0 if passed else 1)


if __name__ == "__main__":
    main()
