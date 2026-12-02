"""Drive two private Xvfb displays with coordinate input on macOS."""
import concurrent.futures
import json
import os
from pathlib import Path
import secrets
import select
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zlib

X11 = Path("/opt/X11")
HERE = Path(__file__).resolve().parent


def command(*args, **kwargs):
    return subprocess.check_output(args, timeout=8, **kwargs).decode().strip()


def png_from_capture(path):
    raw = path.read_bytes()
    _, size, _, pixels = raw.split(b"\n", 3)
    width, height = map(int, size.split())
    assert len(pixels) == width * height * 3
    scanlines = b"".join(b"\0" + pixels[row:row + 3 * width]
                         for row in range(0, len(pixels), 3 * width))

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data)))

    path.with_suffix(".png").write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(scanlines))
        + chunk(b"IEND", b"")
    )


def until(predicate):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if result := predicate():
            return result
        time.sleep(0.02)
    raise RuntimeError("Fixture did not reach its expected GUI state")


def main(output):
    output.mkdir(exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="isolated-x11-") as directory:
        temp = Path(directory)
        driver = temp / "driver"
        arch = "arm64" if "arm64" in command("lipo", "-archs", X11 / "lib/libXtst.dylib") else "x86_64"
        command("cc", "-arch", arch, "-Wall", "-Wextra",
                "-I" + str(X11 / "include"), "-L" + str(X11 / "lib"),
                "-framework", "AppKit", "-framework", "CoreGraphics", "-lXtst", "-lXfixes",
                "-lX11", str(HERE / "x11-fixture.m"), "-o", str(driver))
        processes = []
        try:
            workspaces = []
            for name, field_x, field_y, submit_x, submit_y in (
                ("alpha", 85, 107, 65, 170), ("beta", 315, 121, 145, 193),
            ):
                auth = temp / (name + ".xauth")
                auth.touch(mode=0o600)
                cookie = secrets.token_hex(16)
                command(X11 / "bin/xauth", "-f", auth, "add", ":0", "MIT-MAGIC-COOKIE-1", cookie)
                read_fd, write_fd = os.pipe()
                try:
                    try:
                        with (temp / (name + ".server.log")).open("w") as server_log:
                            xserver = subprocess.Popen(
                                [X11 / "bin/Xvfb", "-displayfd", str(write_fd), "-nolisten", "tcp",
                                 "-auth", auth, "-screen", "0", "480x280x24"],
                                pass_fds=(write_fd,), stdout=subprocess.DEVNULL, stderr=server_log,
                            )
                        processes.append(xserver)
                    finally:
                        os.close(write_fd)
                    if not select.select([read_fd], [], [], 8)[0]:
                        raise RuntimeError("Xvfb did not report an isolated display")
                    number = os.read(read_fd, 32).decode().strip()
                finally:
                    os.close(read_fd)
                if not number.isdecimal():
                    detail = (temp / (name + ".server.log")).read_text()[-500:]
                    raise RuntimeError("Xvfb failed to start: " + detail)
                display = ":" + number
                command(X11 / "bin/xauth", "-f", auth, "add", display, "MIT-MAGIC-COOKIE-1", cookie)
                env = dict(os.environ, DISPLAY=display, XAUTHORITY=str(auth))
                log = temp / (name + ".log")
                with log.open("w") as stdout:
                    fixture = subprocess.Popen([driver, "serve", name], env=env, stdout=stdout)
                processes.append(fixture)
                until(lambda: "ready" in log.read_text())
                workspaces.append((name, display, env, log, (field_x, field_y), (submit_x, submit_y)))

            assert len({workspace[1] for workspace in workspaces}) == 2
            barrier = threading.Barrier(2, timeout=8)
            host_start = command(driver, "host-state")
            host_samples = [host_start]

            def exercise(workspace):
                name, display, env, log, field, submit = workspace
                barrier.wait()
                started = time.monotonic_ns()
                command(driver, "move", *map(str, field), env=env)
                until(lambda: f"move {field[0]} {field[1]}" in log.read_text())
                barrier.wait()
                typing_started = time.monotonic_ns()
                command(driver, "type", name, env=env)
                typing_ended = time.monotonic_ns()
                until(lambda: log.read_text().splitlines().count("field-click") == 1
                      and sum(line.startswith("key ") for line in log.read_text().splitlines()) == len(name))
                barrier.wait()
                command(driver, "move", *map(str, submit), env=env)
                until(lambda: f"move {submit[0]} {submit[1]}" in log.read_text())
                barrier.wait()
                command(driver, "click", env=env)
                until(lambda: f"submitted {name}" in log.read_text())
                ended = time.monotonic_ns()
                capture = temp / (name + ".ppm")
                command(driver, "screenshot", capture, env=env)
                png_from_capture(capture)
                capture.with_suffix(".png").replace(output / (name + ".png"))
                events = log.read_text().splitlines()
                assert [line for line in events if line.startswith("key ")] == [f"key {c}" for c in name]
                assert [line for line in events if line.startswith("submitted ")] == [f"submitted {name}"]
                return {"workspace": name, "display": display, "started": started, "ended": ended,
                        "typing_started": typing_started, "typing_ended": typing_ended,
                        "events": events}

            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(exercise, workspace) for workspace in workspaces]
                while not all(future.done() for future in futures):
                    host_samples.append(command(driver, "host-state"))
                    time.sleep(0.02)
                runs = [future.result() for future in futures]
            host_samples.append(command(driver, "host-state"))
            overlap = min(run["ended"] for run in runs) - max(run["started"] for run in runs)
            typing_overlap = (min(run["typing_ended"] for run in runs)
                              - max(run["typing_started"] for run in runs))
            assert overlap > 0 and typing_overlap > 0
            evidence = {
                "overlap_ms": round(overlap / 1_000_000, 2),
                "typing_driver_overlap_ms": round(typing_overlap / 1_000_000, 2),
                "mac_focus_and_pointer_samples": len(host_samples),
                "mac_foreground_application_unchanged": len({s.split()[0] for s in host_samples}) == 1,
                "mac_pointer_unchanged": len({tuple(s.split()[1:]) for s in host_samples}) == 1,
                "workspaces": [{k: run[k] for k in ("workspace", "display", "events")} for run in runs],
            }
            (output / "evidence.json").write_text(json.dumps(evidence, indent=2) + "\n")
            print(json.dumps(evidence))
        finally:
            for process in reversed(processes):
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: python3 graphical-smoke.py NEW_OUTPUT_DIRECTORY")
    socket_dir = Path("/tmp/.X11-unix")
    if not socket_dir.is_dir() or socket_dir.stat().st_uid != 0:
        sys.exit("This XQuartz build requires a root-owned /tmp/.X11-unix before the test can run.")
    main(Path(sys.argv[1]).resolve())
