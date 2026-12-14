from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path

from ..control_plane.coordination.local_authority import LocalCoordinationAuthorityUnavailable
from ..control_plane.quota.error_codes import QuotaIdentityPreconditionError
from ..doctor import collect_doctor
from ..quota import build_quota_should_run
from ..ready_score import (
    build_ready_score_report,
    render_ready_score_markdown,
    scoped_contract_failed_goal_ids,
    select_ready_score_goal_id,
)
from ..status import collect_status


PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]
FormatSelector = Callable[..., str]
AddFormat = Callable[[argparse.ArgumentParser], None]


def register_ready_score_command(
    subparsers: argparse._SubParsersAction,
    add_subcommand_format: AddFormat,
) -> None:
    parser = subparsers.add_parser(
        "ready-score",
        help="Render a read-only LoopX readiness score from doctor/status/quota signals.",
        description=(
            "Render a read-only LoopX readiness score from doctor/status/quota "
            "signals without writing state, README files, or badges."
        ),
    )
    add_subcommand_format(parser)
    parser.add_argument("--goal-id", help="Goal id to score. Defaults to the first attention item.")
    parser.add_argument(
        "--agent-id",
        help="Registered agent id for identity-scoped quota and scheduler readiness.",
    )
    parser.add_argument("--limit", type=int, default=5)


def handle_ready_score_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    output_format: FormatSelector,
    print_payload: PrintPayload,
) -> int | None:
    if args.command != "ready-score":
        return None
    doctor_payload = collect_doctor()
    limit = max(0, args.limit)
    # Readiness gaps that `status` and `quota should-run` report as typed failures
    # are scored here too, instead of aborting the whole report with a traceback.
    selected_goal_id = args.goal_id
    unhealthy_registered_goal_count = 0
    try:
        status_payload = collect_status(
            registry_path=registry_path,
            runtime_root_override=runtime_root_arg,
            limit=limit,
            goal_id=args.goal_id,
        )
        failed_goal_ids = (
            scoped_contract_failed_goal_ids(status_payload)
            if not args.goal_id
            else set()
        )
        selected_goal_id = select_ready_score_goal_id(status_payload, args.goal_id)
        if selected_goal_id and not args.goal_id:
            status_payload = collect_status(
                registry_path=registry_path,
                runtime_root_override=runtime_root_arg,
                limit=limit,
                goal_id=selected_goal_id,
            )
            unhealthy_registered_goal_count = len(
                failed_goal_ids - {selected_goal_id}
            )
    except LocalCoordinationAuthorityUnavailable as exc:
        status_payload = {"ok": False, "error": str(exc)}
    quota_payload = None
    if selected_goal_id and status_payload.get("ok") is not False:
        try:
            quota_payload = build_quota_should_run(
                status_payload,
                goal_id=selected_goal_id,
                agent_id=args.agent_id,
            )
        except QuotaIdentityPreconditionError as exc:
            quota_payload = {
                "ok": False,
                "should_run": False,
                "decision": "skip",
                "state": "blocked_health",
                "reason": str(exc),
                "recommended_action": exc.recommended_action,
            }
    payload = build_ready_score_report(
        doctor_payload=doctor_payload,
        status_payload=status_payload,
        quota_payload=quota_payload,
        goal_id=selected_goal_id,
        agent_id=args.agent_id,
        unhealthy_registered_goal_count=unhealthy_registered_goal_count,
    )
    print_payload(payload, output_format(args), render_ready_score_markdown)
    return 0 if payload.get("ok") else 1
