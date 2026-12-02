(() => {
  const labels = {
    ready: "Chat attached. Start to check its assigned browser.",
    queued: "Waiting for the assigned chat.",
    checking: "Running the API-first fixture in the assigned workspace.",
    stopping: "Stopping this run. An action already sent may finish.",
    stopped: "Run ended. Verify the saved result to see what was retained.",
    stop_unconfirmed: "The end of this run is unconfirmed. Check its saved result when available.",
    passed: "Exact saved result verified.",
    recheck_saved: "Use Verify saved result to check what this guest retained.",
    inconclusive: "Finished without verifying a save. Check the persisted result before retrying.",
    unavailable: "The assigned chat is unavailable.",
    unknown: "Run outcome unknown. Inspect the persisted result before reopening the dashboard.",
  };
  let token = "";
  let refreshing = false;
  let savingEvidence = false;
  let evidenceRejected = false;
  let sendingPair = false;
  let pairRejected = false;
  const runPair = document.getElementById("browser-run-pair");
  const runBoth = document.getElementById("browser-run-both");
  const pairRunResult = document.getElementById("browser-pair-run-state");
  const fusionInventory = document.getElementById("browser-fusion-inventory");
  const checkStartup = document.getElementById("browser-check-startup");
  const startupResult = document.getElementById("browser-startup-state");
  let checkingStartup = false;
  const admissionTimeout = fusionInventory ? 20000 : 4000;
  const inventoryLabels = {
    matched: "expected powered-on VM and guest address matched",
    vm_config_unavailable: "selected VM configuration is missing or inaccessible",
    vm_not_registered: "selected VM is missing from Fusion inventory",
    ambiguous_vm_identity: "registered VM identity is ambiguous",
    vm_not_powered_on: "selected VM is powered off, paused or suspended",
    guest_address_mismatch: "VM guest address does not match the enrolled route",
    assignment_changed: "Fusion registration changed after this run was requested",
    tls_unverified: "Fusion API certificate could not be verified",
    access_refused: "Fusion API denied access",
    invalid_response: "Fusion API returned an invalid response",
    api_unavailable: "Fusion API unavailable",
    configuration_unavailable: "approved inventory configuration unavailable",
    unconfigured: "no enrolled guest",
    not_selected: "inventory check off",
  };
  const startupGuestLabels = {
    verified: "authenticated worker verified",
    tls_material_unavailable: "restore this lane's approved TLS files and check startup again",
    tls_unverified: "check the guest TLS certificate",
    client_material_missing: "guest client certificate is missing",
    client_certificate_requirement_unverified: "guest client certificate requirement is unverified",
    owned_capability_unverified: "worker identity or fixture status is unverified",
    unreachable: "worker is unreachable",
    aliased_guest_session: "both routes reported one worker session",
  };
  const startupChatLabels = {
    attached_idle: "assigned chat attached and idle",
    attached_busy: "assigned chat is busy",
    unattached: "attach the assigned chat",
  };
  const saveEvidence = document.getElementById("browser-save-evidence");
  const evidenceResult = document.getElementById("browser-evidence-state");
  const saveMixed = document.getElementById("browser-save-mixed");
  const mixedResult = document.getElementById("browser-mixed-state");
  let savingMixed = false;
  let mixedRejected = false;
  const hostPointer = document.getElementById("host-pointer-panel") ? {
    start: document.getElementById("host-pointer-start"), hold: document.getElementById("host-pointer-hold"),
    marker: document.getElementById("host-pointer-marker"), save: document.getElementById("host-pointer-save"),
    result: document.getElementById("host-pointer-result"), attempt: "", before: null, press: null,
    held: null, pulses: null, busy: false, saved: false,
  } : null;
  const checkReopen = document.getElementById("browser-check-reopen");
  const reopenResult = document.getElementById("browser-reopen-state");
  const reopenClock = document.getElementById("browser-reopen-clock");
  const reopenBoots = document.getElementById("browser-reopen-boots");
  const reopenFusion = document.getElementById("browser-reopen-fusion");
  let checkingReopen = false;
  const reopenLabels = {
    verified: "Original chat pairing restored and exact saved result verified",
    binding_unconfirmed: "Original chat pairing could not be verified",
    readback_unconfirmed: "Exact saved result could not be verified",
    aliased_guest_session: "Both routes reported the same guest session",
    fusion_assignment_changed: "Fusion guest assignment differs from the saved run",
    fusion_unconfirmed: "Current Fusion guest assignment could not be verified",
    fusion_capture_unconfirmed: "The saved run has no authenticated Fusion guest assignment",
  };
  const evidenceLabels = {
    waiting: "Both coordinate runs need a saved result, input holds and clock records.",
    ready: "Paired input records are ready to save.",
    saving: "Checking the current paired results before saving.",
    unconfirmed: "Could not confirm the write. Inspect the evidence directory.",
  };
  const lanes = ["alpha", "beta"].map(name => ({
    name,
    button: document.getElementById(`browser-run-${name}`),
    stop: document.getElementById(`browser-stop-${name}`),
    retry: document.getElementById(`browser-retry-${name}`),
    result: document.getElementById(`browser-state-${name}`),
    read: document.getElementById(`browser-read-${name}`),
    readResult: document.getElementById(`browser-read-state-${name}`),
    sending: false,
    stopping: false,
    retrying: false,
    retryNotice: "",
    rejected: false,
    reading: false,
    readExpiry: 0,
    refreshing: false,
    guestVerified: false,
    workflow: null,
  }));
  const pairings = lanes.flatMap(({name}) => {
    const approve = document.getElementById(`browser-pair-${name}`);
    if (!approve) return [];
    return [{name, approve, attach: document.getElementById(`browser-attach-${name}`),
      revoke: document.getElementById(`browser-revoke-${name}`),
      result: document.getElementById(`browser-pairing-${name}`), revision: "", busy: false, rejected: false}];
  });
  const pairingLabels = {
    approval_needed: "The configured route needs owner approval.",
    attached: "The approved chat is attached to this workspace.",
    saved_attach: "Pairing saved. Reconnect this chat to its workspace.",
    updating: "Updating the configured pairing.",
    unavailable: "The configured pairing is unavailable.",
  };

  function updateLaneControls(lane) {
    const current = lane.workflow;
    const ready = Boolean(token) && lane.guestVerified;
    lane.button.disabled = lane.sending || !ready || current?.can_check !== true;
    lane.stop.disabled = lane.stopping || !token || current?.can_stop !== true;
    lane.retry.disabled = lane.retrying || !token || current?.can_retry !== true;
    let label = labels[current?.state] ?? labels.unavailable;
    if (!token) label = "Owner workflow status unavailable.";
    else if (!lane.guestVerified && current?.state === "ready") label = "The assigned guest status is unavailable.";
    else if (lane.rejected && current?.state === "ready") label = "Run declined. Check the assigned guest and its browser service.";
    else if (current?.can_retry && lane.retryNotice) label = lane.retryNotice;
    lane.result.textContent = label;
    lane.read.disabled = lane.reading || !ready || current?.can_read_saved !== true;
    if (!lane.reading && (!ready || current?.can_read_saved !== true || Date.now() >= lane.readExpiry)) {
      lane.readResult.textContent = "";
    }
    runPair.disabled = runBoth.disabled = sendingPair || lanes.some(other => other.button.disabled);
  }

  async function refreshLane(lane) {
    if (lane.refreshing) return;
    lane.refreshing = true;
    let guest = {source:"guest_status", workspaces:{[lane.name]:"unavailable"}};
    try {
      const response = await fetch(`/browser-lane-${lane.name}`, {cache:"no-store", signal:AbortSignal.timeout(4000)});
      if (!response.ok) throw new Error("Workspace unavailable");
      const state = await response.json();
      if (state.guest?.source !== "guest_status" || !Object.hasOwn(state.guest.workspaces ?? {}, lane.name)) {
        throw new Error("Workspace status did not match");
      }
      guest = state.guest;
      lane.workflow = state.workflow;
    } catch {
      lane.workflow = null;
    } finally {
      lane.refreshing = false;
    }
    lane.guestVerified = guest.workspaces[lane.name] === "verified";
    updateLaneControls(lane);
    renderStatus(guest, lane.name);
  }

  async function refreshControls() {
    if (refreshing) return;
    refreshing = true;
    try {
      const response = await fetch("/browser-controls", {cache:"no-store", signal:AbortSignal.timeout(4000)});
      if (!response.ok) throw new Error("Unavailable");
      const state = await response.json();
      token = state.token;
      if (checkStartup) checkStartup.disabled = checkingStartup || !token;
      if (fusionInventory) {
        const inventory = state.fusion_inventory;
        fusionInventory.textContent = inventory
          ? `Last Fusion check. Alpha: ${inventoryLabels[inventory.alpha] ?? "unverified"}. Beta: ${inventoryLabels[inventory.beta] ?? "unverified"}.`
          : "Fusion routes will be checked when a run is requested.";
      }
      updateHostPointer();
      if (checkReopen) checkReopen.disabled = checkingReopen || !token;
      for (const lane of lanes) updateLaneControls(lane);
      const boots = state.paired_linux_boots;
      const bootLabel = boots === "same_boot" ? "Paired run declined. Both routes reported the same Linux boot."
        : boots === "distinct_boots" ? "Distinct Linux boots reported at the paired admission check."
        : boots === "unconfirmed" && state.paired_boot_proof_required ? "Paired run declined. Separate Linux boots could not be verified."
        : "";
      pairRunResult.textContent = state.paired_input_waiting ? "Waiting for the other authorized input batch."
        : bootLabel || (pairRejected ? "Paired run could not be confirmed. Check both workspace states." : "");
      if (saveEvidence) {
        const evidence = state.evidence;
        saveEvidence.disabled = savingEvidence || evidence?.state !== "ready";
        evidenceResult.textContent = evidence?.state === "saved" ? `Saved ${evidence.file} in the evidence directory.`
          : evidenceRejected && evidence?.state !== "unconfirmed" ? "Could not save current paired input evidence."
          : evidenceLabels[evidence?.state] ?? "Evidence status unavailable.";
      }
      if (saveMixed) {
        const mixed = state.mixed_evidence;
        saveMixed.disabled = savingMixed || mixed?.state !== "ready";
        mixedResult.textContent = mixed?.state === "saved" ? `Saved ${mixed.file} in the evidence directory.`
          : mixedRejected && mixed?.state !== "unconfirmed" ? "Could not save both current mixed results."
          : mixed?.state === "ready" ? "Both mixed results are ready to save."
          : mixed?.state === "unconfirmed" ? "Could not confirm the write. Inspect the evidence directory."
          : "";
      }
      for (const pairing of pairings) {
        const details = state.pairings?.[pairing.name];
        pairing.revision = details?.revoke_token ?? "";
        pairing.approve.disabled = pairing.busy || details?.state !== "approval_needed";
        pairing.attach.disabled = pairing.busy || details?.state !== "saved_attach";
        pairing.revoke.disabled = pairing.busy || !pairing.revision;
        pairing.result.textContent = pairing.rejected ? "The pairing action was declined. Verify the selected account and guest."
          : pairingLabels[details?.state] ?? pairingLabels.unavailable;
      }
    } catch {
      token = "";
      if (checkStartup) checkStartup.disabled = true;
      if (fusionInventory) fusionInventory.textContent = "Fusion inventory status unavailable.";
      updateHostPointer();
      if (checkReopen) checkReopen.disabled = true;
      for (const lane of lanes) updateLaneControls(lane);
      if (saveEvidence) {
        saveEvidence.disabled = true;
        evidenceResult.textContent = "Evidence status unavailable.";
      }
      if (saveMixed) saveMixed.disabled = true;
      for (const pairing of pairings) {
        pairing.approve.disabled = pairing.attach.disabled = pairing.revoke.disabled = true;
        pairing.result.textContent = pairingLabels.unavailable;
      }
    } finally {
      refreshing = false;
    }
  }

  function post(path, {headers = {}, timeout = 4000, body} = {}) {
    return fetch(path, {
      method:"POST", headers:{"X-Owner-Action":token, ...headers}, body, signal:AbortSignal.timeout(timeout),
    });
  }

  checkStartup?.addEventListener("click", async () => {
    if (!token || checkingStartup || checkStartup.disabled) return;
    checkingStartup = checkStartup.disabled = true;
    startupResult.textContent = "Checking startup.";
    try {
      const response = await post("/browser-check-startup", {timeout:20000});
      if (!response.ok) throw new Error("Startup check unavailable");
      const {workspaces} = await response.json();
      startupResult.textContent = lanes.map(({name}) => {
        const lane = workspaces[name];
        const label = name === "alpha" ? "Alpha" : "Beta";
        if (lane.guest === "unconfigured") return `${label}: guest route unconfigured.`;
        return `${label}: Fusion ${inventoryLabels[lane.fusion] ?? "unverified"}. ` +
          `Guest: ${startupGuestLabels[lane.guest] ?? "worker status unverified"}. ` +
          `Codex: ${startupChatLabels[lane.chat] ?? "pairing unavailable"}.`;
      }).join(" ");
    } catch {
      startupResult.textContent = "Startup check unavailable. Check the private guest route configuration.";
    } finally {
      checkingStartup = false;
      checkStartup.disabled = !token;
    }
  });

  function updateHostPointer() {
    if (!hostPointer) return;
    const {start, hold, marker, save, attempt, busy, saved, held} = hostPointer;
    start.disabled = !token || busy || Boolean(attempt);
    hold.disabled = marker.disabled = !token || busy || saved || !attempt;
    save.disabled = hold.disabled || !held || marker.value !== "owner-pointer-ok";
  }

  if (hostPointer) {
    const host = hostPointer;
    const clock = (offset = performance.now()) => Math.floor((performance.timeOrigin + offset) * 1000);
    async function sample(action, press = "") {
      const before = clock();
      const response = await post(`/browser-host-${action}`, {
        headers:{"X-Owner-Host-Check":host.attempt, "X-Owner-Host-Press":press},
      });
      if (!response.ok) throw new Error("Host clock unavailable");
      const value = await response.json();
      return {attempt:value.attempt, bracket:[before, value.clock_us, clock()], tag:value.tag};
    }
    async function observePress(press) {
      while (host.press === press && press.observations.length < 2400) {
        try {
          const {bracket, tag} = await sample("pulse", press.nonce);
          if (host.press === press) press.observations.push([...bracket, tag]);
        } catch {
          return;
        }
        await new Promise(resolve => setTimeout(resolve, 50));
      }
    }
    host.start.addEventListener("click", async () => {
      if (host.start.disabled) return;
      host.busy = true;
      updateHostPointer();
      try {
        const {attempt, bracket} = await sample("start");
        host.attempt = attempt;
        host.before = bracket;
        host.result.textContent = "Host check started.";
      } catch {
        host.result.textContent = "Could not start the host check.";
      } finally {
        host.busy = false;
        updateHostPointer();
      }
    });
    host.hold.addEventListener("pointerdown", event => {
      if (host.hold.disabled || host.press || !event.isTrusted || !event.isPrimary || event.button !== 0) return;
      host.held = host.pulses = null;
      const press = {
        id:event.pointerId, start:clock(event.timeStamp), nonce:crypto.randomUUID().replaceAll("-", ""), observations:[],
      };
      host.press = press;
      host.hold.setPointerCapture(event.pointerId);
      updateHostPointer();
      void observePress(press);
    });
    host.hold.addEventListener("pointerup", event => {
      if (!event.isTrusted || host.press?.id !== event.pointerId) return;
      const end = clock(event.timeStamp);
      host.held = [host.press.start, end];
      const confirmed = host.press.observations.filter(row => row[0] >= host.press.start && row[2] < end);
      host.pulses = confirmed.length >= 2 ? {press:host.press.nonce, pulses:[confirmed[0], confirmed.at(-1)]} : null;
      host.press = null;
      updateHostPointer();
    });
    host.hold.addEventListener("lostpointercapture", () => { host.press = null; });
    host.marker.addEventListener("input", updateHostPointer);
    host.save.addEventListener("click", async () => {
      if (host.save.disabled) return;
      host.busy = true;
      updateHostPointer();
      try {
        const {bracket} = await sample("sample");
        const response = await post("/browser-host-save", {
          headers:{"Content-Type":"application/json", "X-Owner-Host-Check":host.attempt},
          body:JSON.stringify({marker:host.marker.value, before:host.before, after:bracket, hold:host.held,
            ...host.pulses}),
        });
        if (!response.ok) throw new Error("Host check unavailable");
        const result = await response.json();
        if (result.marker_verified !== true) throw new Error("Host readback unavailable");
        host.saved = true;
        host.result.textContent = `Saved ${result.file} and verified the host test marker.`;
      } catch {
        host.result.textContent = "Could not verify the saved host check.";
      } finally {
        host.busy = false;
        updateHostPointer();
      }
    });
  }

  for (const pairing of pairings) {
    for (const [operation, button] of [["pair", pairing.approve], ["attach", pairing.attach], ["revoke", pairing.revoke]]) {
      button.addEventListener("click", async () => {
        if (!token || pairing.busy || button.disabled) return;
        pairing.busy = pairing.approve.disabled = pairing.attach.disabled = pairing.revoke.disabled = true;
        pairing.rejected = false;
        pairing.result.textContent = pairingLabels.updating;
        try {
          const response = await post(`/browser-${operation}-${pairing.name}`, {
            headers: {"X-Owner-Pairing-Revision":pairing.revision}, timeout:90000,
          });
          pairing.rejected = !response.ok;
        } catch {
          pairing.rejected = true;
        } finally {
          pairing.busy = false;
          await refreshControls();
          void refreshLane(lanes.find(lane => lane.name === pairing.name));
        }
      });
    }
  }

  for (const lane of lanes) {
    lane.button.addEventListener("click", async () => {
      if (!token || lane.sending || lane.button.disabled) return;
      lane.sending = lane.button.disabled = true;
      lane.rejected = false;
      try {
        lane.rejected = !(await post(`/browser-run-${lane.name}`, {timeout:admissionTimeout})).ok;
      } catch {
        lane.rejected = true;
      } finally {
        lane.sending = false;
        await refreshLane(lane);
      }
    });
    lane.stop.addEventListener("click", async () => {
      if (!token || lane.stop.disabled) return;
      lane.stopping = lane.stop.disabled = true;
      try {
        const headers = {"X-Owner-Run":lane.workflow?.run_request ?? ""};
        if (!(await post(`/browser-stop-${lane.name}`, {headers})).ok) throw new Error("Stop unavailable");
      } catch {
        lane.result.textContent = "Stop could not be confirmed. Check the current run state.";
      } finally {
        lane.stopping = false;
        await refreshLane(lane);
      }
    });
    lane.retry.addEventListener("click", async () => {
      if (!token || lane.retry.disabled) return;
      lane.retrying = lane.retry.disabled = true;
      lane.retryNotice = "";
      try {
        const headers = {"X-Owner-Run":lane.workflow?.run_request ?? ""};
        const response = await post(`/browser-retry-${lane.name}`, {headers, timeout:admissionTimeout});
        if (!response.ok) throw new Error("Retry unavailable");
        const {state} = await response.json();
        if (state === "fresh_worker_required") lane.retryNotice = "Restart this guest worker before running again.";
        else if (state !== "queued") lane.retryNotice = "Could not verify a blank fixture in this workspace.";
      } catch {
        lane.retryNotice = "Could not start a fresh run. Check this workspace's current status.";
      } finally {
        lane.retrying = false;
        await refreshLane(lane);
      }
    });
    lane.read.addEventListener("click", async () => {
      if (!token || lane.read.disabled) return;
      lane.reading = lane.read.disabled = true;
      lane.readResult.textContent = "Reading the saved result.";
      try {
        const response = await post(`/browser-read-${lane.name}`);
        if (!response.ok) throw new Error("Readback unavailable");
        const {readback} = await response.json();
        if (readback !== "exact" && readback !== "unverified") throw new Error("Invalid readback");
        lane.readResult.textContent = readback === "exact"
          ? "Readback confirmed the exact saved result."
          : "The guest did not report an exact saved result.";
      } catch {
        lane.readResult.textContent = "Saved result unavailable. Check the assigned guest and chat pairing.";
      } finally {
        lane.readExpiry = Date.now() + 10000;
        lane.reading = false;
        await refreshLane(lane);
      }
    });
  }
  for (const [button, path] of [[runPair, "/browser-run-pair"], [runBoth, "/browser-run-both"]]) {
    button.addEventListener("click", async () => {
      if (!token || button.disabled) return;
      sendingPair = runPair.disabled = runBoth.disabled = true;
      pairRejected = false;
      pairRunResult.textContent = "";
      try {
        if (!(await post(path, {timeout:admissionTimeout})).ok) throw new Error("Two-workspace run unavailable");
      } catch {
        pairRejected = true;
        pairRunResult.textContent = "The run could not be confirmed. Check both workspace states.";
      } finally {
        sendingPair = false;
        for (const lane of lanes) void refreshLane(lane);
        await refreshControls();
      }
    });
  }
  saveEvidence?.addEventListener("click", async () => {
    if (!token || savingEvidence || saveEvidence.disabled) return;
    savingEvidence = saveEvidence.disabled = true;
    evidenceRejected = false;
    try {
      evidenceRejected = !(await post("/browser-evidence", {timeout:admissionTimeout})).ok;
    } catch {
      evidenceRejected = true;
    } finally {
      savingEvidence = false;
      await refreshControls();
    }
  });
  saveMixed?.addEventListener("click", async () => {
    if (!token || savingMixed || saveMixed.disabled) return;
    savingMixed = saveMixed.disabled = true;
    mixedRejected = false;
    try {
      mixedRejected = !(await post("/browser-mixed-evidence", {timeout:admissionTimeout})).ok;
    } catch {
      mixedRejected = true;
    } finally {
      savingMixed = false;
      await refreshControls();
    }
  });
  checkReopen?.addEventListener("click", async () => {
    if (!token || checkingReopen || checkReopen.disabled) return;
    checkingReopen = checkReopen.disabled = true;
    reopenResult.textContent = "Checking the original pairings and saved results.";
    if (reopenClock) reopenClock.textContent = "";
    if (reopenBoots) reopenBoots.textContent = "";
    if (reopenFusion) reopenFusion.textContent = "";
    try {
      const response = await post("/browser-check-reopen", {timeout:admissionTimeout});
      if (!response.ok) throw new Error("Reopen check unavailable");
      const {workspaces, timing_review: timing, paired_linux_boots: boots, paired_fusion_assignments: fusion} = await response.json();
      reopenResult.textContent = lanes.map(({name}) => {
        const label = reopenLabels[workspaces?.[name]] ?? "Verification unavailable";
        return `${name === "alpha" ? "Alpha" : "Beta"} · ${label}.`;
      }).join(" ");
      if (reopenBoots) {
        const labels = {
          distinct_boots: "Both routes reported distinct Linux boots after reopening.",
          same_boot: "Both routes reported the same Linux boot after reopening.",
          unconfirmed: "Separate Linux boots could not be verified after reopening.",
          capture_unconfirmed: "The original capture has no verified paired boot comparison.",
        };
        reopenBoots.textContent = labels[boots] ?? "";
      }
      if (reopenFusion) {
        const labels = {
          matched: "Both original Fusion VM assignments were verified.",
          assignment_changed: "A Fusion VM assignment differs from the saved run.",
          unconfirmed: "The current Fusion VM assignments could not be verified.",
          capture_unconfirmed: "The original capture has no authenticated Fusion assignments.",
        };
        reopenFusion.textContent = labels[fusion] ?? "";
      }
      if (reopenClock) {
        if (!timing) {
          const fusionBlocked = fusion && fusion !== "matched" && fusion !== "not_checked";
          reopenClock.textContent = fusionBlocked ? "Saved timing withheld pending verification of the original Fusion assignments."
            : lanes.every(({name}) => workspaces?.[name] === "verified")
              ? "Saved timing withheld pending verification of separate guest boots."
              : "Saved timing withheld until both original pairings and results are verified.";
        } else if (timing.provenance === "paired_browser_mixed_workflow") {
          const method = lane => timing.methods[lane] === "api" ? "API save" : "cursor fallback";
          const overlap = timing.controller_workflow_overlap_us / 1000;
          reopenClock.textContent = `Alpha used ${method("alpha")}. Beta used ${method("beta")}. ` +
            (overlap > 0 ? `Controller workflow intervals overlapped by ${overlap} ms.`
              : "Controller workflow intervals did not overlap.");
        } else {
          const headline = timing.provenance === "paired_browser_input_review"
            ? "Saved paired browser clock review."
            : timing.controller_observed_overlap_us ? "Saved input observations." : "Saved guest timing unconfirmed.";
          reopenClock.textContent = headline + describeInputTiming(timing);
        }
      }
    } catch {
      reopenResult.textContent = "Reopen check unavailable. Check the paired capture and current owner session.";
    } finally {
      checkingReopen = false;
      checkReopen.disabled = !token;
    }
  });
  for (const lane of lanes) {
    void refreshLane(lane);
    setInterval(() => void refreshLane(lane), 1000);
  }
  void refreshControls();
  setInterval(refreshControls, 1000);
})();
