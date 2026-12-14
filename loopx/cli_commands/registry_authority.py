from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path

from ..authority import (
    AUTHORITY_SOURCE_BOUNDARIES,
    import_doc_registry_authority,
    register_authority_source,
    render_doc_registry_authority_import_markdown,
    render_authority_source_markdown,
)
from .registry_authority_metadata import update_authority_source
from ..global_registry import sync_project_registry_to_global
from ..paths import registry_project_root, validate_goal_id_path_segment


PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]

REGISTRY_AUTHORITY_COMMANDS = {
    "authority-sources",
    "register-authority-source",
    "update-authority-source",
    "import-doc-registry-authority",
}


def register_registry_authority_commands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    sources = subparsers.add_parser(
        "authority-sources", help="Find registered Goal material metadata without opening sources.",
    )
    sources.add_argument("--goal-id", required=True)
    sources.add_argument("--query", default="", help="Match all whitespace-separated terms across metadata and topics.")
    sources.add_argument("--topic", help="Exact registered topic key.")
    sources.add_argument("--offset", type=int, default=0, help="Skip this many matches in stable source-id order.")
    sources.add_argument("--limit", type=int, default=20, help="Maximum matches to return (1–100).")
    update = subparsers.add_parser(
        "update-authority-source", help="Update existing material metadata while preserving source provenance and topics.",
    )
    update.add_argument("--goal-id", required=True)
    update.add_argument("--source-id", required=True)
    for field in ("freshness", "owner-status", "gate-status", "revision", "conflict-rule"):
        update.add_argument(f"--{field}", help="Recorded metadata only; omitted fields are preserved.")
    update.add_argument("--dry-run", action="store_true", help="Preview without writing or syncing.")
    update.add_argument("--no-global-sync", action="store_true", help="Skip shared registry summary refresh.")
    authority_parser = subparsers.add_parser(
        "register-authority-source",
        help="Register a redacted local authority/material source for a goal.",
    )
    authority_parser.add_argument("--goal-id", required=True, help="Goal id whose local registry should be updated.")
    authority_parser.add_argument("--source-id", required=True, help="Stable local source id.")
    authority_parser.add_argument(
        "--source-ref",
        help="Raw local source reference to hash and redact. The raw value is never stored.",
    )
    authority_parser.add_argument("--source-kind", required=True, help="Public-safe source kind, such as doc or repository.")
    authority_parser.add_argument("--role", required=True, help="Public-safe material role.")
    authority_parser.add_argument("--freshness", required=True, help="Public-safe freshness state.")
    authority_parser.add_argument("--owner-status", help="Optional public-safe owner/review status.")
    authority_parser.add_argument("--gate-status", help="Optional public-safe gate status.")
    authority_parser.add_argument(
        "--boundary",
        choices=sorted(AUTHORITY_SOURCE_BOUNDARIES),
        default="private_redacted",
        help="Public/private boundary for this source. Defaults to private_redacted.",
    )
    authority_parser.add_argument("--revision", help="Optional public-safe revision label.")
    authority_parser.add_argument("--conflict-rule", help="Optional public-safe conflict rule.")
    authority_parser.add_argument("--topic", help="Optional topic_authority key to map to this source id.")
    authority_parser.add_argument("--dry-run", action="store_true", help="Preview the registry update without writing.")
    authority_parser.add_argument(
        "--no-global-sync",
        action="store_true",
        help="Do not refresh the shared global registry after writing the local source registry.",
    )

    doc_registry_authority_parser = subparsers.add_parser(
        "import-doc-registry-authority",
        help="Import a redacted DOC_REGISTRY summary as a local authority/material source.",
    )
    doc_registry_authority_parser.add_argument(
        "--goal-id", required=True, help="Goal id whose local registry should be updated."
    )
    doc_registry_authority_parser.add_argument("--source-id", required=True, help="Stable local source id.")
    doc_registry_authority_parser.add_argument(
        "--doc-registry-path",
        required=True,
        help="Local DOC_REGISTRY.yaml path to read. The raw path is hashed and not stored.",
    )
    doc_registry_authority_parser.add_argument(
        "--source-kind",
        default="doc_registry",
        help="Public-safe source kind. Defaults to doc_registry.",
    )
    doc_registry_authority_parser.add_argument(
        "--role",
        default="external_doc_authority_registry",
        help="Public-safe material role. Defaults to external_doc_authority_registry.",
    )
    doc_registry_authority_parser.add_argument(
        "--freshness",
        default="current",
        help="Public-safe freshness state. Defaults to current.",
    )
    doc_registry_authority_parser.add_argument("--owner-status", help="Optional public-safe owner/review status.")
    doc_registry_authority_parser.add_argument("--gate-status", help="Optional public-safe gate status.")
    doc_registry_authority_parser.add_argument(
        "--boundary",
        choices=sorted(AUTHORITY_SOURCE_BOUNDARIES),
        default="private_redacted",
        help="Public/private boundary for this source. Defaults to private_redacted.",
    )
    doc_registry_authority_parser.add_argument("--revision", help="Optional public-safe revision label.")
    doc_registry_authority_parser.add_argument("--conflict-rule", help="Optional public-safe conflict rule.")
    doc_registry_authority_parser.add_argument(
        "--topic",
        action="append",
        default=[],
        help="Additional local topic_authority key to map to this source id. Repeatable.",
    )
    doc_registry_authority_parser.add_argument(
        "--import-topic-prefix",
        help="Prefix imported DOC_REGISTRY topic keys with this value before mapping them to the source id.",
    )
    doc_registry_authority_parser.add_argument(
        "--max-imported-topics",
        type=int,
        default=50,
        help="Maximum DOC_REGISTRY topics to map when --import-topic-prefix is set. Defaults to 50.",
    )
    doc_registry_authority_parser.add_argument("--dry-run", action="store_true", help="Preview without writing.")
    doc_registry_authority_parser.add_argument(
        "--no-global-sync",
        action="store_true",
        help="Do not refresh the shared global registry after writing the local source registry.",
    )


def _expand_non_blank_path(raw_value: object, *, option_name: str) -> Path:
    text = str(raw_value)
    if not text.strip():
        raise ValueError(f"{option_name} must be a non-empty path")
    try:
        return Path(text).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"invalid {option_name} path: {exc}") from exc


def _require_non_blank_optional_text(
    raw_value: object, *, option_name: str
) -> str | None:
    if raw_value is None:
        return None
    text = str(raw_value)
    if not text.strip():
        raise ValueError(f"{option_name} must be non-empty when provided")
    return text


def _validate_registry_arg(args: argparse.Namespace, registry_path: Path) -> Path:
    raw_registry = getattr(args, "registry", None)
    if raw_registry is not None:
        effective_registry = _expand_non_blank_path(
            raw_registry, option_name="--registry"
        )
        label = "--registry"
    else:
        effective_registry = registry_path
        label = "registry path"
    if effective_registry.is_symlink() and not effective_registry.exists():
        raise ValueError(f"{label} is a broken symlink: {effective_registry}")
    if effective_registry.is_dir():
        raise ValueError(
            f"{label} must be a file path, not a directory: {effective_registry}"
        )
    return effective_registry


def _validate_runtime_root_override(
    args: argparse.Namespace, *, registry_path: Path
) -> str | None:
    raw_runtime_root = getattr(args, "runtime_root", None)
    if raw_runtime_root is None:
        return None
    expanded = _expand_non_blank_path(raw_runtime_root, option_name="--runtime-root")
    anchored = (
        expanded
        if expanded.is_absolute()
        else registry_project_root(registry_path) / expanded
    )
    if anchored.is_symlink() and not anchored.exists():
        raise ValueError(f"--runtime-root is a broken symlink: {anchored}")
    for ancestor in anchored.parents:
        if ancestor.is_symlink() and not ancestor.is_dir():
            raise ValueError(
                f"--runtime-root has an invalid symlink ancestor: {ancestor}"
            )
    return str(anchored)


def _apply_global_sync_outcome(
    payload: dict[str, object],
    *,
    args: argparse.Namespace,
    registry_path: Path,
    runtime_root_override: str | None,
    goal_id: str,
) -> None:
    if bool(args.no_global_sync):
        payload["global_sync"] = {"enabled": False}
        return
    if args.dry_run:
        payload["global_sync"] = {"enabled": True, "dry_run": True, "wrote": False}
        return
    sync_result = sync_project_registry_to_global(
        registry_path=registry_path,
        runtime_root_override=runtime_root_override,
        goal_id=goal_id,
        dry_run=False,
    )
    payload["global_sync"] = sync_result
    if sync_result.get("ok") is False:
        payload["ok"] = False
        payload["error"] = (
            "Project metadata was written, but shared registry synchronization failed: "
            + str(sync_result.get("error") or "shared registry rejected the update")
        )


def handle_registry_authority_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    print_payload: PrintPayload,
) -> int | None:
    if args.command == "authority-sources":
        from .registry_authority_read import list_authority_sources, render_authority_sources_markdown

        try:
            effective_registry = _validate_registry_arg(args, registry_path)
            goal_id = validate_goal_id_path_segment(str(args.goal_id))
            topic = _require_non_blank_optional_text(args.topic, option_name="--topic")
            payload = list_authority_sources(
                effective_registry, goal_id, query=args.query, topic=topic,
                offset=args.offset, limit=args.limit,
            )
        except (OSError, ValueError, TypeError, RuntimeError) as exc:
            payload = {"ok": False, "goal_id": args.goal_id, "read_only": True, "error": str(exc)}
        print_payload(payload, args.format, render_authority_sources_markdown)
        return 0 if payload["ok"] else 1

    if args.command in {"register-authority-source", "update-authority-source"}:
        local_written = False
        try:
            effective_registry = _validate_registry_arg(args, registry_path)
            runtime_root_override = _validate_runtime_root_override(
                args, registry_path=effective_registry
            )
            goal_id = validate_goal_id_path_segment(str(args.goal_id))
            if args.command == "update-authority-source":
                payload = update_authority_source(
                    registry_path=effective_registry, goal_id=goal_id, source_id=args.source_id,
                    freshness=args.freshness, owner_status=args.owner_status, gate_status=args.gate_status,
                    revision=args.revision, conflict_rule=args.conflict_rule, dry_run=bool(args.dry_run),
                )
            else:
                source_ref = _require_non_blank_optional_text(
                    args.source_ref, option_name="--source-ref"
                )
                owner_status = _require_non_blank_optional_text(
                    args.owner_status, option_name="--owner-status"
                )
                gate_status = _require_non_blank_optional_text(
                    args.gate_status, option_name="--gate-status"
                )
                revision = _require_non_blank_optional_text(
                    args.revision, option_name="--revision"
                )
                conflict_rule = _require_non_blank_optional_text(
                    args.conflict_rule, option_name="--conflict-rule"
                )
                topic = _require_non_blank_optional_text(
                    args.topic, option_name="--topic"
                )
                payload = register_authority_source(
                    registry_path=effective_registry,
                    goal_id=goal_id,
                    source_id=args.source_id,
                    source_ref=source_ref,
                    source_kind=args.source_kind,
                    role=args.role,
                    freshness=args.freshness,
                    owner_status=owner_status,
                    gate_status=gate_status,
                    boundary=args.boundary,
                    revision=revision,
                    conflict_rule=conflict_rule,
                    topic=topic,
                    dry_run=bool(args.dry_run),
                )
            local_written = bool(payload.get("written"))
            _apply_global_sync_outcome(
                payload,
                args=args,
                registry_path=effective_registry,
                runtime_root_override=runtime_root_override,
                goal_id=goal_id,
            )
        except Exception as exc:
            payload = {
                "ok": False,
                "registry": str(registry_path),
                "runtime_root": args.runtime_root,
                "goal_id": args.goal_id,
                "source_id": getattr(args, "source_id", None),
                "written": local_written,
                "operation": "update" if args.command == "update-authority-source" else "register",
                "dry_run": bool(getattr(args, "dry_run", False)),
                "error": str(exc),
            }
        print_payload(payload, args.format, render_authority_source_markdown)
        return 0 if payload.get("ok") else 1

    if args.command != "import-doc-registry-authority":
        return None

    local_written = False
    try:
        effective_registry = _validate_registry_arg(args, registry_path)
        runtime_root_override = _validate_runtime_root_override(
            args, registry_path=effective_registry
        )
        goal_id = validate_goal_id_path_segment(str(args.goal_id))
        doc_registry_path = _expand_non_blank_path(
            args.doc_registry_path, option_name="--doc-registry-path"
        )
        if doc_registry_path.is_symlink() and not doc_registry_path.exists():
            raise ValueError(
                f"--doc-registry-path is a broken symlink: {doc_registry_path}"
            )
        if doc_registry_path.is_dir():
            raise ValueError(
                f"--doc-registry-path must be a file path, not a directory: {doc_registry_path}"
            )
        max_imported_topics = int(args.max_imported_topics)
        if max_imported_topics < 0:
            raise ValueError("--max-imported-topics must be non-negative")
        owner_status = _require_non_blank_optional_text(
            args.owner_status, option_name="--owner-status"
        )
        gate_status = _require_non_blank_optional_text(
            args.gate_status, option_name="--gate-status"
        )
        revision = _require_non_blank_optional_text(
            args.revision, option_name="--revision"
        )
        conflict_rule = _require_non_blank_optional_text(
            args.conflict_rule, option_name="--conflict-rule"
        )
        import_topic_prefix = _require_non_blank_optional_text(
            args.import_topic_prefix, option_name="--import-topic-prefix"
        )
        topics = [
            _require_non_blank_optional_text(item, option_name="--topic") or ""
            for item in (args.topic or [])
        ]
        payload = import_doc_registry_authority(
            registry_path=effective_registry,
            goal_id=goal_id,
            source_id=args.source_id,
            doc_registry_path=doc_registry_path,
            source_kind=args.source_kind,
            role=args.role,
            freshness=args.freshness,
            owner_status=owner_status,
            gate_status=gate_status,
            boundary=args.boundary,
            revision=revision,
            conflict_rule=conflict_rule,
            topics=topics,
            import_topic_prefix=import_topic_prefix,
            max_imported_topics=max_imported_topics,
            dry_run=bool(args.dry_run),
        )
        local_written = bool(payload.get("written"))
        _apply_global_sync_outcome(
            payload,
            args=args,
            registry_path=effective_registry,
            runtime_root_override=runtime_root_override,
            goal_id=goal_id,
        )
    except Exception as exc:
        payload = {
            "ok": False,
            "registry": str(registry_path),
            "runtime_root": args.runtime_root,
            "goal_id": args.goal_id,
            "source_id": getattr(args, "source_id", None),
            "written": local_written,
            "dry_run": bool(getattr(args, "dry_run", False)),
            "error": str(exc),
        }
    print_payload(payload, args.format, render_doc_registry_authority_import_markdown)
    return 0 if payload.get("ok") else 1
