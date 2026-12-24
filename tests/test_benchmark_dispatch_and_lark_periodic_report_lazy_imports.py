from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys


REPO_ROOT = Path(__file__).resolve().parents[1]


def _probe_import(statement: str, forbidden: list[str]) -> list[str]:
    code = (
        "import json, sys\n"
        f"{statement}\n"
        f"forbidden = {forbidden!r}\n"
        "loaded = [name for name in forbidden if name in sys.modules]\n"
        "print(json.dumps(loaded))\n"
    )
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"LOOPX_RUNTIME_ROOT", "CODEX_HOME"}
    }
    env["PYTHONPATH"] = str(REPO_ROOT)
    completed = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    return json.loads(completed.stdout.strip().splitlines()[-1])


def test_benchmark_dispatch_and_experiment_board_defer_heavy_runtime_modules() -> None:
    forbidden = [
        "loopx.history",
        "loopx.registry",
        "loopx.capabilities.benchmark_toolkit",
        "loopx.cli_commands.benchmark_boundary",
        "loopx.cli_commands.benchmark_study",
        "loopx.cli_commands.benchmark_trajectory",
        "loopx.cli_commands.benchmark_frontier",
    ]
    loaded = _probe_import(
        "import loopx.cli_commands.benchmark_dispatch\n"
        "import loopx.cli_commands.benchmark_experiment_board",
        forbidden,
    )
    assert loaded == []


def test_lark_periodic_report_cli_defers_heavy_runtime_modules() -> None:
    forbidden = [
        "loopx.history",
        "loopx.paths",
        "loopx.capabilities.periodic_report.cli",
        "loopx.extensions.runtime",
        "loopx.extensions.lark.cli_resolution",
        "loopx.extensions.lark.miaoda_report",
        "loopx.extensions.lark.periodic_report_delivery",
    ]
    loaded = _probe_import(
        "import argparse\n"
        "from loopx.extensions.lark.periodic_report_cli import register_lark_periodic_report_commands\n"
        "parser = argparse.ArgumentParser()\n"
        "sub = parser.add_subparsers(dest='periodic_report_command')\n"
        "register_lark_periodic_report_commands(sub, lambda p: p.add_argument('--format', default='text'))",
        forbidden,
    )
    assert loaded == []


def test_lazy_exports_preserve_attribute_access_and_monkeypatch(monkeypatch) -> None:
    from loopx.cli_commands import benchmark_dispatch, benchmark_experiment_board
    from loopx.extensions.lark import periodic_report_cli

    assert isinstance(benchmark_dispatch.BENCHMARK_PROJECT_COMMANDS, set)
    assert callable(benchmark_experiment_board.build_benchmark_experiment_board)
    assert callable(periodic_report_cli.deliver_periodic_report_to_miaoda)

    sentinel = object()
    monkeypatch.setattr(periodic_report_cli, "deliver_periodic_report_to_miaoda", sentinel)
    assert periodic_report_cli._resolve("deliver_periodic_report_to_miaoda") is sentinel
    board_sentinel = object()
    monkeypatch.setattr(benchmark_experiment_board, "build_benchmark_experiment_board", board_sentinel)
    assert benchmark_experiment_board._lazy("build_benchmark_experiment_board") is board_sentinel
