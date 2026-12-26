# Standard Loop Packs (5-Minute Neutral Starter)

These three ready-to-run packs demonstrate LoopX's neutral Apache-2.0 microkernel
without Lark, chat bots, or cloud credentials:

| Pack | Purpose | Manifest | Offline Verification Smoke |
| --- | --- | --- | --- |
| `issue-fix` | Closed-loop issue reproduction, fix, and acceptance verification | `issue-fix/manifest.json` | `examples/issue-fix-acceptance-loop-smoke.py` |
| `exact-head-pr-review` | Exact-head PR review packet, diff audit, and verdict contract (`wait_for_ci=false`) | `exact-head-pr-review/manifest.json` | `examples/pr-review-command-smoke.py` |
| `long-horizon-ablation` | Hypothesis ledger, dataset window guards, and paired ablation replanning | `long-horizon-ablation/manifest.json` | `examples/ml-experiment-domain-pack-smoke.py` |

## Run All Three Packs in Under 1 Minute

From a fresh checkout (after `uv sync --extra test`):

```bash
uv run --extra test python examples/loop-packs/run-standard-packs.py
```

Run a single pack, validate a custom manifest file, or emit machine-readable JSON:

```bash
uv run --extra test python examples/loop-packs/run-standard-packs.py --pack exact-head-pr-review --format json
uv run --extra test python examples/loop-packs/run-standard-packs.py --validate-only --format json
uv run --extra test python examples/loop-packs/run-standard-packs.py --manifest path/to/manifest.json --format json
uv run --extra test python examples/loop-packs/run-standard-packs.py --validate-only --live-byoc --format json
```

Every run:

1. Reads each `manifest.json` fail-closed (rejecting symlinks, FIFOs, oversized
   files, and malformed JSON), validates it through the TypeScript single owner
   (`loopx/control_plane/domain_pack/manifest.ts`), and verifies non-escalating
   authority (`grants_goal_authority: false`, `grants_merge_authority: false`)
   plus clearly labeled synthetic offline BYOC preview qualification (or live
   host BYOC probing when `--live-byoc` is passed).
2. Executes each pack's verification smoke inside an isolated temporary `HOME`
   and `LOOPX_RUNTIME_ROOT` so your personal LoopX state is never touched.

## Next Steps

- Read the contributor walkthrough in
  [docs/guides/standard-loop-packs.md](../../docs/guides/standard-loop-packs.md).
- Inspect the standalone installable reference package in
  [packages/loopx-domain-pack-reference](../../packages/loopx-domain-pack-reference/README.md).
- Review the extension and Domain Pack boundary in
  [docs/reference/extensions.md](../../docs/reference/extensions.md).
