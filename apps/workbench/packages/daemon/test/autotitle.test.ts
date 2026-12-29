import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, readdirSync, rmSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { createServer } from 'node:http';
import type { AddressInfo } from 'node:net';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { AttachmentStore } from '../src/attachments.js';
import { Workdirs } from '../src/workdirs.js';
import { ClaudeAcpAdapter } from '../src/adapters/claude.js';
import type { AgentAdapter } from '../src/adapters/types.js';
import { LoopxService } from '../src/adapters/loopx/service.js';
import { ExtensionHost } from '../src/extension-host.js';
import { loadCatalog } from '../src/extensions.js';
import { AUTOTITLE_ID, AutoTitle, cheapestModel, cleanTitle, DEFAULT_RULES, goalNamingPrompt, LEGACY_DEFAULT_RULES, namingPrompt, rulesWantEmoji, type AutoTitleGoalHost } from '../src/autotitle.js';
import { HttpError } from '../src/errors.js';
import { createHttpServer } from '../src/http.js';

const here = dirname(fileURLToPath(import.meta.url));
const TOKEN = 'test-token-autotitle';
const PERMISSIONS = ['events.summary', 'transcript.read', 'threads.rename', 'agents.ask'];
const wait = async (check: () => boolean, timeout = 15000) => {
  const until = Date.now() + timeout;
  while (!check()) { if (Date.now() > until) throw new Error('timed out'); await new Promise(r => setTimeout(r, 20)); }
};

async function setup(opts: { install?: boolean; loopx?: AutoTitleGoalHost } = {}) {
  const dir = mkdtempSync(join(tmpdir(), 'loochat-autotitle-'));
  const cwd = join(dir, 'project'); mkdirSync(cwd);
  const adapters = new Map<string, AgentAdapter>([['claude', new ClaudeAcpAdapter([process.execPath, join(here, 'fixtures/fake-acp.mjs')])]]);
  const store = new Store(dir);
  const manager = new ThreadManager(store, adapters, new Workdirs([cwd], join(dir, 'dirs.json'), join(dir, 'scratch')), new AttachmentStore(dir));
  const extensions = new ExtensionHost({ store: store.extensions, source: manager, catalog: loadCatalog() });
  const autotitle = new AutoTitle(extensions.builtin(AUTOTITLE_ID)!, manager, store, extensions, opts.loopx);
  extensions.register(autotitle);
  extensions.start();
  if (opts.install !== false) extensions.install(AUTOTITLE_ID, PERMISSIONS);
  const server = createHttpServer({ manager, extensions, autotitle, token: TOKEN, webDir: null, version: 'test' });
  await new Promise<void>(r => server.listen(0, '127.0.0.1', r));
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  const api = (path: string, method = 'GET', body?: unknown) =>
    fetch(base + path, { method, headers: { Authorization: `Bearer ${TOKEN}`, 'Content-Type': 'application/json' }, ...(body === undefined ? {} : { body: JSON.stringify(body) }) });
  const idle = (id: string) => wait(() => manager.threadView(id).status !== 'running');
  const send = async (id: string, text: string) => { await manager.startTurn(id, { text }); await idle(id); };
  return { dir, cwd, store, manager, extensions, autotitle, api, send, idle, async close() {
    extensions.dispose(); await manager.shutdown();
    await new Promise<void>(r => server.close(() => r()));
    store.close(); rmSync(dir, { recursive: true, force: true });
  } };
}

test('cleanTitle keeps the first line, without labels, quotes and marks, emoji included, at most 40 characters', () => {
  assert.equal(cleanTitle('标题：「🐛 修复登录超时」\n解释'), '🐛 修复登录超时');
  assert.equal(cleanTitle('\n\n"Fix the login timeout"'), 'Fix the login timeout');
  assert.equal(cleanTitle('**整理周报**'), '整理周报');
  assert.equal(cleanTitle('**「标题」**'), '标题', 'bold is stripped before the quotes it wraps');
  assert.equal(cleanTitle('# 标题'), '标题', 'a heading marker goes');
  assert.equal(cleanTitle('`标题`'), '标题', 'inline code marks go');
  assert.equal(cleanTitle('标题。'), '标题', 'a sentence-ending mark goes');
  assert.equal(cleanTitle('为什么登录超时？'), '为什么登录超时？', 'a question keeps its mark');
  assert.equal(cleanTitle('Fix **A** and **B**'), 'Fix **A** and **B**', 'bold inside the title is left alone');
  assert.equal([...cleanTitle('长'.repeat(80))].length, 40);
  const joined = cleanTitle('👨‍👩‍👧‍👦'.repeat(41));
  assert.ok(!joined.endsWith('\u200D'), 'the cut leaves no emoji half');
  assert.equal(joined.length, 40 * '👨‍👩‍👧‍👦'.length, 'whole joined emoji only');
  assert.equal(cleanTitle('   '), '');
  // Leading emoji stripping keeps plain titles clean when default rules forbid emoji.
  assert.equal(cleanTitle('标题：「🔧 修复登录超时」', { stripLeadingEmoji: true }), '修复登录超时');
  assert.equal(cleanTitle('👨‍👩‍👧‍👦 家庭相册整理', { stripLeadingEmoji: true }), '家庭相册整理');
  assert.equal(cleanTitle('👩🏽‍💻 修复构建缓存', { stripLeadingEmoji: true }), '修复构建缓存');
  assert.equal(cleanTitle('👍🏽 确认发布', { stripLeadingEmoji: true }), '确认发布');
  assert.equal(cleanTitle('🏴󠁧󠁢󠁥󠁮󠁧󠁿 英国市场分析', { stripLeadingEmoji: true }), '英国市场分析');
  assert.equal(cleanTitle('1️⃣ 修复构建缓存', { stripLeadingEmoji: true }), '修复构建缓存');
  assert.equal(cleanTitle('12-21 | 迁移目标', { stripLeadingEmoji: true }), '12-21 | 迁移目标');
  assert.equal(cleanTitle('🐛', { stripLeadingEmoji: true }), '');
  assert.equal(rulesWantEmoji(DEFAULT_RULES), false);
  assert.equal(rulesWantEmoji('- 开头放一个 emoji，用 🤖'), true);
  assert.equal(rulesWantEmoji('- 不要客套话，开头放一个 emoji'), true);
  assert.equal(rulesWantEmoji('- Start with a known emoji'), true);
  assert.equal(rulesWantEmoji('- 絵文字なし'), false);
  assert.equal(rulesWantEmoji('- do not use emoji'), false);
});

test('the naming request carries the rules as written, the conversation start, and the hub\'s own last line', () => {
  const prompt = namingPrompt('- 开头放一个 emoji', '为什么登录会超时？'.repeat(200), '因为 token 过期了');
  assert.match(prompt, /- 开头放一个 emoji/);
  assert.match(prompt, /用户：为什么登录会超时？/);
  assert.match(prompt, /回复：因为 token 过期了/);
  assert.ok(prompt.length < 2200, 'long messages are cut');
  assert.match(prompt.trim().split('\n').at(-1)!, /只输出标题本身/);
  const emoji = namingPrompt('', '🐛'.repeat(1600), null);
  assert.equal((emoji.match(/🐛/g) ?? []).length, 1500, 'the cut does not take an emoji apart');
  // Empty rules fall back to the shipped defaults, which ask for a plain title without emoji.
  assert.match(namingPrompt('', '帮我修登录超时', null), /不要加图标、表情符号或 emoji/);
  assert.doesNotMatch(namingPrompt('', '帮我修登录超时', null), /开头放一个贴切/);
});

test('the settings endpoint serves the shipped defaults, upgrades legacy emoji defaults, and keeps custom rules', async (t) => {
  const h = await setup();
  t.after(() => h.close());
  const served = (await (await h.api('/api/extensions/autotitle/settings')).json()) as { settings: { rules: string }; defaultRules: string };
  assert.equal(served.settings.rules, served.defaultRules, 'a fresh install starts from the rules in git');
  assert.match(served.defaultRules, /不要加图标、表情符号或 emoji/);
  // Persisted legacy default rules auto-migrate to the emoji-free default on read.
  h.store.saveHubSetting('autotitle', { ...served.settings, rules: LEGACY_DEFAULT_RULES });
  const migrated = (await (await h.api('/api/extensions/autotitle/settings')).json()) as { settings: { rules: string } };
  assert.equal(migrated.settings.rules, DEFAULT_RULES);
  await h.api('/api/extensions/autotitle/settings', 'PUT', { rules: '- 我自己的规则' });
  const after = (await (await h.api('/api/extensions/autotitle/settings')).json()) as { settings: { rules: string }; defaultRules: string };
  assert.equal(after.settings.rules, '- 我自己的规则', 'what the person saved stays theirs');
  assert.match(after.defaultRules, /不要加图标、表情符号或 emoji/, 'the defaults stay reachable for 恢复默认规则');
});

test('after the first turn the chosen agent names the thread by the rules; the question leaves no thread in the list', async () => {
  const h = await setup();
  try {
    assert.equal((await h.api('/api/extensions/autotitle/settings', 'PUT', { agent: 'claude', rules: '- 开头放一个 emoji，用 🤖' })).status, 200);
    const thread = await h.manager.createThread({ agent: 'claude', cwd: h.cwd });
    await h.send(thread.id, '登录接口总是超时，帮我查一下');
    assert.equal(h.manager.titleBy(thread.id), 'default');
    await wait(() => h.manager.threadView(thread.id).title === '🤖 修复登录超时');
    assert.equal(h.manager.titleBy(thread.id), 'auto');
    const listed = h.manager.listThreads().map(t => t.id);
    assert.deepEqual(listed, [thread.id], 'the naming question ran in an archived thread');
    const asked = h.manager.listThreads({ archived: true });
    assert.equal(asked.length, 1);
    const question = String(h.store.listEventsOfType(asked[0].id, 'turn.started')[0].data.text);
    assert.match(question, /登录接口总是超时/);
    assert.doesNotMatch(question, /loopx-context|loochat-tools|loochat-progress/, 'nothing is added around the question');
    const status = await (await h.api('/api/extensions/autotitle/settings')).json() as { status: { last: { title: string } } };
    assert.equal(status.status.last.title, '🤖 修复登录超时');
    // Later turns do not rename again unless asked for.
    await h.send(thread.id, '再看看 2'); await h.send(thread.id, '再看看 3');
    await new Promise(r => setTimeout(r, 200));
    assert.equal(h.manager.listThreads({ archived: true }).length, 1);
  } finally { await h.close(); }
});

test('a title the person set is never renamed, and the second pass only revises automatic titles', async () => {
  const h = await setup();
  try {
    await h.api('/api/extensions/autotitle/settings', 'PUT', { agent: 'claude', again: true });
    const mine = await h.manager.createThread({ agent: 'claude', cwd: h.cwd });
    await h.manager.startTurn(mine.id, { text: 'slow 一件事' });
    await h.manager.updateThread(mine.id, { title: '我自己起的名字' });
    await h.manager.cancelTurn(mine.id); await h.idle(mine.id);
    await h.send(mine.id, '继续'); await h.send(mine.id, '再继续');
    await new Promise(r => setTimeout(r, 300));
    assert.equal(h.manager.threadView(mine.id).title, '我自己起的名字');
    assert.equal(h.manager.titleBy(mine.id), 'user');
    assert.equal(h.manager.listThreads({ archived: true }).length, 0, 'nothing was asked');

    const auto = await h.manager.createThread({ agent: 'claude', cwd: h.cwd });
    await h.send(auto.id, '登录总是超时');
    await wait(() => h.manager.titleBy(auto.id) === 'auto');
    await h.send(auto.id, '第二轮'); await h.send(auto.id, '第三轮');
    await wait(() => h.manager.listThreads({ archived: true }).length === 2);
  } finally { await h.close(); }
});

test('a first turn that was stopped leaves the default title, and the next turn that ends well names the thread', async () => {
  const h = await setup();
  try {
    await h.api('/api/extensions/autotitle/settings', 'PUT', { agent: 'claude' });
    const thread = await h.manager.createThread({ agent: 'claude', cwd: h.cwd });
    await h.manager.startTurn(thread.id, { text: 'slow 登录接口总是超时' });
    await h.manager.cancelTurn(thread.id); await h.idle(thread.id);
    await new Promise(r => setTimeout(r, 200));
    assert.equal(h.manager.titleBy(thread.id), 'default', 'a stopped turn is not named');
    await h.send(thread.id, '继续');
    await wait(() => h.manager.titleBy(thread.id) === 'auto');
    const question = String(h.store.listEventsOfType(h.manager.listThreads({ archived: true })[0].id, 'turn.started')[0].data.text);
    assert.match(question, /登录接口总是超时/, 'named from the first message, not the one that ended well');
    await h.send(thread.id, '再看看');
    await new Promise(r => setTimeout(r, 200));
    assert.equal(h.manager.listThreads({ archived: true }).length, 1, 'once named, later turns ask nothing');
  } finally { await h.close(); }
});

test('with no agent chosen, each agent names on its cheapest listed model', () => {
  const ids = (list: string[]) => cheapestModel(list.map(id => ({ id, label: id })))?.id ?? null;
  assert.equal(ids(['gpt-6.2-sol', 'gpt-6.2-astra', 'gpt-6.1-terra', 'gpt-6-sol', 'gpt-6-luna', 'gpt-5.6-luna']), 'gpt-6-luna', 'Codex: Luna, the first listed of the tie');
  assert.equal(ids(['gemini-4-neon-high', 'gemini-3.8-flash-high', 'gemini-3.8-flash-medium', 'gemini-3.8-flash-low', 'claude-opus-5-5-low']), 'gemini-3.8-flash-low', 'Antigravity: 3.8 Flash at the lowest effort');
  assert.equal(ids(['default', 'opus', 'claude-fable-5-1[1m]', 'sonnet', 'haiku']), 'haiku', 'Claude: the bare alias is priced by its family');
  assert.equal(ids(['doubao-seed-2.1-pro', 'doubao-seed-2.1-lite']), 'doubao-seed-2.1-lite');
  assert.equal(ids(['mystery-model', 'default']), null, 'no known price: no pick');
});

test('naming on send uses only the message; nothing happens without the extension', async () => {
  const off = await setup({ install: false });
  try {
    const thread = await off.manager.createThread({ agent: 'claude', cwd: off.cwd });
    await off.send(thread.id, '登录总是超时');
    await new Promise(r => setTimeout(r, 300));
    assert.equal(off.manager.threadView(thread.id).title, '登录总是超时', 'not installed: left alone');
    assert.equal((await off.api('/api/extensions/autotitle/settings')).status, 403, 'GET settings needs the grant');
    assert.equal((await off.api('/api/extensions/autotitle/settings', 'PUT', { agent: 'claude' })).status, 403);
    assert.equal((await off.api('/api/extensions/autotitle/preview', 'POST', { threadId: thread.id })).status, 403);
    assert.equal((await off.api(`/api/threads/${thread.id}/autotitle`, 'POST')).status, 403);
  } finally { await off.close(); }

  const h = await setup();
  try {
    const thread = await h.manager.createThread({ agent: 'claude', cwd: h.cwd });
    await h.send(thread.id, '登录总是超时');
    await new Promise(r => setTimeout(r, 300));
    await new Promise(r => setTimeout(r, 300));
    assert.equal(h.autotitle.settings().agent, null);
    assert.equal(await h.autotitle.namer(thread.id), null, 'automatic, and the agent lists no priced model: no namer');
    assert.equal(h.manager.threadView(thread.id).title, '登录总是超时', 'so the thread is left alone');
    assert.equal((await h.api(`/api/threads/${thread.id}/autotitle`, 'POST')).status, 409);

    await h.api('/api/extensions/autotitle/settings', 'PUT', { agent: 'claude', trigger: 'sent' });
    const early = await h.manager.createThread({ agent: 'claude', cwd: h.cwd });
    await h.manager.startTurn(early.id, { text: 'slow 登录总是超时' });
    await wait(() => h.manager.threadView(early.id).title === '修复登录超时');
    assert.equal(h.manager.threadView(early.id).status, 'running', 'named while its first turn still runs');
    const asked = h.manager.listThreads({ archived: true })[0];
    assert.doesNotMatch(String(h.store.listEventsOfType(asked.id, 'turn.started')[0].data.text), /回复：/, 'on send, the answer is not sent');
    await h.manager.cancelTurn(early.id);
  } finally { await h.close(); }
});

test('「重新取名」 renames any thread at once, the preview renames nothing, and bad settings are refused', async () => {
  const h = await setup();
  try {
    for (const bad of [{ agent: 'missing' }, { trigger: 'later' }, { again: 'yes' }, { rules: 7 }, { colour: 'red' }]) {
      assert.equal((await h.api('/api/extensions/autotitle/settings', 'PUT', bad)).status, 400, JSON.stringify(bad));
    }
    const thread = await h.manager.createThread({ agent: 'claude', cwd: h.cwd });
    await h.send(thread.id, '登录总是超时');
    await h.manager.updateThread(thread.id, { title: '旧名字' });
    await h.api('/api/extensions/autotitle/settings', 'PUT', { agent: 'claude' });
    const preview = await (await h.api('/api/extensions/autotitle/preview', 'POST', { threadId: thread.id })).json() as { title: string };
    assert.equal(preview.title, '修复登录超时');
    assert.equal(h.manager.threadView(thread.id).title, '旧名字', 'a preview renames nothing');
    const named = await (await h.api(`/api/threads/${thread.id}/autotitle`, 'POST')).json() as { title: string };
    assert.equal(named.title, '修复登录超时');
    assert.equal(h.manager.threadView(thread.id).title, '修复登录超时');
  } finally { await h.close(); }
});

test('a naming agent that does not answer in time is stopped, and the title stays', async () => {
  const h = await setup();
  try {
    await assert.rejects(h.manager.askOnce('claude', '给下面这段对话起一个对话标题。slow name', { timeoutMs: 300 }), /too long/);
    await wait(() => h.manager.listThreads({ archived: true }).every(t => t.status !== 'running'));
    assert.equal(h.manager.listThreads().length, 0, 'the question never showed in the list');
    assert.equal((h.manager as unknown as { sessions: Map<string, unknown> }).sessions.size, 0, 'a stopped question closes its agent process');
    assert.equal(readdirSync(join(h.dir, 'scratch')).length, 0, 'and takes its scratch folder with it');
    const asked = h.manager.listThreads({ archived: true })[0];
    assert.equal(h.store.listEventsOfType(asked.id, 'turn.error').length, 0, 'a timeout is a cancelled turn, not a failed one');
  } finally { await h.close(); }
});

test('a background question leaves no live session and no scratch folder behind', async () => {
  const h = await setup();
  try {
    const answer = await h.manager.askOnce('claude', '给下面这段对话起一个对话标题。', { title: '一问' });
    assert.match(answer, /修复登录超时/);
    assert.equal((h.manager as unknown as { sessions: Map<string, unknown> }).sessions.size, 0, 'the agent process is closed after the answer');
    assert.equal(readdirSync(join(h.dir, 'scratch')).length, 0, 'its scratch folder is removed');
  } finally { await h.close(); }
});

test('a naming that waited behind another does not send the conversation once the grant is gone', async () => {
  const h = await setup();
  try {
    await h.api('/api/extensions/autotitle/settings', 'PUT', { agent: 'claude', trigger: 'sent' });
    // The hung thread's naming blocks the chain; the second thread's naming queues behind it.
    const hung = await h.manager.createThread({ agent: 'claude', cwd: h.cwd });
    await h.manager.startTurn(hung.id, { text: 'slow name 登录总是超时' });
    const asking = () => h.manager.listThreads({ archived: true }).find(t => t.status === 'running');
    await wait(() => Boolean(asking()));
    const queued = await h.manager.createThread({ agent: 'claude', cwd: h.cwd });
    await h.send(queued.id, '登录总是超时');
    // Precondition: the queued naming really is waiting in the chain, so what follows tests the
    // recheck inside run(), not the checks notify() itself makes.
    assert.ok((h.autotitle as unknown as { waiting: Set<string> }).waiting.has(queued.id));
    h.extensions.setEnabled(AUTOTITLE_ID, false);
    await h.manager.cancelTurn(asking()!.id);
    await wait(() => h.manager.listThreads({ archived: true }).every(t => t.status !== 'running'));
    await new Promise(r => setTimeout(r, 300));
    assert.equal(h.manager.threadView(queued.id).title, '登录总是超时', 'the queued naming asked nothing');
    assert.equal(h.manager.listThreads({ archived: true }).length, 1, 'only the hung naming opened a thread');
    assert.equal((await h.api(`/api/threads/${queued.id}/autotitle`, 'POST')).status, 403, 'manual renaming refuses without the grant');
    await h.manager.cancelTurn(hung.id).catch(() => undefined);
  } finally { await h.close(); }
});

test('「重新取名」 does not overwrite a title the person set while the agent was thinking', async () => {
  const h = await setup();
  try {
    await h.api('/api/extensions/autotitle/settings', 'PUT', { agent: 'claude', rules: '- later name' });
    const thread = await h.manager.createThread({ agent: 'claude', cwd: h.cwd });
    await h.send(thread.id, '登录总是超时');
    const naming = h.api(`/api/threads/${thread.id}/autotitle`, 'POST');
    // The automatic naming from the send runs first; the manual one runs behind it. Wait for the
    // manual one to be underway (a second background thread) before the person renames.
    await wait(() => h.manager.listThreads({ archived: true }).length === 2 && h.manager.listThreads({ archived: true }).some(t => t.status === 'running'));
    await h.manager.updateThread(thread.id, { title: '我想叫这个' });
    assert.equal((await naming).status, 200);
    assert.equal(h.manager.threadView(thread.id).title, '我想叫这个', 'the person\u2019s title stands');
    assert.equal(h.manager.titleBy(thread.id), 'user');
  } finally { await h.close(); }
});

test('「整理现有对话」 names the backlog, one title the person set stays, a second click while running is refused', async () => {
  const h = await setup();
  try {
    await h.api('/api/extensions/autotitle/settings', 'PUT', { agent: 'claude' });
    const old1 = await h.manager.createThread({ agent: 'claude', cwd: h.cwd });
    await h.send(old1.id, '登录总是超时');
    const old2 = await h.manager.createThread({ agent: 'claude', cwd: h.cwd });
    await h.send(old2.id, '注册收不到验证码');
    const mine = await h.manager.createThread({ agent: 'claude', cwd: h.cwd });
    await h.send(mine.id, '第三件事');
    await wait(() => h.manager.titleBy(old1.id) === 'auto');
    await h.manager.updateThread(mine.id, { title: '我的名字' });
    // Threads from before title_by was kept: the backlog the pass is for. The person's own title keeps its mark.
    (h.store as unknown as { db: { prepare: (q: string) => { run: (v: string) => unknown } } }).db.prepare('UPDATE threads SET title_by = NULL WHERE id != ?').run(mine.id);

    const first = await (await h.api('/api/extensions/autotitle/organize', 'POST')).json() as { queued: number };
    assert.equal(first.queued, 2, 'the default-titled pair, not the person\u2019s own');
    assert.equal((await h.api('/api/extensions/autotitle/organize', 'POST')).status, 409, 'a pass already runs');
    await wait(() => h.autotitle.passState() === null, 20000);
    assert.equal(h.manager.threadView(old1.id).title, '修复登录超时');
    assert.equal(h.manager.titleBy(old1.id), 'auto');
    assert.equal(h.manager.threadView(old2.id).title, '修复登录超时');
    assert.equal(h.manager.threadView(mine.id).title, '我的名字', 'the person\u2019s title is never touched');
    const again = await (await h.api('/api/extensions/autotitle/organize', 'POST')).json() as { queued: number };
    assert.equal(again.queued, 0, 'a finished pass leaves nothing to do');
  } finally { await h.close(); }
});

test('goalNamingPrompt formats Goal objectives with the user rules and single-line instruction', () => {
  const prompt = goalNamingPrompt('- 开头放一个 emoji', '我要做一个workbench UI rsi的loop，然后本来本地建了一个'.repeat(100));
  assert.match(prompt, /给下面这个目标起一个目标标题/);
  assert.match(prompt, /- 开头放一个 emoji/);
  assert.match(prompt, /<<<GOAL_OBJECTIVE>>>\n我要做一个workbench UI rsi的loop/);
  assert.match(prompt, /<<<END_GOAL_OBJECTIVE>>>/);
  assert.ok(prompt.length < 2200, 'long objectives are cut');
  assert.match(prompt.trim().split('\n').at(-1)!, /只输出标题本身/);
});

test('newly created Goals auto-summarize via AutoTitle, keep manual renames safe, and support POST /api/loopx/goals/:id/autotitle', async () => {
  const goals = new Map<string, { objective: string; title: string; agent: string | null; threadId: string | null }>();
  const renames: Array<{ goalId: string; title: string; expectedTitle?: string | null; threadId?: string | null }> = [];
  const loopx: AutoTitleGoalHost = {
    async goalNamingSource(goalId) {
      return goals.get(goalId) ?? null;
    },
    async autoRenameGoal(goalId, title, opts) {
      const current = goals.get(goalId);
      if (!current) throw new HttpError(404, 'missing');
      if (opts.expectedTitle && current.title.trim() !== opts.expectedTitle.trim()) {
        return { outcome: 'skipped_renamed', title: current.title };
      }
      current.title = title;
      renames.push({ goalId, title, expectedTitle: opts.expectedTitle, threadId: opts.threadId });
      return { outcome: 'applied', title };
    },
  };
  const h = await setup({ loopx });
  try {
    await h.api('/api/extensions/autotitle/settings', 'PUT', { agent: 'claude', rules: '- 开头放一个 emoji，用 🤖' });
    const initialTitle = '12-21 | 我要做一个workbench UI rsi的loop，然后本来本地建了一个…';
    const thread = await h.manager.createThread({ agent: 'claude', cwd: h.cwd, title: initialTitle, titleBy: 'default' });
    goals.set('goal-auto-1', {
      objective: '我要做一个workbench UI rsi的loop，然后本来本地建了一个，但那个是只读权限',
      title: initialTitle,
      agent: 'claude',
      threadId: thread.id,
    });
    h.autotitle.scheduleGoal({
      goalId: 'goal-auto-1',
      threadId: thread.id,
      agent: 'claude',
      objective: goals.get('goal-auto-1')!.objective,
      initialTitle,
    });
    await wait(() => goals.get('goal-auto-1')?.title === '🤖 修复登录超时');
    assert.equal(renames.length, 1);
    assert.equal(renames[0]!.expectedTitle, initialTitle);
    assert.equal(renames[0]!.threadId, thread.id);

    // Race protection: if the user renamed the Goal before auto-title finishes, keep the user's title.
    goals.set('goal-race', {
      objective: 'later name 迁移只读目标到可写目标',
      title: '12-21 | 迁移只读目标到可写目标',
      agent: 'claude',
      threadId: null,
    });
    h.autotitle.scheduleGoal({
      goalId: 'goal-race',
      threadId: null,
      agent: 'claude',
      objective: 'later name 迁移只读目标到可写目标',
      initialTitle: '12-21 | 迁移只读目标到可写目标',
    });
    goals.get('goal-race')!.title = '我手动起的目标名';
    await new Promise(r => setTimeout(r, 500));
    assert.equal(goals.get('goal-race')!.title, '我手动起的目标名');

    // Manual Goal re-summarize endpoint mirrors POST /api/threads/:id/autotitle.
    goals.set('goal-manual', {
      objective: '持续打磨 Workbench UI 体验',
      title: '12-21 | 持续打磨 Workbench UI 体验',
      agent: 'claude',
      threadId: null,
    });
    const res = await h.api('/api/loopx/goals/goal-manual/autotitle', 'POST');
    assert.equal(res.status, 200);
    assert.deepEqual(await res.json(), { title: '🤖 修复登录超时' });
    assert.equal(goals.get('goal-manual')!.title, '🤖 修复登录超时');
    assert.equal((await h.api('/api/loopx/goals/missing-goal/autotitle', 'POST')).status, 404);

    h.extensions.setEnabled(AUTOTITLE_ID, false);
    assert.equal((await h.api('/api/loopx/goals/goal-manual/autotitle', 'POST')).status, 403);
  } finally { await h.close(); }
});

test('manual Goal re-summarize aborts before Core write if extension is disabled in flight, preserves concurrent manual renames, and accepts 160-200 char Goal ids', async () => {
  const goals = new Map<string, { objective: string; title: string; agent: string | null; threadId: string | null }>();
  const renames: Array<{ goalId: string; title: string }> = [];
  const loopx: AutoTitleGoalHost = {
    async goalNamingSource(goalId) {
      return goals.get(goalId) ?? null;
    },
    async autoRenameGoal(goalId, title, opts) {
      const current = goals.get(goalId);
      if (!current) throw new HttpError(404, 'missing');
      if (opts.expectedTitle && current.title.trim() !== opts.expectedTitle.trim()) {
        return { outcome: 'skipped_renamed', title: current.title };
      }
      current.title = title;
      renames.push({ goalId, title });
      return { outcome: 'applied', title };
    },
  };
  const h = await setup({ loopx });
  try {
    await h.api('/api/extensions/autotitle/settings', 'PUT', { agent: 'claude' });
    // Deferred LLM stub so we can deterministically disable the extension or rename mid-flight.
    let resolveAsk!: (value: string) => void;
    let askStarted!: () => void;
    let askReady = new Promise<void>(r => { askStarted = r; });
    h.manager.askOnce = async () => {
      askStarted();
      return await new Promise<string>(r => { resolveAsk = r; });
    };

    // 1. Extension disabled while manual nameGoal LLM is in flight -> 403 and zero Core writes.
    goals.set('goal-revoke-midflight', {
      objective: '测试运行中被禁用时中止写入',
      title: '12-24 | 原始标题',
      agent: 'claude',
      threadId: null,
    });
    const revokedReq = h.api('/api/loopx/goals/goal-revoke-midflight/autotitle', 'POST');
    await askReady;
    h.extensions.setEnabled(AUTOTITLE_ID, false);
    resolveAsk('🔧 不应落库的新标题');
    const revokedRes = await revokedReq;
    assert.equal(revokedRes.status, 403);
    assert.equal(renames.length, 0, 'Core autoRenameGoal must not be called after in-flight disable');
    assert.equal(goals.get('goal-revoke-midflight')!.title, '12-24 | 原始标题');
    assert.equal(h.autotitle.status().error, null, 'revoked call does not pollute autotitle.status.error');

    // 1b. Same in-flight disable protection for manual thread rename (POST /api/threads/:id/autotitle).
    h.extensions.setEnabled(AUTOTITLE_ID, true);
    const thread = await h.manager.createThread({ agent: 'claude', cwd: h.cwd, title: '初始会话标题', titleBy: 'default' });
    h.store.appendEvent(thread.id, 'turn-1', 'turn.started', { text: '测试会话运行中禁用' });
    askReady = new Promise<void>(r => { askStarted = r; });
    const threadRevokedReq = h.api(`/api/threads/${thread.id}/autotitle`, 'POST');
    await askReady;
    h.extensions.setEnabled(AUTOTITLE_ID, false);
    resolveAsk('🔧 不应写入会话的新标题');
    assert.equal((await threadRevokedReq).status, 403);
    assert.equal(h.manager.threadView(thread.id).title, '初始会话标题');
    assert.equal(h.autotitle.status().error, null);

    // 2. Re-enable: user manually renames Goal while manual nameGoal LLM is in flight -> preserves user title.
    h.extensions.setEnabled(AUTOTITLE_ID, true);
    askReady = new Promise<void>(r => { askStarted = r; });
    goals.set('goal-user-race', {
      objective: '测试手动改名并发保护',
      title: '12-24 | 原始标题',
      agent: 'claude',
      threadId: null,
    });
    const raceReq = h.api('/api/loopx/goals/goal-user-race/autotitle', 'POST');
    await askReady;
    goals.get('goal-user-race')!.title = '用户刚手动改的标题';
    resolveAsk('🔧 晚到的模型标题');
    const raceRes = await raceReq;
    assert.equal(raceRes.status, 200);
    assert.deepEqual(await raceRes.json(), { title: '用户刚手动改的标题' });
    assert.equal(renames.length, 0);

    // 2b. Manual Goal rename performed while a second nameGoal() request is queued behind an in-flight
    // askOnce() call must also stay protected (0 writes to the second Goal, returns manual title).
    askReady = new Promise<void>(r => { askStarted = r; });
    goals.set('goal-queue-first', {
      objective: '先占用取名队列的第一个目标',
      title: '12-24 | 第一个原标题',
      agent: 'claude',
      threadId: null,
    });
    goals.set('goal-queue-second', {
      objective: '排队等待取名的第二个目标',
      title: '12-24 | 第二个原标题',
      agent: 'claude',
      threadId: null,
    });
    const firstReq = h.api('/api/loopx/goals/goal-queue-first/autotitle', 'POST');
    await askReady;
    const secondReq = h.api('/api/loopx/goals/goal-queue-second/autotitle', 'POST');
    await new Promise(r => setTimeout(r, 80));
    goals.get('goal-queue-second')!.title = '排队期间用户手改的标题';
    resolveAsk('第一个目标新标题');
    const [firstRes, secondRes] = await Promise.all([firstReq, secondReq]);
    assert.equal(firstRes.status, 200);
    assert.deepEqual(await firstRes.json(), { title: '第一个目标新标题' });
    assert.equal(secondRes.status, 200);
    assert.deepEqual(await secondRes.json(), { title: '排队期间用户手改的标题' });
    assert.equal(renames.filter(item => item.goalId === 'goal-queue-second').length, 0);
    assert.equal(goals.get('goal-queue-second')!.title, '排队期间用户手改的标题');

    // 3. Default rules strip accidental leading emoji even when the LLM returns one, and Goal ID route matches Core's 200-char ceiling.
    const id160 = 'g'.repeat(160);
    const id161 = 'g'.repeat(161);
    const id200 = 'g'.repeat(200);
    const id201 = 'g'.repeat(201);
    for (const id of [id160, id161, id200]) {
      goals.set(id, { objective: '长 ID 边界测试', title: '12-24 | 边界', agent: 'claude', threadId: null });
      askReady = new Promise<void>(r => { askStarted = r; });
      const req = h.api(`/api/loopx/goals/${id}/autotitle`, 'POST');
      await askReady;
      resolveAsk('🚀 长 ID 目标概括');
      const res = await req;
      assert.equal(res.status, 200, `Goal ID length ${id.length} should be accepted`);
      assert.deepEqual(await res.json(), { title: '长 ID 目标概括' }, 'leading emoji stripped under default rules');
    }
    assert.equal((await h.api(`/api/loopx/goals/${id201}/autotitle`, 'POST')).status, 400, '201-char Goal ID must be rejected');
  } finally { await h.close(); }
});

test('a default-titled empty session (e.g. joined under a Goal) updates from its first user message and auto-summarizes', async () => {
  const h = await setup();
  try {
    await h.api('/api/extensions/autotitle/settings', 'PUT', { agent: 'claude' });
    const joined = await h.manager.createThread({
      agent: 'claude',
      cwd: h.cwd,
      title: '12-21 | 我要做一个workbench UI rsi的loop…',
      titleBy: 'default',
    });
    assert.equal(h.manager.titleBy(joined.id), 'default');
    await h.manager.startTurn(joined.id, { text: '登录接口总是超时，帮我查一下', fromUser: true });
    assert.equal(h.manager.threadView(joined.id).title, '登录接口总是超时，帮我查一下');
    await h.idle(joined.id);
    await wait(() => h.manager.threadView(joined.id).title === '修复登录超时');
    assert.equal(h.manager.titleBy(joined.id), 'auto');

    // Manual rename before first turn stays protected.
    const manual = await h.manager.createThread({
      agent: 'claude',
      cwd: h.cwd,
      title: '12-21 | 我要做一个workbench UI rsi的loop…',
      titleBy: 'default',
    });
    await h.manager.updateThread(manual.id, { title: '我给这个会话起的名字' });
    await h.send(manual.id, '登录接口总是超时，帮我查一下');
    await new Promise(r => setTimeout(r, 300));
    assert.equal(h.manager.threadView(manual.id).title, '我给这个会话起的名字');
    assert.equal(h.manager.titleBy(manual.id), 'user');
    // Non-user (automated/control/scheduled) turn must NEVER overwrite a default-titled Goal thread's title.
    const autoTurnThread = await h.manager.createThread({
      agent: 'claude',
      cwd: h.cwd,
      title: '12-21 | 保持原默认标题',
      titleBy: 'default',
    });
    await h.manager.startTurn(autoTurnThread.id, { text: 'Scheduled wake-up check', scheduled: true });
    await h.idle(autoTurnThread.id);
    assert.equal(h.manager.threadView(autoTurnThread.id).title, '12-21 | 保持原默认标题');
    assert.equal(h.manager.titleBy(autoTurnThread.id), 'default');
  } finally { await h.close(); }
});

test('LoopxService.autoRenameGoal previews and applies Core goal.update, retries stale preview, blocks TOCTOU/unverified writes, and updates auto-titled launch threads', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'loochat-goal-autotitle-'));
  const cwd = join(dir, 'project'); mkdirSync(cwd);
  let coreTitle = '12-21 | 我要做一个workbench UI rsi的loop，然后本来本地建了一个…';
  let previewMode: 'ok' | 'stale_once' | 'stale_always' | 'status_503' | 'toctou_changed' | 'rejected' | 'unverified' = 'ok';
  let previewCount = 0;
  const appliedProposals: string[] = [];
  const coreServer = createServer((req, res) => {
    const chunks: Buffer[] = [];
    req.on('data', c => chunks.push(c as Buffer));
    req.on('end', () => {
      const url = new URL(req.url ?? '/', 'http://127.0.0.1');
      if (req.method === 'GET' && url.pathname === '/status.json') {
        if (previewMode === 'status_503') {
          res.writeHead(503, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ ok: false, error: 'core unavailable', error_code: 'core_unavailable' }));
          return;
        }
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({
          run_history: {
            goals: [{
              id: 'goal-real-1',
              status: 'active',
              registry_member: true,
              display_name: coreTitle,
              objective: '我要做一个workbench UI rsi的loop，把只读目标迁到可写目标',
              registered_agents: ['claude-code'],
            }],
          },
        }));
        return;
      }
      if (req.method === 'POST' && url.pathname === '/api/actions/preview') {
        const body = JSON.parse(Buffer.concat(chunks).toString('utf8'));
        previewCount += 1;
        res.writeHead(200, { 'Content-Type': 'application/json' });
        if (previewMode === 'rejected') {
          res.end(JSON.stringify({
            proposal: { proposal_id: `prop-${previewCount}`, status: 'gated', rejection_reason: 'policy_gate', action_kind: body.action_kind, normalized_parameters: body.normalized_parameters },
          }));
          return;
        }
        res.end(JSON.stringify({
          proposal: {
            proposal_id: `prop-${previewCount}`,
            status: 'preview_ready',
            action_kind: body.action_kind,
            normalized_parameters: body.normalized_parameters,
            canonical_update_basis: {
              current_title: previewMode === 'toctou_changed' ? '用户刚在间隙手动改的名' : coreTitle,
            },
          },
        }));
        return;
      }
      if (req.method === 'POST' && url.pathname.startsWith('/api/actions/prop-') && url.pathname.endsWith('/apply')) {
        const id = url.pathname.split('/')[3]!;
        if (previewMode === 'stale_once' || previewMode === 'stale_always') {
          if (previewMode === 'stale_once') previewMode = 'ok';
          // Real Core returns HTTP 409 with error_code: 'action_stale' on stale apply.
          res.writeHead(409, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({
            ok: false,
            error: 'proposal is stale',
            error_code: 'action_stale',
            proposal: { proposal_id: id, status: 'stale', action_kind: 'goal.update' },
          }));
          return;
        }
        if (previewMode === 'unverified') {
          res.writeHead(200, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({
            proposal: {
              proposal_id: id,
              status: 'applied',
              action_kind: 'goal.update',
              receipt: { outcome: 'goal_renamed', resource_ids: { goal_id: 'goal-real-1', title: '未确认标题' } },
            },
          }));
          return;
        }
        appliedProposals.push(id);
        coreTitle = appliedProposals.length === 1 ? '🤖 迁移 Workbench UI RSI 目标' : '🧭 Workbench UI RSI 精修';
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({
          proposal: {
            proposal_id: id,
            status: 'applied',
            action_kind: 'goal.update',
            receipt: { outcome: 'goal_renamed', projection_verified: true, resource_ids: { goal_id: 'goal-real-1', title: coreTitle } },
          },
        }));
        return;
      }
      res.writeHead(404).end();
    });
  });
  await new Promise<void>(r => coreServer.listen(0, '127.0.0.1', r));
  const coreUrl = new URL(`http://127.0.0.1:${(coreServer.address() as AddressInfo).port}`);
  const adapters = new Map<string, AgentAdapter>([['claude', new ClaudeAcpAdapter([process.execPath, join(here, 'fixtures/fake-acp.mjs')])]]);
  const workdirs = new Workdirs([cwd], join(dir, 'dirs.json'), join(dir, 'scratch'));
  const store = new Store(dir);
  const manager = new ThreadManager(store, adapters, workdirs, new AttachmentStore(dir));
  const loopx = new LoopxService({ dataDir: dir, adapters, dirs: workdirs, core: coreUrl });
  loopx.attach(manager);
  manager.loopx = loopx;
  try {
    const thread = await manager.createThread({ agent: 'claude', cwd, title: coreTitle, titleBy: 'default' });
    loopx.bindings.set(thread.id, {
      goalId: 'goal-real-1', goalAgentId: 'claude-code', managedAgentId: 'claude-code', goalInstanceId: null,
      workspace: cwd, permission: 'workspace_auto', goalTitle: coreTitle, basis: 'workbench', source: 'launch',
    });
    const source = await loopx.goalNamingSource('goal-real-1');
    assert.deepEqual(source, {
      objective: '我要做一个workbench UI rsi的loop，把只读目标迁到可写目标',
      title: coreTitle,
      agent: 'claude',
      threadId: thread.id,
    });
    // 1. Stale apply retries once and succeeds; syncs Core + binding + default launch thread.
    previewMode = 'stale_once';
    const renamed = await loopx.autoRenameGoal('goal-real-1', '🤖 迁移 Workbench UI RSI 目标', {
      expectedTitle: coreTitle,
      threadId: thread.id,
    });
    assert.deepEqual(renamed, { outcome: 'applied', title: '🤖 迁移 Workbench UI RSI 目标' });
    assert.equal(appliedProposals.length, 1);
    assert.equal(loopx.bindings.get(thread.id)?.goalTitle, '🤖 迁移 Workbench UI RSI 目标');
    assert.equal(manager.threadView(thread.id).title, '🤖 迁移 Workbench UI RSI 目标');
    assert.equal(manager.titleBy(thread.id), 'auto');

    // 2. Re-summarizing a second time ALSO updates the bound launch thread when titleBy === 'auto' and title matches expectedTitle.
    const renamedAgain = await loopx.autoRenameGoal('goal-real-1', '🧭 Workbench UI RSI 精修', {
      expectedTitle: '🤖 迁移 Workbench UI RSI 目标',
      threadId: thread.id,
    });
    assert.deepEqual(renamedAgain, { outcome: 'applied', title: '🧭 Workbench UI RSI 精修' });
    assert.equal(manager.threadView(thread.id).title, '🧭 Workbench UI RSI 精修');
    assert.equal(manager.titleBy(thread.id), 'auto');

    // 3. Stale expectedTitle (e.g. user already renamed the Goal) skips Core mutation cleanly.
    const skipped = await loopx.autoRenameGoal('goal-real-1', '不应该覆盖的名字', {
      expectedTitle: '12-21 | 旧名字',
      threadId: thread.id,
    });
    assert.deepEqual(skipped, { outcome: 'skipped_renamed', title: '🧭 Workbench UI RSI 精修' });
    assert.equal(appliedProposals.length, 2);

    // 4. TOCTOU race between /status.json and preview: canonical_update_basis.current_title mismatch skips apply!
    previewMode = 'toctou_changed';
    const toctouSkipped = await loopx.autoRenameGoal('goal-real-1', '不应覆盖间隙改名', {
      expectedTitle: '🧭 Workbench UI RSI 精修',
      threadId: thread.id,
    });
    assert.deepEqual(toctouSkipped, { outcome: 'skipped_renamed', title: '用户刚在间隙手动改的名' });
    assert.equal(appliedProposals.length, 2);

    // 5. Core rejection, unverified projection, repeated HTTP 409 stale, and Core 503 all map to HttpError (never uncaught CoreError -> 500).
    previewMode = 'rejected';
    await assert.rejects(
      () => loopx.autoRenameGoal('goal-real-1', '被策略拒绝', { expectedTitle: '🧭 Workbench UI RSI 精修', threadId: thread.id }),
      (err: unknown) => err instanceof HttpError && err.status === 409 && /policy_gate/.test(err.message),
    );
    previewMode = 'unverified';
    await assert.rejects(
      () => loopx.autoRenameGoal('goal-real-1', '未确认生效', { expectedTitle: '🧭 Workbench UI RSI 精修', threadId: thread.id }),
      (err: unknown) => err instanceof HttpError && err.status === 502 && /未确认目标标题生效/.test(err.message),
    );
    previewMode = 'stale_always';
    await assert.rejects(
      () => loopx.autoRenameGoal('goal-real-1', '连续过期', { expectedTitle: '🧭 Workbench UI RSI 精修', threadId: thread.id }),
      (err: unknown) => err instanceof HttpError && err.status === 409,
    );
    previewMode = 'status_503';
    await assert.rejects(
      () => loopx.goalNamingSource('goal-real-1'),
      (err: unknown) => err instanceof HttpError && err.status === 502,
    );
  } finally {
    await manager.shutdown();
    await new Promise<void>(r => coreServer.close(() => r()));
    store.close();
    rmSync(dir, { recursive: true, force: true });
  }
});

test('disabling AutoTitle during Core preview (first attempt or stale retry) aborts before applyProposal while enabled control writes once', async () => {
  const initialTitle = '12-29 | 预览窗口停用测试原始标题';
  let coreTitle = initialTitle;
  let previewCount = 0;
  let applyRequests: string[] = [];
  let appliedTitles: string[] = [];
  let failFirstApplyStale = false;
  let onPreview: ((attemptNumber: number) => void) | null = null;

  const coreServer = createServer((req, res) => {
    const chunks: Buffer[] = [];
    req.on('data', c => chunks.push(c as Buffer));
    req.on('end', () => {
      const url = new URL(req.url ?? '/', 'http://127.0.0.1');
      if (req.method === 'GET' && url.pathname === '/status.json') {
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({
          run_history: {
            goals: [{
              id: 'goal-preview-race',
              status: 'active',
              registry_member: true,
              display_name: coreTitle,
              objective: '验证在等待 Core 预览与 stale 重试期间停用自动取名不会写入',
              registered_agents: ['claude-code'],
            }],
          },
        }));
        return;
      }
      if (req.method === 'POST' && url.pathname === '/api/actions/preview') {
        const body = JSON.parse(Buffer.concat(chunks).toString('utf8'));
        previewCount += 1;
        onPreview?.(previewCount);
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({
          proposal: {
            proposal_id: `prop-race-${previewCount}`,
            status: 'preview_ready',
            action_kind: body.action_kind,
            normalized_parameters: body.normalized_parameters,
            canonical_update_basis: { current_title: coreTitle },
          },
        }));
        return;
      }
      if (req.method === 'POST' && url.pathname.startsWith('/api/actions/prop-race-') && url.pathname.endsWith('/apply')) {
        const id = url.pathname.split('/')[3]!;
        applyRequests.push(id);
        if (failFirstApplyStale && applyRequests.length === 1) {
          res.writeHead(409, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({
            ok: false,
            error: 'proposal is stale',
            error_code: 'action_stale',
            proposal: { proposal_id: id, status: 'stale', action_kind: 'goal.update' },
          }));
          return;
        }
        coreTitle = '精简后的目标标题';
        appliedTitles.push(coreTitle);
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({
          proposal: {
            proposal_id: id,
            status: 'applied',
            action_kind: 'goal.update',
            receipt: { outcome: 'goal_renamed', projection_verified: true, resource_ids: { goal_id: 'goal-preview-race', title: coreTitle } },
          },
        }));
        return;
      }
      res.writeHead(404).end();
    });
  });

  await new Promise<void>(r => coreServer.listen(0, '127.0.0.1', r));
  const coreUrl = new URL(`http://127.0.0.1:${(coreServer.address() as AddressInfo).port}`);
  const loopxDir = mkdtempSync(join(tmpdir(), 'loochat-preview-race-'));
  const loopxCwd = join(loopxDir, 'project'); mkdirSync(loopxCwd);
  const adapters = new Map<string, AgentAdapter>([['claude', new ClaudeAcpAdapter([process.execPath, join(here, 'fixtures/fake-acp.mjs')])]]);
  const workdirs = new Workdirs([loopxCwd], join(loopxDir, 'dirs.json'), join(loopxDir, 'scratch'));
  const loopx = new LoopxService({ dataDir: loopxDir, adapters, dirs: workdirs, core: coreUrl });
  const h = await setup({ loopx });
  loopx.attach(h.manager);
  try {
    await h.api('/api/extensions/autotitle/settings', 'PUT', { agent: 'claude' });
    h.manager.askOnce = async () => '精简后的目标标题';

    // 1. Disable during first Core preview before preview_ready returns -> 403, 0 applies, title preserved.
    onPreview = () => { h.extensions.setEnabled(AUTOTITLE_ID, false); };
    const firstDisableRes = await h.api('/api/loopx/goals/goal-preview-race/autotitle', 'POST');
    assert.equal(firstDisableRes.status, 403);
    assert.equal(previewCount, 1);
    assert.equal(applyRequests.length, 0, 'applyProposal must not be called when disabled during first preview');
    assert.equal(appliedTitles.length, 0);
    assert.equal(coreTitle, initialTitle);
    assert.equal(h.autotitle.status().error, null);

    // 2. Disable during second Core preview after a stale apply retry -> 403, no second apply, title preserved.
    previewCount = 0;
    applyRequests = [];
    appliedTitles = [];
    failFirstApplyStale = true;
    onPreview = (attemptNumber) => {
      if (attemptNumber === 2) h.extensions.setEnabled(AUTOTITLE_ID, false);
    };
    h.extensions.setEnabled(AUTOTITLE_ID, true);
    const retryDisableRes = await h.api('/api/loopx/goals/goal-preview-race/autotitle', 'POST');
    assert.equal(retryDisableRes.status, 403);
    assert.equal(previewCount, 2);
    assert.equal(applyRequests.length, 1, 'only the first stale apply ran; second apply after disable must be aborted');
    assert.equal(appliedTitles.length, 0);
    assert.equal(coreTitle, initialTitle);
    assert.equal(h.autotitle.status().error, null);

    // 3. Background scheduleGoal disabled during preview -> silent abort, 0 applies, title preserved.
    previewCount = 0;
    applyRequests = [];
    appliedTitles = [];
    failFirstApplyStale = false;
    onPreview = () => { h.extensions.setEnabled(AUTOTITLE_ID, false); };
    h.extensions.setEnabled(AUTOTITLE_ID, true);
    h.autotitle.scheduleGoal({
      goalId: 'goal-preview-race',
      threadId: null,
      agent: 'claude',
      objective: '验证后台自动取名在预览等待期停用时中止写入',
      initialTitle,
    });
    await wait(() => previewCount === 1);
    await new Promise(r => setTimeout(r, 100));
    assert.equal(applyRequests.length, 0);
    assert.equal(appliedTitles.length, 0);
    assert.equal(coreTitle, initialTitle);
    assert.equal(h.autotitle.status().error, null);

    // 4. Control group (extension stays enabled across stale retry) -> 200, writes once, title updated.
    previewCount = 0;
    applyRequests = [];
    appliedTitles = [];
    failFirstApplyStale = true;
    onPreview = null;
    h.extensions.setEnabled(AUTOTITLE_ID, true);
    const enabledRes = await h.api('/api/loopx/goals/goal-preview-race/autotitle', 'POST');
    assert.equal(enabledRes.status, 200);
    assert.deepEqual(await enabledRes.json(), { title: '精简后的目标标题' });
    assert.equal(previewCount, 2);
    assert.equal(appliedTitles.length, 1);
    assert.equal(coreTitle, '精简后的目标标题');
  } finally {
    await h.close();
    await new Promise<void>(r => coreServer.close(() => r()));
    rmSync(loopxDir, { recursive: true, force: true });
  }
});
