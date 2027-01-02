# Manager context delivery

For a fixed-window periodic-report input, the original scoped read tool also
supports `view=report_source`. It batches the existing local evidence readers
and exposes a frozen, revision-bound paged snapshot. Original audience checks
apply to every page; the snapshot grants no execution or publication authority.
See [portfolio report sources](../../../docs/product/periodic-reports.md#authorized-portfolio-source)
for coverage limits and the separate generation/delivery acceptance.

Built-in capability for original intent delivery and receiver-owned replanning.
The `manager-inbox` CLI uses the shared selected-command dispatcher and one
executable-revision scope per command. It retains the existing handler and
live source reads; it does not load the full compatibility CLI or cache request
records between commands.
The owner's local manager channel uses registered workers automatically.
An external conversation requires a trusted operator's sender-bound policy in
`<runtime-root>/.local/manager-context/policy.json`:

```json
{"schema_version":"loopx_manager_context_policy_v1","sources":{
  "manager.external.0123456789abcdef01234567":{
    "sender_ids":["exact-provider-sender"]
  }
}}
```

**Default behavior change:** configured senders can now deliver context to every
active registered Agent in this local registry, across Goals and including future
registrations. Existing enrollment lists do not narrow this default. To retain a
selected audience's previous enrollment boundary, explicitly set
`"local_delivery_scope":"selected"` alongside its `targets` list before upgrading.
Missing policy, missing source, a wrong sender or malformed scope grants nothing.
Keep the policy private (0600); do not commit it. A read grant without a sender
grant is insufficient. This does not grant remote delivery, evidence reads,
worker launch, Todo/lease changes or protected operations.

### Readable answers and original-conversation returns

The common authoring rule lives in
[`conversation_answer_instruction`](../../presentation/answer_instruction.py).
The manager objective, ordinary project Chat, CLI/MCP inbox reads and receiver
result tool consume this source. Its brief guidance also reaches the peer-request
and governed-delegation tool descriptions. Keep reader, language, corrections
and result destination with the original work; do not maintain a second copy in
a private manager configuration or an installed skill.
The heartbeat hook's required Inbox read uses the same CLI entrypoint.
It requests `read --attention-only`. An unfinished incoming request with a
verified delivered partial answer for its current revision stays on the compact
agenda, with its remaining work and the unfiltered read command. Requests
without that proof, including queued or unreadable returns, still supply the
full brief before work. Read a request's full current brief with `--request-id`
before resuming it or returning an answer. The unfinished-delegation agenda is
on the opening attention page. Incoming page cursors read the next requests
and their current receipts. Restart without a cursor for a fresh agenda.
Peer returns, native child results and operation handoffs use their usual readers.

The rule calls for a useful outcome first, explained terms and comparisons with
units and direction. Full evidence, negative results, unknown costs and remaining
obligations stay intact. Readability comes from explanation and organization,
not a fixed answer length. The existing audience, ownership and operation grants
still govern. These instructions guide the author; they do not prove model
compliance or add another model call to rewrite a return.

The TypeScript collaboration result owner marks newly published results with
`return_format_version: 2`. Their original-conversation body starts with the
complete authored answer, retains the typed `remaining_work` values as separate
paragraphs, and puts phase/author/request provenance last. There is no language
guessing or automatic translation. Compose both remaining-work values in the
reader's language. They remain protocol data, not a Todo, wakeup or completion
verdict.

An existing result without this marker keeps its previous text layout, including
on publication replay, transport verification and retry. Only an explicitly
published later result adopts the new format. Unknown format versions fail
closed; no old message is rewritten or resent to improve appearance. App and
provider returns share the same complete body and original route. Source tests
and packaged readback do not establish installation, model writing quality or
live provider delivery; qualify those boundaries separately.

The existing 20,000-Unicode-character result budget counts the selected format's
complete answer and remainder. Legacy labels count only for legacy results.
Compact observations retain the persisted format marker for publication replay
and Inbox readback, including rejection of an unsupported version.

Chat opens a completed return taller than its viewport at the beginning of the
answer. Live output and explicit scrolling to the latest message keep their
existing behavior; opening the complete answer remains a separate reading choice.

### Optional delegation follow-through

A manager can review outgoing requests during normal planning with
`loopx_manager_read` or `loopx_context_read` using `view=handoffs`. Supply
`goal_id` for one authorized Goal or omit it for the permitted portfolio.
`manager-inbox status` also projects the current receipt, linked work,
remaining work and follow-through for a receiver. Reads run no model and
create no reminders. A linked reference alone never verifies acceptance.

For scheduled observation, opt in to the existing
`steward-delegation-followthrough` monitor on the original Steward conversation.
Its single Todo checks that conversation's authorized requests together.
The standard pack leaves this watch off on first setup and preserves existing
choices. Pause the Todo to stop scheduled follow-up. Goal continuation,
delivery and original-conversation returns run independently.

Both routes use the current request revision and stall phase. When warranted,
a manager can supply just `goal_id`, `agent_id` and the observed `followup_key`
in `context_handoff`. This rechecks delivery permission, the original route,
current activity and owner gates. The first accepted reminder marks the
existing request in the receiver's Inbox. A repeated key reuses its receipt.
It cannot send an amended brief, start a worker or change priorities.
The receiver still owns assessment, evidence and the original return.

### Several recipients in one conversation Turn

`context_handoff` retains the single-request object and also accepts an array
of up to 32 `{goal_id, agent_id, brief, execution_binding_id?}` objects. Each
new brief needs its own complete `collaboration_brief_v0` and a unique Goal/Agent
pair. Follow-up entries require distinct original request IDs. An empty array
means no handoff. Invalid syntax rejects the whole envelope before effects.
Resolve each recipient from the authorized responsibilities and current work.

The Goal page uses the original `goal.<goal_id>` conversation for coordination.
Open it with `context_kind=goal` and the selected `goal_id`, omitting
`managed_agent_id`. Only that Goal's registered members can receive its requests.
A worker loop remains a separate execution conversation. The portfolio manager
can address several authorized Goals. In Lark, message routing and audience
policy apply before the same per-recipient delivery. Local Workbench sessions
keep their own host permissions and never stand in for a registered member.

The host uses the same per-recipient source policy, Goal lifetime fence, inbox,
request identity and original-conversation return. Live authorization is checked
for each entry; cancellation or revocation can therefore leave a partial result.
Successful entries appear in `context_handoff_receipts`, refusals in
`context_handoff_failures`, and each independent execution selection in
`context_executions`. There is no all-or-nothing transaction or new scheduler.
Retrying the same source/recipient reuses its original request, including after
a lost answer; it does not resend completed effects or reset a receiver's work.

The conversation renders each recipient's own brief, controls, read/adoption and
return state. One conclusion cannot settle the remaining recipients. Each reply
returns to the original source through the existing outbox; a peer does not gain
access to another recipient's private reply. A batch grants no Todo, lease,
priority, worker launch, protected operation or extra audience access. Existing
single-request receipts and callers remain readable without migration. Model
recipient selection, real worker completion, installed App and provider delivery
still need their respective qualification; deterministic transport tests alone
do not establish them.

In the conversation, read each recipient card separately: a delivered inbox
request is not receiver adoption, and adoption is not a returned conclusion.
Expand **View delegation details** for that recipient's brief and existing
request controls. The desktop example keeps both recipients visible; the narrow
example shows a selected brief with vertical scrolling. These are synthetic
packaged-browser examples.

![One request, two independent recipient cards](../../../docs/assets/personal-workspace/multi-recipient/conversation.png)

![Recipient detail in the narrow conversation](../../../docs/assets/personal-workspace/multi-recipient/recipient-detail.png)

### Executing already bound work

An operator may separately authorize an external audience to select existing
governed task bindings. Add an `execution_bindings` list to that exact private
`sources[channel]` row (retain its independently verified `sender_ids`):

```json
{"execution_bindings":[{"goal_id":"research","agent_id":"worker",
  "requester_agent_id":"lead","binding_id":"review"}]}
```

The Goal must already point at its operator-owned `.loopx/config/` binding file
through `loopx configure-goal --goal-id research --subagent-execution-config
.loopx/config/delegations.json --execute`. Provision its real task, validation,
registered requester, workspace and host using the existing
[local delegation interface](../../../docs/reference/local-delegation.md).
Neither registration, a sender grant, read access nor a context brief creates
this execution grant. No task, role, profile or schedule is provisioned here.

Chat exposes only the authorized Goal/Agent/binding/Todo identities in
`context_execution.bindings`. For requested work covered by that current task,
the model may select `execution_binding_id` in its semantic `context_handoff`.
Assessment-only handoffs omit it. The host rechecks provider provenance, source
revocation, active membership, Goal configuration, the original Turn and
canonical preflight, then uses `Delegations.start`. Commands, roots, requester
identity and host policy cannot come from the model. An unprobed runtime retains
`runtime_unverified`; it may attempt the existing bounded execution, and is never
reported as ready, running or complete. Known unavailability or refused task
admission does not launch. Retry preserves `context-<original-receipt-id>` and
does not resume, reset or replace a stopped/completed operation.

The original brief and its field/encoded-byte limits remain unchanged. The trusted
host binds the original inbox request in the existing operation identity and
receiver bootstrap instructions, outside user-authored fields. Replay preserves
that binding; it cannot substitute another request.

The receiver independently reads/adopts the original inbox request and returns
an audience-safe conclusion with the existing `manager-inbox report` path, in
addition to its peer result. Launch submission, receiver conclusion, canonical
acceptance and provider delivery remain separate evidence. The existing return
service replies to the original conversation; it does not start another model
thread. Plain inbox delivery leaves receiver activity unverified.
The native postcondition entry retires only its exact operation-owned temporary
host input before checking a clean delivery worktree; unrelated files and actual
artifact changes still fail canonical validation. Validation recovery resumes the
original Turn after its retained host result, without invoking the model again.
An external conversation is not a native Goal wake owner. The typed wake owner
settles that separate intent as `no_wake_owner`; the exact original inbox return
still carries the receiver's conclusion, without a hidden Goal or retry loop.

Remove that source's exact execution grant to prevent later launches/replays.
Already launched work keeps its original lifecycle: inspect and stop its exact
operation with `loopx delegation`, rather than assuming `/stop` of the manager
also stops an independently governed worker. Existing private configuration and
journals remain local. Automatic allocation of new tasks, operator UI discovery,
general inbox activation, cross-host readiness and live result/stop presentation
are still separate product work; this path only selects already configured work.

The existing local operator commands preview, apply and verify exceptions:

```sh
loopx manager-inbox revoke-delivery-target --channel-id manager.external.0123456789abcdef01234567 --goal-id research --agent-id worker
loopx manager-inbox revoke-delivery-target --channel-id manager.external.0123456789abcdef01234567 --goal-id research --agent-id worker --execute
loopx manager-inbox revoke-delivery-target --channel-id manager.external.0123456789abcdef01234567 --goal-id research --execute
loopx manager-inbox grant-delivery-target --channel-id manager.external.0123456789abcdef01234567 --goal-id research --execute
loopx manager-inbox grant-delivery-target --channel-id manager.external.0123456789abcdef01234567 --goal-id research --agent-id worker --execute
```

Pass the manager connection's `--registry` and `--runtime-root`. Without
`--execute`, no policy bytes change. `blocked_targets` retains exact Agent and
whole-Goal revocations, including future members. Restoring a Goal preserves
individual revocations, including those recorded while the Goal is disabled;
restore the Goal first, then an individual Agent when needed. Revocation still
works after unregistration. In `selected` mode, granting
a Goal enrolls its current/future Agents; exact grants enroll only that Agent.
An explicit audience read scope still bounds enrollment in selected mode.

The shared TypeScript source-recipient owner resolves the same current rule for
discovery, direct Chat delivery, replay and later peer consultation. Python verifies
provider ingress and performs locked file IO. Stopped or unreadable Goal activation
is excluded before admission. The existing App and Lark conversation paths consume
this catalog; registration and delivery never prove receiver adoption or execution.
The operator grant editor in packaged settings remains unqualified; this repair
adds no separate configuration page. Remove the sender/source grant to disable
external delivery, including future replay. Existing inbox records are retained.
Provider ingress receipts bind message digest, channel and sender; a model cannot
create or widen that provenance through its response.

Native steward private conversations record that provenance before the canonical
Turn can start, using this App's independently verified opaque `operator_ref`.
Use the exact Session channel `manager.external.native.<binding-ref>.<source-ref>`
and that owner reference in the private source policy. The same read-scope and
delivery-target commands accept this exact channel alongside legacy channels;
partial channels and wildcards are rejected. Native admission and crash replay
retain the original Session, request and message. An App's portfolio read grant
alone does not grant context delivery, and inbox delivery does not launch a worker.
Provenance uses the controller's resolved coordination runtime root when present,
so a separate Chat store cannot split it from the recipient policy and inbox.
The exact execution catalog and handoff dispatch use that same resolved root;
private Session/Turn files remain in the existing Chat store.
Controllers predating that root retain the existing Chat-parent layout.
Scheduled native Steward text results can complete in the original App
conversation after the host verifies the saved message identity, Turn and body.
That receipt records the App transcript delivery. An external provider attempt
keeps its own verification, including an unavailable transport or a pending
provider message locator.
External on-demand context retries one invalidated local inventory snapshot when
the exact Goal instances and current audience scope remain unchanged. This is
a fresh read in the same Turn, without another model thread or request replay.
Revocation, Goal replacement, missing authority and continued inventory churn
remain unavailable; an accepted inbox request does not bypass these checks.
Prompt-only contexts that collect remote evidence inline retain the original
single collection and rejection behavior, including after a failed SSH read;
recovery cannot reset their one-dial, total-time budget in the same Turn.
Messages outside the shared inbox's source-context bounds remain intact in
ordinary Chat, but cannot be handed off as inline context; use a scoped artifact
for larger material. Image content is not transferred by this text ingress record.

The worker turn-start hook supplies a compact **unfinished delegation agenda** in
its private `work_context.sources[].content.unfinished_delegations` on every
managed Turn. It includes incoming requests after read/adoption, sent peer work
awaiting a result, conclusions awaiting original-route delivery, and peer results
awaiting explicit requester consumption. The same read model is returned by
`manager-inbox read`. Discovery/status hook receipts remain content-free; the
private agenda contains current-purpose excerpts and explicit links, not source
transcripts, result bodies or receiver rationale.

The agenda also carries bounded `incoming_attention` (pending incoming requests,
prioritizing unassessed `assess_request` items) and `return_attention` (sent peer
requests whose returned result has not been consumed) projections. Each entry
contains only bounded request/revision identity and state (never full request
prose or result bodies). When the bounded pre-read produces an agenda, native
context delivery shows the non-empty summaries before long sources, even if
`context_details` holds the full rows. If the candidates exceed one page, the
opening marks the pending read as deferred. Counts and identities remain
unknown until the agent runs the original Turn-bound `manager-inbox read` and
follows pagination. Neither visibility nor deferral implies adoption or consumption.

A Turn-bound `manager-inbox read --attention-only` can show a summary for a
current incoming request that has a verified read and receiver decision. Each
summary retains its request identity, recorded decision and any pending
return or remaining work. Follow its exact `manager-inbox read --request-id`
before relying on the request to assess, change work or report a result.
A new or changed revision still supplies its complete source for assessment.
A decision or conclusion delivery that needs reconciliation keeps the complete
request in the bound attention view. Its `return_replies` show the most recent
outstanding receipts and direct the worker to `manager-inbox status` for the
original return. This also applies to a recorded final conclusion with no
remaining work. The receiver's conclusion stays settled during delivery
reconciliation. Normally queued or delivered final conclusions stay out of
the bound work list. The summary preserves the recorded read, decision and
delivery receipts.

Ordinary peer results may wait for the next work Turn. Cancellation, blocking
and priority-control paths keep their immediate handling. Use the invocation-bound
`read_peer_returns` tool when only the peer results need review. It binds each
result's `read_token` to the current Turn. A committed receipt can outlast a
lost response, so pass the token from the returned body when acknowledging
the result. If the read fails ambiguously, repeat the same page in the same
Turn. The required CLI read and its paged recovery record transport delivery.
Peer results stay eligible for the next Turn until a bound Turn accepts or
rejects them.

Outgoing requests to an original project conversation use the same typed address
reader as explicit peer returns. The agenda retains that conversation recipient
and its current revision without inventing a Goal/Agent receiver. A changed
requester or missing/conflicting original return route keeps coverage incomplete.
Reading a result does not consume it, and observing the agenda never dispatches
work or acknowledges a request.

A correction updates the current brief without acknowledging earlier results.
An older revision's undelivered return or unconsumed peer result remains in the
agenda at its original `request_revision`, even after the current result is
delivered and consumed. Resolved historical returns leave this compact view;
the full Inbox/result reader retains their history.

Each item names its request, receiving/source Agent where recorded, current
revision, related Todo ids and the remaining receipt step. Counts are request
records (`count_unit=request`), not distinct tasks: follow-up requests can link
to the same existing Todo. A completed Todo is
not a returned answer; a queued conclusion is not delivered; delivery is not
requester adoption or independent acceptance. A current cancellation is omitted
only after its active publication reservation is gone. Failed reads and scan or
prompt overflow remain explicit rather than becoming an empty queue.

The App's steward header exposes the same unfinished-request classification in
an in-place inventory. `GET /api/chat/request-inventory?session_id=<original-session>`
reads requests from that exact conversation source, including earlier Sessions
on its channel and this Chat host. Optional `view=history` retains concluded and
cancelled requests; `offset` reads the next bounded page. Current binding and
Goal visibility are checked before and after reading. Original-Chat delivery
and explicit peer-return consumption remain different receipt paths. The list
does not mark reads, accept work, start an Agent or certify an overall outcome.
Unreadable/missing sources and incomplete scans keep counts visibly partial.
Within one inventory read, requests sharing an exact Goal lifetime reuse its
held guard in batches of at most 12 requests, independently of the response
window size. Every request retains its own lock,
source/Turn read, grant and typed receipt/lifecycle checks; each new batch
observes the current Goal lifetime. Core linked-work IO runs after those guards
are released. This reduces repeated fence IO without caching authorization
between requests or pages; pagination and search still scan the bounded history.
The pure conversation-identity projection is reused only while the complete
host Session facts are identical within that read. Changed facts are classified
again; live provider, grant, receipt and closing-source checks are not cached.

When the typed lifecycle proves a matching original source/route but finds a
conflicting handoff receipt, coverage includes at most 12 diagnostic
request/Goal/Agent identities. This is a refusal readback, not a readable brief,
cancellation or completion. The App's warning glyph exposes that cause on demand;
other unreadable sources remain unknown. Refresh rechecks the original owners;
the read neither repairs historical receipts nor grants execution/return authority.
Pages default to 12 rows. An explicit `limit` of 1–48 lets the App refresh up to
four already loaded pages with one verified scan; larger loaded views use more
bounded windows. Refresh publishes only matching snapshots. No cross-request
content/authorization cache is added; this does not qualify a faster initial read.

For native-bound steward inventory, one fresh provider selection supplies both
Session validation and Goal visibility at each opening/closing check. The read
still revalidates before returning content; no observation is cached between
checks or requests. Custom scope resolvers keep their existing validation path.

管家标题栏提供常驻委派入口，按接收方查看待跟进请求，并可展开当前交办内容、关联
工作和原对话。同一来源的较早会话不会因重开会话而丢失；其它用户、来源、群聊和
项目会话不混入。
同一次读取中，相同 Goal 实例按至多一页大小复用持有中的生命周期锁；逐请求锁、
来源与 Turn 读回、授权及 typed 回执检查保留，每批重新观察当前实例。关联 Core 工作
在释放这些锁后读取，不跨请求或分页缓存授权；分页与搜索仍扫描有界历史。
同一次读取中，完整宿主 Session 字段相同时复用纯身份分类；字段变化即重新分类，
provider、授权、回执及结束时的来源检查仍实时执行。

来源与原路匹配但发送回执冲突时，保留不完整计数，以警示小符号按需提供至多 12 条
具体请求身份和原因；不展示未获读取资格的交办正文，不推定已取消或完成。刷新重新
核验原 owner，不修改历史回执，也不解除执行或返回权限；其它读取缺口继续保持未知。
默认每页 12 条；显式 `limit`（1–48）让刷新在一次核验中读取至多四个已加载页，更长列表
分批读取，快照一致后一起展示。生命周期/请求锁每批仍至多 12 条，不随响应窗口扩大。
不新增跨请求内容或授权缓存，也不据此宣称首次读取已提速。

原生绑定管家的每次读取，在开始和结束时各验证一次 provider 身份，同一检查点的
会话和 Goal 范围复用该次选择；检查点及请求之间不缓存权限。自定义范围解析器沿用
原验证路径。

Expanding **Original conversation** reads the complete original Turn through
`GET /api/chat/sessions/<session>?message_limit=200&turn_id=<original-turn>`.
The optional selector excludes unrelated Turns before history projection and
paging; it does not shorten any selected message or relax strict journal reads.
`message_page.turn_id` echoes the selection, and opaque cursors bind both the
Session and Turn. Append boundaries, prefix integrity, collaboration carriers,
return delivery and provider-owned reply context retain their existing owners.
A missing Turn, changed cursor scope or damaged journal fails visibly. This
historical read does not recover an unrelated active execution. Unscoped Chat
history keeps its existing response and recovery behavior. The scoped client
needs the matching server; a paged response without its exact scope is rejected,
while an older complete snapshot can still be filtered locally.

展开**原对话**时，通过同一历史接口按原 Turn 完整读取，再沿原分页协议补齐这一轮的
全部消息；不再为了筛选一轮而读完会话的其它轮次。完整正文、附件、原引用与返回状态
仍由原 owner 投影，严格日志检查、快照前缀和跨 Session/Turn 游标隔离保留。读取历史
不恢复其它正在执行的轮次；不带选择器的普通历史及其恢复行为不变。缺失、损坏或来源
不匹配时显示失败，可重新展开重试。新分页客户端需要配套服务端；旧版完整快照仍可在
本地筛选。此路径不新增权限、缓存、执行入口或独立能力。

A resumed local managed Codex member can receive the changes to a large
Inbox after the host follows every cursor. Quota verifies the previous file
and reconstructs the current view before offering a comparison. Use it only
with the fully read base identified by its SHA-256. After compaction or any
uncertainty, read the current full Inbox with `recovery.command` through EOF
and verify its digest. Review each complete item and its page guidance before
acting. A new session, Goal lifetime or grant starts cold. Small reads, other
hosts and the standalone CLI retain their existing views.

本地托管 Codex 在同一会话续跑时，宿主仍读完收件箱的所有分页。大收件箱可复用
Quota 核验过的文件差异。只有已读完摘要匹配的上一份原文时，才能沿用未变内容。
压缩后或有疑问时，用 `recovery.command` 读完本轮原文并核对摘要。处理前要看完整
条目和所在页的共享说明。切换会话、目标实例或授权后重新读取全量内容。

The automatic agenda is a partial read (`read_complete=false`): it cannot fulfill
the full Inbox read or replace its requirements. Before acting, read the current
brief and independently assess its authority, evidence and constraints. The
agenda never changes priority, wakes an Agent, claims work, acknowledges a
request, publishes a result or grants effects. It is collected by the existing
LoopX quota/heartbeat Turn-start path; arbitrary host Turns that do not invoke
that path are outside this integration. Frontend/Lark conversations retain their
existing request and return views; no new screen or setting is introduced.

A managed Codex Turn reuses the required Quota agenda at selection. It shows
up to four matching incoming summaries, including any linked Todo IDs. The
selector only proposes an eligible Todo. The host supplies the full scoped
Inbox read before work. A private Task answer can propose up to four
`inbox_actions` for those briefs. Each names a `request_id`. Pending requests
need a `decision` and `reason`. For adopted, unversioned requests, use
`link_current_todo` for the current Todo or `related_todo_ids` for 1–16
distinct existing Todos you own. A committed replan can name existing work
even without a current Todo. The same Core writer as `manager-inbox link`
checks ownership and preserves earlier links. Linking grants no work access.
Propose a return with `phase` and `reply_text`. Use `phase=decision` once for a private
acknowledgement. For verified progress on adopted work use `phase=conclusion`
with `remaining_work` containing `summary` and `resume_when` (1–600 characters
each). The managed reader supplies the full brief again for that outstanding
work. The host appends a changed result only to the latest partial receipt
the worker read. Omit `remaining_work` on the final conclusion. Peers receive
conclusions only. The host checks the session and request again after the
matching Turn settles. An intentional wait can record an assessment
without spending a slot or linking work. Replies use the existing peer or
private owner route. Check the delivery receipt separately. On interruption
or an uncertain write, reconcile the original receipts at the next full read.

托管 Codex 轮次选题时复用 Quota 的委派摘要，最多显示四条。选题不算已读或采纳。
执行前读取完整委派，接收方可随本轮结果提出评估、关联任务和回报。对已采纳且无修订号的
委派，可用 `link_current_todo` 关联当前任务，或用 `related_todo_ids` 指定自己名下
1–16 个不同的已有任务。复盘提交后即使没有当前任务，也可以指定已有任务。两种方式
和 `manager-inbox link` 共用 Core 的归属校验，保留已有关系，不授予执行权限。宿主核对本轮
结果、会话授权及委派版本后才写入。主动等待时可评估，不消耗额度或关联任务。
私聊用 `phase=decision` 确认一次接单。同伴只收 `phase=conclusion`。已采纳的工作有
阶段成果时，用 `phase=conclusion` 回报，并在 `remaining_work` 里写明剩余工作
`summary` 和继续条件 `resume_when`，每项 1–600 字符。下轮仍可读完整委派。宿主核对
原回执仍为最新才追加更新，最终结论省略 `remaining_work`。排队和送达分别核验，
中断或写入不确定时按原记录恢复。

When a managed Codex worker receives a peer conclusion on a selected Todo,
it can include a disposition in the same four private `inbox_actions`.
Check the full result against the request and the underlying evidence. Return
exactly `request_id`, `result_key` (use `conclusion` if omitted), `read_token`
from that result, and `disposition` (`accepted`, `deferred` or `rejected`).
Keep the read token out of summaries and evidence. The host records a choice
only after matching progress or completion commits. Deferred or unreviewed
results remain pending. Replans, waits, failed writes and replay cannot
acknowledge a peer result. Acknowledging it leaves task acceptance unchanged.

托管 Codex 成员在执行选中的 Todo 时，可以用同一组 `inbox_actions` 处理同伴回报，
每轮总计最多四项。先对照原请求和实际证据核验完整结果，再在私有回答里填写
`request_id`、`result_key`（缺省时填 `conclusion`）、该结果的 `read_token` 和
`disposition`（`accepted`、`deferred` 或 `rejected`）。摘要和证据里不要写读取凭据。
宿主只在对应工作的进展或完成记录提交后写回。延期与未评估的结果下轮仍可见。
复盘、等待、写入失败或重放都不能确认同伴回报。确认回报不会改变任务验收状态。

The progressive quota hook's required command requests the Inbox Markdown view.
When every item on a page has the same `instruction`, `next_action` or
`receiver_followthrough`, apply that exact field from `shared_item_guidance`
to each item on that page. The same applies to identical `inherited_context`
when every item has the same nonempty `parent_request_id`. Apply the complete
inherited source to each sibling independently. Differing values, individual
request bodies, current state, read receipts, warnings and cursors stay intact. If a Markdown page exceeds the 12,000-byte tool
output budget, the command returns a private, digest-checked reader for that
exact Inbox result. Compare each page's digest with the opening and use its
direct recovery command if the reference is unavailable. Read the captured
bytes to EOF, then use the Inbox `--cursor` or `--operation-cursor` for the next
Inbox page. An attention read offers peer results on its opening page. Follow
`peer_returns.next_cursor` in the same bound Turn for later results, and start
a fresh attention read to discover new arrivals. A transport
failure is not an empty Inbox. Reading the saved result does not record a
second Inbox read, consume a return, or qualify context retention. Plain or JSON
CLI reads retain the per-item fields, including the required read when context
delivery is explicitly off.

渐进 quota 的必读命令使用 Inbox Markdown 视图。当前页每条的 `instruction`、
`next_action` 或 `receiver_followthrough` 完全相同时，从 `shared_item_guidance`
读取原值并应用到本页每条。若本页所有请求的 `parent_request_id` 相同且非空，
完全一致的 `inherited_context` 也按此规则共享，逐条评估时仍须应用完整上文。
不同指引、请求全文、当前状态、读回执、警告和游标均完整交付。Markdown 页超出
12,000 字节工具输出预算时，命令给出绑定原 Inbox 结果摘要的私有 reader。逐页与开场
摘要核对，引用不可用时使用直接恢复命令。先按字节偏移
读到 EOF，再按 Inbox 的 `--cursor` 或 `--operation-cursor` 读后续请求；这两类分页
不能混用。注意力读在首个请求页提供同伴结果。同一绑定 Turn 中沿 `peer_returns.next_cursor`
读取后续结果，重新发起注意力读可发现新到达的结果。交付失败不表示 Inbox 为空。读回保存结果不会再次记 Inbox 读取回执、消费
返回结果或证明模型保留了上下文。普通或 JSON CLI 读保留逐条字段；显式关闭上下文
交付时，必读命令仍使用 JSON 视图。

The local Inbox read transaction now lives in
`loopx/control_plane/collaboration/inbox_read.ts`. It reuses the typed receipt,
Goal-instance, request-revision and agenda owners inside one runtime request.
The Turn hook remains read-only. CLI/MCP reads record the supplied requests and
peer-return read receipts; they do not adopt requests or consume peer results.
If the runtime response is lost, a read may already have published some or all
of those receipts. The CLI returns JSON with `ok=false`, `read_complete=false`
and exit status 1; MCP returns a tool error containing the same recovery object.
It retains the original Goal/Agent (and exact Goal instance when bound), read
arguments, known request revisions and offered peer-result keys. Unknown source
lists are `null`, distinct from a verified empty list. It never retries, advances
a cursor or reports an empty Inbox to hide that ambiguity. Inspect those exact
durable read/delivery receipts using the existing Inbox/status readers, recheck
the original source and Goal lifetime, then recover the same page with its
original arguments. This recovery grants no work replay, result consumption or quota spend.
Python releases the initial Goal lifetime guard for provider enrichment.
Core Todo and workspace inputs retain their actual IO adapters and provider
fences. The Host reacquires the Goal guard before native finalization.
Operation-ticket observations retain their existing provider. Complete large
pages use the shared private snapshot transport. Existing return-display file
IO remains in its Python adapter. Existing storage addresses, source records and public
response shapes remain compatible. Normal runtime IPC, installed HTTP journeys
and complete CLI performance require separate qualification.

Read and record a decision through the installed CLI:

```sh
loopx --runtime-root <runtime-root> manager-inbox read --goal-id research --agent-id worker
loopx --runtime-root <runtime-root> manager-inbox acknowledge --goal-id research --agent-id worker --request-id <receipt-id> --decision no_change --reason 'Existing evidence still supports the current plan.'
```

Decisions are `adopt`, `defer`, `reject` or `no_change`. Read the original input
and current Core state before deciding. Later new evidence can generate a new decision through the ordinary
worker planning workflow; do not overwrite the original receipt. This feature
adds no periodic automation, forced wakeup, Todo priority or protected-operation
permission. Existing private inbox records are retained when delivery is revoked.

## Automatic owner task notifications

An existing owner-only private steward can enable **Automatically notify new
owner tasks** in Settings → Lark. This is an explicit, reversible notification
setting; existing installations stay off until enabled. First enable baselines
the current tasks without sending a historical burst. The ordinary steward
service then discovers new and materially changed `user_action` / `user_gate`
Todos in its current Goal scope, including subsequently registered Goals when
the binding already authorizes all registered work. No Codex heartbeat, model
Turn, hidden Goal, delegated worker or additional event consumer is involved.
This notice grants no execution or decision authority and does not complete a
Todo. Worker-result returns keep their separate existing delivery contract.

Discovery reads every authorized Goal through the native Todo reader and
restores exact source text before preparing a notice. A failed or incomplete
read retains prior work; it cannot infer task removal. Completed, withdrawn,
superseded or out-of-scope sources cancel unsent notices. A local typed planner
owns subject identity, meaningful-content changes and reopening generations;
this is a local notification journal, not another Todo authority.

Notices preserve the complete authored task text, explanation, reason and
evidence. Structured decision scopes stay in canonical change detection and
authority checks instead of appearing as protocol JSON in the human message.
Presentation updates do not rewrite frozen intents or resend unchanged tasks.

The existing four-worker outbound pool reserves at most one slot for bounded
notification reconciliation only when a notification setting is enabled;
the default-off path retains all four reply slots and performs no Todo scan.
Each durable per-binding outbox has a process
fence. Before each send, Core rechecks the exact steward, App, owner, current
scope and original private-message provenance. Settings cannot supply another
destination. A frozen intent precedes the provider write; the independent
readback must match the exact message, App, private Chat and complete text.
Restart recovers an existing locator by reading it. A create without a returned
locator remains unconfirmed and is never blindly repeated; only a proven
pre-spawn failure permits up to three bounded attempts. Oversized complete
notices fail visibly instead of silently truncating decision terms.

The setting and content-free pending/unconfirmed/failure health are read back
in the same settings panel. Disable remains local even when provider auth is
down, pauses delivery and retains all frozen receipts. Re-enable preserves
those receipts and discovers changes since the previous successful snapshot.

## Scoped project conversations

Local Goal Chat reuses this inbox and return path for members registered in that
Goal, without inheriting the steward's portfolio or runtime profile. See
[steward and project coordination](../../../docs/reference/project-coordination.md)
for the responsibility boundary, receiver readback and remaining execution work.
A project conversation is not a registered coordinator; delivery does not launch
one. Existing manager commands and stored receipts remain compatible.

Inline original-request context accepts up to 32,000 Unicode characters and
98,304 JSON-encoded UTF-8 bytes, replacing the former 20,000-character limit.
The shared typed collaboration owner applies this to steward and project-Chat
handoffs before persistence and delivery. The current request is never silently
truncated; preceding-thread excerpts disclose their own omissions. The byte bound
keeps source text plus the existing brief/identity/instructions within the inbox
reader's 128,000-byte record boundary. Larger material needs an authorized scoped
artifact reference; delivery still grants no execution or publication authority.

## Audience-authorized Goal summaries

An external manager's connection anchor is not its entire portfolio. The local
operator may grant a particular manager audience an explicit list of registered
Goals, independently of the sender-bound context-delegation targets:

```sh
loopx manager-inbox configure-read-scope --channel-id manager.external.0123456789abcdef01234567 --read-goal-id project-a --read-goal-id project-b
loopx manager-inbox configure-read-scope --channel-id manager.external.0123456789abcdef01234567 --read-goal-id project-a --read-goal-id project-b --execute
```

Use the exact channel identity from the existing manager session. The first
command is a read-only configuration preview; `--execute` is a trusted local
operator action, never a manager-generated proposal. Grant only Goal summaries
that may be visible to everyone in that audience. New registered Goals
are not automatically added. Configure with no `--read-goal-id` to revoke the
read scope. Existing installations without a grant retain their connection
scope; removing the field restores that default. Private policy is stored under
`<runtime>/.local/manager-context/policy.json`, in `sources[channel].evidence_goal_ids`.
The live connection must still match; disabled, ambiguous or replaced sessions
cannot use an old grant. Every turn rechecks scope and discards upstream context
when it changes.

The manager now receives a bounded recent-evidence window of Core delivery
receipts instead of a single local calendar day: seven days by default, with an
eight-receipt per-day and 48-receipt per-Goal bound, starting at local midnight
and ending at collection time. `evidence_window` states the window bounds, the
limits, per-day matched counts, and included versus omitted receipts, so a week
question does not silently narrow to today and a wide window cannot grow the
model context without a bound. Within the window each Goal's newest receipt keeps
full `recorded_details` while older receipts are compacted to their recorded
outcome, result class, probe kind and surface; receipts outside the window are
outside coverage. Accounting rows are excluded
before the presentation cap. Completed Todo titles
help explain recorded deliveries; archive coverage and omitted rows are explicit.
Reported outcomes and evidence-bearing receipts remain distinct, and neither
means the referenced artifact was inspected. Manager Lark replies preserve paragraphs,
lists and emphasis through Markdown posts. Structured mentions and posts exceeding
the rich-message request limit retain the existing text path without truncation.

The window is a selected decision, not a discovered fact. It stays at the shipped
seven days unless the operator selects another value with
`LOOPX_MANAGER_EVIDENCE_WINDOW_DAYS` (1..30); the block declares `days`,
`days_source` (`product_default`, `explicit_config` or `explicit_argument`),
`days_env_var`, `days_default`, `days_bounds` and `days_reason`. A missing,
out-of-bounds or unreadable explicit value keeps the shipped default and reports
`explicit_window_out_of_bounds`, so a bad setting can neither widen the prompt
nor answer a narrower window than it declares.

The same block declares the evidence sources as data: the local registry source
plus every SSH host this machine registered for LoopX evidence — a host named by
an `evidence_ssh_hosts` grant on any channel, not every configured SSH alias,
since an operator's `github.com` or personal jump host holds no Core state.
Owner conversations may still read another configured alias on demand by naming
it. Declaring a source never connects to it, and a declared but unread source is
a named coverage gap rather than evidence of no progress. Reading remote rows
still requires the remote read path below.

### Manager-directed Core inspection

The Codex Chat manager defaults to Astra with high reasoning effort (explicit
model/effort environment overrides remain supported). It receives a compact
authorized Goal directory, then uses
`loopx_manager_read` to choose registered Agent, portfolio, current Todo and recent delivery reads.
The packaged `loopx-manager` skill is installed in its dedicated workspace and
included in its operating instructions alongside the repository-maintained
companion specifications (`templates/REPORTING.md` and `templates/FOLLOWTHROUGH.md`,
plus `templates/SESSION_REPORTING.md` as the default single-Goal session report
specification; local owner edits without managed markers are preserved across
refreshes). This reuses Core providers and the
existing manager-context delegation contract; it does not create another source
of progress or expose a general shell.

Agent discovery uses `view=agents`, optionally `query`, `goal_id`, `offset`,
`limit` and `include_stopped`. It searches the complete permitted registration
inventory before paging, independently of the bounded progress snapshot and
sender-bound delegation targets. Owner-local steward conversations default to
all local registered Goals; project conversations remain within their Goal;
external audiences retain their exact Goal read grants. No new grants are made.
Search is a case-insensitive text match on identity and declared responsibility;
omit the query to browse when wording differs. Profiles are data. Changed registry revisions must not be merged as a single
snapshot across pages.

Rows distinguish registration and declared responsibility from `context_delivery`
(`allowed`, `not_granted`, `not_checked`, `goal_stopped`, `activation_unknown`).
A missing delivery grant is a configuration gap,
not a missing Agent; delivery still rechecks the existing authority. Stopped
identities are available with `include_stopped=true` for historical questions.
Unreadable/ambiguous inventory remains unknown, not an empty successful search.

Each included row also exposes `host_surfaces` (the sorted public-safe host
surface kinds bound in that Goal, without thread addresses) and
`registered_host_binding`: the existing binding
owner's `outcome`, `candidate_count`, `address_shared` and `scope` for that Goal.
The page does not expose host addresses or read host stores; `view=agent_route`
remains the exact-identity, current-observation path (which also reports
`execution_identity` from the selected Codex rollout's latest recorded Turn
when available, without reading mutable store preferences).

Repeated role names alone do not require an owner question. Resolve the subject,
project, purpose and destination before matching a role alias or Agent id.
Compare plausible recipients by conversation, current work and responsibilities;
when the user refers to recent research, inspect relevant recent deliveries.
A previous send proves delivery, not subject ownership: recheck a challenged
route rather than preserving an earlier mistake. Explicit identity corrections
take precedence; binding metadata cannot override them or a grant. Preserve both
Goal and Agent identity. Correcting delivery does not retract an old misroute:
reuse verified receipts and send only a still-needed bounded ownership correction
through the existing path. Never claim cancellation or adoption from delivery.
Forwarded requests retain their original speaker/addressee
in the existing collaboration brief rather than redefining every “you” as the
receiver. Clarify only competing interpretations that still change the action.

The same query is available through the CLI and registered SSH evidence sources:

```sh
loopx --format json goal-portfolio --manager-view agents --query review --limit 8
loopx --format json goal-portfolio --manager-view agents --goal-id research --offset 8
```

Select `source_id` through `view=sources` for remote discovery. It requires the
updated remote CLI; older or unavailable hosts return the existing typed source
gap. Remote export does not attest local-channel delivery permission. Frontend
and Lark Codex conversations share the existing dynamic tool and evidence event
path; this does not add a visible settings control or launch workers. Prompt-only
adapters still have no interactive discovery tool. Live multi-worker adoption and
original-conversation completion require separate qualification.

Local owner managers read all registered Goals by default. A bounded Turn index
is a summary, not an authorization list: on-demand Todo, delivery, Agent and
portfolio reads use the current audience scope. Portfolio pagination selects the
permitted registry page before collecting evidence, including Goals registered
after the initial Turn. Goal conversations remain confined to their selected
Goal; external conversations are rechecked before and after each read.

New manager connections created in Settings → Lark default to **All registered
Goals, including new ones**. This applies to the connection's authorized audience,
including its group members. Existing connections retain their selected read
scope. Edit the existing connection's **Goal evidence access** to opt into the
live registered inventory or return to its selected scope. The UI reads back the
actual policy and preserves failures; changing this read setting does not grant
worker execution, publishing, context delivery or SSH access.

The same policy is available through the existing trusted-local CLI. Omitted
`--read-goal-scope` preserves the selected-list behavior of existing scripts;
an empty selected list revokes the read grant. Old lists are not automatically
widened during installation.

```sh
loopx manager-inbox configure-read-scope --channel-id manager.external.0123456789abcdef01234567 --read-goal-scope all_registered --execute
loopx manager-inbox configure-read-scope --channel-id manager.external.0123456789abcdef01234567 --read-goal-scope selected --read-goal-id project-a --execute
```

Routine inspection excludes Goals explicitly stopped in Core, before status
collection and detail reads. Coverage reports how many were skipped. Stale or
unknown progress remains eligible. An explicit historical question can discover
stopped identities using the portfolio tool and then read the selected Goal.

Each read checks the current audience grant before and after provider access,
returns source revisions and pagination, and records a `manager.evidence_read`
receipt. Unavailable sources and oversized rows remain explicit unknowns. The
dated delivery read stays inside the declared bounded window; arbitrary artifact
paths and external links are not fetched. Non-Codex adapters receive the same
windowed projection without the interactive inspection tools until they
implement an equivalent tool contract.

Manager context version 17 (project context version 2) starts a fresh upstream session for older manager
contexts. The logical Chat session and its receipts remain intact. Runtime support
uses the Codex app-server dynamic tool protocol; explicit upstream terminal
errors remain errors and are not retried as part of inspection. The version
change refreshes the operating contract on existing installations;
resuming an old upstream thread would retain its previous instructions.

### Remote evidence sources

The manager discovers SSH aliases through the same host catalog as the frontend
source switcher. `loopx_manager_read view=sources` lists eligible sources; select
`source_id=ssh:<alias>` for portfolio, Todo or delivery reads. Reads execute a
fixed, bounded CLI projection on the selected host, using its global registry,
not local tasks whose titles mention SSH. Source host and Goal ID jointly identify
the evidence; a missing declared execution `host_id` does not erase source provenance.

Owner-local conversations may inspect configured hosts on demand. External
conversations require a persistent, exact host/Goal read grant from the local
operator, in addition to their live connection authorization:

```sh
loopx manager-inbox configure-ssh-read-scope --channel-id manager.external.0123456789abcdef01234567 --ssh-host research-host --read-goal-id project-a --execute
```

Omit `--execute` for a preview; pass no Goals to revoke that host. This grants
summary reads only, not delegation, shell commands or remote writes. Changed
grants invalidate upstream manager context; revocation during a read discards
the result. No remote connections occur merely to list sources. Offline hosts,
older unsupported remote runtimes and missing Goals remain explicit unknowns.

The remote CLI uses `goal-portfolio --manager-view portfolio|todos|deliveries`
and the same Core readers as the local manager. Pagination remains explicit.
Delivery reads support `days=1..90` so latest known historical outcomes can be
explained alongside fresh current Todos without pretending stale execution is
current. Both hosts need the updated LoopX runtime.

`remote_read` states how the declared sources reach the model. An interactive
endpoint keeps the on-demand path above (`on_demand_tool`) and pays no source
latency. A prompt-only steward segment has no read tool, so the Turn owner reads
the registered sources for it (`inline_in_prompt`) and adds a
`manager_remote_evidence_v0` block:

- one dial per Turn, at most two hosts, nine seconds per host inside a ten-second
  Turn budget, eight portfolio rows per host; a source outside that budget is
  `deferred_budget` with its last successful read, not a silent omission;
- a fresh cached read (`ttl_seconds`, ten minutes) is reused instead of dialling
  again, so a warm channel adds no per-Turn latency;
- every source carries a typed status and freshness: `read` or `cached` with
  `read_at` and `age_seconds`, `unavailable` with its reason, last successful
  read and `coverage_effect`, `not_configured` for alias drift;
- a failed read keeps the last successful rows only as
  `source_freshness: "stale"` with `remote_source_rows_are_stale` in
  `limitations`, so stale remote state is never presented as current progress and
  a failure is never read as no progress;
- the interactive point-read path applies the same rule to a failed portfolio
  read: `last_success_at`, the cached window and `stale_portfolio_rows` remain
  visible beside the typed failure, while `rows` stays empty so stale evidence
  cannot be mistaken for the requested current page;
- cache entries are keyed by host, window and the exact grant scope, so a changed
  grant or window re-reads instead of answering from a narrower cached read.
- the declaration and the read use the same SSH configuration, so one packet
  cannot call a host unconfigured and read it in the same Turn.

## A delegation returns automatically

The default interaction is one exchange: initial delivery receipt, receiving
Agent assessment/work, then an audience-ready conclusion back in the original
conversation. Status queries are optional inspection, not the completion path.
The receiving Agent still owns relevance and priority; normal context delivery
never changes its Todos or interrupts its current work.

`manager-inbox read` records the first provision of context to the receiver.
Each response returns at most 20 pending requests and now includes `next_cursor`.
When `has_more` is true, pass that cursor to read later requests without first
concluding the earlier ones:

```sh
loopx manager-inbox read --goal-id research --agent-id worker --cursor <next_cursor>
```

Use the same registry, runtime root, Goal and Agent for every page. The scoped
MCP equivalent is `read_context(cursor=<next_cursor>)`; a call without arguments
still reads the first page. A cursor survives process restart and removal or
completion of its anchor request. It is a navigation position, not a grant.
When resuming from a known request identity, use `read_context(request_id=<id>)`
or the CLI's `read --request-id <id>`. The same receiver scope checks apply.
This returns the selected request and its current receipts. Use the request ID
by itself to select an entry.
When the MCP runs inside a managed work Turn, the host-bound Turn identity is
used for result delivery and is never accepted from model tool arguments.
Each call checks current registration and records reads only for returned requests.
`next_cursor: null` ends this scan, not the outstanding work. Pages are live,
ordered by request id; restart without a cursor to find new requests sorted
before the last position. Peer results retain their separate consumption flow
and are not paginated by this cursor. `status --offset/--limit` remains separate.

Large Markdown Inbox responses open with a reference to a private capture.
The generated native context configuration declares
`LOOPX_CONTEXT_PAGE_OUTPUT_BYTES=64000` for tools that can retain that size.
The initial Markdown response defaults to 5,000 serialized bytes. Set
`--max-inline-output-bytes 64000` only when the current tool call can deliver
that much output intact. A native shell declaration bounds that request and
sets the budgets for capture readers. Without it, the initial response and
both reader commands use the 5,000-byte limit. In Codex code-mode, use a
22,000-token nested shell result and a 24,000-token outer result for the
64,000-byte profile. Both tool layers can truncate independently. Follow
the capture's byte cursors and verify coverage before
using the Inbox cursor. If a reader output is truncated, reduce both page
limits and recover the affected range of the same capture.

After `acknowledge`, the request remains visible until the answer obligation is
resolved. `pending.items` describes the current reply obligation: an ordinary
conclusion resolves it, while an explicitly reported remainder keeps it open.
Neither case certifies fulfillment of the user's requirements. The unfinished agenda
keeps undelivered conclusions visible, and keeps peer work until the requester
explicitly consumes the current result. The worker uses `link` for canonical Todo/evidence lineage
and `report` to publish the answer intended for the original audience:

```sh
loopx manager-inbox acknowledge --goal-id research --agent-id worker \
  --request-id <id> --decision adopt --reason 'Private reasoning about the plan.'
loopx manager-inbox link --goal-id research --agent-id worker \
  --request-id <id> --related-todo-id <core-todo-id> --evidence-id sha256:<digest>
loopx manager-inbox report --goal-id research --agent-id worker \
  --request-id <id> --phase conclusion --reply-text 'What was assessed or changed, what was validated, and what remains.'
```

For a verified bound-owner App request, explicitly attach a file from the
registered Goal workspace with the same result publication:

```sh
loopx manager-inbox report --goal-id research --agent-id worker \
  --request-id <id> --reply-text 'The report is attached.' \
  --attachment-ref reports/result.pdf
```

Scoped MCP workers use `return_result(..., attachment_refs=["reports/result.pdf"])`.
Repeat the CLI flag for additional files: at most four, each nonempty and at most
30 MiB, at most 60 MiB together. Paths must be relative, without symlink components;
the host requires POSIX no-follow directory opens. An explicitly registered
canonical project alias may supply the working copy; arbitrary working directories
cannot replace the Goal workspace. Publication snapshots the bytes and binds name,
relative ref, size and SHA-256 into the immutable result identity. Editing the
workspace later does not change a queued file. Use a new stable update id for a
changed artifact, rather than replacing an already committed result.

The Lark return includes the authored Markdown and an attachment zone in one reply
to the original private conversation. Upload, message delivery and downloaded-byte
verification are separate facts. A failed verification preserves the sent-message
locator; restart reads that message and never resends it or reconstructs missing
resource records with a new upload. Missing upload scope, changed authority or
unsupported transport remains an explicit delivery gap. A path mentioned only in
text is not an attachment. This slice does not qualify local-Web file presentation,
group disclosure, cross-host transfer or inline video playback. Installed live
provider qualification remains separate from the synthetic transport regressions.

Oversized Markdown results stay rich posts. The Lark presentation splitter counts
UTF-8 bytes of the serialized provider request, including escaped JSON, numbering
and attachments, against the documented 30 KB post bound (30,000 bytes as a
conservative local interpretation). It keeps the complete
body across ordered parts without a fixed part-count cap or a plain-text fallback;
code fences and table column headers continue across oversized blocks. The
existing private Lark part-delivery journal retains the frozen plan and each
provider locator. Recovery verifies known writes before continuing never-sent
parts; unknown writes, changed intent or lost locators cannot be blindly resent.
Attachments remain on the last concrete post. The adapter marks a composite
delivery complete only after every part and required attachment readback succeeds.
An atomic link or table row that cannot fit one post remains an explicit delivery
failure; it is never silently truncated or sent as plain text.
Historical single-text receipts remain verify-only compatibility. Intentional
text and identity-verified mention delivery keep their existing contracts.

Before downgrading to an older runtime that does not understand result files,
pause the reply pump while any file-bearing result remains pending; an old
text-only reader cannot certify attachment delivery. Retain the result snapshots
and resource records for recovery by a compatible runtime.

Each CLI/MCP read includes the recorded receiver decision and fresh Core work
from explicit request links. `receiver_followthrough` separates assessment,
accepted work, owed answers and unavailable evidence; it is advice, not a priority
override. Scoped MCP workers use `link_work` to reuse their current Todo or opaque
evidence IDs. An unrelated busy worker establishes no request progress, and a
short answer needs no manufactured Todo. See the [shared collaboration boundary](../../control_plane/collaboration/README.md).

CLI and MCP inbox reads reuse the shared conversation answer guidance: report text can return
verbatim to the requester's conversation, so answer the original request at a
proportionate depth. Routine execution bookkeeping belongs in the existing
evidence records; requested detail and material gaps remain in the answer.
This is authoring guidance.

For a legacy v1 request, `manager-inbox report --request-revision 1` is equivalent
to omitting the revision. It publishes the receiver's original result without
creating request-control state or granting correction authority; other explicit
revisions are rejected. An `--update-id` still requires an initial conclusion.
This compatibility does not replay an earlier failed command or relax original
delivery proof, audience, immutable-result or unknown-effect checks.

For longer work, `--phase decision` optionally returns a meaningful intermediate
update. A ready conclusion supersedes an unsent intermediate update. Do not send
one notification per poll, quote private deliberation, or claim an implementation
request finished merely because a plan exists. A research-direction request can
conclude with the adopted/rejected planning decision; deferred or blocked work
must explain the concrete condition and next action. Completion of this exchange
is separate from completion of the receiving Goal.

A partial conclusion can return a useful result while explicitly retaining work
on this request. Use the existing result publication, without creating a Todo:

```sh
loopx manager-inbox report --goal-id research --agent-id worker \
  --request-id <id> --reply-text 'The implementation is ready; installed validation remains.' \
  --remaining-work 'Validate the repair in the isolated installed package.' \
  --resume-when 'The isolated package is available to the receiving Agent.'
```

MCP uses `return_result(..., remaining_work={"summary": "...", "resume_when": "..."})`.
Both fields are required, each at most 600 Unicode characters; the rendered reply
still fits the existing 20,000-character budget. They belong to the receiver's
immutable result for its exact request revision. They do not transfer ownership,
schedule execution or create a second completion state. The receiver retains the
remainder under its existing authority; linked Todo status cannot resolve it.
`resume_when` here describes a condition, unlike a typed Todo scheduler rule.

For external manager conversations, the first partial conclusion on each request
revision is sent. Later routine observations are retained with their full text
and remaining work. The sender sees `progress_recorded`. After the predecessor
is confirmed, the notification is marked `superseded` without a send or delivery
claim. Use `--owner-event conclusion_changed` for a material change or
`--owner-event decision_required` for a new owner decision. Managed and MCP
callers set the same value in `remaining_work.owner_event`. Attachments,
repository submissions, patch handoffs and final answers retain their delivery
path. Peer results and existing queued publications keep their original behavior.

外部管家对话按委托版本发送首次阶段结论。后续常规验证记录保留在收件箱，
不逐条提醒。实质结论改变时使用 `--owner-event conclusion_changed`，出现新的
用户决策时使用 `--owner-event decision_required`。托管和 MCP 调用填写
`remaining_work.owner_event`。已记录不代表已送达，最终答复仍须回传。

The pending Inbox, Turn agenda and App delegation reader retain this request
after the partial reply is delivered or consumed. The original conversation and
provider reply also show the remainder and continuation condition. Queued replies
remain distinct from delivered ones. A peer can consume the partial result once
and still await the final result. Other requests sharing the same Todo retain
their independent scope. Source correction and cancellation keep their existing
request-control rules; an old revision's remainder cannot settle a newer request.

When the remaining scope is actually resolved, append a conclusion using a stable
`--update-id` and omit `--remaining-work`/`--resume-when`. This resolves the reply
obligation after normal return processing, not independent acceptance. Retry with
the same text and remainder: changing either under a committed result key is a
conflict. Valid unmarked legacy results retain their ordinary reply state and
unknown fulfillment qualification; unreadable or conflicting result chains stay
unavailable. This path does not batch-close old work.

The manager's scoped `view=handoffs` reader joins each audience-checked page to
that same native Inbox readback. `inbox_state` and `remaining_work` describe the
latest request revision; `agenda` retains its existing continuation or return
delivery obligation. A delivered `return_replies[].phase=conclusion` is only a
transport observation: it may carry a remainder, and a later reply may still be
queued. Never clear a request merely because any historical conclusion was
delivered. An unavailable/conflicting result chain retains a `recover_evidence`
agenda and marks the page unknown. A null agenda means no outstanding obligation
in these receipts, not verified business completion or a substantive answer to
every original question. The read is side-effect-free: it neither consumes a
result nor records a receiver read, schedules work, or retries a send.

Before rolling back to a reader without remainder support, stop new partial
publications and reconcile the retained result chains with the compatible
reader. Do not rewrite their receipts or treat an older reader's empty queue as
fulfilled work. No installation, host wake or permission change is implied.
普通短答仍可直接返回，无需创建任务；阶段结果保留原负责人和具体续接条件，
不能用 Todo done、回传或送达替代原要求的验收。

If a returned blocker or draft is followed by a materially changed fact, append
a conclusion with a stable `--update-id`; do not replace the first conclusion or
create another request merely to return its result:

```sh
loopx manager-inbox report --goal-id research --agent-id worker \
  --request-id <id> --update-id review-complete \
  --reply-text 'Review completed; the revised artifact is ready.'
```

Retry the same update with the same id and text. Each update has its own
`result_key`, retains the original audience and authority checks, and arrives
after verified delivery of the preceding result. Unknown delivery blocks later
sends rather than allowing them to overtake it. After the bound tool supplies
an update, use its acknowledgement command with the exact `--result-key` or
call `consume_peer_result` with that key and the result's `read_token` when
supplied. `accepted` and `rejected` consume it.
`deferred` records the review but keeps it visible on the next Turn. Consuming
the first result does not consume later updates. MCP callers use the corresponding
`return_result(update_id=...)` and
`consume_peer_result(disposition=..., result_key=..., read_token=...)`; the MCP host binds the
current Turn identity and does not expose it as a model-selected argument.
Full texts stay in immutable receipts;
the typed publication planner receives identities and content digests.

The Chat server hosts a cheap local receipt pump (no model calls and no Codex
automation). It appends a deduplicated follow-up to the original transcript;
the open frontend picks it up automatically. For Lark it reuses the current
binding, captured source Inbox, provider preview, idempotency key and readback.
It waits until the initial reply is acknowledged, revalidates authority before
sending, and never retargets a closed/replaced conversation. An offline transport
retries the persisted answer rather than rerunning the worker. Ambiguous external
writes remain `verification_required` and are not blindly resent.

When a Lark route specifies main-chat or thread placement, the provider readback
checks that placement with the saved message ID and content. A main-chat result
uses a fresh message ID in the original chat with no parent or child position.
For a thread reply, LoopX also reads the original provider record for the saved
message ID. The direct parent must match the original source message, and any
reported root and thread IDs must agree with the recorded route. Incomplete
placement keeps the locator available for another read. A proven conflict leaves
the result explicitly unverified.

For a single-message Steward return to a Lark group, the sender verifies the
App before dispatch. The delivery checkpoint records that App and any verified
bot open ID alongside the original provider locator. Readback checks that the
active identity and the message author match the recorded evidence. A withdrawn
message or a confirmed author conflict stays explicitly unverified. If an older
incomplete receipt lacks the original publisher, LoopX retains its locator for
reconciliation.

Core-bound private stewards use their existing independently verified App/owner
binding and original admitted source, without requiring a legacy Goal-channel
binding. Sending and saved-attempt verification both revalidate the steward
context, portfolio scope, source sender and canonical Session/Turn correlation.
An opaque native request reference resolves its provider message only through
those original correlation records; it is never used as a provider message id.
Revocation or changed provenance blocks the return; a later conversation cannot
receive it. The same Inbox and manager-context receipt owners handle delivery
and recovery; ordinary private replies and legacy Goal-channel routes retain
their existing behavior.
When Chat storage and the coordination runtime are separate, original Inbox
ACK lookup, provider preview/send and saved-attempt verification use the Chat
transport's own project root. Grants and result receipts remain in the canonical
coordination runtime; neither root is moved and path containment stays enforced.

When the provider returned a trustworthy message locator before readback failed,
the same background pump persists that private attempt and later performs a
read-only verification. A matching message advances the original delivery to
`delivered` without sending again. When the project registry cannot be read,
the pump retries without changing delivery receipts. A legacy transaction may
not modify a receipt bound to an exact Goal instance. Provider outages retain
`verification_required`; a missing legacy locator, changed intent, missing
message, or verified mismatch becomes `explicit_unverified`. CLI, Manager read,
and Chat expose the same public-safe state and reason without returning the
provider locator. The Lark adapter keeps locator interpretation and provider
readback. The existing `control_plane/collaboration/return_delivery.ts` owner now
performs delivery admission, state transitions, backoff and atomic delivery-receipt
writes for exact-instance and legacy routes. It reuses the request, result and
Goal-lifetime owners. Python observes original Chat/authority facts, holds the
existing Host fences and invokes the actual transcript/provider adapters.

The obsolete Python exact/legacy delivery coordinators and attempt-normalization
RPC are removed. The shared transaction accepts bounded scan hints, rechecks each
selected receipt under its mutation lock, and uses source/revision and exact
admission-token fences before persistence. Attempt-aware providers persist their
acceptance checkpoint before verification continues; it is not deferred to a final callback.
The same stored request/result/route identities and public delivery readback remain.
This retires this delivery orchestration family, not Inbox acceptance, source grants,
all Python IO or installed/live-provider qualification.

Unclassified readback exceptions retain the saved attempt and retry with backoff;
their wording never establishes revoked authority or a missing route. Adapters
must raise `ReturnResolutionBlocked` with an exact typed resolution reason for
those permanent failures. This replaces the old exception-substring fallback.
A successful later readback updates the same App transcript receipt without
another model turn or external send. Actual live grant checks still precede it.

New handoffs persist their exact original return route. Legacy requests remain
queryable; a receiver can explicitly report one only when its exact persisted
Chat receipt uniquely recovers the route. Historical timestamps stay unknown.
Replies are immutable and additive, separate from private decision reasons and
Core progress. Query `manager-inbox status` or `loopx_manager_read view=handoffs`
for delivery diagnostics. These queries are not required from the user.

### Restore a Steward return after a runtime rollback

For an ordinary Lark Steward return with a captured Lark source and no attached
files, publishing a new result first opens a private recovery record. Each
delivery transition commits there before updating the runtime's Inbox receipt.
The record binds the request and result key to the original publication and
route. It retains the verified provider receipt and locator when available.
Replaying the publication reuses the existing record.

The local service uses `$XDG_STATE_HOME/loopx/return-witnesses`. The fallback
is `%LOCALAPPDATA%/loopx/return-witnesses` on Windows and
`~/.local/state/loopx/return-witnesses` elsewhere. Set `LOOPX_RETURN_WITNESS_DIR`
to an absolute private directory on storage retained across restoration of the
runtime. The publishing and sending processes must resolve the same store.
Access to the private records includes access to provider locators. Keep the
store through the lifetime of all restorable runtime backups and pending
returns. Removing an enrolled record leaves the return pending reconciliation.

After restoring a runtime, the return pump checks the current authority and
original publication before repairing the Inbox receipt. A verified receipt
can restore the recorded delivery. A saved locator can be read back. A
confirmed zero-effect refusal can proceed through normal admission with the
original key. Ambiguous writes, conflicting revisions and missing evidence
remain visible through the reconciliation query. An enrolled return whose
recovery store was unavailable becomes eligible for another check after five
minutes. Historical queued Lark results without enrollment or a provider locator
require operator review.
Historical verified deliveries and recoverable locators retain their existing
read paths.

The single-text recovery tests exercise a restart on one host with the
independent store intact. Reverting both stores can erase the evidence of a
remote write. Keep prior-version senders stopped during a rollback. Verification
of a full-state backup creates an inert inspection copy.

### Take over a return before its first provider write

An enrolled ordinary Lark return can use a sender that checkpoints before its
first possible provider effect. Core records that protocol with the exact
admission in the detached recovery record. The sender checkpoints before a
single provider call or before the part-delivery flow can send a part or a
stall notice.

When a worker exits during admission or preview, a qualified worker can take
over at the 60-second deadline. Core rechecks the original result and grant,
verifies the untouched admission in the retained record, and issues a new
token and revision. Delayed callbacks using the original generation are
rejected. A worker without that protocol leaves the reservation available for
a qualified worker.

Admissions without a recorded protocol and dispatched attempts without a
locator stay unverified. A saved locator follows the existing readback path.
This recovery covers the ordinary external route. Steward-bound providers and
attachment uploads have separate delivery paths.

### Find returns that still need reconciliation

From the local owner CLI, run the following with the registered receiving Goal
and Agent. Use the escalation age agreed for that route. Omitting it leaves
the escalation decision unknown.

```sh
loopx manager-inbox reconciliation --goal-id research --agent-id worker --escalate-after-seconds 3600
```

The report counts unresolved return effects across the current receiver's
Inbox before paging. Each row identifies a request and result key. A row
marked `automatic_check` is still eligible for the delivery pump to inspect.
A row marked `manual` needs operator review. For a valid provider attempt
the report includes the intent and receipt digests and whether a locator
exists. The provider locator and message body stay in private storage.

When an unresolved return holds later queued conclusions in the same readable
publication chain, its row includes `blocked_update_count`. This count describes
the impact of reconciling that return. `open_count` still counts unresolved
delivery effects. A missing or unreadable link ends the verified chain.

`unverified_since` records the first possible dispatch or observed uncertainty
in the current unresolved episode. Historical cases can have an unknown start.
`age_seconds` is also unknown if the observation clock predates the start.
`oldest_known_age_seconds` covers dated cases. Check `unknown_age_count` and
`unreadable_requests` alongside it. The threshold marks cases due for
escalation in this report. Reading it has no delivery or notification effects.

Use `--offset` with `next_offset` to continue, or `--request-id` for one
request. Each invocation observes current local receipts. A changing inbox
can change page membership. Independent receiver records are needed to
establish what the provider actually delivered.

## Semantic delegation and peer review

Shared request/decision/result storage now lives in the
[Agent-neutral collaboration boundary](../../control_plane/collaboration/README.md).
The manager is one ingress/egress adapter; managed workers use the same request
contract and may themselves coordinate peers or another coordinator. Registration,
execution binding and admission retain their existing owners. Historical CLI and
record addresses remain compatible.

Run the [three-Agent allocation demo](../../../examples/collaboration-delivery/README.md)
for real managed workers, two independent review rounds and owner correction.
The guide includes Chinese operating instructions.

A manager may attach a `collaboration_brief_v0` to its existing
`context_handoff={goal_id,agent_id,brief}` response. The host keeps the original
owner message unchanged alongside the brief. The brief carries the purpose,
relevant conversation and corrections, constraints, input references, acceptance
criteria and expected return. It is model-authored context, not a confirmed
Goal amendment or additional authority. The owner-local conversation displays
this brief and live receiver/return facts in place. Compatible requests without
a brief retain their existing shape and identity. A changed brief under the same
ingress identity is a conflict, not a second delegation.

Generated receiver guidance is delivery metadata, separate from that request
content. Updating it in a release must not reject an otherwise identical saved
request. Replay retains the original entry bytes, guidance, assessment and
return history; message, brief and recipient identity conflicts still fail.

The shared Chat handoff acknowledgment preserves the current audience-processed
answer, including its Markdown, and appends receipt-backed delivery and execution
status. It does not repeat the full brief or historical context after a substantive
answer. A missing or blank answer uses the short user-facing preview:
the exact recipient Agent, purpose, a bulleted result checklist (up to three
items), execution boundaries (up to two items), and the return requirement.
Each item has a visible text bound; omitted list items are counted. Selection
evidence, historical context and internal operation identities stay in the full
brief and diagnostic readback rather than flooding the ordinary conversation.
The complete normalized brief is delivered unchanged, including every context,
constraint and acceptance item. This is a presentation default change, not a
lossy receiver handoff or a new public-safe projection.

The acknowledgment distinguishes inbox delivery from governed execution
submission. Delivery alone leaves receiver execution unverified; even a refused
sender-side launch cannot prove that the receiver has not independently started.
Model-authored prose cannot override those facts. This applies to the shared App,
Goal and Lark handoff path; grants, dispatch, request identity and the automatic
result-return path keep their existing owners.

The packaged Chat [before](../../../docs/assets/handoff-ack/before.png) and
[compact preview](../../../docs/assets/handoff-ack/after.png) views use a
synthetic request and production context delivery, with a scripted model-protocol
host. They demonstrate presentation and receipt handling, not real-model routing
or receiver execution.

Registered workers can ask another worker of the **same Goal on the same host**
for help or independent review:

```sh
loopx manager-inbox request --goal-id allocation --agent-id builder \
  --peer-agent-id reviewer --operation-id review-round-1 \
  --brief-file review.json --parent-request-id <received-request-id>
```

If an exact Codex task link resolves to an Agent of another Goal, this command
returns `error_code=peer_request_same_goal_required` and
`host_delivery.status=not_attempted`; it does not write an Inbox entry. Use an
authorized host task-message operation for that exact task and require its
submission receipt. The receiving task may process the message when its next
Turn starts. Do not register either Agent to the other Goal solely to bypass
this boundary: a cross-Goal message carries coordination context, not Goal
authority, priority, lease or write scope.

For a name registered locally, only an unambiguous exact binding to that same
Agent in a different Goal receives this scoped refusal. Unknown, malformed,
ambiguous, mismatched-Agent or mismatched-host links retain their route error.

To inspect an original source by its saved request identity, including a concluded
request, use the same registered Goal and receiving Agent:

```sh
loopx manager-inbox read --goal-id allocation --agent-id builder --request-id <received-request-id>
```

`--request-id` now selects that exact request instead of being silently ignored.
It retains the full current brief, original ancestry and typed receipt state;
reading a conclusion does not reopen its work or repeat its result. The read
records only that request's receipt and does not deliver unrelated peer results.
An unknown identity, another recipient or Goal lifetime fails without falling
back to a pending page. Exact reads cannot use inbox cursors. Omit the option for
the existing paged pending inbox, peer results and operation handoffs. These are
trusted local inspection commands, not new source grants or execution authority.
App/project dispatch, receiver adoption and original-conversation return retain
their separate existing entrypoints and acceptance.

In App and Goal conversations, the existing read tools expose the same bounded
local observation without shell access: search `view=agents`, then read
`{"view":"agent_route","goal_id":"allocation","agent_id":"reviewer"}` through
`loopx_manager_read` or the Goal-scoped `loopx_context_read`. Optional
`thread_link` carries an exact user-selected task link when bindings remain
ambiguous. Audience scope is checked before and after the observation. Remote
sources return `remote_agent_route_not_supported`; they cannot fall back to a
local host. Ordinary inventory reads do not perform host observation.
Missing, unreadable or malformed registration sources remain
`agent_inventory_unavailable` with `unknown=true`, including source loss during
host observation. Restore the same source and retry; only a complete source can
establish `peer_not_registered`. Read failure grants no identity or effect authority.

The reader reuses the shared TypeScript route selector and read-only host
adapter. A resolved locator still reports `host_delivery=not_attempted` and
`authority=locator_only`: it does not prove executor availability, adoption,
or grant permission to message, stop or replace an Agent.

When the intended recipient is an existing Codex host task, resolve that peer
before substituting a temporary child. First inspect `agent-directory` for the
named Agent and its candidate count. Use
`loopx resolve-peer-route --goal-id allocation --agent-id reviewer` for an
observed local route. Archived history permits a unique readable route without
a task link; missing or unknown alternatives preserve ambiguity. If the result
is still ambiguous, supply the exact user-selected task link with
`--thread-link codex://threads/<id>`; never choose
the last binding by order or recency. Then record the request with
`manager-inbox request ... --require-host-route --peer-thread-link
codex://threads/<id>`. The result contains the same stable request id and a
`host_delivery` notification targeted to that task. An authorized host tool
must verify its own target/profile and submit that notification. The CLI has
not sent it: `host_delivery.status=not_attempted` is deliberate. After a lost
host response, inspect the target before resending; an Inbox replay only
deduplicates the stored request. The receiver's read, adoption and report are
separate readback steps, as below. If the route is unavailable or unauthorized,
keep the intended peer and report the specific gap.

An example `review.json`:

```json
{
  "schema_version": "collaboration_brief_v0",
  "purpose": "Independently review the allocation plan",
  "context": "The owner rejected proportional rounding and requires an exact optimum.",
  "constraints": ["Do not place orders", "Use integer cents"],
  "inputs": [{"ref": "outputs/plan.json", "description": "Candidate allocation"}],
  "acceptance": ["Check budget, shared stock, region capacity and zero demand"],
  "return_requirement": "Return concrete findings and the checks actually performed"
}
```

The brief is bounded to 16,000 UTF-8 bytes. Input references are relative
workspace files, with an optional exact `sha256` digest. Deliver artifacts into
the receiver's worktree through the project's existing Git/artifact workflow;
the request itself does not transfer files. `read` reports `available`,
`changed`, `unavailable`, `outside_workspace` or `too_large` for each input,
with the actual digest when readable. It uses the receiver's current worktree
only when the existing Git common-directory resolver proves that it belongs to
the registered Goal; otherwise it uses the Goal workspace. A digest/readiness
check is not proof that the Agent understood the material. Files above 4 MiB
remain explicitly unchecked.

For a request received from an external conversation, peer consultation uses
the original source's current sender and recipient grants. Both the current
requester and the peer, including intermediate recipients, must still be
authorized for that source. Each further hop rechecks the original ingress and
return route; a parent peer request is not an authorization bypass. A missing
grant names the blocked recipient without recording a request. This replaces
the previous blanket refusal of external-source peer forwarding, without
granting execution, changing priorities or broadening the return audience.

For a **local peer** that adopted the request and linked its Todo, the
receiver can cite one checked output on the initial conclusion or a specific
update. Use the registered runtime and the completion operation from
`todo result-read`. Select the criterion, relative output name and bare SHA-256
from the matching `goal-acceptance inspect` verification.

```sh
loopx manager-inbox report --goal-id allocation --agent-id reviewer \
  --request-id "$request" --reply-text "Page order checked." \
  --checked-output "$todo" "$operation" order result.json "$digest"
```

The receiver must be the producer. The completion report digest must match
the selected output in a current owner-pinned check for that operation.
The requester sees `checked_output` with that reply, including its relative
name, digest, criterion and check time. No file or verifier command is sent.
Retry with the same selection. Use a new update ID for another version.
A later edit can make the current check stale while the earlier observation
remains readable. An omitted citation leaves the version unknown. Requesters
still decide whether to use the result.

The peer independently acknowledges a request and reports a conclusion
through the same commands as a manager request. The original requester can
inspect it under `peer_returns` in `manager-inbox read`. In a host with the
invocation-bound tools configured, call `read_peer_returns` for the results alone
and supply each result's `read_token` to `consume_peer_result` after evaluating it.
A read records delivery and
leaves the results pending. Follow `next_cursor` as `cursor` in the same Turn to
read later results even when earlier ones are deferred. Omit the cursor to
restart the live scan and discover results added before the previous page
boundary. The full `read_context` response also carries a CLI acknowledgement
command for each exact delivery. In a managed Codex App work Turn, the standard
`manager-inbox read` command carries the guard's Turn ID and uses the prepared
workspace and native context location to verify that admission. A verified read
returns the same acknowledgement command. A command from an earlier Turn
can still preview pending peer results. If the bound inbox reports
`peer_returns.next_cursor`,
pass that value as `--cursor` on the same inbox read to fetch the next peer
result page. The top-level `next_cursor` continues the request list. When the result carries
a `read_token`, that command includes the corresponding `--read-token`:

```sh
loopx manager-inbox acknowledge-return --goal-id allocation --agent-id builder \
  --request-id <peer-request-id> --turn-instance-id <supplied-turn-id> \
  --disposition accepted
```

Use `--disposition deferred` to keep the same result in next-Turn attention.
After acceptance or rejection, only the same disposition from the same Turn
can replay the terminal acknowledgement.
A CLI read without a verified work Turn leaves the result pending.
Consumption does not mark a Todo done or certify peer acceptance. The requester
checks the actual artifact, incorporates or rejects the findings, and reports
the original owner conclusion through its original request. A second review
round uses a new operation id. Repeating an operation recovers the same request;
changing its content or recipient is rejected. Peer replies use the conclusion
phase for results, later updates and explicit blockers.

To find the requests behind a Task, use `manager-inbox status` with
`--goal-id`, the receiving `--agent-id` and one `--related-todo-id`. In a private
owner conversation use `view=handoffs` with `goal_id` and `todo_id` to search
across receivers. Explicit links in the current Goal are matched before paging.
Check `related_todo_id` in the source readback before relying on the filter.
Incomplete coverage or unreadable receipts leave missing matches unknown.
Several requests can share a Task, and one request can link several Tasks,
even after a result was returned. A decision applies only to that result.

In owner-only `manager-inbox status` and `view=handoffs` reads, check each
peer conclusion in `return_replies` for `requester_disposition`. The values
`accepted` and `rejected` describe the requester's decision on that result.
A later update can have a different decision. The field is absent for pending
or deferred returns and when the receipts cannot establish a matching decision.
Keep the decision unknown in those cases. Delivery, the receiver's initial
assessment and independent task validation remain separate facts.

In the local owner's `GET /api/chat/todo/returns` response, a reply can include a
`checked_output` for the selected Task. Its relative file name, digest,
criterion and time describe the original check. The read compares that
observation with the current source. `current` means the same check still
matches. `stale` means its inputs, output or source changed. `unavailable`
means the original check cannot be confirmed, including when a later check
replaced it. An absent citation gives no version information. The read
does not run a validator, consume a reply or change the requester's decision.

Parent lineage preserves the original owner context through peer requests.
External-audience parent requests cannot be forwarded through this owner-local
peer route. Lark's existing direct manager delegation and original-audience
return remain available; the peer workspace and its full context are not
projected into an external conversation. Cross-host file transfer, automatic
worker launch, cancellation/amendment transactions and lease transfer are not
provided by this path.

### Sandboxed managed dsh workers

A dsh `workspace-write` sandbox may read the Goal context but cannot write a
shared Inbox outside its worktree. Keep that sandbox enabled and explicitly
configure the built-in, identity-scoped stdio tools for each worker. The host
starts this command with trusted configuration:

```sh
python -m loopx.collaboration_mcp \
  --registry <registry.json> --runtime-root <runtime-root> \
  --goal-id allocation --agent-id builder --workspace <builder-worktree>
```

For dsh SDK/runtime **0.1.5rc1 / 0.1.5-rc.1**, add this per-worker Cordis patch
and pass it to `loopx turn run-once --host dsh --dsh-cordis <patch.yml>` alongside
the normal governed Turn arguments:

```yaml
- insert:
    - id: loopx-collaboration
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        transport: stdio
        serverName: loopx_collaboration
        command: python
        args:
          - -m
          - loopx.collaboration_mcp
          - --registry
          - <registry.json>
          - --runtime-root
          - <runtime-root>
          - --goal-id
          - allocation
          - --agent-id
          - builder
          - --workspace
          - <builder-worktree>
        failOnStartupError: true
```

Use the Python interpreter with this LoopX checkout/release installed and
absolute configuration paths. Each server exposes `read_context`,
`assess_request`, `link_work`, `request_peer`, `return_result` and `consume_peer_result`.
A managed invocation supplies the current Turn key to the scoped tool process.
Only a bound process also exposes `read_peer_returns`.
Identity and filesystem roots are host-bound. Every call rechecks the
registered actor. The server has no shell, Todo/lease
writer, credential tools or network listener. Installing/configuring it does not
launch another worker or grant access to another Goal. Removing the patch and
restarting the worker disables these tools without deleting pending requests or
replies. The trusted local CLI remains available under its existing host rights.

Minimum readback: call `read_context` from the configured worker and compare its
request id with `manager-inbox status --goal-id allocation --agent-id builder`.
Retain the returned model/runtime version and actual artifact checks when
qualifying a managed journey; successful tool registration is not collaboration
acceptance.
