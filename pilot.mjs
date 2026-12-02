import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createServer } from 'node:http';
import { once } from 'node:events';
import { performance } from 'node:perf_hooks';
import { chromium } from 'playwright-core';

const markers = ['alpha', 'beta'];
const assignments = new Map(markers.map(worker => [
  `synthetic-thread-${worker}`, { worker, turnId: `synthetic-turn-${worker}` },
]));
const waiting = new Map();
const events = [];
const started = performance.now();
const record = (event, worker) => {
  events.push({ event, worker, ms: Math.round(performance.now() - started) });
};

const server = createServer((request, response) => {
  const { pathname, searchParams } = new URL(request.url, 'http://127.0.0.1');
  const marker = pathname.split('/').at(-1);
  if (request.method === 'GET' && /^\/fixture\/(alpha|beta)$/.test(pathname)) {
    response.writeHead(200, {
      'Content-Type': 'text/html',
      'Content-Security-Policy': "default-src 'none'; form-action 'self'",
      'Set-Cookie': `pilot=${marker}; HttpOnly; SameSite=Strict; Path=/`,
    });
    response.end(`<!doctype html><title>Fixture</title><p id="worker">${marker}</p>
      <form action="/barrier"><button name="worker" value="${marker}">Continue</button></form>`);
    return;
  }

  if (request.method !== 'GET' || pathname !== '/barrier') {
    response.writeHead(404).end();
    return;
  }

  const worker = searchParams.get('worker');
  const observedCookie = request.headers.cookie;
  if (!markers.includes(worker) || observedCookie !== `pilot=${worker}`
      || waiting.has(worker) || events.some(item => item.event === 'release')) {
    response.writeHead(409).end('Unexpected worker or cookie');
    return;
  }

  record('arrive', worker);
  waiting.set(worker, { response, observedCookie });
  if (waiting.size === markers.length) {
    for (const [id, entry] of waiting) {
      record('release', id);
      entry.response.writeHead(200, { 'Content-Type': 'application/json' });
      entry.response.end(JSON.stringify({ worker: id, cookie: entry.observedCookie }));
    }
    waiting.clear();
  }
});

async function runWorker(context, origin, worker) {
  await context.route('**/*', route => {
    const request = route.request();
    const url = new URL(request.url());
    const fixture = url.pathname === `/fixture/${worker}` && !url.search;
    const barrier = url.pathname === '/barrier' && url.search === `?worker=${worker}`;
    return request.method() === 'GET' && url.origin === origin && (fixture || barrier)
      ? route.continue()
      : route.abort();
  });
  const page = await context.newPage();
  const navigation = await page.goto(`${origin}/fixture/${worker}`, { timeout: 10_000 });
  assert.equal(navigation.status(), 200);
  assert.equal(await page.locator('#worker').textContent({ timeout: 5_000 }), worker);

  const before = await page.evaluate(marker => {
    const before = sessionStorage.getItem('pilot');
    sessionStorage.setItem('pilot', marker);
    return before;
  }, worker);
  const [response] = await Promise.all([
    page.waitForResponse(`${origin}/barrier?worker=${worker}`, { timeout: 10_000 }),
    page.getByRole('button', { name: 'Continue' }).click({ timeout: 10_000 }),
  ]);
  assert.equal(response.status(), 200);
  const stored = await page.evaluate(() => sessionStorage.getItem('pilot'));
  const observed = { before, stored, ...await response.json() };

  assert.deepEqual(observed, { before: null, stored: worker, worker, cookie: `pilot=${worker}` });
  assert.deepEqual((await context.cookies(origin)).map(({ name, value }) => [name, value]),
    [['pilot', worker]]);
  return observed;
}

function dispatchFixtureClick(request, contextsByThread, origin) {
  const { threadId, turnId, namespace, tool, arguments: args } = request;
  const assignment = assignments.get(threadId);
  assert(assignment && assignment.turnId === turnId, 'Unknown chat or inactive turn');
  assert.equal(namespace, 'browser_fixture');
  assert.equal(tool, 'click_continue');
  assert.deepEqual(args, {}, 'The caller cannot select a browser or URL');
  const context = contextsByThread.get(threadId);
  assert(context, 'No browser assigned to this chat');
  return runWorker(context, origin, assignment.worker);
}

const browsers = new Map();
const browserPids = new Map();
const contextsByThread = new Map();
let results;
let interrupted;
const closed = new Set();
const interrupt = signal => {
  interrupted = signal;
  for (const { response } of waiting.values()) response.destroy();
  void Promise.allSettled([...browsers.values()].map(browser => browser.close()));
};
process.on('SIGINT', interrupt);
process.on('SIGTERM', interrupt);

try {
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const origin = `http://127.0.0.1:${server.address().port}`;
  for (const [threadId, { worker }] of assignments) {
    if (interrupted) throw new Error(interrupted);
    const browser = await chromium.launch({
      channel: 'chrome',
      headless: true,
      timeout: 15_000,
      args: [
        '--proxy-server=http://127.0.0.1:1',
        `--proxy-bypass-list=127.0.0.1:${server.address().port}`,
      ],
    });
    browsers.set(threadId, browser);
    if (interrupted) throw new Error(interrupted);
    const diagnostics = await browser.newBrowserCDPSession();
    try {
      const { processInfo } = await diagnostics.send('SystemInfo.getProcessInfo');
      const pid = processInfo.find(info => info.type === 'browser').id;
      const command = execFileSync('/bin/ps', ['-ww', '-p', String(pid), '-o', 'command='],
        { encoding: 'utf8' });
      assert.match(command, /(?:^|\s)--headless(?:=\S+)?(?:\s|$)/);
      browserPids.set(threadId, pid);
    } finally {
      await diagnostics.detach();
    }
    const context = await browser.newContext({ serviceWorkers: 'block' });
    contextsByThread.set(threadId, context);
    context.once('close', () => closed.add(worker));
  }

  assert.equal(new Set(browserPids.values()).size, assignments.size);
  const requests = [...assignments].map(([threadId, { turnId }]) => ({
    threadId, turnId, namespace: 'browser_fixture', tool: 'click_continue', arguments: {},
  }));
  assert.throws(() => dispatchFixtureClick(
    { ...requests[0], threadId: 'unassigned-chat' }, contextsByThread, origin,
  ), /Unknown chat/);
  assert.throws(() => dispatchFixtureClick(
    { ...requests[0], turnId: requests[1].turnId }, contextsByThread, origin,
  ), /inactive turn/);
  assert.throws(() => dispatchFixtureClick(
    { ...requests[0], arguments: { worker: 'beta' } }, contextsByThread, origin,
  ), /cannot select/);
  results = await Promise.all(requests.map(async request => ({
    threadId: request.threadId,
    ...await dispatchFixtureClick(request, contextsByThread, origin),
  })));
  assert.deepEqual(events.map(({ event }) => event), ['arrive', 'arrive', 'release', 'release']);
} finally {
  try {
    await Promise.allSettled([...contextsByThread.values()].map(context => context.close()));
    await Promise.all([...browsers.values()].map(browser => browser.close()));
  } finally {
    if (server.listening) {
      const stopped = once(server, 'close');
      server.close();
      server.closeAllConnections();
      await stopped;
    }
    process.off('SIGINT', interrupt);
    process.off('SIGTERM', interrupt);
  }
}

assert.equal(interrupted, undefined);
assert.deepEqual([...closed].sort(), markers);
for (const [threadId, browser] of browsers) {
  assert.equal(browser.isConnected(), false);
  assert.throws(() => process.kill(browserPids.get(threadId), 0), { code: 'ESRCH' });
}
assert.equal(server.listening, false);
console.log(JSON.stringify({
  browserProcesses: [...browsers].map(([threadId, browser]) => ({
    threadId, pid: browserPids.get(threadId), chrome: browser.version(),
  })),
  headlessFlagVerified: true,
  invalidRoutingRejected: true,
  events,
  results,
  closedContexts: [...closed].sort(),
  browserDisconnected: true,
  browserProcessesExited: true,
  fixtureStopped: true,
}, null, 2));
