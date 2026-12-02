import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import { once } from 'node:events';
import { createInterface } from 'node:readline';
import { captureGuestClock } from './guest-clock.mjs';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';

const worker = String.raw`
import io, json, runpy, sys, tempfile, time
from pathlib import Path
from types import SimpleNamespace

owner = runpy.run_path("fusion-owner.py")
startup = runpy.run_path("gui-guest.py")["fixture_startup_manifest"]
source = Path("social-fixture.py").read_text()
request = json.loads(sys.argv[1])
workspace = request["workspace"]
with tempfile.TemporaryDirectory() as root:
    manifests = {}
    for slot, variant in (("alpha", "mixed-a"), ("beta", "mixed-b")):
        sys.argv = ["social-fixture.py", variant, str(Path(root) / variant)]
        env = {"__name__": "owned_fixture"}
        exec(compile(source, "social-fixture.py", "exec"), env)
        handler = object.__new__(env["Fixture"])
        replies = []
        handler.reply = lambda body, *args: replies.append(json.loads(body))
        for path in ("/fixture-api/task", "/fixture-api/result"):
            handler.path = path
            handler.do_GET()
        manifests[slot] = startup(variant, "endpoint-" + slot, "session-" + slot,
                                  ":1" if slot == "alpha" else ":2", *replies, True)
    assert all(record["fixture_ready"] and not record["fusion_guest_verified"]
               for record in manifests.values())
    routes = {slot: dict(inventory_id="vm-" + slot, endpoint_id=record["endpoint_id"],
                         provider_binding_id="thread-" + slot)
              for slot, record in manifests.items()}
    state = {"alpha": ("stopped", 1), "beta": ("suspended", 1)}
    calls = []
    reads = []

    def proof(slot, inv):
        return dict(workspace=slot, inventory_id=inv, verified=True, revoked=False,
                    observed_at_ms=time.time_ns() // 1_000_000)

    def guest(slot, inv, endpoint, *, timeout):
        phase, generation = state[slot]
        reads.append((slot, phase))
        return dict(endpoint_id=endpoint,
                    lifecycle=dict(proof(slot, inv), state=phase, generation=generation))

    def binding(slot, inv, identity, *, timeout):
        endpoint = {} if request.get("omit_endpoint") else {"endpoint_id": routes[slot]["endpoint_id"]}
        return dict(proof(slot, inv), provider_binding_id=identity, persistent=True, **endpoint)

    def operate(slot, endpoint, operation):
        calls.append((slot, endpoint, operation))
        if request.get("simulate_no_readback") is not True:
            state[slot] = ("running", 2)

    handler = object.__new__(owner["Handler"])
    handler.path = "/fixture-lifecycle"
    payload = json.dumps({k: request[k] for k in ("workspace", "operation")}).encode()
    handler.headers = {"Content-Length": len(payload)}
    handler.rfile = io.BytesIO(payload)
    handler.wfile = io.BytesIO()
    handler.send_response = lambda _: None
    handler.send_header = lambda *_: None
    handler.end_headers = lambda: None
    handler.server = SimpleNamespace(fixture_action=lambda body: owner["fixture_lifecycle"](
        body, routes, guest, binding, operate))
    handler.do_POST()
    if request.get("omit_endpoint"):
        assert not calls and len(reads) == 1
        result = json.loads(handler.wfile.getvalue())
        assert result == {"state": "blocked", "provenance": "offline_fixture"}
    else:
        assert calls == [(workspace, routes[workspace]["endpoint_id"], request["operation"])]
        assert len(reads) == 2
    other = "beta" if workspace == "alpha" else "alpha"
    assert state[other][1] == 1 and all(slot == workspace for slot, _ in reads)
    print(handler.wfile.getvalue().decode())
`;

const cards = [];
const elements = {
  source: {},
  'fusion-host-preflight': {},
  'fusion-host-versions': {},
  'fusion-host-support': {},
  'refresh-fusion-power': { addEventListener(_, callback) { this.click = callback; } },
  'controller-activity': {},
  'acceptance-summary': {},
  'acceptance-gaps': { append() {}, replaceChildren() {} },
  workspaces: { append(card) { cards.push(card); }, replaceChildren() { cards.length = 0; } },
  workspace: { content: { cloneNode() {
    const fields = {};
    const buttons = ['Launch', 'Resume'].map(action => ({
      dataset: { action },
      setAttribute() {},
      addEventListener(_, callback) { this.click = callback; },
    }));
    return { buttons, querySelector: key => fields[key] ??= { setAttribute() {} }, querySelectorAll: () => buttons };
  } } },
};
let pending;
let outcome;
let simulateNoReadback = false;
let omitEndpoint = false;
const view = {
  document: { getElementById: key => elements[key], createElement: () => ({}) },
  location: { protocol: 'file:' },
  AbortSignal,
  fetch(path, options) {
    assert.equal(path, '/fixture-lifecycle');
    const request = JSON.parse(options.body);
    request.simulate_no_readback = simulateNoReadback;
    request.omit_endpoint = omitEndpoint;
    outcome = JSON.parse(execFileSync('python3', ['-B', '-c', worker, JSON.stringify(request)]));
    return new Promise(resolve => { pending = resolve; });
  },
};
const page = readFileSync(new URL('fusion-owner.html', import.meta.url), 'utf8');
runInNewContext(page.split('<script>')[1].split('</script>')[0], view);
const activityPanel = elements['controller-activity'];
const activity = { source: 'controller_input_requests', provider_state: 'connected', verified_overlap_us: null };
view.renderControllerActivity({ ...activity, observed_at_ms: Date.now(), in_flight: ['alpha', 'beta'] });
assert.equal(activityPanel.hidden, false);
assert.equal(activityPanel.textContent, 'Controller coordinate requests in flight for Alpha and Beta.');
view.renderControllerActivity({ ...activity, observed_at_ms: Date.now(), in_flight: ['beta'] });
assert.equal(activityPanel.textContent, 'Controller coordinate requests in flight for Beta.');
view.renderControllerActivity({ ...activity, observed_at_ms: Date.now(), in_flight: [], verified_overlap_us: 48123 });
assert.equal(activityPanel.textContent, 'Verified controller request overlap 48.123 ms.');
view.renderControllerActivity({ ...activity, observed_at_ms: Date.now(), in_flight: [], provider_state: 'disconnected',
  verified_overlap_us: 48123 });
assert.match(activityPanel.textContent, /disconnected/);
assert.doesNotMatch(activityPanel.textContent, /overlap/);
view.renderControllerActivity({ ...activity, observed_at_ms: Date.now(), in_flight: [], provider_state: 'protocol_error' });
assert.match(activityPanel.textContent, /protocol error/);
view.renderControllerActivity({ ...activity, observed_at_ms: Date.now(), in_flight: [], loaded_workspaces: ['beta'] });
assert.equal(activityPanel.textContent, 'Loaded Codex chat routes for Beta.');
view.renderControllerActivity({ ...activity, observed_at_ms: Date.now(), in_flight: [], loaded_workspaces: [] });
assert.match(activityPanel.textContent, /Load the assigned chats/);
view.renderControllerActivity({ ...activity, observed_at_ms: Date.now() - 3000, in_flight: ['alpha', 'beta'] });
assert.equal(activityPanel.hidden, true);
view.renderControllerActivity({ ...activity, source: 'fixture', observed_at_ms: Date.now(), in_flight: ['alpha', 'beta'] });
assert.equal(activityPanel.textContent, '');
assert.equal(activityPanel.hidden, true);
view.renderStatus({ source: 'offline_fixture', fixture_actions_enabled: true });

for (const [lane, action, noReadback] of [[0, 0, false], [1, 1, true]]) {
  simulateNoReadback = noReadback;
  const status = cards[lane].querySelector('output');
  cards[lane].buttons[action].click();
  assert.equal(status.textContent, 'Waiting for fixture readback.');
  pending({ ok: true, json: async () => outcome });
  await new Promise(resolve => setImmediate(resolve));
  assert.match(status.textContent, noReadback ? /unconfirmed/ : /independent readback/);
}
omitEndpoint = true;
simulateNoReadback = false;
const blockedStatus = cards[0].querySelector('output');
cards[0].buttons[0].click();
pending({ ok: true, json: async () => outcome });
await new Promise(resolve => setImmediate(resolve));
assert.match(blockedStatus.textContent, /operation blocked/);
console.log('PASS: owner action rejected without known endpoint binding');
console.log('PASS: exact guest startup → actual viewer button → guarded lane action → independent readback');

const {paired: stagedStatus, alpha_only: alphaStaging, review: reviewStatus,
  power: powerStatus, refreshed, unavailable} = JSON.parse(execFileSync('python3', ['-B', '-c', String.raw`
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import urlopen
from contextlib import redirect_stdout
import io, json, runpy, select, subprocess, sys
import plistlib
from types import SimpleNamespace

owner = runpy.run_path("fusion-owner.py")
with TemporaryDirectory() as temporary:
    mount = Path(temporary).resolve()
    host = owner["PREFLIGHT"]["fusion_host_preflight"]
    os_metadata = mount / "system.plist"
    app_metadata = mount / "Fixture Fusion.app" / "Contents" / "Info.plist"
    app_metadata.parent.mkdir(parents=True)
    app_metadata.write_bytes(plistlib.dumps({"CFBundleShortVersionString": "13.6.4", "CFBundleVersion": "24585314"}))
    with patch.dict(host.__globals__, {"MACOS_INFO": os_metadata, "FUSION_INFO": app_metadata}), patch(
            "platform.machine", return_value="arm64"), patch("platform.system", return_value="Darwin"), patch(
            "subprocess.run", side_effect=AssertionError("Host observation launched a process")):
        os_metadata.write_bytes(plistlib.dumps({"ProductVersion": "15.7", "ProductBuildVersion": "24G222"}))
        assert host()["support"] == "documented_family"
        os_metadata.write_bytes(plistlib.dumps({"ProductVersion": "27.2.1", "ProductBuildVersion": "26B131"}))
        assert host()["support"] == "unverified"
        os_metadata.write_text("invalid plist")
        assert host()["support"] == "unverified" and host()["macos"] is None
        with patch("platform.system", return_value="Linux"):
            assert host()["support"] == "incompatible_platform"
    preflight = owner["PREFLIGHT"]["main"]
    with patch.dict(host.__globals__, {"MACOS_INFO": os_metadata, "FUSION_INFO": app_metadata}), patch(
            "platform.machine", return_value="arm64"), patch("platform.system", return_value="Darwin"), patch(
            "subprocess.run", return_value=SimpleNamespace(returncode=0)) as codesign:
        for version, build, hardware, signature_exit, expected_exit, expected_state in (
                ("15.7", "24G222", 21, 0, 0, "documented_family"),
                ("15.7", "24G222", 22, 0, 2, "incompatible"),
                ("27.2.1", "26B131", 21, 0, 3, "unverified"),
                ("15.7", "24G222", 21, 1, 3, "unverified")):
            os_metadata.write_bytes(plistlib.dumps({"ProductVersion": version, "ProductBuildVersion": build}))
            codesign.reset_mock()
            codesign.return_value.returncode = signature_exit
            stdout = io.StringIO()
            with redirect_stdout(stdout), patch.object(sys, "argv", [
                    "fusion-preflight.py", "--host-compatibility", "--virtual-hardware", str(hardware)]):
                assert preflight() == expected_exit
            result = json.loads(stdout.getvalue())
            assert result["state"] == expected_state
            assert result["guest_boot"] == "not_attempted" and result["launch_authorized"] is False
            assert result["exact_host_build_support_verified"] is False
            assert result["fusion_signature"] == ("unverified" if signature_exit else "verified")
            codesign.assert_called_once()
            assert codesign.call_args.args[0][:4] == ["/usr/bin/codesign", "--verify", "--strict", "-R"]
            assert codesign.call_args.args[0][-1] == str(app_metadata.parents[1])
    folder = mount / "Parallel Browser VMs"
    folder.mkdir()
    a = folder / "alpha.vmwarevm" / "alpha.vmx"
    b = folder / "beta.vmwarevm" / "beta.vmx"
    a.parent.mkdir()
    b.parent.mkdir()
    private_host_path = str(mount / "private-share")
    host_only = 'ethernet0.present = "TRUE"\nethernet0.connectionType = "hostonly"\n'
    a.write_text(host_only)
    def status():
        return owner["PREFLIGHT"]["staged_lanes"](mount, [a, b])
    with patch.object(Path, "is_mount", lambda path: path == mount), patch(
            "subprocess.run", side_effect=AssertionError("staging invoked a subprocess")):
        assert status()["workspaces"] == {"alpha": "staged", "beta": "missing"}
        b.hardlink_to(a)
        assert status()["workspaces"] == dict.fromkeys(("alpha", "beta"), "invalid_path")
        b.unlink()
        b.symlink_to(a)
        assert status()["workspaces"] == {"alpha": "staged", "beta": "invalid_path"}
        b.unlink()
        b.write_text(host_only + 'ethernet1.present = "TRUE"\nethernet1.connectionType = "bridged"\n'
                     + f'sharedFolder0.hostPath = "{private_host_path}"\nsharedFolder0.enabled = "TRUE"\n')
        assert status()["workspaces"] == dict.fromkeys(("alpha", "beta"), "staged")
        review = status()
        assert review["configuration_review"] == {
            "alpha": {"network": "host_only_declared", "shared_folders": "no_enabled_share_declared"},
            "beta": {"network": "other_network_declared", "shared_folders": "share_enabled_declared"},
        }
        assert private_host_path not in json.dumps(review)
        b.write_text(host_only + 'Ethernet0.connectionType = "bridged"\n')
        assert status()["configuration_review"]["beta"] == dict(network="unconfirmed", shared_folders="unconfirmed")
        b.write_text(host_only + f'Ethernet0.vnet = "vmnet3"\nsharedFolder0.hostPath = "{private_host_path}"\n')
        assert status()["configuration_review"]["beta"] == dict(network="unconfirmed", shared_folders="share_needs_review")
        assert owner["PREFLIGHT"]["staged_lanes"](mount, [a, a])["workspaces"] == dict.fromkeys(("alpha", "beta"), "aliased")
        assert owner["PREFLIGHT"]["staged_lanes"](mount, [a])["workspaces"] == {"alpha": "staged", "beta": "unconfigured"}
        b.unlink()
        handler = object.__new__(owner["Handler"])
        handler.path = "/status"
        handler.wfile = io.BytesIO()
        handler.send_response = handler.end_headers = lambda *_: None
        handler.send_header = lambda *_: None
        handler.server = SimpleNamespace(snapshot=status)
        handler.do_GET()
        paired = json.loads(handler.wfile.getvalue())
    with patch.object(Path, "is_mount", lambda path: path == mount), patch("subprocess.run") as query:
        status = owner["PREFLIGHT"]["staged_vmcli_status"]
        closed = {"power": "unavailable", "tools": "unavailable"}
        unconfigured = {"power": "unconfigured", "tools": "unconfigured"}
        query.side_effect = [SimpleNamespace(returncode=0),
                             SimpleNamespace(returncode=0, stdout='{"PowerState":"off","PowerState":"on"}')]
        assert status(mount, [a, b]) == {"alpha": closed, "beta": unconfigured}
        assert query.call_count == 2
        query.reset_mock()
        assert status(mount, [a, a]) == dict.fromkeys(("alpha", "beta"), unconfigured)
        query.assert_not_called()
        query.side_effect = [SimpleNamespace(returncode=1)]
        assert status(mount, [a]) == {"alpha": closed, "beta": unconfigured}
        assert query.call_count == 1
        for tools in ('{"running":1}', '{"running":false,"running":true}', '{"running":true}'):
            query.side_effect = [SimpleNamespace(returncode=0),
                                 SimpleNamespace(returncode=0, stdout='{"PowerState":"off"}'),
                                 SimpleNamespace(returncode=0, stdout=tools)]
            assert status(mount, [a])["alpha"] == {"power": "off", "tools": "unavailable"}
    startup = """
from pathlib import Path
from unittest.mock import patch
import json, runpy, sys
from types import SimpleNamespace

volume = Path(sys.argv[1])
vmx = sys.argv[2]
sample = 0
def run(args, **kwargs):
    global sample
    assert "--staging-vmcli-power" in sys.argv
    if args[0] == "/usr/bin/codesign":
        assert args[:4] == ["/usr/bin/codesign", "--verify", "--strict", "-R"]
        assert args[4].startswith("=anchor apple generic")
        sample += 1
        return SimpleNamespace(returncode=0)
    assert args[:2] == ["/Applications/VMware Fusion.app/Contents/Library/vmcli", vmx]
    assert args[4:] == ["--format", "json"]
    if args[2:4] == ["Power", "query"]:
        state = {1: "off", 2: "on"}.get(sample)
        return SimpleNamespace(returncode=0 if state else 255, stdout=json.dumps({"PowerState": state}))
    assert args[2:4] == ["Tools", "Query"] and sample in (1, 2)
    return SimpleNamespace(returncode=0, stdout=json.dumps({"running": sample == 2}))

sys.argv[1:] = ["--staging-only", *sys.argv[1:]]
with patch.object(Path, "is_mount", lambda path: path == volume), patch("subprocess.run", side_effect=run):
    runpy.run_path("fusion-owner.py", run_name="__main__")
"""
    command = [sys.executable, "-B", "-c", startup, str(mount), str(a)]
    def startup_view(*flags):
        with subprocess.Popen([*command, *flags], stdout=subprocess.PIPE, text=True) as process:
            try:
                assert select.select([process.stdout], [], [], 4)[0], "Alpha staging dashboard did not start"
                url = process.stdout.readline().strip()
                assert url.startswith("http://127.0.0.1:")
                with urlopen(url + "status", timeout=3) as response:
                    first = json.load(response)
                with urlopen(url + "status", timeout=3) as response:
                    assert json.load(response) == first
                refresh_url = url + "status?refresh-fusion-power=1"
                if not flags:
                    try:
                        urlopen(refresh_url, timeout=3)
                    except HTTPError as error:
                        assert error.code == 404
                    else:
                        raise AssertionError("Power refresh was enabled without opt-in")
                    return first
                with urlopen(refresh_url, timeout=3) as response:
                    refreshed = json.load(response)
                with urlopen(url + "status", timeout=3) as response:
                    assert json.load(response) == refreshed
                with urlopen(refresh_url, timeout=3) as response:
                    unavailable = json.load(response)
                return first, refreshed, unavailable
            finally:
                process.terminate()
                process.wait(timeout=3)
    alpha_only = startup_view()
    powered, refreshed, unavailable = startup_view("--staging-vmcli-power")
    assert str(a) not in json.dumps(alpha_only)
    assert str(a) not in json.dumps(powered)
    print(json.dumps({"paired": paired, "alpha_only": alpha_only, "review": review, "power": powered,
                      "refreshed": refreshed, "unavailable": unavailable}))
`]));
assert.equal(stagedStatus.guest_inventory_queried, false);
assert.equal(stagedStatus.launch_authorized, false);
assert.equal(stagedStatus.ready, false);
view.renderStatus(stagedStatus);
assert.match(elements.source.textContent, /Guest runtime has not been queried/);
assert.equal(cards[0].querySelector('[data-field="lifecycle"]').textContent, 'Selected configuration found in its own bundle');
assert.equal(cards[1].querySelector('[data-field="lifecycle"]').textContent, 'Selected configuration missing');
assert.ok(cards.every(card => card.buttons.every(button => button.disabled === true)));
console.log('PASS: real Fusion staging status distinguishes lanes and disables owner power controls');
assert.deepEqual(alphaStaging.workspaces, {alpha:'staged', beta:'unconfigured'});
assert.equal(alphaStaging.guest_inventory_queried, false);
assert.equal(alphaStaging.launch_authorized, false);
assert.equal(alphaStaging.ready, false);
view.renderStatus(alphaStaging);
assert.equal(cards[0].querySelector('[data-field="lifecycle"]').textContent, 'Selected configuration found in its own bundle');
assert.equal(cards[1].querySelector('[data-field="lifecycle"]').textContent, 'No configuration selected');
assert.match(cards[0].querySelector('[data-field="mode"]').textContent, /Host-only networking declared/);
assert.ok(cards.every(card => card.buttons.every(button => button.disabled === true)));
console.log('PASS: the Alpha-only staging entry point renders its selected VMX and leaves Beta unconfigured with power unavailable');
view.renderStatus(reviewStatus);
assert.match(cards[0].querySelector('[data-field="mode"]').textContent, /No enabled shared folder declared/);
assert.match(cards[1].querySelector('[data-field="mode"]').textContent, /NAT or bridged adapter declared.*Shared folder declared enabled/);
assert.ok(cards.every(card => card.buttons.every(button => button.disabled === true)));
console.log('PASS: staging renders each VMX review separately and withholds power without exposing host paths');
view.renderStatus({...alphaStaging, fusion_registration_at_startup: {
  alpha: 'registered_powered_off', beta: 'unconfigured',
}});
assert.match(cards[0].querySelector('[data-field="lifecycle"]').textContent, /At viewer startup: Registered and powered off/);
assert.equal(cards[0].querySelector('[data-field="display"]').textContent, 'Unverified');
assert.equal(cards[1].querySelector('[data-field="lifecycle"]').textContent, 'No configuration selected');
assert.ok(cards.every(card => card.buttons.every(button => button.disabled === true)));
console.log('PASS: the staging viewer shows startup registration and leaves display and power unavailable');
assert.deepEqual(powerStatus.fusion_vmcli_power_at_startup, {alpha: 'off', beta: 'unconfigured'});
assert.deepEqual(powerStatus.fusion_vmcli_tools, {alpha: 'not_running', beta: 'unconfigured'});
assert.equal(powerStatus.ready, false);
assert.equal(powerStatus.launch_authorized, false);
view.renderStatus(powerStatus);
assert.match(cards[0].querySelector('[data-field="lifecycle"]').textContent, /At viewer startup: Powered off. VMware Tools not running/);
assert.match(elements.source.textContent, /Guest boot and saved state are unverified/);
assert.equal(elements['fusion-host-preflight'].hidden, false);
for (const [support, expected] of [
  ['unverified', /support .* unverified/],
  ['incompatible_platform', /Incompatible host platform/],
  ['documented_family', /Verify the exact builds and guest hardware/],
]) {
  view.renderStatus({...powerStatus, host_preflight: {support, macos: '27.2.1', macos_build: '26B131',
    fusion: '26.0.1', fusion_build: '25689522', architecture: 'arm64'}});
  assert.match(elements['fusion-host-versions'].textContent, /macOS 27\.2\.1 26B131.*Fusion 26\.0\.1 25689522/);
  assert.match(elements['fusion-host-support'].textContent, expected);
  assert.match(cards[0].querySelector('[data-field="lifecycle"]').textContent, /Powered off/);
  assert.ok(cards.every(card => card.buttons.every(button => button.disabled === true)));
}
console.log('PASS: staging presents host support independently from guest power and leaves launch disabled');
assert.ok(cards.every(card => card.buttons.every(button => button.disabled === true)));
const refreshButton = elements['refresh-fusion-power'];
assert.equal(refreshButton.hidden, false);
const fixtureFetch = view.fetch;
for (const [status, expected, tools, label] of [
  [refreshed, 'on', 'running', /Last manual power check: Powered on. VMware Tools running/],
  [unavailable, 'unavailable', 'unavailable', /Last manual power check: Fusion power state unavailable. VMware Tools state unavailable/],
]) {
  assert.deepEqual(status.fusion_vmcli_power_after_refresh, {alpha: expected, beta: 'unconfigured'});
  assert.deepEqual(status.fusion_vmcli_tools, {alpha: tools, beta: 'unconfigured'});
  assert.equal(status.ready, false);
  assert.equal(status.launch_authorized, false);
  view.fetch = async path => {
    assert.equal(path, '/status?refresh-fusion-power=1');
    return {ok: true, json: async () => status};
  };
  await refreshButton.click();
  assert.match(cards[0].querySelector('[data-field="lifecycle"]').textContent, label);
  assert.match(elements.source.textContent, /Guest boot and saved state are unverified/);
  assert.equal(cards[0].querySelector('[data-field="pairing"]').textContent, 'Unverified');
  assert.equal(cards[1].querySelector('[data-field="lifecycle"]').textContent, 'No configuration selected');
  assert.ok(cards.every(card => card.buttons.every(button => button.disabled === true)));
}
view.fetch = fixtureFetch;
view.renderStatus(alphaStaging);
assert.equal(refreshButton.hidden, true);
console.log('PASS: signed Fusion refresh displays power and Tools separately from boot, saved state and pairing');

const peerProgram = String.raw`
import json, runpy, sys
identity = {"workspace": sys.argv[1], "session_id": sys.argv[2]}
clock_sample = runpy.run_path("gui-guest.py")["fixture_clock_sample"]
for line in sys.stdin:
    request = json.loads(line)
    assert request["name"] == "fixture_clock"
    reply = clock_sample(identity, request["challenge"])
    reply["guest_ns"] = str(int(reply["guest_ns"]) + int(sys.argv[3]))
    print(json.dumps(reply), flush=True)
`;
const reference = 'a'.repeat(32);
async function collectClock(workspace, bias) {
  const startup = {workspace, session_id: 'fixture-' + workspace};
  const child = spawn('python3', ['-B', '-u', '-c', peerProgram, workspace, startup.session_id, String(bias)],
                      {stdio: ['pipe', 'pipe', 'inherit']});
  const exited = once(child, 'close');
  const lines = createInterface({input:child.stdout})[Symbol.asyncIterator]();
  async function exchange(action) {
    child.stdin.write(JSON.stringify(action) + '\n');
    const line = await lines.next();
    assert.equal(line.done, false);
    return JSON.parse(line.value);
  }
  try {
    const before = await captureGuestClock(exchange, startup, reference);
    const probe = await exchange({name:'fixture_clock', challenge:'b'.repeat(32)});
    const replied = await exchange({name:'fixture_clock', challenge:'c'.repeat(32)});
    const saved = await exchange({name:'fixture_clock', challenge:'d'.repeat(32)});
    const after = await captureGuestClock(exchange, startup, reference);
    await assert.rejects(
      captureGuestClock(async action => ({...await exchange(action), session_id:'wrong-session'}), startup, reference),
      /assigned fixture session/,
    );
    await assert.rejects(captureGuestClock(async () => before, startup, reference), /assigned fixture session/);
    return {startup, before, after, during:probe.guest_ns, replied:replied.guest_ns,
            saved:saved.guest_ns, reference, bias};
  } finally {
    child.stdin.end();
    const [code] = await exited;
    assert.equal(code, 0);
  }
}
const clockSamples = await Promise.all([collectClock('mixed-a', 700_000_000), collectClock('mixed-b', 2_700_000_000)]);
execFileSync('python3', ['-B', '-c', String.raw`
from copy import deepcopy
import json, runpy, sys
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
runner = runpy.run_path("gui-codex-smoke.py")
check = runner["mixed_clock_samples"]
assert runner["reference_time"](1_000_001, (-2, 2)) == (1, 1)
rows = json.load(sys.stdin)
for index, row in enumerate(rows):
    startup = row["startup"]
    workspace = startup["workspace"]
    before, after, reference = row["before"], row["after"], row["reference"]
    start = {"api_write_capture": {"started_ns":int(row["during"])}}
    end = {"api_readback_capture": {"observed_ns":int(row["during"])}}
    evidence = check(workspace, startup, before, after, start, end, reference)
    assert evidence and all(lo <= -row["bias"] <= hi for lo, hi in evidence["host_offset_at_samples_ns"])
    assert check(workspace, startup, before, after, start, end, "replacement-reference") is None
    assert check(workspace, startup, before, rows[1 - index]["after"], start, end, reference) is None
    assert check(workspace, startup, before, before, start, end, reference) is None
    end["api_readback_capture"]["observed_ns"] = int(after["guest_ns"])
    assert check(workspace, startup, before, after, start, end, reference) is None

summary = {"runs": []}
for row in rows:
    workspace = row["startup"]["workspace"]
    common = {"workspace": workspace, "clock": "guest_monotonic"}
    summary["runs"].append({
        "workspace":workspace, "fixture_startup":row["startup"], "verified":True,
        "fixture_clock_samples":{key:row[key] for key in ("before","after","reference")},
        "fixture_api":{"gui_allowed":True, "saved_before_gui":False, "save_status":405,
                       "api_write_capture":dict(common, started_ns=int(row["during"]), observed_ns=int(row["replied"]))},
        "fixture_readback_capture":dict(common, started_ns=int(row["saved"]), observed_ns=int(row["saved"])),
    })
with TemporaryDirectory() as temporary:
    path = Path(temporary) / "summary.json"
    def review(bundle, *allowances):
        path.write_text(json.dumps(bundle))
        return subprocess.run([sys.executable, "-B", "gui-codex-smoke.py", "--review-mixed-clocks",
                                str(path), *allowances], capture_output=True, text=True, timeout=5)
    result = review(summary, "100000", "100000")
    assert not result.returncode, result.stderr
    bounds = json.loads(result.stdout)
    assert not bounds["live_acceptance_verified"]
    for row in rows:
        lane = bounds["workspaces"][row["startup"]["workspace"]]
        for stamp, key, observation in (("api", "started_at_ms", "during"),
                                        ("api", "observed_at_ms", "replied"),
                                        ("api_readback", "observed_at_ms", "saved")):
            centre = lane[stamp][key] * 1_000_000
            error = lane[stamp]["clock_error_ms"] * 1_000_000
            assert centre - error <= int(row[observation]) - row["bias"] <= centre + error
    assert review(summary, "0", "100000").returncode == 1
    crossed = deepcopy(summary)
    crossed["runs"][1]["fixture_clock_samples"]["reference"] = "other-host"
    assert "same host clock" in review(crossed, "100000", "100000").stderr
    inconsistent = deepcopy(summary)
    marks = inconsistent["runs"][0]["fixture_clock_samples"]
    shifted = int(marks["after"]["guest_ns"]) + int(marks["before"]["host_after_ns"]) - int(marks["before"]["guest_ns"]) + 10_000_000
    marks["after"].update(host_before_ns=str(shifted), host_after_ns=str(shifted + 10_000))
    failed = review(inconsistent, "100000", "100000")
    assert failed.returncode == 1 and "disagree with the measured allowance" in failed.stderr
`], {input:JSON.stringify(clockSamples)});
console.log('PASS: two local private pipes bracketed clock offsets; crossed sessions, replays and stale samples were rejected');
console.log('PASS: offline clock review projected conservative API stamps and refused invalid allowances and incompatible brackets');
view.renderStatus({readiness:{provenance:'mixed_browser_component',
  browser_component:{both_held_inputs_overlap:true, overlap_lower_bound_us:{pointer:127_746, keyboard:149_646}},
  checks_passed:false, live_acceptance_verified:false}});
assert.match(elements['acceptance-summary'].textContent, /Live acceptance unverified/);
assert.match(elements['acceptance-summary'].textContent, /Pointer overlap at least 127\.746 ms\. Key overlap at least 149\.646 ms/);
view.renderStatus({readiness:{provenance:'mixed_browser_component',
  browser_component:{both_held_inputs_overlap:false, overlap_lower_bound_us:{pointer:127_746, keyboard:-300}}}});
assert.doesNotMatch(elements['acceptance-summary'].textContent, /Pointer overlap at least/);
view.renderStatus({readiness:{provenance:'paired_browser_input_capture', live_acceptance_verified:false}});
assert.match(elements['acceptance-summary'].textContent, /Paired browser input records saved. Clock review pending/);
assert.match(elements['acceptance-summary'].textContent, /Live acceptance unverified/);
view.renderStatus({readiness:{provenance:'paired_browser_input_review', live_acceptance_verified:false,
  browser_component:{both_held_inputs_overlap:false, overlap_lower_bound_us:{pointer:127_746, keyboard:-300}}}});
assert.match(elements['acceptance-summary'].textContent, /Pointer overlap at least 127\.746 ms\. Key overlap unconfirmed/);
assert.match(elements['acceptance-summary'].textContent, /Live acceptance unverified/);
console.log('PASS: owner viewer shows calibrated bounds only for a paired browser component pass');
view.renderStatus({source:'guest_status', workspaces:{alpha:'verified', beta:'denied'},
  fixture_status:{alpha:{readback_verified:true}, beta:{readback_verified:true}}});
assert.match(elements.source.textContent, /Private guest status check/);
assert.match(cards[0].querySelector('[data-field="lifecycle"]').textContent, /TLS and assigned guest identity confirmed/);
assert.match(cards[1].querySelector('[data-field="lifecycle"]').textContent, /denied/);
assert.match(cards[0].querySelector('[data-field="receipt"]').textContent, /Exact owned fixture API readback confirmed/);
assert.doesNotMatch(cards[1].querySelector('[data-field="receipt"]').textContent, /confirmed/);
assert.ok(cards.every(card => card.buttons.every(button => button.disabled === true)));
console.log('PASS: authenticated transport status renders independently and disables both lanes’ power controls');
const expiryCallbacks = [];
view.setTimeout = callback => expiryCallbacks.push(callback);
const ownedPreview = {provenance:'owned_fixture_preview', png_base64:'AA==', expires_at_ms:Date.now()+1000};
view.renderStatus({source:'guest_status', workspaces:{alpha:'verified', beta:'verified'},
  previews:{alpha:ownedPreview, beta:{...ownedPreview, expires_at_ms:Date.now()-1}}});
assert.equal(cards[0].querySelector('[data-frame-status]').textContent, 'Owned guest fixture preview');
assert.equal(cards[1].querySelector('[data-frame-status]').textContent, 'Display unavailable');
assert.ok(cards.every(card => card.buttons.every(button => button.disabled === true)));
const displayed = cards[0].querySelector('[data-frame]');
displayed.removeAttribute = attribute => { delete displayed[attribute]; };
assert.equal(expiryCallbacks.length, 1);
expiryCallbacks[0]();
assert.equal(displayed.hidden, true);
assert.equal(cards[0].querySelector('[data-frame-status]').textContent, 'Fixture frame stale');
console.log('PASS: one expired preview leaves its companion visible and both lanes read-only');

const pairingSnapshots = JSON.parse(execFileSync('python3', ['-B', '-c', String.raw`
import contextlib, json, runpy, subprocess, sys, tempfile, urllib.request
from pathlib import Path

pairing = runpy.run_path("workspace-pairing.py")
fixture_provider = """
import http.client, json, runpy
from pathlib import Path

class FixtureGuest:
    status = 200
    def __init__(self, address, port, **_):
        self.slot = {"192.168.58.11": "alpha", "192.168.58.12": "beta"}[address]
    def request(self, method, path, **_):
        assert method == "GET" and path == "/v1/fixture/capabilities"
    def getresponse(self):
        return self
    def getheader(self, name):
        assert name == "Content-Type"
        return "application/json"
    def read(self, _):
        slot = self.slot
        endpoint = "crossed" if Path("unavailable-" + slot).exists() else "endpoint-"+slot
        return json.dumps(dict(workspace=slot, inventory_id="vm-"+slot, endpoint_id=endpoint)).encode()
    def close(self):
        pass

http.client.HTTPSConnection = FixtureGuest
runpy.run_path(OWNER_PATH, run_name="__main__")
"""
owner_path = str(Path("fusion-owner.py").resolve())
with tempfile.TemporaryDirectory(prefix="saved-pairing-status-") as temporary:
    root = Path(temporary)
    db = root / "pairing.sqlite"
    ca = root / "ca.pem"
    subprocess.run(["openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048",
                    "-subj", "/CN=owned pairing fixture", "-days", "1",
                    "-keyout", str(root / "ca.key"), "-out", str(ca)],
                   check=True, capture_output=True, timeout=5)
    config = root / "guest-status.json"
    routes = [
        dict(workspace=slot, inventory_id="vm-"+slot, endpoint_id="endpoint-"+slot,
             address=f"192.168.58.{i}", port=8443, ca_file=str(ca),
             codex_authority="private-provider", codex_thread_id="private-chat-"+slot)
        for i, slot in enumerate(("alpha", "beta"), 11)
    ]
    config.write_text(json.dumps(routes))
    command = [sys.executable, "-B", "-c", "OWNER_PATH = " + repr(owner_path) + fixture_provider,
               "--guest-status-config", str(config), "--guest-pairing-db", str(db)]
    with contextlib.closing(pairing["Registry"](db)) as registry:
        def save(slot, *, chat=None, endpoint=None, redeem=True):
            identity = pairing["Identity"]("codex", "private-provider", chat or "private-chat-"+slot)
            code = registry.issue(identity, slot, "vm-"+slot, endpoint=endpoint or "endpoint-"+slot)
            if redeem:
                registry.redeem(code, identity, slot, "vm-"+slot)

        save("alpha")
        save("beta")

        @contextlib.contextmanager
        def viewer():
            with subprocess.Popen(command, cwd=root, stdout=subprocess.PIPE, text=True) as process:
                try:
                    address = process.stdout.readline().strip()
                    assert address.startswith("http://127.0.0.1:"), address
                    def status():
                        before = db.read_bytes() if db.is_file() else None
                        with urllib.request.urlopen(address + "status", timeout=3) as response:
                            body = response.read().decode()
                        after = db.read_bytes() if db.is_file() else None
                        assert before == after
                        assert all(value not in body for value in ("private-chat", "private-provider", "endpoint-alpha", "192.168.58"))
                        result = json.loads(body)
                        assert all(result[key] is False for key in (
                            "provider_binding_verified", "launch_authorized", "input_endpoint_verified", "ready"))
                        return result
                    yield status
                finally:
                    process.terminate()
                    process.wait(timeout=5)

        snapshots = {}
        config.write_text(json.dumps(routes[:1]))
        with viewer() as read:
            snapshots["single"] = read()
        config.write_text(json.dumps(routes))
        with viewer() as read:
            snapshots["initial"] = read()
        with viewer() as read:
            snapshots["reopened"] = read()
            registry.revoke("alpha")
            snapshots["revoked"] = read()
            save("alpha", endpoint="old-endpoint")
            assert read()["saved_pairings"] == snapshots["revoked"]["saved_pairings"]
            registry.revoke("alpha")
            save("alpha", chat="other-chat")
            assert read()["saved_pairings"] == snapshots["revoked"]["saved_pairings"]
            registry.revoke("alpha")
            save("alpha", redeem=False)
            assert read()["saved_pairings"] == snapshots["revoked"]["saved_pairings"]
            registry.revoke("alpha")
            save("alpha")
            (root / "unavailable-beta").touch()
            snapshots["outage"] = read()
            (root / "unavailable-beta").unlink()
            db.rename(root / "detached.sqlite")
            snapshots["missing"] = read()
            assert not db.exists()
        routes[1]["codex_thread_id"] = routes[0]["codex_thread_id"]
        config.write_text(json.dumps(routes))
        duplicate = subprocess.run(command, cwd=root, capture_output=True, text=True, timeout=5)
        assert duplicate.returncode == 2 and "Select two different Codex chats" in duplicate.stderr
    print(json.dumps(snapshots))
`], {timeout:15000}));
assert.deepEqual(pairingSnapshots.initial.saved_pairings, {alpha:'matched', beta:'matched'});
assert.deepEqual(pairingSnapshots.reopened.saved_pairings, pairingSnapshots.initial.saved_pairings);
assert.deepEqual(pairingSnapshots.revoked.saved_pairings, {alpha:'missing_or_mismatched', beta:'matched'});
assert.deepEqual(pairingSnapshots.outage.saved_pairings, {alpha:'matched', beta:'guest_unverified'});
assert.deepEqual(pairingSnapshots.missing.saved_pairings, {alpha:'registry_unavailable', beta:'registry_unavailable'});
const pairingText = index => cards[index].querySelector('[data-field="pairing"]').textContent;
view.renderStatus(pairingSnapshots.reopened);
assert.match(pairingText(0), /Saved chat and guest route match\. Live Codex caller unverified/);
assert.equal(pairingText(1), pairingText(0));
assert.ok(cards.every(card => card.buttons.every(button => button.disabled === true)));
view.renderStatus(pairingSnapshots.revoked);
assert.match(pairingText(0), /missing, revoked, or mismatched/);
assert.match(pairingText(1), /Saved chat and guest route match/);
view.renderStatus(pairingSnapshots.outage);
assert.match(pairingText(0), /Saved chat and guest route match/);
assert.match(pairingText(1), /Waiting for assigned guest verification/);
view.renderStatus(pairingSnapshots.missing);
assert.equal(pairingText(0), 'Saved pairing database unavailable');
assert.equal(pairingText(1), pairingText(0));
console.log('PASS: the reopened owner dashboard compared both saved routes, rejected crossed and revoked rows, and exposed no IDs or live authority');
expiryCallbacks.length = 0;
const verifiedRead = {expires_at_ms:Date.now()+5000};
view.renderStatus({...pairingSnapshots.reopened, recent_provider_reads:{
  alpha:verifiedRead, beta:{expires_at_ms:Date.now()-1},
}});
assert.equal(pairingText(0), 'Recent paired Codex read verified');
assert.match(pairingText(1), /Live Codex caller unverified/);
assert.equal(expiryCallbacks.length, 1);
expiryCallbacks[0]();
assert.match(pairingText(0), /Live Codex caller unverified/);
view.renderStatus({...pairingSnapshots.revoked, recent_provider_reads:{alpha:verifiedRead, beta:verifiedRead}});
assert.match(pairingText(0), /revoked/);
assert.equal(pairingText(1), 'Recent paired Codex read verified');
assert.ok(cards.every(card => card.buttons.every(button => button.disabled === true)));
console.log('PASS: the owner viewer shows fresh read evidence per lane, expires it, and never enables guest controls');
assert.deepEqual(pairingSnapshots.single.workspaces, {alpha:'verified', beta:'unconfigured'});
view.renderStatus(pairingSnapshots.single);
assert.match(pairingText(0), /Saved chat and guest route match/);
assert.equal(pairingText(1), 'No guest route to pair');
assert.equal(cards[1].querySelector('[data-field="lifecycle"]').textContent, 'Guest endpoint has not been assigned');
assert.ok(cards.every(card => card.buttons.every(button => button.disabled === true)));
expiryCallbacks.length = 0;
const expiry = Date.now() + 5000;
const attempts = {alpha:{state:'gui_only', expires_at_ms:expiry}, beta:{state:'saved', expires_at_ms:expiry}};
view.renderStatus({...pairingSnapshots.reopened, recent_api_attempts:attempts});
const modeText = index => cards[index].querySelector('[data-field="mode"]').textContent;
assert.match(modeText(0), /declined the write\. Blank result verified/);
assert.match(modeText(1), /Exact saved result verified/);
assert.equal(expiryCallbacks.length, 2);
expiryCallbacks[0]();
assert.equal(modeText(0), 'Read-only guest status');
assert.match(modeText(1), /Exact saved result verified/);
view.renderStatus({...pairingSnapshots.revoked, recent_api_attempts:attempts});
assert.equal(modeText(0), 'Read-only guest status');
assert.ok(cards.every(card => card.buttons.every(button => button.disabled === true)));
console.log('PASS: the viewer displays exact API results independently without granting input access');
view.renderStatus({...pairingSnapshots.reopened, recent_api_attempts:{
  alpha:{state:'gui_unconfirmed', expires_at_ms:expiry, guest_input_holds:{pointer:1, keyboard:8}},
  beta:{state:'gui_saved', expires_at_ms:expiry, guest_input_holds:{pointer:1, keyboard:9}, guest_browser_clock_sampled:true},
}});
assert.match(modeText(0), /Saved result unconfirmed/);
assert.match(modeText(1), /Exact saved result verified/);
assert.doesNotMatch(modeText(0), /pointer and key records/);
assert.match(modeText(1), /Guest pointer and key records and clock samples collected/);
assert.doesNotMatch(modeText(1), /overlap/);
assert.ok(cards.every(card => card.buttons.every(button => button.disabled === true)));
console.log('PASS: the owner viewer distinguishes exact guest-input readback from an unconfirmed attempt');
