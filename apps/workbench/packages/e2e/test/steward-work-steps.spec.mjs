import test from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { once } from 'node:events';
import { mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import { startDaemon, openUi, launchBrowser } from '../harness.mjs';

async function findSub12pxText(page, rootSelector = '.main, .steward-work-steps') {
  return page.evaluate((sel) => {
    const roots = [...document.querySelectorAll(sel)];
    const seen = new Set();
    const violations = [];
    for (const root of roots) {
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      let node;
      while ((node = walker.nextNode())) {
        const text = node.textContent?.trim();
        if (!text) continue;
        const el = node.parentElement;
        if (!el || seen.has(el)) continue;
        seen.add(el);
        const cs = getComputedStyle(el);
        if (cs.display === 'none' || cs.visibility === 'hidden' || Number(cs.opacity) === 0) continue;
        const rect = el.getBoundingClientRect();
        if (rect.width <= 0 || rect.height <= 0) continue;
        const fontSize = parseFloat(cs.fontSize);
        if (Number.isFinite(fontSize) && fontSize < 11.99) {
          violations.push({
            fontSize,
            tag: el.tagName.toLowerCase(),
            className: el.className,
            text: text.slice(0, 60),
          });
        }
      }
    }
    return violations;
  }, rootSelector);
}

const STATUS_SPAM_16 = [
  'Agent 已开始处理',
  'Agent 已收到消息',
  'Agent 返回了处理状态',
  '正在读取授权范围内的 Goal 状态',
  'Agent 返回了处理状态',
  'Agent 正在思考',
  'Agent 返回了处理状态',
  'Agent 正在执行命令',
  'Agent 返回了处理状态',
  'Agent 正在思考',
  'Agent 返回了处理状态',
  'Agent 正在调用工具',
  'Agent 返回了处理状态',
  'Agent 正在执行命令',
  'Agent 返回了处理状态',
  'Agent 正在执行命令',
];

const LONG_MD_FILE = '2026-12-03T16-34-33-918Z-steward-long-session-audit-and-recovery-handoff-report.md';

const REALISTIC_STEPS_24 = [
  { id: 's1', kind: 'tool', state: 'completed', title: 'loopx · loopx_manager_read', detail: '{"scope":"goals"}' },
  { id: 's2', kind: 'tool', state: 'completed', title: 'loopx · loopx_manager_read', detail: '{"scope":"todos"}' },
  { id: 's3', kind: 'tool', state: 'completed', title: 'loopx · loopx_manager_read', detail: '{"scope":"monitors"}' },
  { id: 's4', kind: 'command', verb: 'read', state: 'completed', title: 'SKILL.md', detail: 'cat [local-path]/skills/loopx-project/SKILL.md', exit_code: 0 },
  { id: 's5', kind: 'command', verb: 'search', state: 'completed', title: 'Goal|完成|阻塞|待验收', detail: "rg -n 'Goal|完成|阻塞|待验收' [local-path]", exit_code: 0 },
  { id: 's6', kind: 'command', verb: 'read', state: 'completed', title: LONG_MD_FILE, detail: `cat [local-path]/${LONG_MD_FILE}`, exit_code: 0 },
  { id: 's7', kind: 'command', verb: 'run', state: 'failed', title: 'npm test -w @loopx/workbench-web', detail: 'npm test -w @loopx/workbench-web -- test/steward-work-steps.test.ts', exit_code: 1 },
  { id: 's8', kind: 'command', verb: 'run', state: 'completed', title: 'git status --short --branch', detail: 'git status --short --branch', exit_code: 0 },
  { id: 's9', kind: 'command', verb: 'run', state: 'completed', title: 'cat [local-path]', detail: 'cat [local-path]', exit_code: 0 },
  { id: 's10', kind: 'tool', state: 'completed', title: 'loopx · loopx_manager_read', detail: '{"scope":"signals"}' },
  { id: 's11', kind: 'tool', state: 'completed', title: 'loopx · loopx_manager_read', detail: '{"scope":"reviews"}' },
  { id: 's12', kind: 'command', verb: 'read', state: 'completed', title: 'README.md', detail: 'sed -n 1,80p [local-path]/README.md', exit_code: 0 },
  { id: 's13', kind: 'command', verb: 'list', state: 'completed', title: '[local-path]', detail: 'ls -la [local-path]', exit_code: 0 },
  { id: 's14', kind: 'command', verb: 'run', state: 'completed', title: "rg -n 'Goal|完成|验收' [local-path]", detail: "rg -n 'Goal|完成|验收' [local-path]", exit_code: 0 },
  { id: 's15', kind: 'command', verb: 'read', state: 'completed', title: 'StewardWorkSteps.tsx', detail: 'cat apps/workbench/packages/web/src/components/StewardWorkSteps.tsx', exit_code: 0 },
  { id: 's16', kind: 'command', verb: 'read', state: 'completed', title: 'StewardConversation.tsx', detail: 'cat apps/workbench/packages/web/src/components/StewardConversation.tsx', exit_code: 0 },
  { id: 's17', kind: 'command', verb: 'run', state: 'completed', title: 'git diff --stat', detail: 'git diff --stat', exit_code: 0 },
  { id: 's18', kind: 'tool', state: 'completed', title: 'loopx · loopx_sessions_find', detail: '{"query":"steward"}' },
  { id: 's19', kind: 'tool', state: 'completed', title: 'loopx · loopx_sessions_read', detail: '{"id":"session-1"}' },
  { id: 's20', kind: 'command', verb: 'search', state: 'completed', title: 'StewardWorkSteps', detail: "rg -n 'StewardWorkSteps' apps/workbench", exit_code: 0 },
  { id: 's21', kind: 'file_change', state: 'completed', title: 'apps/workbench/packages/web/src/loopx/loopx.css', count: 1 },
  { id: 's22', kind: 'command', verb: 'run', state: 'completed', title: 'git log -n 5 --oneline', detail: 'git log -n 5 --oneline', exit_code: 0 },
  { id: 's23', kind: 'command', verb: 'read', state: 'completed', title: 'manager.ts', detail: 'cat apps/workbench/packages/web/src/loopx/manager.ts', exit_code: 0 },
  { id: 's24', kind: 'command', verb: 'run', state: 'running', title: 'npm run typecheck -w @loopx/workbench-web', detail: 'npm run typecheck -w @loopx/workbench-web' },
];

test('packaged Steward live details yield to terminal and reopened history', async () => {
  let messages = [], sequence = 0, eventId = 0;
  const streams = new Map();
  const unavailable = new Set();
  const core = createServer(async (req, res) => {
    const path = new URL(req.url, 'http://localhost').pathname;
    const json = value => { res.setHeader('Content-Type', 'application/json'); res.end(JSON.stringify(value)); };
    if (path === '/status.json') return json({ run_history: { goals: [] }, served_at: new Date().toISOString() });
    if (path === '/api/chat/sessions') return json({ session_id: 'synthetic-session' });
    if (path === '/api/chat/sessions/synthetic-session') return json({ messages });
    if (path.endsWith('/turns')) {
      let body = ''; for await (const chunk of req) body += chunk;
      const id = `turn-${++sequence}`;
      messages.push({ message_id: `user-${sequence}`, role: 'user', text: JSON.parse(body).message, turn_id: id });
      return json({ turn_id: id, events_url: `/api/chat/sessions/synthetic-session/turns/${id}/events` });
    }
    const match = path.match(/\/turns\/(turn-\d+)\/events$/);
    if (match) {
      if (unavailable.has(match[1])) { res.statusCode = 502; return json({ error: 'synthetic_stream_unavailable' }); }
      res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' });
      res.write(': ready\n\n'); streams.set(match[1], res); return;
    }
    res.statusCode = 404; json({ error: 'synthetic_endpoint_unavailable' });
  });
  core.listen(0, '127.0.0.1'); await once(core, 'listening');
  let hub, browser;
  const emit = (response, kind, payload) => response.write(`id: ${++eventId}\nevent: ${kind}\ndata: ${JSON.stringify({ payload })}\n\n`);
  try {
    hub = await startDaemon({ LOOPX_WORKBENCH_LOOPX_CORE_URL: `http://127.0.0.1:${core.address().port}` });
    browser = await launchBrowser();
    for (const [width, height] of [[1280, 800], [390, 844]]) for (const theme of ['light', 'dark']) {
      messages = [];
      const context = await browser.newContext({ viewport: { width, height }, colorScheme: theme });
      try {
        const page = await context.newPage();
        await page.addInitScript(theme => localStorage.setItem('calli.appearance', JSON.stringify({ mode: theme, palette: 'codex' })), theme);
        await openUi(page, hub); await page.goto(hub.base + '/#/steward');
        const box = page.locator('.steward-composer textarea');
        const send = async text => {
          const expected = sequence + 1;
          await box.fill(text); await page.locator('.steward-composer .send-btn').click();
          const deadline = Date.now() + 10000;
          while (!streams.has(`turn-${expected}`) && Date.now() < deadline) await new Promise(resolve => setTimeout(resolve, 20));
          assert.ok(streams.has(`turn-${expected}`), 'real SSE subscription must open');
          return streams.get(`turn-${expected}`);
        };
        const response = await send('Inspect synthetic fixture');
        const step = { id: 'fixture-read', kind: 'command', state: 'running', title: 'Read synthetic fixture', detail: 'SYNTHETIC_DETAIL ' + 'long-path/'.repeat(40) };
        emit(response, 'agent.phase', { label: 'Reading fixture', step });
        const toggle = page.locator('[data-steward-progress-bar="steps"]');
        await toggle.waitFor({ timeout: 10000 });
        assert.equal((await toggle.textContent())?.trim(), 'Reading fixture · 已执行 1 步');
        assert.equal(await page.locator('.steward-steps').count(), 0);
        assert.equal(await page.getByText(step.detail, { exact: true }).count(), 0);
        await toggle.focus(); await page.keyboard.press('Enter');
        await page.locator('[data-steward-steps-panel="true"]').waitFor();
        // Raw command detail stays collapsed until the user clicks the individual step row.
        assert.equal(await page.getByText(step.detail, { exact: true }).count(), 0);
        assert.equal(await page.getByText('仅当前实时预览').count(), 0);
        await page.locator('[data-work-step="fixture-read"] button').click();
        await page.getByText(step.detail, { exact: true }).waitFor();
        emit(response, 'agent.phase', { label: 'Reading fixture', step: { ...step, state: 'failed', exit_code: 7 } });
        await page.locator('[data-work-step="fixture-read"]').getByText('失败 · 退出码 7').waitFor();
        assert.equal(await page.locator('[data-work-step]').count(), 1);
        assert.equal((await toggle.textContent())?.trim(), 'Reading fixture · 已执行 1 步 · 1 步失败');
        emit(response, 'agent.phase', { label: 'Processing', step: { id: 'reason', kind: 'reasoning', state: 'running', title: 'UNQUALIFIED_REASON', detail: 'UNQUALIFIED_REASON' } });
        emit(response, 'agent.phase', { label: 'Processing', step });
        await page.locator('[data-work-step="fixture-read"]').getByText('失败 · 退出码 7').waitFor();
        assert.equal(await page.getByText('UNQUALIFIED_REASON').count(), 0);
        assert.equal(await page.locator('html').getAttribute('data-theme'), theme);
        assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
        assert.ok(await page.locator('.steward-work-steps pre').evaluate(el => {
          const box = el.getBoundingClientRect(); return box.left >= 0 && box.right <= innerWidth && el.scrollWidth <= el.clientWidth;
        }), 'the complete detail wraps inside the visible panel');
        messages.push({ message_id: `answer-${sequence}`, role: 'agent', text: 'Stored authoritative answer', turn_id: `turn-${sequence}` });
        emit(response, 'turn.completed', { response: { message: 'Temporary streamed answer' } }); response.end();
        await page.locator('.steward-chat .row.assistant').getByText('Stored authoritative answer').waitFor();
        assert.equal(await page.locator('.steward-work-steps').count(), 0);
        const dropped = await send('Observe an interrupted transport');
        emit(dropped, 'agent.phase', { label: 'Reading fixture', step });
        await page.locator('[data-steward-progress-bar="steps"]').click();
        await page.locator('[data-work-step="fixture-read"] button').click();
        await page.getByText(step.detail, { exact: true }).waitFor();
        unavailable.add(`turn-${sequence}`); dropped.destroy();
        await page.locator('[data-work-step="fixture-read"]').getByText('结果未确认').waitFor();
        const old = await send('Leave before the next event');
        await page.goto(hub.base + '/');
        emit(old, 'agent.phase', { label: 'OLD_LABEL', step: { ...step, detail: 'OLD_DETAIL' } }); old.end();
        await page.goto(hub.base + '/#/steward'); await box.waitFor();
        assert.equal(await page.locator('.steward-work-steps').count(), 0);
        assert.equal(await page.getByText('OLD_DETAIL').count(), 0);
        await page.locator('.steward-chat .row.assistant').getByText('Stored authoritative answer').waitFor();
      } finally { await context.close(); }
    }
  } finally {
    await browser?.close(); await hub?.stop();
    for (const response of streams.values()) response.end();
    core.closeAllConnections(); await new Promise(resolve => core.close(resolve));
  }
});

test('Slice 5: denoises 16 status lines and renders 24-step compact timeline on mobile and desktop light/dark', { timeout: 120_000 }, async () => {
  let messages = [], sequence = 0, eventId = 0;
  const streams = new Map();
  const core = createServer(async (req, res) => {
    const path = new URL(req.url, 'http://localhost').pathname;
    const json = value => { res.setHeader('Content-Type', 'application/json'); res.end(JSON.stringify(value)); };
    if (path === '/status.json') return json({ run_history: { goals: [] }, served_at: new Date().toISOString() });
    if (path === '/api/chat/sessions') return json({ session_id: 's5-session' });
    if (path === '/api/chat/sessions/s5-session') return json({ messages });
    if (path.endsWith('/turns')) {
      let body = ''; for await (const chunk of req) body += chunk;
      const id = `turn-${++sequence}`;
      messages.push({ message_id: `user-${sequence}`, role: 'user', text: JSON.parse(body).message, turn_id: id });
      return json({ turn_id: id, events_url: `/api/chat/sessions/s5-session/turns/${id}/events` });
    }
    const match = path.match(/\/turns\/(turn-\d+)\/events$/);
    if (match) {
      res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' });
      res.write(': ready\n\n'); streams.set(match[1], res); return;
    }
    res.statusCode = 404; json({ error: 'not_found' });
  });
  core.listen(0, '127.0.0.1'); await once(core, 'listening');
  let hub, browser;
  const emit = (response, kind, payload) => response.write(`id: ${++eventId}\nevent: ${kind}\ndata: ${JSON.stringify({ payload })}\n\n`);
  const shotDir = process.env.LOOCHAT_STEP_SHOTS;
  if (shotDir) await mkdir(shotDir, { recursive: true });

  try {
    hub = await startDaemon({ LOOPX_WORKBENCH_LOOPX_CORE_URL: `http://127.0.0.1:${core.address().port}` });
    browser = await launchBrowser();

    for (const [width, height] of [[390, 844], [1280, 800]]) {
      for (const theme of ['light', 'dark']) {
        messages = [];
        const context = await browser.newContext({ viewport: { width, height }, colorScheme: theme });
        try {
          const page = await context.newPage();
          await page.addInitScript(theme => localStorage.setItem('calli.appearance', JSON.stringify({ mode: theme, palette: 'codex' })), theme);
          await openUi(page, hub);
          await page.goto(hub.base + '/#/steward');

          const box = page.locator('.steward-composer textarea');
          const expected = sequence + 1;
          await box.fill('帮我排查管家实时进度和各 Goal 最新进展');
          await page.locator('.steward-composer .send-btn').click();
          const deadline = Date.now() + 10000;
          while (!streams.has(`turn-${expected}`) && Date.now() < deadline) await new Promise(r => setTimeout(r, 20));
          const stream = streams.get(`turn-${expected}`);
          assert.ok(stream, 'SSE stream opened');

          // 1) Status-only phase: protocol-ack noise filtered, only 1 concise status line rendered.
          for (const label of STATUS_SPAM_16.slice(0, 5)) {
            emit(stream, 'agent.phase', { label });
          }
          const statusOnly = page.locator('[data-steward-progress-bar="status-only"]');
          await statusOnly.waitFor({ timeout: 10000 });
          assert.equal(await statusOnly.innerText(), '正在读取授权范围内的 Goal 状态');
          assert.equal(await page.locator('.steward-steps').count(), 0);
          const statusOnlyHeight = await page.locator('.steward-work-steps').evaluate(el => el.getBoundingClientRect().height);
          assert.ok(statusOnlyHeight < 52, `status-only bar height ${statusOnlyHeight}px must stay < 52px`);

          // 2) Full 16 status spam + 24 realistic steps (collapsed state).
          for (const label of STATUS_SPAM_16.slice(5)) {
            emit(stream, 'agent.phase', { label });
          }
          for (const step of REALISTIC_STEPS_24) {
            emit(stream, 'agent.phase', { label: 'Agent 正在执行命令', step });
          }
          emit(stream, 'agent.phase', { label: 'Agent 返回了处理状态' });

          const trigger = page.locator('[data-steward-progress-bar="steps"]');
          await trigger.waitFor({ timeout: 10000 });
          await page.waitForFunction(() =>
            document.querySelector('[data-steward-progress-bar="steps"]')?.textContent?.includes('已执行 24 步'),
          );

          const collapsedAudit = await page.evaluate(() => {
            const section = document.querySelector('.steward-work-steps');
            const bar = document.querySelector('[data-steward-progress-bar="steps"]');
            return {
              sectionHeight: section?.getBoundingClientRect().height ?? 999,
              barText: bar?.textContent?.trim() ?? '',
              waterfallCount: document.querySelectorAll('.steward-steps').length,
              overflow: document.documentElement.scrollWidth - innerWidth,
            };
          });
          assert.equal(collapsedAudit.waterfallCount, 0, 'zero vertical status waterfall list');
          assert.equal(collapsedAudit.barText, '正在执行命令 · 已执行 24 步 · 1 步失败');
          assert.ok(collapsedAudit.sectionHeight < 52, `collapsed progress height ${collapsedAudit.sectionHeight}px must be < 52px on ${width}px`);
          assert.ok(collapsedAudit.overflow <= 0, `zero horizontal overflow collapsed on ${width}px (${collapsedAudit.overflow}px)`);
          assert.deepEqual(await findSub12pxText(page), [], `zero < 12px UI text collapsed on ${width}px ${theme}`);

          if (shotDir) {
            await page.screenshot({ path: join(shotDir, `after-${width}-${theme}-collapsed.png`) });
          }

          // 3) Expanded compact timeline state.
          await trigger.click();
          const panel = page.locator('[data-steward-steps-panel="true"]');
          await panel.waitFor();

          const expandedAudit = await page.evaluate((longFile) => {
            const panelEl = document.querySelector('[data-steward-steps-panel="true"]');
            const longRow = document.querySelector('[data-work-step="s6"] .steward-work-step-row');
            const failRow = document.querySelector('[data-work-step="s7"]');
            const mgrGroups = [...document.querySelectorAll('[data-work-step-group="tool:manager_read"]')].map(
              el => Number(el.getAttribute('data-work-step-count')),
            );
            return {
              panelHeight: panelEl?.getBoundingClientRect().height ?? 999,
              panelScrollHeight: panelEl?.scrollHeight ?? 0,
              panelText: panelEl?.innerText ?? '',
              olCount: panelEl?.querySelectorAll('ol').length ?? -1,
              codeCount: panelEl?.querySelectorAll('pre').length ?? -1,
              longRowHeight: longRow?.getBoundingClientRect().height ?? 999,
              failText: failRow?.innerText ?? '',
              mgrGroups,
              hasLongFile: (panelEl?.innerText ?? '').includes(longFile.slice(0, 20)),
              overflow: document.documentElement.scrollWidth - innerWidth,
            };
          }, LONG_MD_FILE);

          assert.ok(expandedAudit.panelHeight <= 284, `expanded panel height ${expandedAudit.panelHeight}px capped at <= 280px`);
          assert.ok(expandedAudit.panelScrollHeight > expandedAudit.panelHeight, '24-step panel scrolls internally');
          assert.equal(expandedAudit.olCount, 0, 'no numbered <ol> list');
          assert.equal(expandedAudit.codeCount, 0, 'raw commands collapsed by default');
          assert.doesNotMatch(expandedAudit.panelText, /仅当前实时预览/, 'no liveOnly subtitle');
          assert.doesNotMatch(expandedAudit.panelText, /已结束/, 'no repetitive 已结束 text');
          assert.doesNotMatch(expandedAudit.panelText, /退出码 0/, 'no exit code 0 noise');
          assert.doesNotMatch(expandedAudit.panelText, /rg -n 'Goal/, 'raw rg command hidden before row click');
          assert.match(expandedAudit.panelText, /读取管家状态/);
          assert.match(expandedAudit.panelText, /读取 SKILL\.md/);
          assert.match(expandedAudit.panelText, /检索 Goal 相关内容/);
          assert.match(expandedAudit.panelText, /检查工作区状态/);
          assert.deepEqual(expandedAudit.mgrGroups, [3, 2], 'consecutive loopx_manager_read calls folded as ×3 and ×2');
          assert.ok(expandedAudit.longRowHeight <= 44, `long filename row stays single-line (${expandedAudit.longRowHeight}px)`);
          assert.match(expandedAudit.failText, /失败 · 退出码 1/, 'failed step displays red exit code');
          assert.ok(expandedAudit.overflow <= 0, `zero horizontal overflow expanded on ${width}px (${expandedAudit.overflow}px)`);
          assert.deepEqual(await findSub12pxText(page), [], `zero < 12px UI text expanded on ${width}px ${theme}`);

          if (shotDir) {
            await page.screenshot({ path: join(shotDir, `after-${width}-${theme}-expanded.png`) });
          }

          // 4) Single-step command expansion (visible in viewport) + grouped tool expansion.
          await page.locator('[data-work-step="s5"] button').click();
          await page.locator('[data-work-step="s5"] pre code').waitFor();
          const rgCode = await page.locator('[data-work-step="s5"] pre code').innerText();
          assert.equal(rgCode, "rg -n 'Goal|完成|阻塞|待验收' [local-path]");

          assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'zero horizontal overflow with command expanded');
          assert.ok(await page.locator('[data-work-step="s5"] pre').evaluate(el => {
            const r = el.getBoundingClientRect();
            return r.left >= 0 && r.right <= innerWidth && el.scrollWidth <= el.clientWidth + 1;
          }), 'expanded command code wraps cleanly inside panel');
          assert.deepEqual(await findSub12pxText(page), [], `zero < 12px UI text with command expanded on ${width}px ${theme}`);

          if (shotDir) {
            await page.screenshot({ path: join(shotDir, `after-${width}-${theme}-step-expanded.png`) });
          }

          // Also verify expanding aggregated consecutive loopx_manager_read (×3) reveals all 3 sub-calls cleanly.
          await page.locator('[data-work-step-group="tool:manager_read"]').first().locator('button').click();
          await page.locator('[data-work-step="s1"]').waitFor();
          assert.equal(await page.locator('[data-work-step="s3"]').count(), 1);
          assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'zero horizontal overflow with grouped tool expanded');
          assert.deepEqual(await findSub12pxText(page), [], `zero < 12px UI text with grouped tool expanded on ${width}px ${theme}`);

          stream.end();
        } finally {
          await context.close();
        }
      }
    }
  } finally {
    await browser?.close();
    await hub?.stop();
    for (const response of streams.values()) response.end();
    core.closeAllConnections();
    await new Promise(resolve => core.close(resolve));
  }
});
