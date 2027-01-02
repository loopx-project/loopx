# Check the same replan schedules on File and SQLite

[Atomic kernel verification](../../atomic-kernel-verification-v0.md) §§7–11, based on `1eb142aa2c`.

The [December audit](2026-12-30-kernel-registration.md) counted literal references. Use
`node loopx/control_plane/verify_tree/drift_guard.ts --kernel-plan` to inspect the expanded plan.
It includes all 61 regression proofs and 19 adapters. Of those adapters, 18 compare production
observations and `LifetimeParity.mjs` remains a storage prototype. The remaining 26 steps run
tests. Registration alone gives no execution result.

In `node regression/ReplanGuardParity.mjs`, eight possible moves at each of three steps
yield 512 schedules. Alternating providers by index put every final recovery on File and
every final approval on SQLite. Running each schedule on both providers gives 1,024 terminal
probes. Equal prefixes must agree across providers before Lean checks the 584 distinct traces.
A live dependency must block supersession for the expected reason.

On Node 24.24.0 and Lean 4.22.0, all probes and six ordered blocker observations passed,
and all six model mutations were rejected. As a separate control, discard the observed pending
edges only after a final SQLite recovery. The old matrix missed the change. The paired run
rejected it after arming the first waiter twice and recovering.

This increases store executions. A single local comparison on `b734fc3684` took 25.08 s
before and 40.92 s after expanding coverage. These timings do not predict CI latency.
The comparison covers the selected schedules and projections. It leaves general cross-store
equivalence and the production lifetime migration open.
