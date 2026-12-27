import assert from 'node:assert/strict';
import { test, type TestContext } from 'node:test';
import { mkdtempSync, mkdirSync, rmSync, symlinkSync } from 'node:fs';
import { request, type Server } from 'node:http';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { randomUUID } from 'node:crypto';
import type { AgentAdapter, StartOptions } from '../src/adapters/types.js';

// The same public-path oracle can also exercise the compiled package.
const moduleRoot = process.env.STEWARD_TEST_BUILD === '1' ? '../dist/' : '../src/';
const load = (name: string) => import(new URL(`${moduleRoot}${name}.js`, import.meta.url).href);
const { Store } = await load('store');
const { ThreadManager } = await load('threads');
const { AttachmentStore } = await load('attachments');
const { Workdirs, realPath } = await load('workdirs');
const { LoopxService } = await load('adapters/loopx/service');
const { StewardLedgerService, stewardServer } = await load('steward-ledger');
const { StewardEscalationService } = await load('steward-escalation');
const { createHttpServer, listenPrivate } = await load('http');

async function harness(t: TestContext, trusted = false) {
  const dir = mkdtempSync(join(tmpdir(), 'esc-'));
  const workspace = join(dir, 'goal');
  const operations = join(dir, 'ops');
  const forbidden = join(dir, 'forbidden');
  for (const path of [workspace, operations, forbidden]) mkdirSync(path);
  const dataDir = join(dir, 'd');
  const starts: StartOptions[] = [];
  let failAvailable = false;
  const adapter: AgentAdapter = {
    id: 'codex', label: 'Test Agent',
    capabilities: {
      resume: true, approvals: true, permissionModes: ['ask', 'auto_edit', 'full_access'],
      effortLevels: ['low', 'medium', 'high'], images: false, deleteSession: false, history: false,
      quota: false, fork: false, forkAt: false, multiAccount: false, forkInto: false,
    },
    available: async () => { if (failAvailable) throw new Error('synthetic_dispatch_failure'); return true; },
    models: async () => [{ id: 'test-model', name: 'Test Model' }],
    start: async (opts) => {
      starts.push(opts);
      return {
        id: `session-${starts.length}`,
        prompt: async (_input, hooks) => {
          hooks.emit({ type: 'message.delta', data: { text: 'synthetic result' } });
          return { stopReason: 'end_turn' };
        },
        cancel: async () => undefined, close: async () => undefined,
      };
    },
  };
  const adapters = new Map([['codex', adapter]]);
  const store = new Store(dataDir);
  const dirs = new Workdirs([workspace, operations]);
  const manager = new ThreadManager(store, adapters, dirs, new AttachmentStore(dataDir));
  const loopx = new LoopxService({ dataDir, adapters, dirs });
  loopx.attach(manager);
  manager.loopx = loopx;
  const ledger = new StewardLedgerService({
    store, manager, adapters, loopx, dataDir, coreUrl: null,
    supervision: { enabled: false, startTimer: false, autoReviewOnIdle: false },
  });
  const servers: Server[] = [];
  t.after(async () => {
    for (const server of servers) {
      server.closeAllConnections?.();
      await new Promise<void>((r) => server.close(() => r()));
    }
    ledger.dispose();
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  });
  const bind = async (goalId: string, permission = 'workspace_auto') => {
    const thread = await manager.createThread({ agent: 'codex', cwd: workspace, title: goalId });
    loopx.bindings.set(thread.id, {
      goalId, goalAgentId: 'codex', managedAgentId: null, goalInstanceId: null,
      workspace, permission, goalTitle: goalId, basis: 'workbench', source: 'launch',
    });
    return thread;
  };
  const main = await bind('goal-a');
  const other = await bind('goal-b');
  const ro = await bind('goal-ro', 'read_only');
  const socket = stewardServer(ledger);
  servers.push(socket);
  assert.equal(await listenPrivate(socket, ledger.socketPath), true);
  const rpc = (params: Record<string, unknown>, thread = main) => new Promise<any>((resolve, reject) => {
    const token = ledger.mainConversationEnvironment(thread.id).LOOPX_WORKBENCH_MAIN_TOKEN;
    const req = request({ socketPath: ledger.socketPath, path: '/rpc', method: 'POST', headers: {
      'Content-Type': 'application/json', Authorization: `Bearer ${token}`,
    } }, (res) => {
      let text = '';
      res.on('data', (chunk) => { text += chunk; });
      res.on('end', () => resolve({ status: res.statusCode, ...JSON.parse(text) }));
    });
    req.on('error', reject);
    req.end(JSON.stringify({ method: 'steward_session_handoff', params: {
      mode: 'spawn', title: 'Controlled operation', objective: 'Check synthetic operational files', agent: 'codex', ...params,
    } }));
  });
  const http = createHttpServer({ manager, loopx, trusted, stewardLedger: ledger, token: 'synthetic-owner', webDir: null, version: 'test' });
  servers.push(http);
  await new Promise<void>((r) => http.listen(0, '127.0.0.1', r));
  const addr = http.address();
  assert.ok(addr && typeof addr === 'object');
  const api = async (path: string, body?: unknown, authenticated = true) => {
    const res = await fetch(`http://127.0.0.1:${addr.port}${path}`, {
      method: body === undefined ? 'GET' : 'POST',
      headers: { ...(authenticated ? { Authorization: 'Bearer synthetic-owner' } : {}), 'Content-Type': 'application/json' },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    return { status: res.status, json: await res.json() as any };
  };
  // Restored SQLite record from before loop-side dispatch was retired. A live
  // loop cannot create one. Exercise the actual approval and recovery paths.
  const seed = (params: Record<string, any> = {}, thread = main) => {
    const id = randomUUID();
    const cwd = params.cwd ?? operations;
    const readonly = params.readonly ?? thread === ro;
    const now = Date.now();
    const permission = params.permissionMode ?? (readonly ? 'read_only' : 'auto_edit');
    const reason = permission === 'full_access' || (thread === ro && !readonly)
      ? 'permission_escalation' : 'cwd_outside_goal_workspace';
    store.db.prepare(`INSERT INTO steward_escalation_proposals (
      id, goal_id, parent_thread_id, goal_workspace, requested_cwd, requested_permission_mode,
      reason, title, objective, impact_summary, agent, model, effort, client_request_id,
      status, created_at, expires_at, frozen_handoff_json
    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'Controlled operation', 'Check synthetic operational files',
      ?, 'codex', ?, ?, ?, 'pending', ?, ?, ?)`).run(
      id, loopx.binding(thread.id).goalId, thread.id, workspace, cwd, permission, reason,
      params.impactSummary ?? '', params.model ?? null, params.effort ?? null, params.clientRequestId ?? null,
      new Date(now).toISOString(), new Date(now + 30 * 60_000).toISOString(),
      JSON.stringify({ canonicalCwd: realPath(cwd), readonly, doneWhen: params.doneWhen ?? ['Controlled operation'],
        ownerStep: params.ownerStep ?? null, requireApproval: false }),
    );
    return ledger.escalations.get(id);
  };
  const baselineNeedsYou = (await api('/api/steward/surface')).json.counts.needsYou;
  const decide = (id: string, decision: string, extra = {}) => api(`/api/steward/escalations/${id}/decide`, { decision, ...extra });
  const cards = async (query = '') => (await api(`/api/steward/surface${query}`)).json;
  return { dir, workspace, operations, forbidden, store, ledger, manager, loopx, main, other, ro, starts,
    rpc, api, seed, decide, cards, bind, baselineNeedsYou, failDispatch: () => { failAvailable = true; } };
}

test('loop callers cannot create escalations even with explicit opt-in', async (t) => {
  const h = await harness(t);
  for (const requestApproval of [undefined, false, true, 'true', 1]) {
    for (const thread of [h.main, h.ro]) {
      const result = await h.rpc({ cwd: h.operations, permissionMode: 'full_access', requestApproval }, thread);
      assert.equal(result.status, 403);
      assert.equal(result.error, 'unauthorized_caller_role');
    }
  }
  assert.equal(h.ledger.escalations.list().length, 0);
  assert.equal(h.ledger.dispatch.listTasks().length, 0);
  assert.equal(h.starts.length, 0);
});

test('legacy proposals keep their original parent and frozen parameters', async (t) => {
  const h = await harness(t);
  const proposal = h.seed({ clientRequestId: 'same-request', impactSummary: 'Restore from snapshot', model: 'test-model', effort: 'high' });
  assert.equal(proposal.status, 'pending');
  assert.equal(proposal.reason, 'cwd_outside_goal_workspace');
  assert.equal(Date.parse(proposal.expiresAt) - Date.parse(proposal.createdAt), 30 * 60_000);
  assert.equal(proposal.requestedCwd, h.operations);
  const second = h.seed({ clientRequestId: 'same-request' }, h.other);
  const surface = await h.cards();
  assert.equal(surface.counts.needsYou, h.baselineNeedsYou + 2);
  const card = surface.inlineCards.find((c: any) => c.proposalId === proposal.id);
  assert.equal(card.kind, 'escalation_approval');
  assert.equal(card.reasonCode, 'workspace_boundary');
  assert.match(card.reasonSummary, /工作区/);
  assert.equal(card.id, `escalation:${proposal.id}`);
  assert.equal(card.parentThreadId, h.main.id);
  assert.equal(card.agent, 'codex');
  assert.equal(card.model, 'test-model');
  assert.equal(card.impactSummary, 'Restore from snapshot');
  const scoped = await h.cards(`?goalId=goal-a&parentThreadId=${h.main.id}`);
  assert.equal(scoped.counts.needsYou, 1);
  assert.equal(scoped.inlineCards[0].proposalId, proposal.id);
  const list = await h.api(`/api/steward/escalations?status=pending&goalId=goal-b&parentThreadId=${h.other.id}`);
  assert.equal(list.json.proposals.length, 1);
  assert.equal(list.json.proposals[0].id, second.id);
  assert.equal(h.ledger.dispatch.listTasks().length, 0);
  assert.equal(h.starts.length, 0);
  for (const params of [{ cwd: h.forbidden }, { cwd: h.forbidden, permissionMode: 'full_access' }]) {
    const denied = await h.rpc({ requestApproval: true, ...params });
    assert.equal(denied.status, 403);
    assert.equal(denied.error, 'unauthorized_caller_role');
  }
  symlinkSync(h.forbidden, join(h.workspace, 'escape'));
  const symlink = await h.rpc({ requestApproval: true, cwd: 'escape' });
  assert.equal(symlink.status, 403);
  assert.equal(symlink.error, 'unauthorized_caller_role');
  assert.equal(h.ledger.escalations.list().length, 2);
});

test('approve dispatches once with frozen arguments and original Goal route; concurrent clicks/replay lose', async (t) => {
  const h = await harness(t);
  const proposal = h.seed({ permissionMode: 'full_access', model: 'test-model', effort: 'high' });
  assert.equal(proposal.reason, 'permission_escalation');
  const gate = (await h.cards()).inlineCards.find((c: any) => c.proposalId === proposal.id);
  assert.equal(gate.reasonCode, 'permission_escalation');
  assert.match(gate.reasonSummary, /权限/);
  assert.equal(h.starts.length, 0);
  const replies = await Promise.all(Array.from({ length: 5 }, () => h.decide(proposal.id, 'approve', {
    note: 'One operation only', cwd: h.forbidden, objective: 'Unapproved override', permissionMode: 'ask',
  })));
  assert.equal(replies.filter((r) => r.status === 200).length, 1);
  for (const loser of replies.filter((r) => r.status !== 200)) {
    assert.equal(loser.status, 409);
    assert.equal(loser.json.error, 'escalation_already_decided');
  }
  const win = replies.find((r) => r.status === 200)!;
  assert.equal(win.json.proposal.status, 'consumed');
  assert.equal(win.json.proposal.decisionNote, 'One operation only');
  assert.ok(win.json.proposal.decidedAt);
  assert.equal(win.json.proposal.dispatchedTaskId, win.json.task.id);
  assert.equal(win.json.proposal.dispatchedThreadId, win.json.threadId);
  assert.ok(win.json.threadId);
  assert.equal(win.json.task.sourceCwd, h.operations);
  assert.equal(win.json.task.objective, proposal.objective);
  assert.equal(win.json.task.title, proposal.title);
  assert.equal(win.json.task.agent, 'codex');
  assert.equal(win.json.task.model, 'test-model');
  assert.equal(win.json.task.effort, 'high');
  assert.equal(win.json.task.permissionMode, 'full_access');
  assert.deepEqual(win.json.task.returnRoute, { channel: 'main_conversation', goalId: 'goal-a', parentThreadId: h.main.id, originId: h.main.id });
  assert.equal(h.ledger.dispatch.listTasks().length, 1);
  assert.equal(h.starts.length, 1);
  assert.equal(h.starts[0].cwd, h.operations);
  assert.equal(h.starts[0].permissionMode, 'full_access');
  assert.equal(h.starts[0].model, 'test-model');
  assert.equal(h.starts[0].effort, 'high');
  const replay = await h.decide(proposal.id, 'approve');
  assert.equal(replay.status, 409);
  assert.equal(replay.json.error, 'escalation_already_decided');
  const scoped = await h.cards(`?goalId=goal-a&parentThreadId=${h.main.id}`);
  assert.ok(!scoped.inlineCards.some((c: any) => c.kind === 'escalation_approval'));
  assert.equal(h.loopx.binding(h.main.id).permission, 'workspace_auto');
});

test('read-only cross-directory proposal stays read-only; explicit write escalation needs separate approval', async (t) => {
  const h = await harness(t);
  const readonly = h.seed({}, h.ro);
  assert.equal(readonly.requestedPermissionMode, 'read_only');
  const writable = h.seed({ cwd: h.workspace, readonly: false }, h.ro);
  assert.equal(writable.reason, 'permission_escalation');
  assert.equal(writable.requestedPermissionMode, 'auto_edit');
  const res = await h.decide(readonly.id, 'approve');
  assert.equal(res.status, 200, JSON.stringify(res.json));
  assert.equal(res.json.task.readonly, true);
  assert.equal(h.starts[0].permissionMode, 'ask');
  assert.equal(h.ledger.escalations.get(writable.id).status, 'pending');
});

test('reject removes card immediately, preserves decision note and prevents any later execution', async (t) => {
  const h = await harness(t);
  const proposal = h.seed();
  const reject = await h.decide(proposal.id, 'reject', { note: 'Not authorized' });
  assert.equal(reject.status, 200);
  assert.equal(reject.json.proposal.status, 'rejected');
  assert.equal(reject.json.proposal.decisionNote, 'Not authorized');
  assert.ok(reject.json.proposal.decidedAt);
  assert.equal((await h.cards()).counts.needsYou, h.baselineNeedsYou);
  const approve = await h.decide(proposal.id, 'approve');
  assert.equal(approve.status, 409);
  assert.equal(approve.json.error, 'escalation_already_decided');
  assert.equal(h.starts.length, 0);
});

test('expiration at exact TTL boundary removes cards and prevents approve/reject; request key can be reused', async (t) => {
  const h = await harness(t);
  const proposal = h.seed({ clientRequestId: 'expires' });
  h.store.db.prepare('UPDATE steward_escalation_proposals SET expires_at = ? WHERE id = ?').run(new Date(0).toISOString(), proposal.id);
  assert.equal((await h.cards()).counts.needsYou, h.baselineNeedsYou);
  for (const decision of ['approve', 'reject']) {
    const res = await h.decide(proposal.id, decision);
    assert.equal(res.status, 409);
    assert.equal(res.json.error, 'escalation_expired');
  }
  assert.equal(h.ledger.escalations.get(proposal.id).status, 'expired');
  const replacement = h.seed({ clientRequestId: 'expires' });
  assert.notEqual(replacement.id, proposal.id);
  const clock = () => Date.parse(replacement.expiresAt);
  const service = new StewardEscalationService({ store: h.store, manager: h.manager, dispatch: h.ledger.dispatch, now: clock });
  assert.equal(service.get(replacement.id).status, 'expired');
  assert.equal(h.starts.length, 0);
});

test('dispatch exceptions and revoked directory authorization land in failed, never reusable approved state', async (t) => {
  const h = await harness(t);
  const proposal = h.seed();
  h.failDispatch();
  const res = await h.decide(proposal.id, 'approve');
  assert.equal(res.status, 500);
  assert.equal(res.json.error, 'escalation_dispatch_failed');
  const persisted = h.ledger.escalations.get(proposal.id);
  assert.equal(persisted.status, 'failed');
  assert.match(persisted.errorMessage, /synthetic_dispatch_failure/);
  assert.equal((await h.cards()).counts.needsYou, h.baselineNeedsYou);
  assert.equal((await h.decide(proposal.id, 'approve')).status, 409);
  assert.equal(h.starts.length, 0);
  const nested = join(h.operations, 'nested');
  mkdirSync(nested);
  const revoked = h.seed({ cwd: nested });
  rmSync(nested, { recursive: true });
  symlinkSync(h.forbidden, nested);
  const denied = await h.decide(revoked.id, 'approve');
  assert.equal(denied.status, 403);
  assert.equal(denied.json.errorMessage, 'cwd_outside_allowed_workdirs');
  assert.equal(h.ledger.escalations.get(revoked.id).status, 'failed');
  assert.equal(h.starts.length, 0);
});

test('HTTP validates decision and owner authentication without changing pending state', async (t) => {
  const h = await harness(t);
  const proposal = h.seed();
  for (const decision of ['approved', '', null, true]) {
    const res = await h.api(`/api/steward/escalations/${proposal.id}/decide`, { decision });
    assert.equal(res.status, 400);
    assert.equal(res.json.error, 'invalid_escalation_decision');
  }
  assert.equal((await h.decide('missing', 'approve')).status, 404);
  assert.equal((await h.api(`/api/steward/escalations/${proposal.id}/decide`, { decision: 'approve' }, false)).status, 401);
  assert.equal((await h.api('/api/steward/escalations', undefined, false)).status, 401);
  assert.equal(h.ledger.escalations.get(proposal.id).status, 'pending');
  assert.equal(h.starts.length, 0);
});

test('a loop cannot continue through escalation and rebinding invalidates a legacy proposal', async (t) => {
  const h = await harness(t);
  const denied = await h.rpc({
    mode: 'continue', targetKind: 'workbench_thread', targetId: h.other.id,
    permissionMode: 'full_access', requestApproval: true,
  });
  assert.equal(denied.status, 403);
  assert.equal(denied.error, 'unauthorized_caller_role');
  assert.equal(h.ledger.escalations.list().length, 0);
  const proposal = h.seed();
  assert.equal(proposal.goalId, 'goal-a');
  assert.equal(proposal.parentThreadId, h.main.id);
  h.loopx.bindings.set(h.main.id, { ...h.loopx.binding(h.main.id), goalId: 'goal-rebound' });
  const decision = await h.decide(proposal.id, 'approve');
  assert.equal(decision.status, 409);
  assert.equal(decision.json.errorMessage, 'parent_goal_mismatch');
  assert.equal(h.ledger.escalations.get(proposal.id).status, 'failed');
  assert.equal(h.starts.length, 0);
});

test('HTTP approval consumes a restored SQLite proposal once across restarts', async (t) => {
  const h = await harness(t);
  const proposal = h.seed({ impactSummary: 'Restore synthetic snapshot' });
  assert.equal(proposal.impactSummary, 'Restore synthetic snapshot');
  assert.equal(h.starts.length, 0);
  const surface = await h.cards(`?goalId=goal-a&parentThreadId=${h.main.id}`);
  assert.equal(surface.inlineCards[0].proposalId, proposal.id);
  const approved = await h.decide(proposal.id, 'approve');
  assert.equal(approved.status, 200);
  assert.equal(approved.json.proposal.status, 'consumed');
  assert.equal(h.starts.length, 1);
  const db = new DatabaseSync(join(h.dir, 'd', 'hub.db'));
  try {
    const restarted = new StewardEscalationService({ store: { db }, manager: h.manager, dispatch: h.ledger.dispatch });
    const receipt = restarted.get(proposal.id);
    assert.equal(receipt.status, 'consumed');
    assert.equal(receipt.dispatchedTaskId, approved.json.task.id);
    assert.equal(receipt.dispatchedThreadId, approved.json.threadId);
    await assert.rejects(restarted.decide(proposal.id, 'approve'), (err: any) =>
      err.status === 409 && err.message === 'escalation_already_decided');
  } finally {
    db.close();
  }
});

test('independent SQLite connections cannot both claim a pending proposal', async (t) => {
  const h = await harness(t);
  const proposal = h.seed();
  const db = new DatabaseSync(join(h.dir, 'd', 'hub.db'));
  t.after(() => db.close());
  const peer = new StewardEscalationService({ store: { db }, manager: h.manager, dispatch: h.ledger.dispatch });
  const results = await Promise.allSettled([
    h.ledger.escalations.decide(proposal.id, 'approve'), peer.decide(proposal.id, 'approve'),
  ]);
  assert.equal(results.filter((r) => r.status === 'fulfilled').length, 1);
  const failure = results.find((r) => r.status === 'rejected') as PromiseRejectedResult;
  assert.equal(failure.reason.status, 409);
  assert.equal(failure.reason.message, 'escalation_already_decided');
  assert.equal(h.starts.length, 1);
  assert.equal(peer.get(proposal.id).status, 'consumed');
});


test('frozen readonly and doneWhen survive ask approval; inconsistent inputs cannot create proposals', async (t) => {
  const h = await harness(t);
  for (const [thread, params] of [[h.ro, {}], [h.main, { readonly: true }]]) {
    const proposal = h.seed({ ...params, permissionMode: 'ask', doneWhen: ['Check receipt', 'Run regression'] }, thread);
    const result = await h.decide(proposal.id, 'approve');
    assert.equal(result.status, 200);
    assert.equal(result.json.task.readonly, true);
    assert.deepEqual(result.json.task.doneWhen, ['Check receipt', 'Run regression']);
    assert.equal(result.json.task.workspacePolicy, 'none');
  }
  const invalid = await h.rpc({ readonly: true, permissionMode: 'full_access', cwd: h.operations, requestApproval: true });
  assert.equal(invalid.status, 403);
  assert.equal(h.ledger.escalations.list().length, 2);
});

test('escalation approval preserves the independent sensitive ownerStep gate', async (t) => {
  const h = await harness(t);
  for (const ownerStep of ['money', 'outward', 'irreversible']) {
    const proposal = h.seed({ ownerStep, doneWhen: ['Verify rollback'] });
    const result = await h.decide(proposal.id, 'approve');
    assert.equal(result.status, 200);
    assert.equal(result.json.task.ownerStep, ownerStep);
    assert.equal(result.json.task.status, 'awaiting_approval');
    assert.deepEqual(result.json.task.doneWhen, ['Verify rollback']);
    assert.equal(result.json.threadId, null);
  }
  assert.equal(h.starts.length, 0);
  const surface = await h.cards(`?parentThreadId=${h.main.id}`);
  assert.equal(surface.inlineCards.filter((c: any) => c.kind === 'plan_approval').length, 3);
});

test('directory target change between two globally allowed paths fails closed', async (t) => {
  const h = await harness(t);
  const link = join(h.workspace, 'operation-link');
  symlinkSync(h.operations, link);
  const proposal = h.seed({ cwd: link });
  rmSync(link);
  symlinkSync(h.workspace, link);
  const result = await h.decide(proposal.id, 'approve');
  assert.equal(result.status, 409);
  assert.equal(result.json.errorMessage, 'escalation_cwd_changed');
  assert.equal(h.ledger.escalations.get(proposal.id).status, 'failed');
  assert.equal(h.starts.length, 0);
});

test('trusted transport still cannot decide without an owner bearer', async (t) => {
  const h = await harness(t, true);
  const change = await h.api('/api/loopx/goals/goal-a/permission', { permission: 'full_access' }, false);
  assert.equal(change.status, 401);
  assert.equal(h.loopx.binding(h.main.id)?.permission, 'workspace_auto');
  const proposal = h.seed();
  const denied = await h.api(`/api/steward/escalations/${proposal.id}/decide`, { decision: 'approve' }, false);
  assert.equal(denied.status, 401);
  assert.equal(h.ledger.escalations.get(proposal.id).status, 'pending');
  assert.equal(h.starts.length, 0);
  assert.equal((await h.decide(proposal.id, 'reject')).status, 200);
});

test('startup reconciles interrupted claims without replaying any operation', async (t) => {
  const h = await harness(t);
  const unknown = h.seed();
  h.store.db.prepare("UPDATE steward_escalation_proposals SET status = 'approved' WHERE id = ?").run(unknown.id);
  const dispatched = h.seed();
  const result = await h.decide(dispatched.id, 'approve');
  assert.equal(result.status, 200);
  h.store.db.prepare("UPDATE steward_escalation_proposals SET status = 'approved', dispatched_task_id = NULL, dispatched_thread_id = NULL WHERE id = ?").run(dispatched.id);
  h.ledger.escalations.reconcileInterrupted();
  const failed = h.ledger.escalations.get(unknown.id);
  assert.equal(failed.status, 'failed');
  assert.equal(failed.errorMessage, 'escalation_dispatch_interrupted');
  const recovered = h.ledger.escalations.get(dispatched.id);
  assert.equal(recovered.status, 'consumed');
  assert.equal(recovered.dispatchedTaskId, result.json.task.id);
  assert.equal(recovered.dispatchedThreadId, result.json.threadId);
  assert.equal(h.starts.length, 1);
  assert.equal((await h.decide(unknown.id, 'approve')).status, 409);
});
