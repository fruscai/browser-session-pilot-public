"""Check how the Braiin CLI reports an incomplete or replayed fixture run."""
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent


def read_snapshot(events):
    output = subprocess.check_output(
        [sys.executable, str(ROOT / "braiin-workspace-status.py")],
        input="\n".join(events), text=True,
    )
    result = json.loads(output)
    assert result["source"] == "custom_linux_gui_fixture_replay"
    assert result["read_only"] is True
    assert result["native_computer_use_verified"] is False
    assert all(row["input_owner"] is None for row in result["workspaces"])
    return result


def main():
    # Synthetic input exercises the replay state machine without captured logs.
    records = [
        {"state": "ready", "workspace": "desktop-1"},
        {"state": "ready", "workspace": "desktop-2"},
        {"state": "typing", "workspace": "desktop-2"},
        {"state": "typing", "workspace": "desktop-1"},
        {"state": "verified", "workspace": "desktop-1"},
        {"state": "verified", "workspace": "desktop-2"},
        {"state": "observation_ready"},
        {
            "state": "complete",
            "workspaces": ["desktop-1", "desktop-2"],
            "cross_cookie_rejected": True,
            "typing_overlap_ms": 250.5,
        },
    ]
    events = [json.dumps(record) for record in records]
    expected = [
        ("pending", "pending"),
        ("ready", "pending"),
        ("ready", "ready"),
        ("ready", "typing"),
        ("typing", "typing"),
        ("verified", "typing"),
        ("verified", "verified"),
        ("verified", "verified"),
        ("verified", "verified"),
    ]
    assert len(expected) == len(events) + 1
    for size, pair in enumerate(expected):
        result = read_snapshot(events[:size])
        rows = result["workspaces"]
        assert tuple(row["id"] for row in rows) == ("desktop-1", "desktop-2")
        assert tuple(row["job_status"] for row in rows) == pair
        assert all(row["fixture_result_verified"] == (row["job_status"] == "verified")
                   for row in rows)
        if size < len(events):
            assert result["run_evidence"] is None
    assert result["run_evidence"] == {"cross_cookie_rejected": True, "typing_overlap_ms": 250.5}
    print("PASS: 9 replay checkpoints, no early run evidence, ownership unknown throughout")


if __name__ == "__main__":
    main()
