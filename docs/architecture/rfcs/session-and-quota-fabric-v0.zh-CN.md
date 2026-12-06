# RFC：面向单一工作台收敛的 L0 会话与额度底座（v0）

- **RFC 状态：** 已被替代
- **替代 / 关闭：** 无
- **被替代为：** [Issue #9852](https://github.com/loopx-project/loopx/issues/9852) — P0-1 单栈工作台收敛
- **交付成熟度：** Partial；M0 阶段 L0 契约增量已合入并保留复用，前端收敛方向已被 Issue #9852 P0-1 单栈收敛替代。
- **作者 / 负责人：** 架构收敛工作组；控制面归属、包边界及合并授权归属 LoopX 维护者
- **创建日期：** 2026-11-17
- **最近规范性修订：** 2026-12-02
- **实现基线：** 已合入 M0 L0 契约增量基线为 `45c015ffd9`；本次 P0-1 替代修订基线为 `a49c9a084`
- **相关契约：**
  [管家统一入口](steward-unified-entry-v0.zh-CN.md)、
  [Agent 会话执行模式](agent-session-execution-modes-v0.zh-CN.md)、
  [桌面执行前端](desktop-execution-frontends-v0.zh-CN.md)、
  [单属主本地守护进程](single-owner-local-daemon-v0.md)、
  [Monorepo 分发拆分](monorepo-distribution-split-v0.zh-CN.md)、
  [整体路线图](loopx-overall-roadmap-v0.zh-CN.md)、
  [状态数据契约](../../status-data-contract.md)、
  [计算额度分配](../../quota-allocation.md)、
  [设计系统](../../development/design.md)
- **语言镜像：** [English](session-and-quota-fabric-v0.md)

## 文档地图与维护契约

本 RFC 状态为**已被替代**，由 [Issue #9852](https://github.com/loopx-project/loopx/issues/9852) P0-1 单栈收敛替代。下文“替代说明与 P0-1 单栈收敛范围”界定保留复用的 L0 契约边界、已被替代的前端收敛条款以及 P0-1 分期范围与 V1 验收标准。第 1–10 节保留仍在生效的 L0 契约与安全不变量，并标注不再适用的原前端壳层条款；第 11–12 节保留历史里程碑与待决记录。附录之前不允许出现带日期的交付标题；历史检查点统一记入 [`ledger/`](ledger/README.zh-CN.md)。本中文版与 [英文原版](./session-and-quota-fabric-v0.md) 针对全部规范性条款保持严格语义镜像。

## 替代说明与 P0-1 单栈收敛范围

### 替代边界与保留复用的 L0 契约

1. **被替代的前端收敛方向。** 本 RFC 原先确立的“以 `apps/presentation/dashboard` 为唯一前端入口并否决 `apps/workbench`”的前端收敛方向，已被 **[Issue #9852](https://github.com/loopx-project/loopx/issues/9852) P0-1 单栈收敛**替代。P0-1 确立 `apps/workbench` 常驻 TypeScript Daemon 与统一 React Web 前端作为唯一的本地交互与控制面宿主。
2. **保留复用的 L0 契约与安全不变量。** M0 阶段已落地的 L0 控制面原语与安全边界全部保留并在 `apps/workbench` 体系下继续复用：
   - **L0 契约模块：** [`session_quota_fabric_contract.ts`](../../../loopx/control_plane/collaboration/session_quota_fabric_contract.ts) 与 [`session_quota_fabric.ts`](../../../loopx/control_plane/collaboration/session_quota_fabric.ts) 中的类型化编解码、目录投影与交接评估逻辑，以及 `effect_runtime_handlers.ts` 注册项、可选 `ssh_host_catalog_v0` 观测透传与 `vocabulary_v0.json` 词表登记。
   - **I1 — Core 单写者权威与 fail-closed SSH 目录校验：** 针对权威 `ssh_host_catalog_v0` 别名的 fail-closed SSH 目录校验，以及 `loopx-core` 对 Goal、Todo、claim、lease、quota、Turn 与 Gate 状态的唯一写入权。
   - **I2 — 不透明 `profile_id` 隐私边界：** 不透明 `profile_id` 标识及 `assertPublicSafeFabricText` 公开安全文本校验。
   - **I3–I5 — 共享 Gate、Turn/租约围栏与关闭态对等：** 共享 Gate 确认机制、禁止隐式切换 `attached_host` 与 `managed_runtime` 执行模式的 Turn 与租约围栏，以及关闭态逐字节对等与 `unknown` 额度保护。

### P0-1 单栈收敛分期范围与 V1 验收标准

| 阶段 | 优先级 | 收敛范围 |
| --- | --- | --- |
| **V1 地基必融** | P0 | 1. **Todo 完整读写与治理：** 完整覆盖创建、认领、修改与阻断恢复、Todo Inspector、已完成历史搜索及 `DeliveryWorkMap`。<br>2. **全量 `TypedActions` 统一审批卡：** 将全部 15 类 `TypedActions` 接入单栏 `StewardInlineCards`，并支持 HTTP `409` 过期版本重生成。<br>3. **控制面通信、生命周期与建目标放开：** 打通代理端口与 `status_server` 4 组独占接口，实现 `loopx workbench start` 与 Core 生命周期联动，移除 `ext-loopx` 中硬编码的 `1.4.2` 版本锁，放开创建 Goal 时的 `--scan-path` 与 4-agent 限制。<br>4. **双轨账本统一展示与单属主升级：** 在 Steward S1–S3 之上统一展示 `steward_tasks` 与 Core `Goals/Todos` 双轨账本，并提供单向显式升级能力，严格对齐 [`steward-unified-entry-v0.zh-CN.md` §5.6](steward-unified-entry-v0.zh-CN.md#56-渐进升级到-loopx-长期目标推进) 的单属主围栏。 |
| **二期** | P1 | Research、Explore 与轨迹深挖；交付审阅与定期汇报；Goal 级治理设置；Lark 三套通道收口。 |
| **后续** | P2 | Benchmark 与 Frontstage 工具；C2 退役 4 个 Python `ThreadingHTTPServer`；C4 瘦身 Tauri Desktop。 |

**V1 验收标准：** 仅开启 `apps/workbench` 即可完成日常 Goal 的建、看、批、改闭环。旧 `apps/presentation/dashboard` 向 `apps/workbench` 的逐模块六切片融合矩阵（`F1`–`F6`）、明确退役的三类历史包袱，以及五条数字员工端到端路径与六种人机交互场景跟踪见 [数字员工工作台、前端底座融合与飞书协作全景路线图](../../product/roadmaps/digital-worker-workbench-feishu-paths.zh-CN.md)（严格区分已合入基线如 [#9891](https://github.com/loopx-project/loopx/pull/9891)、[#9892](https://github.com/loopx-project/loopx/pull/9892)、[#9955](https://github.com/loopx-project/loopx/pull/9955)、[#10045](https://github.com/loopx-project/loopx/pull/10045)、[#10072](https://github.com/loopx-project/loopx/pull/10072) 与在审候选切片）。

---

## 1. 决策摘要

1. **新增或收敛的权威边界。** 将多主机 SSH 就绪观测（`session_fabric_ssh_observation_v0`）、不透明 profile 额度窗口观测（`session_quota_window_observation_v0`）及围栏约束的交接评估（`governed_session_handover_proposal_v0`）抽离为独立的 L0 控制面契约，实现位于 [`session_quota_fabric.ts`](../../../loopx/control_plane/collaboration/session_quota_fabric.ts)，可跨宿主独立复用。
2. **保持不变的边界。** `loopx-core` 继续唯一拥有 Goal、Todo、claim、lease、quota、Turn 与 Gate 状态写入权；`ssh_host_catalog_v0` 继续是权威 SSH 主机别名目录。原先将 `apps/presentation/dashboard` 指定为唯一官方前端入口的条款已被 Issue #9852 P0-1 单栈收敛替代，前端入口收敛至 `apps/workbench`。
3. **默认与开启边界。** 未启用 L0 观测时保持逐字节对等：`ssh_host_catalog_v0` 仍仅输出 `{ alias }`；额度状态为 `unknown`、或未通过 Turn/租约围栏及共享 Gate 确认时绝不自动切换执行者。
4. **核心安全与前端收敛约束。** 原先否决 `apps/workbench`、要求全部嵌入 `apps/presentation/dashboard` 的前端壳层约束已被 Issue #9852 P0-1 单栈收敛替代，本地交互与控制面统一收敛至 `apps/workbench` 常驻 TypeScript Daemon 与统一 React Web 前端。单写者权威约束继续生效：任何守护进程均不得复制 Core 的 Goal/Todo 写入权，`steward_tasks` 向 Core `Goals/Todos` 的单向升级严格遵守 [`steward-unified-entry-v0.zh-CN.md` §5.6](steward-unified-entry-v0.zh-CN.md#56-渐进升级到-loopx-长期目标推进) 的单属主围栏。
5. **本 RFC 暂未批准的事项。** 不批准自动迁移凭据、隐式切换 `attached_host` <-> `managed_runtime` 模式、与 Core 并行的 Node Todo 写入权威，或未知/失败额度窗口触发自动扣额与切换。

## 2. 问题与动机

Calli/LooChat 系列 PR（#8778、#8782–#8784、#8843）反映出统一接入本地与 SSH 远端多 CLI 会话及额度感知切换的真实需求。M0 切片先行将 L0 主机、会话与额度底座与上层前端解耦，使可独立测试的控制面契约得以在前端壳层定型前先合入主干。原动机部分中以 `apps/presentation/dashboard` 作为唯一前端壳层的结论已被 [Issue #9852](https://github.com/loopx-project/loopx/issues/9852) P0-1 单栈收敛替代，以下五条 L0 不变量在 `apps/workbench` 与 Core 体系下继续有效。

### 不变量

- **I1 单一主机与任务权威。** Goal/Todo/租约/Gate 状态仅由 `loopx-core` 写入；SSH 主机身份仅归 `ssh_host_catalog_v0` 所有。针对未在 `ssh_host_catalog_v0` 注册别名的 L0 观测一律 fail-closed 拒绝。
- **I2 不透明额度隐私边界。** 额度窗口观测只承载不透明 `profile_id`，严禁包含邮箱、密钥、Bearer Token 或本机私人路径。
- **I3 共享 Gate 单一确认。** 当 `ask_before_switch=true` 时，交接请求只产出共享 Inbox/Gate 投影上的 `user_gate_required`，绝不另建弹窗权威。
- **I4 跨越交接的 Turn 与租约围栏。** 交接不得隐式改变 `attached_host` / `managed_runtime` 执行模式；必须同时满足 `current_turn_fenced=true` 与 `previous_lease_released=true` 才允许新 profile 申请租约。
- **I5 关闭态严格对等。** 无 L0 观测时 `ssh_host_catalog_v0` 输出与现有基线完全一致；`unknown` 额度窗口始终输出 `no_handover_needed`。

## 3. 范围与非目标

### 范围内

- 保留：在 `loopx/control_plane/collaboration/session_quota_fabric.ts` 落地零 I/O 的 TypeScript L0 类型化编解码、投影与交接评估契约。
- 已替代：原先将多主机、会话与分诊界面限定嵌入 `apps/presentation/dashboard` 的前端收敛规则，已被 [Issue #9852](https://github.com/loopx-project/loopx/issues/9852) P0-1 单栈收敛替代，前端入口统一收敛至 `apps/workbench`。

### 非目标

- 已替代：原先排斥 `apps/workbench/` 的条目已被 Issue #9852 P0-1 单栈收敛替代；P0-1 确立 `apps/workbench` 为唯一本地交互与控制面宿主，同时保持 Core 对 `Goals/Todos` 的单写者权威。
- 保留：在 M0 L0 契约切片内绕过 `loopx/presentation/codex_attached_api.py` 所有权边界或直接内置常驻 OpenSSH 子进程监督器，继续不属于本切片范围。

## 4. 现行系统契约（基线 `45c015ffd9`）与 M0 增量

- **改动前基线（`45c015ffd9`）：**
  - [`ssh_host_catalog.py`](../../../loopx/control_plane/status/ssh_host_catalog.py) 在 `/ssh-hosts` 返回 `{ ok: true, schema_version: "ssh_host_catalog_v0", hosts: [{ alias }] }`。
  - [`ssh-host-catalog.ts`](../../../apps/presentation/dashboard/src/data/ssh-host-catalog.ts) 解析 `ssh_host_catalog_v0` 安全别名（`^[A-Za-z0-9][A-Za-z0-9._-]{0,254}$`），并调用 `/api/ssh-source/ensure`、`/api/ssh-source/goal-lifecycle`。
  - [`codex_attached_api.py`](../../../loopx/presentation/codex_attached_api.py) 在 `bound_conversations()` 过滤 `host_surface == "codex-app"`；[`attached-agent-conversations.tsx`](../../../apps/presentation/dashboard/src/features/personal-workspace/attached-agent-conversations.tsx) 与 [`goal-agent-work-page.tsx`](../../../apps/presentation/dashboard/src/features/personal-workspace/goal-agent-work-page.tsx) 在同一 Goal 视图下承接挂接会话与托管会话。
  - [`chat_store.py`](../../../loopx/chat_store.py) 拥有权威的 `managed_runtime` 与 `attached_host` 会话执行模式。
- **M0 L0 契约增量（由本 RFC 切片新增引入）：**
  - 新增 [`session_quota_fabric_contract.ts`](../../../loopx/control_plane/collaboration/session_quota_fabric_contract.ts) 与 [`session_quota_fabric.ts`](../../../loopx/control_plane/collaboration/session_quota_fabric.ts)，提供严格解码、增量目录合并与交接守卫判断，注册至 `effect_runtime_handlers.ts`（`collaboration.session_fabric.project_ssh_host_catalog`、`collaboration.session_fabric.evaluate_governed_session_handover`）并纳入 [`vocabulary_v0.json`](../../../loopx/semantics/vocabulary_v0.json)（复用 `loopx/chat_store.py` 拥有的权威 `CHAT_SESSION_MODES`）。
  - 扩展 [`ssh_host_catalog.py`](../../../loopx/control_plane/status/ssh_host_catalog.py)（`project_ssh_host_catalog` / 可选 `observations`）与 [`ssh-host-catalog.ts`](../../../apps/presentation/dashboard/src/data/ssh-host-catalog.ts)（`isSafeHostAlias`、`decodeSshHostObservationWith`），在存在观测时保留经校验的 `observation`，在默认无观测传入时保持 `/ssh-hosts` 输出与合法别名接受范围与基线 `45c015ffd9` 逐字节一致。

## 5. 目标架构

### 所有权与权威分工

| 层级 | 唯一负责人 | 契约 / 接入点 |
| --- | --- | --- |
| L0 SSH 与额度观测 | 实现 `session_quota_fabric.ts` 的可选宿主 Provider | 产出 `session_fabric_ssh_observation_v0` 与 `session_quota_window_observation_v0` |
| L1 任务、额度与交接围栏 | `loopx-core`（`control_plane/collaboration/`、`quota/`） | 通过 `evaluateGovernedSessionHandover` 校验并结合租约/Turn 围栏执行 |
| L1/L2 挂接接口泛化 | [`codex_attached_api.py`](../../../loopx/presentation/codex_attached_api.py) 后续切片 | 按已注册 `host_surface` 能力泛化，替代硬编码 `"codex-app"` |
| L3 单栈工作台宿主 | Issue #9852 P0-1 下的 `apps/workbench`，替代原 `apps/presentation/dashboard` | 常驻 TypeScript Daemon 与统一 React Web 前端，承接机器切换、会话时间线、额度指示、`StewardInlineCards` 与 Todo/Goal 治理界面 |

### 状态模型与 Schema

1. `session_fabric_ssh_observation_v0`：校验 `alias`、`connection_state`（`connected | degraded | disconnected | unknown`）、`failure_code`（严格限定 Calli 已验证的 7 个失败码 `no_ssh | host_key | auth | unreachable | ssh_failed | daemon_missing | forward_denied`，仅在 `degraded | disconnected` 时必填，其余状态必须为 `null`）、`checked_at` 与 `tunnel_latency_ms`。`projectSshHostCatalogPayload` 严格沿 `isSafeHostAlias`（`SAFE_HOST_ALIAS`）校验权威 `configured_aliases` 目录条目，仅向已知别名增量附加经校验的 `observation`，无观测条目保持纯 `{ alias }`。
2. `session_quota_window_observation_v0`：校验不透明 `profile_id`（拒绝 `@`、`/`、私人路径及边界锚定凭据前缀 `sk-...`、`ghp_...`、`github_pat_...`、`Bearer ...`）、`availability`（`available | near_limit | exhausted | unknown`）、`used_ratio`（`unknown` 时强制为 `null`，其余必须在 `[0, 1]`）、`resets_at` 与 `eligible_models`，并仅对 `near_limit` 与 `exhausted` 置 `handover_eligible=true`。
3. `governed_session_handover_proposal_v0`：禁止跨执行模式切换（`from_session_mode !== to_session_mode`）与同 profile 切换；当 `!observation.handover_eligible`（`unknown` 或 `available`）或 `near_limit` 低于 `threshold_ratio` 时返回 `no_handover_needed`，`exhausted` 无论 `used_ratio` 均进入交接门控；开启询问时返回 `user_gate_required`，围栏或租约释放未完成时返回 `await_turn_fence`，仅当全部前置成立时返回 `ready_for_lease_reacquisition`。

## 6. 备选方案与架构取舍

以下记录 #8778、#8782–#8784 与 #8843 阶段的历史方案评估及 P0-1 替代后的现行处置：

| 方案 | 历史 M0 结论 | 现行处置 | 架构权衡 |
| --- | --- | --- | --- |
| A. 仅在既有视图零散打补丁 | 拒绝 | 保持拒绝 | SSH 错误码与额度阈值逻辑散落在各钩子中，缺乏统一契约 |
| B. 独立 L0 会话与额度底座 + 嵌入 `apps/presentation/dashboard` | 选定 | 保留 L0 底座；嵌入 `apps/presentation/dashboard` 的方向已被 Issue #9852 P0-1 替代 | 可先行交付可测的核心控制面契约，并跨宿主持续复用 |
| C. 收敛至 `apps/workbench` 常驻 TypeScript Daemon 与统一 React Web 前端 | M0 拒绝 | 在 Issue #9852 P0-1 下采纳，同时保持 Core 单写者权威 | 将日常 Goal 与会话操作收口至单一本地宿主，同时严守 Core Goal/Todo 写入权与 `steward-unified-entry-v0` §5.6 单属主升级围栏 |

## 7. 安全性、隐私与兼容性

- **关闭态对等：** 无 L0 观测传入时，`ssh_host_catalog_v0` 输出与 `ssh_host_catalog.py` 完全一致。
- **凭据与路径 fail-closed：** `session_quota_fabric_contract.ts` / `session_quota_fabric.ts` 按既有 `isSafeHostAlias`（`SAFE_HOST_ALIAS`）边界保留权威 `ssh_host_catalog_v0` 目录条目，并对新增观测、额度与交接字段应用 `assertPublicSafeFabricText`——在解码边界拒绝私人路径（`/Users/`、`/home/`、`/private/`、`~/`、`.ssh/`）及标识符边界锚定的凭据前缀（`sk-proj-...`、`sk-ant-...`、`sk_live_...`、`ghp_...`、`github_pat_...`、`Bearer ...`），同时正常放行 `desk-box`、`task-worker`、`disk-01`、`kiosk-2`、`lab.sk-integration`、`sk-integration` 等合法 OpenSSH 别名与标识。
- **未知与可用额度保护：** `unknown` 与 `available` 窗口强制 `handover_eligible=false` 与 `no_handover_needed`，而 `exhausted` 即使 `used_ratio < threshold_ratio` 仍保持交接资格。

## 8. 迁移与回滚

各个 L0 契约切片，包括 `session_quota_fabric.ts` 与可选 `ssh_host_catalog_v0` 观测透传，均为纯增量改动，无持久化迁移依赖，直接 `git revert` 即可完整回滚。前端收敛与旧服务退役按 [Issue #9852](https://github.com/loopx-project/loopx/issues/9852) P0-1 的 V1 P0、P1、P2 分期路线推进，不再向 `apps/presentation/dashboard` 新增面板。

## 9. 验证与验收

| 声明 | 验证命令 / 证据 | 验收标准 | 适用边界与未覆盖项 |
| --- | --- | --- | --- |
| 双语与 RFC 索引一致性 | `python3 scripts/check_rfc_bilingual.py` 与 `python3 scripts/generate_rfc_status_index.py --check` | 退出码 `0` | 不代表运行时逻辑 |
| L0 TypeScript 类型与摘要边界 | `npm run typecheck:control-plane` 与 `node --test tests/control_plane_ts/content_digest_single_owner.test.ts` | 退出码 `0` 且全通过 | 静态检查范围 |
| L0 编解码、关闭态对等、围栏与隐私反例 | `node --test tests/control_plane_ts/session_quota_fabric.test.ts` | 全部用例通过 | 单元测试范围；真实 SSH 进程监督归 M1/M2 |
| 语义词表无漂移与公开边界扫描 | `python3 examples/semantic-vocabulary-drift-smoke.py` 与 `loopx check` | 返回 `ok` | 不替代下游真实后端联调 |

## 10. 运维契约

SSH 或额度状态未知时绝不提升权限或触发后台切换；所有状态通过 `ssh_host_catalog_v0` 与 Goal 作用域投影只读暴露，非法输入稳定抛出类型化错误。

## 11. 规范性交付计划

历史 M0–M2 计划及与 P0-1 单栈收敛的替代对应关系如下：

| 里程碑 | 交付内容与现行状态 | 进入门禁 | 退出证据 | 回滚方式 |
| --- | --- | --- | --- | --- |
| **M0 收敛 RFC + L0 契约底座** | 已合入并保留：双语 RFC（`session-and-quota-fabric-v0`）+ `session_quota_fabric_contract.ts` / `session_quota_fabric.ts` + `effect_runtime_handlers.ts` 接入 + `ssh_host_catalog.py` / `ssh-host-catalog.ts` 透传 + `vocabulary_v0.json` 词表登记 | 已接受 M0 RFC + 改动前基线 `45c015ffd9` | `session_quota_fabric.test.ts`、`status-source-catalog-smoke.ts`、`test_status_server_ssh_hosts.py`、`docs-governance-smoke.py`、`test_semantic_vocabulary_drift.py` | 回滚登记与 L0 处理器 |
| **M1 挂接 API 泛化与主机 Provider** | 保留并复用 L0 契约：将 `codex_attached_api.py` `host_surface` 路由能力化并可选接入 `ssh_host_catalog_v0` 探活 | M0 合入 | 关闭态对等测试 + 7 种 SSH 失败码夹具测试 | 关闭 Provider 开关 |
| **M2 前端收敛与交接联调** | 已被 Issue #9852 P0-1 单栈收敛替代：原 `apps/presentation/dashboard` 嵌入方案由前文定义的 `apps/workbench` V1 P0 地基必融、二期 P1 与后续 P2 切片取代 | Issue #9852 P0-1 V1 P0 范围 | 仅开启 `apps/workbench` 即可完成日常 Goal 的建、看、批、改闭环 | 按单个 P0-1 切片回滚 |

## 12. 待决问题

| 编号 | 问题 | 负责人 | 推荐方案 | 依赖里程碑 |
| --- | --- | --- | --- | --- |
| D1 | `codex_attached_api.py` 对非 Codex `host_surface` 列表的泛化方式 | 维护者 | 从 Goal 已注册 `agent_capabilities` 的宿主面集合动态解析 | M1 |
| D2 | 额度交接 `ask_before_switch` 的默认策略 | 维护者 | 默认 `true`，经共享 Gate 与 `StewardInlineCards` 路由至 `user_gate_required`，经用户显式授权才开启围栏自动切换 | Issue #9852 P0-1 后续切片 |
