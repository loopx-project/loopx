# Canonical 终结操作的审核与验证

在已显式晋升的本地 Goal 上，Agent 完成与 Monitor 停止现在复用 Todo 编辑、User
完成已有的审核恢复路径：预览绑定完整 provider revision 和注册摘要，保留同一个
operation identity，只有永久投影 outbox 确认当前显示后，Chat 才生成成功显示回执。

## 操作与恢复

CLI 完成后若响应丢失，重试时保留原完成标识：

```bash
loopx todo complete --goal-id example-goal --todo-id todo_work \
  --agent-id agent-a --completion-identity-key reviewed-result
loopx todo list --goal-id example-goal --todo-id todo_work
loopx todo project-markdown --goal-id example-goal --execute
```

确实不需要后继时才使用 `--no-follow-up`。重规划时，应对照原授权目标和当前证据
检查未达验收项：若仍有合理的范围内下一步，就继续或重规划，无需等待预先分配
的 successor。Todo 队列为空本身不会收窄授权。否则说明为何已无合理的范围内下一步，
保留未达要求，不把它们说成已完成；也不为了保持活跃而造任务、扩大授权或耗尽预算。

这是共享 replan packet 中的模型决策指引，会进入精简 CLI 和 host envelope。它没有
新增自然语言验收的机器判官，不改变 lifecycle 准入，也不要求每个完成的 Todo 都建后继。
有租约的工作还需要当前
`--task-lease-idempotency-key` 和 `--task-lease-expected-version`；用户确认不提供
租约或 lifecycle grant。Chat 重试同一个失败 proposal；stale proposal 需要重新预览，
不能换一个 operation id 绕过审核。

| 边界 | 可观察结果 |
| --- | --- |
| 新审核操作执行前 provider 或注册发生变化 | 私有验证执行前拒绝，Chat 标为 stale |
| 验证期间 provider 发生变化 | 拒绝旧验证结果，Todo 保持未完成 |
| 验证期间租约过期 | 以新的运行时时间重新检查执行证明并拒绝 |
| Canonical 提交成功，但显示失败 | 业务保持提交，Chat 返回可恢复失败，不生成成功显示回执 |
| 提交后的响应或 Chat 回执丢失 | 先恢复原业务回执，再处理当前显示，不用新状态否定历史提交 |
| 相同 operation 改了已审核的 note/evidence/reason/basis | 拒绝 identity 复用，不假装已接受新意图 |
| 完成后私有声明丢失 | 公开摘要足以恢复业务回执；无损显示恢复仍需找回原声明 |

TS terminal owner 统一决定准入、来源新鲜度、验证计划、租约退休、关联效果、CAS 与
回执恢复。Python 传事实，收到请求后解析私有 argv，执行已声明验证并交付投影，
不再决定旧验证是否可以完成当前工作。预览不执行 validator。User 的组合编辑/完成
语义以及已有 Chat proposal 协议保持兼容。

## 协议与迁移边界

随包发布的 Python adapter 和 TypeScript runtime 统一使用
`loopx_local_coordination_todo_terminal_lifecycle_request_v3`，完成和 supersede
都通过 `operation_identity` 明确表达操作意图：

- `{kind: "explicit", operation_id: "..."}`：执行或恢复指定操作，包括旧 runtime
  已写入的历史回执。
- `{kind: "completion_turn"}`：完成带 key 的 `turn_settlement` 交付，或终结已经接受的
  普通完成。TS 推导两个稳定阶段标识；调用者不能另外传 operation id。
- `{kind: "current_monitor_cycle"}`：完成没有显式 completion turn key 的
  `continuous_monitor` 当前轮次。TS owner 根据 Goal id、Todo id 和权威状态中的
  `material_change_generation` 推导操作标识。

Monitor 重开时 generation 递增，因此旧周期回执不能完成当前 open 周期。
如果显式操作已完成当前周期，核心写入该 generation 的 no-change 回执，不会猜测
legacy unscoped 回执属于该周期。三种意图共用同一个终结事务；无 scoped Turn 的完成和 supersede
使用 explicit identity。

同一 terminal method 还接受以下受限字段：

- `review_basis`：若提供，精确包含 `provider_revision` 和 `registry_sha256`，绑定
  已审核意图并进入回执 identity。
- `validation_source_provider_revision`：发出 effect 前为 null，继续执行时传回发出的
  revision。它约束新鲜度，不创建新 operation identity；当前协议的普通验证和 Goal acceptance
  验证都要求它。
- `validation_declaration_sha256`：canonical 的公开声明摘要。先查历史回执，再获取私有
  声明；新执行仍须验证原声明和当前授权。

同一 method 可先返回 `resolve_validation`，再返回 `execute_validation`。两者均绑定
来源 revision，均不提交业务。有验证的新完成从原先两次跨 runtime 请求变为三次
（解析声明、规划 effect、提交）；无验证完成和历史回放仍是一次 terminal 请求。
这次额外调用让恢复不依赖本机 argv，未来原生 host 同时拥有声明解析与 effect 执行后可删除。

删除 v0/v1/v2 请求解码分支。这是随包共同发布的 adapter/runtime 内部请求，
不是持久化操作：两端一起升级，由当前 runtime 重新生成请求。旧版本和顶层
`operation_id` 写法在访问 provider 前即被拒绝。已有回执 schema、operation id 和
请求 fingerprint 不变；读取旧回执不需要保留旧请求解码器。
带审核 basis 的请求若遇到已回退
的 legacy authority，公共 facade 拒绝落入旧写路径。

本次不改变 provider 默认值、晋升、权限、保留策略或存储格式。回滚保留 provider
数据、回执和 writer fence，恢复兼容代码；无法识别请求版本的代码不能执行该请求，
应重新生成兼容预览，不能剥掉审核字段，也不能剥掉 operation identity。Markdown
仍是永久显示。此批闭合终结审核/恢复调用族，不等于
全部 leased metadata、executor-held effect fence、D1–D3 或整 Goal 切换完成。

共享 provider conformance 使用完整复杂 fixture、native/imported 两种记录，覆盖审核/
验证过期、租约过期、提交响应丢失和非目标记录不变。真实 File/SQLite Chat HTTP 测试
检查打包入口与重试反馈。前端运行时 decoder 与共享 action-review plan 现在为 Agent 完成和 Monitor
停止识别 terminal basis，打包 Chat 同步包含原操作重试路径，并区分显示待交付与
已验证完成；无需新增配置项或视觉控件。本次未新增 Lark 命令或传输。

## 受配额约束的 CLI 完成

交付通过原 validator，不等于该 Turn 已结算。共享 TS settlement plan 依次引导普通
Todo 完成、永久 `refresh-state` 写回和一次 `quota spend-slot` 扣额；全部绑定原
Goal、Agent、Todo 和 Turn。只有当前契约允许最终范围收尾时，才执行
`todo complete --no-follow-up`。普通完成
保留 `active_goal` continuation，不制造虚假后继。该命令的执行条件是
`todo_deliverable_complete`，必需的验证不会随条件省略。符合准入的
`in_flight_continuation` 保留未交付 Todo 为 open，不会伪造通过验证的完成。

带原 Turn 身份的普通完成成功后，返回已验证的结算进度；仍待写回时，一并返回
既有同身份结算计划和下一条写回命令。该语义收尾计划包含共享的 vision authoring
格式，调用者无需在完成后重建身份或猜测 JSON 结构。CLI Markdown 展示已验证进度和
下一条写回命令，JSON 保留完整计划与 authoring 格式；它不授予新的执行或终态权限。

共享 Todo 摘要仍保留缺少后继的诊断和计数，但告警是复核引导，不要求制造后继或
终结已完成阶段。先复核剩余的授权 Goal 验收与可执行任务；范围内仍有工作时继续
已有任务或重规划。队列为空本身不能证明最终范围可以收尾。图校验、空前沿重规划
与终态证明仍由已有 typed 规则决定；这次提示调整覆盖 CLI、status 和 quota 读回。

若提前终结、缺少写回或扣额，CLI JSON 和 Markdown 返回同一恢复计划；原 registry/runtime、
project/state 路由和租约证明保留在对应命令支持的参数中。命令模板只是引导，不提供
租约、验证回执或额外执行权限。

`completion_turn` 意图保留旧普通完成的 operation id，同时为最终关闭推导独立、
确定的阶段 id，完成 key 不变。`active_goal` 晋级为 `no_followup` 必须恢复精确匹配
原 actor、租约和声明承诺的普通完成回执，不重跑原 caller validator，也不重新获取
已退休租约。revision 为零的旧回执通过原请求承诺保持可恢复；新声明版本仍必须有
匹配的回执摘要。已有终结回执在读取当前 authority 前恢复；当前 Goal Acceptance
准则仍遵守原新鲜度约束。验证和扣额门禁不放宽。

此补充改变 CLI/managed 引导和 canonical 响应读回，不改变配置。已审核 Chat 操作
继续使用 explicit operation identity 和已有共享投影；无需新增前端设置、视觉控件
或 Lark 传输。

## 后继来源

Canonical completion 的 `--successor-todo-id` 声明关联；terminal 事务从当前 provider
head 读取其 role/status，按声明顺序报告第一个 open Agent 后继。调用者旧策略快照
不能加入未声明的关联或覆盖这些事实。缺失/self-link 拒绝和 lease 准入仍先于效果。
已完成或 User 后继可保留历史关系，但不计作 open Agent 工作。

原操作重放返回最初接受的 completion policy，包括旧版本产生的 receipt，不按今天
的 head 重写；当前 Todo 读回另行显示后续变化。未晋升 Markdown writer 保留真实
source 兼容路径，本批不强制迁移或退役该 writer。代码回滚同时恢复此前 adapter 和
事务即可，不需要持久化格式迁移。

## 原 Turn 的替代退役与已有后继

`todo supersede --turn-instance-id <原 Turn>` 现在接受普通完成已有的精确
Goal/Agent/Todo/Turn guard 身份。先验证原身份，再由已有 terminal authority 决定
退役；租约、actor 和重试意图不变的门禁仍然保留。对于已晋级的 canonical authority，
直接向 `todo supersede` 传入 `--successor-todo-id <已有 ID>`。既有 typed transaction
在一次提交中关联后继、退役原 Todo 并释放原租约。后继保留声明的 scope、owner、
状态和到期时间；命令不会重写已租用工作的要求，也不会制造另一条替代任务。
可关联多个已有后继，但不能与 `--next-agent-todo` 或 `--next-user-todo` 混用。
缺失、其他 Goal 或自身关联在写入前拒绝。精确回放恢复原回执，改变意图则拒绝；
新的终结操作不能向已退役 Todo 追加后继。

已注册的 Agent 在退役推进任务时，如果旧任务只关联一个属于自己的当前成果，
同一次提交会把本次明确指定或生成的合格后继关联到该成果。后继必须是尚未完成、
处于活动列表的 Agent 推进任务，未被认领或由本人认领，且尚未关联其他成果。
预览与提交通过 `outcome_work_link` 返回新增关联。旧任务 ID 留在历史中。
若关联写入被拒绝，替换也不会生效。

归属不明确或单独新建的任务可通过 `goal-acceptance refine` 明确关联。
普通完成、后续跟进和先前记录的调度关系本身不会触发关联。所有者配置的检查
仍绑定原任务，后继不会继承审批或验收通过的证据。

与先 `todo update --successor-todo-id` 再 `todo supersede` 相比，直接路径删除中间
canonical mutation 和一次 CLI 往返，不承诺 provider 整体延迟改善。原预先关联与
生成后继的路径仍支持。未晋级的 Markdown Goal 拒绝新的直接关联选项，并给出迁移
指引；省略该选项保留原行为。本批通过既有事务扩展 CLI 与公开 lifecycle facade，
不改变 Chat/Lark 操作，也不新增配置开关。

scoped 退役回执、原永久写回和原一次扣额都齐全后，同 Turn 的 `quota should-run`
返回 `heartbeat_settled_skip`。退役不代表交付通过 validator，不关闭 Goal，也不消费
或提前执行未来 Monitor。其到期时间、责任 Agent 和后继关联仍由 canonical 状态保存；
独立工作在下一条新 Turn 重新判断。

旧无绑定 supersede 回执不会被猜测属于某个 Turn。原 caller 可保留原 supersede
意图、原 Turn ID 和原租约证明幂等重试，恢复已提交退役并补写 scoped 回执；不重研、
不重跑验证、不重复扣额。未知或错配的 Turn 身份在 lifecycle 效果前拒绝。新增 CLI
输入也在 `todo --help` 中说明；原无绑定 CLI、已审核 Chat 和 Lark 语义不变。
