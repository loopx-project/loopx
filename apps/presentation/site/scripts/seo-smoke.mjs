import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { access, readFile } from "node:fs/promises";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { gunzipSync } from "node:zlib";
import { readLoopxVersion } from "./seo-build-utils.mjs";

const directory = resolve(process.argv[2] ?? fileURLToPath(new URL("../dist", import.meta.url)));
const withDocs = process.argv.includes("--with-docs");
const origin = "https://loopx-project.github.io/loopx/";
const expectedSocialPreviewUrl = `${origin}social-preview.png`;
const repoRoot = fileURLToPath(new URL("../../../../", import.meta.url));
const expectedVersion = await readLoopxVersion(repoRoot);

// Keep Search Console ownership verification untouched and avoid useless subpath robots.txt.
assert.equal(
  await readFile(resolve(directory, "google5a493c86e5bde9bc.html"), "utf8"),
  await readFile(new URL("../public/google5a493c86e5bde9bc.html", import.meta.url), "utf8"),
  "preserve Search Console verification file unchanged",
);
assert.equal(existsSync(resolve(directory, "robots.txt")), false, "do not publish a non-root /loopx/robots.txt");

// Validate the 1200x630 PNG social preview card via its PNG signature and IHDR dimensions.
const socialPreviewBytes = await readFile(resolve(directory, "social-preview.png"));
assert.deepEqual(
  [...socialPreviewBytes.subarray(0, 8)],
  [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a],
  "social-preview.png must be a valid PNG",
);
assert.equal(socialPreviewBytes.subarray(12, 16).toString("ascii"), "IHDR");
assert.equal(socialPreviewBytes.readUInt32BE(16), 1200, "social-preview.png width must be 1200");
assert.equal(socialPreviewBytes.readUInt32BE(20), 630, "social-preview.png height must be 630");

function assembledSourceFallback(siteRelPath) {
  if (siteRelPath === "install.sh") return resolve(repoRoot, "scripts/install-from-github.sh");
  if (siteRelPath === "benchmarks/deepswe/behavior-discovery/") {
    return resolve(repoRoot, "benchmark/deepswe/behavior-discovery/index.html");
  }
  if (siteRelPath.startsWith("docs/showcases/") && siteRelPath.endsWith(".html")) {
    return resolve(repoRoot, siteRelPath);
  }
  return null;
}

async function validateMarkdownDiscoveryDoc(fileName) {
  const published = await readFile(resolve(directory, fileName), "utf8");
  assert.equal(
    published,
    await readFile(new URL(`../public/${fileName}`, import.meta.url), "utf8"),
    `publish ${fileName} unchanged`,
  );
  for (const [, href] of published.matchAll(/\]\((https:\/\/[^)\s]+)\)/g)) {
    const url = new URL(href);
    if (url.hostname === "github.com" && url.pathname.startsWith("/loopx-project/loopx/")) {
      const sourcePath = url.pathname.replace(/^\/loopx-project\/loopx\/(?:blob|tree)\/main\//, "");
      if (sourcePath !== url.pathname) await access(resolve(repoRoot, sourcePath));
    }
    if (href.startsWith(origin)) {
      const path = url.pathname.slice(new URL(origin).pathname.length);
      const builtTarget = resolve(directory, path, path.endsWith("/") || !path ? "index.html" : "");
      if (withDocs || (!path.startsWith("docs/") && !assembledSourceFallback(path))) {
        await access(builtTarget);
      } else {
        const fallback = assembledSourceFallback(path);
        if (fallback) await access(fallback);
      }
    }
  }
  return published;
}

// Agent and LLM discovery must survive both Vite and the assembled Pages export.
const skill = await validateMarkdownDiscoveryDoc("skill.md");
assert.match(skill, /^---\nname: [a-z0-9-]+\ndescription: .+\n---\n/);

const llms = await validateMarkdownDiscoveryDoc("llms.txt");
assert.match(llms, /^# LoopX\n\n> LoopX is the open, local-first, stateful control plane/);
for (const requiredLink of [
  `${origin}skill.md`,
  `${origin}sitemap.xml`,
  `${origin}zh/`,
  `${origin}blog/feed.xml`,
  `${origin}blog/zh/feed.xml`,
]) {
  assert(llms.includes(requiredLink), `llms.txt discovers ${requiredLink}`);
}

const titles = new Set();
const prerenderedRoutes = [
  { path: "", zhPath: "zh/", locale: "en", subject: "long-running" },
  { path: "benchmarks/swe-marathon/", zhPath: "zh/benchmarks/swe-marathon/", locale: "en", subject: "SWE-Marathon" },
  { path: "benchmarks/lhtb/", zhPath: "zh/benchmarks/lhtb/", locale: "en", subject: "LHTB" },
  { path: "lab/time-machine/", zhPath: "zh/lab/time-machine/", locale: "en", subject: "Time Machine" },
  { path: "lab/delegation/", zhPath: "zh/lab/delegation/", locale: "en", subject: "Delegation Lab" },
  { path: "zh/", enPath: "", locale: "zh-CN", subject: "长程" },
  { path: "zh/benchmarks/swe-marathon/", enPath: "benchmarks/swe-marathon/", locale: "zh-CN", subject: "SWE-Marathon" },
  { path: "zh/benchmarks/lhtb/", enPath: "benchmarks/lhtb/", locale: "zh-CN", subject: "LHTB" },
  { path: "zh/lab/time-machine/", enPath: "lab/time-machine/", locale: "zh-CN", subject: "时光机" },
  { path: "zh/lab/delegation/", enPath: "lab/delegation/", locale: "zh-CN", subject: "委派实验室" },
];

for (const route of prerenderedRoutes) {
  const { path, locale, subject } = route;
  const enUrl = `${origin}${route.enPath ?? path}`;
  const zhUrl = `${origin}${route.zhPath ?? path}`;
  const expectedCanonical = locale === "en" ? enUrl : zhUrl;
  const html = await readFile(resolve(directory, path, "index.html"), "utf8");

  assert(html.includes(`<html lang="${locale}">`), `${path}: static html lang=${locale}`);
  const title = html.match(/<title>(.*?)<\/title>/s)?.[1];
  assert(title?.toLowerCase().includes(subject.toLowerCase()), `${path}: descriptive title`);
  assert(!titles.has(title), `page titles must be distinct: ${title}`);
  titles.add(title);
  assert.equal((html.match(/<h1(?:\s|>)/g) ?? []).length, 1, `${path}: one static primary heading`);
  assert((html.match(/<h2(?:\s|>)/g) ?? []).length >= (path.endsWith("lab/time-machine/") ? 1 : 2), `${path}: real sections before JavaScript`);
  assert(html.includes('id="root">') && !html.includes('id="root"></div>'), `${path}: populated React root`);
  assert.equal((html.match(/rel="canonical"/g) ?? []).length, 1);
  assert(html.includes(`rel="canonical" href="${expectedCanonical}"`), `${path}: canonical matches route`);
  assert(html.includes(`rel="alternate" hreflang="en" href="${enUrl}"`), `${path}: hreflang=en`);
  assert(html.includes(`rel="alternate" hreflang="zh-CN" href="${zhUrl}"`), `${path}: hreflang=zh-CN`);
  assert(html.includes(`rel="alternate" hreflang="x-default" href="${enUrl}"`), `${path}: hreflang=x-default`);
  const feed = locale === "en" ? "blog/feed.xml" : "blog/zh/feed.xml";
  assert.deepEqual(Array.from(html.matchAll(/<link [^>]*type="application\/atom\+xml"[^>]*href="([^"]+)"/g), m => m[1]),
    [origin + feed], `${path}: discovers only its own language's Atom feed`);
  assert(html.includes(`property="og:locale" content="${locale === "en" ? "en_US" : "zh_CN"}"`));
  assert(html.includes(`property="og:image:alt" content="${title}"`));
  assert(html.includes(`property="og:image" content="${expectedSocialPreviewUrl}"`), `${path}: og:image`);
  assert(html.includes(`name="twitter:image" content="${expectedSocialPreviewUrl}"`), `${path}: twitter:image`);
  assert(html.includes('name="twitter:card" content="summary_large_image"'), `${path}: summary_large_image`);

  const structured = JSON.parse(html.match(/<script id="loopx-page-schema" type="application\/ld\+json">(.*?)<\/script>/s)?.[1] ?? "null");
  if (path === "" || path === "zh/") {
    const footer = html.match(/<footer class="site-footer">(.*?)<\/footer>/s)?.[1] ?? "";
    const basePath = html.match(/<script\b[^>]*\bsrc="([^"]*)site-assets\/[^"]+"/)?.[1];
    assert(basePath !== undefined, "homepage contains the built application script");
    assert(footer.includes(`href="${basePath}skill.md"`), "homepage footer discovers the skill under the built base");
    assert.equal(structured?.["@type"], "SoftwareSourceCode");
    assert.equal(structured?.inLanguage, locale);
    assert.equal(structured?.url, expectedCanonical);
    assert.equal(structured?.codeRepository, "https://github.com/loopx-project/loopx");
    assert.equal(structured?.version, expectedVersion);
    assert(Array.isArray(structured?.programmingLanguage) && structured.programmingLanguage.includes("TypeScript"));
    assert(Array.isArray(structured?.runtimePlatform) && structured.runtimePlatform.length >= 2);
    assert(typeof structured?.operatingSystem === "string" && structured.operatingSystem.includes("macOS"));
    assert(html.includes("lab/time-machine/"), "homepage discovers the interactive research experience");
    assert(html.includes("lab/delegation/"), "homepage discovers the delegation exercise");
  }

  if (path.endsWith("benchmarks/swe-marathon/") || path.endsWith("benchmarks/lhtb/")) {
    assert.equal(structured?.["@type"], "TechArticle", `${path}: TechArticle JSON-LD`);
    assert.equal(structured?.mainEntityOfPage, expectedCanonical);
    assert.equal(structured?.url, expectedCanonical);
    assert.equal(structured?.inLanguage, locale);
    assert.match(structured?.datePublished ?? "", /^\d{4}-\d{2}-\d{2}$/);
    assert.match(structured?.dateModified ?? "", /^\d{4}-\d{2}-\d{2}$/);
  }

  if (path === "lab/time-machine/") {
    assert(html.includes("Local results improved."), "question exists before JavaScript");
    assert(html.includes("c858f51021dc1c1cf08263f9c04b692a5e29b40b"), "immutable archive remains accessible without JavaScript");
    const base = html.match(/<script\b[^>]*\bsrc="([^"]*)site-assets\/[^"]+"/)?.[1];
    assert(html.includes(`href="${base}"`), "return link preserves deployment base");
    const scenes = JSON.parse(await readFile(new URL("../src/time-machine/scenes.json", import.meta.url)));
    for (const scene of scenes) {
      assert.equal(
        await readFile(resolve(directory, path, "data", scene.file), "utf8"),
        await readFile(new URL(`../public/lab/time-machine/data/${scene.file}`, import.meta.url), "utf8"),
        "capture copied unchanged",
      );
    }
  }
  if (path === "zh/lab/time-machine/") {
    assert(html.includes("如果你在场"), "Chinese static question exists before JavaScript");
  }

  const description = html.match(/<meta name="description" content="([^"]+)"/)?.[1];
  const minDescLen = locale === "zh-CN" ? 24 : 50;
  assert(description && description.length > minDescLen && description.length < 240, `${path}: useful snippet`);
  assert(html.includes(`property="og:description" content="${description}"`));
  assert(html.includes(`property="og:url" content="${expectedCanonical}"`));
  assert(html.includes(`name="twitter:title" content="${title}"`));
  assert(!/rel="[^"]*noreferrer/.test(html), `${path}: public referrals retained`);
  assert(!/file:\/\/|\/Users\/|node_modules\//.test(html), `${path}: no build paths`);
  for (const [, asset] of html.matchAll(/(?:src|href)="([^"?#]*site-assets\/[^"?#]+)"/g)) {
    await access(resolve(directory, "site-assets", asset.split("site-assets/")[1]));
  }
}

// Validate bilingual Atom feeds and BlogPosting JSON-LD + social cards.
for (const [feedRelPath, expectedLang, sampleArticleRelPath] of [
  ["blog/feed.xml", "en", "blog/oar-integration-architecture/index.html"],
  ["blog/zh/feed.xml", "zh-CN", "blog/zh/oar-integration-architecture/index.html"],
]) {
  const feed = await readFile(resolve(directory, feedRelPath), "utf8");
  assert(feed.includes('<feed xmlns="http://www.w3.org/2005/Atom"'), `${feedRelPath}: valid Atom root`);
  assert(feed.includes(`xml:lang="${expectedLang}"`), `${feedRelPath}: xml:lang`);
  assert(feed.includes(`href="${origin}${feedRelPath}"`), `${feedRelPath}: self link`);
  assert((feed.match(/<entry>/g) ?? []).length >= 10, `${feedRelPath}: contains published blog entries`);

  const articleHtml = await readFile(resolve(directory, sampleArticleRelPath), "utf8");
  assert(articleHtml.includes('name="twitter:card" content="summary_large_image"'), `${sampleArticleRelPath}: summary_large_image`);
  assert(articleHtml.includes('property="og:image" content="https://loopx-project.github.io/loopx/'), `${sampleArticleRelPath}: absolute og:image`);
  assert(articleHtml.includes('name="twitter:image" content="https://loopx-project.github.io/loopx/'), `${sampleArticleRelPath}: absolute twitter:image`);
  assert(articleHtml.includes(`href="${origin}${feedRelPath}"`), `${sampleArticleRelPath}: Atom feed alternate link`);
  const blogJsonLd = JSON.parse(articleHtml.match(/<script type="application\/ld\+json">(.*?)<\/script>/s)?.[1] ?? "null");
  assert.equal(blogJsonLd?.["@type"], "BlogPosting", `${sampleArticleRelPath}: BlogPosting JSON-LD`);
  assert.equal(blogJsonLd?.inLanguage, expectedLang);
  assert.match(blogJsonLd?.datePublished ?? "", /^\d{4}-\d{2}-\d{2}$/);
  assert.match(blogJsonLd?.dateModified ?? "", /^\d{4}-\d{2}-\d{2}$/);
}

const sitemap = await readFile(resolve(directory, "sitemap-pages.xml"), "utf8");
const urlBlocks = [...sitemap.matchAll(/<url>([\s\S]*?)<\/url>/g)].map((m) => m[1]);
const locations = urlBlocks.map((block) => block.match(/<loc>(.*?)<\/loc>/)?.[1]).filter(Boolean);
assert.equal(urlBlocks.length, locations.length, "every sitemap <url> has a <loc>");
assert.equal(new Set(locations).size, locations.length, "no duplicate sitemap URLs");
for (const block of urlBlocks) {
  const lastmod = block.match(/<lastmod>(.*?)<\/lastmod>/)?.[1];
  assert.match(lastmod ?? "", /^\d{4}-\d{2}-\d{2}$/, "every sitemap-pages entry includes YYYY-MM-DD <lastmod>");
}
assert(locations.includes(origin) && locations.includes(`${origin}zh/`) && locations.includes(`${origin}blog/zh/`));
assert(!locations.some((url) => url.includes("/developers/projections") || url.includes("/frontstage")), "exclude operator shells and redirects from sitemap");

for (const url of locations) {
  assert(url.startsWith(origin) && !/[?#]/.test(url), `canonical sitemap URL: ${url}`);
  const path = url.slice(origin.length);
  const html = await readFile(resolve(directory, path, path.endsWith("/") || !path ? "index.html" : ""), "utf8");
  assert(html.includes(`rel="canonical" href="${url}"`), `self-canonical sitemap target: ${url}`);
  assert(!/<meta[^>]+noindex/i.test(html), `sitemap target must not carry noindex: ${url}`);
}

if (existsSync(resolve(directory, "developers/projections/index.html"))) {
  const projectionsHtml = await readFile(resolve(directory, "developers/projections/index.html"), "utf8");
  assert(/<meta\s+name="robots"\s+content="noindex">/i.test(projectionsHtml), "developers/projections carries noindex");
  for (const [redirectRoute, expectedTarget] of [
    ["frontstage/index.html", `${origin}docs/showcases/index.en.html`],
    ["frontstage/developer/index.html", `${origin}developers/projections/`],
    ["deprecated/frontstage/ops/index.html", `${origin}docs/guides/personal-workspace-user-guide/`],
  ]) {
    const redirectHtml = await readFile(resolve(directory, redirectRoute), "utf8");
    assert(redirectHtml.includes(`rel="canonical" href="${expectedTarget}"`), `${redirectRoute}: absolute canonical`);
  }
  for (const assembledUrl of [
    `${origin}benchmarks/deepswe/behavior-discovery/`,
    `${origin}docs/showcases/index.en.html`,
    `${origin}docs/showcases/index.html`,
  ]) {
    assert(locations.includes(assembledUrl), `assembled sitemap includes ${assembledUrl}`);
  }
}

if (withDocs) {
  const index = await readFile(resolve(directory, "sitemap.xml"), "utf8");
  const seenAcrossSitemaps = new Map();
  for (const [, url] of index.matchAll(/<loc>(.*?)<\/loc>/g)) {
    const childRel = url.slice(origin.length);
    const childXml = await readFile(resolve(directory, childRel), "utf8");
    if (childRel.startsWith("docs/")) {
      const compressed = await readFile(resolve(directory, childRel + ".gz"));
      assert(gunzipSync(compressed).equals(Buffer.from(childXml)), `${childRel}: compressed sitemap differs`);
    }
    for (const [, childLoc] of childXml.matchAll(/<loc>(.*?)<\/loc>/g)) {
      const target = childLoc.replace(/\/index\.html$/, "/");
      const prior = seenAcrossSitemaps.get(target);
      assert(!prior, `duplicate target in ${childRel} and ${prior}: ${childLoc}`);
      seenAcrossSitemaps.set(target, childRel);
    }
  }
  assert(!existsSync(resolve(directory, "docs/overrides/main.html")), "MkDocs theme sources stay private to the build");
  const architecture = await readFile(resolve(directory, "docs/architecture/index.html"), "utf8");
  assert(architecture.includes('href="https://github.com/loopx-project/loopx/edit/main/docs/architecture.md"'),
    "the architecture directory must serve the navigation target, not its README");
  for (const docsHtmlRel of ["docs/index.html", "docs/book/index.html", "docs/book/en/index.html"]) {
    const docsHtml = await readFile(resolve(directory, docsHtmlRel), "utf8");
    assert(docsHtml.includes(`property="og:image" content="${expectedSocialPreviewUrl}"`), `${docsHtmlRel}: og:image`);
    assert(docsHtml.includes(`name="twitter:image" content="${expectedSocialPreviewUrl}"`), `${docsHtmlRel}: twitter:image`);
    assert(docsHtml.includes('name="twitter:card" content="summary_large_image"'), `${docsHtmlRel}: summary_large_image`);
  }
  const zhBookHtml = await readFile(resolve(directory, "docs/book/index.html"), "utf8");
  assert(zhBookHtml.includes("中文开发者手册"), "Chinese Developer Book uses Chinese site_description");
}
console.log(`SEO publication: skill.md, llms.txt, 1200x630 social card, 10 EN/ZH prerendered routes, Atom feeds, JSON-LD, and ${locations.length} canonical sitemap targets passed`);
