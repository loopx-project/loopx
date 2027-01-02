"""Per-chat speak authority and Speak-Grant request workflow for joined Lark groups.

Supports observe-by-default collection across all groups a Lark bot belongs to
while keeping outbound speech fail-closed per chat:

- ``observe_only``: capture messages locally without speaking or steering.
- ``reply_on_mention``: authorized to steer and reply when explicitly addressed.
- ``full_participant``: authorized for both mention replies and proactive posts.
- ``read_only_alert``: permanently muted; never fast-tracks or requests speech.

Fast-tracks (opt-in via collector ``joined_chats_policy``):
1. Agent-created collaboration groups registered via ``register_agent_created_chat``.
2. Explicit ``@Bot`` mentions sent by configured ``owner_open_ids``.

Both strong triggers (non-owner ``@Bot`` in an ``observe_only`` chat) and weak
triggers (proactive ambient intervention without ``@Bot``) flow through the same
durable, owner-decided ``speak_grant_request`` state machine.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shlex
from typing import Any

from ...file_lock import exclusive_file_lock
from ..managed_delivery import JOINED_CHAT_WILDCARD_ROUTE as JOINED_CHAT_WILDCARD_ROUTE
from .event_inbox import (
    lark_event_mentions_bot,
    load_lark_event_inbox_config,
)
from .identity_shapes import LARK_CHAT_ID_PATTERN, LARK_OPEN_ID_PATTERN
from .private_json import write_private_json_atomic

JOINED_CHAT_SPEAK_POLICY_SCHEMA_VERSION = "lark_joined_chat_speak_policy_v0"
JOINED_CHAT_MODE_EXPLICIT = "explicit_routes_only"
JOINED_CHAT_MODE_OBSERVE_ALL = "observe_all_joined"
SUPPORTED_JOINED_CHAT_MODES = frozenset(
    {JOINED_CHAT_MODE_EXPLICIT, JOINED_CHAT_MODE_OBSERVE_ALL}
)

SPEAK_POLICY_OBSERVE_ONLY = "observe_only"
SPEAK_POLICY_REPLY_ON_MENTION = "reply_on_mention"
SPEAK_POLICY_FULL_PARTICIPANT = "full_participant"
SPEAK_POLICY_READ_ONLY_ALERT = "read_only_alert"
SUPPORTED_SPEAK_POLICIES = frozenset(
    {
        SPEAK_POLICY_OBSERVE_ONLY,
        SPEAK_POLICY_REPLY_ON_MENTION,
        SPEAK_POLICY_FULL_PARTICIPANT,
        SPEAK_POLICY_READ_ONLY_ALERT,
    }
)

TRIGGER_MENTION_IN_OBSERVE_ONLY = "mention_in_observe_only_chat"
TRIGGER_PROACTIVE_AMBIENT = "proactive_ambient_intervention"
SUPPORTED_SPEAK_TRIGGERS = frozenset(
    {TRIGGER_MENTION_IN_OBSERVE_ONLY, TRIGGER_PROACTIVE_AMBIENT}
)

DECISION_APPROVE_ONCE = "approve_once"
DECISION_GRANT_REPLY_ON_MENTION = "grant_reply_on_mention"
DECISION_GRANT_FULL_PARTICIPANT = "grant_full_participant"
DECISION_SET_READ_ONLY_ALERT = "set_read_only_alert"
DECISION_DENY = "deny"
SUPPORTED_SPEAK_DECISIONS = frozenset(
    {
        DECISION_APPROVE_ONCE,
        DECISION_GRANT_REPLY_ON_MENTION,
        DECISION_GRANT_FULL_PARTICIPANT,
        DECISION_SET_READ_ONLY_ALERT,
        DECISION_DENY,
    }
)

_MESSAGE_ID_RE = re.compile(r"^om_[A-Za-z0-9_-]{4,128}$")
_JOINED_ROUTE_KEY_RE = re.compile(r"^joined-[0-9a-f]{12}$")
_MAX_RETAINED_REQUESTS = 200
_MAX_ONE_SHOT_GRANTS_PER_CHAT = 64


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _validate_chat_id(chat_id: str) -> str:
    cleaned = str(chat_id or "").strip()
    if not LARK_CHAT_ID_PATTERN.fullmatch(cleaned):
        raise ValueError("chat_id must be a valid Lark oc_ chat id")
    return cleaned


def _validate_message_id(message_id: str | None) -> str:
    cleaned = str(message_id or "").strip()
    if cleaned and not _MESSAGE_ID_RE.fullmatch(cleaned):
        raise ValueError("message_id must be a valid Lark om_ message id")
    return cleaned


MAX_PROPOSED_INTENT_CHARS = 400
DEFAULT_MAX_AMBIENT_EVENTS_PER_CHAT = 500
MAX_AMBIENT_EVENTS_PER_CHAT_LIMIT = 10000


def _normalize_intent(intent: str | None) -> str:
    return " ".join(str(intent or "").split())


def _request_id(chat_id: str, trigger_kind: str, message_id: str, intent: str) -> str:
    basis = f"{chat_id}\0{trigger_kind}\0{message_id or _normalize_intent(intent)}"
    return "sg_" + hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]


def joined_chat_route_key(chat_id: str) -> str:
    cleaned = _validate_chat_id(chat_id)
    digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:12]
    return f"joined-{digest}"


def is_joined_chat_route_key(route_key: str | None) -> bool:
    return bool(_JOINED_ROUTE_KEY_RE.fullmatch(str(route_key or "").strip()))


def is_route_authorized_by_session(
    route: str, authorized_routes: Sequence[str] | set[str] | frozenset[str]
) -> bool:
    cleaned = str(route or "").strip()
    if not cleaned:
        return False
    if cleaned in authorized_routes:
        return True
    return JOINED_CHAT_WILDCARD_ROUTE in authorized_routes and is_joined_chat_route_key(cleaned)


def joined_chat_policy_store_path(project: str | Path, inbox_root: str | Path) -> Path:
    root = Path(project).expanduser().resolve()
    resolved_root = (root / inbox_root).resolve() if not Path(inbox_root).is_absolute() else Path(inbox_root).resolve()
    if not resolved_root.is_relative_to(root):
        raise ValueError("joined_chats_policy inbox_root must stay within the project")
    return resolved_root / "joined-chat-speak-policy.json"


def parse_joined_chats_policy(
    raw: object,
    *,
    root: Path,
    collector_profile: str,
    schema_version: str,
) -> dict[str, Any]:
    """Validate and normalize optional collector ``joined_chats_policy``."""
    if raw is None:
        return {
            "enabled": False,
            "mode": JOINED_CHAT_MODE_EXPLICIT,
            "inbox_root": "",
            "owner_open_ids": [],
            "read_only_alert_chat_ids": [],
            "exclude_chat_ids": [],
            "allow_proactive_speak_requests": True,
            "max_ambient_events_per_chat": 0,
            "reply_template": {},
        }
    if not isinstance(raw, Mapping):
        raise TypeError("collector joined_chats_policy must be an object")
    if schema_version != "lark_event_collector_config_v1":
        raise ValueError("collector joined_chats_policy requires config v1")
    allowed_fields = {
        "enabled",
        "mode",
        "inbox_root",
        "owner_open_ids",
        "read_only_alert_chat_ids",
        "exclude_chat_ids",
        "allow_proactive_speak_requests",
        "max_ambient_events_per_chat",
        "reply_template",
    }
    unknown = set(raw) - allowed_fields
    if unknown:
        raise ValueError(
            "collector joined_chats_policy contains unsupported fields: "
            + ", ".join(sorted(unknown))
        )
    enabled = raw.get("enabled") is True
    mode = str(raw.get("mode") or (JOINED_CHAT_MODE_OBSERVE_ALL if enabled else JOINED_CHAT_MODE_EXPLICIT)).strip()
    if mode not in SUPPORTED_JOINED_CHAT_MODES:
        raise ValueError(f"collector joined_chats_policy.mode is unsupported: {mode}")
    allow_proactive = raw.get("allow_proactive_speak_requests", True)
    if not isinstance(allow_proactive, bool):
        raise ValueError("collector joined_chats_policy.allow_proactive_speak_requests must be a boolean")
    default_max_ambient = (
        DEFAULT_MAX_AMBIENT_EVENTS_PER_CHAT
        if enabled and mode == JOINED_CHAT_MODE_OBSERVE_ALL
        else 0
    )
    raw_max_ambient = raw.get("max_ambient_events_per_chat", default_max_ambient)
    if (
        isinstance(raw_max_ambient, bool)
        or not isinstance(raw_max_ambient, int)
        or raw_max_ambient < 0
        or raw_max_ambient > MAX_AMBIENT_EVENTS_PER_CHAT_LIMIT
    ):
        raise ValueError(
            "collector joined_chats_policy.max_ambient_events_per_chat must be an integer between 0 and "
            f"{MAX_AMBIENT_EVENTS_PER_CHAT_LIMIT}"
        )
    max_ambient_events_per_chat = raw_max_ambient

    def _id_list(key: str, pattern: re.Pattern[str]) -> list[str]:
        items = raw.get(key) or []
        if not isinstance(items, list):
            raise ValueError(f"collector joined_chats_policy.{key} must be a list")
        cleaned: list[str] = []
        for item in items:
            val = str(item or "").strip()
            if not pattern.fullmatch(val):
                raise ValueError(f"collector joined_chats_policy.{key} contains invalid id")
            if val not in cleaned:
                cleaned.append(val)
        return cleaned

    owner_open_ids = _id_list("owner_open_ids", LARK_OPEN_ID_PATTERN)
    read_only_alert_chat_ids = _id_list("read_only_alert_chat_ids", LARK_CHAT_ID_PATTERN)
    exclude_chat_ids = _id_list("exclude_chat_ids", LARK_CHAT_ID_PATTERN)

    inbox_root_raw = str(raw.get("inbox_root") or ".loopx/inbox/joined-chats").strip().replace("\\", "/")
    if not inbox_root_raw or inbox_root_raw.startswith("/") or ".." in Path(inbox_root_raw).parts:
        raise ValueError("collector joined_chats_policy.inbox_root must be a project-relative path")
    resolved_root = (root / inbox_root_raw).resolve()
    if not resolved_root.is_relative_to(root):
        raise ValueError("collector joined_chats_policy.inbox_root escapes project root")

    raw_tpl = raw.get("reply_template")
    if raw_tpl is not None and not isinstance(raw_tpl, Mapping):
        raise ValueError("collector joined_chats_policy.reply_template must be an object")
    reply_tpl = dict(raw_tpl) if isinstance(raw_tpl, Mapping) else {}
    if enabled:
        tpl_profile = str(reply_tpl.get("sender_profile") or collector_profile or "").strip()
        if collector_profile and tpl_profile != collector_profile:
            raise ValueError("collector joined_chats_policy.reply_template.sender_profile must match collector profile")
        if tpl_profile:
            reply_tpl["sender_profile"] = tpl_profile
        reply_tpl.setdefault("sender_identity", "bot")
        reply_tpl.setdefault("placement_policy", "source_thread")
        if "default_content_format" in reply_tpl and reply_tpl["default_content_format"] is not None:
            default_fmt = str(reply_tpl["default_content_format"]).strip()
            if default_fmt not in {"text", "markdown"}:
                raise ValueError(
                    "collector joined_chats_policy.reply_template.default_content_format must be text or markdown"
                )
            reply_tpl["default_content_format"] = default_fmt
        if not str(reply_tpl.get("bot_display_name") or "").strip():
            raise ValueError("enabled joined_chats_policy requires reply_template.bot_display_name")
    return {
        "enabled": enabled,
        "mode": mode,
        "inbox_root": inbox_root_raw,
        "owner_open_ids": owner_open_ids,
        "read_only_alert_chat_ids": read_only_alert_chat_ids,
        "exclude_chat_ids": exclude_chat_ids,
        "allow_proactive_speak_requests": allow_proactive,
        "max_ambient_events_per_chat": max_ambient_events_per_chat,
        "reply_template": reply_tpl,
    }


def _policy_lock_path(store_path: Path) -> Path:
    return store_path.with_name(f".{store_path.name}.lock")


def protected_joined_chat_message_ids(
    store_path: Path, chat_id: str
) -> frozenset[str] | None:
    """Return message IDs protected from ambient retention pruning, or None if unreadable."""
    cleaned_chat_id = str(chat_id or "").strip()
    if not store_path.is_file():
        return frozenset()
    try:
        state = _load_store(store_path)
    except ValueError:
        return None
    protected: set[str] = set()
    row = state["chats"].get(cleaned_chat_id)
    if isinstance(row, Mapping):
        for field in ("approved_message_ids", "ack_pending_message_ids"):
            for mid in row.get(field) or ():
                if isinstance(mid, str) and mid.strip():
                    protected.add(mid.strip())
    for req in state["requests"]:
        if (
            isinstance(req, Mapping)
            and req.get("chat_id") == cleaned_chat_id
            and req.get("status") == "pending"
        ):
            mid = str(req.get("message_id") or "").strip()
            if mid:
                protected.add(mid)
    return frozenset(protected)


def _empty_store() -> dict[str, Any]:
    return {
        "schema_version": JOINED_CHAT_SPEAK_POLICY_SCHEMA_VERSION,
        "updated_at": _utc_now(),
        "next_request_seq": 0,
        "pruned_request_count": 0,
        "chats": {},
        "requests": [],
    }


def _load_store(store_path: Path) -> dict[str, Any]:
    if not store_path.is_file():
        return _empty_store()
    try:
        raw = json.loads(store_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("joined chat speak policy store is unreadable") from exc
    if not isinstance(raw, dict) or raw.get("schema_version") != JOINED_CHAT_SPEAK_POLICY_SCHEMA_VERSION:
        raise ValueError("joined chat speak policy store schema_version mismatch")
    chats = raw.get("chats") if isinstance(raw.get("chats"), dict) else {}
    requests = raw.get("requests") if isinstance(raw.get("requests"), list) else []
    parsed_requests = [dict(r) for r in requests if isinstance(r, Mapping)]
    raw_seq = raw.get("next_request_seq")
    max_seen_seq = max((int(r.get("request_seq") or 0) for r in parsed_requests), default=0)
    next_request_seq = max(
        int(raw_seq) if isinstance(raw_seq, int) and not isinstance(raw_seq, bool) and raw_seq >= 0 else 0,
        len(parsed_requests),
        max_seen_seq,
    )
    raw_pruned = raw.get("pruned_request_count")
    pruned_request_count = (
        int(raw_pruned)
        if isinstance(raw_pruned, int) and not isinstance(raw_pruned, bool) and raw_pruned >= 0
        else 0
    )
    return {
        "schema_version": JOINED_CHAT_SPEAK_POLICY_SCHEMA_VERSION,
        "updated_at": str(raw.get("updated_at") or _utc_now()),
        "next_request_seq": next_request_seq,
        "pruned_request_count": pruned_request_count,
        "chats": {str(k): dict(v) for k, v in chats.items() if isinstance(v, Mapping)},
        "requests": parsed_requests,
    }


def _prune_requests(requests: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    pending = [r for r in requests if r.get("status") == "pending"]
    settled = [r for r in requests if r.get("status") != "pending"]
    dropped = 0
    if len(settled) > _MAX_RETAINED_REQUESTS:
        dropped = len(settled) - _MAX_RETAINED_REQUESTS
        settled = settled[-_MAX_RETAINED_REQUESTS:]
    return settled + pending, dropped


def _save_store(store_path: Path, state: dict[str, Any]) -> None:
    store_path.parent.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = _utc_now()
    pruned_list, dropped = _prune_requests(state.get("requests") or [])
    state["requests"] = pruned_list
    state["pruned_request_count"] = int(state.get("pruned_request_count") or 0) + dropped
    state["next_request_seq"] = max(
        int(state.get("next_request_seq") or 0),
        len(pruned_list),
    )
    write_private_json_atomic(store_path, state)


def _ensure_chat_row(state: dict[str, Any], chat_id: str) -> dict[str, Any]:
    row = state["chats"].get(chat_id)
    if not isinstance(row, dict):
        row = {
            "chat_id": chat_id,
            "route_key": joined_chat_route_key(chat_id),
            "speak_policy": SPEAK_POLICY_OBSERVE_ONLY,
            "grant_source": "default_observe_only",
            "approved_message_ids": [],
            "created_at": _utc_now(),
            "updated_at": _utc_now(),
        }
        state["chats"][chat_id] = row
    return row


def _append_one_shot_grant(row: dict[str, Any], message_id: str) -> None:
    if not message_id:
        return
    existing = [str(m) for m in (row.get("approved_message_ids") or []) if isinstance(m, str) and m]
    if message_id not in existing:
        existing.append(message_id)
    if len(existing) > _MAX_ONE_SHOT_GRANTS_PER_CHAT:
        existing = existing[-_MAX_ONE_SHOT_GRANTS_PER_CHAT:]
    row["approved_message_ids"] = existing


def render_speak_grant_approval_summary(request: Mapping[str, Any]) -> dict[str, Any]:
    """Build a public-safe, structured Owner approval packet for one Speak-Grant request."""
    trigger = str(request.get("trigger_kind") or "")
    trigger_label = (
        "非 Owner 在未授权群 @Bot"
        if trigger == TRIGGER_MENTION_IN_OBSERVE_ONLY
        else "Agent 主动旁听申请插话"
    )
    return {
        "request_id": request.get("request_id"),
        "route_key": request.get("route_key"),
        "generation": int(request.get("generation") or 1),
        "trigger_kind": trigger,
        "trigger_label": trigger_label,
        "status": request.get("status"),
        "decision": request.get("decision"),
        "message_id": request.get("message_id") or None,
        "proposed_intent": str(request.get("proposed_intent") or ""),
        "available_decisions": [
            DECISION_APPROVE_ONCE,
            DECISION_GRANT_REPLY_ON_MENTION,
            DECISION_GRANT_FULL_PARTICIPANT,
            DECISION_SET_READ_ONLY_ALERT,
            DECISION_DENY,
        ],
    }


def _record_or_reuse_speak_request(
    state: dict[str, Any],
    row: dict[str, Any],
    *,
    chat_id: str,
    trigger_kind: str,
    message_id: str,
    sender_id: str,
    proposed_intent: str,
    message_preview: str,
    execute: bool,
    reopen: bool = False,
) -> tuple[str, dict[str, Any]]:
    """Shared deduplication and generation rule for collector and manual requests."""
    normalized_intent = _normalize_intent(proposed_intent)
    base_id = _request_id(chat_id, trigger_kind, message_id, normalized_intent)
    if message_id:
        matching = [
            r
            for r in state["requests"]
            if (r.get("request_key") or r.get("request_id")) == base_id
        ]
        effective_key = base_id
    else:
        matching = [
            r
            for r in state["requests"]
            if r.get("chat_id") == chat_id
            and r.get("trigger_kind") == trigger_kind
            and not str(r.get("message_id") or "").strip()
            and _normalize_intent(r.get("proposed_intent")) == normalized_intent
        ]
        if matching:
            effective_key = str(matching[-1].get("request_key") or matching[-1].get("request_id") or base_id)
        else:
            existing_ids = {
                str(r.get("request_key") or r.get("request_id") or "")
                for r in state["requests"]
            }
            effective_key = base_id
            if effective_key in existing_ids:
                effective_key = "sg_" + hashlib.sha256(
                    f"{chat_id}\0{trigger_kind}\0full-intent\0{normalized_intent}".encode("utf-8")
                ).hexdigest()[:16]
    pending_req = next((r for r in matching if r.get("status") == "pending"), None)
    if pending_req is not None:
        return "already_pending", pending_req

    if matching and not reopen:
        return "already_decided", matching[-1]

    generation = max((int(r.get("generation") or 1) for r in matching), default=0) + 1
    seq = max(int(state.get("next_request_seq") or 0), len(state["requests"])) + 1
    pruned_count = int(state.get("pruned_request_count") or 0)
    if pruned_count > 0:
        req_id = f"{effective_key}-s{seq}"
    else:
        req_id = effective_key if generation == 1 else f"{effective_key}-g{generation}"
    record = {
        "request_id": req_id,
        "request_key": effective_key,
        "generation": generation,
        "request_seq": seq,
        "chat_id": chat_id,
        "route_key": row["route_key"],
        "trigger_kind": trigger_kind,
        "message_id": message_id,
        "sender_id": str(sender_id or "").strip(),
        "proposed_intent": normalized_intent,
        "message_preview": message_preview,
        "status": "pending",
        "created_at": _utc_now(),
        "decided_at": None,
        "decision": None,
        "decided_by": None,
    }
    if execute:
        state["next_request_seq"] = seq
        state["requests"].append(record)
        row["updated_at"] = _utc_now()
    return "speak_grant_requested", record


def register_agent_created_chat(
    store_path: Path,
    *,
    chat_id: str,
    agent_id: str,
    reason: str | None = None,
    execute: bool = False,
) -> dict[str, Any]:
    """Fast-track an Agent-created collaboration group straight to ``reply_on_mention``."""
    cid = _validate_chat_id(chat_id)
    cleaned_agent = str(agent_id or "").strip()
    if not cleaned_agent:
        raise ValueError("agent_id is required to register an Agent-created chat")
    with exclusive_file_lock(_policy_lock_path(store_path), operation="lark_joined_chat_policy"):
        state = _load_store(store_path)
        existing = state["chats"].get(cid)
        if isinstance(existing, dict) and existing.get("speak_policy") == SPEAK_POLICY_READ_ONLY_ALERT:
            raise ValueError("cannot fast-track a chat locked as read_only_alert")
        preview = {
            "ok": True,
            "schema_version": JOINED_CHAT_SPEAK_POLICY_SCHEMA_VERSION,
            "action": "register_agent_created_chat",
            "executed": bool(execute),
            "route_key": joined_chat_route_key(cid),
            "previous_policy": (existing or {}).get("speak_policy", SPEAK_POLICY_OBSERVE_ONLY),
            "speak_policy": SPEAK_POLICY_REPLY_ON_MENTION,
            "grant_source": "agent_created_chat",
            "agent_id": cleaned_agent,
        }
        if not execute:
            return preview
        row = _ensure_chat_row(state, cid)
        if row.get("speak_policy") != SPEAK_POLICY_FULL_PARTICIPANT:
            row["speak_policy"] = SPEAK_POLICY_REPLY_ON_MENTION
            row["grant_source"] = "agent_created_chat"
        row["created_by_agent"] = cleaned_agent
        if reason:
            row["grant_reason"] = str(reason).strip()[:240]
        now = _utc_now()
        _settle_pending_mention_requests_for_reply_on_mention(
            state,
            cid,
            now=now,
            actor=f"agent:{cleaned_agent}",
            grant_source="agent_created_chat",
        )
        row["updated_at"] = now
        _save_store(store_path, state)
        preview["speak_policy"] = row["speak_policy"]
        return preview


def request_speak_grant(
    store_path: Path,
    *,
    chat_id: str,
    trigger_kind: str,
    message_id: str | None = None,
    sender_id: str | None = None,
    proposed_intent: str = "",
    message_preview: str = "",
    allow_proactive: bool = True,
    reopen: bool = False,
    execute: bool = False,
) -> dict[str, Any]:
    """Submit a strong (@Bot) or weak (proactive ambient) Speak-Grant request for Owner review."""
    cid = _validate_chat_id(chat_id)
    if trigger_kind not in SUPPORTED_SPEAK_TRIGGERS:
        raise ValueError(f"unsupported speak trigger_kind: {trigger_kind}")
    if trigger_kind == TRIGGER_PROACTIVE_AMBIENT and not allow_proactive:
        raise ValueError("proactive ambient speak requests are disabled by collector policy")
    mid = _validate_message_id(message_id)
    intent = _normalize_intent(proposed_intent)
    if len(intent) > MAX_PROPOSED_INTENT_CHARS:
        raise ValueError(
            f"proposed_intent must not exceed {MAX_PROPOSED_INTENT_CHARS} characters after whitespace normalization"
        )
    if trigger_kind == TRIGGER_PROACTIVE_AMBIENT and not intent:
        raise ValueError("proactive_ambient_intervention requires a non-empty proposed_intent")
    preview_text = " ".join(str(message_preview or "").split())[:240]

    with exclusive_file_lock(_policy_lock_path(store_path), operation="lark_joined_chat_policy"):
        state = _load_store(store_path)
        row = _ensure_chat_row(state, cid)
        policy = str(row.get("speak_policy") or SPEAK_POLICY_OBSERVE_ONLY)
        if policy == SPEAK_POLICY_READ_ONLY_ALERT:
            raise ValueError("cannot request speak grant on a read_only_alert chat")
        if policy == SPEAK_POLICY_FULL_PARTICIPANT:
            return {
                "ok": True,
                "schema_version": JOINED_CHAT_SPEAK_POLICY_SCHEMA_VERSION,
                "action": "already_authorized",
                "executed": bool(execute),
                "route_key": row["route_key"],
                "speak_policy": policy,
                "request": None,
            }
        if policy == SPEAK_POLICY_REPLY_ON_MENTION and trigger_kind == TRIGGER_MENTION_IN_OBSERVE_ONLY:
            return {
                "ok": True,
                "schema_version": JOINED_CHAT_SPEAK_POLICY_SCHEMA_VERSION,
                "action": "already_authorized",
                "executed": bool(execute),
                "route_key": row["route_key"],
                "speak_policy": policy,
                "request": None,
            }
        action, record = _record_or_reuse_speak_request(
            state,
            row,
            chat_id=cid,
            trigger_kind=trigger_kind,
            message_id=mid,
            sender_id=str(sender_id or "").strip(),
            proposed_intent=intent,
            message_preview=preview_text,
            execute=execute,
            reopen=reopen,
        )
        if execute and action == "speak_grant_requested":
            _save_store(store_path, state)
        return {
            "ok": True,
            "schema_version": JOINED_CHAT_SPEAK_POLICY_SCHEMA_VERSION,
            "action": action,
            "executed": bool(execute),
            "route_key": row["route_key"],
            "speak_policy": policy,
            "request": render_speak_grant_approval_summary(record),
        }


def _apply_read_only_alert_transition(
    state: dict[str, Any],
    row: dict[str, Any],
    chat_id: str,
    *,
    grant_source: str,
    decision: str,
    actor: str | None,
    now: str,
) -> bool:
    """Transition a chat to read_only_alert and dismiss any outstanding pending requests for it."""
    changed = False
    if row.get("speak_policy") != SPEAK_POLICY_READ_ONLY_ALERT:
        row["speak_policy"] = SPEAK_POLICY_READ_ONLY_ALERT
        row["grant_source"] = grant_source
        changed = True
    if row.get("approved_message_ids"):
        row["approved_message_ids"] = []
        changed = True
    if row.get("ack_pending_message_ids"):
        row["ack_pending_message_ids"] = []
        changed = True
    for req in state["requests"]:
        if req.get("chat_id") == chat_id and req.get("status") == "pending":
            req["status"] = "dismissed_read_only_alert"
            req["decision"] = decision
            req["decided_at"] = now
            req["decided_by"] = actor
            changed = True
    if changed:
        row["updated_at"] = now
    return changed


def _settle_pending_mention_requests_for_reply_on_mention(
    state: dict[str, Any],
    chat_id: str,
    *,
    now: str,
    actor: str,
    grant_source: str,
) -> int:
    """Settle only pending @Bot mention requests for ``chat_id`` now satisfied by reply_on_mention."""
    settled = 0
    for req in state["requests"]:
        if (
            req.get("chat_id") == chat_id
            and req.get("status") == "pending"
            and req.get("trigger_kind") == TRIGGER_MENTION_IN_OBSERVE_ONLY
        ):
            req["status"] = "approved"
            req["decision"] = DECISION_GRANT_REPLY_ON_MENTION
            req["decided_at"] = now
            req["decided_by"] = actor
            req["grant_source"] = grant_source
            settled += 1
    return settled


def decide_speak_grant(
    store_path: Path,
    *,
    decision: str,
    request_id: str | None = None,
    chat_id: str | None = None,
    actor_id: str | None = None,
    execute: bool = False,
) -> dict[str, Any]:
    """Apply an Owner Speak-Grant decision atomically without restarting ingress."""
    if decision not in SUPPORTED_SPEAK_DECISIONS:
        raise ValueError(f"unsupported speak decision: {decision}")
    cleaned_req_id = str(request_id or "").strip()
    cleaned_chat_id = _validate_chat_id(chat_id) if chat_id else ""
    cleaned_actor = str(actor_id or "").strip()
    if cleaned_actor and not LARK_OPEN_ID_PATTERN.fullmatch(cleaned_actor):
        raise ValueError("actor_id must be a valid Lark ou_ open_id")
    if not cleaned_req_id and not cleaned_chat_id:
        raise ValueError("either request_id or chat_id is required")

    with exclusive_file_lock(_policy_lock_path(store_path), operation="lark_joined_chat_policy"):
        state = _load_store(store_path)
        target_req: dict[str, Any] | None = None
        if cleaned_req_id:
            pending_matches = [
                r for r in state["requests"]
                if r.get("request_id") == cleaned_req_id and r.get("status") == "pending"
            ]
            settled_matches = [
                r for r in state["requests"]
                if r.get("request_id") == cleaned_req_id and r.get("status") != "pending"
            ]
            target_req = pending_matches[-1] if pending_matches else (settled_matches[-1] if settled_matches else None)
            if target_req is None:
                raise ValueError(f"speak_grant_request not found: {cleaned_req_id}")
            cleaned_chat_id = str(target_req["chat_id"])
            if target_req.get("status") != "pending":
                existing = state["chats"].get(cleaned_chat_id)
                cur_policy = str((existing or {}).get("speak_policy") or SPEAK_POLICY_OBSERVE_ONLY)
                return {
                    "ok": True,
                    "schema_version": JOINED_CHAT_SPEAK_POLICY_SCHEMA_VERSION,
                    "action": "already_decided",
                    "executed": bool(execute),
                    "route_key": joined_chat_route_key(cleaned_chat_id),
                    "decision": target_req.get("decision"),
                    "previous_policy": cur_policy,
                    "speak_policy": cur_policy,
                    "replay_message_ids": [],
                    "request_id": target_req["request_id"],
                }
        if decision == DECISION_APPROVE_ONCE and (target_req is None or not target_req.get("message_id")):
            raise ValueError("approve_once requires a request bound to a specific message_id")
        if decision == DECISION_DENY and target_req is None:
            raise ValueError("deny requires a specific request_id")

        existing = state["chats"].get(cleaned_chat_id)
        existing_approved = [
            str(m)
            for m in ((existing or {}).get("approved_message_ids") or [])
            if isinstance(m, str) and m
        ]
        existing_approved_set = set(existing_approved)
        remaining_one_shot_capacity = max(
            0, _MAX_ONE_SHOT_GRANTS_PER_CHAT - len(existing_approved)
        )
        prev_policy = str((existing or {}).get("speak_policy") or SPEAK_POLICY_OBSERVE_ONLY)
        new_policy = prev_policy
        if decision == DECISION_GRANT_REPLY_ON_MENTION:
            new_policy = SPEAK_POLICY_REPLY_ON_MENTION
        elif decision == DECISION_GRANT_FULL_PARTICIPANT:
            new_policy = SPEAK_POLICY_FULL_PARTICIPANT
        elif decision == DECISION_SET_READ_ONLY_ALERT:
            new_policy = SPEAK_POLICY_READ_ONLY_ALERT

        settle_request_ids: set[str] = set()
        replay_message_ids: list[str] = []
        deferred_pending_count = 0
        if decision == DECISION_APPROVE_ONCE and target_req is not None:
            mid = str(target_req["message_id"])
            if mid not in existing_approved_set and remaining_one_shot_capacity <= 0:
                raise ValueError(
                    f"one-shot speak-grant capacity ({_MAX_ONE_SHOT_GRANTS_PER_CHAT}) reached for chat"
                )
            settle_request_ids.add(str(target_req["request_id"]))
            replay_message_ids = [mid]
        elif decision in {DECISION_GRANT_REPLY_ON_MENTION, DECISION_GRANT_FULL_PARTICIPANT}:
            reserved_one_shots: set[str] = set()
            for req in state["requests"]:
                if req.get("chat_id") != cleaned_chat_id or req.get("status") != "pending":
                    continue
                req_id = str(req.get("request_id") or "")
                mid = str(req.get("message_id") or "")
                if (
                    decision == DECISION_GRANT_REPLY_ON_MENTION
                    and req.get("trigger_kind") == TRIGGER_PROACTIVE_AMBIENT
                    and not mid
                ):
                    # reply_on_mention cannot authorize an intent-only ambient request with no message_id;
                    # keep it pending so the owner can still decide full_participant or deny later.
                    continue
                needs_one_shot_slot = (
                    decision == DECISION_GRANT_REPLY_ON_MENTION
                    and req.get("trigger_kind") == TRIGGER_PROACTIVE_AMBIENT
                    and bool(mid)
                )
                if needs_one_shot_slot:
                    already_counted = mid in existing_approved_set or mid in reserved_one_shots
                    if not already_counted and len(reserved_one_shots) >= remaining_one_shot_capacity:
                        deferred_pending_count += 1
                        continue
                    if mid not in existing_approved_set:
                        reserved_one_shots.add(mid)
                settle_request_ids.add(req_id)
                if mid:
                    replay_message_ids.append(mid)

        result = {
            "ok": True,
            "schema_version": JOINED_CHAT_SPEAK_POLICY_SCHEMA_VERSION,
            "action": "speak_grant_decided",
            "executed": bool(execute),
            "route_key": joined_chat_route_key(cleaned_chat_id),
            "decision": decision,
            "previous_policy": prev_policy,
            "speak_policy": new_policy,
            "replay_message_ids": replay_message_ids,
            "deferred_pending_count": deferred_pending_count,
            "request_id": target_req["request_id"] if target_req is not None else None,
        }
        if not execute:
            return result

        row = _ensure_chat_row(state, cleaned_chat_id)
        now = _utc_now()
        if decision == DECISION_APPROVE_ONCE and target_req is not None:
            _append_one_shot_grant(row, str(target_req["message_id"]))
            target_req["status"] = "approved_once"
            target_req["decision"] = decision
            target_req["decided_at"] = now
            target_req["decided_by"] = cleaned_actor or None
        elif decision in {DECISION_GRANT_REPLY_ON_MENTION, DECISION_GRANT_FULL_PARTICIPANT}:
            row["speak_policy"] = new_policy
            row["grant_source"] = "owner_approval"
            for req in state["requests"]:
                if req.get("chat_id") == cleaned_chat_id and req.get("status") == "pending":
                    if str(req.get("request_id") or "") not in settle_request_ids:
                        continue
                    if req.get("trigger_kind") == TRIGGER_PROACTIVE_AMBIENT and req.get("message_id"):
                        _append_one_shot_grant(row, str(req["message_id"]))
                    req["status"] = "approved"
                    req["decision"] = decision
                    req["decided_at"] = now
                    req["decided_by"] = cleaned_actor or None
        elif decision == DECISION_SET_READ_ONLY_ALERT:
            _apply_read_only_alert_transition(
                state,
                row,
                cleaned_chat_id,
                grant_source="owner_muted",
                decision=decision,
                actor=cleaned_actor or None,
                now=now,
            )
        elif decision == DECISION_DENY and target_req is not None:
            target_req["status"] = "denied"
            target_req["decision"] = decision
            target_req["decided_at"] = now
            target_req["decided_by"] = cleaned_actor or None
        row["updated_at"] = now
        _save_store(store_path, state)
        return result


def evaluate_joined_chat_event(
    store_path: Path,
    *,
    chat_id: str,
    message_id: str,
    sender_id: str,
    addressed_to_bot: bool,
    message_preview: str = "",
    owner_open_ids: Sequence[str] = (),
    read_only_alert_chat_ids: Sequence[str] = (),
) -> dict[str, Any]:
    """Evaluate one captured joined-chat message against per-chat policy and fast-tracks."""
    cid = _validate_chat_id(chat_id)
    mid = _validate_message_id(message_id)
    cleaned_sender = str(sender_id or "").strip()
    owner_set = {str(item).strip() for item in owner_open_ids if str(item).strip()}
    alert_set = {str(item).strip() for item in read_only_alert_chat_ids if str(item).strip()}

    with exclusive_file_lock(_policy_lock_path(store_path), operation="lark_joined_chat_policy"):
        state = _load_store(store_path)
        row = _ensure_chat_row(state, cid)
        if cid in alert_set or row.get("speak_policy") == SPEAK_POLICY_READ_ONLY_ALERT:
            _apply_read_only_alert_transition(
                state,
                row,
                cid,
                grant_source="configured_read_only_alert",
                decision=DECISION_SET_READ_ONLY_ALERT,
                actor="config:read_only_alert_chat_ids" if cid in alert_set else None,
                now=_utc_now(),
            )
        policy = str(row.get("speak_policy") or SPEAK_POLICY_OBSERVE_ONLY)

        if policy == SPEAK_POLICY_READ_ONLY_ALERT:
            _save_store(store_path, state)
            return {
                "action": "observe_read_only_alert",
                "authorized": False,
                "speak_policy": policy,
                "route_key": row["route_key"],
                "request_id": None,
            }

        if policy == SPEAK_POLICY_FULL_PARTICIPANT:
            _save_store(store_path, state)
            return {
                "action": "authorized",
                "authorized": True,
                "speak_policy": policy,
                "route_key": row["route_key"],
                "request_id": None,
            }

        if policy == SPEAK_POLICY_REPLY_ON_MENTION:
            _save_store(store_path, state)
            one_shot = bool(mid and mid in (row.get("approved_message_ids") or []))
            authorized = bool(addressed_to_bot or one_shot)
            return {
                "action": "authorized" if authorized else "observe_only",
                "authorized": authorized,
                "speak_policy": policy,
                "route_key": row["route_key"],
                "request_id": None,
            }

        # policy == observe_only
        if addressed_to_bot and cleaned_sender and cleaned_sender in owner_set:
            now = _utc_now()
            row["speak_policy"] = SPEAK_POLICY_REPLY_ON_MENTION
            row["grant_source"] = "owner_mention_fast_track"
            _settle_pending_mention_requests_for_reply_on_mention(
                state,
                cid,
                now=now,
                actor=cleaned_sender,
                grant_source="owner_mention_fast_track",
            )
            row["updated_at"] = now
            _save_store(store_path, state)
            return {
                "action": "fast_track_granted",
                "authorized": True,
                "speak_policy": SPEAK_POLICY_REPLY_ON_MENTION,
                "route_key": row["route_key"],
                "request_id": None,
            }

        if addressed_to_bot:
            action, record = _record_or_reuse_speak_request(
                state,
                row,
                chat_id=cid,
                trigger_kind=TRIGGER_MENTION_IN_OBSERVE_ONLY,
                message_id=mid,
                sender_id=cleaned_sender,
                proposed_intent="Respond to explicit @Bot mention in newly observed group.",
                message_preview=" ".join(str(message_preview or "").split())[:240],
                execute=True,
                reopen=False,
            )
            row["updated_at"] = _utc_now()
            _save_store(store_path, state)
            return {
                "action": action,
                "authorized": False,
                "speak_policy": policy,
                "route_key": row["route_key"],
                "request_id": record["request_id"],
            }

        _save_store(store_path, state)
        return {
            "action": "observe_only",
            "authorized": False,
            "speak_policy": policy,
            "route_key": row["route_key"],
            "request_id": None,
        }


def is_joined_chat_reply_authorized(
    store_path: Path,
    *,
    chat_id: str,
    message_id: str | None = None,
    is_mention: bool = False,
    require_message_grant: bool = False,
) -> bool:
    """Fail-closed authorization check before replying or steering on a joined chat."""
    cid = _validate_chat_id(chat_id)
    mid = _validate_message_id(message_id)
    state = _load_store(store_path)
    row = state["chats"].get(cid)
    if not isinstance(row, Mapping):
        return False
    policy = str(row.get("speak_policy") or SPEAK_POLICY_OBSERVE_ONLY)
    if policy == SPEAK_POLICY_READ_ONLY_ALERT:
        return False
    approved = row.get("approved_message_ids")
    if mid and isinstance(approved, list) and mid in approved:
        return True
    if require_message_grant:
        return False
    if policy == SPEAK_POLICY_FULL_PARTICIPANT:
        return True
    if policy == SPEAK_POLICY_REPLY_ON_MENTION:
        return bool(is_mention)
    return False


def is_dynamic_joined_inbox_mention(
    inbox_config: Mapping[str, Any],
    *,
    source_event: Mapping[str, Any] | None = None,
) -> bool:
    """Return True when the captured event explicitly mentions or replies to the bot."""
    if not isinstance(source_event, Mapping):
        return False
    reply_config = inbox_config.get("reply") or {}
    return bool(
        source_event.get("addressed_to_bot") is True
        or source_event.get("reply_to_bot") is True
        or lark_event_mentions_bot(
            source_event,
            bot_display_name=str(reply_config.get("bot_display_name") or ""),
            bot_app_id=str(reply_config.get("bot_app_id") or "") or None,
            bot_open_id=str(reply_config.get("bot_open_id") or "") or None,
        )
    )


def is_dynamic_joined_inbox_outbound_allowed(
    inbox_config: Mapping[str, Any],
    *,
    source_event: Mapping[str, Any] | None = None,
    source_message_id: str | None = None,
) -> bool:
    """Fail closed when outbound delivery targets a dynamically discovered joined chat."""
    inbox_path = inbox_config.get("inbox_path")
    reply_config = inbox_config.get("reply") or {}
    chat_id = str(reply_config.get("chat_id") or "").strip()
    if not isinstance(inbox_path, Path) or not LARK_CHAT_ID_PATTERN.fullmatch(chat_id):
        return True
    if inbox_path.name != joined_chat_route_key(chat_id):
        return True
    policy_store = inbox_path.parent / "joined-chat-speak-policy.json"
    if not policy_store.is_file():
        return False
    is_mention = is_dynamic_joined_inbox_mention(inbox_config, source_event=source_event)
    return is_joined_chat_reply_authorized(
        policy_store,
        chat_id=chat_id,
        message_id=source_message_id or None,
        is_mention=is_mention,
    )


def list_joined_chat_routes(
    *,
    project: str | Path,
    config_path: str | Path,
) -> list[dict[str, Any]]:
    """Discover all dynamically materialized joined chats for read-side inbox observation.

    Includes ``observe_only``, ``read_only_alert``, ``reply_on_mention``, and
    ``full_participant`` chats so every non-excluded joined group message enters
    the inbox and surfaces on the next turn-start inbox hook while outbound
    speech remains separately gated by per-chat speak policy.
    """
    from .event_collector import load_lark_event_collector_config

    config = load_lark_event_collector_config(project=project, config_path=config_path)
    return joined_routes_for_collector(config)


def joined_routes_for_collector(config: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Read live grants and directories against the caller's validated collector."""
    joined = config.get("joined_chats_policy") or {}
    if joined.get("enabled") is not True or joined.get("mode") != JOINED_CHAT_MODE_OBSERVE_ALL:
        return []
    root = Path(config["project"]).expanduser().resolve()
    inbox_root_ref = str(joined["inbox_root"]).strip().rstrip("/")
    store_path = joined_chat_policy_store_path(root, inbox_root_ref)
    state = _load_store(store_path) if store_path.is_file() else _empty_store()
    excluded = {str(x) for x in (joined.get("exclude_chat_ids") or ())}
    alert_locked = {str(x) for x in (joined.get("read_only_alert_chat_ids") or ())}
    allow_proactive = joined.get("allow_proactive_speak_requests", True) is True
    static_chat_ids = {str(r["chat_id"]) for r in config.get("routes") or () if r.get("chat_id")}
    static_route_keys = {str(r["route_key"]) for r in config.get("routes") or () if r.get("route_key")}

    discovered_routes: list[dict[str, Any]] = []
    seen_chat_ids: set[str] = set()
    seen_route_keys: set[str] = set()

    for cid, row in sorted(state["chats"].items()):
        if cid in excluded or cid in static_chat_ids:
            continue
        route_key = str(row.get("route_key") or joined_chat_route_key(cid))
        if not is_joined_chat_route_key(route_key) or route_key in static_route_keys:
            continue
        config_rel = f"{inbox_root_ref}/{route_key}/inbox.json"
        inbox_cfg_path = (root / config_rel).resolve()
        if not inbox_cfg_path.is_relative_to(root) or not inbox_cfg_path.is_file():
            continue
        raw_policy = str(row.get("speak_policy") or SPEAK_POLICY_OBSERVE_ONLY)
        effective_policy = (
            SPEAK_POLICY_READ_ONLY_ALERT
            if cid in alert_locked or raw_policy == SPEAK_POLICY_READ_ONLY_ALERT
            else raw_policy
        )
        approved_ids = [
            str(m) for m in (row.get("approved_message_ids") or []) if isinstance(m, str) and m
        ]
        ack_pending_ids = [
            str(m) for m in (row.get("ack_pending_message_ids") or []) if isinstance(m, str) and m
        ]
        if effective_policy == SPEAK_POLICY_READ_ONLY_ALERT:
            approved_ids = []
            ack_pending_ids = []
        seen_chat_ids.add(cid)
        seen_route_keys.add(route_key)
        discovered_routes.append(
            {
                "route_key": route_key,
                "chat_id": cid,
                "event_inbox_config_ref": config_rel,
                "event_inbox_config_path": inbox_cfg_path,
                "speak_policy": effective_policy,
                "allow_proactive_speak_requests": allow_proactive,
                "approved_message_ids": approved_ids,
                "ack_pending_message_ids": ack_pending_ids,
                "dynamic_joined": True,
            }
        )

    # Also recover any materialized joined-<hash>/inbox.json written on disk before
    # a policy store row existed (e.g. crash between ingest and policy evaluation);
    # always fails closed to observe_only / read_only_alert for outbound speech.
    inbox_root_path = (root / inbox_root_ref).resolve()
    if inbox_root_path.is_relative_to(root) and inbox_root_path.is_dir():
        for child in sorted(inbox_root_path.iterdir()):
            if not child.is_dir() or not is_joined_chat_route_key(child.name):
                continue
            route_key = child.name
            if route_key in seen_route_keys or route_key in static_route_keys:
                continue
            config_rel = f"{inbox_root_ref}/{route_key}/inbox.json"
            inbox_cfg_path = (root / config_rel).resolve()
            if not inbox_cfg_path.is_relative_to(root) or not inbox_cfg_path.is_file():
                continue
            try:
                inbox_cfg = load_lark_event_inbox_config(project=root, config_path=config_rel)
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                continue
            reply_cfg = inbox_cfg.get("reply") or {}
            cid = str(reply_cfg.get("chat_id") or "").strip()
            if (
                not LARK_CHAT_ID_PATTERN.fullmatch(cid)
                or joined_chat_route_key(cid) != route_key
                or cid in excluded
                or cid in static_chat_ids
                or cid in seen_chat_ids
            ):
                continue
            effective_policy = (
                SPEAK_POLICY_READ_ONLY_ALERT
                if cid in alert_locked
                else SPEAK_POLICY_OBSERVE_ONLY
            )
            seen_chat_ids.add(cid)
            seen_route_keys.add(route_key)
            discovered_routes.append(
                {
                    "route_key": route_key,
                    "chat_id": cid,
                    "event_inbox_config_ref": config_rel,
                    "event_inbox_config_path": inbox_cfg_path,
                    "speak_policy": effective_policy,
                    "allow_proactive_speak_requests": allow_proactive,
                    "approved_message_ids": [],
                    "ack_pending_message_ids": [],
                    "dynamic_joined": True,
                }
            )
    discovered_routes.sort(key=lambda item: (str(item["chat_id"]), str(item["route_key"])))
    return discovered_routes


def list_authorized_joined_chat_routes(
    *,
    project: str | Path,
    config_path: str | Path,
    include_ack_pending: bool = False,
) -> list[dict[str, Any]]:
    """Discover dynamically materialized joined chats with active speak authorization."""
    return [
        route for route in list_joined_chat_routes(project=project, config_path=config_path)
        if joined_route_has_grant(route, include_ack_pending=include_ack_pending)
    ]


def joined_route_has_grant(route: Mapping[str, Any], *, include_ack_pending: bool = False) -> bool:
    policy = route.get("speak_policy")
    return policy != SPEAK_POLICY_READ_ONLY_ALERT and (
        policy in {SPEAK_POLICY_REPLY_ON_MENTION, SPEAK_POLICY_FULL_PARTICIPANT}
        or bool(route.get("approved_message_ids"))
        or (include_ack_pending and bool(route.get("ack_pending_message_ids")))
    )


def is_joined_inbox_message_idle_eligible(
    inbox_cfg: Mapping[str, Any],
    item: Mapping[str, Any],
    *,
    route: str | None = None,
) -> bool:
    """Single per-message eligibility rule shared by routed urgency and idle dispatch."""
    if (
        not isinstance(item, Mapping)
        or item.get("historical_context_only")
        or item.get("worker_co_addressed")
        or item.get("bot_loop_guarded")
        or item.get("sender_type", "user") != "user"
    ):
        return False
    mid = str(item.get("message_id") or "").strip()
    if not mid:
        return False
    reply_cfg = inbox_cfg.get("reply") or {}
    if reply_cfg.get("enabled") is not True:
        return False
    chat_id = str(reply_cfg.get("chat_id") or "").strip()
    inbox_path = inbox_cfg.get("inbox_path")
    if not isinstance(inbox_path, Path) or not LARK_CHAT_ID_PATTERN.fullmatch(chat_id):
        return False
    if inbox_path.name != joined_chat_route_key(chat_id):
        return False
    if route is not None and str(item.get("route_key") or route) != route:
        return False
    policy_store = inbox_path.parent / "joined-chat-speak-policy.json"
    if not policy_store.is_file():
        return False
    # One fresh policy read. Full participation alone cannot wake ambient
    # chatter, even if an earlier snapshot contained a now-revoked approval.
    addressed = item.get("addressed_to_bot") is True or (
        item.get("reply_context_verified") is True and item.get("reply_to_bot") is True
    )
    return is_joined_chat_reply_authorized(
        policy_store, chat_id=chat_id, message_id=mid,
        is_mention=addressed, require_message_grant=not addressed,
    )


def _public_safe_relative_config_ref(raw_ref: str) -> str:
    """Normalize a collector config hint to a project-relative POSIX path without leaking host paths."""
    cleaned = str(raw_ref or "").strip().replace("\\", "/")
    if not cleaned:
        return "<collector-config>"
    if cleaned.startswith("/") or re.match(r"^[A-Za-z]:/", cleaned) or ".." in Path(cleaned).parts:
        return "<collector-config>"
    return cleaned


def build_speak_grant_approval_card(
    request: Mapping[str, Any], *, collector_config_ref: str = ""
) -> dict[str, Any]:
    """Build a public-safe Lark Interactive Card payload for one pending Speak-Grant request."""
    summary = render_speak_grant_approval_summary(request)
    req_id = str(summary.get("request_id") or "")
    route_key = str(summary.get("route_key") or "")
    trigger_label = str(summary.get("trigger_label") or "")
    intent = str(summary.get("proposed_intent") or "")
    msg_id = str(summary.get("message_id") or "")
    cfg_hint = _public_safe_relative_config_ref(collector_config_ref)
    quoted_cfg = shlex.quote(cfg_hint) if cfg_hint != "<collector-config>" else cfg_hint
    quoted_req = shlex.quote(req_id) if req_id else "<request-id>"
    cmd_prefix = (
        f"loopx lark-inbox speak-decide --project <project-root> "
        f"--config {quoted_cfg} --request-id {quoted_req} --decision"
    )
    lines = [
        f"**申请编号**：`{req_id}`（第 {summary['generation']} 代）",
        f"**路由标识**：`{route_key}`",
        f"**触发类型**：{trigger_label}",
    ]
    if msg_id:
        lines.append(f"**关联消息**：`{msg_id}`")
    if intent:
        lines.append(f"**拟发言意图**：{intent}")
    decision_lines = [
        "",
        "**可选审批决策**：",
        "- 执行前请先进入目标项目根目录（或将 `--project <project-root>` 替换为目标项目路径）；去掉 `--execute` 可先只读预览。",
    ]
    if msg_id:
        decision_lines.append(f"- 仅批这一次：`{cmd_prefix} approve_once --execute`")
    decision_lines.extend(
        [
            f"- 授权 @Bot 回复：`{cmd_prefix} grant_reply_on_mention --execute`",
            f"- 授权深度参与：`{cmd_prefix} grant_full_participant --execute`",
            f"- 永久静音告警群：`{cmd_prefix} set_read_only_alert --execute`",
            f"- 拒绝：`{cmd_prefix} deny --execute`",
        ]
    )
    lines.extend(decision_lines)
    return {
        "schema_version": "lark_speak_grant_approval_card_v0",
        "request_id": req_id,
        "route_key": route_key,
        "card": {
            "schema": "2.0",
            "header": {
                "title": {"tag": "plain_text", "content": f"发言权申请审批 · {trigger_label}"},
                "template": "blue" if summary.get("trigger_kind") == TRIGGER_MENTION_IN_OBSERVE_ONLY else "turquoise",
            },
            "body": {
                "elements": [
                    {"tag": "markdown", "content": "\n".join(lines)},
                ]
            },
        },
        "summary": summary,
    }


def cli_render_speak_grant_cards(
    *,
    project: str | Path,
    config_path: str | Path,
    only_unnotified: bool = False,
    execute: bool = False,
) -> dict[str, Any]:
    """Render Owner approval cards for pending Speak-Grant requests and optionally mark notified."""
    _, store_path = _load_joined_policy_store_for_collector(project=project, config_path=config_path)
    resolved_project = Path(project).expanduser().resolve()
    raw_cfg = Path(config_path).expanduser()
    resolved_config = (raw_cfg if raw_cfg.is_absolute() else resolved_project / raw_cfg).resolve()
    try:
        cfg_ref = resolved_config.relative_to(resolved_project).as_posix()
    except ValueError:
        cfg_ref = ""
    with exclusive_file_lock(_policy_lock_path(store_path), operation="lark_joined_chat_policy"):
        state = _load_store(store_path)
        cards: list[dict[str, Any]] = []
        now = _utc_now()
        mutated = False
        for req in state["requests"]:
            if req.get("status") != "pending":
                continue
            if only_unnotified and req.get("notified_at"):
                continue
            cards.append(build_speak_grant_approval_card(req, collector_config_ref=cfg_ref))
            if execute and not req.get("notified_at"):
                req["notified_at"] = now
                mutated = True
        if mutated:
            _save_store(store_path, state)
        return {
            "ok": True,
            "schema_version": "lark_speak_grant_approval_cards_v0",
            "executed": bool(execute),
            "only_unnotified": bool(only_unnotified),
            "card_count": len(cards),
            "cards": cards,
        }


def consume_dynamic_joined_inbox_one_shot_grant(
    inbox_config: Mapping[str, Any],
    *,
    source_message_id: str | None,
) -> bool:
    """Idempotently release one approved one-shot message slot after verified delivery."""
    mid = str(source_message_id or "").strip()
    if not mid:
        return False
    inbox_path = inbox_config.get("inbox_path")
    reply_config = inbox_config.get("reply") or {}
    chat_id = str(reply_config.get("chat_id") or "").strip()
    if not isinstance(inbox_path, Path) or not LARK_CHAT_ID_PATTERN.fullmatch(chat_id):
        return False
    if inbox_path.name != joined_chat_route_key(chat_id):
        return False
    policy_store = inbox_path.parent / "joined-chat-speak-policy.json"
    if not policy_store.is_file():
        return False
    with exclusive_file_lock(_policy_lock_path(policy_store), operation="lark_joined_chat_policy"):
        state = _load_store(policy_store)
        row = state["chats"].get(chat_id)
        if not isinstance(row, dict):
            return False
        approved = [
            str(item)
            for item in (row.get("approved_message_ids") or [])
            if isinstance(item, str) and item
        ]
        if mid not in approved:
            return False
        row["approved_message_ids"] = [item for item in approved if item != mid]
        ack_pending = [
            str(item)
            for item in (row.get("ack_pending_message_ids") or [])
            if isinstance(item, str) and item and item != mid
        ]
        ack_pending.append(mid)
        row["ack_pending_message_ids"] = ack_pending[-_MAX_ONE_SHOT_GRANTS_PER_CHAT:]
        row["updated_at"] = _utc_now()
        _save_store(policy_store, state)
        return True


def consume_dynamic_joined_inbox_ack_pending(
    inbox_config: Mapping[str, Any],
    *,
    source_message_ids: Sequence[str],
) -> int:
    """Idempotently clear verified-delivery ACK bindings once inbox ACK executes."""
    targets = {str(mid or "").strip() for mid in source_message_ids if str(mid or "").strip()}
    if not targets:
        return 0
    inbox_path = inbox_config.get("inbox_path")
    reply_config = inbox_config.get("reply") or {}
    chat_id = str(reply_config.get("chat_id") or "").strip()
    if not isinstance(inbox_path, Path) or not LARK_CHAT_ID_PATTERN.fullmatch(chat_id):
        return 0
    if inbox_path.name != joined_chat_route_key(chat_id):
        return 0
    policy_store = inbox_path.parent / "joined-chat-speak-policy.json"
    if not policy_store.is_file():
        return 0
    with exclusive_file_lock(_policy_lock_path(policy_store), operation="lark_joined_chat_policy"):
        state = _load_store(policy_store)
        row = state["chats"].get(chat_id)
        if not isinstance(row, dict):
            return 0
        existing = [
            str(item)
            for item in (row.get("ack_pending_message_ids") or [])
            if isinstance(item, str) and item
        ]
        remaining = [item for item in existing if item not in targets]
        removed = len(existing) - len(remaining)
        if removed <= 0:
            return 0
        row["ack_pending_message_ids"] = remaining
        row["updated_at"] = _utc_now()
        _save_store(policy_store, state)
        return removed


def inspect_joined_chat_speak_status(store_path: Path) -> dict[str, Any]:
    """Return a redacted, public-safe status snapshot of discovered chats and pending grants."""
    state = _load_store(store_path)
    chats_summary = []
    for row in state["chats"].values():
        chats_summary.append(
            {
                "route_key": row.get("route_key"),
                "speak_policy": row.get("speak_policy"),
                "grant_source": row.get("grant_source"),
                "approved_one_shot_count": len(row.get("approved_message_ids") or []),
                "updated_at": row.get("updated_at"),
            }
        )
    pending = [
        render_speak_grant_approval_summary(r)
        for r in state["requests"]
        if r.get("status") == "pending"
    ]
    return {
        "ok": True,
        "schema_version": JOINED_CHAT_SPEAK_POLICY_SCHEMA_VERSION,
        "discovered_chat_count": len(chats_summary),
        "pending_request_count": len(pending),
        "chats": chats_summary,
        "pending_requests": pending,
    }


def materialize_joined_chat_route(
    project: str | Path,
    *,
    joined_policy: Mapping[str, Any],
    chat_id: str,
) -> dict[str, Any]:
    """Create or load the isolated per-chat inbox config for a dynamically discovered group."""
    cid = _validate_chat_id(chat_id)
    root = Path(project).expanduser().resolve()
    inbox_root_ref = str(joined_policy["inbox_root"]).strip().rstrip("/")
    route_key = joined_chat_route_key(cid)
    chat_inbox_rel = f"{inbox_root_ref}/{route_key}"
    config_rel = f"{chat_inbox_rel}/inbox.json"
    config_path = (root / config_rel).resolve()
    if not config_path.is_relative_to(root):
        raise ValueError("dynamic joined chat inbox config escapes project root")
    if not config_path.is_file():
        reply_tpl = dict(joined_policy["reply_template"])
        reply_tpl["chat_id"] = cid
        reply_tpl["enabled"] = True
        payload = {
            "schema_version": "lark_event_inbox_config_v0",
            "enabled": True,
            "inbox_dir": chat_inbox_rel,
            "capture_scope": "configured_chat_all",
            "material_review": {"enabled": True, "drain_limit": 12},
            "reply": reply_tpl,
        }
        config_path.parent.mkdir(parents=True, exist_ok=True)
        write_private_json_atomic(config_path, payload)
    inbox = load_lark_event_inbox_config(project=root, config_path=config_path)
    return {
        "route_key": route_key,
        "chat_id": cid,
        "event_inbox_config_ref": config_rel,
        "event_inbox_config_path": config_path,
        "inbox": inbox,
        "dynamic_joined": True,
    }


def _load_joined_policy_store_for_collector(
    *, project: str | Path, config_path: str | Path
) -> tuple[dict[str, Any], Path]:
    from .event_collector import load_lark_event_collector_config

    config = load_lark_event_collector_config(project=project, config_path=config_path)
    joined = config.get("joined_chats_policy") or {}
    if joined.get("enabled") is not True:
        raise ValueError("collector joined_chats_policy is not enabled in this collector config")
    store_path = joined_chat_policy_store_path(config["project"], joined["inbox_root"])
    return joined, store_path


def cli_inspect_joined_chat_speak_status(
    *, project: str | Path, config_path: str | Path
) -> dict[str, Any]:
    _, store_path = _load_joined_policy_store_for_collector(project=project, config_path=config_path)
    return inspect_joined_chat_speak_status(store_path)


def cli_request_joined_chat_speak_grant(
    *,
    project: str | Path,
    config_path: str | Path,
    chat_id: str,
    trigger_kind: str,
    message_id: str | None = None,
    sender_id: str | None = None,
    proposed_intent: str = "",
    message_preview: str = "",
    reopen: bool = False,
    execute: bool = False,
) -> dict[str, Any]:
    joined, store_path = _load_joined_policy_store_for_collector(project=project, config_path=config_path)
    return request_speak_grant(
        store_path,
        chat_id=chat_id,
        trigger_kind=trigger_kind,
        message_id=message_id,
        sender_id=sender_id,
        proposed_intent=proposed_intent,
        message_preview=message_preview,
        allow_proactive=joined.get("allow_proactive_speak_requests", True) is True,
        reopen=reopen,
        execute=execute,
    )


def cli_decide_joined_chat_speak_grant(
    *,
    project: str | Path,
    config_path: str | Path,
    decision: str,
    request_id: str | None = None,
    chat_id: str | None = None,
    actor_id: str | None = None,
    execute: bool = False,
) -> dict[str, Any]:
    _, store_path = _load_joined_policy_store_for_collector(project=project, config_path=config_path)
    return decide_speak_grant(
        store_path,
        decision=decision,
        request_id=request_id,
        chat_id=chat_id,
        actor_id=actor_id,
        execute=execute,
    )


def cli_register_agent_created_joined_chat(
    *,
    project: str | Path,
    config_path: str | Path,
    chat_id: str,
    agent_id: str,
    reason: str | None = None,
    execute: bool = False,
) -> dict[str, Any]:
    _, store_path = _load_joined_policy_store_for_collector(project=project, config_path=config_path)
    return register_agent_created_chat(
        store_path,
        chat_id=chat_id,
        agent_id=agent_id,
        reason=reason,
        execute=execute,
    )
