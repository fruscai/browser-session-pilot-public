"""Relay approved guest tools over a controller-owned App Server subprocess."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import runpy
import secrets
import select
from threading import Event, Thread
import time

from codex_binding import (
    API_FIRST_TOOL, AVF_PREVIEW_TOOL, FIXTURE_INPUT_TOOL, FIXTURE_PREVIEW_TOOL, CodexBinding, Denied, MAX_LINE,
    MAX_PROVIDER_FRAME, NAMESPACE, Registry, TOOL,
)


STATUS_TOOL = {
    "type": "namespace",
    "name": NAMESPACE,
    "description": "Read the assigned Parallel Browser workspace status.",
    "tools": [{
        "name": TOOL,
        "description": "Return the current status of this chat's assigned workspace.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    }],
}

AVF_INSPECTION_TOOLS = {
    **STATUS_TOOL,
    "description": "Read status and a current frame of the assigned Apple Virtualization workspace.",
    "tools": [*STATUS_TOOL["tools"], {
        "name": AVF_PREVIEW_TOOL,
        "description": "Return the most recent fresh frame of this chat's assigned owned AVF guest.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    }],
}

FIXTURE_TOOLS = {
    **STATUS_TOOL,
    "description": "Check the assigned workspace and try its owned fixture API.",
    "tools": [*STATUS_TOOL["tools"], {
        "name": API_FIRST_TOOL,
        "description": "Try the assigned owned fixture API once and report its verified save or fallback state.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    }],
}

FIXTURE_INPUT_TOOLS = {
    **FIXTURE_TOOLS,
    "tools": [*FIXTURE_TOOLS["tools"], {
        "name": FIXTURE_PREVIEW_TOOL,
        "description": "Observe the assigned owned fixture once after an explicit API no-write.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    }, {
        "name": FIXTURE_INPUT_TOOL,
        "description": ("Use one batch on this chat's owned fixture after an explicit API no-write. "
                        "Send clicks as name, x and y, text as name and value, and Ctrl+A or Ctrl+R as name and keys."),
        "inputSchema": {
            "type": "object", "additionalProperties": False, "required": ["actions"],
            "properties": {"actions": {"type": "array", "minItems": 2, "maxItems": 12,
                                       "items": {"type": "object"}}},
        },
    }],
}


def reported_thread_state(message, thread_id, *, direct_input=False):
    result = message.get("result")
    thread = result.get("thread") if "error" not in message and isinstance(result, dict) else None
    if not isinstance(thread, dict) or thread.get("id") != thread_id or thread.get("ephemeral") is not False:
        raise Denied("An exact persistent chat is required")
    status = thread.get("status")
    state = status.get("type") if isinstance(status, dict) else None
    state = state if type(state) is str else None
    if direct_input and state in ("idle", "notLoaded", None) and thread.get("canAcceptDirectInput") is False:
        return "direct_input_disabled"
    return state


class CodexStdio:
    """Only the controller-created subprocess may supply provider messages."""

    def __init__(self, process, registry, authority, read_status, *, try_api_first=None, read_fixture_preview=None,
                 run_fixture_input=None, read_avf_preview=None, parallel_routes=False):
        if process.stdin is None or process.stdout is None:
            raise ValueError("App Server stdin and stdout must be private pipes")
        self.process = process
        self.buffer = bytearray()
        self.deadline = None
        self.initialized = False
        self.protocol_error = False
        self.request_id = 1
        self.parallel_routes = parallel_routes
        self.binding = CodexBinding(registry, authority, self, read_status, try_api_first=try_api_first,
                                    read_fixture_preview=read_fixture_preview,
                                    run_fixture_input=run_fixture_input, read_avf_preview=read_avf_preview)

    def readline(self, limit):
        # Read from the descriptor so partial lines cannot defeat the deadline.
        fd = self.process.stdout.fileno()
        while len(self.buffer) < limit and b"\n" not in self.buffer:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
                raise TimeoutError("App Server frame timed out")
            data = os.read(fd, min(4096, limit - len(self.buffer)))
            if not data:
                break
            self.buffer.extend(data)
        newline = self.buffer.find(b"\n", 0, limit)
        end = newline + 1 if newline >= 0 else min(limit, len(self.buffer))
        line = bytes(self.buffer[:end])
        del self.buffer[:end]
        return line

    @staticmethod
    def encode_frame(value):
        frame = json.dumps(value).encode() + b"\n"
        if len(frame) > MAX_PROVIDER_FRAME:
            raise ValueError("App Server response exceeds its frame limit")
        return frame

    @staticmethod
    def write_chunk(fd, frame, offset):
        chunk = frame[offset:offset + select.PIPE_BUF]
        if os.write(fd, chunk) != len(chunk):
            raise OSError("Incomplete App Server pipe write")
        return len(chunk)

    def _send(self, value):
        fd = self.process.stdin.fileno()
        frame = self.encode_frame(value)
        for offset in range(0, len(frame), select.PIPE_BUF):
            remaining = self.deadline - time.monotonic()
            if remaining <= 0 or not select.select([], [fd], [], remaining)[1]:
                raise TimeoutError("App Server response timed out")
            self.write_chunk(fd, frame, offset)

    def initialize(self, *, timeout=10):
        """Negotiate the documented experimental dynamic-tool protocol."""
        if self.initialized or self.binding.closed:
            raise ValueError("App Server pipe cannot be initialized again")
        self.deadline = time.monotonic() + timeout
        try:
            self._send({"id": 1, "method": "initialize", "params": {
                "clientInfo": {"name": "parallel_browser", "version": "0.1.0"},
                "capabilities": {"experimentalApi": True},
            }})
            line = self.readline(MAX_LINE + 1)
            if len(line) > MAX_LINE or not line.endswith(b"\n"):
                raise ValueError("Invalid App Server initialization frame")
            message = json.loads(line)
            result = message.get("result") if isinstance(message, dict) and message.get("id") == 1 else None
            if not isinstance(result, dict) or not isinstance(result.get("userAgent"), str):
                raise ValueError("App Server initialization was not acknowledged")
            self._send({"method": "initialized"})
        except (ValueError, OSError):
            self.binding.close()
            raise
        self.initialized = True
        return result

    def pin_loaded_workspace(self, *, thread_id, workspace, desktop, endpoint, timeout=10, resume_existing=False):
        """Pin an idle chat after checking its stored and current scope."""
        if not self.initialized or self.binding.closed:
            raise Denied("App Server pipe is unavailable")
        if type(endpoint) is not str or not endpoint:
            raise Denied("Exact guest endpoint required")
        selector = {"thread_id": thread_id, "workspace": workspace, "desktop": desktop, "endpoint": endpoint}
        expected = self.binding.workspace_route(**selector)
        read_params = {"threadId": thread_id, "includeTurns": False}
        state = self._thread_state(thread_id, "thread/read", read_params, timeout, direct_input=resume_existing)
        if state == "notLoaded" and resume_existing:
            if self.binding.workspace_route(**selector) != expected:
                raise Denied("Workspace binding changed before resume")
            self._thread_state(thread_id, "thread/resume", {"threadId": thread_id, "excludeTurns": True}, timeout)
            state = self._thread_state(thread_id, "thread/read", read_params, timeout, direct_input=True)
        if state != "idle":
            raise Denied("An idle loaded chat is required")
        self.binding.pin_workspace(**selector, expected=expected)

    def read_existing_thread(self, thread_id, *, timeout=10, direct_input=False):
        return self._thread_state(thread_id, "thread/read", {"threadId": thread_id, "includeTurns": False}, timeout,
                                  direct_input=direct_input)

    def owner_principal(self, profile, *, timeout=10):
        message, _ = self._request_response("account/read", {"refreshToken": False}, timeout)
        result = message.get("result")
        account = result.get("account") if "error" not in message and isinstance(result, dict) else None
        if not isinstance(account, dict) or account.get("type") != "chatgpt":
            raise Denied("A signed-in ChatGPT account is required in the dedicated profile")
        routing = result.get("workspaceRouting")
        if not isinstance(routing, dict):
            raise Denied("Codex did not verify the account's workspace routing")
        fields = (result.get("userId"), routing.get("chatgptAccountId"), routing.get("backendOrigin"))
        if any(type(value) is not str or not value.strip() for value in fields):
            raise Denied("Codex did not verify a stable user and workspace identity")
        return hashlib.sha256(json.dumps(["codex-owner-v1", str(profile), *fields]).encode()).hexdigest()

    def check_account_event(self, message):
        if (self.binding.owner_principal is not None and isinstance(message, dict)
                and message.get("method") in ("account/updated", "account/login/completed")):
            raise ValueError("The Codex account session changed")

    def _request_response(self, method, params, timeout, *, watch_thread=None):
        self.request_id += 1
        request_id = self.request_id
        self.deadline = time.monotonic() + timeout
        detached = False
        try:
            self._send({"id": request_id, "method": method, "params": params})
            while True:
                message = self.binding.read_message()
                if not isinstance(message, dict):
                    raise ValueError("Invalid App Server response frame")
                self.check_account_event(message)
                if "method" not in message:
                    if type(message.get("id")) is not int or message["id"] != request_id:
                        raise ValueError("Unmatched App Server response")
                    break
                if watch_thread is not None and self.binding.detached_thread(message) == watch_thread:
                    detached = True
                response = self.binding.handle_message(message)
                if response is not None:
                    self._send(response)
        except (ValueError, OSError):
            self.binding.close()
            raise
        return message, detached

    def _thread_state(self, thread_id, method, params, timeout, *, direct_input=False):
        message, detached = self._request_response(method, params, timeout, watch_thread=thread_id)
        if detached:
            raise Denied("An exact persistent chat is required")
        return reported_thread_state(message, thread_id, direct_input=direct_input)

    def relay_one(self, *, timeout=10):
        """Read one provider frame and answer any workspace-status request."""
        if not self.initialized or self.binding.closed:
            raise ValueError("App Server pipe is unavailable")
        self.deadline = time.monotonic() + timeout
        try:
            response = self.binding.next_request()
        except TimeoutError:
            if self.buffer:
                self.binding.close()
            raise
        except (ValueError, OSError):
            self.binding.close()
            raise
        if response is not None:
            try:
                self._send(response)
            except (ValueError, OSError):
                self.binding.close()
                raise
        return not self.binding.closed

    def relay_parallel(self, *, timeout=10, stop=None, status_checks=None, attachments=None):
        """Pump one provider pipe, with one ordered worker per pinned chat."""
        if not self.parallel_routes or not self.initialized or self.binding.closed:
            raise ValueError("Parallel relay requires a configured guest status pipe")
        fd = self.process.stdout.fileno()
        output = self.process.stdin.fileno()
        partial_since = None
        pending = {}
        counts = {}
        replies = deque()
        written = 0

        def send(response):
            if response is not None:
                if len(replies) >= 24:
                    raise ValueError("Too many undrained App Server replies")
                replies.append((self.encode_frame(response), time.monotonic() + timeout))

        with ExitStack() as workers:
            lanes = {}
            threads = set(self.binding.routes)
            if attachments is not None:
                threads.update(attachments.threads)
            for thread in threads:
                lane = ThreadPoolExecutor(max_workers=1)
                lanes[thread] = lane
                counts[thread] = 0
                workers.callback(lane.shutdown, wait=True, cancel_futures=True)
            try:
                while not self.binding.closed and (stop is None or not stop.is_set()):
                    if status_checks is not None:
                        for command in status_checks.dispatch():
                            send(command)
                    for request_id, (thread, future) in tuple(pending.items()):
                        if future.done():
                            send(future.result())
                            del pending[request_id]
                            counts[thread] -= 1
                    if attachments is not None:
                        for command in attachments.dispatch(counts):
                            send(command)
                    newline = self.buffer.find(b"\n")
                    if replies and time.monotonic() >= replies[0][1]:
                        raise TimeoutError("App Server response timed out")
                    readable, writable, _ = select.select(
                        [fd] if newline < 0 else [], [output] if replies else [], [],
                        0 if newline >= 0 else 0.02 if pending else 0.1,
                    )
                    # Keep reading while a large image is draining to the peer.
                    if writable:
                        written += self.write_chunk(output, replies[0][0], written)
                        if written == len(replies[0][0]):
                            replies.popleft()
                            written = 0
                    if newline < 0:
                        now = time.monotonic()
                        if not self.buffer:
                            partial_since = None
                        elif partial_since is None:
                            partial_since = now
                        if len(self.buffer) > MAX_PROVIDER_FRAME:
                            raise ValueError("Provider frame too large")
                        if partial_since is not None and now - partial_since >= timeout:
                            raise TimeoutError("Incomplete provider frame timed out")
                        if not readable:
                            continue
                        data = os.read(fd, 4096)
                        if not data:
                            if self.buffer:
                                raise ValueError("Provider frame ended before its newline")
                            break
                        self.buffer.extend(data)
                        continue
                    frame = bytes(self.buffer[:newline + 1])
                    del self.buffer[:newline + 1]
                    partial_since = None
                    message = self.binding.decode_message(frame)
                    self.check_account_event(message)
                    request_id = message.get("id") if isinstance(message, dict) else None
                    if type(request_id) in (str, int) and request_id in pending:
                        raise ValueError("Provider repeated a pending request ID")
                    if attachments is not None:
                        attachments.observe(message, counts)
                    if status_checks is not None and isinstance(message, dict):
                        status_checks.observe(message)
                        method = message.get("method")
                        if type(request_id) in (str, int) and method is not None:
                            if method != "item/tool/call":
                                send({"id": request_id, "error": {"code": -32601,
                                                                 "message": "Owner check cannot approve requests."}})
                                continue
                            if not status_checks.permits_tool(message):
                                send({"id": request_id, "result": self.binding._result(False, "Guest check unavailable.")})
                                continue
                    thread = self.binding.schedulable_thread(message)
                    lane = lanes.get(thread)
                    if lane is None:
                        send(self.binding.handle_message(message))
                    elif type(request_id) not in (str, int):
                        raise ValueError("Invalid provider request ID")
                    elif counts[thread] >= 8:
                        send({"id": request_id, "result": self.binding._result(False, "Workspace queue is full.")})
                    else:
                        pending[request_id] = (thread, lane.submit(self.binding.handle_message, message))
                        counts[thread] += 1
            except (ValueError, OSError):
                self.protocol_error = True
                raise
            finally:
                self.binding.close()
                if attachments is not None:
                    attachments.close()

    def provider_state(self):
        if self.protocol_error:
            return "protocol_error"
        if not self.initialized or self.binding.closed or self.process.poll() is not None:
            return "disconnected"
        return "connected"

    def recent_guest_reads(self):
        if self.process.poll() is not None:
            return ()
        return self.binding.recent_guest_reads()

    def controller_snapshot(self):
        return self.binding.controller_snapshot()


@contextmanager
def guest_status_relay(process, authority, config_path, pairing_db, *,
                       enable_fixture_api=False, enable_fixture_input=False, browser_workflow_dir=None,
                       require_owner_pairing=False, require_distinct_boots=False, fusion_inventory=None):
    """Attach guest status and optional owned API work to a controller-owned pipe."""
    if enable_fixture_input and not enable_fixture_api:
        raise ValueError("Owned input requires the API-first step")
    if browser_workflow_dir is not None and not enable_fixture_input:
        raise ValueError("Browser workflows require the owned fixture relay")
    if require_owner_pairing and browser_workflow_dir is None:
        raise ValueError("Provider account pairing requires a dedicated browser owner profile")
    if require_distinct_boots and not require_owner_pairing:
        raise ValueError("A paired boot gate requires the authenticated owner workflow")
    if fusion_inventory is not None and not require_owner_pairing:
        raise ValueError("Fusion inventory requires the authenticated owner workflow")
    adapter_path = Path(__file__).resolve().parents[1] / "fusion-guest-probe.py"
    adapter = runpy.run_path(str(adapter_path))
    probe = adapter["configured_probe"](Path(config_path), check_saved_pairing=True,
                                        allow_unavailable_tls=require_owner_pairing)
    routes = [route for route in probe.routes.values() if route.codex_identity.authority == authority]
    if not routes:
        raise Denied("No guest route belongs to this provider")
    controls = None

    def attempt(route, recheck):
        if controls is None:
            raise Denied("The browser workflow is unavailable")

        def check_before_write(bound):
            controls.verify_api_inventory(bound)
            recheck(bound)

        return probe.try_bound_api_first(route, check_before_write, expected_session=controls.required_session(route))

    def run_owned_input(route, session, token, actions, recheck, observe_post):
        @contextmanager
        def paired_post():
            paired = controls is not None and controls.synchronize_input(route, session)
            with observe_post():
                yield paired

        return probe.run_bound_fixture_input(route, session, token, actions, recheck, paired_post)

    api = probe.try_bound_api_first if enable_fixture_api else None
    if browser_workflow_dir is not None:
        api = attempt
    with closing(Registry(pairing_db, read_only=True, concurrent_reads=True)) as registry:
        relay = CodexStdio(process, registry, authority, probe.read_bound_status,
                           try_api_first=api,
                           read_fixture_preview=probe.read_bound_fixture_preview if enable_fixture_input else None,
                           run_fixture_input=run_owned_input if enable_fixture_input else None,
                           parallel_routes=True)
        try:
            relay.initialize()
            if browser_workflow_dir is not None:
                from browser_workflow import OwnerBrowserRuns
                from owner_status_check import require_reduced_config
                response, _ = relay._request_response("config/read", {
                    "includeLayers": False, "cwd": str(browser_workflow_dir),
                }, 10)
                require_reduced_config(response)
                if require_owner_pairing:
                    relay.binding.owner_principal = relay.owner_principal(browser_workflow_dir)
                inventory_check = None
                if fusion_inventory is not None:
                    from owner_fusion_inventory import read_fusion_inventory
                    inventory_check = lambda: read_fusion_inventory(fusion_inventory, probe.routes)
                controls = OwnerBrowserRuns(relay.binding, probe, browser_workflow_dir,
                                            require_distinct_boots=require_distinct_boots,
                                            inventory_check=inventory_check,
                                            startup_check=adapter["owner_guest_route_check"] if require_owner_pairing else None)
            relay.browser_workflow = controls
            attached = {}
            for route in routes:
                if route.tls is None:
                    attached[route.workspace] = False
                    continue
                try:
                    relay.pin_loaded_workspace(thread_id=route.codex_identity.session, workspace=route.workspace,
                                               desktop=route.inventory_id, endpoint=route.endpoint_id,
                                               resume_existing=controls is not None)
                except Denied:
                    attached[route.workspace] = False
                else:
                    attached[route.workspace] = True
            yield relay, attached
        finally:
            relay.binding.close()


@contextmanager
def serve_with_relay(server, relay, *, status_checks=None, attachments=None):
    stop = Event()

    def pump():
        try:
            relay.relay_parallel(stop=stop, status_checks=status_checks, attachments=attachments)
        except (ValueError, OSError):
            # The relay has already revoked scopes and exposes a sanitized failure.
            pass

    with ExitStack() as cleanup:
        viewer = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        viewer.start()
        cleanup.callback(viewer.join)
        cleanup.callback(server.shutdown)
        provider = Thread(target=pump)
        provider.start()
        cleanup.callback(provider.join)
        cleanup.callback(stop.set)
        yield


@contextmanager
def paired_owner_view(process, authority, config_path, pairing_db, *, receipt_bundle=None,
                      enable_fixture_api=False, enable_fixture_input=False, browser_workflow_dir=None,
                      browser_evidence_dir=None, require_owner_pairing=False, manage_pairings=False,
                      browser_reopen_capture=None, browser_reopen_review=None, require_distinct_boots=False,
                      fusion_inventory=None):
    """Run the loopback owner view and relay for a caller-owned provider process."""
    owner_path = Path(__file__).resolve().parents[1] / "fusion-owner.py"
    if manage_pairings and not require_owner_pairing:
        raise ValueError("Pairing management requires an authenticated owner view")
    if browser_reopen_capture is not None and (not require_owner_pairing or browser_workflow_dir is None):
        raise ValueError("Pairing continuity requires an authenticated owner workflow")
    if browser_reopen_review is not None and browser_reopen_capture is None:
        raise ValueError("Clock review requires the same saved capture as the continuity check")
    owner_server = runpy.run_path(str(owner_path))["guest_status_server"]
    with guest_status_relay(process, authority, config_path, pairing_db,
                            enable_fixture_api=enable_fixture_api,
                            enable_fixture_input=enable_fixture_input,
                            browser_workflow_dir=browser_workflow_dir,
                            require_owner_pairing=require_owner_pairing,
                            require_distinct_boots=require_distinct_boots,
                            fusion_inventory=fusion_inventory) as (relay, attached):
        with owner_server(config_path, pairing_db, receipt_bundle, relay=relay) as server:
            pairing_controls = None
            if relay.browser_workflow is not None:
                from browser_workflow import attach_browser_workflow
                if manage_pairings:
                    from owner_pairing import OwnerPairingControls
                    pairing_controls = OwnerPairingControls(relay, relay.browser_workflow.probe, browser_workflow_dir,
                                                            pairing_db, secrets.token_bytes(32))
                attach_browser_workflow(server, relay.browser_workflow, evidence_dir=browser_evidence_dir,
                                        pairing_controls=pairing_controls, reopen_capture=browser_reopen_capture,
                                        reopen_review=browser_reopen_review)
            attachments = pairing_controls.attachments if pairing_controls else None
            with serve_with_relay(server, relay, status_checks=relay.browser_workflow, attachments=attachments):
                yield server, attached


@contextmanager
def paired_avf_owner_view(process, authority, session, threads, pairing_db, *,
                          enable_preview=False, resume_existing=False, status_check_dir=None):
    """Attach the read-only provider route to an existing leased AVF owner session."""
    from owner import owner_server
    from owner_status_check import OwnerStatusChecks, require_reduced_config

    if enable_preview and status_check_dir is not None:
        raise ValueError("Use a status-only connection for owner checks")
    if (not isinstance(threads, dict) or not threads or set(threads) - session.desktop_ids.keys()
            or any(type(thread) is not str or not thread or thread.strip() != thread for thread in threads.values())
            or len(set(threads.values())) != len(threads)):
        raise ValueError("Select a distinct existing chat for each authorized AVF workspace")
    endpoints = {lane: session.bound_endpoint(lane) for lane in threads}
    with closing(Registry(pairing_db, read_only=True, concurrent_reads=True)) as registry:
        relay = CodexStdio(process, registry, authority, session.read_provider_status,
                           read_avf_preview=session.read_provider_preview if enable_preview else None,
                           parallel_routes=True)
        try:
            relay.initialize()
            if status_check_dir is not None:
                checks_response, _ = relay._request_response("config/read", {
                    "includeLayers": False, "cwd": str(status_check_dir),
                }, 10)
                require_reduced_config(checks_response)
            attached = {}
            for lane, thread in threads.items():
                try:
                    relay.pin_loaded_workspace(thread_id=thread, workspace=lane,
                                               desktop=session.desktop_ids[lane], endpoint=endpoints[lane],
                                               resume_existing=resume_existing)
                except Denied:
                    attached[lane] = False
                else:
                    attached[lane] = True

            def provider_status():
                state = relay.provider_state()
                workspaces = relay.binding.current_workspaces() if state == "connected" else []
                now = time.monotonic_ns() // 1_000_000
                reads = [read.route.workspace for read in relay.recent_guest_reads()
                         if read.route.workspace in workspaces and read.session == session.route_session_id
                         and now < read.expires_monotonic_ms]
                return {"state": state, "workspaces": workspaces, "recent_status_reads": sorted(reads)}

            with owner_server(session) as server:
                server.provider_status = provider_status
                checks = OwnerStatusChecks(relay.binding, session, status_check_dir) if status_check_dir is not None else None
                if checks is not None:
                    server.request_provider_check = checks.request
                    server.provider_checks = lambda: checks.snapshot(session.desktop_ids)
                with serve_with_relay(server, relay, status_checks=checks):
                    yield server, attached
        finally:
            relay.binding.close()
