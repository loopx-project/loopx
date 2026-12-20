from __future__ import annotations

from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_content_ops_and_decision_context_cli_defer_heavy_runtime_imports() -> None:
    checks = [
        (
            "loopx.capabilities.content_ops.cli",
            (
                "loopx.capabilities.content_ops.surface",
                "loopx.capabilities.content_ops.media_cli",
                "loopx.capabilities.content_ops.item_lifecycle",
            ),
        ),
        (
            "loopx.capabilities.decision_context.cli",
            (
                "loopx.capabilities.decision_context.runtime",
                "loopx.capabilities.decision_context.assembler",
                "loopx.control_plane.effect_runtime",
            ),
        ),
    ]
    for module_name, forbidden in checks:
        code = (
            "import importlib, sys\n"
            f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
            f"importlib.import_module({module_name!r})\n"
            f"loaded = [name for name in {forbidden!r} if name in sys.modules]\n"
            "assert not loaded, f'eagerly imported heavy modules: {loaded}'\n"
        )
        proc = subprocess.run(
            [sys.executable, "-I", "-c", code],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, proc.stderr
