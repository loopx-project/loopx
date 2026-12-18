import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import type { AddressInfo } from 'node:net';
import { AgentRegistry } from '../src/agents.js';
import { AttachmentStore } from '../src/attachments.js';
import { CoordinationManager, coordinationServer } from '../src/coordination.js';
import { createHttpServer, listenPrivate } from '../src/http.js';
import { LinkTokens } from '../src/link-tokens.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { askedText } from '../src/util.js';

const here = dirname(fileURLToPath(import.meta.url));

async function setup() {
  const dir = mkdtempSync(join(tmpdir(), 'loochat-fork-subchat-'));
  const registry = new AgentRegistry(
    ['pi-a', 'pi-b'].map((id) => ({
      id,
      adapter: 'pi',
      label: id,
      command: [process.execPath, join(here, 'fixtures/fake-pi.mjs')],
    })),
    null,
  );
  const store = new Store(join(dir, 'data'));
  const linkTokens = new LinkTokens(join(dir, 'data'));
  await linkTokens.load();
  const manager = new ThreadManager(store, registry.adapters, [dir], new AttachmentStore(dir));
  const coordination = new CoordinationManager(store, manager, join(dir, 'coord.sock'));
  const ipc = coordinationServer(coordination);
  const server = createHttpServer({ manager, linkTokens, token: 'fork-subchat-token', webDir: null, version: 'test' });
  await listenPrivate(ipc, join(dir, 'coord.sock'));
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;

  const req = async (method: string, path: string, body?: unknown, bearer = 'fork-subchat-token') => {
    const res = await fetch(base + path, {
      method,
      headers: {
        ...(bearer ? { Authorization: `Bearer ${bearer}` } : {}),
        ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}),
      },
      ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
    });
    return { status: res.status, ok: res.ok, json: () => res.json() as Promise<any> };
  };

  const idle = async (id: string) => {
    for (let i = 0; i < 300; i++) {
      if (manager.getThread(id).status !== 'running') return;
      await new Promise((r) => setTimeout(r, 20));
    }
    throw new Error(`thread ${id} did not become idle`);
  };

  const close = async () => {
    coordination.dispose();
    await manager.shutdown();
    server.closeAllConnections?.();
    ipc.closeAllConnections?.();
    await new Promise<void>((r) => server.close(() => r()));
    await new Promise<void>((r) => ipc.close(() => r()));
    await linkTokens.flush();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  };

  return { dir, base, store, linkTokens, manager, coordination, req, idle, close };
}

test('grouped fork keeps same cwd, supports optional firstMessage and forkTag, and enables bidirectional on-demand history', async () => {
  const h = await setup();
  try {
    const root = await h.manager.createThread({ agent: 'pi-a', cwd: h.dir, title: '主线重构' });
    await h.manager.startTurn(root.id, { text: '先定主线架构方案', fromUser: true });
    await h.idle(root.id);

    const outsider = await h.manager.createThread({ agent: 'pi-a', cwd: h.dir, title: '无关会话' });
    await h.manager.startTurn(outsider.id, { text: '机密内容', fromUser: true });
    await h.idle(outsider.id);

    const forkARes = await h.req('POST', `/api/threads/${root.id}/fork`, { grouped: true, forkTag: '分析 one page' });
    assert.equal(forkARes.status, 201);
    const forkA = await forkARes.json();
    assert.equal(forkA.cwd, h.dir);
    assert.equal(forkA.forkGroup, root.id);
    assert.equal(forkA.forkTag, '分析 one page');
    assert.equal(forkA.title, '分析 one page');
    assert.equal(forkA.status, 'idle');

    await h.manager.startTurn(forkA.id, { text: '帮我分析 one page 里的指标口径', fromUser: true });
    await h.idle(forkA.id);

    const forkBRes = await h.req('POST', `/api/threads/${root.id}/fork`, {
      grouped: true,
      forkTag: '写代码',
      firstMessage: '给回执补齐状态字段和单测',
    });
    assert.equal(forkBRes.status, 201);
    const forkB = await forkBRes.json();
    assert.equal(forkB.forkGroup, root.id);
    assert.equal(forkB.forkTag, '写代码');
    await h.idle(forkB.id);
    assert.ok(
      h.store.listEvents(forkB.id, 0, -1).some((e) => e.type === 'turn.started' && String(e.data.text).includes('给回执补齐状态字段和单测')),
      'firstMessage starts a turn in the forked sub-conversation',
    );

    const patchRes = await h.req('PATCH', `/api/threads/${forkA.id}`, { forkTag: '指标分析' });
    assert.equal(patchRes.status, 200);
    assert.equal((await patchRes.json()).forkTag, '指标分析');

    const rootReadsA = (await h.manager.references.command(root.id, { op: 'history', target: forkA.id, userInputs: true })) as any;
    assert.ok(Array.isArray(rootReadsA.inputs) && rootReadsA.inputs.some((i: any) => String(i.text).includes('指标口径')));

    const bReadsA = (await h.manager.references.command(forkB.id, { op: 'history', target: forkA.id, userInputs: true })) as any;
    assert.ok(Array.isArray(bReadsA.inputs) && bReadsA.inputs.some((i: any) => String(i.text).includes('指标口径')));

    const aReadsRoot = (await h.manager.references.command(forkA.id, { op: 'history', target: root.id, userInputs: true })) as any;
    assert.ok(Array.isArray(aReadsRoot.inputs) && aReadsRoot.inputs.some((i: any) => String(i.text).includes('主线架构方案')));

    await assert.rejects(
      h.manager.references.command(root.id, { op: 'history', target: outsider.id, userInputs: true }),
      /outside handover chain/,
    );
    await assert.rejects(
      h.manager.references.command(outsider.id, { op: 'history', target: forkA.id, userInputs: true }),
      /outside handover chain/,
    );

    await h.manager.startTurn(root.id, { text: '主线继续', fromUser: true });
    await h.idle(root.id);
    const rootTurn = h.store.listEvents(root.id, 0, -1).filter((e) => e.type === 'turn.started').at(-1)!;
    const rawPrompt = String(rootTurn.data.text);
    assert.match(rawPrompt, /<loopx-context kind="forks">[\s\S]*\[指标分析\][\s\S]*<\/loopx-context>/);
    assert.match(rawPrompt, /<loopx-context kind="forks">[\s\S]*\[写代码\][\s\S]*<\/loopx-context>/);
    assert.equal(askedText(rawPrompt), '主线继续');
    assert.equal(h.store.getThread(root.id)!.preview, '主线继续');

    const handed = await h.manager.forkThread(forkB.id, {
      agent: 'pi-b',
      grouped: true,
      lightweight: true,
      continueFromSource: true,
      forkKind: 'handoff',
      forkTag: forkB.forkTag,
      firstMessage: '继续写代码',
    });
    await h.idle(handed.id);
    assert.equal(handed.forkGroup, root.id);
    assert.equal(handed.forkTag, '写代码');
    assert.ok(h.manager.forkFamilyIds(root.id).has(handed.id));
    assert.ok(h.manager.forkFamilyIds(handed.id).has(forkA.id));

    const lightRes = await h.req('POST', `/api/threads/${root.id}/fork`, {
      grouped: true,
      lightweight: true,
      forkTag: '轻量讨论',
    });
    assert.equal(lightRes.status, 201);
    const light = await lightRes.json();
    assert.equal(light.forkGroup, root.id);
    assert.equal(light.forkTag, '轻量讨论');
    assert.equal(light.agentSessionId, null);
    assert.equal(h.store.listEventsOfType(light.id, 'turn.started').length, 0);

    await h.manager.startTurn(light.id, { text: '只聊轻量新话题', fromUser: true });
    await h.idle(light.id);
    const lightTurn = h.store.listEventsOfType(light.id, 'turn.started').at(-1)!;
    assert.match(String(lightTurn.data.text), /<loopx-context kind="forks">[\s\S]*主线重构[\s\S]*<\/loopx-context>/);
    const lightReadsRoot = (await h.manager.references.command(light.id, { op: 'history', target: root.id, userInputs: true })) as any;
    assert.ok(Array.isArray(lightReadsRoot.inputs) && lightReadsRoot.inputs.some((i: any) => String(i.text).includes('主线架构方案')));

    // Cross-agent lightweight fork: switch to another agent (e.g. when quota runs out) and pull parent history on demand.
    const badFullAcross = await h.req('POST', `/api/threads/${root.id}/fork`, {
      grouped: true,
      lightweight: false,
      agent: 'pi-b',
    });
    assert.equal(badFullAcross.status, 400);

    const crossRes = await h.req('POST', `/api/threads/${root.id}/fork`, {
      grouped: true,
      lightweight: true,
      agent: 'pi-b',
      forkTag: '换号续跑',
      firstMessage: '上一个没额度了，你继续主线重构任务',
    });
    assert.equal(crossRes.status, 201);
    const cross = await crossRes.json();
    assert.equal(cross.agent, 'pi-b');
    assert.equal(cross.forkGroup, root.id);
    assert.equal(cross.forkTag, '换号续跑');
    assert.equal(cross.model, null);
    await h.idle(cross.id);
    const crossTurn = h.store.listEventsOfType(cross.id, 'turn.started').at(-1)!;
    assert.match(String(crossTurn.data.text), /<loopx-context kind="forks">[\s\S]*主线重构[\s\S]*<\/loopx-context>/);
    const crossReadsRoot = (await h.manager.references.command(cross.id, { op: 'history', target: root.id, userInputs: true })) as any;
    assert.ok(Array.isArray(crossReadsRoot.inputs) && crossReadsRoot.inputs.some((i: any) => String(i.text).includes('主线架构方案')));
  } finally {
    await h.close();
  }
});

test('lightweight fork succeeds while the source thread is running (including before its first turn finishes)', async () => {
  const h = await setup();
  try {
    // 1. Start a slow first turn so the root thread is actively running before any turn has completed.
    const root = await h.manager.createThread({ agent: 'pi-a', cwd: h.dir, title: '运行中主线' });
    await h.manager.startTurn(root.id, { text: 'slow 正在执行长任务', fromUser: true });
    for (let i = 0; i < 100 && h.manager.getThread(root.id).status !== 'running'; i++) {
      await new Promise((r) => setTimeout(r, 10));
    }
    assert.equal(h.manager.getThread(root.id).status, 'running');

    // Full fork before agentSessionId exists (400) or while a later turn runs (409) is still refused.
    const fullBeforeSession = await h.req('POST', `/api/threads/${root.id}/fork`, { grouped: true });
    assert.ok(fullBeforeSession.status === 400 || fullBeforeSession.status === 409, `expected 400 or 409, got ${fullBeforeSession.status}`);

    // 2. Quick lightweight fork (no firstMessage) succeeds immediately while root is running.
    const quickRes = await h.req('POST', `/api/threads/${root.id}/fork`, {
      grouped: true,
      lightweight: true,
    });
    assert.equal(quickRes.status, 201);
    const quick = await quickRes.json();
    assert.equal(quick.forkGroup, root.id);
    assert.equal(quick.agentSessionId, null);
    assert.equal(quick.status, 'idle');
    assert.equal(h.manager.getThread(root.id).status, 'running');

    // 3. Lightweight fork with firstMessage runs concurrently in the background while root keeps running.
    const bgRes = await h.req('POST', `/api/threads/${root.id}/fork`, {
      grouped: true,
      lightweight: true,
      forkTag: '并行查问题',
      firstMessage: '帮我查个无关的小问题',
    });
    assert.equal(bgRes.status, 201);
    const bg = await bgRes.json();
    await h.idle(bg.id);
    assert.equal(h.manager.getThread(root.id).status, 'running');

    const bgTurn = h.store.listEventsOfType(bg.id, 'turn.started').at(-1)!;
    assert.match(String(bgTurn.data.text), /<loopx-context kind="forks">[\s\S]*运行中主线[\s\S]*运行中[\s\S]*<\/loopx-context>/);
    const bgReadsRoot = (await h.manager.references.command(bg.id, { op: 'history', target: root.id, userInputs: true })) as any;
    assert.ok(Array.isArray(bgReadsRoot.inputs) && bgReadsRoot.inputs.some((i: any) => String(i.text).includes('正在执行长任务')));

    // 4. fork-options accepts ?lightweight=1 cleanly.
    const optsRes = await h.req('GET', `/api/threads/${root.id}/fork-options?lightweight=1`);
    assert.equal(optsRes.status, 200);
    const opts = await optsRes.json();
    assert.equal(opts.worktree.available, false);

    // 5. After a turn finishes (agentSessionId established) and a second turn runs, full fork returns 409 while lightweight still returns 201.
    await h.manager.cancelTurn(root.id);
    await h.idle(root.id);
    await h.manager.startTurn(root.id, { text: '建立会话', fromUser: true });
    await h.idle(root.id);
    assert.ok(h.manager.getThread(root.id).agentSessionId);
    await h.manager.startTurn(root.id, { text: 'slow 二轮运行中', fromUser: true });
    for (let i = 0; i < 100 && h.manager.getThread(root.id).status !== 'running'; i++) {
      await new Promise((r) => setTimeout(r, 10));
    }
    assert.equal((await h.req('POST', `/api/threads/${root.id}/fork`, { grouped: true })).status, 409);
    assert.equal((await h.req('POST', `/api/threads/${root.id}/fork`, { grouped: true, lightweight: true })).status, 201);

    // Cleanly stop the slow turn on root.
    await h.manager.cancelTurn(root.id);
    await h.idle(root.id);
  } finally {
    await h.close();
  }
});

test('lightweight fork supports cross-agent continuation with 0-token Arm 2 anchor, forkKind, and promote', async () => {
  const h = await setup();
  try {
    const root = await h.manager.createThread({ agent: 'pi-a', cwd: h.dir, title: '主线优化' });
    for (const msg of ['第1轮问题', '第2轮方案A与C', '第3轮确认约束', '第4轮最后进度']) {
      await h.manager.startTurn(root.id, { text: msg, fromUser: true });
      await h.idle(root.id);
    }

    // Cross-agent lightweight fork with continueFromSource starts Turn 1 automatically.
    const contRes = await h.req('POST', `/api/threads/${root.id}/fork`, {
      grouped: true,
      lightweight: true,
      agent: 'pi-b',
      continueFromSource: true,
    });
    assert.equal(contRes.status, 201);
    const cont = await contRes.json();
    assert.equal(cont.agent, 'pi-b');
    assert.equal(cont.forkGroup, root.id);
    assert.equal(cont.title, '主线优化（继续）');
    await h.idle(cont.id);

    const starts = h.store.listEventsOfType(cont.id, 'turn.started');
    assert.equal(starts.length, 1);
    const rawPrompt = String(starts[0].data.text);
    // Prompt carries 0-token Arm 2 paired last-3-turns Q&A anchor + paired `loopx-context history --turns 6` pointer.
    assert.match(rawPrompt, /<loopx-context kind="fork-anchor">/);
    assert.match(rawPrompt, /共 4 轮/);
    assert.doesNotMatch(rawPrompt, /第1轮问题/, 'anchor keeps only the last 3 turns');
    assert.match(rawPrompt, /第2轮方案A与C/);
    assert.match(rawPrompt, /第3轮确认约束/);
    assert.match(rawPrompt, /第4轮最后进度/);
    assert.match(rawPrompt, /hi there 第4轮最后进度/, 'anchor includes paired assistant answers');
    assert.match(rawPrompt, new RegExp(`loopx-context history ${root.id} --turns 6`));
    // <loopx-context kind="forks"> also points to paired --turns 6 rather than --user-inputs alone.
    assert.match(rawPrompt, /<loopx-context kind="forks">[\s\S]*--turns 6[\s\S]*<\/loopx-context>/);
    // Visible displayText & preview never leak <loopx-context kind="fork-anchor">.
    assert.equal(askedText(rawPrompt), '接着上面的事情继续做');
    assert.equal(String(starts[0].data.displayText ?? ''), '接着上面的事情继续做');
    assert.equal(h.store.getThread(cont.id)!.preview, '接着上面的事情继续做');

    // Turn 2 on the same lightweight fork must NOT re-inject <loopx-context kind="fork-anchor">.
    await h.manager.startTurn(cont.id, { text: '第二轮追问', fromUser: true });
    await h.idle(cont.id);
    const turn2Prompt = String(h.store.listEventsOfType(cont.id, 'turn.started').at(-1)!.data.text);
    assert.doesNotMatch(turn2Prompt, /<loopx-context kind="fork-anchor">/);

    // Cross-agent lightweight fork can still read parent history on demand.
    const historyRead = (await h.manager.references.command(cont.id, { op: 'history', target: root.id, turns: 2 })) as any;
    assert.ok(Array.isArray(historyRead.turns) && historyRead.turns.length === 2);

    // Derived kinds (`fork`, `handoff`, `ask`) persist across fork/create and can be promoted out to top-level topics.
    assert.equal(cont.forkKind, 'handoff');
    const nativeRes = await h.req('POST', `/api/threads/${root.id}/fork`, { grouped: true, lightweight: false, forkKind: 'fork' });
    assert.equal(nativeRes.status, 201);
    const nativeFork = await nativeRes.json();
    assert.equal(nativeFork.forkGroup, root.id);
    assert.equal(nativeFork.forkKind, 'fork');

    const askRes = await h.req('POST', '/api/threads', {
      agent: 'pi-a',
      cwd: h.dir,
      title: '追问：默认标签',
      forkGroup: cont.id, // nesting under a child resolves flatly to the root topic
      forkKind: 'ask',
    });
    assert.equal(askRes.status, 201);
    const ask = await askRes.json();
    assert.equal(ask.forkGroup, root.id);
    assert.equal(ask.forkKind, 'ask');

    const promoteRes = await h.req('PATCH', `/api/threads/${ask.id}`, { forkGroup: null });
    assert.equal(promoteRes.status, 200);
    const promoted = await promoteRes.json();
    assert.equal(promoted.forkGroup, null);
    assert.equal(promoted.forkKind, null);
  } finally {
    await h.close();
  }
});

test('rejected model or forkTag validation with worktree leaves zero orphan git worktree, branch, or SQLite thread', async () => {
  const h = await setup();
  try {
    const repo = join(h.dir, 'repo');
    mkdirSync(repo, { recursive: true });
    const git = (...args: string[]) => execFileSync('git', args, { cwd: repo, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] });
    git('init', '-q', '-b', 'main');
    git('config', 'user.email', 'test@example.com');
    git('config', 'user.name', 'Test');
    git('config', 'commit.gpgsign', 'false');
    writeFileSync(join(repo, 'README.md'), 'hello\n');
    git('add', 'README.md');
    git('commit', '-qm', 'initial');

    const root = await h.manager.createThread({ agent: 'pi-a', cwd: repo, title: 'Worktree 校验主线' });
    const worktreesBefore = git('worktree', 'list', '--porcelain');
    const branchesBefore = git('branch', '--list');
    const threadsBefore = h.manager.listThreads().length;

    // Invalid model with worktree: true must fail with 400 and leave zero orphan git worktree, branch, or thread.
    const badModel = await h.req('POST', `/api/threads/${root.id}/fork`, {
      grouped: true,
      lightweight: true,
      worktree: true,
      model: 'stale/removed-model',
    });
    assert.equal(badModel.status, 400);
    assert.equal(git('worktree', 'list', '--porcelain'), worktreesBefore);
    assert.equal(git('branch', '--list'), branchesBefore);
    assert.equal(h.manager.listThreads().length, threadsBefore);

    // Overlong forkTag with worktree: true must also fail before creating any git worktree or branch.
    const badTag = await h.req('POST', `/api/threads/${root.id}/fork`, {
      grouped: true,
      lightweight: true,
      worktree: true,
      forkTag: 'x'.repeat(41),
    });
    assert.equal(badTag.status, 400);
    assert.equal(git('worktree', 'list', '--porcelain'), worktreesBefore);
    assert.equal(git('branch', '--list'), branchesBefore);
    assert.equal(h.manager.listThreads().length, threadsBefore);

    // A valid request afterwards creates exactly one linked worktree, branch, and SQLite thread.
    const okRes = await h.req('POST', `/api/threads/${root.id}/fork`, {
      grouped: true,
      lightweight: true,
      worktree: true,
      model: 'fake/plain',
    });
    assert.equal(okRes.status, 201);
    const created = await okRes.json();
    assert.equal(created.model, 'fake/plain');
    assert.ok(created.worktree?.root && existsSync(created.worktree.root));
    assert.ok(created.worktree?.branch);
    const worktreeCount = git('worktree', 'list', '--porcelain').split('\n').filter((l) => l.startsWith('worktree ')).length;
    const branchCount = git('branch', '--list').trim().split('\n').filter(Boolean).length;
    assert.equal(worktreeCount, 2, 'main checkout plus exactly one linked worktree');
    assert.equal(branchCount, 2, 'main branch plus exactly one linked fork branch');
    assert.equal(h.manager.listThreads().length, threadsBefore + 1);
  } finally {
    await h.close();
  }
});

test('lightweight fork accepts images (with text or image-only), validates effort before creating threads, and rejects non-image models', async () => {
  const PNG_1X1 = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII=';
  const h = await setup();
  try {
    const root = await h.manager.createThread({ agent: 'pi-a', cwd: h.dir, title: '接力带图主线' });
    await h.manager.startTurn(root.id, { text: '主线先排查接口', fromUser: true });
    await h.idle(root.id);

    const threadsBefore = h.manager.listThreads().length;
    const badRes = await h.req('POST', `/api/threads/${root.id}/fork`, {
      grouped: true,
      lightweight: true,
      forkKind: 'handoff',
      agent: 'pi-b',
      model: 'fake/plain',
      firstMessage: '看图',
      images: [{ data: PNG_1X1, mimeType: 'image/png' }],
    });
    assert.equal(badRes.status, 400);
    assert.equal(h.manager.listThreads().length, threadsBefore, 'rejected image fork must not leave an orphan thread');

    const withTextRes = await h.req('POST', `/api/threads/${root.id}/fork`, {
      grouped: true,
      lightweight: true,
      forkKind: 'handoff',
      agent: 'pi-b',
      firstMessage: '结合这张图继续定位',
      images: [{ data: PNG_1X1, mimeType: 'image/png' }],
    });
    assert.equal(withTextRes.status, 201);
    const withText = await withTextRes.json();
    assert.equal(withText.title, '结合这张图继续定位');
    await h.idle(withText.id);
    const withTextStart = h.store.listEventsOfType(withText.id, 'turn.started')[0];
    assert.ok(withTextStart);
    assert.equal(Array.isArray(withTextStart.data.images) && withTextStart.data.images.length, 1);
    assert.match(String(withTextStart.data.text), /<loopx-context kind="fork-anchor">/);
    assert.equal(String(withTextStart.data.displayText ?? ''), '结合这张图继续定位');

    const imageOnlyRes = await h.req('POST', `/api/threads/${root.id}/fork`, {
      grouped: true,
      lightweight: true,
      forkKind: 'handoff',
      agent: 'pi-b',
      images: [{ data: PNG_1X1, mimeType: 'image/png' }],
    });
    assert.equal(imageOnlyRes.status, 201);
    const imageOnly = await imageOnlyRes.json();
    assert.equal(imageOnly.title, '接力带图主线（继续）');
    await h.idle(imageOnly.id);
    const imageOnlyStart = h.store.listEventsOfType(imageOnly.id, 'turn.started')[0];
    assert.ok(imageOnlyStart);
    assert.equal(Array.isArray(imageOnlyStart.data.images) && imageOnlyStart.data.images.length, 1);
    assert.match(String(imageOnlyStart.data.text), /<loopx-context kind="fork-anchor">/);
    assert.match(String(imageOnlyStart.data.text), /主线先排查接口/);
    assert.equal(String(imageOnlyStart.data.displayText ?? ''), '');

    const threadsBeforeBadEffort = h.manager.listThreads().length;
    const badEffortRes = await h.req('POST', `/api/threads/${root.id}/fork`, {
      grouped: true,
      lightweight: true,
      forkKind: 'handoff',
      agent: 'pi-b',
      model: 'fake/think',
      effort: 'bogus-effort',
    });
    assert.equal(badEffortRes.status, 400);
    assert.equal(h.manager.listThreads().length, threadsBeforeBadEffort, 'invalid effort must not leave an orphan thread');

    const withEffortRes = await h.req('POST', `/api/threads/${root.id}/fork`, {
      grouped: true,
      lightweight: true,
      forkKind: 'handoff',
      agent: 'pi-b',
      model: 'fake/think',
      effort: 'high',
      continueFromSource: true,
    });
    assert.equal(withEffortRes.status, 201);
    const withEffort = await withEffortRes.json();
    assert.equal(withEffort.model, 'fake/think');
    assert.equal(withEffort.effort, 'high');
    await h.idle(withEffort.id);
  } finally {
    await h.close();
  }
});

test('path-1 fork result return round-trip: failure recovery, idempotent handback, busy-main guard, idempotent adoption, and sibling preservation', async () => {
  const h = await setup();
  try {
    const root = await h.manager.createThread({ agent: 'pi-a', cwd: h.dir, title: '主对话重构' });
    await h.manager.startTurn(root.id, { text: '先定主对话接口契约', fromUser: true });
    await h.idle(root.id);
    const rootInitialTurns = h.store.listEventsOfType(root.id, 'turn.started').length;

    // 1. Fork childA without firstMessage: before any new child turn finishes, handback is rejected (no_post_fork_turn).
    const forkARes = await h.req('POST', `/api/threads/${root.id}/fork`, {
      grouped: true,
      forkTag: '写回执',
    });
    assert.equal(forkARes.status, 201);
    const childA = await forkARes.json();

    const preTurnStatus = await (await h.req('GET', `/api/threads/${childA.id}/fork-result`)).json();
    assert.equal(preTurnStatus.eligible, false);
    assert.equal(preTurnStatus.reason, 'no_post_fork_turn');
    assert.equal(preTurnStatus.rootId, root.id);
    assert.equal(preTurnStatus.latestReturn, null);
    assert.equal((await h.req('POST', `/api/threads/${childA.id}/fork-result`)).status, 409);

    // 2. While childA is running, handback is rejected (running).
    await h.manager.startTurn(childA.id, { text: 'slow 后台跑分析', fromUser: true });
    for (let i = 0; i < 100 && h.manager.getThread(childA.id).status !== 'running'; i++) {
      await new Promise((r) => setTimeout(r, 10));
    }
    const runningStatus = await (await h.req('GET', `/api/threads/${childA.id}/fork-result`)).json();
    assert.equal(runningStatus.eligible, false);
    assert.equal(runningStatus.reason, 'running');
    assert.equal((await h.req('POST', `/api/threads/${childA.id}/fork-result`)).status, 409);
    await h.manager.cancelTurn(childA.id);
    await h.idle(childA.id);

    // 3. Cancelled or failed child turn is rejected (turn_not_ok) and does not pollute main mailbox; retry after healthy turn succeeds.
    await h.manager.startTurn(childA.id, { text: 'fail 子对话报错', fromUser: true });
    await h.idle(childA.id);
    const failedStatus = await (await h.req('GET', `/api/threads/${childA.id}/fork-result`)).json();
    assert.equal(failedStatus.eligible, false);
    assert.equal(failedStatus.reason, 'turn_not_ok');
    assert.equal((await h.req('POST', `/api/threads/${childA.id}/fork-result`)).status, 409);
    assert.deepEqual(await (await h.req('GET', `/api/threads/${root.id}/fork-results`)).json(), []);

    await h.manager.startTurn(childA.id, { text: '已补齐回执字段并跑通 12 个单测', fromUser: true });
    await h.idle(childA.id);
    const readyStatus = await (await h.req('GET', `/api/threads/${childA.id}/fork-result`)).json();
    assert.equal(readyStatus.eligible, true);
    assert.equal(readyStatus.rootId, root.id);
    assert.equal(readyStatus.latestReturn, null);

    // 4. Concurrent duplicate handbacks are idempotent and never start a turn on root.
    const [ret1, ret2] = await Promise.all([
      h.req('POST', `/api/threads/${childA.id}/fork-result`),
      h.req('POST', `/api/threads/${childA.id}/fork-result`),
    ]);
    assert.equal(ret1.status, 200);
    assert.equal(ret2.status, 200);
    const resA = await ret1.json();
    const resA2 = await ret2.json();
    assert.equal(resA.id, resA2.id);
    assert.equal(resA.referenceId, resA2.referenceId);
    assert.equal(resA.adopted, false);
    assert.match(String(resA.text), /已补齐回执字段并跑通 12 个单测/);
    assert.equal(h.store.listEventsOfType(root.id, 'turn.started').length, rootInitialTurns, 'handback must never auto-start a main turn');

    // 5. Fork a second background sub-conversation childB and return its result too.
    const forkBRes = await h.req('POST', `/api/threads/${root.id}/fork`, {
      grouped: true,
      lightweight: true,
      forkTag: '查监控',
      firstMessage: '核对指标基线平稳',
    });
    assert.equal(forkBRes.status, 201);
    const childB = await forkBRes.json();
    await h.idle(childB.id);
    const childBEventsBefore = h.store.listEvents(childB.id, 0, -1).length;
    const retB = await h.req('POST', `/api/threads/${childB.id}/fork-result`);
    assert.equal(retB.status, 200);
    const resB = await retB.json();

    const listed = await (await h.req('GET', `/api/threads/${root.id}/fork-results`)).json();
    assert.equal(listed.length, 2);
    assert.ok(listed.every((entry: any) => entry.adopted === false));

    // 6. While root is busy, adoption returns 409 and preserves adopted=false for clean retry.
    await h.manager.startTurn(root.id, { text: 'slow 主线忙', fromUser: true });
    for (let i = 0; i < 100 && h.manager.getThread(root.id).status !== 'running'; i++) {
      await new Promise((r) => setTimeout(r, 10));
    }
    const busyAdopt = await h.req('POST', `/api/threads/${root.id}/fork-results/${resA.id}/continue`, {
      prompt: '合入主线清单',
    });
    assert.equal(busyAdopt.status, 409);
    const afterBusy = await (await h.req('GET', `/api/threads/${root.id}/fork-results`)).json();
    assert.equal(afterBusy.find((r: any) => r.id === resA.id).adopted, false);
    await h.manager.cancelTurn(root.id);
    await h.idle(root.id);

    // 7. Concurrent duplicate adoption calls start strictly one turn with reserved turnId === result.id.
    const rootTurnsBeforeAdopt = h.store.listEventsOfType(root.id, 'turn.started').length;
    const [adopt1, adopt2] = await Promise.all([
      h.req('POST', `/api/threads/${root.id}/fork-results/${resA.id}/continue`, { prompt: '合入主线清单' }),
      h.req('POST', `/api/threads/${root.id}/fork-results/${resA.id}/continue`, { prompt: '合入主线清单' }),
    ]);
    assert.equal(adopt1.status, 202);
    assert.equal(adopt2.status, 202);
    const adoptBody1 = await adopt1.json();
    const adoptBody2 = await adopt2.json();
    assert.equal(adoptBody1.turnId, resA.id);
    assert.equal(adoptBody2.turnId, resA.id);
    assert.equal(adoptBody1.adopted, true);
    assert.equal(adoptBody2.adopted, true);
    assert.ok(adoptBody1.deduplicated !== adoptBody2.deduplicated, 'one winner starts the turn and the concurrent duplicate deduplicates');
    await h.idle(root.id);

    const rootStartsAfter = h.store.listEventsOfType(root.id, 'turn.started');
    assert.equal(rootStartsAfter.length, rootTurnsBeforeAdopt + 1, 'duplicate adoption must never execute twice');
    const adoptedStart = rootStartsAfter.at(-1)!;
    assert.equal(adoptedStart.turnId, resA.id);
    assert.equal(adoptedStart.data.userOrigin, 'person');
    assert.match(String(adoptedStart.data.displayText ?? ''), /<loopx-context kind="references">/);
    assert.match(String(adoptedStart.data.displayText ?? ''), /带上「写回执」的结果继续：合入主线清单/);
    assert.match(String(adoptedStart.data.text ?? ''), new RegExp(`loopx-context history ${childA.id} --turns 6`));
    assert.match(String(adoptedStart.data.text ?? ''), new RegExp(`loopx-context references ${resA.referenceId} --turn '?${resA.sourceTurnId}'?`));
    assert.doesNotMatch(String(adoptedStart.data.text ?? ''), /\bloochat\b/);

    // Subsequent duplicate adoption after completion is also a harmless deduplicated no-op.
    const adoptAgain = await h.req('POST', `/api/threads/${root.id}/fork-results/${resA.id}/continue`);
    assert.equal(adoptAgain.status, 202);
    assert.deepEqual(await adoptAgain.json(), { turnId: resA.id, adopted: true, deduplicated: true });
    assert.equal(h.store.listEventsOfType(root.id, 'turn.started').length, rootTurnsBeforeAdopt + 1);

    // 8. Child conversations and unaccepted sibling return (resB) remain intact.
    const childAAfter = await (await h.req('GET', `/api/threads/${childA.id}/fork-result`)).json();
    assert.equal(childAAfter.latestReturn.adopted, true);
    assert.equal(h.store.getThread(childA.id)?.archivedAt, null);
    assert.equal(h.store.listEvents(childB.id, 0, -1).length, childBEventsBefore);
    const finalMailbox = await (await h.req('GET', `/api/threads/${root.id}/fork-results`)).json();
    assert.equal(finalMailbox.find((r: any) => r.id === resA.id).adopted, true);
    assert.equal(finalMailbox.find((r: any) => r.id === resB.id).adopted, false);
  } finally {
    await h.close();
  }
});

test('fork-result enforces auth, read-only link tokens, cross-thread 403 isolation, promoted-topic isolation, and #10814 session-retrieval snapshot bounds', async () => {
  const h = await setup();
  try {
    h.store.saveHubSetting('workerSessionRetrieval', { enabled: true });
    const readLink = await h.linkTokens.issue(1, 'read');

    const root = await h.manager.createThread({ agent: 'pi-a', cwd: h.dir, title: '主线安全评审' });
    await h.manager.startTurn(root.id, { text: '主线准备安全评审', fromUser: true });
    await h.idle(root.id);

    const outsider = await h.manager.createThread({ agent: 'pi-a', cwd: h.dir, title: '外部独立会话' });
    await h.manager.startTurn(outsider.id, { text: '外部会话内容', fromUser: true });
    await h.idle(outsider.id);

    const hop1Res = await h.req('POST', `/api/threads/${root.id}/fork`, {
      grouped: true,
      lightweight: true,
      forkTag: '鉴权前置跳',
      firstMessage: '前置派发核查准备',
    });
    assert.equal(hop1Res.status, 201);
    const hop1 = await hop1Res.json();
    await h.idle(hop1.id);

    const childRes = await h.req('POST', `/api/threads/${hop1.id}/fork`, {
      grouped: true,
      lightweight: true,
      forkTag: '鉴权核查',
      firstMessage: '核查通过：快照锚点 SNAPSHOT_ALPHA_OK',
    });
    assert.equal(childRes.status, 201);
    const child = await childRes.json();
    await h.idle(child.id);

    // 1. Bad or missing bearer token fails closed with 401.
    assert.equal((await h.req('GET', `/api/threads/${child.id}/fork-result`, undefined, 'wrong-token')).status, 401);
    assert.equal((await h.req('POST', `/api/threads/${child.id}/fork-result`, undefined, 'wrong-token')).status, 401);
    assert.equal((await h.req('GET', `/api/threads/${root.id}/fork-results`, undefined, '')).status, 401);

    // 2. Read-only link token (`wl_...`) permits GET inspection but refuses POST handback with 403.
    assert.equal((await h.req('GET', `/api/threads/${child.id}/fork-result`, undefined, readLink.token)).status, 200);
    assert.equal((await h.req('POST', `/api/threads/${child.id}/fork-result`, undefined, readLink.token)).status, 403);

    // Operator returns the child result.
    const handbackRes = await h.req('POST', `/api/threads/${child.id}/fork-result`);
    assert.equal(handbackRes.status, 200);
    const returned = await handbackRes.json();
    assert.ok(returned.referenceId);
    assert.equal(typeof returned.snapshotSeq, 'number');

    // Read-only link token can view main fork-results list/detail, but cannot adopt (`continue`) -> 403.
    assert.equal((await h.req('GET', `/api/threads/${root.id}/fork-results`, undefined, readLink.token)).status, 200);
    assert.equal((await h.req('GET', `/api/threads/${root.id}/fork-results/${returned.id}`, undefined, readLink.token)).status, 200);
    assert.equal((await h.req('POST', `/api/threads/${root.id}/fork-results/${returned.id}/continue`, undefined, readLink.token)).status, 403);

    // 3. Cross-thread reads & adoption attempts fail closed with 403 (and 404 only for non-existent result IDs).
    assert.deepEqual(await (await h.req('GET', `/api/threads/${outsider.id}/fork-results`)).json(), []);
    assert.equal((await h.req('GET', `/api/threads/${outsider.id}/fork-results/${returned.id}`)).status, 403);
    assert.equal((await h.req('POST', `/api/threads/${outsider.id}/fork-results/${returned.id}/continue`)).status, 403);
    assert.equal((await h.req('POST', `/api/threads/${child.id}/fork-results/${returned.id}/continue`)).status, 403);
    assert.equal((await h.req('GET', `/api/threads/${root.id}/fork-results/nonexistent-result-id`)).status, 404);

    // 4. Root adopts the returned result, receiving the pinned ContextReference grant.
    const adoptRes = await h.req('POST', `/api/threads/${root.id}/fork-results/${returned.id}/continue`);
    assert.equal(adoptRes.status, 202);
    await h.idle(root.id);

    // 5. Promote child to an independent topic (`forkGroup: null`) and run a newer private turn on it.
    const promoteRes = await h.req('PATCH', `/api/threads/${child.id}`, { forkGroup: null });
    assert.equal(promoteRes.status, 200);
    await h.manager.startTurn(child.id, { text: '独立话题后续机密 POST_PROMOTE_SECRET', fromUser: true });
    await h.idle(child.id);

    // Promoted topic does NOT inherit root's fork-results mailbox.
    assert.deepEqual(await (await h.req('GET', `/api/threads/${child.id}/fork-results`)).json(), []);

    // Root retains read access to the adopted snapshot up to snapshotSeq (both via ContextReferences.read and #10814 WorkerSessionRetrieval),
    // and CANNOT read turns appended to the promoted child after snapshotSeq.
    const refRead = h.manager.references.read(root.id, { id: returned.referenceId, turn: returned.sourceTurnId }) as any;
    assert.match(JSON.stringify(refRead), /SNAPSHOT_ALPHA_OK/);
    assert.doesNotMatch(JSON.stringify(refRead), /POST_PROMOTE_SECRET/);

    const sessionHit = await h.manager.references.command(root.id, {
      op: 'session',
      scope: 'handover',
      target: child.id,
      operation: 'search',
      query: 'SNAPSHOT_ALPHA_OK',
      execute: true,
    }) as any;
    assert.equal(sessionHit.receipt.status, 'completed');
    assert.ok((sessionHit.context.hits ?? []).length >= 1);

    const sessionAfterCap = await h.manager.references.command(root.id, {
      op: 'session',
      scope: 'handover',
      target: child.id,
      operation: 'search',
      query: 'POST_PROMOTE_SECRET',
      execute: true,
    }) as any;
    assert.equal(sessionAfterCap.receipt.status, 'empty');
    assert.equal((sessionAfterCap.context.hits ?? []).length, 0);

    // Outsider is strictly refused across ContextReferences.read, history, and #10814 session retrieval.
    assert.throws(
      () => h.manager.references.read(outsider.id, { id: returned.referenceId, turn: returned.sourceTurnId }),
      (err: any) => err?.status === 403,
    );
    await assert.rejects(
      h.manager.references.command(outsider.id, { op: 'history', target: child.id, turns: 2 }),
      (err: any) => err?.status === 403,
    );
    const outsiderSession = await h.manager.references.command(outsider.id, {
      op: 'session',
      scope: 'handover',
      target: child.id,
      operation: 'search',
      query: 'SNAPSHOT_ALPHA_OK',
      execute: true,
    }) as any;
    assert.equal(outsiderSession.receipt.status, 'scope_rejected');
  } finally {
    await h.close();
  }
});

test('multi-hop child handoff returns to root mailbox and emits live fork-results.changed SSE notifications', async () => {
  const h = await setup();
  const ac = new AbortController();
  try {
    const root = await h.manager.createThread({ agent: 'pi-a', cwd: h.dir, title: '主线多跳验证' });
    await h.manager.startTurn(root.id, { text: '启动主线', fromUser: true });
    await h.idle(root.id);

    let forkResultChangedCount = 0;
    const streamPromise = (async () => {
      const res = await fetch(`${h.base}/api/threads/${root.id}/stream?view=history&forkResults=1`, {
        headers: { Authorization: 'Bearer fork-subchat-token' },
        signal: ac.signal,
      });
      assert.equal(res.status, 200);
      const decoder = new TextDecoder();
      let buf = '';
      for await (const chunk of res.body as any) {
        buf += decoder.decode(chunk, { stream: true });
        const parts = buf.split('\n\n');
        buf = parts.pop() ?? '';
        for (const frame of parts) {
          if (frame.includes('event: fork-results.changed')) forkResultChangedCount += 1;
        }
      }
    })().catch((err) => {
      if (!ac.signal.aborted) throw err;
    });

    for (let i = 0; i < 100 && forkResultChangedCount < 1; i++) {
      await new Promise((r) => setTimeout(r, 15));
    }
    assert.equal(forkResultChangedCount, 1, 'initial connect emits fork-results.changed');

    // Fork child1, then handoff from child1 -> child2 inside the same forkGroup.
    const child1 = await (await h.req('POST', `/api/threads/${root.id}/fork`, {
      grouped: true,
      lightweight: true,
      forkTag: '第一跳',
      firstMessage: '第一跳排查',
    })).json();
    await h.idle(child1.id);

    const child2 = await (await h.req('POST', `/api/threads/${child1.id}/fork`, {
      grouped: true,
      lightweight: true,
      agent: 'pi-b',
      forkKind: 'handoff',
      forkTag: '第二跳',
      firstMessage: '第二跳完成最终修复',
    })).json();
    await h.idle(child2.id);
    assert.equal(child2.forkGroup, root.id);

    const retRes = await h.req('POST', `/api/threads/${child2.id}/fork-result`);
    assert.equal(retRes.status, 200);
    const returned = await retRes.json();
    assert.equal(returned.rootId, root.id);
    assert.equal(returned.childId, child2.id);

    for (let i = 0; i < 100 && forkResultChangedCount < 2; i++) {
      await new Promise((r) => setTimeout(r, 15));
    }
    assert.ok(forkResultChangedCount >= 2, 'handback emits fork-results.changed on root stream');

    const countBeforeAdopt = forkResultChangedCount;
    const adoptRes = await h.req('POST', `/api/threads/${root.id}/fork-results/${returned.id}/continue`);
    assert.equal(adoptRes.status, 202);
    await h.idle(root.id);

    for (let i = 0; i < 100 && forkResultChangedCount <= countBeforeAdopt; i++) {
      await new Promise((r) => setTimeout(r, 15));
    }
    assert.ok(forkResultChangedCount > countBeforeAdopt, 'adoption emits fork-results.changed on root stream');
    ac.abort();
    await streamPromise;
  } finally {
    ac.abort();
    await h.close();
  }
});
