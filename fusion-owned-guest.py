"""Run one authorized Linux Chromium fixture with its private HTTPS endpoint."""
import argparse
import ctypes
import json
import os
from os import geteuid
from pathlib import Path
import platform
import re
import runpy
import shutil
import subprocess

from guest_fixture_store import check_private_file, inspect_fixture_profile, private_workspace_directory, profile_scope


DESKTOP_TOOLS = ("Xvfb", "xauth", "xdpyinfo", "xdotool")
SNAP = Path("/usr/bin/snap")
CHROMIUM = Path("/snap/bin/chromium")
CHROMIUM_MOUNT = Path("/snap/chromium/current")


def chromium_package():
    """Check the installed Snap and selected revision without starting Chromium."""
    if not CHROMIUM.is_file() or not os.access(CHROMIUM, os.X_OK):
        return "launcher_missing"
    try:
        if CHROMIUM.resolve(strict=True) != SNAP.resolve(strict=True):
            return "launcher_unconfirmed"
        listing = subprocess.run([str(SNAP), "list", "chromium"], capture_output=True, text=True,
                                 env={**os.environ, "LC_ALL": "C"}, timeout=4, check=True)
        lines = listing.stdout.splitlines()
        header = lines[0].split() if lines else []
        rows = [line.split() for line in lines[1:] if line.strip()]
        if header != ["Name", "Version", "Rev", "Tracking", "Publisher", "Notes"] or len(rows) != 1 or len(rows[0]) != 6:
            return "installation_unconfirmed"
        name, _, revision, _, publisher, notes = rows[0]
        if (name != "chromium" or not re.fullmatch(r"[1-9][0-9]*", revision)
                or not re.fullmatch(r"canonical(?:✓|\*\*)?", publisher.lower()) or notes not in ("-", "held")):
            return "installation_not_eligible"
        if (CHROMIUM_MOUNT.resolve(strict=True) != CHROMIUM_MOUNT.parent / revision
                or not (CHROMIUM_MOUNT / "meta/snap.yaml").is_file()):
            return "selected_revision_unconfirmed"
    except (OSError, subprocess.SubprocessError, UnicodeError, RuntimeError):
        return "installation_unconfirmed"
    return "installed"


def guest_preflight(args, service, worker):
    missing = [name for name in DESKTOP_TOOLS if shutil.which(name) is None]
    if geteuid() == 0:
        missing.append("unprivileged_guest_user")
    try:
        ctypes.CDLL("libX11.so.6")
    except OSError:
        missing.append("libX11.so.6")
    browser = chromium_package()
    variant = {"alpha": "mixed-a", "beta": "mixed-b"}[args.workspace]
    try:
        directory = private_workspace_directory(args.workspace_data)
        if not os.access(directory, os.W_OK | os.X_OK):
            raise PermissionError("Guest fixture directory is not writable")
        profile = inspect_fixture_profile(directory, variant, args.inventory_id, args.endpoint_id,
                                          worker["MIXED_TEXT"][variant])
    except (OSError, ValueError):
        profile = "unavailable_or_crossed"
    try:
        service["server_tls_context"](args.cert, args.key, args.client_ca)
        tls = "configured"
    except (OSError, ValueError):
        tls = "unavailable"
    ready = not missing and browser == "installed" and profile in ("empty", "blank", "saved") and tls == "configured"
    return {"workspace": args.workspace, "platform": "linux", "chromium_package": browser,
            "workflow_mode": "api_save" if args.api_save else "gui_fallback",
            "missing_desktop_dependencies": missing, "workspace_data": profile, "tls_material": tls,
            "ready_for_launch_checks": ready, "browser_and_display_verified": False}


def load_enrollment(path):
    directory = private_workspace_directory(path)
    files = {"cert": directory / "server.pem", "key": directory / "server.key", "client_ca": directory / "client.pem"}
    for file in (*files.values(), directory / "worker.json"):
        fd = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            check_private_file(fd)
            if file.name == "worker.json":
                data = stream.read(4097)
                if len(data) > 4096:
                    raise ValueError("Enrollment configuration is too large")
                identity = json.loads(data)
    if (not isinstance(identity, dict) or set(identity) != {"workspace", "inventory_id", "endpoint_id", "address", "port"}
            or identity["workspace"] not in ("alpha", "beta") or type(identity["address"]) is not str
            or type(identity["port"]) is not int or not 1 <= identity["port"] <= 65535):
        raise ValueError("Invalid guest enrollment configuration")
    variant = {"alpha": "mixed-a", "beta": "mixed-b"}[identity["workspace"]]
    profile_scope(variant, identity["inventory_id"], identity["endpoint_id"])
    identity["bind"] = identity.pop("address")
    return {**identity, **files}


def main():
    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--enrollment", type=Path, help="Private guest directory from the paired fixture enrollment")
    parser.add_argument("--workspace", choices=("alpha", "beta"))
    parser.add_argument("--inventory-id")
    parser.add_argument("--endpoint-id")
    parser.add_argument("--workspace-data", type=Path, required=True,
                        help="Existing private directory in this guest for its saved synthetic fixture")
    parser.add_argument("--bind")
    parser.add_argument("--port", type=int)
    parser.add_argument("--cert", type=Path)
    parser.add_argument("--key", type=Path)
    parser.add_argument("--client-ca", type=Path)
    parser.add_argument("--api-save", action="store_true",
                        help="Let the guest API save this lane's exact synthetic fixture")
    parser.add_argument("--preflight", action="store_true",
                        help="Check guest prerequisites without starting a browser, display or listener")
    args = parser.parse_args()
    required = (args.workspace, args.inventory_id, args.endpoint_id, args.port, args.cert, args.key, args.client_ca)
    if args.enrollment is not None:
        if any(value is not None for value in (*required, args.bind)):
            parser.error("Use the guest enrollment or explicit route and TLS arguments")
        try:
            vars(args).update(load_enrollment(args.enrollment))
        except (OSError, ValueError):
            parser.error("Check the private guest enrollment directory and files")
    elif any(value is None for value in required):
        parser.error("Provide the guest enrollment or all explicit route and TLS arguments")
    if args.bind is None:
        args.bind = "127.0.0.1"
    if platform.system() != "Linux":
        if args.preflight:
            print(json.dumps({"workspace": args.workspace, "platform": "unsupported",
                              "ready_for_launch_checks": False, "browser_and_display_verified": False}))
            return 2
        parser.error("The owned Chromium worker requires an authorized Linux guest")
    if not 0 <= args.port <= 65535 or not args.inventory_id.strip() or not args.endpoint_id.strip():
        parser.error("Provide an exact port, inventory ID and endpoint ID")
    service = runpy.run_path(str(here / "fusion-guest-status.py"))
    try:
        bind = service["binding_address"](args.bind)
    except (argparse.ArgumentTypeError, OSError, ValueError) as error:
        parser.error(str(error))
    display = runpy.run_path(str(here / "linux-desktops.py"))
    worker = runpy.run_path(str(here / "gui-guest.py"), init_globals=display)
    variant = {"alpha": "mixed-a", "beta": "mixed-b"}[args.workspace]
    preflight = guest_preflight(args, service, worker)
    if args.preflight or not preflight["ready_for_launch_checks"]:
        print(json.dumps(preflight), flush=True)
        return 0 if preflight["ready_for_launch_checks"] else 2
    workspace_data = private_workspace_directory(args.workspace_data)

    def serve(port, proof, manifest, dispatch, capture_frame):
        base = f"http://127.0.0.1:{port}/fixture-api"
        identity = {"workspace": args.workspace, "inventory_id": args.inventory_id,
                    "endpoint_id": args.endpoint_id, "session_id": manifest["session_id"]}
        def run(actions, *, observe_hold=None):
            return worker["run_fixture_input"](
                base, variant, proof, lambda action: dispatch(action, observe_hold=observe_hold), actions,
            )

        with service["fixture_server"]((bind, args.port), args.cert,
                                       args.key, args.client_ca, identity=identity, fixture_port=port,
                                       api_first=True, proof=proof, run_fixture_input=run,
                                       capture_frame=capture_frame, browser_clock=True, observe_holds=True,
                                       boot_id=service["linux_boot_id"]) as server:
            print(f"https://{bind}:{server.server_port}/v1/fixture/capabilities", flush=True)
            server.serve_forever()

    try:
        worker["guest_main"](variant, (here / "social-fixture.py").read_text(),
                             (here / "native_input.py").read_text(), serve_fixture=serve,
                             workspace_data=(str(workspace_data), args.inventory_id, args.endpoint_id),
                             api_save=args.api_save)
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, f"Could not start the owned Chromium guest worker: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
