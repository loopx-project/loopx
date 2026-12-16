import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { startDaemon, launchBrowser, openUi } from '../harness.mjs';

// The packaged web and daemon are real; the Core Goal record and the member transcript are synthetic.
// A conversation opened in the Goal reader is laid out and titled like any conversation.
let daemon, browser, core;
const goal = {
  id: 'release', display_name: 'Verify the release notes', goal_objective: 'Check every section of the release notes.',
  status: 'connected_without_run', activation_state: 'active', coordination: { registered_agents: ['writer'] },
};
const counts = items => ({ items, total_count: items.length, open_count: items.length, done_count: 0 });
const attention = { goal_id: goal.id, status: goal.status, activation_state: goal.activation_state, user_todos: counts([]), agent_todos: counts([]) };
const session = {
  session_id: 'writer-session', goal_id: goal.id, managed_agent_id: 'writer', goal_instance_id: null, channel_id: 'agent.writer',
  session_mode: 'managed_runtime', status: 'idle', agent_id: 'pi', executor_endpoint_id: 'pi', updated_at: '2026-12-16T09:00:00.000Z',
};
const messages = Array.from({ length: 30 }, (_, index) => ({
  message_id: `m-${index}`, role: index % 2 ? 'agent' : 'user', turn_id: `turn-${index >> 1}`,
  text: index % 2
    ? `Section ${index >> 1} matches the build. The notes list the same steps, so the reviewer only needs the screenshots.`
    : `Please verify section ${index >> 1} of the release notes.`,
  created_at: new Date(Date.UTC(2026, 11, 16, 9, index)).toISOString(),
}));

before(async () => {
  core = createServer((req, res) => {
    const url = new URL(req.url, 'http://localhost');
    res.setHeader('Content-Type', 'application/json');
    if (url.pathname === '/status.json') {
      const scoped = url.searchParams.get('goal_id');
      res.end(JSON.stringify({
        served_at: new Date().toISOString(), ...(scoped ? { goal_filter: scoped } : {}),
        run_history: { goals: [goal] }, attention_queue: { items: [attention] },
      }));
    } else if (url.pathname === '/api/chat/sessions') {
      res.end(JSON.stringify({ ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: goal.id, managed_agent_id: 'writer',
        goal_instance_id: null, sessions: [session] }));
    } else if (url.pathname === `/api/chat/sessions/${session.session_id}`) {
      res.end(JSON.stringify({ ok: true, schema_version: 'loopx_chat_store_v1', session, messages }));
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
    if (!rows.length) return null;
    const newest = rows.at(-1).getBoundingClientRect();
    const times = rows.map(row => Date.parse(row.querySelector('time').dateTime));
    return {
      rows: rows.length,
      oldestFirst: times.every((time, index) => index === 0 || times[index - 1] <= time),
      atBottom: transcript.scrollHeight - transcript.scrollTop - transcript.clientHeight < 2,
      newestVisible: newest.bottom <= box.bottom + 1 && newest.top >= box.top - 1,
      overflowY: getComputedStyle(transcript).overflowY,
      transcriptHeight: Math.round(box.height),
      composerGap: Math.round(innerHeight - composer.getBoundingClientRect().bottom),
      pageOverflowX: document.documentElement.scrollWidth > innerWidth,
    };
  });
}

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

    // The page names the member and says which Goal it belongs to; the reader does not repeat the member line.
    const heading = await page.evaluate(() => ({
      title: document.querySelector('.topbar-title')?.innerText ?? null,
      place: (document.querySelector('.topbar-title-place .topbar-sub, .topbar-breadcrumb-ws')?.innerText ?? '').trim() || null,
      memberLine: document.querySelector('.managed-goal-page .original-agent-header')?.innerText ?? null,
    }));
    assert.equal(heading.title, 'writer');
    assert.equal(heading.place, goal.display_name);
    assert.equal(heading.memberLine, null, 'the member line is not repeated under the Goal tabs');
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
}
