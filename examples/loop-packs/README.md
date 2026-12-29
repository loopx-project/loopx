# Standard Loop Packs (5-Minute Neutral Starter)

These three ready-to-run packs demonstrate LoopX's neutral Apache-2.0 microkernel
without Lark, chat bots, or cloud credentials:

| Pack | Purpose | Manifest | Offline Verification Smoke |
| --- | --- | --- | --- |
| `issue-fix` | Closed-loop issue reproduction, fix, and acceptance verification | `issue-fix/manifest.json` | `examples/issue-fix-acceptance-loop-smoke.py` |
| `exact-head-pr-review` | Exact-head PR review packet, diff audit, and verdict contract (`wait_for_ci=false`) | `exact-head-pr-review/manifest.json` | `examples/pr-review-command-smoke.py` |
| `long-horizon-ablation` | Hypothesis ledger, dataset window guards, and paired ablation replanning | `long-horizon-ablation/manifest.json` | `examples/ml-experiment-domain-pack-smoke.py` |

## Run All Three Packs

With Git, Python 3.11+, Node.js 24.21+ and `uv`, allow five minutes after
`uv sync --extra test`. Run from the repository root.

```bash
uv run --extra test python examples/loop-packs/run-standard-packs.py
```

Run a single pack, validate a custom manifest file, or emit machine-readable JSON:

```bash
uv run --extra test python examples/loop-packs/run-standard-packs.py --pack exact-head-pr-review --format json
uv run --extra test python examples/loop-packs/run-standard-packs.py --validate-only --format json
uv run --extra test python examples/loop-packs/run-standard-packs.py --manifest examples/loop-packs/issue-fix/manifest.json --format json
```

On success, the default command prints three `[PASS]` lines with elapsed times. Each pack goes through two steps.

1. The runner reads each `manifest.json` fail-closed (rejecting symlinks, FIFOs, oversized
   files, and malformed JSON), validates it through the TypeScript single owner
   (`loopx/control_plane/domain_pack/manifest.ts`), and verifies non-escalating
   authority (`grants_goal_authority: false`, `grants_merge_authority: false`)
   plus clearly labeled synthetic offline BYOC preview qualification (or live
   host BYOC probing when `--live-byoc` is passed).
2. The verification script runs with a temporary `HOME` and `LOOPX_RUNTIME_ROOT`.
   The script keeps assertions enabled even if the parent sets `PYTHONOPTIMIZE`.

Both `--validate-only` and `--manifest` skip step 2. Check `smoke_executed`
alongside `ok` before counting a workflow as passed.

Optional host check for a loopback-only environment with `LOOPX_BYOC_ZERO_EGRESS=1` already set.

```bash
uv run --extra test python examples/loop-packs/run-standard-packs.py --validate-only --live-byoc --format json
```

## Next Steps

- Read the contributor walkthrough in
  [docs/guides/standard-loop-packs.md](../../docs/guides/standard-loop-packs.md).
- Inspect the standalone installable reference package in
  [packages/loopx-domain-pack-reference](../../packages/loopx-domain-pack-reference/README.md).
- Review the extension and Domain Pack boundary in
  [docs/reference/extensions.md](../../docs/reference/extensions.md).
