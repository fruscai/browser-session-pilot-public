"""Replay a two-guest acceptance evidence bundle without dispatching input."""
import argparse
import json
from pathlib import Path

IDENTITY = ("vm", "desktop", "endpoint", "provider", "authority", "thread", "binding_id")


def referenced(record):
    return isinstance(record["receipt"], str) and bool(record["receipt"].strip())


def window(record):
    start, end, error = (record[key] for key in ("start_ms", "end_ms", "clock_error_ms"))
    if (not all(type(value) is int for value in (start, end, error))
            or error < 0 or start >= end or not referenced(record)):
        raise ValueError("Invalid input interval or clock bound")
    return start + error, end - error


def observation_window(record, field="observed_at_ms"):
    observed = record.get(field)
    error = record.get("clock_error_ms")
    if type(observed) is not int or type(error) is not int or error < 0:
        return None
    return observed - error, observed + error


def overlap(*windows):
    return min(end for _, end in windows) - max(start for start, _ in windows)


def check(bundle):
    failures = []
    metrics = {}

    def require(condition, message):
        if not condition:
            failures.append(message)

    try:
        source = bundle["source"]
        require(source in ("offline_fixture", "runtime_receipts"), "Unknown evidence provenance")
        lanes = bundle["lanes"]
        if set(lanes) != {"alpha", "beta"}:
            raise ValueError("Exactly two assigned lanes are required")
        tracks = {"pointer": [], "keyboard": []}
        for slot, lane in lanes.items():
            binding = lane["binding"]
            for stage in ("before", "after_restart"):
                proof = lane[stage]
                require(all(isinstance(binding[k], str) and binding[k].strip()
                            and proof[k] == binding[k] for k in IDENTITY)
                        and proof["authenticated"] is True
                        and proof["workspace"] == slot and referenced(proof),
                        f"{slot}: invalid {stage} binding")
            require(lane["before"]["receipt"] != lane["after_restart"]["receipt"]
                    and lane["before"]["runtime_instance"] != lane["after_restart"]["runtime_instance"],
                    f"{slot}: independent restart evidence missing")
            route = {"workspace": slot, "desktop": binding["desktop"], "endpoint": binding["endpoint"],
                     "binding_id": binding["binding_id"], "workflow_id": lane["workflow_id"]}
            phases = lane["workflow"]
            require([event["phase"] for event in phases] == ["api", "gui", "api_readback"]
                    and all(all(event.get(key) == value for key, value in route.items()) and referenced(event)
                            for event in phases),
                    f"{slot}: API/GUI readback route changed or was unverified")
            api, gui, readback = phases
            require(api["task_status"] == 200 and api["write_status"] == 405
                    and api["code"] == "gui_only" and api["write_applied"] is False,
                    f"{slot}: GUI fallback lacked explicit unsupported/no-write evidence")
            expected = lane["expected"]
            require(isinstance(expected, str) and bool(expected) and gui["saved"] == expected
                    and readback["status"] == 200 and readback["persisted"] is True
                    and readback["value"] == expected and gui["receipt"] != readback["receipt"],
                    f"{slot}: missing exact persisted API readback")
            input_bounds = []
            for kind in tracks:
                event = gui[kind]
                require(all(event.get(key) == value for key, value in route.items()),
                        f"{slot}: crossed {kind} input")
                tracks[kind].append(window(event))
                error = event["clock_error_ms"]
                input_bounds.append((event["start_ms"] - error, event["end_ms"] + error))
            earliest_input = min(start for start, _ in input_bounds)
            latest_input = max(end for _, end in input_bounds)
            rebound = observation_window(lane["after_restart"])
            api_start = observation_window(api, "started_at_ms")
            declined = observation_window(api)
            persisted = observation_window(readback)
            require(rebound is not None and api_start is not None and rebound[1] < api_start[0],
                    f"{slot}: restarted binding was not confirmed before the API attempt")
            require(api_start is not None and declined is not None
                    and api_start[0] <= declined[0] and declined[1] < earliest_input,
                    f"{slot}: API no-write reply was not proved before GUI input")
            require(persisted is not None and latest_input < persisted[0],
                    f"{slot}: persisted readback was not observed after guest input")
            for case in ("wrong_binding", "revoked_binding"):
                event = lane[case]
                require(event["workspace"] == slot and event["denied"] is True
                        and type(event["dispatches"]) is int and event["dispatches"] == 0
                        and referenced(event), f"{slot}: {case} reached input")

        alpha, beta = lanes["alpha"], lanes["beta"]
        for key in ("vm", "desktop", "endpoint", "binding_id"):
            require(alpha["binding"][key] != beta["binding"][key], f"Aliased {key}")
        require(tuple(alpha["binding"][key] for key in ("provider", "authority", "thread")) !=
                tuple(beta["binding"][key] for key in ("provider", "authority", "thread")),
                "Both lanes share one Codex identity")
        for key in ("expected", "workflow_id"):
            require(alpha[key] != beta[key], f"Both lanes share {key}")
        host = bundle["host"]
        require(isinstance(host["expected"], str) and bool(host["expected"])
                and host["saved"] == host["expected"] and host["persisted"] is True
                and host["cursor_used"] is True and host["guest_interference"] is False
                and referenced(host), "Concurrent Mac task or no-takeover evidence missing")
        for kind, intervals in tracks.items():
            metrics[kind + "_three_way_overlap_ms"] = overlap(*intervals, window(host))
            require(metrics[kind + "_three_way_overlap_ms"] > 0,
                    f"No conservative {kind} overlap between both guests and Mac task")
    except (KeyError, TypeError, ValueError) as error:
        failures.append(f"Malformed or missing evidence ({type(error).__name__})")
    return {
        "source": bundle.get("source") if isinstance(bundle, dict) else None,
        "checks_passed": not failures,
        "live_acceptance_verified": False,
        "original_receipt_review_required": True,
        "metrics": metrics,
        "failures": failures,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    args = parser.parse_args()
    result = check(json.loads(args.bundle.read_text()))
    print(json.dumps(result, indent=2))
    return 0 if result["checks_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
