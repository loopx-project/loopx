"""Bind a Quota choice from the same Codex agent before preparing delivery."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
import json
from pathlib import Path
import time
from typing import Any

from ..control_plane.goals.first_party_host_admission import FirstPartyHostGoalAdmission
from ..command_invocation import managed_todo_read
from ..control_plane.turn_driver import codex_cli
from ..control_plane.turn_driver.lane_fence import agent_lane_lock
from ..turn_identity import mint_turn_instance_id, normalize_turn_instance_id
from .turn_cadence import choice_start_id, managed_cadence_start
from .turn_decision import FreshTurnDecisionOwner, TurnChoiceRequired


@dataclass
class AgentChoice:
    """The selection phase has no delivery key, task lease or settlement identity."""

    start_id: str
    answer: codex_cli.CodexAgentChoice | None = None
    invoked: bool = False
    reserved: bool = False
    session_stored: bool = False
    usage: dict[str, Any] = field(default_factory=dict)

    def project(self, payload: dict[str, Any]) -> None:
        payload["agent_selection"] = {
            "host_invoked": self.invoked, "todo_id": self.answer.todo_id if self.answer else None,
            **({"usage": self.usage} if self.usage else {}),
        }
        if self.invoked:
            payload.setdefault("effects", {})["host_invoked"] = True
        if self.reserved or self.session_stored:
            payload.setdefault("effects", {})["state_written"] = True


class _SelectionIntervalWait(ValueError):
    code = "interval_wait"

    def __init__(self, admission: Mapping[str, Any]):
        self.payload = {"status": self.code, "admission": dict(admission)}
        super().__init__("The current owner interval has not elapsed")


def resolve_fresh_turn(
    args: argparse.Namespace, *, read_owner: Callable[[], FreshTurnDecisionOwner],
    registry_path: Path, runtime_root: Path, goal_ref: Mapping[str, Any] | None,
) -> tuple[FreshTurnDecisionOwner, dict[str, Any]]:
    """Every entry reads the same Quota guard. Only an executing host may answer it."""
    owner = read_owner()
    try:
        resolved = owner.resolve()
        if (args.host == "codex-cli" and args.session_scope == "agent"
                and owner.receipt_bound_todo_id and owner.turn_instance_id):
            args._bound_selection = (owner.turn_instance_id, owner.receipt_bound_todo_id)
        return owner, resolved
    except TurnChoiceRequired as required:
        decision = required.decision
        if (args.turn_command != "run-once" or not args.execute or args.host != "codex-cli"
                or not args.agent_id or args.session_scope != "agent" or args.codex_controller_worker_preview
                or getattr(args, "codex_write_dir", None) is not None
                or args.codex_operation_tools or args.resume_turn_key or args.resume_goal_id
                or args.resume_agent_id or args.resume_todo_id or args.codex_mcp_server_json
                or decision.get("should_run") is not True or decision.get("ok") is not True
                or decision.get("normal_delivery_allowed") is not True or not required.payload.get("action_portfolio")):
            raise
    from ..control_plane.turn_driver.command_validation import build_loopx_turn_command_validator
    from .turn_host_request import prepare_turn_host_arguments

    project, _, validator = prepare_turn_host_arguments(
        args, native_host_runner=None, native_session_binding_resolver=None,
        native_task_validator=None, validator_builder=build_loopx_turn_command_validator,
    )
    if not validator:
        raise TurnChoiceRequired(decision, args.turn_instance_id)
    args.turn_instance_id = normalize_turn_instance_id(args.turn_instance_id) or mint_turn_instance_id(prefix="turn")
    choice = args._agent_choice = AgentChoice(choice_start_id(args.turn_instance_id))
    with agent_lane_lock(runtime_root=runtime_root, goal_id=args.goal_id, agent_id=args.agent_id) as (_, held):
        if held is None:
            raise ValueError("Turn lane already in flight during selection")
        cadence = managed_cadence_start(
            runtime_root=runtime_root, goal_id=args.goal_id, agent_id=args.agent_id,
            automation_id=args.automation_id, manual_reason=args.manual_interval_bypass_reason,
            request_id=choice.start_id,
        )

        def reserve() -> None:
            start = cadence.admit({"attempt": 1})
            if start["admitted"] is not True:
                raise _SelectionIntervalWait(start)
            choice.reserved = start["reserved"] is True

        def dispatched() -> None:
            choice.invoked = True

        started = time.monotonic()
        try:
            admission = _selection_admission(args, decision, registry_path, goal_ref, read_owner)
            choice.answer = codex_cli.choose_codex_cli_todo(
                project=project, runtime_root=runtime_root, admission=admission,
                lineage={"goal_id": args.goal_id, "agent_id": args.agent_id},
                codex_bin=args.codex_bin, model=args.codex_model, reasoning_effort=args.codex_reasoning_effort,
                sandbox=args.codex_sandbox, fresh=args.iteration_context == "fresh", timeout_seconds=args.timeout_seconds,
                input_text=_choice_prompt(args, decision, registry_path, runtime_root, goal_ref),
                on_usage=choice.usage.update, admit_start=reserve, on_dispatch=dispatched,
            )
            if args.timeout_seconds is not None:
                args.timeout_seconds -= time.monotonic() - started
                if args.timeout_seconds <= 0:
                    raise TimeoutError("Turn deadline expired during agent selection")
            # The agent proposes an ID. Only a new Quota read can authorize it.
            args.todo_id = choice.answer.todo_id
            owner = read_owner()
            selected = owner.resolve()
            if (selected.get("selected_todo") or {}).get("todo_id") != args.todo_id:
                raise ValueError("The agent's choice no longer matches the current Turn")
            # Retain a new agent thread before the claim can commit without
            # an acknowledgement. Never replace a prior or explicit fresh session.
            if args.iteration_context == "resume" and choice.answer.previous_binding is None:
                choice.answer = choice.answer.retain_initial_session(
                    runtime_root, lineage={"goal_id": args.goal_id, "agent_id": args.agent_id, "todo_id": args.todo_id},
                    admission=admission, goal_ref=goal_ref,
                )
                choice.session_stored = True
            return owner, selected
        except Exception:
            if choice.invoked:
                cadence.confirm()
            raise


def _selection_admission(
    args: argparse.Namespace, decision: Mapping[str, Any], registry_path: Path,
    goal_ref: Mapping[str, Any] | None, read_owner: Callable[[], FreshTurnDecisionOwner],
) -> FirstPartyHostGoalAdmission:
    def current(registry: Path) -> Mapping[str, Any]:
        if registry != registry_path:
            raise ValueError("Choice requires the original registry")
        try:
            read_owner().resolve()
        except TurnChoiceRequired as now:
            if (now.decision.get("action_portfolio") == decision.get("action_portfolio")
                    and now.decision.get("normal_delivery_allowed") is True):
                return {"current": now.decision, "planned_effective_action": decision["effective_action"]}
        raise ValueError("Quota changed before the agent could choose")

    return FirstPartyHostGoalAdmission.for_plan(
        registry_path=registry_path, goal_id=args.goal_id, planned_goal_ref=goal_ref, agent_id=args.agent_id,
    ).with_launch_decision(current)


def _choice_prompt(
    args: argparse.Namespace, decision: Mapping[str, Any], registry_path: Path, runtime_root: Path,
    goal_ref: Mapping[str, Any] | None,
) -> str:
    facts = {key: decision[key] for key in (
        "goal_id", "planning_horizon", "action_portfolio", "latest_run_recommended_action", "active_state_next_action",
    ) if decision.get(key) is not None}
    facts.update(agent_id=args.agent_id, turn_instance_id=args.turn_instance_id)
    queue = managed_todo_read({
        "agent_identity": {"agent_id": args.agent_id}, "goal_id": args.goal_id,
        "registry": str(registry_path), "runtime_root": str(runtime_root),
    }, goal_ref)
    if queue:
        facts["candidate_discovery_command"] = queue
    return (
        "Choose work for this LoopX Turn. Read the Goal, current evidence and your previous plan. "
        "Choose any eligible Todo for this agent. The ordering and selected labels are non-binding suggestions. "
        "Use candidate_discovery_command if the suggestions miss better work. "
        "This is read-only selection. Do not execute work, claim a Todo, change state or spend quota. "
        "Return just the chosen todo_id. LoopX will recheck it before work in this session.\n"
        + json.dumps(facts, ensure_ascii=False, separators=(",", ":"))
    )
