from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any
from collections.abc import Callable

from ..capabilities.explore.harness_gate import (
    DEFAULT_WORKER_HARNESS_PROFILE,
    worker_harness_profile_names,
)
from ..capabilities.explore.quantitative_planning import (
    evaluate_budgeted_continuation_plan,
    evaluate_counterfactual_continuations,
    list_stage_methodology_operators,
)

ProjectionFor = Callable[..., dict[str, object]]
GoalOrchestrationBoundary = Callable[..., dict[str, object] | None]

STATELESS_EXPLORE_PLANNING_COMMANDS = frozenset(
    {
        "budgeted-plan",
        "counterfactual-eval",
        "methodology-operators",
    }
)

STATEFUL_EXPLORE_PLANNING_COMMANDS = frozenset(
    {
        "todo-branch-plan",
        "worker-branch-plan",
        "yardstick-fidelity",
        "evolutionary-plan",
        "plateau-gate",
        "checkpoint-ratchet",
    }
)


def _add_resource_portfolio_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--resource-capacity",
        action="append",
        default=[],
        metavar="KEY=N",
        help=(
            "Declare a resource-lane capacity for resource_lane:<key> todos. "
            "Repeat for multiple lanes."
        ),
    )
    parser.add_argument(
        "--resource-usage",
        action="append",
        default=[],
        metavar="KEY=N",
        help=(
            "Declare current occupancy for a resource lane. Requires a matching "
            "--resource-capacity and may be repeated."
        ),
    )


def register_explore_planning_commands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    add_subcommand_format: Callable[[argparse.ArgumentParser], None],
    add_projection_limit_args: Callable[[argparse.ArgumentParser], None],
) -> None:
    branch_plan = subparsers.add_parser(
        "todo-branch-plan",
        help=(
            "Experimentally rank multiple open agent todos as CPU-style predicted "
            "exploration branches. Read-only; emits commands but does not execute them."
        ),
    )
    add_subcommand_format(branch_plan)
    branch_plan.add_argument("--goal-id", required=True)
    add_projection_limit_args(branch_plan)
    branch_plan.add_argument("--agent-id", help="Prefer this agent's claimed todos, then unclaimed todos.")
    branch_plan.add_argument("--width", type=int, default=3, help="Maximum predicted branch issue width.")
    _add_resource_portfolio_args(branch_plan)
    branch_plan.add_argument(
        "--scheduler-strategy",
        choices=["dspark"],
        default="dspark",
        help="Use DSpark-style confidence scheduled verification.",
    )
    branch_plan.add_argument(
        "--scheduler-load",
        type=float,
        default=0.2,
        help="0..1 load factor for DSpark-style verification-budget scheduling.",
    )
    branch_plan.add_argument(
        "--allow-unscoped-parallel",
        action=argparse.BooleanOptionalAction,
        default=True,
        help=(
            "Treat todos without declared write scopes as speculative read/coordination "
            "branches. Disable to select only one unscoped branch."
        ),
    )

    worker_branch_plan = subparsers.add_parser(
        "worker-branch-plan",
        help=(
            "Experimentally group open LoopX todos into worker-lane branches. "
            "Read-only; emits LoopX claim/lease suggestions but launches no workers."
        ),
    )
    add_subcommand_format(worker_branch_plan)
    worker_branch_plan.add_argument("--goal-id", required=True)
    add_projection_limit_args(worker_branch_plan)
    worker_branch_plan.add_argument(
        "--agent-id",
        help="Prefer this agent's claimed todos, then unclaimed todos.",
    )
    worker_branch_plan.add_argument(
        "--harness-profile",
        choices=worker_harness_profile_names(),
        default=DEFAULT_WORKER_HARNESS_PROFILE,
        help=(
            "Harness design profile. adaptive-resilient captures the best observed "
            "long-horizon traits without forcing N, duration, or full branch fill."
        ),
    )
    worker_branch_plan.add_argument(
        "--worker-width",
        type=int,
        default=3,
        help="Maximum predicted worker lanes; the planner may select fewer.",
    )
    _add_resource_portfolio_args(worker_branch_plan)
    worker_branch_plan.add_argument(
        "--max-todos-per-branch",
        type=int,
        default=None,
        help=(
            "Optional safety ceiling for LoopX todos bundled into one worker lane. "
            "When omitted, adaptive profiles choose bundle size from marginal value."
        ),
    )
    worker_branch_plan.add_argument(
        "--branch-fill-policy",
        choices=["bundle-by-affinity", "value-first"],
        help=(
            "bundle-by-affinity chunks related todos up to the ceiling; value-first "
            "only adds lower-ranked todos when their marginal score clears the floor."
        ),
    )
    worker_branch_plan.add_argument(
        "--marginal-score-floor",
        type=float,
        help="For value-first fill, require added todos to meet this fraction of the seed score.",
    )
    worker_branch_plan.add_argument(
        "--scheduler-load",
        type=float,
        default=0.2,
        help=(
            "0..1 fallback load factor for worker-lane scheduling; superseded by "
            "--load-profile observations when provided."
        ),
    )
    worker_branch_plan.add_argument(
        "--allow-unscoped-parallel",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Allow multiple worker lanes whose todos do not declare write scopes.",
    )
    worker_branch_plan.add_argument(
        "--router-state",
        help=(
            "Path to a loopx_explore_router_state_v0 JSON file with cross-epoch "
            "per-family routing statistics (used by router-enabled profiles such "
            "as moe-router; maintained by the runner between epochs)."
        ),
    )
    worker_branch_plan.add_argument(
        "--load-profile",
        help=(
            "Path to a JSON file with observed parallel timings "
            "(parallel_wall_minutes, max_branch_minutes, branch_count) used to "
            "calibrate the lane-admission load factor from measurements."
        ),
    )

    yardstick_fidelity = subparsers.add_parser(
        "yardstick-fidelity",
        help=(
            "Evaluate multi-point rank concordance (Kendall tau-b, Spearman rho) and "
            "frontier bias cliffs on recorded Explore findings. Advisory only."
        ),
    )
    add_subcommand_format(yardstick_fidelity)
    yardstick_fidelity.add_argument("--goal-id", required=True)
    yardstick_fidelity.add_argument("--node-id", help="Filter to one Explore question node.")
    yardstick_fidelity.add_argument("--todo-id", help="Filter declared Yardsticks to one Todo.")
    yardstick_fidelity.add_argument("--agent-id", help="Filter declared Yardsticks to one Agent.")
    yardstick_fidelity.add_argument(
        "--frontier-k",
        type=int,
        help="Requested top-K cutoff (at least 2). Includes candidates tied at the cutoff.",
    )
    yardstick_fidelity.add_argument(
        "--profiles-json",
        help="Optional JSON file specifying explicit {authoritative, proxy, node_id} profiles.",
    )

    evolutionary_plan = subparsers.add_parser(
        "evolutionary-plan",
        help=(
            "Select mechanism-diverse evolutionary elites, orthogonal crossover pairs, "
            "and bottleneck mutations while quarantining Goodharted proxy winners. Advisory only."
        ),
    )
    add_subcommand_format(evolutionary_plan)
    evolutionary_plan.add_argument("--goal-id", required=True)
    evolutionary_plan.add_argument("--node-id", help="Filter to one Explore question node.")
    evolutionary_plan.add_argument("--todo-id", help="Filter declared Yardsticks to one Todo.")
    evolutionary_plan.add_argument("--agent-id", help="Filter declared Yardsticks to one Agent.")
    evolutionary_plan.add_argument("--elite-limit", type=int, help="Maximum confirmed elites (2..12).")
    evolutionary_plan.add_argument("--crossover-limit", type=int, help="Maximum orthogonal crossover pairs (0..6).")
    evolutionary_plan.add_argument("--mutation-limit", type=int, help="Maximum targeted mutations (0..6).")
    evolutionary_plan.add_argument(
        "--profiles-json",
        help="Optional JSON file specifying explicit {authoritative, proxy, node_id, mechanism_by_candidate}.",
    )

    plateau_gate = subparsers.add_parser(
        "plateau-gate",
        help=(
            "Evaluate self-calibrating trajectory plateau, gap-reduction, Token-ROI, "
            "and incumbent ratchet state without magic percentage thresholds. Advisory only."
        ),
    )
    add_subcommand_format(plateau_gate)
    plateau_gate.add_argument("--goal-id", required=True)
    plateau_gate.add_argument("--node-id", help="Filter to one Explore question node.")
    plateau_gate.add_argument("--todo-id", help="Filter declared Yardsticks to one Todo.")
    plateau_gate.add_argument("--agent-id", help="Filter declared Yardsticks to one Agent.")
    plateau_gate.add_argument(
        "--min-stall-steps",
        type=int,
        help="Consecutive non-advancing post-incumbent steps before plateau triggers (2..16).",
    )
    plateau_gate.add_argument(
        "--theoretical-bound",
        type=float,
        help="Optional known metric ceiling (higher_is_better) or floor (lower_is_better) for remaining-gap reduction.",
    )
    plateau_gate.add_argument(
        "--profiles-json",
        help=(
            "Optional JSON file specifying explicit {authoritative, proxy, node_id, "
            "theoretical_bound, calibration_repeats, token_costs_by_candidate}."
        ),
    )

    budgeted_plan = subparsers.add_parser(
        "budgeted-plan",
        help=(
            "Evaluate confirmation-deadline back-scheduling, reversible probe slack, and "
            "break-even thresholds across candidate continuation routes. Advisory only."
        ),
    )
    add_subcommand_format(budgeted_plan)
    budgeted_plan.add_argument(
        "--document",
        required=True,
        help="Path to a budgeted_continuation_plan_v0 request JSON file.",
    )

    counterfactual_eval = subparsers.add_parser(
        "counterfactual-eval",
        help=(
            "Evaluate same-checkpoint paired counterfactual continuations (tau_B, "
            "identification/non-interference guards, action divergence, complete marginal costs)."
        ),
    )
    add_subcommand_format(counterfactual_eval)
    counterfactual_eval.add_argument(
        "--document",
        required=True,
        help="Path to a counterfactual_continuation_eval_v0 request JSON file.",
    )
    counterfactual_eval.add_argument(
        "--strict-identification",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Fail closed on checkpoint/isolation contamination (default true) or audit with --no-strict-identification.",
    )

    methodology_ops = subparsers.add_parser(
        "methodology-operators",
        help="List registered 5-stage methodology operators, enablement gates, and anti-entropy invariants.",
    )
    add_subcommand_format(methodology_ops)
    methodology_ops.add_argument(
        "--stage",
        choices=["admission", "compile_context", "execute_verify", "writeback_settle", "feedback_evolve"],
        help="Filter operators participating in one control-loop stage.",
    )

    checkpoint_ratchet = subparsers.add_parser(
        "checkpoint-ratchet",
        help=(
            "Preview or execute multi-file Git-tree incumbent checkpoint ratcheting, "
            "dead-end exclusion ledger updates, and counterfactual fork briefs via the "
            "self-calibrating 5-stage methodology kernel."
        ),
    )
    add_subcommand_format(checkpoint_ratchet)
    checkpoint_ratchet.add_argument("--goal-id", required=True)
    checkpoint_ratchet.add_argument("--node-id", default="node:checkpoint_ratchet")
    checkpoint_ratchet.add_argument(
        "--profiles-json",
        required=True,
        help="Path to a JSON file specifying {authoritative, proxy?, node_id?, theoretical_bound?, calibration_repeats?}.",
    )
    checkpoint_ratchet.add_argument("--checkpoint-id", required=True, help="Opaque checkpoint identifier (e.g. cp:todo_1).")
    checkpoint_ratchet.add_argument("--candidate-ref", help="Optional candidate identifier (defaults to --checkpoint-id).")
    checkpoint_ratchet.add_argument("--todo-id", help="Optional settled Todo identifier.")
    checkpoint_ratchet.add_argument("--agent-id", help="Optional Agent identifier for filtering remaining open agent Todos.")
    checkpoint_ratchet.add_argument("--workspace-dir", default=".", help="Git working-tree root to snapshot/restore.")
    checkpoint_ratchet.add_argument(
        "--verification-passed",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Explicit verification/test outcome (when not supplied by --eval-cmd-json).",
    )
    checkpoint_ratchet.add_argument("--authoritative-value", type=float, help="Observed authoritative validation metric.")
    checkpoint_ratchet.add_argument(
        "--repeat-authoritative-value",
        action="append",
        type=float,
        default=[],
        help="Repeatable authoritative measurement sample on this checkpoint for noise self-calibration.",
    )
    checkpoint_ratchet.add_argument("--proxy-value", type=float, help="Optional fast proxy/dev metric.")
    checkpoint_ratchet.add_argument("--token-cost", type=float, help="Optional step token burn for marginal Token-ROI gating.")
    checkpoint_ratchet.add_argument("--mechanism-family", help="Optional algorithmic mechanism family label.")
    checkpoint_ratchet.add_argument("--summary", help="Optional bounded single-line summary of the attempt.")
    checkpoint_ratchet.add_argument(
        "--eval-cmd-json",
        help="Optional JSON argv array (e.g. '[\"python3\", \"scripts/probe.py\"]') executed without shell.",
    )
    checkpoint_ratchet.add_argument("--eval-timeout-seconds", type=float, default=60.0)
    checkpoint_ratchet.add_argument(
        "--open-todos-remaining",
        type=int,
        help="Explicit remaining open agent Todo count (defaults to querying Goal Todo authority).",
    )
    checkpoint_ratchet.add_argument(
        "--terminal-boundary",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Mark this check as the terminal closeout boundary.",
    )
    checkpoint_ratchet.add_argument("--min-stall-steps", type=int)
    checkpoint_ratchet.add_argument("--theoretical-bound", type=float)
    checkpoint_ratchet.add_argument(
        "--fork-on-verification-failure",
        action=argparse.BooleanOptionalAction,
        default=None,
    )
    checkpoint_ratchet.add_argument(
        "--fork-on-incumbent-regression",
        action=argparse.BooleanOptionalAction,
        default=None,
    )
    checkpoint_ratchet.add_argument(
        "--execute",
        action="store_true",
        help="Pin verified checkpoint Git ref, restore incumbent tree when triggered, and persist ratchet ledger.",
    )


def handle_stateless_explore_planning_command(args: argparse.Namespace) -> dict[str, Any]:
    cmd = str(args.explore_command)
    if cmd == "budgeted-plan":
        doc = json.loads(Path(args.document).read_text(encoding="utf-8-sig"))
        if not isinstance(doc, dict):
            raise ValueError("budgeted-plan --document must contain a JSON object")
        return evaluate_budgeted_continuation_plan(doc)
    if cmd == "counterfactual-eval":
        doc = json.loads(Path(args.document).read_text(encoding="utf-8-sig"))
        if not isinstance(doc, dict):
            raise ValueError("counterfactual-eval --document must contain a JSON object")
        return evaluate_counterfactual_continuations(
            doc,
            strict_identification=args.strict_identification,
        )
    if cmd == "methodology-operators":
        return list_stage_methodology_operators(stage=getattr(args, "stage", None))
    raise ValueError(f"unsupported stateless explore command: {cmd}")


def handle_stateful_explore_planning_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    registry: dict[str, Any],
    source_registry: Path,
    same_source: bool,
    runtime_root: Path,
    projection_for: ProjectionFor,
    goal_orchestration_boundary: GoalOrchestrationBoundary,
) -> dict[str, Any]:
    cmd = str(args.explore_command)
    if cmd == "todo-branch-plan":
        from ..capabilities.explore.harness_gate import GATE_STATE_DISABLED
        from ..capabilities.explore.resource_portfolio import parse_resource_counts
        from ..capabilities.explore.todo_branch_plan import (
            build_explore_todo_branch_plan,
            resolve_todo_branch_plan_gate,
        )
        from ..control_plane.projects.registry_codec import load_registry
        from ..control_plane.todos.list_readback import list_goal_todos

        resource_capacities = parse_resource_counts(
            args.resource_capacity,
            flag_name="--resource-capacity",
        )
        resource_usage = parse_resource_counts(
            args.resource_usage,
            flag_name="--resource-usage",
        )
        orchestration = goal_orchestration_boundary(
            registry if same_source else load_registry(source_registry),
            goal_id=args.goal_id,
            runtime_root=runtime_root,
        )
        gate = resolve_todo_branch_plan_gate(orchestration, requested_width=args.width)
        if gate["state"] == GATE_STATE_DISABLED:
            # Short-circuit before goal-state projection so disabled and
            # unregistered goals both get the explicit opt-in packet
            # instead of a state-file resolution error.
            return build_explore_todo_branch_plan(
                goal_id=args.goal_id,
                todos=[],
                agent_id=args.agent_id,
                orchestration=orchestration,
                width=args.width,
                resource_capacities=resource_capacities,
                resource_usage=resource_usage,
            )
        projection = projection_for(args, runtime_root=runtime_root)
        todo_payload = list_goal_todos(
            registry_path=registry_path,
            goal_id=args.goal_id,
            role="agent",
            status="open",
            agent_id=args.agent_id,
            include_acceptance=False,
        )
        payload = build_explore_todo_branch_plan(
            goal_id=args.goal_id,
            todos=[item for item in todo_payload.get("todos") or [] if isinstance(item, dict)],
            projection=projection,
            agent_id=args.agent_id,
            orchestration=orchestration,
            width=args.width,
            allow_unscoped_parallel=bool(args.allow_unscoped_parallel),
            scheduler_strategy=args.scheduler_strategy,
            scheduler_load=args.scheduler_load,
            resource_capacities=resource_capacities,
            resource_usage=resource_usage,
        )
        payload["todo_source"] = {
            "source": todo_payload.get("source"),
            "state_file": todo_payload.get("state_file"),
            "todo_count": todo_payload.get("todo_count"),
        }
        return payload
    if cmd == "worker-branch-plan":
        from ..capabilities.explore.harness_gate import GATE_STATE_DISABLED
        from ..capabilities.explore.resource_portfolio import parse_resource_counts
        from ..capabilities.explore.worker_branch_plan import (
            build_explore_worker_branch_plan,
            resolve_explore_harness_gate,
        )
        from ..control_plane.projects.registry_codec import load_registry
        from ..control_plane.todos.list_readback import list_goal_todos

        resource_capacities = parse_resource_counts(
            args.resource_capacity,
            flag_name="--resource-capacity",
        )
        resource_usage = parse_resource_counts(
            args.resource_usage,
            flag_name="--resource-usage",
        )
        orchestration = goal_orchestration_boundary(
            registry if same_source else load_registry(source_registry),
            goal_id=args.goal_id,
            runtime_root=runtime_root,
        )
        gate = resolve_explore_harness_gate(orchestration, requested_width=args.worker_width)
        if gate["state"] == GATE_STATE_DISABLED:
            # Short-circuit before goal-state projection so disabled and
            # unregistered goals both get the explicit opt-in packet
            # instead of a state-file resolution error.
            return build_explore_worker_branch_plan(
                goal_id=args.goal_id,
                todos=[],
                agent_id=args.agent_id,
                orchestration=orchestration,
                worker_width=args.worker_width,
                resource_capacities=resource_capacities,
                resource_usage=resource_usage,
            )
        projection = projection_for(args, runtime_root=runtime_root)
        todo_payload = list_goal_todos(
            registry_path=registry_path,
            goal_id=args.goal_id,
            role="agent",
            status="open",
            agent_id=args.agent_id,
            include_acceptance=False,
        )
        router_state = None
        if getattr(args, "router_state", None):
            router_state = json.loads(Path(args.router_state).read_text(encoding="utf-8-sig"))
        load_profile = None
        if getattr(args, "load_profile", None):
            load_profile = json.loads(Path(args.load_profile).read_text(encoding="utf-8-sig"))
        payload = build_explore_worker_branch_plan(
            goal_id=args.goal_id,
            todos=[item for item in todo_payload.get("todos") or [] if isinstance(item, dict)],
            projection=projection,
            agent_id=args.agent_id,
            orchestration=orchestration,
            worker_width=args.worker_width,
            max_todos_per_branch=args.max_todos_per_branch,
            scheduler_load=args.scheduler_load,
            allow_unscoped_parallel=bool(args.allow_unscoped_parallel),
            harness_profile=args.harness_profile,
            branch_fill_policy=args.branch_fill_policy,
            marginal_score_floor=args.marginal_score_floor,
            router_state=router_state,
            load_profile=load_profile,
            resource_capacities=resource_capacities,
            resource_usage=resource_usage,
        )
        payload["todo_source"] = {
            "source": todo_payload.get("source"),
            "state_file": todo_payload.get("state_file"),
            "todo_count": todo_payload.get("todo_count"),
        }
        return payload
    if cmd == "yardstick-fidelity":
        from ..capabilities.explore.quantitative_planning import build_goal_yardstick_fidelity

        profiles_override = (
            json.loads(Path(args.profiles_json).read_text(encoding="utf-8-sig"))
            if getattr(args, "profiles_json", None)
            else None
        )
        return build_goal_yardstick_fidelity(
            runtime_root=runtime_root,
            goal_id=args.goal_id,
            node_id=getattr(args, "node_id", None),
            todo_id=getattr(args, "todo_id", None),
            agent_id=getattr(args, "agent_id", None),
            frontier_k=getattr(args, "frontier_k", None),
            profiles_override=profiles_override,
        )
    if cmd == "evolutionary-plan":
        from ..capabilities.explore.quantitative_planning import build_goal_evolutionary_population

        profiles_override = (
            json.loads(Path(args.profiles_json).read_text(encoding="utf-8-sig"))
            if getattr(args, "profiles_json", None)
            else None
        )
        return build_goal_evolutionary_population(
            runtime_root=runtime_root,
            goal_id=args.goal_id,
            node_id=getattr(args, "node_id", None),
            todo_id=getattr(args, "todo_id", None),
            agent_id=getattr(args, "agent_id", None),
            elite_limit=getattr(args, "elite_limit", None),
            crossover_limit=getattr(args, "crossover_limit", None),
            mutation_limit=getattr(args, "mutation_limit", None),
            profiles_override=profiles_override,
        )
    if cmd == "plateau-gate":
        from ..capabilities.explore.quantitative_planning import build_goal_trajectory_plateau

        profiles_override = (
            json.loads(Path(args.profiles_json).read_text(encoding="utf-8-sig"))
            if getattr(args, "profiles_json", None)
            else None
        )
        return build_goal_trajectory_plateau(
            runtime_root=runtime_root,
            goal_id=args.goal_id,
            node_id=getattr(args, "node_id", None),
            todo_id=getattr(args, "todo_id", None),
            agent_id=getattr(args, "agent_id", None),
            min_stall_steps=getattr(args, "min_stall_steps", None),
            theoretical_bound=getattr(args, "theoretical_bound", None),
            profiles_override=profiles_override,
        )
    if cmd == "checkpoint-ratchet":
        from ..capabilities.explore.checkpoint_ratchet import run_goal_checkpoint_ratchet
        from ..control_plane.todos.list_readback import list_goal_todos

        profiles_doc = json.loads(Path(args.profiles_json).read_text(encoding="utf-8-sig"))
        if not isinstance(profiles_doc, dict):
            raise ValueError("--profiles-json must contain a JSON object")
        resolved_node = str(profiles_doc.get("node_id") or args.node_id or "node:checkpoint_ratchet").strip()
        eval_cmd: list[str] | None = None
        if getattr(args, "eval_cmd_json", None):
            parsed_cmd = json.loads(args.eval_cmd_json)
            if not isinstance(parsed_cmd, list) or not all(isinstance(x, str) for x in parsed_cmd):
                raise ValueError("--eval-cmd-json must decode to a JSON list of strings")
            eval_cmd = parsed_cmd
        open_remaining = getattr(args, "open_todos_remaining", None)
        if open_remaining is None:
            todo_payload = list_goal_todos(
                registry_path=registry_path,
                goal_id=args.goal_id,
                role="agent",
                status="open",
                agent_id=getattr(args, "agent_id", None),
                include_acceptance=False,
            )
            open_remaining = len([t for t in todo_payload.get("todos") or [] if isinstance(t, dict)])
        bound_val = (
            args.theoretical_bound
            if getattr(args, "theoretical_bound", None) is not None
            else profiles_doc.get("theoretical_bound")
        )
        return run_goal_checkpoint_ratchet(
            runtime_root=runtime_root,
            workspace_dir=Path(args.workspace_dir),
            goal_id=args.goal_id,
            node_id=resolved_node,
            authoritative=profiles_doc.get("authoritative"),  # type: ignore[arg-type]
            proxy=profiles_doc.get("proxy"),
            checkpoint_id=args.checkpoint_id,
            candidate_ref=getattr(args, "candidate_ref", None),
            todo_id=getattr(args, "todo_id", None),
            verification_passed=getattr(args, "verification_passed", None),
            authoritative_value=getattr(args, "authoritative_value", None),
            repeat_authoritative_values=list(getattr(args, "repeat_authoritative_value", []) or []),
            proxy_value=getattr(args, "proxy_value", None),
            token_cost=getattr(args, "token_cost", None),
            mechanism_family=getattr(args, "mechanism_family", None),
            summary=getattr(args, "summary", None),
            eval_cmd=eval_cmd,
            eval_timeout_seconds=float(getattr(args, "eval_timeout_seconds", 60.0)),
            open_todos_remaining=int(open_remaining),
            is_terminal_boundary=getattr(args, "terminal_boundary", None),
            min_stall_steps=getattr(args, "min_stall_steps", None),
            theoretical_bound=float(bound_val) if bound_val is not None else None,
            calibration_repeats=profiles_doc.get("calibration_repeats"),
            fork_on_verification_failure=getattr(args, "fork_on_verification_failure", None),
            fork_on_incumbent_regression=getattr(args, "fork_on_incumbent_regression", None),
            execute=bool(getattr(args, "execute", False)),
        )
    raise ValueError(f"unsupported stateful explore planning command: {cmd}")
