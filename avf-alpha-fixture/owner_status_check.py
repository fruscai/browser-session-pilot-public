"""Correlate an explicitly requested owner check with its scoped guest read."""
from dataclasses import dataclass, field
import secrets
from threading import Lock
import time

from codex_binding import Denied, NAMESPACE, TOOL, WorkspaceRoute


CHECK_PROMPT = (
    "This is an owner-requested connection check. Call parallel_browser.workspace_status once with {}. "
    "Use no other tools, files or applications. If unavailable, say so and finish."
)
PENDING = ("queued", "checking", "stopping")
CHECK_DISABLED_FEATURES = ("apps", "browser_use", "browser_use_external", "computer_use", "goals", "hooks",
                           "in_app_browser", "multi_agent_v2", "plugins", "shell_tool")


class DiagnosticConfigError(ValueError):
    """The provider's effective config cannot serve a bounded status check."""


def require_reduced_config(response):
    result = response.get("result")
    config = result.get("config") if "error" not in response and isinstance(result, dict) else None
    flags = config.get("features") if isinstance(config, dict) else None
    if (not isinstance(flags, dict) or any(flags.get(name) is not False for name in CHECK_DISABLED_FEATURES)
            or config.get("web_search") != "disabled" or config.get("mcp_servers") != {}):
        raise DiagnosticConfigError("The Codex status check requires verified disabled tools and an empty MCP configuration.")


@dataclass
class Check:
    route: WorkspaceRoute
    session: str
    request_id: str
    deadline: float
    state: str = "queued"
    acknowledged: str | None = None
    started: str | None = None
    tools_seen: set = field(default_factory=set)
    read_until: int = 0
    interrupt_sent: bool = False
    fusion_assignment: tuple[str, str] | None = None


class OwnerTurns:
    """Track owner consent, provider lifecycle, and evidence for each requested turn."""

    expired_receipt_state = "ready"

    def __init__(self, binding, cwd, *, clock=time.monotonic):
        self.binding = binding
        self.cwd = str(cwd)
        self.clock = clock
        self.checks = {}
        self.lock = Lock()

    def expire(self, check):
        if check and check.state in PENDING and self.clock() >= check.deadline:
            check.state = {"checking": "unknown", "stopping": "stop_unconfirmed"}.get(check.state, "inconclusive")

    def can_queue(self, check):
        self.expire(check)
        return check is None or check.state not in (*PENDING, "unknown")

    def request(self, lane):
        with self.lock:
            if not self.can_queue(self.checks.get(lane)):
                return False
        route = self.binding.current_owner_route(lane, idle=True)
        if route is None:
            return False
        try:
            check = self.prepare_check(route)
        except (Denied, OSError, ValueError):
            return False
        if check is None:
            return False
        with self.lock:
            if not self.can_queue(self.checks.get(lane)):
                return False
            if self.binding.current_owner_route(lane, idle=True) != route:
                return False
            self.checks[lane] = check
            return True

    def prepare_check(self, route):
        session = self.ready_session(route)
        if session:
            return Check(route, session, "owner-check-" + secrets.token_hex(16), self.clock() + 90)
        return None

    def request_stop(self, lane, request_id):
        with self.lock:
            check = self.checks.get(lane)
            self.expire(check)
            if (check is None or check.request_id != request_id or check.state not in ("queued", "checking")
                    or self.binding.current_owner_route(lane) != check.route):
                return False
            if check.state == "queued":
                check.state = "stopped"
            else:
                check.state = "stopping"
                check.deadline = self.clock() + 15
                if check.acknowledged is not None and check.started == check.acknowledged:
                    self.binding.suspend_turn(check.route, check.acknowledged)
            return True

    def dispatch(self):
        """Called only by the pipe reader, which also tracks provider lifecycle."""
        with self.lock:
            messages = []
            for lane, check in self.checks.items():
                self.expire(check)
                if (check.state == "stopping" and not check.interrupt_sent and check.acknowledged is not None
                        and check.started == check.acknowledged
                        and self.binding.suspend_turn(check.route, check.acknowledged)):
                    check.interrupt_sent = True
                    messages.append({"id": "owner-stop-" + secrets.token_hex(16), "method": "turn/interrupt", "params": {
                        "threadId": check.route.identity.session, "turnId": check.acknowledged,
                    }})
                if check.state != "queued":
                    continue
                if (self.binding.current_owner_route(lane, idle=True) != check.route
                        or not self.available(check.route)):
                    check.state = "inconclusive"
                    continue
                check.state = "checking"
                messages.append({"id": check.request_id, "method": "turn/start", "params": {
                    "threadId": check.route.identity.session,
                    "input": [{"type": "text", "text": self.prompt}],
                    "cwd": self.cwd, "environments": [], "approvalPolicy": "never",
                    "sandboxPolicy": {"type": "readOnly", "networkAccess": False},
                }})
            return messages

    def observe(self, message):
        if not isinstance(message, dict):
            return
        with self.lock:
            method, params = message.get("method"), message.get("params")
            for lane, check in self.checks.items():
                self.expire(check)
                if check.state not in ("checking", "stopping", "stop_unconfirmed"):
                    continue
                stopping = check.state != "checking"
                if method is None and message.get("id") == check.request_id:
                    result = message.get("result")
                    turn = result.get("turn") if isinstance(result, dict) and "error" not in message else None
                    turn_id = turn.get("id") if isinstance(turn, dict) else None
                    if (check.acknowledged is not None or not isinstance(turn_id, str) or not turn_id
                            or turn.get("status") != "inProgress" or check.started not in (None, turn_id)):
                        check.state = "stop_unconfirmed" if stopping else "unknown"
                    else:
                        check.acknowledged = turn_id
                if ("id" in message or method not in ("turn/started", "turn/completed")
                        or not isinstance(params, dict) or params.get("threadId") != check.route.identity.session):
                    continue
                turn = params.get("turn")
                turn_id = turn.get("id") if isinstance(turn, dict) else None
                if not isinstance(turn_id, str) or not turn_id:
                    continue
                if method == "turn/started" and turn.get("status") == "inProgress":
                    if check.started is None and check.acknowledged in (None, turn_id):
                        check.started = turn_id
                    elif turn_id != check.started:
                        check.state = "stop_unconfirmed" if stopping else "unknown"
                if (method == "turn/completed" and turn_id == check.started == check.acknowledged
                        and turn.get("status") in ("completed", "interrupted", "failed")):
                    if stopping:
                        check.state = "stopped"
                        continue
                    check.state = "inconclusive"
                    if turn.get("status") == "completed" and self.binding.current_owner_route(lane) == check.route:
                        for read in self.binding.recent_guest_reads():
                            if (read.route == check.route and read.turn == turn_id and self.verified(read)
                                    and read.session == check.session
                                    and read.expires_monotonic_ms > self.clock() * 1000):
                                check.state = "passed"
                                check.read_until = read.expires_monotonic_ms

    def permits_tool(self, message):
        params = message.get("params")
        if not isinstance(params, dict) or params.get("namespace") != NAMESPACE:
            return False
        tool = params.get("tool")
        if type(tool) is not str or not self.tool_allowed(tool, params.get("arguments")):
            return False
        with self.lock:
            for check in self.checks.values():
                self.expire(check)
                if (check.state == "checking" and tool not in check.tools_seen and check.acknowledged is not None
                        and check.started == check.acknowledged == params.get("turnId")
                        and check.route.identity.session == params.get("threadId") and self.available(check.route)):
                    check.tools_seen.add(tool)
                    return True
        return False

    def snapshot(self, lanes):
        with self.lock:
            status = {}
            for lane in lanes:
                route = self.binding.current_owner_route(lane)
                check = self.checks.get(lane)
                self.expire(check)
                state = check.state if check and check.route == route else "ready"
                if state == "passed" and check.read_until <= self.clock() * 1000:
                    state = self.expired_receipt_state
                if route is None or not self.available(route):
                    state = "unavailable"
                idle = route is not None and self.binding.current_owner_route(lane, idle=True) == route
                status[lane] = {"state": state, "can_check": (idle and state != "unavailable" and self.can_queue(check))}
            return status


class OwnerStatusChecks(OwnerTurns):
    prompt = CHECK_PROMPT

    def __init__(self, binding, session, cwd, *, clock=time.monotonic):
        super().__init__(binding, cwd, clock=clock)
        self.session = session

    def ready_session(self, route):
        status = self.session.read_provider_status(route)
        return status["guest_session"] if status["state"] == "running" else None

    def available(self, route):
        try:
            return self.ready_session(route) is not None
        except (Denied, OSError):
            return False

    def tool_allowed(self, tool, args):
        return tool == TOOL and args == {}

    def verified(self, read):
        return read.guest_state == "running"
