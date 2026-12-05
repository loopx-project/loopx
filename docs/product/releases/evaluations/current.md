# Current Release Commander Evaluation (`current`)

- **Active Stable Baseline (`current.json`, uniform `rubric_v1`)**: `v2.4.0` @ `a6ffb3be6e` (`2026-11-22T01:31:12+08:00`) — **`a`-Scale `52.3 / 100`** (`Δ +3.4` vs `v2.3.0`), **`b`-Scale (`2.x` 31-line `v1`) `60.1 / 100`** (`Δb +4.1` vs `v2.3.0`; archived `rubric_v0`: `54.6 / 63.8`).
- **Rolling `origin/main` Calibration (`84a93b9839e6`, `2026-12-03`, `rubric_v1`)**:
  - **Uniform `rubric_v1` (`31` core lines, anti-bloat `B <= 16` & `C <= 12` enforced)**: **`a`-Scale `53.7 / 100`** (**`+1.4` vs `v2.4.0`**), **`b`-Scale `61.8 / 100`** (**`+1.7` vs `v2.4.0`**; archived `rubric_v0` reference: `56.1 / 65.4`) — incorporates `#9223` Open-Core PG split, `#9850` persistent Keep-Alive IPC (`14.1x` speedup), `#9176` `loopx_turn_envelope_v1` default, `#9508` dual-model M1–M3 microbenchmark suite, `#9213`/`#9262`/`#9503` semantic compaction & verifier hooks, `#9890` single-workbench convergence direction, and `#9895`/`#9899` host & Lark CLI wiring while penalizing unretired Python/TS dual stacks, `~509m` Python CI, and unresolved KV-cache/control-tax overhead.

## Domain Breakdown (Uniform `rubric_v1`: `v2.3.0` -> `v2.4.0` -> Rolling `main` -> `v3.0 Target`)

| Domain | Weight (`v1`) | `v2.3.0` (`a`, `v1`) | `v2.4.0` (`a`, `v1`) | **Rolling `main` (`a`, `v1`)** | `main - v2.4.0` | `v3.0` Target (`a`, `v1`) | Gap to `v3.0` |
|---|---:|---:|---:|---:|---:|---:|---:|
| **D1** Typed State Kernel, Authority Stores & Formal Recovery | 16% | 50.3 | 52.5 | **54.0** | `+1.5` | 76.0 | `-22.0` |
| **D2** Prefix-Preserving Context, Compaction & Stride Control | 16% | 46.3 | 49.7 | **51.8** | `+2.1` | 75.0 | `-23.2` |
| **D3** Non-Scalar Yardstick Calibration, Out-of-Tree Verifier & Domain RSI | 15% | 45.0 | 49.4 | **50.2** | `+0.8` | 74.0 | `-23.8` |
| **D4** Multi-Agent Collaboration, Steward Handoff & Fleet Scale | 14% | 46.2 | 49.8 | **51.5** | `+1.7` | 75.0 | `-23.5` |
| **D5** Runtime/Model/Sandbox Neutrality & L1-L4 Adoption Connectors | 10% | 55.7 | 59.2 | **59.8** | `+0.6` | 79.0 | `-19.2` |
| **D6** Omnichannel Human-Agent Workbench (Desktop, Web, Lark) | 12% | 53.3 | 57.5 | **58.3** | `+0.8` | 78.0 | `-19.7` |
| **D7** Long-Horizon Public Benchmarks, Causal Uplift & Statistical Inference | 10% | 43.2 | 46.0 | **48.3** | `+2.3` | 76.0 | `-27.7` |
| **D8** Open-Source Governance, Protected Domain Packs & Commercial Ecosystem | 7% | 56.0 | 59.0 | **60.8** | `+1.8` | 78.0 | `-17.2` |
| **Total `a`-Scale / `b`-Scale** | **100%** | **48.9 / 56.0** | **52.3 / 60.1** | **`53.7` / `61.8`** | **`+1.4` / `+1.7`** | **76.1 / 79.6** | **`-22.4`** |

## Top Ceiling Blockers Before `v2.5.0` & `2.x -> 3.0` Promotion

- **[`7.2`, `2.1`–`2.5`] Paired public benchmark uplift (`Delta J > 0`) & KV-cache/control-tax closure**: Battleline `7.2` stays capped at `C <= 15` (`9/25`) and context-delivery lines stay capped at `C <= 12` under `rubric_v1` until zero dynamic prefix churn + VerifyTree-gated `Stage-then-Swap` (`2.5`, in `2.x_core`) compress control-plane tax below `< 5%` with positive paired net gain on long-horizon benchmarks.
- **[`6.4`–`6.6`] Single-workbench convergence & shortest Lark digital-worker loop**: `apps/presentation/dashboard` and legacy Python HTTP servers remain unretired (`6.5` capped at `D <= 12`), while `workbench start --with-core` + `lark-bridge` flat main-group dispatch (`#9890`/`#9899`), background `ManagedTurnRunner`, accurate live running-agent counts, and sandboxed HTML briefings (`preview.ts`) finish end-to-end integration.
- **[`8.2`, `1.1`, `5.2`] Two-tier VerifyTree CI (`<8m` PR / `<40m` Nightly) & dual-stack subtraction**: Full Python CI (`~509m`) and `47` `.py/.ts` control-plane twin pairs (`#9852`) trigger the `B <= 16` cap (`8.2` recalibrated from `83` on `v0` to `63` on `v2.4.0` and `68` on `main`) until two-tier VerifyTree CI and physical twin deletion land.
- **[`1.5`, `4.5`] Cross-host RemoteAuthority & Open-Core protocol parity**: PR `#9223` completed the physical `loopx-cloud` server PG extraction; cross-host lease/budget fencing (`4.5`) remains a `3.x` promotion gate.

## Next-Minor Candidate Checklist (`v2.5.0` `rubric_v1` Gate Path)

- Every `(a, b)` candidate (`v2.5.0+`) requires `"rubric_version": "rubric_v1"` (`stale_rubric_version` fails closed if `rubric_v0` is used), `31` `2.x_core` battlelines in `b_scale`, and explicit boolean declarations on all 41 battlelines enforcing `B <= 16` (`dual_stack_or_ci_over_budget`), `C <= 15` (`!paired_public_evidence`), `C <= 12` (`kv_cache_or_control_tax_regression`), and `D <= 12` (`default_off`), validated by `loopx canary release-qualification`.
- Patch `(c)` releases (`v2.4.1`, etc.) inherit `history/v2.4.0.json` (`rubric_v1` **`52.3 / 60.1`**, plus verified `archived_assessments.rubric_v0` parity against [`rubric_v0.json`](archive/rubrics/rubric_v0.json)) with zero manual re-scoring overhead.

See [INDEX.md](INDEX.md), [horizon.md](horizon.md), [v2.4.0 snapshot](history/v2.4.0.md), and [release-readiness.md](../../release-readiness.md).
