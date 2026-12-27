import test from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { once } from 'node:events';
import { mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import { startDaemon, openUi, launchBrowser, api } from '../harness.mjs';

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
        assert.match((await toggle.textContent())?.trim() ?? '', /^处理中 · \d+ 秒\s*· 1 步$/);
        assert.equal(await page.locator('.steward-steps').count(), 0);
        assert.equal(await page.getByText(step.detail, { exact: true }).count(), 0);
        const run = page.locator('.steward-work-steps .run-head');
        assert.equal(await run.getAttribute('aria-expanded'), 'false');
        await run.focus(); await page.keyboard.press('Enter');
        await page.locator('[data-steward-steps-panel="true"]').waitFor();
        // Raw command detail stays collapsed until the user clicks the individual step row.
        assert.equal(await page.getByText(step.detail, { exact: true }).count(), 0);
        assert.equal(await page.getByText('仅当前实时预览').count(), 0);
        await page.locator('[data-work-step="fixture-read"] button').click();
        await page.getByText(step.detail, { exact: true }).waitFor();
        emit(response, 'agent.phase', { label: 'Reading fixture', step: { ...step, state: 'failed', exit_code: 7 } });
        await page.locator('[data-work-step="fixture-read"]').getByText('退出码 7').waitFor();
        assert.equal(await page.locator('[data-work-step]').count(), 1);
        assert.match((await toggle.textContent())?.trim() ?? '', /^处理中 · \d+ 秒\s*· 1 步\s*· 1 步失败$/);
        emit(response, 'agent.phase', { label: 'Processing', step: { id: 'reason', kind: 'reasoning', state: 'running', title: 'UNQUALIFIED_REASON', detail: 'UNQUALIFIED_REASON' } });
        emit(response, 'agent.phase', { label: 'Processing', step });
        await page.locator('[data-work-step="fixture-read"]').getByText('退出码 7').waitFor();
        assert.equal(await page.getByText('UNQUALIFIED_REASON').count(), 0);
        assert.equal(await page.locator('html').getAttribute('data-theme'), theme);
        assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
        assert.ok(await page.locator('.steward-work-steps pre').evaluate(el => {
          const box = el.getBoundingClientRect(); return box.left >= 0 && box.right <= innerWidth && el.scrollWidth <= el.clientWidth;
        }), 'the complete detail wraps inside the visible panel');
        messages.push({
          message_id: `answer-${sequence}`,
          role: 'agent',
          text: 'Stored authoritative answer',
          created_at: '2026-12-08T01:12:00.000Z',
          turn_id: `turn-${sequence}`,
        });
        emit(response, 'turn.completed', { response: { message: 'Temporary streamed answer' } }); response.end();
        await page.locator('.steward-chat .row.assistant').getByText('Stored authoritative answer').waitFor();
        assert.equal(await page.locator('.steward-work-steps:not(.stored-turn-work)').count(), 0);
        assert.equal(await page.locator('[data-stored-turn-work]').last().getAttribute('aria-expanded'), 'false');
        assert.equal(await page.locator('[data-work-step]').count(), 0);
        // Stored assistant message exposes ThreadView-style Copy / Quote / More / Timestamp actions.
        const actionRow = page.locator('.steward-message-actions').last();
        await actionRow.waitFor();
        assert.equal(await actionRow.locator('button').count(), 3);
        assert.equal(await actionRow.locator('time.message-time').count(), 1);
        await actionRow.locator('button').nth(1).click();
        await page.locator('.steward-composer .notes .note-strip').waitFor();
        await page.locator('.steward-composer .notes .quote-remove').click();
        assert.equal(await page.locator('.steward-composer .notes').count(), 0);
        const dropped = await send('Observe an interrupted transport');
        emit(dropped, 'agent.phase', { label: 'Reading fixture', step });
        await run.click();
        await page.locator('[data-work-step="fixture-read"] button').click();
        await page.getByText(step.detail, { exact: true }).waitFor();
        unavailable.add(`turn-${sequence}`); dropped.destroy();
        await toggle.filter({ hasText: '结果未确认' }).waitFor();
        await toggle.click();
        await run.click();
        await page.locator('[data-work-step="fixture-read"]').getByText('结果未确认').waitFor();
        const old = await send('Leave before the next event');
        await page.goto(hub.base + '/');
        emit(old, 'agent.phase', { label: 'OLD_LABEL', step: { ...step, detail: 'OLD_DETAIL' } }); old.end();
        await page.goto(hub.base + '/#/steward'); await box.waitFor();
        assert.equal(await page.locator('.steward-work-steps:not(.stored-turn-work)').count(), 0);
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
        messages = [
          {
            message_id: 'hist-u1',
            role: 'user',
            text: '先看下最近一轮验收摘要',
            created_at: '2026-12-08T01:08:00.000Z',
            turn_id: 'hist-t1',
          },
          {
            message_id: 'hist-a1',
            role: 'agent',
            text: '已完成 `task_0669f0e2-df9` 的核心检查：工作区无阻塞冲突，待验收项已归档到右上角「事项」。',
            created_at: '2026-12-08T01:08:23.000Z',
            turn_id: 'hist-t1',
          },
        ];
        const context = await browser.newContext({ viewport: { width, height }, colorScheme: theme });
        try {
          const page = await context.newPage();
          await page.addInitScript(theme => localStorage.setItem('calli.appearance', JSON.stringify({ mode: theme, palette: 'codex' })), theme);
          await openUi(page, hub);
          await page.goto(hub.base + '/#/steward');

          // Verify prior stored assistant message shows ThreadView-aligned action bar (Copy / Quote / More / Time).
          const histActions = page.locator('.steward-message-actions').first();
          await histActions.waitFor({ timeout: 10000 });
          assert.equal(await histActions.locator('button').count(), 3);
          assert.equal(await histActions.locator('time.message-time').count(), 1);

          // Verify real text selection inside .steward-messages opens SelectionMenu -> 注释 -> NoteMarks + composer .notes tray -> SentNotes.
          await page.evaluate(() => {
            const codeEl = document.querySelector('.steward-messages .row.assistant code');
            if (!codeEl?.firstChild) throw new Error('missing inline code node');
            const range = document.createRange();
            range.selectNodeContents(codeEl.firstChild);
            const sel = window.getSelection();
            sel?.removeAllRanges();
            sel?.addRange(range);
            document.dispatchEvent(new Event('selectionchange'));
          });
          const noteActionBtn = page.locator('.selection-menu button', { hasText: '注释' });
          await noteActionBtn.waitFor({ timeout: 5000 });
          await noteActionBtn.click();
          const commentInput = page.locator('.selection-menu .selection-comment');
          await commentInput.waitFor({ timeout: 5000 });
          await commentInput.fill('需要补充端到端验证结果');
          await commentInput.press('Enter');
          const composerNote = page.locator('.steward-composer .notes .note-strip');
          await composerNote.waitFor({ timeout: 5000 });
          assert.match(await composerNote.innerText(), /task_0669f0e2-df9/);
          assert.match(await composerNote.innerText(), /需要补充端到端验证结果/);
          await page.locator('.note-mark').first().waitFor({ timeout: 5000 });
          assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'zero horizontal overflow with note active');
          assert.deepEqual(await findSub12pxText(page), [], `zero < 12px UI text with note active on ${width}px ${theme}`);
          if (shotDir) {
            await page.screenshot({ path: join(shotDir, `after-${width}-${theme}-notes.png`) });
          }

          const box = page.locator('.steward-composer textarea');
          const expected = sequence + 1;
          await box.fill('帮我排查管家实时进度和各 Goal 最新进展');
          await page.locator('.steward-composer .send-btn').click();
          const deadline = Date.now() + 10000;
          while (!streams.has(`turn-${expected}`) && Date.now() < deadline) await new Promise(r => setTimeout(r, 20));
          const stream = streams.get(`turn-${expected}`);
          assert.ok(stream, 'SSE stream opened');

          // Sent message with note renders collapsible ThreadView SentNotes chip ("1 条注释") cleanly above the user bubble.
          const sentChip = page.locator('.steward-messages .row.user .notes-chip').last();
          await sentChip.waitFor({ timeout: 5000 });
          assert.match(await sentChip.innerText(), /1 条注释/);
          assert.equal(await page.locator('.steward-composer .notes').count(), 0, 'composer notes cleared after send');
          await sentChip.click();
          const sentNotesList = page.locator('.steward-messages .row.user .sent-notes').last();
          await sentNotesList.waitFor({ timeout: 5000 });
          assert.match(await sentNotesList.innerText(), /需要补充端到端验证结果/);
          await sentChip.click();

          // 1) Status-only phase: protocol-ack noise filtered, only 1 concise borderless ThreadView line.
          for (const label of STATUS_SPAM_16.slice(0, 5)) {
            emit(stream, 'agent.phase', { label });
          }
          const statusOnly = page.locator('[data-steward-progress-bar="status-only"]');
          await statusOnly.waitFor({ timeout: 10000 });
          await statusOnly.getByText('正在读取授权范围内的 Goal 状态').waitFor({ timeout: 10000 });
          assert.match(await statusOnly.innerText(), /处理中 · \d+ 秒\s*· 正在读取授权范围内的 Goal 状态/);
          assert.equal(await page.locator('.steward-steps').count(), 0);
          const statusOnlyHeight = await page.locator('.steward-work-steps:not(.stored-turn-work)').evaluate(el => el.getBoundingClientRect().height);
          assert.ok(statusOnlyHeight < 52, `status-only bar height ${statusOnlyHeight}px must stay < 52px`);

          // 2) Full 16 status spam + 24 realistic steps (collapsed ThreadView state).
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
            document.querySelector('[data-steward-progress-bar="steps"]')?.textContent?.includes('24 步'),
          );
          assert.equal(await page.locator('[data-work-step]').count(), 0);
          await trigger.click();

          const collapsedAudit = await page.evaluate(() => {
            const section = document.querySelector('.steward-work-steps:not(.stored-turn-work)');
            const bar = document.querySelector('[data-steward-progress-bar="steps"]');
            const cs = bar ? getComputedStyle(bar) : null;
            return {
              sectionHeight: section?.getBoundingClientRect().height ?? 999,
              barText: bar?.textContent?.trim() ?? '',
              barBg: cs?.backgroundColor ?? '',
              barBorderTop: cs?.borderTopWidth ?? '',
              breathDotCount: document.querySelectorAll('.steward-work-breath-dot').length,
              waterfallCount: document.querySelectorAll('.steward-steps').length,
              overflow: document.documentElement.scrollWidth - innerWidth,
            };
          });
          assert.equal(collapsedAudit.waterfallCount, 0, 'zero vertical status waterfall list');
          assert.equal(collapsedAudit.breathDotCount, 1, 'live borderless bar renders subtle breathing dot');
          assert.equal(collapsedAudit.barBg, 'rgba(0, 0, 0, 0)', 'collapsed progress bar is borderless transparent text');
          assert.equal(collapsedAudit.barBorderTop, '0px', 'collapsed progress bar has zero outer card border');
          assert.match(collapsedAudit.barText, /^处理中 · \d+ 秒\s*· 24 步\s*· 1 步失败$/);
          assert.ok(collapsedAudit.sectionHeight < 52, `collapsed progress height ${collapsedAudit.sectionHeight}px must be < 52px on ${width}px`);
          assert.ok(collapsedAudit.overflow <= 0, `zero horizontal overflow collapsed on ${width}px (${collapsedAudit.overflow}px)`);
          assert.deepEqual(await findSub12pxText(page), [], `zero < 12px UI text collapsed on ${width}px ${theme}`);

          if (shotDir) {
            await page.screenshot({ path: join(shotDir, `after-${width}-${theme}-collapsed.png`) });
          }

          // 3) Expanded ThreadView hairline timeline state (zero card box).
          await trigger.click();
          const panel = page.locator('[data-steward-steps-panel="true"]');
          await panel.waitFor();

          await panel.locator('.run-head').click();
          const expandedAudit = await page.evaluate((longFile) => {
            const bar = document.querySelector('[data-steward-progress-bar="steps"]');
            const panelEl = document.querySelector('[data-steward-steps-panel="true"] .run-body');
            const panelCs = panelEl ? getComputedStyle(panelEl) : null;
            const longRow = document.querySelector('[data-work-step="s6"] .steward-work-step-row');
            const failRow = document.querySelector('[data-work-step="s7"]');
            const mgrGroups = [...document.querySelectorAll('[data-work-step-group="tool:manager_read"]')].map(
              el => Number(el.getAttribute('data-work-step-count')),
            );
            return {
              expandedBarText: bar?.textContent?.trim() ?? '',
              panelHeight: panelEl?.getBoundingClientRect().height ?? 999,
              panelScrollHeight: panelEl?.scrollHeight ?? 0,
              panelBg: panelCs?.backgroundColor ?? '',
              panelBorderTop: panelCs?.borderTopWidth ?? '',
              panelBorderLeft: panelCs?.borderLeftWidth ?? '',
              panelText: panelEl?.innerText ?? '',
              iconCount: panelEl?.querySelectorAll('.steward-step-ico svg').length ?? 0,
              olCount: panelEl?.querySelectorAll('ol').length ?? -1,
              codeCount: panelEl?.querySelectorAll('pre').length ?? -1,
              longRowHeight: longRow?.getBoundingClientRect().height ?? 999,
              failText: failRow?.innerText ?? '',
              mgrGroups,
              hasLongFile: (panelEl?.innerText ?? '').includes(longFile.slice(0, 20)),
              overflow: document.documentElement.scrollWidth - innerWidth,
            };
          }, LONG_MD_FILE);

          assert.match(expandedAudit.expandedBarText, /^处理中 · \d+ 秒\s*· 24 步\s*· 1 步失败$/);
          assert.equal(expandedAudit.panelBg, 'rgba(0, 0, 0, 0)', 'expanded timeline uses transparent ThreadView hairline layout');
          assert.equal(expandedAudit.panelBorderTop, '0px', 'expanded timeline has zero outer card top border');
          assert.notEqual(expandedAudit.panelBorderLeft, '0px', 'expanded timeline has ThreadView left hairline');
          assert.ok(expandedAudit.iconCount >= 18, `renders real ActivityIcon SVGs for grouped rows (${expandedAudit.iconCount})`);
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
          assert.match(expandedAudit.failText, /退出码 1/, 'failed step displays restrained red exit code');
          assert.doesNotMatch(expandedAudit.failText, /失败 · 退出码 1/, 'no redundant 失败 prefix beside exit code');
          assert.ok(expandedAudit.overflow <= 0, `zero horizontal overflow expanded on ${width}px (${expandedAudit.overflow}px)`);
          assert.deepEqual(await findSub12pxText(page), [], `zero < 12px UI text expanded on ${width}px ${theme}`);

          if (shotDir) {
            await page.screenshot({ path: join(shotDir, `after-${width}-${theme}-expanded.png`) });
          }

          // 4) Single-step command expansion (visible in viewport) + grouped tool expansion.
          await page.locator('[data-work-step="s5"] button').click();
          await page.locator('[data-work-step="s5"] pre.step-command code').waitFor();
          const rgCode = await page.locator('[data-work-step="s5"] pre.step-command code').innerText();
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

test('Slice 8: reattaching to active_turn on reopen, instant 0-step bar on send, and foreground recovery across mobile/desktop light/dark', { timeout: 120_000 }, async () => {
  let messages = [];
  let activeTurn = null;
  let sequence = 0;
  let eventId = 0;
  let heldTurnPost;
  const streams = new Map();
  const core = createServer(async (req, res) => {
    const path = new URL(req.url, 'http://localhost').pathname;
    const json = value => { res.setHeader('Content-Type', 'application/json'); res.end(JSON.stringify(value)); };
    if (path === '/status.json') return json({ run_history: { goals: [] }, served_at: new Date().toISOString() });
    if (path === '/api/chat/sessions') return json({ session_id: 's8-session' });
    if (path === '/api/chat/sessions/s8-session') {
      return json({
        session: {
          session_id: 's8-session',
          status: activeTurn ? 'busy' : 'ready',
          active_turn_id: activeTurn ? activeTurn.turn_id : null,
        },
        messages,
        active_turn: activeTurn,
      });
    }
    if (path.endsWith('/turns')) {
      let body = ''; for await (const chunk of req) body += chunk;
      const text = JSON.parse(body).message;
      const id = `turn-${++sequence}`;
      const finishPost = () => {
        messages.push({ message_id: `user-${sequence}`, role: 'user', text, turn_id: id });
        activeTurn = { turn_id: id, status: 'running', started_at: new Date().toISOString() };
        json({ turn_id: id, events_url: `/api/chat/sessions/s8-session/turns/${id}/events` });
      };
      if (heldTurnPost) {
        heldTurnPost.resolve(finishPost);
        heldTurnPost = undefined;
        return;
      }
      return finishPost();
    }
    const match = path.match(/\/turns\/([^/]+)\/events$/);
    if (match) {
      res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' });
      res.write(': ready\n\n');
      streams.set(match[1], res);
      return;
    }
    res.statusCode = 404; json({ error: 'not_found' });
  });
  core.listen(0, '127.0.0.1'); await once(core, 'listening');

  let hub, browser;
  const emit = (response, kind, payload) => response.write(`id: ${++eventId}\nevent: ${kind}\ndata: ${JSON.stringify({ payload })}\n\n`);
  const waitForStream = async (turnId) => {
    const deadline = Date.now() + 10000;
    while (!streams.has(turnId) && Date.now() < deadline) await new Promise(r => setTimeout(r, 20));
    assert.ok(streams.has(turnId), `expected SSE stream for ${turnId}`);
    return streams.get(turnId);
  };
  const shotDir = process.env.LOOCHAT_S8_SHOTS;
  if (shotDir) await mkdir(shotDir, { recursive: true });

  try {
    hub = await startDaemon({
      LOOPX_WORKBENCH_LOOPX_CORE_URL: `http://127.0.0.1:${core.address().port}`,
      ...(process.env.LOOCHAT_S8_WEB_DIR ? { LOOPX_WORKBENCH_WEB_DIR: process.env.LOOCHAT_S8_WEB_DIR } : {}),
    });
    browser = await launchBrowser();

    for (const [width, height] of [[390, 844], [1280, 800]]) {
      for (const theme of ['light', 'dark']) {
        streams.clear();
        const reattachId = `turn-reattach-${++sequence}`;
        messages = [{ message_id: `u-${sequence}`, role: 'user', text: '报告一下所有 goal 进度', turn_id: reattachId }];
        activeTurn = {
          turn_id: reattachId,
          status: 'running',
          started_at: new Date(Date.now() - 18_200).toISOString(),
        };

        const context = await browser.newContext({ viewport: { width, height }, colorScheme: theme });
        try {
          const page = await context.newPage();
          await page.addInitScript(t => localStorage.setItem('calli.appearance', JSON.stringify({ mode: t, palette: 'codex' })), theme);
          await openUi(page, hub);
          await page.goto(hub.base + '/#/steward');

          // 1) Reopen with active_turn already running on Core -> auto-reattach SSE, show 0-step bar + elapsed + stop button.
          const stream = await waitForStream(reattachId);
          await page.locator('.steward-composer .send-btn.stop').waitFor({ timeout: 10000 });
          const zeroStepBar = page.locator('[data-steward-progress-bar="status-only"]');
          await zeroStepBar.waitFor({ timeout: 10000 });
          const zeroText = (await zeroStepBar.textContent())?.trim() ?? '';
          assert.match(zeroText, /^正在思考… · 1[89] 秒$/);
          const zeroHeight = await page.locator('.steward-work-steps:not(.stored-turn-work)').evaluate(el => el.getBoundingClientRect().height);
          assert.ok(zeroHeight < 52, `reattached 0-step bar height ${zeroHeight}px must stay < 52px`);

          // Replay realistic Goal progress steps and verify ThreadView-aligned borderless bar + left hairline expanded timeline.
          emit(stream, 'agent.phase', {
            label: '正在读取 Goal 状态',
            step: { id: 'g1', kind: 'tool', state: 'completed', title: 'loopx · loopx_manager_read', detail: '{"scope":"goals"}' },
          });
          emit(stream, 'agent.phase', {
            label: '正在读取 Goal 状态',
            step: { id: 'g2', kind: 'tool', state: 'completed', title: 'loopx · loopx_manager_read', detail: '{"scope":"todos"}' },
          });
          emit(stream, 'agent.phase', {
            label: '正在读取 Goal 状态',
            step: { id: 'g3', kind: 'command', verb: 'read', state: 'completed', title: 'SKILL.md', detail: 'cat [local-path]/SKILL.md', exit_code: 0 },
          });
          emit(stream, 'agent.phase', {
            label: '正在读取 Goal 状态',
            step: { id: 'g4', kind: 'command', verb: 'run', state: 'running', title: 'git status --short --branch', detail: 'git status --short --branch' },
          });

          const stepsBar = page.locator('[data-steward-progress-bar="steps"]');
          await stepsBar.waitFor({ timeout: 10000 });
          await page.waitForFunction(() =>
            document.querySelector('[data-steward-progress-bar="steps"]')?.textContent?.includes('4 步'),
          );
          assert.equal(await page.locator('[data-work-step]').count(), 0);
          await stepsBar.click();
          const stepsBarText = (await stepsBar.textContent())?.trim() ?? '';
          assert.match(stepsBarText, /^处理中 · (?:1[89]|2\d) 秒\s*· 4 步$/);
          const barHeight = await page.locator('.steward-work-steps:not(.stored-turn-work)').evaluate(el => el.getBoundingClientRect().height);
          assert.ok(barHeight < 52, `steps bar height ${barHeight}px must stay < 52px`);
          assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'zero horizontal overflow collapsed');
          assert.deepEqual(await findSub12pxText(page), [], `zero < 12px UI text collapsed (${width} ${theme})`);

          if (shotDir) {
            await page.screenshot({ path: join(shotDir, `steward-reattach-collapsed-${width}-${theme}.png`) });
          }

          await stepsBar.click();
          await page.locator('[data-steward-steps-panel="true"]').waitFor();
          assert.match((await stepsBar.textContent())?.trim() ?? '', /^处理中 · (?:1[89]|2\d) 秒\s*· 4 步$/);
          assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'zero horizontal overflow expanded');
          assert.deepEqual(await findSub12pxText(page), [], `zero < 12px UI text expanded (${width} ${theme})`);
          if (shotDir) {
            await page.screenshot({ path: join(shotDir, `steward-reattach-expanded-${width}-${theme}.png`) });
          }

          // Complete reattached turn -> progress bar clears, stop reverts to send, stored answer renders (no fork/handoff).
          activeTurn = null;
          messages.push({
            message_id: `a-${sequence}`,
            role: 'agent',
            text: '所有 Goal 进度汇总：2 个推进中，0 个阻塞。',
            created_at: '2026-12-08T01:12:00.000Z',
            turn_id: reattachId,
          });
          emit(stream, 'turn.completed', { response: { message: 'Temporary streamed summary' } });
          stream.end();
          await page.locator('.steward-chat .row.assistant').getByText('所有 Goal 进度汇总：2 个推进中，0 个阻塞。').waitFor({ timeout: 10000 });
          assert.equal(await page.locator('.steward-work-steps:not(.stored-turn-work)').count(), 0);
          assert.equal(await page.locator('.steward-composer .send-btn.stop').count(), 0);
          assert.equal(await page.locator('.steward-message-actions button[aria-label="分叉"]').count(), 0);

          // 2) Instant 0-step progress bar during sending (POST pending) -> streaming (0 SSE events yet).
          const pending = heldTurnPost = Promise.withResolvers();
          const nextTurnId = `turn-${sequence + 1}`;
          await page.locator('.steward-composer textarea').fill('检查一下待审批事项');
          await page.locator('.steward-composer .send-btn').click();

          const sendingBar = page.locator('[data-steward-progress-bar="status-only"][data-turn-state="sending"]');
          await sendingBar.waitFor({ timeout: 10000 });
          assert.match((await sendingBar.textContent())?.trim() ?? '', /^正在发送给管家…/);
          const sendingHeight = await page.locator('.steward-work-steps:not(.stored-turn-work)').evaluate(el => el.getBoundingClientRect().height);
          assert.ok(sendingHeight < 52, `sending bar height ${sendingHeight}px must stay < 52px`);
          if (shotDir && theme === 'light') {
            await page.screenshot({ path: join(shotDir, `steward-sending-0step-${width}-${theme}.png`) });
          }

          // Rendering the sending bar can precede the server receiving the POST.
          const releaseTurnPost = await pending.promise;
          releaseTurnPost();
          const secondStream = await waitForStream(nextTurnId);
          const thinkingBar = page.locator('[data-steward-progress-bar="status-only"][data-turn-state="streaming"]');
          await thinkingBar.waitFor({ timeout: 10000 });
          assert.match((await thinkingBar.textContent())?.trim() ?? '', /^正在思考…/);
          await page.locator('.steward-composer .send-btn.stop').waitFor({ timeout: 10000 });

          activeTurn = null;
          messages.push({ message_id: `a-${sequence}`, role: 'agent', text: '当前无待审批阻塞项。', turn_id: nextTurnId });
          emit(secondStream, 'turn.completed', {});
          secondStream.end();
          await page.locator('.steward-chat .row.assistant').getByText('当前无待审批阻塞项。').waitFor({ timeout: 10000 });

          // 3) Foreground recovery via window focus when another device started a turn while idle.
          const bgTurnId = `turn-bg-${++sequence}`;
          messages.push({ message_id: `u-${sequence}`, role: 'user', text: '手机端触发的后台巡检', turn_id: bgTurnId });
          activeTurn = { turn_id: bgTurnId, status: 'running', started_at: new Date(Date.now() - 4000).toISOString() };
          await new Promise(r => setTimeout(r, 1100));
          await page.evaluate(() => window.dispatchEvent(new Event('focus')));
          const bgStream = await waitForStream(bgTurnId);
          await page.locator('.steward-composer .send-btn.stop').waitFor({ timeout: 10000 });
          await page.locator('[data-steward-progress-bar="status-only"]').waitFor({ timeout: 10000 });
          activeTurn = null;
          messages.push({ message_id: `a-${sequence}`, role: 'agent', text: '后台巡检完成。', turn_id: bgTurnId });
          emit(bgStream, 'turn.completed', {});
          bgStream.end();
          await page.locator('.steward-chat .row.assistant').getByText('后台巡检完成。').waitFor({ timeout: 10000 });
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

test('Slice 8: Goal main conversation hides fork/handoff/assistant in message bar and menus while ordinary coding threads keep them', { timeout: 120_000 }, async () => {
  let hub, browser;
  const shotDir = process.env.LOOCHAT_S8_SHOTS;
  if (shotDir) await mkdir(shotDir, { recursive: true });

  try {
    hub = await startDaemon({
      FAKE_PI_VISIBLE_ECHO: '1',
      ...(process.env.LOOCHAT_S8_WEB_DIR ? { LOOPX_WORKBENCH_WEB_DIR: process.env.LOOCHAT_S8_WEB_DIR } : {}),
    });
    browser = await launchBrowser();

    const createReadyThread = async (title, prompt) => {
      const made = await api(hub, '/api/threads', {
        method: 'POST',
        body: JSON.stringify({ agent: 'pi', cwd: hub.workdir, title }),
      });
      assert.equal(made.status, 201);
      const thread = await made.json();
      const sent = await api(hub, `/api/threads/${thread.id}/turns`, {
        method: 'POST',
        body: JSON.stringify({ text: prompt }),
      });
      assert.equal(sent.status, 202);
      const deadline = Date.now() + 15000;
      while (Date.now() < deadline) {
        const current = await (await api(hub, `/api/threads/${thread.id}`)).json();
        if (current.status === 'idle') return current;
        await new Promise(r => setTimeout(r, 80));
      }
      throw new Error(`thread ${thread.id} did not settle to idle`);
    };

    const goalMainThread = await createReadyThread('Release readiness goal', '汇总本次发布准备状态。');
    // Ordinary coding thread deliberately includes steward/goal words in its title to prove typed binding only.
    const ordinaryThread = await createReadyThread('LoopX 管家 Goal 调试子线程', '检查工作树改动与单测结果。');

    const enrichGoalBinding = (item) =>
      item && item.id === goalMainThread.id
        ? {
            ...item,
            loopxInfo: {
              goalId: 'goal-s8-demo',
              goalTitle: 'Release readiness goal',
              basis: 'workbench',
              source: 'launch',
            },
          }
        : item;

    for (const [width, height] of [[390, 844], [1280, 800]]) {
      for (const theme of ['light', 'dark']) {
        const context = await browser.newContext({ viewport: { width, height }, colorScheme: theme });
        try {
          const page = await context.newPage();
          await page.addInitScript(t => localStorage.setItem('calli.appearance', JSON.stringify({ mode: t, palette: 'codex' })), theme);

          // Enrich only the Goal main conversation thread with its typed LoopX Goal binding
          // across both list/detail GET and mark-read PATCH responses (matching daemon sessionInfo()).
          await page.route('**/api/threads**', async (route) => {
            const url = new URL(route.request().url());
            const method = route.request().method();
            if ((method !== 'GET' && method !== 'PATCH') || !/^\/api\/threads(?:\/[^/]+)?$/.test(url.pathname)) {
              return route.continue();
            }
            const res = await route.fetch();
            const ct = res.headers()['content-type'] ?? '';
            if (!ct.includes('application/json')) return route.fulfill({ response: res });
            const body = await res.json();
            const patched = Array.isArray(body)
              ? body.map(enrichGoalBinding)
              : body && Array.isArray(body.threads)
                ? { ...body, threads: body.threads.map(enrichGoalBinding) }
                : enrichGoalBinding(body);
            await route.fulfill({ response: res, json: patched });
          });

          await openUi(page, hub);

          // 1) Goal main conversation: zero fork/handoff/assistant buttons in action bar, message More menu, and header "..." menu.
          await page.goto(`${hub.base}/#/thread/${goalMainThread.id}`);
          await page.locator('.topbar-title').filter({ hasText: 'Release readiness goal' }).waitFor({ timeout: 10000 });
          const goalActions = page.locator('.row.message-actions').last();
          await goalActions.waitFor({ timeout: 10000 });
          assert.equal(await goalActions.locator('button[aria-label="分叉"]').count(), 0, 'Goal main chat hides fork button');
          assert.equal(await goalActions.locator('button[aria-label="交给助手"]').count(), 0, 'Goal main chat hides hand-to-assistant button');
          assert.equal(await goalActions.locator('button[aria-label="复制回答"]').count(), 1, 'Goal main chat keeps copy');
          assert.equal(await goalActions.locator('button[aria-label="引用整条回复"]').count(), 1, 'Goal main chat keeps quote');
          assert.equal(await goalActions.locator('button[aria-label="作为上下文"]').count(), 1, 'Goal main chat keeps context');
          assert.equal(await goalActions.locator('time.message-time').count(), 1, 'Goal main chat keeps timestamp');

          // Open message More popover -> verify no handoff/assistant entries.
          await goalActions.locator('button[aria-label="更多消息操作"]').click();
          const goalMsgMenu = page.locator('[role="menu"]').last();
          await goalMsgMenu.waitFor();
          assert.equal(await goalMsgMenu.getByRole('menuitem', { name: '接力继续' }).count(), 0);
          assert.equal(await goalMsgMenu.getByRole('menuitem', { name: '交给助手' }).count(), 0);
          await page.keyboard.press('Escape');

          // Open topbar "..." page menu -> verify no fork/handoff, while Rename/Pin/Archive stay.
          await page.locator('.topbar-more').click();
          const goalPageMenu = page.locator('[role="menu"]').last();
          await goalPageMenu.waitFor();
          assert.equal(await goalPageMenu.getByRole('menuitem', { name: '分叉' }).count(), 0, 'Goal main page menu hides fork');
          assert.equal(await goalPageMenu.getByRole('menuitem', { name: '接力继续' }).count(), 0, 'Goal main page menu hides handoff');
          assert.equal(await goalPageMenu.getByRole('menuitem', { name: '重命名' }).count(), 1, 'Goal main page menu keeps rename');
          assert.equal(await goalPageMenu.getByRole('menuitem', { name: '归档' }).count(), 1, 'Goal main page menu keeps archive');
          if (shotDir) {
            await page.screenshot({ path: join(shotDir, `goal-main-actions-${width}-${theme}.png`) });
          }
          await page.keyboard.press('Escape');

          // 2) Ordinary coding thread (with Goal/steward lookalike title): keeps fork, handoff, and hand-to-assistant intact.
          await page.goto(`${hub.base}/#/thread/${ordinaryThread.id}`);
          await page.locator('.topbar-title').filter({ hasText: 'LoopX 管家 Goal 调试子线程' }).waitFor({ timeout: 10000 });
          const ordActions = page.locator('.row.message-actions').last();
          await ordActions.waitFor({ timeout: 10000 });
          assert.equal(await ordActions.locator('button[aria-label="分叉"]').count(), 1, 'Ordinary coding thread keeps fork button');
          assert.equal(await ordActions.locator('button[aria-label="交给助手"]').count(), 1, 'Ordinary coding thread keeps hand-to-assistant button');

          await ordActions.locator('button[aria-label="更多消息操作"]').click();
          const ordMsgMenu = page.locator('[role="menu"]').last();
          await ordMsgMenu.waitFor();
          assert.equal(await ordMsgMenu.getByRole('menuitem', { name: '接力继续' }).count(), 1, 'Ordinary message menu keeps handoff');
          assert.equal(await ordMsgMenu.getByRole('menuitem', { name: '交给助手' }).count(), 1, 'Ordinary message menu keeps assistant');
          await page.keyboard.press('Escape');

          await page.locator('.topbar-more').click();
          const ordPageMenu = page.locator('[role="menu"]').last();
          await ordPageMenu.waitFor();
          assert.equal(await ordPageMenu.getByRole('menuitem', { name: '分叉' }).count(), 1, 'Ordinary page menu keeps fork');
          assert.equal(await ordPageMenu.getByRole('menuitem', { name: '接力继续' }).count(), 1, 'Ordinary page menu keeps handoff');
          if (shotDir && theme === 'light') {
            await page.screenshot({ path: join(shotDir, `ordinary-thread-actions-${width}-${theme}.png`) });
          }
          await page.keyboard.press('Escape');
        } finally {
          await context.close();
        }
      }
    }
  } finally {
    await browser?.close();
    await hub?.stop();
  }
});
