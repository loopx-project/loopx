"""Thin Python surface delegating Lark outbound formatting and readback verification to TypeScript `@loopx/lark`."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import html
import re
from typing import Any, Literal, cast

from ..ts_runtime import TsExtensionInvocationError, invoke_ts_module_export

_TS_OUTBOUND_MODULE = "packages/loopx-lark/src/outbound-readback.ts"

MentionIdentityKind = Literal["user_id", "open_id", "union_id"]
AT_MENTION_PATTERN = re.compile(
    r'<at\s+(?P<kind>user_id|open_id|union_id)="(?P<identity>[^"<>]+)">(?P<name>.*?)</at>',
    re.IGNORECASE,
)
MENTION_ID_KEYS = ("open_id", "user_id", "union_id")
FENCED_CODE_PATTERN = re.compile(r"```.*?```", re.DOTALL)
LITERAL_MENTION_PATTERN = re.compile(r"(?<![\w@])@[^\s@<>]+")
LARK_TEXT_REQUEST_MAX_BYTES = 150_000
DEFAULT_LARK_TEXT_LIMIT = 1200
LARK_PART_MARKER_BUDGET = len("(999/999) ")


class LarkOutboundTextError(ValueError):
    """Outbound Lark text cannot be delivered safely as plain text."""


@dataclass(frozen=True)
class LarkMention:
    identity_kind: MentionIdentityKind
    identity: str
    display_name: str

    def markup(self) -> str:
        identity = self.identity.strip()
        display_name = self.display_name.strip()
        if self.identity_kind not in MENTION_ID_KEYS:
            raise ValueError("unsupported Lark mention identity kind")
        if not identity or any(ch in identity for ch in '"<>'):
            raise ValueError("Lark mention identity is invalid")
        if not display_name:
            raise ValueError("Lark mention display name is required")
        return f'<at {self.identity_kind}="{identity}">{html.escape(display_name)}</at>'


def _call_ts_outbound(payload: Mapping[str, Any] | str, *, post_export: str | None = None) -> Any:
    try:
        if post_export:
            return invoke_ts_module_export("packages/loopx-lark/src/markdown-post.ts", post_export, payload)
        return invoke_ts_module_export(_TS_OUTBOUND_MODULE, "outboundRpcDispatch", payload)
    except TsExtensionInvocationError as exc:
        if exc.error_type == "LarkOutboundTextError":
            raise LarkOutboundTextError(exc.error_message) from None
        if exc.error_type in {"ValueError", "TypeError"}:
            raise ValueError(exc.error_message) from None
        raise


def normalize_lark_markdown_emphasis(text: str) -> str:
    return cast(str, _call_ts_outbound(text, post_export="normalizeLarkMarkdownEmphasis"))


def lark_markdown_post_content(text: str, *, image_keys: tuple[str, ...] = ()) -> str:
    return cast(str, _call_ts_outbound({"text": text, "imageKeys": image_keys}, post_export="renderMarkdownPost"))


def lark_markdown_preview_matches(
    *, text: str, payload: Mapping[str, Any], attachment_keys: tuple[str, ...] = (), image_keys: tuple[str, ...] = ()
) -> bool:
    return _call_ts_outbound({"text": text, "payload": dict(payload), "attachmentKeys": attachment_keys,
                              "imageKeys": image_keys}, post_export="larkMarkdownPreviewMatches") is True


def lark_markdown_readback_matches(
    *, text: str, message: Mapping[str, Any], attachment_keys: tuple[str, ...] = (),
    attachment_names: tuple[str, ...] = (), image_keys: tuple[str, ...] = (),
) -> bool:
    return _call_ts_outbound({"text": text, "message": dict(message), "attachmentKeys": attachment_keys,
                              "attachmentNames": attachment_names, "imageKeys": image_keys},
                             post_export="larkMarkdownReadbackMatches") is True


def post_request_bytes(text: str, template: Mapping[str, Any]) -> int:
    return int(_call_ts_outbound({"text": text, "template": dict(template)}, post_export="measureMarkdownRequest"))


def split_lark_markdown_posts(text: str, template: Mapping[str, Any], *, max_bytes: int | None = None) -> list[str]:
    return cast(list[str], _call_ts_outbound({
        "text": text, "template": dict(template), **({"maxBytes": max_bytes} if max_bytes is not None else {}),
    }, post_export="splitMarkdownRequest"))


def build_lark_mention_prefix(mentions: Sequence[LarkMention]) -> str:
    return cast(
        str,
        _call_ts_outbound({
            "op": "mention_prefix",
            "mentions": [
                {"identityKind": m.identity_kind, "identity": m.identity, "displayName": m.display_name}
                for m in mentions
            ],
        }),
    )


def expected_lark_mention_identities(text: str) -> dict[str, str]:
    return dict(_call_ts_outbound({"op": "expected_mentions", "text": text}))


def lark_member_identities(value: Any) -> set[str]:
    return set(_call_ts_outbound({"op": "member_identities", "value": value}))


def normalized_lark_lines(value: Any) -> str:
    return cast(str, _call_ts_outbound({"op": "normalized_lines", "value": value}))


def present_lark_conversation_text(text: str) -> str:
    return cast(str, _call_ts_outbound({"op": "present_conversation_text", "text": text}))


def normalize_lark_outbound_text(
    value: Any,
    *,
    limit: int | None = DEFAULT_LARK_TEXT_LIMIT,
    preserve_format: bool = False,
) -> str:
    return cast(
        str,
        _call_ts_outbound({"op": "normalize_text", "value": value, "limit": limit, "preserveFormat": preserve_format}),
    )


def prepare_lark_reply(
    text: str, *, source: Mapping[str, Any] | None, policy: str,
    topic_root: str | None, limit: int | None, markdown: bool,
) -> tuple[str, str]:
    # Keep message bodies and sender information out of the routing projection.
    result = _call_ts_outbound({
        "op": "prepare_reply", "value": text, "limit": limit, "preserveFormat": markdown,
        "policy": policy, "topicRoot": topic_root,
        "source": None if source is None else {
            key: source.get(key) for key in ("chat_type", "chat_mode", "thread_id", "root_id", "parent_id")
        },
    })
    return result["text"], result["placement"]


def split_lark_outbound_text(
    value: Any,
    *,
    limit: int = DEFAULT_LARK_TEXT_LIMIT,
    preserve_format: bool = False,
    max_parts: int | None = None,
    overflow_note: str | None = None,
) -> list[str]:
    return list(
        _call_ts_outbound({
            "op": "split_text",
            "value": value,
            "limit": limit,
            "preserveFormat": preserve_format,
            "maxParts": max_parts,
            "overflowNote": overflow_note,
        })
    )


def safe_lark_plain_text_fallback(value: Any) -> str:
    return cast(str, _call_ts_outbound({"op": "safe_plain_text_fallback", "value": value}))


def validate_lark_text_request_size(body: Mapping[str, Any]) -> None:
    _call_ts_outbound({"op": "validate_request_size", "body": dict(body)})


def lark_provider_preview_matches_outbound(*, outbound_text: str, payload: Mapping[str, Any]) -> bool:
    return bool(_call_ts_outbound({"op": "preview_matches", "outboundText": outbound_text, "payload": dict(payload)}))


def lark_readback_matches_outbound(
    *,
    outbound_text: str,
    message: Mapping[str, Any],
    verified_bot_aliases: Mapping[str, str] | None = None,
) -> bool:
    return bool(
        _call_ts_outbound({
            "op": "readback_matches",
            "outboundText": outbound_text,
            "message": dict(message),
            "verifiedBotAliases": dict(verified_bot_aliases) if verified_bot_aliases is not None else None,
        })
    )
