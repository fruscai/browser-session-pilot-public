import assert from 'node:assert/strict';
import { setTimeout as delay } from 'node:timers/promises';

const [port, origin, mode] = process.argv.slice(2);
assert.match(port, /^[0-9]+$/);
assert.match(origin, /^http:\/\/127\.0\.0\.1:[0-9]+$/);
assert.ok(mode === undefined || ['browser', 'browser-evidence', 'browser-read', 'browser-reopen', 'browser-reopen-revoked', 'clock-review',
  'host-clock-review', 'host-clock-late', 'host-clock-rejected',
  'host-controller-review',
  'boot-shared', 'browser-reopen-shared-boot', 'fusion-crossed', 'browser-reopen-fusion-changed',
  'avf-overlap', 'avf-overlap-unconfirmed',
  'isolated-dashboard', 'pair-approve', 'pair-attach', 'pair-revoke', 'browser-stop', 'browser-retry', 'startup-alpha',
  'browser-mixed', 'browser-mixed-reopen'].includes(mode));
const browserWorkflow = mode === 'browser' || mode === 'browser-evidence';
const version = await fetch(`http://127.0.0.1:${port}/json/version`).then(response => response.json());
assert.equal(new URL(version.webSocketDebuggerUrl).hostname, '127.0.0.1');
const socket = new WebSocket(version.webSocketDebuggerUrl);
await new Promise((resolve, reject) => {
  socket.addEventListener('open', resolve, {once:true});
  socket.addEventListener('error', reject, {once:true});
});
let nextId = 0;
function call(method, params, sessionId) {
  const id = ++nextId;
  return new Promise((resolve, reject) => {
    const read = event => {
      const message = JSON.parse(event.data);
      if (message.id !== id) return;
      socket.removeEventListener('message', read);
      if (message.error) reject(new Error(message.error.message));
      else resolve(message.result);
    };
    socket.addEventListener('message', read);
    socket.send(JSON.stringify({id, method, params, sessionId}));
  });
}

const {browserContextId} = await call('Target.createBrowserContext', {disposeOnDetach:true});
try {
  const {targetId} = await call('Target.createTarget', {url:'about:blank', browserContextId});
  const {sessionId} = await call('Target.attachToTarget', {targetId, flatten:true});
  const evaluate = async expression => {
    const {result, exceptionDetails} = await call('Runtime.evaluate', {expression, returnByValue:true}, sessionId);
    assert.equal(exceptionDetails, undefined);
    return result.value;
  };
  async function waitFor(expression) {
    const until = Date.now() + 4500;
    while (Date.now() < until) {
      if (await evaluate(expression)) return;
      await delay(35);
    }
    assert.fail(`Owner viewer did not show ${expression}`);
  }
  const buttonPrefix = browserWorkflow ? 'browser-run' : 'avf-check-codex';
  const statusSelector = browserWorkflow ? '[id^="browser-state-"]' : '[data-field="pairing"]';
  const waitingLabel = browserWorkflow ? 'Running the API-first fixture in the assigned workspace.' : 'Waiting for Codex to read guest status.';
  const savedLabel = browserWorkflow ? 'Exact saved result verified.' : 'Codex verified the running guest.';
  const button = lane => `document.querySelector('#${buttonPrefix}-${lane}')`;
  const status = text => `[...document.querySelectorAll(${JSON.stringify(statusSelector)})].filter(e => e.textContent === ${JSON.stringify(text)}).length`;
  async function checkPairing() {
    const approving = mode === 'pair-approve';
    const action = approving ? 'pair' : 'revoke';
    const control = lane => `document.getElementById('browser-${action}-${lane}')`;
    const result = lane => `document.getElementById('browser-pairing-${lane}')?.textContent`;
    const saved = JSON.stringify('Pairing saved. Reconnect this chat to its workspace.');
    const attached = JSON.stringify('The approved chat is attached to this workspace.');
    const needsApproval = JSON.stringify('The configured route needs owner approval.');
    await waitFor(`${control('alpha')}?.disabled === false && ${control('beta')}?.disabled === false`);
    if (approving) await waitFor(`${result('alpha')} === ${needsApproval} && ${result('beta')} === ${needsApproval}`);
    else await waitFor(`${result('alpha')} === ${attached} && ${result('beta')} === ${attached}`);
    console.log('waiting');
    await evaluate(`${control('alpha')}.click()`);
    if (approving) await evaluate(`${control('beta')}.click()`);
    await waitFor(`${result('alpha')} === ${approving ? saved : needsApproval} && ${result('beta')} === ${approving ? saved : attached}`);
  }

  async function checkWorkflow() {
    let hostPoint;
    if (mode === 'browser-evidence') {
      const pair = "document.getElementById('browser-run-pair')";
      await waitFor(`${pair}?.disabled === false`);
      const hostStart = "document.getElementById('host-pointer-start')";
      await waitFor(`${hostStart}?.disabled === false`);
      await evaluate(`${hostStart}.click()`);
      await waitFor("document.getElementById('host-pointer-hold').disabled === false");
      hostPoint = await evaluate(`(() => {
        const marker = document.getElementById('host-pointer-marker');
        marker.value = 'owner-pointer-ok';
        marker.dispatchEvent(new Event('input'));
        const hold = document.getElementById('host-pointer-hold');
        hold.dispatchEvent(new PointerEvent('pointerdown', {button:0, isPrimary:true, pointerId:1}));
        hold.dispatchEvent(new PointerEvent('pointerup', {button:0, isPrimary:true, pointerId:1}));
        hold.scrollIntoView({block:'center'});
        const box = hold.getBoundingClientRect();
        return {x:box.x + box.width / 2, y:box.y + box.height / 2};
      })()`);
      assert.equal(await evaluate("document.getElementById('host-pointer-save').disabled"), true);
      await call('Input.dispatchMouseEvent', {type:'mousePressed', ...hostPoint, button:'left', clickCount:1}, sessionId);
      await evaluate(`${pair}.click()`);
    } else {
      await waitFor(`${button('alpha')}?.disabled === false`);
      await evaluate(`${button('alpha')}.click()`);
      await waitFor(`${status(waitingLabel)} === 1 && ${button('beta')}?.disabled === false`);
      await evaluate(`${button('beta')}.click()`);
    }
    await waitFor(`${status(waitingLabel)} === 2`);
    console.log('waiting');
    await waitFor(`${status(savedLabel)} === 2`);
    if (mode === 'browser-evidence') {
      await waitFor("document.getElementById('browser-pair-run-state').textContent.includes('Distinct Linux boots reported')");
      await call('Input.dispatchMouseEvent', {type:'mouseReleased', ...hostPoint, button:'left', clickCount:1}, sessionId);
      const hostSave = "document.getElementById('host-pointer-save')";
      await waitFor(`${hostSave}.disabled === false`);
      await evaluate(`${hostSave}.click()`);
      await waitFor("/^Saved host-pointer-[a-f0-9]+\\.json and verified the host test marker\\.$/.test(" +
        "document.getElementById('host-pointer-result').textContent)");
      const save = "document.getElementById('browser-save-evidence')";
      await waitFor(`${save}?.disabled === false`);
      console.log('save-ready');
      const response = await new Promise(resolve => process.stdin.once('data', resolve));
      assert.equal(response.toString().trim(), 'save');
      process.stdin.pause();
      await evaluate(`${save}.click()`);
      await waitFor("/^Saved paired-browser-[a-f0-9]+\\.json in the evidence directory\\.$/.test(document.getElementById('browser-evidence-state').textContent)");
    }
    if (!browserWorkflow) assert.equal(await evaluate("document.body.innerText.includes('Codex attachment unverified')"), true);
  }

  await call('Page.navigate', {url:origin + '/'}, sessionId);
  if (mode === 'pair-approve' || mode === 'pair-revoke') {
    await checkPairing();
  } else if (mode === 'pair-attach') {
    const alpha = "document.getElementById('browser-attach-alpha')";
    const beta = "document.getElementById('browser-state-beta')?.textContent";
    const checking = JSON.stringify('Running the API-first fixture in the assigned workspace.');
    await waitFor(`${alpha}?.disabled === false && ${beta} === ${checking}`);
    console.log('waiting');
    await evaluate(`${alpha}.click()`);
    await waitFor(`document.getElementById('browser-read-alpha')?.disabled === false && ${beta} === ${checking}`);
  } else if (mode === 'browser-mixed') {
    const both = "document.getElementById('browser-run-both')";
    await waitFor(`${both}?.disabled === false`);
    console.log('waiting');
    await evaluate(`${both}.click()`);
    await waitFor("['alpha','beta'].every(lane => document.getElementById('browser-state-' + lane)?.textContent === " +
      "'Exact saved result verified.')");
    const save = "document.getElementById('browser-save-mixed')";
    await waitFor(`${save}?.disabled === false`);
    await evaluate(`${save}.click()`);
    await waitFor("/^Saved mixed-browser-[a-f0-9]+\.json in the evidence directory\.$/.test(" +
      "document.getElementById('browser-mixed-state').textContent)");
  } else if (mode === 'browser-mixed-reopen') {
    const reopen = "document.getElementById('browser-check-reopen')";
    await waitFor(`${reopen}?.disabled === false`);
    console.log('waiting');
    await evaluate(`${reopen}.click()`);
    await waitFor("document.getElementById('browser-reopen-clock')?.textContent.includes(" +
      "'Alpha used cursor fallback. Beta used API save. Controller workflow intervals overlapped')");
  } else if (mode === 'startup-alpha') {
    const check = "document.getElementById('browser-check-startup')";
    const output = "document.getElementById('browser-startup-state')?.textContent";
    await waitFor(`${check}?.disabled === false`);
    console.log('waiting');
    await evaluate(`${check}.click()`);
    await waitFor(`${output} === ` + JSON.stringify(
      'Alpha: Fusion expected powered-on VM and guest address matched. Guest: authenticated worker verified. ' +
      'Codex: attach the assigned chat. Beta: guest route unconfigured.'));
  } else if (mode === 'fusion-crossed') {
    const pair = "document.getElementById('browser-run-pair')";
    const alphaRead = "document.getElementById('browser-read-alpha')";
    const inventory = "document.getElementById('browser-fusion-inventory')";
    await waitFor(`${pair}?.disabled === false && ${inventory}?.textContent.includes('will be checked')`);
    console.log('waiting');
    await evaluate(`${pair}.click()`);
    await waitFor(`${inventory}.textContent.includes('Alpha: expected powered-on VM and guest address matched') && ` +
      `${inventory}.textContent.includes('Beta: VM guest address does not match the enrolled route') && ${alphaRead}?.disabled === false`);
  } else if (mode === 'boot-shared') {
    const pair = "document.getElementById('browser-run-pair')";
    await waitFor(`${pair}?.disabled === false`);
    console.log('waiting');
    await evaluate(`${pair}.click()`);
    await waitFor("document.getElementById('browser-pair-run-state').textContent === " +
      "'Paired run declined. Both routes reported the same Linux boot.'");
    assert.ok(await evaluate("['alpha','beta'].every(lane => !document.getElementById('browser-run-' + lane).disabled)"));
  } else if (mode === 'host-controller-review') {
    const panel = "document.getElementById('acceptance-summary').textContent";
    await waitFor(`${panel}.includes('Owner pointer with both guest pointer holds')`);
    console.log('waiting');
    const summary = await evaluate(panel);
    assert.match(summary, /Owner pointer with both guest pointer holds overlapped by at least [0-9.]+ ms\./);
    assert.match(summary, /Owner pointer with both guest keyboard holds overlapped by at least [0-9.]+ ms\./);
    assert.match(summary, /Live acceptance unverified/);
    assert.doesNotMatch(summary, /Saved paired browser clock review/);
  } else if (['clock-review', 'host-clock-review', 'host-clock-late', 'host-clock-rejected'].includes(mode)) {
    const panel = "document.getElementById('acceptance-summary').textContent";
    await waitFor(`${panel}.includes('Saved paired browser clock review.')`);
    console.log('waiting');
    const summary = await evaluate(panel);
    assert.match(summary, /Pointer overlap at least [0-9.]+ ms\. Key overlap at least [0-9.]+ ms\./);
    assert.match(summary, /API no-write, guest input and saved readback order verified for both workspaces\./);
    assert.match(summary, /Four clock samples per workspace checked against the supplied allowances\./);
    assert.match(summary, /Live acceptance unverified/);
    if (mode === 'host-clock-review') {
      assert.match(summary, /Saved host browser pointer check\./);
      assert.match(summary, /Host pointer with both workspace pointer holds overlapped by at least [0-9.]+ ms\./);
      assert.match(summary, /Host pointer with both workspace keyboard holds overlapped by at least [0-9.]+ ms\./);
    } else if (mode === 'host-clock-late') {
      assert.match(summary, /Host pointer with both workspace pointer holds unconfirmed\./);
      assert.match(summary, /Host pointer with both workspace keyboard holds unconfirmed\./);
    } else if (mode === 'host-clock-rejected') {
      assert.match(summary, /Host browser pointer comparison unconfirmed\./);
      assert.doesNotMatch(summary, /Saved host browser pointer check/);
    }
  } else if (mode === 'isolated-dashboard') {
    const read = "document.getElementById('browser-read-beta')";
    const betaFrame = "document.querySelector('article[data-workspace=beta] [data-frame]')";
    const runAlpha = "document.getElementById('browser-run-alpha')";
    await waitFor(`${read}?.disabled === false && ${betaFrame}?.hidden === false && ${runAlpha}?.disabled === true`);
    console.log('waiting');
    await evaluate(`${read}.click()`);
    await waitFor("document.getElementById('browser-read-state-beta')?.textContent === 'The guest did not report an exact saved result.'");
    assert.equal(await evaluate(`${betaFrame}.hidden`), false);
    assert.equal(await evaluate(`${runAlpha}.disabled`), true);
  } else if (mode === 'browser-read') {
    const read = lane => `document.getElementById('browser-read-${lane}')`;
    await waitFor(`${read('alpha')}?.disabled === true && ${read('beta')}?.disabled === false`);
    assert.equal(await evaluate("document.getElementById('browser-run-beta').disabled"), true);
    console.log('waiting');
    await evaluate(`${read('beta')}.click()`);
    await waitFor("document.getElementById('browser-read-state-beta')?.textContent === 'Readback confirmed the exact saved result.'");
  } else if (mode === 'avf-overlap' || mode === 'avf-overlap-unconfirmed') {
    const overlap = "document.getElementById('avf-overlap')";
    const expected = mode === 'avf-overlap'
      ? 'Guest overlap verified. Pointer at least 150 ms. Keyboard at least 125 ms.'
      : 'Paired guest input overlap unconfirmed.';
    await waitFor(`${overlap}?.hidden === false && ${overlap}.textContent === ${JSON.stringify(expected)}`);
    console.log('waiting');
  } else if (['browser-reopen', 'browser-reopen-revoked', 'browser-reopen-shared-boot', 'browser-reopen-fusion-changed'].includes(mode)) {
    const check = "document.getElementById('browser-check-reopen')";
    await waitFor(`${check}?.disabled === false`);
    console.log('waiting');
    await evaluate(`${check}.click()`);
    const alpha = mode === 'browser-reopen-revoked' ? 'Original chat pairing could not be verified'
      : 'Original chat pairing restored and exact saved result verified';
    const beta = mode === 'browser-reopen-fusion-changed' ? 'Fusion guest assignment differs from the saved run'
      : 'Original chat pairing restored and exact saved result verified';
    const expected = `Alpha · ${alpha}. Beta · ${beta}.`;
    await waitFor(`document.getElementById('browser-reopen-state')?.textContent === ${JSON.stringify(expected)}`);
    const timing = await evaluate("document.getElementById('browser-reopen-clock')?.textContent");
    if (mode === 'browser-reopen') {
      assert.equal(await evaluate("document.getElementById('browser-reopen-boots')?.textContent"),
        'Both routes reported distinct Linux boots after reopening.');
      assert.equal(await evaluate("document.getElementById('browser-reopen-fusion')?.textContent"),
        'Both original Fusion VM assignments were verified.');
      assert.match(timing, /Saved paired browser clock review\./);
      assert.match(timing, /Controller-observed pointer overlap at least [0-9.]+ ms\./);
      assert.match(timing, /Controller-observed keyboard overlap at least [0-9.]+ ms\./);
      assert.match(timing, /Pointer overlap at least [0-9.]+ ms\. Key overlap at least [0-9.]+ ms\./);
      assert.match(timing, /Host pointer with both workspace pointer holds overlapped by at least [0-9.]+ ms\./);
      assert.match(timing, /Four clock samples per workspace checked against the supplied allowances\./);
    } else if (mode === 'browser-reopen-shared-boot') {
      assert.equal(await evaluate("document.getElementById('browser-reopen-boots')?.textContent"),
        'Both routes reported the same Linux boot after reopening.');
      assert.equal(timing, 'Saved timing withheld pending verification of separate guest boots.');
    } else if (mode === 'browser-reopen-fusion-changed') {
      assert.equal(await evaluate("document.getElementById('browser-reopen-fusion')?.textContent"),
        'A Fusion VM assignment differs from the saved run.');
      assert.equal(timing, 'Saved timing withheld pending verification of the original Fusion assignments.');
    } else {
      assert.equal(timing, 'Saved timing withheld until both original pairings and results are verified.');
    }
  } else if (mode === 'browser-stop') {
    const alpha = "document.getElementById('browser-stop-alpha')";
    await waitFor(`${alpha}?.disabled === false && document.getElementById('browser-stop-beta')?.disabled === false`);
    console.log('waiting');
    await evaluate(`${alpha}.click()`);
    await waitFor("document.getElementById('browser-state-alpha').textContent.startsWith('Run ended.') && " +
      "document.getElementById('browser-state-beta').textContent.startsWith('Running the API-first fixture')");
    assert.equal(await evaluate(`${alpha}.disabled`), true);
  } else if (mode === 'browser-retry') {
    const alpha = "document.getElementById('browser-retry-alpha')";
    await waitFor(`${alpha}?.disabled === false && document.getElementById('browser-stop-beta').disabled === false`);
    console.log('waiting');
    await evaluate(`${alpha}.click()`);
    await waitFor("['alpha', 'beta'].every(lane => document.getElementById(`browser-state-${lane}`).textContent " +
      "=== 'Exact saved result verified.')");
    assert.equal(await evaluate(`${alpha}.disabled`), true);
  } else await checkWorkflow();
  console.log('verified');
} finally {
  await call('Target.disposeBrowserContext', {browserContextId});
  socket.close();
}
