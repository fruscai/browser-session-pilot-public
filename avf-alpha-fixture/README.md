# Apple Virtualization Alpha graphical fixture

This component test starts one disposable Ubuntu desktop on Apple silicon. It
uses the verified Ubuntu 24.04.5 Desktop ARM64 ISO, 2 virtual CPUs, 4 GiB RAM,
and a temporary boot overlay. It creates no persistent guest disk or network
interface. Run it only against approved installation media. The original ISO
is attached read-only.

The host talks to a guest-owned Xorg and GTK fixture through a per-VM Virtio
socket. The probe requires an authenticated screenshot before it sends one
fixed coordinate click and types fixed synthetic text. A separate request
reads the exact saved marker. The probe also checks the post-input screenshot,
rejects an unauthenticated request, then stops the guest and removes its
temporary files. It does not capture or move the Mac pointer.

In the owner dashboard, guest display and input refer to this custom Virtio
transport. Each lane shows native attachment and authenticated Codex chat
pairing separately. The native Chromium test requires two independently
attached desktops that expose Codex Computer Use. [Codex Cloud desktop controls](https://learn.chatgpt.com/docs/browser)

Requires Apple silicon macOS with Virtualization framework support, Swift
command-line tools and Python 3.14 or later. From the project root, run:

```sh
python3 -B avf-alpha-fixture/run.py /path/to/ubuntu-24.04.5-desktop-arm64.iso
```

Add `--verify-only` to verify the pinned ISO without starting a guest. The
pinned SHA-256 was authenticated against Canonical's signed checksum
manifest.

Pass `--pair` to run two independent guests using a total of 4 virtual CPUs
and 8 GiB guest RAM. Each guest has a distinct key, form, marker, and private
socket. Both probes attempt a coordinate command signed with the other
guest's key and require rejection before sending valid input.

The pointer and keyboard tests each use a barrier. Each virtual X server
processes and acknowledges the down event before the host records its
receipt. The host sends neither release until both receipts exist and at
least 125 ms has elapsed after seeing the peer's receipt. This demonstrates
held pointer and keyboard overlap without comparing unsynchronized guest
clocks. The probe prints each guest's own monotonic event interval.
The host also retains two private hold receipts for the current run. For
each input type it compares the later authenticated press acknowledgment
with the earlier point at which a release could be sent. Both come from
the same Mac uptime clock. The runner requires at least 125 ms for each
common interval. [Apple DispatchTime](https://developer.apple.com/documentation/dispatch/dispatchtime)

By default the markers are saved to ephemeral files inside the guests. Pass
`--persist-pair` instead of `--pair` to test persistence on the approved ISO
volume. This creates two new disposable directories beside the ISO and shares
only one directory with each guest. After both guests shut down, the host
checks the exact separate files. Fresh guests then reopen those directories
read-only, reject a request signed with their prior session key and return
their own original marker using a fresh key. The runner removes the test
directories when it exits.

## Owner dashboard

Start the dashboard for a single live fixture run:

```sh
python3 -B avf-alpha-fixture/owner.py /path/to/ubuntu-24.04.5-desktop-arm64.iso
```

Open the printed loopback URL. Use **Launch Alpha** or **Launch Beta** to
bring up one workspace first. The other workspace stays idle until its own
launch is requested. Select **Launch Alpha and Beta** to start both at once.
After the first launch request, the second workspace has a 150-second
launch window once the runner finishes preparing the fixture. Wait for the
authenticated capture. Use each workspace's **Run input** button
to run its workflow independently, or choose **Run paired input** to
measure concurrent input in both guests. Pick one mode per run. The
probes wait for an owner action before dispatching any valid input. After a
paired input run, the dashboard reports both common hold intervals once
the two exact results are read back. Missing or non-overlapping holds leave
paired timing unconfirmed while the separate saved results remain visible.
This measurement applies to the Apple Virtualization graphical fixture.
Each probe first loads its task through the private guest API. The guest
rejects authenticated input that arrives before the API write attempt.
The host permits coordinate input only when the API explicitly declines
the write with `405 gui_only` and a Boolean `write_applied: false`, and a
separate read confirms that the file remains absent. After GUI input, a
new API read must return the exact workspace marker.

For the mixed fixture, choose **Test API save and GUI fallback** when both
guests are ready. Alpha's API saves its marker and the guest rejects input
after the verified write. Beta's API explicitly declines without writing.
Beta then uses its own pointer and keyboard and returns the exact saved
marker through the API. The dashboard shows the two routes separately.

To choose the point yourself, click the text field in the lane's live image,
type the displayed fixture marker, and select **Run selected guest input**.
The point is tied to that lane's capture and the request accepts only its
displayed synthetic marker. The same API-first gate applies before the guest
clicks the selected point and types the marker. The guest reads back both the
actual pointer position and the saved value. If the image changes, select the
point again. The other lane remains available for its own workflow.

To measure overlap with selected points, select the text field and enter the
displayed marker in both lanes, then choose **Run both selected inputs**.
The dashboard grants both choices together after validating both captures.
Each guest independently checks API fallback before it sends input. The host
logs the authenticated down acknowledgment and the earliest possible release
time for each lane on its common monotonic clock. The overlap between those
intervals is a lower bound on how long both guest inputs were held.

The dashboard refreshes each authenticated guest capture about every two
seconds while waiting for input. A capture older than six seconds disables
that lane and paired input until a fresh one arrives. The final capture
is labeled as saved after the guest stops, alongside the fallback mode
and exact API readback.
Use **Reopen Alpha** or **Reopen Beta** within 90 seconds of that lane's
saved-state message, even while its peer is still active. Use **Reopen
Alpha and Beta** when both are ready. A fresh guest mounts only its own saved
result read-only, rejects commands signed with its old session key, and
returns a fresh frame and its exact original marker. A peer failure leaves
the healthy lane's saved receipt and reopen action available. Reloading the
browser preserves access to the current local run while the dashboard
server stays running.

The dashboard uses disposable per-lane state directories beside the
approved ISO. Stop the dashboard with Ctrl+C when done. Restart it for
a fresh one-run session.

For an opt-in record of the last verified result on each lane, start with
`--workspace-map /absolute/private/lanes.json --receipt-dir /absolute/private/receipts`.
Use an existing owner-only receipt directory outside Git. A result is recorded
after a successful guest reopen and separate host readback. On dashboard
restart, both cards can display their prior exact fixture results. Retained
results contain a fixture marker and verification time tied to the stable
workspace ID. They contain no guest key or screenshot and confer no live
display, input or Codex pairing authority.

This interface runs the owned fixture only. Authenticated Codex chat
pairing, arbitrary supported workflow routing, and owner testing with the
Mac pointer in use still require acceptance tests.

## Codex status routing

`codex_binding.py` provides a read-only route for `parallel_browser.workspace_status`
on a private Codex App Server pipe. The host pins an owner-selected chat and
workspace and its exact guest endpoint to the persisted pairing revision. A
private `thread/read` confirms the exact stored chat is loaded and idle. This check requests only
metadata and leaves the chat's state unchanged. A fresh provider turn
notification on the same pipe is required before work can be routed. The
read-only tool takes no arguments. The router rejects inactive turns, replays,
changed bindings and crossed status responses. A provider notification that a
chat closed, unloaded or became unavailable drops that lane's pin while the
other lane stays connected. Disconnect or invalid framing closes the pipe's
scopes.

Starting an endpoint-bound route requires an existing pairing for that exact
endpoint. Renew older pairings that lack an endpoint through the normal owner
pairing flow before attempting a provider route. The owner viewer also checks
the endpoint when evaluating guest pairing evidence.

`CodexBinding.for_owner_session` connects the guard to the dashboard's
read-only lifecycle state. Each lane has its own ID. By default, IDs last
for one dashboard process. To keep them across dashboard restarts, pass
`--workspace-map /absolute/private/folder/lanes.json` to `owner.py`. Use a
private, already approved directory outside Git. The dashboard and its
worker hold the map lock so a second dashboard cannot use it while the
original worker is still active. Reopening the same map restores lane
identities. Each guest session still requires its own runtime authentication.

Run `python3 -B avf-alpha-fixture/codex_binding_self_test.py` to exercise the
persisted registry and rejection paths. Run
`python3 -B avf-alpha-fixture/codex_stdio_self_test.py` to verify the installed
Codex App Server handshake with an empty temporary profile and to exercise
two synthetic routes over real process pipes. The probe starts no threads or
guests. It uses the real owner session's read-only status method for both
synthetic routes.

`CodexStdio` relays the tool over the controller's private child-process
stdin and stdout. For an authorized App Server chat, the controller opts
into the experimental protocol and registers `STATUS_TOOL` when creating
the chat, then pins the provider-assigned thread ID to its approved workspace.
The installed client schema advertises dynamic tools on `thread/start`.
Existing chats can resume tools that were already registered. The installed
`thread/resume` schema has no field for adding this tool to an existing chat.
Authenticating a live provider turn, and any subsequent guest input, requires
an independent test. [Codex App Server protocol](https://learn.chatgpt.com/docs/app-server)

An authorized controller with an existing AVF `Session` can attach the same
read-only tool to the owner dashboard with
`paired_avf_owner_view(process, authority, session, threads, pairing_db)`
from `codex_stdio.py`. Hold the session's persisted workspace-map lease for
the full view lifetime. `threads` maps approved lane names to exact existing
chat IDs already loaded in the controller's own App Server. Create the
authorized endpoint-bound pairing using `session.bound_endpoint(lane)` for
that lane. The endpoint identifies the owner adapter for the leased workspace.
Changing the stored endpoint or revoking a pairing clears only that lane.

The view returns its loopback server and per-lane pin flags. The owner page
shows a loaded route and a recent verified status request independently.
The relay performs read-only metadata and status requests and has zero guest
power or input tools. The caller still owns the App Server and AVF session
lifetimes. Existing manual owner controls continue to use their own
authorization. The test exercises the real owner view with disposable
provider identities and an idle guest session.

An approved AVF view can also pass `enable_preview=True` and use a chat
already registered with `AVF_INSPECTION_TOOLS`. Its
`parallel_browser.workspace_avf_preview` takes no arguments. It returns
only that chat's assigned guest's fresh 640×480 frame, during a current
provider turn with the current endpoint binding. Stale frames, stopped
guests, replaced bindings and attempts to select another lane are refused.
The tool reads the existing capture and grants no coordinate input.

An owner can opt into the same read-only route at dashboard startup.

```sh
python3 -B avf-alpha-fixture/owner.py /absolute/path/to/approved.iso \
  --workspace-map /absolute/path/to/existing-workspaces.json \
  --provider-config /absolute/path/to/private-provider.json
```

Use an existing `0600` config and pairing database and an owner-only
dedicated `codex_home` with an already authorized file-backed Codex CLI profile.
Keep local files and real identities out of the repository. The JSON accepts
`codex_home`, `pairing_db`, `authority`, `threads` and optional `enable_preview`
(default `false`). `threads` maps `alpha`, `beta`, or both to distinct exact
existing chat IDs. The workspace map must already match the pairing database.
The dashboard starts one private stdio process and checks the saved route before
reading chat metadata. It may resume a matching unloaded chat and reads the
exact idle identity again before attaching the route. An active chat, a crossed
response, or a missing or revoked pairing leaves that lane unattached. Dashboard
startup creates no chats or turns and powers on no guests. Restoring a route
doesn't add tools or prove a chat has made a request. The existing chat still
needs the previously registered tool and an authorized turn on the same App
Server connection for a live tool-call test. `Ctrl+C` closes the viewer and its
child process. Exercise the launch with a disposable peer using
`python3 -B avf-alpha-fixture/owner_provider_self_test.py`.

### Check a running workspace from its assigned chat

Set `enable_status_check` to `true` in the private provider config to show
**Check Codex route** on the owner dashboard. Use only dedicated, already
approved diagnostic chats with `parallel_browser.workspace_status` registered
and a private profile without MCP servers. `enable_preview` and this check mode
are separate options. The owner startup reads back the effective configuration
before reconnecting a chat. If the provider cannot confirm the reduced settings
or any MCP entry remains, startup refuses the check view.

Each button submits one fixed diagnostic message to its existing chat. The
request pins the private diagnostic working directory, specifies a read-only
sandbox with network disabled, disables turn environments, and declines
approvals. The App Server protocol can retain those turn settings on subsequent
turns, so use a chat dedicated to this test. The bridge accepts only the status
tool for the matching acknowledged turn. A pass requires that turn to complete
and return a fresh ready-guest read for the same workspace and current pairing.
An uncertain dispatch cannot be retried in the same viewer session. A paired
status check leaves guest power, guest input and native Computer Use unverified.

Run `python3 -B avf-alpha-fixture/owner_status_check_self_test.py` for the
isolated two-lane check. Optionally pass `--headless-chrome /absolute/path/to/chrome`
to exercise the rendered buttons or `--installed-app-server` to check the
installed provider configuration using an empty disposable profile. These tests
use generated guest frames and no real Codex chats, guest boot or host input.

To run the paired transport test with rendered fixture pages, optionally
pass an existing Chrome binary.

```sh
python3 -B avf-alpha-fixture/codex_stdio_self_test.py --headless-chrome /absolute/path/to/chrome
```

The test starts a disposable headless process and opens two isolated
browser contexts on owned loopback fixtures. The synthetic provider,
paired controller and both HTTPS endpoints perform API-first fallback.
The test obtains coordinates from the rendered page geometry, dispatches
bounded mouse and keyboard actions in each browser context, checks both
persisted reopens, and reads the actual browser event intervals through
the same evidence export. It synchronizes the starts and uses longer
test holds plus a 5 ms test allowance per context. The reported overlap
qualifies the local browser component. Actual chat authority and separate
live desktops have their own acceptance tests.

For Fusion, `guest_status_relay(process, authority, config_path, pairing_db)`
uses the owner dashboard's existing private endpoint config with the exact
saved Codex identities. Supply the controller's already authorized App Server
stdio process. The relay initializes the pipe and checks each configured
loaded chat for that provider. It returns independent pin flags and a relay
for the controller to pump with `relay_one()`. A pin confirms the stored route
and loaded chat. A current tool call still requires the matching turn.

For first-guest bring-up, use a one-entry JSON array in the same config.
The dashboard command `fusion-owner.py --guest-status-config CONFIG_JSON`
checks only the assigned endpoint. Supply `--guest-pairing-db PAIRING_DB`
when the entry includes its saved Codex identity. The other workspace is
shown as unconfigured. The paired relay can pin the first guest by itself.
Add the second verified endpoint and restart the owner view when both
routes are approved. Paired timing and receipt export require both lanes.

When two chats share the pipe, run `relay_parallel()` instead. A single
reader processes provider lifecycle events while each pinned chat has its own
ordered request queue. Requests on different lanes can overlap. Ending a
turn removes its authority for queued or pre-dispatch work. Late results
cannot restore that authority. The controller cannot retract an action that
an authorized guest has already begun.

The tool reads the matched private HTTPS endpoint for that exact workspace,
desktop and chat. For the owned fixture it returns availability and an exact
saved-readback flag. It omits endpoint details and fixture contents. The
relay checks the pairing revision again after the read, so a revocation
during the request withholds the result. It has no input or power commands.
The self-test covers two real temporary TLS endpoints and a synthetic
provider process, including reconnect with one revoked pairing. An installed
App Server in a separate empty profile verifies the handshake only.

The controller can serve this evidence using the Fusion owner view. Pass its
existing authorized App Server subprocess to
`paired_owner_view(process, authority, config_path, pairing_db)` in
`codex_stdio.py`. The context starts both the relay and the loopback
dashboard and returns its HTTP server and initial pin flags. Open
`http://127.0.0.1:<server.server_port>` while the context is active. The
caller retains ownership of the subprocess and shuts it down separately.
The viewer reports a closed provider pipe or protocol failure and keeps
independent read-only guest status available. The connection indicator
names only workspaces whose loaded chat still matches its pinned pairing
revision. Re-pairing a lane requires reopening against its verified provider
route. The indicator grants no input and exposes no chat IDs.
Each card can show a recent read for
up to ten seconds once the current guest session and saved pairing revision
match the relay's private receipt. A restarted or unreachable guest, changed
pairing, or stopped provider clears the evidence on refresh. The browser
receives only the lane and expiration. Standalone dashboard mode reports
saved pairings and guest status. Both viewing modes keep guest controls off.

The paired view also polls `/controller-activity` independently of status and
preview reads. It shows which coordinate request POSTs are in flight for
current saved pairings. After two exact saved readbacks, the view can show the
overlap of the completed POST intervals for up to ten seconds. This measures
controller requests. Guest-side pointer and keyboard overlap require their
own evidence. The standalone dashboard omits the activity route.

An approved owned fixture can expose the API-first step with
`fusion-guest-status.py --fixture-api-first --client-ca OWNER_CA_PEM`
alongside the usual guest status options. Configure the lane's TLS client
certificate and key and enable `guest_status_relay(..., enable_fixture_api=True)`
on the private controller pipe. An authorized chat with `FIXTURE_TOOLS`
registered can call `workspace_api_first` without selecting a destination.
The guest checks the current session and accepts one attempt per service
process. The relay checks the binding again before requesting a write.

The guest reports a saved result only after an exact API readback. It
reports GUI eligibility only for HTTP 405 with the exact owned workspace,
`gui_only`, literal Boolean `write_applied: false`, and an independent blank
readback. Uncertain results stay blocked. The owner view shows the
short-lived outcome for the same guest session and registry revision.
There is no cursor operation on this endpoint. After a service restart
inspect the persisted result before authorizing another attempt.

To hand off the owned Chromium worker, create a source-only archive from a
full reviewed commit SHA. Use a new local filename in an existing private
directory. The command reads the commit objects and prints the archive SHA-256.
Keep that digest and the commit identity with the owner's private run record.

```sh
python3 -B fusion-owned-guest-bundle.py --commit REVIEWED_SHA --output /absolute/private/worker.tar.gz
```

Use the already approved private guest transfer route. Before extracting,
verify the delivered archive against the separately recorded SHA-256. Extract
it into an empty private directory and run `sha256sum --check --strict SHA256SUMS`
from there. Check `SOURCE_COMMIT` against the reviewed SHA. The archive
contains the worker and its six source dependencies. Supply guest identity,
TLS materials and workspace storage separately. The archive does not install
Chromium, touch the guest network, create a VM or modify a Codex chat.

### Prepare the first guest's private connection

To check Alpha's selected configuration in the owner viewer before any
guest access, open a staging-only view with the approved mount and the
exact VMX path.

```sh
python3 -B fusion-owner.py --staging-only APPROVED_MOUNT ALPHA_VMX
```

The staging view checks the selected file inside its dedicated bundle and
shows Beta as unconfigured. It queries no running guests. The view summarizes
explicit VMX network and shared-folder entries without displaying host paths.
Review every configured network adapter and the Sharing settings in Fusion
before boot. Confirm the actual private route separately after boot. Guests
on the same host-only network can see each other, so still verify each
endpoint's authenticated identity and crossed-route rejection. Host
compatibility, Fusion storage access and an authorized start still require
their own checks. Add the exact Beta VMX path as a third argument when both
configurations are staged. [Fusion networking](https://knowledge.broadcom.com/external/article/303393) ·
[Fusion shared-folder settings](https://knowledge.broadcom.com/external/article?legacyId=1007277)

With an existing approved loopback Fusion inventory service, add
`--staging-registration-config /absolute/private/fusion-inventory.json`.
Use the same exact lane paths as the staging command. The viewer checks
registration and power once at startup and labels that observation by lane.
Restart the viewer for a fresh registration check after changing a VM.
The viewer keeps display, cursor and power controls unavailable.

For a local Fusion bundle, an alternative is to add
`--staging-vmcli-power` to the staging command. It checks the installed
VMware signature and reads power and VMware Tools for each exact staged
bundle. This works without a REST inventory listener. Use **Refresh Fusion
status** for another reading after an authorized boot. Verify registration,
guest boot and input readiness separately.

After verifying the guest inventory identity and its private IPv4 address,
prepare matching owner and guest files with the local OpenSSL binary. Use a
new output directory under an existing owner-only directory outside the
Git checkout.

```sh
python3 -B fusion-owned-guest-enrollment.py --workspace alpha \
  --inventory-id VERIFIED_INVENTORY_ID --address APPROVED_PRIVATE_IPV4 --port 8745 \
  --output /absolute/private/enrollment-alpha
```

The command creates separate client and server key pairs, with 30-day
certificates by default. Keep the generated `owner` directory on the Mac.
Use the already approved private transfer to copy only the `guest` directory
to Alpha with directory mode 0700 and file mode 0600. Keep the respective
private keys on their intended systems. The owner route uses an absolute path,
so keep its directory in place. Keep the same enrollment and data directory
when restarting the workspace. Generate separate material for Beta using its
own approved address and inventory identity.

From the verified worker source on the guest, check the transferred material
with the same entry point used to start the worker.

```sh
python3 -B fusion-owned-guest.py --enrollment /absolute/private/guest \
  --workspace-data /absolute/private/guest-fixture-profile --preflight
```

The owner command can assemble the generated routes into a new private file.
Include only the first `--enrolled-route` for a single workspace. Add
`--authority APPROVED_AUTHORITY --chat-assignments /absolute/private/chat-assignments.json`
when the exact chats have been assigned to every selected workspace.

```sh
python3 -B avf-alpha-fixture/paired_chromium_owner.py \
  --prepare-routes /absolute/private/guest-routes.json \
  --enrolled-route /absolute/private/enrollment-alpha/owner/route.json \
  --enrolled-route /absolute/private/enrollment-beta/owner/route.json
```

The preparation checks distinct guest identities, private routes, separate
certificates and matching chat assignments where supplied. It never
replaces an existing configuration. It records file references and opens
no connections. After authorized startup, use the prepared file with
`--check-guest-routes` to test the actual endpoints. For one workspace,
the generated `owner/route.json` also works directly for that check.

For an approved Linux guest with the existing X11 and Chromium fixture
prerequisites and already issued certificates, explicit route arguments also
work with the verified archive.

```sh
python3 -B fusion-owned-guest.py --workspace alpha --inventory-id INVENTORY_ID \
  --endpoint-id ENDPOINT_ID --bind PRIVATE_IPV4 --port STATUS_PORT \
  --cert SERVER_CERT_PEM --key SERVER_KEY_PEM --client-ca OWNER_CA_PEM \
  --workspace-data /absolute/private/guest-fixture-profile --preflight
```

The preflight requires an unprivileged Linux guest. It checks the local
Chromium Snap installation and selected revision, the X11 dependencies,
the existing private workspace directory and the TLS material. It reports
an empty profile, a previously initialized blank profile, a saved result,
an active worker or an unavailable or crossed profile separately. It loads
no desktop, starts no browser or listener, and does not initialize or write
the workspace profile. Exit 0 means the local prerequisites checked out.
It leaves browser and display verification pending. The package check uses
local installation metadata and does not replace signed-media verification
or a live sandbox and browser check. [Ubuntu Snap confinement](https://documentation.ubuntu.com/security/security-features/privilege-restriction/snap-confinement/)

In an authorized live window, remove `--preflight` to start the API, preview
and coordinate worker. Startup repeats the same checks before starting the
display or opening a listener. A worker whose readback is already saved
will reopen that saved fixture on launch. Run the preflight independently
for the second guest with its own endpoint, certificates and storage.
Rehearse the prerequisites with
`python3 -B fusion-owned-guest-self-test.py` using disposable package and TLS fixtures.

Give each guest its own existing owner-only directory. Keep the same
directory, inventory ID and endpoint ID when restarting that guest.
By default the fixture API declines writes and permits the owned GUI
fallback only after the independent blank readback. Add `--api-save` to
one guest worker, for example Alpha, to exercise a fresh API write while
the other guest uses the GUI fallback. Use a fresh private fixture profile
on that guest to prove a first write. The API accepts only the exact
assigned synthetic result and independently opens its persisted record
before reporting success. An exact API save grants no GUI input. The
preflight reports the selected mode.

Use two GUI fallback workers in a separate fresh run to measure overlap
between guest cursor and keyboard activity. A run with one API save
exercises route selection and independent outcomes.

The fixture saves only its exact assigned synthetic result and restores
it before presenting status. The worker opens the saved edit view to
regenerate the readback under a fresh session. The directory contains
the scoped record and its worker lock. Preview, input grants and
run logs remain temporary.

### Run both assigned Chromium workflows from the owner dashboard

Before starting a guest, the owner can check its intended Codex chat in the
already authorized dedicated profile. Save the exact existing IDs in a
private JSON file with `alpha` and `beta` keys, or include only the first lane.

```sh
python3 -B avf-alpha-fixture/paired_chromium_owner.py \
  --codex-home /absolute/private/codex-profile \
  --check-chats /absolute/private/chat-assignments.json
```

The check verifies the current account and reads only the named chat metadata.
It distinguishes idle and unloaded stored chats from busy, unavailable or
input-restricted chats. It starts no turn, resumes no chat and needs no guest
or pairing database. A candidate still needs its authenticated guest binding
and the registered fixture tools. The installed metadata interface leaves
tool registration unverified until an authorized tool call provides evidence.

After approving an exact pairing, the owner can opt into one diagnostic
turn in that existing chat before its first guest write.

```sh
python3 -B avf-alpha-fixture/paired_chromium_owner.py \
  --codex-home /absolute/private/codex-profile --authority APPROVED_AUTHORITY \
  --guest-status-config /absolute/private/guest-routes.json \
  --pairing-db /absolute/private/workspace-pairs.sqlite --check-chat-tools alpha
```

The command keeps guest handlers disabled and uses the private route and
pairing files to select the exact existing chat. It can resume that chat
and writes one diagnostic turn to its history. It reports which API-first,
preview and input tool requests reached the private App Server pipe in that
turn. The input probe uses empty object arguments with no input coordinates.
A completed turn with all three scoped calls is required for success. A
missing call leaves the tool unverified. The command opens no guest
connection, does not install or register tools, and returns no guest result.
[Codex App Server dynamic tool calls](https://learn.chatgpt.com/docs/app-server#dynamic-tool-calls-experimental)

After the guest worker starts, check its assigned private route from the
Mac before opening Codex or pairing a chat. Use the private route
configuration for only the already approved guest endpoints.

```sh
python3 -B avf-alpha-fixture/paired_chromium_owner.py \
  --guest-status-config /absolute/private/guest-routes.json --check-guest-routes
```

The command checks the exact guest capability and a separate TLS
connection that must reject the missing client certificate. It reports
unconfirmed client-auth enforcement separately from endpoint reachability.
If a selected lane's local TLS files cannot load, the check and owner
dashboard keep that lane unavailable and continue with the authenticated
peer. Restore the lane's exact approved TLS files and use **Check guest
startup** to authenticate that route again without restarting the dashboard.
This opens only read-only checks for the configured lane. Use its separate
**Reconnect** control to attach the approved chat.
One configured Alpha or Beta is enough for first-guest setup. With both
configured, the check also rejects aliased guest sessions and verifies that
each guest rejects the other lane's client certificate. Keep each guest's
client trust scoped to its intended lane. A shared trust configuration may
let both endpoints pass their individual status checks but will make the
paired preflight fail. A timeout or generic disconnect leaves rejection
unconfirmed. Omit both Codex identity fields if an authorized chat has yet
to be assigned. The dashboard and pairing still require the exact chat.
For two running workers the check compares a fresh challenge-bound proof
from each Linux kernel's per-boot identifier. A shared boot fails the
paired check even when both sessions and client certificates are different.
Add `--require-distinct-guest-boots` to require the comparison to succeed
for paired acceptance. Older workers or unconfirmed responses can still
report their own lane status. The output contains the comparison state
alongside the lane, certificate and readback results. It omits boot IDs and
proof digests. This check uses reports from the enrolled guest workers.
[Linux kernel boot identifiers](https://docs.kernel.org/admin-guide/sysctl/kernel.html#random)

If an approved Fusion REST API (`vmrest`) is already listening via HTTPS on
IPv4 loopback, add `--fusion-inventory-config /absolute/private/fusion-inventory.json`
to the same command. Use a private, owner-only JSON file with `root` set to the
approved VM storage directory, `vmx` mapping each enrolled lane to its absolute
VMX path within its own immediate `.vmwarevm` bundle, `port` set to the approved
listener port, and `ca_file` set to the absolute path of the approved TLS trust
file. The certificate must verify for `127.0.0.1`. Supply the existing Fusion
API `username` and `password` in that file. Keep the file outside the checkout.

The added check reads the Fusion inventory, then reads power and guest
addresses only for the selected registered VMs. It exits unsuccessfully if
an enrolled lane lacks a unique powered-on VM on its exact guest route
address. A missing or ambiguous lane leaves the other lane's result visible.
If Fusion reports a different address on a multi-interface guest, verify the
network assignment before proceeding. The output contains per-lane states
and leaves application, Codex binding and input verification separate.
[Fusion VM inventory API](https://developer.broadcom.com/xapis/vmware-fusion-api/latest/api/vms/get/) ·
[Power state](https://developer.broadcom.com/xapis/vmware-fusion-api/latest/api/vms/id/power/get/) ·
[Guest IP](https://developer.broadcom.com/xapis/vmware-fusion-api/latest/api/vms/id/ip/get/)

Before the first boot, the same private inventory configuration can check
whether Fusion reports the staged bundle as registered and powered off.
Set its root to the dedicated `Parallel Browser VMs` folder on the approved
mount and include only the exact VMX selections to check. Alpha alone is
enough for the first guest handoff.

```sh
python3 -B avf-alpha-fixture/paired_chromium_owner.py \
  --check-fusion-registration APPROVED_MOUNT \
  --fusion-inventory-config /absolute/private/fusion-inventory.json
```

This check queries only the VM list and selected power states. Exit `0` means
every selected bundle was registered and powered off. Keep the same config for
the later running-guest check. The powered-off check does not prove guest boot,
host compatibility, or storage write and reopen. It leaves launch unauthorized
and does not need Windows or Linux endpoints, Codex, or an active GUI.
[Fusion API operations](https://developer.broadcom.com/xapis/vmware-fusion-api/latest/operation-index/)

The read-only command starts no listener, viewer, Codex process, model turn
or guest action.

With the approved guest workers running, open the paired controller.

```sh
python3 -B avf-alpha-fixture/paired_chromium_owner.py \
  --codex-home /absolute/private/codex-profile --authority APPROVED_AUTHORITY \
  --guest-status-config /absolute/private/guest-routes.json \
  --pairing-db /absolute/private/workspace-pairs.sqlite \
  --evidence-dir /absolute/private/evidence
```

Use an existing owner-only Codex profile, a private endpoint configuration and
an owner-only pairing database directory. Include the same optional
`--fusion-inventory-config` to check the assigned VM before queuing a workflow
from the dashboard.

For first-guest setup, open with one Alpha route and use **Check guest
startup**. It shows the selected Fusion registration, power and address
check, the authenticated worker check and the assigned chat's current
attachment. A second guest can remain unconfigured. The check works
before a pairing is attached and starts no guest, turn or input. Use the
existing **Approve Alpha pairing** and **Reconnect Alpha chat** actions
under `--manage-pairings` if Alpha's approved chat still needs attachment.

A paired run needs both Fusion matches. An individual run or
retry needs its own match and leaves scope for an independent run when its
peer is missing or crossed. The dashboard shows the last check for each
lane. Every new run request pins the exact Fusion registration and VMX path.
The controller requires the same assignment before the API attempt and
before issuing cursor input. A replacement registration at the same path and
address prevents dispatch. For a paired cursor run, both waiting batches
require one fresh match for both pinned routes before either is released.
An independent run only requires its own pinned route.
Verify saved results separately if a route changes after an operation has
already been sent. Saved-result reads use the existing guest and binding
checks.

To approve a new lane, run the same command with `--pair alpha` or `--pair beta`
and omit `--evidence-dir` and `--fusion-inventory-config`. The
controller checks the signed-in profile's stable user and workspace IDs,
the exact existing persistent chat, and the guest's read-only authenticated
capability before saving the binding. If the registry does not exist, this
explicit command creates it with mode 0600. An exact repeat is idempotent.
An earlier exact mapping can be revalidated under this command. A different
stored chat, endpoint or owning account cannot overwrite it. The registry
stores a provider-identity digest without saving raw account fields or
displaying a pairing code. Pairing opens no turn, refreshes no token and
sends no write or input to the guest.

To approve and revoke in the dashboard, add `--manage-pairings` to the
dashboard command. This explicit mode can create an empty mode-0600
registry in the selected private directory. The approval button checks the
configured route using the same provider and guest verification as the
command above. Use **Reconnect Alpha chat** or **Reconnect Beta chat** to attach
that approved lane without restarting the viewer. The controller reads the
exact idle chat on its current App Server connection. It resumes an unloaded
chat only with the current saved binding, then verifies its identity and idle
state before attaching. It opens no model turn and sends no guest input.
The revoke button removes only that lane's current binding and takes effect
for subsequent actions immediately. Refreshing the dashboard shows the
current binding status. Leave off `--manage-pairings` for the ordinary
dashboard with a previously created registry.

Open the dashboard by removing `--pair`. It requires the same verified
account for the lane. Account changes observed during a connection invalidate
its current routes. Each configured chat must already have
`FIXTURE_INPUT_TOOLS` registered and be approved for its exact workspace. The
controller can load an existing idle chat without creating a replacement. It
requires a reduced effective tool configuration and uses a bounded read-only
provider environment. Some settings can persist across turns, so dedicate the
configured chats to these owned workflows. Metadata and pairing alone leave
tool availability pending until an actual authorized turn calls it.

Open the loopback URL and choose **Run Alpha fixture** or **Run Beta fixture**.
Each workspace refreshes its own authenticated frame, readback and controls.
A stalled guest read leaves the other workspace independently usable.
Each button admits only the fixed scoped task. The guest session checked when
the owner clicks must still be the session that handles the API attempt. A
new run requires an authenticated blank readback before queuing a turn and
again before asking the guest to attempt the API write. An API-only run
passes after the matching worker confirms the fresh write and an independent
readback verifies the exact saved result.
Chromium coordinates become available only through the existing API no-write
and fresh preview gates on that same guest. The owner view reports success
after an exact persisted readback and completion of that chat's turn. The two
lanes can run independently, with one active run per workspace. Use
**Run both workflows** to start both after the usual identity, inventory
and blank-session checks. Each workspace uses its API-first result to
decide on fallback. An API save can finish while the other workspace is
still using cursor input. Verify each persisted result in its own lane.

With `--evidence-dir`, choose **Save mixed workflow receipt** after one
API save and one cursor fallback have both verified. The receipt seals
each method and its controller-observed interval with the original chat
binding. Reopen it with `--reopen-evidence` and choose **Verify pairings
and saved results after reopening**. Both current bindings and exact
readbacks must verify before the view shows the saved methods and any
controller workflow overlap. Use **Run paired input test** for simultaneous
pointer and keyboard verification.

Use **Run paired input test** in a fresh view when both guests are set up
for GUI fallback. The owner view also accepts `--require-distinct-guest-boots`
for this paired action. It checks both exact current sessions before queuing
either workflow. A reported shared boot declines the pair, and the strict
option also declines it when either proof is unconfirmed. Individual lane
controls stay available. Each guest still
requires the exact API no-write decision. The first fallback batch waits up
to 12 seconds for the other authorized batch. If only one reaches the
wait, neither batch sends guest input. The usual per-lane authority checks
still apply before dispatch. Use **Run both workflows** for mixed
API-save and GUI-fallback runs.

Use **Stop Alpha run** or **Stop Beta run** to stop that workspace's queued
or active owner run while preserving its chat pairing. A queued run is
removed locally. For a started run the controller blocks further tool
dispatch and asks App Server to interrupt the exact turn. The viewer waits
for that turn's terminal event before showing that it ended. An action
already sent to the guest can still finish. Use the saved-result check after
the turn ends. Independently started work in the other workspace continues.
Stopping either side of a paired input test also cancels its pending rendezvous.

After an inconclusive run ends or a stop is confirmed, **Run Alpha again**
or **Run Beta again** can start a fresh run in just that workspace. The
controller requires the unchanged chat pairing and an authenticated blank
readback. If the first run admitted an API attempt, the guest worker must
have a fresh session. An offline guest, a saved result, or an unresolved
turn leaves that workspace unqueued. The explicit retry starts a new turn
with its own scope. Old Stop or retry requests cannot act on the new run.

Use **Verify Alpha saved result** or **Verify Beta saved result** to reconcile
an uncertain run or check a persisted result after reopening the controller.
The action reads the assigned guest over mutual TLS, asks for the exact
fixture readback, and checks that the same Codex binding still holds when
the reply arrives. A verified read confirms the existing saved result.
It starts no turn and performs no API write or guest input. A saved result
with a missing write acknowledgment is available for this readback. The
dashboard leaves the original run unconfirmed and disables running again
on that saved fixture. Use an approved fresh fixture profile for a new run.
This controller does not power on guests or provide native Computer Use.

Omit `--evidence-dir` when running without a capture. To enable evidence
saving, select an existing owner-only directory outside the repository.
**Save paired input evidence** becomes available after both coordinate
runs have an exact saved result, input holds and clock brackets. Before
writing a file the controller rechecks both current guest sessions and
pairing revisions. The button saves one new mode-0600 capture per view,
with a generated filename. The page displays the filename without showing
the private path, timestamps or raw input records. The capture remains
available for local review after closing the dashboard.

To verify both original pairings and results after restarting the controller,
open the same owner command with `--reopen-evidence /absolute/private/paired-browser-file.json`.
Use the original private capture saved by the authenticated owner dashboard.
Choose **Verify pairings and saved results after reopening**. The controller
compares each record with the current owner, exact chat, assigned desktop,
endpoint and saved pairing revision. It reads each exact marker separately
over mutual TLS and rejects shared guest sessions. A restarted guest may
report a new session under its original desktop and endpoint. An unavailable
or revoked workspace does not prevent the other workspace from reporting its
own readback. The check triggers no turn, write or input. A timing-only capture
can still be reviewed separately. Native Computer Use requires its own
live verification.

To include the same run's owner pointer receipt in the controller timing
review, add `--host-witness HOST_JSON` to the reopen command. For an
additional calibrated review, supply `--clock-allowances-us ALPHA_US BETA_US`
and `--host-allowance-us HOST_US` when including a host receipt. The dashboard shows the saved timing after
that check verifies both original pairings and both exact readbacks. When
one verification fails, the other lane still reports its own result and
the paired timing stays withheld. Detached clock review remains available
through `fusion-owner.py`.

The authenticated save checks the two exact guest sessions again. A reported
shared Linux boot blocks the paired export. With
`--require-distinct-guest-boots`, an unconfirmed comparison blocks it as well.
A successful comparison is recorded inside both binding seals. The
reopen check re-queries both current sessions whenever both saved results
verify. It accepts distinct new boots after a restart. A shared boot or a
missing current check for a boot-verified capture withholds paired timing,
and each independently verified saved result stays visible. A strict reopen
also needs the original sealed comparison. No raw boot identifier or
digest is stored in the capture.

With `--fusion-inventory-config`, the paired evidence save also confirms
that each VM still has the exact registration ID and VMX path observed
before its cursor batch. The private capture keeps an authenticated proof
of these assignments. It omits the underlying IDs, paths and addresses.
Pass the same approved private inventory config when reopening. The viewer
checks each saved Fusion assignment before contacting its guest and confirms
it again after readback. A changed or unconfirmed assignment blocks that
lane's verification and withholds paired timing. The other lane can still
verify its own result. Captures with Fusion proof require the inventory
config. Older captures without Fusion proof can be reopened with their
original checks when the Fusion option is omitted.

Rehearse with `python3 -B avf-alpha-fixture/paired_chromium_owner_self_test.py`.
Add `--headless-chrome /absolute/path/to/chrome` to exercise the rendered
pair, revoke, run and save buttons and capture trusted input events from two disposable
Chromium contexts on one host. The rehearsal uses two disposable TLS and
persistence fixtures and a synthetic App Server without starting a guest
or using a live chat.

Use the same assigned lane identity in the owner's private config. The
controller must explicitly enable `enable_fixture_api=True` and
`enable_fixture_input=True` and the chat must already have
`FIXTURE_INPUT_TOOLS` registered. After `workspace_api_first` gives a
definite no-write, that same turn can use `workspace_fixture_preview` once
to see the assigned guest's fresh PNG and then send one
`workspace_fixture_input` batch using coordinates from that image. The
preview checks the mutual TLS client, the exact unspent grant, its guest
session, a fresh challenge, and the current chat binding before returning
an App Server image result. Both the relay and the guest refuse input
before this preview. A passive dashboard frame does not authorize input.
Use a worker bundle from the same release as the owner controller for this
protocol. It accepts no destination or path. The worker accepts clicks, the
exact fixture text, and Ctrl+A or Ctrl+R. It validates the entire batch
before dispatch.

The owned browser opens the assigned editor with its exact synthetic
instruction, text field, and Save button visible in the first preview.
Select the field, use Ctrl+A, type the assigned text, and click Save. The
browser then follows a separate read-only reopen and displays the saved
result. Readback can briefly report that reopen is pending. The worker
waits for that readback without resubmitting.
The grant expires after 90 seconds and is bound to the guest session and
TLS client. The relay keeps it out of model-visible results and discards
it when the turn ends. The owner sees success only when the paired guest
returns the exact saved result through its own API.

After a coordinate save, the controller also tries the guest's read-only
`/v1/fixture/input-evidence` route. The route requires the same TLS client
that sent the successful batch, a fresh challenge, and an exact saved
readback in that worker. It reads the existing Chromium event recorder and
checks the run, expected keys and complete pointer and key holds. A reopened
save on its own cannot produce new input evidence. The dashboard shows that
records were collected for the current release of the pairing. Individual
timestamps remain available only through the private authenticated route
and in the controller's in-process read receipt.

The Linux worker holds each pointer press for 450 ms and the first printable
key for 500 ms, with automatic repeat disabled on its private X display.
The browser must still record the actual down and up events. The timing of
the controller's input requests cannot establish guest overlap.

During an authorized paired run, each worker can answer read-only
observations through the same private TLS listener. A response needs the
active input grant, matching client and an actual browser down event inside
the exact current dispatch window. The window closes before release. The
controller bounds a single press from its first valid response to the
send time of a later successful query for that same press. Both lanes use
its monotonic clock. A saved observation must match the initial press in
that workspace's final input record. The dashboard shows these conservative
bounds independently of the calibrated browser-clock review. When a guest
misses the observation window it still retains its own verified result.

The owned fixture page also answers fresh clock challenges without input.
The controller reads a sample immediately before the batch and another
after verifying the persisted readback. Each bracket contains host
monotonic time before and after the request and the Chromium epoch sample
between them, all in microseconds. The controller keeps the brackets only
if the two samples surround the held events from the same guest session.
Both lanes use one reference ID unique to that controller run. The owner
view reports sample availability and keeps the raw times private.

While the paired controller and both guest workers are still running, use
**Save paired input evidence** in the owner dashboard. Programmatic callers
can also call `server.capture_input_evidence(Path("/absolute/private/run.json"))`
on the server returned by `paired_owner_view`. A programmatic capture requires
a new filename in an existing owner-only directory. The capture checks both
saved results, current guest sessions
and pairing revisions again, then atomically writes one mode-0600 file. The
file contains hold intervals, the session IDs, shared clock brackets and
controller timestamps for the accepted API no-write result, the bounded
coordinate request and the independent exact saved readback.
It omits chat IDs, endpoint details, images and input grants. The export
works after the short dashboard indicators have expired.

Reopen the capture in the read-only owner GUI and supply the independently
measured full-run drift and resolution allowances for Alpha and Beta.
Omit them to review the controller-observed overlaps when available.

```sh
python3 -B fusion-owner.py --receipt-bundle RUN_JSON --clock-allowances-us ALPHA_US BETA_US
```

The view calculates both lower bounds from the saved capture. If a bound is
zero or negative the view shows that input type as unconfirmed. On each lane
the controller requests two fresh authenticated browser clock samples before
input and two after readback. When all four arrive, the capture retains them
and the dashboard checks them against the full-run allowance. Additional
samples can widen the uncertainty and expose a clock discrepancy that one
sample on either side would miss. They measure observed discrepancies only.
The allowance still needs independent evidence covering timestamp resolution
and changes between observations. A two-sample capture continues to review
without the four-sample confirmation.

The view also checks the supported fallback order in each workspace.
Every recorded browser hold must follow the accepted API no-write result
and precede the exact saved readback even under the measured clock slack.
Missing workflow timestamps in an older file leave the order unconfirmed.
The GUI keeps live acceptance unverified and opens no guest or
Codex session. Omit the allowances to see the pending clock review instead.
See the measurement procedure in [Native input evidence](../NATIVE_INPUT.md).

Run the same review from the command line with:

```sh
python3 -B paired-browser-evidence.py RUN_JSON --alpha-allowance-us ALPHA_US --beta-allowance-us BETA_US
```

The command reports conservative pointer and keyboard overlap separately,
along with the verified workflow order for each workspace. When four samples
were saved on a lane, it also reports its sample count, widest controller
bracket and the separation between its observed offset ranges.
It exits 0 only if both lower bounds are positive, 1 for insufficient
overlap, and 2 for invalid evidence or missing bounds. The owner GUI keeps
live acceptance unverified pending the original live receipts.

During a paired run you can use **Host pointer check** in the owner view
opened on the Mac. Start the check, hold the primary pointer button in the
marked area while both guests work, then enter the disposable marker and
save. The viewer saves and verifies a separate private marker receipt.
It captures pointer events only inside that test area and uses no Mac input
API. While the primary button is held, the page receives signed observations
from the controller in that one press. The first and last responses must be
inside the browser's down and up times. The resulting controller-clock window
is compared directly against both guest pointer and keyboard holds. The
comparison uses browser timestamps for local ordering only.
[DOM event timestamps](https://dom.spec.whatwg.org/#dom-event-timestamp) ·
[W3C High Resolution Time](https://www.w3.org/TR/hr-time-3/)

Use `python3 -B fusion-owner.py --receipt-bundle RUN_JSON --host-witness HOST_JSON`
for the saved controller-clock comparison. The existing calibrated GUI or
CLI review also accepts a measured `--host-allowance-us HOST_US` with its
guest clock allowances. A crossed reference or activity outside the paired
inputs cannot pass either comparison. The GUI still shows guest overlap
if the host receipt is missing, crossed, or unconfirmed. Treat a headless
rehearsal as a browser fixture and record the owner's actual Mac interaction
during the real two-guest test.

An interrupted batch may already have applied input. Inspect the persisted
result before any independently authorized rerun. The integration test
uses a coordinate recorder and temporary owned fixture APIs over mutual
TLS. The protocol test compares both synthetic PNGs byte for byte by
digest, including when the provider echoes large image notifications on the
same pipe. A real Codex turn and the production Linux display launch still
need their own live check. [App Server dynamic tools](https://learn.chatgpt.com/docs/app-server#dynamic-tool-calls-experimental)

### Rehearse pairing in the owner dashboard

Start with `--workspace-map /absolute/private/lanes.json` and
`--fixture-pairing-dir /absolute/private/test-pairings`. Use an existing
owner-only directory outside Git. Select **Pair test chat** in each lane,
then restart the dashboard with the same options. Alpha should restore
`fixture-alpha` and Beta should restore `fixture-beta`. Revoke one test chat
and restart again to check that only the other binding remains. These identities
use a separate fixture provider namespace. The dashboard keeps the authenticated
chat status unverified throughout this rehearsal.

### Accept a real Codex pairing

1. Confirm two authorized Codex chats have access to an existing provider
   channel that exposes the read-only workspace tool and supplies its own
   chat and active-turn identity. Verify the provider-issued IDs against
   the two chats selected by the owner.
2. From the owner workflow, pair each chat once to its exact persistent
   workspace and distinct authenticated guest endpoint. Verify both bindings
   through separate read-only provider calls. Keep pairing codes, provider
   credentials and raw receipts in private storage.
3. Restart the dashboard. Verify both exact mappings and require fresh provider
   turns and fresh guest authentication before dispatch. Revoke one binding,
   then verify the revoked route, a replay, and a crossed identity or endpoint
   dispatch zero input while the other route can still read its workspace.
4. Have the owner run the two guest workflows from the dashboard. Verify
   overlap, the API-first and explicit no-write fallback rules, both exact saved
   results after reopen, and normal use of the Mac pointer during the run.
