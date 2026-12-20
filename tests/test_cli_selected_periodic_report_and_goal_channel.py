from __future__ import annotations

import subprocess
import sys

from loopx.cli import build_parser
from loopx.cli_runtime import _build_selected_parser, _select_full_install_command


def test_periodic_report_and_goal_channel_selected_parsers_match_full_cli_help() -> None:
    full = build_parser()
    full_subparsers = next(
        action for action in full._actions if getattr(action, "_loopx_root_commands", False)
    )
    for cmd in ("periodic-report", "goal-channel"):
        assert _select_full_install_command(cmd) is True
        selected = _build_selected_parser(cmd)
        selected_subparsers = next(
            action for action in selected._actions if getattr(action, "_loopx_root_commands", False)
        )
        assert selected_subparsers.choices[cmd].format_help() == full_subparsers.choices[cmd].format_help()


def test_selected_periodic_report_and_goal_channel_avoid_importing_full_cli_facade() -> None:
    for cmd in ("periodic-report", "goal-channel"):
        code = (
            "import sys\n"
            "from loopx.cli_runtime import main\n"
            "try:\n"
            f"    main([{cmd!r}, '--help'])\n"
            "except SystemExit as exc:\n"
            "    assert exc.code == 0\n"
            "assert 'loopx.cli' not in sys.modules, 'selected command imported full loopx.cli facade'\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, proc.stderr
