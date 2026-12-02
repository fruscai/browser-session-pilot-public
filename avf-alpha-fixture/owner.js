const start = document.getElementById("avf-start");
const input = document.getElementById("avf-input");
const mixedInput = document.getElementById("avf-input-mixed");
const manualPair = document.getElementById("avf-manual-pair");
const reopen = document.getElementById("avf-reopen");
const overlapStatus = document.getElementById("avf-overlap");
const statusText = document.getElementById("source");
const summary = document.getElementById("acceptance-summary");
const workspaces = document.getElementById("workspaces");
const template = document.getElementById("workspace");
const cards = ["alpha", "beta"].map(name => {
  const card = template.content.cloneNode(true);
  card.querySelector("h2").textContent = name === "alpha" ? "Alpha" : "Beta";
  for (const button of card.querySelectorAll("button")) button.hidden = true;
  const launch = card.querySelector('button[data-action="Launch"]');
  launch.id = "avf-start-" + name;
  launch.disabled = true;
  launch.textContent = "Launch " + (name === "alpha" ? "Alpha" : "Beta");
  launch.addEventListener("click", () => void action("/start-" + name));
  const article = card.querySelector("article");
  const nativeLabel = document.createElement("dt");
  nativeLabel.textContent = "Native Computer Use";
  const nativeStatus = document.createElement("dd");
  nativeStatus.textContent = "Codex attachment unverified";
  const fixtureLabel = document.createElement("dt");
  fixtureLabel.textContent = "Synthetic chat pairing";
  const fixtureValue = document.createElement("dd");
  fixtureLabel.hidden = fixtureValue.hidden = true;
  article.querySelector("dl").append(nativeLabel, nativeStatus, fixtureLabel, fixtureValue);
  const fixturePair = document.createElement("button");
  fixturePair.type = "button";
  fixturePair.id = "avf-fixture-pair-" + name;
  fixturePair.hidden = fixturePair.disabled = true;
  const check = document.createElement("button");
  check.type = "button";
  check.id = "avf-check-codex-" + name;
  check.textContent = "Check Codex route";
  check.hidden = check.disabled = true;
  check.addEventListener("click", () => {
    if (!check.disabled) void action("/check-codex-" + name);
  });
  const run = document.createElement("button");
  run.type = "button";
  run.id = "avf-input-" + name;
  run.disabled = true;
  run.textContent = "Run " + (name === "alpha" ? "Alpha" : "Beta") + " input";
  run.addEventListener("click", () => void action("/input-" + name));
  const resume = document.createElement("button");
  resume.type = "button";
  resume.id = "avf-reopen-" + name;
  resume.disabled = resume.hidden = true;
  resume.textContent = "Reopen " + (name === "alpha" ? "Alpha" : "Beta");
  resume.addEventListener("click", () => void action("/reopen-" + name));
  const manual = document.createElement("fieldset");
  manual.hidden = true;
  const pointStatus = document.createElement("p");
  const label = document.createElement("label");
  const marker = document.createElement("input");
  marker.id = "avf-marker-" + name;
  marker.autocomplete = "off";
  marker.spellcheck = false;
  marker.maxLength = 40;
  label.htmlFor = marker.id;
  label.textContent = "Type “" + name + " private guest input”";
  const apply = document.createElement("button");
  apply.type = "button";
  apply.id = "avf-manual-" + name;
  apply.textContent = "Run selected guest input";
  apply.disabled = true;
  const frame = article.querySelector("[data-frame]");
  const controls = {article, launch, run, resume, check, manual, pointStatus, marker, apply, frame,
                    fixtureLabel, fixtureValue, fixturePair, point:null, lane:null};
  fixturePair.addEventListener("click", () => {
    if (!fixturePair.disabled) void action("/fixture-" + (controls.lane.fixture_chat ? "revoke-" : "pair-") + name);
  });
  frame.addEventListener("click", event => {
    const lane = controls.lane;
    if (!lane?.input_ready || !lane.capture_id || !frame.complete || frame.naturalWidth !== 640) return;
    const rect = frame.getBoundingClientRect();
    const x = Math.floor(640 * (event.clientX - rect.left) / rect.width);
    const y = Math.floor(480 * (event.clientY - rect.top) / rect.height);
    if (x < 0 || x >= 640 || y < 0 || y >= 480) return;
    controls.point = {x, y, capture_id:lane.capture_id};
    showManual(controls);
  });
  marker.addEventListener("input", () => showManual(controls));
  apply.addEventListener("click", () => {
    if (!apply.disabled) void action("/manual-" + name, manualPayload(controls));
  });
  manual.append(pointStatus, label, marker, apply);
  article.append(run, resume, check, fixturePair, manual);
  workspaces.append(card);
  return controls;
});
summary.textContent = "Native testing requires two independently attached Codex Computer Use desktops with Chromium.";
let token = "";
let acting = false;
const captions = {
  idle: "Apple Virtualization fixture ready to launch.",
  booting: "Preparing the requested guests and waiting for authenticated frames.",
  single_ready: "One workspace is ready. Use it now or launch the other workspace.",
  ready: "Both live guests have returned authenticated frames. Run a lane or run the pair.",
  input: "Checking guest APIs and running each requested lane.",
  awaiting_reopen: "A saved workspace is ready to reopen.",
  reopening: "Starting a fresh guest session for the requested workspace.",
  passed: "Both saved markers verified again after guest restart. Both guests stopped.",
  partial: "A workspace verified its saved result after restart. Check each result below.",
  failed: "Paired fixture did not complete. Inspect the local run before retrying.",
};
const checkCaptions = {
  ready: "Ready for a Codex status check.",
  queued: "Codex status check queued.",
  checking: "Waiting for Codex to read guest status.",
  passed: "Codex verified the running guest.",
  inconclusive: "Codex did not verify running guest status.",
  unknown: "Check outcome unknown. Reopen before trying again.",
  unavailable: "Codex status check unavailable. Verify the live guest and chat pairing.",
};

function manualPayload({point, marker}) {
  return {...point, text:marker.value};
}

function showManual({lane, manual, pointStatus, marker, apply, frame, point}) {
  const available = Boolean(lane?.input_ready && lane.capture_id);
  const selected = available && point?.capture_id === lane.capture_id;
  manual.hidden = !available;
  frame.style.cursor = available ? "crosshair" : "";
  pointStatus.textContent = selected ? `Selected point (${point.x}, ${point.y})` : "Click the guest text field in its live image.";
  apply.disabled = acting || !selected || marker.value !== lane.name + " private guest input";
  if (manualPair) {
    manualPair.hidden = !cards.every(card => card.lane?.input_ready && card.lane.capture_id);
    manualPair.disabled = acting || cards.some(card => card.apply.disabled);
  }
}

function show(state) {
  token = state.token;
  start.disabled = acting || state.stage !== "idle";
  input.disabled = acting || !state.pair_ready;
  if (mixedInput) mixedInput.disabled = acting || !state.pair_ready;
  reopen.disabled = acting || !(state.pair_reopen_ready ?? (state.stage === "awaiting_reopen"));
  statusText.textContent = captions[state.stage] ?? "Guest state unavailable.";
  const overlap = state.paired_input_overlap;
  overlapStatus.hidden = !overlap;
  if (overlap?.state === "verified") {
    const {pointer, keyboard} = overlap.lower_bound_ms;
    overlapStatus.textContent = `Guest overlap verified. Pointer at least ${pointer} ms. Keyboard at least ${keyboard} ms.`;
  } else if (overlap) {
    overlapStatus.textContent = overlap.state === "pending"
      ? "Waiting for both guest input hold receipts." : "Paired guest input overlap unconfirmed.";
  }
  for (const [index, lane] of state.lanes.entries()) {
    const controls = cards[index];
    const {article:card, launch, run, resume, check, frame, fixtureLabel, fixtureValue, fixturePair} = controls;
    controls.lane = lane;
    launch.hidden = typeof lane.launch_ready !== "boolean";
    launch.disabled = acting || !lane.launch_ready;
    run.disabled = acting || !lane.input_ready;
    resume.hidden = typeof lane.reopen_ready !== "boolean";
    resume.disabled = acting || !lane.reopen_ready;
    const field = (key, value) => card.querySelector('[data-field="' + key + '"]').textContent = value;
    const guestFrame = lane.capture_current ? "Live custom guest display" : "Saved custom guest display";
    field("display", lane.frame ? guestFrame : "Waiting for guest frame");
    const provider = state.provider_status;
    let pairing = "Authenticated chat pairing unverified";
    if (provider?.state === "connected" && provider.workspaces?.includes(lane.name)) {
      pairing = provider.recent_status_reads?.includes(lane.name)
        ? "Recent paired Codex status request verified."
        : "Codex route loaded for status.";
    }
    const routeCheck = state.provider_checks?.[lane.name];
    check.hidden = !routeCheck;
    check.disabled = acting || routeCheck?.can_check !== true;
    if (routeCheck) pairing = checkCaptions[routeCheck.state] ?? checkCaptions.unavailable;
    field("pairing", pairing);
    fixtureLabel.hidden = fixtureValue.hidden = fixturePair.hidden = !state.fixture_pairing_enabled;
    fixtureValue.textContent = lane.fixture_chat ? lane.fixture_chat + " paired to this workspace" : "Unpaired test chat";
    fixturePair.textContent = lane.fixture_chat ? "Revoke test chat pairing" : "Pair test chat";
    fixturePair.disabled = acting || !state.fixture_pairing_enabled;
    field("cursor", lane.input_ready ? "Custom guest input ready" : "Custom guest input unavailable");
    let lifecycle = "Not launched";
    if (lane.failed) lifecycle = "Guest workflow failed";
    else if (lane.running) lifecycle = "Guest running";
    else if (lane.reopening ?? (state.stage === "reopening")) lifecycle = "Reopening guest";
    else if (lane.saved) lifecycle = "Guest stopped";
    else if (lane.launch_expired) lifecycle = "Launch window expired";
    else if (lane.starting || (lane.launch_requested ?? (state.stage !== "idle"))) lifecycle = "Starting guest";
    field("lifecycle", lifecycle);
    field("mode", lane.api_save_verified ? "Saved through the guest API" :
      lane.api_no_write_verified ? "API declined without writing → guest GUI" : "Apple Virtualization");
    let receipt = "Pending";
    if (lane.reopened_verified) receipt = "Exact marker verified after restart";
    else if (lane.reopen_failed) receipt = "Saved marker verified · reopen failed";
    else if (lane.reopen_expired) receipt = "Saved marker verified · reopen window expired";
    else if (lane.saved) receipt = "Exact marker read back via guest API";
    else if (lane.retained_result) receipt = "Prior run · saved result verified after guest restart";
    else if (lane.archive_failed) receipt = "Retained result unavailable";
    field("receipt", receipt);
    const result = lane.retained_result;
    let detail = "";
    if (result) {
      const label = lane.reopened_verified && !lane.archive_failed ? "Retained result" : "Prior retained result";
      detail = label + " · " + result.marker + " · " + new Date(result.verified_ms).toLocaleString();
    }
    if (lane.archive_failed) detail += (detail ? " · " : "") + "Receipt storage unavailable";
    card.querySelector("output").textContent = detail;
    frame.hidden = !lane.frame;
    if (lane.frame) {
      frame.src = "data:image/png;base64," + lane.frame;
      frame.alt = lane.name + " authenticated guest capture";
    } else {
      frame.removeAttribute("src");
    }
    card.querySelector("[data-frame-status]").textContent = lane.capture_current
      ? "Current guest capture · " + new Date(lane.captured_ms).toLocaleTimeString()
      : lane.frame ? "Saved guest capture" : lane.running ? "Waiting for a fresh guest capture" : "Display unavailable";
    showManual(controls);
  }
}

async function refresh() {
  try {
    const response = await fetch("/status", {cache:"no-store", signal:AbortSignal.timeout(5000)});
    if (!response.ok) throw new Error("Unavailable");
    show(await response.json());
  } catch {
    token = "";
    start.disabled = input.disabled = reopen.disabled = true;
    if (mixedInput) mixedInput.disabled = true;
    statusText.textContent = "Owner status unavailable.";
    overlapStatus.hidden = true;
    for (const card of cards) {
      const {frame, launch, run, resume, check, fixturePair, fixtureValue} = card;
      card.lane = null;
      frame.hidden = true;
      launch.disabled = run.disabled = resume.disabled = check.disabled = true;
      fixturePair.disabled = true;
      fixtureValue.textContent = "Synthetic pairing status unavailable";
      showManual(card);
    }
  }
}

async function action(route, payload) {
  if (!token || acting) return;
  acting = true;
  start.disabled = input.disabled = reopen.disabled = true;
  if (mixedInput) mixedInput.disabled = true;
  try {
    for (const {launch, run, resume, check, apply, fixturePair} of cards) {
      launch.disabled = run.disabled = resume.disabled = check.disabled = apply.disabled = fixturePair.disabled = true;
    }
    if (manualPair) manualPair.disabled = true;
    const headers = {"X-AVF-Action":token};
    if (payload) headers["Content-Type"] = "application/json";
    const response = await fetch(route, {method:"POST", headers, body:payload && JSON.stringify(payload)});
    if (!response.ok) throw new Error("Rejected");
  } catch {
    statusText.textContent = "Owner action was not accepted.";
  } finally {
    acting = false;
    await refresh();
  }
}
start.addEventListener("click", () => void action("/start"));
input.addEventListener("click", () => void action("/input"));
mixedInput?.addEventListener("click", () => void action("/input-mixed"));
manualPair?.addEventListener("click", () => {
  if (!manualPair.disabled) {
    const choices = Object.fromEntries(cards.map(card => [card.lane.name, manualPayload(card)]));
    void action("/manual-pair", choices);
  }
});
reopen.addEventListener("click", () => void action("/reopen"));
void refresh();
setInterval(refresh, 1000);
