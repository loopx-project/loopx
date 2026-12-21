from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_status_cli_module_defers_contract_quota_and_markdown_renderer_imports() -> None:
    forbidden = [
        "loopx.contract",
        "loopx.quota",
        "loopx.status",
        "loopx.cli_commands.status_diagnostics",
        "loopx.presentation.renderers.status_markdown",
    ]
    script = (
        "import json, sys\n"
        "import loopx.cli_commands.status\n"
        f"forbidden = {forbidden!r}\n"
        "print(json.dumps([name for name in forbidden if name in sys.modules]))\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT), "PYTHONSAFEPATH": "1"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(completed.stdout) == []


def test_display_report_value_reexport_parity_and_identity_preservation() -> None:
    from loopx import contract, paths

    assert contract.REPORT_IDENTITY_MEMBERS is paths.REPORT_IDENTITY_MEMBERS
    assert contract.display_report_value is paths.display_report_value
    sample = {"goal_id": "demo-goal", "items": [{"path": "docs/readme.md"}]}
    assert paths.display_report_value(sample) == sample
