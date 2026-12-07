#!/usr/bin/env node
// Exercise replacement surfaces and old bookmarks through the real browser router.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdir, readFile } from "node:fs/promises";
import { createServer } from "node:http";
import { createRequire } from "node:module";
import { dirname, resolve, extname } from "node:path";
import { fileURLToPath } from "node:url";
import { legacyDashboardDir } from "./legacy-dashboard-paths.mjs";
const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const dashboard = legacyDashboardDir(root);
const require = createRequire(resolve(dashboard, "package.json"));
const { chromium } = require("playwright");
const exportSite = process.env.LOOPX_PUBLIC_SITE_DIR ?? "/tmp/loopx-frontstage-share-bundle-smoke/site";
const output = resolve(root, "output/playwright/home-navigation");
await mkdir(output, { recursive: true });
const child = spawn(process.execPath, [resolve(dashboard, "node_modules/vite/bin/vite.js"), "--host", "127.0.0.1", "--port", "5197", "--strictPort"], { cwd: dashboard, stdio: "pipe" });
let logs = "";
child.stdout.on("data", (v) => { logs += v; });
child.stderr.on("data", (v) => { logs += v; });
const staticServer = createServer(async (req, res) => {
  const path = new URL(req.url, "http://localhost").pathname;
  if (!path.startsWith("/loopx/")) { res.writeHead(404).end(); return; }
  const file = resolve(exportSite, path.slice(7) + (path.endsWith("/") ? "index.html" : ""));
  if (!file.startsWith(resolve(exportSite) + "/")) { res.writeHead(403).end(); return; }
  try {
    const body = await readFile(file);
    res.setHeader("Content-Type", ({ ".html": "text/html", ".md": "text/plain; charset=utf-8", ".js": "text/javascript", ".css": "text/css", ".json": "application/json", ".png": "image/png", ".svg": "image/svg+xml" })[extname(file)] ?? "application/octet-stream");
    res.end(body);
  } catch { res.writeHead(404).end(); }
});
await new Promise((done) => staticServer.listen(0, "127.0.0.1", done));
const publicOrigin = `http://127.0.0.1:${staticServer.address().port}`;
async function assertAnchorInView(page, id) {
  await page.waitForFunction((id) => {
    const section = document.getElementById(id);
    if (!section) return false;
    const rect = section.getBoundingClientRect();
    const top = rect.top;
    const heading = section.querySelector("h1, h2, h3")?.getBoundingClientRect();
    // A short final section cannot align at the top. Font reflow can leave a
    // few pixels below the viewport; require the whole section, not scroll-end
    // equality, so the assertion matches what the reader actually sees.
    const finalSection = section.closest("main")?.lastElementChild;
    const finalSectionVisible = finalSection?.contains(section) && rect.bottom <= innerHeight;
    const header = document.querySelector(".bm-topbar")?.getBoundingClientRect();
    const headerBottom = header?.bottom ?? 0;
    const reveal = section.closest(".reveal-block");
    // Chromium can leave a few pixels above the viewport after fragment
    // alignment and font reflow; the heading must still be fully visible.
    return (!header || Math.abs(header.top) < 2) && top >= -8 && (top < 80 || finalSectionVisible) &&
      (!heading || (heading.top >= Math.max(0, headerBottom) && heading.bottom < innerHeight)) &&
      (!reveal || getComputedStyle(reveal).opacity === "1");
  }, id, { timeout: 4000 }).catch(async (error) => {
    const viewport = await page.locator(`[id="${id}"]`).evaluate((section) => ({
      scrollY, top: section.getBoundingClientRect().top,
      headingTop: section.querySelector("h1, h2, h3")?.getBoundingClientRect().top,
    }));
    throw new Error(`Anchor ${id} at ${page.url()}: ${JSON.stringify(viewport)}`, { cause: error });
  });
}

async function assertTimeMachineJourney(page, lang) {
  await page.goto(`${publicOrigin}/loopx/?lang=${lang}`);
  const entry = page.locator('#explore .resource-card[href*="/lab/time-machine/"]');
  await entry.focus();
  await Promise.all([
    page.waitForURL(`${publicOrigin}/loopx/lab/time-machine/${lang === "zh" ? "?lang=zh" : ""}`),
    entry.press("Enter"),
  ]);
  // Anchors come from the three public captures, independently of the UI scene copy.
  const captures = [
    ["portfolio", 76, "finding_5b6717a721136e001cd0cd18d38ac167431bbe265445e669bac92c72d990aef2", /13\.84/, /20\.53/],
    ["graph", 134, "finding_b5860e437b2905fbc0b9db2bbdc3ba567783817eee67e0ecc433bf4e65c00b1a", /32%/],
    ["ad", 105, "finding_c652328314cf9ac2757f85dfcbdb9907bb719cf1a1e36185926640694663a9f2", /32/],
  ];
  for (const [index, [id, count, findingId, ...metrics]] of captures.entries()) {
    if (index) {
      await page.locator(".tm-cases button").nth(index).click();
      await page.waitForURL((url) => url.searchParams.get("case") === id);
    }
    const capture = JSON.parse(await readFile(resolve(exportSite, `lab/time-machine/data/${id}.json`), "utf8"));
    assert.equal(capture.events.length, count);
    const finding = capture.events.find((row) => row.result_id === findingId);
    assert.equal(finding?.event_kind, "finding");
    const choice = page.locator(".tm-choices button:not([disabled])").first();
    await choice.focus();
    await choice.press("Enter");
    await page.locator(".tm-revealed").waitFor();
    for (const metric of metrics) assert.match(await page.locator(".tm-revealed").innerText(), metric);
    const title = await page.locator(".tm-revealed h3").innerText();
    await page.locator(".tm-choices button").nth(1).click();
    assert.equal(await page.locator(".tm-revealed h3").innerText(), title, "either choice reveals the same historical outcome");
    await page.getByRole("button", { name: lang === "zh" ? "核对这条发现" : "Inspect this finding", exact: true }).click();
    await page.locator(".tm-original").waitFor({ state: "visible" });
    // Inspect queues a focus transfer; finish it before sending the next key.
    await page.waitForFunction(() => document.querySelector(".tm-original h3") === document.activeElement);
    assert.equal(await page.locator(".tm-record-body").textContent(), finding.summary, "the outcome opens its original finding");
    assert.equal(await page.locator(".tm-source").getAttribute("href"), `/loopx/lab/time-machine/data/${id}.json`);
    const cursor = page.locator("#tm-cursor");
    assert.equal(await cursor.getAttribute("max"), String(count));
    await cursor.press("End");
    await page.waitForFunction((summary) => document.querySelector(".tm-record-body")?.textContent === summary, capture.events.at(-1).summary);
    assert.equal(await cursor.inputValue(), String(count));
    await page.locator(".tm-return").click();
    assert.ok(await page.locator("#tm-question").evaluate((heading) => heading === document.activeElement));
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), "Time Machine fits the viewport");
  }
  // A real missing HTTP capture must hide outcomes and disable choices; retry
  // then reads the actual exported bytes through the production verifier.
  await page.route("**/lab/time-machine/data/portfolio.json", (route) => route.fulfill({ status: 404, body: "Missing capture" }), { times: 1 });
  await page.reload();
  await page.locator(".tm-cases button").first().click();
  await page.locator(".tm-error [role=alert]").waitFor();
  assert.equal(await page.locator(".tm-revealed").count(), 0);
  assert.equal(await page.locator(".tm-choices button:disabled").count(), 2);
  await page.locator(".tm-error button").click();
  await page.locator(".tm-choices button:not([disabled])").first().click();
  await page.locator(".tm-revealed").waitFor();
  assert.match(await page.locator(".tm-revealed").innerText(), /13\.84/);
  await assertLocalTimeMachineLog(page, lang);
}

async function assertLocalTimeMachineLog(page, lang) {
  const row = (extra = {}) => ({schema_version: "loopx_explore_result_event_v0", goal_id: "public-local-example",
    event_id: "question", result_id: "question", event_kind: "node", node_kind: "question", status: "open",
    title: "Synthetic question", summary: "Source text, not a scored result.", recorded_at: "2026-01-01T00:00:00Z", ...extra});
  const negative = "Original counterevidence <b>literal, not HTML</b>";
  const records = [row(), row({event_id: "early-negative", result_id: "finding", event_kind: "finding", node_id: "question", status: "refuted",
    title: "Earlier counterevidence", summary: negative, evidence_refs: ["https://example.invalid/do-not-fetch-local-evidence"], recorded_at: "2026-01-01T04:00:00Z"}),
    row({event_id: "revision", result_id: "finding", event_kind: "finding", node_id: "question", title: "Later tentative revision", status: "tentative", recorded_at: "2026-01-01T18:00:00Z"}),
    row({event_id: "backfill", status: "exploring", recorded_at: "2026-01-01T03:00:00Z"}),
    row({event_id: "unattached", result_id: "unattached", event_kind: "finding", node_id: "missing", title: "Unattached finding", status: "refuted", recorded_at: "unknown"})];
  const file = (name, rows = records) => ({name, mimeType: "application/x-ndjson", buffer: Buffer.from(rows.map(row => JSON.stringify(row)).join("\n"))});
  const input = page.locator("#tm-log-file");
  await page.evaluate(() => {
    window.__tmLocalAudit = {requests: [], writes: []};
    const audit = window.__tmLocalAudit;
    const fetch = window.fetch;
    window.fetch = function (...args) { audit.requests.push(String(args[0])); return fetch.apply(this, args); };
    const send = XMLHttpRequest.prototype.send;
    XMLHttpRequest.prototype.send = function (...args) { audit.requests.push("xhr"); return send.apply(this, args); };
    const beacon = navigator.sendBeacon.bind(navigator);
    navigator.sendBeacon = (...args) => { audit.requests.push(String(args[0])); return beacon(...args); };
    const set = Storage.prototype.setItem;
    Storage.prototype.setItem = function (...args) { audit.writes.push(String(args[0])); return set.apply(this, args); };
    const open = indexedDB.open.bind(indexedDB);
    indexedDB.open = (...args) => { audit.writes.push("indexedDB"); return open(...args); };
  });
  // The ordinary entry opens the actual browser file chooser, not a command-copy path.
  const chooser = page.waitForEvent("filechooser");
  await page.locator("#tm-open-log").focus();
  await page.locator("#tm-open-log").press("Enter");
  await (await chooser).setFiles(file("research.jsonl"));
  await page.locator(".tm-log-reading").waitFor();
  assert.equal(await page.locator(".tm-log-match strong").textContent(), "5");
  assert.match(await page.locator(".tm-log-span").textContent(), /00:00.*18:00/);
  assert.equal(await page.locator(".tm-revealed,.tm-metrics,.tm-source").count(), 0, "local bytes inherit no curated claim");
  await page.locator(".tm-log-filter-disclosure > summary").click();
  await page.locator("#tm-log-label").selectOption(JSON.stringify("refuted"));
  assert.equal(await page.locator(".tm-log-match strong").textContent(), "2");
  assert.equal(await page.locator(".tm-log-detail .tm-record-body").textContent(), negative);
  assert.equal(await page.locator(".tm-record-body b").count(), 0);
  await page.locator(".tm-log-source > summary").click();
  assert.equal(await page.locator(".tm-log-source a").count(), 0, "external evidence references remain text");
  await page.locator(".tm-log-source > summary").click();
  await page.locator("#tm-log-search").fill("absent phrase");
  assert.equal(await page.locator(".tm-log-reading").count(), 0, "no stale original when filters have no match");
  await page.locator(".tm-log-match button").click();
  assert.equal(await page.evaluate(() => document.activeElement.id), "tm-log-search");
  await page.locator("#tm-log-time").selectOption("unknown");
  assert.equal(await page.locator(".tm-log-match strong").textContent(), "1");
  assert.equal(await page.locator(".tm-log-detail h2").textContent(), "Unattached finding");
  await input.setInputFiles({name: "bad.jsonl", mimeType: "application/x-ndjson", buffer: Buffer.from(`${JSON.stringify(records[0])}\n{broken`)});
  await page.locator(".tm-log-error [role=alert]").waitFor();
  assert.match(await page.locator(".tm-log-error [role=alert]").textContent(), /2/);
  assert.equal(await page.locator(".tm-log-reading").count(), 0);
  await input.setInputFiles(file("research.jsonl"));
  await page.locator(".tm-log-reading").waitFor();
  await input.setInputFiles(file("research.jsonl"));
  await page.locator(".tm-log-reading").waitFor();
  await page.evaluate(() => {
    const read = File.prototype.arrayBuffer;
    File.prototype.arrayBuffer = function () {
      if (this.name === "slow.jsonl") return new Promise((resolve, reject) => { window.__tmReleaseSlow = () => read.call(this).then(resolve, reject); });
      return read.call(this);
    };
  });
  await input.setInputFiles(file("slow.jsonl"));
  await page.waitForFunction(() => typeof window.__tmReleaseSlow === "function");
  await input.setInputFiles(file("newer.jsonl", [row({title: "New file only"})]));
  await page.locator(".tm-log-reading").waitFor();
  await page.evaluate(() => window.__tmReleaseSlow());
  assert.equal(await page.locator(".tm-log-detail h2").textContent(), "New file only");
  const structured = "Input revision: synthetic-v2 Applicability: this fixture only Observation: The new input refutes the earlier route. Interpretation: Outcome: continue\nretained:\n- original scope\nstopped:\n- the failed route";
  await input.setInputFiles(file("structured.jsonl", [row({event_id: "structured", event_kind: "finding", status: "refuted", summary: structured})]));
  await page.locator(".tm-log-decision").waitFor();
  assert.match(await page.locator(".tm-log-decision").textContent(), /original scope/);
  assert.match(await page.locator(".tm-log-decision").textContent(), /the failed route/);
  await page.locator(".tm-log-context > summary").click();
  assert.match(await page.locator(".tm-log-context").textContent(), /this fixture only.*The new input refutes the earlier route\./s);
  await page.locator(".tm-log-finding > details:not(.tm-log-context) > summary").click();
  assert.equal(await page.locator(".tm-record-body").textContent(), structured, "structured reading does not replace the complete original text");

  const portfolio = JSON.parse(await readFile(resolve(exportSite, "lab/time-machine/data/portfolio.json"), "utf8"));
  await input.setInputFiles(file("public-research.jsonl", portfolio.events));
  await page.locator(".tm-log-decision").waitFor();
  assert.equal(await page.locator(".tm-log-match strong").textContent(), "37");
  await page.locator("#tm-log-outcome").selectOption(JSON.stringify("replan"));
  assert.equal(await page.locator(".tm-log-match strong").textContent(), "29");
  await page.locator("#tm-log-outcome").selectOption(JSON.stringify("continue"));
  assert.equal(await page.locator(".tm-log-match strong").textContent(), "8");
  await page.locator(".tm-log-filter-disclosure > summary").click();
  await page.locator("#tm-log-search").fill("absent-decision-text");
  assert.equal(await page.locator(".tm-log-reading").count(), 0, "filtered decision cannot leave a stale readout");
  await page.locator(".tm-log-match button").click();
  assert.equal(await page.locator(".tm-log-match strong").textContent(), "37");
  for (let index = 0; index < 37; index++) {
    await page.locator(".tm-log-index li button").nth(index).click();
    await page.waitForFunction(() => document.querySelector(".tm-log-detail h2") === document.activeElement);
    const source = page.locator(".tm-log-source");
    if (!await source.getAttribute("open").then(value => value !== null)) await source.locator(":scope > summary").click();
    const line = Number(await source.locator("dd").first().textContent());
    const original = page.locator(".tm-log-finding > details:not(.tm-log-context)");
    if (!await original.getAttribute("open").then(value => value !== null)) await original.locator(":scope > summary").click();
    assert.equal(await page.locator(".tm-record-body").textContent(), portfolio.events[line - 1].summary, "each decision returns to its exact source row");
  }
  const allRecords = page.locator(".tm-log-views > button").first();
  await allRecords.focus(); await allRecords.press("Enter");
  assert.equal(await page.locator(".tm-log-match strong").textContent(), "76");
  assert.equal(await page.locator("#tm-log-outcome").count(), 0);
  const unknown = structured.replace("Outcome: continue", "Outcome: __proto__");
  await input.setInputFiles(file("unknown.jsonl", [row({event_id: "unknown-decision", event_kind: "finding", summary: unknown})]));
  await page.locator(".tm-log-decision").waitFor();
  assert.match(await page.locator(".tm-log-decision-outcome").textContent(), /__proto__/);
  await page.locator("#tm-log-outcome").selectOption(JSON.stringify("__proto__"));
  assert.equal(await page.locator(".tm-log-match strong").textContent(), "1");
  await input.setInputFiles(file("no-decisions.jsonl"));
  await page.locator(".tm-log-reading").waitFor();
  await page.locator(".tm-log-views > button").nth(1).click();
  assert.equal(await page.locator(".tm-log-reading").count(), 0);
  assert.equal(await page.locator("#tm-log-outcome").count(), 0);
  await page.locator(".tm-log-message button").click();
  assert.equal(await page.locator(".tm-log-match strong").textContent(), "5");
  assert.deepEqual(await page.evaluate(() => window.__tmLocalAudit), {requests: [], writes: []});
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), "local reader fits the viewport");
  await page.locator(".tm-log-actions button").last().click();
  await page.waitForFunction(() => document.activeElement.id === "tm-open-log");
  await page.locator(".tm-revealed").waitFor();
  assert.equal(await page.locator(".tm-log").count(), 0);
  assert.match(await page.locator(".tm-revealed").innerText(), /13\.84/);
  assert.equal(await page.locator("html").getAttribute("lang"), lang === "zh" ? "zh-CN" : "en");
}

let browser;
try {
  for (let i = 0; ; i++) {
    try { if ((await fetch("http://127.0.0.1:5197/")).ok) break; } catch {}
    if (i > 100 || child.exitCode !== null) throw new Error(`Vite did not start: ${logs}`);
    await new Promise((done) => setTimeout(done, 200));
  }
  browser = await chromium.launch({ headless: true });
  // Crawlers and readers without JavaScript receive actual route content.
  const staticContext = await browser.newContext({ javaScriptEnabled: false });
  const staticPage = await staticContext.newPage();
  for (const [path, subject] of [["", "long-running"], ["benchmarks/swe-marathon/", "SWE-Marathon"], ["benchmarks/lhtb/", "LHTB"]]) {
    await staticPage.goto(`${publicOrigin}/loopx/${path}`);
    assert.match(await staticPage.title(), new RegExp(subject, "i"));
    assert(await staticPage.locator("h1").isVisible(), "primary heading is visible without JavaScript");
    assert.match(await staticPage.locator("main").innerText(), new RegExp(subject, "i"));
    assert(await staticPage.locator("main a[href]").count() > 0, "static content includes crawlable links");
    assert.equal(await staticPage.locator('link[rel="canonical"]').getAttribute("href"), `https://loopx-project.github.io/loopx/${path}`);
  }
  await staticContext.close();
  // Serve the real bundled font behind a controlled delay. Check both late
  // reflow correction and its cancellation when a reader scrolls away.
  const font = await readFile(resolve(dashboard, "node_modules/@fontsource-variable/geist/files/geist-latin-wght-normal.woff2"));
  for (const width of [1440, 390]) {
    for (const [path, id] of [["", "learn"], ["benchmarks/swe-marathon/", "mechanism"]]) {
      for (const userScrolls of [false, true]) {
        const fontContext = await browser.newContext({ reducedMotion: "reduce", viewport: { width, height: 900 } });
        const fontPage = await fontContext.newPage();
        let releaseFont;
        const fontGate = new Promise((resolve) => { releaseFont = resolve; });
        await fontPage.route("https://fonts.googleapis.com/**", (route) => route.fulfill({
          contentType: "text/css",
          body: '@font-face { font-family: Geist; src: url(https://fonts.gstatic.com/navigation-test.woff2) format("woff2"); font-weight: 100 900; font-display: swap; }',
        }));
        await fontPage.route("https://fonts.gstatic.com/navigation-test.woff2", async (route) => {
          await fontGate;
          await route.fulfill({ contentType: "font/woff2", body: font });
        });
        await fontPage.goto(`${publicOrigin}/loopx/${path}#${id}`, { waitUntil: "domcontentloaded" });
        await fontPage.waitForFunction(() => document.fonts.status === "loading");
        await assertAnchorInView(fontPage, id);
        if (userScrolls) {
          await fontPage.mouse.wheel(0, -20000);
          await fontPage.waitForFunction(() => scrollY === 0);
        }
        releaseFont();
        await fontPage.evaluate(async () => {
          await document.fonts.ready;
          await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        });
        if (userScrolls) assert.equal(await fontPage.evaluate(() => scrollY), 0, "late fonts must not undo reader scrolling");
        else await assertAnchorInView(fontPage, id);
        await fontContext.close();
      }
    }
  }
  console.log("Delayed font reflow and reader-scroll cancellation: ok");
  // A shared fragment URL must land on its section without any test-driven
  // scroll or focus. Use cold pages and delayed JS to cover pre-React parsing.
  for (const reducedMotion of ["no-preference", "reduce"]) {
    for (const width of [1440, 390]) {
      const entryContext = await browser.newContext({ reducedMotion, viewport: { width, height: 900 } });
      const entry = await entryContext.newPage();
      const entryErrors = [];
      entry.on("pageerror", (error) => entryErrors.push(error.message));
      await entry.route("**/site-assets/*.js", async (route) => {
        await new Promise((done) => setTimeout(done, 250));
        await route.continue();
      });
      for (const path of ["", "benchmarks/swe-marathon/"]) {
        const anchors = path
          ? ["top", "summary", "background", "mechanism", "zstd", "official-comparison", "boundary", "sources"]
          : ["top", "main", "product", "workflow", "showcases", "explore", "learn", "quickstart"];
        for (const lang of ["en", "zh"]) {
          for (const id of anchors) {
            await entry.goto("about:blank");
            await entry.goto(`${publicOrigin}/loopx/${path}?lang=${lang}#${id}`);
            await assertAnchorInView(entry, id);
            await entry.reload();
            await assertAnchorInView(entry, id);
          }
          await entry.goto(`${publicOrigin}/loopx/${path}index.html?lang=${lang}#${anchors[2]}`);
          await assertAnchorInView(entry, anchors[2]);
        }
        for (const fragment of ["", "missing-section", "%zz"]) {
          await entry.goto("about:blank");
          await entry.goto(`${publicOrigin}/loopx/${path}?lang=zh#${fragment}`);
          await entry.locator("h1").first().waitFor();
          assert.equal(await entry.evaluate(() => scrollY), 0, "missing fragments must preserve normal page entry");
        }
      }
      await entry.goto(`${publicOrigin}/loopx/?lang=zh#%65xplore`);
      await assertAnchorInView(entry, "explore");
      // Language changes must keep the section, and history must restore both
      // URL and rendered language. Clicks exercise real controls, not JS scroll.
      await entry.goto(`${publicOrigin}/loopx/`);
      const navigateHome = async (id) => {
        if (width === 390) {
          await entry.getByRole("button", { name: "Open navigation" }).click();
          await entry.locator(`.mobile-nav a[href="#${id}"]`).click();
          assert.equal(await entry.locator(".mobile-nav").count(), 0);
        } else await entry.locator(`.desktop-nav a[href="#${id}"]`).click();
        await assertAnchorInView(entry, id);
      };
      await navigateHome("product");
      await entry.locator(".language-toggle").click();
      await entry.waitForFunction(() => document.documentElement.lang === "zh-CN");
      await assertAnchorInView(entry, "product");
      await navigateHome("workflow");
      await navigateHome("explore");
      await navigateHome("explore"); // Clicking the current fragment still navigates.
      // Opening the header menu can scroll to the top before a click. History
      // restores that user position, so do not force it to the fragment again.
      await entry.goBack();
      assert.equal(new URL(entry.url()).hash, "#workflow");
      await entry.goBack();
      assert.equal(new URL(entry.url()).hash, "#product");
      await entry.goBack();
      await entry.waitForFunction(() => document.documentElement.lang === "en");
      await entry.goForward();
      await entry.waitForFunction(() => document.documentElement.lang === "zh-CN");
      assert.equal(new URL(entry.url()).hash, "#product");
      await entry.locator('.hero a[href="#showcases"]').click();
      await assertAnchorInView(entry, "showcases");
      await entry.goBack();
      assert.equal(new URL(entry.url()).hash, "#product", "section CTA must preserve previous history entry");
      await entry.goForward();
      assert.equal(new URL(entry.url()).hash, "#showcases");
      await entry.locator('.site-footer a[href="#top"]').click();
      await assertAnchorInView(entry, "top");
      await entry.getByRole('link', { name: 'LoopX home', exact: true }).click();
      assert.equal(new URL(entry.url()).searchParams.get("lang"), "zh", "home link must preserve language");
      await entry.goto(`${publicOrigin}/loopx/benchmarks/swe-marathon/#mechanism`);
      await entry.getByRole("button", { name: "中文", exact: true }).click();
      await assertAnchorInView(entry, "mechanism");
      await entry.locator('.bm-footer a[href="#top"]').click();
      await assertAnchorInView(entry, "top");
      await entry.goBack();
      assert.equal(new URL(entry.url()).hash, "#mechanism");
      await entry.locator('.bm-home-link').click();
      await entry.locator("#explore").waitFor();
      assert.equal(new URL(entry.url()).searchParams.get("lang"), "zh");
      assert.deepEqual(entryErrors, [], "fragment entry must not raise runtime errors");
      console.log(`Fragment/history matrix: ${width}px, ${reducedMotion}: ok`);
      await entryContext.close();
    }
  }
  const context = await browser.newContext({ reducedMotion: "reduce" });
  const page = await context.newPage();
  await page.route((url) => url.pathname === "/status.example.json", async (route) => route.fulfill({ contentType: "application/json", body: await readFile(resolve(root, "examples/status.example.json"), "utf8") }));
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const privateRequests = [];
  await page.route((url) => url.pathname === "/private-status.json", (route) => { privateRequests.push(route.request().url()); return route.abort(); });
  // Resolve the public destination to the actual exported case directory in this test.
  await page.route("https://loopx-project.github.io/loopx/**", (route) => {
    return route.fulfill({ status: 200, contentType: "text/html", body: "<h1>Public destination</h1>" });
  });
  for (const route of ["/frontstage?statusUrl=/private-status.json", "/frontstage?mode=showcase&statusUrl=https://example.com/private-status.json"]) {
    await page.goto(`http://127.0.0.1:5197${route}`);
    await page.waitForURL("https://loopx-project.github.io/loopx/docs/showcases/index.en.html");
  }
  for (const route of ["/frontstage?mode=developer", "/frontstage/developer"]) {
    await page.goto(`http://127.0.0.1:5197${route}`);
    await page.waitForURL("**/developers/projections");
    await page.locator('[data-testid="frontstage-developer-cockpit"]').waitFor();
  }
  for (const route of ["/frontstage?mode=ops&", "/deprecated/frontstage/ops?"]) {
    await page.goto(`http://127.0.0.1:5197${route}goalId=demo&statusUrl=https://example.com/private-status.json`);
    await page.getByRole("alert").filter({ hasText: "relative or loopback" }).waitFor();
    await page.goto(`http://127.0.0.1:5197${route}goalId=demo&statusUrl=/status.example.json`);
    await page.waitForURL((url) => url.pathname === "/" && url.searchParams.get("goalId") === "demo" && url.searchParams.get("statusUrl") === "/status.example.json");
    await page.locator(".personal-workspace-shell").waitFor();
  }
  assert.deepEqual(privateRequests, [], "retired/public URLs must not read rejected status sources");
  for (const [route, target] of [
    ["frontstage/?mode=ops&statusUrl=/private-status.json", "/loopx/docs/showcases/index.en.html"],
    ["frontstage/developer/", "/loopx/developers/projections/"],
  ]) {
    await page.goto(`${publicOrigin}/loopx/${route}`);
    await page.waitForURL(`${publicOrigin}${target}`);
  }
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 900 });
    for (const lang of ["en", "zh"]) {
      await page.goto(`${publicOrigin}/loopx/?lang=${lang}`);
      await page.locator("#explore").waitFor();
      assert.equal(await page.locator("html").getAttribute("lang"), lang === "zh" ? "zh-CN" : "en");
      assert.equal(await page.locator('a[href*="deprecated"], a[href*="frontstage/"]').count(), 0);
      const expected = ["docs/guides/personal-workspace-user-guide/", `benchmarks/swe-marathon/${lang === "zh" ? "?lang=zh" : ""}`, `benchmarks/lhtb/${lang === "zh" ? "?lang=zh" : ""}`, "benchmarks/deepswe/behavior-discovery/", "benchmarks/deepswe-sol/", `lab/time-machine/${lang === "zh" ? "?lang=zh" : ""}`];
      assert.deepEqual(await page.locator("#explore .resource-card").evaluateAll((links) => links.map((a) => a.getAttribute("href"))), expected.map((path) => `/loopx/${path}`));
      if (width === 390) {
        await page.getByRole("button", { name: "Open navigation" }).click();
        await page.locator('.mobile-nav a[href="#explore"]').click();
        assert.equal(await page.locator(".mobile-nav").count(), 0);
      } else {
        await page.screenshot({ path: resolve(output, `home-${lang}-desktop.png`) });
        await page.locator('.desktop-nav a[href="#explore"]').click();
      }
      await assertAnchorInView(page, "explore");
      await page.locator("#explore .resource-card").first().focus();
      assert.ok(await page.locator("#explore .resource-card").first().evaluate((a) => a === document.activeElement));
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), "horizontal overflow");
      await page.screenshot({ path: resolve(output, `explore-${lang}-${width}.png`) });
      const skillLink = page.locator('.site-footer a[href="/loopx/skill.md"]');
      assert.equal(await skillLink.innerText(), lang === "zh" ? "Agent 使用指南" : "Agent skill guide");
      await skillLink.focus();
      assert.ok(await skillLink.evaluate((a) => a === document.activeElement), "skill link accepts keyboard focus");
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), "footer fits narrow screens");
      await page.screenshot({ path: resolve(output, `skill-footer-${lang}-${width}.png`) });
      await Promise.all([page.waitForURL(`${publicOrigin}/loopx/skill.md`), skillLink.press("Enter")]);
      assert.equal(await page.locator("body").innerText(), await readFile(resolve(exportSite, "skill.md"), "utf8"), "footer opens raw Markdown");
      const missingSkill = await page.request.get(`${publicOrigin}/loopx/missing-skill.md`);
      assert.equal(missingSkill.status(), 404, "missing Markdown must not masquerade as the homepage");
      // Follow the actual research and case links; the guide is built by MkDocs later.
      for (let i = process.env.LOOPX_PUBLIC_SITE_DIR ? 0 : 1; i < expected.length; i++) {
        await page.goto(`${publicOrigin}/loopx/${expected[i]}`);
        await page.locator("h1").first().waitFor();
      }
      await assertTimeMachineJourney(page, lang);
      console.log(`Time Machine discovery, three outcomes, original records and retry: ${width}px, ${lang}: ok`);
    }
  }
  if (process.env.LOOPX_PUBLIC_SITE_DIR) {
    // Check the assembled publication, including the separately built books.
    const checked = new Set();
    for (const path of ["", "?lang=zh", "benchmarks/swe-marathon/", "benchmarks/lhtb/", "benchmarks/lhtb/?lang=zh", "benchmarks/deepswe/behavior-discovery/", "benchmarks/deepswe-sol/", "lab/time-machine/", "lab/time-machine/?lang=zh", "docs/showcases/index.html", "docs/showcases/index.en.html", "docs/guides/personal-workspace-user-guide/", "docs/book/", "docs/book/en/", "blog/", "blog/zh/"]) {
      await page.goto(`${publicOrigin}/loopx/${path}`);
      await page.locator("h1").first().waitFor();
      const links = await page.locator("a[href]").evaluateAll((links) => links.map((link) => link.href));
      for (const href of links) {
        const url = new URL(href);
        if (![publicOrigin, "https://huangruiteng.github.io"].includes(url.origin) || !url.pathname.startsWith("/loopx/")) continue;
        const target = `${publicOrigin}${url.pathname}${url.search}`;
        if (checked.has(target)) continue;
        checked.add(target);
        const response = await page.request.get(target);
        assert.ok(response.ok(), `Broken publication link from ${path}: ${href}`);
      }
    }
    console.log(`Published entry links checked: ${checked.size}`);
  }
  assert.deepEqual(errors, [], "browser runtime errors");
  console.log("public navigation and Frontstage migration browser smoke: ok");
} finally {
  await browser?.close();
  child.kill("SIGTERM");
  staticServer.closeAllConnections();
  await new Promise((done) => staticServer.close(done));
}
