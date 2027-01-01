/**
 * LoopX Official Website V2 — Playfield Secondary Evidence & Showcases Renderer
 * Shared between hash-routed `#evidence-view` in `index.html` and standalone `evidence.html`.
 * Strictly renders via DOM elements + textContent (zero raw user HTML, zero outbound legacy github.io links).
 */
"use strict";

(function () {
  const APPLE_SVG = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12.152 6.896c-.948 0-2.415-1.078-3.96-1.04-2.04.027-3.91 1.183-4.961 3.014-2.117 3.675-.546 9.103 1.519 12.09 1.013 1.454 2.208 3.09 3.792 3.039 1.52-.065 2.09-.987 3.935-.987 1.831 0 2.35.987 3.96.948 1.637-.026 2.676-1.48 3.676-2.948 1.156-1.688 1.636-3.325 1.662-3.415-.039-.013-3.182-1.221-3.22-4.857-.026-3.04 2.48-4.494 2.597-4.559-1.429-2.09-3.623-2.324-4.39-2.376-2-.156-3.675 1.09-4.61 1.09zM15.53 3.83c.843-1.012 1.4-2.427 1.245-3.83-1.207.052-2.662.805-3.532 1.818-.78.896-1.454 2.338-1.273 3.714 1.338.104 2.715-.688 3.559-1.701"/></svg>';
  const ZOOM_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="M21 21l-4.35-4.35M11 8v6M8 11h6"/></svg>';

  function el(tag, className, id) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (id) node.id = id;
    return node;
  }

  function computeBarPercent(item, allBars) {
    const rawVal = typeof item.score === "number" ? item.score : (typeof item.ratio === "number" ? item.ratio : 0);
    const rawMax = typeof item.maxScore === "number" ? item.maxScore : (typeof item.maxRatio === "number" ? item.maxRatio : null);
    let denom = rawMax;
    if (!denom || denom <= 0) {
      const peak = Math.max(...allBars.map((b) => (typeof b.score === "number" ? b.score : (typeof b.ratio === "number" ? b.ratio : 0))), 1);
      denom = peak <= 1 ? 1 : peak * 1.08;
    }
    const pct = (rawVal / denom) * 100;
    return Math.max(3.2, Math.min(100, Number.isFinite(pct) ? pct : 10));
  }

  function buildDataSheet(sectionPrefix, blockData) {
    const sheet = el("div", "ev-sheet squircle", `ev-${sectionPrefix}-sheet`);

    // 1. Top Stats Row
    if (Array.isArray(blockData.stats) && blockData.stats.length > 0) {
      const statsRow = el("div", "ev-stats-row", `ev-${sectionPrefix}-stats`);
      if (blockData.stats.length !== 3) {
        statsRow.style.gridTemplateColumns = `repeat(${blockData.stats.length}, minmax(0, 1fr))`;
      }
      blockData.stats.forEach((st, idx) => {
        const cell = el("div", "ev-stat-cell", `ev-${sectionPrefix}-stat-${idx}`);
        const val = el("div", "ev-stat-cell__val");
        val.textContent = st.value || "";
        const lbl = el("div", "ev-stat-cell__label");
        lbl.textContent = st.label || "";
        cell.append(val, lbl);
        if (st.detail) {
          const det = el("p", "ev-stat-cell__detail");
          det.textContent = st.detail;
          cell.append(det);
        }
        statsRow.append(cell);
      });
      sheet.append(statsRow);
    }

    // 2. Precision Monochrome Comparison Bars
    if (Array.isArray(blockData.bars) && blockData.bars.length > 0) {
      const barsPanel = el("div", "ev-bars-panel", `ev-${sectionPrefix}-bars`);
      blockData.bars.forEach((bar, idx) => {
        const row = el("div", "ev-bar-row", `ev-${sectionPrefix}-bar-${idx}`);
        if (bar.isHighlight) row.setAttribute("data-highlight", "true");

        const info = el("div", "ev-bar-row__info");
        const nm = el("div", "ev-bar-row__name");
        nm.textContent = bar.name || "";
        info.append(nm);
        if (bar.note) {
          const nt = el("div", "ev-bar-row__note");
          nt.textContent = bar.note;
          info.append(nt);
        }

        const track = el("div", "ev-bar-track");
        const fill = el("div", "ev-bar-fill");
        fill.style.width = computeBarPercent(bar, blockData.bars).toFixed(2) + "%";
        track.append(fill);

        const metrics = el("div", "ev-bar-row__metrics");
        const dv = el("span", "ev-bar-row__val");
        dv.textContent = bar.displayValue || "";
        metrics.append(dv);

        const badgeText = bar.delta || bar.tag;
        if (badgeText) {
          const bdg = el("span", "ev-bar-badge");
          bdg.textContent = badgeText;
          metrics.append(bdg);
        }

        row.append(info, track, metrics);
        barsPanel.append(row);
      });
      sheet.append(barsPanel);
    }

    // 3. Bottom Methodology / Boundary Run-In Pillars
    if (Array.isArray(blockData.pillars) && blockData.pillars.length > 0) {
      const pillarsRow = el("div", "ev-pillars-row", `ev-${sectionPrefix}-pillars`);
      if (blockData.pillars.length !== 3) {
        pillarsRow.style.gridTemplateColumns = `repeat(${blockData.pillars.length}, minmax(0, 1fr))`;
      }
      blockData.pillars.forEach((pl, idx) => {
        const cell = el("div", "ev-pillar-cell", `ev-${sectionPrefix}-pillar-${idx}`);
        const st = el("strong");
        const rawTitle = String(pl.title || "").trim();
        st.textContent = /[。.!！?？:：]$/.test(rawTitle) ? rawTitle : rawTitle + ".";
        const sp = el("span");
        sp.textContent = " " + String(pl.body || "").trim();
        cell.append(st, sp);
        pillarsRow.append(cell);
      });
      sheet.append(pillarsRow);
    }

    return sheet;
  }

  function deltaSign(raw) {
    const s = String(raw == null ? "" : raw).trim();
    if (!s) return "flat";
    const num = parseFloat(s.replace(/[−–]/g, "-").replace(/[^0-9.+-]/g, ""));
    if (!Number.isFinite(num) || num === 0) return "flat";
    return num > 0 ? "pos" : "neg";
  }

  function buildDomainsTable(domains, lang) {
    const wrap = el("div", "ev-domains squircle", "ev-lhtb-domains");
    const head = el("div", "ev-domains__head");
    const h3 = el("h3", "ev-domains__title", "ev-lhtb-domains-title");
    h3.textContent = domains.title || (lang === "zh" ? "按 9 大任务领域拆解" : "Breakdown across 9 task domains");
    head.append(h3);
    if (domains.lead) {
      const lead = el("p", "ev-domains__lead");
      lead.textContent = domains.lead;
      head.append(lead);
    }
    wrap.append(head);

    const scroller = el("div", "ev-domains__scroll");
    scroller.setAttribute("role", "region");
    scroller.setAttribute("tabindex", "0");
    scroller.setAttribute("aria-labelledby", "ev-lhtb-domains-title");

    const table = el("table", "ev-domains__table");
    const cols = Array.isArray(domains.columns) && domains.columns.length
      ? domains.columns
      : (lang === "zh" ? ["任务领域", "题数", "vs Plain Codex", "vs 原生 Goal", "观察结论"] : ["Domain", "Tasks", "vs Plain Codex", "vs Native Goal", "Observation"]);
    const thead = el("thead");
    const htr = el("tr");
    cols.forEach((c, i) => {
      const th = el("th");
      th.scope = "col";
      th.textContent = c;
      if (i === 1) th.className = "is-num";
      if (i === 2 || i === 3) {
        th.className = "is-delta";
        if (domains.wtlLabel) {
          const sub = el("span", "ev-th-sub");
          sub.textContent = `Δ · ${domains.wtlLabel}`;
          th.append(sub);
        }
      }
      htr.append(th);
    });
    thead.append(htr);
    table.append(thead);

    const tbody = el("tbody");
    (domains.rows || []).forEach((r, idx) => {
      const tr = el("tr", "", `ev-lhtb-domain-${String(r.key || idx).replace(/[^a-zA-Z0-9_-]/g, "-")}`);
      if (r.isPositive) tr.setAttribute("data-positive", "true");

      const th = el("th", "ev-domains__label");
      th.scope = "row";
      th.textContent = r.label || "";
      const tdCount = el("td", "is-num");
      tdCount.textContent = r.count == null ? "" : String(r.count);

      const makeDelta = (delta, wtl) => {
        const td = el("td", "is-delta");
        const dv = el("span", "ev-delta");
        dv.setAttribute("data-sign", deltaSign(delta));
        dv.textContent = delta == null ? "" : String(delta);
        td.append(dv);
        if (wtl) {
          const w = el("span", "ev-wtl");
          w.textContent = String(wtl);
          td.append(w);
        }
        return td;
      };

      const tdNote = el("td", "ev-domains__note");
      tdNote.textContent = r.note || "";

      tr.append(th, tdCount, makeDelta(r.vsPlainDelta, r.vsPlainWtl), makeDelta(r.vsGoalDelta, r.vsGoalWtl), tdNote);
      tbody.append(tr);
    });
    table.append(tbody);
    scroller.append(table);
    wrap.append(scroller);

    if (domains.sourceUrl && !String(domains.sourceUrl).includes("loopx-project.github.io")) {
      const foot = el("div", "ev-domains__foot");
      const a = el("a", "ev-domains__source", "ev-lhtb-domains-source");
      a.href = domains.sourceUrl;
      a.target = "_blank";
      a.rel = "noopener";
      const t = el("span");
      t.textContent = domains.sourceLabel || (lang === "zh" ? "查看 GitHub 原始 46 题评测数据" : "View raw 46-task benchmark on GitHub");
      const arr = el("span");
      arr.setAttribute("aria-hidden", "true");
      arr.textContent = "↗";
      a.append(t, arr);
      foot.append(a);
      wrap.append(foot);
    }
    return wrap;
  }

  function buildSupplementCard(bench, fallbackId, lang) {
    const card = el("article", "ev-supp-card squircle", bench.id || fallbackId);
    const headingId = `${bench.id || fallbackId}-heading`;
    card.setAttribute("aria-labelledby", headingId);

    const top = el("div", "ev-case-cell__top");
    const tag = el("span", "ev-supp-card__tag");
    tag.textContent = bench.tag || "";
    top.append(tag);
    if (bench.metricBadge) {
      const badge = el("span", "ev-case-cell__badge ev-supp-card__badge");
      badge.textContent = bench.metricBadge;
      top.append(badge);
    }
    card.append(top);

    const h3 = el("h3", "ev-supp-card__title", headingId);
    h3.textContent = bench.detailHeadline || bench.title || "";
    card.append(h3);

    if (bench.detailSummary) {
      const sum = el("p", "ev-supp-card__summary");
      sum.textContent = bench.detailSummary;
      card.append(sum);
    }

    if (Array.isArray(bench.stats) && bench.stats.length) {
      const stats = el("div", "ev-supp-stats");
      stats.style.gridTemplateColumns = `repeat(${bench.stats.length}, minmax(0, 1fr))`;
      bench.stats.forEach((st) => {
        const cell = el("div", "ev-supp-stat");
        const v = el("div", "ev-supp-stat__val");
        v.textContent = st.value || "";
        const l = el("div", "ev-supp-stat__label");
        l.textContent = st.label || "";
        cell.append(v, l);
        stats.append(cell);
      });
      card.append(stats);
    }

    if (Array.isArray(bench.bars) && bench.bars.length) {
      const bars = el("div", "ev-supp-bars");
      bench.bars.forEach((bar) => {
        const row = el("div", "ev-supp-bar");
        if (bar.isHighlight) row.setAttribute("data-highlight", "true");
        const head = el("div", "ev-supp-bar__head");
        const nm = el("span", "ev-supp-bar__name");
        nm.textContent = bar.name || "";
        const dv = el("span", "ev-supp-bar__val");
        dv.textContent = bar.displayValue || "";
        head.append(nm, dv);
        const track = el("div", "ev-bar-track ev-supp-bar__track");
        const fill = el("div", "ev-bar-fill");
        fill.style.width = computeBarPercent(bar, bench.bars).toFixed(2) + "%";
        track.append(fill);
        row.append(head, track);
        if (bar.note) {
          const nt = el("p", "ev-supp-bar__note");
          nt.textContent = bar.note;
          row.append(nt);
        }
        bars.append(row);
      });
      card.append(bars);
    }

    if (bench.boundaryNote) {
      const bn = el("p", "ev-supp-card__boundary");
      bn.textContent = bench.boundaryNote;
      card.append(bn);
    }
    return card;
  }

  function buildChapterHeader(prefix, blockData) {
    const head = el("div", "ev-chapter__head", `ev-${prefix}-head`);
    if (blockData.eyebrow) {
      const eb = el("div", "ev-chapter__eyebrow", `ev-${prefix}-eyebrow`);
      eb.textContent = blockData.eyebrow;
      head.append(eb);
    }
    const h2 = el("h2", "ev-chapter__title", `ev-${prefix}-heading`);
    h2.textContent = blockData.headline || "";
    head.append(h2);
    if (blockData.summary) {
      const sum = el("p", "ev-chapter__summary", `ev-${prefix}-summary`);
      sum.textContent = blockData.summary;
      head.append(sum);
    }
    return head;
  }

  function renderSubnavPills(pillsContainer, backEl, lang, options) {
    const root = window.LOOPX_EVIDENCE;
    if (!root) return;
    const d = root[lang] || root.zh;
    if (!d) return;

    if (backEl) {
      const rawBack = String(d.backHome || (lang === "zh" ? "← 返回首页" : "← Back to Home")).trim();
      backEl.textContent = rawBack.startsWith("←") ? rawBack : "← " + rawBack;
    }

    if (!pillsContainer) return;
    pillsContainer.innerHTML = "";
    (d.navPills || []).forEach((p) => {
      const a = el("a", "ev-subnav__pill", `ev-nav-pill-${p.id}`);
      a.href = `#${p.id}`;
      a.setAttribute("data-ev-target", p.id);
      const b = el("b");
      b.textContent = p.metric || "";
      const s = el("span");
      s.textContent = p.label || "";
      a.append(b, s);
      if (options && typeof options.onPillClick === "function") {
        a.addEventListener("click", (ev) => options.onPillClick(ev, p.id));
      }
      pillsContainer.append(a);
    });
  }

  function renderEvidencePage(container, lang, options = {}) {
    if (!container) return;
    const root = window.LOOPX_EVIDENCE;
    if (!root) return;

    const d = root[lang] || root.zh;
    if (!d) return;
    const dmgUrl = (root.meta && root.meta.dmgUrl) || "https://github.com/loopx-project/loopx/releases/download/v2.4.10/LoopX_2.4.10_aarch64.dmg";

    container.innerHTML = "";
    const page = el("div", "ev-page", "ev-page-inner");

    // 1. Secondary Page Hero + 3-Pillar Anchor Cards
    const hero = el("section", "ev-hero", "evidence-hero");
    const aurora = el("div", "ev-hero__aurora");
    aurora.setAttribute("aria-hidden", "true");
    const auroraImg = el("img");
    auroraImg.src = "./assets/atmosphere-ribbon.jpg";
    auroraImg.alt = "";
    auroraImg.width = 2000;
    auroraImg.height = 1334;
    aurora.append(auroraImg);

    const rawBack = String(d.backHome || (lang === "zh" ? "← 返回首页" : "← Back to Home")).trim();
    const backLabel = rawBack.startsWith("←") ? rawBack : "← " + rawBack;
    const mobBackRow = el("div", "ev-mobile-back-wrap");
    const mobBack = el("a", "ev-mobile-back", "ev-hero-back");
    mobBack.href = options.mode === "standalone" ? "./index.html" : "#top";
    mobBack.textContent = backLabel;
    mobBackRow.append(mobBack);
    hero.append(mobBackRow);

    if (d.pageEyebrow) {
      const eb = el("div", "ev-eyebrow", "ev-page-eyebrow");
      eb.textContent = d.pageEyebrow;
      hero.append(eb);
    }

    const h1 = el("h1", "ev-hero__title", "ev-page-title");
    h1.textContent = d.pageTitle || "";

    const lead = el("p", "ev-hero__lead", "ev-page-lead");
    lead.textContent = d.pageLead || "";

    hero.append(aurora, h1, lead);

    if (Array.isArray(d.navPills) && d.navPills.length > 0) {
      const anchors = el("div", "ev-anchors squircle", "ev-anchor-cards");
      d.navPills.forEach((p) => {
        const card = el("a", "ev-anchor-card", `ev-anchor-${p.id}`);
        card.href = `#${p.id}`;
        const top = el("div", "ev-anchor-card__top");
        const m = el("span", "ev-anchor-card__metric");
        m.textContent = p.metric || "";
        const arr = el("span", "ev-anchor-card__arrow");
        arr.setAttribute("aria-hidden", "true");
        arr.textContent = "↓";
        top.append(m, arr);

        const lbl = el("span", "ev-anchor-card__label");
        lbl.textContent = p.label || "";
        card.append(top, lbl);
        anchors.append(card);
      });
      hero.append(anchors);
    }
    page.append(hero);

    // 2. Chapter 1: LHTB (+17.3%)
    if (d.lhtb) {
      const secLhtb = el("section", "ev-chapter", "evidence-lhtb");
      secLhtb.setAttribute("aria-labelledby", "ev-lhtb-heading");
      secLhtb.append(buildChapterHeader("lhtb", d.lhtb), buildDataSheet("lhtb", d.lhtb));
      if (d.lhtb.domains && Array.isArray(d.lhtb.domains.rows) && d.lhtb.domains.rows.length) {
        secLhtb.append(buildDomainsTable(d.lhtb.domains, lang));
      }
      page.append(secLhtb);
    }

    // 2b. Supplementary long-horizon benchmarks (SWE-Marathon · DeepSWE 113)
    const extra = d.extraBenchmarks;
    if (extra && (extra.sweMarathon || extra.deepSwe)) {
      const secSupp = el("section", "ev-chapter ev-chapter--supp", "evidence-supplement");
      secSupp.setAttribute("aria-label", lang === "zh" ? "补充长程基准" : "Supplementary long-horizon benchmarks");
      const eb = el("div", "ev-chapter__eyebrow ev-supp-eyebrow", "ev-supp-eyebrow");
      eb.textContent = extra.eyebrow || (lang === "zh" ? "01+ · 补充长程基准" : "01+ · Supplementary long-horizon benchmarks");
      const grid = el("div", "ev-supp-grid", "ev-supp-grid");
      if (extra.sweMarathon) grid.append(buildSupplementCard(extra.sweMarathon, "evidence-swe-marathon", lang));
      if (extra.deepSwe) grid.append(buildSupplementCard(extra.deepSwe, "evidence-deepswe", lang));
      secSupp.append(eb, grid);
      page.append(secSupp);
    }

    // 3. Chapter 2: Progressive & Delta Context (3.0%)
    if (d.context) {
      const secCtx = el("section", "ev-chapter", "evidence-context");
      secCtx.setAttribute("aria-labelledby", "ev-ctx-heading");
      secCtx.append(buildChapterHeader("ctx", d.context), buildDataSheet("ctx", d.context));
      page.append(secCtx);
    }

    // 4. Chapter 3: 200+ h Real Trajectories & External User Showcases
    if (d.showcases) {
      const secSc = el("section", "ev-chapter", "evidence-showcases");
      secSc.setAttribute("aria-labelledby", "ev-sc-heading");
      secSc.append(buildChapterHeader("sc", d.showcases));

      // 4A. Double-Bezel Zoomable Real Trajectories
      if (Array.isArray(d.showcases.trajectories) && d.showcases.trajectories.length > 0) {
        const trajGrid = el("div", "ev-trajectories", "ev-trajectories-grid");
        d.showcases.trajectories.forEach((tr, idx) => {
          const rawTid = String(tr.id || `traj-${idx}`);
          const tid = rawTid.startsWith("traj-") ? rawTid.slice(5) : rawTid;
          const bezel = el("article", "ev-traj-bezel squircle", `ev-traj-${tid}`);
          const win = el("div", "ev-traj-window squircle");

          const bar = el("div", "ev-traj-bar");
          const bdg = el("span", "ev-traj-badge");
          bdg.textContent = tr.badge || "";
          const zoomBtn = el("button", "ev-traj-zoom", `ev-traj-zoom-${tid}`);
          zoomBtn.type = "button";
          zoomBtn.insertAdjacentHTML("beforeend", ZOOM_SVG);
          const zoomTxt = el("span");
          zoomTxt.textContent = lang === "zh" ? "点击放大" : "Enlarge";
          zoomBtn.append(zoomTxt);
          bar.append(bdg, zoomBtn);

          const canvasBtn = el("button", "ev-traj-canvas", `ev-traj-open-${tid}`);
          canvasBtn.type = "button";
          canvasBtn.setAttribute("aria-label", tr.title || "Enlarge trajectory");
          const img = el("img", "", `ev-traj-img-${tid}`);
          img.src = tr.image;
          img.alt = tr.title || "";
          canvasBtn.append(img);

          const openLightbox = () => {
            if (typeof options.onOpenZoom === "function") {
              options.onOpenZoom(tr.image, tr.title || "");
            }
          };
          zoomBtn.addEventListener("click", openLightbox);
          canvasBtn.addEventListener("click", openLightbox);

          const foot = el("div", "ev-traj-foot");
          const h3 = el("h3", "ev-traj-title", `ev-traj-title-${tid}`);
          h3.textContent = tr.title || "";
          const cap = el("p", "ev-traj-caption");
          cap.textContent = tr.caption || "";
          foot.append(h3, cap);

          win.append(bar, canvasBtn, foot);
          bezel.append(win);
          trajGrid.append(bezel);
        });
        secSc.append(trajGrid);
      }

      // 4B. 2x2 Hairline External Showcases Bento
      if (Array.isArray(d.showcases.cases) && d.showcases.cases.length > 0) {
        const casesBento = el("div", "ev-cases-bento squircle", "ev-cases-grid");
        d.showcases.cases.forEach((cs, idx) => {
          const rawCid = String(cs.id || `case-${idx}`);
          const cid = rawCid.startsWith("case-") ? rawCid.slice(5) : rawCid;
          const cell = el("article", "ev-case-cell", `ev-case-${cid}`);

          const upper = el("div");
          const top = el("div", "ev-case-cell__top");
          const tag = el("span", "ev-case-cell__tag");
          tag.textContent = cs.tag || "";
          const mb = el("span", "ev-case-cell__badge");
          mb.textContent = cs.metricBadge || "";
          top.append(tag, mb);

          const title = el("h3", "ev-case-cell__title", `ev-case-title-${cid}`);
          title.textContent = cs.title || "";

          const body = el("p", "ev-case-cell__body");
          body.textContent = cs.body || "";

          upper.append(top, title, body);
          cell.append(upper);

          // Strict link policy: NEVER link out to legacy loopx-project.github.io
          if (cs.linkUrl && !String(cs.linkUrl).includes("loopx-project.github.io")) {
            const link = el("a", "ev-case-cell__link", `ev-case-link-${cid}`);
            link.href = cs.linkUrl;
            link.target = "_blank";
            link.rel = "noopener";
            const lt = el("span");
            lt.textContent = cs.linkLabel || (lang === "zh" ? "查看公开仓库证据" : "Inspect public PR");
            const arr = el("span");
            arr.setAttribute("aria-hidden", "true");
            arr.textContent = "→";
            link.append(lt, arr);
            cell.append(link);
          }

          casesBento.append(cell);
        });
        secSc.append(casesBento);
      }

      page.append(secSc);
    }

    // 5. Closing Single-CTA Horizon
    const closing = el("section", "closing-section", "ev-closing");
    closing.setAttribute("aria-labelledby", "ev-closing-title");
    const cTitle = el("h2", "closing-section__title", "ev-closing-title");
    cTitle.textContent = d.closingTitle || (lang === "zh" ? "下一个长程目标，准备交出什么？" : "What would you hand off first?");
    const cSub = el("p", "closing-section__sub", "ev-closing-sub");
    cSub.textContent = d.closingSub || "";

    const ctaRow = el("div", "hero__cta-row", "ev-closing-actions");
    const ctaBtn = el("a", "btn-action squircle", "ev-cta-mac");
    ctaBtn.href = dmgUrl;
    ctaBtn.insertAdjacentHTML("beforeend", APPLE_SVG);
    const ctaSpan = el("span");
    ctaSpan.textContent = d.downloadMac || (lang === "zh" ? "下载 macOS 版" : "Download for macOS");
    ctaBtn.append(ctaSpan);
    ctaRow.append(ctaBtn);

    closing.append(cTitle, cSub, ctaRow);
    page.append(closing);

    container.append(page);
  }

  function setActiveSubnavPill(activeSectionId) {
    document.querySelectorAll(".ev-subnav__pill[data-ev-target]").forEach((pill) => {
      pill.setAttribute("data-active", String(pill.getAttribute("data-ev-target") === activeSectionId));
    });
  }

  window.LoopXEvidenceView = {
    render: renderEvidencePage,
    renderSubnav: renderSubnavPills,
    setActivePill: setActiveSubnavPill
  };
})();
