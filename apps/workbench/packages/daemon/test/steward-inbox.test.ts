import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer, request as httpRequest } from 'node:http';
import type { AddressInfo } from 'node:net';
import { mkdtempSync, mkdirSync, readFileSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { AttachmentStore } from '../src/attachments.js';
import { Workdirs } from '../src/workdirs.js';
import { StewardLedgerService, stewardServer } from '../src/steward-ledger.js';
import { createHttpServer, listenPrivate } from '../src/http.js';
import type {
  AgentAdapter,
  AgentSession,
  ApprovalDecision,
  ModelOption,
  SlashCommand,
  StartSessionOptions,
  TurnHooks,
  TurnInput,
  TurnResult,
  UserInputAnswer,
} from '../src/adapters/types.js';

class InteractiveAdapter implements AgentAdapter {
  readonly id = 'codex';
  readonly label = 'Codex';
  readonly capabilities = {
    resume: true,
    approvals: true,
    permissionModes: ['ask', 'auto_edit', 'full_access'] as const,
    effortLevels: [] as const,
    images: false,
    deleteSession: false,
    history: false,
    quota: false,
    fork: false,
    forkAt: false,
    multiAccount: false,
    forkInto: false,
  };

  approvalDecisions: ApprovalDecision[] = [];
  inputAnswers: UserInputAnswer[] = [];

  async available() { return true; }
  async models(): Promise<ModelOption[]> { return []; }
  async commands(): Promise<SlashCommand[]> { return []; }
  resumeCommand(id: string) { return `codex resume ${id}`; }
  sessionOrigin(): 'cli' { return 'cli'; }

  async start(opts: StartSessionOptions): Promise<AgentSession> {
    let cancelFn: (() => void) | null = null;
    return {
      agentSessionId: opts.resumeSessionId ?? `sess-${Math.random().toString(36).slice(2, 8)}`,
      prompt: async (input: TurnInput, hooks: TurnHooks): Promise<TurnResult> => {
        if (input.text.includes('ASK_APPROVAL')) {
          const decision = await hooks.requestApproval({
            title: 'Run database migration?',
            options: [
              { optionId: 'allow_once', name: 'Allow once', kind: 'allow_once' },
              { optionId: 'reject_once', name: 'Reject', kind: 'reject_once' },
            ],
            toolCall: { command: 'migrate up' },
          });
          this.approvalDecisions.push(decision);
          return { stopReason: 'end_turn' };
        }
        if (input.text.includes('ASK_INPUT')) {
          const answer = await hooks.requestInput!({
            title: 'Choose export format',
            kind: 'question',
            questions: [
              {
                id: 'fmt',
                question: 'Export CSV or JSON?',
                options: [
                  { value: 'csv', label: 'CSV' },
                  { value: 'json', label: 'JSON' },
                ],
              },
            ],
          });
          this.inputAnswers.push(answer);
          return { stopReason: 'end_turn' };
        }
        hooks.emit({ type: 'message.delta', data: { text: 'done' } });
        return { stopReason: 'end_turn' };
      },
      cancel: async () => { cancelFn?.(); },
      close: async () => { cancelFn?.(); },
    };
  }
}

async function waitFor(predicate: () => boolean, timeoutMs = 4000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (predicate()) return;
    await new Promise((r) => setTimeout(r, 15));
  }
  throw new Error('timed out waiting for condition');
}

function callUnixSocket(
  socketPath: string,
  body: unknown,
  token?: string,
): Promise<{ status: number; json: Record<string, any> }> {
  const payload = JSON.stringify(body);
  return new Promise((resolve, reject) => {
    const req = httpRequest(
      {
        socketPath,
        path: '/rpc',
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Content-Length': Buffer.byteLength(payload),
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
      },
      (res) => {
        const chunks: Buffer[] = [];
        res.on('data', (c) => chunks.push(c as Buffer));
        res.on('end', () => {
          const text = Buffer.concat(chunks).toString('utf8');
          resolve({ status: res.statusCode ?? 0, json: text ? JSON.parse(text) : {} });
        });
      },
    );
    req.on('error', reject);
    req.end(payload);
  });
}

async function createInboxHarness() {
  const dir = mkdtempSync(join(tmpdir(), 'in-'));
  const workdir = join(dir, 'repo-one');
  mkdirSync(workdir, { recursive: true });
  const adapter = new InteractiveAdapter();
  const adapters = new Map<string, AgentAdapter>([['codex', adapter]]);
  const store = new Store(join(dir, 'data'));
  const attachments = new AttachmentStore(join(dir, 'data'));
  const workdirs = new Workdirs([workdir]);
  const manager = new ThreadManager(store, adapters, workdirs, attachments);
  const ledger = new StewardLedgerService({ store, manager, adapters, dataDir: join(dir, 'data') });
  const sockServer = stewardServer(ledger);
  await listenPrivate(sockServer, ledger.socketPath);
  const httpServer = createHttpServer({ manager, trusted: true, version: '0.1.0', stewardLedger: ledger });
  await new Promise<void>((r) => httpServer.listen(0, '127.0.0.1', r));
  const port = (httpServer.address() as AddressInfo).port;
  const cred = JSON.parse(readFileSync(ledger.credentialPath, 'utf8')) as { token: string; socketPath: string };

  const cleanup = async () => {
    await manager.shutdown();
    await new Promise<void>((r) => sockServer.close(() => r()));
    await new Promise<void>((r) => httpServer.close(() => r()));
    ledger.dispose();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  };
  return { dir, workdir, adapter, store, manager, ledger, port, cred, cleanup };
}

test('concerns close only via explicit concern_report and followups promote & recur cleanly', async () => {
  const h = await createInboxHarness();
  try {
    const c = h.ledger.inbox.createConcern({
      title: '导出测试跑通了叫我',
      conditionSummary: 'pytest tests/test_export.py green',
    });
    assert.equal(c.status, 'open');
    assert.equal((await h.ledger.inbox.surface()).counts.openConcerns, 1);
    assert.equal((await h.ledger.inbox.surface()).inlineCards.length, 0);

    // Report closes concern and surfaces a receipt card until acknowledged.
    const reported = h.ledger.inbox.reportConcern({
      id: c.id,
      summary: '导出测试全部通过（14/14）',
      evidence: 'pytest exit 0',
    });
    assert.equal(reported.status, 'reported');
    assert.ok(reported.closedAt);
    assert.equal((await h.ledger.inbox.surface()).inlineCards.some((x) => x.kind === 'concern_report' && x.concernId === c.id), true);

    // Acknowledge removes the receipt card from needsYou.
    h.ledger.inbox.acknowledgeConcern(c.id);
    assert.equal((await h.ledger.inbox.surface()).inlineCards.some((x) => x.kind === 'concern_report'), false);

    // Follow-up: scheduled -> due -> ack (one-shot fires, recurring reschedules).
    const oneShot = h.ledger.inbox.scheduleFollowup({ prompt: 'Check CI build', afterMinutes: 10 });
    assert.equal(oneShot.status, 'scheduled');
    const futureMs = Date.now() + 15 * 60_000;
    const snapDue = await h.ledger.inbox.surface(futureMs);
    assert.equal(snapDue.counts.dueFollowups, 1);
    assert.equal(snapDue.inlineCards.some((x) => x.kind === 'followup_due' && x.followupId === oneShot.id), true);
    assert.equal(h.ledger.inbox.ackFollowup(oneShot.id, futureMs).status, 'fired');

    const recurring = h.ledger.inbox.scheduleFollowup({ prompt: 'Check PR review', afterMinutes: 5, everyMinutes: 30 });
    h.ledger.inbox.promoteDueFollowups(Date.now() + 10 * 60_000);
    const rescheduled = h.ledger.inbox.ackFollowup(recurring.id, Date.now() + 10 * 60_000);
    assert.equal(rescheduled.status, 'scheduled');
    assert.ok(rescheduled.lastFiredAt);
  } finally {
    await h.cleanup();
  }
});

test('steward surface separates needsYou inline cards (plan/approval/input) from stewardReviewing and routes inline answers', async () => {
  const h = await createInboxHarness();
  try {
    // 1. Completed writable task enters stewardReviewing, NOT needsYou!
    const donePlan = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Refactor helper', objective: 'Clean helper', cwd: h.workdir, doneWhen: ['tests pass'] }],
    });
    await waitFor(() => h.ledger.dispatch.getTask(donePlan.tasks[0]!.id)?.status === 'idle');

    // 2. Red-line plan enters needsYou as plan_approval card.
    await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Deploy to prod', objective: 'Publish release', cwd: h.workdir, doneWhen: ['live'], ownerStep: 'outward' }],
    });

    // 3. Live thread approval & input cards surface inline and can be answered directly via HTTP.
    const thApproval = await h.manager.createThread({ agent: 'codex', cwd: h.workdir, title: 'DB Migration' });
    await h.manager.startTurn(thApproval.id, { text: 'ASK_APPROVAL' });
    await waitFor(() => h.manager.listPendingApprovals().length === 1);

    const thInput = await h.manager.createThread({ agent: 'codex', cwd: h.workdir, title: 'Data Export' });
    await h.manager.startTurn(thInput.id, { text: 'ASK_INPUT' });
    await waitFor(() => h.manager.inputs.listPending().length === 1);

    const surf = await fetch(`http://127.0.0.1:${h.port}/api/steward/surface`).then(
      (r) => r.json() as Promise<Record<string, any>>,
    );
    assert.equal(surf.counts.stewardReviewing, 1);
    assert.equal(surf.counts.needsYou, 3); // plan_approval + thread_approval + thread_input
    const kinds = surf.inlineCards.map((c: { kind: string }) => c.kind).sort();
    assert.deepEqual(kinds, ['plan_approval', 'thread_approval', 'thread_input']);

    // Answer approval and input directly via HTTP endpoints (as StewardInlineCards does).
    const approvalCard = surf.inlineCards.find((c: { kind: string }) => c.kind === 'thread_approval');
    const resApproval = await fetch(`http://127.0.0.1:${h.port}/api/approvals/${approvalCard.approvalId}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ optionId: 'allow_once' }),
    });
    assert.ok(resApproval.status === 200 || resApproval.status === 204);

    const inputCard = surf.inlineCards.find((c: { kind: string }) => c.kind === 'thread_input');
    const resInput = await fetch(`http://127.0.0.1:${h.port}/api/inputs/${inputCard.inputId}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ answers: { fmt: ['csv'] } }),
    });
    assert.ok(resInput.status === 200 || resInput.status === 204);

    await waitFor(() => h.adapter.approvalDecisions.length === 1 && h.adapter.inputAnswers.length === 1);
    assert.deepEqual(h.adapter.approvalDecisions[0], { optionId: 'allow_once' });
    assert.deepEqual(JSON.parse(JSON.stringify(h.adapter.inputAnswers[0])), { answers: { fmt: ['csv'] } });

    // Unix socket enforces 403 to unauthorized caller and serves steward_concern_create to supervisor.
    const denied = await callUnixSocket(h.cred.socketPath, { method: 'steward_concern_create', params: { title: 'x' } }, 'bad');
    assert.equal(denied.status, 403);
    const ok = await callUnixSocket(
      h.cred.socketPath,
      { method: 'steward_concern_create', params: { title: '盯一下发布' } },
      h.cred.token,
    );
    assert.equal(ok.status, 200);
    assert.equal(ok.json.result.status, 'open');
  } finally {
    await h.cleanup();
  }
});

test('legacy companion fields coalesce for inbox display without rewriting persisted evidence', async () => {
  const h = await createInboxHarness();
  try {
    const thread = await h.manager.createThread({ agent: 'codex', cwd: h.workdir, title: 'Export' });
    const questions = [
      { id: 'fmt', question: 'Export format?', required: true, freeText: false, options: [{ value: 'csv', label: 'CSV' }] },
      { id: 'fmt_custom', question: '自由回答', required: false, freeText: true, options: [] },
      { id: 'notes', question: 'Independent notes', required: false, freeText: true, options: [] },
    ];
    const answerPromise = h.manager.inputs.request(thread.id, 'legacy-turn', { title: 'Export', questions });
    const surface = await fetch(`http://127.0.0.1:${h.port}/api/steward/surface`).then(r => r.json() as Promise<any>);
    const card = surface.inlineCards.find((c: any) => c.kind === 'thread_input');
    assert.deepEqual(card.questions.map((q: any) => q.id), ['fmt', 'fmt_custom', 'notes']);
    assert.equal(card.questions[0].customFieldId, undefined);
    assert.equal(card.questions[0].freeText, false);
    assert.equal(questions.length, 3, 'source list must remain unchanged');
    const result = await fetch(`http://127.0.0.1:${h.port}/api/inputs/${card.inputId}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ answers: { fmt: ['csv'], fmt_custom: ['自定义导出'], notes: ['独立文字'] } }),
    });
    assert.equal(result.status, 204);
    assert.deepEqual(JSON.parse(JSON.stringify(await answerPromise)), {
      answers: { fmt: ['csv'], fmt_custom: ['自定义导出'], notes: ['独立文字'] },
    });
    const resolved = h.store.listEvents(thread.id).find(e => e.type === 'input.resolved')!;
    assert.equal(resolved.data.userOrigin, 'person');
    assert.equal(resolved.data.userInput, 'Export format?\nCSV\n\n自由回答\n自定义导出\n\nIndependent notes\n独立文字');
    assert.equal((await fetch(`http://127.0.0.1:${h.port}/api/steward/surface`).then(r => r.json()) as any).inlineCards.length, 0);
  } finally { await h.cleanup(); }
});

test('typed companion-only HTTP answer preserves custom text in person readback and retires the card', async () => {
  const h = await createInboxHarness();
  try {
    const thread = await h.manager.createThread({ agent: 'codex', cwd: h.workdir, title: 'Export' });
    const answerPromise = h.manager.inputs.request(thread.id, 'typed-turn', { title: 'Export', questions: [
      { id: 'fmt', customFieldId: 'fmt_custom', question: 'Export format?', required: true, freeText: true,
        options: [{ value: 'csv', label: 'CSV' }] },
    ] });
    const surface = await fetch(`http://127.0.0.1:${h.port}/api/steward/surface`).then(r => r.json() as Promise<any>);
    const card = surface.inlineCards.find((c: any) => c.kind === 'thread_input');
    assert.equal(card.questions.length, 1);
    assert.equal(card.questions[0].customFieldId, 'fmt_custom');
    const result = await fetch(`http://127.0.0.1:${h.port}/api/inputs/${card.inputId}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ answers: { fmt_custom: ['自定义导出'] } }),
    });
    assert.equal(result.status, 204);
    assert.deepEqual(JSON.parse(JSON.stringify(await answerPromise)), { answers: { fmt: [], fmt_custom: ['自定义导出'] } });
    const resolved = h.store.listEvents(thread.id).find(e => e.type === 'input.resolved')!;
    assert.equal(resolved.data.userOrigin, 'person');
    assert.equal(resolved.data.userInput, 'Export format?\n自定义导出');
    assert.equal((await fetch(`http://127.0.0.1:${h.port}/api/steward/surface`).then(r => r.json()) as any).inlineCards.length, 0);
  } finally { await h.cleanup(); }
});

test('historical acknowledged follow-ups and concerns never crowd out active due reminders or unacknowledged receipts', async () => {
  const h = await createInboxHarness();
  try {
    const base = `http://127.0.0.1:${h.port}`;

    // 1. Create and acknowledge 105 earlier one-shot follow-ups, then schedule a new due follow-up.
    for (let i = 0; i < 105; i++) {
      const dueAt = new Date(Date.now() - (200 - i) * 1000).toISOString();
      const created = await fetch(`${base}/api/steward/followups`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ prompt: `Historical one-shot ${i}`, dueAt }),
      }).then((r) => r.json() as Promise<{ id: string; dueAt: string }>);
      const ackRes = await fetch(`${base}/api/steward/followups/${encodeURIComponent(created.id)}/ack`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ expectedDueAt: created.dueAt }),
      });
      assert.equal(ackRes.status, 200);
    }

    const activeDue = await fetch(`${base}/api/steward/followups`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ prompt: 'Fresh due reminder after 105 fired', dueAt: new Date(Date.now() - 1000).toISOString() }),
    }).then((r) => r.json() as Promise<{ id: string }>);

    // 2. Create 1 older unacknowledged reported concern, then 55 newer reported & acknowledged concerns.
    const oldConcern = await fetch(`${base}/api/steward/concerns`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title: 'Older unacknowledged concern' }),
    }).then((r) => r.json() as Promise<{ id: string }>);
    await fetch(`${base}/api/steward/concerns/${encodeURIComponent(oldConcern.id)}/report`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ summary: 'Older result still awaiting receipt' }),
    });

    for (let i = 0; i < 55; i++) {
      const c = await fetch(`${base}/api/steward/concerns`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: `Newer concern ${i}` }),
      }).then((r) => r.json() as Promise<{ id: string }>);
      await fetch(`${base}/api/steward/concerns/${encodeURIComponent(c.id)}/report`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ summary: `Done ${i}` }),
      });
      await fetch(`${base}/api/steward/concerns/${encodeURIComponent(c.id)}/ack`, { method: 'POST' });
    }

    // Surface must still project BOTH the fresh due follow-up AND the older unacknowledged concern!
    const surf = await fetch(`${base}/api/steward/surface`).then((r) => r.json() as Promise<Record<string, any>>);
    assert.equal(surf.counts.dueFollowups, 1);
    assert.equal(
      surf.inlineCards.some((c: { kind: string; followupId?: string }) => c.kind === 'followup_due' && c.followupId === activeDue.id),
      true,
    );
    assert.equal(
      surf.inlineCards.some((c: { kind: string; concernId?: string }) => c.kind === 'concern_report' && c.concernId === oldConcern.id),
      true,
    );
    assert.equal(surf.counts.needsYou, 2);

    // Historical concerns list continues returning acknowledged items when queried directly.
    const historyConcerns = await fetch(`${base}/api/steward/concerns?status=reported&limit=60`).then(
      (r) => r.json() as Promise<{ concerns: Array<{ id: string; acknowledgedAt: string | null }> }>,
    );
    assert.equal(historyConcerns.concerns.length, 56);
    assert.equal(historyConcerns.concerns.some((c) => c.id === oldConcern.id && c.acknowledgedAt === null), true);
  } finally {
    await h.cleanup();
  }
});

test('stale or duplicate follow-up ack rejects with 409 and never resurrects a cancelled recurring reminder', async () => {
  const h = await createInboxHarness();
  try {
    const base = `http://127.0.0.1:${h.port}`;
    const dueAt = new Date(Date.now() - 5000).toISOString();
    const recurring = await fetch(`${base}/api/steward/followups`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ prompt: 'Recurring PR watch', dueAt, everyMinutes: 30 }),
    }).then((r) => r.json() as Promise<{ id: string; status: string; dueAt: string }>);
    assert.equal(recurring.status, 'due');

    // Client B cancels the due recurring reminder.
    const cancelRes = await fetch(`${base}/api/steward/followups/${encodeURIComponent(recurring.id)}/cancel`, {
      method: 'POST',
    });
    assert.equal(cancelRes.status, 200);
    assert.equal(h.ledger.inbox.getFollowup(recurring.id)?.status, 'cancelled');

    // Client A sends a stale ack from the previously rendered card -> MUST fail 409 and keep status='cancelled'.
    const staleAck = await fetch(`${base}/api/steward/followups/${encodeURIComponent(recurring.id)}/ack`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ expectedDueAt: recurring.dueAt }),
    });
    assert.equal(staleAck.status, 409);
    assert.equal(h.ledger.inbox.getFollowup(recurring.id)?.status, 'cancelled');

    // Even a bare ack without expectedDueAt must fail 409 on a cancelled reminder.
    const staleBareAck = await fetch(`${base}/api/steward/followups/${encodeURIComponent(recurring.id)}/ack`, {
      method: 'POST',
    });
    assert.equal(staleBareAck.status, 409);
    assert.equal(h.ledger.inbox.getFollowup(recurring.id)?.status, 'cancelled');

    // Active recurring reminder: mismatched occurrence rejected 409; valid ack succeeds once; duplicate ack rejected 409.
    const recurring2 = await fetch(`${base}/api/steward/followups`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ prompt: 'Recurring check 2', dueAt, everyMinutes: 30 }),
    }).then((r) => r.json() as Promise<{ id: string; dueAt: string }>);

    const wrongOcc = await fetch(`${base}/api/steward/followups/${encodeURIComponent(recurring2.id)}/ack`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ expectedDueAt: '2020-01-01T00:00:00.000Z' }),
    });
    assert.equal(wrongOcc.status, 409);
    assert.equal(h.ledger.inbox.getFollowup(recurring2.id)?.status, 'due');

    const okAck = await fetch(`${base}/api/steward/followups/${encodeURIComponent(recurring2.id)}/ack`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ expectedDueAt: recurring2.dueAt }),
    });
    assert.equal(okAck.status, 200);
    assert.equal(h.ledger.inbox.getFollowup(recurring2.id)?.status, 'scheduled');

    const dupAck = await fetch(`${base}/api/steward/followups/${encodeURIComponent(recurring2.id)}/ack`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ expectedDueAt: recurring2.dueAt }),
    });
    assert.equal(dupAck.status, 409);
    assert.equal(h.ledger.inbox.getFollowup(recurring2.id)?.status, 'scheduled');
  } finally {
    await h.cleanup();
  }
});

test('surface() aggregates actionable Core TypedActions into needsYou and fails open when Core is unreachable', async () => {
  const h = await createInboxHarness();
  const mockCore = createServer((req, res) => {
    if (req.url?.startsWith('/api/actions')) {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(
        JSON.stringify({
          ok: true,
          schema_version: 'loopx_chat_action_list_v1',
          proposals: [
            {
              proposal_id: 'proposal-merge-1',
              action_kind: 'pr.merge',
              summary: 'Merge PR #9401 after CI green',
              status: 'preview_ready',
              context: { kind: 'goal', goal_id: 'goal-alpha' },
              normalized_parameters: {
                goal_id: 'goal-alpha',
                pr_number: 9401,
                api_key: 'sk-should-be-redacted',
                auth_token: 'secret-token',
              },
              permission_classification: 'protected',
              validation_evidence: ['CI checks passed', 'Branch up to date'],
              available_transitions: ['apply', 'cancel'],
              created_at: '2026-12-02T01:00:00Z',
              updated_at: '2026-12-02T01:01:00Z',
            },
            {
              proposal_id: 'proposal-stale-active',
              action_kind: 'todo.update',
              summary: 'Close outdated todo',
              status: 'stale',
              stale: { expected_state_fingerprint: 'old', current_state_fingerprint: 'new' },
              context: { kind: 'goal', goal_id: 'goal-alpha' },
              normalized_parameters: { goal_id: 'goal-alpha', todo_id: 'todo-9' },
              permission_classification: 'durable_write',
              validation_evidence: ['Dry-run checked'],
              available_transitions: ['apply', 'cancel'],
            },
            {
              proposal_id: 'proposal-stale-superseded',
              action_kind: 'goal.update',
              summary: 'Old stale superseded proposal',
              status: 'stale',
              context: { kind: 'goal', goal_id: 'goal-alpha' },
              normalized_parameters: { goal_id: 'goal-alpha' },
              permission_classification: 'durable_write',
              validation_evidence: [],
            },
            {
              proposal_id: 'proposal-regen-fresh',
              action_kind: 'goal.update',
              summary: 'Fresh regenerated goal update',
              status: 'preview_ready',
              regenerated_from: 'proposal-stale-superseded',
              context: { kind: 'goal', goal_id: 'goal-alpha' },
              normalized_parameters: { goal_id: 'goal-alpha', title: 'Updated Goal' },
              permission_classification: 'durable_write',
              validation_evidence: ['Updated basis verified'],
            },
            {
              proposal_id: 'proposal-failed-superseded',
              action_kind: 'todo.update',
              summary: 'Old failed proposal superseded by regeneration',
              status: 'failed',
              context: { kind: 'goal', goal_id: 'goal-alpha' },
              normalized_parameters: { goal_id: 'goal-alpha', todo_id: 'todo-old' },
              permission_classification: 'durable_write',
              validation_evidence: [],
            },
            {
              proposal_id: 'proposal-regen-from-failed',
              action_kind: 'todo.update',
              summary: 'Fresh preview regenerated from failed proposal',
              status: 'preview_ready',
              regenerated_from: 'proposal-failed-superseded',
              context: { kind: 'goal', goal_id: 'goal-alpha' },
              normalized_parameters: { goal_id: 'goal-alpha', todo_id: 'todo-old' },
              permission_classification: 'durable_write',
              validation_evidence: ['Refreshed state checked'],
            },
            {
              proposal_id: 'proposal-applied-done',
              action_kind: 'todo.create',
              summary: 'Already applied',
              status: 'applied',
              context: { kind: 'goal', goal_id: 'goal-alpha' },
              normalized_parameters: {},
            },
            {
              proposal_id: 'proposal-deferred',
              action_kind: 'team.plan',
              summary: 'Deferred by user',
              status: 'deferred',
              context: { kind: 'manager', goal_id: null },
              normalized_parameters: {},
            },
            {
              proposal_id: 'proposal-rejected',
              action_kind: 'goal.lifecycle',
              summary: 'Rejected by user',
              status: 'rejected',
              context: { kind: 'goal', goal_id: 'goal-alpha' },
              normalized_parameters: {},
            },
            {
              proposal_id: 'proposal-expired-context',
              action_kind: 'todo.create',
              summary: 'Ancient expired proposal',
              status: 'preview_ready',
              context: { kind: 'manager', goal_id: 'goal-alpha', expires_at: '2020-01-01T00:00:00Z' },
              normalized_parameters: { goal_id: 'goal-alpha', text: 'Expired' },
              created_at: '2020-01-01T00:00:00Z',
            },
            {
              proposal_id: 'proposal-monitor-superseded',
              action_kind: 'monitor.update',
              summary: 'Superseded monitor edit',
              status: 'stale',
              stale: { reason: 'target_todo_updated', todo_id: 'todo_123' },
              context: { kind: 'manager', goal_id: 'goal-alpha' },
              normalized_parameters: { goal_id: 'goal-alpha', todo_id: 'todo_123', operation: 'edit' },
              created_at: '2026-11-30T18:28:39Z',
            },
          ],
        }),
      );
      return;
    }
    res.writeHead(404).end();
  });
  await new Promise<void>((r) => mockCore.listen(0, '127.0.0.1', r));
  const corePort = (mockCore.address() as AddressInfo).port;
  const coreUrl = new URL(`http://127.0.0.1:${corePort}`);

  const httpWithCore = createHttpServer({
    manager: h.manager,
    trusted: true,
    version: '0.1.0',
    token: 'test-tok',
    webDir: null,
    stewardLedger: h.ledger,
    coreUrl,
  });
  await new Promise<void>((r) => httpWithCore.listen(0, '127.0.0.1', r));
  const httpWithCorePort = (httpWithCore.address() as AddressInfo).port;

  try {
    // Add one local Workbench plan_approval card so we verify merging across both sources.
    await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Send release note', objective: 'Post note', cwd: h.workdir, doneWhen: ['sent'], ownerStep: 'outward' }],
    });

    // 1. Core healthy: merges actionable proposals (excluding applied/rejected/deferred & superseded stale) with local cards.
    const surf = await fetch(`http://127.0.0.1:${httpWithCorePort}/api/steward/surface`).then(
      (r) => r.json() as Promise<Record<string, any>>,
    );
    assert.equal(surf.sources.coreActions.status, 'ok');
    assert.equal(surf.sources.coreActions.itemCount, 4);
    assert.equal(surf.counts.coreActions, 4);
    assert.equal(surf.counts.needsYou, 5); // 4 core_action_proposal + 1 plan_approval

    const coreCards = surf.inlineCards.filter((c: { kind: string }) => c.kind === 'core_action_proposal');
    assert.deepEqual(
      coreCards.map((c: { proposalId: string }) => c.proposalId).sort(),
      ['proposal-merge-1', 'proposal-regen-fresh', 'proposal-regen-from-failed', 'proposal-stale-active'],
    );
    const mergeCard = coreCards.find((c: { proposalId: string }) => c.proposalId === 'proposal-merge-1');
    assert.equal(mergeCard.actionKind, 'pr.merge');
    assert.equal(mergeCard.riskLevel, 'high');
    assert.equal(mergeCard.goalId, 'goal-alpha');
    assert.equal(mergeCard.contextKind, 'goal');
    assert.equal(
      coreCards.some((c: { proposalId: string }) => c.proposalId === 'proposal-expired-context'),
      false,
      'expired proposals (context.expires_at <= now) must be auto-filtered',
    );
    assert.equal(
      coreCards.some((c: { proposalId: string }) => c.proposalId === 'proposal-monitor-superseded'),
      false,
      'monitor.update proposals invalidated by target_todo_updated must be auto-filtered',
    );
    assert.equal(mergeCard.parameters.pr_number, 9401);
    assert.equal(mergeCard.parameters.api_key, undefined, 'sensitive parameter keys must be stripped');
    assert.equal(mergeCard.parameters.auth_token, undefined, 'sensitive parameter keys must be stripped');
    assert.deepEqual(mergeCard.evidence, ['CI checks passed', 'Branch up to date']);

    const staleCard = coreCards.find((c: { proposalId: string }) => c.proposalId === 'proposal-stale-active');
    assert.equal(staleCard.stale, true);

    // 1b. Owner dismisses a stale Core proposal locally via HTTP route (never hitting Core 409 /cancel) -> hidden from subsequent surface()!
    const dismissRes = await fetch(
      `http://127.0.0.1:${httpWithCorePort}/api/steward/core-actions/proposal-stale-active/dismiss`,
      { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' },
    );
    assert.equal(dismissRes.status, 200);
    const afterDismiss = await fetch(`http://127.0.0.1:${httpWithCorePort}/api/steward/surface`).then(
      (r) => r.json() as Promise<Record<string, any>>,
    );
    assert.equal(afterDismiss.counts.coreActions, 3);
    assert.equal(
      afterDismiss.inlineCards.some((c: { kind: string; proposalId?: string }) => c.kind === 'core_action_proposal' && c.proposalId === 'proposal-stale-active'),
      false,
      'locally dismissed stale proposal must stay hidden from needsYou',
    );

    // 2. Core unreachable -> strict fail-open: local Workbench cards stay intact and sources.coreActions reports unavailable.
    await new Promise<void>((r) => mockCore.close(() => r()));
    const degraded = await h.ledger.inbox.surface({ coreUrl, timeoutMs: 500 });
    assert.equal(degraded.sources.coreActions.status, 'unavailable');
    assert.ok(degraded.sources.coreActions.error);
    assert.equal(degraded.counts.coreActions, 0);
    assert.equal(degraded.counts.needsYou, 1);
    assert.equal(degraded.inlineCards.some((c) => c.kind === 'plan_approval'), true);
  } finally {
    await new Promise<void>((r) => httpWithCore.close(() => r()));
    await new Promise<void>((r) => mockCore.close(() => r()));
    await h.cleanup();
  }
});

test('concern ack rejects non-reported records with 409, keeps first report visible on surface, and is idempotent on retry', async () => {
  const h = await createInboxHarness();
  try {
    const base = `http://127.0.0.1:${h.port}`;

    // 1. Create an open concern (not yet reported).
    const created = await fetch(`${base}/api/steward/concerns`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title: '发布完成前汇报测试结果', conditionSummary: 'CI green' }),
    }).then((r) => r.json() as Promise<{ id: string; status: string; acknowledgedAt: string | null }>);
    assert.equal(created.status, 'open');
    assert.equal(created.acknowledgedAt, null);

    // 2. Premature ack on an open concern MUST fail with 409 and MUST NOT write acknowledged_at.
    const prematureAck = await fetch(`${base}/api/steward/concerns/${encodeURIComponent(created.id)}/ack`, {
      method: 'POST',
    });
    assert.equal(prematureAck.status, 409);
    const prematureBody = (await prematureAck.json()) as Record<string, any>;
    assert.equal(prematureBody.error, 'concern_not_reported:open');
    const stillOpen = h.ledger.inbox.getConcern(created.id)!;
    assert.equal(stillOpen.status, 'open');
    assert.equal(stillOpen.acknowledgedAt, null);

    // Cancelled concerns must also reject ack with 409 without writing acknowledged_at.
    const cancelledConcern = await fetch(`${base}/api/steward/concerns`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title: '已取消的关切' }),
    }).then((r) => r.json() as Promise<{ id: string }>);
    const cancelRes = await fetch(`${base}/api/steward/concerns/${encodeURIComponent(cancelledConcern.id)}/cancel`, {
      method: 'POST',
    });
    assert.equal(cancelRes.status, 200);
    const ackCancelled = await fetch(`${base}/api/steward/concerns/${encodeURIComponent(cancelledConcern.id)}/ack`, {
      method: 'POST',
    });
    assert.equal(ackCancelled.status, 409);
    assert.equal(h.ledger.inbox.getConcern(cancelledConcern.id)?.acknowledgedAt, null);

    // 3. First evidenced reportConcern transitions open -> reported and MUST surface on single-pane surface().
    const reportRes = await fetch(`${base}/api/steward/concerns/${encodeURIComponent(created.id)}/report`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ summary: '全套验证已通过', evidence: 'pytest 20/20 passed' }),
    });
    assert.equal(reportRes.status, 200);
    const reported = (await reportRes.json()) as { id: string; status: string; acknowledgedAt: string | null };
    assert.equal(reported.status, 'reported');
    assert.equal(reported.acknowledgedAt, null);

    const surfBeforeAck = await fetch(`${base}/api/steward/surface`).then(
      (r) => r.json() as Promise<Record<string, any>>,
    );
    assert.equal(surfBeforeAck.counts.needsYou, 1);
    assert.equal(
      surfBeforeAck.inlineCards.some(
        (c: { kind: string; concernId?: string; reportEvidence?: string | null }) =>
          c.kind === 'concern_report' && c.concernId === created.id && c.reportEvidence === 'pytest 20/20 passed',
      ),
      true,
    );

    // 4. Normal ack after report succeeds (200) and hides the receipt card from surface().
    const ack1Res = await fetch(`${base}/api/steward/concerns/${encodeURIComponent(created.id)}/ack`, {
      method: 'POST',
    });
    assert.equal(ack1Res.status, 200);
    const ack1 = (await ack1Res.json()) as { acknowledgedAt: string | null };
    assert.ok(ack1.acknowledgedAt);

    const surfAfterAck = await fetch(`${base}/api/steward/surface`).then(
      (r) => r.json() as Promise<Record<string, any>>,
    );
    assert.equal(surfAfterAck.counts.needsYou, 0);
    assert.equal(surfAfterAck.inlineCards.some((c: { kind: string }) => c.kind === 'concern_report'), false);

    // 5. Retrying ack on the same reported concern is idempotent (200) and preserves original acknowledgedAt.
    await new Promise((r) => setTimeout(r, 15));
    const ack2Res = await fetch(`${base}/api/steward/concerns/${encodeURIComponent(created.id)}/ack`, {
      method: 'POST',
    });
    assert.equal(ack2Res.status, 200);
    const ack2 = (await ack2Res.json()) as { acknowledgedAt: string | null };
    assert.equal(ack2.acknowledgedAt, ack1.acknowledgedAt);

    // 6. Defense in depth: even if a legacy DB row had acknowledged_at set while open, reportConcern clears it.
    const legacy = h.ledger.inbox.createConcern({ title: '旧库异常行' });
    h.store.db
      .prepare(`UPDATE steward_concerns SET acknowledged_at = ? WHERE id = ?`)
      .run('2026-01-01T00:00:00.000Z', legacy.id);
    const legacyReported = h.ledger.inbox.reportConcern({
      id: legacy.id,
      summary: '首次带证据回报',
      evidence: 'build green',
    });
    assert.equal(legacyReported.status, 'reported');
    assert.equal(legacyReported.acknowledgedAt, null);
    assert.equal(
      (await h.ledger.inbox.surface()).inlineCards.some((c) => c.kind === 'concern_report' && c.concernId === legacy.id),
      true,
    );
  } finally {
    await h.cleanup();
  }
});
