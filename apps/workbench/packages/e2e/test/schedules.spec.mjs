// The scheduled-task page: create a task from the form, run it by hand, and see the run land as
// a thread that says a schedule started it.
import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { startDaemon, openUi, api, launchBrowser } from '../harness.mjs';

let daemon;
let browser;
let page;

before(async () => {
  daemon = await startDaemon();
  browser = await launchBrowser();
  const ctx = await browser.newContext({ viewport: { width: 1400, height: 900 } });
  page = await ctx.newPage();
});

after(async () => {
  await browser?.close();
  await daemon?.stop();
});

async function openSchedules(view) {
  await view.getByTestId('sidebar-more-btn').click();
  await view.getByRole('menuitem', { name: '定时任务', exact: true }).click();
}

async function choosePi(view) {
  await view.locator('.sched-form > .personal-setting-line .context-btn').click();
  await view.getByRole('menuitemradio', { name: 'pi', exact: true }).click();
  await view.getByLabel('工作目录', { exact: true }).fill(daemon.workdir);
}

test('schedules: the page creates a task, runs it now, and the run shows up as a thread', async () => {
  await openUi(page, daemon);
  await openSchedules(page);
  await page.locator('.sched-page').waitFor();
  assert.equal((await page.locator('.topbar-title').innerText()).trim(), '定时任务', 'the top bar names the page');
  assert.equal(await page.locator('.composer').count(), 0, 'the page has no composer under it');
  // Nothing yet: the page says so and offers the way in.
  await page.locator('.sched-empty').waitFor();

  // The form: name, prompt, and the daily preset writing a cron of its own.
  await page.getByRole('button', { name: '新建任务' }).click();
  await page.getByRole('region', { name: '新建任务' }).waitFor();
  const indexBox = await page.locator('.sched-index').boundingBox();
  const detailBox = await page.locator('.sched-detail').boundingBox();
  assert.ok(detailBox.x >= indexBox.x + indexBox.width - 1 && Math.abs(detailBox.y - indexBox.y) < 2, 'desktop task details open beside the list');
  // Older hosts silently discard a run limit. The ordinary creation form must not offer one.
  assert.equal(await page.getByLabel('最多运行次数').count(), 0);
  await page.getByLabel('名称').fill('构建巡检');
  // The fake pi answers "hi there <prompt>", so the run is easy to recognise.
  await choosePi(page);
  await page.getByLabel('提示词').fill(`早上好，看看 {{date}} 的构建`);
  await page.getByRole('button', { name: '每天', exact: true }).click();
  await page.getByRole('menuitemradio', { name: '每天', exact: true }).click();
  await page.getByLabel('运行时间').fill('09:30');
  const creating = page.waitForRequest(r => r.url().endsWith('/api/schedules') && r.method() === 'POST');
  await page.getByRole('button', { name: '创建任务' }).click();
  const body = (await creating).postDataJSON();
  assert.equal(Object.hasOwn(body, 'maxRuns'), false);
  assert.equal(Object.hasOwn(body, 'endAt'), false);
  await page.locator('.sched-card').waitFor();

  const card = page.locator('.sched-card', { hasText: '构建巡检' });
  await card.locator('.sched-freq', { hasText: '每天 09:30' }).waitFor();
  await card.locator('.sched-meta', { hasText: '下次' }).waitFor();

  // Run it by hand from the card's menu.
  await card.locator('.icon-btn').click();
  await page.getByRole('menuitem', { name: '立即运行' }).click();

  // The run lands as a thread, named for the task and its day, marked as started by a schedule.
  await page.getByTestId('sidebar-seg-chat').click();
  const row = page.locator('.thread-row', { hasText: /\d{2}-\d{2} 构建巡检/ });
  await row.waitFor({ timeout: 15_000 });
  await row.click();
  await page.locator('.term-chip', { hasText: '定时' }).waitFor();
  // The prompt went out with the date filled in, and the fake agent answered.
  const today = new Date();
  const date = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${String(today.getDate()).padStart(2, '0')}`;
  await page.locator('.bubble', { hasText: `早上好，看看 ${date} 的构建` }).waitFor();
  await page.getByText('hi there', { exact: false }).waitFor({ timeout: 15_000 });

  // The run history says how it went, and points at the thread.
  await openSchedules(page);
  await card.click();
  await page.locator('.sched-detail').waitFor();
  await page.getByRole('button', { name: '运行记录', exact: true }).click();
  const history = page.locator('.sched-runs li', { hasText: '已完成' });
  await history.waitFor({ timeout: 10_000 });
  await history.getByRole('button', { name: '查看会话' }).click();
  await page.locator('.term-chip', { hasText: '定时' }).waitFor();
});

test('schedules: the switch stops a task without deleting it', async () => {
  await (
    await api(daemon, '/api/schedules', { method: 'POST', body: JSON.stringify({ name: '周报', agent: 'pi', cwd: daemon.workdir, prompt: '写周报', cron: '0 9 * * mon', mode: 'new' }) })
  ).json();
  await page.reload();
  await page.locator('.sidebar-inner').waitFor();
  await openSchedules(page);
  const card = page.locator('.sched-card', { hasText: '周报' });
  await card.locator('.sched-meta', { hasText: '下次' }).waitFor();

  await card.getByRole('switch', { name: '停用这个任务' }).click();
  await page.getByRole('button', { name: '已停用', exact: true }).click();
  await card.locator('.sched-meta', { hasText: '已暂停' }).waitFor();
  await card.getByRole('switch', { name: '启用这个任务' }).click();
  await page.getByRole('button', { name: '已开启或运行中', exact: true }).click();
  await card.locator('.sched-meta', { hasText: '下次' }).waitFor();

  // Deleting asks first, and keeps the threads it made.
  await card.locator('.icon-btn').click();
  await page.getByRole('menuitem', { name: '删除' }).click();
  await page.getByRole('dialog', { name: '删除定时任务' }).waitFor();
  await page.getByRole('button', { name: '删除' }).click();
  // The card goes when the delete comes back; waiting for it is the check.
  await page.locator('.sched-card', { hasText: '周报' }).waitFor({ state: 'detached' });
  await page.locator('.sched-card', { hasText: '构建巡检' }).waitFor();
});

async function startHeldTask(t, maxRuns) {
  const view = await browser.newPage({ viewport: { width: 390, height: 844 } });
  t.after(() => view.close());
  const name = `巡检 · ${maxRuns}`;
  const prompt = `slow check ${maxRuns}`; // The pi fixture holds this turn until cancellation.
  const created = await api(daemon, '/api/schedules', { method: 'POST', body: JSON.stringify({
    name, agent: 'pi', cwd: daemon.workdir, prompt, maxRuns, mode: 'new',
    cron: `0 ${(new Date().getUTCHours() + 2) % 24} * * *`, timezone: 'UTC',
  }) });
  assert.equal(created.status, 201);
  const { id } = await created.json();
  const path = `/api/schedules/${id}`;
  const fired = await api(daemon, path + '/run', { method: 'POST' });
  assert.deepEqual(await fired.json(), { status: 'running' });
  const history = async () => (await api(daemon, path + '/runs')).json();
  const [running] = await history();
  assert.equal(running.status, 'running');
  assert.ok(running.turnId && running.threadId);
  const cancel = () => api(daemon, `/api/threads/${running.threadId}/cancel`, { method: 'POST' });
  t.after(async () => {
    if ((await history()).some(r => r.status === 'running')) await cancel();
    await api(daemon, path, { method: 'DELETE' });
  });
  return { view, name, prompt, path, history, running, cancel };
}

test('schedules: an older host reports exhausted counts without an activity projection', async t => {
  const { view, name } = await startHeldTask(t, 1);
  for (const [title, endAt] of [['旧版到期', '2000-01-01T00:00:00Z'], ['旧版停用', '2099-01-01T00:00:00Z']]) {
    const response = await api(daemon, '/api/schedules', { method: 'POST', body: JSON.stringify({
      name: title, agent: 'pi', cwd: daemon.workdir, prompt: title, mode: 'new', cron: '0 9 * * *', enabled: false, endAt,
    }) });
    assert.equal(response.status, 201);
  }
  await view.route('**/api/schedules', async route => {
    const response = await route.fetch();
    const list = await response.json();
    await route.fulfill({ response, json: list.map(({ reachedLimit, activeRun, ...s }) => s) });
  });
  await openUi(view, daemon);
  await view.goto(daemon.base + '/#/schedules');
  await view.getByRole('button', { name: '已停用', exact: true }).click();
  const card = view.locator('.sched-card', { hasText: name });
  await card.getByText(/已启动 1\/1/).waitFor();
  assert.match(await card.innerText(), /次数已用尽/);
  assert.doesNotMatch(await card.innerText(), /暂停|进行中|运行中/);
  assert.equal(await card.getByRole('switch').isDisabled(), true);
  assert.equal(await card.getByRole('button', { name: '查看会话' }).count(), 0);
  const expired = view.locator('.sched-card', { hasText: '旧版到期' });
  assert.match(await expired.innerText(), /已于.*到期/);
  assert.equal(await expired.getByRole('switch').isDisabled(), true);
  const disabled = view.locator('.sched-card', { hasText: '旧版停用' });
  assert.match(await disabled.innerText(), /截止时间.*已停用/);
  assert.equal(await disabled.getByRole('switch').isEnabled(), true);
});

for (const maxRuns of [1, 2]) {
  test(`schedules: open the active session after a second Run now (limit ${maxRuns})`, async t => {
    const { view, name, prompt, path, history, running, cancel } = await startHeldTask(t, maxRuns);

    await openUi(view, daemon);
    await view.goto(daemon.base + '/#/schedules');
    const card = view.locator('.sched-card', { hasText: name });
    await card.locator('.sched-meta', { hasText: `已启动 1/${maxRuns}` }).waitFor({ timeout: 5000 });
    assert.equal(await card.getByRole('switch').getAttribute('aria-checked'), String(maxRuns > 1));
    await card.locator('.icon-btn').click();
    const response = view.waitForResponse(r => r.url().endsWith(path + '/run'));
    await view.getByRole('menuitem', { name: '立即运行' }).click();
    assert.equal((await (await response).json()).status, 'skipped');
    const runs = await history();
    if (maxRuns === 1) {
      assert.deepEqual(runs, [running]);
      assert.match(await card.innerText(), /最后一轮进行中/);
      assert.match(await card.innerText(), /没有下次运行/);
    } else {
      assert.equal(runs[0].status, 'skipped');
      assert.ok(runs[0].startedAt > running.startedAt);
      assert.deepEqual(runs.slice(1), [running]);
      await card.getByText(/上次 跳过/).waitFor();
      assert.match(await card.innerText(), /运行中/);
      assert.match(await card.innerText(), /下次 .*\d{2}:\d{2}/);
    }
    await card.getByRole('button', { name: '查看会话' }).click();
    await view.locator('.bubble', { hasText: prompt }).waitFor();
    if (maxRuns > 1) {
      await view.goto(daemon.base + '/#/schedules');
      await card.locator('.sched-open').click();
      await view.getByRole('button', { name: '运行记录', exact: true }).click();
      const statuses = view.locator('.sched-run-status');
      await statuses.filter({ hasText: '运行中' }).waitFor();
      assert.equal((await cancel()).status, 200);
      await view.locator('.sched-run-status', { hasText: '已取消' }).waitFor();
      assert.deepEqual(await statuses.allTextContents(), ['跳过', '已取消']);
    }
  });
}

async function boundScheduleEditor(t, name, viewProblem) {
  const post = async (path, body) => {
    const response = await api(daemon, path, { method: 'POST', body: JSON.stringify({ agent: 'pi', cwd: daemon.workdir, ...body }) });
    assert.equal(response.status, 201);
    return response.json();
  };
  const thread = await post('/api/threads', { title: name + ' history' });
  const schedule = await post('/api/schedules', { name, prompt: 'Check status', cron: '0 9 * * *', mode: 'same', threadId: thread.id });
  const editor = await browser.newPage();
  t.after(() => editor.close());
  if (viewProblem) await editor.route('**/api/schedules', async route => {
    const response = await route.fetch();
    const schedules = await response.json();
    await route.fulfill({ response, json: schedules.map(s => s.id === schedule.id ? { ...s, problem: viewProblem } : s) });
  });
  await openUi(editor, daemon);
  await editor.goto(daemon.base + '/#/schedules');
  const card = editor.locator('.sched-open', { hasText: schedule.name });
  await card.waitFor();
  return { editor, card, thread, schedule };
}

test('schedules: renaming while the thread list is pending keeps the binding until explicitly cleared', async (t) => {
  const { editor, card, thread, schedule } = await boundScheduleEditor(t, 'Build check');
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  t.after(() => release());
  // Only hold requests made after the initial workspace has loaded.
  await editor.route('**/api/threads', async route => { await pending; await route.continue(); });
  const listing = editor.waitForRequest('**/api/threads');
  await card.click();
  await listing;
  const save = async () => {
    const saved = editor.waitForResponse(r => r.url().endsWith('/api/schedules/' + schedule.id) && r.request().method() === 'PATCH');
    await editor.getByRole('button', { name: '保存修改', exact: true }).click();
    const response = await saved;
    assert.equal(response.status(), 200);
    const stored = (await (await api(daemon, '/api/schedules')).json()).find(s => s.id === schedule.id);
    return { stored, patch: response.request().postDataJSON() };
  };

  await editor.getByLabel('名称', { exact: true }).fill('Renamed check');
  const renamed = await save();
  assert.equal(renamed.stored.name, 'Renamed check');
  assert.equal(renamed.stored.threadId, thread.id);
  assert.equal(Object.hasOwn(renamed.patch, 'threadId'), false);

  await editor.locator('.sched-open', { hasText: renamed.stored.name }).click();
  await editor.getByRole('button', { name: '解绑', exact: true }).click();
  await editor.getByRole('button', { name: '选择已有会话', exact: true }).click();
  // Resolving the list after Unbind must not put the original thread back.
  release();
  await editor.locator('.pick-list').getByRole('button', { name: thread.title }).waitFor();
  await editor.keyboard.press('Escape');
  const cleared = await save();
  assert.equal(cleared.patch.threadId, null);
  assert.equal(cleared.stored.threadId, null);
});

test('schedules: bound session details distinguish a failed request from an unlisted session', async (t) => {
  const problem = 'cron 表达式无效';
  const { editor, card } = await boundScheduleEditor(t, 'Review build', problem);
  assert.ok(await card.getByText(problem, { exact: true }).isVisible());
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  t.after(() => release());
  await editor.route('**/api/threads', route => route.fulfill({ json: [] }));
  await editor.route('**/api/threads', async route => {
    await pending;
    await route.fulfill({ status: 503, json: { error: 'List unavailable' } });
  }, { times: 1 });

  await card.click();
  const form = editor.locator('.sched-form');
  await form.getByRole('status').filter({ hasText: /^正在加载绑定会话…$/ }).waitFor({ timeout: 8000 });
  assert.equal(await form.getByText(problem, { exact: true }).count(), 0);
  release();
  const failure = form.getByRole('alert').filter({ hasText: '无法读取绑定会话' });
  await failure.waitFor();
  assert.equal(await failure.locator('svg[aria-hidden="true"]').count(), 1);
  await form.getByRole('button', { name: '重试', exact: true }).click();
  await form.getByRole('status').filter({ hasText: /^已绑定会话不在列表中$/ }).waitFor();
  assert.equal(await failure.count(), 0);
  assert.equal(await form.getByText('首次运行时自动新建', { exact: true }).count(), 0);
  assert.ok(await form.getByRole('button', { name: '解绑', exact: true }).isVisible());
});

test('schedules: refreshing binding details keeps the last title and offers a retry after failure', async (t) => {
  const { editor, card, thread } = await boundScheduleEditor(t, 'Recheck build');
  const form = editor.locator('.sched-form');
  await card.click();
  await form.getByText(thread.title, { exact: true }).waitFor();

  await editor.route('**/api/threads', route => route.fulfill({ status: 503, json: { error: 'List unavailable' } }), { times: 1 });
  const refresh = editor.waitForResponse(response => response.url().endsWith('/api/threads') && response.status() === 503);
  await form.getByRole('radio', { name: '每次新会话' }).click();
  await form.getByRole('radio', { name: '固定会话继续' }).click();
  await refresh;
  const failure = form.getByRole('alert').filter({ hasText: '刷新失败，显示上次会话信息' });
  await failure.waitFor({ timeout: 8000 });
  assert.equal(await failure.locator('svg[aria-hidden="true"]').count(), 1);
  assert.ok(await form.getByText(thread.title, { exact: true }).isVisible());

  const title = 'Latest build notes';
  const updated = await api(daemon, '/api/threads/' + thread.id, { method: 'PATCH', body: JSON.stringify({ title }) });
  assert.equal(updated.status, 200);
  await form.getByRole('button', { name: '重试', exact: true }).click();
  await form.getByText(title, { exact: true }).waitFor();
  assert.equal(await failure.count(), 0);
  assert.equal(await form.getByText(thread.title, { exact: true }).count(), 0);
});

test('schedules: filter recent runs beyond the first eight and open the matching session', async t => {
  const view = await browser.newPage({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
  t.after(() => view.close());
  const thread = await (await api(daemon, '/api/threads', { method: 'POST', body: JSON.stringify({
    title: 'Earlier review', agent: 'pi', cwd: daemon.workdir,
  }) })).json();
  const runs = Array.from({ length: 12 }, (_, i) => ({
    id: 'run-' + i, scheduleId: 'review', status: i === 11 ? 'error' : i >= 9 ? 'skipped' : 'done',
    startedAt: new Date(Date.UTC(2026, 10, 20 - i, 9)).toISOString(), finishedAt: null,
    threadId: i === 11 ? thread.id : null, turnId: i === 10 ? 'cancelled-turn' : null,
    message: i === 11 ? 'Missing design brief' : null,
  }));
  const schedule = { id: 'review', name: 'Daily review', agent: 'pi', cwd: daemon.workdir, prompt: 'Review',
    cron: '0 9 * * *', mode: 'new', enabled: false, lastRun: runs[0], activeRun: null, description: 'Daily' };
  let reads = 0;
  await view.route('**/api/schedules', route => route.fulfill({ json: [schedule] }));
  await view.route('**/api/schedules/review/runs', route => {
    reads++;
    return route.fulfill({ json: runs });
  });
  await openUi(view, daemon);
  await view.goto(daemon.base + '/#/schedules');
  await view.getByRole('button', { name: '已停用', exact: true }).click();
  await view.locator('.sched-open').click();
  await view.getByRole('button', { name: '运行记录', exact: true }).click();
  const rows = view.locator('.sched-runs li');
  await rows.first().waitFor();
  assert.equal(await rows.count(), 12);
  const filter = view.locator('.sched-run-filter select');
  for (const [value, label] of [['skipped', '跳过'], ['cancelled', '已取消']]) {
    await filter.selectOption(value);
    assert.deepEqual(await rows.locator('.sched-run-status').allTextContents(), [label]);
  }
  await filter.selectOption('all');
  assert.equal(await rows.count(), 12);
  await filter.selectOption('error');
  assert.equal(await rows.count(), 1);
  assert.match(await rows.innerText(), /Missing design brief/);
  assert.equal(reads, 1);
  await rows.getByRole('button', { name: '查看会话' }).click();
  await view.locator('.composer').waitFor();
  await view.locator(`.thread-row.active[data-thread-id="${thread.id}"]`).waitFor({ state: 'attached' });
});
