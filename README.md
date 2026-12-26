# Chromium workspace MCP pilot

> **Public source snapshot:** Start with [Run the smoke test](#run-the-smoke-test). Node.js with built-in SQLite support and an installed Google Chrome are required by that workflow. The package files, `mcp-smoke.mjs`, `pilot.mjs`, and `browser-mcp.mjs` are included. The historical `evidence/` directory and its logs, screenshots, and fixture inputs are not included in this public repository; links and commands that refer to those historical artifacts are not runnable from a fresh checkout. They describe prior development only. This is a prototype, not a supported packaged desktop release. Do not infer live application acceptance from the synthetic smoke test. The public snapshot's quickstart has not been independently rerun in this review.

This repository is the prototype for a desktop workspace app that gives coding agents separate graphical sessions and puts their status in one place. The current code covers synthetic browser and Linux desktop workflows.

This pilot gives a Codex MCP client a dedicated local headless Chrome process. It exposes four tools for a synthetic form: open, fill, submit, and read. The form and result are served inside Playwright at a fixed loopback URL. No HTTP port is opened. The tools accept no destination URL, browser selector, shell command, or credentials.

Each MCP server process owns one disposable Chrome workspace. The launcher assigns the workspace name. Start a separate server process for each client that needs isolation, and keep a distinct chat-to-workspace mapping in the controller. The workspace label is metadata. The process and its private Playwright handles provide the routing boundary. This pilot does not implement a shared multi-chat broker, persistent browser profiles, or an app dashboard.

## Project at a glance

- **What we are building:** one workspace per workflow, with a stable agent-thread binding. API, CLI, and GUI actions should use the same workspace identity. Codex is the first adapter.
- **What the pilot verifies:** isolated synthetic browser state and graphical input routed through a custom MCP bridge. The project does not yet prove that existing Desktop chats can drive those workspaces concurrently while a person uses the host.
- **Start here:** run the relevant smoke test below, inspect its exact readback, and use the native acceptance instructions only when the needed targets are available. Do not use personal accounts or live websites to validate fixtures.
- **Review and handoff:** keep the brief and routing notes separate from the raw work log. Commit only reviewed code, documentation, and sanitized test fixtures. Record what actually passed and which approval or capability is missing before handing off.

### Three workflows and thread binding

The current fixture proof runs three worker processes and verifies mode switches, restart recovery, and state isolation. The GUI actions in this test are mocked. Separately, a synthetic thread identity reuses the same read-only screenshot route across a reopen; this tests the registry and MCP transport, not a connection to an actual Desktop chat.

```sh
python3 evidence/three-lane-routing-2026-11-27/lane_fixture.py
# The next command requires the Node dependencies described below.
python3 evidence/thread-binding-2026-11-27/route.py "$PWD/desktop-screenshot-probe.mjs"
```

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

## Verified on November 25, 2026

- Two independent MCP SDK clients each submitted and read back their own marker. The second workspace was empty after the first had been filled. A request that tried to specify another workspace was rejected.
- Two disposable Codex CLI sessions discovered the MCP tools. The first attempts stopped at the tool approval requirement. With the built-in approval reviewer, Codex JSON events showed completed open, fill, submit, and read calls. Alpha returned `codex alpha marker`. Beta reported an empty opening field and later returned `codex beta marker`.
- The final SDK smoke test also passed with Chrome's own Chromium sandbox explicitly enabled. The CLI calls were recorded before that launch option was added.
- Existing desktop chat binding, Dot monitoring, and persistent profiles are still unverified. The CLI runs establish the MCP integration. The earlier barrier test establishes browser-level overlap.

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

### Graphical MCP experiment through Codex CLI

The fixture-only `gui-mcp.mjs` server owns one authenticated Linux X11 display. It returns PNG screenshots from the guest framebuffer, with a cross marking that display's pointer location. Coordinate click, scroll, and drag, short text, and the fixture's save shortcut go through the guest X11 driver. The server exposes no shell or destination selector. Each fixture has its own saved-state verifier and timestamped mouse-event trace. The experiment uses two basic native X11 windows and skips the window manager for deterministic fixture startup.

With the dedicated guest started by `desktop-vm.sh start`, set `LIMACTL` and `LIMA_HOME` as above and run `python3 gui-codex-smoke.py NEW_EVIDENCE_DIRECTORY` from the project folder. This starts two disposable Codex CLI sessions with per-invocation MCP configuration and Codex's approval reviewer. An optional `GUI_HOST_OBSERVER` points to the compiled macOS test fixture driver for read-only pointer and foreground-app sampling. It captures no host screenshot or identity in the summary.

The Codex prompts assign outcomes. The model chooses coordinates from screenshots. The harness intentionally gates the first pointer actions until both workers are ready to send them. That tests parallel routing under a controlled overlap. Recordings from this test cannot establish natural workload throughput or native Codex Computer Use. Existing desktop chats and Dot are outside the test. Codex documents project-level MCP configuration for trusted projects and App Server tool calls against a thread's configured server. No supported path was found here to assign two guest displays to the current desktop-owned chats without changing their launch context or configuring their existing owner. Cloud Desktop with Computer Use would require eligible, distinct targets. [Codex MCP configuration](https://learn.chatgpt.com/docs/extend/mcp?surface=cli) · [Codex App Server](https://learn.chatgpt.com/docs/app-server) · [Codex Cloud Desktop](https://learn.chatgpt.com/docs/browser#use-the-cloud-browser-or-computer)

The November 25 paired test passed. On `:90`, Codex scrolled to Cedar, clicked it, entered `mint`, and saved. On `:91`, Codex dragged Finch into Done and saved. The guest applications recorded 90.59 ms of overlapping button-down intervals for the initial scroll and drag. The readbacks were `cedar=mint` and `finch=done`, and each app recorded only its own pointer events. The Mac foreground app was unchanged in 172 samples. The Mac pointer coordinates changed during the run, so stationary host pointer behavior was not verified. The bridge dispatches all input through guest-only `xdotool`; the Mac observer only reads state.

Early attempts exposed a display allocation race, a failing Xvfb readiness pipe, and blank fixture images when the window manager handled mapping. Startup now serializes display allocation, polls with the display's own authentication, and runs this test's two single-window fixtures directly on their X servers.

[Test summary](evidence/codex-gui/summary.json) · [Records trace](evidence/codex-gui/records.jsonl) · [Board trace](evidence/codex-gui/board.jsonl) · [Records screenshot](evidence/codex-gui/records.png) · [Board screenshot](evidence/codex-gui/board.png)

#### Parallel fictional profile and directory test

The `--social` suite uses two owned HTTP fixtures bound to guest loopback and two separate sandboxed Chromium processes, profiles, and X11 displays. Each Codex CLI invocation sees only screenshots of its assigned display and sends coordinate input through its MCP server. The fixture servers independently verify saved state and record mouse events. No real site, profile or account participates.

Reproduce with the Ubuntu guest's sandboxed Chromium Snap available at `/snap/bin/chromium`. Start the pilot VM, set `LIMACTL` and `LIMA_HOME` as above, and run `python3 gui-codex-smoke.py NEW_EVIDENCE_DIRECTORY --social`. The dependency was installed inside the pilot guest only. The browser uses disposable profile and X authority files. The test runner and workers do not mount the Mac filesystem or inject Mac input.

On November 25, the profile worker saved and reopened the fictional Inventory Steward entry and verified the exact sentence `Mapped crystal inventory for the Moon Archive.` The directory worker found the Lantern Cartographer and Cloud Archivist by role, followed exactly those people, refreshed with Ctrl+R, and verified that the decoy remained unchanged. The initial pointer actions were deliberately synchronized. The browser fixtures received both workers' button-down events before either button-up, with **83.12 ms** of overlap. Each readback and event trace came from its assigned display. Host pointer and foreground app changed in the 147 samples collected, so observing them stay stationary was not verified.

This is **Codex CLI using custom graphical MCP**. Desktop custom MCP, native Codex Computer Use, and live Dot supervision were not tested by this run. The fixture states, screenshots, and traces contain synthetic data only.

[Test summary](evidence/codex-social/summary.json) · [Profile trace](evidence/codex-social/profile.jsonl) · [Directory trace](evidence/codex-social/follows.jsonl) · [Reopened profile](evidence/codex-social/profile.png) · [Reloaded directory](evidence/codex-social/follows.png)

#### Concurrent typing isolation

On November 26, two disposable Codex CLI invocations each edited a different description in separate loopback Chromium fixtures and separate guest displays. From the provisioned pilot, run `python3 gui-codex-smoke.py NEW_EVIDENCE_DIRECTORY --typing-pair` with the same `LIMACTL` and `LIMA_HOME` settings as above. The test deliberately synchronizes both the first coordinate click and the first typing call. It checks every browser-reported intermediate field value against the exact sequence of prefixes of its assigned sentence, then checks the saved-and-reopened readback. All 42 and 46 values matched, respectively. Browser input intervals overlapped by **271.38 ms**, and the first button intervals by **78.99 ms**. The guest paths used existing packages and sent no input to the Mac.

This verifies Codex CLI using custom graphical MCP. For the native two-desktop test, the remaining prerequisite is **two independently addressable, already authorized Codex Computer Use targets**, such as two eligible Cloud tasks that each actually expose a distinct Desktop and have Computer Use enabled. No such pair was provisioned for this run.

[Summary](evidence/codex-typing/summary.json) · [Display A trace](evidence/codex-typing/profile-typing-a.jsonl) · [Display B trace](evidence/codex-typing/profile-typing-b.jsonl)

#### Native two-target acceptance procedure

**Active handoff, November 26, 2026.** Demonstrate two simultaneous, independently controllable **native Codex Computer Use Chromium sessions** on owned fixtures. Verify isolation, overlapping input, and exact goal readback without the shared Mac cursor. Keep this goal open until the native evidence passes. Scope is independent background work in the existing chat. Leave WoW and LinkedIn alone. No new chats, installs or downloads, heavy inference or training, private datasets, real accounts, paid provisioning, or controls bypass.

**Verified evidence.** The custom CLI/MCP dual-typing run and the offline native evidence checker passed. The native test and Dot supervision are still unverified. The current read-only check exposed the shared Mac native surface and the `iab` and `mcpapps` browser providers. Cloud returned two records for the same saved Default configuration, and no live Cloud desktop inventory was exposed to this chat. The shared Mac fails the isolation and fixture authorization requirements.

**Blocker and next action.** Two distinct, already attached native desktop targets must show Computer Use capability, independence from the Mac, and authorization for the owned fixtures. When the provider exposes an eligible target, verify its attachment and capability before starting a fixture. Run the paired test only once both targets qualify. The preflight reads a normalized inventory and makes no provider requests or UI changes:

```sh
python3 native-preflight.py < evidence/native-preflight/2026-11-26-input.json
```

[Observed inventory](evidence/native-preflight/2026-11-26-input.json) · [Preflight result](evidence/native-preflight/2026-11-26-result.json). The checker also passed offline cases for duplicate live targets, two ready targets, and conflicting authorization. Availability outside this chat remains unknown.

For the Cloud route, confirm that both existing tasks expose **Desktop** with **Computer Use** enabled, then record their distinct target IDs. [Codex Cloud Desktop controls](https://learn.chatgpt.com/docs/browser#use-the-cloud-browser-or-computer)

On each authorized target, use its shell only to start the owned fixture. Give the first target slot `a` and the second slot `b`. Use the installed browser and native Computer Use for all navigation, clicks, and input.

```sh
slot=a
evidence_dir="$(mktemp -d)"
python3 social-fixture.py "profile-typing-$slot" "$evidence_dir/proof" &
fixture_pid=$!
```

Once `$evidence_dir/proof.port` exists, pass its `http://127.0.0.1:PORT/` URL to native Computer Use. Start both native tasks together. On both targets, open Experience, replace the whole description, save, and reopen. Slot A enters `Amber records remain in the quiet archive.` Slot B enters `Indigo lanterns illuminate the winter gallery.` Keep target identifiers, native tool-call receipts, the screenshot, `proof`, and `proof.inputs` for each slot. After collecting evidence, stop only its fixture with `kill "$fixture_pid"`.

Fixture logs verify independent exact text. Run `python3 native-evidence.py SLOT_A_EVIDENCE SLOT_B_EVIDENCE` for offline verification. For cross-machine overlap, provide `--clock-error-ms` only when an independent clock check bounds each target's UTC error during the test. The verifier reports a conservative overlap for browser input receipt times after subtracting the two error allowances. Without that bound, the actual overlap remains unverified even if the two wall-clock intervals intersect. A bulk paste will not pass the keystroke-by-keystroke evidence check. Dot's observation requires a separate receipt from Dot.

The verifier was exercised offline on positive, missing-clock-bound, and foreign-input examples. The actual native Desktop procedure is prepared and has not run.

#### Native Goal continuation

The native Goal is active in the existing Parallel Browser Sessions chat. Carry forward the last verified evidence, the first missing acceptance criterion, and the next supported action. A missing desktop attachment gates live execution. Continue independent preparation when it can remove a different dependency, and resume at the attachment checkpoint when the owning task becomes identifiable. The chat catalog exposed no verified mapping from Dot's online environment report to an owning task or an attached desktop. A chat host label alone cannot establish that mapping.

For each target, preserve a receipt tying together the owning chat, provider desktop ID, confirmed native capability, fixture slot, and native tool calls. For the paired run, retain both click and keyboard receipts with timestamps. Record the timing source and uncertainty before comparing targets. The fixture verifier checks saved text, keyboard traces, and overlap between paired pointer-down and pointer-up receipts when both logs and an independent clock bound are available. The typing fixture writes a separate `proof.pointer` JSONL file with loopback receipt times on the same monotonic and UTC clocks as `proof.inputs`. Collect it from both targets and compare the recorded pointer intervals using the independently verified clock error bound. These timestamps identify fixture receipt, so retain native tool receipts for attribution. The existing dual-typing fixture is the first native acceptance checkpoint. The full Goal also requires a separate run or extension with different multistep Chromium tasks, overlapping input, exact readback for each, and no cross-input. Keep the Goal active until each criterion has evidence.

For the distinct-workflow run, start `social-fixture.py native-directory PROOF_PATH` in slot A and `social-fixture.py native-jobs PROOF_PATH` in slot B. Start both native workers together. A types `Lantern` into the directory's role search, follows the Cartographer and the Cloud Archivist only, then reloads and verifies the Conductor remains unfollowed. B types `Atlas Curator` into the job board's role search, opens the matching application details, shortlists the posting, then repeats the role search and reopens the details and verifies the saved shortlist. Export each fixture's proof, input and pointer logs and the native receipts. Run `python3 native-evidence.py SLOT_A_EVIDENCE SLOT_B_EVIDENCE --distinct-workflows` to check exact saved state and typed prefixes for both workflows. If an independent clock error bound is available, pass `--clock-error-ms` and inspect the pointer and typing overlap results. The typing result measures the first-to-last receipt interval, including any time between the job board’s two searches. Review native receipts to confirm actual keyboard activity overlaps. The native Goal object retains its original objective and blocked status. The available Goal API supports reading and status updates, and exposes no in-place objective edit.

#### Existing Codex Desktop chat configuration check

On November 25, a read-only Codex App Server `config/read` check compared this chat's working directory with a disposable Git checkout containing a project-scoped MCP configuration. The disposable configuration included an inert command and limited its tool list to `screenshot`. Codex found the configuration layer but disabled it and explicitly required trust for that checkout. Ancestor trust entries existed, but they did not authorize that disposable repository. The existing chat's workspace had no project-scoped bridge and no effective `linux_gui` server. The probe ran in a separate App Server process and inspected configuration only. It neither contacted the existing chat's owner nor invoked a tool.

The documented registration unit is a trusted project. A thread can call an MCP server already configured for it, and the App Server that owns the thread can reload that configuration. No supported per-chat registration or reload endpoint for this existing desktop-owned chat was available here. The smallest custom-MCP Desktop test would require an approved project-scoped registration in the existing chat's actual trusted project, a supported refresh through its owning desktop client, and confirmation in that chat's `/mcp` list before invoking the synthetic screenshot tool. Any required project trust change needs separate authorization. The resulting tool call would test a Desktop chat using custom MCP. Native Computer Use would still require a supported graphical target.

The Cloud inventory returned the same runnable Default environment configuration twice. These entries are configuration records. They do not establish distinct running Cloud computers or Desktop capabilities. The separate native test requires two eligible Cloud tasks with independently addressable Desktop targets and Computer Use enabled, or two equivalent authorized native targets. No Cloud resources, chats, foreground input, trust changes, or global settings were used in this check. [Project MCP configuration](https://learn.chatgpt.com/docs/extend/mcp?surface=cli) · [App Server reload and tool calls](https://learn.chatgpt.com/docs/app-server) · [Cloud environment capabilities](https://learn.chatgpt.com/docs/environments/cloud-environments)

#### Managed Cloud follow-up, November 26, 2026

Dot reported an existing managed environment online. The Codex provider inventory available to this chat returned two ready entries for the same saved Default configuration (`asenvcfg_base`). The live Computer Use inventory reported `mac` as the native host and listed the ChatGPT in-app browser and Codex MCP Apps, with zero inventory errors. The routing tools exposed no way to inspect or attach a running Cloud Desktop from this chat. Dot's reported environment could be available in its owning task. Its live desktop attachment and native input capability remain unverified here.

**Gate: zero eligible native targets in this chat, two required.** The next check is in the owning eligible task: verify its live Desktop attachment and native Computer Use, then verify a second separately addressable, authorized target before starting the paired synthetic test. This follow-up used read-only discovery and issued no desktop input.

#### Screenshot-only Desktop registration probe

`desktop-screenshot-probe.mjs` returns one pinned, previously captured PNG of the owned fictional Profile page. It exports only `screenshot`, accepts no arguments, and reads one hard-coded file. It launches no guest, browser, or input driver and has no network or file-write operation. A local MCP SDK test listed exactly that tool, checked the SHA-256 of the returned image, rejected a caller-supplied path and a click request, and observed the subprocess close. This verifies the server and screenshot transport. It does not verify live capture or a Codex Desktop tool call.

For an authorized Desktop test, the candidate block is:

```toml
[mcp_servers.pilot_screenshot]
command = "/absolute/path/to/node"
args = ["/absolute/path/to/desktop-screenshot-probe.mjs"]
enabled_tools = ["screenshot"]
```

A copy with this Mac's resolved paths is staged at `browser-session-pilot/.desktop-runtime/desktop-screenshot-probe.toml` under this chat's working directory. It points to the dependency-ready staging copy. It is deliberately outside any active `.codex/config.toml`. The proposed activation location is this existing chat's `.codex/config.toml`, under its **AI Super User** working directory. The claim in a successful Desktop check would be recognition of the saved image and its heading after calling `pilot_screenshot.screenshot`.

The current workspace and the private pilot checkout had no exact project trust entry and no active project MCP config at the time of the probe. Codex project trust can activate other project configuration, hooks, and policies. Approval is the user's decision for the exact project. Codex documents an explicit trust decision in supported onboarding or permission flows and documents persistent CLI trust separately. No Desktop trust prompt for this project was observed, and no trust grant was made. An independent project-scoped Codex CLI call was skipped because there was no existing exact grant to reuse. [Project configuration and trust](https://learn.chatgpt.com/docs/config-file/config-advanced#project-config-files-codexconfigtoml) · [Approval and trust](https://learn.chatgpt.com/docs/agent-approvals-security) · [CLI trust behavior](https://learn.chatgpt.com/docs/non-interactive-mode)

OpenAI documents **Settings → MCP servers → Restart** in the Desktop server setup flow, and `/mcp` in the composer for inspecting connected servers. The setup flow's **Add server** button would use shared configuration, so it is outside this scoped test. The owning App Server also documents `config/mcpServer/reload`. This chat could not reach that owning endpoint, and there is no verified project-only Desktop refresh path here. Do not restart the Desktop app while other work uses it. Once a supported refresh is available, proceed only if `/mcp` in the existing chat lists `pilot_screenshot` with `screenshot` as its sole tool. [Desktop MCP setup](https://learn.chatgpt.com/docs/extend/mcp) · [App Server reload](https://learn.chatgpt.com/docs/app-server)

Rollback after an authorized activation would remove only the `[mcp_servers.pilot_screenshot]` block, or the config file if that block created its only content. Use the same supported refresh and confirm the server has disappeared from `/mcp`. If the user separately granted project trust for the probe, restore only that specific trust decision to its prior state. No rollback was needed for this staging test.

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

Development starts on the `work` branch. Commit and push each verified milestone with its evidence and any remaining limitations. Keep local VM state, dependencies, and private workspace data outside Git.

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
