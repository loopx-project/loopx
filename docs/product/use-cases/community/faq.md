# LoopX community FAQ

[简体中文](faq.zh-CN.md) · [Try a task in your assistant](README.md)

## Where does the state live?

For one computer, start with local SQLite. A new Goal using the unconfigured
defaults shown in the [SQLite developer exercise](manual-cli.md) gets one SQLite authority
database in the selected runtime. It holds the durable work state, including
Todos, leases and operation receipts. SQLite may create WAL and shared-memory
sidecars while open. Git files, the registry and host session artifacts live in
their own locations.

Use `loopx --format json todo list --goal-id <goal-id>` from the project that
owns the Goal. Check `authority_read.source_authority` for `sqlite_v0` on the
SQLite path. Existing Goals keep their recorded provider. Use the
[storage selection and migration guide](../../../reference/local-authority-provider-selection.md)
before moving them. Your agent host runs the model and tools. LoopX retains
the work state used to decide what can continue after that host stops.

## When should a stronger model explore and a cheaper one replay?

Use a stronger model when the route is open-ended, the evidence conflicts, or
the failure calls the plan into question. Have it leave a reviewable
contract with a versioned input, the action and its limits, an acceptance
check, and a condition to return control. A cheaper model can then apply that
contract to another eligible item. Run a deterministic check directly when
it can do the whole job.

For example, first work out which test distinguishes a regression from a
stale fixture. Then hand off the test, the exact fixture version and the
expected result. A worker can repeat the check and attach evidence. A changed
fixture, an unexplained failure, or newly required authority sends the task
back for a decision. A write with an uncertain result needs the original
receipt readback before another attempt.

Compare accepted results on the same tasks and budgets. Count cached and
uncached input, output, extra calls and recovery, retries, elapsed time, and
human review. Report any unknowns. The [measurement guide](../../../guides/context-delivery.md#a-minimum-discriminating-study)
shows how to compare model and context choices under declared conditions.

## What does Context Delivery save?

The current decision gives the agent an opening read and an index into an
immutable capture, a saved copy of the applicable context. Read the required
facts for the action at hand. When more detail is needed, use that capture's
returned reader and follow its pages. For a compatible continuation,
verified saved-file differences can reuse unchanged data. A lost context
baseline can require a full read again. Validate scope and freshness before
using a source to make a decision. See the [operator guide](../../../guides/context-delivery.md#read-and-recover-the-right-object).

| If a status looks current but… | Look for |
| --- | --- |
| the underlying source is old | When the source was last read, against its freshness window. |
| a required source was never read | Its missing or unbound read status. |
| a capture producer is failing | Last success time, separately from the last check time. |
| a read returned partly unreadable records | The unreadable count and affected source. |
| the summary covers the wrong registry or only part of the scope | Expected scope, actual coverage and typed omissions. |

The [five-incident postmortem](https://loopx-project.github.io/loopx/blog/five-freshness-incidents/)
walks through these checks. A current timestamp can coexist with incomplete
coverage, so inspect both.

The public eight-task, four-arm Context ON audit reports **3.0% for the first
read body and 5.0% including CLI JSON**. It sums 374,449 and 630,550 bytes
against approximately 12.53 MB of full packets for **112 in-cycle
continuations**. The 213 total wakes also include 101 new-session or
post-compaction baseline reads. End-to-end model tokens, cost and task outcomes
have their own measurements. [Aggregate and source revision](https://github.com/loopx-project/loopx/blob/b9f2e2a516b58e62cbb0da6978625388322b5a90/apps/presentation/site/public/blog/data/long-horizon-audit.json).

The **November 12, 2026, 22:40 CST** EdgeBench snapshot lists Context ON ahead
or marginally ahead on **7 of 10 rows**. Rust is a small native-score edge
(27.1801 vs 27.1757) and ties at two decimal places. OFF leads on Portfolio,
Codec and OpenTTD. Only four reported pairs are within 15 minutes of one another
near 18 hours. The other six involve historical runs, early stops or incomplete
verification. Treat the tally as a description of this snapshot. Isolating
the effect requires the exact versions, treatment, evaluator and budgets for
both arms. The public aggregate also leaves ANN OFF's 3,746 QPS and both
actual durations unverified. [Revised score table and provenance](https://github.com/loopx-project/loopx/blob/b9f2e2a516b58e62cbb0da6978625388322b5a90/apps/presentation/site/public/blog/context-delivery/index.html#L114-L206).

Check the [2.3.0 release](https://github.com/loopx-project/loopx/releases/tag/v2.3.0)
and your installed host for the supported native path. Later changes on
`main` and research measurements carry their own revisions.

## Can different people share PostgreSQL and wait for approvals?

The outbound HTTPS [`RemoteAuthority` wire contract and client](../../../../loopx/control_plane/coordination/remote_authority_contract.ts)
stay Apache-2.0 in `loopx`, while server-side PostgreSQL authority, distributed
coordination, and multi-tenant governance live in `loopx-project/loopx-cloud`
(historical `v2.4.0` candidate notes remain at [`v2.4.0` remote-authority-task-service-v0.md](https://github.com/loopx-project/loopx/blob/v2.4.0/docs/reference/remote-authority-task-service-v0.md)).
Clients submit authenticated claim, progress, lease and read intentions over
verified HTTPS; the server holds authoritative transactions and receipts with
compare-and-set (CAS) checks so an outdated writer cannot commit against a newer
state. If a response is lost, read back the original operation under the same
identity before retrying. Enabling cross-host execution requires its own deployed
host and service qualification. The [historical scoped-read candidate](https://github.com/loopx-project/loopx/blob/c3e3ac56586fbbc686e3e2d01b979fe59a62dd19/docs/reference/remote-authority-task-service-v0.md#scoped-todo-reads)
adds explicit Todo and audience checks. Its scoped listener rejects writes.

[PR #8747](https://github.com/loopx-project/loopx/pull/8747) added the broader cross-person access design to the
[Shared Authority RFC](https://github.com/loopx-project/loopx/blob/1b18ece5906611eb6dd71941d1e2475443c19009/docs/architecture/rfcs/shared-goal-authority-state-provider-v0.md#cross-person-delivery-under-r6).
The first candidate's coarse scope is tenant, Goal, actor and allowed operations,
pinned to a store incarnation. The design intersects principal grants, credential scope,
resource ACL, and applicable delegation/source permissions. Missing or
unverifiable grants are denied. Resource access, execution leases and budgets
continue to use their respective authority checks.

A human Gate can name one decision, such as whether to publish an already
reviewed note. Keep the publication Todo waiting with the exact decision
and target visible. An independent verification Todo can continue under its
own admission. Approval resolves the named Gate. The publish step still needs
applicable execution authority. [Work graph and Gate scope](https://github.com/loopx-project/loopx/blob/c3e3ac56586fbbc686e3e2d01b979fe59a62dd19/docs/book/en/chapters/work-graph-and-authority.md#L31-L43).

## Why does finishing Todos or replying "done" in chat not stop a Goal, and why does Workbench need `--with-core`?

Completing a Todo, satisfying Goal acceptance, and stopping automatic
continuation are three separate transitions:

- A completed Todo records progress on that work item; it does not close the
  Goal on its own.
- `loopx goal-acceptance inspect --goal-id <goal-id>` checks cumulative outcome
  requirements and configured checks across turns.
- `loopx --format json goal-lifecycle --goal-id <goal-id> --operation stop`
  previews a stop.
  Stopping automatic advancement preserves history, Todos, and evidence.
  A chat reply alone cannot stop a Goal. To apply the stop, an authorized
  owner or controller must add `--execute` and specify `--actor-kind owner`
  or `--actor-kind controller`. To guard against a stale preview, optionally
  pass the JSON preview’s `observed_state_fingerprint` as
  `--expected-state-fingerprint <value>`. If the fingerprint no longer
  matches, LoopX rejects the stop. Preview again before retrying.
  Pause the host driver separately when needed (see
  [pausing and resuming](../../../guides/first-bugfix-loop.md#5-turn-the-workflow-into-a-recurring-bug-hunt)).

When opening Workbench from the CLI, `loopx workbench start` connects without
taking over an already-running local Core service, which may be hosting active
turns, scheduled monitors, or channel listeners. If Core is not running yet on
this machine, run `loopx workbench start --with-core` so Workbench reuses a
reachable Core or starts one if needed, then verify with
`loopx workbench status` (see [Getting Started](../../../guides/getting-started.md#open-workbench)).

## Will a suspended session resume automatically? How do I avoid a duplicate write?

Check the last action before resuming. If your assistant disconnected while
committing a fix, check the branch, commit history and diff in the original
project. If the commit exists, ask the assistant to continue with verification.
If a push timed out, check the remote branch for that commit. Hold off on
another push while the outcome is unknown.

Read the task and its evidence with
`loopx todo list --goal-id <goal-id> --todo-id <todo-id>`. Check who holds
the lease with `loopx task-lease inspect --goal-id <goal-id> --todo-id <todo-id>`.
An expired lease cannot tell you whether a write failed.
[`quota receipt`](../../../quota-allocation.md#cli-surface) checks admission for the
original Turn. For an external write, use the original operation ID to check
the receipt in the destination system.

Resume the same Agent in the original project and check the
[host's continuation settings](../../../guides/newcomer-command-path.md#choose-the-loop-driver).
Codex App needs an enabled automation. Codex CLI needs an available session
with native `/goal` active. A setup preview alone cannot wake the assistant.

## Does passing the SQLite exercise cover the Core verification packs?

The [SQLite exercise](manual-cli.md) runs without a model. Follow the optional
steps at the end to omit `--claim-operation-id "$claim"`. Expect a rejection
and an `open` Todo. Restore the original claim, complete the task, then check
for `done`, the recorded evidence and a released lease.

That covers one local task. To check Core coverage, inspect the configuration
with `loopx goal-acceptance inspect --goal-id <goal-id>` and check which
revision each acceptance tree result covers.
[VerifyTree](../../../architecture/rfcs/verify-tree-v0.md) separates public
L0/L1 checks from optional external packs.

Check local configuration with
`loopx machine-config inspect --namespace verify_tree_packs`. The exercise
needs no mounts. If an external pack is required, an authorized maintainer
can preview and apply the [pack configuration](../../../../loopx/capabilities/machine_configuration/verify_tree_config.py)
locally and check the revision and manifest digest against the repository
binding. Even a verified mount still needs a separate test result.
Checks can run local commands.
[Run only reviewed, trusted checks you are authorized to run](../../releases/v2.4.3.md).
Record any pack you skipped as unverified.

## How do I report a bug when all six tests pass?

In the [cart exercise](../../../guides/first-bugfix-loop.md), once you fix
the free shipping threshold, treating a zero subtotal as an empty cart can
pass all six tests. Compare `[]` with `[0]`. Only the first cart is empty.
The second contains one free item and still incurs shipping.

Search issues and PRs for the same problem first. Add your reproduction
to an existing report if you find one. If both inputs return zero, include
the revision, steps, inputs, expected output (`0 500`) and actual output
(`0 0`). Share only a public-safe synthetic example. For a fix, add this
case as a failing regression test, verify the repair and follow the
[contribution guide](../../../../CONTRIBUTING.md)
to sign off with `git commit -s`.

The [community assistant evaluation](golden-queries.md) uses these sources for
onboarding and boundaries (CQ01–03, CQ05, CQ08), versioned mechanisms and
experiments (CQ11, CQ14), and collaboration and durable FAQ updates (CQ15,
CQ20). Check the version in the question before quoting an answer.
