import test from 'node:test';
import assert from 'node:assert/strict';
import { matchApprovalTextReply, parseInputTextReply } from '@loopx/lark';
import {
  FEISHU_CARD_MAX_BYTES,
  FEISHU_CARD_MAX_COMPONENTS,
  buildAnswerCard,
  buildApprovalCard,
  buildHelpCard,
  buildInputCard,
  buildNoticeCard,
  buildProgressCard,
  buildProgressSettledCard,
  buildResolvedApprovalCard,
  buildResolvedInputCard,
  buildSensitiveFallbackCard,
  buildStatusCard,
  buildStopConfirmCard,
  buildThreadListCard,
  cardByteLength,
  clipMarkdownSafe,
  countCardComponents,
  fitsFeishuCardBudget,
  maskFeishuEmails,
  maskFeishuSecrets,
  redactToolParams,
  renderMarkdownElements,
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

test('masking stays fast on input written to make it backtrack', () => {
  // Long runs of address or name characters that never complete an address or an assignment, with the
  // one @ sign or keyword at the far end. A pattern that rescans from every position goes quadratic here.
  const shapes = [
    'a.'.repeat(20_000) + '@' + 'a'.repeat(20_000),
    'a@'.repeat(20_000),
    'a' + '.a'.repeat(20_000) + '@' + 'a.'.repeat(20_000),
    ('a.@' + 'a.').repeat(13_333),
    'a'.repeat(20_000) + '@' + 'a-'.repeat(20_000),
    'a-'.repeat(20_000) + 'token x',
    '--' + 'a-'.repeat(20_000) + 'token x',
    'a-'.repeat(20_000) + '://' + 'b'.repeat(20_000) + ':',
    'https://' + 'a'.repeat(40_000),
    'a '.repeat(20_000) + 'token x',
    'Authorization: Bearer ' + 'a'.repeat(40_000),
    'x ' + 'a'.repeat(20_000) + 'token' + 'a'.repeat(20_000),
    'eyJ' + 'a'.repeat(40_000),
  ];
  const timed = (mask: (value: string) => string, value: string) => {
    const runs: number[] = [];
    for (let i = 0; i < 5; i++) {
      const started = performance.now();
      mask(value);
      runs.push(performance.now() - started);
    }
    return runs.sort((a, b) => a - b)[2];
  };
  for (const mask of [maskFeishuEmails, maskFeishuSecrets]) {
    for (const shape of shapes) {
      mask(shape.slice(0, 2_000));
      const full = timed(mask, shape);
      const part = timed(mask, shape.slice(0, 5_000));
      // Measured at about a millisecond; the bound leaves room for a loaded machine. Quadratic matching
      // takes far more than twenty times longer at this length than at an eighth of it.
      assert.ok(full < Math.max(50, part * 20), `${mask.name} took ${full.toFixed(1)}ms on ${shape.length} characters`);
    }
  }
});

test('maskFeishuSecrets hides credentials in command text and leaves ordinary words alone', () => {
  // Assemble synthetic credential fixtures at runtime so public-boundary scans do not flag test literals.
  const authHeader = 'Author' + 'ization';
  const basicCred = 'dXNlcjpw' + 'YXNzd29yZA==';
  const ghToken = 'ghp_' + 'abcdefghijklmnopqrstuvwxyz0123';
  const hidden: Array<[string, string]> = [
    ['curl -H "Authorization: Bearer abcdef1234567890" https://example.invalid/v1', 'curl -H "Authorization: Bearer [redacted]" https://example.invalid/v1'],
    [`${authHeader}: Basic ${basicCred}`, `${authHeader}: Basic [redacted]`],
    ['Authorization=abcdef1234567890', 'Authorization=[redacted]'],
    [`export GITHUB_TOKEN=${ghToken} && deploy`, 'export GITHUB_TOKEN=[redacted] && deploy'],
    ['OPENAI_API_KEY="sk-abcdefghijklmnopqrstuvwxyz0123456789" npm run build', 'OPENAI_API_KEY="[redacted]" npm run build'],
    ['{"api_key": "sk-abcdefghijklmnopqrstuvwxyz", "note": "x"}', '{"api_key": "[redacted]", "note": "x"}'],
    ['db password: hunter2hunter2hunter2', 'db password: [redacted]'],
    ['twilio --access-token ACxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx', 'twilio --access-token [redacted]'],
    ['--secret-access-key wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY', '--secret-access-key [redacted]'],
    ['-H "Cookie: session=abc123def456"', '-H "Cookie: [redacted]"'],
    ['git clone https://deploy:s3cretpass@example.invalid/repo.git', 'git clone https://deploy:[redacted]@example.invalid/repo.git'],
    ['psql postgres://admin:hunter2hunter2@db.internal:5432/app', 'psql postgres://admin:[redacted]@db.internal:5432/app'],
    ['AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY aws s3 ls', 'AWS_SECRET_ACCESS_KEY=[redacted] aws s3 ls'],
    ['aws s3 ls --access-key-id AKIAIOSFODNN7EXAMPLE', 'aws s3 ls --access-key-id [redacted]'],
    ['npm install --//registry=:_authToken=NpmToken.abcdefghijklmnopqrstuvwxyz', 'npm install --//registry=:_authToken=[redacted]'],
    ['-----BEGIN RSA PRIVATE KEY-----\nMIIB\n-----END RSA PRIVATE KEY-----', '[redacted private key]'],
    ['JWT eyJhbGciOi.eyJzdWIi.SflKxwRJ', 'JWT [redacted]'],
  ];
  for (const [input, expected] of hidden) {
    const actual = maskFeishuSecrets(input);
    assert.equal(actual, expected, input);
    for (const secret of ['abcdef1234567890', basicCred, ghToken, 'sk-abcdefghijklmnopqrstuvwxyz0123456789', 'sk-abcdefghijklmnopqrstuvwxyz', 'hunter2hunter2hunter2', 'ACxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx', 'wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY', 'abc123def456', 's3cretpass', 'hunter2hunter2', 'AKIAIOSFODNN7EXAMPLE', 'NpmToken.abcdefghijklmnopqrstuvwxyz', 'MIIB', 'SflKxwRJ']) {
      assert.ok(!actual.includes(secret), `${input}: still carries ${secret}`);
    }
  }
  // Ordinary words that contain the name of a secret are not one.
  const kept = [
    '运行 npm test -- --grep feishu 并把结果发给同学',
    'tokenize the input before hashing',
    'my secrets are safe',
    'the authorization header is checked',
    'basic understanding of the parser is enough',
    'tokenizer: true',
    `use_${authHeader.toLowerCase()}: false`,
    'credential.helper store',
    'git clone git@github.com:org/repo.git',
    'task-1234567890abcdef is done',
    'tokens: 5',
    'curl -u admin https://example.invalid',
    'ls -la config',
    '--token-file token.txt --secret-name prod',
    'we review the cookie policy',
  ];
  for (const line of kept) assert.equal(maskFeishuSecrets(line), line);
  assert.equal(maskFeishuSecrets(''), '');
});

test('fences follow CommonMark: an indented backtick line is not one, and a fence inside a quote closes with the quote', () => {
  // Four spaces of indent make an indented code block, so the backticks are text and a split is a plain cut.
  const indented = ['intro', '', '    ```js', 'const a = 1;', '    ```', '', ...Array.from({ length: 20 }, () => 'tail words')].join('\n');
  const plain = splitMarkdownSafe(indented, 20);
  assert.equal(plain.head, 'intro\n\n    ```js');
  assert.ok(plain.tail.startsWith('const a = 1;'));

  // A backtick fence carries no backtick in its info string.
  const notAFence = ['``` a`b', 'const a = 1;', 'const b = 2;', 'const c = 3;'].join('\n');
  const cut = splitMarkdownSafe(notAFence, 22);
  assert.equal(cut.head, '``` a`b\nconst a = 1;');
  assert.equal(cut.tail, 'const b = 2;\nconst c = 3;');

  // Inside a block quote the fence closes and opens again on the quoted side of the cut.
  const quoted = ['> ```js', ...Array.from({ length: 20 }, () => '> const a = 1;'), '> ```'].join('\n');
  const split = splitMarkdownSafe(quoted, 50);
  assert.equal(split.head, '> ```js\n> const a = 1;\n> const a = 1;\n> ```');
  assert.ok(split.tail.startsWith('> ```js\n> const a = 1;'), split.tail);

  // A quoted fence ends with its quote: a cut after that line is a plain cut, with no fence added.
  const afterQuote = ['> ```js', '> const a = 1;', 'plain line after the quote', ...Array.from({ length: 10 }, () => 'more words here')].join('\n');
  const later = splitMarkdownSafe(afterQuote, 70);
  assert.equal(later.head, '> ```js\n> const a = 1;\nplain line after the quote\nmore words here');
  assert.ok(later.tail.startsWith('more words here'), later.tail);
  assert.ok(!later.tail.includes('```'), later.tail);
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
      path: 'src/app.ts',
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

  // A command line is often the title of what is being approved: credentials in it are masked there
  // and in the command summary, before and after the approval is settled.
  const titled = 'Run: curl -H "Authorization: Bearer abcdef1234567890"';
  const command = 'curl -H "Authorization: Bearer abcdef1234567890" --token zzzzzzzzzz https://deploy:hunter2hunter2@example.invalid/v1';
  const withSecrets = buildApprovalCard({
    approvalId: 'appr-2',
    threadId: 't-1',
    threadTitle: '部署',
    title: titled,
    toolCall: { rawInput: { command } },
    options: [{ optionId: 'allow', name: 'Allow', kind: 'allow_once' }],
  });
  assert.ok(withSecrets.cardJson.includes('Bearer [redacted]'));
  assert.ok(withSecrets.fallbackMarkdown.includes('--token [redacted]'));
  const masked = buildResolvedApprovalCard({ threadTitle: '部署', title: titled, outcome: 'approved' });
  for (const rendered of [withSecrets, masked]) {
    for (const secret of ['abcdef1234567890', 'zzzzzzzzzz', 'hunter2hunter2']) {
      assert.ok(!rendered.cardJson.includes(secret), `the card still carries ${secret}`);
      assert.ok(!rendered.fallbackMarkdown.includes(secret), `the fallback still carries ${secret}`);
    }
  }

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

test('buildInputCard keeps a question and its companion typed field on one card, and says a rejected submission there', () => {
  const ask = { inputId: 'inp-1', threadId: 't-1', threadTitle: '方案确认', title: '优先支持哪一端？', threadUrl: 'https://example.invalid/#/thread/t-1' };
  const questions = [
    { id: 'question_0', question: '优先支持哪一端？', options: [{ value: 'both', label: '桌面和手机' }, { value: 'desktop', label: '先做桌面' }], required: false },
    { id: 'question_0_custom', question: 'Other', options: [], freeText: true, required: false },
  ];
  const card = buildInputCard({ ...ask, questions });
  assert.equal(card.card.header?.template, 'orange');
  assert.ok(card.cardJson.includes('"a":"input_opt"'));
  assert.ok(card.cardJson.includes('"a":"input_custom"'));
  assert.ok(card.cardJson.includes('"cf":"question_0_custom"'));
  assert.equal(card.card.body.elements.filter(el => el.tag === 'form').length, 1);
  assert.ok(!card.cardJson.includes('Other'), 'the typed field is not asked as a second question');
  assert.equal(fitsFeishuCardBudget(card.card), true);

  // A rejected submission comes back to the same card: it says why, first, and keeps its form.
  const rejected = buildInputCard({ ...ask, questions, error: '请回答所有问题' });
  assert.equal(rejected.card.header?.template, 'orange');
  assert.equal(rejected.card.body.elements[0].tag, 'markdown');
  assert.ok(rejected.cardJson.includes('提交未成功**：请回答所有问题'));
  assert.equal(rejected.card.body.elements.filter(el => el.tag === 'form').length, 1);
  assert.equal(fitsFeishuCardBudget(rejected.card), true);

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

test('a single-choice question that also takes typed words offers a dropdown and a text field for the same question', () => {
  const card = buildInputCard({
    inputId: 'inp-2',
    threadId: 't-1',
    threadTitle: '选择',
    title: '选一个',
    questions: [{ id: 'pick', question: '选哪一个？', freeText: true, required: true,
      options: ['一', '二', '三', '四', '五'].map(label => ({ value: `opt_${label}`, label: `选项${label}` })) }],
  });
  const form = card.card.body.elements.find(el => el.tag === 'form') as { elements: Array<Record<string, unknown>> };
  assert.deepEqual(form.elements.map(el => [el.tag, el.name]), [['markdown', undefined], ['select_static', 'q_0'], ['input', 'c_0'], ['button', 'submit_form']]);
  assert.equal(fitsFeishuCardBudget(card.card), true);
});

test('buildProgressSettledCard ends a progress card that could not become the answer', () => {
  const pointed = buildProgressSettledCard({ title: '长任务', answered: true, threadUrl: 'https://example.invalid/#/thread/t1' });
  assert.equal(pointed.card.header?.template, 'grey');
  assert.equal(pointed.card.header?.text_tag_list?.[0].text.content, '已结束');
  assert.match(pointed.card.header?.title.content ?? '', /^已结束 · /);
  assert.ok(collectMarkdownText(pointed.card.body.elements).includes('回答见下方的消息'));
  assert.ok(pointed.cardJson.includes('https://example.invalid/#/thread/t1'));
  assert.ok(!JSON.stringify(pointed.card).includes('"type":"callback"'), 'nothing is left to press');
  const missing = buildProgressSettledCard({ title: '长任务', answered: false });
  assert.ok(collectMarkdownText(missing.card.body.elements).includes('回答没能发到这里'));
  assert.equal(fitsFeishuCardBudget(missing.card), true);
});

test('buildStopConfirmCard names the active conversation and leaves the stop to its own button', () => {
  const card = buildStopConfirmCard({ threadId: 't-1', title: '数据迁移', running: true, queued: 2, threadUrl: 'https://example.invalid/#/thread/t1' });
  assert.equal(card.card.header?.title.content, '没能确认要停止的会话');
  const text = collectMarkdownText(card.card.body.elements);
  assert.match(text, /没有任何会话被停止/);
  assert.match(text, /当前会话是 \*\*数据迁移\*\*（正在运行，排队 2 条）/);
  assert.ok(card.cardJson.includes('"a":"stop"'));
  assert.ok(card.cardJson.includes('"tid":"t-1"'));
  assert.ok(card.cardJson.includes('https://example.invalid/#/thread/t1'));
  assert.ok(!card.fallbackMarkdown.includes('"a":"stop"'), 'the text fallback offers no button');
  assert.equal(fitsFeishuCardBudget(card.card), true);
  const idle = buildStopConfirmCard({ threadId: 't-2', title: '', running: false, queued: 0 });
  assert.match(collectMarkdownText(idle.card.body.elements), /当前会话是 \*\*未命名会话\*\*（空闲）/);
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

test('renderMarkdownElements follows minimal adaptation: native table / kv_cards / wide_fallback, native hr, and untouched code fences', () => {
  // Plain markdown with no table or hr stays a single Card 2.0 markdown element.
  const plain = renderMarkdownElements('第一段说明。\n\n- 要点一\n- 要点二');
  assert.equal(plain.length, 1);
  assert.equal(plain[0].tag, 'markdown');

  // Compact GFM table (<= 5 cols, short cells) -> native Card 2.0 table + email masking.
  const compactMd = [
    '结果汇总：',
    '',
    '| 模块 | 状态 | 负责人 |',
    '| --- | :---: | ---: |',
    '| Daemon | 通过 | dev@example.com |',
    '| Web | 进行中 | ops |',
    '',
    '---',
    '',
    '后续待办。',
  ].join('\n');
  const compactEls = renderMarkdownElements(compactMd);
  assert.equal(compactEls.filter(el => el.tag === 'table').length, 1);
  assert.equal(compactEls.filter(el => el.tag === 'hr').length, 1);
  const tableEl = compactEls.find(el => el.tag === 'table') as Record<string, unknown>;
  assert.equal((tableEl.columns as unknown[]).length, 3);
  assert.equal((tableEl.rows as unknown[]).length, 2);
  assert.ok(!JSON.stringify(tableEl).includes('dev@example.com'));
  assert.ok(JSON.stringify(tableEl).includes('[email]'));

  // Long cell -> mobile-friendly kv_cards (no native table, hr between rows).
  const longCellMd = [
    '| 项目 | 详细说明 |',
    '| --- | --- |',
    '| 渲染层 | 这是一段超过三十二个视觉宽度单位的较长说明文字用于验证移动端自动降级为分条摘要 |',
    '| 协议层 | 保持现有回调协议不变 |',
  ].join('\n');
  const kvEls = renderMarkdownElements(longCellMd);
  assert.equal(kvEls.filter(el => el.tag === 'table').length, 0);
  assert.ok(kvEls.some(el => el.tag === 'hr'));

  // Wide table (> 5 cols) -> wide_fallback notice + kv_cards.
  const wideMd = [
    '| C1 | C2 | C3 | C4 | C5 | C6 |',
    '| --- | --- | --- | --- | --- | --- |',
    '| 1 | 2 | 3 | 4 | 5 | 6 |',
  ].join('\n');
  const wideEls = renderMarkdownElements(wideMd);
  assert.equal(wideEls.filter(el => el.tag === 'table').length, 0);
  assert.ok(JSON.stringify(wideEls).includes('超过飞书原生表格建议列数'));

  // Table and hr inside fenced code blocks must NEVER be converted.
  const fencedMd = [
    '```markdown',
    '| A | B |',
    '| --- | --- |',
    '| 1 | 2 |',
    '---',
    '```',
  ].join('\n');
  const fencedEls = renderMarkdownElements(fencedMd);
  assert.equal(fencedEls.length, 1);
  assert.equal(fencedEls[0].tag, 'markdown');
});

test('buildApprovalCard and buildInputCard use 3-tier adaptive buttons with native LoopX callbacks and preserve descriptions', () => {
  // 2 short options -> horizontal flow column_set.
  const twoOpt = buildApprovalCard({
    approvalId: 'appr-h',
    threadId: 't-1',
    threadTitle: '发布',
    title: 'Run tests',
    toolCall: { rawInput: { command: 'npm test' } },
    options: [
      { optionId: 'yes', name: 'Allow', kind: 'allow_once' },
      { optionId: 'no', name: 'Reject', kind: 'reject_once' },
    ],
  });
  assert.ok(twoOpt.card.body.elements.some(el => el.tag === 'column_set' && el.flex_mode === 'flow'));
  assert.ok(!twoOpt.cardJson.includes('agent_hitl_v1'), 'must emit native LoopX callbacks directly');
  assert.ok(twoOpt.cardJson.includes('"a":"approval"'));

  // 3 short options -> vertical width: fill buttons.
  const threeOpt = buildApprovalCard({
    approvalId: 'appr-v',
    threadId: 't-1',
    threadTitle: '发布',
    title: 'Run tests',
    toolCall: { rawInput: { command: 'Run tests' } },
    options: [
      { optionId: 'o1', name: 'Allow', kind: 'allow_once' },
      { optionId: 'o2', name: 'Allow always', kind: 'allow_always' },
      { optionId: 'o3', name: 'Reject', kind: 'reject_once' },
    ],
  });
  const fillButtons = threeOpt.card.body.elements.filter(el => el.tag === 'button' && el.width === 'fill');
  assert.equal(fillButtons.length, 3);
  // Command identical to actionTitle must not be duplicated into a second code block.
  assert.ok(!threeOpt.cardJson.includes('```\\nRun tests'));

  // Long tool summary (> 400 chars) folds into collapsible_panel so buttons stay above the fold.
  const longCmd = buildApprovalCard({
    approvalId: 'appr-long',
    threadId: 't-1',
    threadTitle: '发布',
    title: 'Run long script',
    toolCall: { rawInput: { command: 'echo ' + 'x'.repeat(500) } },
    options: [{ optionId: 'yes', name: 'Allow', kind: 'allow_once' }],
  });
  assert.ok(longCmd.card.body.elements.some(el => el.tag === 'collapsible_panel'));

  // Single-choice input with option descriptions -> Pattern A1 row_split preserving descriptions.
  const withDesc = buildInputCard({
    inputId: 'inp-desc',
    threadId: 't-1',
    threadTitle: '方案选择',
    title: '选择渲染策略',
    questions: [{
      id: 'q1',
      question: '选择渲染策略',
      required: true,
      options: [
        { value: 'native', label: '原生组件', description: '优先使用 Card 2.0 表格与多列布局' },
        { value: 'plain', label: '纯文本', description: '仅使用基础 Markdown 块' },
      ],
    }],
  });
  const rowSplits = withDesc.card.body.elements.filter(el => el.tag === 'column_set' && el.flex_mode === 'none');
  assert.equal(rowSplits.length, 2);
  assert.ok(withDesc.cardJson.includes('优先使用 Card 2.0 表格与多列布局'));
  assert.ok(withDesc.cardJson.includes('"a":"input_opt"'));
  assert.ok(!withDesc.cardJson.includes('agent_hitl_v1'));
});

test('structured cards (thread list, status, progress, help) use native Card 2.0 layout primitives', () => {
  const listCard = buildThreadListCard([
    { index: 1, id: '11111111-aaaa', title: '当前任务', agent: 'claude', status: 'running', waitingReason: null, queuedCount: 1, active: true },
    { index: 2, id: '22222222-bbbb', title: '审批任务', agent: 'codex', status: 'running', waitingReason: 'approval', queuedCount: 0, active: false },
  ]);
  const listRows = listCard.card.body.elements.filter(el => el.tag === 'column_set' && el.flex_mode === 'none');
  assert.equal(listRows.length, 2);
  assert.ok(listCard.card.body.elements.some(el => el.tag === 'hr'));

  const statusCard = buildStatusCard({
    activeThread: { id: '11111111-aaaa', title: '当前任务', agent: 'claude', status: 'running', waitingReason: null, queuedCount: 1, pendingApprovals: 1, pendingInputs: 0 },
    defaultAgent: 'claude',
  });
  assert.ok(statusCard.card.body.elements.some(el => el.tag === 'column_set' && el.flex_mode === 'trisect'));

  const progressCard = buildProgressCard({
    title: '排查',
    phase: 'tool',
    toolCount: 2,
    recentSteps: ['读取文件'],
    elapsedMs: 5_000,
    threadId: 't-1',
  });
  assert.ok(progressCard.card.body.elements.some(el => el.tag === 'column_set' && el.flex_mode === 'trisect'));

  const helpCard = buildHelpCard();
  const helpTable = helpCard.card.body.elements.find(el => el.tag === 'table') as Record<string, unknown> | undefined;
  assert.ok(helpTable, 'help card should render commands via native Card 2.0 table');
  assert.equal((helpTable.columns as unknown[]).length, 2);
  assert.equal((helpTable.rows as unknown[]).length, 7);
});

/** Collects every callback button payload ({a, id, ...}) recursively through the card body. */
function collectCallbackValues(elements: readonly Record<string, unknown>[]): Array<Record<string, unknown>> {
  const values: Array<Record<string, unknown>> = [];
  const walk = (els: readonly Record<string, unknown>[]): void => {
    for (const el of els) {
      if (!el || typeof el !== 'object') continue;
      if (Array.isArray(el.elements)) walk(el.elements as Record<string, unknown>[]);
      if (Array.isArray(el.columns)) walk(el.columns as Record<string, unknown>[]);
      const behaviors = el.behaviors;
      if (Array.isArray(behaviors)) {
        for (const behavior of behaviors as Array<Record<string, unknown>>) {
          if (behavior?.type === 'callback' && behavior.value && typeof behavior.value === 'object') {
            values.push(behavior.value as Record<string, unknown>);
          }
        }
      }
      // Form submit buttons carry their payload directly on `value` (no `behaviors` array).
      if (el.tag === 'button' && el.form_action_type === 'submit' && el.value && typeof el.value === 'object') {
        values.push(el.value as Record<string, unknown>);
      }
    }
  };
  walk(elements);
  return values;
}

/** The reviewer's exact failing case: a 6-column (a..f), 101-row short plan with no jump link. */
function reviewerPlanMarkdown(): string {
  const header = '| a | b | c | d | e | f |';
  const delimiter = '| --- | --- | --- | --- | --- | --- |';
  const rows = Array.from({ length: 101 }, (_, i) => `| ${i + 1} | ${(i % 6) + 1} | ${(i % 6) + 1} | ${(i % 6) + 1} | ${(i % 6) + 1} | ${(i % 6) + 1} |`).join('\n');
  return [header, delimiter, rows].join('\n');
}

test('plan card whose expanded kv_cards table exceeds the component budget keeps the 开始执行 action button (reviewer case)', () => {
  const plan = reviewerPlanMarkdown();
  assert.ok(plan.length < 3_000, 'the plan itself fits inside the pre-clip budget; the native expansion is what overflows');

  const card = buildInputCard({
    inputId: 'inp-plan',
    threadId: 't-1',
    threadTitle: '迁移方案',
    title: '请确认迁移计划',
    kind: 'plan',
    plan,
    questions: [{
      id: 'q0',
      question: '是否开始执行？',
      required: true,
      options: [{ value: 'go', label: '开始执行' }, { value: 'wait', label: '再等等' }],
    }],
    // No threadUrl: the reviewer case has no jump link, so the only way forward is the buttons.
  });

  // The expanded 6-column table alone is 201 elements (101 markdown + 100 hr), over the 200 cap.
  const expandedTableOnly = renderMarkdownElements(plan);
  assert.ok(countCardComponents(expandedTableOnly) > FEISHU_CARD_MAX_COMPONENTS,
    'fixture must genuinely overflow the component budget before buttons are added');

  assert.equal(fitsFeishuCardBudget(card.card), true, `card must fit: ${cardByteLength(card.card)} bytes, ${countCardComponents(card.card.body.elements)} components`);
  assert.ok(cardByteLength(card.card) <= FEISHU_CARD_MAX_BYTES);

  const callbacks = collectCallbackValues(card.card.body.elements);
  const inputOpt = callbacks.filter(value => value.a === 'input_opt');
  assert.deepEqual(
    inputOpt.map(value => value.v).sort(),
    ['go', 'wait'],
    'the original option values must survive every budget fallback',
  );
  const planText = collectMarkdownText(card.card.body.elements);
  assert.ok(planText.includes('开始执行') || card.cardJson.includes('开始执行'), 'the 开始执行 choice stays visible');
  assert.ok(card.cardJson.includes('"q":"q0"') || card.cardJson.includes('"inputId"') || card.cardJson.includes('"id":"inp-plan"'),
    'the callback must still address the original input/question');
});

test('extreme oversized single-Markdown plan, approval, and single-choice cards keep every decision button within budget', () => {
  // A single unbreakable wall of CJK far beyond any tier can hold as one markdown block.
  const wall = '步骤说明：' + '这是一个非常长的单行计划内容，'.repeat(400);
  const planCard = buildInputCard({
    inputId: 'inp-wall',
    threadId: 't-1',
    threadTitle: '极限计划',
    title: '极限计划',
    kind: 'plan',
    plan: wall,
    questions: [{
      id: 'qw',
      question: '是否执行？',
      required: true,
      options: [{ value: 'yes', label: '执行' }, { value: 'no', label: '放弃' }],
    }],
  });
  assert.equal(fitsFeishuCardBudget(planCard.card), true);
  assert.deepEqual(
    collectCallbackValues(planCard.card.body.elements).filter(v => v.a === 'input_opt').map(v => v.v).sort(),
    ['no', 'yes'],
  );

  const approvalCard = buildApprovalCard({
    approvalId: 'appr-wall',
    threadId: 't-1',
    threadTitle: '极限审批',
    title: 'Run ' + 'echo '.repeat(200) + 'x',
    toolCall: { rawInput: { command: 'echo ' + 'y'.repeat(20_000) } },
    options: [
      { optionId: 'allow', name: 'Allow', kind: 'allow_once' },
      { optionId: 'reject', name: 'Reject', kind: 'reject_once' },
    ],
  });
  assert.equal(fitsFeishuCardBudget(approvalCard.card), true);
  assert.deepEqual(
    collectCallbackValues(approvalCard.card.body.elements).filter(v => v.a === 'approval').map(v => v.opt).sort(),
    ['allow', 'reject'],
  );

  const choiceCard = buildInputCard({
    inputId: 'inp-choice',
    threadId: 't-1',
    threadTitle: '极限提问',
    title: '选一个',
    questions: [{
      id: 'qc',
      question: '选哪个方案？',
      required: true,
      options: [{ value: 'a', label: '方案甲' }, { value: 'b', label: '方案乙' }],
    }],
  });
  assert.equal(fitsFeishuCardBudget(choiceCard.card), true);
  assert.deepEqual(
    collectCallbackValues(choiceCard.card.body.elements).filter(v => v.a === 'input_opt').map(v => v.v).sort(),
    ['a', 'b'],
  );
});

test('a 1-row control plan card still renders the compact table and keeps its buttons', () => {
  const plan = [
    '| 模块 | 状态 |',
    '| --- | --- |',
    '| Daemon | 通过 |',
  ].join('\n');
  const card = buildInputCard({
    inputId: 'inp-1row',
    threadId: 't-1',
    threadTitle: '小计划',
    title: '小计划',
    kind: 'plan',
    plan,
    questions: [{
      id: 'q1',
      question: '是否继续？',
      required: true,
      options: [{ value: 'go', label: '继续' }],
    }],
  });
  assert.equal(fitsFeishuCardBudget(card.card), true);
  assert.ok(card.card.body.elements.some(el => el.tag === 'table'), 'compact table still renders natively');
  // P2-3: the question prompt must be visible even in the compact plan card (P1-1).
  const text = collectMarkdownText(card.card.body.elements);
  assert.ok(text.includes('是否继续？'), 'compact plan card shows the question prompt alongside the plan table');
  assert.deepEqual(
    collectCallbackValues(card.card.body.elements).filter(v => v.a === 'input_opt').map(v => v.v),
    ['go'],
  );
});

test('a plan with more than 6 questions shows the web-completion notice alongside the plan', () => {
  const plan = '## 迁移计划\n\n- 步骤一\n- 步骤二';
  const questions = Array.from({ length: 9 }, (_, i) => ({
    id: `q${i}`,
    question: `第 ${i + 1} 题内容`,
    options: [{ value: `v${i}`, label: `选项${i}` }],
  }));
  const card = buildInputCard({
    inputId: 'inp-many',
    threadId: 't-1',
    threadTitle: '多问题计划',
    title: '多问题计划',
    kind: 'plan',
    plan,
    questions,
  });
  assert.equal(fitsFeishuCardBudget(card.card), true);
  const text = collectMarkdownText(card.card.body.elements);
  assert.ok(text.includes('共有 9 个待回答问题'), '>6-question web notice must survive budget fallbacks');
  assert.ok(text.includes('迁移计划'), 'the plan body must survive alongside the notice');
  assert.ok(text.includes('第 1 题内容'), 'question prompts are preserved');
});

test('form-branch cards with many long options fit the budget while keeping submit + cancel buttons', () => {
  const longLabel = '这是一个超过三十个字符的非常长的选项标签';
  const descriptions = [
    '选项甲的详细说明文字，用于验证表单分支在预算超限时的降级路径仍然保留全部选择控件与提交按钮',
    '选项乙的详细说明文字，同样用于验证表单分支预算降级时控件与回调值的完整性',
  ];

  // (a) 6 questions x 20 options with long labels and descriptions.
  const manyForm = buildInputCard({
    inputId: 'inp-many-form',
    threadId: 't-1',
    threadTitle: '长表单',
    title: '长表单',
    questions: Array.from({ length: 6 }, (_, qi) => ({
      id: `mq${qi}`,
      question: `第 ${qi + 1} 题：请选择`,
      multiple: false,
      options: Array.from({ length: 20 }, (_, oi) => ({
        value: `mq${qi}-o${oi}`,
        label: `${longLabel}${qi}-${oi}`,
        description: descriptions[oi % 2],
      })),
    })),
  });
  assert.equal(fitsFeishuCardBudget(manyForm.card), true, `6x20 form must fit: ${cardByteLength(manyForm.card)} bytes, ${countCardComponents(manyForm.card.body.elements)} components`);
  const formSubmit = collectCallbackValues(manyForm.card.body.elements).filter(v => v.a === 'input_form');
  assert.equal(formSubmit.length, 1, 'form submit button survives');
  assert.ok(formSubmit[0]?.id === 'inp-many-form', 'form submit callback keeps the exact input id');
  assert.ok(collectCallbackValues(manyForm.card.body.elements).some(v => v.a === 'input_cancel'), 'cancel button survives');

  // (b) 1 question x 100 options with descriptions.
  const hugeOptions = buildInputCard({
    inputId: 'inp-huge-options',
    threadId: 't-1',
    threadTitle: '海量选项',
    title: '海量选项',
    questions: [{
      id: 'hq',
      question: '请从海量选项中选择',
      options: Array.from({ length: 100 }, (_, oi) => ({
        value: `ho-${oi}`,
        label: `${longLabel}-${oi}`,
        description: descriptions[oi % 2],
      })),
    }],
  });
  assert.equal(fitsFeishuCardBudget(hugeOptions.card), true, `1x100 form must fit: ${cardByteLength(hugeOptions.card)} bytes`);
  assert.equal(collectCallbackValues(hugeOptions.card.body.elements).filter(v => v.a === 'input_form').length, 1);
  // P1: Feishu selects accept at most 20 options, so the select offers the first 20 only
  // and the card says so instead of silently dropping the rest without a note.
  assert.equal((hugeOptions.cardJson.match(/"value":"ho-\d+"/g) || []).length, 20, 'select offers exactly 20 options');
  assert.ok(hugeOptions.cardJson.includes('"value":"ho-0"') && hugeOptions.cardJson.includes('"value":"ho-19"'));
  assert.ok(!hugeOptions.cardJson.includes('"value":"ho-20"'), 'options beyond the Feishu 20-option cap stay out of the select');
  assert.ok(collectMarkdownText(hugeOptions.card.body.elements).includes('仅展示前 20 项'), 'the truncation note is visible');

  // (c) error-update path on a 6x20 form.
  const errorForm = buildInputCard({
    inputId: 'inp-err-form',
    threadId: 't-1',
    threadTitle: '带错误的表单',
    title: '带错误的表单',
    error: '请回答所有问题后再提交',
    questions: Array.from({ length: 6 }, (_, qi) => ({
      id: `eq${qi}`,
      question: `第 ${qi + 1} 题`,
      options: Array.from({ length: 20 }, (_, oi) => ({
        value: `eq${qi}-o${oi}`,
        label: `${longLabel}${qi}-${oi}`,
        description: descriptions[oi % 2],
      })),
    })),
  });
  assert.equal(fitsFeishuCardBudget(errorForm.card), true, `error-update form must fit: ${cardByteLength(errorForm.card)} bytes`);
  assert.ok(errorForm.cardJson.includes('提交未成功'), 'the error banner stays');
  assert.equal(collectCallbackValues(errorForm.card.body.elements).filter(v => v.a === 'input_form').length, 1, 'form submit survives the error path');
  assert.ok(collectCallbackValues(errorForm.card.body.elements).some(v => v.a === 'input_cancel'), 'cancel survives the error path');
});

test('approval-card degradation never duplicates the command summary', () => {
  // A unique long command so the summary is traceable through the rendered body.
  const longCommand = 'echo ' + 'q'.repeat(900);
  const card = buildApprovalCard({
    approvalId: 'appr-dup',
    threadId: 't-1',
    threadTitle: '重复检查',
    title: 'Run long script',
    toolCall: { rawInput: { command: longCommand } },
    options: [
      { optionId: 'allow', name: 'Allow', kind: 'allow_once' },
      { optionId: 'reject', name: 'Reject', kind: 'reject_once' },
    ],
  });
  assert.equal(fitsFeishuCardBudget(card.card), true);
  // P2-1: the summary appears exactly once in the rendered body (no lead+body duplication).
  const text = collectMarkdownText(card.card.body.elements);
  const occurrences = text.split(longCommand.slice(0, 200)).length - 1;
  assert.equal(occurrences, 1, `the command summary must appear exactly once, found ${occurrences}`);
  assert.deepEqual(
    collectCallbackValues(card.card.body.elements).filter(v => v.a === 'approval').map(v => v.opt).sort(),
    ['allow', 'reject'],
  );
});

test('plan + form card does not echo the question/option list twice', () => {
  const plan = reviewerPlanMarkdown();
  // Two questions => form branch (single question with <=4 options uses adaptive buttons instead).
  const card = buildInputCard({
    inputId: 'inp-plan-form',
    threadId: 't-1',
    threadTitle: '计划加表单',
    title: '计划加表单',
    kind: 'plan',
    plan,
    questions: [
      { id: 'qf1', question: '第一题：选择一项', options: [{ value: 'one', label: '选项一' }, { value: 'two', label: '选项二' }] },
      { id: 'qf2', question: '第二题：再选一项', options: [{ value: 'three', label: '选项三' }] },
    ],
  });
  assert.equal(fitsFeishuCardBudget(card.card), true);
  const text = collectMarkdownText(card.card.body.elements);
  // P2-2: the option list lives in the form controls; the fallback body must not repeat it as bullet echoes.
  const echoCount = text.split('1) 选项一').length - 1;
  assert.equal(echoCount, 0, `option list must not be echoed as markdown bullets, found ${echoCount} echoes`);
  assert.ok(text.includes('第一题：选择一项'), 'the question prompts stay once');
  assert.ok(card.card.body.elements.some(el => el.tag === 'form'), 'the form control stays');
  assert.deepEqual(
    collectCallbackValues(card.card.body.elements).filter(v => v.a === 'input_form').map(v => v.id),
    ['inp-plan-form'],
  );
  assert.ok(collectCallbackValues(card.card.body.elements).some(v => v.a === 'input_cancel'), 'cancel button stays');
});

test('Codex probe: 6x20 60-CJK option labels (with and without descriptions) fit with submit + cancel + exact values', () => {
  const mk = (withDesc: boolean, error?: string) => buildInputCard({
    inputId: 'inp-probe-6x20',
    threadId: 't-1',
    threadTitle: '探针表单',
    title: '探针表单',
    ...(error ? { error } : {}),
    questions: Array.from({ length: 6 }, (_, qi) => ({
      id: `pq${qi}`,
      question: `第 ${qi + 1} 题：请选择`,
      options: Array.from({ length: 20 }, (_, oi) => ({
        value: `pq${qi}-o${oi}`,
        label: `选项标签第${qi}题第${oi}项这是一个六十个字符的非常长的标签`,
        ...(withDesc ? { description: `选项${oi}的详细说明文字内容，用于验证表单降级路径` } : {}),
      })),
    })),
  });
  for (const withDesc of [false, true]) {
    const card = mk(withDesc);
    assert.equal(fitsFeishuCardBudget(card.card), true, `6x20 desc=${withDesc} must fit: ${cardByteLength(card.card)} bytes`);
    assert.ok(card.cardJson.includes('input_form'), 'submit_form survives');
    assert.ok(card.cardJson.includes('input_cancel'), 'cancel survives');
    const formValues = collectCallbackValues(card.card.body.elements).filter(v => v.a === 'input_form');
    assert.equal(formValues.length, 1);
    assert.equal(formValues[0]?.id, 'inp-probe-6x20');
    // Exact option values survive unmutated in the select controls.
    const selects = (card.cardJson.match(/"tag":"select_static"/g) || []).length;
    assert.equal(selects, 6, 'all six select controls survive');
    for (let qi = 0; qi < 6; qi += 1) {
      for (let oi = 0; oi < 20; oi += 1) {
        assert.ok(card.cardJson.includes(`"value":"pq${qi}-o${oi}"`), `option value pq${qi}-o${oi} unmutated`);
      }
    }
  }
  // Error-update path on the same 6x20.
  const errCard = mk(true, '请回答所有问题后再提交');
  assert.equal(fitsFeishuCardBudget(errCard.card), true, `error 6x20 must fit: ${cardByteLength(errCard.card)} bytes`);
  assert.ok(errCard.cardJson.includes('提交未成功'), 'error banner survives');
  assert.ok(errCard.cardJson.includes('input_form') && errCard.cardJson.includes('input_cancel'), 'buttons survive error path');
});

test('Codex probe: 1x100 60-emoji option labels cap the select at 20 and keep exact values', () => {
  const card = buildInputCard({
    inputId: 'inp-probe-1x100',
    threadId: 't-1',
    threadTitle: '海量emoji',
    title: '海量emoji',
    questions: [{
      id: 'hq',
      question: '请从海量选项中选择',
      options: Array.from({ length: 100 }, (_, oi) => ({
        value: `ho-${oi}`,
        label: `🎯选项标签第${oi}项📌这是一个很长很长的标签🚀`,
      })),
    }],
  });
  assert.equal(fitsFeishuCardBudget(card.card), true, `1x100 emoji must fit: ${cardByteLength(card.card)} bytes`);
  assert.ok(card.cardJson.includes('input_form') && card.cardJson.includes('input_cancel'), 'buttons survive');
  assert.equal((card.cardJson.match(/"value":"ho-\d+"/g) || []).length, 20, 'select offers exactly 20 options');
  for (let oi = 0; oi < 20; oi += 1) {
    assert.ok(card.cardJson.includes(`"value":"ho-${oi}"`), `option value ho-${oi} unmutated`);
  }
  for (let oi = 20; oi < 100; oi += 1) {
    assert.ok(!card.cardJson.includes(`"value":"ho-${oi}"`), `option value ho-${oi} stays out of the select`);
  }
  assert.ok(collectMarkdownText(card.card.body.elements).includes('仅展示前 20 项'), 'the truncation note is visible');
});

test('Codex probe: plan + 6x40 form over budget keeps a visible plan snippet + form + buttons', () => {
  // A 6-column x 101-row plan table (expands past the component budget) plus a
  // 6x40 long-option form: the full card genuinely overflows 28 KB, so the
  // degradation ladder runs and PLANMARK must stay visible.
  const rows = Array.from({ length: 101 }, (_, i) => `| ${i + 1} | 值${i} | 备注${i} | 数据${i} | 说明${i} | 其他${i} |`).join('\n');
  const plan = 'PLANMARK 迁移计划：\n\n| a | b | c | d | e | f |\n| --- | --- | --- | --- | --- | --- |\n' + rows;
  const card = buildInputCard({
    inputId: 'inp-plan-over',
    threadId: 't-1',
    threadTitle: '计划加表单',
    title: '计划加表单',
    kind: 'plan',
    plan,
    questions: Array.from({ length: 6 }, (_, qi) => ({
      id: `pq${qi}`,
      question: `第 ${qi + 1} 题：请选择`,
      options: Array.from({ length: 40 }, (_, oi) => ({
        value: `pq${qi}-o${oi}`,
        label: `选项标签第${qi}题第${oi}项这是一个六十个字符的非常长的标签`,
        description: `选项${oi}的详细说明文字内容`,
      })),
    })),
  });
  assert.equal(fitsFeishuCardBudget(card.card), true, `plan+form must fit: ${cardByteLength(card.card)} bytes`);
  const text = collectMarkdownText(card.card.body.elements);
  assert.ok(text.includes('PLANMARK'), 'the plan subject never vanishes');
  assert.ok(card.card.body.elements.some(el => el.tag === 'form'), 'the form stays');
  assert.ok(card.cardJson.includes('input_form') && card.cardJson.includes('input_cancel'), 'buttons stay');
});

test('Codex probe: single-question form (multiple / >4 options / free-text) keeps its form controls', () => {
  // P1-1/P2-4: isForm must match every card entering the form branch, not just multi-question ones.
  const multi = buildInputCard({
    inputId: 'inp-single-multi',
    threadId: 't-1',
    threadTitle: '单题多选',
    title: '单题多选',
    questions: [{
      id: 'sm', question: '可多选吗？', multiple: true,
      options: Array.from({ length: 8 }, (_, i) => ({ value: `sm-${i}`, label: `选项${i}`, description: `说明${i}` })),
    }],
  });
  assert.equal(fitsFeishuCardBudget(multi.card), true);
  assert.ok(multi.cardJson.includes('multi_select_static'), 'multiple-select control survives');
  assert.ok(multi.cardJson.includes('input_form') && multi.cardJson.includes('input_cancel'), 'buttons survive');
  assert.ok(multi.cardJson.includes('说明0'), 'option description renders in the full form card');

  const free = buildInputCard({
    inputId: 'inp-single-free',
    threadId: 't-1',
    threadTitle: '单题自由输入',
    title: '单题自由输入',
    questions: [{ id: 'sf', question: '请输入回答', options: [] }],
  });
  assert.equal(fitsFeishuCardBudget(free.card), true);
  assert.ok(free.cardJson.includes('input_form') && free.cardJson.includes('input_cancel'), 'free-text form keeps its buttons');
});

test('a normal form card renders option descriptions', () => {
  const card = buildInputCard({
    inputId: 'inp-desc-form',
    threadId: 't-1',
    threadTitle: '带描述表单',
    title: '带描述表单',
    questions: [
      { id: 'dq1', question: '第一题', options: [{ value: 'a', label: '选项甲', description: '这是选项甲的详细说明' }, { value: 'b', label: '选项乙' }] },
      { id: 'dq2', question: '第二题', multiple: true, options: [{ value: 'c', label: '选项丙', description: '这是选项丙的详细说明' }] },
    ],
  });
  assert.equal(fitsFeishuCardBudget(card.card), true);
  assert.ok(card.cardJson.includes('这是选项甲的详细说明'), 'single-select option description renders');
  assert.ok(card.cardJson.includes('这是选项丙的详细说明'), 'multi-select option description renders');
});

test('approval degradation keeps the command summary visible exactly once with all buttons', () => {
  // Codex Round 3 fixtures: a large approvalId pushes the card past 28 KB even with a
  // short summary, forcing tier > 0. The degraded summary must show the actual
  // command/marker text (never an empty or wrapper-only code fence) exactly once.
  const uniqueMarker = 'UNIQUE_MARKER_' + 'x'.repeat(100);
  const shortSummary = { command: uniqueMarker + ' deploy --prod' };
  // One marker-valued field plus padding so exactly one marker survives the clip.
  const longSummary: Record<string, unknown> = { only_field: uniqueMarker + ' deploy --prod' };
  for (let i = 0; i < 40; i += 1) longSummary[`pad_${i}`] = 'p'.repeat(100);
  const fixtures: Array<{ approvalId: string; toolCall: Record<string, unknown>; label: string }> = [
    { approvalId: 'a'.repeat(13_670), toolCall: shortSummary, label: 'short summary, id 13,670' },
    { approvalId: 'a'.repeat(13_740), toolCall: shortSummary, label: 'short summary, id 13,740' },
    { approvalId: 'a'.repeat(13_200), toolCall: longSummary, label: 'long summary, id 13,200' },
  ];
  for (const fixture of fixtures) {
    const card = buildApprovalCard({
      approvalId: fixture.approvalId,
      threadId: 't-1',
      threadTitle: '大审批',
      title: 'Run long script',
      toolCall: fixture.toolCall,
      options: [
        { optionId: 'allow', name: 'Allow', kind: 'allow_once' },
        { optionId: 'reject', name: 'Reject', kind: 'reject_once' },
      ],
    });
    assert.ok(card.tier > 0, `${fixture.label}: degradation must run (tier ${card.tier})`);
    assert.equal(fitsFeishuCardBudget(card.card), true, `${fixture.label}: ${cardByteLength(card.card)} bytes must fit`);
    const text = collectMarkdownText(card.card.body.elements);
    // The 13,740-id fixture leaves under 90 bytes beside the approval buttons, so no
    // body can physically fit — assert buttons only there. Where a body fits, the
    // command/marker must appear exactly once and never as an empty code fence.
    if (fixture.approvalId.length < 13_700) {
      const occurrences = text.split(uniqueMarker).length - 1;
      assert.equal(occurrences, 1, `${fixture.label}: the command/marker must appear exactly once, found ${occurrences}`);
      assert.ok(
        !text.replace(/\s+/g, ' ').includes('``` ```') && !/```\n\s*\n```/.test(text),
        `${fixture.label}: never an empty closed code fence`,
      );
    }
    assert.deepEqual(
      collectCallbackValues(card.card.body.elements).filter(v => v.a === 'approval').map(v => v.opt).sort(),
      ['allow', 'reject'],
      `${fixture.label}: approval buttons with exact optionIds survive`,
    );
    assert.ok(
      collectCallbackValues(card.card.body.elements).every(v => typeof v.id === 'string' && v.id.length === fixture.approvalId.length),
      `${fixture.label}: callback ids keep the exact approvalId`,
    );
  }
});

test('approval cards offer only the shared first-six choices and keep the reply guide aligned', () => {
  const options = Array.from({ length: 8 }, (_, idx) => ({
    optionId: `opt-${idx + 1}`,
    name: `Choice ${idx + 1}`,
    kind: idx === 0 ? 'allow_once' : idx === 7 ? 'reject_once' : 'allow_always',
  }));
  const card = buildApprovalCard({
    approvalId: 'appr-eight',
    threadId: 't-1',
    threadTitle: '多选项审批',
    title: 'Choose one',
    toolCall: { rawInput: { command: 'npm test' } },
    options,
  });
  assert.equal(fitsFeishuCardBudget(card.card), true, `eight-option approval must fit: ${cardByteLength(card.card)} bytes`);
  assert.deepEqual(
    collectCallbackValues(card.card.body.elements).filter(v => v.a === 'approval').map(v => v.opt).sort(),
    options.slice(0, 6).map(option => option.optionId).sort(),
    'the card offers exactly the six approval choices that callback validation accepts',
  );
  for (const option of options.slice(0, 6)) {
    assert.ok(card.cardJson.includes(option.name), `option ${option.name} must render in the card`);
    assert.ok(card.fallbackMarkdown.includes(`${option.optionId.slice(-1)}. ${option.name}`), `option ${option.optionId} must appear in the fallback reply guide`);
  }
  assert.equal(card.cardJson.includes('Choice 7'), false, 'choices beyond six are not offered as dead buttons');
  assert.equal(card.fallbackMarkdown.includes('Choice 7'), false, 'the reply guide only lists offered choices');
});

test('renderMarkdownElements keeps 4-space-indented code blocks and setext headings as Markdown', () => {
  const indentedCode = [
    '说明：',
    '',
    '    ---',
    '    | A | B |',
    '    | --- | --- |',
    '    | 1 | 2 |',
    '',
    '结束。',
  ].join('\n');
  const codeEls = renderMarkdownElements(indentedCode);
  assert.equal(codeEls.filter(el => el.tag === 'hr').length, 0, 'an indented --- is code, not a top-level hr');
  assert.equal(codeEls.filter(el => el.tag === 'table').length, 0, 'an indented table is code, not a top-level table');
  assert.equal(codeEls.length, 1);
  assert.equal(codeEls[0].tag, 'markdown');
  assert.ok(String(codeEls[0].content).includes('    ---'));
  assert.ok(String(codeEls[0].content).includes('    | --- | --- |'));

  const indentedTable = ['    | A | B |', '    | --- | --- |', '    | 1 | 2 |'].join('\n');
  const indentedTableEls = renderMarkdownElements(indentedTable);
  assert.equal(indentedTableEls.length, 1);
  assert.equal(indentedTableEls[0].tag, 'markdown');

  for (const underline of ['---', '===', '  ---', '  ===']) {
    const headingEls = renderMarkdownElements(`Heading\n${underline}\n\nBody`);
    assert.equal(headingEls.filter(el => el.tag === 'hr').length, 0, `setext underline ${JSON.stringify(underline)} must not become hr`);
    assert.equal(headingEls.filter(el => el.tag === 'table').length, 0, `setext underline ${JSON.stringify(underline)} must not become a table`);
    assert.equal(headingEls.length, 1);
    assert.equal(headingEls[0].tag, 'markdown');
    assert.ok(String(headingEls[0].content).includes(`Heading\n${underline}`));
  }

  // A real top-level thematic break after a blank line still becomes a native hr.
  const realHr = renderMarkdownElements('Above\n\n---\n\nBelow');
  assert.equal(realHr.filter(el => el.tag === 'hr').length, 1);
});

test('renderMarkdownElements treats space-plus-tab indentation as an indented code block', () => {
  for (const indent of [' \t', '  \t', '   \t']) {
    const indented = [
      '说明：',
      '',
      `${indent}---`,
      `${indent}| A | B |`,
      `${indent}| --- | --- |`,
      `${indent}| 1 | 2 |`,
      '',
      '结束。',
    ].join('\n');
    const els = renderMarkdownElements(indented);
    assert.equal(els.filter(el => el.tag === 'hr').length, 0, `space-plus-tab ${JSON.stringify(indent)} --- must stay code`);
    assert.equal(els.filter(el => el.tag === 'table').length, 0, `space-plus-tab ${JSON.stringify(indent)} table must stay code`);
    assert.equal(els.length, 1);
    assert.equal(els[0].tag, 'markdown');
    assert.ok(String(els[0].content).includes(`${indent}---`));
    assert.ok(String(els[0].content).includes(`${indent}| --- | --- |`));
  }
});

test('renderMarkdownElements keeps list-contained setext headings and thematic breaks as Markdown', () => {
  const markdown = [
    '- Heading',
    '  ---',
    '',
    '1. Ordered Heading',
    '   ---',
    '',
    '- item',
    '  ***',
    '',
    'Outside',
    '',
    '---',
    '',
    'After',
  ].join('\n');
  const els = renderMarkdownElements(markdown);
  assert.equal(els.filter(el => el.tag === 'hr').length, 1, 'only the top-level thematic break becomes a native hr');
  const text = els.filter(el => el.tag === 'markdown').map(el => String(el.content)).join('\n');
  assert.ok(text.includes('- Heading\n  ---'), 'a list-contained setext heading stays Markdown');
  assert.ok(text.includes('1. Ordered Heading\n   ---'), 'an ordered-list setext heading stays Markdown');
  assert.ok(text.includes('- item\n  ***'), 'a list-contained thematic break stays Markdown');
});

test('a >6-question card keeps the question list when the body degrades to plain Markdown', () => {
  const questions = Array.from({ length: 9 }, (_, idx) => ({
    id: `q${idx}`,
    question: `第 ${idx + 1} 题内容`,
    options: [{ value: `v${idx}`, label: `选项${idx}` }],
  }));
  const card = buildInputCard({
    inputId: 'inp-many-degrade',
    threadId: 't-1',
    threadTitle: '多问题降级',
    title: '多问题计划',
    kind: 'plan',
    // The expanded 6-column table overflows the component budget and forces the plain-body fallback.
    plan: reviewerPlanMarkdown(),
    questions,
  });
  assert.equal(fitsFeishuCardBudget(card.card), true, `card must fit: ${cardByteLength(card.card)} bytes`);
  assert.ok(card.tier >= 1, 'the expanded plan table forces a body fallback');
  const text = collectMarkdownText(card.card.body.elements);
  assert.ok(text.includes('共有 9 个待回答问题'), 'the clipped notice survives the fallback');
  for (let idx = 1; idx <= 9; idx += 1) {
    assert.ok(text.includes(`第 ${idx} 题内容`), `question ${idx} must survive the degraded body`);
  }
});

test('a 500-option card caps its select at 20 options and fits the full card', () => {
  const input = buildInputCard({
    inputId: 'inp-500-options',
    threadId: 't-1',
    threadTitle: '海量选项',
    title: '海量选项',
    questions: [{
      id: 'q500',
      question: '请选择一项',
      options: Array.from({ length: 500 }, (_, idx) => ({ value: `v-${idx}`, label: `选项${idx}` })),
    }],
  });
  assert.equal(fitsFeishuCardBudget(input.card), true, `500-option input must fit: ${cardByteLength(input.card)} bytes, ${countCardComponents(input.card.body.elements)} components`);
  assert.ok(cardByteLength(input.card) <= FEISHU_CARD_MAX_BYTES);
  assert.ok(countCardComponents(input.card.body.elements) <= FEISHU_CARD_MAX_COMPONENTS);
  // The 20-option select cap keeps the form inside budget at the full tier.
  assert.equal(input.tier, 0);
  assert.equal((input.cardJson.match(/"value":"v-\d+"/g) || []).length, 20, 'select offers exactly 20 options');
  assert.ok(collectMarkdownText(input.card.body.elements).includes('仅展示前 20 项'), 'the truncation note is visible');

  const approval = buildApprovalCard({
    approvalId: 'appr-500-options',
    threadId: 't-1',
    threadTitle: '海量审批',
    title: 'Choose one',
    options: Array.from({ length: 500 }, (_, idx) => ({
      optionId: `a-${idx}`,
      name: `Choice ${idx}`,
      kind: idx === 499 ? 'reject_once' : 'allow_once',
    })),
  });
  assert.equal(fitsFeishuCardBudget(approval.card), true, `500-option approval must fit: ${cardByteLength(approval.card)} bytes, ${countCardComponents(approval.card.body.elements)} components`);
  // The shared approvalCardOptions cap keeps the card at the full tier with the six
  // choices callback validation accepts, instead of an oversize payload.
  assert.equal(approval.tier, 0);
  assert.deepEqual(
    collectCallbackValues(approval.card.body.elements).filter(v => v.a === 'approval').map(v => v.opt),
    Array.from({ length: 6 }, (_, idx) => `a-${idx}`),
  );
  assert.ok(approval.fallbackMarkdown.includes('6. Choice 5'), 'the reply guide lists the offered choices');
  assert.equal(approval.fallbackMarkdown.includes('Choice 6'), false, 'unoffered choices are not listed in the reply guide');
});

test('oversize option lists keep the cancel and open-in-LoopX actions in the minimal fallback', () => {
  const threadUrl = 'https://example.invalid/#/thread/many-options';
  const input = buildInputCard({
    inputId: 'inp-500-actions',
    threadId: 't-1',
    threadTitle: '海量选项',
    title: '海量选项',
    threadUrl,
    questions: [{
      id: 'q500-actions',
      question: '请选择一项',
      options: Array.from({ length: 500 }, (_, idx) => ({ value: `v-${idx}`, label: `选项${idx}` })),
    }],
  });
  assert.equal(fitsFeishuCardBudget(input.card), true, `500-option input must fit: ${cardByteLength(input.card)} bytes`);
  assert.ok(collectCallbackValues(input.card.body.elements).some(value => value.a === 'input_cancel'), 'the cancel action survives the minimal fallback');
  assert.ok(input.cardJson.includes('"type":"open_url"') && input.cardJson.includes(threadUrl), 'the supplied open-in-LoopX link survives the minimal fallback');

  const approval = buildApprovalCard({
    approvalId: 'appr-500-actions',
    threadId: 't-1',
    threadTitle: '海量审批',
    title: 'Choose one',
    threadUrl,
    options: Array.from({ length: 500 }, (_, idx) => ({
      optionId: `a-${idx}`,
      name: `Choice ${idx}`,
      kind: 'allow_once',
    })),
  });
  assert.equal(fitsFeishuCardBudget(approval.card), true, `500-option approval must fit: ${cardByteLength(approval.card)} bytes`);
  assert.ok(approval.cardJson.includes('"type":"open_url"') && approval.cardJson.includes(threadUrl), 'the open-in-LoopX link survives the approval minimal fallback');
});

test('compressed form keeps every option label distinguishable for shared-prefix choices', () => {
  const sharedPrefix = '华东区域生产服务发布目标环境'.repeat(2);
  const options = Array.from({ length: 40 }, (_, idx) => ({
    value: `v${idx}`,
    label: `${sharedPrefix}-${idx}`,
  }));
  const card = buildInputCard({
    inputId: 'inp-shared-prefix',
    threadId: 't-1',
    threadTitle: '环境发布',
    title: '环境发布',
    questions: Array.from({ length: 6 }, (_, qi) => ({
      id: `sp${qi}`,
      question: `第 ${qi + 1} 题：请选择目标环境`,
      options,
    })),
  });
  assert.equal(fitsFeishuCardBudget(card.card), true, `shared-prefix 6x40 form must fit: ${cardByteLength(card.card)} bytes`);
  const callbacks = collectCallbackValues(card.card.body.elements);
  assert.ok(callbacks.some(value => value.a === 'input_form'), 'submit_form survives');
  assert.ok(callbacks.some(value => value.a === 'input_cancel'), 'cancel survives');

  const selects: Array<Array<{ text: { content: string }; value: string }>> = [];
  const walk = (els: readonly Record<string, unknown>[]): void => {
    for (const el of els) {
      if (Array.isArray(el.elements)) walk(el.elements as Record<string, unknown>[]);
      if (Array.isArray(el.columns)) walk(el.columns as Record<string, unknown>[]);
      if ((el.tag === 'select_static' || el.tag === 'multi_select_static') && Array.isArray(el.options)) {
        selects.push(el.options as Array<{ text: { content: string }; value: string }>);
      }
    }
  };
  walk(card.card.body.elements);
  assert.equal(selects.length, 6, 'all six select controls survive');
  for (const select of selects) {
    assert.equal(select.length, 20, 'select offers the Feishu 20-option cap');
    const contents = select.map(option => option.text.content);
    assert.equal(new Set(contents).size, 20, `option labels must stay distinguishable: ${contents.join(' | ')}`);
    for (const option of select) {
      assert.ok(option.text.content.includes(option.value.slice(1)), `label ${option.text.content} must distinguish ${option.value}`);
      assert.ok(option.value.startsWith('v'), 'exact callback value preserved');
    }
  }
  assert.ok(collectMarkdownText(card.card.body.elements).includes('仅展示前 20 项'), 'the truncation note is visible');
});

test('identical option labels fall back to web completion with cancel instead of an ambiguous form', () => {
  const card = buildInputCard({
    inputId: 'inp-ambiguous',
    threadId: 't-1',
    threadTitle: '环境选择',
    title: '环境选择',
    questions: [
      {
        id: 'amb0',
        question: '选择目标环境',
        options: [
          { value: 'prod', label: '目标环境' },
          { value: 'staging', label: '目标环境' },
        ],
      },
      {
        id: 'amb1',
        question: '选择区域',
        options: [
          { value: 'cn', label: '华东' },
          { value: 'us', label: '美西' },
        ],
      },
    ],
  });
  assert.equal(fitsFeishuCardBudget(card.card), true, `web fallback must fit: ${cardByteLength(card.card)} bytes`);
  const callbacks = collectCallbackValues(card.card.body.elements);
  assert.ok(!callbacks.some(value => value.a === 'input_form'), 'ambiguous labels must not ship a submit button');
  assert.ok(!card.cardJson.includes('"select_static"'), 'ambiguous labels must not ship a select control');
  const text = collectMarkdownText(card.card.body.elements);
  assert.ok(text.includes('选项标签无法区分'), 'web completion notice explains the fallback');
  assert.ok(text.includes('请前往 LoopX 网页端完成提交'), 'web completion guidance is visible');
  assert.ok(callbacks.some(value => value.a === 'input_cancel'), 'cancel action stays on the web fallback');
});

test('buildNoticeCard degrades oversized native tables within budget while keeping the link', () => {
  const rows = Array.from({ length: 120 }, (_, i) => `| ${i + 1} | 值${i} | 备注${i} | 数据${i} | 说明${i} | 其他${i} |`).join('\n');
  const body = '提示摘要\n\n| a | b | c | d | e | f |\n| --- | --- | --- | --- | --- | --- |\n' + rows;
  const card = buildNoticeCard({
    title: '长提示',
    body,
    level: 'info',
    tag: '提示',
    threadUrl: 'https://example.invalid/#/thread/notice',
  });
  assert.equal(
    fitsFeishuCardBudget(card.card),
    true,
    `notice card must fit: ${cardByteLength(card.card)} bytes, ${countCardComponents(card.card.body.elements)} components`,
  );
  assert.ok(card.tier >= 1, 'expanded native table must engage a fallback tier');
  assert.ok(card.cardJson.includes('"type":"open_url"') && card.cardJson.includes('https://example.invalid/#/thread/notice'), 'the open-in-LoopX link survives');
  const text = collectMarkdownText(card.card.body.elements);
  assert.ok(text.includes('提示摘要') || card.cardJson.includes('提示摘要'), 'the notice lead stays visible');
});

test('approval degradation with an empty summary keeps the action title exactly once', () => {
  const actionTitle = '部署到生产环境并重启服务';
  const card = buildApprovalCard({
    approvalId: 'b'.repeat(13_670),
    threadId: 't-1',
    threadTitle: '空摘要审批',
    title: actionTitle,
    toolCall: {},
    options: [
      { optionId: 'allow', name: 'Allow', kind: 'allow_once' },
      { optionId: 'reject', name: 'Reject', kind: 'reject_once' },
    ],
  });
  assert.ok(card.tier > 0, 'large approval id forces degradation');
  assert.equal(fitsFeishuCardBudget(card.card), true);
  const text = collectMarkdownText(card.card.body.elements);
  const occurrences = text.split(actionTitle).length - 1;
  assert.equal(occurrences, 1, `action title must appear once in degraded body, found ${occurrences}`);
});

test('form prompts clip the raw question before wrapping it in bold markers', () => {
  const longQuestion = '请从下面的候选方案中选择最符合当前上线窗口的一项并说明理由：' + '细节说明'.repeat(60);
  const card = buildInputCard({
    inputId: 'inp-prompt-clip',
    threadId: 't-1',
    threadTitle: '长题干',
    title: '长题干',
    questions: Array.from({ length: 6 }, (_, qi) => ({
      id: `lc${qi}`,
      question: `${qi + 1}) ${longQuestion}`,
      options: Array.from({ length: 20 }, (_, oi) => ({
        value: `lc${qi}-o${oi}`,
        label: `第${qi}题选项${oi}这是一个六十个字符的非常非常长的选项标签文本用来触发压缩`,
        description: `说明${qi}-${oi}`,
      })),
    })),
  });
  assert.equal(fitsFeishuCardBudget(card.card), true);
  const md = collectMarkdownText(card.card.body.elements);
  for (const line of md.split('\n')) {
    if (!line.startsWith('**')) continue;
    assert.ok(/^\*\*[^*]+\*\*$/.test(line), `bold prompt stays well-formed: ${line}`);
  }
});


test('single-choice row-split ordinals match text replies and duplicate labels stay distinct', () => {
  const described = buildInputCard({
    inputId: 'inp-row-split-reply',
    threadId: 't-1',
    threadTitle: '方案选择',
    title: '选择方案',
    questions: [{
      id: 'q1',
      question: '选择方案',
      options: [
        { value: 'a', label: '方案甲', description: '详细说明甲' },
        { value: 'b', label: '方案乙', description: '详细说明乙' },
      ],
    }],
  });
  assert.ok(described.cardJson.includes('"content":"选 1"'), 'row-split buttons use ASCII ordinals');
  assert.ok(described.cardJson.includes('"content":"选 2"'));
  assert.equal(described.cardJson.includes('①'), false, 'circled ordinals are gone');
  const question = {
    id: 'q1',
    question: '选择方案',
    freeText: true,
    options: [
      { value: 'a', label: '方案甲', description: '详细说明甲' },
      { value: 'b', label: '方案乙', description: '详细说明乙' },
    ],
  };
  for (const [reply, expected] of [
    ['1', 'a'],
    ['选 1', 'a'],
    ['①', 'a'],
    ['1 方案甲', 'a'],
    ['选 2', 'b'],
    ['②', 'b'],
    ['2. 方案乙', 'b'],
  ] as const) {
    const parsed = parseInputTextReply(reply, [question], true);
    assert.ok(parsed && !('cancelled' in parsed) && !('error' in parsed), `reply ${reply} must parse`);
    assert.deepEqual(parsed.answers.q1, [expected], `reply ${reply}`);
  }

  // Numeric internal values must never shadow the visible ordinal reply.
  const numericValueQuestion = {
    id: 'qv',
    question: '选择',
    freeText: true,
    options: [
      { value: 'alpha', label: 'Alpha' },
      { value: '1', label: 'Beta' },
    ],
  };
  for (const [reply, expected] of [['1', 'alpha'], ['2', '1'], ['1 Alpha', 'alpha'], ['2 Beta', '1']] as const) {
    const parsed = parseInputTextReply(reply, [numericValueQuestion], true);
    assert.ok(parsed && !('cancelled' in parsed) && !('error' in parsed), `numeric reply ${reply} must parse`);
    assert.deepEqual(parsed.answers.qv, [expected], `numeric reply ${reply}`);
  }

  const multiQuestion = {
    id: 'qm',
    question: '多选',
    multiple: true,
    options: [
      { value: 'a', label: 'Alpha' },
      { value: 'b', label: 'Beta' },
    ],
  };
  const multiParsed = parseInputTextReply('1. Beta', [multiQuestion], true);
  assert.ok(multiParsed && !('cancelled' in multiParsed) && !('error' in multiParsed));
  assert.deepEqual(multiParsed.answers.qm, ['b'], 'copied ordinal-label text resolves one option instead of two');

  const multiCases = [
    {
      name: 'letter values',
      question: {
        id: 'ql',
        question: '多选',
        multiple: true,
        options: [
          { value: 'a', label: '测试' },
          { value: 'b', label: '预发' },
        ],
      },
      expected: ['a', 'b'],
      single: { reply: '2. 预发', expected: ['b'] },
    },
    {
      name: 'numeric values',
      question: {
        id: 'qn',
        question: '多选',
        multiple: true,
        options: [
          { value: '1', label: '测试' },
          { value: '2', label: '预发' },
        ],
      },
      expected: ['1', '2'],
      single: { reply: '2. 预发', expected: ['2'] },
    },
  ] as const;
  for (const multiCase of multiCases) {
    for (const reply of ['1 2', '1,2', '1，2', '1、2'] as const) {
      const parsed = parseInputTextReply(reply, [multiCase.question], true);
      assert.ok(parsed && !('cancelled' in parsed) && !('error' in parsed), `${multiCase.name} reply ${reply} must parse`);
      assert.deepEqual(parsed.answers[multiCase.question.id], multiCase.expected, `${multiCase.name} reply ${reply}`);
    }
    const copied = parseInputTextReply(multiCase.single.reply, [multiCase.question], true);
    assert.ok(copied && !('cancelled' in copied) && !('error' in copied), `${multiCase.name} copied line must parse`);
    assert.deepEqual(copied.answers[multiCase.question.id], multiCase.single.expected, `${multiCase.name} copied line`);
  }

  const duplicate = buildInputCard({
    inputId: 'inp-dup-labels',
    threadId: 't-1',
    threadTitle: '重复标签',
    title: '重复标签',
    questions: [{
      id: 'qd',
      question: '确认吗？',
      options: [
        { value: 'yes-a', label: '是' },
        { value: 'yes-b', label: '是' },
      ],
    }],
  });
  assert.ok(duplicate.cardJson.includes('"content":"1. 是"'), 'duplicate labels get ordinals');
  assert.ok(duplicate.cardJson.includes('"content":"2. 是"'));

  const masked = buildInputCard({
    inputId: 'inp-masked-dup',
    threadId: 't-1',
    threadTitle: '邮箱标签',
    title: '邮箱标签',
    questions: [{
      id: 'qem',
      question: '选择联系人',
      options: [
        { value: 'alice', label: 'alice@example.com' },
        { value: 'bob', label: 'bob@example.com' },
      ],
    }],
  });
  assert.ok(masked.cardJson.includes('"content":"1. [email]"'), 'labels identical after masking still get ordinals');
  assert.ok(masked.cardJson.includes('"content":"2. [email]"'));

  const approvalOptions = [
    { optionId: 'opt-1', name: '是', kind: 'allow_once' },
    { optionId: 'opt-2', name: '是', kind: 'reject_once' },
  ];
  const approvalCard = buildApprovalCard({
    approvalId: 'appr-dup-label',
    threadId: 't-1',
    threadTitle: '重复审批',
    title: '确认操作',
    options: approvalOptions,
  });
  assert.ok(approvalCard.cardJson.includes('"content":"1. 是"'));
  assert.ok(approvalCard.cardJson.includes('"content":"2. 是"'));
  const first = matchApprovalTextReply('1. 是', approvalOptions, true);
  const second = matchApprovalTextReply('2. 是', approvalOptions, true);
  assert.deepEqual(first?.decision, { optionId: 'opt-1' });
  assert.deepEqual(second?.decision, { optionId: 'opt-2' });
});

test('renderMarkdownElements keeps tables inside list items as Markdown', () => {
  const markdown = '- 列表项\n\n  | 名称 | 值 |\n  | --- | --- |\n  | a | 1 |';
  const elements = renderMarkdownElements(markdown);
  assert.equal(elements.some(el => el.tag === 'table'), false, 'list-nested table stays out of native tables');
  assert.ok(elements.some(el => el.tag === 'markdown' && String(el.content).includes('| 名称 | 值 |')));
});

test('ambiguous option labels in a plan form keep a plan snippet in the web fallback', () => {
  const plan = 'PLAN_AMBIG 迁移计划：先灰度，再全量。';
  const card = buildInputCard({
    inputId: 'inp-ambiguous-plan',
    threadId: 't-1',
    threadTitle: '计划歧义',
    title: '计划歧义',
    kind: 'plan',
    plan,
    questions: [{
      id: 'qa',
      question: '请选择方案',
      multiple: true,
      options: [
        { value: 'a', label: '相同' },
        { value: 'b', label: '相同' },
      ],
    }],
  });
  assert.equal(fitsFeishuCardBudget(card.card), true);
  const text = collectMarkdownText(card.card.body.elements);
  assert.ok(text.includes('PLAN_AMBIG'), 'the plan snippet survives the ambiguous-label fallback');
  assert.ok(card.cardJson.includes('选项标签无法区分'));
  assert.equal(card.cardJson.includes('select_static'), false);
});
