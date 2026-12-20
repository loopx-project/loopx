from __future__ import annotations

import argparse
import codecs
import json
import math
import stat
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

MAX_INPUT_BYTES = 16 * 1024 * 1024


def _optional_issue_fix_content_ops_cli() -> Any | None:
    try:
        from ..issue_fix import content_ops_cli
    except ModuleNotFoundError as exc:
        if exc.name == "loopx.capabilities.issue_fix.content_ops_cli":
            return None
        raise
    return content_ops_cli


def _input_byte_limit(text: str) -> int:
    # An explicit, positive byte count; there is no unbounded setting.
    if not text.isdecimal() or int(text) < 1:
        raise argparse.ArgumentTypeError(f"must be a positive whole number of bytes, got {text!r}")
    return int(text)


def _add_input_limit(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--max-input-bytes",
        type=_input_byte_limit,
        default=MAX_INPUT_BYTES,
        help=(
            "Refuse JSON read from stdin ('-') larger than this many bytes before "
            f"parsing (default {MAX_INPUT_BYTES}). Bounds input size, not process memory."
        ),
    )


def _read_stdin_text(limit: int, label: str) -> str:
    # Read through the text stream so stdin keeps its decoding, but charge each
    # chunk by its encoded size: one character can take up to four bytes. One
    # incremental encoder spans all chunks, so a BOM is charged only once.
    encoding = getattr(sys.stdin, "encoding", None) or "utf-8"
    errors = getattr(sys.stdin, "errors", None) or "surrogatepass"
    encoder = codecs.getincrementalencoder(encoding)(errors)
    chunks: list[str] = []
    consumed = 0
    while consumed <= limit:
        chunk = sys.stdin.read(max(1, (limit + 1 - consumed) // 4))
        if not chunk:
            consumed += len(encoder.encode("", final=True))
            break
        chunks.append(chunk)
        consumed += len(encoder.encode(chunk))
    if consumed > limit:
        raise ValueError(f"{label} exceeds the {limit}-byte limit")
    return "".join(chunks)


PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]
FormatSelector = Callable[..., str]
AddFormat = Callable[[argparse.ArgumentParser], None]


def _require_non_blank(value: object, *, flag: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError(f"{flag} must be non-empty text without NUL")
    return value


def _expand_cli_path(path_text: str, *, flag: str) -> Path:
    if not isinstance(path_text, str) or not path_text.strip() or "\0" in path_text:
        raise ValueError(f"{flag} must be a non-empty file path without NUL")
    try:
        return Path(path_text).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"invalid {flag}: could not expand user home directory") from exc


def _check_path_ancestors(target: Path, *, flag: str) -> None:
    for parent in target.parents:
        try:
            parent_lstat = parent.lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as exc:
            raise ValueError(f"{flag} parent path is not accessible") from exc
        if stat.S_ISLNK(parent_lstat.st_mode):
            try:
                parent_stat = parent.stat()
            except FileNotFoundError as exc:
                raise ValueError(f"{flag} has a broken symlink parent") from exc
            except NotADirectoryError as exc:
                raise ValueError(f"{flag} has a non-directory parent") from exc
            except OSError as exc:
                raise ValueError(f"{flag} parent path could not be resolved") from exc
            if not stat.S_ISDIR(parent_stat.st_mode):
                raise ValueError(f"{flag} has a non-directory parent")
        elif not stat.S_ISDIR(parent_lstat.st_mode):
            raise ValueError(f"{flag} has a non-directory parent")


def _resolve_existing_file(path_text: str, *, flag: str) -> Path:
    target = _expand_cli_path(path_text, flag=flag)
    _check_path_ancestors(target, flag=flag)
    try:
        lstat_res = target.lstat()
    except FileNotFoundError as exc:
        raise ValueError(f"{flag} does not exist") from exc
    except NotADirectoryError as exc:
        raise ValueError(f"{flag} has a non-directory parent") from exc
    except OSError as exc:
        raise ValueError(f"{flag} is not accessible") from exc
    if stat.S_ISLNK(lstat_res.st_mode):
        try:
            target_stat = target.stat()
        except FileNotFoundError as exc:
            raise ValueError(f"{flag} is a broken symlink") from exc
        except NotADirectoryError as exc:
            raise ValueError(f"{flag} has a non-directory parent") from exc
        except OSError as exc:
            raise ValueError(f"{flag} could not be resolved") from exc
    else:
        target_stat = lstat_res
    if stat.S_ISDIR(target_stat.st_mode):
        raise ValueError(f"{flag} must be a file, not a directory")
    if not stat.S_ISREG(target_stat.st_mode):
        raise ValueError(f"{flag} must be a regular file")
    return target


def _resolve_output_file(path_text: str, *, flag: str) -> Path:
    target = _expand_cli_path(path_text, flag=flag)
    _check_path_ancestors(target, flag=flag)
    try:
        lstat_res = target.lstat()
    except FileNotFoundError:
        return target
    except NotADirectoryError as exc:
        raise ValueError(f"{flag} has a non-directory parent") from exc
    except OSError as exc:
        raise ValueError(f"{flag} is not accessible") from exc
    if stat.S_ISLNK(lstat_res.st_mode):
        try:
            target_stat = target.stat()
        except FileNotFoundError as exc:
            raise ValueError(f"{flag} is a broken symlink") from exc
        except NotADirectoryError as exc:
            raise ValueError(f"{flag} has a non-directory parent") from exc
        except OSError as exc:
            raise ValueError(f"{flag} could not be resolved") from exc
        if stat.S_ISDIR(target_stat.st_mode):
            raise ValueError(f"{flag} must be a file, not a directory")
    elif stat.S_ISDIR(lstat_res.st_mode):
        raise ValueError(f"{flag} must be a file, not a directory")
    return target


def _load_json_object(path_text: str, limit: int, *, flag: str = "input") -> dict[str, Any]:
    if path_text == "-":
        raw_text = _read_stdin_text(limit, "content-ops stdin JSON input")
        try:
            payload = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{flag} stdin must contain valid JSON") from exc
    else:
        target = _resolve_existing_file(path_text, flag=flag)
        try:
            raw = target.read_bytes()
        except OSError as exc:
            raise ValueError(f"{flag} could not be read") from exc
        try:
            payload = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"{flag} must contain valid UTF-8 JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{flag} must contain a JSON object")
    return payload


def _parse_path_counts(values: list[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for value in values:
        if "=" not in value:
            raise ValueError("--api-path-count must use PATH=COUNT")
        path, raw_count = value.split("=", 1)
        clean_path = path.strip()
        if not clean_path or "\0" in clean_path:
            raise ValueError("--api-path-count must use non-empty PATH=COUNT")
        try:
            count = int(raw_count.strip())
        except ValueError as exc:
            raise ValueError("--api-path-count count must be a non-negative integer") from exc
        if count < 0:
            raise ValueError("--api-path-count count must be a non-negative integer")
        counts[clean_path] = count
    return counts


def _parse_layout_pages(page_values: list[str]) -> list[dict[str, object]]:
    pages: list[dict[str, object]] = []
    for value in page_values:
        parts = value.split(":", 2)
        if len(parts) != 3 or not all(part.strip() for part in parts):
            raise ValueError("--page must use PAGE_ID:ROLE:SUBJECT_ID")
        page_id, role, subject_id = (part.strip() for part in parts)
        pages.append(
            {"page_id": page_id, "role": role, "subject_id": subject_id}
        )
    return pages


def register_content_ops_commands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    add_subcommand_format: AddFormat,
) -> None:
    from .media_cli import register_media_commands
    from .queue_inventory import register_queue_inventory_commands

    content_ops_parser = subparsers.add_parser(
        "content-ops",
        help="Render public-safe creator/content operations preview packets.",
    )
    content_ops_sub = content_ops_parser.add_subparsers(
        dest="content_ops_command",
        required=True,
    )
    register_media_commands(content_ops_sub, add_subcommand_format)
    reference_parser = content_ops_sub.add_parser(
        "reference", help="Search, capture or prepare an attributed outline from a caller-owned private catalog.",
    )
    reference_parser.add_argument("operation", choices=("search", "capture", "draft", "inventory"))
    reference_parser.add_argument("--library-json", required=True)
    reference_parser.add_argument("--input-json", help="Capture or draft request JSON (library is supplied separately).")
    reference_parser.add_argument("--query", default="")
    reference_parser.add_argument("--structure", default="")
    reference_parser.add_argument("--goal-id")
    reference_parser.add_argument("--store-id", help="Existing owner-local material store identity for inventory.")
    reference_parser.add_argument("--observed-at")
    reference_parser.add_argument("--output-json", help="Create a new mode-0600 private result artifact; never overwrite an existing catalog.")
    add_subcommand_format(reference_parser)
    _add_input_limit(reference_parser)
    preview_parser = content_ops_sub.add_parser(
        "preview",
        help="Preview metadata-only connector trials and content-ops projection.",
    )
    add_subcommand_format(preview_parser)
    preview_parser.add_argument(
        "--generated-at",
        default="2026-06-23T00:00:00Z",
        help="Public-safe generated_at timestamp for the synthetic preview fixture.",
    )
    exploration_plan_parser = content_ops_sub.add_parser(
        "exploration-plan",
        help=(
            "Build a fixture-only exploration_plan_v0 packet before connector "
            "source reads."
        ),
    )
    add_subcommand_format(exploration_plan_parser)
    exploration_plan_parser.add_argument(
        "--scenario",
        default="mixed_connector_product_workflow",
        help="Public-safe scenario label for the exploration plan fixture.",
    )
    exploration_plan_parser.add_argument(
        "--generated-at",
        default="2026-06-23T00:00:00Z",
        help="Public-safe generated_at timestamp for the exploration plan.",
    )
    issue_fix_cli = _optional_issue_fix_content_ops_cli()
    if issue_fix_cli is not None:
        issue_fix_cli.register_content_ops_issue_fix_commands(
            content_ops_sub, add_subcommand_format
        )
    observe_parser = content_ops_sub.add_parser(
        "observe-public-handle",
        help="Observe a public platform handle as metadata-only source_item_v0.",
    )
    add_subcommand_format(observe_parser)
    observe_parser.add_argument(
        "--url",
        required=True,
        help="Public https handle URL to observe with a HEAD-only metadata check.",
    )
    observe_parser.add_argument(
        "--source-item-id",
        required=True,
        help="Stable source_item_v0 id to assign to the compact observation.",
    )
    observe_parser.add_argument(
        "--surface",
        default="x_public_feed",
        help="Content-ops surface name for this observation.",
    )
    observe_parser.add_argument(
        "--source-kind",
        default="x_public_profile_handle",
        help="source_item_v0 source_kind to write into the compact record.",
    )
    observe_parser.add_argument(
        "--freshness",
        default="fresh",
        choices=("fresh", "stale", "unknown"),
        help="Freshness value for the generated source_item_v0.",
    )
    observe_parser.add_argument(
        "--terms-note",
        default=None,
        help="Optional public-safe terms/source-boundary note.",
    )
    observe_parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=10.0,
        help="Timeout for the HEAD-only metadata check.",
    )
    observe_parser.add_argument(
        "--no-fetch",
        action="store_true",
        help="Build the metadata-only packet without any external read.",
    )
    private_gate_parser = content_ops_sub.add_parser(
        "project-private-connector-gate",
        help="Project an owner gate before private connector metadata intake.",
    )
    add_subcommand_format(private_gate_parser)
    private_gate_parser.add_argument(
        "--connector-id",
        default="chatlog_alpha_chatview",
        help="Stable connector id for the private metadata-only gate.",
    )
    private_gate_parser.add_argument(
        "--connector-name",
        default="chatlog-alpha/chatview",
        help="Human-readable connector name for the owner gate.",
    )
    private_gate_parser.add_argument(
        "--surface",
        default="wechat_private_archive",
        help="Content-ops surface name for this private connector.",
    )
    private_gate_parser.add_argument(
        "--proposed-source-item-id",
        default="source_wechat_metadata_signal_001",
        help="source_item_v0 id to reserve after owner approval.",
    )
    private_gate_parser.add_argument(
        "--source-kind",
        default="wechat_private_connector_metadata",
        help="source_item_v0 source_kind for the metadata-only placeholder.",
    )
    private_gate_parser.add_argument(
        "--owner-label",
        default="WeChat archive owner",
        help="Public-safe owner label to show in the gate packet.",
    )
    private_gate_parser.add_argument(
        "--freshness",
        default="unknown",
        choices=("fresh", "stale", "unknown"),
        help="Freshness value for the metadata-only placeholder.",
    )
    aggregate_parser = content_ops_sub.add_parser(
        "aggregate-packets",
        help=(
            "Aggregate public source_item packets and private owner_gate packets "
            "into a compact content_ops_surface_v0 projection."
        ),
    )
    add_subcommand_format(aggregate_parser)
    _add_input_limit(aggregate_parser)
    aggregate_parser.add_argument(
        "--public-packet-json",
        action="append",
        default=[],
        help=(
            "Path to a content_ops_public_handle_observation_packet_v0 JSON object. "
            "Repeat for multiple public source packets. Use '-' to read stdin."
        ),
    )
    aggregate_parser.add_argument(
        "--private-gate-packet-json",
        action="append",
        default=[],
        help=(
            "Path to a content_ops_private_connector_gate_packet_v0 JSON object. "
            "Repeat for multiple private connector gates."
        ),
    )
    aggregate_parser.add_argument(
        "--surface-id",
        default="content_ops_connector_packet_aggregation",
        help="Stable surface_id for the generated content_ops_surface_v0.",
    )
    aggregate_parser.add_argument(
        "--generated-at",
        help="Public-safe generated_at timestamp for the aggregate surface (default: current UTC).",
    )
    chatview_parser = content_ops_sub.add_parser(
        "project-chatview-report",
        help=(
            "Project a public-safe ChatView operator card as an "
            "aggregation-compatible private connector gate packet."
        ),
    )
    add_subcommand_format(chatview_parser)
    chatview_parser.add_argument(
        "--channel-count",
        type=int,
        required=True,
        help="Compact channel collection count from the approved ChatView trial.",
    )
    chatview_parser.add_argument(
        "--recent-record-count",
        type=int,
        required=True,
        help="Compact recent record count from the approved ChatView trial.",
    )
    chatview_parser.add_argument(
        "--report-count",
        type=int,
        required=True,
        help="Compact report collection count from the approved ChatView trial.",
    )
    chatview_parser.add_argument(
        "--api-request-count",
        type=int,
        required=True,
        help="Total API request count observed during the approved ChatView trial.",
    )
    chatview_parser.add_argument(
        "--api-path-count",
        action="append",
        default=[],
        help="Normalized ChatView API path class count as PATH=COUNT. Repeatable.",
    )
    chatview_parser.add_argument(
        "--connector-url",
        default="https://chatview.zaynjarvis.com/",
        help="Approved ChatView connector URL; must be public https.",
    )
    chatview_parser.add_argument(
        "--source-item-id",
        default="source_chatview_metadata_signal_001",
        help="source_item_v0 id to reserve for the compact ChatView signal.",
    )
    chatview_parser.add_argument(
        "--owner-label",
        default="ChatView owner",
        help="Public-safe owner label to show in the gate packet.",
    )
    chatview_parser.add_argument(
        "--generated-at",
        help="Public-safe generated_at timestamp for the ChatView report (default: current UTC).",
    )
    walkthrough_parser = content_ops_sub.add_parser(
        "walkthrough-artifact",
        help=(
            "Build a public-safe X/ChatView connector walkthrough artifact "
            "from compact metadata packets and owner gates."
        ),
    )
    add_subcommand_format(walkthrough_parser)
    walkthrough_parser.add_argument(
        "--public-handle-url",
        default="https://x.com/OpenAI",
        help="Public https handle URL to use as the public metadata signal.",
    )
    walkthrough_parser.add_argument(
        "--public-source-item-id",
        default="source_x_public_handle_walkthrough",
        help="source_item_v0 id for the public handle signal.",
    )
    walkthrough_parser.add_argument(
        "--chatview-source-item-id",
        default="source_chatview_metadata_signal_walkthrough",
        help="source_item_v0 id for the compact ChatView signal.",
    )
    walkthrough_parser.add_argument(
        "--channel-count",
        type=int,
        required=True,
        help="Compact ChatView channel count from an approved private preview.",
    )
    walkthrough_parser.add_argument(
        "--recent-record-count",
        type=int,
        required=True,
        help="Compact recent record count from an approved private preview.",
    )
    walkthrough_parser.add_argument(
        "--report-count",
        type=int,
        required=True,
        help="Compact report count from an approved private preview.",
    )
    walkthrough_parser.add_argument(
        "--api-request-count",
        type=int,
        required=True,
        help="Compact API request count from an approved private preview.",
    )
    walkthrough_parser.add_argument(
        "--api-path-count",
        action="append",
        default=[],
        help="Normalized ChatView API path class count as PATH=COUNT. Repeatable.",
    )
    walkthrough_parser.add_argument(
        "--private-preview-item-count",
        type=int,
        default=0,
        help="Number of private preview records the operator inspected locally.",
    )
    walkthrough_parser.add_argument(
        "--theme-signal",
        action="append",
        default=[],
        help="Public-safe operator-curated theme label. Repeatable.",
    )
    walkthrough_parser.add_argument(
        "--generated-at",
        help="Public-safe generated_at timestamp for the walkthrough artifact (default: current UTC).",
    )
    item_create_parser = content_ops_sub.add_parser(
        "item-create",
        help="Create one provider-neutral content_ops_item_v0 without draft bodies.",
    )
    add_subcommand_format(item_create_parser)
    item_create_parser.add_argument("--item-id", required=True)
    item_create_parser.add_argument(
        "--item-kind",
        required=True,
        choices=("article", "post", "profile_update", "reply", "repost"),
    )
    item_create_parser.add_argument("--channel", required=True)
    item_create_parser.add_argument("--content-digest", required=True)
    item_create_parser.add_argument("--content-ref", required=True)
    item_create_parser.add_argument("--source-ref", action="append", default=[])
    item_create_parser.add_argument("--created-at", required=True)
    item_transition_parser = content_ops_sub.add_parser(
        "item-transition",
        help=(
            "Apply one provider-neutral content item event and emit the updated "
            "item plus a compact transition receipt."
        ),
    )
    add_subcommand_format(item_transition_parser)
    _add_input_limit(item_transition_parser)
    item_transition_parser.add_argument(
        "--item-json",
        required=True,
        help="Path to content_ops_item_v0 JSON, or '-' for stdin.",
    )
    item_transition_parser.add_argument(
        "--event-json",
        required=True,
        help="Path to a content item event JSON object.",
    )
    queue_parser = content_ops_sub.add_parser(
        "queue-status",
        help=(
            "Project caller-owned content_ops_item_v0 files into one read-only "
            "managed queue surface."
        ),
    )
    add_subcommand_format(queue_parser)
    _add_input_limit(queue_parser)
    queue_parser.add_argument(
        "--item-json",
        action="append",
        required=True,
        help=(
            "Path to content_ops_item_v0 JSON; repeat in priority order. "
            "Use '-' to read one item from stdin."
        ),
    )
    queue_parser.add_argument(
        "--queue-id",
        default="content_ops_managed_queue",
        help="Stable queue id for the projection.",
    )
    queue_parser.add_argument(
        "--generated-at",
        default="2026-08-10T00:00:00Z",
        help="Public-safe generated_at timestamp for the queue projection.",
    )
    template_list_parser = content_ops_sub.add_parser(
        "template-list",
        help="List the built-in public-safe content layout template library.",
    )
    add_subcommand_format(template_list_parser)
    template_show_parser = content_ops_sub.add_parser(
        "template-show",
        help="Show one built-in content layout template and its acceptance rules.",
    )
    add_subcommand_format(template_show_parser)
    template_show_parser.add_argument("--template-id", required=True)
    layout_plan_parser = content_ops_sub.add_parser(
        "layout-plan",
        help="Build a typed page-role plan before rendering content assets.",
    )
    add_subcommand_format(layout_plan_parser)
    layout_plan_parser.add_argument("--item-id", required=True)
    layout_plan_parser.add_argument("--template-id", required=True)
    layout_plan_parser.add_argument(
        "--page",
        action="append",
        required=True,
        help="Planned page as PAGE_ID:ROLE:SUBJECT_ID; repeat in reading order.",
    )
    layout_plan_parser.add_argument(
        "--required-role",
        action="append",
        default=[],
        help="Required typed role; repeat to override the template defaults.",
    )
    layout_plan_parser.add_argument(
        "--closing-role",
        default=None,
        help="Required role for the final page; defaults to the template rule.",
    )
    layout_plan_parser.add_argument("--generated-at", required=True)
    layout_check_parser = content_ops_sub.add_parser(
        "layout-check",
        help="Check rendered-page measurements against a typed layout plan.",
    )
    add_subcommand_format(layout_check_parser)
    _add_input_limit(layout_check_parser)
    layout_check_parser.add_argument(
        "--plan-json",
        required=True,
        help="Path to content_ops_layout_plan_v0 or its packet wrapper.",
    )
    layout_check_parser.add_argument(
        "--measurement-json",
        required=True,
        help="Path to provider-produced content_ops_layout_measurement_v0.",
    )
    register_queue_inventory_commands(content_ops_sub, add_subcommand_format)


def _render_pretty_json(value: dict[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def _render_content_ops_error_markdown(payload: dict[str, Any]) -> str:
    lines = [
        "# LoopX Content-Ops",
        "",
        f"- ok: `{payload.get('ok')}`",
    ]
    if payload.get("error"):
        lines.extend(["", "## Error", "", str(payload.get("error"))])
    return "\n".join(lines) + "\n"


def handle_content_ops_command(
    args: argparse.Namespace,
    *,
    output_format: FormatSelector,
    print_payload: PrintPayload,
) -> int:
    from .item_lifecycle import (
        apply_content_ops_item_event,
        build_content_ops_item_packet,
        build_content_ops_queue_status_packet,
        render_content_ops_item_packet_markdown,
        render_content_ops_queue_status_markdown,
    )
    from .layout import (
        build_layout_plan_packet,
        build_layout_template_catalog_packet,
        build_layout_template_packet,
        check_layout_packet,
        render_layout_packet_markdown,
    )
    from .media_cli import handle_media_command
    from .queue_inventory import handle_queue_inventory_command
    from .reference import (
        content_reference_operation,
        inspect_reference_materials,
        write_reference_artifact,
    )
    from .surface import (
        build_content_ops_chatview_report_packet,
        build_content_ops_exploration_plan_packet,
        build_content_ops_packet_aggregation_packet,
        build_content_ops_preview_packet,
        build_content_ops_private_connector_gate_packet,
        build_content_ops_public_handle_observation_packet,
        build_content_ops_walkthrough_artifact_packet,
        render_content_ops_chatview_report_markdown,
        render_content_ops_exploration_plan_markdown,
        render_content_ops_packet_aggregation_markdown,
        render_content_ops_preview_markdown,
        render_content_ops_private_connector_gate_markdown,
        render_content_ops_public_handle_observation_markdown,
        render_content_ops_walkthrough_artifact_markdown,
    )

    stdin_used = False

    def read_json(path_text: str, *, flag: str = "input") -> dict[str, Any]:
        nonlocal stdin_used
        if path_text == "-":
            if stdin_used:
                raise ValueError("stdin ('-') can only be used for one JSON input argument per command")
            stdin_used = True
        return _load_json_object(path_text, args.max_input_bytes, flag=flag)

    try:
        issue_fix_cli = _optional_issue_fix_content_ops_cli()
        issue_fix_result = (
            issue_fix_cli.handle_content_ops_issue_fix_command(args)
            if issue_fix_cli is not None
            else None
        )
        if issue_fix_result is not None:
            payload, renderer = issue_fix_result
        elif args.content_ops_command in {"media", "generation", "image"}:
            payload = handle_media_command(args)
            renderer = _render_pretty_json
        elif args.content_ops_command == "reference":
            output_path = (
                _resolve_output_file(args.output_json, flag="--output-json")
                if args.output_json is not None
                else None
            )
            if args.operation == "inventory":
                if (
                    args.library_json == "-"
                    or not (args.goal_id and args.goal_id.strip())
                    or not (args.store_id and args.store_id.strip())
                    or not (args.observed_at and args.observed_at.strip())
                ):
                    raise ValueError("inventory requires a catalog file, --goal-id, --store-id and --observed-at")
                library_path = _resolve_existing_file(args.library_json, flag="--library-json")
                payload = inspect_reference_materials(
                    library_path=library_path,
                    goal_id=_require_non_blank(args.goal_id, flag="--goal-id"),
                    store_id=_require_non_blank(args.store_id, flag="--store-id"),
                    observed_at=_require_non_blank(args.observed_at, flag="--observed-at"),
                )
            else:
                if args.operation in {"capture", "draft"} and args.input_json is None:
                    raise ValueError("capture/draft require --input-json")
                request = (
                    read_json(args.input_json, flag="--input-json")
                    if args.input_json is not None
                    else {}
                )
                request["library"] = read_json(args.library_json, flag="--library-json")
                if args.operation == "search":
                    request.update(query=args.query, structure=args.structure)
                payload = content_reference_operation(args.operation, request)
            if output_path is not None:
                write_reference_artifact(output_path, payload)
            renderer = _render_pretty_json
        elif args.content_ops_command == "preview":
            payload = build_content_ops_preview_packet(generated_at=args.generated_at)
            renderer = render_content_ops_preview_markdown
        elif args.content_ops_command == "exploration-plan":
            payload = build_content_ops_exploration_plan_packet(
                scenario=args.scenario,
                generated_at=args.generated_at,
            )
            renderer = render_content_ops_exploration_plan_markdown
        elif args.content_ops_command == "observe-public-handle":
            if not math.isfinite(args.timeout_seconds) or args.timeout_seconds <= 0:
                raise ValueError("--timeout-seconds must be a positive finite number")
            payload = build_content_ops_public_handle_observation_packet(
                url=args.url,
                source_item_id=args.source_item_id,
                surface=args.surface,
                source_kind=args.source_kind,
                freshness=args.freshness,
                terms_note=args.terms_note,
                timeout_seconds=args.timeout_seconds,
                fetch=not args.no_fetch,
            )
            renderer = render_content_ops_public_handle_observation_markdown
        elif args.content_ops_command == "project-private-connector-gate":
            payload = build_content_ops_private_connector_gate_packet(
                connector_id=args.connector_id,
                connector_name=args.connector_name,
                surface=args.surface,
                proposed_source_item_id=args.proposed_source_item_id,
                source_kind=args.source_kind,
                owner_label=args.owner_label,
                freshness=args.freshness,
            )
            renderer = render_content_ops_private_connector_gate_markdown
        elif args.content_ops_command == "aggregate-packets":
            payload = build_content_ops_packet_aggregation_packet(
                public_handle_packets=[
                    read_json(path, flag="--public-packet-json")
                    for path in args.public_packet_json
                ],
                private_connector_gate_packets=[
                    read_json(path, flag="--private-gate-packet-json")
                    for path in args.private_gate_packet_json
                ],
                surface_id=args.surface_id,
                generated_at=args.generated_at,
            )
            renderer = render_content_ops_packet_aggregation_markdown
        elif args.content_ops_command == "project-chatview-report":
            payload = build_content_ops_chatview_report_packet(
                channel_count=args.channel_count,
                recent_record_count=args.recent_record_count,
                report_count=args.report_count,
                api_request_count=args.api_request_count,
                api_path_counts=_parse_path_counts(args.api_path_count),
                connector_url=args.connector_url,
                source_item_id=args.source_item_id,
                owner_label=args.owner_label,
                generated_at=args.generated_at,
            )
            renderer = render_content_ops_chatview_report_markdown
        elif args.content_ops_command == "walkthrough-artifact":
            payload = build_content_ops_walkthrough_artifact_packet(
                public_handle_url=args.public_handle_url,
                public_source_item_id=args.public_source_item_id,
                chatview_source_item_id=args.chatview_source_item_id,
                channel_count=args.channel_count,
                recent_record_count=args.recent_record_count,
                report_count=args.report_count,
                api_request_count=args.api_request_count,
                api_path_counts=_parse_path_counts(args.api_path_count),
                private_preview_item_count=args.private_preview_item_count,
                theme_signals=args.theme_signal,
                generated_at=args.generated_at,
            )
            renderer = render_content_ops_walkthrough_artifact_markdown
        elif args.content_ops_command == "item-create":
            payload = build_content_ops_item_packet(
                item_id=args.item_id,
                item_kind=args.item_kind,
                channel=args.channel,
                content_digest=args.content_digest,
                content_ref=args.content_ref,
                source_refs=args.source_ref,
                created_at=args.created_at,
            )
            renderer = render_content_ops_item_packet_markdown
        elif args.content_ops_command == "item-transition":
            payload = apply_content_ops_item_event(
                read_json(args.item_json, flag="--item-json"),
                read_json(args.event_json, flag="--event-json"),
            )
            renderer = render_content_ops_item_packet_markdown
        elif args.content_ops_command == "queue-status":
            payload = build_content_ops_queue_status_packet(
                items=[
                    read_json(path, flag="--item-json") for path in args.item_json
                ],
                queue_id=args.queue_id,
                generated_at=args.generated_at,
            )
            renderer = render_content_ops_queue_status_markdown
        elif args.content_ops_command == "template-list":
            payload = build_layout_template_catalog_packet()
            renderer = render_layout_packet_markdown
        elif args.content_ops_command in {"queue-inventory", "item-normalize"}:
            payload, renderer = handle_queue_inventory_command(args)
        elif args.content_ops_command == "template-show":
            payload = build_layout_template_packet(args.template_id)
            renderer = render_layout_packet_markdown
        elif args.content_ops_command == "layout-plan":
            payload = build_layout_plan_packet(
                item_id=args.item_id,
                template_id=args.template_id,
                pages=_parse_layout_pages(args.page),
                required_roles=args.required_role,
                closing_role=args.closing_role,
                generated_at=args.generated_at,
            )
            renderer = render_layout_packet_markdown
        elif args.content_ops_command == "layout-check":
            payload = check_layout_packet(
                read_json(args.plan_json, flag="--plan-json"),
                read_json(args.measurement_json, flag="--measurement-json"),
            )
            renderer = render_layout_packet_markdown
        else:
            raise ValueError(
                "content-ops requires `media`, `generation`, `image`, `reference`, "
                "`preview`, `exploration-plan`, `issue-fix-intake`, "
                "`issue-fix-metadata-preview`, `observe-public-handle`, "
                "`project-private-connector-gate`, `aggregate-packets`, "
                "`project-chatview-report`, `walkthrough-artifact`, "
                "`item-create`, `item-transition`, `queue-status`, "
                "`template-list`, `template-show`, `layout-plan`, or `layout-check`"
            )
    except Exception as exc:
        payload = {
            "ok": False,
            "mode": "content-ops",
            "error": str(exc),
        }
        if args.content_ops_command in {
            "template-list",
            "template-show",
            "layout-plan",
            "layout-check",
        }:
            renderer = render_layout_packet_markdown
        elif args.content_ops_command == "project-private-connector-gate":
            renderer = render_content_ops_private_connector_gate_markdown
        else:
            renderer = _render_content_ops_error_markdown
    print_payload(payload, output_format(args), renderer)
    return 0 if payload.get("ok") else 1
