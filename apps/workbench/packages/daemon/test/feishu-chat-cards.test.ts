import test from 'node:test';
import assert from 'node:assert/strict';
import {
  FEISHU_CARD_MAX_BYTES,
  FEISHU_CARD_MAX_COMPONENTS,
  buildAnswerCard,
  buildApprovalCard,
  buildHelpCard,
  buildInputCard,
  buildNoticeCard,
  buildProgressCard,
  buildResolvedApprovalCard,
  buildResolvedInputCard,
  buildSensitiveFallbackCard,
  buildStatusCard,
  buildThreadListCard,
  cardByteLength,
  clipMarkdownSafe,
  countCardComponents,
  fitsFeishuCardBudget,
  maskFeishuEmails,
  normalizeFeishuQuestions,
  redactToolParams,
  splitMarkdownSafe,
} from '../src/feishu-chat-cards.js';

function countOpenCodeFences(markdown: string): number {
  let open = false;
  for (const line of markdown.split('\n')) {
    if (/^\s*(`{3,}|~{3,})/.test(line)) open = !open;
  }
  return open ? 1 : 0;
}

function collectMarkdownText(elements: readonly Record<string, unknown>[]): string {
  const parts: string[] = [];
  for (const el of elements) {
    if (el.tag === 'markdown' && typeof el.content === 'string') parts.push(el.content);
    if (Array.isArray(el.elements)) parts.push(collectMarkdownText(el.elements as Record<string, unknown>[]));
    if (Array.isArray(el.columns)) parts.push(collectMarkdownText(el.columns as Record<string, unknown>[]));
  }
  return parts.join('\n');
}

test('maskFeishuEmails masks standard email shapes without altering non-email @ handles', () => {
  assert.equal(maskFeishuEmails('联系 alice.wang+ops@example.com 或 bob_1@sub.domain.cn'), '联系 [email] 或 [email]');
  assert.equal(maskFeishuEmails('plain @alice and @team stay intact'), 'plain @alice and @team stay intact');
  assert.equal(maskFeishuEmails(''), '');
});

test('splitMarkdownSafe and clipMarkdownSafe preserve balanced fenced code blocks', () => {
  const doc = [
    '结论：下面给出修改后的代码段。',
    '',
    '```typescript',
    ...Array.from({ length: 40 }, (_, i) => `const line_${i} = "value_${i}_abcdef";`),
    '```',
    '',
    '收尾说明。',
  ].join('\n');

  const split = splitMarkdownSafe(doc, 320);
  assert.ok(split.head.length > 0);
  assert.ok(split.tail.length > 0);
  assert.equal(countOpenCodeFences(split.head), 0, 'head must not contain an unclosed code fence');
  assert.equal(countOpenCodeFences(split.tail), 0, 'tail must not contain an unclosed code fence');

  const clipped = clipMarkdownSafe(doc, 260);
  assert.equal(countOpenCodeFences(clipped), 0, 'clipped markdown must balance any opened fence');
  assert.ok(clipped.endsWith('…'));
});

test('buildAnswerCard renders semantic headers for ok, error, cancelled, and interrupted outcomes', () => {
  const ok = buildAnswerCard({ title: '测试会话', answer: '已完成，联系 dev@example.com', outcome: 'ok', durationMs: 4200, agentLabel: 'claude', toolCount: 2 });
  assert.equal(ok.card.schema, '2.0');
  assert.equal(ok.card.header?.template, 'green');
  assert.equal(ok.tier, 0);
  assert.ok(ok.cardJson.includes('[email]'));
  assert.ok(!ok.cardJson.includes('dev@example.com'));
  assert.ok(!ok.fallbackMarkdown.includes('dev@example.com'));

  const err = buildAnswerCard({ title: '失败任务', answer: '', outcome: 'error', errorMessage: 'boom for ops@example.com', threadUrl: 'https://example.invalid/#/thread/t1' });
  assert.equal(err.card.header?.template, 'red');
  assert.ok(err.cardJson.includes('这一轮没跑完'));
  assert.ok(!err.cardJson.includes('ops@example.com'));

  const cancelled = buildAnswerCard({ title: '停止任务', answer: '', outcome: 'cancelled' });
  assert.equal(cancelled.card.header?.template, 'grey');
  assert.match(cancelled.fallbackMarkdown, /已停止/);

  const interrupted = buildAnswerCard({ title: '重启中断', answer: '', outcome: 'interrupted', errorMessage: 'daemon restarted' });
  assert.equal(interrupted.card.header?.template, 'red');
  assert.equal(interrupted.card.header?.text_tag_list?.[0].text.content, '已中断');
});

test('buildAnswerCard folds long answers and degrades deterministically within 28 KB and 200 components', () => {
  const codeBody = Array.from({ length: 600 }, (_, i) => `export const entry_${i} = "${'汉'.repeat(24)}";`).join('\n');
  const hugeAnswer = `首段结论：已完成全部模块排查，联系 owner@example.com。\n\n\`\`\`ts\n${codeBody}\n\`\`\`\n\n结尾总结。`;

  const rendered = buildAnswerCard({
    title: '超长分析任务',
    answer: hugeAnswer,
    outcome: 'ok',
    threadUrl: 'https://example.invalid/#/thread/long-1',
  });

  assert.ok(cardByteLength(rendered.card) <= FEISHU_CARD_MAX_BYTES, `card size ${cardByteLength(rendered.card)} must be <= ${FEISHU_CARD_MAX_BYTES}`);
  assert.ok(countCardComponents(rendered.card.body.elements) <= FEISHU_CARD_MAX_COMPONENTS);
  assert.equal(fitsFeishuCardBudget(rendered.card), true);
  assert.ok(rendered.tier >= 1, 'huge answer should engage degradation');
  assert.ok(!rendered.cardJson.includes('owner@example.com'));
  assert.ok(rendered.cardJson.includes('https://example.invalid/#/thread/long-1'));
  // Every markdown element in the card must keep code fences balanced.
  const allMd = collectMarkdownText(rendered.card.body.elements);
  assert.equal(countOpenCodeFences(allMd), 0, 'rendered answer card must keep fenced code blocks balanced');
  assert.ok(rendered.fallbackMarkdown.includes('已截断'));
});

test('buildProgressCard uses blue semantic header and stop action without leaking secrets', () => {
  const progress = buildProgressCard({
    title: '代码排查 admin@example.com',
    phase: 'tool',
    toolCount: 3,
    recentSteps: ['读取 src/feishu-chat.ts', '运行单元测试'],
    elapsedMs: 12_400,
    threadId: 'thread-abc',
    threadUrl: 'https://example.invalid/#/thread/thread-abc',
  });
  assert.equal(progress.card.header?.template, 'blue');
  assert.match(progress.card.header?.title.content ?? '', /^正在处理 · /);
  assert.ok(!progress.cardJson.includes('admin@example.com'));
  assert.ok(progress.cardJson.includes('已执行 3 步工具'));
  assert.ok(progress.cardJson.includes('"a":"stop"'));
  assert.equal(fitsFeishuCardBudget(progress.card), true);
});

test('buildApprovalCard redacts sensitive params, renders orange buttons, and buildResolvedApprovalCard removes buttons', () => {
  const summary = redactToolParams({
    rawInput: {
      api_key: 'sk-secret-value',
      token: 'tok-hidden',
      note: 'notify user@example.com',
      path: '/repo/src/app.ts',
    },
  });
  assert.ok(!summary.includes('sk-secret-value'));
  assert.ok(!summary.includes('tok-hidden'));

  const card = buildApprovalCard({
    approvalId: 'appr-1',
    threadId: 't-1',
    threadTitle: '修复部署',
    title: 'Run shell command',
    toolCall: { rawInput: { command: 'npm test -- --grep feishu' } },
    options: [
      { optionId: 'allow', name: 'Allow', kind: 'allow_once' },
      { optionId: 'allow_all', name: 'Allow always', kind: 'allow_always' },
      { optionId: 'reject', name: 'Reject', kind: 'reject_once' },
    ],
    threadUrl: 'https://example.invalid/#/thread/t-1',
  });
  assert.equal(card.card.header?.template, 'orange');
  assert.ok(card.cardJson.includes('npm test -- --grep feishu'));
  assert.ok(card.cardJson.includes('批准本次'));
  assert.ok(card.cardJson.includes('允许同类'));
  assert.ok(card.cardJson.includes('拒绝'));
  assert.ok(card.cardJson.includes('/approve'));
  assert.equal(fitsFeishuCardBudget(card.card), true);

  const settled = buildResolvedApprovalCard({
    threadTitle: '修复部署',
    title: 'Run shell command',
    outcome: 'web',
    chosenLabel: '批准本次',
  });
  assert.equal(settled.card.header?.template, 'grey');
  assert.equal(settled.card.header?.text_tag_list?.[0].text.content, '已在网页端处理');
  assert.ok(!settled.cardJson.includes('"behaviors":[{"type":"callback"'));
});

test('normalizeFeishuQuestions and buildInputCard preserve companion custom-field single-card model', () => {
  const normalized = normalizeFeishuQuestions([
    {
      id: 'question_0',
      question: '优先支持哪一端？',
      options: [
        { value: 'both', label: '桌面和手机' },
        { value: 'desktop', label: '先做桌面' },
      ],
      required: false,
    },
    {
      id: 'question_0_custom',
      question: 'Other',
      options: [],
      freeText: true,
      required: false,
    },
  ]);
  assert.equal(normalized.length, 1);
  assert.equal(normalized[0].customFieldId, 'question_0_custom');
  assert.equal(normalized[0].freeText, true);

  const card = buildInputCard({
    inputId: 'inp-1',
    threadId: 't-1',
    threadTitle: '方案确认',
    title: '优先支持哪一端？',
    questions: normalized,
    threadUrl: 'https://example.invalid/#/thread/t-1',
  });
  assert.equal(card.card.header?.template, 'orange');
  assert.ok(card.cardJson.includes('"a":"input_opt"'));
  assert.ok(card.cardJson.includes('"a":"input_custom"'));
  assert.ok(card.cardJson.includes('"cf":"question_0_custom"'));
  assert.equal(card.card.body.elements.filter(el => el.tag === 'form').length, 1);
  assert.equal(fitsFeishuCardBudget(card.card), true);

  const settled = buildResolvedInputCard({
    threadTitle: '方案确认',
    title: '优先支持哪一端？',
    outcome: 'answered',
    answerSummary: '桌面和手机',
  });
  assert.equal(settled.card.header?.template, 'green');
  assert.ok(settled.cardJson.includes('桌面和手机'));
  assert.ok(!settled.cardJson.includes('"tag":"form"'));
});

test('command cards (list, status, help, notice, sensitive fallback) fit card budgets and use valid Card 2.0 schema', () => {
  const listCard = buildThreadListCard([
    { index: 1, id: '11111111-aaaa', title: '当前任务', agent: 'claude', status: 'running', waitingReason: null, queuedCount: 1, active: true },
    { index: 2, id: '22222222-bbbb', title: '审批任务', agent: 'claude', status: 'running', waitingReason: 'approval', queuedCount: 0, active: false },
  ]);
  const statusCard = buildStatusCard({
    activeThread: { id: '11111111-aaaa', title: '当前任务', agent: 'claude', status: 'running', waitingReason: null, queuedCount: 1, pendingApprovals: 1, pendingInputs: 0 },
    defaultAgent: 'claude',
  });
  const helpCard = buildHelpCard();
  const noticeCard = buildNoticeCard({ title: '提示', body: '已切换' });
  const sensitiveCard = buildSensitiveFallbackCard('https://example.invalid/#/thread/t1');

  for (const rendered of [listCard, statusCard, helpCard, noticeCard, sensitiveCard]) {
    assert.equal(rendered.card.schema, '2.0');
    assert.equal(fitsFeishuCardBudget(rendered.card), true);
  }
  assert.ok(listCard.cardJson.includes('[当前]'));
  assert.ok(listCard.cardJson.includes('"a":"use_thread"'));
  assert.ok(helpCard.cardJson.includes('/new'));
  assert.ok(helpCard.cardJson.includes('/use'));
  assert.ok(sensitiveCard.cardJson.includes('受限提示'));
});

test('buildAnswerCard handles pathological multi-byte payloads through higher degradation tiers within 28 KB', () => {
  // Single unbroken 40 KB multi-byte block with no newlines exercises deep fallback tiers.
  const wall = '测'.repeat(16_000);
  const rendered = buildAnswerCard({
    title: '极限负载测试',
    answer: wall,
    outcome: 'ok',
    threadUrl: 'https://example.invalid/#/thread/extreme',
  });
  assert.ok(cardByteLength(rendered.card) <= FEISHU_CARD_MAX_BYTES);
  assert.equal(fitsFeishuCardBudget(rendered.card), true);
  assert.ok(rendered.tier >= 1);
  assert.ok(rendered.cardJson.includes('https://example.invalid/#/thread/extreme'));
});
