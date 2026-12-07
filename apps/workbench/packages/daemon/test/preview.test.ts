import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createServer } from 'node:http';
import { AgentRegistry, defaultInstances } from '../src/agents.js';
import { AttachmentStore } from '../src/attachments.js';
import { createHttpServer } from '../src/http.js';
import {
  MAX_BYTES,
  PREVIEW_COOKIE,
  REPORT_PREVIEW_CSP,
  checkGrant,
  makeGrant,
  reportPreviewScope,
} from '../src/preview.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';

import type { AddressInfo } from 'node:net';

const SECRET = 'test-token-0123456789';

test('a grant opens one thread\u2019s files until it expires', () => {
  const { value } = makeGrant(SECRET, 't1', 1_000_000);
  checkGrant(SECRET, 't1', value, 1_000_000 + 60_000);
  // Another thread, another secret, a mangled value, or past its expiry: refused.
  assert.throws(() => checkGrant(SECRET, 't2', value, 1_000_000 + 60_000));
  assert.throws(() => checkGrant('another-secret', 't1', value, 1_000_000 + 60_000));
  assert.throws(() => checkGrant(SECRET, 't1', `${value}x`, 1_000_000 + 60_000));
  assert.throws(() => checkGrant(SECRET, 't1', value, 1_000_000 + 31 * 60_000));
  assert.throws(() => checkGrant(SECRET, 't1', undefined, 0));
});

test('the route serves a page and its assets to the cookie, and nothing else', async (t) => {
  const workdir = mkdtempSync(join(tmpdir(), 'loochat-preview-'));
  const dataDir = mkdtempSync(join(tmpdir(), 'loochat-preview-data-'));
  t.after(() => {
    rmSync(workdir, { recursive: true, force: true });
    rmSync(dataDir, { recursive: true, force: true });
  });
  mkdirSync(join(workdir, 'site'));
  writeFileSync(join(workdir, 'site', 'index.html'), '<!doctype html><p>大象自行车</p>');
  writeFileSync(join(workdir, 'site', 'bike.svg'), '<svg xmlns="http://www.w3.org/2000/svg"/>');
  writeFileSync(join(workdir, 'secret.txt'), 'outside the site folder, but still the thread');

  const store = new Store(dataDir);
  const registry = new AgentRegistry(
    defaultInstances({ claudeCommand: ['true'], piCommand: ['true'], agyCommand: ['true'], traexCommand: ['true'], codexCommand: ['true'] }),
    null,
  );
  const manager = new ThreadManager(store, registry.adapters, [workdir], new AttachmentStore(dataDir));
  const server = createHttpServer({ manager, registry, token: SECRET, webDir: null, version: 'test', previewPort: 9999 });
  await new Promise<void>((r) => server.listen(0, '127.0.0.1', r));
  t.after(() => server.close());
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  const auth = { Authorization: `Bearer ${SECRET}`, 'Content-Type': 'application/json' };

  const thread = (await (await fetch(`${base}/api/threads`, { method: 'POST', headers: auth, body: JSON.stringify({ agent: 'pi', cwd: workdir }) })).json()) as { id: string };

  // A link carries the grant as a cookie, and points at the preview port.
  const linkRes = await fetch(`${base}/api/threads/${thread.id}/preview-link?path=${encodeURIComponent(join(workdir, 'site/index.html'))}`, { headers: auth });
  const link = (await linkRes.json()) as { url: string };
  const setCookie = linkRes.headers.get('set-cookie') ?? '';
  const cookie = setCookie.split(';')[0];
  assert.match(cookie, new RegExp(`^${PREVIEW_COOKIE}=`));
  assert.match(setCookie, new RegExp(`Path=/api/threads/${thread.id}/files`));
  assert.match(setCookie, /HttpOnly/);
  assert.match(link.url, new RegExp(`^http://127\.0\.0\.1:9999/api/threads/${thread.id}/files/site/index\.html$`));

  // The file the page starts from, then the asset it references: both open with the cookie alone.
  const pagePath = new URL(link.url).pathname;
  const page = await fetch(`${base}${pagePath}`, { headers: { Cookie: cookie } });
  assert.equal(page.status, 200);
  // Legacy cookie name from before the rename is still accepted.
  const legacyCookie = cookie.replace(/^[^=]+=/, 'loochat-preview=');
  assert.equal((await fetch(`${base}${pagePath}`, { headers: { Cookie: legacyCookie } })).status, 200);
  assert.equal(page.headers.get('content-type'), 'text/html; charset=utf-8');
  assert.equal(page.headers.get('cache-control'), 'no-store');
  assert.match(await page.text(), /大象自行车/);
  const asset = await fetch(`${base}/api/threads/${thread.id}/files/site/bike.svg`, { headers: { Cookie: cookie } });
  assert.equal(asset.status, 200);
  assert.equal(asset.headers.get('content-type'), 'image/svg+xml');

  // Without the cookie, with the wrong thread's cookie, or for a path that walks out: nothing.
  assert.equal((await fetch(`${base}${pagePath}`)).status, 403);
  const otherThread = makeGrant(SECRET, 'not-this-thread').value;
  assert.equal(
    (await fetch(`${base}${pagePath}`, { headers: { Cookie: `${PREVIEW_COOKIE}=${otherThread}` } })).status,
    403,
  );
  const forged = (await fetch(`${base}/api/threads/${thread.id}/preview-link?path=${encodeURIComponent('../../etc/passwd')}`, { headers: auth })).status;
  assert.equal(forged, 404);
  const missing = (await fetch(`${base}/api/threads/${thread.id}/preview-link?path=site/nope.html`, { headers: auth })).status;
  assert.equal(missing, 404);
});

test('isolated-origin report sandbox serves verified HTML with strict CSP, fails closed on bad cookies/limits, and exposes no Core routes', async (t) => {
  const dataDir = mkdtempSync(join(tmpdir(), 'loochat-report-preview-'));
  t.after(() => rmSync(dataDir, { recursive: true, force: true }));

  let mode: 'ok' | 'missing_html' | 'oversized' = 'ok';
  let coreHits = 0;
  const mockCore = createServer((req, res) => {
    coreHits += 1;
    const reqUrl = new URL(req.url ?? '/', 'http://127.0.0.1');
    if (reqUrl.pathname === '/api/chat/report-reviews/todo_rep1' && reqUrl.searchParams.get('goal_id') === 'goal-alpha') {
      const html = mode === 'oversized'
        ? `<!doctype html><p>${'x'.repeat(MAX_BYTES + 64)}</p>`
        : '<!doctype html><html><body><h1>战报正文</h1><script>window.__ok=1;</script></body></html>';
      const artifacts = mode === 'missing_html'
        ? [{ renderer_kind: 'markdown', renderer_id: 'markdown_v0', content: '# Only markdown' }]
        : [{ renderer_kind: 'html', renderer_id: 'html_artifact_v0', content: html }];
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: true, goal_id: 'goal-alpha', artifacts }));
      return;
    }
    res.writeHead(404, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ error: 'not found' }));
  });
  await new Promise<void>((r) => mockCore.listen(0, '127.0.0.1', r));
  t.after(() => mockCore.close());
  const coreUrl = new URL(`http://127.0.0.1:${(mockCore.address() as AddressInfo).port}`);

  const store = new Store(dataDir);
  const registry = new AgentRegistry(
    defaultInstances({ claudeCommand: ['true'], piCommand: ['true'], agyCommand: ['true'], traexCommand: ['true'], codexCommand: ['true'] }),
    null,
  );
  const manager = new ThreadManager(store, registry.adapters, [dataDir], new AttachmentStore(dataDir));

  // Separate app server & isolated preview server, mirroring daemon index.ts.
  const previewServer = createHttpServer({ manager, registry, token: SECRET, webDir: null, version: 'test', previewPort: 1, coreUrl });
  await new Promise<void>((r) => previewServer.listen(0, '127.0.0.1', r));
  t.after(() => previewServer.close());
  const previewPort = (previewServer.address() as AddressInfo).port;
  const previewOrigin = `http://127.0.0.1:${previewPort}`;

  const appServer = createHttpServer({ manager, registry, token: SECRET, webDir: null, version: 'test', previewPort, coreUrl });
  await new Promise<void>((r) => appServer.listen(0, '127.0.0.1', r));
  t.after(() => appServer.close());
  const appBase = `http://127.0.0.1:${(appServer.address() as AddressInfo).port}`;
  const auth = { Authorization: `Bearer ${SECRET}` };

  // Unauthenticated app link fails 401; bad segment ids fail 400.
  assert.equal((await fetch(`${appBase}/api/loopx/report-preview-link?goal_id=goal-alpha&todo_id=todo_rep1`)).status, 401);
  assert.equal((await fetch(`${appBase}/api/loopx/report-preview-link?goal_id=..&todo_id=todo_rep1`, { headers: auth })).status, 400);

  // Issue cookie + isolated preview URL from app port.
  const linkRes = await fetch(`${appBase}/api/loopx/report-preview-link?goal_id=goal-alpha&todo_id=todo_rep1`, { headers: auth });
  assert.equal(linkRes.status, 200);
  const link = (await linkRes.json()) as { url: string };
  assert.equal(link.url, `${previewOrigin}/api/loopx/report-preview/goal-alpha/todo_rep1`);
  const setCookie = linkRes.headers.get('set-cookie') ?? '';
  const cookie = setCookie.split(';')[0];
  assert.match(cookie, new RegExp(`^${PREVIEW_COOKIE}=`));
  assert.match(setCookie, /Path=\/api\/loopx\/report-preview\/goal-alpha\/todo_rep1/);
  assert.match(setCookie, /HttpOnly/);
  assert.match(setCookie, /SameSite=Lax/);
  assert.equal(coreHits, 0, 'issuing preview link must not fetch or mutate Core');

  // Missing, expired, or wrong-scope cookies fail 403 BEFORE touching Core.
  const targetPath = new URL(link.url).pathname;
  assert.equal((await fetch(`${previewOrigin}${targetPath}`)).status, 403);
  const wrongTodo = makeGrant(SECRET, reportPreviewScope('goal-alpha', 'todo_other')).value;
  assert.equal((await fetch(`${previewOrigin}${targetPath}`, { headers: { Cookie: `${PREVIEW_COOKIE}=${wrongTodo}` } })).status, 403);
  const expired = makeGrant(SECRET, reportPreviewScope('goal-alpha', 'todo_rep1'), 1_000_000).value;
  assert.equal((await fetch(`${previewOrigin}${targetPath}`, { headers: { Cookie: `${PREVIEW_COOKIE}=${expired}` } })).status, 403);
  assert.equal(coreHits, 0, 'invalid/missing cookies must reject before hitting Core');

  // Unauthenticated non-signed Core routes on previewOrigin stay 401.
  assert.equal((await fetch(`${previewOrigin}/api/loopx/status.json`)).status, 401);
  assert.equal((await fetch(`${previewOrigin}/api/loopx/api/chat/report-reviews?goal_id=goal-alpha`)).status, 401);

  // Valid cookie serves HTML with strict CSP and NO preview-bridge.js.
  const okRes = await fetch(link.url, { headers: { Cookie: cookie } });
  assert.equal(okRes.status, 200);
  assert.equal(okRes.headers.get('content-type'), 'text/html; charset=utf-8');
  assert.equal(okRes.headers.get('x-content-type-options'), 'nosniff');
  assert.equal(okRes.headers.get('cache-control'), 'no-store');
  assert.equal(okRes.headers.get('content-security-policy'), REPORT_PREVIEW_CSP);
  const htmlBody = await okRes.text();
  assert.match(htmlBody, /战报正文/);
  assert.doesNotMatch(htmlBody, /preview-bridge\.js/);
  assert.equal(coreHits, 1);

  // Missing HTML artifact -> 404; oversized HTML -> 413.
  mode = 'missing_html';
  assert.equal((await fetch(link.url, { headers: { Cookie: cookie } })).status, 404);
  mode = 'oversized';
  assert.equal((await fetch(link.url, { headers: { Cookie: cookie } })).status, 413);

  // Unavailable previewPort -> 503.
  const noPreviewServer = createHttpServer({ manager, registry, token: SECRET, webDir: null, version: 'test', previewPort: null, coreUrl });
  await new Promise<void>((r) => noPreviewServer.listen(0, '127.0.0.1', r));
  t.after(() => noPreviewServer.close());
  const noPreviewBase = `http://127.0.0.1:${(noPreviewServer.address() as AddressInfo).port}`;
  assert.equal((await fetch(`${noPreviewBase}/api/loopx/report-preview-link?goal_id=goal-alpha&todo_id=todo_rep1`, { headers: auth })).status, 503);
});

test('preview-link authorizes .local playground HTML in a secondary project root and explicitly referenced single HTML outside browseRoots', async (t) => {
  const projectRoot = mkdtempSync(join(tmpdir(), 'loochat-preview-proj-'));
  const worktreeDir = mkdtempSync(join(tmpdir(), 'loochat-preview-wt-'));
  const externalDir = mkdtempSync(join(tmpdir(), 'loochat-preview-ext-'));
  const dataDir = mkdtempSync(join(tmpdir(), 'loochat-preview-data2-'));
  t.after(() => {
    rmSync(projectRoot, { recursive: true, force: true });
    rmSync(worktreeDir, { recursive: true, force: true });
    rmSync(externalDir, { recursive: true, force: true });
    rmSync(dataDir, { recursive: true, force: true });
  });

  mkdirSync(join(projectRoot, '.local', 'playground'), { recursive: true });
  const playgroundHtml = join(projectRoot, '.local', 'playground', 'loopx-workbench-playground.html');
  writeFileSync(playgroundHtml, '<!doctype html><title>Playground</title><link rel="stylesheet" href="./style.css"><p>Proto OK</p>');
  writeFileSync(join(projectRoot, '.local', 'playground', 'style.css'), 'body { color: #111; }');

  const extHtml = join(externalDir, 'referenced-demo.html');
  const extSibling = join(externalDir, 'sibling-secret.txt');
  writeFileSync(extHtml, '<!doctype html><p>Referenced external HTML</p>');
  writeFileSync(extSibling, 'do not expose sibling');

  const store = new Store(dataDir);
  const registry = new AgentRegistry(
    defaultInstances({ claudeCommand: ['true'], piCommand: ['true'], agyCommand: ['true'], traexCommand: ['true'], codexCommand: ['true'] }),
    null,
  );
  const manager = new ThreadManager(store, registry.adapters, [worktreeDir, projectRoot], new AttachmentStore(dataDir));
  const server = createHttpServer({ manager, registry, token: SECRET, webDir: null, version: 'test', previewPort: 9999 });
  await new Promise<void>((r) => server.listen(0, '127.0.0.1', r));
  t.after(() => server.close());
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  const auth = { Authorization: `Bearer ${SECRET}`, 'Content-Type': 'application/json' };

  const thread = (await (await fetch(`${base}/api/threads`, {
    method: 'POST',
    headers: auth,
    body: JSON.stringify({ agent: 'pi', cwd: worktreeDir }),
  })).json()) as { id: string };

  // 1. Secondary project root (.local/playground/*.html) resolves via __root/<idx>/... both by absolute path and relative path.
  for (const target of [playgroundHtml, '.local/playground/loopx-workbench-playground.html']) {
    const linkRes = await fetch(`${base}/api/threads/${thread.id}/preview-link?path=${encodeURIComponent(target)}`, { headers: auth });
    assert.equal(linkRes.status, 200, `expected 200 for ${target}`);
    const link = (await linkRes.json()) as { url: string };
    const cookie = (linkRes.headers.get('set-cookie') ?? '').split(';')[0];
    const pagePath = new URL(link.url).pathname;
    assert.match(pagePath, /\/files\/__root\/\d+\/\.local\/playground\/loopx-workbench-playground\.html$/);
    const page = await fetch(`${base}${pagePath}`, { headers: { Cookie: cookie } });
    assert.equal(page.status, 200);
    assert.match(await page.text(), /Proto OK/);
    const cssPath = pagePath.replace('loopx-workbench-playground.html', 'style.css');
    const css = await fetch(`${base}${cssPath}`, { headers: { Cookie: cookie } });
    assert.equal(css.status, 200);
    assert.match(await css.text(), /color: #111/);
  }

  // 2. External HTML outside browseRoots is rejected until explicitly referenced in the conversation.
  const unrefRes = await fetch(`${base}/api/threads/${thread.id}/preview-link?path=${encodeURIComponent(extHtml)}`, { headers: auth });
  assert.equal(unrefRes.status, 404);

  // Once referenced in a thread message, single-file preview via __ref/<hash>/<basename> succeeds,
  // while sibling files in the same external directory remain blocked.
  store.appendEvent(thread.id, 'turn-ref', 'turn.started', { text: 'show html' });
  store.appendEvent(thread.id, 'turn-ref', 'message.delta', { text: `Check ${extHtml}` });
  store.appendEvent(thread.id, 'turn-ref', 'turn.done', { stopReason: 'end_turn' });
  const refLinkRes = await fetch(`${base}/api/threads/${thread.id}/preview-link?path=${encodeURIComponent(extHtml)}`, { headers: auth });
  assert.equal(refLinkRes.status, 200);
  const refLink = (await refLinkRes.json()) as { url: string };
  const refCookie = (refLinkRes.headers.get('set-cookie') ?? '').split(';')[0];
  const refPath = new URL(refLink.url).pathname;
  assert.match(refPath, /\/files\/__ref\/[0-9a-f]+\/referenced-demo\.html$/);
  const refPage = await fetch(`${base}${refPath}`, { headers: { Cookie: refCookie } });
  assert.equal(refPage.status, 200);
  assert.match(await refPage.text(), /Referenced external HTML/);

  const siblingAttempt = refPath.replace('referenced-demo.html', 'sibling-secret.txt');
  const sibRes = await fetch(`${base}${siblingAttempt}`, { headers: { Cookie: refCookie } });
  assert.ok(sibRes.status === 403 || sibRes.status === 404, `expected 403/404 for sibling file, got ${sibRes.status}`);
});
