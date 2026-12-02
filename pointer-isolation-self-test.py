"""Compare serialized and independently routed input on the same test timeline."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent
TASKS = (
    (("Lantern",), "Mira Copperfern=Following; Ivo Starglass=Following; Pax Briarbell=Follow; reloaded"),
    (("Atlas Curator", "Atlas Curator"), "shortlisted-and-reopened: Atlas Curator (AT-17)"),
)


def write_slot(folder, task, down_ms, up_ms):
    queries, readback = task
    folder.mkdir(exist_ok=True)
    (folder / "proof").write_text(readback)
    prefixes = [query[:i] for query in queries for i in range(1, len(query) + 1)]
    (folder / "proof.inputs").write_text("".join(
        json.dumps({"value": value, "at_ns": i, "at_utc_ns": 100_000_000 + i}) + "\n"
        for i, value in enumerate(prefixes, start=1)
    ))
    (folder / "proof.pointer").write_text("".join(
        json.dumps({"kind": kind, "at_ns": ms * 1_000_000, "at_utc_ns": ms * 1_000_000}) + "\n"
        for kind, ms in (("pointerdown", down_ms), ("pointerup", up_ms))
    ))


def main():
    with TemporaryDirectory() as directory:
        a, b = (Path(directory) / slot for slot in ("a", "b"))
        command = [sys.executable, str(ROOT / "native-evidence.py"),
                   str(a), str(b), "--distinct-workflows", "--clock-error-ms", "1"]
        write_slot(a, TASKS[0], 10, 30)
        for label, start, end, expected in (
            ("serialized shared-pointer trace", 31, 51, -3),
            ("overlapping independent-pointer trace", 20, 40, 8),
        ):
            write_slot(b, TASKS[1], start, end)
            result = json.loads(subprocess.check_output(command, text=True))
            assert result["fixture_readbacks_and_input_traces_verified"]
            assert result["conservative_pointer_receipt_overlap_ms"] == expected
            assert result["cross_target_pointer_receipt_overlap_established"] == (expected > 0)
            print(f"PASS: {label}: {expected} ms conservative overlap")


if __name__ == "__main__":
    main()
