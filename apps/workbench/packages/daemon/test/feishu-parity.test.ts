import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import {
  FeishuParityLedger,
  formatGoalAwareThreadTitle,
  formatGoalContextNote,
  goalContextOf,
  resolveMirrorTarget,
  summarizeWebInputResolution,
  type SettledInteractionRecord,
} from '../src/feishu-parity.js';
import { Store } from '../src/store.js';

function tempStore(): { store: Store; cleanup: () => void } {
  const dir = mkdtempSync(join(tmpdir(), 'loopx-feishu-parity-'));
  const store = new Store(dir);
  return {
    store,
    cleanup: () => {
      store.close();
      rmSync(dir, { recursive: true, force: true });
    },
  };
}

function settled(kind: 'approval' | 'input', id: string, cardMessageId: string): SettledInteractionRecord {
  return {
    kind,
    id,
    threadId: 'th_goal',
    cardMessageId,
    source: 'web',
    outcome: 'web',
    label: '已在网页端处理',
    settledAt: 100,
  };
}

test('parity ledger deduplicates redelivered actions and refuses every later action on a settled interaction', () => {
  const { store, cleanup } = tempStore();
  try {
    const ledger = new FeishuParityLedger(store);
    const action = {
      kind: 'approval' as const,
      targetId: 'ap_1',
      messageId: 'om_card1',
      actionId: 'act_allow',
      eventId: 'evt_1',
    };
    assert.deepEqual(ledger.checkCardAction(action), { status: 'proceed' });
    ledger.markActionHandled(action, 101);
    const duplicate = ledger.checkCardAction({ ...action, eventId: 'evt_redelivery' });
    assert.equal(duplicate.status, 'duplicate_action');

    ledger.markSettled(settled('approval', 'ap_1', 'om_card1'));
    const laterChoice = ledger.checkCardAction({ ...action, actionId: 'act_deny', eventId: 'evt_2' });
    assert.equal(laterChoice.status, 'already_settled');
    if (laterChoice.status === 'already_settled') {
      assert.equal(laterChoice.record.outcome, 'web');
    }
    assert.equal(ledger.getSettledById('approval', 'ap_1')?.threadId, 'th_goal');
    assert.equal(ledger.getSettledByCard('om_card1')?.id, 'ap_1');

    const inputAction = {
      kind: 'input' as const,
      targetId: 'in_1',
      messageId: 'om_card2',
      actionId: 'act_submit',
    };
    ledger.markSettled(settled('input', 'in_1', ''));
    assert.equal(ledger.checkCardAction(inputAction).status, 'already_settled');
    ledger.attachCardMessage('input', 'in_1', 'om_card2');
    assert.equal(ledger.getSettledByCard('om_card2')?.kind, 'input');
  } finally {
    cleanup();
  }
});

test('mirror keys are claimed once and persisted only after successful delivery, including across ledgers', () => {
  const { store, cleanup } = tempStore();
  try {
    const first = new FeishuParityLedger(store, 500);
    const key = FeishuParityLedger.mirrorKey('th_1', 'turn_1', 7);
    assert.equal(key, 'th_1:turn:turn_1');
    assert.equal(first.beginMirror(key), true);
    assert.equal(first.beginMirror(key), false, 'an in-flight mirror is not sent twice');
    first.finishMirror(key, true);
    assert.equal(first.hasMirrored(key), true);

    const restarted = new FeishuParityLedger(store);
    assert.equal(restarted.beginMirror(key), false, 'restart replay sees the persisted key');

    const failed = FeishuParityLedger.mirrorKey('th_1', 'turn_2', 8);
    assert.equal(restarted.beginMirror(failed), true);
    restarted.finishMirror(failed, false);
    assert.equal(restarted.hasMirrored(failed), false, 'a failed send remains retryable');

    const seqKey = FeishuParityLedger.mirrorKey('th_1', null, 9);
    assert.equal(seqKey, 'th_1:seq:9');
  } finally {
    cleanup();
  }
});

test('web input resolution summaries preserve selected labels, custom answers, cancellation and turn end', () => {
  const questions = [
    {
      id: 'q1',
      question: '选哪端',
      options: [{ value: 'desktop', label: '桌面端' }, { value: 'mobile', label: '移动端' }],
    },
    { id: 'q2', question: '补充', options: [], customFieldId: 'q2_custom' },
  ] as any;
  assert.deepEqual(
    summarizeWebInputResolution({ answer: { answers: { q1: ['mobile'], q2_custom: ['录屏'] } } }, questions),
    { outcome: 'web', answerSummary: '1. 移动端；2. 录屏' },
  );
  assert.deepEqual(
    summarizeWebInputResolution({ answer: { cancelled: true } }, questions),
    { outcome: 'web', answerSummary: '已取消' },
  );
  assert.deepEqual(
    summarizeWebInputResolution({ reason: 'ended', answer: { cancelled: true } }, questions),
    { outcome: 'ended' },
  );
});

test('mirror target resolution distinguishes DM echoWeb from opted-in topic routing and quiet turns', () => {
  assert.equal(resolveMirrorTarget({
    quiet: false, echoWeb: false, lastLinkedMessageId: 'om_last', enrolledTopicRootMessageId: null,
  }), null);
  assert.deepEqual(resolveMirrorTarget({
    quiet: false, echoWeb: true, lastLinkedMessageId: 'om_last', enrolledTopicRootMessageId: null,
  }), { targetMessageId: 'om_last', replyInThread: false, isTopicMirror: false });
  assert.equal(resolveMirrorTarget({
    quiet: true, echoWeb: true, lastLinkedMessageId: 'om_last', enrolledTopicRootMessageId: null,
  }), null);
  assert.deepEqual(resolveMirrorTarget({
    quiet: false, echoWeb: false, lastLinkedMessageId: 'om_topic_last', enrolledTopicRootMessageId: 'om_root',
  }), { targetMessageId: 'om_topic_last', replyInThread: true, isTopicMirror: true });
  assert.deepEqual(resolveMirrorTarget({
    quiet: false, echoWeb: false, lastLinkedMessageId: null, enrolledTopicRootMessageId: 'om_root',
  }), { targetMessageId: 'om_root', replyInThread: true, isTopicMirror: true });
  assert.equal(resolveMirrorTarget({
    quiet: true, echoWeb: false, lastLinkedMessageId: 'om_topic_last', enrolledTopicRootMessageId: 'om_root',
  }), null, 'quiet web turns never mirror into a topic');
  assert.deepEqual(resolveMirrorTarget({
    quiet: true, echoWeb: false, boundMessageId: 'om_feishu_bound', lastLinkedMessageId: 'om_last',
    enrolledTopicRootMessageId: 'om_root',
  }), { targetMessageId: 'om_feishu_bound', replyInThread: true, isTopicMirror: true }, 'Feishu-originated turns still answer their own bound message');
  assert.deepEqual(resolveMirrorTarget({
    quiet: false, echoWeb: false, boundMessageId: 'om_bound', lastLinkedMessageId: 'om_last',
    enrolledTopicRootMessageId: undefined as unknown as null,
  }), { targetMessageId: 'om_bound', replyInThread: false, isTopicMirror: false });
});

test('Goal-aware titles retain ordinary titles and add concise Goal context from supported metadata', () => {
  assert.equal(formatGoalAwareThreadTitle({ title: '普通会话' }), '普通会话');
  const goalThread = {
    title: '实现同步',
    loopx: { goalId: 'goal_1', goalTitle: '统一消息闭环' },
  };
  const titled = formatGoalAwareThreadTitle(goalThread);
  assert.match(titled, /^\[Goal\]/);
  assert.match(titled, /统一消息闭环/);
  assert.match(titled, /实现同步/);
  assert.equal(formatGoalAwareThreadTitle(goalThread), titled, 'already formatted titles are stable');
  assert.match(formatGoalContextNote(goalThread)!, /goal_1/);

  assert.equal(goalContextOf({ title: 'x', loopx: { goalId: 'gone', goalMissing: true }, loopxInfo: { goalId: 'goal_2', goalTitle: 'Goal Two' } })?.goalId, 'goal_2');
  assert.equal(goalContextOf({ title: 'x', loopxInfo: { goalId: 'goal_3', missing: true } }), null);
  assert.equal(formatGoalAwareThreadTitle({ title: 'x', metadata: { goalId: 'goal_4' } }), '[Goal] x');
});
