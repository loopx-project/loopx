# LoopX Global Commander Quantitative Evaluation Ledger

This ledger unifies LoopX's release history, active release posture, long-horizon roadmap targets, and retired-module hygiene across four strict state directories:

1. [`horizon.md`](horizon.md) / [`horizon.json`](horizon.json) — Active `rubric_v1` 8-domain / 41-battleline ruler (`16/16/15/14/10/12/10/7%`, uniform across `v0.1.3` onward; `31` `2.x_core` battlelines), four anti-bloat `B/C/D` caps (`B <= 16` dual-stack/CI budget, `C <= 15` no paired baseline, `C <= 12` KV-cache/control-tax regression, `D <= 12` default-off/unretired stack), `open_protocol_core` boundaries, `1.x -> 2.x -> 3.x -> 4.x` exit gates, and targets `v3.0 = 76.1` (`b`-Scale `79.6`), `v4.0 = 90.7`.
2. `history/` — Continuous cross-generation ledger across all **15 real `a.b` series** (`v0.1.3` through `v2.4.0`), recalibrated uniformly onto `rubric_v1` while retaining lossless `archived_assessments.rubric_v0` snapshots verified against [`rubric_v0.json`](archive/rubrics/rubric_v0.json). No historical version is ever hidden in `archive/`; `0.x/1.x` are tagged `eol`, pre-`2.3` snapshots use `retrospective_git_audit`, and `2.3+` snapshots use `release_gate_qualified`.
3. [`current.md`](current.md) / [`current.json`](current.json) — Active release assessment (`v2.4.0` stable baseline under `rubric_v1`: `a`-Scale **`52.3`**, `b`-Scale **`60.1`**; archived `rubric_v0`: `54.6 / 63.8`) plus git-ancestry-audited `v2.4.5` (`d5e3479fa6d6`) calibration (`rubric_v1` **`55.5 / 63.8`**, `+3.2 / +3.7` vs `v2.4.0`, `+1.8 / +2.0` vs `2026-12-03`, with post-tag `origin/main` `4c5cdac92637` delta separated) and `v2.5.0` / `2.x -> 3.0` ceiling blockers.
4. [`archive/README.md`](archive/README.md) — Physically retired components (`#6396`, `#8190`, `#8431`, `#8928`, Plan B server PG `#9223`, standalone LooChat target `#9890`) and frozen rubric snapshots ([rubric_v0.json](archive/rubrics/rubric_v0.json)).

## Cross-Generation Progression Table (Uniform `rubric_v1`, All 15 Series + Rolling `main` + Horizon)

| Series | Tag Anchor | Date | Status | Mode | D1 | D2 | D3 | D4 | D5 | D6 | D7 | D8 | `a`-Scale (`v1`) | `Δ` | `b`-Scale (`v1`) | Archived `v0` (`a` / `b`) |
|---|---|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| [0.1.3](history/v0.1.3.md) | `v0.1.3..v0.1.16` | 2026-07-02 | `eol` | `retrospective_git_audit` | 11.0 | 7.0 | 6.0 | 6.0 | 10.0 | 9.0 | 7.0 | 14.0 | **`8.4`** | baseline | — | `8.4` / — |
| [0.2.0](history/v0.2.0.md) | `v0.2.0..v0.2.13` | 2026-07-11 | `eol` | `retrospective_git_audit` | 13.0 | 8.5 | 8.0 | 7.5 | 12.0 | 11.0 | 8.5 | 17.0 | **`10.2`** | `+1.8` | — | `10.3` / — |
| [0.3.0](history/v0.3.0.md) | `v0.3.0` | 2026-07-30 | `eol` | `retrospective_git_audit` | 14.5 | 9.5 | 9.5 | 9.0 | 15.0 | 12.0 | 10.5 | 19.0 | **`11.8`** | `+1.6` | — | `11.9` / — |
| [0.4.0](history/v0.4.0.md) | `v0.4.0..v0.4.9` | 2026-08-02 | `eol` | `retrospective_git_audit` | 16.5 | 11.5 | 11.5 | 10.5 | 18.0 | 14.0 | 13.5 | 22.0 | **`14.0`** | `+2.2` | — | `14.1` / — |
| [0.5.0](history/v0.5.0.md) | `v0.5.0..v0.5.4` | 2026-08-20 | `eol` | `retrospective_git_audit` | 21.0 | 13.5 | 13.0 | 13.0 | 21.0 | 17.0 | 15.0 | 25.0 | **`16.7`** | `+2.7` | — | `16.8` / — |
| [1.0.0](history/v1.0.0.md) | `v1.0.0..v1.0.5` | 2026-09-06 | `eol` | `retrospective_git_audit` | 24.0 | 16.0 | 15.0 | 17.0 | 25.0 | 22.0 | 16.5 | 29.0 | **`19.9`** | `+3.2` | — | `19.9` / — |
| [1.1.0](history/v1.1.0.md) | `v1.1.0` | 2026-09-20 | `eol` | `retrospective_git_audit` | 26.0 | 18.0 | 17.0 | 20.0 | 27.5 | 24.5 | 18.0 | 31.5 | **`22.1`** | `+2.2` | — | `22.1` / — |
| [1.2.0](history/v1.2.0.md) | `v1.2.0..v1.2.4` | 2026-09-25 | `eol` | `retrospective_git_audit` | 28.0 | 20.0 | 19.0 | 22.5 | 30.0 | 27.0 | 19.5 | 33.5 | **`24.2`** | `+2.1` | — | `24.3` / — |
| [1.3.0](history/v1.3.0.md) | `v1.3.0..v1.3.1` | 2026-10-06 | `eol` | `retrospective_git_audit` | 29.5 | 22.0 | 20.5 | 24.0 | 32.0 | 28.5 | 21.0 | 35.0 | **`25.8`** | `+1.6` | — | `25.9` / — |
| [1.4.0](history/v1.4.0.md) | `v1.4.0..v1.4.2` | 2026-10-11 | `eol` | `retrospective_git_audit` | 31.0 | 24.0 | 22.0 | 25.0 | 34.0 | 30.0 | 22.0 | 36.0 | **`27.3`** | `+1.5` | — | `27.4` / — |
| [2.0.0](history/v2.0.0.md) | `v2.0.0` | 2026-10-20 | `superseded` | `retrospective_git_audit` | 41.0 | 32.0 | 32.0 | 34.0 | 42.5 | 40.5 | 31.0 | 45.5 | **`36.6`** | `+9.3` | — | `37.5` / — |
| [2.1.0](history/v2.1.0.md) | `v2.1.0..v2.1.1` | 2026-10-22 | `superseded` | `retrospective_git_audit` | 43.8 | 35.5 | 35.0 | 38.8 | 46.0 | 45.0 | 33.8 | 49.0 | **`40.2`** | `+3.6` | — | `41.3` / — |
| [2.2.0](history/v2.2.0.md) | `v2.2.0` | 2026-11-02 | `superseded` | `retrospective_git_audit` | 47.2 | 42.0 | 40.0 | 42.8 | 51.0 | 49.5 | 38.5 | 54.0 | **`44.9`** | `+4.7` | — | `46.6` / — |
| [2.3.0](history/v2.3.0.md) | `v2.3.0` | 2026-11-09 | `superseded` | `release_gate_qualified` | 50.3 | 46.3 | 45.0 | 46.2 | 55.7 | 53.3 | 43.2 | 56.0 | **`48.9`** | `+4.0` | **`56.0`** | `50.7` / `59.1` |
| [2.4.0](history/v2.4.0.md) | `v2.4.0` | 2026-11-22 | `active_stable` | `release_gate_qualified` | 52.5 | 49.7 | 49.4 | 49.8 | 59.2 | 57.5 | 46.0 | 59.0 | **`52.3`** | `+3.4` | **`60.1`** | `54.6` / `63.8` |
| [v2.4.5](current.md) | `v2.4.5` (`d5e3479fa6d6`) | 2026-12-24 | `rolling` | `rolling_calibration` | 55.0 | 54.2 | 52.6 | 53.2 | 60.6 | 63.2 | 46.7 | 62.0 | **`55.5`** | `+3.2` | **`63.8`** | — |
| [3.0](horizon.md) | `target` | — | `horizon` | `target` | 76.0 | 75.0 | 74.0 | 75.0 | 79.0 | 78.0 | 76.0 | 78.0 | **`76.1`** | `+23.8` vs `2.4` | **`79.6`** | — |
| [4.0](horizon.md) | `target` | — | `horizon` | `north_star` | 91.0 | 90.0 | 90.0 | 91.0 | 92.0 | 90.0 | 91.0 | 92.0 | **`90.7`** | `+14.6` vs `3.0` | **`90.7`** | — |

## Generational S-Curve Laws Observed (`rubric_v1`)

1. **Micro-iteration phase (`0.1 -> 1.4`, `8.4 -> 27.3`)**: High patch velocity (`57` `0.x/1.x` releases) proved multi-surface feasibility (`+1.5` to `+3.2` per series; `v1 - v0` delta only `0.0` to `-0.1` prior to Python/TS dual-stack growth) before hitting the Markdown dual-write & dynamic-prompting structural ceiling around `~27`.
2. **Architectural cutover (`1.4 -> 2.0`, `27.3 -> 36.6`, `+9.3`)**: Switching authority ownership to TypeScript state machines, retiring dual-write bridges, and instituting hard lease/CAS invariants unlocked a step-function jump while beginning to accumulate dual-stack transition debt (`-0.9` vs `v0`).
3. **Deterministic hardening & bloat visibility (`2.0 -> 2.4 -> v2.4.5`, `36.6 -> 52.3 -> 55.5`)**: Under one uniform `rubric_v1` ruler with strict git-ancestry and verifiable `paired_evidence` enforcement, exact `v2.4.5` (`d5e3479fa6d6`) achieves **`55.5` `a`-Scale / `63.8` `b`-Scale** (`+3.2 / +3.7` vs `v2.4.0`, `+1.8 / +2.0` vs `2026-12-03`; `31` up, `9` flat, `1` regression on `5.4` fixed post-tag in `#12276`). Remaining anti-bloat caps (`B <= 16` for `36` twins & PR CI P90 `41.3m` / Nightly dispatch P90 `64.6m`, `C <= 12` for unmeasured complete control-plane tax, `C <= 15` for all battlelines lacking structured paired baseline studies including `7.2` non-claim, `D <= 12` for opt-in `semantic_unit_fold` and `464` unretired `deprecated/dashboard` files) focus `v2.5.0` (target **`60/70`**, default admission floor **`59/68`**, `D1–D6 core >= 65`, `D7 core >= 60`, plus 8 non-offsettable safety/journey guardrails) on **D2 context/compaction complete-cost closure (`-5.0`), D7 paired external benchmarks (`-4.0`), D6 independent Workbench packaged migration & `deprecated/dashboard` deletion (`-1.8`), D1/D4 reliability (`-0.8` each), and CI P90 / twin reduction (`<= 12m/<= 50m`, `<= 20` twins)**.

## Companion Policy & Release Contracts

- [Release Readiness & a/b Dual-Scale Gate](../../release-readiness.md#versioned-evaluation-gate-ab-dual-scale)
- [SaaS Opportunity & Open/Closed Commercial Synergy](../../roadmaps/saas-opportunity-assessment.md)
- [Open-Core Licensing Boundary](../../../project/licensing.md)
