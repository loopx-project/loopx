"""Read-only lifecycle context for hosts whose native tools bypass LoopX Turn."""

from __future__ import annotations

import argparse
import json

from ..agent_registry import load_goal_from_registry, registered_agent_ids_for_goal
from ..capabilities.multi_subagent.native_child_receipts import load_native_child_activity
from ..control_plane.agent_context import project_goal_agent_context
from ..control_plane.coordination.local_authority import LocalCoordinationAuthorityUnavailable
from ..control_plane.effect_runtime import EffectRuntimeRemoteError
from ..control_plane.goals.first_party_host_admission import (
    capture_first_party_host_goal_ref,
)
from ..control_plane.goals.source_session_registry_state import exact_goal_ref
from ..control_plane.projects.registry_codec import ProjectRegistryError
from ..orchestration import compact_orchestration_policy


def _require_non_blank_text(raw: object, *, flag: str) -> str:
    text = str(raw or "").strip()
    if not text:
        raise ValueError(f"{flag} must not be blank")
    return text


def _require_optional_non_blank_text(raw: object, *, flag: str) -> str | None:
    if raw is None:
        return None
    return _require_non_blank_text(raw, flag=flag)


def _parse_capability_candidates(raw_items: list[str]) -> list[dict[str, object]]:
    candidates: list[dict[str, object]] = []
    for item in raw_items:
        try:
            parsed = json.loads(item)
        except json.JSONDecodeError as exc:
            raise ValueError("capability candidate must be JSON") from exc
        if not isinstance(parsed, dict):
            raise ValueError("capability candidate must be a JSON object")
        candidates.append(parsed)
    return candidates


def register_agent_context(subparsers, add_format):
    parser = subparsers.add_parser(
        "agent-context", help="Read enabled capability guidance for the coordinator."
    )
    add_format(parser)
    parser.add_argument("--goal-id", required=True)
    parser.add_argument("--agent-id", required=True)
    parser.add_argument(
        "--phase",
        required=True,
        choices=("before_plan", "before_delegate", "after_delegate_result"),
    )
    parser.add_argument(
        "--native-child-operation",
        choices=("spawn", "followup"),
        help="Typed native child operation observed by the current host.",
    )
    parser.add_argument(
        "--native-child-outcome",
        choices=("succeeded", "agent_thread_limit_reached"),
        help="Typed native child outcome; raw host errors are never accepted.",
    )
    parser.add_argument(
        "--native-child-count",
        type=int,
        help="Optional non-negative native child count observed by the host.",
    )
    parser.add_argument(
        "--turn-instance-id",
        help="Read durable native child activity for this exact admitted Turn.",
    )
    parser.add_argument("--goal-instance-id", help=argparse.SUPPRESS)
    parser.add_argument("--capability-gap-ref", help="Stable public-safe Goal gap reference; does not grant discovery or execution authority.")
    parser.add_argument("--capability-candidate-json", action="append", default=[], help="Bounded original-owner candidate facts (maximum 8); advice only.")
    parser.add_argument("--capability-planning-trigger", choices=["before_plan", "replan"])


def handle_agent_context(args, registry_path, runtime_root, print_payload, output_format):
    def _error(message: str) -> int:
        print_payload(
            {"ok": False, "error": message},
            output_format(args),
            render_agent_context,
        )
        return 1

    try:
        goal_id = _require_non_blank_text(getattr(args, "goal_id", None), flag="--goal-id")
        agent_id = _require_non_blank_text(getattr(args, "agent_id", None), flag="--agent-id")
        goal_instance_id = _require_optional_non_blank_text(
            getattr(args, "goal_instance_id", None),
            flag="--goal-instance-id",
        )
        turn_instance_id = _require_optional_non_blank_text(
            getattr(args, "turn_instance_id", None),
            flag="--turn-instance-id",
        )
        capability_gap_ref = _require_optional_non_blank_text(
            getattr(args, "capability_gap_ref", None),
            flag="--capability-gap-ref",
        )
        goal_ref = (
            exact_goal_ref(goal_id, goal_instance_id)
            if goal_instance_id is not None
            else capture_first_party_host_goal_ref(
                registry_path=registry_path,
                goal_id=goal_id,
            )
        )
        goal = load_goal_from_registry(registry_path, goal_id)
    except (
        OSError,
        ValueError,
        TypeError,
        RuntimeError,
        ProjectRegistryError,
        EffectRuntimeRemoteError,
        LocalCoordinationAuthorityUnavailable,
    ) as exc:
        return _error(str(exc))

    if goal is None or agent_id not in registered_agent_ids_for_goal(goal):
        return _error("coordinator is not registered for this Goal")
    operation = args.native_child_operation
    outcome = args.native_child_outcome
    child_count = args.native_child_count
    if bool(operation) != bool(outcome):
        return _error(
            "--native-child-operation and --native-child-outcome "
            "must be provided together"
        )
    if operation and args.phase != "after_delegate_result":
        return _error("native child outcomes require --phase after_delegate_result")
    if child_count is not None and (child_count < 0 or not operation):
        return _error(
            "--native-child-count must be non-negative and accompany "
            "a native child operation/outcome"
        )
    if turn_instance_id is not None and args.phase != "after_delegate_result":
        return _error("Turn child receipts require --phase after_delegate_result")
    observations = {}
    if capability_gap_ref is not None or args.capability_candidate_json or args.capability_planning_trigger:
        if args.phase != "before_plan":
            return _error("capability improvement observations require --phase before_plan")
        try:
            candidates = _parse_capability_candidates(list(args.capability_candidate_json or []))
        except ValueError as exc:
            return _error(str(exc))
        observations["capability_improvement"] = {
            "gap_ref": capability_gap_ref,
            "trigger": args.capability_planning_trigger or "before_plan",
            "candidates": candidates,
        }
    if operation:
        native_capacity = {
            "schema_version": "native_subagent_capacity_observation_v0",
            "operation": operation,
            "outcome": outcome,
        }
        if child_count is not None:
            native_capacity["child_count"] = child_count
        observations["native_host_capacity"] = native_capacity
    native_activity = None
    try:
        if turn_instance_id is not None:
            orchestration = compact_orchestration_policy(goal.get("spawn_policy"))
            if (orchestration.get("mode") != "multi_subagent"
                    or orchestration.get("spawn_allowed") is not True
                    or int(orchestration.get("max_children") or 0) < 1):
                return _error("Turn child receipts require enabled multi_subagent policy")
            native_activity = load_native_child_activity(
                runtime_root, goal_id=goal_id, agent_id=agent_id,
                turn_instance_id=turn_instance_id,
                configured_limit=int(orchestration["max_children"]),
                registry_path=registry_path,
                goal_ref=goal_ref,
            )
            observations["native_child_activity"] = native_activity
        context = project_goal_agent_context(
            phase=args.phase,
            scope={"goal_id": goal_id, "agent_id": agent_id, "todo_id": None},
            goal=goal,
            registry_path=registry_path,
            runtime_root=runtime_root,
            observations=observations,
        )
    except (
        OSError,
        ValueError,
        TypeError,
        RuntimeError,
        ProjectRegistryError,
        EffectRuntimeRemoteError,
        LocalCoordinationAuthorityUnavailable,
    ) as exc:
        return _error(str(exc))
    if operation and context is None:
        return _error("native child outcomes require enabled multi_subagent policy")
    payload = {
        "ok": True,
        "agent_context": context,
        "source": "registry.spawn_policy+local_delegation",
        "read_only": True,
        "host_receipts_observed": False,
        "host_receipts_scope": "native_tool_input",
    }
    if context and any(item.get("capability_id") == "goal_capability_organization"
                       for item in context.get("contributions") or []):
        payload["source"] += "+goal_improvement_intent"
    if operation:
        payload.update(
            {
                "host_capacity_observed": True,
                "host_capacity_scope": "native_tool_input",
            }
        )
    if native_activity is not None:
        payload["native_child_activity"] = native_activity
        payload["host_receipts_observed"] = native_activity["host_attested"]
        payload["host_receipts_scope"] = "turn_bound_native_child_receipts"
    print_payload(payload, output_format(args), render_agent_context)
    return 0


def render_agent_context(payload):
    if not payload["ok"]:
        return str(payload["error"])
    context = payload.get("agent_context")
    if not context:
        return "No enabled capability contributes coordinator context at this phase."
    lines = [
        f"Coordinator context: {context['phase']} (projected guidance; not delivery or adoption)"
    ]
    for contribution in context["contributions"]:
        lines.append(f"{contribution['capability_id']} / {contribution['revision']}")
        lines.extend(f"- {text}" for text in contribution["guidance"])
        for key, value in contribution["facts"].items():
            lines.append(f"- {key}: {value}")
    if context["failures"]:
        lines.append("Some context providers failed; inspect JSON diagnostics.")
    return "\n".join(lines)
