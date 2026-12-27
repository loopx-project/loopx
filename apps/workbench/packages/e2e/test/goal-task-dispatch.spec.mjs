import { test, before, after, beforeEach } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { startDaemon, launchBrowser, openUi } from '../harness.mjs';

// Packaged Web + real daemon against a synthetic, public-safe Core Goal. This exercises
// the actual proxy, typed action calls, session index and task conversation endpoints.
const GOAL = 'dispatch-review';
const now = Date.now();
const iso = minutesAgo => new Date(now - minutesAgo * 60_000).toISOString();
const todo = (id, text, over = {}) => ({
  todo_id: id, text, title: text, status: 'open', done: false, priority: 'P1',
  task_class: 'advancement_task', claimed_by: 'worker-a', archive_state: 'active',
  updated_at: iso(4), ...over,
});
const baseTodos = [
  todo('todo-run-1', '补齐独立任务会话的实时进展条，并核对窄屏换行', { updated_at: iso(1) }),
  todo('todo-run-2', 'Audit preview/apply receipt recovery for stale Goals', { claimed_by: 'worker-b', updated_at: iso(2) }),
  todo('todo-wait', '复核跨主机切换护栏与三语回执', { updated_at: iso(7) }),
  todo('todo-failed', 'Validate quota rejection without hiding the committed Todo', { claimed_by: 'worker-b', updated_at: iso(9) }),
  todo('todo-unstarted', '整理下一轮验收证据', { claimed_by: 'worker-b', updated_at: iso(12) }),
  todo('todo-done', 'Verify Core task receipt readback', {
    status: 'done', done: true, completed_at: iso(5), updated_at: iso(5),
    evidence: 'Todo、session_id、turn_id 均已读回，主机切换负向用例通过。',
  }),
];
const initialSessions = () => [
  { session_id: 'session-run-1', goal_id: GOAL, channel_id: 'task.todo-run-1', agent_id: 'worker-a', status: 'ready', active_turn_id: 'turn-run-1', updated_at: iso(1) },
  { session_id: 'session-run-2', goal_id: GOAL, channel_id: 'task.todo-run-2', agent_id: 'worker-b', status: 'ready', active_turn_id: 'turn-run-2', updated_at: iso(2) },
  { session_id: 'session-wait', goal_id: GOAL, channel_id: 'task.todo-wait', agent_id: 'worker-a', status: 'ready', active_turn_id: null, updated_at: iso(7) },
  { session_id: 'session-failed', goal_id: GOAL, channel_id: 'task.todo-failed', agent_id: 'worker-b', status: 'failed', active_turn_id: null, updated_at: iso(9) },
  { session_id: 'session-done', goal_id: GOAL, channel_id: 'task.todo-done', agent_id: 'worker-a', status: 'ready', active_turn_id: null, updated_at: iso(5) },
];
let sessions = initialSessions();
let dispatched = false;
let daemon, browser, core;

function conversationMessages(sessionId) {
  if (sessionId === 'session-run-1') return [
    { message_id: 'run-m1', role: 'user', text: 'Please audit the dispatch receipt and keep the next draft safe.', created_at: iso(12), turn_id: 'turn-run-0' },
    {
      message_id: 'run-m2', role: 'agent', created_at: iso(10), turn_id: 'turn-run-0',
      text: 'I checked the typed action flow and confirmed the exact receipt fields.\n\n'
        + '- Preview and apply stay on the captured host.\n'
        + '- `task.<todo_id>` reuses one independent conversation.\n'
        + '- Replaying the proposal does not create a second Todo.\n\n'
        + '```json\n{ "outcome": "task_execution_started" }\n```\n\n'
        + 'The remaining recovery states are being checked now.',
    },
    { message_id: 'run-m3', role: 'user', text: 'Also make sure a delayed response does not erase the next draft.', created_at: iso(4), turn_id: 'turn-run-1' },
    {
      message_id: 'run-m4', role: 'agent', created_at: iso(2), turn_id: 'turn-run-1',
      text: 'The delayed-ack regression is covered. I am running the final browser check for `GoalTaskConversation` and the narrow-screen layout.',
    },
  ];
  return [
    { message_id: 'm1', role: 'user', text: 'Please complete this independently and return the evidence.', created_at: iso(8), turn_id: 'turn-initial' },
    { message_id: 'm2', role: 'agent', text: 'I am checking the Core contract and will report the exact result.', created_at: iso(6), turn_id: 'turn-initial' },
  ];
}

function goalPayload(scoped) {
  const items = [...baseTodos, ...(dispatched ? [todo('todo-new', 'Ship the next independent task', { updated_at: iso(0) })] : [])];
  const agent = {
    items, total_count: items.length, open_count: items.filter(item => !item.done).length,
    done_count: items.filter(item => item.done).length,
  };
  const goal = {
    id: GOAL, display_name: 'Core task dispatch review', objective: 'Delegate independent work and follow every returned result.',
    status: 'active_state_agent_todo', activation_state: 'active', registered_agents: ['worker-a', 'worker-b'],
    coordination: { registered_agents: ['worker-a', 'worker-b'] },
  };
  const row = {
    goal_id: GOAL, status: 'active_state_agent_todo', activation_state: 'active',
    goal_channel_projection: { display_name: goal.display_name },
    user_todos: { items: [], total_count: 0, open_count: 0, done_count: 0 }, agent_todos: agent,
  };
  return {
    served_at: new Date().toISOString(), ...(scoped ? { goal_filter: GOAL } : {}),
    run_history: { goals: scoped ? [goal] : [goal] },
    attention_queue: { items: scoped ? [row] : [row] },
  };
}

beforeEach(() => {
  // Each viewport/theme must photograph the same before/after boundary. In
  // particular, no earlier case may leave todo-new or session-new behind.
  dispatched = false;
  sessions = initialSessions();
});

before(async () => {
  core = createServer((req, res) => {
    const url = new URL(req.url, 'http://localhost');
    res.setHeader('Content-Type', 'application/json');
    if (url.pathname === '/status.json') return res.end(JSON.stringify(goalPayload(url.searchParams.has('goal_id'))));
    if (url.pathname === '/api/chat/sessions' && req.method === 'GET') {
      return res.end(JSON.stringify({ ok: true, schema_version: 'loopx_chat_session_list_v1', sessions }));
    }
    const sessionMatch = /^\/api\/chat\/sessions\/([^/]+)(?:\/turns)?$/.exec(url.pathname);
    if (sessionMatch) {
      const sid = decodeURIComponent(sessionMatch[1]);
      const session = sessions.find(row => row.session_id === sid)
        ?? (sid === 'session-new' ? { session_id: sid, goal_id: GOAL, channel_id: 'task.todo-new', agent_id: 'worker-a', status: 'ready', active_turn_id: 'turn-new', updated_at: iso(0) } : null);
      if (!session) { res.statusCode = 404; return res.end(JSON.stringify({ error: 'not found' })); }
      if (req.method === 'POST' && url.pathname.endsWith('/turns')) {
        return res.statusCode = 202, res.end(JSON.stringify({ ok: true, session_id: sid, turn_id: 'turn-follow-up', status: 'queued' }));
      }
      return res.end(JSON.stringify({
        ok: true, schema_version: 'loopx_chat_store_v1', session,
        active_turn: session.active_turn_id ? { turn_id: session.active_turn_id, status: 'running' } : null,
        messages: conversationMessages(sid),
      }));
    }
    if (url.pathname === '/api/actions/preview' && req.method === 'POST') {
      let raw = ''; req.on('data', chunk => { raw += chunk; }); req.on('end', () => {
        const body = JSON.parse(raw || '{}');
        res.statusCode = 201;
        res.end(JSON.stringify({ proposal: {
          proposal_id: 'proposal-dispatch', action_kind: 'todo.create', status: 'previewed', summary: 'Dispatch',
          context: body.context, normalized_parameters: body.normalized_parameters,
          available_transitions: ['apply', 'cancel'], permission_classification: 'durable_write',
        } }));
      });
      return;
    }
    if (url.pathname === '/api/actions/proposal-dispatch/apply' && req.method === 'POST') {
      dispatched = true;
      if (!sessions.some(row => row.session_id === 'session-new')) sessions.push({ session_id: 'session-new', goal_id: GOAL, channel_id: 'task.todo-new', agent_id: 'worker-a', status: 'ready', active_turn_id: 'turn-new', updated_at: iso(0) });
      return res.statusCode = 202, res.end(JSON.stringify({
        proposal: {
          proposal_id: 'proposal-dispatch', action_kind: 'todo.create', status: 'applied', summary: 'Dispatch',
          context: { kind: 'goal', goal_id: GOAL },
          normalized_parameters: { goal_id: GOAL, text: 'Ship the next independent task', agent_id: 'worker-a', start_execution: true },
          receipt: { outcome: 'task_execution_started', resource_ids: { goal_id: GOAL, todo_id: 'todo-new', session_id: 'session-new', turn_id: 'turn-new' } },
        },
        turn: { turn_id: 'turn-new', status: 'queued' },
      }));
    }
    if (url.pathname === '/api/chat/capabilities') return res.end(JSON.stringify({ adapters: [] }));
    res.statusCode = 502;
    res.end(JSON.stringify({ error: 'Synthetic Core has no route for this public-safe fixture' }));
  });
  await new Promise(resolve => core.listen(0, '127.0.0.1', resolve));
  daemon = await startDaemon({
    LOOPX_WORKBENCH_LOOPX_CORE_URL: `http://127.0.0.1:${core.address().port}`,
    LOOPX_WORKBENCH_AGENTS_JSON: JSON.stringify({ agents: [{ id: 'pi', adapter: 'pi', command: ['fake-pi'] }] }),
  });
  browser = await launchBrowser();
});

after(async () => {
  await browser?.close();
  await daemon?.stop();
  if (core) await new Promise(resolve => core.close(resolve));
});

for (const mobile of [false, true]) for (const theme of ['light', 'dark']) {
  const device = mobile ? 'phone' : 'desktop';
  test(`Core task dispatch form, receipt, live strip and conversation (${device}, ${theme})`, async t => {
    const context = await browser.newContext({
      viewport: mobile ? { width: 390, height: 844 } : { width: 1440, height: 900 },
      colorScheme: theme, isMobile: mobile, hasTouch: mobile, locale: 'zh-CN',
    });
    t.after(() => context.close());
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.addInitScript(() => {
      localStorage.setItem('calli.locale', 'zh');
      localStorage.setItem('calli.goalSurface.mode', JSON.stringify({ on: { 'dispatch-review': false } }));
    });
    await openUi(page, daemon);
    await page.goto(`${daemon.base}/#/goals/${GOAL}`);
    page.setDefaultTimeout(10_000);
    const details = page.locator(`[data-goal-detail="${GOAL}"]`);
    await details.waitFor({ timeout: 15_000 });
    await page.locator('.managed-goal-sections').getByRole('button', { name: '任务', exact: true }).click();
    await page.locator('[data-task-id="todo-run-1"]').waitFor();
    assert.equal(await page.locator('[data-task-id="todo-new"]').count(), 0, 'before state has no dispatched todo from an earlier case');


    const shot = async name => {
      if (!process.env.LOOPX_DISPATCH_SHOTS) return;
      const dir = process.env.LOOPX_DISPATCH_SHOTS;
      mkdirSync(dir, { recursive: true });
      await page.screenshot({ path: join(dir, `${name}-${device}-${theme}.png`), animations: 'disabled' });
    };
    await shot('tasks-initial');

    await page.getByRole('button', { name: '新建任务', exact: true }).click();
    const form = page.getByTestId('goal-task-create');
    await form.locator('textarea').fill('Ship the next independent task');
    await form.locator('input[list^="create-agents"]').fill('worker-a');
    await form.getByTestId('goal-task-start-execution').waitFor();
    assert.equal(await form.getByTestId('goal-task-start-execution').isChecked(), true);
    await shot('dispatch-form');

    await form.getByRole('button', { name: '创建并开工', exact: true }).click();
    const receipt = page.getByTestId('goal-task-dispatch-receipt');
    await receipt.waitFor({ timeout: 10_000 });
    await receipt.getByRole('button', { name: '打开任务对话' }).waitFor();
    await shot('dispatch-receipt');
    assert.equal(await form.locator('textarea').count(), 1, 'the form stays ready for another dispatch');

    await page.getByRole('button', { name: '收起表单', exact: true }).click();
    await page.locator('[data-task-id="todo-new"]').waitFor();
    await shot('tasks-after-dispatch');

    await page.locator('.managed-goal-sections').getByRole('button', { name: '概览', exact: true }).click();
    const strip = page.getByTestId('goal-dispatched-agents-strip');
    await strip.waitFor();
    await shot('strip-collapsed');
    await strip.getByRole('button', { name: '展开任务进展' }).click();
    await shot('strip-expanded');

    await strip.locator('[data-todo-id="todo-run-1"]').first().click();
    const dialog = page.getByRole('dialog');
    await dialog.waitFor();
    await dialog.getByText(/delayed-ack regression/).waitFor();
    await dialog.locator('.goal-task-markdown pre code').first().waitFor();
    await dialog.locator('.goal-task-copy').first().waitFor();
    await shot('task-conversation');
    if (device === 'desktop' && theme === 'light') {
      await dialog.locator('.goal-task-dialog-messages').evaluate(box => { box.scrollTop = 0; });
      await shot('task-conversation-markdown');
      await dialog.locator('.goal-task-dialog-messages').evaluate(box => { box.scrollTop = box.scrollHeight; });
    }
    await dialog.getByRole('button', { name: '关闭' }).click();

    if (device === 'desktop' && theme === 'light') {
      await page.route('**/api/chat/sessions?*', route => route.fulfill({
        status: 503, contentType: 'application/json', body: JSON.stringify({ ok: false, error: 'synthetic interruption' }),
      }));
      const stale = strip.locator('.gs-task-stale');
      await stale.waitFor({ timeout: 25_000 });
      await shot('strip-stale');
    }

    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false, 'no page-level horizontal overflow');
    assert.deepEqual(errors, []);
  });
}
