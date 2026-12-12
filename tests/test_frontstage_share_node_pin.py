"""The frontstage share bundle must pin the LoopX node probe to its own Node."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

# Both run() helpers prepend Homebrew directories for macOS tooling. On
# ubuntu-24.04 the same prepend puts the image-default Node first, so the
# goal-channel fixture's Effect runtime probe must not rely on PATH order:
# each helper has to pass LOOPX_NODE_BIN: process.execPath (see #10951).
RUN_HELPERS = (
    "examples/export-frontstage-share-bundle.mjs",
    "examples/frontstage-share-bundle-smoke.mjs",
)

RUN_ENV_BLOCK = re.compile(
    r"env:\s*\{[^}]*?"
    r'PATH:\s*\["/opt/homebrew/bin",\s*"/usr/local/bin",\s*process\.env\.PATH\]'
    r'\.filter\(Boolean\)\.join\(":"\),[^}]*?'
    r"LOOPX_NODE_BIN:\s*process\.execPath,",
)


@pytest.mark.parametrize("relpath", RUN_HELPERS)
def test_frontstage_share_run_helpers_pin_job_selected_node(relpath: str) -> None:
    source = (REPO_ROOT / relpath).read_text(encoding="utf-8")
    assert '"/opt/homebrew/bin"' in source, (
        f"{relpath} lost the macOS tooling PATH prepend"
    )
    match = RUN_ENV_BLOCK.search(source)
    assert match, (
        f"{relpath} run() must pass LOOPX_NODE_BIN: process.execPath so the fixture's"
        " Effect runtime probe uses the job-selected Node instead of a shadowing PATH entry"
    )
