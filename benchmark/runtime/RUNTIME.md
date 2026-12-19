# Shared Codex benchmark execution

LHTB, SWE-Marathon and other Harbor tasks use
`benchmark.runtime.harbor:BenchmarkCodex`, with the repository root on
`PYTHONPATH`. This research runner is not another installed product package.
Native tasks, environment, phases, feedback, verifier and scores stay in Harbor.

SForge LoopX workers using a native ChatGPT login check that login through the
receiver's native app-server before entering the phase clock or scheduler. This
startup observation reads the account and usage route without requesting a
credential refresh or invoking a model. It preserves a single 25-second IO
window across preparation, initialization and reads. An explicit native
transport disconnect or timeout can open at most three disposable observers
within that window; rejected RPCs, invalid accounts and unknown failures do not
retry. Process cleanup may finish after the IO deadline. An unavailable route
exits with `native_receiver_unavailable` and bounded local stage, error category,
attempt and elapsed-time diagnostics; raw errors, native stderr and account
responses are not emitted. Repair the receiver's proxy/login and retry its
ordinary entry. Existing phase deadlines, sessions, pending requests and retry
limits are retained. This check does not recover an already dispatched failed
Turn, extend its budget, select an account or authorize a retry. Official/plain
workers and custom API routes keep their existing entry behavior.

The shared adapter reads `PATH` from the task container before installing its
isolated profile. Worker and login shells retain those task toolchain directories;
LoopX modes prepend their staged Node and CLI. No operator-host PATH or other
ambient environment variables are copied. A missing/unreadable task PATH fails
installation. This changes tool discovery for newly installed trials only; keep
existing trials pinned when comparing runner versions.

## Configure the native job

For a new EdgeBench study that explicitly permits host-native collaboration,
pass the same `--native-child-limit 3` to every arm. This gives each fresh Codex
profile the canonical `agents.max_concurrent_threads_per_session = 3` setting
(three open child sessions in addition to the parent), and the same optional delegation authorization
in the task input and workspace instructions. It neither requires delegation
nor grants separate child evaluation opportunities, time, accounts or access.
Only the parent submits candidates, and Stop still applies to the whole task.
The option requires a non-game task with native feedback.
Completed children retain a slot until closed; the shared instructions say to
close them when no longer needed. The adapter does not enable deeper delegation
or raise the native client's existing depth limit.

LoopX arms additionally initialize their existing Goal spawn policy with the
same limit. Host-native children are ephemeral host sessions, not registered
LoopX Agents; this adds no peer scheduler, persistent Agent or delegation
binding. The existing native-child receipt and context owners remain unchanged.
The adapter reads back that Goal policy before later phases and restored work;
it does not change an existing Goal to make a mismatch pass. Repeated same-session
entry preserves the fixed configuration. Warm restore compares the requested
limit, including omission, with the sealed native config before native activation.

Omitting the option preserves prior configuration, instructions and receipt
fields. The worker environment explicitly emits an empty child-limit value for
the omitted option so a container's ambient value cannot enable it; this is the
only intentional default environment/command serialization change. Do not add
the option to a running study. Record the explicit authorization as
a new protocol factor: arms in the new study share it, while comparisons to an
older study cannot attribute changes solely to context delivery or another fix.
Roll back by starting a separate study without the option, not by editing a
continuing session. Capacity/configuration acceptance is not evidence that a
model delegated useful work or that its score improved.

Use this agent in the benchmark's existing job config, retaining its dataset
and environment settings:

```yaml
agents:
  - import_path: benchmark.runtime.harbor:BenchmarkCodex
    model_name: openai/gpt-5.6-sol
    override_timeout_sec: 5400
    kwargs:
      execution_mode: heartbeat
      task_entry: loopx-planned
      iteration_context: resume
      reasoning_effort: max
      codex_sandbox: danger-full-access
      turn_timeout_sec: null
      scheduler_timeout_sec: 5080
      replan_after_turns: 6
```

### Official-style Codex Stop hook

Set `execution_mode: plain` and `official_stop_hook: true` in
`BenchmarkCodex` kwargs for a native Codex baseline. One
`codex exec` owns the conversation. On attempted completion, the native Stop
hook asks Codex to continue working, using the same instruction as EdgeBench's
SForge official profile. The worker uses the remaining phase clock through
native execution. The task controller may stop it earlier when the task's
original final submission is accepted.

The runner stages only its own hook in the trial's Codex home and trusts the
exact handler identity discovered by that Codex binary. Both discovery requests
share the worker deadline when one is declared. With no worker or phase deadline,
discovery retains its bounded RPC timeouts while model work has no independent
cutoff; the task controller still owns submission and cancellation. If the phase expires during discovery, the wake
records budget exhaustion and no model launch. Earlier discovery failures
still fail the trial before inference. Install and trajectory receipts record
the opt-in. The wake receipt records successful hook discovery.
Use the same pinned task, model, reasoning effort, time and evaluator in
comparison arms. The benchmark adapter still owns feedback, final submission,
and scoring. EdgeBench's SForge auto-resume remains a provider-specific part of
its official profile. Use a fresh trial with the option omitted for a single-pass Codex baseline.

To run the stronger counterfactual Stop-hook checklist baseline (opt-in and
default-off), add `official_stop_hook_mode: "todo_checklist"` alongside
`execution_mode: plain` and `official_stop_hook: true` (`"simple"` selects the
original prompt-less Stop hook; invalid modes or pairing with non-`plain` /
`official_stop_hook: false` fail validation before host preparation). When
`todo_checklist` is selected, the worker stages a physical trial-local
`baseline-todo/TODO.md` inside `LOOPX_CODEX_HOME` (never inside the workspace
git repository, keeping patches and `git status` unpolluted), appends checklist
and regression-verification guidance to the initial prompt, and checks that
checklist on `Stop`: blocking continuation with unchecked item summaries while
open items remain or no items are checked, and allowing completion (`{}`) once
every item is marked `[x]`. Omitting `official_stop_hook_mode` leaves `plain`
and `official_stop_hook: true` behavior, hooks, prompts, and existing receipt
fields unchanged.

### Control-plane overhead and tax telemetry

Using local monotonic timings (with zero extra RPCs), worker wake receipts and
Harbor phase `context.metadata` record `hook_prepare_seconds`,
`control_overhead_seconds`, `work_wall_seconds`, `control_tax_ratio`
(`control_overhead_seconds / (control_overhead_seconds + work_wall_seconds)`,
summed cleanly across phase wakes without averaging ratios),
`control_telemetry_verified`, and `control_telemetry_status` (`verified`,
`missing_receipt`, or `untimed_receipt`). Missing, corrupt, or untimed current-phase
receipts retain observed preparation/control seconds while leaving
`work_wall_seconds` and `control_tax_ratio` as `null` (`control_telemetry_verified: false`)
rather than synthesizing `0.0` work time or `1.0` control tax. Both LoopX
heartbeat/context-delivery arms and Stop-hook counterfactual baseline arms emit
these fields so net-of-tax outcomes can be compared directly.

### Historical heartbeat formats

Historical Short trials used `turn_envelope: true` and verified a v0 guard
response before launching a model. Reproduce them with their recorded product
and runner revisions. Include the original preview in startup and wake cost.
The current runner rejects explicit historical display requests before Host
preparation. Current heartbeat runs use the complete v1 default. Preserve the
original decision, preview eligibility and complete settings of frozen runs.

New native heartbeat trials default to context delivery `on`. Add
`context_delivery: "off"` to the same heartbeat agent `kwargs` to disable it.
An explicit off is pinned into both native tools and worker preflight; it cannot
inherit a machine-wide on. Plain, native-Goal and Turn execution remain off.
Only the existing Codex heartbeat worker accepts `"on"`; booleans, other modes and
scenario names are rejected. This transport setting preserves the default
complete v1 source.
The existing EdgeBench/SForge entry exposes the same selection through
`--context-delivery off` to disable a heartbeat worker's on default. Existing
running or frozen trials retain their recorded source and treatment; do not
change them in place or infer a matched comparison from the new default.
The worker preserves its existing `generic_cli` scheduler profile. Its execution
owner requires `mode=heartbeat` and explicitly propagates `LOOPX_EXECUTION_MODE=heartbeat`
and `LOOPX_CONTEXT_DELIVERY=on` into the native tool environment. Generic CLI
without these worker declarations stays full. These are caller declarations,
not host authentication or a new admission grant.
It works with ordinary quota or the explicit TurnEnvelope view. The existing
worker stages the product's generated lifecycle hooks (currently SessionStart,
PreCompact, PostCompact, PostToolUse and Interrupt) in the trial's private Codex
home and queries native `hooks/list` without invoking a model. Discovery must
match every generated handler's event, command, matcher, timeout, async setting
and enabled state, with unique native trust keys. Matching counts alone are
insufficient; discovery order may differ. Only those exact native hashes receive
per-process trust; workspace/plugin hooks are not trusted and no bypass flag or
operator settings are used. Discovery-only plugin overrides do not reach the
solver. Context delivery does not enable native input tracing. Install and wake receipts record the
selection; `context_transport.available` records setup, **not** warm eligibility
or delivery/benefit. Unsupported native setup continues ordinary full output.

The product heartbeat renderer carries `--codex-context-dir` and the original
capture root into guard/reentry commands. Normal complete reader delivery establishes
an explicit native-hook continuity assumption, not proof of later model retention.
Known loss, incomplete delivery, startup, fork and compaction invalidate the
baseline. A same-session resume keeps only a candidate until the native replay
verifies every baseline reader page. Missing, changed or unsupported history
falls back to full. Ordinary tools and turn endings retain continuity. An independent new
decision reads its current full capture when the baseline is unavailable; do not
pre-read an older capture just to seed a delta. A dependent continuation after
context loss must recover its exact original capture through the small recovery
reference, with no replacement admission or debit. Native worker and app-server code-mode tests
cover resumed warm reuse for both packet views. The opted-in worker also carries
a compact native developer instruction that survives compaction independently
of hook output. If context was lost while continuing a captured decision,
`quota context-read --codex-context-dir DIR --goal-id GOAL --agent-id AGENT`
checks the current native session/workspace and selects the original capture.
Follow its digest-pinned next commands; this read never reruns admission or
spends quota. Missing/foreign references refuse lookup. Native tests omit or
kill all subsequent hooks and still recover every byte through this route.
Installed App adoption remains separate; deterministic transport tests are not autonomous
solver outcomes. Include this persistent instruction in subsequent cost comparisons;
earlier input replays did not include it. Count complete input and replay, recovery
reads, native discovery and hook IO in treatment cost, not just the delta bytes.

Codex App setup uses the same product configuration renderer as the worker:
`loopx --format json quota context-config --context-delivery on --codex-app --codex-context-root DIR --goal-id GOAL --agent-id AGENT`.
It returns native hooks, persistent recovery instructions and native output
`config_overrides`, without installing files or changing trust. The opted-in
worker applies those same overrides automatically: 64000-byte continuation
outputs, a 20000-token history limit and a shell-scoped reader declaration. Page
zero remains within the ordinary 7900-byte guard limit. Persistent instructions
request 22000 tokens per reader result and 24000 for code-mode emission, one
directly forwarded stdout at a time. Unknown budgets retain small pages. These
limits do not prove model retention or net cost savings. Fresh off trials install
none of this configuration; rollback also removes generated output overrides.
A shared root isolates journals by native session;
the trial-local single-session `--codex-context-dir` remains supported.
See [heartbeat setup](../../docs/heartbeat-automation-prompt.md#opt-in-native-context-delivery)
for activation, readback and rollback. Generated setup and a native
app-server test do not by themselves prove installed desktop adoption.

A simultaneous `fresh_replan` checkpoint listener retains ownership of the same
original capture. It validates and holds the original full decision before any
context projection, then releases its exact digest. Only afterward may the
native projector present full/delta for an uninterrupted tool. A refused/lost
release remains the original typed transport failure, without publishing an
optimized result or rerunning the guard. An interrupted guard continues with
the original full packet; no delta is required for checkpoint recovery. Native
cursor verification binds the context-directory/root option and the worker's
original `--complete-turn` and `--turn-envelope` choices. Current generated
heartbeat guards use the default complete v1 contract without emitting either
alias. A checkpoint without a complete-mode binding cannot verify a pending
command that uses `--complete-turn`. Historical ordinary and envelope guards
remain readable.
The existing Darwin native-checkpoint refusal remains in force.

Restoring a pending replan for a fresh native conversation and checking whether
a restored session may capture again use the same checkpoint artifact reader.
It verifies the sealed decision member and original replan binding. Present
complete-source versions are verified; an unversioned decision is readable
only as historical evidence in this sealed path. A refusal holds that recovery
before a session reset or a new capture. A successful read does not replace
current native admission, current semantic settlement, or full archive checking.
Empty historical replan annotations keep the ordinary restore path. A declared
held-decision member still requires its original intent and sealed bytes, even
when an annotation is empty.

The host-side checkpoint preflight captures the complete original decision.
With context delivery enabled, its prompt supplies `quota context-project`
with that original path and hash. The shared presentation owner prepares the
initial review and writeback routes for an admitted replan from the verified
capture. Their readers retain the original guard's path and hash. The
projection command also carries the Goal, Agent, Turn and private cache location. The
native tool presents the saved decision using the same native lifecycle projector;
no guard, checkpoint, admission or debit is repeated. The file view can be full or a qualified exact delta. With `--initial-read`,
the bounded response includes a first selection page and its continuation in
top-level `content` and `next_command`. Forward them to the model along with
`navigation`; use its original full-read fallback for literal recovery.
Invalidated or unavailable baselines keep full input. If enabled native preparation cannot
establish safe recovery, the command returns a typed transport failure with the
original full-read reference and receipt; use that explicit reference without
rerunning admission. An optional cache write after recovery is established can
still fall back to the same full input. A bad source hash/scope is refused before
publication. This does not renew decision freshness or establish autonomous solver benefit.
With context delivery off, the worker supplies a bounded, digest-checked reader
for the complete saved CLI view. Each preflight stores its view in its own
capture directory, so a retry of the same Turn preserves previously issued
page cursors. Follow those cursors before using the original Turn's interaction
contract. Reading the capture requires no hooks and performs no new admission.
Include the projection command, descriptor, recovery and page reads in subsequent
total-cost comparisons.
Across distinct worker wakes, settle the prior Turn before selecting new work;
reading an old prompt from resumed history cannot supply the next wake's guard.
Do not modify an active/frozen trial. Set `context_delivery: "off"` for a new trial
to roll back; default runs install no hooks, trust or trace settings. No scorer,
budget, task semantics or launch authority changes with this option.

A `fresh_replan` declaration can establish a private capture and handoff socket
with either inline or progressive delivery. Both consume the same complete v1
decision. Interpret old receipts and trajectories according to their recorded
treatment and product revision.

| Mode | Execution/continuation | LoopX skills and state |
| --- | --- | --- |
| `plain` | One Codex exec, native Goals disabled | Absent |
| `native-goal` | Installed native Goal transport; objective `Finish the task.` | Absent |
| `heartbeat` | Product thin heartbeat + external scheduler, fresh or same-session resume | Present |
| `turn` | Public Turn CLI, typed result, independent validation, settlement | Present |
| `loopx-goal` | Product Goal body + installed native Goal transport | Present |

New `heartbeat` and `turn` runs default to `iteration_context: resume`. The first invocation
creates one Codex conversation; later planning checkpoints and execution wakes
resume that exact native session ID for the trial's Goal and Agent, including
when the selected Todo changes. Both drivers share the product's agent-scoped
Codex session store. Explicit `fresh` starts a new session on each invocation. Other execution modes
retain `fresh`; this default change does not rewrite existing trial configurations. The former context name is rejected, with no alias.

Give each trial and experimental arm its own Codex home and log directory.
The worker checks a treatment digest in a TOML comment before reusing the
home or exporting sessions. Changing arms or restoring an older config without
the digest requires a separate trial with the matching runner revision.
The worker also binds the session export directory to the resolved home
path before launch. A different home or an existing unowned session archive
blocks launch and leaves trial usage unverified. A budget-only wake reads
the existing binding and sealed settings before attributing archived usage.
Missing or mismatched settings leave usage unverified without starting a worker. Reusing both paths for
another run of the same treatment remains indistinguishable from a retry.

Resume never falls back to a new conversation when a binding is corrupt, the
trial home/workspace/model/settings change, or Codex returns a different ID.
Repair the configuration or explicitly select `fresh`; the next observed fresh
session replaces the binding. A timeout preserves an observed ID without
claiming progress. Wakes remain serialized by the outer controller. Private
wake receipts record the requested action and confirmed native session ID;
aggregate trajectories copy each native session once.

Native Goal continuation stays with Codex; blocked Goals are not automatically
unblocked. Plain exec versus Goal app-server also changes transport; it does
not isolate the continuation effect alone.

Native worker receipts retain both the latest Turn status and Goal status.
`native_goal_outcome` distinguishes `complete`, `blocked`, `paused`,
`budget_exhausted`, `usage_limited`, `cancelled`, `failed`, and `unknown`.
A failed Turn takes precedence over a blocked or complete Goal and exits nonzero;
intentional blocking/pausing and normal budget exhaustion do not become execution
failures. `ok` indicates a handled stop, never task acceptance. Only completion
may enter the explicitly enabled continuation option below.

Terminal errors retain a digest, an allowlisted native error variant and an
optional structured HTTP status. Unrecognized errors remain unknown; message
text is not parsed into a category or copied into the receipt. The existing
`error_event_count` counts error notifications, not requests: a terminal event
that repeats an error does not increment it. A later native continuation clears
the terminal-error fields and may complete normally.

The EdgeBench collector also reads a bounded tail of retained Codex session
JSONL after cleanup. An allowlisted structured terminal provider failure is
reduced to its kind and HTTP status under `provider_failure` in
`runtime-receipt.json`. This covers ordinary official workers whose terminal
process exit otherwise loses the provider cause. Free text, provider messages,
session paths and unknown error variants are excluded; their absence remains
unknown rather than a guessed success or failure classification.

The EdgeBench adapter carries this outcome through artifact collection into
`runtime-receipt.json`. If a native Goal fails after execution starts, its
`partial_result.json` retains the complete native scoring result, with explicit
`runtime_status` and `native_goal_outcome`. Failed, cancelled, usage-limited and
unknown native outcomes do not publish `final_result.json`: existing SForge
consumers use that file as a completion marker without interpreting the outcome
labels. A handled terminal stop completes execution; explicit native grading
must also be `complete` to publish a final result. Pending or unknown grading
retains its scores and reason in a partial result, including for ordinary
non-native profiles. Sources that omit `grading_status` retain the legacy
publication behavior. Neither artifact grants result qualification; see the
[EdgeBench result publication rules](../edgebench/README.md) for export behavior.
Adopt this behavior only for newly pinned attempts;
frozen histories retain their original receipts and require explicit post-run
classification. Roll back by pinning the previous source for another new attempt,
not by renaming artifacts in a frozen run.

The optional `native_goal_continue: true` loop retains the original task's
requirements and evaluation rules after completion. Its continuation prompt no
longer requires a candidate to improve on an accepted best before submission.
Continuation remains off by default, with the same deadline and reserve rules.

`turn` requires `validation_command`, an argv list for an independently
protected validator available inside the task environment. It receives the
normalized candidate result on stdin. Missing validation fails before execution.
The runner supplies no HEAD-moved/clean-worktree/exit-only substitute and never
calls hidden benchmark verification to provide intermediate feedback. Independent
validator protection remains the environment owner's responsibility.

## Offline and git-less task images

Task containers are often slim images without a git binary or any route to
package registries. The LoopX install inside a trial stays offline when the
host prepares two inputs before staging:

- Build the Chat bundle once on the host with `python3 scripts/chat_bundle.py
  ensure`. Source staging validates the prepared `loopx/web/chat` delivery
  against its manifest and carries it into the archive, so in-container
  installation never needs `npm ci` or a registry. Without a prepared bundle,
  the in-container build records the staged source revision through
  `LOOPX_RESOLVED_SOURCE_GIT_COMMIT`, which the Harbor adapter supplies from
  the commit it verified during staging; a missing git binary takes the same
  fallback as a failed `rev-parse`.
- Models served through gateway aliases that the pinned Codex binary does not
  ship in its built-in catalog get a reduced tool surface (with some binaries
  only the bare `exec` tool), and the `web_search` setting has no effect.
  Stage a `model-catalog.json` next to the offline Codex binary
  (`CODEX_OFFLINE_DIR`); the installer copies it into the container and the
  trial home references it via `model_catalog_json`. The `web_search` agent
  kwarg then takes effect in the shared runtime (default remains `disabled`),
  and the requested model is unchanged.

  A catalog entry is **not** capability-only. Real entries can select a tool
  mode and carry `model_messages` that become prompt content; a valid
  `code_mode_only` entry makes the real client send `tools: []`, which is
  strictly worse than no catalog. The renderer therefore rejects entries whose
  `tool_mode` is set, and rejects catalogs with no entry for the requested
  model. Because configuration cannot prove delivered tools, qualify every
  pinned binary/catalog pair once at the first-request boundary — a local
  stub captures the request and stops inference with a deliberate 400, so no
  credentials or model spend are involved — and keep the receipt with the
  study:

  ```bash
  python3 -m benchmark.runtime.toolface --codex-bin "$CODEX_OFFLINE_DIR/codex" \
      --model <gateway-alias> --model-catalog "$CODEX_OFFLINE_DIR/model-catalog.json" \
      --web-search live --expect web_search --expect apply_patch \
      --receipt toolface-receipt.json
  ```

  Do not hand-write a "minimal" entry: the entry schema is internal to the
  client and changes between versions. The pinned `codex-cli 0.151.0` refuses
  to start without `display_name`, `model_messages`,
  `supported_reasoning_levels`, `truncation_policy` and further
  non-capability fields, while newer builds reject different omissions first
  (a 0.162 alpha fails on a missing `display_name` alone) — all before any
  HTTP request. Derive the entry instead: take a complete entry your pinned
  binary already accepts (from its shipped catalog, or a gateway-published
  catalog for an official model), copy it verbatim, and change only `slug`
  to the gateway alias. The capability fields that shape the toolface
  (`supports_search_tool`, `web_search_tool_type`, `apply_patch_tool_type`,
  `shell_type`) are inherited from the donor entry; leave `tool_mode` unset
  as above. Then qualify the pinned binary/catalog pair and keep the receipt
  — a client that cannot parse the entry now fails the qualification fast
  with its own stderr, instead of a silent timeout.

## Task entry and planning ablation

`task_entry` is independent of the execution mode:

- `seeded-todo` (explicit compatibility/ablation choice) writes a generic execution Todo.
  Follow-up phases update that Todo while it remains live and owned by this
  agent; completed or deferred work gets a new Todo. Updates preserve blocked
  state. The agent can still plan and replan during execution. The seed asks the
  worker to read, implement and validate the task against the referenced task's
  full requirements and acceptance criteria, keeping unmet requirements explicit.
  It leaves task decomposition to the worker and the existing task protocol, and
  removes the previous unconditional successor instruction for newly seeded or
  updated phases; existing trials are unchanged. This is task-scoping guidance,
  not a new completion gate, forced successor, or instruction to consume the
  whole budget.
- `loopx-planned` (the default for LoopX modes) runs the installed `$loopx` skill against the public
  `loopx todo plan` checkpoint before execution. The checkpoint shares the
  product's planner and continuation-aware Todo delta; it creates no planning
  Todo and starts no host loop. Select it only for heartbeat, Turn or LoopX Goal.

For a task-entry comparison, pin the same source and vary only `task_entry`;
keep task inputs, scoring, model, budget and evaluation windows fixed. Include
planning time in the common run budget.

New `loopx-planned` invocations deliver the product planning packet, optional
initial batch authoring and explicitly selected execution observation tool
context. This applies to both Harbor and SForge callers. Pin the runner revision
when comparing planning policies. The batch changes how the planner submits its
decisions. Model adoption, time to a scored candidate and outcome improvements
require separate run evidence.

For an empty planning frontier, the model can save the same requirement
declaration and ordered advancement Todos in one JSON proposal and invoke
`python -m benchmark.runtime.planning_batch PROPOSAL.json` during the planning
wake (`--schema` prints the full JSON proposal schema and UTF-16 code unit field limits;
product CLI callers reuse the same general `loopx.control_plane.goals.planning_batch`
owner via `loopx todo plan-batch`). Use the
checkpoint's exact input digest and acceptance provider revision.
The command declares requirements, writes Todos and binds their actual IDs
through public LoopX operations. Each write has its own receipt. If the command
is interrupted, reuse the unchanged proposal so the original effects can be
replayed and missing links completed. Use the ordinary planning steps for
existing work, changes to requirements and blockers.

The model writes or reuses actual task Todos through the public CLI. The worker
reads the product packet again and checks the input digest, identity, Todo ids
and runnable/blocked state. A fabricated id, changed input, wrong owner, failed
planning process or missing result fails the entry; it never falls back to a
generic Todo. A blocked entry retains the referenced blockers and starts no
execution driver. Readback proves state and ownership, not semantic plan quality.
It makes no claim about a future execution session. For heartbeat and Turn,
compare the native IDs in the planning and execution wake receipts' `session`
fields to verify continuity; the context policy alone is not observation evidence.

Planning follows the chosen context policy for heartbeat and Turn. With
`resume`, planning and execution share the same conversation, including later
phase planning; each checkpoint still renders fresh public task inputs and
validates actual Todo readback. With `fresh`, each planning/execution invocation
starts a new conversation. LoopX Goal planning uses a separate exec conversation
because native Goal execution owns its app-server thread lifecycle. The runner
does not claim exact equivalence to interactive `$loopx` startup.
Harbor and SForge have no independent planning timeout. Planning and execution
share the absolute phase deadline, including native resumes. The shared worker
uses `LOOPX_PHASE_DEADLINE_EPOCH`; Harbor derives it from the remaining
`scheduler_timeout_sec` budget using the task environment's clock. Remove old
non-null `planning_timeout_sec` settings, `--planning-timeout` arguments and
`LOOPX_PLANNING_TIMEOUT_SEC` environment values: they are rejected instead of
silently changing their meaning. A legacy `planning_timeout_sec: null` remains
accepted. SForge still strips inherited stage-limit environment values and
preserves its existing null receipt field for compatibility.
Planning and preparation consume the same `scheduler_timeout_sec` phase budget
as execution. Planning sessions are
included in native session/token aggregation. No planning checkpoint is counted
as a completed advancement Todo or settled work Turn.

Each phase keeps an immutable task document. New phases preserve Goal/Agent
identity and expose existing Todos to the planner; they do not clear waiting
state or force the agent active. An unresolved Turn must be recovered before
another phase can replace its task input. These wait/recovery rules apply to
both entry policies; they correct the earlier unconditional phase reset.
Every scheduler wake caps its host timeout against the remaining phase budget
before opening an execution. Heartbeat workers may use the entire positive
remainder, including a continuation shorter than 160 seconds. Their bounded
process cleanup is not a solver-time deduction. The adapters do not derive an
independent wake limit from the initial trial budget; an explicitly supplied
Harbor wake limit remains an independent limit and retains its failure semantics.
Native Goal and managed-turn transports retain their existing reserve.
When the applicable work allowance is exhausted, the worker records a
budget-exhausted no-op without creating a pending Turn. In the
heartbeat/turn scheduler path, that receipt exits the wake with code 75 and the
configured shell worker stops normally. It does not re-admit empty wakes, mark
the task complete or spend quota. Direct plain/native-Goal calls retain exit 0
for normal budget exhaustion.

An explicitly continued Harbor phase or SForge warm restore may select a new
shell transport record after that budget stop. The retained worker receipt must
prove the stop happened before native dispatch. The original stop record and IO
witness remain intact; the finite phase deadline names the successor record, so
retries in that same phase retain its failures. Missing proof, interrupted native
work, provider failures and other stops keep the original recovery path. This
does not reopen a terminal LoopX decision or change Goal/Agent, Todos, native
conversation, scoring history or checkpoint frequency.
The deadline uses the task environment's clock, including remote Harbor backends.
Budget exhaustion is distinct from task completion: this clock does not override
provider failures, Stop, blocked planning, or a valid terminal LoopX decision.
Campaign duration coverage must still classify an early exit as missing time.

An operator may explicitly hand off an unchanged stopped heartbeat worker when
its native session is idle. First run `benchmark.edgebench.stopped_recovery`
with `--idle-host-handoff` and, when needed, `--install` to place its inert
proof in that same stopped worker. The proof includes the latest unique wake,
the scheduler and its independent pending witness, the original workspace,
registry, runtime and native stores, including committed SQLite WALs.
This path is disabled by default and grants no execution or evaluator authority.

A completed Host requires a successful process receipt at the recorded phase
deadline and a cleared pending witness. The producer also supports a legacy
empty-output phase timeout with a still-pending witness. It checks the worker's
`stdout.jsonl` and `stderr.log` and preserves the recorded unknown failure.

After the owner restores compatible native evaluator authority separately,
restart only the original inert container and retain its original environment.
Set `LOOPX_INTERRUPTED_SOURCE` to the installed proof and provide an explicitly
authorized finite `LOOPX_PHASE_DEADLINE_EPOCH`. Invoke
`python -m benchmark.runtime.scheduler` with its ordinary arguments plus
`--idle-host-state-sha256 ORIGINAL_SCHEDULER_SHA256`. The consumer verifies the
same namespace and complete unchanged source, current Goal/session/profile and
fresh native account allowance. The native history owner must return a stable
complete history with no pending effects. For a completed Host, the last
native Turn must fall inside the original process window. For a legacy timeout,
it must precede the attempted launch. The observer uses a disposable copy of the native store and
committed WALs because native read APIs can update their own history index; it
copies no authentication file. Every copied native base participant must match
the producer's sealed set; an extra archived-session/index store or database
version is unsupported and rejected before native observation. The original
source remains byte-stable. Empty
output or a session-identity error alone is insufficient.
The final source comparison runs under current Goal admission. Only its exact
held cross-runtime lock and holder records may differ, verified through the
existing lock owner's process/token witnesses; registry contents, SQLite/WALs,
work files and unrelated lock files remain protected.

An accepted handoff creates a new finite transport phase linked to the original
scheduler record. It retains the session, Goal, Todos, work, and any pending
semantic settlement. The existing owners still enforce settlement, native
opportunities, cooldown and the total task budget. Repeating the exact phase retains its clock and any later
failure. The original pending witness must still be a Boolean and match the
bytes in the exported proof. A changed witness or deadline cannot replay the
original handoff. The owner still
enforces its audited remaining solver allowance and external cutoff, including
setup and cleanup. Omit both new opt-ins to keep the ordinary refusal path.
Retain the proof and phase records when disabling future handoffs. Genuine Stop,
unavailable allowance, changed source or native work during the failed window
continues to hold execution.

### Optional native execution evidence

A benchmark host can expose finalized and live solver intervals through the
existing campaign duration owner. This read-only provider does not declare
Goal requirements, configure acceptance checks or decide whether to continue.
The Agent owns semantic requirements in the shared first-planning checkpoint;
independent executable checks remain optional. A maximum timeout alone never
creates a minimum execution commitment.

```python
from benchmark.edgebench.execution_commitment import (
    NativeExecutionEvidence, install_execution_commitment,
)

evidence = NativeExecutionEvidence(
    run_id=run_id, task_id=task_id, trial=trial,
    target_seconds=explicit_caller_target_seconds,
    runner_active=lambda: worker is not None and worker.poll() is None,
)
install_execution_commitment(
    app, run_id=run_id, task_id=task_id, observe=evidence.fulfilled,
)
```

Use the native trial directory containing `solver_execution.json` and the exact
worker process. For continuation, supply finalized earlier receipts as explicit
`(Path, sha256)` pairs in `previous`. Setup, grading and downtime contribute no
execution credit; missing, altered or unfinished previous evidence stays unknown.
The scoped feedback route resolves the exact `(run_id, task_id)` pair. Reinstalling
the same observer is idempotent; replacing it is rejected. The command adapter
`python -m benchmark.runtime.execution_commitment probe|check --task-id TASK`
reads the explicitly selected native relay and rejects stale or malformed data.
Apps without this extension and ordinary worker entry/restore behavior remain
unchanged. No default semantic requirement or automatic check is installed.

To compare entry policies, hold the execution mode, session policy, model,
effort, tools, feedback and total budget fixed, and use separate trials:

```yaml
kwargs:
  execution_mode: heartbeat
  task_entry: loopx-planned
  iteration_context: resume
  turn_timeout_sec: null
  scheduler_timeout_sec: 5080
```

## Install and isolate

From the candidate worktree, provide:

```sh
export LOOPX_SRC_DIR="$PWD"
export LOOPX_EXPECTED_COMMIT="$(git rev-parse HEAD)"
export PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}"
```

Also set `CODEX_OFFLINE_DIR` (Codex, code-mode sidecar, rg),
`LOOPX_PORTABLE_PYTHON` (Python >=3.11 distribution) and `LOOPX_NODE_DIR`
(Node >=22.22.3 distribution). Staging archives the verified commit SHA, never local run
artifacts. The host import must come from that checkout, whose tracked files
must match HEAD. Commit the candidate before real validation. Baselines stage only
the runner/native transport, without installing LoopX skills or initializing
its state. Best-only plain workers also stage the configured portable Python for
the delivery hook, without installing LoopX. LoopX modes use the formal installer
and doctor readback.

Supply `OPENAI_BASE_URL`, `OPENAI_API_KEY` and optionally `CODEX_WIRE_API`
(default `responses`), or stage standard Codex authentication using
`CODEX_AUTH_JSON_PATH`. Credentials are excluded from session/log collection.

Each trial owns one isolated Codex home. Config, provider and skills stay fixed;
fresh creates a new conversation and resume reuses a compatible conversation.
Workspace and LoopX state persist. Memory generation and injection are disabled
explicitly; confirm support in the pinned Codex version. Fresh does not make
historical files inaccessible or reset task work. Hold model, effort, tool,
feedback and time-budget settings fixed when comparing modes.

`danger-full-access` explicitly delegates isolation to the task environment.
It does not certify that environment's security. Core Turn still defaults to
`read-only`; callers may select `workspace-write` or `read-only` consistently
across comparison arms. No wrapper silently replaces sandbox flags with bypass.
LoopX arms record the trial's task-workspace write authorization through
`configure-goal --boundary-authority-scope`. Turn carries that checkpointed
approval in its envelope; publishing and production actions keep their gates.

Staging uses Harbor upload/exec methods, without Docker-label container discovery.
Backend-specific networking stays in the benchmark's native launcher.

### Opt-in provider request admission

Set `provider_request_admission: true` in the Harbor heartbeat agent's `kwargs`,
or pass `--provider-request-admission` to an EdgeBench heartbeat worker, to check
the existing canonical admission before each model-provider request. This is a
separate boolean opt-in from context delivery and turn envelopes. It requires a
custom `OPENAI_BASE_URL`, `OPENAI_API_KEY` and the `responses` wire API; login-file
routes and other execution modes reject activation before execution. The worker
receives `LOOPX_PROVIDER_REQUEST_ADMISSION=on`, and enabled run/profile receipts
record `provider_request_admission: "on"`. Omission keeps the existing environment
and receipt shape. Disable it by omitting the option on a new trial.

Each native invocation gets its own listener and random request path, bound once
to that invocation. A successor never rebinds the earlier listener to a new
process or admission identity. The request check reuses the existing Stop, quota
and canonical admission owners; it does not grant additional work or invent a
second quota counter. Inbound parsing, upstream connection setup and waiting for
the response do not hold the Goal/registry lock. The admitted POST dispatch has
an absolute two-second deadline, shortened by a smaller remaining phase budget.
An uncertain or partially sent request remains unknown and is not retried by
this transport.

Per-invocation receipts distinguish requests started, bytes fully sent, pending
responses and unknown partial sends. `sent` does not certify provider acceptance
or completion; a response still pending when the worker exits remains visible
as pending. Request observations contain identities and transport outcomes,
without request/response bodies, query strings or credentials. Their file writes
run outside the invocation state lock and the canonical admission scope.

The isolated Codex home and checkpoint configuration retain the existing
provider route. Only the native process command receives a temporary route
override for its invocation. SForge may already have selected a host credential
gateway, including an HTTP route; admission forwards to that same effective
route read back from the trial, with its existing credential contract. A loopback
listener alone is not a credential or OS isolation boundary. The caller still
owns provider access, credential isolation and the worker's process/filesystem
boundary. This option changes request admission, not provider identity, scoring
or benchmark qualification.
For HTTPS upstreams, an explicit proxy uses HTTP CONNECT; unsupported proxy
layouts refuse activation before launch. A slow upload can reach the bounded
send deadline and remain unknown even when the upstream has received some bytes.

## Results, timeout and recovery

### Live session observation

Frequent capacity and liveness polls may use
`benchmark.runtime.session_observation.observe_codex_session_tail`. It reads at
most the final 16 MiB of a live rollout by default, keeps only complete JSONL
records, and returns content-free event counts, the latest cumulative token
snapshot, timestamps, and framing diagnostics. Structured terminal provider
failures reuse the same record framing through `provider_failure.py`; free-text
errors are not classified as rate limits. The observation does not return prompts,
assistant messages, tool output, error text, session ids, model ids, or local
paths.

An external controller can call the same path without importing benchmark code:

```sh
python -m benchmark.runtime.session_observation /explicit/session/rollout.jsonl
```

The rollout path is selected by the isolated runner/controller and is never
echoed into the observation. The module is not loaded or invoked by ordinary
workers unless a controller explicitly runs this command.

This bounded tail is an operational signal, not an accounting or integrity
source. Exact usage booking continues to stream the complete explicitly bound
rollout through `read_codex_session_usage`; trajectory conversion and benchmark
integrity continue to use their existing complete artifacts. A missing usage
event in the bounded tail remains unknown rather than becoming zero.

Private per-wake receipts distinguish process success, Turn settlement and
native benchmark results. Sessions are collected once per native filename;
resume updates that copy instead of counting the old prefix in every wake.
Harbor converts each session independently and phase token counts use deltas.

Timeout preserves partial task artifacts for native scoring. Goal receipts
retain the observed transaction on timeout. Cancellation reaps child processes.
Harbor deadlines must exceed scheduler deadlines, which must exceed host
timeouts plus validation and cleanup allowance.
The scheduler wake deadline is derived from the host timeout plus 150 seconds;
the retired LHTB `LOOPX_WAKE_TIMEOUT_SEC` setting is no longer used.

Pending controlled Turns retain their identity across worker restarts. Core
`--resume-turn-key --retry-failed-turn` decides recovery eligibility and retry limits. The runner
does not delete homes or session bindings, edit registries directly, or
monkeypatch CLI internals.

### Native Goal process observations

New `native-goal` and `loopx-goal` worker executions also write
`native-process.json` in the wake directory and include the same observation in
`receipt.json.native_process`. No additional setting is required. The existing
worker owns launch and cleanup; the benchmark capability observes its shared
stdio transport without restarting the process or replaying requests.

The snapshot retains PID, observation time and Linux process-start ticks when
available; the first transport API failure (operation, exception type and message
digest); process return code/signal before cleanup; requested cleanup signals;
and the status observed after cleanup. Startup and failure observations are
written immediately, with atomic owner-only snapshot replacement. Earlier
edges stay in the snapshot. Task text, messages, command arguments, environment
and stderr are not copied into it. A write failure is disclosed separately and
does not replace the original runtime exception or prevent process cleanup.

| Observation | Supported interpretation |
| --- | --- |
| Exit code or signal observed before cleanup | The child was already terminal; the code does not by itself establish root cause. |
| Stream failure while return code is null | The exchange failed while child termination was unobserved; EOF alone is not proof of process death. |
| Signal observed only after cleanup started | Cleanup may have contributed. Do not count this signal alone as a native crash. |
| Exit code 0 with an unfinished transaction | Process exit is not proof of Goal completion. Preserve the protocol failure. |
| Missing start ticks or missing final observation | Identity/terminal evidence remains incomplete; do not infer the missing fact from timestamps. |

These records do not assert OOM, scorer validity, score countability or fault
ownership. An abrupt worker kill may leave only the last successfully written
snapshot. Final error accounting still needs the native transaction and run
evidence. Historical attempts remain frozen and gain no retrospective proof;
new experiment adoption requires the reviewed runner/source profile. Other
worker modes retain their existing receipts and process behavior.

## Migration and qualification

This is the native runtime bridge/adapter slice in the research program's
[engineering plan](../../docs/architecture/rfcs/long-horizon-harness-benchmark-research-program-v0.md#11-engineering-construction-plan).
Synthetic Harbor conformance does not qualify a matched study or a benchmark
score claim. Full LHTB and SWE-Marathon studies retain their own acceptance.

Existing named LHTB/SWE agent imports remain thin compatibility entries; new
studies use the shared entry with explicit modes. Retired WEN controls fail
instead of silently changing their meaning. The old fixed-stage Turn and
automatic-unblock implementations are available in Git at
`8330a974cc2631ffd006d1fb7bd1627d2d690e85`. Historical results and withdrawal
notices retain their original provenance; no old scores are reassigned.

LHTB now uses a **trial home instead of a per-wake home**. This is a disclosed
behavior change, not strict execution parity. Roll back by using the previous
revision and a new trial; do not rewrite active homes or historical receipts.

```sh
uv run --extra test python -m pytest benchmark/tests/test_shared_codex_runtime.py \
  benchmark/tests/test_native_codex_goal.py tests/test_loopx_turn_codex_cli.py
```

Install the intended Harbor version for the adapter tests. Real qualification
also needs installed Codex, the native Harbor backend and independently checked
task output. Unit tests establish no score or model-uplift claim. Validate small
jobs through each benchmark's native configuration before launching a study.

By default, worker calls have no independent turn deadline. Harbor derives their available time from the remaining total phase budget, reserving cleanup and settlement time. An explicit `turn_timeout_sec` remains supported as an operator override.

### Native SForge task entry

The EdgeBench runner accepts `--task-entry seeded-todo|loopx-planned` for
`heartbeat-resume` and `heartbeat-explore`; the heartbeat default is `loopx-planned`.
Official, single and native-Goal profiles reject planned entry before creating
an attempt. Select only this flag for a task-entry ablation and keep all other
inputs fixed. Runtime/profile receipts record the selected entry.

Planned entry uses the existing public planning worker inside SForge's timed,
network-isolated execution process, so it inherits the same API-only proxy and
counts toward the persisted phase deadline. Setup hooks do not invoke a model.
A verified initial planning receipt is reused after an abnormal process resume;
its task identity and Todo lineage are checked again. A failed, missing, stale
or blocked plan cannot start execution. Reusing the receipt does not bypass the
ordinary scheduler's quota, claim, blocker or settlement checks. Retain receipts
and native sessions when comparing planning cost; no active attempt is changed
by selecting this option for a new run.

New planned-entry prompts expose the Host's existing time limits alongside the
unchanged product planning packet. SForge supplies the absolute phase deadline
and observed remaining time, shared by planning and execution, including the
worker's existing startup/settlement reserve and the work window before it. Harbor's separate
planning invocation limit is labeled as a stage cap; it must not be mistaken for
the whole task budget. The observation ages as planning proceeds and does not
refill time, change startup/settlement reserves, or grant execution authority.
This changes planning context for new planned-entry runs. Task identity, Todo
readback and runtime timeout enforcement retain their existing owners; seeded
entry and execution wakes are unchanged. Record the runner revision when comparing
plans. Delivery of the time information does not prove that a model uses it or
improves task outcomes.


### Default effective-Turn cadence

Harbor LoopX modes (`heartbeat`, `turn`, `loopx-goal`) default to
`replan_after_turns: 6`; native EdgeBench `heartbeat-resume` and
`heartbeat-explore` default to `--replan-after-turns 6`. This passes the existing Goal option
`--execution-replan-after-turns` and verifies the persisted
`replan_after_effective_turns` value before execution. The shared TypeScript
control plane still owns which settled work Turns count; adapters do not count
records or completed Todos themselves.

Omitting both cadence options selects six effective work Turns, matching the
product default. The previous benchmark default was three effective work Turns;
the previous product default was five. Explicit settings retain their values.
Idle wakes, tool calls and the planning checkpoint do
not count as effective work Turns; this is a deterministic threshold rather than
a per-wake probability, and other replan triggers can act sooner.
To retain the previous benchmark default in a new trial, pass
`replan_after_turns: 3` in Harbor or `--replan-after-turns 3` in EdgeBench.
For completed-Todo cadence, use `replan_after_todos` / `--replan-after-todos`.
Explicit Turn/Todo settings are mutually
exclusive; effective-Turn counts accept one through six and completed-Todo counts
accept one through five. Resolved runtime and worker
receipts name the selected unit even when no flag was supplied. Non-LoopX
profiles retain their existing behavior. No active attempt, task, scoring, feedback,
spawn permission, or total-budget change is implied.

The two options are independent: `--task-entry` selects where the initial Todo
comes from, while `--replan-after-turns` selects which cadence the shared control
plane uses afterwards. A trial may set either, both, or neither; receipts record
both selections so a comparison keeps every other input fixed.

See [default settings and recommended ablations](SETTINGS.md) for explicit launch flags,
matched controls and rollback.
