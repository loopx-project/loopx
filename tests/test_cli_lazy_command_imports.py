from __future__ import annotations

import subprocess
import sys


def test_cli_command_modules_defer_heavy_runtime_imports() -> None:
    checks = [
        ("loopx.cli_commands.agent_directory", ("loopx.status", "loopx.history")),
        ("loopx.capabilities.periodic_report.cli", ("loopx.history", "loopx.status")),
        ("loopx.capabilities.periodic_report.presets", ("loopx.history", "loopx.status")),
    ]
    for module_name, forbidden in checks:
        code = (
            "import importlib, sys\n"
            f"importlib.import_module({module_name!r})\n"
            f"loaded = [name for name in {forbidden!r} if name in sys.modules]\n"
            "assert not loaded, f'eagerly imported heavy modules: {loaded}'\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, proc.stderr
