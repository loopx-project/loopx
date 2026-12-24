from __future__ import annotations

import errno
import json
import os
import re
import stat
from collections.abc import Iterable, Mapping
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

from ...file_lock import exclusive_file_lock, write_json_atomic
from ..runtime.private_permissions import protect_private_path
from .model_behavior_qualification import build_model_behavior_actor_request


MODEL_BEHAVIOR_RETAINED_CASE_SCHEMA_VERSION = "model_behavior_retained_case_v0"
MODEL_BEHAVIOR_RETAINED_STORE_SCHEMA_VERSION = "model_behavior_retained_store_v0"
MAX_RETAINED_CASE_BYTES = 131_072
MAX_RETAINED_CASE_FILE_BYTES = MAX_RETAINED_CASE_BYTES * 2
MAX_RETAINED_CASES = 24

_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{2,95}$")
_SOURCE_KINDS = {"real_quota_shadow", "owner_approved_public_fixture"}
_CASE_FIELDS = {
    "schema_version",
    "case_id",
    "source_kind",
    "recorded_at",
    "packet_digest",
    "full_packet",
    "retention_boundary",
}


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _digest(value: Any) -> str:
    return "sha256:" + sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _identifier(value: str, *, field: str) -> str:
    text = str(value or "").strip()
    if not _ID_PATTERN.fullmatch(text):
        raise ValueError(f"{field} must be a compact public-safe identifier")
    return text


def _recorded_at(value: str) -> str:
    text = str(value or "").strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("recorded_at must be an ISO timestamp") from None
    if parsed.tzinfo is None:
        raise ValueError("recorded_at must include a timezone")
    return text


def _validate_packet(packet: Mapping[str, Any], *, case_id: str) -> dict[str, Any]:
    decoded = json.loads(_canonical_json(dict(packet)))
    if not isinstance(decoded, dict):
        raise ValueError("retained full packet must be an object")
    normalized: dict[str, Any] = {str(key): value for key, value in decoded.items()}
    build_model_behavior_actor_request(
        normalized,
        qualification_id=f"retain-{case_id}",
        arm="full_packet",
    )
    if len(_canonical_json(normalized).encode("utf-8")) > MAX_RETAINED_CASE_BYTES:
        raise ValueError("retained full packet exceeds the size limit")
    return normalized


def build_model_behavior_retained_case(
    full_packet: Mapping[str, Any],
    *,
    case_id: str,
    source_kind: str,
    recorded_at: str,
) -> dict[str, Any]:
    normalized_id = _identifier(case_id, field="case_id")
    if source_kind not in _SOURCE_KINDS:
        raise ValueError("source_kind is not allowed for retained model behavior cases")
    packet = _validate_packet(full_packet, case_id=normalized_id)
    return {
        "schema_version": MODEL_BEHAVIOR_RETAINED_CASE_SCHEMA_VERSION,
        "case_id": normalized_id,
        "source_kind": source_kind,
        "recorded_at": _recorded_at(recorded_at),
        "packet_digest": _digest(packet),
        "full_packet": packet,
        "retention_boundary": {
            "local_runtime_only": True,
            "public_safe_packet_required": True,
            "model_response_retained": False,
            "conversation_retained": False,
            "credential_metadata_retained": False,
            "repository_commit_allowed": False,
        },
    }


def normalize_model_behavior_retained_case(raw: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ValueError("retained case must be an object")
    unknown = sorted(set(raw) - _CASE_FIELDS)
    if unknown:
        raise ValueError(f"unknown retained case field(s): {', '.join(unknown)}")
    if raw.get("schema_version") != MODEL_BEHAVIOR_RETAINED_CASE_SCHEMA_VERSION:
        raise ValueError("retained case schema is not supported")
    packet = raw.get("full_packet")
    if not isinstance(packet, Mapping):
        raise ValueError("retained case full_packet must be an object")
    normalized = build_model_behavior_retained_case(
        packet,
        case_id=str(raw.get("case_id") or ""),
        source_kind=str(raw.get("source_kind") or ""),
        recorded_at=str(raw.get("recorded_at") or ""),
    )
    if raw.get("packet_digest") != normalized["packet_digest"]:
        raise ValueError("retained case packet digest does not match")
    if raw.get("retention_boundary") != normalized["retention_boundary"]:
        raise ValueError("retained case boundary contract does not match")
    return normalized


def _is_reparse_point(st: os.stat_result) -> bool:
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400)


def _store_directory_chain(
    runtime_root: Path, goal_id: str
) -> tuple[Path, tuple[Path, Path, Path, Path]]:
    normalized_goal_id = _identifier(goal_id, field="goal_id")
    root = runtime_root.expanduser().resolve()
    for candidate in (root, *root.parents):
        if (candidate / ".git").exists():
            raise ValueError(
                "retained case runtime root must be outside a git worktree"
            )
    goals_dir = root / "goals"
    goal_dir = goals_dir / normalized_goal_id
    behavior_dir = goal_dir / "model-behavior"
    store_dir = behavior_dir / "retained-cases"
    return root, (goals_dir, goal_dir, behavior_dir, store_dir)


def _store_directory(runtime_root: Path, goal_id: str) -> Path:
    _, chain = _store_directory_chain(runtime_root, goal_id)
    return chain[-1]


def _ensure_safe_store_directory(runtime_root: Path, goal_id: str) -> Path:
    root, chain = _store_directory_chain(runtime_root, goal_id)
    root.mkdir(parents=True, exist_ok=True)
    for directory in chain:
        try:
            st = os.lstat(directory)
        except FileNotFoundError:
            directory.mkdir(exist_ok=True, mode=0o700)
            st = os.lstat(directory)
        if _is_reparse_point(st):
            raise ValueError("retained case store must not be a symlink")
        if not stat.S_ISDIR(st.st_mode):
            raise ValueError("retained case store must be a directory")
    store = chain[-1]
    protect_private_path(store, directory=True)
    return store


def _existing_safe_store_directory(runtime_root: Path, goal_id: str) -> Path | None:
    _, chain = _store_directory_chain(runtime_root, goal_id)
    for directory in chain:
        try:
            st = os.lstat(directory)
        except FileNotFoundError:
            return None
        if _is_reparse_point(st):
            raise ValueError("retained case store must not be a symlink")
        if not stat.S_ISDIR(st.st_mode):
            raise ValueError("retained case store must be a directory")
    return chain[-1]


def _require_regular_case_target(target: Path) -> bool:
    try:
        st = os.lstat(target)
    except FileNotFoundError:
        return False
    if _is_reparse_point(st):
        raise ValueError("retained case target must not be a symlink")
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("retained case target must be a regular file")
    return True


def _read_regular_case_json(store: Path, filename: str) -> dict[str, Any]:
    no_follow = getattr(os, "O_NOFOLLOW", 0)
    o_directory = getattr(os, "O_DIRECTORY", 0)
    o_nonblock = getattr(os, "O_NONBLOCK", 0)
    symlink_errnos = {errno.ELOOP, getattr(errno, "EMLINK", errno.ELOOP)}
    if no_follow:
        flags = os.O_RDONLY | no_follow | o_nonblock
        dir_fd: int | None = None
        fd = -1
        try:
            if o_directory and os.open in os.supports_dir_fd:
                dir_fd = os.open(store, os.O_RDONLY | o_directory | no_follow)
                fd = os.open(filename, flags, dir_fd=dir_fd)
            else:
                fd = os.open(store / filename, flags)
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError("retained case files must be regular files")
            if st.st_size > MAX_RETAINED_CASE_FILE_BYTES:
                raise ValueError("retained case file exceeds the size limit")
            handle = os.fdopen(fd, "rb")
            fd = -1
            with handle:
                raw = handle.read(MAX_RETAINED_CASE_FILE_BYTES + 1)
        except OSError as exc:
            if exc.errno in symlink_errnos:
                raise ValueError("retained case files must not be symlinks") from None
            if exc.errno == errno.EISDIR:
                raise ValueError("retained case files must be regular files") from None
            raise
        finally:
            if fd >= 0:
                os.close(fd)
            if dir_fd is not None:
                os.close(dir_fd)
    else:
        path = store / filename
        linfo = os.lstat(path)
        if _is_reparse_point(linfo):
            raise ValueError("retained case files must not be symlinks")
        if not stat.S_ISREG(linfo.st_mode):
            raise ValueError("retained case files must be regular files")
        if linfo.st_size > MAX_RETAINED_CASE_FILE_BYTES:
            raise ValueError("retained case file exceeds the size limit")
        with open(path, "rb") as handle:
            finfo = os.fstat(handle.fileno())
            if not stat.S_ISREG(finfo.st_mode) or (finfo.st_dev, finfo.st_ino) != (
                linfo.st_dev,
                linfo.st_ino,
            ):
                raise ValueError("retained case files must be regular files")
            if finfo.st_size > MAX_RETAINED_CASE_FILE_BYTES:
                raise ValueError("retained case file exceeds the size limit")
            raw = handle.read(MAX_RETAINED_CASE_FILE_BYTES + 1)

    if len(raw) > MAX_RETAINED_CASE_FILE_BYTES:
        raise ValueError("retained case file exceeds the size limit")
    decoded = json.loads(raw.decode("utf-8"))
    if not isinstance(decoded, dict):
        raise ValueError("retained case must be an object")
    return decoded


def write_model_behavior_retained_case(
    case: Mapping[str, Any],
    *,
    runtime_root: Path,
    goal_id: str,
) -> dict[str, Any]:
    """Atomically write one explicit local-runtime case with mode 0600."""

    normalized = normalize_model_behavior_retained_case(case)
    store = _ensure_safe_store_directory(runtime_root, goal_id)
    with exclusive_file_lock(
        store / ".store",
        operation="model_behavior_retained_case_write",
    ):
        verified_store = _existing_safe_store_directory(runtime_root, goal_id)
        if verified_store is None or verified_store != store:
            raise ValueError("retained case store is unavailable")
        filename = f"{normalized['case_id']}.json"
        target = store / filename
        target_exists = _require_regular_case_target(target)
        existing_paths = sorted(store.glob("*.json"))
        if target_exists:
            existing = normalize_model_behavior_retained_case(
                _read_regular_case_json(store, filename)
            )
            if existing != normalized:
                raise ValueError(
                    "retained case id already exists with different content"
                )
            protect_private_path(target)
            return {
                "schema_version": MODEL_BEHAVIOR_RETAINED_STORE_SCHEMA_VERSION,
                "case_id": normalized["case_id"],
                "packet_digest": normalized["packet_digest"],
                "created": False,
                "case_count": len(existing_paths),
            }
        if len(existing_paths) >= MAX_RETAINED_CASES:
            raise ValueError("retained case store reached its case limit")
        write_json_atomic(target, normalized, mode=0o600, indent=2, sort_keys=True)
        protect_private_path(target)
        return {
            "schema_version": MODEL_BEHAVIOR_RETAINED_STORE_SCHEMA_VERSION,
            "case_id": normalized["case_id"],
            "packet_digest": normalized["packet_digest"],
            "created": True,
            "case_count": len(existing_paths) + 1,
        }


def load_model_behavior_retained_cases(
    *,
    runtime_root: Path,
    goal_id: str,
) -> list[dict[str, Any]]:
    store = _existing_safe_store_directory(runtime_root, goal_id)
    if store is None:
        return []
    paths = sorted(store.glob("*.json"))
    if len(paths) > MAX_RETAINED_CASES:
        raise ValueError("retained case store exceeds its case limit")
    cases = []
    for path in paths:
        normalized = normalize_model_behavior_retained_case(
            _read_regular_case_json(store, path.name)
        )
        if path.stem != normalized["case_id"]:
            raise ValueError("retained case filename does not match case_id")
        cases.append(normalized)
    return cases


def retained_cases_as_corpus_inputs(
    cases: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    return [
        {
            "case_id": normalized["case_id"],
            "packet": normalized["full_packet"],
        }
        for case in cases
        for normalized in [normalize_model_behavior_retained_case(case)]
    ]
