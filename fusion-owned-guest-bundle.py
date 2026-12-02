"""Export the owned Chromium guest worker from an exact reviewed Git commit."""
import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
from tempfile import NamedTemporaryFile

from guest_fixture_store import private_workspace_directory


ROOT = Path(__file__).resolve().parent
GUEST_FILES = (
    "fusion-owned-guest.py",
    "fusion-guest-status.py",
    "guest_fixture_store.py",
    "gui-guest.py",
    "linux-desktops.py",
    "native_input.py",
    "social-fixture.py",
)


def git(*args):
    return subprocess.check_output(
        ["git", "--no-replace-objects", "-C", str(ROOT), *args],
        stderr=subprocess.PIPE, timeout=6,
    )


def source_files(commit):
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("Supply the full reviewed commit SHA")
    if git("rev-parse", "--verify", commit + "^{commit}").decode().strip() != commit:
        raise ValueError("The supplied SHA must identify the commit itself")
    listing = git("ls-tree", commit, "--", *GUEST_FILES).decode().splitlines()
    files = {}
    for row in listing:
        record, path = row.split("\t", 1)
        mode, kind, blob = record.split()
        if path not in GUEST_FILES or kind != "blob" or mode not in ("100644", "100755"):
            raise ValueError("The committed guest worker must contain regular source files")
        files[path] = git("cat-file", "blob", blob)
    if set(files) != set(GUEST_FILES):
        raise ValueError("The committed guest worker is missing a dependency")
    return files


def bundle_bytes(commit, files):
    contents = {**files, "SOURCE_COMMIT": (commit + "\n").encode()}
    manifest = "".join(f"{hashlib.sha256(value).hexdigest()}  {name}\n"
                       for name, value in sorted(contents.items()))
    contents["SHA256SUMS"] = manifest.encode()
    archive = io.BytesIO()
    with gzip.GzipFile(fileobj=archive, mode="wb", filename="", mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode="w", format=tarfile.USTAR_FORMAT) as stream:
            for name, value in sorted(contents.items()):
                member = tarfile.TarInfo(name)
                member.size = len(value)
                member.mode = 0o600
                stream.addfile(member, io.BytesIO(value))
    return archive.getvalue()


def publish(output, data):
    directory = private_workspace_directory(output.parent)
    with NamedTemporaryFile(dir=directory, prefix=".guest-bundle-", delete=False) as staging:
        pending = Path(staging.name)
        try:
            staging.write(data)
            staging.flush()
            os.fsync(staging.fileno())
            os.link(pending, output)
        finally:
            pending.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", required=True, help="Full reviewed source commit SHA")
    parser.add_argument("--output", required=True, type=Path, help="New archive in an existing private directory")
    args = parser.parse_args()
    try:
        data = bundle_bytes(args.commit, source_files(args.commit))
        publish(args.output, data)
    except (OSError, ValueError, subprocess.SubprocessError):
        parser.exit(1, "Guest bundle not written. Check the exact reviewed commit and unused private output path.\n")
    print(json.dumps({"commit": args.commit, "sha256": hashlib.sha256(data).hexdigest(), "source_files": len(GUEST_FILES)}))


if __name__ == "__main__":
    main()
