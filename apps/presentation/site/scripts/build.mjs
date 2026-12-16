// Generate the same public React content at build time; no live state or browser.
import { build } from "vite";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { parseArgs } from "node:util";
import { fetchLatestDesktopDownload } from "./desktop-download.ts";
import { pageHead, pageMetadata, siteUrl, socialPreviewImageUrl } from "../src/page-metadata.ts";
import {
  enrichBlogAndWriteFeeds,
  escapeXml as escape,
  readLoopxVersion,
  resolveGitLastmod,
  resolveHeadDate,
  writePagesSitemap,
} from "./seo-build-utils.mjs";

const root = fileURLToPath(new URL("../", import.meta.url));
const repoRoot = resolve(root, "../../..");
const { values } = parseArgs({ options: {
  base: { type: "string", default: process.env.LOOPX_SITE_BASE ?? "/" },
  outDir: { type: "string", default: "dist" },
} });
const outDir = resolve(root, values.outDir);
// Resolve before replacing output; a failed API/readiness check keeps the prior build.
// Pages opts in; ordinary offline builds/tests keep App.tsx's known preview.
const desktopDownload = process.env.LOOPX_SITE_RESOLVE_DESKTOP_RELEASE === "1"
  ? await fetchLatestDesktopDownload({ token: process.env.GH_TOKEN }) : undefined;
if (desktopDownload) console.log(`Homepage Mac download: v${desktopDownload.version}`);
const loopxVersion = await readLoopxVersion(repoRoot);
const options = { root, base: values.base,
  define: desktopDownload
    ? { "import.meta.env.VITE_LOOPX_MAC_APP_VERSION": JSON.stringify(desktopDownload.version) } : {} };
await build({ ...options, build: { outDir, emptyOutDir: true } });
// Keep temporary SSR dependencies resolvable, but outside the published output.
const cache = resolve(root, "node_modules/.cache");
await mkdir(cache, { recursive: true });
const serverDir = await mkdtemp(resolve(cache, "public-site-ssr-"));
try {
  await build({ ...options, publicDir: false, build: {
    ssr: resolve(root, "src/render-static.tsx"), outDir: serverDir, emptyOutDir: true,
  } });
  const { render } = await import(pathToFileURL(resolve(serverDir, "render-static.js")));
  const template = await readFile(resolve(outDir, "index.html"), "utf8");
  const headDate = resolveHeadDate(repoRoot);

  for (const key of Object.keys(pageMetadata)) {
    const editions = { en: pageHead(key, "en"), zh: pageHead(key, "zh") };
    const enUrl = editions.en.canonical;
    const zhUrl = editions.zh.canonical;

    for (const [locale, edition] of Object.entries(editions)) {
      const { routePath, canonical, htmlLang, feedUrl, feedTitle, title, isResearchBrief, meta, schema } = edition;
      const ogType = isResearchBrief ? "article" : "website";
      const localizedTags = Object.entries(meta).flatMap(([attribute, fields]) =>
        Object.entries(fields).map(([name, content]) => `<meta ${attribute}="${name}" content="${escape(content)}">`),
      );

      let structuredData = null;
      if (key === "home") {
        structuredData = {
          "@context": "https://schema.org",
          "@type": "SoftwareSourceCode",
          name: "LoopX",
          version: loopxVersion,
          ...schema,
          image: socialPreviewImageUrl,
          codeRepository: "https://github.com/loopx-project/loopx",
          license: "https://www.apache.org/licenses/LICENSE-2.0",
          programmingLanguage: ["TypeScript", "Python"],
          runtimePlatform: ["Node.js 24.21.0+", "Python 3.11+"],
          operatingSystem: "macOS, Linux, Windows",
        };
      } else if (isResearchBrief) {
        const datePublished = key === "sweMarathon" ? "2026-09-18" : "2026-10-16";
        const sourceDate = resolveGitLastmod(
          repoRoot,
          key === "sweMarathon"
            ? ["apps/presentation/site/src/SweMarathonBrief.tsx", "benchmark/swe-marathon"]
            : ["apps/presentation/site/src/LhtbBrief.tsx", "benchmark/LHTB/studies/five-arm-gpt56sol-max"],
        );
        const dateModified = sourceDate && sourceDate >= datePublished ? sourceDate : (headDate >= datePublished ? headDate : datePublished);
        structuredData = {
          "@context": "https://schema.org",
          "@type": "TechArticle",
          ...schema,
          datePublished,
          dateModified,
          author: {
            "@type": "Organization",
            name: "LoopX Project",
            url: "https://github.com/loopx-project/loopx",
          },
          publisher: {
            "@type": "Organization",
            name: "LoopX",
            url: siteUrl,
          },
          image: socialPreviewImageUrl,
        };
      }

      const head = `
    <title>${escape(title)}</title>
    ${localizedTags.join("\n    ")}
    <link rel="canonical" href="${canonical}">
    <link rel="alternate" hreflang="en" href="${enUrl}">
    <link rel="alternate" hreflang="zh-CN" href="${zhUrl}">
    <link rel="alternate" hreflang="x-default" href="${enUrl}">
    <link rel="alternate" type="application/atom+xml" title="${escape(feedTitle)}" href="${feedUrl}">
    <meta property="og:type" content="${ogType}">
    <meta property="og:site_name" content="LoopX">
    <meta property="og:image" content="${socialPreviewImageUrl}">
    <meta property="og:image:width" content="1200">
    <meta property="og:image:height" content="630">
    <meta name="twitter:card" content="summary_large_image">
    <meta name="twitter:image" content="${socialPreviewImageUrl}">
    ${structuredData ? `<script id="loopx-page-schema" type="application/ld+json">${JSON.stringify(structuredData)}</script>` : ""}
`;
      const html = template
        .replace('<html lang="en">', `<html lang="${htmlLang}">`)
        .replace(/<title>[\s\S]*?<\/title>\s*/g, "")
        .replace(/<meta\s+(?:name="description"|property="og:[^"]+")[\s\S]*?>\s*/g, "")
        .replace("</head>", `${head}</head>`)
        .replace('<div id="root"></div>', () => `<div id="root">${render(key, locale)}</div>`);
      const target = resolve(outDir, routePath, "index.html");
      await mkdir(dirname(target), { recursive: true });
      await writeFile(target, html);
    }
  }

  await enrichBlogAndWriteFeeds(outDir);
  await writePagesSitemap(outDir, { repoRoot });
} finally {
  await rm(serverDir, { recursive: true, force: true });
}
