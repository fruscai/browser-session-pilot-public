"""Coordinate independently authorized guest launches and verified reopens."""
from concurrent.futures import ThreadPoolExecutor
import time


def run_owner_lanes(session, lanes, start, reopen, verify, *, archive=None, reopen_window=90, launch_window=None):
    """Launch each requested guest and offer reopen after its verified save."""
    with ThreadPoolExecutor(max_workers=len(lanes)) as pool:
        pending = list(lanes)
        launch_deadline = None if launch_window is None else time.monotonic() + launch_window
        starting = {}
        waiting = {}
        reopening = {}
        verified = set()
        paired_ready = session / "ready-reopen"

        def completed(future, lane, failure, *, retain=False):
            try:
                if future.result():
                    marker = verify(lane)
                    if retain and archive is not None:
                        try:
                            archive(lane, marker)
                        except (OSError, ValueError):
                            (session / f"{lane}-archive-failed").touch()
                    return True
            except Exception as error:
                print(f"{lane}: {type(error).__name__} during guest verification", flush=True)
            (session / f"{lane}-{failure}").touch()
            return False

        while pending or starting or waiting or reopening:
            for lane in tuple(pending):
                if launch_deadline is None or (session / f"run-start-{lane}").is_file():
                    pending.remove(lane)
                    starting[lane] = pool.submit(start, lane)
                elif time.monotonic() >= launch_deadline:
                    pending.remove(lane)
                    (session / f"{lane}-launch-expired").touch()

            for lane in tuple(starting):
                if not starting[lane].done():
                    continue
                if completed(starting.pop(lane), lane, "failed"):
                    waiting[lane] = time.monotonic() + reopen_window
                    (session / f"{lane}-reopen-ready").touch()

            # An already-running dashboard can still use the paired route.
            if len(waiting) == len(lanes) and not paired_ready.exists():
                paired_ready.touch()

            for lane in tuple(waiting):
                if time.monotonic() >= waiting[lane]:
                    del waiting[lane]
                    (session / f"{lane}-reopen-expired").touch()
                elif (session / "run-reopen").is_file() or (session / f"run-reopen-{lane}").is_file():
                    del waiting[lane]
                    reopening[lane] = pool.submit(reopen, lane)

            for lane in tuple(reopening):
                if reopening[lane].done() and completed(reopening.pop(lane), lane, "reopen-failed", retain=True):
                    (session / f"{lane}-reopen-verified").touch()
                    verified.add(lane)
            if pending or starting or waiting or reopening:
                time.sleep(0.1)
    return verified
