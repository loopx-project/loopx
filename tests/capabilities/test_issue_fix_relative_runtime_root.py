"""Regression tests for relative `common_runtime_root` anchoring and `goal_id` validation in `issue_fix`."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

import pytest

from loopx.capabilities.issue_fix.metrics_supplement_cli import (
    build_issue_fix_metrics_supplement_from_args,
)
from loopx.capabilities.issue_fix.pr_gate_reconcile import (
    reconcile_acknowledged_issue_fix_pr_reviews,
)
from loopx.capabilities.issue_fix.pr_lifecycle_rollout import (
    append_pr_merge_rollout_event,
)
from loopx.capabilities.issue_fix.pr_review_ack import (
    PR_REVIEW_ACK_EVENT_KIND,
    _runtime_root as pr_review_ack_runtime_root,
)
from loopx.capabilities.issue_fix.pr_wait_reconcile import (
    _resolve_runtime_root as pr_wait_resolve_runtime_root,
    reconcile_pr_wait_dependencies,
)
from loopx.domain_packs.issue_fix import (
    default_issue_fix_domain_state_ledger_path,
    default_issue_fix_feasibility_ledger_path,
)
from loopx.rollout_event_log import (
    append_rollout_event,
    build_rollout_event,
    load_rollout_events,
    rollout_event_log_path,
)

GOAL_ID = "issue-fix-rel-runtime"
AGENT_ID = "codex-author"


def _make_relative_runtime_env(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    project = tmp_path / "workspace"
    loopx_dir = project / ".loopx"
    loopx_dir.mkdir(parents=True)
    state = project / "ACTIVE_GOAL_STATE.md"
    state.write_text("# Active Goal\n\n## Agent Todo\n", encoding="utf-8")
    registry = loopx_dir / "registry.json"
    anchored_runtime = (project / "runtime").resolve()
    registry.write_text(
        json.dumps(
            {
                "common_runtime_root": "runtime",
                "goals": [
                    {
                        "id": GOAL_ID,
                        "status": "active",
                        "repo": str(project),
                        "state_file": state.name,
                        "adapter": {"kind": "harness_self_improvement"},
                        "coordination": {
                            "agent_model": "peer_v1",
                            "registered_agents": [AGENT_ID],
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    off_root = tmp_path / "unrelated-cwd"
    off_root.mkdir()
    return project, registry, anchored_runtime, off_root


def test_pr_lifecycle_rollout_anchors_relative_runtime_root_from_off_root_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project, registry, anchored_runtime, off_root = _make_relative_runtime_env(tmp_path)
    monkeypatch.chdir(off_root)

    receipt = append_pr_merge_rollout_event(
        payload={
            "observation": {
                "repo": "example-org/example-repo",
                "number": 42,
                "state": "MERGED",
                "merged_at": "2026-12-14T10:00:00Z",
                "merge_commit_sha": "abcdef123456",
            }
        },
        goal_id=GOAL_ID,
        registry_path=registry,
        runtime_root_arg=None,
    )
    assert receipt["recorded"] is True
    assert receipt["appended"] is True
    events = load_rollout_events(rollout_event_log_path(anchored_runtime, GOAL_ID))
    assert len(events) == 1
    assert not (off_root / "runtime").exists()


def test_pr_review_ack_and_pr_gate_reconcile_anchor_relative_runtime_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, registry, anchored_runtime, off_root = _make_relative_runtime_env(tmp_path)
    event = build_rollout_event(
        goal_id=GOAL_ID,
        agent_id=AGENT_ID,
        event_kind=PR_REVIEW_ACK_EVENT_KIND,
        status="recorded",
        summary="ack binding",
        details={
            "binding_schema_version": "issue_fix_pr_review_ack_binding_v0",
            "provider": "github",
            "repo": "example-org/example-repo",
            "number": 42,
            "permalink": "https://github.com/example-org/example-repo/pull/42#pullrequestreview-1",
            "review_id": "1",
        },
        todo_id="todo_review_42",
    )
    append_rollout_event(
        rollout_event_log_path(anchored_runtime, GOAL_ID),
        event,
    )

    monkeypatch.chdir(off_root)
    assert (
        pr_review_ack_runtime_root(registry_path=registry, runtime_root_arg=None).resolve()
        == anchored_runtime
    )
    reconciled = reconcile_acknowledged_issue_fix_pr_reviews(
        registry_path=registry,
        runtime_root_arg=None,
        goal_id=GOAL_ID,
        agent_id=AGENT_ID,
        project=project,
        fetch_metadata=False,
        execute=False,
        todo_loader=lambda: [],
    )
    assert reconciled["ack_receipt_count"] == 1
    assert not (off_root / "runtime").exists()


def test_pr_wait_reconcile_anchors_relative_runtime_root_from_off_root_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project, registry, anchored_runtime, off_root = _make_relative_runtime_env(tmp_path)
    monkeypatch.chdir(off_root)

    assert pr_wait_resolve_runtime_root(registry, None).resolve() == anchored_runtime
    result = reconcile_pr_wait_dependencies(
        registry_path=registry,
        runtime_root_arg=None,
        goal_id=GOAL_ID,
        agent_id=AGENT_ID,
        shared_agent_todos_loader=lambda: [],
    )
    assert result["ok"] is True
    assert not (off_root / "runtime").exists()


def test_metrics_supplement_anchors_relative_runtime_root_and_validates_goal_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, registry, anchored_runtime, off_root = _make_relative_runtime_env(tmp_path)
    runs_dir = anchored_runtime / "goals" / GOAL_ID / "runs"
    runs_dir.mkdir(parents=True)
    (runs_dir / "index.jsonl").write_text(
        json.dumps(
            {
                "generated_at": "2026-12-14T10:00:00Z",
                "classification": "operator_gate_approved",
                "goal_id": GOAL_ID,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    append_rollout_event(
        rollout_event_log_path(anchored_runtime, GOAL_ID),
        build_rollout_event(
            goal_id=GOAL_ID,
            agent_id=AGENT_ID,
            event_kind="quota_should_run",
            status="normal_run",
            summary="eligible",
            details={"goal_id": GOAL_ID},
        ),
    )

    monkeypatch.chdir(off_root)
    args = argparse.Namespace(
        goal_id=f"  {GOAL_ID}  ",
        project=str(project),
        repo="example-org/example-repo",
        period_start="2026-12-13T00:00:00Z",
        period_end="2026-12-15T00:00:00Z",
        event_json=None,
        human_intervention_coverage_start="2026-12-13T00:00:00Z",
        capability_gap_coverage_start="2026-12-13T00:00:00Z",
        repository_memory_json=[],
    )
    supplement = build_issue_fix_metrics_supplement_from_args(
        args,
        registry_path=registry,
        runtime_root_arg=None,
        generated_at="2026-12-14T10:30:00Z",
        load_json_object=lambda raw: json.loads(raw),
        load_jsonl_rows=lambda _path: [],
    )
    assert supplement["ok"] is True
    assert supplement["source_summary"]["run_history_rows"] == 1
    assert supplement["source_summary"]["rollout_event_rows"] == 1
    assert not (off_root / "runtime").exists()

    # Real CLI subprocess from off-root CWD matches anchored runtime root.
    for ledger in (
        default_issue_fix_feasibility_ledger_path(project=project, goal_id=GOAL_ID),
        default_issue_fix_domain_state_ledger_path(project=project, goal_id=GOAL_ID),
    ):
        ledger.parent.mkdir(parents=True, exist_ok=True)
        ledger.write_text("", encoding="utf-8")
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--format",
            "json",
            "--registry",
            str(registry),
            "issue-fix",
            "metrics-supplement",
            "--goal-id",
            GOAL_ID,
            "--project",
            str(project),
            "--repo",
            "example-org/example-repo",
            "--period-start",
            "2026-12-13T00:00:00Z",
            "--period-end",
            "2026-12-15T00:00:00Z",
            "--human-intervention-coverage-start",
            "2026-12-13T00:00:00Z",
        ],
        cwd=str(off_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    cli_payload = json.loads(proc.stdout)
    assert cli_payload["ok"] is True
    assert cli_payload["source_summary"]["run_history_rows"] == 1
    assert cli_payload["source_summary"]["rollout_event_rows"] == 1
    assert not (off_root / "runtime").exists()


@pytest.mark.parametrize("bad_goal_id", ["", "   ", ".", "..", "../escape", "a/b", "/abs/path"])
def test_metrics_supplement_rejects_invalid_goal_id_path_segments(
    tmp_path: Path,
    bad_goal_id: str,
) -> None:
    project, registry, _anchored_runtime, _off_root = _make_relative_runtime_env(tmp_path)
    args = argparse.Namespace(
        goal_id=bad_goal_id,
        project=str(project),
        repo="example-org/example-repo",
        period_start="2026-12-13T00:00:00Z",
        period_end="2026-12-15T00:00:00Z",
        event_json=None,
        human_intervention_coverage_start=None,
        capability_gap_coverage_start=None,
        repository_memory_json=[],
    )
    with pytest.raises(ValueError, match="goal id"):
        build_issue_fix_metrics_supplement_from_args(
            args,
            registry_path=registry,
            runtime_root_arg=None,
            generated_at="2026-12-14T10:30:00Z",
            load_json_object=lambda raw: json.loads(raw),
            load_jsonl_rows=lambda _path: [],
        )
