import assert from 'node:assert/strict';
import test from 'node:test';
import { chmodSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { AttachmentStore } from '../src/attachments.js';
import { ClaudeAcpAdapter } from '../src/adapters/claude.js';
import { LarkChannel } from '../src/channels/lark.js';
import { LarkEvents } from '../src/channels/lark-events.js';
import {
  FEISHU_CARD_MAX_BYTES,
  FEISHU_CARD_MAX_COMPONENTS,
  LarkCliRunError,
  LarkInteractiveCardTracker,
  buildApprovalCard,
  buildInputCard,
  cardActionOf,
  classifyLarkCliError,
  clipMarkdownSafe,
  closeOpenFence,
  detectBotEventBusConflict,
  fitsFeishuCardBudget,
  isValidLarkProfile,
  makeCard,
  maskFeishuEmails,
  maskFeishuSecrets,
  mdElement,
  normalizeLarkProfile,
  openFenceAt,
  parseInputTextReply,
  probeLarkAuthStatus,
  readCoreLarkBridgeBotPeers,
  resolveLarkProcess,
  splitMarkdownSafe,
  withLarkProfileArgs,
  type LarkApprovalDecision,
  type LarkInputSubmission,
  type RenderedFeishuCard,
  type TrackedApprovalCard,
  type TrackedInputCard,
} from '../src/lark-foundation/index.js';
import { PushService } from '../src/push.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { Workdirs } from '../src/workdirs.js';

test('cli-runner: profile validation, sanitized child env, and credential-safe error classification', async () => {
  assert.equal(normalizeLarkProfile(undefined), undefined);
  assert.equal(normalizeLarkProfile(null), undefined);
  assert.equal(normalizeLarkProfile('   '), undefined);
  assert.equal(normalizeLarkProfile('  loopx-ops.bot_1 '), 'loopx-ops.bot_1');
  assert.equal(isValidLarkProfile('loopx-workbench'), true);
  assert.equal(isValidLarkProfile('--profile'), false);
  assert.equal(isValidLarkProfile('bad space'), false);
  assert.throws(() => normalizeLarkProfile('--inject'), /invalid_lark_profile/);

  assert.deepEqual(withLarkProfileArgs(['auth', 'status'], undefined), ['auth', 'status']);
  assert.deepEqual(withLarkProfileArgs(['auth', 'status'], 'ops-bot'), ['--profile', 'ops-bot', 'auth', 'status']);
  assert.deepEqual(
    withLarkProfileArgs(['--profile', 'existing', 'auth', 'status'], 'ops-bot'),
    ['--profile', 'existing', 'auth', 'status'],
  );

  const proc = resolveLarkProcess({
    env: {
      PATH: '/usr/bin',
      LOOPX_WORKBENCH_LARK_CLI: '/custom/lark-cli',
      LOOPX_WORKBENCH_TOKEN: 'secret-workbench-token',
      LOOCHAT_TOOLS_KEY: 'secret-loochat-key',
      KEEP_ME: 'yes',
    },
  });
  assert.equal(proc.executable, '/custom/lark-cli');
  assert.equal(proc.env.KEEP_ME, 'yes');
  assert.equal(proc.env.LARKSUITE_CLI_NO_UPDATE_NOTIFIER, '1');
  assert.equal(proc.env.LARKSUITE_CLI_NO_SKILLS_NOTIFIER, '1');
  assert.equal('LOOPX_WORKBENCH_TOKEN' in proc.env, false);
  assert.equal('LOOCHAT_TOOLS_KEY' in proc.env, false);

  assert.equal(classifyLarkCliError(Object.assign(new Error('missing'), { code: 'ENOENT' })), 'cli_missing');
  assert.equal(classifyLarkCliError(Object.assign(new Error('killed'), { killed: true })), 'timeout');
  assert.equal(classifyLarkCliError(new Error('exit 1'), '{"code":230028,"msg":"EMAIL_ADDRESS"}', ''), 'sensitive_rejected');
  assert.equal(classifyLarkCliError(new Error('exit 1'), '', 'code 230099 invalid card content'), 'card_rejected');
  assert.equal(classifyLarkCliError(new Error('exit 1'), '', 'network glitch token=sec_123'), 'cli_failed');

  const safeErr = new LarkCliRunError('sensitive_rejected');
  assert.equal(safeErr.kind, 'sensitive_rejected');
  assert.equal(safeErr.message, 'cli_failed');
});

test('card-kit: blockquote-nested code fences, 28 KB + 200-component budget, and redaction helpers', () => {
  const quotedFence = '> Summary:\n> ```ts\n> const token = "sk-secret12345678901234567890";\n> console.log(1);';
  assert.deepEqual(openFenceAt(quotedFence), { at: 11, mark: '> ```', quoted: true });
  const closed = closeOpenFence(quotedFence);
  assert.equal(openFenceAt(closed), null);
  assert.ok(closed.startsWith(quotedFence));

  // Indented 4-space backticks are an indented code line, not a CommonMark fenced block.
  assert.equal(openFenceAt('    ```not-a-fence'), null);

  const { head, tail } = splitMarkdownSafe(`${quotedFence}\n> more\n> \`\`\`\nAfter quote`, 45);
  assert.equal(openFenceAt(head), null);
  assert.equal(openFenceAt(tail), null);
  assert.equal(openFenceAt(clipMarkdownSafe(quotedFence, 30)), null);

  assert.equal(maskFeishuEmails('Contact ops@company.example or @alice'), 'Contact [email] or @alice');
  assert.ok(!maskFeishuSecrets('Authorization: Bearer sk-abcdefghijklmnopqrstuvwxyz123456').includes('sk-abcdef'));

  const validCard = makeCard('Title', 'done', [mdElement('Hello')]);
  assert.equal(validCard.schema, '2.0');
  assert.equal(fitsFeishuCardBudget(validCard), true);

  const tooManyElements = makeCard(
    'Over component budget',
    'info',
    Array.from({ length: FEISHU_CARD_MAX_COMPONENTS + 5 }, (_, i) => mdElement(`line ${i}`)),
  );
  assert.equal(fitsFeishuCardBudget(tooManyElements), false);

  const tooManyBytes = makeCard('Over byte budget', 'info', [mdElement('x'.repeat(FEISHU_CARD_MAX_BYTES + 100))]);
  assert.equal(fitsFeishuCardBudget(tooManyBytes), false);
});

test('event-bus-guard: detects cross-stack single-App --as bot collisions while allowing --as user consumers', async () => {
  const corePeer = {
    owner: 'core-lark-bridge' as const,
    profile: 'steward-prod',
    appId: 'cli_shared_demo',
    active: true,
  };
  const workbenchBotPeer = {
    owner: 'workbench-feishu-chat' as const,
    profile: 'loopx-workbench',
    appId: 'cli_workbench_only',
    active: true,
  };

  // Same appId across different profile names -> blocked on --as bot!
  assert.deepEqual(
    detectBotEventBusConflict({
      selfOwner: 'workbench-feishu-chat',
      eventKey: 'im.message.receive_v1',
      identity: 'bot',
      profile: 'loopx-workbench',
      appId: 'cli_shared_demo',
      peers: [corePeer],
    }),
    {
      conflictingOwner: 'core-lark-bridge',
      eventKey: 'im.message.receive_v1',
      matchedBy: 'app_id',
      reasonCode: 'shared_bot_app_event_bus',
    },
  );

  // Distinct verified appIds -> allowed even when both active!
  assert.equal(
    detectBotEventBusConflict({
      selfOwner: 'workbench-lark-channel',
      eventKey: 'im.message.receive_v1',
      identity: 'bot',
      profile: 'steward-prod',
      appId: 'cli_distinct_demo',
      peers: [corePeer, workbenchBotPeer],
    }),
    null,
  );

  // Unknown appId falls back to matching explicit profile name.
  assert.deepEqual(
    detectBotEventBusConflict({
      selfOwner: 'workbench-lark-channel',
      eventKey: 'im.message.receive_v1',
      identity: 'bot',
      profile: 'loopx-workbench',
      appId: null,
      peers: [{ owner: 'workbench-feishu-chat', profile: 'loopx-workbench', appId: null, active: true }],
    }),
    {
      conflictingOwner: 'workbench-feishu-chat',
      eventKey: 'im.message.receive_v1',
      matchedBy: 'profile',
      reasonCode: 'shared_bot_app_event_bus',
    },
  );

  // --as user consumers NEVER collide with --as bot even on the exact same appId and profile!
  assert.equal(
    detectBotEventBusConflict({
      selfOwner: 'workbench-lark-channel',
      eventKey: 'task.task.update_user_access_v2',
      identity: 'user',
      profile: 'steward-prod',
      appId: 'cli_shared_demo',
      peers: [corePeer],
    }),
    null,
  );

  // readCoreLarkBridgeBotPeers joins private-conversations + goal connections + apps catalog and accepts URL.
  const peers = await readCoreLarkBridgeBotPeers(new URL('http://127.0.0.1:19999/'), {
    fetchImpl: (async (url: string | URL | Request) => {
      const target = String(url);
      if (target.includes('/api/chat/lark/private-conversations')) {
        return Response.json({
          ok: true,
          connections: [
            { binding_id: 'b1', app_ref: 'steward-app', listener_status: 'listening', enabled: true },
            { binding_id: 'b2', app_ref: 'stopped-app', listener_status: 'stopped', enabled: true },
          ],
        });
      }
      if (target.includes('/api/chat/lark/connections')) {
        return Response.json({
          ok: true,
          connections: [{ connection_id: 'g1', app_ref: 'goal-bot', app_id: 'cli_goal_demo', listener_status: 'retrying' }],
        });
      }
      if (target.includes('/api/chat/lark/apps')) {
        return Response.json({
          ok: true,
          apps: [{ app_ref: 'steward-app', app_id: 'cli_steward_demo' }],
        });
      }
      return new Response('not found', { status: 404 });
    }) as typeof fetch,
  });

  assert.deepEqual(peers, [
    { owner: 'core-lark-bridge', profile: 'steward-app', appId: 'cli_steward_demo', active: true },
    { owner: 'core-lark-bridge', profile: 'goal-bot', appId: 'cli_goal_demo', active: true },
  ]);
});

test('PushService and LarkChannel/LarkEvents honor explicit profile and preflight bot event-bus conflicts', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'lark-foundation-e2e-'));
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
if (stripped[0] === '--help') {
  console.log('im +messages-send --card');
  process.exit(0);
}
if (stripped[0] === 'auth' && stripped[1] === 'status') {
  console.log(JSON.stringify({
    ok: true,
    data: {
      appId: profile === 'shared-with-core' ? 'cli_core_shared' : 'cli_dedicated_push',
      identities: {
        bot: { available: true, verified: true },
        user: { available: true, verified: true, openId: 'ou_demo_owner' },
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
    // 1. probeLarkAuthStatus forwards explicit profile
    const probe = await probeLarkAuthStatus({ executable: binFile, env, profile: 'push-bot', jsonFlag: true });
    assert.equal(probe.botReady, true);
    assert.equal(probe.appId, 'cli_dedicated_push');

    // 2. PushService forwards explicit --profile on auth status + send, and clears cleanly when profile=""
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
    assert.equal(
      readCalls().some((a) => a[0] === '--profile' && a[1] === 'push-bot' && a[2] === 'help' && a[4] === '+messages-send'),
      true,
    );

    const clearedPush = push.putSettings({ profile: '' });
    assert.equal('profile' in clearedPush, false);

    // 3. LarkChannel + LarkEvents with profile 'shared-with-core':
    //    `im.message.receive_v1` (--as bot) is preflight-blocked by Core bridge (`busy-elsewhere`),
    //    while `task.task.update_user_access_v2` (--as user) launches with `--profile shared-with-core`!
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
    // Zero `im.message.receive_v1 --as bot` child processes were ever spawned!
    assert.equal(eventConsumeCalls.some((a) => a.includes('im.message.receive_v1')), false);
    // `--as user` consumer WAS spawned under `--profile shared-with-core`!
    assert.equal(
      eventConsumeCalls.some(
        (a) => a[0] === '--profile' && a[1] === 'shared-with-core' && a.includes('task.task.update_user_access_v2'),
      ),
      true,
    );
  } finally {
    await events.dispose();
    await channel.dispose();
    await push.dispose();
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  }
});

test('interactive-cards: standalone LarkInteractiveCardTracker handles approvals, form omissions, validation retries, and text replies without ThreadManager', async () => {
  const approvalDecisions: Array<{ id: string; decision: LarkApprovalDecision }> = [];
  const inputAnswers: Array<{ id: string; submission: LarkInputSubmission }> = [];
  const updatedCards: Array<{ messageId: string; card: RenderedFeishuCard; token?: string }> = [];
  const staleReplies: string[] = [];
  let rejectNextInput: string | null = '请至少填写环境名称';

  const tracker = new LarkInteractiveCardTracker({
    now: () => 1_700_000_000_000,
    threadUrl: (tid) => `https://loopx.example/#/thread/${tid}`,
    resolveApproval: (id, decision) => {
      approvalDecisions.push({ id, decision });
      return true;
    },
    answerInput: (id, submission) => {
      if (rejectNextInput) {
        const reason = rejectNextInput;
        rejectNextInput = null;
        return { rejectedReason: reason };
      }
      inputAnswers.push({ id, submission });
      return {};
    },
    updateCard: async (messageId, card, token) => {
      updatedCards.push({ messageId, card, token });
    },
    onReplyStale: async ({ replyMessageId }) => {
      staleReplies.push(replyMessageId);
    },
  });

  // 1. Approval card build + 1-click button callback + double-click idempotency
  const options = [
    { optionId: 'allow_once', name: '允许本次', kind: 'allow_once' },
    { optionId: 'reject_once', name: '拒绝', kind: 'reject_once' },
  ];
  const approvalRendered = buildApprovalCard({
    approvalId: 'ap_1',
    threadId: 'th_1',
    threadTitle: '部署生产环境',
    title: '执行发布脚本',
    toolCall: { command: 'deploy --api-key sk-secret12345678901234567890' },
    options,
  });
  assert.equal(approvalRendered.cardJson.includes('sk-secret123456'), false);

  const trackedApproval: TrackedApprovalCard = {
    approvalId: 'ap_1',
    threadId: 'th_1',
    turnId: 'turn_1',
    threadTitle: '部署生产环境',
    title: '执行发布脚本',
    options,
    cardMessageId: 'om_card_ap1',
    sending: Promise.resolve(),
    resolvedLocally: false,
    closed: false,
    at: 1_700_000_000_000,
  };
  tracker.approvals.set('ap_1', trackedApproval);
  tracker.bindCardMessage('om_card_ap1', 'approval', 'ap_1');

  const clickEvent = cardActionOf({
    type: 'card.action.trigger',
    event_id: 'ev_ap_1',
    operator_id: 'ou_owner',
    message_id: 'om_card_ap1',
    chat_id: 'oc_p2p',
    token: 'cb_tok_1',
    action_tag: 'button',
    action_value: JSON.stringify({ a: 'approval', id: 'ap_1', opt: 'allow_once' }),
  })!;
  assert.ok(clickEvent);
  assert.equal(await tracker.settleInteractiveCardAction(clickEvent), true);
  assert.deepEqual(approvalDecisions, [{ id: 'ap_1', decision: { optionId: 'allow_once' } }]);
  assert.equal(trackedApproval.closed, true);
  assert.equal(updatedCards.length, 1);
  assert.equal(updatedCards[0]?.token, 'cb_tok_1');
  assert.equal(tracker.getRecentlyClosed('om_card_ap1')?.kind, 'approval');

  // Second click on same actionId is deduped cleanly
  assert.equal(tracker.hasHandledAction(`${clickEvent.messageId}:${clickEvent.actionId}`), true);

  // 2. Multi-question InputCard with companion custom field:
  //    First form submit omits button `action_value` (Feishu form quirk) and triggers validation error recovery on the SAME card;
  //    Second form submit succeeds and closes the card!
  const questions = [
    {
      id: 'target_env',
      question: '选择发布环境',
      options: [
        { value: 'staging', label: '预发 (Staging)' },
        { value: 'prod', label: '生产 (Prod)' },
      ],
      multiple: false,
      freeText: true,
      customFieldId: 'target_env_custom',
      required: true,
    },
  ];
  const inputRendered = buildInputCard({
    inputId: 'in_1',
    threadId: 'th_1',
    threadTitle: '部署生产环境',
    title: '确认发布参数',
    questions,
  });
  assert.equal(fitsFeishuCardBudget(inputRendered.card), true);

  const trackedInput: TrackedInputCard = {
    inputId: 'in_1',
    threadId: 'th_1',
    turnId: 'turn_1',
    threadTitle: '部署生产环境',
    title: '确认发布参数',
    kind: 'question',
    questions,
    cardMessageId: 'om_card_in1',
    sending: Promise.resolve(),
    resolvedLocally: false,
    closed: false,
    at: 1_700_000_000_000,
  };
  tracker.inputs.set('in_1', trackedInput);
  tracker.bindCardMessage('om_card_in1', 'input', 'in_1');

  const formAttempt1 = cardActionOf({
    type: 'card.action.trigger',
    event_id: 'ev_in_1',
    operator_id: 'ou_owner',
    message_id: 'om_card_in1',
    chat_id: 'oc_p2p',
    token: 'cb_tok_2',
    action_tag: 'button',
    action_value: '{}', // Feishu form omits button value -> recovered via cardIndex!
    form_value: { q_0: 'staging', c_0: '' },
  })!;
  assert.equal(await tracker.settleInteractiveCardAction(formAttempt1), true);
  assert.equal(trackedInput.closed, false, 'validation failure keeps card open for retry');
  assert.ok(updatedCards.at(-1)?.card.cardJson.includes('请至少填写环境名称'));

  const formAttempt2 = cardActionOf({
    type: 'card.action.trigger',
    event_id: 'ev_in_2',
    operator_id: 'ou_owner',
    message_id: 'om_card_in1',
    chat_id: 'oc_p2p',
    token: 'cb_tok_3',
    action_tag: 'button',
    action_value: '{}',
    form_value: { q_0: 'staging', c_0: 'staging-eu-1' },
  })!;
  assert.equal(await tracker.settleInteractiveCardAction(formAttempt2), true);
  assert.equal(trackedInput.closed, true);
  assert.deepEqual(inputAnswers, [
    {
      id: 'in_1',
      submission: {
        answers: {
          target_env_custom: ['staging-eu-1'],
        },
      },
    },
  ]);

  // Quoted text reply selecting option #2 returns only the canonical option key
  const parsedText = parseInputTextReply('2', questions, true);
  assert.deepEqual(parsedText, {
    answers: { target_env: ['prod'] },
    summary: '生产 (Prod)',
  });
  assert.equal(staleReplies.length, 0);
});
