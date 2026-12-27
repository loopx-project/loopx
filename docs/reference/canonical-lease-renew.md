# Canonical lease acquisition and lifecycle

An already promoted File or SQLite Goal runs `task-lease acquire`, `renew`,
`transfer` and `release` through TS-owned provider transactions. Fresh execution
and expired/ineffective-holder takeover now use the complete canonical head;
previously standalone acquire still entered the fenced legacy file writer.
Unpromoted Goals retain historical lease inventory through the migration reader,
exact release and original receipt recovery. Ordinary `task-lease inspect` requires
canonical authority; it does not select a historical source as current proof. Fresh acquire, renew and transfer require reviewed import and
return `canonical_authority_required` with backup-and-migrate recovery, including
`transfer --transfer-claim`. A provider selector does not promote a Goal or grant
execution authority.

未迁移 Goal 的历史租约由迁移 inventory reader 读取；普通 `task-lease inspect`
要求 canonical authority，不把历史记录当作当前执行证明。精确 release 与原回执恢复
仍可用于清理，均不授予新的执行权限。

> **2.0 cutoff:** the capture-isolation section below records the pre-cutoff
> migration stage, not an available Markdown write route. Retained receipts,
> lease cleanup and pending outbox recovery do not authorize new execution.

For a new execution on an open, eligible Todo with no prior lease:

Omitting `--ttl-seconds` now uses **3 hours (10800 seconds)** instead of
45 minutes for managed `todo claim` and task-lease acquire/renew/transfer.
Explicit values remain bounded to 1..86400 seconds. Upgrading does not extend
existing leases or rewrite receipts. When replaying an older standalone lease
operation, pass its recorded TTL explicitly so the changed default does not
alter the original intent. Renew before expiry or release promptly when work ends: a longer default
also delays recovery from an abandoned holder.

未指定 `--ttl-seconds` 时，默认租约由 45 分钟改为 **3 小时**；显式时长仍为
1..86400 秒。升级不修改已有租约或原操作回执。长任务仍须到期前续租，完成后及时释放。

```bash
loopx --registry registry.json task-lease acquire \
  --goal-id example-goal --todo-id todo_work --owner agent-a \
  --idempotency-key execution-a --expected-version 0 \
  --ttl-seconds 600 --write-scope 'src/**'
```

After expiry or release, inspect the current version and acquire with a new
execution key. An effective lease on the same Todo or on the same verified
physical worktree blocks acquisition. The decision scans retained records and
ignores ineligible holders. Standalone acquisition records explicitly requested
scopes. New managed claims keep the Todo's declared paths in the Todo detail
and acquire without a per-path list.

For an already admitted, unsettled Turn on canonical File/SQLite, the same
Agent can recover an open advancement Todo through ordinary claim/acquire,
then re-enter the original guard with the original Goal/Agent/Todo/Turn
identity. The guard can qualify the new active lease for that Turn: its key
must differ, its version and epoch must advance, and current provider state,
claim ownership, repository and eligibility must all pass. A competing
effective holder still blocks acquisition; old execution proof stays invalid.

This [fenced takeover](../../loopx/control_plane/quota/heartbeat_receipt_identity.ts)
preserves the original admission and lease lineage. It does not inherit old
acceptance: inspect existing effects, validate the result against current
requirements, and follow the returned settlement plan, which settles the
original Turn only once. The [File/SQLite CLI tests](../../tests/control_plane/test_heartbeat_lease_takeover.py)
cover progress, completion, current validation and replay. Cross-Agent and
remote-provider takeover are outside this path. If takeover does not qualify,
follow the guard's scoped execution-loss closeout instead of forcing delivery.
A Turn that has not admitted execution still uses ordinary preparation.

Recovery is separate from live renewal. The [leased CLI Host supervisor](local-delegation.md#use-an-existing-agent-conversation-through-its-shell)
renews while it can prove current execution. Codex App has no integrated
background live-renewal path; the three-hour default and same-Agent recovery
do not provide one.

中文：canonical File/SQLite 中，同一 Agent 可正常领取新租约，再用原
Goal/Agent/Todo/Turn 重入 guard；新 key、递增 version/epoch、当前归属、仓库
和执行资格都须核验，不能覆盖竞争持有人或复活旧 proof。接管保留原准入与代际
来源，按当前要求重新验收已有成果，原轮次只结算一次。跨 Agent、远端 provider
不在此路径内；未获准时遵循 guard 的失权收尾。可信 CLI Host 的存活续租与此
恢复机制不同，Codex App 尚未接入后台自动续租。

## Workspace retirement after a settled wait

For registry-alias Goals on local File and SQLite authority, `refresh-state --settle-turn`
can release the workspace lease for a settled causal wait. The control plane verifies the
original no-spend settlement, the still-pending Todo or Monitor dependency, the
exact lease generation and other unsettled Turns before releasing it. The wait
and its observation clock remain in effect. A fresh guard can admit independent
work in that checkout.

Use the same refresh identity to recover an uncertain retirement result. The
original settlement and the lease operation retain their own receipts. The
refresh result includes `causal_wait_lease_retirement`, and `task-lease inspect`
shows the current lease.

从注册表别名寻址的本地 File 和 SQLite Goal 中，`refresh-state --settle-turn` 会在因果等待结算后
核对原零扣额回执、当前 Todo 或监控依赖、精确租约代际和其他未结回合。符合条件
时退役工作区租约，独立工作可以通过新 guard 在该 checkout 准入。等待和观测
时钟继续生效。退租结果不确定时可沿原 refresh 身份重试，在
`causal_wait_lease_retirement` 和 `task-lease inspect` 读回结果。

## Repository-relative scope identity

New canonical acquisitions freeze the Todo's normalized `task_repository` as
`lease.write_repository`. The lease uses this identity for execution proof
and replay. Different Todos may declare overlapping relative paths.
A verified shared checkout remains exclusive even for disjoint paths.

Scope comparison folds lexical path aliases such as `src//main.ts` and
`src/./main.ts`, while preserving slash and dot members inside glob character
classes. Fresh lease records use this canonical scope set. The original request
spellings remain part of the immutable acquisition identity, so an exact retry
of a retained request recovers its original receipt, including after renewal.
Equivalent strings in an accepted Todo declaration do not require a declaration
revision before atomic claim/acquire.

路径规范化会归并相对路径的词法别名，但保留 glob 字符类中的斜杠、点与字面量右括号。
新租约保存规范范围；原请求的拼写仍参与不可变请求身份，旧请求在升级或续租后按原参数
重试会恢复原回执与当前执行证明。已有 Todo 声明中的等价字符串不会要求用户先重录声明。

Older leases can have an unknown repository identity. Reads and renewals preserve
that value. A fresh acquisition can record the current Todo repository after
the previous lease ends. Malformed frozen identities fail closed.
Renewal, transfer and release preserve the frozen value and historical receipts.
Current execution proof, acquire replay and inspection reject known repository
drift with `lease_repository_divergence`; cleanup still uses exact owner/key/version.
Changing retained work requirements is not a metadata-edit shortcut: the
[owner revision lifecycle](#revising-declared-work-requirements) retires the old
grant atomically and requires a fresh acquisition for subsequent execution.

Lease inspection exposes `lease.write_repository`. An unknown repository is
reported as `unknown`. Same-worktree exclusion requires verified physical
workspace identities. A lease without that identity still fences its own Todo.

### Independent worktree code edits

For edits in an independent Git worktree on a promoted File/SQLite Goal, add
`--write-worktree` to standalone acquisition:

```bash
loopx --registry registry.json task-lease acquire \
  --goal-id example-goal --todo-id todo_work --owner agent-a \
  --idempotency-key worktree-edit-a --ttl-seconds 600 \
  --write-scope 'src/**' --write-worktree "$PWD"
```

The TypeScript entrypoint verifies the caller's Git root, origin against the
Todo's repository, machine identity and filesystem identity. Lease acquisition
enforces Todo execution ownership (`todo_lease_conflict`) and same physical
checkout/worktree exclusivity (`workspace_lease_conflict`); per-path
`write_scope_conflict` blocks and `integration_overlap_advisories` are retired.
Independent worktrees on separate checkouts may execute different Todos
concurrently without blocking on declared path globs, while shared checkouts
are serialized. This selects cooperative code-edit coordination, not a
filesystem access-control mechanism.
It does not authorize changing shared runtime data, Git administration, remote
branches, or merging.

Accepted origin URLs use the same repository identity rules as Todo declarations:
explicit default transport ports (including SSH `:22` and Git `:9418`) do not
create another repository, while nondefault ports remain distinct. Origins with
passwords or unsafe path segments are rejected before lease acquisition.

Known same-checkout aliases and the same Todo retain execution exclusion, even
if retained repository metadata differs for that physical checkout.
Repository mismatch,
redirected paths and a non-worktree root fail closed. Verified machine discovery
currently supports macOS, Linux and Windows; other hosts retain Todo-level
leases. No workspace path or machine identifier is stored directly: only
opaque digests and the existing public repository identity enter the private
authority record.

Regular files within the declared scopes, including direct symlink targets,
must have a single filesystem link. Hard-linked files are rejected even when
all aliases are inside the checkout: writes could otherwise modify another
checkout. This check applies to every entrypoint that observes the worktree,
including explicit `task-lease acquire --write-worktree`, ordinary managed
`todo claim` with automatic worktree discovery and expired-claim recovery
previews. Standalone acquisition returns `invalid_worktree_lease_request`;
claim and recovery retain their existing rejection responses. Replace the
hard link with an independent copy and retry the claim or acquisition. Hard
links outside the declared scopes do not affect admission. The check does not
prevent later filesystem changes.

Renewal preserves this identity. Acquire retries must use the same worktree,
scopes and execution key; an alias resolving to the same worktree is valid.
To change directories or reset workspace identity, release your current
lease with its version and acquire a new execution key with the updated flags.
Other holders in distinct worktrees need not release their grants to admit an
isolated code editor. Existing records and historical receipts are retained;
no foreign ownership, shared-runtime permission or merge authority changes.

When a managed claim identifies one conflicting workspace lease owned by the
claiming Agent, the Codex Host returns a read-only inspection command for that
Todo. The command uses the claim's registry and runtime. A fresh guard from an
independent authorized worktree can admit eligible isolated work while the
original lease stays active.

**Behavior change:** lease conflict checks enforce Todo ownership and same
physical checkout exclusivity (`workspace_lease_conflict`). Per-path
`write_scopes` conflict blocking and `integration_overlap_advisories` have been
retired. The Todo lease still fences the execution instance, exact retries,
renewal and lifecycle writes; path-glob overlap is not a cross-worktree blocker.

## 仓库相对路径的冲突边界

新的 canonical 租约从权威 Todo 的 `task_repository` 冻结
`lease.write_repository`，不接受调用者覆盖，也不从 CLI 当前目录猜测。
同一 Goal 内，租约互斥以 Todo 归属（`todo_lease_conflict`）与同一物理
checkout / Git worktree 独占（`workspace_lease_conflict`）为准，不再按静态路径
glob 重叠阻塞不同 Todo 或跨 worktree 的并发执行。
完整 head 扫描、owner 资格、TTL、generation、CAS 与回执身份保持原规则。
损坏仓库身份拒绝执行，续租、转交和释放保留冻结值与原历史回执；当前执行证明、
领取重放与 `inspect` 拒绝已知仓库漂移（`lease_repository_divergence`）；
清理仍凭精确 owner/key/version，不能借 metadata 编辑替换已有执行契约。

JSON 与 Markdown 读回同一仓库字段或未知状态。这是物理 checkout 与 Todo 级协调，
不作为 OS 级文件系统沙盒，也不是跨 Goal 锁。CLI 与 native provider 检查已覆盖该边界，完整前端/Lark 协作旅程仍需单独交付。

独立 worktree 的 origin URL 与 Todo 声明使用同一仓库身份规则：显式默认端口
（包括 SSH `:22` 和 Git `:9418`）不产生另一个仓库身份，非默认端口仍须匹配。
带密码或不安全路径段的 origin 在获取租约前被拒绝。

### 独立 worktree 的协作代码编辑

在独立 Git worktree 根目录使用上方 `--write-worktree "$PWD"`。TS 入口验证
调用者的仓库、物理目录和主机身份；已确认同一物理 checkout 的冲突仍返回
`workspace_lease_conflict` 并拒绝获取，不同 Git worktree 之间的不同 Todo 可并发获取，
不再生成逐路径 `write_scope_conflict` 或 `integration_overlap_advisories`。
重定向软链接、Git 管理目录和仓库不匹配仍在入口拒绝。
声明范围内的普通文件及直接软链接的目标必须只有一个文件系统链接。
硬链接即使全部位于当前 checkout 内，也会被拒绝，因为原地写入可能同时修改
另一 checkout。这项检查适用于所有观察 worktree 的入口，包括显式
`task-lease acquire --write-worktree`、自动发现工作区的普通托管 `todo claim`
及过期 claim 的恢复预览。独立获取租约返回 `invalid_worktree_lease_request`；
claim 和恢复保留原有的拒绝响应。将硬链接替换为独立副本后重新 claim 或获取租约。
声明范围外的硬链接不影响准入；检查不能阻止获取后的文件系统修改。

这是并发租约模型的行为简化：将写锁收敛回 Todo 归属 + 物理 worktree 独占，
不再要求独立 worktree 为静态 path glob 做跨 checkout 阻塞或生成集成提示列表。
Todo 实例 lease、CAS、TTL、重放、续租及生命周期写入仍按原规则保护；共享运行状态、
远端分支和合并权限不由工作区隔离本身授予。
如需变更目录或切换 worktree，按读回版本释放自己的 lease，再用新的执行 key
重新取得；无需干扰其他 worktree 的持有人。

托管领取确认恰有一个由当前领取 Agent 持有的工作区冲突租约时，Codex Host
提供对应 Todo 的只读检查命令，沿用本次领取的 registry 和 runtime。独立工作可以
在已获授权的 worktree 上通过新的 guard 准入，原租约在此期间继续有效。

## Operate the current lease

Read the current canonical lease and use its owner, execution key and version:

```bash
loopx --registry registry.json task-lease inspect \
  --goal-id example-goal --todo-id todo_work --format json
loopx --registry registry.json task-lease transfer \
  --goal-id example-goal --todo-id todo_work --owner agent-a \
  --idempotency-key execution-a --expected-version 3 \
  --new-owner agent-b --new-idempotency-key execution-b --ttl-seconds 600
loopx --registry registry.json task-lease renew \
  --goal-id example-goal --todo-id todo_work --owner agent-b \
  --idempotency-key execution-b --expected-version 4 --ttl-seconds 600
loopx --registry registry.json task-lease release \
  --goal-id example-goal --todo-id todo_work --owner agent-b \
  --idempotency-key execution-b --expected-version 5
```

The example assumes an active lease at version 3 and an unclaimed Todo or a Todo
already assigned to the eligible receiver. Without `--transfer-claim`, transfer does not reassign the Todo
claim. Neither form overrides an exclusion or widens write scopes. Use the actual readback
versions, not these example numbers.

### Ordinary task operations

Use `todo update` for ordinary owner notes, evidence, priority, pause and resume.
The canonical typed owner prepares current state and performs the authorized
operation in one CAS; do not acquire a lease merely to edit a note. A pause can
retire its current holder's lease atomically with note/evidence. Resume grants no
execution; a new execution still uses this document's explicit lease lifecycle.
See [Todo administrative and nonterminal updates](../project-agent-todo-contract.md#canonical-nonterminal-planning-updates).

An explicit key/version remains a strict generation constraint. LoopX never
silently replaces it, borrows a foreign holder or retries an ambiguous mutation
as new work. Acquire, renew and transfer change execution authority and remain
explicit. Every CLI lease refusal includes a routed `inspection.cli_args` command
to read the actual holder/state/version; JSON and Markdown retain the original
error. Parameter errors additionally explain missing and unsupported flags.
Inspection is read-only and does not authorize the displayed lease's use.

中文：普通本人任务的备注、证据、优先级、暂停和恢复直接使用 `todo update`，无需为改
备注临时领租约。本人暂停可原子退休当前租约，恢复不授予执行。显式 key/version 仍是
严格 generation 约束；不会自动替换、借用他人或把不确定提交作为新工作重试。
领取、续期和转交执行权限仍须明确请求。所有 CLI lease 拒绝都提供带原路由的
`inspection.cli_args`，可直接读取真实持有者、状态和版本；JSON/Markdown 保留原错误，
参数错误另列缺失和冲突参数。读回不是使用凭证的授权。

The synthetic deferred task below uses the same disposable canonical data in
both views. The task detail now offers **Resume task** as its primary operation;
completion proof is kept with completion. These compare source presentations,
not an installed-App upgrade or a claim that a process stopped.

| Previous task detail | Task detail with explicit resume |
| --- | --- |
| ![Deferred task with completion controls](../../deprecated/dashboard/smoke/assets/todo-lifecycle/before-deferred.png) | ![Deferred task with resume controls](../../deprecated/dashboard/smoke/assets/todo-lifecycle/after-deferred.png) |

### Action help and argument recovery

Use `loopx task-lease renew --help` to inspect only that action's options;
all five lease actions support scoped help. Todo `list`, `claim`, `receipt`,
`result-read`, `plan` and `project-markdown` also show scoped help. Parent help
and the other Todo actions retain the full option list. Help reads no Goal or
lease state; conditional requirements and authority checks still apply.

Lease argument errors return `recovery.requires_flags`, `remove_flags` and
`cli_args`. Review the removed flags, supply missing values, then invoke the
returned argument tokens. The repair preserves registry/runtime routing,
caller identities, execution keys and supplied CAS versions. It does not
execute a retry or authorize work. Irrelevant flags that were previously
ignored are now rejected before runtime resolution, including an explicit
zero version on `inspect`. Valid lifecycle requests still use the existing
lease authority: exact idempotent retries may replay their receipt, while new
intent cannot bypass the current version or owner checks.

使用 `loopx task-lease renew --help` 只查看当前动作的选项，五种 lease 动作均支持。
Todo 的 `list`、`claim`、`receipt`、`result-read`、`plan` 和 `project-markdown`
也支持动作专属帮助；父命令与其他 Todo 动作保留完整选项列表。帮助不读取 Goal
或租约状态，条件必填项和权限检查仍然有效。

租约参数错误会返回缺失项 `recovery.requires_flags`、冲突项 `remove_flags`
和重试参数 `cli_args`。先确认删除项、补齐缺失值，再调用这些参数；恢复提示保留
注册表与运行目录路由、调用者身份、执行 key 和已提供的 CAS 版本，不自动重试，
也不授予执行权限。此前被忽略的无关选项现在会在解析运行状态之前被拒绝，包括
`inspect` 上显式提供的零版本。有效请求仍由原租约规则裁决：完全相同的重试可
重放已有回执，新意图不能绕过当前版本或 owner 检查。

## What inspection proves

`task-lease inspect` uses one TS read owner for legacy files and selected
File/SQLite authority. Service-owned PostgreSQL uses the same reader through its
existing identity-fenced factory; the CLI does not gain a PostgreSQL connection
or enable a service deployment. Promoted inspection reads Todo, lease and mode
from one complete provider revision, ignoring stale display and lease files.

`lease.status: active` describes the retained record. The top-level `active`
means its expiry is strictly after the observation clock **and** its current
owner is eligible for the active, open Todo. An archived record cannot revive
execution even when imported history retains `status: open` and a future lease.
Closed, unregistered, excluded and conflicting-claim owners return `active:
false` with the existing `executor_constraint` diagnostic. Rejection precedence
and diagnostic fields share the mutation-admission owner.

An active lease with an invalid expiry now fails with `corrupt_lease`, including
on the legacy route; it no longer looks like an ordinary inactive lease. Missing,
expired and released leases retain their previous successful inactive response.
For legacy storage, TS first checks the retained lease and only asks Python for
a full Todo projection when it is time-active; the final check re-reads the lease
after that projection. Inactive inspection does not parse the work history.
Registration-source receipts and the promotion fence are rechecked after the
read. Source changes trigger at most three host attempts, then an explicit
`authority_source_changed` failure. Selected-provider failures never fall back.

This is a read-only observation, not an execution grant or a lock across later
work. A subsequent registration change, provider commit or expiry can invalidate
it. Mutations must still prove their current owner/key/version and commit under
their existing fences. Inspection does not repair display, renew a lease, change
provider selection or spend quota.

检查由 TS 统一解释两条来源路径：`lease.status` 是保留记录的状态，顶层 `active`
还要求租约未到期、Todo 活跃且未关闭、owner 仍满足注册、排除与认领约束。
归档但仍标为 open 的历史记录不再产生有效执行资格；损坏的 active 到期时间明确
报错，不再伪装成正常失效。检查前后校验注册来源与晋升 fence，最多重试三次；
结果只代表一次观察，后续写操作仍须校验当前执行证明，不获得新的授权。

## Atomically hand over claimed work

When the current canonical `hard_lease` Todo and lease both belong to the sender,
explicitly transfer both in the same transaction:

```bash
loopx --registry registry.json task-lease transfer \
  --goal-id example-goal --todo-id todo_work --owner agent-a \
  --idempotency-key execution-a --expected-version 3 \
  --new-owner agent-b --new-idempotency-key execution-b --ttl-seconds 600 \
  --transfer-claim --format json
loopx --registry registry.json task-lease inspect \
  --goal-id example-goal --todo-id todo_work --format json
loopx --registry registry.json todo update \
  --goal-id example-goal --todo-id todo_work --agent-id agent-b \
  --note 'Continue the verified work' \
  --task-lease-idempotency-key execution-b --task-lease-expected-version 4
```

For a handover based on a preview, add `--expected-revision "$revision"` to
`transfer --transfer-claim`. Use the exact `provider_revision` from the reviewed
`handoff inspect` response. A note edit can leave the lease version unchanged.
Any change to the Goal's coordination revision before the write requires a fresh
review. After a lost response, retry with the **original** revision and arguments.
Changing or dropping that revision cannot replay the receipt. Omitting the option
on the initial call keeps the existing transfer behavior.

The sender must hold the exact active owner/key/version tuple and the open active
Agent Todo claim. Both agents must satisfy the existing registration, exclusion
and binding rules. A fixed `bound_agent` is preserved; this command cannot change
that binding to force a handover. An unclaimed Todo uses the existing lease-only
operation. The explicit option requires canonical `hard_lease` authority; legacy
writers reject it instead of attempting two separate writes.

One provider CAS commits `claimed_by`, source actor attribution, lease owner/key,
version +1, epoch +1, events and the original receipt. Todo ID, dependencies,
requirements, evidence and lease scopes remain intact. A currently valid explicit continuation note is rebound to the new claim in
that same CAS; previously stale notes and ordinary notes remain untouched.
Other work-fact changes still invalidate context. See the
[leased continuation workflow](../architecture/rfcs/cross-session-memory-substrate-v0.md#leased-execution-continuation).
A same-agent new execution advances the lease generation without fabricating a
claim edit. The old execution cannot update/complete the handed-over Todo; the
recipient still uses the ordinary proof-bearing update and completion commands.

`transfer_claim`, `claimed_by` and `todo_changed` describe the committed result.
The original request digest also binds the explicit option: adding/removing it,
retargeting or changing TTL on retry is rejected. Historical replay can report
the former recipient even after a later transfer or completion; inspect current
authority before starting a new operation. An ambiguous response must be retried
with the original arguments, including the original version.

The CLI drains the existing Todo projection after the joint commit. A display
failure reports `projection_delivery=pending` with `retry_business_mutation=false`;
repair the display and use `todo project-markdown` or retry the original transfer.
Recovery renders the current canonical head, never reinstates the historical
claim. Omit the option to retain lease-only behavior. To transfer back, the current
holder issues a new transfer with a new execution key and current version; do not
restore old files or receipts. This is an ownership transaction, not automatic
context delivery, peer acceptance, capability authorization or an external-effect fence.

| Operation | State change | Admission |
| --- | --- | --- |
| Acquire / takeover | Version +1 and epoch +1; new execution identity and expiry | Open active Todo, registered eligible actor, no effective conflicting holder or overlapping execution; optional version CAS |
| Renew | Version +1; owner/key/epoch/scopes unchanged; expiry is runtime clock + TTL | Active lease, current proof, registered eligible owner, active open Todo |
| Transfer | Version +1 and epoch +1; replace owner/key; retain scopes; set expiry | Active lease, current proof, registered sender and eligible receiver; new execution key |
| Transfer with `--transfer-claim` | Same lease transition plus atomic Todo claim/actor update | Canonical hard lease; matching source claim/proof; both actors satisfy Todo scope |
| Release | Retain version/epoch; persist released status and timestamps | Current owner/key/version proof; expiry, removed registration and closed/archived Todo do not prevent cleanup |

A missing lease at expected version 0 or an already released matching lease
returns a durable `no_change` receipt. Its storage cursor can advance while
lease state, timestamps and domain events remain unchanged. A wrong version or
wrong proof never becomes successful cleanup. Acquire/renew/transfer reject archived
Todos and safe-integer generation exhaustion before writing. The generation
check also protects the legacy path; release at that generation remains legal.

### Review an ordinary note before preparing a handoff

As the current owner, run `handoff inspect --draft` for one task. The draft
contains local note text. Keep it private. Inspect does not write or acquire
execution. For a hard lease, use the current proof in its original worktree.
If execution has ended, use the explicit idle flow below or obtain new
execution and review again with that proof. Never borrow a running session's lease.

```bash
task=(--goal-id example-goal --todo-id todo_work --agent-id agent-a --session-id source
      --workspace . --task-lease-idempotency-key "$key" --task-lease-expected-version "$version")
loopx --registry registry.json handoff inspect --format json "${task[@]}" --draft
# Set revision and draft_id from provider_revision and draft.id after reviewing draft.context.
loopx --registry registry.json handoff prepare --format json "${task[@]}" \
  --draft-id "$draft_id" --expected-revision "$revision" --operation-id prepare-report
```

To include attempts, next steps or files, supply the same `--from-context`
JSON file on both calls. The plain note becomes `work_summary` verbatim.
For a missing note, supply that field explicitly. Conflicting summaries,
whitespace-only or oversized notes (over 2,000 UTF-16 units), and records
starting with an opening brace require manual review. Omitting attempts
keeps the failure count unknown. An explicit empty list reports zero.
Recorded created or edited outputs must be present at both checks.
File checks establish availability only. The draft ID is a comparison
value and grants no authority.

Cancel by discarding the draft. Retry a lost response with the identical
request while still authorized. For a changed revision or execution, inspect
again. Verify the saved note before releasing execution. Review the new
revision separately before transfer. Ordinary `prepare` without a draft ID
keeps its explicit replacement behavior.

原负责人先用 `handoff inspect --draft` 私下核对一项任务的原文、失败记录、
下一步和产物。草稿只读，取消时直接丢弃。普通备注逐字保留，缺失时需明确提供
`work_summary`。空白、超长、以左花括号开头或与输入冲突的备注需人工复核。
两步使用同一份补充文件，未提供尝试记录时失败次数未知。确认准备只保存记录。
硬租约已释放时可走下面的空闲流程，也可另获执行权再预览。保存后另行确认转交。
省略草稿编号的原有准备命令仍可替换备注。

When a task links Explore questions, the owner's full local inspection can
include `evidence_review`. Before an agreed handoff, check the saved Todo's
`explore_result_node_refs`. Adding a link after preparation changes the task
facts. Review the new revision before preparing again. Keep the relevant
question, original finding and both trial references in `source_refs`.
Cite a finding recorded with `explore finding` at settlement without
submitting the same attachment again.

A `current` note can still predate newer results for the same question.
If Explore is available, the receiving owner can use
`loopx explore turn-context` with the same Goal and Todo, their own Agent
and `--result-node` for the linked question. Find the original `finding_id`.
Follow `result_page.next_command` as needed, restarting if the revision
changes. Compare both the trial basis and result in `evidence_refs`. Two
trials can share a failure. Leave missing or ambiguous matches unverified.
Inspection reads no graph and grants no execution rights.

已有 Explore 关联时，负责人可在本地完整检查中看到核对提示。约定交接后，
先确认问题已写入任务的 `explore_result_node_refs`。准备后再增加关联会改变
任务依据，需要复核新版本。用 `source_refs` 保留问题、原发现、试用依据和结果
引用。结算时引用已记录的发现，避免再次提交同一附件。

交接说明仍有效时，同一问题也可能有新结果。若 Explore 可用，接手的负责人
可用自己的身份在原 Goal 和任务下按 `--result-node` 查询，找回原发现并核对
后续记录。按返回的命令翻页，版本变化时重新读取。不同试用可能有相同的失败
结果，需同时核对试用依据和结果。缺失或有歧义时保留未核实状态。检查本身
不读取探索图，也不授予执行权。

### Prepare one idle task

For an open hard-lease task still assigned to you, use the original workspace.
Omit lease proof and the receiver. Inspect checks whether a new execution is
possible. Closing the preview leaves the task untouched.

```bash
idle=(--goal-id example-goal --todo-id todo_work --agent-id agent-a --session-id source
      --workspace . --idle --from-context context.json)
loopx --registry registry.json handoff inspect --format json "${idle[@]}" --draft
# Review draft.context privately. Use draft.id and provider_revision from this inspection.
loopx --registry registry.json handoff prepare --format json "${idle[@]}" \
  --draft-id "$draft_id" --expected-revision "$revision" --operation-id save-once
```

Confirmation authorizes a fresh execution for that note only. One commit
saves the note and records the new execution as released. An active execution
blocks this path even when you hold it. If the response is lost, retry the
identical request. Check `note_readback_verified`. Inspect again without
`--idle` before choosing a receiver or authorizing a transfer. Registry and
file checks are observations outside the provider transaction.

任务仍归自己、处于开放状态且无人执行时，可在原工作区加 `--idle` 预览。
不传执行凭据和接收人。明确确认后，系统只为保存说明申请一次新执行权，
在同一笔提交中保存并释放。已有执行时不能借用。响应丢失用原参数重试，
核对保存结果后去掉 `--idle`，重新查看，再单独确认转交。

### Transfer one prepared task between turns

A managed Turn can release execution while leaving an open Todo assigned.
For a canonical `hard_lease` task with a current `handoff prepare` note,
review the proposed receiver from the original session. Use the returned
`provider_revision` as `$revision` only after checking the task and inputs.

```bash
loopx --registry registry.json handoff inspect --format json \
  --goal-id example-goal --todo-id todo_work --agent-id agent-a \
  --session-id source --target-agent-id agent-b --workspace . --artifact report.md
loopx --registry registry.json handoff transfer --format json \
  --goal-id example-goal --todo-id todo_work --agent-id agent-a \
  --session-id source --target-agent-id agent-b --workspace . --artifact report.md \
  --expected-revision "$revision" --operation-id send-report
```

The targeted preview returns a summary. Session identity records provenance.
Transfer rejects active execution (even the sender's), caller-supplied proof,
ineligible peers and absent, plain or stale notes. It first prepares a fresh
execution for the existing claimant at the reviewed revision. A second commit
moves the claim, note and lease together at exactly that preparation revision.
File checks cover local availability of the listed inputs, without locking them.

An interruption can leave the sender with a new lease. Inspect current ownership
and retry the same request with the original arguments, workspace and registry.
After a competing edit, resolve the outstanding lease and review again.
A replay reports the historical transfer. The receiver must independently
inspect and adopt in a different session with its own current execution proof.

托管 Turn 结束时可能释放租约，同时保留任务认领。仅在原会话已明确准备好交接记录、
任务无人执行时，先用上面的命令核对单项任务、接收人和列出的产物，再明确转交。
普通备注、失效记录和活动租约都会阻止操作。第一步为原负责人取得新租约，第二步在
该版本上一起转交认领、记录和租约。中断可能留下原负责人的租约。先检查归属，
环境和登记未变时用原参数重试。若有并发修改，先处理剩余租约并重新复核。
回放只证明曾转交，接收人仍需在另一会话用自己的当前执行证明检查并明确接收。

## Commit, retry and readback

One provider CAS commits the lease projection, event and original receipt.
Maintenance operation identity includes operation, Goal, Todo, owner, execution
key and expected version. The immutable request digest additionally binds TTL and the
transfer receiver/key. A retry with changed intent is rejected. The shipped
renewal receipt schema, identity and digest encoding remain compatible.

For maintenance, `status=replayed` and `idempotent=true` return historical results even after a
later renewal, transfer, release or expiry. They do not grant present execution
rights or renew again. A newly pending or invalid canonical `todo_done` or `resume_at` wait
rejects renew/transfer retries as well as new requests; the original receipt is
retained, and release remains available. Freeze the original request after a lost/ambiguous
response; recover its receipt, then inspect current state before new work.

Acquisition identity binds Goal/Todo/owner/execution key; the request digest
also binds original expected version, TTL and scope set. An exact retry of
`--expected-version 0` recovers its receipt instead of failing against the
version it created. A changed request under that identity is rejected.
Acquisition **success requires current proof**: an active, still-eligible lease
with the same owner/key/epoch. Replay after renewal returns the current
version/expiry in `lease`, with the unchanged original decision in
`original_receipt`; `current_provider_revision/current_cursor` identify that
readback. A transferred, expired or released execution cannot be revived by its
old receipt. Atomic `todo claim` with `--task-lease-idempotency-key` now uses the
same current-proof owner after commit/recovery, including receipt-only no-ops.
A plain claim without an acquisition request and retained maintenance receipts
do not grant new execution.

For atomic adoption, freeze both identities across an uncertain response:

```bash
loopx --registry registry.json todo claim \
  --goal-id example-goal --todo-id todo_work \
  --claimed-by agent-a --agent-id agent-a \
  --claim-operation-id adopt-work-a \
  --task-lease-idempotency-key execution-a --task-lease-expected-version 0
```

The operation id identifies the claim transaction; the execution key identifies
the lease generation. Repeating this exact command after renewal returns the
renewed lease and the original receipt. After release or expiry it fails with
`idempotency_key_reuse`; after a claim transfer it fails current-owner admission.
Inspect the current state before choosing a new execution key and operation id.
If the receipt exists but the current head cannot be read, the command returns
`ambiguous` with same-operation recovery, not the historical active lease.
Switching away from `hard_lease` also invalidates atomic claim/acquire success.

A managed claim bound to an independent Git worktree can be reused from that
checkout, its subdirectories and physical aliases. Preparing work, replaying the
active claim, and updating or completing by claim reference reject a different
checkout with `lease_workspace_divergence`. Use the original checkout to resume
or end its execution before claiming from another checkout. Historical receipts
remain readable from elsewhere. An explicitly selected heartbeat rejected
for a worktree mismatch reports the preparation reason and a read-only lease
inspection command. Its heartbeat receipt is uncommitted. Reuse the same
Turn identity from the original workspace after verifying the lease.

绑定独立 Git worktree 的受管认领可在原检出目录、其子目录和物理别名中继续使用。
从另一个检出目录准备工作、重放活跃认领或按认领引用更新和完成时，会返回
`lease_workspace_divergence`。回到原目录继续，或先结束该次执行再从新目录认领。
历史回执仍可在其他目录读取。显式指定 Todo 的 heartbeat 因 worktree 不符被拒时，
会给出执行准备原因和只读租约查询命令。heartbeat 回执保持未提交。核对租约后，
从原工作树沿用同一 Turn 身份重试。

| Readback | Meaning | Next action |
| --- | --- | --- |
| `replayed`, same epoch, newer lease version | Same execution was renewed | Use the returned current lease version. |
| `idempotency_key_reuse` | The receipt belongs to a retired execution | Inspect, then request a new execution with a new key. |
| `owner_conflicts_with_claim` | Current Todo ownership changed | Let the current owner continue or use an authorized handover. |
| `canonical_acquire_readback_required` | History is known, current proof is unavailable | Restore the provider and retry the same operation. |
| Acceptance/source rejection | Current control-plane authority changed | Resolve that boundary before attempting work. |
| `todo_dependency_pending` / `todo_dependency_invalid` | The canonical prerequisite is unfinished, the scheduled resume time has not arrived, or the condition is invalid | Complete the actual prerequisite, wait until the scheduled time, or repair the condition through its authorized Todo owner. |

For canonical File, SQLite and PostgreSQL Goals, `resume_when=todo_done:todo_prerequisite`
and `resume_when=resume_at:<timezone-aware-rfc3339-timestamp>` fence execution as
well as runnable selection. The existing TypeScript resume
rule reads the exact prerequisite from the same provider head: its actual `done`
status satisfies the wait, including retained archived completion. A cached
`resume_ready=true`, an old acquisition receipt, or a superseded prerequisite
cannot authorize execution. Missing targets and unfinished dependency cycles fail closed.
Date waits use the operation's runtime-clock snapshot and become eligible at or
after the scheduled instant. An old projected ready flag cannot replace that
evaluation; reaching the time does not bypass the other authority checks.

While the wait is unsatisfied, standalone and atomic claim/acquire, renew/transfer,
continuation adoption, Monitor execution and new completion reject it. Inspection
retains the lease record but reports effective `active=false` with the dependency
diagnosis. Release, historical terminal readback, authorized supersede, ordinary
assignment and wait editing retain their existing authority. Other resume-condition kinds keep
their existing behavior; this repair does not introduce governed amendments.

Inspect the waiting task with `loopx todo list --goal-id example-goal --todo-id todo_work`.
Complete its prerequisite through the normal validation and lease owner, or wait
until its scheduled resume time, then
read the same task again: `resume_ready=true` allows acquisition under the usual
owner/key/version checks. If the wait itself needs correction, use the existing
authorized `todo update --resume-when ...` or `--clear-resume-when` operation;
neither inspecting nor editing the wait grants execution authority.
In hard-lease mode, execution-sensitive updates retain their active-proof or
dedicated lifecycle admission. Ordinary owner text, note, evidence, reason and
priority edits use the administrative provider-CAS path without acquiring a
lease; see [administrative edits and explicit execution proof](../project-agent-todo-contract.md#administrative-edits-and-explicit-execution-proof).
Correct an obsolete execution wait through the bounded owner pause/reopen
lifecycle, with a stable operation id, current provider revision and explicit reason:

```bash
loopx todo update --goal-id example-goal --todo-id todo_work --agent-id owner \
  --status blocked --clear-resume-when --reason 'Correct the scheduled wait' \
  --update-operation-id pause-wait --update-expected-provider-revision <readback-revision>
loopx todo update --goal-id example-goal --todo-id todo_work --agent-id owner \
  --status open --clear-resume-when --reason 'Resume after correcting the wait' \
  --update-operation-id reopen-wait --update-expected-provider-revision <fresh-readback-revision>
```

Read back between operations and acquire a fresh lease before executing. Do not
attach an old lease proof or bundle ownership, text or work-requirement edits.
Optional note/evidence may accompany each lifecycle step in its atomic update.

在 canonical File、SQLite 和 PostgreSQL Goal 中，`todo_done` 和 `resume_at` 等待同时约束
实际执行入口，而不只是候选任务展示。必须由真实前置 Todo 的 `done` 状态满足条件，
保留的已归档完成记录仍有效；缓存的 ready 标志、旧领取收据和 superseded 状态不能
代替完成。日期等待使用本次操作的 runtime-clock 快照，到达指定时刻后才满足条件；
旧 ready 投影不能代替实时判断，到期也不跳过其他权限检查。
等待期间，领取／原子认领、续租／转交、继续执行、Monitor 执行和新完成均
被拒绝；新等待也会拒绝续租／转交的重试，原收据仍保留。检查保留原 lease 记录，
但有效 `active=false`。释放、历史完成读回、授权 supersede、普通分配和等待修复
沿用原规则。前置任务正常完成或到达指定恢复时刻后，重新读回并按原 owner、key、
version 规则继续执行。其他恢复条件及 governed amendment 的边界保持独立。
hard-lease 的执行敏感更新仍须有效执行 proof 或专属 lifecycle 准入；本人的普通说明、
备注、证据、原因和优先级编辑走行政性 provider CAS，无需获取执行租约。
修正过时等待时，可按上面的既有窄范围流程，以明确理由、稳定操作 ID 和当前
provider revision 暂停并清除等待；读回后再用
新 revision 明确重新打开，最后领取新租约。不能附带旧 proof、任务正文、归属或工作要求修改，
也不能把暂停或重新打开当作执行授权；每步可原子附带备注和证据。

### Revising declared work requirements

In canonical **hard-lease** mode, the registered current Todo owner can revise
the existing work-requirement fields through one `todo update`. The same provider
transaction updates the declaration and releases the owner's active or expired
lease. Absent or already released history needs no acquire/release preparation.
The retained key, generation, repository and scopes remain historical facts;
the update grants no execution and does not terminate a running process.

```bash
loopx todo update --goal-id example-goal --todo-id todo_work --agent-id owner \
  --required-write-scope 'src/**' --required-write-scope 'tests/**' \
  --required-capability filesystem_write --reason 'Include regression coverage' \
  --update-operation-id revise-work
loopx todo list --goal-id example-goal --todo-id todo_work
loopx task-lease inspect --goal-id example-goal --todo-id todo_work
```

`work_requirements_transition` reports changed fields, lease retirement and
`execution_authority_granted=false` in the preview, committed result and replay.
Unchanged declarations preserve the current grant. After an actual revision,
acquire a fresh generation with a new idempotency key and explicitly requested
scopes before executing. Acquisition still checks the current Todo, repository,
workspace, Goal policy and competing holders. Repository revisions preserve the
old grant's frozen repository; the next grant binds the revised identity.
That released history does not block the same claim owner's subsequent notes,
pause/resume or further requirement/repository corrections without execution
proof. These operations retain the entire old grant unchanged. An unreleased
divergent grant, foreign retained holder, malformed repository or explicit old
proof still rejects; the exception never applies to execution admission.

This corrects the former default rejection of every retained requirement edit;
it is limited to the existing hard-lease owner update path. Foreign retained
holders, actor exclusions/bindings, archived/completed tasks and provider or
registry conflicts remain fenced. Supplied proof must match one current active
generation: stale, partial, expired or released proof is rejected and never
silently replaced. Status, ownership, validation and dependency transitions
cannot be bundled into this revision. Optional task copy, note, priority,
reason and evidence may accompany it. Soft-claim behavior is unchanged.

在 canonical **hard-lease** 模式中，当前已注册的 Todo owner 可通过一次既有
`todo update` 修订工作要求。同一 provider 事务更新声明并释放本人有效或过期的
旧租约；没有租约或已经释放时，无需先领取或再次释放。旧 key、代际、仓库和
写入范围作为历史保留，修改不授予执行权，也不声称终止运行中的进程。
预览、提交和重放的 `work_requirements_transition` 显示修改字段与租约结果；
相同声明不会结束现有授权。真正修改后，必须用新幂等 key、明确写入范围重新
申请租约；仓库修订只影响下一次授权，不改写旧授权的仓库身份。
已释放的旧仓库历史不再阻断同一 claim owner 不带执行 proof 的后续备注、暂停/恢复、
范围修订及再次纠正仓库；这些操作完整保留旧授权。未释放但仓库不符的授权、他人保留
的租约、损坏仓库与显式旧 proof 仍被拒绝，此例外不用于执行准入。
他人保留的租约、排除/绑定限制、归档/完成、provider 与 registry 冲突仍被拒绝；
显式 proof 必须精确对应当前有效代际，陈旧、不完整、过期或已释放 proof 不会
被自动替换。状态、归属、验证和依赖转换不能混在本次修订里；可附带普通正文、
备注、优先级、原因及证据。此处明确改变的是 hard-lease owner 工作要求编辑的
默认拒绝行为，soft-claim 规则保持原样。

A successful readback is still a point-in-time proof, not a lock over subsequent
external effects. Execution must retain its existing mutation fences; this
change does not close the remaining external-effect fencing work.

Canonical commands recheck their receipt after reading the decision head.
This handles a peer committing the same operation between the first absent
receipt and the head read: recovery precedes duplicate-ID, stale-revision,
Monitor-generation and other new-admission checks. The second read does not
lock the head; commits after it still resolve through CAS and receipt recovery.
Archive preview remains a current-state preview with no receipt lookup.
No provider becomes the default and no legacy writer is re-enabled by this change.

The canonical-only acquire and lifecycle requests are closed and versioned. Joint claim
transfer uses `loopx_canonical_task_lease_claim_transfer_request_v0`, so an older
runtime cannot silently perform only its lease half. The prior
renew-only wire remains accepted for renewal only. An older runtime rejects the
new schema entirely. Missing/invalid fences, changed registration facts before
acquire/renew/transfer, unavailable providers and CAS conflicts fail closed. They never
fall back to a lease file or stale/malformed Markdown. Release admission uses the existing proof without a registration snapshot.
The CLI still resolves its runtime root from the registry or explicit override.

The request decoder separates canonical commands from legacy held-fence requests
as a discriminated union. Canonical commands never construct `lock_token`, PID,
terminal-release or shadow-capture fields. The retained legacy executor shares
the lease decision/materializer, while provider transactions own canonical CAS.
Identity diagnostics now follow the field being decoded: a missing or non-string
Todo ID reports `invalid_todo_id`, instead of being mislabeled `invalid_goal_id`
when the validation message used an underscore.

Responses expose provider/revision/cursor and current-versus-expected version
on a version conflict. They do not invent a `lease_path`, write a second shadow
authority or require Todo Markdown regeneration for a lease-only change.

## Provider and delivery boundary

The local opening handle supplies provider provenance; lease commands no longer
classify stores with concrete File/SQLite class checks. PostgreSQL uses that
same handle only when a service owner supplies the existing scoped factory and
matching store incarnation. There is no credential-bearing CLI option, implicit
service activation or fallback. The real PostgreSQL rehearsal exercises this
public native lifecycle route as well as the storage contract.

This closes standalone acquisition/takeover and existing-lease mutation under
shared-authority L3 / roadmap R5. Real CLI validation carries newly acquired
proof into canonical Todo completion and released readback. Complete/supersede
can use canonical state with a missing Markdown display, then rebuild it through
the existing projection outbox; legacy source requirements remain unchanged.
Executor holder/terminal locks across external effects and automatic cross-agent
result return retain their own callers and qualification. A lease
transfer alone does not prove a completed collaboration journey. No storage
format, default profile, active-Goal migration, D2 soak or D3 promotion changes.

Rollback retains canonical state, receipts and the writer fence. Older code may
reject acquire/transfer/release or the new wire; plan for current lease expiry and
restore compatible code. Do not remove the fence or revive stale lease files.

## Validation

The shared production-scale fixture covers fresh execution, takeover and both lease-only
and claimed-work handover while
retaining its mixed status, decision and historical-lease population. Every
AuthorityStore conformance arm covers native/imported records, negative
admission, a live scope holder beyond display limits, stale senders, response loss, CAS competition, no-op sealing and
historical replay. Real File/SQLite CLI and killed-process tests cover the host
boundary; PostgreSQL uses an isolated real server. NoKV coverage uses its
existing test transport and is not service qualification.

For a read-only Goal snapshot, compare an immutable clean legacy checkout with
local `File` and `SQLite` providers through the native public lifecycle
entrypoint (server-side PostgreSQL lifecycle and archive qualification live in
`loopx-project/loopx-cloud`, while pre-split self-hosted deployments stay on
`v2.4.0`):

```bash
uv run --extra test python examples/control_plane/authority-lease-lifecycle-rehearsal.py \
  --registry registry.json --goal-id example-goal \
  --baseline-repo ../loopx-baseline
```

Use the source-checkout Python environment and a qualified SQLite Node runtime.
The runner adds three synthetic Todos and two initial leases only to disposable copies, compares
all operation results and non-target records, and verifies that the live source
is unchanged. It separately reports the legacy create-CAS retry mismatch, maintenance
historical-replay rejection and unsupported joint transfer as semantic improvements,
not normalized parity. The native arms prove old-owner rejection and recipient update.
Optional `--private-diagnostics`
keeps raw failures in an owner-only file that must not be published. This does
not replace [D2 capacity and continuity qualification](sqlite-authority-store.md).

## 中文操作与语义

已 promoted 的 File/SQLite Goal，其 acquire、renew、transfer、release 现在使用
同一 provider opening/source fence 与 TS 规则；新领取和失效持有者接管不再进入
旧文件 writer。未迁移 Goal 只保留历史租约检查、精确释放与原回执恢复；新领取、
续约和转交（包括 `--transfer-claim`）统一返回 `canonical_authority_required`
及备份后迁移提示。选择 provider 不构成 promotion，也不授予执行权。下方 capture
隔离章节保留退役前阶段的历史，不代表 2.0 仍支持 Markdown 普通写入。

新执行按上面的 acquire 命令领取；没有旧 lease 时 expected-version 为 0，否则
用 inspect 的当前版本及新的 execution key。领取/接管同时增加 version 和 epoch，
续约只增 version，转交同时增二者并换 key；释放保留 generation。默认转交不改变 Todo
claim；两种转交都不覆盖 exclusion 或扩大 scope。释放只凭匹配 proof，允许到期或注销 owner
清理。所有需递增的入口都拒绝安全整数耗尽，仍允许释放。

已认领且持有有效租约的工作，可显式使用上面的 `--transfer-claim`，在同一 CAS 内
转交 Todo claim 与 lease。仅限 canonical `hard_lease`、open/active Agent Todo，
源 claim 必须属于当前持有者，执行 key/version 精确匹配；双方都必须满足注册、排除
和绑定规则。固定 `bound_agent` 不会被偷偷改写。未认领任务继续使用原 lease-only
操作，旧 writer 拒绝联合交接，不模拟两次独立写入。

从预览发起交接时，给 `transfer --transfer-claim` 加上 `--expected-revision "$revision"`，
传入已复核的 `handoff inspect` 结果中的 `provider_revision`。修改备注可能不改变租约版本。
写入前若 Goal 协调版本已变化，须重新复核。响应丢失时按原版本和原参数重试，删除或更换
版本无法重放该回执。首次调用省略该选项时保留原有行为。

联合提交保留 Todo ID、依赖、要求、证据和 scope。有效的 continuation note 随 claim
一起更新事实绑定，已失效及普通备注保留原文。相同 Agent 换新 execution key 只推进租约，不伪造
claim 修改。旧执行者不能继续更新/完成，新执行者沿用普通 proof-bearing 命令。
回执中的 `claimed_by` 是历史交接结果；重放不会恢复旧归属。开始新操作前 inspect，
丢响应重试则沿用原参数及原 version。digest 绑定显式选项、接收者/key 和 TTL，不能
在重试时删除选项或改目标。

CLI 联合提交后通过原投影器更新展示；失败返回 `projection_delivery=pending`、
`retry_business_mutation=false`。修复展示后执行 `todo project-markdown` 或重试原
交接，只渲染当前 head。需转回时由现任持有者凭当前版本和新 key 发起新的交接，
不能恢复旧文件。该能力不包含上下文自动送达、接收方确认、capability 授权或外部
effect fencing。新的专用 wire 保证旧 runtime 不会只执行 lease 半边；解码后的
判别联合也让 canonical 命令不再携带旧式 lock token、PID、terminal release 字段。
身份错误码直接对应正在解码的字段：缺失或非字符串 Todo ID 现在返回
`invalid_todo_id`，不再因错误文案中的下划线而误报为 `invalid_goal_id`。

认领会遍历完整的 canonical Todo 和租约记录，检查同一 Todo 或同一已验证物理工作区是否已被占用。
独立 acquire 记录显式请求的路径。自动认领把路径声明保留在 Todo 详情里，取得租约时使用空路径清单。
写权限仍由有效授权决定。

一笔 CAS 保存 lease/event/原 receipt。维护操作的身份与既有 renew digest 保持
兼容，历史 replay 可跨后续修改，但不授予当前执行权。Acquire 的身份绑定
Goal/Todo/owner/key，digest 另绑定原 expected version、TTL、scope set；创建时
expected-version 0 的原样重试可恢复回执，改变参数会拒绝。

Acquire 的成功还必须核对当前有效 owner/key/epoch 和资格。同一执行续约后，
重试返回 `lease` 中的当前版本/到期时间，以及 `original_receipt` 中不可变的原始
决定；`current_provider_revision/current_cursor` 标识当前读回。已转交、到期或释放
的旧执行不能凭 receipt 复活。携带 lease 请求的原子 Todo claim 也共享这项检查，
包括首次提交、丢响应恢复、历史重放和只保存 receipt 的 no-op。普通 claim 和维护
receipt 仍是历史语义，不授予新执行权。当前 head 不可读时返回 ambiguous，要求
沿用原 operation id 恢复；不能把原 receipt 中的 active lease 当作当前证明。

各 canonical 命令在读 head 后再次查原 receipt，解决另一调用恰在第一次查无回执后
提交成功的竞争。回执优先于新一轮的重复 ID、陈旧 revision 和 Monitor generation
校验；之后仍由 CAS 防止覆盖并发更新。归档 dry-run 继续只看当前状态，不重放历史。
公开参数、provider 默认值和 legacy 路径保持不变。

canonical acquire 与 lifecycle 各有封闭 wire，旧 renew wire 只接受 renew；旧
runtime 不识别新 acquire schema。fence、provider、注册源变化和 CAS 错误不回退
旧文件。lease-only 命令不生成第二份 shadow 或重写 Markdown。真实 CLI 验证包含
新领取→续约→释放→新执行→完成；complete/supersede 可在 Markdown 展示丢失时
读取 canonical state，完成后经原 projection outbox 重建，旧路径仍要求源文件。

PostgreSQL 使用 `loopx-project/loopx-cloud` 中的服务端 scoped factory 与 incarnation 检查，
`loopx-project/loopx` 本地演练只比较不可变 legacy、隔离 `File` 与隔离 `SQLite` 三组
（无新凭据参数或自动启用；NoKV 仍只经过测试 transport）。
L3/R5 的独立领取/接管及维护由此可用，跨外部 effect 的 executor holder/terminal
锁和自动结果返回仍需各自验收。D2 soak、D3、默认 profile、活动 Goal 迁移和跨主机
部署没有改变。回滚保留 canonical state/receipt/fence 并恢复兼容代码，不得复活旧
lease 文件。演练仅修改隔离副本，核对源与无关记录不变，不能代替完整持久性资格。

## Unpromoted lease capture isolation / 未迁移租约的 capture 隔离

For an unpromoted Goal with no enabled runtime shadow and no active durable
binding, lease acquire, replay, renew, transfer and release do not require the
legacy shadow producer modules. Python loads capture settlement only when the
existing typed lease result carries a capture request. The normal CLI keeps
the original source and registry unchanged, creates no shadow outbox, and
preserves lease versions, generations, scopes and idempotent receipts. A stale
renewal still fails without changing the stored lease.

Removing a setting does not retire an active binding: enabled capture and
active-binding recovery retain durable preparation and delivery. This removes
an unused default-off dependency; it does not change provider defaults,
promote a Goal, retire supported Markdown writers, or authorize deleting
capture history and pending outbox records.

未迁移 Goal 没有启用 runtime shadow、也没有活跃持久 binding 时，领取、重放、
续约、转交和释放不依赖旧 shadow producer 模块。Python 仅在既有 typed 租约结果
带有 capture 请求时加载结算适配器。正常 CLI 保持源和 registry 不变，不产生
shadow outbox，并保留租约版本、generation、scope 及幂等回执；陈旧续约仍须拒绝，
且不修改已存租约。

移除配置不会退役活跃 binding：启用 capture 及已有 binding 的恢复仍须持久准备
并送达。本项只移除默认关闭时无用途的依赖，不改变 provider 默认值、不迁移 Goal、
不删除受支持的 Markdown writer，也不授予删除 capture 历史和待处理 outbox 的权限。

## Edit complete task requirements in the workbench

For a local canonical Task with a recorded Agent owner, open its existing Task
inspector and choose **Edit requirements**. The editor reads the entire original
request, including text omitted from list previews. **Save requirements** is the
owner's single write decision: the existing typed action prepares and applies
the edit internally, then reads the exact Task back. It does not start or stop a
process or grant execution authority. Existing completion and protected actions
retain their separate review paths.

This edits the Task's requirements prose. It preserves the admitted lease;
repository, write-scope and capability declarations still use the separate
work-requirement revision lifecycle above.

The exact read supplies the existing canonical update basis (provider revision
and registry fingerprint). A changed source refuses a new edit before writing;
an intervening write after preparation still fails the native CAS. The draft is
retained so the user can read current requirements, compare and save again. A
lost successful response is reconciled through the original action journal, not
by issuing another write. Readback failure stays unverified until the original
result and exact source can be read.

This local transport extends `todo.update` with an optional `review_basis` echo
of `loopx_chat_canonical_update_basis_v0`. It is observation, not a lease or a new
permission. The canonical Todo owner continues to decide actor, claim, lease,
CAS and execution eligibility. Source-bound text uses the action journal's
existing 8,000-character envelope; quick actions without the basis retain their
400-character bound. Oversized requests remain readable and are never truncated
into an edit. Legacy, remote, unidentified, unassigned and unavailable sources
retain the read-only path. CLI behavior and Lark actions are unchanged.

中文：在本机 canonical Task 的原详情中“修改要求”，完整原文直接进入编辑器，
一次“保存要求”沿既有 typed action 内部准备、提交并精确读回；不要求填写租约或
版本字段，也不新增确认页。要求改变可能使既有验收失效，不会启动或停止进程。
来源变化时拒绝覆盖、保留草稿，可读取当前要求核对后再保存；响应丢失先对账原
操作。只在完整来源和已记录负责人均可核实的任务开放编辑，其他来源仍可阅读。
