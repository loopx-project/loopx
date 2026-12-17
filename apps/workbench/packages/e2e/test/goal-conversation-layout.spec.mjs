import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { startDaemon, launchBrowser, openUi, api } from '../harness.mjs';

// The packaged web and daemon are real; the Core Goal record and the member transcript are synthetic.
// A conversation opened in the Goal reader is laid out and titled like any conversation.
let daemon, browser, core;
const goal = {
  id: 'release', display_name: 'Verify the release notes', goal_objective: 'Check every section of the release notes.',
  status: 'connected_without_run', activation_state: 'active', coordination: { registered_agents: ['writer'] },
};
// A second Goal whose member has not written anything yet.
const quiet = { ...goal, id: 'quiet', display_name: 'Draft the handoff note', goal_objective: 'Write the handoff note.' };
const counts = items => ({ items, total_count: items.length, open_count: items.length, done_count: 0 });
const attention = item => ({ goal_id: item.id, status: item.status, activation_state: item.activation_state, user_todos: counts([]), agent_todos: counts([]) });
const session = {
  session_id: 'writer-session', goal_id: goal.id, managed_agent_id: 'writer', goal_instance_id: null, channel_id: 'agent.writer',
  session_mode: 'managed_runtime', status: 'idle', agent_id: 'pi', executor_endpoint_id: 'pi', updated_at: '2026-12-16T09:00:00.000Z',
};
const quietSession = { ...session, session_id: 'quiet-session', goal_id: quiet.id };
const sessions = { [goal.id]: [session], [quiet.id]: [quietSession] };
const messages = Array.from({ length: 30 }, (_, index) => ({
  message_id: `m-${index}`, role: index % 2 ? 'agent' : 'user', turn_id: `turn-${index >> 1}`,
  text: index % 2
    ? `Section ${index >> 1} matches the build. The notes list the same steps, so the reviewer only needs the screenshots.`
    : `Please verify section ${index >> 1} of the release notes.`,
  created_at: new Date(Date.UTC(2026, 11, 16, 9, index)).toISOString(),
}));

before(async () => {
  core = createServer(async (req, res) => {
    const url = new URL(req.url, 'http://localhost');
    res.setHeader('Content-Type', 'application/json');
    if (url.pathname === '/status.json') {
      const scoped = url.searchParams.get('goal_id');
      res.end(JSON.stringify({
        served_at: new Date().toISOString(), ...(scoped ? { goal_filter: scoped } : {}),
        run_history: { goals: [goal, quiet] }, attention_queue: { items: [attention(goal), attention(quiet)] },
      }));
    } else if (url.pathname === '/api/chat/sessions') {
      const goalId = url.searchParams.get('goal_id');
      res.end(JSON.stringify({ ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: goalId, managed_agent_id: 'writer',
        goal_instance_id: null, sessions: sessions[goalId] ?? [] }));
    } else if (url.pathname === `/api/chat/sessions/${session.session_id}`) {
      res.end(JSON.stringify({ ok: true, schema_version: 'loopx_chat_store_v1', session, messages }));
    } else if (url.pathname === `/api/chat/sessions/${quietSession.session_id}`) {
      res.end(JSON.stringify({ ok: true, schema_version: 'loopx_chat_store_v1', session: quietSession, messages: [] }));
    } else if (url.pathname.endsWith('/native-turn')) {
      if (req.method === 'GET') {
        res.end(JSON.stringify({ ok: true, session_id: session.session_id, managed_agent_id: session.managed_agent_id,
          registered_agents: [session.managed_agent_id], available: true, turn: null }));
      } else {
        const body = await readBody(req);
        dispatchPosts.push({ kind: 'native-turn', path: url.pathname, body });
        if (failNativePosts > 0) {
          failNativePosts -= 1;
          res.statusCode = 503;
          res.end(JSON.stringify({ ok: false, error: 'synthetic temporary submission failure' }));
        } else {
          res.statusCode = 202;
          res.end(JSON.stringify(dispatchTurn(body)));
        }
      }
    } else if (url.pathname === '/api/chat/todo/dry-run' && req.method === 'POST') {
      const body = await readBody(req);
      dispatchPosts.push({ kind: 'dry-run', path: url.pathname, body });
      res.end(JSON.stringify({ ok: true, dry_run: true, preview_id: 'preview-e2e' }));
    } else if (url.pathname === '/api/chat/todo/apply' && req.method === 'POST') {
      const body = await readBody(req);
      dispatchPosts.push({ kind: 'apply', path: url.pathname, body });
      res.end(JSON.stringify({ ok: true, applied: true, todo: {
        todo_id: 'todo-e2e-1', goal_id: goal.id, text: body.text, status: 'open', role: 'agent', claimed_by: body.claimed_by,
      } }));
    } else if (url.pathname === `/api/chat/sessions/${quietSession.session_id}/turns` && req.method === 'POST') {
      // A typed message is accepted at once and its turn ends without a reply; the transcript stays empty.
      let body = '';
      req.on('data', chunk => { body += chunk; });
      req.on('end', () => {
        sent.push(JSON.parse(body).message);
        res.statusCode = 202;
        res.end(JSON.stringify({ ok: true, turn_id: 'turn-sent',
          events_url: `/api/chat/sessions/${quietSession.session_id}/turns/turn-sent/events` }));
      });
    } else if (url.pathname === `/api/chat/sessions/${quietSession.session_id}/turns/turn-sent/events`) {
      res.setHeader('Content-Type', 'text/event-stream');
      res.end('data: {"kind":"turn.completed"}\n\n');
    } else {
      res.statusCode = 502;
      res.end(JSON.stringify({ error: 'Synthetic Core temporarily unavailable' }));
    }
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

async function layout(page) {
  return page.evaluate(() => {
    const transcript = document.querySelector('.original-transcript');
    const composer = document.querySelector('form.original-composer');
    if (!transcript || !composer) return null;
    const box = transcript.getBoundingClientRect();
    const rows = [...document.querySelectorAll('.original-messages > li')];
    const newest = rows.at(-1)?.getBoundingClientRect();
    const times = rows.map(row => Date.parse(row.querySelector('time').dateTime));
    return {
      rows: rows.length,
      oldestFirst: times.every((time, index) => index === 0 || times[index - 1] <= time),
      atBottom: transcript.scrollHeight - transcript.scrollTop - transcript.clientHeight < 2,
      newestVisible: newest ? newest.bottom <= box.bottom + 1 && newest.top >= box.top - 1 : null,
      overflowY: getComputedStyle(transcript).overflowY,
      transcriptHeight: Math.round(box.height),
      composerGap: Math.round(innerHeight - composer.getBoundingClientRect().bottom),
      pageOverflowX: document.documentElement.scrollWidth > innerWidth,
      columnWidth: Math.round(document.querySelector('.goal-details').getBoundingClientRect().width),
      note: (() => {
        const note = document.querySelector('.original-transcript > .original-empty:last-child');
        if (!note) return null;
        const box = note.getBoundingClientRect();
        return { text: note.textContent, middle: Math.round((box.top + box.bottom) / 2) };
      })(),
      techRowHeight: Math.round(document.querySelector('.original-selection')?.getBoundingClientRect().height ?? 0),
    };
  });
}
const columnWidths = {};
/** What the synthetic Core was asked to send, oldest first. */
const sent = [];
const dispatchPosts = [];
let failNativePosts = 0;
const readBody = req => new Promise(resolve => {
  let body = '';
  req.on('data', chunk => { body += chunk; });
  req.on('end', () => {
    try { resolve(body ? JSON.parse(body) : {}); } catch { resolve({}); }
  });
});
const dispatchTurn = (body, status = 'queued') => ({
  ok: true, session_id: session.session_id, created: true, turn: {
    session_id: session.session_id, turn_id: `turn-dispatched-${dispatchPosts.length}`, status,
    origin: 'native_loopx', loopx_execution: true, client_turn_id: `managed.${body.operation_id}`,
    loopx_request: { actor: { goal_id: goal.id, session_id: session.session_id, agent_id: session.managed_agent_id,
      goal_instance_id: null }, operation: 'native_turn', todo_id: body.todo_id },
  },
});

for (const [device, viewport] of [['desktop', { width: 1280, height: 900 }], ['phone', { width: 390, height: 844 }]]) {
  test(`a member conversation in the Goal reader reads like any conversation (${device})`, async t => {
    const context = await browser.newContext({ viewport });
    t.after(() => context.close());
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await openUi(page, daemon);
    await page.goto(daemon.base + '/#/goals/' + goal.id + '/conversations');
    await page.locator('form.original-composer').waitFor({ timeout: 15_000 });
    await page.locator('.original-messages li').first().waitFor();
    await page.waitForTimeout(500);

    const opened = await layout(page);
    assert.equal(opened.rows, messages.length);
    assert.ok(opened.oldestFirst, 'turns read oldest first');
    assert.ok(opened.atBottom && opened.newestVisible, 'the conversation opens at its newest turn');
    assert.equal(opened.overflowY, 'auto', 'the transcript is its own scroll area');
    assert.ok(opened.transcriptHeight >= 150, `the transcript keeps room to read (${opened.transcriptHeight}px)`);
    assert.ok(opened.composerGap >= 8 && opened.composerGap <= 24, `the composer rests at the bottom (${opened.composerGap}px)`);
    assert.equal(opened.pageOverflowX, false);
    columnWidths[device] = opened.columnWidth;
    // The header keeps to the title and the menu; technical details leave no row above the composer until asked for.
    assert.equal(await page.getByTestId('managed-goal-open-main').count(), 0, 'the Goal conversation is not a header button here');
    assert.equal(await page.getByTestId('managed-goal-steward-switch').count(), 0, 'the steward is not a header button here');
    assert.equal(opened.techRowHeight, 0, 'technical details leave no row above the composer');
    await page.getByTestId('goal-reader-menu').click();
    await page.getByTestId('goal-reader-tech-details').click();
    await page.locator('.original-tech-fold[open]').waitFor({ timeout: 5_000 });
    assert.ok((await layout(page)).techRowHeight > 0, 'the menu opens the technical details');
    await page.locator('.original-tech-fold > summary').click();
    await page.waitForTimeout(150);
    assert.equal((await layout(page)).techRowHeight, 0, 'closing them restores the conversation');
    assert.equal((await layout(page)).composerGap, opened.composerGap);

    // The page names the member and says which Goal it belongs to; the reader does not repeat the member line.
    const heading = await page.evaluate(() => ({
      title: document.querySelector('.topbar-title')?.innerText ?? null,
      place: (document.querySelector('.topbar-title-place .topbar-sub, .topbar-breadcrumb-ws')?.innerText ?? '').trim() || null,
      memberLine: document.querySelector('.managed-goal-page .original-agent-header')?.innerText ?? null,
    }));
    assert.equal(heading.title, 'writer');
    assert.equal(heading.place, goal.display_name);
    assert.equal(heading.memberLine, null, 'the member line is not repeated under the Goal tabs');
    // As under any answer: copy beside the time. A request keeps only its time.
    const footers = await page.evaluate(() => ({
      answers: document.querySelectorAll('.original-messages > li.assistant .row.message-actions button[aria-label="复制回答"]').length,
      requests: document.querySelectorAll('.original-messages > li.user .row.message-actions').length,
      times: document.querySelectorAll('.original-messages > li .message-time').length,
    }));
    assert.equal(footers.answers, messages.filter(message => message.role === 'agent').length, 'every answer can be copied');
    assert.equal(footers.requests, 0);
    assert.equal(footers.times, messages.length, 'every message keeps its time');
    await context.grantPermissions(['clipboard-read', 'clipboard-write']);
    const copy = page.locator('.original-messages > li.assistant .row.message-actions button').first();
    await copy.click();
    await page.locator('.original-messages > li.assistant .row.message-actions button[title="已复制"]').first().waitFor({ timeout: 5_000 });
    assert.equal(await page.evaluate(() => navigator.clipboard.readText()), messages[1].text, 'the answer is what the clipboard holds');
    // Registering another member stays one menu step away.
    await page.getByTestId('goal-reader-menu').click();
    const register = page.getByTestId('goal-reader-register-agent');
    await register.waitFor({ timeout: 5_000 });
    assert.equal((await register.innerText()).trim(), '新增成员');
    await register.click();
    await page.locator('[data-register-agent-form]').waitFor({ timeout: 5_000 });
    assert.equal(await page.getByTestId('goal-reader-register-agent').count(), 0, 'choosing it closes the menu');

    // Reading an older turn scrolls the transcript alone; the composer stays where it is.
    await page.evaluate(() => { document.querySelector('.original-transcript').scrollTop = 0; });
    await page.waitForTimeout(200);
    const reading = await layout(page);
    assert.equal(reading.atBottom, false);
    assert.equal(reading.newestVisible, false);
    assert.equal(reading.composerGap, opened.composerGap);
    assert.deepEqual(errors, []);
  });

  test(`a conversation without messages keeps the page's width (${device})`, async t => {
    const context = await browser.newContext({ viewport });
    t.after(() => context.close());
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await openUi(page, daemon);
    await page.goto(daemon.base + '/#/goals/' + quiet.id + '/conversations');
    await page.locator('form.original-composer').waitFor({ timeout: 15_000 });
    await page.locator('.original-transcript > .original-empty').waitFor({ timeout: 15_000 });
    await page.waitForTimeout(500);

    const empty = await layout(page);
    assert.equal(empty.columnWidth, columnWidths[device], 'the page is as wide as with a long conversation');
    assert.ok(empty.transcriptHeight >= 150, `the transcript keeps room (${empty.transcriptHeight}px)`);
    assert.ok(empty.composerGap >= 8 && empty.composerGap <= 24, `the composer rests at the bottom (${empty.composerGap}px)`);
    assert.equal(empty.pageOverflowX, false);
    assert.equal(empty.techRowHeight, 0);
    // The empty conversation says what it is for and starts the first message; nothing is sent until Send.
    const alreadySent = sent.length;
    const invitation = await page.evaluate(() => ({
      title: document.querySelector('.original-empty h2')?.textContent ?? null,
      hint: document.querySelector('.original-empty p')?.textContent ?? null,
      starters: [...document.querySelectorAll('[data-original-starter]')].map(button => [button.dataset.originalStarter, button.textContent]),
    }));
    assert.equal(invitation.title, '向 writer 发第一条消息');
    assert.equal(invitation.hint, '消息发进它当前的会话；派活会先建一条待办。');
    assert.deepEqual(invitation.starters, [['dispatch', '派一件活'], ['progress', '现在进展怎么样？'], ['acceptance', '对照验收标准核对结果']]);
    await page.locator('[data-original-starter="progress"]').click();
    const words = '现在进展怎么样？';
    await page.waitForFunction(text => document.querySelector('form.original-composer textarea')?.value === text, words, { timeout: 5_000 });
    assert.equal(await page.evaluate(() => document.activeElement?.tagName), 'TEXTAREA', 'the picked question waits in the composer, ready to send');
    await page.locator('[data-original-starter="dispatch"]').click();
    await page.waitForFunction(() => document.querySelector('form.original-composer .original-dispatch-toggle')?.getAttribute('aria-pressed') === 'true', null, { timeout: 5_000 });
    assert.equal(await page.locator('form.original-composer textarea').inputValue(), words, 'and keeps the words already there');
    assert.equal((await layout(page)).columnWidth, columnWidths[device]);
    assert.equal(sent.length, alreadySent, 'a starter sends nothing by itself');
    if (device === 'desktop') {
      // From a keyboard, Enter sends as it does in every conversation.
      await page.locator('form.original-composer .original-dispatch-toggle').click();
      await page.locator('form.original-composer textarea').fill('Enter sends this');
      await page.keyboard.press('Enter');
      await page.waitForFunction(() => document.querySelector('form.original-composer textarea')?.value === '', null, { timeout: 15_000 });
      assert.deepEqual(sent.slice(alreadySent), ['Enter sends this']);
      assert.equal(await page.locator('form.original-composer [role="alert"]').count(), 0);
    }
    // The note sits where the first message will appear, not pinned to the top of the transcript.
    const transcript = await page.locator('.original-transcript').boundingBox();
    assert.ok(empty.note.middle > transcript.y + transcript.height * 0.3 && empty.note.middle < transcript.y + transcript.height * 0.8,
      `the note sits mid-page (${empty.note.middle} in ${Math.round(transcript.y)}–${Math.round(transcript.y + transcript.height)})`);
    assert.deepEqual(errors, []);
  });
}

test('member dispatch creates one Todo and retries only the uncertain native turn', async t => {
  dispatchPosts.length = 0;
  failNativePosts = 1;
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  t.after(() => context.close());
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await openUi(page, daemon);
  await page.goto(daemon.base + '/#/goals/' + goal.id + '/conversations');
  const composer = page.locator('form.original-composer');
  await composer.waitFor({ timeout: 15_000 });
  await composer.locator('.original-dispatch-toggle').click();
  await composer.locator('textarea').fill('E2E: retry an uncertain task turn');
  await composer.locator('button[type="submit"]').click();
  await composer.locator('[role="alert"]').waitFor({ timeout: 15_000 });
  assert.deepEqual(dispatchPosts.map(post => post.kind), ['dry-run', 'apply', 'native-turn']);

  await composer.locator('button[type="submit"]').click();
  await composer.locator('.original-dispatch-receipt').waitFor({ timeout: 15_000 });
  assert.deepEqual(dispatchPosts.map(post => post.kind), ['dry-run', 'apply', 'native-turn', 'native-turn'],
    'the retained Todo and operation are reused instead of creating a second task');
  const [first, second] = dispatchPosts.filter(post => post.kind === 'native-turn');
  assert.equal(first.path, `/api/chat/sessions/${session.session_id}/native-turn`);
  assert.equal(second.path, first.path);
  assert.equal(first.body.todo_id, 'todo-e2e-1');
  assert.equal(second.body.todo_id, first.body.todo_id);
  assert.equal(second.body.operation_id, first.body.operation_id);
  assert.equal(dispatchPosts.find(post => post.kind === 'apply').body.claimed_by, session.managed_agent_id);
  assert.equal(await composer.locator('textarea').inputValue(), '');
  assert.deepEqual(errors, []);
});

async function openBoundThread(page, thread, permission) {
  const binding = {
    goalId: goal.id, goalTitle: goal.display_name, goalAgentId: 'pi', managedAgentId: session.managed_agent_id,
    goalInstanceId: null, workspace: daemon.workdir, permission, basis: 'workbench', source: 'synthetic-e2e',
    nativeHistory: false, canHandoff: false,
  };
  await page.route(/\/api\/threads(?:\/[^/?]+)?(?:\?.*)?$/, async route => {
    if (route.request().method() !== 'GET') return route.continue();
    const response = await route.fetch();
    const payload = await response.json();
    const inject = row => row && row.id === thread.id ? { ...row, loopx: binding } : row;
    const json = Array.isArray(payload) ? payload.map(inject)
      : Array.isArray(payload?.threads) ? { ...payload, threads: payload.threads.map(inject) }
        : inject(payload);
    await route.fulfill({ response, json });
  });
  await openUi(page, daemon);
  await page.goto(`${daemon.base}/#/thread/${thread.id}`);
  await page.getByTestId('composer-plus-btn').waitFor({ timeout: 15_000 });
}

test('the ordinary Goal composer dispatches to the verified member Session', async t => {
  dispatchPosts.length = 0;
  failNativePosts = 0;
  const created = await api(daemon, '/api/threads', { method: 'POST', body: JSON.stringify({
    agent: 'pi', cwd: daemon.workdir, title: 'Ordinary Goal dispatch',
  }) });
  assert.equal(created.status, 201);
  const thread = await created.json();
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  t.after(() => context.close());
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await openBoundThread(page, thread, 'workspace');
  await page.getByTestId('composer-plus-btn').click();
  await page.getByTestId('composer-menu-dispatch').click();
  await page.locator('.composer-box textarea').fill('E2E: dispatch from an ordinary conversation');
  await page.locator('.composer-box .send-btn').click();
  await page.getByTestId('dispatch-receipt-open').waitFor({ timeout: 15_000 });
  assert.deepEqual(dispatchPosts.map(post => post.kind), ['dry-run', 'apply', 'native-turn']);
  const turn = dispatchPosts.find(post => post.kind === 'native-turn');
  assert.equal(turn.path, `/api/chat/sessions/${session.session_id}/native-turn`);
  assert.equal(turn.body.todo_id, 'todo-e2e-1');
  assert.equal(dispatchPosts.find(post => post.kind === 'apply').body.claimed_by, session.managed_agent_id);
  assert.deepEqual(errors, []);
});

test('a read-only Goal binding cannot enable ordinary composer dispatch', async t => {
  dispatchPosts.length = 0;
  const created = await api(daemon, '/api/threads', { method: 'POST', body: JSON.stringify({
    agent: 'pi', cwd: daemon.workdir, title: 'Read-only Goal dispatch',
  }) });
  const thread = await created.json();
  const context = await browser.newContext({ viewport: { width: 390, height: 844 } });
  t.after(() => context.close());
  const page = await context.newPage();
  await openBoundThread(page, thread, 'read_only');
  await page.getByTestId('composer-plus-btn').click();
  const dispatch = page.getByTestId('composer-menu-dispatch');
  await dispatch.waitFor({ timeout: 5_000 });
  assert.equal(await dispatch.isDisabled(), true);
  assert.equal(dispatchPosts.length, 0);
});
