import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js';
import { setTimeout as delay } from 'node:timers/promises';
import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js';
import { chromium } from 'playwright-core';
import { z } from 'zod';
import { openSharedJobs } from './shared-job.mjs';

const workspace = process.argv[2] ?? 'fixture';
if (!/^[a-z][a-z0-9-]{0,31}$/.test(workspace)) {
  throw new Error('Pass a workspace name of up to 32 lowercase letters, digits, or hyphens.');
}

const origin = 'http://127.0.0.1:38147';
const fixture = `${origin}/fixture`;
const server = new McpServer({ name: 'chromium-workspace', version: '0.1.0' });
const jobs = process.argv[3] ? openSharedJobs(process.argv[3]) : undefined;
const checkpoint = jobs?.prepare('UPDATE progress SET state = ?, value = ? WHERE workspace = ?');
let awaitFixturePeers;
if (jobs) {
  const job = jobs.prepare(`SELECT job_id, instructions FROM job
    JOIN progress USING (job_id) WHERE workspace = ?`).get(workspace);
  if (!job) throw new Error('The launcher has no job assignment for this workspace.');
  tool('read_shared_job', 'Read the shared synthetic job assigned to this workspace.', {}, () => job);
  awaitFixturePeers = async () => {
    const ticket = jobs.prepare('INSERT INTO arrivals (workspace) VALUES (?)').run(workspace);
    const missing = jobs.prepare(`SELECT COUNT(*) AS count FROM progress
      LEFT JOIN arrivals USING (workspace) WHERE job_id = ? AND arrivals.workspace IS NULL`);
    const deadline = performance.now() + 4_000;
    while (missing.get(job.job_id).count) {
      if (performance.now() >= deadline) throw new Error('Timed out waiting for peer submission.');
      await delay(20);
    }
    jobs.prepare('UPDATE arrivals SET released = 1 WHERE id = ?').run(ticket.lastInsertRowid);
  };
}

let browser;
let page;
let pending = Promise.resolve();
let stopping = false;

function tool(name, description, schema, run) {
  server.registerTool(name, { description, inputSchema: z.strictObject(schema) }, args => {
    const operation = pending.then(async () => {
      if (stopping) throw new Error('Workspace is shutting down.');
      const result = await run(args);
      return { content: [{ type: 'text', text: JSON.stringify({ workspace, ...result }) }] };
    });
    pending = operation.catch(() => {});
    return operation;
  });
}

tool('open_fixture', 'Open or reset this workspace’s owned synthetic form.', {}, async () => {
  if (!browser) {
    browser = await chromium.launch({
      channel: 'chrome',
      headless: true,
      chromiumSandbox: true,
      timeout: 15_000,
      args: ['--proxy-server=http://127.0.0.1:1'],
    });
  }
  if (!page) {
    const context = await browser.newContext({ serviceWorkers: 'block' });
    await context.route('**/*', async route => {
      const request = route.request();
      const url = new URL(request.url());
      if (!request.isNavigationRequest() || request.method() !== 'GET' || url.origin !== origin) {
        await route.abort();
        return;
      }
      if (url.href === fixture) {
        await route.fulfill({
          contentType: 'text/html',
          headers: {
            'content-security-policy': "default-src 'none'; form-action 'self'",
            'set-cookie': `workspace=${workspace}; HttpOnly; SameSite=Strict; Path=/`,
          },
          body: '<!doctype html><title>Workspace fixture</title><form action="/result">'
            + '<label>Test value <input name="value" maxlength="32" required></label>'
            + '<button>Submit</button></form>',
        });
      } else if (url.pathname === '/result') {
        const value = url.searchParams.get('value') ?? '';
        if (!/^[a-zA-Z0-9 -]{1,32}$/.test(value)) {
          await route.fulfill({ status: 400, body: 'Invalid fixture value' });
          return;
        }
        try {
          await awaitFixturePeers?.();
        } catch {
          await route.fulfill({ status: 504, body: 'Fixture submission barrier failed' });
          return;
        }
        await route.fulfill({
          contentType: 'text/html',
          headers: { 'content-security-policy': "default-src 'none'" },
          body: `<!doctype html><title>Fixture result</title><output>${value}</output>`,
        });
      } else {
        await route.abort();
      }
    });
    page = await context.newPage();
    page.setDefaultTimeout(5_000);
    page.setDefaultNavigationTimeout(5_000);
  }
  await page.goto(fixture);
  jobs?.prepare('DELETE FROM arrivals WHERE workspace = ?').run(workspace);
  checkpoint?.run('ready', null, workspace);
  return { state: 'ready' };
});

function requireForm() {
  if (page?.url() !== fixture) throw new Error('Open the fixture form first.');
  return page;
}

tool('fill_fixture', 'Fill the synthetic form with an innocuous test marker.', {
  value: z.string().regex(/^[a-zA-Z0-9 -]{1,32}$/),
}, async ({ value }) => {
  await requireForm().getByRole('textbox', { name: 'Test value' }).fill(value);
  checkpoint?.run('filled', null, workspace);
  return { state: 'filled' };
});

tool('submit_fixture', 'Click Submit and verify the synthetic result.', {}, async () => {
  const form = requireForm();
  const expected = await form.getByRole('textbox', { name: 'Test value' }).inputValue();
  await Promise.all([
    form.waitForURL(url => url.origin === origin && url.pathname === '/result'),
    form.getByRole('button', { name: 'Submit' }).click(),
  ]);
  const value = await form.locator('output').textContent();
  if (value !== expected) throw new Error('Fixture result did not match the submitted value.');
  checkpoint?.run('submitted', value, workspace);
  return { state: 'submitted', value };
});

tool('read_fixture', 'Read the form or result in this workspace only.', {}, async () => {
  if (!page) return { state: 'closed' };
  const cookies = await page.context().cookies(origin);
  if (cookies.find(cookie => cookie.name === 'workspace')?.value !== workspace) {
    throw new Error('Workspace cookie does not match its assignment.');
  }
  if (page.url() === fixture) {
    return { state: 'ready', value: await page.getByRole('textbox').inputValue() };
  }
  return { state: 'submitted', value: await page.locator('output').textContent() };
});

const transport = new StdioServerTransport();
server.server.onclose = () => { void shutdown(); };
async function shutdown() {
  if (stopping) return;
  stopping = true;
  await pending;
  try {
    await browser?.close();
  } finally {
    jobs?.close();
    await transport.close();
  }
}

for (const signal of ['SIGINT', 'SIGTERM']) {
  process.once(signal, () => { void shutdown(); });
}
process.stdin.once('end', () => { void shutdown(); });
await server.connect(transport);
