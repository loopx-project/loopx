import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { readdir, readFile, writeFile } from "node:fs/promises";
import { relative, resolve, sep } from "node:path";
import { gzipSync } from "node:zlib";
import { blogFeeds, siteUrl, socialPreviewImageUrl } from "../src/page-metadata.ts";

const ENGLISH_MONTHS = {
  january: "01",
  february: "02",
  march: "03",
  april: "04",
  may: "05",
  june: "06",
  july: "07",
  august: "08",
  september: "09",
  october: "10",
  november: "11",
  december: "12",
};

export function escapeXml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll('"', "&quot;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

function unescapeHtml(value) {
  return String(value)
    .replaceAll("&quot;", '"')
    .replaceAll("&#39;", "'")
    .replaceAll("&#x27;", "'")
    .replaceAll("&lt;", "<")
    .replaceAll("&gt;", ">")
    .replaceAll("&amp;", "&");
}

function stripTags(value) {
  return unescapeHtml(String(value).replace(/<[^>]*>/g, "")).replace(/\s+/g, " ").trim();
}

function isIsoDate(value) {
  return typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value);
}

function normalizeIsoDate(raw) {
  if (!raw) return null;
  const trimmed = String(raw).trim();
  if (/^\d{4}-\d{2}-\d{2}$/.test(trimmed)) return trimmed;
  if (/^\d{4}-\d{2}$/.test(trimmed)) return `${trimmed}-01`;
  return null;
}

export async function readLoopxVersion(repoRoot) {
  const pyproject = await readFile(resolve(repoRoot, "pyproject.toml"), "utf8");
  const match = pyproject.match(/^version\s*=\s*"([^"]+)"/m);
  if (!match) {
    throw new Error("pyproject.toml [project].version is missing");
  }
  return match[1];
}

const gitDateCache = new Map();

export function resolveGitLastmod(repoRoot, sourcePaths = []) {
  const key = `${repoRoot}::${sourcePaths.join("|")}`;
  if (gitDateCache.has(key)) return gitDateCache.get(key);
  const args = ["-C", repoRoot, "log", "-1", "--format=%cs"];
  if (sourcePaths.length > 0) {
    args.push("--", ...sourcePaths);
  } else {
    args.push("HEAD");
  }
  const result = spawnSync("git", args, { encoding: "utf8" });
  const date = result.status === 0 ? result.stdout.trim() : "";
  const valid = isIsoDate(date) ? date : null;
  gitDateCache.set(key, valid);
  return valid;
}

export function resolveHeadDate(repoRoot) {
  return resolveGitLastmod(repoRoot, []) ?? new Date().toISOString().slice(0, 10);
}

function parseUpdatedDate(text, defaultYear) {
  const plain = stripTags(text);
  const enFull = plain.match(
    /Updated\s+(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2})(?:,\s*(\d{4}))?/i,
  );
  if (enFull) {
    const month = ENGLISH_MONTHS[enFull[1].toLowerCase()];
    const day = enFull[2].padStart(2, "0");
    const year = enFull[3] ?? defaultYear;
    return `${year}-${month}-${day}`;
  }
  const enMonthOnly = plain.match(
    /Updated\s+(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{4})/i,
  );
  if (enMonthOnly) {
    const month = ENGLISH_MONTHS[enMonthOnly[1].toLowerCase()];
    return `${enMonthOnly[2]}-${month}-01`;
  }
  const zhMatch = plain.match(/(?:(\d{4})\s*年\s*)?(\d{1,2})\s*月(?:\s*(\d{1,2})\s*日)?\s*(?:更新|修订)/);
  if (zhMatch) {
    const year = zhMatch[1] ?? defaultYear;
    const month = zhMatch[2].padStart(2, "0");
    const day = (zhMatch[3] ?? "01").padStart(2, "0");
    return `${year}-${month}-${day}`;
  }
  return null;
}

function extractMetaContent(html, attribute, name) {
  const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const forward = html.match(
    new RegExp(`<meta\\b[^>]*\\b${attribute}=["']${escaped}["'][^>]*\\bcontent=["']([^"']*)["'][^>]*>`, "i"),
  );
  if (forward) return unescapeHtml(forward[1]);
  const reverse = html.match(
    new RegExp(`<meta\\b[^>]*\\bcontent=["']([^"']*)["'][^>]*\\b${attribute}=["']${escaped}["'][^>]*>`, "i"),
  );
  return reverse ? unescapeHtml(reverse[1]) : null;
}

function ensureHeadMetadata(html, {
  title,
  description,
  canonical,
  defaultSocialImage,
  feedTitle,
  feedUrl,
  jsonLd,
}) {
  let next = html;
  const existingOgImage = extractMetaContent(next, "property", "og:image");
  const socialImage = existingOgImage || defaultSocialImage;
  const additions = [];

  if (!existingOgImage) {
    additions.push(
      `  <meta property="og:image" content="${escapeXml(socialImage)}">`,
      `  <meta property="og:image:width" content="1200">`,
      `  <meta property="og:image:height" content="630">`,
      `  <meta property="og:image:alt" content="${escapeXml(title)}">`,
    );
  }

  if (/<meta\b[^>]*\bname=["']twitter:card["'][^>]*>/i.test(next)) {
    next = next.replace(
      /<meta\b[^>]*\bname=["']twitter:card["'][^>]*>/gi,
      `<meta name="twitter:card" content="summary_large_image">`,
    );
  } else {
    additions.push(`  <meta name="twitter:card" content="summary_large_image">`);
  }

  if (!extractMetaContent(next, "name", "twitter:title")) {
    additions.push(`  <meta name="twitter:title" content="${escapeXml(title)}">`);
  }
  if (!extractMetaContent(next, "name", "twitter:description") && description) {
    additions.push(`  <meta name="twitter:description" content="${escapeXml(description)}">`);
  }
  if (!extractMetaContent(next, "name", "twitter:image")) {
    additions.push(`  <meta name="twitter:image" content="${escapeXml(socialImage)}">`);
  }
  if (feedUrl && !/<link\b[^>]*\btype=["']application\/atom\+xml["'][^>]*>/i.test(next)) {
    additions.push(
      `  <link rel="alternate" type="application/atom+xml" title="${escapeXml(feedTitle)}" href="${escapeXml(feedUrl)}">`,
    );
  }
  if (jsonLd && !/<script\b[^>]*\btype=["']application\/ld\+json["'][^>]*>/i.test(next)) {
    additions.push(`  <script type="application/ld+json">${JSON.stringify(jsonLd)}</script>`);
  }

  if (additions.length > 0) {
    next = next.replace("</head>", `${additions.join("\n")}\n</head>`);
  }
  return { html: next, socialImage, canonical };
}

function buildAtomFeedXml({
  feedUrl,
  blogUrl,
  htmlLang,
  title,
  subtitle,
  entries,
}) {
  const latestUpdated = entries.reduce(
    (max, item) => (item.dateModified > max ? item.dateModified : max),
    entries[0]?.dateModified ?? "2026-09-01",
  );
  const entryXml = entries
    .map(
      (entry) => `  <entry>
    <id>${escapeXml(entry.url)}</id>
    <title>${escapeXml(entry.title)}</title>
    <link rel="alternate" type="text/html" href="${escapeXml(entry.url)}"/>
    <published>${entry.datePublished}T00:00:00Z</published>
    <updated>${entry.dateModified}T00:00:00Z</updated>
    <author><name>${escapeXml(entry.authorName)}</name>${entry.authorUrl ? `<uri>${escapeXml(entry.authorUrl)}</uri>` : ""}</author>
    <summary type="text">${escapeXml(entry.description)}</summary>
  </entry>`,
    )
    .join("\n");

  return `<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xml:lang="${escapeXml(htmlLang)}">
  <id>${escapeXml(blogUrl)}</id>
  <title>${escapeXml(title)}</title>
  <subtitle>${escapeXml(subtitle)}</subtitle>
  <updated>${latestUpdated}T00:00:00Z</updated>
  <link rel="self" type="application/atom+xml" href="${escapeXml(feedUrl)}"/>
  <link rel="alternate" type="text/html" href="${escapeXml(blogUrl)}"/>
  <author><name>LoopX Project</name><uri>https://github.com/loopx-project/loopx</uri></author>
${entryXml}
</feed>
`;
}

export async function enrichBlogAndWriteFeeds(outDir) {
  const blogRoot = resolve(outDir, "blog");
  if (!existsSync(blogRoot)) return;

  const locales = [
    {
      dir: blogRoot,
      ...blogFeeds.en,
      blogUrl: `${siteUrl}blog/`,
      feedSubtitle: "Design, engineering, and field notes on long-horizon agents.",
    },
    {
      dir: resolve(blogRoot, "zh"),
      ...blogFeeds.zh,
      blogUrl: `${siteUrl}blog/zh/`,
      feedSubtitle: "关于长程 Agent 的设计、工程与实践。",
    },
  ];

  for (const locale of locales) {
    const indexPath = resolve(locale.dir, "index.html");
    if (!existsSync(indexPath)) continue;
    const indexHtml = await readFile(indexPath, "utf8");
    const entries = [];

    for (const [, listing] of indexHtml.matchAll(/<article class="post-listing">([\s\S]*?)<\/article>/g)) {
      const slug = listing.match(/<h2><a href="([^"/]+)\/"/)?.[1];
      const rawDate = listing.match(/<p class="listing-date"><time datetime="([^"]+)"/)?.[1];
      if (!slug || !rawDate) continue;
      const datePublished = normalizeIsoDate(rawDate);
      if (!datePublished) continue;
      const defaultYear = datePublished.slice(0, 4);
      const listingHeading = stripTags(listing.match(/<h2><a [^>]+>([\s\S]*?)<\/a><\/h2>/)?.[1] ?? slug);
      const listingSummary = stripTags(listing.match(/<\/h2>\s*<p>([\s\S]*?)<\/p>/)?.[1] ?? "");

      const articlePath = resolve(locale.dir, slug, "index.html");
      if (!existsSync(articlePath)) continue;
      const articleSource = await readFile(articlePath, "utf8");
      const canonical =
        articleSource.match(/<link\s+rel="canonical"\s+href="([^"]+)"/i)?.[1] ??
        `${locale.blogUrl}${slug}/`;
      const ogTitle =
        extractMetaContent(articleSource, "property", "og:title") ??
        stripTags(articleSource.match(/<h1\b[^>]*>([\s\S]*?)<\/h1>/)?.[1] ?? listingHeading);
      const description =
        extractMetaContent(articleSource, "name", "description") ??
        extractMetaContent(articleSource, "property", "og:description") ??
        listingSummary;
      const bylineBlock = articleSource.match(/<div class="byline">([\s\S]*?)<\/div>/)?.[1] ?? "";
      const authorLink = bylineBlock.match(/<a\s+href="([^"]+)"[^>]*>([\s\S]*?)<\/a>/);
      const authorName = authorLink ? stripTags(authorLink[2]) : "LoopX Project";
      const authorUrl = authorLink ? unescapeHtml(authorLink[1]) : "https://github.com/loopx-project/loopx";
      const updatedCandidate =
        parseUpdatedDate(bylineBlock, defaultYear) ??
        parseUpdatedDate(listing, defaultYear) ??
        datePublished;
      const dateModified = updatedCandidate >= datePublished ? updatedCandidate : datePublished;
      const imageForJsonLd =
        extractMetaContent(articleSource, "property", "og:image") || socialPreviewImageUrl;

      const jsonLd = {
        "@context": "https://schema.org",
        "@type": "BlogPosting",
        headline: ogTitle,
        description,
        datePublished,
        dateModified,
        inLanguage: locale.htmlLang,
        author: authorLink
          ? { "@type": "Person", name: authorName, url: authorUrl }
          : { "@type": "Organization", name: authorName, url: authorUrl },
        publisher: {
          "@type": "Organization",
          name: "LoopX",
          url: siteUrl,
        },
        image: imageForJsonLd,
        url: canonical,
        mainEntityOfPage: canonical,
      };

      const enrichedArticle = ensureHeadMetadata(articleSource, {
        title: ogTitle,
        description,
        canonical,
        defaultSocialImage: socialPreviewImageUrl,
        feedTitle: locale.feedTitle,
        feedUrl: locale.feedUrl,
        jsonLd,
      });
      if (enrichedArticle.html !== articleSource) {
        await writeFile(articlePath, enrichedArticle.html, "utf8");
      }

      entries.push({
        slug,
        url: canonical,
        title: ogTitle,
        description,
        datePublished,
        dateModified,
        authorName,
        authorUrl,
      });
    }

    const indexTitle =
      extractMetaContent(indexHtml, "property", "og:title") ??
      stripTags(indexHtml.match(/<title>([\s\S]*?)<\/title>/)?.[1] ?? locale.feedTitle);
    const indexDescription =
      extractMetaContent(indexHtml, "name", "description") ?? locale.feedSubtitle;
    const enrichedIndex = ensureHeadMetadata(indexHtml, {
      title: indexTitle,
      description: indexDescription,
      canonical: locale.blogUrl,
      defaultSocialImage: socialPreviewImageUrl,
      feedTitle: locale.feedTitle,
      feedUrl: locale.feedUrl,
      jsonLd: {
        "@context": "https://schema.org",
        "@type": "Blog",
        name: indexTitle,
        description: indexDescription,
        inLanguage: locale.htmlLang,
        url: locale.blogUrl,
        image: socialPreviewImageUrl,
        publisher: {
          "@type": "Organization",
          name: "LoopX",
          url: siteUrl,
        },
      },
    });
    if (enrichedIndex.html !== indexHtml) {
      await writeFile(indexPath, enrichedIndex.html, "utf8");
    }

    const feedXml = buildAtomFeedXml({
      feedUrl: locale.feedUrl,
      blogUrl: locale.blogUrl,
      htmlLang: locale.htmlLang,
      title: locale.feedTitle,
      subtitle: locale.feedSubtitle,
      entries,
    });
    await writeFile(resolve(locale.dir, "feed.xml"), feedXml, "utf8");
  }
}

function sourcePathsForBuiltHtml(relHtmlPath) {
  const normalized = relHtmlPath.split(sep).join("/");
  const withoutZh = normalized.startsWith("zh/") ? normalized.slice(3) : normalized;
  if (withoutZh === "index.html") {
    return ["apps/presentation/site/src/App.tsx", "apps/presentation/site/src/page-metadata.ts"];
  }
  if (withoutZh === "benchmarks/swe-marathon/index.html") {
    return ["apps/presentation/site/src/SweMarathonBrief.tsx", "benchmark/swe-marathon"];
  }
  if (withoutZh === "benchmarks/lhtb/index.html") {
    return ["apps/presentation/site/src/LhtbBrief.tsx", "benchmark/LHTB/studies/five-arm-gpt56sol-max"];
  }
  if (withoutZh === "lab/time-machine/index.html") {
    return ["apps/presentation/site/src/time-machine"];
  }
  if (withoutZh === "lab/delegation/index.html") {
    return ["apps/presentation/site/src/delegation-lab"];
  }
  if (normalized === "benchmarks/deepswe/behavior-discovery/index.html") {
    return ["benchmark/deepswe/behavior-discovery/index.html"];
  }
  if (normalized === "benchmarks/deepswe-sol/index.html") {
    return ["apps/presentation/site/public/benchmarks/deepswe-sol/index.html"];
  }
  if (normalized.startsWith("blog/")) {
    return [`apps/presentation/site/public/${normalized}`];
  }
  if (normalized.startsWith("docs/showcases/")) {
    return [normalized, "docs/showcases/showcase-catalog.json"];
  }
  return [`apps/presentation/site/public/${normalized}`];
}

function extractContentLastmod(html) {
  for (const [, rawJson] of html.matchAll(/<script\b[^>]*\btype=["']application\/ld\+json["'][^>]*>([\s\S]*?)<\/script>/gi)) {
    try {
      const parsed = JSON.parse(rawJson);
      const candidate = normalizeIsoDate(parsed?.dateModified ?? parsed?.datePublished);
      if (candidate) return candidate;
    } catch {
      // Ignore malformed JSON-LD when scanning fallback dates; smoke tests validate syntax separately.
    }
  }
  const publishedMeta = normalizeIsoDate(extractMetaContent(html, "property", "article:modified_time") ?? extractMetaContent(html, "property", "article:published_time"));
  if (publishedMeta) return publishedMeta;
  const timeAttr = normalizeIsoDate(html.match(/<time\b[^>]*\bdatetime=["']([^"']+)["']/i)?.[1]);
  return timeAttr;
}

export async function writePagesSitemap(siteDir, { repoRoot }) {
  const headDate = resolveHeadDate(repoRoot);
  const urlToLastmod = new Map();

  async function collect(directory) {
    for (const entry of await readdir(directory, { withFileTypes: true })) {
      if (entry.name.startsWith(".")) continue;
      const fullPath = resolve(directory, entry.name);
      if (entry.isDirectory()) {
        const relDir = relative(siteDir, fullPath).split(sep).join("/");
        // MkDocs supplies docs/sitemap.xml, docs/book/sitemap.xml and docs/book/en/sitemap.xml.
        // Inside docs/, only visit docs/showcases and docs/showcases/cases for standalone *.html files.
        if (
          (relDir === "docs" || relDir.startsWith("docs/")) &&
          relDir !== "docs" &&
          relDir !== "docs/showcases" &&
          relDir !== "docs/showcases/cases"
        ) {
          continue;
        }
        await collect(fullPath);
      } else if (entry.name.endsWith(".html")) {
        const relFile = relative(siteDir, fullPath).split(sep).join("/");
        if (
          relFile.startsWith("docs/") &&
          relFile !== "docs/showcases/index.html" &&
          relFile !== "docs/showcases/index.en.html" &&
          !/^docs\/showcases\/cases\/[^/]+\.html$/.test(relFile)
        ) {
          continue;
        }
        const html = await readFile(fullPath, "utf8");
        if (/<meta[^>]+(?:noindex|http-equiv=["']refresh["'])/i.test(html)) continue;
        const canonical = html.match(/<link\s+rel=["']canonical["']\s+href=["']([^"']+)["']/i)?.[1];
        if (!canonical || !canonical.startsWith(siteUrl)) continue;
        const contentDate = extractContentLastmod(html);
        const gitDate = resolveGitLastmod(repoRoot, sourcePathsForBuiltHtml(relFile));
        let lastmod = gitDate ?? contentDate ?? headDate;
        if (contentDate && contentDate > lastmod && contentDate <= headDate) {
          lastmod = contentDate;
        }
        const previous = urlToLastmod.get(canonical);
        if (!previous || lastmod > previous) {
          urlToLastmod.set(canonical, lastmod);
        }
      }
    }
  }

  await collect(siteDir);

  // Restoring the standalone index replaces the MkDocs directory page.
  // Keep both representations of the MkDocs sitemap in sync on every restore.
  const docsSitemapPath = resolve(siteDir, "docs/sitemap.xml");
  if (existsSync(docsSitemapPath) && urlToLastmod.has(`${siteUrl}docs/showcases/index.html`)) {
    const docsSitemap = await readFile(docsSitemapPath, "utf8");
    const replaced = `<loc>${siteUrl}docs/showcases/</loc>`;
    const cleaned = docsSitemap.replace(/\s*<url>[\s\S]*?<\/url>/g, entry => entry.includes(replaced) ? "" : entry);
    if (cleaned !== docsSitemap) {
      await writeFile(docsSitemapPath, cleaned, "utf8");
    }
    if (existsSync(docsSitemapPath + ".gz")) {
      await writeFile(docsSitemapPath + ".gz", gzipSync(cleaned));
    }
  }

  const rows = [...urlToLastmod.entries()]
    .sort(([left], [right]) => left.localeCompare(right))
    .map(([url, lastmod]) => `  <url><loc>${escapeXml(url)}</loc><lastmod>${escapeXml(lastmod)}</lastmod></url>`)
    .join("\n");

  await writeFile(
    resolve(siteDir, "sitemap-pages.xml"),
    `<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n${rows}\n</urlset>\n`,
    "utf8",
  );

  const maps = ["sitemap-pages.xml", "docs/sitemap.xml", "docs/book/sitemap.xml", "docs/book/en/sitemap.xml"];
  await writeFile(
    resolve(siteDir, "sitemap.xml"),
    `<?xml version="1.0" encoding="UTF-8"?>\n<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n${maps
      .map((path) => `  <sitemap><loc>${siteUrl}${path}</loc></sitemap>`)
      .join("\n")}\n</sitemapindex>\n`,
    "utf8",
  );
}
