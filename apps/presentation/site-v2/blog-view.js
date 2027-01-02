/**
 * LoopX Official Website — Playfield Blog Index Renderer
 * Shared between hash-routed `#blog-view` in `index.html` and standalone `blog.html`.
 * Renders `window.LOOPX_BLOG[lang]` via DOM + textContent only (no raw HTML from data).
 */
"use strict";

(function () {
  const ARROW_UPRIGHT_SVG = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 11L11 5M6 5h5v5"/></svg>';

  function el(tag, className, id) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (id) node.id = id;
    return node;
  }

  function slugify(raw, idx) {
    const s = String(raw || "").toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^-+|-+$/g, "");
    return s || `post-${idx}`;
  }

  function renderBlogPage(container, lang, options = {}) {
    if (!container) return;
    const root = window.LOOPX_BLOG;
    if (!root) return;
    const d = root[lang] || root.zh;
    if (!d) return;

    container.innerHTML = "";
    const page = el("div", "blog-page", "blog-page-inner");

    // 1. Hero
    const hero = el("section", "blog-hero", "blog-hero");
    hero.setAttribute("aria-labelledby", "blog-page-title");

    const aurora = el("div", "ev-hero__aurora blog-hero__aurora");
    aurora.setAttribute("aria-hidden", "true");
    const auroraImg = el("img");
    auroraImg.src = "./assets/atmosphere-ribbon.jpg";
    auroraImg.alt = "";
    auroraImg.width = 2000;
    auroraImg.height = 1334;
    aurora.append(auroraImg);
    hero.append(aurora);

    const rawBack = String(d.backHome || (lang === "zh" ? "← 返回首页" : "← Back to Home")).trim();
    const backLabel = rawBack.startsWith("←") ? rawBack : "← " + rawBack;
    const mobBackRow = el("div", "ev-mobile-back-wrap");
    const mobBack = el("a", "ev-mobile-back", "blog-hero-back");
    mobBack.href = options.mode === "standalone" ? "./index.html" : "#top";
    mobBack.textContent = backLabel;
    mobBackRow.append(mobBack);
    hero.append(mobBackRow);

    if (d.eyebrow) {
      const eb = el("div", "ev-eyebrow", "blog-page-eyebrow");
      eb.textContent = d.eyebrow;
      hero.append(eb);
    }

    const h1 = el("h1", "blog-hero__title", "blog-page-title");
    h1.textContent = d.title || (lang === "zh" ? "工程笔记" : "Engineering Notes");
    hero.append(h1);

    if (d.lead) {
      const lead = el("p", "blog-hero__lead", "blog-page-lead");
      lead.textContent = d.lead;
      hero.append(lead);
    }
    page.append(hero);

    // 2. Hairline vertical reading list
    const posts = Array.isArray(d.posts) ? d.posts : [];
    const list = el("ol", "blog-list squircle", "blog-list");
    list.setAttribute("aria-label", d.title || "Blog");

    posts.forEach((p, idx) => {
      if (!p || !p.url) return;
      const pid = slugify(p.id, idx);
      const item = el("li", "blog-item", `blog-post-${pid}`);

      const link = el("a", "blog-item__link", `blog-link-${pid}`);
      link.href = p.url;
      link.target = "_blank";
      link.rel = "noopener";

      const meta = el("div", "blog-item__meta");
      if (p.date) {
        const time = el("time", "blog-item__date");
        time.dateTime = String(p.date);
        time.textContent = String(p.date);
        meta.append(time);
      }
      if (p.category) {
        const cat = el("span", "blog-item__cat");
        cat.textContent = p.category;
        meta.append(cat);
      }

      const body = el("div", "blog-item__body");
      const title = el("h2", "blog-item__title", `blog-title-${pid}`);
      title.textContent = p.title || "";
      body.append(title);
      if (p.summary) {
        const sum = el("p", "blog-item__summary");
        sum.textContent = p.summary;
        body.append(sum);
      }

      const arrow = el("span", "blog-item__arrow");
      arrow.setAttribute("aria-hidden", "true");
      arrow.insertAdjacentHTML("beforeend", ARROW_UPRIGHT_SVG);

      const sr = el("span", "sr-only");
      sr.textContent = d.readLabel ? ` · ${d.readLabel}` : (lang === "zh" ? "（在新标签页打开）" : " (opens in a new tab)");

      link.append(meta, body, arrow, sr);
      item.append(link);
      list.append(item);
    });

    page.append(list);
    container.append(page);
  }

  window.LoopXBlogView = {
    render: renderBlogPage
  };
})();
