import { createContext, useContext, useEffect, useLayoutEffect, useState } from "react";

import { chinesePagePath, pageMetadata, siteUrl, type PublicPage } from "./page-metadata";

export type Language = "en" | "zh";
export const InitialLanguageContext = createContext<Language | null>(null);

function normalizedBase(): string {
  const base = import.meta.env.BASE_URL || "/";
  return base.endsWith("/") ? base : `${base}/`;
}

function isStaticChinesePath(pathname: string): boolean {
  const base = normalizedBase();
  const rel = pathname.startsWith(base)
    ? pathname.slice(base.length)
    : pathname.replace(/^\/+/, "");
  return rel === "zh" || rel.startsWith("zh/");
}

function stripStaticChinesePrefix(pathname: string): string {
  const base = normalizedBase();
  if (!pathname.startsWith(base)) {
    return pathname.replace(/^\/zh(?=\/|$)/, "") || "/";
  }
  const rel = pathname.slice(base.length);
  if (rel === "zh") return base;
  if (rel.startsWith("zh/")) return `${base}${rel.slice(3)}`;
  return pathname;
}

const readLanguage = (ssrLanguage: Language | null = null): Language => {
  if (typeof window === "undefined") return ssrLanguage ?? "en";
  const explicit = new URLSearchParams(window.location.search).get("lang");
  if (explicit === "zh") return "zh";
  if (explicit === "en") return "en";
  return isStaticChinesePath(window.location.pathname) ? "zh" : "en";
};

// Public pages share URL language and fragment navigation. Client rendering or
// translation can move section positions after the initial static fragment lookup.
export function usePublicPageNavigation(page: PublicPage = "home") {
  const ssrLanguage = useContext(InitialLanguageContext);
  const [language, setLanguage] = useState<Language>(() => readLanguage(ssrLanguage));

  useLayoutEffect(() => {
    const meta = pageMetadata[page];
    const { title, description } = meta[language];
    const routePath = language === "zh" ? chinesePagePath(meta.path) : meta.path;
    const canonicalUrl = new URL(routePath, siteUrl).href;
    const htmlLang = language === "zh" ? "zh-CN" : "en";
    const ogLocale = language === "zh" ? "zh_CN" : "en_US";
    const feedUrl = language === "zh" ? `${siteUrl}blog/zh/feed.xml` : `${siteUrl}blog/feed.xml`;
    const feedTitle = language === "zh" ? "LoopX 博客 (简体中文)" : "LoopX Blog (English)";

    document.title = title;
    document.documentElement.lang = htmlLang;
    for (const selector of ['meta[name="description"]', 'meta[property="og:description"]', 'meta[name="twitter:description"]']) {
      document.querySelector(selector)?.setAttribute("content", description);
    }
    for (const selector of ['meta[property="og:title"]', 'meta[name="twitter:title"]', 'meta[property="og:image:alt"]']) {
      document.querySelector(selector)?.setAttribute("content", title);
    }
    document.querySelector('meta[property="og:locale"]')?.setAttribute("content", ogLocale);
    document.querySelector('meta[property="og:url"]')?.setAttribute("content", canonicalUrl);
    const canonicalLink = document.querySelector<HTMLLinkElement>('link[rel="canonical"]');
    if (canonicalLink && canonicalLink.getAttribute("href") !== canonicalUrl) {
      canonicalLink.setAttribute("href", canonicalUrl);
    }
    const feedLink = document.querySelector<HTMLLinkElement>('link[rel="alternate"][type="application/atom+xml"]');
    if (feedLink) {
      feedLink.setAttribute("href", feedUrl);
      feedLink.setAttribute("title", feedTitle);
    }
    for (const script of document.querySelectorAll<HTMLScriptElement>('script[type="application/ld+json"]')) {
      try {
        const data = JSON.parse(script.textContent || "null");
        if (data && typeof data === "object" && (data["@type"] === "SoftwareSourceCode" || data["@type"] === "TechArticle")) {
          data.description = description;
          data.inLanguage = htmlLang;
          data.url = canonicalUrl;
          if (data["@type"] === "TechArticle") {
            data.headline = title;
            data.mainEntityOfPage = canonicalUrl;
          }
          script.textContent = JSON.stringify(data);
        }
      } catch {
        // Leave unrelated structured-data blocks untouched.
      }
    }
  }, [language, page]);

  useEffect(() => {
    const restoreLanguage = () => setLanguage(readLanguage());
    window.addEventListener("popstate", restoreLanguage);
    return () => window.removeEventListener("popstate", restoreLanguage);
  }, []);

  useLayoutEffect(() => {
    const url = new URL(window.location.href);
    if (isStaticChinesePath(url.pathname)) {
      if (language === "zh") {
        url.searchParams.delete("lang");
      } else {
        url.pathname = stripStaticChinesePrefix(url.pathname);
        url.searchParams.delete("lang");
      }
    } else if (language === "zh") {
      url.searchParams.set("lang", "zh");
    } else {
      url.searchParams.delete("lang");
    }
    window.history.replaceState(window.history.state, "", url);
    document.documentElement.lang = language === "zh" ? "zh-CN" : "en";

    let id: string;
    try {
      id = decodeURIComponent(url.hash.slice(1));
    } catch {
      return; // Malformed fragments leave normal page entry intact.
    }
    const target = document.getElementById(id);
    if (!target) return;
    // :target can remain unresolved after the client replaces static content. Reveal the
    // destination before scrolling, including when translated content reflows.
    target.closest(".reveal-block")?.setAttribute("data-anchor-entry", "");
    const align = () => target.scrollIntoView({ behavior: "instant" });
    align();

    // Web fonts can change all preceding section heights after the first layout.
    // Correct that one late reflow, but never pull a reader back after input or
    // another navigation. Cleanup also cancels stale locale/unmount callbacks.
    let cancelled = false;
    const cancel = () => { cancelled = true; };
    const interrupts = ["wheel", "touchstart", "pointerdown", "keydown", "hashchange", "popstate"] as const;
    for (const event of interrupts) window.addEventListener(event, cancel, { passive: true });
    void document.fonts.ready.then(() => {
      if (!cancelled && window.location.hash === url.hash) align();
    });
    return () => {
      cancel();
      for (const event of interrupts) window.removeEventListener(event, cancel);
    };
  }, [language]);

  return [language, setLanguage] as const;
}
