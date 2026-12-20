"""The two package version sources must select a real release check."""

from __future__ import annotations

import pytest

from loopx.canary.planner import build_catalog_canary_plan
from loopx.canary.premerge import build_premerge_validation_gate


VERSION_CHECK = "python3 examples/release/release-version-contract-smoke.py"


@pytest.mark.parametrize("path", ["pyproject.toml", "loopx/__init__.py"])
def test_package_version_source_selects_version_check(path: str) -> None:
    gate = build_premerge_validation_gate(changed_files=[path], execute=False)
    checks = gate["catalog_run"]["selected_checks"]
    assert [check["command"] for check in checks].count(VERSION_CHECK) == 1
    assert gate["validation_summary"]["selected_check_count"] > 0


def test_version_check_shares_the_quick_budget_with_release_qualification() -> None:
    gate = build_premerge_validation_gate(
        changed_files=["pyproject.toml", "loopx/__init__.py", "scripts/qualify_release_commit.py"],
        tier="quick",
        execute=False,
    )
    commands = [check["command"] for check in gate["catalog_run"]["selected_checks"]]
    assert len(commands) <= 3
    assert commands.count(VERSION_CHECK) == 1
    assert "python3 examples/release/exact-release-commit-qualification-smoke.py" in commands


def test_package_version_selection_is_scoped_to_repository_paths() -> None:
    plan = build_catalog_canary_plan(
        changed_files=["packages/demo/pyproject.toml", "other/loopx/__init__.py", "pyproject.toml.bak"],
        surfaces=["pyproject.toml"],
    )
    assert VERSION_CHECK not in plan["commands"]

    explicit = build_catalog_canary_plan(changed_files=["pyproject.toml"], profiles=["install-update"])
    assert VERSION_CHECK not in explicit["commands"]
