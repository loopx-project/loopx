from __future__ import annotations

import os
from pathlib import Path
import sys
import time

import pytest

from loopx.control_plane.turn_driver.command_validation import (
    build_loopx_turn_command_validator,
)


def test_command_validator_timeout_terminates_grandchild_process_group(tmp_path: Path) -> None:
    if os.name == "nt":
        pytest.skip("POSIX process-group cleanup test")

    pid_file = tmp_path / "grandchild.pid"
    script = tmp_path / "spawn_child.py"
    script.write_text(
        "import subprocess, sys, time\n"
        f"child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pid_file)!r}, 'w', encoding='utf-8').write(str(child.pid))\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )

    validate = build_loopx_turn_command_validator(
        [sys.executable, str(script)],
        project=tmp_path,
        timeout_seconds=1.0,
    )
    receipt = validate({}, {})
    assert receipt["status"] == "inconclusive"
    assert receipt["recovery_kind"] == "repair_required"

    child_pid = int(pid_file.read_text(encoding="utf-8").strip())
    deadline = time.monotonic() + 2.0
    alive = True
    while time.monotonic() < deadline:
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            alive = False
            break
        time.sleep(0.05)
    assert alive is False, f"grandchild validator process {child_pid} leaked after timeout"
