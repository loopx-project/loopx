#!/usr/bin/env node
import { createInterface } from 'node:readline';

if (process.argv.includes('--version')) { console.log('opencode v2.2.7'); process.exit(0); }
if (process.argv.includes('--help')) { console.log('OpenCode command line interface'); process.exit(0); }
createInterface({ input: process.stdin }).on('line', line => {
  const { id, method, params } = JSON.parse(line);
  if (id === undefined) return;
  let result = {};
  if (method === 'initialize') {
    result = { protocolVersion: 1, agentInfo: { name: 'opencode', version: '2.2.7' },
      agentCapabilities: { sessionCapabilities: { list: {}, fork: {} } }, authMethods: [] };
  } else if (method === 'session/list') {
    result = { sessions: [{ sessionId: 'source-thread', cwd: process.cwd() }] };
  } else if (method === 'session/fork' && params.sessionId === 'source-thread') {
    result = { sessionId: 'copied-thread' };
  }
  process.stdout.write(JSON.stringify({ jsonrpc: '2.0', id, result }) + '\n');
});
