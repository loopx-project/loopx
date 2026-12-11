# Legacy Dashboard Deprecation & Absorption Plan

> **Status**: **Deprecated (Maintenance / Fallback Only — Relocated to `deprecated/dashboard/`)** — `apps/workbench` is the primary LoopX desktop and browser workspace (`LoopX.app` switched its default surface to `apps/workbench` in `#10254` / `#10272`; `LOOPX_DESKTOP_SURFACE=legacy` remains an explicit emergency fallback only).

Do not add new product features to `deprecated/dashboard/`. Build new UI and capability journeys in `apps/workbench/`.

## Capability Absorption Matrix (`dashboard` → `workbench`)

| Legacy Surface / Route | Status in `apps/workbench` | Workbench Owner | Retirement Wave |
| --- | --- | --- | --- |
| Steward conversation, overview, inline cards & periodic monitors | **Absorbed** | `StewardPage.tsx`, `StewardConversation.tsx`, `StewardOverview.tsx`, `StewardInlineCards.tsx` | Wave 3 (retire after `chat_bundle` cutover) |
| Goal details, lifecycle, acceptance, tasks, delivery work map, reports, research, files & original conversations | **Absorbed** | `GoalDetails.tsx`, `GoalLifecycle.tsx`, `GoalAcceptance.tsx`, `GoalTasks.tsx`, `GoalDeliveryWorkMap.tsx`, `GoalReports.tsx`, `GoalResearch.tsx`, `GoalFiles.tsx` | Wave 3 |
| Lark bridge & Feishu settings | **Absorbed** | `LarkSettings.tsx`, `FeishuSettingsDialog.tsx` | Wave 3 |
| Agents, accounts, quota, extensions, hosts & terminal | **Absorbed** | `AgentsPage.tsx`, `AgentAccountDialog.tsx`, `AgentQuota.tsx`, `ExtensionsPage.tsx`, `Hosts.tsx` | Wave 3 |
| `/benchmark` (`src/views/benchmark-study-page.tsx`) | **Legacy-only** | Pending absorption into `apps/workbench` or standalone static report | Wave 2 |
| `/frontstage` (`src/views/frontstage-developer-page.tsx`) | **Legacy-only** | Pending absorption or retirement | Wave 2 |
| Answer report print/share route (`answer-report-page.tsx`) | **Partial** | `GoalReports.tsx` covers in-app report review; standalone share route pending | Wave 2 |
| Packaged `loopx chat` bundle (`vite.chat.config.ts`, `loopx/presentation/chat_bundle.py`, `scripts/chat_bundle.py`, `setup.py`) | **Active coupling** | Must switch `loopx chat` / packaging contract before moving directory to `deprecated/` | Wave 3 |
| Legacy browser smokes & CI impact rules (`deprecated/dashboard/smoke/`, `scripts/ci/impact_plan.py`, `tests/presentation/*`, `examples/dashboard-*`) | **Active coupling (Wave 4a pruned unreferenced legacy smokes)** | Keep CI/test/doc-referenced smokes intact while retiring unreferenced legacy smokes & orphaned capture PNGs wave-by-wave | Wave 4 |

## Sequenced Retirement Waves

1. **Wave 1 (Completed)**: Marked `apps/presentation/dashboard/` deprecated, published this absorption ledger, and removed 46 unreferenced historical capture PNGs (`apps/presentation/dashboard/visual-evidence/` and `apps/presentation/dashboard/docs/assets/`, ~3.94 MiB).
2. **Wave 2 (Completed)**: Decoupled runtime, workflow, CI impact, and example path resolution (`#10306`, `#10307`, `#10309`, `#10311`, `#10351`, `#10492`, `#10614`).
3. **Wave 3 (Completed via `#10852`)**: Physically relocated the legacy package from `apps/presentation/dashboard/` to `deprecated/dashboard/` with depth-independent path anchoring and `chat_bundle` alignment.
4. **Wave 4 (Progressive Deletion)**: Delete absorbed views, data adapters, and redundant smokes wave-by-wave while keeping all active VerifyTree, CI, and Workbench tests green:
   - **Wave 4a (This Slice)**: Retired 53 unreferenced legacy smoke scripts/fixtures, 41 orphaned historical capture PNGs under `deprecated/dashboard/smoke/assets/` (~3.5 MiB, preserving `todo-lifecycle/{before,after}-deferred.png` referenced by `docs/reference/canonical-lease-renew.md`), 31 dead `package.json` scripts targeting only removed smokes, and 2 orphaned disposable HTTP fixtures in `tests/presentation/` (`progress_review_evidence_fixture.py`, `team_result_use_fixture.py`). Every CI workflow, test suite, example, doc-referenced smoke, and shipped `loopx chat` client recovery smoke (`smoke:chat-stream-stall` / `smoke/chat-stream-stall-smoke.ts` guarding `src/data/chat.ts`) remains intact.
   - **Wave 4b+ (Next)**: Migrate remaining CI/test-coupled legacy dashboard smokes and `chat_bundle` fallback onto `apps/workbench` / black-box VerifyTree, then retire absorbed views and data adapters.
