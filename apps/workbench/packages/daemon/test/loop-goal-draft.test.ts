import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import type { AddressInfo } from 'node:net';
import { AttachmentStore } from '../src/attachments.js';
import { createHttpServer } from '../src/http.js';
import { DEFAULT_MAX_RUNS, LoopGoalDraft, type GoalDraftResult } from '../src/loop-goal-draft.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';

const starter = {
  cwd: null,
  draft: { title: '监控产品线上反馈', objective: '持续监控当前产品的线上反馈，从已授权的数据源收集用户问题与建议。', completion: '每轮给出新增反馈与原始出处。', boundary: '只读取已授权的数据。' },
  schedule: { cron: '0 10 * * 1-5', prompt: '检查上次观察以来的产品反馈。', maxRuns: 20, endAt: null },
  source: { template: 'feedback' },
};
const candidate = {
  ...starter,
  draft: { title: 'demo-project · 上线效果追踪', objective: `持续跟进demo-project · 上线效果追踪，根据新证据调整下一步。`, completion: '交付可核对的结果与证据。', boundary: '只读采集与分析。' },
  schedule: { cron: '0 10 * * *', prompt: '只读检查上线后的指标。', maxRuns: null, endAt: null },
  source: { candidate: { id: 'c-1', category: 'launch', evidence: '最近 20 条 Git 提交中包含交付或修复活动' } },
};
const modelReply = (patch: Record<string, unknown> = {}) => JSON.stringify({
  objective: '针对 demo-project，持续核对近期发布后的错误与反馈。', completion: '每轮列出样本数、异常与原链接。', boundary: '只读；不改代码、不发布。',
  schedule: { cron: '0 10 * * *', prompt: '只读检查 demo-project 上线后的指标。', maxRuns: 7, endAt: null }, ...patch,
});

type Ask = { agent: string; prompt: string; model: string | null; signal?: AbortSignal };

function fixture() {
  const data = mkdtempSync(join(tmpdir(), 'loop-goal-draft-data-'));
  const cwd = mkdtempSync(join(tmpdir(), 'demo-project-'));
  const outside = mkdtempSync(join(tmpdir(), 'loop-goal-draft-outside-'));
  const store = new Store(data);
  const manager = new ThreadManager(store, new Map(), [cwd], new AttachmentStore(data));
  const asks: Ask[] = [];
  const drafts = (options: { ask?: (agent: string, prompt: string, opts: { model: string | null; signal: AbortSignal }) => Promise<string>; modelTimeoutMs?: number; readme?: (cwd: string) => string | null } = {}) =>
    new LoopGoalDraft(store, manager, options);
  type Ask = { agent: string; prompt: string; model: string | null; signal?: AbortSignal };
  const onAsk = (reply: string, asks: Ask[]) => async (agent: string, prompt: string, opts: { model: string | null; signal: AbortSignal }) => {
    asks.push({ agent, prompt, model: opts.model, signal: opts.signal });
    return reply;
  };
  return { data, cwd, outside, store, manager, asks, drafts, onAsk, async close() { await manager.shutdown(); store.close(); rmSync(data, { recursive: true, force: true }); rmSync(cwd, { recursive: true, force: true }); rmSync(outside, { recursive: true, force: true }); } };
}

test('goal draft: malformed bodies are refused before any model is asked', async () => {
  const f = fixture();
  const draft = f.drafts({ ask: async () => { assert.fail('no model is asked for an invalid body'); } });
  try {
    for (const body of [null, [], 'text', {}, { draft: {} }, { ...starter, draft: { ...starter.draft, objective: '  ' } }, { ...starter, draft: { ...starter.draft, title: 7 } },
      { ...starter, schedule: { ...starter.schedule, cron: 'every day' } }, { ...starter, schedule: { ...starter.schedule, cron: '0 10' } }, { ...starter, schedule: { ...starter.schedule, maxRuns: 0 } },
      { ...starter, schedule: { ...starter.schedule, maxRuns: 1.5 } }, { ...starter, schedule: { ...starter.schedule, maxRuns: 1001 } }, { ...starter, schedule: { ...starter.schedule, endAt: 'soon' } },
      { ...starter, schedule: { ...starter.schedule, endAt: '2027-02-30T00:00:00Z' } }, { ...starter, schedule: { ...starter.schedule, prompt: '' } }, { ...starter, source: {} }, { ...starter, source: { candidate: { evidence: 'no id' } } },
      { ...starter, source: { template: 'x', candidate: { id: 'c', evidence: 'e'.repeat(301) } } }, { ...starter, cwd: 7 }, { ...starter, cwd: '/definitely/not/here' }]) {
      await assert.rejects(draft.draft(body), (error: Error & { status?: number }) => error.status === 400, JSON.stringify(body));
    }
    await assert.rejects(draft.draft({ ...starter, cwd: f.outside }), (error: Error & { status?: number }) => error.status === 403, 'a directory outside the allowed workdirs');
    writeFileSync(join(f.cwd, 'a-file.txt'), 'not a workspace');
    await assert.rejects(draft.draft({ ...starter, cwd: join(f.cwd, 'a-file.txt') }), (error: Error & { status?: number }) => error.status === 400, 'a file is not a workspace');
  } finally { await f.close(); }
});

test('goal draft: without a configured agent the static draft comes back as sent, and never unbounded', async () => {
  const f = fixture();
  const draft = f.drafts({ ask: async () => { assert.fail('no agent configured, so no question'); } });
  try {
    const bounded = await draft.draft(starter);
    assert.deepEqual(bounded, { ...starter.draft, schedule: starter.schedule, generatedBy: 'rules' });
    const unbounded = await draft.draft(candidate);
    assert.equal(unbounded.generatedBy, 'rules');
    assert.equal(unbounded.title, candidate.draft.title); assert.equal(unbounded.objective, candidate.draft.objective);
    assert.deepEqual(unbounded.schedule, { ...candidate.schedule, maxRuns: DEFAULT_MAX_RUNS }, 'a cadence without a stop condition gets the default run cap');
    // The page bounds a cadence before the click and sends that: a cap that came with the request is never replaced by the default.
    const weekly = { ...candidate, schedule: { cron: '0 18 * * 4', prompt: '只读整理周报草稿。', maxRuns: 8, endAt: null } };
    assert.deepEqual((await draft.draft(weekly)).schedule, weekly.schedule, 'the cap the card showed comes back as sent');
    const until = await draft.draft({ ...candidate, schedule: { ...candidate.schedule, maxRuns: null, endAt: '2027-01-01T18:00:00+08:00' } });
    assert.deepEqual(until.schedule, { ...candidate.schedule, endAt: '2027-01-01T10:00:00.000Z' }, 'an end time is kept and normalized');
    assert.equal(f.store.hubSetting('loopDiscovery', null), null, 'nothing is written to the settings');
    for (const malformed of [null, [], 'codex']) {
      f.store.saveHubSetting('loopDiscovery', malformed);
      assert.equal((await draft.draft(candidate)).generatedBy, 'rules', `setting ${JSON.stringify(malformed)}`);
    }
  } finally { await f.close(); }
});

test('goal draft: the configured agent makes the texts concrete with the evidence and the workspace, and may correct the cadence', async () => {
  const f = fixture();
  writeFileSync(join(f.cwd, 'README.md'), `# demo-project\n\nWorkbench UI for LoopX.\n${'detail line\n'.repeat(80)}`);
  f.store.saveHubSetting('loopDiscovery', { agent: 'writer', model: 'model-small' });
  const draft = f.drafts({ ask: f.onAsk(modelReply(), f.asks), readme: undefined });
  try {
    const result = await draft.draft({ ...candidate, cwd: f.cwd });
    assert.deepEqual(result, { title: candidate.draft.title, objective: '针对 demo-project，持续核对近期发布后的错误与反馈。', completion: '每轮列出样本数、异常与原链接。', boundary: '只读；不改代码、不发布。',
      schedule: { cron: '0 10 * * *', prompt: '只读检查 demo-project 上线后的指标。', maxRuns: 7, endAt: null }, generatedBy: 'model' });
    assert.equal(f.asks.length, 1);
    assert.equal(f.asks[0].agent, 'writer'); assert.equal(f.asks[0].model, 'model-small'); assert.ok(f.asks[0].signal, 'the question can be cancelled');
    const prompt = f.asks[0].prompt;
    assert.match(prompt, /最近 20 条 Git 提交中包含交付或修复活动/, 'the evidence line reaches the model');
    assert.match(prompt, /"project":"demo-project-/, 'the project is named by its folder');
    assert.match(prompt, /Workbench UI for LoopX\./, 'the README head is the workspace context');
    assert.ok(!prompt.includes('detail line\ndetail line\ndetail line\ndetail line\ndetail line\ndetail line\ndetail line\ndetail line'), 'only the head of a long README is read');
    assert.match(prompt, /持续跟进demo-project · 上线效果追踪/, 'the static draft is the baseline');
    assert.match(prompt, /"maxRuns":null/, 'the cadence as sent is the baseline');
    assert.deepEqual(Object.keys(result).sort(), ['boundary', 'completion', 'generatedBy', 'objective', 'schedule', 'title'], 'no evidence or source comes back');
    // A confirmed cadence comes back as sent, and an end time replaces a run cap.
    const confirmed = await f.drafts({ ask: f.onAsk(modelReply({ schedule: { cron: '0 10 * * 1-5', prompt: '检查反馈。', maxRuns: null, endAt: '2027-03-01T00:00:00Z' } }), f.asks) }).draft(starter);
    assert.deepEqual(confirmed.schedule, { cron: '0 10 * * 1-5', prompt: '检查反馈。', maxRuns: null, endAt: '2027-03-01T00:00:00.000Z' });
    const template = await f.drafts({ ask: f.onAsk(modelReply(), f.asks) }).draft(starter);
    assert.match(f.asks.at(-1)!.prompt, /"template":"feedback"/);
    assert.equal(template.generatedBy, 'model');
    assert.equal(f.store.db.prepare('SELECT COUNT(*) AS n FROM events').get()!.n, 0, 'a draft writes nothing to the hub');
    assert.equal(f.store.db.prepare('SELECT COUNT(*) AS n FROM threads').get()!.n, 0);
  } finally { await f.close(); }
});

test('goal draft: a model that fails, times out or overreaches hands back the static draft', async () => {
  const f = fixture();
  f.store.saveHubSetting('loopDiscovery', { agent: 'writer', model: null });
  const asks: typeof f.asks = [];
  try {
    for (const [reply, timeoutMs] of [['not JSON', 500], [JSON.stringify({ completion: 'x' }), 500], [modelReply({ objective: '' }), 500], [modelReply({ objective: '长'.repeat(1501) }), 500], ['```json\nnot json\n```', 500]] as const) {
      const result = await f.drafts({ ask: f.onAsk(reply, asks), modelTimeoutMs: timeoutMs }).draft(candidate);
      assert.equal(result.generatedBy, 'rules', reply.slice(0, 40));
      assert.equal(result.objective, candidate.draft.objective);
      assert.deepEqual(result.schedule, { ...candidate.schedule, maxRuns: DEFAULT_MAX_RUNS });
    }
    const slow = await f.drafts({ ask: () => new Promise(() => {}), modelTimeoutMs: 20 }).draft(candidate);
    assert.equal(slow.generatedBy, 'rules', 'a model that never answers is abandoned');
    // Usable texts with an unusable cadence keep the texts and the cadence as sent.
    for (const schedule of [{ cron: '* * * * *', prompt: '每分钟', maxRuns: 5 }, { cron: '*/5 * * * *', prompt: '每五分钟', maxRuns: 5 }, { cron: '0 10 * * *', prompt: 'ok', maxRuns: 1000 },
      { cron: '0 10 * * *', prompt: '', maxRuns: 5 }, { cron: 'nope', prompt: 'x', maxRuns: 5 }, { cron: '0 10 * * *', prompt: 'ok', maxRuns: 5, endAt: 'soon' }, { cron: '0 10 * * *', prompt: 'ok', maxRuns: 5, endAt: '2027-02-30T00:00:00Z' }]) {
      const result = await f.drafts({ ask: f.onAsk(modelReply({ schedule }), asks) }).draft(candidate);
      assert.equal(result.generatedBy, 'model', JSON.stringify(schedule));
      assert.equal(result.objective, '针对 demo-project，持续核对近期发布后的错误与反馈。');
      assert.deepEqual(result.schedule, { ...candidate.schedule, maxRuns: DEFAULT_MAX_RUNS }, JSON.stringify(schedule));
    }
    // A usable cadence without a stop condition is kept and given the stop condition that was sent (the daemon's default only when none was).
    for (const input of [candidate, starter]) {
      const capped = await f.drafts({ ask: f.onAsk(modelReply({ schedule: { cron: '0 10 * * *', prompt: 'ok', maxRuns: null, endAt: null } }), asks) }).draft(input);
      assert.deepEqual(capped.schedule, { cron: '0 10 * * *', prompt: 'ok', maxRuns: DEFAULT_MAX_RUNS, endAt: null }, 'an unbounded proposal gets the default cap');
    }
    // The cap the card showed is the cap that is enabled: a weekly candidate arrives with 8, and a proposal without a stop keeps 8.
    const weekly = { ...candidate, schedule: { cron: '0 18 * * 4', prompt: '只读整理周报草稿。', maxRuns: 8, endAt: null } };
    const inherited = await f.drafts({ ask: f.onAsk(modelReply({ schedule: { cron: '0 18 * * 4', prompt: '只读整理周报。', maxRuns: null, endAt: null } }), asks) }).draft(weekly);
    assert.equal(inherited.generatedBy, 'model');
    assert.deepEqual(inherited.schedule, { cron: '0 18 * * 4', prompt: '只读整理周报。', maxRuns: 8, endAt: null }, 'an unbounded proposal inherits the cap that was sent, not the default');
    assert.equal(asks.length, 15, 'every path asked exactly once');
  } finally { await f.close(); }
});

test('goal draft: a README symlinked out of the allowed workdirs is not read; a link that stays inside is', async () => {
  const f = fixture();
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
  const f = fixture();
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
    assert.equal(result.title, starter.draft.title);
    assert.deepEqual(seen[0].opts, { model: null, title: 'Loop goal draft', signal: seen[0].opts.signal, recordPrompt: false, timeoutMs: 20_000 });
    assert.equal(seen[0].agent, 'codex');
    assert.equal(f.store.db.prepare('SELECT COUNT(*) AS n FROM events').get()!.n, 0, 'the question and its answer are not recorded by the hub');
    assert.equal(f.store.db.prepare('SELECT COUNT(*) AS n FROM threads').get()!.n, 0);
  } finally { await new Promise<void>(resolve => server.close(() => resolve())); await f.close(); }
});
