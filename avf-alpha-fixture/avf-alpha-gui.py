"""Owned graphical fixture. The live guest overlay supplies its ephemeral key."""
import base64
import ctypes as c
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import time

ROOT = Path("/run/parallel-alpha")
PERSISTENT = Path("/etc/parallel-persistent").exists()
PROOF = (ROOT / "state" if PERSISTENT else ROOT) / "proof"
LANE = Path("/etc/parallel-lane").read_text().strip()
if LANE not in ("alpha", "beta"):
    raise ValueError("Unknown workspace")
MARKER = f"{LANE} private guest input"
PORT = 40770


def gtk():
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk, Gdk, GLib
    return Gtk, Gdk, GLib


def save_marker(text):
    with PROOF.open("x", encoding="utf-8") as result:
        result.write(text)
        result.flush()
        os.fsync(result.fileno())


def form():
    Gtk, _, GLib = gtk()
    window = Gtk.Window(title=f"Owned {LANE.title()} input fixture")
    window.set_default_size(640, 480)
    window.move(0, 0)
    fixed = Gtk.Fixed()
    window.add(fixed)
    title = Gtk.Label(label=f"{LANE.title()} workspace")
    title.set_can_focus(True)
    fixed.put(title, 32, 48)
    Gtk.Settings.get_default().set_property("gtk-cursor-blink", False)
    entry = Gtk.Entry()
    entry.set_size_request(400, 42)
    fixed.put(entry, 32, 105)

    def save(widget):
        save_marker(widget.get_text())
        widget.set_sensitive(False)

    def refresh_saved_marker():
        if not PROOF.is_file() or PROOF.read_text(encoding="utf-8") != MARKER:
            return True
        entry.set_text(MARKER)
        entry.set_sensitive(False)
        return False

    if PROOF.is_file():
        entry.set_text(PROOF.read_text(encoding="utf-8"))
        entry.set_sensitive(False)
    else:
        entry.connect("activate", save)
        GLib.timeout_add(100, refresh_saved_marker)
    window.show_all()
    title.grab_focus()
    GLib.timeout_add(300, lambda: (ROOT / "ready").touch() or False)
    Gtk.main()


def capture():
    _, Gdk, _ = gtk()
    root = Gdk.get_default_root_window()
    if root is None:
        raise RuntimeError("No guest root framebuffer")
    pixels = Gdk.pixbuf_get_from_window(root, 0, 0, 640, 480)
    if pixels is None:
        raise RuntimeError("Guest framebuffer unavailable")
    success, data = pixels.save_to_bufferv("png", [], [])
    if not success:
        raise RuntimeError("Guest PNG encoding failed")
    print(base64.b64encode(data).decode("ascii"))


class FixtureInput:
    def __init__(self):
        self.x11 = x11 = c.CDLL("libX11.so.6")
        self.xtst = xtst = c.CDLL("libXtst.so.6")
        x11.XOpenDisplay.argtypes = [c.c_char_p]
        x11.XOpenDisplay.restype = c.c_void_p
        x11.XStringToKeysym.argtypes = [c.c_char_p]
        x11.XStringToKeysym.restype = c.c_ulong
        x11.XKeysymToKeycode.argtypes = [c.c_void_p, c.c_ulong]
        x11.XKeysymToKeycode.restype = c.c_ubyte
        x11.XSync.argtypes = [c.c_void_p, c.c_int]
        x11.XAutoRepeatOff.argtypes = [c.c_void_p]
        x11.XDefaultRootWindow.argtypes = [c.c_void_p]
        x11.XDefaultRootWindow.restype = c.c_ulong
        x11.XQueryPointer.argtypes = [c.c_void_p, c.c_ulong, c.POINTER(c.c_ulong), c.POINTER(c.c_ulong),
                                     *([c.POINTER(c.c_int)] * 4), c.POINTER(c.c_uint)]
        xtst.XTestFakeMotionEvent.argtypes = [c.c_void_p, c.c_int, c.c_int, c.c_int, c.c_ulong]
        for name in ("XTestFakeButtonEvent", "XTestFakeKeyEvent"):
            getattr(xtst, name).argtypes = [c.c_void_p, c.c_uint, c.c_int, c.c_ulong]
        self.display = x11.XOpenDisplay(None)
        if not self.display:
            raise RuntimeError("Cannot connect to owned X server")
        # The test intentionally holds a printable key at the two-guest barrier.
        x11.XAutoRepeatOff(self.display)
        self.stage = 0
        self.marker = MARKER

    def pointer(self):
        root, child = c.c_ulong(), c.c_ulong()
        x, y, local_x, local_y = c.c_int(), c.c_int(), c.c_int(), c.c_int()
        modifiers = c.c_uint()
        if not self.x11.XQueryPointer(self.display, self.x11.XDefaultRootWindow(self.display),
                                      *map(c.byref, (root, child, x, y, local_x, local_y, modifiers))):
            raise RuntimeError("Guest pointer readback unavailable")
        return [x.value, y.value]

    def key(self, token, down):
        name = ("space" if token == " " else token).encode()
        key = self.x11.XKeysymToKeycode(self.display, self.x11.XStringToKeysym(name))
        if not key or not self.xtst.XTestFakeKeyEvent(self.display, key, down, 0):
            raise RuntimeError("Keyboard dispatch rejected")

    def event(self, verb, choice=None):
        if verb != (b"pointer-down", b"pointer-up", b"key-down", b"key-up")[self.stage]:
            raise RuntimeError("Unexpected guest input sequence")
        clock = time.monotonic_ns()
        if verb in (b"pointer-down", b"pointer-up"):
            down = verb == b"pointer-down"
            x, y, self.marker = choice if choice is not None else (95, 125, self.marker)
            if down and not self.xtst.XTestFakeMotionEvent(self.display, 0, x, y, 0):
                raise RuntimeError("Guest coordinate motion rejected")
            if not self.xtst.XTestFakeButtonEvent(self.display, 1, down, 0):
                raise RuntimeError("Guest pointer input rejected")
        elif verb == b"key-down":
            self.key(self.marker[0], True)
        else:
            self.key(self.marker[0], False)
            for token in [*self.marker[1:], "Return"]:
                self.key(token, True)
                self.key(token, False)
                self.x11.XSync(self.display, 0)
                time.sleep(0.03)
        self.x11.XSync(self.display, 0)
        self.stage += 1
        if choice is not None:
            point = self.pointer()
            if point != [x, y]:
                raise RuntimeError("Guest pointer did not reach the selected location")
            return {"timing": [clock, time.monotonic_ns()], "point": point}
        return [clock, time.monotonic_ns()]


def parse_input(payload):
    try:
        raw = bytes.fromhex(payload.decode("ascii"))
    except ValueError:
        return None
    match = re.fullmatch(rb"([0-9]{1,3}),([0-9]{1,3}),([a-z ]{1,64})", raw)
    if match is None:
        return None
    x, y, text = int(match[1]), int(match[2]), match[3].decode("ascii")
    return (x, y, text) if x < 640 and y < 480 and text == MARKER else None


def serve():
    ROOT.mkdir(mode=0o700)
    if PERSISTENT:
        PROOF.parent.mkdir(mode=0o700)
        subprocess.run(["/usr/bin/mount", "-t", "virtiofs", "workspace-state", str(PROOF.parent)],
                       check=True, timeout=8)
    env = dict(os.environ, DISPLAY=":5", XAUTHORITY=str(ROOT / "Xauthority"), GDK_BACKEND="x11")
    subprocess.run(["/usr/bin/xauth", "-f", env["XAUTHORITY"], "add", ":5",
                    "MIT-MAGIC-COOKIE-1", secrets.token_hex(16)], check=True)
    with (ROOT / "xorg.log").open("w") as log:
        server = subprocess.Popen(["/usr/lib/xorg/Xorg", ":5", "vt7", "-nolisten", "tcp",
                                   "-noreset", "-auth", env["XAUTHORITY"]],
                                  stdout=log, stderr=log, env=env)
        app = None
        try:
            end = time.monotonic() + 25
            while not Path("/tmp/.X11-unix/X5").exists():
                if server.poll() is not None or time.monotonic() > end:
                    raise RuntimeError("Owned Xorg failed to start")
                time.sleep(0.1)
            os.environ.update(env)
            app = subprocess.Popen([sys.executable, __file__, "form"])
            while not (ROOT / "ready").exists():
                if app.poll() is not None or time.monotonic() > end:
                    raise RuntimeError("Owned form failed to start")
                time.sleep(0.1)
            device = FixtureInput()
            key = Path("/etc/parallel-alpha-key").read_bytes()
            with socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM) as sock:
                sock.bind((socket.VMADDR_CID_ANY, PORT))
                sock.listen(2)
                seen = set()
                api_declined = False
                # The owner may request a frame every two seconds during the
                # bounded 75-second input window, in addition to the workflow.
                for _ in range(64):
                    peer, _ = sock.accept()
                    with peer:
                        peer.settimeout(4)
                        try:
                            line = peer.makefile("rb").readline(256)
                            match = re.fullmatch(rb"(frame|task|api-(?:write|save)|pointer-down|pointer-up|key-down|key-up|readback):([a-f0-9]{32})(?::([a-f0-9]{1,100}))?:([a-f0-9]{64})\n", line)
                            if match is None:
                                peer.sendall(b"DENIED\n")
                                continue
                            verb, nonce, payload, claim = match.groups()
                            signed = verb + b":" + nonce + (b":" + payload if payload else b"")
                            expected = hmac.new(key, signed, hashlib.sha256).hexdigest().encode()
                            if nonce in seen or not hmac.compare_digest(claim, expected):
                                peer.sendall(b"DENIED\n")
                                continue
                            seen.add(nonce)
                            choice = parse_input(payload) if payload is not None else None
                            if payload is not None and (verb != b"pointer-down" or choice is None):
                                peer.sendall(b"DENIED\n")
                                continue
                            if verb == b"frame":
                                data = subprocess.check_output([sys.executable, __file__, "capture"], text=True, timeout=5).strip()
                            elif verb == b"readback":
                                data = PROOF.read_text(encoding="utf-8") if PROOF.exists() else None
                            elif verb == b"task":
                                data = {"status": 200, "operation": "save-marker"}
                            elif verb in (b"api-write", b"api-save"):
                                api_declined = False
                                if device.stage != 0 or PROOF.exists():
                                    data = {"status": 409, "code": "state_conflict", "write_applied": False}
                                elif verb == b"api-save" and LANE == "alpha":
                                    save_marker(MARKER)
                                    data = {"status": 200, "code": "saved", "write_applied": True}
                                else:
                                    api_declined = True
                                    data = {"status": 405, "code": "gui_only", "write_applied": False}
                            elif not api_declined:
                                data = {"status": 403, "code": "api_write_required", "write_applied": False}
                            else:
                                data = device.event(verb, choice)
                            body = json.dumps({"workspace": LANE, "nonce": nonce.decode(), "value": data},
                                              separators=(",", ":")).encode()
                            peer.sendall(hmac.new(key, body, hashlib.sha256).hexdigest().encode() + b":" + body + b"\n")
                        except OSError:
                            continue
        except Exception:
            # The serial console captures guest test diagnostics, which are discarded on the host.
            log.flush()
            print((ROOT / "xorg.log").read_text(errors="replace")[-2400:], file=sys.stderr, flush=True)
            raise
        finally:
            for process in (app, server):
                if process is not None and process.poll() is None:
                    process.terminate()
                    process.wait(timeout=5)


if __name__ == "__main__":
    {"form": form, "capture": capture, "serve": serve}[sys.argv[1]]()
