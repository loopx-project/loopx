import test from 'node:test';
import assert from 'node:assert/strict';
import { Api } from '../src/api';
import { setLocale, t } from '../src/i18n';
import { zh } from '../src/i18n/locales/zh';
import { en } from '../src/i18n/locales/en';
import { ja } from '../src/i18n/locales/ja';
import { LoopDiscoverySession, type DiscoveryView } from '../src/loopx/discovery-session';
import { discoveryErrorText, discoveryIsRunning, stepReasonText, visibleCandidates, type LoopDiscoveryCandidate, type LoopDiscoveryStatus } from '../src/loopx/discovery';
import { goalPrefill, starterTemplates } from '../src/loopx/starter-templates';
import { goalDraftInput } from '../src/loopx/goal-draft';
import { previewGoal } from '../src/loopx/launch';

const tick = () => new Promise<void>(resolve => setImmediate(resolve));
const status = (state: LoopDiscoveryStatus['state'], candidates: LoopDiscoveryCandidate[] = []): LoopDiscoveryStatus => ({
  id: 'scan-test', state, cwd: '/workspace', steps: [], candidates,
});
// Synthetic contract fixture, never a fallback for the production discovery endpoint.
const candidate: LoopDiscoveryCandidate = {
  id: 'candidate-test', category: 'feedback', source: 'git-activity',
  title: 'Synthetic feedback task', summary: 'Fixture summary', evidence: 'Fixture evidence: synthetic issue #1',
  objective: 'Review authorized feedback', completion: 'Link each finding to its evidence', boundary: 'Do not publish',
  suggestedPermission: 'read_only',
};
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

function sessionApi() {
  const gets: Array<{ cwd: string; signal?: AbortSignal; response: ReturnType<typeof deferred<LoopDiscoveryStatus>> }> = [];
  const posts: Array<{ input: { cwd?: string; force?: boolean }; signal?: AbortSignal; response: ReturnType<typeof deferred<LoopDiscoveryStatus>> }> = [];
  const dismisses: Array<{ id: string; signal?: AbortSignal; response: ReturnType<typeof deferred<{ ok: true; dismissed: string }>> }> = [];
  return {
    gets, posts, dismisses,
    api: {
      loopDiscovery(cwd: string, signal?: AbortSignal) { const response = deferred<LoopDiscoveryStatus>(); gets.push({ cwd, signal, response }); return response.promise; },
      discoverLoops(input: { cwd?: string; force?: boolean }, signal?: AbortSignal) { const response = deferred<LoopDiscoveryStatus>(); posts.push({ input, signal, response }); return response.promise; },
      dismissLoopCandidate(id: string, signal?: AbortSignal) { const response = deferred<{ ok: true; dismissed: string }>(); dismisses.push({ id, signal, response }); return response.promise; },
    },
  };
}

test('three starters and candidate prefill preserve complete editable fields in every locale', () => {
  try {
    for (const locale of ['zh', 'en', 'ja'] as const) {
      setLocale(locale);
      const templates = starterTemplates();
      assert.deepEqual(templates.map(row => row.id), ['feedback', 'ui', 'launch']);
      for (const row of templates) {
        for (const field of ['title', 'summary', 'objective', 'completion', 'boundary'] as const) assert.ok(row[field].trim());
        assert.ok(!('schedule' in row));
        assert.deepEqual(goalPrefill(row, '/workspace'), {
          text: row.objective, initialTitle: row.title, initialCompletion: row.completion, initialBoundary: row.boundary,
          initialPermission: row.suggestedPermission, initialCwd: '/workspace',
        });
      }
      assert.equal(templates[0].suggestedPermission, 'read_only');
      assert.equal(templates[1].suggestedPermission, 'workspace_auto');
    }
    setLocale('zh');
    assert.equal(goalPrefill({ ...candidate, cwd: '/candidate-workspace' }, '/draft').initialCwd, '/candidate-workspace');
    assert.equal(goalPrefill(candidate, '/draft').initialCwd, '/draft');
    assert.ok(!('suggestedSchedule' in goalPrefill(candidate, '/draft')));
    const keys = Object.keys(zh).filter(key => key.startsWith('loopStarter.') || key.startsWith('loopDiscovery.')) as Array<keyof typeof zh>;
    for (const dictionary of [en, ja]) for (const key of keys) assert.equal(typeof dictionary[key], typeof zh[key], key);
    assert.equal(en['loopDiscovery.cached'](1), 'View 1 candidate');
    assert.equal(en['loopDiscovery.cached'](2), 'View 2 candidates');
  } finally { setLocale('zh'); }
});

test('visible candidates only use endpoint rows, suppress dismissed ids and deduplicate', () => {
  assert.deepEqual(visibleCandidates(null, new Set()), []);
  assert.deepEqual(visibleCandidates(status('ready'), new Set()), []);
  const other = { ...candidate, id: 'other' };
  assert.deepEqual(visibleCandidates(status('ready', [candidate, candidate, other]), new Set([candidate.id])), [other]);
  for (const state of ['idle', 'ready', 'failed'] as const) assert.equal(discoveryIsRunning(status(state)), false);
  for (const state of ['collecting', 'judging'] as const) assert.equal(discoveryIsRunning(status(state)), true);
});

test('why a source was skipped or a scan failed is said in the language on screen; an unknown code is still named', () => {
  try {
    setLocale('zh');
    assert.equal(stepReasonText('cli_missing'), '找不到 lark-cli，这一项没有读取');
    assert.equal(stepReasonText('lark_not_logged_in'), '飞书尚未登录，这一项没有读取');
    assert.equal(stepReasonText('no_allowed_project'), '没有授权范围内的项目目录可读');
    assert.equal(stepReasonText('source_timeout'), '读取超时');
    assert.equal(stepReasonText('source_unavailable'), '暂时读取不到');
    assert.equal(stepReasonText('a_new_code'), '读取失败（a_new_code）');
    assert.equal(discoveryErrorText('discovery_unavailable'), '发现服务暂时不可用，请重试');
    assert.equal(discoveryErrorText('HTTP 503'), 'HTTP 503');
    assert.equal(t('loopDiscovery.stepCount', 1), '1 条候选'); assert.equal(t('loopDiscovery.stepCount', 3), '3 条候选');
    setLocale('en');
    assert.equal(stepReasonText('cli_missing'), 'lark-cli not found, so this source was not read');
    assert.equal(stepReasonText('a_new_code'), 'Read failed (a_new_code)');
    assert.equal(discoveryErrorText('discovery_unavailable'), 'Discovery is unavailable right now. Try again.');
    assert.equal(t('loopDiscovery.stepCount', 1), '1 candidate'); assert.equal(t('loopDiscovery.stepCount', 3), '3 candidates');
    setLocale('ja');
    assert.equal(stepReasonText('source_timeout'), '確認がタイムアウトしました');
    assert.equal(stepReasonText('a_new_code'), '取得失敗（a_new_code）');
    assert.equal(discoveryErrorText('discovery_unavailable'), '現在は発見を実行できません。もう一度お試しください。');
    assert.equal(t('loopDiscovery.stepCount', 2), '2 件の候補');
    // No code the daemon sends today reaches the screen as itself, in any language.
    for (const locale of ['zh', 'en', 'ja'] as const) {
      setLocale(locale);
      for (const code of ['cli_missing', 'lark_not_logged_in', 'no_allowed_project', 'source_timeout', 'source_unavailable']) {
        assert.ok(!stepReasonText(code).includes(code), `${locale}: ${code}`);
      }
      assert.ok(!discoveryErrorText('discovery_unavailable').includes('discovery_unavailable'), locale);
    }
  } finally { setLocale('zh'); }
});

test('discovery API preserves authenticated methods, cwd encoding, payloads and cancellation', async context => {
  const calls: Array<{ url: string; init?: RequestInit }> = [];
  context.mock.method(globalThis, 'fetch', async (input: unknown, init?: RequestInit) => {
    calls.push({ url: String(input), init });
    return Response.json(String(input).endsWith('/dismiss') ? { ok: true, dismissed: candidate.id } : status('ready', [candidate]));
  });
  const api = new Api('test-token');
  const controller = new AbortController();
  await api.loopDiscovery('/workspace/a b&c', controller.signal);
  await api.discoverLoops({ cwd: '/workspace/a b&c', force: true }, controller.signal);
  await api.dismissLoopCandidate(candidate.id, controller.signal);
  assert.deepEqual(calls.map(call => [call.url, call.init?.method]), [
    ['/api/loopx/discover?cwd=%2Fworkspace%2Fa%20b%26c', 'GET'], ['/api/loopx/discover', 'POST'], ['/api/loopx/discover/dismiss', 'POST'],
  ]);
  assert.deepEqual(JSON.parse(String(calls[1].init?.body)), { cwd: '/workspace/a b&c', force: true });
  assert.deepEqual(JSON.parse(String(calls[2].init?.body)), { id: candidate.id });
  for (const call of calls) {
    assert.equal(call.init?.signal, controller.signal);
    assert.equal(new Headers(call.init?.headers).get('Authorization'), 'Bearer test-token');
    assert.equal(new Headers(call.init?.headers).get('Accept-Language'), 'zh-CN');
  }
});

test('preview sends title, objective, acceptance, boundary and permission together on Core managed_runtime', async context => {
  let sent: unknown;
  context.mock.method(globalThis, 'fetch', async (_: unknown, init?: RequestInit) => { sent = JSON.parse(String(init?.body)); return Response.json({ proposalId: 'preview-test', executionOwner: 'core_turn' }); });
  const input = { agent: 'test-agent', cwd: '/workspace', permission: 'read_only' as const, title: 'Edited title', objective: 'Edited objective', completion: 'Edited acceptance', boundary: 'Edited boundary' };
  await previewGoal('test-token', input);
  assert.deepEqual(sent, { ...input, executionOwner: 'core_turn' });
});

test('initialization is read-only; opening supersedes stale GET and always POSTs, including cached results', async () => {
  const mock = sessionApi();
  const session = new LoopDiscoverySession(mock.api, '/workspace', () => undefined);
  try {
    session.initialize();
    assert.equal(mock.gets.length, 1);
    assert.equal(mock.posts.length, 0);
    session.open(); session.open();
    assert.equal(mock.posts.length, 1);
    assert.equal(mock.gets[0].signal?.aborted, true);
    mock.posts[0].response.resolve(status('ready', [candidate]));
    await tick();
    mock.gets[0].response.resolve(status('idle'));
    await tick();
    assert.equal(session.view.status?.state, 'ready');
    session.open();
    assert.equal(mock.posts.length, 2);
    assert.deepEqual(mock.posts[1].input, { cwd: '/workspace', force: false });
    mock.posts[1].response.resolve(status('ready', [candidate]));
    await tick();
    session.open(true);
    assert.equal(session.view.status, null);
    assert.deepEqual(mock.posts[2].input, { cwd: '/workspace', force: true });
  } finally { session.dispose(); }
});

test('running scans poll every 800ms, stop on ready, and dispose cancels pending polling', async context => {
  context.mock.timers.enable({ apis: ['setTimeout'] });
  const mock = sessionApi();
  const session = new LoopDiscoverySession(mock.api, '/workspace', () => undefined);
  try {
    session.open();
    mock.posts[0].response.resolve(status('collecting'));
    await tick();
    context.mock.timers.tick(799);
    assert.equal(mock.gets.length, 0);
    context.mock.timers.tick(1);
    assert.equal(mock.gets.length, 1);
    mock.gets[0].response.resolve(status('judging'));
    await tick();
    context.mock.timers.tick(800);
    mock.gets[1].response.resolve(status('ready', [candidate]));
    await tick();
    context.mock.timers.tick(8000);
    assert.equal(mock.gets.length, 2);
    session.open(true);
    mock.posts[1].response.resolve(status('collecting'));
    await tick();
    session.dispose();
    context.mock.timers.tick(8000);
    assert.equal(mock.gets.length, 2);
  } finally { session.dispose(); }
});

test('transport failure exposes an error without invented candidates and forced retry can recover to empty', async () => {
  const mock = sessionApi();
  const session = new LoopDiscoverySession(mock.api, '/workspace', () => undefined);
  try {
    session.open();
    mock.posts[0].response.reject(new Error('Discovery unavailable'));
    await tick();
    assert.equal(session.view.error, 'Discovery unavailable');
    assert.equal(session.view.busy, false);
    assert.deepEqual(visibleCandidates(session.view.status, session.view.dismissed), []);
    session.open(true);
    mock.posts[1].response.resolve(status('ready'));
    await tick();
    assert.equal(session.view.error, null);
    assert.equal(session.view.status?.state, 'ready');
    assert.deepEqual(session.view.status?.candidates, []);
  } finally { session.dispose(); }
});

test('dismiss is optimistic and idempotent while pending; failure restores only that candidate', async () => {
  const mock = sessionApi();
  const session = new LoopDiscoverySession(mock.api, '/workspace', () => undefined);
  try {
    const first = session.dismiss(candidate.id);
    await session.dismiss(candidate.id);
    assert.equal(mock.dismisses.length, 1);
    assert.equal(session.view.dismissed.has(candidate.id), true);
    const second = session.dismiss('other');
    mock.dismisses[1].response.resolve({ ok: true, dismissed: 'other' });
    await second;
    mock.dismisses[0].response.reject(new Error('Dismiss failed'));
    await first;
    assert.equal(session.view.dismissed.has(candidate.id), false);
    assert.equal(session.view.dismissed.has('other'), true);
    assert.equal(session.view.error, 'Dismiss failed');
  } finally { session.dispose(); }
});

test('directory/session disposal aborts scan and dismiss; late results never notify the old view', async () => {
  const mock = sessionApi();
  const views: DiscoveryView[] = [];
  const old = new LoopDiscoverySession(mock.api, '/old-workspace', view => views.push(view));
  old.open();
  const dismiss = old.dismiss(candidate.id);
  old.dispose();
  const count = views.length;
  assert.equal(mock.posts[0].signal?.aborted, true);
  assert.equal(mock.dismisses[0].signal?.aborted, true);
  mock.posts[0].response.resolve(status('ready', [candidate]));
  mock.dismisses[0].response.reject(new Error('aborted'));
  await dismiss; await tick();
  assert.equal(views.length, count);
  old.open(true); old.initialize();
  assert.equal(mock.posts.length, 1);
});
