import argparse
from compression import zstd
from contextlib import ExitStack
from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
from subprocess import check_output, run
from tempfile import TemporaryDirectory
import plistlib
import re
import secrets
import signal
import struct
import sys
import time

from owner_receipts import ReceiptStore, paired_host_overlap
from owner_reopen import run_owner_lanes

parser = argparse.ArgumentParser(description="Boot a disposable, networkless Ubuntu Alpha graphical fixture.")
parser.add_argument("iso", type=Path, help="Staged Ubuntu 24.04.5 Desktop ARM64 ISO")
mode = parser.add_mutually_exclusive_group()
mode.add_argument("--pair", action="store_true", help="Run Alpha and Beta with synchronized guest input")
mode.add_argument("--persist-pair", action="store_true",
                  help="Test two guests and reopen their separate temporary state on the approved ISO volume")
mode.add_argument("--verify-only", action="store_true", help="Check the image and exit before creating a VM")
parser.add_argument("--owner-session", type=Path, help=argparse.SUPPRESS)
parser.add_argument("--staged-launch", action="store_true", help=argparse.SUPPRESS)
args = parser.parse_args()
if args.staged_launch and args.owner_session is None:
    parser.error("Staged launch requires an owner session.")
if args.owner_session is not None:
    if (not (args.pair or args.persist_pair) or not args.owner_session.is_dir()
            or args.owner_session.resolve() != args.owner_session):
        parser.error("Owner sessions require a two-guest mode and a canonical session directory.")

def stop_requested(_signal, _frame):
    sys.exit(143)

signal.signal(signal.SIGTERM, stop_requested)
ISO = args.iso
ISO_NAME = "ubuntu-24.04.5-desktop-arm64.iso"
ISO_DIGEST = "2be09ca883921bff6d8e6b0bfbafd13e32436553b7086f33bce3a4c5bad8bd14"
SOURCES = Path(__file__).resolve().parent


def archive_records(blob):
    off = 0
    while blob[off:off+6] == b"070701":
        n = int(blob[off+94:off+102], 16)
        size = int(blob[off+54:off+62], 16)
        name = blob[off+110:off+109+n].decode()
        start = (off+110+n+3)&~3
        yield name, blob[start:start+size]
        off = (start+size+3)&~3
        if name == "TRAILER!!!":
            return off


def original_order(initrd):
    iterator = archive_records(initrd)
    try:
        while True:
            next(iterator)
    except StopIteration as end:
        offset = end.value
    while initrd[offset:offset+1] == b"\0":
        offset += 1
    return next(body for name, body in archive_records(zstd.decompress(initrd[offset:]))
                if name == "scripts/casper-bottom/ORDER")


def overlay(out, entries):
    def pad():
        out.write(b"\0" * (-out.tell() % 4))
    pad()
    for i, (name, mode, body) in enumerate([*entries, ("TRAILER!!!", 0, b"")], 1):
        name = name.encode() + b"\0"
        fields = (i, mode, 0, 0, 1, 0, len(body), 0, 0, 0, 0, len(name), 0)
        out.write(b"070701" + b"".join(f"{v:08x}".encode() for v in fields))
        out.write(name)
        pad()
        out.write(body)
        pad()


def extract(member):
    return check_output(["/usr/bin/tar", "-xOf", str(ISO), member], timeout=35)


if ISO.name != ISO_NAME or not ISO.is_file() or ISO.is_symlink():
    parser.error("Select the exact, non-aliased Ubuntu ARM64 ISO.")
with ISO.open("rb") as media:
    if hashlib.file_digest(media, "sha256").hexdigest() != ISO_DIGEST:
        parser.error("Ubuntu ISO does not match the pinned authenticated Canonical checksum.")
print("Ubuntu ARM64 ISO digest verified", flush=True)
if args.verify_only:
    sys.exit(0)
def stage_guest(root, lane, kernel, initrd, order, previous=None):
    root.mkdir(mode=0o700)
    (root / "Image").write_bytes(kernel)
    key = secrets.token_bytes(32)
    (root / "key").write_bytes(key)
    (root / "key").chmod(0o600)
    if previous is not None:
        prior = (previous / lane / "key").read_bytes()
        if key == prior:
            raise RuntimeError("Guest key was reused")
        (root / "previous-key").write_bytes(prior)
        (root / "previous-key").chmod(0o600)
    unit = b"""[Unit]
Description=Owned Alpha graphical fixture
After=systemd-user-sessions.service
[Service]
ExecStart=/usr/bin/python3 /etc/parallel-alpha-gui.py serve
StandardOutput=journal+console
StandardError=journal+console
[Install]
WantedBy=multi-user.target
"""
    hook = b"""#!/bin/sh
case "$1" in prereqs) exit 0 ;; esac
set -e
root="${rootmnt:-/root}"
cp /parallel-alpha-gui.py "$root/etc/parallel-alpha-gui.py"
cp /parallel-alpha-key "$root/etc/parallel-alpha-key"
cp /parallel-lane "$root/etc/parallel-lane"
if [ -f /parallel-persistent ]; then
    cp /parallel-persistent "$root/etc/parallel-persistent"
fi
chmod 0600 "$root/etc/parallel-alpha-key"
cp /parallel-alpha-gui.service "$root/etc/systemd/system/parallel-alpha-gui.service"
mkdir -p "$root/etc/systemd/system/multi-user.target.wants"
ln -s ../parallel-alpha-gui.service "$root/etc/systemd/system/multi-user.target.wants/parallel-alpha-gui.service"
"""
    with (root / "initrd").open("xb") as out:
        out.write(initrd)
        overlay(out, [
            ("parallel-alpha-gui.py", 0o100600, (SOURCES/"avf-alpha-gui.py").read_bytes()),
            ("parallel-alpha-key", 0o100600, key),
            ("parallel-lane", 0o100644, lane.encode()),
            *([("parallel-persistent", 0o100644, b"yes")] if args.persist_pair else []),
            ("parallel-alpha-gui.service", 0o100644, unit),
            ("scripts/casper-bottom/99parallelalphagui", 0o100755, hook),
            ("scripts/casper-bottom/ORDER", 0o100644, order + b'\n/scripts/casper-bottom/99parallelalphagui "$@"\n'),
        ])


def test_guest(binary, root, lane, state, reopening):
    command = [str(binary), str(root), str(ISO), lane]
    if args.pair or args.persist_pair:
        command.append("--pair")
    if args.owner_session is not None:
        command.extend(["--owner-session", str(args.owner_session)])
    if state is not None:
        command.extend(["--state-dir", str(state / lane)])
    if reopening:
        command.append("--reopen")
    result = run(command, capture_output=True, text=True, timeout=190 if args.owner_session is not None else 150)
    print(result.stdout, end="")
    if result.returncode == 0:
        if reopening:
            if (f"workspace={lane} prior_session_input_denied=true" not in result.stdout
                    or f"workspace={lane} exact_guest_owned_file_readback=true" not in result.stdout):
                raise RuntimeError(f"{lane} missing exact reopen evidence")
        elif args.owner_session is not None and (args.owner_session / "run-mixed").is_file():
            if lane == "alpha":
                if ("workspace=alpha api_save_and_post_write_gui_denial_verified=true" not in result.stdout
                        or "workspace=alpha guest_event=" in result.stdout):
                    raise RuntimeError("Alpha did not complete the API-only save")
            elif ("workspace=beta api_unsupported_no_write_verified=true" not in result.stdout
                  or "workspace=beta guest_event=key-up" not in result.stdout):
                raise RuntimeError("Beta did not complete the verified GUI fallback")
        for label in (("before",) if reopening else ("before", "after")):
            image = root / (label + ".png")
            if struct.unpack(">II", image.read_bytes()[16:24]) != (640, 480):
                raise RuntimeError(f"{lane} guest PNG dimensions did not match")
        print(f"{lane} guest PNG dimensions validated")
    else:
        log = root / "console.log"
        if log.exists():
            console = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", log.read_text(errors="replace"))
            for line in console.splitlines():
                if re.search(r"Owned Alpha|parallel-alpha|^\(EE\)|RuntimeError:|TypeError:|AttributeError:|Gtk-WARNING", line) and len(line) < 230:
                    print(line)
    return result.returncode


with ExitStack() as stack:
    root = Path(stack.enter_context(TemporaryDirectory(prefix="owned-avf-ui-")))
    state = None
    if args.persist_pair:
        # Only the two newly created lane directories are shared with guests.
        state = Path(stack.enter_context(TemporaryDirectory(prefix=".owned-avf-state-", dir=ISO.parent.resolve())))
    image = extract("casper/vmlinuz")
    assert image[:8] == b"MZ\0\0zimg" and image[24:56].split(b"\0")[0] == b"zstd"
    offset, size = struct.unpack_from("<II", image, 8)
    assert 64 <= offset and 0 < size <= len(image)-offset
    kernel = zstd.decompress(image[offset:offset+size])
    assert kernel[56:60] == b"ARMd"
    initrd = extract("casper/initrd")
    order = original_order(initrd)
    assert b"99casperboot" in order
    lanes = ("alpha", "beta") if args.pair or args.persist_pair else ("alpha",)
    if state is not None:
        for lane in lanes:
            (state / lane).mkdir(mode=0o700)
    entitlements = root / "entitlements.plist"
    entitlements.write_bytes(plistlib.dumps({"com.apple.security.virtualization": True}))
    binary = root / "guest-probe"
    run(["/usr/bin/swiftc", str(SOURCES / "avf-alpha-gui.swift"), "-o", str(binary)], check=True, timeout=25)
    run(["/usr/bin/codesign", "--sign", "-", "--entitlements", str(entitlements), str(binary)], check=True, timeout=10)
    first = root / "first"

    def stage_round(phase, previous=None):
        phase.mkdir(mode=0o700)
        for lane in lanes:
            stage_guest(phase / lane, lane, kernel, initrd, order, previous)
        message = "Reopening two isolated guests" if previous else f"Prepared {len(lanes)} isolated guest fixture(s)"
        print(message, flush=True)

    def test_round(phase, previous=None):
        stage_round(phase, previous)
        with ThreadPoolExecutor(max_workers=len(lanes)) as workers:
            futures = [workers.submit(test_guest, binary, phase / lane, lane, state, previous is not None)
                       for lane in lanes]
            finished = all([f.result() == 0 for f in futures])
        if finished and len(lanes) == 2 and previous is None:
            try:
                bounds = paired_host_overlap(phase / "alpha", phase / "beta")
            except (OSError, ValueError):
                print("The paired guest input overlap could not be verified.", flush=True)
                return False
            print(f"Verified guest overlap lower bounds in ms: {bounds}", flush=True)
        return finished

    def verify_lane(lane):
        expected = lane + " private guest input"
        folder = state / lane
        proof = folder / "proof"
        if ({path.name for path in folder.iterdir()} != {"proof"} or proof.is_symlink()
                or not proof.is_file() or proof.stat().st_size != len(expected)):
            raise RuntimeError(f"{lane} persistent file missing, crossed, or changed")
        marker = proof.read_text()
        if marker != expected:
            raise RuntimeError(f"{lane} persisted marker did not match")
        print(f"{lane} independent host readback verified", flush=True)
        return marker

    if args.owner_session is not None:
        receipts = ReceiptStore.for_worker(args.owner_session)
        stage_round(first)
        second = root / "reopen"
        second.mkdir(mode=0o700)

        def reopen_lane(lane):
            stage_guest(second / lane, lane, kernel, initrd, order, first)
            return test_guest(binary, second / lane, lane, state, True) == 0

        verified = run_owner_lanes(
            args.owner_session, lanes,
            lambda lane: test_guest(binary, first / lane, lane, state, False) == 0,
            reopen_lane, verify_lane,
            archive=receipts.record if receipts is not None else None,
            launch_window=150 if args.staged_launch else None,
        )
        sys.exit(0 if verified == set(lanes) else 1)

    if not test_round(first):
        sys.exit(1)
    if state is not None:
        for lane in lanes:
            verify_lane(lane)
        if not test_round(root / "reopen", previous=first):
            sys.exit(1)
        for lane in lanes:
            verify_lane(lane)
        print("Both authenticated guest readbacks survived full restart with fresh keys", flush=True)
