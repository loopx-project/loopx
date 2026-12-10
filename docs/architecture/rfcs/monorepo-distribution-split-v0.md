# RFC: Monorepo Distribution and Small-Kernel Runtime Composition (v0)

- **RFC status:** Accepted, proposal only (open decisions D1–D7 remain unapproved)
- **Delivery maturity:** Proposal
- **Authors / owners:** LoopX maintainers
- **Created:** 2026-09-26
- **Last normative revision:** 2026-11-19
- **Implementation baseline:** packaging inventory `2f3d13ae9`; runtime composition audit `9cae3b28939f72fa4aadab5cfe49e19bcbdab372`
- **Related contracts:** [TypeScript Control-Plane Migration v0](typescript-control-plane-migration-v0.md), [Extensions reference](../../reference/extensions.md), [Capability catalog](../../../loopx/capabilities/README.md), [Overall Roadmap v0](loopx-overall-roadmap-v0.md) (S2, S8, S12), [import-boundary tests](../../../tests/architecture/test_control_plane_import_boundaries.py)
- **Tracking issue:** [#5072](https://github.com/loopx-project/loopx/issues/5072)
- **Supersedes / closes:** none
- **Language mirror:** [中文版](monorepo-distribution-split-v0.zh-CN.md)

## Document map and maintenance contract

Sections 1–10 are the durable design and acceptance contract. Section 11 is the
normative delivery plan. Section 12 lists unresolved decisions; proposed answers
are not approval. Appendices are non-normative. This RFC ships an English
document and a `.zh-CN.md` semantic mirror; a difference between them is a
defect.

This is the single design for directory ownership, installable distributions
and runtime composition. Its original filename and tracking issue remain
stable. Merge accepts a design basis; it does not establish runtime delivery,
performance, host qualification or a new default. Historical measurements below
retain their original baselines.

---

## 1. Decision summary

1. **The repository stays one monorepo.** One PR flow, one CI, one release
   train. Splitting into several Git repositories is a non-goal for this RFC.
2. **What is installed becomes several distributions.** The single `loopx`
   wheel is replaced over time by `loopx-core`, `loopx-workspace`, and
   per-capability packages under `packages/`, with `loopx` retained as a
   meta-package that depends on all of them.
3. **Regroup the selected dependency closure as needed for independent packaging.** `loopx/chat_*`
   moves to `loopx/chat/`, `loopx/*_goal_mode/` moves to `loopx/hosts/`, with
   compatibility re-exports for established public imports for at least one minor
   release. Internal-only callers move together and the old internal entry is deleted.
4. **A new architecture test pins top-level growth.** The number of `loopx/*.py`
   modules may only decrease. This joins the existing zero-exception
   import-boundary checks.
5. **Kernel-only install must not require Node.js at import time.** The TS
   effect runtime remains required for effectful commands; its absence must
   surface as the existing typed `node_unavailable` diagnostic, not as an
   install or import failure.
6. **Unchanged:** kernel authority, CLI compatibility baseline, extension
   lifecycle rules, public/private boundary, and every stable protocol.
7. **Not approved here:** graduating any package to its own repository, changing
   licences per package, or reducing any schema.

The distribution tiers compose **one governance implementation** into minimal
and standard presets. Minimal must execute and recover a real governed task;
standard adds the product composition around the same kernel. A research
configuration freezes one of these compositions plus declared experimental
changes, without becoming a third governance implementation.

Smallness is measured separately in installed dependencies, loaded code,
activated services and model-visible context. The package table defines what
can be installed, not what every command must load. Installing standard grants
no service activation or permission. Existing defaults and machine-enforced
work obligations remain until a qualified, explicitly disclosed migration.

The immediate outcome is an independently installed core that executes a task,
recovers its original result and returns evidence. Unrelated directory moves,
workspace packaging or another model session do not block that core-artifact
slice; full M3 retains its complete distribution acceptance. Ordinary callers
supply a task and consequential constraints, without first learning Vision,
Quota, Lease or method names. The host carries bookkeeping; relevant permission,
budget, uncertainty and recovery decisions remain visible when needed.

The **10% complexity / 90% current-function coverage** target remains an unproven
hypothesis. Fix a versioned journey denominator and compare necessary concepts,
mandatory steps, loaded/activated code, model reads, complete costs and accepted
outcomes. Report kernel-only and assembled coverage; do not drop specialized
journeys from the denominator or treat code counts as model benefit.

## 2. Problem and motivation

A developer who wants a CLI-only or kernel-only LoopX installs the same wheel as
someone running the desktop workspace, the Lark manager, and every built-in
capability. Historical packaging inventory on `2f3d13ae9`:

| Fact | Baseline value |
| --- | --- |
| `loopx/*.py` flat modules | 148 files, ~79.8k lines |
| `loopx/chat_*.py` modules at top level | 38 |
| `loopx/*_goal_mode/` host packages at top level | 9 |
| `loopx/control_plane` / `capabilities` / `extensions` | ~130k / ~116k / ~44k lines in one package |
| Declared Python dependencies | `dependencies = []` |
| Runtime prerequisite for every install | Node.js ≥ 22.22.3 for the effect runtime |
| Kernel/CLI/top-level modules importing `loopx.capabilities` | 52 |
| Capability modules importing `loopx.control_plane` | 80 |
| Independently packaged extensions already in `packages/` | 9 |

Concrete failures this produces:

- **First-use weight.** "Install the package, run `loopx dashboard`" pulls the
  chat server, presentation assets, and all capability code even when the user
  only wants `loopx status` for one goal. The roadmap's first-use journey
  (S1/S12) cannot become light while the wheel is monolithic.
- **Undiscoverable ownership.** A contributor looking for "where does chat
  live" finds 38 sibling files next to `quota.py` and `todos.py`. Module-level
  CODEOWNERS and first-round reviewers cannot be expressed cleanly on a flat
  namespace.
- **Two packaging conventions.** Finance, JEV, Obelisk and repo-health already
  ship from `packages/` with their own `pyproject.toml` and `extension.toml`,
  while 33 built-in capabilities ship inside the kernel wheel. New capability
  authors have no rule for which convention to follow.
- **Unbounded top-level growth.** Import-boundary tests protect inward edges of
  `control_plane`, but nothing prevents the next 40 `something_*.py` files from
  landing at the top level.

The owners of these surfaces cannot fix this locally: a capability author cannot
decide the kernel's packaging, and the kernel cannot decide which capabilities
are optional without a repository-level rule.

Directory and package changes also need an execution contract. A short CLI read
should not initialize a research stack or IM service; an embedded managed task
should not require an interactive App. Smaller installed code alone does not
prevent eager imports, idle polling or excessive context on every model call.
Section 9 therefore qualifies both structural moves and useful task journeys.

The design must support these observable journeys:

| Journey | Required outcome | Composition implication |
| --- | --- | --- |
| Bounded managed task | Start without an interactive App, execute, settle and read back the result | Minimal includes one qualified host path and durable authority |
| Long-horizon research | Produce a useful first result, then evidence-backed revisions or new outcomes as work continues | Optional planning, research and memory strategies; progress is more than elapsed time or repeated summaries |
| Two or three cooperating peers | Return evidence to the coordinator, record adoption, recover ownership after interruption | Reuse shared work/lease authority; peer lifetime and result adoption are distinct |
| App or IM request | Pause, correct, resume and receive the accepted result at the original destination | Frontends and delivery providers compose around the same work identity |
| Hardware or external operations | Execute several steps, reconcile uncertain effects, and verify stopping at the relevant boundary | An explicitly activated operation provider owns readback, interlocks and safe retry |
| Reproducible benchmark | Compare qualified product compositions with native controls and complete costs | Freeze experiment inputs; keep native runner, verifier and scoring ownership |

These are shared product requirements, not a commitment to ship every journey
or every combination at once. Content, office and engineering capabilities
use the same boundaries without becoming mandatory startup dependencies.

### Invariants

- I1. One repository, one PR, one CI run for any cross-package change.
- I2. Kernel truth (Goal/Todo/claim/lease/quota/effect/receipt) has exactly one
  owner and one implementation path per transaction; packaging never introduces
  a second copy.
- I3. Established public `import loopx.<old_module>` contracts keep working for
  at least one minor release after a move, with a documented deprecation.
  Internal-only moves update all active callers and delete the old entry; retain
  an internal bridge only for a named unmigrated caller and explicit exit condition.
- I4. A missing optional distribution degrades to the same behaviour as the
  extension "off state": core commands work, absent capabilities are reported as
  unavailable, never silently substituted.
- I5. Installing the kernel-only distribution does not require Node.js; running
  an effectful command without Node.js yields the typed `node_unavailable`
  diagnostic.
- I6. No public/private boundary rule, schema field, or licence changes as a
  side effect of a move.
- I7. Unselected optional components do not initialize, register timers/hooks,
  use the network or inject model instructions. Missing execution prerequisites
  fail before dispatch instead of falling back to ungoverned execution.
- I8. Required context remains complete and fresh; smaller prompts cannot drop
  requirements, required reads or stop conditions. Replay reconciles durable
  identities and external evidence before retry.
- I9. Performance and outcome claims name the measured composition, baseline,
  environment and scope. File-count reduction and faster help do not establish
  better task outcomes.

## 3. Scope and non-goals

### In scope

- Directory regrouping of `loopx/` top-level modules with I3 compatibility.
- An architecture test that pins the `loopx/*.py` count.
- Definition of three distribution tiers and the rule for which code belongs
  where.
- Migration of built-in capabilities to `packages/` behind the existing
  `CapabilityRegistry` provider boundary.
- Optional-extra or bundled delivery of the Node effect runtime for
  `loopx-core`.
- Minimal/standard composition, demand loading, activation, context boundaries
  and matched product/benchmark qualification using the same typed owners.

### Non-goals

- Splitting into multiple Git repositories (see Section 6).
- Changing licences per distribution; all tiers remain Apache-2.0 unless a
  separate licensing RFC decides otherwise.
- Any change to kernel semantics, TS migration order, or stable protocols.
- Removing legacy compatibility facades (`loopx.status`, `loopx.quota`); their
  retirement stays governed by the migration RFC.
- A new model loop, scheduler, plugin system, memory database, benchmark-native
  runner, storage migration, device framework or mandatory daemon. No benchmark
  run, device operation or host promotion is authorized by this proposal.

## 4. Current-system contract

Facts audited on `2f3d13ae9`:

- `pyproject.toml` builds one distribution `loopx` with
  `packages.find(include=["loopx*"])`, ships TS sources and JSON as package data
  for `loopx.control_plane*`, and declares five console scripts.
- `loopx/control_plane/effect_runtime.py` probes Node at first effectful use
  and already produces `node_unavailable` as a typed startup diagnostic; the
  gap is that install documentation and the desktop path treat Node as a hard
  prerequisite for everything.
- `tests/architecture/test_control_plane_import_boundaries.py` rejects
  control-plane imports of presentation, CLI, capability, or benchmark-adapter
  layers with zero exceptions. It does not constrain top-level module count or
  capability → kernel imports.
- `packages/*/extension.toml` plus `loopx.extensions.manifest` define the
  extension lifecycle (readiness, version, default-off, uninstall). This is the
  contract capability packages must adopt; it is not redefined here.
- `docs/reference/extensions.md` already states that a capability is a product
  contract while an extension is a delivery unit. This RFC applies that rule
  to the kernel wheel itself.

Runtime composition audit on `9cae3b28939f72fa4aadab5cfe49e19bcbdab372`:

- [entrypoint.py](../../../loopx/entrypoint.py) has a small version path and
  selected native scheduler follow-ups. [cli_runtime.py](../../../loopx/cli_runtime.py)
  dispatches selected commands and retains a full-parser fallback.
  `performance-diagnosis` is registry-optional but outside the selected-command
  set: a bounded loading seam, not proof all startup is lazy.
- The [unified controller/executor RFC](controller-executor-unified-contract-v0.md)
  owns the governed work contract; [session modes](agent-session-execution-modes-v0.md)
  own managed/attached admission; [DSH/Pi selection](harness-selection-dsh-pi-v0.md)
  owns host qualification. Composition reuses these contracts.
- [Benchmark toolkit](../../../loopx/capabilities/benchmark_toolkit/README.md)
  owns reusable permissions, concurrency and integrity. [Benchmark policy](../../../benchmark/README.md)
  keeps native execution/evaluation with the benchmark; no second launcher is restored.
- The [three-layer protocol](https://github.com/loopx-project/loopx/blob/910ff3bca5c8ff5ee52bd691ae924cc37dbaf05f/docs/reference/protocols/multi-agent-three-layer-minimality-v0.md)
  uses “kernel” for a broader reusable layer. Here, governance kernel names the
  authority boundary and boot closure names a selected entrypoint's required code.
  A reusable runner or presentation facility need not enter every boot closure.

> The tmux multi-agent and auto-research demos are retired. Demo-contract links
> above are pinned to the pre-retirement revision for historical design context;
> they do not describe current entrypoints or shared runtime ownership.

## 5. Proposed architecture

### Ownership and authority

| Distribution | Contains | Owner boundary | Depends on |
| --- | --- | --- | --- |
| `loopx-core` | `loopx/control_plane`, `loopx/cli_commands`, `loopx/semantics`, minimal host adapters under `loopx/hosts/`, `loopx check`, doctor, status | Kernel maintainers | Python ≥ 3.11; Node effect runtime as `loopx-core[runtime]` extra or bundled artifact (D1) |
| `loopx-workspace` | `loopx/chat/`, `loopx/web`, `apps/presentation`, dashboard launcher, desktop shell glue | Frontstage maintainers | `loopx-core` |
| `loopx-capability-<name>` (in `packages/`) | one capability's contract, providers, CLI subcommands, docs | Capability owner from CODEOWNERS | `loopx-core`; optionally other capability packages |
| `loopx` (meta) | no code | Release owner | all of the above, pinned to one release train |

The split metapackage also pins `loopx-cli-compat` on the same release train. This transitional distribution carries the existing full parser and its canary modules. Core retains the console entrypoint and checks the installed assembly before using the fallback. Standalone Core and independently installed companions keep their existing installation and activation boundaries.

This is an installation layout. CLI handlers and host facilities inside
`loopx-core` are not thereby part of every startup dependency closure. Optional
provider distributions keep the existing `packages/<package-id>/` convention;
the capability-package row does not require one capability per provider.

The local [Workspace wheel](../../../packages/loopx-workspace/README.md) adds
Chat, Dashboard and the existing endpoint manager to the same release of
`loopx-core`. It carries the verified browser bundle and opens the registry and
runtime used by Core. Launch is explicit. Core help and task execution leave
Workspace unloaded, and the Workspace loads the assessment executor on a
research analysis request. Package smoke exercises a checked Core task,
readback after installing and restarting Workspace, and Core replay after
removal on File and SQLite. The native App, IM and split public release still
have their own R2/M3 acceptance.

Workspace carries the native Steward session, monitor and report adapters
and the managed Session calendar because they use its original conversation
store. These adapters reuse the Core command parsers and execution owners.
Standalone Core observes pending requests and results at Turn start
through the shared Inbox owner. Peers can request, adopt and return work
through that owner. Only returns to an original Workspace conversation use its
session store. Inbox read routes and receipts retain their scoped identities
when Workspace is added or removed.

Authority does not move: the kernel remains the only writer of Goal/Todo/claim/
lease/quota/effect state. A capability package may only register providers,
capability contracts and CLI subcommands through `CapabilityRegistry`; it never
imports kernel-private modules.

### Governance and runtime ownership

| Boundary | Existing owner and responsibility | Excluded responsibility |
| --- | --- | --- |
| Bootstrap | Entrypoint/CLI routes resolve commands and installed metadata | Goal decisions or provider activation during discovery |
| Governance kernel | Typed Goal, work, quota, runtime and coordination owners: requirements, admission, lease, budget, stop, effect, receipt, settlement and recovery | Model/tool loop, task strategy, UI, transport or scoring |
| Host | Admitted managed/attached provider: model/tools, session lifecycle and observations | A second work ledger or independent permission authority |
| Capability strategy | Nearest outcome owner: planning, context selection, research, recall and review | Overriding mandatory transitions, leases, stop or budget |
| Extension and product surface | Existing lifecycle/registry; frontends and delivery providers consume public-safe projections and submit commands | New plugin machinery or deriving authority from display/private source text |

Placement introduces no capability or provider id: governance remains in
`control_plane`, generic lifecycle in `extensions`, task behavior in its nearest
capability, and optional distributions in `packages/`. Keep new domain-neutral
rules in the existing typed TypeScript owner; Python may adapt but must not
reimplement state rules. A new capability needs an independently useful
provider-neutral caller contract. A real host/device integration owns its
provider-specific execution and recovery, without creating a generic framework.

A planner can recommend work or stride; the owning transition decides admission
and obligations. Presets cannot turn a machine-enforced `must_attempt_work`
contract into prose guidance. The kernel is a cohesive set of domains, not one
large file. The adjacent refactor should localize the next change and preserve
characterized behavior.

### Required mechanisms and optional task methods

Core owns legal scoped work, durable evidence, stop, budget and original-attempt
recovery. Bench, workbench and manager compose specialized workflows around the
same owners. Their absence must not block unrelated authorized core work.
**Yardstick is an independently optional decision method, not a provider or a
mandatory kernel stage.** Methods choose how to reason or measure; providers
supply execution, storage or concrete external operations. Reuse existing
capability owners and `yardstick_enabled`; add no method registry, provider id
or enable switch. Ordinary result validation remains required when a method is
off. Existing records, configured obligations, authority and defaults survive;
method/dependency removal needs its own absence, parity and recovery evidence.

### Presets over the distribution tiers

| Composition | Required content | Explicit optional content |
| --- | --- | --- |
| Minimal | Bootstrap, same governance implementation, one supported authority provider, one qualified execution path, compact status/result readback and recovery | Task capabilities, persistent recall, observers, connectors, workspace UI |
| Standard | Same kernel and compatible ordinary-product composition | Load/activate only the capabilities, hosts, UI/IM services and connectors required by the chosen workflow |
| Research configuration | Pinned minimal or standard composition plus a declared experiment overlay | Only instrumentation or ablations named in the experimental design |

The `loopx` meta-package retains installation compatibility; installed standard
content is not an activation list. Minimal is an executable composition, not a
flag applied after standard fully initializes. A host-free read-only kernel
library does not qualify that executable preset. Exact contents and the first
supported host/authority combination are D2/D5 decisions.

The initial proposed **Standard** selection is `agent-turn-recall` for relevant
prior guidance, `issue-fix` for validated repository changes, and
`pull-request-review` for delivery review. These retain their existing capability
owners and default-off settings; installation grants no source access, starts
no watcher and authorizes no publication or merge. Load only the selected task's
implementation. Basic recovery stays in Minimal without advisory recall.
Yardstick, Stride, research/benchmark machinery and manager routing remain
separate optional additions. This selects the R2 target; the current monolithic
and core-candidate wheels do not yet implement that isolated package selection.

Keep composition, managed/attached mode, host provider, one/two model sessions,
storage provider and benchmark arm independent. Minimal does not imply attached,
standard does not require two model sessions, and research does not mean
ungoverned. Publish only tested combinations and preserve existing mode defaults;
changing composition must not silently change a binding's execution owner.

### Supported host integration decision

Separately installed `generic-cli` host transports consume the existing Turn
wire protocol rather than register a capability. Their supported Python seam is
`loopx.extensions.turn_host`: it re-exports the single kernel owners for signed
request extraction, candidate construction, Goal instance validation and result
validation, and supplies a raw stdio relay over the existing TypeScript process
supervisor. The public `loopx.file_lock` API remains the owner of private
provider-state locking and atomic writes. Neither import grants work authority.

Ark and MemT use these two public modules for their host integration. The
import ratchet records both edges for each host. Finance and JEV still have
private imports tracked as migration debt. Candidate construction,
acceptance, process lifetime and locking stay with their existing owners.

The independently installed Codex provider-routing host uses
`loopx.extensions.chat_service_guard` for its existing authorized restart of
managed Chat consumers. The facade exports only `managed_chat_activation_guard`
and `RuntimeActivationDeferred` from the current runtime activation owner.
Accepted-work observation, exact service identity and the ingress lock stay
with that owner; the package neither reads private Goal state nor copies the
decision. Missing or unsupported Core defers the service restart. The no-service
path remains independent of Core. This one supported public edge is pinned;
it grants no authority to stop a service or add other kernel imports.

The guard's refusal is exactly as narrow as that observation. It holds the
ingress admission lock and refuses to continue while a non-terminal Turn
exists. A pending ingress receipt reserves external input before the provider
delivers it, so it is not a Turn, and the guard does not read the ingress
receipt ledger. A pending `loopx_queue` or `loopx_inbox` receipt therefore
passes through, while a queued Turn is refused with `chat_work_pending`.

The stdio relay cancels its owned process group on parent EOF, SIGTERM or
SIGINT and waits for the existing supervisor's cleanup before exiting. POSIX
process-group behavior and Windows best-effort tree cleanup retain their
existing qualification boundary. It is process supervision, not a sandbox;
operator-selected tools retain only their already authorized effects.

A configured local caller can use `start-goal --execute` to submit one goal
sentence and run the first checked task in a fresh project. Selecting
`--host codex-cli` uses the installed Codex CLI with read-only tools by default.
An explicit `--write-dir` binds one project directory to the Goal and Task write
scope. The native adapter confines file writes to that directory through an
invocation-local Codex permission profile. The checker and its verification
rules stay outside the writable directory. The generic route accepts its
approved adapter. Both routes require
the caller's independent check and recover through the original executor.
For an opt-in two-role first task, use
`--codex-controller-worker-preview WORKSPACE_SUBDIR --timeout-seconds SECONDS`
in place of `--write-dir`. This profile starts fresh Controller and Worker
sessions, uses the existing directory as the exact Goal and Task write scope,
and turns off automatic context for that Turn. The Controller stays read-only.
The original launch binds the directory and deadline. Use the same request to
recover its Turn, or inspect that Turn to read the effective role configuration.
If the caller retained the instance ID when it lost the launch reply,
`turn inspect-journal --goal-id GOAL --agent-id AGENT --turn-instance-id INSTANCE`
reads the unique original journal without launching or resuming work.
Workbench can use that address for a read of a known Controller conversation.
Core still checks the original native session and Goal lifetime. Sending input
uses the verified Turn key returned by readback.

For an existing scoped Codex role task, `turn run-once --todo-id TODO
--validation-from-task` reads an independent executable from the selected
Todo's current declaration. This profile accepts one executable without
arguments, outside the Worker directory. The Turn pins the original
validation declaration and checks the Todo again around validation. Use the
same validation source when resuming that Turn.

Before first registration the native route looks for Codex on PATH. Adapter
and check commands resolve from the task directory on POSIX and are checked
for explicitly absolute paths on Windows. An unavailable program is
reported before creating local Goal state or dispatching work, so the caller
can correct the launch configuration and retry. First registration checks the
caller's local Node even when the Effect daemon is already running. A missing
or unsupported version reports `node_unavailable` and directs the caller to
repeat the original command after setup. The entry uses the existing
Goal, Todo, lease and Turn owners and defaults to project-local runtime state.
Registration records the original operation and storage target before the
initial source is written. The identical request can supply a missing initial
source when the authority owner still needs it, and can recover the original
task and Turn. The native operation records its selected host and any approved
directory in the request identity. An existing generic operation retains its
original identity.
Settled work returns the recorded result even if the original executables
have been removed. The ordinary guided
entry continues to handle interactive hosts and connected projects.

### Responsibility and installation acceptance

Directory regrouping and distribution splitting have separate acceptance.
For each move, show the rule's single owner and changed callers, import direction,
remaining compatibility seams and the failure-to-owner diagnosis path. For each
distribution, verify clean minimal installation, optional-package absence,
upgrade and rollback through its supported commands. Use the TS migration
payoff table for cross-runtime cost; do not introduce a parallel scorecard.

The file-count ratchet remains an architectural guard, not the optimization
objective. Moving a file while retaining its shim does not reduce that count;
combining unrelated responsibilities to meet it is not a successful refactor.
Measure representative change locality and installation cost separately.

Standalone Core holds the benchmark catalog and its referenced four-arm
contract. The matching [Benchmark Toolkit wheel](../../../packages/loopx-capability-benchmark-toolkit/README.md)
owns the existing execution modules and CLI adapters. The capability catalog
reports availability from matching installed files, and ordinary discovery
leaves execution unloaded. An explicit benchmark command or scoped Workspace
analysis request uses the original toolkit. Installing or removing the wheel
preserves the existing task and analysis records. The ordinary distribution
continues to bundle the same implementation. This qualifies a D2 package
boundary for the tested toolkit journey. Benchmark-family execution, public
release and model-visible overhead have separate acceptance.

### State model and schema

No canonical record changes. The only new durable artefact is the architecture
fixture:

```text
tests/architecture/top_level_module_budget.json
{ "schema": "loopx_top_level_module_budget_v0",
  "baseline_commit": "<sha>",
  "max_top_level_modules": 148,
  "allowlist": ["__init__.py", "entrypoint.py", "cli.py"] }
```

`max_top_level_modules` may only be lowered in a PR that also moves files. The
allowlist names modules that must remain at the top level for entry-point
reasons.

### Command or event lifecycle

Moves are executed per group with this fixed sequence:

1. `git mv` the group into its package (`loopx/chat/`, `loopx/hosts/`, or
   `packages/loopx-capability-<name>/src/`).
2. Inventory public imports and active internal callers. Re-export established
   public names at the old path with `DeprecationWarning` once per process.
   Update internal-only callers and remove the old entry; name any necessary
   migration bridge and its removal condition.
3. Remeasure top-level files, including retained shims, and lower
   `max_top_level_modules` only by the actual net reduction.
4. Run the import-boundary tests, the budget test, `loopx check` on touched
   docs, and the package smoke lane.

A move PR that fails any of these is not mergeable; a move PR that changes
behaviour is rejected as out of scope.

### Provider or extension contract

Capability packages adopt the existing `extension.toml` contract without
extension. The single new rule: **a capability under `loopx/capabilities/` that
has no kernel caller on `main` must move to `packages/`** before it accepts new
features. The kernel-caller inventory is the 52 import sites named in Section
2; each one is either retargeted to a registry lookup or documented as a
retained core capability (D2).

### Demand loading and context

1. **Resolve:** read local versioned metadata generated at build/install or
   explicit extension registration. Top-level help, command listing and unknown
   command rejection must not scan repositories, import every provider or use
   the network. Duplicate registrations and stale/incompatible metadata are
   reported; precedence is explicit, never import-order dependent.
2. **Load:** import the selected command and its dependency closure. Detailed
   command help may load its own parser, but not activate execution services.
   Optional imports stay behind their owning route, including fallback paths.
3. **Activate:** validate installed/enabled/ready state and scoped permissions,
   then start required services through their existing lifecycle owner. Missing
   optional code reports how to install/enable it. Missing required authority
   or runtime fails closed. Kernel import/help must not require Node; effectful
   commands retain this RFC's typed `node_unavailable` boundary.
4. **Provide context:** render the existing governed work contract for the
   selected work and executor. Reuse full-first, differential continuation and
   recovery semantics from the unified controller/executor design. Required
   reads and source completeness remain binding.

A Worker launched by a built-in Host receives task requirements, scoped
authority, and the original read route. Todo-authoring CLI templates and the
ordinary delivery mode's quota spend instructions stay with the outer executor
in the complete captured contract, while standard Worker disposition conditions
for owner-only blockers and one-segment execution are delivered through checked
prompt guidance (custom rules and non-ordinary modes keep original rule text). Work, repair, and stop conditions remain
available to the Worker. Unconfigured memory recall and empty pre-turn
observations expose their current scoped status in this view. Their full
receipts stay in the original capture, with observations, failures, required
reads and unfamiliar data still delivered when present.

Work context carries the selected task, scoped User Todos and their read
provenance. For both registered Todo read formats, the field dictionary stays
with the canonical Todo reader. Existing captures remain available under
their original digests.

An ordinary admitted task presents its work, scope and validation to the Worker.
Matching ready lease preparations stay with launch and settlement. Unready,
inconsistent and unfamiliar preparations remain visible.
Operators read release readiness and completed-work maintenance through
quota/status or the original capture. Task context omits these maintenance
directions.

Context reuse must be invalidated by relevant source/requirement revisions,
session generation changes, compaction or lost acknowledgements. A smaller
packet cannot be treated as proof the executor has the prior context. Recover
through the owning contract when continuity is unknown. Capability instructions
are supplied when applicable; authority is never inferred from prompt text.

The Standard CLI composition has three source-built capability wheel
candidates, `loopx-capability-agent-turn-recall`,
`loopx-capability-pull-request-review`, and `loopx-capability-issue-fix`.
Install them together with `loopx-core[standard]` or add each alongside the
matching Core release. The extra pins these three packages to the Core version.
Core and each add-on own
disjoint files and keep existing capability IDs, configuration and runtime
owners. Independent provider packages use the public capability boundary above.

Discovery reads metadata on its own. The existing Goal/Agent opt-in loads
recall when installed, and outcome ingest retains its own recovery path.
The `pr-review` command uses its existing exact-head queue and checkpoint.
An explicit Issue Fix selection in a Core environment loads the matching
workflow and presents its existing candidate admission. Ordinary Core goal
previews stay free of its command templates. Generic PR-wait observation and
previously acknowledged review reconciliation remain in Core, with public PR
lifecycle code loaded for the selected observation or reconciliation. Existing
work and checkpoints survive add-on removal. The full Standard workspace and
published split release still need qualification.

Optional observers consume committed events or bounded projections. Their
latency must not enter admission/settlement transactions unless the existing
contract explicitly requires their receipt. Batch best-effort telemetry only;
do not defer authoritative receipt persistence, weaken fsync/transaction
guarantees or cache stale permission/lease decisions to meet a timing target.

For an admitted ordinary task, the built-in Worker view omits known empty
Todo summary lanes. The selected task, nonempty lanes, counts, references and
upstream truncation remain visible. The signed source and original reader
retain the complete summaries for recovery and diagnosis.

### Governed lifecycle and external effects

Use existing Goal/Agent/work/Turn identities, revisions, leases, effect ids and
receipts through the unified work contract. Resolve composition, verify
requirements and authority, admit work, execute through the bound host, validate
and persist evidence, settle once, then deliver/read back through the owning
channel. Each step uses its existing legal transitions and replay rules;
this description adds no competing status enum or transaction coordinator.

An explicit `turn run-once --execute` with a compatible generic CLI adapter
and an independent validator can prepare an eligible Todo's missing lease.
The Host reuses the ordinary claim and reads back that same Todo before
dispatch. The claim and launch share one Turn identity. Recovery uses the
lease generation captured by the original attempt.

An executor crash, a lost effect acknowledgement and a lost result-delivery
acknowledgement are different recovery cases. An operation provider must expose
whether an effect can be reconciled and retried safely. Unknown external state
holds further dependent effects for readback or intervention; “not observed”
does not mean “not executed.” Device idempotency, physical interlocks and
compensation remain provider responsibilities, not invented kernel guarantees.

After a generic CLI result is durably recorded, the original Turn can resume
validation or settlement without the adapter command or its request schema.
The caller retains the approved workspace and supplies the independent checker
if validation is pending. An already settled Turn reads back its saved result.
If the recovery owner requires a Host attempt, the caller must supply the
adapter before admission can advance.

Model cancellation, process termination and confirmed device stop are separate
facts. A stopped model must not produce a “device stopped” claim without device
evidence. Providers needing persistent supervision cannot be unloaded while
effects are unresolved. Result acceptance, transport delivery and the user's
readback must also retain their existing distinct evidence.

### Product and benchmark execution

For standalone Core, `loopx-capability-research` takes **Explore** as its
primary optional workflow (moving heavy Explore orchestration, multi-branch/frontier
planning, harness/episode replay, source reconciliation, and the `explore` CLI
surface out of Core) together with the standalone `deepresearch` evidence ledger
and `external-evidence` commands. Core retains only Explore's canonical
result-event contract, lightweight projection, machine/goal configuration
adapters, and Goal permission and settlement validation (`loopx-core` keeps
ordinary turns lazy and independent of `loopx-capability-research`). Installing
the wheel grants no extra Goal write authority. Parent-admitted
`external-evidence` projects sanitized public-safe references into enabled same-goal
Explore nodes without automatic provider execution, and `deepresearch` citation
reports expose a one-way, idempotent, read-only export (`explore import-citations`)
so local paths, private sources, and report prose stay inside
`.loopx/deepresearch/` while standalone `deepresearch` commands continue reading
existing ledgers unchanged. The Core catalog binds `explore`, `deep-research`,
and `external-evidence-research` to `loopx-capability-research` and reports
readiness, missing-file/version diagnostics, and install hints passively.

Follow the [long-horizon research program](long-horizon-harness-benchmark-research-program-v0.md):
native/plain controls, passive observation, governed execution and ablations
have explicit identities. A native control receives no LoopX instructions or
hooks. Passive observation must qualify non-interference. Governed arms use
the same qualified composition and transitions as product tasks; an ablation
that changes governance is a named experimental variant, never a product default.

Freeze product/host versions, resolved composition, model and sampling settings,
skills/tools, initial state, budget, checkpoint/recovery policy, dataset and
verifier versions. Scope memory by run/arm and prohibit cross-arm contamination.
Report controller, executor, compaction, retry, recovery and human-intervention
costs as well as task outcomes. Native runners/verifiers retain task semantics
and scoring. Performance work cannot bypass toolkit permission/integrity checks
or publish raw tasks, trajectories or verifier logs as public product evidence.

Long-horizon product qualification additionally needs evidence that later work
improves an already useful initial result or changes a decision. Deliberately
weakening the initial result, adding more text or running longer is not progress.

## 6. Alternatives and design choices

| Alternative | Why not chosen now |
| --- | --- |
| **Split into several Git repositories** | Violates I1 during the TS transaction cutover: kernel semantics change daily and downstream repos would break on every change. Multiplies CI, release and review cost while review capacity is the scarce resource. Reopen only via a separate decision RFC when kernel migration is complete and a package has independent maintainers. |
| **Keep one wheel, add extras only** | Reduces install weight but leaves the flat namespace and the two packaging conventions in place; contributors still cannot find boundaries. |
| **Move everything to `packages/` at once** | Breaks I3 for many callers simultaneously and mixes behavioural risk into a structural change. Per-group moves with I3 compatibility are cheaper to review and to roll back. |
| **Bundle Node into `loopx-core` unconditionally** | Solves I5 but makes the kernel wheel platform-specific and large. Kept as option D1 alongside the optional-extra approach. |
| **Separate minimal and standard engines** | Duplicates state transitions and breaks product/benchmark parity. |
| **Make every governance rule a plugin** | Budget, stop, lease and settlement could disappear with a preset. |
| **Use an upstream agent runtime as the LoopX kernel** | Model execution can be a host provider; it does not replace LoopX work authority. |
| **Require one daemon or remote service for every composition** | Adds lifecycle and deployment cost to bounded local use; any optional daemon remains under its existing contract. |

Pi demonstrates a small agent core with tool/event execution and explicit
context transformation separate from the coding product. DSH demonstrates
shared runtime composition through multiple presets and a self-contained
minimal SDK bundle. At the pinned revision, DSH web minimal and standard use
the same agent-preset package with different plugin lists; minimal includes
persistent shell, image reading and compaction. Its SDK minimal also supplies
working-directory state and persistence with optional configured MCP resources.
These are composition examples, not evidence that DSH has exactly two engines
or that LoopX's headless adapter and DSH plugin correspond to those presets.
Borrow the explicit boundaries, without adopting Cordis, upstream permission
defaults or a new LoopX model loop. Pinned source inventories remain in Git history.

## 7. Safety, privacy, and compatibility

Ordinary C1 composition and replay use shared Explore guidance and exact
context references. An empty read with graph and planning disabled returns
the existing disabled view before loading the graph projector. A scoped
Explore read loads Yardstick when its graph is available and the Goal enables
evaluation. Settings, evidence identities, and recovery remain with the
current Goal and Explore owners.

- **Default-off / feature-off parity:** absent `loopx-workspace` or capability
  packages behave like the existing extension off state (I4). No command
  silently falls back to another implementation.
- **Public/private boundary:** unchanged. `loopx check` continues to scan every
  package; moving a file does not change its scan class.
- **Legacy readers/writers:** import shims (I3) cover established public Python imports. Console
  scripts keep their names; `loopx` meta-package keeps `pip install loopx`
  working identically for one minor release.
- **Mixed versions:** the meta-package pins all tiers to one release train.
  Mixed-version installs are unsupported and reported by `loopx doctor`.
- **Fail-closed:** an effectful command without the runtime extra fails with
  `node_unavailable`; it never proceeds without the TS kernel.

Host availability, installation and capability declarations are observations,
not grants. Preserve Goal/Agent/workspace/delivery scope through provider calls.
No required context or stop/budget rule becomes optional with a preset.
Unmigrated CLI routes retain fallback until parsing, global options, output,
errors and exit codes qualify; incompatible versions fail before dispatch.
Retire the full parser only after every supported command has migrated and
help and diagnostic parity pass. Never run two writers against one binding
to make a mixed-version rollout appear available.

## 8. Migration and rollback

| Step | Gate | Rollback |
| --- | --- | --- |
| Budget test added at current count | none; additive | delete fixture |
| `chat_*` → `loopx/chat/` with I3 compatibility | import-boundary + budget + smoke green | revert PR and caller updates; retain required public shims |
| `*_goal_mode` → `loopx/hosts/` with I3 compatibility | same | same |
| Publish `loopx-core` / `loopx-workspace` / meta `loopx` | package-smoke lane installs each on a clean runner | unpublish pre-release; `loopx` meta keeps old layout one release |
| Capability package moves | per capability, kernel-caller inventory resolved | revert one package |
| Shim removal | one minor release after the move; deprecation recorded in update notes | not applicable; requires migration by callers |

Before changing an active binding's composition, check compatibility, quiesce
its execution owner and reconcile outstanding effects. Verify the new owner
and resolved composition before resuming; never hot-swap across an active
lease. Rollback uses the same reconciliation and retains durable state.
Any later irreversible data change needs a separate migration/export gate.

Rollback of these structural/composition changes requires no data migration.
For existing standalone `.loopx/deepresearch/` ledgers, active runs keep their
existing read, continuation, close, archive, and rollback semantics in
`loopx-capability-research`; open sessions can close in place or project
sanitized citation references one-way into an enabled Goal's Explore graph
without mutating `.loopx/deepresearch/`. Uninstalling
`loopx-capability-research` preserves Goal Explore logs, Goal permissions, and
standalone research ledgers so the environment can roll back to bare
`loopx-core` cleanly or resume by reinstalling the matching wheel.
Default changes need explicit owner decisions and release notes; this proposal
changes no current default.

## 9. Validation and acceptance

| Claim | Test or evidence | Required result | Boundary / exclusions |
| --- | --- | --- | --- |
| Top-level module count never grows | `tests/architecture/test_top_level_module_budget.py` | fails when `len(loopx/*.py) > max_top_level_modules` | Does not judge module quality |
| Old imports keep working after a move | import tests for every moved public name | pass with one `DeprecationWarning` | One minor release only |
| Kernel-only install without Node | Install only the Core wheel. With Node unavailable and no running Effect runtime, run `loopx --help` and `loopx status --format json` in a fresh project and with a valid empty registry | Exit 0, report zero goals, and report that the projection envelope is unavailable | Full Goal status and projection cache operations still require the Effect runtime |
| Effectful command without Node fails typed | Same runtime conditions, using `loopx --format json connect --project . --no-global-sync` in a clean project | `node_unavailable` diagnostic, non-zero exit, and no registry creation | A prompt-only command can complete without entering the Effect runtime |
| Absent capability package = off state | install `loopx-core` only; `loopx capability list` | capability reported unavailable, core commands unaffected | — |
| No kernel truth duplicated | import-boundary tests + review of `packages/*/src` for kernel-private imports; interim guard: `tests/architecture/test_package_kernel_import_ratchet.py` pins every `loopx.*` import under `packages/*/src`, fails on an unreviewed new edge, and requires a retired edge to lower the pin in the same PR | zero private-kernel violations | Static imports only. Ark and MemT use the supported public host interfaces. Finance and JEV retain pinned migration debt. Acceptance requires retiring private imports alongside a passing ratchet |
| Meta-package parity | `pip install loopx` then existing full smoke | identical to pre-split smoke | — |

The seven structural rows above remain required for their move/package
milestones. Runtime and journey qualification adds the following rows.

These rows are proposed acceptance criteria, not claims of passing evidence.
Deterministic fixtures cover semantics independently of observed implementation
output. Live, performance and promotion evidence are reported separately.

| Id / claim | Test or evidence | Required result | Boundary |
| --- | --- | --- | --- |
| V1 / demand loading | Import/process/network tracing for import, help, listing, unknown command and a selected route, under both presets | Only declared dependency closure; no optional activation | Does not prove execution performance |
| V2 / authority parity | Characterization and negative tests for requirements, stale claims, stop, budget, replay and settlement | Identical legal/illegal transitions in both presets, exactly one settlement | No authority bypass in minimal |
| V3 / CLI compatibility | Differential supported-command corpus, including fallback and missing Node/provider cases | Stable parsing, output contract, exit codes and actionable failures | Unmigrated routes are explicitly listed |
| V4 / managed minimal | One real managed task, injected interruption, restart, evidence validation and result readback | Same identity and reconciled effects; no duplicate dispatch of confirmed work or settlement; recovery costs recorded; accepted result reachable | One qualified host is enough initially; mock-only execution is insufficient |
| V5 / context continuity | Initial context, unchanged continuation, source revision, compaction and lost-ACK cases | Complete required context or explicit recovery; stale context rejected | Token reduction measured separately |
| V6 / standard journey | Original App/IM request, correction/pause, resume, completion and return | One execution owner; visible accepted result and costs; no silent destination change | Each frontend/provider qualifies separately |
| V7 / research and peers | Useful initial result followed by evidence-backed improvement; peer result return and adoption after owner recovery | New outcome or justified decision revision with attributable evidence | More time, peers or prose alone cannot pass |
| V8 / benchmark fidelity | Frozen matched runs, native/passive/governed boundaries, memory isolation and full cost ledger | Native semantics intact; C0–C4 evidence follows the research/diagnostics owners | No score or causal benefit is claimed by this RFC |
| V9 / physical effects | Simulator/fault injection, then explicitly authorized provider-specific live qualification | Lost ACK reconciled, duplicate actuation prevented where guaranteed, device stop independently confirmed | No universal exactly-once or emergency-stop guarantee |
| V10 / overhead | Repeated paired cold-process and warm-path measurements on a named environment | Report median/p95, RSS, modules, file I/O, Node startup/IPC, bytes and model tokens; no durability regression | R0 sets numeric budgets; no paid task run required for CLI baselines |

Candidate local-development targets are import below 50 ms, top-level help below
100 ms and selected command help below 200 ms at p95. They are D6 proposals,
not verified results or portable CI thresholds. Define interpreter startup and
cache conditions, sample count and machine/runtime versions before adopting
them. Measure real status/admission/settlement latency separately on
representative small and large state, including SQLite contention/recovery;
do not apply a CLI-help target to those operations or subtract their required I/O.

## 10. Operational contract

- `loopx doctor` reports the installed distribution set and versions and flags
  mixed release trains.
- `loopx capability list` distinguishes "not installed" from "installed, not
  ready".
- Release notes name public import moves and each retained shim’s expiry release.
- No new daemon, storage or network surface is introduced.

Readback also names the resolved composition/versions, selected host and
session mode, required versus optional providers and why a component loaded.
Reuse current diagnostics/projections; do not add a status database. Distinguish
missing prerequisites, stale authority and uncertain effects. Record startup
and Turn overhead separately; observer failure does not rewrite committed
results, while required evidence/delivery receipts remain governed by their
owner. Capacity/backpressure and recovery retain existing work/host contracts.

## 11. Normative delivery plan

| Milestone | Shipped behavior | Entry gate | Exit evidence | Rollback |
| --- | --- | --- | --- | --- |
| M0 | Budget fixture and test at the current count; RFC index entry | this RFC accepted; remeasure the fixture baseline | budget test green; count pinned | delete test |
| R0 | Characterized `performance-diagnosis` selected route and measured loading seam | Current route/owner/dependency map; D6 measurement decision; independent of package publication | V1/V3 for this route, V10 baseline; unchanged behavior | Revert route extraction |
| M1 | `loopx/chat_*` → `loopx/chat/` with I3 compatibility; budget lowered by net reduction | M0 | Section 9 rows 1–2 | revert |
| M2 | `loopx/*_goal_mode` → `loopx/hosts/` with I3 compatibility | M0 | rows 1–2 | revert |
| M3 | `loopx-core` + `loopx-workspace` + meta `loopx` published as pre-release; Node as extra or bundle per D1 | M1, M2; D1 decided; selected D2/D5 composition mapped | rows 3–4, 7; repeat qualified R1/R2 journeys against clean split-package install | Unpublish pre-release |
| R1 | Opt-in executable minimal with one real managed Turn, restart and result readback | R0; selected D2 contents and D5 host/authority; may qualify source composition before M3 | V1–V5/V10 for the supported combination; source evidence alone does not qualify split-package installation | Return to previous qualified composition after reconciliation |
| R2 | Standard uses the same kernel and activates one chosen product workflow | R1; existing frontend/session admission; may qualify source composition before M3 | V2/V5/V6/V10 and feature-off parity; repeat cold-install journey at M3 before claiming split-package qualification | Disable opt-in composition, retain state |
| M4 | First capability without kernel callers moved to `packages/` | M3; D2 inventory | rows 5–6 | revert package |
| M5 | Remaining eligible capabilities moved; public shims from M1/M2 removed after the documented compatibility window | M4 | full smoke identical | not applicable |
| R3 | Matched product-path benchmark and a long-horizon/peer journey | R1 or R2 for the selected surface; frozen design and separate run authorization | V7/V8, complete costs, privacy and existing C0–C4 qualification | Retire experimental overlay, retain bounded evidence |
| R4 | One real external-operation provider with reconciliation and stop readback | D7; named operation owner and explicit operation authorization | V9 plus inherited governance gates | Quiesce/reconcile before disabling |

M0–M5 retain the original distribution milestones; R0–R4 are their runtime and
journey qualification slices in this same plan. R0 can ship before directory
moves; it does not qualify the kernel. R3/R4 are optional and do not block a
qualified CLI or managed task. No unused provider, field or framework is added
ahead of its real caller. Report the applied/deferred adjacent refactor in each PR.

- Checkpoint moved to the execution ledger: [Core discovery checkpoint (2026-11-19)](ledger/monorepo-distribution-split-v0/2026-11-19-core-discovery-checkpoint.md).

<a id="subtraction-gate"></a>

### Subtraction Gate & Anti-Context-Gravity Rules

Empirical measurements at `main@f15ebdd16b` and on C1 PR `#8266` (`+26,672 / -4,561`
across `289` files, net `+22,111` LOC) show that module splitting and execution
unification fail to shrink the repository unless every delivery slice passes an
explicit subtraction gate (paired with [the Controller RFC subtraction gate](controller-executor-unified-contract-v0.md#subtraction-gate)).

#### 1. Why "unification" PRs grew net LOC (four measured drivers)

In `#8266`, net code and documentation expanded across every layer:

- **Append-only bilingual RFC and ledger logs (`+9,564` net lines in `docs/`):**
  `+9,715 / -151` under `docs/`, including `+7,749` across `14` files in
  `docs/architecture/rfcs/ledger/` and `+1,218 / -35` in RFC/annex diffs (`+5,874`
  in `2026-10-30-c1-source-convergence.{md,zh-CN.md}` alone), turning chronological
  logs into pseudo-proof.
- **Combinatorial old × new mode matrix tests (`+9,976` net lines in `tests/`):**
  `+12,074 / -2,098` across `142` test files multiplying full fixtures over
  `loopx_turn_envelope_v0`, `--context-delivery off`, and the unified schema.
- **Additive compatibility adapters in runtime/CLI (`+2,236` net lines in `loopx/`):**
  `+4,224 / -1,988` across `92` files adding shims (`raw_quota_turn_view`,
  `compose_turn_decision_with_raw_envelope`, `--context-delivery off` branches in
  `loopx/cli_commands/quota.py`, `quota_presentation.py`, `quota_capture.py`, and
  `quota_context_reader.py`) that reconstruct legacy `v0`/ordinary views instead of
  retiring replaced producers.
- **Cross-language Python ↔ TS wrapper duplication:** `loopx/cli_commands/`
  (`+1,639 / -645`), `loopx/control_plane/*.py` (`+1,167 / -685`), and
  `loopx/control_plane/*.ts` (`+1,080 / -532`) retaining Python orchestration
  wrappers alongside TypeScript owners.

Open unification PRs `#8484` (`+1,979 / -174`, `41` files) and `#7568`
(`+6,230 / -349`, `56` files) exhibit the same additive-facade bias, in contrast
to focused spec updates (`#8749`, `+538 / -2`, merged) and the structural/CI
burden tracked under `#5072` and `#8787`.

#### 2. Context gravity vs. scar-preserving subtraction

At `main@f15ebdd16b`, tracked code/script files total `~1.79M` LOC (`1,785,239`
lines across `loopx/`: `1,864` files / `~658k` LOC; `tests/`: `1,956` files /
`~727k` LOC; `examples/`: `688` files / `~204k` LOC; plus `apps/`, `packages/`,
`scripts/`, and `benchmark/`), alongside `152` files (`~11.5k` LOC) under
`docs/architecture/rfcs/ledger/` and `~3,990` lines of historical Appendix A
diaries in this RFC.

- **Context gravity:** Placed inside a `1.79M`-LOC tree, frontier models treat
  stale top-level files, historical flags, and transitional shims as fixed
  infrastructure and wrap new facades around them rather than deleting old paths.
- **Scar-preserving subtraction:** LoopX's durable moat is not line count or
  wrapper breadth; it is **four irreplaceable kernel invariants** — (1) exclusive
  leases and writer/generation fencing, (2) default-deny authority and ACL/scope
  isolation, (3) once-only idempotent settlement receipts, and (4) same-origin
  counterfactual checkpoints and evaluation ledgers — plus its
  **failure-counterexample test corpus**. Small-kernel splits must preserve those
  invariants and failure counterexamples while actively deleting dead pilots,
  top-level wrappers, and unreferenced scripts.

#### 3. Concrete retirement backlog and ratchet rules

1. **Pre-Turn pilot CLI retirement.** [#8884](https://github.com/loopx-project/loopx/pull/8884)
   retired 15 superseded pilot commands and four flat `loopx/codex_cli_*.py`
   modules, and lowered the top-level budget from 127 to 124. The live
   `codex-cli-bootstrap-message` and `turn_driver/codex_cli.py` still have callers.
2. **Remaining top-level `chat_*` and `*_goal_mode` migrations.** M1 places
   the internal action normalization and Goal lifecycle action modules under
   `loopx/chat/`. This removes two flat names and lowers the budget from 124
   to 122. M1 still needs to migrate the remaining Chat modules under I3.
   M2 still moves host mode packages under `loopx/hosts/`. Each net removal
   lowers [`top_level_module_budget.json`](../../../tests/architecture/top_level_module_budget.json)
   by the same count in that PR. The Core wheel already excludes both Chat
   paths, so this move reduces the source directory count.
3. **Unreferenced `examples/` scripts and source-text-pinning smokes.** Prune
   unreferenced scripts under `examples/` (`200` unreferenced `.py` scripts /
   `45,504` LOC; `209` scripts / `47,325` LOC across `.py/.sh/.mjs/.js/.ts` on
   `main@f15ebdd16b`) and retire the `14` `examples/cli-*-command-modularization-smoke.py`
   files that pin internal Python import/helper text instead of shipped CLI
   invariants per [good-smokes](../../development/good-smokes.md).
4. **Bounded RFC and ledger discipline.** New normative specifications and
   `ledger/` entries must be compact boundary, invariant, retirement, and evidence
   tables rather than multi-thousand-line chronological logs (historical diaries
   from earlier revisions stay in Git history rather than RFC bodies).
5. **Exit-gated compatibility views and I3 shims.** Beyond I3's bounded one-minor
   public-import window, any transitional `v0` projection (`loopx_turn_envelope_v0`,
   `raw_quota_turn_view`), `legacy_fallback` path, or off-mode flag
   (`--context-delivery off`) must name its active consumer and deletion
   milestone. Distribution or mechanism convergence is incomplete until duplicate
   producers and combinatorial flags are retired.
6. **Direct physical deletion & mainline ratchets.** Aligned with `#10640`
   (Python line-ceiling ratchet), `#10615` (anti-bloat pseudo-refactor gate),
   `#10311` (legacy Dashboard test decoupling), `#10535` (unified config
   pipeline), and `#9852` P2-1 (`<150K LOC` `loopx-core` split via
   `importlib.metadata.entry_points` and twin-module removal), retire replaced
   surfaces directly via `git rm` instead of creating `deprecated/` directories.

## 12. Open decisions

1. **D1 — Node delivery for `loopx-core`.** Owner: kernel maintainers. Options:
   (a) `loopx-core[runtime]` extra that documents Node as prerequisite; (b)
   bundle a pinned Node runtime as a platform wheel; (c) both, with (a) as
   default. Recommendation: (c). Evidence needed: wheel size and platform
   matrix from the package-smoke lane. Deadline: before M3.

   Effect and OAR currently require Node.js 24.21.0 or newer. The Split Release
   Candidate workflow builds from an existing Python prerelease tag and uploads
   a verified artifact to GitHub Actions. The public Release Artifacts workflow
   builds the monolithic Python distribution. A split candidate requires one
   sdist per distribution and one metadata-only meta wheel. Each pinned
   companion can include multiple wheels with distinct tags. The isolated
   install checks a compatible wheel per distribution against the release
   checksums. A bundled runtime still requires installation evidence on each
   supported platform before M3.
   [Runtime policy](../../../loopx/control_plane/runtime/node_version.ts),
   [candidate workflow](../../../.github/workflows/split-release-candidate.yml),
   [public release workflow](../../../.github/workflows/release-artifacts.yml),
   [artifact verifier](../../../scripts/release_artifacts.py)

2. **D2 — Which capabilities remain in core.** Owner: kernel + capability
   maintainers. Input: the 52 kernel-side import sites. Recommendation: keep
   only capabilities that the Turn driver, quota or heartbeat prompt require at
   runtime; everything else is a package. Resolve accidental eager imports
   through the registry rather than treating their existence as proof of core
   need. Record exact install/load/activation closures for minimal and standard.
   Deadline: selected composition before R1/M3; full inventory before M4.
3. **D3 — Shim lifetime.** Owner: release owner. Options: one minor release
   (recommended) or two. Deadline: M1.
4. **D4 — Index placement.** Whether this RFC is listed under "Control-Plane
   Kernel, State, And Migration" or "Runtime, Capability, And Collaboration
   Integration". Recommendation: kernel section, since the budget test and
   `loopx-core` boundary are kernel-owned.

5. **D5 — First executable composition.** Owner: runtime/host and authority
   maintainers. Choose the exact minimal host/storage combination and standard
   mapping under the existing package scheme. Recommend opt-in minimal and
   the smallest already qualified managed path, retaining current defaults.
   DSH/Pi qualification stays with its selection RFC. Evidence: V4 recovery and
   session continuity before R1 exit, package readback before M3.
6. **D6 — Performance budgets.** Owner: performance maintainers. Choose
   machine-specific p95 budgets or relative regression limits; recommend the
   Section 9 candidate budgets with explicit process/cache/sample conditions.
   Evidence: reproducible R0 baseline; derive real Turn budgets independently.
7. **D7 — External operation caller.** Owner: operation-provider maintainer.
   Choose one concrete caller or defer physical qualification. Recommend no
   device framework before a real caller. Scope, idempotency/readback/stop
   contract and operation authorization are required before R4.

The added recommendations do not close D1–D4 or approve any new default.
Approval needs a reviewed decision, not implementation progress or silence.

---

## Appendix A: Execution ledger (non-normative)

Execution checkpoints live in [`docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/`](ledger/monorepo-distribution-split-v0/2026-11-19-core-discovery-checkpoint.md) rather than inside this specification body:

- [Core discovery checkpoint (2026-11-19)](ledger/monorepo-distribution-split-v0/2026-11-19-core-discovery-checkpoint.md)

*(Historical chronological diary logs, decision/evidence dumps, and incident notes in Appendices A–E from prior revisions were pruned during RFC streamlining and remain preserved in Git history.)*
