import { test, type TestContext } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { randomUUID } from 'node:crypto';
import type { AgentAdapter, AgentSession, ApprovalRequest, TurnHooks, TurnResult } from '../src/adapters/types.js';
import { AgyAdapter } from '../src/adapters/agy.js';
import { AttachmentStore } from '../src/attachments.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { LoopxService } from '../src/adapters/loopx/service.js';

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

const request: ApprovalRequest = {
  title: 'Run gh pr list', toolCall: { rawInput: { command: 'gh pr list' } },
  options: [{ optionId: 'allow', name: 'Allow', kind: 'allow_once' }, { optionId: 'reject', name: 'Reject', kind: 'reject_once' }],
};

interface Fixture {
  threadId: string;
  manager: ThreadManager;
  store: Store;
  hooks: TurnHooks;
  turnId: string;
  finish: () => Promise<void>;
}

/** One prompted turn against a controllable session, optionally bound to a read-only Goal. */
async function fixture(t: TestContext, bound: boolean): Promise<Fixture> {
  const dir = mkdtempSync(join(tmpdir(), 'loochat-readonly-refusal-'));
  const store = new Store(dir);
  const result = deferred<TurnResult>();
  const started = deferred<TurnHooks>();
  const session: AgentSession = {
    agentSessionId: 'session-1',
    setSessionHooks: () => {},
    prompt: async (_input, hooks) => { started.resolve(hooks); return result.promise; },
    cancel: async () => { result.resolve({ stopReason: 'cancelled' }); },
    close: async () => { result.resolve({ stopReason: 'cancelled' }); },
  };
  const adapter: AgentAdapter = {
    id: 'controlled', label: 'Controlled',
    capabilities: {
      resume: false, approvals: true, permissionModes: ['ask'], effortLevels: [], images: false,
      deleteSession: false, history: false, fork: false, forkAt: false, multiAccount: false, forkInto: false,
    },
    available: async () => true, models: async () => [], commands: async () => [],
    resumeCommand: id => `controlled resume ${id}`, start: async () => session,
  };
  const manager = new ThreadManager(store, new Map([[adapter.id, adapter]]), [dir], new AttachmentStore(dir));
  const loopx = new LoopxService({ dataDir: dir, adapters: new Map([[adapter.id, adapter]]), dirs: manager.dirs });
  loopx.attach(manager);
  manager.loopx = loopx;
  const thread = store.createThread({ id: randomUUID(), agent: adapter.id, cwd: dir, title: 'Read-only goal', permissionMode: 'ask', model: null, effort: null });
  if (bound) {
    loopx.bindings.set(thread.id, {
      goalId: 'goal-1', goalAgentId: 'controlled', managedAgentId: null, goalInstanceId: null,
      workspace: dir, permission: 'read_only', basis: 'workbench', source: 'join',
    });
  }
  t.after(async () => {
    result.resolve({ stopReason: 'cancelled' });
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  });
  const { turnId } = await manager.startTurn(thread.id, { text: 'list the open pull requests' });
  const hooks = await started.promise;
  return {
    threadId: thread.id, manager, store, hooks, turnId,
    finish: async () => {
      result.resolve({ stopReason: 'end_turn' });
      const deadline = Date.now() + 2000;
      while (!store.listEvents(thread.id).some(e => e.turnId === turnId && (e.type === 'turn.done' || e.type === 'turn.error'))) {
        if (Date.now() > deadline) throw new Error('turn did not finish');
        await new Promise(resolve => setTimeout(resolve, 10));
      }
      await new Promise(resolve => setImmediate(resolve));
    },
  };
}

const noticesOf = (f: Fixture) => f.store.listEventsOfType(f.threadId, 'agent.notice').filter(e => e.turnId === f.turnId);

test('a read-only Goal refusal answers with the reject option and leaves a timeline notice', async t => {
  const f = await fixture(t, true);
  const decision = f.hooks.requestApproval(request);
  assert.deepEqual(await decision, { optionId: 'reject' }, 'the Goal policy picks the offered reject_once option');
  const notices = noticesOf(f);
  assert.equal(notices.length, 1, 'the refusal is visible in the turn timeline');
  assert.deepEqual(notices[0].data, {
    text: 'Run gh pr list', readonlyRefusal: true, permission: 'read_only', proactive: true,
  });
  assert.equal(f.store.listEventsOfType(f.threadId, 'approval.request').length, 0, 'a Goal conversation never asks the person');
  await f.finish();
});

test('a thread without a Goal binding still asks the person and never records a refusal notice', async t => {
  const f = await fixture(t, false);
  const decision = f.hooks.requestApproval(request);
  const approvalId = String(f.store.listEventsOfType(f.threadId, 'approval.request').at(-1)!.data.approvalId);
  assert.equal(f.manager.resolveApproval(approvalId, { optionId: 'allow' }), true);
  assert.deepEqual(await decision, { optionId: 'allow' });
  assert.equal(noticesOf(f).length, 0);
  await f.finish();
});

test('over ACP the refused permission settles the turn and reaches the agent as a selected rejection', { timeout: 20000 }, async t => {
  const dir = mkdtempSync(join(tmpdir(), 'loochat-readonly-refusal-acp-'));
  const rpcLog = join(dir, 'agy-rpc.jsonl');
  // The Goal prompt carries the loopx-context block, so the fixture's command branch matches on a suffix.
  const adapters = new Map([['agy', new AgyAdapter([process.execPath, fileURLToPath(new URL('./fixtures/fake-agy.mjs', import.meta.url))],
    { LOOPX_WORKBENCH_AGY_HOME: dir, FAKE_AGY_RPC_LOG: rpcLog })]]);
  const store = new Store(dir);
  const manager = new ThreadManager(store, adapters, [dir], new AttachmentStore(dir));
  const loopx = new LoopxService({ dataDir: dir, adapters, dirs: manager.dirs });
  loopx.attach(manager);
  manager.loopx = loopx;
  // goalThreadMode maps a read-only Goal to an asking thread; agy's own default would auto-allow.
  const thread = await manager.createThread({ agent: 'agy', cwd: dir, permissionMode: 'ask' });
  loopx.bindings.set(thread.id, {
    goalId: 'goal-acp', goalAgentId: 'agy', managedAgentId: null, goalInstanceId: null,
    workspace: dir, permission: 'read_only', basis: 'workbench', source: 'join',
  });
  t.after(async () => {
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  });
  await manager.startTurn(thread.id, { text: 'please run a command' });
  const deadline = Date.now() + 15000;
  while (!store.listEvents(thread.id).some(e => e.type === 'turn.done')) {
    if (Date.now() > deadline) throw new Error('the refused turn never settled');
    await new Promise(resolve => setTimeout(resolve, 20));
  }
  const notices = store.listEventsOfType(thread.id, 'agent.notice');
  assert.equal(notices.length, 1, 'the blocked tool call is named in the timeline');
  assert.equal(notices[0].data.text, 'Run command');
  assert.equal(notices[0].data.readonlyRefusal, true);
  assert.equal(notices[0].data.permission, 'read_only');
  assert.equal(store.listEventsOfType(thread.id, 'approval.request').length, 0);
  const done = store.listEvents(thread.id).find(e => e.type === 'turn.done');
  assert.ok(done, 'the turn settles instead of hanging');
  assert.equal(done?.data.stopReason, 'cancelled', 'the agent ends the refused turn; the notice carries the explanation');
  const answers = readFileSync(rpcLog, 'utf8').trim().split('\n').map(line => JSON.parse(line))
    .filter(record => !record.method && record.id >= 1000 && record.result?.outcome);
  assert.equal(answers.length, 1, 'the permission request is answered exactly once');
  assert.deepEqual(answers[0].result.outcome, { outcome: 'selected', optionId: 'reject' },
    'the wire answer is a selected rejection, not a silent cancel');
});

test('over ACP a full_access Goal in plan mode still receives one selected rejection and the notice states the level', { timeout: 20000 }, async t => {
  const dir = mkdtempSync(join(tmpdir(), 'loochat-readonly-refusal-acp-'));
  const rpcLog = join(dir, 'agy-rpc.jsonl');
  // Plan mode forwards the permission request even at full access (agy wrapApproval only
  // auto-allows outside plan), so the bound Goal refuses exactly as at lower levels.
  const adapters = new Map([['agy', new AgyAdapter([process.execPath, fileURLToPath(new URL('./fixtures/fake-agy.mjs', import.meta.url))],
    { LOOPX_WORKBENCH_AGY_HOME: dir, FAKE_AGY_RPC_LOG: rpcLog })]]);
  const store = new Store(dir);
  const manager = new ThreadManager(store, adapters, [dir], new AttachmentStore(dir));
  const loopx = new LoopxService({ dataDir: dir, adapters, dirs: manager.dirs });
  loopx.attach(manager);
  manager.loopx = loopx;
  const thread = await manager.createThread({ agent: 'agy', cwd: dir, permissionMode: 'full_access', workMode: 'plan' });
  loopx.bindings.set(thread.id, {
    goalId: 'goal-acp-full', goalAgentId: 'agy', managedAgentId: null, goalInstanceId: null,
    workspace: dir, permission: 'full_access', basis: 'workbench', source: 'join',
  });
  t.after(async () => {
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  });
  await manager.startTurn(thread.id, { text: 'please run a command' });
  const deadline = Date.now() + 15000;
  while (!store.listEvents(thread.id).some(e => e.type === 'turn.done')) {
    if (Date.now() > deadline) throw new Error('the refused turn never settled');
    await new Promise(resolve => setTimeout(resolve, 20));
  }
  const notices = store.listEventsOfType(thread.id, 'agent.notice');
  assert.equal(notices.length, 1, 'the refusal is still visible at the highest level');
  assert.equal(notices[0].data.text, 'Run command');
  assert.equal(notices[0].data.readonlyRefusal, true);
  assert.equal(notices[0].data.permission, 'full_access');
  assert.equal(store.listEventsOfType(thread.id, 'approval.request').length, 0);
  const done = store.listEvents(thread.id).find(e => e.type === 'turn.done');
  assert.ok(done, 'the turn settles instead of hanging');
  assert.equal(done?.data.stopReason, 'cancelled', 'the agent ends the refused turn; the notice carries the explanation');
  const answers = readFileSync(rpcLog, 'utf8').trim().split('\n').map(line => JSON.parse(line))
    .filter(record => !record.method && record.id >= 1000 && record.result?.outcome);
  assert.equal(answers.length, 1, 'the permission request is answered exactly once');
  assert.deepEqual(answers[0].result.outcome, { outcome: 'selected', optionId: 'reject' },
    'plan mode does not turn the highest level into an auto-allow');
});
