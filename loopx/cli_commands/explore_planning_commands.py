from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import stat
from typing import Any, Callable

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


_MAX_JSON_INPUT_BYTES = 16 * 1024 * 1024


def _require_non_empty_text(value: object, *, flag: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{flag} must not be empty")
    return value.strip()


def _optional_non_empty_text(value: object, *, flag: str) -> str | None:
    if value is None:
        return None
    return _require_non_empty_text(value, flag=flag)


def _expand_path_flag(value: object, *, flag: str) -> Path:
    raw = _require_non_empty_text(value, flag=flag)
    try:
        return Path(raw).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{flag} refers to an unknown user home directory: {raw}") from exc


def _load_json_object_file(
    value: object,
    *,
    flag: str,
    max_bytes: int = _MAX_JSON_INPUT_BYTES,
) -> dict[str, Any]:
    path = _expand_path_flag(value, flag=flag)
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError as exc:
        raise ValueError(f"{flag} does not exist: {path}") from exc
    except IsADirectoryError as exc:
        raise ValueError(f"{flag} must be a regular JSON file, not a directory: {path}") from exc
    except OSError as exc:
        raise ValueError(f"{flag} could not be opened ({path}): {exc.strerror or exc}") from exc
    try:
        st = os.fstat(fd)
        if stat.S_ISDIR(st.st_mode):
            raise ValueError(f"{flag} must be a regular JSON file, not a directory: {path}")
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"{flag} must be a regular JSON file: {path}")
        if st.st_size > max_bytes:
            raise ValueError(f"{flag} exceeds maximum size of {max_bytes} bytes: {path}")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(65536, max_bytes - total + 1))
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"{flag} exceeds maximum size of {max_bytes} bytes: {path}")
            chunks.append(chunk)
    finally:
        os.close(fd)
    try:
        text = b"".join(chunks).decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{flag} must contain valid UTF-8 JSON: {path}") from exc
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{flag} must contain valid JSON: {exc.msg}") from exc
    if not isinstance(doc, dict):
        raise ValueError(f"{flag} must contain a JSON object")
    return doc


def _validate_bounded_int(
    value: object,
    *,
    flag: str,
    min_value: int | None = None,
    max_value: int | None = None,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{flag} must be an integer")
    if min_value is not None and max_value is not None and not (min_value <= value <= max_value):
        raise ValueError(f"{flag} must be an integer in {min_value}..{max_value}")
    if min_value is not None and value < min_value:
        raise ValueError(f"{flag} must be an integer >= {min_value}")
    if max_value is not None and value > max_value:
        raise ValueError(f"{flag} must be an integer <= {max_value}")
    return value


def _validate_finite_float(
    value: object,
    *,
    flag: str,
    min_value: float | None = None,
    min_exclusive: float | None = None,
    max_value: float | None = None,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{flag} must be a finite number")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise ValueError(f"{flag} must be a finite number")
    if min_exclusive is not None and max_value is not None and not (min_exclusive < numeric <= max_value):
        raise ValueError(f"{flag} must be within ({min_exclusive}, {max_value}]")
    if min_value is not None and max_value is not None and not (min_value <= numeric <= max_value):
        raise ValueError(f"{flag} must be within [{min_value}, {max_value}]")
    if min_exclusive is not None and numeric <= min_exclusive:
        raise ValueError(f"{flag} must be > {min_exclusive}")
    if min_value is not None and numeric < min_value:
        raise ValueError(f"{flag} must be >= {min_value}")
    if max_value is not None and numeric > max_value:
        raise ValueError(f"{flag} must be <= {max_value}")
    return numeric


def _validate_projection_limits(args: argparse.Namespace) -> None:
    finding_limit = getattr(args, "finding_limit", None)
    if finding_limit is not None:
        _validate_bounded_int(finding_limit, flag="--finding-limit", min_value=0)
    mermaid_node_limit = getattr(args, "mermaid_node_limit", None)
    if mermaid_node_limit is not None:
        _validate_bounded_int(mermaid_node_limit, flag="--mermaid-node-limit", min_value=1)


def handle_stateless_explore_planning_command(args: argparse.Namespace) -> dict[str, Any]:
    cmd = str(args.explore_command)
    if cmd == "budgeted-plan":
        doc = _load_json_object_file(args.document, flag="--document")
        return evaluate_budgeted_continuation_plan(doc)
    if cmd == "counterfactual-eval":
        doc = _load_json_object_file(args.document, flag="--document")
        return evaluate_counterfactual_continuations(
            doc,
            strict_identification=args.strict_identification,
        )
    if cmd == "methodology-operators":
        stage = _optional_non_empty_text(getattr(args, "stage", None), flag="--stage")
        return list_stage_methodology_operators(stage=stage)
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
    goal_id = _require_non_empty_text(getattr(args, "goal_id", None), flag="--goal-id")
    if cmd == "todo-branch-plan":
        from ..capabilities.explore.harness_gate import GATE_STATE_DISABLED
        from ..capabilities.explore.resource_portfolio import parse_resource_counts
        from ..capabilities.explore.todo_branch_plan import (
            build_explore_todo_branch_plan,
            resolve_todo_branch_plan_gate,
        )
        from ..control_plane.projects.registry_codec import load_registry
        from ..control_plane.todos.list_readback import list_goal_todos

        agent_id = _optional_non_empty_text(args.agent_id, flag="--agent-id")
        width = _validate_bounded_int(args.width, flag="--width", min_value=1)
        scheduler_load = _validate_finite_float(
            args.scheduler_load,
            flag="--scheduler-load",
            min_value=0.0,
            max_value=1.0,
        )
        _validate_projection_limits(args)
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
            goal_id=goal_id,
            runtime_root=runtime_root,
        )
        gate = resolve_todo_branch_plan_gate(orchestration, requested_width=width)
        if gate["state"] == GATE_STATE_DISABLED:
            # Short-circuit before goal-state projection so disabled and
            # unregistered goals both get the explicit opt-in packet
            # instead of a state-file resolution error.
            return build_explore_todo_branch_plan(
                goal_id=goal_id,
                todos=[],
                agent_id=agent_id,
                orchestration=orchestration,
                width=width,
                resource_capacities=resource_capacities,
                resource_usage=resource_usage,
            )
        projection = projection_for(args, runtime_root=runtime_root)
        todo_payload = list_goal_todos(
            registry_path=registry_path,
            goal_id=goal_id,
            role="agent",
            status="open",
            agent_id=agent_id,
            include_acceptance=False,
        )
        payload = build_explore_todo_branch_plan(
            goal_id=goal_id,
            todos=[item for item in todo_payload.get("todos") or [] if isinstance(item, dict)],
            projection=projection,
            agent_id=agent_id,
            orchestration=orchestration,
            width=width,
            allow_unscoped_parallel=bool(args.allow_unscoped_parallel),
            scheduler_strategy=args.scheduler_strategy,
            scheduler_load=scheduler_load,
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

        agent_id = _optional_non_empty_text(args.agent_id, flag="--agent-id")
        worker_width = _validate_bounded_int(
            args.worker_width,
            flag="--worker-width",
            min_value=1,
        )
        max_todos_per_branch = (
            _validate_bounded_int(
                args.max_todos_per_branch,
                flag="--max-todos-per-branch",
                min_value=1,
            )
            if args.max_todos_per_branch is not None
            else None
        )
        marginal_score_floor = (
            _validate_finite_float(
                args.marginal_score_floor,
                flag="--marginal-score-floor",
                min_value=0.0,
                max_value=1.0,
            )
            if args.marginal_score_floor is not None
            else None
        )
        scheduler_load = _validate_finite_float(
            args.scheduler_load,
            flag="--scheduler-load",
            min_value=0.0,
            max_value=1.0,
        )
        _validate_projection_limits(args)
        router_state_arg = getattr(args, "router_state", None)
        router_state = (
            _load_json_object_file(router_state_arg, flag="--router-state")
            if router_state_arg is not None
            else None
        )
        load_profile_arg = getattr(args, "load_profile", None)
        load_profile = (
            _load_json_object_file(load_profile_arg, flag="--load-profile")
            if load_profile_arg is not None
            else None
        )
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
            goal_id=goal_id,
            runtime_root=runtime_root,
        )
        gate = resolve_explore_harness_gate(orchestration, requested_width=worker_width)
        if gate["state"] == GATE_STATE_DISABLED:
            # Short-circuit before goal-state projection so disabled and
            # unregistered goals both get the explicit opt-in packet
            # instead of a state-file resolution error.
            return build_explore_worker_branch_plan(
                goal_id=goal_id,
                todos=[],
                agent_id=agent_id,
                orchestration=orchestration,
                worker_width=worker_width,
                resource_capacities=resource_capacities,
                resource_usage=resource_usage,
            )
        projection = projection_for(args, runtime_root=runtime_root)
        todo_payload = list_goal_todos(
            registry_path=registry_path,
            goal_id=goal_id,
            role="agent",
            status="open",
            agent_id=agent_id,
            include_acceptance=False,
        )
        payload = build_explore_worker_branch_plan(
            goal_id=goal_id,
            todos=[item for item in todo_payload.get("todos") or [] if isinstance(item, dict)],
            projection=projection,
            agent_id=agent_id,
            orchestration=orchestration,
            worker_width=worker_width,
            max_todos_per_branch=max_todos_per_branch,
            scheduler_load=scheduler_load,
            allow_unscoped_parallel=bool(args.allow_unscoped_parallel),
            harness_profile=args.harness_profile,
            branch_fill_policy=args.branch_fill_policy,
            marginal_score_floor=marginal_score_floor,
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

        node_id = _optional_non_empty_text(getattr(args, "node_id", None), flag="--node-id")
        todo_id = _optional_non_empty_text(getattr(args, "todo_id", None), flag="--todo-id")
        agent_id = _optional_non_empty_text(getattr(args, "agent_id", None), flag="--agent-id")
        frontier_k_arg = getattr(args, "frontier_k", None)
        frontier_k = (
            _validate_bounded_int(frontier_k_arg, flag="--frontier-k", min_value=2)
            if frontier_k_arg is not None
            else None
        )
        profiles_json_arg = getattr(args, "profiles_json", None)
        profiles_override = (
            _load_json_object_file(profiles_json_arg, flag="--profiles-json")
            if profiles_json_arg is not None
            else None
        )
        return build_goal_yardstick_fidelity(
            runtime_root=runtime_root,
            goal_id=goal_id,
            node_id=node_id,
            todo_id=todo_id,
            agent_id=agent_id,
            frontier_k=frontier_k,
            profiles_override=profiles_override,
        )
    if cmd == "evolutionary-plan":
        from ..capabilities.explore.quantitative_planning import build_goal_evolutionary_population

        node_id = _optional_non_empty_text(getattr(args, "node_id", None), flag="--node-id")
        todo_id = _optional_non_empty_text(getattr(args, "todo_id", None), flag="--todo-id")
        agent_id = _optional_non_empty_text(getattr(args, "agent_id", None), flag="--agent-id")
        elite_limit_arg = getattr(args, "elite_limit", None)
        elite_limit = (
            _validate_bounded_int(
                elite_limit_arg,
                flag="--elite-limit",
                min_value=2,
                max_value=12,
            )
            if elite_limit_arg is not None
            else None
        )
        crossover_limit_arg = getattr(args, "crossover_limit", None)
        crossover_limit = (
            _validate_bounded_int(
                crossover_limit_arg,
                flag="--crossover-limit",
                min_value=0,
                max_value=6,
            )
            if crossover_limit_arg is not None
            else None
        )
        mutation_limit_arg = getattr(args, "mutation_limit", None)
        mutation_limit = (
            _validate_bounded_int(
                mutation_limit_arg,
                flag="--mutation-limit",
                min_value=0,
                max_value=6,
            )
            if mutation_limit_arg is not None
            else None
        )
        profiles_json_arg = getattr(args, "profiles_json", None)
        profiles_override = (
            _load_json_object_file(profiles_json_arg, flag="--profiles-json")
            if profiles_json_arg is not None
            else None
        )
        return build_goal_evolutionary_population(
            runtime_root=runtime_root,
            goal_id=goal_id,
            node_id=node_id,
            todo_id=todo_id,
            agent_id=agent_id,
            elite_limit=elite_limit,
            crossover_limit=crossover_limit,
            mutation_limit=mutation_limit,
            profiles_override=profiles_override,
        )
    if cmd == "plateau-gate":
        from ..capabilities.explore.quantitative_planning import build_goal_trajectory_plateau

        node_id = _optional_non_empty_text(getattr(args, "node_id", None), flag="--node-id")
        todo_id = _optional_non_empty_text(getattr(args, "todo_id", None), flag="--todo-id")
        agent_id = _optional_non_empty_text(getattr(args, "agent_id", None), flag="--agent-id")
        min_stall_steps_arg = getattr(args, "min_stall_steps", None)
        min_stall_steps = (
            _validate_bounded_int(
                min_stall_steps_arg,
                flag="--min-stall-steps",
                min_value=2,
                max_value=16,
            )
            if min_stall_steps_arg is not None
            else None
        )
        theoretical_bound_arg = getattr(args, "theoretical_bound", None)
        theoretical_bound = (
            _validate_finite_float(theoretical_bound_arg, flag="--theoretical-bound")
            if theoretical_bound_arg is not None
            else None
        )
        profiles_json_arg = getattr(args, "profiles_json", None)
        profiles_override = (
            _load_json_object_file(profiles_json_arg, flag="--profiles-json")
            if profiles_json_arg is not None
            else None
        )
        return build_goal_trajectory_plateau(
            runtime_root=runtime_root,
            goal_id=goal_id,
            node_id=node_id,
            todo_id=todo_id,
            agent_id=agent_id,
            min_stall_steps=min_stall_steps,
            theoretical_bound=theoretical_bound,
            profiles_override=profiles_override,
        )
    if cmd == "checkpoint-ratchet":
        from ..capabilities.explore.checkpoint_ratchet import run_goal_checkpoint_ratchet
        from ..control_plane.todos.list_readback import list_goal_todos

        checkpoint_id = _require_non_empty_text(args.checkpoint_id, flag="--checkpoint-id")
        node_id_arg = _require_non_empty_text(args.node_id, flag="--node-id")
        workspace_dir = _expand_path_flag(args.workspace_dir, flag="--workspace-dir")
        candidate_ref = _optional_non_empty_text(
            getattr(args, "candidate_ref", None),
            flag="--candidate-ref",
        )
        todo_id = _optional_non_empty_text(getattr(args, "todo_id", None), flag="--todo-id")
        agent_id = _optional_non_empty_text(getattr(args, "agent_id", None), flag="--agent-id")
        mechanism_family = _optional_non_empty_text(
            getattr(args, "mechanism_family", None),
            flag="--mechanism-family",
        )
        summary = _optional_non_empty_text(getattr(args, "summary", None), flag="--summary")
        eval_timeout_seconds = _validate_finite_float(
            getattr(args, "eval_timeout_seconds", 60.0),
            flag="--eval-timeout-seconds",
            min_exclusive=0.0,
            max_value=600.0,
        )
        authoritative_value_arg = getattr(args, "authoritative_value", None)
        authoritative_value = (
            _validate_finite_float(authoritative_value_arg, flag="--authoritative-value")
            if authoritative_value_arg is not None
            else None
        )
        repeat_authoritative_values = [
            _validate_finite_float(item, flag="--repeat-authoritative-value")
            for item in (getattr(args, "repeat_authoritative_value", []) or [])
        ]
        proxy_value_arg = getattr(args, "proxy_value", None)
        proxy_value = (
            _validate_finite_float(proxy_value_arg, flag="--proxy-value")
            if proxy_value_arg is not None
            else None
        )
        token_cost_arg = getattr(args, "token_cost", None)
        token_cost = (
            _validate_finite_float(token_cost_arg, flag="--token-cost", min_value=0.0)
            if token_cost_arg is not None
            else None
        )
        min_stall_steps_arg = getattr(args, "min_stall_steps", None)
        min_stall_steps = (
            _validate_bounded_int(
                min_stall_steps_arg,
                flag="--min-stall-steps",
                min_value=2,
                max_value=16,
            )
            if min_stall_steps_arg is not None
            else None
        )
        open_remaining_arg = getattr(args, "open_todos_remaining", None)
        open_remaining = (
            _validate_bounded_int(
                open_remaining_arg,
                flag="--open-todos-remaining",
                min_value=0,
            )
            if open_remaining_arg is not None
            else None
        )
        profiles_doc = _load_json_object_file(args.profiles_json, flag="--profiles-json")
        profile_node_id = profiles_doc.get("node_id")
        resolved_node = (
            _require_non_empty_text(profile_node_id, flag="--profiles-json node_id")
            if profile_node_id is not None
            else node_id_arg
        )
        eval_cmd: list[str] | None = None
        eval_cmd_json = getattr(args, "eval_cmd_json", None)
        if eval_cmd_json is not None:
            raw_eval_cmd = _require_non_empty_text(eval_cmd_json, flag="--eval-cmd-json")
            try:
                parsed_cmd = json.loads(raw_eval_cmd)
            except json.JSONDecodeError as exc:
                raise ValueError(f"--eval-cmd-json must contain valid JSON: {exc.msg}") from exc
            if (
                not isinstance(parsed_cmd, list)
                or not parsed_cmd
                or not all(isinstance(x, str) for x in parsed_cmd)
                or not parsed_cmd[0].strip()
            ):
                raise ValueError("--eval-cmd-json must decode to a non-empty JSON list of strings")
            eval_cmd = parsed_cmd
        cli_theoretical_bound = getattr(args, "theoretical_bound", None)
        if cli_theoretical_bound is not None:
            ratchet_theoretical_bound: float | None = _validate_finite_float(
                cli_theoretical_bound,
                flag="--theoretical-bound",
            )
        elif profiles_doc.get("theoretical_bound") is not None:
            ratchet_theoretical_bound = _validate_finite_float(
                profiles_doc.get("theoretical_bound"),
                flag="--profiles-json theoretical_bound",
            )
        else:
            ratchet_theoretical_bound = None
        if open_remaining is None:
            todo_payload = list_goal_todos(
                registry_path=registry_path,
                goal_id=goal_id,
                role="agent",
                status="open",
                agent_id=agent_id,
                include_acceptance=False,
            )
            open_remaining = len([t for t in todo_payload.get("todos") or [] if isinstance(t, dict)])
        return run_goal_checkpoint_ratchet(
            runtime_root=runtime_root,
            workspace_dir=workspace_dir,
            goal_id=goal_id,
            node_id=resolved_node,
            authoritative=profiles_doc.get("authoritative"),  # type: ignore[arg-type]
            proxy=profiles_doc.get("proxy"),
            checkpoint_id=checkpoint_id,
            candidate_ref=candidate_ref,
            todo_id=todo_id,
            verification_passed=getattr(args, "verification_passed", None),
            authoritative_value=authoritative_value,
            repeat_authoritative_values=repeat_authoritative_values,
            proxy_value=proxy_value,
            token_cost=token_cost,
            mechanism_family=mechanism_family,
            summary=summary,
            eval_cmd=eval_cmd,
            eval_timeout_seconds=eval_timeout_seconds,
            open_todos_remaining=open_remaining,
            is_terminal_boundary=getattr(args, "terminal_boundary", None),
            min_stall_steps=min_stall_steps,
            theoretical_bound=ratchet_theoretical_bound,
            calibration_repeats=profiles_doc.get("calibration_repeats"),
            fork_on_verification_failure=getattr(args, "fork_on_verification_failure", None),
            fork_on_incumbent_regression=getattr(args, "fork_on_incumbent_regression", None),
            execute=bool(getattr(args, "execute", False)),
        )
    raise ValueError(f"unsupported stateful explore planning command: {cmd}")
