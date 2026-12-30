// Real-browser Playwright E2E for Workbench loop (Goal-backed main conversations):
// Uses real built Workbench daemon + real built React UI + real Chromium,
// paired with clearly labeled test doubles: in-process synthetic LoopX Core HTTP server + fake ACP/Pi agents.
import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdtempSync, mkdirSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { createServer } from 'node:http';
import { basename, join } from 'node:path';
import { startDaemon, openUi, api, launchBrowser, repoRoot } from '../harness.mjs';

function workspaceRef(root) {
  return `workspace-${createHash('sha256').update(root).digest('hex').slice(0, 12)}`;
}

async function startFakeCore(grantedRoot) {
  const ref = workspaceRef(grantedRoot);
  const state = {
    simulateDown: false,
    goals: new Map(),
    proposals: new Map(),
    todoPreviews: new Map(),
    stewardOpens: [],
    stewardTurns: [],
    seq: 0,
  };

  const readBody = async (req) => {
    const chunks = [];
    for await (const c of req) chunks.push(c);
    if (!chunks.length) return {};
    return JSON.parse(Buffer.concat(chunks).toString('utf8'));
  };

  const makeTodoGroup = (list) => {
    const done = list.filter((x) => x.status === 'done').length;
    return {
      items: list,
      total_count: list.length,
      open_count: list.length - done,
      done_count: done,
    };
  };

  const buildStatusPayload = (goalFilter) => {
    const goalsList = [...state.goals.values()].map((g) => ({
      id: g.goalId,
      goal_id: g.goalId,
      parent_id: null,
      display_name: g.title,
      title: g.title,
      objective: g.objective,
      status: g.status,
      registry_member: true,
      activation_state: 'active',
      lifecycle_phase: 'executing',
      updated_at: g.updatedAt,
      agents: [g.agentId],
      coordination: {registered_agents: g.members ?? []},
      ...(g.contract ? { acceptance_observation: {
        schema_version: 'goal_acceptance_observation_projection_v0', goal_id: g.goalId,
        goal_acceptance_contract: g.contract,
      } } : {}),
    }));
    const attention = [...state.goals.values()]
      .filter((g) => !goalFilter || g.goalId === goalFilter)
      .map((g) => ({
        goal_id: g.goalId,
        status: g.status,
        waiting_on: null,
        severity: null,
        recommended_action: `按当前授权推进 ${g.title}`,
        next_action: `按当前授权推进 ${g.title}`,
        goal_channel_projection: { display_name: g.title },
        top_todo: g.todos.agent[0] ? { text: g.todos.agent[0].text, priority: g.todos.agent[0].priority, claimed_by: null, updated_at: g.updatedAt } : null,
        last_activity_at: g.updatedAt,
        user_todos: makeTodoGroup(g.todos.user),
        agent_todos: makeTodoGroup(g.todos.agent),
      }));
    return {
      served_at: new Date().toISOString(),
      ...(goalFilter ? { goal_filter: goalFilter } : {}),
      run_history: { goals: goalsList },
      attention_queue: { items: attention },
      notifications: [],
    };
  };

  const server = createServer(async (req, res) => {
    const json = (status, body) => {
      res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8' }).end(JSON.stringify(body));
    };
    if (state.simulateDown) {
      return json(503, { error: 'synthetic core outage', error_code: 'loopx_core_unavailable' });
    }
    const url = new URL(req.url ?? '/', 'http://127.0.0.1');
    const path = url.pathname;

    if (req.method === 'GET' && path === '/healthz') return json(200, { ok: true });
    if (req.method === 'GET' && path === '/api/chat/projects') {
      return json(200, { projects: [{ title: basename(grantedRoot), goal_workspace_ref: ref }] });
    }
    if (req.method === 'GET' && path === '/api/attached-sessions') return json(200, { bindings: [] });
    if (req.method === 'GET' && path === '/registry') {
      const goals = [...state.goals.values()].map(g => ({id: g.goalId, repo: grantedRoot, status: 'active'}));
      return json(200, {ok: true, goals});
    }
    if (req.method === 'GET' && path === '/status.json') {
      return json(200, buildStatusPayload(url.searchParams.get('goal_id')));
    }
    if (req.method === 'GET' && path === '/api/chat/goal-acceptance') {
      const goal = state.goals.get(url.searchParams.get('goal_id'));
      if (!goal) return json(404, {error: 'goal_not_found'});
      return json(200, {ok: true, goal_id: goal.goalId, provider_revision: 'fixture-3', goal_acceptance_contract: goal.contract ?? {}});
    }
    if (path === '/api/chat/sessions' && req.method === 'GET') return json(200, {sessions: []});
    if (path === '/api/chat/sessions' && req.method === 'POST') {
      const body = await readBody(req);
      state.stewardOpens.push(body);
      const goal = state.goals.get(body.goal_id);
      if (!goal || body.managed_agent_id || body.context_kind !== 'goal') return json(400, { error: 'wrong_scope' });
      goal.session ??= {session_id: 'coord-' + goal.goalId, goal_id: goal.goalId, channel_id: 'goal.' + goal.goalId};
      return json(200, {ok: true, context_kind: 'goal', ...goal.session, session: goal.session});
    }
    const chat = /^\/api\/chat\/sessions\/coord-([^/]+)(.*)$/.exec(path);
    if (chat) {
      const goal = state.goals.get(chat[1]);
      if (!goal?.session) return json(404, {error: 'unknown_coordinator'});
      if (!chat[2] && req.method === 'GET') {
        return json(200, {session: goal.session, messages: goal.messages ?? []});
      }
      if (chat[2] === '/turns' && req.method === 'POST') {
        const body = await readBody(req);
        state.stewardTurns.push({goalId: goal.goalId, message: body.message});
        const replies = goal.members.filter(id => body.message.includes('@' + id)).map((agent_id, idx) => ({
          schema_version: 'collaboration_request_readback_v0', goal_id: goal.goalId, agent_id,
          request_id: 'request-' + idx, read_status: idx ? 'pending' : 'supplied', decision: idx ? 'pending' : 'adopt',
          brief: {purpose: idx ? '确认窄屏预览结果' : '核对桌面预览'},
          returns: idx ? [] : [{phase: 'conclusion', status: 'delivered'}],
        }));
        goal.messages = [
          {role: 'user', text: body.message, turn_id: 'check', message_id: 'u'},
          {role: 'agent', text: '已请两位成员分别核对预览。收到结果后，再根据证据确认验收条件。',
            turn_id: 'check', message_id: 'a', collaborations: replies},
        ];
        return json(202, {turn_id: 'check', events_url: path + '/check/events'});
      }
      if (chat[2] === '/turns/check/events') {
        res.writeHead(200, {'content-type': 'text/event-stream'});
        return res.end('id: 1\nevent: turn.completed\ndata: {"payload":{}}\n\n');
      }
    }
    if (req.method === 'GET' && path === '/api/actions') return json(200, { proposals: [] });
    const loadMatch = /^\/api\/actions\/([^/]+)$/.exec(path);
    if (req.method === 'GET' && loadMatch) {
      const proposal = state.proposals.get(decodeURIComponent(loadMatch[1]));
      return proposal ? json(200, { proposal }) : json(404, { error: 'proposal_not_found' });
    }
    if (req.method === 'POST' && path === '/api/actions/preview') {
      const body = await readBody(req);
      const params = body.normalized_parameters ?? {};
      const proposalId = `prop_${++state.seq}`;
      const now = new Date().toISOString();
      const proposal = {
        proposal_id: proposalId,
        action_kind: body.action_kind ?? 'goal.create',
        status: 'preview_ready',
        summary: body.summary ?? params.title ?? 'Create Goal',
        normalized_parameters: params,
        available_transitions: ['apply', 'cancel'],
        created_at: now,
        updated_at: now,
      };
      state.proposals.set(proposalId, proposal);
      return json(200, { proposal });
    }
    const applyMatch = /^\/api\/actions\/([^/]+)\/apply$/.exec(path);
    if (req.method === 'POST' && applyMatch) {
      const proposalId = decodeURIComponent(applyMatch[1]);
      const proposal = state.proposals.get(proposalId);
      if (!proposal) return json(404, { error: 'proposal_not_found' });
      const p = proposal.normalized_parameters ?? {};
      const goalId = String(p.goal_id ?? `goal_${++state.seq}`);
      const now = new Date().toISOString();
      const initialTodos = Array.isArray(p.initial_todos) ? p.initial_todos : [];
      state.goals.set(goalId, {
        goalId,
        title: String(p.title ?? goalId),
        objective: String(p.objective ?? ''),
        status: 'running',
        workspace: String(p.workspace_path ?? grantedRoot),
        agentId: String(p.agent_id ?? 'claude-code'),
        updatedAt: now,
        todos: {
          user: [],
          agent: initialTodos.map((text, idx) => ({
            todo_id: `todo_${goalId}_init_${idx + 1}`,
            goal_id: goalId,
            role: 'agent',
            text: String(text),
            title: String(text),
            status: 'open',
            priority: null,
            claimed_by: null,
            updated_at: now,
          })),
        },
      });
      proposal.status = 'applied';
      proposal.updated_at = now;
      proposal.receipt = {
        outcome: 'goal_created',
        resource_ids: { goal_id: goalId, managed_agent_id: null, goal_instance_id: null },
      };
      return json(200, { proposal, turn: null });
    }
    if (req.method === 'POST' && path === '/api/chat/todo/dry-run') {
      const body = await readBody(req);
      const goal = state.goals.get(body.goal_id);
      if (!goal) return json(404, { error: 'goal_not_found' });
      const previewId = `prev_${++state.seq}`;
      const role = body.role === 'user' ? 'user' : 'agent';
      const item = {
        goal_id: goal.goalId,
        todo_id: `todo_${++state.seq}`,
        text: String(body.text ?? '').trim(),
        title: String(body.text ?? '').trim(),
        role,
        status: 'open',
        priority: body.priority ?? null,
        claimed_by: body.claimed_by ?? null,
        updated_at: new Date().toISOString(),
      };
      state.todoPreviews.set(previewId, item);
      return json(200, { ok: true, dry_run: true, applied: false, added: true, already_exists: false, preview_id: previewId, todo: item });
    }
    if (req.method === 'POST' && path === '/api/chat/todo/apply') {
      const body = await readBody(req);
      const goal = state.goals.get(body.goal_id);
      if (!goal) return json(404, { error: 'goal_not_found' });
      const item = state.todoPreviews.get(body.preview_id) ?? {
        goal_id: goal.goalId,
        todo_id: `todo_${++state.seq}`,
        text: String(body.text ?? '').trim(),
        title: String(body.text ?? '').trim(),
        role: body.role === 'user' ? 'user' : 'agent',
        status: 'open',
        priority: body.priority ?? null,
        claimed_by: body.claimed_by ?? null,
        updated_at: new Date().toISOString(),
      };
      goal.todos[item.role].push(item);
      goal.updatedAt = new Date().toISOString();
      return json(200, { ok: true, dry_run: false, applied: true, added: true, already_exists: false, preview_id: body.preview_id ?? null, todo: item, receipt: { ok: true } });
    }
    return json(404, { error: `unhandled fake core path: ${req.method} ${path}` });
  });

  await new Promise((r) => server.listen(0, '127.0.0.1', () => r()));
  const { port } = server.address();
  return {
    url: `http://127.0.0.1:${port}`,
    state,
    close: () => new Promise((r) => server.close(() => r())),
  };
}

let fakeCore;
let daemon;
let browser;
let page;
const shotDir = process.env.E2E_SHOT_DIR || '';

before(async () => {
  const workdir = mkdtempSync(join(tmpdir(), 'loopx-main-e2e-'));
  fakeCore = await startFakeCore(workdir);
  const fakeLoopxCli = join(workdir, '.fake-loopx-cli.mjs');
  writeFileSync(
    fakeLoopxCli,
    `#!/usr/bin/env node
const args = process.argv.slice(2);
const goalIdx = args.indexOf('--goal-id');
const goalId = goalIdx >= 0 ? args[goalIdx + 1] : '';
const url = args.at(-1) === 'registry' ? '${fakeCore.url}/registry'
  : '${fakeCore.url}/status.json' + (goalId ? '?goal_id=' + encodeURIComponent(goalId) : '');
const res = await fetch(url);
const text = await res.text();
if (!res.ok) { process.stderr.write(text); process.exit(1); }
process.stdout.write(text);
`,
    { mode: 0o755 },
  );
  const fakeAcpPath = join(repoRoot, 'daemon', 'test', 'fixtures', 'fake-acp.mjs');
  // Natural-language test-double wrapper around real fake-acp.mjs so real ACP/socket/approval/supervision
  // flows run unchanged while synthetic screenshots show realistic Chinese chat & task summaries instead of raw fixture echoes/UUIDs.
  const naturalAcpShim = join(workdir, '.natural-acp-shim.mjs');
  writeFileSync(
    naturalAcpShim,
    `#!/usr/bin/env node
import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';

const child = spawn(process.execPath, [${JSON.stringify(fakeAcpPath)}, ...process.argv.slice(2)], {
  stdio: ['pipe', 'pipe', 'inherit'],
  env: process.env,
});

const rewritePrompt = (text) => {
  if (typeof text !== 'string') return text;
  if (text.includes('Task: 核对风控依赖安装') && !text.includes('approve')) {
    return text + '\\napprove';
  }
  if (text.includes('Task: 整理本周核心看板口径') && !text.includes('slow')) {
    return text + '\\nslow';
  }
  return text;
};

const rewriteReply = (text) => {
  if (typeof text !== 'string') return text;
  if (text === 'approved:allow') {
    return '已按批准结果完成风控依赖安装与回归校验。';
  }
  if (text.startsWith('echo:开始推进 Goal')) {
    return '已收到目标，我会核对已有待办并返回检查结果。';
  }
  if (text.startsWith('echo:汇总当前风控依赖与接口时延核查进展')) {
    return '风控依赖安装已验收完成；接口时延巡检已完成首轮核查，正等待最终确认。';
  }
  if (text.startsWith('echo:')) {
    return '已收到：' + text.slice(5);
  }
  return text;
};

const inRl = createInterface({ input: process.stdin });
inRl.on('line', (line) => {
  try {
    const msg = JSON.parse(line);
    if (msg?.method === 'session/prompt' && Array.isArray(msg?.params?.prompt)) {
      if (msg.params.prompt.some(part => part?.text?.includes('Task: 检查预览环境'))) {
        process.stdout.write(JSON.stringify({jsonrpc: '2.0', id: msg.id,
          error: {code: -32000, message: 'Authentication required'}}) + '\\n');
        return;
      }
      msg.params.prompt = msg.params.prompt.map((part) =>
        part?.type === 'text' ? { ...part, text: rewritePrompt(part.text) } : part,
      );
      child.stdin.write(JSON.stringify(msg) + '\\n');
      return;
    }
  } catch {}
  child.stdin.write(line + '\\n');
});
inRl.on('close', () => child.stdin.end());

const outRl = createInterface({ input: child.stdout });
outRl.on('line', (line) => {
  try {
    const msg = JSON.parse(line);
    const update = msg?.params?.update;
    if (update?.sessionUpdate === 'agent_message_chunk' && update?.content?.type === 'text') {
      update.content.text = rewriteReply(update.content.text);
      process.stdout.write(JSON.stringify(msg) + '\\n');
      return;
    }
  } catch {}
  process.stdout.write(line + '\\n');
});
child.on('exit', (code) => process.exit(code ?? 0));
`,
    { mode: 0o755 },
  );
  daemon = await startDaemon(
    {
      LOOPX_WORKBENCH_LOOPX_CORE_URL: fakeCore.url,
      LOOPX_WORKBENCH_LOOPX_REGISTRY: join(workdir, 'synthetic-registry.json'),
      LOOPX_WORKBENCH_LOOPX_CMD: `${process.execPath} ${fakeLoopxCli}`,
      LOOPX_WORKBENCH_CLAUDE_ACP_BIN: naturalAcpShim,
      FAKE_ACP_VISIBLE_ECHO: '1',
    },
    { workdir },
  );
  browser = await launchBrowser();
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  page = await ctx.newPage();
  if (shotDir) mkdirSync(shotDir, { recursive: true });
});

after(async () => {
  await browser?.close();
  await daemon?.stop();
  await fakeCore?.close();
});

async function snap(name, targetPage = page) {
  if (!shotDir) return;
  await targetPage.screenshot({ path: join(shotDir, `${name}.png`), fullPage: false });
}

async function pickFromNewMenu(targetPage, sidebar, label) {
  await sidebar.getByRole('button', { name: '新建', exact: true }).click();
  await targetPage.getByRole('menuitem', { name: label, exact: true }).waitFor({ timeout: 5_000 });
  await targetPage.getByRole('menuitem', { name: label, exact: true }).click();
}


async function request(path, body, method = body ? 'POST' : 'GET') {
  const res = await api(daemon, path, {method, ...(body ? {body: JSON.stringify(body)} : {})});
  const result = await res.json();
  assert.ok(res.ok, path + ' ' + (result.error ?? res.status));
  return result;
}

async function until(read, matches) {
  const end = Date.now() + 15_000;
  while (Date.now() < end) {
    const value = await read();
    if (matches(value)) return value;
    await new Promise(resolve => setTimeout(resolve, 80));
  }
  throw new Error('State did not settle for ' + matches.toString());
}

const status = () => request('/api/steward/supervision');
const tasks = async scope => (await request('/api/steward/tasks?goalId=' + scope.goalId)).tasks;
// The dispatch placeholder is replaced when the parent-scoped Turn feed arrives.
const card = (p, id) => p.locator('[data-turn-id="co_create:' + id + '"]');
const bothViews = (p, id) => card(p, id).or(p.locator('[data-testid="timeline-dispatch-card"][data-task-id="' + id + '"]'));
async function openFailure(p, id) {
  const row = card(p, id);
  await row.getByText('失败', {exact: true}).waitFor();
  await row.locator('.turn-summary[aria-expanded="false"]').click();
  await row.getByText('Authentication required', {exact: true}).waitFor();
}
const settle = async (scope, id, expected) =>
  until(() => tasks(scope), rows => rows.some(row => row.id === id && row.status === expected));

async function launch(title, permission = 'read_only') {
  const proposal = await request('/api/loopx/launch/preview', {
    agent: 'claude', cwd: daemon.workdir, permission, title, objective: title, completion: '检查并返回结果',
  });
  const scope = await request('/api/loopx/launch/apply', {proposalId: proposal.proposalId, text: title});
  await until(() => request('/api/threads/' + scope.threadId), thread => thread.status === 'idle');
  assert.ok(fakeCore.state.goals.has(scope.goalId));
  return scope;
}

async function dispatch(scope, title, permissionMode = 'read_only') {
  const {task} = await request('/api/steward/handoff', {
    mode: 'spawn', agent: 'claude', cwd: daemon.workdir, title, objective: title,
    readonly: permissionMode === 'read_only', permissionMode,
    ...(permissionMode === 'read_only' ? {} : {doneWhen: [title], workspace: 'none'}),
    returnRoute: {channel: 'main_conversation', goalId: scope.goalId, parentThreadId: scope.threadId,
      originId: scope.threadId},
  });
  return task;
}

async function openLoop(p, scope, expectedTitle = fakeCore.state.goals.get(scope.goalId).title) {
  await p.goto(daemon.base + '/#/thread/' + scope.threadId + '?token=' + encodeURIComponent(daemon.token));
  await p.locator('.composer textarea').waitFor({timeout: 15_000});
  await p.locator('.topbar-title').filter({hasText: expectedTitle}).waitFor();
}

async function send(p, text) {
  const composer = p.locator('.composer textarea');
  await composer.fill(text);
  await composer.press('Enter');
}

function observeRecoveryWrites(p, paths) {
  p.on('request', req => {
    const path = new URL(req.url()).pathname;
    if (req.method() === 'POST' && path.includes('/supervision')) paths.push(path);
  });
}

test('loop creation keeps the draft on a Core outage and never creates an ordinary conversation', async () => {
  await openUi(page, daemon);
  const sidebar = page.locator('.sidebar');
  const newButton = sidebar.getByRole('button', {name: '新建', exact: true});
  await newButton.click();
  await page.getByRole('menuitem', {name: '新 loop', exact: true}).waitFor();
  await page.keyboard.press('ArrowDown');
  assert.equal(await page.evaluate(() => document.activeElement?.textContent?.trim()), '新对话');
  await page.keyboard.press('Escape');
  assert.equal(await page.evaluate(() => document.activeElement?.getAttribute('aria-label')), '新建');
  await pickFromNewMenu(page, sidebar, '新 loop');
  fakeCore.state.simulateDown = true;
  try {
    await send(page, 'Core 离线防降级校验');
    const alert = page.locator('.banner[role="alert"]');
    await alert.waitFor({timeout: 10_000});
    assert.match(await alert.innerText(), /LoopX 核心没有响应/);
    assert.equal(await page.locator('.composer textarea').inputValue(), 'Core 离线防降级校验');
    assert.equal((await request('/api/threads')).length, 0);
    await alert.locator('.icon-btn').click();
  } finally {
    fakeCore.state.simulateDown = false;
  }
  await send(page, '支付风控校验');
  await until(() => request('/api/threads'), rows => rows.length === 1 && rows[0].status === 'idle');
  await page.locator('.topbar-title').filter({hasText: '支付风控校验'}).waitFor({timeout: 15_000});
  assert.equal(fakeCore.state.goals.size, 1);
  assert.equal(await page.locator('.goal-confirm, .main-dock-goal-tag').count(), 0);
  await pickFromNewMenu(page, sidebar, '新对话');
  await page.locator('.topbar-title').filter({hasText: '支付风控校验'}).waitFor({state: 'hidden'});
  await send(page, '普通会话兼容验证');
  await page.getByText('已收到：普通会话兼容验证').waitFor({timeout: 15_000});
  assert.equal(await page.locator('.main-dock').count(), 0);
});

test('parallel returns stay scoped and readable without a second patrol, even after reopening', async () => {
  const writes = [];
  observeRecoveryWrites(page, writes);
  const first = await launch('发布前检查');
  const second = await launch('整理产品文案');
  const done = await dispatch(first, '核对移动端布局');
  const failed = await dispatch(first, '检查预览环境');
  const other = await dispatch(second, '优化标题');
  await settle(first, done.id, 'idle');
  await settle(first, failed.id, 'failed');
  await settle(second, other.id, 'idle');
  assert.equal((await status()).enabled, false);
  await request('/api/steward/supervision/tick', {});
  assert.deepEqual((await status()).activeGrants, []);
  await openLoop(page, first);
  await card(page, done.id).getByText('结果未读').waitFor();
  await openFailure(page, failed.id);
  assert.equal(await bothViews(page, other.id).count(), 0);
  assert.equal(await page.getByText('Authentication required', {exact: true}).count(), 1);
  assert.doesNotMatch(await page.locator('body').innerText(), /督办巡检|帮我督办|<closeout|dispatched:task_/);
  await snap('desktop-results');
  await page.setViewportSize({width: 390, height: 844});
  await page.emulateMedia({colorScheme: 'dark'});
  await card(page, failed.id).getByRole('button', {name: '任务详情', exact: true}).waitFor();
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  // Wait until the compact composer is actionable after the viewport transition.
  if (shotDir) await page.locator('.composer textarea').click({trial: true});
  await snap('phone-results');
  await card(page, failed.id).getByRole('button', {name: '任务详情', exact: true}).click();
  const drawer = page.locator('.entity-drawer');
  await drawer.waitFor({timeout: 5000});
  assert.equal((await drawer.innerText()).split('Authentication required').length - 1, 1);
  await page.keyboard.press('Escape');
  await drawer.waitFor({state: 'hidden'});
  await page.setViewportSize({width: 1280, height: 900});
  await page.emulateMedia({colorScheme: 'light'});
  // Opening the failed task must not acknowledge its sibling's result.
  const result = card(page, done.id);
  await result.getByText('结果未读', {exact: true}).waitFor();
  await result.locator('.turn-summary').click();
  await result.getByRole('button', {name: '查看子对话', exact: true}).click();
  const child = page.locator('[data-note-thread="' + done.threadId + '"]');
  await child.getByText('已完成：' + done.title, {exact: true}).waitFor({timeout: 8000});
  await page.keyboard.press('Escape');
  await child.waitFor({state: 'detached', timeout: 5000});
  await page.reload();
  await openLoop(page, first);
  await result.getByText('已结束', {exact: true}).waitFor({timeout: 8000});
  assert.equal(await result.getByText('结果未读').count(), 0);
  await openLoop(page, second);
  await card(page, other.id).waitFor();
  assert.equal(await bothViews(page, failed.id).count(), 0);
  // Opening a deep link consumes its hash. Reopen the same owner after a cold load.
  await page.reload();
  await openLoop(page, second);
  await card(page, other.id).waitFor();
  assert.deepEqual(writes, []);
});

test('an old host alert cannot follow another conversation sharing the exact same Goal', async () => {
  const settings = await request('/api/general-settings');
  const first = await launch('发布资料核对');
  const sibling = await request('/api/loopx/launch/join', {
    goalId: first.goalId, agent: 'claude', cwd: daemon.workdir, permission: 'read_only', text: '只整理这次评审的结论',
  });
  assert.notEqual(sibling.threadId, first.threadId);
  assert.equal(sibling.goalId, first.goalId);
  try {
    await request('/api/general-settings', {...settings, supervisionEnabled: true}, 'PUT');
    await request('/api/steward/supervision/loop', {goalId: first.goalId, parentThreadId: first.threadId, enabled: true});
    const failed = await dispatch(first, '检查预览环境');
    await settle(first, failed.id, 'failed');
    await request('/api/steward/supervision/tick', {});
    assert.ok((await status()).activeAlerts.some(alert => alert.threadId === failed.threadId));
    await openLoop(page, first);
    await openFailure(page, failed.id);
    assert.equal(await page.getByTestId('wb-pill-approvals').count(), 0);
    const openSibling = async () => {
      const loaded = page.waitForResponse(response => {
        const url = new URL(response.url());
        return url.pathname === '/api/steward/tasks' && url.searchParams.get('parentThreadId') === sibling.threadId;
      });
      await openLoop(page, sibling, '只整理这次评审的结论');
      assert.deepEqual((await (await loaded).json()).tasks, []);
      await page.getByText('已收到：只整理这次评审的结论').waitFor({timeout: 10_000});
      assert.equal(await bothViews(page, failed.id).count(), 0);
      assert.equal(await page.getByTestId('wb-pill-approvals').count(), 0);
      assert.doesNotMatch(await page.locator('body').innerText(), /Authentication required|督办巡检|模型.认证错误/);
    };
    await openSibling();
    await request('/api/general-settings', settings, 'PUT');
    await page.reload();
    await openSibling();
    await openLoop(page, first);
    await openFailure(page, failed.id);
    assert.equal(await page.getByTestId('wb-pill-approvals').count(), 0);
  } finally {
    await request('/api/steward/supervision/loop', {goalId: first.goalId, parentThreadId: first.threadId, enabled: false});
    await request('/api/general-settings', settings, 'PUT');
  }
});

test('one explicit scope change covers later dispatch after browser close and honors individual revocation', async () => {
  const writes = [];
  const first = await launch('检查清单');
  const second = await launch('其他项目');
  const settings = await request('/api/general-settings');
  assert.equal(settings.supervisionEnabled, false);
  const client = async () => {
    const ctx = await browser.newContext({viewport: {width: 1280, height: 900}});
    const p = await ctx.newPage();
    observeRecoveryWrites(p, writes);
    await openLoop(p, first);
    return p;
  };
  try {
    await request('/api/general-settings', {...settings, supervisionEnabled: true}, 'PUT');
    const a = await client();
    await send(a, '帮我督办');
    await a.getByText('已收到：帮我督办').waitFor({timeout: 10_000});
    assert.equal(await a.getByTestId('wb-pill-in-progress').count(), 0);
    assert.deepEqual(writes, []);
    await request('/api/steward/supervision/loop', {goalId: first.goalId, parentThreadId: first.threadId, enabled: true});
    assert.deepEqual((await status()).activeGrants, []);
    await a.context().close();
    const read = await dispatch(first, '检查首页');
    const other = await dispatch(second, '检查详情页');
    await settle(first, read.id, 'idle');
    await settle(second, other.id, 'idle');
    const grants = (await status()).activeGrants;
    assert.deepEqual(grants.map(g => g.taskId), [read.id]);
    assert.deepEqual(grants[0].actions, ['retry', 'continue']);
    await request('/api/steward/tasks/' + read.id + '/supervision/revoke', {reason: 'owner_revoked'});
    const b = await client();
    await card(b, read.id).waitFor();
    await b.reload();
    await openLoop(b, first);
    await card(b, read.id).waitFor();
    assert.equal(await b.getByTestId('wb-recovery-receipt').count(), 0);
    await request('/api/steward/supervision/tick', {});
    assert.deepEqual((await status()).activeGrants, []);
    const later = await dispatch(first, '检查导航');
    await settle(first, later.id, 'idle');
    assert.deepEqual((await status()).activeGrants.map(g => g.taskId), [later.id]);
    await b.getByTestId('wb-pill-in-progress').click();
    await b.getByTestId('wb-revoke-legacy-recovery').click();
    await until(status, res => res.activeGrants.length === 0);
    assert.deepEqual(writes, ['/api/steward/supervision/loop']);
    await b.context().close();
    const last = await dispatch(first, '检查样式');
    await settle(first, last.id, 'idle');
    assert.deepEqual((await status()).activeGrants, []);
  } finally {
    await request('/api/general-settings', settings, 'PUT');
  }
});

test('only the original loop handles a local approval and asking a loop never spawns another worker', async () => {
  const first = await launch('核查依赖', 'workspace_auto');
  const other = await launch('并行核查项目');
  const child = await dispatch(first, '核对风控依赖安装', 'ask');
  await openLoop(page, first);
  await page.getByTestId('wb-pill-approvals').waitFor({timeout: 15_000});
  await openLoop(page, other);
  assert.equal(await page.getByTestId('wb-pill-approvals').count(), 0);
  await openLoop(page, first);
  await page.getByTestId('wb-pill-approvals').waitFor();
  await card(page, child.id).getByRole('button', {name: '允许本次', exact: true}).click();
  await settle(first, child.id, 'idle');
  await page.getByTestId('wb-pill-approvals').waitFor({state: 'detached'});
  const add = page.getByRole('button', {name: '添加与模式', exact: true});
  await add.click();
  await page.locator('.composer-add[aria-expanded="true"]').waitFor({timeout: 5000});
  assert.equal(await page.getByText('协作', {exact: true}).count(), 0);
  await page.getByRole('menuitem', {name: '引用会话或目录'}).click();
  const refs = page.locator('.reference-picker');
  await refs.getByRole('tab', {name: /会话/}).waitFor();
  assert.equal(await refs.getByRole('tab', {name: /目录/}).count(), 1);
  assert.equal(await refs.getByRole('tab', {name: /协作对象/}).count(), 0);
  await page.keyboard.press('Escape');
  await refs.waitFor({state: 'detached'});
  const input = page.locator('.composer textarea');
  await input.fill('@');
  assert.equal(await input.inputValue(), '@');
  assert.equal(await page.locator('.coord-mention-menu, .reference-picker').count(), 0);
  await input.fill('');
  for (const [path, body] of [
    ['coordination', {}],
    ['turns', {text: 'check', queue: true, mentions: [{kind: 'agent', id: 'claude', task: 'verify'}]}],
  ]) {
    const response = await api(daemon, '/api/threads/' + first.threadId + '/' + path,
      {method: 'POST', body: JSON.stringify(body)});
    assert.equal(response.status, 409);
    assert.match((await response.json()).error, /目标管家/);
  }
  await send(page, '请帮我派一个子 Agent 做接口时延巡检');
  await page.getByText('已收到：请帮我派一个子 Agent 做接口时延巡检').waitFor({timeout: 10_000});
  assert.deepEqual((await tasks(first)).map(t => t.id), [child.id]);
  assert.deepEqual((await status()).activeGrants, []);
  assert.equal((await tasks(other)).length, 0);
});

test('the Goal owns acceptance, an editable multi-recipient handoff and the resulting receipts', async () => {
  const first = await launch('发布前预览检查', 'workspace_auto');
  const other = await launch('帮助中心更新');
  const sibling = await request('/api/loopx/launch/join', {
    goalId: first.goalId, agent: 'claude', cwd: daemon.workdir, permission: 'read_only', text: '整理预览结果',
  });
  assert.notEqual(first.threadId, sibling.threadId);
  const goal = fakeCore.state.goals.get(first.goalId);
  goal.members = ['layout', 'review'];
  goal.contract = {acceptance_tree: {
    schema_version: 'loopx_goal_acceptance_tree_v0', revision: 3, objective: goal.title,
    gates: [
      {id: 'links', title: '主要链接可访问', verdict: 'passed'},
      {id: 'preview', title: '预览在桌面和手机上均可用', verdict: 'unverified'},
    ],
  }};
  const writes = [];
  page.on('request', req => {
    if (req.method() === 'POST' && /\/api\/steward\/(tasks\/plan|handoff)|\/goal-acceptance/.test(req.url())) writes.push(req.url());
  });
  await openLoop(page, first);
  const group = page.locator('[data-loop-goal="' + first.goalId + '"]');
  await group.locator('.loop-goal-title:not([aria-expanded])').waitFor({timeout: 15_000});
  assert.equal(await group.locator('.loop-goal-members .thread-item').count(), 2);
  // A second loop should be recognizable by its own work, even with the same agent.
  await group.locator('.loop-goal-members .thread-title').filter({hasText: '整理预览结果'}).waitFor({timeout: 5000});
  await group.locator('.loop-goal-title').click();
  await page.getByTestId('acceptance-tree-gates').waitFor({timeout: 12_000});
  await page.locator('.gs-overview .gs-hero').getByText('验收 1/2 已通过', {exact: true}).waitFor();
  const openSection = async (id) => {
    await page.getByTestId('goal-reader-menu').click();
    await page.getByTestId('managed-goal-surface').click();
    await page.getByTestId('managed-goal-tab-' + id).click();
  };
  // The directory uses the same tree and never guesses which member loop to open.
  await page.getByRole('button', {name: /目标，共/}).click();
  const directoryRow = page.getByTestId('goals-row-' + first.goalId);
  await directoryRow.getByText('验收 1/2 已通过').waitFor();
  await directoryRow.click();
  await page.getByTestId('acceptance-tree-gates').waitFor();
  assert.equal(fakeCore.state.stewardOpens.length, 0);
  await openSection('acceptance');
  assert.equal(await page.locator('.gate-ask-steward').count(), 1);
  await page.locator('.gate-ask-steward').click({timeout: 8_000});
  await page.getByRole('button', {name: 'layout', exact: true}).click({timeout: 8_000});
  await page.getByRole('button', {name: 'review', exact: true}).click();
  const draft = page.locator('.steward-composer textarea');
  assert.match(await draft.inputValue(), /预览在桌面和手机上均可用.*preview.*3.*@layout.*@review/);
  assert.deepEqual(fakeCore.state.stewardOpens.at(-1), {context_kind: 'goal', goal_id: first.goalId});
  assert.equal(fakeCore.state.stewardTurns.length, 0);
  await draft.fill((await draft.inputValue()) + '附上截图。');
  await page.locator('.steward-composer .send-btn').click();
  await page.locator('.steward-delegations li').nth(1).waitFor({timeout: 12_000});
  assert.equal(fakeCore.state.stewardTurns.length, 1);
  assert.equal(fakeCore.state.stewardTurns[0].goalId, first.goalId);
  assert.match(fakeCore.state.stewardTurns[0].message, /@layout.*@review.*附上截图/);
  const receipts = page.locator('.steward-delegations');
  assert.match(await receipts.innerText(), /layout[\s\S]*已回传[\s\S]*review[\s\S]*已送达/);
  // A reply arriving after the turn completes must be visible without reopening,
  // stealing the draft, opening another session, or marking the gate passed.
  const opens = fakeCore.state.stewardOpens.length;
  await draft.fill('保留这段草稿');
  goal.messages.at(-1).collaborations[1].returns = [{phase: 'conclusion', status: 'delivered'}];
  goal.messages.push({role: 'agent', text: '手机预览仍需检查。', message_id: 'r'});
  await page.getByText('手机预览仍需检查。', {exact: true}).waitFor({timeout: 23_000});
  assert.equal(await receipts.getByText('已回传', {exact: true}).count(), 2);
  assert.equal(await draft.inputValue(), '保留这段草稿');
  assert.equal(fakeCore.state.stewardOpens.length, opens);
  assert.equal(goal.contract.acceptance_tree.gates[1].verdict, 'unverified');
  await page.reload();
  await page.locator('.steward-delegations li').nth(1).waitFor({timeout: 12_000});
  assert.equal(fakeCore.state.stewardTurns.length, 1);
  await page.getByTestId('managed-goal-steward-switch').click();
  await openSection('tasks');
  await page.getByRole('button', {name: '新建任务', exact: true}).click({timeout: 8_000});
  await page.getByTestId('goal-task-create').locator('textarea').fill('留存预览证据');
  await page.getByRole('button', {name: '创建任务', exact: true}).click();
  await until(async () => goal.todos.agent, items => items.some(item => item.title === '留存预览证据'));
  await page.locator('[data-loop-goal="' + other.goalId + '"] .loop-goal-title').click();
  await page.getByTestId('managed-goal-steward-switch').click();
  await page.locator('.steward-composer textarea').waitFor();
  assert.equal(await receipts.count(), 0);
  assert.equal(await draft.inputValue(), '');
  assert.deepEqual(writes, []);
  assert.deepEqual(await tasks(first), []);
  assert.deepEqual(await tasks(other), []);
});

test('a single loop message becomes an unsent quote for the same Goal, with registered member completion and a return to its source', async () => {
  const first = await launch('检查排版');
  const goal = fakeCore.state.goals.get(first.goalId);
  goal.members = ['layout', 'review'];
  const prior = fakeCore.state.stewardTurns.length;
  await openLoop(page, first);
  const observation = '移动端按钮换行，请 @review 留意。';
  await send(page, observation);
  await page.getByText('已收到：' + observation).waitFor({timeout: 10_000});
  const quoteMessage = async () => {
    // The second reply can be visible before its actions mount. Never quote the launch reply.
    await page.locator('.row.message-actions').nth(1).getByRole('button', {name: '更多消息操作'}).click();
    await page.getByRole('menuitem', {name: '交给目标管家'}).click({timeout: 8_000});
  };
  await quoteMessage();
  const draft = page.locator('.steward-composer textarea');
  await draft.waitFor();
  const quote = await draft.inputValue();
  assert.ok(quote.includes('> 已收到：' + observation), quote);
  assert.ok(quote.split('\n').filter(Boolean).every(line => line.startsWith('>')));
  assert.equal(await page.locator('.goal-steward-members [aria-pressed=true]').count(), 0);
  assert.deepEqual(fakeCore.state.stewardOpens.at(-1), {context_kind: 'goal', goal_id: first.goalId});
  assert.ok(!page.url().includes(encodeURIComponent(observation)));
  for (const edit of ['改为只检查移动端。', '']) {
    await draft.fill(edit);
    await page.route('**/api/loopx/status.json', route => route.fulfill({status: 502, json: {error: 'offline'}}));
    const retry = page.locator('.managed-goal-page [role=alert] button');
    await retry.waitFor({timeout: 30000});
    assert.equal(await draft.count(), 0);
    await page.unroute('**/api/loopx/status.json');
    await retry.click();
    await draft.waitFor();
    assert.equal(await draft.inputValue(), edit);
    assert.equal(fakeCore.state.stewardTurns.length, prior);
  }
  await draft.fill(quote + '请核对 @la');
  await page.locator('.goal-steward-members button').filter({hasText: 'layout'}).waitFor();
  assert.equal(await page.locator('.goal-steward-members button').count(), 1);
  await draft.press('Enter');
  assert.equal(await draft.inputValue(), quote + '请核对 @layout ');
  await page.getByRole('button', {name: 'review', exact: true}).click();
  assert.equal(await draft.inputValue(), quote + '请核对 @layout @review ');
  assert.equal(fakeCore.state.stewardTurns.length, prior);
  assert.deepEqual(await tasks(first), []);
  // A newer sibling must not capture the return action.
  const sibling = await request('/api/loopx/launch/join', {
    goalId: first.goalId, agent: 'claude', cwd: daemon.workdir, permission: 'read_only', text: '另一条检查',
  });
  assert.notEqual(sibling.threadId, first.threadId);
  const back = page.getByRole('button', {name: '返回「检查排版」', exact: true});
  await back.click();
  await page.getByText('已收到：' + observation).waitFor({timeout: 8_000});
  await quoteMessage();
  await draft.waitFor();
  assert.equal(await draft.inputValue(), quote);
  const desktop = page.viewportSize();
  await page.setViewportSize({width: 390, height: 844});
  await back.click();
  await page.getByText('已收到：' + observation).waitFor({timeout: 8_000});
  await page.setViewportSize(desktop);
  await quoteMessage();
  await page.reload();
  await draft.waitFor();
  assert.equal(await draft.inputValue(), '');
  assert.equal(fakeCore.state.stewardTurns.length, prior);
});

// These scenarios open an existing Goal in the steward, independently of executor launch.
function existingTeamGoal(title) {
  const goalId = 'goal-team-' + ++fakeCore.state.seq;
  const goal = {
    goalId, title, objective: title, status: 'running', workspace: daemon.workdir,
    agentId: 'codex-cli', updatedAt: new Date().toISOString(), todos: {user: [], agent: []},
  };
  fakeCore.state.goals.set(goalId, goal);
  return goal;
}

test('a receipt can request evidence from one member without losing the ordinary draft or accepting the Goal', async t => {
  const page = await browser.newPage({viewport: {width: 390, height: 844}});
  t.after(() => page.close());
  const goal = existingTeamGoal('结算页发布检查');
  goal.members = ['desktop', 'mobile'];
  const report = (agent_id, purpose) => ({
    schema_version: 'collaboration_request_readback_v0', goal_id: goal.goalId, agent_id,
    request_id: 'preview-' + agent_id, request_revision: 2, read_status: 'supplied', decision: 'adopt',
    brief: {purpose}, returns: [{phase: 'conclusion', request_revision: 2, status: 'delivered'}],
  });
  const phone = report('mobile', '手机端提交结果\n请 @desktop 协助');
  const writes = [];
  const watch = req => {
    if (req.method() === 'POST' && /goal-acceptance|\/api\/actions\//.test(req.url())) writes.push(req.url());
  };
  page.on('request', watch);
  goal.messages = [{role: 'agent', message_id: 'result', text: '手机端缺少成功页截图。', collaborations: [
    report('desktop', '桌面端提交结果'), phone, report('former', '旧版'),
  ]}];
  const prior = fakeCore.state.stewardTurns.length;
  await openUi(page, daemon);
  await page.goto(daemon.base + '/#/goals/' + encodeURIComponent(goal.goalId) + '/steward');
  const rows = page.locator('.steward-delegations li');
  await rows.nth(2).waitFor({timeout: 12_000});
  const input = page.locator('.steward-composer textarea');
  const ask = rows.nth(1).getByRole('button', {name: /mobile/});
  const original = '@desktop 请整理报告';
  await input.fill(original);
  const preview = page.locator('.steward-composer .steward-image-thumb');
  await page.locator('.steward-composer input[accept="image/*"]').setInputFiles({
    name: 'ordinary.png', mimeType: 'image/png',
    buffer: await page.screenshot({clip: {x: 0, y: 0, width: 16, height: 16}}),
  });
  await preview.waitFor();
  assert.equal(await rows.nth(2).getByRole('button').count(), 0);
  assert.equal(await ask.count(), 1);
  await ask.click();
  assert.equal(await preview.count(), 0);
  assert.equal(await input.evaluate(el => document.activeElement === el), true);
  await input.press('Escape');
  assert.equal(await input.inputValue(), original);
  assert.equal(await preview.count(), 1);
  await ask.click();
  await input.fill('> 抄送 @desktop');
  const send = page.locator('.steward-composer .send-btn');
  assert.equal(await send.isDisabled(), true);
  await input.press('Enter');
  assert.equal(fakeCore.state.stewardTurns.length, prior);
  await input.fill('只补一张提交后的截图。');
  const attempts = [];
  const intercept = async route => {
    const posted = route.request().postDataJSON();
    assert.equal(posted.attachments?.length ?? 0, 0);
    attempts.push(posted.client_turn_id);
    if (attempts.length === 1) return route.fulfill({status: 503, json: {error: 'unavailable'}});
    return route.continue();
  };
  const turns = '**/api/chat/sessions/coord-*/turns';
  await page.route(turns, intercept);
  await send.click();
  await page.locator('.steward-messages [role=alert]').waitFor({timeout: 5000});
  assert.equal(await input.inputValue(), '只补一张提交后的截图。');
  await send.click();
  await until(() => input.inputValue(), text => text === original);
  assert.equal(await preview.count(), 1);
  await page.unroute(turns, intercept);
  page.off('request', watch);
  assert.ok(attempts[0]);
  assert.deepEqual(attempts, [attempts[0], attempts[0]]);
  assert.deepEqual(writes, []);
  assert.equal(fakeCore.state.stewardTurns.length, prior + 1);
  const sent = fakeCore.state.stewardTurns.at(-1);
  assert.equal(sent.goalId, goal.goalId);
  assert.match(sent.message, /手机端提交结果/);
  assert.match(sent.message, /preview-mobile · r2/);
  assert.match(sent.message, /@mobile .*只补一张提交后的截图/);
  assert.ok(!sent.message.includes('@desktop'));
  assert.deepEqual(await tasks(goal), []);
});

test('a revised request arriving during editing cannot receive the old evidence draft', async t => {
  const page = await browser.newPage({viewport: {width: 390, height: 844}});
  t.after(() => page.close());
  const goal = existingTeamGoal('手机预览复查');
  goal.members = ['mobile'];
  const request = {schema_version: 'collaboration_request_readback_v0', goal_id: goal.goalId,
    agent_id: 'mobile', request_id: 'preview', request_revision: 1, decision: 'adopt',
    brief: {purpose: '提交结果'}, returns: [{phase: 'conclusion', status: 'delivered', request_revision: 1}]};
  goal.messages = [{role: 'agent', message_id: 'preview', text: '已回报', collaborations: [request]}];
  const prior = fakeCore.state.stewardTurns.length;
  await openUi(page, daemon);
  await page.goto(daemon.base + '/#/goals/' + encodeURIComponent(goal.goalId) + '/steward');
  const input = page.locator('.steward-composer textarea');
  await input.fill('继续汇总。');
  await page.locator('.steward-delegations button').click();
  await input.fill('补充第一版截图。');
  request.request_revision = 2;
  request.returns.push({phase: 'conclusion', status: 'delivered', request_revision: 2});
  await until(async () => {
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    return page.locator('.steward-composer .send-btn').isDisabled();
  }, Boolean);
  await input.press('Enter');
  assert.equal(await input.inputValue(), '补充第一版截图。');
  await page.locator('.steward-evidence button').click();
  assert.equal(await input.inputValue(), '继续汇总。');
  assert.equal(fakeCore.state.stewardTurns.length, prior);
});

test('the Goal team drafts parallel assignments then hands selected references to an independent reviewer', async t => {
  const page = await browser.newPage({viewport: {width: 1380, height: 864}});
  t.after(() => page.close());
  const goal = existingTeamGoal('检查两个端的优惠');
  goal.members = ['desktop', 'mobile', 'review'];
  const prior = fakeCore.state.stewardTurns.length;
  await openUi(page, daemon);
  await page.goto(daemon.base + '/#/goals/' + encodeURIComponent(goal.goalId) + '/steward');
  const team = page.getByRole('button', {name: /团队协作/});
  const input = page.locator('.steward-composer textarea');
  const send = page.locator('.steward-composer .send-btn');
  const normal = '@review 原来准备问的问题';
  await input.fill(normal);
  await team.click();
  const tasks = page.locator('.gt-plan input');
  await tasks.nth(0).fill('桌面满减金额');
  const plan = page.locator('.gt-plan .gt-primary');
  assert.ok(await plan.isDisabled());
  await tasks.nth(1).fill('> 转交 @review');
  assert.ok(await plan.isDisabled());
  await tasks.nth(1).fill('手机实付金额');
  await plan.click();
  assert.equal(fakeCore.state.stewardTurns.length, prior);
  await input.press('Escape');
  assert.equal(await tasks.nth(0).inputValue(), '桌面满减金额');
  await plan.click();
  await send.click();
  await until(() => input.inputValue(), value => value === normal);
  const first = fakeCore.state.stewardTurns.at(-1);
  assert.equal(first.goalId, goal.goalId);
  assert.match(first.message, /^@desktop 桌面满减金额\n@mobile 手机实付金额/);
  assert.ok(!first.message.includes('@review'));
  // The second member has only been notified. A later report arrives on the original request.
  await team.click();
  await page.locator('.gt-pick').first().waitFor();
  assert.equal(await page.locator('.gt-pick').count(), 1);
  const reports = goal.messages.at(-1).collaborations;
  reports[1].decision = 'adopt';
  reports[1].returns.push({phase: 'conclusion', status: 'delivered'});
  await until(async () => {
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    return page.locator('.gt-pick').count();
  }, n => n === 2);
  await page.locator('.gt-pick').first().click();
  await page.locator('.gt-pick').last().click();
  const choices = page.locator('.gt-targets button');
  assert.equal(await choices.count(), 1);
  await choices.click();
  assert.equal(await page.locator('.gt-include').count(), 0);
  await page.locator('.gt-review .gt-primary').click();
  assert.equal(fakeCore.state.stewardTurns.length, prior + 1);
  await input.fill('核对两个端的价差');
  await send.click();
  await until(() => input.inputValue(), value => value === normal);
  const review = fakeCore.state.stewardTurns.at(-1);
  assert.equal(review.goalId, goal.goalId);
  assert.match(review.message, /request-0 · r1[\s\S]*request-1 · r1[\s\S]*@review 核对两个端的价差/);
  assert.deepEqual(review.message.match(/@\w+/g), ['@review']);
  assert.equal(fakeCore.state.stewardTurns.length, prior + 2);
});

test('review uses only matching visible returns and opt-in excerpts, and keeps blocked work separate', async t => {
  const page = await browser.newPage({viewport: {width: 390, height: 844}});
  t.after(() => page.close());
  const goal = existingTeamGoal('复核实付金额');
  goal.members = ['mobile', 'qa', 'review'];
  const key = 'conclusion-02';
  const result = {phase: 'conclusion', request_revision: 2, status: 'delivered', result_key: key};
  const receipt = {schema_version: 'collaboration_request_readback_v0', goal_id: goal.goalId,
    request_id: 'discount', agent_id: 'mobile', request_revision: 2, decision: 'adopt',
    brief: {purpose: '手机端金额'}, returns: [result]};
  const handoff = 'handoff.' + createHash('sha256').update('["discount", "conclusion-02"]').digest('hex');
  const delivery = {...result, schema_version: 'manager_return_delivery_status_v0'};
  goal.messages = [
    {role: 'agent', message_id: 'tasks', text: '进度', collaborations: [
      receipt, {...receipt, agent_id: 'qa', decision: 'defer', request_id: 'qa-check', decision_reason: '等待测试账号', returns: []},
      {...receipt, goal_id: 'unrelated', request_id: 'foreign', brief: {purpose: '另一目标'}}]},
    {role: 'agent', message_id: handoff, text: '实付 119 元。 @qa', return_delivery: delivery},
    {role: 'agent', message_id: 'unrelated', text: '无关消息', return_delivery: delivery},
  ];
  await openUi(page,daemon);
  await page.goto(daemon.base + '/#/goals/' + encodeURIComponent(goal.goalId) + '/steward');
  await page.getByRole('button', {name: /团队协作/}).click();
  const board = page.locator('.gt-board');
  assert.equal(await board.locator('.gt-node').count(), 2);
  await board.getByRole('button',{name:/需跟进/}).click();
  await board.locator('.gt-open').click();
  await board.getByText('等待测试账号').waitFor();
  await board.getByRole('button',{name:/已回传/}).first().click();
  await board.locator('.gt-pick').click();
  await board.locator('.gt-targets button').filter({hasText:'review'}).click();
  const excerpts = board.locator('.gt-include');
  await excerpts.waitFor({timeout:5000});
  assert.equal(await excerpts.getAttribute('aria-pressed'), 'false');
  await excerpts.click();
  await board.locator('.gt-review .gt-primary').click();
  await page.locator('.steward-composer .send-btn').click();
  await until(async () => fakeCore.state.stewardTurns.at(-1), row => row?.goalId === goal.goalId);
  const body = fakeCore.state.stewardTurns.at(-1).message;
  assert.match(body, /实付 119 元/);
  assert.doesNotMatch(body, /无关消息|另一目标|@qa/);
  assert.deepEqual(body.match(/@\w+/g), ['@review']);
});

test('the Goal lead confirms bindings, retries a lost launch and reads a member without sending a chat turn', async t => {
  const page = await browser.newPage({viewport: {width: 1280, height: 840}});
  t.after(() => page.close());
  const goal = existingTeamGoal('两端结算一致性验收');
  goal.members = ['lead', 'desktop', 'mobile', 'review', 'repair', 'regression'];
  const prior = fakeCore.state.stewardTurns.length;
  const session = 'coord-' + goal.goalId;
  const snapshot = {
    ok: true, session_id: session, enabled: false, paused: false, conversation_busy: false,
    recovery_required: false, registered_agents: goal.members, native: {status: 'absent'},
    settings: {}, members: [], deliveries: [],
  };
  const actions = [];
  await page.route('**/api/chat/sessions/' + session + '/loopx', async route => {
    const req = route.request();
    if (req.method() === 'GET') return route.fulfill({json: snapshot});
    const action = req.postDataJSON();
    actions.push(action);
    if (action.operation === 'configure') {
      Object.assign(snapshot.settings, action.settings);
      snapshot.members = goal.members.slice(1).map(id => ({id, agent_id: id, todo_id: 'check-' + id}));
    } else if (action.operation === 'start') {
      if (actions.length === 2) return route.fulfill({status: 503, json: {error: '暂时无法读取启动结果'}});
      Object.assign(snapshot, {
        enabled: true, conversation_busy: true, active_turn_id: 'coordinator',
        native: {status: 'active', tokensUsed: 24361},
        deliveries: snapshot.members.map(({agent_id}, i) => ({
          operation_id: 'checkout-' + agent_id, agent_id, status: i < 4 ? 'accepted' : 'running',
        })),
      });
    } else if (action.operation === 'read') {
      return route.fulfill({json: {ok: true, operation_id: 'checkout-review', agent_id: 'review',
        status: 'accepted', artifacts: [{ref: 'summary.txt', text: '同一张券在手机端多付 13 元。已确认列表排序与取券顺序不同。'}]}});
    } else if (action.operation === 'pause') {
      Object.assign(snapshot, {paused: true, conversation_busy: false, active_turn_id: null, native: {status: 'paused', tokensUsed: 24361}});
    }
    return route.fulfill({json: snapshot});
  });
  await openUi(page, daemon);
  await page.goto(daemon.base + '/#/goals/' + encodeURIComponent(goal.goalId) + '/steward');
  const button = name => page.getByRole('button', {name, exact: true});
  await page.getByRole('button', {name: /团队协作/}).click();
  await button('管家带队').click();
  const run = page.locator('.gt-run');
  await run.getByText(/尚未配置/).waitFor();
  snapshot.settings.execution_config = 'bindings.json';
  await run.locator('.gt-title button').click();
  await button('lead').click();
  await run.locator('input').fill('100000');
  assert.deepEqual(actions, []);
  await button('保存协调员并核对成员').click();
  await run.getByText('review · check-review').waitFor();
  assert.deepEqual(actions, [{operation: 'configure', settings: {agent_id: 'lead', token_budget: 100000}}]);
  await button('启动带队').click();
  await run.getByRole('alert').waitFor();
  assert.ok(await button('启动带队').isDisabled());
  await run.locator('.gt-title button').click();
  await button('启动带队').click();
  await run.locator('.gt-delivery').nth(4).waitFor();
  assert.ok(actions[1].operation_id);
  assert.deepEqual(actions[1], actions[2]);
  await run.locator('.gt-delivery button').filter({hasText: 'review'}).click();
  await run.locator('.gt-outcome pre').waitFor();
  assert.match(await run.locator('.gt-outcome').innerText(), /多付 13 元/);
  await button('暂停管家').click();
  await button('继续带队').waitFor();
  assert.ok(await button('lead').isDisabled());
  await run.locator('input').fill('24361');
  assert.ok(await button('继续带队').isDisabled());
  assert.deepEqual(actions.slice(3), [{operation: 'read', operation_id: 'checkout-review'}, {operation: 'pause'}]);
  assert.equal(fakeCore.state.stewardTurns.length, prior);
});

test('the steward compares checked deliveries, scopes follow-ups and quotes only selected differences', async t => {
  const page = await browser.newPage({viewport: {width: 1280, height: 844}});
  t.after(() => page.close());
  const goal = existingTeamGoal('两端结算一致性验收');
  goal.members = ['lead', 'desktop', 'mobile', 'review'];
  const session = 'coord-' + goal.goalId;
  const rows = ['desktop', 'mobile', 'review', 'review'].map((agent_id, i) => ({
    agent_id, operation_id: agent_id + '-' + (i + 1), status: i === 2 ? 'rejected' : 'accepted',
  }));
  const snapshot = {
    ok: true, session_id: session, enabled: true, paused: false, conversation_busy: false,
    recovery_required: false, registered_agents: goal.members, native: {status: 'complete', tokensUsed: 16400},
    settings: {execution_config: 'bindings.json', agent_id: 'lead', token_budget: 80000},
    members: goal.members.slice(1).map(id => ({id, agent_id: id})), deliveries: rows,
  };
  const prior = fakeCore.state.stewardTurns.length;
  const reads = [];
  let mismatched = false;
  await page.route('**/api/chat/sessions/' + session + '/loopx', async route => {
    if (route.request().method() === 'GET') return route.fulfill({json: snapshot});
    const body = route.request().postDataJSON();
    assert.equal(body.operation, 'read');
    reads.push(body.operation_id);
    const row = rows.find(r => r.operation_id === body.operation_id);
    assert.equal(row.status, 'accepted');
    const mobile = row.agent_id === 'mobile';
    const text = JSON.stringify({items: [
      {id:'SAMPLE', coupon:mobile ? 'B' : 'A', total:mobile ? 14500 : 13200},
      {id:'EXTRA', coupon:mobile ? 'A' : 'B', total:mobile ? 13200 : 14500},
    ]});
    const artifacts = [{ref: 'report.json', text, sha256: createHash('sha256').update(text).digest('hex')}];
    if (mobile) artifacts.push({ref: 'summary.txt', text: 'example'});
    return route.fulfill({json: {ok: true, ...row, agent_id: mismatched ? 'unrelated' : row.agent_id, artifacts}});
  });
  await openUi(page, daemon);
  await page.goto(daemon.base + '/#/goals/' + encodeURIComponent(goal.goalId) + '/steward');
  const button = name => page.getByRole('button', {name, exact: true});
  const composer = page.locator('.steward-composer textarea');
  await composer.fill('请重点核对金额');
  await page.getByRole('button', {name: /团队协作/}).click();
  await button('管家带队').click();
  const group = page.locator('.gc-member');
  await group.locator('summary').click();
  assert.ok(!(await group.locator('.gt-delivery').first().isVisible()));
  await button('需跟进 · 1').click();
  assert.equal(await page.locator('.gt-delivery').count(), 1);
  await button('需跟进 · 1').click();
  assert.deepEqual(reads, []);
  mismatched = true;
  await button('对比交付').click();
  await page.locator('.gc-review [role=alert]').waitFor();
  assert.equal(await page.locator('.gc-table').count(), 0);
  mismatched = false;
  await page.locator('.gc-review [role=alert] button').click();
  const table = page.locator('.gc-table');
  await table.waitFor();
  assert.equal(await table.locator('label').count(), 4);
  const field = table.locator('label').filter({hasText:'SAMPLE'}).filter({hasText:'total'});
  await field.locator('input').check();
  const draft = button('引用到复盘草稿');
  assert.match(await field.innerText(), /\+1300/);
  await page.locator('.gt-run .gt-title button').click();
  await page.locator('.gc-review .gt-primary:disabled').waitFor();
  await field.locator('input').check();
  await page.getByLabel('选择 B 的交付物').selectOption('1');
  assert.ok(await draft.isDisabled());
  await page.getByLabel('选择 B 的交付物').selectOption('0');
  await field.locator('input').check();
  await page.setViewportSize({width:390, height:844});
  assert.ok(await page.locator('.gt-board').evaluate(el => el.scrollWidth <= el.clientWidth));
  await draft.click();
  const quote = await page.locator('.steward-composer .note-quote').innerText();
  assert.match(quote, /desktop-1.*report.json/);
  assert.match(quote, /mobile-2.*report.json/);
  assert.match(quote, /SAMPLE.*total.*13200.*14500/);
  assert.doesNotMatch(quote, /EXTRA|coupon/);
  assert.equal(await composer.inputValue(), '请重点核对金额');
  assert.equal(fakeCore.state.stewardTurns.length, prior);
  await page.locator('.steward-composer .quote-remove').click();
  assert.equal(await composer.inputValue(), '请重点核对金额');
});

test('squad templates carry reviewed methods into a new Goal only after checking its own roster', async t => {
  const page = await browser.newPage({viewport: {width: 1376, height: 924}});
  t.after(() => page.close());
  const goals = [existingTeamGoal('春季运费核验'), existingTeamGoal('年末运费核验')];
  const roster = ['lead','edge','split'];
  const members = roster.slice(1).map(id => ({id, agent_id: id, todo_id: 'test-' + id}));
  const saved = [];
  const launches = [];
  const methods = {edge:'检查优惠后的包邮门槛。', split:'用同一小计分别测试一行和两行商品。'};
  let shortRoster = true;
  let changed = false;
  for (const [i, scope] of goals.entries()) {
    scope.members = roster;
    const session = 'coord-' + scope.goalId;
    const snapshot = {
      ok: true, session_id: session, enabled: !i, paused: false, conversation_busy: false,
      recovery_required: false, registered_agents: roster,
      native: !i ? {status:'complete', tokensUsed:43201} : {status:'absent'},
      settings: {execution_config:'bindings.json', ...(!i && {agent_id:'lead',token_budget:90000})},
      members: !i ? members : [],
      deliveries: !i ? members.map(m => ({operation_id:'return-' + m.id, agent_id:m.id, status:'accepted'})) : [],
    };
    await page.route('**/api/chat/sessions/' + session + '/loopx', async route => {
      const req = route.request();
      const respond = json => route.fulfill({json});
      if (req.method() === 'GET') return respond(snapshot);
      const body = req.postDataJSON();
      if (body.operation === 'read') {
        const row = snapshot.deliveries.find(r => r.operation_id === body.operation_id);
        return respond({ok:true, ...row, artifacts:[{ref:'output.json',text:JSON.stringify({
          lesson:methods[row.agent_id], finding:'not shared', role:row.agent_id,
        })}]});
      }
      if (body.operation === 'set_lesson_paused') {
        assert.equal(body.agent_id, 'split');
        saved[0].paused_agents = body.paused ? ['split'] : [];
        return respond({ok:true,session_id:session,squads:saved});
      }
      if (body.operation.endsWith('_squads') || body.operation.endsWith('_squad')) {
        if (body.operation === 'save_squad') {
          assert.deepEqual(Object.keys(body).sort(), ['members','name','operation']);
          saved.push({id:'a'.repeat(64), source_goal:'spring', coordinator:'lead', budget:90000,
            name:body.name, members:body.members});
        }
        if (body.operation === 'delete_squad') saved.splice(0);
        return respond({ok:true,session_id:session,squads:saved});
      }
      if (body.operation === 'configure') {
        Object.assign(snapshot.settings,body.settings);
        snapshot.members = shortRoster ? members.slice(0,1) : changed
          ? [{...members[0],todo_id:'updated-edge'}, members[1]] : members;
      } else if (body.operation === 'start') {
        if (!changed) {
          changed = true;
          return route.fulfill({status:409,json:{error:'bindings changed'}});
        }
        launches.push(body);
        Object.assign(snapshot, {enabled:true,native:{status:'complete'},squad_name:saved[0].name,squad_id:saved[0].id});
      } else assert.fail(body.operation);
      return respond(snapshot);
    });
  }
  const button = name => page.getByRole('button',{name,exact:true});
  const open = async i => {
    await page.goto(daemon.base + '/#/goals/' + encodeURIComponent(goals[i].goalId) + '/steward');
    await page.getByRole('button', {name:/团队协作/}).click();
    await button('管家带队').click();
    await button('战队模板').click();
  };
  await openUi(page,daemon);
  await open(0);
  await button('从当前战队创建').click();
  await page.getByLabel('战队名称').fill('运费核验组');
  await page.getByLabel('edge · 成员职责').fill('门槛核验');
  await page.getByLabel('split · 成员职责').fill('合单核验');
  await button('从已通过的交付中提取经验').click();
  await page.getByText(/已提取 2 条建议/).waitFor();
  const field = page.getByLabel('edge · 下次复用的检查方法');
  assert.equal(await field.inputValue(), methods.edge);
  assert.equal(saved.length, 0);
  const edited = '分别测试优惠后实付比门槛少一分、恰好达标和多一分。';
  await field.fill(edited);
  await button('确认保存模板').click();
  await page.getByText(/模板已保存/).waitFor();
  assert.equal(saved[0].members[0].lesson, edited);
  assert.doesNotMatch(JSON.stringify(saved), /not shared|bindings.json|todo_id/);
  await open(1);
  await button('管理经验').click();
  await page.locator('.gl-action').filter({hasText:'split'}).getByRole('button',{name:'停用这条经验'}).click();
  await button('确认停用').click();
  await button('恢复这条经验').waitFor();
  await button('载入战队').click();
  const selected = page.locator('.gs-selected');
  await selected.getByText(edited).waitFor();
  await selected.getByText(/本轮不会传递/).waitFor();
  assert.doesNotMatch(await selected.innerText(),/用同一小计/);
  await button('保存协调员并核对成员').click();
  await selected.getByRole('alert').waitFor();
  assert.ok(await button('启动带队').isDisabled());
  shortRoster = false;
  await button('取消载入').click();
  await button('split').click();
  await button('保存协调员并核对成员').click();
  await page.locator('.gt-roles').waitFor();
  await button('战队模板').click();
  await button('载入战队').click();
  await button('保存协调员并核对成员').click();
  await page.setViewportSize({width:390,height:844});
  await button('启动带队').waitFor();
  assert.equal(launches.length, 0);
  assert.ok(await page.locator('.gt-board').evaluate(el => el.scrollWidth <= el.clientWidth));
  await button('启动带队').click();
  await page.locator('.gt-run > [role=alert]').waitFor();
  await button('刷新').click();
  await page.getByText('edge · test-edge').waitFor();
  await button('重新核对任务').click();
  await page.getByText('edge · updated-edge').waitFor();
  assert.equal(launches.length,0);
  await button('启动带队').click();
  await page.locator('.gs-applied').waitFor();
  assert.equal(launches.length,1);
  assert.equal(launches[0].squad_id,saved[0].id);
  assert.deepEqual(launches[0].paused_agents,['split']);
  assert.deepEqual(launches[0].settings,{agent_id:'lead',token_budget:90000});
  assert.doesNotMatch(JSON.stringify(launches), /lesson|members|workspace/);
  await button('战队模板').click();
  await button('删除').click();
  await button('取消').click();
  assert.equal(saved.length,1);
  await button('删除').click();
  await button('删除').click();
  await page.getByText(/先保存协调员/).waitFor();
  assert.equal(saved.length,0);
});

test('squad performance loads only on demand and compares matched runs without launching work', async t => {
  const page = await browser.newPage({viewport:{width:1376,height:924}});
  t.after(() => page.close());
  const scope = existingTeamGoal('发布前回归核验');
  const members = ['lead','edge','split'];
  scope.members = members;
  const session_id = 'coord-' + scope.goalId;
  const name = '回归核验组';
  const sample = (index, learned, covered) => ({
    id: 'run-' + index, goal:'checkout-' + index, version:'v' + index,
    task:'task-' + Math.ceil(index/2), basis:'pair-' + Math.ceil(index/2), started:'2026-01-01T0' + index + ':00:00Z',
    seconds:[0,200,156,172,206,181,202][index], budget_used:19000,
    lead:{total:600000,uncached:40000},
    members:members.slice(1).map((agent,j) => ({
      agent, role:j ? '合单核验':'门槛核验', accepted:true, operations:1,
      forwarded:learned ? true : null, lesson:learned ? ['sample-a','sample-b'][j] : null,
      coverage:{basis:'checks',possible:6,covered: j ? (learned ? 3 : 5) : covered},
      usage:{total:200000 + j*10000,uncached:(learned ? 30000:35000) + j*10000},
    })),
  });
  const runs = [sample(4,false,5),sample(3,true,6),sample(2,true,6),sample(1,false,5),sample(6,true,5),sample(5,false,5)];
  let reads = 0;
  const changes = [];
  const templates = [2,3,6].map(i => ({
    id:'v'+i, name,source_goal:'sample',coordinator:'lead',budget:92000,
    members:[{agent_id:'edge',role:'门槛核验',lesson:'检查优惠后的金额。'},
      {agent_id:'split',role:'合单核验',lesson:'按常见客单价取整抽样。'}],
  }));
  await page.route('**/api/chat/sessions/' + session_id + '/loopx', async route => {
    if (route.request().method() === 'GET') return route.fulfill({json:{
      ok:true,session_id,enabled:true,conversation_busy:false,recovery_required:false,paused:false,
      settings:{agent_id:'lead',token_budget:92000,execution_config:'bindings.json'},squad_name:name,
      members:[],deliveries:[],registered_agents:members,native:{status:'complete',tokensUsed:19000},
    }});
    const body = route.request().postDataJSON();
    if (body.operation === 'list_squads') return route.fulfill({json:{ok:true, session_id, squads:templates}});
    if (body.operation === 'set_lesson_paused') {
      assert.equal(body.agent_id,'split');
      assert.ok(templates.some(s => s.id===body.squad_id));
      changes.push(body.paused);
      for (const item of templates) item.paused_agents = body.paused ? ['split'] : [];
      return route.fulfill({json:{ok:true,session_id,squads:templates}});
    }
    assert.deepEqual(body,{operation:'squad_performance'});
    reads++;
    if (reads===1) return route.fulfill({status:503,json:{}});
    const { projectSquadReport } = await import('../../../../../loopx/control_plane/collaboration/squad_performance.ts');
    const history = {ok:true,session_id,name,skipped:0,truncated:false,runs};
    return route.fulfill({json:{...history,...projectSquadReport(history)}});
  });
  await openUi(page, daemon);
  await page.goto(daemon.base + '/#/goals/' + encodeURIComponent(scope.goalId) + '/steward');
  const button = name => page.getByRole('button',{name,exact:true});
  await page.getByRole('button',{name:/团队协作/}).click();
  await button('管家带队').click();
  await button('战队效能').waitFor();
  assert.equal(reads,0);
  await button('战队效能').click();
  await page.locator('.gp [role=alert]').waitFor();
  await page.locator('.gp .gt-toggle').click();
  await page.getByText('3 组可比任务').waitFor();
  assert.match(await page.locator('.gp-method').first().innerText(),/2 提升/);
  assert.match(await page.locator('.gp-measure').last().innerText(),/110,000/);
  await page.getByText('推荐保留',{exact:true}).waitFor();
  await page.getByText('建议停用',{exact:true}).click();
  await page.getByText('按常见客单价取整抽样。',{exact:true}).waitFor();
  assert.equal(await page.locator('.gl-pair').count(),3);
  await button('停用这条经验').click();
  await button('取消').click();
  assert.deepEqual(changes,[]);
  await button('停用这条经验').click();
  await button('确认停用').click();
  await button('恢复这条经验').waitFor();
  assert.deepEqual(changes,[true]);
  await button('恢复这条经验').click();
  await button('确认恢复').click();
  await button('停用这条经验').waitFor();
  assert.deepEqual(changes,[true,false]);
  await page.getByText('建议停用',{exact:true}).click();
  await button('含缓存命中').click();
  assert.match(await page.locator('.gp-measure').last().innerText(),/1,010,000/);
  await page.locator('.gp-run button').nth(1).click();
  assert.match(await page.locator('.gp-detail').innerText(),/checkout-4/);
  // A later, unbound session counter invalidates only the cost observation.
  runs[1].lead = null;
  await page.locator('.gp .gt-toggle').click();
  const unbound = page.locator('.gp-run').nth(1);
  await unbound.getByText('—',{exact:true}).waitFor({timeout:5000});
  assert.match(await page.locator('.gp-measure').last().innerText(),/—/);
  await button('含缓存命中').click();
  assert.equal(await unbound.locator('button > span').last().innerText(),'—');
  await unbound.locator('button').click();
  assert.match(await unbound.locator('.gp-detail').innerText(),/checkout-4/);
  assert.deepEqual(await unbound.locator('.gp-detail > div > b:last-child').allInnerTexts(),['—','200,000','210,000']);
  await page.setViewportSize({width:390,height:844});
  assert.ok(await page.locator('.gt-board').evaluate(el=>el.scrollWidth<=el.clientWidth));
  await button('返回带队').click();
  await button('战队效能').waitFor();
  assert.equal(reads,3);
});

test('artifact lineage previews the exact downstream branch and rechecks only a confirmed assignment', async t => {
  const page = await browser.newPage({viewport:{width:1376,height:924}});
  t.after(() => page.close());
  const scope = existingTeamGoal('结算页 · 发布前核验');
  const roster = ['lead','build','qa','signoff','policy','fix'];
  scope.members = roster;
  const session_id = 'coord-' + scope.goalId;
  const deliveries = [
    ['build','checkout-v1.mjs'], ['qa','regression-v1.json'], ['signoff','release-v1.json'],
    ['policy','refund-check.json'], ['fix','checkout-v2.mjs'],
  ].map(([agent_id,ref]) => ({operation_id:agent_id+'-1',agent_id,ref,todo_id:'test-'+agent_id,status:'accepted'}));
  const members = [...deliveries.map(d => ({id:d.agent_id,agent_id:d.agent_id,todo_id:d.todo_id})),
    {id:'qa-retest',agent_id:'qa',todo_id:'verify-new-checkout'}];
  const settings = {agent_id:'lead',token_budget:90000};
  const snapshot = {ok:true,session_id,enabled:true,conversation_busy:false,recovery_required:false,paused:false,
    settings:{...settings,execution_config:'bindings.json'},members,deliveries,registered_agents:roster,native:{status:'blocked',tokensUsed:42000}};
  const calls = [], launches = [];
  const sha = ref => createHash('sha256').update(ref).digest('hex');
  const artifact = d => ({ref:d.ref,sha256:sha(d.ref),text:'Synthetic result for '+d.ref});
  const selection = {source:'build-1',consumer:'qa-1',revision:'fix-1',binding:'qa-retest'};
  let stale = true, multipleReports = true;
  await page.route('**/api/chat/sessions/' + session_id + '/loopx',async route => {
    const req=route.request();
    const respond=json => route.fulfill({json});
    if (req.method()==='GET') return respond(snapshot);
    const action=req.postDataJSON();
    calls.push(action.operation);
    if (action.operation==='lineage') {
      const d=deliveries.find(r=>r.operation_id===action.operation_id);
      const parent = {qa:0,signoff:1,fix:0}[d.agent_id];
      const source=deliveries[parent];
      const state = stale && ['qa','signoff'].includes(d.agent_id) ? 'unavailable' : 'current';
      const child=deliveries[{build:1,qa:2}[d.agent_id]];
      const artifacts = [artifact(d)];
      if (multipleReports && d.agent_id === 'qa') artifacts.push(artifact({ref:'regression-v1.txt'}));
      return respond({ok:true,...d,artifacts,
        ...(source && {dependencies:[{...artifact(source),operation_id:source.operation_id,input_ref:source.ref,
          relation:d.agent_id==='fix'?'revises':'uses',state}],current_use:{state}}),
        ...(child && {adoptions:[{consumer_operation_id:child.operation_id,source_artifacts:[artifact(d)],state:stale?'unavailable':'current'}]})});
    }
    if (action.operation==='preview_recheck') {
      assert.deepEqual(action.selection,selection);
      return respond({ok:true,session_id,operation_id:'recheck-plan',agent_id:'qa',todo_id:'verify-new-checkout'});
    }
    launches.push(action);
    return respond({...snapshot,active_turn_id:'second',native:{status:'active',tokensUsed:42001},conversation_busy:true});
  });
  await openUi(page,daemon);
  await page.goto(daemon.base+'/#/goals/'+encodeURIComponent(scope.goalId)+'/steward');
  const button=name=>page.getByRole('button',{name,exact:true});
  await page.getByRole('button',{name:/团队协作/}).click();
  await button('管家带队').click();
  await button('交付链').waitFor();
  assert.deepEqual(calls,[]);
  await button('交付链').click();
  await page.locator('.af-canvas').waitFor();
  assert.equal(await page.locator('.af-col button[data-tone=unknown]').count(),2);
  assert.equal(await page.locator('.af-plan').count(),0);
  stale=false;
  await button('刷新').click();
  await page.locator('.af-plan').waitFor();
  assert.equal(await page.locator('.af-col button[data-tone=impact]').count(),2);
  assert.match(await page.locator('.af-isolated').innerText(),/refund-check/);
  await page.locator('.af-wires path[data-kind]').nth(2).waitFor({state:'attached'});
  assert.equal(await page.locator('.af-wires path[data-kind]').count(),3);
  const plan = page.locator('.af-plan');
  assert.match(await plan.innerText(), /多份文件/);
  assert.ok(await button('核对版本和复验任务').isDisabled());
  assert.equal(await plan.getByRole('button',{name:/verify-new-checkout/}).count(),0);
  assert.ok(!calls.includes('preview_recheck'));
  assert.equal(launches.length,0);
  multipleReports=false;
  await button('刷新').click();
  await plan.getByRole('button',{name:/verify-new-checkout/}).waitFor();
  await page.locator('.af-col button[data-operation=fix-1]').click();
  await page.locator('.af-diff summary').click();
  assert.match(await page.locator('.af-diff').innerText(),/Synthetic result/);
  await page.locator('.af-col button[data-operation=build-1]').click();
  await page.locator('.af-inspect > button').click();
  await button('核对版本和复验任务').click();
  await button('确认并让管家复验').waitFor();
  assert.equal(launches.length,0);
  await page.setViewportSize({width:390,height:844});
  assert.ok(await page.locator('.gt-board').evaluate(el=>el.scrollWidth<=el.clientWidth));
  await button('确认并让管家复验').click();
  await button('暂停管家').waitFor();
  assert.deepEqual(launches,[{operation:'resume',operation_id:'recheck-plan',recheck:selection,settings}]);
});

test('the original Goal conversation keeps refreshing after a partial delivery', async () => {
  const scope = await launch('发布前核对预览');
  const goal = fakeCore.state.goals.get(scope.goalId);
  goal.members = ['layout', 'review'];
  const review = {schema_version: 'collaboration_request_readback_v0', goal_id: scope.goalId,
    request_id: 'mobile', agent_id: 'review', decision: 'adopt', read_status: 'supplied',
    brief: {purpose: '核对手机预览与操作按钮'}, request_revision: 2,
    returns: [{phase: 'conclusion', request_revision: 2, status: 'delivered', has_remaining_work: true}]};
  const layout = {...review, request_id: 'desktop', agent_id: 'layout', brief: {purpose: '核对桌面预览'},
    returns: [{phase: 'conclusion', request_revision: 2, status: 'delivered'}]};
  const cancelled = {...review, request_id: 'old-mobile', brief: {purpose: '检查已停用的旧版手机页面'},
    request_control: {request_id: 'old-mobile', revision: 2, control_state: 'cancelled'}, returns: []};
  goal.messages = [
    {role: 'user', message_id: 'question', text: '请分别核对桌面和手机上的预览效果。'},
    {role: 'agent', message_id: 'answer', text: '已委派预览核对。', collaborations: [layout, review, cancelled]},
    {role: 'agent', message_id: 'progress', text: '手机预览已检查，操作按钮还在核对。'},
  ];
  const turns = fakeCore.state.stewardTurns.length;
  await openLoop(page, scope);
  await page.goto(daemon.base + '/#/goals/' + encodeURIComponent(scope.goalId) + '/steward');
  const receipts = page.locator('.steward-delegations');
  await receipts.getByText('已采纳', {exact: true}).first().waitFor({timeout: 12_000});
  if (shotDir) {
    for (const width of [1280, 390]) {
      await page.setViewportSize({width, height: 844});
      // The compact header can still cover the composer during a viewport transition.
      await page.locator('.steward-composer textarea').click({trial: true});
      await snap('delegation-' + width);
    }
    await page.setViewportSize({width: 1280, height: 844});
  }
  assert.equal(await receipts.getByText('已取消', {exact: true}).count(), 1);
  assert.equal(await receipts.getByText('已回传', {exact: true}).count(), 1);
  const opens = fakeCore.state.stewardOpens.length;
  const draft = page.locator('.steward-composer textarea');
  await draft.fill('保留这段草稿');
  review.returns.push({phase: 'conclusion', request_revision: 2, status: 'delivered', result_key: 'conclusion-00000001'});
  goal.messages.push({role: 'agent', message_id: 'final', text: '手机上的操作按钮已核对。'});
  await page.getByText('手机上的操作按钮已核对。', {exact: true}).waitFor({timeout: 23_000});
  assert.equal(await receipts.getByText('已回传', {exact: true}).count(), 2);
  assert.equal(await draft.inputValue(), '保留这段草稿');
  assert.equal(fakeCore.state.stewardOpens.length, opens);
  assert.equal(fakeCore.state.stewardTurns.length, turns);
});
