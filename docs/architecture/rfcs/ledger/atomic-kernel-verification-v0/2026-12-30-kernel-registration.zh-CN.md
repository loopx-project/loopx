# 内核注册审计

2026-12-30 在 `fc2e836403` 核对 [Verify Tree](../../verify-tree-v0.zh-CN.md)。
用 `git ls-files 'regression/*.lean' 'regression/*Parity.mjs'` 统计受版本控制的文件，
共 53 个 Lean 文件和 12 个对照驱动。在 `pack_loopx.ts` 中搜索字面路径
`regression/`，仅找到四个 Lean 引用，未找到驱动引用。这里统计的是引用，不能推断执行次数。
现有漂移检查通过仍不能证明注册完整。

| 阶段 | Node 24.24.0 本地单次运行 | 通过 | Node 报告耗时 |
| --- | --- | ---: | ---: |
| 注册包 | `node --test tests/control_plane_ts/verify_tree_packs.test.ts` | 3/3 | 197 ms |
| 漂移检查 | `node --test tests/control_plane_ts/verify_tree_drift_guard.test.ts` | 12/12 | 2,662 ms |

首次稀疏检出缺少 `benchmark/microbench/scenarios.py`，一项漂移检查按预期失败。
表中结果已包含该受版本控制的输入。单次运行不能估算提速幅度。
另用 Lean 4.22.0 执行 `node regression/LifetimeParity.mjs`，验证了[生命周期契约](../../atomic-kernel-verification-v0.zh-CN.md)第 12 节相关的 15 个 SQLite 观测。该结果不能验收生产账本迁移。尤其是 `LifetimeParity.mjs`
自行建表并执行自己的 SQL，在覆盖生产写入路径之前应归为 `spec_prototype`。
