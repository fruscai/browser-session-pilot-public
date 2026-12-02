import { createHash } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js';
import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js';
import { z } from 'zod';

// This is a saved synthetic capture. The probe does not open a browser or display.
const screenshot = new URL('./evidence/codex-social/profile.png', import.meta.url);
const digest = 'a14b8ee9ec2361d6170f3480f5a8cc08df8765a34fc4cebe9e9c69b66da206d8';
const server = new McpServer({ name: 'owned-desktop-screenshot', version: '0.1.0' });

server.registerTool('screenshot', {
  description: 'Return the pinned screenshot of the owned fictional profile fixture. This is a saved capture.',
  inputSchema: z.strictObject({}),
  annotations: { readOnlyHint: true, destructiveHint: false, openWorldHint: false },
}, async () => {
  const image = await readFile(screenshot);
  if (createHash('sha256').update(image).digest('hex') !== digest) {
    throw new Error('The synthetic screenshot did not match the pinned digest.');
  }
  return { content: [
    { type: 'image', data: image.toString('base64'), mimeType: 'image/png' },
    { type: 'text', text: 'Saved mock capture. Edit Experience, Inventory Steward. No browser was opened.' },
  ] };
});

await server.connect(new StdioServerTransport());
