import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
assert.ok(html.includes('<script src="/bootstrap.js"></script>'));
const bootstrap = readFileSync(new URL('../public/bootstrap.js', import.meta.url), 'utf8');
const startup = bootstrap.match(/\/\/ loopx-goal-startup:start([\s\S]*?)\/\/ loopx-goal-startup:end/)?.[1];
assert.ok(startup);
const statusPath = '/api/loopx/status.json';
const evidencePath = '/api/loopx/api/chat/explore-results?goal_id=research&view=recent-evidence';

function boot(hash = '#/goals/research/overview', token = 'fixture-token', host = '') {
  const requests: Array<{
    path: string;
    signal: AbortSignal;
    authorization: string;
    resolve: (response: Response) => void;
    reject: () => void;
  }> = [];
  const listeners = new Map<string, () => void>();
  let timer: (() => void) | undefined;
  const location = { hash };
  const auth = { token, host };
  const window: Pick<Window, 'takeLoopxStartupRead' | 'getLoopxGoalStartup'> & Record<string, unknown> = {
    addEventListener: (name: string, listener: () => void) => listeners.set(name, listener),
    removeEventListener: (name: string) => listeners.delete(name),
  };
  runInNewContext(startup!, {
    AbortController, URLSearchParams, window, location,
    localStorage: { getItem: (key: string) => key === 'calli.token' ? auth.token : auth.host },
    setTimeout: (callback: () => void) => { timer = callback; return 1; },
    clearTimeout: () => { timer = undefined; },
    fetch: (path: string, options: { signal: AbortSignal; headers: { Authorization: string } }) => (
      new Promise<Response>((resolve, reject) => {
        requests.push({ path, signal: options.signal, authorization: options.headers.Authorization, resolve, reject });
      })
    ),
  });
  return {
    requests, window, auth,
    expire: () => timer?.(),
    navigate: (hash: string) => { location.hash = hash; listeners.get('hashchange')?.(); },
    hide: () => listeners.get('pagehide')?.(),
  };
}

test('the direct Goal boot starts both bounded reads and gives each to the first active matching reader', async () => {
  const { requests, window } = boot();
  assert.deepEqual(requests.map(request => request.path), [statusPath, evidencePath]);
  assert.ok(requests.every(request => request.authorization === 'Bearer fixture-token'));
  const read = window.takeLoopxStartupRead!;
  assert.equal(await read(evidencePath, 'changed-token'), null);
  assert.equal(await read(evidencePath.replace('research', 'unrelated'), 'fixture-token'), null);
  const first = new AbortController();
  const abandoned = read(evidencePath, 'fixture-token', first.signal);
  first.abort();
  const active = read(evidencePath, 'fixture-token');
  const status = read(statusPath, 'fixture-token');
  const response = new Response('{}');
  requests.forEach(request => request.resolve(response));
  assert.equal(await abandoned, null);
  assert.equal(await active, response);
  assert.equal(await status, response);
  assert.equal(await read(evidencePath, 'fixture-token'), null);
  assert.equal(window.takeLoopxStartupRead, undefined);
  assert.equal(window.getLoopxGoalStartup, undefined);
});

test('the startup requests cancel when the route changes or the short bootstrap window expires', async () => {
  const leaving = boot();
  const claimed = leaving.window.takeLoopxStartupRead!(evidencePath, 'fixture-token');
  leaving.navigate('#/goals/another/overview');
  assert.ok(leaving.requests.every(request => request.signal.aborted));
  leaving.requests.forEach(request => request.reject());
  assert.equal(await claimed, null);
  assert.equal(leaving.window.takeLoopxStartupRead, undefined);

  const slow = boot();
  const request = slow.requests[0]!;
  request.resolve(new Response('{}'));
  assert.ok(await slow.window.takeLoopxStartupRead!(statusPath, 'fixture-token'));
  slow.expire();
  assert.equal(request.signal.aborted, false, 'a claimed response can finish reading its body');
  assert.ok(slow.requests[1]?.signal.aborted);

  const hidden = boot();
  hidden.hide();
  assert.ok(hidden.requests.every(item => item.signal.aborted));
  assert.equal(hidden.window.takeLoopxStartupRead, undefined);
});

test('remote hosts, signed-out pages and other sections keep their regular read path', () => {
  assert.equal(boot('#/goals/research/tasks').requests.length, 0);
  assert.equal(boot('#/goals/%E0%A4%A/overview').requests.length, 0);
  assert.equal(boot('#/goals/research/overview', '').requests.length, 0);
  assert.equal(boot('#/goals/research/overview', 'fixture-token', 'remote-machine').requests.length, 0);
});

test('an unsuccessful startup reply leaves the original error handling to the normal request', async () => {
  const { requests, window } = boot();
  requests[0]?.resolve(new Response(null, { status: 502 }));
  assert.equal(await window.takeLoopxStartupRead!(statusPath, 'fixture-token'), null);
});

test('only a still-matching local Goal can start the early overview', () => {
  const binding = boot();
  const scope = binding.window.getLoopxGoalStartup!;
  assert.equal(scope()?.goalId, 'research');
  assert.equal(scope()?.route, '#/goals/research/overview');
  binding.auth.host = 'other-machine';
  assert.equal(scope(), null);
  binding.auth.host = '';
  binding.auth.token = 'another-token';
  assert.equal(scope(), null);
  binding.auth.token = 'fixture-token';
  binding.navigate('#/goals/another/overview');
  assert.equal(scope(), null);
  assert.equal(binding.window.getLoopxGoalStartup, undefined);
  assert.equal(boot('#/goals/research/files').window.getLoopxGoalStartup, undefined);
});
