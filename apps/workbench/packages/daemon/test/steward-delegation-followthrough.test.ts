import { test } from 'node:test';
import assert from 'node:assert/strict';
import { request as httpRequest } from 'node:http';
import type { AddressInfo } from 'node:net';
import { mkdtempSync, mkdirSync, readFileSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { LoopxService } from '../src/adapters/loopx/service.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { AttachmentStore } from '../src/attachments.js';
import { Workdirs } from '../src/workdirs.js';
import { StewardLedgerService, stewardServer } from '../src/steward-ledger.js';
import { createHttpServer, listenPrivate } from '../src/http.js';
import type {
  AgentAdapter,
  AgentSession,
  ModelOption,
  SlashCommand,
  StartSessionOptions,
  TurnHooks,
  TurnInput,
  TurnResult,
} from '../src/adapters/types.js';

type ScriptedTurn = (input: TurnInput, hooks: TurnHooks) => Promise<TurnResult>;

class ScriptedAdapter implements AgentAdapter {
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

  readonly prompts: string[] = [];
  private readonly handlers: ScriptedTurn[] = [];
  private fallback: ScriptedTurn = async (_input, hooks) => {
    hooks.emit({ type: 'message.delta', data: { text: 'ok' } });
    return { stopReason: 'end_turn' };
  };

  enqueue(...turns: ScriptedTurn[]): void {
    this.handlers.push(...turns);
  }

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
        this.prompts.push(input.text);
        const handler = this.handlers.shift() ?? this.fallback;
        return await new Promise<TurnResult>((resolve, reject) => {
          cancelFn = () => resolve({ stopReason: 'cancelled' });
          handler(input, hooks).then(resolve, reject);
        });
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
  return new Promise((resolve, reject) => {
    const payload = JSON.stringify(body);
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
        res.on('data', (c) => chunks.push(c));
        res.on('end', () => {
          resolve({ status: res.statusCode ?? 0, json: JSON.parse(Buffer.concat(chunks).toString('utf8')) });
        });
      },
    );
    req.on('error', reject);
    req.end(payload);
  });
}

async function openHarness(opts: {
  root?: string;
  supervisionEnabled?: boolean;
  adapter?: ScriptedAdapter;
} = {}) {
  const owned = !opts.root;
  const root = opts.root ?? mkdtempSync(join(tmpdir(), 'lx-del-'));
  const dataDir = join(root, 'data');
  const workdir = join(root, 'repo');
  mkdirSync(dataDir, { recursive: true });
  mkdirSync(workdir, { recursive: true });

  const store = new Store(dataDir);
  const adapter = opts.adapter ?? new ScriptedAdapter();
  const adapters = new Map<string, AgentAdapter>([['codex', adapter]]);
  const dirs = new Workdirs([workdir]);
  const attachments = new AttachmentStore(dataDir);
  const manager = new ThreadManager(store, adapters, dirs, attachments);
  const loopx = new LoopxService({
    dataDir,
    adapters,
    dirs,
    cli: { command: [process.execPath, join(import.meta.dirname, 'fixtures/fake-loopx.mjs')] },
  });
  loopx.attach(manager);
  manager.loopx = loopx;

  const ledger = new StewardLedgerService({
    store,
    manager,
    adapters,
    dataDir,
    loopx,
    supervision: { enabled: opts.supervisionEnabled ?? true, startTimer: false, autoReviewOnIdle: false },
  });
  const sockServer = stewardServer(ledger);
  await listenPrivate(sockServer, ledger.socketPath);
  const cred = JSON.parse(readFileSync(ledger.credentialPath, 'utf8')) as { token: string; socketPath: string };
  const httpServer = createHttpServer({
    manager,
    trusted: true,
    version: '0.1.0',
    stewardLedger: ledger,
  });
  await new Promise<void>((r) => httpServer.listen(0, '127.0.0.1', r));
  const port = (httpServer.address() as AddressInfo).port;
  const sock = {
    socketPath: cred.socketPath,
    token: cred.token,
    close: () => new Promise<void>((r) => sockServer.close(() => r())),
  };

  return {
    root,
    dataDir,
    workdir,
    store,
    adapter,
    manager,
    loopx,
    ledger,
    sock,
    port,
    close: async (removeDisk = owned) => {
      await manager.shutdown();
      await sock.close();
      await new Promise<void>((r) => httpServer.close(() => r()));
      ledger.dispose();
      store.close();
      if (removeDisk) rmSync(root, { recursive: true, force: true });
    },
  };
}

const DELEGATION_ID_A = 'a'.repeat(64);
const DELEGATION_ID_B = 'b'.repeat(64);

test('ordinary non-Goal session traces partial delivery, code-only not-live gap, explicit acceptance, and survives daemon restart', async () => {
  const h = await openHarness({ supervisionEnabled: true });
  const closeoutPartial = [
    'Implemented core patch; local service not upgraded yet.',
    '<closeout status="not_done" merged="no" deployed="no">',
    'did: opened PR #9001 with handler fix',
    'artifact: pr https://github.com/loopx-project/loopx/pull/9001',
    'verified: npm test passed (12/12)',
    'missing: local runtime still running previous build; needs owner upgrade approval',
    'waiting: maintainer merge and local upgrade authorization',
    'unblock: user',
    '</closeout>',
  ].join('\n');
  const closeoutFinal = [
    'Completed remaining check and documented live boundary.',
    '<closeout status="done" merged="yes" deployed="yes">',
    'did: merged PR #9001 and verified live local reload',
    'artifact: pr https://github.com/loopx-project/loopx/pull/9001',
    'verified: npm test + live endpoint readback ok',
    '</closeout>',
  ].join('\n');

  let taskId = '';
  let turn1 = '';
  try {
    h.adapter.enqueue(
      async (_input, hooks) => {
        hooks.emit({ type: 'message.delta', data: { text: closeoutPartial } });
        return { stopReason: 'end_turn' };
      },
      async (_input, hooks) => {
        hooks.emit({ type: 'message.delta', data: { text: closeoutFinal } });
        return { stopReason: 'end_turn' };
      },
    );

    // 1. Dispatch an ordinary non-Goal task with verified Core delegation binding and return target (no forced Goal creation).
    const handoff = await callUnixSocket(h.sock.socketPath, {
      method: 'steward_session_handoff',
      params: {
        mode: 'spawn',
        title: 'Repair live assistant bridge',
        objective: 'Fix handler and confirm local runtime activation',
        done_when: ['Tests pass', 'Local runtime activated'],
        cwd: h.workdir,
        workspace: 'none',
        return_route: {
          channel: 'manager',
          delegation: { request_id: DELEGATION_ID_A, revision: 2, agent_id: 'personal-bots-builder' },
          return_target: { channel: 'lark_private', conversation_id: 'conv-origin-1', audience: 'owner' },
        },
      },
    }, h.sock.token);
    assert.equal(handoff.status, 200);
    taskId = handoff.json.result.task.id;
    assert.equal(handoff.json.result.task.promotedGoalId, null, 'ordinary session requires no forced Goal');
    await waitFor(() => h.ledger.dispatch.getTask(taskId)?.status === 'idle');
    turn1 = h.ledger.dispatch.getTask(taskId)!.lastTurnId!;

    // 2. Query by exact delegation_request_id + revision: verifies partial delivery & code-only not-live boundary.
    const listed1 = await callUnixSocket(h.sock.socketPath, {
      method: 'steward_task_list',
      params: { delegation_request_id: DELEGATION_ID_A, delegation_revision: 2 },
    }, h.sock.token);
    assert.equal(listed1.status, 200);
    assert.equal(listed1.json.result.tasks.length, 1);
    const t1 = listed1.json.result.tasks[0];
    assert.equal(t1.id, taskId);
    assert.equal(t1.workerReport.merged, 'no');
    assert.equal(t1.workerReport.deployed, 'no');
    assert.equal(t1.followthrough.delivery.trustLevel, 'agent_reported_unverified');
    assert.equal(t1.followthrough.delivery.accepted, false);
    assert.equal(t1.followthrough.delivery.codeOnlyNotLive, true);
    assert.equal(t1.followthrough.remainingWork.hasRemainingWork, true);
    assert.equal(t1.followthrough.userIntervention.required, true);
    assert.ok(t1.followthrough.userIntervention.reasons.includes('local_activation_or_merge_required'));
    assert.ok(t1.followthrough.userIntervention.reasons.includes('worker_blocked_on_user'));
    assert.equal(t1.followthrough.originReturn.linkage, 'delegation_bound');
    assert.equal(t1.followthrough.originReturn.canRouteToOrigin, true);
    assert.equal(t1.followthrough.originReturn.delegation.requestId, DELEGATION_ID_A);
    assert.equal(t1.followthrough.originReturn.delegation.revision, 2);
    assert.match(t1.followthrough.naturalSummary, /交给 codex/);
    assert.match(t1.followthrough.naturalSummary, /未合入主干|尚未部署/);
    assert.match(t1.followthrough.naturalSummary, /需要用户介入/);

    // Non-matching revision returns empty list (never guesses across revisions).
    const wrongRev = await callUnixSocket(h.sock.socketPath, {
      method: 'steward_task_list',
      params: { delegation_request_id: DELEGATION_ID_A, delegation_revision: 1 },
    }, h.sock.token);
    assert.equal(wrongRev.status, 200);
    assert.deepEqual(wrongRev.json.result.tasks, []);

    // 3. Repeated verdict-less review queries stay idempotent without duplicating records or starting turns.
    const obs1 = await callUnixSocket(h.sock.socketPath, {
      method: 'steward_task_review',
      params: { task_id: taskId },
    }, h.sock.token);
    const obs2 = await callUnixSocket(h.sock.socketPath, {
      method: 'steward_task_review',
      params: { task_id: taskId },
    }, h.sock.token);
    assert.equal(obs1.status, 200);
    assert.equal(obs2.status, 200);
    assert.equal(obs1.json.result.id, obs2.json.result.id);
    assert.equal(obs1.json.result.verdict, 'pending_verification');
    assert.equal(h.adapter.prompts.length, 1);

    // 4. Grant supervision, rework once, and accept explicitly on turn 2.
    h.ledger.supervision.grantTaskSupervision(taskId);
    const rework = await callUnixSocket(h.sock.socketPath, {
      method: 'steward_task_review',
      params: { task_id: taskId, expected_last_turn_id: turn1, verdict: 'rework', summary: 'Complete live verification' },
    }, h.sock.token);
    assert.equal(rework.status, 200);
    assert.equal(rework.json.result.verdict, 'rework');
    await waitFor(() => h.adapter.prompts.length === 2 && h.ledger.dispatch.getTask(taskId)?.status === 'idle');
    const turn2 = h.ledger.dispatch.getTask(taskId)!.lastTurnId!;
    assert.notEqual(turn2, turn1);

    const accept = await callUnixSocket(h.sock.socketPath, {
      method: 'steward_task_review',
      params: { task_id: taskId, expected_last_turn_id: turn2, verdict: 'accepted', summary: 'Live verification confirmed' },
    }, h.sock.token);
    assert.equal(accept.status, 200);
    assert.equal(accept.json.result.verdict, 'accepted');
    assert.equal(h.ledger.dispatch.getTask(taskId)?.status, 'completed');
  } finally {
    await h.close(false);
  }

  // 5. Simulate disconnect & daemon restart over the exact same SQLite DB.
  const restarted = await openHarness({ root: h.root, supervisionEnabled: true });
  try {
    const httpRes = await fetch(
      `http://127.0.0.1:${restarted.port}/api/steward/tasks?delegationRequestId=${DELEGATION_ID_A}&delegationRevision=2`,
    );
    assert.equal(httpRes.status, 200);
    const payload = await httpRes.json() as { tasks: Array<Record<string, any>> };
    assert.equal(payload.tasks.length, 1);
    const task = payload.tasks[0]!;
    assert.equal(task.id, taskId);
    assert.equal(task.status, 'completed');
    assert.equal(task.returnRoute.delegation.requestId, DELEGATION_ID_A);
    assert.equal(task.returnRoute.delegation.revision, 2);
    assert.equal(task.returnRoute.returnTarget.conversationId, 'conv-origin-1');
    assert.equal(task.followthrough.delivery.trustLevel, 'steward_accepted');
    assert.equal(task.followthrough.delivery.accepted, true);
    assert.equal(task.followthrough.delivery.codeOnlyNotLive, false);
    assert.equal(task.followthrough.remainingWork.hasRemainingWork, false);
    assert.equal(task.followthrough.originReturn.canRouteToOrigin, true);
    assert.match(task.followthrough.naturalSummary, /已明确验收通过/);
  } finally {
    await restarted.close(true);
  }
});

test('missing linkage stays unlinked without guessing by title/clientRequestId; invalid bindings fail closed', async () => {
  const h = await openHarness({ supervisionEnabled: false });
  try {
    // Reject malformed delegation / returnTarget fail-closed.
    const badDelegation = await callUnixSocket(h.sock.socketPath, {
      method: 'steward_session_handoff',
      params: {
        mode: 'spawn',
        title: 'Bad delegation',
        objective: 'Should fail validation',
        cwd: h.workdir,
        workspace: 'none',
        return_route: { delegation: { request_id: 'not-a-sha256', revision: 1 } },
      },
    }, h.sock.token);
    assert.equal(badDelegation.status, 400);

    const badAudience = await callUnixSocket(h.sock.socketPath, {
      method: 'steward_session_handoff',
      params: {
        mode: 'spawn',
        title: 'Bad audience',
        objective: 'Should fail validation',
        cwd: h.workdir,
        workspace: 'none',
        return_route: { return_target: { channel: 'lark_group', audience: 'everyone' } },
      },
    }, h.sock.token);
    assert.equal(badAudience.status, 400);

    // Ordinary task with title + clientRequestId but no delegation/returnTarget remains explicitly unlinked.
    const unlinked = await callUnixSocket(h.sock.socketPath, {
      method: 'steward_session_handoff',
      params: {
        mode: 'spawn',
        title: `delegation:${DELEGATION_ID_B}`,
        objective: 'Check unlinked preservation',
        done_when: ['Verify'],
        cwd: h.workdir,
        workspace: 'none',
        client_request_id: `req-${DELEGATION_ID_B.slice(0, 16)}`,
      },
    }, h.sock.token);
    assert.equal(unlinked.status, 200);
    const taskId = unlinked.json.result.task.id;
    await waitFor(() => h.ledger.dispatch.getTask(taskId)?.status === 'idle');

    // Query by DELEGATION_ID_B must NOT match by title or clientRequestId.
    const byDelegation = await callUnixSocket(h.sock.socketPath, {
      method: 'steward_task_list',
      params: { delegation_request_id: DELEGATION_ID_B },
    }, h.sock.token);
    assert.equal(byDelegation.status, 200);
    assert.deepEqual(byDelegation.json.result.tasks, []);

    // Reading the task itself keeps linkage='unlinked' and blocks cross-session routing.
    const listed = await callUnixSocket(h.sock.socketPath, {
      method: 'steward_task_list',
      params: {},
    }, h.sock.token);
    const item = listed.json.result.tasks.find((t: any) => t.id === taskId);
    assert.equal(item.followthrough.originReturn.linkage, 'unlinked');
    assert.equal(item.followthrough.originReturn.canRouteToOrigin, false);
    assert.equal(item.followthrough.originReturn.blockedReason, 'unlinked_origin');

    // Disabled-state quiet regression: tick() does nothing while read-only followthrough remains truthful.
    const tick = await h.ledger.supervision.tick();
    assert.equal(tick.reviewsRun, 0);
    assert.equal(tick.reworksSent, 0);
    assert.equal(item.followthrough.followthrough.supervisionEnabled, false);
    assert.equal(h.adapter.prompts.length, 1);
  } finally {
    await h.close(true);
  }
});

test('wrong parent Goal instance blocks origin routing and review; group audience redacts local paths', async () => {
  const h = await openHarness({ supervisionEnabled: true });
  try {
    const parent = await h.manager.createThread({ agent: 'codex', cwd: h.workdir, title: 'Main parent' });
    h.loopx.bindings.set(parent.id, {
      goalId: 'goal-alpha',
      goalAgentId: 'codex',
      managedAgentId: null,
      goalInstanceId: 'inst-1',
      workspace: h.workdir,
      permission: 'workspace_auto',
      goalTitle: 'Main parent',
      basis: 'workbench',
      source: 'launch',
    });

    // 1. Task bound to main_conversation at inst-1
    const mainTask = await h.ledger.dispatch.sessionHandoff({
      mode: 'spawn',
      title: 'Check parent instance',
      objective: 'Verify parent instance isolation',
      doneWhen: ['Done'],
      readonly: true,
      cwd: h.workdir,
      workspace: 'none',
      returnRoute: { channel: 'main_conversation', goalId: 'goal-alpha', parentThreadId: parent.id },
    });
    await waitFor(() => h.ledger.dispatch.getTask(mainTask.task.id)?.status === 'idle');

    // Rebind parent thread to a newer Goal instance inst-2 -> old task must fail closed and refuse origin routing.
    h.loopx.bindings.set(parent.id, {
      goalId: 'goal-alpha',
      goalAgentId: 'codex',
      managedAgentId: null,
      goalInstanceId: 'inst-2',
      workspace: h.workdir,
      permission: 'workspace_auto',
      goalTitle: 'Main parent',
      basis: 'workbench',
      source: 'launch',
    });
    const ft = h.ledger.supervision.describeTaskFollowthrough(h.ledger.dispatch.getTask(mainTask.task.id)!);
    assert.equal(ft.originReturn.parentBindingValid, false);
    assert.equal(ft.originReturn.canRouteToOrigin, false);
    assert.equal(ft.originReturn.blockedReason, 'parent_goal_mismatch');
    assert.equal(ft.delivery.trustLevel, 'unknown');
    assert.ok(ft.userIntervention.reasons.includes('parent_binding_mismatch'));

    const staleReview = await callUnixSocket(h.sock.socketPath, {
      method: 'steward_task_review',
      params: { task_id: mainTask.task.id, verdict: 'accepted' },
    }, h.sock.token);
    assert.equal(staleReview.status, 409);

    // 2. Group-audience return target redacts local absolute paths from originReturn.summary.
    h.adapter.enqueue(async (_input, hooks) => {
      hooks.emit({
        type: 'message.delta',
        data: {
          text: `<closeout status="not_done" merged="no" deployed="no">\ndid: checked\nmissing: file ${h.workdir}/secret-local.txt pending\n</closeout>`,
        },
      });
      return { stopReason: 'end_turn' };
    });
    const groupTask = await h.ledger.dispatch.sessionHandoff({
      mode: 'spawn',
      title: 'Group visibility check',
      objective: 'Ensure paths do not leak to group audience',
      doneWhen: ['Safe'],
      cwd: h.workdir,
      workspace: 'none',
      returnRoute: {
        channel: 'manager',
        delegation: { requestId: DELEGATION_ID_B, revision: 1 },
        returnTarget: { channel: 'lark_group', conversationId: 'grp-1', audience: 'group' },
      },
    });
    await waitFor(() => h.ledger.dispatch.getTask(groupTask.task.id)?.status === 'idle');
    const groupFt = h.ledger.supervision.describeTaskFollowthrough(h.ledger.dispatch.getTask(groupTask.task.id)!);
    assert.equal(groupFt.originReturn.audience, 'group');
    assert.equal(groupFt.originReturn.redactedForAudience, true);
    assert.doesNotMatch(groupFt.originReturn.summary, new RegExp(h.workdir.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')));
    assert.match(groupFt.originReturn.summary, /\[redacted-path\]/);
  } finally {
    await h.close(true);
  }
});

test('revoked authorization blocks steward socket rework while owner HTTP remains available; concurrent reworks serialize to one turn', async () => {
  const h = await openHarness({ supervisionEnabled: true });
  let releaseGit!: () => void;
  const gitGate = new Promise<void>((resolve) => { releaseGit = resolve; });
  try {
    h.adapter.enqueue(
      async (_input, hooks) => {
        hooks.emit({ type: 'message.delta', data: { text: '<closeout status="done" merged="no" deployed="no">\ndid: draft\nverified: untested\n</closeout>' } });
        return { stopReason: 'end_turn' };
      },
      async (_input, hooks) => {
        hooks.emit({ type: 'message.delta', data: { text: '<closeout status="done" merged="yes" deployed="yes">\ndid: fixed\nverified: passed\n</closeout>' } });
        return { stopReason: 'end_turn' };
      },
    );

    const dispatched = await h.ledger.dispatch.sessionHandoff({
      mode: 'spawn',
      title: 'Auth and concurrency check',
      objective: 'Verify revocation and concurrent rework',
      doneWhen: ['Verified'],
      cwd: h.workdir,
      workspace: 'none',
      returnRoute: {
        channel: 'manager',
        delegation: { requestId: DELEGATION_ID_A, revision: 3 },
        returnTarget: { channel: 'manager', conversationId: 'steward-main', audience: 'owner' },
      },
    });
    const taskId = dispatched.task.id;
    await waitFor(() => h.ledger.dispatch.getTask(taskId)?.status === 'idle');
    const turn1 = h.ledger.dispatch.getTask(taskId)!.lastTurnId!;

    // 1. Without a grant, steward socket rework is rejected with 403 supervision_not_authorized.
    const ungranted = await callUnixSocket(h.sock.socketPath, {
      method: 'steward_task_review',
      params: { task_id: taskId, expected_last_turn_id: turn1, verdict: 'rework', summary: 'No grant' },
    }, h.sock.token);
    assert.equal(ungranted.status, 403);
    assert.equal(h.adapter.prompts.length, 1);

    // 2. Grant then explicitly revoke -> socket rework must still be rejected (403) and followthrough records grantRevoked.
    h.ledger.supervision.grantTaskSupervision(taskId);
    h.ledger.supervision.revokeTaskSupervision(taskId, 'owner_revoked');
    const revoked = await callUnixSocket(h.sock.socketPath, {
      method: 'steward_task_review',
      params: { task_id: taskId, expected_last_turn_id: turn1, verdict: 'rework', summary: 'After revoke' },
    }, h.sock.token);
    assert.equal(revoked.status, 403);
    assert.equal(h.adapter.prompts.length, 1);
    const ftRevoked = h.ledger.supervision.describeTaskFollowthrough(h.ledger.dispatch.getTask(taskId)!);
    assert.equal(ftRevoked.followthrough.grantRevoked, true);
    assert.equal(ftRevoked.followthrough.grantActive, false);
    assert.ok(ftRevoked.userIntervention.reasons.includes('supervision_revoked'));

    // 3. Re-grant and race two concurrent steward_task_review(verdict='rework') calls while git evidence read is paused.
    h.ledger.supervision.grantTaskSupervision(taskId);
    const sup = h.ledger.supervision as unknown as { collectReadonlyGitEvidence(cwd: string): Promise<string | null> };
    const origGit = sup.collectReadonlyGitEvidence.bind(h.ledger.supervision);
    let enteredGit = 0;
    sup.collectReadonlyGitEvidence = async (cwd: string) => {
      enteredGit += 1;
      await gitGate;
      return origGit(cwd);
    };

    const req1 = callUnixSocket(h.sock.socketPath, {
      method: 'steward_task_review',
      params: { task_id: taskId, expected_last_turn_id: turn1, verdict: 'rework', summary: 'First rework' },
    }, h.sock.token);
    await waitFor(() => enteredGit === 1);
    const req2 = callUnixSocket(h.sock.socketPath, {
      method: 'steward_task_review',
      params: { task_id: taskId, expected_last_turn_id: turn1, verdict: 'rework', summary: 'Competing rework' },
    }, h.sock.token);
    const r2 = await req2;
    assert.equal(r2.status, 409, 'competing concurrent rework rejected deterministically before starting a second turn');
    releaseGit();
    const r1 = await req1;
    assert.equal(r1.status, 200);
    assert.equal(r1.json.result.verdict, 'rework');
    await waitFor(() => h.adapter.prompts.length === 2 && h.ledger.dispatch.getTask(taskId)?.status === 'idle');
    assert.equal(h.adapter.prompts.length, 2, 'strictly one rework turn started');
    assert.equal(h.ledger.supervision.getTaskReviewState(taskId)?.reworkCount, 1);

    // 4. Even after revoking again, direct owner HTTP acceptance still succeeds.
    h.ledger.supervision.revokeTaskSupervision(taskId, 'owner_only_accept');
    const turn2 = h.ledger.dispatch.getTask(taskId)!.lastTurnId!;
    const ownerAccept = await fetch(`http://127.0.0.1:${h.port}/api/steward/tasks/${taskId}/review`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ expectedLastTurnId: turn2, verdict: 'accepted', summary: 'Owner verified' }),
    });
    assert.equal(ownerAccept.status, 200);
    assert.equal(h.ledger.dispatch.getTask(taskId)?.status, 'completed');
  } finally {
    releaseGit();
    await h.close(true);
  }
});
