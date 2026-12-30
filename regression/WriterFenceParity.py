"""Run the original CLI and verify the observed fence replies in Lean."""

import os
import subprocess
import sys


if __name__ == "__main__":
    subprocess.run(
        [
            sys.executable, "-m", "pytest", "-q",
            "tests/control_plane/test_legacy_coordination_writer_fence.py",
            "-k", "original_authority or remediation_renders_identically",
        ],
        env={**os.environ, "LOOPX_TEST_NATIVE_LEAN": "1"},
        check=True,
    )
