from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from loopx import state_refresh
from loopx.control_plane.goals.active_state_metadata import parse_state_frontmatter
from loopx.control_plane.runtime.stale_latest_run import (
    stale_latest_run_projection_warning,
)
from loopx.control_plane.runtime.time import parse_timestamp

AGENT_LANE_SCOPE = "agent_lane"


def _write_active_state(
    path: Path,
    *,
    updated_at: str | None = "2026-12-14T01:21:00-08:00",
    body: str = "- Keep monitoring open PRs.\n",
) -> str:
    frontmatter_lines = ["---", "status: active"]
    if updated_at is not None:
        frontmatter_lines.append(f"updated_at: {updated_at}")
    frontmatter_lines.append("---")
    text = "\n".join(frontmatter_lines) + f"\n\n# Active Goal State\n\n## Next Action\n\n{body}"
    path.write_text(text, encoding="utf-8")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _check_warning(
    state_path: Path,
    current_run: dict[str, object],
    *,
    latest_runs: list[dict[str, object]] | None = None,
) -> dict[str, object] | None:
    goal: dict[str, object] = {
        "registry_member": True,
        "state_file": str(state_path),
    }
    if latest_runs is not None:
        goal["latest_runs"] = latest_runs
    return stale_latest_run_projection_warning(
        goal,
        current_run,
        agent_lane_progress_scope=AGENT_LANE_SCOPE,
        resolve_goal_local_path=lambda raw, _goal: Path(str(raw)) if raw else None,
        parse_state_frontmatter=parse_state_frontmatter,
        parse_timestamp=parse_timestamp,
    )


@pytest.mark.parametrize(
    ("run_digest_mode", "run_state_updated_at", "generated_at"),
    [
        ("exact", "2026-12-14T01:21:00-08:00", "2026-12-14T01:20:58-08:00"),
        ("upper", "2026-12-14T01:21:00-08:00", "2026-12-14T09:20:58Z"),
        ("exact", None, "2026-12-14T01:20:58-08:00"),
        ("absent", "2026-12-14T01:21:00-08:00", "2026-12-14T01:20:58-08:00"),
    ],
)
def test_exact_snapshot_not_flagged_stale_when_frontmatter_leads_generated_at(
    tmp_path: Path,
    run_digest_mode: str,
    run_state_updated_at: str | None,
    generated_at: str,
) -> None:
    state_path = tmp_path / "ACTIVE_GOAL_STATE.md"
    digest = _write_active_state(state_path, updated_at="2026-12-14T01:21:00-08:00")
    run_state: dict[str, object] = {}
    if run_digest_mode == "exact":
        run_state["sha256_16"] = digest
    elif run_digest_mode == "upper":
        run_state["sha256_16"] = digest.upper()
    if run_state_updated_at is not None:
        run_state["frontmatter"] = {"updated_at": run_state_updated_at}

    warning = _check_warning(
        state_path,
        {
            "generated_at": generated_at,
            "classification": "state_refreshed",
            "state": run_state,
        },
    )
    assert warning is None


def test_legacy_run_without_snapshot_still_flags_newer_frontmatter(tmp_path: Path) -> None:
    state_path = tmp_path / "ACTIVE_GOAL_STATE.md"
    _write_active_state(state_path, updated_at="2026-12-14T01:21:00-08:00")

    warning = _check_warning(
        state_path,
        {
            "generated_at": "2026-12-14T01:20:58-08:00",
            "classification": "legacy_run",
        },
    )
    assert warning is not None
    assert warning["reason"] == "active_state_updated_after_latest_run"
    assert warning["requires_refresh_state"] is True


def test_genuine_post_run_update_preserves_all_three_staleness_reasons(tmp_path: Path) -> None:
    state_path = tmp_path / "ACTIVE_GOAL_STATE.md"
    _write_active_state(
        state_path,
        updated_at="2026-12-14T01:25:00-08:00",
        body="- Updated next step.\n",
    )

    warning = _check_warning(
        state_path,
        {
            "generated_at": "2026-12-14T01:20:58-08:00",
            "classification": "state_refreshed",
            "state": {
                "sha256_16": "0" * 16,
                "frontmatter": {"updated_at": "2026-12-14T01:21:00-08:00"},
            },
        },
    )
    assert warning is not None
    assert warning["reason"] == (
        "active_state_updated_after_latest_run,"
        "active_state_updated_after_latest_run_snapshot,"
        "active_state_digest_differs_from_latest_run_snapshot"
    )


def test_body_only_edit_with_same_rounded_updated_at_reports_digest_mismatch(tmp_path: Path) -> None:
    state_path = tmp_path / "ACTIVE_GOAL_STATE.md"
    old_digest = _write_active_state(
        state_path,
        updated_at="2026-12-14T01:21:00-08:00",
        body="- First draft.\n",
    )
    _write_active_state(
        state_path,
        updated_at="2026-12-14T01:21:00-08:00",
        body="- Edited body without bumping updated_at.\n",
    )

    warning = _check_warning(
        state_path,
        {
            "generated_at": "2026-12-14T01:20:58-08:00",
            "classification": "state_refreshed",
            "state": {
                "sha256_16": old_digest,
                "frontmatter": {"updated_at": "2026-12-14T01:21:00-08:00"},
            },
        },
    )
    assert warning is not None
    assert warning["reason"] == "active_state_digest_differs_from_latest_run_snapshot"


def test_inconsistent_run_with_matching_digest_but_older_snapshot_timestamp_fails_closed(
    tmp_path: Path,
) -> None:
    state_path = tmp_path / "ACTIVE_GOAL_STATE.md"
    digest = _write_active_state(state_path, updated_at="2026-12-14T01:25:00-08:00")

    warning = _check_warning(
        state_path,
        {
            "generated_at": "2026-12-14T01:20:00-08:00",
            "classification": "state_refreshed",
            "state": {
                "sha256_16": digest,
                "frontmatter": {"updated_at": "2026-12-14T01:20:00-08:00"},
            },
        },
    )
    assert warning is not None
    assert warning["reason"] == "active_state_updated_after_latest_run_snapshot"


@pytest.mark.parametrize(
    "bad_digest",
    ["   ", "sha-old", "abc123", "z" * 16, 12345, ["a" * 16]],
)
def test_malformed_snapshot_digest_fails_closed(
    tmp_path: Path,
    bad_digest: object,
) -> None:
    state_path = tmp_path / "ACTIVE_GOAL_STATE.md"
    _write_active_state(state_path, updated_at="2026-12-14T01:21:00-08:00")

    warning = _check_warning(
        state_path,
        {
            "generated_at": "2026-12-14T01:20:58-08:00",
            "classification": "state_refreshed",
            "state": {
                "sha256_16": bad_digest,
                "frontmatter": {"updated_at": "2026-12-14T01:21:00-08:00"},
            },
        },
    )
    assert warning is not None
    assert "active_state_digest_differs_from_latest_run_snapshot" in str(warning["reason"])


def test_agent_lane_reconciliation_rejects_mismatched_or_malformed_digest(
    tmp_path: Path,
) -> None:
    state_path = tmp_path / "ACTIVE_GOAL_STATE.md"
    current_digest = _write_active_state(
        state_path,
        updated_at="2026-12-14T01:25:00-08:00",
        body="- Latest lane edit.\n",
    )
    stale_current_run: dict[str, object] = {
        "generated_at": "2026-12-14T01:20:00-08:00",
        "classification": "state_refreshed",
        "state": {
            "sha256_16": "0" * 16,
            "frontmatter": {"updated_at": "2026-12-14T01:20:00-08:00"},
        },
    }

    # A stale/malformed agent-lane digest must not suppress the warning even if
    # its frontmatter timestamp matches active_updated_at.
    for bad_lane_digest in ("1" * 16, "not-hex"):
        warning = _check_warning(
            state_path,
            stale_current_run,
            latest_runs=[
                {
                    "progress_scope": AGENT_LANE_SCOPE,
                    "generated_at": "2026-12-14T01:24:58-08:00",
                    "state": {
                        "sha256_16": bad_lane_digest,
                        "frontmatter": {"updated_at": "2026-12-14T01:25:00-08:00"},
                    },
                }
            ],
        )
        assert warning is not None

    # Exact matching agent-lane digest reconciles the warning even when
    # frontmatter updated_at leads wall-clock generated_at.
    reconciled = _check_warning(
        state_path,
        stale_current_run,
        latest_runs=[
            {
                "progress_scope": AGENT_LANE_SCOPE,
                "generated_at": "2026-12-14T01:24:58-08:00",
                "state": {
                    "sha256_16": current_digest,
                    "frontmatter": {"updated_at": "2026-12-14T01:25:00-08:00"},
                },
            }
        ],
    )
    assert reconciled is None


def test_cli_sqlite_refresh_state_with_rounded_frontmatter_timestamp_stays_fresh(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "repo"
    project.mkdir()
    runtime = tmp_path / "runtime"
    registry_path = project / ".loopx/registry.json"
    boot_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--format",
            "json",
            "--runtime-root",
            str(runtime),
            "bootstrap",
            "--project",
            str(project),
            "--goal-id",
            "goal-rounded",
            "--objective",
            "Keep latest-run freshness accurate.",
            "--adapter-kind",
            "generic_project_goal_v0",
            "--adapter-status",
            "connected",
            "--no-global-sync",
        ],
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )
    assert boot_proc.returncode == 0, boot_proc.stdout + boot_proc.stderr
    state_path = project / ".loopx/goals/goal-rounded/ACTIVE_GOAL_STATE.md"

    add_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--format",
            "json",
            "--registry",
            str(registry_path),
            "todo",
            "add",
            "--goal-id",
            "goal-rounded",
            "--role",
            "agent",
            "--text",
            "Verify rounded timestamp freshness",
            "--operation-id",
            "rounded-ts-add-1",
        ],
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )
    assert add_proc.returncode == 0, add_proc.stdout + add_proc.stderr

    # Force updated_at 2 seconds ahead of refresh-state wall-clock generated_at,
    # matching a minute-rounded frontmatter timestamp saved just before refresh.
    current_text = state_path.read_text(encoding="utf-8")
    updated_lines = [
        "updated_at: 2026-12-14T01:21:00-08:00" if line.startswith("updated_at:") else line
        for line in current_text.splitlines()
    ]
    state_path.write_text("\n".join(updated_lines) + "\n", encoding="utf-8")

    monkeypatch.setattr(state_refresh, "now_local", lambda: "2026-12-14T01:20:58-08:00")
    refresh_payload = state_refresh.refresh_state_run(
        registry_path=registry_path,
        runtime_root_override=str(runtime),
        goal_id="goal-rounded",
        project=project,
        state_file=None,
        classification="rounded_timestamp_verified",
        recommended_action="[P1] Verify rounded timestamp freshness",
        dry_run=False,
        sync_global=False,
    )
    assert refresh_payload["ok"] is True, refresh_payload

    status_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--format",
            "json",
            "--registry",
            str(registry_path),
            "status",
            "--goal-id",
            "goal-rounded",
        ],
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )
    assert status_proc.returncode == 0, status_proc.stdout + status_proc.stderr
    status_payload = json.loads(status_proc.stdout)
    item = next(
        row for row in status_payload["attention_queue"]["items"] if row["goal_id"] == "goal-rounded"
    )
    assert item.get("stale_latest_run_warning") is None, item

    risks_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--format",
            "json",
            "--registry",
            str(registry_path),
            "global-risks",
        ],
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )
    assert risks_proc.returncode == 0, risks_proc.stdout + risks_proc.stderr
    risks_payload = json.loads(risks_proc.stdout)
    assert risks_payload["groups"]["stale_runs"] == [], risks_payload

    # Editing ACTIVE_GOAL_STATE.md after refresh without bumping updated_at must
    # still surface stale_latest_run_warning for a runtime_error latest run.
    error_refresh = state_refresh.refresh_state_run(
        registry_path=registry_path,
        runtime_root_override=str(runtime),
        goal_id="goal-rounded",
        project=project,
        state_file=None,
        classification="runtime_error",
        recommended_action="Investigate failure",
        dry_run=False,
        sync_global=False,
    )
    assert error_refresh["ok"] is True, error_refresh
    state_path.write_text(
        state_path.read_text(encoding="utf-8") + "\n- Post-refresh body edit.\n",
        encoding="utf-8",
    )
    stale_status_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--format",
            "json",
            "--registry",
            str(registry_path),
            "status",
            "--goal-id",
            "goal-rounded",
        ],
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )
    assert stale_status_proc.returncode == 0, stale_status_proc.stdout + stale_status_proc.stderr
    stale_status_payload = json.loads(stale_status_proc.stdout)
    stale_item = next(
        row
        for row in stale_status_payload["attention_queue"]["items"]
        if row["goal_id"] == "goal-rounded"
    )
    assert stale_item["stale_latest_run_warning"]["reason"] == (
        "active_state_digest_differs_from_latest_run_snapshot"
    ), stale_item
