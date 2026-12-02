"""Serve the owner dashboard's Apple Virtualization fixture mode on loopback."""
import argparse
import base64
import binascii
from contextlib import contextmanager, ExitStack
import fcntl
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import hmac
import os
import json
from pathlib import Path
import re
import secrets
import signal
import stat
import struct
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
from threading import Event

from fixture_pairing import fixture_pairing
from owner_receipts import ReceiptStore, paired_host_overlap

HERE = Path(__file__).resolve().parent
PAGE = HERE.parent / "fusion-owner.html"
LANES = ("alpha", "beta")
PAIRING_ACTIONS = {f"/fixture-{action}-{lane}": (action, lane)
                   for lane in LANES for action in ("pair", "revoke")}
PROVIDER_CHECKS = {f"/check-codex-{lane}": lane for lane in LANES}
ACTIONS = ("/start", "/input", "/input-mixed", "/reopen", "/manual-pair", *(
    f"/{action}-{lane}" for lane in LANES for action in ("start", "input", "manual", "reopen")
), *PAIRING_ACTIONS)


@contextmanager
def workspace_ids(path, *, require_existing=False):
    """Keep one owner process attached to a private persisted lane map."""
    if path is None:
        yield {lane: secrets.token_hex(16) for lane in LANES}, None
        return
    if not path.is_absolute() or path.parent.resolve(strict=True) != path.parent:
        raise ValueError("Use an absolute workspace map path in a real directory")
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
    created = False
    if require_existing:
        fd = os.open(path, flags)
    else:
        try:
            fd = os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o600)
            created = True
        except FileExistsError:
            fd = os.open(path, flags)
    with os.fdopen(fd, "r+b", closefd=True) as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or info.st_nlink != 1):
            raise ValueError("The workspace map must be a private owner file")
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another owner dashboard is using that workspace map") from None
        if created:
            ids = {lane: secrets.token_hex(16) for lane in LANES}
            stream.write(json.dumps(ids).encode())
            stream.flush()
            os.fsync(stream.fileno())
        else:
            data = stream.read(513)
            if len(data) > 512:
                raise ValueError("Workspace map is too large")
            ids = json.loads(data)
            if (not isinstance(ids, dict) or set(ids) != set(LANES)
                    or any(type(value) is not str or not re.fullmatch(r"[0-9a-f]{32}", value)
                           for value in ids.values())
                    or len(set(ids.values())) != len(LANES)):
                raise ValueError("Workspace map has invalid lane IDs")
        yield ids, stream.fileno()


class Session:
    def __init__(self, root, iso, desktop_ids=None, receipts=None, workspace_lease=None, fixture_pairs=None):
        self.root = root
        self.iso = iso
        self.token = secrets.token_urlsafe(32)
        self.route_session_id = secrets.token_hex(16)
        self.worker = None
        self.staged_launch = False
        self.desktop_ids = dict(desktop_ids) if desktop_ids is not None else {
            lane: secrets.token_hex(16) for lane in LANES
        }
        self.receipts = receipts
        self.workspace_lease = () if workspace_lease is None else (workspace_lease,)
        if fixture_pairs is not None and fixture_pairs.desktops != self.desktop_ids:
            raise ValueError("Fixture pairing does not match this owner workspace map")
        self.fixture_pairs = fixture_pairs
        if receipts is not None:
            if receipts.desktop_ids != self.desktop_ids:
                raise ValueError("Saved receipt workspace map does not match this owner session")
            receipts.prepare_worker(root)

    def read_bound_status(self, workspace, desktop):
        """Return a bounded lifecycle view to the host-owned Codex adapter."""
        if self.desktop_ids.get(workspace) != desktop or workspace not in self.desktop_ids:
            raise PermissionError("Workspace does not match the pinned desktop")
        snapshot = self.snapshot()
        lane = snapshot["lanes"][LANES.index(workspace)]
        if not lane["launch_requested"]:
            state = "idle"
        elif lane["failed"]:
            state = "unavailable"
        elif lane["reopening"]:
            state = "starting"
        elif lane["saved"]:
            state = "stopped"
        elif lane["running"]:
            state = "running" if lane["capture_current"] else "unavailable"
        elif lane["starting"]:
            state = "starting"
        else:
            state = "unavailable"
        return {"workspace": workspace, "state": state}

    def bound_endpoint(self, workspace):
        """Identify the leased owner adapter for one persisted lane."""
        if not self.workspace_lease or workspace not in self.desktop_ids:
            raise ValueError("A leased owner workspace is required")
        return "avf-owner-" + self.desktop_ids[workspace]

    def check_provider_route(self, route):
        if (self.desktop_ids.get(route.workspace) != route.desktop
                or route.endpoint != self.bound_endpoint(route.workspace)):
            raise PermissionError("Workspace does not match the pinned owner endpoint")

    def read_provider_status(self, route):
        self.check_provider_route(route)
        return {**self.read_bound_status(route.workspace, route.desktop), "guest_session": self.route_session_id}

    def read_provider_preview(self, route):
        self.check_provider_route(route)
        lane = self.snapshot()["lanes"][LANES.index(route.workspace)]
        if not lane["capture_current"] or not lane["frame"]:
            raise PermissionError("No fresh frame in the assigned guest")
        encoded = lane["frame"]
        try:
            image = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error) as error:
            raise PermissionError("Invalid assigned guest preview") from error
        if (len(image) < 33 or not image.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR")
                or struct.unpack(">II", image[16:24]) != (640, 480)):
            raise PermissionError("Invalid assigned guest preview")
        return "data:image/png;base64," + encoded

    def frame(self, lane, phase):
        path = self.root / f"{lane}-{phase}.png"
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            return None
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 350_000:
                return None
            image = stream.read(350_001)
        if len(image) > 350_000 or not image.startswith(b"\x89PNG\r\n\x1a\n"):
            return None
        return base64.b64encode(image).decode("ascii"), info.st_mtime_ns

    def snapshot(self):
        started = self.worker is not None
        worker_status = self.worker.poll() if started else None
        alive = started and worker_status is None
        paired_input = any((self.root / name).is_file() for name in ("run-input", "manual-pair.json"))
        paired = paired_input or (self.root / "run-mixed").is_file()
        paired_reopen = (self.root / "run-reopen").is_file()
        now = time.time_ns()
        lanes = []
        for lane in LANES:
            launch_requested = started and (not self.staged_launch or (self.root / f"run-start-{lane}").is_file())
            launch_expired = (self.root / f"{lane}-launch-expired").is_file()
            before = self.frame(lane, "before")
            after = self.frame(lane, "after")
            api = (self.root / f"{lane}-api-verified").is_file()
            api_saved = (self.root / f"{lane}-api-saved").is_file()
            stopped = (self.root / f"{lane}-saved").is_file()
            failed = (self.root / f"{lane}-failed").is_file() or (launch_requested and not alive and not stopped)
            saved = bool(not failed and stopped and after and (api != api_saved)
                         and (self.root / f"{lane}-reopen-ready").is_file())
            released = paired or (self.root / f"run-{lane}").is_file() or (self.root / f"manual-{lane}.json").is_file()
            running = bool(alive and launch_requested and before and not stopped and not failed)
            capture = self.frame(lane, "live") or before
            fresh = bool(running and capture and 0 <= now - capture[1] <= 6_000_000_000)
            reopen_requested = paired_reopen or (self.root / f"run-reopen-{lane}").is_file()
            reopen_expired = (self.root / f"{lane}-reopen-expired").is_file()
            reopen_failed = (self.root / f"{lane}-reopen-failed").is_file()
            reopen_capture = self.frame(lane, "reopened") if (self.root / f"{lane}-reopen-verified").is_file() else None
            reopened = bool(saved and reopen_requested and not reopen_expired and not reopen_failed and reopen_capture)
            reopening = alive and saved and reopen_requested and not (reopened or reopen_failed or reopen_expired)
            visible = (reopen_capture if reopened else None) or after or before
            if running or not launch_requested:
                visible = capture if fresh else None
            retained = None
            archive_failed = (self.root / f"{lane}-archive-failed").is_file()
            if self.receipts is not None:
                try:
                    retained = self.receipts.read(lane)
                except (ValueError, OSError):
                    archive_failed = True
            lanes.append({
                "name": lane, "frame": visible[0] if visible else None,
                "captured_ms": visible[1] // 1_000_000 if visible else None,
                "capture_current": fresh, "running": running,
                "capture_id": hashlib.sha256(f"{self.token}:{lane}:{capture[0]}".encode("ascii")).hexdigest() if fresh else None,
                "launch_requested": launch_requested, "launch_expired": launch_expired,
                "launch_ready": not started or (alive and not launch_requested and not launch_expired),
                "starting": alive and launch_requested and not (running or stopped or failed),
                "input_ready": fresh and not released,
                "api_no_write_verified": api, "api_save_verified": api_saved and not api, "saved": saved, "failed": failed,
                "reopen_ready": alive and saved and not reopen_requested and not reopen_expired and not reopen_failed,
                "reopened_verified": reopened, "reopening": reopening,
                "reopen_failed": reopen_failed, "reopen_expired": reopen_expired,
                "retained_result": retained, "archive_failed": archive_failed,
                "fixture_chat": self.fixture_pairs.chat(lane) if self.fixture_pairs is not None else None,
            })
        if not started:
            stage = "idle"
        elif not alive:
            if worker_status == 0 and all(lane["reopened_verified"] for lane in lanes):
                stage = "passed"
            else:
                stage = "partial" if any(lane["reopened_verified"] for lane in lanes) else "failed"
        elif any(lane["reopening"] for lane in lanes):
            stage = "reopening"
        elif any(lane["reopen_ready"] for lane in lanes):
            stage = "awaiting_reopen"
        elif paired or any((self.root / f"run-{lane}").is_file() or (self.root / f"manual-{lane}.json").is_file()
                           for lane in LANES):
            stage = "input"
        elif any(lane["running"] for lane in lanes) and any(lane["launch_ready"] for lane in lanes):
            stage = "single_ready"
        else:
            stage = "ready" if all(lane["running"] for lane in lanes) else "booting"
        overlap = None
        if paired_input:
            overlap = {"state": "pending"}
            if all(lane["saved"] for lane in lanes):
                try:
                    overlap = {"state": "verified", "lower_bound_ms": paired_host_overlap(self.root, self.root)}
                except (OSError, ValueError):
                    overlap = {"state": "unconfirmed"}
            elif not alive or any(lane["failed"] for lane in lanes):
                overlap = {"state": "unconfirmed"}
        return {"stage": stage, "lanes": lanes, "token": self.token, "paired_input_overlap": overlap,
                "pair_ready": all(lane["input_ready"] for lane in lanes),
                "pair_reopen_ready": all(lane["reopen_ready"] for lane in lanes), "binding_verified": False,
                "fixture_pairing_enabled": self.fixture_pairs is not None}

    def launch(self, lane):
        if self.worker is not None:
            if lane is None or not self.snapshot()["lanes"][LANES.index(lane)]["launch_ready"]:
                return False
            (self.root / f"run-start-{lane}").touch(exist_ok=False)
            return True

        marker = self.root / f"run-start-{lane}" if lane is not None else None
        command = [sys.executable, "-B", str(HERE / "run.py"), "--persist-pair", "--owner-session", str(self.root)]
        if marker is not None:
            command.append("--staged-launch")
            marker.touch(exist_ok=False)
        log_path = self.root / "probe.log"
        try:
            with log_path.open("x") as log:
                try:
                    self.worker = subprocess.Popen(
                        [*command, str(self.iso)], stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                        start_new_session=True, pass_fds=self.workspace_lease,
                    )
                except OSError:
                    log_path.unlink(missing_ok=True)
                    raise
        except OSError:
            if marker is not None:
                marker.unlink(missing_ok=True)
            raise
        self.staged_launch = marker is not None
        return True

    def manual_input_valid(self, lane, payload, current):
        if (not isinstance(payload, dict) or set(payload) != {"x", "y", "text", "capture_id"}
                or type(payload["x"]) is not int or not 0 <= payload["x"] < 640
                or type(payload["y"]) is not int or not 0 <= payload["y"] < 480
                or payload["text"] != f"{lane} private guest input"
                or type(payload["capture_id"]) is not str or not re.fullmatch(r"[0-9a-f]{64}", payload["capture_id"])):
            raise ValueError("Invalid guest fixture point or marker")
        return current["input_ready"] and payload["capture_id"] == current["capture_id"]

    def manual_input(self, lane, payload):
        if lane == "pair":
            if not isinstance(payload, dict) or set(payload) != set(LANES):
                raise ValueError("The paired request requires both lane choices")
            choices = payload
        else:
            choices = {lane: payload}
        current = {item["name"]: item for item in self.snapshot()["lanes"]}
        if not all(self.manual_input_valid(name, choice, current[name]) for name, choice in choices.items()):
            return False
        path = self.root / f"manual-{lane}.json"
        pending = path.with_suffix(".pending")
        try:
            with pending.open("x") as stream:
                json.dump(payload, stream)
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)
        return True

    def action(self, route, payload=None):
        if route in PAIRING_ACTIONS:
            if self.fixture_pairs is None:
                return False
            action, lane = PAIRING_ACTIONS[route]
            return self.fixture_pairs.pair(lane) if action == "pair" else self.fixture_pairs.revoke(lane)
        if route == "/start":
            return self.launch(None)
        if route in ("/start-alpha", "/start-beta"):
            return self.launch(route.removeprefix("/start-"))
        if route in ("/manual-alpha", "/manual-beta", "/manual-pair"):
            return self.manual_input(route.removeprefix("/manual-"), payload)
        if route == "/input" and self.snapshot()["pair_ready"]:
            (self.root / "run-input").touch(exist_ok=False)
        elif route == "/input-mixed" and self.snapshot()["pair_ready"]:
            (self.root / "run-mixed").touch(exist_ok=False)
        elif route in ("/input-alpha", "/input-beta"):
            lane = route.removeprefix("/input-")
            if not self.snapshot()["lanes"][LANES.index(lane)]["input_ready"]:
                return False
            (self.root / ("run-" + lane)).touch(exist_ok=False)
        elif route == "/reopen" and self.snapshot()["pair_reopen_ready"]:
            (self.root / "run-reopen").touch(exist_ok=False)
        elif route in ("/reopen-alpha", "/reopen-beta"):
            lane = route.removeprefix("/reopen-")
            if not self.snapshot()["lanes"][LANES.index(lane)]["reopen_ready"]:
                return False
            (self.root / f"run-reopen-{lane}").touch(exist_ok=False)
        else:
            return False
        return True

    def close(self):
        if self.worker is not None and self.worker.poll() is None:
            try:
                os.killpg(self.worker.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            self.worker.wait(timeout=10)


class Handler(BaseHTTPRequestHandler):
    def own_host(self):
        return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

    def reply(self, body, mime):
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; "
            "img-src data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self.own_host():
            self.send_error(403)
        elif self.path == "/":
            self.reply(self.server.page, "text/html; charset=utf-8")
        elif self.path == "/owner.js":
            self.reply((HERE / "owner.js").read_bytes(), "text/javascript; charset=utf-8")
        elif self.path == "/status":
            snapshot = self.server.session.snapshot()
            provider = getattr(self.server, "provider_status", None)
            if provider is not None:
                snapshot["provider_status"] = provider()
            checks = getattr(self.server, "provider_checks", None)
            if checks is not None:
                snapshot["provider_checks"] = checks()
            self.reply(json.dumps(snapshot).encode(), "application/json")
        else:
            self.send_error(404)

    def do_POST(self):
        expected_origin = f"http://127.0.0.1:{self.server.server_port}"
        token = self.headers.get("X-AVF-Action", "")
        if (not self.own_host() or self.headers.get("Origin") != expected_origin
                or not hmac.compare_digest(token.encode(), self.server.session.token.encode())):
            self.send_error(403)
            return
        size = self.headers.get("Content-Length", "0")
        manual = self.path in ("/manual-alpha", "/manual-beta", "/manual-pair")
        check_lane = PROVIDER_CHECKS.get(self.path)
        if (self.path not in ACTIONS and check_lane is None) or (not manual and size != "0"):
            self.send_error(400)
            return
        try:
            payload = None
            if manual:
                maximum = 512 if self.path == "/manual-pair" else 256
                if not re.fullmatch(r"[1-9][0-9]{0,2}", size) or int(size) > maximum:
                    raise ValueError("Invalid request size")
                self.connection.settimeout(2)
                raw = self.rfile.read(int(size))
                if len(raw) != int(size):
                    raise ValueError("Incomplete request body")
                payload = json.loads(raw)
            if check_lane is not None:
                check = getattr(self.server, "request_provider_check", None)
                accepted = check is not None and check(check_lane)
            else:
                accepted = self.server.session.action(self.path, payload)
        except ValueError:
            self.send_error(400)
            return
        except OSError:
            self.send_error(503)
            return
        if accepted:
            self.reply(b'{"accepted":true}', "application/json")
        else:
            self.send_error(409)


def owner_server(session):
    """Serve the ordinary AVF owner dashboard for the supplied workspace lease."""
    shell, separator, _ = PAGE.read_text().partition("<script>")
    if not separator or '<template id="workspace">' not in shell:
        raise ValueError("Owner dashboard template is unavailable.")
    shell = shell.replace("Fusion Workspaces", "Parallel Browser Workspaces")
    shell = shell.replace(
        "</p></header>",
        '</p><button type="button" id="avf-start" disabled>Launch Alpha and Beta</button>'
        '<button type="button" id="avf-input" disabled>Run paired input</button>'
        '<button type="button" id="avf-input-mixed" disabled>Test API save and GUI fallback</button>'
        '<button type="button" id="avf-manual-pair" hidden disabled>Run both selected inputs</button>'
        '<button type="button" id="avf-reopen" disabled>Reopen Alpha and Beta</button>'
        '<p id="avf-overlap" aria-live="polite" hidden></p></header>',
        1,
    )
    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.page = (shell + '<script src="/owner.js" defer></script></html>').encode()
    server.session = session
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("iso", type=Path, help="Approved, staged Ubuntu 24.04.5 Desktop ARM64 ISO")
    parser.add_argument("--workspace-map", type=Path, help="Optional private file for stable owner lane IDs")
    parser.add_argument("--receipt-dir", type=Path, help="Optional private folder for verified fixture results")
    parser.add_argument("--fixture-pairing-dir", type=Path, help="Owner-only folder for synthetic pairing rehearsal")
    parser.add_argument("--provider-config", type=Path, help="Private config for observing already paired Codex chats")
    args = parser.parse_args()
    if args.receipt_dir is not None and args.workspace_map is None:
        parser.error("Retaining receipts requires a persistent --workspace-map.")
    if args.fixture_pairing_dir is not None and args.workspace_map is None:
        parser.error("Fixture pairing requires a persistent --workspace-map.")
    if args.provider_config and (not args.workspace_map or args.fixture_pairing_dir):
        parser.error("A provider config requires an existing workspace map and cannot use fixture pairing.")
    iso = args.iso
    if not iso.is_absolute() or not iso.is_file() or iso.is_symlink():
        parser.error("Specify an existing absolute ISO path.")
    with ExitStack() as resources:
        temp = resources.enter_context(TemporaryDirectory(prefix="owned-avf-owner-"))
        try:
            ids, lease = resources.enter_context(workspace_ids(args.workspace_map,
                                                               require_existing=args.provider_config is not None))
            receipts = ReceiptStore(args.receipt_dir, ids) if args.receipt_dir is not None else None
            pairs = resources.enter_context(fixture_pairing(args.fixture_pairing_dir, ids)) if args.fixture_pairing_dir else None
            session = Session(Path(temp).resolve(), iso, desktop_ids=ids, receipts=receipts, workspace_lease=lease,
                              fixture_pairs=pairs)
            resources.callback(session.close)
            if args.provider_config:
                from owner_provider import provider_view
                server = resources.enter_context(provider_view(session, args.provider_config))
            else:
                server = resources.enter_context(owner_server(session))
        except (OSError, ValueError) as error:
            parser.error(str(error))
        # The test harness and owner can stop the dashboard without abandoning VMs.
        def stop(_signal, _frame):
            raise KeyboardInterrupt
        signal.signal(signal.SIGTERM, stop)
        print(f"http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            if args.provider_config:
                Event().wait()
            else:
                server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
