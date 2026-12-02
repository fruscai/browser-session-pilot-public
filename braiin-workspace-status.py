"""Translate the owned graphical smoke fixture log into a read-only Braiin snapshot."""
import json
import sys

WORKSPACES = ("desktop-1", "desktop-2")
NEXT_STATE = {None: "ready", "ready": "typing", "typing": "verified"}


def snapshot(lines):
    states = dict.fromkeys(WORKSPACES)
    evidence = None
    for line in lines:
        event = json.loads(line)
        state = event["state"]
        workspace = event.get("workspace")
        if evidence is not None:
            raise ValueError("Unexpected event after run completion")
        if state == "observation_ready" and workspace is None:
            continue
        if state == "complete" and workspace is None:
            if (set(event["workspaces"]) != set(WORKSPACES)
                    or not all(value == "verified" for value in states.values())):
                raise ValueError("Completion does not match the two verified workspaces")
            evidence = {
                "cross_cookie_rejected": event["cross_cookie_rejected"] is True,
                "typing_overlap_ms": float(event["typing_overlap_ms"]),
            }
            continue
        if workspace not in states or state != NEXT_STATE.get(states[workspace]):
            raise ValueError("Unknown workspace or invalid state transition")
        states[workspace] = state
    return {
        "source": "custom_linux_gui_fixture_replay",
        "native_computer_use_verified": False,
        "read_only": True,
        "workspaces": [
            {"id": workspace, "job_status": state or "pending", "input_owner": None,
             "fixture_result_verified": state == "verified"}
            for workspace, state in states.items()
        ],
        "run_evidence": evidence,
    }


if __name__ == "__main__":
    print(json.dumps(snapshot(sys.stdin), indent=2, allow_nan=False))
