# RFC：自动执行准入（v0）

- **RFC 状态：** 已接受
- **替代 / 关闭：** 无
- **交付成熟度：** M1/M3 与 managed Turn 候选已交付；宿主推广仍未验收
- **维护边界：** quota、scheduler、host runtime
- **创建 / 规范修订：** 2026-09-23
- **实现基线：** `79241d7ef`
- **语言镜像：** 本文与 [English](automatic-execution-admission-v0.md) 互为语义镜像。
- **相关契约：** [路线图](loopx-overall-roadmap-v0.zh-CN.md)、[quota](../../quota-allocation.md)、[节奏提示](../../operations/long-task-cadence-policy.md)、[执行模式](agent-session-execution-modes-v0.md)

第 1–12 节定义设计与验收契约；附录记录交付边界。实现某个阶段不等于 RFC 已获批准。

## 1. 决策摘要

用户设定的自动执行最短间隔，由 **TypeScript quota 准入边界**保存并执行。
scheduler 退避消费这一约束，不能改写它。配额槽、定时器唤醒和模型调用是三个事件。
目标设计要求受控执行器启动每次新的 host 调用前，同时满足时间准入、预算、权限、绑定和工作门禁。

未配置时保持原行为。M1 修改 Codex App 的调度建议、重置与退避。M2 为 managed
`turn run-once` 增加 host 启动前准入；App 定时器和其他 launcher 仍需单独验收。
每次新的 managed host 调用及失败结果重试重新准入；缓存结果和结算不重复消耗准入。
本 RFC 不授权修改现有自动化、模型选择、配额分配、远程服务或公开发布。

## 2. 问题与不变量

用户要求每天最多自动执行一次，但新 Todo、失败或重新规划把退避重置为三分钟；宿主适配器
又将一天的间隔压成一小时。通知冷却只能减少消息，不能阻止模型消费。

- 用户约束跨重置、重规划、重试、重启和模型变更保留。
- 并发 tick 共享持久准入；错过的 tick 合并，不补跑一串任务。
- 准入后启动失败也消耗该时间间隔；启动结果不明不自动退还，避免重复消费。
- 时间准入不授予预算、权限、任务认领或结算资格。
- 手动执行需要显式意图，只绕过时间下限。
- 没有模型启动前钩子的宿主，不能宣称阻止了唤醒 token 消费。

## 3. 范围

覆盖单 runtime root 内 Goal / agent / automation 的间隔策略、受控启动、调度投影与能力回读。
低成本采集和付费模型决策分离。不做分布式预留、精确 token 硬上限、新 daemon、第二套配额账本、
通用工作流重写或自动激活宿主。

## 4. 基线事实

Quota 管工作资格与验证后的记账；scheduler hint 管退避和宿主 ACK，App 存在 60 分钟的旧上限。
`loopx turn run-once` 管 host 启动、恢复与结算。Codex App 自己管理定时器，模型内 LoopX guard 在模型启动后运行；runtime hook 则是另一条
潜在的启动前路径，调研结论见附录。现有 compute budget / replan 设置没有表示执行最短间隔。
long-task cadence 是建议，不是用户约束。

## 5. 架构与状态

### 一个决策 owner，职责分别归属

| 边界 | 职责 | 不代表 |
| --- | --- | --- |
| Quota 配置 | 用户下限、修订版本、作用域继承 | 实际消费或权限 |
| Quota 准入 | 受控调用前原子预留启动 | 工作成功或槽位记账 |
| Scheduler | 下一次可执行时间与退避 | 降低下限的权限 |
| Turn executor | 启动、有界调用、恢复与结算 | 宿主不具备的保障 |
| Host adapter | 应用并读回真实定时器，公开能力限制 | 没有启动前准入时的零成本唤醒 |
| 用量与通知 | 观测消费、管理注意力 | 执行许可 |

时间准入与现有门禁取交集。最短间隔按两次**开始时间**计算。Goal 默认值分别作用于每个 agent，
不是所有 agent 争抢每天一个全局槽。agent 规则约束它的所有 automation，automation 规则进一步收紧
指定通道。有效下限是所有适用规则的最大值；子作用域不能削弱父规则，需要显式修改规则所属层级。

目标准入方案通过现有原子文件写入与锁，将策略和启动记录保存在同一事务里。M1 只持久化配置，
TypeScript 管校验、继承和 CAS，Python 只传输；M2 再向同一 owner 加入启动记录。这是 quota 子域，不创建新 capability/provider；
App、Turn、前端、Lark 不得另存一套策略。共享 authority provider 只有实现等价原子语义后，
才能宣称覆盖跨主机执行。

配置包含 Goal/agent/automation 身份、最短分钟数、配置版本和用户指令引用。修改必须匹配版本；
降低或关闭需要显式批准。零只解除当前作用域约束，不清空启动记录。本机 CLI 记录调用者声明的
用户意图，**不构成对同一 OS 用户进程的身份鉴权沙箱**。

App 间隔编辑器中，选定目标并明确保存已展示的前后值，就提供了这次修改的意图。
自由文本原因是可选备注，不是保存前提。编辑器自动记录保存来源，只为已展示的降低操作携带
降低授权，并在一次保存内部完成精确版本的预览与应用；不得批准另一个目标或值，也不得自动重试冲突。

准入记录保留开始时间、请求身份与触发时间，不绑定 scheduler reset key、Todo 或模型。
回读包含有效下限、来源作用域与版本、下一次可执行时间和原因。重复或过期 tick 被拒绝；到期后
先持久预留再启动。损坏状态拒绝执行；时钟回退延后准入。正确性依赖可信宿主时钟，不防护时钟操纵。

### 宿主矩阵

| 入口 | 必须履行的契约 | 本阶段边界 |
| --- | --- | --- |
| Managed `turn run-once` | 每次新 host 尝试及失败重试前原子准入 | M2 候选；已做隔离 CLI、并发与跨边界崩溃恢复测试，未推广外部宿主 |
| 旧 local scheduler / 外部 launcher | 经受控 Turn 启动，或调用相同准入 owner | 尚未验收，不宣传为已强制执行 |
| Codex App automation | 应用满足下限的定时器，回读真实值，事实匹配后 ACK | M1 调度建议下限；hook 覆盖范围未验收 |
| 附着式交互 / 手动会话 | 显式手动意图；其余门禁保留 | 记录原因；自动续跑不能冒充手动 |

App 必须显示目标和实际 schedule、应用失败。不支持该间隔时，应挂起受影响自动化，不能缩短间隔。
Codex App 的调度确认（ACK）命令必须在宿主更新后重新读取匹配的 heartbeat；请求的 RRULE 和 hint
中的旧观察不能认证本次更新。类型化 scheduler commit 在迁移、身份重置或持久化前，拒绝
缺失或不匹配的当前观察。console 原生 follow-up 与 Python 兼容适配器遵守同一边界。
Unix 和 PowerShell launcher 的 Codex host-match ACK 也经该入口取得新鲜读回；其他生成的
follow-up 保留 Node 快路径。外层控制的写入在原生派发前仍受入口既有权限 guard 约束。
原生 decoder 把 host-match 标记与捕获的 ACK 事实绑定，不能通过删掉标记绕过当前读回。
其他 App adapter 提供自己的中立 current-RRULE 参数：显式不可用的观察清除旧事实，
省略观察则保留其已绑定的观察，不从 Codex 元数据补齐缺失值。失败命令保留原 target/observed
组合。真实 App API 更新和临时 File/SQLite Goal 上的读回，只验证该调度边界；经过的 timer
唤醒、已安装 runtime 采用及模型启动前准入仍须独立验收。
激活路径必须独立验收后才能宣传一键安全激活。模型内 guard 只能停止后续工作，不能撤销已消费的
唤醒 token；仅修改 prompt 不等于强制执行。原生 `UserPromptSubmit` 是候选方案；自动化覆盖未验收前，
调度建议模式不能宣称阻止所有过早模型启动。

### 有界执行与低成本采集

一次准入对应一次 host 调用。managed loop 的重试和后续调用重新准入，失败不会产生免费重试风暴。
拒绝时回传 wait / next eligible，不启动 host、不记 quota spend。缓存结果的结算可继续。
已有最大 turn 数、进程或 provider timeout 仍独立有效。没有 provider 强制限制时，token 提示是软预算；
任意 callback runner 和外部 App 会话不会因此获得硬取消保证。

只读采集和缓存状态不消耗模型准入，可以合并待处理触发；不能在“低成本采集”里偷偷调用 LLM，
也不能把没有实质变化的轮询转换为付费执行。通知策略与两者独立。

## 6. 替代方案

只增大退避会被重置，也无法串行化并发启动；通知冷却不节省执行；App 专用设置重复了权威，
且漏掉 managed Turn。通用分布式预算框架会拖延真实本地修复。选择 quota 内的有界子域，
复用现有锁与 effect transport，共享 provider 留到后续独立验收。

## 7. 安全与兼容

默认不启用；没有规则时读与准入不创建 cadence 状态，保留原启动和重试行为。
未接入准入的执行器不能宣称受策略保护。automation 使用稳定身份；省略 automation id 不会继承
它的专属规则。跨入口覆盖应使用 agent 或 Goal 规则。规则不授予凭证或远程权限，owner reference
应使用简短、非敏感引用。

## 8. 迁移与回退

首次配置前暂停受影响 launcher。读取、预览精确版本修改、执行、回读，再确认入口能力后恢复。
升级保留策略与启动记录。旧版本会忽略新策略，降级前先暂停，不能静默恢复旧执行器。
关闭需用户显式批准，在每个有效作用域写零；不要通过删除状态文件回退。

## 9. 验收

| 主张 | 决定性证据 | 排除项 |
| --- | --- | --- |
| 每日间隔 | 假时钟：24h 减 1ms 拒绝，整 24h 允许 | 时钟操纵 |
| 持久单次启动 | 真临时文件上的并发与进程重启 | 分布式共享文件系统 |
| 用户控制 | 继承、版本冲突、拒绝未授权降低、显式关闭 | 同 UID 身份鉴权 |
| 重置不绕过 | replan/reset/模型变更后保留下限 | 未接入 launcher |
| 无重试风暴 | host 失败与错误结果重试被拦截，拒绝不记账 | provider 内部工具调用上限 |
| 关闭兼容 | 原 executor 测试；无规则不创建 cadence 文件 | 启用通道有意变化 |
| App 如实表述 | 目标定时器、能力回读；错误 ACK 拒绝 | 零 token 唤醒承诺 |
| M3 回读一致性 | quota、设置、CLI 与选中 Agent 的 Lark 展示相同 owner eligibility 和精确下次时间 | 宿主激活与 timer-to-hook 验收仍属独立工作 |

## 10. 运维

排查“卡住”时先看配置版本、来源、下次时间和原因；区分时间等待、配额耗尽、宿主不可用和等待用户。
不能通过清理退避历史解除等待。策略和启动记录一起备份；恢复旧快照可能提前放行，需要保守等待。
未来清理策略必须保留每个有效作用域最后一次启动。

## 11. 与路线图衔接的交付计划

| 阶段 | 结果 | 退出 / 回退 |
| --- | --- | --- |
| M1 · S7/S2/S4 | Codex App 优先：用户 CLI、持久继承下限、重置/退避后的建议、激活指导与精简回读 | 真文件/CLI 与 App 投影负向验证；显式开启，回退前暂停 |
| M2 · S4/R2 | managed Turn 原子准入及 App 定向 hook 验收；定时器真实回读与旧 launcher 覆盖 | 隔离宿主、手动/自动身份、hook 信任/失败、不支持时挂起与有界续跑验收 |
| M3 · S5/S7 | 已交付：现有设置编辑器呈现继承下限与下次时间；quota/前端/Lark/CLI 共用 typed wait 反馈 | 打包交互与读回一致，不另建策略源 |
| M4 · S7/R6 | 真实跨主机调用需要时才扩展共享预留 | provider 并发、fence、恢复验证与显式推广 |

M1 与 M3 对 App 调度管理和如实回读有独立价值，但不代表多宿主产品旅程完成。
整体产品目标在 M2 宿主验收完成前保持开放。

## 12. 未决问题

1. Host 维护者：验收 App heartbeat 是否经过 `UserPromptSubmit`，以及失败/信任与自动/手动身份；
   零 token 唤醒主张必须等这些证据通过。
2. Quota/runtime 维护者：按调用还是按有界工作段准入；先采用保守的按调用规则，真实续跑证据
   支持显式时间/步骤限制后，再评估工作段。

## 附录：实现记录

`23edcb19c` 基线没有持久用户最短间隔。M1 已由
[#4921](https://github.com/loopx-project/loopx/pull/4921) 合入，受管 Turn 准入已由
[#4929](https://github.com/loopx-project/loopx/pull/4929) 合入。M2 候选在
同一 quota 策略文件与锁中预留 managed Turn 的启动位，再调用 host。拒绝时返回下次
可执行时间，不调用 host、不写回、不花 quota；失败的 host 消耗已预留间隔，结算回放
跳过准入。Goal 下限按 agent 生效；automation 下限要求显式稳定的 `--automation-id`。
手动启动要求 `--manual-interval-bypass-reason`，记录这次启动，只绕过时间下限。
本地 CLI 仍以相同 OS 用户为信任边界。

managed 启动在同一 store 内分两步：准入预留间隔位，Turn executor 只在该 host 尝试
已写入 Turn journal 之后确认该预留。两步之间进程退出时，同一 Turn 身份可立即恢复
该预留，且不会移动原间隔锚点，因此"已预留但未启动"不会永久卡住 Turn。已确认的启动
对同一身份保持 fail-closed，显式手动理由也无法绕过。缺少阶段字段的旧记录按"已尝试启动"读取，
旧版或手工改写的文件因此 fail-closed，而不是被当作可恢复预留。

M3 设置页阶段成果复用 quota 权威，一次明确的保存在内部完成修订号锁定的预览、应用与读回，
并把过期的配置意图作为 typed conflict 报出，而不是解析错误文案。
默认要求明确选择 Goal 或其投影列表中的 Agent，不预选任意 Agent，也不按当前 ID 过滤候选。
Goal 和该 Goal 的 Agent 通过一个修改对象选择器呈现；单个自动化和可选备注放在折叠项中。
切换目标会清除草稿。保存自动记录目标与前后值，不再要求填写原因或额外勾选降低下限。
保存前展示继承后的生效下限；过期意图或未核实的读回必须刷新，不静默重试，也不展示核实成功。
单个 Agent 的下限不会修改其他 Agent 或 Goal 默认值。

M3 现已让 quota、设置 API、人类可读 CLI、Dashboard 与选中 Agent 的 Lark `/status`
共同消费 owner 产生的 nested eligibility union。只有原本可运行的 hosted App 自动化会被降为
安静等待；普通 CLI 查看以及更强的暂停、健康、gate、恢复、修复或结算状态保留原决策。
所有界面展示 owner 给出的状态和精确下次可运行时间，不自行计算倒计时。
`eligible` 仅表示最小间隔条件已满足。会话健康、quota、权限和工作可用性仍是独立准入条件。
Lark 只为确切选中的 attached Agent 读取，作用域固定为 Agent-wide 且 automation id 为空，
并把验证后的 public-safe 观察保存在既有状态快照中。runtime root 缺失、读取失败、结果格式错误
或身份不匹配都变为 unavailable，绝不显示 eligible；投递重放使用冻结快照，不重新读取 owner。

M3 不修改已有 Codex App 定时器。App 定时器到 hook、非 Turn launcher 及真实模型宿主推广
仍未验收，M4 仍是设计选项。本提案不激活、不改绑任何已有自动化；测试和 PR 必须区分
确定性验证与宿主推广。

M1 的 v1 策略文件在首次配置写入或获准启动时原地升级为 v2，文件路径保持不变。
旧版程序会拒绝 v2 schema，避免静默丢弃启动记录；降级前必须暂停 launcher。

### Hook 调研 — 2026-09-23

[官方 Hooks 文档](https://learn.chatgpt.com/docs/hooks) 已定义 `UserPromptSubmit` 阻断与 hook 信任审核。
已公开输入有 prompt、turn/session id，没有结构化 automation id 或 trigger origin。
[定时任务文档](https://learn.chatgpt.com/docs/automations) 描述分钟间隔及每日/每周调度，
但两份文档都没有证明 heartbeat 全路径覆盖 hook 或专属启动 SLA。

隔离实验使用 App 自带内核 `0.155.0-alpha.9`、合成 heartbeat prompt、临时配置及本地 HTTP 计数端点。
hook 阻断时 provider 请求为零、用量回执为零；允许通过的对照组到达本地端点，共六次请求（含重试）。
未使用真实模型服务或凭证。仅在临时实验里，对已审阅 fixture 使用单次调用的 hook trust bypass。
这验证了 runtime hook 机制，**没有**验证 App 定时器到 hook 的路径、已安装信任、重连/恢复或可靠的
自动/手动分类；没有安装生产 hook。原始 prompt 标记不能充当经过身份认证的触发来源。

### Provider 容量与唤醒前拦截调研 — 2026-12-30（待评审后续方案）

订阅额度不等于 Core Goal budget，也不等于用户配置的最短执行间隔。
即使 Core 没有产生 spend，原生 App 定时器也可能先写入一条心跳消息，
然后在 bootstrap 执行前遭遇套餐耗尽。重复这样的 Turn 没有实际价值。
通知过滤、更大上下文及 Prompt 内 guard 都不是唤醒前准入。

**证据与现有 owner（基线 `4476c4318b`）。**

- 临时 Codex CLI `0.180.0-alpha.5.1` app-server 初始化后成功返回
  `account/rateLimits/read`：所选 Codex bucket 有使用百分比与重置时间。
  未发送 `turn/start`；公开证据不需要账号标识、凭证或个人额度值。
  生成的 experimental 协议另有 `account/rateLimits/updated` 通知与
  `turn/start`，但没有 automation 管理请求。仅证明可观测额度，
  没有证明能拦截原生定时器，或保证收到该通知。
- 可选 Codex provider-routing 包已有 `app_server_usage` 和 typed
  `native_policy.account`（产品 bucket、reset、时效性、credits）。
  Workbench Codex adapter 也通过 `account/rateLimits/read` 提供
  `fetchQuota`；既有 `QuotaResume` 合并到期 watch、复读新鲜额度，
  再恢复 parked Turn。Antigravity、Claude 等 adapter 在支持时可提供
  同类 capability。Managed Goal continuation 已观察执行者的失败后冷却。
  不应另建第三套订阅额度观察器或第二套 retry ledger。
- 原生 Codex App activation contract 要求宿主 `automation_update`，
  声明 CLI 不能直接改动定时器。受限的 `loopx-apply-rrule` 修复 fallback
  明确不是常规入口。Prompt-submit hook 可作为缓解手段调研，但不能宣称
  它能阻止 App 已创建的心跳消息。

**推荐边界。** 先验收 opt-in 的 LoopX-controlled scheduler，由已有 managed
Turn dispatcher 消费确切绑定的 host/account 额度观察，不额外调用模型，
不新增 daemon。复用既有 quota-capable adapter/observer、retry receipt 身份
及时间准入 owner。Provider 观察是可用性证据，不是执行授权或 Core quota debit。
这是候选方案，不改变已接受的 M1–M4 策略。

Dispatcher 在为新自动调用预留启动位或写入模型可见消息**之前**检查额度。
已确认耗尽时，只挂起受影响的 executor/plan/model 作用域，直至最后一个
实际约束窗口重置，或更新的权威观察证明额度恢复。合并 timer tick，保留原待处理
工作身份；仅暴露一次等待与一次恢复状态迁移，不每次追加消息。重置后复查
（不把时间到了当作有额度），包括提前重置与 reset 未知时有界的廉价只读探测。
过期或失败的观察是 unknown，不代表可用或耗尽。此前已确认耗尽的 scope 保持
有界等待，直到新鲜证据允许恢复；手动 owner intent 与已准入结算仍遵守既有
contract。不静默切换账号/模型、不购买 credits、不越过明确权限、时间间隔、
预算或 claim。其他 harness 只接入确有证据的 adapter capability；不支持的
host 保持现有行为并如实报告边界。

**产品交付退出测试（本次调研尚未通过）：**

- 在实际可控入口模拟额度耗尽后的十次三分钟 tick，要求 **零** host invoke、
  **零** 新增模型可见心跳消息、无重复 spend、仅一次持久等待迁移。重启、
  并发 tick 及同一绑定账号的另一个 Goal 都不得绕过 fence。
- 注入更新的正向额度观察（包括早于此前 reset 的情况），验证每项待处理
  符合其余准入条件的工作恰好一次获准续跑并正常结算。覆盖两个约束窗口、reset 未知、过期/
  失败观察、账号/模型变化及另一账号 peer。纯轮询不得调用 provider 模型。
- 对原生 Codex App，必须验收能同时抑制消息和 provider 请求的受支持
  pre-dispatch seam，或经用户明确授权仅将选定 LoopX-owned lane 暂停定时器并
  读回，然后移交现有 managed launcher；两 owner 不可并行。推广前以隔离 App
  timer 验收重启、回滚及零真实模型生成。如果不存在受支持 seam 或迁移入口，
  将原生 App 标为未验收，与宿主维护者对齐，而不是改私有调度存储。

本 PR 用合成 RPC transport 回归锁定只读 Codex 来源，记录已验证的观察能力及
派发候选方案；不修改运行时行为、不暂停现有自动化，不宣称已解决原生 App 心跳问题。
