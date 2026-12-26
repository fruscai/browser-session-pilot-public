# Contributing to Chromium workspace MCP pilot

Keep form inputs synthetic. When changing workspace isolation in `browser-mcp.mjs`, check that a value submitted in one workspace never appears in the other. Report the failing assertion without attaching profiles, cookies or screenshots.

From the repository root, run the following check in a POSIX shell.

```sh
npm ci --ignore-scripts && node mcp-smoke.mjs
python3 -B braiin-status-self-test.py
python3 -B pointer-isolation-self-test.py
```

## What to include in a change

Change one marker per client. Assert each readback matches its own marker and rejects the other workspace’s selector. Record browser isolation and native input as separate results.

Include the revision you tested and the first failing step. See [setup and troubleshooting](README.md) and [security guidance](SECURITY.md).
