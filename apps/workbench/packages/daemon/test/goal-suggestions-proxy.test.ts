import assert from 'node:assert/strict';
import { createServer, type IncomingMessage, type ServerResponse } from 'node:http';
import test from 'node:test';
import { isGoalSuggestions, proxyToCore } from '../src/adapters/loopx/proxy.js';

function listenEphemeral(handler: (req: IncomingMessage, res: ServerResponse) => void): Promise<{
  url: URL;
  close: () => Promise<void>;
}> {
  return new Promise((resolve, reject) => {
    const server = createServer(handler);
    server.once('error', reject);
    server.listen(0, '127.0.0.1', () => {
      const addr = server.address();
      if (!addr || typeof addr === 'string') {
        reject(new Error('Expected TCP address'));
        return;
      }
      resolve({
        url: new URL(`http://127.0.0.1:${addr.port}`),
        close: () => new Promise<void>(done => server.close(() => done())),
      });
    });
  });
}

test('isGoalSuggestions matches exact Goal suggestions routes and path params without regex drift', () => {
  assert.equal(isGoalSuggestions('/api/chat/goals/goal-1/suggestions'), true);
  assert.equal(isGoalSuggestions('/api/chat/goals/goal-1/suggestions/'), true);
  assert.equal(isGoalSuggestions('/api/chat/goals/goal-1/suggestions;v=1'), true);
  assert.equal(isGoalSuggestions('/api/chat/goals/goal-1/todo-supervise'), false);
  assert.equal(isGoalSuggestions('/api/chat/goals/goal-1/suggestions/extra'), false);
  assert.equal(isGoalSuggestions(null), false);
});

test('proxyToCore forwards GET suggestions read-only, gates POST on localOwner, and injects x-loopx-local-owner', async t => {
  const seen: Array<{ method: string; ownerHeader: string | undefined; body: string }> = [];
  const core = await listenEphemeral((req, res) => {
    const chunks: Buffer[] = [];
    req.on('data', (c: Buffer) => chunks.push(c));
    req.on('end', () => {
      seen.push({
        method: req.method ?? '',
        ownerHeader: typeof req.headers['x-loopx-local-owner'] === 'string' ? req.headers['x-loopx-local-owner'] : undefined,
        body: Buffer.concat(chunks).toString('utf8'),
      });
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: true, active_proposals: [] }));
    });
  });
  t.after(() => core.close());

  const front = await listenEphemeral((req, res) => {
    const localOwner = req.headers['x-test-owner'] === '1';
    const remoteCore = req.headers['x-test-remote'] === '1';
    const targetCore = remoteCore ? new URL('https://example.com:8767') : core.url;
    void proxyToCore(req, res, req.url ?? '/', '', targetCore, { localOwner });
  });
  t.after(() => front.close());

  // 1. GET forwards cleanly and strips untrusted incoming x-loopx-local-owner
  const getRes = await fetch(new URL('/api/chat/goals/goal-a/suggestions', front.url), {
    headers: { 'x-loopx-local-owner': '1' },
  });
  assert.equal(getRes.status, 200);
  assert.equal(seen.length, 1);
  assert.equal(seen[0]!.ownerHeader, undefined);

  // 2. POST without localOwner (e.g. read-only share token) fails closed with 403
  const deniedRes = await fetch(new URL('/api/chat/goals/goal-a/suggestions', front.url), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'x-loopx-local-owner': '1' },
    body: JSON.stringify({ operation: 'decide', proposal_id: 'sug_1', decision: 'adopt' }),
  });
  assert.equal(deniedRes.status, 403);
  assert.equal((await deniedRes.json() as { code: string }).code, 'owner_required');
  assert.equal(seen.length, 1);

  // 3. POST against non-local Core fails closed even when localOwner is true
  const remoteDenied = await fetch(new URL('/api/chat/goals/goal-a/suggestions', front.url), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'x-test-owner': '1', 'x-test-remote': '1' },
    body: JSON.stringify({ operation: 'decide', proposal_id: 'sug_1', decision: 'adopt' }),
  });
  assert.equal(remoteDenied.status, 403);
  assert.equal(seen.length, 1);

  // 4. POST with verified localOwner against loopback Core injects x-loopx-local-owner: 1
  const okRes = await fetch(new URL('/api/chat/goals/goal-a/suggestions', front.url), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'x-test-owner': '1' },
    body: JSON.stringify({ operation: 'decide', proposal_id: 'sug_1', decision: 'adopt', operation_id: 'op-1' }),
  });
  assert.equal(okRes.status, 200);
  assert.equal(seen.length, 2);
  assert.equal(seen[1]!.ownerHeader, '1');
});
