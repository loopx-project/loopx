// Built React + disposable daemon + Chromium. Only Core/Steward read projections are synthetic.
// Capture-only permits before/after evidence without requiring the future design on the baseline.
import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { startDaemon, launchBrowser, openUi, api } from '../harness.mjs';

const captureOnly = process.env.STEWARD_DESIGN_CAPTURE_ONLY === '1';
const shots = process.env.E2E_SHOT_DIR;
const now = '2026-06-15T09:00:00.000Z';
const health = { coreGoals: { status: 'ok' }, workbenchThreads: { status: 'ok' }, localSessions: { status: 'stale', reason: 'synthetic older observation' } };
const title = (i) => `${String(i + 1).padStart(2, '0')} · ${i % 2 ? 'Verify recovery and preserve independently reviewable evidence across interrupted sessions' : '核对长程任务中断恢复与证据读回，保留尚未验证的边界，不把暂时完成误判为验收通过'}`;
const json = (route, body, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
let daemon, browser, thread;
before(async () => {
  daemon = await startDaemon({ FAKE_PI_VISIBLE_ECHO: '1', ...(process.env.STEWARD_DESIGN_WEB_DIR ? { LOOPX_WORKBENCH_WEB_DIR: process.env.STEWARD_DESIGN_WEB_DIR } : {}) });
  browser = await launchBrowser();
  const made = await api(daemon, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'pi', cwd: daemon.workdir, title: 'Recovery evidence · 合成 loop' }) });
  assert.equal(made.status, 201);
  thread = await made.json();
  const turn = await api(daemon, `/api/threads/${thread.id}/turns`, { method: 'POST', body: JSON.stringify({ text: 'Read the recovery evidence before continuing.' }) });
  assert.equal(turn.status, 202);
});
after(async () => { await browser?.close(); await daemon?.stop(); });

function fixtures() {
  const items = Array.from({ length: 45 }, (_, i) => {
    const tier = ['goal', 'supervised', 'observed'][i % 3];
    return { id: `ledger-${i}`, kind: tier === 'goal' ? 'core_goal' : tier === 'supervised' ? 'workbench_thread' : 'local_session', governanceTier: tier,
      phase: ['running', 'needs_user', 'blocked', 'idle_open', 'done_recent'][i % 5], title: title(i), agent: 'pi', cwd: 'demo/recovery', updatedAt: now,
      goalId: tier === 'goal' ? 'goal-demo' : null, goalTitle: tier === 'goal' ? 'Recovery evidence' : null,
      taskId: tier === 'supervised' ? `task-${i}` : null, summary: 'Synthetic observation; acceptance is still outstanding.', chainIds: [],
      jumpTarget: tier === 'observed' ? { kind: 'local_session', agent: 'pi', sessionId: `session-${i}`, cwd: 'demo/recovery' } : { kind: 'thread', threadId: thread.id } };
  });
  const proposal = (id, status, extra = {}) => ({ id, kind: 'core_action_proposal', proposalId: id, actionKind: 'todo.create', summary: title(id.length), status,
    goalId: 'goal-demo', contextKind: 'manager', sourceSessionId: 'design-session', parameters: { text: 'Review recovery evidence before continuing', role: 'agent' },
    evidence: ['Synthetic test observation: recovery has not been independently accepted.'], availableTransitions: ['regenerate', 'defer'], permissionClassification: 'owner',
    riskLevel: 'low', requiresConfirmation: true, stale: false, gate: null, error: null, regeneratedFrom: null, createdAt: now, updatedAt: now, ...extra });
  const card = {
    id: 'original-question',
    kind: 'free_text_question',
    threadId: thread.id,
    threadTitle: title(0),
    turnId: 'synthetic-turn',
    question:
      '已执行 `loopx-context tools read --readonly --cwd /data00/workspaces/demo-recovery/apps/workbench` 检查日志。\n原文提问：恢复证据尚未齐全，你希望先核对失败记录，还是保持等待？ Which evidence should be reviewed first?',
    options: ['核对失败记录', '保持等待'],
    verbatimVerified: true,
    detectedAt: now,
  };
  const threadInputCard = {
    id: 'thread-input-demo',
    kind: 'thread_input',
    inputId: 'input-demo',
    threadId: thread.id,
    threadTitle: '回填脚本 · /data00/workspaces/demo-recovery',
    inputKind: 'question',
    title: '目标环境选择',
    questions: [
      {
        id: 'env',
        question: '请确认执行环境（已检查 /data00/workspaces/demo-recovery --readonly）？',
        options: [{ value: 'staging', label: 'Staging' }],
        freeText: true,
      },
    ],
  };
  const grantFor = (id) => ({
    taskId: id,
    threadId: thread.id,
    scopeCwd: '/data00/workspaces/demo-recovery/apps/workbench',
    scopeRevision: 'head',
    actions: ['retry', 'continue', 'review', 'rework'],
    grantedAt: now,
    revokedAt: null,
    revokedReason: null,
    updatedAt: now,
  });
  const row = (i, withGrant = true) => ({
    id: `work-${i}`,
    kind: 'task',
    taskId: `work-${i}`,
    threadId: thread.id,
    title: title(i),
    agent: 'pi',
    cwd: '/data00/workspaces/demo-recovery/apps/workbench',
    status: 'reviewing',
    summary: 'Worker 自述（待核验）：已完成 /data00/workspaces/demo-recovery 校验，验收尚未记录。',
    doneWhen: ['Evidence can be read back independently.'],
    queuedBehindTaskId: null,
    supervisionGrant: withGrant ? grantFor(`work-${i}`) : null,
    updatedAt: now,
  });
  const surface = {
    generatedAt: now,
    supervisionEnabled: true,
    counts: { needsYou: 5, coreActions: 3, inProgress: 2, stewardReviewing: 52, openConcerns: 1, dueFollowups: 1 },
    sources: { coreActions: { status: 'ok', itemCount: 3 } },
    inlineCards: [
      card,
      threadInputCard,
      proposal('proposal-stale', 'stale', { stale: true }),
      proposal('proposal-gated', 'gated', { gate: { kind: 'authorization', summary: 'Owner authorization is missing. 尚未获得授权。', nextAction: 'Keep this operation paused.' } }),
      proposal('proposal-error', 'failed', { error: 'Synthetic evidence read failed; no operation was applied.' }),
    ],
    inProgress: [
      { ...row(0, false), status: 'running', summary: '正在 /data00/workspaces/demo-recovery 运行回归校验。' },
      { ...row(1, true), status: 'running', summary: '正在执行长程任务核验。' },
    ],
    stewardReviewing: Array.from({ length: 52 }, (_, i) => row(i + 2, true)),
    concerns: [{ id: 'concern-demo', title: title(30), conditionSummary: 'Check failed recovery evidence.', targetThreadId: thread.id, originLaneKey: 'demo', status: 'reported', reportText: 'Recovery evidence is incomplete. 恢复证据不完整。', reportEvidence: null, acknowledgedAt: null, createdAt: now, updatedAt: now, closedAt: null }],
    followups: [{ id: 'followup-demo', prompt: 'Recheck recovery evidence · 重新核对恢复证据', dueAt: now, everyMinutes: null, threadId: thread.id, status: 'due', lastFiredAt: null, createdAt: now, updatedAt: now }],
  };
  return { surface, ledger: { revision: 'synthetic-design-v1', generatedAt: now, ledgerCapture: true, sourceHealth: health, coverage: { coreGoals: 'complete', workbenchThreads: 'complete', localSessions: 'complete' },
    counts: { running: 9, needs_user: 9, blocked: 9, idle_open: 9, done_recent: 9 }, tierCounts: { goal: 15, supervised: 15, observed: 15 }, items, nextCursor: null } };
}

async function arrange(page, { empty = false, unavailable = false, historyRounds = 1 } = {}) {
  const data = fixtures();
  const requests = [];
  let releaseSlow;
  const slowQuery = new Promise((resolve) => { releaseSlow = resolve; });
  const group = (items) => ({ items, total_count: items.length, open_count: items.length, done_count: 0 });
  const monitors = Array.from({ length: empty ? 0 : 2 }, (_, i) => ({ todo_id: `monitor-${i}`, text: title(40 + i), status: 'open', task_class: 'continuous_monitor', cadence: 'hourly', next_due_at: now }));
  await page.route('**/api/loopx/status.json*', (route) => {
    if (unavailable) return json(route, { error: 'loopx_core_unavailable' }, 502);
    const goalId = new URL(route.request().url()).searchParams.get('goal_id');
    return json(route, { served_at: now, ...(goalId ? { goal_filter: goalId } : {}), run_history: { goals: empty ? [] : [
      { id: 'steward-agent-demo', display_name: 'Recovery steward', status: 'running', activation_state: 'active', registry_member: true },
      { id: 'goal-demo', display_name: 'Recovery evidence', status: 'running', activation_state: 'active', registry_member: true }] },
      attention_queue: { items: empty ? [] : [{ goal_id: goalId || 'steward-agent-demo', status: 'running', waiting_on: null, user_todos: group([]), agent_todos: group(monitors) }] } });
  });
  await page.route('**/api/steward/ledger*', (route) => json(route, empty ? { ...data.ledger, items: [], tierCounts: { goal: 0, supervised: 0, observed: 0 } } : data.ledger));
  await page.route('**/api/steward/surface*', (route) => json(route, empty ? { ...data.surface, counts: { needsYou: 0, inProgress: 0, stewardReviewing: 0, openConcerns: 0, dueFollowups: 0 }, inlineCards: [], inProgress: [], stewardReviewing: [], concerns: [], followups: [] } : data.surface));
  await page.route('**/api/loopx/api/chat/sessions', (route) => json(route, { session_id: 'design-session' }));
  await page.route('**/api/loopx/api/chat/sessions/design-session', (route) => json(route, { messages: empty ? [] : Array.from({ length: historyRounds }, (_, i) => [
    { message_id: `user-${i}`, role: 'user', text: historyRounds === 1 ? '有哪些事项等我判断？先给我原文和证据。' : `第 ${i + 1} 轮：请核对恢复证据 ${title(i)}`, created_at: now },
    { message_id: `agent-${i}`, role: 'agent', text: historyRounds === 1 ? '有 5 项等你处理，2 项正在推进，52 项等待验收。恢复证据尚未齐全；请先核对原文提问和未通过的检查，不执行缺少授权的操作。' : `第 ${i + 1} 轮核查：恢复证据尚未齐全；请先核对原文提问和未通过的检查，不执行缺少授权的操作。 ${i === historyRounds - 1 ? '这是最新回答的完整末行。 Latest answer ends here.' : title(i)}`, created_at: now }]).flat() }));
  await page.route('**/api/steward/sessions/find*', async (route) => {
    const query = new URL(route.request().url()).searchParams.get('q') || '';
    requests.push({ path: '/api/steward/sessions/find', query });
    if (query === 'slow') await slowQuery;
    return json(route, { query, revision: 'synthetic-design-v1', indexStatus: 'ready', sourceHealth: health, hits: ['nothing', 'error'].includes(query) ? [] : Array.from({ length: 12 }, (_, i) => i).map((i) => ({
      id: `candidate-${i}`, kind: 'local_session', title: title(i), agent: 'pi', cwd: 'demo/recovery', updatedAt: now, phase: i ? 'blocked' : 'running', goalId: null,
      snippet: 'Synthetic original session evidence', jumpTarget: { kind: 'local_session', agent: 'pi', sessionId: `candidate-${i}`, cwd: 'demo/recovery' } })) }, query === 'error' ? 503 : 200);
  });
  await page.route('**/api/steward/sessions/read*', (route) => {
    requests.push({ path: new URL(route.request().url()).pathname, query: new URL(route.request().url()).search });
    return json(route, { id: 'synthetic-session', kind: 'local_session', title: 'Original recovery evidence · 原始记录', agent: 'pi', cwd: 'demo/recovery', updatedAt: now, imported: false, mode: 'recent_turns',
      chunks: [{ index: 0, role: 'user', ts: now, text: 'Synthetic original question. 保持等待，不执行未授权操作。' }], nextCursor: null });
  });
  // The real daemon-owned thread is projected as Goal-backed for Loop composition, not a Core authority test.
  await page.route('**/api/threads*', async (route) => {
    if (route.request().method() !== 'GET' || !/^\/api\/threads(?:\/[^/]+)?$/.test(new URL(route.request().url()).pathname)) return route.continue();
    const response = await route.fetch();
    const value = await response.json();
    const bind = (t) => t.id === thread.id ? { ...t, cwd: 'demo/recovery', loopx: { goalId: 'goal-demo', goalAgentId: 'pi', managedAgentId: null, goalInstanceId: null, workspace: 'demo/recovery', permission: 'read_only' } } : t;
    return json(route, Array.isArray(value) ? value.map(bind) : bind(value));
  });
  await page.route('**/api/steward/tasks/*/supervision/grant', (route) => { requests.push({ path: new URL(route.request().url()).pathname, method: route.request().method() }); return json(route, { error: 'Synthetic grant failure; authorization unchanged.' }, 503); });
  await page.route('**/api/steward/tasks/*/review', (route) => {
    const pathname = new URL(route.request().url()).pathname;
    const taskId = decodeURIComponent(pathname.split('/').at(-2) || '');
    const body = JSON.parse(route.request().postData() || '{}');
    requests.push({ path: pathname, method: route.request().method(), body });
    if (body.verdict === 'accepted' || body.action === 'accept') {
      data.surface.stewardReviewing = data.surface.stewardReviewing.filter((item) => item.taskId !== taskId);
      data.surface.counts.stewardReviewing = data.surface.stewardReviewing.length;
      return json(route, { id: `rev-accept-${taskId}`, taskId, verdict: 'accepted', summary: '验收通过' });
    }
    const target = data.surface.stewardReviewing.find((item) => item.taskId === taskId);
    const summary = '已保留 Worker 自述（agent_reported）：缺少逐项独立验收证据，保持待核';
    if (target) {
      target.reviewStatus = 'pending_verification';
      target.reviewSummary = summary;
    }
    return json(route, { id: `rev-pending-${taskId}`, taskId, verdict: 'pending_verification', summary });
  });
  await page.route('**/api/steward/supervision/questions/*/answer', (route) => {
    requests.push({ path: new URL(route.request().url()).pathname, body: JSON.parse(route.request().postData()) });
    return json(route, { error: 'Synthetic answer failure; question remains unresolved.' }, 503);
  });
  await page.route('**/api/loopx/api/chat/sessions/design-session/turns', (route) => {
    if (route.request().method() !== 'POST') return route.continue();
    requests.push({ path: new URL(route.request().url()).pathname, body: JSON.parse(route.request().postData()) });
    return json(route, { error: 'Unexpected synthetic turn submission.' }, 503);
  });
  await page.route('**/api/loopx/api/actions/preview', (route) => {
    requests.push({ path: new URL(route.request().url()).pathname, body: JSON.parse(route.request().postData()) });
    return json(route, { error: 'Synthetic monitor failure; nothing was started.' }, 503);
  });
  await openUi(page, daemon);
  await page.goto(daemon.base + '/#/steward');
  await page.locator(unavailable ? '.steward-chat-failure' : '.steward-composer textarea').waitFor();
  return { data, requests, releaseSlow, recover: () => { unavailable = false; }, fail: () => { unavailable = true; } };
}

async function snap(page, name) {
  if (!shots) return;
  mkdirSync(shots, { recursive: true });
  await page.screenshot({ path: join(shots, `${name}.png`), animations: 'disabled' });
}
async function metrics(page) {
  return page.locator('.steward-ask-orb-row').evaluate((el) => {
    const rects = [...el.querySelectorAll('[data-dock-pill]')].map((x) => x.getBoundingClientRect());
    const strip = el.getBoundingClientRect();
    const surfaces = [];
    for (let node = el; node && !node.classList.contains('steward-chat'); node = node.parentElement) {
      const bounds = node.getBoundingClientRect();
      const style = getComputedStyle(node);
      const color = style.backgroundColor;
      const alpha = color === 'transparent' ? 0 : color.startsWith('rgba(') ? Number(color.slice(5, -1).split(',').at(-1)) : color.startsWith('rgb(') ? 1 : Number(color.split('/')[1]?.replace(')', '').trim() ?? 1);
      surfaces.push({ className: node.className, color, alpha, opacity: Number(style.opacity),
        covers: bounds.top <= strip.top && bounds.bottom >= strip.bottom && bounds.left <= strip.left && bounds.right >= strip.right });
    }
    return { count: rects.length, tops: rects.map((r) => r.top), heights: rects.map((r) => r.height), overflow: el.scrollWidth - el.clientWidth,
      overflowX: getComputedStyle(el).overflowX, pageOverflow: document.documentElement.scrollWidth - innerWidth, surfaces };
  });
}

// One serialized matrix is intentional: Workbench E2E must not run concurrently.
test('populated steward keeps work reachable in one row, readers close in context, and @ peeks without submitting', { timeout: 180_000 }, async () => {
  const evidence = [];
  const countVisibleAskInputs = async (page) =>
    page.locator('input[placeholder="问管家…"], textarea[placeholder="问管家…"]').evaluateAll(
      (nodes) =>
        nodes.filter((el) => {
          const r = el.getBoundingClientRect();
          const s = getComputedStyle(el);
          return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
        }).length,
    );
  for (const width of [390, 1280]) for (const theme of ['light', 'dark']) {
    const isPhone = width === 390;
    const context = await browser.newContext({
      viewport: { width, height: isPhone ? 844 : 800 },
      hasTouch: isPhone,
      isMobile: isPhone,
      reducedMotion: 'reduce',
      colorScheme: theme,
    });
    try {
      const page = await context.newPage();
      const errors = [];
      page.on('pageerror', (e) => errors.push(e.message));
      const { requests, releaseSlow } = await arrange(page);
      await page.evaluate((value) => document.documentElement.setAttribute('data-theme', value), theme);
      await page.locator('[data-dock-pill="monitors"]').waitFor();
      const prefix = `${width}-${theme}`;
      const measured = await metrics(page);
      const reading = await page.locator('.steward-messages').evaluate((el) => {
        const box = el.getBoundingClientRect();
        const topbar = document.querySelector('.topbar')?.getBoundingClientRect();
        const dock = document.querySelector('.steward-ask-orb-row')?.getBoundingClientRect();
        const bounds = { top: Math.max(box.top, topbar?.bottom ?? 0), bottom: Math.min(box.bottom, dock?.top ?? innerHeight) };
        const answer = el.querySelector('.row.assistant')?.getBoundingClientRect();
        const visible = [...el.querySelectorAll('.row, .steward-card')].filter((node) => {
          const r = node.getBoundingClientRect();
          return r.bottom > bounds.top && r.top < bounds.bottom;
        });
        return { scrollTop: el.scrollTop, scrollHeight: el.scrollHeight, clientHeight: el.clientHeight, unobscured: bounds,
          answer: answer ? { top: answer.top, bottom: answer.bottom, fullyVisible: answer.top >= bounds.top - 1 && answer.bottom <= bounds.bottom + 1 } : null,
          firstVisible: visible[0]?.textContent?.trim().slice(0, 160) ?? null,
          visibleUserMessages: visible.filter((node) => node.classList.contains('user')).length,
          visibleAssistantMessages: visible.filter((node) => node.classList.contains('assistant')).length };
      });
      evidence.push({ viewport: prefix, ...measured, reading });
      await snap(page, `${prefix}-steward-default`);
      if (!captureOnly) {
        assert.equal(measured.count, 6);
        assert.equal(await countVisibleAskInputs(page), 1, 'default steward screen renders exactly one "问管家…" input');
        assert.equal(reading.answer?.fullyVisible, true, `the primary answer is fully visible between topbar and dock: ${JSON.stringify(reading)}`);
        assert.equal(await page.locator('.steward-messages [data-card-kind="core_action_proposal"]').count(), 3, 'stale, gated and failed session-bound proposals remain reachable');
        assert.equal(await page.locator('.steward-messages [data-card-kind="free_text_question"]').count(), 0, 'cross-thread free_text_question does not duplicate in chat stream');
        assert.equal(await page.locator('.steward-messages [data-card-kind="thread_input"]').count(), 0, 'cross-thread thread_input does not duplicate in chat stream');
        const defaultBodyText = await page.evaluate(() => document.body.innerText);
        assert.doesNotMatch(defaultBodyText, /\/data00\//, 'default view renders zero raw /data00/ absolute paths');
        assert.doesNotMatch(defaultBodyText, /retry,\s*continue,\s*review,\s*rework/i, 'default view renders zero raw English supervision action enums');
        assert.doesNotMatch(defaultBodyText, /loopx-context/, 'default view renders zero raw loopx-context commands');
        assert.ok(Math.max(...measured.tops) - Math.min(...measured.tops) <= 2, 'six capsules stay on one row');
        assert.ok(Math.max(...measured.heights) - Math.min(...measured.heights) <= 1, 'six capsules have equal height');
        assert.ok(Math.min(...measured.heights) >= 34 && Math.max(...measured.heights) <= 44, 'capsules remain single-line tap targets');
        assert.ok(measured.pageOverflow <= 1, 'the page does not overflow');
        assert.ok(measured.surfaces.some((s) => s.covers && s.alpha === 1 && s.opacity === 1), `an opaque foreground ancestor covers the strip: ${JSON.stringify(measured.surfaces)}`);
        if (width === 390) {
          assert.ok(measured.overflow > 0, 'narrow capsules scroll rather than wrap');
          assert.match(measured.overflowX, /auto|scroll/);
          const initialScroll = await page.locator('.steward-ask-orb-row').evaluate((el) => {
            const first = el.querySelector('[data-dock-pill="needs_you"]')?.getBoundingClientRect();
            const row = el.getBoundingClientRect();
            return { scrollLeft: el.scrollLeft, firstLeft: first?.left ?? -1, firstRight: first?.right ?? -1, rowLeft: row.left, rowRight: row.right };
          });
          assert.equal(initialScroll.scrollLeft, 0, `mobile capsule strip must start anchored at left edge: ${JSON.stringify(initialScroll)}`);
          assert.ok(initialScroll.firstLeft >= initialScroll.rowLeft - 1 && initialScroll.firstRight <= initialScroll.rowRight + 1, `needs_you capsule must be fully visible on initial mobile paint: ${JSON.stringify(initialScroll)}`);
        }
      }
      for (const key of ['ledger', 'needs_you', 'in_progress', 'reviewing', 'concerns', 'monitors']) {
        const pill = page.locator(`[data-dock-pill="${key}"]`);
        if (isPhone) await pill.tap();
        else await pill.click();
        const tray = page.locator('.steward-tray');
        await tray.waitFor();
        if (!isPhone) await pill.hover();
        await snap(page, `${prefix}-${key}`);
        if (!captureOnly) {
          assert.ok(await tray.getAttribute('aria-label'), 'every reader names its content');
          assert.ok((await tray.locator('.main-dock-tray-head').innerText()).trim(), 'every reader has a visible title');
          assert.equal(await countVisibleAskInputs(page), 1, `exactly one "问管家…" input when ${key} tray is open`);
          if (key === 'ledger') {
            const filters = tray.locator('[data-dock-tier-filter]');
            assert.equal(await filters.count(), 4);
            for (const tier of ['goal', 'supervised', 'observed', 'all']) {
              await tray.locator(`[data-dock-tier-filter="${tier}"]`).click();
              assert.equal(await tray.locator('.steward-tray-list > li').count(), tier === 'all' ? 45 : 15);
              assert.equal(await tray.locator(`[data-dock-tier-filter="${tier}"]`).getAttribute('aria-selected'), 'true');
            }
            const ledgerBox = await tray.locator('.steward-tray-body').boundingBox();
            await page.mouse.move(ledgerBox.x + ledgerBox.width / 2, ledgerBox.y + ledgerBox.height / 2);
            await page.mouse.wheel(0, 180);
            await page.waitForFunction(() => (document.querySelector('.steward-tray-body')?.scrollTop ?? 0) > 0);
          }
          if (key === 'reviewing') {
            // Verify active capsule visual distinction from needs_you (under desktop hover AND mobile tap) + title parity.
            const capsuleCheck = await page.evaluate(() => {
              const probe = (expr) => {
                const el = document.createElement('span');
                el.style.color = expr;
                document.body.appendChild(el);
                const val = getComputedStyle(el).color;
                el.remove();
                return val;
              };
              const rev = document.querySelector('[data-dock-pill="reviewing"]');
              const needs = document.querySelector('[data-dock-pill="needs_you"]');
              const titleEl = document.querySelector('.steward-tray .main-dock-tray-title');
              const revCs = getComputedStyle(rev);
              const needsCs = getComputedStyle(needs);
              const revLabel = rev.querySelector('span:not(.main-dock-cap-dot):not(.main-dock-count)')?.textContent?.trim() ?? '';
              return {
                inkToken: probe('var(--text)'),
                revBg: revCs.backgroundColor,
                revFg: revCs.color,
                needsBg: needsCs.backgroundColor,
                needsFg: needsCs.color,
                revActive: rev.classList.contains('active'),
                needsActive: needs.classList.contains('active'),
                revLabel,
                trayTitle: titleEl?.textContent?.trim() ?? '',
                trayHeight: document.querySelector('.steward-tray')?.getBoundingClientRect().height ?? 0,
                pageOverflow: document.documentElement.scrollWidth - innerWidth,
              };
            });
            assert.equal(capsuleCheck.revActive, true);
            assert.equal(capsuleCheck.needsActive, false);
            assert.equal(capsuleCheck.revBg, capsuleCheck.inkToken, `active reviewing capsule keeps ink fill under hover/touch: ${JSON.stringify(capsuleCheck)}`);
            assert.notEqual(capsuleCheck.revBg, capsuleCheck.needsBg, `active reviewing capsule must visually differ from needs_you: ${JSON.stringify(capsuleCheck)}`);
            assert.notEqual(capsuleCheck.revFg, capsuleCheck.needsFg, `active reviewing capsule foreground must differ from needs_you: ${JSON.stringify(capsuleCheck)}`);
            assert.ok(capsuleCheck.trayTitle.includes(capsuleCheck.revLabel), `tray title "${capsuleCheck.trayTitle}" must match active capsule "${capsuleCheck.revLabel}"`);
            assert.ok(capsuleCheck.pageOverflow <= 1, 'reviewing tray causes no horizontal overflow');
            if (isPhone) {
              assert.ok(capsuleCheck.trayHeight <= 380, `mobile tray height stays bounded to preserve conversation viewport (got ${capsuleCheck.trayHeight}px)`);
            }

            // Default reviewing tray: <=8 rows, expand button for remaining 44, single section note, zero noise.
            const revTrayText = await tray.innerText();
            assert.doesNotMatch(revTrayText, /\/data00\//, 'default reviewing tray hides raw /data00/ paths');
            assert.doesNotMatch(revTrayText, /retry,\s*continue,\s*review,\s*rework/i, 'default reviewing tray hides raw English action enums');
            assert.doesNotMatch(revTrayText, /Worker 自述（待核验）：/, 'per-row repeated self-report prefix is stripped');
            assert.doesNotMatch(revTrayText, /撤回督办授权/, 'revoke button is folded out of default rows');
            assert.equal(await tray.locator('[data-reviewing-section-note="true"]').count(), 1, 'section disclaimer renders once');
            const initialRowCount = await tray.locator('.steward-tray-list > li').count();
            assert.equal(initialRowCount, 8, '52 reviewing items cap to 8 rows by default');
            const expandBtn = tray.locator('[data-reviewing-expand="true"]');
            await expandBtn.waitFor();
            assert.match(await expandBtn.innerText(), /44/);

            const revBody = tray.locator('.steward-tray-body');
            const revBox = await revBody.boundingBox();
            await page.mouse.move(revBox.x + revBox.width / 2, revBox.y + revBox.height / 2);
            await page.mouse.wheel(0, 200);
            await page.waitForFunction(() => (document.querySelector('.steward-tray-body')?.scrollTop ?? 0) > 0);
            await revBody.evaluate((el) => { el.scrollTop = 0; });
            const firstReviewBtn = tray.locator('[data-review-action="review"]').first();
            const btnBox = await firstReviewBtn.boundingBox();
            const topHitIsButton = await page.evaluate(({ x, y }) => {
              const hit = document.elementsFromPoint(x, y)[0];
              return Boolean(hit && hit.closest('[data-review-action="review"]'));
            }, { x: btnBox.x + btnBox.width / 2, y: btnBox.y + btnBox.height / 2 });
            assert.equal(topHitIsButton, true, 'review button center must not be occluded');
            await firstReviewBtn.click();
            await tray.locator('[data-review-status="pending_verification"]').first().waitFor();
            await tray.locator('[data-review-action="accept"]').first().click();
            await page.waitForFunction(() => document.querySelector('[data-dock-pill="reviewing"] .main-dock-count')?.textContent?.trim() === '51');
            assert.ok(requests.some((r) => r.path.endsWith('/review') && r.body.verdict === 'accepted'));

            // Expand supervision disclosure on the first row -> localized Chinese action names + folder tail, zero raw /data00/.
            await tray.locator('[data-supervision-toggle]').first().click();
            const supPanel = tray.locator('[data-task-supervision]').first();
            await supPanel.waitFor();
            const supText = await supPanel.innerText();
            assert.match(supText, /重试、续跑、验收、打回/);
            assert.doesNotMatch(supText, /\/data00\//);
            assert.doesNotMatch(supText, /retry,\s*continue,\s*review,\s*rework/i);
            await snap(page, `${prefix}-reviewing-expanded-sup`);

            // Expand remaining 43 reviewing items -> all 51 rows become reachable.
            await tray.locator('[data-reviewing-expand="true"]').click();
            await page.waitForFunction(() => document.querySelectorAll('.steward-tray .steward-tray-list > li').length === 51);
          }
          if (key === 'needs_you') {
            const question = tray.locator('[data-card-kind="free_text_question"]');
            assert.equal(await question.locator('input').count(), 0, 'free_text_question hides inline input by default');
            const qDefaultText = await question.innerText();
            assert.match(qDefaultText, /原文提问：恢复证据/);
            assert.doesNotMatch(qDefaultText, /\/data00\//, 'free_text_question preview strips /data00/ path');
            assert.doesNotMatch(qDefaultText, /loopx-context/, 'free_text_question preview strips loopx-context command');
            assert.doesNotMatch(qDefaultText, /--readonly/, 'free_text_question preview strips --readonly flag');

            // On-demand <details> reveals full verbatim original and collapses back cleanly.
            await question.locator('summary').click();
            const origText = await question.locator('.steward-card-original-text').innerText();
            assert.match(origText, /loopx-context tools read --readonly/);
            assert.match(origText, /\/data00\/workspaces\/demo-recovery/);
            await question.locator('summary').click();
            assert.equal(await question.locator('.steward-card-original-text').count(), 0);

            // On-demand reply box uses scoped placeholder ("回复该会话…") and never creates a second "问管家…".
            await question.locator('[data-reply-toggle="true"]').click();
            const reply = question.locator('input');
            assert.equal(await reply.getAttribute('placeholder'), '回复该会话…');
            assert.equal(await countVisibleAskInputs(page), 1, 'expanded card reply box never duplicates "问管家…"');
            await reply.fill('请保持等待');
            await question.getByRole('button', { name: '回复', exact: true }).click();
            await question.getByRole('alert').waitFor();
            assert.equal(await reply.inputValue(), '请保持等待', 'a failed reply keeps the words');
            assert.ok(requests.some((r) => r.path.endsWith('/answer') && r.body.answer === '请保持等待'));

            // thread_input also hides inline input by default and opens scoped reply box on demand.
            const tiCard = tray.locator('[data-card-kind="thread_input"]');
            assert.equal(await tiCard.locator('input').count(), 0);
            assert.doesNotMatch(await tiCard.innerText(), /\/data00\//);
            await tiCard.locator('[data-reply-toggle="true"]').click();
            assert.equal(await tiCard.locator('input').getAttribute('placeholder'), '回复该会话…');
            assert.equal(await countVisibleAskInputs(page), 1);
          }
          if (key === 'monitors') {
            await tray.locator('[data-monitor-run-now]').first().click();
            await tray.getByRole('alert').waitFor();
            assert.match(await tray.getByRole('alert').innerText(), /Synthetic monitor failure/);
          }
          if (key === 'in_progress') {
            const ipText = await tray.innerText();
            assert.doesNotMatch(ipText, /\/data00\//);
            assert.doesNotMatch(ipText, /retry,\s*continue,\s*review,\s*rework/i);
            assert.doesNotMatch(ipText, /撤回督办授权/);
            await tray.locator('[data-supervision-toggle="work-0"]').click();
            await tray.locator('[data-supervision-action="grant"]').click();
            await tray.getByRole('alert').waitFor();
            assert.match(await tray.getByRole('alert').innerText(), /Synthetic grant failure/);
          }
          await tray.getByRole('button', { name: '收起面板', exact: true }).click();
          await tray.waitFor({ state: 'detached' });
          assert.equal(await pill.evaluate((el) => el === document.activeElement), true, 'close restores capsule focus');
          await pill.click();
          await page.keyboard.press('Escape');
          await tray.waitFor({ state: 'detached' });
          assert.equal(await pill.evaluate((el) => el === document.activeElement), true, 'Escape restores capsule focus');
        } else await pill.click();
      }
      const box = page.locator('.steward-composer textarea');
      await box.fill('保留我的草稿 @');
      const picker = page.getByRole('listbox');
      await picker.getByRole('option').first().waitFor();
      await snap(page, `${prefix}-mention`);
      if (!captureOnly) {
        const originalHash = new URL(page.url()).hash;
        // A stationary pointer inside the list must not reset keyboard selection during scrolling.
        const first = await picker.getByRole('option').first().boundingBox();
        await page.mouse.move(first.x + first.width / 2, first.y + first.height / 2);
        await picker.locator('[role="option"][aria-selected="true"]').filter({ hasText: title(0) }).waitFor();
        const selectedIndices = [];
        for (let i = 1; i < 12; i++) {
          await box.press('ArrowDown');
          await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
          const actual = await picker.getByRole('option').evaluateAll((rows) => rows.findIndex((row) => row.getAttribute('aria-selected') === 'true'));
          selectedIndices.push(actual);
          assert.equal(actual, i, `stationary pointer must not reset keyboard index: ${JSON.stringify(selectedIndices)}`);
        }
        evidence.at(-1).mentionKeyboardIndices = selectedIndices;
        const selected = picker.getByRole('option').nth(11);
        assert.ok(await selected.evaluate((el) => {
          const list = el.closest('.steward-mention-list').getBoundingClientRect();
          const row = el.getBoundingClientRect();
          return row.top >= list.top - 1 && row.bottom <= list.bottom + 1;
        }), 'keyboard-selected long-list candidate scrolls into view');
        for (let i = 0; i < 10; i++) await box.press('ArrowUp');
        await box.press('Enter');
        await page.getByText('Synthetic original question. 保持等待，不执行未授权操作。', { exact: true }).waitFor();
        assert.ok(requests.some((r) => r.path.endsWith('/sessions/read') && r.query.includes('candidate-1')), '@ keyboard selection routes to its original session');
        assert.equal(new URL(page.url()).hash, originalHash, 'peek stays in Steward');
        await page.keyboard.press('Escape');
        assert.equal(await box.inputValue(), '保留我的草稿 ', 'only the @ token is consumed');
        for (const query of ['nothing', 'error']) {
          await box.fill(`draft @${query}`);
          await picker.waitFor();
          await picker.locator('.steward-mention-empty, .steward-mention-notice').first().waitFor();
          await box.press('Enter');
          assert.equal(await box.inputValue(), `draft @${query}`, 'empty/error Enter keeps the draft');
          assert.equal(requests.filter((r) => r.path.endsWith('/turns')).length, 0, 'empty/error picker never submits');
          await box.press('Escape');
          assert.equal(await box.inputValue(), `draft @${query}`);
        }
        await box.fill('keep @');
        await picker.getByRole('option').first().waitFor();
        const readsBefore = requests.filter((r) => r.path.endsWith('/sessions/read')).length;
        const slowRequested = page.waitForRequest((r) => r.url().includes('/sessions/find') && new URL(r.url()).searchParams.get('q') === 'slow');
        await box.fill('keep @slow');
        await slowRequested;
        await picker.locator('.steward-mention-empty').waitFor();
        assert.equal(await picker.getByRole('option').count(), 0, 'old hits are cleared while the next query loads');
        await box.press('Enter');
        assert.equal(await box.inputValue(), 'keep @slow');
        assert.equal(requests.filter((r) => r.path.endsWith('/turns')).length, 0);
        assert.equal(requests.filter((r) => r.path.endsWith('/sessions/read')).length, readsBefore);
        releaseSlow();
        await picker.getByRole('option').first().waitFor();
        await box.press('Escape');
        await page.locator('[data-dock-pill="ledger"]').click();
        const ledgerTray = page.locator('.steward-tray');
        await ledgerTray.waitFor();
        await box.fill('keep layered @');
        await picker.getByRole('option').first().waitFor();
        await box.press('Enter');
        await page.getByText('Synthetic original question. 保持等待，不执行未授权操作。', { exact: true }).waitFor();
        await page.keyboard.press('Escape');
        await ledgerTray.waitFor();
        assert.equal(await page.locator('[data-dock-pill="ledger"]').getAttribute('aria-expanded'), 'true', 'closing the side reader leaves the underlying ledger open');
        await ledgerTray.getByRole('button', { name: '收起面板', exact: true }).click();
      } else { await box.press('Escape'); await box.fill(''); }
      await page.goto(daemon.base + `/#/thread/${thread.id}`);
      await page.locator('.main-dock').waitFor();
      await page.evaluate((value) => document.documentElement.setAttribute('data-theme', value), theme);
      await snap(page, `${prefix}-loop`);
      if (!captureOnly) assert.deepEqual(errors, [], 'packaged React has no runtime errors');
    } finally { await context.close(); }
  }
  if (shots) writeFileSync(join(shots, 'observations.json'), JSON.stringify({ boundary: 'Built React + real disposable daemon + Chromium; synthetic Core/Steward projections; fake Pi. Not installed or real Core/model acceptance.', captureOnly, fixtureCounts: { needsYou: 5, inProgress: 2, reviewing: 52, ledger: 45, tiers: { goal: 15, supervised: 15, observed: 15 }, concerns: 1, followups: 1, monitors: 2 }, viewports: evidence }, null, 2));
});

test('quiet and unavailable steward retain a readable anchor without invented work', { timeout: 60_000 }, async () => {
  for (const theme of ['light', 'dark']) for (const unavailable of [false, true]) {
    const context = await browser.newContext({ viewport: { width: 390, height: 844 }, reducedMotion: 'reduce', colorScheme: theme });
    try {
      const page = await context.newPage();
      await arrange(page, { empty: true, unavailable });
      assert.equal(await page.locator('[data-dock-pill]').count(), 0);
      if (unavailable) { const alert = page.locator('.steward-chat-failure').getByRole('alert'); await alert.waitFor(); assert.match(await alert.innerText(), /LoopX/); }
      else await page.locator('.steward-greeting h2').waitFor();
      await page.evaluate((value) => document.documentElement.setAttribute('data-theme', value), theme);
      await snap(page, `390-${theme}-${unavailable ? 'unavailable' : 'empty'}`);
      if (!unavailable) {
        await page.locator('.topbar .menu-btn').click();
        await page.locator('.app.drawer-open .sidebar').waitFor();
        // Only the disposable daemon's display path is replaced; never capture the real home.
        await page.locator('.sidebar .thread-sub').evaluateAll(nodes => nodes.forEach(node => { node.textContent = 'synthetic recovery'; }));
        await snap(page, `390-${theme}-sidebar`);
      }
    } finally { await context.close(); }
  }
});


test('twenty-round history keeps the latest answer complete above the dock', { timeout: 60_000 }, async () => {
  const observations = [];
  for (const width of [390, 1280]) for (const theme of ['light', 'dark']) {
    const context = await browser.newContext({ viewport: { width, height: width === 390 ? 844 : 800 }, reducedMotion: 'reduce', colorScheme: theme });
    try {
      const page = await context.newPage();
      await arrange(page, { historyRounds: 20 });
      await page.evaluate((value) => document.documentElement.setAttribute('data-theme', value), theme);
      await page.locator('[data-dock-pill="monitors"]').waitFor();
      const latest = page.locator('.steward-messages .row.assistant').last();
      await latest.filter({ hasText: 'Latest answer ends here.' }).waitFor();
      const geometry = await page.evaluate(() => {
        const answer = [...document.querySelectorAll('.steward-messages .row.assistant')].at(-1).getBoundingClientRect();
        const dock = document.querySelector('.steward-ask-orb-row').getBoundingClientRect();
        const topbar = document.querySelector('.topbar').getBoundingClientRect();
        const messages = document.querySelector('.steward-messages');
        return { answerTop: answer.top, answerBottom: answer.bottom, dockTop: dock.top, topbarBottom: topbar.bottom,
          scrollTop: messages.scrollTop, scrollHeight: messages.scrollHeight, clientHeight: messages.clientHeight };
      });
      observations.push({ width, theme, ...geometry });
      if (shots) writeFileSync(join(shots, 'long-history.json'), JSON.stringify(observations, null, 2));
      await snap(page, `${width}-${theme}-long-history`);
      if (!captureOnly) {
        assert.ok(geometry.answerTop >= geometry.topbarBottom - 1, JSON.stringify(geometry));
        assert.ok(geometry.answerBottom <= geometry.dockTop + 1, `latest answer is not under the dock: ${JSON.stringify(geometry)}`);
      }
      if (!captureOnly) {
        const draft = Array.from({ length: 8 }, () => '这是普通长草稿，保留已有文字且不发送。 Preserve this draft while reading the latest answer.').join('\n');
        await page.locator('.steward-composer textarea').fill(draft);
        // Wait for the composer resize effect to settle, not a wall-clock screenshot delay.
        const resized = await page.evaluate(async () => {
          await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
          const answer = [...document.querySelectorAll('.steward-messages .row.assistant')].at(-1).getBoundingClientRect();
          return { answerBottom: answer.bottom, dockTop: document.querySelector('.steward-ask-orb-row').getBoundingClientRect().top };
        });
        assert.ok(resized.answerBottom <= resized.dockTop + 1, `a long draft does not cover the latest answer: ${JSON.stringify(resized)}`);
        await snap(page, `${width}-${theme}-long-draft`);
        await page.locator('.steward-composer textarea').fill('');
      }
      // Read the later proposal and its final action through the actual scroll surface.
      const card = page.locator('.steward-messages [data-card-kind="core_action_proposal"]').last();
      await card.locator('button').last().focus();
      await snap(page, `${width}-${theme}-last-card`);
      assert.equal(await page.locator('.steward-messages [data-card-kind="core_action_proposal"]').count(), 3);
    } finally { await context.close(); }
  }
});

test('footer resizing preserves history reading and recovers its observer after an outage', { timeout: 90_000 }, async () => {
  const context = await browser.newContext({ viewport: { width: 390, height: 844 }, reducedMotion: 'reduce' });
  try {
    const page = await context.newPage();
    const state = await arrange(page, { unavailable: true, historyRounds: 20 });
    state.recover();
    await page.locator('.steward-composer textarea').waitFor();
    await page.locator('[data-dock-pill="monitors"]').waitFor();
    const reading = () => page.locator('.steward-messages').evaluate(messages => {
      messages.scrollTop = Math.max(0, messages.scrollTop - 200);
      return messages.scrollTop;
    });
    const position = await reading();
    await page.locator('.steward-composer textarea').fill('Preserve history while resizing.\n'.repeat(8));
    await page.waitForFunction(before => {
      const messages = document.querySelector('.steward-messages');
      const slot = document.querySelector('.steward-composer-slot').getBoundingClientRect();
      const clearance = parseFloat(messages.style.getPropertyValue('--steward-composer-clearance'));
      return Math.abs(clearance - (messages.getBoundingClientRect().bottom - slot.top + 48)) < 1 && Math.abs(messages.scrollTop - before) < 1;
    }, position);
    await page.locator('.steward-composer textarea').fill('');
    await page.locator('[data-dock-pill="ledger"]').click();
    await page.waitForFunction(before => Math.abs(document.querySelector('.steward-messages').scrollTop - before) < 1, position);
    await page.locator('.steward-tray').getByRole('button', { name: '收起面板', exact: true }).click();
    // The same component must clean up on loss and observe the newly mounted slot on recovery.
    state.fail();
    await page.locator('.steward-chat-failure').waitFor();
    state.recover();
    await page.locator('.steward-composer textarea').waitFor();
    await page.evaluate(() => document.documentElement.style.setProperty('--safe-bottom', '24px'));
    await page.waitForFunction(() => {
      const messages = document.querySelector('.steward-messages');
      const slot = document.querySelector('.steward-composer-slot').getBoundingClientRect();
      return Math.abs(parseFloat(messages.style.getPropertyValue('--steward-composer-clearance')) - (messages.getBoundingClientRect().bottom - slot.top + 48)) < 1;
    });
    await snap(page, '390-light-recovered-footer');
  } finally { await context.close(); }
});

test('floating steward footer hides scrolled card ink and leaves the last card readable', { timeout: 90_000 }, async () => {
  const observations = [];
  for (const width of [390, 1280]) for (const theme of ['light', 'dark']) {
    const context = await browser.newContext({ viewport: { width, height: width === 390 ? 844 : 800 }, reducedMotion: 'reduce', colorScheme: theme });
    try {
      const page = await context.newPage();
      await arrange(page, { historyRounds: 20 });
      await page.evaluate(theme => {
        document.documentElement.setAttribute('data-theme', theme);
        document.documentElement.style.setProperty('--safe-bottom', '24px');
      }, theme);
      await page.locator('[data-dock-pill="monitors"]').waitFor();
      for (const expanded of [false, true]) {
        if (expanded) await page.locator('[data-dock-pill="ledger"]').click();
        await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
        const last = page.locator('.steward-messages .steward-card').last();
        const geometry = await last.evaluate(card => {
          const messages = card.closest('.steward-messages');
          messages.scrollTop = messages.scrollHeight;
          const rect = card.getBoundingClientRect();
          const slot = document.querySelector('.steward-composer-slot').getBoundingClientRect();
          return { top: rect.top, bottom: rect.bottom, footerTop: slot.top, topbarBottom: document.querySelector('.topbar').getBoundingClientRect().bottom };
        });
        if (!captureOnly) {
          if (!expanded) assert.ok(geometry.top >= geometry.topbarBottom - 1, JSON.stringify(geometry));
          assert.ok(geometry.bottom <= geometry.footerTop - 40, `the last card and its final action clear the entire fade: ${JSON.stringify(geometry)}`);
          if (expanded) {
            const top = await last.evaluate(card => {
              const messages = card.closest('.steward-messages');
              const topbarBottom = document.querySelector('.topbar').getBoundingClientRect().bottom;
              messages.scrollTop += card.getBoundingClientRect().top - topbarBottom;
              return card.getBoundingClientRect().top;
            });
            assert.ok(top >= geometry.topbarBottom - 1 && top < geometry.footerTop, 'an expanded tray still lets the reader scroll through the entire tall card');
          }
        }
        await snap(page, `${width}-${theme}-footer-${expanded ? 'expanded' : 'collapsed'}-last-card`);
        const clip = await last.evaluate(card => {
          const messages = card.closest('.steward-messages');
          const asks = document.querySelector('.steward-asks').getBoundingClientRect();
          messages.scrollTop += card.getBoundingClientRect().top - asks.top - 4;
          const slot = document.querySelector('.steward-composer-slot').getBoundingClientRect();
          const top = Math.min(asks.top, slot.top);
          const rect = card.getBoundingClientRect();
          return { x: Math.ceil(slot.left), y: Math.ceil(top), width: Math.floor(slot.width), height: Math.floor(innerHeight - Math.ceil(top)), cardTop: rect.top, cardBottom: rect.bottom };
        });
        assert.ok(clip.cardBottom > clip.y && clip.cardTop < clip.y + clip.height, 'actual card ink is behind the footer');
        await snap(page, `${width}-${theme}-footer-${expanded ? 'expanded' : 'collapsed'}-scroll`);
        const { cardTop, cardBottom, ...crop } = clip;
        const visible = await page.screenshot({ clip: crop, animations: 'disabled' });
        await page.locator('.steward-messages').evaluate(el => { el.style.visibility = 'hidden'; });
        const hidden = await page.screenshot({ clip: crop, animations: 'disabled' });
        if (shots) {
          writeFileSync(join(shots, `${width}-${theme}-${expanded ? 'expanded' : 'collapsed'}-ink.png`), visible);
          writeFileSync(join(shots, `${width}-${theme}-${expanded ? 'expanded' : 'collapsed'}-no-ink.png`), hidden);
        }
        await page.locator('.steward-messages').evaluate(el => { el.style.visibility = ''; });
        const foreground = await page.locator('.steward-ask-orb, .steward-tray, .steward-composer .composer-box').evaluateAll(nodes => nodes.map(node => {
          const r = node.getBoundingClientRect(); return { left: Math.floor(r.left), top: Math.floor(r.top), right: Math.ceil(r.right), bottom: Math.ceil(r.bottom) };
        }));
        const changedPixels = await page.evaluate(async ({ frames, foreground, crop }) => {
          const images = await Promise.all(frames.map(async frame => {
            const image = new Image(); image.src = 'data:image/png;base64,' + frame; await image.decode(); return image;
          }));
          const canvas = document.createElement('canvas'); canvas.width = images[0].width; canvas.height = images[0].height;
          const ctx = canvas.getContext('2d');
          const pixels = images.map(image => { ctx.clearRect(0, 0, canvas.width, canvas.height); ctx.drawImage(image, 0, 0); return ctx.getImageData(0, 0, canvas.width, canvas.height).data; });
          let changed = 0;
          for (let i = 0; i < pixels[0].length; i += 4) {
            const x = crop.x + (i / 4) % canvas.width, y = crop.y + Math.floor(i / 4 / canvas.width);
            // Glass controls can refract ink; the contract here is the uncovered gaps and bottom edge.
            if (foreground.some(r => x >= r.left && x < r.right && y >= r.top && y < r.bottom)) continue;
            if ([0, 1, 2].some(c => pixels[0][i + c] !== pixels[1][i + c])) changed++;
          }
          return changed;
        }, { frames: [visible, hidden].map(frame => frame.toString('base64')), foreground, crop });
        observations.push({ width, theme, expanded, safeBottom: 24, geometry, clip, changedPixels, comparedPixels: crop.width * crop.height });
        if (shots) writeFileSync(join(shots, 'footer-occlusion.json'), JSON.stringify(observations, null, 2));
        if (!captureOnly) assert.equal(changedPixels, 0, `no background ink reaches the footer: ${JSON.stringify(observations.at(-1))}`);
      }
    } finally { await context.close(); }
  }
});
