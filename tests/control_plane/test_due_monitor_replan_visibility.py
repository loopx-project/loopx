"""Overdue and legacy next_due_at-only monitors stay visible across thin Turns and staged replans."""
from __future__ import annotations

import json
from pathlib import Path
import shlex
from types import SimpleNamespace

import pytest

from loopx.capabilities.native_chat.steward_turn_context import governance_replan_context
from loopx.control_plane.turn_driver.decision_capture import (
    prepare_turn_decision_capture,
    private_capture_supported,
)
from loopx.control_plane.turn_driver.executor import build_loopx_turn_host_request
from loopx.control_plane.turn_driver.host_candidate import extract_turn_authority
from tests.control_plane.test_quota_settlement_cli import _run_cli, _spend_run_count
from tests.control_plane.test_unified_thin_delta_turn_driver import _read_pinned_selection
from tests.test_loopx_turn_driver import _write_live_fixture


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_nine_overdue_monitors_and_due_only_legacy_rows_stay_visible_in_thin_and_replan_views(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
) -> None:
    if not private_capture_supported():
        pytest.skip("private capture reader unavailable")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.resolve()))

    extra_lines: list[str] = []
    for index in range(5):
        extra_lines.extend((
            f"- [ ] [P2] Watch external feed {index}.",
            f"  <!-- loopx:todo todo_id=todo_watch_{index} status=open claimed_by=codex-fixture "
            f"task_class=continuous_monitor action_kind=monitor target_key=watch-{index} "
            f"watch_only=true next_due_at=2001-01-01T00%3A0{index}%3A00Z priority=P2 -->",
        ))
    for index in range(4):
        cadence_attr = "cadence=30m " if index >= 2 else ""
        extra_lines.extend((
            f"- [ ] [P2] Poll due-only monitor {index}.",
            f"  <!-- loopx:todo todo_id=todo_due_{index} status=open claimed_by=codex-fixture "
            f"task_class=continuous_monitor action_kind=monitor target_key=due-{index} "
            f"{cadence_attr}next_due_at=2001-01-01T01%3A0{index}%3A00Z priority=P2 -->",
        ))
    extra_lines.extend((
        "- [ ] [P2] Monitor missing next_due_at.",
        "  <!-- loopx:todo todo_id=todo_gap_0 status=open claimed_by=codex-fixture "
        "task_class=continuous_monitor action_kind=monitor target_key=gap-0 priority=P2 -->",
        "- [ ] [P2] Peer watch overdue.",
        "  <!-- loopx:todo todo_id=todo_peer_watch status=open claimed_by=observer "
        "task_class=continuous_monitor action_kind=monitor target_key=peer-feed "
        "watch_only=true next_due_at=2001-01-01T00%3A00%3A00Z priority=P2 -->",
    ))

    project, runtime, registry = _write_live_fixture(
        tmp_path, provider=provider, extra_agent_todo_lines=tuple(extra_lines),
    )
    config = json.loads(registry.read_text(encoding="utf-8"))
    config["goals"][0]["coordination"]["registered_agents"].append("observer")
    registry.write_text(json.dumps(config), encoding="utf-8")

    goal_id = "loopx-turn-fixture"
    agent_id = "codex-fixture"
    scope = (
        "--goal-id", goal_id,
        "--agent-id", agent_id,
        "--available-capability", "network",
        "--available-capability", "external_evidence_poll",
    )

    # 1. Ordinary advancement Turn: thin model context and auxiliary poll keep full 9/5/1 counts.
    rc, plan = _run_cli(
        registry, runtime, "turn", "plan", *scope,
        "--turn-instance-id", "turn-advancement-plan",
        "--host", "generic-cli", "--execution-mode", "isolated-headless",
        "--include-transaction-detail",
    )
    assert rc == 0 and plan["route"]["would_invoke_host"], plan
    captured = prepare_turn_decision_capture(
        plan, journal_path=tmp_path / "advancement-journal.json",
        decision=plan["work_contract"], existing_journal=False,
    )
    model = extract_turn_authority(build_loopx_turn_host_request(captured))["_model_input"]
    thin_summary = model["task_context"]["agent_todo_summary"]
    assert thin_summary["offloaded"] is True
    assert thin_summary["monitor_due_count"] == 9
    assert thin_summary["watch_only_monitor_due_count"] == 5
    assert thin_summary["monitor_schedule_gap_count"] == 1
    assert thin_summary["stale_peer_watches"] == {
        "count": 1,
        "diagnostic_only": True,
        "pointer": "/agent_todo_summary/stale_peer_watches",
    }
    aux_agent = model["task_context"]["interaction_contract"]["agent_channel"]["auxiliary_monitor_poll"]
    assert aux_agent["monitor_due_count"] == 9
    reader = shlex.split(model["detail_ref"]["context_read"])
    full_summary = _read_pinned_selection(
        [*reader, "--select", "/agent_todo_summary"], "/agent_todo_summary", paginated=False,
    )
    assert full_summary["monitor_due_count"] == 9
    assert full_summary["watch_only_monitor_due_count"] == 5

    # Native heartbeat poll of one legacy next_due_at-only monitor consumes zero quota slots and replays idempotently.
    rc, guard = _run_cli(
        registry, runtime, "quota", "should-run", "--codex-app", *scope,
        "--turn-instance-id", "turn-native-advancement",
    )
    assert rc == 0, guard
    assert guard["work_lane_contract"]["auxiliary_monitor_poll"]["monitor_due_count"] == 9
    for replay in (False, True):
        rc, poll = _run_cli(
            registry, runtime, "quota", "monitor-poll", "--codex-app", *scope,
            "--turn-instance-id", "turn-native-advancement",
            "--todo-id", "todo_due_0", "--target-key", "due-0",
            "--use-current-task-lease", "--result-hash", "unchanged-due-0",
            "--next-due-at", "2099-01-01T00:00:00Z", "--execute",
        )
        assert rc == 0 and poll["replayed"] is replay and not poll["material_change"], poll
    assert _spend_run_count(runtime, goal_id=goal_id) == 0

    # Settle one advancement turn and trigger periodic_review_due (--execution-replan-after-turns 1).
    rc, configured = _run_cli(
        registry, runtime, "configure-goal", "--goal-id", goal_id,
        "--execution-replan-after-turns", "1", "--execute", cwd=project,
    )
    assert rc == 0, configured
    rc, refreshed = _run_cli(
        registry, runtime, "refresh-state", "--goal-id", goal_id,
        "--agent-id", agent_id, "--todo-id", "todo_fixture0001",
        "--turn-instance-id", "turn-native-advancement",
        "--classification", "validated_progress",
        "--delivery-batch-scale", "implementation",
        "--delivery-outcome", "outcome_progress",
        "--delivery-boundary", "in_flight_continuation",
        "--no-global-sync", "--suppress-external-sinks",
        "--settle-turn", "--settlement-receipt",
        cwd=project,
    )
    assert rc == 0, refreshed
    assert _spend_run_count(runtime, goal_id=goal_id) == 1

    # 2. Periodic replan Turn: remaining 8 due monitors (5 watch_only + 3 ordinary, including due-only todo_due_1)
    # and 1 schedule gap remain visible in thin model context, staged replan-view, and governance_replan_context.
    rc, replan_plan = _run_cli(
        registry, runtime, "turn", "plan", *scope,
        "--todo-id", "todo_fixture0001",
        "--turn-instance-id", "turn-periodic-replan",
        "--host", "generic-cli", "--execution-mode", "isolated-headless",
        "--include-transaction-detail",
    )
    assert rc == 0, replan_plan
    assert replan_plan["work_contract"].get("replan_action_packet") is not None
    replan_captured = prepare_turn_decision_capture(
        replan_plan, journal_path=tmp_path / "replan-journal.json",
        decision=replan_plan["work_contract"], existing_journal=False,
    )
    replan_authority = extract_turn_authority(build_loopx_turn_host_request(replan_captured))
    replan_model = replan_authority["_model_input"]
    replan_thin_summary = replan_model["task_context"]["agent_todo_summary"]
    assert replan_thin_summary["monitor_due_count"] == 8
    assert replan_thin_summary["watch_only_monitor_due_count"] == 5
    assert replan_thin_summary["monitor_schedule_gap_count"] == 1
    assert replan_thin_summary["stale_peer_watches"]["count"] == 1

    review_cmd = shlex.split(replan_model["detail_ref"]["replan_action_packet"]["review"])
    q_idx = review_cmd.index("quota")
    rc, review_stage = _run_cli(registry, runtime, *review_cmd[q_idx:])
    assert rc == 0 and review_stage["stage"] == "review", review_stage
    review_summary = review_stage["agent_todo_summary"]
    assert review_summary["monitor_due_count"] == 8
    assert review_summary["watch_only_monitor_due_count"] == 5
    assert review_summary["monitor_schedule_gap_count"] == 1
    assert review_summary["stale_peer_watches"]["count"] == 1
    assert review_summary["stale_peer_watches"]["diagnostic_only"] is True
    assert review_summary["stale_peer_watches"]["pointer"] == "/agent_todo_summary/stale_peer_watches"
    ordinary_sample, = review_summary["non_watch_only_monitor_due_items"]
    assert ordinary_sample["todo_id"] == "todo_due_1"
    assert ordinary_sample["next_due_at"] == "2001-01-01T01:01:00Z"
    assert "cadence" not in ordinary_sample

    host = SimpleNamespace(
        controller=SimpleNamespace(
            registry_path=registry,
            coordination_runtime_root=runtime,
        )
    )
    gov_context = governance_replan_context(
        host,
        {"goal_id": goal_id, "agent_id": agent_id, "schema_version": "loopx_managed_session_actor_v0"},
        replan_authority,
    )
    assert gov_context["review"]["agent_todo_summary"]["monitor_due_count"] == 8
    assert gov_context["review"]["agent_todo_summary"]["watch_only_monitor_due_count"] == 5
    due_only_row = next(row for row in gov_context["open_agent_todos"] if row["todo_id"] == "todo_due_1")
    assert due_only_row["next_due_at"] == "2001-01-01T01:01:00Z"
    assert "cadence" not in due_only_row
    watch_row = next(row for row in gov_context["open_agent_todos"] if row["todo_id"] == "todo_watch_0")
    assert watch_row["watch_only"] == "true"
    assert watch_row["next_due_at"] == "2001-01-01T00:00:00Z"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_mixed_restricted_ordinary_monitor_permutations_keep_exact_eligible_auxiliary_count(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
) -> None:
    if not private_capture_supported():
        pytest.skip("private capture reader unavailable")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.resolve()))

    def _run_case(case_dir: Path, restricted_indices: set[int]) -> tuple[dict[str, object], dict[str, object]]:
        extra_lines: list[str] = []
        for index in range(5):
            extra_lines.extend((
                f"- [ ] [P2] Watch external feed {index}.",
                f"  <!-- loopx:todo todo_id=todo_watch_{index} status=open claimed_by=codex-fixture "
                f"task_class=continuous_monitor action_kind=monitor target_key=watch-{index} "
                f"watch_only=true next_due_at=2001-01-01T00%3A0{index}%3A00Z priority=P2 -->",
            ))
        for index in range(4):
            action_kind = "private_monitor" if index in restricted_indices else "monitor"
            cadence_attr = "cadence=30m " if index >= 2 else ""
            extra_lines.extend((
                f"- [ ] [P2] Poll ordinary monitor {index}.",
                f"  <!-- loopx:todo todo_id=todo_due_{index} status=open claimed_by=codex-fixture "
                f"task_class=continuous_monitor action_kind={action_kind} target_key=due-{index} "
                f"{cadence_attr}next_due_at=2001-01-01T01%3A0{index}%3A00Z priority=P2 -->",
            ))
        _project, runtime, registry = _write_live_fixture(
            case_dir, provider=provider, extra_agent_todo_lines=tuple(extra_lines),
        )
        rc, plan = _run_cli(
            registry, runtime, "turn", "plan",
            "--goal-id", "loopx-turn-fixture",
            "--agent-id", "codex-fixture",
            "--available-capability", "network",
            "--available-capability", "external_evidence_poll",
            "--turn-instance-id", f"turn-mixed-{case_dir.name}",
            "--host", "generic-cli", "--execution-mode", "isolated-headless",
            "--include-transaction-detail",
        )
        assert rc == 0 and plan["route"]["would_invoke_host"], plan
        captured = prepare_turn_decision_capture(
            plan, journal_path=case_dir / "journal.json",
            decision=plan["work_contract"], existing_journal=False,
        )
        model = extract_turn_authority(build_loopx_turn_host_request(captured))["_model_input"]
        return (
            model["task_context"]["agent_todo_summary"],
            model["task_context"]["interaction_contract"]["agent_channel"]["auxiliary_monitor_poll"],
        )

    # Swapping the single restricted monitor between 1st and 2nd ordinary slot yields identical counts (9 total, 8 eligible).
    for label, restricted in (("first", {0}), ("second", {1})):
        thin_summary, aux = _run_case(tmp_path / f"perm-{label}", restricted)
        assert thin_summary["monitor_due_count"] == 9
        assert thin_summary["watch_only_monitor_due_count"] == 5
        assert aux["monitor_due_count"] == 8
        assert aux["selected_todo_id"] == "todo_watch_0"

    # Control: when all 4 ordinary monitors are restricted, auxiliary count drops strictly to the 5 watch-only rows.
    all_restricted_summary, all_restricted_aux = _run_case(tmp_path / "all-restricted", {0, 1, 2, 3})
    assert all_restricted_summary["monitor_due_count"] == 9
    assert all_restricted_summary["watch_only_monitor_due_count"] == 5
    assert all_restricted_aux["monitor_due_count"] == 5
    assert all_restricted_aux["selected_todo_id"] == "todo_watch_0"

    # Cross-bucket control: when the claimed lead ordinary monitor is restricted and only an unclaimed
    # lower-bucket ordinary monitor is unrestricted, auxiliary poll stays watch-only (count=5, not 6).
    cross_dir = tmp_path / "cross-bucket-restricted"
    cross_lines: list[str] = []
    for index in range(5):
        cross_lines.extend((
            f"- [ ] [P2] Watch external feed {index}.",
            f"  <!-- loopx:todo todo_id=todo_watch_{index} status=open claimed_by=codex-fixture "
            f"task_class=continuous_monitor action_kind=monitor target_key=watch-{index} "
            f"watch_only=true next_due_at=2001-01-01T00%3A0{index}%3A00Z priority=P2 -->",
        ))
    cross_lines.extend((
        "- [ ] [P0] Claimed restricted ordinary monitor.",
        "  <!-- loopx:todo todo_id=todo_priv_claimed status=open claimed_by=codex-fixture "
        "task_class=continuous_monitor action_kind=private_monitor target_key=priv-0 "
        "cadence=5m next_due_at=2001-01-01T01%3A00%3A00Z priority=P0 -->",
        "- [ ] [P1] Unclaimed eligible ordinary monitor.",
        "  <!-- loopx:todo todo_id=todo_ord_unclaimed status=open "
        "task_class=continuous_monitor action_kind=monitor target_key=ord-1 "
        "cadence=5m next_due_at=2001-01-01T01%3A05%3A00Z priority=P1 -->",
    ))
    _project, runtime, registry = _write_live_fixture(
        cross_dir, provider=provider, extra_agent_todo_lines=tuple(cross_lines),
    )
    rc, plan = _run_cli(
        registry, runtime, "turn", "plan",
        "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture",
        "--available-capability", "network",
        "--available-capability", "external_evidence_poll",
        "--turn-instance-id", f"turn-cross-bucket-{provider}",
        "--host", "generic-cli", "--execution-mode", "isolated-headless",
        "--include-transaction-detail",
    )
    assert rc == 0 and plan["route"]["would_invoke_host"], plan
    captured = prepare_turn_decision_capture(
        plan, journal_path=cross_dir / "journal.json",
        decision=plan["work_contract"], existing_journal=False,
    )
    model = extract_turn_authority(build_loopx_turn_host_request(captured))["_model_input"]
    cross_summary = model["task_context"]["agent_todo_summary"]
    cross_aux = model["task_context"]["interaction_contract"]["agent_channel"]["auxiliary_monitor_poll"]
    assert cross_summary["monitor_due_count"] == 7
    assert cross_summary["watch_only_monitor_due_count"] == 5
    assert cross_aux["monitor_due_count"] == 5
    assert cross_aux["selected_todo_id"] == "todo_watch_0"
