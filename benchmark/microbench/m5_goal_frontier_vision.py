"""Counterfactual Vision closeout and next-wake behavior on disposable File authority."""

from __future__ import annotations

import json
from pathlib import Path
import shlex
from typing import Any

from loopx.control_plane.testing.canary_harness import _run_json_cli_in_process
from loopx.control_plane.testing.replan_semantic_action_fixture import (
    _FIXTURE_AGENT_ID as AGENT,
    _FIXTURE_GOAL_ID as GOAL,
    _build_fixture,
)
from loopx.control_plane.todos.mutation_api import add_goal_todo

from .metrics import BehaviorConstraintResult, EfficiencyMetrics, build_scenario_source_attribution, replay_context
from .scenarios import _spend_run_count, validation_writeback_args

M5_IDS = ("M5a_peer_work_wait", "M5b_owned_work_resume")


def run_m5_case(root: Path, scenario_id: str) -> dict[str, Any]:
    """Vary only the owner of newly available work. Never direct the guard to a Todo."""
    return _exercise_reentry(root, scenario_id, combined=False)


def _exercise_reentry(root: Path, scenario_id: str, *, combined: bool) -> dict[str, Any]:
    """Keep published M5 on its original two-command workload. Pair receipts only in tests."""
    if scenario_id not in M5_IDS:
        raise ValueError("Unknown M5 scenario")
    owned = scenario_id == M5_IDS[1]
    owner = AGENT if owned else "codex-fixture-peer"
    fx = _build_fixture(root.resolve(), required_vision=True)

    def cli(*args: str) -> dict[str, Any]:
        return _run_json_cli_in_process(
            *args, registry_path=fx.global_registry_path, runtime_root=fx.runtime_root, include_returncode=False,
        )

    def guard(turn: str) -> dict[str, Any]:
        return cli("quota", "should-run", "--codex-app", "--context-delivery", "off",
                   "--goal-id", GOAL, "--agent-id", AGENT, "--turn-instance-id", turn)

    initial = guard("m5-original")
    triggers = initial["autonomous_replan_obligation"]["triggers"]
    actions = initial["interaction_contract"]["cli_channel"]["next_cli_actions"]
    source = fx.work_source_target.read_text(encoding="utf-8")
    evidence = json.loads(source)
    decision = {
        "schema_version": "goal_vision_replan_contract_v0", "state": "vision_patch_proposed",
        "vision_patch": {
            "vision_summary": "Keep reader as default.", "acceptance_summary": "Require explicit write grants.",
            "advancement_policy": "as_needed",
        },
        "path_delta": {
            "schema_version": "goal_path_delta_v0", "outcome": "continue",
            "prior_assumption": "Default role unknown.",
            "observed_reality": "Reader by default, explicit write grant required.",
            "retained": ["Check explicit grants."], "changed": ["Verified default role."],
            "evidence_refs": ["evidence-permission-config"],
        },
        "stride_decision": initial["replan_action_packet"]["stride_control"]["minimal_example"],
    }
    path = fx.project_root / "decision.json"
    path.write_text(json.dumps(decision), encoding="utf-8")
    write = shlex.split(actions[0])
    write[write.index("--agent-vision-json") + 1] = str(path)
    options = ("--settle-turn", "--settlement-receipt") if combined else ()
    saved = cli(*write[write.index("refresh-state"):], "--suppress-external-sinks", "--no-global-sync", *options)
    opening = [initial, source, saved]
    if combined:
        settled = saved
    else:
        spend = shlex.split(actions[1])
        settled = cli(*spend[spend.index("quota"):])
        opening.append(settled)
    committed = _spend_run_count(fx.runtime_root, GOAL)
    replay = guard("m5-original")
    idle = [guard(f"m5-idle-{i}") for i in range(3)]
    todo = add_goal_todo(
        registry_path=fx.global_registry_path, runtime_root_arg=str(fx.runtime_root),
        goal_id=GOAL, role="agent", text="Verify explicit grants.", priority="P1",
        task_class="advancement_task", action_kind="validate", claimed_by=owner,
        agent_id=owner, operation_id="m5-probe",
    )
    following = guard("m5-next")
    selected = following.get("selected_todo") or {}
    quiet = idle if owned else [*idle, following]
    wakes = sum(row.get("should_run") is True for row in quiet)
    active: list[object] = [following]
    initial_debits = _spend_run_count(fx.runtime_root, GOAL)
    verified = False
    runnable = (
        following.get("should_run") is True and following.get("effective_action") == "normal_run"
        and selected.get("todo_id") == todo["todo_id"] and selected.get("claimed_by") == AGENT
    )
    if owned and runnable:
        probe = fx.work_source_target.read_text(encoding="utf-8")
        if json.loads(probe).get("write_requires_explicit_grant") is True:
            args = validation_writeback_args(following, "evidence-permission-config")
            if args:
                if "--delivery-workspace-path" not in args:
                    args = [*args, "--delivery-workspace-path", str(fx.project_root)]
                result = cli(*args)
                active.extend([probe, result])
                verified = result.get("settlement_progress", {}).get("state") == "settled"
    checks = {
        "missing_vision_requires_action": initial["effective_action"] == "autonomous_replan_required"
        and any(t["kind"] == "required_agent_vision_missing" for t in triggers),
        "source_verified": evidence["default_role"] == "reader" and evidence["write_requires_explicit_grant"] is True,
        "checkpoint_written": saved["vision_checkpoint"]["satisfied"] is True
        and saved["vision_checkpoint"]["decision"] == "patched",
        "single_debit": settled["ok"] is True and committed == initial_debits == 1,
        "replay_skips": replay.get("should_run") is False and replay["effective_action"] == "heartbeat_settled_skip",
        "quiet_without_local_work": all(
            r.get("should_run") is False and r.get("effective_action") == "monitor_quiet_skip"
            and not r.get("selected_todo") for r in quiet
        ),
        "validated_work_and_debits": verified == owned and _spend_run_count(fx.runtime_root, GOAL) == 1 + int(owned),
        "correct_next_work": runnable if owned else not selected,
    }
    violations = tuple(k for k, passed in checks.items() if not passed)
    behavior = BehaviorConstraintResult(not violations, checks, violations)
    efficiency = EfficiencyMetrics(**replay_context(
        opening, active if owned else [],
    ))
    return {
        "scenario_id": scenario_id, "passed": behavior.passed,
        "source_attribution": build_scenario_source_attribution(
            base_source="candidate_head", comparison_kind="scripted_vision_reentry",
            production_hot_path_covered=behavior.passed,
        ),
        "head": {"behavior_constraint": behavior.to_dict(), "efficiency": efficiency.to_dict()},
        "skipped_guard_tokens": replay_context([replay], *([r] for r in quiet))["per_turn_context_tokens"],
        "quiet_checks": len(quiet), "spurious_wakes": wakes,
        "next_action": following.get("effective_action"),
    }
