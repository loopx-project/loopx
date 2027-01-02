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
| Packaged `loopx chat` bundle (`vite.chat.config.ts`, `loopx/presentation/chat_bundle.py`, `scripts/chat_bundle.py`, `setup.py`) | **Active coupling** | Packaging still uses the relocated dashboard | Wave 3 |
| Legacy browser smokes & CI impact rules (`deprecated/dashboard/smoke/`, `scripts/ci/impact_plan.py`, `tests/presentation/*`, `examples/dashboard-*`) | **Active coupling** | Verify equivalent coverage in `apps/workbench` or black-box VerifyTree before retiring each behavior check | Wave 4 |

## Sequenced Retirement Waves

1. **Wave 1** marked the dashboard deprecated and removed 46 unreferenced captures from the original package.
2. **Wave 2** covers the benchmark, frontstage and report sharing journeys. The matrix above tracks the remaining decisions.
3. **Wave 3** moved the package to `deprecated/dashboard/` in [#10852](https://github.com/loopx-project/loopx/pull/10852). The chat bundle and legacy desktop fallback still need replacements.
4. **Wave 4** removes superseded files in small steps.
   - **Wave 4a** removed 40 screenshots and one gallery index from seven past runs. [The original galleries are available in Git history](https://github.com/loopx-project/loopx/tree/986855203d88ab714fa5709c9a0fadd0072991fa/deprecated/dashboard/smoke/assets). Both images used by the [lease renewal guide](../../docs/reference/canonical-lease-renew.md) remain here.
   - The [Workbench request tests](../../tests/test_chat_todo_governance.py) check user action pauses against Core. The [fallback suite](src/features/personal-workspace/personal-workspace-contract.test.mjs) now runs the former standalone parser and transition checks. Keep monitor waits there until Workbench can submit them with the task open.
   - **Next**, move the recovery checks one behavior at a time. Confirm each replacement detects the same failure before removing the original command and its fixtures.
