"""Serve only fictional profile and directory fixtures on guest loopback."""
from contextlib import ExitStack
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
from threading import Lock
import time
from urllib.parse import parse_qs, urlsplit

workspace = sys.argv[1]
proof = Path(sys.argv[2])
expected = "Mapped crystal inventory for the Moon Archive."
mixed = workspace in ("mixed-a", "mixed-b")
typing_pair = mixed or workspace.startswith("profile-typing-")
native_directory = workspace == "native-directory"
native_jobs = workspace == "native-jobs"
native_trace = native_directory or native_jobs
options = sys.argv[3:]
workspace_data = None
if mixed and len(options) >= 4 and options[-4] == "--workspace-data":
    workspace_data = options[-3:]
    options = options[:-4]
    if any(path.exists() or path.is_symlink() for path in (proof, proof.with_suffix(".ready"), proof.with_suffix(".port"))):
        raise ValueError("Persisted fixtures require a fresh runtime proof path")
api_save = mixed and options[:1] == ["--api-save"]
if api_save:
    if workspace_data is None:
        raise ValueError("API saves require the owned fixture's persistent workspace")
    options = options[1:]
reopen_only = native_trace and options == ["--reopen"]
capture_session = options[1] if mixed and len(options) == 2 and options[0] == "--capture-holds" else None
if capture_session is not None and (
        len(capture_session) != 32 or any(value not in "0123456789abcdef" for value in capture_session)):
    raise SystemExit("Invalid mixed browser capture session")
if options and not reopen_only and capture_session is None:
    raise SystemExit("Choose --reopen for native fixtures or --capture-holds SESSION for a mixed fixture")
capture_browser = native_trace or capture_session is not None
browser_clock = None
if capture_browser:
    from native_input import CLOCK_SCRIPT, EVENT_SCRIPT, record_event
if native_trace:
    from native_input import begin_run, read_run, read_selection, record_readback, write_selection

    native_run = read_run(proof, workspace) if reopen_only else begin_run(proof, workspace)
    read_selection(proof, native_run)
    selection_lock = Lock()
    event_run = native_run
elif capture_session is not None:
    from native_input import FIXTURE_CLOCK_SCRIPT, FixtureBrowserClock

    browser_clock = FixtureBrowserClock()
    proof.with_suffix(".native-events").touch(exist_ok=False)
    event_run = {"workspace": workspace, "run_id": capture_session}

record_input = typing_pair or native_directory or native_jobs
is_profile = workspace == "profile" or typing_pair
if typing_pair:
    expected = {
        "profile-typing-a": "Amber records remain in the quiet archive.",
        "profile-typing-b": "Indigo lanterns illuminate the winter gallery.",
    }[workspace.replace("mixed-", "profile-typing-")]
description = "Filed sample pages for the fictional Moon Archive."
people = {
    "Mira Copperfern": "Lantern Cartographer",
    "Ivo Starglass": "Cloud Archivist",
    "Pax Briarbell": "Lantern Conductor",
}
followed = set()
visits_after_both = 0
saved = False
profile = None
profile_lock = Lock()

STYLE = """
body{font:19px system-ui;margin:32px auto;max-width:680px;color:#222a35;background:#edf2f8}
h1{font-size:30px;margin:0 0 12px} main{background:white;border:1px solid #c8d2df;
border-radius:14px;padding:24px} button,a.action{font:inherit;border-radius:8px;border:0;
padding:9px 17px;display:inline-block;background:#23518a;color:white;text-decoration:none}
textarea{box-sizing:border-box;width:100%;display:block;font:inherit;padding:14px;margin:10px 0;
height:108px} .entry{display:flex;justify-content:space-between;align-items:center;
padding:16px 0;border-bottom:1px solid #d7dfe9}.role{color:#3d4f61;margin-top:5px}
.notice{color:#155829;font-weight:bold}.status{color:#155829}
"""
EVENTS = """
for (const kind of ['pointerdown', 'pointerup']) {
  window.addEventListener(kind, ({button, clientX, clientY}) => {
    navigator.sendBeacon('/events', JSON.stringify([kind, button, clientX, clientY]));
  }, true);
}
"""


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, body, content_type="text/html; charset=utf-8", status=200):
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'unsafe-inline'; script-src 'self'; "
                         "connect-src 'self'; form-action 'self'; base-uri 'none'")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def redirect(self, path):
        self.send_response(303)
        self.send_header("Location", path)
        self.end_headers()

    def do_GET(self):
        global visits_after_both
        route = urlsplit(self.path)
        if reopen_only and route.path != "/":
            self.send_error(404)
            return
        if mixed and route.path == "/fixture-api/task":
            self.reply(json.dumps({"workspace": workspace, "description": expected}),
                       "application/json")
            return
        if mixed and route.path == "/fixture-api/result":
            with profile_lock:
                if api_save:
                    try:
                        persisted = profile.read_saved()
                    except (OSError, ValueError):
                        self.send_error(503, "Could not confirm the persisted fixture")
                        return
                    result = "saved-and-reopened: " + persisted if persisted is not None else None
                    self.reply(json.dumps({"workspace": workspace, "readback": result}), "application/json")
                    return
                readback = proof.read_text() if proof.exists() else None
                awaiting_reopen = profile is not None and profile.description is not None and readback is None
                uncertain = profile is not None and profile.write_uncertain
            if uncertain:
                self.send_error(503, "Restart and inspect the fixture after the unconfirmed save")
            elif awaiting_reopen:
                self.send_error(409, "Open the existing saved fixture before reading its result")
            else:
                self.reply(json.dumps({"workspace": workspace, "readback": readback}), "application/json")
            return
        if route.path == "/events.js":
            self.reply(EVENTS, "application/javascript")
            return
        if capture_browser and route.path == "/native-input.js":
            self.reply(EVENT_SCRIPT, "application/javascript")
            return
        if browser_clock is not None and route.path == "/fixture-clock.js":
            self.reply(FIXTURE_CLOCK_SCRIPT, "application/javascript")
            return
        if browser_clock is not None and route.path == "/fixture-clock/wait":
            try:
                query = parse_qs(route.query, keep_blank_values=True)
                if set(query) != {"after"} or len(query["after"]) != 1:
                    raise ValueError("Invalid browser clock poll")
                challenge = browser_clock.wait(query["after"][0])
            except ValueError:
                self.send_error(400)
            else:
                if challenge is None:
                    self.send_response(204)
                    self.end_headers()
                else:
                    self.reply(json.dumps({"challenge": challenge}), "application/json")
            return
        if capture_browser and route.path == "/native-clock.js":
            self.reply(CLOCK_SCRIPT, "application/javascript")
            return
        if capture_browser and route.path == "/native-clock":
            self.reply(
                '<!doctype html><meta charset="utf-8"><title>Fixture clock sample</title>'
                f'<h1>{workspace} clock sample</h1><p>Run {event_run["run_id"]}</p>'
                '<button type="button">Sample browser clock</button> '
                '<output aria-live="polite">No sample</output><script src="/native-clock.js"></script>'
            )
            return
        if record_input and route.path == "/inputs.js":
            self.reply("""
document.querySelector('[data-record-input]')?.addEventListener('input', event => {
  navigator.sendBeacon('/inputs', JSON.stringify(event.target.value));
});
""", "application/javascript")
            return
        if route.path != "/":
            self.send_error(404)
            return

        query = parse_qs(route.query)
        selection = followed
        if native_trace:
            try:
                selection = set(read_selection(proof, native_run))
            except (OSError, ValueError):
                self.send_error(409, "Fixture state does not match this run")
                return
        if is_profile:
            if "edit" in query:
                with profile_lock:
                    reopened = saved and description == expected
                    if reopened:
                        proof.write_text(f"saved-and-reopened: {description}")
                heading = '<h1>Edit Experience</h1><h2>Inventory Steward</h2>'
                instructions = ""
                if profile is not None:
                    if workspace == "mixed-b":
                        heading = '<h1>Edit exhibit note</h1><h2>Winter Gallery catalog</h2>'
                    instructions = ('<p class="notice" role="status">Saved and reopened.</p>' if reopened
                                    else f'<p>Replace the field with this text.</p><blockquote>{escape(expected)}</blockquote>')
                content = (heading + instructions +
                           '<form method="post" action="/save">'
                           '<label for="description">Description</label>'
                           f'<textarea data-record-input id="description" name="description">{escape(description)}</textarea>'
                           '<button type="submit">Save description</button></form>')
            else:
                notice = '<p class="notice">Description saved</p>' if saved else ''
                content = ('<h1>Asha Lumenquill</h1><p>Fictional member · Moon Archive</p>'
                           '<h2>Experience</h2><article>'
                           '<div class="entry"><div><strong>Inventory Steward</strong>'
                           '<div class="role">Moon Archive</div></div>'
                           '<a class="action" href="/?edit=1">Edit experience</a></div>'
                           f'<p>{escape(description)}</p></article>{notice}')
        elif native_jobs:
            content = ('<h1>Fictional job board</h1><form method="get">'
                       '<label>Role <input name="role" data-record-input></label>'
                       '<button>Search jobs</button></form>')
            if query.get("role") == ["Atlas Curator"]:
                content += '<a href="/?application=atlas">Atlas Curator application details</a>'
            if query.get("application") == ["atlas"]:
                content += '<h2>Atlas Curator</h2><p>Fictional posting AT-17</p>'
                if not reopen_only:
                    content += ('<form method="post" action="/shortlist">'
                                '<input type="hidden" name="job" value="atlas"><button>Shortlist</button></form>')
            if "atlas" in selection:
                content += '<p>Shortlisted: Atlas Curator (AT-17)</p>'
                if not reopen_only and query.get("application") == ["atlas"]:
                    record_readback(proof, native_run, "shortlisted-and-reopened: Atlas Curator (AT-17)")
        else:
            if not reopen_only and selection == {"Mira Copperfern", "Ivo Starglass"}:
                visits_after_both += 1
                if visits_after_both >= 2:
                    readback = "Mira Copperfern=Following; Ivo Starglass=Following; Pax Briarbell=Follow; reloaded"
                    if native_trace:
                        record_readback(proof, native_run, readback)
                    else:
                        proof.write_text(readback)
            elif not reopen_only:
                visits_after_both = 0
                proof.unlink(missing_ok=True)
            rows = []
            search = query.get("role", [""])[0].casefold()
            for name, role in people.items():
                if native_directory and search not in role.casefold():
                    continue
                if name in selection:
                    action = '<strong class="status">Following</strong>'
                elif reopen_only:
                    action = '<span>Not following</span>'
                else:
                    action = ('<form method="post" action="/follow">'
                              f'<input type="hidden" name="person" value="{escape(name)}">'
                              '<button type="submit">Follow</button></form>')
                rows.append(f'<article class="entry"><div><strong>{name}</strong>'
                            f'<div class="role">{role}</div></div>{action}</article>')
            content = '<h1>Fictional people directory</h1><p>Find people by role.</p>'
            if native_directory:
                content += ('<form method="get"><label>Role <input name="role" data-record-input></label>'
                            '<button>Search people</button></form>')
            content += ''.join(rows)
        if reopen_only:
            self.reply('<!doctype html><meta charset="utf-8"><title>Owned fictional fixture</title>'
                       f'<style>{STYLE}</style><main><p>Read-only saved state</p>{content}</main>')
            return
        self.reply('<!doctype html><meta charset="utf-8"><title>Owned fictional fixture</title>'
                   f'<style>{STYLE}</style><main>{content}</main><script src="/events.js"></script>'
                   + ('<script src="/inputs.js"></script>' if record_input else '')
                   + ('<script src="/native-input.js"></script>' if capture_browser else '')
                   + ('<script src="/fixture-clock.js"></script>' if browser_clock is not None else ''))
        proof.with_suffix(".ready").touch()

    def do_POST(self):
        global description, saved
        if reopen_only:
            self.send_error(405)
            return
        received = time.monotonic_ns()
        received_utc = time.time_ns()
        length = int(self.headers.get("Content-Length", 0))
        if not 0 < length <= 2048:
            self.send_error(400)
            return
        body = self.rfile.read(length).decode()
        if browser_clock is not None and self.path in ("/fixture-clock/measure", "/fixture-clock/sample"):
            try:
                value = json.loads(body)
                if self.headers.get("Content-Type") != "application/json" or not isinstance(value, dict):
                    raise ValueError("Expected a browser clock JSON object")
                if self.path == "/fixture-clock/measure" and set(value) == {"challenge"}:
                    stamp = browser_clock.measure(value["challenge"])
                    self.reply(json.dumps({"workspace": workspace, "session_id": capture_session,
                                           "challenge": value["challenge"], "browser_us": stamp}), "application/json")
                elif self.path == "/fixture-clock/sample" and set(value) == {"challenge", "browser_us"}:
                    browser_clock.record(value["challenge"], value["browser_us"])
                    self.send_response(204)
                    self.end_headers()
                else:
                    raise ValueError("Invalid browser clock request")
            except TimeoutError:
                self.send_error(503)
            except ValueError:
                self.send_error(400)
            return
        if mixed and self.path == "/fixture-api/save":
            try:
                if (self.headers.get_content_type() != "application/json"
                        or json.loads(body) != {"workspace": workspace, "description": expected}):
                    raise ValueError("Unexpected owned fixture task")
            except ValueError:
                self.send_error(400)
                return
            if not api_save:
                self.reply(json.dumps({"workspace": workspace, "code": "gui_only",
                                       "write_applied": False}), "application/json", status=405)
                return
            with profile_lock:
                try:
                    profile.save(expected)
                except ValueError:
                    self.send_error(409, "The assigned fixture already has a saved result")
                    return
                except OSError:
                    self.send_error(503, "Could not confirm a durable fixture save")
                    return
                description = expected
                saved = True
            self.send_response(204)
            self.end_headers()
            return
        if api_save and self.path == "/save":
            self.send_error(405, "This fixture uses the assigned API save")
            return
        if capture_browser and self.path == "/native-input":
            try:
                record_event(proof, event_run, body)
            except ValueError:
                self.send_error(400)
                return
            self.send_response(204)
            self.end_headers()
            return
        if record_input and self.path == "/inputs":
            data = json.loads(body)
            if not isinstance(data, str) or len(data) > 120:
                self.send_error(400)
                return
            with proof.with_suffix(".inputs").open("a") as events:
                prefix = {"value": data, "at_ns": received, "at_utc_ns": received_utc}
                if native_trace:
                    prefix["run_id"] = native_run["run_id"]
                print(json.dumps(prefix), file=events)
            self.send_response(204)
            self.end_headers()
            return
        if self.path == "/events":
            try:
                kind, button, x, y = json.loads(body)
                event_type = {"pointerdown": 4, "pointerup": 5}[kind]
                if button != 0 or not all(isinstance(point, (int, float)) for point in (x, y)):
                    raise ValueError
            except (TypeError, ValueError, KeyError):
                self.send_error(400)
                return
            with proof.with_suffix(".events").open("a") as events:
                print(event_type, int(x), int(y), 1, received, file=events)
            if record_input:
                with proof.with_suffix(".pointer").open("a") as events:
                    print(json.dumps({"kind": kind, "x": int(x), "y": int(y),
                                      "at_ns": received, "at_utc_ns": received_utc}), file=events)
            self.send_response(204)
            self.end_headers()
            return
        fields = parse_qs(body)
        if is_profile and self.path == "/save":
            new_description = fields.get("description", [""])[0]
            with profile_lock:
                if profile is not None:
                    try:
                        profile.save(new_description)
                    except ValueError:
                        self.send_error(409, "Saved result is immutable and must match the assigned fixture")
                        return
                    except OSError:
                        self.send_error(503, "Could not confirm a durable fixture save")
                        return
                else:
                    proof.unlink(missing_ok=True)
                description = new_description
                saved = True
        elif workspace in ("follows", "native-directory") and self.path == "/follow":
            person = fields.get("person", [""])[0]
            if person not in people:
                self.send_error(400)
                return
            if native_directory:
                if not self.save_native_selection(person):
                    return
            else:
                followed.add(person)
        elif native_jobs and self.path == "/shortlist" and fields.get("job") == ["atlas"]:
            if not self.save_native_selection("atlas"):
                return
        else:
            self.send_error(404)
            return
        self.redirect("/?edit=1" if profile is not None and self.path == "/save" else "/")

    def save_native_selection(self, item):
        try:
            with selection_lock:
                selected = set(read_selection(proof, native_run))
                if item not in selected:
                    write_selection(proof, native_run, selected | {item})
        except (OSError, ValueError):
            self.send_error(409, "Fixture state does not match this run")
            return False
        return True


if __name__ == "__main__":
    with ExitStack() as scope:
        if workspace_data is not None:
            from guest_fixture_store import fixture_profile

            directory, inventory, endpoint = workspace_data
            profile = scope.enter_context(fixture_profile(directory, workspace, inventory, endpoint, expected))
            if profile.description is not None:
                description = profile.description
                saved = True
        server = scope.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Fixture))
        if profile is not None:
            server.daemon_threads = False
        proof.with_suffix(".port").write_text(str(server.server_port))
        server.serve_forever()
