# Standard Loop Packs: 5-Minute Neutral Quickstart

LoopX keeps its microkernel domain-neutral: Core manages Goals, Todos, Turns,
leases, quota, and verification receipts, while reusable workflows plug in as
**Domain Packs** without granting Goal or merge authority.

This guide gives contributors and new users a 5-minute, zero-credential entry
point across three standard packs that run completely locally without Lark or
external chat integrations:

1. **Issue Closed-Loop Fix (`issue-fix`)** — reproducible issue intake,
   acceptance-loop verification, and evidence writeback
   ([first-bugfix-loop.md](first-bugfix-loop.md),
   [issue-fix-acceptance-loop-v0.md](../reference/protocols/issue-fix-acceptance-loop-v0.md)).
2. **Exact-Head PR Review (`exact-head-pr-review`)** — deterministic exact-head
   review packets, review-body contract checks, and local-first readiness
   (`wait_for_ci=false`) without granting merge authority.
3. **Long-Horizon Ablation (`long-horizon-ablation`)** — versioned hypothesis
   ledgers, train/eval dataset window guards, and paired experiment replanning.

## Prerequisites

- Git, Python 3.11+ and `uv`
- Node.js 24 LTS (`>=24.21.0`, used by the TypeScript control-plane manifest owner)
- A clean clone of LoopX with test dependencies synced:

```bash
uv sync --extra test
```

## Run All Three Standard Packs

```bash
uv run --extra test python examples/loop-packs/run-standard-packs.py
```

After setup, allow five minutes for the three checks. Look for three `[PASS]`
lines with elapsed times and an exit code of zero. If you see `[FAIL]`, use the
reported stage and rerun that pack with the matching command below.

Each check runs with a temporary home and LoopX runtime root. The runner keeps
the executable search path and the BYOC zero-egress setting, while dropping
parent overrides such as `PYTHONOPTIMIZE` and `GIT_DIR` so assertions stay
active and Git uses the intended repository.

To run one pack or inspect canonical manifest and qualification digests as JSON:

```bash
uv run --extra test python examples/loop-packs/run-standard-packs.py --pack issue-fix --format json
uv run --extra test python examples/loop-packs/run-standard-packs.py --pack exact-head-pr-review --format json
uv run --extra test python examples/loop-packs/run-standard-packs.py --pack long-horizon-ablation --format json
```

For a full run, check that `ok` and each pack's `smoke_executed` are true.
Both `--validate-only` and `--manifest` skip the workflow checks. A successful
validation reports `validate_only: true` and `smoke_executed: false`.
Try the bundled manifest first, then substitute your own path.

```bash
uv run --extra test python examples/loop-packs/run-standard-packs.py --validate-only --format json
uv run --extra test python examples/loop-packs/run-standard-packs.py --manifest examples/loop-packs/issue-fix/manifest.json --format json
```

> **Qualification boundary:** By default, the starter runner evaluates manifests
> against a clearly labeled synthetic offline BYOC guard preview
> (`byoc_observation_mode: "synthetic_offline_preview"`) so external
> contributors can run all checks locally without modifying host networking.
> Pass `--live-byoc` inside an isolated loopback-only environment with
> `LOOPX_BYOC_ZERO_EGRESS=1` to run the live host probe
> (`byoc_observation_mode: "live_host_probe"`), which fails closed when OS-level
> zero-egress isolation is not ready.

Optional host check for a loopback-only environment with `LOOPX_BYOC_ZERO_EGRESS=1` already set.

```bash
uv run --extra test python examples/loop-packs/run-standard-packs.py --validate-only --live-byoc --format json
```

## Anatomy of a Standard Pack

Each pack under `examples/loop-packs/<slug>/manifest.json` follows
`loopx_domain_pack_manifest_v0` (owned by
`loopx/control_plane/domain_pack/manifest.ts`):

- **`capabilities`**: relative in-repo operator and verifier entrypoints with
  explicit `side_effect` ceilings (`read_only`, `workspace_write`, or
  `external_gated`) and `requires_network` declarations.
- **`verify_tree_pack`**: binds public `L0_core` / `L1_public` checks while
  degrading optional private `L2` / `L3` packs cleanly for external
  contributors.
- **`byoc_policy`**: declares zero-egress and telemetry-suppression boundaries
  (`LOOPX_BYOC_ZERO_EGRESS=1`).
- **`authority_policy`**: enforces `grants_goal_authority: false` and
  `grants_merge_authority: false` so packs cannot bypass LoopX governance.

## Where To Go Next

- **Build an independently installable Domain Pack:** inspect the clean-room
  reference package in
  [packages/loopx-domain-pack-reference](../../packages/loopx-domain-pack-reference/README.md)
  and the [Extensions and Capabilities reference](../reference/extensions.md).
- **Contribute to LoopX:** see [CONTRIBUTING.md](../../CONTRIBUTING.md), the
  [Contributor Task Board](../development/contributor-tasks.md), and
  [Testing and Quality](../development/testing-and-quality.md).
- **Try live repository workflows:** follow [Getting started](getting-started.md)
  or [Newcomer command path](newcomer-command-path.md).
- **中文指南：** [标准 Loop Pack：5 分钟中立快速上手](standard-loop-packs.zh-CN.md).
