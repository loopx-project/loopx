# VerifyTree 检查点：多 Agent 重规划活性与执行就绪性（2026-12-06）

- **日期：** 2026-12-06
- **RFC：** [Verify Tree：面向语义状态机与系统演化的分层验证框架（v0）](../../verify-tree-v0.zh-CN.md)
- **语言镜像：** [English](2026-12-06-multi-agent-replan-liveness-verify-tree.md)
- **基线：** `b6ed93e6890db`（`origin/main`）

## 1. 保护的根目标结果

在共享多 Agent Goal 中，当空闲 peer 车道存在自己可恢复的 deferred Todo、未确认的目标／愿景缺口或待接续的工作转换时，控制面必须按规则唤醒并触发重规划；而当该车道确实持有自身的显式等待或防空转确认时，仍保持安静不空耗配额。本 Verify Tree 分支将反复出现的多 Agent 静默停摆事故沉淀为可验证不变量、最小反例、正例对照与面向下一次重写（Loop 3）的减法契约。

```text
根目标结果：多 Agent 面向目标的重规划活性（且不陷入空转循环）
├── 分支 1 [必选]：展示预算无关性（Deferred Resume 跨 Agent 公平保留）
│   ├── 单一 owner：summary_projection.ts::laneFairVisibility
│   │               + project_asset_todo_summary.py::_claimant_fair_bounded_dict_items
│   │               + resume_planning.ts::deferredVisibility
│   ├── 不变量：ready_by_agent[agent] > 0  ==>  current_agent_deferred_resume_count >= 1
│   ├── 最小反例：其他 peer 的 10+ 条就绪 deferred Todo 占满全局上限 8，排在第 11 位的 peer 被截为 0
│   └── 决定性证据：resume_planning.test.ts + test_project_asset_contract.py
│                   + test_verify_tree_release_invariants.py（File + SQLite）
├── 分支 2 [必选]：Blocked-Successor 等待的 Peer 车道隔离
│   ├── 单一 owner：resume_planning.ts::successorWaits
│   ├── 不变量：无人认领且等待 todo_done:<X>（其中 owner(X) != agent）的 Todo，
│   │           绝不能进入 blocked_successor_items 或把 agent 锁进 agent_scope_wait
│   ├── 正例对照：agent 显式认领（claimed_by == agent）等待 peer B 的 <X> 时保持有效等待；
│   │             单 Agent／等待 user_gate／无人认领或自有非阻塞前置保持原有安全等待
│   ├── 最小反例：历史无人认领 deferred Todo 等待 peer B 的任务，导致无关空闲 peer A 被误锁静默等待
│   └── 决定性证据：resume_planning.test.ts + test_verify_tree_release_invariants.py（File + SQLite）
├── 分支 3 [重写契约]：Vision ACK 防空转与未闭环愿景活性边界
│   ├── 单一 owner：replan_semantics.ts::acknowledgeVisionEvidence + replan_rules.py
│   ├── 保护的权衡：同时间戳 fresh_vision_path_outcome ACK 防止 as_needed 愿景陷入 3 分钟空转
│   ├── 最小反例：vision_patch_proposed + as_needed + 纯自然语言 replan_trigger_summary
│   │             + 同时间戳 fresh_vision_path_outcome ACK 会无限期消音 VISION_ACCEPTANCE_GAP，
│   │             直到另一条类型化触发器命中
│   └── Loop 3 重写门禁：将有界防空转冷却与永久缺口消音解耦；
│                        外部等待条件须绑定类型化可观测触发器，而非纯文字 trigger 摘要
└── 分支 4 [跨层就绪性]：执行层就绪性 ≠ 存活（账号订阅资格门禁）
    ├── 单一 owner：packages/loopx-codex-provider-routing/src/.../native_policy.ts + native_host.py
    ├── 不变量：plan_type == "free"（无付费余额）即便 used_percent == 0 也必须判为 plan_ineligible，
    │           绝不判为 available；被移出 policy.slots 的活动槽位须自动切离
    ├── 最小反例：过期降级为 free 的槽位回报 0% 已用，被误判 100% 空闲并永久锁死全部流量
    └── 决定性证据：packages/loopx-codex-provider-routing/smoke/native-policy.test.mjs
                    + test_plan_entitlement_health.py（PR #10267）
```

## 2. 新增的可执行跨状态机发布不变量

已在 [test_verify_tree_release_invariants.py](../../../../../tests/control_plane/test_verify_tree_release_invariants.py) 中接入（真实 `File` 与 `SQLite` 权威存储，零持久化 mock）：

1. **不变量 5 — 多 Agent Deferred Resume 展示预算无关性（`File` + `SQLite`）：**
   - **场景：** 其他 peer（`operations`、`value-scout`）占据前 10 条已到期 `resume_at` deferred Todo（超过全局展示上限 8），`agent-a` 自己的已到期 deferred Todo 排在第 11 位。
   - **生产 CLI 入口验证（`quota should-run --agent-id agent-a`）：** `deferred_work_counts.ready_by_agent["agent-a"] == 1`、`current_agent_deferred_resume_count == 1`、`effective_action == "successor_replan_required"` 且 `should_run is True`。
2. **不变量 6 — 跨 Peer 无人认领阻塞后继的车道隔离（`File` + `SQLite`）：**
   - **场景：** `value-scout` 持有 open 任务 `todo_peer_c1`，无人认领的 deferred Todo `todo_unclaimed_c4` 等待 `todo_done:todo_peer_c1`，`agent-a` 持有未确认的 `vision_acceptance_gap` 且名下无 open Todo。
   - **生产 CLI 入口验证（`quota should-run --agent-id agent-a`）：** `blocked_successor_wait_candidates == []`、`effective_action == "autonomous_replan_required"`、`should_run is True`，且 `autonomous_replan_obligation` 携带 `vision_acceptance_gap`。
   - **正例对照（TS 单测 `resume_planning.test.ts`）：** 当 `agent-a` 显式认领等待 `todo_peer_c1` 的后继任务时，`blocked_successor_items` 正确保留该等待。

尚未关闭的愿景在推进策略为 `as_needed` 或省略该策略，且缺少因果等待时，已接受的复查确认
自记录时间起保留一小时的复查窗口。显式 `repeat_until_closed` 继续沿用原有处理。调度可等到
窗口截止或更早的已知状态变化，未变的愿景在窗口内无需启动模型。
到期时，仍存在的缺口可以再次触发重规划。关联等待继续使用原条件，独立就绪的工作和更新
的证据可以提前进入调度。File 和 SQLite 从正常 Codex 入口覆盖到期前后、无关监控、精确等待
和原 Turn 重放。

## 3. 面向下一次重写（Loop 3）的减法验收契约

后续向单一 TypeScript 控制面核心推进减法与重写（Issue #9852 / Loop 3）时，任何候选实现在删除旧 Python 投影代码前，必须对冻结的 Verify Tree 守住以下 4 条硬约束：

1. **先按车道语义选人、再做展示裁剪：** 绝不能在单 Agent 准入或唤醒计算之前，把共享多 Agent 列表（`deferred_resume_candidates`、`claimed_*`、`resume_blocked_items`）按全局固定上限截断；展示裁剪只能在确保按车道完整或跨认领者公平保留（每个独立桶至少保留 1 条）之后进行。
2. **静默等待必须具备因果归属：** 仅当等待与当前 Agent 具备直接因果绑定（显式 `claimed_by == agent`，或无人认领且等待无人认领／user_gate／自有前置）时才允许进入 `agent_scope_wait`；等待其他 peer 任务的无人认领历史积压只作诊断可见性，绝不能成为其他空闲 peer 的静默等待依据。
3. **未闭环愿景的防空转与唤醒解耦：** 防空转冷却（anti-spin cooldown）与未闭环愿景的唤醒条件必须拆为独立维度；`as_needed` 愿景上纯自然语言的 `replan_trigger_summary` 不构成机读外部触发器，PR 合并／评审状态／回归巡检等外部条件必须绑定类型化可观测条件或 monitor。
4. **执行层就绪性严于进程存活：** 每个模型／账号／代理适配器都必须将进程或接口存活与服务就绪（订阅计划资格、策略池成员关系、代理链路可达性）分离，失格节点必须 fail-closed 并自动轮换，绝不能以“用量 0%”伪装成健康容量。
