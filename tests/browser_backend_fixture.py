"""Select one browser backend profile without inheriting a competing interpreter."""

import os
from pathlib import Path
import subprocess
import venv


def create_bare_python(tmp_path: Path) -> Path:
    target = tmp_path / "python environment"
    # On macOS a copied uv executable may fail to find its adjacent libpython.
    venv.EnvBuilder(with_pip=False, symlinks=os.name != "nt").create(target)
    python = target / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    probe = subprocess.run(
        [str(python), "-I", "-c", "import importlib.util; assert importlib.util.find_spec('loopx') is None"],
        check=True, capture_output=True, text=True,
    )
    assert probe.stdout == ""
    return python


def browser_environment(python: Path, tmp_path: Path, *, installed: bool = False) -> dict[str, str]:
    env = dict(os.environ)
    for key in ("PYTHONPATH", "PYTHONHOME", "LOOPX_TEST_PYTHON", "LOOPX_PYTHON_BIN", "LOOPX_PYTHON", "VIRTUAL_ENV"):
        env.pop(key, None)
    env["LOOPX_PYTHON_BIN" if installed else "LOOPX_TEST_PYTHON"] = str(python)
    env.update(TMPDIR=str(tmp_path), TEMP=str(tmp_path), TMP=str(tmp_path))
    return env
