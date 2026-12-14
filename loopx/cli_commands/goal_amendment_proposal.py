"""CLI surface for governed goal amendment proposal submission and readback.

``loopx goal-amendment-proposal`` (alias: ``loopx amendment-proposal``) is
the Stage 2 production consumer of RFC shared-goal-alignment-and-governed-
amendment-v0: it submits one ``goal_amendment_proposal_v0`` payload through
the admission adapter and reads the retained append-only journal back.
Submission is proposal-only — admission has zero canonical effect; the
journal lives under ``runtime/goals/<goal_id>/amendment-proposals/``.
The causal replan obligation inventory is never a CLI input: admission
derives it on the spot from the authoritative quota run-history projection
under ``runtime/goals/<goal_id>/runs/``.

Submit and readback share one selector precedence (see
``_resolve_goal_routing``): the CLI-resolved registry (``--registry`` /
``LOOPX_REGISTRY`` / default) is authoritative for both modes and
``--project`` never replaces it with a project-local registry — two
registries can register the same Goal over different runtime roots, and a
readback that swapped registries would report another runtime's journal
even though the submit succeeded. The runtime root follows the same
registry: ``--runtime-root`` wins, else the registry's
``common_runtime_root``.
"""

from __future__ import annotations

import argparse
import json
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ..agent_registry import registered_agent_ids_for_goal
from ..control_plane.goals.goal_frontier import (
    autonomous_replan_is_required,
    select_autonomous_replan_obligation,
)
from ..control_plane.status.autonomous_replan_projection import (
    derive_open_replan_obligation_inventory,
    open_replan_obligation_inventory,
)
from ..control_plane.todos.contract import normalize_todo_claimed_by
from ..control_plane.todos.path_resolution import resolve_todo_state_path
from ..history import load_registry
from ..paths import registry_project_root
from ..presentation.markdown import markdown_scalar
from ..registry import find_registry_goal
from ..runtime import validate_goal_id_path_segment
from .shared_goal_alignment import call_shared_goal_governance

DEFAULT_REGISTRY_RELATIVE_PATH = Path(".loopx") / "registry.json"


def _require_registered_goal(
    registry_payload: dict[str, Any],
    *,
    goal_id: str,
) -> dict[str, Any]:
    goal = find_registry_goal(registry_payload, goal_id)
    if goal is None:
        raise ValueError(f"goal is not registered: {goal_id}")
    return goal


def read_goal_amendment_proposal_journal(
    *,
    runtime_root: Path,
    goal_id: str,
) -> list[dict[str, Any]]:
    """Read retained Stage 2 proposal admission rows in append order."""
    safe_goal_id = validate_goal_id_path_segment(goal_id)
    rows = call_shared_goal_governance(
        "goal.amendment_proposal.journal",
        {"runtime_root": str(runtime_root), "goal_id": safe_goal_id},
        goal_id=safe_goal_id,
        result_key="rows",
    )
    return [dict(row) for row in rows]


def admit_goal_amendment_proposal(
    *,
    proposal: Mapping[str, Any],
    project: Path,
    registry_path: Path | None = None,
    runtime_root: Path | None = None,
) -> dict[str, Any]:
    """Validate and durably retain one Stage 2 amendment proposal via TypeScript."""
    if not isinstance(proposal, Mapping):
        raise TypeError("proposal must be a goal_amendment_proposal_v0 object")
    proposal_goal_id_raw = str(proposal.get("goal_id") or "").strip()
    if not proposal_goal_id_raw:
        raise ValueError("proposal.goal_id must be a non-empty registered goal id")
    proposal_goal_id = validate_goal_id_path_segment(proposal_goal_id_raw)
    proposer_agent_id = normalize_todo_claimed_by(proposal.get("proposer_agent_id"))
    if not proposer_agent_id:
        raise ValueError("proposal.proposer_agent_id must be a public-safe agent id")

    effective_registry_path = (
        registry_path
        if registry_path is not None
        else project / DEFAULT_REGISTRY_RELATIVE_PATH
    )
    try:
        registry_payload = load_registry(effective_registry_path)
    except (OSError, ValueError):
        raise ValueError(
            f"goal registry is unreadable: {effective_registry_path}"
        ) from None

    effective_runtime_root = (
        _anchor_runtime_root(
            runtime_root,
            registry_path=effective_registry_path,
            field="runtime_root",
        )
        if runtime_root is not None
        else _runtime_root_from_registry(
            registry_payload,
            registry_path=effective_registry_path,
        )
    )
    if effective_runtime_root is None:
        raise ValueError(
            "proposal admission requires a runtime root "
            "(registry common_runtime_root or an explicit runtime_root)"
        )
    goal = _require_registered_goal(registry_payload, goal_id=proposal_goal_id)
    derived_status_item = derive_open_replan_obligation_inventory(
        runtime_root=effective_runtime_root,
        goal_id=proposal_goal_id,
        goal=goal,
        state_text="",
        registry_path=effective_registry_path,
    )
    open_replan_obligations = open_replan_obligation_inventory(
        goal_id=proposal_goal_id,
        registered_agents=registered_agent_ids_for_goal(goal),
        status_item=derived_status_item,
    )
    replan_obligation = select_autonomous_replan_obligation(
        derived_status_item,
        None,
        agent_id=proposer_agent_id,
    )
    payload: dict[str, Any] = {
        "proposal": dict(proposal),
        "project": str(project),
        "registry_path": str(effective_registry_path),
        "runtime_root": str(effective_runtime_root),
        "open_replan_obligations": open_replan_obligations,
        "open_lane_replan_obligation_required": autonomous_replan_is_required(
            replan_obligation
        ),
    }
    return dict(
        call_shared_goal_governance(
            "goal.amendment_proposal.submit",
            payload,
            goal_id=proposal_goal_id,
            result_key="admission",
        )
    )

PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]


def _read_json_object(path_text: str, label: str) -> dict[str, object]:
    path = Path(path_text).expanduser()
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise TypeError(f"{label} must contain a JSON object")
    return payload


def render_goal_amendment_proposal_markdown(
    payload: dict[str, object],
) -> str:
    lines = [
        "# LoopX Goal Amendment Proposal",
        "",
        f"- ok: `{payload.get('ok')}`",
    ]
    if payload.get("goal_id"):
        lines.append(f"- goal_id: `{payload.get('goal_id')}`")
    if payload.get("error"):
        lines.append(f"- error: {payload.get('error')}")
        return "\n".join(lines)
    if payload.get("schema_version") == "goal_amendment_result_v0":
        lines.extend([f"- status: `{payload.get('status')}`",
            f"- execution authority granted: `{payload.get('execution_authority_granted')}`"])
        for field in ("reason", "canonical_effect", "goal_revision", "todo_id", "replan_settlement", "peer_adoption"):
            if field in payload:
                lines.append(f"- {field}: `{payload[field]}`")
        intent = payload.get("intent")
        if isinstance(intent, dict):
            root = intent.get("root_intent") or {}
            lines.extend([f"- Goal revision: `{intent.get('goal_revision')}`",
                f"- Objective: {markdown_scalar(root.get('objective'))}"])
            for field in ("non_goals", "acceptance", "stop_conditions", "terminal_conditions"):
                lines.append(f"- {field}: {markdown_scalar(root.get(field))}")
            policy = intent.get("policy") or {}
            lines.append("- Templates: " + ", ".join(markdown_scalar(row.get("id")) for row in policy.get("templates", [])))
        readiness = payload.get("mutation_readiness")
        if isinstance(readiness, dict):
            lines.append(f"- Mutation readiness: {markdown_scalar(readiness.get('code') or readiness.get('kind'))}")
        return "\n".join(lines)
    if "rows" in payload:
        rows = payload.get("rows")
        if isinstance(rows, list):
            lines.append(f"- count: {payload.get('count', len(rows))}")
            for row in rows:
                if isinstance(row, dict):
                    lines.append(
                        f"- `{row.get('proposal_id')}` admission=`{row.get('admission')}`"
                        f" sequence={row.get('journal_append_sequence')}"
                    )
        return "\n".join(lines)
    if payload.get("proposer_agent_id"):
        lines.append(f"- proposer_agent_id: `{payload.get('proposer_agent_id')}`")
    if payload.get("amendment_class"):
        lines.append(f"- amendment_class: `{payload.get('amendment_class')}`")
    lines.append(f"- admission: `{payload.get('admission')}`")
    lines.append(f"- canonical_effect: `{payload.get('canonical_effect')}`")
    admission_facts = payload.get("admission_facts")
    if isinstance(admission_facts, list) and admission_facts:
        lines.append("- admission_facts:")
        for fact in admission_facts:
            lines.append(f"  - `{fact}`")
    if payload.get("proposal_digest"):
        lines.append(f"- proposal_digest: `{payload.get('proposal_digest')}`")
    if payload.get("replan_obligation_id"):
        lines.append(f"- replan_obligation_id: `{payload.get('replan_obligation_id')}`")
    if payload.get("journal_append_sequence") is not None:
        lines.append(
            f"- journal_append_sequence: {payload.get('journal_append_sequence')}"
        )
    return "\n".join(lines)


def register_goal_amendment_proposal_command(
    subparsers: argparse._SubParsersAction,
    add_subcommand_format: Callable[[argparse.ArgumentParser], None],
) -> None:
    parser = subparsers.add_parser(
        "goal-amendment-proposal",
        aliases=["amendment-proposal"],
        help=(
            "Submit one governed goal amendment proposal for admission "
            "(zero canonical effect) or read the retained proposal journal."
        ),
    )
    add_subcommand_format(parser)
    parser.add_argument(
        "--proposal-json",
        help=(
            "Path to a goal_amendment_proposal_v0 JSON object to submit "
            "(submit mode; mutually exclusive with --list). The causal "
            "replan obligation inventory is derived from the quota "
            "run-history projection at submit time; it cannot be injected."
        ),
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help=(
            "Read back every retained proposal admission row of one goal "
            "(readback mode; requires --goal-id)."
        ),
    )
    parser.add_argument(
        "--goal-id",
        help=(
            "Registered Goal id. Required with --list; in submit mode it "
            "must match proposal.goal_id when given."
        ),
    )
    parser.add_argument("--governed", metavar="OPERATION",
        help="Operate the exact-lifetime canonical amendment owner; legacy submission remains unchanged.")
    parser.add_argument("--goal-instance-id", help="Exact source-owned Goal lifetime for --governed.")
    parser.add_argument("--agent-id", help="Registered peer actor; root configuration is a trusted-owner operation.")
    parser.add_argument("--request-json", help="Bounded operation parameters; cannot replace source-owned facts.")
    parser.add_argument("--operation-id", help="Stable mutation id; reuse it after a lost response.")
    parser.add_argument("--execute", action="store_true", help="Commit an explicit governed mutation; default is a read-only preview.")
    parser.add_argument(
        "--project",
        help=(
            "Project directory containing the goal or active state. "
            "Defaults to the registry goal repository. Never selects the "
            "registry: the explicit --registry (or its resolved default) "
            "stays authoritative for both submit and --list, so the same "
            "selectors always read back what they submitted."
        ),
    )


def handle_goal_amendment_proposal_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    output_format: Callable[..., str],
    print_payload: PrintPayload,
) -> int | None:
    if args.command not in {"goal-amendment-proposal", "amendment-proposal"}:
        return None
    goal_id: str | None = getattr(args, "goal_id", None)
    try:
        runtime_root = (
            _anchor_runtime_root(
                runtime_root_arg,
                registry_path=registry_path,
                field="--runtime-root",
            )
            if runtime_root_arg is not None
            else None
        )
        raw_governed = getattr(args, "governed", None)
        if raw_governed is not None:
            from ..control_plane.goals.goal_amendment_runtime import execute_goal_amendment

            operation = _require_non_blank_str(raw_governed, flag="--governed")
            if args.list or args.proposal_json is not None or args.project is not None:
                raise ValueError("--governed cannot replace legacy submit/list/project routing")
            if goal_id is None or not goal_id.strip() or args.goal_instance_id is None or not args.goal_instance_id.strip():
                raise ValueError("--governed requires --goal-id and --goal-instance-id")
            safe_goal_id = validate_goal_id_path_segment(goal_id)
            safe_instance_id = _require_non_blank_str(args.goal_instance_id, flag="--goal-instance-id")
            actor_agent_id = (
                _require_non_blank_str(args.agent_id, flag="--agent-id")
                if args.agent_id is not None
                else None
            )
            parameters: dict[str, Any] = {}
            if args.request_json is not None:
                request_json_path = _require_non_blank_str(args.request_json, flag="--request-json")
                with Path(request_json_path).expanduser().open("rb") as stream:
                    raw = stream.read(256 * 1024 + 1)
                if len(raw) > 256 * 1024:
                    raise ValueError("amendment request exceeds the complete 256 KiB limit")
                parameters = json.loads(raw)
                if not isinstance(parameters, dict):
                    raise ValueError("amendment request must be an object")
            if args.operation_id is not None:
                operation_id = _require_non_blank_str(args.operation_id, flag="--operation-id")
                if "operation_id" in parameters:
                    raise ValueError("supply operation_id once")
                parameters["operation_id"] = operation_id
            payload = execute_goal_amendment(
                registry_path=registry_path,
                goal_id=safe_goal_id,
                goal_instance_id=safe_instance_id,
                operation=operation,
                actor_agent_id=actor_agent_id,
                parameters=parameters,
                runtime_root=runtime_root,
                execute=args.execute,
            )
            accepted = payload.get("ok") is True
            print_payload(payload, output_format(args), render_goal_amendment_proposal_markdown)
            return 0 if accepted else 1
        if any(
            getattr(args, name, None) is not None and getattr(args, name, None) is not False
            for name in ("goal_instance_id", "agent_id", "request_json", "operation_id", "execute")
        ):
            raise ValueError("governed-operation flags require --governed")
        if args.list:
            if getattr(args, "project", None) is not None:
                _require_non_blank_str(args.project, flag="--project")
            payload = _handle_list(
                goal_id=goal_id,
                registry_path=registry_path,
                runtime_root=runtime_root,
            )
        else:
            payload = _handle_submit(
                args,
                goal_id=goal_id,
                registry_path=registry_path,
                runtime_root=runtime_root,
            )
        payload = {"ok": True, **payload}
        exit_code = 0
    except Exception as exc:
        payload = {
            "ok": False,
            "goal_id": goal_id,
            "error": str(exc),
        }
        exit_code = 1

    print_payload(payload, output_format(args), render_goal_amendment_proposal_markdown)
    return exit_code


def _require_non_blank_str(raw: str, *, flag: str) -> str:
    value = raw.strip()
    if not value:
        raise ValueError(f"{flag} must not be blank")
    return value


def _anchor_runtime_root(
    raw: Path | str,
    *,
    registry_path: Path,
    field: str,
) -> Path:
    if isinstance(raw, Path):
        text = os.fspath(raw)
    elif isinstance(raw, str):
        text = raw
    else:
        raise ValueError(f"{field} must be a non-empty string path")
    stripped = text.strip()
    if not stripped:
        raise ValueError(f"{field} must not be blank")
    candidate = Path(stripped).expanduser()
    if not candidate.is_absolute():
        candidate = registry_project_root(registry_path) / candidate
    return candidate.resolve()


def _resolve_project(
    args: argparse.Namespace,
    *,
    goal_id: str | None,
    registry_path: Path,
) -> Path:
    raw_project = getattr(args, "project", None)
    if raw_project is not None:
        return Path(_require_non_blank_str(raw_project, flag="--project")).expanduser()
    if goal_id:
        resolved_project, _ = resolve_todo_state_path(
            registry_path=registry_path,
            goal_id=goal_id,
            require_existing=False,
        )
        if resolved_project is None:
            raise ValueError(
                "goal project is not configured in the registry; pass --project"
            )
        return resolved_project
    return Path.cwd()


def _runtime_root_from_registry(
    registry_payload: dict[str, object],
    *,
    registry_path: Path,
) -> Path | None:
    raw = registry_payload.get("common_runtime_root")
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("registry common_runtime_root must be a string path")
    if not raw.strip():
        raise ValueError("registry common_runtime_root must not be blank")
    return _anchor_runtime_root(
        raw,
        registry_path=registry_path,
        field="registry common_runtime_root",
    )


def _resolve_goal_routing(
    *,
    goal_id: str,
    registry_path: Path,
    runtime_root: Path | None,
) -> tuple[Path, dict[str, object], Path]:
    """Resolve the registry/runtime pair both submit and readback route through.

    One documented selector precedence, shared by ``--proposal-json`` submit
    and ``--list`` readback so the journal a submission lands in is always
    the journal the same selectors read back:

    1. Registry: the CLI-resolved registry path (``--registry``,
       ``LOOPX_REGISTRY``, or the resolved default) is authoritative and is
       never silently replaced by a project-local ``<project>/.loopx/
       registry.json``. Two registries can register the same Goal over
       different runtime roots, so letting ``--project`` swap the registry
       on one path only makes a successful submission unreadable — the
       readback reports another runtime's journal (usually an empty list)
       even though nothing failed. ``--project`` selects the Goal state
       directory for submit, not the registry.
    2. Runtime root: an explicit ``--runtime-root`` wins; otherwise the
       selected registry's ``common_runtime_root``. Relative roots anchor to
       the selected registry's project root before passing to the runtime.

    Raises the same unreadable/invalid-registry and missing-runtime-root
    errors for both modes, before any journal read or write.
    """

    try:
        registry_payload = load_registry(registry_path)
    except (OSError, ValueError):
        raise ValueError(f"goal registry is unreadable: {registry_path}") from None
    _require_registered_goal(registry_payload, goal_id=goal_id)

    effective_runtime_root = (
        _anchor_runtime_root(
            runtime_root,
            registry_path=registry_path,
            field="runtime_root",
        )
        if runtime_root is not None
        else _runtime_root_from_registry(
            registry_payload,
            registry_path=registry_path,
        )
    )
    if effective_runtime_root is None:
        raise ValueError(
            "proposal journal routing requires a runtime root "
            "(--runtime-root or the registry common_runtime_root)"
        )
    return registry_path, registry_payload, effective_runtime_root


def _handle_list(
    *,
    goal_id: str | None,
    registry_path: Path,
    runtime_root: Path | None,
) -> dict[str, object]:
    if goal_id is None or not goal_id.strip():
        raise ValueError("--list requires --goal-id")
    safe_goal_id = validate_goal_id_path_segment(goal_id)

    # Readback routes through the same selector precedence as submit: the
    # explicit registry is authoritative and --project never replaces it.
    _, _, effective_runtime_root = _resolve_goal_routing(
        goal_id=safe_goal_id,
        registry_path=registry_path,
        runtime_root=runtime_root,
    )
    rows = read_goal_amendment_proposal_journal(
        runtime_root=effective_runtime_root,
        goal_id=safe_goal_id,
    )
    return {"goal_id": safe_goal_id, "count": len(rows), "rows": rows}


def _handle_submit(
    args: argparse.Namespace,
    *,
    goal_id: str | None,
    registry_path: Path,
    runtime_root: Path | None,
) -> dict[str, object]:
    raw_proposal_json = getattr(args, "proposal_json", None)
    if raw_proposal_json is None:
        raise ValueError(
            "submit mode requires --proposal-json (or use --list for readback)"
        )
    proposal_json_path = _require_non_blank_str(
        raw_proposal_json,
        flag="--proposal-json",
    )
    proposal = _read_json_object(proposal_json_path, "--proposal-json")
    proposal_goal_id_raw = str(proposal.get("goal_id") or "").strip()
    if not proposal_goal_id_raw:
        raise ValueError("proposal.goal_id must be a non-empty registered goal id")
    proposal_goal_id = validate_goal_id_path_segment(proposal_goal_id_raw)

    if goal_id is not None:
        safe_goal_id = validate_goal_id_path_segment(goal_id)
        if safe_goal_id != proposal_goal_id:
            raise ValueError(
                f"--goal-id ({goal_id}) must match proposal.goal_id "
                f"({proposal_goal_id}) when both are given"
            )
    project = _resolve_project(
        args,
        goal_id=proposal_goal_id,
        registry_path=registry_path,
    )
    # Submit routes through the same selector precedence as readback (see
    # _resolve_goal_routing): the explicit registry wins for both, so the
    # journal this append lands in is exactly the one --list reads back.
    effective_registry_path, _, effective_runtime_root = _resolve_goal_routing(
        goal_id=proposal_goal_id,
        registry_path=registry_path,
        runtime_root=runtime_root,
    )
    record = admit_goal_amendment_proposal(
        proposal=proposal,
        project=project,
        registry_path=effective_registry_path,
        runtime_root=effective_runtime_root,
    )
    return dict(record)
