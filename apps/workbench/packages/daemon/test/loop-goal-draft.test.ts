import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import type { AddressInfo } from 'node:net';
import { AttachmentStore } from '../src/attachments.js';
import { createHttpServer } from '../src/http.js';
import { LoopGoalDraft, type GoalDraftResult } from '../src/loop-goal-draft.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';

const starter = {
  cwd: null,
  draft: { title: '监控产品线上反馈', objective: '持续监控当前产品的线上反馈，从已授权的数据源收集用户问题与建议。', completion: '每轮给出新增反馈与原始出处。', boundary: '只读取已授权的数据。' },
  source: { template: 'feedback' },
};
const candidate = {
  ...starter,
  draft: { title: 'demo-project · 上线效果追踪', objective: `持续跟进demo-project · 上线效果追踪，根据新证据调整下一步。`, completion: '交付可核对的结果与证据。', boundary: '只读采集与分析。' },
  source: { candidate: { id: 'c-1', category: 'launch', evidence: '最近 20 条 Git 提交中包含交付或修复活动' } },
};
const modelReply = (patch: Record<string, unknown> = {}) => JSON.stringify({
  objective: '针对 demo-project，持续核对近期发布后的错误与反馈。', completion: '每轮列出样本数、异常与原链接。', boundary: '只读；不改代码、不发布。',
  schedule: { cron: '0 10 * * *', prompt: '只读检查 demo-project 上线后的指标。', maxRuns: 7, endAt: null }, ...patch,
});

type Ask = { agent: string; prompt: string; model: string | null; signal?: AbortSignal };

function stubAdapter(id: string) {
  return { id, label: id, available: async () => true, capabilities: { permissionModes: ['ask'] } } as any;
}

function fixture(agentIds: string[] = []) {
  const data = mkdtempSync(join(tmpdir(), 'loop-goal-draft-data-'));
  const cwd = mkdtempSync(join(tmpdir(), 'demo-project-'));
  const outside = mkdtempSync(join(tmpdir(), 'loop-goal-draft-outside-'));
  const store = new Store(data);
  const adapters = new Map(agentIds.map(id => [id, stubAdapter(id)]));
  const manager = new ThreadManager(store, adapters, [cwd], new AttachmentStore(data));
  const asks: Ask[] = [];
  const drafts = (options: { ask?: (agent: string, prompt: string, opts: { model: string | null; signal: AbortSignal }) => Promise<string>; modelTimeoutMs?: number; readme?: (cwd: string) => string | null } = {}) =>
    new LoopGoalDraft(store, manager, options);
  type Ask = { agent: string; prompt: string; model: string | null; signal?: AbortSignal };
  const onAsk = (reply: string, asks: Ask[]) => async (agent: string, prompt: string, opts: { model: string | null; signal: AbortSignal }) => {
    asks.push({ agent, prompt, model: opts.model, signal: opts.signal });
    return reply;
  };
  return { data, cwd, outside, store, manager, adapters, asks, drafts, onAsk, async close() { await manager.shutdown(); store.close(); rmSync(data, { recursive: true, force: true }); rmSync(cwd, { recursive: true, force: true }); rmSync(outside, { recursive: true, force: true }); } };
}

test('goal draft: malformed bodies are refused before any model is asked', async () => {
  const f = fixture();
  const draft = f.drafts({ ask: async () => { assert.fail('no model is asked for an invalid body'); } });
  try {
    for (const body of [null, [], 'text', {}, { draft: {} }, { ...starter, draft: { ...starter.draft, objective: '  ' } }, { ...starter, draft: { ...starter.draft, title: 7 } },
      { ...starter, source: {} }, { ...starter, source: { candidate: { evidence: 'no id' } } },
      { ...starter, source: { template: 'x', candidate: { id: 'c', evidence: 'e'.repeat(301) } } }, { ...starter, cwd: 7 }, { ...starter, cwd: '/definitely/not/here' }]) {
      await assert.rejects(draft.draft(body), (error: Error & { status?: number }) => error.status === 400, JSON.stringify(body));
    }
    await assert.rejects(draft.draft({ ...starter, cwd: f.outside }), (error: Error & { status?: number }) => error.status === 403, 'a directory outside the allowed workdirs');
    writeFileSync(join(f.cwd, 'a-file.txt'), 'not a workspace');
    await assert.rejects(draft.draft({ ...starter, cwd: join(f.cwd, 'a-file.txt') }), (error: Error & { status?: number }) => error.status === 400, 'a file is not a workspace');
  } finally { await f.close(); }
});

test('goal draft: without a configured agent the static draft comes back as sent, without a timer', async () => {
  const f = fixture();
  const draft = f.drafts({ ask: async () => { assert.fail('no agent configured, so no question'); } });
  try {
    const starterResult = await draft.draft(starter);
    assert.deepEqual(starterResult, { ...starter.draft, generatedBy: 'rules', fallbackReason: 'no_agent' });
    const candidateResult = await draft.draft(candidate);
    assert.equal(candidateResult.generatedBy, 'rules');
    assert.equal(candidateResult.fallbackReason, 'no_agent');
    assert.equal(candidateResult.title, candidate.draft.title); assert.equal(candidateResult.objective, candidate.draft.objective);
    assert.equal(f.store.hubSetting('loopDiscovery', null), null, 'nothing is written to the settings');
    for (const malformed of [null, [], 'codex']) {
      f.store.saveHubSetting('loopDiscovery', malformed);
      const res = await draft.draft(candidate);
      assert.equal(res.generatedBy, 'rules', `setting ${JSON.stringify(malformed)}`);
      assert.equal(res.fallbackReason, 'no_agent');
    }
  } finally { await f.close(); }
});

test('goal draft: the configured agent makes the texts concrete with the evidence and the workspace', async () => {
  const f = fixture(['writer']);
  writeFileSync(join(f.cwd, 'README.md'), `# demo-project\n\nWorkbench UI for LoopX.\n${'detail line\n'.repeat(80)}`);
  f.store.saveHubSetting('loopDiscovery', { agent: 'writer', model: 'model-small' });
  const draft = f.drafts({ ask: f.onAsk(modelReply(), f.asks), readme: undefined });
  try {
    const result = await draft.draft({ ...candidate, cwd: f.cwd });
    assert.deepEqual(result, { title: candidate.draft.title, objective: '针对 demo-project，持续核对近期发布后的错误与反馈。', completion: '每轮列出样本数、异常与原链接。', boundary: '只读；不改代码、不发布。',
      generatedBy: 'model', agent: 'writer', model: 'model-small' });
    assert.equal(f.asks.length, 1);
    assert.equal(f.asks[0].agent, 'writer'); assert.equal(f.asks[0].model, 'model-small'); assert.ok(f.asks[0].signal, 'the question can be cancelled');
    const prompt = f.asks[0].prompt;
    assert.match(prompt, /最近 20 条 Git 提交中包含交付或修复活动/, 'the evidence line reaches the model');
    assert.match(prompt, /"project":"demo-project-/, 'the project is named by its folder');
    assert.match(prompt, /Workbench UI for LoopX\./, 'the README head is the workspace context');
    assert.ok(!prompt.includes('detail line\ndetail line\ndetail line\ndetail line\ndetail line\ndetail line\ndetail line\ndetail line'), 'only the head of a long README is read');
    assert.match(prompt, /持续跟进demo-project · 上线效果追踪/, 'the static draft is the baseline');
    assert.doesNotMatch(prompt, /cron|maxRuns|schedule/);
    assert.deepEqual(Object.keys(result).sort(), ['agent', 'boundary', 'completion', 'generatedBy', 'model', 'objective', 'title'], 'no evidence or source comes back');
    const template = await f.drafts({ ask: f.onAsk(modelReply(), f.asks) }).draft(starter);
    assert.match(f.asks.at(-1)!.prompt, /"template":"feedback"/);
    assert.equal(template.generatedBy, 'model');
    assert.equal(template.agent, 'writer');
    assert.equal(template.model, 'model-small');
    assert.equal(f.store.db.prepare('SELECT COUNT(*) AS n FROM events').get()!.n, 0, 'a draft writes nothing to the hub');
    assert.equal(f.store.db.prepare('SELECT COUNT(*) AS n FROM threads').get()!.n, 0);
  } finally { await f.close(); }
});

test('goal draft: a model that fails, times out or overreaches hands back the static draft', async () => {
  const f = fixture(['writer']);
  f.store.saveHubSetting('loopDiscovery', { agent: 'writer', model: null });
  const asks: typeof f.asks = [];
  try {
    for (const [reply, timeoutMs] of [['not JSON', 500], [JSON.stringify({ completion: 'x' }), 500], [modelReply({ objective: '' }), 500], [modelReply({ objective: '长'.repeat(1501) }), 500], ['```json\nnot json\n```', 500]] as const) {
      const result = await f.drafts({ ask: f.onAsk(reply, asks), modelTimeoutMs: timeoutMs }).draft(candidate);
      assert.equal(result.generatedBy, 'rules', reply.slice(0, 40));
      assert.equal(result.fallbackReason, 'error');
      assert.equal(result.objective, candidate.draft.objective);
    }
    const slow = await f.drafts({ ask: () => new Promise(() => {}), modelTimeoutMs: 20 }).draft(candidate);
    assert.equal(slow.generatedBy, 'rules', 'a model that never answers is abandoned');
    assert.equal(slow.fallbackReason, 'timeout');
    const legacy = await f.drafts({ ask: f.onAsk(modelReply(), asks) }).draft({
      ...candidate, schedule: { cron: '* * * * *', prompt: 'must not be forwarded' },
    });
    assert.equal(legacy.generatedBy, 'model');
    assert.equal(legacy.agent, 'writer');
    assert.equal(legacy.model, null);
    assert.ok(!('schedule' in legacy));
    assert.doesNotMatch(asks.at(-1)!.prompt, /must not be forwarded/);
    assert.equal(asks.length, 6, 'each of the five invalid drafts and the legacy request asked once');
  } finally { await f.close(); }
});

test('P2 deadline: hanging listAgents consumes the unified timeout and late resolution never starts ask', async () => {
  const f = fixture(['writer', 'hanging']);
  f.store.saveHubSetting('loopDiscovery', { agent: 'writer', model: null });
  let askCalls = 0;
  const ask = async () => { askCalls += 1; return modelReply(); };
  let releaseDiscovery!: () => void;
  const discovery = new Promise<boolean>(resolve => { releaseDiscovery = () => resolve(true); });
  f.adapters.get('hanging')!.available = () => discovery;
  const draft = f.drafts({ ask, modelTimeoutMs: 40 });
  const releaseWatchdog = setTimeout(releaseDiscovery, 1500);
  let releaseAbortDiscovery: (() => void) | undefined;
  try {
    const started = Date.now();
    const result = await draft.draft({ ...candidate, agent: 'writer', model: null });
    assert.equal(result.generatedBy, 'rules');
    assert.equal(result.fallbackReason, 'timeout');
    assert.ok(Date.now() - started < 1000, 'the deadline fires while the unrelated adapter is still hanging');
    assert.equal(askCalls, 0);

    releaseDiscovery();
    await new Promise(resolve => setTimeout(resolve, 30));
    assert.equal(askCalls, 0, 'a late listAgents resolution must not start a model call after timeout');

    const abortDiscovery = new Promise<boolean>(resolve => { releaseAbortDiscovery = () => resolve(true); });
    f.adapters.get('hanging')!.available = () => abortDiscovery;
    const abortDraft = f.drafts({ ask, modelTimeoutMs: 5000 });
    const controller = new AbortController();
    const abortStarted = Date.now();
    const pending = abortDraft.draft({ ...candidate, agent: 'writer', model: null }, controller.signal);
    await new Promise(resolve => setTimeout(resolve, 20));
    controller.abort(new Error('client gone'));
    await assert.rejects(pending, /client gone/);
    assert.ok(Date.now() - abortStarted < 1000, 'external abort still rejects during candidate discovery');
    releaseAbortDiscovery?.();
    await new Promise(resolve => setTimeout(resolve, 20));
    assert.equal(askCalls, 0, 'aborted discovery must not start a late model call');
  } finally {
    clearTimeout(releaseWatchdog);
    releaseDiscovery();
    releaseAbortDiscovery?.();
    await f.close();
  }
});

test('goal draft: discovery time is deducted from the timeout passed to askOnce', async () => {
  const f = fixture(['writer']);
  f.store.saveHubSetting('loopDiscovery', { agent: 'writer', model: null });
  const listAgents = f.manager.listAgents.bind(f.manager);
  f.manager.listAgents = async () => {
    await new Promise(resolve => setTimeout(resolve, 30));
    return listAgents();
  };
  const timeouts: number[] = [];
  f.manager.askOnce = async (_agent, _prompt, opts) => {
    timeouts.push(opts.timeoutMs ?? -1);
    return modelReply();
  };
  const draft = f.drafts({ modelTimeoutMs: 500 });
  try {
    const result = await draft.draft(candidate);
    assert.equal(result.generatedBy, 'model');
    assert.deepEqual(timeouts.length, 1);
    assert.ok(timeouts[0] > 0 && timeouts[0] < 500, `askOnce gets only the remaining budget: ${timeouts[0]}`);
  } finally { await f.close(); }
});

test('goal draft: a README symlinked out of the allowed workdirs is not read; a link that stays inside is', async () => {
  const f = fixture(['writer']);
  const secret = 'SYNTHETIC-OUTSIDE-README-LINE';
  writeFileSync(join(f.outside, 'secret.txt'), `# not this project\n${secret}\n`);
  symlinkSync(join(f.outside, 'secret.txt'), join(f.cwd, 'README.md'));
  // The fallback is `README`, not `readme.md`: on a case-insensitive filesystem (macOS) that name is the same entry as the
  // link above, and writing it would go through the link into the file outside the workdirs.
  writeFileSync(join(f.cwd, 'README'), "# demo-project\n\nThe project's own readme.\n");
  f.store.saveHubSetting('loopDiscovery', { agent: 'writer', model: null });
  const draft = f.drafts({ ask: f.onAsk(modelReply(), f.asks) });
  try {
    assert.equal((await draft.draft({ ...candidate, cwd: f.cwd })).generatedBy, 'model');
    assert.ok(!f.asks[0].prompt.includes(secret), 'a README symlinked out of the allowed workdirs is not handed to the model');
    assert.match(f.asks[0].prompt, /The project's own readme\./, 'the next README name in the folder is read instead');
    rmSync(join(f.cwd, 'README'));
    await draft.draft({ ...candidate, cwd: f.cwd });
    assert.match(f.asks[1].prompt, /"readme":null/, 'with nothing else to read, the workspace context has no README');
    rmSync(join(f.cwd, 'README.md'));
    writeFileSync(join(f.cwd, 'docs.md'), '# demo-project\n\nLinked README inside the project.\n');
    symlinkSync(join(f.cwd, 'docs.md'), join(f.cwd, 'README.md'));
    await draft.draft({ ...candidate, cwd: f.cwd });
    assert.match(f.asks[2].prompt, /Linked README inside the project\./, 'a README symlinked inside the allowed workdirs is read');
  } finally { await f.close(); }
});

test('goal draft: the manager is asked through askOnce without recording the prompt, and HTTP serves it POST-only behind the hub token', async () => {
  const f = fixture(['codex']);
  const seen: Array<{ agent: string; opts: Record<string, unknown> }> = [];
  f.manager.askOnce = async (agent, prompt, opts) => { seen.push({ agent, opts: opts as Record<string, unknown> }); assert.match(prompt, /"template":"feedback"/); return modelReply(); };
  f.store.saveHubSetting('loopDiscovery', { agent: 'codex', model: null });
  const server = createHttpServer({ manager: f.manager, coreUrl: new URL('http://127.0.0.1:1'), token: 'synthetic-token', webDir: null, version: 'test' });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  const api = (method = 'POST', body: unknown = starter) => fetch(base + '/api/loopx/goal-draft', { method, headers: { Authorization: 'Bearer synthetic-token', 'Content-Type': 'application/json' }, body: method === 'GET' ? undefined : JSON.stringify(body) });
  try {
    assert.equal((await fetch(base + '/api/loopx/goal-draft', { method: 'POST' })).status, 401);
    assert.equal((await api('GET')).status, 405);
    assert.equal((await api('POST', {})).status, 400);
    const res = await api(); assert.equal(res.status, 200);
    const result = await res.json() as GoalDraftResult;
    assert.equal(result.generatedBy, 'model');
    assert.equal(result.agent, 'codex');
    assert.equal(result.model, null);
    assert.equal(result.title, starter.draft.title);
    const { timeoutMs, ...askOptions } = seen[0].opts;
    assert.deepEqual(askOptions, { model: null, title: 'Loop goal draft', signal: seen[0].opts.signal, recordPrompt: false });
    assert.ok(typeof timeoutMs === 'number' && timeoutMs > 0 && timeoutMs <= 20_000, `askOnce receives the remaining deadline: ${String(timeoutMs)}`);
    assert.equal(seen[0].agent, 'codex');
    assert.equal(f.store.db.prepare('SELECT COUNT(*) AS n FROM events').get()!.n, 0, 'the question and its answer are not recorded by the hub');
    assert.equal(f.store.db.prepare('SELECT COUNT(*) AS n FROM threads').get()!.n, 0);
  } finally { await new Promise<void>(resolve => server.close(() => resolve())); await f.close(); }
});

test('P2#1: an aborted HTTP client cancels a hanging goal-draft ask without waiting for the timeout', async () => {
  const f = fixture(['codex']);
  let askSignal: AbortSignal | undefined;
  f.manager.askOnce = async (_agent, _prompt, opts) => {
    askSignal = opts.signal;
    return new Promise<string>(() => {});
  };
  f.store.saveHubSetting('loopDiscovery', { agent: 'codex', model: null });
  const server = createHttpServer({ manager: f.manager, coreUrl: new URL('http://127.0.0.1:1'), token: 'synthetic-token', webDir: null, version: 'test' });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  const controller = new AbortController();
  const started = Date.now();
  const response = fetch(base + '/api/loopx/goal-draft', {
    method: 'POST',
    headers: { Authorization: 'Bearer synthetic-token', 'Content-Type': 'application/json' },
    body: JSON.stringify(starter),
    signal: controller.signal,
  });
  try {
    await new Promise(resolve => setTimeout(resolve, 120));
    assert.ok(!askSignal?.aborted, 'the model ask is running before client abort');
    controller.abort();
    await assert.rejects(response);
    // The server observes the socket close and propagates the abort through the draft race a tick later.
    await new Promise<void>((resolve, reject) => {
      const deadline = Date.now() + 2000;
      const tick = () => { if (askSignal?.aborted) resolve(); else if (Date.now() > deadline) reject(new Error('server did not abort the ask')); else setTimeout(tick, 10); };
      tick();
    });
    assert.ok(askSignal?.aborted, 'the server aborts the model call on client disconnect');
    assert.ok(Date.now() - started < 3000, 'abort is prompt, not a model-timeout wait');
  } finally {
    server.closeAllConnections?.();
    await new Promise<void>(resolve => server.close(() => resolve()));
    await f.close();
  }
});
