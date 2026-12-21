from __future__ import annotations

import argparse
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from typing import Any

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "LocalCoordinationAuthorityUnavailable": (
        "..control_plane.coordination.local_authority",
        "LocalCoordinationAuthorityUnavailable",
    ),
    "QuotaIdentityPreconditionError": (
        "..control_plane.quota.error_codes",
        "QuotaIdentityPreconditionError",
    ),
    "collect_doctor": ("..doctor", "collect_doctor"),
    "build_quota_should_run": ("..quota", "build_quota_should_run"),
    "build_ready_score_report": ("..ready_score", "build_ready_score_report"),
    "render_ready_score_markdown": ("..ready_score", "render_ready_score_markdown"),
    "select_ready_score_goal_id": ("..ready_score", "select_ready_score_goal_id"),
    "collect_status": ("..status", "collect_status"),
}


def _resolve(name: str) -> Any:
    if name in globals():
        return globals()[name]
    module_name, attr_name = _LAZY_IMPORTS[name]
    return getattr(import_module(module_name, __package__), attr_name)


def __getattr__(name: str) -> Any:
    if name in _LAZY_IMPORTS:
        return _resolve(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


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
    doctor_payload = _resolve("collect_doctor")()
    limit = max(0, args.limit)
    # Readiness gaps that `status` and `quota should-run` report as typed failures
    # are scored here too, instead of aborting the whole report with a traceback.
    selected_goal_id = args.goal_id
    collect_status = _resolve("collect_status")
    local_authority_unavailable = _resolve("LocalCoordinationAuthorityUnavailable")
    try:
        status_payload = collect_status(
            registry_path=registry_path,
            runtime_root_override=runtime_root_arg,
            limit=limit,
            goal_id=args.goal_id,
        )
        selected_goal_id = _resolve("select_ready_score_goal_id")(
            status_payload, args.goal_id
        )
        if selected_goal_id and not args.goal_id:
            status_payload = collect_status(
                registry_path=registry_path,
                runtime_root_override=runtime_root_arg,
                limit=limit,
                goal_id=selected_goal_id,
            )
    except local_authority_unavailable as exc:
        status_payload = {"ok": False, "error": str(exc)}
    quota_payload = None
    if selected_goal_id and status_payload.get("ok") is not False:
        quota_identity_error = _resolve("QuotaIdentityPreconditionError")
        try:
            quota_payload = _resolve("build_quota_should_run")(
                status_payload,
                goal_id=selected_goal_id,
                agent_id=args.agent_id,
            )
        except quota_identity_error as exc:
            quota_payload = {
                "ok": False,
                "should_run": False,
                "decision": "skip",
                "state": "blocked_health",
                "reason": str(exc),
                "recommended_action": exc.recommended_action,
            }
    payload = _resolve("build_ready_score_report")(
        doctor_payload=doctor_payload,
        status_payload=status_payload,
        quota_payload=quota_payload,
        goal_id=selected_goal_id,
        agent_id=args.agent_id,
    )
    print_payload(payload, output_format(args), _resolve("render_ready_score_markdown"))
    return 0 if payload.get("ok") else 1
