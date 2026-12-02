import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js';
import { openSharedJobs } from './shared-job.mjs';

const script = fileURLToPath(new URL('./browser-mcp.mjs', import.meta.url));
const statusScript = fileURLToPath(new URL('./shared-job.mjs', import.meta.url));
const temp = mkdtempSync(join(tmpdir(), 'chromium-workspaces-'));
const database = join(temp, 'jobs.db');
const db = openSharedJobs(database);
db.exec(`
  CREATE TABLE job (job_id TEXT PRIMARY KEY, instructions TEXT NOT NULL);
  CREATE TABLE progress (
    workspace TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES job(job_id),
    state TEXT NOT NULL,
    value TEXT
  );
  CREATE TABLE arrivals (
    id INTEGER PRIMARY KEY,
    workspace TEXT NOT NULL UNIQUE REFERENCES progress(workspace),
    released INTEGER NOT NULL DEFAULT 0
  );
  INSERT INTO job VALUES ('fixture-1', 'Submit your own synthetic marker.');
  INSERT INTO progress VALUES ('alpha', 'fixture-1', 'assigned', NULL);
  INSERT INTO progress VALUES ('beta', 'fixture-1', 'assigned', NULL);
`);
db.close();

function status() {
  return JSON.parse(execFileSync(process.execPath, [statusScript, database], { encoding: 'utf8' }));
}

const workspaces = ['alpha', 'beta'].map(name => ({
  name,
  client: new Client({ name: `smoke-${name}`, version: '0.1.0' }),
  transport: new StdioClientTransport({ command: process.execPath, args: [script, name, database] }),
}));

async function call({ client, name: workspace }, name, args = {}) {
  const result = await client.callTool({ name, arguments: args });
  assert(!result.isError, JSON.stringify(result.content));
  const value = JSON.parse(result.content[0].text);
  assert.equal(value.workspace, workspace);
  return value;
}

try {
  await Promise.all(workspaces.map(({ client, transport }) => client.connect(transport)));
  await Promise.all(workspaces.map(async ({ client }) => {
    const { tools } = await client.listTools();
    assert.deepEqual(tools.map(tool => tool.name).sort(),
      ['fill_fixture', 'open_fixture', 'read_fixture', 'read_shared_job', 'submit_fixture']);
  }));
  const shared = await Promise.all(workspaces.map(workspace => call(workspace, 'read_shared_job')));
  assert(shared.every(job => job.job_id === 'fixture-1'
    && job.instructions === 'Submit your own synthetic marker.'));
  await Promise.all(workspaces.map(workspace => call(workspace, 'open_fixture')));
  const [alpha, beta] = workspaces;
  await call(alpha, 'fill_fixture', { value: 'alpha marker' });
  assert.equal((await call(beta, 'read_fixture')).value, '');
  await call(beta, 'fill_fixture', { value: 'beta marker' });
  const rejected = await alpha.client.callTool({
    name: 'fill_fixture', arguments: { value: 'wrong target', workspace: 'beta' },
  });
  assert(rejected.isError);
  const during = status();
  assert.deepEqual(during, [
    { workspace: 'alpha', state: 'filled', value: null },
    { workspace: 'beta', state: 'filled', value: null },
  ]);
  assert.equal((await call(alpha, 'read_fixture')).value, 'alpha marker');
  const results = await Promise.all(workspaces.map(worker => call(worker, 'submit_fixture')));
  const evidence = openSharedJobs(database, { readOnly: true });
  const arrivals = evidence.prepare('SELECT workspace, released FROM arrivals ORDER BY workspace').all();
  evidence.close();
  assert.deepEqual(JSON.parse(JSON.stringify(arrivals)), [
    { workspace: 'alpha', released: 1 },
    { workspace: 'beta', released: 1 },
  ]);
  for (const [index, workspace] of workspaces.entries()) {
    assert.equal(results[index].value, `${workspace.name} marker`);
    assert.deepEqual(await call(workspace, 'read_fixture'), results[index]);
  }
  assert.deepEqual(status(), results);
  console.log(JSON.stringify({ sharedJob: shared[0].job_id, beforeSubmission: during, arrivals, results }));
} finally {
  await Promise.allSettled(workspaces.map(({ client }) => client.close()));
  rmSync(temp, { recursive: true, force: true });
}
assert(workspaces.every(({ transport }) => transport.pid === null));
