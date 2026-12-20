import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { AttachmentStore } from '../src/attachments.js';
import { LoopGoalDraft } from '../src/loop-goal-draft.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';

const chineseRequest = '帮我每周检查仓库里的失效文档链接并整理修复清单';
const freeformBody = (objective = chineseRequest) => ({
  cwd: null,
  draft: { objective },
  source: { freeform: true },
});

function fixture() {
  const data = mkdtempSync(join(tmpdir(), 'loop-freeform-data-'));
  const cwd = mkdtempSync(join(tmpdir(), 'loop-freeform-project-'));
  const store = new Store(data);
  const manager = new ThreadManager(store, new Map(), [cwd], new AttachmentStore(data));
  const asks: Array<{ agent: string; prompt: string; signal: AbortSignal }> = [];
  const drafts = (options: {
    ask?: (agent: string, prompt: string, opts: { model: string | null; signal: AbortSignal }) => Promise<string>;
    modelTimeoutMs?: number;
  } = {}) => new LoopGoalDraft(store, manager, options);
  const onAsk = (reply: string) => async (agent: string, prompt: string, opts: { model: string | null; signal: AbortSignal }) => {
    asks.push({ agent, prompt, signal: opts.signal });
    return reply;
  };
  return { data, cwd, store, manager, asks, drafts, onAsk, async close() { await manager.shutdown(); store.close(); rmSync(data, { recursive: true, force: true }); rmSync(cwd, { recursive: true, force: true }); } };
}

test('freeform: the configured model rewrites the rough request into a full Goal', async () => {
  const f = fixture();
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
    assert.equal(result.title, '每周失效文档链接巡检');
    assert.match(result.objective, /失效项/);
    assert.match(result.completion, /清单/);
    assert.match(result.boundary, /确认/);
    assert.equal(f.asks.length, 1);
    assert.equal(f.asks[0].agent, 'writer');
    assert.ok(!f.asks[0].signal.aborted);
    assert.match(f.asks[0].prompt, /rough request/);
    assert.match(f.asks[0].prompt, /每周检查仓库里的失效文档链接并整理修复清单/, 'the user text reaches the model verbatim');
    assert.match(f.asks[0].prompt, /"project":"loop-freeform-project-/, 'workspace context is named');
  } finally { await f.close(); }
});

test('freeform: rules fallback preserves the request, derives a title and matches the language', async () => {
  const f = fixture(); // no agent configured
  const draft = f.drafts();
  try {
    const zh = await draft.draft(freeformBody());
    assert.equal(zh.generatedBy, 'rules');
    assert.equal(zh.objective, chineseRequest, 'user text is never lost');
    assert.equal(zh.title, chineseRequest);
    assert.match(zh.completion, /可核对/);
    assert.match(zh.boundary, /征得确认/);

    const longObjective = `第一行是一个很长的请求标题${'内'.repeat(80)}\n第二行不应进入标题`;
    const long = await draft.draft(freeformBody(longObjective));
    assert.ok(long.title.length <= 60, `title ${long.title.length} <= 60`);
    assert.match(long.title, /^第一行/);
    assert.ok(!long.title.includes('第二行'));

    const en = await draft.draft(freeformBody('Check the repo for broken doc links every week and draft a fix list'));
    assert.equal(en.generatedBy, 'rules');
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
  const f = fixture();
  f.store.saveHubSetting('loopDiscovery', { agent: 'writer' });
  try {
    const broken = f.drafts({ ask: async () => { throw new Error('boom'); } });
    const result = await broken.draft(freeformBody());
    assert.equal(result.generatedBy, 'rules');
    assert.equal(result.objective, chineseRequest);
    const slow = f.drafts({ ask: () => new Promise<string>(() => {}), modelTimeoutMs: 20 });
    const timedOut = await slow.draft(freeformBody());
    assert.equal(timedOut.generatedBy, 'rules');
  } finally { await f.close(); }
});

test('freeform: an external abort cancels the in-flight ask and rejects; a pre-aborted signal is honored', async () => {
  const f = fixture();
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
