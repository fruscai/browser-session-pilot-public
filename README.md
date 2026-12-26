# Chromium workspace MCP pilot

This prototype gives each MCP client a separate headless Chrome workspace. [Run the smoke test](#run-the-smoke-test) with synthetic data before trying a desktop integration. The test covers browser isolation only.

This pilot gives a Codex MCP client a dedicated local headless Chrome process. It exposes four tools for a synthetic form: open, fill, submit, and read. The form and result are served inside Playwright at a fixed loopback URL. No HTTP port is opened. The tools accept no destination URL, browser selector, shell command, or credentials.

Each MCP server process owns one disposable Chrome workspace. The launcher assigns the workspace name. Start a separate server process for each client that needs isolation, and keep a distinct chat-to-workspace mapping in the controller. The workspace label is metadata. The process and its private Playwright handles provide the routing boundary. This pilot does not implement a shared multi-chat broker, persistent browser profiles, or an app dashboard.

## Project at a glance

- **What we are building:** one workspace per workflow, with a stable agent-thread binding. API, CLI, and GUI actions should use the same workspace identity. Codex is the first adapter.
- **What the pilot verifies:** isolated synthetic browser state and graphical input routed through a custom MCP bridge. The project does not yet prove that existing Desktop chats can drive those workspaces concurrently while a person uses the host.
- **Start here:** run the relevant smoke test below, inspect its exact readback, and use the native acceptance instructions only when the needed targets are available. Do not use personal accounts or live websites to validate fixtures.
- **Review and handoff:** keep the brief and routing notes separate from the raw work log. Commit only reviewed code, documentation, and sanitized test fixtures. Record what actually passed and which approval or capability is missing before handing off.

## Run the smoke test

Use Node.js with built-in SQLite support and an installed Google Chrome. This was tested with Node 26. From this directory:

```sh
npm ci --ignore-scripts
node mcp-smoke.mjs
```

The test starts two MCP clients and two separate browser workers. It checks tool discovery, form input and submit readback, independent workspace cookies and values, rejection of a caller-supplied workspace selector, and exit of both MCP subprocesses. The earlier `node pilot.mjs` test uses a real loopback listener and a server-side barrier to verify that two browser requests overlap.

## Connect a Codex CLI session

Use one invocation-scoped configuration per workspace. Substitute the absolute project path for the example, and use the absolute path to Node if it is not on Codex's PATH.

```sh
codex exec --ephemeral --skip-git-repo-check --approve-for-me --json \
  -c 'mcp_servers.chromium_workspace.command="node"' \
  -c 'mcp_servers.chromium_workspace.args=["/absolute/project/path/browser-mcp.mjs","alpha"]' \
  -c 'mcp_servers.chromium_workspace.required=true' \
  'Use the chromium_workspace MCP tools to open the fixture, fill it with alpha marker, submit it, and read the result.'
```

Use Codex's supported approval flow. The example opts in to the built-in approval reviewer for this run. If your environment lacks that mode, use an approval-capable Codex client. A second isolated session uses separate server arguments. The CLI test and this configuration do not attach Codex's native browser or register a server globally. See [Codex MCP configuration](https://learn.chatgpt.com/docs/extend/mcp?surface=cli).

## Shared data and Dot

The optional third argument to `browser-mcp.mjs` is a launcher-provisioned SQLite database path. Workers can read the same job instructions through `read_shared_job`. Each worker records progress under its launcher-assigned workspace name. The status command opens the database read-only for Dot:

```sh
node shared-job.mjs /absolute/path/to/jobs.db
```

The smoke test creates and removes a temporary database. It prepares both forms, then sends both MCP submit calls concurrently. Each Chrome process clicks its own Submit button. The fixture records each arriving browser request and holds its response until the other workspace's request is recorded. Both requests reached and passed this barrier, and both results were recorded under the correct workspace. The status command was exercised by the smoke harness. A live Dot connection was not exercised.

The database is a local fixture with trusted launchers and workers. It supplies shared job data and does not store browser cookies. For separate machines or Linux containers, an authenticated service can expose the same job and status contract while each worker keeps its desktop and browser private. Direct file sharing is not an isolation boundary for untrusted workers.

## Graphical desktop acceptance

The acceptance test needs two independent graphical desktops with visible cursors. Each must receive coordinate-based pointer movement and clicks, type into its own fixture, and return the correct result. Input activity must overlap. Each capture must show its display's cursor and result, and the recorded events must exclude the other display's input. Mac pointer and foreground-app samples are read-only. Native Codex acceptance also requires the actions to run through the Codex Desktop computer-use entry point the operator uses.

`graphical-smoke.py` and `x11-fixture.m` implement a custom-driver test using two authenticated, local-only Xvfb displays and native X11 forms. The driver uses XTEST coordinates and real X11 key events. The capture composites each display's XFixes cursor image onto its framebuffer. The test records the overlap of both typing command intervals, checks exact key and submit readback per display, and writes two PNGs and a JSON summary. This would exercise graphical input isolation. It does not provision VMs, run a browser in either display, or attach native Codex Computer Use.

On November 25, 2026, the fixture driver linked after matching the installed XQuartz libraries' x86_64 architecture. Xvfb then refused to start because `/tmp/.X11-unix` was missing and this build requires it to be owned by root. The narrowly scoped administrator attempt returned `sudo: a password is required` before making any changes. No display started and no screenshots, input events, or Mac foreground samples were collected. Once the standard XQuartz prerequisite is available, run `python3 graphical-smoke.py NEW_OUTPUT_DIRECTORY`.

The Codex app lists a runnable Default Cloud environment configuration. That listing does not identify a running desktop, and this local chat has no provisioned Cloud desktop target. A separate supported graphical route is the Desktop pane of a Codex Cloud task with Computer Use enabled. Running two such tasks was outside this test's existing-chat scope. The native desktop tool also has no documented arbitrary Xvfb display target. Native Codex GUI concurrency and Dot monitoring remain unverified. [Codex Cloud desktop controls](https://learn.chatgpt.com/docs/browser)

The follow-up verified that the XQuartz prerequisite is still absent. The environment has a DISPLAY value resolving to a socket, but that socket was not established as a test-owned target. It was left unopened. Xephyr is installed, but it needs an existing graphical parent. No test-owned parent, existing UTM guest in the checked directories, or local Linux container runtime was identified. The Cloud inventory again showed a saved runnable Default environment configuration. This chat has no provisioned Cloud desktop or Cloud desktop status tool. No display was opened, and no input or screenshots were collected.

The minimum native Codex test requires two separately provisioned tasks with the Desktop pane and Computer Use enabled, or two already connected and authorized supported desktop targets. Verify they address distinct desktops before launching the same owned fixture in both. Run coordinate input concurrently, retain separate screenshots and readback, and verify host input remains independent. A successful X11 harness run would establish custom graphical input isolation only.

## Linux desktop launcher

`linux-desktops.py` launches two to eight Xvfb displays, each with Openbox, separate X authentication, and TCP listening disabled. `desktop-vm.sh` forwards the script into a dedicated Ubuntu guest over Lima's shell connection. The Mac needs no XQuartz socket, administrator access, or open viewer. The supplied Lima configuration uses the macOS Virtualization framework without host directory mounts.

With [Lima](https://lima-vm.io/docs/installation/) 2.3.0 available, use a short, dedicated state directory and an absolute path to the executable. The first start downloads Ubuntu and provisions the desktop packages inside the guest.

```sh
export LIMACTL=/absolute/path/to/limactl
export LIMA_HOME="$(mktemp -d /private/tmp/desktop-pilot.XXXXXX)"
sh desktop-vm.sh start
sh desktop-vm.sh smoke --count 2
sh desktop-vm.sh run --count 2
# From another terminal using the same LIMA_HOME and LIMACTL:
sh desktop-vm.sh stop
```

`run` prints the display address and authentication file path for each workspace. Use those values only inside the guest. Launchers should assign the correct pair to each worker. The displays run under one guest user, so this is separate input routing and graphical state for trusted workers. Use separate OS security boundaries before giving mutually untrusted workers access.

On November 25, 2026, the smoke test passed on Ubuntu 24.04 ARM64 using Lima's VZ driver. Two xterm fixtures on `:90` and `:91` received coordinate clicks and distinct keyboard markers. The driver typing intervals overlapped by 433.35 ms. Each display rejected the other display's X authority, and both readbacks matched. No Mac viewer was opened. This test used a custom X11 driver within one Linux VM. Native Codex Computer Use, shared job store integration for this launcher, and a viewer remain untested.

### Native binding and observer status

The current local Codex Desktop session exposes the Mac app target, the in-app browser, and MCP Apps. Its documented native selector accepts a local app or a window on an already connected Linux desktop. The selector has no VM, SSH, or X11 display address for registering two guest displays. The two Lima displays therefore remain custom-driver targets. A supported native test needs two already connected and authorized graphical desktops, or two provisioned Codex Cloud tasks confirmed to expose distinct Desktop targets with Computer Use enabled. Provisioning and moving existing chats were outside this check. [Codex Computer Use](https://learn.chatgpt.com/docs/computer-use) · [Cloud Desktop controls](https://learn.chatgpt.com/docs/browser#use-the-cloud-browser-or-computer)

The smoke command emits timestamped JSON Lines. Use `--observe-seconds 20` to keep the verified displays alive for a bounded observation window. The status includes workspace labels, ready/typing/verified transitions, the final overlap duration, and whether cross-display authentication was rejected. The output omits credentials, authority paths, typed values, screenshots, and app data.

The November 25 observer run recorded 425.04 ms of typing overlap and a 20.00-second observation window. Both displays returned correct input and rejected the other display's cookie. The feed was read while the displays remained live, then the pilot VM shut down. The current session exposed no Dot observer endpoint, so Dot's receipt was not verified. [Sanitized run evidence](gui-status.jsonl)

### Independent input checks

The browser smoke test does not prove that two native desktop sessions have independent pointer and keyboard input. Use two authorized disposable targets for this separate check.

On each authorized target, use its shell only to start the owned fixture. Give the first target slot `a` and the second slot `b`. Use the installed browser and native Computer Use for all navigation, clicks, and input.

```sh
slot=a
evidence_dir="$(mktemp -d)"
python3 social-fixture.py "profile-typing-$slot" "$evidence_dir/proof" &
fixture_pid=$!
```

Once `$evidence_dir/proof.port` exists, pass its `http://127.0.0.1:PORT/` URL to native Computer Use. Start both native tasks together. On both targets, open Experience, replace the whole description, save, and reopen. Slot A enters `Amber records remain in the quiet archive.` Slot B enters `Indigo lanterns illuminate the winter gallery.` Keep target identifiers, native tool-call receipts, the screenshot, `proof`, and `proof.inputs` for each slot. After collecting evidence, stop only its fixture with `kill "$fixture_pid"`.

Fixture logs verify independent exact text. Run `python3 native-evidence.py SLOT_A_EVIDENCE SLOT_B_EVIDENCE` for offline verification. For cross-machine overlap, provide `--clock-error-ms` only when an independent clock check bounds each target's UTC error during the test. The verifier reports a conservative overlap for browser input receipt times after subtracting the two error allowances. Without that bound, the actual overlap remains unverified even if the two wall-clock intervals intersect. A bulk paste will not pass the keystroke-by-keystroke evidence check. Dot's observation requires a separate receipt from Dot.

### Braiin read-only fixture status

Run `python3 braiin-workspace-status.py < gui-status.jsonl` to replay the owned custom Linux GUI fixture into a sanitized two-workspace snapshot. The snapshot carries per-workspace identity, job state and verification plus run-wide overlap and isolation evidence. Input owner is unknown in historical replay and appears as null. This interface provides no control. The fixture replay makes no claim about native Codex, live Dot observation, or Braiin GUI attachment.

### Five-minute component self-test

1. From the pilot root run `python3 braiin-status-self-test.py`. Expected and verified offline: `PASS: 9 replay checkpoints, no early run evidence, ownership unknown throughout`. At every checkpoint, the adapter names both workspaces separately and exposes no input owner or native capability. The replay is historical even when its final evidence is present.
2. Run `python3 braiin-workspace-status.py < gui-status.jsonl` to inspect the final read-only output. Expect two verified fixture rows and a reported 425.04 ms overlap from the saved custom Linux GUI run.
3. If the pinned Node dependencies are already installed and Chromium is available, run `node mcp-smoke.mjs` for the synthetic two-browser component. Expect independent form values and cookies, blocked foreign routing, two overlapping loopback requests and worker cleanup. This is the existing headless MCP fixture. Its live run was not repeated during this prep pass.

The native paired test still requires two separate authorized native desktop attachments. The Braiin GUI and live Dot intake require their own verification.

### Session loss checkpoint

Use the existing stdio SDK client pattern in `mcp-smoke.mjs` with the existing `browser-mcp.mjs` entry point and no shared database. Connect `alpha-first` and `beta-stable`, close the first client and check its transport PID is null, then connect `alpha-recovered`. Expect a rejected `fill_fixture` on the closed client, and an input-schema error for `fill_fixture({value: "stale action", workspace: "alpha-first"})` on the replacement. The replacement and Beta must have different live transport PIDs and both list `fill_fixture`. Close all clients and check their transport PIDs are null. Verified: `PASS: old transport rejects requests, replacement rejects old workspace selector, separate transports close cleanly`.

Full fixture recovery would fill both forms before closing Alpha, then require an empty replacement form and exact separate `new alpha` and `retained beta` submitted results. That attempt stopped at the existing headless Chrome launch with SIGABRT inside the managed shell. Separate live browser state and cookie persistence across this recovery remain unverified. Resume at the first `open_fixture` in an existing approved shell that can launch the sandboxed headless browser. Native desktop input remains a separate capability gate.

### Offscreen runner preflight

Preparation verified that Node resolves `playwright-core` and the MCP SDK in the existing dependency-ready staging checkout, the installed Google Chrome executable is present, and `sh -n desktop-vm.sh` passes. The staging checkout has a Lima executable, and a prior pilot state directory still has `desktop-pilot/lima.yaml`. Those are file checks. Guest runtime state and installed guest browser availability were not verified. The host also resolves Xvfb, which does not establish a provider-supported native Computer Use target.

For the session-loss checkpoint, use the dependency-ready checkout with the checked-in `browser-mcp.mjs` and its existing `headless: true` and `chromiumSandbox: true` settings. In an approved execution context, connect one stdio client, list tools, then call `open_fixture` followed by `read_fixture`. Expected: successful open with the assigned workspace and an empty form value. Record the failing stage, tool error and process exit if the browser cannot open. Stop on the prior managed shell's `SIGABRT` and keep the sandbox settings intact. On a successful preflight, proceed with the session-loss checkpoint above.

For the existing Linux route, set `LIMA_HOME` to the known pilot state directory and `LIMACTL` to the existing executable, then run `sh desktop-vm.sh status`. Continue only if it identifies the already-running dedicated `desktop-pilot` instance. Use `"$LIMACTL" shell --workdir=/tmp --tty=false desktop-pilot test -x /snap/bin/chromium` to check the guest browser executable before using the documented `gui-codex-smoke.py` entry point. This route still supplies custom GUI evidence. No browser or VM was launched during the preflight.

### Shared versus independent pointer fixture

Run `python3 pointer-isolation-self-test.py` offline. Both synthetic traces include the same distinct job and directory readbacks. With a 1 ms clock bound per target, the serialized trace reports a -3 ms conservative overlap margin and the overlapping trace reports 8 ms. Both expected results were verified. The fixture tests interpretation of timing, without exercising a physical pointer or proving the source of native receipts. The earlier Managed Cloud follow-up records the available native discovery evidence. The remaining gate is two independently addressable, authorized live desktops with provider-confirmed native input and receipts linking each desktop to its assigned workspace.

## Product direction

See [Local graphical agent experiment](DESIGN.md) for the model comparison, action contract, and the next two-desktop test.

The standalone app would present one tab per workspace. A tab would show the workspace's agent, desktop or browser preview, run state, and controls for pausing or handing off input. Workspaces would keep separate browser and desktop state. A shared service would expose project data, run checkpoints, and approved resources to each workspace.

1. Verify two supported graphical targets and live observation. Extend the existing tests to verify input ownership during pause and handback.
2. Build a small GUI over the verified controls. Start with two workspaces, a read-only status feed, and a clear indication of which workspace owns input.
3. Define an adapter contract for starting or attaching a run, reading events, assigning a workspace, and cancelling it. Validate one supported Codex integration before evaluating Claude and other runtimes. Numbat and ARTEX are candidates whose exact runtimes and supported integration surfaces still need to be identified.
4. Evaluate a ChatGPT integration after the host app contract is stable. Keep that integration optional so the desktop workspaces can also be used from other clients.


## Read-only Fusion staging

The [Ableton Live and World of Warcraft: Forever run card](FUSION_REAL_APPS.md) adds a separate real-app acceptance case.

Run the owner GUI in staging mode to check the two exact bundle paths.

```sh
python3 -B fusion-owner.py --staging-only APPROVED_MOUNT ALPHA_VMX BETA_VMX
```

Use the approved absolute mount path and two expected absolute VMX paths, each
directly inside a different `.vmwarevm` directory under `Parallel Browser VMs`.
Open the loopback URL printed by the command. The cards distinguish a staged
file, a missing file and an invalid or aliased selection. Launch and Resume
are disabled in this mode. Use the separate runtime checks for VMX contents,
guest startup, guest authentication and Codex pairing.

Add `--staging-vmcli-power` to read each selected guest's power and VMware
Tools states through the signed Fusion CLI. Use **Refresh Fusion status**
after a separately authorized power action. The dashboard labels the last
observation and keeps launch and resume disabled. Guest boot, saved state
and Codex pairing require independent readback.

The staging host preflight shows the observed macOS and Fusion builds
separately from each guest's power state. Broadcom's host matrix lists the
Apple silicon macOS 15 and Fusion 13.6.x family. Verify the exact builds,
guest hardware and approved signed media before a first boot.
[Broadcom host matrix](https://knowledge.broadcom.com/external/article?legacyId=2088571)

On an approved candidate Mac, run the host-only check before selecting a
guest. For the Sequoia and Fusion 13.6.x candidate, check hardware version 21.

```sh
python3 -B fusion-preflight.py --host-compatibility --virtual-hardware 21
```

This reads macOS and Fusion metadata and checks the installed app signature.
Exit 0 identifies a documented family. Exit 2 identifies an incompatible
platform or selected hardware. Exit 3 leaves compatibility unverified.
All reports record guest boot as not attempted and leave launch unauthorized.

### Acceptance receipt times

Use one measured reference clock across the acceptance run. Record
`observed_at_ms` and `clock_error_ms` for the restarted binding, the API
no-write reply and the persisted API readback. Record `started_at_ms`
on the API phase using the same clock and error bound as its reply. The
checker compares the full uncertainty windows for the restarted binding,
API attempt, GUI pointer and keyboard activity and saved readback.
Every workflow phase and GUI input receipt carries its assigned workspace,
desktop, endpoint, binding ID and workflow ID.

Rerun the acceptance capture for older bundles that lack these fields.
The report checks consistency. Review the original live receipts separately.

The owned mixed-workflow runner captures the API write attempt and independent
readback as `api_write_capture` and `api_readback_capture` in its private trace.
Both use the guest's monotonic clock. The mixed CLI check compares their
actual request and reply times against input on that same guest. An
independent common-clock measurement and authenticated live guest bindings
are still required for the owner acceptance report.

For a mixed run, the controller sends a read-only clock challenge before
input and after the exact saved readback. The private summary retains the
two host round-trip brackets, each guest's monotonic sample, and a common
reference label across both workers. A sample must come from the exact
workspace and current session. The bounds describe clock offsets at the
sample times. Account independently for clock drift and timestamp
resolution across the full run before using them to assert guest input
overlap.

Convert a saved mixed-run summary into the acceptance report's API timing fields
without launching any workers:

```sh
python3 -B gui-codex-smoke.py --review-mixed-clocks SUMMARY_JSON ALPHA_ALLOWANCE_NS BETA_ALLOWANCE_NS
```

Supply an independently measured bound for each lane. It must cover timestamp
resolution and the largest offset change between either clock sample and any
event in that workflow. The review rejects crossed or incomplete samples and
clock brackets that disagree under the supplied bound. It rounds timing
uncertainty outward to whole milliseconds. Add independently verified binding,
held-input, readback and host evidence for the full acceptance report.

The mixed guest worker also exports `fixture_browser_holds` from its owned
Chromium fixture once the exact description is saved and read back. Each
receipt is tied to the same guest session as the API trace and contains
paired pointer and printable key intervals. The browser ignores scripted
DOM events and control shortcuts. Browser event times use the Chromium
epoch clock in microseconds. Use the fixture's `/native-clock` sampler and
an independent reference when comparing hold intervals across guests. The
guest monotonic brackets used for API timing describe a different clock.

For Chromium overlap, add `--browser-clock-evidence CLOCK_JSON` to the offline
clock review command. Use the bracket format in [Native input evidence](NATIVE_INPUT.md)
with the mixed workspace names and each startup session ID as its run ID.
Collect the reference readings in host monotonic microseconds from the same clock
and run as the API capture. The review requires both browser hold types to
overlap after uncertainty and requires every hold to fall within its lane's
no-write and saved-readback window. Preserve the underlying calibration
and provider receipts for the full live acceptance review.

Add `--owner-bundle` alongside `--browser-clock-evidence` to export the
review inputs for the owner GUI. Save the command's JSON output locally,
then run `python3 -B fusion-owner.py --receipt-bundle BUNDLE_JSON`.
The dashboard recomputes timing from the two runs and shows the conservative
pointer and key overlap bounds. A serialized run exits with status 1 and
can still be opened to see which acceptance evidence is missing. Keep the
bundle in private storage.

### Check private guest endpoints from the dashboard

Use guest status mode with a private JSON config for one or two already
approved guest endpoints:

```sh
python3 -B fusion-owner.py --guest-status-config GUEST_STATUS_JSON
```

Supply one entry for the first guest. Add the second after its endpoint is
verified and reopen the dashboard. A missing lane appears as unconfigured.
Each entry contains `workspace`
(`alpha` or `beta`), `inventory_id`, `endpoint_id`, a distinct private IPv4
`address`, integer `port`, and the absolute `ca_file` path for that guest's
server certificate trust. The certificate must cover its selected IP.
The dashboard issues only `GET /v1/fixture/capabilities` and checks TLS with
the assigned guest CA, response workspace and both IDs. Each card shows its
own result. Fusion startup, Codex pairing and input authority have separate
checks. Keep addresses, IDs and certificates in their approved local storage.

To check an existing pairing registry, pass `--guest-pairing-db PAIRING_DB`
and add `codex_authority` and `codex_thread_id` to each guest config entry.
Select the exact saved authority and distinct chat IDs. For each reachable
guest the viewer checks for an active row matching that chat, workspace,
inventory ID, and endpoint ID. It rereads the local registry without updating
it and reports only the match state. A saved match still requires a verified
live Codex caller. The viewer leaves launch and guest input disabled.

Inside an already approved guest, serve its existing owned fixture status
on the selected private interface. Keep `fusion-guest-status.py` next to
`gui-guest.py` in the guest code directory. The fixture API must be on loopback.

```sh
python3 -B fusion-guest-status.py --workspace alpha --inventory-id INVENTORY_ID \
  --endpoint-id ENDPOINT_ID --fixture-port FIXTURE_PORT --bind PRIVATE_IPV4 \
  --port STATUS_PORT --cert SERVER_CERT_PEM --key SERVER_KEY_PEM
```

Use the guest certificate and key from the approved endpoint setup. Repeat
for the independently assigned Beta endpoint when authorized. The service
checks its own fixture's task and current API readback on each request.
A missing or crossed fixture returns HTTP 503. The status response contains
identity and verification flags and leaves fixture text, display, input
and actual Codex binding evidence in their own sources.

For a read-only preview, add `--frame OWNED_PNG --client-ca OWNER_CA_PEM` on
the guest service. The approved fixture capture should atomically replace the
private absolute PNG path with each fresh snapshot. The owner status config
for that lane also needs `client_cert` and `client_key`, both absolute paths
to its approved TLS client identity. Preview mode requires that identity on
the guest TLS listener; the dashboard verifies the guest certificate as usual.

The viewer checks a fresh challenge and the current guest session before it
shows a preview, and clears expired or unavailable previews per lane. The
five-second lifetime covers snapshot age and the request duration. Use only
owned fixture previews in the local dashboard. Input and Codex pairings
remain separately controlled.


To refresh the PNG from an already authorized Linux fixture display, keep
`fusion-guest-preview.py` next to `gui-guest.py` and `linux-desktops.py` inside
that guest. Use the exact display and private Xauthority path from its
owned fixture launcher:

```sh
python3 -B fusion-guest-preview.py --display DISPLAY_ID \
  --xauthority PRIVATE_XAUTHORITY --frame PRIVATE_DIRECTORY/preview.png
```

Supply the same absolute PNG path to the guest status service's `--frame`
option. The publisher writes a fresh private snapshot about every two seconds.
Use `--once` for a single capture. A failed capture leaves the last complete
snapshot to expire under the existing preview deadline.

## Contributing

Keep form inputs synthetic. When changing workspace isolation in `browser-mcp.mjs`, check that a value submitted in one workspace never appears in the other. Report the failing assertion without attaching profiles, cookies or screenshots.

From the repository root, run the following check in a POSIX shell.

```sh
npm ci --ignore-scripts && node mcp-smoke.mjs
```
