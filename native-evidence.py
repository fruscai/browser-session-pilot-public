"""Check exported fixture data from two already authorized Codex native targets."""
import argparse
from decimal import Decimal
import json
from pathlib import Path

EXPECTED = (
    "Amber records remain in the quiet archive.",
    "Indigo lanterns illuminate the winter gallery.",
)


DISTINCT = (
    (("Lantern",), "Mira Copperfern=Following; Ivo Starglass=Following; Pax Briarbell=Follow; reloaded"),
    (("Atlas Curator", "Atlas Curator"), "shortlisted-and-reopened: Atlas Curator (AT-17)"),
)


def read_evidence(folder, slot, queries, readback):
    proof = folder / "proof"
    if proof.read_text().strip() != readback:
        raise ValueError(f"Slot {slot} did not produce its assigned exact readback.")
    events = sorted((json.loads(line) for line in proof.with_suffix(".inputs").read_text().splitlines()),
                    key=lambda event: event["at_ns"])
    expected = [query[:i] for query in queries for i in range(1, len(query) + 1)]
    if [event["value"] for event in events] != expected:
        raise ValueError(f"Slot {slot} input trace did not exactly match its assigned text.")
    times = [event["at_utc_ns"] for event in events]
    if any(type(value) is not int or value <= 0 for value in times) or times != sorted(times):
        raise ValueError(f"Slot {slot} does not have an ordered UTC input trace.")
    return {"slot": slot, "input_events": len(events), "start_utc_ns": times[0], "end_utc_ns": times[-1]}


def pointer_intervals(path):
    if not path.exists():
        return []
    events = [json.loads(line) for line in path.read_text().splitlines()]
    intervals = []
    previous_utc = previous_monotonic = 0
    for index, event in enumerate(events):
        expected_kind = "pointerdown" if index % 2 == 0 else "pointerup"
        utc = event["at_utc_ns"]
        monotonic = event["at_ns"]
        if (event["kind"] != expected_kind or type(utc) is not int
                or type(monotonic) is not int or utc <= previous_utc
                or monotonic <= previous_monotonic):
            raise ValueError(f"Unpaired or unordered pointer receipts in {path}.")
        if expected_kind == "pointerup":
            intervals.append((previous_utc, utc))
        previous_utc, previous_monotonic = utc, monotonic
    if len(events) % 2:
        raise ValueError(f"Pointer press without a release in {path}.")
    return intervals


def best_pointer_overlap(slot_a, slot_b, error):
    intervals_a = pointer_intervals(slot_a / "proof.pointer")
    intervals_b = pointer_intervals(slot_b / "proof.pointer")
    nominal_ns = max(
        (min(end_a, end_b) - max(start_a, start_b)
         for start_a, end_a in intervals_a for start_b, end_b in intervals_b),
        default=None,
    )
    if nominal_ns is None or error is None:
        return None
    return Decimal(nominal_ns) / 1_000_000 - 2 * error


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("slot_a", type=Path)
    parser.add_argument("slot_b", type=Path)
    parser.add_argument("--clock-error-ms", type=Decimal,
                        help="independently measured absolute UTC error bound per target")
    parser.add_argument("--distinct-workflows", action="store_true")
    parser.add_argument("--readbacks-only", action="store_true",
                        help="Verify exact saved results and text prefixes separately from input hold timing")
    args = parser.parse_args()
    if args.slot_a.resolve() == args.slot_b.resolve():
        parser.error("Pass two separate evidence directories.")
    error = args.clock_error_ms
    if error is not None and (not error.is_finite() or error < 0):
        parser.error("--clock-error-ms must be finite and nonnegative.")
    try:
        specs = DISTINCT if args.distinct_workflows else tuple(
            ((value,), "saved-and-reopened: " + value) for value in EXPECTED
        )
        runs = [read_evidence(folder, slot, *spec) for folder, slot, spec in
                zip((args.slot_a, args.slot_b), ("a", "b"), specs)]
        if args.readbacks_only:
            print(json.dumps({"fixture_readbacks_and_input_traces_verified": True, "runs": runs}, indent=2))
            return
        pointer_overlap = best_pointer_overlap(args.slot_a, args.slot_b, error)
    except (OSError, KeyError, ValueError) as exc:
        parser.exit(1, f"Evidence check failed: {exc}\n")
    raw_ns = min(run["end_utc_ns"] for run in runs) - max(run["start_utc_ns"] for run in runs)
    raw_ms = Decimal(raw_ns) / 1_000_000
    lower_bound = raw_ms - 2 * error if error is not None else None
    print(json.dumps({
        "fixture_readbacks_and_input_traces_verified": True,
        "runs": runs,
        "nominal_typing_overlap_ms": float(raw_ms),
        "conservative_overlap_ms": float(lower_bound) if lower_bound is not None else None,
        "cross_target_overlap_established": lower_bound is not None and lower_bound > 0,
        "conservative_pointer_receipt_overlap_ms": (
            float(pointer_overlap) if pointer_overlap is not None else None
        ),
        "cross_target_pointer_receipt_overlap_established": (
            pointer_overlap is not None and pointer_overlap > 0
        ),
        "native_tool_provenance": "requires independent review of the two Codex tool receipts",
    }, indent=2))


if __name__ == "__main__":
    main()
