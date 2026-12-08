// Shared GitHub Discussions (giscus) comments mount for LoopX Blog articles.
// EN and ZH editions share one discussion thread per article slug (`blog:<slug>`).

export const GISCUS_ORIGIN = "https://giscus.app";

export const GISCUS_CONFIG = Object.freeze({
  scriptSrc: "https://giscus.app/client.js",
  repo: "loopx-project/loopx",
  repoId: "R_kgDOStEbEg",
  category: "General",
  categoryId: "DIC_kwDOStEbEs4C_zrB",
  mapping: "specific",
  strict: "1",
  reactionsEnabled: "1",
  emitMetadata: "0",
  inputPosition: "top",
  theme: "light",
  loading: "lazy",
  discussionsUrl: "https://github.com/loopx-project/loopx/discussions/categories/general",
});

export function giscusLanguageFor(lang) {
  return typeof lang === "string" && lang.toLowerCase().startsWith("zh") ? "zh-CN" : "en";
}

export function discussionTermFor(slug) {
  const normalized = typeof slug === "string" ? slug.trim() : "";
  if (!/^[a-z0-9][a-z0-9-]*$/.test(normalized)) {
    throw new Error(`Invalid blog article slug for comments: ${String(slug)}`);
  }
  return `blog:${normalized}`;
}

export function buildGiscusAttributes({ slug, lang }) {
  return {
    src: GISCUS_CONFIG.scriptSrc,
    "data-repo": GISCUS_CONFIG.repo,
    "data-repo-id": GISCUS_CONFIG.repoId,
    "data-category": GISCUS_CONFIG.category,
    "data-category-id": GISCUS_CONFIG.categoryId,
    "data-mapping": GISCUS_CONFIG.mapping,
    "data-term": discussionTermFor(slug),
    "data-strict": GISCUS_CONFIG.strict,
    "data-reactions-enabled": GISCUS_CONFIG.reactionsEnabled,
    "data-emit-metadata": GISCUS_CONFIG.emitMetadata,
    "data-input-position": GISCUS_CONFIG.inputPosition,
    "data-theme": GISCUS_CONFIG.theme,
    "data-lang": giscusLanguageFor(lang),
    "data-loading": GISCUS_CONFIG.loading,
    crossorigin: "anonymous",
  };
}

const RECOVERABLE_SESSION_ERROR_FRAGMENTS = Object.freeze([
  "bad credentials",
  "invalid state value",
  "state has expired",
]);

const KNOWN_EMBED_UNAVAILABLE_ERROR_FRAGMENTS = Object.freeze([
  "giscus is not installed",
  "failed fetching access token",
  "discussions are not enabled",
  "unable to fetch discussion",
  "origin is not allowed",
  "not allowed to use giscus",
]);

export function classifyGiscusError(errorMessage) {
  const normalized = typeof errorMessage === "string" ? errorMessage.trim().toLowerCase() : "";
  if (!normalized) return "ignore";
  if (normalized.includes("discussion not found")) return "discussion_not_found";
  if (RECOVERABLE_SESSION_ERROR_FRAGMENTS.some((fragment) => normalized.includes(fragment))) {
    return "recoverable_session";
  }
  if (KNOWN_EMBED_UNAVAILABLE_ERROR_FRAGMENTS.some((fragment) => normalized.includes(fragment))) {
    return "embed_unavailable";
  }
  return "widget_handled";
}

function unavailableMessageFor(lang) {
  return giscusLanguageFor(lang) === "zh-CN"
    ? "嵌入式评论暂不可用（请确认仓库已启用 giscus 应用或网络可访问 giscus.app），可点击右上角前往 GitHub Discussions 使用 GitHub 账号评论。"
    : "Embedded comments are currently unavailable (check that the giscus app is installed on the repository and giscus.app is reachable). You can still comment with GitHub in GitHub Discussions above.";
}

export function mountBlogComments(
  container,
  {
    documentRef = typeof document !== "undefined" ? document : null,
    windowRef = typeof window !== "undefined" ? window : null,
  } = {},
) {
  if (!container || !documentRef) return false;
  if (container.dataset?.commentsMounted === "1") return false;
  const slug = container.getAttribute("data-article-slug") ?? "";
  if (!/^[a-z0-9][a-z0-9-]*$/.test(slug.trim())) return false;
  const lang = container.getAttribute("data-comments-lang") ?? documentRef.documentElement?.lang ?? "en";
  const threadHost = container.querySelector(".article-comments-thread") ?? container;
  const statusEl = container.querySelector(".article-comments-status");

  const attrs = buildGiscusAttributes({ slug, lang });
  const script = documentRef.createElement("script");
  for (const [name, value] of Object.entries(attrs)) {
    script.setAttribute(name, value);
  }
  script.async = true;

  const markReady = () => {
    container.dataset.commentsState = "ready";
    if (statusEl) {
      statusEl.textContent = "";
      statusEl.hidden = true;
    }
  };

  const markUnavailable = () => {
    container.dataset.commentsState = "unavailable";
    if (statusEl) {
      statusEl.textContent = unavailableMessageFor(lang);
      statusEl.hidden = false;
    }
  };

  if (typeof script.addEventListener === "function") {
    script.addEventListener("error", markUnavailable);
  }

  if (windowRef && typeof windowRef.addEventListener === "function") {
    const onMessage = (event) => {
      if (event.origin !== GISCUS_ORIGIN) return;
      const payload = event.data?.giscus;
      if (!payload || typeof payload !== "object") return;
      if (typeof payload.error === "string" && payload.error.trim().length > 0) {
        const category = classifyGiscusError(payload.error);
        if (category === "embed_unavailable") {
          markUnavailable();
        } else if (
          category === "discussion_not_found" &&
          container.dataset.commentsState !== "unavailable"
        ) {
          // New articles emit "Discussion not found" until the first comment or reaction creates the thread.
          markReady();
        }
        // Recoverable session errors (Bad credentials / Invalid state value / State has expired)
        // and other widget-handled errors are left to giscus client.js without showing a site fallback.
      } else if (
        typeof payload.resizeHeight === "number" &&
        Number.isFinite(payload.resizeHeight) &&
        payload.resizeHeight > 0 &&
        container.dataset.commentsState !== "unavailable"
      ) {
        // Under data-emit-metadata="0", giscus emits resizeHeight rather than discussion metadata.
        markReady();
      }
    };
    windowRef.addEventListener("message", onMessage);
  }

  container.dataset.commentsMounted = "1";
  container.dataset.commentsState = "loading";
  threadHost.appendChild(script);
  return true;
}

if (typeof document !== "undefined") {
  for (const section of document.querySelectorAll(".article-comments[data-article-slug]")) {
    mountBlogComments(section);
  }
}
