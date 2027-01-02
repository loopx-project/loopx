from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from typing import Any

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "DREAMING_PROPOSAL_DECISIONS": ("..dreaming", "DREAMING_PROPOSAL_DECISIONS"),
    "build_dreaming_dry_run_proposal": ("..dreaming", "build_dreaming_dry_run_proposal"),
    "list_dreaming_suggestions": ("..dreaming", "list_dreaming_suggestions"),
    "propose_dreaming_suggestions": ("..dreaming", "propose_dreaming_suggestions"),
    "record_dreaming_proposal_decision": (
        "..dreaming",
        "record_dreaming_proposal_decision",
    ),
    "render_dreaming_markdown": ("..dreaming", "render_dreaming_markdown"),
    "collect_history": ("..history", "collect_history"),
    "load_registry": ("..history", "load_registry"),
    "resolve_runtime_root": ("..paths", "resolve_runtime_root"),
    "validate_goal_id_path_segment": ("..paths", "validate_goal_id_path_segment"),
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


def register_dreaming_commands(
    subparsers: argparse._SubParsersAction,
    add_subcommand_format: Callable[[argparse.ArgumentParser], None],
) -> None:
    dreaming_parser = subparsers.add_parser(
        "dreaming",
        help="Build local-only advisory dreaming proposals from compact project history.",
    )
    dreaming_sub = dreaming_parser.add_subparsers(dest="dreaming_command", required=True)

    dry_run_parser = dreaming_sub.add_parser(
        "dry-run",
        help="Preview a dreaming proposal without writing project truth or runtime history.",
    )
    add_subcommand_format(dry_run_parser)
    dry_run_parser.add_argument("--goal-id", required=True, help="Goal id whose recent compact history to inspect.")
    dry_run_parser.add_argument(
        "--limit",
        type=int,
        default=20,
        help="Recent compact non-neutral runs to inspect. Defaults to 20; capped at 50.",
    )

    list_parser = dreaming_sub.add_parser("list", help="Inspect the unified Dreaming & SuggestionProposal queue for a Goal.")
    add_subcommand_format(list_parser)
    list_parser.add_argument("--goal-id", required=True, help="Goal id whose suggestion queue to inspect.")

    propose_parser = dreaming_sub.add_parser("propose", help="Promote a Dreaming exploration proposal or candidate into the Goal suggestion queue.")
    add_subcommand_format(propose_parser)
    propose_parser.add_argument("--goal-id", required=True, help="Goal id that receives the advisory suggestion card.")
    propose_parser.add_argument("--limit", type=int, default=20, help="Recent compact non-neutral runs to inspect.")
    propose_parser.add_argument("--proposal-json", help="Optional JSON object or array of SuggestionProposal candidates.")
    propose_parser.add_argument("--dry-run", action="store_true", help="Preview proposal insertion without writing disk.")
    propose_parser.add_argument("--no-global-sync", action="store_true", help="Skip syncing projection into global registry.")

    decide_parser = dreaming_sub.add_parser(
        "decide",
        help="Record an explicit operator/controller decision for a recorded dreaming proposal.",
    )
    add_subcommand_format(decide_parser)
    decide_parser.add_argument("--goal-id", required=True, help="Goal id that owns the dreaming proposal.")
    decide_parser.add_argument(
        "--proposal-id",
        required=True,
        help="Recorded dreaming proposal id to approve, defer, or reject.",
    )
    decide_parser.add_argument(
        "--decision",
        required=True,
        choices=sorted(_resolve("DREAMING_PROPOSAL_DECISIONS")),
        help="Decision to apply to the recorded dreaming proposal.",
    )
    decide_parser.add_argument(
        "--reason-summary",
        required=True,
        help="Public-safe compact reason for the decision.",
    )
    decide_parser.add_argument(
        "--todo-text",
        help="Agent Todo text to create when approving the proposal.",
    )
    decide_parser.add_argument(
        "--claimed-by",
        help="Optional registered agent id to claim the approved follow-up todo.",
    )
    decide_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview the decision without appending runtime history or mutating active state.",
    )
    decide_parser.add_argument(
        "--no-global-sync",
        action="store_true",
        help="Do not sync the project registry projection into the global registry after writing.",
    )


def handle_dreaming_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    output_format: FormatSelector,
    print_payload: PrintPayload,
) -> int:
    selected_format = output_format(args)
    try:
        if args.dreaming_command == "dry-run":
            safe_goal_id = _resolve("validate_goal_id_path_segment")(args.goal_id)
            registry = _resolve("load_registry")(registry_path)
            runtime_root = _resolve("resolve_runtime_root")(
                registry,
                runtime_root_arg,
                registry_path=registry_path,
            )
            history_payload = _resolve("collect_history")(
                registry_path=registry_path,
                runtime_root=runtime_root,
                goal_id=safe_goal_id,
                limit=max(1, min(int(args.limit), 50)),
                include_runtime_goals=False,
            )
            payload = _resolve("build_dreaming_dry_run_proposal")(
                history_payload,
                goal_id=safe_goal_id,
                limit=args.limit,
            )
        elif args.dreaming_command == "list":
            payload = _resolve("list_dreaming_suggestions")(
                registry_path=registry_path,
                runtime_root_override=runtime_root_arg,
                goal_id=args.goal_id,
            )
        elif args.dreaming_command == "propose":
            raw_candidates: list[dict[str, Any]] | None = None
            if args.proposal_json:
                decoded = json.loads(args.proposal_json)
                if isinstance(decoded, dict):
                    raw_candidates = [decoded]
                elif isinstance(decoded, list) and all(isinstance(x, dict) for x in decoded):
                    raw_candidates = list(decoded)
                else:
                    raise ValueError("--proposal-json must decode to a JSON object or array of objects")
            payload = _resolve("propose_dreaming_suggestions")(
                registry_path=registry_path,
                runtime_root_override=runtime_root_arg,
                goal_id=args.goal_id,
                candidates=raw_candidates,
                limit=args.limit,
                dry_run=bool(args.dry_run),
                sync_global=not bool(args.no_global_sync),
            )
        elif args.dreaming_command == "decide":
            payload = _resolve("record_dreaming_proposal_decision")(
                registry_path=registry_path,
                runtime_root_override=runtime_root_arg,
                goal_id=args.goal_id,
                proposal_id=args.proposal_id,
                decision=args.decision,
                reason_summary=args.reason_summary,
                todo_text=args.todo_text,
                claimed_by=args.claimed_by,
                dry_run=bool(args.dry_run),
                sync_global=not bool(args.no_global_sync),
            )
        else:
            raise ValueError(f"unsupported dreaming command: {args.dreaming_command}")
    except Exception as exc:
        payload = {
            "ok": False,
            "goal_id": getattr(args, "goal_id", None),
            "dry_run": bool(getattr(args, "dry_run", True)),
            "error": str(exc),
            "side_effects": {
                "project_files_mutated": False,
                "active_state_mutated": False,
                "runtime_history_appended": False,
                "quota_spent": False,
            },
        }
    print_payload(payload, selected_format, _resolve("render_dreaming_markdown"))
    return 0 if payload.get("ok") else 1
