import assert from 'node:assert/strict';
import { chmodSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

import {
  LarkInteractiveCardTracker,
  LarkEventConsumeSupervisor,
  workbenchBotConsumer,
  type LarkBotEventConflict,
  cardActionOf,
  classifyLarkEventConsumeDiagnostic,
  probeLarkAuthStatus,
} from '@loopx/lark';

import { ClaudeAcpAdapter } from '../src/adapters/claude.js';
import { readCoreLarkBridgeBotPeers } from '../src/adapters/loopx/core-lark-peers.js';
import { AttachmentStore } from '../src/attachments.js';
import { LarkEvents } from '../src/channels/lark-events.js';
import { LarkChannel } from '../src/channels/lark.js';
import { FeishuChat } from '../src/feishu-chat.js';
import { PushService } from '../src/push.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { Workdirs } from '../src/workdirs.js';

function setupCli() {
  const dir = mkdtempSync(join(tmpdir(), 'loopx-lark-wb-e2e-'));
  const logFile = join(dir, 'cli.ndjson');
  const binFile = join(dir, 'fake-lark.mjs');
  writeFileSync(logFile, '');
  writeFileSync(
    binFile,
    `#!/usr/bin/env node
import { appendFileSync } from 'node:fs';
const args = process.argv.slice(2);
appendFileSync(process.env.FAKE_LOG, JSON.stringify(args) + '\\n');
const stripped = args[0] === '--profile' ? args.slice(2) : args;
const profile = args[0] === '--profile' ? args[1] : null;
if (stripped[0] === '--help' || stripped[0] === 'help') {
  console.log('im +messages-send --card');
  process.exit(0);
}
if (stripped[0] === 'auth' && stripped[1] === 'status') {
  const userLoggedIn = profile !== 'bot-only-shared';
  console.log(JSON.stringify({
    ok: true,
    data: {
      app_id:
        profile === 'shared-with-core' || profile === 'bot-only-shared' || profile === 'loopx-workbench'
          ? 'cli_core_shared'
          : 'cli_dedicated_push',
      identities: {
        bot: { available: profile !== 'unconfigured-bot', verified: true },
        user: userLoggedIn
          ? { available: true, verified: true, openId: 'ou_demo_owner' }
          : { available: false, status: 'missing' },
      },
    },
  }));
  process.exit(0);
}
if (stripped[0] === 'im' && stripped[1] === '+messages-send') {
  console.log(JSON.stringify({ ok: true, data: { message_id: 'om_push_1' } }));
  process.exit(0);
}
if (stripped[0] === 'event' && stripped[1] === 'consume') {
  if (stripped.includes('--dry-run')) {
    console.log(JSON.stringify({ ok: true, data: { decision: { status: 'ready', preconditions: [] } } }));
    process.exit(0);
  }
  console.error('ready');
  setInterval(() => {}, 1000);
}
`,
  );
  chmodSync(binFile, 0o755);
  return { dir, binFile, logFile };
}

test('racing aliases share one App listener and the standby resumes after shutdown', async () => {
  const { dir, binFile, logFile } = setupCli();

  // Both profiles finish discovery together. Neither sees a peer, so only
  // the cross-process lease can prevent a second dry-run or live listener.
  const key = 'im.message.receive_v1';
  const retries: Array<() => void> = [];
  const conflicts = new Map<string, LarkBotEventConflict | null>();
  const consumers = (['workbench-feishu-chat', 'workbench-lark-channel'] as const).map((owner, i) =>
    new LarkEventConsumeSupervisor({
      executable: binFile,
      ...workbenchBotConsumer({
        owner, eventKey: key, leaseDir: dir, profile: i ? 'shared-with-core' : 'loopx-workbench',
        env: { ...process.env, FAKE_LOG: logFile },
        prepare: async () => ({ ready: true, appId: 'cli_core_shared' }),
        onConflict: conflict => conflicts.set(owner, conflict),
      }),
      schedule: callback => { retries.push(callback); return () => {}; },
      onEvent: () => {},
    }));
  const live = async () => {
    for (let i = 0; i < 150; i++) {
      const winner = consumers.find(c => c.currentStatus() === 'live');
      if (winner) return winner;
      await new Promise(r => setTimeout(r, 20));
    }
    throw new Error('no live listener');
  };
  try {
    consumers.forEach(c => c.start());
    const winner = await live();
    const standby = consumers.find(c => c !== winner)!;
    assert.equal(standby.currentStatus(), 'busy-elsewhere');
    assert.equal(retries.length, 1);
    assert.equal([...conflicts.values()].filter(Boolean).length, 1);
    assert.equal(readFileSync(logFile, 'utf8').trim().split('\n').length, 2);
    await winner.stop();
    retries[0]();
    assert.equal(await live(), standby);
    assert.deepEqual([...conflicts.values()], [null, null]);
  } finally {
    await Promise.all(consumers.map(c => c.stop()));
    rmSync(dir, { recursive: true, force: true });
  }
});

test('Workbench PushService, FeishuChat, and LarkChannel/LarkEvents consume @loopx/lark with explicit profile and bot-bus preflight', async () => {
  const { dir, binFile, logFile } = setupCli();
  const store = new Store(dir);
  const adapters = new Map([['claude', new ClaudeAcpAdapter([process.execPath, '-e', 'process.exit(0)'])]]);
  const manager = new ThreadManager(store, adapters, new Workdirs([dir], join(dir, 'dirs')), new AttachmentStore(dir));
  const env = { ...process.env, FAKE_LOG: logFile };
  const readCalls = (): string[][] =>
    readFileSync(logFile, 'utf8')
      .split('\n')
      .filter(Boolean)
      .map((line) => JSON.parse(line) as string[]);

  const push = new PushService(store, manager, { executable: binFile, env });
  const channel = new LarkChannel(
    store,
    {
      directory: () => dir,
      router: { receiveSignals: async () => {}, status: () => ({ threadId: null }) } as any,
      manager: { broadcastTodo: () => {}, queuedRouterSignal: () => false } as any,
    },
    { executable: binFile, env },
  );
  const events = new LarkEvents(channel, {
    executable: binFile,
    env,
    botPeers: async () => [{ owner: 'core-lark-bridge', profile: 'core-steward', appId: 'cli_core_shared', active: true }],
  });

  try {
    const probe = await probeLarkAuthStatus({ executable: binFile, env, profile: 'push-bot', jsonFlag: true });
    assert.equal(probe.botReady, true);
    assert.equal(probe.appId, 'cli_dedicated_push');

    push.putSettings({ enabled: true, recipient: 'ou_demo_owner', profile: 'push-bot' });
    await push.test();
    for (let i = 0; i < 40; i++) {
      const st = await push.status();
      if (st.records[0]?.result === 'sent') break;
      await new Promise((r) => setTimeout(r, 25));
    }
    const pushSendCalls = readCalls().filter((a) => a[2] === 'im' && a[3] === '+messages-send');
    assert.equal(pushSendCalls.length, 1);
    assert.deepEqual(pushSendCalls[0]?.slice(0, 2), ['--profile', 'push-bot']);

    const clearedPush = push.putSettings({ profile: '' });
    assert.equal('profile' in clearedPush, false);
    assert.equal(clearedPush.recipient, '');
    const pushStatus = await push.status();
    assert.equal('appId' in (pushStatus as Record<string, unknown>), false);

    const feishu = new FeishuChat(store, manager, {
      executable: binFile,
      env,
      botPeers: async () => [{ owner: 'core-lark-bridge', profile: 'core-steward', appId: 'cli_core_shared', active: true }],
    });
    try {
      const preEnable = await feishu.status();
      assert.equal('appId' in (preEnable as Record<string, unknown>), false);
      assert.deepEqual(preEnable.botConflict, {
        conflictingOwner: 'core-lark-bridge',
        eventKey: 'im.message.receive_v1',
        matchedBy: 'app_id',
        reasonCode: 'shared_bot_app_event_bus',
      });
      assert.deepEqual(await feishu.activeBotPeers(), []);
    } finally {
      await feishu.dispose();
    }

    channel.save({
      enabled: true,
      profile: 'shared-with-core',
      people: [],
      chats: [],
      intervalMin: 30,
      events: ['im.message.receive_v1', 'task.task.update_user_access_v2'],
      workHours: { start: 9, end: 21, timeZone: 'UTC' },
    });
    events.start();

    let status = await channel.status();
    for (let i = 0; i < 60; i++) {
      status = await channel.status();
      const calls = readCalls();
      const hasUserLive = calls.some(
        (a) =>
          a[0] === '--profile'
          && a[1] === 'shared-with-core'
          && a.includes('task.task.update_user_access_v2')
          && a.includes('user')
          && !a.includes('--dry-run'),
      );
      if (status.botConflict && hasUserLive) break;
      await new Promise((r) => setTimeout(r, 30));
    }

    assert.equal(status.realtime, 'busy-elsewhere');
    assert.deepEqual(status.botConflict, {
      conflictingOwner: 'core-lark-bridge',
      eventKey: 'im.message.receive_v1',
      matchedBy: 'app_id',
      reasonCode: 'shared_bot_app_event_bus',
    });

    const eventConsumeCalls = readCalls().filter((a) => a.includes('consume'));
    assert.equal(eventConsumeCalls.some((a) => a.includes('im.message.receive_v1')), false);
    assert.equal(
      eventConsumeCalls.some(
        (a) => a[0] === '--profile' && a[1] === 'shared-with-core' && a.includes('task.task.update_user_access_v2'),
      ),
      true,
    );

    channel.save({ ...channel.settings(), enabled: false, profile: 'reader' });
    assert.equal(channel.currentAppId(), null);
    const afterSwitch = await channel.status();
    assert.equal(afterSwitch.profile, 'reader');
    assert.equal(afterSwitch.botConflict, null);
    assert.equal(channel.currentAppId(), 'cli_dedicated_push');
  } finally {
    await events.dispose();
    await channel.dispose();
    await push.dispose();
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  }
});

test('@loopx/lark boundary purity, Core peer adapter fallback, and durable card action idempotency', async () => {
  const testDir = dirname(fileURLToPath(import.meta.url));
  const pkgSrcDir = join(testDir, '..', '..', '..', '..', '..', 'packages', 'loopx-lark', 'src');
  const pkgFiles = readdirSync(pkgSrcDir).filter((f) => f.endsWith('.ts')).sort();
  assert.ok(pkgFiles.length >= 10);
  for (const name of pkgFiles) {
    const src = readFileSync(join(pkgSrcDir, name), 'utf8');
    assert.equal(/\/api\/chat\/lark/.test(src), false, `${name} must not hardcode Core HTTP routes`);
    assert.equal(/readCoreLarkBridgeBotPeers/.test(src), false, `${name} must not embed Core loopback peer adapter`);
    assert.equal(/apps\/workbench/.test(src), false, `${name} must not couple to Workbench daemon internals`);
  }

  // Missing core endpoint degrades cleanly to an empty peer list without throwing
  assert.deepEqual(await readCoreLarkBridgeBotPeers(null), []);

  assert.equal(classifyLarkEventConsumeDiagnostic('Error: another event bus is already connected'), 'busy-elsewhere');
  assert.equal(classifyLarkEventConsumeDiagnostic('event_consume: ready', { preflight: false }), 'ready');
  assert.equal(classifyLarkEventConsumeDiagnostic('event_consume: ready', { preflight: true }), null);

  let persistedActions: Record<string, number> = {
    'om_expired_card:deadbeef': 1_700_000_000_000 - 48 * 60 * 60_000,
  };
  const resolvedApprovals: string[] = [];
  const makeTracker = (nowMs: number) =>
    new LarkInteractiveCardTracker({
      now: () => nowMs,
      handledActionTtlMs: 24 * 60 * 60_000,
      handledActionStore: {
        load: () => persistedActions,
        save: (entries) => {
          persistedActions = { ...entries };
        },
      },
      resolveApproval: (id) => {
        resolvedApprovals.push(id);
        return true;
      },
      findLiveApproval: (id) => ({
        approvalId: id,
        threadId: 'th_persist',
        threadTitle: '持久化测试',
        title: '重启后幂等',
        options: [{ optionId: 'allow_once', name: '允许本次', kind: 'allow_once' }],
      }),
      answerInput: () => true,
      updateCard: async () => {},
    });

  const beforeRestart = makeTracker(1_700_000_000_000);
  assert.equal(beforeRestart.hasHandledAction('om_expired_card:deadbeef'), false);

  const click = cardActionOf({
    type: 'card.action.trigger',
    event_id: 'ev_persist_1',
    operator_id: 'ou_owner',
    message_id: 'om_card_persist_1',
    chat_id: 'oc_p2p',
    token: 'cb_tok_persist',
    action_tag: 'button',
    action_value: JSON.stringify({ a: 'approval', id: 'ap_persist_1', opt: 'allow_once' }),
  })!;
  assert.equal(await beforeRestart.settleInteractiveCardAction(click), true);
  assert.deepEqual(resolvedApprovals, ['ap_persist_1']);
  beforeRestart.clear();

  const afterRestart = makeTracker(1_700_000_030_000);
  assert.equal(afterRestart.hasHandledAction(`${click.messageId}:${click.actionId}`), true);
  assert.equal(await afterRestart.settleInteractiveCardAction(click), true);
  assert.deepEqual(resolvedApprovals, ['ap_persist_1']);
});

test('bound interactive cards refuse mismatched callbacks before live approval recovery', async () => {
  const effects: string[] = [];
  const tracker = new LarkInteractiveCardTracker({
    findLiveApproval: id => ({
      approvalId: id, threadId: 'th', threadTitle: 'Thread', title: 'Request',
      options: ['allow', 'b', 'c', 'd', 'e', 'f', 'hidden'].map(optionId => ({ optionId, name: optionId, kind: 'allow_once' })),
    }),
    resolveApproval: id => { effects.push(id); return true; },
    answerInput: () => assert.fail('unexpected input'),
    updateCard: async id => { effects.push(id); },
    handledActionStore: { save: () => effects.push('saved') },
  });
  tracker.bindCardMessage('om_input', 'input', 'a');
  tracker.bindCardMessage('om_other', 'approval', 'b');
  tracker.recordRecentlyClosed('om_done', 'approval', 'th', 'done');
  const submit = (message_id: string, opt = 'allow') => tracker.settleInteractiveCardAction(cardActionOf({
    type: 'card.action.trigger', operator_id: 'ou_owner', message_id,
    action_value: { a: 'approval', id: 'a', opt },
  })!);
  for (const message of ['om_input', 'om_other', 'om_done']) assert.equal(await submit(message), true);
  await submit('om_recovered', 'removed-option');
  await submit('om_recovered', 'hidden');
  await submit('om_recovered', '__cancel__');
  assert.deepEqual(effects, []);
  await submit('om_recovered');
  await submit('om_recovered');
  assert.deepEqual(effects, ['saved', 'a', 'om_recovered']);
});

test('unrelated input callbacks cannot consume a question or redirect its custom field', async () => {
  const answers: unknown[] = [];
  const tracker = new LarkInteractiveCardTracker({
    resolveApproval: () => assert.fail('unexpected approval'),
    answerInput: (_, answer) => { answers.push(answer); return true; },
    updateCard: async () => {},
  });
  tracker.inputs.set('i', {
    inputId: 'i', threadId: 'th', threadTitle: 'Thread', turnId: 'turn', title: 'Request', kind: 'question',
    questions: [{ id: 'q', question: 'Which?', options: [{ label: 'One', value: '1' }], customFieldId: 'other' }],
    cardMessageId: 'om_question', sending: Promise.resolve(), resolvedLocally: false, closed: false, at: 0,
  });
  tracker.bindCardMessage('om_question', 'input', 'i');
  const submit = (action_value: object, message_id = 'om_question') => tracker.settleInteractiveCardAction(cardActionOf({
    type: 'card.action.trigger', operator_id: 'ou_owner', message_id, action_value, form_value: { custom_text: 'Two' },
  })!);
  await submit({ id: 'other-input' });
  await submit({ a: 'input_cancel', id: 'i' }, 'om_other');
  await submit({ a: 'input_opt', id: 'i', q: 'gone', v: '1' });
  await submit({ a: 'input_opt', id: 'i', q: 'q', v: 'gone' });
  await submit({ a: 'input_custom', id: 'i', q: 'q', cf: 'gone' });
  assert.deepEqual(answers, []);
  await submit({});
  assert.deepEqual(answers, [{ answers: { other: ['Two'] } }]);
});

test('a click racing the send acknowledgement waits for both the binding and current permission', async () => {
  for (const outcome of ['sent', 'wrong-message', 'revoked', 'failed']) {
    const effects: string[] = [];
    const tracker = new LarkInteractiveCardTracker({
      resolveApproval: id => { effects.push(id); return true; },
      answerInput: () => assert.fail('unexpected input'),
      updateCard: async id => { effects.push(id); },
    });
    const delivery = Promise.withResolvers<void>();
    tracker.approvals.set('a', {
      approvalId: 'a', threadId: 'th', threadTitle: 'Thread', turnId: 'turn', title: 'Request',
      options: [], cardMessageId: null, sending: delivery.promise, closed: false, resolvedLocally: false, at: 0,
    });
    const action = cardActionOf({
      type: 'card.action.trigger', operator_id: 'ou_owner', message_id: 'om_pending',
      action_value: { a: 'approval', id: 'a', opt: '__cancel__' },
    })!;
    let allowed = true;
    const result = tracker.settleInteractiveCardAction(action, () => allowed);
    assert.deepEqual(effects, []);
    allowed = outcome !== 'revoked';
    if (outcome !== 'failed') {
      const id = outcome === 'wrong-message' ? 'om_elsewhere' : 'om_pending';
      tracker.approvals.get('a')!.cardMessageId = id;
      tracker.bindCardMessage(id, 'approval', 'a');
    }
    delivery.resolve();
    assert.equal(await result, true);
    assert.deepEqual(effects, outcome === 'sent' ? ['a', 'om_pending'] : [], outcome);
  }
});
