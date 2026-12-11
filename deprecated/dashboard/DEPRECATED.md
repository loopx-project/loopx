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
| Legacy browser smokes & CI impact rules (`apps/presentation/dashboard/smoke/`, `scripts/ci/impact_plan.py`, `tests/presentation/*`, `examples/dashboard-*`) | **Active coupling** | Migrate durable contract coverage to `apps/workbench` / black-box VerifyTree, then retire legacy smokes | Wave 4 |

## Sequenced Retirement Waves

1. **Wave 1 (This Slice)**: Mark `apps/presentation/dashboard/` deprecated, publish this absorption ledger, and remove 46 unreferenced historical capture PNGs (`apps/presentation/dashboard/visual-evidence/` and `apps/presentation/dashboard/docs/assets/`, ~3.94 MiB, zero active repository consumers; historical bytes remain accessible in Git history).
2. **Wave 2 (Remaining Capabilities)**: Decide absorption vs retirement for `/benchmark`, `/frontstage`, and standalone answer-report share view; absorb any retained user journey into `apps/workbench`.
3. **Wave 3 (`chat_bundle` & Fallback Cutover)**: Decouple `loopx/presentation/chat_bundle.py`, `scripts/chat_bundle.py`, `setup.py`, and `LOOPX_DESKTOP_SURFACE=legacy` from `apps/presentation/dashboard/`, then move the residual legacy package into `deprecated/dashboard/`.
4. **Wave 4 (Progressive Deletion)**: Delete absorbed views, data adapters, and redundant smokes wave-by-wave while keeping all active VerifyTree and Workbench tests green.
