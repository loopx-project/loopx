from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    ("module_name", "register_fn", "forbidden"),
    [
        (
            "loopx.cli_commands.history",
            "register_history_command",
            [
                "loopx.history",
                "loopx.control_plane.runtime.trajectory_hygiene",
                "loopx.presentation.renderers.trajectory_hygiene_markdown",
            ],
        ),
        (
            "loopx.cli_commands.capability",
            "register_capability_commands",
            [
                "loopx.capabilities.catalog",
                "loopx.extensions.capability_admission",
                "loopx.extensions.runtime",
                "loopx.history",
            ],
        ),
    ],
)
def test_history_and_capability_cli_registration_defers_runtime_imports(
    module_name: str,
    register_fn: str,
    forbidden: list[str],
) -> None:
    call = (
        "fn(sub)"
        if register_fn == "register_history_command"
        else "fn(sub, lambda _p: None)"
    )
    script = (
        "import argparse, importlib, json, sys\n"
        f"mod = importlib.import_module({module_name!r})\n"
        f"fn = getattr(mod, {register_fn!r})\n"
        "parser = argparse.ArgumentParser()\n"
        "sub = parser.add_subparsers(dest='command')\n"
        f"{call}\n"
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


def test_history_and_capability_lazy_reexport_parity() -> None:
    from loopx import history as history_core
    from loopx.capabilities import catalog
    from loopx.cli_commands import capability as cap_cli, history as hist_cli

    assert hist_cli.load_registry is history_core.load_registry
    assert hist_cli.collect_history is history_core.collect_history
    assert cap_cli.build_capability_catalog_packet is catalog.build_capability_catalog_packet
    with pytest.raises(AttributeError):
        getattr(hist_cli, "__nonexistent_symbol__")
    with pytest.raises(AttributeError):
        getattr(cap_cli, "__nonexistent_symbol__")
