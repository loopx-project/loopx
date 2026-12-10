# AI infrastructure performance pack example

This public example checks deterministic prefix-cache scheduling in a disposable
local Git worktree. It uses synthetic token IDs and runs on CPU with Git and the
Node.js version required by LoopX Core.

From the LoopX checkout, run the public VerifyTree leaf against a full commit ID
containing this example:

```sh
node --experimental-strip-types examples/domain-packs/ai-infra-perf-pack/verify.ts "$(git rev-parse HEAD)"
```

The candidate hashes each complete token block with its parent digest. Within an
arrival batch it chooses the request with the most reusable tokens, breaking ties
by arrival order. As blocks become resident, only requests waiting for those
blocks are reprioritized. The reference compares literal tokens against prior requests.
Both start with an empty cache for each workload. The public oracle checks the
entire service order and reused and computed token counts, including distinct
prefixes with the same tail, requests that end mid-block, and requests reprioritized
multiple times in a batch. The verifier exits
nonzero on a mismatch.

The JSON receipt records the commit and manifest digest, the Tier 0 trace
digest, and a Tier 1 reference–hash–hash–reference replay of the same workload.
Both arms run in fresh Node subprocesses. The elapsed times cover replay,
including cache construction. They exclude process startup and are diagnostic.
Each timed run must match the reference trace before the runner returns samples.

The Core runner validates the Domain Pack and public VerifyTree binding and
then runs the trusted operator from the pinned worktree. A Node subprocess can
read the operator and has no filesystem write permission. The verifier retains
its literal-prefix oracle in the parent process. This local L0/L1 example uses
public fixtures. Kernel execution, GPU profiling and the sealed Tier 2 evaluator
remain separate stages.
