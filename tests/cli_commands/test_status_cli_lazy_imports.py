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


def test_lazy_export_preserves_explicit_none_binding_without_restoring_checker(monkeypatch) -> None:
    import pytest
    from loopx import contract
    from loopx.cli_commands import status as status_cli

    def _boom(*_args, **_kwargs):
        raise AssertionError("underlying check_contract must not be called")

    monkeypatch.setattr(contract, "check_contract", _boom)
    # 1. Explicit None binding must stay None (never replaced with underlying checker).
    monkeypatch.setattr(status_cli, "check_contract", None, raising=False)
    assert status_cli._lazy_export("check_contract") is None
    assert status_cli.check_contract is None

    # 2. Explicit callable replacement is returned directly.
    calls: list[str] = []
    replacement = lambda *a, **kw: calls.append("called") or {"ok": True}
    monkeypatch.setattr(status_cli, "check_contract", replacement, raising=False)
    assert status_cli._lazy_export("check_contract") is replacement
    assert status_cli.check_contract() == {"ok": True}
    assert calls == ["called"]

    # 3. Unbound name resolves lazily from target module.
    monkeypatch.delattr(status_cli, "check_contract", raising=False)
    assert status_cli._lazy_export("check_contract") is _boom
    with pytest.raises(AssertionError, match="must not be called"):
        status_cli.check_contract()
