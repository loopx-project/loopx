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

from ...control_plane.content_digest import (
    BARE_SHA256_PATTERN,
    ENVELOPED_SHA256_PATTERN,
)
from .item_lifecycle import (
    ALLOWED_ITEM_KINDS,
    _ITEM_KEYS,
    _TOKEN_RE,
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
_TOKEN_SPLIT_RE = re.compile(r"[^a-z0-9]+")
_UNSAFE_TOKEN_CHARS_RE = re.compile(r"[^A-Za-z0-9._:-]+")
_WINDOWS_DRIVE_PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")
_KNOWN_DOC_EXTENSION_RE = re.compile(r"\.(?:md|markdown|mdx|txt|rst|org|html|json)$")
_LEGACY_EXPLICIT_PATH_BASENAME_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,127}\.[A-Za-z0-9]{1,16}$"
)
_LOCAL_PATH_PREFIXES = ("/", "~", "./", "../", "\\")
_LOCAL_PATH_ROOT_SEGMENTS = ("users/", "home/", "private/", "var/", "tmp/", "etc/", "opt/", "volumes/", "mnt/")
_LOCAL_PATH_MARKERS = (
    "/users/",
    "/home/",
    "/private/",
    "/var/",
    "/tmp/",
    "/etc/",
    "/opt/",
    "/volumes/",
    "/mnt/",
    "\\users\\",
)
_LIFECYCLE_RECORD_KEYS = frozenset(
    {
        "state",
        "revision",
        "approval",
        "delivery_intent",
        "delivery_receipt",
        "readback_receipt",
        "superseded_by",
        "terminal_reason",
        "last_event",
    }
)
_DEFAULTABLE_NULL_LIFECYCLE_KEYS = (
    "approval",
    "delivery_intent",
    "delivery_receipt",
    "readback_receipt",
    "superseded_by",
    "terminal_reason",
    "last_event",
)
_NON_INTAKE_LEGACY_EVIDENCE_KEYS = frozenset(
    {
        "approval_ref",
        "approved_at",
        "delivered_at",
        "published_at",
        "published_url",
        "public_url",
        "readback_ref",
        "readback_url",
        "receipt_ref",
        "skip_reason",
        "skipped_at",
        "successor_item_id",
        "superseded_at",
        "verified_at",
    }
)
_LEGACY_STATUS_FORMAT_RE = re.compile(r"^[a-z0-9]+(?:[_ -]+[a-z0-9]+)*$")
_ALLOWED_LEGACY_INTAKE_STATUSES = frozenset(
    {
        "captured",
        "draft",
        "draft_only",
        "draft_ready",
        "draft_skeleton_ready",
        "idea",
        "intake",
        "new",
        "outline_ready",
        "pending_draft",
        "queued_intake",
    }
)


def _has_ascii_alnum(text: str) -> bool:
    return any(ch.isascii() and ch.isalnum() for ch in text)


def _reject_local_path_value(raw_text: str, *, field: str) -> None:
    text = raw_text.strip()
    lowered = text.lower()
    if (
        text in {".", ".."}
        or text.startswith(_LOCAL_PATH_PREFIXES)
        or lowered.startswith("file:")
        or lowered.startswith(_LOCAL_PATH_ROOT_SEGMENTS)
        or _WINDOWS_DRIVE_PATH_RE.match(text) is not None
        or "\\" in text
        or "/../" in text
        or "/./" in text
        or text.endswith(("/..", "/."))
        or any(marker in lowered for marker in _LOCAL_PATH_MARKERS)
    ):
        raise ValueError(f"{field} must not contain a local filesystem path")


def _normalize_legacy_token(raw: Any, *, field: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{field} must be a non-empty string")
    if "\n" in raw or "\r" in raw or "\0" in raw:
        raise ValueError(f"{field} must be a single-line identifier without control characters")
    text = raw.strip()
    _reject_local_path_value(text, field=field)
    if _TOKEN_RE.fullmatch(text) is not None:
        return text
    if not _has_ascii_alnum(text):
        raise ValueError(f"{field} must contain at least one ASCII alphanumeric character")
    cleaned = _UNSAFE_TOKEN_CHARS_RE.sub("-", text)
    if not (cleaned[0].isascii() and cleaned[0].isalnum()):
        cleaned = f"id-{cleaned.lstrip('-._:')}"
    if len(cleaned) > 128:
        digest_suffix = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
        cleaned = f"{cleaned[:115]}-{digest_suffix}"
    return _token(cleaned, field)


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


def _write_exclusive_private_json(path_text: str, payload: Mapping[str, Any], *, flag: str) -> Path:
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
    closed = False
    try:
        view = memoryview(encoded)
        offset = 0
        while offset < len(view):
            written = os.write(fd, view[offset:])
            if written <= 0:
                raise OSError(f"short write on {flag}")
            offset += written
        os.close(fd)
        closed = True
    except BaseException as exc:
        if not closed:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            target.unlink()
        except OSError:
            pass
        if isinstance(exc, OSError):
            raise ValueError(f"{flag} could not be written completely") from exc
        raise
    return target


def _looks_like_legacy_doc_path(raw_value: Any) -> bool:
    if not isinstance(raw_value, str):
        return False
    if "\n" in raw_value or "\r" in raw_value or "\0" in raw_value or "\t" in raw_value:
        return False
    text = raw_value.strip()
    if not text or len(text) > 512 or text.startswith("#"):
        return False
    lowered = text.lower()
    if (
        text.startswith(_LOCAL_PATH_PREFIXES)
        or lowered.startswith("file:")
        or _WINDOWS_DRIVE_PATH_RE.match(text) is not None
    ):
        return True
    normalized_sep = text.replace("\\", "/")
    if _KNOWN_DOC_EXTENSION_RE.search(normalized_sep.lower()) is None:
        return False
    if any(ch in normalized_sep for ch in ("#", ">", "`", "*", "?", "!")) or ". " in normalized_sep:
        return False
    if "/" in normalized_sep:
        segments = normalized_sep.split("/")
        return all(bool(seg.strip()) for seg in segments)
    return not any(ch.isspace() for ch in normalized_sep)


def _extract_legacy_path_stem(raw_value: Any, *, strict_doc_path: bool) -> str | None:
    if not isinstance(raw_value, str):
        return None
    if "\n" in raw_value or "\r" in raw_value or "\0" in raw_value or "\t" in raw_value:
        return None
    text = raw_value.strip()
    if not text or len(text) > 512 or text.startswith("#"):
        return None
    normalized_sep = text.replace("\\", "/")
    if strict_doc_path:
        if not _looks_like_legacy_doc_path(raw_value):
            return None
    else:
        path_without_drive = (
            normalized_sep[2:]
            if _WINDOWS_DRIVE_PATH_RE.match(normalized_sep) is not None
            else normalized_sep
        )
        if ":" in path_without_drive:
            return None
        basename = normalized_sep.rsplit("/", 1)[-1]
        if _LEGACY_EXPLICIT_PATH_BASENAME_RE.fullmatch(basename) is None:
            return None
    stem = Path(normalized_sep).stem
    if not stem or stem in {".", ".."} or not _has_ascii_alnum(stem) or len(stem) > 128:
        return None
    try:
        return _normalize_legacy_token(stem, field="content_ref")
    except ValueError:
        return None


def _derive_legacy_content_ref(record: Mapping[str, Any], item_id: str) -> str:
    explicit = record.get("content_ref")
    if explicit is not None:
        return _normalize_legacy_token(explicit, field="content_ref")
    for explicit_path_key in ("draft_path", "essay_path"):
        stem = _extract_legacy_path_stem(record.get(explicit_path_key), strict_doc_path=False)
        if stem is not None:
            return stem
    for markdown_field_key in ("draft_markdown", "archived_source_markdown"):
        stem = _extract_legacy_path_stem(record.get(markdown_field_key), strict_doc_path=True)
        if stem is not None:
            return stem
    return _normalize_legacy_token(f"legacy-intake:{item_id}", field="content_ref")


def _normalize_digest_field(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must use sha256:<64 hex> or bare 64-char hex")
    candidate = value.strip().lower()
    if ENVELOPED_SHA256_PATTERN.fullmatch(candidate) is not None:
        return candidate
    if BARE_SHA256_PATTERN.fullmatch(candidate) is not None:
        return f"sha256:{candidate}"
    raise ValueError(f"{field} must use sha256:<64 hex> or bare 64-char hex")


def _extract_inline_draft_markdown(record: Mapping[str, Any]) -> str | None:
    raw_md = record.get("draft_markdown")
    if raw_md is None:
        return None
    if not isinstance(raw_md, str) or not raw_md.strip() or "\0" in raw_md:
        raise ValueError("draft_markdown must be a non-empty string without NUL when present")
    if _looks_like_legacy_doc_path(raw_md):
        return None
    return raw_md


def _derive_legacy_digest(record: Mapping[str, Any]) -> str:
    explicit_content_digest = (
        _normalize_digest_field(record["content_digest"], "content_digest")
        if record.get("content_digest") is not None
        else None
    )
    explicit_draft_digest = (
        _normalize_digest_field(record["draft_sha256"], "draft_sha256")
        if record.get("draft_sha256") is not None
        else None
    )
    if (
        explicit_content_digest is not None
        and explicit_draft_digest is not None
        and explicit_content_digest != explicit_draft_digest
    ):
        raise ValueError("content_digest and draft_sha256 must match when both are provided")

    inline_draft = _extract_inline_draft_markdown(record)
    inline_digest = (
        "sha256:" + hashlib.sha256(inline_draft.encode("utf-8")).hexdigest()
        if inline_draft is not None
        else None
    )
    explicit_digest = explicit_content_digest or explicit_draft_digest
    if explicit_digest is not None and inline_digest is not None and explicit_digest != inline_digest:
        raise ValueError("explicit draft digest does not match inline draft_markdown bytes")
    if explicit_digest is not None:
        return explicit_digest
    if inline_digest is not None:
        return inline_digest
    raise ValueError(
        "legacy intake item requires content_digest, draft_sha256, or inline draft_markdown to bind approval digest"
    )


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
    seen_origins: dict[str, str] = {}
    raw_refs = record.get("source_refs")
    if raw_refs is not None:
        if not isinstance(raw_refs, list) or any(not isinstance(entry, str) or not entry.strip() for entry in raw_refs):
            raise ValueError("source_refs must be a list of non-empty strings")
        for entry in raw_refs:
            normalized = _normalize_legacy_token(entry, field="source_ref")
            if normalized in seen_origins:
                raise ValueError("source_refs contains duplicate or colliding references after normalization")
            seen_origins[normalized] = entry
            refs.append(normalized)
    req_id = record.get("source_request_id")
    if req_id is not None:
        if not isinstance(req_id, str) or not req_id.strip():
            raise ValueError("source_request_id must be a non-empty string")
        cleaned_req_id = req_id.strip()
        _reject_local_path_value(cleaned_req_id, field="source_request_id")
        raw_req_ref = f"request:{cleaned_req_id}"
        req_token = _normalize_legacy_token(raw_req_ref, field="source_request_id")
        prior_origin = seen_origins.get(req_token)
        if prior_origin is not None:
            if prior_origin != raw_req_ref:
                raise ValueError("source_request_id collides with an existing normalized source_ref")
        else:
            seen_origins[req_token] = raw_req_ref
            refs.append(req_token)
    pr_url = record.get("source_pr")
    if pr_url is not None:
        if not isinstance(pr_url, str) or not pr_url.strip():
            raise ValueError("source_pr must be a public GitHub pull request URL")
        cleaned_pr = pr_url.strip()
        _reject_local_path_value(cleaned_pr, field="source_pr")
        from ..issue_fix.github_public import _REPO_PATTERN

        match = re.fullmatch(rf"https://github\.com/{_REPO_PATTERN.pattern}/pull/(\d+)/?", cleaned_pr)
        if match is None:
            raise ValueError("source_pr must match https://github.com/<owner>/<repo>/pull/<number>")
        pr_token = f"github-pr:{match.group(1)}"
        prior_origin = seen_origins.get(pr_token)
        if prior_origin is not None:
            if prior_origin not in {pr_token, cleaned_pr}:
                raise ValueError("source_pr collides with an existing normalized source_ref")
        else:
            seen_origins[pr_token] = pr_token
            refs.append(pr_token)
    return refs


def _reject_non_intake_legacy_hints(
    raw_record: Mapping[str, Any],
    *,
    expected_state: str | None = None,
) -> None:
    present_evidence = sorted(
        key for key in _NON_INTAKE_LEGACY_EVIDENCE_KEYS if raw_record.get(key) is not None
    )
    if present_evidence:
        raise ValueError(
            "legacy record carries unverified lifecycle or delivery evidence that cannot be migrated as fresh intake"
        )
    raw_status = raw_record.get("status")
    if raw_status is None:
        return
    if not isinstance(raw_status, str) or not raw_status.strip():
        raise ValueError("legacy status must be a non-empty string when present")
    lowered_status = raw_status.strip().lower()
    if _LEGACY_STATUS_FORMAT_RE.fullmatch(lowered_status) is None:
        raise ValueError(
            "legacy record status is unrecognized or non-ASCII; only known initial intake statuses may enter captured"
        )
    normalized_status = "_".join(
        tok for tok in _TOKEN_SPLIT_RE.split(lowered_status) if tok
    )
    if expected_state is not None:
        if normalized_status != expected_state:
            raise ValueError("legacy status conflicts with canonical lifecycle state")
        return
    if normalized_status not in _ALLOWED_LEGACY_INTAKE_STATUSES:
        raise ValueError(
            "legacy record status is not an allowed initial intake status; provide validated lifecycle fields"
        )


def _recover_unversioned_lifecycle_item(raw_record: Mapping[str, Any]) -> dict[str, Any]:
    candidate: dict[str, Any] = {
        key: raw_record[key] for key in raw_record if key in _ITEM_KEYS
    }
    candidate["schema_version"] = CONTENT_OPS_ITEM_SCHEMA_VERSION
    for null_key in _DEFAULTABLE_NULL_LIFECYCLE_KEYS:
        candidate.setdefault(null_key, None)
    if "autopublish_allowed" not in candidate:
        candidate["autopublish_allowed"] = False

    for token_field in ("item_id", "channel", "content_ref"):
        field_val = candidate.get(token_field)
        if isinstance(field_val, str) and field_val.strip():
            _reject_local_path_value(field_val, field=token_field)
    raw_sources = candidate.get("source_refs")
    if not isinstance(raw_sources, list):
        raise ValueError("unversioned lifecycle item requires source_refs list")
    for entry in raw_sources:
        if isinstance(entry, str) and entry.strip():
            _reject_local_path_value(entry, field="source_ref")

    canonical = _require_item(candidate)
    derived_digest = _derive_legacy_digest(raw_record)
    if derived_digest != canonical["content_digest"]:
        raise ValueError("unversioned lifecycle item content_digest conflicts with raw draft evidence")
    if _timestamp_value(canonical["updated_at"], "updated_at") < _timestamp_value(
        canonical["created_at"], "created_at"
    ):
        raise ValueError("updated_at must not precede created_at")
    _reject_non_intake_legacy_hints(raw_record, expected_state=str(canonical["state"]))
    return canonical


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

    if any(key in raw_record for key in _LIFECYCLE_RECORD_KEYS):
        canonical = _recover_unversioned_lifecycle_item(raw_record)
        preserved = {
            k: v
            for k, v in raw_record.items()
            if k not in _ITEM_KEYS or canonical.get(k) != v
        }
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

    _reject_non_intake_legacy_hints(raw_record)

    raw_id = raw_record.get("item_id")
    if raw_id is None:
        raw_id = fallback_stem
    elif not isinstance(raw_id, str) or not raw_id.strip():
        raise ValueError("item_id must be a non-empty string")
    if not isinstance(raw_id, str) or not raw_id.strip():
        raise ValueError("legacy intake item requires item_id or fallback_stem")
    item_id = _normalize_legacy_token(raw_id, field="item_id")
    created_at = _timestamp(raw_record.get("created_at"), "created_at")

    raw_channel = raw_record.get("channel")
    raw_channels = raw_record.get("channels")
    if raw_channel is not None and raw_channels is not None:
        raise ValueError("legacy intake item must not specify both channel and channels")
    if raw_channel is not None:
        channel = _normalize_legacy_token(raw_channel, field="channel")
    elif raw_channels is not None:
        if (
            not isinstance(raw_channels, list)
            or not raw_channels
            or any(not isinstance(ch, str) or not ch.strip() for ch in raw_channels)
        ):
            raise ValueError("channels must be a non-empty list of non-empty strings")
        normalized_channels: list[str] = []
        seen_channels: set[str] = set()
        for ch in raw_channels:
            norm_ch = _normalize_legacy_token(ch, field="channel")
            if norm_ch in seen_channels:
                raise ValueError("channels contains duplicate or colliding channel tokens")
            seen_channels.add(norm_ch)
            normalized_channels.append(norm_ch)
        joined_channels = "_and_".join(normalized_channels)
        if len(joined_channels) > 128:
            raise ValueError("channels combined token exceeds 128-character canonical channel limit")
        channel = _token(joined_channels, "channel")
    else:
        channel = "unspecified_channel"
    item_kind = _derive_legacy_item_kind(raw_record, item_id=item_id, channel=channel)
    content_ref = _derive_legacy_content_ref(raw_record, item_id)
    content_digest = _derive_legacy_digest(raw_record)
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

    promoted_keys = {
        "item_id",
        "item_kind",
        "channel",
        "content_digest",
        "content_ref",
        "source_refs",
        "created_at",
        "updated_at",
        "autopublish_allowed",
    }
    preserved = {
        k: v
        for k, v in raw_record.items()
        if k not in promoted_keys or canonical.get(k) != v
    }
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
    lowered = cleaned.lower()
    if any(
        marker in lowered
        for marker in (*_LOCAL_PATH_MARKERS, "file:")
    ):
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
        if args.output_item_json is not None and args.sidecar_json is not None:
            out_candidate = _expand_safe_path(args.output_item_json, flag="--output-item-json")
            side_candidate = _expand_safe_path(args.sidecar_json, flag="--sidecar-json")
            out_resolved = out_candidate.parent.resolve(strict=False) / out_candidate.name
            side_resolved = side_candidate.parent.resolve(strict=False) / side_candidate.name
            if out_resolved == side_resolved:
                raise ValueError("--output-item-json and --sidecar-json must target distinct file paths")
        written_item_path: Path | None = None
        wrote_files = False
        try:
            if args.output_item_json is not None:
                written_item_path = _write_exclusive_private_json(
                    args.output_item_json,
                    result["item"],
                    flag="--output-item-json",
                )
                wrote_files = True
            if args.sidecar_json is not None:
                sidecar_payload = {
                    "item_id": result["item"]["item_id"],
                    "migration_status": result["migration_status"],
                    "preserved_private_fields": result["preserved_private_fields"],
                }
                _write_exclusive_private_json(args.sidecar_json, sidecar_payload, flag="--sidecar-json")
                wrote_files = True
        except BaseException:
            if written_item_path is not None:
                try:
                    written_item_path.unlink()
                except OSError:
                    pass
            raise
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
