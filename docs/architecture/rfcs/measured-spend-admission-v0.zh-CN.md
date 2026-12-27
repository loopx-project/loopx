# RFC：按实测花费准入（v0）

- **RFC 状态：** 已接受
- **替代 / 关闭：** 无
- **交付成熟度：** 提案
- **维护边界：** quota 与 usage ledger 维护者
- **创建 / 规范修订：** 2026-12-05
- **实现基线：** `14a63ddb0`
- **语言镜像：** 本文与 [English](measured-spend-admission-v0.md) 互为语义镜像。
- **相关契约：** [路线图](loopx-overall-roadmap-v0.zh-CN.md)、[quota](../../quota-allocation.md)、[自动执行准入](automatic-execution-admission-v0.zh-CN.md)、[每 Goal 用量与花费](goal-usage-token-cost-v0.md)、[usage summary](../../status-data-contract.md#usage-summary)、[架构收敛 P1-2](https://github.com/loopx-project/loopx/issues/9852)

第 1–12 节为设计与验收契约，附录为非规范性材料。接受本 RFC 不等于批准修改默认行为、
新增第二本账，或允许任何付费执行。

## 1. 决策摘要

在现有 quota 准入边界上增加可选的**实测花费上限**，以 token 或美元表示，按滚动窗口核算。
配置了上限后，每次受控启动必须证明"已观测花费 + 本次启动的有界最坏花费"仍在上限之内，
否则以类型化原因拒绝准入。测量只读取现有 `run_usage_v0` 行，经由现有 usage 读模型聚合。
不新增第二本用量账、不新增定价服务、不新增 provider 专属的准入 owner。

决策要点：

1. 一个策略 owner（quota）保存上限；一个测量 owner（run history 上的 usage 读模型）
   提供已观测花费。准入在它本来就会持有的锁内同时读取两者与 slot 账。
2. 只有当本次启动携带**同一计量单位、可执行的本次启动上界**时，上限才能被称作"硬上限"：
   例如 provider 强制的 token 预算，或启动方实际施加并可读回的等价宿主约束。上界属于本次
   Turn 的 Host 启动者：启动方把它写进该 Turn 的 Host 请求，Host 结果必须回显 LoopX 为该
   Turn 派生的 readback id，否则结果被拒绝。选定的 Host 还必须在其启动器旁随发行物携带一份
   绑定本次确切命令的能力声明；该声明在任何预留或 Host 启动之前核对，操作员不能通过命令行
   提供声明，也不能把金额抬到它声明的单位上限之上。操作员估算不是上界：软模式仅把它当作提示
   数字；硬上限下没有启动方的可执行上界就不准入，以 `spend_launch_bound_unavailable` 拒绝。
3. 未测量或损坏的花费不等于零。配置上限后，若已观测花费无法证明，准入以
   `spend_measurement_unreadable` 拒绝（token 历史仅部分覆盖时为
   `spend_measurement_incomplete`）。只有软模式 scope 可以记录
   `unknown_spend: "admit_with_warning"` 并带着可见告警放行；硬模式永不接受该覆盖，
   因为对下一次启动的上界无法证明从未被测量的花费。
4. 美元上限要求已观测的 `cost_usd`。provider 不上报花费时，美元上限以
   `spend_price_unknown` 拒绝；绝不假定为零，也不用运维补录的价格代替。
5. 未结清的预留不是已观测花费，但在拿到权威终态证据之前持续占用余量。窗口滚动只老化
   已结算花费，绝不释放仍可能产生花费的预留。
6. 未配置上限时，行为与今天逐字节一致，File 与 SQLite 两种 provider 均如此。

本 RFC 不批准模型启动后的 provider 侧硬限制、按工具计量、计费系统、新常驻进程，也不批准
用本机制替换 slot 记账。这些保持开放。

## 2. 问题与动机

今天的 quota 按整数 slot 计量。一轮原始 Turn 无论烧掉两千 token 还是三千万 token，
结算时都固定只扣一个 slot；失败、超时或静默跳过的轮次甚至可能一个 slot 都不扣。因此一个
持续重试的常驻 Goal 没有任何由 owner 设定的金额或 token 止损点，刹车只剩人工、compute
份额，或 provider 账户余额耗尽。

这正是仓库自己的架构路线图记为 P1-2 的缺口：`quota/`「只扣整数 slot」「完全不计量 Token
与金额」。而产品定位是 24/7 自唤醒的控制面，一次失控循环、一次自动压缩后的重试风暴，
或 provider 开始对缓存 token 计费，都可能在人工看到状态页之前烧掉预算。

所需数据其实已经存在。`run_usage_v0` 已采集输入、输出、缓存 token、时长与 `cost_usd`；
usage 读模型已聚合 24h 与 7d 两个窗口。缺的是"这份测量是否可以叫停工作"的决策，以及在
不引入第二本花费权威的前提下如何证明这次叫停。

具体例子：owner 希望一个研究 Goal 每天最多花两百万 token。今天唯一可执行的旋钮是 slot，
于是 Goal 要么在分钟记账下挨饿，要么一直跑到人工发现账单很大。本 RFC 下，同一 Goal 会
准入"已观测 token 加有界单轮最坏花费仍在两百万以内"的启动，对下一次启动以类型化原因
拒绝，并在滚动窗口释放余量后自动恢复。

### 不变量

- 配置上限从不授予工作，只是取消资格。
- 拒绝是类型化、有界、公开安全的，并说明上限、已观测花费、窗口以及被比较的启动边界。
- 已观测花费持久且可重放：同一次 run 不会被计两次，重放的准入返回原决策。
- 缺失的测量保持未知，绝不被强制归零。
- slot 记账、间隔准入、结算与回执保持各自现有 owner 与语义。

## 3. 范围与非目标

### 范围内

- 在 quota 策略中新增可选的 token 与美元上限，作用域为 Goal，可再收窄到 agent。
- 准入时比较"已观测花费 + 有界最坏花费"与上限，并持有在结算时转化或释放的持久预留。
- 在现有 quota status/CLI 投影中回读。
- File 与 SQLite provider 行为一致。

### 非目标

- 第二本 token 或花费账、定价服务、汇率换算、计费级发票。
- 模型启动后的轮内强制。那需要 provider 侧钩子，属于
  [自动执行准入](automatic-execution-admission-v0.zh-CN.md)与前置模型闸门的独立工作。
- 按工具或按子进程计量。
- 替换或重定义 slot 记账、compute 份额、focus wait 或健康门禁。
- 跨宿主分布式上限。

## 4. 当前系统契约

基线 `14a63ddb0`。

| 事实 | Owner | 观察 |
| --- | --- | --- |
| 记账单位是 slot | quota | `settlement_readback.ts` 对原始 Turn 固定 `ORIGINAL_TURN_SPEND_SLOTS = 1`；`run_decision.ts` 在 `spent_slots >= allowed_slots` 时判定耗尽。 |
| slot 是分钟 | quota 文档 | [`quota-allocation.md`](../../quota-allocation.md) 说明默认粒度下一 slot 即一分钟，且「暂不需要统计精确 token」；「后续版本可以用真实运行时长、token 花费或金额替换 slot」。 |
| 用量已被采集 | usage ledger | `usage_collector.py` 定义 `run_usage_v0`；`codex_session_usage.py` 是已交付的 Codex 生产者；累计快照在边界处转为绑定 `source_snapshot_id` 的非负增量。 |
| 用量只被展示 | status | `runtime_summaries.py` 调用 `build_usage_summary` 生成 `usage_summary` 状态字段。没有任何准入路径读取 token 或金额。 |
| 间隔准入是另一件事 | quota | `automatic-execution-admission-v0` 拥有最短间隔策略，并明确把「精确 provider token 上限」列为非目标。 |

也就是说，测量接缝与准入接缝都已存在、都已类型化，只是尚未接通。本 RFC 负责接通，不创建
其中任何一个。

## 5. 提议架构

### 所有权与权威

| 边界 | 职责 | 不构成 |
| --- | --- | --- |
| quota 策略存储 | 上限金额、作用域、窗口、未知花费策略、revision | 已观测花费 |
| usage 读模型（run history） | 窗口内已观测 token/花费 | 权限或准入 |
| quota 准入 | 纯决策：已观测 + 边界 vs 上限 | 实际花费或成功 |
| 预留记录 | 为一次已准入启动持有的余量 | 结算前不算花费 |
| 结算 | 依据 usage 行把预留转为已观测花费 | 第二份测量 |

quota 沿用现有的原子文件变更与跨运行时锁；上限记录是间隔策略同一存储上的增量字段。
usage 读模型位置不变。准入是"一个纯函数加一次持久写"，因此 File 与 SQLite 共享同一决策。

### 状态模型与 schema

策略记录（`spend_ceiling_v0`），增量字段：

- `schema_version`、`revision`
- `scope`：`goal_id` 与可选 `agent_id`
- `unit`：`"tokens"` 或 `"usd"`
- `window`：`"24h"` 或 `"7d"` —— 即 usage 读模型已聚合的两个窗口，不新增聚合
- `amount`：token 为正整数，美元为正小数
- `mode`：`"hard"` 或 `"soft"`，配置时必填。`"hard"` 要求启动方提供同单位可执行上界；
  `"soft"` 从不声称能叫停运行中的启动
- `worst_case_tokens_per_turn`：仅用于软模式预留估算与报告，永远不能满足硬上界要求
- `unknown_spend`：`"deny"`（默认）或 `"admit_with_warning"`。该选项只适用于软模式。
  硬模式无论此字段如何配置，都在测量不可读或仅部分覆盖时拒绝
  （`spend_measurement_unreadable` 或 `spend_measurement_incomplete`）。
- `owner_reference`、`created_at`

准入记录：

- `request_id`、`scope`、`decision`（`admit`/`deny`/`replay`）、`reason_code`
- `mode`
- `observed`：`{tokens?, cost_usd?, coverage}`
- `ceiling`、`headroom_before`
- `launch_bound`：硬模式准入时的 `{unit, amount, source, readback_id}`；`unit` 必须等于
  上限单位，`amount` 是**本次启动**的可执行上界
- `reservation`：`{amount, state}`，state 为 `reserved`、`settled`、`released` 或
  `breached`
- `created_at`；只有状态变更有证据时才记录 `terminal_evidence_at`

可选字段缺失表示未知，绝不表示零。损坏记录按失败关闭处理。缩减不是隐式的：提高上限是
普通配置；把上限降到低于当前已观测花费需要显式的 owner 授权，与间隔策略的缩减规则一致。

### 命令与事件生命周期

1. **预览** —— 计算已观测花费、余量、边界与决策，不写入。
2. **准入** —— 在现有 quota 锁内写预留；返回类型化决策与剩余余量。
3. **启动** —— 走现有 turn 路径；准入不授予其他任何权限。
4. **结算** —— 追加 usage 行（或确认缺失），预留转为已观测花费。结算仍是测量的唯一提交点。
5. **释放** —— 只有权威终态证据才能释放预留：宿主证明该启动从未开始，或证明它已无法
   再产生花费，或结算登记其用量。时间本身不是证据。运维释放必须附带显式的"无法再花费"
   声明并记入决策日志；状态不明的启动无限期保留预留。
6. **重放** —— 相同 `request_id` 返回原决策，不写入、不重复计数。重放必须重复首次准入的
   启动绑定：相同的单位、金额与回执标识。更大或不同的绑定在启动 Host 前即被拒绝，原预留保持不变。
   只有预留仍处于 `reserved` 的重放才能再次启动；已结算、已释放或已超限的预留只作为历史
   回执返回，拒绝再次启动。一笔预留只授权一次 Host 启动：配额持有者在启动前原子发放该许可；
   许可已发放的重放返回 `spend_launch_already_issued` 并保留预留，直到结算或释放证据到达。
   发放许可前，配额持有者在同一把锁内重读当前适用规则，并把规则范围集合、修订、窗口、单位、
   额度与模式同原准入保存的快照核对；任何变化都以 `spend_launch_policy_changed` 拒绝启动，
   重放仍返回原准入回执；缺少策略快照的历史待发预留也同样拒绝。

窗口滚动只老化已结算花费。在途或状态不明启动的预留会跨窗口继续占用余量，直到终态证据
到达；否则临近边界的启动可能在旧窗口花掉额度，而新窗口又拿同一份余量再放行一次。迟到的
结算按 run 自身时间戳登记，已发生的花费既不会重复计数，也不会被悄悄丢弃。

硬模式还要求已有花费的证据完整。未知或部分覆盖的测量不等于零，
`admit_with_warning` 也不能把它变成零。结算时实际用量超过记录的 `launch_bound`，会记下
`spend_reservation_breach`，按实际金额重算余量，并使施加该上界的启动器 profile 在该
单位上的硬模式资格失效，直到 owner 记录重新验收。profile 是解析后启动路径的不透明摘要，
记录保留受影响可执行体的身份而不落本地路径；它记下超界预留 id、run id、上界、实际用量
和时间戳，并在状态锁内、签发待用许可前再次核对，因此超界前已准入的待用许可随后也无法
启动 Host。不带 launcher profile 的硬上界在该单位存在尚未重新验收的超界记录时同样拒绝，
旧客户端不能借此绕过失格。启动后无法核对的上界不算可执行上界，准入时即拒绝。

### Provider 与扩展契约

宿主 profile 按单位（`tokens`、`usd`）声明硬上界能力、施加该上界的启动路径，以及证明
它已生效的回读；同时声明是否上报 `cost_usd`。在上限单位上没有硬上界能力的宿主，只能
以软模式准入。不上报花费的 provider 支持 token 上限，不支持美元上限。历史成本不是下一
次启动的美元上界：美元硬上限要求宿主强制的美元或 token 价格上界，否则拒绝。该声明是
数据，不是策略例外：宿主不能靠声称"做不到"来放宽上限。

M1 的声明是随启动器发行的 `loopx_host_bound_capability_v0` JSON 文件，路径为
`<launcher>.loopx-host-bound.json`。它写明解析后的启动路径、它所覆盖的确切 argv 摘要、
每个可强制单位的一条 `{unit, max_amount}` 上界，以及它回显的
`spend_launch_bound_readback` 字段。LoopX 从即将启动的启动器推导该路径，永不接受操作员
给出的路径。声明缺失、不可读、形状错误、绑定到另一命令或超出单位上限时，硬模式在准入前
拒绝，零预留且 Host 不启动；只接受现有请求协议的普通适配器因此不能冒充硬模式。
被准入的上界携带不透明的 `launcher_profile: {id, unit}`，结算与下一次准入据此归到同一
可执行体。

## 6. 备选方案

| 方案 | 不采用的原因 |
| --- | --- |
| 只做单轮 token 预算 | 能限制单次启动，但不能限制总量；重试循环照样抽干窗口。它可与本 RFC 并存，但不能替代。 |
| 由适配器写入新的计费账 | 为花费制造第二权威，与 `run_usage_v0` 重复计数，且需要自建重放、损坏与迁移契约。 |
| 轮内强制终止 | 需要 provider 钩子与前置模型闸门；在此承诺会高估 LoopX 今天能强制的事。 |
| 只给告警 | 无法在夜里叫停自主循环，而这正是本机制存在的理由。 |
| 运维补录价格表 | 编造 provider 未上报的数字，违反 usage 读模型"未知保持未知"的契约。 |

选定的设计复用已交付的测量行与已交付的准入 owner，让每个事实只有一个提交点。

## 7. 安全、隐私与兼容

- 默认关闭：没有上限记录时，两种 provider 上的准入与结算与今天一致。
- 决策产物只含聚合计数，不含提示词、补全、工具输出或 provider 载荷。
- 硬模式在测量不可读或仅部分覆盖、策略损坏、美元上限缺少已观测花费时失败关闭。只有
  软模式 scope 可以显式配置 `admit_with_warning`。
- 混合版本：旧读者忽略增量记录并保持 slot 行为，这正是文档化的默认；新准入路径在没有
  上限记录的存储上是惰性的。
- 把上限降到低于已观测花费需要显式授权，避免共享或自动调用方悄悄困住一个 Goal。

## 8. 迁移与回滚

准入是纯增量：创建或停用某个 scope 的上限规则。停用规则只停止新的准入，不会抹掉仍可能
代表花费的预留。

- **启用：** 在目标 provider 上预览，然后写入记录。无需 schema 迁移，不改写 run history。
- **回滚：** 通过删除该 scope 的规则来停用，而不是在有未结清预留时删除预留存储。停用、
  再次启用和窗口滚动都不会释放在途预留；只能按上面的终态证据规则释放，并且只有在没有
  任何预留仍可能产生花费后才删除记录。不删除任何 usage 行。
- **降级：** 旧二进制忽略该记录，继续仅按 slot 的行为；本 RFC 把这一点记为有意识的兼容选择。

## 9. 验收

| ID | 断言 | 测试或证据 | 要求结果 | 边界 |
| --- | --- | --- | --- | --- |
| PARITY | 未配置时行为一致 | 现有 quota/结算套件，加上无上限的 File 与 SQLite 夹具 | 决策、状态字节与回执完全一致 | 不证明性能 |
| STOP-NEXT | token 上限叫停下一次启动 | 上限 24h token，先有两轮可读用量，再预览第三次 | 第三次为 `deny`，原因 `spend_ceiling_exceeded`，并报告剩余余量 | 使用合成 usage 行 |
| CONCURRENCY | 预留阻止并发超用 | 对同一剩余边界并发两次准入 | 恰有一次准入，另一次拒绝或重放 | 单宿主 |
| UNREADABLE | 未知测量失败关闭 | 窗口内存在损坏的 `run_usage_v0` 行 | `deny`，原因 `spend_measurement_unreadable`；除决策记录外不写状态 | 不覆盖 provider 侧丢失 |
| HARD-WARNING | 硬模式忽略告警放行 | 硬模式 scope 配置 `admit_with_warning`，历史不可读且启动上界有效 | `deny`，原因为 `spend_measurement_unreadable`；token 历史仅部分覆盖时为 `spend_measurement_incomplete` | 使用合成 usage 行 |
| HARD-BOUND | 硬模式要求可执行上界 | 先：硬模式 scope 下启动方只给出操作员估算；再：同一 scope 下普通适配器未携带能力声明；最后：带声明的启动器施加每 Turn 上界但不回显 readback id | 只有估算时 `deny`，原因 `spend_launch_bound_unavailable`，Host 不启动；没有声明的普通适配器在准入前拒绝，零预留且 Host 不启动；声明绑定到另一命令、另一单位或更小上限时同样拒绝；已施加的上界只有在确切 Host 请求携带它、且 Host 结果回显时才被准入；回显不符、Host 崩溃、结果截断或没有结果时，即使用量行已经落盘，预留也保持 `reserved`；同一估算在软模式只作提示 | 在 File 与 SQLite 上使用带声明的合成启动器与 Host |
| BREACH | 超界可被发现 | 以 60 token 上界准入，结算 75 token 用量；再用同一启动器准入一个新 Turn | 记录 `spend_reservation_breach`；按 75 重算余量；启动器 profile 的硬 token 资格失效，直到 owner 重新验收；新 Turn 以 `spend_launch_launcher_unqualified` 拒绝；待用许可在超界后无法派发 | 合成 usage 行与带声明的启动器，覆盖 File 与 SQLite |
| IN-FLIGHT | 在途预留跨越窗口滚动 | 100 中预留 60，滚动窗口后再请求一次启动 | 第二次启动被拒绝；预留仍占用余量 | 时钟可信 |
| ROLLBACK | 回滚保留在途余量 | 100 中预留 60，窗口滚动后停用并再次启用，再请求 60 | 第二次启动仍被拒绝，直到终态证据释放第一笔预留 | 信任时钟与策略 revision |
| LATE-SETTLE | 迟到结算不重复计数 | 滚动后结算在途启动 | 按 run 时间戳只记一次；预转变为 `settled` | — |
| USD-COST | 美元上限要求已观测花费 | `unit = "usd"` 且 provider 缺 `cost_usd` | `deny`，原因 `spend_price_unknown` | 仅 Codex 成本覆盖 |
| ROLLOVER | 窗口滚动恢复余量 | 把时钟推进超过 `window` | 旧花费不再计入，启动被准入 | 时钟可信 |
| REPLAY | 重放幂等 | 相同 `request_id` 重复准入 | 同一决策，无第二次预留，无额外花费事件 | — |
| SOFT-WARNING | 显式覆盖可见 | 软模式 scope 配置 `admit_with_warning` 且花费不可读 | 放行且类型化结果中带告警 | 非默认；硬模式仍拒绝 |

所有行都必须在 File 与 SQLite 上用真实 CLI 入口通过，不能只用 mock。

## 10. 运维契约

- `loopx quota status` 增加 `spend_ceiling` 块：已配置上限、已观测花费、余量、窗口、覆盖度
  与最近一次拒绝原因。
- 类型化原因码：`spend_ceiling_exceeded`、`spend_measurement_unreadable`、
  `spend_price_unknown`、`spend_launch_bound_unit_mismatch`、
  `spend_launch_bound_unavailable`、`spend_launch_already_issued`、
  `spend_launch_policy_changed`、`spend_launch_launcher_unqualified`、
  `spend_reservation_terminal`、`spend_reservation_breach`、`spend_ceiling_conflict`。
- 运维动作：配置、预览、读取、附带无法再花费声明的预留释放，以及 owner 以引用和证据
  重新验收启动器后的重新验收动作。任何动作都不得按时间自动释放预留。
- 拒绝幂等并出现在现有决策投影中，使下一次唤醒不会盲目撞同一堵墙。
- 实测超界使启动器失去硬模式资格；读取投影的 `unqualified_launchers` 列出 profile、
  单位与超界记录，直到 owner 重新验收。

## 11. 规范交付计划

| 里程碑 | 交付行为 | 进入门槛 | 退出证据 | 回滚 |
| --- | --- | --- | --- | --- |
| M0 | 策略记录、预览与状态回读；不改变准入 | RFC 已接受 | 两种 provider 上的增量 schema 与 CLI 回读测试 | 停用 scope；无未结清预留时才删除记录 |
| M1 | managed turn 的 token 上限准入；硬模式必须由 provider 强制边界并做结算核对 | M0 | `PARITY`、`STOP-NEXT`、`CONCURRENCY`、`UNREADABLE`、`SOFT-WARNING`、`HARD-WARNING`、`HARD-BOUND`、`BREACH`、`IN-FLIGHT`、`ROLLBACK`、`LATE-SETTLE`、`ROLLOVER`、`REPLAY` | 停用 scope |
| M2 | 已观测花费且可强制美元或 token 价格上界时的美元上限 | M1 | `PARITY`、`STOP-NEXT`、`CONCURRENCY`、`UNREADABLE`、`HARD-WARNING`、`HARD-BOUND`、`BREACH`、`USD-COST`、`ROLLBACK`、`LATE-SETTLE`、`ROLLOVER`、`REPLAY` | 停用 scope |
| M3 | 宿主 profile 声明与陈旧预留恢复 | M1 | `CONCURRENCY`、`IN-FLIGHT`、`ROLLBACK`、`LATE-SETTLE` | 停用 scope；无未结清预留时才删除记录 |

M0 之后推广需要默认关闭的一致性运行与维护者批准；接受本 RFC 不授权修改默认。

## 12. 待决事项

1. **预留释放证据。** 选项：宿主终态证明；运维"无法再花费"声明；带自动释放的固定 TTL。
   建议：宿主终态证明加有审计的运维声明，不设按时间释放——释放一笔在途预留会直接导致超支。
   只有出现宿主永远无法证明终态的证据，才重新考虑 TTL。
2. **`worst_case_tokens_per_turn` 放在哪里。** 选项：按 scope、按宿主 profile、或两者兼有
   且 scope 优先。建议：宿主 profile 给默认值，scope 可下调。需要 M3 的宿主调研。
3. **agent 级上限是否继承 Goal。** 建议：继承，有效上限取最小值，与间隔策略一致。等待
   设置界面的设计。
4. **成本覆盖缺口。** 建议：在 provider 于主路径上报花费之前，美元上限保持 opt-in；不做
   价格回填。

---

## 附录 A：执行账本（非规范）

暂无实测切片。带日期的记录将放在
[`ledger/measured-spend-admission-v0/`](ledger/README.md)。

## 附录 B：决策记录

| 日期 | 决策 | Owner / 批准 | 备选 | 变更章节 |
| --- | --- | --- | --- | --- |
| 2026-12-05 | 在现有准入与 usage 接缝上提议实测花费上限 | RFC 作者，待维护者评审 | 独立计费账；仅单轮预算 | 1–12 |

## 附录 C：证据登记

| 证据 id | 断言 | 基线 | 产物或命令 | 结果 |
| --- | --- | --- | --- | --- |
| E1 | 准入只使用 slot | `14a63ddb0` | `loopx/control_plane/quota/settlement_readback.ts`、`run_decision.ts` | 已验证 |
| E2 | 用量采集已交付且仅用于展示 | `14a63ddb0` | `usage_collector.py`、`runtime_summaries.py` | 已验证 |
| E3 | 间隔 RFC 排除 token 上限 | `14a63ddb0` | `automatic-execution-admission-v0.md` 第 3 节 | 已验证 |
| E4 | 路线图把该缺口记为 P1-2 | #9852 | issue 正文 | 已验证 |

## 附录 D：被否决或被替代的方案

第 6 节记录的备选仍约束设计，因此留在正文。若 usage 账有一天不再是唯一测量来源，
计费账方案可以重新开启。
