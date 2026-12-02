"""Guest-side screenshot and typed coordinate actions for exactly one owned display."""
import base64
from contextlib import nullcontext
from ctypes import CDLL, c_char_p, c_int, c_ulong, c_void_p
import fcntl
import json
import runpy
import secrets
import struct
import sys
import time
import zlib
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener, urlopen


class FixtureRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


fixture_urlopen = build_opener(ProxyHandler({}), FixtureRedirectHandler()).open


def screenshot(desktop):
    x11 = CDLL("libX11.so.6")

    def bind(name, result, *args):
        function = getattr(x11, name)
        function.restype = result
        function.argtypes = args
        return function

    display = bind("XOpenDisplay", c_void_p, c_char_p)(desktop.display.encode())
    if not display:
        raise RuntimeError("Guest display unavailable")
    image = None
    try:
        root = bind("XDefaultRootWindow", c_ulong, c_void_p)(display)
        image = bind("XGetImage", c_void_p, c_void_p, c_ulong, c_int, c_int, c_int,
                     c_int, c_ulong, c_int)(display, root, 0, 0, WIDTH, HEIGHT, -1, 2)
        if not image:
            raise RuntimeError("Guest framebuffer unavailable")
        pixel = bind("XGetPixel", c_ulong, c_void_p, c_int, c_int)
        cursor = dict(line.split("=", 1) for line in
                      command("xdotool", "getmouselocation", "--shell", env=desktop.env()).splitlines())
        cx, cy = int(cursor["X"]), int(cursor["Y"])
        scanlines = bytearray()
        for y in range(HEIGHT):
            scanlines.append(0)
            for x in range(WIDTH):
                p = pixel(image, x, y)
                if (x == cx and abs(y - cy) <= 7) or (y == cy and abs(x - cx) <= 7):
                    p = 0xff4624
                scanlines.extend(((p >> 16) & 255, (p >> 8) & 255, p & 255))
    finally:
        if image:
            bind("XDestroyImage", c_int, c_void_p)(image)
        bind("XCloseDisplay", c_int, c_void_p)(display)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    return base64.b64encode(
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", WIDTH, HEIGHT, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(scanlines)) + chunk(b"IEND", b"")
    ).decode()


def fixture_allows_gui(status, outcome, workspace):
    return (
        status == 405
        and isinstance(outcome, dict)
        and outcome.get("write_applied") is False
        and outcome == {"workspace": workspace, "code": "gui_only", "write_applied": False}
    )


def fixture_clock_sample(manifest, challenge):
    if (not isinstance(challenge, str) or len(challenge) != 32
            or any(value not in "0123456789abcdef" for value in challenge)):
        raise ValueError("Invalid fixture clock challenge")
    return {"workspace": manifest["workspace"], "session_id": manifest["session_id"],
            "challenge": challenge, "guest_ns": str(time.monotonic_ns())}


def fixture_capture(workspace, started):
    return {"clock": "guest_monotonic", "workspace": workspace, "started_ns": started,
            "observed_ns": time.monotonic_ns()}


def attempt_fixture_api(base, workspace, proof=None):
    expected = MIXED_TEXT[workspace]
    saved = "saved-and-reopened: " + expected
    with fixture_urlopen(base + "/task", timeout=3) as response:
        if response.headers.get_content_type() != "application/json":
            raise ValueError("Expected an owned fixture JSON task")
        task = json.load(response)
        task_status = response.status
    if task_status != 200 or task != {"workspace": workspace, "description": expected}:
        raise RuntimeError("Fixture API task did not match the assigned workspace")
    initial, _ = fixture_api_result(base, workspace)
    if initial["readback"] is not None or (proof is not None and proof.exists()):
        return {"task_status": task_status, "save_status": None, "task": task, "saved_before_gui": True,
                "gui_allowed": False, "api_state": "saved" if initial["readback"] == saved else "blocked"}
    request = Request(base + "/save", json.dumps(task).encode(), {"Content-Type": "application/json"})
    outcome = None
    save_status = None
    started = time.monotonic_ns()
    try:
        with fixture_urlopen(request, timeout=3) as response:
            save_status = response.status
    except HTTPError as error:
        save_status = error.code
        with error:
            if save_status == 405 and error.headers.get_content_type() == "application/json":
                outcome = json.load(error)
    except OSError:
        pass
    capture = fixture_capture(workspace, started)
    result, _ = fixture_api_result(base, workspace)
    saved_before_gui = result["readback"] is not None or (proof is not None and proof.exists())
    gui_allowed = not saved_before_gui and fixture_allows_gui(save_status, outcome, workspace)
    state = "saved" if result["readback"] == saved else "gui_only" if gui_allowed else "blocked"
    return {"task_status": task_status, "save_status": save_status, "api_state": state,
            "task": task, "saved_before_gui": saved_before_gui, "gui_allowed": gui_allowed,
            "api_write_capture": capture}


def fixture_api_result(base, workspace):
    with fixture_urlopen(base + "/result", timeout=3) as response:
        if response.headers.get_content_type() != "application/json":
            raise ValueError("Expected an owned fixture JSON readback")
        api_result = json.load(response)
        status = response.status
    expected = "saved-and-reopened: " + MIXED_TEXT[workspace]
    if status != 200 or api_result not in ({"workspace": workspace, "readback": None},
                                           {"workspace": workspace, "readback": expected}):
        raise RuntimeError("Fixture API readback did not match the assigned workspace")
    return api_result, status


def read_fixture_api_result(base, workspace, saved):
    started = time.monotonic_ns()
    api_result, status = fixture_api_result(base, workspace)
    if api_result["readback"] != saved:
        raise RuntimeError("Fixture API readback did not match the assigned workspace")
    return {"api_readback_status": status, "api_readback": api_result,
            "api_readback_capture": fixture_capture(workspace, started)}


MIXED_TEXT = {
    "mixed-a": "Amber records remain in the quiet archive.",
    "mixed-b": "Indigo lanterns illuminate the winter gallery.",
}


def fixture_startup_manifest(workspace, endpoint_id, session_id, display, task, result,
                             display_verified, *, allow_saved=False):
    expected = MIXED_TEXT.get(workspace)
    valid_id = lambda value: isinstance(value, str) and bool(value)
    restored = expected is not None and result == {"workspace": workspace, "readback": "saved-and-reopened: " + expected}
    ready = (expected is not None and valid_id(endpoint_id) and valid_id(session_id)
             and endpoint_id != session_id and valid_id(display) and display_verified is True
             and task == {"workspace": workspace, "description": expected}
             and (result == {"workspace": workspace, "readback": None} or allow_saved and restored))
    return {
        "source": "owned_guest_fixture", "workspace": workspace,
        "endpoint_id": endpoint_id, "session_id": session_id, "display": display,
        "fixture_ready": ready, "fusion_guest_verified": False, "fixture_readback_verified": ready and restored,
    }


def valid_point(x, y):
    return type(x) is int and type(y) is int and 0 <= x < WIDTH and 0 <= y < HEIGHT


def fixture_browser_entry(port, *, owned):
    return f"http://127.0.0.1:{port}/" + ("?edit=1" if owned else "")


def validate_fixture_batch(actions, expected):
    if not isinstance(actions, list) or not 2 <= len(actions) <= 12:
        raise ValueError("An owned fixture input batch needs between 2 and 12 actions")
    clicks = texts = 0
    for action in actions:
        if not isinstance(action, dict):
            raise ValueError("Invalid fixture input action")
        name = action.get("name")
        if (name == "click" and set(action) == {"name", "x", "y"}
                and valid_point(action["x"], action["y"])):
            clicks += 1
        elif name == "type" and set(action) == {"name", "value"} and action["value"] == expected:
            texts += 1
        elif name != "hotkey" or set(action) != {"name", "keys"} or action["keys"] not in ("Ctrl+A", "Ctrl+R"):
            raise ValueError("Action is outside the owned fixture input scope")
    if not clicks or texts != 1:
        raise ValueError("An owned fixture batch needs a click and its exact assigned text")


def run_fixture_input(base, workspace, proof, dispatch, actions):
    validate_fixture_batch(actions, MIXED_TEXT[workspace])
    before, _ = fixture_api_result(base, workspace)
    if before["readback"] is not None or proof.exists():
        return False
    for action in actions:
        dispatch(action)
    deadline = time.monotonic() + 2
    while True:
        try:
            current, _ = fixture_api_result(base, workspace)
        except HTTPError as error:
            with error:
                if error.code != 409:
                    raise
        else:
            if current["readback"] is not None:
                return proof.exists() and current["readback"] == proof.read_text()
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def disable_owned_key_repeat(desktop):
    x11 = CDLL("libX11.so.6")
    x11.XOpenDisplay.argtypes = [c_char_p]
    x11.XOpenDisplay.restype = c_void_p
    display = x11.XOpenDisplay(desktop.display.encode())
    if not display:
        raise RuntimeError("Cannot configure the owned guest display")
    try:
        x11.XAutoRepeatOff.argtypes = [c_void_p]
        x11.XAutoRepeatOff(display)
    finally:
        x11.XCloseDisplay.argtypes = [c_void_p]
        x11.XCloseDisplay(display)


def owned_coordinate_action(action, env, observe_hold=None):
    if action["name"] != "type":
        coordinate_action(action, env, social=True, pointer_hold=0.45, observe_hold=observe_hold)
        return
    value = action["value"]
    if value not in MIXED_TEXT.values():
        raise ValueError("Only the assigned synthetic fixture text can be typed")
    first = value[0].lower()
    try:
        command("xdotool", "keydown", "Shift_L", env=env)
        try:
            with observe_hold("keyboard", "Key" + first.upper()) if observe_hold else nullcontext():
                command("xdotool", "keydown", first, env=env)
                time.sleep(0.50)
        finally:
            command("xdotool", "keyup", first, env=env)
    finally:
        command("xdotool", "keyup", "Shift_L", env=env)
    command("xdotool", "type", "--delay", "12", "--", value[1:], env=env)


def coordinate_action(action, env, *, social, pointer_hold=0.09, observe_hold=None):
    name = action["name"]

    def move(x, y):
        if not valid_point(x, y):
            raise ValueError("Point is outside the guest framebuffer")
        command("xdotool", "mousemove", str(x), str(y), env=env)

    if name in ("click", "scroll", "drag"):
        move(action["x"], action["y"])
        button = {"up": "4", "down": "5"}[action["direction"]] if name == "scroll" else "1"
        try:
            with observe_hold("pointer", "primary") if observe_hold and name == "click" else nullcontext():
                command("xdotool", "mousedown", button, env=env)
                time.sleep(pointer_hold)
                if name == "drag":
                    move(action["to_x"], action["to_y"])
        finally:
            command("xdotool", "mouseup", button, env=env)
    elif name == "type":
        value = action["value"]
        punctuation = " .,-" if social else ""
        if not value.isascii() or not all(c.isalnum() or c in punctuation for c in value) \
                or not 1 <= len(value) <= (120 if social else 24):
            raise ValueError("Only short synthetic fixture text is allowed")
        command("xdotool", "type", "--delay", "12" if social else "40", "--", value, env=env)
    elif name == "hotkey" and action["keys"] in (("Ctrl+A", "Ctrl+R") if social else ("Ctrl+S",)):
        command("xdotool", "key", action["keys"].lower(), env=env)
    else:
        raise ValueError("Unknown or disallowed action")


def guest_main(variant, fixture_code, native_input_code=None, *, serve_fixture=None, workspace_data=None, api_save=False):
    mixed = variant in ("mixed-a", "mixed-b")
    if serve_fixture is not None and not mixed:
        raise ValueError("The HTTPS worker only serves the owned mixed fixtures")
    if workspace_data is not None and serve_fixture is None:
        raise ValueError("The persisted guest fixture requires the owned HTTPS worker")
    if api_save and workspace_data is None:
        raise ValueError("API saves require the owned fixture's persistent workspace")
    typing_pair = mixed or variant.startswith("profile-typing-")
    social = typing_pair or variant in ("profile", "follows")
    with tempfile.TemporaryDirectory(prefix="codex-guest-gui-") as directory, ExitStack() as stack:
        root = Path(directory)
        # Another CLI session can be starting a display against the same guest.
        # Lock only allocation and startup. Subsequent input stays independent.
        with (Path.home() / ".codex-gui-display-allocation").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            desktop = start_display(stack, root, 1 if variant in ("records", "profile", "profile-typing-a", "mixed-a") else 2,
                                    window_manager=False)
        env = desktop.env()
        os.environ.update(env)
        if serve_fixture is not None and not api_save:
            disable_owned_key_repeat(desktop)
        fixture = root / "fixture.py"
        fixture.write_text(fixture_code)
        proof = root / "proof"
        capture_session = secrets.token_hex(16) if mixed else None
        fixture_command = ["python3", str(fixture), variant, str(proof)]
        if api_save:
            fixture_command.append("--api-save")
        if mixed:
            if not native_input_code:
                raise RuntimeError("Mixed fixture requires the browser input recorder")
            recorder = root / "native_input.py"
            recorder.write_text(native_input_code)
            read_browser_holds = runpy.run_path(str(recorder))["mixed_browser_holds"]
            fixture_command.extend(("--capture-holds", capture_session))
        if workspace_data is not None:
            shutil.copyfile(Path(__file__).with_name("guest_fixture_store.py"), root / "guest_fixture_store.py")
            fixture_command.extend(("--workspace-data", *workspace_data))
        fixture_log = stack.enter_context((root / "fixture.log").open("w"))
        app = stack.enter_context(process(fixture_command,
                                          env=env, stdout=fixture_log, stderr=fixture_log))
        browser = None
        if social:
            port_file = proof.with_suffix(".port")
            deadline = time.monotonic() + 5
            while not port_file.exists():
                if app.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError("Owned fixture HTTP server did not start.")
                time.sleep(0.025)
            port = int(port_file.read_text())
            chrome = Path("/snap/bin/chromium")
            if not chrome.exists():
                raise RuntimeError("The social fixture requires the guest's sandboxed Chromium Snap.")
            browser_env = dict(env)
            snap_common = Path.home() / "snap/chromium/common"
            snap_common.mkdir(parents=True, exist_ok=True)
            browser_home = Path(stack.enter_context(tempfile.TemporaryDirectory(
                dir=snap_common, prefix="owned-fixture-")))
            profile = browser_home / "profile"
            authority = browser_home / "authority"
            shutil.copyfile(desktop.authority, authority)
            authority.chmod(0o600)
            browser_env["XAUTHORITY"] = str(authority)
            browser_log = stack.enter_context((root / "browser.log").open("w"))
            browser = stack.enter_context(process([
                str(chrome), f"--user-data-dir={profile}", "--no-first-run",
                "--no-default-browser-check", "--disable-background-networking",
                "--disable-component-update", "--proxy-server=http://127.0.0.1:1",
                "--window-size=800,600", "--window-position=0,0", "--kiosk",
                fixture_browser_entry(port, owned=serve_fixture is not None),
            ], env=browser_env, stdout=browser_log, stderr=browser_log))
        deadline = time.monotonic() + (18 if social else 5)
        while not proof.with_suffix(".ready").exists():
            if browser and browser.poll() is not None:
                raise RuntimeError("Browser did not start: " + (root / "browser.log").read_text()[-700:])
            if app.poll() is not None or time.monotonic() >= deadline:
                log = "browser.log" if social else "fixture.log"
                detail = (root / log).read_text()[-500:]
                raise RuntimeError(f"{variant} fixture did not open (exit {app.poll()}). {detail}")
            time.sleep(0.025)
        if browser:
            time.sleep(0.5)
        ready = {"ready": True, "display": desktop.display}
        if mixed:
            base = f"http://127.0.0.1:{port}/fixture-api"
            with urlopen(base + "/task", timeout=3) as response:
                task = json.load(response)
            with urlopen(base + "/result", timeout=3) as response:
                result = json.load(response)
            # The screenshot reads the framebuffer and queries the pointer in this X session.
            display_verified = bool(screenshot(desktop))
            manifest = fixture_startup_manifest(
                variant, f"fixture-loopback:{port}", capture_session,
                desktop.display, task, result, display_verified, allow_saved=workspace_data is not None,
            )
            if not manifest["fixture_ready"]:
                raise RuntimeError("Mixed fixture startup readback did not match its workspace")
            ready["fixture_startup"] = manifest
            if serve_fixture is not None:
                def ensure_running():
                    if app.poll() is not None or browser.poll() is not None:
                        raise RuntimeError("The owned browser fixture stopped")

                def dispatch(action, *, observe_hold=None):
                    ensure_running()
                    owned_coordinate_action(action, env, observe_hold)

                def capture():
                    ensure_running()
                    return screenshot(desktop)

                serve_fixture(port, proof, manifest, dispatch, capture)
                return
        print(json.dumps(ready), flush=True)
        gui_allowed = False
        fixture_attempted = False
        for line in sys.stdin:
            try:
                action = json.loads(line)
                name = action["name"]
                start = time.monotonic_ns()
                if name == "screenshot":
                    data = {"image": screenshot(desktop)}
                elif name == "fixture_clock" and mixed:
                    data = fixture_clock_sample(manifest, action.get("challenge"))
                elif name == "fixture_api" and mixed:
                    if fixture_attempted:
                        raise ValueError("This guest workflow already attempted its fixture API")
                    fixture_attempted = True
                    data = attempt_fixture_api(f"http://127.0.0.1:{port}/fixture-api", variant, proof)
                    gui_allowed = data["gui_allowed"]
                elif name == "verify":
                    data = {"readback": proof.read_text() if proof.exists() else None}
                    if mixed:
                        data.update(read_fixture_api_result(f"http://127.0.0.1:{port}/fixture-api",
                                                            variant, data["readback"]))
                        if data["readback"] is not None:
                            gui_allowed = False
                            data["browser_input_holds"] = read_browser_holds(
                                proof, variant, capture_session, task["description"])
                    events = proof.with_suffix(".events")
                    if events.exists():
                        data["fixture_mouse_events"] = events.read_text().splitlines()[:24]
                    inputs = proof.with_suffix(".inputs")
                    if typing_pair and inputs.exists():
                        data["fixture_input_events"] = [json.loads(line) for line in inputs.read_text().splitlines()]
                else:
                    if mixed and not gui_allowed:
                        raise RuntimeError("GUI input requires an explicit unsupported fixture API write")
                    coordinate_action(action, env, social=social)
                    data = {}
                data.update(start_ns=start, end_ns=time.monotonic_ns())
                print(json.dumps(data), flush=True)
            except Exception as error:
                print(json.dumps({"error": str(error)}), flush=True)
