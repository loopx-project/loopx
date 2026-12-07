# VerifyTree 面向 `v2.4.2` 的整合检查点

- **日期：** 2026-12-05
- **RFC：** [Verify Tree：面向语义状态机与系统演化的分层验证（v0）](../../verify-tree-v0.zh-CN.md)
- **语言镜像：** [English](2026-12-05-v2-4-2-consolidation-checkpoint.md)
- **基线：** `b184aad7e588b`（`v2.4.2` 合入前主线基线）。

## 范围与整合资产

基于实现基线 `b184aad7e588b`，跨状态机发布不变量测试套件
[test_verify_tree_release_invariants.py](../../../../../tests/control_plane/test_verify_tree_release_invariants.py)
在真实 File 与 SQLite 后端上（不使用假存储或持久化 mock）与仓内既有形式化资产合拢：

- **形式化证明与有界模型：**
  - [regression/](../../../../../regression/) 下的 Lean 4 证明：覆盖 Turn 结算读回
    （`TurnSettlementEvidence.lean`）、Monitor 轮询后继身份
    （`MonitorPollSuccessorIdentity.lean`）、投递 journal 路由
    （`OperationDeliveryJournalRoute.lean`），以及 Steward 精确头评审、链接归属、
    分页与回传恢复（`Steward*.lean`）。
  - [tests/models/host_lease/](../../../../../tests/models/host_lease/README.md) 中的受委派 Host
    租约截止时间 Lean 4 模型（`Deadline.lean`）。
  - [tests/models/turn_recovery/](../../../../../tests/models/turn_recovery/README.md) 中的有界
    TLA+/TLC 模型（`TurnRecovery.tla`，将结算抽象为单步）。
- **可执行跨状态机发布不变量（`test_verify_tree_release_invariants.py`）：**
  1. **边界 Todo 文本校验（`File` + `SQLite`）：** `normalize_new_todo` 与
     `update_goal_todo` 拒绝非字符串及纯空白输入且不改写规范 Todo 状态，同时保留合法
     `str` 的空白规范化编辑。
  2. **陈旧 `task-lease` 世代隔离（`File` + `SQLite`）：** 当 CAS
     `acquire`/`renew`/`transfer` 推进 `version` 与 `lease_epoch` 后，携带旧世代的受保护
     `renew`、`update_goal_todo` 与 `complete_goal_todo` 一律 fail-closed 拒绝，同时保持
     历史读回与原操作幂等重放清晰可读。
  3. **依据一致性折叠护栏（`KeepRaw`）：** 当 `Stage-then-Swap` 锚点／前缀／纪元／来源依据与
     `VerifiedClose`（`candidate_sha`、`acceptance_digest`、`verifier_version`）一致时允许
     `FoldToReceipt`；一旦出现依据不匹配或陈旧摘要，则 fail-closed 回退 `KeepRaw` 并保住原始
     上下文与前缀 KV 不变性。
  4. **Turn 结算与 `quota_spend` 幂等重放（`File` + `SQLite`）：** 按同一 Turn 身份重放
     （`--resume-turn-key`）以及按同一 `effect_ref` 重放 `spend_quota_slot` 均保留原始结算回执，
     产生零次重复 Host 启动与零次重复扣额；actor 不匹配则 fail-closed 拒绝。

## 仍保留在 M2/M3 开放范围的未合拢事项

完整跨领域组合、PostgreSQL 权威后端资格化、生产上下文折叠从普通完成回执默认切换至严格
`VerifiedClose` 门禁、后继调度与原上下文 App／飞书送达、以及循环 3 减法切片门禁仍属
分阶段开放事项，本检查点不将其标为已合拢。
