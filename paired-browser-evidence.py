"""Save and review two scoped browser input records on one reference clock."""
import argparse
import hmac
import json
import os
from pathlib import Path
import re
import runpy


_SOURCE = Path(__file__).resolve().parent
_NATIVE_INPUT = runpy.run_path(str(_SOURCE / "native_input.py"))
_STORE = runpy.run_path(str(_SOURCE / "guest_fixture_store.py"))
_WORKSPACES = {"alpha": "mixed-a", "beta": "mixed-b"}
CAPTURE_SOURCE = "paired_browser_input_capture"
MIXED_CAPTURE_SOURCE = "paired_browser_mixed_workflow"
HOST_SOURCE = "owner_browser_pointer_fixture"
HOST_MARKER = "owner-pointer-ok"
_WORKFLOW_TIMES = ("api_no_write_us", "input_started_us", "input_finished_us", "saved_readback_us")


def checked_workflow_order(segment, before, after):
    if (not isinstance(segment, dict) or set(segment) != set(_WORKFLOW_TIMES)
            or any(type(value) is not int or not 0 < value <= 2**53 - 1 for value in segment.values())):
        raise ValueError("Invalid controller workflow timestamps")
    no_write, start, finish, saved = (segment[key] for key in _WORKFLOW_TIMES)
    if (not no_write <= start < finish <= saved
            or before is not None and not no_write <= before[0] <= before[2] <= start < finish <= saved <= after[0]):
        raise ValueError("Controller workflow and clock samples are out of order")
    return {key: segment[key] for key in _WORKFLOW_TIMES}


def checked_companion_samples(samples, before, after, holds):
    if not isinstance(samples, list) or len(samples) != 2:
        raise ValueError("Expected one additional clock sample on each side")
    first, last = _NATIVE_INPUT["checked_clock_brackets"](*samples, holds)
    if not (first[2] <= before[0] and after[2] <= last[0]
            and first[1] <= before[1] < after[1] <= last[1]):
        raise ValueError("Additional clock samples are out of order")
    return [first, last]


def checked_observed_holds(observed, holds, segment):
    if not isinstance(observed, dict) or not observed or not set(observed) <= set(holds) or segment is None:
        raise ValueError("Observed holds require the exact controller workflow")
    for kind, receipt in observed.items():
        if (not isinstance(receipt, dict) or set(receipt) != {"browser_start_us", "after_down_us", "before_up_us"}
                or any(type(value) is not int or not 0 < value <= 2**53 - 1 for value in receipt.values())
                or not segment["input_started_us"] <= receipt["after_down_us"] < receipt["before_up_us"] <= segment["input_finished_us"]
                or receipt["browser_start_us"] != min(start for start, _ in holds[kind])):
            raise ValueError("The observed hold does not match the first saved input on this route")
    return observed


def observed_overlap(records, host_window=None):
    alpha, beta = (record.get("controller_observed_holds", {}) for record in records.values())
    bounds = {}
    for kind in ("pointer", "keyboard"):
        if kind not in alpha or kind not in beta:
            continue
        start = max(alpha[kind]["after_down_us"], beta[kind]["after_down_us"])
        end = min(alpha[kind]["before_up_us"], beta[kind]["before_up_us"])
        if host_window is not None:
            start, end = max(start, host_window[0]), min(end, host_window[1])
        bounds[kind] = end - start
    return bounds


def paired_records(bundle):
    if (not isinstance(bundle, dict) or bundle.get("source") != CAPTURE_SOURCE
            or not isinstance(bundle.get("workspaces"), dict)
            or set(bundle["workspaces"]) != set(_WORKSPACES)):
        raise ValueError("Expected both assigned browser records")
    reference = None
    sessions = set()
    records = {}
    for lane, workspace in _WORKSPACES.items():
        record = bundle["workspaces"][lane]
        if not isinstance(record, dict):
            raise ValueError("Invalid browser input record")
        session = record.get("session_id")
        if type(session) is not str or not re.fullmatch(r"[0-9a-f]{32}", session) or session in sessions:
            raise ValueError("Expected two distinct guest sessions")
        sessions.add(session)
        holds = _NATIVE_INPUT["checked_mixed_browser_holds"](record, workspace, session)
        bracket = record.get("browser_clock_brackets")
        current = bracket.get("reference") if isinstance(bracket, dict) else None
        if (type(current) is not str or not re.fullmatch(r"controller-monotonic-us-[0-9a-f]{32}", current)
                or (reference is not None and current != reference)):
            raise ValueError("Expected a single valid controller reference")
        reference = current
        before, after = None, None
        samples = {key for key in bracket if key != "reference"}
        if samples:
            before, after = _NATIVE_INPUT["checked_clock_brackets"](bracket.get("before"), bracket.get("after"), holds)
        elif "controller_observed_holds" not in record:
            raise ValueError("Guest clock samples or controller observations are required")
        records[lane] = {
            "workspace": workspace, "session_id": session, "clock": "chromium_epoch_us", "holds": holds,
            "browser_clock_brackets": {"reference": reference},
        }
        if before is not None:
            records[lane]["browser_clock_brackets"].update(before=before, after=after)
        if "companion_samples" in bracket:
            records[lane]["browser_clock_brackets"]["companion_samples"] = checked_companion_samples(
                bracket["companion_samples"], before, after, holds,
            )
        if "controller_workflow" in record:
            records[lane]["controller_workflow"] = checked_workflow_order(record["controller_workflow"], before, after)
        if "controller_observed_holds" in record:
            records[lane]["controller_observed_holds"] = checked_observed_holds(
                record["controller_observed_holds"], holds, records[lane].get("controller_workflow"),
            )
    return records, reference


def binding_seal(route, principal, record, *, paired_boots=None, fusion_seals=None):
    """Bind a normalized record to the exact private registry revision and owner."""
    message = ["paired-browser-restart-v1", principal, route.identity.fields(), route.workspace,
               route.desktop, route.endpoint, record]
    if paired_boots is not None:
        message.extend(("paired-linux-boots", paired_boots))
    if fusion_seals is not None:
        message.extend(("paired-fusion-assignments", fusion_seals))
    encoded = json.dumps(message, sort_keys=True, separators=(",", ":")).encode()
    return hmac.digest(bytes.fromhex(route.revision), encoded, "sha256").hex()


def fusion_assignment_seal(route, assignment):
    """Authenticate the exact VM ID and configuration path without retaining them in the capture."""
    encoded = json.dumps(["fusion-assignment-v1", route.workspace, assignment], separators=(",", ":")).encode()
    return hmac.digest(bytes.fromhex(route.revision), encoded, "sha256").hex()


def read_private_receipt(path, limit=16384):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        if _STORE["check_private_file"](stream.fileno()).st_size > limit:
            raise ValueError("Use the original private evidence file")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("The evidence file is too large")
    return json.loads(data)


def mixed_records(bundle):
    workspaces = bundle.get("workspaces")
    if not isinstance(workspaces, dict) or set(workspaces) != set(_WORKSPACES):
        raise ValueError("Expected two assigned results on one controller clock")
    reference = None
    sessions, methods = set(), set()
    for record in workspaces.values():
        if not isinstance(record, dict) or set(record) != {"session_id", "method", "controller_window_us", "controller_reference"}:
            raise ValueError("Invalid mixed workflow record")
        current = record["controller_reference"]
        session, method, window = (record[key] for key in ("session_id", "method", "controller_window_us"))
        if (type(current) is not str or not re.fullmatch(r"controller-monotonic-us-[0-9a-f]{32}", current)
                or (reference is not None and reference != current)
                or type(session) is not str or not re.fullmatch(r"[0-9a-f]{32}", session) or session in sessions
                or method not in ("api", "cursor_fallback") or not isinstance(window, list) or len(window) != 2
                or any(type(value) is not int or not 0 < value <= 2**53 - 1 for value in window)
                or window[0] >= window[1]):
            raise ValueError("Invalid mixed workflow provenance or timing")
        sessions.add(session)
        methods.add(method)
        reference = current
    if methods != {"api", "cursor_fallback"}:
        raise ValueError("Expected one API save and one verified cursor fallback")
    return workspaces, reference


def mixed_workflow_review(bundle):
    records, _ = mixed_records(bundle)
    windows = [record["controller_window_us"] for record in records.values()]
    overlap = min(window[1] for window in windows) - max(window[0] for window in windows)
    return {"provenance": MIXED_CAPTURE_SOURCE, "methods": {lane: record["method"] for lane, record in records.items()},
            "controller_workflow_overlap_us": max(0, overlap)}


def restart_capture(bundle):
    parse = mixed_records if isinstance(bundle, dict) and bundle.get("source") == MIXED_CAPTURE_SOURCE else paired_records
    records, reference = parse(bundle)
    seals = bundle.get("restart_binding_seals")
    if (not isinstance(seals, dict) or set(seals) != set(_WORKSPACES)
            or any(type(value) is not str or not re.fullmatch(r"[0-9a-f]{64}", value) for value in seals.values())):
        raise ValueError("The paired input capture has no authenticated binding records")
    paired_boots = bundle.get("paired_linux_boots")
    if "paired_linux_boots" in bundle and paired_boots != "distinct_boots":
        raise ValueError("The paired input capture has invalid Linux boot evidence")
    fusion_seals = bundle.get("fusion_assignment_seals")
    if "fusion_assignment_seals" in bundle and (
        not isinstance(fusion_seals, dict) or set(fusion_seals) != set(_WORKSPACES)
        or any(type(value) is not str or not re.fullmatch(r"[0-9a-f]{64}", value) for value in fusion_seals.values())
    ):
        raise ValueError("The paired input capture has invalid Fusion assignment seals")
    return records, reference, seals, paired_boots, fusion_seals


def capture(receipts, destination, *, seal=None, mixed=False):
    bundle = {"source": MIXED_CAPTURE_SOURCE if mixed else CAPTURE_SOURCE, "workspaces": receipts}
    records, _ = (mixed_records if mixed else paired_records)(bundle)
    if seal is not None:
        seals, paired_boots, fusion_seals = seal(records)
        bundle["restart_binding_seals"] = seals
        if paired_boots is not None:
            bundle["paired_linux_boots"] = paired_boots
        if fusion_seals is not None:
            bundle["fusion_assignment_seals"] = fusion_seals
    destination = Path(destination)
    directory = _STORE["private_workspace_directory"](destination.parent)
    _STORE["persist"](directory, destination, {**bundle, "workspaces": records}, replace=False)
    return destination


def checked_host_pointer(record, reference):
    required = {"source", "reference", "marker", "hold", "before", "after"}
    if (not isinstance(record, dict) or set(record) not in (required, required | {"controller_hold_us"})
            or record["source"] != HOST_SOURCE or record["reference"] != reference or record["marker"] != HOST_MARKER):
        raise ValueError("The host pointer evidence does not match the paired capture")
    for name, size in (("hold", 2), ("before", 3), ("after", 3)):
        row = record[name]
        if (not isinstance(row, list) or len(row) != size
                or any(type(value) is not int or not 0 < value <= 2**53 - 1 for value in row)):
            raise ValueError("Invalid host pointer or clock sample")
    before, after = record["before"], record["after"]
    start, end = record["hold"]
    # Host samples bracket a controller instant in the browser's clock, the reverse of a guest sample.
    if not (before[0] <= before[2] <= start < end <= after[0] <= after[2] and before[1] < after[1]):
        raise ValueError("Host clock samples must bracket the full pointer hold")
    if "controller_hold_us" in record:
        window = record["controller_hold_us"]
        if (not isinstance(window, list) or len(window) != 2
                or any(type(value) is not int for value in window)
                or not before[1] < window[0] < window[1] < after[1]):
            raise ValueError("Controller observations are outside the host check")
    return record


def host_overlap_bounds(host, allowance, reference, interval_sets, offsets):
    record = checked_host_pointer(host, reference)
    if type(allowance) is not int or not 0 < allowance <= 2**53 - 1:
        raise ValueError("Supply a positive measured host clock allowance")
    samples = (record["before"], record["after"])
    low = [begin - controller for begin, controller, _ in samples]
    high = [end - controller for _, controller, end in samples]
    if max(low) - min(high) > allowance:
        raise ValueError("Host clock samples disagree with the measured allowance")
    start = record["hold"][0] - min(low) + allowance
    end = record["hold"][1] - max(high) - allowance
    a, b = interval_sets
    (lo_a, hi_a), (lo_b, hi_b) = offsets
    return {kind: max(min(a_end - hi_a, b_end - hi_b, end) - max(a_start - lo_a, b_start - lo_b, start)
                      for a_start, a_end in a[kind] for b_start, b_end in b[kind]) for kind in a}


def review(bundle, allowances, *, host=None, host_allowance_us=None):
    records, reference = paired_records(bundle)
    if set(allowances) != set(_WORKSPACES):
        raise ValueError("Supply measured resolution and drift limits for both lanes")
    clocks = {}
    runs = []
    for lane, record in records.items():
        bracket = record["browser_clock_brackets"]
        if "before" not in bracket:
            raise ValueError(f"Browser clock samples unavailable in {lane}")
        clocks[lane] = {"run_id": record["session_id"], "allowance_us": allowances[lane],
                        "before": bracket["before"], "after": bracket["after"]}
        runs.append((record["session_id"], record["holds"]))
    offsets = _NATIVE_INPUT["clock_offsets"]({"reference": reference, "workspaces": clocks}, runs, _WORKSPACES)
    observations = {}
    for index, (lane, record) in enumerate(records.items()):
        bracket = record["browser_clock_brackets"]
        companions = bracket.get("companion_samples")
        if companions is None:
            continue
        first, last = companions
        samples = [first, bracket["before"], bracket["after"], last]
        low = [stamp - end for _, stamp, end in samples]
        high = [stamp - start for start, stamp, _ in samples]
        separation = max(0, max(low) - min(high))
        allowance = allowances[lane]
        if separation > allowance:
            raise ValueError(f"Additional clock samples exceed the measured full-run allowance in {lane}")
        offsets[index] = (min(low) - allowance, max(high) + allowance)
        observations[lane] = {"sample_count": len(samples),
                              "widest_bracket_us": max(end - start for start, _, end in samples),
                              "offset_separation_us": separation}
    overlap = _NATIVE_INPUT["held_overlap_us"]([holds for _, holds in runs], offsets)
    ordered = {}
    for (lane, record), (low, high) in zip(records.items(), offsets):
        segment = record.get("controller_workflow")
        ordered[lane] = segment is not None and all(
            segment["api_no_write_us"] < start - high and end - low < segment["saved_readback_us"]
            for spans in record["holds"].values() for start, end in spans
        )
    result = {"source": "paired_browser_input_review", "overlap_lower_bound_us": overlap,
              "both_held_inputs_overlap": all(value > 0 for value in overlap.values()),
              "workflow_order_verified": ordered, "live_acceptance_verified": False}
    if observations:
        result["clock_observations"] = observations
    if (host is None) != (host_allowance_us is None):
        raise ValueError("Supply both the host pointer receipt and its measured allowance")
    if host is not None:
        result["host_pointer_overlap_lower_bound_us"] = host_overlap_bounds(
            host, host_allowance_us, reference, [holds for _, holds in runs], offsets)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("--alpha-allowance-us", type=int, required=True)
    parser.add_argument("--beta-allowance-us", type=int, required=True)
    parser.add_argument("--host-witness", type=Path)
    parser.add_argument("--host-allowance-us", type=int)
    args = parser.parse_args()
    try:
        host = read_private_receipt(args.host_witness, 4096) if args.host_witness is not None else None
        result = review(json.loads(args.capture.read_text()),
                        {"alpha": args.alpha_allowance_us, "beta": args.beta_allowance_us},
                        host=host, host_allowance_us=args.host_allowance_us)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(result))
    host_bounds = result.get("host_pointer_overlap_lower_bound_us", {})
    raise SystemExit(0 if result["both_held_inputs_overlap"] and all(value > 0 for value in host_bounds.values()) else 1)


if __name__ == "__main__":
    main()
