# Current Release Commander Evaluation (`current`)

- **Active Stable Baseline (`current.json`, uniform `rubric_v1`)**: `v2.4.0` @ `a6ffb3be6e` (`2026-11-22T01:31:12+08:00`) — **`a`-Scale `52.3 / 100`** (`Δ +3.4` vs `v2.3.0`), **`b`-Scale (`2.x` 31-line `v1`) `60.1 / 100`** (`Δb +4.1` vs `v2.3.0`; archived `rubric_v0`: `54.6 / 63.8`).
- **Latest Published Patch Release (`v2.4.5` exact commit `d5e3479fa6d6`)**: `v2.4.1..v2.4.5` (`257` PRs / `628` commits after `v2.4.4`, 9/9 exact-commit qualification, back-merged to `main` via `#12261`, explicit non-claim on external paired benchmark uplift). As a patch release, `v2.4.5` formally inherits `history/v2.4.0.json` (`52.3 / 60.1`).
- **Audited `v2.4.5` Tag Calibration (`d5e3479fa6d6`, `2026-12-24`, uniform `rubric_v1`, 100% git-ancestry verified)**:
  - **Uniform `rubric_v1` (`41` battlelines / `31` `2.x_core` lines, all four anti-bloat caps + verifiable `paired_evidence` rule enforced)**: **`a`-Scale `55.5 / 100`** (**`+3.2` vs `v2.4.0`**, **`+1.8` vs `2026-12-03` rolling `53.7`**), **`b`-Scale `63.8 / 100`** (**`+3.7` vs `v2.4.0`**, **`+2.0` vs `2026-12-03` rolling `61.8`**).
  - **Audit corrections applied (`57.4 / 66.2` un-audited draft -> `55.5 / 63.8`)**:
    1. Removed all non-tag citations (`17` OPEN PRs, `4` post-tag-only `main` PRs `#12095/#12110/#12247/#12261`, `1` Lark inbox Issue `#12131`, and misattributed PRs such as `#12214` Hono bump / `#11991` / `#12240`) and replaced them strictly with git-ancestry-verified commits inside `v2.4.0..v2.4.5` (`#9503`, `#9947`, `#10659`, `#12239` for `2.5`; `#11023`, `#11678`, `#12119` for `2.3`; `#9487`, `#10374`, `#11007`, `#11122` for `1.4`; `#9527`, `#11082`, `#12226` for `4.5`, etc.).
    2. Enforced verifiable structured `paired_evidence` for any `C > 15`: all 10 prior `C > 15` claims (`1.1`, `1.2`, `3.2`, `4.1`, `5.1`, `5.3`, `5.4`, `6.1`, `8.2`, `8.3`) lacked reproducible paired public baseline-vs-treatment studies and are honestly capped at `C <= 15` (`7` battlelines lowered on `C` vs legacy `v2.4.0` snapshot).
    3. Withdrew ungrounded bumps on `7.2` (`51 -> 46`, explicit non-claim) and `7.3` (`30 -> 28`, zero sequential inference PRs landed), and recorded a real regression on `5.4` (`67 -> 66`, `-1` vs `v2.4.0`) due to the Windows desktop Rust test compile regression on exact `v2.4.5` (`d5e3479fa6d6`). Across all 41 battlelines vs `v2.4.0`: **`31` increased, `9` unchanged (`1.1, 1.6, 2.6, 3.5, 4.1, 4.6, 5.1, 7.2, 7.3`), `1` decreased (`5.4`)**.
- **Post-Tag `origin/main` Delta (`d5e3479fa6d6..4c5cdac92637`)**: Landed `#12095` (monitor UTC clock), `#12110` (lazy route files), `#12247` (`82k` `run_context_retention` RPC slimming `92.6 MB -> 5.2 MB`), `#12261` (`release/v2.4.5` back-merge), `#12276` (fixes the `v2.4.5` Windows desktop Rust `services_tests.rs` regression & non-macOS warning), and `#12282` (`release_evaluation_gate.py` non-finite/overflow/0.1-drift/battleline-domain integrity). None of these lift the remaining `v2.5` anti-bloat caps (`36` twins, `464` legacy `deprecated/dashboard` files, unmeasured complete control-plane tax, no paired external benchmark uplift).

## Domain Breakdown (Uniform `rubric_v1`: `v2.3.0` -> `v2.4.0` -> `2026-12-03` -> Audited `v2.4.5` -> `v2.5.0` Admission Floor -> `v3.0` Target)

| Domain | Weight (`v1`) | `v2.3.0` (`a`) | `v2.4.0` (`a` / `b`) | `2026-12-03` (`a`) | **Audited `v2.4.5` (`a` / `b`)** | `v2.4.5 - v2.4.0` (`a` / `b`) | `v2.5` Core Floor (`b`) | Gap to `v2.5` Floor (`b`) | `v3.0` Target (`a`) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **D1** Typed State Kernel, Authority Stores & Formal Recovery | 16% | 50.3 | 52.5 / 61.5 | 54.0 | **55.0 / 64.2** | `+2.5 / +2.7` | `>= 65.0` | `-0.8` | 76.0 |
| **D2** Prefix-Preserving Context, Compaction & Stride Control | 16% | 46.3 | 49.7 / 54.6 | 51.8 | **54.2 / 60.0** | `+4.5 / +5.4` | `>= 65.0` | `-5.0` | 75.0 |
| **D3** Non-Scalar Yardstick Calibration, Out-of-Tree Verifier & Domain RSI | 15% | 45.0 | 49.4 / 64.3 | 50.2 | **52.6 / 69.0** | `+3.2 / +4.7` | `>= 65.0` | `+4.0` (met) | 74.0 |
| **D4** Multi-Agent Collaboration, Steward Handoff & Fleet Scale | 14% | 46.2 | 49.8 / 60.0 | 51.5 | **53.2 / 64.2** | `+3.4 / +4.2` | `>= 65.0` | `-0.8` | 75.0 |
| **D5** Runtime/Model/Sandbox Neutrality & L1-L4 Adoption Connectors | 10% | 55.7 | 59.2 / 67.0 | 59.8 | **60.6 / 68.5** | `+1.4 / +1.5` | `>= 65.0` | `+3.5` (met) | 79.0 |
| **D6** Omnichannel Human-Agent Workbench (Desktop, Web, Lark) | 12% | 53.3 | 57.5 / 57.5 | 58.3 | **63.2 / 63.2** | `+5.7 / +5.7` | `>= 65.0` | `-1.8` | 78.0 |
| **D7** Long-Horizon Public Benchmarks, Causal Uplift & Statistical Inference | 10% | 43.2 | 46.0 / 55.0 | 48.3 | **46.7 / 56.0** | `+0.7 / +1.0` | `>= 60.0` | `-4.0` | 76.0 |
| **D8** Open-Source Governance, Protected Domain Packs & Commercial Ecosystem | 7% | 56.0 | 59.0 / 62.0 | 60.8 | **62.0 / 65.7** | `+3.0 / +3.7` | — | — | 78.0 |
| **Total `a`-Scale / `b`-Scale** | **100%** | **48.9 / 56.0** | **52.3 / 60.1** | **53.7 / 61.8** | **`55.5` / `63.8`** | **`+3.2` / `+3.7`** | **`59.0 / 68.0`** (target `60.0 / 70.0`) | **`-3.5` / `-4.2`** | **76.1 / 79.6** |

## Observed Engineering Benchmarks & Executable Gap to `v2.5.0`

| Metric / Guardrail | Observed (`2026-12-24`) | `v2.5.0` Admission Floor | `v2.5.0` Target | Status / Remaining Engineering Work |
|---|---:|---:|---:|---|
| Dual-scale maturity (`a` / `b`) | `55.5 / 63.8` | `59.0 / 68.0` | `60.0 / 70.0` | **`-3.5 / -4.2` to floor** (`D2 -5.0`, `D7 -4.0`, `D6 -1.8`, `D1 -0.8`, `D4 -0.8`) |
| PR CI (`Python Tests`, recent 20 attempt-1 runs) | P50 `12.6m`, **P90 `41.3m`** | **P90 `<= 12m`** | **P90 `< 8m`** | Over admission floor; needs impact-tier trimming & slow-test slimming |
| Nightly CI (`Full Public Smokes`, attempt-1) | Schedule P90 `45.9m`, Dispatch **P90 `64.6m`** | **P90 `<= 50m`** | **P90 `< 40m`** | Dispatch over floor; schedule above `<40m` target |
| Exact `.py/.ts` control-plane twins | **`36`** | **`<= 20`** (zero duplicate authority) | **`0`** | Delete >=16 remaining control-plane twin pairs |
| Module-metric debt exceptions (`module_metric_baseline.json`) | **`51`** files | Justified + remediation linked | Ratcheting down | Audit and track remediation per ceiling entry |
| `deprecated/dashboard` unretired legacy files | **`464`** files | Migrated to independent Workbench packaged smoke | `0` files | Migrate `smoke:personal-workspace-packaged` to Workbench first, then delete |
| Complete control-plane tax (`<5%` claim) | **Unmeasured end-to-end** | Measured complete cost before claiming `<5%` | `<5%` verified | Do not claim `<5%` until end-to-end wall/token/control overhead is measured |
| Paired external public benchmark uplift (`7.2`) | **Explicit non-claim** (`46`) | Paired verifiable evidence (`D7 core >= 60`) | Reproducible `Delta J > 0` | Small-scale paired runs first under quiescent `tau_B` & Stop-Hook isolation |

## `v2.5.0+` Mandatory Gate & Non-Offsettable Guardrails

Effective from `v2.5.0`, `loopx canary release-qualification` enforces the evaluation gate fail-closed for all Major/Minor candidates (`--evaluations-dir` and `--prior-stable-version` required; `--diagnostic-only` never certifies formal Major/Minor release readiness):

1. **Verifiable Paired Evidence (`C > 15`)**: Boolean `paired_public_evidence: true` alone fails closed on `rolling_main_context` and `v2.5.0+` candidates unless accompanied by a structured `paired_evidence` record (`baseline_ref != treatment_ref`, `metric`, `delta_summary`, non-placeholder `artifact_ref`, plus `quiescent_tau_b`, `stop_hook_isolated`, and `benchmark_ids` for `7.2`).
2. **Automatic `rolling_main_context` Validation**: `validate_evaluation_ledger_tree` and `validate_evaluation_document` automatically validate `rolling_main_context.rubric_v1_calibration` (all 41 battlelines, arithmetic closure, caps, commit SHAs, and public-safe `evidence_refs`).
3. **Score Admission Floor + Non-Offsettable Safety/Journey Guardrails**: Score floors (`59.0 / 68.0`, `D1–D6 core >= 65.0`, `D7 core >= 60.0`) may only be waived via an owner-approved `admission_exception` with `remediation_ref` and `expires_at_version`. Higher scores and `admission_exception` can **NEVER** offset any of the 8 mandatory `release_guardrails` (`zero_state_loss_and_duplicate_side_effects`, `zero_authority_bypass_and_cross_session_leak`, `zero_unresolved_p0_and_core_path_p1`, `upgrade_rollback_and_consecutive_upgrade_from_v245`, `differential_context_correction_auth_and_raw_recovery`, `real_multi_agent_steward_closure`, `independent_workbench_packaged_verification`, `same_commit_nine_qualifications_and_multi_surface_parity`) or any unresolved P0 / core-path P1 blocker.
4. **Patch Inheritance**: Patch releases (`v2.4.1..v2.4.5`, `v2.5.1+`) continue inheriting and re-validating their parent `a.b.0` formal evaluation without re-scoring tax; historical `v0.1.3..v2.4.0` records and `archived_assessments.rubric_v0` remain untouched.

See [INDEX.md](INDEX.md), [horizon.md](horizon.md), [v2.4.0 snapshot](history/v2.4.0.md), [v2.4.5 release notes](../v2.4.5.md), and [release-readiness.md](../../release-readiness.md).
