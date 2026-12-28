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

### Share just the trace digest

Run the same oracle with the pack's read-only CLI tool to omit the workload
and timing samples from the result.

```sh
node --experimental-strip-types examples/domain-packs/ai-infra-perf-pack/verify.ts "$(git rev-parse HEAD)" trace-digest
```

Compare `traceSha256` with `tier0.traceSha256` from the first command. They
must agree. The manifest digest changes because this command declares its
tool and output policy. An unknown command fails before the handler runs.
The host supplies the handler for the pinned manifest. The runner matches
its tool ID, capability, command, input schema version and any required
execution flag. It never invokes a shell from a manifest declaration.

For `digest_only` the host returns a lowercase SHA-256 string. For
`opaque_summary_ref` it returns `ref:` followed by 32 lowercase hexadecimal
digits identifying a host-owned summary. The host must generate an opaque,
non-authorizing identifier and enforce access on lookup. Core checks the
shape, discards invalid results and suppresses projected operator error
details. The two commands above require no database.

### Keep a synthetic trace in local PostgreSQL

Run as a non-root user with matching `initdb`, `pg_ctl` and `psql` on
`PATH` (tested with PostgreSQL 16.13). Only this mode needs PostgreSQL.

```sh
node --experimental-strip-types examples/domain-packs/ai-infra-perf-pack/verify.ts "$(git rev-parse HEAD)" trace-ref
```

The sample host creates a temporary cluster with a private Unix socket and
no TCP listener. It ignores inherited database connection settings. It stores
the reference trace and a random marker in the host's own table. The operator
matches its replay digest and revision through a read-only view. The only
domain field in the JSON receipt is `summaryRef`.

The command checks that a different digest or revision finds no row. After
restarting the server it verifies that the view reader cannot read the raw
row even with the returned reference, then checks the original bytes and marker
as the owner. The command removes the cluster on exit, so each reference is
valid only inside its run. The pack declares a loopback policy. The socket
configuration alone does not certify network isolation for the whole host.
