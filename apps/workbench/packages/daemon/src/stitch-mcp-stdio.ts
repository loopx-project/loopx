#!/usr/bin/env node
/**
 * Stdio transport for the existing Stitch MCP HTTP endpoint.
 *
 * This process never opens the Goal store itself: all reads and writes stay in the running
 * daemon, where persistence, Core detail loading and the Goal scope share one owner.
 */

const MCP_PATH = '/api/loopx/stitch-mcp';

function endpointFromEnv(env: NodeJS.ProcessEnv): URL {
  const explicit = env.LOOPX_STITCH_MCP_URL?.trim();
  const base = env.LOOPX_WORKBENCH_URL?.trim()
    || `http://127.0.0.1:${env.LOOPX_WORKBENCH_PORT?.trim() || '8787'}`;
  const endpoint = new URL(explicit || MCP_PATH, explicit ? undefined : base);
  if (endpoint.protocol !== 'http:' && endpoint.protocol !== 'https:') {
    throw new Error('Stitch MCP endpoint must use HTTP or HTTPS');
  }
  if (endpoint.username || endpoint.password) {
    throw new Error('Stitch MCP endpoint must not contain userinfo');
  }

  const goalId = env.LOOPX_STITCH_GOAL_ID?.trim();
  if (goalId) {
    if (goalId.length > 200 || /[\u0000-\u001f\u007f]/.test(goalId)) {
      throw new Error('LOOPX_STITCH_GOAL_ID is invalid');
    }
    endpoint.searchParams.set('goalId', goalId);
  }
  const writes = env.LOOPX_STITCH_ALLOW_WRITES?.trim();
  if (writes === '1' || writes === 'true') endpoint.searchParams.set('write', '1');
  if (writes === '0' || writes === 'false') endpoint.searchParams.delete('write');
  return endpoint;
}

const endpoint = endpointFromEnv(process.env);
const token = process.env.LOOPX_STITCH_TOKEN?.trim() || process.env.LOOPX_WORKBENCH_TOKEN?.trim() || '';

function responseIds(message: unknown): Array<string | number | null> {
  const entries = Array.isArray(message) ? message : [message];
  const ids: Array<string | number | null> = [];
  for (const entry of entries) {
    if (entry && typeof entry === 'object' && !Array.isArray(entry) && 'id' in entry) {
      const id = (entry as { id?: unknown }).id;
      if (id === undefined) continue;
      ids.push(typeof id === 'string' || typeof id === 'number' || id === null ? id : null);
    }
  }
  return ids;
}

function upstreamError(message: unknown, text: string): void {
  const ids = responseIds(message);
  if (!ids.length) return; // A notification has no response, including transport errors.
  if (Array.isArray(message)) {
    const response = ids.map(id => ({ jsonrpc: '2.0' as const, id, error: { code: -32603, message: text } }));
    process.stdout.write(`${JSON.stringify(response)}\n`);
    return;
  }
  const id = ids[0] ?? null;
  process.stdout.write(`${JSON.stringify({ jsonrpc: '2.0', id, error: { code: -32603, message: text } })}\n`);
}

async function forward(line: string): Promise<void> {
  let message: unknown;
  try {
    message = JSON.parse(line);
  } catch {
    process.stdout.write(`${JSON.stringify({
      jsonrpc: '2.0', id: null, error: { code: -32700, message: 'Parse error' },
    })}\n`);
    return;
  }

  let response: Response;
  try {
    response = await fetch(endpoint, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: JSON.stringify(message),
      redirect: 'error',
      signal: AbortSignal.timeout(60_000),
    });
  } catch {
    upstreamError(message, 'Stitch MCP daemon is unavailable');
    return;
  }

  const text = await response.text();
  if (!response.ok) {
    upstreamError(message, `Stitch MCP daemon returned HTTP ${response.status}`);
    return;
  }
  if (!text.trim()) return; // HTTP 202: notification or batch containing only notifications.
  try {
    // Validate before touching stdout so a truncated upstream response cannot corrupt framing.
    JSON.parse(text);
  } catch {
    upstreamError(message, 'Stitch MCP daemon returned invalid JSON');
    return;
  }
  process.stdout.write(`${text.trim()}\n`);
}

process.stdin.setEncoding('utf8');
let buffer = '';
for await (const chunk of process.stdin) {
  buffer += chunk;
  let newline = buffer.indexOf('\n');
  while (newline >= 0) {
    const line = buffer.slice(0, newline).trim();
    buffer = buffer.slice(newline + 1);
    if (line) await forward(line);
    newline = buffer.indexOf('\n');
  }
}
if (buffer.trim()) await forward(buffer.trim());
