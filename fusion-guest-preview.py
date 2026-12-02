"""Publish an owned Linux fixture display for the read-only guest preview."""
import argparse
import base64
import fcntl
import os
from pathlib import Path
import platform
import re
import runpy
import stat
import struct
import subprocess
from tempfile import NamedTemporaryFile
import time


def private_path(path, file_type):
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise ValueError("Use an exact absolute private fixture path")
    info = path.stat()
    if not file_type(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ValueError("Use a private owner-controlled fixture path")


def publish(path, encoded, size):
    png = base64.b64decode(encoded, validate=True)
    if (not 24 <= len(png) <= 350_000
            or not png.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR")
            or struct.unpack(">II", png[16:24]) != size):
        raise ValueError("Invalid owned desktop snapshot")
    with NamedTemporaryFile(dir=path.parent, prefix=".preview-", delete=False) as pending:
        candidate = Path(pending.name)
        try:
            pending.write(png)
            pending.flush()
            candidate.replace(path)
        finally:
            candidate.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--display", required=True, help="Exact owned local X11 display, such as :90")
    parser.add_argument("--xauthority", type=Path, required=True)
    parser.add_argument("--frame", type=Path, required=True)
    parser.add_argument("--once", action="store_true", help="Publish one snapshot and exit")
    args = parser.parse_args()
    if platform.system() != "Linux":
        parser.error("Run the publisher inside the approved Linux guest")
    if not re.fullmatch(r":[0-9]{1,5}", args.display):
        parser.error("Select an exact local X11 display")
    if args.frame.suffix != ".png" or not args.frame.is_absolute():
        parser.error("Select an absolute PNG output path")

    try:
        private_path(args.frame.parent, stat.S_ISDIR)
        private_path(args.xauthority, stat.S_ISREG)
        if args.frame.exists() or args.frame.is_symlink():
            private_path(args.frame, stat.S_ISREG)
        lock = args.frame.with_suffix(".preview-lock")
        fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        with os.fdopen(fd, "r+b") as lease:
            info = os.fstat(lease.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise ValueError("Invalid preview publisher lock")
            fcntl.flock(lease.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

            location = Path(__file__).resolve().parent
            desktop_tools = runpy.run_path(str(location / "linux-desktops.py"))
            capture = runpy.run_path(
                str(location / "gui-guest.py"),
                init_globals={name: desktop_tools[name] for name in ("WIDTH", "HEIGHT", "command")},
            )["screenshot"]
            desktop = desktop_tools["Desktop"]("owned-preview", args.frame.parent, args.display, args.xauthority)
            os.environ.update(DISPLAY=desktop.display, XAUTHORITY=str(desktop.authority))
            size = (desktop_tools["WIDTH"], desktop_tools["HEIGHT"])
            while True:
                publish(args.frame, capture(desktop), size)
                if args.once:
                    break
                time.sleep(2)
    except KeyboardInterrupt:
        pass
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        parser.exit(1, "Preview capture unavailable for the selected fixture display.\n")


if __name__ == "__main__":
    main()
