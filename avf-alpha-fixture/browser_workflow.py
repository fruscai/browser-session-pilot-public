"""Owner controls for the bounded API-first Chromium fixture workflow."""
from concurrent.futures import ThreadPoolExecutor
import hmac
import json
from pathlib import Path
import runpy
import secrets
import sqlite3
from threading import Barrier, BrokenBarrierError, Lock

from browser_host_pointer import HOST_POINTER_PANEL, HostPointerWitness
from codex_binding import API_FIRST_TOOL, Denied, FIXTURE_INPUT_TOOL, FIXTURE_PREVIEW_TOOL
from owner_status_check import PENDING, Check, OwnerTurns


LANES = ("alpha", "beta")
RUN_PATHS = {"/browser-run-" + lane: lane for lane in LANES}
STOP_PATHS = {"/browser-stop-" + lane: lane for lane in LANES}
RETRY_PATHS = {"/browser-retry-" + lane: lane for lane in LANES}
HOST_POINTER_PATHS = {"/browser-host-" + action: action for action in ("start", "pulse", "sample", "save")}
LANE_PATHS = {"/browser-lane-" + lane: lane for lane in LANES}
RESULT_PATHS = {"/browser-read-" + lane: lane for lane in LANES}
DUAL_RUN_PATHS = {"/browser-run-both", "/browser-run-pair"}
PAIR_PATHS = {f"/browser-{action}-{lane}": (action, lane) for action in ("pair", "attach", "revoke") for lane in LANES}
PAGE = Path(__file__).resolve().parents[1] / "fusion-owner.html"
SCRIPT = Path(__file__).with_name("browser-workflow.js")
PANEL = """<section id="browser-workflows" aria-label="Owned Chromium workflows">
<button type="button" id="browser-run-alpha" disabled>Run Alpha fixture</button>
<button type="button" id="browser-stop-alpha" disabled>Stop Alpha run</button>
<button type="button" id="browser-retry-alpha" disabled>Run Alpha again</button>
<output for="browser-run-alpha" id="browser-state-alpha" aria-live="polite"></output>
<button type="button" id="browser-read-alpha" disabled>Verify Alpha saved result</button>
<output for="browser-read-alpha" id="browser-read-state-alpha" aria-live="polite"></output>
<button type="button" id="browser-run-beta" disabled>Run Beta fixture</button>
<button type="button" id="browser-stop-beta" disabled>Stop Beta run</button>
<button type="button" id="browser-retry-beta" disabled>Run Beta again</button>
<output for="browser-run-beta" id="browser-state-beta" aria-live="polite"></output>
<button type="button" id="browser-read-beta" disabled>Verify Beta saved result</button>
<output for="browser-read-beta" id="browser-read-state-beta" aria-live="polite"></output>
<button type="button" id="browser-run-both" disabled>Run both workflows</button>
<button type="button" id="browser-run-pair" disabled>Run paired input test</button>
<output for="browser-run-both browser-run-pair" id="browser-pair-run-state" aria-live="polite"></output>
"""
INVENTORY_PANEL = """<p id="browser-fusion-inventory" aria-live="polite">Fusion routes will be checked when a run is requested.</p>"""
STARTUP_PANEL = """<button type="button" id="browser-check-startup" disabled>Check guest startup</button>
<output for="browser-check-startup" id="browser-startup-state" aria-live="polite"></output>
"""
EVIDENCE_PANEL = """<button type="button" id="browser-save-evidence" disabled>Save paired input evidence</button>
<output for="browser-save-evidence" id="browser-evidence-state" aria-live="polite"></output>
<button type="button" id="browser-save-mixed" disabled>Save mixed workflow receipt</button>
<output for="browser-save-mixed" id="browser-mixed-state" aria-live="polite"></output>
"""
REOPEN_PANEL = """<button type="button" id="browser-check-reopen" disabled>Verify pairings and saved results after reopening</button>
<output for="browser-check-reopen" id="browser-reopen-state" aria-live="polite"></output>
<p id="browser-reopen-boots" aria-live="polite"></p>
<p id="browser-reopen-fusion" aria-live="polite"></p>
"""
PAIRING_PANEL = """<div aria-label="Configured Codex pairings">
<button type="button" id="browser-pair-alpha" disabled>Approve Alpha pairing</button>
<button type="button" id="browser-attach-alpha" disabled>Reconnect Alpha chat</button>
<button type="button" id="browser-revoke-alpha" disabled>Revoke Alpha pairing</button>
<output id="browser-pairing-alpha" aria-live="polite"></output>
<button type="button" id="browser-pair-beta" disabled>Approve Beta pairing</button>
<button type="button" id="browser-attach-beta" disabled>Reconnect Beta chat</button>
<button type="button" id="browser-revoke-beta" disabled>Revoke Beta pairing</button>
<output id="browser-pairing-beta" aria-live="polite"></output>
</div>"""


class OwnerBrowserRuns(OwnerTurns):
    expired_receipt_state = "recheck_saved"
    prompt = (
        "Run the owned Chromium fixture for this chat. Call parallel_browser.workspace_api_first once with {}. "
        "If it reports saved, finish. If it reports gui_only, call parallel_browser.workspace_fixture_preview "
        "with {} and read the assigned text from that image. Then call parallel_browser.workspace_fixture_input "
        "once with an actions array. Click the text field at its visible coordinates, press Ctrl+A, type the "
        "exact assigned text, and click the visible Save button. Stop if the tool reports an uncertain result. "
        "Use no other tools, applications, files, URLs or workspaces."
    )

    def __init__(self, binding, probe, cwd, *, require_distinct_boots=False, inventory_check=None, startup_check=None):
        super().__init__(binding, cwd)
        self.probe = probe
        self.require_distinct_boots = require_distinct_boots
        self.paired_boots = "not_checked"
        self.inventory_check = inventory_check
        self.startup_check = startup_check
        self.fusion_inventory = None
        self.input_pair = None
        self.paired_run_ids = frozenset()
        self.spent_sessions = {lane: set() for lane in LANES}

    def ready_session(self, route):
        return self.probe.owned_action_session(route, require_blank=True)

    def prepare_check(self, route):
        assignments = self.require_inventory((route.workspace,))
        check = super().prepare_check(route)
        if check is not None:
            check.fusion_assignment = assignments.get(route.workspace)
        return check

    def require_inventory(self, lanes):
        matches = self.matched_inventory(lanes)
        if matches is None:
            raise Denied("The assigned Fusion guest could not be verified")
        return matches

    def matched_inventory(self, lanes):
        if self.inventory_check is None:
            return {}
        _, matches = self.read_inventory()
        return matches if all(lane in matches for lane in lanes) else None

    def read_inventory(self):
        try:
            result, matches = self.inventory_check()
        except (OSError, ValueError):
            result, matches = dict.fromkeys(LANES, "configuration_unavailable"), {}
        with self.lock:
            self.fusion_inventory = result
        return result, matches

    def startup_status(self):
        """Read startup separately from owner attachment, guest input and saves."""
        guest = self.startup_check(self.probe, recover_tls=True)
        inventory = self.read_inventory()[0] if self.inventory_check is not None else {}
        workspaces = {}
        for lane, endpoint in guest["workspaces"].items():
            configured = endpoint != "unconfigured"
            route = self.binding.current_owner_route(lane) if configured else None
            chat = "unattached" if route is None else (
                "attached_idle" if self.binding.current_owner_route(lane, idle=True) == route else "attached_busy")
            workspaces[lane] = {
                "guest": endpoint, "fusion": inventory.get(lane, "not_selected") if configured else "unconfigured",
                "chat": chat if configured else "unconfigured",
            }
        return {"workspaces": workspaces}

    def available(self, route):
        # HTTPS readiness is checked in request(), outside the provider pipe reader.
        return route is not None

    def can_queue(self, check):
        self.expire(check)
        return check is None

    def request_stop(self, lane, request_id):
        with self.lock:
            pair = self.input_pair if request_id in self.paired_run_ids else None
        if not super().request_stop(lane, request_id):
            return False
        if pair is not None:
            pair.abort()
        return True

    def retry_candidate(self, lane):
        check = self.checks.get(lane)
        if (check is not None and check.state in ("stopped", "inconclusive")
                and self.binding.current_owner_route(lane, idle=True) == check.route):
            return check
        return None

    def request_retry(self, lane, request_id):
        with self.lock:
            check = self.retry_candidate(lane)
            if check is None or check.request_id != request_id:
                raise Denied("The selected finished run is no longer current")
        try:
            prepared = self.prepare_check(check.route)
        except (Denied, OSError, ValueError):
            return "blank_unconfirmed"
        if prepared is None:
            return "blank_unconfirmed"
        with self.lock:
            if self.retry_candidate(lane) is not check:
                raise Denied("The selected route changed during recovery")
            used_api = API_FIRST_TOOL in check.tools_seen
            if prepared.session in self.spent_sessions[lane] or (used_api and prepared.session == check.session):
                return "fresh_worker_required"
            if used_api:
                self.spent_sessions[lane].add(check.session)
            self.checks[lane] = prepared
            return "queued"

    def request_both(self, *, synchronize_input):
        routes = tuple(self.binding.current_owner_route(lane, idle=True) for lane in LANES)
        with self.lock:
            if any(route is None for route in routes) or any(lane in self.checks for lane in LANES):
                return False
            self.paired_boots = "not_checked"
        assignments = self.matched_inventory(LANES)
        if assignments is None:
            return False
        try:
            with ThreadPoolExecutor(max_workers=len(LANES)) as reads:
                sessions = tuple(reads.map(lambda route: self.probe.owned_action_session(route, require_blank=True), routes))
        except (Denied, OSError, ValueError):
            return False
        boot_state = self.probe.paired_boot_state(dict(zip(LANES, sessions)))
        with self.lock:
            if (any(not session for session in sessions) or len(set(sessions)) != len(LANES)
                    or any(lane in self.checks or self.binding.current_owner_route(lane, idle=True) != route
                           for lane, route in zip(LANES, routes))):
                return False
            self.paired_boots = boot_state
            if boot_state == "same_boot" or (self.require_distinct_boots and boot_state != "distinct_boots"):
                return False
            deadline = self.clock() + 90
            for route, session in zip(routes, sessions):
                self.checks[route.workspace] = Check(route, session, "owner-check-" + secrets.token_hex(16), deadline,
                                                     fusion_assignment=assignments.get(route.workspace))
            if synchronize_input:
                verify_pair = self.verify_paired_inventory if self.inventory_check is not None else None
                self.input_pair = Barrier(len(LANES), action=verify_pair, timeout=12)
                self.paired_run_ids = frozenset(self.checks[lane].request_id for lane in LANES)
            return True

    def verify_paired_inventory(self):
        # A barrier action runs before either waiting batch can send input.
        assignments = self.require_inventory(LANES)
        with self.lock:
            for lane in LANES:
                check = self.checks.get(lane)
                self.expire(check)
                if (check is None or check.request_id not in self.paired_run_ids or check.state != "checking"
                        or self.binding.current_owner_route(lane) != check.route):
                    raise Denied("The paired input scope changed during the Fusion check")
            self.verify_pinned_assignments(LANES, assignments)

    def verify_pinned_assignments(self, lanes, assignments):
        """Compare fresh Fusion readback against the checks under the controller lock."""
        if not assignments:
            return
        changed = [lane for lane in lanes if self.checks[lane].fusion_assignment != assignments[lane]]
        if changed:
            self.fusion_inventory = {**self.fusion_inventory, **dict.fromkeys(changed, "assignment_changed")}
            raise Denied("A Fusion registration changed after owner admission")

    def synchronize_input(self, route, session):
        with self.lock:
            pair = self.input_pair
            check = self.checks.get(route.workspace)
            self.expire(check)
            if check is None or check.state != "checking" or (check.route, check.session) != (route, session):
                raise Denied("The owner input turn is unavailable")
            paired = pair is not None and check.request_id in self.paired_run_ids
        if not paired:
            lanes = (route.workspace,)
            assignments = self.require_inventory(lanes)
            with self.lock:
                self.expire(check)
                if self.checks.get(route.workspace) is not check or check.state != "checking":
                    raise Denied("The owner input turn changed during the Fusion check")
                self.verify_pinned_assignments(lanes, assignments)
            return False
        try:
            pair.wait()
        except BrokenBarrierError:
            raise Denied("Both authorized fallback inputs did not reach the paired run") from None
        return True

    def waiting_for_paired_input(self):
        with self.lock:
            pair = self.input_pair
        return pair is not None and pair.n_waiting > 0

    def tool_allowed(self, tool, args):
        if tool == FIXTURE_INPUT_TOOL:
            return isinstance(args, dict) and set(args) == {"actions"}
        return tool in (API_FIRST_TOOL, FIXTURE_PREVIEW_TOOL) and args == {}

    def verified(self, read):
        return read.api_state in ("saved", "gui_saved")

    def snapshot(self, lanes):
        status = super().snapshot(lanes)
        for lane, state in status.items():
            with self.lock:
                check = self.checks.get(lane)
                state["can_stop"] = (check is not None and check.state in ("queued", "checking")
                                     and state["state"] == check.state)
                state["can_retry"] = self.retry_candidate(lane) is not None
                if state["can_stop"] or state["can_retry"]:
                    state["run_request"] = check.request_id
            state["can_read_saved"] = self.readable_route(lane) is not None
            if state["state"] != "passed":
                continue
            with self.lock:
                check = self.checks[lane]
            try:
                observed = self.probe.read_bound_status(check.route)
            except (Denied, OSError, ValueError):
                observed = {}
            if (observed.get("guest_session") != check.session or observed.get("fixture_readback_verified") is not True
                    or self.binding.current_owner_route(lane) != check.route):
                state["state"] = self.expired_receipt_state
        return status

    def readable_route(self, lane):
        with self.lock:
            check = self.checks.get(lane)
            self.expire(check)
            if check is not None and check.state in PENDING:
                return None
            return self.binding.current_owner_route(lane, idle=True)

    def read_saved(self, lane):
        """Fetch an exact readback without queuing a turn or changing a guest."""
        route = self.readable_route(lane)
        if route is None or not self.probe.bound_route(route).client_authenticated:
            raise Denied("The saved result requires the current authenticated guest binding")
        result = self.probe.read_bound_status(route)
        if self.readable_route(lane) != route:
            raise Denied("The assigned route changed during readback")
        return {"readback": "exact" if result["fixture_readback_verified"] is True else "unverified"}

    def required_session(self, route):
        with self.lock:
            check = self.checks.get(route.workspace)
            self.expire(check)
            if (check is None or check.state != "checking" or check.route != route
                    or API_FIRST_TOOL not in check.tools_seen):
                raise Denied("The owner did not request this fixture operation")
            return check.session

    def verify_api_inventory(self, route):
        with self.lock:
            check = self.checks.get(route.workspace)
            if check is None or check.route != route or check.state != "checking":
                raise Denied("The owner API turn is unavailable")
            lanes = LANES if check.request_id in self.paired_run_ids else (route.workspace,)
        assignments = self.require_inventory(lanes)
        with self.lock:
            self.expire(check)
            if self.checks.get(route.workspace) is not check or check.state != "checking":
                raise Denied("The owner API turn changed during the Fusion check")
            self.verify_pinned_assignments(lanes, assignments)

    def evidence_available(self):
        return self.evidence_routes() is not None

    def evidence_reads(self):
        with self.lock:
            reads = self.binding.recent_guest_reads()
            results = {}
            for lane in LANES:
                check = self.checks.get(lane)
                if check is None or check.state != "passed" or self.binding.current_owner_route(lane) != check.route:
                    return None
                read = next((entry for entry in reads if entry.route == check.route and entry.session == check.session
                             and entry.turn == check.acknowledged and self.verified(entry)), None)
                if read is None:
                    return None
                results[lane] = read
        return results

    def evidence_routes(self):
        reads = self.evidence_reads()
        if reads and all(read.api_state == "gui_saved" and read.browser_holds
                         and "browser_clock_brackets" in read.browser_holds for read in reads.values()):
            return {lane: (read.route, read.session) for lane, read in reads.items()}
        return None

    def mixed_reads(self):
        reads = self.evidence_reads()
        if (reads and {read.api_state for read in reads.values()} == {"saved", "gui_saved"}
                and all(read.workflow_window_us and read.workflow_window_us[0] < read.workflow_window_us[1]
                        for read in reads.values())):
            return reads
        return None

    def save_mixed_evidence(self, destination, evidence_api):
        reads = self.mixed_reads()
        if reads is None or self.binding.owner_principal is None:
            raise Denied("Both current mixed results are required")
        records = {}
        for lane, read in reads.items():
            if not self.probe.bound_route(read.route).client_authenticated:
                raise Denied("Current mixed results require authenticated guest readback")
            saved = self.probe.read_bound_status(read.route)
            if saved["guest_session"] != read.session or saved["fixture_readback_verified"] is not True:
                raise Denied("The exact mixed result could not be read back")
            records[lane] = {"session_id": read.session, "method": "api" if read.api_state == "saved" else "cursor_fallback",
                             "controller_window_us": list(read.workflow_window_us),
                             "controller_reference": self.probe.browser_clock_reference}
        return evidence_api["capture"](records, destination, mixed=True, seal=lambda normalized: self.seal_evidence(
            normalized, evidence_api["binding_seal"], evidence_api["fusion_assignment_seal"], mixed_reads=reads))

    def seal_evidence(self, records, binding_seal, assignment_seal, *, mixed_reads=None):
        routes = (self.evidence_routes() if mixed_reads is None else
                  {lane: (read.route, read.session) for lane, read in mixed_reads.items()})
        owner = self.binding.owner_principal
        if (owner is None or routes is None or any(records[lane]["session_id"] != routes[lane][1]
                or (records[lane]["browser_clock_brackets"]["reference"] if mixed_reads is None
                    else records[lane]["controller_reference"]) != self.probe.browser_clock_reference
                for lane in LANES)):
            raise Denied("Current owner pairings and guest records are required")
        boot_state = self.probe.paired_boot_state({lane: routes[lane][1] for lane in LANES})
        if boot_state == "same_boot" or (self.require_distinct_boots and boot_state != "distinct_boots"):
            raise Denied("Separate guest boots could not be verified for the paired capture")
        assignments = self.require_inventory(LANES)
        fusion_seals = None
        if assignments:
            with self.lock:
                self.verify_pinned_assignments(LANES, assignments)
            fusion_seals = {lane: assignment_seal(routes[lane][0], assignments[lane]) for lane in LANES}
        still_current = self.evidence_routes() == routes if mixed_reads is None else self.mixed_reads() == mixed_reads
        if self.binding.owner_principal != owner or not still_current:
            raise Denied("The assigned routes changed during the paired evidence check")
        paired_boots = boot_state if boot_state == "distinct_boots" else None
        return ({lane: binding_seal(routes[lane][0], owner, records[lane], paired_boots=paired_boots, fusion_seals=fusion_seals)
                 for lane in LANES}, paired_boots, fusion_seals)

    def verify_reopen(self, capture, binding_seal, assignment_seal):
        records, reference, seals, saved_boots, saved_fusion = capture
        owner = self.binding.owner_principal
        if owner is None or reference == self.probe.browser_clock_reference:
            raise Denied("Reopen the authenticated owner dashboard to verify continuity")
        fusion_required = self.inventory_check is not None or saved_fusion is not None

        def matches(lane, route):
            return (route is not None and self.binding.owner_principal == owner
                    and self.readable_route(lane) == route
                    and hmac.compare_digest(binding_seal(route, owner, records[lane], paired_boots=saved_boots,
                                                         fusion_seals=saved_fusion), seals[lane]))

        routes = {lane: self.readable_route(lane) for lane in LANES}

        def fusion_gate(candidates):
            if not fusion_required or not candidates:
                return {}
            if saved_fusion is None:
                return dict.fromkeys(candidates, "capture_unconfirmed")
            assignments = self.read_inventory()[1] if self.inventory_check is not None else {}
            rejected = {}
            for lane in candidates:
                if lane not in assignments:
                    rejected[lane] = "unconfirmed"
                elif not hmac.compare_digest(assignment_seal(routes[lane], assignments[lane]), saved_fusion[lane]):
                    rejected[lane] = "assignment_changed"
            return rejected

        initial_rejected = fusion_gate([lane for lane, route in routes.items() if matches(lane, route)])

        def check(lane):
            route = routes[lane]
            if not matches(lane, route):
                return "binding_unconfirmed", None, route
            if lane in initial_rejected:
                return "fusion_" + initial_rejected[lane], None, route
            try:
                if not self.probe.bound_route(route).client_authenticated:
                    raise Denied("Authenticated guest readback is required")
                result = self.probe.read_bound_status(route)
            except (Denied, OSError, ValueError):
                return "readback_unconfirmed", None, route
            state = "verified" if result["fixture_readback_verified"] is True else "readback_unconfirmed"
            return state, result["guest_session"], route

        with ThreadPoolExecutor(max_workers=len(LANES)) as reads:
            results = dict(zip(LANES, reads.map(check, LANES)))
        sessions = {lane: session for lane, (_, session, _) in results.items() if session is not None}
        aliased = len(set(sessions.values())) != len(sessions)
        both_verified = not aliased and all(state == "verified" and matches(lane, route)
                                            for lane, (state, _, route) in results.items())
        boot_state = self.probe.paired_boot_state(sessions) if both_verified else "not_checked"
        # Recheck the assignment and binding after the final guest-side observation.
        late_rejected = fusion_gate([lane for lane, (state, _, route) in results.items()
                                     if state == "verified" and matches(lane, route)])
        for lane, failure in late_rejected.items():
            results[lane] = ("fusion_" + failure, None, routes[lane])
        workspaces = {lane: ("binding_unconfirmed" if not matches(lane, route) else
                             "aliased_guest_session" if aliased and state == "verified" else state)
                      for lane, (state, _, route) in results.items()}
        both_verified = all(state == "verified" for state in workspaces.values())
        fusion_state = None
        if fusion_required:
            fusion_state = "matched" if both_verified else "not_checked"
            for failure in ("assignment_changed", "unconfirmed", "capture_unconfirmed"):
                if "fusion_" + failure in workspaces.values():
                    fusion_state = failure
                    break
        if not both_verified:
            boot_state = "not_checked"
        if self.require_distinct_boots and boot_state == "distinct_boots" and saved_boots is None:
            boot_state = "capture_unconfirmed"
        timing_allowed = (boot_state == "distinct_boots" or
                          (boot_state == "unconfirmed" and saved_boots is None and not self.require_distinct_boots))
        return workspaces, boot_state, fusion_state, timing_allowed and fusion_state in (None, "matched")


class BrowserEvidenceSave:
    def __init__(self, directory, capture, available, *, prefix="paired-browser"):
        self.destination = directory / f"{prefix}-{secrets.token_hex(12)}.json"
        self.capture = capture
        self.available = available
        self.state = "waiting"
        self.lock = Lock()

    def snapshot(self):
        with self.lock:
            state = self.state
        if state == "waiting" and self.available():
            state = "ready"
        return {"state": state, "file": self.destination.name if state == "saved" else None}

    def save(self):
        with self.lock:
            if self.state != "waiting" or not self.available():
                return False
            self.state = "saving"
        try:
            self.capture(self.destination)
        except (Denied, OSError, ValueError, sqlite3.Error):
            with self.lock:
                self.state = "unconfirmed" if self.destination.exists() else "waiting"
            raise
        with self.lock:
            self.state = "saved"
        return True


def attach_browser_workflow(server, controls, *, evidence_dir=None, pairing_controls=None, reopen_capture=None,
                            reopen_review=None):
    """Augment the current owner view without modifying its other modes."""
    token = secrets.token_urlsafe(32)
    origin = f"http://127.0.0.1:{server.server_port}"
    html = PAGE.read_text()
    header, end, tail = html.partition("</header>")
    if not end:
        raise ValueError("The owner dashboard header could not be located")
    evidence = None
    mixed_evidence = None
    binding_seal = None
    assignment_seal = None
    host_pointer = None
    if evidence_dir is not None or reopen_capture is not None:
        evidence_api = runpy.run_path(str(PAGE.with_name("paired-browser-evidence.py")))
        binding_seal = evidence_api["binding_seal"]
        assignment_seal = evidence_api["fusion_assignment_seal"]
    if evidence_dir is not None:
        def save_capture(destination):
            seal = None
            if controls.binding.owner_principal is not None:
                seal = lambda records: controls.seal_evidence(records, binding_seal, assignment_seal)
            return server.capture_input_evidence(destination, seal=seal)
        evidence = BrowserEvidenceSave(evidence_dir, save_capture, controls.evidence_available)
        mixed_evidence = BrowserEvidenceSave(evidence_dir, lambda path: controls.save_mixed_evidence(path, evidence_api),
                                             controls.mixed_reads, prefix="mixed-browser")
        host_pointer = HostPointerWitness(evidence_dir, controls.probe.browser_clock_reference, evidence_api)
    panel = PANEL
    if controls.startup_check is not None:
        panel += STARTUP_PANEL
    if controls.inventory_check is not None:
        panel += INVENTORY_PANEL
    panel += (PAIRING_PANEL if pairing_controls is not None else "") + (EVIDENCE_PANEL if evidence is not None else "")
    if reopen_capture is not None:
        panel += REOPEN_PANEL
        if reopen_review is not None:
            panel += '<p id="browser-reopen-clock" aria-live="polite"></p>'
    if host_pointer is not None:
        panel += HOST_POINTER_PANEL
    panel += '</section><script src="/browser-workflow.js" defer></script>'
    page = (header + end + panel + tail).encode()
    script = SCRIPT.read_bytes()

    class BrowserWorkflowHandler(server.RequestHandlerClass):
        def do_GET(self):
            lane = LANE_PATHS.get(self.path)
            if self.headers.get("Host") != origin.removeprefix("http://"):
                self.send_error(403)
            elif self.path == "/":
                self.send_body(page, "text/html; charset=utf-8")
            elif self.path == "/browser-workflow.js":
                self.send_body(script, "text/javascript; charset=utf-8")
            elif lane is not None:
                guest = self.server.snapshot(lanes=(lane,))
                workflow = controls.snapshot((lane,))[lane]
                saved = guest.get("fixture_status", {}).get(lane, {}).get("readback_verified") is True
                if saved:
                    workflow["can_retry"] = False
                    if workflow["state"] in ("ready", "inconclusive"):
                        workflow.update(state="recheck_saved", can_check=False)
                self.send_json({"guest": guest, "workflow": workflow})
            elif self.path in ("/browser-runs", "/browser-controls"):
                view = {"token": token, "paired_input_waiting": controls.waiting_for_paired_input(),
                        "paired_linux_boots": controls.paired_boots,
                        "paired_boot_proof_required": controls.require_distinct_boots}
                if controls.inventory_check is not None:
                    view["fusion_inventory"] = controls.fusion_inventory
                if self.path == "/browser-runs":
                    view["workspaces"] = controls.snapshot(LANES)
                if evidence is not None:
                    view["evidence"] = evidence.snapshot()
                    view["mixed_evidence"] = mixed_evidence.snapshot()
                if pairing_controls is not None:
                    view["pairings"] = pairing_controls.snapshot(LANES)
                self.send_json(view)
            else:
                super().do_GET()

        def do_POST(self):
            lane = RUN_PATHS.get(self.path)
            stop_lane = STOP_PATHS.get(self.path)
            retry_lane = RETRY_PATHS.get(self.path)
            host_action = HOST_POINTER_PATHS.get(self.path) if host_pointer is not None else None
            dual_run = self.path in DUAL_RUN_PATHS
            read_lane = RESULT_PATHS.get(self.path)
            check_startup = self.path == "/browser-check-startup" and controls.startup_check is not None
            save_evidence = {"/browser-evidence": evidence, "/browser-mixed-evidence": mixed_evidence}.get(self.path)
            check_reopen = self.path == "/browser-check-reopen" and reopen_capture is not None
            pairing_action = PAIR_PATHS.get(self.path) if pairing_controls is not None else None
            if (lane is None and stop_lane is None and retry_lane is None and not dual_run and read_lane is None
                    and not save_evidence and not check_reopen and not check_startup
                    and pairing_action is None and host_action is None):
                self.send_error(404)
                return
            if (self.headers.get("Host") != origin.removeprefix("http://") or self.headers.get("Origin") != origin
                    or not hmac.compare_digest(self.headers.get("X-Owner-Action", "").encode(), token.encode())):
                self.send_error(403)
            elif host_action is not None:
                self.host_pointer_action(host_action)
            elif self.headers.get("Content-Length", "0") != "0" or "Transfer-Encoding" in self.headers:
                self.send_error(400)
            elif check_startup:
                try:
                    self.send_json(controls.startup_status())
                except (Denied, OSError, ValueError, sqlite3.Error):
                    self.send_error(503)
            elif stop_lane is not None:
                if controls.request_stop(stop_lane, self.headers.get("X-Owner-Run", "")):
                    self.send_json({"accepted": True})
                else:
                    self.send_error(409)
            elif retry_lane is not None:
                try:
                    self.send_json({"state": controls.request_retry(retry_lane, self.headers.get("X-Owner-Run", ""))})
                except (Denied, sqlite3.Error):
                    self.send_error(409)
            elif read_lane is not None:
                try:
                    self.send_json(controls.read_saved(read_lane))
                except (Denied, OSError, ValueError, sqlite3.Error):
                    self.send_error(409)
            elif check_reopen:
                try:
                    workspaces, boot_state, fusion_state, timing_allowed = controls.verify_reopen(
                        reopen_capture, binding_seal, assignment_seal)
                    result = {"workspaces": workspaces, "paired_linux_boots": boot_state}
                    if fusion_state is not None:
                        result["paired_fusion_assignments"] = fusion_state
                    if reopen_review is not None:
                        result["timing_review"] = reopen_review if timing_allowed else None
                    self.send_json(result)
                except (Denied, OSError, ValueError, sqlite3.Error):
                    self.send_error(409)
            elif pairing_action is not None:
                try:
                    self.send_json(pairing_controls.action(*pairing_action, self.headers.get("X-Owner-Pairing-Revision", "")))
                except (Denied, ValueError):
                    self.send_error(409)
                except (OSError, sqlite3.Error):
                    self.send_error(503)
            elif save_evidence:
                try:
                    if save_evidence.save():
                        self.send_json(save_evidence.snapshot())
                    else:
                        self.send_error(409)
                except (Denied, ValueError):
                    self.send_error(409)
                except (OSError, sqlite3.Error):
                    self.send_error(503)
            elif (controls.request_both(synchronize_input=self.path == "/browser-run-pair") if dual_run
                  else controls.request(lane)):
                self.send_json({"accepted": True})
            else:
                self.send_error(409)

        def host_pointer_action(self, action):
            if "Transfer-Encoding" in self.headers:
                self.send_error(400)
                return
            body = None
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if action == "save":
                    if not 0 < size <= 1024 or self.headers.get("Content-Type") != "application/json":
                        raise ValueError("Invalid host pointer check length")
                    self.connection.settimeout(2)
                    body = json.loads(self.rfile.read(size))
                elif size != 0:
                    raise ValueError("Unexpected host pointer check data")
                self.send_json(host_pointer.handle(action, self.headers.get("X-Owner-Host-Check", ""), body,
                                                   self.headers.get("X-Owner-Host-Press", "")))
            except ValueError:
                self.send_error(400)
            except FileExistsError:
                self.send_error(409)
            except OSError:
                self.send_error(503)

    server.RequestHandlerClass = BrowserWorkflowHandler
