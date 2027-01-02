# LoopX Official Website v2 (`site-v2`)

A standalone, zero-build-step redesign of the LoopX public website in a calm, high-craft editorial aesthetic (Playfield-inspired gallery architecture paired with an authentic community X voices wall).

This directory is placed alongside [`apps/presentation/site/`](../site/) **without modifying or overwriting** the currently deployed GitHub Pages site or `.github/workflows/frontstage-pages.yml`.

## What's Included

- **Homepage (`index.html`)** — Bilingual (`简体中文` / `English`, defaulting to Simplified Chinese) with a streamlined 4-item navigation (`实证与案例` · `博客` · `社区原声` · `联系我们`), direct macOS DMG download CTA, 3-tab real LoopX Workbench showcase with lightbox zoom, `2×2` control-plane Bento, `1×3` empirical metrics strip, `1×2` supplementary benchmark strip (`SWE-Marathon` & `DeepSWE 113`), `1×3` external engineering showcases, 11-card balanced community X masonry wall (`voices.js`), Contact modal (Lark group QR + `@huangruiteng` X), and centered official logo + slogan horizon footer.
- **Secondary Evidence & Cases Page (`#evidence*` in `index.html` + standalone `evidence.html`)** — Shared `evidence-view.js` rendering verified `evidence-data.js`:
  - `01 · LHTB`: 46-task comparison (`+17.3%` vs Plain Codex, `+10.6%` vs Native Goal) plus the full 9-domain breakdown table with W/T/L and raw GitHub benchmark link.
  - `01+ · Supplementary Benchmarks`: `SWE-Marathon v1.1` (`+25%` binary solve, `zstd` Step 52 → 453 `37/37`) and `DeepSWE 113-Task Freeze` (`+2.0–2.1 pp` feature coverage, `13.8%–21.1%` lower total wall-clock).
  - `02 · Progressive & Delta Context Delivery`: 8-task 18h / 213-wake byte audit (`100%` → `35.8%` → `32.5%` → `5.0%` → `3.0%` initial-read body).
  - `03 · 200+ h Trajectories & External User Cases`: Zoomable OpenViking & Auto ML trajectories plus 4 independent user cases (`vLLM PR #54951`, `mfs Issue #166`, `>13h C++ replan`, and `4-day unattended run`).
- **Blog Index (`#blog` in `index.html` + standalone `blog.html`)** — Shared `blog-view.js` rendering 8 curated, non-withdrawn bilingual engineering posts (`blog-data.js`) in a hairline vertical reading list linking to the live bilingual articles.

## Local Preview

Zero build or install steps required:

```bash
python3 -m http.server 8880 --directory apps/presentation/site-v2
```

Then open:

- Homepage: `http://127.0.0.1:8880/`
- Evidence & Cases (standalone): `http://127.0.0.1:8880/evidence.html`
- Blog Index (standalone): `http://127.0.0.1:8880/blog.html`

## Cutover Checklist (When Replacing GitHub Pages)

`apps/presentation/site/` and `.github/workflows/frontstage-pages.yml` remain completely untouched in this PR. When maintainers decide to promote `site-v2` to the live GitHub Pages root (`https://loopx-project.github.io/loopx/`), preserve these existing production endpoints and build hooks:

1. **Production static endpoints (do not remove on cutover)**:
   - `/install.sh` and `/update-artifact.py` (CLI installer depends on fetching `update-artifact.py` from Pages)
   - `/site-assets/star-history.svg` (embedded in root `README.md`, `README.zh-CN.md`, and `README.ja.md`)
   - `/skill.md`, `/llms.txt`, `/google5a493c86e5bde9bc.html`, and `/sitemap.xml`
   - `/blog/**` (live bilingual engineering posts linked from `blog-data.js` and external posts)
2. **Dynamic release download URL**: Wire build-time release resolution (analogous to `site/src/desktop-download.ts`, targeting `LoopX_${version}_aarch64.dmg`) so the macOS CTA tracks the latest release automatically instead of staying pinned to `v2.4.10`.
3. **Social share metadata**: Add `og:image` (`1200×630` social preview card), `twitter:card`, `apple-touch-icon`, and `hreflang` tags matching the live domain root.
