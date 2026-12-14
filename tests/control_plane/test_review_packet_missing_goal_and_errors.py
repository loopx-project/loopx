"""Regression tests for review-packet fail-closed missing-goal and typed error parity."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from loopx.cli import main as cli_main
from loopx.cli_commands.status_diagnostics import review_packet_handoff_only_payload
from loopx.control_plane.coordination.runtime_shadow import (
    build_todo_runtime_shadow_projection,
)
from loopx.control_plane.handoff.project_agent_context import (
    build_project_agent_handoff,
)
from loopx.control_plane.todos.quota_selection import StaleCanonicalQuotaSourceError
from loopx.review_packet import build_review_packet, render_review_packet_markdown
from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_authority,
)


def _missing_goal_placeholder(goal_id: str, **overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": goal_id,
        "activation_state": "active",
        "registry_goal_digest": None,
        "display_name": None,
        "domain": None,
        "status": "legacy-runtime",
        "repo": None,
        "state_file": None,
        "registry_member": False,
        "legacy_runtime_goal": True,
        "index_exists": False,
        "raw_index_records": 0,
        "unique_runs": 0,
        "latest_status_run": None,
        "latest_runs": [],
    }
    row.update(overrides)
    return row


def _status_with_goal(goal_row: dict[str, Any], *, items: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "registry": "./fixtures/registry.json",
        "runtime_root": "./fixtures/runtime",
        "attention_queue": {"items": items or []},
        "run_history": {"goals": [goal_row]},
    }


def _run_cli(
    capsys: pytest.CaptureFixture[str],
    registry: Path,
    *argv: str,
) -> tuple[int, str]:
    code = cli_main(["--registry", str(registry), *argv])
    captured = capsys.readouterr()
    return code, captured.out


def test_build_review_packet_and_handoff_reject_synthetic_missing_goal_placeholder() -> None:
    status = _status_with_goal(_missing_goal_placeholder("missing-goal"))

    packet = build_review_packet(status, goal_id="missing-goal")
    assert packet == {
        "ok": False,
        "goal_id": "missing-goal",
        "error": "goal not found in status payload: missing-goal",
    }

    handoff = build_project_agent_handoff(status, goal_id="missing-goal")
    assert handoff == {
        "ok": False,
        "goal_id": "missing-goal",
        "error": "goal not found in status payload: missing-goal",
    }


@pytest.mark.parametrize("raw_goal_id", ["", "   "])
def test_build_review_packet_and_handoff_reject_blank_goal_id(raw_goal_id: str) -> None:
    status = _status_with_goal(_missing_goal_placeholder("goal-alpha", registry_member=True, legacy_runtime_goal=False))

    packet = build_review_packet(status, goal_id=raw_goal_id)
    assert packet["ok"] is False
    assert packet["goal_id"] == ""
    assert "non-empty" in str(packet["error"])

    handoff = build_project_agent_handoff(status, goal_id=raw_goal_id)
    assert handoff["ok"] is False
    assert handoff["goal_id"] == ""
    assert "non-empty" in str(handoff["error"])


@pytest.mark.parametrize(
    "overrides",
    [
        {"registry_member": True, "legacy_runtime_goal": False, "status": "active"},
        {"index_exists": True},
        {"raw_index_records": 1},
        {"unique_runs": 1},
        {"unreadable_index_rows": 1},
        {"latest_status_run": {"generated_at": "2026-08-01T00:00:00Z", "classification": "ok"}},
        {"latest_runs": [{"generated_at": "2026-08-01T00:00:00Z", "classification": "ok"}]},
    ],
    ids=[
        "registered_zero_runs",
        "legacy_index_exists",
        "legacy_raw_records",
        "legacy_unique_runs",
        "legacy_unreadable_rows",
        "legacy_latest_status_run",
        "legacy_latest_runs",
    ],
)
def test_build_review_packet_preserves_registered_and_real_legacy_goals(
    overrides: dict[str, Any],
) -> None:
    status = _status_with_goal(_missing_goal_placeholder("legacy-goal", **overrides))

    packet = build_review_packet(status, goal_id="legacy-goal")
    assert packet["ok"] is True, packet
    assert packet["goal_id"] == "legacy-goal"

    handoff = build_project_agent_handoff(status, goal_id="legacy-goal")
    assert handoff["ok"] is True, handoff
    assert handoff["goal_id"] == "legacy-goal"


def test_build_review_packet_preserves_minimal_unit_fixture_and_attention_item() -> None:
    minimal_status = _status_with_goal({"id": "minimal-goal", "status": "legacy-runtime"})
    assert build_review_packet(minimal_status, goal_id="minimal-goal")["ok"] is True

    queued_status = _status_with_goal(
        _missing_goal_placeholder("queued-goal"),
        items=[
            {
                "goal_id": "queued-goal",
                "status": "normal_run",
                "waiting_on": "codex",
                "severity": "action",
                "recommended_action": "Continue active task.",
            }
        ],
    )
    packet = build_review_packet(queued_status, goal_id="queued-goal")
    assert packet["ok"] is True
    assert packet["status"] == "normal_run"
    assert packet["kind"] == "codex"


def test_handoff_only_error_payload_preserves_typed_diagnostics_and_markdown_renders_code() -> None:
    error_payload = {
        "ok": False,
        "goal_id": "unmigrated-goal",
        "error": "Canonical authority is required; back up and migrate this Goal before retrying",
        "error_code": "canonical_authority_required",
        "authority_read": {
            "status": "failed",
            "reason_code": "canonical_authority_required",
            "recovery": {"action": "migrate_goal_authority", "backup_required": True},
        },
    }
    projected = review_packet_handoff_only_payload(error_payload)
    assert projected["ok"] is False
    assert projected["handoff_only"] is True
    assert projected["error_code"] == "canonical_authority_required"
    assert projected["authority_read"] == error_payload["authority_read"]

    markdown = render_review_packet_markdown(projected)
    assert "- ok: `False`" in markdown
    assert "- goal_id: `unmigrated-goal`" in markdown
    assert "- error_code: `canonical_authority_required`" in markdown


def test_cli_blank_goal_id_fails_fast_without_collecting_status(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"common_runtime_root": str(tmp_path / "runtime"), "goals": []}), encoding="utf-8")

    def _boom(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise AssertionError("collect_status should not be invoked for blank --goal-id")

    monkeypatch.setattr("loopx.cli_commands.status_diagnostics.collect_status", _boom)

    code, out = _run_cli(capsys, registry, "--format", "json", "review-packet", "--goal-id", "   ")
    payload = json.loads(out)
    assert code == 1
    assert payload["ok"] is False
    assert payload["goal_id"] == ""
    assert "non-empty" in payload["error"]


def test_cli_handoff_only_preserves_stale_canonical_source_fields(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"common_runtime_root": str(tmp_path / "runtime"), "goals": []}), encoding="utf-8")

    def _stale(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise StaleCanonicalQuotaSourceError("canonical snapshot changed during read")

    monkeypatch.setattr("loopx.cli_commands.status_diagnostics.collect_status", _stale)

    code, out = _run_cli(
        capsys,
        registry,
        "--format",
        "json",
        "review-packet",
        "--goal-id",
        "goal-alpha",
        "--handoff-only",
    )
    payload = json.loads(out)
    assert code == 1
    assert payload["ok"] is False
    assert payload["handoff_only"] is True
    assert payload["code"] == "quota_canonical_source_changed"
    assert payload["error_code"] == "quota_canonical_source_changed"
    assert payload["retry_attempts"] == 2


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_cli_review_packet_real_storage_missing_unmigrated_and_promoted_goals(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    provider: str,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    runtime = tmp_path / "runtime"

    healthy_state = repo / "HEALTHY_STATE.md"
    healthy_state.write_text(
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
                        "id": "goal-healthy",
                        "domain": "engineering",
                        "status": "active",
                        "repo": str(repo),
                        "state_file": healthy_state.name,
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
        goal_id="goal-healthy",
        handoff_mode="soft_claim",
        todos=[],
    )
    initialize_canonical_authority(
        runtime,
        "goal-healthy",
        projection,
        state_path=healthy_state,
        provider=provider,
    )

    # 1. Healthy promoted goal succeeds (including with whitespace padded input).
    code, out = _run_cli(capsys, registry, "--format", "json", "review-packet", "--goal-id", " goal-healthy ")
    healthy_payload = json.loads(out)
    assert code == 0 and healthy_payload["ok"] is True, healthy_payload
    assert healthy_payload["goal_id"] == "goal-healthy"

    # 2. Missing goal fails closed in both full and --handoff-only JSON/Markdown modes.
    for extra_args in (
        ["--format", "json", "review-packet", "--goal-id", "does-not-exist"],
        ["--format", "json", "review-packet", "--goal-id", "does-not-exist", "--handoff-only"],
    ):
        code, out = _run_cli(capsys, registry, *extra_args)
        missing_payload = json.loads(out)
        assert code == 1, missing_payload
        assert missing_payload["ok"] is False, missing_payload
        assert missing_payload["goal_id"] == "does-not-exist"
        assert "goal not found in status payload: does-not-exist" in missing_payload["error"]
        assert "project_agent_handoff" not in missing_payload

    code, md_out = _run_cli(capsys, registry, "--format", "markdown", "review-packet", "--goal-id", "does-not-exist")
    assert code == 1
    assert "- ok: `False`" in md_out
    assert "goal not found in status payload: does-not-exist" in md_out
    assert "【LoopX Review Packet】" not in md_out

    # 3. Real legacy runtime goal with an existing run index still succeeds.
    legacy_runs = runtime / "goals" / "legacy-only-goal" / "runs"
    legacy_runs.mkdir(parents=True)
    (legacy_runs / "index.jsonl").write_text(
        json.dumps(
            {
                "generated_at": "2026-08-01T00:00:00Z",
                "goal_id": "legacy-only-goal",
                "classification": "legacy_run",
                "recommended_action": "inspect legacy history",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    code, out = _run_cli(capsys, registry, "--format", "json", "review-packet", "--goal-id", "legacy-only-goal")
    legacy_payload = json.loads(out)
    assert code == 0 and legacy_payload["ok"] is True, legacy_payload
    assert legacy_payload["goal_id"] == "legacy-only-goal"

    # 4. Unmigrated sibling goal preserves typed canonical_authority_required in --handoff-only JSON & Markdown.
    code, out = _run_cli(
        capsys,
        registry,
        "--format",
        "json",
        "review-packet",
        "--goal-id",
        "goal-unmigrated",
        "--handoff-only",
    )
    unmigrated_payload = json.loads(out)
    assert code == 1, unmigrated_payload
    assert unmigrated_payload["ok"] is False
    assert unmigrated_payload["handoff_only"] is True
    assert unmigrated_payload["error_code"] == "canonical_authority_required"
    assert unmigrated_payload["authority_read"]["recovery"] == {
        "action": "migrate_goal_authority",
        "backup_required": True,
    }

    code, md_out = _run_cli(
        capsys,
        registry,
        "--format",
        "markdown",
        "review-packet",
        "--goal-id",
        "goal-unmigrated",
        "--handoff-only",
    )
    assert code == 1
    assert "- ok: `False`" in md_out
    assert "- error_code: `canonical_authority_required`" in md_out
