import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { AttachmentStore } from '../src/attachments.js';
import { LoopGoalDraft, extractJsonObject, freeformRules, freeformTitle } from '../src/loop-goal-draft.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';

const chineseRequest = '帮我每周检查仓库里的失效文档链接并整理修复清单';
const freeformBody = (objective = chineseRequest) => ({
  cwd: null,
  draft: { objective },
  source: { freeform: true },
});

function stubAdapter(id: string, available = true) {
  return { id, label: id, available: async () => available, capabilities: { permissionModes: ['ask'] } } as any;
}

function fixture(agentIds: string[] | Array<{ id: string; available?: boolean; hidden?: boolean }> = []) {
  const data = mkdtempSync(join(tmpdir(), 'loop-freeform-data-'));
  const cwd = mkdtempSync(join(tmpdir(), 'loop-freeform-project-'));
  const store = new Store(data);
  const entries = agentIds.map(entry => typeof entry === 'string' ? { id: entry, available: true, hidden: false } : { available: true, hidden: false, ...entry });
  const adapters = new Map(entries.map(entry => [entry.id, stubAdapter(entry.id, entry.available)]));
  const manager = new ThreadManager(
    store,
    adapters,
    [cwd],
    new AttachmentStore(data),
    () => entries.map(entry => ({ id: entry.id, hidden: entry.hidden })),
  );
  const asks: Array<{ agent: string; prompt: string; model: string | null; signal: AbortSignal }> = [];
  const drafts = (options: {
    ask?: (agent: string, prompt: string, opts: { model: string | null; signal: AbortSignal }) => Promise<string>;
    modelTimeoutMs?: number;
  } = {}) => new LoopGoalDraft(store, manager, options);
  const onAsk = (reply: string) => async (agent: string, prompt: string, opts: { model: string | null; signal: AbortSignal }) => {
    asks.push({ agent, prompt, model: opts.model, signal: opts.signal });
    return reply;
  };
  return { data, cwd, store, manager, asks, drafts, onAsk, async close() { await manager.shutdown(); store.close(); rmSync(data, { recursive: true, force: true }); rmSync(cwd, { recursive: true, force: true }); } };
}

test('freeform: the configured model rewrites the rough request into a full Goal', async () => {
  const f = fixture(['writer']);
  f.store.saveHubSetting('loopDiscovery', { agent: 'writer', model: 'm1' });
  const reply = JSON.stringify({
    title: '每周失效文档链接巡检',
    objective: '每周检查仓库文档中的链接，找出失效项并整理修复清单。',
    completion: '每周产出失效链接清单（文件、行号、URL 与状态），并给出修复建议。',
    boundary: '只读检查；修改文档或提交前先确认。',
  });
  const draft = f.drafts({ ask: f.onAsk(reply) });
  try {
    const result = await draft.draft({ ...freeformBody(), cwd: f.cwd });
    assert.equal(result.generatedBy, 'model');
    assert.equal(result.agent, 'writer');
    assert.equal(result.model, 'm1');
    assert.equal(result.fallbackReason, undefined);
    assert.equal(result.title, '每周失效文档链接巡检');
    assert.match(result.objective, /失效项/);
    assert.match(result.completion, /清单/);
    assert.match(result.boundary, /确认/);
    assert.equal(f.asks.length, 1);
    assert.equal(f.asks[0].agent, 'writer');
    assert.equal(f.asks[0].model, 'm1');
    assert.ok(!f.asks[0].signal.aborted);
    assert.match(f.asks[0].prompt, /rough request/);
    assert.match(f.asks[0].prompt, /quantitative optimization/i);
    assert.match(f.asks[0].prompt, /real baseline/i);
    assert.match(f.asks[0].prompt, /forbid gaming/i);
    assert.match(f.asks[0].prompt, /non-goals/i);
    assert.match(f.asks[0].prompt, /non-quantitative task/i);
    assert.match(f.asks[0].prompt, /never fabricate facts/i);
    assert.match(f.asks[0].prompt, /每周检查仓库里的失效文档链接并整理修复清单/, 'the user text reaches the model verbatim');
    assert.match(f.asks[0].prompt, /"project":"loop-freeform-project-/, 'workspace context is named');
  } finally { await f.close(); }
});

test('freeform: rules fallback preserves the request, derives a title and matches the language', async () => {
  const f = fixture(); // no agent configured or installed
  const draft = f.drafts();
  try {
    const zh = await draft.draft(freeformBody());
    assert.equal(zh.generatedBy, 'rules');
    assert.equal(zh.fallbackReason, 'no_agent');
    assert.equal(zh.agent, undefined);
    assert.equal(zh.model, undefined);
    assert.equal(zh.objective, chineseRequest, 'user text is never lost');
    assert.equal(zh.title, chineseRequest);
    assert.match(zh.completion, /可核对/);
    assert.match(zh.completion, /真实基线/);
    assert.match(zh.boundary, /征得确认/);
    assert.doesNotMatch(zh.boundary, /non-goals/i, 'plain Chinese copy avoids internal jargon');

    const longObjective = `第一行是一个很长的请求标题${'内'.repeat(80)}\n第二行不应进入标题`;
    const long = await draft.draft(freeformBody(longObjective));
    assert.ok(long.title.length <= 60, `title ${long.title.length} <= 60`);
    assert.match(long.title, /^第一行/);
    assert.ok(!long.title.includes('第二行'));

    const en = await draft.draft(freeformBody('Check the repo for broken doc links every week and draft a fix list'));
    assert.equal(en.generatedBy, 'rules');
    assert.equal(en.fallbackReason, 'no_agent');
    assert.match(en.completion, /verifiable/i);
    assert.match(en.boundary, /confirm before publishing/i);
    assert.ok(en.title.length <= 60);
  } finally { await f.close(); }
});

test('freeform: explicit blank title still derives one; a supplied title is kept', async () => {
  const f = fixture();
  try {
    const blank = await f.drafts().draft({ ...freeformBody(), draft: { objective: chineseRequest, title: '   ' } });
    assert.equal(blank.title, chineseRequest);
    const named = await f.drafts().draft({ ...freeformBody(), draft: { objective: chineseRequest, title: '我的标题' } });
    assert.equal(named.title, '我的标题');
  } finally { await f.close(); }
});

test('freeform: invalid or empty input is a 400 before any model call', async () => {
  const f = fixture();
  const draft = f.drafts({ ask: async () => { assert.fail('no model call for invalid input'); } });
  try {
    for (const body of [
      { source: { freeform: true } },
      { source: { freeform: true }, draft: {} },
      { source: { freeform: true }, draft: { objective: '   ' } },
      { source: { freeform: true }, draft: { objective: 123 } },
      { source: { freeform: true }, draft: { objective: 'x'.repeat(1501) } },
      { source: { freeform: false }, draft: { objective: 'x' } },
      { source: {}, draft: { objective: 'x' } },
    ]) {
      await assert.rejects(draft.draft(body), (error: Error & { status?: number }) => error.status === 400, JSON.stringify(body));
    }
  } finally { await f.close(); }
});

test('freeform: a model failure or timeout degrades to rules instead of throwing', async () => {
  const f = fixture(['writer']);
  f.store.saveHubSetting('loopDiscovery', { agent: 'writer' });
  try {
    const broken = f.drafts({ ask: async () => { throw new Error('boom'); } });
    const result = await broken.draft(freeformBody());
    assert.equal(result.generatedBy, 'rules');
    assert.equal(result.fallbackReason, 'error');
    assert.equal(result.agent, undefined);
    assert.equal(result.objective, chineseRequest);
    const slow = f.drafts({ ask: () => new Promise<string>(() => {}), modelTimeoutMs: 20 });
    const timedOut = await slow.draft(freeformBody());
    assert.equal(timedOut.generatedBy, 'rules');
    assert.equal(timedOut.fallbackReason, 'timeout');
    assert.equal(timedOut.agent, undefined);
  } finally { await f.close(); }
});

test('freeform: an external abort cancels the in-flight ask and rejects; a pre-aborted signal is honored', async () => {
  const f = fixture(['writer']);
  f.store.saveHubSetting('loopDiscovery', { agent: 'writer' });
  let askSignal: AbortSignal | undefined;
  const draft = f.drafts({ ask: (_agent, _prompt, opts) => {
    askSignal = opts.signal;
    return new Promise<string>((_resolve, reject) => {
      opts.signal.addEventListener('abort', () => reject(opts.signal.reason));
    });
  } });
  try {
    const controller = new AbortController();
    const pending = draft.draft(freeformBody(), controller.signal);
    await new Promise(resolve => setTimeout(resolve, 10));
    assert.equal(askSignal?.aborted, false);
    controller.abort();
    await assert.rejects(pending);
    assert.equal(askSignal?.aborted, true, 'the model call receives the abort');

    const pre = new AbortController();
    pre.abort();
    await assert.rejects(draft.draft(freeformBody(), pre.signal));
  } finally { await f.close(); }
});

test('P2#1: an external abort rejects immediately even when ask ignores the signal and hangs', async () => {
  const f = fixture(['writer']);
  f.store.saveHubSetting('loopDiscovery', { agent: 'writer' });
  const draft = f.drafts({ ask: () => new Promise<string>(() => {}), modelTimeoutMs: 60_000 });
  const controller = new AbortController();
  const started = Date.now();
  const pending = draft.draft(freeformBody(), controller.signal);
  await new Promise(resolve => setTimeout(resolve, 10));
  controller.abort(new Error('client gone'));
  await assert.rejects(pending, /client gone/);
  assert.ok(Date.now() - started < 2000, 'rejects on client abort instead of waiting for modelTimeoutMs');
  await f.close();
});

test('P2#2: extractJsonObject handles fences, case, leading newlines and prose preamble', () => {
  const obj = { objective: 'o', completion: 'c', boundary: 'b' };
  assert.deepEqual(extractJsonObject(JSON.stringify(obj)), obj, 'plain JSON');
  assert.deepEqual(extractJsonObject('\n```json\n' + JSON.stringify(obj) + '\n```\n'), obj, 'lowercase fence + leading newline');
  assert.deepEqual(extractJsonObject('```JSON\n' + JSON.stringify(obj) + '\n```'), obj, 'uppercase JSON fence');
  assert.deepEqual(extractJsonObject('好的，结果如下：\n\n```json\n' + JSON.stringify(obj) + '\n```\n希望有帮助'), obj, 'prose preamble around fence');
  assert.deepEqual(extractJsonObject(`Here you go: ${JSON.stringify(obj)} trailing note`), obj, 'bare JSON amid prose');
  const tricky = { objective: 'a } b { c', completion: 'x', boundary: 'y' };
  assert.deepEqual(extractJsonObject('```json\n' + JSON.stringify(tricky) + '\n```'), tricky, 'braces inside strings stay balanced');
  assert.throws(() => extractJsonObject('not json at all'));
  assert.throws(() => extractJsonObject('```json\nnot json\n```'), 'an invalid fenced body still throws');
});

test('P2#2: a prose/fenced model reply is parsed as model output instead of degrading to rules', async () => {
  const f = fixture(['writer']);
  f.store.saveHubSetting('loopDiscovery', { agent: 'writer' });
  const reply = '以下是整理结果：\n```json\n' + JSON.stringify({ title: '结构化标题', objective: '结构化目标', completion: '完成', boundary: '边界' }) + '\n```';
  const draft = f.drafts({ ask: f.onAsk(reply) });
  try {
    const result = await draft.draft(freeformBody());
    assert.equal(result.generatedBy, 'model');
    assert.equal(result.objective, '结构化目标');
    assert.equal(result.title, '结构化标题');
  } finally { await f.close(); }
});

test('P2#3: freeformTitle truncates by Unicode codepoints without lone surrogates', () => {
  const title = freeformTitle('😀'.repeat(70));
  assert.equal(Array.from(title).length, 60, '59 codepoints + ellipsis');
  assert.ok(title.isWellFormed(), 'no lone surrogate when the cut follows emoji-only text');
  assert.ok(title.endsWith('…'));

  const boundary = freeformTitle('a'.repeat(58) + '😀' + 'x'.repeat(20));
  assert.ok(boundary.isWellFormed(), 'an emoji at the cut boundary stays a whole codepoint');
  assert.ok(boundary.includes('😀'), 'the boundary emoji is preserved whole');
  assert.equal(Array.from(boundary).length, 60);

  const plain = freeformTitle('短标题');
  assert.equal(plain, '短标题');
});

test('P2#3: language detection separates Japanese kana from strict Han Chinese', async () => {
  assert.match(freeformRules('毎週リンクを確認して修正リストを作る').completion, /確認可能な結果/, 'kana+kanji uses Japanese');
  assert.match(freeformRules('これはテストのリクエストです').completion, /確認可能/, 'kana-only uses Japanese');
  assert.match(freeformRules('Check links　「example」').completion, /verifiable results/i, 'U+3000/CJK quotes without Han/kana stay English');
  assert.match(freeformRules('帮我每周检查仓库链接').completion, /可核对/, 'strict Han uses Chinese');

  const f = fixture();
  try {
    const ja = await f.drafts().draft(freeformBody('毎週壊れたリンクを確認して修正リストを作る'));
    assert.equal(ja.generatedBy, 'rules');
    assert.match(ja.completion, /確認可能/);
    assert.match(ja.boundary, /不可逆操作/);
  } finally { await f.close(); }
});

test('R3-P2#4: a {placeholder} brace block in the preamble is skipped and the bare JSON still parses', () => {
  const obj = { title: '真实标题', objective: 'o', completion: 'c', boundary: 'b' };
  const reply = `Here is the goal for {my-repo}:\n${JSON.stringify(obj)}`;
  assert.deepEqual(extractJsonObject(reply), obj, 'the malformed {my-repo} block does not abort the scan');
  // The placeholder itself is balanced but not JSON; scanning must resume at the next '{'.
  assert.throws(() => extractJsonObject('for {my-repo} only'), /no JSON object/);
});

test('R3-P2#4: every fence is tried: a non-JSON fence before the ```json fence does not hide it', () => {
  const obj = { objective: 'real-o', completion: 'real-c', boundary: 'real-b' };
  const reply = [
    '先给一个示例片段：',
    '```txt',
    'this is not json {broken',
    '```',
    '下面才是正式结果：',
    '```json',
    JSON.stringify(obj),
    '```',
  ].join('\n');
  assert.deepEqual(extractJsonObject(reply), obj, 'the later json fence wins after the decoy fence');

  // An invalid JSON fence followed by a valid one is also recovered by trying each body.
  const second = '```json\n{not valid json\n```\n\n```json\n' + JSON.stringify(obj) + '\n```';
  assert.deepEqual(extractJsonObject(second), obj);
});

test('R3-P2#4: a model title with an emoji straddling UTF-16 index 119/120 is truncated by codepoints', async () => {
  const f = fixture(['writer']);
  f.store.saveHubSetting('loopDiscovery', { agent: 'writer' });
  // 119 BMP letters place the emoji's high/low surrogate pair at UTF-16 indices 119 and 120.
  const emojiTitle = `${'a'.repeat(119)}😀${'b'.repeat(40)}`;
  assert.equal(emojiTitle[119], '\uD83D', 'precondition: index 119 is the emoji high surrogate');
  assert.equal(emojiTitle[120], '\uDE00', 'precondition: index 120 is the emoji low surrogate');
  const reply = JSON.stringify({
    title: emojiTitle,
    objective: '检查仓库链接',
    completion: '产出清单',
    boundary: '只读',
  });
  const draft = f.drafts({ ask: f.onAsk(reply) });
  try {
    const result = await draft.draft(freeformBody());
    assert.equal(result.generatedBy, 'model');
    assert.equal(result.title.isWellFormed(), true, 'no lone surrogate after codepoint truncation');
    assert.equal(Array.from(result.title).length, 120, 'exactly 120 codepoints');
    assert.ok(result.title.includes('😀'), 'the emoji whole pair is preserved');
    assert.ok(!result.title.includes('b'), 'the trailing run beyond the cap is cut');
  } finally { await f.close(); }
});

const validReply = (title = '优化标题') => JSON.stringify({
  title,
  objective: '完成仓库链接检查。',
  completion: '产出清单与校验方法。',
  boundary: '只读检查。',
});

test('selection chain: explicit agent/model > loopDiscovery > personal > preferred available agent > no_agent', async () => {
  const f = fixture([
    { id: 'other-cli' },
    { id: 'claude-sonnet' },
    { id: 'codex' },
    { id: 'agy-cli' },
    { id: 'personal-agent' },
    { id: 'disc-agent' },
    { id: 'explicit-agent' },
    { id: 'offline-agent', available: false },
    { id: 'hidden-agent', hidden: true },
  ]);
  try {
    const draft = f.drafts({ ask: f.onAsk(validReply()) });

    // 4. No explicit, no loopDiscovery, no personal -> prefers agy* over codex/claude*/other.
    const autoAgy = await draft.draft(freeformBody());
    assert.equal(autoAgy.generatedBy, 'model');
    assert.equal(autoAgy.agent, 'agy-cli');
    assert.equal(autoAgy.model, null);

    // 3. Personal overrides auto-pick.
    f.store.saveHubSetting('personal', { directory: null, agent: 'personal-agent', model: 'p-model' });
    const fromPersonal = await draft.draft(freeformBody());
    assert.equal(fromPersonal.agent, 'personal-agent');
    assert.equal(fromPersonal.model, 'p-model');

    // 2. loopDiscovery overrides personal.
    f.store.saveHubSetting('loopDiscovery', { agent: 'disc-agent', model: 'd-model' });
    const fromDiscovery = await draft.draft(freeformBody());
    assert.equal(fromDiscovery.agent, 'disc-agent');
    assert.equal(fromDiscovery.model, 'd-model');

    // 1. Explicit request agent/model overrides loopDiscovery; 'default' model normalizes to null.
    const fromExplicit = await draft.draft({ ...freeformBody(), agent: 'explicit-agent', model: 'sel-model' });
    assert.equal(fromExplicit.agent, 'explicit-agent');
    assert.equal(fromExplicit.model, 'sel-model');
    const fromExplicitDefault = await draft.draft({ ...freeformBody(), agent: 'explicit-agent', model: 'default' });
    assert.equal(fromExplicitDefault.agent, 'explicit-agent');
    assert.equal(fromExplicitDefault.model, null);

    // Unknown, unavailable or hidden explicit agents are skipped safely and fall through.
    for (const badAgent of ['nonexistent-agent', 'offline-agent', 'hidden-agent']) {
      const fell = await draft.draft({ ...freeformBody(), agent: badAgent, model: 'bad-model' });
      assert.equal(fell.agent, 'disc-agent', `${badAgent} must not be passed to ask`);
      assert.equal(fell.model, 'd-model');
    }
    assert.ok(f.asks.every(a => !['nonexistent-agent', 'offline-agent', 'hidden-agent'].includes(a.agent)));
  } finally { await f.close(); }
});

test('selection chain: preference order falls back codex > claude* > other, and skips unavailable agents cleanly', async () => {
  const f1 = fixture(['other-cli', 'claude-code', 'codex']);
  try {
    const res = await f1.drafts({ ask: f1.onAsk(validReply()) }).draft(freeformBody());
    assert.equal(res.agent, 'codex');
  } finally { await f1.close(); }

  const f2 = fixture(['other-cli', 'claude-code']);
  try {
    const res = await f2.drafts({ ask: f2.onAsk(validReply()) }).draft(freeformBody());
    assert.equal(res.agent, 'claude-code');
  } finally { await f2.close(); }

  const f3 = fixture([{ id: 'other-cli', available: false }, { id: 'hidden', hidden: true }]);
  try {
    let called = false;
    const res = await f3.drafts({ ask: async () => { called = true; return validReply(); } }).draft({ ...freeformBody(), agent: 'ghost' });
    assert.equal(called, false, 'unknown request agent is never passed to ask');
    assert.equal(res.generatedBy, 'rules');
    assert.equal(res.fallbackReason, 'no_agent');
  } finally { await f3.close(); }
});

test('selection chain: minimal mock manager without listAgents or personal remains compatible', async () => {
  const f = fixture();
  const calls: Array<{ agent: string; model: string | null }> = [];
  const minimalManager = {
    allowedWorkdirs: [f.cwd],
    askOnce: async () => validReply(),
  };
  const draft = new LoopGoalDraft(f.store, minimalManager, {
    ask: async (agent, _prompt, opts) => {
      calls.push({ agent, model: opts.model });
      return validReply();
    },
  });
  try {
    // Neither configured nor explicit -> rules no_agent.
    const empty = await draft.draft(freeformBody());
    assert.equal(empty.generatedBy, 'rules');
    assert.equal(empty.fallbackReason, 'no_agent');
    assert.equal(calls.length, 0);

    // Explicit agent works on minimal mock without listAgents.
    const explicit = await draft.draft({ ...freeformBody(), agent: 'mock-agent', model: 'm-1' });
    assert.equal(explicit.generatedBy, 'model');
    assert.equal(explicit.agent, 'mock-agent');
    assert.equal(explicit.model, 'm-1');
    assert.equal(calls.length, 1);

    // loopDiscovery works on minimal mock without listAgents.
    f.store.saveHubSetting('loopDiscovery', { agent: 'disc-mock', model: 'm-2' });
    const disc = await draft.draft(freeformBody());
    assert.equal(disc.generatedBy, 'model');
    assert.equal(disc.agent, 'disc-mock');
    assert.equal(disc.model, 'm-2');
    assert.equal(calls.length, 2);
  } finally { await f.close(); }
});

test('freeform: invalid agent/model fields return 400 and default timeout is 30_000ms', async () => {
  const f = fixture(['codex']);
  const timeouts: Array<number | undefined> = [];
  f.manager.askOnce = async (_agent, _prompt, opts) => {
    timeouts.push(opts.timeoutMs);
    return validReply();
  };
  const draft = f.drafts();
  try {
    for (const bad of [
      { ...freeformBody(), agent: 42 },
      { ...freeformBody(), agent: 'a'.repeat(65) },
      { ...freeformBody(), model: 42 },
      { ...freeformBody(), model: 'm'.repeat(129) },
    ]) {
      await assert.rejects(draft.draft(bad), (error: Error & { status?: number }) => error.status === 400);
    }
    const ok = await draft.draft({ ...freeformBody(), agent: 'codex', model: '  ' });
    assert.equal(ok.generatedBy, 'model');
    assert.equal(ok.agent, 'codex');
    assert.equal(ok.model, null);
    assert.equal(timeouts.length, 1);
    assert.ok(timeouts[0] > 20_000 && timeouts[0] <= 30_000, `freeform retains its 30s default less discovery time: ${timeouts[0]}`);
  } finally { await f.close(); }
});

test('blind-review P2#1: partial freeform model reply missing title/completion/boundary degrades to rules error', async () => {
  const f = fixture(['agy-cli']);
  const draft = f.drafts({
    ask: f.onAsk(JSON.stringify({ objective: 'Measure the real baseline and optimize repository check latency.' })),
  });
  try {
    const result = await draft.draft(freeformBody('Optimize repository check latency'));
    assert.equal(result.generatedBy, 'rules');
    assert.equal(result.fallbackReason, 'error');
    assert.equal(result.agent, undefined);
    assert.equal(result.model, undefined);
    assert.equal(result.objective, 'Optimize repository check latency');
  } finally { await f.close(); }
});

test('blind-review P2#2: externalSignal abort rejects immediately while listAgents hangs', async () => {
  const f = fixture();
  let askCalls = 0;
  f.manager.listAgents = () => new Promise(() => {});
  const draft = f.drafts({ ask: async () => { askCalls += 1; return validReply(); } });
  const controller = new AbortController();
  const started = Date.now();
  const pending = draft.draft(freeformBody(), controller.signal);
  setTimeout(() => controller.abort(new Error('client gone')), 20);
  try {
    await assert.rejects(pending, /client gone/);
    assert.ok(Date.now() - started < 1000, 'rejects promptly without waiting for listAgents');
    assert.equal(askCalls, 0);
  } finally { await f.close(); }
});

test('blind-review P2#3: listAgents throwing returns rules with fallbackReason error and leaks no raw text', async () => {
  const f = fixture();
  let askCalls = 0;
  f.store.saveHubSetting('loopDiscovery', { agent: 'disc-agent', model: 'disc-model' });
  f.manager.listAgents = async () => { throw new Error('SECRET_STDERR_DETAIL'); };
  const draft = f.drafts({ ask: async () => { askCalls += 1; return validReply(); } });
  try {
    const result = await draft.draft(freeformBody());
    assert.equal(askCalls, 0);
    assert.equal(result.generatedBy, 'rules');
    assert.equal(result.fallbackReason, 'error');
    assert.equal(result.agent, undefined);
    assert.equal(result.model, undefined);
    assert.doesNotMatch(JSON.stringify(result), /SECRET_STDERR_DETAIL/);
  } finally { await f.close(); }
});
