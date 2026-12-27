# Host Integration Surface v0

LoopX host integrations let an agent host use the LoopX control
plane without becoming a second LoopX runtime. The compatibility
baseline remains the CLI. Hook, MCP, and server adapters are thin facades over
the same registry, active state, run history, quota, todo, gate, optional
lease, and public/private boundary contracts.

The v0 protocol contract is intentionally small: thin hook activation,
lifecycle reads, controlled todo/gate writes, optional explicit lease writes,
compact status projection, CLI fallback, and public/private boundary
invariants. It does not prove that any adapter is installed, and it does not
grant write authority beyond the existing CLI-equivalent LoopX
lifecycle.

Codex App slash command parsing is covered by
[`codex_app_host_command_registry_v0`](codex-app-host-command-registry-v0.md):
the host recognizes `/loopx`, `/loopx <goal text>`, and `/loopx-global-*`
before ordinary chat, then hands off to the same CLI-backed lifecycle.

## Roles

| Surface | Job | Must Not Do |
| --- | --- | --- |
| Hook activation | Start a host turn with the current LoopX lifecycle contract and route the agent toward `quota should-run`. | Embed stale project policy, schedule hidden work, or replace the user's visible TUI/control surface. |
| MCP adapter | Expose read and controlled write tools to a host that already understands tool calls. | Store raw transcripts, bypass LoopX CLI semantics, or invent host-specific permission rules. |
| Loopback server adapter | Provide compact status and controlled write endpoints for local dashboards or host runtimes. | Bind remotely by default, publish private state, or make browser/frontstage/server writes authoritative without CLI-equivalent dry-run. |
| CLI fallback | Preserve a deterministic path for every read and write when the hook/MCP/server layer is absent or unhealthy. | Become a hidden headless execution path for TUI-first bootstrap unless the user explicitly opted in. |

## Codex Ordinary Project Git Writes

An ordinary project with the Core `workspace_write` grant adds its physical
`.git` directory to the native workspace policy's explicit write roots. When
both `.codex` and `.codex/skills` are physical directories, it also adds only
the project skills subtree, so an authorized checkout or merge can update
repository skills. Codex otherwise protects `.codex` recursively even inside
a writable workspace. Project configuration, other protected directories and
the account's native store gain no write root.

Start and resume require native readback of every added root; subsequent Turns
retain the same thread policy. Existing host network, temporary-directory
settings and approved write roots are preserved. This changes the ordinary
project default for project skills; it does not select full access.

Read-only projects and workspace-only community isolation keep their existing
policies. A symlinked `.git` or a linked worktree's external Git directory gains
no extra write root. Symlinked `.codex` or `skills` directories also gain no
additional root. The ordinary project's account, tools and network policy
remain under their existing owners; this is filesystem execution support,
not authorization to publish or perform destructive Git operations.

## Thin Hook Activation

### Separately installed generic-cli transports

Python Turn host providers use `loopx.extensions.turn_host` for signed request
extraction, prompt/candidate conversion, exact GoalRef validation and candidate
validation. This supported facade forwards the existing owners. It does not
perform artifact acceptance or grant claim, lease, writeback or quota authority.
Private provider-state locks and atomic writes use the existing public
`loopx.file_lock` API; providers must not import kernel-private executors.

For a local stdio tool whose SDK detaches its child process, pass its argv
through `supervised_stdio_command` before giving it to the SDK. The raw relay
retains the existing TypeScript process supervisor until the owned tool group
is drained, including parent EOF and cancellation. It forwards stream bytes
without interpreting MCP or tool permissions. POSIX process-group cleanup and
Windows best-effort tree cleanup retain their existing platform boundary.
This is not a sandbox for deliberately detached or externally managed tools.

### Lifecycle activation

A host hook may only activate the current LoopX lifecycle. It should:

1. resolve the goal id and registered agent id;
2. run or instruct the host to run `loopx doctor` if the CLI is missing;
3. read `quota should-run` with the shared global registry;
4. pass the resulting `interaction_contract`, `goal_boundary`, and selected
   `agent_lane_next_action` into the host turn;
5. stop when the user channel requires a concrete question or payload todo; and
6. leave scheduling, quota spend, and writeback to the normal LoopX
   lifecycle.

The hook body should stay thin like a generated heartbeat prompt. Project
policy belongs in registry metadata, active state, authority sources, and
adapter output. If a hook needs project-specific branches, treat that as a
LoopX product gap before copying policy into host code.

For Codex CLI /goal visible TUI bootstrap, hook activation must preserve the
visible TUI as the primary surface. It may generate the thin `/goal` body or a
copyable bootstrap message, but it must not silently switch to hidden
`codex exec`, read session transcripts, or claim same-TUI automation without
the visible proof and idle-detection contracts.

## Lifecycle Reads

Host integrations should expose read methods that map directly to CLI reads:

| Capability | CLI Baseline | Output Shape |
| --- | --- | --- |
| Health and installation | `loopx doctor` | compact readiness plus missing pieces |
| Registry and goal boundary | `loopx registry` and `quota should-run` | goal id, adapter status, write scope, registered agents, stop condition |
| Status and attention queue | `loopx --format json status` | first-screen status, user todos, agent todos, gate state, freshness warnings, optional read-only projections such as `task_graph_projection_v0` and `local_agent_launch_plan_v1` |
| Quota decision | `loopx --format json quota should-run --goal-id <goal-id> --agent-id <agent-id>` | `interaction_contract`, execution obligation, workspace guard, spend policy |
| Review packet | `loopx --format json review-packet --goal-id <goal-id>` | human/controller decision packet and agent handoff context |
| Run history | `loopx history` or status projections | compact run ids, classification, outcome, validation, blocker pointers |

Read methods return compact control facts. They must not return raw session
logs, raw benchmark task text, raw trajectories, private document bodies,
credentials, local absolute paths, or host auth material.
Optional projections such as `task_graph_projection_v0`,
`local_agent_launch_plan_v1`, and `cadence_hint_v0` are read-only
inputs to a host integration. They do not add graph write authority, launch
workers, change quota gates, or create a new source of truth.

### Managed Node startup diagnostics

The Effect transport's version probe and process readiness each have a bounded
15-second budget; the version probe previously allowed only 2 seconds. This
changes cold startup tolerance and the worst-case failed-probe wait, not work
Turn deadlines or the Node.js 24.21.0 compatibility floor. Warm requests reuse
the serving runtime without a new version probe. `loopx doctor` still observes
the current launcher independently, so replacing PATH is visible immediately.

Startup, doctor and guided start-goal share the same probe diagnosis:

A successful initial doctor check does not guarantee a later cold-start probe
will succeed. Deep doctor preserves the later probe's diagnostic and recovery
below, with host-permission recovery taking precedence. Other runtime startup
failures retain their existing recovery advice.

| Diagnostic code | Observation | Recovery |
| --- | --- | --- |
| `node_unavailable` | Node missing or a parsed version below the floor | Install or activate a qualified Node on PATH |
| `node_probe_timeout` | No completed version observation within the budget | Check host load and the launcher; compatibility remains unknown |
| `node_probe_launch_failed` | The launcher could not be executed | Repair the launcher on PATH |
| `node_probe_exit_failed` | The probe exited unsuccessfully | Repair the launcher on PATH |
| `node_probe_invalid_version` | Successful exit without a valid version | Verify the launcher's version output |
| `runtime_host_permission_denied` | Host denied the probe | Retry through host-approved runtime access |

After recovery, run `loopx doctor --deep` and retry the original request. Failed
probes do not dispatch semantic work, grant capability authority, rewrite Goal
state or publish raw output, stderr or executable paths. Timeout and cancellation
kill and reap the probe child; cancellation propagates to the caller.
The request transport does not automatically repeat a failed Node probe before
the caller can recover. Existing retries for other startup and safe transport
failures remain in place.

## Controlled Writes

Writes must be CLI-equivalent, idempotent where possible, and fail closed when
the host lacks authority. A host adapter may expose these write classes:

| Write Class | CLI Baseline | Required Guards |
| --- | --- | --- |
| Todo claim and lifecycle | `loopx todo claim/update/complete` | registered agent id, active-state file lock, task class, active task-lease execution key when present, optional successor handoff with `blocks_agent` / `unblocks_todo_id` |
| User/agent todo creation | `loopx todo add --role user --task-class user_gate\|user_action` / `--role agent` | public-safe text, concrete actor, duplicate detection |
| Gate decision | `loopx operator-gate --decision approve|reject|defer` | explicit controller/user decision, dry-run preview before write |
| Human reward | `loopx reward ... --dry-run` then explicit write | run-bound judgment, public-safe reason, no score impersonation |
| Soft claim or optional hard lease | `claimed_by` by default; explicit `loopx task-lease acquire/renew/transfer/release/inspect` when a host needs hard write-scope exclusion | `(goal_id, todo_id)` contention key; `task_lease_v0` is opt-in and is not enforced by `quota should-run` |
| State refresh and quota spend | `refresh-state`, then `quota spend-slot --todo-id <SELECTED_TODO_ID> --source heartbeat --execute` | validation evidence first, one spend per completed automatic turn, bound to the selected todo |

The adapter must not translate a host approval, model confidence, browser click,
frontstage action, server callback, or scheduler timer into a protected write
unless the corresponding LoopX contract allows that write.
Browser/frontstage/server writes remain non-authoritative by default unless a
loopback capability advertises a dry-run/preview endpoint and the same
operation has a CLI fallback.

## Compact Status Projection

The host-facing status projection should be small enough for dashboards,
hooks, and MCP clients:

```json
{
  "schema_version": "host_integration_surface_v0",
  "goal_id": "loopx-meta",
  "agent_id": "codex-side-bypass",
  "host_kind": "codex_cli_tui",
  "activation": {
    "mode": "thin_hook",
    "visible_surface_required": true
  },
  "lifecycle_reads": ["doctor", "status", "quota_should_run", "review_packet"],
  "projection_inputs": [
    "task_graph_projection_v0",
    "local_agent_launch_plan_v1",
    "cadence_hint_v0"
  ],
  "write_capabilities": ["todo_lifecycle", "gate_decision"],
  "optional_write_capabilities": ["task_lease_v0"],
  "cli_fallback": {
    "available": true,
    "required_for_writes": true
  },
  "boundary": {
    "raw_transcripts_copied": false,
    "credentials_copied": false,
    "private_paths_copied": false,
    "remote_bind_default": false
  }
}
```

This projection is not project truth. It is a host capability map plus the
current LoopX lifecycle pointers. The registry, active state, event
ledger, todos, gates, quota, and optional task leases remain authoritative. A
host may consume task graph or cadence projections, but those projections
remain derived read-only facts and never grant write authority.

### Bounded local Codex activity reads

The local Codex provider verifies the rollout's session header against the
exact thread selected from the authorized home's read-only store. Activity
comes from completed host records, not a file's modification time or a Todo
claim. A recorded open turn is distinct from current liveness: existing event
freshness rules still apply when the host exits or stops producing events.

Long turns use a resumable reverse search for the nearest start/end marker and
a forward cursor for newly appended records. Each observation has an 8 MiB
rollout-read budget, including source checks; initial recovery can require
multiple observations and stays unknown until the relevant interval is read.
Giant JSONL records are validated in bounded chunks without retaining message
strings. Incomplete trailing records are ignored until their newline arrives.
An end appended during observation cannot certify the earlier open snapshot.

The Chat service keeps optional observation hints beneath its existing runtime
root, in `observation-cache/codex-activity`. At most 256 fixed slots contain
hashed source bindings, file identity, byte positions and whitelisted event
facts. They contain no transcript, raw thread id or source path. Cached facts
are checked against the source; header mismatch, truncation, replacement,
changed anchors, malformed records and unavailable stores remain unknown or
trigger recovery. This assumes the host's JSONL is append-only between such
source changes; it does not authenticate arbitrary edits to the host store.
Cache loss or denied cache writes do not grant permissions or prevent a fresh
bounded read. The provider never writes into the Codex home.

On Windows, the rollout reader requests read access with read/write/delete
sharing, allowing the host to rename its log or replace it with the native
`ReplaceFile` operation while an observation is open. The reader cannot write,
create or delete the source. Existing file-identity checks keep a mid-read
replacement unknown until a subsequent observation recovers the new source.
Windows `os.replace` uses a different operation that cannot overwrite an open
destination even with delete sharing; the native rotation fixture uses
[`ReplaceFile`](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-replacefilew).
Visible conversation paging and content reads reuse the same read-only transport.
An in-progress read retains its opened snapshot; the next page detects the new
source identity and resets its cursor, while old content references are rejected.

These are provider IO/cache changes under the existing host activity contract,
not a new execution authority, scheduler, model call or configurable capability.

## CLI Fallback

Every host integration must document the CLI fallback for the same operation.
Minimum fallback set:

```bash
loopx doctor
loopx --format json status --agent-id <agent-id>
loopx --format json --registry "$HOME/.loopx/registry.global.json" quota should-run --goal-id <goal-id> --agent-id <agent-id>
loopx todo claim --goal-id <goal-id> --todo-id <todo_id> --claimed-by <agent-id>
loopx todo complete --goal-id <goal-id> --todo-id <todo_id> --claimed-by <agent-id> --evidence "<public-safe evidence>"
loopx refresh-state --goal-id <goal-id> --agent-id <agent-id>
loopx quota spend-slot --goal-id <goal-id> --todo-id <selected-todo-id> --slots 1 --source heartbeat --execute --agent-id <agent-id>
```

When a host explicitly advertises `task_lease_v0`, it must also expose the
equivalent CLI fallback. After canonical authority promotion, a `hard_lease`
host can acquire the lease and claim atomically; LoopX derives write scopes
from the canonical Todo:

```bash
loopx todo claim --goal-id <goal-id> --todo-id <todo_id> --claimed-by <agent-id> --agent-id <agent-id> --claim-operation-id <operation-id> --task-lease-idempotency-key <turn-key> --task-lease-expected-version <lease-version>
```

The atomic options fail closed before promotion. The existing two-command
fallback remains available where the lease is acquired separately. Acquiring
a hard lease does not replace quota, capability, write-scope, or workspace
guards:

```bash
loopx task-lease acquire --goal-id <goal-id> --todo-id <todo_id> --owner <agent-id> --idempotency-key <turn-key> --write-scope <scope>
loopx todo complete --goal-id <goal-id> --todo-id <todo_id> --claimed-by <agent-id> --task-lease-idempotency-key <turn-key> --task-lease-expected-version <lease-version> --evidence "<public-safe evidence>"
```

The acquire key and returned version form the execution-instance fence. A
lifecycle writer cannot rely on `agent_id` alone because multiple host
processes may share one registered peer identity. While an effective lease
exists, `todo complete` and `todo supersede` require both fields, hold the lease
lock through canonical state writeback, and reject a missing, stale, or
mismatched fence before creating successors. Renew, transfer, and release also
require `--expected-version`. Release retains an inactive terminal record so a
later acquire advances the per-todo version and `lease_epoch` instead of
recreating version 1.

If the host adapter is unavailable, the user or automation can run those
commands and preserve the same state transitions. If a host offers an operation
without a CLI fallback, that operation is experimental and must not be used as
the default project control path.

## Native Chat startup from a trusted launcher

The native CLI and locally reviewed Chat launchers share
`loopx.cli_commands.support_control_chat.chat_server_options`. Use the parser
and builder from the same installed LoopX release instead of copying option
conversion into a launcher:

```python
from pathlib import Path
import sys

from loopx.cli import build_parser
from loopx.cli_commands.support_control_chat import chat_server_options
from loopx.chat.server import serve_chat

args = build_parser().parse_args(sys.argv[1:])
options = chat_server_options(args, registry_path=Path(args.registry).expanduser())
serve_chat(**options)
```

The old `from loopx.chat_server import serve_chat` import is deprecated.
It forwards to the same function and emits one `DeprecationWarning` per process.
It remains available for at least one minor release after the move.

Invoke the launcher with the ordinary `chat` arguments, including `--no-open`
when it runs under a supervisor. A trusted launcher can pass its locally
reviewed `external_conversation_factories` tuple separately to `serve_chat`;
HTTP requests and IM messages cannot select factory code.

The builder accepts only the `chat` command and has no server-start, replacement,
listener or grant effects. The CLI retains ownership of its explicit
replacement operation. It preserves workspace grants, filesystem restrictions,
reaction settings, registry selection and scan paths. An omitted or zero startup timeout
leaves native executor startup and response waits unbounded. A positive value
sets an explicit limit. Stop, process exit and transport failure still end waits.
Health probes and cleanup have separate budgets.

After an upgrade, check the supervised process and `/healthz`, then verify the
configured transport's listener, original Session and actual message return.
HTTP health alone does not establish message delivery. This startup helper
does not admit missed messages or replay existing Turns; outage catch-up retains
the original source, audience and idempotency requirements of its owning transport.

## Public/Private Boundary

Host integrations must preserve these invariants:

- Raw host transcripts, raw tool outputs, raw benchmark task text,
  trajectories, verifier tails, credentials, production logs, and local private
  paths stay in the host or private project store.
- LoopX state stores compact summaries, public-safe evidence pointers,
  decision labels, todo ids, gate ids, lease ids, and run ids.
- Loopback servers bind locally by default and reject remote write authority
  unless a separate deployment contract says otherwise.
- MCP/server tools must report denied or missing authority as structured
  blockers instead of guessing around gates.
- Hook prompts and adapter code must not carry long project-specific policy
  branches; regenerate or read current LoopX state each turn.
- The Codex CLI TUI path remains visible-first. Hidden headless execution is
  only an explicit fallback, not the default bootstrap or same-session proof.

## Acceptance Checks

A host adapter is acceptable when:

1. `quota should-run` remains the first delivery gate;
2. user-channel action requirements surface concrete user todos/questions;
3. every write class has a CLI-equivalent command and dry-run/preview when the
   write affects gates, reward, leases, or browser-triggered actions;
4. duplicate todo claim, stale lease, stale status, and daemon-down cases fail
   closed or fall back to CLI;
5. compact status projection excludes raw/private material and marks optional
   projections as read-only inputs rather than authority; and
6. validation covers one hook activation packet, one lifecycle read, one
   controlled write preview, one CLI fallback path, and one public/private
   boundary trap.
