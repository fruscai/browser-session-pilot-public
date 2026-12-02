"""Check one approved guest and carry out its opt-in owned API attempt."""
import base64
import binascii
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, nullcontext
import http.client
import ipaddress
import json
import re
import runpy
import secrets
import sqlite3
import ssl
import struct
import time
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Event, Lock, Thread

_PAIRING = runpy.run_path(str(Path(__file__).with_name("workspace-pairing.py")))
Identity = _PAIRING["Identity"]
Registry = _PAIRING["Registry"]
Denied = _PAIRING["Denied"]
_NATIVE_INPUT = runpy.run_path(str(Path(__file__).with_name("native_input.py")))


@dataclass(frozen=True)
class GuestEndpoint:
    workspace: str
    inventory_id: str
    endpoint_id: str
    address: str
    port: int
    tls: ssl.SSLContext | None
    client_authenticated: bool = False
    codex_identity: Identity | None = None
    server_only_tls: ssl.SSLContext | None = None
    peer_client_tls: ssl.SSLContext | None = None
    pending_tls_files: tuple[str, str, str] | None = None


def load_route_tls(ca, client_files, *, check_client_requirement):
    tls = ssl.create_default_context(cafile=ca)
    server_only = None
    if client_files:
        tls.load_cert_chain(*client_files)
        if check_client_requirement:
            server_only = ssl.create_default_context(cafile=ca)
    return tls, server_only


class GuestProbe:
    def __init__(self, endpoints, connection=http.client.HTTPSConnection):
        self.routes = {}
        self.tls_lock = Lock()
        self.browser_clock_reference = "controller-monotonic-us-" + secrets.token_hex(16)
        addresses = set()
        for endpoint in endpoints:
            address = ipaddress.IPv4Address(endpoint.address)
            if (endpoint.workspace not in {"alpha", "beta"}
                    or endpoint.workspace in self.routes
                    or not any(address in ipaddress.IPv4Network(block) for block in
                               ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
                    or address in addresses
                    or type(endpoint.port) is not int or not 1 <= endpoint.port <= 65535
                    or (endpoint.tls is not None and (endpoint.tls.verify_mode != ssl.CERT_REQUIRED
                                                     or not endpoint.tls.check_hostname))
                    or not endpoint.endpoint_id or not endpoint.inventory_id):
                raise ValueError("Unapproved or aliased guest endpoint")
            addresses.add(address)
            self.routes[endpoint.workspace] = endpoint
        for name in ("inventory_id", "endpoint_id"):
            if len({getattr(route, name) for route in self.routes.values()}) != len(self.routes):
                raise ValueError("Aliased guest identity")
        self.connection = connection

    def __call__(self, workspace, inventory_id, expected, *, timeout):
        route = self.routes.get(workspace)
        if route is None or (inventory_id, expected) != (route.inventory_id, route.endpoint_id):
            raise ValueError("Guest route mismatch")
        return self.request(route, "/v1/fixture/capabilities", timeout)

    def bound_route(self, binding):
        route = self.routes.get(binding.workspace)
        if (route is None or route.codex_identity is None
                or route.codex_identity.fields() != binding.identity.fields()
                or (route.inventory_id, route.endpoint_id) != (binding.desktop, binding.endpoint)):
            raise PermissionError("Codex caller does not match the guest route")
        return route

    def read_bound_status(self, binding):
        self.bound_route(binding)
        try:
            proof = self(binding.workspace, binding.desktop, binding.endpoint, timeout=1)
        except ValueError as error:
            raise PermissionError("Guest readback rejected") from error
        if (proof.get("source") != "owned_guest_status" or proof.get("fixture_api_verified") is not True
                or type(proof.get("fixture_readback_verified")) is not bool
                or type(proof.get("session_id")) is not str or not proof["session_id"]):
            raise PermissionError("Owned guest fixture readback unavailable")
        return {"workspace": binding.workspace, "state": "available",
                "fixture_readback_verified": proof["fixture_readback_verified"],
                "guest_session": proof["session_id"]}

    def owned_capabilities(self, route):
        if not route.client_authenticated:
            raise PermissionError("The owned API attempt requires the approved guest client certificate")
        capability = self.request(route, "/v1/fixture/capabilities", timeout=1)
        session = capability.get("session_id")
        if (capability.get("source") != "owned_guest_status" or capability.get("api_first_enabled") is not True
                or capability.get("fixture_api_verified") is not True or type(session) is not str or not session):
            raise PermissionError("The assigned guest has not enabled its owned API attempt")
        return capability

    def restore_route_tls(self, pending, verified):
        with self.tls_lock:
            if self.routes.get(pending.workspace) is pending:
                self.routes[pending.workspace] = replace(verified, pending_tls_files=None)

    def owned_action_session(self, binding, *, require_blank=False):
        try:
            proof = self.owned_capabilities(self.bound_route(binding))
        except ValueError as error:
            raise PermissionError("Owned API capability could not be verified") from error
        if require_blank and proof.get("fixture_readback_verified") is not False:
            raise PermissionError("Use saved-result readback or a fresh fixture profile")
        return proof["session_id"]

    def paired_boot_state(self, sessions):
        if set(sessions) != set(self.routes) or set(sessions) != {"alpha", "beta"} or len(set(sessions.values())) != 2:
            return "unconfirmed"
        challenge = secrets.token_hex(16)

        def read(lane):
            route = self.routes[lane]
            if not route.client_authenticated:
                return None
            try:
                reply = self.request(route, "/v1/fixture/boot-identity?challenge=" + challenge, timeout=1)
            except (OSError, ValueError):
                return None
            digest = reply.get("digest")
            if (reply.get("source") != "owned_linux_boot_identity" or reply.get("challenge") != challenge
                    or reply.get("session_id") != sessions[lane] or type(digest) is not str
                    or re.fullmatch(r"[0-9a-f]{64}", digest) is None):
                return None
            return digest

        with ThreadPoolExecutor(max_workers=2) as reads:
            alpha, beta = reads.map(read, ("alpha", "beta"))
        if alpha is None or beta is None:
            return "unconfirmed"
        return "same_boot" if alpha == beta else "distinct_boots"

    def guest_requires_client_certificate(self, route):
        if route.server_only_tls is None:
            return False
        connection = self.connection(route.address, route.port, timeout=1, context=route.server_only_tls)
        try:
            connection.connect()
            # In TLS 1.3 the client may finish its handshake before the server sends the alert.
            connection.sock.recv(1)
        except ssl.SSLError as error:
            # A disconnect or a generic handshake failure cannot establish the reason.
            return error.reason == "TLSV13_ALERT_CERTIFICATE_REQUIRED"
        except (OSError, ValueError):
            return False
        finally:
            connection.close()
        return False

    def guest_peer_client_trust(self, route):
        if route.peer_client_tls is None:
            return "unconfirmed"
        connection = self.connection(route.address, route.port, timeout=1, context=route.peer_client_tls)
        try:
            # A TLS 1.3 alert may arrive only after connect(). Exercise a read-only route.
            connection.request("GET", "/v1/fixture/capabilities")
            with connection.getresponse():
                return "peer_accepted"
        except ssl.SSLError as error:
            if error.reason in ("TLSV1_ALERT_UNKNOWN_CA", "SSLV3_ALERT_BAD_CERTIFICATE",
                                "SSLV3_ALERT_CERTIFICATE_UNKNOWN", "SSLV3_ALERT_CERTIFICATE_REVOKED"):
                return "peer_rejected"
            return "unconfirmed"
        except (http.client.HTTPException, OSError, ValueError):
            return "unconfirmed"
        finally:
            connection.close()

    def try_bound_api_first(self, binding, check_current_route, *, expected_session=None):
        route = self.bound_route(binding)
        session = self.owned_action_session(binding, require_blank=expected_session is not None)
        if expected_session is not None and session != expected_session:
            raise PermissionError("The assigned guest session changed after owner authorization")
        try:
            check_current_route(binding)
            result = self.request(route, "/v1/fixture/api-first", timeout=6, body={"session_id": session})
        except ValueError as error:
            raise PermissionError("Owned API attempt could not be verified") from error
        if (result.get("session_id") != session or result.get("source") != "owned_fixture_api_first"
                or result.get("api_state") not in ("saved", "gui_only", "blocked")):
            raise PermissionError("Owned API attempt receipt does not match")
        state = result["api_state"]
        if state == "saved" and expected_session is not None:
            readback = self.read_bound_status(binding)
            if readback["guest_session"] != session or readback["fixture_readback_verified"] is not True:
                raise PermissionError("The exact saved result could not be independently verified")
            if result.get("new_write_confirmed") is not True:
                raise PermissionError("The saved result could not be attributed to a new API write")
        token = result.get("input_grant")
        if token is not None and (state != "gui_only" or type(token) is not str or len(token) != 64
                                  or any(char not in "0123456789abcdef" for char in token)):
            raise PermissionError("Invalid owned fixture input grant")
        return {"api_state": state, "guest_session": session, "input_grant": token}

    def run_bound_fixture_input(self, binding, session, token, actions, check_current_route, observe_post):
        route = self.bound_route(binding)
        if not route.client_authenticated:
            raise PermissionError("The owned input batch requires mutual TLS")
        check_current_route(binding)
        first_clock = self.try_browser_clock(route, session)
        check_current_route(binding)
        before_clock = self.try_browser_clock(route, session) if first_clock is not None else None
        check_current_route(binding)
        try:
            with observe_post() as paired:
                observer = (self.watch_holds(binding, route, session, token, check_current_route)
                            if paired else nullcontext({}))
                with observer as observed:
                    result = self.request(route, "/v1/fixture/input", timeout=12,
                                          body={"session_id": session, "input_grant": token, "actions": actions})
        except ValueError as error:
            raise PermissionError("Owned input attempt could not be verified") from error
        if (result.get("session_id") != session or result.get("source") != "owned_fixture_input"
                or type(result.get("saved_readback_verified")) is not bool):
            raise PermissionError("Owned input receipt does not match")
        if result["saved_readback_verified"] is not True:
            return "gui_unconfirmed", None
        readback = self.read_bound_status(binding)
        if readback["guest_session"] != session or readback["fixture_readback_verified"] is not True:
            return "gui_unconfirmed", None
        saved_readback_us = time.monotonic_ns() // 1000
        check_current_route(binding)
        after_clock = self.try_browser_clock(route, session) if first_clock is not None else None
        last_clock = None
        if before_clock is not None and after_clock is not None:
            check_current_route(binding)
            last_clock = self.try_browser_clock(route, session)
        try:
            holds = self.read_owned_browser_holds(route, session)
        except (OSError, ValueError):
            holds = None
        if holds is not None:
            brackets = {"reference": self.browser_clock_reference}
            if first_clock is not None and after_clock is not None:
                before = before_clock if last_clock is not None else first_clock
                try:
                    _NATIVE_INPUT["checked_clock_brackets"](before, after_clock, holds["holds"])
                except ValueError:
                    pass
                else:
                    brackets.update(before=before, after=after_clock)
                    if before_clock is not None and last_clock is not None:
                        brackets["companion_samples"] = [first_clock, last_clock]
            observed = {kind: record for kind, record in observed.items()
                        if record["browser_start_us"] == min(start for start, _ in holds["holds"][kind])}
            if observed or "before" in brackets:
                holds = {**holds, "saved_readback_us": saved_readback_us, "browser_clock_brackets": brackets}
                if observed:
                    holds["controller_observed_holds"] = observed
        return "gui_saved", holds

    @contextmanager
    def watch_holds(self, binding, route, session, token, check_current_route):
        stop = Event()
        confirmed = {}

        def sample_until_done():
            presses = {}
            while not stop.is_set():
                try:
                    check_current_route(binding)
                except Exception:
                    # The trusted provider supplies its own route-denial type.
                    return
                challenge = secrets.token_hex(16)
                sent = time.monotonic_ns() // 1000
                try:
                    result = self.request(route, "/v1/fixture/observe-input", timeout=0.4,
                                          body={"session_id": session, "input_grant": token, "challenge": challenge})
                except (OSError, ValueError):
                    # The observation route is optional and grants no action.
                    if stop.wait(0.035):
                        return
                    continue
                received = (time.monotonic_ns() + 999) // 1000
                held = result.get("held")
                if (result.get("source") == "owned_fixture_held_input" and result.get("session_id") == session
                        and result.get("challenge") == challenge and isinstance(held, dict)):
                    kind, hold_id, browser_start = (held.get(key) for key in ("kind", "id", "browser_start_us"))
                    if (kind in ("pointer", "keyboard") and type(hold_id) is str and len(hold_id) == 32
                            and type(browser_start) is int and 0 < browser_start <= 2**53 - 1):
                        first_id, first_start, first_received = presses.setdefault(kind, (hold_id, browser_start, received))
                        if (hold_id, browser_start) == (first_id, first_start) and first_received < sent:
                            confirmed[kind] = {"browser_start_us": browser_start, "after_down_us": first_received,
                                               "before_up_us": sent}
                stop.wait(0.035)

        thread = Thread(target=sample_until_done, daemon=True)
        thread.start()
        try:
            yield confirmed
        finally:
            stop.set()
            thread.join()

    def try_browser_clock(self, route, session):
        challenge = secrets.token_hex(16)
        start = time.monotonic_ns() // 1000
        try:
            sample = self.request(route, "/v1/fixture/browser-clock?challenge=" + challenge, timeout=1)
        except (OSError, ValueError):
            return None
        end = (time.monotonic_ns() + 999) // 1000
        stamp = sample.get("browser_us")
        if (sample.get("session_id") != session or sample.get("challenge") != challenge
                or sample.get("source") != "owned_fixture_browser_clock"
                or type(stamp) is not int or not 0 < stamp <= 2**53 - 1):
            return None
        return [start, stamp, end]

    def read_owned_browser_holds(self, route, session):
        challenge = secrets.token_hex(16)
        proof = self.request(route, "/v1/fixture/input-evidence?challenge=" + challenge, timeout=1)
        if (proof.get("session_id") != session or proof.get("challenge") != challenge
                or proof.get("source") != "owned_fixture_browser_holds"):
            raise ValueError("Crossed guest input evidence")
        variant = {"alpha": "mixed-a", "beta": "mixed-b"}[route.workspace]
        holds = proof.get("browser_holds")
        _NATIVE_INPUT["checked_mixed_browser_holds"](holds, variant, session)
        return holds

    def read_bound_fixture_preview(self, binding, session, token):
        route = self.bound_route(binding)
        try:
            frame = self.preview(route, session, timeout=1, input_grant=token)
        except ValueError as error:
            raise PermissionError("Owned fixture preview rejected") from error
        if frame is None:
            raise PermissionError("The assigned guest has no current authenticated preview")
        return "data:image/png;base64," + frame["png_base64"]

    def preview(self, route, session, *, timeout, input_grant=None):
        if not route.client_authenticated or not isinstance(session, str) or not session:
            return None
        challenge = secrets.token_hex(16)
        before = time.monotonic_ns()
        if input_grant is None:
            frame = self.request(route, "/v1/fixture/frame?challenge=" + challenge, timeout)
        else:
            frame = self.request(route, "/v1/fixture/input-preview", timeout,
                                 body={"session_id": session, "input_grant": input_grant, "challenge": challenge})
        encoded = frame.get("png_base64")
        age = frame.get("age_ms")
        if (frame.get("session_id") != session or frame.get("challenge") != challenge
                or frame.get("provenance") != "owned_fixture_preview" or not isinstance(encoded, str)
                or type(age) is not int or not 0 <= age < 5000):
            raise ValueError("Crossed or expired guest preview receipt")
        try:
            decoded = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error) as error:
            raise ValueError("Invalid preview PNG encoding") from error
        if not 24 <= len(decoded) <= 350_000 or not decoded.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR"):
            raise ValueError("Invalid preview PNG")
        width, height = struct.unpack(">II", decoded[16:24])
        if not 1 <= width <= 1920 or not 1 <= height <= 1080:
            raise ValueError("Preview dimensions out of range")
        remaining_ms = 5000 - age - (time.monotonic_ns() - before + 999_999) // 1_000_000
        if remaining_ms <= 0:
            raise ValueError("Stale owned preview")
        observed = time.time_ns() // 1_000_000
        return {"provenance": "owned_fixture_preview", "png_base64": encoded,
                "observed_at_ms": observed, "expires_at_ms": observed + remaining_ms}

    def request(self, route, path, timeout, *, body=None):
        if route.tls is None:
            raise OSError("The assigned guest TLS files are unavailable")
        connection = self.connection(route.address, route.port, timeout=timeout, context=route.tls)
        try:
            if body is None:
                connection.request("GET", path, headers={"Accept": "application/json"})
            else:
                connection.request("POST", path, body=json.dumps(body),
                                   headers={"Accept": "application/json", "Content-Type": "application/json"})
            response = connection.getresponse()
            if response.status in (401, 403):
                raise PermissionError("Guest denied the capability request")
            if response.status != 200 or response.getheader("Content-Type") != "application/json":
                raise ValueError("Unexpected guest capability response")
            payload = response.read(786433)
            if len(payload) > 786432:
                raise ValueError("Guest capability response exceeds limit")
            proof = json.loads(payload)
            if (not isinstance(proof, dict) or proof.get("workspace") != route.workspace
                    or proof.get("inventory_id") != route.inventory_id or proof.get("endpoint_id") != route.endpoint_id):
                raise ValueError("Guest capability identity mismatch")
            return proof
        except http.client.HTTPException as error:
            raise OSError("Guest capability transport failed") from error
        finally:
            connection.close()


def configured_probe(path, *, connection=http.client.HTTPSConnection, check_saved_pairing=False,
                     check_peer_trust=False, allow_unavailable_tls=False):
    """Load the selected guest routes and their pinned trust roots."""
    return probe_from_rows(json.loads(path.read_text()), connection=connection,
                           check_saved_pairing=check_saved_pairing, check_peer_trust=check_peer_trust,
                           allow_unavailable_tls=allow_unavailable_tls)


def probe_from_rows(rows, *, connection=http.client.HTTPSConnection, check_saved_pairing=False,
                    check_peer_trust=False, allow_unavailable_tls=False):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 2:
        raise ValueError("Configure one or two separate guest status endpoints")
    endpoints = []
    for row in rows:
        fields = {"workspace", "inventory_id", "endpoint_id", "address", "port", "ca_file"}
        identity_fields = {"codex_authority", "codex_thread_id"}
        has_identity = check_saved_pairing or (check_peer_trust and isinstance(row, dict)
                                             and bool(identity_fields & row.keys()))
        if has_identity:
            fields |= identity_fields
        client_fields = {"client_cert", "client_key"}
        if (not isinstance(row, dict)
                or set(row) not in (fields, fields | client_fields)
                or any(type(row[name]) is not str or not row[name]
                       for name in ("workspace", "inventory_id", "endpoint_id", "address", "ca_file"))):
            raise ValueError("Malformed guest status route")
        ca = Path(row["ca_file"])
        if not ca.is_absolute():
            raise ValueError("Select an absolute guest CA certificate path")
        client_authenticated = client_fields <= row.keys()
        if client_authenticated and any(type(row[name]) is not str or not Path(row[name]).is_absolute()
                                        for name in client_fields):
            raise ValueError("Select absolute paths for the approved client certificate and key")
        client_files = (row["client_cert"], row["client_key"]) if client_authenticated else ()
        pending = None
        try:
            tls, server_only_tls = load_route_tls(str(ca), client_files,
                                                  check_client_requirement=check_saved_pairing or check_peer_trust)
        except OSError:
            if not allow_unavailable_tls:
                raise
            tls, server_only_tls, client_authenticated = None, None, False
            if check_saved_pairing and client_files:
                pending = (str(ca), *client_files)
        identity = None
        if has_identity:
            authority, thread_id = row["codex_authority"], row["codex_thread_id"]
            if any(type(value) is not str or not value or value != value.strip()
                   for value in (authority, thread_id)):
                raise ValueError("Select the exact saved Codex identity for each lane")
            identity = Identity("codex", authority, thread_id)
        endpoints.append(GuestEndpoint(row["workspace"], row["inventory_id"], row["endpoint_id"],
                                       row["address"], row["port"], tls, client_authenticated, identity, server_only_tls,
                                       pending_tls_files=pending))
    threads = [endpoint.codex_identity.session for endpoint in endpoints if endpoint.codex_identity is not None]
    if len(set(threads)) != len(threads):
        raise ValueError("Select two different Codex chats")
    if check_peer_trust and len(endpoints) == 2 and all(endpoint.client_authenticated for endpoint in endpoints):
        for index, (endpoint, row, peer) in enumerate(zip(endpoints, rows, reversed(rows))):
            try:
                peer_tls = ssl.create_default_context(cafile=row["ca_file"])
                peer_tls.load_cert_chain(peer["client_cert"], peer["client_key"])
            except OSError:
                if not allow_unavailable_tls:
                    raise
                continue
            endpoints[index] = replace(endpoint, peer_client_tls=peer_tls)
    return GuestProbe(endpoints, connection=connection)


def owner_guest_route_check(probe, *, recover_tls=False):
    workspaces = dict.fromkeys(("alpha", "beta"), "unconfigured")
    sessions = {}
    saved = {}
    recovered = []
    paired = len(probe.routes) == 2
    peer_trust = dict.fromkeys(workspaces, "unconfirmed" if paired else "not_applicable")
    for lane, route in probe.routes.items():
        pending = route if recover_tls and route.tls is None and route.pending_tls_files is not None else None
        if pending is not None:
            ca, *client_files = pending.pending_tls_files
            try:
                tls, server_only = load_route_tls(ca, client_files, check_client_requirement=True)
            except OSError:
                pass
            else:
                route = replace(pending, tls=tls, client_authenticated=True, server_only_tls=server_only)
        if route.tls is None:
            workspaces[lane] = "tls_material_unavailable"
            continue
        if not route.client_authenticated:
            workspaces[lane] = "client_material_missing"
            continue
        try:
            proof = probe.owned_capabilities(route)
            if type(proof.get("fixture_readback_verified")) is not bool:
                raise ValueError("Guest returned invalid readback")
            requires_client = probe.guest_requires_client_certificate(route)
        except ssl.SSLError:
            workspaces[lane] = "tls_unverified"
        except (PermissionError, ValueError):
            workspaces[lane] = "owned_capability_unverified"
        except OSError:
            workspaces[lane] = "unreachable"
        else:
            workspaces[lane] = "verified" if requires_client else "client_certificate_requirement_unverified"
            if requires_client:
                sessions[lane] = proof["session_id"]
                saved[lane] = proof["fixture_readback_verified"]
                if pending is not None:
                    recovered.append((pending, route))
                if paired:
                    peer_trust[lane] = probe.guest_peer_client_trust(route)
    if len(sessions) == 2 and len(set(sessions.values())) != len(sessions):
        workspaces = dict.fromkeys(sessions, "aliased_guest_session")
        saved.clear()
    else:
        for pending, route in recovered:
            probe.restore_route_tls(pending, route)
    isolated = paired and all(state == "peer_rejected" for state in peer_trust.values()) and len(saved) == 2
    boot_state = probe.paired_boot_state(sessions) if isolated else "unconfirmed" if paired else "not_applicable"
    return {"workspaces": workspaces, "saved_fixture_readback": saved,
            "peer_client_trust": peer_trust, "paired_client_isolation_verified": isolated,
            "paired_linux_boots": boot_state,
            "codex_binding_verified": False, "guest_input_verified": False}


def saved_pairing_status(probe, workspaces, pairing_db, sessions, reads, *, require_recent=True):
    states = {}
    visible_reads = {}
    api_attempts = {}
    for slot, state in workspaces.items():
        if state == "unconfigured":
            states[slot] = "unconfigured"
            continue
        if state != "verified":
            states[slot] = "guest_unverified"
            continue
        route = probe.routes[slot]
        try:
            with closing(Registry(pairing_db, read_only=True)) as registry:
                revision = registry.revision(route.codex_identity, slot, route.inventory_id, endpoint=route.endpoint_id)
        except Denied:
            states[slot] = "missing_or_mismatched"
        except (OSError, ValueError, sqlite3.Error):
            states[slot] = "registry_unavailable"
        else:
            states[slot] = "matched"
            for read in reads:
                if (read.session != sessions.get(slot) or read.route.workspace != slot or read.route.revision != revision
                        or read.route.identity.fields() != route.codex_identity.fields()
                        or (read.route.desktop, read.route.endpoint) != (route.inventory_id, route.endpoint_id)):
                    continue
                remaining = read.expires_monotonic_ms - time.monotonic_ns() // 1_000_000
                if remaining > 0 or not require_recent:
                    expiry = time.time_ns() // 1_000_000 + remaining
                    if read.api_state is None:
                        visible_reads[slot] = {"expires_at_ms": expiry}
                    else:
                        api_attempts[slot] = {"expires_at_ms": expiry, "state": read.api_state}
                        if read.browser_holds is not None:
                            api_attempts[slot]["guest_input_holds"] = {
                                kind: len(spans) for kind, spans in read.browser_holds["holds"].items()
                            }
                            if "before" in read.browser_holds.get("browser_clock_brackets", {}):
                                api_attempts[slot]["guest_browser_clock_sampled"] = True
                            if "controller_observed_holds" in read.browser_holds:
                                api_attempts[slot]["guest_held_inputs_observed"] = True
    return states, visible_reads, api_attempts


def guest_status(probe, pairing_db=None, *, recent_reads=None, include_previews=True, require_recent=True,
                 lanes=("alpha", "beta")):
    """Expose scoped endpoint status and any authenticated previews."""
    workspaces = {}
    fixture_status = {}
    previews = {}
    sessions = {}
    for slot in lanes:
        route = probe.routes.get(slot)
        if route is None:
            workspaces[slot] = "unconfigured"
            continue
        if route.tls is None:
            workspaces[slot] = "tls_material_unavailable"
            continue
        try:
            proof = probe(slot, route.inventory_id, route.endpoint_id, timeout=1)
        except PermissionError:
            state = "denied"
        except (OSError, ValueError):
            state = "unavailable"
        else:
            state = "verified"
            if (proof.get("source") == "owned_guest_status" and proof.get("fixture_api_verified") is True
                    and type(proof.get("fixture_readback_verified")) is bool):
                fixture_status[slot] = {"readback_verified": proof["fixture_readback_verified"]}
                sessions[slot] = proof.get("session_id")
            if include_previews:
                try:
                    frame = probe.preview(route, proof.get("session_id"), timeout=1)
                except (OSError, ValueError):
                    pass
                else:
                    if frame is not None:
                        previews[slot] = frame
        workspaces[slot] = state
    status = {"source": "guest_status", "workspaces": workspaces, "fixture_status": fixture_status,
              "previews": previews, "ready": False,
              "launch_authorized": False, "input_endpoint_verified": False,
              "provider_binding_verified": False}
    if pairing_db is not None:
        reads = recent_reads() if recent_reads is not None else ()
        saved, visible, api_attempts = saved_pairing_status(probe, workspaces, pairing_db, sessions, reads,
                                                           require_recent=require_recent)
        status["saved_pairings"] = saved
        if recent_reads is not None:
            status["recent_provider_reads"] = visible
            status["recent_api_attempts"] = api_attempts
    return status


def current_paired_browser_records(probe, pairing_db, relay):
    if set(probe.routes) != {"alpha", "beta"}:
        raise ValueError("Configure both guest routes before exporting a paired run")
    if relay.provider_state() != "connected":
        raise ValueError("The paired provider is disconnected")
    observed = relay.recent_guest_reads()
    status = guest_status(probe, pairing_db, recent_reads=lambda: observed, include_previews=False, require_recent=False)
    current = relay.recent_guest_reads()
    if relay.provider_state() != "connected":
        raise ValueError("The paired provider disconnected during export")
    records = {}
    for slot in ("alpha", "beta"):
        attempt = status["recent_api_attempts"].get(slot, {})
        fixture = status["fixture_status"].get(slot, {})
        read = next((read for read in observed if read.route.workspace == slot
                     and read.api_state == "gui_saved" and read.browser_holds is not None), None)
        timing = attempt.get("guest_browser_clock_sampled") is True or attempt.get("guest_held_inputs_observed") is True
        if (not timing or fixture.get("readback_verified") is not True
                or read is None or read not in current):
            raise ValueError("Both current paired saves and their input timing records are required")
        records[slot] = read.browser_holds
    return records


def controller_activity(probe, pairing_db, controller_snapshot):
    """Expose controller HTTP activity for the current configured pairings."""
    pins, intervals = controller_snapshot()
    valid = set()
    now = time.monotonic_ns()
    try:
        with closing(Registry(pairing_db, read_only=True)) as registry:
            for pinned in pins:
                route = probe.routes.get(pinned.workspace)
                if (route is None or route.codex_identity is None
                        or route.codex_identity.fields() != pinned.identity.fields()
                        or (route.inventory_id, route.endpoint_id) != (pinned.desktop, pinned.endpoint)):
                    continue
                try:
                    revision = registry.revision(route.codex_identity, route.workspace, route.inventory_id,
                                                 endpoint=route.endpoint_id)
                except Denied:
                    continue
                if revision == pinned.revision:
                    valid.add(pinned)
    except (OSError, ValueError, sqlite3.Error):
        valid.clear()
    in_flight = []
    recent = {}
    for interval in intervals:
        if interval.route not in valid or interval.started_ns > now:
            continue
        workspace = interval.route.workspace
        if interval.finished_ns is None:
            in_flight.append(workspace)
        elif interval.verified and 0 <= now - interval.finished_ns < 10_000_000_000:
            recent[workspace] = interval
    overlap_us = None
    if set(recent) == {"alpha", "beta"}:
        begin = max(interval.started_ns for interval in recent.values())
        end = min(interval.finished_ns for interval in recent.values())
        if end - begin >= 1000:
            overlap_us = (end - begin) // 1000
    return {"source": "controller_input_requests", "loaded_workspaces": sorted(route.workspace for route in valid),
            "in_flight": sorted(in_flight),
            "verified_overlap_us": overlap_us, "observed_at_ms": time.time_ns() // 1_000_000}
