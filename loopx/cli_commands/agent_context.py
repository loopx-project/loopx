"""Read-only lifecycle context for hosts whose native tools bypass LoopX Turn."""

import argparse
from importlib import import_module
import json
from typing import Any

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "load_goal_from_registry": ("..agent_registry", "load_goal_from_registry"),
    "registered_agent_ids_for_goal": ("..agent_registry", "registered_agent_ids_for_goal"),
    "project_goal_agent_context": (
        "..control_plane.agent_context",
        "project_goal_agent_context",
    ),
    "EffectRuntimeRejected": ("..control_plane.effect_runtime", "EffectRuntimeRejected"),
    "capture_first_party_host_goal_ref": (
        "..control_plane.goals.first_party_host_admission",
        "capture_first_party_host_goal_ref",
    ),
    "exact_goal_ref": (
        "..control_plane.goals.source_session_registry_state",
        "exact_goal_ref",
    ),
    "compact_orchestration_policy": ("..orchestration", "compact_orchestration_policy"),
}


def __getattr__(name: str) -> Any:
    spec = _LAZY_EXPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = spec
    value = getattr(import_module(module_name, __package__), attr_name)
    globals()[name] = value
    return value


def _lazy(name: str) -> Any:
    return globals()[name] if name in globals() else __getattr__(name)


def register_agent_context(subparsers, add_format):
    parser = subparsers.add_parser(
        "agent-context", help="Read enabled capability guidance for the coordinator."
    )
    add_format(parser)
    parser.add_argument("--goal-id", required=True)
    parser.add_argument("--agent-id", required=True)
    parser.add_argument(
        "--todo-id",
        help="Carry the selected Todo into before_plan advice and trial feedback. "
             "Caller-supplied scope only. Does not verify ownership or claim work.",
    )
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
    goal_instance_id = str(
        getattr(args, "goal_instance_id", None) or ""
    ).strip()
    try:
        goal_ref = (
            _lazy("exact_goal_ref")(args.goal_id, goal_instance_id)
            if goal_instance_id
            else _lazy("capture_first_party_host_goal_ref")(
                registry_path=registry_path,
                goal_id=args.goal_id,
            )
        )
    except (OSError, ValueError, RuntimeError) as exc:
        print_payload(
            {"ok": False, "error": str(exc)},
            output_format(args),
            render_agent_context,
        )
        return 1
    goal = _lazy("load_goal_from_registry")(registry_path, args.goal_id)
    if goal is None or args.agent_id not in _lazy("registered_agent_ids_for_goal")(goal):
        print_payload(
            {"ok": False, "error": "coordinator is not registered for this Goal"},
            output_format(args),
            render_agent_context,
        )
        return 1
    operation = args.native_child_operation
    outcome = args.native_child_outcome
    child_count = args.native_child_count
    if bool(operation) != bool(outcome):
        print_payload(
            {
                "ok": False,
                "error": (
                    "--native-child-operation and --native-child-outcome "
                    "must be provided together"
                ),
            },
            output_format(args),
            render_agent_context,
        )
        return 1
    if operation and args.phase != "after_delegate_result":
        print_payload(
            {
                "ok": False,
                "error": "native child outcomes require --phase after_delegate_result",
            },
            output_format(args),
            render_agent_context,
        )
        return 1
    if child_count is not None and (child_count < 0 or not operation):
        print_payload(
            {
                "ok": False,
                "error": (
                    "--native-child-count must be non-negative and accompany "
                    "a native child operation/outcome"
                ),
            },
            output_format(args),
            render_agent_context,
        )
        return 1
    if args.turn_instance_id and args.phase != "after_delegate_result":
        print_payload(
            {"ok": False, "error": "Turn child receipts require --phase after_delegate_result"},
            output_format(args), render_agent_context,
        )
        return 1
    if args.todo_id is not None and args.phase != "before_plan":
        print_payload(
            {"ok": False, "error": "--todo-id requires --phase before_plan"},
            output_format(args), render_agent_context,
        )
        return 1
    observations = {}
    if args.capability_gap_ref or args.capability_candidate_json or args.capability_planning_trigger:
        if args.phase != "before_plan":
            print_payload({"ok": False, "error": "capability improvement observations require --phase before_plan"}, output_format(args), render_agent_context)
            return 1
        try:
            observations["capability_improvement"] = {
                "gap_ref": args.capability_gap_ref,
                "trigger": args.capability_planning_trigger or "before_plan",
                "candidates": [json.loads(item) for item in args.capability_candidate_json],
            }
        except json.JSONDecodeError:
            print_payload({"ok": False, "error": "capability candidate must be JSON"}, output_format(args), render_agent_context)
            return 1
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
    if args.turn_instance_id:
        orchestration = _lazy("compact_orchestration_policy")(goal.get("spawn_policy"))
        if (orchestration.get("mode") != "multi_subagent"
                or orchestration.get("spawn_allowed") is not True
                or int(orchestration.get("max_children") or 0) < 1):
            print_payload(
                {"ok": False, "error": "Turn child receipts require enabled multi_subagent policy"},
                output_format(args), render_agent_context,
            )
            return 1
        from ..capabilities.multi_subagent.native_child_receipts import load_native_child_activity

        native_activity = load_native_child_activity(
            runtime_root, goal_id=args.goal_id, agent_id=args.agent_id,
            turn_instance_id=args.turn_instance_id,
            configured_limit=int(orchestration["max_children"]),
            registry_path=registry_path,
            goal_ref=goal_ref,
        )
        observations["native_child_activity"] = native_activity
    try:
        context = _lazy("project_goal_agent_context")(
            phase=args.phase,
            scope={"goal_id": args.goal_id, "agent_id": args.agent_id, "todo_id": args.todo_id},
            goal=goal,
            registry_path=registry_path,
            runtime_root=runtime_root,
            observations=observations,
        )
    except _lazy("EffectRuntimeRejected") as exc:
        print_payload({"ok": False, "error": str(exc)}, output_format(args), render_agent_context)
        return 1
    if operation and context is None:
        print_payload(
            {
                "ok": False,
                "error": "native child outcomes require enabled multi_subagent policy",
            },
            output_format(args),
            render_agent_context,
        )
        return 1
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
