# RFC: LoopX Anti-Entropy Governance Architecture and Three-Tier Closed-Loop Contract (v0)

- **RFC status:** Accepted, M0 offline evidence complete and pending Maintainer review
- **Supersedes / closes:** none
- **Delivery maturity:** Proposal
- **Authors / owners:** JustinIanAI (LoopX Maintainer / Anti-Entropy Capability Owner)
- **Created:** 2026-12-20
- **Last normative revision:** 2026-12-20
- **Implementation baseline:** `loopx-project/loopx` `main @ a488961db7` (local source and offline-experiment baseline `f697d09e90`; related prerequisite PRs `#11598`, `#11620`, `#11621`, `#11636`, `#11638`)
- **Related contracts:** `docs/decisions/anti-entropy-benchmark-decisions.md`, `docs/architecture/rfcs/agent-session-execution-modes-v0.zh-CN.md`, `loopx/capabilities/anti_entropy/README.md`, `loopx/control_plane/testing/cli_output_budget.py`
- **Language mirror:** [中文版](anti-entropy-governance-v0.zh-CN.md)
- **Language policy note:** After checking `scripts/check_rfc_bilingual.py` and `scripts/generate_rfc_status_index.py`, repository CI does **not** force new RFCs to be bilingual; however, `generate_rfc_status_index.py` only indexes primary filenames that are not `.zh-CN.md` and validates the `**Supersedes / closes:**` header. A Chinese submission can use `anti-entropy-governance-v0.md` directly during review (retaining the English header keys); before formal merge, add the English primary version and the `.zh-CN.md` mirror by convention.

> Language note: this English document and its [Chinese version](./anti-entropy-governance-v0.zh-CN.md) are semantic mirrors. A difference between them is a defect.

## Document map and maintenance contract

- Sections 1–10 are the durable normative design, architectural boundaries and acceptance contract.
- Section 11 is the staged delivery milestones and entry/exit gates.
- Section 12 records unresolved open decisions (among them OD-2 has converged to a clear conclusion from M0 measured data).
- Appendices A–E are the non-normative execution ledger, decision log, evidence registry (including the **M0 offline experiment measured results `EXP-01`–`EXP-04`**), rejected alternatives, and incident lessons.

## 1. Decision summary

This RFC establishes a **zero-new-species anti-entropy governance architecture** for the LoopX repository. It does not add an independent "governance agent" runtime; instead it orthogonally allocates anti-entropy capabilities to LoopX's three existing native sites:

1. **Changes that become authoritative**:
   - **Incremental deterministic gate (`change-quality` + `canary premerge` + Workbench `reviewTask` lightweight hook)**: remains zero-LLM, millisecond-to-subsecond, Fail-Closed, and uniformly handles `anti_entropy` (AE001–AE004), per-module LOC ratchets, retired-path anti-regression, `// shortcut:` expiry blocking, and same-HEAD authoritative receipts.
   - **Incremental semantic defense (`pr-review` `slow_lane` dedicated lane)**: on top of the existing risk lanes and `P1 bloat veto` from `#11621`, fixes anti-entropy-specific semantic checks (cross-stack dual implementation, authority source-of-truth boundary violations, non-Delete-First replacement, cross-PR module collision freeze).
   - **Proactive legacy debt cleanup and rule sedimentation (native dedicated Governance `Loop`)**: runs periodically as a standard LoopX Goal (controlled Quota + Write-Scope + `Never Cut` boundary), responsible for legacy dual-stack watermark scanning, maintaining `retirement-registry.yaml`, dispatching Delete-First cleanup PRs by Wave, and sedimenting high-frequency `pr-review` P1 patterns into deterministic rules.
2. **Key engineering prerequisite established by M0 offline experiments**:
   - Measurements show the Python AST path (`oracles.py`) has a false-positive rate of **0.0% (0/9)** and takes only **5.05–26.82 ms** per run; but the TypeScript hand-written lexer (`js_reference.py`) on real Workbench `steward-*.ts` (11,732L) triggers a **100.0% (17/17)** conservative false block of `AE004-INSUFFICIENT_SOURCE_EVIDENCE` due to computed-property destructuring syntax in `steward-inbox.ts` and `steward-reply-recovery.ts`. Therefore, **upgrading TS symbol analysis to the TypeScript Compiler API (reusing the `#11598` extension worker pool) is listed as a hard prerequisite before enabling TS blocking in M1/M2**.
3. **Boundaries kept unchanged**:
   - The `loopx/control_plane/` safety and authority core is classified as **`Never Cut`**; weakening safety assertions, permission boundaries, or receipt validation to hit LOC metrics is forbidden.
   - `change-quality` remains the sole delivery-receipt authority; `anti_entropy` does not build its own receipt store; the Governance `Loop` has no exemption privilege.
4. **Default and opt-in boundary**:
   - Ordinary daily `fast_lane` PRs keep zero-model incremental review cost; `anti_entropy verify` blocks only tasks hitting `retirement-registry.yaml` or explicitly declaring `retirement_basis`; the Workbench `reviewTask` lightweight hook rolls out in advisory mode in its first phase.
5. **Core safety and compatibility constraint**:
   - The governance facility itself is constrained by code-size budgets (new core guardrail code per change must stay strictly at the `<= 500 LOC` reference line, avoiding "the governance facility becoming a new entropy source").
6. **Items this RFC does not yet approve**:
   - Not approving default hard blocking of AE001–AE004 on ordinary PRs without retirement declarations;
   - Not approving auto-merge of cleanup PRs generated by the Governance `Loop` (all cleanup PRs must pass independent Review and Gate release).

## 2. Problem and motivation

### 2.1 Real failure phenomena (based on real `loopx-project/loopx` PRs in 2026-12 and local source evidence)

Under high-speed concurrent iteration (`apps/workbench/` alone produced 299 commits between 2026-12-15 and 12-20), LoopX repeatedly exhibited four categories of structural entropy growth, and **existing point tools failed to intercept them beforehand**:

1. **Cross-stack dual implementation and temporary-directory sprawl**: PR `#11602` (`+5,624/-1,974`, `del/add=35.1%`) created an 8-file 3,393-line temporary directory `daemon/src/lark-foundation/` in the Workbench Daemon, forming a dual-language dual implementation with Python `loopx/extensions/lark/` (110 files 57,137 lines); under `loopx canary premerge` this PR still reported `architecture_bloat_detected=false`, and only manual review intervention placed a Hold, closed by `#11639` (84 files, `+9,528/-5,736`, physically deleting 12 old Python modules).
2. **Non-authoritative layer re-inventing control-plane wheels**: PR `#11557` (`+991/-86`, `del/add=8.7%`) continued to layer shadow Turn/Quota logic in `native_chat` (79 files 41,473 lines), likewise passing `canary premerge` directly (`ok=true`), and finally sank wholesale into Core via `#11638` (merged, `native_chat` net deletion `-455` lines, 0 new files).
3. **Dual split-brain entry merged then reverted**: PR `#11438` (`+2,260/-327`, `del/add=14.5%`) merged without real Core closed-loop verification, then was fully reverted by `#11632` only **1 hour 44 minutes** later; the same class of entry silent-regression problem continued seesawing in `#11633` and `#11642`.
4. **Workbench-side 12,585-line TS steward bypass and legacy debt accumulation**: exact local source statistics (`f697d09e90`) show `apps/workbench/packages/daemon/src/steward-*.ts` totals 8 files and **12,585 lines** (`steward-dispatch.ts` 3,423L, `steward-supervision.ts` 3,343L, `steward-ledger.ts` 2,184L, `steward-inbox.ts` 1,442L, `steward-main-wake.ts` 853L, `steward-reply-recovery.ts` 648L, `steward-budget-guard.ts` 506L, `steward-escalation.ts` 186L), directly dispatching local Coding Agents and local review for non-Goal `supervised` tasks, **bypassing Core `loopx turn` and `change-quality` throughout**; even after `#11625` deletes `steward-main-wake.ts` (`-853L`), the remaining 7 files still reach **11,732 lines**. Meanwhile the top level of `docs/architecture/rfcs/` has accumulated 126 RFC files (65 English + 61 Chinese mirrors, of which **27** are in `Proposal only` / `Design only` / `Superseded` / `Retired` unlanded or historical states), and `live_decision.py` measured on `f697d09e90` had drifted to **656L** (crossing the 650L ceiling by `+6L`, only patched post-hoc by `#11600`).

### 2.2 Why existing point mechanisms cannot solve it locally

- **`change-quality` + `anti_entropy` alone are insufficient**: `anti_entropy` (commit `ac74f90c47`) is a `default_enabled: false`, task-scoped deletion validator that only verifies "whether symbols declared to be removed are fully removed". For newly added duplicate directories without retirement declaration (`#11602`), cross-layer logic stacking (`#11557`), missing real Core closed loop before merge (`#11438`), and Workbench steward flows bypassing Core, its interception rate is **0%**; and M0 measurements further exposed that its TS lexer, on real Workbench code, triggers 100% conservative `AE004` false blocks due to computed-property destructuring.
- **`pr-review` alone is also insufficient**: `pr-review`'s field of view is limited to a single PR's diff; it cannot proactively launch multi-wave physical subtraction against legacy debt nobody touches (11,732–12,585 lines of `steward-*.ts`, 27 unlanded/historical RFCs, expired compatibility layers), nor automatically sediment high-frequency human/model review findings back into deterministic rules.

### Invariants

1. **Sole receipt authority**: `change-quality` is the only issuer of delivery-acceptance receipts; no governance capability may build a parallel receipt store.
2. **Orthogonal deterministic and semantic responsibilities**: synchronous blocking paths (`change-quality`, `canary premerge`, `reviewTask` hook) must be 100% deterministic, zero-LLM-inference, reproducible; semantic deduplication and architecture adjudication occur only in `pr-review slow_lane` and the asynchronous Governance `Loop`.
3. **Zero-new-species principle**: no independent governance Agent runtime is added; incremental governance reuses `pr-review`, legacy governance reuses native LoopX Goal/Loop.
4. **Safety core does not trade lines (Never Cut)**: no LOC ratchet or slim-down target may come at the cost of deleting/weakening permission boundaries, receipt validation, anti-forgery guards, or isolation tests.
5. **Governance facility self-constraint**: new deterministic guardrail code must be subject to the same maintainability and size budgets, avoiding entropy governance producing entropy.

## 3. Scope and non-goals

### In scope

- The deterministic integration contract between Core `change-quality` / `canary premerge` and `anti_entropy`, the per-module LOC ratchet, and retired-path anti-regression guards.
- Upgrading `anti_entropy`'s TS symbol analysis from the hand-written lexer `js_reference.py` to the TypeScript Compiler API (eliminating the 100% computed-property-destructuring `AE004` false block found by M0 measurements).
- Connecting Workbench `steward-supervision.ts` (`reviewTask`) to the read-only `loopx anti-entropy inspect` lightweight hook, and freezing the `calli.sock` RPC method set boundary.
- The anti-entropy dedicated review dimension and P1 blocking conditions for `loopx pr-review` `slow_lane`.
- The operating contract, `retirement-registry.yaml` Schema, and rule feedback loop for the native Governance `Loop` (`anti-entropy-governance` Goal).

### Non-goals

- Not rewriting or replacing the Core `control_plane/` Turn/Quota/Authority kernel.
- Not directly deleting the Workbench non-Goal steward stack in this RFC (only locking its 11,732–12,585L watermark, closing the `reviewTask` acceptance bypass, and establishing a subsequent wave retirement mechanism).
- Not modifying external GitHub Actions infrastructure or forcing an auto-merge bot.

## 4. Current-system contract

On baseline `main @ a488961db7` (local measurement baseline `f697d09e90`), existing assets that are not yet connected into a closed loop include:

| Existing component | Authoritative owner path | Current capability | Gap |
| :--- | :--- | :--- | :--- |
| Anti-Entropy Oracles | `loopx/capabilities/anti_entropy/{oracles,js_reference,turn_context}.py` | AE001–AE004 deterministic AST/lexical verification, `loopx anti-entropy inspect/verify` | `default_enabled: false`; Python false-positive 0%, but `js_reference.py` triggers 100% `AE004` false blocks on real TS repositories |
| Premerge Canary | `loopx/canary/premerge.py` (`#11620` merged) | TS/Py compile checks, diff size statistics, `additions>1500 && del/add<0.15` bloat warning | Does not measure per-module watermarks, does not block cross-stack duplicate directories; lets `#11602`/`#11557` through |
| PR Review risk lane | `loopx/control_plane/capabilities/pr_review_approval_closeout.ts`, `review_contract.py` (`#11621` merged) | `fast_lane`/`slow_lane` classification, cross-PR collision detection, `P1 bloat veto`, Steward bloat freeze | Not yet integrated on the Workbench side; lacks a periodic feedback loop to deterministic rules |
| CLI output and single-file budget | `loopx/control_plane/testing/cli_output_budget.py`, `test_live_decision_contract.py` | 10 primary surfaces + 19 variant budgets, `live_decision.py <= 650L` | Narrow coverage (scattered unit tests), zero Workbench TS coverage; on `f697d09e90` `live_decision.py` had drifted to 656L |
| Workbench TS steward | `apps/workbench/packages/daemon/src/steward-*.ts` (8 files 12,585L) | Local `steward_tasks`, 30s supervision, `reviewTask`, `calli.sock` RPC | Non-Goal path completely bypasses Core `change-quality` and `anti_entropy` |

## 5. Proposed architecture

### Ownership and authority

```mermaid
flowchart LR
    subgraph T1["Tier 1: Deterministic gate foundation (sync / zero-LLM / Fail-Closed)"]
        CQ["change-quality + canary premerge (AE001-004 / per-module ratchet / retirement anti-regression / shortcut expiry)"]
        WBH["Workbench reviewTask lightweight hook (read-only subprocess anti-entropy inspect + calli.sock lock table)"]
    end

    subgraph T2["Tier 2: Incremental semantic defense (Per-PR Slow-Lane)"]
        PRR["pr-review slow_lane dedicated analysis (cross-stack dual implementation / authority boundary violations / collision freeze / Delete-First check)"]
    end

    subgraph T3["Tier 3: Legacy offense and rule evolution (native Governance Loop)"]
        GL["Governance Loop (standard LoopX Goal: weekly checkup / retirement-ledger dispatch / high-frequency P1 sedimenting new rules)"]
    end

    Diff["Core Turn / Workbench Task / GitHub PR"] --> CQ
    Diff --> WBH
    WBH -. "shares the same deterministic Oracle" .-> CQ
    CQ --> PRR --> Main["main trunk"]
    Main -. "read-only watermark & telemetry scan" .-> GL
    PRR -. "high-frequency P1 semantic patterns" .-> GL
    GL -- "Delete-First cleanup PR with retirement_basis" --> CQ
    GL -- "new deterministic AST/regex/budget rule PR" --> CQ
```

- **Single adjudication authority division**:
  - Sole authority for delivery receipts and deterministic blocking: `Core change-quality` + `loopx canary premerge`.
  - Sole authority for PR semantic blocking: `loopx pr-review` (`slow_lane` dedicated dimensions).
  - Sole authority for legacy retirement scheduling and watermark inspection: the native `anti-entropy-governance` Goal (reads/writes `retirement-registry.yaml` and `module-ratchet-baseline.json`, does not modify any business receipt).
  - **Forbidden alternate authorities**: no new independent "governance daemon" or second approval/receipt database; no Workbench rewriting `anti_entropy` Oracle in TS.

### State model and schema

This RFC introduces two Git-version-controlled declarative governance manifests (JSON/YAML, both subject to Schema validation and monotonic-decrease-only constraints):

1. **`docs/governance/retirement-registry.yaml`** (retirement debt ledger):
   - `schema_version`: `"loopx_retirement_registry_v0"`
   - `entries[]`: each entry has `id`, `owner`, `status` (`active_debt | retiring | retired`), `remove_by` (ISO date or milestone), `target_paths[]`, `target_symbols[]`, `allow_compat_seam` (bool), `replacement_owner`, `rationale`.
   - **Semantic constraints**:
     - When any PR touches the `target_paths` of an `active_debt`/`retiring` entry, `change-quality prepare` automatically injects the corresponding `anti_entropy_basis`;
     - Once an entry becomes `retired`, its `target_paths` and `target_symbols` automatically enter the L0 **retired-path anti-regression blacklist**, and reintroduction is Fail-Closed blocked.
2. **`docs/governance/module-ratchet-baseline.json`** (per-module LOC watermark baseline):
   - Drawing on `loopx-workflow` `slimming-baseline.json`, the first batch locks **88** high-entropy hotspot modules (`apps/workbench/packages/daemon/src/steward-*.ts` 8 files, `loopx/capabilities/native_chat/` 79 files, `loopx/control_plane/quota/live_decision.py` 650L red line) at exact line-count watermarks and `never_cut: true/false` annotations;
   - When a module's line count decreases, the cleanup PR lowers the baseline in sync; if a legitimate new requirement must break the baseline, the reason must be explicitly declared in PR metadata and automatically escalates to `slow_lane` review.

### Command or event lifecycle

1. **Core path (Managed Turn / PR Premerge)**:
   - `change-quality prepare` reads `retirement-registry.yaml` and the Todo `retirement_basis` → on hit runs `loopx anti-entropy verify --workspace <bound> --format json` → writes the `AntiEntropyReceipt` summary into the delivery evidence packet → `canary premerge` verifies `module-ratchet-baseline.json` in parallel (measured P95 `4.79 ms`) and `// shortcut:` expiry labels.
2. **Workbench bypass patch (`steward-supervision.ts` `reviewTask`)**:
   - When a non-Goal `supervised` task enters `reviewTask` and its changes hit `retirement-registry.yaml` or the task description contains refactoring/cleanup intent, it read-only executes `loopx anti-entropy inspect --workspace <worktree> --format json` (measured warm start P50 `353.40 ms` / P95 `374.76 ms`, timeout ceiling `<= 5s`, failures do not damage local SQLite state and record structured events into `steward_supervision_events`).
   - Phase 1 only outputs advisory evidence for the local reviewer; Phase 2, after the TS Compiler API upgrade is complete and M2 false-positive rate `< 5%`, enables automatic rework for tasks hitting `retired` regressions or explicit retirement (counted into the existing `<= 2` rework ceiling).
3. **PR semantic lane (`pr-review slow_lane`)**:
   - Reusing `#11621` `classifyPrReviewRiskLane`, when a PR triggers `slow_lane` (`> 10` files, `> 500` net additions, crosses Core/Workbench directories, or hits an Open PR collision), forcibly attaches 4 anti-entropy review checklist items: cross-stack duplication check, single authority source check, Delete-First check, temporary-directory TTL check.
4. **Native Governance `Loop` periodic events**:
   - Wakes weekly on a timer (read-only inspection Turn): compares repository-wide watermarks, `retirement-registry.yaml` due entries, the zombie degree of 27 unlanded/historical RFCs, and `pr-review` high-frequency `[P1]` labels over the past 7 days;
   - Produces a read-only checkup report, and creates up to N controlled cleanup Todos/PR drafts for due entries (self-review, self-approval, self-merge strictly forbidden).

### Provider or extension contract

- `anti_entropy` remains language- and runtime-neutral: Python source uses native `ast` (measured 0% false positives); TS/JS source must, in M1/M2, upgrade `js_reference.py` to a TypeScript Compiler API parser (reusing the `#11598` TS extension worker pool), eliminating the measured computed-property-destructuring `AE004` conservative false block.
- Workbench consumes `loopx anti-entropy inspect` through the CLI JSON contract, creating no direct cross-language code coupling.

## 6. Alternatives and design choices

| Alternative | Advantages | Defects and reasons not adopted |
| :--- | :--- | :--- |
| **Only enhance `change-quality` + `anti_entropy` (Tier 1)** | Smallest change surface, 100% deterministic | Evidence shows pre-emptive interception rate on the 4 entropy-increasing PRs is only **0/4 (0%)** (misses `#11602`/`#11557`/`#11438`/`#11600`), and 0 coverage of the Workbench 12,585L bypass |
| **Add an independent "bypass governance Agent" runtime** | Strong semantic capability, global inspection possible | Introduces a new scheduler, new state surface, and new authority boundary; violates the "zero-new-species" invariant and makes the governance facility itself a new entropy source |
| **Only rely on `pr-review` dedicated lane (Tier 2)** | Zero new species; can raise pre-emptive interception to 4/4 (100%) | Cannot proactively launch multi-wave subtraction against legacy dead code / 27 unlanded historical RFCs, and lacks a rule-sedimentation loop |
| **This RFC's approach: `change-quality` deterministic foundation + `pr-review` dedicated lane + native Governance `Loop` (Tier 3)** | Zero new species; incremental defense and legacy debt repayment are orthogonally decoupled; fully dogfooded | M0 measurements confirm the TS lexer must first be upgraded to the TS Compiler API before enabling blocking on Workbench |

## 7. Safety, privacy, and compatibility

- **Default-off and canary compatibility**: `module-ratchet-baseline.json` in its first batch covers only the declared 88 hotspot modules and does not lock down new-feature directories across the repo; the Workbench `reviewTask` hook rolls out in advisory mode by default behind a config switch, ensuring degradation without blocking.
- **Permission and self-review isolation**: the Governance `Loop` is strictly constrained by existing `write-scope` and independent `pr-review` review; it is forbidden to Approve or Merge its own PRs.
- **Public/private data boundary**: `retirement-registry.yaml`, `module-ratchet-baseline.json`, and all empirical data tables record only public repository paths, PR numbers, and statistics; local paths, credentials, or private session content are strictly forbidden (every change must pass `loopx check`).
- **Split-brain prevention and version compatibility**: if an older Core connected by Workbench does not support the `anti-entropy inspect` subcommand, the lightweight hook records `anti_entropy_unavailable` telemetry and fails open (EXP-04 verified zero uncaught-exception degradation with missing binary), without affecting the ordinary development flow.

## 8. Migration and rollback

- **Preflight check**: M0 offline experiments (`EXP-01`–`EXP-04`) are complete; M1 admission requires first fixing the `js_reference.py` computed-property-destructuring false block (upgrading to the TS Compiler API).
- **Staged cutover**: M0 (evidence and manifest accounting, completed) → M1 (TS parser upgrade + deterministic ratchet + `pr-review` dedicated lane) → M2 (Workbench `reviewTask` advisory canary for two weeks collecting measured false-positive rate) → M3 (native Governance `Loop` weekly trial run).
- **One-click rollback**: all deterministic gates are mounted through manifest configuration and a single-point switch; if a rule triggers an unexpected false positive, marking `disabled` in the corresponding manifest or reverting the single configuration PR enables second-level rollback, with no destructive database migration.

## 9. Validation and acceptance

### 9.1 Three-tier comparative empirical matrix across 5 groups of real historical PRs (GitHub facts + M0 offline measurements filled in)

The table below merges 5 verified real PRs on `loopx-project/loopx` with local `f697d09e90` offline replay measurement data, fully comparing the effects of the three governance architecture tiers:

| Group | Real PR sample (GitHub measured baseline) | Tier 1: `change-quality` + `anti_entropy` only | Tier 2: Tier 1 + `pr-review` dedicated + L0 ratchet + WB lightweight hook | Tier 3: Tier 2 + native Governance `Loop` | M0 offline sandbox measured data (`f697d09e90`) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **A. Lark dual implementation** | `#11602` (`+5,624/-1,974`, `del/add=35.1%`, containing 3,393L `lark-foundation/`) vs `#11639` (`+9,528/-5,736`, `del/add=60.2%`, deletes 12 old Py modules net `-2,979L`) | **MISS**: `canary premerge` measured `bloat=false` | **HIT**: `slow_lane` + cross-stack dual-implementation P1 + collision freeze | **HIT + closure**: tracks `#11639` retirement and sediments the ban on new `lark-cli` runners into L0 | Python AST verified 4 old modules 8 symbols: `verdict=passed`, `8/8` certified retired, **0 false positives**, elapsed **`26.82 ms`** |
| **B. Turn/Quota shadow logic** | `#11557` (`+991/-86`, `del/add=8.7%`, CLOSED) vs `#11638` (`+2,299/-973`, `del/add=42.3%`, `native_chat` net `-455L`, MERGED) | **MISS**: `canary premerge` measured `ok=true` | **HIT**: `native_chat` ratchet exceeded (`+905L`) + `slow_lane` boundary-violation P1 | **HIT + anti-regression**: writes shadow symbols deleted by `#11638` into the retirement blacklist | Python AST verified `antigravity_activity.py` clean retirement: `verdict=passed`, **0 false positives**, elapsed **`5.05 ms`**; ratchet blocked `#11557` `+905L` net increase |
| **C. Dual split-brain merged then reverted** | `#11438` (`+2,260/-327`, `del/add=14.5%`) → fully reverted by `#11632` **104 minutes later**; similar `#11633` vs `#11642` (`+2,128/-993`) | **MISS**: no retirement declaration, `anti_entropy` zero triggers | **HIT**: `slow_lane` + `del/add<15%` + real Core closed-loop P1, pre-emptively saves **2,260L** rework | **HIT + escort**: locks `managedLaunch` against regression and checks downgrade logs weekly | TS sandbox (including `steward-reply-recovery.ts`) elapsed **`17.64 ms`**, exposing `js_reference.py` computed-property-destructuring `AE004` conservative false block (`5/5`); pre-emptive interception avoids **2,260L** rollback |
| **D. Legacy retirement and WB bypass** | `#11625` (`+1,375/-4,601`, net `-3,226L`, deletes `steward-main-wake.ts` `-853L`); remaining 7 `steward-*.ts` totaling **11,732L** still bypass Core | **PARTIAL**: validates only when `basis.json` is hand-written; **0% coverage** of the remaining 11,732L bypass | **HIT (lock watermark + patch bypass)**: ratchet locks `<=11,732L` + `reviewTask` lightweight hook patches the hole; does not proactively clean legacy debt | **HIT + proactive debt repayment**: weekly scans of TS/Py steward overlap and legacy RFCs, proactively dispatches subtraction PRs | Scanning 7 files 11,732L elapsed `352.84–411.13 ms` (`steward-inbox.ts` likewise triggers `12/12` TS `AE004`); CLI `inspect` lightweight hook warm P50 **`353.40 ms`** / P95 **`374.76 ms`**; measured unlanded/historical RFCs **27** (41.5% of 65 English primary RFCs) |
| **E. Budget overrun and validation efficiency** | `#11600` (`live_decision.py` 656L broke 650L, fixed post-hoc to 648L); `#11578` (`-42.2%`) / `#11579` (`-52.7%`) SQLite speedups | **MISS**: on `f697d09e90` measured drift to 656L unblocked | **HIT**: L0 per-module ratchet blocks at the 651L premerge run | **HIT + efficiency governance**: periodically inspects modules approaching red lines and slow test suites | 88-module L0 ratchet full-scan P50 **`4.69 ms`** / P95 **`4.79 ms`**, found **1 over-limit module** on site: `live_decision.py` (**`656L > 650L`, `+6L`**) |
| **Aggregate quantitative summary** | **5 real samples (4 pre-emptive interception + 1 legacy/bypass)** | Pre-emptive interception: **0/4 (0%)**; overall coverage: **1/5 (20%)** | Pre-emptive interception: **4/4 (100%)**; overall coverage: **4/5 (80%)** | Pre-emptive interception: **4/4 (100%)**; overall coverage: **5/5 (100%)**; new species: **0** | Python AST false-positive rate **`0.0%` (0/9)**; TS hand-written lexer conservative false block **`100.0%` (17/17)**; deterministic gates combined P95 **`379.55 ms`** (`4.79 + 374.76 ms`); 3-Arm TS single-file net reduction **`-853L`** |

### 9.2 Normative acceptance table (hard thresholds for merge and promotion)

| Claim | Test or evidence | Required result | M0 measured status / boundary |
| :--- | :--- | :--- | :--- |
| 5 groups of historical PR offline replay evidence complete | Run offline replay script to collect `EXP-01`–`EXP-04` measured data | All metrics filled with real numbers, Python/TS false-positive rate `< 5%` | **Partial pass (blocker found)**: Python `0.0%` passes; TS `js_reference.py` is `100.0%` (computed-property-destructuring `AE004`), converted into an M1 hard prerequisite fix item |
| Deterministic gate latency controlled | `l0-ratchet` + `loopx anti-entropy inspect` CLI end-to-end timing | Incremental check P95 elapsed `<= 3,000 ms` | **PASS**: L0 ratchet P95 `4.79 ms` + CLI warm P95 `374.76 ms` = **`379.55 ms`** (cold start `1,962.05 ms`, all `< 3,000 ms`) |
| Guardrail itself does not bloat | Count M1 new core guardrail production code lines | New core guardrails `<= 500 LOC` | Pending M1 implementation acceptance (excluding declarative JSON/YAML baseline and unit tests) |
| Workbench bypass patch safe degradation | `steward-supervision.test.ts` injects Core unavailable/timeout scenarios | `reviewTask` does not crash, does not block local SQLite, correctly records `anti_entropy_unavailable` | **M0 subprocess degradation verified** (missing binary zero-exception fail-open); full TS unit tests pending M2 acceptance |
| Governance `Loop` zero self-approval authority | `pr-review` anti-self-review tests + `write-scope` boundary-violation negative cases | Any boundary-violating write or self-approval attempt 100% Fail-Closed rejected | Pending M3 implementation acceptance |

## 10. Operational contract

- **Observability**: all deterministic blocks and advisory findings output unified structured JSON reason codes (`AE001`–`AE004`, `RATCHET_EXCEEDED`, `RETIRED_PATH_REINTRODUCED`, `SHORTCUT_EXPIRED`, `DUAL_STACK_OVERLAP`).
- **Capacity and budget**: the Governance `Loop` by default wakes at most once per week and generates at most 3 pending-review cleanup PRs per cycle, preventing flooding that consumes maintainer attention.
- **Human override escape valve**: urgent live-mitigation PRs may temporarily exempt the ratchet via explicit `Review-Escalation: maintainer` + `// shortcut: target=<RFC/Issue> remove-by=<YYYY-MM-DD>` and are automatically registered into `retirement-registry.yaml` for repayment tracking.

## 11. Normative delivery plan

| Milestone | Shipped behavior | Entry gate | Exit evidence | Rollback |
| :--- | :--- | :--- | :--- | :--- |
| **M0 (evidence and accounting)** | Complete offline replay of 5 groups of real PRs (`EXP-01`–`EXP-04`), quantitatively exposing the `js_reference.py` TS false-block root cause; establish the 88-module hotspot watermark baseline and the 27 unlanded/historical RFC legacy ledger | Review of this RFC draft and experiment methodology | **Completed** (see 9.1 and Appendix C.2 measured data) | Pure data and documentation, direct revert |
| **M1 (TS parser upgrade + deterministic gate + `pr-review` dedicated)** | Upgrade TS symbol analysis to the TS Compiler API (zero out `AE004` computed-property-destructuring false positives); `change-quality` links the retirement manifest; `canary premerge` connects the 88-module ratchet and retired-path anti-regression; `pr-review slow_lane` enables 4 anti-entropy checks | M0 evidence passes (completed) | TS false-positive rate `< 5%` and the first 3 rows of the 9.2 acceptance table all green | Turn off manifest rules or revert the M1 PR |
| **M2 (Workbench bypass patch)** | `steward-supervision.ts` `reviewTask` connects `anti-entropy inspect` (advisory mode) + freezes the `calli.sock` RPC whitelist | M1 stable for 1 week and TS false-positive `< 5%` | Two-week canary measured false-positive rate `< 5%` and degradation unit tests all green | Set switch to disable the hook |
| **M3 (native Governance `Loop` trial run)** | Launch the `anti-entropy-governance` standard Goal; output legacy checkup reports weekly, automatically draft Delete-First PRs for due items, and bi-weekly sediment 1–2 high-frequency `pr-review` rules into deterministic gates | M2 stable for 2 weeks | Effective cleanup PRs produced for 2 consecutive cycles and 0 false hits on `Never Cut` modules | Pause the Goal's periodic scheduling |

## 12. Open decisions

1. **OD-1: Trigger threshold for switching the Workbench `reviewTask` lightweight hook from advisory to blocking**
   - **Owner**: Workbench Maintainer + Anti-Entropy Owner
   - **Options**: (A) block only tasks hitting `retirement-registry.yaml`; (B) block all tasks with refactoring-intent labels; (C) stay advisory permanently.
   - **Recommendation**: start with (A) first, relying on two weeks of M2 canary live real false-positive-rate telemetry (pending M2 live collection) for the decision.
2. **OD-2 (converged by M0 evidence): Whether the `js_reference.py` hand-written lexer parser needs to be upgraded to the native TypeScript Compiler API**
   - **Owner**: Anti-Entropy Owner
   - **M0 measured evidence**: on real `steward-*.ts` (11,732L), computed-property destructuring in `steward-inbox.ts` and `steward-reply-recovery.ts` triggered a **100.0% (17/17)** conservative `AE004` false block, far exceeding the `>= 5%` threshold.
   - **Recommended conclusion**: **explicitly adopt option (B)** — in M1, reuse the TS extension worker pool merged in `#11598` to connect the native TypeScript Compiler API, as a hard prerequisite for enabling TS blocking.
3. **OD-3: Whether to set a hard ceiling on the number of active RFCs in `docs/architecture/rfcs/` (drawing on `loopx-workflow` Active ≤ 12)**
   - **Owner**: Core Maintainers
   - **M0 measured evidence**: currently 65 English primary RFCs (126 English/Chinese files), of which **27** are `Proposal only` (20), `Design/Evaluation/Deferred` (4), `Superseded` (2), or `Retired` (1).
   - **Recommendation**: start with (A) (only mandate `Supersedes / closes` for new RFCs and have the Governance `Loop` remind weekly on archival), and evaluate whether to set a hard ceiling after the 27 legacy ones are digested.

## Appendix A: Execution ledger (non-normative)

- **2026-12-20 (M0 offline evidence slice)**: on `loopx-project/loopx @ f697d09e90`, ran `EXP-01`–`EXP-04` read-only, verifying Python AST 0% false positives, L0 88-module ratchet 4.79 ms hitting `live_decision.py` 656L overrun, `loopx anti-entropy inspect` CLI warm P95 374.76 ms, and discovering that `js_reference.py` on real Workbench TS has a 100% computed-property-destructuring `AE004` false block. After formal merge, continuously record under `docs/architecture/rfcs/ledger/anti-entropy-governance/` according to M1–M3.

## Appendix B: Decision log

| Date | Decision | Owner / approval | Alternatives | Normative sections changed |
| :--- | :--- | :--- | :--- | :--- |
| 2026-12-20 | Reject "new bypass governance Agent"; establish the zero-new-species architecture of "deterministic gate + `pr-review` dedicated + native Governance `Loop`" | Pending Maintainer review approval | `change-quality` only; independent bypass governance Agent | Sections 1, 5, 6 |
| 2026-12-20 | Based on M0 measurements (TS `AE004` 100% false block), list TS Compiler API upgrade as an M1 hard prerequisite (converging OD-2) | Pending Maintainer review approval | Keep hand-written lexer `js_reference.py` | Sections 1, 3, 5, 11, 12 |

## Appendix C: Evidence registry

### C.1 Verified baseline evidence (GitHub MCP + local source evidence)

| Evidence id | Claim | Baseline / environment | Artifact or command | Result | Privacy / validity boundary |
| :--- | :--- | :--- | :--- | :--- | :--- |
| E1 | `#11602` created 3,393L `lark-foundation/` yet still passed `canary premerge` | `loopx-project/loopx` PR `#11602` (`e072607e`) | GitHub PR `#11602` metadata & validation disclosure | **verified** (`34f, +5,624/-1,974`, `bloat=false`) | Public repository PR metadata |
| E2 | `#11639` physically deleted 12 old Python Lark modules and absorbed `#11602` | `loopx-project/loopx` PR `#11639` (`0ece6a58`) | GitHub PR `#11639` metadata | **verified** (`84f, +9,528/-5,736`, `del/add=60.2%`) | Public repository PR metadata |
| E3 | `#11557` layered shadow logic and passed `canary premerge`; `#11638` merged deleting `-455L` | `loopx-project/loopx` PR `#11557` / `#11638` | GitHub PR `#11557` & `#11638` | **verified** (`#11557` closed; `#11638` merged `2026-12-20T05:27Z`) | Public repository PR metadata |
| E4 | `#11438` fully reverted by `#11632` 104 minutes after merge | `loopx-project/loopx` PR `#11438` / `#11632` | GitHub PR `#11438` (`12:50Z`) & `#11632` (`14:34Z`) | **verified** (`+2,260/-327` → reverted) | Public repository PR metadata |
| E5 | Workbench TS steward totals 8 files 12,585L bypassing Core; after `#11625` deletes 853L, 7 files 11,732L remain | `f697d09e90` + PR `#11625` | Python line-count statistics `steward-*.ts` + PR `#11625` | **verified** (`12,585L`, after deleting `steward-main-wake.ts` `-853L` becomes `11,732L`) | Statistics of source structure and public PRs only |
| E6 | `loopx-workflow` 5-layer full-lifecycle constraint measured net reduction of `-21.0%` with guardrail `498L <= 500L` | `JustinIanAI/loopx-workflow` PR `#207`, `#212`, `#216`, `#217`, `#223`, `#224` | GitHub PR metadata & validation matrices | **verified** (`32,457L → 25,643L`, honestly stopped at the mid-stage Gate) | Public repository historical evidence |

### C.2 M0 offline replay experiment measured results (run read-only in sandbox on 2026-12-20 at `f697d09e90`)

| Evidence id | Experiment goal | Execution baseline and sample | Measured result | Acceptance verdict |
| :--- | :--- | :--- | :--- | :--- |
| **EXP-01** | Measure detection and false-positive rate of `anti-entropy verify` on real Python + TS retirement sandboxes | `f697d09e90` read-only temporary sandbox: Case A (`extensions/lark/` 4 files 8 symbols), Case B (`native_chat/antigravity_activity.py` 1 symbol), Case C (`steward-escalation.ts` 5 symbols), Case D (`steward-main-wake.ts` 12 symbols scanned across 7 sibling files 11,732L) | **Python AST**: `9/9` pass, **`0.0%` false positives** (Case A `26.82 ms`, Case B `5.05 ms`); **TS `js_reference.py`**: `0/17` pass, **`100.0%` conservative `AE004` false block** (Case C `17.64 ms` stuck at `steward-reply-recovery.ts`, Case D `352.84–411.13 ms` stuck at `steward-inbox.ts`, both due to unparseable computed-property destructuring) | **Python PASS / TS exposes M1 blocker** (directly converges OD-2 to adopt TS Compiler API) |
| **EXP-02** | Measure L0 per-module ratchet + three-tier rules interception rate and elapsed time on 4 bad samples | 88 hotspot module baseline (8 `steward-*.ts` + 79 `native_chat/*.py` + `live_decision.py` 650L red line), 20 full-scan repeats + 4 PR rule replays | 88-module scan **P50 `4.69 ms` / P95 `4.79 ms`**; found 1 real over-limit file on site: `live_decision.py` **`656L > 650L` (`+6L`)**; 4 bad samples pre-emptive interception: **Tier 1 `0/4` vs Tier 2 `4/4` vs Tier 3 `4/4`** | **PASS** (latency far below `3,000 ms`, accurately reproduces `#11600` drift) |
| **EXP-03** | Measure official `compare_arms.py` + real TS `steward-main-wake.ts` three-arm sandbox comparison | `python3 examples/anti_entropy/compare_arms.py` + `steward-main-wake.ts` (853L) single-file three-arm comparison | Official script `rc=0`, elapsed **`273.18 ms`**, three-arm results `['rejected', 'rejected', 'passed']`; real TS three arms: Arm 1 keeps old file (`rejected`, `+2L`, `AE001+AE004`, `27.79 ms`), Arm 2 zombie stub + comments (`rejected`, `-848L`, `AE001+AE002+AE003`, `7.83 ms`), Arm 3 clean `/dev/null` deletion (`passed`, **`-853L`**, `0` findings, `8.16 ms`) | **PASS** (proves three-arm semantics are precise without computed-property destructuring) |
| **EXP-04** | Measure Workbench `reviewTask` subprocess invocation of `loopx anti-entropy inspect` latency, degradation, and RFC legacy scan | `loopx.entrypoint:main anti-entropy inspect --format json` (8 runs, workspace 12,585L `steward-*.ts`) + missing-binary degradation + full `docs/architecture/rfcs/` scan | CLI subprocess cold start **`1,962.05 ms`**, warm start **P50 `353.40 ms` / P95 `374.76 ms`** (`rc=0`, `verdict=passed`); missing-binary zero-exception fail-open verified; RFC legacy totals **126** files (65 EN / 61 ZH), `STATUS.md` 62 Accepted / 2 Superseded / 1 Retired, `README.md` 20 Proposal only + 4 Design/Deferred, totaling **27** unlanded or historical RFCs | **PASS** (warm P95 far below the `1,500 ms` target, degradation safe) |

## Appendix D: Rejected or superseded alternatives

1. **Rejected alternative: independent "bypass dedicated governance Agent" runtime**
   - **Invariant violated**: violates the "zero-new-species principle" and "sole receipt authority". Creating a fourth resident Agent besides Core Steward, Workbench Steward, and `pr-review` directly manufactures cross-Agent coordination overhead and a new round of dual split-brain.
   - **Reopening condition**: consider re-evaluation only if the native LoopX Goal/Loop scheduler is proven unable to carry cross-repo (`loopx` + `loopx-workflow` + `agent-lark-ui`) read-only inspection.
2. **Rejected alternative: repo-wide one-size-fits-all "mandatory code halving (-50%)" hard target**
   - **Invariant violated**: violates the `Never Cut` safety red line. `loopx-workflow` has already proven in `#223`/`#224`: among the remaining Top-15 modules, 72% are non-reducible safety cores; blindly pursuing a uniform percentage forces developers to delete safety assertions or fragment readable code.

## Appendix E: Incident and review lessons

1. **Size gates are not architecture deduplication gates**: `#11602` (`del/add=35.1%`) and `#11557` (`+991L`) both bypassed pure size gates, proving that "cross-stack dual-implementation semantic checks + per-module ratchets" must be introduced.
2. **Governance must cover all execution bypasses**: if only Core `change-quality` is guarded, the Workbench-side 12,585-line non-Goal steward stack becomes a permanent blind spot; using a very thin read-only CLI hook (warm P95 `374.76 ms`) to share the same deterministic Oracle is the lowest-cost way to patch the hole.
3. **Not running experiments on real codebases leaves hidden landmines**: before M0 real runs, the TS lexer performed perfectly on single-file toy cases (EXP-03); once placed on real 11,732L `steward-*.ts`, it exposed computed-property destructuring triggering 100% `AE004` false blocks, directly avoiding an M1 incident of hastily enabling blocking on the trunk.
4. **Guardrails themselves must have budget ceilings**: the `loopx-workflow` Wave 0 experience of holding all guardrail code within `498L <= 500L` must be inherited, preventing the anti-entropy system itself from evolving into the most unmaintainable monolith module.
