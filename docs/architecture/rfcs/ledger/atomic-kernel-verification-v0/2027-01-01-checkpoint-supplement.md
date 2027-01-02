# Supplementing a missing checkpoint once

[Atomic kernel verification](../../atomic-kernel-verification-v0.md) §§5–7,
base `5c4007f48b`. The existing Verify Tree RecoveryParity adapter now
compares 64 more decisions for a new judgment on an ordinary committed refresh.
A supplement requires an explicitly missing, unsatisfied checkpoint,
no later vision, no repeated mutation and no outstanding workspace requirement.
Receipt presence alone cannot change that decision. The matrix includes
inconsistent checkpoint fields as negative inputs.

With Lean 4.22.0 and Node 24.24.0, `node regression/RecoveryParity.mjs`
checked 656 observations and rejected four negative controls. Removing only
the ordinary supplement guard against repeated mutations left all 592 previous
observations green. The extended check rejected the change with and without a
receipt. The retry repeated the original next action exactly, so a changed
payload could not mask the missing guard.

The existing CLI checkpoint test also passed for both judgment forms on SQLite
and in a local File fixture variant. Two concurrent retries appended one
supplement, replay appended none and two spend requests produced one debit.
The proof models decisions. The CLI runs sample schedules and do not establish
arbitrary storage interleavings or blocked-replan and monitor recovery.
