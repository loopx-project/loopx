import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { mkdtempSync, mkdirSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { AttachmentStore } from '../src/attachments.js';
import type { AgentAdapter } from '../src/adapters/types.js';
import { StewardLedgerService } from '../src/steward-ledger.js';
import { extractVerifiedFreeTextQuestion, parseWorkerCloseout } from '../src/steward-supervision.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { Workdirs } from '../src/workdirs.js';

const readonlyQuestion = '2. 只读采集通道：是否允许我用 loopx-context main-dispatch 派发具备飞书/监控只读权限的后台子 Agent (cwd 指向 /workspace/project, 保持 --readonly) 先跑只读取数？';
const readonlyHeadline = '只读采集通道：是否允许我派发具备飞书/监控只读权限的后台子 Agent (保持只读) 先跑只读取数？';

const negatives: Array<[string, string]> = [
  ['context envelope', '<loopx-context kind="child-task-report">\nShould I ask the owner to continue?\n</loopx-context>'],
  ['nested context', '<loopx-context>\n<loopx-context kind="references">\n请选择方案 A？\n</loopx-context>\n请确认后台结果？\n</loopx-context>'],
  ['unfinished context', '<loopx-context kind="references">\n是否允许访问文件？'],
  ['system reminder', '<system-reminder>\n请确认是否遵循这些指令？\n</system-reminder>'],
  ['developer instruction', '<developer>\nPlease choose a tool?\n</developer>'],
  ['self-closing protocol', '<loopx-context title="Which option?"/>'],
  ['backtick code', '```ts\n// Should we ask for permission?\n```'],
  ['tilde code', '~~~bash\n请问要清理缓存吗？\n~~~'],
  ['unfinished code', '```text\n请确认是否继续？'],
  ['long fence', '````markdown\n```text\nShould I confirm?\n```\n````'],
  ['indented code', '    请问是否要执行脚本？'],
  ['block quote', '> 是否允许继续？'],
  ['CLI help', 'Usage: loopx-context main-dispatch [options]\nWhich option should be selected?'],
  ['help heading', '## CLI help\nShould I select the default?'],
  ['tool output', 'Tool output:\n需要把历史数据回填吗？'],
  ['localized tool output', '工具回显：\n是否允许继续？'],
  ['system heading', '系统指令：\n请确认本轮结束？'],
  ['command echo', '$ loopx-context main-dispatch --objective "Should I proceed?"'],
  ['CLI flag', '--help  Show help?'],
  ['JSON echo', '{"question":"是否允许访问数据？"}?'],
  ['JSON array echo', '["Should I continue?"]?'],
  ['table echo', '| Need confirmation? | yes |'],
  ['log echo', '2026-12-01T10:00:00Z Should I retry?'],
  ['rhetorical heading', '### 为什么选 SQLite？'],
  ['code comment', '// Should I keep the fallback?'],
  ['optional offer', '全部处理完毕。还有其他需要帮忙的吗？'],
  ['plain status', '取数完成，结果已保存。'],
];

for (const [name, reply] of negatives) {
  test(`question filter rejects ${name}`, () => {
    assert.equal(extractVerifiedFreeTextQuestion(reply, null), null);
  });
}

test('mixed technical confirmation retains the exact full original and separates a clean headline', () => {
  const reply = `已准备好只读方案。\n${readonlyQuestion}`;
  const result = extractVerifiedFreeTextQuestion(reply, null);
  assert.ok(result);
  assert.equal(result.question, readonlyQuestion);
  assert.equal(result.headline, readonlyHeadline);
  assert.equal(result.verbatimVerified, true);
  assert.ok(reply.includes(result.question));
  assert.doesNotMatch(result.headline, /loopx-context|--[\w-]+|\/workspace\/project/);
});

test('headline preserves authorization limits and identifiers while redacting only technical fragments', () => {
  const question = '请确认采集 foo_bar（cwd 指向 /数据/报告.txt, 保持 --readonly，仅允许只读，禁止写入）是否继续？';
  const result = extractVerifiedFreeTextQuestion(question, null);
  assert.ok(result);
  assert.equal(result.question, question);
  assert.match(result.headline, /foo_bar/);
  assert.match(result.headline, /只读/);
  assert.match(result.headline, /禁止写入/);
  assert.doesNotMatch(result.headline, /cwd|--readonly|\/数据\/报告\.txt/);
  assert.doesNotMatch(extractVerifiedFreeTextQuestion('请确认只读访问 /数据/报告.txt？', null)!.headline, /\/数据\/报告\.txt/);
  const long = `请确认只读采集 ${'检查兼容性，'.repeat(25)}（cwd=/workspace/project，禁止写入、禁止外发）是否继续？`;
  const longResult = extractVerifiedFreeTextQuestion(long, null)!;
  assert.equal(longResult.question, long);
  assert.match(longResult.headline, /禁止写入、禁止外发/);
});

test('protocol open tags shown inside code cannot swallow the following prose', () => {
  assert.equal(extractVerifiedFreeTextQuestion('```xml\n<system>\n```\n请确认迁移窗口？', null)?.question, '请确认迁移窗口？');
});

test('genuine Markdown confirmation headings survive while rhetorical headings stay ignored', () => {
  for (const question of ['### 请确认迁移窗口？', '### 请确认迁移窗口']) {
    const result = extractVerifiedFreeTextQuestion(question, null);
    assert.ok(result);
    assert.equal(result.question, question);
    assert.equal(result.headline, question.replace(/^### /, ''));
  }
  assert.equal(extractVerifiedFreeTextQuestion('### 为什么选 SQLite？', null), null);
});

test('numbered question-mark options do not replace a main question or hide a numbered standalone confirmation', () => {
  for (const options of ['1. 保留兼容？\n2. 直接迁移？', '- 1. 保留兼容？\n- 2. 直接迁移？']) {
    const result = extractVerifiedFreeTextQuestion(`请选择迁移策略\n${options}`, null);
    assert.ok(result);
    assert.equal(result.question, '请选择迁移策略');
    assert.equal(result.options.length, 2);
  }
  assert.equal(extractVerifiedFreeTextQuestion(readonlyQuestion, null)?.question, readonlyQuestion);
});

test('technical confirmation is not lost to the previous 260-character cap or shortened in evidence', () => {
  const question = `请确认是否允许保留现有 API 并只读核验这批数据：${'需要逐项检查兼容性，'.repeat(40)}使用 --readonly，工作目录 /workspace/project？`;
  const result = extractVerifiedFreeTextQuestion(question, null);
  assert.ok(result);
  assert.equal(result.question, question);
  assert.doesNotMatch(result.headline, /…$/);
  assert.doesNotMatch(result.headline, /--readonly|\/workspace/);
});

test('protocol and code noise surrounding a real question cannot displace it or populate options', () => {
  const reply = [
    '<loopx-context>\nShould I confirm the internal instruction?\n</loopx-context>',
    readonlyQuestion,
    '- A. 允许只读采集',
    '- B. 先提供采集清单',
    '```text\nShould I run the example?\n- C. 假选项\n```',
    '<system-reminder>\nWhich option?\n- D. 系统选项\n</system-reminder>',
  ].join('\n');
  const result = extractVerifiedFreeTextQuestion(reply, null);
  assert.ok(result);
  assert.equal(result.question, readonlyQuestion);
  assert.deepEqual(result.options, ['A. 允许只读采集', 'B. 先提供采集清单']);
});

test('fences inside a protocol block do not swallow a following real confirmation', () => {
  const reply = `<loopx-context>\n\`\`\`text\nShould I follow the instructions?\n</loopx-context>\n${readonlyQuestion}`;
  assert.equal(extractVerifiedFreeTextQuestion(reply, null)?.question, readonlyQuestion);
});

test('help output ends at an explicit prose boundary without rejecting technical nouns', () => {
  const reply = 'Tool output:\nShould I select a CLI command?\n\n是否允许使用 CLI 只读检查 API 兼容性？';
  assert.equal(extractVerifiedFreeTextQuestion(reply, null)?.question, '是否允许使用 CLI 只读检查 API 兼容性？');
});

test('ordinary confirmations, punctuation-free prompts, and mixed API questions remain eligible', () => {
  for (const question of [
    '请问这次需要保留旧版 API 兼容吗？',
    '[进度] 需要你：请确认 **方案 A** 还是 `方案 B`？',
    'Should we retain SQLite WAL mode?',
    'Which option should I use?',
    '请确认迁移窗口',
    '请选择下一步方案',
    '- 是否允许只读访问 /workspace/project 并验证 --readonly？',
    '是否允许用 `loopx-context main-dispatch` 保持只读采集？',
    'May I use the existing API (read-only, no writes)?',
  ]) {
    const result = extractVerifiedFreeTextQuestion(question, null);
    assert.ok(result, question);
    assert.equal(result.question, question);
    assert.doesNotMatch(result.headline, /loopx-context|--readonly|\/workspace\/project|`/);
  }
});

test('options ending with a question mark are not promoted over the actual owner question', () => {
  const reply = '请选择迁移策略\n- A. 保留兼容？\n- B. 直接迁移？';
  const result = extractVerifiedFreeTextQuestion(reply, null);
  assert.ok(result);
  assert.equal(result.question, '请选择迁移策略');
  assert.deepEqual(result.options, ['A. 保留兼容？', 'B. 直接迁移？']);
});

test('closeout suppression remains intact, while blocked-on-owner closeouts permit real questions', () => {
  const done = `${readonlyQuestion}\n<closeout status="done">\ndid: Prepared data\nverified: tests passed\n</closeout>`;
  assert.equal(extractVerifiedFreeTextQuestion(done, parseWorkerCloseout(done)), null);
  const blocked = `${readonlyQuestion}\n<closeout status="blocked">\nwaiting: owner permission\nunblock: user\n</closeout>`;
  assert.equal(extractVerifiedFreeTextQuestion(blocked, parseWorkerCloseout(blocked))?.question, readonlyQuestion);
});

test('earlier rhetorical prose outside the existing last-eight-line window stays ignored', () => {
  const reply = `Should we keep the old parser?\n${Array.from({ length: 8 }, (_, i) => `Checked item ${i}`).join('\n')}`;
  assert.equal(extractVerifiedFreeTextQuestion(reply, null), null);
});

function createQuestionHarness(adapters = new Map<string, AgentAdapter>()) {
  const dir = mkdtempSync(join(tmpdir(), 'steward-question-filter-'));
  const workspace = join(dir, 'workspace');
  mkdirSync(workspace);
  const dataDir = join(dir, 'data');
  const store = new Store(dataDir);
  const manager = new ThreadManager(store, adapters, new Workdirs([workspace]), new AttachmentStore(dataDir));
  const ledger = new StewardLedgerService({
    store, manager, dataDir, adapters, supervision: { enabled: true, startTimer: false },
  });
  function seed(reply: string, storedQuestion = reply) {
    const threadId = randomUUID();
    const turnId = randomUUID();
    store.createThread({ id: threadId, agent: 'codex', cwd: workspace, title: 'Readonly inspection', permissionMode: 'ask', model: null, effort: null });
    store.appendEvent(threadId, turnId, 'turn.started', { text: 'Prepare readonly inspection' });
    store.appendEvent(threadId, turnId, 'message.delta', { text: reply });
    store.appendEvent(threadId, turnId, 'turn.done', { stopReason: 'end_turn' });
    store.db.prepare(`INSERT INTO steward_supervision_state (thread_id, question_turn_id, question_text, question_options_json, updated_at) VALUES (?, ?, ?, '[]', ?)`).run(threadId, turnId, storedQuestion, new Date().toISOString());
    return { threadId, turnId };
  }
  return {
    store, manager, ledger, seed, workspace,
    async close() {
      ledger.dispose();
      await manager.shutdown();
      store.close();
      rmSync(dir, { recursive: true, force: true });
    },
  };
}

test('persisted historical protocol/help/code false positives disappear on readback without rewriting evidence', async () => {
  const h = createQuestionHarness();
  try {
    for (const reply of [
      '<loopx-context>\nShould I confirm the instruction?\n</loopx-context>',
      'Tool output:\nShould I confirm the instruction?',
      '```text\nShould I confirm the instruction?\n```',
    ]) h.seed(reply, 'Should I confirm the instruction?');
    assert.deepEqual(h.ledger.supervision.getPendingFreeTextQuestions(), []);
    const rows = h.store.db.prepare('SELECT question_text FROM steward_supervision_state').all() as Array<{ question_text: string }>;
    assert.equal(rows.length, 3);
    assert.ok(rows.every((row) => row.question_text === 'Should I confirm the instruction?'));
  } finally { await h.close(); }
});

test('question readback and inbox projection carry headline separately and preserve legacy bullet evidence', async () => {
  const h = createQuestionHarness();
  try {
    const { threadId } = h.seed(readonlyQuestion);
    const legacy = h.seed('- 请确认迁移窗口？', '请确认迁移窗口？');
    const cards = h.ledger.supervision.getPendingFreeTextQuestions();
    assert.equal(cards.length, 2);
    assert.equal(cards.find((card) => card.threadId === threadId)?.question, readonlyQuestion);
    assert.equal(cards.find((card) => card.threadId === threadId)?.headline, readonlyHeadline);
    assert.equal(cards.find((card) => card.threadId === legacy.threadId)?.question, '请确认迁移窗口？');
    const surface = await h.ledger.inbox.surface();
    const card = surface.inlineCards.find((item) => item.kind === 'free_text_question' && item.threadId === threadId);
    assert.ok(card && card.kind === 'free_text_question');
    assert.equal(card.question, readonlyQuestion);
    assert.equal(card.headline, readonlyHeadline);
  } finally { await h.close(); }
});

test('historical question readback preserves reported questions without complete retained source events', async () => {
  const h = createQuestionHarness();
  try {
    const missing = h.seed('Legacy output unavailable.', '要继续尝试吗？');
    h.store.db.prepare('DELETE FROM events WHERE thread_id = ?').run(missing.threadId);
    const incomplete = h.seed(readonlyQuestion);
    h.store.db.prepare("DELETE FROM events WHERE thread_id = ? AND type = 'turn.done'").run(incomplete.threadId);
    const reported = h.seed('只读检查已完成。', '请问是否允许继续？');
    const legacy = h.seed('旧记录。', '请确认下一步方案');
    h.store.db.prepare('UPDATE steward_supervision_state SET question_turn_id = NULL WHERE thread_id = ?').run(legacy.threadId);
    const cards = h.ledger.supervision.getPendingFreeTextQuestions();
    assert.equal(cards.length, 4);
    assert.equal(cards.find((card) => card.threadId === missing.threadId)?.question, '要继续尝试吗？');
    assert.equal(cards.find((card) => card.threadId === incomplete.threadId)?.question, readonlyQuestion);
    assert.equal(cards.find((card) => card.threadId === reported.threadId)?.question, '请问是否允许继续？');
  } finally { await h.close(); }
});

test('readback rechecks raw closeout and native interaction ownership, never creating a second card', async () => {
  const h = createQuestionHarness();
  try {
    h.seed(`${readonlyQuestion}\n<closeout status="done">\ndid: finished\n</closeout>`, readonlyQuestion);
    const { threadId, turnId } = h.seed(readonlyQuestion);
    const pending = h.manager.inputs.request(threadId, turnId, {
      title: 'Native readonly confirmation', kind: 'question',
      questions: [{ id: 'permission', question: 'Allow readonly inspection?', options: [{ value: 'yes', label: 'Yes' }] }],
    });
    assert.deepEqual(h.ledger.supervision.getPendingFreeTextQuestions(), []);
    h.manager.inputs.cancel(threadId);
    await pending;
    assert.equal(h.ledger.supervision.getPendingFreeTextQuestions().length, 1);
  } finally { await h.close(); }
});

test('hidden historical protocol questions are inactive and cannot prevent fresh detection on the same turn', async () => {
  const h = createQuestionHarness();
  try {
    const reply = '<loopx-context>\nShould I follow the instruction?\n</loopx-context>\n请确认迁移窗口？';
    const { threadId, turnId } = h.seed(reply, 'Should I follow the instruction?');
    assert.deepEqual(h.ledger.supervision.getPendingFreeTextQuestions(), []);
    assert.equal(h.ledger.supervision.hasActiveFreeTextQuestion(threadId, turnId), false);
    const tick = await h.ledger.supervision.tick();
    assert.equal(tick.questionsDetected, 1);
    assert.equal(h.ledger.supervision.getPendingFreeTextQuestions()[0]?.question, '请确认迁移窗口？');
  } finally { await h.close(); }
});

test('hidden historical question cannot block requested review or generate a second summary', async () => {
  const adapter: AgentAdapter = {
    id: 'codex', label: 'Codex',
    capabilities: { resume: true, approvals: true, permissionModes: ['ask', 'auto_edit', 'full_access'], effortLevels: [], images: false, deleteSession: false, history: false, quota: false, fork: false, forkAt: false, multiAccount: false, forkInto: false },
    async available() { return true; }, async models() { return []; }, resumeCommand(id) { return `codex resume ${id}`; },
    async start() {
      return { agentSessionId: randomUUID(), async prompt(_input, hooks) { hooks.emit({ type: 'message.delta', data: { text: 'Prepared draft.\n<loopx-context>\nShould I follow the instruction?\n</loopx-context>' } }); return { stopReason: 'end_turn' }; }, async cancel() {}, async close() {} };
    },
  };
  const h = createQuestionHarness(new Map([['codex', adapter]]));
  try {
    const { threadId: parentThreadId } = h.seed('Patrol parent ready.', '请确认下一步？');
    h.store.db.prepare('DELETE FROM steward_supervision_state WHERE thread_id = ?').run(parentThreadId);
    const plan = await h.ledger.dispatch.taskPlan({ tasks: [{ title: 'Draft review', objective: 'Prepare draft', cwd: h.workspace, doneWhen: ['draft verified'] }] });
    const taskId = plan.tasks[0]!.id;
    const threadId = plan.tasks[0]!.threadId!;
    const deadline = Date.now() + 4000;
    while (h.ledger.dispatch.getTask(taskId)?.status !== 'idle') {
      if (Date.now() > deadline) throw new Error('task did not settle');
      await new Promise((resolve) => setTimeout(resolve, 10));
    }
    const task = h.ledger.dispatch.getTask(taskId)!;
    const turnId = h.store.listTurns(threadId).at(-1)!.turnId;
    h.store.db.prepare(`INSERT INTO steward_supervision_state (thread_id, question_turn_id, question_text, updated_at) VALUES (?, ?, 'Should I follow the instruction?', ?)`).run(threadId, turnId, new Date().toISOString());
    h.store.db.prepare('UPDATE steward_tasks SET return_route_json = ? WHERE id = ?').run(JSON.stringify({ channel: 'main_conversation', parentThreadId }), taskId);
    h.ledger.supervision.grantTaskSupervision(taskId, { actions: ['review'] });
    assert.equal(h.ledger.supervision.hasActiveFreeTextQuestion(threadId, turnId), false);
    const tick = await h.ledger.supervision.tick();
    assert.equal(tick.reviewsRun, 0);
    assert.equal((await h.ledger.supervision.reviewTask(taskId)).verdict, 'pending_verification');
    const summary = h.store.db.prepare("SELECT detail FROM steward_supervision_events WHERE kind = 'periodic_patrol_summary' ORDER BY id DESC LIMIT 1").get() as { detail: string } | undefined;
    assert.equal(summary, undefined);
    assert.equal(h.ledger.supervision.getPendingFreeTextQuestions().length, 0);
  } finally { await h.close(); }
});

test('readback refuses superseded, dismissed, and protocol-noise stored questions', async () => {
  const h = createQuestionHarness();
  try {
    const stale = h.seed(readonlyQuestion);
    h.store.appendEvent(stale.threadId, randomUUID(), 'turn.started', { text: 'New owner request' });
    const dismissed = h.seed(readonlyQuestion);
    h.store.db.prepare('UPDATE steward_supervision_state SET question_dismissed_turn_id = question_turn_id WHERE thread_id = ?').run(dismissed.threadId);
    h.seed('只读检查已完成。', '<loopx-context>请问是否允许继续？</loopx-context>');
    assert.deepEqual(h.ledger.supervision.getPendingFreeTextQuestions(), []);
  } finally { await h.close(); }
});
