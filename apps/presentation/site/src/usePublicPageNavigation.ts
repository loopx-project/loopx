import { createContext, useContext, useEffect, useLayoutEffect, useState } from "react";

import { pageHead, type Language, type PublicPage } from "./page-metadata";

export const InitialLanguageContext = createContext<Language | null>(null);

function stripStaticChinesePrefix(pathname: string): string {
  const configured = import.meta.env.BASE_URL || "/";
  const base = pathname.startsWith(configured) ? configured : "/";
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
  const { pathname } = window.location;
  return stripStaticChinesePrefix(pathname) === pathname ? "en" : "zh";
};

function syncPageHead(page: PublicPage, language: Language) {
  const { title, htmlLang, canonical, feedUrl, feedTitle, meta, schema } = pageHead(page, language);
  const link = document.head.querySelector<HTMLLinkElement>('link[rel="canonical"]');
  if (link?.href === canonical && document.documentElement.lang === htmlLang) return;
  document.documentElement.lang = htmlLang;
  document.title = title;
  if (link) link.href = canonical;
  const feed = document.head.querySelector<HTMLLinkElement>('link[rel="alternate"][type="application/atom+xml"]');
  if (feed) {
    feed.href = feedUrl;
    feed.title = feedTitle;
  }
  for (const [attribute, fields] of Object.entries(meta)) {
    for (const [name, content] of Object.entries(fields)) {
      document.head.querySelector(`meta[${attribute}="${name}"]`)?.setAttribute("content", content);
    }
  }
  const data = document.head.querySelector("#loopx-page-schema");
  if (data?.textContent) {
    try {
      data.textContent = JSON.stringify({ ...JSON.parse(data.textContent), ...schema });
    } catch {
      // A damaged optional metadata block must not interrupt the reader's navigation.
    }
  }
}

// Public pages share URL language and fragment navigation. Client rendering or
// translation can move section positions after the initial static fragment lookup.
export function usePublicPageNavigation(page: PublicPage = "home") {
  const ssrLanguage = useContext(InitialLanguageContext);
  const [language, setLanguage] = useState<Language>(() => readLanguage(ssrLanguage));

  useEffect(() => {
    const restoreLanguage = () => setLanguage(readLanguage());
    window.addEventListener("popstate", restoreLanguage);
    return () => window.removeEventListener("popstate", restoreLanguage);
  }, []);

  useLayoutEffect(() => {
    const url = new URL(window.location.href);
    const englishPath = stripStaticChinesePrefix(url.pathname);
    if (language === "zh" && url.pathname === englishPath) {
      url.searchParams.set("lang", "zh");
    } else {
      if (language === "en") url.pathname = englishPath;
      url.searchParams.delete("lang");
    }
    window.history.replaceState(window.history.state, "", url);
    syncPageHead(page, language);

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
  }, [language, page]);

  return [language, setLanguage] as const;
}
