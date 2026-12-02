// Test only. Drive an assigned page in the caller's disposable headless Chrome.
import assert from 'node:assert/strict';
import { createInterface } from 'node:readline';
import { setTimeout as delay } from 'node:timers/promises';

const [port, entry, expected] = process.argv.slice(2);
assert.match(port, /^[0-9]+$/);
assert.equal(new URL(entry).hostname, '127.0.0.1');
const version = await fetch(`http://127.0.0.1:${port}/json/version`).then(r => r.json());
assert.equal(new URL(version.webSocketDebuggerUrl).hostname, '127.0.0.1');
const socket = new WebSocket(version.webSocketDebuggerUrl);
const waiting = new Map();
let requestId = 0;
socket.addEventListener('message', ({data}) => {
  const message = JSON.parse(data);
  const pending = waiting.get(message.id);
  if (!pending) return;
  waiting.delete(message.id);
  if (message.error) pending.reject(new Error(message.error.message));
  else pending.resolve(message.result);
});
await new Promise((resolve, reject) => {
  socket.addEventListener('open', resolve, {once:true});
  socket.addEventListener('error', reject, {once:true});
});
function call(method, params = {}, sessionId) {
  const id = ++requestId;
  return new Promise((resolve, reject) => {
    waiting.set(id, {resolve, reject});
    socket.send(JSON.stringify({id, method, params, sessionId}));
  });
}

const {browserContextId} = await call('Target.createBrowserContext', {disposeOnDetach:true});
try {
  const {targetId} = await call('Target.createTarget', {url:'about:blank', browserContextId});
  const {sessionId} = await call('Target.attachToTarget', {targetId, flatten:true});
  const page = (method, params) => call(method, params, sessionId);
  const screenshot = async () => (await page('Page.captureScreenshot', {format:'png'})).data;
  await page('Emulation.setDeviceMetricsOverride', {width:800, height:600, deviceScaleFactor:1, mobile:false});
  await page('Page.navigate', {url:entry});

  let editor;
  const deadline = Date.now() + 3500;
  do {
    const {result} = await page('Runtime.evaluate', {returnByValue:true, expression:`(() => {
      const field = document.querySelector('textarea');
      const save = document.querySelector('form button');
      if (!field || !save) return null;
      const center = element => {
        const box = element.getBoundingClientRect();
        if (box.top < 0 || box.bottom > innerHeight || box.left < 0 || box.right > innerWidth) return null;
        return {x:Math.floor(box.x + box.width/2),y:Math.floor(box.y + box.height/2)};
      };
      return {field:center(field), save:center(save), text:document.querySelector('blockquote')?.textContent};
    })()`});
    editor = result?.value;
    if (!editor) await delay(20);
  } while (!editor && Date.now() < deadline);
  assert.ok(editor?.field && editor.save);
  assert.equal(editor.text, expected);
  const {field, save} = editor;
  console.log(JSON.stringify({field, save, image:await screenshot()}));

  const keyEvent = (type, key, code, options) =>
    page('Input.dispatchKeyEvent', {type, key, code, ...options});
  const input = createInterface({input:process.stdin, crlfDelay:Infinity});
  try {
    for await (const line of input) {
      const action = JSON.parse(line);
      if (action.name === 'screenshot') {
        console.log(JSON.stringify({image:await screenshot()}));
        continue;
      }
      if (action.name === 'click') {
        const {x, y} = action;
        assert.ok([field, save].some(point => point.x === x && point.y === y));
        const coordinates = {x,y,button:'left',clickCount:1};
        if (action.phase !== 'release') await page('Input.dispatchMouseEvent', {type:'mousePressed', ...coordinates});
        if (!action.phase) await delay(450);
        if (action.phase !== 'press') await page('Input.dispatchMouseEvent', {type:'mouseReleased', ...coordinates});
      } else if (action.name === 'hotkey') {
        assert.equal(action.keys, 'Ctrl+A');
        const modifiers = process.platform === 'darwin' ? 4 : 2;
        await keyEvent('rawKeyDown','a','KeyA',{modifiers,commands:['SelectAll']});
        await keyEvent('keyUp','a','KeyA',{modifiers});
      } else {
        assert.equal(action.name, 'type');
        assert.equal(action.value, expected);
        for (const [index, text] of [...expected].entries()) {
          const code = text === ' ' ? 'Space' : text === '.' ? 'Period' : 'Key' + text.toUpperCase();
          if (index !== 0 || action.phase !== 'release') await keyEvent('keyDown',text,code,{text});
          if (index === 0 && action.phase === 'press') break;
          if (index !== 0 || !action.phase) await delay(index === 0 ? 500 : 5);
          await keyEvent('keyUp',text,code);
        }
      }
      console.log('{"ok":true}');
    }
  } finally {
    input.close();
  }
} finally {
  await call('Target.disposeBrowserContext', {browserContextId});
  socket.close();
}
