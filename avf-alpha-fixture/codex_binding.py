"""Read-only guest dispatch for requests on a host-owned Codex App Server pipe."""
from contextlib import contextmanager
from dataclasses import dataclass, replace
import json
from pathlib import Path
import runpy
import sqlite3
from threading import Lock
import time

_PAIRING = runpy.run_path(str(Path(__file__).resolve().parents[1] / "workspace-pairing.py"))
Identity = _PAIRING["Identity"]
Registry = _PAIRING["Registry"]
Denied = _PAIRING["Denied"]

NAMESPACE = "parallel_browser"
TOOL = "workspace_status"
AVF_PREVIEW_TOOL = "workspace_avf_preview"
API_FIRST_TOOL = "workspace_api_first"
FIXTURE_PREVIEW_TOOL = "workspace_fixture_preview"
FIXTURE_INPUT_TOOL = "workspace_fixture_input"
MAX_LINE = 65_536
MAX_PROVIDER_FRAME = 1_048_576
GUEST_READ_TTL_MS = 10_000


@dataclass(frozen=True)
class WorkspaceRoute:
    identity: Identity
    workspace: str
    desktop: str
    revision: str
    endpoint: str | None


@dataclass(frozen=True)
class GuestRead:
    route: WorkspaceRoute
    session: str
    expires_monotonic_ms: int
    api_state: str | None = None
    browser_holds: dict | None = None
    turn: str | None = None
    guest_state: str | None = None
    workflow_window_us: tuple[int, int] | None = None


@dataclass(frozen=True)
class InputInterval:
    route: WorkspaceRoute
    started_ns: int
    finished_ns: int | None = None
    verified: bool = False


@dataclass(frozen=True)
class InputGrant:
    route: WorkspaceRoute
    turn: str
    session: str
    token: str
    no_write_observed_us: int
    previewed: bool = False


class CodexBinding:
    """Consume provider requests only from the private pipe supplied by the host.

    The controller pins owner-approved workspace bindings. Only live lifecycle
    notifications from that same provider pipe open and close turn scopes.
    Tool arguments cannot select a thread or a destination.
    """

    def __init__(self, registry, authority, provider_stdout, read_status, *, try_api_first=None,
                 read_fixture_preview=None, run_fixture_input=None, read_avf_preview=None):
        self.registry = registry
        self.authority = authority
        self.owner_principal = None
        self.provider_stdout = provider_stdout
        self.read_status = read_status
        self.try_api_first = try_api_first
        self.read_fixture_preview = read_fixture_preview
        self.run_fixture_input = run_fixture_input
        self.read_avf_preview = read_avf_preview
        self.routes = {}
        self.active = {}
        self.suspended = set()
        self.seen = {}
        self.observed_turns = set()
        self._input_grants = {}
        self._input_intervals = {}
        self.closed = False
        self._scope_lock = Lock()
        self._guest_reads = {}
        self._guest_reads_lock = Lock()

    def recent_guest_reads(self):
        """Copy private read receipts for the owner view on another thread."""
        with self._guest_reads_lock:
            return tuple(self._guest_reads.values())

    def controller_snapshot(self):
        with self._scope_lock:
            return tuple(self.routes.values()), tuple(self._input_intervals.values())

    def current_workspaces(self):
        workspaces = []
        with self._scope_lock:
            for route in self.routes.values():
                try:
                    self.check_current_route(route)
                except (Denied, sqlite3.Error):
                    continue
                workspaces.append(route.workspace)
        return sorted(workspaces)

    def current_owner_route(self, workspace, *, idle=False):
        with self._scope_lock:
            for thread, route in self.routes.items():
                if route.workspace == workspace and (not idle or thread not in self.active):
                    try:
                        self.check_current_route(route)
                    except (Denied, sqlite3.Error):
                        break
                    return route
        return None

    @classmethod
    def for_owner_session(cls, registry, authority, provider_stdout, session):
        return cls(registry, authority, provider_stdout,
                   lambda route: session.read_bound_status(route.workspace, route.desktop))

    def workspace_route(self, *, thread_id, workspace, desktop, endpoint=None):
        """Check the exact owner-selected persisted binding."""
        if type(thread_id) is not str or not thread_id or thread_id in self.routes:
            raise Denied("Workspace scope unavailable")
        identity = Identity("codex", self.authority, thread_id)
        try:
            revision = self.binding_revision(identity, workspace, desktop, endpoint)
        except sqlite3.Error as error:
            raise Denied("Pairing registry unavailable") from error
        return WorkspaceRoute(identity, workspace, desktop, revision, endpoint)

    def binding_revision(self, identity, workspace, desktop, endpoint):
        if self.owner_principal is not None:
            return self.registry.owner_revision(identity, workspace, desktop, endpoint, self.owner_principal)
        return self.registry.revision(identity, workspace, desktop, endpoint=endpoint)

    def pin_workspace(self, *, thread_id, workspace, desktop, endpoint=None, expected=None):
        """Pin the verified route until the provider detaches it or the pipe closes."""
        route = self.workspace_route(thread_id=thread_id, workspace=workspace, desktop=desktop, endpoint=endpoint)
        if expected is not None and route != expected:
            raise Denied("Workspace binding changed during the provider read")
        self.routes[thread_id] = route

    def check_owner_attachment(self, route, *, pin=False):
        """Restore a current owner-approved route only when no old turn is active."""
        thread = route.identity.session
        with self._scope_lock:
            if (self.closed or self.owner_principal is None or route.identity.provider != "codex"
                    or route.identity.authority != self.authority or not route.endpoint
                    or thread in self.active or self.routes.get(thread) == route):
                raise Denied("The selected owner route cannot be attached")
            self.check_current_route(route)
            if pin:
                self._unpin_locked(thread)
                self.routes[thread] = route

    def _unpin_locked(self, thread):
        self.routes.pop(thread, None)
        self.active.pop(thread, None)
        self.suspended.discard(thread)
        self.seen.pop(thread, None)
        self._input_grants.pop(thread, None)
        self._input_intervals.pop(thread, None)
        with self._guest_reads_lock:
            self._guest_reads.pop((thread, TOOL), None)
            self._guest_reads.pop((thread, API_FIRST_TOOL), None)

    def _observe_turn(self, message):
        params = message.get("params")
        if "id" in message or not isinstance(params, dict):
            return
        thread_id = params.get("threadId")
        turn = params.get("turn")
        if type(thread_id) is not str or thread_id not in self.routes or not isinstance(turn, dict):
            return
        turn_id = turn.get("id")
        if type(turn_id) is not str or not turn_id:
            return
        if message["method"] == "turn/completed":
            if self.active.get(thread_id) == turn_id and turn.get("status") in ("completed", "interrupted", "failed"):
                del self.active[thread_id]
                del self.seen[thread_id]
                self.suspended.discard(thread_id)
                self._input_grants.pop(thread_id, None)
                self.discard_unverified_interval(thread_id)
            return
        event = (thread_id, turn_id)
        if (turn.get("status") != "inProgress" or thread_id in self.active
                or event in self.observed_turns or len(self.observed_turns) >= 256):
            return
        self.observed_turns.add(event)
        self.active[thread_id] = turn_id
        self.seen[thread_id] = set()

    def next_request(self):
        """Return a dynamic-tool response, or None for unrelated provider traffic."""
        if self.closed:
            return None
        return self.handle_message(self.read_message())

    def read_message(self):
        return self.decode_message(self.provider_stdout.readline(MAX_PROVIDER_FRAME + 1))

    def decode_message(self, line):
        if not line or len(line) > MAX_PROVIDER_FRAME or not line.endswith(b"\n"):
            self.close()
            if line:
                raise ValueError("Provider frame too large or incomplete")
            return None
        try:
            message = json.loads(line)
            # App Server may echo the image in its completion notifications.
            if len(line) > MAX_LINE and (not isinstance(message, dict) or "id" in message
                    or message.get("method") not in ("item/completed", "turn/completed")):
                raise ValueError("Provider request exceeds its frame limit")
            return message
        except (ValueError, UnicodeError):
            self.close()
            raise

    @staticmethod
    def detached_thread(message):
        """Identify provider notifications that remove a chat's live scope."""
        if not isinstance(message, dict) or "id" in message or not isinstance(message.get("params"), dict):
            return None
        method, params = message.get("method"), message["params"]
        thread_id = params.get("threadId")
        if type(thread_id) is not str:
            return None
        if method in ("thread/closed", "thread/archived", "thread/deleted"):
            return thread_id
        status = params.get("status")
        if (method == "thread/status/changed" and isinstance(status, dict)
                and status.get("type") in ("notLoaded", "systemError")):
            return thread_id
        return None

    def handle_message(self, message):
        if self.closed or not isinstance(message, dict):
            return None
        detached = self.detached_thread(message)
        if detached is not None:
            with self._scope_lock:
                self._unpin_locked(detached)
            return None
        method = message.get("method")
        if method in ("turn/started", "turn/completed"):
            with self._scope_lock:
                self._observe_turn(message)
            return None
        if method != "item/tool/call":
            return None
        request_id = message.get("id")
        if type(request_id) not in (str, int):
            raise ValueError("Invalid provider request ID")
        try:
            result = self._dispatch(message.get("params"))
        except (Denied, OSError, sqlite3.Error):
            result = self._result(False, "Guest route unavailable.")
        return {"id": request_id, "result": result}

    def close(self):
        with self._scope_lock:
            self.closed = True
            self.routes.clear()
            self.active.clear()
            self.suspended.clear()
            self.seen.clear()
            self._input_grants.clear()
            self._input_intervals.clear()
            with self._guest_reads_lock:
                self._guest_reads.clear()

    def schedulable_thread(self, message):
        if not isinstance(message, dict) or message.get("method") != "item/tool/call":
            return None
        params = message.get("params")
        if not isinstance(params, dict) or type(params.get("threadId")) is not str:
            return None
        thread = params["threadId"]
        with self._scope_lock:
            turn = self.active.get(thread)
            return thread if turn is not None and turn == params.get("turnId") else None

    def check_current_route(self, route):
        current = self.binding_revision(route.identity, route.workspace, route.desktop, route.endpoint)
        if current != route.revision:
            raise Denied("Guest binding changed")

    def check_turn(self, route, turn):
        thread = route.identity.session
        if (self.closed or self.routes.get(thread) != route or self.active.get(thread) != turn
                or thread in self.suspended):
            raise Denied("Turn scope ended")
        self.check_current_route(route)

    def confirm_probe_call(self, route, turn, params):
        """Verify provenance of a diagnostic call without obtaining a guest grant."""
        call_id = params.get("callId")
        if (params.get("threadId") != route.identity.session or params.get("turnId") != turn
                or type(call_id) is not str or not call_id):
            raise Denied("The tool probe does not match the selected turn")
        with self._scope_lock:
            self.check_turn(route, turn)
            seen = self.seen[route.identity.session]
            if call_id in seen or len(seen) >= 256:
                raise Denied("The tool probe call was already handled")
            seen.add(call_id)

    def suspend_turn(self, route, turn):
        """Withhold further tool dispatch while awaiting this exact turn's terminal event."""
        thread = route.identity.session
        with self._scope_lock:
            if not turn or self.closed or self.routes.get(thread) != route or self.active.get(thread) != turn:
                return False
            self.suspended.add(thread)
            self._input_grants.pop(thread, None)
            self.discard_unverified_interval(thread)
            return True

    def discard_unverified_interval(self, thread):
        interval = self._input_intervals.get(thread)
        if interval is not None and not interval.verified:
            self._input_intervals.pop(thread)

    @contextmanager
    def observe_input_post(self, route, turn):
        thread = route.identity.session
        with self._scope_lock:
            self.check_turn(route, turn)
            interval = InputInterval(route, time.monotonic_ns())
            self._input_intervals[thread] = interval
        try:
            yield
        finally:
            with self._scope_lock:
                if self._input_intervals.get(thread) is interval:
                    self._input_intervals[thread] = replace(interval, finished_ns=time.monotonic_ns())

    def _dispatch(self, params):
        if not isinstance(params, dict) or params.get("namespace") != NAMESPACE:
            raise Denied("Unsupported tool or arguments")
        tool = params.get("tool")
        args = params.get("arguments")
        if tool == FIXTURE_INPUT_TOOL and self.run_fixture_input is not None:
            if not isinstance(args, dict) or set(args) != {"actions"} or not isinstance(args["actions"], list) \
                    or not 2 <= len(args["actions"]) <= 12:
                raise Denied("Invalid owned input batch")
        else:
            enabled_reads = {TOOL: self.read_status, API_FIRST_TOOL: self.try_api_first,
                             FIXTURE_PREVIEW_TOOL: self.read_fixture_preview, AVF_PREVIEW_TOOL: self.read_avf_preview}
            if type(tool) is not str or args != {} or enabled_reads.get(tool) is None:
                raise Denied("Unsupported guest tool or arguments")
        thread_id = params.get("threadId")
        call_id = params.get("callId")
        if type(thread_id) is not str or type(call_id) is not str or not call_id:
            raise Denied("Invalid caller context")
        with self._scope_lock:
            route = self.routes.get(thread_id)
            active_turn = self.active.get(thread_id)
            if route is None or active_turn is None or params.get("turnId") != active_turn:
                raise Denied("Turn scope unavailable")
            seen = self.seen[thread_id]
            if call_id in seen or len(seen) >= 256:
                raise Denied("Call already handled or turn limit reached")
            self.check_turn(route, active_turn)
            seen.add(call_id)
            grant = None
            if tool in (FIXTURE_PREVIEW_TOOL, FIXTURE_INPUT_TOOL):
                grant = self._input_grants.get(thread_id)
                if grant is None or (grant.route, grant.turn) != (route, active_turn):
                    raise Denied("No current owned input grant")
                if tool == FIXTURE_INPUT_TOOL:
                    if not grant.previewed:
                        raise Denied("Inspect the assigned guest under this grant before sending input")
                    del self._input_grants[thread_id]

        def recheck(binding):
            with self._scope_lock:
                self.check_turn(binding, active_turn)

        if tool == AVF_PREVIEW_TOOL:
            image_url = self.read_avf_preview(route)
            recheck(route)
            return {"success": True, "contentItems": [{"type": "inputImage", "imageUrl": image_url}]}
        if tool == FIXTURE_PREVIEW_TOOL:
            if grant.previewed:
                raise Denied("The current input grant already has a preview")
            image_url = self.read_fixture_preview(route, grant.session, grant.token)
            with self._scope_lock:
                self.check_turn(route, active_turn)
                if self._input_grants.get(thread_id) is not grant:
                    raise Denied("Owned input grant changed")
                self._input_grants[thread_id] = replace(grant, previewed=True)
            return {"success": True, "contentItems": [{"type": "inputImage", "imageUrl": image_url}]}
        if tool == FIXTURE_INPUT_TOOL:
            try:
                state, browser_holds = self.run_fixture_input(
                    route, grant.session, grant.token, args["actions"], recheck,
                    lambda: self.observe_input_post(route, active_turn))
                with self._scope_lock:
                    self.check_turn(route, active_turn)
                    if state not in ("gui_saved", "gui_unconfirmed"):
                        raise Denied("Owned input outcome unavailable")
                    interval = self._input_intervals.get(thread_id)
                    if state == "gui_saved" and interval is not None and interval.finished_ns is not None:
                        self._input_intervals[thread_id] = replace(interval, verified=True)
                        if browser_holds is not None and "saved_readback_us" in browser_holds:
                            browser_holds = {**browser_holds, "controller_workflow": {
                                "api_no_write_us": grant.no_write_observed_us,
                                "input_started_us": interval.started_ns // 1000,
                                "input_finished_us": interval.finished_ns // 1000,
                                "saved_readback_us": browser_holds["saved_readback_us"],
                            }}
                        self.record_read(route, API_FIRST_TOOL, grant.session, api_state=state,
                                         browser_holds=browser_holds, turn=active_turn,
                                         workflow_window_us=(interval.started_ns // 1000, interval.finished_ns // 1000))
            finally:
                with self._scope_lock:
                    self.discard_unverified_interval(thread_id)
            return self._result(True, json.dumps({"workspace": route.workspace, "api_state": state}))
        window = None
        if tool == TOOL:
            status = self.read_status(route)
        else:
            started = time.monotonic_ns() // 1000
            status = self.try_api_first(route, recheck)
            if status["api_state"] == "saved":
                window = (started, time.monotonic_ns() // 1000)
        with self._scope_lock:
            self.check_turn(route, active_turn)
            return self._result(True, json.dumps(self.finish_read(tool, route, active_turn, status, workflow_window_us=window)))

    def finish_read(self, tool, route, active_turn, status, *, workflow_window_us=None):
        if tool == API_FIRST_TOOL:
            state = status["api_state"]
            if state not in ("saved", "gui_only", "blocked"):
                raise Denied("Owned API result unavailable")
            if self.run_fixture_input is not None and state == "gui_only" and status.get("input_grant") is not None:
                self._input_grants[route.identity.session] = InputGrant(route, active_turn, status["guest_session"],
                                                                       status["input_grant"], time.monotonic_ns() // 1000)
            self.record_read(route, tool, status["guest_session"], api_state=state, turn=active_turn,
                             workflow_window_us=workflow_window_us)
            return {"workspace": route.workspace, "api_state": state}
        if (not isinstance(status, dict) or status.get("workspace") != route.workspace
                or status.get("state") not in ("idle", "starting", "running", "stopped", "unavailable", "available")):
            raise Denied("Guest status unavailable")
        result = {"workspace": route.workspace, "state": status["state"]}
        session = status.get("guest_session")
        if status["state"] == "available":
            if type(status.get("fixture_readback_verified")) is not bool or type(session) is not str or not session:
                raise Denied("Owned fixture readback unavailable")
            result["fixture_readback_verified"] = status["fixture_readback_verified"]
        if type(session) is str and session:
            self.record_read(route, tool, session, turn=active_turn, guest_state=status["state"])
        return result

    def record_read(self, route, tool, session, *, api_state=None, browser_holds=None, turn=None, guest_state=None,
                    workflow_window_us=None):
        expiry = time.monotonic_ns() // 1_000_000 + GUEST_READ_TTL_MS
        with self._guest_reads_lock:
            self._guest_reads[(route.identity.session, tool)] = GuestRead(
                route, session, expiry, api_state=api_state, browser_holds=browser_holds, turn=turn, guest_state=guest_state,
                workflow_window_us=workflow_window_us,
            )

    @staticmethod
    def _result(success, text):
        return {"success": success, "contentItems": [{"type": "inputText", "text": text}]}
