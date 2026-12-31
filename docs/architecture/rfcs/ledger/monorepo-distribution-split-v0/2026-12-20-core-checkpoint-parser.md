# Installed Core interrupted checkpoint validation

Supports the [distribution RFC](../../monorepo-distribution-split-v0.md), V1/V3/V5.
Base: `fb630e2b91820b86a717e36ad848a4975fa5278b`.

| Boundary | Change and evidence | Limit |
| --- | --- | --- |
| Native checkpoint reader | A Core-only wheel fails `native_session_checkpoint` on an interrupted guard because the adapter imports absent `loopx.cli`. It now composes the existing global, quota and heartbeat argument registrars. The full CLI dependency is removed; no parser rules, state owner or package contents are duplicated. | Python remains the native provider transport and command-syntax adapter. No TS authority migration is claimed. |
| Guard invariants | The existing ordinary/Core matrix passes 24 cases. On the original implementation, all 12 Core cases fail and 12 ordinary cases pass. Identity, historical flags, context modes, output, duplicate calls and subsequent work retain their checks. Four real File/SQLite held-guard cases pass. | Native responses are synthetic. An initial sparse checkout omitted the unchanged example fixture; those four setup failures are retained separately. |
| Installed boundary | A normal Core wheel build and clean offline installation on macOS arm64/Python 3.13.5 pass direct quota and prequota capture, while rejecting foreign routes, prior output and duplicate calls. All 6,201 product files match source/build, wheel and installed RECORD; 42 loaded product modules come from the installation. Native fixture files stay byte-identical. | No model call, native fork, execution authority, new dependency or activation. This is checkpoint readback, not a complete managed-task or real-model recovery qualification. |
| Compatibility and cost | The same five public-reader scenarios compare complete successful responses and rejection messages against fixed main; state remains unchanged. | No latency or complete-cost gain is claimed. R1/M3, full V1–V10 and public release remain open. |

The 2 GiB disk floor is unchanged. Environment preparation initially stopped at
that floor; reproducible task-owned source copies and caches were reclaimed,
with failure logs, wheels and source references retained. Rollback restores the
previous dependency and its Core-only failure; persisted checkpoint formats do
not change. No adjacent state-machine refactor is needed.
