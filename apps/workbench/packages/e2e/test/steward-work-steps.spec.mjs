import test from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { once } from 'node:events';
import { mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import { startDaemon, openUi, launchBrowser } from '../harness.mjs';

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
      if (unavailable.has(match[1])) { res.statusCode = 502; return json({error: 'synthetic_stream_unavailable'}); }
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
    for (const width of [1280, 390]) for (const theme of ['light', 'dark']) {
      messages = [];
      const context = await browser.newContext({ viewport: { width, height: 844 }, colorScheme: theme });
      try {
        const page = await context.newPage();
        await page.addInitScript(theme => localStorage.setItem('calli.appearance', JSON.stringify({mode: theme, palette: 'codex'})), theme);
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
        const toggle = page.getByRole('button', { name: '执行详情（1）', exact: true });
        await toggle.waitFor({ timeout: 10000 });
        assert.equal(await page.getByText(step.detail, { exact: true }).count(), 0);
        await toggle.focus(); await page.keyboard.press('Enter');
        await page.getByText(step.detail, { exact: true }).waitFor();
        emit(response, 'agent.phase', { label: 'Reading fixture', step: { ...step, state: 'failed', exit_code: 7 } });
        await page.locator('[data-work-step="fixture-read"]').getByText('失败 · 退出码 7').waitFor();
        assert.equal(await page.locator('[data-work-step]').count(), 1);
        await page.getByRole('button', {name: '执行详情（1） · 1 步失败', exact: true}).waitFor();
        emit(response, 'agent.phase', { label: 'Processing', step: { id: 'reason', kind: 'reasoning', state: 'running', title: 'UNQUALIFIED_REASON', detail: 'UNQUALIFIED_REASON' } });
        emit(response, 'agent.phase', { label: 'Processing', step });
        await page.locator('[data-work-step="fixture-read"]').getByText('失败 · 退出码 7').waitFor();
        assert.equal(await page.getByText('UNQUALIFIED_REASON').count(), 0);
        assert.equal(await page.locator('html').getAttribute('data-theme'), theme);
        assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
        assert.ok(await page.locator('.steward-work-steps pre').evaluate(el => {
          const box = el.getBoundingClientRect(); return box.left >= 0 && box.right <= innerWidth && el.scrollWidth <= el.clientWidth;
        }), 'the complete detail wraps inside the visible panel');
        if (process.env.LOOCHAT_STEP_SHOTS) {
          await mkdir(process.env.LOOCHAT_STEP_SHOTS, { recursive: true });
          await page.screenshot({ path: join(process.env.LOOCHAT_STEP_SHOTS, `steps-${width}-${theme}.png`), fullPage: true });
        }
        messages.push({ message_id: `answer-${sequence}`, role: 'agent', text: 'Stored authoritative answer', turn_id: `turn-${sequence}` });
        emit(response, 'turn.completed', { response: { message: 'Temporary streamed answer' } }); response.end();
        await page.locator('.steward-chat .row.assistant').getByText('Stored authoritative answer').waitFor();
        assert.equal(await page.locator('.steward-work-steps').count(), 0);
        const dropped = await send('Observe an interrupted transport');
        emit(dropped, 'agent.phase', {label: 'Reading fixture', step});
        await page.getByRole('button', {name: '执行详情（1）', exact: true}).click();
        await page.getByText(step.detail, {exact: true}).waitFor();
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
