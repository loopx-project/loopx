// Real-browser Playwright E2E for Workbench loop (Goal-backed main conversations):
// Uses real built Workbench daemon + real built React UI + real Chromium,
// paired with clearly labeled test doubles: in-process synthetic LoopX Core HTTP server + fake ACP/Pi agents.
import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdirSync, writeFileSync } from 'node:fs';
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
    if (req.method === 'GET' && path === '/status.json') {
      return json(200, buildStatusPayload(url.searchParams.get('goal_id')));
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
  const workdir = join('/tmp', `loochat-main-e2e-${Date.now()}`);
  mkdirSync(workdir, { recursive: true });
  fakeCore = await startFakeCore(workdir);
  const fakeLoopxCli = join(workdir, '.fake-loopx-cli.mjs');
  writeFileSync(
    fakeLoopxCli,
    `#!/usr/bin/env node
const args = process.argv.slice(2);
const goalIdx = args.indexOf('--goal-id');
const goalId = goalIdx >= 0 ? args[goalIdx + 1] : '';
const url = '${fakeCore.url}/status.json' + (goalId ? '?goal_id=' + encodeURIComponent(goalId) : '');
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
  if (text.includes('请帮我派一个子 Agent 做接口时延巡检')) {
    return 'model-dispatch claude 接口时延巡检 | 检查支付接口时延与异常率';
  }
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
  if (text.startsWith('dispatched:task_')) {
    return '已为你派出「接口时延巡检」子任务，结果与审批会直接回到当前 loop。';
  }
  if (text === 'approved:allow') {
    return '已按批准结果完成风控依赖安装与回归校验。';
  }
  if (text.startsWith('echo:开始推进 Goal')) {
    return '已收到目标，先核对边界与现有待办，再拆分核查子任务并回报进展。';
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
      LOOCHAT_LOOPX_CORE_URL: fakeCore.url,
      LOOCHAT_LOOPX_CMD: `${process.execPath} ${fakeLoopxCli}`,
      LOOCHAT_CLAUDE_ACP_BIN: naturalAcpShim,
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

test('full loop journey: lowercase loop UI, scoped per-loop supervision (no global UI tick), clean readable cards, UI cleanup, approvals, dispatch, todos, A/B isolation', async () => {
  // Track every UI-originated POST /api/steward/supervision/tick request to guarantee local UI NEVER triggers instance-wide tick!
  let uiTickRequests = 0;
  page.on('request', (req) => {
    if (req.method() === 'POST' && req.url().includes('/api/steward/supervision/tick')) {
      uiTickRequests += 1;
    }
  });

  await openUi(page, daemon);
  const sidebar = page.locator('.sidebar');
  const newBtn = sidebar.getByRole('button', { name: '新建', exact: true });
  await newBtn.waitFor({ timeout: 10_000 });

  // Requirement #6d: top-left LoopX brand icon is softened without altering other chrome.
  const brandOpacity = await page.locator('.sidebar-top .brand .brand-icon.loo-light').evaluate((el) => Number(getComputedStyle(el).opacity));
  assert.ok(brandOpacity > 0.5 && brandOpacity < 0.9, `expected softened top-left brand icon opacity, got ${brandOpacity}`);

  // 1. Unified single top-bar 新建 entry (menu keyboard & close check), legacy LoopX 管家 intact, old <LoopxToggle> retired, empty sections placeholder omitted.
  assert.equal(await sidebar.getByRole('button', { name: 'LoopX 管家', exact: true }).isVisible(), true);
  assert.equal(await sidebar.locator('.side-nav').getByRole('button', { name: '新 loop', exact: true }).count(), 0, 'no permanent 新 loop row in side-nav');
  assert.equal(await sidebar.locator('.side-nav').getByRole('button', { name: '新对话', exact: true }).count(), 0, 'no permanent 新对话 row in side-nav');
  assert.equal(await sidebar.getByText('还没有分区。').count(), 0, 'empty sections placeholder must be collapsed/omitted');
  assert.equal(await page.locator('.composer-loopx').count(), 0, 'manual LoopxToggle must be removed');

  // Verify unified 新建 menu opens with both items, ArrowDown moves focus, Escape closes menu & restores focus to 新建!
  await newBtn.click();
  await page.getByRole('menuitem', { name: '新 loop', exact: true }).waitFor({ timeout: 5_000 });
  await page.getByRole('menuitem', { name: '新对话', exact: true }).waitFor({ timeout: 5_000 });
  await page.keyboard.press('ArrowDown');
  const focusedMenuLabel = await page.evaluate(() => document.activeElement?.textContent?.trim() ?? '');
  assert.equal(focusedMenuLabel, '新对话', 'ArrowDown must move focus to second create item');
  await page.keyboard.press('Escape');
  await page.getByRole('menu', { name: '新建' }).waitFor({ state: 'detached', timeout: 5_000 });
  const restoredFocusLabel = await page.evaluate(() => document.activeElement?.getAttribute('aria-label') ?? '');
  assert.equal(restoredFocusLabel, '新建', 'Escape must close create menu and restore focus to 新建');

  // 2. Open 「新 loop」 via unified 新建 menu and verify Core failure shows original error without silent downgrade.
  await pickFromNewMenu(page, sidebar, '新 loop');
  await page.locator('.topbar-title').filter({ hasText: '新 loop' }).waitFor({ timeout: 5_000 });
  await page.locator('.composer-goal-permission').waitFor({ timeout: 5_000 });

  fakeCore.state.simulateDown = true;
  await page.locator('.composer textarea').fill('Core 离线防降级校验');
  await page.locator('.composer textarea').press('Enter');
  const confirmDialog = page.locator('.goal-confirm');
  await confirmDialog.waitFor({ timeout: 10_000 });
  await confirmDialog.locator('.goal-confirm-error').waitFor({ timeout: 10_000 });
  const threadsAfterOutage = await (await api(daemon, '/api/threads')).json();
  assert.equal(threadsAfterOutage.length, 0, 'must NOT silently downgrade to ordinary chat on Core failure');
  await confirmDialog.getByRole('button', { name: '取消' }).click();
  await confirmDialog.waitFor({ state: 'detached', timeout: 5_000 });
  fakeCore.state.simulateDown = false;

  // 3. Create Loop A through real launch/preview -> GoalConfirm -> launch/apply.
  await page.locator('.composer textarea').fill('支付风控校验');
  await page.locator('.composer textarea').press('Enter');
  await confirmDialog.waitFor({ timeout: 10_000 });
  await confirmDialog.locator('.goal-confirm-note.ok').waitFor({ timeout: 10_000 });
  await confirmDialog.getByRole('button', { name: '创建 Goal 并开始' }).click();
  await confirmDialog.waitFor({ state: 'detached', timeout: 10_000 });

  const dock = page.locator('.main-dock');
  await dock.waitFor({ timeout: 10_000 });
  const goalIdA = await dock.getAttribute('data-goal-id');
  const threadIdA = await dock.getAttribute('data-thread-id');
  assert.ok(goalIdA && threadIdA, `expected real goalIdA & threadIdA, got ${goalIdA} / ${threadIdA}`);
  assert.ok(fakeCore.state.goals.has(goalIdA), 'goalIdA must exist in Core');

  // Verify sidebar deduplicates equal goalTitle subtitle under thread title!
  const rowAGoalSubCount = await sidebar.locator(`[data-thread-id="${threadIdA}"] .thread-sub-goal`).count();
  assert.equal(rowAGoalSubCount, 0, 'sidebar subtitle must not duplicate thread title when equal to goalTitle');

  // Requirement #6c: duplicate title beside composer must NOT exist.
  assert.equal(await page.locator('.main-dock-goal-tag').count(), 0, 'duplicate composer goal title must be removed');

  // Requirement #5: top 「帮我督办」 bar is visible above the loop conversation and honestly reports global OFF.
  const superviseBar = page.getByTestId('loop-supervise-bar');
  await superviseBar.waitFor({ timeout: 5_000 });
  assert.equal(await superviseBar.getAttribute('data-global-supervision'), 'off');

  // 4. Create Loop B via unified 新建 -> 「新 loop」 AND dispatch one UNGRANTED task in Loop B to test strict A/B supervision isolation.
  await pickFromNewMenu(page, sidebar, '新 loop');
  await page.locator('.composer textarea').fill('周报指标核对');
  await page.locator('.composer textarea').press('Enter');
  await confirmDialog.waitFor({ timeout: 10_000 });
  await confirmDialog.locator('.goal-confirm-note.ok').waitFor({ timeout: 10_000 });
  await confirmDialog.getByRole('button', { name: '创建 Goal 并开始' }).click();
  await confirmDialog.waitFor({ state: 'detached', timeout: 10_000 });
  await page.waitForFunction((prev) => document.querySelector('.main-dock')?.getAttribute('data-goal-id') !== prev, goalIdA);
  const goalIdB = await dock.getAttribute('data-goal-id');
  const threadIdB = await dock.getAttribute('data-thread-id');
  assert.ok(goalIdB && goalIdB !== goalIdA);
  assert.ok(threadIdB && threadIdB !== threadIdA);

  // Dispatch an ungranted subtask in Loop B (must NEVER be granted or forced by Loop A's supervision actions!).
  await page.getByTestId('main-dock-tab-dispatch').click();
  await page.getByTestId('main-dock-toggle-dispatch-form').click();
  const dispatchTrayB = page.getByTestId('main-dock-tray-dispatch');
  await dispatchTrayB.getByLabel('目标 Agent').selectOption('claude');
  await dispatchTrayB.getByLabel('子任务权限').selectOption('read_only');
  await dispatchTrayB.locator('.main-dock-input').fill('整理本周核心看板口径');
  await dispatchTrayB.locator('.main-dock-submit').click();
  const taskRowB = dispatchTrayB.locator('.main-dock-task-row').first();
  await taskRowB.waitFor({ timeout: 10_000 });
  const taskIdB = await taskRowB.getAttribute('data-task-id');
  assert.ok(taskIdB, 'expected taskIdB in Loop B');
  await page.locator('.main-dock-close').click();

  // 5. Create legacy ordinary conversation via unified 新建 -> 「新对话」.
  await pickFromNewMenu(page, sidebar, '新对话');
  await page.locator('.composer textarea').fill('普通会话兼容验证');
  await page.locator('.composer textarea').press('Enter');
  await page.getByText('已收到：普通会话兼容验证').waitFor({ timeout: 15_000 });
  assert.equal(await page.locator('.main-dock').count(), 0, 'ordinary thread must NOT mount MainConversationDock');
  assert.equal(await page.getByTestId('loop-supervise-bar').count(), 0, 'ordinary thread must NOT mount LoopSupervisionBar');

  // 6. Test on-demand 3-way sidebar filter (全部 / loop / 普通) + active clear chip + reload persistence.
  const filterToggle = sidebar.getByTestId('sidebar-kind-filter-toggle');
  const filterGroup = sidebar.locator('.sidebar-kind-filter');
  assert.equal(await filterGroup.count(), 0, 'kind filter pills must be collapsed by default');
  await filterToggle.click();
  await filterGroup.waitFor({ timeout: 5_000 });
  await filterGroup.locator('.sidebar-kind-pill', { hasText: 'loop' }).click();
  assert.equal(await sidebar.locator(`[data-thread-id="${threadIdA}"]`).count(), 1);
  assert.equal(await sidebar.locator(`[data-thread-id="${threadIdB}"]`).count(), 1);
  assert.equal(await sidebar.locator('.thread-title', { hasText: '普通会话兼容验证' }).count(), 0);
  // Collapsing filter bar while filtered retains one-click clear chip 「仅 loop ×」.
  await filterToggle.click();
  await sidebar.getByTestId('sidebar-kind-active-chip').waitFor({ timeout: 5_000 });

  await page.reload();
  await sidebar.locator(`[data-thread-id="${threadIdA}"]`).waitFor({ timeout: 10_000 });
  assert.equal(await sidebar.locator('.thread-title', { hasText: '普通会话兼容验证' }).count(), 0);
  await sidebar.getByTestId('sidebar-kind-active-chip').waitFor({ timeout: 5_000 });

  await filterToggle.click();
  await filterGroup.locator('.sidebar-kind-pill', { hasText: '普通' }).click();
  await sidebar.locator('.thread-title', { hasText: '普通会话兼容验证' }).waitFor({ timeout: 5_000 });
  assert.equal(await sidebar.locator(`[data-thread-id="${threadIdA}"]`).count(), 0);

  await filterGroup.locator('.sidebar-kind-pill', { hasText: '全部' }).click();
  await sidebar.locator(`[data-thread-id="${threadIdA}"]`).waitFor({ timeout: 5_000 });
  assert.equal(await filterGroup.count(), 0, 'choosing 全部 collapses the on-demand filter bar');

  // 7. Inside Loop A, open 「进行中」 -> verify manual dispatch form is collapsed by default (Req #6b), expand & dispatch approval task.
  await sidebar.locator(`[data-thread-id="${threadIdA}"] button.thread-item`).click();
  await page.waitForFunction((g) => document.querySelector('.main-dock')?.getAttribute('data-goal-id') === g, goalIdA);

  await page.getByTestId('main-dock-tab-dispatch').click();
  const dispatchTray = page.getByTestId('main-dock-tray-dispatch');
  await dispatchTray.waitFor({ timeout: 5_000 });
  assert.equal(await dispatchTray.getByTestId('main-dock-dispatch-form').count(), 0, 'manual dispatch form must be collapsed by default');

  await page.getByTestId('main-dock-toggle-dispatch-form').click();
  await dispatchTray.getByTestId('main-dock-dispatch-form').waitFor({ timeout: 5_000 });
  await dispatchTray.getByLabel('目标 Agent').selectOption('claude');
  await dispatchTray.getByLabel('子任务权限').selectOption('ask');
  await dispatchTray.locator('.main-dock-input').fill('核对风控依赖安装');
  await dispatchTray.locator('.main-dock-submit').click();

  const childRowA = dispatchTray.locator('.main-dock-task-row').first();
  await childRowA.waitFor({ timeout: 10_000 });
  const childThreadIdA = await childRowA.getAttribute('data-child-thread-id');
  const taskIdA1 = await childRowA.getAttribute('data-task-id');
  assert.ok(childThreadIdA && taskIdA1, 'expected spawned childThreadIdA & taskIdA1');

  // Wait for child's permission request to surface in BOTH inline task card and single-button approval banner (Req #6a).
  const banner = page.getByTestId('main-dock-approval-banner');
  await banner.waitFor({ timeout: 15_000 });
  assert.equal(await banner.locator('button').count(), 1, 'approval banner must have a single deduplicated button');
  const inlineCardA = page.locator(`[data-testid="loop-inline-task-card"][data-child-thread-id="${childThreadIdA}"]`);
  await inlineCardA.waitFor({ timeout: 10_000 });
  await page.waitForFunction(
    (tid) => document.querySelector(`[data-testid="loop-inline-task-card"][data-child-thread-id="${tid}"]`)?.getAttribute('data-task-state') === 'waiting',
    childThreadIdA,
    { timeout: 10_000 },
  );

  // Requirement #5: clicking top 「帮我督办」 while an approval is pending records grant ONLY for Loop A, pauses before approval, keeps global switch OFF, and NEVER calls global tick!
  await page.getByTestId('loop-supervise-btn').click();
  const supReceipt = page.getByTestId('loop-supervise-receipt');
  await supReceipt.waitFor({ timeout: 10_000 });
  assert.equal(await supReceipt.getAttribute('data-source'), 'top_bar');
  assert.ok((await supReceipt.innerText()).includes('督办已停在审批前'));
  assert.equal(uiTickRequests, 0, 'UI must NEVER call instance-wide POST /api/steward/supervision/tick');
  const supStatusAfterClick = await (await api(daemon, '/api/steward/supervision')).json();
  assert.equal(supStatusAfterClick.enabled, false, 'clicking top supervise must NEVER flip global switch');
  assert.deepEqual(supStatusAfterClick.activeGrants.map((g) => g.taskId), [taskIdA1], 'grant must be strictly scoped to Loop A, never Loop B');

  const bodyText = await page.locator('main.main').innerText();
  assert.ok(!bodyText.includes('</loochat-loopx>'), 'visible conversation must not contain raw </loochat-loopx> protocol tags');
  assert.ok(!bodyText.includes('goal_not_found'), 'visible Goal card must not show goal_not_found when Core status is available');

  // Real-data sidebar status grouping: ALL THREE groups visible simultaneously in a real populated state:
  // 要你处理 (Loop A waiting approval) + 进行中 (Loop B running read-only subtask) + 最近 (ordinary chat under its real project with "+")!
  await sidebar.locator('[data-status-group="need"]').locator(`[data-thread-id="${threadIdA}"]`).waitFor({ timeout: 10_000 });
  await sidebar.locator('[data-status-group="working"]').locator(`[data-thread-id="${threadIdB}"]`).waitFor({ timeout: 10_000 });
  const recentGroup = sidebar.locator('[data-status-group="recent"]');
  await recentGroup.locator('.thread-title', { hasText: '普通会话兼容验证' }).waitFor({ timeout: 10_000 });
  assert.ok(await recentGroup.locator('.group-name').count() >= 1, 'Recent group must preserve real project name');
  assert.ok(await recentGroup.locator('.group-add').count() >= 1, 'Recent group must preserve project + action');
  // Verify empty-group omission dynamically via kind filter: loop-only hides empty 最近, ordinary-only hides empty 要你处理 & 进行中.
  await filterToggle.click();
  await filterGroup.locator('.sidebar-kind-pill', { hasText: 'loop' }).click();
  assert.equal(await sidebar.locator('[data-status-group="recent"]').count(), 0, 'empty 最近 group must be omitted when only urgent loops match');
  await filterGroup.locator('.sidebar-kind-pill', { hasText: '普通' }).click();
  assert.equal(await sidebar.locator('[data-status-group="need"]').count(), 0, 'empty 要你处理 group must be omitted when only recent chats match');
  assert.equal(await sidebar.locator('[data-status-group="working"]').count(), 0, 'empty 进行中 group must be omitted when only recent chats match');
  assert.equal(await sidebar.locator('[data-status-group="recent"]').count(), 1, '最近 group remains visible for ordinary chat');
  await filterGroup.locator('.sidebar-kind-pill', { hasText: '全部' }).click();
  await sidebar.locator('[data-status-group="need"]').waitFor({ timeout: 5_000 });
  await sidebar.locator('[data-status-group="working"]').waitFor({ timeout: 5_000 });
  await sidebar.locator('[data-status-group="recent"]').waitFor({ timeout: 5_000 });
  // Verify LoopX 管家 label in .side-modes-row is not truncated even with the orange attention dot on desktop.
  const modesNotTruncated = await sidebar.locator('.side-mode-btn span:not(.side-mode-dot)').evaluateAll((els) =>
    els.every((el) => el.scrollWidth <= el.clientWidth + 1),
  );
  assert.equal(modesNotTruncated, true, 'sidebar mode labels (LoopX 管家 / 看板) must not truncate on desktop');

  // Close open trays to capture clean populated desktop state (light & dark) and assert Neon Plan A Mist Blue + zero borders/hairlines + semantic colors.
  await page.getByTestId('loop-supervise-toggle').click();
  await page.getByTestId('main-dock-tray-approvals').waitFor({ timeout: 5_000 });
  await page.locator('.main-dock-close').click();
  await banner.waitFor({ timeout: 5_000 });
  await page.waitForTimeout(220);
  const lightColors = await page.evaluate(() => {
    const probe = (expr) => {
      const el = document.createElement('span');
      el.style.color = expr;
      document.body.appendChild(el);
      const val = getComputedStyle(el).color;
      el.remove();
      return val;
    };
    const capsules = [...document.querySelectorAll('.main-dock-capsule')];
    const attCap = document.querySelector('[data-testid="main-dock-tab-approvals"]');
    const inlineCard = document.querySelector('.loop-inline-task-card.is-waiting');
    const dockAlert = document.querySelector('[data-testid="main-dock-approval-banner"]');
    return {
      warnToken: probe('var(--warn)'),
      mutedToken: probe('var(--muted)'),
      mistBgToken: probe('var(--loop-pill-mist-bg)'),
      mistFgToken: probe('var(--loop-pill-mist-fg)'),
      mistDotToken: probe('var(--loop-pill-mist-dot)'),
      mistSurfaceToken: probe('color-mix(in srgb, var(--loop-pill-mist-bg) 55%, var(--bg))'),
      dockBorderTop: getComputedStyle(document.querySelector('.main-dock')).borderTopWidth,
      stripBorderTop: getComputedStyle(document.querySelector('.main-dock-strip')).borderTopWidth,
      capsBorderTop: getComputedStyle(document.querySelector('.main-dock-capsules')).borderTopWidth,
      anyCapsuleBorder: capsules.some((el) => getComputedStyle(el).borderTopWidth !== '0px' || getComputedStyle(el).borderLeftWidth !== '0px'),
      attCapBg: getComputedStyle(attCap).backgroundColor,
      attCapFg: getComputedStyle(attCap).color,
      inlineCardBorder: getComputedStyle(inlineCard).borderTopWidth,
      superviseWaitingDot: getComputedStyle(document.querySelector('.loop-supervise-dot.is-waiting')).backgroundColor,
      inlineWaitingDot: getComputedStyle(inlineCard.querySelector('.loop-inline-task-dot.is-waiting')).backgroundColor,
      inlineWaitingText: getComputedStyle(inlineCard.querySelector('.loop-inline-task-status.is-waiting')).color,
      inlineWaitingArrow: getComputedStyle(inlineCard.querySelector('.loop-inline-task-arrow')).color,
      inlineWaitingSupNote: getComputedStyle(inlineCard.querySelector('.loop-inline-task-sup-note')).color,
      dockAlertBg: getComputedStyle(dockAlert).backgroundColor,
      dockAlertDot: getComputedStyle(document.querySelector('.main-dock-alert-dot')).backgroundColor,
      inlineCardBg: getComputedStyle(inlineCard).backgroundColor,
    };
  });
  assert.equal(lightColors.dockBorderTop, '0px', 'bottom dock must have no top hairline');
  assert.equal(lightColors.stripBorderTop, '0px', 'dock strip must have no top hairline');
  assert.equal(lightColors.capsBorderTop, '0px', 'dock capsules must have no top hairline');
  assert.equal(lightColors.anyCapsuleBorder, false, 'dock capsules must have no persistent border');
  assert.equal(lightColors.attCapBg, lightColors.mistBgToken, 'light attention capsule must use Mist Blue bg');
  assert.equal(lightColors.attCapFg, lightColors.mistFgToken, 'light attention capsule must use Mist Blue fg');
  assert.equal(lightColors.inlineCardBorder, '0px', 'inline task row must be frameless');
  assert.equal(lightColors.superviseWaitingDot, lightColors.warnToken, 'top bar waiting dot must resolve to --warn');
  assert.equal(lightColors.inlineCardBg, lightColors.mistSurfaceToken, 'light waiting card must use lighter Mist Blue surface');
  assert.equal(lightColors.dockAlertBg, lightColors.inlineCardBg, 'light approval banner must share Mist Blue waiting surface');
  assert.notEqual(lightColors.inlineCardBg, lightColors.attCapBg, 'light waiting surfaces must stay lighter than Mist Blue capsule');
  assert.equal(lightColors.inlineWaitingDot, lightColors.mistDotToken, 'light waiting dot must use Mist Blue dot token');
  assert.equal(lightColors.inlineWaitingText, lightColors.mistFgToken, 'light waiting status must use Mist Blue fg token');
  assert.equal(lightColors.inlineWaitingArrow, lightColors.mistDotToken, 'light waiting arrow must use Mist Blue dot token');
  assert.equal(lightColors.dockAlertDot, lightColors.mistDotToken, 'light dock alert dot must use Mist Blue dot token');
  assert.equal(lightColors.inlineWaitingSupNote, lightColors.mutedToken, 'light waiting supervised note must use neutral muted text');
  await snap('01-desktop-light-loop-a-supervise-cards');

  // Verify Mist Blue selected capsule + separate keyboard focus ring (status text & focus separated).
  await page.getByTestId('main-dock-tab-approvals').click();
  await page.getByTestId('main-dock-tray-approvals').waitFor({ timeout: 5_000 });
  await page.getByTestId('main-dock-tab-dispatch').focus();
  await page.waitForTimeout(220);
  const focusCheck = await page.evaluate(() => {
    const probe = (expr) => {
      const el = document.createElement('span');
      el.style.color = expr;
      document.body.appendChild(el);
      const val = getComputedStyle(el).color;
      el.remove();
      return val;
    };
    const activeCap = document.querySelector('[data-testid="main-dock-tab-approvals"]');
    return {
      mistOnBgToken: probe('var(--loop-pill-mist-on-bg)'),
      mistOnFgToken: probe('var(--loop-pill-mist-on-fg)'),
      kbdFocusToken: probe('var(--loop-kbd-focus)'),
      activeCapBg: getComputedStyle(activeCap).backgroundColor,
      activeCapFg: getComputedStyle(activeCap).color,
      activeCapBorder: getComputedStyle(activeCap).borderTopWidth,
    };
  });
  assert.equal(focusCheck.activeCapBg, focusCheck.mistOnBgToken, 'selected capsule must use deeper Mist Blue');
  assert.equal(focusCheck.activeCapFg, focusCheck.mistOnFgToken, 'selected capsule text must use Mist Blue on-fg');
  assert.equal(focusCheck.activeCapBorder, '0px', 'selected capsule must remain borderless');
  assert.notEqual(focusCheck.kbdFocusToken, focusCheck.mistOnBgToken, 'keyboard focus ring token must stay independent of Mist Blue fill');
  await page.keyboard.press('Escape');
  await page.getByTestId('main-dock-tray-approvals').waitFor({ state: 'detached', timeout: 5_000 });

  // Capture desktop unified 新建 menu + on-demand filter visual state before dark check,
  // and verify Escape closes ONLY the topmost 新建 menu without collapsing the open filter bar.
  await filterToggle.click();
  await filterGroup.waitFor({ timeout: 5_000 });
  await newBtn.click();
  await page.getByRole('menuitem', { name: '新 loop', exact: true }).waitFor({ timeout: 5_000 });
  await snap('01b-desktop-light-sidebar-menu-filter');
  await page.keyboard.press('Escape');
  await page.getByRole('menuitem', { name: '新 loop', exact: true }).waitFor({ state: 'detached', timeout: 5_000 });
  assert.equal(await filterGroup.count(), 1, 'Escape on 新建 menu must not simultaneously collapse the open filter bar');
  await page.keyboard.press('Escape');
  await filterGroup.waitFor({ state: 'detached', timeout: 5_000 });

  // Capture mobile light (390x844) while Loop A has real waiting approval (Mist Blue attention + selected capsule) and sidebar shows all 3 groups!
  if (shotDir) {
    const mobileMistCtx = await browser.newContext({ viewport: { width: 390, height: 844 } });
    const mobileMistPage = await mobileMistCtx.newPage();
    try {
      await openUi(mobileMistPage, daemon);
      await mobileMistPage.locator('.menu-btn').click();
      await mobileMistPage.locator('[data-status-group="need"]').locator(`[data-thread-id="${threadIdA}"]`).waitFor({ timeout: 10_000 });
      await mobileMistPage.locator('[data-status-group="working"]').locator(`[data-thread-id="${threadIdB}"]`).waitFor({ timeout: 10_000 });
      await mobileMistPage.locator('[data-status-group="recent"]').waitFor({ timeout: 10_000 });
      await mobileMistPage.waitForTimeout(300);
      await snap('04a-mobile-light-sidebar-3groups', mobileMistPage);

      await mobileMistPage.locator(`[data-thread-id="${threadIdA}"] button.thread-item`).click();
      await mobileMistPage.getByTestId('main-dock-approval-banner').waitFor({ timeout: 10_000 });
      await mobileMistPage.getByTestId('loop-inline-tasks').waitFor({ timeout: 5_000 });
      await mobileMistPage.evaluate(() => {
        const scroller = document.querySelector('.scroller');
        if (scroller) scroller.scrollTop = scroller.scrollHeight;
      });
      await mobileMistPage.waitForTimeout(260);
      const mobileMistColors = await mobileMistPage.evaluate(() => {
        const probe = (expr) => {
          const el = document.createElement('span');
          el.style.color = expr;
          document.body.appendChild(el);
          const val = getComputedStyle(el).color;
          el.remove();
          return val;
        };
        const attCap = document.querySelector('[data-testid="main-dock-tab-approvals"]');
        const caps = [...document.querySelectorAll('.main-dock-capsule')];
        const ys = caps.map((el) => Math.round(el.getBoundingClientRect().top));
        return {
          mistBgToken: probe('var(--loop-pill-mist-bg)'),
          attCapBg: getComputedStyle(attCap).backgroundColor,
          sameRow: ys.length === 4 && Math.max(...ys) - Math.min(...ys) <= 2,
          anyBorder: caps.some((el) => getComputedStyle(el).borderTopWidth !== '0px'),
          dockBorderTop: getComputedStyle(document.querySelector('.main-dock')).borderTopWidth,
        };
      });
      assert.equal(mobileMistColors.attCapBg, mobileMistColors.mistBgToken, 'mobile light waiting capsule must use Mist Blue bg');
      assert.equal(mobileMistColors.sameRow, true, 'mobile waiting capsules must sit on one row');
      assert.equal(mobileMistColors.anyBorder, false, 'mobile waiting capsules must remain borderless');
      assert.equal(mobileMistColors.dockBorderTop, '0px', 'mobile waiting dock must have no top hairline');
      await snap('05a-mobile-light-loop-a-mist-attention', mobileMistPage);

      // Tap 「要你处理 1」 to verify selected deeper Mist Blue capsule on mobile too.
      await mobileMistPage.getByTestId('main-dock-tab-approvals').click();
      await mobileMistPage.getByTestId('main-dock-tray-approvals').waitFor({ timeout: 5_000 });
      await mobileMistPage.waitForTimeout(220);
      await snap('05b-mobile-light-loop-a-mist-selected', mobileMistPage);
    } finally {
      await mobileMistCtx.close();
    }
  }

  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'dark'));
  await page.waitForTimeout(220);
  const darkColors = await page.evaluate(() => {
    const probe = (expr) => {
      const el = document.createElement('span');
      el.style.color = expr;
      document.body.appendChild(el);
      const val = getComputedStyle(el).color;
      el.remove();
      return val;
    };
    const capsules = [...document.querySelectorAll('.main-dock-capsule')];
    const attCap = document.querySelector('[data-testid="main-dock-tab-approvals"]');
    const inlineCard = document.querySelector('.loop-inline-task-card.is-waiting');
    const dockAlert = document.querySelector('[data-testid="main-dock-approval-banner"]');
    return {
      warnToken: probe('var(--warn)'),
      mutedToken: probe('var(--muted)'),
      mistBgToken: probe('var(--loop-pill-mist-bg)'),
      mistFgToken: probe('var(--loop-pill-mist-fg)'),
      mistDotToken: probe('var(--loop-pill-mist-dot)'),
      mistSurfaceToken: probe('color-mix(in srgb, var(--loop-pill-mist-bg) 55%, var(--bg))'),
      dangerToken: probe('var(--danger)'),
      positiveToken: probe('var(--positive)'),
      loopxBlueToken: probe('var(--loopx-blue)'),
      anyCapsuleBorder: capsules.some((el) => getComputedStyle(el).borderTopWidth !== '0px'),
      attCapBg: getComputedStyle(attCap).backgroundColor,
      attCapFg: getComputedStyle(attCap).color,
      superviseWaitingDot: getComputedStyle(document.querySelector('.loop-supervise-dot.is-waiting')).backgroundColor,
      inlineWaitingDot: getComputedStyle(inlineCard.querySelector('.loop-inline-task-dot.is-waiting')).backgroundColor,
      inlineWaitingText: getComputedStyle(inlineCard.querySelector('.loop-inline-task-status.is-waiting')).color,
      inlineWaitingArrow: getComputedStyle(inlineCard.querySelector('.loop-inline-task-arrow')).color,
      inlineWaitingSupNote: getComputedStyle(inlineCard.querySelector('.loop-inline-task-sup-note')).color,
      dockAlertBg: getComputedStyle(dockAlert).backgroundColor,
      dockAlertDot: getComputedStyle(document.querySelector('.main-dock-alert-dot')).backgroundColor,
      inlineCardBg: getComputedStyle(inlineCard).backgroundColor,
    };
  });
  assert.equal(darkColors.anyCapsuleBorder, false, 'dark dock capsules must remain borderless');
  assert.equal(darkColors.attCapBg, darkColors.mistBgToken, 'dark attention capsule must use dark Mist Blue bg');
  assert.equal(darkColors.attCapFg, darkColors.mistFgToken, 'dark attention capsule must use dark Mist Blue fg');
  assert.equal(darkColors.superviseWaitingDot, darkColors.warnToken, 'dark top bar waiting dot must resolve to dark --warn');
  assert.equal(darkColors.inlineCardBg, darkColors.mistSurfaceToken, 'dark waiting card must use dark lighter Mist Blue surface');
  assert.equal(darkColors.dockAlertBg, darkColors.inlineCardBg, 'dark approval banner must share dark Mist Blue waiting surface');
  assert.notEqual(darkColors.inlineCardBg, darkColors.attCapBg, 'dark waiting surfaces must stay lighter than Mist Blue capsule');
  assert.equal(darkColors.inlineWaitingDot, darkColors.mistDotToken, 'dark waiting dot must use dark Mist Blue dot token');
  assert.equal(darkColors.inlineWaitingText, darkColors.mistFgToken, 'dark waiting status must use dark Mist Blue fg token');
  assert.equal(darkColors.inlineWaitingArrow, darkColors.mistDotToken, 'dark waiting arrow must use dark Mist Blue dot token');
  assert.equal(darkColors.dockAlertDot, darkColors.mistDotToken, 'dark dock alert dot must use dark Mist Blue dot token');
  assert.equal(darkColors.inlineWaitingSupNote, darkColors.mutedToken, 'dark waiting supervised note must use neutral muted text');
  assert.notEqual(darkColors.inlineCardBg, lightColors.inlineCardBg, 'dark inline card tint must differ from light tint');
  assert.equal(darkColors.dangerToken, 'rgb(249, 112, 102)');
  assert.equal(darkColors.positiveToken, 'rgb(63, 154, 114)');
  assert.equal(darkColors.loopxBlueToken, 'rgb(123, 151, 242)');
  await snap('02-desktop-dark-loop-a-supervise-cards');
  await page.evaluate(() => document.documentElement.removeAttribute('data-theme'));

  // 8. Verify cross-loop isolation: Loop B sees ZERO approvals, ZERO supervision grants/receipts from Loop A, and ONLY its own task!
  await sidebar.locator(`[data-thread-id="${threadIdB}"] button.thread-item`).click();
  await page.waitForFunction((g) => document.querySelector('.main-dock')?.getAttribute('data-goal-id') === g, goalIdB);
  await page.waitForTimeout(300);
  assert.equal(await page.getByTestId('main-dock-approval-banner').count(), 0, 'Loop A approval must NOT leak to Loop B');
  assert.equal(await page.getByTestId('loop-supervise-receipt').count(), 0, 'Loop A supervision receipt must NOT leak to Loop B');
  assert.equal(await page.locator(`[data-testid="loop-inline-task-card"][data-task-id="${taskIdA1}"]`).count(), 0, 'Loop A task must NOT leak to Loop B');
  assert.equal(await page.locator(`[data-testid="loop-inline-task-card"][data-task-id="${taskIdB}"]`).count(), 1, 'Loop B keeps its own task');

  // 9. Return to Loop A -> verify inline waiting card entry & banner 「去处理」 entry -> approve -> return via 「← loop · ...」!
  await sidebar.locator(`[data-thread-id="${threadIdA}"] button.thread-item`).click();
  await banner.waitFor({ timeout: 10_000 });
  await inlineCardA.click();
  await page.locator('.action-sheet').waitFor({ timeout: 10_000 });
  await page.getByTestId('back-to-main-conversation').click();
  await page.waitForFunction((g) => document.querySelector('.main-dock')?.getAttribute('data-goal-id') === g, goalIdA);
  await banner.waitFor({ timeout: 10_000 });
  await page.getByTestId('main-dock-banner-action').click();
  await page.getByTestId('main-dock-tray-approvals').waitFor({ timeout: 5_000 });
  await page.getByTestId('main-dock-open-approval-thread').first().click();

  await page.locator('.action-sheet').waitFor({ timeout: 10_000 });
  await page.getByTestId('back-to-main-conversation').waitFor({ timeout: 5_000 });
  assert.ok((await page.getByTestId('back-to-main-conversation').innerText()).includes('loop ·'));
  await page.locator('.action-sheet button.primary').click();
  await page.getByText('已按批准结果完成风控依赖安装与回归校验。').waitFor({ timeout: 15_000 });

  await page.getByTestId('back-to-main-conversation').click();
  await page.waitForFunction((g) => document.querySelector('.main-dock')?.getAttribute('data-goal-id') === g, goalIdA);
  await page.waitForFunction(() => document.querySelectorAll('[data-testid="main-dock-approval-banner"]').length === 0, { timeout: 10_000 });

  // Writable child task enters real 「待验收」(reviewing) under 「进行中」 rather than faking auto-accept!
  await page.getByTestId('main-dock-tab-dispatch').click();
  const reviewRowA = page.locator(`[data-testid="main-dock-tray-dispatch"] [data-child-thread-id="${childThreadIdA}"]`);
  await reviewRowA.locator('.main-dock-task-summary', { hasText: '已按批准结果完成风控依赖安装与回归校验。' }).waitFor({ timeout: 10_000 });
  assert.equal(await reviewRowA.getAttribute('data-task-state'), 'reviewing');

  // Explicit owner acceptance via real POST /api/steward/tasks/:id/review moves it to 「已完成」.
  await reviewRowA.getByTestId('main-dock-accept-review').click();
  await page.getByTestId('main-dock-tab-done').click();
  await page.locator(`[data-testid="main-dock-tray-done"] [data-child-thread-id="${childThreadIdA}"] .main-dock-task-summary`, { hasText: '已按批准结果完成风控依赖安装与回归校验。' }).waitFor({ timeout: 10_000 });
  await page.locator('.main-dock-close').click();

  // 10. Model-driven dispatch from Loop A via real LOOCHAT_MAIN_SOCKET + LOOCHAT_MAIN_TOKEN!
  await page.locator('.composer textarea').fill('请帮我派一个子 Agent 做接口时延巡检');
  await page.locator('.composer textarea').press('Enter');
  await page.getByText('已为你派出「接口时延巡检」子任务，结果与审批会直接回到当前 loop。').waitFor({ timeout: 15_000 });
  const inlineModelCard = page.locator('[data-testid="loop-inline-task-card"]', { hasText: '接口时延巡检' });
  await inlineModelCard.waitFor({ timeout: 10_000 });
  const childThreadIdModel = await inlineModelCard.getAttribute('data-child-thread-id');
  const taskIdModel = await inlineModelCard.getAttribute('data-task-id');
  assert.ok(childThreadIdModel && taskIdModel && childThreadIdModel !== childThreadIdA);

  // If project memory carried the earlier approval title into the child prompt, approve inline cleanly.
  await page.waitForTimeout(300);
  const surfBeforeChatSup = await (await api(daemon, `/api/steward/surface?goalId=${encodeURIComponent(goalIdA)}&parentThreadId=${encodeURIComponent(threadIdA)}`)).json();
  if ((surfBeforeChatSup.inlineCards ?? []).some((c) => c.kind === 'thread_approval')) {
    if (await page.getByTestId('main-dock-tray-approvals').count() === 0) {
      await page.getByTestId('main-dock-tab-approvals').click();
    }
    await page.getByTestId('main-dock-tray-approvals').getByRole('button', { name: 'Allow' }).first().click();
    await page.waitForFunction(
      async () => document.querySelectorAll('[data-testid="main-dock-tray-approvals"] [data-approval-id]').length === 0,
      { timeout: 10_000 },
    );
    await page.locator('.main-dock-close').click();
  }

  // 11. Requirement #5 (chat input 「帮我督办」 + real global switch OFF -> General Settings -> global ON -> controlled scheduler tick verifies Loop A advances & Loop B untouched!):
  const beforeChatSuperviseMessages = await page.locator('.msg.user').count();
  await page.locator('.composer textarea').fill('帮我督办');
  await page.locator('.composer textarea').press('Enter');
  await page.waitForFunction(
    () => document.querySelector('[data-testid="loop-supervise-receipt"]')?.getAttribute('data-source') === 'chat_input',
    { timeout: 10_000 },
  );
  assert.equal(await page.locator('.msg.user').count(), beforeChatSuperviseMessages, 'chat 帮我督办 must NOT fake success with a plain chat turn');
  assert.equal(uiTickRequests, 0, 'chat 帮我督办 must NEVER call global tick');
  const chatReceiptText = await page.getByTestId('loop-supervise-receipt').innerText();
  assert.ok(chatReceiptText.includes('全局自动督办未开启'), `unexpected chat receipt: ${chatReceiptText}`);
  // Numerator and denominator must use the exact same eligible task set (1 / 1, NEVER 2 / 1)!
  assert.ok((await page.getByTestId('loop-supervise-scope-summary').innerText()).includes('1 / 1'));

  // Open real General Settings via panel link -> explicitly turn on 「管家自动督办」.
  await page.getByTestId('loop-supervise-panel-settings').click();
  await page.getByText('管家自动督办').waitFor({ timeout: 5_000 });
  await page.getByRole('button', { name: '管家自动督办' }).click();
  await page.getByRole('menuitemradio', { name: '开启' }).click();
  await page.keyboard.press('Escape');
  await page.locator('.settings-back, .close-settings, button[aria-label="返回"], button[aria-label="关闭"]').first().click().catch(() => {});
  if (await page.getByTestId('loop-supervise-bar').count() === 0) {
    await sidebar.locator(`[data-thread-id="${threadIdA}"] button.thread-item`).click();
  }
  await page.waitForFunction(
    () => document.querySelector('[data-testid="loop-supervise-bar"]')?.getAttribute('data-global-supervision') === 'on',
    { timeout: 10_000 },
  );
  // Once global ON + 1/1 eligible granted, top bar replaces generic 「帮我督办」 CTA with active 「督办已生效」 button!
  await page.getByTestId('loop-supervise-active-btn').waitFor({ timeout: 5_000 });
  assert.equal(await page.getByTestId('loop-supervise-btn').count(), 0, 'active loop should not keep generic 帮我督办 as primary CTA');

  // Trigger chat 「帮我督办」 again (idempotent, still 0 UI global ticks!) -> confirms scoped active receipt.
  await page.locator('.composer textarea').fill('帮我督办');
  await page.locator('.composer textarea').press('Enter');
  await page.waitForFunction(
    () => document.querySelector('[data-testid="loop-supervise-receipt"]')?.textContent?.includes('1 / 1 项可督办子任务'),
    { timeout: 10_000 },
  );
  assert.equal(uiTickRequests, 0, 'UI must STILL have 0 calls to global /api/steward/supervision/tick');

  // Now simulate the native background scheduler via a test-controlled API tick:
  // confirm ONLY Loop A's granted task (taskIdModel) is reviewed/tracked, while Loop B's ungranted task (taskIdB) has ZERO grants and ZERO forced supervision events!
  const beforeTickStatus = await (await api(daemon, '/api/steward/supervision')).json();
  assert.equal(beforeTickStatus.activeGrants.some((g) => g.taskId === taskIdB), false, 'Loop B must NEVER receive a grant from Loop A');
  assert.equal(beforeTickStatus.activeGrants.some((g) => g.taskId === taskIdModel), true, 'Loop A task must hold active grant');

  const controlledTick = await (await api(daemon, '/api/steward/supervision/tick', { method: 'POST', body: JSON.stringify({}) })).json();
  assert.ok(controlledTick.reviewsRun >= 1, `expected controlled scheduler tick to review granted Loop A task, got ${JSON.stringify(controlledTick)}`);
  const afterTickStatus = await (await api(daemon, '/api/steward/supervision')).json();
  const loopAEvents = (afterTickStatus.recentEvents ?? []).filter((ev) => ev.taskId === taskIdModel);
  const loopBEvents = (afterTickStatus.recentEvents ?? []).filter((ev) => ev.taskId === taskIdB);
  assert.ok(loopAEvents.length > 0, 'expected per-task supervision events for Loop A granted task');
  assert.equal(loopBEvents.length, 0, 'Loop B ungranted task must have ZERO supervision events after scheduler tick');

  // Verify raw closeout template text NEVER leaks onto visible task cards!
  await page.reload();
  await sidebar.locator(`[data-thread-id="${threadIdA}"] button.thread-item`).click();
  await page.waitForFunction((g) => document.querySelector('.main-dock')?.getAttribute('data-goal-id') === g, goalIdA);
  await page.getByTestId('loop-supervise-active-btn').click();
  await page.getByTestId('loop-supervise-panel').waitFor({ timeout: 5_000 });
  const visibleCardsText = await page.getByTestId('loop-inline-tasks').innerText();
  assert.ok(!visibleCardsText.includes('merged="yes|no|n/a"'), `closeout template leaked into inline cards: ${visibleCardsText}`);
  assert.ok(!visibleCardsText.includes('dispatched:task_'), `raw dispatch UUID leaked into inline cards: ${visibleCardsText}`);
  assert.ok((await page.getByTestId('loop-supervise-scope-summary').innerText()).includes('1 / 1'));
  const activeColors = await page.evaluate(() => ({
    superviseActiveDot: getComputedStyle(document.querySelector('.loop-supervise-dot.is-active')).backgroundColor,
    superviseActiveBtnText: getComputedStyle(document.querySelector('[data-testid="loop-supervise-active-btn"]')).color,
  }));
  assert.equal(activeColors.superviseActiveDot, 'rgb(47, 91, 211)');
  assert.equal(activeColors.superviseActiveBtnText, 'rgb(47, 91, 211)');
  await snap('03-desktop-light-loop-a-supervision-active');

  // Revoke Loop A grants via explicit 「撤销本 loop 授权」 and confirm Loop A grants clear while global switch stays unchanged.
  await page.getByTestId('loop-supervise-revoke-btn').click();
  await page.waitForFunction(
    () => document.querySelector('[data-testid="loop-supervise-receipt"]')?.getAttribute('data-mode') === 'revoke',
    { timeout: 10_000 },
  );
  const supStatusAfterRevoke = await (await api(daemon, '/api/steward/supervision')).json();
  assert.equal(supStatusAfterRevoke.enabled, true, 'revoking loop grant must not alter global switch');
  assert.equal(supStatusAfterRevoke.activeGrants.length, 0, 'Loop A grants must be revoked');

  // 12. Persistent Core Goal todos directly under loop + reload + two-loop isolation!
  await page.getByTestId('main-dock-tab-todos').click();
  const todosTray = page.getByTestId('main-dock-tray-todos');
  await todosTray.waitFor({ timeout: 5_000 });
  await todosTray.getByRole('button', { name: '新建任务' }).click();
  await todosTray.locator('textarea').fill('补齐支付风控回归单测');
  await todosTray.getByRole('button', { name: '预览创建' }).click();
  await todosTray.getByRole('button', { name: '确认创建' }).click();
  await todosTray.getByRole('button', { name: '确认创建' }).waitFor({ state: 'detached', timeout: 10_000 });
  await todosTray.getByText('补齐支付风控回归单测').first().waitFor({ timeout: 10_000 });

  await sidebar.locator(`[data-thread-id="${threadIdB}"] button.thread-item`).click();
  await page.waitForFunction((g) => document.querySelector('.main-dock')?.getAttribute('data-goal-id') === g, goalIdB);
  await todosTray.waitFor({ timeout: 5_000 });
  await page.waitForTimeout(300);
  assert.equal(await todosTray.getByText('补齐支付风控回归单测').count(), 0);
  await todosTray.getByRole('button', { name: '新建任务' }).click();
  await todosTray.locator('textarea').fill('核对周报指标数据源');
  await todosTray.getByRole('button', { name: '预览创建' }).click();
  await todosTray.getByRole('button', { name: '确认创建' }).click();
  await todosTray.getByRole('button', { name: '确认创建' }).waitFor({ state: 'detached', timeout: 10_000 });
  await todosTray.getByText('核对周报指标数据源').first().waitFor({ timeout: 10_000 });

  await page.reload();
  await sidebar.locator(`[data-thread-id="${threadIdA}"] button.thread-item`).click();
  await page.waitForFunction((g) => document.querySelector('.main-dock')?.getAttribute('data-goal-id') === g, goalIdA);
  await page.getByTestId('main-dock-tab-todos').click();
  await page.getByTestId('main-dock-tray-todos').getByText('补齐支付风控回归单测').waitFor({ timeout: 10_000 });
  assert.equal(await page.getByTestId('main-dock-tray-todos').getByText('核对周报指标数据源').count(), 0);

  // Add a clean natural follow-up turn in Loop A so mobile screenshot shows natural synthetic chat + clean inline cards (zero raw dispatch UUIDs on screen!).
  await page.locator('.main-dock-close').click();
  await page.locator('.composer textarea').fill('汇总当前风控依赖与接口时延核查进展');
  await page.locator('.composer textarea').press('Enter');
  await page.getByText('风控依赖安装已验收完成；接口时延巡检已完成首轮核查，正等待最终确认。').waitFor({ timeout: 15_000 });

  // Mobile viewport (390x844) visual & layout verification (single top-bar 新建, zero bottom hairline, borderless 4 pills on one row).
  const mobileCtx = await browser.newContext({ viewport: { width: 390, height: 844 } });
  const mobilePage = await mobileCtx.newPage();
  await openUi(mobilePage, daemon);
  await mobilePage.locator('.menu-btn').click();
  await mobilePage.locator(`[data-thread-id="${threadIdA}"] button.thread-item`).waitFor({ timeout: 10_000 });
  await mobilePage.waitForTimeout(350);
  // Mobile sidebar uses the same single top-bar 新建 entry (no floating bottom 新对话 pill!).
  assert.equal(await mobilePage.locator('.sidebar .sidebar-float .new-thread').count(), 0, 'mobile must not keep floating bottom 新对话 pill');
  await mobilePage.locator('.sidebar').getByRole('button', { name: '新建', exact: true }).waitFor({ timeout: 5_000 });
  await snap('04-mobile-light-sidebar', mobilePage);
  await mobilePage.locator(`[data-thread-id="${threadIdA}"] button.thread-item`).click();
  await mobilePage.locator('.main-dock').waitFor({ timeout: 10_000 });
  await mobilePage.getByTestId('loop-supervise-bar').waitFor({ timeout: 5_000 });
  await mobilePage.getByTestId('loop-inline-tasks').waitFor({ timeout: 5_000 });
  await mobilePage.evaluate(() => {
    const scroller = document.querySelector('.scroller');
    if (scroller) scroller.scrollTop = scroller.scrollHeight;
  });
  await mobilePage.waitForTimeout(250);
  // Assert <time> ("刚刚") sits on a single line AND all 4 Mist Blue capsules fit one row (>= 34px, 0px borders, 0px top hairline, zero clipping)!
  const mobileMetrics = await mobilePage.evaluate(() => {
    const timeEl = document.querySelector('.loop-inline-task-meta time');
    const capsWrap = document.querySelector('.main-dock-capsules');
    const caps = [...document.querySelectorAll('.main-dock-capsule')];
    const rects = caps.map((el) => el.getBoundingClientRect());
    return {
      timeHeight: timeEl ? timeEl.getBoundingClientRect().height : 0,
      dockBorderTop: getComputedStyle(document.querySelector('.main-dock')).borderTopWidth,
      capsOverflow: capsWrap ? capsWrap.scrollWidth - capsWrap.clientWidth : 0,
      capsuleCount: caps.length,
      minHeight: Math.min(...rects.map((r) => r.height)),
      sameRow: rects.every((r) => Math.abs(r.top - rects[0].top) <= 2),
      anyBorder: caps.some((el) => getComputedStyle(el).borderTopWidth !== '0px'),
    };
  });
  assert.ok(mobileMetrics.timeHeight < 26, `expected single-line relative time on mobile, got height=${mobileMetrics.timeHeight}px`);
  assert.equal(mobileMetrics.dockBorderTop, '0px', 'mobile dock must have no bottom gray hairline');
  assert.equal(mobileMetrics.capsuleCount, 4);
  assert.equal(mobileMetrics.sameRow, true, 'all 4 mobile capsules must sit on one single row');
  assert.ok(mobileMetrics.minHeight >= 33.5, `mobile capsules must be >= 34px tall, got ${mobileMetrics.minHeight}`);
  assert.ok(mobileMetrics.capsOverflow <= 1, `mobile capsules must not clip horizontally, overflow=${mobileMetrics.capsOverflow}px`);
  assert.equal(mobileMetrics.anyBorder, false, 'mobile capsules must have no persistent border');
  await snap('05-mobile-light-loop-a-cards', mobilePage);
  await mobilePage.evaluate(() => document.documentElement.setAttribute('data-theme', 'dark'));
  await mobilePage.waitForTimeout(100);
  await snap('06-mobile-dark-loop-a-cards', mobilePage);
  await mobileCtx.close();

  console.log(
    JSON.stringify({
      e2eEvidence: {
        goalIdA,
        threadIdA,
        taskIdA1,
        childThreadIdA,
        taskIdModel,
        childThreadIdModel,
        goalIdB,
        threadIdB,
        taskIdB,
        uiTickRequests,
        loopAEventsCount: loopAEvents.length,
        loopBEventsCount: loopBEvents.length,
        lightColors,
        darkColors,
        activeColors,
      },
    }),
  );
});

test('zero-subtask supervision lifecycle: arm at 0 tasks -> same-loop bridging (readonly ceiling), Loop D isolation, reload/switch/page-close-reopen/cross-browser boundaries, and revoke stop', async () => {
  let uiTickRequests = 0;
  const ctx2 = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  ctx2.on('request', (req) => {
    if (req.method() === 'POST' && req.url().includes('/api/steward/supervision/tick')) {
      uiTickRequests += 1;
    }
  });

  async function waitForGrant(taskId, timeoutMs = 10_000) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      const status = await (await api(daemon, '/api/steward/supervision')).json();
      const found = (status.activeGrants ?? []).find((g) => g.taskId === taskId);
      if (found) return found;
      await new Promise((r) => setTimeout(r, 150));
    }
    throw new Error(`Timed out waiting for active supervision grant on task ${taskId}`);
  }

  let page2 = await ctx2.newPage();
  let ctx3 = null;
  try {
    await openUi(page2, daemon);
    const sidebar2 = page2.locator('.sidebar');
    const confirmDialog2 = page2.locator('.goal-confirm');
    const dock2 = page2.locator('.main-dock');

    // Create Loop C (starts with 0 subtasks).
    await pickFromNewMenu(page2, sidebar2, '新 loop');
    await page2.locator('.composer textarea').fill('零子任务督办验证');
    await page2.locator('.composer textarea').press('Enter');
    await confirmDialog2.waitFor({ timeout: 10_000 });
    await confirmDialog2.locator('.goal-confirm-note.ok').waitFor({ timeout: 10_000 });
    await confirmDialog2.getByRole('button', { name: '创建 Goal 并开始' }).click();
    await confirmDialog2.waitFor({ state: 'detached', timeout: 10_000 });
    await dock2.waitFor({ timeout: 10_000 });
    const goalIdC = await dock2.getAttribute('data-goal-id');
    const threadIdC = await dock2.getAttribute('data-thread-id');
    assert.ok(goalIdC && threadIdC, 'expected goalIdC & threadIdC');

    // Create Loop D (isolated control loop, also starts with 0 subtasks).
    await pickFromNewMenu(page2, sidebar2, '新 loop');
    await page2.locator('.composer textarea').fill('隔离对照事项');
    await page2.locator('.composer textarea').press('Enter');
    await confirmDialog2.waitFor({ timeout: 10_000 });
    await confirmDialog2.locator('.goal-confirm-note.ok').waitFor({ timeout: 10_000 });
    await confirmDialog2.getByRole('button', { name: '创建 Goal 并开始' }).click();
    await confirmDialog2.waitFor({ state: 'detached', timeout: 10_000 });
    await page2.waitForFunction((prev) => document.querySelector('.main-dock')?.getAttribute('data-goal-id') !== prev, goalIdC);
    const goalIdD = await dock2.getAttribute('data-goal-id');
    const threadIdD = await dock2.getAttribute('data-thread-id');
    assert.ok(goalIdD && threadIdD && goalIdD !== goalIdC);

    // 1. Switch to Loop C while it has 0 subtasks -> say 「帮我督办」 in chat!
    await sidebar2.locator(`[data-thread-id="${threadIdC}"] button.thread-item`).click();
    await page2.waitForFunction((g) => document.querySelector('.main-dock')?.getAttribute('data-goal-id') === g, goalIdC);

    const beforeMsgsC = await page2.locator('.msg.user').count();
    await page2.locator('.composer textarea').fill('帮我督办');
    await page2.locator('.composer textarea').press('Enter');
    await page2.waitForFunction(
      () => document.querySelector('[data-testid="loop-supervise-bar"]')?.getAttribute('data-standing-intent') === 'armed',
      { timeout: 10_000 },
    );
    assert.equal(await page2.locator('.msg.user').count(), beforeMsgsC, '0-subtask chat 帮我督办 must not post fake user chat turn');
    await page2.getByTestId('loop-supervise-active-btn').waitFor({ timeout: 5_000 });
    assert.equal(await page2.getByTestId('loop-supervise-btn').count(), 0);
    await page2.getByTestId('loop-supervise-coverage-note').waitFor({ timeout: 5_000 });
    assert.ok((await page2.getByTestId('loop-supervise-receipt').innerText()).includes('当前 0 个子任务'));
    const statusAtZero = await (await api(daemon, '/api/steward/supervision')).json();
    assert.equal(statusAtZero.activeGrants.length, 0, 'zero subtasks must not fabricate any backend grant');

    // 2. While Loop C is open, spawn a read_only subtask WITHOUT clicking 帮我督办 again -> auto-grants with readonly ceiling only!
    await page2.getByTestId('main-dock-tab-dispatch').click();
    await page2.getByTestId('main-dock-toggle-dispatch-form').click();
    const trayC = page2.getByTestId('main-dock-tray-dispatch');
    await trayC.getByLabel('目标 Agent').selectOption('claude');
    await trayC.getByLabel('子任务权限').selectOption('read_only');
    await trayC.locator('.main-dock-input').fill('只读巡检首单');
    await trayC.locator('.main-dock-submit').click();
    const rowC1 = trayC.locator('.main-dock-task-row').first();
    await rowC1.waitFor({ timeout: 10_000 });
    const taskIdC1 = await rowC1.getAttribute('data-task-id');
    assert.ok(taskIdC1);

    const grantC1 = await waitForGrant(taskIdC1);
    assert.deepEqual(grantC1.actions, ['retry', 'continue'], 'readonly task must NEVER expand beyond retry+continue');
    await page2.getByTestId('loop-supervise-auto-granted').waitFor({ timeout: 5_000 });
    await page2.locator('.main-dock-close').click();

    // 3. Switch to Loop D -> verify standingIntent is OFF and spawning a task in Loop D receives ZERO grants!
    await sidebar2.locator(`[data-thread-id="${threadIdD}"] button.thread-item`).click();
    await page2.waitForFunction((g) => document.querySelector('.main-dock')?.getAttribute('data-goal-id') === g, goalIdD);
    assert.equal(await page2.getByTestId('loop-supervise-bar').getAttribute('data-standing-intent'), 'off');

    await page2.getByTestId('main-dock-tab-dispatch').click();
    await page2.getByTestId('main-dock-toggle-dispatch-form').click();
    const trayD = page2.getByTestId('main-dock-tray-dispatch');
    await trayD.getByLabel('目标 Agent').selectOption('claude');
    await trayD.getByLabel('子任务权限').selectOption('auto_edit');
    await trayD.locator('.main-dock-input').fill('隔离对照子任务');
    await trayD.locator('.main-dock-submit').click();
    const rowD1 = trayD.locator('.main-dock-task-row').first();
    await rowD1.waitFor({ timeout: 10_000 });
    const taskIdD1 = await rowD1.getAttribute('data-task-id');
    assert.ok(taskIdD1);
    await page2.waitForTimeout(500);
    const statusAfterD = await (await api(daemon, '/api/steward/supervision')).json();
    assert.equal(statusAfterD.activeGrants.some((g) => g.taskId === taskIdD1), false, 'Loop D task must NEVER inherit Loop C intent');

    // 4. While still viewing Loop D (Loop C inactive), spawn a new read_only task under Loop C via daemon API:
    // honest boundary: NOT granted while viewing Loop D; auto-granted immediately upon switching back to Loop C!
    const handoffSwitched = await (
      await api(daemon, '/api/steward/handoff', {
        method: 'POST',
        body: JSON.stringify({
          mode: 'spawn',
          agent: 'claude',
          title: '切走期间新增巡检',
          objective: '验证切回原 loop 后补授',
          readonly: true,
          permissionMode: 'read_only',
          returnRoute: {
            channel: 'main_conversation',
            goalId: goalIdC,
            parentThreadId: threadIdC,
            originId: threadIdC,
          },
        }),
      })
    ).json();
    const taskIdCSwitched = handoffSwitched.task?.id;
    assert.ok(taskIdCSwitched, `expected taskIdCSwitched, got ${JSON.stringify(handoffSwitched)}`);
    await page2.waitForTimeout(450);
    const statusWhileOnD = await (await api(daemon, '/api/steward/supervision')).json();
    assert.equal(
      statusWhileOnD.activeGrants.some((g) => g.taskId === taskIdCSwitched),
      false,
      'task spawned in Loop C while viewing Loop D is not granted until returning to Loop C',
    );

    // Switch back to Loop C -> reload (F5) -> verify standingIntent persists AND taskIdCSwitched auto-grants!
    await sidebar2.locator(`[data-thread-id="${threadIdC}"] button.thread-item`).click();
    await page2.waitForFunction((g) => document.querySelector('.main-dock')?.getAttribute('data-goal-id') === g, goalIdC);
    const grantCSwitched = await waitForGrant(taskIdCSwitched);
    assert.deepEqual(grantCSwitched.actions, ['retry', 'continue']);

    await page2.reload();
    await sidebar2.locator(`[data-thread-id="${threadIdC}"] button.thread-item`).click();
    await page2.waitForFunction((g) => document.querySelector('.main-dock')?.getAttribute('data-goal-id') === g, goalIdC);
    assert.equal(await page2.getByTestId('loop-supervise-bar').getAttribute('data-standing-intent'), 'armed');

    // 5. Close page completely -> spawn a new read_only task under Loop C while ZERO pages are open!
    await page2.close();
    const handoffClosed = await (
      await api(daemon, '/api/steward/handoff', {
        method: 'POST',
        body: JSON.stringify({
          mode: 'spawn',
          agent: 'claude',
          title: '关页期间新增巡检',
          objective: '验证关闭页面与重新打开覆盖边界',
          readonly: true,
          permissionMode: 'read_only',
          returnRoute: {
            channel: 'main_conversation',
            goalId: goalIdC,
            parentThreadId: threadIdC,
            originId: threadIdC,
          },
        }),
      })
    ).json();
    const taskIdCClosed = handoffClosed.task?.id;
    assert.ok(taskIdCClosed, `expected taskIdCClosed, got ${JSON.stringify(handoffClosed)}`);
    await new Promise((r) => setTimeout(r, 450));
    const statusWhileClosed = await (await api(daemon, '/api/steward/supervision')).json();
    assert.equal(
      statusWhileClosed.activeGrants.some((g) => g.taskId === taskIdCClosed),
      false,
      'honest boundary: backend per-task table does NOT auto-grant tasks spawned while browser is closed',
    );
    assert.equal(
      statusWhileClosed.activeGrants.some((g) => g.taskId === taskIdC1),
      true,
      'already-granted task persists in SQLite while browser is closed',
    );

    // Reopen Loop C in the SAME browser context -> standingIntent loads from localStorage and bridges taskIdCClosed!
    page2 = await ctx2.newPage();
    await openUi(page2, daemon);
    await page2.locator(`.sidebar [data-thread-id="${threadIdC}"] button.thread-item`).click();
    await page2.waitForFunction((g) => document.querySelector('.main-dock')?.getAttribute('data-goal-id') === g, goalIdC);
    const grantCClosed = await waitForGrant(taskIdCClosed);
    assert.deepEqual(grantCClosed.actions, ['retry', 'continue']);

    // 6. Fresh browser context (another device / cleared storage): standingIntent is OFF, while SQLite grants remain visible!
    ctx3 = await browser.newContext({ viewport: { width: 1280, height: 900 } });
    const page3 = await ctx3.newPage();
    await openUi(page3, daemon);
    await page3.locator(`.sidebar [data-thread-id="${threadIdC}"] button.thread-item`).click();
    await page3.waitForFunction((g) => document.querySelector('.main-dock')?.getAttribute('data-goal-id') === g, goalIdC);
    assert.equal(
      await page3.getByTestId('loop-supervise-bar').getAttribute('data-standing-intent'),
      'off',
      'honest boundary: another browser/device does not inherit localStorage standing intent',
    );
    await page3.getByTestId('loop-supervise-active-btn').waitFor({ timeout: 5_000 });
    await ctx3.close();
    ctx3 = null;

    // 7. Explicit 「停止督办」 in Loop C clears standingIntent + revokes all Loop C grants; next task is NOT auto-granted!
    await page2.locator('.composer textarea').fill('停止督办');
    await page2.locator('.composer textarea').press('Enter');
    await page2.waitForFunction(
      () =>
        document.querySelector('[data-testid="loop-supervise-bar"]')?.getAttribute('data-standing-intent') === 'off' &&
        document.querySelector('[data-testid="loop-supervise-receipt"]')?.getAttribute('data-mode') === 'revoke',
      { timeout: 10_000 },
    );
    const statusAfterStop = await (await api(daemon, '/api/steward/supervision')).json();
    assert.equal(statusAfterStop.enabled, true, 'stopping Loop C must keep global switch unchanged');
    assert.equal(
      statusAfterStop.activeGrants.filter((g) => [taskIdC1, taskIdCSwitched, taskIdCClosed].includes(g.taskId)).length,
      0,
      'all Loop C grants must be revoked on 停止督办',
    );

    const handoffAfterStop = await (
      await api(daemon, '/api/steward/handoff', {
        method: 'POST',
        body: JSON.stringify({
          mode: 'spawn',
          agent: 'claude',
          title: '撤销后新增子任务',
          objective: '验证撤销后不再自动补授',
          readonly: true,
          permissionMode: 'read_only',
          returnRoute: {
            channel: 'main_conversation',
            goalId: goalIdC,
            parentThreadId: threadIdC,
            originId: threadIdC,
          },
        }),
      })
    ).json();
    const taskIdCAfterStop = handoffAfterStop.task?.id;
    assert.ok(taskIdCAfterStop);
    await page2.waitForTimeout(700);
    const statusFinal = await (await api(daemon, '/api/steward/supervision')).json();
    assert.equal(statusFinal.activeGrants.some((g) => g.taskId === taskIdCAfterStop), false, 'task after revoke must NOT auto-grant');
    assert.equal(statusFinal.activeGrants.some((g) => g.taskId === taskIdD1), false, 'Loop D remains untouched');
    assert.equal(uiTickRequests, 0, 'UI must NEVER call global /api/steward/supervision/tick');

    console.log(
      JSON.stringify({
        timingE2eEvidence: {
          goalIdC,
          threadIdC,
          taskIdC1,
          taskIdCSwitched,
          taskIdCClosed,
          taskIdCAfterStop,
          goalIdD,
          taskIdD1,
          uiTickRequests,
        },
      }),
    );
  } finally {
    await ctx3?.close().catch(() => {});
    await ctx2.close().catch(() => {});
  }
});
