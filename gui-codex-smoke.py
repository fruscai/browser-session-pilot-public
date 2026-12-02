"""Run two disposable Codex CLI sessions against separate guest GUI MCP servers."""
from concurrent.futures import ThreadPoolExecutor, wait
import argparse
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys

from native_input import clock_offsets, held_overlap_us

ROOT = Path(__file__).resolve().parent
TASKS = {
    "records": ("Set the label of the Cedar record to mint and save.", "cedar=mint"),
    "board": ("Move Finch into the Done column and save.", "finch=done"),
}
SOCIAL_TASKS = {
    "profile": ("On the owned fictional profile, find the Inventory Steward Experience entry, "
                "replace its description with exactly: Mapped crystal inventory for the Moon Archive. "
                "Save, reopen the entry, and verify the exact description.",
                "saved-and-reopened: Mapped crystal inventory for the Moon Archive."),
    "follows": ("On the owned fictional directory, identify the Lantern Cartographer and Cloud Archivist. "
                "Click Follow for precisely those two people. Reload with Ctrl+R and verify that both "
                "show Following while the third person remains unchanged.",
                "Mira Copperfern=Following; Ivo Starglass=Following; Pax Briarbell=Follow; reloaded"),
}
TYPING_TASKS = {
    name: (f"On the owned fictional profile, edit Inventory Steward. Replace the entire description "
           f"with exactly: {value} Save, reopen, and verify the exact description.",
           f"saved-and-reopened: {value}")
    for name, value in [
        ("profile-typing-a", "Amber records remain in the quiet archive."),
        ("profile-typing-b", "Indigo lanterns illuminate the winter gallery."),
    ]
}


MIXED_TASKS = {
    name.replace("profile-typing-", "mixed-"): (
        "Call fixture_api first. Require gui_allowed to be true before falling back. "
        "Use the assigned description from the API. " + instruction,
        proof,
    )
    for name, (instruction, proof) in TYPING_TASKS.items()
}


def mixed_timing_matches(workspace, actions, api, verification):
    def capture(record, key):
        captured = record.get(key) if isinstance(record, dict) else None
        if (not isinstance(captured, dict) or captured.get("workspace") != workspace
                or captured.get("clock") != "guest_monotonic"):
            return None
        start, end = captured.get("started_ns"), captured.get("observed_ns")
        return (start, end) if type(start) is int and type(end) is int and 0 < start <= end else None

    write = capture(api, "api_write_capture")
    readback = capture(verification, "api_readback_capture")
    inputs = [row for row in actions if row.get("action") in {"click", "drag", "type", "hotkey", "scroll"}]
    return bool(write and readback and inputs and all(
        row.get("workspace") == workspace
        and type(row.get("start_ns")) is int and type(row.get("end_ns")) is int
        and write[1] <= row["start_ns"] <= row["end_ns"] <= readback[0]
        for row in inputs
    ))


def mixed_clock_samples(workspace, startup, before, after, api, verification, reference):
    if not reference or not isinstance(startup, dict) or startup.get("workspace") != workspace:
        return None
    session = startup.get("session_id")
    if not isinstance(session, str) or not session or not isinstance(api, dict) or not isinstance(verification, dict):
        return None
    write = api.get("api_write_capture")
    readback = verification.get("api_readback_capture")
    if not isinstance(write, dict) or not isinstance(readback, dict):
        return None
    marks = []
    for sample in (before, after):
        if (not isinstance(sample, dict) or sample.get("workspace") != workspace
                or sample.get("session_id") != session or sample.get("reference") != reference):
            return None
        challenge = sample.get("challenge")
        if (not isinstance(challenge, str) or len(challenge) != 32
                or any(value not in "0123456789abcdef" for value in challenge)):
            return None
        values = [sample.get(key) for key in ("host_before_ns", "guest_ns", "host_after_ns")]
        if any(not isinstance(value, str) or not 0 < len(value) <= 20
               or not value.isascii() or not value.isdecimal() for value in values):
            return None
        lower, guest, upper = map(int, values)
        if not (0 < lower <= upper and guest > 0):
            return None
        marks.append((lower, guest, upper))
    first, last = marks
    start = write.get("started_ns")
    end = readback.get("observed_ns")
    if (type(start) is not int or type(end) is not int or first[2] >= last[0]
            or not first[1] < start <= end < last[1] or before.get("challenge") == after.get("challenge")):
        return None
    return {"reference": reference, "before": before, "after": after,
            "host_offset_at_samples_ns": [[lower - guest, upper - guest] for lower, guest, upper in marks]}


def run(workspace, limactl, lima_home, evidence, clock_reference=None):
    task, expected = (TASKS | SOCIAL_TASKS | TYPING_TASKS | MIXED_TASKS)[workspace]
    server_args = [str(ROOT / "gui-mcp.mjs"), workspace, limactl, lima_home, str(evidence)]
    if clock_reference is not None:
        server_args.append(clock_reference)
    prompt = (f"{task} Use only the linux_gui MCP tools. Before using coordinates, take a screenshot and choose pixel "
              "targets from the image. Reobserve after actions and recover if needed. Finish by "
              "taking a screenshot and calling verify. Do not use shell or web tools.")
    command = [
        "codex", "exec", "--ephemeral", "--ignore-user-config", "--approve-for-me",
        "--skip-git-repo-check", "--json", "-C", str(ROOT),
        "-c", "mcp_servers.linux_gui.command=" + json.dumps(shutil.which("node")),
        "-c", "mcp_servers.linux_gui.args=" + json.dumps(server_args),
        "-c", "mcp_servers.linux_gui.required=true", prompt,
    ]
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                timeout=180, check=False)
    except subprocess.TimeoutExpired:
        return {"workspace": workspace, "error": "Codex CLI timeout"}
    calls = []
    final = ""
    for line in result.stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("type") != "item.completed":
            continue
        item = event.get("item", {})
        if item.get("type") == "mcp_tool_call":
            call = {key: item.get(key) for key in ("server", "tool", "arguments", "status", "error")}
            if item.get("status") == "failed":
                call["detail"] = [entry.get("text") for entry in (item.get("result") or {}).get("content", [])
                                  if entry.get("type") == "text"]
            calls.append(call)
        elif item.get("type") == "agent_message":
            final = item.get("text", "")
    trace = evidence / f"{workspace}.jsonl"
    events = [json.loads(line) for line in trace.read_text().splitlines()] if trace.exists() else []
    verification = next((event for event in reversed(events) if event.get("readback") == expected), None)
    required = {
        "records": {"scroll", "click", "type", "hotkey"},
        "board": {"drag", "hotkey"},
        "profile": {"click", "type"},
        "follows": {"click", "hotkey"},
        "mixed-a": {"fixture_api", "click", "type"},
        "mixed-b": {"fixture_api", "click", "type"},
        "profile-typing-a": {"click", "type"},
        "profile-typing-b": {"click", "type"},
    }[workspace]
    exercised = required.issubset({event["action"] for event in events})
    if workspace == "follows":
        exercised = exercised and any(call["tool"] == "hotkey"
                                      and call["arguments"] == {"keys": "Ctrl+R"}
                                      and call["status"] == "completed" for call in calls)
    api = next((event for event in events if event.get("action") == "fixture_api"), None)
    clock_samples = None
    if workspace in MIXED_TASKS:
        exercised = exercised and events[0] is api and api["task_status"] == 200 \
            and api["save_status"] == 405 and api["gui_allowed"] and not api["saved_before_gui"] \
            and api["task"] == {"workspace": workspace,
                                "description": expected.removeprefix("saved-and-reopened: ")}
        exercised = (exercised and verification is not None
                     and verification.get("api_readback_status") == 200
                     and verification.get("api_readback") == {"workspace": workspace, "readback": expected}
                     and mixed_timing_matches(workspace, events, api, verification))
        if clock_reference is not None and exercised:
            clock_samples = mixed_clock_samples(
                workspace, events[0].get("fixture_startup"), events[0].get("clock_before"),
                verification.get("clock_after"), api, verification, clock_reference)
            exercised = clock_samples is not None
    return {"workspace": workspace, "fixture_startup": events[0].get("fixture_startup") if events else None,
            "fixture_api": api, "fixture_clock_samples": clock_samples,
            "fixture_readback_capture": verification.get("api_readback_capture") if verification else None,
            "fixture_browser_holds": verification.get("browser_input_holds") if verification else None,
            "exit": result.returncode, "calls": calls, "final": final,
            "error_tail": result.stderr.splitlines()[-4:] if result.returncode else [],
            "verified": verification is not None and exercised
            and sum(event["action"] == "screenshot" for event in events) >= 2,
            "fixture_mouse_events": verification.get("fixture_mouse_events", []) if verification else [],
            "fixture_input_events": verification.get("fixture_input_events", []) if verification else [],
            "display": events[0]["display"] if events else None,
            "gated": next((event for event in events if event["gated"]), None)}


def reference_time(guest_ns, offset):
    # Round the lower bound down and the upper bound up before reporting milliseconds.
    lowest = (guest_ns + offset[0]) // 1_000_000
    highest = -(-(guest_ns + offset[1]) // 1_000_000)
    centre = (lowest + highest) // 2
    return centre, max(centre - lowest, highest - centre)


def review_mixed_clocks(summary, allowances):
    rows = summary.get("runs") if isinstance(summary, dict) else None
    if (not isinstance(rows, list) or len(rows) != 2 or not all(isinstance(row, dict) for row in rows)
            or any(type(row.get("workspace")) is not str for row in rows)
            or {row["workspace"] for row in rows} != set(MIXED_TASKS)):
        raise ValueError("Expected one Alpha and one Beta mixed-workflow trace")
    if set(allowances) != set(MIXED_TASKS) or any(type(value) is not int or value <= 0 for value in allowances.values()):
        raise ValueError("Provide a measured positive full-run clock allowance for each workspace")

    projected = {}
    reference = None
    sessions = set()
    for row in rows:
        workspace = row["workspace"]
        samples, startup = row.get("fixture_clock_samples"), row.get("fixture_startup")
        api = row.get("fixture_api")
        readback = row.get("fixture_readback_capture")
        workflow = {"api_readback_capture": readback}
        if (row.get("verified") is not True or not isinstance(samples, dict)
                or not isinstance(startup, dict) or not isinstance(api, dict) or not isinstance(readback, dict)
                or api.get("gui_allowed") is not True or api.get("save_status") != 405
                or api.get("saved_before_gui") is not False):
            raise ValueError(f"Missing verified mixed API trace in {workspace}")
        candidate = samples.get("reference")
        if not isinstance(candidate, str) or not candidate or (reference is not None and candidate != reference):
            raise ValueError("Both workspaces must use the same host clock reference")
        reference = candidate
        checked = mixed_clock_samples(workspace, startup, samples.get("before"), samples.get("after"),
                                      api, workflow, reference)
        if checked is None or startup["session_id"] in sessions:
            raise ValueError(f"Invalid or aliased clock session in {workspace}")
        sessions.add(startup["session_id"])
        write = api["api_write_capture"]
        if (write.get("workspace") != workspace or write.get("clock") != "guest_monotonic"
                or readback.get("workspace") != workspace or readback.get("clock") != "guest_monotonic"
                or type(write.get("observed_ns")) is not int or type(readback.get("started_ns")) is not int
                or not write["started_ns"] <= write["observed_ns"] <= readback["started_ns"] <= readback["observed_ns"]):
            raise ValueError(f"Crossed or unordered API observations in {workspace}")

        allowance = allowances[workspace]
        brackets = checked["host_offset_at_samples_ns"]
        offset = (max(low for low, _ in brackets) - allowance, min(high for _, high in brackets) + allowance)
        if offset[0] > offset[1]:
            raise ValueError(f"Clock samples disagree with the measured allowance in {workspace}")
        api_start, start_error = reference_time(write["started_ns"], offset)
        api_reply, reply_error = reference_time(write["observed_ns"], offset)
        read_time, read_error = reference_time(readback["observed_ns"], offset)
        projected[workspace] = {
            "session_id": startup["session_id"], "clock_allowance_ns": allowance,
            "host_offset_ns": list(offset),
            "api": {"started_at_ms": api_start, "observed_at_ms": api_reply,
                    "clock_error_ms": max(start_error, reply_error)},
            "api_readback": {"observed_at_ms": read_time, "clock_error_ms": read_error},
        }
    return {"source": "mixed_api_clock_projection", "reference": reference,
            "workspaces": projected, "live_acceptance_verified": False}


def review_browser_holds(summary, projection, evidence):
    if not isinstance(evidence, dict) or evidence.get("reference") != projection["reference"]:
        raise ValueError("Browser and guest API captures must use the same host reference")
    lanes = projection["workspaces"]
    rows = {row["workspace"]: row for row in summary["runs"]}
    runs = []
    for workspace, lane in lanes.items():
        receipt = rows[workspace].get("fixture_browser_holds")
        if (not isinstance(receipt, dict) or receipt.get("workspace") != workspace
                or receipt.get("session_id") != lane["session_id"] or receipt.get("clock") != "chromium_epoch_us"):
            raise ValueError(f"Missing or crossed Chromium holds in {workspace}")
        holds = receipt.get("holds")
        if not isinstance(holds, dict) or set(holds) != {"pointer", "keyboard"}:
            raise ValueError(f"Expected both types of held input in {workspace}")
        for spans in holds.values():
            if not isinstance(spans, list) or not spans or any(
                not isinstance(span, (list, tuple)) or len(span) != 2
                or any(type(value) is not int for value in span) or not 0 < span[0] <= span[1]
                for span in spans
            ):
                raise ValueError(f"Invalid Chromium input interval in {workspace}")
        runs.append((lane["session_id"], holds))
    offsets = clock_offsets(evidence, runs, lanes)
    for (workspace, lane), (_, holds), (lower, upper) in zip(lanes.items(), runs, offsets):
        api, readback = lane["api"], lane["api_readback"]
        no_write_us = (api["observed_at_ms"] + api["clock_error_ms"]) * 1000
        readback_us = (readback["observed_at_ms"] - readback["clock_error_ms"]) * 1000
        if any(start - upper <= no_write_us or end - lower >= readback_us
               for spans in holds.values() for start, end in spans):
            raise ValueError(f"Chromium holds are not proved between the no-write reply and readback in {workspace}")
    bounds = held_overlap_us([holds for _, holds in runs], offsets)
    return {"overlap_lower_bound_us": bounds, "both_held_inputs_overlap": all(value > 0 for value in bounds.values())}


def mixed_browser_bundle(summary, allowances, evidence):
    """Keep the fields the owner viewer needs to recompute the browser component."""
    def fields(record, names):
        return {name: record[name] for name in names.split()}

    rows = []
    for row in summary["runs"]:
        capture = row["fixture_clock_samples"]
        api = row["fixture_api"]
        rows.append({
            **fields(row, "workspace verified"),
            "fixture_startup": fields(row["fixture_startup"], "workspace session_id"),
            "fixture_clock_samples": {
                "reference": capture["reference"],
                **{stage: fields(capture[stage], "workspace session_id reference challenge "
                                 "host_before_ns guest_ns host_after_ns") for stage in ("before", "after")},
            },
            "fixture_api": {
                **fields(api, "gui_allowed save_status saved_before_gui"),
                "api_write_capture": fields(api["api_write_capture"], "workspace clock started_ns observed_ns"),
            },
            "fixture_readback_capture": fields(row["fixture_readback_capture"], "workspace clock started_ns observed_ns"),
            "fixture_browser_holds": fields(row["fixture_browser_holds"], "workspace session_id clock holds"),
        })
    return {"source": "mixed_browser_component", "summary": {"runs": rows},
            "allowances_ns": allowances,
            "browser_clock_evidence": {
                "reference": evidence["reference"],
                "workspaces": {workspace: fields(clock, "run_id allowance_us before after")
                               for workspace, clock in evidence["workspaces"].items()},
            }}


def review_clocks_cli(argv):
    parser = argparse.ArgumentParser(prog="gui-codex-smoke.py --review-mixed-clocks")
    parser.add_argument("summary", type=Path)
    parser.add_argument("alpha_ns", type=int)
    parser.add_argument("beta_ns", type=int)
    parser.add_argument("--browser-clock-evidence", type=Path)
    parser.add_argument("--owner-bundle", action="store_true", help="Write a run bundle for the owner dashboard")
    options = parser.parse_args(argv)
    if options.owner_bundle and options.browser_clock_evidence is None:
        parser.error("--owner-bundle requires --browser-clock-evidence")
    try:
        summary = json.loads(options.summary.read_text())
        allowances = dict(zip(MIXED_TASKS, (options.alpha_ns, options.beta_ns)))
        projection = review_mixed_clocks(summary, allowances)
        result = projection
        if options.browser_clock_evidence is not None:
            evidence = json.loads(options.browser_clock_evidence.read_text())
            projection["browser_holds"] = review_browser_holds(summary, projection, evidence)
            if options.owner_bundle:
                result = mixed_browser_bundle(summary, allowances, evidence)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Clock review rejected: {error}\n")
    print(json.dumps(result, indent=2))
    return 0 if projection.get("browser_holds", {}).get("both_held_inputs_overlap", True) else 1


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--review-mixed-clocks":
        return review_clocks_cli(sys.argv[2:])
    suites = {"--social": SOCIAL_TASKS, "--typing-pair": TYPING_TASKS, "--mixed": MIXED_TASKS}
    if len(sys.argv) not in (2, 3) or (len(sys.argv) == 3 and sys.argv[2] not in suites):
        sys.exit("Usage: python3 gui-codex-smoke.py NEW_EVIDENCE_DIRECTORY [--social|--typing-pair|--mixed]")
    tasks = suites[sys.argv[2]] if len(sys.argv) == 3 else TASKS
    evidence = Path(sys.argv[1]).resolve()
    evidence.mkdir(mode=0o700)
    limactl = str(Path(os.environ["LIMACTL"]).resolve())
    lima_home = str(Path(os.environ["LIMA_HOME"]).resolve())
    observer = os.environ.get("GUI_HOST_OBSERVER")
    host_samples = []
    clock_reference = secrets.token_hex(16) if tasks is MIXED_TASKS else None
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run, workspace, limactl, lima_home, evidence, clock_reference) for workspace in tasks]
        if observer:
            while True:
                sample = subprocess.check_output([observer, "host-state"], text=True, timeout=3)
                host_samples.append(sample.split())
                if not wait(futures, timeout=0.25).not_done:
                    break
        results = [future.result() for future in futures]
    actions = [result.get("gated") for result in results]
    overlap = None
    if all(actions):
        overlap = (min(action["end_ns"] for action in actions)
                   - max(action["start_ns"] for action in actions)) / 1_000_000
    mouse = [[tuple(map(int, line.split())) for line in result.get("fixture_mouse_events", [])]
             for result in results]
    input_overlap = None
    if all(len(events) >= 2 and events[0][0] == 4 and events[1][0] == 5 for events in mouse):
        input_overlap = (min(events[1][-1] for events in mouse)
                         - max(events[0][-1] for events in mouse)) / 1_000_000
    passed = (all(result.get("verified") and result.get("exit") == 0 for result in results)
              and len({result["display"] for result in results}) == 2
              and overlap is not None and overlap > 0 and input_overlap is not None and input_overlap > 0)
    summary = {"passed": passed, "first_pointer_overlap_ms": overlap,
               "fixture_button_overlap_ms": input_overlap, "runs": results}
    if tasks is TYPING_TASKS or tasks is MIXED_TASKS:
        typing = [sorted(result.get("fixture_input_events", []), key=lambda event: event["at_ns"])
                  for result in results]
        clean = all(
            [event["value"] for event in events] == [expected[:i] for i in range(1, len(expected) + 1)]
            for events, (_, proof) in zip(typing, tasks.values())
            for expected in [proof.removeprefix("saved-and-reopened: ")]
        )
        typing_overlap = None
        if all(typing):
            typing_overlap = (min(events[-1]["at_ns"] for events in typing)
                              - max(events[0]["at_ns"] for events in typing)) / 1_000_000
        passed = passed and clean and typing_overlap is not None and typing_overlap > 0
        summary.update(passed=passed, distinct_typing_readback=clean,
                       fixture_typing_overlap_ms=typing_overlap)
    if tasks is MIXED_TASKS:
        manifests = [result.get("fixture_startup") for result in results]
        startup_verified = all(
            manifest and manifest.get("fixture_ready") is True
            and manifest.get("fusion_guest_verified") is False
            and manifest.get("workspace") == result["workspace"]
            and manifest.get("display") == result["display"]
            for manifest, result in zip(manifests, results)
        ) and all(len({manifest.get(key) for manifest in manifests}) == len(manifests)
                  and all(manifest.get(key) for manifest in manifests)
                  for key in ("endpoint_id", "session_id"))
        passed = passed and startup_verified
        summary.update(passed=passed, fixture_startup_verified=startup_verified)
    if tasks is MIXED_TASKS:
        summary["fixture_clock_brackets_verified"] = all(row["fixture_clock_samples"] is not None for row in results)
        summary["fixture_browser_holds_captured"] = all(
            isinstance(row["fixture_browser_holds"], dict) for row in results
        )
    if host_samples:
        summary["host_observation"] = {
            "samples": len(host_samples),
            "foreground_application_unchanged": len({sample[0] for sample in host_samples}) == 1,
            "pointer_unchanged": len({tuple(sample[1:]) for sample in host_samples}) == 1,
        }
    (evidence / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
