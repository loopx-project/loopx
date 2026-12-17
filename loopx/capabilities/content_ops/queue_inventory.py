"""Read-only queue directory audit and lossless legacy intake normalization for content-ops."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from .item_lifecycle import (
    ALLOWED_ITEM_KINDS,
    _require_item,
    _timestamp,
    _timestamp_value,
    _token,
    build_content_ops_item,
    build_content_ops_queue_projection,
    project_content_ops_item,
)
from .schemas import CONTENT_OPS_ITEM_SCHEMA_VERSION

CONTENT_OPS_QUEUE_INVENTORY_PACKET_SCHEMA_VERSION = "content_ops_queue_inventory_packet_v0"
CONTENT_OPS_ITEM_NORMALIZATION_PACKET_SCHEMA_VERSION = "content_ops_item_normalization_packet_v0"

_MAX_ITEM_FILE_BYTES = 256 * 1024
_RAW_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_TOKEN_SPLIT_RE = re.compile(r"[^a-z0-9]+")
_GITHUB_PR_URL_RE = re.compile(r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/(\d+)/?$")
_UNSAFE_TOKEN_CHARS_RE = re.compile(r"[^A-Za-z0-9._:-]+")


def _sanitize_opaque_token(raw: Any, fallback: str) -> str:
    text = str(raw or "").strip()
    cleaned = _UNSAFE_TOKEN_CHARS_RE.sub("-", text).strip("-._:")
    if not cleaned or not cleaned[0].isalnum():
        cleaned = f"id-{cleaned}" if cleaned else fallback
    return _token(cleaned[:128], "token")


def _expand_safe_path(path_text: str, *, flag: str) -> Path:
    if not isinstance(path_text, str) or not path_text.strip() or "\0" in path_text:
        raise ValueError(f"{flag} must be a non-empty path without NUL")
    try:
        return Path(path_text).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"invalid {flag}: could not expand user home directory") from exc


def _read_regular_json_object(target: Path, *, label: str) -> dict[str, Any]:
    try:
        lstat_res = target.lstat()
    except FileNotFoundError as exc:
        raise ValueError(f"{label} does not exist") from exc
    except OSError as exc:
        raise ValueError(f"{label} is not accessible") from exc
    if stat.S_ISLNK(lstat_res.st_mode):
        try:
            stat_res = target.stat()
        except FileNotFoundError as exc:
            raise ValueError(f"{label} is a broken symlink") from exc
        except OSError as exc:
            raise ValueError(f"{label} symlink could not be resolved") from exc
    else:
        stat_res = lstat_res
    if stat.S_ISDIR(stat_res.st_mode):
        raise ValueError(f"{label} must be a regular file, not a directory")
    if not stat.S_ISREG(stat_res.st_mode):
        raise ValueError(f"{label} must be a regular file")
    if stat_res.st_size > _MAX_ITEM_FILE_BYTES:
        raise ValueError(f"{label} exceeds {_MAX_ITEM_FILE_BYTES // 1024} KiB limit")
    try:
        raw_bytes = target.read_bytes()
    except OSError as exc:
        raise ValueError(f"{label} could not be read") from exc
    if len(raw_bytes) > _MAX_ITEM_FILE_BYTES:
        raise ValueError(f"{label} exceeds {_MAX_ITEM_FILE_BYTES // 1024} KiB limit")
    try:
        decoded = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{label} must be valid UTF-8 JSON") from exc
    try:
        parsed = json.loads(decoded)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{label} contains malformed JSON") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"{label} must contain a JSON object")
    return parsed


def _write_exclusive_private_json(path_text: str, payload: Mapping[str, Any], *, flag: str) -> None:
    target = _expand_safe_path(path_text, flag=flag)
    parent = target.parent
    try:
        parent_stat = parent.stat()
    except FileNotFoundError as exc:
        raise ValueError(f"{flag} parent directory does not exist") from exc
    except OSError as exc:
        raise ValueError(f"{flag} parent path is not accessible") from exc
    if not stat.S_ISDIR(parent_stat.st_mode):
        raise ValueError(f"{flag} parent path must be a directory")
    encoded = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    try:
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as exc:
        raise ValueError(f"{flag} target already exists; refusing to overwrite") from exc
    except OSError as exc:
        raise ValueError(f"{flag} could not be created") from exc
    with os.fdopen(fd, "wb") as handle:
        handle.write(encoded)


def _derive_legacy_content_ref(record: Mapping[str, Any], item_id: str) -> str:
    explicit = record.get("content_ref")
    if isinstance(explicit, str) and explicit.strip():
        return _sanitize_opaque_token(explicit, f"ref-{item_id}")
    for path_key in ("draft_markdown", "archived_source_markdown", "draft_path", "essay_path"):
        candidate = record.get(path_key)
        if isinstance(candidate, str) and candidate.strip():
            stem = Path(candidate.strip()).stem
            if stem:
                return _sanitize_opaque_token(stem, f"ref-{item_id}")
    return _sanitize_opaque_token(f"legacy-intake:{item_id}", f"ref-{item_id}")


def _normalize_digest_field(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must use sha256:<64 hex> or bare 64-char hex")
    candidate = value.strip().lower()
    if candidate.startswith("sha256:"):
        raw_hex = candidate[7:]
        if _RAW_SHA256_HEX_RE.fullmatch(raw_hex):
            return f"sha256:{raw_hex}"
    elif _RAW_SHA256_HEX_RE.fullmatch(candidate):
        return f"sha256:{candidate}"
    raise ValueError(f"{field} must use sha256:<64 hex> or bare 64-char hex")


def _derive_legacy_digest(record: Mapping[str, Any], *, item_id: str, content_ref: str, created_at: str) -> str:
    if record.get("content_digest") is not None:
        return _normalize_digest_field(record["content_digest"], "content_digest")
    for hex_key in ("draft_sha256", "source_sha256"):
        if record.get(hex_key) is not None:
            return _normalize_digest_field(record[hex_key], hex_key)
    anchor = json.dumps(
        {"item_id": item_id, "content_ref": content_ref, "created_at": created_at},
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(anchor).hexdigest()


def _derive_legacy_item_kind(record: Mapping[str, Any], *, item_id: str, channel: str) -> str:
    raw_kind = record.get("item_kind")
    if raw_kind is not None:
        if not isinstance(raw_kind, str) or raw_kind.strip() not in ALLOWED_ITEM_KINDS:
            raise ValueError(f"item_kind must be one of {sorted(ALLOWED_ITEM_KINDS)}")
        return raw_kind.strip()
    tokens = {tok for tok in _TOKEN_SPLIT_RE.split(f"{item_id} {channel}".lower()) if tok}
    if tokens & {"article", "essay", "longform"}:
        return "article"
    return "post"


def _derive_legacy_source_refs(record: Mapping[str, Any]) -> list[str]:
    refs: list[str] = []
    raw_refs = record.get("source_refs")
    if raw_refs is not None:
        if not isinstance(raw_refs, list) or any(not isinstance(entry, str) or not entry.strip() for entry in raw_refs):
            raise ValueError("source_refs must be a list of non-empty strings")
        for entry in raw_refs:
            refs.append(_sanitize_opaque_token(entry, "source-ref"))
    req_id = record.get("source_request_id")
    if isinstance(req_id, str) and req_id.strip():
        refs.append(_sanitize_opaque_token(f"request:{req_id.strip()[:48]}", "request-ref"))
    pr_url = record.get("source_pr")
    if isinstance(pr_url, str):
        match = _GITHUB_PR_URL_RE.fullmatch(pr_url.strip())
        if match:
            refs.append(f"github-pr:{match.group(1)}")
    deduped: list[str] = []
    seen: set[str] = set()
    for ref in refs:
        if ref not in seen:
            seen.add(ref)
            deduped.append(ref)
    return deduped


def normalize_legacy_content_ops_item(
    raw_record: Mapping[str, Any],
    *,
    fallback_stem: str | None = None,
) -> dict[str, Any]:
    """Validate a canonical item or deterministically normalize a legacy intake record.

    Raw draft bodies and local filesystem paths are never promoted into canonical
    content_ops_item_v0 state; unpromoted legacy fields are returned separately in
    `preserved_private_fields` so callers can archive them in a private sidecar.
    """
    if not isinstance(raw_record, Mapping):
        raise TypeError("content item record must be an object")
    if raw_record.get("schema_version") == CONTENT_OPS_ITEM_SCHEMA_VERSION:
        canonical = _require_item(raw_record)
        return {
            "ok": True,
            "schema_version": CONTENT_OPS_ITEM_NORMALIZATION_PACKET_SCHEMA_VERSION,
            "migration_status": "canonical",
            "item": canonical,
            "projection": project_content_ops_item(canonical),
            "preserved_private_field_names": [],
            "preserved_private_fields": {},
            "store_write_performed": False,
            "external_reads_performed": False,
            "external_writes_performed": False,
            "autopublish_allowed": False,
        }
    if raw_record.get("schema_version") is not None:
        raise ValueError("unsupported content item schema_version")

    if raw_record.get("autopublish_allowed") is not None and raw_record.get("autopublish_allowed") is not False:
        raise ValueError("legacy intake item cannot enable autopublish_allowed")

    raw_id = raw_record.get("item_id") or fallback_stem
    if not isinstance(raw_id, str) or not raw_id.strip():
        raise ValueError("legacy intake item requires item_id or fallback_stem")
    item_id = _sanitize_opaque_token(raw_id, "legacy-item")
    created_at = _timestamp(raw_record.get("created_at"), "created_at")

    raw_channel = raw_record.get("channel")
    if not (isinstance(raw_channel, str) and raw_channel.strip()):
        channels = raw_record.get("channels")
        if isinstance(channels, list) and channels and isinstance(channels[0], str) and channels[0].strip():
            raw_channel = "_and_".join(
                str(ch).strip() for ch in channels[:3] if isinstance(ch, str) and ch.strip()
            )
    channel = _sanitize_opaque_token(raw_channel or "unspecified_channel", "unspecified_channel")
    item_kind = _derive_legacy_item_kind(raw_record, item_id=item_id, channel=channel)
    content_ref = _derive_legacy_content_ref(raw_record, item_id)
    content_digest = _derive_legacy_digest(
        raw_record,
        item_id=item_id,
        content_ref=content_ref,
        created_at=created_at,
    )
    source_refs = _derive_legacy_source_refs(raw_record)

    canonical = build_content_ops_item(
        item_id=item_id,
        item_kind=item_kind,
        channel=channel,
        content_digest=content_digest,
        content_ref=content_ref,
        source_refs=source_refs,
        created_at=created_at,
    )
    raw_updated = raw_record.get("updated_at")
    if raw_updated is not None:
        updated_at = _timestamp(raw_updated, "updated_at")
        if _timestamp_value(updated_at, "updated_at") < _timestamp_value(created_at, "created_at"):
            raise ValueError("updated_at must not precede created_at")
        canonical["updated_at"] = updated_at
    _require_item(canonical)

    promoted_keys = {"item_id", "item_kind", "channel", "content_digest", "content_ref", "source_refs", "created_at", "updated_at", "autopublish_allowed"}
    preserved = {k: v for k, v in raw_record.items() if k not in promoted_keys}
    return {
        "ok": True,
        "schema_version": CONTENT_OPS_ITEM_NORMALIZATION_PACKET_SCHEMA_VERSION,
        "migration_status": "normalized_legacy",
        "item": canonical,
        "projection": project_content_ops_item(canonical),
        "preserved_private_field_names": sorted(preserved.keys()),
        "preserved_private_fields": preserved,
        "store_write_performed": False,
        "external_reads_performed": False,
        "external_writes_performed": False,
        "autopublish_allowed": False,
    }


def _sanitize_error_reason(message: str) -> str:
    cleaned = " ".join(str(message or "invalid item").split())
    if "/Users/" in cleaned or "/private/" in cleaned or "/home/" in cleaned:
        return "item contains disallowed local path or invalid field"
    return cleaned[:160]


def inspect_content_ops_queue_directory(
    *,
    items_dir: Path,
    queue_id: str = "content_ops_managed_queue",
    generated_at: str = "2026-08-10T00:00:00Z",
    allow_legacy_compat: bool = False,
) -> dict[str, Any]:
    """Audit all *.json items in a caller-owned directory without mutating files."""
    queue_token = _token(queue_id, "queue_id")
    timestamp = _timestamp(generated_at, "generated_at")
    try:
        dir_lstat = items_dir.lstat()
    except FileNotFoundError as exc:
        raise ValueError("--items-dir does not exist") from exc
    except OSError as exc:
        raise ValueError("--items-dir is not accessible") from exc
    if stat.S_ISLNK(dir_lstat.st_mode):
        try:
            dir_stat = items_dir.stat()
        except FileNotFoundError as exc:
            raise ValueError("--items-dir is a broken symlink") from exc
        except OSError as exc:
            raise ValueError("--items-dir could not be resolved") from exc
    else:
        dir_stat = dir_lstat
    if not stat.S_ISDIR(dir_stat.st_mode):
        raise ValueError("--items-dir must be a directory")

    entries = sorted(
        (entry for entry in items_dir.iterdir() if entry.name.endswith(".json") and not entry.name.startswith(".")),
        key=lambda p: p.name,
    )
    if not entries:
        raise ValueError("--items-dir contains no *.json item files")

    records_audit: list[dict[str, Any]] = []
    projected_items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    canonical_count = 0
    legacy_count = 0
    invalid_count = 0

    for entry in entries:
        file_label = f"queue item {entry.name}"
        try:
            raw_obj = _read_regular_json_object(entry, label=file_label)
            if raw_obj.get("schema_version") == CONTENT_OPS_ITEM_SCHEMA_VERSION:
                canonical = _require_item(raw_obj)
                item_id = str(canonical["item_id"])
                if item_id in seen_ids:
                    raise ValueError(f"duplicate item_id: {item_id}")
                seen_ids.add(item_id)
                canonical_count += 1
                projected_items.append(canonical)
                records_audit.append({
                    "file_name": entry.name,
                    "item_id": item_id,
                    "classification": "canonical",
                    "state": canonical["state"],
                    "legacy_private_field_count": 0,
                })
            else:
                norm = normalize_legacy_content_ops_item(raw_obj, fallback_stem=entry.stem)
                legacy_item = norm["item"]
                item_id = str(legacy_item["item_id"])
                if item_id in seen_ids:
                    raise ValueError(f"duplicate item_id: {item_id}")
                seen_ids.add(item_id)
                legacy_count += 1
                if allow_legacy_compat:
                    projected_items.append(legacy_item)
                records_audit.append({
                    "file_name": entry.name,
                    "item_id": item_id,
                    "classification": "legacy_compatible",
                    "state": legacy_item["state"],
                    "legacy_private_field_count": len(norm["preserved_private_field_names"]),
                })
        except (TypeError, ValueError) as exc:
            invalid_count += 1
            records_audit.append({
                "file_name": entry.name,
                "item_id": None,
                "classification": "invalid",
                "state": None,
                "reason": _sanitize_error_reason(str(exc)),
            })

    projection = None
    projection_ready = invalid_count == 0 and (legacy_count == 0 or allow_legacy_compat) and len(projected_items) > 0
    if projection_ready:
        projection = build_content_ops_queue_projection(
            items=projected_items,
            queue_id=queue_token,
            generated_at=timestamp,
        )

    return {
        "ok": invalid_count == 0 and (legacy_count == 0 or allow_legacy_compat),
        "schema_version": CONTENT_OPS_QUEUE_INVENTORY_PACKET_SCHEMA_VERSION,
        "queue_id": queue_token,
        "generated_at": timestamp,
        "total_file_count": len(entries),
        "canonical_item_count": canonical_count,
        "legacy_compatible_count": legacy_count,
        "invalid_item_count": invalid_count,
        "legacy_compat_applied": bool(allow_legacy_compat and legacy_count > 0),
        "projection_ready": projection_ready,
        "records": records_audit,
        "projection": projection,
        "store_write_performed": False,
        "external_reads_performed": False,
        "external_writes_performed": False,
        "private_source_bodies_read": False,
        "autopublish_allowed": False,
    }


def render_content_ops_queue_inventory_markdown(packet: Mapping[str, Any]) -> str:
    if packet.get("error"):
        return f"# LoopX Content-Ops Queue Inventory\n\n- ok: `False`\n- error: `{packet.get('error')}`\n"
    lines = [
        "# LoopX Content-Ops Queue Inventory",
        "",
        f"- ok: `{packet.get('ok')}`",
        f"- queue_id: `{packet.get('queue_id')}`",
        f"- total_file_count: `{packet.get('total_file_count')}`",
        f"- canonical_item_count: `{packet.get('canonical_item_count')}`",
        f"- legacy_compatible_count: `{packet.get('legacy_compatible_count')}`",
        f"- invalid_item_count: `{packet.get('invalid_item_count')}`",
        f"- projection_ready: `{packet.get('projection_ready')}`",
    ]
    return "\n".join(lines) + "\n"


def register_queue_inventory_commands(
    content_ops_sub: argparse._SubParsersAction[argparse.ArgumentParser],
    add_subcommand_format: Callable[[argparse.ArgumentParser], None],
) -> None:
    inv_parser = content_ops_sub.add_parser(
        "queue-inventory",
        help="Audit a directory of content_ops_item_v0 and legacy intake JSON files without mutating disk.",
    )
    add_subcommand_format(inv_parser)
    inv_parser.add_argument("--items-dir", required=True, help="Directory containing *.json queue item records.")
    inv_parser.add_argument("--queue-id", default="content_ops_managed_queue")
    inv_parser.add_argument("--generated-at", default="2026-08-10T00:00:00Z")
    inv_parser.add_argument(
        "--allow-legacy-compat",
        action="store_true",
        help="Include normalized in-memory projections for legacy intake records without mutating files.",
    )

    norm_parser = content_ops_sub.add_parser(
        "item-normalize",
        help="Normalize one legacy content intake JSON into canonical content_ops_item_v0 and optional 0600 sidecar.",
    )
    add_subcommand_format(norm_parser)
    norm_parser.add_argument("--input-json", required=True, help="Path to a legacy or canonical item JSON file.")
    norm_parser.add_argument("--output-item-json", help="Optional new mode-0600 canonical content_ops_item_v0 output path.")
    norm_parser.add_argument("--sidecar-json", help="Optional new mode-0600 private sidecar path for unpromoted fields.")


def handle_queue_inventory_command(args: argparse.Namespace) -> tuple[dict[str, Any], Callable[[Mapping[str, Any]], str]]:
    if args.content_ops_command == "queue-inventory":
        items_dir = _expand_safe_path(args.items_dir, flag="--items-dir")
        payload = inspect_content_ops_queue_directory(
            items_dir=items_dir,
            queue_id=args.queue_id,
            generated_at=args.generated_at,
            allow_legacy_compat=bool(args.allow_legacy_compat),
        )
        return payload, render_content_ops_queue_inventory_markdown

    if args.content_ops_command == "item-normalize":
        input_path = _expand_safe_path(args.input_json, flag="--input-json")
        raw_obj = _read_regular_json_object(input_path, label="--input-json")
        result = normalize_legacy_content_ops_item(raw_obj, fallback_stem=input_path.stem)
        wrote_files = False
        if args.output_item_json is not None:
            _write_exclusive_private_json(args.output_item_json, result["item"], flag="--output-item-json")
            wrote_files = True
        if args.sidecar_json is not None:
            sidecar_payload = {
                "item_id": result["item"]["item_id"],
                "migration_status": result["migration_status"],
                "preserved_private_fields": result["preserved_private_fields"],
            }
            _write_exclusive_private_json(args.sidecar_json, sidecar_payload, flag="--sidecar-json")
            wrote_files = True
        public_packet = {
            "ok": True,
            "schema_version": result["schema_version"],
            "migration_status": result["migration_status"],
            "item": result["item"],
            "projection": result["projection"],
            "preserved_private_field_names": result["preserved_private_field_names"],
            "store_write_performed": wrote_files,
            "external_reads_performed": False,
            "external_writes_performed": False,
            "autopublish_allowed": False,
        }
        return public_packet, lambda p: json.dumps(p, ensure_ascii=False, indent=2) + "\n"

    raise ValueError(f"unsupported queue inventory command: {args.content_ops_command}")
