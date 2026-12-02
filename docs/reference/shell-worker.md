# Shell worker Host failures

The worker's probe consumes the Core decision through `quota should-run
--scheduler-observation`. It gets the current wake decision, cadence, stop and
recovery identity without sending the model's work packet or overriding context
delivery. This request does not admit a Turn, capture model input or spend
quota; an actual wake still uses its own normal entry point and context policy.

Use the worker and CLI from the same LoopX build. An older CLI that rejects the
observation request prevents the worker from waking; pair the versions before
resuming. Keep the worker state and original receipts when upgrading or rolling
back. The existing explicit full view and historical readers remain available.

`scripts/external_scheduler_worker.py` remains observe-only unless `--wake-cmd`
is configured. Ordinary opaque shell commands retain their existing behavior.
The optional `--wake-host-failure` adapter consumes the configured Host's JSON
stdout receipt and uses the existing Codex Host failure policy. Native benchmark
heartbeat workers enable this adapter; plain/native-Goal and governed Turn
workers retain their existing routes. This changes failed heartbeat dispatch,
not task scoring, submission allowances, model selection or account selection.

The cooperating Host echoes `LOOPX_HOST_ATTEMPT_ID` in `host_attempt_id` and
returns `ok` and an agent-scoped `session.session_id`. On failure it supplies
the existing `loopx_turn_host_failure_v0` record in `host_failure`. One returned
process observation has attempt 1. The supervisor owns the durable attempt count
for its configuration. Keep provider prose, tool output and credentials out of
the failure record. A matching attempt ID is required to adopt a session or
qualify a retry. An absent or mismatched ID leaves the original attempt pending.
When recovery includes a handoff, a successful receipt also echoes the original
`recovery_handoff_sha256`. Missing or mismatched confirmation holds the original attempt.
If the runtime fails to start, reports a typed request error, or returns no
usable observation, the worker holds the original attempt and reports the
replan outcome as unknown for recovery.
Invalid or truncated output, process timeout, a changed session and unrecognized
failures also remain unknown.

Before invoking the Host, the worker atomically persists a started attempt and
holds a nonblocking single-consumer lock for the configured state path. An
interrupted or unreadable original attempt prevents new dispatch. Hard quota,
authentication and unknown failures require the original Host's recovery;
restarting, changing a Todo/reset token or removing the opt-in flag does not
erase that hold. A configuration mismatch also stays held. Core Stop still
wins, without declaring that the original effect was settled.
The same lock also protects a content-free `<state-file>.host-attempt` witness.
It is marked pending before the main started record and Host invocation, and
resolved only after confirmed success is committed to the main state. A pending
or unreadable witness keeps the guarded route even when the main JSON is damaged
or missing and the flag is removed. Conflicting or interrupted writes hold
without another Host call; Core Stop remains readable and preserves the evidence.
Retain both files during recovery, upgrade and rollback. This is local process
evidence, not a new Core state owner or a generic unlock. Once success is confirmed,
disabling the flag retains ordinary command behavior; never-guarded paths are
unchanged, including their existing treatment of damaged backoff state.
For a predecessor without the witness, the matching Host-adapter lock record
also retains the guarded route when its primary state is unreadable or missing.
An unrelated ordinary lock does not enable the adapter. This compatibility
readback never treats PID liveness as permission to dispatch or bypass the lock.
An explicit resolved witness takes precedence over that older lock record;
flag-off commands retain ordinary validation of damaged primary state without
reopening a completed Host attempt. State and witness are rechecked after
acquiring the lock, so a contender cannot revive an earlier observation after
the original Host has committed success.
The retained adapter lock also fences its initial Core read before intent is
written; after confirmed success, flag-off commands keep their ordinary result
handling under that fence.
An explicitly configured `--wake-stop-exit-code` also remains a worker stop
after restart, without another dispatch or a Goal-completion claim. It cannot
clear a prior failed/unknown attempt, which is checked before invoking the Host.

Only an explicit retryable Host result with a retained session can use the
existing bounded same-configuration retry policy. Retry deadlines and attempts
survive worker restart. Each retry rechecks Core admission and passes its exact
session to the native worker, which refuses a missing/replaced binding before
model invocation. A retry reads that original binding even when normal wakes
use fresh context. A confirmed successful response ends the failure streak;
an exhausted policy remains held. Provider hold/backoff is checked before
recording a new semantic replan attempt; a rejected dispatch cannot consume one.
For a replan, dispatch also binds the Host attempt to its original obligation.
A permitted transport retry may continue that one unknown semantic attempt only
while current admission retains the exact Goal/agent scope and obligation. It
reuses the recorded attempt and session, preserves its evidence, and does not
acknowledge or settle the obligation. Changed admission, multiple unresolved
attempts, interrupted dispatch, or legacy state without this association still
requires original recovery. After transport success, an unchanged unresolved
obligation remains paused; it cannot authorize another semantic attempt. Host
state is local transport evidence, not Goal/Todo/quota authority or completion.
If the original canonical settlement is instead verified complete, the worker
may continue newly admitted work under the same bounded Host retry policy.
It requires one exact dispatch-bound original attempt and rechecks its original
settlement identity, including after a saved recovery marker survives restart.
A changed admission or local marker alone cannot supply that proof. Missing,
conflicting or unreadable proof retains the hold; session, backoff, retry limits
and Core Stop still apply. Recovery never repeats the original refresh or spend.

For ordinary wakes, keep the same state-file path when switching between a
project registry and its registered global link. The worker checks that both
routes resolve to the same Goal source and runtime before associating the
original attempt with current admission. An unknown result or an unverifiable
link keeps the attempt held. Once the original settlement is verified, the
worker can follow newly admitted work. Core Stop ends the worker. For a guarded
Host retry, use the original configured invocation.

Inspect the existing state file, the original wake's `receipt.json`, and the
content-free `host_failure_hold` / `host_failure_backoff` liveness output. Use
the original Host's verified recovery path; deleting state or selecting a new
state-file path is not recovery. This adapter provides no generic unlock,
credential rotation, quota purchase or automatic account handoff. Separate state
paths/uncooperating writers are outside its single-consumer guarantee. Retain
the state during upgrade/rollback; disabling observation does not settle an
already-started call. Stop the worker before rolling back to a version without
this adapter: older workers cannot enforce its held-attempt marker.
Installation alone does not modify a frozen experiment.

Qualification uses synthetic provider envelopes and real local child processes,
including bounded retries, crash/restart, missing session, corrupt state,
concurrency and Stop. It proves the adapter's dispatch rules, not real provider
allowance, model outcome quality, complete billing or long-horizon benefit.
