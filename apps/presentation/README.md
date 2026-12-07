# LoopX Presentation Apps

Browser applications that present LoopX state live here.

- `dashboard/`: **deprecated** legacy React/Vite operator dashboard, frontstage
  routes, and developer cockpit (retained for `LOOPX_DESKTOP_SURFACE=legacy`
  fallback and `loopx chat` packaging until migration completes; see
  [`dashboard/DEPRECATED.md`](dashboard/DEPRECATED.md)). New workspace work
  belongs in `apps/workbench/`.
- `site/`: the static
  [public homepage](https://loopx-project.github.io/loopx/) published at the
  GitHub Pages root.

Apps in this directory consume public-safe LoopX projections and fixtures. They
do not own control-plane state or write directly to LoopX registries.
