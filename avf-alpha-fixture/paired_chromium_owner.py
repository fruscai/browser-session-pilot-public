"""Open the owner dashboard for already approved and running Chromium guests."""
import argparse
from contextlib import closing, contextmanager
import json
from pathlib import Path
import runpy
import signal
import sqlite3
from threading import Event

from codex_binding import Denied, Registry
from codex_stdio import paired_owner_view
from owner_fusion_inventory import check_fusion_inventory, check_fusion_registration
from owner_pairing import approve_owner_pairing, check_owner_chat_tools, check_owner_chats, ensure_registry_path, pairing_destination
from owner_provider import dedicated_profile, load_chat_assignments, private_path, private_provider_process
from owner_routes import prepare_routes
from owner_status_check import DiagnosticConfigError


@contextmanager
def chromium_owner(home, authority, guest_config, pairing_db, *, evidence_dir=None, manage_pairings=False,
                   reopen_capture=None, reopen_review=None, require_distinct_boots=False, fusion_inventory=None):
    with private_provider_process(home, reduced_tools=True) as process:
        with paired_owner_view(process, authority, guest_config, pairing_db,
                               enable_fixture_api=True, enable_fixture_input=True,
                               browser_workflow_dir=home, browser_evidence_dir=evidence_dir,
                               require_owner_pairing=True, manage_pairings=manage_pairings,
                               browser_reopen_capture=reopen_capture, browser_reopen_review=reopen_review,
                               require_distinct_boots=require_distinct_boots,
                               fusion_inventory=fusion_inventory) as (server, _):
            yield server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex-home", help="Already authorized owner-only Codex profile")
    parser.add_argument("--authority", help="Exact authority in the saved guest pairings")
    parser.add_argument("--guest-status-config", help="Private config for the already running owned guests")
    parser.add_argument("--pairing-db", help="Private pairing database")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--pair", choices=("alpha", "beta"), help="Approve the selected configured Codex and guest route, then exit")
    modes.add_argument("--manage-pairings", action="store_true", help="Enable approval and revocation in the owner dashboard")
    modes.add_argument("--check-guest-routes", action="store_true", help="Verify already approved private guest endpoints without opening Codex")
    modes.add_argument("--check-fusion-registration", metavar="APPROVED_MOUNT", type=Path,
                       help="Read the selected staged VMs and power state from approved loopback Fusion inventory")
    modes.add_argument("--check-chats", metavar="ASSIGNMENTS", help="Read only the selected existing Codex chats without checking guests")
    modes.add_argument("--check-chat-tools", choices=("alpha", "beta"),
                       help="Run one diagnostic turn in the selected existing paired chat with all guest handlers disabled")
    modes.add_argument("--prepare-routes", metavar="OUTPUT", help="Prepare a new private guest route file without connecting")
    parser.add_argument("--enrolled-route", action="append", metavar="ROUTE", help="Generated owner route for one workspace")
    parser.add_argument("--chat-assignments", metavar="ASSIGNMENTS", help="Optional private exact chat map for --prepare-routes")
    parser.add_argument("--evidence-dir", help="Existing private directory for an owner-requested paired evidence file")
    parser.add_argument("--reopen-evidence", help="Original private input capture or mixed receipt for a read-only continuity check")
    parser.add_argument("--clock-allowances-us", nargs=2, type=int, metavar=("ALPHA", "BETA"),
                        help="Measured clock allowances for the saved input capture")
    parser.add_argument("--host-witness", type=Path, help="Private owner pointer receipt from the same run")
    parser.add_argument("--host-allowance-us", type=int, help="Measured clock allowance for the owner pointer receipt")
    parser.add_argument("--require-distinct-guest-boots", action="store_true",
                        help="Require two distinct reported Linux boots for the paired check or owner run")
    parser.add_argument("--fusion-inventory-config", help="Compare enrolled routes with the approved private Fusion inventory")
    args = parser.parse_args()
    if args.fusion_inventory_config is not None and any((args.pair, args.prepare_routes, args.check_chats, args.check_chat_tools)):
        parser.error("Use the Fusion inventory configuration with the guest route check or owner view")
    if args.require_distinct_guest_boots and any((args.pair, args.prepare_routes, args.check_chats, args.check_chat_tools,
                                                 args.check_fusion_registration)):
        parser.error("Distinct guest boots can be required in the owner view or the guest route check")
    if args.clock_allowances_us is not None:
        if args.reopen_evidence is None:
            parser.error("Clock review requires --reopen-evidence")
        if any(not 0 < value <= 2**53 - 1 for value in args.clock_allowances_us):
            parser.error("Use positive measured guest clock allowances in microseconds")
    if args.host_witness is not None and args.reopen_evidence is None:
        parser.error("Owner pointer review requires --reopen-evidence")
    if args.host_allowance_us is not None or (args.host_witness is not None and args.clock_allowances_us is not None):
        if args.host_witness is None or args.host_allowance_us is None or args.clock_allowances_us is None:
            parser.error("Supply the private host receipt and its allowance together with guest clock review")
        if not 0 < args.host_allowance_us <= 2**53 - 1:
            parser.error("Use a positive measured host clock allowance in microseconds")
    owner_args = (args.codex_home, args.authority, args.pairing_db)
    if args.prepare_routes is not None:
        if any(value is not None for value in (args.codex_home, args.pairing_db, args.guest_status_config,
                                               args.evidence_dir, args.reopen_evidence)):
            parser.error("Prepare routes using enrolled owner files and optional exact chat assignments")
        try:
            report = prepare_routes(args.prepare_routes, args.enrolled_route or (), authority=args.authority,
                                    chat_assignments=args.chat_assignments)
        except FileExistsError:
            parser.error("The route output already exists. Choose a new private filename")
        except (OSError, ValueError):
            parser.error("Could not prepare routes. Check the distinct private enrollments and exact workspace assignments")
        print(json.dumps(report), flush=True)
        return 0
    if args.enrolled_route is not None or args.chat_assignments is not None:
        parser.error("Use enrolled routes and optional chat assignments with --prepare-routes")
    if args.check_fusion_registration is not None:
        if args.fusion_inventory_config is None or any(value is not None for value in (
                *owner_args, args.guest_status_config, args.evidence_dir, args.reopen_evidence)):
            parser.error("Check Fusion registration using only the approved mount and private Fusion inventory configuration")
        try:
            report = check_fusion_registration(args.fusion_inventory_config, args.check_fusion_registration)
        except (OSError, ValueError):
            parser.error("Could not verify the approved mount, dedicated VM directory, inventory config or TLS file")
        print(json.dumps(report), flush=True)
        return 0 if set(report["fusion_registration"].values()) in (
            {"registered_powered_off"}, {"registered_powered_off", "unconfigured"}) else 1
    if args.check_chats is not None:
        if any(value is not None for value in (args.authority, args.pairing_db, args.guest_status_config,
                                               args.evidence_dir, args.reopen_evidence)):
            parser.error("Check chats using only the dedicated Codex profile and private assignments file")
        try:
            home = dedicated_profile(args.codex_home)
            threads = load_chat_assignments(args.check_chats)
            report = check_owner_chats(home, threads)
        except (Denied, DiagnosticConfigError) as error:
            parser.error(str(error))
        except (OSError, ValueError):
            parser.error("Could not verify the selected chats on the dedicated Codex profile")
        print(json.dumps(report), flush=True)
        return 0 if all(report["workspaces"][lane] in ("idle", "stored_unloaded") for lane in threads) else 1
    if args.guest_status_config is None:
        parser.error("Supply --guest-status-config for guest checks or the owner view")
    if args.check_guest_routes:
        if any(value is not None for value in (*owner_args, args.evidence_dir, args.reopen_evidence)):
            parser.error("Check guest routes using only the approved private guest config")
        try:
            config = private_path(args.guest_status_config, "guest config")
            adapter = runpy.run_path(str(Path(__file__).resolve().parents[1] / "fusion-guest-probe.py"))
            probe = adapter["configured_probe"](config, check_peer_trust=True, allow_unavailable_tls=True)
            report = adapter["owner_guest_route_check"](probe)
        except (OSError, ValueError):
            parser.error("Could not load the approved guest endpoint configuration or TLS material")
        if args.fusion_inventory_config is not None:
            try:
                report["fusion_inventory"] = check_fusion_inventory(args.fusion_inventory_config, probe.routes)
            except (OSError, ValueError):
                parser.error("Could not load the approved Fusion inventory configuration or TLS trust file")
        print(json.dumps(report), flush=True)
        if any(state != "matched" for lane, state in report.get("fusion_inventory", {}).items() if lane in probe.routes):
            return 1
        states = set(report["workspaces"].values())
        boots = report["paired_linux_boots"]
        if boots == "same_boot" or (args.require_distinct_guest_boots and boots != "distinct_boots"):
            return 1
        return 0 if states == {"verified", "unconfigured"} or report["paired_client_isolation_verified"] else 1
    if any(value is None for value in owner_args):
        parser.error("Supply --codex-home, --authority and --pairing-db for the owner view, pairing or tool check")
    if args.check_chat_tools:
        if args.evidence_dir is not None or args.reopen_evidence is not None:
            parser.error("The chat tool check does not use guest evidence")
        try:
            home = dedicated_profile(args.codex_home)
            config = private_path(args.guest_status_config, "guest config")
            pairing = private_path(args.pairing_db, "pairing registry")
            report = check_owner_chat_tools(home, args.authority, config, pairing, args.check_chat_tools)
        except (Denied, DiagnosticConfigError) as error:
            parser.error(str(error))
        except (OSError, ValueError, sqlite3.Error):
            parser.error("Could not verify the selected chat's tool-check turn")
        print(json.dumps(report), flush=True)
        return 0 if report["tool_calls_verified"] else 1
    if args.pair and args.reopen_evidence:
        parser.error("Check pairing continuity in the reopened owner dashboard")
    try:
        home = dedicated_profile(args.codex_home)
        config = private_path(args.guest_status_config, "guest config")
        pairing = (pairing_destination(args.pairing_db) if args.pair or args.manage_pairings
                   else private_path(args.pairing_db, "pairing registry"))
        evidence_dir = private_path(args.evidence_dir, "evidence directory", directory=True) if args.evidence_dir else None
        fusion_inventory = (str(private_path(args.fusion_inventory_config, "Fusion inventory config"))
                            if args.fusion_inventory_config is not None else None)
        reopen_capture = None
        reopen_review = None
        if args.reopen_evidence is not None:
            path = private_path(args.reopen_evidence, "paired input capture")
            root = Path(__file__).resolve().parents[1]
            evidence = runpy.run_path(str(root / "paired-browser-evidence.py"))
            try:
                bundle = evidence["read_private_receipt"](path)
                reopen_capture = evidence["restart_capture"](bundle)
            except (OSError, ValueError):
                raise ValueError("Use the original private paired input capture with binding records.") from None
            if bundle["source"] == evidence["MIXED_CAPTURE_SOURCE"]:
                if args.host_witness or args.clock_allowances_us is not None:
                    raise ValueError("Mixed workflow review uses the saved controller windows")
                reopen_review = evidence["mixed_workflow_review"](bundle)
            elif args.host_witness or args.clock_allowances_us is not None or evidence["observed_overlap"](reopen_capture[0]):
                review = runpy.run_path(str(root / "fusion-owner.py"))["paired_browser_readiness"]
                allowances = None if args.clock_allowances_us is None else dict(zip(("alpha", "beta"), args.clock_allowances_us))
                reopen_review = review(bundle, allowances,
                                       host_witness=args.host_witness, host_allowance_us=args.host_allowance_us)
        if not args.authority or args.authority != args.authority.strip():
            raise ValueError("Select the exact saved authority.")
    except ValueError as error:
        parser.error(str(error))

    def stop(_signal, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    try:
        if args.pair:
            print(json.dumps(approve_owner_pairing(home, args.authority, config, pairing, args.pair)), flush=True)
            return
        if args.manage_pairings:
            pairing = ensure_registry_path(pairing)
            with closing(Registry(pairing)):
                pass
        with chromium_owner(home, args.authority, config, pairing, evidence_dir=evidence_dir,
                            manage_pairings=args.manage_pairings, reopen_capture=reopen_capture,
                            reopen_review=reopen_review, require_distinct_boots=args.require_distinct_guest_boots,
                            fusion_inventory=fusion_inventory) as server:
            print(f"http://127.0.0.1:{server.server_port}/", flush=True)
            Event().wait()
    except KeyboardInterrupt:
        pass
    except (Denied, DiagnosticConfigError) as error:
        parser.error(str(error))
    except (OSError, ValueError, sqlite3.Error):
        parser.error("Could not open the paired Chromium owner view. Check the guest routes and existing Codex profile.")


if __name__ == "__main__":
    raise SystemExit(main())
