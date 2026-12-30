"""Run the validated public VerifyTree plan with the current CI interpreter."""

import json
import os
from pathlib import Path
import shlex
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def run(plan: list[dict]) -> None:
    if not plan:
        raise RuntimeError("Empty VerifyTree kernel plan")
    for step in plan:
        tool, *args = step["argv"]
        command = [sys.executable if tool == "python" else tool, *args]
        print("+", step.get("bindingClass", "test"), shlex.join(command), flush=True)
        subprocess.run(command, cwd=ROOT, env={**os.environ, **step.get("env", {})}, check=True)


if __name__ == "__main__":
    run(json.loads(subprocess.check_output(
        ["node", "loopx/control_plane/verify_tree/drift_guard.ts", "--kernel-plan"],
        cwd=ROOT,
    )))
