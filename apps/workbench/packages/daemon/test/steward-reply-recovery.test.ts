import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import type { StoredEvent } from '../src/events.js';
import { Store } from '../src/store.js';
import {
  StewardReplyRecoveryService,
  type StewardReplyRecoveryDeps,
} from '../src/steward-reply-recovery.js';

function createTempStore(): { store: Store; cleanup: () => void } {
  const dir = mkdtempSync(join(tmpdir(), 'steward-reply-recovery-'));
  const store = new Store(join(dir, 'hub.db'));
  return {
    store,
    cleanup: () => {
      store.close();
      rmSync(dir, { recursive: true, force: true });
    },
  };
}

function createFakeManager(opts: {
  syncHandler?: (threadId: string) => Promise<{ added: number; terminalActivity: boolean }>;
  startTurnHandler?: (
    threadId: string,
    input: { text: string; displayText?: string; queue?: boolean },
  ) => Promise<{ turnId: string } | { queued: true; id: string }>;
} = {}) {
  const listeners = new Set<(ev: StoredEvent) => void>();
  const startedTurns: Array<{ threadId: string; text: string; displayText?: string; queue?: boolean }> = [];
  const syncCalls: string[] = [];
  let seq = 1;

  const manager: StewardReplyRecoveryDeps['manager'] = {
    async syncThread(threadId: string) {
      syncCalls.push(threadId);
      if (opts.syncHandler) return opts.syncHandler(threadId);
      return { added: 0, terminalActivity: false };
    },
    async startTurn(threadId: string, input: { text?: string; displayText?: string; queue?: boolean }) {
      const text = input.text ?? '';
      startedTurns.push({ threadId, text, displayText: input.displayText, queue: input.queue });
      if (opts.startTurnHandler) {
        return opts.startTurnHandler(threadId, { text, displayText: input.displayText, queue: input.queue });
      }
      return { turnId: `rec-turn-${seq++}` };
    },
    subscribe(listener: (ev: StoredEvent) => void) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
  };

  const emit = (ev: StoredEvent) => {
    for (const fn of listeners) fn(ev);
  };

  return { manager, startedTurns, syncCalls, emit };
}

function seedInterruptedHumanThread(
  store: Store,
  opts: {
    threadId: string;
    turnId: string;
    userText: string;
    agentSessionId?: string | null;
    withToolCall?: boolean;
    feishuMessageId?: string | null;
  },
) {
  store.createThread({
    id: opts.threadId,
    agent: 'codex',
    cwd: '/tmp/workspace',
    title: 'Human query thread',
    permissionMode: 'default',
    model: null,
    effort: null,
  });
  store.updateThread(opts.threadId, {
    agentSessionId: opts.agentSessionId ?? null,
    status: 'error',
  });
  store.appendEvent(opts.threadId, opts.turnId, 'turn.started', {
    text: opts.userText,
    displayText: opts.userText,
  });
  if (opts.withToolCall) {
    store.appendEvent(opts.threadId, opts.turnId, 'tool.start', {
      id: 'tool-1',
      name: 'run_command',
      kind: 'command',
    });
  }
  store.appendEvent(opts.threadId, opts.turnId, 'turn.error', {
    message: 'The hub restarted while this turn was running.',
    code: 'interrupted',
  });
  if (opts.feishuMessageId) {
    store.feishuLink(opts.feishuMessageId, 'oc_chat_1', opts.threadId);
  }
}

test('Stage 1 adopts completed upstream answer with zero re-execution and delivers to Feishu', async () => {
  const { store, cleanup } = createTempStore();
  try {
    seedInterruptedHumanThread(store, {
      threadId: 'th-adopt',
      turnId: 'turn-orig-1',
      userText: 'Explain the benchmark delta between KeepRaw and TrajOpt',
      agentSessionId: 'upstream-sess-1',
      feishuMessageId: 'om_feishu_orig_1',
    });

    const delivered: Array<{ threadId: string; messageId: string; key: string; answer: string }> = [];
    const { manager, startedTurns, syncCalls } = createFakeManager({
      async syncHandler(threadId) {
        // Simulate upstream already finished answering during restart window.
        store.appendEvent(threadId, 'turn-upstream-adopted', 'turn.started', {
          text: 'Explain the benchmark delta between KeepRaw and TrajOpt',
          fromTerminal: true,
        });
        store.appendEvent(threadId, 'turn-upstream-adopted', 'message.delta', {
          text: 'High-watermark gating removes the short-horizon Memory Tax completely.',
        });
        store.appendEvent(threadId, 'turn-upstream-adopted', 'turn.done', {
          stopReason: 'end_turn',
          fromTerminal: true,
        });
        return { added: 1, terminalActivity: true };
      },
    });

    const svc = new StewardReplyRecoveryService({
      store,
      manager,
      feishuBridge: {
        bindRecoveredTurn() {},
        async deliverRecoveredAnswer(threadId, messageId, key, answer) {
          delivered.push({ threadId, messageId, key, answer });
        },
      },
    });

    const queued = svc.enqueueInterrupted([{ threadId: 'th-adopt', turnId: 'turn-orig-1' }]);
    assert.equal(queued.length, 1);
    assert.equal(queued[0]!.feishuTargetMessageId, 'om_feishu_orig_1');

    const summaries = await svc.reconcilePending();
    assert.equal(summaries.length, 1);
    assert.equal(summaries[0]!.strategy, 'adopted_upstream');
    assert.equal(summaries[0]!.status, 'recovered');
    assert.equal(syncCalls.length, 1);
    assert.equal(startedTurns.length, 0, 'Must NOT replay when upstream answer was already completed');
    assert.equal(delivered.length, 1);
    assert.equal(delivered[0]!.messageId, 'om_feishu_orig_1');
    assert.equal(delivered[0]!.key, 'recover:turn-orig-1');
    assert.match(delivered[0]!.answer, /High-watermark gating/);

    const saved = svc.get('turn-orig-1');
    assert.equal(saved?.status, 'recovered');
    assert.equal(saved?.strategy, 'adopted_upstream');
    assert.equal(saved?.recoveryTurnId, 'turn-upstream-adopted');
    svc.dispose();
  } finally {
    cleanup();
  }
});

test('Stage 2 safely replays zero-tool interrupted query and binds Feishu reply on completion', async () => {
  const { store, cleanup } = createTempStore();
  try {
    seedInterruptedHumanThread(store, {
      threadId: 'th-replay',
      turnId: 'turn-orig-2',
      userText: 'Summarize the open VerifyTree PR queue',
      withToolCall: false,
      feishuMessageId: 'om_feishu_orig_2',
    });

    const feishuBound: Array<{ turnId: string; messageId: string }> = [];
    const { manager, startedTurns, emit } = createFakeManager();
    const svc = new StewardReplyRecoveryService({
      store,
      manager,
      feishuBridge: {
        bindRecoveredTurn(turnId, messageId) {
          feishuBound.push({ turnId, messageId });
        },
        async deliverRecoveredAnswer() {},
      },
    });

    svc.enqueueInterrupted([{ threadId: 'th-replay', turnId: 'turn-orig-2' }]);
    const summaries = await svc.reconcilePending();
    assert.equal(summaries.length, 1);
    assert.equal(summaries[0]!.strategy, 'safe_replay');
    assert.equal(summaries[0]!.status, 'dispatched');
    assert.equal(startedTurns.length, 1);
    assert.match(startedTurns[0]!.text, /recovery_strategy: safe_replay/);
    assert.match(startedTurns[0]!.text, /Summarize the open VerifyTree PR queue/);
    assert.equal(feishuBound.length, 1);
    assert.equal(feishuBound[0]!.messageId, 'om_feishu_orig_2');

    // Recovery turn completes -> transitions durably to recovered.
    const recTurnId = summaries[0]!.recoveryTurnId!;
    emit({
      seq: 99,
      threadId: 'th-replay',
      turnId: recTurnId,
      type: 'turn.done',
      data: { stopReason: 'end_turn' },
      ts: new Date().toISOString(),
    });
    const saved = svc.get('turn-orig-2');
    assert.equal(saved?.status, 'recovered');
    assert.equal(saved?.attemptCount, 1);
    assert.ok(saved?.resolvedAt);
    svc.dispose();
  } finally {
    cleanup();
  }
});

test('Stage 3 uses readonly_reconcile (never blind write replay) when tool calls already executed', async () => {
  const { store, cleanup } = createTempStore();
  try {
    seedInterruptedHumanThread(store, {
      threadId: 'th-reconcile',
      turnId: 'turn-orig-3',
      userText: 'Merge PR #10253 and upgrade local runtime',
      withToolCall: true,
    });

    const { manager, startedTurns } = createFakeManager();
    const svc = new StewardReplyRecoveryService({ store, manager });

    svc.enqueueInterrupted([{ threadId: 'th-reconcile', turnId: 'turn-orig-3' }]);
    const summaries = await svc.reconcilePending();
    assert.equal(summaries.length, 1);
    assert.equal(summaries[0]!.strategy, 'readonly_reconcile');
    assert.equal(summaries[0]!.status, 'dispatched');
    assert.equal(startedTurns.length, 1);
    assert.match(startedTurns[0]!.text, /recovery_strategy: readonly_reconcile/);
    assert.match(startedTurns[0]!.text, /严禁盲目重复执行/);
    assert.match(startedTurns[0]!.text, /Merge PR #10253 and upgrade local runtime/);
    svc.dispose();
  } finally {
    cleanup();
  }
});

test('Suppresses recovery when human already sent a follow-up and bounds chained restarts at maxAttempts', async () => {
  const { store, cleanup } = createTempStore();
  try {
    // 1. Thread where human already sent a follow-up turn before reconcilePending runs.
    seedInterruptedHumanThread(store, {
      threadId: 'th-superseded',
      turnId: 'turn-orig-4',
      userText: 'Old interrupted query',
    });
    store.appendEvent('th-superseded', 'turn-user-followup', 'turn.started', {
      text: 'Never mind, do this instead',
      displayText: 'Never mind, do this instead',
    });

    // 2. Thread that suffers chained crashes during recovery -> bounded at maxAttempts=2, zero recursive rows.
    seedInterruptedHumanThread(store, {
      threadId: 'th-chained',
      turnId: 'turn-orig-5',
      userText: 'Analyze roadmap milestones',
    });

    const { manager, startedTurns } = createFakeManager({
      async startTurnHandler(threadId, input) {
        const id = `rec-chain-${startedTurns.length}`;
        store.appendEvent(threadId, id, 'turn.started', { text: input.text, displayText: input.displayText });
        return { turnId: id };
      },
    });

    const svc = new StewardReplyRecoveryService({
      store,
      manager,
      maxAttempts: 2,
      isWorkerChildThread: (tid) => tid === 'th-worker-child',
    });

    // Worker child thread is skipped cleanly.
    seedInterruptedHumanThread(store, {
      threadId: 'th-worker-child',
      turnId: 'turn-worker-1',
      userText: 'Child worker task',
    });

    svc.enqueueInterrupted([
      { threadId: 'th-superseded', turnId: 'turn-orig-4' },
      { threadId: 'th-chained', turnId: 'turn-orig-5' },
      { threadId: 'th-worker-child', turnId: 'turn-worker-1' },
    ]);
    assert.equal(svc.get('turn-worker-1'), null, 'Worker child threads must stay owned by supervision');

    const firstPass = await svc.reconcilePending();
    assert.equal(svc.get('turn-orig-4')?.status, 'suppressed');
    assert.equal(svc.get('turn-orig-4')?.strategy, 'superseded_by_user');
    const rec1 = firstPass.find((s) => s.originTurnId === 'turn-orig-5');
    assert.equal(rec1?.status, 'dispatched');
    assert.ok(rec1?.recoveryTurnId);

    // Simulate a second daemon crash interrupting recovery turn #1.
    store.appendEvent('th-chained', rec1!.recoveryTurnId!, 'turn.error', {
      message: 'The hub restarted while this turn was running.',
      code: 'interrupted',
    });
    svc.enqueueInterrupted([{ threadId: 'th-chained', turnId: rec1!.recoveryTurnId! }]);
    assert.equal(svc.get(rec1!.recoveryTurnId!), null, 'Chained interruption must NOT spawn a recursive row');
    assert.equal(svc.get('turn-orig-5')?.status, 'pending');

    // Attempt #2 dispatches cleanly.
    const secondPass = await svc.reconcilePending();
    const rec2 = secondPass.find((s) => s.originTurnId === 'turn-orig-5');
    assert.equal(rec2?.status, 'dispatched');
    assert.equal(svc.get('turn-orig-5')?.attemptCount, 2);

    // Simulate a third crash interrupting recovery turn #2 -> hits maxAttempts=2 -> exhausted.
    store.appendEvent('th-chained', rec2!.recoveryTurnId!, 'turn.error', {
      message: 'The hub restarted while this turn was running.',
      code: 'interrupted',
    });
    svc.enqueueInterrupted([{ threadId: 'th-chained', turnId: rec2!.recoveryTurnId! }]);
    assert.equal(svc.get('turn-orig-5')?.status, 'exhausted');
    assert.equal(svc.get('turn-orig-5')?.strategy, 'exhausted');
    assert.equal((await svc.reconcilePending()).length, 0);
    svc.dispose();
  } finally {
    cleanup();
  }
});
