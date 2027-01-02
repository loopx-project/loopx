// New threads straight from a sidebar group: a project's "+" pre-fills the directory, a
// section's "+" files the new thread into that section right away.
import { test, before, after, beforeEach, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import { startDaemon, openUi, api, launchBrowser, startNewThread } from '../harness.mjs';

let daemon;
let browser;
let page;
let context;

before(async () => {
  daemon = await startDaemon();
  browser = await launchBrowser();
});

beforeEach(async () => {
  context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  page = await context.newPage();
});

afterEach(async () => {
  await context?.close();
});

after(async () => {
  await browser?.close();
  await daemon?.stop();
});

async function showProjectView() {
  const list = page.locator('.sidebar');
  await list.getByTestId('sidebar-seg-chat').click();
  const order = list.getByTestId('sidebar-order-btn');
  if (await order.getAttribute('aria-pressed') === 'true') await order.click();
  assert.equal(await order.getAttribute('aria-pressed'), 'false', 'the grouped project/section view is selected');
}

async function makeThread(title, text = title) {
  const response = await api(daemon, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'pi', cwd: daemon.workdir, title }) });
  assert.equal(response.status, 201);
  const thread = await response.json();
  const turn = await api(daemon, `/api/threads/${thread.id}/turns`, { method: 'POST', body: JSON.stringify({ text }) });
  assert.ok(turn.ok, 'fixture turn is accepted');
  for (let i = 0; i < 100; i++) {
    const current = await (await api(daemon, `/api/threads/${thread.id}`)).json();
    if (current.status !== 'running') return current;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  assert.fail(`fixture ${title} did not finish`);
}

async function pickPi() {
  await page.locator('.composer .context-btn').first().click();
  await page.getByRole('menuitemradio', { name: /^pi/ }).click();
}

async function sendMessage(text) {
  await page.locator('.composer textarea').click();
  await page.keyboard.type(text);
  await page.keyboard.press('Enter');
}

test("the project group's + starts a thread with that directory pre-filled", async () => {
  // A group only exists once a thread runs there; make one over the API.
  await api(daemon, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'pi', cwd: daemon.workdir }) });
  await openUi(page, daemon);
  await showProjectView();
  await pickPi();
  const groupName = page.locator(`.group-name[title="${daemon.workdir}"]`);
  const group = page.locator('.thread-group', { has: groupName });
  const name = (await groupName.innerText()).trim();
  await group.locator('.group-add').hover();
  await group.locator('.group-add').click();
  // The draft composer names the directory the thread will run in.
  await page.getByText('我们应该在', { exact: false }).waitFor();
  const header = await page.locator('.composer .context-btn').nth(1).innerText();
  assert.ok(header.includes(name), `expected ${name} in ${header}`);

  await sendMessage('hello');
  await page.getByText('hi there hello').waitFor({ timeout: 15_000 });
  // The thread is listed under its project.
  await group.locator('.thread-title', { hasText: 'hello' }).waitFor();
  const threads = await (await api(daemon, '/api/threads')).json();
  assert.equal(threads.find((thread) => thread.title === 'hello').cwd, daemon.workdir);

  // Quiet ordinary rows omit duplicate Agent chrome; identity stays in the current thread's location reader.
  const row = page.locator('.thread-row', { hasText: 'hello' });
  assert.equal(await row.locator('.agent-tag').count(), 0);
  await page.locator('.topbar-title-pill .topbar-title-btn').click();
  assert.equal(await page.locator('.place-panel .place-row', { has: page.locator('.place-value', { hasText: /^pi$/ }) }).count(), 1);
  await page.keyboard.press('Escape');
});

test("the section group's + files the new thread into the section", async () => {
  const section = await (await api(daemon, '/api/sections', { method: 'POST', body: JSON.stringify({ name: '支付重构' }) })).json();
  await openUi(page, daemon);
  await showProjectView();
  await pickPi();

  const group = page.locator('.thread-group', { has: page.locator('.group-name', { hasText: '支付重构' }) });
  await group.locator('.group-add').click();
  // The draft says where the thread will be filed, and can be undone with a click.
  await page.locator('.context-chip').waitFor();
  assert.match(await page.locator('.context-chip').innerText(), /支付重构/);

  await sendMessage('a section thread');
  await page.getByText('hi there a section thread').waitFor({ timeout: 15_000 });

  // The thread now lives under the section, not under the project.
  const filed = page.locator('.thread-group', { hasText: '支付重构' }).locator('.thread-title', { hasText: 'a section thread' });
  await filed.waitFor({ timeout: 10_000 });
  const threads = await (await api(daemon, '/api/threads')).json();
  assert.equal(threads.find((t) => t.title === 'a section thread').sectionId, section.id);
});

test('the bell hint stays readable across the gap without changing the sort order', async () => {
  await openUi(page, daemon);
  await showProjectView();
  const bell = page.getByTestId('sidebar-order-btn');
  const tip = page.getByTestId('wb-icon-tooltip');
  const title = await bell.getAttribute('title');
  assert.ok(title);
  for (const dismiss of ['leave', 'Escape', 'outside click']) {
    await page.mouse.move(600, 400);
    await bell.hover();
    await tip.waitFor({ state: 'visible', timeout: 3000 });
    const box = await tip.boundingBox();
    assert.ok(box);
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2, { steps: 24 });
    assert.equal(await tip.isVisible(), true, 'crossing the gap keeps the same hint open');
    assert.equal(await tip.evaluate(el => el.matches(':hover')), true);
    assert.equal(await tip.textContent(), title);
    assert.equal(await bell.getAttribute('title'), null);
    if (dismiss === 'leave') await page.mouse.move(600, 400);
    else if (dismiss === 'Escape') await page.keyboard.press('Escape');
    else await page.mouse.click(600, 400);
    await tip.waitFor({ state: 'detached' });
    assert.equal(await bell.getAttribute('title'), title);
    assert.equal(await bell.getAttribute('aria-pressed'), 'false');
  }
});

test('search sits behind a button, and Escape puts it away', async () => {
  await makeThread('search section fixture');
  await makeThread('search control fixture');
  await openUi(page, daemon);
  await page.locator('.sidebar').getByTestId('sidebar-seg-chat').click();
  const list = page.locator('.sidebar');
  assert.equal(await list.getByLabel('搜索对话').evaluate((el) => el.tagName), 'BUTTON');
  await list.getByRole('button', { name: '搜索对话' }).click();
  // The field takes the focus, so typing can start at once.
  await page.keyboard.type('search section');
  await list.locator('.thread-title', { hasText: 'search section fixture' }).waitFor();
  assert.equal(await list.locator('.thread-title', { hasText: 'search control fixture' }).count(), 0, 'only matches are listed');

  await page.keyboard.press('Escape');
  await list.locator('.thread-title', { hasText: 'search control fixture' }).waitFor();
  assert.equal(await list.locator('.sidebar-search').count(), 0, 'Escape closes and clears search');
  assert.equal(await list.locator('.brand').isVisible(), true, 'the name is back where the field was');
});

test('the settings button holds what is not an everyday thing, and signing out asks first', async () => {
  await openUi(page, daemon);
  const list = page.locator('.sidebar');
  for (const id of ['sidebar-seg-chat', 'sidebar-seg-loop', 'sidebar-seg-steward']) {
    assert.equal(await list.getByTestId(id).isVisible(), true, id);
  }
  for (const name of ['新建loop', '搜索对话', '配置']) {
    assert.equal(await list.getByRole('button', { name, exact: true }).isVisible(), true, name);
  }
  assert.equal(await list.getByRole('button', { name: '已归档', exact: true }).count(), 0);

  const gear = list.getByRole('button', { name: '配置', exact: true });
  await gear.click();
  for (const name of ['外观', '已归档', '退出']) {
    await page.locator('.settings-nav').getByRole('button', { name, exact: true }).waitFor({ timeout: 5_000 });
  }
  assert.equal(await page.locator('.settings-page').count(), 1, 'settings occupies the main page');
  assert.equal(await page.getByRole('dialog').count(), 0);

  await page.locator('.settings-nav').getByRole('button', { name: '退出', exact: true }).click();
  await page.getByText('退出登录？').waitFor({ timeout: 5_000 });
  await page.getByRole('button', { name: '取消' }).click();
  await page.getByText('退出登录？').waitFor({ state: 'detached', timeout: 5_000 });
  assert.equal(await list.isVisible(), false, 'settings keeps the conversation sidebar out of view');
  await page.locator('.settings-topbar').getByRole('button', { name: '返回', exact: true }).click();
  assert.equal(await list.locator('.brand').isVisible(), true, 'return restores the signed-in workspace');
});

test('an open thread names its agent and directory in the top bar, not on the composer', async () => {
  await makeThread('topbar fixture');
  await openUi(page, daemon);
  await page.locator('.sidebar').getByTestId('sidebar-seg-chat').click();
  await page.locator('.sidebar .thread-title', { hasText: 'topbar fixture' }).click();
  await page.getByText('hi there topbar fixture').waitFor({ timeout: 15_000 });
  await page.locator('.topbar-title-pill .topbar-title-btn').click();
  assert.match(await page.locator('.place-panel').innerText(), /pi/);
  await page.keyboard.press('Escape');
  assert.equal(await page.locator('.composer-context').count(), 0, 'the strip is only for choosing, before the thread exists');

  await startNewThread(page);
  await page.locator('.composer-context .context-btn').first().waitFor();
});

test('project and activity rows stay compact; search adds the latest ask; trouble is said in words', async () => {
  const ordinary = await makeThread('一行标题', 'hello rows');
  const broken = await makeThread('会出错的对话', 'please fail');
  assert.equal(broken.status, 'error', 'the error fixture reaches its terminal state');
  await openUi(page, daemon);
  await showProjectView();

  const rowOf = (thread) => page.locator(`.thread-row[data-thread-id="${thread.id}"]`);
  await rowOf(ordinary).waitFor();
  assert.equal(await rowOf(ordinary).locator('.thread-preview').count(), 0, 'no second line in the project view');
  assert.equal(await rowOf(broken).locator('.thread-status-tag.is-error').innerText(), '出错了');
  assert.equal(await rowOf(broken).locator('.thread-preview').count(), 0);

  // Activity rows are compact too; the latest ask is available on search.
  const order = page.getByTestId('sidebar-order-btn');
  await order.click();
  assert.equal(await order.getAttribute('aria-pressed'), 'true');
  assert.equal(await rowOf(ordinary).locator('.thread-preview').count(), 0);
  await page.locator('.sidebar').getByRole('button', { name: '搜索对话' }).click();
  await page.locator('.sidebar-search').fill('hello rows');
  const hit = page.locator('.search-hit', { has: page.locator('.thread-title', { hasText: '一行标题' }) }).filter({ has: page.locator('.search-hit-who', { hasText: /^我：$/ }) });
  await hit.waitFor();
  const originalWords = await hit.locator('.search-hit-text').evaluate(node => {
    const copy = node.cloneNode(true);
    copy.querySelector('.search-hit-who').remove();
    return copy.textContent.trim();
  });
  assert.equal(originalWords, 'hello rows', 'the original user words are available in full-text search');
  assert.equal(await rowOf(broken).count(), 0, 'search filters out unrelated errors');
  await page.keyboard.press('Escape');
  await rowOf(broken).waitFor();
  assert.equal(await page.locator('.sidebar-search').count(), 0);
  assert.equal(await rowOf(broken).locator('.thread-status-tag.is-error').innerText(), '出错了');
  assert.equal(await rowOf(ordinary).locator('.thread-preview').count(), 0, 'closing search restores compact activity rows');
});

test("her conversation is reached through her, not listed again among the threads", { skip: "The legacy assistant page is not shipped in LoopX Workbench." }, async () => {
  await api(daemon, '/api/personal/settings', { method: 'PUT', body: JSON.stringify({ agent: 'pi', directory: daemon.workdir }) });
  await (await api(daemon, '/api/personal/say', { method: 'POST', body: JSON.stringify({ text: 'hello' }) })).json();
  // Told apart by the hub's answer: another thread with her name is still an ordinary thread.
  await api(daemon, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'pi', cwd: daemon.workdir, title: '助手' }) });
  await openUi(page, daemon);
  const sidebar = page.locator('.sidebar');
  await sidebar.locator('.thread-title', { hasText: '助手' }).first().waitFor({ timeout: 10_000 });
  assert.equal(await sidebar.locator('.thread-title', { hasText: '助手' }).count(), 1, 'only the ordinary namesake is listed');

  await sidebar.locator('.side-link', { hasText: '助手' }).click();
  // Her home is the conversation itself now: the entry lands in it directly.
  await page.getByText('收到「hello」', { exact: false }).waitFor({ timeout: 15_000 });
  assert.equal(await page.locator('.chat-composer textarea').getAttribute('placeholder'), '跟助手说…');
  assert.equal(await sidebar.locator('.side-link.active', { hasText: '助手' }).count(), 1, 'her row stands for her conversation too');
});

test('returning to project view expands collapsed project/branch and scrolls to the currently viewed thread', async () => {
  const { mkdirSync } = await import('node:fs');
  const { join } = await import('node:path');
  const topDir = join(daemon.workdir, 'proj-top');
  const lowerDir = join(daemon.workdir, 'proj-target');
  mkdirSync(topDir, { recursive: true });
  mkdirSync(lowerDir, { recursive: true });

  // Create target parent + grouped forked child in lowerDir first (older), then enough threads in topDir so lowerDir sits below the fold.
  const lead = await (await api(daemon, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'pi', cwd: lowerDir, title: '主线目标会话' }) })).json();
  const child = await (await api(daemon, `/api/threads/${lead.id}/fork`, {
    method: 'POST',
    body: JSON.stringify({ grouped: true, lightweight: true, forkKind: 'handoff', forkTag: '子分支接力', firstMessage: '子分支第一句' }),
  })).json();
  for (let i = 0; i < 18; i++) {
    await api(daemon, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'pi', cwd: topDir, title: `顶部占位会话 ${i}` }) });
  }

  // Use a compact height so .sidebar-scroll genuinely overflows.
  await page.setViewportSize({ width: 1280, height: 640 });
  await openUi(page, daemon);
  await showProjectView();
  const sidebar = page.locator('.sidebar');
  const targetGroup = sidebar.locator('.thread-group', { has: page.locator('.group-name', { hasText: 'proj-target' }) });
  await targetGroup.waitFor({ timeout: 10_000 });

  // Collapse the target project folder in project view, then switch to bell (activity) view and select the grouped forked child.
  await targetGroup.locator('.group-head').click();
  assert.equal(await targetGroup.locator('.group-head').getAttribute('aria-expanded'), 'false');

  const bell = sidebar.getByTestId('sidebar-order-btn');
  await bell.click();
  assert.equal(await bell.getAttribute('aria-pressed'), 'true');
  const childToggle = sidebar.locator('.handover-group', { hasText: '主线目标会话' }).locator('.handover-toggle');
  if (await childToggle.getAttribute('aria-expanded') === 'false') await childToggle.click();
  const childInActivity = sidebar.locator(`.handover-member[data-thread-id="${child.id}"]`);
  await childInActivity.waitFor({ timeout: 10_000 });
  await childInActivity.click();

  // Manually fold the branch drawer too, scroll sidebar back to top, then turn the bell OFF.
  await childToggle.click();
  assert.equal(await childToggle.getAttribute('aria-expanded'), 'false');
  await sidebar.locator('.sidebar-scroll').evaluate((el) => { el.scrollTop = 0; });
  await bell.click();
  assert.equal(await bell.getAttribute('aria-pressed'), 'false');

  // Both the collapsed project folder and the manually folded branch drawer auto-expand, and the active branch is scrolled into view.
  assert.equal(await targetGroup.locator('.group-head').getAttribute('aria-expanded'), 'true');
  const revealed = sidebar.locator(`.handover-member.active[data-thread-id="${child.id}"]`);
  await revealed.waitFor({ state: 'visible', timeout: 10_000 });
  const pos = await page.evaluate((id) => {
    const scroller = document.querySelector('.sidebar-scroll');
    const el = scroller?.querySelector(`[data-thread-id="${id}"]`);
    if (!scroller || !el) return null;
    const s = scroller.getBoundingClientRect();
    const r = el.getBoundingClientRect();
    return { scrollTop: scroller.scrollTop, sTop: s.top, sBottom: s.bottom, rTop: r.top, rBottom: r.bottom };
  }, child.id);
  assert.ok(pos, 'revealed thread element must be mounted inside .sidebar-scroll');
  assert.ok(pos.scrollTop > 0, `expected sidebar to scroll down, got scrollTop=${pos.scrollTop}`);
  assert.ok(pos.rTop >= pos.sTop - 1 && pos.rBottom <= pos.sBottom + 1, `expected active branch in viewport, got ${JSON.stringify(pos)}`);
});
