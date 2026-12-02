"""Check local Ableton exports or rehearse the paired acceptance evidence."""
import argparse
from copy import deepcopy
import hashlib
import json
import math
import os
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory
import wave


ACCEPTANCE = runpy.run_path(str(Path(__file__).with_name("fusion-acceptance.py")))
IDENTITY = ACCEPTANCE["IDENTITY"]
referenced = ACCEPTANCE["referenced"]
window = ACCEPTANCE["window"]
overlap = ACCEPTANCE["overlap"]


def read_export(path):
    with path.open("rb") as export:
        before = os.fstat(export.fileno())
        with wave.open(export, "rb") as source:
            frames = source.getnframes()
            if (source.getframerate(), source.getsampwidth(), source.getnchannels()) != (48000, 3, 2) or frames <= 0:
                raise ValueError("Expected a 48 kHz, 24-bit stereo PCM export")
            sample_bytes = 0
            signal = False
            while chunk := source.readframes(8192):
                sample_bytes += len(chunk)
                signal = signal or any(chunk)
            if sample_bytes != frames * 6 or not signal:
                raise ValueError("The WAV is truncated or silent")
        export.seek(0)
        digest = hashlib.file_digest(export, "sha256").hexdigest()
        after = os.fstat(export.fileno())
        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise ValueError("The WAV changed during readback")
        return {"sha256": digest, "frames": frames}


def compare_exports(saved, reopened):
    report = {"export_readback_matches": False, "live_acceptance_verified": False}
    try:
        initial = read_export(saved)
        after_reopen = read_export(reopened)
        if initial != after_reopen:
            raise ValueError("The reopened WAV differs from the saved export")
    except OSError:
        return {**report, "error": "Unable to read the saved or reopened export"}
    except (ValueError, EOFError, wave.Error) as error:
        return {**report, "error": str(error) or "Incomplete WAV header"}
    return {**report, "export_readback_matches": True, **initial}


def check_rehearsal(bundle, export):
    report = {"fixture_checks_passed": False, "live_acceptance_verified": False}
    try:
        if bundle["source"] != "offline_fixture":
            raise ValueError("This checker accepts disposable fixture receipts only")
        lanes = bundle["lanes"]
        if set(lanes) != {"alpha", "beta"}:
            raise ValueError("Expected separate Ableton and WoW lanes")
        intervals = []
        for slot, app in (("alpha", "ableton_live"), ("beta", "wow_forever")):
            lane = lanes[slot]
            binding = lane["binding"]
            before, after = lane["before"], lane["after_restart"]
            if (lane["app"] != app
                    or any(type(binding[key]) is not str or not binding[key] for key in IDENTITY)
                    or any(proof["workspace"] != slot or proof["authenticated"] is not True or not referenced(proof)
                           or any(proof[key] != binding[key] for key in IDENTITY) for proof in (before, after))
                    or not before["runtime_instance"] or not after["runtime_instance"]
                    or before["runtime_instance"] == after["runtime_instance"] or before["receipt"] == after["receipt"]):
                raise ValueError("Missing exact independent binding readback")
            activity = lane["activity"]
            if (activity["workspace"] != slot or activity["vm"] != binding["vm"]
                    or activity["kind"] != ("export" if slot == "alpha" else "manual_game_interaction")):
                raise ValueError("Activity does not match the assigned guest")
            intervals.append(window(activity))
        for field in ("vm", "desktop", "endpoint", "thread", "binding_id"):
            if lanes["alpha"]["binding"][field] == lanes["beta"]["binding"][field]:
                raise ValueError("Guest identities or bindings are aliased")
        concurrent = overlap(*intervals)
        if concurrent <= 0:
            raise ValueError("The activities do not overlap after clock error")
        audio = read_export(export)
        if lanes["alpha"]["saved"] != audio or lanes["alpha"]["reopened"] != audio:
            raise ValueError("The reopened Ableton WAV differs from the saved export")
        observation = lanes["beta"]["saved"]
        if type(observation) is not str or not observation.strip() or lanes["beta"]["reopened"] != observation:
            raise ValueError("The reopened WoW observation differs from the saved result")
        counts = bundle["rejected"]["dispatched_events"]
        if (set(counts) != {"alpha_to_beta", "beta_to_alpha", "revoked"}
                or any(type(count) is not int or count != 0 for count in counts.values())
                or bundle["host"]["pointer_untouched"] is not True
                or not referenced(bundle["host"])):
            raise ValueError("Missing crossover rejection or host pointer evidence")
    except (KeyError, TypeError, ValueError, OSError, EOFError, wave.Error) as error:
        return {**report, "error": str(error)}
    return {**report, "fixture_checks_passed": True, "overlap_lower_bound_ms": concurrent}


def self_test():
    with TemporaryDirectory(prefix="fusion-real-app-rehearsal-") as directory:
        export = Path(directory) / "synthetic.wav"
        with wave.open(str(export), "wb") as stream:
            stream.setparams((2, 3, 48000, 0, "NONE", "not compressed"))
            samples = (int(2**20 * math.sin(2 * math.pi * 440 * frame / 48000)) for frame in range(4800))
            stream.writeframes(b"".join(sample.to_bytes(3, "little", signed=True) * 2 for sample in samples))
        audio = read_export(export)
        reopened = export.with_name("reopened.wav")
        exported_bytes = export.read_bytes()
        reopened.write_bytes(exported_bytes)
        assert compare_exports(export, reopened) == {
            "export_readback_matches": True, "live_acceptance_verified": False, **audio}
        reopened.write_bytes(exported_bytes[:-6])
        assert not compare_exports(export, reopened)["export_readback_matches"]
        lanes = {}
        for slot, app, result, begin, end in (
                ("alpha", "ableton_live", audio, 100, 600),
                ("beta", "wow_forever", "synthetic manual observation", 300, 700)):
            binding = {field: f"{slot}-{field}" for field in IDENTITY}
            before = {**binding, "workspace": slot, "authenticated": True,
                      "receipt": slot + "-initial", "runtime_instance": slot + "-first"}
            after = {**before, "receipt": slot + "-reopen", "runtime_instance": slot + "-second"}
            lanes[slot] = {"app": app, "binding": binding, "before": before, "after_restart": after,
                           "activity": {"workspace": slot, "vm": binding["vm"], "receipt": slot + "-action",
                                        "kind": "export" if slot == "alpha" else "manual_game_interaction",
                                        "start_ms": begin, "end_ms": end, "clock_error_ms": 10},
                           "saved": result, "reopened": result}
        bundle = {"source": "offline_fixture", "lanes": lanes,
                  "rejected": {"dispatched_events": {"alpha_to_beta": 0, "beta_to_alpha": 0, "revoked": 0}},
                  "host": {"pointer_untouched": True, "receipt": "synthetic-host-observation"}}
        report = check_rehearsal(bundle, export)
        assert report["fixture_checks_passed"] and report["overlap_lower_bound_ms"] == 280
        assert not report["live_acceptance_verified"]

        for mutation in (
                lambda value: value.update(source="runtime_receipts"),
                lambda value: value["lanes"]["beta"]["activity"].update(start_ms=600),
                lambda value: value["lanes"]["beta"]["after_restart"].update(thread="alpha-thread"),
                lambda value: value["rejected"]["dispatched_events"].update(revoked=1),
                lambda value: value["host"].update(pointer_untouched=False),
                lambda value: value["lanes"]["alpha"].update(reopened={"sha256": "different", "frames": 4800})):
            invalid = deepcopy(bundle)
            mutation(invalid)
            checked = check_rehearsal(invalid, export)
            assert not checked["fixture_checks_passed"] and not checked["live_acceptance_verified"]
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--self-test", action="store_true")
    modes.add_argument("--compare-exports", type=Path, nargs=2, metavar=("SAVED", "REOPENED"))
    args = parser.parse_args()
    if args.self_test:
        print(json.dumps(self_test()))
        return 0
    report = compare_exports(*args.compare_exports)
    print(json.dumps(report))
    return 0 if report["export_readback_matches"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
