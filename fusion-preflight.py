"""Read-only preflight for two owner-selected VMware Fusion guests."""
import argparse
import hashlib
import json
import os
import platform
import plistlib
import stat
import re
from pathlib import Path
import subprocess

VMRUN = Path("/Applications/VMware Fusion.app/Contents/Library/vmrun")
VMCLI = VMRUN.with_name("vmcli")
MACOS_INFO = Path("/System/Library/CoreServices/SystemVersion.plist")
FUSION_INFO = VMRUN.parents[1] / "Info.plist"


def fusion_host_preflight():
    """Read host and Fusion versions without launching either runtime."""
    def versions(path, version_key, build_key):
        try:
            with path.open("rb") as source:
                info = plistlib.load(source)
            version, build = info.get(version_key), info.get(build_key)
        except (AttributeError, OSError, ValueError, plistlib.InvalidFileException):
            return None, None
        return (
            version if isinstance(version, str) and re.fullmatch(r"\d+(?:\.\d+){1,3}", version) else None,
            build if isinstance(build, str) and re.fullmatch(r"[A-Za-z0-9]{1,20}", build) else None,
        )

    system = platform.system()
    architecture = platform.machine()
    macos, mac_build = versions(MACOS_INFO, "ProductVersion", "ProductBuildVersion")
    fusion, fusion_build = versions(FUSION_INFO, "CFBundleShortVersionString", "CFBundleVersion")
    support = "unverified"
    if system != "Darwin":
        support = "incompatible_platform"
    elif (architecture == "arm64" and macos and mac_build and fusion and fusion_build
          and macos.startswith("15.") and (fusion == "13.6" or fusion.startswith("13.6."))):
        # Broadcom KB 315635 lists this version family. It does not certify an individual build.
        support = "documented_family"
    return {"system": system, "architecture": architecture, "macos": macos, "macos_build": mac_build,
            "fusion": fusion, "fusion_build": fusion_build, "support": support}


def host_compatibility_report(hardware):
    """Report observed VMware compatibility without opening a guest or the Fusion CLI."""
    host = fusion_host_preflight()
    signature = "unavailable"
    fusion = host["fusion"]
    if host["system"] == "Darwin" and fusion and host["fusion_build"]:
        app = FUSION_INFO.parents[1]
        signature = "unverified"
        requirement = ('=anchor apple generic and identifier "com.vmware.fusion" '
                       'and certificate leaf[subject.OU] = "EG7KH642X6"')
        try:
            if app.resolve(strict=True) == app:
                signed = subprocess.run(
                    ["/usr/bin/codesign", "--verify", "--strict", "-R", requirement, str(app)],
                    capture_output=True, timeout=5,
                )
                if signed.returncode == 0:
                    signature = "verified"
        except (OSError, subprocess.SubprocessError):
            pass

    maximum = None
    if signature == "verified":
        # Broadcom KB 315655 lists these virtual hardware versions by Fusion family.
        if re.match(r"^13\.6(?:\.|$)", fusion):
            maximum = 21
        elif re.match(r"^26\.0(?:\.|$)", fusion):
            maximum = 22
    hardware_status = "not_selected"
    if hardware is not None:
        hardware_status = ("unverified" if maximum is None else
                           "above_documented_maximum" if hardware > maximum else "within_documented_maximum")

    state = "unverified"
    if host["support"] == "incompatible_platform" or hardware_status == "above_documented_maximum":
        state = "incompatible"
    elif (host["support"] == "documented_family" and signature == "verified"
          and hardware_status in {"not_selected", "within_documented_maximum"}):
        state = "documented_family"
    return {"host": host, "fusion_signature": signature, "state": state,
            "virtual_hardware": {"requested": hardware, "documented_maximum": maximum, "status": hardware_status},
            "exact_host_build_support_verified": False,
            "guest_boot": "not_attempted", "launch_authorized": False}


def running_vm_paths(listing):
    header, *lines = listing.splitlines()
    if header != f"Total running VMs: {len(lines)}":
        raise ValueError("Unexpected vmrun inventory output")
    entries = [Path(line) for line in lines]
    if any(not path.is_absolute() or path.suffix != ".vmx" for path in entries):
        raise ValueError("Unexpected VM path in inventory")
    running = {path.resolve() for path in entries}
    if len(running) != len(entries):
        raise ValueError("Inventory contains duplicate guest paths")
    return running


def verify_pair(first, second, listing):
    selected = [Path(item).resolve() for item in (first, second)]
    if any(path.suffix != ".vmx" for path in selected) or selected[0] == selected[1]:
        raise ValueError("Select two distinct VM configuration files")
    running = running_vm_paths(listing)
    if any(path not in running for path in selected):
        raise ValueError("Both selected guests must be running")
    assignments = {
        name: hashlib.sha256(str(path).encode()).hexdigest()
        for name, path in zip(("alpha", "beta"), selected)
    }
    return {
        "assignments": assignments,
        "workspaces": [{"workspace": name, "inventory_id": inventory_id,
                        "fusion_guest_running": True}
                       for name, inventory_id in assignments.items()],
        "input_endpoint_verified": False,
        "provider_binding_verified": False,
    }


def runtime_gates(first, second, volume=None):
    folder = volume / "Parallel Browser VMs" if volume else None
    mounted = volume is not None and volume.is_mount()
    folder_present = mounted and folder.is_dir() and not folder.is_symlink()
    runtime_present = VMRUN.is_file() and os.access(VMRUN, os.X_OK)
    guest_paths = [Path(item).resolve() if item else None for item in (first, second)]
    alias = guest_paths[0] is not None and guest_paths[0] == guest_paths[1]
    running = None
    if runtime_present:
        try:
            listing = subprocess.run([str(VMRUN), "-T", "fusion", "list"], check=True,
                                     capture_output=True, text=True, timeout=10).stdout
            running = running_vm_paths(listing)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    guests = {}
    for slot, path in zip(("alpha", "beta"), guest_paths):
        if path is None:
            state = "not_selected"
        elif alias:
            state = "aliased"
        elif (path.suffix != ".vmx" or not folder_present
              or not path.is_relative_to(folder.resolve()) or not path.is_file()):
            state = "not_verified_in_dedicated_folder"
        elif running is None:
            state = "inventory_unavailable"
        else:
            state = "running" if path in running else "not_running"
        guests[slot] = state
    return {
        "runtime": "present" if runtime_present else "missing_or_not_executable",
        "host": {"architecture": platform.machine(), "macos": platform.mac_ver()[0],
                 "compatibility": "unverified",
                 "prerequisite": "Official support for the exact host and selected Fusion build."},
        "storage": {"mounted": mounted, "folder_present": folder_present,
                    "root_writable_hint": mounted and os.access(volume, os.W_OK),
                    "write_readback_verified": False,
                    "prerequisite": "Approved write/readback inside the dedicated Parallel Browser VMs folder."},
        "guests": guests,
        "ready": False,
        "input_dispatched": False,
    }


def review_vmx_configuration(path, expected):
    """Summarize selected declarations without exposing values or following paths."""
    unknown = {"network": "unconfirmed", "shared_folders": "unconfirmed"}
    limit = 1024 * 1024
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            observed = os.fstat(source.fileno())
            if (not stat.S_ISREG(observed.st_mode) or observed.st_nlink != 1
                    or not os.path.samestat(expected, observed) or observed.st_size > limit):
                return unknown
            raw = source.read(limit + 1)
        if len(raw) > limit:
            return unknown
        lines = raw.decode("utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        return unknown

    settings = {}
    for line in lines:
        key, separator, value = line.partition("=")
        device, dot, field = key.strip().lower().partition(".")
        if not dot or not re.fullmatch(r"(ethernet|sharedfolder)[0-9]+", device):
            continue
        network_device = device.startswith("ethernet")
        fields = ("present", "connectiontype", "vnet") if network_device else ("present", "enabled", "hostpath")
        if field not in fields:
            continue
        assignment = re.fullmatch(r'\s*"([^"]*)"\s*(?:#.*)?', value)
        group = settings.setdefault(device, {})
        if not separator or assignment is None or field in group:
            return unknown
        group[field] = assignment[1].lower()

    adapters = [fields for device, fields in settings.items()
                if device.startswith("ethernet") and fields.get("present") != "false"]
    if any(adapter.get("present") == "true" and adapter.get("connectiontype") in {"nat", "bridged"}
           for adapter in adapters):
        network = "other_network_declared"
    elif adapters and all(adapter.get("present") == "true" and adapter.get("connectiontype") == "hostonly"
                          and adapter.get("vnet") in (None, "", "vmnet1") for adapter in adapters):
        network = "host_only_declared"
    else:
        network = "unconfirmed"
    shares = [fields for device, fields in settings.items() if device.startswith("sharedfolder")
              and fields.get("present") != "false" and fields.get("enabled") != "false"]
    if any(share.get("enabled") == "true" for share in shares):
        sharing = "share_enabled_declared"
    elif any(share.get("hostpath") or share.get("present") == "true" for share in shares):
        sharing = "share_needs_review"
    else:
        sharing = "no_enabled_share_declared"
    return {"network": network, "shared_folders": sharing}


def staged_lanes(volume, selected):
    """Check selected files on the approved mount without calling Fusion."""
    slots = ("alpha", "beta")
    if len(selected) not in (1, 2):
        raise ValueError("Select Alpha's staged configuration and optionally Beta's")
    paths = tuple(Path(item) for item in selected)
    folder = volume / "Parallel Browser VMs"
    mounted = storage_available = False
    device = None
    try:
        mounted = volume.is_absolute() and volume.is_mount()
        if mounted and folder.is_dir() and folder.resolve(strict=True) == folder:
            device = folder.stat().st_dev
            storage_available = device == volume.stat().st_dev
    except OSError:
        pass
    states = dict.fromkeys(slots, "unconfigured")
    review = {}
    for slot, path in zip(slots, paths):
        if not storage_available:
            state = "storage_unavailable"
        elif (not path.is_absolute() or path.suffix != ".vmx" or path.parent.suffix != ".vmwarevm"
              or path.parent.parent != folder):
            state = "invalid_path"
        elif len(paths) == 2 and paths[0].parent == paths[1].parent:
            state = "aliased"
        else:
            try:
                config = path.resolve(strict=True)
                info = config.stat() if config == path else None
                valid = (info is not None and stat.S_ISREG(info.st_mode)
                         and info.st_nlink == 1 and info.st_dev == device)
            except FileNotFoundError:
                state = "missing"
            except OSError:
                state = "unreadable"
            else:
                state = "staged" if valid else "invalid_path"
                if valid:
                    review[slot] = review_vmx_configuration(config, info)
        states[slot] = state
    return {"source": "fusion_staging", "workspaces": states, "configuration_review": review, "ready": False,
            "guest_inventory_queried": False, "launch_authorized": False,
            "setup": {"runtime": "present" if os.access(VMRUN, os.X_OK) else "missing_or_not_executable",
                      "storage": {"mount_selected": True, "mounted": mounted,
                                  "folder_present": storage_available}}}


def vmcli_field(path, module, command, field):
    try:
        reply = subprocess.run([str(VMCLI), str(path), module, command, "--format", "json"],
                               capture_output=True, text=True, timeout=2.5)
        if reply.returncode == 0:
            fields = json.loads(reply.stdout, object_pairs_hook=list)
            if isinstance(fields, list):
                values = [item[1] for item in fields if type(item) is tuple and item[0] == field]
                if len(values) == 1:
                    return values[0]
    except (OSError, subprocess.SubprocessError, UnicodeError, ValueError):
        pass
    return None


def staged_vmcli_status(volume, selected):
    """Read power and VMware Tools for staged paths using the installed signed CLI."""
    states = staged_lanes(volume, selected)["workspaces"]
    staged = {slot: path for slot, path in zip(states, selected) if states[slot] == "staged"}
    result = {slot: dict.fromkeys(("power", "tools"), "unavailable" if slot in staged else "unconfigured")
              for slot in states}
    if not staged:
        return result
    try:
        signature = subprocess.run(
            ["/usr/bin/codesign", "--verify", "--strict", "-R",
             '=anchor apple generic and certificate leaf[subject.OU] = "EG7KH642X6"', str(VMCLI)],
            capture_output=True, timeout=4,
        )
        if signature.returncode != 0:
            return result
    except (OSError, subprocess.SubprocessError):
        return result

    for slot, path in staged.items():
        power = vmcli_field(path, "Power", "query", "PowerState")
        if type(power) is str and power in {"off", "on", "paused", "suspended"}:
            result[slot]["power"] = power
            if power in {"on", "off"}:
                running = vmcli_field(path, "Tools", "Query", "running")
                if running is True and power == "on":
                    result[slot]["tools"] = "running"
                elif running is False:
                    result[slot]["tools"] = "not_running"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--runtime-gates", action="store_true")
    modes.add_argument("--host-compatibility", action="store_true",
                       help="Read macOS and Fusion compatibility without invoking Fusion or a guest")
    parser.add_argument("--virtual-hardware", type=int, help="Compare a proposed VMware hardware version")
    parser.add_argument("--storage-volume", type=Path, help="Approved external mount point")
    parser.add_argument("alpha", nargs="?")
    parser.add_argument("beta", nargs="?")
    args = parser.parse_args()
    if args.virtual_hardware is not None and (not args.host_compatibility or args.virtual_hardware < 1):
        parser.error("--virtual-hardware requires --host-compatibility and a positive version")
    if args.host_compatibility:
        if args.storage_volume is not None or args.alpha is not None or args.beta is not None:
            parser.error("Run --host-compatibility without storage, VM paths or runtime options")
        report = host_compatibility_report(args.virtual_hardware)
        print(json.dumps(report, indent=2))
        return {"documented_family": 0, "incompatible": 2, "unverified": 3}[report["state"]]
    if args.runtime_gates:
        print(json.dumps(runtime_gates(args.alpha, args.beta, args.storage_volume), indent=2))
        return 1
    if args.alpha is None or args.beta is None:
        parser.error("Provide both VM paths or use --runtime-gates")
    try:
        result = subprocess.run(
            [str(VMRUN), "-T", "fusion", "list"], check=True,
            capture_output=True, text=True, timeout=10,
        )
        print(json.dumps(verify_pair(args.alpha, args.beta, result.stdout)))
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Fusion preflight unavailable: {type(error).__name__}\n")


if __name__ == "__main__":
    raise SystemExit(main())
