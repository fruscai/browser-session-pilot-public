import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { existsSync, readFileSync, writeFileSync, appendFileSync } from 'node:fs';
import { join } from 'node:path';
import { createInterface } from 'node:readline';
import { setTimeout as delay } from 'node:timers/promises';
import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js';
import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js';
import { z } from 'zod';
import { captureGuestClock } from './guest-clock.mjs';

const [workspace, limactl, limaHome, evidence, clockReference] = process.argv.slice(2);
const peers = { records: 'board', board: 'records', profile: 'follows', follows: 'profile',
  'mixed-a': 'mixed-b', 'mixed-b': 'mixed-a',
  'profile-typing-a': 'profile-typing-b', 'profile-typing-b': 'profile-typing-a' };
if (!Object.hasOwn(peers, workspace) || !limactl || !limaHome || !evidence) {
  throw new Error('Pass the synthetic workspace name, Lima executable, state directory, and a private evidence directory.');
}
const mixed = ['mixed-a', 'mixed-b'].includes(workspace);
const typingPair = mixed || workspace.startsWith('profile-typing-');
const social = typingPair || ['profile', 'follows'].includes(workspace);
const source = name => readFileSync(new URL(name, import.meta.url), 'utf8');
const code = Buffer.from(source('linux-desktops.py').split('\nif __name__ == "__main__":')[0]
  + '\n' + source('gui-guest.py')
  + '\ntry:\n    guest_main(' + JSON.stringify(workspace) + ', '
  + JSON.stringify(source(social ? 'social-fixture.py' : 'gui-fixture.py')) + ', '
  + (mixed ? JSON.stringify(source('native_input.py')) : 'None') + ')'
  + '\nexcept Exception as error:\n    print(json.dumps({"error": str(error)}), flush=True)\n')
  .toString('base64');
const launcher = `import base64; exec(compile(base64.b64decode('${code}'), '<gui-guest>', 'exec'))`;
const guest = spawn(limactl, ['shell', '--workdir=/tmp', '--tty=false', 'desktop-pilot',
  'python3', '-u', '-c', launcher], { env: { ...process.env, LIMA_HOME: limaHome },
  stdio: ['pipe', 'pipe', 'inherit'] });
const terminated = once(guest, 'close');
const lines = createInterface({ input: guest.stdout })[Symbol.asyncIterator]();
let quitting = false;
let sequence = 0;
let firstPointer = true;
let firstTyping = true;
let ready;
let queue = Promise.resolve();

async function next() {
  const { value, done } = await lines.next();
  if (done) throw new Error('Guest worker disconnected.');
  const result = JSON.parse(value);
  if (result.error) throw new Error(result.error);
  return result;
}

async function sampleClock() {
  return captureGuestClock(async action => {
    guest.stdin.write(JSON.stringify(action) + '\n');
    return next();
  }, ready.fixture_startup, clockReference);
}

const server = new McpServer({ name: 'owned-linux-gui', version: '0.1.0' });
const px = z.number().int().min(0).max(799);
const py = z.number().int().min(0).max(599);
const point = { x: px, y: py };

async function rendezvous(kind) {
  const peer = peers[workspace];
  writeFileSync(join(evidence, `${workspace}.${kind}.ready`), '', { flag: 'wx' });
  const deadline = performance.now() + 45_000;
  while (!existsSync(join(evidence, `${peer}.${kind}.ready`))) {
    if (quitting || performance.now() >= deadline) throw new Error('Peer input rendezvous timed out.');
    await delay(8);
  }
}

function tool(name, description, schema) {
  server.registerTool(name, { description, inputSchema: z.strictObject(schema) }, args => {
    const operation = queue.then(async () => {
      if (quitting || ++sequence > 35) throw new Error('Workspace is closed or its action budget is exhausted.');
      ready ??= await next();
      if (!ready.ready) throw new Error('Guest did not report a display.');
      const clockBefore = mixed && clockReference && sequence === 1 ? await sampleClock() : undefined;
      const pointerGate = firstPointer && ['click', 'scroll', 'drag'].includes(name);
      const typingGate = typingPair && firstTyping && name === 'type';
      if (pointerGate) {
        await rendezvous('pointer');
        firstPointer = false;
      }
      if (typingGate) {
        await rendezvous('typing');
        firstTyping = false;
      }
      guest.stdin.write(JSON.stringify({ name, ...args }) + '\n');
      const { image, start_ns, end_ns, ...result } = await next();
      const clockAfter = mixed && clockReference && name === 'verify' && result.readback
        ? await sampleClock() : undefined;
      appendFileSync(join(evidence, `${workspace}.jsonl`),
        JSON.stringify({ workspace, display: ready.display, action: name,
          gated: pointerGate || typingGate, start_ns, end_ns,
          clock_before: clockBefore, clock_after: clockAfter,
          ...(sequence === 1 && mixed ? { fixture_startup: ready.fixture_startup } : {}), ...result }) + '\n');
      if (image) {
        writeFileSync(join(evidence, `${workspace}-${sequence}.png`), Buffer.from(image, 'base64'));
        return { content: [{ type: 'image', data: image, mimeType: 'image/png' },
          { type: 'text', text: 'Guest screenshot. Coordinates are pixels from top left, 800 by 600.' }] };
      }
      return { content: [{ type: 'text', text: JSON.stringify({ workspace, ...result }) }] };
    });
    queue = operation.catch(() => {});
    return operation;
  });
}
if (mixed) {
  tool('fixture_api', 'Read the assigned owned fixture task and try its fixed save API before using GUI.', {});
}
tool('screenshot', 'Observe the assigned guest display. The orange cross shows its current pointer.', {});
tool('click', 'Move the guest cursor to this pixel and left-click.', point);
tool('scroll', 'Scroll one notch at the given pixel on the guest display.', {
  ...point, direction: z.enum(['up', 'down']),
});
tool('drag', 'Drag between two pixel coordinates inside the guest display.', {
  ...point, to_x: px, to_y: py,
});
tool('type', 'Type short synthetic text into the focused guest field.', {
  value: social ? z.string().regex(/^[a-zA-Z0-9 .,-]{1,120}$/) : z.string().regex(/^[a-zA-Z0-9]{1,24}$/),
});
tool('hotkey', 'Press an allowed keyboard shortcut on this guest only.', {
  keys: social ? z.enum(['Ctrl+A', 'Ctrl+R']) : z.literal('Ctrl+S'),
});
tool('verify', 'Check the owned fixture’s saved result.', {});

const transport = new StdioServerTransport();
async function shutdown() {
  if (quitting) return;
  quitting = true;
  guest.stdin.end();
  const timeout = setTimeout(() => guest.kill(), 5_000);
  try { await terminated; } finally { clearTimeout(timeout); }
}
server.server.onclose = () => { void shutdown(); };
process.stdin.once('end', () => { void shutdown(); });
for (const signal of ['SIGTERM', 'SIGINT']) process.once(signal, () => { void shutdown(); });
await server.connect(transport);
