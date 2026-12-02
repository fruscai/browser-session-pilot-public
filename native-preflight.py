"""Classify saved Cloud configs and observed desktop targets without attaching."""
from collections import defaultdict
import json
import sys


def observed_id(value):
    return value if isinstance(value, str) and value and value == value.strip() else None


def preflight(inventory):
    saved = inventory["cloud_environments"]
    saved_ids = {entry["environmentConfigId"] for entry in saved}
    candidates = {}
    input_ids = defaultdict(set)
    input_owners = defaultdict(set)
    for target in inventory["observed_desktops"]:
        desktop = observed_id(target.get("desktop_id"))
        native_input = observed_id(target.get("native_input_id"))
        checks = {
            "desktop_id": desktop is not None,
            "live_attachment": target.get("attached") is True,
            "native_computer_use": target.get("native_computer_use") is True,
            "isolated_from_mac": target.get("isolated_from_mac") is True,
            "fixture_authorized": target.get("fixture_authorized") is True,
            "native_input_id": native_input is not None,
        }
        key = desktop or observed_id(target.get("source")) or "unidentified"
        if native_input is not None:
            input_ids[key].add(native_input)
            input_owners[native_input].add(desktop)
        previous = candidates.get(key)
        # Conflicting reports for the same desktop cannot increase readiness.
        if previous:
            checks = {name: value and previous[name] for name, value in checks.items()}
        candidates[key] = checks

    for key, checks in candidates.items():
        handles = input_ids[key]
        if handles:
            checks["consistent_input_target"] = len(handles) == 1
            checks["independent_input_target"] = all(input_owners[handle] == {key} for handle in handles)

    eligible = [key for key, checks in candidates.items() if all(checks.values())]
    return {
        "saved_cloud_records": len(saved),
        "unique_saved_cloud_configurations": len(saved_ids),
        "live_cloud_desktop_inventory_available": inventory["live_cloud_desktop_inventory_available"],
        "browser_providers": inventory["browser_providers"],
        "observed_desktop_gaps": {
            key: [name for name, satisfied in checks.items() if not satisfied]
            for key, checks in candidates.items()
        },
        "eligible_distinct_native_desktops": eligible,
        "missing_eligible_native_desktops": max(0, 2 - len(eligible)),
        "ready_for_native_test": len(eligible) >= 2,
    }


if __name__ == "__main__":
    print(json.dumps(preflight(json.load(sys.stdin)), indent=2))
