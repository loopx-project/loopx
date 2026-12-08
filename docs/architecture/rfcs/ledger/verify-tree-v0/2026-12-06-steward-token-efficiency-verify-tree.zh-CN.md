# VerifyTree 检查点：管家 Token 效率与上下文连续性（2026-12-06）

- **日期：** 2026-12-06
- **所属 RFC：** [Verify Tree：面向语义状态机与系统演进的分层验证体系（v0）](../../verify-tree-v0.zh-CN.md)
- **英文镜像：** [English](2026-12-06-steward-token-efficiency-verify-tree.md)
- **基线：** `e410b012e67a2`（`origin/main`）

## 1. 保护的根结果

LoopX 全局管家必须在单轮与多轮对话中保持高 Token 效率（消除已预热会话上的冗余内联证据重发与静态读取指令重复），同时**绝不弱化**无损证据读回、精确源绑定（`manager_input_matches`）、非受信任数据隔离、`not_read` 覆盖诚实性或权限与换轨隔离边界。

本分支在 LoopX 总体 Verify Tree 中确立**管家子系统节点（`S1`–`S6`）**，使后续激进的上下文压缩、提示词精简或循环 3 重写无法通过牺牲安全性、可审计性或恢复连续性来换取表面 Token 下降。

```text
根结果：在不牺牲证据完整性、源绑定与权限安全前提下实现高 Token 效率管家
├── 分支 S1 [必需]：多区块无损私有快照卸载与完整性读回
│   ├── 归属：loopx/capabilities/native_chat/manager_context.py::native_manager_context
│   │        + loopx/control_plane/turn_driver/decision_capture.py
│   ├── 不变量：卸载超大的 recent_delivery_history、current_todos、attention、
│   │          agents[*].todos、deliveries、goal_lifecycle 或 bound_steward.managed_steward.monitors
│   │          时，必须通过 context_read.recovery_command 与精确分块 read_reference.command
│   │          保持 100% 无损恢复，执行 SHA-256 篡改拒绝、0700/0600 私有权限且零修改原入参字典。
│   ├── 反例：旧版 native_manager_context 仅卸载 3 个字段，每轮仍在内联中重复倾倒
│   │        约 26 KB 的 agents[*].todos 副本及约 17 KB 的 goal_lifecycle/deliveries/monitors。
│   └── 证据：仓外私有 L2 包（loopx-project/loopx-verify-trees 中的 loopx-core-deep）
│            + tests/test_manager_native_context.py + 公开 L0/L1 上下文投递套件
├── 分支 S2 [必需]：语义增量投递安全与基线提交纪律
│   ├── 归属：loopx/capabilities/native_chat/manager_context.py（ManagerContextDeltaBaseline）
│   │        + loopx/capabilities/native_chat/antigravity_adapter.py（_run_turn 换轨/提交）
│   ├── 不变量：
│   │   - 仅当已预热 Turn 与上一条「已完成」Turn 共享完全一致的 (cascade_id, runtime_profile,
│   │     authorization_scope_id) 时，才允许对未变更 Goal/顶层区块下发 delta stub。
│   │   - 语义指纹仅剥离挂钟观测时间戳（observed_at、window_start/end、易变状态摘要）；
│   │     任何未知或未来新增字段一律 fail-closed 纳入哈希，变更即触发全量下发。
│   │   - 失败、中断或超时的 Turn 绝不可推进已提交基线。
│   │   - 发生 cascade 换轨（start_step_index >= max_cascade_steps）、授权域变更、profile 切换、
│   │     isolated_cascade 或 read_only_review 时，必须在派发前重置/旁路 delta 并以
│   │     full_offloaded_context + 完整 NATIVE_MANAGER_READ_INSTRUCTION 重新封帧。
│   ├── 反例：native_manager_context 在 start_turn() 前为 cascade-1 生成了 delta，随后 _run_turn()
│   │        检测到步数超限换轨至全新 cascade-2——若未在发送前重封帧，cascade-2 会收到缺失基线的 delta。
│   └── 证据：仓外私有 L2 包（loopx-project/loopx-verify-trees 中的 loopx-core-deep）+ 公开 L0/L1 上下文投递套件
├── 分支 S3 [必需]：源绑定与非受信任数据／提示注入隔离
│   ├── 归属：loopx/capabilities/native_chat/manager_input.py（manager_turn_input、manager_input_matches）
│   ├── 不变量：
│   │   - context_delegation.source_id 必须在每一轮（全量或增量）保持内联。
│   │   - manager_input_matches(prompt, message=..., request_ref=...) 必须在首轮全量帧与已预热增量帧
│   │     上均通过，并拒绝错消息、错 source_id、错 schema、引用内伪造帧标记与尾部未绑定文本。
│   │   - Core 证据持续以非受信任 JSON 数据显式封帧，永不升格为指令。
│   └── 证据：仓外私有 L2 包（loopx-project/loopx-verify-trees 中的 loopx-core-deep）
│            + tests/test_antigravity_steward_adapter.py + 公开 L0/L1 上下文投递套件
├── 分支 S4 [必需]：权限不升级与诚实 `not_read` 覆盖声明
│   ├── 归属：manager_context.py + manager_input.py
│   ├── 不变量：
│   │   - 所有被卸载区块均显式携带 status="not_read" / todos_status="not_read" /
│   │     monitors_status="not_read" 或 unchanged_since_snapshot，绝不静默删空冒充无进展。
│   │   - restricted 配置、_read_only_review 与非 Antigravity 适配器保持原内联等价路径且零私有快照 IO。
│   └── 证据：仓外私有 L2 包（loopx-project/loopx-verify-trees 中的 loopx-core-deep）+ 公开 L0/L1 投影与上下文套件
├── 分支 S5 [必需]：已预热样板指令消除且零条款流失
│   ├── 归属：manager_input.py + manager_context.py + antigravity_adapter.py
│   ├── 不变量：
│   │   - 同一 cascade 首轮携带 context_read（以及换轨／重启／失败恢复后的首轮）必须逐字送达完整
│   │     NATIVE_MANAGER_READ_INSTRUCTION（零条款缩水）。
│   │   - 同 cascade 后续已预热轮次将 990 B 长读取指令收敛为精简 NATIVE_MANAGER_READ_PRIMED_REMINDER
│   │     （约 135 B），并省去未变更的 context_delegation.instruction（约 1,179 B）。
│   └── 证据：仓外私有 L2 包（loopx-project/loopx-verify-trees 中的 loopx-core-deep）+ 公开 L0/L1 上下文投递套件
└── 分支 S6 [行为门控效率]：可量化 Token 棘轮与关闭开关等价性
    ├── 归属：manager_context.py + context_delivery 机器配置（mode、antigravity_mode、delta_delivery）
    ├── 不变量：
    │   - 必须先通过全部行为分支 S1–S5，才允许主张任何字节或 Token 收益。
    │   - 在 4-Goal 填充态合成夹具（原始约 280 KB）上：
    │       * 首轮线缆字节较旧 3 字段卸载下降 >= 45%（较原始下降 >= 85%）。
    │       * 无变更续轮 Turn 2 线缆字节较旧续轮下降 >= 85%（较原始下降 >= 95%）。
    │       * 单 Goal 变更续轮 Turn 3 线缆字节较旧续轮下降 >= 70%（较原始下降 >= 90%）。
    │   - LOOPX_CONTEXT_DELIVERY=off 与 context_delivery.antigravity_mode=off 原样返回输入对象；
    │     context_delivery.delta_delivery=off 与 LOOPX_MANAGER_DELTA_DELIVERY=off 干净关闭增量省略并保留首轮卸载。
    └── 证据：仓外私有 L2 包（loopx-project/loopx-verify-trees 中的 loopx-core-deep）+ 公开 L0/L1 上下文与投影套件
```

## 2. 同基线实测对照（优化前 vs 优化后）

基于本机脱敏后的真实 4-Goal 管家快照（同一输入基线，未保留任何私有文本）测得，并由仓外私有 L2 包（`loopx-project/loopx-verify-trees` 中的 `loopx-core-deep`）及公开单测／L0/L1 套件中的合成夹具持续锁死防回退：

| 场景（4-Goal 真实组合） | 原始 `manager_turn_context_v1` | 旧版 3 字段卸载（`origin/main`） | 新版多区块卸载 + 语义增量 | 相对旧版降幅 | 相对原始降幅 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Turn 1（未预热，完整读取契约） | 300,274 B | 68,264 B | 36,294 B | **-46.8%** | **-87.9%** |
| 续轮 Turn 2（0/4 Goal 语义变更） | 300,274 B | 68,264 B | 6,185 B | **-90.9%** | **-97.9%** |
| 续轮 Turn 3（1/4 Goal 语义变更） | 300,016 B | 68,264 B | 14,335 B | **-79.0%** | **-95.2%** |

核心收益来源：
1. `goals[*].agents[*].todos`：通过 `/goals/{i}/agents` 卸载，首轮从 **28,388 B 降至 3,508 B**（-87.6%）。
2. `goals[*].deliveries` + `goal_lifecycle` + `bound_steward.managed_steward.monitors`：通过无损私有快照卸载，首轮从 **16,743 B 降至 6,215 B**（-62.9%）。
3. 已预热 cascade 上未变更 Goal 与顶层区块的逐轮重复发送：通过 `manager_context_delta_v0` 从 **66.6 KB 降至 6.2 KB**。
4. 已预热续轮重复下发的 `NATIVE_MANAGER_READ_INSTRUCTION`（990 B）与 `context_delegation.instruction`（1,179 B）：从 **2,169 B 降至 135 B**（-93.8%），同时保持首轮与换轨后 100% 完整条款。

## 3. 循环 3 重写减法契约（面向下一次重写）

在面向单一 TypeScript 核心推进管家传输与上下文投递重构或重写（Issue #9852 / 循环 3）时，任何候选实现必须在删除旧路径前针对本冻结 Verify Tree 守住全部六项契约（`S1`–`S6`）：

1. **单快照无损原则：** 绝不可在未将完整未改动的原始快照落盘至受 SHA-256 与 JSON Pointer 校验的 `0700`/`0600` 私有存储前，就对原始证据进行摘要或裁剪。
2. **完成后提交基线原则：** 在上游宿主确认当前 Turn 于同一会话/cascade 正常完成前，绝不可推进会话增量基线；换轨、重启、授权域变更或隔离复核必须在派发前退回完整自包含快照与完整读取契约。
3. **Fail-Closed 语义指纹原则：** 判定 Goal 未变更时仅可剥离显式命名的挂钟观测时间戳；任何未知或新增字段必须使指纹失效并触发全量发送。
4. **源绑定不变性原则：** 任何压缩与增量省略都不得移除 `schema_version` 或 `context_delegation.source_id`，也不得放宽 `manager_input_matches()` 的逐字节核验。
5. **行为优先效率门禁原则：** 只有在全部安全、恢复、源绑定与关闭开关等价叶节点（`S1`–`S5`）全部通过后，Token 或字节降幅才构成有效验收结论。
