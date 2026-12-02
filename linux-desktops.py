"""Run private graphical desktops inside a Linux guest, without opening a Mac window."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import secrets
import shutil
import signal
import subprocess
import tempfile
import threading
import time

WIDTH, HEIGHT = 800, 600
TOOLS = ("Xvfb", "xauth", "xdpyinfo", "openbox", "xterm", "xdotool")


def command(*args, env=None):
    return subprocess.check_output(args, env=env, text=True, timeout=8).strip()


@contextmanager
def process(args, **kwargs):
    child = subprocess.Popen(args, **kwargs)
    try:
        yield child
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


@dataclass(frozen=True)
class Desktop:
    name: str
    directory: Path
    display: str
    authority: Path

    def env(self):
        return dict(os.environ, DISPLAY=self.display, XAUTHORITY=str(self.authority))


def start_display(stack, root, index, *, window_manager=True):
    name = f"desktop-{index}"
    directory = root / name
    directory.mkdir(mode=0o700)
    authority = directory / "authority"
    authority.touch(mode=0o600)
    cookie = secrets.token_hex(16)
    display_number = next((n for n in range(89 + index, 190)
                           if not Path(f"/tmp/.X11-unix/X{n}").exists()
                           and not Path(f"/tmp/.X{n}-lock").exists()), None)
    if display_number is None:
        raise RuntimeError("No free X display number was found.")
    display = f":{display_number}"
    command("xauth", "-f", authority, "add", display, "MIT-MAGIC-COOKIE-1", cookie)
    log = stack.enter_context((directory / "xvfb.log").open("w"))
    xserver = stack.enter_context(process(
        ["Xvfb", display, "-noreset", "-nolisten", "tcp",
         "-auth", authority, "-screen", "0", f"{WIDTH}x{HEIGHT}x24"],
        stdout=log, stderr=log,
    ))
    desktop = Desktop(name, directory, display, authority)
    deadline = time.monotonic() + 3
    while subprocess.run(["xdpyinfo"], env=desktop.env(), timeout=2, check=False,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
        if xserver.poll() is not None or time.monotonic() >= deadline:
            detail = (directory / "xvfb.log").read_text()[-500:]
            raise RuntimeError(f"{name}: could not connect to {display}: {detail}")
        time.sleep(0.05)
    if window_manager:
        wm_log = stack.enter_context((directory / "openbox.log").open("w"))
        stack.enter_context(process(["openbox"], env=desktop.env(), stdout=wm_log, stderr=wm_log))
    return desktop


def smoke(stack, desktops, observe_seconds, stopped):
    output_lock = threading.Lock()

    def event(state, workspace=None):
        status = {"at": datetime.now(timezone.utc).isoformat(), "state": state}
        if workspace is not None:
            status["workspace"] = workspace
        with output_lock:
            print(json.dumps(status), flush=True)

    for index, desktop in enumerate(desktops):
        wrong_peer = desktops[(index + 1) % len(desktops)]
        wrong_env = dict(desktop.env(), XAUTHORITY=str(wrong_peer.authority))
        with_wrong_cookie = subprocess.run(
            ["xdpyinfo"], env=wrong_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=5, check=False,
        )
        if with_wrong_cookie.returncode == 0:
            raise RuntimeError(f"{desktop.name}: accepted another display's cookie")
    for desktop in desktops:
        # The terminal accepts one line as fixture data, then waits for cleanup.
        stack.enter_context(process(
            ["xterm", "-T", desktop.name, "-geometry", "44x10+20+30", "-e",
             "/bin/sh", "-c", 'printf "Enter synthetic marker: "; IFS= read -r line; '
             'printf "%s\\n" "$line" > "$1"; sleep 30', "fixture", desktop.directory / "result"],
            env=desktop.env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ))

    barrier = threading.Barrier(len(desktops), timeout=12)

    def exercise(desktop):
        env = desktop.env()
        window = command("xdotool", "search", "--sync", "--onlyvisible", "--name",
                         f"^{desktop.name}$", env=env).splitlines()[0]
        command("xdotool", "mousemove", "--window", window, "70", "60", "click", "1", env=env)
        event("ready", desktop.name)
        barrier.wait()
        event("typing", desktop.name)
        start = time.monotonic_ns()
        command("xdotool", "type", "--delay", "45", f"{desktop.name} marker", env=env)
        end = time.monotonic_ns()
        command("xdotool", "key", "Return", env=env)
        result = desktop.directory / "result"
        deadline = time.monotonic() + 5
        while not result.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        value = result.read_text().strip()
        if value != f"{desktop.name} marker":
            raise RuntimeError(f"{desktop.name}: unexpected keyboard readback {value!r}")
        event("verified", desktop.name)
        return ({"workspace": desktop.name, "display": desktop.display, "value": value}, start, end)

    with ThreadPoolExecutor(max_workers=len(desktops)) as pool:
        results = list(pool.map(exercise, desktops))
    overlap = min(end for _, _, end in results) - max(start for _, start, _ in results)
    if overlap <= 0:
        raise RuntimeError("The typing intervals did not overlap")
    if observe_seconds:
        event("observation_ready")
        stopped.wait(observe_seconds)
    print(json.dumps({"at": datetime.now(timezone.utc).isoformat(), "state": "complete",
                      "workspaces": [item["workspace"] for item, _, _ in results],
                      "cross_cookie_rejected": True,
                      "typing_overlap_ms": round(overlap / 1_000_000, 2)}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["run", "smoke"])
    parser.add_argument("--count", type=int, choices=range(2, 9), default=2)
    parser.add_argument("--observe-seconds", type=int, default=0, metavar="SECONDS",
                        help="keep verified smoke-test displays alive for up to 60 seconds")
    args = parser.parse_args()
    if not 0 <= args.observe_seconds <= 60 or (args.mode != "smoke" and args.observe_seconds):
        parser.error("--observe-seconds must be between 0 and 60 and applies only to smoke")
    if platform.system() != "Linux":
        parser.error("Run this inside a Linux guest or on a Linux host.")
    missing = [tool for tool in TOOLS if shutil.which(tool) is None]
    if missing:
        parser.error("Missing Linux tools: " + ", ".join(missing))

    stopped = threading.Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stopped.set())

    with tempfile.TemporaryDirectory(prefix="isolated-desktops-") as directory, ExitStack() as stack:
        desktops = [start_display(stack, Path(directory), i + 1) for i in range(args.count)]
        if len({desktop.display for desktop in desktops}) != args.count:
            raise RuntimeError("The displays are not distinct")
        if args.mode == "smoke":
            smoke(stack, desktops, args.observe_seconds, stopped)
        else:
            print(json.dumps([{"workspace": d.name, "DISPLAY": d.display,
                               "XAUTHORITY": str(d.authority)} for d in desktops]), flush=True)
            stopped.wait()


if __name__ == "__main__":
    main()
