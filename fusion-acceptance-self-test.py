"""Exercise the acceptance CLI with disposable receipts."""
from copy import deepcopy
import json
import runpy
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

CHECKER = Path(__file__).with_name("fusion-acceptance.py")


def fixture():
    def interval(receipt, start, end):
        return dict(receipt=receipt, start_ms=start, end_ms=end, clock_error_ms=1)

    def lane(slot, start):
        binding = {key: f"{slot}-{key}" for key in
                   ("vm", "desktop", "endpoint", "provider", "authority", "thread", "binding_id")}
        route = dict(workspace=slot, desktop=binding["desktop"], endpoint=binding["endpoint"],
                     binding_id=binding["binding_id"], workflow_id=f"{slot}-workflow")
        expected = f"{slot} saved marker"
        pointer = {**route, **interval(f"{slot}-mouse", start, start + 50)}
        keyboard = {**route, **interval(f"{slot}-keys", start, start + 40)}
        return {
            "binding": binding,
            "before": dict(binding, workspace=slot, authenticated=True,
                           runtime_instance="before", receipt=f"{slot}-before"),
            "after_restart": dict(binding, workspace=slot, authenticated=True,
                                  runtime_instance="after", receipt=f"{slot}-after",
                                  observed_at_ms=start - 10, clock_error_ms=1),
            "expected": expected,
            "workflow_id": route["workflow_id"],
            "workflow": [
                dict(route, phase="api", task_status=200, write_status=405, code="gui_only",
                     write_applied=False, started_at_ms=start - 6, observed_at_ms=start - 5, clock_error_ms=1,
                     receipt=f"{slot}-api"),
                dict(route, phase="gui", saved=expected, pointer=pointer, keyboard=keyboard,
                     receipt=f"{slot}-gui"),
                dict(route, phase="api_readback", status=200, persisted=True, value=expected,
                     observed_at_ms=start + 55, clock_error_ms=1, receipt=f"{slot}-readback"),
            ],
            **{case: dict(workspace=slot, denied=True, dispatches=0, receipt=f"{slot}-{case}")
               for case in ("wrong_binding", "revoked_binding")},
        }

    return {
        "source": "offline_fixture",
        "lanes": {"alpha": lane("alpha", 110), "beta": lane("beta", 120)},
        "host": dict(interval("host", 105, 200), expected="host saved marker",
                     saved="host saved marker", persisted=True, cursor_used=True,
                     guest_interference=False),
    }


def main():
    valid = fixture()
    view = runpy.run_path(str(CHECKER.with_name("fusion-owner.py")))["readiness"]
    cases = (
        ("no guest overlap", ("lanes", "beta", "workflow", 1, "pointer", "start_ms"), 160,
         "No conservative pointer overlap"),
        ("no persisted readback", ("lanes", "beta", "workflow", 2, "persisted"), False,
         "missing exact persisted API readback"),
        ("API reply earlier than request", ("lanes", "beta", "workflow", 0, "started_at_ms"), 116,
         "API no-write reply was not proved before GUI input"),
        ("late API reply", ("lanes", "beta", "workflow", 0, "observed_at_ms"), 121,
         "API no-write reply was not proved before GUI input"),
        ("uncertain API precedence", ("lanes", "beta", "workflow", 0, "clock_error_ms"), 4,
         "API no-write reply was not proved before GUI input"),
        ("unbound API clock", ("lanes", "beta", "workflow", 0, "clock_error_ms"), None,
         "API no-write reply was not proved before GUI input"),
        ("API before renewed binding", ("lanes", "beta", "after_restart", "observed_at_ms"), 119,
         "restarted binding was not confirmed before the API attempt"),
        ("uncertain persisted readback", ("lanes", "beta", "workflow", 2, "clock_error_ms"), 4,
         "persisted readback was not observed after guest input"),
        ("foreign API endpoint", ("lanes", "beta", "workflow", 0, "endpoint"), "alpha-endpoint",
         "API/GUI readback route changed"),
        ("foreign readback binding", ("lanes", "beta", "workflow", 2, "binding_id"), "alpha-binding_id",
         "API/GUI readback route changed"),
        ("ambiguous API write", ("lanes", "beta", "workflow", 0, "write_applied"), 0,
         "lacked explicit unsupported/no-write"),
        ("crossed desktop", ("lanes", "beta", "workflow", 1, "pointer", "desktop"), "alpha-desktop",
         "crossed pointer input"),
        ("no restart", ("lanes", "beta", "after_restart", "runtime_instance"), "before",
         "independent restart evidence missing"),
        ("revoked input dispatched", ("lanes", "beta", "revoked_binding", "dispatches"), 1,
         "revoked_binding reached input"),
        ("host interference", ("host", "guest_interference"), True,
         "no-takeover evidence missing"),
    )
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "evidence.json"

        def run(bundle, expected_status):
            path.write_text(json.dumps(bundle))
            reply = subprocess.run([sys.executable, str(CHECKER), str(path)],
                                   check=False, capture_output=True, text=True)
            assert reply.returncode == expected_status, reply.stderr
            result = json.loads(reply.stdout)
            assert result["source"] == "offline_fixture"
            assert result["live_acceptance_verified"] is False
            panel = view(path)
            assert panel["failures"] == result["failures"]
            assert panel["checks_passed"] == result["checks_passed"]
            assert panel["live_acceptance_verified"] is False
            return result

        assert run(valid, 0)["checks_passed"]
        for name, path_keys, value, expected_failure in cases:
            bundle = deepcopy(valid)
            target = bundle
            for key in path_keys[:-1]:
                target = target[key]
            target[path_keys[-1]] = value
            result = run(bundle, 1)
            assert any(expected_failure in failure for failure in result["failures"]), name
    print("PASS: valid fixture; non-ordered, uncertain and crossed handoffs rejected; live acceptance remains unverified")


if __name__ == "__main__":
    main()
