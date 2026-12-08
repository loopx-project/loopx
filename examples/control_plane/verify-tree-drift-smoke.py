#!/usr/bin/env python3
"""Mechanical anti-drift smoke for LoopX's TypeScript VerifyTree spine (`pack_loopx.ts`).

Runs `--offline` by default for deterministic CI and `loopx canary premerge`,
supports optional `LOOPX_PRIVATE_VERIFY_TREES_DIR` verification for mounted
external L2/L3 packs (emitting `skipped_unmounted_public_contributor` when unset),
and accepts `--open-prs-json <path>` to audit live GitHub open pull requests.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DRIFT_GUARD_TS = REPO_ROOT / "loopx" / "control_plane" / "verify_tree" / "drift_guard.ts"


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    node_bin = shutil.which("node")
    if not node_bin:
        print("verify-tree-drift-smoke: FAIL (node executable not found)", file=sys.stderr)
        return 1
    if not any(flag in args for flag in ("--open-prs-json", "--offline")):
        args = ["--offline", *args]
    completed = subprocess.run(
        [
            node_bin,
            "--no-warnings",
            "--experimental-strip-types",
            str(DRIFT_GUARD_TS),
            "--repo-root",
            str(REPO_ROOT),
            *args,
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if completed.stdout:
        sys.stdout.write(completed.stdout)
    if completed.stderr:
        sys.stderr.write(completed.stderr)
    return completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())
