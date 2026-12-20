# RFC: LoopX Anti-Entropy Governance — General-Purpose TypeScript SDLC Capability and Unified Convergence Route (v0)

- **RFC status:** Accepted, M0 offline evidence complete and pending Maintainer review
- **Supersedes / closes:** none
- **Delivery maturity:** Proposal
- **Authors / owners:** JustinIanAI (LoopX Maintainer / Anti-Entropy Capability Owner)
- **Created:** 2026-12-20
- **Last normative revision:** 2026-12-20
- **Implementation baseline:** `loopx-project/loopx` `main @ a488961db7` (local source and offline-experiment baseline `f697d09e90`; related prerequisite PRs `#11598`, `#11620`, `#11621`, `#11636`, `#11638`)
- **Related contracts:** `docs/decisions/anti-entropy-benchmark-decisions.md`, `docs/architecture/rfcs/agent-session-execution-modes-v0.zh-CN.md`, `loopx/capabilities/anti_entropy/README.md`, `loopx/capabilities/change_quality/README.md`, `docs/reference/extensions.md`, `loopx/extensions/ts_extension_host.ts`, `loopx/control_plane/testing/cli_output_budget.py`
- **Language mirror:** [中文版](anti-entropy-governance-v0.zh-CN.md)
- **Language policy note:** Repository checks enforce bilingual pairing. `scripts/check_rfc_bilingual.py` (enforced by `loopx canary premerge` and the PR checklist) requires both the English primary and the `.zh-CN.md` mirror of an existing RFC pair to change in the same PR diff, and `examples/docs-governance-smoke.py` (`check_rfc_language_mirrors()`, run in the full public smoke sweep via `examples/run-smokes.py`) requires every new non-legacy English RFC to have a `.zh-CN.md` mirror with reciprocal filename links and "semantic mirror" / "语义镜像" text. `scripts/generate_rfc_status_index.py` additionally indexes only non-`.zh-CN.md` primary filenames and validates the `**Supersedes / closes:**` header. This RFC therefore ships `anti-entropy-governance-v0.md` and `anti-entropy-governance-v0.zh-CN.md` as a paired change in the same PR.

> Language note: this English document and its [Chinese version](./anti-entropy-governance-v0.zh-CN.md) are semantic mirrors. A difference between them is a defect.

## Document map and maintenance contract

- Sections 1–10 are the durable normative design, architectural boundaries and acceptance contract.
- Section 11 is the staged delivery milestones and entry/exit gates.
- Section 12 is the normative independent blind-test protocol and its Maintainer Decision Checklist.
- Section 13 records unresolved open decisions (among them OD-2 has converged to a clear conclusion from M0 measured data).
- Appendices A–E are the non-normative execution ledger, decision log, evidence registry (including the **M0 offline experiment measured results `EXP-01`–`EXP-04`**), rejected alternatives, and incident lessons.

## 1. Decision summary

This RFC positions anti-entropy governance as a **general-purpose TypeScript `SDLC Capability`** and defines the unified convergence route for LoopX's existing governance assets. It is not a repository-specific LOC ratchet and does not add an independent "governance agent" runtime.

1. **Positioning and unified convergence route**:
   - The target architecture is one **general-purpose governance engine + project-configurable architecture boundaries**. Existing `loopx/capabilities/anti_entropy` (deterministic retirement and diff-hygiene verification), `loopx/capabilities/change_quality` (final-diff qualification and delivery receipts), and pre-work deduplication practices (checking requirement necessity, existing owners/capabilities, and duplicate implementations before code is written) converge into one **`SDLC Capability`** contract. Projects declare their own layers, owners, forbidden dependencies, `Never Cut` surfaces, and retirement watermarks in versioned manifests; the engine stays domain- and repository-neutral.
   - **TypeScript is the recommended implementation language** for the governance engine, manifest/policy evaluation, reporting, and TS/JS source analysis. This aligns with the dual-language capability/provider runtime merged in `#11598` (`ts_module` entrypoints and the pooled Node.js TypeScript extension host `loopx/extensions/ts_extension_host.ts`, isolated from Core's `effect_runtime`). Python source facts continue to reuse the measured native-`ast` oracle through the existing typed CLI/JSON boundary until a TypeScript-owned equivalent clears the blind test.
2. **`loopx` itself is the first pilot/dogfooding project**:
   - The pilot starts in **shadow / observe-only mode** (advisory findings and telemetry only; no blocking). It may be promoted to enforced checks only after stability and accuracy are validated through the Section 12 blind-test protocol and explicit maintainer approval. Promotion is per rule and reversible.
3. **Shift-left governance and priority calibration**:
   - **Tier 2 (Layer 2) semantic architecture review rolls out first**: the `pr-review` `slow_lane` semantic architecture review dimension (cross-stack dual implementation, authority/source-of-truth boundary violations, layer-boundary breaches, non-Delete-First replacement, cross-PR module collision) is the priority rollout.
   - Governance shifts left into **requirement necessity, design review, and pre-work deduplication** — before implementation begins — instead of relying only on post-hoc diff gates.
   - **Architectural violations are primary; LOC is secondary.** Empirical evidence: merged `#11639` (`101 files`, `+9,618/-5,805`, net `+3,813`) added more net LOC than the original `#11602` candidate (`+5,624/-1,974`, net `+3,650`) yet achieved architectural convergence (removed 12 legacy Python modules, `-3,016` net Python lines under `loopx/extensions/lark`, unified the shared TypeScript package). LOC movement alone cannot certify or reject architectural convergence.
   - **Anti-gaming red line**: it is strictly forbidden to meet any governance or LOC target by deleting tests, removing security checks, or weakening permission/access constraints.
4. **TypeScript deterministic checks remain experimental / shadow**:
   - TypeScript deterministic checks (`js_reference.py` today and any TypeScript Compiler API successor) are **experimental / shadow (observe-only)** and are **not a mandatory blocking gate** for now.
   - The M0 observation on real `steward-*.ts` (`f697d09e90`: 8 files `12,585L`, whose 7 sibling files excluding `steward-main-wake.ts` counterfactually total `11,732L = 12,585 - 853`, not a commit tree total; `#11625` merge commit `57935626c7` and current post-`#11625` baseline: 7 files `11,526L`) is a **17-sample conservative blocking observation** (`0/17` pass; `17/17` conservative `AE004-INSUFFICIENT_SOURCE_EVIDENCE` block caused by computed-property destructuring syntax). It is a small offline sandbox result, not a production pre-merge interception rate and not a population false-positive estimate. The Python AST path measured a `0.0%` false-positive rate (`0/9`).
   - Any enforced deterministic gate requires the TypeScript Compiler API prerequisite, blind-test thresholds approved by maintainers, and explicit promotion; until then its output is advisory telemetry only.
5. **Boundaries kept unchanged**:
   - The `loopx/control_plane/` safety and authority core is classified as **`Never Cut`**; weakening safety assertions, permission boundaries, or receipt validation to hit LOC metrics is forbidden.
   - `change_quality` remains the sole delivery-receipt authority; `anti_entropy` does not build its own receipt store; the Governance `Loop` has no exemption privilege; no new authority is created.
   - Ordinary daily `fast_lane` PRs keep zero-model incremental review cost; the existing opt-in `anti_entropy verify` (`default_enabled: false`, outside the new shadow pilot) blocks only tasks hitting `retirement-registry.yaml` or explicitly declaring `retirement_basis`; the Workbench `reviewTask` lightweight hook rolls out in advisory mode in its first phase with `blocking: false`.
   - The governance facility itself is constrained by code-size budgets (new core guardrail code per change must stay strictly at the `<= 500 LOC` reference line, avoiding "the governance facility becoming a new entropy source").
6. **Items this RFC does not yet approve**:
   - Not approving mandatory blocking of any TypeScript deterministic check or of AE001–AE004 on ordinary PRs without retirement declarations;
   - Not approving auto-merge of cleanup PRs generated by the Governance `Loop` (all cleanup PRs must pass independent Review and Gate release);
   - Not approving the final blind-test PR sample list, promotion thresholds, or execution of the blind test — those remain on the Section 12.4 Maintainer Decision Checklist.

## 2. Problem and motivation

### 2.1 Real failure phenomena (based on real `loopx-project/loopx` PRs in 2026-12 and local source evidence)

Under high-speed concurrent iteration, LoopX repeatedly exhibited four categories of structural entropy growth, and **existing point tools failed to intercept them beforehand**:

1. **Cross-stack dual implementation and temporary-directory sprawl**: the original `#11602` candidate (before its 2026-12-20 branch rewrite) measured `+5,624/-1,974` (net `+3,650`, 34 files) and created an 8-file 3,393-line temporary directory `daemon/src/lark-foundation/` in the Workbench Daemon, forming a dual-language dual implementation with Python `loopx/extensions/lark/` (110 files 57,137 lines at baseline). Under `loopx canary premerge` this candidate still reported `architecture_bloat_detected=false`, and only manual review intervention placed a Hold. It was closed by `#11639` (`101 files`, `+9,618/-5,805`, net `+3,813`, merged `2026-12-20T10:29:39Z`), which physically removed 12 legacy Python modules and `-3,016` net Python lines under `loopx/extensions/lark` (37 files, `+785/-3,799`) and consolidated the shared implementation into `packages/loopx-lark`. After `#11639` absorbed the shared foundation, `#11602` was force-pushed and retitled on `2026-12-20T14:43:32Z`, then merged as a reduced 26-file `+411/-175` Lark CLI profile fix. Note that `#11639` added **more** net LOC than the original `#11602` candidate (`+3,813` vs `+3,650`) yet is the architecturally convergent change.
2. **Non-authoritative layer re-inventing control-plane wheels**: PR `#11557` (`+991/-86`, whole-PR net `+905`, 19 files, `del/add=8.7%`, CLOSED) continued to layer shadow Turn/Quota logic in `native_chat` (79 files 41,473 lines at baseline), likewise passing `canary premerge` directly (`ok=true`). Within that PR, the `native_chat` directory subset is 5 files `+308/-31`, i.e. actual directory net `+277`; whole-PR net additions (`+905`) and directory-scoped net additions (`+277`) are different measurements and must never be conflated. It was later absorbed by `#11638` (merged `2026-12-20T05:27:35Z`, `33 files`, `+2,299/-973`; its `native_chat` subset is 7 files `+370/-881`).
3. **Dual split-brain entry merged then reverted**: PR `#11438` (`+2,260/-327`, `del/add=14.5%`) merged without real Core closed-loop verification, then was fully reverted by `#11632` only **1 hour 44 minutes** later; the same class of entry silent-regression problem continued seesawing in `#11633` and `#11642`.
4. **Workbench-side 12,585-line TS steward bypass and legacy debt accumulation (M0 baseline)**: exact local source statistics (`f697d09e90`) show `apps/workbench/packages/daemon/src/steward-*.ts` totals 8 files and **12,585 lines** (`steward-dispatch.ts` 3,423L, `steward-supervision.ts` 3,343L, `steward-ledger.ts` 2,184L, `steward-inbox.ts` 1,442L, `steward-main-wake.ts` 853L, `steward-reply-recovery.ts` 648L, `steward-budget-guard.ts` 506L, `steward-escalation.ts` 186L), directly dispatching local Coding Agents and local review for non-Goal `supervised` tasks, **bypassing Core `loopx turn` and `change-quality` throughout**; `#11625` deletes `steward-main-wake.ts` (`-853L`), and its merge commit `57935626c7` has 7 remaining files totaling **11,526 lines**, matching the current post-`#11625` tree (7 files, **11,526 lines**; 87 live hotspot modules, including 79 `native_chat` files and `live_decision.py`). Meanwhile the top level of `docs/architecture/rfcs/` on the baseline had accumulated 126 RFC files (65 English + 61 Chinese mirrors, of which **27** are in `Proposal only` / `Design only` / `Superseded` / `Retired` unlanded or historical states), and `live_decision.py` measured on `f697d09e90` had drifted to **656L** (crossing the 650L ceiling by `+6L`, only patched post-hoc by `#11600`).

### 2.2 Why existing point mechanisms cannot solve it locally

- **`change-quality` + `anti_entropy` alone are insufficient**: `anti_entropy` (commit `ac74f90c47`) is a `default_enabled: false`, task-scoped deletion validator that only verifies "whether symbols declared to be removed are fully removed". For newly added duplicate directories without retirement declaration (original `#11602`), cross-layer logic stacking (`#11557`), missing real Core closed loop before merge (`#11438`), and Workbench steward flows bypassing Core, its interception rate is **0%**; and M0 measurements further exposed that its TS lexer, on real Workbench code, conservatively blocks 17 of 17 sampled TS symbols with `AE004` due to computed-property destructuring.
- **`pr-review` alone is also insufficient**: `pr-review`'s field of view is limited to a single PR's diff; it cannot proactively launch multi-wave physical subtraction against legacy debt nobody touches (12,585 lines of `steward-*.ts` at the M0 baseline `f697d09e90`; 11,526 lines at `#11625` merge commit `57935626c7` and at the current post-`#11625` baseline; 27 unlanded/historical RFCs, expired compatibility layers), nor automatically sediment high-frequency human/model review findings back into deterministic rules, nor check requirement necessity and duplicate implementations before code is written.
- **Point tools are not a general-purpose `SDLC Capability`**: `anti_entropy`, `change_quality`, and scattered pre-work deduplication habits live as separate repository-specific checks. There is no shared general-purpose governance engine, no project-configurable architecture-boundary manifest, and no shadow-mode pilot path that lets a project adopt governance without immediately taking blocking risk.

### Invariants

1. **Sole receipt authority**: `change_quality` is the only issuer of delivery-acceptance receipts; no governance capability may build a parallel receipt store.
2. **Orthogonal deterministic and semantic responsibilities**: synchronous blocking paths (`change_quality`, `canary premerge`, `reviewTask` hook) must be 100% deterministic, zero-LLM-inference, reproducible; semantic deduplication and architecture adjudication occur only in `pr-review slow_lane` and the asynchronous Governance `Loop`.
3. **Zero-new-species principle**: no independent governance Agent runtime is added; incremental governance reuses `pr-review`, legacy governance reuses native LoopX Goal/Loop, and the unified engine is a capability rather than a new authority.
4. **Safety core does not trade lines (Never Cut)**: no LOC ratchet or slim-down target may come at the cost of deleting/weakening permission boundaries, receipt validation, anti-forgery guards, or isolation tests.
5. **Governance facility self-constraint**: new deterministic guardrail code must be subject to the same maintainability and size budgets, avoiding entropy governance producing entropy.
6. **Architecture primary, LOC secondary; never game metrics**: architectural violation status takes precedence over LOC movement; deleting tests, removing security checks, or weakening permission/access constraints to satisfy any governance or LOC target is strictly forbidden.
7. **Shadow before enforcement with independent blind validation**: the unified engine and all deterministic checks start in shadow/observe-only mode on `loopx`; promotion to blocking requires independent blind-test evidence and explicit maintainer approval.
8. **General-purpose engine, project-configurable boundaries**: the engine and rule schema stay repository-neutral; architecture layers, owners, forbidden dependencies, and retirement boundaries are project configuration, and configuration never grants authority.

## 3. Scope and non-goals

### In scope

- The unified **`SDLC Capability`** architecture: a general-purpose governance engine (TypeScript recommended, reusing the `#11598` TypeScript capability/provider runtime) plus project-configurable architecture boundaries, converging `loopx/capabilities/anti_entropy`, `loopx/capabilities/change_quality`, and pre-work deduplication practices.
- Shift-left governance contracts for requirement necessity, design review, and pre-work deduplication (before implementation begins).
- Prioritized Tier 2 (`pr-review slow_lane`) semantic architecture review, including the 4 anti-entropy review checklist items on top of `#11621`'s risk lanes and `P1 bloat veto`.
- The `loopx` first-pilot shadow/observe-only mode: deterministic checks (including TS analysis) emit advisory telemetry only; the TypeScript Compiler API upgrade is a prerequisite for any future TS enforcement; the Workbench `steward-supervision.ts` `reviewTask` read-only hook is advisory; the `calli.sock` RPC method set boundary is frozen.
- The `change_quality` / `canary premerge` deterministic integration contract, the secondary per-module LOC ratchet, the retired-path anti-regression guard (reusing the measured native Python `ast` oracle), the `retirement-registry.yaml` Schema, the Governance `Loop` (`anti-entropy-governance` Goal) operating contract, and the Section 12 independent blind-test protocol.

### Non-goals

- Not rewriting or replacing the Core `control_plane/` Turn/Quota/Authority kernel.
- Not directly deleting the Workbench non-Goal steward stack in this RFC (only locking its current 11,526L watermark [M0 baseline `f697d09e90` 12,585L; `#11625` merge commit `57935626c7` and current post-`#11625` baseline 11,526L], closing the `reviewTask` acceptance bypass, and establishing a subsequent wave retirement mechanism).
- Not modifying external GitHub Actions infrastructure or forcing an auto-merge bot.
- Not making TypeScript deterministic checks a mandatory blocking gate in this RFC, and not selecting the final blind-test PR sample list or executing the blind test in this RFC.

## 4. Current-system contract

On baseline `main @ a488961db7` (local measurement baseline `f697d09e90`), existing assets that are not yet connected into a closed loop include:

| Existing component | Authoritative owner path | Current capability | Gap |
| :--- | :--- | :--- | :--- |
| Anti-Entropy capability | `loopx/capabilities/anti_entropy/{oracles,js_reference,turn_context}.py`, `loopx/capabilities/anti_entropy/README.md` | AE001–AE004 deterministic AST/lexical verification, `loopx anti-entropy inspect/verify` | `default_enabled: false`; Python false-positive 0%; `js_reference.py` conservatively blocks 17/17 sampled TS symbols (`AE004`) on real Workbench code; no shared engine or project boundaries |
| Change Quality capability | `loopx/capabilities/change_quality/`, `loopx/control_plane/capabilities/change_quality_validation.ts` | Final-diff qualification contract and `prepare/record/verify` delivery receipts (`default_enabled: false`) | Sole receipt authority today, but not converged with `anti_entropy` or pre-work deduplication; no general-purpose governance engine |
| TypeScript capability/provider runtime | `loopx/extensions/ts_extension_host.ts`, `loopx/extensions/manifest.py` (`#11598` merged) | `ts_module` providers, TypeScript hook factories and presentation validators on a pooled Node.js worker isolated from Core `effect_runtime`; transitive import-tree identity | Runtime contract only; no TypeScript SDLC governance engine or architecture-boundary policy yet |
| Premerge Canary | `loopx/canary/premerge.py` (`#11620` merged) | TS/Py compile checks, diff size statistics, `additions>1500 && del/add<0.15` bloat warning | Does not measure per-module watermarks or project architecture boundaries; original `#11602` candidate and `#11557` both passed |
| PR Review risk lane | `loopx/control_plane/capabilities/pr_review_approval_closeout.ts`, `loopx/capabilities/pr_review_queue/review_contract.py` (`#11621` merged) | `fast_lane`/`slow_lane` classification, cross-PR collision detection, `P1 bloat veto`, Steward bloat freeze | Semantic architecture review is not yet the prioritized rollout; not connected to shift-left stages; lacks a periodic feedback loop to deterministic rules |
| CLI output and single-file budget | `loopx/control_plane/testing/cli_output_budget.py`, `tests/control_plane/test_live_decision_contract.py` | 10 primary surfaces + 19 variant budgets, `live_decision.py <= 650L` | Narrow coverage (scattered unit tests), zero Workbench TS coverage; on `f697d09e90` `live_decision.py` had drifted to 656L |
| Workbench TS steward | `apps/workbench/packages/daemon/src/steward-*.ts` (7 files 11,526L at current post-`#11625` baseline; M0 baseline 8 files 12,585L) | Local `steward_tasks`, 30s supervision, `reviewTask`, `calli.sock` RPC | Non-Goal path completely bypasses Core `change-quality` and `anti_entropy` |

## 5. Proposed architecture

### 5.1 Positioning: a general-purpose TypeScript `SDLC Capability` and unified convergence route

- **One capability, one engine, project-configurable boundaries.** The target is a general-purpose `SDLC Capability` that turns repository governance from scattered point checks into a reusable software-development-lifecycle control: shift-left requirement/design/pre-work checks, architecture-boundary evaluation, retirement evidence, and risk-tiered PR review share one engine and one typed finding contract.
- **Convergence map for existing assets**:
  - `loopx/capabilities/anti_entropy`: supplies the deterministic retirement/Delete-First verification oracle and evidence for `retirement-registry.yaml` entries, consuming the manifest schemas owned by the unified `SDLC Capability`; it emits evidence without holding receipts.
  - `loopx/capabilities/change_quality`: remains the sole final-diff qualification and delivery-receipt authority; the unified engine calls the same typed contract and never parallels receipts.
  - Pre-work deduplication practices: become explicit shift-left checks (requirement necessity, owner/capability reuse, cross-stack and duplicate-implementation search) at requirement, design-review, and pre-work stages.
- **TypeScript recommendation**: implement the governance engine, manifest/policy evaluation, reporting, and TypeScript/JavaScript source analysis in **TypeScript**, reusing the `#11598` runtime (`ts_module` entrypoints, `loopx/extensions/ts_extension_host.ts`, pooled Node.js worker isolated from Core `effect_runtime`) and the TypeScript Compiler API for TS/JS parsing. Python symbol facts continue to reuse the measured native-`ast` oracle (`loopx/capabilities/anti_entropy/oracles.py`, `0.0%` false positives on `0/9`) through the existing typed CLI/JSON contract until a TypeScript-owned equivalent clears the blind test. The capability contract remains runtime-neutral; TypeScript is the recommended implementation, not a new authority.
- **`loopx` as first pilot/dogfooding project**: start in **shadow / observe-only mode** — findings are advisory, telemetry is collected, and nothing blocks merge. Progressive promotion to enforced checks happens only per rule, after stability and accuracy validation through Section 12 and explicit maintainer approval; rollback is a single manifest/configuration switch.

```mermaid
flowchart LR
    subgraph L2["Tier 2 / Layer 2 (priority rollout): semantic architecture review and shift-left"]
        SL["Shift-left: requirement necessity -> design review -> pre-work deduplication"]
        PRR["pr-review slow_lane semantic architecture review (cross-stack dual implementation / authority boundary / layer breach / Delete-First / collision freeze)"]
    end

    subgraph L1["Tier 1 (experimental / shadow, observe-only): deterministic foundation"]
        CQ["change_quality + canary premerge deterministic checks (AE001-004 / per-module ratchet / retired-path anti-regression / shortcut expiry)"]
        WBH["Workbench reviewTask lightweight hook (read-only anti-entropy inspect + calli.sock lock table, advisory)"]
        AE["SDLC Capability engine in TypeScript (shadow: TS Compiler API + project-configurable architecture boundaries)"]
    end

    subgraph L3["Tier 3: legacy offense and rule evolution (native Governance Loop)"]
        GL["Governance Loop (standard LoopX Goal: weekly checkup / retirement-ledger dispatch / high-frequency P1 rule sedimenting)"]
    end

    Req["Requirement / Design"] --> SL
    SL --> PRR
    Diff["Core Turn / Workbench Task / GitHub PR"] --> CQ
    Diff --> WBH
    WBH -. "shares the same deterministic Oracle" .-> CQ
    AE -. "shadow telemetry (advisory only)" .-> CQ
    PRR --> Main["main trunk"]
    CQ --> Main
    Main -. "read-only watermark & telemetry scan" .-> GL
    PRR -. "high-frequency P1 semantic patterns" .-> GL
    GL -- "Delete-First cleanup PR with retirement_basis" --> CQ
    GL -- "new deterministic rule PR (starts in shadow)" --> CQ
```

### 5.2 Shift-left governance and priority calibration

- **Priority 1 — Tier 2 (Layer 2) semantic architecture review first.** The first governance rollout is the `pr-review slow_lane` semantic architecture review dimension: cross-stack dual implementation, authority/source-of-truth boundary violations, layer-boundary breaches declared by the project configuration, non-Delete-First replacement, and cross-PR module collision freeze. It runs on the existing risk lanes and `P1 bloat veto` from `#11621`; architectural violations are judged there before any LOC-oriented signal.
- **Shift-left stages (before implementation begins)**:
  1. **Requirement necessity**: every substantial change states why it is needed, which existing owner/capability is reused, and what is retired or replaced; missing necessity/retirement statements surface as advisory findings.
  2. **Design review**: proposed designs are checked against the project-configurable `architecture-boundaries.yaml` (layers, owners, forbidden dependencies, `Never Cut` surfaces) and against single-authority ownership of state and receipts.
  3. **Pre-work deduplication**: before coding, search existing capabilities, owners, and implementations for duplicates; declare cross-stack/package duplication risks and a Delete-First plan (`retirement_basis`) when replacement is intended.
  4. **Implementation and PR**: Tier 2 semantic review runs on the PR; Tier 1 deterministic checks stay experimental/shadow (advisory) until promotion.
  5. **Legacy retirement**: the Governance `Loop` periodically scans and dispatches Delete-First cleanup PRs by wave.
- **Architecture primary, LOC secondary.** LOC is a secondary regression signal, never the primary acceptance oracle. Empirical evidence: merged `#11639` (`101 files`, `+9,618/-5,805`, net `+3,813`) added more net LOC than the original `#11602` candidate (`+5,624/-1,974`, net `+3,650`), yet `#11639` is the architecturally convergent change (12 legacy Python modules removed, `-3,016` net Python lines under `loopx/extensions/lark`, shared TypeScript package unified), while the original `#11602` candidate was the dual-stack sprawl. A governance system that ranked by LOC alone would have misjudged both.
- **Anti-gaming red line.** Meeting any governance or LOC target by deleting tests, removing security checks, or weakening permission/access constraints is strictly forbidden. Any cleanup or PR that reduces tests, security assertions, or permission/access checks while citing a LOC/governance goal is rejected under `Never Cut` review.
- **Deterministic TypeScript checks are experimental / shadow.** They are **not** a mandatory blocking gate. The `17/17` conservative `AE004` block on real `steward-*.ts` is a 17-symbol offline sandbox observation and is reported as such — not as a production pre-merge interception rate.

### 5.3 Ownership and authority

- **Single adjudication authority division**:
  - Sole authority for delivery receipts and deterministic blocking: `Core change_quality` + `loopx canary premerge`.
  - Sole authority for PR semantic blocking: `loopx pr-review` (`slow_lane` dedicated dimensions), rolling out as the priority Tier 2 layer.
  - Sole authority for legacy retirement scheduling and watermark inspection: the native `anti-entropy-governance` Goal (reads/writes `retirement-registry.yaml` and `module-ratchet-baseline.json`, does not modify any business receipt).
  - The unified **`SDLC Capability`** owns the general-purpose governance engine, the schemas for all three proposed manifests (`architecture-boundaries.yaml`, `retirement-registry.yaml`, `module-ratchet-baseline.json`), and the typed finding contract; it emits evidence and proposals only and holds no receipt or approval authority.
- **Project-configurable boundaries are declarations, not authority grants**: `architecture-boundaries.yaml` tells the engine what a project considers a violation; it cannot grant permissions, waive user gates, or weaken `Never Cut`.
- **Forbidden alternate authorities**: no new independent "governance daemon" or second approval/receipt database; no Workbench rewriting `anti_entropy` Oracle in TS; no shadow-mode finding may block a merge before explicit promotion.

### 5.4 State model and schema

This RFC proposes three new declarative manifests — all three paths are currently absent from the repository, and this RFC ships none of them; their implementation belongs to M1–M2. All are Git-version-controlled JSON/YAML subject to Schema validation and monotonic-decrease-only constraints where applicable. Schema ownership for all three sits with the unified `SDLC Capability` (Section 5.3):

1. **`docs/governance/architecture-boundaries.yaml`** (proposed; project-configurable architecture boundaries):
   - `schema_version`: `"loopx_architecture_boundaries_v0"`
   - `project`, `layers[]` (`id`, `owner`, `paths[]`, `may_depend_on[]`, `never_cut`, `primary_rule`), `forbidden_dependencies[]`, `cross_stack_pairs[]`, `hotspots[]`.
   - **Semantic constraints**: boundary changes require design review and are themselves reviewed in `slow_lane`; a layer with `never_cut: true` can never be retired, slimmed, or weakened by a ratchet or cleanup goal; each project configures its own boundaries and the generic engine ships no project-specific path set.
2. **`docs/governance/retirement-registry.yaml`** (proposed; retirement debt ledger):
   - `schema_version`: `"loopx_retirement_registry_v0"`
   - `entries[]`: each entry has `id`, `owner`, `status` (`active_debt | retiring | retired`), `remove_by` (ISO date or milestone), `target_paths[]`, `target_symbols[]`, `allow_compat_seam` (bool), `replacement_owner`, `rationale`.
   - **Semantic constraints**:
     - When any PR touches the `target_paths` of an `active_debt`/`retiring` entry, `change_quality prepare` automatically injects the corresponding `anti_entropy_basis`;
     - Once an entry becomes `retired`, its `target_paths` and `target_symbols` automatically enter the L0 **retired-path anti-regression blacklist**; during the shadow/observe-only rollout, reintroduction is reported as an advisory `RETIRED_PATH_REINTRODUCED` shadow finding (`blocking: false`), and Fail-Closed blocking applies only after this rule is explicitly promoted post-blind-test with maintainer approval.
3. **`docs/governance/module-ratchet-baseline.json`** (proposed; secondary per-module LOC watermark baseline):
   - Drawing on `loopx-workflow` `slimming-baseline.json`, the proposed first batch locks **87** live high-entropy hotspot modules at exact line-count watermarks and `never_cut: true/false` annotations: the 7 current `apps/workbench/packages/daemon/src/steward-*.ts` files (**11,526L** at the current post-`#11625` baseline), `loopx/capabilities/native_chat/` 79 files, and `loopx/control_plane/quota/live_decision.py` (650L red line). The M0 baseline at `f697d09e90` counted **88** modules because `steward-*.ts` then had 8 files / 12,585L; `#11625` deleted `steward-main-wake.ts` (`-853L`), and its merge commit `57935626c7` has 7 remaining files totaling 11,526L (matching the current post-`#11625` tree). During the shadow/observe-only rollout the ratchet emits advisory findings only (`blocking: false`), and it blocks only after explicit per-rule promotion (secondary signal).
   - When a module's line count decreases, the cleanup PR lowers the baseline in sync; if a legitimate new requirement must break the baseline, the reason must be explicitly declared in PR metadata and automatically escalates to `slow_lane` review. The ratchet must never override an architecture-primary judgement.

### 5.5 Command or event lifecycle

1. **Shift-left path (requirement, design, pre-work)**:
   - Requirement and design intake run requirement-necessity, design-review, and pre-work deduplication checks against the project's `architecture-boundaries.yaml` and existing capability/owner catalog; findings are advisory evidence attached before implementation begins, and a missing retirement plan escalates to `slow_lane` when code is later proposed.
2. **Core path (Managed Turn / PR Premerge, deterministic checks in shadow/experimental)**:
   - `change_quality prepare` reads `retirement-registry.yaml` and the Todo `retirement_basis` → on hit runs `loopx anti-entropy verify --workspace <bound> --format json` → writes the `AntiEntropyReceipt` summary into the delivery evidence packet → `canary premerge` evaluates `module-ratchet-baseline.json` (measured P95 `4.79 ms`) and `// shortcut:` expiry labels in shadow/observe-only mode, emitting advisory findings with `blocking: false`. TypeScript analysis results are also shadow/observe-only and do not block.
3. **Workbench bypass patch (`steward-supervision.ts` `reviewTask`)**:
   - When a non-Goal `supervised` task enters `reviewTask` and its changes hit `retirement-registry.yaml` or the task description contains refactoring/cleanup intent, it read-only executes `loopx anti-entropy inspect --workspace <worktree> --format json` (measured warm start P50 `353.40 ms` / P95 `374.76 ms`, timeout ceiling `<= 5s`, failures do not damage local SQLite state and record structured events into `steward_supervision_events`).
   - Phase 1 outputs advisory evidence only. Any future blocking or automatic rework requires the TypeScript Compiler API upgrade, blind-test evidence, and explicit maintainer promotion; nothing auto-promotes from the pilot.
4. **Tier 2 semantic lane (`pr-review slow_lane`, priority rollout)**:
   - Reusing `#11621` `classifyPrReviewRiskLane`, when a PR triggers `slow_lane` (`> 10` files, `> 500` net additions, crosses Core/Workbench directories, or hits an Open PR collision), forcibly attaches 4 anti-entropy review checklist items: cross-stack duplication check, single authority source check, Delete-First check, temporary-directory TTL check. Findings are architecture-primary.
5. **Native Governance `Loop` periodic events**:
   - Wakes weekly on a timer (read-only inspection Turn): compares repository-wide watermarks, `retirement-registry.yaml` due entries, the zombie degree of unlanded/historical RFCs (27 of 65 English primaries at baseline), and `pr-review` high-frequency `[P1]` labels over the past 7 days;
   - Produces a read-only checkup report, and creates up to N controlled cleanup Todos/PR drafts for due entries (self-review, self-approval, self-merge strictly forbidden).
6. **Blind-test event**:
   - After the Maintainer Decision Checklist (Section 12.4) is resolved, a separately authorized blind-test run executes the reproducible shadow script on the approved sample; it is never started implicitly by this RFC.

### 5.6 Provider or extension contract

- `anti_entropy` remains language- and runtime-neutral: Python source uses native `ast` (measured 0% false positives); TS/JS source must upgrade `js_reference.py` to a TypeScript Compiler API parser (reusing the `#11598` TypeScript extension worker pool) before TS analysis can be trusted — and even then it stays shadow/observe-only until promoted.
- The unified `SDLC Capability` is recommended in TypeScript and delivered through the existing extension/capability lifecycle (`install`, `doctor`, `enable`, `disable`, `upgrade`, `rollback`), using `ts_module` entrypoints or the pooled TypeScript host; it must not create a second control-plane authority.
- Workbench consumes `loopx anti-entropy inspect` through the CLI JSON contract, creating no direct cross-language code coupling.

## 6. Alternatives and design choices

| Alternative | Advantages | Defects and reasons not adopted |
| :--- | :--- | :--- |
| **Only enhance `change-quality` + `anti_entropy` (Tier 1)** | Smallest change surface, 100% deterministic | Offline rule replay on the 4 sampled entropy-increasing PRs recorded **0/4** hits; 0 coverage of the Workbench steward bypass (M0 baseline 12,585L; current 7 files 11,526L); does not converge into a general-purpose engine or project-configurable boundaries |
| **Add an independent "bypass governance Agent" runtime** | Strong semantic capability, global inspection possible | Introduces a new scheduler, new state surface, and new authority boundary; violates the "zero-new-species" invariant and makes the governance facility itself a new entropy source |
| **Only rely on `pr-review` dedicated lane (Tier 2)** | Zero new species; covers per-PR semantic architecture review | Cannot proactively launch multi-wave subtraction against legacy dead code / unlanded historical RFCs, and lacks a rule-sedimentation loop; does not cover requirement/design/pre-work stages |
| **Python-only implementation of the unified engine** | Reuses the measured native `ast` path and existing capability packages | Splits from the TypeScript control-plane/capability direction, cannot use the TypeScript Compiler API or `#11598` typed worker pool directly, and leaves two governance implementations; does not match the dual-language capability route |
| **Make TypeScript deterministic checks a mandatory blocking gate now** | Maximal short-term pressure | Overfits a 17-sample conservative offline observation; `js_reference.py` blocked `17/17` sampled TS symbols, so enforcing it would produce broad false blocks; violates shadow-before-enforcement |
| **This RFC's approach: general-purpose TypeScript `SDLC Capability` (shadow pilot on `loopx` first) + Tier 2 semantic review first + shift-left + native Governance `Loop` (Tier 3)** | Zero new species; architecture-primary with LOC secondary; incremental defense and legacy retirement are orthogonally decoupled; project-configurable boundaries; fully dogfooded | Requires the TypeScript Compiler API prerequisite and independent blind validation before any promotion; M1–M3 remain gated |

## 7. Safety, privacy, and compatibility

- **Default-off, shadow-first compatibility**: all new deterministic checks (including TypeScript analysis) run in shadow/observe-only mode and never block; `module-ratchet-baseline.json` in its proposed first batch covers only the declared 87 live hotspot modules (M0 baseline: 88) and does not lock down new-feature directories across the repo; the Workbench `reviewTask` hook rolls out in advisory mode by default behind a config switch, ensuring degradation without blocking.
- **Anti-gaming red line**: deleting tests, removing security checks, or weakening permission/access constraints to satisfy governance or LOC targets is strictly forbidden; `Never Cut` modules and boundaries are enforced by review and configuration hashes.
- **Permission and self-review isolation**: the Governance `Loop` is strictly constrained by existing `write-scope` and independent `pr-review` review; it is forbidden to Approve or Merge its own PRs; project-configurable boundaries never grant authority.
- **Public/private data boundary**: `architecture-boundaries.yaml`, `retirement-registry.yaml`, `module-ratchet-baseline.json`, and all empirical data tables record only public repository paths, PR numbers, and statistics; local paths, credentials, private repository content, or private session content are strictly forbidden (every change must pass `loopx check`). Blind-test raw logs stay out of the repository and only public-safe aggregates/reports are retained.
- **Split-brain prevention and version compatibility**: if an older Core connected by Workbench does not support the `anti-entropy inspect` subcommand, the lightweight hook records `anti_entropy_unavailable` telemetry and fails open (EXP-04 verified zero uncaught-exception degradation with a missing binary), without affecting the ordinary development flow.

## 8. Migration and rollback

- **Preflight check**: M0 offline experiments (`EXP-01`–`EXP-04`) are complete; shadow-mode adoption does not require the TypeScript Compiler API, while any trust in TS deterministic analysis requires first fixing the `js_reference.py` computed-property-destructuring block (upgrading to the TypeScript Compiler API).
- **Staged cutover**:
  - **M0 (evidence and manifest accounting, complete)**: offline replay of the 5 sampled PR groups, hotspot baselines, and legacy ledger.
  - **M1 (priority rollout — shift-left + Tier 2 semantic architecture review)**: shift-left requirement/design/pre-work deduplication and the `pr-review slow_lane` semantic architecture review dimension roll out first, with project-configurable `architecture-boundaries.yaml`.
  - **M2 (unified TypeScript `SDLC Capability` + `loopx` shadow pilot)**: converge `anti_entropy`, `change_quality`, and pre-work checks into the TypeScript engine; `loopx` is the first pilot in shadow/observe-only mode; upgrade TS analysis to the TypeScript Compiler API; `reviewTask` hook advisory; deterministic checks remain experimental/shadow; the Section 12 script produces only a non-final pilot shadow baseline over the `loopx` pilot working set (advisory, `blocking: false`; no promotion).
  - **M3 (independent blind test, promotion review, Governance `Loop` trial)**: resolve the Section 12.4 Maintainer Decision Checklist with the maintainer; run the Section 12 blind test on the maintainer-approved sample to produce the final blind-test baseline/report; only rules whose thresholds are approved by maintainers may be promoted, per rule; launch the Governance `Loop` weekly trial run.
- **One-click rollback**: all deterministic gates are mounted through manifest configuration and a single-point switch; if a rule triggers an unexpected false positive, marking `disabled` in the corresponding manifest or reverting the single configuration PR enables second-level rollback, with no destructive database migration. Shadow-mode findings are advisory at all times before promotion.

## 9. Validation and acceptance

### 9.1 Three-tier comparative empirical matrix across 5 groups of real historical PRs (GitHub facts + M0 offline measurements filled in)

The table below merges 5 verified real PR groups on `loopx-project/loopx` with local `f697d09e90` offline replay measurement data, fully comparing the effects of the three governance architecture tiers. All Tier 1/Tier 2/Tier 3 hit columns are **small-sample offline rule replays**, not production pre-merge interception rates.

| Group | Real PR sample (GitHub measured baseline) | Tier 1: `change-quality` + `anti_entropy` only | Tier 2: Tier 1 + `pr-review` dedicated + L0 ratchet + WB lightweight hook | Tier 3: Tier 2 + native Governance `Loop` | M0 offline sandbox measured data (`f697d09e90`) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **A. Lark dual implementation** | Original `#11602` candidate (`+5,624/-1,974`, net `+3,650`, 34 files, pre-rewrite, 8-file 3,393L `lark-foundation/`) vs merged `#11639` (`101 files`, `+9,618/-5,805`, net `+3,813`, removes 12 old Python modules and `-3,016` net Python lines under `loopx/extensions/lark`) | **MISS**: `canary premerge` measured `bloat=false` on the original `#11602` candidate | **HIT**: `slow_lane` semantic architecture review + cross-stack dual-implementation P1 + collision freeze | **HIT + closure**: tracks `#11639` retirement and sediments the ban on new parallel Lark runners into deterministic rules (shadow) | Python AST verified 4 old modules 8 symbols: `verdict=passed`, `8/8` certified retired, **0 false positives**, elapsed **`26.82 ms`**. Note: `#11639` net `+3,813` > original `#11602` net `+3,650` yet is the convergent change — architecture primary, LOC secondary |
| **B. Turn/Quota shadow logic** | `#11557` (`+991/-86`, whole-PR net `+905`, 19 files, `del/add=8.7%`, CLOSED; `native_chat` directory subset 5 files `+308/-31` = directory net `+277`) vs `#11638` (merged, `33 files`, `+2,299/-973`, `del/add=42.3%`; `native_chat` subset 7 files `+370/-881`) | **MISS**: `canary premerge` measured `ok=true` | **HIT**: `slow_lane` boundary-violation P1; the secondary directory-scoped ratchet flags `native_chat` actual net `+277L` (not the whole-PR `+905L`) | **HIT + anti-regression**: writes shadow symbols deleted by `#11638` into the retirement blacklist | Python AST verified `antigravity_activity.py` clean retirement: `verdict=passed`, **0 false positives**, elapsed **`5.05 ms`**; scope note: whole-PR net `+905L` vs `native_chat` directory net `+277L` are distinct measurements |
| **C. Dual split-brain merged then reverted** | `#11438` (`+2,260/-327`, `del/add=14.5%`) → fully reverted by `#11632` **104 minutes later**; similar `#11633` vs `#11642` (`+2,128/-993`) | **MISS**: no retirement declaration, `anti_entropy` zero triggers | **HIT**: `slow_lane` + `del/add<15%` + real Core closed-loop P1; offline replay estimates avoiding **2,260L** rework (estimate, not observed production saving) | **HIT + escort**: locks `managedLaunch` against regression and checks downgrade logs weekly | Sandbox case incl. `steward-reply-recovery.ts`: 5 of the 17 TS symbol samples, all conservatively blocked by `AE004` (`5/5`); elapsed `17.64 ms`; TS checks remain experimental/shadow |
| **D. Legacy retirement and WB bypass** | `#11625` (`+1,375/-4,601`, net `-3,226L`, deletes `steward-main-wake.ts` `-853L`); remaining 7 `steward-*.ts` (`11,526L` at `#11625` merge commit `57935626c7`; **11,526L** at current post-`#11625` baseline) still bypass Core | **PARTIAL**: validates only when `basis.json` is hand-written; **0% coverage** of the remaining 7-file 11,526L bypass | **HIT (lock watermark + patch bypass)**: secondary ratchet sets the `<=11,526L` watermark as an advisory shadow finding (`blocking: false`) until promoted + `reviewTask` lightweight hook patches the hole; does not proactively clean legacy debt | **HIT + proactive debt repayment**: weekly scans of TS/Py steward overlap and legacy RFCs, proactively dispatches subtraction PRs | M0 baseline at `f697d09e90`: scanning 7 sibling files (counterfactual `11,732L = 12,585 - 853`, not a commit tree total) elapsed `352.84–411.13 ms`; remaining 12 of the 17 TS symbol samples conservatively blocked by `AE004` (`12/12`, incl. `steward-inbox.ts`); CLI `inspect` lightweight hook warm P50 **`353.40 ms`** / P95 **`374.76 ms`**; baseline unlanded/historical RFCs **27** (41.5% of 65 English primary RFCs); M0 baseline 88 hotspot modules vs current post-`#11625` 87 live modules |
| **E. Budget overrun and validation efficiency** | `#11600` (`live_decision.py` 656L broke 650L, fixed post-hoc to 648L); `#11578` (`-42.2%`) / `#11579` (`-52.7%`) SQLite speedups | **MISS**: on `f697d09e90` measured drift to 656L unblocked | **HIT (after promotion)**: during shadow/observe-only rollout the L0 per-module ratchet reports the 651L premerge run as an advisory `RATCHET_EXCEEDED` shadow finding (`blocking: false`); it blocks at that premerge run only after explicit per-rule promotion post-blind-test (secondary signal) | **HIT + efficiency governance**: periodically inspects modules approaching red lines and slow test suites | M0 88-module baseline (`f697d09e90`; current post-`#11625` baseline 87 live modules) L0 ratchet full-scan P50 **`4.69 ms`** / P95 **`4.79 ms`**, found **1 over-limit module** on site: `live_decision.py` (**`656L > 650L`, `+6L`**) |
| **Aggregate quantitative summary** | **5 sampled real PR groups (4 with offline pre-emptive rule-replay hits + 1 legacy/bypass)** | Offline rule-replay hits on the 4 sampled bad PRs: **0/4** | Offline rule-replay hits: **4/4** (small-sample offline replay, not a production pre-merge interception rate) | Offline rule-replay hits: **4/4** (same boundary); new species: **0** | Python AST false-positive rate **`0.0%` (0/9)**; TS hand-written lexer **17-sample conservative blocking observation** (`0/17` pass, `17/17` conservative `AE004` blocks; experimental/shadow, not a production rate); deterministic gates combined P95 **`379.55 ms`** (`4.79 + 374.76 ms`); 3-Arm TS single-file net reduction **`-853L`**; LOC secondary evidence: `#11639` net `+3,813` > original `#11602` net `+3,650` |

### 9.2 Normative acceptance table (hard thresholds for merge and promotion)

| Claim | Test or evidence | Required result | M0 measured status / boundary |
| :--- | :--- | :--- | :--- |
| 5 sampled historical PR groups offline replay evidence complete | Run offline replay script to collect `EXP-01`–`EXP-04` measured data | All metrics filled with real numbers for M0 completeness; any blocking promotion additionally requires an independently measured false-positive rate below the maintainer-approved ceiling | **M0 evidence complete; TS promotion blocked (documented as M2 input)**: Python `0.0%` passes; TS `js_reference.py` recorded a 17-sample conservative blocking observation (`17/17` `AE004` on computed-property destructuring); TS deterministic checks remain **experimental/shadow, not a mandatory blocking gate**; the TypeScript Compiler API upgrade is a prerequisite for M2 and for any future TS promotion, which additionally requires the M3 blind test and explicit maintainer approval |
| Independent blind test passes for the proposed rule | Section 12 reproducible shadow script + blind adjudication on the maintainer-approved sample | False-positive rate, false-negative rate, extra token overhead, review latency, and actual rework avoided all measured against a pinned baseline; thresholds approved by maintainers before any blocking promotion | **Not yet executed (M3)**: final sample list, labeling panel, thresholds, and execution authorization are pending the Section 12.4 Maintainer Decision Checklist; M2 produces only a non-final pilot shadow baseline (never promotion evidence) |
| Deterministic gate latency controlled | `l0-ratchet` + `loopx anti-entropy inspect` CLI end-to-end timing | Incremental check P95 elapsed `<= 3,000 ms` | **PASS**: L0 ratchet P95 `4.79 ms` + CLI warm P95 `374.76 ms` = **`379.55 ms`** (cold start `1,962.05 ms`, all `< 3,000 ms`) |
| Guardrail itself does not bloat | Count M1/M2 new core guardrail production code lines | New core guardrails `<= 500 LOC` | Pending implementation acceptance (excluding declarative JSON/YAML manifests and unit tests) |
| Workbench bypass patch safe degradation | `steward-supervision.test.ts` injects Core unavailable/timeout scenarios | `reviewTask` does not crash, does not block local SQLite, correctly records `anti_entropy_unavailable` | **M0 subprocess degradation verified** (missing binary zero-exception fail-open); full TS unit tests pending M2 acceptance |
| Governance `Loop` zero self-approval authority | `pr-review` anti-self-review tests + `write-scope` boundary-violation negative cases | Any boundary-violating write or self-approval attempt 100% Fail-Closed rejected | Pending M3 implementation acceptance |
| Architecture primary, LOC secondary; anti-gaming red line | Review checklist + negative tests: a change citing governance/LOC goals may not delete tests, remove security checks, or weaken permission/access constraints; architecture violations outrank LOC signals | 100% rejected or escalated; no `Never Cut` surface traded for LOC | Normative invariant; enforced by review and manifest `never_cut` flags; no runtime implementation yet |

## 10. Operational contract

- **Observability**: all deterministic findings (advisory shadow findings before promotion; blocking findings only after explicit per-rule promotion) and advisory findings output unified structured JSON reason codes (`AE001`–`AE004`, `RATCHET_EXCEEDED`, `RETIRED_PATH_REINTRODUCED`, `SHORTCUT_EXPIRED`, `DUAL_STACK_OVERLAP`, `BOUNDARY_VIOLATION`); shadow-mode findings are explicitly marked `shadow` and carry `blocking: false`, with telemetry sufficient for the Section 12 metrics.
- **Capacity and budget**: the Governance `Loop` by default wakes at most once per week and generates at most 3 pending-review cleanup PRs per cycle, preventing flooding that consumes maintainer attention.
- **Human override escape valve (post-promotion enforced mode only)**: during the shadow/observe-only rollout the ratchet emits only advisory findings (`blocking: false`), so no override is needed. After a rule is explicitly promoted to enforced blocking, urgent live-mitigation PRs may temporarily exempt that enforced ratchet via explicit `Review-Escalation: maintainer` + `// shortcut: target=<RFC/Issue> remove-by=<YYYY-MM-DD>`, and exemptions are automatically registered into `retirement-registry.yaml` for repayment tracking.
- **Promotion and rollback record**: every rule promoted from shadow to enforced checks records its blind-test report hash, maintainer approval, and observation window; rollback disables the rule at the manifest switch.

## 11. Normative delivery plan

| Milestone | Shipped behavior | Entry gate | Exit evidence | Rollback |
| :--- | :--- | :--- | :--- | :--- |
| **M0 (evidence and accounting)** | Complete offline replay of the 5 sampled real PR groups (`EXP-01`–`EXP-04`), quantitatively exposing the `js_reference.py` TS conservative-block root cause; establish the M0 88-module hotspot watermark baseline (`f697d09e90`: 8 `steward-*.ts` files 12,585L; current post-`#11625` baseline: 7 files 11,526L, 87 live modules) and the 27 unlanded/historical RFC legacy ledger; correct the `#11557` scope split (`+905` whole PR vs `+277` `native_chat`) and the `#11639`/`#11602` records | Review of this RFC draft and experiment methodology | **Completed** for its evidence scope (see 9.1 and Appendix C.2 measured data); the exposed TS conservative-block observation is an M2 input, not an incomplete M0 account | Pure data and documentation, direct revert |
| **M1 (shift-left + Tier 2 semantic architecture review first)** | Shift-left requirement necessity, design review, and pre-work deduplication contract; `pr-review slow_lane` semantic architecture review dimension (4 anti-entropy checklist items) prioritized first; `docs/governance/architecture-boundaries.yaml` project-configurable boundary schema | This RFC review and authorization for M1 scope | Semantic architecture review runs on `loopx` flow with advisory findings and captures telemetry; architecture-boundary manifest readback | Disable review rule or revert manifest/config |
| **M2 (TypeScript `SDLC Capability` unification + `loopx` shadow pilot)** | Converge `loopx/capabilities/anti_entropy`, `loopx/capabilities/change_quality`, and pre-work deduplication practices into the unified TypeScript `SDLC Capability` engine (reusing `#11598` runtime and the TypeScript Compiler API); `loopx` itself is the first pilot in **shadow/observe-only mode** (all deterministic findings advisory with `blocking: false`); `change-quality` links the retirement manifest; `canary premerge` connects the secondary 87-module ratchet (M0 baseline: 88) and retired-path anti-regression as advisory shadow findings; `steward-supervision.ts` `reviewTask` connects `anti-entropy inspect` (advisory) and freezes the `calli.sock` RPC whitelist | M1 stable and M0 evidence complete (M0 has no open evidence items; its exposed TS conservative-block blocker is addressed by the M2 TypeScript Compiler API upgrade) | Shadow telemetry recorded on `loopx`; `js_reference.py` upgraded to TypeScript Compiler API; non-final pilot shadow baseline produced by the Section 12 reproducible script over the `loopx` pilot working set (advisory only, `blocking: false`; not the M3 blind-test baseline and grants no promotion) | Set manifest switch to disable shadow checks/hook |
| **M3 (independent blind test, promotion review, native Governance `Loop` trial)** | Resolve the Section 12.4 Maintainer Decision Checklist with the maintainer; execute the Section 12 blind test in shadow mode on the maintainer-approved sample to produce the final blind-test baseline/report; promote individual rules from shadow to enforced checks only where blind-test thresholds are approved by maintainers; launch the `anti-entropy-governance` standard Goal; weekly legacy checkup reports, automatic draft Delete-First PRs for due items, bi-weekly sedimenting 1–2 high-frequency `pr-review` rules into deterministic gates (starting shadow) | M2 shadow pilot telemetry and non-final pilot shadow baseline exist; Section 12.4 Maintainer Decision Checklist resolved (approved sample, independent adjudication panel, thresholds, execution authorization) | Blind-test report decisions recorded (final baseline traceable to the approved sample and pinned config hashes); effective cleanup PRs produced for 2 consecutive cycles; 0 false hits on `Never Cut` modules; no rule blocks without explicit per-rule promotion | Pause the Goal's periodic scheduling or demote the rule back to shadow |

## 12. Independent Blind-Test Protocol

### 12.1 Purpose and independence boundary

- The blind test is an independent, read-only evaluation of whether the governance engine, the TypeScript deterministic checks, and the Tier 2 semantic review actually catch architectural violations without overclaiming. It is a promotion prerequisite, not a production gate.
- **Independence**: implementers/authors of the engine must not label ground truth, must not know which PRs form the hidden holdout, and must not tune boundaries to the sample. Labels and adjudication live outside the engine repository/configuration.
- **Shadow-only execution**: the blind test runs the engine in shadow/observe-only mode; it never blocks a merge, never mutates the repository or GitHub, and produces public-safe aggregates only.
- **This RFC defines the protocol only.** It does **not** choose the final PR sample list and does **not** execute the blind test; those remain decisions for the maintainer per Section 12.4.

### 12.2 Quantitative metrics

| Metric | Definition | Measurement | Direction / boundary |
| :--- | :--- | :--- | :--- |
| **False positive rate (误报率)** | Confirmed false-positive findings ÷ all adjudicated flagged findings (`TP + FP`); also report PR-level confirmed-FP PRs ÷ all flagged PRs as secondary | Blind adjudication of engine findings against ground truth; per rule and aggregate | Lower is better; any blocking promotion requires a maintainer-approved ceiling (candidate default: `< 5%` on the approved sample; failure keeps the rule in shadow) |
| **False negative rate (漏报率)** | Known ground-truth violations missed by the engine ÷ all ground-truth violations in the blind holdout | Holdout ground-truth labels adjudicated by the blind panel; report per rule and aggregate | Lower is better; reported as `not measured` when ground truth is unavailable, never as `0` |
| **Extra token overhead (额外 Token)** | Governance-induced tokens per PR: tokens with governance/context enabled minus matched baseline tokens for the same task/PR and model; include tool/context tokens; median, P95, and total | Matched comparison on the approved sample; if a stage invokes no model, report `0 / not applicable` for that stage explicitly | Lower is better; must be reported even when `0` |
| **Review latency (评审耗时)** | Added time per PR: deterministic engine runtime plus additional human/model review wait; report engine compute and human wait separately; median and P95 in ms/s | Recorded timestamps from the reproducible shadow run and review events | Lower is better; engine compute and human review must not be merged into one number |
| **Actual rework avoided (实际避免返工)** | Measured avoided rework over the observation window: reverted/reopened/rework PRs or rework lines prevented because a finding was accepted before merge; absolute counts and PR/line figures | Trace each accepted finding to a concrete change or avoided revert/rework; if none observed, report `0` | Higher is better; never extrapolate hypothetical savings |

### 12.3 Reproducible script and baseline output requirements

- **Script**: a pinned, version-controlled script (proposed path `scripts/anti-entropy-blind-test.py`, confirmed during M2; must be committed and runnable from a clean checkout). It accepts `--sample-file`, `--config` (paths and hashes for `architecture-boundaries.yaml`, `retirement-registry.yaml`, `module-ratchet-baseline.json`), `--mode shadow`, `--output-dir`, and an engine version/commit.
- **Reproducibility**: deterministic read-only execution (no repository or GitHub writes); stable ordering and normalized JSON so reruns produce identical findings; missing workspace/binary or timeout per PR is recorded as an error or `not measured`, never silently dropped; per-PR isolation so one failing PR does not abort the sample.
- **Sample manifest**: the approved sample file lists repository, PR number, pinned base SHA, pinned head SHA, merge SHA, and an optional held-out label file kept separate from the engine configuration. PR metadata records **whole-PR and per-directory diff statistics separately** (for example `#11557` whole-PR net `+905` vs `native_chat` directory net `+277`), never conflated.
- **Baseline output**: `report.json` + `report.md` containing the sample manifest hash, config/boundary manifest hashes, engine version, per-PR diff stats (whole-PR and scoped), per-finding rule code, severity, file/line evidence, blind adjudication label (filled by the blind panel), metric aggregates (median/P95), and raw runtime. During M2 the reproducible script produces only a **non-final pilot shadow baseline** over the `loopx` pilot working set (advisory telemetry; never promotion evidence). The **final blind-test baseline/report** is produced only in M3 over the maintainer-approved sample after the Section 12.4 Maintainer Decision Checklist is resolved, and is recorded as a dated ledger entry under `docs/architecture/rfcs/ledger/anti-entropy-governance/` (this RFC keeps only the pointer; no dated heading precedes the appendices). Raw logs stay outside the repository; only public-safe aggregates are retained.

### 12.4 Maintainer Decision Checklist

This RFC does **not** unilaterally select the final PR sample list, does **not** set final promotion thresholds, and has **not** executed the blind test. The maintainer decides each item below at the M2 → M3 gate (none is required for M2's non-final pilot shadow baseline) and separately authorizes any execution:

- [ ] Final PR sample list and holdout split (source repositories, count, time window, inclusion/exclusion rules).
- [ ] Ground-truth labeling owner, blind adjudication panel, conflict-of-interest separation, and tie-breaking procedure.
- [ ] Promotion thresholds for each metric (false positive rate, false negative rate, extra token overhead, review latency, actual rework avoided), per rule/category, and the observation window; whether any TypeScript deterministic check may ever become blocking.
- [ ] Shadow-pilot duration on `loopx` before a promotion review, telemetry retention, and privacy/public-safe review.
- [ ] Authorized executor/owner, budget, and timing for the M3 blind-test run, and the public-safe final report location.
- [ ] Whether the unified `SDLC Capability` identifier, package placement, and ownership in `loopx/capabilities/` are approved (this RFC proposes convergence only; it does not ship a capability id).

**Candidate sampling dimensions (recommendation for discussion only, not a final list):**

1. **Architecture-violation positives**: cross-stack dual implementations, shadow logic in non-authoritative layers, layer-boundary/authority breaches, legacy bypasses.
2. **LOC-increasing but architecturally convergent changes** (`#11639`-type absorption/consolidation) to verify architecture-primary / LOC-secondary judgement and avoid false positives on legitimate net-LOC growth.
3. **Reverted / rolled-back PRs** (`#11438`/`#11632` class) as real rework-avoidance and false-negative checks.
4. **Legacy cleanup PRs** (`#11625` class) and Workbench steward bypass paths.
5. **Budget-overrun / boundary-adjacent PRs** (`#11600` class) as secondary ratchet controls.
6. **Project/config variation**: at least one non-`loopx`/synthetic repository with different architecture boundaries to test that the engine is general-purpose and boundaries are project-configurable.
7. **Size and surface mix**: small/medium/large diffs across `loopx/control_plane/`, `apps/workbench/`, `packages/`, plus docs-only and tests-only negative cases to catch false positives.
8. **Hard negatives**: clean, legitimate refactors that touch boundaries without violations and compliant `Never Cut`-adjacent changes.
9. **Time window and leakage control**: PR window selected around the RFC date; holdout not disclosed to implementers; avoid tuning on the sample.
10. **Label quality**: verifiable ground truth per sampled PR (merged/reverted state, whole-PR and scoped directory diff stats, reviewer notes, public-safe provenance).

## 13. Open decisions

1. **OD-1: Trigger threshold for switching the Workbench `reviewTask` lightweight hook from advisory to blocking**
   - **Owner**: Workbench Maintainer + Anti-Entropy Owner
   - **Options**: (A) block only tasks hitting `retirement-registry.yaml`; (B) block all tasks with refactoring-intent labels; (C) stay advisory permanently during the pilot.
   - **Recommendation**: remain advisory throughout the pilot (C), and evaluate (A) only after the Section 12 blind test and explicit maintainer promotion.
2. **OD-2 (converged by M0 evidence): Whether the `js_reference.py` hand-written lexer parser needs to be upgraded to the native TypeScript Compiler API**
   - **Owner**: Anti-Entropy Owner
   - **M0 measured evidence**: on real `steward-*.ts` (`f697d09e90`: 8 files 12,585L, whose 7 sibling files excluding `steward-main-wake.ts` counterfactually total 11,732L = `12,585 - 853`, not a commit tree total; current: 7 files 11,526L), computed-property destructuring in `steward-inbox.ts` and `steward-reply-recovery.ts` produced a 17-sample conservative blocking observation (`0/17` pass; `17/17` conservative `AE004` blocks), far above the `>= 5%` reference threshold. Because this is a 17-sample sandbox observation, it does not establish a population false-positive rate.
   - **Recommended conclusion**: **explicitly adopt option (B)** — in M2, reuse the TS extension worker pool merged in `#11598` to connect the native TypeScript Compiler API, as a prerequisite for any trusted TS analysis; TS deterministic checks stay experimental/shadow until independently validated.
3. **OD-3: Whether to set a hard ceiling on the number of active RFCs in `docs/architecture/rfcs/` (drawing on `loopx-workflow` Active ≤ 12)**
   - **Owner**: Core Maintainers
   - **Baseline measured evidence**: on `f697d09e90`, 65 English primary RFCs (126 English/Chinese files), of which **27** are `Proposal only` (20), `Design/Evaluation/Deferred` (4), `Superseded` (2), or `Retired` (1).
   - **Recommendation**: start with (A) (only mandate `Supersedes / closes` for new RFCs and have the Governance `Loop` remind weekly on archival), and evaluate whether to set a hard ceiling after the 27 legacy ones are digested.
4. **OD-4: Unified TypeScript `SDLC Capability` convergence route and ownership**
   - **Owner**: Core Maintainers + Anti-Entropy Owner
   - **Options**: (A) converge `anti_entropy`, `change_quality`, and pre-work deduplication into one general-purpose TypeScript `SDLC Capability` as this RFC proposes (with `loopx` as first shadow pilot); (B) keep separate capability packages with a shared TypeScript engine library only; (C) keep a Python-only engine.
   - **Recommendation**: (A) — one engine, project-configurable architecture boundaries, `loopx` first shadow pilot; exact capability id, package placement, and ownership are confirmed via the Section 12.4 checklist.
5. **OD-5: Independent blind-test PR sample list and promotion thresholds**
   - **Owner**: Core Maintainers
   - **Options**: governed exclusively by the Section 12.4 Maintainer Decision Checklist; this RFC deliberately leaves the final list and thresholds undecided.
   - **Recommendation**: after M2 pilot shadow telemetry and its non-final pilot baseline exist, the maintainer selects the final sample and thresholds at the M2 → M3 gate using the Section 12.4 candidate dimensions and separately authorizes execution of the M3 blind test.

## Appendix A: Execution ledger (non-normative)

- **2026-12-20 (M0 offline evidence slice)**: on `loopx-project/loopx @ f697d09e90`, ran `EXP-01`–`EXP-04` read-only, verifying Python AST 0% false positives (`0/9`), M0 88-module ratchet 4.79 ms hitting `live_decision.py` 656L overrun, `loopx anti-entropy inspect` CLI warm P95 374.76 ms, and observing the `js_reference.py` computed-property-destructuring `AE004` conservative block on 17 sampled TS symbols (`0/17` pass; `17/17` blocks). Also recorded the `#11557` scope split (whole-PR net `+905` vs `native_chat` directory net `+277`), the merged `#11639` figures (`101 files, +9,618/-5,805`), the rewrite of `#11602` (final merged `26 files, +411/-175`), and the `#11598` TypeScript capability/provider runtime. After formal merge, continue recording under `docs/architecture/rfcs/ledger/anti-entropy-governance/` according to M1–M3.

## Appendix B: Decision log

| Date | Decision | Owner / approval | Alternatives | Normative sections changed |
| :--- | :--- | :--- | :--- | :--- |
| 2026-12-20 | Reject "new bypass governance Agent"; establish the zero-new-species architecture of "deterministic gate + `pr-review` dedicated + native Governance `Loop`" | Pending Maintainer review approval | `change-quality` only; independent bypass governance Agent | Sections 1, 5, 6 |
| 2026-12-20 | Based on M0 measurements (`17/17` TS conservative `AE004` observation on 17 samples), list TS Compiler API upgrade as an M2 prerequisite (converging OD-2) | Pending Maintainer review approval | Keep hand-written lexer `js_reference.py` | Sections 1, 3, 5, 11, 13 |
| 2026-12-20 | Elevate positioning to a general-purpose TypeScript `SDLC Capability` unified convergence route; `loopx` is the first pilot in shadow/observe-only mode; converge `anti_entropy`, `change_quality`, and pre-work deduplication | Pending Maintainer review approval | Point tools only; Python-only engine; new independent governance runtime | Sections 1, 3, 5, 6, 8, 11, 13 |
| 2026-12-20 | Shift-left into requirement necessity, design review, and pre-work deduplication; prioritize Tier 2 (Layer 2) semantic architecture review; architecture violations primary, LOC secondary; add anti-gaming red line | Pending Maintainer review approval | LOC-first governance; post-hoc diff-only gates | Sections 1, 2, 5, 7, 9, 11 |
| 2026-12-20 | Downgrade TypeScript deterministic checks to experimental/shadow (observe-only); fix `#11557` whole-PR (`+905`) vs `native_chat` directory (`+277`) scope; correct merged `#11639` and rewritten `#11602` facts; add the Section 12 independent blind-test protocol with Maintainer Decision Checklist | Pending Maintainer review approval | Treat TS checks as a blocking gate; conflate whole-PR and directory LOC | Sections 1, 2, 4, 6, 8, 9, 10, 11, 12, 13, Appendix C |

## Appendix C: Evidence registry

### C.1 Verified baseline evidence (GitHub metadata + local source evidence)

| Evidence id | Claim | Baseline / environment | Artifact or command | Result | Privacy / validity boundary |
| :--- | :--- | :--- | :--- | :--- | :--- |
| E1 | Original `#11602` candidate (pre-rewrite) created 3,393L `lark-foundation/` yet reported `canary premerge` `bloat=false`; the branch was rewritten and merged at reduced scope after `#11639` absorbed the shared foundation | `loopx-project/loopx` PR `#11602` | GitHub PR body, timeline events, and M0 capture | **verified with scope note**: original candidate measured `34 files, +5,624/-1,974` (net `+3,650`) in M0; force-pushed and retitled `2026-12-20T14:43:32Z`; merged `2026-12-20T14:51:15Z` as `26 files, +411/-175` | Public PR metadata; the pre-rewrite head is no longer in PR refs, so the original figures are documented as the M0 pre-rewrite capture |
| E2 | `#11639` consolidated the shared Lark implementation, removed 12 legacy Python modules, and deleted `-3,016` net Python lines under `loopx/extensions/lark` | `loopx-project/loopx` PR `#11639` (merged `2026-12-20T10:29:39Z`) | GitHub PR metadata and `git diff` on merge commit `e64dbd3366` | **verified**: `101 files, +9,618/-5,805` (net `+3,813`); `loopx/extensions/lark` 37 files `+785/-3,799` (`-3,016` net Python lines); 12 Python modules removed; shared `packages/loopx-lark` created | Public repository PR metadata |
| E3 | `#11557` layered shadow logic and passed `canary premerge`; whole-PR net `+905` vs `native_chat` directory net `+277`; `#11638` merged later | `loopx-project/loopx` PR `#11557` / `#11638` | GitHub PR metadata and file-level scope calculation | **verified**: `#11557` CLOSED, `19 files, +991/-86` (whole-PR net `+905`); `native_chat` subset 5 files `+308/-31` (directory net `+277`); `#11638` merged `2026-12-20T05:27:35Z`, `33 files, +2,299/-973`, `native_chat` subset 7 files `+370/-881` | Public repository PR metadata |
| E4 | `#11438` fully reverted by `#11632` 104 minutes after merge | `loopx-project/loopx` PR `#11438` / `#11632` | GitHub PR `#11438` (`mergedAt 12:50:02Z`) & `#11632` (`mergedAt 14:34:50Z`) | **verified** (`+2,260/-327`, 23 files → reverted) | Public repository PR metadata |
| E5 | Workbench TS steward M0 baseline totals 8 files 12,585L bypassing Core; `#11625` deletes `steward-main-wake.ts` `-853L`, and its merge commit `57935626c7` has 7 remaining files totaling 11,526L, matching the current post-`#11625` baseline (7 files 11,526L; 87 live hotspot modules: 7 steward + 79 `native_chat` + `live_decision.py`) | `f697d09e90` + PR `#11625` + current tree | Local line-count statistics `steward-*.ts` + GitHub PR metadata | **verified** (M0 baseline `f697d09e90`: 8 files `12,585L` [7 sibling files excluding `steward-main-wake.ts` counterfactually total `11,732L = 12,585 - 853`, not a commit tree total]; `#11625` merge commit `57935626c7` after deleting `steward-main-wake.ts` `-853L`: 7 files `11,526L`; current post-`#11625` tree: 7 files `11,526L`, 87 live modules; `#11625` `16 files, +1,375/-4,601`) | Statistics of source structure and public PRs only |
| E6 | `loopx-workflow` 5-layer full-lifecycle constraint measured net reduction of `-21.0%` with guardrail `498L <= 500L` | `JustinIanAI/loopx-workflow` PR `#207`, `#212`, `#216`, `#217`, `#223`, `#224` | GitHub PR metadata & validation matrices | **verified** (`32,457L → 25,643L`, honestly stopped at the mid-stage Gate) | Public repository historical evidence |
| E7 | Dual-language TypeScript capability/provider runtime merged | `loopx-project/loopx` PR `#11598` (merged `2026-12-19T16:16:00Z`) | `loopx/extensions/ts_extension_host.ts`, `loopx/extensions/manifest.py`, `docs/reference/extensions.md`; GitHub PR metadata | **verified**: `ts_module` entrypoints, TypeScript hook factories/presentation validators on a pooled Node.js worker isolated from Core `effect_runtime`; `15 files, +1,445/-65` | Public repository source and PR metadata |

### C.2 M0 offline replay experiment measured results (run read-only in sandbox on 2026-12-20 at `f697d09e90`)

| Evidence id | Experiment goal | Execution baseline and sample | Measured result | Acceptance verdict |
| :--- | :--- | :--- | :--- | :--- |
| **EXP-01** | Measure detection and false-positive rate of `anti-entropy verify` on real Python + TS retirement sandboxes | `f697d09e90` read-only temporary sandbox: Case A (`extensions/lark/` 4 files 8 symbols), Case B (`native_chat/antigravity_activity.py` 1 symbol), Case C (`steward-escalation.ts` 5 symbols), Case D (`steward-main-wake.ts` 12 symbols scanned across 7 sibling files, counterfactual `11,732L = 12,585 - 853`, not a commit tree total) | **Python AST**: `9/9` pass, **`0.0%` false positives** (Case A `26.82 ms`, Case B `5.05 ms`); **TS `js_reference.py`**: 17-symbol sandbox observation — `0/17` pass, **`17/17` conservative `AE004` block** (Case C `17.64 ms` stuck at `steward-reply-recovery.ts`, Case D `352.84–411.13 ms` stuck at `steward-inbox.ts`, both due to unparseable computed-property destructuring); this is not a production pre-merge interception rate | **Python PASS / TS exposes M2 prerequisite** (directly converges OD-2 to adopt TS Compiler API; TS stays experimental/shadow) |
| **EXP-02** | Measure L0 per-module ratchet + three-tier rules interception rate and elapsed time on 4 sampled bad PRs | M0 88 hotspot module baseline at `f697d09e90` (8 `steward-*.ts` + 79 `native_chat/*.py` + `live_decision.py` 650L red line; current post-`#11625` baseline: 87 live modules), 20 full-scan repeats + 4 PR offline rule replays | M0 88-module scan **P50 `4.69 ms` / P95 `4.79 ms`**; found 1 real over-limit file on site: `live_decision.py` **`656L > 650L` (`+6L`)**; 4 sampled PR offline rule-replay hits: **Tier 1 `0/4` vs Tier 2 `4/4` vs Tier 3 `4/4`** (small-sample offline replay, not a production pre-merge interception rate) | **PASS** (latency far below `3,000 ms`, accurately reproduces `#11600` drift; ratchet remains secondary and shadow) |
| **EXP-03** | Measure official `compare_arms.py` + real TS `steward-main-wake.ts` three-arm sandbox comparison | `python3 examples/anti_entropy/compare_arms.py` + `steward-main-wake.ts` (853L) single-file three-arm comparison | Official script `rc=0`, elapsed **`273.18 ms`**, three-arm results `['rejected', 'rejected', 'passed']`; real TS three arms: Arm 1 keeps old file (`rejected`, `+2L`, `AE001+AE004`, `27.79 ms`), Arm 2 zombie stub + comments (`rejected`, `-848L`, `AE001+AE002+AE003`, `7.83 ms`), Arm 3 clean `/dev/null` deletion (`passed`, **`-853L`**, `0` findings, `8.16 ms`) | **PASS** (proves three-arm semantics are precise without computed-property destructuring) |
| **EXP-04** | Measure Workbench `reviewTask` subprocess invocation of `loopx anti-entropy inspect` latency, degradation, and RFC legacy scan | `loopx.entrypoint:main anti-entropy inspect --format json` (8 runs, workspace 12,585L `steward-*.ts`) + missing-binary degradation + full `docs/architecture/rfcs/` scan | CLI subprocess cold start **`1,962.05 ms`**, warm start **P50 `353.40 ms` / P95 `374.76 ms`** (`rc=0`, `verdict=passed`); missing-binary zero-exception fail-open verified; baseline RFC legacy totals **126** files (65 EN / 61 ZH), `STATUS.md` 62 Accepted / 2 Superseded / 1 Retired, `README.md` 20 Proposal only + 4 Design/Deferred, totaling **27** unlanded or historical RFCs | **PASS** (warm P95 far below the `1,500 ms` target, degradation safe) |

## Appendix D: Rejected or superseded alternatives

1. **Rejected alternative: independent "bypass dedicated governance Agent" runtime**
   - **Invariant violated**: violates the "zero-new-species principle" and "sole receipt authority". Creating a fourth resident Agent besides Core Steward, Workbench Steward, and `pr-review` directly manufactures cross-Agent coordination overhead and a new round of dual split-brain.
   - **Reopening condition**: consider re-evaluation only if the native LoopX Goal/Loop scheduler is proven unable to carry cross-repo (`loopx` + `loopx-workflow` + `agent-lark-ui`) read-only inspection.
2. **Rejected alternative: repo-wide one-size-fits-all "mandatory code halving (-50%)" hard target**
   - **Invariant violated**: violates the `Never Cut` safety red line. `loopx-workflow` has already proven in `#223`/`#224`: among the remaining Top-15 modules, 72% are non-reducible safety cores; blindly pursuing a uniform percentage forces developers to delete safety assertions or fragment readable code.
3. **Rejected alternative: make TypeScript deterministic checks a mandatory blocking gate now**
   - **Invariant violated**: violates shadow-before-enforcement and architecture-primary/LOC-secondary calibration; a 17-sample offline observation is insufficient evidence for blocking, and `js_reference.py` conservatively blocked `17/17` sampled TS symbols.
   - **Reopening condition**: only after the TypeScript Compiler API upgrade, the Section 12 independent blind test, and explicit maintainer promotion.

## Appendix E: Incident and review lessons

1. **Size gates are not architecture deduplication gates**: the original `#11602` candidate (`del/add=35.1%`) and `#11557` (whole-PR net `+905`, `native_chat` directory net `+277`) both bypassed pure size gates, proving that "semantic architecture review + project-configurable boundaries + per-module ratchets" must be introduced; measurement scope must also distinguish whole-PR from directory-level numbers.
2. **Architecture primary, LOC secondary**: `#11639` added more net LOC (`+3,813`) than the original `#11602` candidate (`+3,650`) yet achieved convergence through consolidation and deletion; LOC-only gates would have misjudged both.
3. **Governance must cover all execution bypasses**: if only Core `change-quality` is guarded, the Workbench-side 12,585-line M0-baseline non-Goal steward stack (11,526L at the current post-`#11625` baseline) becomes a permanent blind spot; using a very thin read-only CLI hook (warm P95 `374.76 ms`) to share the same deterministic Oracle is the lowest-cost way to patch the hole.
4. **Not running experiments on real codebases leaves hidden landmines**: before M0 real runs, the TS lexer performed perfectly on single-file toy cases (EXP-03); once placed on real `steward-*.ts` (M0 `f697d09e90` 7 sibling files counterfactually totaling `11,732L = 12,585 - 853`, not a commit tree total), it exposed computed-property destructuring triggering `17/17` conservative `AE004` blocks, directly avoiding an incident of hastily enabling TS blocking on the trunk.
5. **Small-sample observations are not rates**: a 17-sample sandbox conservative block is evidence for a prerequisite fix, not a production false-positive or interception rate; promotion requires the Section 12 blind-test protocol.
6. **Guardrails themselves must have budget ceilings**: the `loopx-workflow` Wave 0 experience of holding all guardrail code within `498L <= 500L` must be inherited, preventing the anti-entropy system itself from evolving into the most unmaintainable monolith module; and governance targets must never be met by cutting tests, security checks, or permission/access constraints.
