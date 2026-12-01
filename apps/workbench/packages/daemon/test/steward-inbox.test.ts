import { test } from 'node:test';
import assert from 'node:assert/strict';
import { request as httpRequest } from 'node:http';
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
  const dir = mkdtempSync(join(tmpdir(), 'steward-inbox-'));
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
    assert.equal(h.ledger.inbox.surface().counts.openConcerns, 1);
    assert.equal(h.ledger.inbox.surface().inlineCards.length, 0);

    // Report closes concern and surfaces a receipt card until acknowledged.
    const reported = h.ledger.inbox.reportConcern({
      id: c.id,
      summary: '导出测试全部通过（14/14）',
      evidence: 'pytest exit 0',
    });
    assert.equal(reported.status, 'reported');
    assert.ok(reported.closedAt);
    assert.equal(h.ledger.inbox.surface().inlineCards.some((x) => x.kind === 'concern_report' && x.concernId === c.id), true);

    // Acknowledge removes the receipt card from needsYou.
    h.ledger.inbox.acknowledgeConcern(c.id);
    assert.equal(h.ledger.inbox.surface().inlineCards.some((x) => x.kind === 'concern_report'), false);

    // Follow-up: scheduled -> due -> ack (one-shot fires, recurring reschedules).
    const oneShot = h.ledger.inbox.scheduleFollowup({ prompt: 'Check CI build', afterMinutes: 10 });
    assert.equal(oneShot.status, 'scheduled');
    const futureMs = Date.now() + 15 * 60_000;
    const snapDue = h.ledger.inbox.surface(futureMs);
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
