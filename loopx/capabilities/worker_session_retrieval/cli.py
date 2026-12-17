"""Preview-first CLI transport for `worker-session-retrieval` (v0)."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping
import json
from pathlib import Path
from typing import Any

from .contract import (
    WORKER_SESSION_DEFAULT_LOCATE_LIMIT,
    WORKER_SESSION_DEFAULT_READ_SLICE_CHARS,
    WORKER_SESSION_DEFAULT_SEARCH_LIMIT,
    WORKER_SESSION_DEFAULT_TIMELINE_LIMIT,
    WORKER_SESSION_MAX_CHARS_PER_ITEM,
    WORKER_SESSION_RETRIEVAL_PACKET_SCHEMA_VERSION,
    SessionRetrievalOperation,
    WorkerSessionScope,
)
from .handles import ScopeMembershipSnapshot
from .provider import (
    FixtureSessionRetrievalProvider,
    execute_worker_session_retrieval,
)

WORKER_SESSION_MAX_FIXTURE_BYTES = 16 * 1024 * 1024

AddFormat = Callable[[argparse.ArgumentParser], None]
FormatSelector = Callable[..., str]
PrintPayload = Callable[[dict[str, Any], str, Callable[[dict[str, Any]], str]], Any]

_SUBCOMMAND_TO_OPERATION: dict[str, SessionRetrievalOperation] = {
    "locate": SessionRetrievalOperation.LOCATE,
    "timeline": SessionRetrievalOperation.TIMELINE,
    "search": SessionRetrievalOperation.SEARCH,
    "read-slice": SessionRetrievalOperation.READ_SLICE,
}


def _add_common_scope_arguments(
    parser: argparse.ArgumentParser,
    add_subcommand_format: AddFormat,
) -> None:
    add_subcommand_format(parser)
    parser.add_argument("--goal-id", help="Authoritative Goal scope identifier.")
    parser.add_argument(
        "--unit-scope-id",
        help="Explicit unit scope identifier when operating in a single-unit non-Goal context.",
    )
    parser.add_argument(
        "--caller-agent-id",
        help="Authorized caller identity (controller, coordinator, supervisor, peer, or operator).",
    )
    parser.add_argument("--target-agent-id", help="Target worker or peer agent identifier.")
    parser.add_argument(
        "--binding-ref",
        help="Opaque work-binding handle returned by `locate --execute`.",
    )
    parser.add_argument("--session-ref", help="Opaque public-safe worker session handle.")
    parser.add_argument(
        "--session-generation",
        help="Session generation marker distinguishing worker session restarts/handovers.",
    )
    parser.add_argument("--request-id", help="Linked collaboration request identifier.")
    parser.add_argument(
        "--request-revision",
        type=int,
        help="Collaboration request revision number.",
    )
    parser.add_argument("--turn-id", help="Linked governed LoopX Turn identifier.")
    parser.add_argument("--attempt-id", help="Execution attempt identifier.")
    parser.add_argument("--todo-id", help="Linked LoopX Todo identifier.")
    parser.add_argument(
        "--fixture-json",
        help="Optional deterministic `worker_session_retrieval_fixture_v0` snapshot path.",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=2.0,
        help="Bounded read deadline in seconds (default 2.0).",
    )
    parser.add_argument(
        "--receipt-only",
        action="store_true",
        help="Emit only the public-safe content-free `worker_session_retrieval_receipt_v0`.",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Execute the scoped read-only provider query (default is preview with zero provider calls).",
    )


def register_worker_session_retrieval_commands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    add_subcommand_format: AddFormat,
) -> None:
    parser = subparsers.add_parser(
        "worker-session-retrieval",
        help="Preview or pull bounded, redacted slices from a scoped worker session (default-off, read-only).",
    )
    commands = parser.add_subparsers(
        dest="worker_session_retrieval_command",
        required=True,
    )

    locate = commands.add_parser(
        "locate",
        help="Discover verified work bindings, session generation, and coverage before reading bodies.",
    )
    _add_common_scope_arguments(locate, add_subcommand_format)
    locate.add_argument(
        "--limit",
        type=int,
        default=WORKER_SESSION_DEFAULT_LOCATE_LIMIT,
        help=f"Maximum candidate bindings to return (default {WORKER_SESSION_DEFAULT_LOCATE_LIMIT}).",
    )

    timeline = commands.add_parser(
        "timeline",
        help="Inspect compact turn/event skeleton for a locate-verified binding.",
    )
    _add_common_scope_arguments(timeline, add_subcommand_format)
    timeline.add_argument(
        "--limit",
        type=int,
        default=WORKER_SESSION_DEFAULT_TIMELINE_LIMIT,
        help=f"Maximum timeline items to return (default {WORKER_SESSION_DEFAULT_TIMELINE_LIMIT}).",
    )
    timeline.add_argument("--cursor", help="Binding-fenced continuation cursor.")
    timeline.add_argument("--since", help="Optional lower ISO-8601 timestamp filter.")
    timeline.add_argument("--until", help="Optional upper ISO-8601 timestamp filter.")

    search = commands.add_parser(
        "search",
        help="Search bounded, redacted snippets within a locate-verified worker binding.",
    )
    _add_common_scope_arguments(search, add_subcommand_format)
    search.add_argument("--query", default="", help="Literal diagnostic search text.")
    search.add_argument(
        "--event-kind",
        dest="event_kinds",
        action="append",
        default=[],
        help="Optional closed `SessionEventKind` filter (repeatable).",
    )
    search.add_argument(
        "--limit",
        type=int,
        default=WORKER_SESSION_DEFAULT_SEARCH_LIMIT,
        help=f"Maximum search hits to return (default {WORKER_SESSION_DEFAULT_SEARCH_LIMIT}).",
    )
    search.add_argument(
        "--max-chars-per-hit",
        type=int,
        default=WORKER_SESSION_MAX_CHARS_PER_ITEM,
        help=f"Per-hit character cap (default/max {WORKER_SESSION_MAX_CHARS_PER_ITEM}).",
    )

    read_slice = commands.add_parser(
        "read-slice",
        help="Read one bounded, deterministically paged character window from a located event.",
    )
    _add_common_scope_arguments(read_slice, add_subcommand_format)
    read_slice.add_argument("--event-ref", help="Opaque event reference from timeline or search.")
    read_slice.add_argument(
        "--offset",
        type=int,
        default=None,
        help="Zero-based character offset within the redacted event body.",
    )
    read_slice.add_argument("--cursor", help="Binding-fenced continuation cursor.")
    read_slice.add_argument(
        "--max-chars",
        type=int,
        default=WORKER_SESSION_DEFAULT_READ_SLICE_CHARS,
        help=f"Maximum slice characters (default {WORKER_SESSION_DEFAULT_READ_SLICE_CHARS}, cap 8000).",
    )


def render_worker_session_retrieval_markdown(payload: dict[str, Any]) -> str:
    raw_receipt = payload.get("receipt")
    receipt: Mapping[str, Any] = raw_receipt if isinstance(raw_receipt, Mapping) else payload
    lines = [
        f"# Worker Session Retrieval (`{payload.get('operation') or receipt.get('operation') or 'unknown'}`)",
        "",
        f"- ok: `{payload.get('ok')}`",
    ]
    for key in (
        "status",
        "reason_code",
        "provider_id",
        "source_class",
        "coverage_state",
        "goal_id",
        "caller_agent_id",
        "result_count",
        "truncated",
        "provider_call_count",
    ):
        value = receipt.get(key) if isinstance(receipt, Mapping) else None
        if value is None and key in payload:
            value = payload.get(key)
        if value is not None:
            lines.append(f"- {key}: `{value}`")
    if payload.get("error"):
        lines.append(f"- error: {payload['error']}")
    return "\n".join(lines) + "\n"


def _load_fixture_provider(raw_fixture_path: str) -> FixtureSessionRetrievalProvider:
    if not raw_fixture_path.strip() or "\x00" in raw_fixture_path:
        raise ValueError("--fixture-json must be a non-empty file path")
    try:
        expanded = Path(raw_fixture_path).expanduser()
        with expanded.open("rb") as handle:
            raw = handle.read(WORKER_SESSION_MAX_FIXTURE_BYTES + 1)
    except (OSError, RuntimeError) as exc:
        raise ValueError("fixture snapshot file could not be read") from exc
    if len(raw) > WORKER_SESSION_MAX_FIXTURE_BYTES:
        raise ValueError("fixture snapshot exceeds 16 MiB limit")
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError("fixture snapshot must be valid UTF-8 JSON") from exc
    return FixtureSessionRetrievalProvider(parsed)


def _load_explicit_registry_dict(
    registry_path: Path | None,
    *,
    registry_was_configured: bool,
) -> Mapping[str, Any] | None:
    if not registry_was_configured or registry_path is None:
        return None
    from ...control_plane.projects.registry_codec import load_project_registry

    try:
        loaded = load_project_registry(registry_path)
    except (OSError, ValueError) as exc:
        raise ValueError("configured --registry could not be read") from exc
    return loaded if isinstance(loaded, Mapping) else None


def handle_worker_session_retrieval_command(
    args: argparse.Namespace,
    *,
    output_format: FormatSelector,
    print_payload: PrintPayload,
    registry_path: Path | None = None,
    registry_was_configured: bool = False,
) -> int | None:
    if getattr(args, "command", None) != "worker-session-retrieval":
        return None

    subcommand = str(getattr(args, "worker_session_retrieval_command", "") or "")
    operation = _SUBCOMMAND_TO_OPERATION.get(subcommand)
    if operation is None:
        raise ValueError(f"unsupported worker-session-retrieval operation `{subcommand}`")

    try:
        if args.timeout_seconds <= 0 or args.timeout_seconds > 30.0:
            raise ValueError("--timeout-seconds must be in (0, 30]")
        provider: FixtureSessionRetrievalProvider | None = None
        if getattr(args, "fixture_json", None) is not None:
            provider = _load_fixture_provider(str(args.fixture_json))
        registry_dict = _load_explicit_registry_dict(
            registry_path,
            registry_was_configured=registry_was_configured,
        )
        membership: ScopeMembershipSnapshot | None = None
        if provider is not None:
            membership = provider.membership_snapshot(registry=registry_dict)
        elif registry_dict is not None:
            membership = ScopeMembershipSnapshot.from_registry_and_bindings(registry=registry_dict)

        scope = WorkerSessionScope(
            goal_id=getattr(args, "goal_id", None),
            unit_scope_id=getattr(args, "unit_scope_id", None),
            caller_agent_id=getattr(args, "caller_agent_id", None) or "",
            target_agent_id=getattr(args, "target_agent_id", None),
            binding_ref=getattr(args, "binding_ref", None),
            session_ref=getattr(args, "session_ref", None),
            session_generation=getattr(args, "session_generation", None),
            request_id=getattr(args, "request_id", None),
            request_revision=getattr(args, "request_revision", None),
            turn_id=getattr(args, "turn_id", None),
            attempt_id=getattr(args, "attempt_id", None),
            todo_id=getattr(args, "todo_id", None),
        )

        result = execute_worker_session_retrieval(
            operation=operation,
            scope=scope,
            execute=bool(getattr(args, "execute", False)),
            provider=provider,
            membership=membership,
            query=str(getattr(args, "query", "") or ""),
            event_kinds=tuple(getattr(args, "event_kinds", ()) or ()),
            event_ref=getattr(args, "event_ref", None),
            offset=getattr(args, "offset", None),
            cursor=getattr(args, "cursor", None),
            since=getattr(args, "since", None),
            until=getattr(args, "until", None),
            limit=getattr(args, "limit", None),
            max_chars=getattr(args, "max_chars", None),
            max_chars_per_hit=getattr(args, "max_chars_per_hit", None),
            timeout_seconds=float(args.timeout_seconds),
        )
    except (TypeError, ValueError) as exc:
        error_payload: dict[str, Any] = {
            "schema_version": WORKER_SESSION_RETRIEVAL_PACKET_SCHEMA_VERSION,
            "ok": False,
            "operation": operation.value,
            "status": "invalid_request",
            "error": str(exc),
            "provider_call_count": 0,
        }
        print_payload(error_payload, output_format(args), render_worker_session_retrieval_markdown)
        return 2

    payload = (
        result.public_packet()
        if bool(getattr(args, "receipt_only", False))
        else result.to_packet(include_context=True)
    )
    print_payload(payload, output_format(args), render_worker_session_retrieval_markdown)
    return 0 if result.ok else 1
