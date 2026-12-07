# VerifyTree 检查点：统一自顶向下验收树主干、长程 RSI 评测耦合与 TypeScript `DomainVerifyTreePack` 架构（2026-12-06）

- **日期：** 2026-12-06
- **RFC：** [Verify Tree：面向语义状态机与系统演化的分层验证（v0）](../../verify-tree-v0.zh-CN.md)
- **语言镜像：** [English](2026-12-06-unified-ts-tree-and-domain-pack-architecture.md)
- **基线：** `f9d5c99f23759`（`origin/main`，已合入 [PR #10290](https://github.com/loopx-project/loopx/pull/10290) 与 [PR #10292](https://github.com/loopx-project/loopx/pull/10292)）

## 1. 统一自顶向下 VerifyTree（`Tree Spine + Shared Invariant Ref-DAG`）

为防止产品用户旅程、控制面内核规则与长程递归自我改进（RSI）基准演变成彼此割裂的测试孤岛，LoopX 将三者收敛进同一棵自顶向下的 **Tree Spine + Shared Invariant Ref-DAG（树状主干 + 共享不变量有向无环引用图）**。产品目标与核心旅程构成可读层级主干（`L0 -> L1 -> L2 -> L3 -> L4`），跨旅程复用的系统／内核不变量（`SYS-1`–`SYS-8`）在全局唯一注册表中定义一次，通过类型化 DAG 引用（`invariant_refs`）挂接到各条旅程而零复制粘贴。每个节点显式标注成熟度状态——`qualified_on_main`（主干已验收）、`candidate_in_review`（在审候选）或 `planned_gap`（规划缺口）——严禁将未合入 PR 或目标包架构伪报为 `main` 已交付默认行为。

```text
L0 根北极星目标：在有界预算与最小人工注意力开销内，交付经独立验证的业务成果
├── 全局元不变量（Global Meta-Invariants）
│   ├── M1 [行为先于效率]：确定性安全与恢复门禁严格先于成本／效率归因
│   │                      （控制面税目标 <5%；任一必需行为叶节点失败则效率读数降级为 diagnostic_only）
│   ├── M2 [零仪式感与减法纪律]：git-init 级极简入口；遵循 Bitter-Lesson 在 Loop 3 下硬删被替代垫片与双生代码
│   └── M3 [写边界硬隔离]：求解 Agent 绝不可篡改裁决用 verifier、留出集（held-out sets）或公私边界扫描器
│
├── L1 领域 1：Workbench Chat（工作台即时对话）
│   ├── L2 J01：零配置启动、复用既有 :8767 Core 与本机会话零拷贝导入 [部分就绪：qualified_on_main + planned_gap]
│   │   ├── L3 产品不变量：回环单常驻守护进程复用；只读指针导入而不复制转录原文
│   │   ├── L3 共享引用：-> SYS-1, SYS-6, SYS-8
│   │   └── L4 叶节点：CLI/Workbench 启动探针 + 会话导入回放 [qualified_on_main / planned_gap：完整打包 E2E]
│   └── L2 J02：多宿主流式对话、运行中 Stop/Steer/Queue 与一键 0-Token Fork [部分就绪：qualified_on_main + planned_gap]
│       ├── L3 产品不变量：Stop 精确围栏会话与 Turn 认领；0-Token Fork 零重推理共享不可变父前缀
│       ├── L3 共享引用：-> SYS-1, SYS-2, SYS-3, SYS-5
│       └── L4 叶节点：对话 Turn 认领恢复 + 离线分叉回放（PR 9923）[qualified_on_main / planned_gap：多宿主实时 UI E2E]
│
├── L1 领域 2：Workbench Loop（工作台受管长程闭环）
│   ├── L2 J03：一键 promote_attach 升级为 Goal 驱动 loop、监督栏与 15 类内联类型化审批卡片 [部分就绪：qualified_on_main + planned_gap]
│   │   ├── L3 产品不变量：会话无损晋升挂载 Goal；类型化审批卡片绑定精确动作与版本权限
│   │   ├── L3 共享引用：-> SYS-1, SYS-2, SYS-4, SYS-6
│   │   └── L4 叶节点：Goal 晋升与类型化门禁契约检查 [qualified_on_main / planned_gap：15 类内联卡片全路径 E2E]
│   ├── L2 J04：同一 (Goal, Agent) 原会话快车道日常闲聊 + 慢车道受管 native_turn + 无阻塞 /stop [部分就绪：qualified_on_main + planned_gap]
│   │   ├── L3 产品不变量：前台对话绝不死锁后台 native_turn；/stop 即时阻断派发并围栏陈旧写回
│   │   ├── L3 共享引用：-> SYS-1, SYS-2, SYS-3, SYS-4, SYS-7
│   │   └── L4 叶节点：Turn 恢复 TLA+/File/SQLite 套件 + 双车道停止围栏探针 [qualified_on_main / planned_gap：打包 UI 联合回放]
│   └── L2 J05：独立 Origin CSP 沙盒 HTML 战报审阅（零读侧变更）+ 六元组 Explore 多臂对比 [部分就绪：qualified_on_main + planned_gap]
│       ├── L3 产品不变量：隔离 Origin 与严格 CSP 阻断凭据与 DOM 外泄；只读 Explore 完整保留各实验臂血缘
│       ├── L3 共享引用：-> SYS-1, SYS-4, SYS-6
│       └── L4 叶节点：CSP 边界与 Explore 六元组 schema／读回检查 [qualified_on_main / planned_gap：浏览器沙盒视觉门禁]
│
├── L1 领域 3：Lark / Feishu Collaboration（飞书深度协作）
│   ├── L2 J06：仓外 lark-bridge 回环连接与双端已确认 listening 对比未确认状态的对等一致 [qualified_on_main / planned_gap：打包桌面端对等]
│   │   ├── L3 产品不变量：已配置 != listening；Workbench 与飞书对已确认监听与未确认状态展示严格一致（PR 9899）
│   │   ├── L3 共享引用：-> SYS-1, SYS-6, SYS-8
│   │   └── L4 叶节点：test_nextgen_lark_chat_contract_tree.py + 回环桥接就绪探针
│   ├── L2 J07：三级群绑定、扁平主群三点低噪发声纪律与双 @ 活跃 worker 防重 [部分就绪：qualified_on_main + planned_gap]
│   │   ├── L3 产品不变量：主群／话题／私聊路由隔离（PR 10072）；主群仅在三类关键节点发声；双 @ 同一活跃链路单次派发防重
│   │   ├── L3 共享引用：-> SYS-1, SYS-2, SYS-4, SYS-7
│   │   └── L4 叶节点：飞书群绑定与双 @ 防重契约测试 [qualified_on_main / planned_gap：多 Bot 实时群回放]
│   └── L2 J08：运行中纠偏、一次性认领卡片门禁与归档后精确受众原路回传 [部分就绪：qualified_on_main + planned_gap]
│       ├── L3 产品不变量：回调认领令牌单次消费；会话归档或切换后仍向精确获准受众原路回传结果
│       ├── L3 共享引用：-> SYS-2, SYS-3, SYS-4, SYS-6
│       └── L4 叶节点：OperationDeliveryJournalRoute.lean + 回调幂等与原路回传检查
│
├── L1 领域 4：Global Steward（全局管家，DOM-D）
│   ├── L2 J09：跨 Goal 真实分诊（区分 user_gate / user_action / agent_work / 未核实依赖）+ 最多 32 路独立 (goal_id, agent_id) context_handoff 派发 [qualified_on_main]
│   │   ├── L3 产品不变量：陈旧 Todo 绝不伪造催审／催合请求；按接收方独立生成作用域简报与回执（不凭单路回复推断整批完成）
│   │   ├── L3 子系统分支：-> S1..S6（PR 10290 管家无损快照／完成后增量／源绑定／not_read／样板去重／Token 棘轮）[qualified_on_main]
│   │   ├── L3 共享引用：-> SYS-1, SYS-4, SYS-6, SYS-7
│   │   └── L4 叶节点：Steward*.lean（PR 9546；PR 9548 为 candidate_in_review）+ test_nextgen_delegation_replan_tree.py + test_steward_token_efficiency_verify_tree.py + PR 10276 预留绑定
│   └── L2 J10：零消耗静默 continuous_monitor、[window_start, window_end) 周期战报对账与多账号资格／跨 Bot 循环熔断 [部分就绪：qualified_on_main + planned_gap]
│       ├── L3 产品不变量：静默监控消耗 0 模型额度；带时区左闭右开分页绑定 expected_source_revision；免费降级账号与循环互 @ 自动熔断
│       ├── L3 子系统分支：-> S1, S2, S4, S5, S6（PR 10290）[qualified_on_main]
│       ├── L3 共享引用：-> SYS-3, SYS-4, SYS-7, SYS-8
│       └── L4 叶节点：MonitorPollSuccessorIdentity.lean + PR 9525 节拍证明 + PR 10267 订阅资格健康检查 + PR 10276 预留绑定 + P1-2 熔断规范 [planned_gap：完整 USD／跳数熔断器]
│
└── L1 领域 5：长程效果 × 效率与 RSI 学术基准（DOM-E）
    ├── L2 B01（Tier-0 / Tier-1 微基准）：benchmark/microbench M1–M3 双模型“行为门控效率”探针（PR 9508, PR 10292）+ S6 [qualified_on_main]
    │   ├── L3 共享引用：-> SYS-1, SYS-2, SYS-3, SYS-4, SYS-5
    │   └── L4 叶节点：M1（--select 按需读取）、M2（VerifiedClose + Stage-then-Swap）、M3（认领／门禁／单次结算 + Stop-Hook 反事实对照）
    └── L2 B02（Tier-2 / Tier-3 长程 RSI 基准）：FrontierCS-2 / SForge / EdgeBench 与 Target-Yardstick-Stride 元决策 [部分就绪：qualified_on_main + planned_gap]
        ├── L3 共享引用：-> SYS-4, SYS-5, SYS-6, SYS-8
        └── L4 叶节点：<5% 控制面税审计、grow/switch/verify 元决策、留出集 Oracle 排序保真校准、tau_B(s; a, a_0, pi) 配对因果增益（Delta J > 0）
```

### 共享系统／内核不变量注册表（`SYS-1`–`SYS-8` Ref-DAG）

| 编号 | 共享内核不变量（通过 `invariant_refs` 引用） | 单一决策 owner 与权威边界 | 代表性最小反例与裁决证据 | `main` 当前成熟度 |
| --- | --- | --- | --- | --- |
| `SYS-1` | 单一纯 TypeScript 决策 owner 与 `File`/`SQLite`/`PostgreSQL` 事务 CAS 权威（禁止平行 Python 决策真相） | `effect_program.ts`、`AuthorityStore` CAS providers | `.py/.ts` 双生逻辑漂移或旧版本覆盖写入；由 `tests/control_plane_ts` 与 `test_verify_tree_release_invariants.py` 核验 | `qualified_on_main`（`File`/`SQLite`）；`planned_gap`（硬删 `47` 对双胞胎与全量 `PG` 矩阵） |
| `SYS-2` | 独占 `claim/lease` 归属与跨墙钟回拨／接管的 `lease_epoch` 代际围栏 | Coordination 租约 owner + `Deadline.lean`（[PR #9523](https://github.com/loopx-project/loopx/pull/9523)） | 租约转移后旧执行者迟到写回混入状态；由 `test_verify_tree_release_invariants.py` 中的 `lease_epoch` 围栏拒绝 | `qualified_on_main`（`File`/`SQLite`）；`planned_gap`（跨主机 `PG` 接管） |
| `SYS-3` | 仅一次幂等效果结算与响应丢失期间的 `prepared`／`ambiguous_commit` 显式保留 | `turn_driver/settlement.ts`、`settlement_provider.ts` | Provider 响应丢失诱发重复扣额或二次启动宿主；由 `TurnRecovery.tla` 与 `test_loopx_turn_settlement_recovery.py` 捕获 | `qualified_on_main`（`Turn` 有界上下文）；`planned_gap`（跨远端服务副作用） |
| `SYS-4` | 五态语义正交（`Todo != Turn != Goal != Fold != Delivery`）与同代 `VerifiedBasis`（`candidate_sha`、`acceptance_digest`、`verifier_version`）聚合 | `VerifiedClose`（[PR #9262](https://github.com/loopx-project/loopx/pull/9262)）、`Steward*.lean`（[PR #9546](https://github.com/loopx-project/loopx/pull/9546)） | 普通完成回执或跨代同总数分页（[PR #9548](https://github.com/loopx-project/loopx/pull/9548)）伪装成已核实验收结案 | `qualified_on_main`（核心规则）；`candidate_in_review`（[PR #9548](https://github.com/loopx-project/loopx/pull/9548)）；`planned_gap`（生产默认切换） |
| `SYS-5` | 父前缀逐字节一致的 KV-Cache 保序与 `VerifiedClose` + `Stage-then-Swap` 折叠门禁（陈旧／残缺／净收益为负时回退 `KeepRaw`） | `context_delivery.ts`（[PR #9947](https://github.com/loopx-project/loopx/pull/9947)）、`Stage-then-Swap`（[PR #9213](https://github.com/loopx-project/loopx/pull/9213)、[PR #9503](https://github.com/loopx-project/loopx/pull/9503)） | 回合中动态改写提示词击穿前缀缓存（未缓存输入暴涨 `+304.7%`）或丢失 `failure_facts`；由 M2 微基准与发布不变量套件核验 | `qualified_on_main`（TS 折叠单 owner 与 M2）；`planned_gap`（P1-1 全量移除动态拼接提示词） |
| `SYS-6` | 默认拒绝公私边界、精确受众 ACL、有界来源血缘检查（64-op／16 层／15 秒超时 fail-closed）与 BYOC 零外联隔离 | `delegation_result_use.ts`、`contract.py`（[PR #9848](https://github.com/loopx-project/loopx/pull/9848)）、BYOC 执行器（[PR #9570](https://github.com/loopx-project/loopx/pull/9570)） | 上游三跳失效产物或原始凭据泄漏至当前轮次／公开 PR；在 `LOOPX_BYOC_ZERO_EGRESS=1` 与血缘检查下 fail-closed 阻断 | `qualified_on_main`（血缘与公私门禁）；`planned_gap`（P2-2 普通 Turn 级 OS 沙盒） |
| `SYS-7` | 跨认领者公平的多 Agent 重规划活性且不陷入空转循环 | `summary_projection.ts`、`resume_planning.ts`、`replan_semantics.ts` | 全局展示上限 `8` 饿死第 `11` 位 peer，或等待 peer B 的无人认领积压误锁空闲 peer A；已在 `File` + `SQLite` 实机核验 | `qualified_on_main`（不变量 5–6）；`planned_gap`（解耦纯文本 `as_needed` Vision ACK 永久消音） |
| `SYS-8` | 执行服务就绪性严于进程存活 + 失控成本与跨 Bot 循环熔断 | `native_policy.ts`（[PR #10267](https://github.com/loopx-project/loopx/pull/10267)）、配额与委派熔断器（[Issue #9852](https://github.com/loopx-project/loopx/issues/9852) P1-2） | 过期降级为 `free` 计划的账号回报 `0%` 已用并黑洞吞噬流量，或多 Bot 互 `@` 无限循环；无额度 `free` 强制判为 `plan_ineligible` | `qualified_on_main`（订阅资格就绪性）；`planned_gap`（真实 USD／Token 硬账本与 DAG `max_hop_depth` 熔断） |

## 2. 微基准与长程效果 × 效率学术目标的深度融合

VerifyTree 在同一套聚合判定法则下同时治理**确定性行为安全／活性**与**科学长程效果 × 效率净增益**：

1. **Tier-0 / Tier-1 双模型微基准（[benchmark/microbench](../../../../../benchmark/microbench/README.md) `M1`–`M3`，[PR #9508](https://github.com/loopx-project/loopx/pull/9508)）：**
   - **M1（`context-read --select` 作用域按需读取）：** 选中可运行任务、保留高优阻塞 `P0` 可见性，并能凭稳定指针无损取回原文，同时压低首包上下文体积。
   - **M2（`VerifiedClose` + `Stage-then-Swap` 上下文压缩）：** 仅当全部必需叶回执匹配当前 `VerifiedBasis` 且实现净正 Token 节省时准入 `FoldToReceipt` / `EpochReset`，逐字保留 `failure_facts`、`open_obligations` 与对应 Todo ID，否则一律回退 `KeepRaw`。
   - **M3（`claim / gate / 幂等结算` + Stop-Hook 反事实对照）：** 验证门禁阻断未获准消耗、互斥认领防抢占、重放结算至多单次扣减，并与共享同一独立 verifier 的强 Stop-Hook 基线做配对对照。
   - **严格降级规则：** 在双模型矩阵（Codex GPT + DeepSeek Ark）中，只要 `Base` 或 `Head` 任一端有任一必需行为叶节点失败，所有 Token、延迟与成本差值一律自动降级为 `diagnostic_only`（仅供诊断），严禁导出提效结论。
2. **Tier-2 / Tier-3 长程 RSI 与元推理基准（`FrontierCS-2 / SForge / EdgeBench` 及 [Target/Yardstick/Stride 联合决策](../../target-yardstick-stride-decisions-v0.zh-CN.md)）：**
   VerifyTree 将长程自主演化反复出现的四类失败模式直接映射为可验证分支：
   - **失败模式 1 — 分母膨胀与控制面税失控（目标 `<5%`）：** 分项计量缓存命中与未缓存输入 Token、工具／RPC 往返及控制面自身开销，确保控制面税低于任务总预算的 `<5%` 并消除回合中前缀缓存抖动。
   - **失败模式 2 — 短视局部爬山停滞平台期：** 将显式 `Target / Yardstick / Stride`（`grow | switch | verify`）元决策绑定至停滞证据，驱动 Agent 在局部极值耗尽时切换结构路线或步长，而非在死胡同内反复微调。
   - **失败模式 3 — 非标量代理快尺（Proxy Yardstick）头部排序反转：** 在留出样本集上对照求解器写边界之外的权威 Oracle，持续校准非标量代理 Yardstick 的决策局部邻域保真度（见[长程评测研究计划](../../long-horizon-harness-benchmark-research-program-v0.zh-CN.md)）；一旦头部排序相关性跌破领域下界，立即将代理指标降级回 `advisory`。
   - **失败模式 4 — 确认截止期漏记账与破坏性覆盖在位最优产物：** 将最终权威验证的确认截止期（confirmation-deadline）开销完整计入单局预算，并通过同状态反事实沙盒分支 $\tau_B(s; a, a_0, \pi)$ 隔离评估候选变更，在证明配对因果净增益（$\Delta J > 0$）前严格保护在位已验证产物。

## 3. 工程化 TypeScript 表征（`loopx/control_plane/verify_tree/`）与机械反漂移门禁

扁平的 Python `pytest` 测试函数掩盖了“业务成果 -> 领域不变量 -> 最小反例”的层级关系，无法在编译期校验跨旅程 `SYS-*` 引用完整性，也容许并行分支随意新增未绑定的孤儿测试文件。因此，LoopX 在 `loopx/control_plane/verify_tree/` 中直接落地**可执行 TypeScript VerifyTree 主干与机械反漂移门禁（`qualified_on_main`）**，并向独立 `@loopx/verify-tree` 工作区拆包（`planned_gap`）收敛：

```typescript
export type VerifyTreeMaturity =
  | "qualified_on_main"
  | "candidate_in_review"
  | "planned_gap";

export type VerifyVerdict =
  | "passed"
  | "failed"
  | "evidence_unavailable"
  | "not_applicable";

export type LeafRunnerKind =
  | "tsc"
  | "lean4"
  | "tla"
  | "cli_blackbox"      // 通过 LOOPX_VERIFY_BIN 调用真实生产 CLI 入口
  | "workbench_e2e"
  | "paired_microbench"
  | "out_of_tree_oracle";

export interface VerifiedBasisSpec {
  readonly candidateSha: string;
  readonly acceptanceDigest: string;
  readonly verifierVersion: string;
}

export interface RootOutcomeNode {
  readonly kind: "root_outcome";
  readonly id: string;
  readonly statement: string;
  readonly metaInvariants: readonly ("M1" | "M2" | "M3")[];
  readonly domainIds: readonly string[];
}

export interface DomainNode {
  readonly kind: "domain";
  readonly id: string;
  readonly title: string;
  readonly journeyIds: readonly string[];
}

export interface ProductJourneyNode {
  readonly kind: "product_journey";
  readonly id: string; // 例如 "J01".."J10" 或垂直 RSI 业务旅程 ID
  readonly domainId: string;
  readonly outcome: string;
  readonly maturity: VerifyTreeMaturity;
  readonly productInvariantIds: readonly string[];
  readonly systemInvariantRefs: readonly string[]; // DAG 引用 -> "SYS-1".."SYS-8"
}

export interface InvariantNode {
  readonly kind: "invariant";
  readonly id: string; // 例如 "SYS-1".."SYS-8" 或领域专属合规不变量
  readonly scope: "system_shared" | "journey_local" | "domain_compliance";
  readonly ownerContract: string;
  readonly predicateSummary: string;
  readonly counterexampleTraceRef: string;
  readonly maturity: VerifyTreeMaturity;
  readonly requiredLeafIds: readonly string[];
}

export interface VerifierLeafNode {
  readonly kind: "verifier_leaf";
  readonly id: string;
  readonly runner: LeafRunnerKind;
  readonly entrypoint: string;
  readonly requiredForAcceptance: boolean;
  readonly writeBoundaryIsolated: boolean;
  readonly maturity: VerifyTreeMaturity;
}

export type VerifyTreeNode =
  | RootOutcomeNode
  | DomainNode
  | ProductJourneyNode
  | InvariantNode
  | VerifierLeafNode;

export interface DomainVerifyTreePack {
  readonly packId: string; // Pack 0 为 "loopx-self-host"，或客户 BYOC 垂直领域包 ID
  readonly packVersion: string;
  readonly zeroEgressRequired: boolean; // 通过 LOOPX_BYOC_ZERO_EGRESS=1 强制执行
  readonly root: RootOutcomeNode;
  readonly domains: readonly DomainNode[];
  readonly journeys: readonly ProductJourneyNode[];
  readonly invariants: readonly InvariantNode[];
  readonly leaves: readonly VerifierLeafNode[];
}
```

### 编译期图完整性校验与单源四路投影

1. **编译期与图加载期不变量：** `@loopx/verify-tree` 对可辨识联合节点做穷尽类型检查，校验节点 ID 全局唯一、所有 `systemInvariantRefs` 与 `requiredLeafIds` 引用目标存在、Ref-DAG 无环、裁决型叶节点满足 `writeBoundaryIsolated === true`，以及绑定同一 `VerifiedBasisSpec` 的四值裁决聚合（`passed | failed | evidence_unavailable | not_applicable`）。
2. **单一声明源驱动四路投影（`planned_gap` 目标能力）：**
   - **CLI 与双层 CI 执行器（[Issue #9852](https://github.com/loopx-project/loopx/issues/9852) P0-3）：** 自动切分 `<5–8m` 轻量 PR 确定性叶节点与 `<40m` Nightly 全量后端／回放矩阵，同时保持 `wait_for_ci=false` 本地优先验收纪律。
   - **自动生成 Onboarding 与用例文档：** 从 `J01`–`J10` 及 `DomainVerifyTreePack` 元数据直接渲染能力矩阵、成熟度徽章与可复跑验证命令，消除手工文档漂移。
   - **Workbench 交互式 VerifyTree 视图：** 在 `apps/workbench` 中实时投影叶节点回执、`KeepRaw` 对比 `FoldToReceipt` 判定原因以及反事实证据谱系。
   - **Loop 3 架构减法门禁：** 在删除遗留 Python 双胞胎模块、RPC 薄包装或旧 `dashboard` 页面之前，冻结必需叶节点集合与 `M1`–`M3` 配对基线。
3. **公开 L0/L1 Python 验证套件的过渡期定位：** 公开仓库 [tests/verify_tree/](../../../../../tests/verify_tree/) 中的 7 项 L0/L1 套件（`test_nextgen_portable_contract_tree.py`、`test_nextgen_cli_entrypoint_tree.py`、`test_nextgen_quota_settlement_tree.py`、`test_nextgen_turn_driver_executor_tree.py`、`test_nextgen_context_delivery_tree.py`、`test_nextgen_coordination_hooks_tree.py`、`test_nextgen_projection_output_budget_tree.py`）与 [test_verify_tree_release_invariants.py](../../../../../tests/control_plane/test_verify_tree_release_invariants.py) 属于**现役公开黑盒叶节点探针**（在其已覆盖的 File/SQLite 与契约范围内为 `qualified_on_main`）；高密度 L2/L3 套件通过 `externalPackBindings` 迁移至私有仓库 `loopx-project/loopx-verify-trees`（`loopx-core-deep`，禁止使用 Git Submodule）。

## 4. 领域无关核心引擎、三层公私分布与可插拔垂直 RSI `DomainVerifyTreePack`

将**领域无关的 VerifyTree 核心引擎**与可插拔 **`DomainVerifyTreePack`** 及可选 **`externalPackBindings`** 解耦，使 LoopX 能以同一套严密机制同时治理公开 L0/L1、私有 L2/L3 深度包与垂直行业 RSI 客户落地，且零污染核心包与开源克隆体验：

- **Pack 0（`loopx-self-host` 自举包，公开 L0/L1）：** 注册 LoopX 自身的 4 大产品领域、人工定义的 Top-10 核心旅程（`J01`–`J10`）、8 条共享内核不变量（`SYS-1`–`SYS-8`）、`M1`–`M3` 微基准、`FrontierCS-2 / SForge / EdgeBench` 长程基准及 7 项公开 L0/L1 套件。
- **外置私有包（`externalPackBindings`，例如位于 `loopx-project/loopx-verify-trees`、`L2_private_deep` 层级的 `loopx-core-deep`，禁止 Git Submodule）：** 通过固定 `pinned_revision`、`manifest_sha256` 与 `mount_env_var`（`LOOPX_PRIVATE_VERIFY_TREES_DIR`）绑定已迁移的 11 项 L2 套件。未挂载贡献者返回显式 `skipped_unmounted_public_contributor` 且公开门禁 `ok: true`（严禁伪报 `passed`）；已挂载检出则强校验 git `HEAD` 与清单 SHA-256，不匹配即 fail-closed。
- **垂直 RSI 客户领域包（通过 [PR #9570](https://github.com/loopx-project/loopx/pull/9570) `LOOPX_BYOC_ZERO_EGRESS=1` 实现 BYOC 隔离）：** 面向垂直行业的长程 RSI 部署——例如量化因子与策略研究、系统与 GPU 算子内核优化、EDA／硬件形式化验证、以及企业数字员工合规业务流——在仓外挂载各自的 `DomainVerifyTreePack`，自主声明：
  1. 领域北极星业务成果与关键作业旅程；
  2. 领域硬性风控、物理定律或合规不变量（`scope: "domain_compliance"`）；
  3. 挂载于求解 Agent 可写目录之外的树外权威 Oracle（`runner: "out_of_tree_oracle"`）；以及
  4. 在留出集上相对权威 Oracle 持续校准局部邻域排序保真度的非标量快速代理 Yardstick。

在 `LOOPX_BYOC_ZERO_EGRESS=1` 零外联保证下，垂直领域包直接复用 LoopX 的 `SYS-1`–`SYS-8` 控制底座、`Target/Yardstick/Stride` 双层 RSI 演化闭环、`VerifiedClose` 保前缀缓存上下文压缩与 Workbench VerifyTree 可视化巡检，而 `loopx-core` 不写入任何客户专有评分逻辑、私有数据或业务凭据。

## 5. 显式交付成熟度边界

| 表面／资产 | 成熟度状态 | 已核实范围与剩余出口条件 |
| --- | --- | --- |
| 可执行 TypeScript VerifyTree 主干与机械反漂移门禁（`loopx/control_plane/verify_tree/types.ts`、`pack_loopx.ts`、`drift_guard.ts`、`index.ts`、`examples/control_plane/verify-tree-drift-smoke.py`）、`SYS-1`–`SYS-8` 核心 File/SQLite 发布不变量、管家 `S1`–`S6` VerifyTree（[PR #10290](https://github.com/loopx-project/loopx/pull/10290)）、Wave 2 管家黑盒契约树（[PR #10276](https://github.com/loopx-project/loopx/pull/10276)，经 `externalPackBindings` 迁入 `loopx-core-deep`）、Lean 4 `regression/*.lean`（[PR #9523](https://github.com/loopx-project/loopx/pull/9523)、[PR #9525](https://github.com/loopx-project/loopx/pull/9525)、[PR #9546](https://github.com/loopx-project/loopx/pull/9546)、[PR #9805](https://github.com/loopx-project/loopx/pull/9805)、[PR #9813](https://github.com/loopx-project/loopx/pull/9813)）、Turn TLA+ 模型、`B01` M1–M3 微基准（[PR #9508](https://github.com/loopx-project/loopx/pull/9508)、[PR #10292](https://github.com/loopx-project/loopx/pull/10292)）、BYOC 验证器隔离（[PR #9570](https://github.com/loopx-project/loopx/pull/9570)）、TS 折叠单 owner 收敛（[PR #9947](https://github.com/loopx-project/loopx/pull/9947)）、订阅资格健康门禁（[PR #10267](https://github.com/loopx-project/loopx/pull/10267)）及已绑定公开 L0/L1 `tests/verify_tree/*.py` 桥接探针 | `qualified_on_main` | 当前 `main` 可直接复跑验证；`drift_guard.ts` 对孤儿 `tests/verify_tree/*.py`、`ledger/verify-tree-v0/*.md`、叶节点生命周期冲突、已挂载 `externalPackBindings` 版本／哈希不匹配与双语 RFC 节点 ID 漂移一律 fail-closed 拦截 |
| 开放 PR 反漂移观察项：跨代同总数分页反例（[PR #9548](https://github.com/loopx-project/loopx/pull/9548)）、历史工作集与 DSH 恢复增量对齐（[PR #10261](https://github.com/loopx-project/loopx/pull/10261)、[PR #10270](https://github.com/loopx-project/loopx/pull/10270)）、OAR 会话策略与多路分帧加固（[PR #10275](https://github.com/loopx-project/loopx/pull/10275)、[PR #10277](https://github.com/loopx-project/loopx/pull/10277)）、协调／重规划／配额／资源余量探针与核心技能对抗透镜切片（[PR #10247](https://github.com/loopx-project/loopx/pull/10247)、[PR #10249](https://github.com/loopx-project/loopx/pull/10249)、[PR #10259](https://github.com/loopx-project/loopx/pull/10259)、[PR #10284](https://github.com/loopx-project/loopx/pull/10284)、[PR #10289](https://github.com/loopx-project/loopx/pull/10289)、[PR #10291](https://github.com/loopx-project/loopx/pull/10291)） | `candidate_in_review` | 在 `pack_loopx.ts` 中显式登记，`pending_pr_reservation` 路径合入时自动晋升绑定，且不将未合入分支伪报为 `main` 已生效行为 |
| 独立 `@loopx/verify-tree` 工作区拆包、单源自动生成 Onboarding／用例文档、Workbench 交互式 VerifyTree 面板、Loop 3 自动执行器投影、`J01`–`J10` 全量打包 UI/Lark E2E 叶节点、生产环境默认切换 `VerifiedClose` 实时折叠、PostgreSQL 全量恢复矩阵及 P1-2 真实 USD／跳数熔断器 | `planned_gap` | 目标架构与契约已在 `verify-tree-v0` 及本账本中明确定义；严禁声称为 `main` 现行默认实现 |
