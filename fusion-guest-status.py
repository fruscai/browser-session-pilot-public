"""Serve HTTPS status and an opt-in API-first attempt for one owned fixture."""
import argparse
import base64
from contextlib import contextmanager
import hashlib
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import runpy
import secrets
import ssl
import stat
from subprocess import SubprocessError
from threading import Lock
import time
from urllib.parse import parse_qs
from uuid import UUID

_NATIVE_INPUT = runpy.run_path(str(Path(__file__).with_name("native_input.py")))


def fixture_reply(port, path, *, request=None, timeout=0.4):
    connection = HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        headers = {"Accept": "application/json", "Connection": "close"}
        if request is None:
            connection.request("GET", path, headers=headers)
        else:
            connection.request("POST", path, body=json.dumps(request),
                               headers={**headers, "Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200 or response.getheader("Content-Type") != "application/json":
            raise ValueError("Unexpected owned fixture response")
        payload = response.read(4097)
        if len(payload) > 4096:
            raise ValueError("Owned fixture response exceeds limit")
        return json.loads(payload)
    finally:
        connection.close()


def capabilities(identity, port, fixture, expected):
    task = fixture_reply(port, "/fixture-api/task")
    result = fixture_reply(port, "/fixture-api/result")
    saved = "saved-and-reopened: " + expected
    if (task != {"workspace": fixture, "description": expected}
            or result not in ({"workspace": fixture, "readback": None}, {"workspace": fixture, "readback": saved})):
        raise ValueError("Owned fixture identity or readback mismatch")
    return {
        **identity,
        "source": "owned_guest_status",
        "observed_at_ms": time.time_ns() // 1_000_000,
        "fixture_api_verified": True,
        "fixture_readback_verified": result["readback"] == saved,
        "display_verified": False,
        "input_verified": False,
    }


def validate_preview_bytes(png):
    if not 24 <= len(png) <= 350_000 or not png.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR"):
        raise ValueError("Invalid owned preview")


def fixture_preview(path, identity, challenge):
    # Open the owner-selected snapshot once. Replacement during capture cannot
    # switch the payload to a different file.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        entry = os.fstat(stream.fileno())
        age_ns = time.time_ns() - entry.st_mtime_ns
        if (not stat.S_ISREG(entry.st_mode) or entry.st_uid != os.geteuid()
                or entry.st_mode & 0o077 or not 0 <= age_ns < 5_000_000_000
                or not 0 < entry.st_size <= 350_000):
            raise ValueError("Owned preview is stale or unavailable")
        png = stream.read(350_001)
    validate_preview_bytes(png)
    return {**identity, "challenge": challenge, "provenance": "owned_fixture_preview",
            "age_ms": (age_ns + 999_999) // 1_000_000, "png_base64": base64.b64encode(png).decode("ascii")}


def valid_challenge(value):
    return type(value) is str and len(value) == 32 and all(char in "0123456789abcdef" for char in value)


def linux_boot_id():
    with Path("/proc/sys/kernel/random/boot_id").open(encoding="ascii") as stream:
        value = stream.read(38).strip()
    if len(value) != 36:
        raise ValueError("Linux boot identifier unavailable")
    return UUID(value)


class HeldInput:
    """Observe a browser press only while its exact dispatch scope is live."""

    def __init__(self, proof, workspace, session):
        self.read_events = lambda: _NATIVE_INPUT["read_browser_events"](proof, workspace, session)
        self.lock = Lock()
        self.scope = self.window = None
        self.used = set()

    @contextmanager
    def input_scope(self, peer, token):
        with self.lock:
            self.scope = (peer, token)
            self.used.clear()
        try:
            yield
        finally:
            with self.lock:
                self.scope = self.window = None

    @contextmanager
    def hold(self, kind, code):
        # The owned batch has exactly one first press of each observed type.
        # Later clicks or typed characters can have delayed events in flight.
        if kind in self.used:
            yield
            return
        self.used.add(kind)
        try:
            seen = self.read_events()
        except FileNotFoundError:
            seen = []
        except (OSError, ValueError):
            yield
            return
        if any(row[1] == code for row in seen):
            yield
            return
        with self.lock:
            self.window = (kind, code, len(seen), secrets.token_hex(16))
        try:
            yield
        finally:
            # Close the observation window before the caller can issue release.
            with self.lock:
                self.window = None

    def sample(self, peer, token):
        with self.lock:
            scope = self.scope
            if (scope is None or not secrets.compare_digest(peer, scope[0])
                    or not secrets.compare_digest(token, scope[1])):
                raise PermissionError("No active input scope for this guest")
            if self.window is None:
                return None
            kind, code, count, hold_id = self.window
            try:
                rows = [row for row in self.read_events()[count:] if row[1] == code]
            except (OSError, ValueError):
                return None
            if len(rows) != 1 or rows[0][0] != ("pointerdown" if kind == "pointer" else "keydown"):
                return None
            return {"kind": kind, "id": hold_id, "browser_start_us": rows[0][3]}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        with self.server.operation_lock:
            self.get_fixture()

    def get_fixture(self):
        path, _, raw_query = self.path.partition("?")
        frame = path == "/v1/fixture/frame" and self.server.preview is not None
        evidence = path == "/v1/fixture/input-evidence" and self.server.capture_holds is not None
        clock = path == "/v1/fixture/browser-clock" and self.server.browser_clock is not None
        boot = path == "/v1/fixture/boot-identity" and self.server.boot_identity is not None
        if self.path != "/v1/fixture/capabilities" and not (frame or evidence or clock or boot):
            self.send_error(404)
            return
        if frame or evidence or clock or boot:
            query = parse_qs(raw_query, keep_blank_values=True)
            challenges = query.get("challenge", [])
            if set(query) != {"challenge"} or len(challenges) != 1 or not valid_challenge(challenges[0]):
                self.send_error(400)
                return
        if evidence or clock:
            peer = self.connection.getpeercert(binary_form=True)
            allowed = self.server.saved_input_peer
            grant = self.server.input_grant
            if clock and grant is not None and time.monotonic() < grant[2]:
                allowed = grant[1]
            if not peer or allowed is None or not secrets.compare_digest(hashlib.sha256(peer).digest(), allowed):
                self.send_error(403)
                return
        try:
            if clock:
                proof = self.server.browser_clock(challenges[0])
            elif boot:
                proof = self.server.boot_identity(challenges[0])
            elif frame:
                proof = self.server.preview(challenges[0])
            else:
                proof = self.server.capture()
            if evidence:
                if proof["fixture_readback_verified"] is not True:
                    raise ValueError("The saved input was not independently reopened")
                proof = {**self.server.identity, "challenge": challenges[0], "source": "owned_fixture_browser_holds",
                         "browser_holds": self.server.capture_holds()}
        except (HTTPException, OSError, ValueError, RuntimeError, SubprocessError):
            self.send_error(503, "Owned fixture unavailable")
            return
        self.send_json(proof)

    def send_json(self, value):
        payload = json.dumps(value).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self):
        if self.path == "/v1/fixture/observe-input" and self.server.held_input is not None:
            self.post_fixture()
        else:
            with self.server.operation_lock:
                self.post_fixture()

    def post_fixture(self):
        api_first = self.path == "/v1/fixture/api-first" and self.server.try_api_first is not None
        coordinate = self.path == "/v1/fixture/input" and self.server.run_fixture_input is not None
        observing = self.path == "/v1/fixture/observe-input" and self.server.held_input is not None
        input_preview = (self.path == "/v1/fixture/input-preview" and self.server.preview is not None
                         and self.server.run_fixture_input is not None)
        if not (api_first or coordinate or input_preview or observing):
            self.send_error(405)
            return
        try:
            peer = self.connection.getpeercert(binary_form=True)
            if not peer:
                self.send_error(403)
                return
            size = int(self.headers.get("Content-Length", "0"))
            limit = 4096 if coordinate else 256
            if self.headers.get("Content-Type") != "application/json" or not 0 < size <= limit:
                raise ValueError
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict):
                raise ValueError
        except (OSError, ValueError):
            self.send_error(400)
            return
        if body.get("session_id") != self.server.identity["session_id"]:
            self.send_error(409)
            return
        peer_digest = hashlib.sha256(peer).digest()
        if observing:
            self.observe_input(body, peer_digest)
            return
        if coordinate:
            self.coordinate_input(body, peer_digest)
            return
        if input_preview:
            self.preview_for_input(body, peer_digest)
            return
        if set(body) != {"session_id"}:
            self.send_error(400)
            return
        if self.server.api_attempted:
            self.send_error(409)
            return
        self.server.api_attempted = True
        try:
            attempt = self.server.try_api_first()
        except (OSError, ValueError, RuntimeError):
            attempt = {"api_state": "blocked"}
        state = attempt["api_state"]
        response = {**self.server.identity, "source": "owned_fixture_api_first", "api_state": state}
        if state == "saved":
            response["new_write_confirmed"] = attempt.get("save_status") == 204
        if state == "gui_only" and self.server.run_fixture_input is not None and self.server.preview is not None:
            token = secrets.token_hex(32)
            self.server.input_grant = (token, peer_digest, time.monotonic() + 90)
            response["input_grant"] = token
        self.send_json(response)

    def matching_input_grant(self, body, peer_digest):
        token = body.get("input_grant")
        grant = self.server.input_grant
        if (type(token) is not str or len(token) != 64 or not token.isascii()
                or grant is None or time.monotonic() >= grant[2]
                or not secrets.compare_digest(token, grant[0]) or not secrets.compare_digest(peer_digest, grant[1])):
            return None
        return grant

    def preview_for_input(self, body, peer_digest):
        challenge = body.get("challenge")
        if set(body) != {"session_id", "input_grant", "challenge"} or not valid_challenge(challenge):
            self.send_error(400)
            return
        grant = self.matching_input_grant(body, peer_digest)
        if grant is None or self.server.previewed_input_grant is grant:
            self.send_error(409)
            return
        try:
            proof = self.server.preview(challenge)
        except (OSError, ValueError, RuntimeError, SubprocessError):
            self.send_error(503, "Owned fixture unavailable")
            return
        if time.monotonic() >= grant[2]:
            self.send_error(409)
            return
        self.server.previewed_input_grant = grant
        self.send_json(proof)

    def observe_input(self, body, peer_digest):
        token = body.get("input_grant")
        challenge = body.get("challenge")
        if (set(body) != {"session_id", "input_grant", "challenge"} or not valid_challenge(challenge)
                or type(token) is not str or len(token) != 64 or not token.isascii()):
            self.send_error(400)
            return
        try:
            held = self.server.held_input.sample(peer_digest, token)
        except PermissionError:
            self.send_error(403)
            return
        self.send_json({**self.server.identity, "source": "owned_fixture_held_input",
                        "challenge": challenge, "held": held})

    def coordinate_input(self, body, peer_digest):
        grant = self.matching_input_grant(body, peer_digest)
        if (set(body) != {"session_id", "input_grant", "actions"}
                or grant is None or self.server.previewed_input_grant is not grant):
            self.send_error(409)
            return
        self.server.input_grant = None
        self.server.previewed_input_grant = None
        try:
            observer = self.server.held_input
            if observer is None:
                saved = self.server.run_fixture_input(body["actions"])
            else:
                with observer.input_scope(peer_digest, grant[0]):
                    saved = self.server.run_fixture_input(body["actions"], observe_hold=observer.hold)
        except (OSError, ValueError, RuntimeError, SubprocessError):
            saved = False
        if saved is True:
            self.server.saved_input_peer = peer_digest
        self.send_json({**self.server.identity, "source": "owned_fixture_input",
                        "saved_readback_verified": saved is True})

    def log_message(self, *_):
        pass


def binding_address(value):
    try:
        addr = ipaddress.IPv4Address(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("Use an exact private IPv4 address") from error
    if not addr.is_loopback and not any(addr in ipaddress.IPv4Network(network) for network in
                                        ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise argparse.ArgumentTypeError("Use an exact private IPv4 or loopback address")
    return str(addr)


def server_tls_context(cert, key, client_ca):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    if client_ca is not None:
        context.load_verify_locations(cafile=str(client_ca))
        context.verify_mode = ssl.CERT_REQUIRED
    return context


@contextmanager
def fixture_server(address, cert, key, client_ca, *, identity, fixture_port,
                   frame=None, capture_frame=None, api_first=False, run_fixture_input=None,
                   proof=None, browser_clock=False, observe_holds=False, boot_id=None):
    if frame is not None and capture_frame is not None:
        raise ValueError("Choose one owned fixture preview source")
    if (frame is not None or capture_frame is not None or api_first or run_fixture_input is not None) and client_ca is None:
        raise ValueError("Fixture action and preview routes require mutual TLS")
    if run_fixture_input is not None and not api_first:
        raise ValueError("Fixture input requires the guest API-first boundary")
    if browser_clock and run_fixture_input is None:
        raise ValueError("Fixture clock requires the owned input worker")
    if observe_holds and (run_fixture_input is None or proof is None):
        raise ValueError("Held input observations require the owned input worker and its browser trace")
    if boot_id is not None and client_ca is None:
        raise ValueError("Guest boot evidence requires mutual TLS")
    fixture = {"alpha": "mixed-a", "beta": "mixed-b"}[identity["workspace"]]
    helpers = runpy.run_path(str(Path(__file__).with_name("gui-guest.py")))
    expected = helpers["MIXED_TEXT"][fixture]
    context = server_tls_context(cert, key, client_ca)
    server_type = ThreadingHTTPServer if observe_holds else HTTPServer
    with server_type(address, Handler) as server:
        server.identity = identity
        server.operation_lock = Lock()
        server.held_input = HeldInput(proof, fixture, identity["session_id"]) if observe_holds else None
        server.api_attempted = False
        server.try_api_first = None
        server.input_grant = None
        server.previewed_input_grant = None
        server.saved_input_peer = None
        server.capture_holds = None
        server.browser_clock = None
        server.boot_identity = None
        if boot_id is not None:
            def boot_identity(challenge):
                identifier = boot_id()
                if not isinstance(identifier, UUID) or identifier.int == 0:
                    raise ValueError("Linux boot identifier unavailable")
                digest = hashlib.sha256(b"owned-linux-boot-v1\0" + bytes.fromhex(challenge) + identifier.bytes).hexdigest()
                return {**identity, "source": "owned_linux_boot_identity", "challenge": challenge, "digest": digest}
            server.boot_identity = boot_identity
        server.run_fixture_input = run_fixture_input
        if run_fixture_input is not None and proof is not None:
            def capture_holds():
                receipt = _NATIVE_INPUT["mixed_browser_holds"](proof, fixture, identity["session_id"], expected)
                _NATIVE_INPUT["checked_mixed_browser_holds"](receipt, fixture, identity["session_id"])
                return receipt
            server.capture_holds = capture_holds
        if browser_clock:
            def capture_clock(challenge):
                sample = fixture_reply(fixture_port, "/fixture-clock/measure",
                                       request={"challenge": challenge}, timeout=0.75)
                browser_us = sample.get("browser_us") if isinstance(sample, dict) else None
                if (sample != {"workspace": fixture, "session_id": identity["session_id"],
                               "challenge": challenge, "browser_us": browser_us}
                        or type(browser_us) is not int or not 0 < browser_us <= 2**53 - 1):
                    raise ValueError("Invalid or crossed owned browser clock sample")
                return {**identity, "challenge": challenge, "source": "owned_fixture_browser_clock",
                        "browser_us": browser_us}
            server.browser_clock = capture_clock
        if api_first:
            base = f"http://127.0.0.1:{fixture_port}/fixture-api"
            server.try_api_first = lambda: helpers["attempt_fixture_api"](base, fixture, proof)
        server.capture = lambda: {**capabilities(identity, fixture_port, fixture, expected),
                                  "api_first_enabled": api_first}
        server.preview = None
        if frame is not None:
            server.preview = lambda challenge: fixture_preview(frame, identity, challenge)
        if capture_frame is not None:
            def current_preview(challenge):
                encoded = capture_frame()
                if not isinstance(encoded, str) or not 0 < len(encoded) <= 466_668:
                    raise ValueError("Owned preview exceeds its size limit")
                validate_preview_bytes(base64.b64decode(encoded, validate=True))
                return {**identity, "challenge": challenge, "provenance": "owned_fixture_preview",
                        "age_ms": 0, "png_base64": encoded}
            server.preview = current_preview
        server.socket = context.wrap_socket(server.socket, server_side=True)
        yield server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", choices=("alpha", "beta"), required=True)
    parser.add_argument("--inventory-id", required=True)
    parser.add_argument("--endpoint-id", required=True)
    parser.add_argument("--fixture-port", type=int, required=True)
    parser.add_argument("--bind", type=binding_address, default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--cert", type=Path, required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--frame", type=Path, help="Fresh PNG exported from the assigned owned fixture")
    parser.add_argument("--client-ca", type=Path, help="Approved TLS trust for the owner client")
    parser.add_argument("--fixture-api-first", action="store_true", help="Allow one owned fixture API attempt")
    args = parser.parse_args()
    if not 1 <= args.fixture_port <= 65535 or not 0 <= args.port <= 65535:
        parser.error("Supply valid ports for the fixture and status service")
    if not args.inventory_id.strip() or not args.endpoint_id.strip():
        parser.error("Supply exact inventory and endpoint IDs")
    needs_client = args.frame is not None or args.fixture_api_first
    if needs_client != (args.client_ca is not None):
        parser.error("Provide --client-ca with the preview or fixture API option")
    if args.frame is not None and not args.frame.is_absolute():
        parser.error("Select an absolute owned preview path")
    identity = {"workspace": args.workspace, "inventory_id": args.inventory_id,
                "endpoint_id": args.endpoint_id, "session_id": secrets.token_hex(16)}
    try:
        with fixture_server((args.bind, args.port), args.cert, args.key, args.client_ca, identity=identity,
                            fixture_port=args.fixture_port, frame=args.frame, api_first=args.fixture_api_first) as server:
            print(f"https://{args.bind}:{server.server_port}/v1/fixture/capabilities", flush=True)
            server.serve_forever()
    except (OSError, ValueError):
        parser.exit(1, "Guest status service could not start with the selected listener and TLS identity.\n")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
