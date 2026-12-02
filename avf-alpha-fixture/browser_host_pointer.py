"""Capture an owner-local browser pointer task with no host input API."""
import hmac
from pathlib import Path
import re
import runpy
import secrets
from threading import Lock
import time


HOST_POINTER_PANEL = """<fieldset id="host-pointer-panel">
<legend>Host pointer check</legend>
<p>Start the check, hold the pointer on the button while the guests work, then enter <code>owner-pointer-ok</code> and save.</p>
<button type="button" id="host-pointer-start" disabled>Start host check</button>
<button type="button" id="host-pointer-hold" disabled>Hold pointer here</button>
<label for="host-pointer-marker">Host test marker</label>
<input id="host-pointer-marker" maxlength="16" autocomplete="off" disabled>
<button type="button" id="host-pointer-save" disabled>Save host check</button>
<output id="host-pointer-result" aria-live="polite"></output>
</fieldset>"""


class HostPointerWitness:
    def __init__(self, directory, reference, evidence):
        self.directory = directory
        self.reference = reference
        self.evidence = evidence
        self.store = runpy.run_path(str(Path(__file__).resolve().parents[1] / "guest_fixture_store.py"))["persist"]
        self.destination = directory / f"host-pointer-{secrets.token_hex(12)}.json"
        self.lock = Lock()
        self.attempt = None
        self.pulse_key = secrets.token_bytes(32)
        self.start_us = None
        self.end_us = None

    def handle(self, action, attempt, body, press=""):
        with self.lock:
            if self.destination.exists():
                raise FileExistsError("The host pointer check was saved already")
            if action == "start":
                self.attempt = secrets.token_urlsafe(24)
                self.start_us = time.monotonic_ns() // 1000
                self.end_us = None
                return {"attempt": self.attempt, "clock_us": self.start_us}
            if not self.attempt or attempt != self.attempt:
                raise ValueError("The host pointer check is no longer current")
            if action == "pulse":
                if re.fullmatch(r"[0-9a-f]{32}", press) is None:
                    raise ValueError("Expected the active host press identifier")
                stamp = time.monotonic_ns() // 1000
                return {"clock_us": stamp, "tag": self.pulse_tag(press, stamp)}
            if action == "sample":
                self.end_us = time.monotonic_ns() // 1000
                return {"clock_us": self.end_us}
            required = {"marker", "hold", "before", "after"}
            if not isinstance(body, dict) or set(body) not in (required, required | {"pulses", "press"}):
                raise ValueError("Invalid host pointer check")
            record = {**{key: body[key] for key in required},
                      "source": self.evidence["HOST_SOURCE"], "reference": self.reference}
            self.evidence["checked_host_pointer"](record, self.reference)
            if (record["before"][1], record["after"][1]) != (self.start_us, self.end_us):
                raise ValueError("Host clock samples were not issued for this check")
            if "pulses" in body:
                record["controller_hold_us"] = self.checked_pulses(body["pulses"], record["hold"], body["press"])
            self.store(self.directory, self.destination, record, replace=False)
            if self.evidence["read_private_receipt"](self.destination, 4096) != record:
                raise OSError("Host test marker readback was unconfirmed")
            return {"file": self.destination.name, "marker_verified": True}

    def pulse_tag(self, press, stamp):
        return hmac.digest(self.pulse_key, f"{self.attempt}:{press}:{stamp}".encode("ascii"), "sha256").hex()

    def checked_pulses(self, rows, hold, press):
        if (not isinstance(rows, list) or len(rows) != 2
                or type(press) is not str or re.fullmatch(r"[0-9a-f]{32}", press) is None):
            raise ValueError("Expected two controller observations inside the same press")
        for row in rows:
            if (not isinstance(row, list) or len(row) != 4
                    or any(type(value) is not int or not 0 < value <= 2**53 - 1 for value in row[:3])
                    or type(row[3]) is not str or len(row[3]) != 64 or not row[3].isascii()
                    or not hmac.compare_digest(row[3], self.pulse_tag(press, row[1]))):
                raise ValueError("A controller observation did not belong to this host check")
        first, last = rows
        if not (hold[0] <= first[0] <= first[2] <= last[0] <= last[2] < hold[1]
                and self.start_us < first[1] < last[1] < self.end_us):
            raise ValueError("Controller observations must be ordered inside the host press")
        return [first[1], last[1]]
