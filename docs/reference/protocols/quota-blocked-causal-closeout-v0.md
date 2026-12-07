# Blocked causal Turn closeout / 因果等待的阻塞 Turn 结算

## English

An admitted advancement Turn can discover a real dependency and register a
`monitor_changed:<todo_id>` or `todo_done:<todo_id>` wait with an independently
runnable successor. Previously, blocked no-spend closeout accepted only a
1–30-minute `resume_at` retry. A valid causal wait could therefore leave the
original Turn unsettled and prevent independent work.

The existing TypeScript quota settlement owner now accepts either the bounded
retry or a `quota_blocked_causal_wait_v0` proof. Python transports current Todo
facts; it does not implement a second wait decision. The existing
`quota.settlement.read` method distinguishes the preflight request schema
`loopx_quota_blocked_wait_request_v0` from ordinary durable readback.

- Preflight recomputes the existing Todo resume condition from the current
  waiting Todo and its unique registered dependency. The waiting Agent Todo
  must remain open or deferred, active and pending. A monitor must remain open, have a
  captured non-negative generation, and still match that baseline exactly.
  A completed, archived, missing, self-referential, malformed or stale target
  is not proof; the monitor's current generation must be explicit.
- The writeback freezes only those dependency facts and an observation clock.
  Exact Goal/Agent/Todo/Turn identity, the admitted guard, a typed blocked
  observation and the durable writeback receipt remain mandatory. Historical
  readback uses the frozen facts, not today's dependency state.
- Closeout returns `typed_blocked_writeback_no_spend`, with validation and
  durable-writeback receipts, no debit and no delivery credit. Exact refresh
  retry replays the same result. A later spend request is a no-op for this
  already-closed identity; an existing debit is never erased.
- The Todo remains unfinished with its original completion validator and canonical
  wait. A fresh Turn can select independent work; existing Todo resume semantics
  still decide when this Todo is ready. Do not replace a causal dependency with
  a short timer, force an early monitor poll, or treat closeout as completion.
- Legacy `quota_blocked_retry_v0` and the promoted Turn-owned five-minute retry
  retain their previous behavior. Old runtimes cannot recognize causal proofs;
  finish/reconcile them with a compatible runtime before rollback. Do not remove
  a writer fence or rewrite historical receipts.

The affected user path is CLI/managed-Turn blocked writeback and settlement
readback, not a new configuration. Dashboard already reads canonical
`resume_when`, `resume_ready` and resume receipts; Chat/Lark Todo actions use
the same Todo update owner. These projections do not change, so this slice
adds no frontend control, Lark command or separate UI authority. File and SQLite
CLI/provider acceptance checks both dependency kinds, replay, no debit,
original validator preservation and independent next-Turn selection. It does
not claim live research adoption or PostgreSQL qualification.

### Admitted autonomous-replan closeout

An admitted autonomous-replan Turn has an obligation binding rather than a Todo
binding. Its existing replan owner can accept a concrete blocker or a fresh
evidence-linked path while the underlying work remains unqualified. Previously,
the verified blocked writeback still required a quota spend because the
no-spend readback recognized only Todo-bound attempts.

The same TypeScript settlement owner now recognizes that qualified blocked
replan. The original guard's selected obligation, exact Goal/Agent/Turn, typed
blocker/evidence and observation fingerprint, accepted semantic delta and
satisfied semantic-closeout checkpoint must agree with the durable writeback.
The existing `typed_blocked_writeback_no_spend` result closes only that Turn.
No Todo, wait clock, source observation, delivery credit or completion is
created. Exact replay and a later spend request cannot add a debit; an already
committed debit remains intact. Capability retirement keeps its separate guard
and proof requirements.

This is settlement qualification, not a new wait or acceptance policy. Current
canonical resume conditions still decide when work becomes runnable; independent
work and genuine uncovered gaps retain ordinary admission. A blocker string,
stale or rejected semantic ACK, mismatched fingerprint, missing checkpoint or
missing durable receipt cannot qualify. Existing source-qualified historical
writebacks can be read using their original receipts without rewriting history.
Older runtimes may still request a spend for this binding; reconcile it with a
compatible runtime before rollback rather than paying or rewriting the receipt.
CLI and managed heartbeat consume the same settlement result; no frontend
control, Lark authority, configuration or Python decision owner is added.

### Registering a source-satisfied successor

External-wait authoring recomputes a successor's `todo_done` or
`monitor_changed` condition from the same locked Todo snapshot using the
existing typed resume evaluator. A completed dependency (including archived
history) or a strictly advanced monitor generation can therefore serve as the
runnable successor without clearing its condition. A pending, missing,
self-referential or invalid dependency still rejects the whole edit without
writing. Caller-supplied `resume_ready` no longer admits work: it is a display
projection, not proof. The default change affects CLI, native planning and the
shared Chat/Lark Todo update owner; no activation switch or new authority is
added. PR, capacity and clock conditions lack evidence at this authoring
boundary and remain rejected as successor proof. Their ordinary scheduling
semantics are unchanged. Dry-run and canonical operation replay keep their
existing behavior; live host and packaged App/Lark adoption are separate checks.

A resolved monitor wait can be re-armed with one `todo update`. Pass
`--clear-resume-when` with the same `--resume-when monitor_changed:<todo_id>`
(including any scope) and an independent runnable `--successor-todo-id`.
The update binds the current generation without making the parent runnable in
an intermediate state. A pending condition or changed monitor/scope rejects the
replacement. With an update operation id, replay returns the original receipt;
a later material change can still resume the parent.

### Suspending leased work

For an open, leased Agent Todo, the current claim/lease owner can use the
existing `todo update` command with `--status deferred --resume-when
 todo_done:todo_dependency --reason "Dependency pending"` and the current
`--task-lease-idempotency-key` / `--task-lease-expected-version`. Submit only
those lifecycle fields. Todo deferral and lease release commit in one provider
CAS, in legacy as well as hard-lease mode when retained lease lineage exists.
Dry-run changes nothing; retry replays the receipt. Ownership, scope, work
requirements and completion validation cannot be amended through this path.
Monitor-driven automatic waiting retains `status=open`; its existing authoring
contract rejects deferral so a generation change can make it runnable again.
Reopen explicitly deferred work with `--status open --clear-resume-when`.
The next edit follows the current mode's admission; the old proof remains invalid.
Submit this resume separately from note/evidence or work-requirement edits,
using a fresh `--update-operation-id` and current
`--update-expected-provider-revision`. Review the wait's resolution first;
the diagnostic retry is not evidence that it resolved. The existing lifecycle
retires inactive lease lineage atomically while preserving its version/epoch.
A live lease must be released first. A bundled edit's recovery names this
separate resume only when the current lifecycle fence permits it; explicit old
proof and foreign/excluded/bound actors remain rejected. After resuming, acquire
a fresh lease and use its returned proof for the pending edit when the mode
requires execution fencing. Under `soft_claim`, a permitted owner copy edit uses
no old proof or replacement lease; other edits retain their own admission.

A `pr_merged` condition is still a valid Todo scheduling condition, but a PR
number alone is not a qualified blocked-closeout proof. Register a real
monitor or dependency Todo and use `monitor_changed` / `todo_done` for causal
closeout. Unsupported PR waits now name this recovery route explicitly.

### Unavailable Monitor observation

An admitted open Agent `continuous_monitor` on supported Markdown or canonical
authority may discover that its observation cannot be obtained. Close the original Goal/Agent/Todo/Turn
with `refresh-state --delivery-outcome outcome_gap --progress-result-class
blocked`, a stable blocker ID, evidence IDs and a normal vision decision. Do not
invent a `monitor-poll` hash, record control metadata as an account observation,
or spend. The existing settlement plan exposes this path.

The same typed quota owner freezes `quota_monitor_unavailable_v0` in the existing
`blocked_retry` receipt slot, with `observation_available=false` and the Monitor
scope. Exact admission, identity, evidence and durable writeback still gate
`typed_blocked_writeback_no_spend`. This closes only the attempted Turn: the Todo
stays open; `last_checked_at`, `next_due_at`, result hash, material generation,
cadence and expiry remain unchanged. It creates neither a retry clock nor an
advancement wait, material successor, completion or delivery claim. Existing
advancement retry/causal-wait semantics and genuine committed polls retain their
behavior. A committed poll cannot be rewritten as an unavailable attempt.
Conversely, a committed unavailable closeout rejects a later material or
non-material poll on that same exact Turn binding before provider writeback,
including dry-run provider plans. Use a freshly admitted Turn for a new
observation; its poll cannot change the original frozen closeout. Genuine poll
replay and independently admitted auxiliary Monitors remain valid.
A stored poll transaction may already have committed its provider observation
while its quota ledger is still pending. Unavailable closeout rejects that
competing outcome until the exact poll is recovered or its owner proves no
effect. Preserve the original transaction and business receipts; do not erase
them or close the attempt by claiming that its observation was unavailable.
New exact-source pending receipts retain their existing GoalRef. Foreign durable
or scoped pending receipts do not prove a current instance's observation. A
historical pending receipt lacking GoalRef in an exact-source context requires
owner reconciliation; it remains preserved. Alias-scope recovery keeps its
existing compatibility.

Exact replay returns the frozen receipt, with no duplicate writeback or debit.
After closing the original effect, reenter the current recovery host Turn to
select independently eligible work; do not create a third identity or rebind the
old one. Missing capability admission or evidence and wrong bindings still fail.
Markdown, File and SQLite CLI acceptance covers this recovery, preserved observation
fields, capability restoration, committed-poll rejection and zero debit.
PostgreSQL and live host adoption remain separate qualifications. Before rollback,
reconcile these receipts using a runtime that recognizes the new proof.

This is a bounded R1/S2/S10 recovery slice in the existing quota owner. The legacy
`isBoundedBlockedRetry` entry point remains for active callers, but now qualifies
Monitor unavailable proofs as well; only the advancement schema projects a
bounded retry. No Python decision owner, new switch, frontend control or Lark
authority is added. App/Chat consume the same CLI settlement guidance; their
packaged surfaces are not qualified by the CLI tests.

## 中文

已准入的 advancement Turn 可以发现真实依赖，以
`monitor_changed:<todo_id>` 或 `todo_done:<todo_id>` 登记等待，并保留独立可执行
的 successor。过去无扣额阻塞结算只支持 1–30 分钟 `resume_at`，合法因果等待
反而会卡住旧 Turn 和独立工作。

现有 TS quota settlement owner 新增 `quota_blocked_causal_wait_v0` 核验，Python
只传当前 Todo 事实，不另建判断源。`quota.settlement.read` 依据
`loopx_quota_blocked_wait_request_v0` 区分预检与原持久结算读回。

- 复用 Todo resume owner，以当前 open 或 deferred、active、pending 的 Agent Todo 与唯一注册
  依赖重算条件。Monitor 须仍开放，非负 generation 与登记基线精确相等；目标
  已完成、归档、缺失、自引用、格式错误、代际推进／倒退或陈旧投影均不算等待
  证明；Monitor 当前 generation 必须显式存在。
- 写回冻结必要依赖事实与观察时间；仍要求精确 Goal/Agent/Todo/Turn、准入 guard、
  typed blocked observation 及持久回执。历史重放不按今天的依赖状态重开旧 Turn。
- `typed_blocked_writeback_no_spend` 仅含 validation 与 durable-writeback 回执，
  不扣额、不计交付进展。精确刷新幂等重放；已关闭身份的 spend 请求不再追加，
  已有真实扣额不会被抹去。
- Todo 保持未完成、原验收器和 canonical 等待不变。新 Turn 可选独立工作；何时恢复
  仍由原 Todo resume 语义判断。不得用短定时器替换依赖、强迫提前 poll，或将
  Turn 结算当成 Todo 完成。
- 保留旧 v0 有界等待与 promoted Turn 自有五分钟重试。降级前须用兼容运行时
  完成或核对因果回执；不删除 writer fence，不改写历史。

产品入口变化是 CLI／managed Turn 的阻塞写回和结算读回，不是新增配置。
Dashboard 已消费 canonical 等待与回执，Chat／Lark 仍复用 Todo update owner；
不新增前端控件、Lark 命令或独立 UI 权威。File、SQLite 的真实 CLI／provider
验收覆盖两种依赖、重放、零扣额、原验收器保留与下一 Turn 独立选择；不据此
宣称投研真实采用或 PostgreSQL 资格已通过。

### 已准入的自主重规划收尾

已准入的 autonomous-replan Turn 绑定 obligation 而非 Todo。既有 replan owner
可能在底层工作仍未满足验收时，接受具体 blocker 或带证据的新路径决策。过去虽然
阻塞写回及收据已核验，no-spend 读回只识别 Todo 绑定，仍会要求扣额。

现有 TypeScript settlement owner 现在识别这种已合格的阻塞重规划：原 guard 选定的
obligation、精确 Goal/Agent/Turn、typed blocker/evidence 及观察 fingerprint、已接受
semantic delta、满足的 semantic-closeout checkpoint 与持久收据必须一致。沿用
`typed_blocked_writeback_no_spend`，只关闭本次 Turn，不生成 Todo、等待时钟、来源
观察、交付信用或完成声明。精确重放及后续 spend 请求均不追加扣额；已有真实扣额
保留，capability retirement 仍需其独立 guard 和证明。

这修正结算资格，不改变等待或验收规则。canonical 恢复条件仍决定何时可执行，独立
工作和真正未覆盖的缺口保持严格准入。单独 blocker 文本、过期或被拒绝的 semantic
ACK、错配 fingerprint、缺 checkpoint 或持久收据均不合格。已有合格历史写回可按
原收据读回，不改历史。旧运行时可能仍要求这类绑定扣额；回滚前须用兼容运行时
核对，不得为旧提示补扣或改写收据。CLI 与 managed heartbeat 消费同一结果，不新增前端控制、
Lark 权限、配置或 Python 决策源。

### 登记源证据已满足的后继

external-wait authoring 复用既有 typed resume evaluator，从同一份锁定的 Todo
快照重算后继的 `todo_done` 或 `monitor_changed` 条件。已完成的依赖（包括归档
历史）或严格超过基线的 monitor generation，可合法承接工作，无须删除后继的
等待条件。尚未满足、缺失、自引用或非法依赖仍整体拒绝且不写入。
`resume_ready` 是展示投影，调用方提供的值不再授权后继。这项默认行为调整覆盖
CLI、native planning 及同源 Chat/Lark Todo update owner，不新增开关或权限。
PR、capacity 和 clock 条件在此 authoring 边界缺少证据，仍不能靠展示字段承接；
它们的普通调度语义不变。Dry-run 与 canonical 操作重放沿用原契约，本机 Host
及打包 App/Lark 采用须分别验收。

监控等待已满足时，`todo update` 可一次重挂等待。同时传入 `--clear-resume-when`、
相同的 `--resume-when monitor_changed:<todo_id>`（含原有范围）和可独立运行的
`--successor-todo-id`。写入绑定当前代次，父待办不会在两次写入之间进入可执行队列。
条件尚未满足、监控对象或范围有变更时拒绝替换。使用更新 operation id 重放会返回原回执，
下一次真实变化仍可恢复父待办。

### 有租约任务的延期

当前 claim／lease 持有者可沿用 `todo update`，只提交 `--status deferred`、
`--resume-when todo_done:todo_dependency`、`--reason`，并带当前
`--task-lease-idempotency-key` 和 `--task-lease-expected-version`。
TS 在一个 provider CAS 内同时延期 Todo、释放租约；保留租约历史的 legacy
模式也适用。Dry-run 不写入，重试重放原回执，不允许夹带任务内容、权限或验收修改。
`monitor_changed` 的自动等待仍须保持 open，代际变化后才能自动进入可执行队列；
其原有 authoring 规则继续拒绝延期。显式延期的普通依赖任务恢复时用
`--status open --clear-resume-when`；剩余编辑遵循当前模式的准入，旧证明仍失效。
恢复应与 note/evidence、工作要求编辑分开，使用新的
`--update-operation-id` 和当前 `--update-expected-provider-revision`。
先核实等待条件已解决；诊断中的重试入口不证明条件已满足。既有生命周期以同一
CAS 结清非活跃租约，并保留 version/epoch；活跃租约须先释放。只有当前生命周期
允许时，捆绑编辑的拒绝结果才指出单独恢复路径；显式旧证明、外来 claimant、
excluded/bound 限制仍拒绝。恢复后，模式要求执行 fencing 时获取新租约，以返回的新证明提交剩余编辑。
`soft_claim` 中允许的 owner 文案编辑不使用旧证明，也不获取替代租约；其他编辑仍按原准入规则。

`pr_merged` 仍是合法的调度等待条件，但 PR 编号本身不能证明阻塞结算所需的
真实依赖。应登记实际 monitor／依赖 Todo，以 `monitor_changed`／`todo_done`
完成因果结算；错误信息明确给出此恢复路径。

### Monitor 观察不可取得

受支持的 Markdown 或 canonical authority 上已准入、开放的 Agent `continuous_monitor`，可能在尝试中
发现无法取得观察。用原 Goal/Agent/Todo/Turn 调用 `refresh-state`，提供
`outcome_gap`、typed `blocked`、稳定 blocker、证据 ID 与正常 vision 决策，沿既有
计划关闭本次尝试。不得编造 poll hash、把控制元数据记成账户观察或扣额。

同一 TS quota owner 在既有 `blocked_retry` 回执槽冻结
`quota_monitor_unavailable_v0`、`observation_available=false` 与 Monitor 范围；
精确准入、身份、证据和持久写回仍是无扣额结算门槛。只关闭原 Turn，Todo 仍开放，
检查/到期时钟、hash、material generation、cadence 与 expiry 不变。不生成重试时钟、
advancement 等待、material successor、完成或投递声明。旧 advancement 重试/因果等待
与真实 poll 保持原行为；已提交 poll 不能改写为不可观察尝试。
反向提交顺序也互斥：不可观察结算已提交后，同一精确 Turn 身份的 material 或
non-material poll 在 provider 写回前拒绝，dry-run 也不返回可写入计划。
新观察须使用重新准入的新 Turn；它的 poll 不改变原冻结结算。
真实 poll 的幂等重放及独立准入的 auxiliary Monitor 仍可执行。
持久 poll 事务的 provider 观察可能已经提交，而 quota ledger 仍处于 pending。
不可观察结算须拒绝这一竞争结果，先恢复原精确 poll 或由其 owner 证明无 effect。
保留原事务及业务回执；不能删除它们或声称观察不可取得以关闭该尝试。
新 exact-source pending 回执保留既有 GoalRef；其他实例的 durable 或带作用域的
pending 回执不证明当前实例的观察。exact-source 环境下，历史 pending 缺 GoalRef
时须核对原 owner 并保留回执；alias 作用域沿用既有恢复兼容。

精确重放返回冻结回执，不重复写回或扣额；原 effect 关闭后，重新进入当前 recovery
host Turn 可选择独立合法任务，不新造第三身份或重绑旧 Turn。缺准入能力、缺证或错绑
仍拒绝。File/SQLite 的真实 CLI 验收覆盖恢复、观察字段保留、能力恢复、已 poll 拒绝与
零扣额；PostgreSQL、本机真实采用及 App/Lark 打包入口仍分阶段验收。降级前用支持新
证明的运行时核对回执。

这是既有 quota owner 的 R1/S2/S10 有界修复，兼容保留活动调用者使用的
`isBoundedBlockedRetry` 名称；只有 advancement schema 产生有界重试投影。
不新增 Python 判断源、开关、前端控件或 Lark 权威；CLI 计划提供同源说明。

### Receipt-owned retry projection / 回执所属的重试投影

A promoted blocked `outcome_gap` Run can own a five-minute retry while its
canonical Todo remains OPEN with no `resume_when`. Quota selection overlays the
wait only for the same Goal/Agent/Todo, until the original due instant; a newer
work Run supersedes it. The read-only projection now retains `blocked_retry`
with the original `turn_instance_id`, source and clocks. The existing typed
Todo frontier owns the earliest deadline before display compaction; thin
scheduler output carries `pending_retry` from that same result.

When that retry temporarily removes the only executable work, an independently
open `user_action` remains a notice rather than becoming the reason work must
wait. Execution still waits: `must_attempt_work=false`, no delivery or spend.
The scheduler caps quiet/human/agent-scope/monitor waiting to the original retry
horizon, then applies the existing owner cadence floor. A real user gate still
blocks work. The wakeup is a quota recheck, not execution permission or an
exact-time promise; all current gates, claims and leases must be read again.
At or after due, the temporary overlay disappears without a maintenance write.

CLI and managed heartbeat packets share this projection. This is a backend
prerequisite: packaged Dashboard and live Lark rendering/adoption are separate
acceptance stages. No new timer, authority, setting, canonical Todo field,
financial clock, or automatically executing display action is introduced.

Status CLI and HTTP now consume the same per-agent retry projection before
building their Todo index. The task inspector displays the recorded time,
original retry-check deadline and original Turn. Its `resume_condition`
contains the read-only `blocked_retry` provenance so existing structured readers
can retain it. At the deadline, or after a superseding work Run, the projection
disappears on the next status read; no Todo or receipt is rewritten. Canonical
waits, foreign claims and unrelated work retain their existing behavior.
This adds no execution button, permission, timer or debit. Lark transports can
read the same status data; live Lark delivery remains separately qualified.

原生 blocked/outcome_gap Run 可以拥有五分钟 retry，而 canonical Todo 仍为
OPEN、没有 resume_when。临时选择投影只作用于同一 Goal/Agent/Todo，到原到期
时点即消失；更新的工作 Run 会替代旧等待。blocked_retry 保留原 Turn、来源和
时钟，typed Todo frontier 在显示压缩前选定最早时点；精简 scheduler 包的
pending_retry 来自同一结果。

retry 暂时移除唯一可执行工作时，独立 user_action 仍是提醒，不是恢复工作的
前置门禁。此时仍不执行或扣额。scheduler 先按原 retry 时点收紧等待，再应用
既有角色间隔下限；真实用户门禁继续阻塞执行。唤醒只意味着重新读取 quota、
claim/lease 与当前门禁，不授权执行，也不承诺精确时刻运行。到期不需修改原
Todo 或回执。CLI/heartbeat 同源；打包 App、真实 Lark 展示与采用仍须分别验收。

status CLI／HTTP 现在于构建 Todo 索引前消费同一角色 retry 投影。既有任务详情
显示原记录时间、重试资格核验时点与原 Turn；`resume_condition.blocked_retry`
保留只读来源，结构化读者可继续传递。到期或被新工作 Run 替代后，下次 status
读取即移除投影，不改原 Todo／回执。canonical 等待、其他 claimant 及独立工作
保持原行为；不增加执行按钮、权限、计时器或扣额。Lark 可复用同源 status 数据，
真实送达仍需单独验收。
