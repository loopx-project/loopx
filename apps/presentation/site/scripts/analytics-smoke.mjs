import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { cp, mkdtemp, readFile, rm, access } from "node:fs/promises";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { resolve, extname } from "node:path";
import { fileURLToPath } from "node:url";
// Resolve playwright through the canonical legacy-dashboard locator so this
// keeps working after the dashboard moved to deprecated/dashboard (#10852).
import { legacyDashboardPath } from "../../../../examples/legacy-dashboard-paths.mjs";

const root = fileURLToPath(new URL("../", import.meta.url));
const require = createRequire(legacyDashboardPath(resolve(root, "../../.."), "package.json"));
const { chromium } = require("playwright");
const out = await mkdtemp(resolve(tmpdir(), "loopx-analytics-smoke-"));
const inject = (id) => spawnSync(process.execPath, [resolve(root, "scripts/add-analytics.mjs"), out], {
  env: { ...process.env, LOOPX_GA_MEASUREMENT_ID: id }, encoding: "utf8",
});
let browser;
// Compare the live document to the actual static language edition. The
// language control changes in-page state, so a reload would hide stale tags.
async function checkLanguageEditions(page, base) {
  for (const path of ["", "benchmarks/swe-marathon/", "benchmarks/lhtb/", "lab/time-machine/", "lab/delegation/"]) {
    const english = `${base}${path}`;
    const chinese = `${base}zh/${path}`;
    const checkHead = async (locale) => {
      const html = await readFile(resolve(out, locale === "en" ? "" : "zh", path, "index.html"), "utf8");
      const [live, direct] = await page.evaluate((source) => {
        const metadata = (doc) => [
          doc.documentElement.lang, doc.title,
          ...Array.from(doc.head.querySelectorAll('link[rel="canonical"], link[rel="alternate"]'), el =>
            [el.getAttribute("href"), el.hreflang, el.type, el.title]),
          ...Array.from(doc.head.querySelectorAll('meta[name="description"], meta[property^="og:"], meta[name^="twitter:"]'), el =>
            [el.getAttribute("property") ?? el.name, el.content]),
          ...Array.from(doc.head.querySelectorAll('script[type="application/ld+json"]'), el => JSON.parse(el.textContent)),
        ];
        return [metadata(document), metadata(new DOMParser().parseFromString(source, "text/html"))];
      }, html);
      assert.deepEqual(live, direct, `discovery after navigating to ${page.url()} must match static ${locale}`);
      const views = await page.evaluate(() =>
        window.dataLayer.filter(row => row[0] === "event" && row[1] === "page_view").length);
      assert.equal(views, 1, `one view per document after selecting ${locale} on ${page.url()}`);
    };
    await page.goto(`${chinese}?source=guide&lang=zh#section`);
    await page.waitForURL(`${chinese}?source=guide#section`);
    if (!path) {
      await page.locator("#loopx-analytics-settings").click();
      await page.locator('[data-consent="granted"]').click();
    }
    await checkHead("zh");
    await page.getByRole("button", { name: "EN", exact: true }).click();
    await page.waitForURL(`${english}?source=guide#section`);
    await checkHead("en");
    await page.getByRole("button", { name: "中文", exact: true }).click();
    await page.waitForURL(`${english}?source=guide&lang=zh#section`);
    await checkHead("zh");
    await page.goto(`${chinese}?lang=en`);
    await page.waitForURL(english);
    await checkHead("en");
  }
}

try {
  await cp(resolve(process.argv[2] ?? resolve(root, "dist")), out, { recursive: true });
  assert.equal(inject("").status, 0);
  const initial = await readFile(resolve(out, "index.html"), "utf8");
  const base = initial.match(/<script\b[^>]*\bsrc="([^"]*)site-assets\/[^"]+"/)?.[1];
  assert(["/", "/loopx/"].includes(base), "use the bundled site's actual deployment base");
  assert.equal(inject("").status, 0);
  assert.equal(await readFile(resolve(out, "index.html"), "utf8"), initial, "disabled mode leaves HTML unchanged");
  assert.notEqual(inject('invalid"><script>').status, 0, "malformed ID rejected");
  // This fixture ID never reaches Google: the browser intercepts every request.
  assert.equal(inject("G-TEST123456").status, 0);
  const enabled = await readFile(resolve(out, "index.html"), "utf8");
  assert.equal(inject("G-TEST123456").status, 0);
  assert.equal(await readFile(resolve(out, "index.html"), "utf8"), enabled, "injection is idempotent");
  browser = await chromium.launch({ headless: true });
  for (const scenario of ["enabled", "local", "dnt", "gpc"]) {
    const context = await browser.newContext();
    if (scenario === "dnt") await context.addInitScript(() => Object.defineProperty(navigator, "doNotTrack", { value: "1" }));
    if (scenario === "gpc") await context.addInitScript(() => Object.defineProperty(navigator, "globalPrivacyControl", { value: true }));
    const tagRequests = [];
    const collectionRequests = [];
    if (scenario !== "enabled") await context.addInitScript(() => localStorage.setItem("loopx.analytics-consent.v1", JSON.stringify({ choice: "granted" })));
    const origin = scenario === "local" ? "http://localhost" : "https://loopx-project.github.io";
    await context.route("**/*", async (route) => {
      const url = new URL(route.request().url());
      if (url.hostname === "www.googletagmanager.com") {
        tagRequests.push(url.href);
        return route.fulfill({ contentType: "text/javascript", body: `
          document.cookie = "_ga=fixture; path=/; domain=loopx-project.github.io";
          document.cookie = "_ga_TEST123456=fixture; path=/";
          const collect = (args) => { if (args[0] === "event" && !window["ga-disable-G-TEST123456"]) fetch("https://www.google-analytics.com/g/collect", {method:"POST",body:JSON.stringify([...args])}); };
          window.dataLayer.forEach(collect);
          const push = window.dataLayer.push.bind(window.dataLayer);
          window.dataLayer.push = (...rows) => { rows.forEach(collect); return push(...rows); };
        ` });
      }
      if (url.hostname === "www.google-analytics.com") {
        collectionRequests.push(route.request().postData());
        return route.fulfill({ status: 204, body: "" });
      }
      if (url.origin !== origin) return route.abort();
      const path = url.pathname.replace(/^\/(?:loopx\/)?/, "");
      try {
        const file = resolve(out, !path || path.endsWith("/") ? path + "index.html" : path);
        const contentType = ({ ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".png": "image/png" })[extname(file)] ?? "application/octet-stream";
        await route.fulfill({ contentType, body: await readFile(file) });
      } catch { await route.fulfill({ status: 404, body: "Not found" }); }
    });
    const page = await context.newPage();
    await page.goto(`${origin}${base}?secret=never-send-this#private-task`);
    await page.locator("h1").waitFor();
    if (scenario !== "enabled") {
      assert.equal(tagRequests.length, 0, `${scenario}: no Google request`);
      assert.equal(await page.evaluate(() => window.dataLayer), undefined);
      await context.close();
      continue;
    }
    await page.locator("#loopx-analytics-consent").waitFor();
    // A normal visitor's pre-choice interactions must not even initialize GA.
    await page.evaluate(() => window.dispatchEvent(new CustomEvent("loopx:setup-copy", { detail: "shell" })));
    assert.equal(tagRequests.length, 0, "no remote tag before choosing");
    assert.equal(collectionRequests.length, 0, "no collection before choosing");
    assert.equal(await page.evaluate(() => window.dataLayer), undefined);
    assert.equal((await context.cookies()).filter(c => c.name.startsWith("_ga")).length, 0);
    await page.locator('[data-consent="denied"]').click();
    await page.reload();
    await page.locator("h1").waitFor();
    assert.equal(await page.locator("#loopx-analytics-consent").isVisible(), false, "rejection remembered");
    assert.equal(tagRequests.length, 0, "rejected reload stays off");
    await page.locator("#loopx-analytics-settings").click();
    await page.locator('[data-consent="granted"]').click();
    await page.waitForFunction(() => window.dataLayer?.length >= 7);
    await page.waitForFunction(() => document.cookie.includes("_ga="));
    assert.equal(tagRequests.length, 1);
    await page.locator('.hero [data-analytics-event="setup_open"]').click();
    // Only the successful copy path in App dispatches this signal. Invalid
    // detail must never become an event or pass arbitrary data to analytics.
    await page.evaluate(() => {
      window.dispatchEvent(new CustomEvent("loopx:setup-copy", { detail: "shell" }));
      window.dispatchEvent(new CustomEvent("loopx:setup-copy", { detail: "never-send-this" }));
    });
    await page.getByRole("button", { name: "Close setup", exact: true }).click();
    await page.evaluate(() => document.querySelector(".hero-download")?.addEventListener("click", (event) => event.preventDefault()));
    await page.locator(".hero-download").click();
    await page.locator(".language-toggle").click();
    await page.waitForFunction(() => document.documentElement.lang === "zh-CN");
    assert.equal(await page.locator('link[rel="canonical"]').getAttribute("href"), `${origin}/loopx/zh/`);
    await page.locator(".language-toggle").click();
    await page.waitForFunction(() => document.documentElement.lang === "en");
    const rows = await page.evaluate(() => window.dataLayer.map((args) => [...args]));
    assert.equal(rows.filter((r) => r[0] === "event" && r[1] === "page_view").length, 1);
    assert.equal(rows.filter((r) => r[0] === "event" && r[1] === "setup_open").length, 1);
    assert.equal(rows.filter((r) => r[0] === "event" && r[1] === "setup_copy").length, 1);
    assert.equal(rows.filter((r) => r[0] === "event" && r[1] === "desktop_download").length, 1);
    assert.equal(rows.filter((r) => r[0] === "event" && r[1] === "github_click").length, 0, "Mac download is not a repository visit");
    assert(!JSON.stringify(rows).includes("never-send-this") && !JSON.stringify(rows).includes("private-task"));
    assert.equal(rows.find((r) => r[0] === "config")[2].allow_google_signals, false);
    const nextView = page.waitForResponse(response => {
      if (response.url() !== "https://www.google-analytics.com/g/collect") return false;
      const [, event, fields] = response.request().postDataJSON();
      return event === "page_view" && fields.page_location === `${origin}/loopx/docs/`;
    });
    await page.evaluate(() => {
      document.querySelector('link[rel="canonical"]').href = "https://loopx-project.github.io/loopx/docs/";
    });
    await nextView;
    assert.equal(await page.evaluate(() => window.dataLayer.filter(r => r[0] === "event" && r[1] === "page_view").length), 2);
    assert.equal(collectionRequests.filter(row => JSON.parse(row)[1] === "page_view").length, 2);
    await page.reload();
    await page.waitForFunction(() => document.cookie.includes("_ga="));
    assert.equal(tagRequests.length, 2, "grant remembered across reloads");
    assert.equal(await page.locator("#loopx-analytics-consent").isVisible(), false);
    await page.locator("#loopx-analytics-settings").click();
    const beforeWithdrawal = collectionRequests.length;
    await Promise.all([page.waitForEvent("load"), page.locator('[data-consent="denied"]').click()]);
    await page.locator("h1").waitFor();
    assert.equal(tagRequests.length, 2, "withdrawal unloads tag without reloading it");
    assert.equal(collectionRequests.length, beforeWithdrawal, "withdrawal sends no events");
    assert.equal(await page.evaluate(() => window.dataLayer), undefined);
    assert.equal((await context.cookies()).filter(c => c.name.startsWith("_ga")).length, 0, "GA cookies cleared");
    // Replacing a footer (as in client rendering / instant navigation) retains
    // the visitor's settings entry without re-enabling measurement.
    await page.evaluate(() => document.querySelector(".site-footer").replaceChildren());
    await page.locator(".site-footer #loopx-analytics-settings").waitFor();
    await page.locator(".language-toggle").click();
    assert.equal(collectionRequests.length, beforeWithdrawal, "switching after withdrawal sends no events");
    if (await access(resolve(out, "docs/index.html")).then(() => true, () => false)) {
      await page.goto(`${origin}/loopx/docs/`);
      await page.locator("#loopx-analytics-settings").waitFor();
      assert.equal(tagRequests.length, 2, "rejection shared with documentation pages");
    }
    await checkLanguageEditions(page, origin + base);
    await context.close();
  }
  assert.equal(inject("").status, 0);
  assert.equal(await readFile(resolve(out, "index.html"), "utf8"), initial, "disable removes injection");
  await assert.rejects(access(resolve(out, "site-assets/analytics.js")));
  await assert.rejects(access(resolve(out, "site-assets/analytics-consent.css")));
  console.log("Analytics smoke passed with intercepted requests, locale metadata parity, page view counts, consent, withdrawal, cookie cleanup, footer replacement, disabled mode, DNT and GPC");
} finally {
  await browser?.close();
  await rm(out, { recursive: true, force: true });
}
