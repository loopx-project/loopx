import { test } from 'node:test';
import assert from 'node:assert/strict';
import type { AddressInfo } from 'node:net';
import { mkdtempSync, mkdirSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { AttachmentStore } from '../src/attachments.js';
import { Workdirs } from '../src/workdirs.js';
import { StewardLedgerService } from '../src/steward-ledger.js';
import { createHttpServer } from '../src/http.js';
import { HttpError } from '../src/errors.js';
import { LoopxService } from '../src/adapters/loopx/service.js';
import type { StewardTaskPlanItemInput } from '../src/steward-dispatch.js';
import type { AgentAdapter, AgentSession, StartSessionOptions, TurnHooks, TurnInput, TurnResult } from '../src/adapters/types.js';

type Script = (input: TurnInput, hooks: TurnHooks) => Promise<TurnResult>;
const CLOSEOUT = '<closeout status="done" merged="no" deployed="n/a">\ndid: Fixed export quoting\nverified: synthetic tests pass\n</closeout>';
const WINDOW = 72 * 60 * 60_000;
class FakeAdapter implements AgentAdapter {
  readonly id = 'codex'; readonly label = 'Fake';
  readonly capabilities = { resume: true, approvals: true, permissionModes: ['ask', 'auto_edit', 'full_access'] as const,
    effortLevels: [], images: false, deleteSession: false, history: false, quota: false,
    fork: false, forkAt: false, multiAccount: false, forkInto: false };
  scripts: Script[] = []; prompts: string[] = [];
  async available() { return true; }
  async models() { return []; }
  async commands() { return []; }
  resumeCommand(id: string) { return `fake resume ${id}`; }
  sessionOrigin(): 'cli' { return 'cli'; }
  async start(opts: StartSessionOptions): Promise<AgentSession> {
    let cancel = () => {};
    return { agentSessionId: opts.resumeSessionId ?? 'fake-session',
      prompt: (input, hooks) => new Promise<TurnResult>((resolve, reject) => {
        this.prompts.push(input.text); cancel = () => resolve({ stopReason: 'cancelled' });
        const script = this.scripts.shift() ?? (async (_input, h) => {
          h.emit({ type: 'message.delta', data: { text: CLOSEOUT } }); return { stopReason: 'end_turn' };
        });
        script(input, hooks).then(resolve, reject);
      }), cancel: async () => cancel(), close: async () => cancel() };
  }
}
async function waitFor(check: () => boolean) {
  const deadline = Date.now() + 4000;
  while (!check()) {
    if (Date.now() > deadline) throw new Error('fixture did not settle');
    await new Promise(resolve => setTimeout(resolve, 10));
  }
}
async function harness(legacy = false, wakeEnabled = false) {
  const dir = mkdtempSync(join(tmpdir(), 'steward-review-backlog-'));
  const cwd = join(dir, 'repo'); mkdirSync(cwd);
  const dataDir = join(dir, 'data'); const store = new Store(dataDir);
  const now = Date.parse('2026-12-01T10:00:00Z');
  if (legacy) store.db.exec(`CREATE TABLE steward_task_supervision (
    task_id TEXT PRIMARY KEY, rework_count INTEGER NOT NULL DEFAULT 0,
    review_status TEXT NOT NULL DEFAULT 'pending', last_reviewed_turn_id TEXT,
    last_summary TEXT, last_findings_json TEXT, escalated_at TEXT, updated_at TEXT NOT NULL);
    INSERT INTO steward_task_supervision VALUES ('legacy', 2, 'pending_verification', 'old-turn',
      'Keep evidence', '[]', NULL, '2026-11-01T00:00:00Z')`);
  const adapter = new FakeAdapter(); const adapters = new Map<string, AgentAdapter>([['codex', adapter]]);
  const manager = new ThreadManager(store, adapters, new Workdirs([cwd]), new AttachmentStore(dataDir));
  const options = { store, manager, adapters, dataDir, wakeEnabled, wakeDebounceMs: 80, wakeNow: () => now, wakeStartedAtMs: now,
    supervision: { enabled: true, startTimer: false, autoReviewOnIdle: false, now: () => now } };
  const ledger = new StewardLedgerService(options);
  const server = createHttpServer({ manager, trusted: true, version: 'test', stewardLedger: ledger });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  const post = async (body: unknown, path = '/api/steward/tasks/review/batch') => {
    const response = await fetch(base + path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    return { status: response.status, body: await response.json() as Record<string, any> };
  };
  const task = async (overrides: Partial<StewardTaskPlanItemInput> = {}, text = CLOSEOUT) => {
    adapter.scripts.push(async (_input, hooks) => {
      hooks.emit({ type: 'message.delta', data: { text } }); return { stopReason: 'end_turn' };
    });
    const plan = await ledger.dispatch.taskPlan({ tasks: [{ title: 'Export repair', objective: 'Fix export',
      doneWhen: ['Export tests pass'], cwd, workspace: 'none', ...overrides }] });
    const item = plan.tasks[0]!;
    await waitFor(() => ledger.dispatch.getTask(item.id)?.status === 'idle');
    store.db.prepare('UPDATE steward_tasks SET updated_at = ?, settled_at = ? WHERE id = ?').run(new Date(now).toISOString(), new Date(now).toISOString(), item.id);
    return ledger.dispatch.getTask(item.id)!;
  };
  const row = (id: string) => store.db.prepare('SELECT * FROM steward_task_supervision WHERE task_id = ?').get(id) as Record<string, any> | undefined;
  const surface = (at = now) => ledger.inbox.surface(at);
  const cleanup = async () => {
    await manager.shutdown(); await new Promise<void>(resolve => server.close(() => resolve()));
    ledger.dispose(); store.close(); rmSync(dir, { recursive: true, force: true });
  };
  return { store, manager, ledger, adapter, cwd, dataDir, now, options, task, post, row, surface, cleanup };
}
const result = (action: string, updated: string[] = [], skipped: unknown[] = [], failed: unknown[] = []) => ({ ok: true, action, updated, skipped, failed });
function fillTaskWindow(store: Store, templateId: string) {
  const columns = (store.db.prepare('PRAGMA table_info(steward_tasks)').all() as Array<{ name: string }>).map(x => x.name);
  const values = columns.map(name => name === 'id' ? '?' : name === 'thread_id' ? 'NULL' : name === 'status' ? "'completed'" : name);
  const insert = store.db.prepare(`INSERT INTO steward_tasks (${columns.join(',')}) SELECT ${values.join(',')} FROM steward_tasks WHERE id = ?`);
  store.transaction(() => { for (let i = 0; i < 200; i++) insert.run(`filler-${i}`, templateId); });
}

for (const action of ['accept', 'dismiss'] as const) test(`HTTP batch ${action}: trim/dedupe, persistence and terminal decisions are immutable`, async () => {
  const h = await harness();
  try {
    const a = await h.task(); const b = await h.task();
    assert.equal(h.ledger.supervision.listTaskReviews(a.id).length, 0);
    const response = await h.post({ taskIds: [` ${a.id} `, b.id, a.id, ` ${b.id}`], action, reason: '  Owner decision  ' });
    assert.equal(response.status, 200); assert.deepEqual(response.body, result(action, [a.id, b.id]));
    for (const item of [a, b]) {
      assert.equal(h.ledger.dispatch.getTask(item.id)?.status, action === 'accept' ? 'completed' : 'idle');
      assert.equal(h.row(item.id)?.review_status, action === 'accept' ? 'accepted' : 'dismissed_by_owner');
      const reviews = h.ledger.supervision.listTaskReviews(item.id);
      assert.equal(reviews.length, action === 'accept' ? 1 : 0);
      if (action === 'accept') {
        assert.equal(reviews[0]!.verdict, 'accepted'); assert.equal(reviews[0]!.summary, 'Owner decision');
        assert.equal(reviews[0]!.closeout?.verification, 'agent_reported');
      } else {
        assert.equal(h.row(item.id)?.dismiss_reason, 'Owner decision');
        assert.equal(h.row(item.id)?.dismissed_at, new Date(h.now).toISOString());
      }
      const before = h.row(item.id);
      for (const again of ['accept', 'dismiss'] as const) {
        const repeated = await h.ledger.supervision.reviewTasksBatch({ taskIds: [item.id], action: again, reason: 'Must not overwrite' });
        assert.equal(repeated.updated.length, 0); assert.equal(repeated.skipped.length, 1); assert.equal(repeated.failed.length, 0);
        assert.deepEqual(h.row(item.id), before);
      }
    }
    assert.equal(h.ledger.supervision.memory.list({ projectRoot: h.cwd }).length, action === 'accept' ? 2 : 0);
    assert.equal((await h.surface()).stewardReviewing.length, 0);
  } finally { await h.cleanup(); }
});
for (const body of [{}, { action: 'rework' }]) test(`accepted task rejects legacy HTTP ${Object.keys(body).length ? 'rework' : 'empty review'} without changing acceptance`, async () => {
  const h = await harness();
  try {
    const item = await h.task(); await h.ledger.supervision.reviewTasksBatch({ taskIds: [item.id], action: 'accept' });
    const task = h.ledger.dispatch.getTask(item.id); const sup = h.row(item.id);
    const receipts = h.ledger.supervision.listTaskReviews(item.id); const memory = h.ledger.supervision.memory.list({ projectRoot: h.cwd });
    const response = await h.post(body, `/api/steward/tasks/${item.id}/review`);
    assert.deepEqual(h.row(item.id), sup); assert.deepEqual(h.ledger.dispatch.getTask(item.id), task);
    assert.deepEqual(h.ledger.supervision.listTaskReviews(item.id), receipts);
    assert.deepEqual(h.ledger.supervision.memory.list({ projectRoot: h.cwd }), memory); assert.equal(response.status, 409);
  } finally { await h.cleanup(); }
});
for (const closure of ['done', 'archived'] as const) test(`escalated idle task disappears from escalation projections when parent is ${closure}`, async () => {
  const h = await harness();
  try {
    const item = await h.task(); const parent = await h.manager.createThread({ agent: 'codex', cwd: h.cwd, title: 'Parent' });
    await h.ledger.supervision.reviewTask(item.id, { verdict: 'rework', forceEscalate: true });
    h.store.db.prepare('UPDATE steward_tasks SET return_route_json = ? WHERE id = ?').run(JSON.stringify({ parentThreadId: parent.id }), item.id);
    assert.ok(h.ledger.supervision.getEscalatedReviews().some(x => x.taskId === item.id));
    assert.ok((await h.surface()).inlineCards.some(x => x.kind === 'review_escalated' && x.taskId === item.id));
    const sup = h.row(item.id); const receipts = h.ledger.supervision.listTaskReviews(item.id);
    if (closure === 'done') h.store.setThreadProgress(parent.id, { doneAt: new Date(h.now).toISOString() });
    else h.store.updateThread(parent.id, { archivedAt: new Date(h.now).toISOString() });
    assert.equal(h.ledger.supervision.getEscalatedReviews().some(x => x.taskId === item.id), false);
    const surface = await h.surface();
    assert.equal(surface.inlineCards.some(x => x.kind === 'review_escalated' && x.taskId === item.id), false);
    assert.deepEqual(h.row(item.id), sup); assert.deepEqual(h.ledger.supervision.listTaskReviews(item.id), receipts);
    assert.equal(h.ledger.dispatch.getTask(item.id)?.status, 'idle');
  } finally { await h.cleanup(); }
});
test('dismiss preserves prior review evidence, reviews and memory and cannot be revived by old review APIs or automatic tick', async () => {
  const h = await harness();
  try {
    const item = await h.task();
    await h.ledger.supervision.reviewTask(item.id);
    // Historical two-round tasks must not let the legacy rework reset revive dismissal.
    h.store.db.prepare('UPDATE steward_task_supervision SET rework_count = 2 WHERE task_id = ?').run(item.id);
    h.ledger.supervision.grantTaskSupervision(item.id, { actions: ['review'] });
    const before = h.row(item.id)!; const reviews = h.ledger.supervision.listTaskReviews(item.id);
    const memory = h.ledger.supervision.memory.list({ projectRoot: h.cwd });
    assert.deepEqual((await h.post({ taskIds: [item.id], action: 'dismiss' })).body, result('dismiss', [item.id]));
    for (const field of ['last_summary', 'last_findings_json', 'last_reviewed_turn_id', 'rework_count', 'escalated_at']) assert.deepEqual(h.row(item.id)?.[field], before[field]);
    assert.equal(h.row(item.id)?.dismiss_reason, null);
    // A newer turn defeats last-reviewed-turn deduplication: dismissal itself must fence auto-review.
    await h.manager.startTurn(item.threadId!, { text: 'New worker evidence' });
    await waitFor(() => h.store.getThread(item.threadId!)?.status === 'idle');
    const auto = new StewardLedgerService({ ...h.options, supervision: { ...h.options.supervision, autoReviewOnIdle: true } });
    try { assert.equal((await auto.supervision.tick(h.now)).reviewsRun, 0); } finally { auto.dispose(); }
    const dismissed = h.row(item.id);
    await assert.rejects(h.ledger.supervision.reviewTask(item.id, { verdict: 'accepted' }), /task_review_dismissed/);
    await assert.rejects(h.ledger.supervision.resolveEscalatedReview(item.id, 'rework'), /task_review_dismissed/);
    assert.deepEqual(h.row(item.id), dismissed);
    for (const body of [{ action: 'accept' }, { verdict: 'accepted' }, { action: 'rework' }, {}]) {
      const old = await h.post(body, `/api/steward/tasks/${item.id}/review`);
      assert.equal(old.status, 409); assert.match(old.body.error, /task_review_dismissed/);
      assert.deepEqual(h.row(item.id), dismissed);
    }
    assert.equal(h.ledger.dispatch.getTask(item.id)?.status, 'idle');
    assert.deepEqual(h.ledger.supervision.listTaskReviews(item.id), reviews);
    assert.deepEqual(h.ledger.supervision.memory.list({ projectRoot: h.cwd }), memory);
    assert.equal(h.row(item.id)?.review_status, 'dismissed_by_owner');
    assert.equal((await h.surface()).stewardReviewing.some(x => x.threadId === item.threadId), false);
  } finally { await h.cleanup(); }
});
test('owner dismissal during independent automatic review prevents stale acceptance from committing', async () => {
  const h = await harness();
  let entered = false; let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  const auto = new StewardLedgerService({ ...h.options, supervision: { ...h.options.supervision, autoReviewOnIdle: true,
    independentReviewer: async () => { entered = true; await gate; return { verdict: 'accepted', summary: 'Stale acceptance', findings: [] }; } } });
  let ticking: ReturnType<typeof auto.supervision.tick> | undefined;
  try {
    const item = await h.task(); h.ledger.supervision.grantTaskSupervision(item.id, { actions: ['review'] });
    ticking = auto.supervision.tick(h.now); await waitFor(() => entered);
    assert.deepEqual((await h.post({ taskIds: [item.id], action: 'dismiss', reason: 'Retire review' })).body, result('dismiss', [item.id]));
    const dismissed = h.row(item.id); release(); await ticking;
    assert.deepEqual(h.row(item.id), dismissed); assert.equal(h.ledger.dispatch.getTask(item.id)?.status, 'idle');
    assert.equal(h.ledger.supervision.listTaskReviews(item.id).length, 0);
    assert.equal(h.ledger.supervision.memory.list({ projectRoot: h.cwd }).length, 0);
    assert.equal((await h.surface()).stewardReviewing.length, 0);
  } finally { release(); await ticking; auto.dispose(); await h.cleanup(); }
});
test('a plain reply stays unverified and read-only tasks cannot be sent for rework', async () => {
  const h = await harness();
  try {
    const item = await h.task({}, 'All done.');
    const result = await h.ledger.supervision.reviewTask(item.id);
    assert.equal(result.verdict, 'pending_verification');
    assert.equal(h.ledger.dispatch.getTask(item.id)?.status, 'idle');
    const read = await h.task({ readonly: true });
    await assert.rejects(h.ledger.supervision.reviewTask(read.id, { verdict: 'rework' }), /readonly_task/);
    assert.equal(h.adapter.prompts.length, 2);
    assert.equal(h.ledger.supervision.listTaskReviews(read.id).length, 0);
  } finally { await h.cleanup(); }
});

test('manual and automatic reviewers cannot dispatch the same rework round twice', async () => {
  const h = await harness();
  const original = h.ledger.dispatch.agentSend.bind(h.ledger.dispatch);
  let sends = 0;
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  let first: Promise<unknown> | undefined;
  try {
    const item = await h.task();
    h.ledger.supervision.grantTaskSupervision(item.id);
    h.adapter.scripts.push(async () => ({ stopReason: 'end_turn' }));
    h.ledger.dispatch.agentSend = async (...args) => {
      sends++;
      if (sends === 1) await gate;
      return original(...args);
    };
    first = h.ledger.supervision.reviewTask(item.id, { verdict: 'rework', automatic: true });
    await waitFor(() => sends > 0);
    await assert.rejects(h.ledger.supervision.reviewTask(item.id, { verdict: 'rework' }), /task_review_inactive/);
    release();
    await first;
    assert.equal(sends, 1);
    assert.equal(h.store.listTurns(item.threadId!).length, 2);
    assert.equal(h.row(item.id)?.rework_count, 1);
    assert.equal(h.ledger.supervision.listTaskReviews(item.id).length, 1);
  } finally { release(); await first?.catch(() => undefined); await h.cleanup(); }
});

for (const outcome of ['resolved', 'rejected'] as const) test(`owner dismiss fences an awaiting legacy rework send when ${outcome}`, async () => {
  const h = await harness(); const original = h.ledger.dispatch.agentSend;
  let entered = false; let release!: (value: Awaited<ReturnType<typeof original>>) => void; let reject!: (error: Error) => void;
  const gate = new Promise<Awaited<ReturnType<typeof original>>>((resolve, fail) => { release = resolve; reject = fail; });
  let review: ReturnType<typeof h.ledger.supervision.reviewTask> | undefined;
  try {
    const item = await h.task(); const sent = { threadId: item.threadId!, turnId: 'synthetic-rework-turn', queuedId: null, previousLastTurnId: item.lastTurnId };
    h.ledger.dispatch.agentSend = async () => { entered = true; return gate; };
    review = h.ledger.supervision.reviewTask(item.id, { verdict: 'rework', summary: 'Needs correction' });
    const refused = assert.rejects(review, /task_review_inactive/);
    await waitFor(() => entered);
    assert.deepEqual((await h.post({ taskIds: [item.id], action: 'dismiss' })).body, result('dismiss', [item.id]));
    const task = h.ledger.dispatch.getTask(item.id); const dismissed = h.row(item.id);
    if (outcome === 'resolved') release(sent); else reject(new Error('synthetic send failure'));
    await refused;
    assert.deepEqual(h.ledger.dispatch.getTask(item.id), task); assert.deepEqual(h.row(item.id), dismissed);
    assert.equal(task?.status, 'idle'); assert.equal(dismissed?.review_status, 'dismissed_by_owner');
    assert.equal(h.ledger.supervision.listTaskReviews(item.id).length, 0);
    assert.equal(h.ledger.supervision.memory.list({ projectRoot: h.cwd }).length, 0);
  } finally {
    reject(new Error('fixture shutdown')); await review?.catch(() => undefined);
    h.ledger.dispatch.agentSend = original; await h.cleanup();
  }
});
for (const intervention of ['dismiss', 'task_fence', 'thread_fence', 'thread_promote', 'parent_done', 'parent_archived', 'revoke_grant'] as const)
  test(`real Loopx startup setup rework guard: ${intervention} stops turn.started and stale evidence writes`, async () => {
  const h = await harness(); const adapter = h.adapter as AgentAdapter; const location = adapter.sessionLocation;
  let entered = false; let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  let review: ReturnType<typeof h.ledger.supervision.reviewTask> | undefined;
  try {
    const item = await h.task(); await h.ledger.supervision.reviewTask(item.id);
    const parent = await h.manager.createThread({ agent: 'codex', cwd: h.cwd, title: 'Parent' });
    h.store.db.prepare('UPDATE steward_tasks SET return_route_json = ? WHERE id = ?').run(JSON.stringify({ parentThreadId: parent.id }), item.id);
    const other = intervention.startsWith('thread_') ? await h.task() : null;
    h.ledger.supervision.grantTaskSupervision(item.id, { actions: ['review', 'rework'] });
    const starts = h.store.listEventsOfType(item.threadId!, 'turn.started').length; const prompts = h.adapter.prompts.length;
    const receipts = h.ledger.supervision.listTaskReviews(item.id);
    const loopx = new LoopxService({ dataDir: h.dataDir, adapters: h.options.adapters, dirs: new Workdirs([h.cwd]) });
    loopx.attach(h.manager); h.manager.loopx = loopx;
    adapter.sessionLocation = async () => { entered = true; await gate; return { configDir: join(h.dataDir, 'fake-config'), sessionPath: null }; };
    review = h.ledger.supervision.reviewTask(item.id, { verdict: 'rework', summary: 'Needs correction', automatic: intervention === 'revoke_grant' });
    const settled = review.then(() => null, error => error); await waitFor(() => entered);
    if (intervention === 'dismiss') assert.deepEqual((await h.post({ taskIds: [item.id], action: 'dismiss' })).body, result('dismiss', [item.id]));
    if (intervention === 'task_fence') h.store.db.prepare('UPDATE steward_tasks SET supervision_fenced = 1 WHERE id = ?').run(item.id);
    if (other) h.store.db.prepare(`UPDATE steward_tasks SET thread_id = ?, ${intervention === 'thread_fence' ? 'supervision_fenced = 1' : "promoted_goal_id = 'synthetic-goal'"} WHERE id = ?`).run(item.threadId!, other.id);
    if (intervention === 'parent_done') h.store.setThreadProgress(parent.id, { doneAt: new Date(h.now).toISOString() });
    if (intervention === 'parent_archived') h.store.updateThread(parent.id, { archivedAt: new Date(h.now).toISOString() });
    if (intervention === 'revoke_grant') h.ledger.supervision.revokeTaskSupervision(item.id, 'Owner revoked while setup awaited');
    const before = h.row(item.id); release(); const error = await settled;
    assert.equal(h.store.listEventsOfType(item.threadId!, 'turn.started').length, starts); assert.equal(h.adapter.prompts.length, prompts);
    assert.deepEqual(h.row(item.id), before); assert.deepEqual(h.ledger.supervision.listTaskReviews(item.id), receipts);
    assert.equal(h.ledger.dispatch.getTask(item.id)?.status, 'idle'); assert.ok(error instanceof HttpError && [403, 409].includes(error.status));
  } finally { release(); await review?.catch(() => undefined); adapter.sessionLocation = location; h.manager.loopx = null; await h.cleanup(); }
});
for (const queued of [false, true]) for (const intervention of ['none', 'dismiss', 'done', 'archived'] as const)
  test(`main wake rechecks ${intervention} at ${queued ? 'real dequeue' : 'debounce delivery'}`, async () => {
  const h = await harness(false, true); let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  try {
    const item = await h.task(); const parent = await h.manager.createThread({ agent: 'codex', cwd: h.cwd, title: 'Main conversation' });
    if (queued) {
      h.adapter.scripts.push(async () => { await gate; return { stopReason: 'end_turn' }; });
      await h.manager.startTurn(parent.id, { text: 'Existing owner work' }); await waitFor(() => h.adapter.prompts.length === 2);
    }
    const starts = Number(queued); const prompts = h.adapter.prompts.length;
    h.store.db.prepare('UPDATE steward_tasks SET return_route_json = ? WHERE id = ?')
      .run(JSON.stringify({ channel: 'main_conversation', parentThreadId: parent.id, originId: parent.id }), item.id);
    const signal = { reason: 'idle' as const, turnId: item.lastTurnId };
    assert.equal(h.ledger.dispatch.notifyMainWake(item.id, signal), true);
    if (queued) await waitFor(() => h.manager.threadView(parent.id).queued.length === 1);
    if (intervention === 'dismiss') assert.deepEqual((await h.post({ taskIds: [item.id], action: 'dismiss' })).body, result('dismiss', [item.id]));
    if (intervention === 'done') h.store.setThreadProgress(parent.id, { doneAt: new Date(h.now).toISOString() });
    if (intervention === 'archived') h.store.updateThread(parent.id, { archivedAt: new Date(h.now).toISOString() });
    const closed = h.store.getThread(parent.id)!; release();
    if (intervention === 'none') await waitFor(() => h.store.listEventsOfType(parent.id, 'turn.started').length === starts + 1 && h.store.getThread(parent.id)?.status === 'idle');
    else if (queued) await waitFor(() => h.store.getThread(parent.id)?.status === 'idle' && Boolean(h.manager.threadView(parent.id).queued[0]?.error));
    else await new Promise(resolve => setTimeout(resolve, 180));
    assert.equal(h.store.listEventsOfType(parent.id, 'turn.started').length, starts + Number(intervention === 'none'));
    assert.equal(h.adapter.prompts.length, prompts + Number(intervention === 'none'));
    assert.equal(h.store.getThread(parent.id)?.doneAt, closed.doneAt); assert.equal(h.store.getThread(parent.id)?.archivedAt, closed.archivedAt);
    if (intervention === 'dismiss') assert.equal(h.row(item.id)?.review_status, 'dismissed_by_owner');
    if (!queued && intervention !== 'none') {
      assert.equal(h.ledger.dispatch.getTask(item.id)?.mainWakeFingerprint ?? null, null);
      assert.equal(h.ledger.dispatch.getTask(item.id)?.mainWokenAt ?? null, null);
      assert.equal(h.ledger.dispatch.notifyMainWake(item.id, signal), false);
    }
  } finally { release(); await h.cleanup(); }
});
const badInputs: ReadonlyArray<readonly [string, { taskIds?: unknown; action?: unknown; reason?: unknown }]> = [
  ['empty ids', { taskIds: [], action: 'accept' }], ['missing ids', { action: 'accept' }],
  ['non-array ids', { taskIds: 'task', action: 'accept' }], ['bad action', { taskIds: ['task'], action: 'rework' }],
  ['missing action', { taskIds: ['task'] }], ['blank id', { taskIds: ['task', ' \t'], action: 'dismiss' }],
  ['numeric id', { taskIds: ['task', 1], action: 'accept' }], ['null id', { taskIds: [null], action: 'accept' }],
  ['object id', { taskIds: [{}], action: 'accept' }], ['bad reason', { taskIds: ['task'], action: 'dismiss', reason: {} }],
  ['null reason', { taskIds: ['task'], action: 'dismiss', reason: null }],
  ['101 raw duplicates', { taskIds: Array(101).fill('task'), action: 'dismiss' }],
  ['101 unique ids', { taskIds: Array.from({ length: 101 }, (_, i) => `task-${i}`), action: 'accept' }],
] as const;
for (const [name, input] of badInputs) test(`batch rejects ${name} before any mutation through service and HTTP`, async () => {
  const h = await harness();
  try {
    const item = await h.task();
    const body = { action: input.action, reason: input.reason, taskIds: Array.isArray(input.taskIds)
      ? input.taskIds.map(id => id === 'task' ? item.id : id) : input.taskIds };
    await assert.rejects(h.ledger.supervision.reviewTasksBatch(body), (e: unknown) => e instanceof HttpError && e.status === 400);
    assert.equal((await h.post(body)).status, 400);
    assert.equal(h.row(item.id), undefined); assert.equal(h.ledger.dispatch.getTask(item.id)?.status, 'idle');
    assert.equal(h.ledger.supervision.listTaskReviews(item.id).length, 0);
  } finally { await h.cleanup(); }
});
test('100 raw duplicate ids are allowed and missing tasks are skipped, not failed', async () => {
  const h = await harness();
  try {
    const item = await h.task();
    assert.deepEqual((await h.post({ taskIds: Array(100).fill(` ${item.id} `), action: 'dismiss', reason: '' })).body, result('dismiss', [item.id]));
    assert.deepEqual(await h.ledger.supervision.reviewTasksBatch({ taskIds: ['missing', ' missing '], action: 'accept' }),
      result('accept', [], [{ taskId: 'missing', reason: 'task_not_found' }]));
  } finally { await h.cleanup(); }
});
test('fenced, promoted, invalid task state and unavailable thread are skipped without side effects', async () => {
  const h = await harness();
  try {
    const ids: string[] = [];
    for (const patch of ["supervision_fenced = 1", "promoted_goal_id = 'goal-synthetic'", "readonly = 1", "done_when_json = '[]'",
      "status = 'running'", "status = 'awaiting_approval'", "status = 'queued_workspace'", "status = 'completed'",
      "status = 'cancelled'", "status = 'failed'", "status = 'user_intervened'", 'thread_id = NULL']) {
      const item = await h.task(); ids.push(item.id); h.store.db.prepare(`UPDATE steward_tasks SET ${patch} WHERE id = ?`).run(item.id);
    }
    for (const patch of ['running', 'archived', 'done', 'missing']) {
      const item = await h.task(); ids.push(item.id);
      if (patch === 'running') h.store.updateThread(item.threadId!, { status: 'running' });
      if (patch === 'archived') h.store.updateThread(item.threadId!, { archivedAt: new Date(h.now).toISOString() });
      if (patch === 'done') h.store.setThreadProgress(item.threadId!, { doneAt: new Date(h.now).toISOString() });
      if (patch === 'missing') h.store.db.prepare("UPDATE steward_tasks SET thread_id = 'missing-thread' WHERE id = ?").run(item.id);
    }
    const inherited = await h.task(); ids.push(inherited.id);
    const fence = await h.task();
    h.store.db.prepare('UPDATE steward_tasks SET thread_id = ?, supervision_fenced = 1 WHERE id = ?').run(inherited.threadId!, fence.id);
    for (const action of ['accept', 'dismiss'] as const) {
      const response = await h.post({ taskIds: ids, action }); assert.equal(response.status, 200);
      assert.deepEqual(response.body.updated, []); assert.deepEqual(response.body.failed, []);
      assert.deepEqual(response.body.skipped.map((x: any) => x.taskId), ids);
      assert.ok(response.body.skipped.every((x: any) => typeof x.reason === 'string' && x.reason.length > 0));
    }
    assert.ok(ids.every(id => !h.row(id))); assert.equal(h.ledger.supervision.memory.list({ projectRoot: h.cwd }).length, 0);
  } finally { await h.cleanup(); }
});
for (const kind of ['question', 'approval'] as const) test(`idle task with native pending ${kind} is skipped`, async () => {
  const h = await harness();
  try {
    const item = await h.task();
    h.adapter.scripts.push(async (_input, hooks) => {
      if (kind === 'question') await hooks.requestInput!({ id: 'question', title: 'Choose', questions: [{ id: 'q', question: 'Proceed?', options: [] }] });
      else await hooks.requestApproval({ title: 'Approve', options: [{ optionId: 'yes', name: 'Yes', kind: 'allow_once' }], toolCall: {} });
      return { stopReason: 'end_turn' };
    });
    await h.manager.startTurn(item.threadId!, { text: 'Await owner' });
    await waitFor(() => h.manager.threadView(item.threadId!).waiting);
    h.store.db.prepare("UPDATE steward_tasks SET status = 'idle' WHERE id = ?").run(item.id);
    h.store.updateThread(item.threadId!, { status: 'idle' });
    for (const action of ['dismiss', 'accept'] as const) {
      const response = await h.post({ taskIds: [item.id], action });
      assert.deepEqual(response.body, result(action, [], [{ taskId: item.id, reason: 'thread_not_reviewable' }]));
    }
    assert.equal(h.row(item.id), undefined);
  } finally { await h.cleanup(); }
});
for (const action of ['accept', 'dismiss'] as const) test(`batch ${action} isolates a real SQLite write failure and continues`, async () => {
  const h = await harness();
  try {
    const broken = await h.task(); const good = await h.task();
    h.store.db.exec(`CREATE TEMP TRIGGER fail_review BEFORE INSERT ON steward_task_supervision
      WHEN NEW.task_id = '${broken.id}' BEGIN SELECT RAISE(ABORT, 'synthetic write failure'); END`);
    const response = await h.post({ taskIds: [broken.id, 'missing', good.id], action });
    assert.equal(response.status, 200);
    assert.deepEqual(response.body, result(action, [good.id], [{ taskId: 'missing', reason: 'task_not_found' }], [{ taskId: broken.id, error: 'synthetic write failure' }]));
    assert.equal(h.row(broken.id), undefined); assert.equal(h.ledger.dispatch.getTask(broken.id)?.status, 'idle');
    assert.equal(h.ledger.supervision.listTaskReviews(broken.id).length, 0);
    assert.ok(h.ledger.supervision.memory.list({ projectRoot: h.cwd }).every(x => x.taskId !== broken.id));
  } finally { await h.cleanup(); }
});
test('batch accept rolls back all acceptance effects when review INSERT fails and continues with the good item', async () => {
  const h = await harness();
  try {
    const broken = await h.task(); const good = await h.task();
    h.store.db.exec(`CREATE TEMP TRIGGER fail_review_record BEFORE INSERT ON steward_task_reviews
      WHEN NEW.task_id = '${broken.id}' BEGIN SELECT RAISE(ABORT, 'synthetic review record failure'); END`);
    const response = await h.post({ taskIds: [broken.id, good.id], action: 'accept' });
    assert.equal(response.status, 200);
    assert.deepEqual(response.body, result('accept', [good.id], [], [{ taskId: broken.id, error: 'synthetic review record failure' }]));
    assert.equal(h.ledger.dispatch.getTask(broken.id)?.status, 'idle'); assert.notEqual(h.row(broken.id)?.review_status, 'accepted');
    assert.equal(h.ledger.supervision.listTaskReviews(broken.id).length, 0);
    const memory = h.ledger.supervision.memory.list({ projectRoot: h.cwd });
    assert.ok(memory.every(x => x.taskId !== broken.id)); assert.ok(memory.some(x => x.taskId === good.id));
    assert.equal(h.ledger.dispatch.getTask(good.id)?.status, 'completed'); assert.equal(h.row(good.id)?.review_status, 'accepted');
    assert.equal(h.ledger.supervision.listTaskReviews(good.id).length, 1);
  } finally { await h.cleanup(); }
});
test('batch acceptance stays updated when only project memory projection fails', async () => {
  const h = await harness(); const memory = h.ledger.supervision.memory; const original = memory.record;
  try {
    const item = await h.task(); memory.record = () => { throw new Error('synthetic memory write'); };
    const response = await h.post({ taskIds: [item.id], action: 'accept' });
    assert.equal(response.status, 200); assert.deepEqual(response.body, result('accept', [item.id]));
    assert.equal(h.ledger.dispatch.getTask(item.id)?.status, 'completed'); assert.equal(h.row(item.id)?.review_status, 'accepted');
    assert.equal(h.ledger.supervision.listTaskReviews(item.id).length, 1); assert.equal(memory.list({ projectRoot: h.cwd }).length, 0);
    assert.ok(h.store.db.prepare("SELECT 1 FROM steward_supervision_events WHERE task_id = ? AND kind = 'accepted_memory_projection_failed'").get(item.id));
  } finally { memory.record = original; await h.cleanup(); }
});
test('review age uses settledAt then updatedAt, with exact 72h boundary and honest total/recent/backlog counts', async () => {
  const h = await harness();
  try {
    const a = await h.task(); const b = await h.task(); const c = await h.task();
    h.store.db.prepare('UPDATE steward_tasks SET settled_at = ?, updated_at = ? WHERE id = ?')
      .run(new Date(h.now - WINDOW).toISOString(), new Date(h.now - WINDOW - 9999).toISOString(), a.id);
    h.store.db.prepare('UPDATE steward_tasks SET settled_at = ?, updated_at = ? WHERE id = ?')
      .run(new Date(h.now - WINDOW - 1).toISOString(), new Date(h.now).toISOString(), b.id);
    h.store.db.prepare('UPDATE steward_tasks SET settled_at = NULL, updated_at = ? WHERE id = ?').run(new Date(h.now - WINDOW).toISOString(), c.id);
    const first = await h.surface(); const buckets = new Map(first.stewardReviewing.map(x => [x.taskId, x.reviewAgeBucket]));
    assert.equal(buckets.get(a.id), 'recent'); assert.equal(buckets.get(b.id), 'stale_backlog'); assert.equal(buckets.get(c.id), 'recent');
    assert.equal(first.counts.stewardReviewing, 3); assert.equal(first.counts.stewardReviewingRecent, 2); assert.equal(first.counts.stewardReviewingBacklog, 1);
    const later = await h.surface(h.now + 1);
    assert.equal(later.counts.stewardReviewing, later.stewardReviewing.length);
    assert.equal(later.counts.stewardReviewingRecent, 0); assert.equal(later.counts.stewardReviewingBacklog, 3);
  } finally { await h.cleanup(); }
});
test('clean summaries select worker closeout, thread report then criteria count without claiming acceptance', async () => {
  const h = await harness();
  try {
    const a = await h.task(); const b = await h.task({}, 'Draft ready'); const c = await h.task({ doneWhen: ['Tests pass', 'Docs updated'] }, 'Draft ready');
    h.store.setThreadProgress(a.threadId!, { report: { stage: 'review', note: 'Lower priority report', at: new Date(h.now).toISOString() } });
    h.store.setThreadProgress(b.threadId!, { report: { stage: 'review', note: 'Export report ready', at: new Date(h.now).toISOString() } });
    await h.ledger.supervision.tick(h.now);
    const surface = await h.surface();
    for (const [id, source, summary] of [[a.id, 'worker_closeout', 'Fixed export quoting'], [b.id, 'thread_report', 'Export report ready'], [c.id, 'criteria_count', '待核验 2 项验收标准']]) {
      const item = surface.stewardReviewing.find(x => x.taskId === id)!;
      assert.ok(item); assert.equal(item.summarySource, source); assert.equal(item.summary, summary);
      assert.doesNotMatch(item.summary!, /Worker 自述|<closeout|steward_accepted/);
      assert.equal(h.ledger.dispatch.getTask(id!)?.status, 'idle');
    }
    assert.equal(h.ledger.supervision.memory.list({ projectRoot: h.cwd }).length, 0);
  } finally { await h.cleanup(); }
});
for (const outsideLimit of [false, true]) test(`parent archive/done and dismiss suppress linked report fallback${outsideLimit ? ' beyond listTasks limit200' : ''}`, async () => {
  const h = await harness();
  try {
    const hidden: string[] = [];
    for (const closure of ['archived', 'done'] as const) for (const routeKind of ['parentThreadId', 'originId'] as const) {
      const parent = await h.manager.createThread({ agent: 'codex', cwd: h.cwd, title: 'Parent' });
      const item = await h.task(); hidden.push(item.id);
      const route = routeKind === 'parentThreadId' ? { parentThreadId: parent.id } : { channel: 'main_conversation', originId: parent.id };
      h.store.db.prepare('UPDATE steward_tasks SET return_route_json = ? WHERE id = ?').run(JSON.stringify(route), item.id);
      h.store.setThreadProgress(item.threadId!, { report: { stage: 'review', note: 'Hidden report', at: new Date(h.now).toISOString() } });
      if (closure === 'archived') h.store.updateThread(parent.id, { archivedAt: new Date(h.now).toISOString() });
      else h.store.setThreadProgress(parent.id, { doneAt: new Date(h.now).toISOString() });
      assert.equal(h.ledger.dispatch.isTaskParentClosed(h.ledger.dispatch.getTask(item.id)!), true);
    }
    const dismissed = await h.task(); hidden.push(dismissed.id);
    h.store.setThreadProgress(dismissed.threadId!, { report: { stage: 'review', note: 'Dismissed report', at: new Date(h.now).toISOString() } });
    await h.ledger.supervision.reviewTasksBatch({ taskIds: [dismissed.id], action: 'dismiss' });
    const visible = await h.task();
    h.store.setThreadProgress(visible.threadId!, { report: { stage: 'review', note: 'Visible report', at: new Date(h.now).toISOString() } });
    if (outsideLimit) {
      h.store.db.prepare('UPDATE steward_tasks SET settled_at = NULL, updated_at = ? WHERE id = ?')
        .run(new Date(h.now - WINDOW - 1).toISOString(), visible.id);
      h.store.db.prepare('UPDATE threads SET updated_at = ? WHERE id = ?').run(new Date(h.now).toISOString(), visible.threadId!);
      fillTaskWindow(h.store, visible.id);
      assert.equal(h.ledger.dispatch.listTasks({ limit: 200 }).length, 200);
      assert.ok(h.ledger.dispatch.listTasks({ limit: 200 }).every(x => !hidden.includes(x.id) && x.id !== visible.id));
    }
    const surface = await h.surface();
    assert.ok(surface.stewardReviewing.some(x => x.taskId === visible.id));
    assert.ok(surface.stewardReviewing.every(x => !hidden.includes(x.taskId ?? '')));
    assert.equal(surface.counts.stewardReviewing, 1);
    if (outsideLimit) {
      const fallback = surface.stewardReviewing.find(x => x.taskId === visible.id)!;
      assert.equal(fallback.summarySource, 'thread_report'); assert.equal(fallback.summary, 'Visible report');
      assert.equal(fallback.reviewAgeBucket, 'stale_backlog', 'linked updatedAt wins over newer thread updatedAt when settledAt is absent');
      assert.equal(surface.counts.stewardReviewingRecent, 0); assert.equal(surface.counts.stewardReviewingBacklog, 1);
    }
    for (const action of ['accept', 'dismiss'] as const) {
      const decision = await h.ledger.supervision.reviewTasksBatch({ taskIds: hidden.slice(0, 4), action });
      assert.equal(decision.skipped.length, 4); assert.deepEqual(decision.updated, []); assert.deepEqual(decision.failed, []);
    }
    assert.ok(hidden.every(id => h.ledger.dispatch.getTask(id)?.status === 'idle'));
  } finally { await h.cleanup(); }
});
for (const source of ['worker_closeout', 'criteria_count'] as const) test(`limit200 linked review fallback without thread report retains ${source} backlog`, async () => {
  const h = await harness();
  try {
    const item = await h.task({}, source === 'worker_closeout' ? CLOSEOUT : 'Draft ready');
    await h.ledger.supervision.tick(h.now); h.store.setThreadProgress(item.threadId!, { report: null });
    h.store.db.prepare('UPDATE steward_tasks SET settled_at = ?, updated_at = ? WHERE id = ?')
      .run(new Date(h.now - WINDOW - 1).toISOString(), new Date(h.now).toISOString(), item.id);
    fillTaskWindow(h.store, item.id);
    assert.equal(h.ledger.dispatch.listTasks({ limit: 200 }).length, 200);
    assert.ok(h.ledger.dispatch.listTasks({ limit: 200 }).every(x => x.id !== item.id));
    assert.equal(h.store.getThread(item.threadId!)?.report, null);
    const surface = await h.surface(); const projected = surface.stewardReviewing.find(x => x.taskId === item.id);
    assert.ok(projected, 'linked idle writable review must not depend on optional thread report');
    assert.equal(projected.reviewAgeBucket, 'stale_backlog'); assert.equal(projected.summarySource, source);
    assert.equal(projected.summary, source === 'worker_closeout' ? 'Fixed export quoting' : '待核验 1 项验收标准');
    assert.equal(surface.counts.stewardReviewing, 1); assert.equal(surface.counts.stewardReviewingRecent, 0); assert.equal(surface.counts.stewardReviewingBacklog, 1);
    assert.equal(h.ledger.dispatch.getTask(item.id)?.status, 'idle');
  } finally { await h.cleanup(); }
});
test('standalone thread report fallback has summary source, age bucket and counts', async () => {
  const h = await harness();
  try {
    const thread = await h.manager.createThread({ agent: 'codex', cwd: h.cwd, title: 'Unlinked report' });
    h.store.setThreadProgress(thread.id, { report: { stage: 'review', note: 'Ready to check', at: new Date(h.now).toISOString() } });
    h.store.db.prepare('UPDATE threads SET updated_at = ? WHERE id = ?').run(new Date(h.now - WINDOW - 1).toISOString(), thread.id);
    const surface = await h.surface(); const item = surface.stewardReviewing.find(x => x.threadId === thread.id)!;
    assert.ok(item); assert.equal(item.summary, 'Ready to check'); assert.equal(item.summarySource, 'thread_report');
    assert.equal(item.reviewAgeBucket, 'stale_backlog'); assert.equal(surface.counts.stewardReviewing, 1);
    assert.equal(surface.counts.stewardReviewingRecent, 0); assert.equal(surface.counts.stewardReviewingBacklog, 1);
  } finally { await h.cleanup(); }
});
test('existing SQLite supervision schema migrates idempotently and preserves old evidence and persisted dismissals', async () => {
  const h = await harness(true);
  try {
    const legacy = h.row('legacy'); const item = await h.task();
    await h.ledger.supervision.reviewTask(item.id);
    const reviews = h.ledger.supervision.listTaskReviews(item.id);
    await h.ledger.supervision.reviewTasksBatch({ taskIds: [item.id], action: 'dismiss', reason: 'Archive only' });
    const dismissed = h.row(item.id);
    for (let i = 0; i < 2; i++) {
      const disk = new Store(h.dataDir);
      const manager = new ThreadManager(disk, h.options.adapters, new Workdirs([h.cwd]), new AttachmentStore(h.dataDir));
      const reopened = new StewardLedgerService({ ...h.options, store: disk, manager });
      try {
        assert.deepEqual(disk.db.prepare('SELECT * FROM steward_task_supervision WHERE task_id = ?').get('legacy'), legacy);
        assert.deepEqual(disk.db.prepare('SELECT * FROM steward_task_supervision WHERE task_id = ?').get(item.id), dismissed);
        assert.deepEqual(reopened.supervision.listTaskReviews(item.id), reviews);
        assert.equal(reopened.supervision.getTaskReviewState(item.id)?.reviewStatus, 'dismissed_by_owner');
        assert.equal((await reopened.inbox.surface(h.now)).stewardReviewing.length, 0);
        await assert.rejects(reopened.supervision.reviewTask(item.id, { verdict: 'accepted' }), /task_review_dismissed/);
      } finally { await manager.shutdown(); reopened.dispose(); disk.close(); }
    }
    const columns = (h.store.db.prepare('PRAGMA table_info(steward_task_supervision)').all() as Array<{ name: string }>).map(x => x.name);
    assert.equal(columns.filter(x => x === 'dismissed_at').length, 1); assert.equal(columns.filter(x => x === 'dismiss_reason').length, 1);
    assert.equal(legacy?.last_summary, 'Keep evidence'); assert.equal(legacy?.rework_count, 2); assert.equal(legacy?.last_reviewed_turn_id, 'old-turn');
  } finally { await h.cleanup(); }
});

test('review, worker evidence and scheduled retries all belong to the current task turn', async () => {
  const h = await harness();
  try {
    const task = await h.task();
    const { supervision } = h.ledger;
    await supervision.tick(h.now);
    await supervision.reviewTask(task.id);
    const facts = supervision.currentTaskEvidence(task);
    assert.equal(facts?.closeout?.verification, 'agent_reported');
    assert.equal(facts?.review?.reviewStatus, 'pending_verification');
    assert.equal(supervision.currentTaskEvidence({ ...task, lastTurnId: 'older' }), null);
    h.adapter.scripts.push(async (_input, hooks) => {
      hooks.emit({ type: 'message.delta', data: { text: 'New attempt without a closeout.' } });
      return { stopReason: 'end_turn' };
    });
    await h.manager.startTurn(task.threadId!, { text: 'Check the source again' });
    await waitFor(() => h.store.getThread(task.threadId!)?.status === 'idle');
    assert.equal(supervision.currentTaskEvidence(task), null);
    const latest = h.store.latestStartedTurn(task.threadId!)!.turnId;
    assert.notEqual(latest, task.lastTurnId);
    assert.deepEqual(supervision.currentTaskEvidence({ ...task, lastTurnId: latest }),
      { review: null, closeout: null, nextRetryAt: null });
    const surface = (await h.surface()).stewardReviewing.find(row => row.taskId === task.id);
    assert.equal(surface?.reviewStatus, undefined);
    assert.notEqual(surface?.summarySource, 'worker_closeout');
  } finally { await h.cleanup(); }
});

test('a stale report cannot approve, rework or dismiss the next Turn of the same task', async () => {
  const h = await harness();
  try {
    const task = await h.task();
    const service = h.ledger.supervision;
    const route = `/api/steward/tasks/${task.id}/review`;
    await service.reviewTask(task.id, { verdict: 'rework', forceEscalate: true });
    const original = (await h.surface()).inlineCards.find(c => c.kind === 'review_escalated' && c.taskId === task.id);
    assert.ok(original?.kind === 'review_escalated');
    assert.equal((await h.post({ action: 'rework', expectedLastTurnId: original.turnId }, route)).status, 200);
    await waitFor(() => h.store.listTurns(task.threadId!).length === 2 && h.store.getThread(task.threadId!)?.status === 'idle');
    const current = h.store.latestStartedTurn(task.threadId!)!.turnId;
    assert.notEqual(current, task.lastTurnId);
    assert.equal(service.getEscalatedReviews().some(c => c.taskId === task.id), false);
    assert.equal(original.turnId, task.lastTurnId);
    const pending = (await h.surface()).stewardReviewing.find(c => c.taskId === task.id);
    assert.equal(pending?.turnId, current);
    const before = h.row(task.id);
    for (const body of [{ action: 'accept' }, { action: 'rework' }, { verdict: 'accepted' }, {}]) {
      assert.equal((await h.post({ ...body, expectedLastTurnId: original.turnId }, route)).status, 409);
    }
    assert.deepEqual(h.row(task.id), before);
    assert.equal(service.listTaskReviews(task.id).length, 2);
    assert.equal(h.adapter.prompts.length, 2);
    assert.equal(service.memory.list({ projectRoot: h.cwd }).length, 0);
    const other = await h.task();
    const expectedLastTurnIds = { [task.id]: original.turnId, [other.id]: other.lastTurnId };
    const batch = await h.post({ action: 'accept', taskIds: [task.id, other.id], expectedLastTurnIds });
    assert.deepEqual(batch.body.updated, [other.id]);
    assert.deepEqual(batch.body.skipped, [{ taskId: task.id, reason: 'task_review_inactive' }]);
    const dismiss = await h.post({ action: 'dismiss', taskIds: [task.id], expectedLastTurnIds: {} });
    assert.deepEqual(dismiss.body.updated, []);
    assert.deepEqual(h.row(task.id), before);
    assert.equal((await h.post({ action: 'accept', expectedLastTurnId: current }, route)).status, 200);
    assert.ok(service.listTaskReviews(task.id).some(r => r.verdict === 'accepted' && r.turnId === current));
  } finally { await h.cleanup(); }
});

test('a separate user Turn retires an escalation without assuming ownership of the task', async () => {
  const h = await harness();
  try {
    const task = await h.task();
    await h.ledger.supervision.reviewTask(task.id, { verdict: 'rework', forceEscalate: true });
    await h.manager.startTurn(task.threadId!, { text: 'Follow up separately' });
    await waitFor(() => h.store.getThread(task.threadId!)?.status === 'idle');
    assert.equal(h.ledger.supervision.getEscalatedReviews().length, 0);
    const current = await h.task();
    const surface = await h.surface();
    assert.deepEqual(surface.stewardReviewing.map(row => row.taskId), [current.id]);
    assert.equal(surface.counts.stewardReviewing, 1);
    assert.equal((await h.post({ action: 'accept', expectedLastTurnId: current.lastTurnId },
      `/api/steward/tasks/${current.id}/review`)).status, 200);
    h.store.setThreadProgress(task.threadId!, { report: { stage: 'review', note: 'Separate question', at: new Date(h.now).toISOString() } });
    fillTaskWindow(h.store, current.id);
    assert.ok(h.ledger.dispatch.listTasks({ limit: 200 }).every(row => row.id !== task.id));
    assert.equal((await h.surface()).counts.stewardReviewing, 0);
    assert.ok(h.store.getThread(task.threadId!));
    const route = `/api/steward/tasks/${task.id}/review`;
    for (const expectedLastTurnId of [task.lastTurnId, h.store.latestStartedTurn(task.threadId!)!.turnId, null]) {
      assert.equal((await h.post({ action: 'accept', expectedLastTurnId }, route)).status, 409);
    }
  } finally { await h.cleanup(); }
});

for (const stale of [true, false]) test(`capped owner rework with ${stale ? 'intervening' : 'unchanged'} Turn`, async () => {
  const h = await harness();
  try {
    const task = await h.task();
    const service = h.ledger.supervision;
    const thread = task.threadId!;
    const rework = () => h.post({ action: 'rework', expectedLastTurnId: h.store.latestStartedTurn(thread)!.turnId },
      `/api/steward/tasks/${task.id}/review`);
    for (const turns of [2, 3]) {
      assert.equal((await rework()).status, 200);
      await waitFor(() => h.store.listTurns(thread).length === turns && h.store.getThread(thread)?.status === 'idle');
    }
    assert.equal((await service.reviewTask(task.id, { verdict: 'rework' })).verdict, 'escalated');
    const before = h.row(task.id);
    assert.equal(before?.rework_count, 2);
    assert.ok(before?.escalated_at);
    const reviews = service.listTaskReviews(task.id);
    if (stale) {
      service['collectReadonlyGitEvidence'] = async () => {
        await h.manager.startTurn(thread, { text: 'Separate user request' });
        await waitFor(() => h.store.getThread(thread)?.status === 'idle');
        return null;
      };
      assert.equal((await rework()).status, 409);
      assert.deepEqual(h.row(task.id), before);
      assert.deepEqual(service.listTaskReviews(task.id), reviews);
    } else {
      assert.equal((await rework()).status, 200);
      await waitFor(() => h.store.getThread(thread)?.status === 'idle');
      assert.equal(h.row(task.id)?.rework_count, 2);
      assert.equal(h.row(task.id)?.review_status, 'rework_requested');
      assert.equal(h.row(task.id)?.escalated_at, null);
      assert.equal(service.listTaskReviews(task.id).length, reviews.length + 1);
      assert.equal((await service.reviewTask(task.id, { verdict: 'rework' })).verdict, 'escalated');
    }
    assert.equal(h.store.listTurns(thread).length, 4);
  } finally { await h.cleanup(); }
});
