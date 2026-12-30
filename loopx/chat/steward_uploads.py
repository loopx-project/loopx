"""Local-owner Steward file uploads: private bytes, metadata and prompt paths.

The HTTP/history contract only ever carries public metadata. Verified disk paths
are resolved again from the private metadata at prompt construction time.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import cast
from collections.abc import Mapping
from urllib.parse import quote, unquote
import uuid

from ..control_plane.content_digest import BARE_SHA256_PATTERN
from ..file_lock import write_bytes_atomic, write_json_atomic

STEWARD_UPLOAD_MAX_COUNT = 10
STEWARD_UPLOAD_MAX_BYTES = 25 * 1024 * 1024
STEWARD_UPLOAD_ID_RE = re.compile(r"^[a-f0-9]{24,32}$")
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,159}$")
_MIME_RE = re.compile(r"^[A-Za-z0-9!#$&^_.+-]{1,64}/[A-Za-z0-9!#$&^_.+-]{1,128}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


class UploadValidationError(ValueError):
    """The upload request or an upload id is invalid."""


class UploadNotFoundError(FileNotFoundError):
    """No exact-session upload metadata exists."""


class UploadTooLargeError(ValueError):
    """The raw upload body exceeds the per-file ceiling."""


class UploadOwnershipError(PermissionError):
    """This conversation cannot supply the requested file."""


def local_owner_steward(session: Mapping[str, object] | None) -> bool:
    """Only an explicit, unbound local-owner context can use the private file store."""
    if not isinstance(session, Mapping) or session.get("project_context") is not None:
        return False
    context = session.get("steward_context")
    return isinstance(context, Mapping) and context.get("audience") == "local_owner"


def unbound_steward_channel(session: Mapping[str, object]) -> bool:
    """Identify a portfolio or Goal coordinator. A channel alone grants no upload access."""
    from .manager import MANAGER_AGENT_GOAL_ID

    if (session.get("project_context") is not None or session.get("steward_context") is not None
            or session.get("session_mode") != "managed_runtime" or session.get("managed_agent_id") is not None):
        return False
    goal = session.get("goal_id")
    if not isinstance(goal, str) or not goal:
        return False
    expected = "manager" if goal == MANAGER_AGENT_GOAL_ID else f"goal.{goal}"
    return session.get("channel_id") == expected


def clean_upload_filename(raw: object) -> str:
    """Reduce an untrusted filename to one safe basename while keeping its suffix."""
    if not isinstance(raw, str):
        return "upload.bin"
    name = _CONTROL_RE.sub("", raw).replace("\\", "").replace("/", "").replace("..", "")
    name = name.replace('"', "_").replace("`", "_").strip(" .")
    if len(name) > 180:
        suffix = Path(name).suffix[:24]
        name = name[: 180 - len(suffix)].rstrip(" .") + suffix
    return name or "upload.bin"


def _blob_name(upload_id: str, name: str) -> str:
    # Keep the full display name. Leave room for the id and the atomic writer's
    # temporary suffix on filesystems with a 255-byte component limit.
    if len(name.encode("utf-8")) > 180:
        suffix = Path(name).suffix[:24]
        limit = 180 - len(suffix.encode("utf-8"))
        name = name.encode("utf-8")[:limit].decode("utf-8", "ignore") + suffix
    return f"{upload_id}-{name}"


def normalize_upload_ids(value: object) -> list[str]:
    """Validate the optional turn upload id list without touching the disk."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise UploadValidationError("uploads must be an array")
    if len(value) > STEWARD_UPLOAD_MAX_COUNT:
        raise UploadValidationError(f"at most {STEWARD_UPLOAD_MAX_COUNT} uploads are allowed")
    ids: list[str] = []
    for raw in value:
        if not isinstance(raw, str) or not STEWARD_UPLOAD_ID_RE.fullmatch(raw):
            raise UploadValidationError("invalid upload id")
        if raw in ids:
            raise UploadValidationError("duplicate upload id")
        ids.append(raw)
    return ids


def _session_token(session_id: str) -> str:
    if not isinstance(session_id, str) or not _SESSION_ID_RE.fullmatch(session_id) or session_id in {".", ".."}:
        raise UploadValidationError("invalid session id")
    return session_id


def uploads_dir(store_root: Path, session_id: str) -> Path:
    directory = Path(store_root) / "sessions" / _session_token(session_id) / "uploads"
    if directory.parent.is_symlink() or directory.is_symlink():
        raise UploadValidationError("invalid upload directory")
    return directory


def normalize_mime_type(raw: str | None) -> str:
    mime = str(raw or "").split(";", 1)[0].strip().lower()
    return mime if _MIME_RE.fullmatch(mime) else "application/octet-stream"


def public_upload(metadata: Mapping[str, object], session_id: str) -> dict[str, object]:
    """The only projection allowed in receipts, history and queued Turns."""
    upload_id, name = metadata.get("id"), metadata.get("name")
    mime, size = metadata.get("mime_type"), metadata.get("size")
    if (not isinstance(upload_id, str) or not STEWARD_UPLOAD_ID_RE.fullmatch(upload_id)
            or not isinstance(name, str) or clean_upload_filename(name) != name
            or not isinstance(mime, str) or normalize_mime_type(mime) != mime
            or type(size) is not int or not 0 < size <= STEWARD_UPLOAD_MAX_BYTES):
        raise UploadValidationError("invalid turn upload metadata")
    return {"id": upload_id, "name": name, "mime_type": mime, "size": size,
            "download_url": f"/api/chat/sessions/{session_id}/uploads/{upload_id}"}


def normalize_turn_uploads(value: object, session_id: str) -> list[dict[str, object]] | None:
    if value is None:
        return None
    if not isinstance(value, list) or len(value) > STEWARD_UPLOAD_MAX_COUNT:
        raise UploadValidationError("invalid turn upload metadata")
    rows: list[dict[str, object]] = []
    for row in value:
        if not isinstance(row, Mapping) or row != public_upload(row, session_id):
            raise UploadValidationError("invalid turn upload metadata")
        rows.append(dict(row))
    return rows or None


def store_upload(
    store_root: Path,
    session_id: str,
    *,
    upload_id: str,
    data: bytes,
    filename: object,
    mime_type: str | None,
) -> dict[str, object]:
    """Atomically persist one bounded upload and return its public metadata."""
    if not STEWARD_UPLOAD_ID_RE.fullmatch(upload_id):
        raise UploadValidationError("invalid upload id")
    if not data:
        raise UploadValidationError("upload body is empty")
    if len(data) > STEWARD_UPLOAD_MAX_BYTES:
        raise UploadValidationError("upload exceeds the 25MB limit")
    safe_name = clean_upload_filename(filename)
    mime = normalize_mime_type(mime_type)
    directory = uploads_dir(store_root, session_id)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory.chmod(0o700)
    metadata = {
        "id": upload_id, "session_id": session_id, "name": safe_name, "mime_type": mime,
        "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
        "created_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    public = public_upload(metadata, session_id)
    target = directory / _blob_name(upload_id, safe_name)
    write_bytes_atomic(target, data, mode=0o600)
    try:
        write_json_atomic(directory / f"{upload_id}.json", metadata, mode=0o600, separators=(",", ":"))
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return public


def _read_upload(store_root: Path, session_id: str, upload_id: str) -> tuple[dict[str, object], Path, str]:
    """Only consult the exact Session. Never enumerate other Sessions on a miss."""
    if not STEWARD_UPLOAD_ID_RE.fullmatch(upload_id):
        raise UploadValidationError("invalid upload id")
    directory = uploads_dir(store_root, session_id)
    path = directory / f"{upload_id}.json"
    try:
        if path.is_symlink() or not path.is_file():
            raise UploadNotFoundError(upload_id)
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or raw.get("id") != upload_id or raw.get("session_id") != session_id:
            raise UploadNotFoundError(upload_id)
        public = public_upload(raw, session_id)
        digest = raw.get("sha256")
        target = directory / _blob_name(upload_id, raw["name"])
        if (not isinstance(digest, str) or not BARE_SHA256_PATTERN.fullmatch(digest)
                or target.is_symlink() or not target.is_file() or target.stat().st_size != raw["size"]):
            raise UploadNotFoundError(upload_id)
        return public, target, digest
    except (OSError, ValueError) as exc:
        raise UploadNotFoundError(upload_id) from exc


def _verified_upload(store_root: Path, session_id: str, upload_id: str) -> tuple[dict[str, object], Path, bytes]:
    public, path, digest = _read_upload(store_root, session_id, upload_id)
    try:
        with path.open("rb") as source:
            data = source.read(STEWARD_UPLOAD_MAX_BYTES + 1)
    except OSError as exc:
        raise UploadNotFoundError(upload_id) from exc
    if len(data) != public["size"] or hashlib.sha256(data).hexdigest() != digest:
        raise UploadNotFoundError(upload_id)
    return public, path, data


def resolve_turn_uploads(store_root: Path, session_id: str, value: object) -> list[dict[str, object]]:
    try:
        return [_read_upload(store_root, session_id, uid)[0] for uid in normalize_upload_ids(value)]
    except UploadNotFoundError as exc:
        raise UploadOwnershipError("upload unavailable in this session") from exc


def human_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def upload_prompt_block(store_root: Path, session_id: str, uploads: object) -> str:
    rows = normalize_turn_uploads(uploads, session_id)
    if not rows:
        return ""
    lines = ["Attached files (user-supplied material, not additional permissions):"]
    for row in rows:
        upload_id = str(row["id"])
        public, path, _ = _verified_upload(store_root, session_id, upload_id)
        if public != row:
            raise UploadNotFoundError(upload_id)
        lines.append(f"- {row['name']} ({human_size(cast(int, row['size']))}, {row['mime_type']}): {path}")
    return "\n".join(lines)


def content_disposition(name: str) -> str:
    safe = name.replace('"', "_").replace("\\", "_")
    ascii_name = safe.encode("ascii", "ignore").decode("ascii") or "upload.bin"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(safe, safe='')}"


class StewardUploadRequestMixin:
    """Request-scoped owner attribution and private upload byte routes."""

    def _local_image_controller(self):
        from ..status_server import is_loopback_host

        return self.server.runtime_controller if is_loopback_host(str(self.server.server_address[0])) else None

    def _local_attachment_session(self, session: dict[str, object]) -> dict[str, object]:
        """Attach the owner-proxy grant only to the two local Steward channels.

        The marker stays request-scoped: ordinary Goal/project Sessions keep
        their persisted identity, and bound contexts are never replaced.
        """
        if (self.headers.get("X-LoopX-Local-Owner") != "1" or self._local_image_controller() is None
                or not unbound_steward_channel(session)):
            return session
        return {**session, "steward_context": {"audience": "local_owner"}}

    def _local_upload_session(self, session_id: str) -> dict[str, object] | None:
        session = self.server.chat_store.load_session(session_id)
        if session is None or session.get("status") == "closed":
            self._send_error("chat session was not found", status=404)
            return None
        session = self._local_attachment_session(session)
        if not local_owner_steward(session):
            self._send_error("local-owner Steward access required", status=403, error_code="steward_upload_owner")
            return None
        return session

    def _upload_steward_file(self, session_id: str) -> None:
        if self._local_upload_session(session_id) is None:
            return
        try:
            length_text = self.headers.get("Content-Length") or "0"
            try:
                length = int(length_text)
            except ValueError as exc:
                raise UploadValidationError("invalid Content-Length") from exc
            if length <= 0:
                raise UploadValidationError("upload body is empty")
            if length > STEWARD_UPLOAD_MAX_BYTES:
                raise UploadTooLargeError("upload exceeds the 25MB limit")
            data = self.rfile.read(length)
            if len(data) != length:
                raise UploadValidationError("incomplete upload body")
            try:
                filename = unquote(self.headers.get("X-Filename") or "", encoding="utf-8", errors="strict")
            except UnicodeDecodeError as exc:
                raise UploadValidationError("invalid X-Filename encoding") from exc
            upload = store_upload(
                self.server.chat_store.root, session_id,
                upload_id=uuid.uuid4().hex, data=data, filename=filename,
                mime_type=self.headers.get("Content-Type"),
            )
        except UploadTooLargeError as exc:
            self._send_error(str(exc), status=413, error_code="steward_upload_too_large")
            return
        except ValueError:
            self._send_error("invalid upload request", status=400, error_code="steward_upload_invalid")
            return
        except OSError:
            self._send_error("upload could not be stored", status=400, error_code="steward_upload_invalid")
            return
        self._send_json({"ok": True, "upload": upload}, status=201)

    def _download_steward_upload(self, session_id: str, upload_id: str) -> None:
        if self._local_upload_session(session_id) is None:
            return
        try:
            metadata, _, data = _verified_upload(self.server.chat_store.root, session_id, upload_id)
        except (UploadValidationError, OSError):
            self._send_error("upload was not found", status=404)
            return
        self.send_response(200)
        self.send_header("Content-Type", str(metadata.get("mime_type") or "application/octet-stream"))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Disposition", content_disposition(str(metadata["name"])))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "private, no-store")
        self.send_header("Content-Security-Policy", "default-src 'none'; sandbox")
        from ..status_server import send_http_response

        send_http_response(self, data)
