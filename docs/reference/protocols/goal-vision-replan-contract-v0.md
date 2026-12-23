# goal_vision_replan_contract_v0

`goal_vision_replan_contract_v0` defines the small per-agent contract that
connects bounded agent vision, autonomous replan, dreaming proposals, and
goal-routing projection. It is a kernel contract, not an auto-research preset.

The purpose is to keep both the user layer and the product preset thin:

- the user supplies intent and small overrides;
- the preset supplies domain defaults and handoff hints;
- the kernel owns bounded per-agent vision, replan state transitions, and the
  read/write protocol used by quota and status.

Every vision packet and checkpoint is scoped by `agent_id`. Goal-level
projection may aggregate the resulting gaps, but it must not let one role's
vision drift or missing closeout satisfy, block, or wake another role.

## Ownership Boundary

| Layer | Owns | Must Not Own |
| --- | --- | --- |
| User | Objective, optional role overrides, and optional data/eval entrypoint. | Vision state-machine transitions, replan recovery policy, quota routing, or raw agent scratchpads. |
| Preset | Domain roles, handoff hints, metric/evidence adapters, and compact default acceptance text. | Long-lived replan mechanics, pane-local tick policy, generic successor routing, or product-specific forks of the kernel state machine. |
| Kernel | CLI-enforced vision budgets, vision/replan state transitions, goal-route projection, todo/evidence/status protocol, and compact default prompts. | Domain-specific research logic, benchmark scoring, support triage semantics, or sales workflow semantics. |

`loopx/quota.py` should consume the final `goal_route_projection` or
`goal_frontier_projection`. It should not grow per-agent vision storage,
budgeting, dreaming, or product-specific replan logic.

## Default review cadence

Goals without an explicit Goal or device cadence use six settled effective work
Turns per Agent, matching the benchmark runner default. The previous defaults
were five and three Turns respectively. Existing explicit Turn and Todo values
keep their unit and count; upgrading does not rewrite these overrides.
The existing TypeScript replan history owner counts verified settlement receipts;
no TurnEnvelope opt-in is needed. Quota and writeback resolve the same live
configuration. See [Goal review cadence](../../quota-allocation.md#goal-review-cadence)
for configuration precedence, rollback and independent review triggers.

Evidence-conditioned Stride is the capability default when no Goal or saved
machine configuration overrides it. Explicit `off`, legacy saved cadence-only
configuration and historical decisions keep their original meaning. Clear the
cadence/strategy override to inherit the current default, or explicitly select
`off` for rollback; this does not rewrite prior evidence or frozen workers.

Stride sizes the next coherent Todo/delivery or interpretable experiment, route
change and validation scope through the existing Todo and Vision owners. Apply
an evidence-supported `grow` plan to actual Todo scope and acceptance, retain
unfinished useful work, and record verified Todo IDs in `todo_delta`. Subsequent
normal admission, execution and evidence-linked review qualify adoption; prose
and a new Todo alone do not. `verify` resolves a decision-relevant uncertainty
and need not shrink work. All actions preserve the configured review count,
stall triggers, dependencies, authority and per-Turn settlement. There are no
fixed grow/verify cadence multipliers. See the
[strategy boundary](../../architecture/rfcs/hierarchical-agent-stride-control-v0.md#76-research-scope-and-evidence-conditioned-control).

## Replan ACK freshness

An accepted ACK with a legal vision outcome covers gaps at or before its
enclosing durable run's timestamp. A vision patch label cannot acknowledge a later gap. The atomic
writeback's vision and ACK share that run timestamp, so reading the same run
does not rearm planning. Completed-chain gaps use their canonical `completed_at`
source instead. Missing or invalid source timestamps cannot establish coverage.
Comparison preserves microseconds and validates calendar dates; equivalent
timezone offsets denote the same instant, while timestamps without a timezone
cannot establish coverage.
Exact Goal Acceptance hold checkpoints retain their additional revision checks.

This changes quota/status re-entry for later vision gaps, including lanes that
otherwise wait on a future monitor. Replanning still requires an evidence-linked
path or a concrete, scoped successor; it neither grants a lease nor proves Goal
completion. If a successor makes the vision frontier runnable before refresh,
the original Turn reconstructs the same source obligation and revalidates its
exact canonical successor receipt. A wrong owner, deferred/closed successor or
changed source cannot settle that Turn. Refresh/spend remain required and retain
the original binding; the successor executes only under a later admission.

Coverage-backed terminal outcomes remain legal under their existing evidence
and lifecycle gates. A terminal frontier must still allow the original Turn's
outstanding debit exactly once, then refuse new work. Replan settlement does not
declare the Goal achieved, remove unfinished Todos or waive independent Goal
Acceptance checks. Complete source evidence and explicit closure intent remain
necessary for terminal convergence.

Bootstrap heartbeat cadence supplies an initial interval. Current
backoff may lengthen it above the configured minimum while retaining ACTIVE.

## Accepted successor recommendations

After a replan records an accepted `new_runnable_successor`, fresh quota planning
recommends that exact successor as the action portfolio's `primary`, ahead of an
older default or prior delivery continuation. The recommendation, selected Todo
and Agent next action share the existing TypeScript delivery-route decision.
This intentionally changes the default recommendation; it does not rewrite Todo
priorities, authorize execution, or bind the Turn before explicit selection.
Other eligible work remains selectable as `alternative`.

Only the latest accepted ACK in the current Agent lane supplies this preference.
The current canonical Todo must still belong to that Agent, match the successor's
exact origin obligation, and pass execution/capability gates. A replaced ACK,
missing, blocked, deferred, completed or reassigned successor leaves ordinary
selection in effect. An explicit choice, bound Turn receipt, human/control gate
or required replan keeps its existing precedence. A prose-only vision change
does not identify a preferred Todo; use the existing typed successor binding.

replan 持久记录已接受的 `new_runnable_successor` 后，新一轮 quota 默认将该
确切后续任务作为 `primary`，优先于旧默认任务或上一轮交付延续。推荐、选中任务
及 Agent next action 共用现有 TS 路由判断。这是默认推荐行为变化，不改 Todo
优先级、不授予执行权限，也不提前绑定 Turn；其他合格任务仍可作为 `alternative`
被显式选择。仅当前 Agent 最新已接受的 ACK 提供偏好；后续任务必须仍归属该
Agent、匹配确切来源义务并通过准入。方案被替换或任务失效时恢复普通选择；
显式选择、已绑定回执及现有 Gate 保持优先。纯文字 Vision 不能标识要推荐的任务。

## Completed Todo lifecycle reentry

An admitted lifecycle review retains its original Turn identity when its exact
completed Todos are legally closed with `todo complete --no-follow-up`. The
canonical completion identities and same-agent terminal-reentry facts must
reconstruct the admitted obligation; ambiguous or changed sources fail closed.
Lifecycle reentry updates `updated_at`, preserving the original completion time,
identity and validation evidence. Terminal rows closed before admission are
excluded. Recovery restores original
completion order before the bounded trigger selection; it does not order sources
by their later closeout times. Whole-second Todo timestamps allow a same-second
closeout candidate only when the original obligation digest still matches.
The shared typed replan owner projects settlement only, with a fresh
evidence-linked Vision/path writeback still required before one quota debit.
No original validator is rerun, no successor is executed in that Turn, and a
new frontier remains the next Turn's responsibility. Lifecycle obligation
identities now include Todo and completion identities; older ambiguous receipts
are not rewritten or automatically admitted by this recovery.

已准入的生命周期复核中，确切 Todo 合法执行 `--no-follow-up` 后，原轮身份保持
不变。恢复须由同一 Agent 的规范终态及原完成身份重建原义务；来源不明确或
变化时仍拒绝。恢复只允许收尾，仍须提交带证据的 Vision/path 回写后扣额一次；
接续收尾更新 `updated_at`，保留原完成时间、身份及验证证据。准入前已收尾的
历史记录须排除，来源按原完成顺序恢复后再截取触发项，不能按
后来收尾的时间排序。Todo 时间戳精度为秒，同秒候选仍须匹配原义务摘要。
不重跑原验证、不在本轮执行后续任务，也不抹除下一轮的新验收缺口。该类义务
身份增加 Todo 与完成身份，旧的模糊回执不会被改写或自动放行。

## CLI Budget

Per-agent vision is an executable control-plane field, so the CLI/write API must
enforce a hard size budget before the state reaches quota, status, or a visible
agent pane. Long reasoning belongs in evidence artifacts or design docs.

| Field | Max chars | Purpose |
| --- | ---: | --- |
| `vision_summary` | 420 | Current role-specific direction and success shape. |
| `role_scope` | 280 | What this agent owns and must not own. |
| `acceptance_summary` | 420 | Compact completion contract for this agent. |
| `advancement_policy` | 32 | `as_needed` or `repeat_until_closed`. |
| `replan_trigger_summary` | 240 | Why the latest replan is required. |
| `dreaming_policy` | 240 | Whether advisory dreaming can propose a patch. |
| `last_patch_summary` | 240 | What changed in the latest bounded vision patch. |
| `total_agent_vision` | 1800 | Aggregate budget for one agent's active vision packet, including path delta and fallback declarations. |

The aggregate allowance was raised from 1,200 to 1,800 characters to accommodate
direction, acceptance and evidence-linked replanning together. This is additional
authoring headroom, not a target length or a larger quota-response budget. Summary
field limits, list cardinalities and the 240-character unchanged reason remain
unchanged; concise evidence references still replace long reports. Older packets
remain valid. Older runtimes may reject newly admitted larger packets, so use an
updated runtime for writes and preserve the original intent when correcting input.

整包预算从 1,200 提升到 1,800 字符，让方向、验收与路径调整能够共同表达；
这不是要求填满的长度，也不扩大 quota 输出预算。摘要字段、列表数量及
240 字符的 unchanged reason 限制不变，旧数据继续可读，较大新包需使用新版运行时写入。

Required write-path behavior:

1. Reject over-budget writes with `vision_budget_exceeded`, including the
   current character count, field limit, and a compact suggested replacement
   when the offending field is known.
2. Do not silently truncate fields; truncation hides control-plane intent.
3. Store verbose rationale as evidence and reference it by id.
4. Keep the latest bounded packet visible in status/quota so agents can reason
   without reading private scratchpads or chat history.

Prepare reports independent text and list-budget violations together. For
budget-only failures, the first error keeps its code, message and compact suggestion; optional typed
request-error `details` carry further numeric diagnostics through the runtime
without expanding its 240-character primary message. Details are bounded to 128
entries of 240 characters; overflow is explicit. Vision's fixed field/list
limits fit this carrier. Oversized lists reject before inspecting their contents;
their partial usage is never reported as a complete aggregate. Correct the
authored packet deliberately and retry: diagnostics neither rewrite it nor grant
write/settlement authority. Structural/privacy failures encountered during
normalization still reject directly before writes, even when earlier budget
findings were collected. Other path-delta consumers retain fail-fast behavior.
Same-field enum decoding follows that field's budget check: an oversized
`advancement_policy` keeps its budget error; a short invalid value keeps its
enum rejection.

Prepare 一次报告可独立发现的文本与列表预算问题；首条错误的 code、正文和建议兼容保留，
后续数值诊断通过 typed request-error 的可选 `details` 传递。主消息仍限 240 字符；
明细最多 128 条、每条 240 字符，超出时明确标识。Vision 的固定字段／列表范围可完整容纳。
超数量列表仍先拒绝数量，不扫描内容，也不把部分用量当作整包总量。调用者应审阅并主动
修正原包；诊断不改写意图、不授予写入或结算权限。归一化中遇到结构错误或私有内容仍
直接在写入前拒绝，即使之前已经收集到预算问题；其他 path-delta 调用者保留首错即返。
同字段先查预算再解码枚举：超长 `advancement_policy` 保留预算错误，短非法值保留枚举拒绝。

The normal lightweight CLI write boundary is `loopx refresh-state` with inline
vision patch fields:

```bash
loopx refresh-state \
  --goal-id <goal-id> \
  --agent-id <agent-id> \
  --vision-summary "<bounded direction>" \
  --vision-acceptance "<bounded acceptance>" \
  --vision-advancement-policy repeat_until_closed \
  --vision-replan-trigger "<why the frontier is insufficient>"
```

`advancement_policy` is a small machine-readable frontier rule, not a domain
label. It defaults to `as_needed`, which preserves bounded external waits only
when the wait belongs to the current vision, current blocked Todo, or its
explicit successor lineage. An unrelated deferred Todo or historical ACK
cannot suppress an acceptance gap. Use `repeat_until_closed` for campaigns,
iterative research, sweepers, and other visions whose open acceptance requires
another advancement iteration whenever the runnable advancement frontier is
empty. In that mode, monitor observations remain useful evidence but cannot
satisfy advancement continuation by themselves. A fresh evidence-linked vision
path outcome, new concrete blocker, coverage-backed terminal result, or a
closed/superseding vision resolves the duty.

For machine-generated or multi-field patches, the same command also accepts
`--agent-vision-json <packet.json>`. The two forms are mutually exclusive and
both pass through the same budget validation. When a vision-derived replan duty
is open, a valid packet counts only when it carries a fresh evidence-linked path
outcome accepted by the shared semantic write gate. An invalid, over-budget, or
pathless packet fails instead of recording a partial closure. A matching typed
semantic ACK settles the vision-derived duty even while the original acceptance
gap remains visible in the source projection.

Quota's replan writeback projection and write-time outcome matching share
`work_items/replan_semantics.ts`. Every vision-derived trigger, including a
missing required baseline, projects evidence-linked JSON authoring through
`replan_action_packet.writeback_contract`; limits come from the existing vision
validator. This is guidance for a valid refresh path, not a new obligation or
the removal of typed successor/blocker/terminal alternatives. A new surface id
alone cannot satisfy a vision obligation. Execute the current settlement binding
exactly once; accepted semantic writeback, satisfied checkpoint, settled Turn
and Goal completion remain separate facts. Existing missing-checkpoint recovery
stays on the original Turn, and in-flight continuation remains unchanged.

投影与写入校验共用 TS 语义规则；required-vision 不再投影只有普通进度标识的模板。
JSON 写作契约复用 vision 校验器，不新增 ACK 仪式，也不改变既有 successor、blocker、
terminal 出口。语义接受、checkpoint 满足、Turn 结算与 Goal 完成仍须分别验证。

An exact runnable-successor transition can settle the original Turn's selected
replan without completing its still-open validation Todo. The shared frontier
keeps the history-obligation receipt separate from a newly derived frontier
duty; the TypeScript semantic gate recovers only the receipt matching the
durable Turn guard. It reuses current canonical runnable/ownership checks, not
Todo prose or an old creation response. Refresh and spend retain the original
Goal/Agent/Todo/Turn identity and their existing replay behavior. Other Vision
acceptance gaps remain visible; an unrelated Turn without that selected duty
still requires the Todo's declared completion validation.

精确绑定且仍可执行的 successor 可以结算原 Turn 选定的重规划义务，但不把原先
未完成的验证 Todo 标为完成。共享 frontier 分别保留历史义务的成功凭证和新派生
的义务，由 TS 语义门禁仅恢复与持久 Turn guard 匹配的凭证；资格仍来自当前
canonical Todo 的可执行性与归属校验，不来自描述或旧创建响应。写回和扣额保持
原 Goal/Agent/Todo/Turn 身份及既有幂等行为。其他 Vision 验收缺口仍可见；未选定
该义务的另一 Turn 不能复用这次成功来跳过 Todo 的完成验证。

For a receipt-bound App replan against an uncovered outcome, the captured
writeback stage can return `successor_outcome_update`. Its candidate IDs come
from the current Agent's uncovered outcomes. After creating the successor,
choose the reviewed outcome it serves and fill the native
`--goal-outcome-update-json` attachment with the actual Todo ID and the live
acceptance provider revision. The acceptance owner applies that operation
before ordinary writeback. If settlement needs recovery, retain the attachment
and its operation ID. The work link leaves the outcome's requirements and
independent verification open. Omit it when the successor has no known outcome.

已绑定原回执的 App 重规划如涉及未覆盖成果，捕获写回阶段可以返回
`successor_outcome_update`。候选 ID 来自当前 Agent 的未覆盖成果。创建后继后，
根据已审阅的目标选定归属，并以实际 Todo ID 和当前验收 provider revision
填充既有的 `--goal-outcome-update-json`。验收 owner 在普通写回前应用该操作。
结算恢复复用同一 attachment 和 operation ID。关联工作后，成果的累计要求与独立
验证仍保持开放。后继无明确成果归属时省略该附件。

For a pure autonomous-replan Turn, a same-Turn `quota should-run` immediately
after the canonical successor transition returns an original-identity,
settlement-only packet, not a new planning duty or successor selection. The
full CLI and thin Turn envelope preserve its complete bound commands, including
long runtime paths. Refresh still validates the current successor and commits
the semantic writeback; an earlier spend is rejected. After verified writeback,
the same guard returns only the remaining original spend. Retries debit at most
once. A fresh Turn still sees open Vision acceptance and the successor's actual
state. Unscoped, unrelated, deferred, or reassigned successors cannot supply this
proof. Guidance reuses the current host profile; Todo-bound replans retain their
existing settlement path.

纯自主重规划 Turn 原子创建 canonical successor 后，立即以同一 Turn 回查
`quota should-run` 会得到保持原身份的仅结算投影，不重新规划或选择后续任务。
完整 CLI 与薄版 Turn 均保留完整绑定命令，包括较长的 runtime 路径。refresh
仍须核验后续任务当前有效并持久写回，提前扣额仍被拒绝；写回核实后，同一
guard 仅返回原 Turn 尚欠的扣额，重试最多记一笔。新 Turn 仍读取未闭合的
Vision 验收及后续任务真实状态。未绑定、无关、延期或改派的后续任务不能提供
这份凭证。执行引导复用当前宿主 profile；Todo 绑定重规划保持原结算路径。

Long-chain review also accepts `fresh_vision_path_outcome` and now projects this
JSON route. An acceptance summary plus an evidence-linked `continue`, `no_change`
or `replan` path can retain existing runnable work; no extra planning Todo or
legacy repair ACK is required. Existing typed progress, successor and terminal
exits remain available. Vision-only obligations still reject ordinary progress
identifiers. Use the projected Todo **or** obligation binding, never both.

长链 review 同样接受带验收摘要和证据的 vision path，并默认投影 JSON 写回路径；
可以保留已有可执行工作，无需新增“再次重规划”的 Todo。既有 typed progress、
successor 和 terminal 出口保留；严格 vision 义务仍不接受普通进度标识。

Inline vision writes require `--agent-id`. JSON packets must also resolve to
the same `agent_id` as the refresh run. This keeps `research-executor`,
`evaluator-promoter`, and other roles from overwriting or satisfying each
other's active vision.

### Decision followthrough in replan context

Identify planned work in `agent_vision.todo_delta` with a supported action prefix:
for example, `retain:todo_<id>` for an existing Todo. The supported verbs are
`activate`, `create`, `reopen`, `resume` and `retain`; replace `todo_<id>` with the
verified ID after ordinary Todo authoring/readback. These entries record intent;
they do not create, claim or authorize work. Historical descriptive entries remain
readable but create no work links; the literal prefix `action:` is not supported.

在 `agent_vision.todo_delta` 中使用具体动作关联计划工作，例如用
`retain:todo_<id>` 保留已有 Todo；支持 `activate`、`create`、`reopen`、`resume`
和 `retain`。先完成普通 Todo 写入/读回，再替换真实 ID。这些条目只记录计划，
不创建、认领或授权任务。历史描述文本仍可读取，但不会形成工作关联；
`action:` 不是可用动作前缀。

When the captured history contains a prior accepted evidence-linked Vision path,
`replan_context.decision_followthrough` returns that path with the later recorded
progress references. This read-only history projection also applies with stride
`off`; it does not activate the stride strategy or its Explore basis.

当历史中存在已接受且关联证据的 Vision 路径时，`decision_followthrough` 回读该路径
及其后续进展。stride 为 `off` 时也保留这一只读历史投影，不会启用 stride 策略或
其 Explore 上下文。

When the admitted Turn closes with `new_runnable_successor`, the next
review can read its evidence-linked Vision decision. The original
`refresh-state` settlement ACK supplies the exact successor, including a
predecessor that the settlement already verified. The ACK links only that Todo
and its later result. The path must be readable and any attached Stride decision
must reference the settled obligation. Incomplete or conflicting records leave
the latest qualified decision available. The readback preserves the original
satisfying outcome and conveys neither execution authority nor goal gain.

原回合以 `new_runnable_successor` 结算时，下一次审阅可回读关联了证据的 Vision
决策。原 `refresh-state` 结算回执给出确切后继，包括结算已核验的前序义务所建
后继。回执只关联该 Todo 及其后续结果。路径须可读取，附带的 Stride 决策须引用
本次已结算义务。记录缺失或冲突时保留最近一项通过资格检查的决策。读回保留原
义务满足结果，无需授予执行权限，也不据此推断目标收益。

The projection uses the existing Goal/Agent/Turn binding and immutable
history source order; timestamps do not decide causality. The full local index
supplies append positions. Compact newest-first carriers and the named
`newest_first_runs` builder reverse those positions without reordering ordinary
evidence. Arbitrary iterables with unknown order supply no causal positions and
therefore no decision-followthrough claim. An explicit current
Goal instance excludes retired-instance sources. The normal history read resolves
its evidence references; private transport facts are not returned. The derived
`replan-decision-*` reference binds the normalized path and its original
`replan-evidence-*` history reference. Changed paths cannot resolve an old
decision reference; existing history reference identities are unchanged.

When a Todo record carries a settlement identity, its effect must match the
recorded Goal, Agent, Todo and Turn before it can count as work or support a
claim about a later result. The same check qualifies a Todo-bound decision
before it can consume earlier work. The settlement identity supplies the Turn
for older rows with no outer Turn field. A supplied outer Turn must agree.
When the outer Goal is omitted, use the Goal of the scoped history index.
Apply the settlement owner's v0/v1 validation to a declared Todo binding.
A v1 Todo decision keeps its Todo binding when projected. When a progress
observation is attributed to a planned Todo through its `work_item_id`,
verify any settlement identity against that Todo even if the outer `todo_id`
is missing. A Todo claim paired with a different settlement binding is a
conflict. Observations for another obligation can still describe that
obligation's progress.
Conflicting records, malformed identities, and identities with a missing or
unsupported schema version remain readable in history via existing references.
Records without a settlement identity retain their historical fallback,
including typed observations whose append position is known from the index.

Todo 记录带有结算身份时，effect 必须与记录中的 Goal、Agent、Todo 和 Turn 一致，
才能计为工作或支持后续结果的判断。绑定 Todo 的复盘决定也须通过同一身份核对，才可
将前一份成果标为已接续。旧记录没有外层 Turn 时，从结算身份取得 Turn。已有外层
Turn 时两处必须一致。省略外层 Goal 时，沿用历史索引所属的 Goal。Todo 绑定遵循
结算方现有的 v0/v1 校验，v1 Todo 决定在投影中保留 Todo 绑定。进展通过
`work_item_id` 归给计划中的 Todo 时，即使省略外层 `todo_id`，也要用实际归属的 Todo 核对
已有结算身份。Todo 声明与其他结算绑定并存时视为冲突。其他义务的观测仍可描述该义务的
进展。结算身份结构错误、
schema 缺失或不受支持，以及身份冲突的记录和既有引用均可通过历史查询。没有结算
身份的记录保留原有兼容行为，包括可从索引确定追加顺序的 typed 进展。

Details are bounded to six distinct progress fingerprints with the full recorded
count, omitted count, source completeness and missing-order count. These are
recorded observations, not settled-effective-Turn counts or independent trials.
`execution_and_goal_gain=unknown` stays explicit: a changed progress identifier,
accepted replan or serialized observation proves neither a new mechanism nor its
execution, candidate adoption, scientific improvement or Goal completion. A
missing, rejected or malformed basis adds no followthrough projection. No
selection, trigger, quota, acceptance, lease or scheduler rule changes.

When declared Todo work has later ordinary writebacks without the optional
typed-progress attachment, followthrough also returns `ordinary_work`: up to six
immutable `evidence` references with their `generated_at` and `todo_id`, plus
`recorded_count` and `omitted_count`. Each displayed Todo's
`ordinary_evidence_refs` links only its own delivered records. Accounting-only,
earlier, foreign-lane and retired-instance rows are excluded; append order also
retains delayed corrections without treating their clock as causal order.
Resolve the references through the existing scoped history read before
reviewing the outcome. Ordinary evidence has no `coverage_ref`, does not increase
`recorded_progress_count`, and certifies no execution or gain. Its absence retains
the legacy packet shape, not a claim that no work happened. Feature-off output,
historical identities and full-source writeback qualification are unchanged.

`decision_followthrough.work_result_use` also reconstructs unresolved declared-work
evidence across reviews from the existing append order. Another review or a bare
citation cannot consume it: a recorded decision must cite its immutable history
reference, declare subsequent Todo work, and be followed by a material writeback
on that Todo. `recorded_followthrough` exposes that source relation, not certified
execution, candidate applicability or utility. Complete/omitted counts accompany
the six-row windows; replay does not resurrect consumed evidence. A replaced
plan invalidates its unexecuted proposal, not the unresolved source. This is a
read model, not a pending-duty ledger, new write gate or forced continuation.
The Agent still checks the provider's exact candidate/input/result revision.

The relation uses the existing delivery outcome owner: only `outcome_gap`,
`outcome_progress` and `primary_goal_outcome` records create pending work results
or satisfy subsequent followthrough. `surface_only`, missing and unsupported
historical outcomes remain readable in ordinary history but neither consume a
cited result nor create a new unresolved result. An optional progress attachment
does not override that classification. Negative results and concrete blockers
remain eligible material evidence; this does not certify execution or gain,
rewrite source history, or alter settlement, waiting or continuation authority.

结果接续复用既有 delivery outcome 分类：只有 `outcome_gap`、`outcome_progress`
和 `primary_goal_outcome` 才形成待复盘工作结果或后续接续关系。纯整理
`surface_only`、缺失或未知历史分类仍可从普通历史读取，但不会把旧结果标为已接续，
也不会产生新的待复盘结果；可选 progress 附件不能覆盖这一分类。有效负结果和明确
阻塞仍保留。这只是来源关系，不认证实际执行或收益，不改写历史、结算或继续运行权限。

启用 `evidence_conditioned_v1` 且历史中已有被接受、绑定证据的 Vision 路线时，replan context 返回上次决定与之后的
进度引用，按合格来源的顺序关联，而非根据时间戳或文案猜测因果。完整本地索引提供
追加位置；已知最新在前的紧凑载体与 `newest_first_runs` 入口转换位置，保留普通
证据原顺序。顺序未知的 iterable 不提供因果位置，也不生成决定接续投影。显式当前 Goal
实例排除已退休实例。详情最多六项，保留总数、遗漏数、源完整性与顺序缺失数；
正常 history 入口可读取引用，私有 transport facts 不公开。这些是记录中的观测，
不等于有效结算 Turn、独立试验或执行/收益证明；后者明确保持 unknown。缺失、
拒绝或损坏的依据不产生投影；选择、触发、结算及权限规则不变。

已声明 Todo 的后续普通回写即使没有可选 typed-progress，也经 `ordinary_work`
返回最多六条不可变引用、时间和 Todo 身份，并保留总数与省略数。各 Todo 的
`ordinary_evidence_refs` 只指向自己的已投递记录；排除记账、决定前、其他 Agent
及旧 Goal 实例的记录，迟到纠正仍按来源追加顺序保留。通过既有 history 入口读取
原文后再评估结果；普通证据不伪造 `coverage_ref`，不增加 typed-progress 计数，
也不证明执行或收益。没有普通证据时保留旧包形状，不据此断言没有工作。off 输出、
历史身份和完整来源的写回资格不变。

`work_result_use` 从既有追加历史重建跨复盘尚待跟进的声明工作证据。又做一次复盘
或只引用一次都不会消耗结果：决定须引用其不可变 history 身份、声明后续 Todo，
并出现该 Todo 的实际材料回写，才返回 `recorded_followthrough` 关联。它不认证执行、
候选适用性或收益；Agent 仍应核对提供方的候选/输入/结果版本。两个六项窗口保留
完整/省略计数，重放不复活已关联证据，替换未执行计划不删除原结果。它不是新待办
账本、写入门槛或强制续跑规则。

### Replan planning guidance

The shared `replan_action_packet.planning_guidance` supplies semantic boundaries
with Stride disabled or enabled. Captured delivery exposes this guidance in its
review stage. Its [TypeScript owner](../../../loopx/control_plane/work_items/replan_semantics.ts)
defines the shared instructions:

- Review original intent, the operating objective, cumulative requirements,
  explicit user direction, actual work and evidence, even with open Todos.
  Choose useful eligible work with its full marginal cost. Todo order and
  provisional Agent-created candidate rules are revisable planning choices;
  a due review may retain, reorder or replace unfinished work without forcing
  a pivot. Preserve frozen acceptance, priorities, authority, budgets and stops;
  do not shrink goals or rewrite criteria after failure. Documents, peers and
  planning grant no authority.
- Claim achievement only with current authoritative evidence for every
  requirement. Unproven, blocked, exhausted and superseded are not achieved;
  decisions and counts prove neither adoption nor improvement. Keep negative
  evidence and local proxies scoped to tested conditions. Before `no_followup`,
  review unmet acceptance and continue or replan when a reasonable in-scope
  step remains, without waiting for an assigned successor. An empty queue is
  not a scope limit; otherwise explain why no step remains without inventing
  work or consuming budget merely to stay active.
- Record evidence and judgment in the existing Vision/path delta, including
  justified no-change. Only material user direction that makes the objective
  misleading warrants an objective proposal; distinguish scope conflict,
  missing evidence and stale display text. Reuse pending proposals and inline
  facts; inspect missing context only, without polling or per-Turn revision
  receipts. Surfacing a proposal neither blocks authorized work nor forces a question.
  Owner apply and each peer's adoption retain their existing contracts; neither
  grants permissions. Progress, route changes, diagnostics, polish or age alone
  do not require an objective revision.

These are shared Agent instructions, not a prescribed diagnosis, search method
or second machine-enforced outcome qualifier. Ordinary replan already supports
evidence-based continuation or adjustment; enabling Stride is not required for
that judgment or for generic subsequent-work feedback.

| Layer | Existing responsibility |
|---|---|
| Ordinary replan | Review the goal, unmet requirements, work and evidence; record a justified decision through the existing semantic outcome and Vision/path contracts. |
| Optional `evidence_conditioned_v1` | Add the source-bound `stride_control` contract and `stride_decision_v2`: action, independently justified axes, `next_probe`, and `previous_review` when a prior accepted decision is delivered. |
| Captured replan reader | Deliver review facts before writeback format on the same immutable snapshot, with Stride off or on; reads grant no authority. |

Stride is more than another guidance paragraph. At its applicable cadence or
observed-stall reviews, a current evidence-linked `agent_vision.stride_decision`
is required before typed progress, a successor, blocker or terminal outcome can
settle the obligation. Enabled fresh-path decisions also retain their existing
structured-decision validation. The [structured contract](#structured-stride-control)
owns those field, reference and review requirements; the shared planning
guidance does not replace or add to them. The inherited capability default is
`evidence_conditioned_v1`; explicit `off` and saved legacy cadence-only
configurations retain their meaning, as described in [Default review cadence](#default-review-cadence).
Unknown versions fail before mutation. No new
permission, scheduler or automatic route actuator is introduced here.

The [captured reader](turn-envelope-v0.md#captured-replan-reads--捕获后的重规划读取)
changes information delivery, not the existence of evidence-based replanning.
A reader or settlement improvement observed with Stride off is not evidence of
Stride benefit. Delivery and isolation checks remain separate from actual
decision adoption, useful subsequent outcomes and comparable complete cost.

Heartbeat templates consume this owner; they must not invent a separate
two-stall replan or self-pause policy. Operation-local recovery first reconciles
ambiguous effects. Local work correction preserves unaffected Todos and the
original accountable Turn; a material scope/direction change still uses the
existing Vision/ACK/successor contracts. The prompt and skill now remove those
legacy count rules; Core stall detection and configured periodic reviews remain.

心跳模板不再另设“两次停滞就重规划、再两次就暂停”的规则。操作恢复先核对不明
副作用；局部纠偏保留无关工作和原 Turn 结算，扩大范围仍走 Vision/ACK/successor。
到期复核可以维持原路线。纠偏写入、后续工作采纳、结果改善分别验证；Core 原有的
停滞识别和周期复核不变。

共享规划指引在 Stride 关闭和开启时都存在：先对照原始意图、当前目标、累计要求、
用户方向、实际工作和证据，选择有价值且有资格执行的工作，并计入完整边际成本。
Todo 顺序和 Agent 暂定筛选规则可调整；到期复核可以继续、重排或替换未完成工作，
不强制换路。冻结验收、优先级、权限、预算与停止条件保留，不因失败改写标准；
文档、peer 与规划本身不授予权限。宣布达成须有逐项当前权威证据；未证、阻塞、
耗尽或被替代都不等于达成。决定和计数不证明采用或改善，负结果和代理指标保留
适用范围。`no_followup` 前复查剩余要求，有合理下一步就继续或重规划，无需等待
指定 successor；空队列不缩小范围，否则说明已无下一步的依据，不虚构工作或为
活跃而消耗预算。

判断与证据写回既有 Vision/path delta，允许有依据的不变决定。只有用户方向发生
实质变化、使当前 objective 误导时才提出目标修订；范围冲突、缺证据与旧展示文字
分别处理。复用待处理提案与内联事实，只读缺失上下文，不轮询或逐轮补修订回执。
展示提案不阻塞授权工作或强制提问；owner apply、各 peer 自主采用及其权限边界
不变。进展、路线调整、诊断、润色或时间经过本身都不要求修订目标。

这些是共同的 Agent 指引，不是指定诊断／搜索方法或第二套结果验收器。默认 replan
原本就支持基于目标和证据继续或调整，也能读取通用后续工作反馈。可选 Stride 另经
`stride_control` 提供 `stride_decision_v2` 的 action、独立轴计划、`next_probe`，以及
存在前次已接受决定时的 `previous_review`。适用的周期／停滞复核必须先记录当前且
绑定证据的决定，才能结算 typed progress、successor、blocker 或 terminal；启用后的
fresh-path 决定仍受既有结构校验约束。这些是机器执行的字段、引用与复核要求，
不能一概称为建议文字，也不是本段新增的门禁。

继承能力配置时默认启用 `evidence_conditioned_v1`；显式 `off` 和已保存的旧版仅周期
配置保留原语义，详见[默认复盘周期](#default-review-cadence)。未知版本在写入前拒绝。
捕获后的 reader 在开关两种
情况下都先交付复盘事实、再交付写回格式；它改善信息交付，不是首次引入证据驱动
重规划。关闭 Stride 时观察到的读取／结算改善不能归为 Stride 收益。权限、调度器与
自动路线执行权不变；投递与隔离验证不证明实际决策采用、有用成果或可比完整成本。

### Configure review cadence

Use the existing **Goal review and stride** capability editor, selecting device
defaults or an explicit Goal target to configure the review cadence (six settled
work Turns by default). Evidence-conditioned stride (`evidence_conditioned_v1`)
is unconditionally enabled as the live strategy; there is no live on/off toggle
and no separate stride timer. An explicit Goal review unit/count still pins that
interval, and clearing the cadence restores live device defaults via the editor
or `--clear-execution-replan-after-turns --clear-execution-replan-after-todos --execute`.
The runtime reads older Goal and device configuration. Device v2 saves retain
`stride_strategy` for earlier runtimes to read after rollback. The current
policy applies when resuming an unfinished review after upgrade. Its writeback
needs a current stride decision when the review requires one.
Activation cannot authorize experiments, spend
quota, clone a checkpoint, relax acceptance or rewrite a frozen experiment.

在既有「Goal 复盘与步幅」能力中心中选择设备默认值或明确的 Goal 来配置复盘周期
（默认每 6 个已结算工作 Turn）。基于证据的步幅策略（`evidence_conditioned_v1`）
现为无条件生效的在线策略，不再提供在线开关，也没有第二个独立计时器。显式设置 Goal
计数依据和数量仍会固定该周期，可通过编辑器或 `--clear-execution-replan-after-turns
--clear-execution-replan-after-todos --execute` 恢复设备默认值。旧配置文件中残留的
`stride_strategy` 字段仍可读取。设备 v2 文件保存时保留该字段，供回退后的旧运行时
读取。升级后续做未完成的复盘时，按当前策略写回，需要步幅决策的复盘须提供该决策。
策略不会授权实验、消耗配额、复制 checkpoint、放宽验收或改写冻结实验。

### Structured stride control

The sole live strategy is `evidence_conditioned_v1` (historical `"off"` records
remain readable for read-only audit/replay). The initial implementation replaces
its fixed evidence-label mapping with **three independently justified coordinates**.
Pin the exact source revision when comparing runs. Frozen workers retain their
installed source; historical fixed-vector declarations remain readable without
being reinterpreted as new decisions.

The full, compact CLI and Host packets expose `replan_action_packet.stride_control`.
Declare `agent_vision.stride_decision` using `stride_decision_v2`, the strategy,
actual context and admitted obligation references, Agent-assessed `basis`, and
an explicit `action`:

- `grow`: expand a supported route's complete implementation, scale or coverage;
- `switch`: test a different mechanism against the declared reference method;
- `verify`: resolve a specific uncertainty that determines whether to grow or switch.

Each of the three `axes`
contains a concrete `plan` (up to 120 characters) and `reason` (up to 96), instead
of a relative adjustment enum. Work size describes a complete experiment;
route distance names the reference method and changed assumption or mechanism;
validation scope describes the evidence needed to decide. Expanding useful work
is encouraged when supported. A switch can require a larger implementation and
wider validation, while continued research can resolve uncertainty in the
existing route. Basis does not select a vector, and tuning alone does not
establish a route switch. The minimal packet example demonstrates authoring
syntax; its action is not a recommendation for the current evidence.

`shrink` is not a new decision option. Both historical v1 shapes remain readable
with their original values, including normalized off-mode attachments, but cannot
discharge a fresh enabled review. The wire-schema revision changes authoring,
not the single selectable strategy or the meaning of recorded experiments.
Required acceptance and authority remain unchanged.

`next_probe` records `scope`, `prediction`, `minimum_evidence`,
`adoption_criterion` and `cost_bound`. Choose a **complete experiment
that can reach an interpretable conclusion**, including implementation and
validation, rather than the smallest Todo. Preserve unfinished useful work and
the best qualified artifact. Do not repeat a smaller probe merely because the
previous decision was not adopted or a repeated observation added no information;
resolve the execution gap or name the changed inputs/new uncertainty first.
A `verify` action names the grow-or-switch decision its result will inform;
repeated checking without new information is not a default continuation policy.

When evidence weakens the current route, the existing `route_distance` guidance
asks for a small set of genuinely different explanations or approaches before
selecting an experiment: representation, decomposition, search method or
information source as applicable. Contrast predictions and full costs, preserve
the qualified incumbent, and choose a comparison that can change the next
decision. Parameter variants alone are not distinct mechanisms. Missing feedback
is a wait/evidence gap, not evidence that a route failed or alternatives were
exhausted. This is opt-in Agent guidance in the existing axes/reasons and
`next_probe`, not a new proposal field, forced pivot, branch scheduler, permission
or automatic experiment launch. A larger portfolio or a recorded switch does
not establish adoption or benefit; subsequent evidence must still qualify both.

With a staged reader, read `decision_value_review` in the review stage before
choosing work. The writeback stage carries the authoring and settlement
contract. Both stages use the same captured decision.
In the Complete Turn review, when every indexed acceptance gap has the same
resolution hint, `outcome_requirements_index.shared_resolution_hint` applies to
all its `acceptance_gaps` rows. The captured rows retain the original hints.

当证据削弱当前路线时，现有 `route_distance` 指引要求先提出少量真正不同的解释或
方法，再选择实验；可考虑表征、问题分解、搜索机制或信息来源。比较各自预测和
完整成本，保留已验证的当前最佳产物，选择能改变下一步决策的对照。相同机制的
参数变体不算不同路线；缺少反馈属于等待或证据缺口，不证明路线失败或其他方法
已经穷尽。这仅补充启用策略后的既有轴、理由与 `next_probe` 指引，不增加字段、
强制转向、分支调度或执行权限。记录了切换或更多候选，不等于执行或效果已经成立。

使用分阶段读取时，在选择工作前读取 review 阶段的 `decision_value_review`。
writeback 阶段提供编写和结算契约。两个阶段都读取同一次已捕获决定。
Complete Turn 的 review 阶段中，如果索引里的每条验收缺口都带有相同处理指引，
`outcome_requirements_index.shared_resolution_hint` 适用于其中每条 `acceptance_gaps`。
原始捕获中的缺口仍保留各自的指引。

When a prior accepted decision is delivered, `previous_review` references its
exact `replan-decision-*` id and separately records:

- `adoption`: executed, partially executed, not executed or unknown;
- `information_gain`: new evidence, repeated evidence or unknown;
- `goal_gain`: improved, flat, regressed or unknown;
- delivered evidence references and the bounded lesson for the next experiment.

The authoring contract exposes `review_reference_limit` (3). It applies separately
to `previous_review.evidence_refs` and `explore_review.considered_refs`.

编写契约的 `review_reference_limit`（3）分别限制上述两个引用列表。

A claim needs evidence references; unavailable evidence remains unknown. These
are explicit Agent assessments, not host certification of scientific truth.
The next review retains the assessment with the original decision and subsequent
observations, so planning, execution, information and target benefit remain
separately inspectable.

Co-enabled Explore Graph/Harness supplies a scoped `explore_basis`: references
into its existing findings, selected work branches and omitted-result read path.
It does not create another graph or rerank branches. `explore_review` binds the
basis revision and records considered finding ids, disposition (`used`,
`deferred`, `no_applicable_evidence`, `unavailable`) and reason. A scoped
counterexample is not a universal route ban, planner selection is not execution,
and co-enablement is not evidence of synergy. Foreign/undelivered references,
stale revisions and declaring unavailable evidence as empty are rejected. A
changed evidence basis requires reassessment under the original Turn identity,
not another quota debit. Disabled Explore adds no Explore assessment duty.

For a considered finding omitted from the bounded basis, follow the global
`result_page.next_command` (or increase its page size), then add
`explore_review.result_pages: [{"revision": "<page revision>", "offset": 3, "limit": 3}]`.
Copy these three coordinates from each page actually read; keep
`explore_review.revision` bound to the original Explore basis. At most three
distinct pages and three considered findings fit the existing Vision budget.
Writeback replays the requested slices of the current, strictly validated
Explore source and admits only findings present in those pages. The page
revision binds the ordered full result contents and Goal/reader scope; it is
not the bounded basis revision. Same-Goal peer findings remain reusable.
Changed or unavailable source, forged membership and node-filtered pages are
refused. Reread and reassess under the original Turn and obligation. This
optional v2 field is retained in decision/history readback; ordinary reads stay
read-only and no receipt store, claim, spawn or extra quota debit is created.
Source replay verifies the declared citation, not that the model understood or
adopted it. Existing v2 decisions without pages and historical v1 reads retain
their behavior. Other detail routes are not supplemental citation sources.

An Explore page read with `--todo-id` prioritizes that canonical open task's
explicit question links. Its descriptor adds optional `todo_id` beside
`revision/offset/limit`; preserve it in `result_pages`. The source replays those
links, ownership and page revision before accepting citations, while retaining
the originally delivered global basis and `explore_review.revision`. Missing,
closed, newly foreign-owned or relinked tasks invalidate old scoped pages.
Global pages without `todo_id` keep their existing contract. Task focus changes
read relevance, never task admission or an enforced choice of experiment.

The typed owner validates shape, references and declared provenance before the
fresh Vision path exit. For `required_agent_vision_missing`, a fresh path
establishes the first baseline. When the review has a context ID, the stride
decision must match that context as well as the admitted obligation. On a
mismatch, read `context_recovery`, reassess and retry the same Turn without a
second admission or debit. Existing Vision gap reviews keep their original
obligation binding across shared-pool changes.

When an enabled Goal reaches a periodic review or an
existing observed-stall review (`typed_progress_repeat`, `no_progress_streak`,
`repeated_action_loop`, `external_progress_review_drift`), every
accepted exit must also record a current `agent_vision.stride_decision`: a new
progress observation, runnable successor, blocker or coverage-backed terminal
result cannot silently replace that decision. The typed outcome remains legal
and retains its own evidence gate. The decision references both the due
obligation and its delivered review context. A terminal review may attach it to
an evidence-linked `stop` path. A Todo successor transition alone cannot settle
the review. An evidence-linked `continue` or `no_change` decision can retain useful
unfinished work without manufacturing a new progress identifier or successor.
Explicit acceptance/capability outcome restrictions still apply. Other replan
sources retain their existing exit policies; `off` retains the prior stall exits.
This changes the completeness of an enabled review, not stall detection, cadence,
authority or the choice of action.

All attachment text counts toward the existing
1,800-character Vision budget. The live packet exposes field limits. Legacy
recorded declarations and old explicit off-mode attachments retain transport
compatibility; a newly enabled fresh-path proposal requires v2 action,
concrete plans/reasons and minimum evidence.

The proposal does not execute or split a Todo, launch a child, submit a candidate,
spend quota or certify gain. Ordinary Todo/Next Action and existing admission
owners govern work. `off` preserves ordinary projection and review semantics.
Evaluate actual artifact adoption, task outcomes and complete marginal cost
before calling this strategy beneficial.

**中文：** 初版只保留一套可选策略和总开关，沿用现有配置值，比较时固定确切源码。
新提案使用 `stride_decision_v2` 数据格式，显式选择 `grow | switch | verify`，三个轴
分别填写具体 `plan` 与 `reason`，移除 `shrink` 和含糊的 `hold` 选项。grow 扩大有
支持的路线；switch 尝试不同机制；verify 解决决定扩大或切换的具体不确定性。
切换需说明参照方法与
机制变化，不能把调参重命名成新路线。工作单位是连贯的可验收交付或能产生可解释结论的完整实验，
有支持时扩大工作；新路线可能需要更大实现，不稳定证据可能需要更多验证。
最小示例仅演示格式，不是当前证据的行动推荐。下一实验须说明最低证据、预测、
采用条件与完整成本。上轮复盘分别判断实际采用、新信息与目标收益，缺证据保持未知；
不反复缩小未被采用或没有新信息的探针。Explore 开启时，绑定既有图谱/规划的证据
revision 与具体 finding，说明采用、暂缓、无适用证据或读取不可用及理由，保留范围、
反例和省略项的读取路径；不开新图或第二个 planner。错源、错引用、过期依据拒绝，
按原 Turn 身份重新审视；不开额外执行权或配额。机器校验提案结构与引用，不能证明
模型判断正确或已提升收益。两种历史 v1 决策保留原义读取兼容，但不能完成新的
启用策略复盘；数据格式更新不增加可选策略版本。
策略启用且周期复盘到期，或既有停滞复核触发时（`typed_progress_repeat`、
`no_progress_streak`、`repeated_action_loop`、`external_progress_review_drift`），
所有可接受出口都须记录绑定本次义务的
`agent_vision.stride_decision`。新进展、可执行后续任务、阻塞或有覆盖证据的终止
仍可作为结果，但不能代替复盘决定；决定须引用本次义务及交付的复盘上下文，
单独创建后续 Todo 也不能结算到期义务。
终止时可把决定附在有证据的 `stop` 路径上。有证据的 `continue` 或 `no_change`
可以保留尚未完成的有用工作，不必编造新进展标识或后续任务；验收和能力 owner
显式限定的结果仍须遵守。其他 replan 来源和 `off` 模式的停滞出口保持原规则。
这补齐启用后的复核内容，不改变停滞检测、周期、权限或替 Agent 选择动作。

The same opt-in strategy covers ordinary engineering, organizing and maintenance.
`grow` expands a coherent accepted deliverable, including related integration,
validation and readback; it does not enlarge authority, postpone settlement or
bundle independent commitments. Compare complete marginal cost and quality in
the next review. A synthetic admitted-work journey proves protocol adoption,
not improved model decisions or net efficiency.

同一可选策略也覆盖普通工程、整理和维护：grow 扩大连贯的可验收交付，包含相关
集成、验证和回读，不扩大权限、延迟结算或捆绑独立承诺。下次复盘核查质量与完整
边际成本；合成准入链路只能证明协议采用，不能证明模型决策或净效率改善。

补读全局结果分页后，可在 `explore_review.result_pages` 中附上实际读取页面的
`revision`、`offset`、`limit`，最多三页；`explore_review.revision` 仍引用原有界
证据版本。提交时从当前可信来源重放页面并核对 `considered_refs`，支持同一 Goal
其他 Agent 产出的证据。来源变化、不可用、伪造成员或按节点筛选的页面会被拒绝，
应在原 Turn 和原复盘义务下补读并重新评估。读取不写入回执或扣额度，分页引用随
决策保留到历史和下次复盘；来源核验不证明模型理解、采用或研究收益。

通过 `--todo-id` 读取的 Explore 页，按当前 canonical 开放任务的明确问题关联排序；
页面描述在 `revision/offset/limit` 外携带可选 `todo_id`，引用时保留。可信来源重放
当前关联、归属和页面版本，原全局 basis 与 `explore_review.revision` 不替换。
任务缺失、关闭、改由他人认领或关联改变时旧页失效。未携带任务 ID 的全局页面保持
原契约；任务范围只改变证据相关性，不授予准入或强制选题。

### Todo meta-goal / Todo 内的元目标

An admitted Stride review can attach `agent_vision.stride_decision.meta_goal`
to one open Agent Todo it retains in `todo_delta`. If the Turn is bound to a
Todo, use that Todo's exact ID. The optional object contains `todo_id`,
`objective`, `resolution_criterion`, and `evidence_refs`. Start a question
with empty references. The enclosing Stride `action` and `next_probe` express
the chosen response and the first work slice.

An open meta-goal follows the Todo across ordinary Turns in
`work_context.stride_meta_goal`. In the next applicable Stride review, submit
`todo_id` and the exact `previous_decision_ref` from `todo_meta_goals`. Readback
recovers the recorded objective and criterion. A continuation with the original
text remains readable and writable.

The review shows at most six saved questions. If the bound Todo has an open
question, the review includes its exact previous decision reference even when
newer questions fill the other slots.

When the continuation omits `evidence_refs`, it reuses up to three distinct
citations from the same writeback's `path_delta` and `previous_review`, in that
order. Each must resolve to settled work on the same Todo and Agent within the
current Goal lifetime. A typed progress citation can resolve to the exact
settlement reference for the same observation. Explicit `evidence_refs` select
different evidence under the same scope checks. An action change while the
question remains open and a textual resolution require settled work since the
last decision. A measured resolution can also cite a current passing
verification from earlier in the same question. Omitting the whole `meta_goal`
preserves the last question. A resolution ends the question and a later review
can start another on the same Todo.

The preview and both citation forms use the same settlement readback for the
exact work record. A pending writeback stays readable in history. It qualifies
after the spend receipt is committed or the settlement owner confirms a typed
no-spend closeout. The accepted writeback retains its exact qualified references.
If the settlement source becomes unavailable, Todo detail still displays the
saved question and decision and marks the evidence gap.

In a bound review, a subsequent settled evidence row can include a
`measurement_preview` from its verified writeback's Explore attachment.
The preview groups candidate observations by their exact profile (metric, unit,
direction, input revision, comparison scope and evaluator) and retains their
evidence refs. Omitted profiles and separately recorded findings remain
available through Explore and exact history reads. Apply the original criterion
to the delivered observations before changing course. Yardstick remains
optional and can explain a ranking disagreement.

在已绑定的复盘中，后续已结算证据可以提供经结算核实的原写回所附带的
`measurement_preview`。预览按指标、单位、方向、输入版本、工况和评估器的
精确组合归组候选数值，保留各自的证据引用。省略的测量组合和单独记录的发现
仍可通过 Explore 和精确历史引用读取。调整路线前按原验收条件核对数值。
Yardstick 可选，用于提示排序分歧。

A question with a quantitative acceptance criterion can declare
`meta_goal.measurement_basis.authoritative` using the six dimensions above.
A bound review delivers a Yardstick reversal alongside the question only when
all six match and its target cites the opening decision's `question_ref` or
the same explicitly declared `measurement_basis.acceptance_ref`. The opening
reference survives intermediate reviews. An ordinary Turn on that Todo uses
the same question and profile when selecting a Yardstick cue for its opening.
Other cues remain available in Explore. When a question is open, the initial
read prioritizes general Yardstick guidance only alongside a matching cue.
When a candidate for the open question has a current settled verification that
passes the original threshold, the opening prioritizes that proof even when the
comparison points to another candidate. The comparison and its general
guidance remain available from the original capture.
The bound review also puts the settled proof first. Its
`current_passing_verification_ref` identifies the current passing settlement
in the evidence preview. Read the sampled comparison from the original
capture if it helps explain the result.
Ordinary Host input also defers a comparison covered by current settled proof
when the digest-bound reader is unavailable. It retains inline guidance and
other comparisons in that case. With a digest-bound reader, the original
capture supplies deferred guidance, larger optional authoring
templates and cross-Todo queries via `guidance_ref`, `template_ref` and
`work_yardstick_command_ref` when present.
Use `detail_ref.context_read --select` with that pointer when needed.
Enable Yardstick on the Goal when a proxy could change candidate selection.

When Explore is available, the Stride writeback contract supplies the
`meta_goal_measurement` fields for opening a measured question. The same form
works with Yardstick off.

For a question that requires a passing candidate, also declare
`measurement_basis.verification` with the evaluator's `evaluation_ref` and
inclusive numeric `threshold`. Cite the question or shared acceptance ref and
the result in the settled Explore attachment's `evidence_refs`. Its execution
observation binds the result to the candidate digest. Its measurement names that
candidate, result, evaluator and original comparison conditions. Reviews and Todo
details return the measured value and the executed method. Ordinary work receives
the newest settled verification since the question opened in
`work_context.stride_meta_goal.latest_verification`, including a failing retest.
For a matching Yardstick comparison, ordinary work carries the compared
candidate's own latest passing verification under `current_passing_verification`
when it differs from the newest verification. When the newest verification fails
and the comparison has no current passing proof, the opening carries the most
recent candidate whose own latest verification passes. Each evidence reference
opens the candidate's exact settlement.
The Todo detail shows the same result even after a review that carries the question
forward without citing it. Its evidence reference opens the exact work record.
When the sampled leader's latest settled numerical check falls outside the
original threshold, the scoped Yardstick cue gives its exact candidate and
evidence reference in `rejected_candidate`. Explore still carries the sampled
ranking and any disagreement. A subsequent passing verification restores
the comparison cue. An interrupted check with no validated measurement leaves
prior counterevidence in place.
The optional `work_yardstick_decision.candidate_labels` binds up to eight
distinct selectable labels to exact `sha256:` candidate references. A settled
failure of the sample leader or another labeled candidate in the same
comparison can prompt the work opening and bound review to deliver one
`next_probe_candidate` with its label, exact reference
and sampled finding, value and evidence reference. This uses the best unique
comparable observation among labeled candidates awaiting a full check in
the same question. When that candidate's previous settled check produced no
valid measurement, `next_probe_candidate.latest_verification` carries its
exact receipt to inform the retry decision. When collecting comparison
samples, keep the exact label and digest of a candidate already excluded by
the settled check. Sample the candidates still awaiting that check. The opening
and review cite the settled receipt for the exclusion and use actual samples
to rank pending candidates. A sole comparable pending sample is enough to suggest its full
check, with no comparison leader or reversal. Tied best samples produce no
suggested candidate. For a failure on another labeled candidate, the cue keeps
the sample leader in `comparison_candidate_ref` and cites the failed candidate
in `rejected_candidate`. When a current passing verification is available, use
that evidence. A suggested next check remains within the existing scope and
budget. The original full check determines acceptance.
The staged review includes this candidate with `work_yardstick_reversal`
when the two orders disagree, and uses `work_yardstick_next_probe` otherwise.
If the bound Todo's `evidence` in that review contains a unique row with the
same evidence reference and verification result, the candidate uses
`latest_verification_ref` to point to that row. Otherwise the candidate
includes the full receipt. The original capture retains the full receipt.
In ordinary work, a pinned initial Context Reader command can present the
selected cue's `next_probe_instruction` on a separate line after its complete
JSON page record. The instruction is optional when the cue is outside the
visible page or the output budget is tight. JSON readers keep it in the page.
The candidate and its evidence remain in the selected context. Pagination
continues over those exact bytes. Required reads still precede work.
This read works with Yardstick off. Within the six-row preview, the review
keeps the newest applicable verification since the question opened and, when
available, the most recent candidate verification that still meets the
threshold. The remaining slots show settled work since the last decision.
To resolve the question, cite a candidate's latest settled verification under
the original criterion that meets the threshold. Equivalent verification
from the same source and measurement keeps the first qualifying settlement's
position and evidence reference. Additional evidence references remain in work
history. A retest with different verification
evidence supersedes an earlier result for the same candidate, even when it reuses
the result reference. When every candidate fails, keep the question
open. A question about *whether* any candidate qualifies may use a textual
criterion that allows a negative conclusion.

有量化验收条件的问题可在 `meta_goal.measurement_basis.authoritative` 声明上述六项。
已绑定复盘只在六项均吻合且 Yardstick 目标引用原问题的 `question_ref` 或双方明确声明的
`measurement_basis.acceptance_ref` 时，把排序分歧与问题一并交付。中途复盘沿用首次
提问的引用。这个 Todo 的普通执行轮也按同一问题和测量条件选取首读的 Yardstick 提示。
其他提示仍可从 Explore 读取。有未决问题时，首读仅在存在匹配提示时优先交付通用指南。
当当前问题已有候选通过原阈值下的已结算核验时，首读优先交付这份证据，即使比较指向另一候选。
候选比较和通用指南可从原捕获按需回读。
已绑定复盘同样优先交付达标证据，`current_passing_verification_ref` 指向预览内当前达标的结算。
需要解释采样排序时，可从原捕获读回比较。
宿主暂时无法按摘要读取原捕获时，普通执行轮也延后当前达标证据已覆盖的比较，
其余比较和内联指南仍可读。宿主支持按摘要读取原捕获时，可按需回读延后的通用指南、
较长的可选写回模板和跨 Todo 查询。看到 `guidance_ref`、`template_ref` 或
`work_yardstick_command_ref` 时，可把该指针传给
`detail_ref.context_read --select`。代理指标可能改变候选选择时，可在 Goal 设置中开启 Yardstick。

Explore 可用时，Stride 写回契约通过 `meta_goal_measurement` 提供首次提出量化问题所需的字段。
关闭 Yardstick 时也可采用这套字段。

如果收口条件要求至少一个候选达标，再用 `measurement_basis.verification` 声明验证评估器的
`evaluation_ref` 和含边界的数值 `threshold`。后续已结算 Explore 写回的 `evidence_refs`
同时引用原问题或共享验收来源以及结果。执行记录把结果绑定到候选摘要，测量记录使用同一候选、
结果、验证评估器和原工况。复盘和 Todo 详情可回读实测值和实际方法。普通工作轮通过
`work_context.stride_meta_goal.latest_verification` 收到本次提问以来最近一次已结算核验，
包括失败的复测。当 Yardstick 对照匹配当前问题时，若对照候选的最新核验达标且不同于最近一条
核验，普通执行会在 `current_passing_verification` 提供它。最近核验失败且对照候选缺少当前通过
证据时，首读提供其他候选中最近一份仍有效的达标核验。证据引用可回读候选的确切结算。
中间复盘沿用问题但未再次引用核验时，Todo 详情仍显示同一结果，可用证据引用回读原工作记录。
采样首选的最近一次已结算数值核验超出原门槛时，作用域内的
Yardstick 提示用 `rejected_candidate` 给出这个候选和原证据引用。Explore 保留采样排序及分歧，
候选在后续核验达标后恢复比较提示。中断且没有有效测量的核验保留已有的反证。
可选的 `work_yardstick_decision.candidate_labels` 将至多八个不同的可选标签绑定到确切的
`sha256:` 候选引用。采样首选或同一比较中另一个有标签的候选完整核验超限后，工作首读和已绑定复盘可用
`next_probe_candidate` 交付一个下一候选及其标签、确切引用、采样发现、数值和证据引用。
候选从同一问题下待完整核验且有标签的可比采样中选取唯一最佳值。若该候选上一次已结算的核验
没有有效测量，`next_probe_candidate.latest_verification` 提供原回执，供判断是否重试。
采集可比样本时，保留已被结算核验
排除的候选标签和确切摘要，只测待核验候选。首读和复盘引用原失败回执，并按实际采样排序。
只剩一个可比的待核验样本时，可建议对该候选做完整核验，此时没有采样首选或排序分歧。
最佳采样值并列时不给出下一候选建议。
若超限的是另一个有标签的候选，
`comparison_candidate_ref` 仍指向采样首选，`rejected_candidate` 引用实际超限的候选。已有当前达标证据时先用
该证据。建议的下一次核验受原作用域和预算约束，仍按原完整核验决定验收。
阶段化复盘在排序分歧时将候选与 `work_yardstick_reversal` 一并交付，其他情况用
`work_yardstick_next_probe`。
如果同一复盘中，所绑定 Todo 的 `evidence` 恰有一条证据引用和核验结果均相同的记录，
候选用 `latest_verification_ref` 指向该记录。其他情况下，候选仍携带完整回执。
原始捕获保留完整回执。
普通工作轮的 Context Reader 可在绑定捕获的首读命令中，先提供完整的 JSON 页记录，再单独显示
选定提示的 `next_probe_instruction`。当前页未完整展示该提示或输出容量不足时可省略这行。
JSON 读取将建议保留在页内。候选及其证据仍在所选上下文中，分页沿用这些确切字节。
先完成必需读取再开始工作。
关闭 Yardstick 时同样交付核验结果。六条预览中保留本次提问以来最近
一次适用核验，以及仍然达标的候选中最近的一次核验。其余位置展示上次决定后的已结算工作。
收口须引用某个候选在原验收条件下最近一次已结算的达标核验。该候选在同一验收条件下
后来结算的复测只要提交不同的核验证据，即使沿用相同结果引用，也可跨复盘替代旧结果。
同源且同测量的回放沿用首次合格结算的顺序和证据引用，补充旁证仍保留在工作历史中。
所有候选都未达标时，问题保持未决。若问题允许以
“没有候选达标”作结，可使用文字验收条件。

Keep new questions brief. Put actions and probes in their existing Stride
fields and give each axis its own decision-relevant reason. Use a citation
once when it serves both the Vision path and the meta-goal. The same
1,800-character Vision budget counts the authored text and references.

Read the latest question, action, probe and cited evidence in the App's Task
Request details or with `loopx --format json todo list --goal-id <goal> --todo-id
<todo>`. Detail reads
open the decision journal when a source is recorded for the Todo in the current
Goal lifetime. The exact CLI read also provides recent eligible source refs under
`subsequent_evidence` for an open question. Use `loopx --format json history --goal-id <goal> --agent-id <agent>
--evidence-ref <ref>` to resolve the exact decision and each cited source row.
The references document which evidence the Agent cites for its choice.
Execution, Goal acceptance and gain follow their existing evidence contracts.

在已准入的 Stride 复盘中，Agent 可用 `agent_vision.stride_decision.meta_goal`
为 `todo_delta` 中保留的一项开放 Todo 声明元目标。如果 Turn 已绑定 Todo，使用该 Todo 的
精确 ID。首次写入 `todo_id`、`objective`、`resolution_criterion` 和空的 `evidence_refs`。
外层的 `action` 和 `next_probe` 表达所选元决策动作及首个工作切片。

普通工作 Turn 通过 `work_context.stride_meta_goal` 接续未决目标。后续复盘提交
`todo_id` 和从 `todo_meta_goals` 取得的精确 `previous_decision_ref`。读取时沿用
已记录的目标和判据。仍可读写带原文的续写。

复盘最多展示六个已记录的问题。当前绑定的 Todo 若有未决问题，即使其余展示位已被更新的
问题占用，复盘仍会提供该 Todo 的原决策精确引用。

续写省略 `evidence_refs` 时，按顺序从本次写回的 `path_delta` 和 `previous_review`
复用至多三条不同引用。证据须来自当前 Goal 生命周期内同一 Agent、同一 Todo 的已结算工作。
类型化进展引用可解析为同一观测的精确结算引用。需要选择其他证据时，可显式填写
`evidence_refs`，沿用相同范围校验。保持问题未决而改变动作，或按文字条件收口，须引用
上次决定后的已结算工作。量化收口也可引用同一问题中较早且仍然达标的核验结果。省略整个
`meta_goal` 会沿用上次问题。收口后可在后续复盘中为同一 Todo 提出新问题。

预览、显式引用和简写引用共用同一条工作记录的结算回读。待结算写回仍可从历史查看。
扣额回执提交或结算归属方确认类型化免扣额收尾后，才可作为后续证据引用。已接受的写回
保留核验通过的精确引用。结算来源不可读时，Todo 详情仍显示已保存的问题和决定，并提示
证据暂不可核验。

简洁提出新问题。动作和探针沿用现有 Stride 字段，各轴说明各自影响决策的依据。
一条引用可同时支持 Vision 路径和元目标，只填写一次。实际写入的文字和引用计入原有
1,800 字符 Vision 预算。

在 App 的任务要求详情或用 `todo list --todo-id` 回读元目标、动作、探针及证据。
详情仅在当前 Goal 实例下的该 Todo 有记录来源时读取决策日志。
用 `history --evidence-ref` 回读原决策和原证据。引用记录的是 Agent 作出选择所用的证据，
实际执行、Goal 验收和收益沿用各自的证据契约。

### Source-bound comparison selection

With Explore planning and `evidence_conditioned_v1` enabled, the existing
turn-context result page can include `comparison_candidates`. Each card links
an actionable, own-or-unclaimed canonical Todo to its current results on that
page through explicit Explore node references. The default page has three
results; an explicitly expanded page retains every linked result, up to the
existing 20-result limit. An outcome contains
`node_id`, `finding_id`, and `source_sha256`, the digest of the full scoped
result. These links survive into `stride_control.explore_basis`; an Agent can
compare the actual result contents before planning further work. Planner rank
does not grant or remove execution permission: eligible linked Todos from the
planner's unselected pool can also supply cards. Negative findings do not
automatically penalize, forbid or replace a route.

A v2 decision may optionally copy one exact outcome and its Todo into
`explore_review.selected_candidate`:

```json
{
  "todo_id": "todo_current_probe",
  "node_id": "current-question",
  "finding_id": "current-result",
  "source_sha256": "<64 lowercase hexadecimal characters from the source card>"
}
```

This declaration requires `disposition: "used"`, the selected finding in
`considered_refs`, and `retain:todo_current_probe` in the same Vision's existing
`todo_delta`. Qualification of a fresh Vision stride decision checks the
current source link and exact content digest; an unrelated fresh-path or
successor outcome cannot make an invalid binding qualify as that decision.
Changed source requires reassessment. For an enabled periodic or observed-stall
review listed above, a standalone canonical successor ACK cannot replace the
current evidence-linked stride decision. Other obligation sources and the
disabled strategy keep their existing outcome gates; a successor ACK alone
does not make an attached comparison selection an accepted decision or executed
work.
The optional fields share the existing Vision budget. A decision without this
field, disabled planning, and the strategy's `off` mode retain their existing
behavior and authority.

Cards use the existing result page coordinates and limits. If a card is not
visible, read a current global result page and attach its coordinates in
`explore_review.result_pages`. Increasing the existing `--result-limit` to its
maximum of 20 can expose more Todos linked to the same finding. The page's
`omitted_comparison_candidates` reports remaining omissions; more than 20
matching Todos on one page are not all selectable through this optional
binding. Up to three replayed pages and three considered findings remain the
existing upper bounds. No new pagination or scheduling protocol is created.

The selection records evidence-backed **planning intent** for the retained
Todo. It does not reserve that Todo or force the next scheduler choice. Another
legally admitted Todo may run; its result remains attributable to its own work.
The existing `decision_followthrough.planned_work` and scoped history distinguish
the declared Todo from subsequent evidence, keep execution and Goal gain
unknown without proof, and reject an execution claim supported only by
unrelated work. An identifier or changed source digest cannot certify a new
mechanism. The Agent must explain the mechanism, predicted benefit, evidence
and uncertainty, then perform the chosen work and satisfy the original
acceptance through the existing owners.

The local comparison fixture exercises one original implementation Todo with
three measured alternatives: retaining its program, searching parameters in a
fixed representation, and generating programs from a finite arithmetic grammar.
Each family performs 125 score calls against the same six training inputs.
The choice uses those measured results; an additive positive control can retain
the original program. The selected source is then deployed and executed by an
independent pinned owner verifier on withheld inputs. This checks actual
program adoption within the Todo, not mandatory cross-Todo scheduling or live
provider creativity. Grammar generation CPU, token usage and money are not
equalized by the score-call limit. The controlled Host does not read withheld
inputs before choosing; the fixture is not an adversarial data-access sandbox.
Keep measured choice, reasons and final verifier results in the existing
`path_delta` and Explore findings so the shipped evidence view can show them
beside linked Todo state.

**中文：** 当前结果页可把真实可执行 Todo 与其明确关联的实验结果一起交给复盘，
包括未进入高分候选的合法路线；排名不替代准入。可选 `selected_candidate` 精确
绑定 Todo、节点、finding 及完整来源摘要，同时要求同一 Vision 保留该 Todo。
错源、已变化的结果或没有保留对应工作均不能借别的后继结果混过核验。上述已启用
的周期或停滞复核均不能用单独的后继 ACK 代替当前决策；其他义务和关闭策略时
保留原出口边界，后继 ACK 本身也不证明比较选择已被接受或执行。分页仍沿用
既有坐标与最多 20 项的上限；默认页为三条，显式扩大后每张卡片保留该页全部关联
结果。同一结果关联过多 Todo 时明确显示省略数，不能声称
无限候选均可达。这是有来源的规划意图，不是调度命令；合法 B 任务可以执行，
但不能凭 B 的结果声称所选 A 已执行。实际采用、机制差异和原验收仍需真实证据。
受控实验比较停留原式、局部调参与结构语法搜索，评分调用预算相同；它证明原
Todo 内的实际选程序、部署与独立验收，不证明付费模型创造力、完整成本或普遍
研究收益。选择、理由和实际结果复用现有路径说明、Explore finding 与任务回读。

### Path Delta

A vision packet may include a top-level `path_delta` object; `goal_path_delta_v0`
is its `schema_version`, not its enclosing field. The shared TypeScript authoring
boundary rejects misplaced declared deltas before any write, including through
CLI and Turn. It does not infer a protocol from ordinary metadata field names.
Existing packets may omit the nested schema version; an explicitly supplied
version must match. The look-back rides the existing `--agent-vision-json`
boundary, so it stays explicit without adding more inline CLI flags or expanding
the heartbeat prompt. Historical read compaction remains unchanged.

```json
{
  "vision_patch": {"vision_summary": "Deliver the verified successor."},
  "path_delta": {
    "schema_version": "goal_path_delta_v0",
    "outcome": "replan",
    "prior_assumption": "Polling would produce acceptance evidence.",
    "observed_reality": "Repeated polls produced no material transition.",
    "retained": ["Keep the verified monitor target."],
    "changed": ["Create one runnable advancement successor."],
    "stopped": ["Stop treating polling as completion evidence."],
    "evidence_refs": ["evidence:monitor-poll", "todo:successor"]
  }
}
```

`outcome` is one of `continue`, `replan`, `wait`, `no_change`, `ask_human`, or
`stop`. `prior_assumption` and `observed_reality` are required when the object
is present, together with at least one `retained`, `changed`, or `stopped`
item. The remaining optional lists preserve unresolved questions and
public-safe evidence ids. The enclosing
vision packet's `agent_id` records who made the comparison; `evidence_refs`
point to evidence instead of copying long rationale or raw artifacts.

The path delta shares the 1,800-character `total_agent_vision` budget.
`prior_assumption` and `observed_reality` each allow 320 characters (previously
220); `reentry_condition` remains limited to 180. Keep/change/stop lists accept
at most three 120-character items, unresolved questions at most two
140-character items, and evidence refs at most four 140-character items. The
write path rejects excess data instead of silently truncating it. This is a
compact audit/read model, not a second planner or a new state machine. An
honest `no_change` remains valid when the observed reality does not justify a
different path.

`state` is a lower `snake_case` lifecycle token. Domain-specific states remain
extensible and are treated as open. The write path canonicalizes closure aliases
such as `closed`, `satisfied`, and `vision_satisfied` to `vision_closed`, and
`closed_no_followup` to `no_followup`. Quota/status use the same centralized
closure predicate when reading older persisted packets, so a legacy alias cannot
silently reopen a satisfied vision. Prose or malformed state values fail at the
write boundary with an actionable error.

When a valid packet includes `replan_trigger_summary`, status/quota projects it
as `goal_frontier_projection.acceptance_gaps[]`. If no runnable advancement
frontier remains, that gap is evaluated before monitor quiet skip and can
produce `autonomous_replan_required`. This is the intended self-discovery path:
an agent records the bounded reason the current vision is still incomplete, and
LoopX turns that reason into the next replan obligation without relying on chat
memory or owner reminders.

## Vision Checkpoint

`refresh-state` always emits a per-agent `vision_checkpoint_v0`, and defaults
to the `semantic_closeout` delivery boundary. A material delivery outcome at
that boundary requires an explicit vision decision. A within-Todo recommendation
step (`refresh-state --next-action`) is not a durable mainline change and does
not, by itself, trigger a Vision checkpoint or settle a replan. Direction changes
still use the existing Vision/`path_delta` owner. Historical durable prose-update
receipts retain their checkpoint semantics:

```json
{
  "schema_version": "vision_checkpoint_v0",
  "agent_id": "research-executor",
  "required": true,
  "satisfied": false,
  "decision": "missing_required",
  "delivery_boundary": "semantic_closeout",
  "triggers": [
    {"kind": "material_delivery_outcome", "delivery_outcome": "outcome_progress"}
  ],
  "required_resolution": ["write_vision_patch", "record_unchanged_reason"]
}
```

Ordinary CLI Todo settlement includes the existing Vision authoring schema even
when its default boundary is in-flight. The durable-writeback step also exposes
`semantic_closeout_command_template`: the same admitted Goal, Todo and Turn,
with `--delivery-boundary semantic_closeout --agent-vision-json <file>` selected.
It is an alternative for that step, not another plan, claim, debit or admission.
Material CLI closeout and MCP `complete_task` retain their existing evidence gates.

Choose `command_template` for ordinary in-flight progress without new decision
evidence; use `semantic_closeout_command_template` for new evidence from this
admitted work, a route change or Todo completion. Bind the evaluated artifact/input
and actual decision in fresh Vision/path_delta, including `continue`/`no_change`
when retaining the route. Keep the original Goal/Todo/Turn, follow the remaining
writeback/spend steps and yield for freshly guarded Host continuation; an unfinished
Todo stays open. Prior-feedback readback, bookkeeping and deterministic rechecks
without new information are context, not progress: advance the task first.
Unchanged polls alone need no checkpoint. This is Agent guidance, not automatic
tool-text classification, a Stride trigger or proof of adoption/benefit.

An open Todo with controller-declared completion validation can use this
semantic checkpoint for `outcome_progress` with a fresh, open Vision and an
evidence-linked `continue` or `no_change` path. The shared settlement owner
qualifies the admitted writeback and its exact receipted spend through the same
rule. This closes only the original Turn: the Todo remains open and its final
completion validator remains pending. Primary-outcome, closed-Vision and
terminal declarations retain that validator gate.

For explicitly continuing/optimization objectives, candidate usability alone is not completion:
before stop/no_followup, weigh acceptance gaps, plausible headroom and feasible next work's
full marginal cost against accepted stops in an evidence-linked path_delta.
Continue/replan useful authorized work; preserve Stop, budget/permission limits
and genuine waits. Neither submission nor unused budget alone establishes completion
or requires invented work, pivots or successors.

普通 CLI Todo 的默认 in-flight 结算也提供 Vision 编写结构。无新决策证据的普通
推进选 `command_template`；本次准入工作产生或取得新证据、改变路线或完成 Todo，
选 `semantic_closeout_command_template`，以 fresh Vision/path_delta 关联评估产物、
输入版本和实际决策，保留路线也可用 `continue` / `no_change`。沿用原 Goal、Todo、
Turn，按原计划继续写回和扣额，再由宿主以新 guard 接续；未完成 Todo 保持 open，
不另建 plan、认领、扣额或准入。旧反馈读回、记账、无新信息的确定性重验只是上下文，
应先用于推进任务；未变化轮询不要求新 checkpoint。它是 Agent 指导，不自动分类
工具文本、不触发 Stride，也不证明模型采用或收益。

持续优化目标不能仅因候选可用就完成：停止前在 path_delta 中用证据对照剩余验收、
改进空间、可行后续工作的完整边际成本和原停止条件；继续或重规划有用且获授权的工作，
保留 Stop、预算/权限限制与真实等待。提交或剩余额度均不证明完成，也不要求制造工作、
换路或后继 Todo。

声明完成验证器的开放 Todo，可以用 fresh、open 的 Vision 和有证据关联的
`continue` / `no_change` 路径记录 `outcome_progress`；准入写回与精确回执的扣额
复用同一 TS 资格规则。它只结算原 Turn，不完成 Todo，也不满足最终完成验证器。
primary outcome、已闭合 Vision 与终态声明仍须通过原完成验证门。

One explicit exception exists for in-flight delivery. When quota admits an
open advancement Todo for normal delivery, its settlement guidance may add the
boundary below. After a resulting `delivery_outcome=outcome_progress`, the next
heartbeat separately prefers that same Todo while its typed facts stay valid:

```bash
loopx refresh-state \
  --goal-id <goal-id> \
  --agent-id <agent-id> \
  --todo-id <selected-open-todo-id> \
  --delivery-outcome outcome_progress \
  --delivery-boundary in_flight_continuation \
  ...
```

This boundary is valid only for the selected agent-bound or unclaimed open
advancement Todo while it is still in flight. It permits a bound within-Todo
step (`--next-action`, at most 1200 characters after trimming), but rejects Todo
completion, a durable shared Next Action update, autonomous replan writeback,
and any outcome other than `outcome_progress`. Its checkpoint has `decision=not_required`,
`required=false`, and a typed
`in_flight_continuation` trigger carrying the Todo id. The next quota decision
can therefore preserve causal ownership without manufacturing another vision
decision merely because the scheduler woke up. Agents must start from
`interaction_contract.cli_channel.next_cli_actions[0]` and preserve its
projected boundary and identity flags; reconstructing a generic
`semantic_closeout` command discards that continuity contract.

If this admitted work obtains new decision evidence, actually replans or completes the Todo, explicitly choose
`semantic_closeout` and provide its required vision checkpoint. Do not simply
remove the replan ACK to make a real replan pass as in-flight work. Conversely,
ordinary within-Todo progress must not add `--autonomous-replan-recorded`.
Keep detailed experiment evidence in referenced artifacts; the bounded next
step is a continuation instruction, not the experiment report.

Omitting `--delivery-boundary` remains strict `semantic_closeout`. Todo
completion, `outcome_gap`, `primary_goal_outcome`, durable route changes,
replan, and terminal/no-follow-up decisions must use that boundary. This is a
vision/Todo domain transition, not a lighter Effect Program or settlement:
validation, durable writeback, receipts, and quota accounting still run on
every heartbeat.

Valid checkpoint decisions are:

- `patched`: the refresh wrote a bounded `agent_vision` packet for the same
  `agent_id`;
- `unchanged_with_reason`: an already persisted current per-agent vision still
  applies, with a compact public-safe reason. A reason cannot create the first
  vision baseline; without one, the checkpoint remains `missing_required` and
  requires `write_vision_patch`. TypeScript binds the decision to that vision's
  exact `generated_at` revision through `continuity_basis`;
- `missing_required`: the turn was material but did not make a per-agent vision
  decision; and
- `not_required`: no material closeout trigger was present, including a valid
  typed in-flight continuation.

A material closeout should carry its own vision patch or evidence-backed unchanged
reason. If omitted, `refresh-state` still records the outcome and returns the
checkpoint repair action. Follow that action in the same turn with the original
settlement identity: first read `checkpoint-context`, then echo its
`read_context_id` as `--checkpoint-read-context` with a newly judged vision
decision, removing already executed state mutations. The supplement
must satisfy the checkpoint before terminal closeout; it neither re-authors the
outcome nor spends a second time. Never invent an unchanged reason to clear a gap.
Typed in-flight continuations keep their existing exemption.

### Read basis for checkpoint-only recovery

Missing-checkpoint supplementation now requires an explicit read receipt. This is
a default admission change for both legacy and newly committed Turn writebacks;
normal first writebacks and non-Turn vision authoring retain their existing rules.
From the original working directory and with the original registry/runtime/project/
state-file options, read the basis for the exact settlement:

```sh
loopx checkpoint-context --goal-id example --agent-id agent-a \
  --todo-id todo_page --turn-instance-id turn-1 --format json
```

Use `--replan-obligation-id` instead of `--todo-id` for an obligation-bound Turn.
Declared Todo dependencies are included; repeat `--dependency-todo-id` for any
additional upstream Todo results actually used in the judgment. Inspect the
returned `basis`, judge the direction again, and add
`--checkpoint-read-context <read_context_id>` to the checkpoint-only refresh.
The agent echoes this opaque receipt; LoopX retains the version manifest.

MCP hosts use the same protocol through `review_task_vision`: call with only
`todo_id` and `agent_id` to read, then submit the returned `read_context_id`
with one newly judged `agent_vision` or `vision_unchanged_reason`. Reading never
automatically submits a decision. Missing receipts fail closed; stale receipts
require another read and judgment, while lost replies use the exact original
receipt and decision. The Python `checkpoint_context_io` adapter gathers and
locks local sources. TypeScript derives canonical Todos and the complete owner
acceptance document from one authority head; `checkpoint_read_context` compares
the basis and `checkpoint_commit` owns the final append.

The basis covers the selected Todo, its dependency closure and recorded results,
shared Goal prose and User Todos, the owner acceptance document/revision when
configured, the current agent vision, and the local source binding. A replan
obligation covers the full Todo frontier. Archived dependencies remain inputs.
A current failed verification contributes only the failed criterion IDs bound
by the owner to applicable, ready work in that scope. A Todo-specific receipt
cannot implicate a sibling sharing a criterion. Failed checks appearing or
clearing require fresh judgment. Unbound, held or stale verification never
assigns responsibility or authorizes acceptance, retry or spend.

Read and writeback select the same Agent and Goal lifetime in timestamp order
(with index order breaking ties). Use `--vision-unchanged-reason` only when
the evidence still supports that route. Keep its revision and evidence intact.
The decision basis excludes the original writer's per-field limits on successful
v0 Vision budgets. It retains usage and all rejected or unknown diagnostics.
A pending receipt that included those limits may require one fresh read.
Successful JSON `refresh-state` replies use the same budget projection for v0
Vision. The stored record retains the full budget. Dry runs, rejected writes
and unfamiliar versions keep their diagnostics. A display failure falls back
to the full reply and never calls for another write.

Large local bases use digest-checked private files across the Python/TypeScript
runtime boundary, including the response; the CLI still returns the complete
basis. Other effects retain the shared [8 MiB RPC guard](../canonical-snapshot-pagination.md#shared-rpc-byte-budget). File size is
bounded and an unverifiable response after a possible commit is ambiguous,
so the caller reads the exact receipt before retrying any mutation. Neither
transport nor a future paged presentation may silently omit a basis component.
Todo display positions, source headings, and the Goal's global `updated_at` are
excluded; an unrelated Agent Todo or run-history append does not invalidate an
otherwise unchanged Todo-bound basis. Shared prose is deliberately conservative:
editing it requires another judgment even if the edit was only editorial.

The File/SQLite path retains the Goal index and local source protection, then
enters the real provider's writer fence: File uses the same mutation lock as
`commitAuthority`; SQLite uses one connection's `BEGIN IMMEDIATE`. Final head
read, version comparison and checkpoint append complete before release. SQLite
performs this short section synchronously, with no `await` while holding the
transaction. Model reasoning and projection sync remain outside it. The provider
revision is returned for diagnostics, but only relevant component changes or a
different store identity invalidate the basis. Old v0 receipts require a new read.

The ordinary local Todo command wrapper already takes the maintenance lock
before committing. The provider fence additionally covers transactions through
the exported provider boundary that do not take that outer lock; these are
distinct concurrency tests. Provider failures stay closed. This adds no
PostgreSQL or cross-Goal transaction support and does not move checkpoint
authority into the Todo provider. SQLite cannot roll back the external run files.

Index lock order is kernel then mutation marker for Python writers; existing
quota adapters retain their kernel lock around the native marker owner. Native
writers never wait for the kernel lock. Source writers retain marker then kernel,
in maintenance/Todo/state order. History append/repair, refresh, feedback,
operator-gate, project-map and runtime projection use this shared index boundary;
feedback takes the index before state. The checkpoint effect claims the caller's
index/source markers and owns their release through the durable append. Caller
exit or timeout does not release an in-flight effect's claims. Runtime death
allows the existing conservative PID/token reclaim; a live stalled owner times
out contenders rather than losing its lock. No model or Agent holds a store lock.

Receipts are bound to the exact Goal/Agent/Todo or obligation/Turn. A new read for
that Turn replaces its previous receipt, so its confirmation operations must be
serial; other work may remain parallel. A missing, replaced, or stale receipt
rejects the supplement without appending delivery or spending quota. Rerun
`checkpoint-context`, reread, and rejudge. Never attach a new receipt to an old
judgment. The committed decision includes the receipt identity in its replay
digest: an exact retry returns the original result even if state changed after
commit. Acquiring a receipt for an already satisfied checkpoint is rejected.
Replay also verifies the committed artifact references. A malformed/torn index,
conflicting checkpoint rows, or inconsistent artifacts returns an explicit
unknown/error; prepared JSON/Markdown alone never authorizes a blind append.

Versions are content revisions of the declared decision inputs, including native
revision fields where present. They cannot detect an unobserved change-and-revert
in legacy Markdown, raw writes bypassing the writer locks, or changed bytes behind
an unversioned external link. Upstream deliveries must be represented by their
recorded Todo results/references. The receipt verifies the declared basis, not
whether the model actually understood or used it. It grants no new permissions,
task-completion authority, or evidence of acceptance. Older binaries do not enforce
this admission rule; rolling back loses its freshness protection.

`missing_required` is not a chat reminder. Status keeps it in compact run
history, quota filters it by current `agent_id`, and goal-frontier projection
turns it into `acceptance_gaps[]`. If the current agent has no runnable
advancement frontier, that gap can trigger `autonomous_replan_required`.
For the same `agent_id`, a newer satisfied checkpoint with `patched` or
`unchanged_with_reason` supersedes older
`missing_required` checkpoints; `not_required` does not.

The ordinary Todo-bound CLI settlement plan carries `vision_authoring` in its
existing durable-writeback step, including in-flight plans. It reuses the same
TypeScript example and field limits as MCP and replan; it is authoring guidance,
not a requirement to patch vision on every in-flight step. Replace example claims
and references with observed facts and pass the packet via `--agent-vision-json`.
`checkpoint-context` is recovery **after** the original committed Turn writeback,
not a first-write preparation command. MCP removes the manual CLI settlement plan
and retains its own authoring projection. The default quota CLI also retains
autonomous replan's authoring schema. When an identical schema is already present
in its durable-writeback step, the replan contract uses a same-response
`vision_authoring_ref`; it never requires a diagnostic detail read for this input.
Different schemas remain separate, and progress-only replan does not acquire a
Vision requirement. TurnEnvelope preserves the ordinary plan's guidance.

`checkpoint_context_not_missing` is an inapplicable recovery, not a request to
repeat that read. Its `reread_required` is false. Preserve the committed writeback
and quota receipt; inspect later authorized work through the normal guard with
a fresh Turn identity. A stale, missing or replaced read receipt still requires
the original scoped reread. Neither rejection grants execution or completion.

Shared `todo plan` and guided-start authoring steps also provide a routed exact
readback command for each authored or reused Todo id. Inventory text is a bounded
excerpt. Verify `todo_detail_projection.source_complete=true`, compare `.todo.text`
with the intended requirements and check current status/claim before handoff;
missing, ambiguous or changed work requires reinspection. Readback does not replace
quota admission or lease authority. Lists remain compact and exact bodies lossless.

These default guidance changes preserve validation, admission, original-Turn
recovery and receipt authority. A larger self-contained packet can avoid discovery
calls, but lower model cost or better outcomes still require live measurement.

普通 Todo 结算包在写回步骤直接携带既有的 vision 示例和字段限制；示例须替换为实际
事实与证据，不要求每个 in-flight 步骤都修改 vision。`checkpoint-context` 仅用于原
Turn 写回后的恢复。规划与接续指引提供逐条精确读回命令，用完整 `.todo.text` 核对
需求和当前状态，不能拿列表摘要判断正文丢失。读取不授予执行权限；准入、租约、
恢复和单次记账规则保持不变。包体增量与模型效率、效果收益须分别测量。

`checkpoint_context_not_missing` 表示这条恢复路径不适用，`reread_required=false`，
不应重复同一读取。保留已提交写回与记账回执；后续获授权的工作通过正常 guard 和新
Turn 身份检查。陈旧、缺失或被替换的读取回执仍须按原范围重读。拒绝不授予执行或
完成权限。

A satisfied checkpoint is protocol-complete, but a material closeout also has
to qualify its relationship to the final outcome. A patched checkpoint must
name the active `acceptance_summary`, attach public-safe
`goal_path_delta_v0.evidence_refs`, and record one of these decisions:

- `continue` or `no_change` when the new evidence supports the final-outcome
  path and the delivery did not report `outcome_gap`; or
- `replan` when the evidence contradicts or leaves the path open. The typed
  path outcome is itself the vision decision; it does not rely on a legacy
  autonomous-replan ACK flag.

An `unchanged_with_reason` checkpoint may reuse that evidence-linked path only
when its typed `continuity_basis` matches the exact current vision revision and
the persisted path already carries the acceptance claim, evidence refs, and a
legal path outcome. A missing or mismatched basis, an evidence-free prior path,
or a newly missing checkpoint opens a new outcome gap. This closes the accepted
revision without suppressing a later material vision/checkpoint change.

An older path delta, an unchanged-with-reason decision, or an unrelated
runnable todo does not qualify the material closeout. Quota projects
`vision_outcome_checkpoint_required` ahead of ordinary runnable work until a
fresh evidence-linked continuation or replan is recorded. The same rule
applies when a same-agent advancement todo was completed after the latest
qualifying checkpoint. Todo completion is therefore the checkpoint timing
signal, not proof that the final acceptance contract is done; the evidence
decides whether to continue, replan/supersede, or close.

Checkpoint packets, context-delivery receipts, manual evidence reads, and
historical autonomous-replan ACKs are protocol records, not semantic completion
proof. A future monitor schedule is also not completion proof; it only says
when to poll. If evidence, successor state, blocker state, or a superseding
vision packet still shows the vision is unmet, the acceptance gap remains
authoritative and quota must continue to project replan work. The write-time
gate derives that same obligation from the goal-frontier reducer, so a
maintenance classification or an ACK for an earlier periodic duty cannot bypass
a newly rotated vision duty.

### Semantic History Continuity

`run_history.goals[].latest_runs` is a strictly bounded recency drill-down. It
must not grow beyond its requested display limit to preserve older control
records. Long-lived goal semantics instead use `goal_semantic_history_v0`, a
per-agent read model whose size grows with participating agents rather than
heartbeat count.

Each agent lane independently selects the latest active vision (or explicit
retirement), latest checkpoint, latest outcome-relevant checkpoint, latest
autonomous-replan ACK, and latest material milestone. The goal also retains the
latest compact human reward as the owner-correction slot. Repeated quota spend,
monitor polling, promotion readiness, and ordinary refresh rows do not consume
these semantic slots.

The outcome-checkpoint slot retains its same-run qualification vision. A newer
plain refresh may become the latest general checkpoint, but it cannot hide the
older material checkpoint or borrow a later path delta. Likewise, another
agent's qualified checkpoint cannot satisfy the selected lane. Goal-frontier
readers prefer this semantic context and fall back to `latest_runs` only for
older status payloads that do not carry the new read model.

Agent-scoped status keeps only the selected agent's semantic lane plus the
compact owner-correction slot on the hot path. Whole-goal, all-agent history
remains available through unscoped status/history diagnostics. This keeps
final-outcome continuity authoritative without turning a long heartbeat thread
into an ever-growing CLI payload.

## Vision Continuation Audit

Every selected todo is a bounded step toward the active per-agent vision, not a
replacement for that vision. Before an agent records `todo complete`, a
no-follow-up rationale, `--vision-unchanged-reason`, or an autonomous replan
ACK, it must audit the current evidence against the active
`acceptance_summary`:

1. Derive the explicit requirements from the active vision, current todo,
   user correction, and protected scope.
2. Name the authoritative evidence for each requirement: changed files,
   public-safe evidence records, public web research findings, evaluation
   outputs, successor state, blocker state, or a superseding vision packet.
3. Treat weak, indirect, stale, or protocol-only evidence as incomplete.
4. Before external research, inspect the selected goal's registry-declared
   `topic_authority` and `project_materials`, preferring the host-projected
   replan coverage ledger, `agent_material_frontier`, and projected required
   reads. Use role, freshness, revision,
   boundary, gate status, and conflict rule to select permitted references.
   Registration guides discovery; it neither grants access nor proves acceptance.
5. If projected evidence and permitted registry references remain weak, and the
   acceptance question depends on public facts, run bounded public web research
   from primary or authoritative sources and write back the confirmed/refuted
   finding.
6. If any requirement remains unproven, keep the vision active by creating a
   successor todo or writing a compact `--vision-replan-trigger`.

Quota/status expose this as `vision_continuation_audit_v0` in the CLI payload
and `interaction_contract`. This mirrors the `/goal` continuation rule: goal
state persists across turns until evidence proves the requested end state. It
prevents a role from declaring success merely because it consumed the currently
selected todo, recorded a checkpoint, or observed that another lane is quiet.

A typed progress observation with `result_class=no_followup` is coverage
evidence, not Todo lifecycle settlement. A writeback may use its
`coverage_backed_no_followup` outcome only when the same packet closes the
agent vision with `state=no_followup` and records `path_delta.outcome=stop`.
If a completed advancement Todo still lacks a successor, the agent must first
settle that Todo through `loopx todo complete --no-follow-up` (or add/link a
successor). A semantic ACK cannot replace this durable continuation, and the
repair path must not invent a human gate without a real external authority.

The audit also exposes a compact deterministic `vision_gap_judge_v0`
instruction packet for the agent. It borrows the strict done-judge stance used
by autonomous goal loops without calling an LLM: the agent is told to compare
the active vision `acceptance_summary` with the host-projected coverage ledger,
then permitted registry-declared material references. `replan_context` supplies
scoped readable evidence and exact history read actions; no separate evidence
command or mandatory model read ritual remains.
Bounded public web research is the next
fallback when those sources are missing or stale and the gap depends on public
facts. `done=true` is only valid
when the response or state clearly provides one of these outcomes:

- explicit completion with authoritative evidence;
- final deliverable or evaluation output satisfying the acceptance summary;
- a projected blocker/user gate that makes the goal unachievable without input;
- a superseding vision or no-follow-up rationale that explicitly closes the
  frontier.

Otherwise the judge remains `continue` and quota should keep projecting either
the runnable successor or the replan trigger. This is intentionally stricter
than todo lifecycle status: a completed todo is only evidence input, not the
judge result.

## State Machine

```mermaid
stateDiagram-v2
  [*] --> Unset
  Unset --> DraftVision: goal configured or preset seeded
  DraftVision --> ActiveVision: CLI budget + acceptance validated
  ActiveVision --> VisionDriftDetected: frontier exhausted or objective shifted
  ActiveVision --> DreamProposal: advisory dreaming proposes a bounded patch
  VisionDriftDetected --> ReplanRequired: trigger accepted
  DreamProposal --> ReplanRequired: proposal needs delivery routing
  ReplanRequired --> ReplanDrafted: bounded plan + todo delta prepared
  ReplanDrafted --> VisionPatchProposed: patch updates vision and route
  VisionPatchProposed --> ActiveVision: budget + write correctness validated
  ActiveVision --> Superseded: goal route replaced
  ActiveVision --> Retired: acceptance done or no-follow-up recorded
```

| State | Meaning | Required Exit Evidence |
| --- | --- | --- |
| `Unset` | No per-agent vision packet exists. | Goal configuration or preset seed. |
| `DraftVision` | A bounded packet is being prepared. | CLI budget validation and acceptance text. |
| `ActiveVision` | Agents may use the packet for lane-local work. | Progress, evidence, replan trigger, or retirement. |
| `VisionDriftDetected` | Current vision no longer explains the frontier. | Concrete trigger, not vague "needs planning". |
| `DreamProposal` | Advisory planning suggests a patch. | Explicit proposal id and public-safe summary. |
| `ReplanRequired` | The next bounded work is replan, not quiet wait. | Replan obligation in goal-route/frontier projection. |
| `ReplanDrafted` | A concrete route/todo/acceptance delta exists. | Bounded patch packet. |
| `VisionPatchProposed` | The patch is ready to apply. | Budget check and local-state write correctness. |
| `Superseded` | Another route replaces this packet. | `superseded_by` or successor id. |
| `Retired` | The route is complete or intentionally closed. | Acceptance evidence or no-follow-up evidence. |

The canonical stored close states are `vision_closed`, `retired`,
`retired_or_superseded`, `superseded`, and `no_followup`. A state such as
`completed_current_slice` intentionally remains open because completing one
slice is not evidence that the per-agent vision acceptance is satisfied.

These close states do not all have the same succession meaning.
`vision_closed` means the current bounded stage passed its acceptance; while
the registry goal remains `active` (including `active-*` variants), quota must
project `vision_successor_required` and run a bounded replan before ordinary
advancement or monitor quiet. The agent must write the next bounded vision, or
choose the explicit terminal lane semantics `retired`, `superseded`, or
`no_followup`. A completed/archived registry goal does not need a successor
vision. This keeps stage completion from silently terminating a long-horizon
goal.

### Current acceptance scope and stopping

When the existing Goal acceptance contract is enabled, a Todo's successful
completion and `no_followup` do not supply the separate Goal verification
receipt. Derived Goal terminal closure requires the acceptance owner's current
`accepted` projection as well as the original complete, empty frontier and
canonical closure intent. The projection validates the contract, owner revision,
work digest and actual validator results. Present malformed canonical acceptance
state fails the typed read; it cannot become the legacy absent-contract path.

`selected_work` acceptance covers exactly its configured work. Other requested
stages remain independently executable, and an accepted local scope cannot hide
their outstanding requirements. Only an authorized owner configuration can
revise the contract's scope; a stage summary, changed title or failed experiment
does not do so. A bounded research criterion may accept a finite result and its
explicit unproved claims. If the original criterion requires a proof, that same
finite evidence leaves the requirement unproven; Core adds no universal proof
judge or automatic weakening of the criterion.

Once an enabled contract has concrete work or a currently accepted verification, no
selected or independently executable work, no due
Monitor and no new admitted obligation, quota does not turn its generic fallback
recommendation into another model delivery. Preserve the current result and
contract for `loopx goal-acceptance inspect`, then verify or repair that existing
requirement. This pause does not declare the whole Goal achieved. Original
receipt recovery, actual independent work and inbox delivery retain their
existing admission paths.

A new `all_advancement` contract with no work keeps the ordinary initial-planning
route, including after a failed preflight verification of a not-yet-built artifact.
Such a failure is not evidence that planning already occurred. Declaring requirements before planning
must not disable that first step; creating a plan or Todo still grants no
missing acceptance association.

空 Goal 的验收预检查失败不构成“已经执行过工作”的依据，仍允许首次规划；已有具体
工作或当前验收通过后的暂停规则不变。新建 Todo 不自动获得缺失的验收关联。

启用原有 Goal acceptance 合同后，Todo 的局部通过与 `no_followup` 不替代独立的
Goal 验证回执。终态还要求原完整 frontier 已闭合；`selected_work` 的通过只说明
所选工作通过，不能遮蔽其他已请求阶段。只有真实 owner 合同修订可以变更要求。
有限研究结果可以按原有限范围标准合理停止并保留未证明结论；原要求为证明时，
相同有限证据不能被改称证明。没有可执行工作和新义务时，保持结果与合同供原入口
核对，不因空的普通建议再启动模型，也不把暂停宣称为整个 Goal 达成。

### Exact blocked-successor wait

An open agent vision can wait when every causal Todo binding of its ordinary
acceptance gap has a related current-agent or unclaimed advancement successor
whose supported `resume_when` condition is projected as `resume_ready=false`,
or an exact current-agent blocker with a reason. One route's wait cannot cover
another uncovered binding. When there is no other selectable advancement, quota/status expose
`goal_vision_wait_state_v0` with the waiting todo id, `resume_when`, compact
`resume_condition`, and `automatic_resume=true`. The ordinary
`vision_acceptance_gap` is deferred while that read model is active, so the
agent can remain quiet instead of inventing duplicate successor work.

For a single exact successor without a bound heartbeat Turn, the scheduler can
keep inexpensive source rechecks alive beyond the unchanged-poll limit when
the resume owner supplies positive pending evidence. Alongside the existing
clock-backed `resume_at` case, `todo_done` requires an identified, unarchived
source of the supported task class that is still open or deferred.
`monitor_changed` requires the exact open Monitor, the successor's matching
generation baseline, and a current generation that has not advanced. The
Monitor source must also carry a valid next-due time, the runtime clock
observation, and explicit expiry evidence: either no expiry or an expiry later
than both the observation and the next due time. These source facts are
projected before compaction, including explicit null values that distinguish
known absence of expiry or archival from missing evidence.

This quiet path grants no delivery or spend. Missing sources, incomplete proof,
an unscheduled or expired Monitor, and an existing Turn or settlement binding
retain their original supervision. Supplying a new Turn id to a quota command
is a bound operation, not an unbound scheduler recheck. Monitor-only waits keep
their existing schedule-based cadence caps; when a Monitor becomes due, fresh
quota admission must select its work before quiet waiting. A material poll then
advances the original generation fence so the successor can resume. Goal stop,
user gates and independently runnable advancement retain their existing
priority.

For multiple automatic successors, the existing TypeScript wait owner checks
every canonical witness before display compaction and exposes
`pending_resume_count`. Only a complete match to `waiting_todo_count` can extend
the positively qualified quiet path beyond one successor. The displayed ids
remain bounded; they are not used to count or certify unseen sources. A
clock-only frontier selects its earliest pending deadline for rechecks; a
pending dependency retains periodic source rechecks. Missing or unsupported
source proof, a foreign actor, pending action selection and an existing
settlement binding retain supervision. An optional `user_action` notice does
not turn this proven automatic wait into a user gate; actual gates retain
their existing behavior. An unbound heartbeat is not told to execute
`monitor-poll`, whose Todo-binding checks remain unchanged. Replaying that
heartbeat preserves its original receipt without creating work or a debit.

This is a read model, not a stored vision or todo lifecycle state. When the
condition becomes ready, normal open-todo or deferred-successor routing resumes
automatically and the active vision remains available for acceptance auditing.
It cannot suppress `vision_checkpoint_missing`, `vision_successor_required`, a
resume condition that lacks exact projected evidence, or the dedicated repair
for an advancement todo incorrectly gated by a standing continuous monitor.

The normal `refresh-state --vision-todo-delta <action>:<todo_id>` and Turn vision
write paths supply the causal bindings. Todo create/update/complete/supersede
and resume evaluation supply their current facts. A planned `create/reopen`
entry is a binding to inspect, not proof that its Todo exists. An agent changes
the active bindings through the existing vision writeback contract when the
plan changes; finishing a Todo alone does not prove its acceptance is closed.
Explicit successor lineage can connect a completed or archived predecessor to
a real waiting successor. Sharing a prerequisite does not make two sibling
Todos interchangeable, and a terminal vision keeps its existing lifecycle rules.

Wait witnesses are derived from canonical Todo rows and evaluated conditions
before display compaction. `agent_todos.vision_wait_states` carries only those
positive, agent-scoped results, bound to `causal_todo_ids`; each source read
rebuilds them for the latest vision. It is not a stored or separately authored
state. Quota and semantic writeback use the same coverage reducer. Display
limits remain unchanged: extra unrelated Todos and reordering cannot change
the wait decision. If a legacy/incomplete source cannot prove coverage, the
existing acceptance gap stays open; missing display rows do not prove that
canonical work is absent or that all alternatives are exhausted.

This tightens the previous any-related-wait behavior. With bindings to A and B,
A waiting and B unmaterialized requires replan when execution gates permit it;
a runnable B continues, and related valid waits for both preserve defer. The
rule uses existing acceptance/lineage facts regardless of the optional advisory
`fallback_declarations`. It neither discovers alternatives nor invents AND/OR
relationships, and it grants no additional authority. Ownership, exclusions,
capabilities, user gates, and quota remain independent execution constraints.

For optional fallback advice, live quota takes one complete canonical Todo source
snapshot. Uninitialized authority refuses the read rather than using Markdown.
Only the declared targets/successors and one layer of direct resume dependencies
are transported to the typed projection (at most 16 records, including archived
prerequisites). Deeper chains do not expand the selection or add reads. No
declarations means no additional source read. This does not promise an atomic
snapshot across the entire quota/status packet.
Existing typed resume, ownership, and lifecycle rules decide availability.
An unavailable, ambiguous, or malformed source read produces
`vision_fallback_lookup_uncertain`; compact display evidence cannot override a
failed authority read. Only absence from a complete source proves not-found.
Pending `todo_done:<continuous_monitor>` keeps an unresolved fallback; a valid
`monitor_changed` generation condition may establish a wait. `fallback_gaps`
remains advisory and adds no replan obligation.

Disposition is per declaration, not per candidate: a runnable, validly waiting,
or bounded create/reopen alternative resolves its own declaration regardless of
the other candidate's order, absence or uncertainty. It cannot clear a different
declaration. Unavailable source/provider evidence stays uncertain; it is not proof of a
valid wait. Waiting uses the shared positive target/generation/repository proof;
an unbound PR reference, archived fallback itself, or contradictory done flag
cannot suppress the advisory. Archived completed prerequisites remain valid
evidence. No fallback declaration is required to discover canonical work, and
none grants execution, user-decision or settlement authority.

Canonical read rows mark both completed and deferred items as checkbox-closed.
A `deferred` status with positive resume evidence can still establish a valid
wait; that presentation bit is not completion. An `open` row with a contradictory
done flag and a deferred row without a valid condition remain unresolved.

可选 fallback 提示从一次完整来源快照读取，最多输送 16 个直接相关记录，保留归档
依赖；无声明不额外读取。按整条声明判断：一个可执行或有合法等待证据的候选即可
消除该声明的提示，但不能替其他声明清账。候选顺序、另一个候选缺失或不确定不再
误伤有效去向。等待复用 TS 的目标、generation 和仓库绑定正向证明；这仍是 advisory，
不要求 Agent 为发现 canonical 工作额外维护声明，也不授予执行、审批或结算权限。
未初始化的 authority 拒绝读取，不退回 Markdown。canonical 读模型将完成与暂缓项都
标记为 checkbox-closed；`deferred` 配合正向恢复证据仍可建立合法等待，展示位不代表
任务完成。`open` 与 done 标志矛盾、或暂缓但没有合法条件时，仍保留未解决提示。

等待资格现在逐项检查已有 acceptance 的 Todo 关联，并在展示裁剪前从完整来源计算。
A 的等待不能遮住尚未落实的 B；有可执行工作则继续，相关工作都具有合法等待证据才暂缓。
无需另外维护 fallback 声明；无关 Todo 的数量和顺序不应改变决策。

## Replan Triggers

A replan trigger is goal-level and should be evaluated before lane-local quiet
or agent-scope wait decisions:

- normalized progress shows no remaining advancement frontier;
- monitor-only lanes have no material transition and acceptance remains open;
- a cleared handoff has no successor or no-follow-up rationale;
- the current agent lane owns at least 15 open advancement Todos;
- a periodic autonomous replan obligation is due;
- the user objective or acceptance contract changed;
- an approved dreaming proposal requires a delivery route.

The replan decision must not be disturbed by monitor quiet skip, scoped gate
waiting, or a single agent having no runnable todo. Those may explain local
lane state, but they cannot erase a required goal-level replan.

Periodic review now shares the long-chain evidence-linked vision path: current
validation may justify `continue`, `no_change`, or `replan` without inventing a
successor, surface, or hypothesis. The projected command requests the existing
vision packet; missing acceptance/evidence, explicit outcome restrictions, and
acceptance-recovery holds still fail closed. This changes periodic-review
qualification, not cadence, Todo completion, or execution authority.

周期复查与长链复查共用证据关联的 Vision 路径：验证支持原路线时，可以保留路线，
不必虚构 successor、surface 或 hypothesis。缺少接受标准或证据、显式结果限制及
接受标准恢复约束仍由原规则拒绝；复查周期、Todo 完成及执行权限保持原有语义。

Long-chain scope corrections (#4667, #5001): Agent-scoped counts exclude shared
unclaimed candidates and continuous monitors. Shared candidates remain selectable,
but a new long-chain duty requires at least 15 claimed advancement Todos. The former
20-claimed-open threshold no longer triggers an Agent lane. Unscoped Goal
observations retain the selectable-pool thresholds; monitor due selection and
no-change replan rules are unchanged. The typed frontier owner supplies
`obligation_identity_revision` from the owned material identity, keeping an open obligation stable across
peer/shared-pool churn; `frontier_revision` retains the full selectable-source
checkpoint for diagnostics and historical ACK matching. Owned material changes
still rearm. Timestamp/evidence bookkeeping does not. Existing accepted ACKs
remain readable, including predecessor recovery for historical open-count
obligations; an outstanding pre-upgrade Turn should refresh its guard.

The owned identity excludes display `title` and `priority` from the existing
serialized work basis. Canonical Todo `text` remains part of the requirement:
the existing priority owner removes only its exact legacy priority prefix before
comparison. A finite-sample requirement changed to a universal-proof requirement
therefore opens a new long-chain review, including when acceptance is disabled
or its selected-work scope does not cover that Todo. Display edits still change
the full frontier freshness revision. A new owned task, target or dependency
also changes the review basis; no prose-equivalence judgment is performed.
Actual negative experiments remain material history even when their score does
not improve. For an unconfirmed acceptance association, its
hold checkpoint binds the Todo, contract revision/digest and hold state. A
formal accepted ACK for that exact checkpoint survives later display/note
timestamps and event IDs. A different owner revision, Todo or hold checkpoint
does not match it. Other newly observed vision/evidence gaps still require
their original strict timestamp coverage; legacy ACKs without an exact
obligation identity retain that freshness requirement.

Before the stable hold codec, the checkpoint also included the Todo timestamp.
The current owner can reconstruct that exact old checkpoint from the same
canonical source and retain a matching admitted Turn's original obligation and
receipt identity, rebuilding the original context and delivery references for
that same id. Provider-first Todo reentry retains the same canonical acceptance
projection while filtering public Todo lists. For a recorded old ACK followed
by display edits, its retained
`todo_source` must resolve to the exact store, provider revision and cursor. One
bounded historical source read must prove the old checkpoint and the same current
Todo, contract digest/revision and hold state before the existing typed ACK
comparison can reuse it. Missing, unreadable or foreign sources and new owner
revisions provide no compatibility approval. This read-time projection does not
rewrite durable ACKs, receipts, outcome records or quota debits.

长链触发范围修正：Agent lane 只在自己已认领的开放推进任务达到 15 项时触发；
持续监控和共享未认领任务不计入该阈值，移除原 20 项已认领开放任务的触发分支。
共享任务仍可选取；无 Agent 的 Goal 总览保留原可选池口径，监控到期和无变化重规划
规则不变。历史开放任务计数 checkpoint 的读取与前置义务恢复保持兼容。
义务身份使用 typed owner 给出的 owned 实质 revision，同伴修改共享池不会让正在
处理的义务换 ID；自己任务的实质修改仍重新触发。证据补充或更新时间不重新触发。
`title` 和 `priority` 属于显示信息；Todo 正文仍是要求身份的一部分，只由既有
priority owner 移除准确匹配的优先级格式前缀。有限样本改成全整数证明会产生新的
长链复查义务，未启用验收契约或契约未覆盖该 Todo 时亦然，不以自然语言猜测等价。
已有验收 hold 则继续绑定原 Todo、owner 契约 digest/revision 和 hold 状态。

旧 hold checkpoint 含 Todo 时间戳。原准入 Turn 只在同一规范来源能重建完整旧身份时
保留原 obligation 和 receipt。已写入的旧 ACK 若经历后续显示编辑，须用原记录的
`todo_source` 精确核验 store、provider revision 和 cursor，并在一次有界历史读取中
证明旧 checkpoint 与当前 owner 契约身份相同。来源缺失、不可读、异源或 owner 修改
契约均不能借此继承 ACK；投影不改写原持久 ACK、receipt、结果或配额扣账。

A Turn admitted for a mixed Vision and incoming delegation review retains the
original delegation revision and any represented outcome checkpoint in its
receipt. If returning the delegation result changes the frontier before
writeback, the original Turn can recover those checkpoints and its original
stop condition. It still needs a qualifying review outcome. A newly arrived
delegation or a newer revision remains eligible for its own replan.

Vision 与待承接委派共同触发重规划时，准入收据保留原委派 revision 和已覆盖的结果
checkpoint。若回传委派结果先改变了 frontier，同一个 Turn 可按收据恢复原
checkpoint 和停止条件，并继续提交符合要求的重规划结果。新委派或更新的 revision
仍可独立触发下一次重规划。

The Agent-lane claimed advancement total comes from the evaluated full-source
frontier index, before bounded claimant/status display. Adding peer Todos or
reordering the display cannot turn 15 owned commitments into a smaller chain.
Historical indexes without the evaluated count retain observed lower bounds;
incomplete identities cannot supply a complete count. This read fact changes
neither the threshold nor checkpoint/ACK identity, claim/exclusion selection,
lease, acceptance, or settlement authority. It does not make hidden work executable.

Agent lane 的已认领推进总数来自展示裁剪前、已评估的完整 frontier 索引。同伴新增
Todo 或展示重排不能把 15 项自身承诺变成更短的任务链。没有该计数的历史索引仍使用
已观察下界；身份不完整不能提供完整计数。计数事实不修改阈值、checkpoint／ACK
身份、认领／排除选择、租约、验收或结算权限，也不让隐藏任务获得执行资格。

## Replan Output

A valid replan writes at least one bounded delta:

```json
{
  "schema_version": "goal_vision_replan_contract_v0",
  "goal_id": "example-goal",
  "agent_id": "research-curator",
  "state": "vision_patch_proposed",
  "vision_patch": {
    "vision_summary": "Map the next evidence frontier and hand off one runnable claim.",
    "role_scope": "Owns research framing; does not run evaluation.",
    "acceptance_summary": "One concrete successor todo plus evidence refs.",
    "replan_trigger_summary": "Frontier exhausted while acceptance remains open."
  },
  "path_delta": {
    "schema_version": "goal_path_delta_v0",
    "outcome": "replan",
    "prior_assumption": "The existing frontier could satisfy acceptance.",
    "observed_reality": "No runnable advancement remains.",
    "retained": ["Keep verified evidence and the acceptance boundary."],
    "changed": ["Route one new bounded successor."],
    "stopped": ["Stop repeating the exhausted action."],
    "evidence_refs": ["evidence:frontier-review-01"]
  },
  "todo_delta": ["create_successor", "retire_stale_monitor"],
  "validation": {
    "budget_checked": true,
    "write_correctness_checked": true
  }
}
```

An acknowledgement without an obligation-accepted typed semantic delta is
`replan_noop` and must not clear the obligation. Depending on the obligation,
accepted outcomes can be a new evidence-backed surface, hypothesis, or probe
family; a runnable successor; a new concrete blocker; coverage-backed
exploration exhaustion or no-follow-up; or a fresh evidence-linked vision path
outcome. A typed `goal_vision_patch` repair delta is the vision-derived ACK that
settles vision successor/checkpoint gaps even when the original acceptance gap
remains visible in the source projection. `refresh-state` does not treat
classification prose,
`--autonomous-replan-recorded`, or a caller-supplied repair kind as proof. New
writebacks use `typed_progress_observation_v0`: changed surface, hypothesis, or
probe identifiers are compared with the obligation baseline; a successor id
must resolve to a current runnable advancement Todo; blockers must be new and
evidence-backed; terminal results require coverage scope and evidence. A
vision-derived duty accepts only its declared vision outcomes. Historical
repair ACKs are not accepted by the semantic replan reducer; they remain inert
history rather than a compatibility closure path.

The compact `autonomous_replan_ack` projection preserves the aggregate
`fresh_vision_path_outcome` in `semantic_delta` and, when that outcome is
present in the validated `outcomes` list, adds the same run's
`agent_vision.path_delta.outcome` as top-level `path_disposition`. Only
`continue`, `no_change`, and `replan` are projected. The field is additive and
observational: it does not alter settlement, and it is omitted for non-vision,
legacy, or invalid path packets. Consumers should inspect `outcomes` rather
than only `satisfying_outcomes`, because one accepted ACK may combine a vision
path observation with a different obligation-satisfying outcome.

### Bad Case: ACK Hidden By Scheduler Accounting

Observed failure: a monitor-only lane correctly projected
`autonomous_replan_required`, then a worker recorded a replan ACK with a
frontier delta. The next quota check became quiet, but a later neutral spend or
accounting run replaced the latest status record. Because quota only saw the
latest run, the same monitor lane was projected as `autonomous_replan_required`
again, causing a scheduler/replan loop.

Root cause: replan ACK state was treated as latest-run detail instead of a
durable goal-frontier projection. Scheduler/accounting records are useful
history, but they are not material frontier changes.

Repair rule: status must project the newest durable replan ACK across neutral
accounting and monitor-poll runs until a real material transition appears.
Quota then consumes that compact projection and does not duplicate the history
scan or let scheduler backoff override the replan state machine.

## Projection Contract

Status, quota, diagnose, and visible multi-agent panes should expose the same
compact goal-route facts:

- `normalized_progress`: how far the goal has moved relative to acceptance;
- `remaining_frontier`: runnable or replanable next edges;
- `monitor_only_lanes`: lanes that are waiting without advancement;
- `deferred_successors`: successors blocked by handoff, resume, or gate;
- `acceptance_gaps`: missing evidence or contract fields;
- `autonomy_blockers`: concrete blockers to autonomous progress;
- `vision_budget`: current character usage and any rejected overage reason.

These fields are projections. Writeback still goes through LoopX write APIs,
not through dashboards, Lark mirrors, or chat text.

When quota requires an autonomous replan, the host projects the current agent's
recent public-safe evidence ledger into `replan_context_v0`; a weak
protocol-following model does not need to discover and execute a separate read
ritual. A todo-specific evidence read remains useful as drill-down, but its
receipt proves only context access. If projected evidence is empty, stale, or
contradictory, the agent may use bounded public-safe search and write back
source references with the typed observation.

The default evidence display reduces a repeated accounting continuation only
when a `quota_spend_commit_receipt_v0` matches the same complete
`quota_settlement_identity_v0` as a typed work observation and their complete
continuation text matches. The matching work must also be displayed. Different
health or outcome evidence remains visible; a receipt-only row with no additional
displayed facts can be omitted. Unpaired, legacy, mismatched and actual-progress
rows retain their existing display. Grouped occurrences require a match for every
underlying occurrence, rather than proof for only the newest one.

This is presentation reduction at the existing TypeScript replan owner, not
history deletion, quota accounting or a new completion rule. Source counts,
coverage, obligation identity and immutable history reference resolution remain
unchanged. Internal matching facts do not enter public reference digests. The
codec transmits complete-text digests so equal bounded prefixes cannot hide
different obligations in the tail. This adds no option or caller action to CLI,
frontend or Lark, and does not establish model latency or task-quality gains.

## Write / Correction Mechanism

For optional history drill-down, `history --goal-id ... --agent-id ... --limit N`
filters the complete available compact index by Agent before applying `N`.
Its run lists and latest status refer to that same scoped source; newer Peer
records cannot hide the requested lane. Goal quota accounting remains Goal-wide.
This query limit is independent of status/quota's bounded replan decision
lookback. The generated omitted-evidence read action must recover older distinct
observations without a context-access receipt or state mutation.

After a material milestone, `vision_outcome_checkpoint_required` remains a
completion guard. When the checkpoint is satisfied and current, the path outcome
is `continue`, `no_change`, or `replan`, evidence refs are present, and no
`outcome_gap` was reported, an absent or blank `vision_patch.acceptance_summary`
is diagnosed as `final_outcome_claim_missing`. Add or restore a bounded claim
supported by those evidence refs; a learning milestone alone does not prove
the final outcome. Keep the valid route and evidence in the correction. The
existing durable-field write gate still requires `path_delta.outcome=replan`
when changing the claim against an open replan obligation; record that bounded
claim correction rather than repeating a generic path investigation.

The gap and replan trigger carry `reason_code`, `component_checks`, and
`resolution_hint`. The same diagnostic appears in the compact CLI audit,
managed Turn contract capsule, Goal acceptance observations, and Lark projection
rows. Component checks distinguish checkpoint satisfaction and freshness, path
validity, evidence presence, claim presence, and reported outcome gaps. Other
incomplete combinations retain the guard and use
`final_outcome_checkpoint_incomplete`. Diagnostics are read-only: retrying
`quota should-run` neither spends quota nor supplies acceptance evidence, and
the added explanation does not change the obligation's identity.

Synthetic Goal acceptance views (read-only fixture, no connected execution
service) show the missing-claim diagnosis and passed/failed components:

| View | Before | After |
| --- | --- | --- |
| Desktop, Chinese | [Before](../../assets/personal-workspace/final-outcome-claim-before-desktop.png) | [After](../../assets/personal-workspace/final-outcome-claim-after-desktop.png) |
| Mobile, English | [Before](../../assets/personal-workspace/final-outcome-claim-before-mobile.png) | [After](../../assets/personal-workspace/final-outcome-claim-after-mobile.png) |

Vision correction is a normal state-machine transition, not only a
self-repair fallback. Agents should write a bounded vision patch when:

- a normal progress turn changes the role's acceptance target;
- a user correction narrows or redirects the goal;
- a replan discovers that the current frontier no longer satisfies the
  acceptance summary;
- a monitor-only lane should remain a watch lane but needs an explicit
  continuation or expiry condition, including explicit monitor successors and
  a watch ACK; or
- a product bottleneck is real but no current todo/frontier projection exposes
  it.

The inline flags keep the common path small. A role can update only the fields
it knows: inline writes merge those fields into that agent's latest active
vision, preserving omitted durable mainline fields and the current state. A
todo, PR, capability, or monitor wait should normally update its own todo plus
`replan_trigger_summary` or `last_patch_summary`; it must not replace the
role's broader `vision_summary` merely because that dependency is current.

JSON packets are complete generated updates. When satisfying a current
vision-derived replan obligation, changing an existing `vision_summary`,
`role_scope`, `acceptance_summary`, or `advancement_policy` requires a
`goal_path_delta_v0` with `outcome=replan`, regardless of whether the update
arrived through JSON or inline flags. This keeps a real mainline change
possible while making the prior assumption, observed reality, and
retained/changed/stopped route machine-auditable. Unchanged full packets,
non-replan inline edits, and initial baselines do not need a path delta.

When no patch is needed, the agent should still close a required checkpoint with
`--vision-unchanged-reason`. That reason is per-agent and must explain why the
existing acceptance and route still cover the material closeout.

## Acceptance

A change satisfies this contract only when:

- per-agent vision fields are rejected or compacted at the CLI/write boundary;
- inline vision writes require a concrete `--agent-id`;
- material `refresh-state` closeouts emit a per-agent `vision_checkpoint_v0`;
- missing per-agent checkpoints can become agent-scoped replan gaps instead of
  global goal-level noise;
- quota/status and `interaction_contract` expose a
  `vision_continuation_audit_v0` before todo closeout, no-follow-up,
  `--vision-unchanged-reason`, or typed replan writeback;
- ordinary `refresh-state` calls can write bounded vision corrections without a
  separate self-repair-only path;
- replan state is decided from goal-level projection before local quiet/wait
  classifications;
- replan can clear an obligation only by writing a typed semantic delta accepted
  against the current goal-frontier obligation;
- durable replan ACKs survive neutral scheduler/accounting runs until material
  frontier state changes;
- `quota.py` consumes the resulting projection instead of storing vision logic;
- auto-research remains a thin preset over the reusable kernel; and
- public docs and smokes cover the budget, state machine, and `quota.py`
  boundary without private material.

## History-trigger ownership and retry semantics

The built-in `work_items/replan_history.ts` decision owns historical progress
repetition, blocked-successor repetition, repeated executed Monitor polls,
periodic review, and the persisted unchanged-Monitor streak. The Python codec
preserves historical observation fingerprints and timestamp parsing, then sends
one bounded fact request. Obligation rendering and identity serialization retain
the existing public contract. This is deterministic policy; no observer model,
new capability, provider selection, or additional permission is introduced.

History is newest first. Agent scoping precedes an accepted replan ACK cutoff;
a peer ACK cannot clear another lane. Neutral accounting classifications and
canonical `replan_noop` / `repair_noop` observations are transparent. An
unsuccessful review cannot count as new work, rotate its periodic obligation
window, create a typed-progress repetition from its own repeated observations,
or expire a still-applicable legacy ACK. The existing lane history producer
skips those exact neutral classifications before applying its bounded decision
window; hundreds of no-op observations cannot evict the work that made review
due. Accepted ACKs remain window boundaries even if their display classification
is neutral. The separate Goal-wide recent-history display retains its requested
limit and includes recent neutral observations. A valid logical turn id is counted once per
agent, including an id carried by settlement identity. Missing, malformed, or
conflicting historical ids remain separate rows; the reader does not invent an
identity. Unknown material work still breaks an established progress streak.

The default thresholds remain two equivalent typed observations, two blocked
successor waits, six executed unchanged Monitor turns, twenty material turns
for periodic review, and five persisted unchanged polls for a Monitor-only
lane. Trigger precedence remains progress, Monitor, then periodic review.
No-change `quota_monitor_poll` receipts do not advance the periodic material-turn
counter; a poll with an explicit material transition does. Monitor repetition
and persisted streak checks still inspect their own poll evidence.
Accepted negative experiments remain work even when the result does not improve
an objective; the no-op distinction uses canonical writeback classifications,
not result prose, score trends or process exit codes.
Accepted ACKs reset the historical window; clearing another frontier obligation
still requires its existing typed semantic outcome and revision rules. A future
blocking Monitor suppresses premature wait replanning only while its schedule
and expiry are valid; the decision reuses the Todo resume planner.

These are enforced replan conditions, not advisory hints. Relative to the older
reader, retry records no longer accelerate periodic/Monitor thresholds, accepted
ACKs now stop typed-progress repetition, and neutral accounting no longer hides
repetition. These changes apply to legacy, File, and SQLite status/quota callers
without an opt-in. Frontend and Lark consume the existing obligation shape and
need no new setting or editor. Read back with `loopx status --goal-id <id>` and
`loopx quota should-run --goal-id <id> --agent-id <agent>`.

### 中文：历史触发与重试语义

历史触发规则由现有 work_items 的 TypeScript 边界统一维护，Python 负责旧数据
解码及原有 obligation 呈现。没有新增模型、capability、provider 选择或权限。
先按 agent 筛选，再遇到已接受的 replan ACK 截断窗口；其他 agent 的 ACK 不能
清空当前窗口。中性额度记账不计数、不打断停滞；同一 agent 的有效 Turn ID
只计一次。无效、缺失或相互矛盾的历史 ID 不被猜测性合并。

阈值仍为：2 次相同 typed progress、2 次 successor 等待、6 次已执行监控、
20 次实质工作轮次、5 次持久化监控无变化。优先级及 obligation 标识保持原样。
修复的是计数单位、ACK 截断和记账透明性，适用于旧路径及 File/SQLite；这些是
机器执行的 replan 条件。尚未到期且在到期时仍有效的关联监控继续抑制提前重规划。
这不替代其他 frontier 的语义验收、版本检查或权限。前端与 Lark 继续使用原有
返回结构；可用上面的 status/quota 命令核对。
