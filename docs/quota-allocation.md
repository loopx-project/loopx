# Compute Quota

LoopX should own compute allocation across projects. The first version
should stay deliberately simple: each goal gets one compute quota number, and
automations or controller ticks use that number to decide how often the goal may
consume agent time.

This replaces the current ad hoc pattern where priority is encoded only by
changing automation periods. A timer can wake the executor, but the product
policy should live in LoopX.

## Read-only observation scope

`loopx quota status --goal-id example` and `loopx quota plan --goal-id example`
collect only the selected Goal's status and history. Previously these commands
silently ignored `--goal-id` and collected the whole registry. The selector now
also partitions the optional status projection cache; it is not an output-only
filter. Omitting it retains the global view and ordering.

Scoped JSON includes `goal_filter`. Its counts, groups and `next_automatic_turn`
describe that selected Goal only, not its rank among all Goals. An unknown or
unregistered Goal returns `status=goal_not_found` and a nonzero exit code.
Goal selection reuses the existing status health contract: unrelated Goal-local
errors are outside the query, while applicable global errors remain visible.
Observation neither opens a Turn nor grants execution/spend authority; use
`quota should-run` with the current lane's identity for execution admission.
`status_projection_envelope` retains the TS-owned source freshness and coverage
of that observation, including explicit cache use; the Markdown view shows it.

`quota status/plan --goal-id` 现在按指定 Goal 收集状态与历史，缓存也按同一范围隔离；
之前会静默忽略选择器并读取全部 Goal。不传仍是全局视图。定向结果中的计数、分组和
`next_automatic_turn` 只针对该 Goal，不代表全局排名；不存在或未注册的 Goal 明确
报错。沿用既有 status 健康合同，保留相关全局错误。这是只读观测，不创建 Turn、
不授予执行／spend 权限，不能代替带当前身份的 `quota should-run`。

## Product Scope

Host-denied local Effect runtime access fails closed with
`quota_runtime_permission_denied`. The client preserves the pre-dispatch
permission failure without retrying it as a transient connection error. Locator
discovery and readiness preserve the same diagnostic and recovery guidance; a
startup whose locator becomes denied stops its newly owned process. Retry
the same registry, Goal, Agent and Turn through host-approved access; do not
enable optional capabilities, replace authority or spend before guard success.
A method such as `capabilities.pr_review.configuration` can be called to
normalize stored configuration during generic collection; its name is not
evidence that PR review ran. When this method or `explore.configuration.plan`
loses a response, repeat the configuration calculation with current inputs.
The calculation returns a value in memory and has no durable receipt.
On POSIX, a read-only diagnostic can use the supported process-local
`LOOPX_EFFECT_RUNTIME_TRANSPORT=stdio` transport if the shared runtime
times out. Check any enclosing command for its own effects. For operations
that may have written state, recover the original receipt before replay.

In v0.1, quota means **compute quota only**.

It does not decide human reward, write approval, production permission, or
operator gate outcomes. Those remain separate LoopX states.

Compute quota answers one question:

> Out of the available automatic agent time, how much should this goal be
> allowed to consume?

Examples:

- `1.0`: full duty cycle. If the controller checks hourly, this goal is
  eligible on every healthy check for the full 24-hour window. With the default
  minute-granularity accounting, `1.0` means `24 * 60 = 1440` automatic compute
  minute-slots.
- `0.5`: half duty cycle, roughly 12 hours per day or half of scheduling
  minute-slots.
- `0.3`: 30% duty cycle, roughly 7.2 hours per day or 30% of scheduling
  minute-slots.
- `0`: compute-paused. This is a **Goal-level hard pause**: the goal stays
  visible but receives no automatic Codex turns, and `quota should-run` returns
  a single authoritative paused contract. Because the pause is a typed terminal
  decision evaluated before any selector lane is built, no capability-bridge,
  workspace, replan, monitor, or inbox lane can leave a contradicting execution
  signal underneath it (`should_run=false`, all automatic permissions false,
  `DONT_NOTIFY`, scheduler never `run_now`, no quota spend). Set it with
  `loopx configure-goal --quota-compute 0`; negative values are rejected.

  This is different from a single agent's `monitor_only` work mode.
  `quota.compute=0` pauses the **whole Goal** for every agent and every lane;
  `monitor_only` is a per-agent lane state where one agent still runs bounded
  read-only monitor polls while the Goal itself remains active for other work.

The number can be interpreted as either a duty cycle or a relative weight,
depending on the executor:

- per-goal automations can turn `0.5` into "run on about half the ticks";
- a shared controller loop can use the same number as a weighted selection
  ratio between eligible goals.

<a id="goal-review-cadence"></a>

## Autonomous Replanning Cadence

Fresh autonomous replan work shares the Goal's compute window. Once
`spent_slots >= allowed_slots`, its extra allowance is **zero**: `quota should-run`
returns the existing typed `throttled_skip` action rather than admitting a
replan wakeup. A pending replan remains pending until rolling-window accounting
restores allowance or the owner increases the existing compute budget. This
also applies when a focus or external wait masks the exhausted window. Replan
still precedes monitor quiet and lane waits while compute remains available.
Recovery of a positively admitted replan keeps its original Goal, Agent, Turn
and obligation when the window later fills. Verified writeback still uses the
original settlement plan, including qualified no-debit closeouts. If the
spend owner rejects the debit because the window is full, retry that same
settlement when allowance returns. Owner Stop and zero compute pause
automatic execution.

新的自主重规划与 Goal 共用算力窗口。`spent_slots >= allowed_slots` 时，额外额度为
**零**；`quota should-run` 使用现有的 typed `throttled_skip`，不再为待处理的重规划
唤醒模型。等待滚动窗口恢复额度，或 owner 提高已有算力预算后重新判断；focus 或
外部等待不会豁免这一限制。有剩余额度时，重规划仍优先于 monitor quiet 和 lane wait。
已有准入收据的重规划在额度用尽后仍按原 Goal、Agent、Turn 和义务恢复；已验证的
写回沿原结算计划收尾，仍支持符合条件的免扣额收尾。扣额责任方因窗口已满拒绝扣额时，
等额度恢复后重试同一笔结算。Owner Stop 和零算力暂停自动执行。

The product and benchmark runners default to autonomous replanning after **6 settled effective
work Turns** in both standard and fine-grained modes. This changes the previous
product threshold of five Turns and benchmark threshold of three Turns. Replanning
can occur while a long Todo remains open; it does not count completed Todos.
TurnEnvelope is not required. These are deterministic thresholds, not random
averages or counts of model messages, tool calls, or heartbeat wakeups.

When cadence alone triggers autonomous replanning, check the evidence first.
An explicit, eligible advancement choice in `quota should-run` or `turn run-once`
can combine the replan and the work in one Turn. This includes a runnable
Todo created before binding. Follow the projected workspace and claim checks.
When `writeback_contract.periodic_review` is offered, choose once in
`agent_vision.periodic_review`. Copy the context and obligation IDs and set
`review` to a boolean. With `true`, review now and submit the evidence-linked
`stride_decision` even if the route stays unchanged. With `false`, omit the
stride, retain the bound active Todo and give an evidence-linked `continue`
or `no_change` path. If the previous decision continued that same Todo
(`continue` or `no_change`), include in `path_delta.evidence_refs` a canonical
`evidence_ref` for its subsequent work. Look in `decision_followthrough`
under `ordinary_work.evidence` or `observations`. The record must have a
matching Todo settlement identity and report `outcome_progress` or
`primary_goal_outcome`. A typed observation must be `advanced`. This checks
attribution only. Adding a descriptive plan entry leaves the binding intact.
Other requirements for a full review still apply.
When `decision_followthrough` contains an attributable subsequent record for the
bound Todo, `previous_review` must cite its canonical `evidence_ref` and classify
at least one of `adoption`, `information_gain`, or `goal_gain` from that evidence.
Keeping all three values `unknown` is reserved for the honest no-history case;
a citation alone does not turn an all-unknown review into an evaluation. If a
record belongs to another Todo, omit it and reassess the bound Todo instead.
If progress is uncertain, choose `true` and reassess
without having to switch tasks.

At writeback the bound Todo itself must still be runnable
for the agent. Another runnable Todo cannot substitute for it. Other triggers
keep their existing gates.
Validate and settle the work once. Retry the original effect on interruption.
A recommendation, planning-only receipt or outstanding settlement grants no delivery authority.
Managed Chat can answer a periodic review and validate a selected Todo in
one invocation when the task has a declared validator. Launch rechecks the
same open Todo, obligation and explicit delivery grant. A missing grant
cannot authorize work. Without a selected, independently verifiable task,
Chat retains the read-only governance path.

The receipt's `autonomous_replan_ack.semantic_delta.periodic_review` records the
observed choice. An older full stride without a choice remains valid with
unknown intent. The references identify the decision point and do not guarantee
replay. Compare branches only in isolated copies of a recoverable starting state
with the same budget, model, inputs and acceptance checks. One production outcome
cannot establish the benefit of the other branch.

仅因周期到期而触发自主重规划时，先检查证据。通过上述入口明确选中可执行的推进任务后，
可以在同一轮完成自主重规划和交付，包括绑定前合法新增的任务。仍需通过工作区和认领检查。
若回写契约提供选择，在 `agent_vision.periodic_review` 复制上下文和义务标识，回答一次。
选 `review=true` 就在本轮复盘，即使保留路线也须提交有证据的步幅决策。选 `false`
则省去步幅决策，用证据说明继续或不变。若上次决策已对同一任务选择 `continue` 或
`no_change`，本次 `path_delta.evidence_refs` 要引用该任务在上次决策后的进展记录。
从 `decision_followthrough` 的 `ordinary_work.evidence` 或 `observations` 选取原始
`evidence_ref`。记录须匹配任务结算身份，结果为 `outcome_progress` 或
`primary_goal_outcome`，如有类型化观察则须为 `advanced`。此检查只确认归属。
附加计划说明不改变原任务绑定，仍须遵守其他完整复盘要求。
若 `decision_followthrough` 已有该绑定任务的可归属后续记录，
`previous_review` 必须引用其规范 `evidence_ref`，并基于该证据至少判断
`adoption`、`information_gain`、`goal_gain` 其中一项。三项全为 `unknown`
只适用于确实没有后续记录的诚实未知；仅有引用不能把全 unknown 变成复盘。
如果记录属于另一个 Todo，应忽略它并重新检查绑定任务。
进展存疑时选 `true` 复盘，仍可保留原任务。写回时当前执行者仍须能执行所保留的绑定任务，
其他可执行任务不能替代它。
其他触发条件的门禁保持不变。验证工作后只结算一次，中断时恢复原效果。
推荐项、纯规划回执或待结算记录均不授权交付。
Chat 分别验证只读重规划和任务交付，因此会在绑定任务前请求重规划。重规划通过后，
Chat 可以在同一次对话轮次中继续执行已选任务。

回执的语义增量记录实际选择。旧版完整步幅记录仍有效，缺失选择时意图未知。
引用只标识决策点，不保证可以重放。分支对照需从可恢复的同一状态隔离运行，
保持预算、模型、输入和验收标准一致。一次生产结果无法证明另一分支的收益。

When a replan retains an open Todo, managed sessions continue on its existing
revision. The eighth Turn has no special meaning. Quota sets the cadence and
admits each new Turn. The Turn controller qualifies execution and settlement
evidence. The managed host wakes the session and dispatches one admitted step.
If a later attempt on the same revision survives a missing chat receipt,
dispatch waits for the missing evidence. Restoring the receipt lets the
controller check the next step without replaying the earlier work.
Explicit budgets, stops, leases and retry limits still apply. Persisted
`periodic_review_due` and `.review.N` identifiers remain readable. Here they
refer to autonomous replanning, separate from PR and inbox material reviews.

自主重规划保留当前 Todo 时，托管会话沿用原修订继续推进。第八轮没有额外的
等待或重规划。Quota 决定周期与每轮准入，Turn Controller 核验执行和结算证据，
托管宿主唤醒会话并调度获准的一步。显式预算、停止、租约和重试限制仍然有效。
若同一修订仍有后续尝试记录，但中间的聊天回执缺失，托管会话暂停派发。
恢复原回执后，控制器重新核验下一步，避免重放已完成的工作。
历史标识 `periodic_review_due` 和 `.review.N` 保持可读，此处指自主重规划，
与 PR 评审、收件箱材料审阅相互独立。

The shared TypeScript history owner counts distinct, settled work Turns for the
same Agent after its latest accepted replan acknowledgement. An accepted negative
work result can count; observation-only polls, duplicate retries, unspent
writebacks and missing settlement receipts cannot. At the threshold, the next
quota evaluation creates `periodic_review_due` through the existing replan path.
For an explicitly selected Agent, receipt qualification uses that Agent's scope
before interpreting semantic settlement fields, including during status collection
for refresh and spend. A peer's invalid semantic receipt
does not block this count; selecting the affected Agent or an unscoped history
still reports the invalid receipt. This does not rewrite receipts or relax Goal
instance ownership and shared log integrity checks.
An evidence-based replan may retain the current approach. The Todo can stay
open and the Goal can remain in progress.
Review evidence from settled work for current source and acceptance applicability
before running another probe. Reuse applicable evidence; missing, stale or
insufficient evidence needs targeted verification. Do not repeat unchanged checks
only to document a replan. Explicit validation gates still apply.
The cadence does not interrupt a host, schedule a Turn, spend quota or grant
authority. The executor must settle work and re-enter quota before starting the
next work Turn for the replan obligation to take effect.

A reached periodic count alone does not preempt the latest same-Agent work's
accepted, unexpired receipt retry. The shared settlement owner qualifies that
retry and its original deadline. The counter stays unchanged.
The replan becomes due again at expiry. New work or evidence-driven triggers and
independent runnable Todos retain their normal paths; another Agent's wait
cannot suppress this Agent's replan.

The compact CLI packet may replace an identical Explore writeback-guidance
mirror with `result_writeback_guidance_ref`, pointing to the complete settlement
attachment in the same packet. Every clause remains available without another
guard call. Differing text, standalone Explore reads and `--include-detail vision`
retain the original guidance. This changes presentation, not work or settlement
obligations.

```bash
# Preview, apply, and read back an explicit Goal threshold (supported: 1–6).
loopx configure-goal --goal-id example --execution-replan-after-turns 5
loopx configure-goal --goal-id example --execution-replan-after-turns 5 --execute
loopx configure-goal --goal-id example

# Restore live device/default inheritance.
loopx configure-goal --goal-id example --clear-execution-replan-after-turns --execute
```

The Dashboard exposes **Goal review and stride** in the Capability Center for
both the device and selected Goal. The existing machine namespace
`todo_replan_cadence_machine_defaults_v2` stores `count_unit` (`effective_turns`
or `completed_todos`) and `count`. Existing v0/v1 configurations remain readable
without migrating them on inspection. The stride strategy is not configurable:
`evidence_conditioned_v1` is always on and adds evidence-conditioned scope and
route advice, with unchanged admission and semantic exits. There is no
`--execution-stride-strategy` flag, Dashboard selector or device field. A
`stride_strategy` value saved by an earlier release (`off` or
`evidence_conditioned_v1`) in a v2 device file or Goal profile still loads.
Device v2 saves retain the serialized field for runtime rollback. The editor
accepts cadence and planning settings. After upgrade, pending writebacks use
the current policy. See the
[replanning cadence contract](reference/protocols/goal-vision-replan-contract-v0.md#configure-review-cadence). It is built into the control plane and needs
no provider installation. The CLI, settings readback, quota decision and
writeback validation use the same effective configuration.

Precedence is **explicit Goal override → live device setting → product default**.
A Goal override is a complete unit/count value, not a field merge. Device writes
are revision-locked; removing the namespace restores six effective Turns.
Existing explicit Goal and device values retain their unit and count, including
five effective Turns and legacy completed-Todo settings. To retain the previous
product cadence, set `--execution-replan-after-turns 5` explicitly. Reading or
upgrading does not rewrite overrides. Clearing the Goal override restores inheritance. Goals without
any override adopt the new default on their next evaluation after upgrade;
this is a disclosed default behavior change, not a migration of historical data.
Already running benchmark attempts retain their frozen code and settings.

### Explicit completed-Todo cadence

For the former product behavior or a unit ablation, select completed Todos:

```bash
loopx configure-goal --goal-id example --execution-replan-after-todos 5 --execute
loopx configure-goal --goal-id example --clear-execution-replan-after-todos --execute
```

`execution_profile.replan_after_completed_todos` accepts 1–5; the retained Agent
projection has five recent completions. It counts same-Agent advancement Todos
with valid completion timestamps after the latest qualified outcome checkpoint.
Open Todos, other Agents' work and protocol steps do not count. At the threshold
it contributes `vision_outcome_checkpoint_required` with the completion count
and threshold. A checkpoint must satisfy the existing material-outcome and
acceptance-evidence rules; generic refreshes or unqualified ACKs do not reset
this window.
The closed-vision rule and existing lane arbitration remain in effect.

Only one counting unit applies to a Goal. The explicit legacy unit preserves
its completion/checkpoint semantics; it does not simultaneously trigger the
effective-Turn cadence. Other replan triggers remain independent. These include small
delivery streaks (two small deliveries in standard mode and five in fine mode),
long-open-Todo chains and Monitor-specific thresholds. The explicit
completed-Todo path also triggers a replan after six distinct material
run records for the same Agent. The effective-Turn path requires verified
settlements. Retries of a single Turn count at most once in either path.

产品与 benchmark 默认统一为 6 个已结算有效工作 Turn，此前分别为 5 个与 3 个。
长 Todo 未结束也能触发自主重规划，不依赖 TurnEnvelope，不按工具调用或空轮询计数。
Goal 显式设置优先，其次是设备设置；清除两层覆盖才恢复产品默认。显式 Turn 与
旧 Todo 配置保留原单位和次数，升级不改写；显式设置 5 个 Turn 可保留旧产品周期。
没有覆盖的 Goal 则采用新默认。显式按已完成 Todo 计数时，同一个 Agent 的
6 条不同工作轮次的实质运行记录也能触发周期性自主重规划。按有效 Turn 计数时需要核验
结算凭据。两种方式下，同一轮的重试最多计一次。自主重规划时可依据证据
保留当前路线，不要求机械换方向，也不增加执行、配额或目标验收权限。

### Governed Turn Execution

`loopx turn plan` / `loopx turn run-once` is a separate execution surface from
fine-grained planning. A new Turn reads live quota, and successful material
execution goes through result validation, durable writeback, quota settlement,
and a fresh scheduler/quota readback. Its host result must declare an unchanged
path with a reason or a material replan with a bounded vision/path packet.
This path declaration is checked at each material Turn boundary; it is not an
automatic change of plan or independent proof of complete Goal acceptance.

The completed-Todo hyperparameter applies to the shared quota frontier and
write-time replan gate used by Turn execution. It does not change the per-Turn
result contract or count partial-progress Turns as completed Todos.

The separate [Turn Loop Controller](reference/protocols/turn-loop-controller-v0.md)
can request replan when a caller-provided budget for continued progress on one
Todo is exhausted. That budget has no default, and the `turn` CLI does not
invoke this controller or maintain that counter. `run-once` executes one Turn;
an outer caller still owns repeated execution. A completed-Todo threshold, a
per-Turn path declaration, and a same-Todo continuation budget are different
controls.

For a rejected autonomous replan, the Turn controller first verifies the
original execution, journal and absence of committed effects. Quota compares
the delivered context with the current context for the same obligation.
An unchanged basis or an uncertain outcome blocks a new attempt. On the first
confirmed rejection with changed evidence, the managed host honors a fresh
`run_now` without adding a minute. Quiet waits and repeated attempts retain
their backoff. The configured minimum interval and compute window still apply.
If a later Chat review or retry survives a missing receipt for the same
obligation, the host holds that chain until it can verify the original
receipt again.

自主重规划被拒后，Turn Controller 先核对原执行记录和日志，确认没有已提交的效果。
Quota 比较同一义务下已交付的依据和当前依据。依据未变或执行结果未知时，不能
重新派发。首次明确被拒且依据变化时，托管宿主按新的 `run_now` 执行，不再额外
等待一分钟。普通等待与连续尝试仍保留退避，最小执行间隔和算力窗口继续生效。
同一义务的早期 Chat 回执缺失时，若仍有后续复盘或重试记录，宿主会暂停这条
重试链，直到能重新核验原回执。

### Receipt-backed settlement progress

Turn-scoped `refresh-state` and `quota spend-slot` expose
`settlement_progress` from the TypeScript receipt readback. The states are
`identity_required`, `writeback_required`, `writeback_receipt_required`,
`spend_required`, `spend_receipt_required`, and `settled`. A durable run without
its matching receipt is incomplete. Ordinarily, `settled` certifies the
writeback/spend chain. An exact typed blocked writeback with a bounded retry
instead sets `closeout_kind=typed_blocked_writeback_no_spend` and settles the
Turn without a quota debit. Todo completion and Goal acceptance retain their
separate checks in both cases.

Recovery of the same prior Turn has no attempt limit. The count of distinct
committed recovery guards helps diagnose stalls. It never authorizes fresh
work or a quota debit. Replays reuse the existing receipt. Verified progress
or an explicit Owner resume resets the count. Stop, compute availability,
host scheduling and control-writer requirements still apply.

Each new recovery grant checks its admission basis under the receipt append
lock. A contender with a stale basis reevaluates the same Turn. When an unbound
waiting Turn becomes eligible after resume, its first positive recovery
receipt is appended under the same lock and subsequent replays reuse it.

同一原始 Turn 的恢复没有次数上限。系统统计已提交的不同恢复准入，供诊断停滞使用。
计数不授予新工作或扣额权限。重放沿用原回执，验证到回执进展或 Owner 显式恢复
Goal 后重新计数。停止指令、算力限制、宿主调度和控制写入权限仍然生效。

新的恢复准入会在持有回执追加锁时复核准入依据。依据已变化的并发请求用同一 Turn
重新判定。未绑定的等待 Turn 在恢复后取得资格时，在同一把锁内追加首次准入回执，
后续重放复用该回执。

When the prepared lease generation changes in canonical File or SQLite before
writeback or debit starts, retry `quota should-run` with the original Turn ID.
The guard can recover the Todo ID from the original receipt. The Agent holding
the new generation can resume that Turn only when the current lease proof and
original binding qualify for [lease takeover](reference/protocols/turn-envelope-v0.md).
The new preparation retains the original settlement identity and requires
current validation before spend. If the open Todo also has a review due,
both guards must authorize delivery and identify the same review obligation.
The model still decides whether to replan where that choice is offered.

When recovery projects `execution_loss_closeout`, read the current Todo lease
and use the projected `refresh-state --execution-loss-closeout --dry-run` with
the original Goal, Agent, Todo and Turn plus the current control-writer proof.
The preview checks the same fences as commit. Execute the same command without
`--dry-run` after the preview qualifies, then read back
`typed_blocked_writeback_no_spend`. The original work admission stays intact
and the Todo remains open for a separately admitted Turn. When the binding
Todo records no claim holder while the active task lease already belongs to
the original Agent, the packet also projects the thin managed
`todo claim --claimed-by <agent>` step bound to the observed lease key and
version; the claim allocates no lease. Execute it first, verify the lease
key and version are unchanged, then close out with that same proof. If the
bound claim fails because that lease expired or changed, it leaves the Todo
and lease state untouched; re-run the guard for the original Turn and use
its fresh recovery packet instead of a newly acquired lease. Any other
absent or foreign control-writer proof holds settlement.

原 Turn 尚未开始写回或扣额，且 File 或 SQLite 权威源确认准入租约已换代时，
用原 Turn ID 重试 `quota should-run`。省略 Todo ID 时，系统从原回执读取绑定的 Todo。
持有新一代租约的 Agent 必须通过[租约接续校验](reference/protocols/turn-envelope-v0.md)，
由当前租约凭据和原绑定共同确认有权恢复该 Turn。新准入准备沿用原结算身份，
扣额前须通过当前验证。若进行中的任务还绑定了复盘义务，原准入和新准入必须
都允许交付，且复盘编号相同。允许自主选择时，仍由模型决定是否重规划。

恢复投影返回 `execution_loss_closeout` 时，先读当前 Todo 租约，用原 Goal、Agent、
Todo 与 Turn 身份及当前控制写入凭据运行投影的
`refresh-state --execution-loss-closeout --dry-run`。预览通过后再去掉
`--dry-run` 提交，读回 `typed_blocked_writeback_no_spend`。原准入回执保留，
Todo 仍可由新 Turn 依法接续。当绑定的 Todo 尚未记录认领人、而当前活跃任务租约
已属于原 Agent 时，恢复投影还会给出轻量托管的
`todo claim --claimed-by <agent>` 步骤，并绑定观测到的租约 key 与 version；
该认领不分配租约。先执行该步骤，确认租约 key 与 version 未变，再用同一凭据收尾。
若绑定认领因租约到期或变更而失败，Todo 与租约状态保持不变；应重跑原 Turn 的
guard 并使用其新的恢复包，而不是换用新取得的租约。其余缺失或归属其他 Agent 的
控制写入凭据仍保持等待。

An admitted advancement Todo can also become persistently `blocked` through
its ordinary owner-authorized lifecycle. Its original Turn then offers the
same blocked writeback command. The settlement owner freezes the current
active blocked Todo as `quota_blocked_lifecycle_v0` and verifies the original
Goal/Agent/Todo/Turn, typed blocker/evidence and durable receipts. No retry
clock, producing worktree, execution or completion is inferred. The Todo stays
blocked with its original completion validator; same-Turn replay closes once
without debit, while a fresh Turn can select independent eligible work. A
previously committed debit remains recorded.

已准入的推进任务通过原 owner 生命周期转为长期 `blocked` 后，原 Turn 仍可用同一个
typed blocked writeback 命令收尾。结算 owner 冻结当前 active blocked Todo，并核对原
Goal/Agent/Todo/Turn、阻塞及证据和持久回执；不虚构重试时间，不要求产出 worktree，
不授予执行或完成资格。原任务与完成验证器保留，重复收尾不扣额；新 Turn 可选择独立
且合格的工作。已经提交的历史扣额不会被抹去。

An autonomous-replan binding can also close without debit after its existing
replan owner accepts a concrete blocker or evidence-linked path disposition.
Readback must match the original selected obligation, Goal/Agent/Turn, typed
blocked observation and fingerprint, accepted semantic delta, satisfied semantic
checkpoint, and durable receipt. It uses the same
`typed_blocked_writeback_no_spend` result; it does not invent a Todo binding or
retry timer. A later spend request for that exact closed Turn is a no-op.
This corrects the prior spend-required result for a qualified blocked replan.
Canonical waits, source observations, ordinary outcome/checkpoint gates and
selection of independent work remain unchanged. A previously committed debit
is retained, and neither a bare blocker declaration nor an unqualified ACK
closes the Turn.

When a newly received delegation is the only replan trigger, the admission
retains its exact request revision and original stop condition on the review
receipt. Linking a successor can change the live frontier. The original Turn
still qualifies its own writeback and debit. A newer request revision remains
eligible for an independent review.

仅由新委派触发重规划时，准入回执保留原请求修订和停止条件。关联后继待办可能改变
当前工作前沿，原 Turn 仍按自己的回执完成写回和扣额。更新的请求修订仍可独立评估。

History selection also distinguishes this accepted administrative blocked replan
from a delivered milestone. The existing TypeScript settlement owner qualifies
the persisted Run facts in one batch; a bare blocker, unaccepted ACK, mismatched
identity or unsupported checkpoint remains outcome-relevant. Both semantic
history and the legacy recent-Run reader retain the preceding real outcome
checkpoint, including any unresolved gap, instead of manufacturing a new
final-outcome obligation from the administrative closeout. The latest vision,
checkpoint and replan ACK remain visible. Missing checkpoints and genuine
delivery gaps still require their original review; this read classification
grants no execution, completion, acceptance or settlement authority.

历史选取将已验收的行政阻塞重规划与成果里程碑区分。复用 TypeScript 结算 owner 批量
核对持久 Run 的类型化事实；裸阻塞、未验收 ACK、身份错配和未知 checkpoint 均不能
取得行政豁免。语义历史和旧 recent-Run 读路都保留前一个真实成果 checkpoint 及其
未解决缺口，避免行政收尾反复制造新的成果复核义务。最新 vision、checkpoint 和
重规划 ACK 仍然可见；缺失 checkpoint 与真实交付 gap 保持原复核要求，这一读取
分类不授予执行、完成、验收或结算权限。

The same settlement owner qualifies active receipt retries for semantic-history
selection and the legacy status overlay. Each reader sends one candidate batch;
ordinary history without candidates needs no runtime request. Administrative
acceptance and retry activity remain separate results. Python transports facts
and applies existing row selection instead of maintaining a second retry rule.
Historical reads retain aware timestamps, microsecond expiry and the original
deadline; live settlement validation is unchanged. A non-string or blank Turn
identity cannot establish an active retry. Full caller cost and installed
adoption require separate qualification.

同一结算 owner 也为语义历史选取和旧状态叠加核对活动回执重试。每条读路只发送一批
候选；没有候选的普通历史无需 runtime 请求。行政验收和重试活动分别返回，Python
传递事实并沿用已有行选取，不再维护第二套重试规则。历史读取保留带时区时间、微秒
到期边界和原截止时间；实时结算校验不变。非字符串或空白 Turn 身份不能证明重试
活动。完整调用成本与安装采用仍需分别验证。

An accepted `vision_checkpoint_v0` for `outcome_progress` also closes its exact
Todo-bound Turn after the matching writeback and spend receipts commit. Both
`in_flight_continuation` and `semantic_closeout` use their corresponding typed
checkpoint triggers. The latter can leave the Todo open or waiting while the
eligible frontier changes. Reentering the same Turn returns
`heartbeat_settled_skip` with the original binding; only a fresh Turn discovers
new work or replan obligations. Missing, rejected or mismatched checkpoints and
receipts remain incomplete; this replay rule grants no Todo or Goal completion.

An interrupted Todo-bound Turn retains the same identity before closeout too.
Its replayed receipt, selected Todo and settlement commands must agree even if
a higher-priority dated successor becomes ready after admission. Frontier
discovery cannot rebind the old Turn; recover its verified effects first, then
select the due successor under a fresh Turn. A stopped local trial does not
become progress through recovery. Promoted authority's existing typed blocked
closeout can use a Turn-owned retry for an open Todo without a resume condition,
without inventing an external dependency or restarting the trial's budget.

Positive CLI work admission retains the selected Todo's `resume_when` and
`resume_ready` as scalar receipt facts. On same-Turn reentry, an unchanged
`resume_at` already satisfied at that admission can continue under the original
binding. The typed recovery owner checks the original receipt timestamp with
microsecond precision and current readiness. A newly authored or changed wait,
even one already due, still requires the original result's closeout. Missing or
malformed historical admission facts retain conservative recovery. No receipt,
wait, deadline or debit is rewritten; these facts grant no new work authority.

CLI 正向工作准入将所选 Todo 的 `resume_when` 和 `resume_ready` 作为标量事实保留
在回执中。同 Turn 重入时，若仍为准入时已经满足的同一个 `resume_at`，可沿原绑定
继续；typed recovery owner 用微秒精度核对原回执时间及当前就绪状态。后来新设或
改变的等待，即使已经到期，仍须结清原结果。历史准入事实缺失或畸形时保守进入恢复，
不改写回执、等待、期限或扣额，也不产生新的执行权限。

A Todo-bound path replan can be qualified during execution even when the
initial guard selected no replan obligation. Its exact durable writeback must
carry a recorded `autonomous_replan_ack_v0` with an accepted semantic delta or
a qualified repair delta. After the matching spend receipt commits, both
same-Turn replay and later-Turn recovery recognize the Turn as settled. Missing
receipts or unqualified acknowledgements cannot close the binding. This does
not complete the Todo, waive its completion validator, or release a dependency
wait; a new Turn selects work from the current eligible frontier.

When a quota spend remains owed after verified writeback,
`settlement_owed.command` carries the original Goal, Agent, Todo or replan
obligation, Turn, registry/runtime route and spend source. Execute it unchanged.
The typed blocked no-spend closeout has no spend command. In
`spend_receipt_required`, the same idempotent spend
writer restores the receipt without another debit. Ordinary refresh and recovery
report the remaining step. An explicit `refresh-state --settle-turn` may execute
that command after verified writeback. A definitive `index_digest_conflict` with
`appended=false` allows one retry of the same command within the original timeout.
The retry rereads the original Turn and can replay a concurrent settlement. If
the retry also loses its index comparison and readback verifies the exact debit
from another writer, the adapter returns a settled replay. For an ambiguous
outcome, it reads the receipts and returns any step still owed. JSON and normal/recovery Markdown expose the same step. Rejected recovery
reports observed progress without offering a spend command.

普通刷新与恢复返回原轮次剩余操作。显式指定 `refresh-state --settle-turn` 时，写回
核验后可执行原结算命令。若确认 `index_digest_conflict` 且 `appended=false`，则在
原超时窗口内用同一命令重试一次，重新读取原轮次。若重试也遇到索引冲突，但读回确认
另一写入者已完成原轮次扣额，则返回结算成功的幂等结果。结果不明时读取回执并返回仍
待执行的步骤。
The raw Python refresh API returns `writeback_receipt_required` until its CLI
caller appends the refresh receipt and rereads the chain; it must not offer a
spend command before that point. If the CLI stops in this interval, re-entering
the same Todo-bound Turn returns receipt recovery even while the Todo is open
and runnable. Replay the original delivery fields and sink options to finish
the writeback receipt. The composed command can then settle that Turn.
Older guards without a persisted spend source
retain the existing heartbeat default.

When a bound `quota spend-slot` returns `index_digest_conflict`, run the
guard in `settlement_recovery.next_cli_actions`. It reads the original Turn.
Execute its `settlement_owed.command` only when present. If another writer
already settled the debit, the retry ends there. An unbound spend requires a
fresh preview.

已绑定轮次的 `quota spend-slot` 遇到索引冲突时，执行
`settlement_recovery.next_cli_actions` 中的命令以核对原轮次。仅当返回
`settlement_owed.command` 时才执行该命令。如果其他写入者已完成扣额，本次重试
到此结束。未绑定轮次的扣额须重新预演。

A rejected `refresh-state`, or an Agent's state-only maintenance update, also
returns `settlement_recovery` when a persisted Turn still owes closeout. Its
identity and progress come from the same typed receipt reader as guard recovery.
If the caller omits the Turn ID, the refresh can discover an autonomous replan
whose guard positively admitted work and recorded the original obligation and
effect. Later Turn admission still follows the guard's explicit closeout marker.
The TS `pending_closeout` read selects the candidate, validates the original
binding and evaluates receipts under one admitted owner and immutable snapshot;
Python only adapts CLI input and renders the returned recovery. This read mode
cannot be combined with settlement admission or latest-Run inference.
`ok: true` on a state update describes that update only; it does not settle the
nested original Turn. Follow `settlement_recovery.next_cli_actions`: before a
verified writeback this reenters the original bound guard; afterwards it offers
only the remaining spend. A stale replan basis still requires reading the
returned `replan_transition.context_recovery` and correcting the evidence-linked
packet before retry. No recovery read creates a Turn or debits quota. Missing
or conflicting receipt authority is reported as `settlement_recovery_error`,
never inferred as successful settlement. Setup with no admitted Turn, other
Agents' Turns, and already settled work do not produce pending recovery.

`refresh-state` 被拒绝，或 Agent 只更新升级／维护状态时，若已有 Turn 尚欠结算，
响应会返回 `settlement_recovery`，身份与进度沿用 guard 恢复的 typed receipt reader。
即使调用者漏传 Turn ID，只要原 guard 已明确准入自主重规划并记录义务和 effect，
刷新也能找回原轮次。后续 Turn 的准入仍依据 guard 明确记录的 closeout 标记。
TS `pending_closeout` 在同一准入 owner、同一不可变快照下完成候选选择、原绑定校验
及收据判断；Python 只适配 CLI 参数和展示，不再分两次读取决定恢复对象。这个只读
模式不能与结算准入或最新 Run 推断混用。
状态更新的 `ok: true` 只表示该更新成功，不代表嵌套的原 Turn 已结清。执行其中的
`next_cli_actions`：写回验证前回到原绑定 guard，验证后只补剩余扣账。重规划依据
过期仍须读取 `replan_transition.context_recovery`，修正证据关联的 packet 后再试。
恢复读取不新建 Turn、不扣额；收据不可读或身份冲突会显示 `settlement_recovery_error`，
不能视为已结算。没有已准入 Turn 的设置工作、其它 Agent 和已结清工作不产生待恢复项。

## Minimal Contract

The compact status shape can start with a small object:

```json
{
  "quota": {
    "compute": 0.5,
    "window_hours": 24,
    "slot_minutes": 1,
    "allowed_slots": 720,
    "spent_slots": 240,
    "state": "eligible",
    "next_eligible_at": "2026-06-02T12:00:00+08:00",
    "reason": "0.5 compute quota, 240/720 minute-slots spent in the current window"
  }
}
```

Registry entries may declare the same policy directly:

```json
{
  "quota": {
    "compute": 0.5,
    "window_hours": 24
  },
  "control_plane": {
    "self_repair": {
      "enabled": false,
      "allow_health_blocker_repair": false,
      "allow_waiting_projection_repair": false
    }
  }
}
```

If `quota.compute` is missing, status treats the goal as `1.0` by default so a
newly connected project remains eligible unless a harder gate blocks it.

`slot_minutes` is optional and defaults to `1`. The default `allowed_slots` is
computed as `window_hours * 60 / slot_minutes * compute`, so `compute=1.0` is
already the full available 24-hour duty cycle. Operators should only set
`allowed_slots` explicitly for exceptional overrides such as a temporary burst,
a deliberately stricter experimental cap, or a non-minute scheduler. It should
not be required to express normal full quota.

For the first implementation, `spent_slots` counts compact automatic compute
budget units. Under the default minute granularity, one slot means one minute of
automatic compute budget. Minute-based heartbeat continuations can spend
`--slots 1`; coarser controllers should spend the number of scheduler minutes
they actually reserve. It does not need to count exact tokens yet.

Status derives the current `spent_slots` from compact `quota_slot_spent`
runtime events in the current `window_hours` window. The registry remains the
policy source for `compute`, `window_hours`, and optional `allowed_slots`; it is
not the spend ledger.

Later versions can replace slots with real runtime, token spend, or cost, but
the operator-facing model should remain the same: a project has a simple
compute share.

## State Order

Quota is applied after hard gates:

1. Health and safety gates: broken registry, contract failures, or unsafe
   boundary issues block the goal.
2. Operator gates: read-only opt-in, write-control, reward judgment, and
   production actions still require explicit human decisions.
3. Evidence waits: a goal waiting on external metrics or target-controller
   response should not consume delivery compute just because quota remains.
4. Focus waits: a goal can still be Codex-owned while the current delivery lane
   is saturated or waiting for novelty, owner evidence, external eval, or a
   clean baseline. It should stay visible but should not spend delivery compute
   only because compute quota remains.
5. Compute quota: among goals that are otherwise eligible, quota decides
   whether this one should receive the next automatic turn.

This keeps the model small. Quota does not become a second permission system.

## Control Plane Settings

Registry entries can carry per-goal `control_plane` policy alongside quota.
These settings are the control surface for behavior that would otherwise be
tempting to encode in a heartbeat prompt.

Current self-repair settings:

- `control_plane.self_repair.enabled`: default `false`.
- `control_plane.self_repair.allow_health_blocker_repair`: when enabled, a goal
  may spend one bounded turn repairing LoopX health or contract blockers
  that prevent normal delivery.
- `control_plane.self_repair.allow_waiting_projection_repair`: when enabled, a
  goal in `state=waiting` with no concrete waiting owner but with a current
  action or agent backlog may spend one bounded turn repairing the projection or
  writing back the concrete blocker.

Self-repair is deliberately opt-in per goal. A short heartbeat can read the
machine contract from `quota should-run`, but ordinary goals without this
registry policy stay in their existing skip, waiting, or health-blocked lanes.
Independent of opt-in health/projection repair, status may project an
`autonomous_replan_obligation` when active state or public run history shows 2
consecutive stalled monitor/no-progress turns. In that case
`execution_obligation.kind=autonomous_replan_required` and
`must_attempt_work=true`; launchers should run a bounded replan slice before
another quiet no-op, then spend only after validated writeback.

## Allocation Contract

`quota plan` reports an advisory next automatic turn. It does not grant
permission, clear an operator gate, record human reward, or authorize a project
agent to run work that would otherwise be blocked.

The allocation rule is intentionally small:

1. derive quota groups from the same status payload used by `loopx
   status`;
2. keep `blocked_health`, `operator_gate`, `focus_wait`, `waiting`,
   `throttled`, and `paused` goals in their own lanes, even when they have a
   high `quota.compute`;
3. only goals with `state=eligible` enter the eligible lane;
4. sort eligible goals by effective `quota.compute`, highest first;
5. set `summary.next_automatic_turn` to the first eligible goal, or `none` when
   the eligible lane is empty.

Automations and controllers should treat `next_automatic_turn` as a scheduling
hint, then ask `quota should-run --goal-id <goal-id>` immediately before
spending compute. If the guard returns `should_run=false`, the executor should
skip the blocked delivery work and follow the reported health, operator,
evidence, focus-wait, pause, or throttle reason. When `state=operator_gate` also
returns `safe_bypass_allowed=true`, the target heartbeat may do one bounded
read-only steering or analysis step that does not depend on that gate, but it
must not execute `agent_command`, adapter work, write-control, production
actions, or the gated path.
When `state=focus_wait` is caused by a connected-delivery outcome floor and the
payload returns `safe_bypass_kind=outcome_floor_recovery`, the goal is not free
to resume ordinary delivery. It may spend one bounded recovery turn only to
produce the required ranker/cross-domain evidence artifact named by
`quota.must_advance`, or to write back the concrete blocker that prevents that
artifact. Surface-only summary/queue/contract propagation and synthetic-only
test chains remain blocked.
When `control_plane.self_repair.enabled=true` and the selected goal is stalled
by a repairable control-plane condition, `quota should-run` may instead return
`decision=self_repair`, `self_repair_allowed=true`, `stall_self_repair`, and an
`effective_action` such as `control_plane_health_repair` or
`control_plane_projection_repair`. This makes "repair the control plane" a
machine-readable bounded action for the selected goal, not a prompt-specific
branch. Spend is allowed only after validation and durable writeback.

Delivery outcome is a structured enum consumed by quota, not a suffix inferred
from `classification`. New writes should use one of:

| Value | Quota meaning |
| --- | --- |
| `surface_only` | Useful surface work, but not primary result evidence; may trigger follow-through when an advancement todo remains. |
| `outcome_gap` | The run exposed a concrete blocker or missing outcome; follow-up should advance the result or write a precise blocker. |
| `outcome_progress` | Accountable delivery progress that may be eligible for spend after validation/writeback. |
| `primary_goal_outcome` | The selected stage's primary outcome is complete; it satisfies outcome-floor recovery. |

`classification` remains a human/history label. Quota may use old
execution-profile hints only as a compatibility fallback for historical runs;
new control-plane decisions should be driven by the enum above.

Classify the selected work item's result, not every unresolved candidate field.
For example, an evaluation Todo can make `outcome_progress` with an `advanced`
observation when new validated evidence rejects one candidate and informs the
remaining evaluation. The candidate's rejection does not mean that the Todo's
next executable step is blocked, nor that its whole stage is complete. Merely
reusing known evidence, formatting a report, or repeating a negative probe does
not create accountable progress. When a finite question is answered, stop that
question and author the genuine next frontier or terminal result through the
existing Todo/vision. Use `outcome_gap` with `blocked` when the selected Todo's
actual next step cannot execute; do not choose it merely to settle an otherwise
unchanged Turn. Outcome declarations still require their normal validation.

按选定工作项的实际结果分类：有新增、可核验的证据否定候选，可以推进评估任务，
但不等于整个阶段完成；候选缺证也不自动构成整个任务的执行阻塞。纯复用和重复
探测不算新增进展，已回答的有限问题应停止并沿原 Todo/vision 重规划。只有实际
下一步无法执行时才写 `blocked`，不得为结算而伪造进展或阻塞。

An `outcome_gap` does not become delivery progress. A blocked writeback is
eligible for exact Todo-bound Turn settlement only when it includes a
`typed_progress_observation_v0` with `result_class=blocked`, the matching
`work_item_id`, a stable `blocker_id`, and a non-empty array of stable
`evidence_ids`. Missing schemas, prose-only blockers, malformed evidence, and
Todo identity mismatches remain fail-closed.

#### Observing repeated execution without pausing work

For an actual execution attempt, a host can include an optional
`execution_delta` in the existing `progress_observation_json`. Report
`activity="execution"`, a stable `todo_revision`, and both pairs of lowercase
SHA-256 digests (`artifact_before`, `artifact_after`, `validation_before`,
`validation_after`). Hash the same scoped artifact manifest and validation
inputs, checks and results on both sides, excluding timestamps and run IDs.
`unblocked_count` counts dependencies verified to have cleared in that attempt.
Omit the delta when evidence is incomplete, during CI waits, scheduled polls,
rate limiting or settlement recovery. Missing data never implies zero change.

The existing `typed_progress_repeat` trigger can carry a replayable
`stall_observation` for distinct execution Turns on the same Agent, Todo and
revision (default window of two). Each Turn supplies its own before/after
baseline. `would_pause=true` includes a decision for review only. No pause,
notification, user gate or debit follows from the observation. Deduplicate by
Goal, Agent, Todo, revision and ordered Turn IDs. Count reviewed alerts where
independent evidence shows useful progress divided by all adjudicated alerts
to estimate the false-pause share. Report pending labels and unobserved repeats
separately. The signal measures host-reported evidence, not independently
verified completion.

New Todo-bound blocked writebacks also require a bounded retry on the same
unfinished advancement Todo. A legacy Todo must have a pending
`resume_when=resume_at:<timezone-aware-time>` due in 1–30 minutes. With promoted
File/SQLite authority, an open Todo without its own resume condition can use
a five-minute retry stored on the committed Turn instead; the peer-gated Todo
and its completion validator stay unchanged. That exact writeback settles the
Turn without spending quota. The retry suppresses only the blocked Todo for
the same Agent until due or superseded by newer work, so independent eligible
Todos can still be selected. Historical blocked writebacks without a bounded
retry retain their prior spend readback; no debit is retroactively erased.
Receipt clocks can contain microseconds. Todo `resume_at` authoring and readback
accept up to six fractional digits and compare the exact instant; existing
second/millisecond normalization and receipt identities are unchanged. A valid
historical receipt with a Python datetime spelling outside Todo authoring syntax
retains its original selection fence, without fabricating an automatic clock
proof or rewriting the receipt.
回执时钟可能包含微秒。Todo `resume_at` 的写入与读取接受最多六位小数并精确比较，
原有秒/毫秒的规范化和回执身份保持不变。合法历史回执若使用 Todo 写入语法之外的
Python datetime 格式，仍保留原选择限制，不伪造自动时钟证明，也不改写历史回执。
Automatic no-spend stall writeback uses the same receipt-owned retry projection
as live selection, including its post-writeback readback. A future unchanged
monitor therefore stays quiet during that wait without failing the heartbeat
receipt or changing the monitor's due time, hash, or material generation.
The typed deadline owner reconciles a newer, earlier receipt-owned retry with
an existing full-source deadline cache; hidden earlier monitor deadlines and
unchanged caches remain intact. The same typed batch derives `blocked_retry_wait`
from qualified full-source receipts independently of `frontier_deadline`, which
still names the earliest wakeup. A non-blocking `user_action` notice therefore
does not turn the retry into a human gate even when an earlier or equal monitor
owns that wakeup. The retry identity and original due time remain visible; the
monitor clock, genuine gate and independent runnable work keep their own rules.
This corrects the automatic notice explanation without adding configuration or
persisted state. The pending retry is a recheck deadline, not execution authority:
current gates and the configured cadence floor still apply at and after due time.

A causal Vision wait retains the same non-gating notice and original retry
deadline; it must not emit a response plan asking the worker to wait for that
user action. Unscoped status overlays apply a receipt retry only to its current
claimant. An unclaimed Todo remains available to other Agents; the requesting
Agent's admission overlays only its own retry. History retains the original
Run and clock, and genuine gates still block their declared scope.

关联 Vision 的等待保留同一非阻塞通知与原重试期限，不得再投影“等待用户”的响应
计划。未分 Agent 的 status 只向当前认领者投影其重试；未认领 Todo 仍可由其他 Agent
选择，各 Agent 的准入只叠加自己的重试。原 Run／时钟和真正授权门禁保持原边界。
Receipt waits added after stored resume lanes were built are read from the same
claim-scoped full selection source. An existing wait lane or its display limit
cannot hide a new retry; foreign, excluded, mismatched and replaced waits do not
qualify through this path.

Ordinary open-Vision wait projection uses the same complete, Agent-scoped
runnable-work counts as selection. Commitment counts still include unfinished
work and cannot establish that it can execute during a receipt retry. The
existing resume owner supplies the retry's complete pending-clock proof to
Vision and host supervision. A causally linked pending retry can therefore
defer the open acceptance gap until its original due time; it neither closes
the Vision nor suppresses independent work, a missing checkpoint or an unrelated
acceptance obligation. Incomplete or differently scoped counts retain the
existing conservative frontier behavior.

类型化 deadline owner 会把新叠加的、更早到期的 Turn 重试纳入已有的完整来源
缓存，同时保留显示列表之外的更早监控时钟和未变化的缓存。同一个 typed batch
从完整且合格的 receipt 来源独立投影 `blocked_retry_wait`；`frontier_deadline`
仍表示最早唤醒时间。即使更早或同刻的独立 monitor 拥有下一唤醒，普通
`user_action` 提醒也不会把重试解释为人工门禁；原 retry 身份/到期时间、monitor
时钟、真实 gate 和独立可执行工作各自保持。这是自动通知解释的修正，不新增
配置或持久化状态。重试到期仅要求重新检查，不授予执行权限；当前 gate 和
已配置的调度周期下限仍然有效。
stored resume lane 建立后新增的 receipt wait，沿同一个 claim-scoped 完整
selection 来源读回。已有等待列表及其显示上限不能隐藏新重试；其它 Agent、
被排除的执行者、身份不匹配或已被替换的等待不能由这条路径取得资格。

普通开放 Vision 的等待投影复用 selection 的完整 Agent 范围可执行工作计数；
未完成承诺仍保留在 commitment 计数中，但不代表 receipt retry 期间可执行。
既有 resume owner 向 Vision 和 Host 监督提供完整的未到期时钟证明；具有因果关联的
retry 可暂缓普通开放验收缺口至原到期时间，不关闭 Vision，也不遮蔽独立工作、
缺失 checkpoint 或无关验收义务；计数不完整或范围不匹配时仍保留原有保守判断。

`quota should-run` also separates long-running observation from work that should
advance the selected goal. When the selected goal's current projection is a
dependency-only observation, the payload includes `work_lane_contract` with
`lane=continuous_monitor`. If open agent todos remain, schema
`work_lane_contract_v1` now classifies todo items as
`task_class=advancement_task` or `task_class=continuous_monitor`. Agents should
register executable work with `loopx todo add --task-class
advancement_task --action-kind <token>` instead of depending on project-specific
phrases in the automation prompt. The guard treats explicit `task_class` as
authoritative, uses recognized generic `action_kind` tokens as the next best
signal, and falls back to conservative text classification only for older
checkboxes. It sets
`next_lane=advancement_task`,
`obligation=advance_unless_material_monitor_transition`,
`must_attempt_work=true`, and reason codes such as `dependency_observation` and
`open_agent_todo` only when at least one open todo is advancement-class work.
If all visible open todos are monitor-class and no open todo is hidden, the
same contract uses `obligation=quiet_until_material_monitor_transition` and
`must_attempt_work=false`. Hidden open todos are treated as advancement work to
avoid false quiet no-ops from a truncated top-N todo projection.
Open agent todos that explicitly say not to run/launch until owner evidence,
credentials, substrate proof, or another prerequisite is present are
monitor-class blockers rather than executable advancement work; with an open
user todo they should keep that todo visible in `user_todo_summary` without
turning an unchanged eligible monitor poll into a blocker-push notification.
If the selected goal's `next_action`/`recommended_action` explicitly points to
an executable chain, such as collecting or aggregating repeats and then
rebuilding labels, rerunning a scorer, or validating an eval gate,
monitor-only todos are not allowed to make the goal quiet. The contract instead uses
`obligation=materialize_advancement_todo_or_blocker` and
`must_attempt_work=true`, so the worker must either materialize the concrete
advancement todo or write the blocker that prevents it.
`heartbeat_recommendation` should then say `follow_work_lane_contract` or
`monitor_quiet_until_material_transition` instead of encoding another
project-specific branch. An executor may still record one material
dependency-state transition when it changes the selected goal decision, but
unchanged monitor polls are quiet no-spend checks with `should_run=false` and
`effective_action=monitor_quiet_skip`. This keeps monitoring useful without
letting it consume every eligible turn, and it keeps the hard routing rule in
one small machine contract.
When the current agent lane has only monitor work and no current, unclaimed, or
other-agent advancement frontier, a valid future `next_due_at` is an explicit
wait state: quota uses the typed `future_monitor_wait` rule, returns
`monitor_quiet_skip`, and schedules the next bounded wake without requiring a
synthetic replan. A due monitor remains executable through
`due_monitor_execution`. Missing or invalid schedules, no-change streaks,
vision/succession gaps, user gates, and real blockers still enter their
higher-priority repair or replan rules. If an autonomous replan is selected
while only a future-due monitor and an unrelated scoped user gate remain,
`effective_action=autonomous_replan_required` keeps the agent's execution
obligation active even when the user-gate notification is also shown. The
quiet monitor lane cannot turn that replan into a no-op; the scheduler keeps
`run_now` until the replan produces a typed outcome. Projected ACKs from a
different agent lane remain diagnostic only and cannot clear a current-lane
obligation.

Use `loopx todo add --required-write-scope 'runner/**'` to declare paths
for assignment and conflict detection. A task can still run when the Goal
lists only `docs/**` or has no paths. The scheduler checks the actual
workspace and competing leases. Managed Codex uses the Loop permission,
defaulting to workspace write. Choose read-only explicitly for observation.
Full access still needs the selected session permission and an eligible host.
Historical `boundary_projection_repair` receipts retain their original meaning.

Executable todos can also declare environment capability requirements through
todo metadata, for example `required_capabilities=shell%2Cbenchmark_runner` or
the CLI flag `loopx todo add --required-capability benchmark_runner`.
This is not a global agent profile and not a permission system. It is a
per-todo execution preflight so the guard can distinguish "quota is available"
from "this step can actually run in the current environment."
Use `required_capabilities` for prerequisites, not for the capability the todo
is intended to create. A todo that repairs, develops, materializes, or
parity-checks a bridge capability should declare that output side with
`target_capabilities`. Target capabilities are projected for visibility and
repair-mode routing, but they are not hard execution gates.

`quota should-run` compares the visible executable advancement queue with the
current launcher capabilities. Basic local capabilities such as `shell`,
`filesystem_read`, and `filesystem_write` are assumed by default; launchers can
declare observed capabilities with `--available-capability`, for example:

```bash
loopx --format json quota should-run \
  --goal-id <goal-id> --agent-id <registered-agent-id> \
  --available-capability benchmark_runner
```

A live `quota should-run`, executing `turn run-once`, committed `refresh-state` /
`quota spend-slot` / `quota monitor-poll` settlement, or verified live external
capability execution (such as Goal-bound `pr-review` or `issue-fix pr-lifecycle --fetch-metadata`)
automatically remembers these five runtime observations for the registered Agent
on this host:
`network`, `benchmark_runner`, `external_evidence_poll`, `worker_bridge`, and
`cli_bridge`. In addition, when the host is not in a network-disabled sandbox
(`CODEX_SANDBOX_NETWORK_DISABLED=1` / `LOOPX_OFFLINE=1`) and local GitHub CLI
polling readiness (`gh` + configured auth/token) is detected, LoopX probes
`external_evidence_poll` automatically by default (`probed`) so fresh Goals and
Agents observe upstream PR/evidence dependencies out of the box without manual
`agent-capabilities --execute` or `--available-capability` ceremony. Later
decisions, including `heartbeat-prompt` pre-quota projection, `quota spend-slot`,
and `monitor-poll` rechecks, read that Agent's effective availability without
repeating flags. Goal/project `available_capabilities` declarations are
inherited dynamically; Agent observations never write back into Goal configuration
or propagate to peer Agents.
The hook declares only its Agent-private write scope, returns no private payload,
and fails in isolation; quota selection itself performs no provider or memory write.

The scope is the resolved runtime root, canonical project `source_registry` path
(unifying synced `registry.global.json` mirrors with the project's `.loopx/registry.json`),
Goal id and registered Agent id. Separate hosts/runtimes or unrelated registries do
not inherit these observations. A reused Agent id in the same scope refers to the
same runtime declaration; use distinct Agent identities for environments with
different tools. Explicit negative observations (`--unavailable-capability`)
override both Goal inheritance and automatic host probes (`probed`), and are
preserved across passive task-facing executions until explicitly cleared or replaced.
Explicit and verified observations persist until corrected or forgotten. A forget masks the old mirror value on subsequent reads. Local readiness probes apply to the current invocation. A network-disabled host suppresses PR polling even with an earlier positive observation.

```bash
# Read current Agent observations and inherited/effective declarations.
loopx --format json agent-capabilities --goal-id <goal-id> --agent-id <agent-id>

# After a real task-facing availability failure, override Goal inheritance locally.
loopx agent-capabilities --goal-id <goal-id> --agent-id <agent-id> \
  --unavailable-capability network --execute

# After successful recovery, record availability again.
loopx agent-capabilities --goal-id <goal-id> --agent-id <agent-id> \
  --available-capability network --execute

# Remove the local observation; Goal inheritance applies again.
loopx agent-capabilities --goal-id <goal-id> --agent-id <agent-id> \
  --forget-capability network --execute
```

Omit `--execute` on the management command to preview a correction without writing.
`turn plan` and non-executing `turn run-once` also remain read-only. Unknown or
permission/enablement capability names retain invocation-only semantics, including
`credentials`, `production_access` and optional feature activation tokens. A local
negative overrides an inherited runtime declaration; a fresh explicit positive
observation replaces that negative. Removing a Goal declaration does not erase an
Agent's independently recorded observation: clear or correct both scopes when needed.
The readback exposes Goal, Agent, invocation, unavailable and effective sources.

This intentionally changes the former session-only default for those five runtime
capabilities. Generated follow-up commands still carry runtime declarations for
compatibility. No credentials, production grant, optional capability enablement,
shared-authority head, lease or provider selection is created by this memory.

The resulting `capability_gate` is a read-only projection:

```json
{
  "schema_version": "capability_gate_v0",
  "action": "run",
  "required": ["shell", "filesystem_write"],
  "missing": [],
  "decision_owner": "agent",
  "selection_policy": "agent_steering_audit_over_runnable_candidates",
  "runnable_candidates": [
    {"todo_id": "todo_docs"}
  ],
  "blocked_candidates": [
    {
      "todo_id": "todo_eval",
      "required_capabilities": ["shell", "benchmark_runner"],
      "missing_capabilities": ["benchmark_runner"]
    }
  ]
}
```

Multiple P0/P1 items are handled as an ordered queue, not as a single selected
todo. The guard scans visible executable candidates in projection order and
projects which candidates are actually runnable in `runnable_candidates`; the
agent then chooses which runnable item to advance during its steering audit. A
runnable P0 remains visible before any P1 fallback, but LoopX does not
turn that ordering into an automatic final choice. Blocked higher-priority
candidates stay visible in `blocked_candidates`. If every visible executable
candidate is missing a capability, the gate returns
`action=repair_bridge` for repairable local bridges such as
`benchmark_runner`/`external_evidence_poll` and runtime provisioning such as
`network`, `action=ask_owner` for owner-held capabilities such as
`credentials`/`production_access`, or
`action=skip` for unsupported capability classes.

When more than one same-agent action is admitted, `quota should-run` makes that
choice legible through `action_portfolio.suggested_actions`: one ordered
recommendation plus at most two alternatives. These suggestions are bounded for
readability and explicitly non-exhaustive; the recommendation is a default, not
a binding or permission list. The first response sets
`interaction_contract.cli_channel.selection_required=true`, returns one typed
`selection_command.command_args_template`, a shared bound `route_prefix`, compact
`candidate_discovery_args`, and creates an identity-less heartbeat receipt.
After its steering audit, the agent may use the discovery command to inspect the
authoritative open agent queue, then renders the template with any currently
authoritative, same-agent, capability-ready Todo, including one not shown in the
bounded suggestions. That request is only a pending selection: the second guard
re-runs current lane arbitration and eligibility checks before upgrading the
receipt. A newly due hard-priority monitor, blocking user gate, or other current
preemption defers the request and leaves the receipt identity-less. Delivery and
quota spend remain disabled until binding succeeds. Deferred/rejected selections
return the TS-owned `recovery_action=reenter_guard_without_selection`: execute
the single command in `interaction_contract.cli_channel.next_cli_actions`, with
the same turn id and no Todo/replan argument. That guard either binds the current
hard lane or returns a refreshed portfolio. No settlement plan is exposed before
reentry, and a previously bound receipt cannot be retargeted. `recommended_action`
retains the human-readable rejection or deferral guidance; the executable recovery
command lives in `next_cli_actions` and `agent_channel.primary_action`.
Fresh explicit selection reads the complete Todo source through the same reader
as `todo list`, before display or Agent-lane compaction. Before shared-authority
promotion, that reader retains Markdown plus the existing event overlay. After
promotion, it reads the selected canonical provider, including authoritative
empty results; missing/stale display and provider failure never authorize a
Markdown fallback. The guard does not append a second Markdown candidate list.
Historical receipt-bound recovery remains separate from new work admission.

The final current-selection admission and recovery predicate has one TypeScript
owner. CLI preflight and interaction construction use that projection; the Effect
interpreter, new TurnEnvelope construction and scoped-override projection also
reject an unadmitted deferred/rejected packet that still carries execution,
spend, safe-bypass or executable settlement fields. A missing typed recovery action
fails explicitly. The recovery command itself remains valid: these checks do not
classify command prose or remove the same-Turn re-entry route.

Admission reads the canonical agent channel: pending delivery requires both
`must_attempt=true` and `delivery_allowed=true`; pending workspace repair requires
its explicit repair route and `delivery_allowed=false`. Missing delivery permission
is unknown, not a grant. Compatibility `execution_obligation` annotations cannot
independently grant or veto final admission. Its producer rejects non-boolean
permission values before constructing the canonical channel; null/missing values
do not grant permission. This tightens malformed/contradictory selected-Todo inputs
without changing valid receipt-bound or current-work behavior.

Receipt-bound work stays with its reconciliation owner. Existing admitted current
work and explicitly qualified workspace repair retain their exceptions; an
unrelated pending selection cannot borrow those facts. These are consistency and
preflight projections over the current guard, not lease, Goal-identity or provider
authorization. Calls without a qualification keep their existing path. Python
retains command/structural adaptation and shares one recovery decision across the
two interaction channels; it does not keep a parallel admission predicate.

准入读取正式 agent channel：待选交付要求 `must_attempt=true` 且
`delivery_allowed=true`；待选工作区修复要求明确的修复路径及
`delivery_allowed=false`。缺失交付权限表示未知，不能当作授权。兼容字段
`execution_obligation` 不能独立授予或否决最终准入；构造正式通道前会拒绝
非布尔权限值，null/缺失值不授予权限。这会收紧非法或矛盾的选择输入，合法的
回执绑定和当前工作路径保持不变。

最终的当前工作准入和选择恢复判定统一由 TypeScript 持有，CLI preflight 与交互
构造复用该投影。Effect 解释器、新 TurnEnvelope 构造和 scoped-override 投影也
拒绝未获准的 deferred/rejected packet 中残留的执行、扣费、safe-bypass 或可执行
结算字段；缺失类型化 recovery action 会明确失败。恢复命令本身仍有效，这些检查
不按命令文案分类，也不删除同 Turn 的重新准入路径。

已绑定回执的工作仍由回执协调 owner 处理；既有已获准工作和明确允许的工作区
修复保留各自例外，不相关的待选择工作不能借用这些事实。此处只做当前 guard 的
一致性和 preflight 投影，不验证租约、Goal 身份或 provider 权限。没有 qualification
的调用保留原路径。Python 保留命令与结构适配，两条交互 channel 复用一次恢复
判定，不再维护平行的准入规则。

Hosts supplying their own `--turn-instance-id` use this same selection contract,
including `generic_cli`, `outer_controller`, and native CLI profiles. An explicit
`--todo-id` is qualified before receipt binding; it must not leave the response
asking for the selection it just accepted. This does not enable `--begin-turn`
for those hosts or change legacy calls without a Turn identity.

When a visible Goal guard finds work that needs a Turn but has no Turn
identity, `cli_channel.turn_binding_required` makes its guard the next action.
Run that command before working on the selected Todo or replan obligation.
Only the resulting admission can allow work or supply settlement commands.
If the guard requires explicit Todo selection, its selection command includes
the Turn binding so both can be qualified together.
`loopx turn plan` still previews the external driver's route and authoring
contract. Execution goes through that driver's launch and settlement checks.

可见 Goal 的 guard 找到需要绑定 Turn 的工作时，若还没有 Turn 身份，
`cli_channel.turn_binding_required` 表示下一步是执行它给出的 guard 命令。
先完成这一步，再处理选中的 Todo 或重规划义务。后续准入结果才决定能否执行工作，
并提供对应的结算命令。若需要显式选择 Todo，选择命令会携带 Turn 参数，
在一次调用中校验选择并绑定 Turn。
`loopx turn plan` 仍可预览外部 Turn 驱动器的路线和提交约定，执行时由该驱动器检查启动和结算条件。

Hosts that already support `--begin-turn` may combine it with `--todo-id` to
qualify a known choice on the initial guard. Reuse the returned Turn identity
for recovery; beginning a Turn does not claim a lease or bypass admission.
With an open scoped user gate, an explicitly selected eligible action is checked
against that gate directly, including choices outside the compact display.
The default fallback ranking is not an authority boundary. Covered actions,
budget/health stops, capability requirements and committed receipt identities
retain their existing checks.

已支持 `--begin-turn` 的宿主可以同时传入 `--todo-id`，在第一次 guard 中校验
已选工作，减少一次选择调用。恢复时复用返回的 Turn 身份；开始 Turn 不等于
取得租约或绕过准入。存在限定范围的用户审批时，显式选择的合格工作直接按该
审批范围校验，即使它不在精简展示中。默认推荐顺序不构成权限边界；受审批
约束的工作、预算和健康停止条件、能力要求及已绑定回执仍保留原有校验。

A single already-claimed candidate keeps the direct execution path without an
extra selection round trip. A sole unclaimed candidate instead projects the
existing explicit selection contract: recommendation alone must not create a
settlement identity or a required closeout. The agent may inspect the candidate
without accepting it; a later Turn must not require recovery of that unchosen
work. Explicit selection revalidates eligibility and binds the same Turn, but
does not claim the Todo or grant new authority. Claim-before-work still applies.
Previously committed receipts retain their identity and existing recovery rules;
this change does not rewrite historical bindings.

单个已认领候选继续直达；单个未认领候选则必须先显式选择。仅仅推荐不能生成
结算身份或强制结算义务，也不能让下一轮被未选择的工作卡入恢复。显式选择仍
通过原有准入校验并绑定同一 Turn，但不等于认领或新增授权；执行前仍需认领。
已提交回执的身份及恢复规则保持不变，不追溯重写历史绑定。

When the selected Todo has meaningful strategic context, the same default
response may include `planning_horizon.schema_version=
quota_planning_horizon_v0`. It carries at most five selected/related/runnable
or higher-priority waiting Todos, eight typed lineage/resume/route relations,
two goal acceptance gaps, and explicit completeness counters. The horizon is a
read-only steering input: `selection_contract.horizon_changes_selection=false`
and action authority remains `selected_todo` plus `action_portfolio`. If the
horizon exposes a better runnable item, the agent still uses the existing
candidate discovery and explicit selection re-entry. If it is truncated, the
agent follows its Todo-detail or task-graph cold-path reference before treating
the visible slice as exhaustive. See
[`quota_planning_horizon_v0`](reference/protocols/quota-planning-horizon-v0.md).

Portfolio and horizon do not independently reconstruct the Todo queue. Python
selects canonical Todo domain-state rows and TypeScript normalizes them once as
`todo_planning_inventory_v0`. The inventory keeps `planning_state` independent
from `claim_state`, so an unclaimed runnable item explicitly requires a claim
before work. `--include-detail agent-todos` exposes the larger bounded
planning-only lens and points its item details back to `agent_todo_summary`;
the horizon's `full_todo_list` command reads the complete open agent queue.
Overflow is reported through completeness counters rather than making the
read-only quota guard fail. Task graph uses the same canonical Todo rows, while
extending them with terminal predecessor/evidence rows and remaining an
agent-neutral read model with separate gate/evidence context.

Known diagnostic Todo rows use the existing bounded summary view. An unfamiliar
record (including a structured recovery condition) remains complete at its
original relative position; it does not expand every known sibling. Candidate
collections and selection obligations stay complete. Omission counts describe
only removed rows, and explicit detail views retain the original records.

已知诊断 Todo 按原有摘要规则显示。包含结构化恢复条件或未知字段的记录仍按原相对
顺序完整保留，不再使同组其他已知记录全部展开。候选集合与选择义务保持完整；省略
计数只统计真正移除的记录，显式详情视图保留原始记录。

Blocked candidates retain typed `resolution_bindings` even when another todo is
runnable. Each binding names the capability, its resolution owner, and the
exact `blocked_todo_ids`. The interaction contract turns an owner-held binding
into an idempotent scoped `user_gate` write linked by `unblocks_todo_id`, while
an agent-repairable binding becomes an idempotent advancement todo with the
capability in `target_capabilities`. The user gate does not block unrelated
runnable todos. Capability-gate projection does not write Todos; the agent or host
executes the projected todo write before normal writeback. Live should-run may
record the scoped runtime observations described above.

Completing a repair or owner todo is not proof that the runtime capability is
available. The current host must verify the real callsite before declaring the
capability through `--available-capability`. Supported observations are remembered
for that Agent; after a later real failure, mark the capability unavailable rather
than repeating a stale positive flag. This memory never grants operation authority.

Runtime capability absence is not permission authority. A missing `network`
declaration therefore remains in the agent repair lane: the agent should
observe or repair the launcher/runtime bridge, truthfully pass
`--available-capability network` once verified, or write a concrete runtime
blocker. LoopX must not turn that condition into a user approval request.

When a missing repairable bridge is itself the target of the todo, for example
`required_capabilities=shell` plus `target_capabilities=benchmark_runner`, the
candidate remains in `runnable_candidates` with `capability_repair_mode=true`,
`capability_action=repair_bridge`, and candidate-local
`missing_target_capabilities`. This avoids a circular gate where a todo cannot
develop `benchmark_runner` because it does not already have `benchmark_runner`.

Multi-agent handoffs use the same ordering as all other agent todos. Review is
an `action_kind`, not a scheduling rank. `excluded_agents` can prevent named
peers from claiming or executing an otherwise ordinary handoff, while
`unblocks_todo_id` records dependency lineage. Active-next alignment, claims,
priority, capability gates, write scopes, user gates, and validation continue
to determine the executable action.

Deferred todo visibility is a separate gate-resume lane, not executable
backlog and not part of the no-candidate quiet-wait semantics. Status/quota may
expose up to eight sorted `deferred_items` and up to eight ready
`deferred_resume_candidates` after the sorted open todo lanes. In agent-scoped
`quota should-run --agent-id <peer>`, all deferred items may remain
visible for diagnosis, but only ready candidates claimed by the current agent
or left unclaimed can wake that peer. If such a candidate exists and no
open current-agent/unclaimed advancement todo exists, quota returns
`effective_action=successor_replan_required`, `normal_delivery_allowed=false`,
and `execution_obligation.contract = deferred_resume_projection`. The worker
must reopen, supersede, or record a public-safe no-follow-up rationale before
ordinary delivery work. Only when no ready current-agent/unclaimed deferred
resume exists should agent-scoped quota fall through to `agent_scope_wait`,
`reassignment_required`, or `scope_exhausted`.

The generated reopen command uses `--status open --clear-resume-when --reason`
to consume the existing narrow lifecycle transition. Under canonical hard
leases this resumes unchanged work without granting execution authority; the
worker must then acquire a fresh lease. Bundling `--note`, evidence or other
execution edits into that command remains subject to the normal lease fence.

A receipt initially admitted for `successor_replan_required` retains that
bounded lifecycle duty on replay while the same canonical, claim-scoped resume
condition remains ready. It must not become a quiet skip merely because the
worker has not reopened it yet. Reopening permits ordinary same-Todo
qualification under the original Turn identity; it neither substitutes another
Todo nor imports a newly discovered semantic replan obligation into an explicit
empty original guard. A later future wait, changed owner or completed
settlement still closes this resume path. This differs from executable work
which became deferred after admission: that existing no-execution/no-spend
boundary remains intact, and independent work is selected under a fresh Turn.

For a Todo-bound resume, the generated CLI sequence therefore places the
original Turn's guard immediately after reopening, rather than instructing
the worker to settle and wait for another wake. Read that guard before
delivery and acquire the required fresh execution claim/lease; only admission
of the same Todo permits continued work. Validate and settle that original
binding once after the authorized work. A refusal, changed wait, supersession
or no-follow-up decision still follows its own recovery/closeout contract.

Todo 绑定的恢复命令因此在重开后直接给出原 Turn 的 guard，而非要求先结算再等一次
唤醒。执行前须读取 guard 并取得所需的新执行 claim/lease；仅同一 Todo 获得准入后
才能继续工作，完成授权工作后验证并结算原绑定一次。拒绝、新等待、替代或无需后续
的决定仍遵循对应的恢复／关闭契约；重开本身不授予执行权限。

Priority remains authoritative across the resume boundary. When a ready
current-agent or unclaimed deferred successor has strictly higher priority than
the selected open advancement todo, quota also returns
`successor_replan_required` before lower-priority delivery. The deferred item
does not become executable in place: `selected_todo` points to the deferred
successor so the worker can reopen, supersede, or close it explicitly, while
`goal_frontier_projection.deferred_successors.top_ready_todo_id` reports the
same lifecycle target. An equal-priority open todo remains executable, avoiding
unnecessary lifecycle churn within a priority bucket.

An unrelated `user_action` may add a visible `NOTIFY` notice to this turn, but
it cannot replace the selected lifecycle obligation or turn it into a user
wait. `delivery_allowed=false` here forbids ordinary material delivery; it does
not cancel `execution_obligation.must_attempt_work=true`. The final interaction
contract therefore keeps `mode=successor_replan_required`, projects the notice
as `non_blocking=true`, retains the Todo lifecycle CLI action, and leaves the
scheduler on active-work cadence. An explicit `user_gate` still takes
precedence when its decision scope covers the selected lifecycle action.

Open todos with `resume_when` use the same readiness signal before they enter
ordinary execution lanes. Until `resume_ready=true`, quota must not include the
todo in `capability_gate.runnable_candidates` or `agent_lane_next_action`; it
may continue with a lower-priority executable fallback when the interaction
contract allows safe scoped fallback work. The action portfolio keeps a
higher-priority typed wait visible as `availability_reason=resume_condition_pending`
while making the runnable fallback and its bounded continuation context the
default model-facing action.

For `resume_at:<timezone-aware-rfc3339-timestamp>`, the active-state read takes
one runtime-clock snapshot and passes it through the shared Todo reducer. A
future timestamp therefore produces the same `agent_scope_wait` or fallback
selection in CLI and heartbeat paths. Once due, quota selects the deferred Todo
through `successor_replan_required`; the managed Turn sees the same stable
resume receipt and must perform the normal explicit lifecycle update. Repeated
ticks do not create additional material-change generations or receipts.

If an active per-agent vision has no other selectable advancement and its
existing current-agent or unclaimed successor is blocked by an exact supported
`resume_when`, quota projects `vision_wait_state.state=waiting` and
`agent_scope_wait` instead of deriving another autonomous vision replan. The
wait payload preserves the todo id, condition, and automatic-resume contract.
Once `resume_ready=true`, the wait disappears and ordinary open-todo or
deferred-successor selection runs again. Missing vision checkpoints, closed
stage succession, unsupported conditions, and continuous-monitor-as-gate
repairs remain fail-closed and are not hidden by this wait path.

An ordinary blocked advancement Todo without a qualified resume condition
holds its own execution. It does not satisfy an ongoing Vision's acceptance
gap when the recorded policy is `repeat_until_closed` or unspecified. Likewise,
`pr_merged` conditions and `todo_done` successors pointing at an unclaimed or
same-agent `blocked` advancement Todo hold only those specific items rather
than entering `blocked_successor_items` or covering `vision_acceptance_gap`,
preventing an active Goal lane from spinning idly on open PRs or self-owned
blocked prerequisites. With no selectable work and no covering exact wait or
declared blocker, the existing scoped Vision-gap replan lets the Agent review
the actual blocker and find independent work. An explicit `as_needed` Vision
can still wait on its blocked frontier. Background monitors keep their clocks
and no-spend policy.

For a single exact scheduled successor, the interaction contract allows a
quiet no-op while the canonical `resume_at` condition has positive runtime-clock
proof that it is still pending. It does not require a `monitor-poll` from an
unbound heartbeat receipt or derive new work merely from repeated pre-due
wakes. The scheduled instant and Todo lifecycle remain unchanged; once due,
the normal explicit resume route applies. Existing bound Turns still owe
their original settlement. Dependency waits, mixed waiting frontiers, and
missing or invalid clock proofs retain the bounded observation policy.

单个精确的定时 successor 若有原生运行时时钟证明尚未到期，交互契约允许安静等待，
不要求无 Todo 绑定的 heartbeat 回执执行 `monitor-poll`，也不因重复提前唤醒而派生
新工作。原恢复时间与 Todo 生命周期保留；到期后走正常显式恢复流程。已有绑定的
Turn 仍需结算原工作；依赖等待、混合等待前沿和缺失或无效的时钟证据仍沿用有界观察策略。

For completed handoff gates, record that rationale structurally as
`no_followup=true`; status projects the gate as `cleared_no_followup` instead
of waking the blocked agent with `successor_replan_required`.

External-evidence waits have an additional CLI-level observation contract. When
the selected goal is `state=waiting`, `waiting_on=external_evidence`, and its
current lane is a continuous monitor, or when the active state says a
long-running external worker was launched and the current action is to poll a
compact result/marker, `quota should-run` returns
`external_evidence_observation.schema_version =
external_evidence_observation_obligation_v0`. The guard keeps
`should_run=false` so ordinary delivery remains blocked, but sets
`effective_action=external_evidence_observe` and
`execution_obligation.kind=external_evidence_observation_required` with
`must_attempt_work=true`. The executor must verify a read-only observable
handle such as a thread id, automation id, job id, lock/result marker, or
compact writeback path before treating the poll as unchanged evidence. If that
handle is missing, stale, or never launched, write back a compact blocker or
launch-readiness fault instead of returning a quiet no-op.

For autonomous heartbeats, unchanged monitor polls can be recorded as
no-spend stall evidence with:

```bash
loopx --registry "$HOME/.loopx/registry.global.json" quota monitor-poll --goal-id <GOAL_ID> --source heartbeat --execute
```

`quota monitor-poll` is valid when the current guard is a quiet monitor skip,
an external-evidence observation, or a due `continuous_monitor` todo selected
by `work_lane_contract.obligation=attempt_due_monitor`. For due monitor todos,
pass `--todo-id` or `--target-key` plus a public `--result-hash`; unchanged
polls update `last_checked_at`, `next_due_at`, and
`consecutive_no_change` without appending `quota_slot_spent`.
For an `attempt_due_monitor` lane, a target key identifies the selected Todo.
To observe another due Monitor claimed by the same Agent, supply its exact
`--todo-id`. Existing User gates and Turn bindings still apply.

```bash
loopx quota monitor-poll --goal-id <GOAL_ID> \
  --todo-id <TODO_ID> --result-hash <HASH> --execute
```

When a poll sees a material transition, add `--material-change` and optionally
`--next-agent-todo` or `--next-user-todo` so the monitor produces a concrete
follow-up instead of staying as an opaque watch. A user follow-up must declare
`--next-user-task-class user_gate|user_action` explicitly: use `user_gate` for
a blocking owner decision and `user_action` for a visible reminder that must
not block the bound agent lane. Omitting the task class fails before writeback.
The monitor remains an observe-only `continuous_monitor`; `--next-agent-todo`
creates a separate runnable `advancement_task`. Independently of the monitor,
agent successors and `user_action` default to P1 while `user_gate` defaults to
P0. Use `--next-agent-priority` and
`--next-user-priority` to declare urgency for each successor; each option
requires its corresponding Todo. Conflicting priority and legacy text prefix
are rejected before observation writeback. For the corresponding
generation-fenced waiting-Todo recipe, see
[Project Agent Todo Contract](project-agent-todo-contract.md#machine-readable-resume-conditions):

```bash
loopx quota monitor-poll --goal-id <GOAL_ID> \
  --target-key <TARGET_KEY> --result-hash <HASH> --material-change \
  --next-user-todo "<PUBLIC_SAFE_REVIEW_REMINDER>" \
  --next-user-task-class user_action \
  --next-agent-todo "<PUBLIC_SAFE_FOLLOW_UP>" --next-action-kind validate \
  --next-agent-priority P1 --next-user-priority P2 --execute
```

The command appends a `quota_monitor_poll` run record, does not mutate the
registry, and does not append `quota_slot_spent`. The run includes
`quota_monitor_target_v0`, a compact hash of the public monitor identity.
The versioned `quota.monitor_poll.commit` TypeScript transaction owns admission
revalidation, that target/event construction, same-effect replay, index CAS,
and the repairable JSON/Markdown/index write set. Polls without a Todo target
cross the managed runtime once. A Todo target uses a fail-closed provider
preflight followed by one final commit; the retained Todo writer persists the
monitor effect identity so a crash retry cannot advance counters twice or let
an older observation overwrite a newer one.

Six consecutive unchanged executions of a concrete due/external monitor Todo or
target with the same target feed
`autonomous_replan_obligation` as
`dead_monitor_repeat`, so the next independent `quota should-run` may flip to
`autonomous_replan_required` /
`execution_obligation.must_attempt_work=true`; the executor should then record a
watch-lane expiry, concrete blocker, todo supersede, or successor runnable todo
instead of another quiet skip. Automatic `quota should-run` heartbeat liveness
receipts have no concrete executed-monitor identity and do not count toward
this threshold; distinct heartbeat turn ids are idempotency evidence, not
monitor execution evidence.

A current open Monitor explicitly registered with `watch_only=true` represents
an intentional continuing watch. Matching unchanged history does not trigger
`dead_monitor_repeat`. Match the explicit target key and, when recorded, Todo ID
within the same Agent scope. Current observations without an explicit target
key match an unkeyed watch by the recorded Todo ID and Agent. The observation's
target digest identifies its recorded context. An expiring watch must still be
active at the latest observation.
The same watch is excluded from current `monitor_no_change_streak` selection.
Missing or false watch state keeps ordinary finite-monitor detection; another
Todo, target or peer cannot discharge it. Independent typed-progress,
blocked-successor and periodic work reviews remain effective. This does not
change cadence, expiry, observation counters, receipts or spend rules.

The current Todo `consecutive_no_change` detector shares the Monitor lifetime
rule with scheduling. At one explicit runtime observation, `expires_at` at or
before that instant excludes that Monitor from `monitor_no_change_streak`.
The recorded Todo, counters, observation hash/generation and pending successor
remain unchanged. An active Monitor whose next poll is in the future can still
require a streak review; expiry and due time have different meanings.
Goal-frontier and status callers use the same TypeScript expiry/selection owner
while preserving their existing trigger shape, scope and tie order. Historical
requests without a current clock retain their previous replay behavior;
independent progress and periodic-review triggers remain effective. Quiet
heartbeat liveness receipts can still be recorded without polling the source
or spending a slot. This source repair does not establish installed adoption,
full Goal acceptance or CI qualification.

After that bounded replan slice is acknowledged by a compact state run carrying
`autonomous_replan_ack_v0` and `repair_delta_contract_v0` with
`delta_present=true`, later empty monitor polls for the same acknowledged wait
do not repeatedly retrigger replan. A plain classification such as
`monitor_poll_autonomous_replan_recorded_v0` is not enough. Accounting-only
runs such as `delivery_completion_spend_accounted_v0` remain neutral liveness
records; they do not close a replan obligation by themselves. Empty polls stay
no-spend liveness checks until a material monitor transition, regression, or
concrete blocker appears.

The same guard exposes `automation_liveness`. For
`monitor_quiet_skip`, it must say `automation_action=keep_active_quiet`,
`keep_active=true`, and `pause_allowed=false`: unchanged monitor-only polls are
not a reason to cancel recurring automation. Pausing/deleting is reserved for
either a read-only terminal state derived by LoopX from complete, valid todo
sources, no-follow-up closure evidence, and an empty normalized frontier, or a
bounded self-repair/replan path that is itself stuck for two more eligible
turns. The terminal case projects
`automation_action=stop_terminal_no_followup`, `keep_active=false`, and
`pause_allowed=true`; raw status/attention fields are not terminal authority.
Missing or malformed sources and any open todo, monitor, successor, acceptance
gap, autonomy blocker, or replan obligation fail closed. This keeps recurring
controllers alive during ordinary waits while honoring an explicit completed
goal shutdown without another quota-spending turn.

An explicit `peer_coordination_blocked` decision is a recoverable typed wait,
not a terminal host stop. It keeps the recurring heartbeat alive without
spending quota and uses the existing TypeScript-owned stateful backoff
transition with a 10/20/30/60 minute progression. Peer activation capability,
peer runtime readiness, coordinator configuration, or newly projected local
work changes the reset identity and restores the initial cadence. Goal stopped,
quota paused, and validated terminal no-follow-up remain the stop cases.

An individual registered peer can instead be put in `monitor_only` work mode:

```bash
loopx configure-goal --goal-id <goal-id> \
  --agent-work-mode <agent-id>=monitor_only --execute
```

This suppresses that peer's advancement, autonomous replan, repair, fallback,
and new-topic lanes while preserving due `continuous_monitor` todos and verified
direct operator replies. A future monitor stays quiet; a committed monitor poll
is the Turn's no-spend closeout whether unchanged or material. A material poll
may atomically release an independent advancement successor, whose later
delivery has its own quota identity. Same-Turn readback and prior-Turn recovery
accept the same exact committed effect, including the shipped turn-only receipt;
a preview or a row with missing or mismatched commit metadata cannot close the
Turn. Other peers remain active. Use
`--clear-agent-work-mode <agent-id>` (or set `=active`) to resume ordinary
advancement.

The read model exposes that derivation as
`goal_frontier_projection.terminal_state={kind:no_followup, derived:true,
source:validated_goal_closure}` plus
`source_completeness.user_todos=valid` and
`source_completeness.agent_todos=valid`. Producers derive the source proof and
closure intent from structured todo items; callers cannot authorize shutdown by
writing `attention_queue.status` or registry attention text.

`automation_liveness` deliberately does not set the polling cadence. The guard
also exposes `scheduler_hint`, which is the host-runtime scheduling contract:
Codex App automations should progressively back off toward the recommended
interval/max during long waits, while Codex CLI TUI and Claude Code loops should
run one final `quota should-run` replan check after their unchanged-poll limit
and exit or stop only if the guard is still unchanged. Cadence changes, final
checks, and self-stop turns never spend quota; only validated delivery or
allowed writeback does.

Scheduler ownership is explicit. A bare `quota should-run` can still expose the
quota decision, but its `scheduler_hint` fails closed with
`repair_scheduler_execution_context`; it never assumes Codex App. Generated
Codex App heartbeats pass the explicit `codex_app_heartbeat` profile; generated
commands use its compact alias `--codex-app`. Other hosts
pass the typed `--host-surface`, `--scheduler-owner`, and `--execution-mode`
triple that describes the runtime which will consume the hint.

## Compute States

Recommended compact states:

- `eligible`: the goal can consume the next automatic agent turn.
- `focus_wait`: the goal is Codex-addressable in principle, but the current
  delivery focus is intentionally paused by a continuation boundary or missing
  novelty, owner evidence, external eval, or clean baseline.
- `throttled`: the goal is healthy but has spent its current compute quota.
- `waiting`: the goal is waiting on external evidence or a target controller,
  so compute should not be spent yet.
- `operator_gate`: the goal needs a human decision before more compute is
  useful.
- `paused`: compute quota is `0` or the operator paused the goal.
- `blocked_health`: the goal must fix registry, contract, or boundary issues
  before more work runs.

These are product states for the dashboard. Adapter classifications remain
drill-down details.

## Dashboard Implication

The dashboard should show compute quota as a compact control surface:

- quota chips: `1.0`, `0.5`, `0.3`, `0`;
- spent/allowed minute-slots for the current window;
- a visible explicit-override marker only when `allowed_slots` is manually set
  away from the window-derived default;
- next eligible time when throttled;
- simple operator actions: set quota, pause, resume, or grant a temporary
  burst;
- next-turn view sorted by "should receive the next automatic turn."

The first screen should make it obvious why a project is quiet:

- it is waiting on evidence;
- it is gated by the operator;
- it is in focus wait because the current lane needs novelty, evidence, or a
  clean baseline before another delivery turn;
- it is throttled by compute quota;
- it is paused;
- or it is eligible and should run next.

## CLI Surface

`quota status` and `quota plan` now default to bounded Todo summaries in JSON,
reusing the summaries already used by `quota should-run`. Previously these two
observation commands returned full Todo lists. Counts, quota decisions, ordering
and health remain intact; `payload_compaction` identifies omitted lists and their
detail command. Planning still consumes complete input before this CLI projection.
Consumers that read individual Todo metadata or every item must opt into detail:

```bash
loopx --format json quota status --include-detail all
loopx --format json quota plan --include-detail agent-todos --include-detail user-todos
```

Keep the original registry, runtime and Goal selection when following a detail
command. `all` expands only the sections supported by that command. Detail reads
do not acquire a Turn or spend quota. Markdown plan rendering and standalone
`status`/`todo list` are unchanged. This bounds Todo-list display growth, not the
cost of gathering and verifying the input or the total number of Goals returned.

The first read-only or preview commands are:

```bash
loopx quota status
loopx quota plan
loopx --format json --registry "$HOME/.loopx/registry.global.json" quota should-run --goal-id <goal-id> --runtime-profile codex_app_heartbeat
loopx --registry "$HOME/.loopx/registry.global.json" quota spend-slot --goal-id <goal-id> --slots 1
loopx --registry "$HOME/.loopx/registry.global.json" quota spend-slot --goal-id <goal-id> --slots 1 --execute
```

These commands reuse the status contract, including contract health, global
registry health, attention queue, run history, and derived quota state. They do
not mutate registry, runtime history, reward overlays, or operator gates.
Project heartbeat prompts should use the shared global registry for
`should-run` and `spend-slot` so they see the same operator gates, user todos,
and quota state as the dashboard. Project-local state writes such as
`refresh-state` and `todo add` still happen in the source project and sync their
public-safe projection back to the global registry.

`quota status` is the broad inventory for agents: it shows every registered
goal under `blocked_health`, `operator_gate`, `focus_wait`, `eligible`,
`waiting`, `throttled`, or `paused`.

`quota plan` is the next-turn view for automations: it hides empty groups in
markdown output and highlights `next_automatic_turn` when a goal is eligible.
If that value is `none`, the automation should skip delivery compute and follow
the displayed gate, evidence, or health reason.

`quota receipt --goal-id <goal-id> --agent-id <agent-id> --turn-instance-id <turn-id>`
reads the committed guard for that exact Turn. `heartbeat_receipt` is null when
the scoped receipt is missing. A guard that admitted an explicit work choice
before it was made carries `selection_required` and `settlement_binding_owed`.
After selection, the same lookup returns the committed settlement identity.
Hosts use this read-only lookup to reconcile a finished attempt with its
original guard, including when the current queue has changed.

`quota should-run` is the per-goal guard for heartbeat jobs. It returns a small
JSON or Markdown decision:

Its health gate is also per-goal: global contract errors and errors owned by
the selected goal fail closed, while errors owned by other goals remain visible
in broad status inventory without blocking this decision. Error ownership comes
from structured contract diagnostics, never from parsing a goal-id prefix out
of an error string.

```json
{
  "goal_id": "project-main-control",
  "decision": "skip",
  "should_run": false,
  "state": "operator_gate",
  "reason": "operator gate blocks gated delivery; safe non-gated steering may continue",
  "blocked_action_scope": "gated_delivery",
  "safe_bypass_allowed": true,
  "heartbeat_recommendation": {
    "source": "quota.should-run",
    "recommended_mode": "ask_operator_gate",
    "notify": "NOTIFY",
    "spend_policy": "do not append quota spend while asking the operator gate"
  },
  "scheduler_hint": {
    "schema_version": "scheduler_hint_v0",
    "action": "backoff_waiting_for_user",
    "codex_app": {
      "recommended_interval_minutes": 30,
      "example_progression_minutes": [30, 60]
    },
    "unchanged_poll": {
      "limits": {
        "local_scheduler": 3,
        "codex_cli_tui": 3,
        "codex_app_ssh_goal": 3,
        "claude_code_loop": 3
      },
      "after_limits": {
        "local_scheduler": "stop_tick_loop",
        "codex_cli_tui": "update_goal_blocked_keep_loopx_active",
        "codex_app_ssh_goal": "update_goal_blocked_keep_loopx_active",
        "claude_code_loop": "stop_loop"
      },
      "final_quota_replan_check_enabled": true,
      "final_quota_replan_check_action": "rerun_quota_should_run_once",
      "spend_policy": "no quota spend for final replan check or loop stop"
    },
    "detail_ref": {
      "schema_version": "scheduler_hint_detail_v0",
      "omitted_by_default": true,
      "execution_required": false,
      "request": "loopx quota should-run --include-detail scheduler",
      "hot_path_runtime_fields": [
        "app_automation",
        "unchanged_poll",
        "reset_policy"
      ],
      "contains": [
        "local_scheduler",
        "codex_cli_tui",
        "codex_app_ssh_goal",
        "claude_code_loop",
        "final_quota_replan_check",
        "reset_policy_detail",
        "stateful_backoff_detail"
      ]
    },
    "reset_policy": {
      "reset_token": "0123456789abcdef",
      "host_state_key": "scheduler_hint.reset_policy.reset_token",
      "app_automation_initial_interval_minutes": 30,
      "app_automation_initial_rrule": "FREQ=MINUTELY;INTERVAL=30",
      "identity_signature": "123456789abc"
    }
  },
  "operator_question": "是否同意 project-main-control 先做 read-only map dry-run？",
  "gate_prompt": "请用户/控制器确认当前 gate：..."
}
```

Only `state=eligible`, outcome-floor recovery safe-bypass, or registry-enabled
control-plane self-repair returns `should_run=true`. Known goals that are
gated, in focus wait, waiting, throttled, paused, or health-blocked return
`ok=true` only when the status export itself is healthy, but otherwise return
`should_run=false`.
`safe_bypass_allowed=true` is not permission to clear the gate; it only says the
agent can spend a bounded turn on independent read-only steering/analysis.
For `state=operator_gate`, `quota should-run` should also surface
`gate_prompt`, `operator_question`, `next_handoff_condition`, `missing_gates`,
`user_todo_summary`, or `agent_todo_summary` when those fields are available.
A heartbeat should use that prompt to ask the user or target controller the
concrete gate question instead of silently skipping, unless the same unresolved
gate was already asked in the recent visible thread. If
`user_todo_summary.open_count > 0`, existing open user todos are themselves
user-visible action; do not report "no new user action" while those todos
remain open. This also applies after a bounded safe-bypass step: the compact
report must still list the existing open user todos instead of saying that
there is no user action. If `agent_todo_summary.open_count > 0`, the agent
should use that summary as its next safe follow-up checklist instead of mining
chat history or an overlong `Next Action`.

For an agent-scoped quota request, `user_todo_summary.open_count` counts only
user todos bound to that agent plus explicit `goal_bound=true` items. Todos
bound to another agent remain in
`other_agent_bound_user_action_items` for diagnosis, but they must not preserve
an inherited `operator_gate`, enter `interaction_contract.user_channel`, or
trigger a heartbeat notification. In multi-agent goals, todo authoring must use
`--bound-agent <registered-agent>` (or `--agent-id` when the author and bound
lane are the same) or `--goal-bound`; `claimed_by` is not a user-todo routing
field.

For `state=focus_wait`, `state=waiting`, or
`waiting_on=external_evidence`, an open user todo can be the smallest unlock
for a quiet project. In that case, `quota should-run` should set
`notify_user_on_open_todo=true` and include `open_todo_notify_reason`. The
target heartbeat should return a compact `NOTIFY` listing at most three open
user todos and the expected reply (`done`, `defer/not now`, or new evidence
link/date/conclusion), while skipping delivery work and quota spend for that
blocker-push turn. If quota also sets
`open_todo_notification_policy=repeat_until_resolved`, repeat that notification
until the todo is done, deferred, or replaced. If a failed host cadence update
leaves a tighter poll, `user_gate_notification_cooldown_v0` keeps the gate open
but suppresses duplicate notices outside a bounded reminder window. Otherwise,
blocker-push cases may still be de-duplicated when the same blocker was already
surfaced recently. Eligible monitor-only polls with no material transition keep
the open user todo visible in `user_todo_summary`, but do not force a repeated
notification, make the turn a user-action gate, or leave the top-level
`should_run` set for an otherwise quiet no-op.

Cooldown suppression has precedence over both blocking asks and non-blocking
`user_action` notices: the final `interaction_contract.user_channel` must be
`action_required=false, notify=DONT_NOTIFY` and must not retain an action list.
Goal Channel delivery adds a sink-local replay fence keyed by the gate identity,
its material state generation, and (only when due) the explicit reminder-window
generation. Copy changes, recommendation churn, and provider readback misses do
not create a new send generation; a material Todo transition or a new explicit
reminder window does.

Monitor catch-up is also bounded across runnable lanes. After two consecutive
unchanged monitor-only work turns, `monitor_debt_arbitration_v0` prefers a
same- or higher-priority advancement todo over another overdue monitor,
including inside scoped user-gate fallback selection. Scheduler/accounting and
state-refresh rows do not break the streak; real advancement or a material
monitor transition does. Direct Lark inbox `reply_due` work remains a stronger
preemption and is never delayed by this fairness backoff.

For every registered goal, `quota should-run` also includes a `todo_write_hint`
so agent executors know to write newly discovered user/owner work with
`loopx todo add --role user --task-class user_gate|user_action` instead of
hiding it in `Next Action`, review docs, or chat. Multi-agent writes must also
name `--bound-agent <registered-agent>` or `--goal-bound`; agent-scoped
`user_gate` writes bind to the same agent named by `--blocks-agent`.
For one blocked action, the template also sets `--unblocks-todo-id`. The Agent
links the smallest Todo that actually needs the owner's action, splitting it
from any independent work bundled in the same Todo. The gate's notice and
independent work can both be admitted by the next guard.
When available, `quota should-run` keeps next-action signals separate:
`active_state_next_action` is the compatibility `## Next Action` display,
`latest_run_recommended_action` is a historical run recommendation, and
`agent_lane_next_action` is the currently selected Todo for `--agent-id`.
The lane retains the task's `text`, identity and execution prerequisites; an
optional `next_step` refines what to try within that task. Task selection happens
first. Prose mentioning a Todo id cannot select it; the existing typed Next
Action breadcrumb remains a compatibility read input.

A registered peer can record its own task step without promoting its report:

```bash
loopx --format json status --goal-id GOAL --agent-id PEER
loopx refresh-state --goal-id GOAL --agent-id PEER \
  --next-action "Evaluate the alternate approach; retain the incumbent." \
  --next-action-basis BASIS
```

`BASIS` is the matching queue item's `next_action_basis`, also exposed in quota's
`agent_lane_next_action.next_action_basis`. The existing
`recommended_action_resolution` receipt records `recommended_action_source=
agent_lane_step`, the actor, selected Todo and read basis in run history.
Semantic history retains the latest bound receipt per actor beyond the recent
run window. Reads attach its step only while the actor, selected task and source
facts still match. A changed, completed, reassigned or blocked task cannot
inherit a stale step. Selecting another task uses the normal Todo owner; this
flag neither overwrites Markdown nor creates another task or route store.

Single- and multi-agent Goals use the same rule. `progress_scope` still controls
report presentation, not task authority. `status --include-task-graph` includes
`agent_next_actions` derived from each registered peer's Todo selector and valid
step receipt; one peer's step does not replace another's. Shared registry reads
resolve to the project source registry. Missing sources cannot mint a write
basis; promoted canonical provider failures do not fall back to Markdown tasks.

The basis binds the complete registered roster, source Goal identity/lifecycle/
routing and narrative facts, the selected task's semantic facts, and the actor's
latest bound step. It is a source-facts fence, **not a canonical Goal intent
revision**. Ordinary peer Todo edits and peer step receipts do not change this
actor's basis. Same-actor concurrent writers using one basis cannot both commit.
A Todo-bound managed Turn retains the basis in its work admission receipt, even
when this is the first step on the lane. `refresh-state --turn-instance-id`
checks that basis against current facts. A conflict returns
`next_action_basis_conflict`; settle the original Turn without a step update and
start the next step from a fresh guard. The complete captured lane remains
available for inspection. Historical receipts without an admission basis can
use a fresh explicit `--next-action-basis`. Outside a Turn, omitting the flag
checks the facts read during the command invocation.

The writer rechecks the source under existing locks before appending the
receipt. The canonical Todo transaction commits separately. If it commits
concurrently, the next read discards any obsolete historical step.

**Default behavior change:** `refresh-state --next-action` now requires a
registered `--agent-id` and an eligible selected advancement Todo, for both
personal and Goal-scoped reports. Supplying `--recommended-action` alongside it
requires the same text. It no longer performs a shared prose replacement.
Existing Todo, claim/lease, settlement and Vision checks retain their owners;
a within-task step alone is not a durable mainline change, replan ACK or Goal
amendment. Native Turn host results keep `recommended_action` and `next_action`
as distinct durable follow-up guidance; they do not implicitly invoke this
task-step editor or replace shared prose, including after completion or repair.
Refreshes without `--next-action` keep their existing recommendation
and report behavior. Historical prose-update receipts remain readable.

A Todo-less autonomous replan carries a v1 replan settlement identity, not a
Todo step target. `--next-action` therefore returns
`next_action_task_unavailable` with recovery guidance instead of trying to
decode a missing `todo_id`. Omit that flag to derive the recommendation, or use
`--recommended-action` for explicit replan guidance, retaining the original
Turn and `--replan-obligation-id`. Neither route selects another Todo or grants
its execution authority. Recommendation consumers reuse the settlement owner's
v0/v1 identity validation, including effect and exclusive-binding checks.

CLI status omits the reducer's internal source context and duplicate basis;
the selected route and explicit peer detail retain the editable read fence.
The unchanged base/head fixture adds 100 pretty / 94 compact JSON characters
to ordinary quota for that fence. Explicit task-graph detail adds 457 pretty /
346 compact characters for two peer routes after compaction. The differential
guard recognizes this bounded first 0-to-N fence transition only on the affected
JSON views; absolute ceilings and later N-to-N growth budgets remain unchanged.
This is a measured readback cost, not a claim of token or end-to-end time savings.

Agent-scoped payloads may also include `goal_route_hint_v0`, a read-only
synthesis of run, claim, wait or reassign advice. It is not a writer or a
replacement for `agent_todo_summary`. `goal_frontier_projection_v0` evaluates a
required replan independently of monitor quiet or agent-scope wait; its owner
remains `loopx.control_plane.goals.goal_frontier`. Next-step decoration does not
change eligibility, replan priority or the requirement to claim/lease work.

When `agent_lane_next_action.selected_by=unclaimed_todo`, the payload marks
`claim_required_before_work=true`; executors must claim the todo before editing
or launching delivery work.
For goals with `coordination.registered_agents`, `quota should-run` accepts an
optional `--agent-id <registered-agent>`. Identity-aware heartbeat prompts pass
that flag through their quota guard. If a registered goal is checked without an
agent id, the payload includes `automation_prompt_upgrade.required=true` and a
recommended `heartbeat-prompt --agent-id ... --agent-scope ...` command. This
does not flip `should_run`; it is a lightweight migration signal for stale
installed automations.
When the status payload has same-goal checkpointed decisions that are stale or
have newer sampled events, `quota should-run` includes
`decision_freshness_warning`. This warning does not make an eligible goal skip;
it prevents a worker from treating an old reward, steering note, or operator
gate as current authority. Before reusing that decision, the worker must rebase
the decision point against the latest registry, ACTIVE_GOAL_STATE, quota,
policy, and run status. This is not a repo rollback and does not carry the whole
old chat state forward.
When the status payload has missing, stale, or unknown canary promotion
readiness evidence, `quota should-run` also includes
`promotion_readiness_warning`. This warning is additive: it does not change
`should_run`, but it lets heartbeat workers and dashboards report release
readiness blockers from the shared runtime release ledger without parsing
`doctor`, dashboard copy, or chat reports. New evidence is stored there rather
than in a project Goal. Before promoting the local release
snapshot, run `python3 examples/canary/canary-promotion-readiness-smoke.py` and
confirm fresh evidence in status or doctor output. The
`--no-write-evidence` form remains the non-mutating validation path and therefore
does not clear this warning.
Connected delivery goals also include `goal_boundary` when the registry has
boundary data. That field carries the adapter status, allowed write scope,
parent-approval scopes, registry guards, next probe, and stop condition. It is
the preferred place for project-specific delivery boundaries; automation
prompts should say to obey `goal_boundary` instead of repeating long protected
file or action lists.
It also includes `heartbeat_recommendation`, which keeps generic heartbeat
lifecycle decisions in LoopX instead of one-off automation prompts. The
common modes are:

- `run_first_read_only_map`: a connected read-only goal has no saved compact run
  yet; run one real `loopx read-only-map --goal-id <goal-id>`, validate
  and save the `read_only_project_map`, then append exactly one heartbeat spend.
- `mapped_noop_if_unchanged`: the latest compact read-only map already exists;
  if there is no new user instruction, owner evidence, agent todo, stale source,
  or safe handoff, return a quiet no-op without another dry-run or quota spend.
- `steering_audit_then_one_step`: this compatibility mode name does not impose
  a one-operation limit. The eligible goal needs a steering audit before
  scope-bounded work toward a verifiable result. Work size follows task,
  evidence and risk, not calls, files or wake cadence. Related implementation,
  research, tests and writeback may form one coherent effort; a focused
  correction can also be sufficient. Explicit stops, budgets, Todo/lease
  boundaries, settlement and replan requirements remain authoritative.

All heartbeat prompt sizes, including the default thin prompt, carry this
scope-bounded work guidance. This is a prompt clarification, not a change to
execution-profile thresholds, scheduler cadence, permissions or spend rules.
Fine-grained mode still plans independently verifiable checkpoints and checks
fresh evidence before a successor; checkpoint granularity is not a tool-call
limit. Read-only monitor polls, bounded recovery attempts and explicit
`end_current_heartbeat` transitions retain their existing limits. Do not turn
this guidance into a minimum batch size or a reason to bypass those limits.

The same response includes `interaction_contract.schema_version =
loopx_interaction_contract_v0`, the top-level user/agent/CLI protocol
for the selected turn. It tells a worker whether this is a user gate, blocker
push, bounded delivery, external-evidence observation, monitor quiet skip,
autonomous replan, outcome-floor recovery, mapped no-op, or quota throttle. It
also names whether the user must be interrupted, whether Codex must attempt
work, whether delivery is allowed, whether quiet no-op is allowed, and whether
quota spend is allowed only after validation. Executors should read this object
first.
The response also includes `scheduler_hint.schema_version=scheduler_hint_v0`.
That hint is not a delivery permission. It is the cross-runtime wait policy:
`run_now` keeps the active cadence for required work; `backoff_waiting_for_user`
slows Codex App and stops CLI/Claude loops after repeated unchanged polls;
`backoff_until_reassigned` handles peer reassignment waits without dropping
agent-to-agent handoff cadence too quickly.

`backoff_until_state_change` also keeps a verified, automatically resumable
`resume_at` successor alive through quiet rechecks. The scheduler bounds its
backoff by the remaining scheduled wait, subject to host cadence floors, and
does not apply the ordinary three-unchanged-poll stop to this clock-backed wait.
This requires the current agent's exact pending successor and an unbound Turn;
missing or invalid clock evidence, another agent's claim, and manual/dependency
waits retain their existing supervision. A fresh due-time guard still owns
admission; keeping the host alive grants no model wake, quota spend, new time
budget or permission. Explicit stop, pause and user gates still take precedence.

`backoff_until_material_transition` handles monitor-only quiet polls, and
`backoff_until_fresh_evidence` handles mapped or post-handoff no-op waits.
`preserve_current_schedule` handles `heartbeat_settled_skip`: settlement closes
one Turn, not the Goal or its remaining Todos. Replay keeps the installed host
cadence and emits no target interval/RRULE, scheduler reset, ACK, fallback or
host-update instruction, even when no host cadence has been observed. The next
trigger uses a fresh Turn identity to evaluate the live frontier; it never
re-executes or spends for the closed Turn. Native Goal runtimes continue to that
fresh guard instead of blocking the Goal. Explicit Goal stop or quota pause
still takes precedence. Actual fresh-Turn waits retain their existing backoff.
New scheduler decisions expose App cadence, applicability, and follow-up
commands only under `scheduler_hint.app_automation`. This includes shutdown,
minimum-interval waits, and the explicit unavailable state for schedulers owned
outside the App. A saved decision retains its original representation. Older
Codex state still uses its recorded state key when it is the selected authority.
For Codex App and local schedulers, `recommended_interval_minutes` is the next
target interval. For Codex App heartbeats, `recommended_rrule` is emitted only
when `app_automation.stateful_backoff.apply_needed=true`; if the desired RRULE is
already applied, it is omitted so the agent does not call a host tool again.
If that match still needs a reset-token/identity binding,
`stateful_backoff.ack_needed=true` and the bound ack runs without a host update.
When an apply is required but `automation_update` is unavailable in the
session, `app_automation.fallback_hint` carries the bounded `loopx-apply-rrule`
command for the resolved automation (back up the selected App database, sync TOML+SQLite,
run the bound ACK). Direct SQLite edits bypass the app API, so the fallback is
projected only for this gap and never as the routine path; an unresolved
automation id projects `available=false` and requires the pasteable heartbeat
gate instead of guessing.
After a successful host RRULE update, the agent records that fact with
`loopx` plus `app_automation.ack_hint.cli_args`; current payloads use
`quota scheduler-ack-current` to re-read the latest scheduler hint before LoopX
advances the per goal/agent scheduler state without spending quota. Human gates
can move Codex App heartbeats through `[30, 60]` after the concrete user todo
has been surfaced. LoopX caps the Codex App integration at 60 minutes; coarser
waits remain available to the local scheduler instead of being emitted as App
heartbeat RRULEs.
CLI-produced ACK hints bind that argument vector to the exact registry and
effective runtime root that produced `quota should-run`. Hosts must execute the
complete vector as an argument array; a host that only accepts a command string
must shell-quote every element, because the RRULE contains `;`. Stripping its
leading global options can route a
project-launched ACK into project-local scheduler state instead of the shared
control plane. `fallback_hint.cli_args` receives the same registry and runtime
root bindings. The bridge reads `scheduler_hint.app_automation` from the
complete decision. It accepts a legacy `codex_app` packet from an earlier CLI
version. An executable-bound guard also passes its selected CLI to the
bridge. When that installation ships an executable POSIX fallback launcher
beside the CLI, the command also names that launcher. For older saved commands
without a runtime root, the registry route supplies it. When the Turn is still
expressed as a shell variable, the
fallback's `--turn-instance-id` uses `"${LOOPX_TURN:?}"` on POSIX and
`$LOOPX_TURN` on native Windows. When the decision is
heartbeat-receipted, ACK, failure, and fallback hints also bind the originating
concrete `turn_instance_id`, and `fallback_hint.route_binding.turn_instance_bound`
records whether that binding is present. The follow-up rebuilds the same
receipt-bound live decision before validating its reset token and identity;
later Todos or a different unscoped wait lane cannot replace the decision that
requested the host action.
Monitor-only quiet waits move through `[15, 30, 60]` while preserving the
same no-spend monitor-poll contract, unless a monitor cadence or due time caps
the progression earlier. Fifteen minutes is only the default quiet-monitor
floor: an explicit cadence or due horizon below 15 minutes becomes the host
initial interval so the next wake cannot occur after the monitor is due.
The same deadline cap applies while a human gate owns notification semantics:
the user action remains a human gate and ordinary gates still use `[30, 60]`,
but a tighter continuous-monitor wakeup remains authoritative for host cadence.
Notification-only cooldown continues to use the human-gate interval rather
than turning the monitor deadline into a three-minute reminder policy.
Agent-scope waits use a more conservative adjustment curve such as
`[10, 20, 30, 60]`, so a 600-second local tick stays close to the existing
agent-to-agent interaction cadence before cooling further.
The compact hot path carries only the reset fields hosts need to act:
`reset_policy.reset_token`, `host_state_key`,
`app_automation_initial_interval_minutes`, `app_automation_initial_rrule`, and the short
`identity_signature`. Hosts should cache and compare `reset_token` across
unchanged polls and reset the unchanged streak whenever the token changes. The
token is derived from scheduler action plus the current identity/profile inputs;
the explanatory reset profile, profile signature, reset condition summary, and
stateful-backoff policy live in `scheduler_hint.cold_path_detail` when callers
request `loopx quota should-run --include-detail scheduler`. Hosts should also
reset when an external event makes the goal actionable again, such as user
feedback in the thread, a new or reassigned todo, a resolved gate, or material
evidence transition. A reset applies `app_automation_initial_interval_minutes` (and
the matching local scheduler initial interval) before starting unchanged
backoff again; it never spends quota.
For Codex App heartbeats, hosts and agents should use `automation_update` only
when `app_automation.stateful_backoff.apply_needed=true` and
`app_automation.recommended_rrule` is present. After `automation_update` succeeds,
the agent must run `app_automation.ack_hint.cli_args`. Current payloads use
`quota scheduler-ack-current`, so LoopX then persists `reset_token`,
`identity_signature`, `progression_index`, and
`last_applied_rrule` under the runtime root. Repeated unchanged identity
advances through `progression_minutes` only after the applied RRULE has had one
real interval to run. An immediate post-ACK reconciliation therefore verifies
the settled target instead of manufacturing the next backoff target in the
same turn. A changed `reset_policy.reset_token`
returns to the current profile's initial interval. A deadline-constrained wait
binds its effective progression buckets into that reset token. For example,
when the same monitor's remaining horizon shrinks from `[15, 30]` to `[15]`,
the generated ACK starts a new identity at index zero; it does not bypass the
native same-identity regression guard. Time passing within the same buckets
keeps the identity stable. Host readback, receipt freshness, CAS and replay
checks still apply, including when the host already uses the tighter RRULE.

受截止时间约束的等待会将实际可用的节奏档位纳入重置令牌。同一监控的档位从
`[15, 30]` 缩为 `[15]` 时，生成的 ACK 以新身份从索引零开始；同档位内的时间流逝
保持身份稳定。原生同身份防倒退、宿主回读、回执时效、CAS 和重放校验仍然有效，
包括宿主已经采用较短 RRULE 的情况。

This gives hosts a compact
post-update ack protocol instead of requiring them to own or diff the whole
quota state. If `apply_needed=false` and `ack_needed=true`, the same command
records an exact matching host readback without calling `automation_update`.
If `automation_update` fails or times out, the agent must not ACK. LoopX keeps
the observed host RRULE authoritative. The agent runs
`app_automation.failure_hint.cli_args` once to persist the failed target/observed-host
pair without quota spend. LoopX retains up to four distinct pairs for 24 hours,
so active-work and monitor-wait targets cannot overwrite one another while the
host RRULE remains unchanged. Later heartbeats expose `apply_needed=false` and
`state_status=host_update_failure_suppressed` for every retained exact pair.
A changed host observation invalidates failures recorded against the old host,
and a successful scheduler ACK clears only failures whose target is the
acknowledged RRULE. A fallback ACK therefore preserves failures for other
targets observed against the same unchanged host, preventing the next turn
from retrying a known-bad target/host pair. The legacy
`host_update_failure` scalar remains as the latest compatibility projection;
new hosts should consume `host_update_failures`. LoopX never treats an intended
cadence as an applied cadence.
For a human gate whose observed host interval is tighter than the failed target,
the same packet also projects `user_gate_notification_cooldown_v0`. The first
notice is preserved; short host polls are quiet, one host-sized window opens at
each target cadence, and a changed gate identity or host RRULE bypasses the old
cooldown. Each failed update for an identified gate stores a compact
`notification_gate_signature` derived from the complete scoped sorted set of
open gate IDs before display compaction. Changing the set lets the new request
reach the user while the failed host update remains suppressed. For a replacement, the first committed heartbeat
with a `NOTIFY` decision starts its own reminder window. The receipt stores
an opaque `gate_notice_key` bound to the gate set, surface and failed RRULE
pair and timestamp. The scheduler reads the latest matching notice among
the last 128 committed `quota_should_run` events for the Goal, scoped to the
same Goal instance and agent. Without a matching receipt it allows the
first notice. External delivery confirmation remains with the notification sink.
Previews, quiet polls and replay of the same Turn do not start a new window.
Reordering gates or editing display text keeps the same reminder window.
Legacy failures without a signature retain their original cooldown for
unidentified gates only. These rules leave the underlying Todo and delivery
permissions unchanged.
`scheduler-ack` is not a second `should-run`: it confirms the host update or
matching readback and does not emit or make immediately due a successor RRULE
in the same turn. User
feedback, newly runnable work, reassignment, or material evidence therefore
restores the automation to the current profile's initial interval before
backoff resumes.

`quota should-run` also observes the RRULE of a uniquely matched active Codex
App heartbeat (goal + agent + current thread). The observed host RRULE takes
precedence over `last_applied_rrule` when computing `apply_needed`, and the
compact result is exposed as `stateful_backoff.host_observation`. A mismatch is
`drift_detected`, so an ACK written before the host update—or a later host-side
cadence regression—cannot permanently suppress the repair. This observation
contains only cadence metadata. If a reset RRULE already matches but its new
reset token/identity is not persisted, `apply_needed=false`, `ack_needed=true`,
and the bound `ack_hint.cli_args` records that exact readback without a no-op
host write. Missing or mismatched readback still requires `automation_update`;
LoopX never edits the App manifest directly.
For Codex App SSH Goal, Codex CLI TUI, and Claude Code loops, the default hot path reads
`scheduler_hint.unchanged_poll.limits.<runtime>`. A value of `3` means the third
unchanged poll triggers the compact final quota/replan check named by
`scheduler_hint.unchanged_poll.final_quota_replan_check_action`; if the rerun is
still unchanged, the loop applies
`scheduler_hint.unchanged_poll.after_limits.<runtime>`. Hosts that need the
older per-runtime detail objects must opt in with
`quota should-run --include-detail scheduler` and read
`scheduler_hint.cold_path_detail.local_scheduler`,
`scheduler_hint.cold_path_detail.codex_cli_tui`,
`scheduler_hint.cold_path_detail.codex_app_ssh_goal`, or
`scheduler_hint.cold_path_detail.claude_code_loop`. That opt-in is diagnostic
and migration support only: a host or agent that forgets
`--include-detail scheduler` must still retain the core scheduling abilities by
reading the default hot-path fields named in
`scheduler_hint.detail_ref.hot_path_runtime_fields`.
For native Codex `/goal` runtimes (`codex_cli_tui` and
`codex_app_ssh_goal`), the after-limit action calls `update_goal` with
`status=blocked` only after the same blocked condition has repeated for three
consecutive Goal turns. The registered LoopX goal stays active, the user resumes
the native Goal with `/goal resume`, and neither the final check nor the blocked
transition spends LoopX quota.
The response also includes `execution_obligation`, which is the compatibility
field that separates worker execution from user-facing notification.
`heartbeat_recommendation.notify` answers "should this heartbeat interrupt the
user?", not "may the worker skip work?" When
`execution_obligation.kind=work_lane_contract`, the hard routing rule is
`work_lane_contract.obligation`; `execution_obligation` should merely point the
worker to that object. When
`execution_obligation.kind=external_evidence_observation_required`, delivery is
still blocked but a read-only observation or compact blocker writeback is
mandatory before quiet no-op. When
`execution_obligation.must_attempt_work=true`, a short heartbeat must attempt
one bounded segment, validate it, write durable state/events, and spend once
after successful delivery. A quiet no-op is only allowed when the machine
contract explicitly says `must_attempt_work=false` and no blocker-push
notification is required. If `notify_user_on_open_todo=true`, the turn should
notify the user and skip spend instead of disappearing silently; verified
`mapped_noop_if_unchanged` after confirming the mapped source is unchanged
remains a quiet no-op case.

Unknown goals or status collection failures return non-zero so automations fail
closed.

`quota spend-slot` is an accounting helper. By default it is dry-run only: it
shows the before and after `should-run` decision for consuming slots and writes
nothing. With `--execute`, it appends one compact `quota_slot_spent` runtime
event. It never mutates registry, reward overlays, operator gates, write
control, private evidence, or production state. The event is status-neutral:
it remains in run history for audit and quota counting, but it should not
become the current work classification in status, quota `should-run`, or the
dashboard attention queue.

The displayed before -> after transition is a same-status-payload projection
for the slot being written. Later `quota status` and `quota should-run`
commands recompute `spent_slots` from `quota_slot_spent` events still inside
the rolling `window_hours`; if an older spend expires between the preview and
the next check, the visible total can stay flat or drop even though the new
event was appended. Treat the appended event path as the write receipt, and
treat `spent_slots` as the current rolling-window total rather than a monotonic
counter.

Post-turn accounting protocol:

- call `quota should-run` before spending delivery compute;
- do the bounded automatic turn, validation, and state writeback;
- append an accountable `refresh-state` with `delivery_outcome=outcome_progress`
  or `primary_goal_outcome` before spend. This run is the causal delivery record
  consumed by `spend-slot`; a plain `state_refreshed` run without delivery
  outcome is quota-neutral and cannot replace it;
- append exactly one `quota spend-slot --execute` event for that completed
  turn after validated writeback. When the writeback is a state refresh that
  moves the guard from eligible/replan to waiting, `spend-slot` may still
  account the latest unspent `outcome_progress` delivery run once; a later
  duplicate spend is rejected because the latest run is then the spend event,
  not the delivery run.
- a quota-neutral `refresh-state` record may use a custom classification. Its
  refresh provenance, rather than the literal `state_refreshed` classification,
  keeps it from hiding the prior delivery. Explicit non-accountable delivery
  outcomes and unrelated events remain fail-closed.
- after spend, an optional plain state-only refresh may update dashboard or
  controller state. Do not append another accountable progress refresh after
  spend, because it would become a new unspent delivery record;
- keep accountable delivery attribution on the worktree that produced it. If
  `refresh-state` must run from a separate registry checkout, pass
  `--delivery-workspace-path <delivery-worktree>`; the path is validated locally
  and omitted from persisted history. Do not point this option at the canonical
  checkout for peer work.
- delivery attribution is not synonymous with Git. A registered non-Git
  project or a canonical local Git checkout with no `origin` records a path-free `local_goal`
  workspace identity (`loopx:<goal-id>`) when refresh runs inside that
  registered project root. This lets validated non-repository work settle
  without inventing a repository, including peer research and material work.
  The existing Todo claim/lease and completion validator still apply; local
  identity does not waive causal delivery requirements. A Git peer delivery still requires
  an `independent_git_worktree`. An explicit Git task repository or an explicit
  owner isolation requirement rejects a local Goal receipt. An outside-root
  workspace cannot produce that local receipt. For originless Git, the checkout
  root must equal the registered project root; nested repositories, linked
  worktrees, invalid/empty origins and failed Git config reads cannot fall back.
- `quota should-run` reuses that registered `local_goal` identity for local
  tasks by default. Declaring write scopes does not turn local work into a Git
  edit or require a particular task domain or continuation marker. An explicit
  task repository and owner isolation requirements keep their existing guards.
  Relative Goal scopes keep their existing matching semantics; absolute grants
  under the registered root are projected into the same relative view, including
  existing glob patterns. The existing boundary guard alone checks coverage.
  Caller cwd does not rebase the declared targets or itself block local work.
  If actual delivery is produced in the Goal project from another cwd, use
  `refresh-state --delivery-workspace-path <Goal-project>`; settlement consumes
  that recorded local workspace without requiring a cwd move. This changes local
  task admission, not grants, claim/lease or causal settlement requirements.
- `todo complete --evidence <pointer>` can record a validated local artifact.
  `--result-file` additionally requires approved Goal acceptance criteria bound
  to that Todo. A standalone Todo validator does not establish Goal acceptance;
  an unsupported result binding is rejected before executing the validator.
- autonomous replans follow the same accountable-outcome rule: spend after a
  concrete successor, blocker, or `outcome_progress`/`primary_goal_outcome`
  writeback, but do not spend for a `surface_only` watch-lane continuation or
  no-follow-up rationale that closes into `monitor_quiet_skip`. A replan that
  only changes a user gate, monitor target, watch continuation, or durable Next
  Action is normalized to `outcome_gap` even if the caller requests an
  accountable outcome; it must also change the executable, blocked, or terminal
  frontier before it can count as delivery progress.
- give each heartbeat a stable turn id and pass it to `quota should-run`; the
  guard commits one idempotent receipt, and for unchanged `monitor_quiet_skip`
  it idempotently appends the no-spend stall observation before returning quiet
  no-op versus autonomous replan;
- do not append spend for quiet `should_run=false` skips, preflight failures,
  pure dry-run previews, or duplicate accounting attempts;
- if `should_run=false` but `safe_bypass_allowed=true` and the agent actually
  completes bounded safe-bypass work, append one spend event for that work. For
  `safe_bypass_kind=outcome_floor_recovery`, spend only after validated
  ranker/cross-domain evidence or concrete blocker writeback, not for another
  surface-only report. Every safe-bypass spend must have a latest unspent
  accountable delivery writeback; the bypass decision alone never authorizes
  accounting.
- if `should_run=true` with `effective_action=control_plane_health_repair` or
  `control_plane_projection_repair`, append one spend event only after the
  control-plane projection or blocker writeback is validated.

## Slot Spend Event Contract

A real spend write path appends one compact runtime event after an automatic
Codex turn actually consumes quota. The smallest public-safe event is
`classification=quota_slot_spent` with a nested `quota_event` object:

```json
{
  "goal_id": "project-main-control",
  "classification": "quota_slot_spent",
  "quota_event": {
    "event_type": "quota_slot_spent",
    "source": "heartbeat",
    "slots": 1,
    "reason_summary": "one automatic Codex turn completed under an eligible quota guard",
    "delivery_run_generated_at": null,
    "delivery_run_classification": null,
    "before": {
      "should_run": true,
      "state": "eligible",
      "compute": 0.5,
      "window_hours": 24,
      "slot_minutes": 1,
      "spent_slots": 719,
      "allowed_slots": 720
    },
    "after": {
      "should_run": false,
      "state": "throttled",
      "compute": 0.5,
      "window_hours": 24,
      "slot_minutes": 1,
      "spent_slots": 720,
      "allowed_slots": 720
    }
  }
}
```

The public fixture is
[`examples/quota-slot-spend-event.example.json`](https://github.com/loopx-project/loopx/blob/main/examples/quota-slot-spend-event.example.json).

Validation rule:

- write only after a fresh `quota should-run` returned `should_run=true`, or
  after it returned `safe_bypass_allowed=true` and the agent completed one
  bounded safe-bypass step;
- for `effective_action=control_plane_health_repair` or
  `control_plane_projection_repair`, treat the spend as control-plane
  self-repair accounting, not ordinary delivery;
- `slots` must be positive, and `after.spent_slots` must equal
  `before.spent_slots + slots`;
- if `after.spent_slots >= after.allowed_slots`, `after.state` should be
  `throttled` and `after.should_run` should be `false`;
- do not include human reward, operator-gate approval, write-control, private
  evidence, internal links, raw logs, or production identifiers in the quota
  event.

This event is accounting, not permission. It records that compute was spent
after the normal health/evidence/quota checks allowed the turn, or after an
operator gate explicitly scoped its block to the gated delivery path and allowed
one independent safe-bypass step.

Other write commands can stay behind explicit operator approval:

```bash
loopx quota set --goal-id <goal-id> --compute 0.5
loopx quota pause --goal-id <goal-id>
loopx quota burst --goal-id <goal-id> --slots 2 --dry-run
```

The important behavior is that automations ask LoopX whether a goal is
eligible before spending compute. They should not rely only on their own cron
period as the priority model.

## Acceptance Criteria

- Each active goal can expose a compute quota such as `1.0`, `0.5`, `0.3`, or
  `0`.
- `loopx status` can explain whether the goal is eligible, throttled,
  waiting, paused, or blocked before an automation spends another turn.
- A shared controller can rank eligible goals by compute quota without opening
  every project-agent thread.
- Per-goal automations can use the same quota to skip some ticks with a compact
  reason.
- Changing automation cadence is no longer the primary way to express project
  priority.
