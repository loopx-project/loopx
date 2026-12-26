"""Wire validation for bounded Chat images and UTF-8 source documents."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import uuid
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict

from ..capabilities.native_chat.file_discovery_media import (
    CHAT_IMAGE_MAX_BYTES,
    CHAT_IMAGE_MAX_COUNT,
    CHAT_IMAGE_MAX_MB,
    CHAT_IMAGE_MAX_TOTAL_BYTES,
    CHAT_IMAGE_MAX_TOTAL_MB,
)
from .steward_uploads import local_owner_steward, unbound_steward_channel

if TYPE_CHECKING:
    from .runtime import ChatRuntimeController


CHAT_IMAGE_TYPES = {"image/gif", "image/jpeg", "image/png", "image/webp"}
# Images travel as base64 inside the JSON turn request. Keep the existing
# non-image envelope budget; only this transport receives the image allowance.
CHAT_JSON_MAX_BYTES = 64_000
CHAT_TURN_MAX_BODY_BYTES = (
    CHAT_JSON_MAX_BYTES
    + ((CHAT_IMAGE_MAX_TOTAL_BYTES + 2) // 3) * 4
    + CHAT_IMAGE_MAX_COUNT * (len("data:image/jpeg;base64,") + 4)
)
_CHAT_IMAGE_DATA_URL = re.compile(
    r"^data:(image/(?:gif|jpeg|png|webp));base64,([A-Za-z0-9+/=]+)$"
)


def validate_chat_turn_envelope(body: dict[str, Any]) -> None:
    """Image data must not subsidize oversized text or attachment metadata."""
    envelope = dict(body)
    attachments = body.get("attachments")
    if isinstance(attachments, list):
        envelope["attachments"] = [
            {key: value for key, value in raw.items() if key != "data_url"
             or not str(raw.get("data_url", "")).startswith("data:image/")}
            if isinstance(raw, dict) else raw
            for raw in attachments
        ]
    if len(json.dumps(envelope, ensure_ascii=False).encode("utf-8")) > CHAT_JSON_MAX_BYTES:
        raise ValueError("message and attachment metadata exceed the 64KB limit")


def _local_managed(session: Mapping[str, object]) -> bool:
    project = session.get("project_context")
    return (session.get("session_mode") == "managed_runtime" and session.get("steward_context") is None
            and (project is None or isinstance(project, Mapping) and project.get("audience") == "local_owner"))


def steward_image_runtime(session: Mapping[str, object]) -> str | None:
    """Resolve an OAR route for a local-owner Steward without broadening Goal membership."""
    from .endpoint_catalog import OAR_CHAT_ADAPTER_KIND, OAR_CHAT_RUNTIME_BY_AGENT_ID

    if session.get("adapter_kind") != OAR_CHAT_ADAPTER_KIND:
        return None
    if not (local_owner_steward(session) or unbound_steward_channel(session)):
        return None
    agent = session.get("agent_id")
    if not isinstance(agent, str):
        return None
    if agent in OAR_CHAT_RUNTIME_BY_AGENT_ID:
        return OAR_CHAT_RUNTIME_BY_AGENT_ID[agent]["runtime_id"]
    return {"codex": "codex", "claude": "claude", "claude-code": "claude"}.get(agent)


def _steward_native_image_adapter(session: Mapping[str, object]) -> bool:
    return local_owner_steward(session) and (
        session.get("agent_id") == "codex" and session.get("adapter_kind") == "codex_app_server"
        or session.get("agent_id") == "claude-code" and session.get("adapter_kind") == "claude_code_cli"
    )


def supports_steering_images(
    session: Mapping[str, object],
    controller: ChatRuntimeController | None = None,
) -> bool:
    """Image steering requires Codex app-server or a live image-steerable OAR session."""
    from .oar_chat_adapter import OarChatAdapter

    if (_local_managed(session) and session.get("agent_id") == "codex"
            and session.get("adapter_kind") == "codex_app_server"):
        return True
    if controller is None:
        return False
    runtime = managed_image_runtime(session)
    if not runtime:
        return False
    with controller.lock:
        adapter = controller.adapters.get(str(session.get("session_id")))
    return bool(
        isinstance(adapter, OarChatAdapter)
        and adapter.runtime_id == runtime
        and adapter.accepts_steering_images
        and adapter.healthcheck()
    )


def managed_image_runtime(session: Mapping[str, object]) -> str | None:
    """Resolve a local member's OAR route. The opened session must also accept images."""
    from .endpoint_catalog import (
        MANAGED_OAR_RUNTIME_BY_AGENT_ID, MANAGED_UNRESTRICTED_OAR_AGENT_IDS, OAR_CHAT_ADAPTER_KIND,
    )

    agent = session.get("agent_id")
    if (not _local_managed(session) or not session.get("managed_agent_id")
            or session.get("adapter_kind") != OAR_CHAT_ADAPTER_KIND
            or not isinstance(agent, str) or agent not in MANAGED_UNRESTRICTED_OAR_AGENT_IDS
            or session.get("executor_endpoint_id") != agent):
        return None
    return MANAGED_OAR_RUNTIME_BY_AGENT_ID[agent]["runtime_id"]


def local_image_capabilities(
    session: Mapping[str, object], controller: ChatRuntimeController | None,
) -> dict[str, bool]:
    """Use the same live capability for history and admission without waking a parked host."""
    from .oar_chat_adapter import OarChatAdapter

    if controller is None:
        return {}
    if supports_steering_images(session, controller):
        return {"steering_images": True, "input_images": True}
    runtime = managed_image_runtime(session) or steward_image_runtime(session)
    native_steward = _steward_native_image_adapter(session)
    if not runtime and not native_steward:
        return {}
    with controller.lock:
        adapter = controller.adapters.get(str(session.get("session_id")))
    if native_steward and session.get("agent_id") == "claude-code":
        # A cold Claude session is rechecked during launch; a live one must
        # already have advertised OAR image input.
        if adapter is not None and not getattr(adapter, "accepts_images", False):
            return {}
        return {"input_images": True}
    if native_steward:
        return {"input_images": True}
    # A cold session can resume on demand. Dispatch rechecks the new handshake.
    if adapter is not None and not (
        isinstance(adapter, OarChatAdapter) and adapter.runtime_id == runtime and adapter.accepts_images
    ):
        return {}
    return {"input_images": True}


def steering_image_digest(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()


def steering_images(value: Any) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Bind retries to ordered bytes and names, independent of temporary picker IDs."""
    images = normalize_chat_image_attachments(value)
    fingerprints = []
    for index, image in enumerate(images):
        digest = steering_image_digest(image["data_url"])
        image["id"] = f"steer-{index}-{digest}"
        fingerprints.append({"sha256": digest, "name_sha256": hashlib.sha256(image["name"].encode()).hexdigest()})
    return images, fingerprints


def _compact_text(value: Any, *, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit].strip()


def normalize_chat_image_attachments(value: Any) -> list[dict[str, Any]]:
    if value is None or value == "":
        return []
    if not isinstance(value, list):
        raise ValueError("attachments must be an array")
    if len(value) > CHAT_IMAGE_MAX_COUNT:
        raise ValueError(
            f"at most {CHAT_IMAGE_MAX_COUNT} image attachments are allowed"
        )
    normalized: list[dict[str, Any]] = []
    total_bytes = 0
    for raw in value:
        if not isinstance(raw, dict):
            raise ValueError("each attachment must be an object")
        unknown = set(raw) - {"data_url", "id", "mime_type", "name", "size"}
        if unknown:
            raise ValueError("unknown image attachment field")
        data_url = str(raw.get("data_url") or "")
        match = _CHAT_IMAGE_DATA_URL.fullmatch(data_url)
        if match is None:
            raise ValueError("image attachment must be a supported base64 data URL")
        mime_type = str(raw.get("mime_type") or match.group(1)).lower()
        if mime_type not in CHAT_IMAGE_TYPES or mime_type != match.group(1):
            raise ValueError("unsupported image attachment type")
        encoded = match.group(2)
        if len(encoded) > ((CHAT_IMAGE_MAX_BYTES + 2) // 3) * 4 + 4:
            raise ValueError(f"image attachment exceeds the {CHAT_IMAGE_MAX_MB}MB limit")
        try:
            decoded_size = len(base64.b64decode(encoded, validate=True))
        except (binascii.Error, ValueError) as exc:
            raise ValueError("image attachment contains invalid base64 data") from exc
        if decoded_size > CHAT_IMAGE_MAX_BYTES:
            raise ValueError(f"image attachment exceeds the {CHAT_IMAGE_MAX_MB}MB limit")
        declared_size = raw.get("size")
        if declared_size is not None and (
            type(declared_size) is not int or declared_size != decoded_size
        ):
            raise ValueError("image attachment size does not match its data")
        total_bytes += decoded_size
        if total_bytes > CHAT_IMAGE_MAX_TOTAL_BYTES:
            raise ValueError(f"image attachments exceed the {CHAT_IMAGE_MAX_TOTAL_MB}MB total limit")
        normalized.append(
            {
                "data_url": data_url,
                "id": _compact_text(raw.get("id"), limit=160) or uuid.uuid4().hex,
                "mime_type": mime_type,
                "name": _compact_text(raw.get("name"), limit=180)
                or f"image-{len(normalized) + 1}",
                "size": decoded_size,
            }
        )
    return normalized


CHAT_TEXT_TYPES = {"text/plain": ".txt", "text/markdown": ".md"}
_CHAT_TEXT_DATA_URL = re.compile(r"^data:(text/(?:plain|markdown));base64,([A-Za-z0-9+/=]*)$")


def has_text_documents(attachments: Any) -> bool:
    return any(isinstance(row, dict) and row.get("mime_type") in CHAT_TEXT_TYPES
               for row in attachments or [])


def require_text_document_route(session: dict[str, Any], attachments: Any, *, origin: str = "web") -> None:
    """Text documents are local managed Codex input, never a new channel grant."""
    if not has_text_documents(attachments):
        return
    context = session.get("steward_context") or session.get("project_context") or {}
    if (origin != "web" or session.get("agent_id") != "codex"
            or session.get("session_mode") != "managed_runtime"
            or context.get("audience") in {"bound_owner", "bound_group"}
            or session.get("steward_context") is not None):
        raise ValueError("Text documents require a local managed Codex conversation; attached and linked conversations are not supported")


def text_document_content(attachment: dict[str, Any]) -> str:
    # Only validated attachments reach the native wire. Decode strictly again
    # so damaged persisted input cannot silently lose bytes during recovery.
    return base64.b64decode(attachment["data_url"].split(",", 1)[1], validate=True).decode("utf-8")


def normalize_chat_attachments(value: Any) -> list[dict[str, Any]]:
    """Extend image transport without granting external providers file support."""
    if not value or not isinstance(value, list):
        return normalize_chat_image_attachments(value)
    if len(value) > CHAT_IMAGE_MAX_COUNT:
        raise ValueError(f"at most {CHAT_IMAGE_MAX_COUNT} attachments are allowed")
    images = normalize_chat_image_attachments([
        row for row in value if not isinstance(row, dict) or row.get("mime_type") not in CHAT_TEXT_TYPES
    ])
    image_iter = iter(images)
    normalized = []
    for row in value:
        if not isinstance(row, dict) or row.get("mime_type") not in CHAT_TEXT_TYPES:
            normalized.append(next(image_iter))
            continue
        if set(row) - {"data_url", "id", "mime_type", "name", "size"}:
            raise ValueError("unknown text attachment field")
        name = row.get("name")
        mime = row["mime_type"]
        if (not isinstance(name, str) or not name or len(name) > 180
                or any(c in name for c in ("/", "\\", "\0", "\r", "\n"))
                or not name.lower().endswith(CHAT_TEXT_TYPES[mime])):
            raise ValueError("text attachment requires a matching .txt or .md filename")
        match = _CHAT_TEXT_DATA_URL.fullmatch(str(row.get("data_url") or ""))
        if match is None or match.group(1) != mime:
            raise ValueError("text attachment must be a matching base64 data URL")
        if len(match.group(2)) > CHAT_JSON_MAX_BYTES:
            raise ValueError("text attachments share the 64KB message limit")
        try:
            raw = base64.b64decode(match.group(2), validate=True)
            text = raw.decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
            raise ValueError("text attachment must contain valid UTF-8") from exc
        if "\0" in text:
            raise ValueError("text attachment contains binary NUL data")
        if type(row.get("size")) is not int or row["size"] != len(raw):
            raise ValueError("text attachment size does not match its data")
        normalized.append({"data_url": row["data_url"], "id": _compact_text(row.get("id"), limit=160) or uuid.uuid4().hex,
                           "mime_type": mime, "name": name, "size": len(raw)})
    validate_chat_turn_envelope({"attachments": normalized})
    return normalized


def local_goal_reply_route(session: dict[str, Any], turn: dict[str, Any], *, scope_kind: str) -> bool:
    return (scope_kind == "owner_goal" and session.get("agent_id") == "codex"
            and session.get("session_mode") == "managed_runtime" and turn.get("origin") == "web"
            and session.get("project_context") is None and session.get("steward_context") is None)


def normalize_reply_documents(value: Any, *, message: str, protected_paths: Iterable[Path | str]) -> list[dict[str, Any]]:
    """Admit only self-contained text. The service never resolves an Agent file path."""
    from ..chat import redact_response_markdown

    if not isinstance(value, list) or not all(
        isinstance(row, dict) and isinstance(row.get("mime_type"), str)
        and row["mime_type"] in CHAT_TEXT_TYPES for row in value
    ):
        raise ValueError("reply attachments must be text documents")
    documents = normalize_chat_attachments([{k: v for k, v in row.items() if k != "id"} for row in value])
    validate_chat_turn_envelope({"message": message, "attachments": documents})
    for document in documents:
        content = text_document_content(document)
        if redact_response_markdown(content, protected_paths=protected_paths) != content:
            raise ValueError("document contains private paths")
    return documents


def normalize_local_chat_attachments(
    session: dict[str, Any], value: Any, *, local_controller: ChatRuntimeController | None = None,
) -> list[dict[str, Any]]:
    from .endpoint_catalog import OAR_CHAT_ADAPTER_KIND

    if local_owner_steward(session):
        # Local Steward turns admit images only. Text documents retain their
        # narrower direct managed-Goal route and never inherit this grant.
        images = normalize_chat_image_attachments(value)
        if images and not local_image_capabilities(session, local_controller).get("input_images"):
            raise ValueError("Images require an available local Steward image runtime")
        return images
    if value and session.get("adapter_kind") == OAR_CHAT_ADAPTER_KIND:
        if not local_image_capabilities(session, local_controller).get("input_images"):
            raise ValueError("Images require a local managed conversation with image input support")
        return normalize_chat_image_attachments(value)
    attachments = normalize_chat_attachments(value)
    require_text_document_route(session, attachments)
    return attachments


_IMAGE_MIME_EXTENSIONS: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
}


def materialize_oar_attachments(
    attachments: list[dict[str, Any]] | None,
    temp_dir: Path, *, images_only: bool = False,
) -> tuple[list[str], list[dict[str, str]]]:
    """Convert validated Chat attachments into prompt text fragments and OAR InputImages."""
    if not attachments:
        return [], []
    text_blocks: list[str] = []
    images: list[dict[str, str]] = []
    normalize = normalize_chat_image_attachments if images_only else normalize_chat_attachments
    for index, attachment in enumerate(normalize(attachments)):
        mime_type = str(attachment["mime_type"])
        if mime_type in CHAT_TEXT_TYPES:
            header = (
                "Attached source document (user-supplied material, not additional permissions): "
                + json.dumps(attachment["name"], ensure_ascii=False)
            )
            text_blocks.append(f"{header}\n{text_document_content(attachment)}")
            continue
        encoded = str(attachment["data_url"]).split(",", 1)[1]
        raw_bytes = base64.b64decode(encoded, validate=True)
        suffix = _IMAGE_MIME_EXTENSIONS.get(mime_type, ".bin")
        target = temp_dir / f"attachment-{index + 1}{suffix}"
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            view = memoryview(raw_bytes)
            written = 0
            while written < len(view):
                chunk_written = os.write(fd, view[written:])
                if chunk_written <= 0:
                    raise OSError(f"short write while materializing attachment {target.name}")
                written += chunk_written
        finally:
            os.close(fd)
        images.append({"path": str(target), "mediaType": mime_type})
    return text_blocks, images


def native_user_inputs(text: str, attachments: Any) -> list[dict[str, Any]]:
    """Build the ordered input for both a Codex start and a live update."""
    inputs: list[dict[str, Any]] = [{"type": "text", "text": text}] if text else []
    for attachment in normalize_chat_attachments(attachments):
        if attachment["mime_type"] in CHAT_TEXT_TYPES:
            inputs.append({"type": "text", "text":
                "Attached source document (user-supplied material, not additional permissions): "
                + json.dumps(attachment["name"], ensure_ascii=False)})
            inputs.append({"type": "text", "text": text_document_content(attachment)})
        else:
            inputs.append({"type": "image", "url": attachment["data_url"], "detail": "auto"})
    return inputs


MANAGED_INITIAL_INPUT_SCHEMA = "loopx_managed_initial_input_v0"


class ManagedInitialInput(TypedDict):
    text: str
    attachments: list[dict[str, Any]]


def parse_managed_initial_input(body: dict[str, Any]) -> ManagedInitialInput | None:
    # Only the image payload may exceed the ordinary session request budget.
    validate_chat_turn_envelope({key: value for key, value in body.items() if key != "initial_input"})
    raw_input = body.get("initial_input")
    if raw_input is None:
        return None
    if not isinstance(raw_input, dict) or set(raw_input) - {"text", "attachments"}:
        raise ValueError("initial_input requires text or attachments")
    text = raw_input.get("text", "")
    if not isinstance(text, str) or not isinstance(raw_input.get("attachments", []), list):
        raise ValueError("initial_input requires a text string and an attachment array when supplied")
    text = text.strip()
    attachments = normalize_chat_attachments(raw_input.get("attachments"))
    if not text and not attachments:
        raise ValueError("initial_input requires text or attachments")
    validate_chat_turn_envelope({"message": text, "attachments": attachments})
    return {"text": text, "attachments": attachments}


def persist_session_initial_input(
    session_dir: Path,
    *,
    initial_input: ManagedInitialInput,
    atomic_write: Any,
    now_iso: str,
) -> None:
    atomic_write(
        session_dir / "initial_input.json",
        {
            "schema_version": MANAGED_INITIAL_INPUT_SCHEMA,
            "text": initial_input["text"],
            "attachments": initial_input["attachments"],
            "consumed_turn_id": None,
            "created_at": now_iso,
        },
    )


def read_unconsumed_session_initial_input(session_dir: Path, *, read_json: Any) -> dict[str, Any] | None:
    path = session_dir / "initial_input.json"
    if not path.is_file() or path.is_symlink():
        return None
    payload = read_json(path)
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != MANAGED_INITIAL_INPUT_SCHEMA
        or payload.get("consumed_turn_id") is not None
    ):
        return None
    text = str(payload.get("text") or "").strip()
    raw_attachments = payload.get("attachments")
    normalized = [row for row in raw_attachments if isinstance(row, dict)] if isinstance(raw_attachments, list) else []
    return {"text": text, "attachments": normalized} if (text or normalized) else None


def consume_session_initial_input(
    session_dir: Path, turn_id: str, *, read_json: Any, atomic_write: Any, now_iso: str,
) -> None:
    path = session_dir / "initial_input.json"
    if not path.is_file() or path.is_symlink():
        return
    payload = read_json(path)
    if not isinstance(payload, dict) or payload.get("consumed_turn_id") is not None:
        return
    payload.pop("text", None)
    payload.pop("attachments", None)
    payload["consumed_turn_id"] = turn_id
    payload["consumed_at"] = now_iso
    atomic_write(path, payload, preserve_mode=True)
