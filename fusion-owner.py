"""Serve the read-only Fusion owner view on IPv4 loopback."""
import argparse
import base64
import binascii
import hashlib
import secrets
import sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
import json
from pathlib import Path
import runpy
import subprocess
import sys
import time

PAGE = Path(__file__).with_name("fusion-owner.html")
PREFLIGHT = runpy.run_path(str(PAGE.with_name("fusion-preflight.py")))


class FixturePairingVerifier:
    """Check fresh trusted fixture proof against the persisted pairing on every read."""

    def __init__(self, path, authenticate, expected_endpoints=None):
        self.path = path
        self.authenticate = authenticate
        self.expected_endpoints = {} if expected_endpoints is None else dict(expected_endpoints)
        self.epoch = secrets.token_hex(16)
        self.pairing = runpy.run_path(str(PAGE.with_name("workspace-pairing.py")))

    def __call__(self, workspace, inventory_id, expected, *, timeout):
        proof = self.authenticate(workspace, inventory_id, expected, self.epoch, timeout=timeout)
        if not isinstance(proof, dict):
            return {}
        identity = proof.get("identity")
        if (proof.get("epoch") != self.epoch or proof.get("authenticated") is not True
                or type(identity) is not self.pairing["Identity"]
                or proof.get("workspace") != workspace or proof.get("inventory_id") != inventory_id
                or proof.get("provider_binding_id") != expected):
            return {}
        endpoint = self.expected_endpoints.get(workspace)
        if endpoint is not None and proof.get("endpoint_id") != endpoint:
            return {}
        try:
            with closing(self.pairing["Registry"](self.path)) as registry:
                revision = registry.revision(identity, workspace, inventory_id, endpoint=endpoint)
        except (self.pairing["Denied"], sqlite3.Error):
            return {}
        if proof.get("pairing_revision") != revision:
            return {}
        return {
            "workspace": workspace, "inventory_id": inventory_id,
            "provider_binding_id": expected, "persistent": True, "verified": True,
            "revoked": False, "observed_at_ms": proof.get("observed_at_ms"),
            "endpoint_id": endpoint,
            "revision": hashlib.sha256((self.epoch + revision).encode()).hexdigest(),
        }


def capabilities_for(lane, records, now):
    signals = {}
    for kind in ("display", "binding", "cursor", "lifecycle"):
        record = records.get(kind)
        if not isinstance(record, dict):
            signals[kind] = "unverified"
            continue
        observed = record.get("observed_at_ms")
        valid = (
            record.get("workspace") == lane["workspace"]
            and record.get("inventory_id") == lane["inventory_id"]
            and record.get("verified") is True
            and record.get("revoked") is False
            and type(observed) is int and 0 <= now - observed <= 5000
        )
        signals[kind] = "fixture_verified" if valid else "rejected"
    return signals


def read_probe(probe, lane, expected, timeout=1):
    if probe is None or not isinstance(expected, str) or not expected:
        return None
    started = time.monotonic()
    try:
        proof = probe(lane["workspace"], lane["inventory_id"], expected, timeout=timeout)
    except (OSError, ValueError):
        return {}
    if time.monotonic() - started > timeout:
        return {}
    return proof if isinstance(proof, dict) else {}


def probe_binding(lane, route, binding_verifier):
    expected = route.get("provider_binding_id")
    endpoint = route.get("endpoint_id")
    if not isinstance(endpoint, str) or not endpoint:
        return {}
    proof = read_probe(binding_verifier, lane, expected)
    if proof is None:
        return None
    if (proof.get("provider_binding_id") != expected or proof.get("persistent") is not True
            or proof.get("endpoint_id") != endpoint):
        return {}
    return proof


def probe_capabilities(lane, route, guest_probe, binding_verifier):
    guest = read_probe(guest_probe, lane, route.get("endpoint_id"))
    binding = probe_binding(lane, route, binding_verifier)
    records = {}
    if guest is not None:
        guest_matches = guest.get("endpoint_id") == route.get("endpoint_id")
        for kind in ("display", "cursor"):
            evidence = guest.get(kind, {})
            records[kind] = evidence if guest_matches and isinstance(evidence, dict) else {}
    if binding is not None:
        records["binding"] = binding
    if guest is not None:
        lifecycle = guest.get("lifecycle")
        records["lifecycle"] = lifecycle if (
            guest_matches and isinstance(lifecycle, dict) and lifecycle.get("state") == "running"
        ) else {}
    now = time.time_ns() // 1_000_000
    signals = capabilities_for(lane, records, now)
    frame = guest.get("frame") if guest else None
    return signals, fixture_frame(lane, route, records.get("binding"), frame, signals, now)


def fixture_frame(lane, route, binding, frame, signals, now):
    if (signals["display"] != "fixture_verified" or signals["binding"] != "fixture_verified"
            or not isinstance(frame, dict)):
        return None
    revision = binding.get("revision")
    observed = frame.get("observed_at_ms")
    png = frame.get("png_base64")
    if (not isinstance(revision, str) or not revision or frame.get("binding_revision") != revision
            or frame.get("workspace") != lane["workspace"]
            or frame.get("inventory_id") != lane["inventory_id"]
            or frame.get("endpoint_id") != route["endpoint_id"]
            or type(observed) is not int or not 0 <= now - observed <= 5000
            or not isinstance(png, str) or not 0 < len(png) <= 524288):
        return None
    try:
        data = base64.b64decode(png, validate=True)
    except (ValueError, binascii.Error):
        return None
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return None
    return {"provenance": "offline_fixture", "workspace": lane["workspace"],
            "inventory_id": lane["inventory_id"], "observed_at_ms": observed, "png_base64": png}


def lane_state(selected, query=subprocess.run, fixture_capabilities=None, *,
               fixture_routes=None, guest_probe=None, binding_verifier=None):
    if selected is None:
        return {"source": "offline_fixture"}
    state = {"source": "live_fusion_inventory", "workspaces": [], "ready": False}
    try:
        result = query([str(PREFLIGHT["VMRUN"]), "-T", "fusion", "list"],
                       capture_output=True, text=True, check=True, timeout=4)
        state.update(PREFLIGHT["verify_pair"](*selected, result.stdout))
        state["observed_at_ms"] = time.time_ns() // 1_000_000
        if fixture_capabilities is not None:
            state["capability_source"] = "offline_fixture"
            for lane in state["workspaces"]:
                lane["capabilities"] = capabilities_for(
                    lane, fixture_capabilities.get(lane["workspace"], {}),
                    state["observed_at_ms"],
                )
        if fixture_routes is not None:
            state["capability_source"] = "offline_fixture"
            for lane in state["workspaces"]:
                lane["capabilities"], lane["frame"] = probe_capabilities(
                    lane, fixture_routes.get(lane["workspace"], {}), guest_probe, binding_verifier,
                )
        state["blocker"] = "Guest input endpoints and provider bindings are unverified."
    except FileNotFoundError:
        state["blocker"] = "VMware Fusion runtime unavailable."
    except (ValueError, OSError, subprocess.SubprocessError):
        state["blocker"] = "Could not verify both selected guests in current Fusion inventory."
    return state


def paired_browser_readiness(bundle, allowances=None, *, host_witness=None, host_allowance_us=None):
    summary = {"provenance": "unavailable", "checks_passed": False,
               "live_acceptance_verified": False, "failures": []}
    if host_witness is not None:
        summary["host_controller_review"] = {"state": "guest_evidence_unverified"}
    if host_allowance_us is not None:
        summary["host_pointer_review"] = {"state": "guest_evidence_unverified"}
    capture = runpy.run_path(str(PAGE.with_name("paired-browser-evidence.py")))
    try:
        records, reference = capture["paired_records"](bundle)
    except ValueError:
        summary["failures"] = ["The paired input capture is missing or crossed."]
        return summary
    summary["provenance"] = "paired_browser_input_capture"
    observed = capture["observed_overlap"](records)
    if observed:
        summary["controller_observed_overlap_us"] = observed
    host = None
    if host_witness is not None:
        try:
            host = capture["checked_host_pointer"](capture["read_private_receipt"](host_witness, 4096), reference)
        except (OSError, ValueError):
            summary["host_controller_review"] = {"state": "receipt_unverified"}
            if host_allowance_us is not None:
                summary["host_pointer_review"] = {"state": "receipt_unverified"}
            summary["failures"].append("The host pointer receipt could not be matched to this capture.")
        else:
            window = host.get("controller_hold_us")
            if window is None:
                summary["host_controller_review"] = {"state": "observations_unavailable"}
            elif observed:
                summary["host_controller_review"] = {
                    "state": "reviewed", "overlap_lower_bound_us": capture["observed_overlap"](records, window),
                }
    if allowances is None:
        if not observed:
            summary["failures"].append("Review both traces with independently measured clock allowances.")
    else:
        try:
            component = capture["review"](bundle, allowances)
        except ValueError:
            summary["failures"].append("The saved clock samples disagree with the declared allowances.")
        else:
            summary["provenance"] = "paired_browser_input_review"
            summary["browser_component"] = component
            if not component["both_held_inputs_overlap"]:
                summary["failures"].append("The timing evidence did not establish overlap for both input types.")
            for lane, confirmed in component["workflow_order_verified"].items():
                if not confirmed:
                    summary["failures"].append(f"{lane.capitalize()} workflow order is unconfirmed.")
            if host is not None and host_allowance_us is not None:
                try:
                    host_bounds = capture["review"](bundle, allowances, host=host,
                                                    host_allowance_us=host_allowance_us)["host_pointer_overlap_lower_bound_us"]
                except (OSError, ValueError):
                    summary["host_pointer_review"] = {"state": "receipt_unverified"}
                    summary["failures"].append("The host pointer receipt could not be matched to this capture and measured clock.")
                else:
                    summary["host_pointer_review"] = {"state": "reviewed", "overlap_lower_bound_us": host_bounds}
    summary["failures"].append("Verify the original guest, Codex binding and Mac foreground receipts.")
    return summary


def saved_paired_browser_review(path, allowances, *, host_witness=None, host_allowance_us=None):
    try:
        with path.open("rb") as stream:
            data = stream.read(65537)
        bundle = json.loads(data) if len(data) <= 65536 else None
    except (OSError, ValueError):
        bundle = None
    return paired_browser_readiness(bundle, allowances, host_witness=host_witness, host_allowance_us=host_allowance_us)


def mixed_browser_readiness(bundle):
    component = {"provenance": "mixed_browser_component", "checks_passed": False,
                 "live_acceptance_verified": False, "failures": []}
    review = runpy.run_path(str(PAGE.with_name("gui-codex-smoke.py")))
    try:
        summary = bundle["summary"]
        projection = review["review_mixed_clocks"](summary, bundle["allowances_ns"])
        component["browser_component"] = review["review_browser_holds"](
            summary, projection, bundle["browser_clock_evidence"])
    except (AttributeError, KeyError, TypeError, ValueError):
        component["failures"].append("Browser component evidence was missing, crossed, or outside its clock bounds.")
    else:
        if not component["browser_component"]["both_held_inputs_overlap"]:
            component["failures"].append("Positive overlap was not proved for both pointer and keyboard.")
    component["failures"].append("Capture and review the live guest, Codex pairing and Mac foreground receipts.")
    return component


def readiness(receipt_path):
    missing = {
        "provenance": "unavailable",
        "checks_passed": False,
        "live_acceptance_verified": False,
        "failures": ["Capture and export the approved two-guest and Mac foreground run receipts."],
    }
    if receipt_path is None:
        return missing
    try:
        bundle = json.loads(receipt_path.read_text())
    except (OSError, ValueError):
        return missing
    if isinstance(bundle, dict) and bundle.get("source") == "mixed_browser_component":
        return mixed_browser_readiness(bundle)
    if isinstance(bundle, dict) and bundle.get("source") == "paired_browser_input_capture":
        return paired_browser_readiness(bundle)
    report = runpy.run_path(str(PAGE.with_name("fusion-acceptance.py")))["check"](bundle)
    source = report["source"]
    provenance = {
        "offline_fixture": "fixture",
        "runtime_receipts": "runtime_receipts_unverified",
    }.get(source if isinstance(source, str) else "")
    if provenance is None:
        return missing
    return {
        "provenance": provenance,
        "checks_passed": report["checks_passed"],
        "live_acceptance_verified": False,
        "failures": report["failures"],
    }


def fixture_lifecycle(request, routes, guest_probe, binding_verifier, operate):
    """Dispatch only to the injected disposable transport, then read independently."""
    blocked = {"state": "blocked", "provenance": "offline_fixture"}
    if not isinstance(request, dict) or set(request) != {"workspace", "operation"}:
        return blocked
    workspace, operation = request["workspace"], request["operation"]
    if workspace not in ("alpha", "beta") or operation not in ("launch", "resume"):
        return blocked
    route = routes.get(workspace)
    if route is None:
        return blocked
    lane = {"workspace": workspace, "inventory_id": route["inventory_id"]}

    def read(expected_state):
        endpoint = route["endpoint_id"]
        guest = read_probe(guest_probe, lane, endpoint)
        binding = probe_binding(lane, route, binding_verifier)
        if not guest or guest.get("endpoint_id") != endpoint or not binding:
            return None
        lifecycle = guest.get("lifecycle")
        signals = capabilities_for(lane, {"lifecycle": lifecycle, "binding": binding},
                                   time.time_ns() // 1_000_000)
        if (signals["lifecycle"] != "fixture_verified" or signals["binding"] != "fixture_verified"
                or lifecycle.get("state") != expected_state
                or type(lifecycle.get("generation")) is not int):
            return None
        return lifecycle["generation"]

    before = read("stopped" if operation == "launch" else "suspended")
    if before is None:
        return blocked
    try:
        operate(workspace, route["endpoint_id"], operation)
    except (OSError, ValueError):
        return {"state": "unconfirmed", "provenance": "offline_fixture"}
    after = read("running")
    return {"state": "verified" if after is not None and after > before else "unconfirmed",
            "provenance": "offline_fixture"}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        fixture_action = getattr(self.server, "fixture_action", None)
        if self.path != "/fixture-lifecycle" or fixture_action is None:
            self.send_error(404)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 1024:
                raise ValueError
            request = json.loads(self.rfile.read(size))
        except (ValueError, UnicodeError):
            self.send_error(400)
            return
        self.send_json(fixture_action(request))

    def send_json(self, value):
        self.send_body(json.dumps(value).encode(), "application/json")

    def do_GET(self):
        if self.path == "/":
            body = PAGE.read_bytes()
            content_type = "text/html; charset=utf-8"
        elif self.path == "/status":
            body = json.dumps(self.server.snapshot()).encode()
            content_type = "application/json"
        elif self.path == "/status?refresh-fusion-power=1" and getattr(self.server, "staging_vmcli_power", False):
            self.send_json(self.server.snapshot(refresh_power=True))
            return
        elif self.path == "/controller-activity" and getattr(self.server, "controller_activity", None) is not None:
            self.send_json(self.server.controller_activity())
            return
        else:
            self.send_error(404)
            return
        self.send_body(body, content_type)

    def send_body(self, body, content_type):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


def guest_views(config_path, pairing_db, receipt_bundle, relay):
    status_adapter = runpy.run_path(str(PAGE.with_name("fusion-guest-probe.py")))
    workflow = getattr(relay, "browser_workflow", None)
    probe = (workflow.probe if workflow is not None
             else status_adapter["configured_probe"](config_path, check_saved_pairing=pairing_db is not None))
    recent = relay.recent_guest_reads if relay is not None else None

    def snapshot(*, lanes=("alpha", "beta")):
        return {**status_adapter["guest_status"](probe, pairing_db, recent_reads=recent, lanes=lanes),
                "readiness": readiness(receipt_bundle)}

    def activity():
        sample = status_adapter["controller_activity"](probe, pairing_db, relay.controller_snapshot)
        state = relay.provider_state()
        if state != "connected":
            sample.update(in_flight=[], verified_overlap_us=None, loaded_workspaces=[])
        return {**sample, "provider_state": state}

    def capture_input_evidence(destination, *, seal=None):
        capture = runpy.run_path(str(PAGE.with_name("paired-browser-evidence.py")))["capture"]
        records = status_adapter["current_paired_browser_records"](probe, pairing_db, relay)
        return capture(records, destination, seal=seal)

    return snapshot, activity, capture_input_evidence


def guest_status_snapshot(config_path, pairing_db=None, receipt_bundle=None, *, relay=None):
    """Build the owner view with optional evidence from an in-process relay."""
    snapshot, _, _ = guest_views(config_path, pairing_db, receipt_bundle, relay)
    return snapshot


def guest_status_server(config_path, pairing_db, receipt_bundle=None, *, relay):
    """Serve a paired owner view while either guest has a request in flight."""
    if relay is None or pairing_db is None:
        raise ValueError("A paired owner server requires its registry and in-process relay")
    snapshot, activity, capture_input_evidence = guest_views(config_path, pairing_db, receipt_bundle, relay)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.snapshot = snapshot
    server.controller_activity = activity
    server.capture_input_evidence = capture_input_evidence
    return server


def staging_snapshot(volume, selected, receipt_bundle, registration_config=None, *, vmcli_power=False):
    registration = None
    host_preflight = PREFLIGHT["fusion_host_preflight"]()
    vmcli_status = PREFLIGHT["staged_vmcli_status"](volume, selected) if vmcli_power else None
    manually_refreshed = False
    if registration_config is not None:
        # Both owner entry points use the same approved loopback inventory adapter.
        sys.path.insert(0, str(PAGE.resolve().parent / "avf-alpha-fixture"))
        try:
            from owner_fusion_inventory import check_fusion_registration
        finally:
            sys.path.pop(0)
        try:
            registration = check_fusion_registration(registration_config, volume, paths=selected)["fusion_registration"]
        except (OSError, ValueError):
            registration = {lane: "configuration_unavailable" if index < len(selected) else "unconfigured"
                            for index, lane in enumerate(("alpha", "beta"))}

    def snapshot(*, refresh_power=False):
        nonlocal vmcli_status, manually_refreshed
        if refresh_power and vmcli_power:
            vmcli_status = PREFLIGHT["staged_vmcli_status"](volume, selected)
            manually_refreshed = True
        result = PREFLIGHT["staged_lanes"](volume, selected)
        if registration is not None:
            result["fusion_registration_at_startup"] = registration
        if vmcli_status is not None:
            power_field = ("fusion_vmcli_power_after_refresh" if manually_refreshed
                           else "fusion_vmcli_power_at_startup")
            for output, key in ((power_field, "power"), ("fusion_vmcli_tools", "tools")):
                result[output] = {
                    lane: values[key] if result["workspaces"][lane] == "staged" else "unconfigured"
                    for lane, values in vmcli_status.items()
                }
        return {**result, "host_preflight": host_preflight, "readiness": readiness(receipt_bundle)}
    return snapshot


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--guests", nargs=2, metavar=("ALPHA_VMX", "BETA_VMX"))
    parser.add_argument("--staging-only", nargs="+", type=Path, metavar="PATH",
                        help="Read selected staging paths: APPROVED_MOUNT ALPHA_VMX [BETA_VMX]")
    staging_backend = parser.add_mutually_exclusive_group()
    staging_backend.add_argument("--staging-registration-config", metavar="CONFIG",
                                 help="Read selected Fusion registration and power once when opening the staging view")
    staging_backend.add_argument("--staging-vmcli-power", action="store_true",
                                 help="Read Fusion power and Tools at startup and on manual refresh using signed vmcli")

    parser.add_argument("--guest-status-config", type=Path, help="Private config for read-only guest status")
    parser.add_argument("--guest-pairing-db", type=Path, help="Read-only comparison with saved Codex pairings")
    parser.add_argument("--receipt-bundle", type=Path, help="Optional local acceptance evidence JSON")
    parser.add_argument("--clock-allowances-us", nargs=2, type=int, metavar=("ALPHA", "BETA"),
                        help="Review one saved paired capture with measured per-guest clock allowances")
    parser.add_argument("--host-witness", type=Path, help="Private owner browser pointer receipt from the same run")
    parser.add_argument("--host-allowance-us", type=int, help="Measured clock allowance for the host pointer receipt")
    args = parser.parse_args()
    if args.staging_only is not None and len(args.staging_only) not in (2, 3):
        parser.error("Supply APPROVED_MOUNT ALPHA_VMX and optionally BETA_VMX")
    if (args.staging_registration_config is not None or args.staging_vmcli_power) and args.staging_only is None:
        parser.error("Use staging power options with --staging-only")
    clock_review = None
    if args.host_allowance_us is not None or (args.host_witness is not None and args.clock_allowances_us is not None):
        if args.host_witness is None or args.host_allowance_us is None or args.clock_allowances_us is None:
            parser.error("Supply the private host receipt and its allowance with saved guest clock review")
        if not 0 < args.host_allowance_us <= 2**53 - 1:
            parser.error("Use a positive measured host clock allowance in microseconds")
    if args.clock_allowances_us is not None or args.host_witness is not None:
        runtime_options = ("guests", "alpha_guest", "utm_guests", "staging_only", "guest_status_config",
                           "guest_pairing_db", "storage_volume", "fixture_directory", "receipt_ledger")
        if args.receipt_bundle is None or any(getattr(args, key, None) is not None for key in runtime_options):
            parser.error("Use clock review with one saved receipt bundle and no guest or runtime options")
        if any(not 0 < value <= 2**53 - 1 for value in args.clock_allowances_us or ()):
            parser.error("Use positive measured clock allowances in microseconds")
        allowances = None if args.clock_allowances_us is None else dict(zip(("alpha", "beta"), args.clock_allowances_us))
        clock_review = saved_paired_browser_review(
            args.receipt_bundle, allowances, host_witness=args.host_witness, host_allowance_us=args.host_allowance_us,
        )
    if args.guest_pairing_db is not None and args.guest_status_config is None:
        parser.error("--guest-pairing-db requires --guest-status-config")
    if args.staging_only is not None and any(getattr(args, key, None) for key in
                                              ("guests", "alpha_guest", "utm_guests", "fixture_directory", "storage_volume")):
        parser.error("Use staging separately from guest inventory and fixture mode")
    guest_snapshot = None
    if args.guest_status_config is not None:
        if any(getattr(args, name, None) for name in
               ("guests", "alpha_guest", "utm_guests", "fixture_directory", "staging_only", "storage_volume")):
            parser.error("Use guest status separately from workspace inventory or fixtures")
        try:
            guest_snapshot = guest_status_snapshot(args.guest_status_config, args.guest_pairing_db, args.receipt_bundle)
        except (OSError, ValueError) as error:
            parser.error(f"Guest status config rejected: {error}")
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.snapshot = lambda: {**lane_state(args.guests), "readiness": readiness(args.receipt_bundle)}
        if args.staging_only is not None:
            volume, *selected = args.staging_only
            server.snapshot = staging_snapshot(volume, selected, args.receipt_bundle, args.staging_registration_config,
                                               vmcli_power=args.staging_vmcli_power)
            server.staging_vmcli_power = args.staging_vmcli_power
        if guest_snapshot is not None:
            server.snapshot = guest_snapshot
        if clock_review is not None:
            server.snapshot = lambda: {"readiness": clock_review}
        print(f"http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
