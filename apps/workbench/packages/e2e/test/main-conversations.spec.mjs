// Real-browser Playwright E2E for Workbench Main Conversations (Goal-backed):
// Uses real built Workbench daemon + real built React UI + real Chromium,
// paired with clearly labeled test doubles: in-process synthetic LoopX Core HTTP server + fake ACP/Pi agents.
import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdirSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { basename, join } from 'node:path';
import { startDaemon, openUi, api, launchBrowser } from '../harness.mjs';

function workspaceRef(root) {
  return `workspace-${createHash('sha256').update(root).digest('hex').slice(0, 12)}`;
}

/**
 * In-process synthetic LoopX Core test double implementing the exact HTTP contract used by
 * LoopxService (/api/chat/projects, /api/actions/preview, /api/actions/:id/apply, /api/actions),
 * GoalTasks (/api/loopx/status.json?goal_id=, /api/chat/todo/dry-run, /api/chat/todo/apply),
 * and useLoopxStatus (/status.json).
 */
async function startFakeCore(grantedRoot) {
  const ref = workspaceRef(grantedRoot);
  const state = {
    simulateDown: false,
    goals: new Map(), // goalId -> { goalId, title, objective, status, workspace, agentId, todos: { user: [], agent: [] } }
    proposals: new Map(), // proposalId -> proposal
    todoPreviews: new Map(), // previewId -> { goalId, role, text, priority, claimedBy }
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
        recommended_action: `继续推进 ${g.title}`,
        next_action: `继续推进 ${g.title}`,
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

    if (req.method === 'GET' && path === '/healthz') {
      return json(200, { ok: true });
    }
    if (req.method === 'GET' && path === '/api/chat/projects') {
      return json(200, { projects: [{ title: basename(grantedRoot), goal_workspace_ref: ref }] });
    }
    if (req.method === 'GET' && path === '/api/attached-sessions') {
      return json(200, { bindings: [] });
    }
    if (req.method === 'GET' && path === '/status.json') {
      const goalFilter = url.searchParams.get('goal_id');
      return json(200, buildStatusPayload(goalFilter));
    }
    if (req.method === 'GET' && path === '/api/actions') {
      return json(200, { proposals: [] });
    }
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
        resource_ids: {
          goal_id: goalId,
          managed_agent_id: null,
          goal_instance_id: null,
        },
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
  // Start daemon with a pre-created workdir so fakeCore grants that exact workdir.
  const workdir = join('/tmp', `loochat-main-e2e-${Date.now()}`);
  mkdirSync(workdir, { recursive: true });
  fakeCore = await startFakeCore(workdir);
  // Provide a test-double loopx CLI shim backed by fakeCore so GoalState reads return real Goal status instead of goal_not_found.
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
  daemon = await startDaemon(
    {
      LOOCHAT_LOOPX_CORE_URL: fakeCore.url,
      LOOCHAT_LOOPX_CMD: `${process.execPath} ${fakeLoopxCli}`,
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

test('full Main Conversation journey: start Goal without toggle, Core failure guard, filter/reload, UI + model dispatch, child ActionSheet approval, Core todos, two-matter isolation', async () => {
  await openUi(page, daemon);
  const sidebar = page.locator('.sidebar');
  await sidebar.getByRole('button', { name: '开始一件事', exact: true }).waitFor({ timeout: 10_000 });

  // 1. Legacy entries intact; old manual <LoopxToggle> is completely retired.
  assert.equal(await sidebar.getByRole('button', { name: '新对话', exact: true }).isVisible(), true);
  assert.equal(await sidebar.getByRole('button', { name: 'LoopX 管家', exact: true }).isVisible(), true);
  assert.equal(await page.locator('.composer-loopx').count(), 0, 'manual LoopxToggle must be removed');

  // 2. Click 「开始一件事」 and verify Core failure shows original error without silent downgrade.
  await sidebar.getByRole('button', { name: '开始一件事', exact: true }).click();
  await page.locator('.topbar-title').filter({ hasText: '开始一件事' }).waitFor({ timeout: 5_000 });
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

  // 3. Create Matter A through real launch/preview -> GoalConfirm -> launch/apply.
  await page.locator('.composer textarea').fill('Matter A 支付风控校验');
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

  // 4. Create Matter B via 「开始一件事」.
  await sidebar.getByRole('button', { name: '开始一件事', exact: true }).click();
  await page.locator('.composer textarea').fill('Matter B 周报指标核对');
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

  // 5. Create legacy ordinary conversation via 「新对话」.
  await sidebar.getByRole('button', { name: '新对话', exact: true }).click();
  await page.locator('.composer textarea').fill('普通会话兼容验证');
  await page.locator('.composer textarea').press('Enter');
  await page.getByText('echo:普通会话兼容验证').waitFor({ timeout: 15_000 });
  assert.equal(await page.locator('.main-dock').count(), 0, 'ordinary thread must NOT mount MainConversationDock');

  // 6. Test 3-way sidebar filter (全部 / 主对话 / 普通) + reload persistence.
  const filterGroup = sidebar.locator('.sidebar-kind-filter');
  await filterGroup.getByRole('button', { name: '主对话', exact: true }).click();
  assert.equal(await sidebar.locator(`[data-thread-id="${threadIdA}"]`).count(), 1);
  assert.equal(await sidebar.locator(`[data-thread-id="${threadIdB}"]`).count(), 1);
  assert.equal(await sidebar.locator('.thread-title', { hasText: '普通会话兼容验证' }).count(), 0);

  // Reload page while filter is on 「主对话」 -> filter and ownership stay stable.
  await page.reload();
  await sidebar.locator(`[data-thread-id="${threadIdA}"]`).waitFor({ timeout: 10_000 });
  assert.equal(await sidebar.locator('.thread-title', { hasText: '普通会话兼容验证' }).count(), 0);

  await filterGroup.getByRole('button', { name: '普通', exact: true }).click();
  await sidebar.locator('.thread-title', { hasText: '普通会话兼容验证' }).waitFor({ timeout: 5_000 });
  assert.equal(await sidebar.locator(`[data-thread-id="${threadIdA}"]`).count(), 0);

  await filterGroup.getByRole('button', { name: '全部', exact: true }).click();
  await sidebar.locator(`[data-thread-id="${threadIdA}"]`).waitFor({ timeout: 5_000 });

  // 7. Inside Matter A, dispatch a child Claude agent with ask permission + "approve install".
  await sidebar.locator(`[data-thread-id="${threadIdA}"] button.thread-item`).click();
  await page.waitForFunction((g) => document.querySelector('.main-dock')?.getAttribute('data-goal-id') === g, goalIdA);

  await page.getByTestId('main-dock-tab-dispatch').click();
  const dispatchTray = page.getByTestId('main-dock-tray-dispatch');
  await dispatchTray.waitFor({ timeout: 5_000 });
  await dispatchTray.getByLabel('目标 Agent').selectOption('claude');
  await dispatchTray.getByLabel('子任务权限').selectOption('ask');
  await dispatchTray.locator('.main-dock-input').fill('approve install');
  await dispatchTray.locator('.main-dock-submit').click();

  const childRowA = dispatchTray.locator('.main-dock-task-row').first();
  await childRowA.waitFor({ timeout: 10_000 });
  const childThreadIdA = await childRowA.getAttribute('data-child-thread-id');
  assert.ok(childThreadIdA, 'expected spawned childThreadIdA');

  // Wait for child's permission request to surface in Matter A's dock (both badge & approval banner/status).
  await page.getByTestId('main-dock-approval-banner').waitFor({ timeout: 15_000 });
  await childRowA.locator('.main-dock-pill.is-waiting').waitFor({ timeout: 10_000 });
  // Assert neither </loochat-loopx> protocol blocks nor goal_not_found errors appear in the visible conversation or Goal overview.
  const bodyText = await page.locator('main.main').innerText();
  assert.ok(!bodyText.includes('</loochat-loopx>'), 'visible conversation must not contain raw </loochat-loopx> protocol tags');
  assert.ok(!bodyText.includes('goal_not_found'), 'visible Goal card must not show goal_not_found when Core status is available');
  await snap('01-desktop-light-matter-a-approval-dispatch');

  // Capture dark-mode screenshot of the same populated Matter A view.
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'dark'));
  await snap('02-desktop-dark-matter-a-approval-dispatch');
  await page.evaluate(() => document.documentElement.removeAttribute('data-theme'));

  // 8. Verify cross-matter isolation: Matter B sees ZERO approvals and ZERO dispatches from Matter A.
  await sidebar.locator(`[data-thread-id="${threadIdB}"] button.thread-item`).click();
  await page.waitForFunction((g) => document.querySelector('.main-dock')?.getAttribute('data-goal-id') === g, goalIdB);
  await page.waitForTimeout(300);
  assert.equal(await page.getByTestId('main-dock-approval-banner').count(), 0, 'Matter A approval must NOT leak to Matter B');
  assert.equal(await page.getByTestId('main-dock-tray-dispatch').locator('.main-dock-task-row').count(), 0, 'Matter A dispatch must NOT leak to Matter B');

  // 9. Return to Matter A, click 「前往审核」 -> arrive on child thread's existing <ActionSheet> -> approve -> return to Matter A!
  await sidebar.locator(`[data-thread-id="${threadIdA}"] button.thread-item`).click();
  await page.getByTestId('main-dock-approval-banner').waitFor({ timeout: 10_000 });
  await page.getByTestId('main-dock-approval-banner').getByRole('button', { name: '前往审核' }).click();

  // Landed on child thread with existing ActionSheet and topbar back chip!
  await page.locator('.action-sheet').waitFor({ timeout: 10_000 });
  await page.getByTestId('back-to-main-conversation').waitFor({ timeout: 5_000 });
  await page.locator('.action-sheet button.primary').click();
  await page.getByText('approved:allow').waitFor({ timeout: 15_000 });

  // Jump back to Matter A and confirm approval prompt cleared & dispatch settled with result!
  await page.getByTestId('back-to-main-conversation').click();
  await page.waitForFunction((g) => document.querySelector('.main-dock')?.getAttribute('data-goal-id') === g, goalIdA);
  await page.waitForFunction(() => document.querySelectorAll('[data-testid="main-dock-approval-banner"]').length === 0, { timeout: 10_000 });
  await page.getByTestId('main-dock-tab-dispatch').click();
  await page.locator(`[data-child-thread-id="${childThreadIdA}"] .main-dock-task-summary`, { hasText: 'approved:allow' }).waitFor({ timeout: 10_000 });

  // 10. Model-driven dispatch from Matter A via real LOOCHAT_MAIN_SOCKET + LOOCHAT_MAIN_TOKEN!
  await page.locator('.composer textarea').fill('model-dispatch claude 模型自派指标巡检 | check latency metrics');
  await page.locator('.composer textarea').press('Enter');
  await page.getByText('dispatched:task_', { exact: false }).waitFor({ timeout: 15_000 });
  const modelDispatchRow = page.getByTestId('main-dock-tray-dispatch').locator('.main-dock-task-row', { hasText: '模型自派指标巡检' });
  await modelDispatchRow.waitFor({ timeout: 10_000 });
  const childThreadIdModel = await modelDispatchRow.getAttribute('data-child-thread-id');
  assert.ok(childThreadIdModel && childThreadIdModel !== childThreadIdA);

  // 11. Persistent Core Goal todos directly under Main Conversation + reload + two-matter isolation!
  await page.getByTestId('main-dock-tab-todos').click();
  const todosTray = page.getByTestId('main-dock-tray-todos');
  await todosTray.waitFor({ timeout: 5_000 });
  await todosTray.getByRole('button', { name: '新建任务' }).click();
  await todosTray.locator('textarea').fill('补齐 Matter A 支付风控单测');
  await todosTray.getByRole('button', { name: '预览创建' }).click();
  await todosTray.getByRole('button', { name: '确认创建' }).click();
  await todosTray.getByRole('button', { name: '确认创建' }).waitFor({ state: 'detached', timeout: 10_000 });
  await todosTray.getByText('补齐 Matter A 支付风控单测').first().waitFor({ timeout: 10_000 });
  await snap('03-desktop-light-matter-a-todos');

  // Switch to Matter B, verify Matter A todo absent, add Matter B todo.
  await sidebar.locator(`[data-thread-id="${threadIdB}"] button.thread-item`).click();
  await page.waitForFunction((g) => document.querySelector('.main-dock')?.getAttribute('data-goal-id') === g, goalIdB);
  await todosTray.waitFor({ timeout: 5_000 });
  await page.waitForTimeout(300);
  assert.equal(await todosTray.getByText('补齐 Matter A 支付风控单测').count(), 0);
  await todosTray.getByRole('button', { name: '新建任务' }).click();
  await todosTray.locator('textarea').fill('整理 Matter B 周报数据源');
  await todosTray.getByRole('button', { name: '预览创建' }).click();
  await todosTray.getByRole('button', { name: '确认创建' }).click();
  await todosTray.getByRole('button', { name: '确认创建' }).waitFor({ state: 'detached', timeout: 10_000 });
  await todosTray.getByText('整理 Matter B 周报数据源').first().waitFor({ timeout: 10_000 });

  // Reload browser and verify both Matter A & Matter B todos reopen with exact ownership!
  await page.reload();
  await sidebar.locator(`[data-thread-id="${threadIdA}"] button.thread-item`).click();
  await page.waitForFunction((g) => document.querySelector('.main-dock')?.getAttribute('data-goal-id') === g, goalIdA);
  await page.getByTestId('main-dock-tab-todos').click();
  await page.getByTestId('main-dock-tray-todos').getByText('补齐 Matter A 支付风控单测').waitFor({ timeout: 10_000 });
  assert.equal(await page.getByTestId('main-dock-tray-todos').getByText('整理 Matter B 周报数据源').count(), 0);

  // Mobile viewport (390x844) visual verification capture.
  if (shotDir) {
    const mobileCtx = await browser.newContext({ viewport: { width: 390, height: 844 } });
    const mobilePage = await mobileCtx.newPage();
    await openUi(mobilePage, daemon);
    await mobilePage.locator('.menu-btn').click();
    await mobilePage.locator(`[data-thread-id="${threadIdA}"] button.thread-item`).waitFor({ timeout: 10_000 });
    await mobilePage.waitForTimeout(400);
    await snap('04-mobile-light-sidebar', mobilePage);
    await mobilePage.locator(`[data-thread-id="${threadIdA}"] button.thread-item`).click();
    await mobilePage.locator('.main-dock').waitFor({ timeout: 10_000 });
    await mobilePage.getByTestId('main-dock-tab-dispatch').click();
    await mobilePage.getByTestId('main-dock-tray-dispatch').waitFor({ timeout: 5_000 });
    await mobilePage.waitForTimeout(250);
    await snap('05-mobile-light-matter-a-dock', mobilePage);
    await mobileCtx.close();
  }

  console.log(
    JSON.stringify({
      e2eEvidence: {
        goalIdA,
        threadIdA,
        childThreadIdA,
        childThreadIdModel,
        goalIdB,
        threadIdB,
      },
    }),
  );
});
