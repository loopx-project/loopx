from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from loopx import cli as loopx_cli
from loopx.cli_commands import status as status_cli_module
from loopx.control_plane.coordination.local_authority import (
    LocalCoordinationAuthorityUnavailable,
)
from loopx.control_plane.coordination.runtime_shadow import (
    build_todo_runtime_shadow_projection,
)
from loopx.control_plane.todos.quota_selection import StaleCanonicalQuotaSourceError
from loopx.presentation.renderers.status_markdown import render_status_markdown
from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_authority,
    managed_module_sqlite_runtime,
)


@pytest.fixture(autouse=True, scope="module")
def _module_sqlite_runtime(tmp_path_factory: pytest.TempPathFactory):
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="status-error-diagnostics-"):
        yield


def _write_unmigrated_goal_fixture(tmp_path: Path, *, goal_id: str) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    state_rel = f".loopx/goals/{goal_id}/ACTIVE_GOAL_STATE.md"
    state_file = repo / state_rel
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(
        f"---\nstatus: active\nowner_mode: goal\nobjective: \"Verify {goal_id}\"\n---\n\n"
        "# Active Goal State\n\n## Agent Todo\n\n- [ ] [P1] Check status failure diagnostics\n",
        encoding="utf-8",
    )
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir(parents=True, exist_ok=True)
    registry_path = repo / ".loopx" / "registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "common_runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": goal_id,
                        "display_name": f"Goal {goal_id}",
                        "domain": "engineering",
                        "status": "active",
                        "repo": str(repo),
                        "state_file": state_rel,
                    }
                ],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return registry_path, runtime_root


def _run_loopx_cli(
    *argv: str,
    cwd: Path,
    env_overrides: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.pop("LOOPX_RUNTIME_ROOT", None)
    env.pop("LOOPX_REGISTRY", None)
    if env_overrides:
        env.update(env_overrides)
    return subprocess.run(
        [sys.executable, "-m", "loopx.cli", *argv],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_status_cli_unmigrated_goal_preserves_goal_runtime_root_and_markdown_diagnostics(
    tmp_path: Path,
) -> None:
    goal_id = "unmigrated-status-goal"
    registry_path, runtime_root = _write_unmigrated_goal_fixture(tmp_path, goal_id=goal_id)

    json_proc = _run_loopx_cli(
        "--registry",
        str(registry_path),
        "--format",
        "json",
        "status",
        "--goal-id",
        goal_id,
        cwd=tmp_path,
    )
    assert json_proc.returncode == 1, json_proc.stderr or json_proc.stdout
    assert json_proc.stderr == ""
    payload = json.loads(json_proc.stdout)
    assert payload["ok"] is False
    assert payload["goal_filter"] == goal_id
    assert payload["runtime_root"] == str(runtime_root)
    assert payload["error_code"] == "canonical_authority_required"
    assert payload["authority_read"]["recovery"]["action"] == "migrate_goal_authority"
    assert payload["authority_read"]["recovery"]["backup_required"] is True

    queue = payload["attention_queue"]
    assert queue["available"] is False
    assert queue["item_count"] == 1
    assert queue["needs_user_or_controller"] == 1
    assert queue["needs_codex"] == 0
    item = queue["items"][0]
    assert item["goal_id"] == goal_id
    assert item["status"] == "status_collection_failed"
    assert item["waiting_on"] == "user_or_controller"
    assert item["error_code"] == "canonical_authority_required"

    md_proc = _run_loopx_cli(
        "--registry",
        str(registry_path),
        "--format",
        "markdown",
        "status",
        "--goal-id",
        goal_id,
        cwd=tmp_path,
    )
    assert md_proc.returncode == 1, md_proc.stderr or md_proc.stdout
    assert md_proc.stderr == ""
    md = md_proc.stdout
    assert "- ok: `False`" in md
    assert f"- runtime_root: `{runtime_root}`" in md
    assert f"- goal_filter: `{goal_id}`" in md
    assert "- error: Canonical authority is required; back up and migrate this Goal before retrying" in md
    assert "- error_code: canonical_authority_required" in md
    assert "- recovery: action=`migrate_goal_authority` backup_required=True" in md
    assert f"- `{goal_id}`: status=status_collection_failed phase=None waiting_on=user_or_controller" in md
    assert "  - error_code: canonical_authority_required" in md
    assert "loopx-status" not in md
    assert "project_asset_source: legacy/raw fallback" not in md


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_status_cli_promoted_provider_unavailable_fails_closed_for_both_backends(
    tmp_path: Path,
    provider: str,
) -> None:
    goal_id = f"promoted-{provider}-status-goal"
    registry_path, runtime_root = _write_unmigrated_goal_fixture(tmp_path, goal_id=goal_id)
    state_file = registry_path.parent / "goals" / goal_id / "ACTIVE_GOAL_STATE.md"
    projection = build_todo_runtime_shadow_projection(
        goal_id=goal_id,
        handoff_mode="hard_lease",
        todos=[],
    )
    initialize_canonical_authority(
        runtime_root,
        goal_id,
        projection,
        state_path=state_file,
        provider=provider,
    )

    authority_dir = runtime_root / "authority"
    quarantine_dir = runtime_root / "authority-quarantine"
    authority_dir.rename(quarantine_dir)
    try:
        json_proc = _run_loopx_cli(
            "--registry",
            str(registry_path),
            "--format",
            "json",
            "status",
            "--goal-id",
            goal_id,
            cwd=tmp_path,
        )
        md_proc = _run_loopx_cli(
            "--registry",
            str(registry_path),
            "--format",
            "markdown",
            "status",
            "--goal-id",
            goal_id,
            cwd=tmp_path,
        )
    finally:
        quarantine_dir.rename(authority_dir)

    assert json_proc.returncode == 1, json_proc.stderr or json_proc.stdout
    payload = json.loads(json_proc.stdout)
    assert payload["ok"] is False
    assert payload["goal_filter"] == goal_id
    assert payload["runtime_root"] == str(runtime_root)
    assert payload["error_code"]
    assert payload["attention_queue"]["needs_user_or_controller"] == 1
    assert payload["attention_queue"]["needs_codex"] == 0
    item = payload["attention_queue"]["items"][0]
    assert item["goal_id"] == goal_id
    assert item["status"] == "status_collection_failed"
    assert item["waiting_on"] == "user_or_controller"
    assert item["error_code"] == payload["error_code"]

    assert md_proc.returncode == 1
    assert f"- error_code: {payload['error_code']}" in md_proc.stdout
    assert f"- `{goal_id}`: status=status_collection_failed" in md_proc.stdout
    assert "project_asset_source: legacy/raw fallback" not in md_proc.stdout


def test_status_cli_error_fallback_handles_unscoped_authority_stale_source_and_generic_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    goal_id = "unscoped-authority-goal"
    registry_path, runtime_root = _write_unmigrated_goal_fixture(tmp_path, goal_id=goal_id)

    def raise_unscoped_authority(**_kwargs: object) -> dict[str, object]:
        raise LocalCoordinationAuthorityUnavailable(
            "Canonical authority is required",
            code="canonical_authority_required",
            payload={
                "goal_id": goal_id,
                "recovery": {"action": "migrate_goal_authority", "backup_required": True},
            },
        )

    monkeypatch.setattr(status_cli_module, "collect_status", raise_unscoped_authority)
    rc = loopx_cli.main(["--registry", str(registry_path), "--format", "json", "status"])
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert "goal_filter" not in payload
    assert payload["runtime_root"] == str(runtime_root)
    assert payload["attention_queue"]["needs_user_or_controller"] == 1
    assert payload["attention_queue"]["needs_codex"] == 0
    assert payload["attention_queue"]["items"][0]["goal_id"] == goal_id
    assert payload["attention_queue"]["items"][0]["waiting_on"] == "user_or_controller"

    def raise_stale_source(**_kwargs: object) -> dict[str, object]:
        raise StaleCanonicalQuotaSourceError("quota canonical source changed")

    monkeypatch.setattr(status_cli_module, "collect_status", raise_stale_source)
    rc = loopx_cli.main(
        ["--registry", str(registry_path), "--format", "json", "status", "--goal-id", f" {goal_id} "]
    )
    assert rc == 1
    stale_payload = json.loads(capsys.readouterr().out)
    assert stale_payload["goal_filter"] == goal_id
    assert stale_payload["error_code"] == "quota_canonical_source_changed"
    assert stale_payload["attention_queue"]["needs_user_or_controller"] == 0
    assert stale_payload["attention_queue"]["needs_codex"] == 1
    assert stale_payload["attention_queue"]["items"][0]["goal_id"] == goal_id
    assert stale_payload["attention_queue"]["items"][0]["waiting_on"] == "codex"
    assert stale_payload["attention_queue"]["items"][0]["error_code"] == "quota_canonical_source_changed"

    def raise_runtime_root_error(**_kwargs: object) -> Path:
        raise RuntimeError("corrupted registry json")

    monkeypatch.setattr(
        status_cli_module,
        "resolve_status_projection_cache_runtime_root",
        raise_runtime_root_error,
    )
    rc = loopx_cli.main(["--registry", str(registry_path), "--format", "json", "status"])
    assert rc == 1
    generic_payload = json.loads(capsys.readouterr().out)
    assert "goal_filter" not in generic_payload
    assert generic_payload["runtime_root"] is None
    assert "error_code" not in generic_payload
    assert "error_code" not in generic_payload["attention_queue"]["items"][0]
    assert generic_payload["attention_queue"]["items"][0]["goal_id"] == "loopx-status"
    assert generic_payload["attention_queue"]["items"][0]["waiting_on"] == "codex"


def test_status_markdown_preserves_legacy_fallback_for_regular_items_and_omits_error_lines_when_healthy() -> None:
    healthy_md = render_status_markdown(
        {
            "ok": True,
            "registry": "/tmp/registry.json",
            "runtime_root": "/tmp/runtime",
            "goal_count": 1,
            "run_count": 0,
            "contract": {"ok": True, "summary": {"errors": 0, "warnings": 0, "checks": 1}},
            "global_registry": {"available": True, "ok": True, "summary": {"findings": 0, "high": 0, "action": 0, "info": 0}},
            "attention_queue": {
                "available": True,
                "item_count": 1,
                "needs_user_or_controller": 0,
                "needs_codex": 1,
                "watching_external_evidence": 0,
                "items": [
                    {
                        "goal_id": "legacy-item-goal",
                        "status": "active_state_agent_todo",
                        "waiting_on": "codex",
                        "severity": "action",
                        "recommended_action": "Continue active task",
                        "source": "active_state",
                    }
                ],
            },
            "run_history": {"goals": [], "goal_count": 0, "run_count": 0},
        }
    )
    assert "- error:" not in healthy_md
    assert "- error_code:" not in healthy_md
    assert "- recovery:" not in healthy_md
    assert "project_asset_source: legacy/raw fallback; owner/gate/stop are not project_asset-backed" in healthy_md
