# LoopX Pi goal mode

The Pi host adapter for LoopX. Pi is a terminal coding agent whose extensions
register commands, tools, and event handlers; this adapter turns a Pi session
into a LoopX-governed visible goal loop.

## Surface

- **`/loopx`** — with no arguments, runs `loopx bootstrap-command-pack --project .`
  and shows the packet as a widget plus a transcript entry. With a goal text
  argument, runs `loopx start-goal --guided --project . --goal-text "<text>"
  --host-surface pi` and delivers the returned packet directly to the agent as
  a follow-up user message (`sendUserMessage` with `triggerTurn`). For a
  session whose Pi thread is already bound, `start-goal` resolves
  `thread_binding_selected`, the extension mints `pi_session_authority`, and
  the guided transaction starts without a popup box or a manual Enter step.
  Persistent sessions forward a stable, path-digested thread id (or
  `LOOPX_PI_THREAD_ID`). An existing binding resumes its registered lane; an
  unbound session retains the native `identity_selection_gate` packet without
  `pi_session_authority`. A sole candidate is never automatic takeover
  authorization. On first contact in an unbound session, complete
  `register-agent --execute` (or explicit lane selection) and the packet's
  `bind_thread_command` (`loopx bind-agent-thread --host-surface pi --execute`),
  then send `/loopx <goal text>` once more in the same Pi session so the
  extension mints `pi_session_authority.token` and `loopx_goal_activate` can
  arm the loop (CLI `start-goal` reruns never mint `pi_session_authority.token`).
  Sessions without a file (`pi --no-session`) retain explicit identity selection.
  Inspection (`/loopx`, `/loopx status`, `/loopx history`, `/loopx list`) never
  creates or changes session authority. Only explicit guided startup issues the
  activation token and locks its Goal, Agent, registry and capabilities, so
  inspecting a project first cannot constrain a later startup.
  `/loopx resume` re-arms auto-continuation after an explicit pause or an
  aborted run and immediately checks fresh quota admission when Pi is idle.
  A busy Pi session waits for its next `agent_settled` event.
- **`loopx_goal_activate`** — agent-callable tool. Binds the current session to
  the host-verified Pi startup/session packet using its one-time
  `activationToken`, plus the heartbeat `objective`/task_body, then starts the
  quota-gated loop. Goal, agent, registry, and mutation capabilities are
  derived from that packet; compatibility echoes are rejected when they do not
  match the locked authority.
- **`loopx_task_lease`** — agent-callable, explicit facade over the existing
  `task_lease_v0` CLI. It supports `acquire`, `renew`, `transfer`, `release`,
  and read-only `inspect`. The active Pi binding supplies `goalId` and the
  current owner; the model cannot substitute either authority. Mutation calls
  require a non-empty host-verified bound `agentId` and the host-issued
  `task_lease_v0` capability. Typed
  conflict and CAS payloads (for example `workspace_lease_conflict` and
  `lease_cas_mismatch`) are preserved as the tool result.
- **Goal loop** — on every `agent_settled`, the extension probes
  `loopx quota should-run --runtime-profile generic_cli` for the bound goal.
  For a file-backed response, Pi verifies the reader and SHA-256 digest.
  A captured-file delta must point to the same current recovery file as the
  navigation response. Pi reads that full decision and leaves the baseline
  untouched. A mismatched binding or an existing work receipt cannot start
  another Turn. The generic CLI probe remains stateless by default.
  LoopX decides whether to continue (the heartbeat task_body is injected as a
  follow-up), wait with scheduler-hint backoff (unchanged-poll limits apply), or
  stop at a validated terminal no-follow-up. Probe failures fail closed with a
  bounded retry. If Pi reports a final error and Quota would continue, the
  extension rechecks Quota after three minutes. Consecutive failures in that
  session double the delay up to one hour. Workbench restores the scheduled
  check after restart. A successful run or explicit resume resets the delay.
  User input can still proceed immediately.
- **Abort boundary** — pressing Escape while Pi is running persists
  `autoResume: false` before `agent_settled`, cancels any pending backoff timer,
  and fences an in-flight quota probe. For persistent sessions, the loop stays
  paused across Pi restarts until `/loopx resume` or a fresh goal activation
  explicitly re-arms it.
- **Input boundary (in-band guidance)** — observed Pi `input` events with source
  `interactive` or `rpc` defer scheduled and in-flight continuation probes for
  the active user turn so LoopX never injects a competing heartbeat mid-turn.
  When that guidance turn completes normally (`stopReason === "stop"`),
  `autoResume` stays armed and continuation resumes automatically on
  `agent_settled`.
- **Pause reasons** — durable pauses are recorded only for explicit `/loopx pause`
  or `/loopx stop` (`pauseReason: "explicit_pause"`), Escape/abort
  (`pauseReason: "aborted"`), OAuth/auth expiry (`pauseReason: "auth_expired"`),
  or Core `stop_until_explicit_resume`. Explicit `/loopx resume` clears the
  reason and re-arms with fresh quota admission. The reason is diagnostic;
  durable `autoResume` and LoopX quota still authorize continuation. While
  saving an explicit pause, a session-local fence also denies dispatch. If
  saving fails, that instance stays stopped and reports that the pause may not
  survive restart; restore storage before explicit resume.
- **Workbench queue** — if the extension starts a run while a Workbench
  message is in flight, Pi accepts it as a native `followUp`. The same request
  starts normally when Pi is idle. A queued response means accepted. Workbench
  keeps the turn open through `agent_settled`. In RPC mode the extension
  releases this event while it checks Quota. Incoming guidance invalidates
  that check. If a native run starts during Goal lookup, Workbench waits
  before reapplying the session mode and submitting the message.
- **Origin limits** — `extension` does not identify which extension sent input.
  A user start without an observed input event compares its text to the last
  injected prompt. Other user starts and custom starts defer continuation only
  for this run. Compaction alone identifies no sender and grants no resume.
  Older saved pauses still require an explicit resume.

## Install / uninstall

```bash
loopx slash-commands --install --surface pi --pi-project .
loopx slash-commands --uninstall --surface pi --pi-project .
loopx slash-commands --install --surface pi --pi-scope user
loopx slash-commands --inspect --surface pi --pi-project .
loopx slash-commands --uninstall --surface pi --pi-scope user
```

Installs two LoopX-managed files into the project (loaded after project
trust):

- `.pi/extensions/loopx-goal.ts` — the extension adapter that registers
  `/loopx`, `loopx_goal_activate`, `loopx_task_lease`, and the `agent_settled`
  loop wiring.
- `.pi/extensions/pi-goal-loop-runtime.mjs` — the quota/wait/store loop core
  (not auto-discovered as an extension; the adapter imports it directly).

Pi's extension loader aliases `typebox` and the `@earendil-works/*` packages,
so no local `node_modules` are required. The `--pi-project` flag points the
installer at the target project so the command is correct even when run from
another directory; `agent-onboard --agent-type pi --project <path>` emits the
resolved project automatically.

The optional user scope installs the same adapter as
`<agent-dir>/extensions/loopx/index.ts` with the runtime beside it. Pi
discovers `index.ts` inside extension subdirectories. `<agent-dir>` defaults to
`~/.pi/agent` and follows `PI_CODING_AGENT_DIR`. Inspect reports both scopes as
absent, current, stale, partial, or user-owned, and warns when both entries
would load in the same project. Run Pi `/reload` or restart after install,
upgrade, or uninstall. Only the adapter is global: bindings remain under the
active project's `.loopx/pi/`.

## State

Bindings persist under `<project>/.loopx/pi/` (gitignored), keyed by session.
Override with `LOOPX_PI_STATE_DIR`. Invoke the CLI binary via `LOOPX_BIN`.

Sessions without a session file (`pi --no-session`) are ephemeral: the
adapter uses a unique in-memory identity per extension instance and never
persists its binding, so a later `--no-session` run cannot inherit the
previous run's goal and must activate again through `loopx_goal_activate`.

## Explicit task leases

Lease support is explicit at the tool call, while its mutation capability is
host-bound. Start the Pi flow with `/loopx <goal text>` and use the
`pi_session_authority.token` from that startup packet when activating:

```text
loopx_goal_activate({
  activationToken: "<pi_session_authority.token>",
  objective: "<heartbeat_prompt.task_body>"
})
```

The authority is locked to this Pi session. A later activation that changes the
goal, agent, registry, or capability set returns a typed authority failure and
does not reach the lease CLI. Re-run `/loopx <goal text>` in a new host session
when a different authority is required.

After activation, call the lease tool with only the lifecycle fields:

```text
loopx_task_lease({
  action: "acquire",
  todoId: "todo_ab12cd34ef56",
  idempotencyKey: "pi-turn-42",
  writeScopes: ["loopx/**"],
  ttlSeconds: 10800
})
```

`renew`, `transfer`, and `release` require the lease's `expectedVersion`;
`transfer` additionally takes `newOwner` and `newIdempotencyKey`. `inspect`
is read-only and only needs the active goal binding. Pi does not automatically
acquire, renew, transfer, or release leases. The equivalent CLI fallback is:

```bash
loopx --registry <registry> --format json task-lease acquire \
  --goal-id <goal> --todo-id <todo> --owner <agent> \
  --idempotency-key <turn-key> --write-scope 'loopx/**'
```

The same fallback uses `renew`, `transfer`, `release`, or `inspect` in place
of `acquire`; `renew`/`transfer`/`release` pass `--expected-version`, and
`transfer` also passes `--new-owner` and `--new-idempotency-key`:

```bash
loopx --registry <registry> --format json task-lease renew \
  --goal-id <goal> --todo-id <todo> --owner <agent> \
  --idempotency-key <turn-key> --expected-version <version>
loopx --registry <registry> --format json task-lease inspect \
  --goal-id <goal> --todo-id <todo>
```

The tool exposes public-safe typed receipts and conflicts only. It does not
grant authority outside the active LoopX goal binding, bypass registration,
change quota/scheduler/todo defaults, or copy Pi transcripts, credentials, or
session paths into LoopX state.

## First-time setup (unbound Pi session)

`pi_session_authority.token` is minted only by the Pi extension's `/loopx <goal>`
handler when `start-goal` reports `activation_allowed: true`. Running
`loopx start-goal --agent-id <agent> --host-surface pi` from the CLI never
mints `pi_session_authority.token`.

For a project Pi has not bound yet:

1. Start Pi with a stable project-scoped thread id (see below) so the binding
   survives restarts:
   ```bash
   export LOOPX_PI_THREAD_ID="my-project-loopx"
   pi
   ```
2. Run `/loopx <goal text>` once in Pi. Follow the delivered
   `identity_selection_gate` packet to connect the project if needed, register
   a fresh agent (`register-agent --execute`) or select an explicitly requested
   existing lane, and run its `bind_thread_command`
   (`loopx bind-agent-thread --goal-id <goal> --thread-id <thread-id> --host-surface pi --agent-id <agent> --execute`).
3. Send `/loopx <goal text>` a second time in the same Pi session. The
   extension now resolves `thread_binding_selected`, attaches
   `pi_session_authority`, and `loopx_goal_activate` arms automatic
   continuation.

## Stable identity across launches

By default, `piThreadId()` derives the LoopX host thread id from the Pi session
file path. Pi creates a new session file for each launch
(`<ISO timestamp>_<uuid>.jsonl`), so the derived thread id changes every time.
This means an already-bound agent lane requires re-binding on every fresh Pi
session.

Two supported options keep the thread id stable:

**Option 1 — environment variable (recommended).**
Set `LOOPX_PI_THREAD_ID` to any stable, project-scoped identifier before
starting Pi. The adapter uses that value verbatim and ignores the session file
path:

```bash
export LOOPX_PI_THREAD_ID="my-project-loopx"
pi
```

Pick a value unique to the project, such as a slug of the project directory
name. Once a lane is bound under this id, every subsequent Pi session in the
same project resolves that lane without a re-bind.

**Option 2 — fixed session file path.**
Start Pi with `pi --session <fixed-path>`. The session file path stays constant
across restarts, so the path-digested thread id is also constant:

```bash
pi --session ~/.pi/agent/sessions/my-project/loopx-session.jsonl
```

Without either option, a first-time user must bind the lane once per Pi
session. The identity-selection packet returned by `/loopx <goal text>` still
works; the binding just does not survive a fresh launch.

## Boundary

The extension reads only LoopX public-safe state and never copies raw
transcripts, credentials, or local session paths. LoopX quota controls continuation.
Ordinary input keeps automatic continuation armed. After an explicit pause or
abort, use `/loopx resume` or re-activate the goal. External writes require
active LoopX state or owner authorization.

On `session_shutdown` (session switch, fork, or reload) the extension instance
is atomically disposed: every timer is cancelled and an in-flight quota probe
that returns afterwards stops at the disposed guard, so the old session can
never inject a follow-up or reschedule past the reload / session-replacement
boundary.

## Pause and resume boundaries

An explicit host abort or Core `stop_until_explicit_resume` disarms automatic
continuation and cancels its timer. Idle events and ordinary prompts do not
re-arm it. Resolve the Core Goal/quota stop, then use `/loopx resume`; an idle
session immediately obtains fresh admission without another prompt or settle
event. A dependency wait restores bounded checks, and a Core stop pauses again
without sending a task. A pre-pause probe cannot delay or replace the fresh
check. Pause/resume advances the existing binding generation, so a late
pre-pause result cannot send a task afterward.
Use `/loopx status` and `loopx quota should-run --goal-id <goal_id> --agent-id
<agent_id>` to distinguish host binding from Core permission. Validated
no-follow-up stops; dependency waits retain bounded checks without model calls.
Already-started tools and original settlement are not cancelled by this gate.
