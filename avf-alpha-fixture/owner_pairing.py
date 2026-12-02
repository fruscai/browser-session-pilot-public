"""Approve one existing Codex chat and its authenticated owned Chromium guest."""
from concurrent.futures import Future
from contextlib import closing
from dataclasses import dataclass, field
import hashlib
import hmac
import os
from pathlib import Path
import runpy
import secrets
import sqlite3
from threading import Lock
import time

from codex_binding import API_FIRST_TOOL, FIXTURE_INPUT_TOOL, FIXTURE_PREVIEW_TOOL, NAMESPACE, Denied, Identity, Registry, WorkspaceRoute
from codex_stdio import CodexStdio, reported_thread_state
from owner_provider import private_path, private_provider_process
from owner_status_check import require_reduced_config


def check_owner_chat_tools(home, authority, config, pairing_path, workspace):
    """Observe exact tool requests from one opted-in existing chat without guest handlers."""
    probe_path = Path(__file__).resolve().parents[1] / "fusion-guest-probe.py"
    guest = runpy.run_path(str(probe_path))["configured_probe"](config, check_saved_pairing=True).routes.get(workspace)
    if guest is None or guest.codex_identity.authority != authority:
        raise Denied("Select an assigned guest and exact provider authority")
    with closing(Registry(pairing_path, read_only=True)) as registry, private_provider_process(home, reduced_tools=True) as process:
        relay = CodexStdio(process, registry, authority, None)
        try:
            relay.initialize()
            response, _ = relay._request_response("config/read", {"includeLayers": False, "cwd": str(home)}, 10)
            require_reduced_config(response)
            relay.binding.owner_principal = relay.owner_principal(home)
            thread = guest.codex_identity.session
            relay.pin_loaded_workspace(thread_id=thread, workspace=workspace, desktop=guest.inventory_id,
                                       endpoint=guest.endpoint_id, resume_existing=True)
            route = relay.binding.current_owner_route(workspace, idle=True)
            if route is None:
                raise Denied("The workspace requires its exact attached and idle chat")
            return observe_chat_tools(relay, route, home)
        finally:
            relay.binding.close()


TOOL_PROBE_PROMPT = (
    "This is an owner-authorized tool registration check. All guest handlers are disabled in this session. "
    "Call parallel_browser.workspace_api_first once with {}, parallel_browser.workspace_fixture_preview once with {}, "
    'and parallel_browser.workspace_fixture_input once with {"actions":[{},{}]}. The empty objects are probe arguments. '
    "Use only these calls and take no other actions. If a tool is unavailable, say so and finish."
)
TOOL_PROBE_ARGUMENTS = {API_FIRST_TOOL: {}, FIXTURE_PREVIEW_TOOL: {}, FIXTURE_INPUT_TOOL: {"actions": [{}, {}]}}


def observe_chat_tools(relay, route, home):
    response, detached = relay._request_response("turn/start", {
        "threadId": route.identity.session, "input": [{"type": "text", "text": TOOL_PROBE_PROMPT}],
        "cwd": str(home), "environments": [], "approvalPolicy": "never",
        "sandboxPolicy": {"type": "readOnly", "networkAccess": False},
    }, 10, watch_thread=route.identity.session)
    result = response.get("result")
    turn = result.get("turn") if isinstance(result, dict) and "error" not in response else None
    if (detached or not isinstance(turn, dict) or type(turn.get("id")) is not str
            or not turn["id"] or turn.get("status") != "inProgress"):
        raise Denied("The selected chat did not acknowledge the tool-check turn")
    turn_id = turn["id"]
    observed = set()
    relay.deadline = time.monotonic() + 45
    while True:
        message = relay.binding.read_message()
        if not isinstance(message, dict):
            raise Denied("The selected tool-check turn did not finish")
        relay.check_account_event(message)
        method, request_id, params = message.get("method"), message.get("id"), message.get("params")
        if method == "item/tool/call":
            if type(request_id) not in (int, str):
                raise Denied("Invalid tool-check request")
            tool = params.get("tool") if isinstance(params, dict) else None
            success = False
            if (type(tool) is str and tool in TOOL_PROBE_ARGUMENTS and tool not in observed
                    and params.get("namespace") == NAMESPACE and params.get("arguments") == TOOL_PROBE_ARGUMENTS[tool]):
                try:
                    relay.binding.confirm_probe_call(route, turn_id, params)
                except (Denied, sqlite3.Error):
                    pass
                else:
                    success = True
                    observed.add(tool)
            relay._send({"id": request_id, "result": relay.binding._result(
                success, "Tool request observed. Guest handlers are disabled." if success else "Tool check refused.")})
        elif type(request_id) in (int, str):
            relay._send({"id": request_id, "error": {"code": -32601, "message": "Tool check cannot approve requests."}})
        else:
            terminal = params.get("turn") if isinstance(params, dict) else None
            if (method == "turn/completed" and isinstance(terminal, dict) and terminal.get("id") == turn_id
                    and params.get("threadId") == route.identity.session):
                relay.binding.check_turn(route, turn_id)
                relay.binding.handle_message(message)
                state = terminal.get("status")
                complete = state == "completed" and observed == TOOL_PROBE_ARGUMENTS.keys()
                return {"workspace": route.workspace, "tool_calls_verified": complete,
                        "observed": {name: name in observed for name in TOOL_PROBE_ARGUMENTS}}
            relay.binding.handle_message(message)


def check_owner_chats(home, threads):
    """Read exact chat metadata without resuming a chat, registering a tool or contacting a guest."""
    statuses = {"idle": "idle", "notLoaded": "stored_unloaded", "active": "busy",
                "direct_input_disabled": "direct_input_disabled"}
    workspaces = dict.fromkeys(("alpha", "beta"), "unconfigured")
    with private_provider_process(home, reduced_tools=True) as process:
        relay = CodexStdio(process, None, "owner-chat-check", None)
        relay.initialize()
        response, _ = relay._request_response("config/read", {"includeLayers": False, "cwd": str(home)}, 10)
        require_reduced_config(response)
        principal = relay.owner_principal(home)
        relay.binding.owner_principal = principal
        for lane, thread in threads.items():
            try:
                state = relay.read_existing_thread(thread, direct_input=True)
            except Denied:
                state = None
            workspaces[lane] = statuses.get(state, "unavailable")
        if relay.owner_principal(home) != principal:
            raise Denied("The Codex account changed during the chat check")
    return {"workspaces": workspaces, "account_verified": True, "fixture_tool_registration": "unverified",
            "guest_binding_verified": False}


def pairing_destination(value):
    path = Path(value)
    if not path.is_absolute():
        raise ValueError("Use an absolute pairing registry path in a private directory.")
    private_path(str(path.parent), "pairing directory", directory=True)
    if path.exists() or path.is_symlink():
        return private_path(str(path), "pairing registry")
    return path


def approve_owner_pairing(home, authority, config, pairing_path, workspace):
    probe_path = Path(__file__).resolve().parents[1] / "fusion-guest-probe.py"
    probe = runpy.run_path(str(probe_path))["configured_probe"](config, check_saved_pairing=True)
    return approve_route(home, authority, probe, pairing_path, workspace)


def ensure_registry_path(pairing_path):
    try:
        fd = os.open(pairing_path, os.O_WRONLY | os.O_NOFOLLOW | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        os.close(fd)
    return private_path(str(pairing_path), "pairing registry")


def approve_route(home, authority, probe, pairing_path, workspace, *, expected_principal=None, still_connected=None):
    route = probe.routes.get(workspace)
    if route is None or route.codex_identity.authority != authority:
        raise Denied("Select an assigned guest and exact provider authority")
    binding = WorkspaceRoute(route.codex_identity, workspace, route.inventory_id, "", route.endpoint_id)

    with private_provider_process(home, reduced_tools=True) as process:
        relay = CodexStdio(process, None, authority, probe.read_bound_status)
        relay.initialize()
        config_response, _ = relay._request_response("config/read", {"includeLayers": False, "cwd": str(home)}, 10)
        require_reduced_config(config_response)
        principal = relay.owner_principal(home)
        if expected_principal is not None and principal != expected_principal:
            raise Denied("The approved provider account changed")
        relay.binding.owner_principal = principal
        thread = route.codex_identity.session
        if relay.read_existing_thread(thread, direct_input=True) not in ("idle", "notLoaded"):
            raise Denied("Select an existing idle or unloaded Codex chat without a direct-input restriction")
        guest_session = probe.owned_action_session(binding)
        if (relay.read_existing_thread(thread, direct_input=True) not in ("idle", "notLoaded")
                or relay.owner_principal(home) != principal or probe.owned_action_session(binding) != guest_session):
            raise Denied("The guest or Codex route changed during pairing")
        if still_connected is not None and not still_connected():
            raise Denied("The owner viewer lost its provider connection")
        path = ensure_registry_path(pairing_path)
        with closing(Registry(path)) as registry:
            state = registry.bind_owner(route.codex_identity, workspace, route.inventory_id, route.endpoint_id, principal)
        return {"workspace": workspace, "pairing": state, "provider_tool_use_verified": False}


@dataclass
class Attachment:
    route: WorkspaceRoute
    deadline: float
    phase: str = "read"
    request_id: str | None = None
    done: Future = field(default_factory=Future)


class OwnerAttachments:
    """Multiplex bounded, exact-chat reconnects on the viewer's only reader."""

    def __init__(self, binding, threads):
        self.binding = binding
        self.threads = frozenset(threads)
        self.pending = {}
        self.lock = Lock()
        self.closed = False

    def attach(self, route):
        thread = route.identity.session
        attempt = Attachment(route, time.monotonic() + 20)
        with self.lock:
            if self.closed or thread not in self.threads or thread in self.pending:
                raise Denied("The selected chat cannot reconnect")
            self.pending[thread] = attempt
        try:
            if not attempt.done.result(timeout=max(0, attempt.deadline - time.monotonic())):
                raise Denied("The selected chat did not reconnect")
        except TimeoutError:
            raise Denied("The selected chat did not respond in time") from None
        finally:
            with self.lock:
                self.pending.pop(thread, None)

    def dispatch(self, counts):
        commands = []
        with self.lock:
            for thread, attempt in self.pending.items():
                if attempt.done.done():
                    continue
                if time.monotonic() >= attempt.deadline:
                    attempt.done.set_result(False)
                    continue
                if attempt.request_id is not None:
                    continue
                try:
                    self.binding.check_owner_attachment(attempt.route)
                except (Denied, sqlite3.Error):
                    attempt.done.set_result(False)
                    continue
                if counts[thread]:
                    attempt.done.set_result(False)
                    continue
                attempt.request_id = "owner-attach-" + secrets.token_hex(16)
                if attempt.phase == "resume":
                    method, params = "thread/resume", {"threadId": thread, "excludeTurns": True}
                else:
                    method, params = "thread/read", {"threadId": thread, "includeTurns": False}
                commands.append({"id": attempt.request_id, "method": method, "params": params})
        return commands

    def observe(self, message, counts):
        if not isinstance(message, dict):
            return
        with self.lock:
            for thread, attempt in self.pending.items():
                if attempt.done.done():
                    continue
                if "method" in message:
                    params = message.get("params")
                    if (self.binding.detached_thread(message) == thread
                            or ("id" not in message and message["method"] == "turn/started"
                                and isinstance(params, dict) and params.get("threadId") == thread)):
                        attempt.done.set_result(False)
                    continue
                if attempt.request_id is None or message.get("id") != attempt.request_id:
                    continue
                if time.monotonic() >= attempt.deadline or counts[thread]:
                    attempt.done.set_result(False)
                    continue
                try:
                    state = reported_thread_state(message, thread, direct_input=True)
                    if attempt.phase == "read" and state == "notLoaded":
                        attempt.phase = "resume"
                    elif attempt.phase == "resume" and state in (None, "idle", "notLoaded"):
                        attempt.phase = "verify"
                    elif state == "idle":
                        self.binding.check_owner_attachment(attempt.route, pin=True)
                        attempt.done.set_result(True)
                    else:
                        attempt.done.set_result(False)
                except (Denied, sqlite3.Error):
                    attempt.done.set_result(False)
                attempt.request_id = None

    def close(self):
        with self.lock:
            self.closed = True
            for attempt in self.pending.values():
                if not attempt.done.done():
                    attempt.done.set_result(False)


class OwnerPairingControls:
    """Apply owner actions to the routes already selected at dashboard startup."""

    def __init__(self, relay, probe, home, pairing_path, view_key):
        self.relay = relay
        self.probe = probe
        self.home = home
        self.path = pairing_path
        self.authority = relay.binding.authority
        self.principal = relay.binding.owner_principal
        self.view_key = view_key
        self.operations = {lane: Lock() for lane in probe.routes}
        self.attachments = OwnerAttachments(relay.binding, (
            route.codex_identity.session for route in probe.routes.values()
            if route.codex_identity.authority == self.authority
        ))

    def connected(self):
        return self.principal is not None and self.relay.provider_state() == "connected"

    def selected(self, lane):
        route = self.probe.routes.get(lane)
        return route if route and route.codex_identity.authority == self.authority else None

    def revoke_token(self, lane, revision):
        return hmac.new(self.view_key, f"{lane}:{revision}".encode(), hashlib.sha256).hexdigest()

    def snapshot(self, lanes):
        result = {lane: {"state": "unavailable"} for lane in lanes}
        if not self.connected():
            return result
        try:
            with closing(Registry(self.path, read_only=True)) as registry:
                for lane in lanes:
                    route = self.selected(lane)
                    if route is None:
                        continue
                    if self.operations[lane].locked():
                        result[lane] = {"state": "updating"}
                        continue
                    try:
                        revision = registry.owner_revision(route.codex_identity, lane, route.inventory_id,
                                                           route.endpoint_id, self.principal)
                    except Denied:
                        result[lane] = {"state": "approval_needed"}
                        continue
                    current = self.relay.binding.current_owner_route(lane)
                    result[lane] = {"state": "attached" if current and current.revision == revision else "saved_attach",
                                    "revoke_token": self.revoke_token(lane, revision)}
        except (OSError, sqlite3.Error):
            return {lane: {"state": "unavailable"} for lane in lanes}
        return result

    def action(self, action, lane, revision_token):
        route = self.selected(lane)
        if route is None or not self.connected():
            raise Denied("The selected pairing route is unavailable")
        operation = self.operations[lane]
        if not operation.acquire(blocking=False):
            raise Denied("The selected pairing already has an ongoing action")
        try:
            if action == "pair":
                if self.relay.binding.current_owner_route(lane) is not None:
                    raise Denied("The exact workspace is already attached")
                return approve_route(self.home, self.authority, self.probe, self.path, lane,
                                     expected_principal=self.principal, still_connected=self.connected)
            path = private_path(str(self.path), "pairing registry")
            with closing(Registry(path)) as registry:
                fields = (route.codex_identity, lane, route.inventory_id, route.endpoint_id, self.principal)
                revision = registry.owner_revision(*fields)
                if not hmac.compare_digest(self.revoke_token(lane, revision).encode(), revision_token.encode()):
                    raise Denied("The displayed pairing has expired")
                if not self.connected():
                    raise Denied("The owner viewer lost its provider connection")
                if action == "revoke":
                    registry.revoke_owner(*fields, revision)
                    return {"workspace": lane, "pairing": "revoked"}
                if action != "attach":
                    raise Denied("Unknown pairing action")
            identity = Identity(*route.codex_identity.fields())
            binding = WorkspaceRoute(identity, lane, route.inventory_id, revision, route.endpoint_id)
            self.probe.owned_action_session(binding)
            self.attachments.attach(binding)
            return {"workspace": lane, "pairing": "attached"}
        finally:
            operation.release()
