"""Lark-specific identity observation for a Core-owned conversation.

Each non-default profile independently verifies its App; private audiences
also verify the logged-in owner. Core receives only opaque, App-scoped
references. Tokens remain in lark-cli.
"""
from __future__ import annotations

import hashlib
import logging
import re
import time
from collections.abc import Callable, Mapping
from typing import Any

from .goal_channel_transport import APP_ID_PATTERN, app_profile_ref, call, json_payload, lark_args
from .identity_shapes import LARK_OPEN_ID_PATTERN as OPEN_ID_PATTERN
from .cli_transport import CommandRunner, identity_probe_failed

_TRANSIENT_IDENTITY_ERROR_RE = re.compile(
    r"(?:eof|timed?\s*out|deadline exceeded|connection reset|connection refused|"
    r"broken pipe|tls|handshake|502|503|504|bad gateway|service unavailable|"
    r"temporarily unavailable|network is unreachable|i/o timeout|proxyconnect|"
    r"temporary failure|too many requests|429)",
    re.IGNORECASE,
)
_NON_TRANSIENT_ERROR_TYPES = frozenset({"validation", "auth", "permission"})
_NON_TRANSIENT_ERROR_SUBTYPES = frozenset({"invalid_argument", "not_found", "unauthorized", "forbidden"})


def _is_transient_identity_failure(
    result: Mapping[str, Any],
    payload: Mapping[str, Any],
    identity: object,
) -> bool:
    """Return True only when a read-only `--verify` probe failed due to a transient transport error."""
    if result.get("timed_out") is True:
        return True
    err = payload.get("error")
    if isinstance(err, Mapping):
        if str(err.get("type") or "").lower() in _NON_TRANSIENT_ERROR_TYPES:
            return False
        if str(err.get("subtype") or "").lower() in _NON_TRANSIENT_ERROR_SUBTYPES:
            return False
    diag_parts = [str(result.get("stderr") or "")]
    if result.get("returncode") != 0:
        diag_parts.append(str(result.get("stdout") or ""))
        return bool(_TRANSIENT_IDENTITY_ERROR_RE.search("\n".join(diag_parts)))
    if not isinstance(identity, Mapping) or identity.get("verified") is True:
        return False
    if identity_probe_failed(identity):
        return True
    # Older CLI versions reported transport errors on a configured identity.
    if identity.get("available") is True:
        diag_parts.append(str(identity.get("message") or ""))
        return bool(_TRANSIENT_IDENTITY_ERROR_RE.search("\n".join(diag_parts)))
    return False


def identity_ref(*values: str) -> str:
    return hashlib.sha256("\0".join(values).encode("utf-8")).hexdigest()[:24]


class LarkOwnerIdentityUnavailable(ValueError):
    """A verified App lacks the separately verified private-chat owner."""

    def __init__(self, *, provider_ref: str = "", bot_app_id: str = "", bot_display_name: str = "") -> None:
        self.provider_ref = provider_ref
        self.bot_app_id = bot_app_id
        self.bot_display_name = bot_display_name
        super().__init__("The Lark App is verified, but its owner login is unavailable. Sign in to the same App with the original owner, then retry.")


def observe_lark_conversation_identity(*, profile: str, runner: CommandRunner,
                                       cli_bin: str, audience: str = "owner",
                                       max_attempts: int = 3,
                                       retry_delay_seconds: float = 0.25,
                                       sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    if audience not in {"owner", "group"}:
        raise ValueError("unsupported conversation audience")
    profile = app_profile_ref(profile)
    if profile.casefold() == "default":
        raise ValueError("private conversations require an explicit non-default App profile")
    attempts = max(1, int(max_attempts))
    cmd = lark_args(cli_bin=cli_bin, profile=profile, tail=["auth", "status", "--verify", "--json"])
    result: Mapping[str, Any] = {}
    payload: Mapping[str, Any] = {}
    bot: object = None
    owner: object = None
    app_id = ""
    for attempt in range(1, attempts + 1):
        result = call(runner, cmd)
        payload = json_payload(result)
        identities = payload.get("identities")
        identities = identities if isinstance(identities, Mapping) else {}
        bot, owner = identities.get("bot"), identities.get("user")
        app_id = str(payload.get("appId") or "")
        verified = (
            result.get("returncode") == 0
            and bool(APP_ID_PATTERN.fullmatch(app_id))
            and isinstance(bot, Mapping)
            and bot.get("available") is True
            and bot.get("verified") is True
        )
        if verified and (audience == "group" or (
            isinstance(owner, Mapping) and owner.get("available") is True and owner.get("verified") is True
        )):
            break
        # Re-read the complete pair. A previous successful App observation
        # cannot authorize the owner returned by a later invocation.
        transient = _is_transient_identity_failure(result, payload, owner if verified else bot)
        if transient and attempt < attempts:
            if retry_delay_seconds > 0:
                sleep(retry_delay_seconds * attempt)
            continue
        if transient:
            logging.getLogger(__name__).warning(
                "Lark identity probe exhausted identity=%s attempts=%d", "owner" if verified else "bot", attempt)
        if verified:
            raise LarkOwnerIdentityUnavailable(
                provider_ref=identity_ref(app_id), bot_app_id=app_id, bot_display_name=str(bot.get("appName") or ""),
            )
        raise ValueError("the selected App identity could not be verified")
    provider_ref = identity_ref(app_id)
    # A locally configured group grant belongs to this verified App. Its
    # principal never identifies a human or supplies private-owner authority.
    if audience == "group":
        operator_ref = identity_ref(provider_ref, "group")
    else:
        owner_id = str(owner.get("openId") or "")
        if not OPEN_ID_PATTERN.fullmatch(owner_id):
            raise ValueError("the selected App has no verified owner identity")
        operator_ref = identity_ref(provider_ref, owner_id)
    bot_open_id = str(bot.get("openId") or "")
    if not OPEN_ID_PATTERN.fullmatch(bot_open_id):
        bot_open_id = ""
    return {"transport_ref": profile, "provider_ref": provider_ref,
            "operator_ref": operator_ref, "verified": True,
            "consumer_ref": hashlib.sha256(app_id.encode("utf-8")).hexdigest()[:32],
            "bot_display_name": str(bot.get("appName") or ""),
            "bot_app_id": app_id, "bot_open_id": bot_open_id}


def lark_private_source(*, provider_ref: str, event: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize provider provenance; Core still decides whether it is admitted."""
    from .identity_shapes import LARK_CHAT_ID_PATTERN, LARK_MESSAGE_ID_PATTERN

    chat = str(event.get("chat_id") or "")
    sender = str(event.get("sender_id") or "")
    message = str(event.get("message_id") or "")
    if not (re.fullmatch(r"[a-f0-9]{24}", provider_ref) and LARK_CHAT_ID_PATTERN.fullmatch(chat)
            and LARK_MESSAGE_ID_PATTERN.fullmatch(message) and OPEN_ID_PATTERN.fullmatch(sender)):
        raise ValueError("incomplete private-message provenance")
    if event.get("chat_type") == "group":
        root = str(event.get("root_id") or message)
        if not LARK_MESSAGE_ID_PATTERN.fullmatch(root) or (event.get("parent_id") and not event.get("root_id")):
            raise ValueError("group topic root is unavailable")
        return {"source_ref": identity_ref(provider_ref, chat, root), "sender_ref": identity_ref(provider_ref, sender),
                "private_human_message": False, "group_human_message": event.get("sender_type") == "user",
                "group_ref": identity_ref(provider_ref, chat), "topic_ref": identity_ref(provider_ref, chat, root)}
    return {"source_ref": identity_ref(provider_ref, chat, sender), "sender_ref": identity_ref(provider_ref, sender),
            "private_human_message": event.get("chat_type") == "p2p" and event.get("sender_type") == "user"}
