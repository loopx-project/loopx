"""Regression tests for handoff-mode registered-goal and goal-id validation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from loopx.cli import main as cli_main
from loopx.control_plane.coordination.runtime_shadow import (
    build_todo_runtime_shadow_projection,
)
from loopx.control_plane.todos.handoff_mode import (
    HandoffModeError,
    set_goal_handoff_mode,
    show_goal_handoff_mode,
)
from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_authority,
)


def _run_cli(
    capsys: pytest.CaptureFixture[str],
    registry: Path,
    *argv: str,
) -> tuple[int, str]:
    code = cli_main(["--registry", str(registry), *argv])
    captured = capsys.readouterr()
    return code, captured.out


def _setup_mixed_registry(tmp_path: Path, *, provider: str) -> tuple[Path, Path, Path]:
    repo = tmp_path / "repo"
    repo.mkdir()
    runtime = tmp_path / "runtime"

    promoted_state = repo / "PROMOTED_STATE.md"
    promoted_state.write_text(
        "---\nstatus: active\nupdated_at: 2026-08-01T00:00:00Z\n---\n\n## Agent Todo\n",
        encoding="utf-8",
    )
    unmigrated_state = repo / "UNMIGRATED_STATE.md"
    unmigrated_state.write_text(
        "---\nstatus: active\nupdated_at: 2026-08-01T00:00:00Z\n---\n\n## Agent Todo\n",
        encoding="utf-8",
    )

    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "common_runtime_root": str(runtime),
                "goals": [
                    {
                        "id": "goal-promoted",
                        "domain": "engineering",
                        "status": "active",
                        "repo": str(repo),
                        "state_file": promoted_state.name,
                        "adapter": {"kind": "generic_project_goal_v0", "status": "connected"},
                    },
                    {
                        "id": "goal-unmigrated",
                        "domain": "engineering",
                        "status": "active",
                        "repo": str(repo),
                        "state_file": unmigrated_state.name,
                        "adapter": {"kind": "generic_project_goal_v0", "status": "connected"},
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    projection = build_todo_runtime_shadow_projection(
        goal_id="goal-promoted",
        handoff_mode="soft_claim",
        todos=[],
    )
    initialize_canonical_authority(
        runtime,
        "goal-promoted",
        projection,
        state_path=promoted_state,
        provider=provider,
    )
    return registry, runtime, promoted_state


@pytest.mark.parametrize("bad_goal_id", ["", "   ", ".", "..", "a/b", "a\\b"])
def test_invalid_goal_id_rejected_before_provider_or_registry_lookup(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    bad_goal_id: str,
) -> None:
    missing_registry = tmp_path / "nonexistent-registry.json"

    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("provider should not be called for invalid goal_id")

    monkeypatch.setattr(
        "loopx.control_plane.todos.provider_handoff_mode.read_canonical_handoff_mode",
        _boom,
    )
    monkeypatch.setattr(
        "loopx.control_plane.todos.provider_handoff_mode.set_canonical_handoff_mode",
        _boom,
    )

    with pytest.raises(HandoffModeError) as show_err:
        show_goal_handoff_mode(registry_path=missing_registry, goal_id=bad_goal_id)
    assert show_err.value.code == "invalid_goal_id"

    with pytest.raises(HandoffModeError) as set_err:
        set_goal_handoff_mode(
            registry_path=missing_registry,
            goal_id=bad_goal_id,
            mode="soft_claim",
            dry_run=True,
        )
    assert set_err.value.code == "invalid_goal_id"

    code, out = _run_cli(
        capsys,
        missing_registry,
        "--format",
        "json",
        "handoff-mode",
        "show",
        "--goal-id",
        bad_goal_id,
    )
    payload = json.loads(out)
    assert code == 1
    assert payload["ok"] is False
    assert payload["error_code"] == "invalid_goal_id"
    assert "recovery" not in payload


def test_unregistered_goal_rejected_without_invoking_canonical_provider(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps({"common_runtime_root": str(tmp_path / "runtime"), "goals": []}),
        encoding="utf-8",
    )

    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("canonical provider must not be called for unregistered goal")

    monkeypatch.setattr(
        "loopx.control_plane.todos.provider_handoff_mode.read_canonical_handoff_mode",
        _boom,
    )
    monkeypatch.setattr(
        "loopx.control_plane.todos.provider_handoff_mode.set_canonical_handoff_mode",
        _boom,
    )

    for argv in (
        ["--format", "json", "handoff-mode", "show", "--goal-id", "missing-goal"],
        ["--format", "json", "handoff-mode", "set", "--goal-id", "missing-goal", "--mode", "soft_claim", "--dry-run"],
        ["--format", "json", "handoff-mode", "set", "--goal-id", "missing-goal", "--mode", "hard_lease"],
    ):
        code, out = _run_cli(capsys, registry, *argv)
        payload = json.loads(out)
        assert code == 1, payload
        assert payload["ok"] is False
        assert payload["goal_id"] == "missing-goal"
        assert payload["error_code"] == "goal_not_found"
        assert "goal id not found in registry: missing-goal" in payload["error"]
        assert "recovery" not in payload

    code, md_out = _run_cli(
        capsys,
        registry,
        "--format",
        "markdown",
        "handoff-mode",
        "show",
        "--goal-id",
        "missing-goal",
    )
    assert code == 1
    assert "- ok: `False`" in md_out
    assert "- error_code: `goal_not_found`" in md_out
    assert "canonical_authority_required" not in md_out


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_cli_handoff_mode_real_storage_missing_unmigrated_and_promoted_goals(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    provider: str,
) -> None:
    registry, _runtime, promoted_state = _setup_mixed_registry(tmp_path, provider=provider)

    # 1. Missing goal returns goal_not_found, not canonical_authority_required.
    for extra in (
        ["handoff-mode", "show", "--goal-id", "typo-goal"],
        ["handoff-mode", "set", "--goal-id", "typo-goal", "--mode", "hard_lease", "--dry-run"],
    ):
        code, out = _run_cli(capsys, registry, "--format", "json", *extra)
        payload = json.loads(out)
        assert code == 1, payload
        assert payload["ok"] is False
        assert payload["error_code"] == "goal_not_found"
        assert "migrate_goal_authority" not in json.dumps(payload)

    # 2. Registered unmigrated goal still reports canonical_authority_required + recovery.
    for extra in (
        ["handoff-mode", "show", "--goal-id", "goal-unmigrated"],
        ["handoff-mode", "set", "--goal-id", "goal-unmigrated", "--mode", "hard_lease", "--dry-run"],
    ):
        code, out = _run_cli(capsys, registry, "--format", "json", *extra)
        payload = json.loads(out)
        assert code == 1, payload
        assert payload["ok"] is False
        assert payload["error_code"] == "canonical_authority_required"
        assert payload["recovery"] == {"action": "migrate_goal_authority", "backup_required": True}

    # 3. Registered promoted goal succeeds (even with whitespace padding or deleted display file).
    code, out = _run_cli(capsys, registry, "--format", "json", "handoff-mode", "show", "--goal-id", " goal-promoted ")
    shown = json.loads(out)
    assert code == 0 and shown["ok"] is True, shown
    assert shown["goal_id"] == "goal-promoted"
    assert shown["handoff_mode"] == "soft_claim"

    promoted_state.unlink()
    code, out = _run_cli(
        capsys,
        registry,
        "--format",
        "json",
        "handoff-mode",
        "set",
        "--goal-id",
        "goal-promoted",
        "--mode",
        "hard_lease",
        "--operation-id",
        f"op-{provider}",
    )
    updated = json.loads(out)
    assert code == 0 and updated["ok"] is True and updated["changed"] is True, updated

    code, out = _run_cli(capsys, registry, "--format", "json", "handoff-mode", "show", "--goal-id", "goal-promoted")
    after = json.loads(out)
    assert code == 0 and after["handoff_mode"] == "hard_lease", after
