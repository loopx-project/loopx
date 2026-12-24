from __future__ import annotations

import argparse
from importlib import import_module
import math
from collections.abc import Callable, Collection
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "EffectRuntimeRemoteError": ("loopx.control_plane.effect_runtime", "EffectRuntimeRemoteError"),
    "EffectRuntimeStartupError": ("loopx.control_plane.effect_runtime", "EffectRuntimeStartupError"),
    "DecisionEvidenceRecords": (f"{__package__}.assembler", "DecisionEvidenceRecords"),
    "build_decision_context_architecture_packet": (
        f"{__package__}.architecture",
        "build_decision_context_architecture_packet",
    ),
    "render_source_freshness_markdown": (
        f"{__package__}.freshness",
        "render_source_freshness_markdown",
    ),
    "expand_decision_context_path": (f"{__package__}.profile", "expand_decision_context_path"),
    "read_bounded_json_object": (f"{__package__}.profile", "read_bounded_json_object"),
    "resolve_decision_context_activation": (
        f"{__package__}.profile",
        "resolve_decision_context_activation",
    ),
    "load_private_pending_decision_settlement": (
        f"{__package__}.private_state",
        "load_private_pending_decision_settlement",
    ),
    "write_private_pending_decision_settlement": (
        f"{__package__}.private_state",
        "write_private_pending_decision_settlement",
    ),
    "settle_profile_decision_review": (
        f"{__package__}.review_settlement",
        "settle_profile_decision_review",
    ),
    "assemble_profile_decision_evidence": (
        f"{__package__}.runtime",
        "assemble_profile_decision_evidence",
    ),
    "decision_evidence_records_from_mapping": (
        f"{__package__}.runtime",
        "decision_evidence_records_from_mapping",
    ),
    "recall_profile_decision_context": (
        f"{__package__}.runtime",
        "recall_profile_decision_context",
    ),
    "build_decision_source_manifest": (f"{__package__}.sources", "build_decision_source_manifest"),
}


def _lazy(name: str) -> Any:
    if name in globals():
        return globals()[name]
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    return getattr(import_module(module_name), attr_name)


def __getattr__(name: str) -> Any:
    return _lazy(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))

PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]
FormatSelector = Callable[..., str]
AddFormat = Callable[[argparse.ArgumentParser], None]


def _load_json_mapping(path: str, *, label: str) -> dict[str, object]:
    return _lazy("read_bounded_json_object")(path, label=label)


def _require_text(value: object, *, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError(f"{label} must be a non-empty string")
    return value.strip()


def _optional_text(value: object, *, label: str) -> str | None:
    if value is None:
        return None
    return _require_text(value, label=label)


def _optional_positive_timeout(value: object) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError("--timeout-seconds must be a positive finite number")
    return float(value)


def _optional_positive_int(value: object, *, label: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{label} must be a positive integer")
    return value


def _collection_size(value: object) -> int:
    if isinstance(value, Collection) and not isinstance(value, (str, bytes)):
        return len(value)
    return 0


def _render(payload: dict[str, object]) -> str:
    render_source_freshness_markdown = _lazy("render_source_freshness_markdown")

    capability = payload.get("capability")
    capability_id = (
        capability.get("capability_id")
        if isinstance(capability, dict)
        else "decision_context"
    )
    assembly = payload.get("assembly")
    freshness = payload.get("source_freshness") or (
        assembly.get("source_freshness") if isinstance(assembly, dict) else None
    )
    return "\n".join(
        [
            "# Decision Context",
            "",
            f"- status: `{payload.get('status')}`",
            f"- capability_id: `{capability_id}`",
            f"- packet_schemas: `{_collection_size(payload.get('packet_schemas'))}`",
            f"- source_schemas: `{_collection_size(payload.get('source_schemas'))}`",
            f"- source_count: `{payload.get('source_count', 0)}`",
            *(
                [f"- error: `{payload['error']}`"]
                if payload.get("error") is not None
                else []
            ),
            "",
            *(
                render_source_freshness_markdown(freshness)
                if isinstance(freshness, dict)
                else []
            ),
        ]
    )


def register_decision_context_commands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    add_subcommand_format: AddFormat,
) -> None:
    parser = subparsers.add_parser(
        "decision-context",
        help="Inspect the provider-neutral decision evidence and outcome contract.",
    )
    commands = parser.add_subparsers(dest="decision_context_command", required=True)
    for name in ("capture-diagnose", "capture-recovery"):
        recovery = commands.add_parser(
            name, help="Diagnose or explicitly recover one private capture source."
        )
        add_subcommand_format(recovery)
        for field in (
            "goal-id",
            "agent-id",
            "profile",
            "spool",
            "cursor-state",
            "source-id",
        ):
            recovery.add_argument("--" + field, required=True)
        if name == "capture-diagnose":
            recovery.add_argument(
                "--probe",
                action="store_true",
                help="Exact-read transiently to check replay; never settle.",
            )
        else:
            recovery.add_argument(
                "--action", choices=("hold", "restart", "rollback"), required=True
            )
            recovery.add_argument("--expected-token")
            recovery.add_argument(
                "--recovery-id", help="Applied receipt id to roll back."
            )
            recovery.add_argument("--execute", action="store_true")
    for name in ("capture", "capture-status", "prepare-captured"):
        capture = commands.add_parser(
            name, help="Operate the opt-in private source-reference spool."
        )
        add_subcommand_format(capture)
        capture.add_argument("--goal-id", required=True)
        capture.add_argument("--agent-id", required=True)
        capture.add_argument(
            "--profile",
            required=name != "capture-status",
            help="Private local profile (optional for capture-status when a hook binding is active).",
        )
        capture.add_argument(
            "--spool",
            required=name != "capture-status",
            help="Private SQLite spool (optional for capture-status when a hook binding is active).",
        )
        capture.add_argument("--cursor-state")
        if name == "capture":
            capture.add_argument("--execute", action="store_true")
        if name == "prepare-captured":
            capture.add_argument("--batch-id", type=int, required=True)
            capture.add_argument("--decision-id", required=True)
            capture.add_argument("--rebase-json", required=True)
            capture.add_argument("--pending-settlement", required=True)
            capture.add_argument("--execute", action="store_true")
    from .turn_start_hook import register_decision_context_hook_commands

    register_decision_context_hook_commands(commands, add_subcommand_format)
    architecture = commands.add_parser(
        "architecture",
        help="Render the default-off Stage-0 Decision Context contract.",
    )
    add_subcommand_format(architecture)
    status = commands.add_parser(
        "inspect-profile",
        help="Inspect a default-off goal profile without provider access.",
    )
    add_subcommand_format(status)
    status.add_argument("--goal-id", required=True)
    status.add_argument("--agent-id", required=True)
    status.add_argument(
        "--profile",
        help="Private local profile. Omit it to prove the default-off route or inspect a bound hook profile.",
    )

    manifest = commands.add_parser(
        "source-manifest",
        help="Project an enabled private source profile into a public-safe manifest.",
    )
    add_subcommand_format(manifest)
    manifest.add_argument("--goal-id", required=True)
    manifest.add_argument("--agent-id", required=True)
    manifest.add_argument(
        "--profile",
        help="Private local profile (optional when an active hook binding exists).",
    )
    manifest.add_argument(
        "--observed-at",
        help="Optional timezone-aware ISO-8601 time for a reproducible manifest.",
    )
    prepare = commands.add_parser(
        "prepare-evidence",
        help=(
            "Run bounded source scans and exact reads without applying private "
            "cursor proposals."
        ),
    )
    add_subcommand_format(prepare)
    prepare.add_argument("--goal-id", required=True)
    prepare.add_argument("--agent-id", required=True)
    prepare.add_argument(
        "--profile",
        help="Private local profile (optional when an active hook binding exists).",
    )
    prepare.add_argument("--decision-id", required=True)
    prepare.add_argument(
        "--cursor-state",
        help="Optional private JSON object mapping source ids to opaque cursors.",
    )
    prepare.add_argument(
        "--source-id",
        action="append",
        help=(
            "Explicit enabled source to scan. Repeat to include on-demand "
            "sources; omit to scan automatic sources only."
        ),
    )
    prepare.add_argument(
        "--observed-at",
        help="Optional timezone-aware ISO-8601 assembly time.",
    )
    prepare.add_argument(
        "--before",
        help="Optional timezone-aware upper bound for source changes.",
    )
    prepare.add_argument(
        "--timeout-seconds",
        type=float,
        help="Optional bounded provider timeout override.",
    )
    recall = commands.add_parser(
        "recall-context",
        help=(
            "Read one transient advisory scope without profile mutation, source "
            "scans, cursors, or settlement."
        ),
    )
    add_subcommand_format(recall)
    recall.add_argument("--goal-id", required=True)
    recall.add_argument("--agent-id", required=True)
    recall.add_argument(
        "--profile",
        help="Private local profile (optional when an active hook binding exists).",
    )
    recall.add_argument("--context-scope-ref", required=True)
    recall.add_argument("--query", required=True)
    recall.add_argument("--query-summary", required=True)
    recall.add_argument("--max-results", type=int)
    recall.add_argument("--timeout-seconds", type=float)
    recall.add_argument("--observed-at")
    prepare_review = commands.add_parser(
        "prepare-review",
        help=(
            "Validate a domain semantic rebase and optionally persist one private "
            "pending settlement without applying active cursors."
        ),
    )
    add_subcommand_format(prepare_review)
    prepare_review.add_argument("--goal-id", required=True)
    prepare_review.add_argument("--agent-id", required=True)
    prepare_review.add_argument("--profile", required=True)
    prepare_review.add_argument("--decision-id", required=True)
    prepare_review.add_argument("--rebase-json", required=True)
    prepare_review.add_argument("--pending-settlement", required=True)
    prepare_review.add_argument("--cursor-state")
    prepare_review.add_argument("--source-id", action="append")
    prepare_review.add_argument("--observed-at")
    prepare_review.add_argument("--before")
    prepare_review.add_argument("--timeout-seconds", type=float)
    prepare_review.add_argument(
        "--execute",
        action="store_true",
        help="Write the private pending settlement; active cursors stay unchanged.",
    )

    settle_review = commands.add_parser(
        "settle-review",
        help=(
            "Validate a user-gate decision or evidence-only review, append "
            "validated writeback, and CAS-commit private cursors."
        ),
    )
    add_subcommand_format(settle_review)
    settle_review.add_argument("--goal-id", required=True)
    settle_review.add_argument("--agent-id", required=True)
    settle_review.add_argument("--profile", required=True)
    settle_review.add_argument("--cursor-state", required=True)
    settle_review.add_argument("--pending-settlement", required=True)
    settle_review.add_argument("--event-log", required=True)
    settle_review.add_argument("--proposal-json")
    settle_review.add_argument("--source-event-id")
    settle_review.add_argument(
        "--disposition",
        choices=("no_change", "observed"),
        help=(
            "Evidence-only review: observed records new facts without action "
            "authority; no_change requires explicit no-change proof. Omit for "
            "a user-gate decision, whose disposition is read from its event."
        ),
    )
    settle_review.add_argument("--actor-ref", required=True)
    settle_review.add_argument("--reason-code", required=True)
    settle_review.add_argument("--summary", required=True)
    settle_review.add_argument(
        "--execute",
        action="store_true",
        help="Append settlement evidence and apply the private cursor CAS.",
    )


def _bound_locators_for_args(
    args: argparse.Namespace,
    *,
    registry_path: Path | None,
    runtime_root: Path | None,
) -> dict[str, object] | None:
    goal_id = str(getattr(args, "goal_id", None) or "").strip()
    agent_id = str(getattr(args, "agent_id", None) or "").strip()
    if not goal_id or not agent_id:
        return None
    from .turn_start_hook import resolve_bound_decision_context_locators

    return resolve_bound_decision_context_locators(
        registry_path=registry_path,
        runtime_root=runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
    )


def _resolved_profile_path(
    args: argparse.Namespace,
    *,
    bound: dict[str, object] | None,
    required: bool,
) -> Path | None:
    expand_decision_context_path = _lazy("expand_decision_context_path")

    raw = getattr(args, "profile", None)
    if raw is not None:
        return expand_decision_context_path(raw, label="--profile")
    if bound and str(bound.get("profile_path") or "").strip():
        return expand_decision_context_path(
            str(bound["profile_path"]), label="bound profile_path"
        )
    if required:
        raise ValueError(
            "--profile is required when no active Decision Context hook binding exists"
        )
    return None


def _dispatch_decision_context_command(
    args: argparse.Namespace,
    *,
    runtime_root: Path | None,
    registry_path: Path | None,
) -> dict[str, object]:
    build_decision_context_architecture_packet = _lazy("build_decision_context_architecture_packet")
    DecisionEvidenceRecords = _lazy("DecisionEvidenceRecords")
    load_private_pending_decision_settlement = _lazy("load_private_pending_decision_settlement")
    write_private_pending_decision_settlement = _lazy("write_private_pending_decision_settlement")
    expand_decision_context_path = _lazy("expand_decision_context_path")
    resolve_decision_context_activation = _lazy("resolve_decision_context_activation")
    settle_profile_decision_review = _lazy("settle_profile_decision_review")
    assemble_profile_decision_evidence = _lazy("assemble_profile_decision_evidence")
    decision_evidence_records_from_mapping = _lazy("decision_evidence_records_from_mapping")
    recall_profile_decision_context = _lazy("recall_profile_decision_context")
    build_decision_source_manifest = _lazy("build_decision_source_manifest")

    if args.decision_context_command == "architecture":
        return build_decision_context_architecture_packet()

    goal_id = _require_text(getattr(args, "goal_id", None), label="--goal-id")
    agent_id = _require_text(getattr(args, "agent_id", None), label="--agent-id")
    bound = _bound_locators_for_args(
        args,
        registry_path=registry_path,
        runtime_root=runtime_root,
    )
    if args.decision_context_command in {"capture-diagnose", "capture-recovery"}:
        from .capture_recovery import diagnose_capture_source, recover_capture_source

        rec_profile = expand_decision_context_path(args.profile, label="--profile")
        rec_spool = expand_decision_context_path(args.spool, label="--spool")
        rec_cursor = expand_decision_context_path(
            args.cursor_state, label="--cursor-state"
        )
        rec_source_id = _require_text(args.source_id, label="--source-id")
        if args.decision_context_command == "capture-diagnose":
            return diagnose_capture_source(
                goal_id=goal_id,
                agent_id=agent_id,
                profile_path=rec_profile,
                spool_path=rec_spool,
                cursor_path=rec_cursor,
                source_id=rec_source_id,
                probe=args.probe,
            )
        return recover_capture_source(
            goal_id=goal_id,
            agent_id=agent_id,
            profile_path=rec_profile,
            spool_path=rec_spool,
            cursor_path=rec_cursor,
            source_id=rec_source_id,
            action=args.action,
            execute=args.execute,
            expected_token=_optional_text(
                args.expected_token, label="--expected-token"
            ),
            recovery_id=_optional_text(args.recovery_id, label="--recovery-id"),
        )
    if args.decision_context_command in {
        "capture",
        "capture-status",
        "prepare-captured",
    }:
        from .capture import (
            assemble_captured_decision_evidence,
            capture_profile_sources,
        )

        profile_path = _resolved_profile_path(args, bound=bound, required=True)
        assert profile_path is not None
        raw_spool = getattr(args, "spool", None)
        if raw_spool is not None:
            spool_path = expand_decision_context_path(raw_spool, label="--spool")
        elif bound and str(bound.get("spool_path") or "").strip():
            spool_path = expand_decision_context_path(
                str(bound["spool_path"]), label="bound spool_path"
            )
        else:
            raise ValueError(
                "--spool is required when no active hook spool binding exists"
            )
        raw_cursor = getattr(args, "cursor_state", None)
        if raw_cursor is not None:
            cursor_path: Path | None = expand_decision_context_path(
                raw_cursor, label="--cursor-state"
            )
        elif (
            bound
            and raw_spool is None
            and getattr(args, "profile", None) is None
            and str(bound.get("cursor_state_path") or "").strip()
        ):
            cursor_path = expand_decision_context_path(
                str(bound["cursor_state_path"]), label="bound cursor_state_path"
            )
        else:
            cursor_path = None
        if args.decision_context_command == "prepare-captured":
            batch_id = _optional_positive_int(args.batch_id, label="--batch-id")
            assert batch_id is not None
            decision_id = _require_text(args.decision_id, label="--decision-id")
            pending_settlement = expand_decision_context_path(
                args.pending_settlement, label="--pending-settlement"
            )
            records = decision_evidence_records_from_mapping(
                _load_json_mapping(args.rebase_json, label="rebase JSON")
            )
            captured_assembly = assemble_captured_decision_evidence(
                goal_id=goal_id,
                agent_id=agent_id,
                profile_path=profile_path,
                spool_path=spool_path,
                cursor_path=cursor_path,
                batch_id=batch_id,
                decision_id=decision_id,
                rebase=lambda _collection: records,
            )
            if args.execute:
                write_private_pending_decision_settlement(
                    pending_settlement, captured_assembly
                )
            return {
                "assembly": captured_assembly.public_packet(),
                "pending_settlement_written": args.execute,
                "cursor_state_mutated": False,
            }
        return capture_profile_sources(
            goal_id=goal_id,
            agent_id=agent_id,
            profile_path=profile_path,
            spool_path=spool_path,
            cursor_path=cursor_path,
            execute=bool(getattr(args, "execute", False)),
            health_runtime_root=runtime_root,
        )
    if args.decision_context_command == "recall-context":
        profile_path = _resolved_profile_path(args, bound=bound, required=True)
        observed_at = (
            _optional_text(getattr(args, "observed_at", None), label="--observed-at")
            or datetime.now(timezone.utc).isoformat()
        )
        return recall_profile_decision_context(
            goal_id=goal_id,
            agent_id=agent_id,
            profile_path=profile_path,
            context_scope_ref=_require_text(
                args.context_scope_ref, label="--context-scope-ref"
            ),
            query=_require_text(args.query, label="--query"),
            query_summary=_require_text(args.query_summary, label="--query-summary"),
            observed_at=observed_at,
            max_results=_optional_positive_int(args.max_results, label="--max-results"),
            timeout_seconds=_optional_positive_timeout(args.timeout_seconds),
            runtime_root=runtime_root,
        )
    if args.decision_context_command in {"prepare-evidence", "prepare-review"}:
        now = datetime.now(timezone.utc).isoformat()
        observed_at = (
            _optional_text(getattr(args, "observed_at", None), label="--observed-at")
            or now
        )
        before = (
            _optional_text(getattr(args, "before", None), label="--before")
            or observed_at
        )
        prepare_review = args.decision_context_command == "prepare-review"
        decision_id = _require_text(args.decision_id, label="--decision-id")
        profile_path = _resolved_profile_path(
            args,
            bound=None if prepare_review else bound,
            required=True,
        )
        raw_cursor = getattr(args, "cursor_state", None)
        if raw_cursor is not None:
            cursor_path = expand_decision_context_path(
                raw_cursor, label="--cursor-state"
            )
        elif (
            not prepare_review
            and bound
            and getattr(args, "profile", None) is None
            and str(bound.get("cursor_state_path") or "").strip()
        ):
            cursor_path = expand_decision_context_path(
                str(bound["cursor_state_path"]), label="bound cursor_state_path"
            )
        else:
            cursor_path = None
        raw_source_ids = getattr(args, "source_id", None)
        source_ids = (
            tuple(_require_text(item, label="--source-id") for item in raw_source_ids)
            if raw_source_ids is not None
            else None
        )
        timeout_seconds = _optional_positive_timeout(
            getattr(args, "timeout_seconds", None)
        )
        pending_settlement_path = (
            expand_decision_context_path(
                args.pending_settlement, label="--pending-settlement"
            )
            if prepare_review
            else None
        )
        records = (
            decision_evidence_records_from_mapping(
                _load_json_mapping(args.rebase_json, label="rebase JSON")
            )
            if prepare_review
            else DecisionEvidenceRecords()
        )
        activation, assembly = assemble_profile_decision_evidence(
            goal_id=goal_id,
            agent_id=agent_id,
            profile_path=profile_path,
            decision_id=decision_id,
            observed_at=observed_at,
            before=before,
            cursor_path=cursor_path,
            source_ids=source_ids,
            rebase=lambda _collection: records,
            timeout_seconds=timeout_seconds,
            runtime_root=runtime_root,
        )
        settlement_required = bool(assembly is not None and assembly.proposed_cursors)
        pending_written = False
        if (
            prepare_review
            and settlement_required
            and bool(args.execute)
            and pending_settlement_path is not None
            and assembly is not None
        ):
            write_private_pending_decision_settlement(
                pending_settlement_path,
                assembly,
            )
            pending_written = True
        return activation | {
            "assembly": assembly.public_packet() if assembly is not None else None,
            "semantic_rebase_performed": prepare_review,
            "validated_writeback_required": (
                settlement_required if prepare_review else assembly is not None
            ),
            "cursor_commit_allowed": False,
            "cursor_state_mutated": False,
            "pending_settlement_written": pending_written,
        }
    if args.decision_context_command == "settle-review":
        profile_path = expand_decision_context_path(args.profile, label="--profile")
        cursor_path = expand_decision_context_path(
            args.cursor_state, label="--cursor-state"
        )
        pending_settlement = expand_decision_context_path(
            args.pending_settlement, label="--pending-settlement"
        )
        event_log_path = expand_decision_context_path(
            args.event_log, label="--event-log"
        )
        actor_ref = _require_text(args.actor_ref, label="--actor-ref")
        reason_code = _require_text(args.reason_code, label="--reason-code")
        summary = _require_text(args.summary, label="--summary")
        source_event_id = _optional_text(
            args.source_event_id, label="--source-event-id"
        )
        proposal = (
            _load_json_mapping(args.proposal_json, label="proposal JSON")
            if args.proposal_json is not None
            else None
        )
        assembly = load_private_pending_decision_settlement(pending_settlement)
        return settle_profile_decision_review(
            goal_id=goal_id,
            agent_id=agent_id,
            profile_path=profile_path,
            cursor_path=cursor_path,
            assembly=assembly,
            lifecycle_event_log_path=event_log_path,
            actor_ref=actor_ref,
            reason_code=reason_code,
            summary=summary,
            disposition=args.disposition,
            proposal=proposal,
            source_event_id=source_event_id,
            execute=bool(args.execute),
        )
    if args.decision_context_command in {"inspect-profile", "source-manifest"}:
        profile_path = _resolved_profile_path(
            args,
            bound=bound,
            required=args.decision_context_command == "source-manifest",
        )
        manifest_observed_at = (
            _optional_text(getattr(args, "observed_at", None), label="--observed-at")
            if args.decision_context_command == "source-manifest"
            else None
        )
        status, profile = resolve_decision_context_activation(
            goal_id=goal_id,
            agent_id=agent_id,
            profile_path=profile_path,
        )
        if args.decision_context_command == "inspect-profile":
            return status
        return status | {
            "source_manifest": (
                build_decision_source_manifest(
                    goal_id=goal_id,
                    observed_at=(
                        manifest_observed_at or datetime.now(timezone.utc).isoformat()
                    ),
                    sources=profile.sources,
                )
                if status["available"] and profile is not None
                else None
            )
        }
    raise ValueError("decision-context requires a supported subcommand")


def handle_decision_context_command(
    args: argparse.Namespace,
    *,
    runtime_root: Path | None,
    registry_path: Path | None = None,
    output_format: FormatSelector,
    print_payload: PrintPayload,
) -> int | None:
    if args.command != "decision-context":
        return None
    EffectRuntimeRemoteError = _lazy("EffectRuntimeRemoteError")
    EffectRuntimeStartupError = _lazy("EffectRuntimeStartupError")

    if args.decision_context_command == "hook":
        from .turn_start_hook import (
            handle_decision_context_hook,
            render_decision_context_hook,
        )

        try:
            if registry_path is None or runtime_root is None:
                raise ValueError(
                    "decision-context hook requires registry and runtime_root"
                )
            payload = handle_decision_context_hook(
                args,
                registry_path=registry_path,
                runtime_root=runtime_root,
            )
        except (
            ValueError,
            TypeError,
            OSError,
            EffectRuntimeRemoteError,
            EffectRuntimeStartupError,
        ) as exc:
            payload = {
                "ok": False,
                "schema_version": "decision_context_hook_error_v0",
                "status": "invalid_request",
                "error": str(exc),
            }
            print_payload(payload, output_format(args), render_decision_context_hook)
            return 2
        print_payload(payload, output_format(args), render_decision_context_hook)
        return 0 if payload.get("ok") else 2

    try:
        payload = _dispatch_decision_context_command(
            args,
            runtime_root=runtime_root,
            registry_path=registry_path,
        )
    except (
        ValueError,
        TypeError,
        OSError,
        EffectRuntimeRemoteError,
        EffectRuntimeStartupError,
    ) as exc:
        payload = {
            "ok": False,
            "status": "invalid_request",
            "error": str(exc),
        }
        print_payload(payload, output_format(args), _render)
        return 2
    print_payload(payload, output_format(args), _render)
    return 0
