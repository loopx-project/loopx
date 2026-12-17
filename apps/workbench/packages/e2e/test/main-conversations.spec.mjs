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
