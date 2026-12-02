"""Store exact, verified fixture results separately from live workspace state."""
import json
import os
from pathlib import Path
import re
import stat
from tempfile import NamedTemporaryFile
import time


def paired_host_overlap(alpha_root, beta_root):
    """Compare two authenticated hold windows recorded on one Mac uptime clock."""
    intervals = {}
    for lane, directory in (("alpha", alpha_root), ("beta", beta_root)):
        path = directory / f"{lane}-held-input.json"
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > 1024):
                raise ValueError("Unsafe guest input receipt")
            receipt = json.loads(stream.read(1025))
        if (not isinstance(receipt, dict) or set(receipt) != {"workspace", "holds"}
                or receipt["workspace"] != lane or not isinstance(receipt["holds"], dict)
                or set(receipt["holds"]) != {"pointer", "keyboard"}):
            raise ValueError("Missing or crossed guest input receipt")
        windows = {}
        for kind, value in receipt["holds"].items():
            if (not isinstance(value, dict) or set(value) != {"downAckNs", "releaseReadyNs"}
                    or any(type(stamp) is not int or not 0 < stamp < 2**64 for stamp in value.values())
                    or value["downAckNs"] >= value["releaseReadyNs"]):
                raise ValueError("Invalid guest input window")
            windows[kind] = value["downAckNs"], value["releaseReadyNs"]
        if windows["pointer"][1] > windows["keyboard"][0]:
            raise ValueError("Guest input windows are out of order")
        intervals[lane] = windows
    lower_ms = {}
    for kind in ("pointer", "keyboard"):
        (alpha_begin, alpha_end), (beta_begin, beta_end) = (windows[kind] for windows in intervals.values())
        duration_ns = min(alpha_end, beta_end) - max(alpha_begin, beta_begin)
        if duration_ns < 125_000_000:
            raise ValueError("Both guest input holds must overlap by at least 125 milliseconds")
        lower_ms[kind] = duration_ns // 1_000_000
    return lower_ms


class ReceiptStore:
    def __init__(self, directory, desktop_ids):
        if not directory.is_absolute() or directory.resolve(strict=True) != directory:
            raise ValueError("Use an absolute path to a real receipt directory")
        info = directory.stat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("The receipt directory must be private and owner-controlled")
        if (set(desktop_ids) != {"alpha", "beta"} or len(set(desktop_ids.values())) != 2
                or any(type(value) is not str or not re.fullmatch(r"[0-9a-f]{32}", value)
                       for value in desktop_ids.values())):
            raise ValueError("The receipt directory requires two distinct workspace IDs")
        self.directory = directory
        self.desktop_ids = dict(desktop_ids)

    def path(self, lane):
        return self.directory / f"{self.desktop_ids[lane]}.json"

    def record(self, lane, marker):
        if marker != lane + " private guest input":
            raise ValueError("The saved fixture result did not match the workspace")
        value = {"version": 1, "lane": lane, "desktop": self.desktop_ids[lane],
                 "marker": marker, "verified_ms": time.time_ns() // 1_000_000}
        with NamedTemporaryFile(dir=self.directory, prefix=".receipt-", delete=False) as stream:
            temp = Path(stream.name)
            try:
                stream.write(json.dumps(value).encode())
                stream.flush()
                os.fsync(stream.fileno())
                os.replace(temp, self.path(lane))
                descriptor = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
            finally:
                temp.unlink(missing_ok=True)

    def read(self, lane):
        try:
            fd = os.open(self.path(lane), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > 1024):
                raise ValueError("Unsafe saved receipt file")
            value = json.loads(stream.read(1025))
        if (not isinstance(value, dict) or set(value) != {"version", "lane", "desktop", "marker", "verified_ms"}
                or type(value["version"]) is not int or value["version"] != 1
                or value["lane"] != lane or value["desktop"] != self.desktop_ids[lane]
                or value["marker"] != lane + " private guest input"
                or type(value["verified_ms"]) is not int or not 0 < value["verified_ms"] <= time.time_ns() // 1_000_000):
            raise ValueError("Saved receipt does not match this workspace")
        return {"marker": value["marker"], "verified_ms": value["verified_ms"]}

    def prepare_worker(self, session):
        path = session / "receipt-store.json"
        with open(path, "x", opener=_private_file) as stream:
            json.dump({"directory": str(self.directory), "desktop_ids": self.desktop_ids}, stream)

    @classmethod
    def for_worker(cls, session):
        try:
            with (session / "receipt-store.json").open() as stream:
                config = json.load(stream)
        except FileNotFoundError:
            return None
        return cls(Path(config["directory"]), config["desktop_ids"])


def _private_file(path, flags):
    return os.open(path, flags, 0o600)
