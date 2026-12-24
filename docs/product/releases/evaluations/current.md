# Current Release Commander Evaluation (`current`)

- **Active Stable Baseline (`current.json`, uniform `rubric_v1`)**: `v2.4.0` @ `a6ffb3be6e` (`2026-11-22T01:31:12+08:00`) — **`a`-Scale `52.3 / 100`** (`Δ +3.4` vs `v2.3.0`), **`b`-Scale (`2.x` 31-line `v1`) `60.1 / 100`** (`Δb +4.1` vs `v2.3.0`; archived `rubric_v0`: `54.6 / 63.8`).
- **Latest Published Patch Release (`v2.4.5` exact commit `d5e3479fa6d6`)**: `v2.4.1..v2.4.5` (`257` PRs / `628` commits after `v2.4.4`, 9/9 exact-commit qualification, back-merged to `main` via `#12261`, explicit non-claim on external paired benchmark uplift). The `v2.4.5` exact tag (`d5e3479fa6d6`) and subsequent `origin/main` (`01c5e07b707b`, 13 post-tag PRs `#12248..#12271` including `#12261` back-merge, `#12013` recall-only supermemory Phase 1, `#12254` `chat/server.py` <2000-line extraction, and managed/replan edge fixes) share the identical **`57.4 / 66.2`** `rubric_v1` score because none of the 13 post-tag PRs change any battleline integer score or lift any anti-bloat cap.
- **Rolling `origin/main` Calibration (`01c5e07b707b`, `2026-12-24`, `rubric_v1`)**:
  - **Uniform `rubric_v1` (`41` battlelines / `31` `2.x_core` lines, all four anti-bloat caps enforced)**: **`a`-Scale `57.4 / 100`** (**`+5.1` vs `v2.4.0`**, **`+3.7` vs `2026-12-03` rolling `53.7`**), **`b`-Scale `66.2 / 100`** (**`+6.1` vs `v2.4.0`**, **`+4.4` vs `2026-12-03` rolling `61.8`**) — incorporates `#10254`/`#10272` single-workbench default convergence, `#10852` `deprecated/dashboard` quarantine, `#11842`/`#12085`/`#12136` default-on progressive & differential `context_delivery_v1` with `VT-CTX-DELIVERY-06` and `S1`–`S6` token-efficiency ratchets, `#12036`/`#12241`/`#12243`/`#12244`/`#12247` lease/preview/82k-scale hardening, Nightly CI compression (`~509m -> 58.3–62.2m`), Python/TS twin reduction (`47 -> 36`), and `v2.4.5` 9/9 release qualification (`#12261`), while strictly enforcing `B <= 16` (`36` twins & CI still above `<8m/<40m`), `C <= 15` (`7.2` no paired public benchmark uplift), `C <= 12` (`2.1`–`2.4` unproven `<5%` external paired tax), and `D <= 12` (`2.5` opt-in `semantic_unit_fold`, `6.5` `464` legacy `deprecated/dashboard` files).

## Domain Breakdown (Uniform `rubric_v1`: `v2.3.0` -> `v2.4.0` -> `2026-12-03` -> Rolling `main` (`2026-12-24`) -> `v3.0 Target`)

| Domain | Weight (`v1`) | `v2.3.0` (`a`, `v1`) | `v2.4.0` (`a`, `v1`) | `2026-12-03` (`a`, `v1`) | **Rolling `main` (`a`, `v1`)** | `main - v2.4.0` | `v3.0` Target (`a`, `v1`) | Gap to `v3.0` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **D1** Typed State Kernel, Authority Stores & Formal Recovery | 16% | 50.3 | 52.5 | 54.0 | **56.7** | `+4.2` | 76.0 | `-19.3` |
| **D2** Prefix-Preserving Context, Compaction & Stride Control | 16% | 46.3 | 49.7 | 51.8 | **55.7** | `+6.0` | 75.0 | `-19.3` |
| **D3** Non-Scalar Yardstick Calibration, Out-of-Tree Verifier & Domain RSI | 15% | 45.0 | 49.4 | 50.2 | **54.6** | `+5.2` | 74.0 | `-19.4` |
| **D4** Multi-Agent Collaboration, Steward Handoff & Fleet Scale | 14% | 46.2 | 49.8 | 51.5 | **54.3** | `+4.5` | 75.0 | `-20.7` |
| **D5** Runtime/Model/Sandbox Neutrality & L1-L4 Adoption Connectors | 10% | 55.7 | 59.2 | 59.8 | **62.8** | `+3.6` | 79.0 | `-16.2` |
| **D6** Omnichannel Human-Agent Workbench (Desktop, Web, Lark) | 12% | 53.3 | 57.5 | 58.3 | **65.0** | `+7.5` | 78.0 | `-13.0` |
| **D7** Long-Horizon Public Benchmarks, Causal Uplift & Statistical Inference | 10% | 43.2 | 46.0 | 48.3 | **49.7** | `+3.7` | 76.0 | `-26.3` |
| **D8** Open-Source Governance, Protected Domain Packs & Commercial Ecosystem | 7% | 56.0 | 59.0 | 60.8 | **65.2** | `+6.2` | 78.0 | `-12.8` |
| **Total `a`-Scale / `b`-Scale** | **100%** | **48.9 / 56.0** | **52.3 / 60.1** | **53.7 / 61.8** | **`57.4` / `66.2`** | **`+5.1` / `+6.1`** | **76.1 / 79.6** | **`-18.7`** |

## Top Ceiling Blockers Before `v2.5.0` & `2.x -> 3.0` Promotion

- **[`7.2`, `2.1`–`2.5`] Paired external public benchmark uplift (`Delta J > 0`) & default-on `< 5%` control-tax closure**: Battleline `7.2` remains capped at `C <= 15` (`10/25`, explicit non-claim through `v2.4.5`), `2.1`–`2.4` stay capped at `C <= 12` until end-to-end `< 5%` control-plane tax is proven on external paired benchmarks, and `semantic_unit_fold` (`2.5`) remains opt-in (`D <= 12`).
- **[`6.5`, `6.4`, `6.6`] Physical deletion of `deprecated/dashboard` (`464` files) & single-workbench completion**: `apps/workbench` is now primary default (`#10254`/`#10272`) and `apps/presentation/dashboard` moved to `deprecated/dashboard` (`#10852`), but `464` legacy files and `chat_bundle` coupling remain unretired, keeping `6.5` capped at `D <= 12`.
- **[`8.2`, `1.1`, `5.2`] Two-tier VerifyTree CI (`<8m` PR / `<40m` Nightly) & final `36` Python/TS twin deletions**: Nightly Python CI compressed sharply from `~509m` to `58.3–62.2m` and exact `.py/.ts` control-plane twins fell from `47` to `36` (`-23%`), but PR CI (`10.7–15.0m`), Nightly CI (`58.3–62.2m`), and remaining twins stay above target, keeping the `B <= 16` anti-bloat cap active.
- **[`1.5`, `4.5`] Cross-host RemoteAuthority & Open-Core protocol parity**: PR `#9223` completed the physical `loopx-cloud` server PG extraction; cross-host lease/budget fencing (`4.5`) remains a `3.x` promotion gate.

## Next-Minor Candidate Checklist (`v2.5.0` `rubric_v1` Gate Path)

- Every `(a, b)` candidate (`v2.5.0+`) requires `"rubric_version": "rubric_v1"` (`stale_rubric_version` fails closed if `rubric_v0` is used), `31` `2.x_core` battlelines in `b_scale`, and explicit boolean declarations on all 41 battlelines enforcing `B <= 16` (`dual_stack_or_ci_over_budget`), `C <= 15` (`!paired_public_evidence`), `C <= 12` (`kv_cache_or_control_tax_regression`), and `D <= 12` (`default_off`), validated by `loopx canary release-qualification`.
- Patch `(c)` releases (`v2.4.1..v2.4.5`, etc.) inherit `history/v2.4.0.json` (`rubric_v1` **`52.3 / 60.1`**, plus verified `archived_assessments.rubric_v0` parity against [`rubric_v0.json`](archive/rubrics/rubric_v0.json)) with zero manual re-scoring overhead.

See [INDEX.md](INDEX.md), [horizon.md](horizon.md), [v2.4.0 snapshot](history/v2.4.0.md), [v2.4.5 release notes](../v2.4.5.md), and [release-readiness.md](../../release-readiness.md).
