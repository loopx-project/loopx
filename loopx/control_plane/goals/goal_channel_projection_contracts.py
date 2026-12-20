"""Typed contracts and redaction primitives for read-only Goal Channel projections."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Literal, TypedDict, cast


GOAL_CHANNEL_PROJECTION_SCHEMA_VERSION = "goal_channel_projection_v0"

RAW_MATERIAL_KEY_HINTS: tuple[str, ...] = (
    "credential",
    "local_path",
    "log",
    "raw",
    "secret",
    "stderr",
    "stdout",
    "token",
    "trace",
    "transcript",
)

PRIVATE_VALUE_HINTS: tuple[str, ...] = (
    "/private/",
    "/users/",
    "credential" + "-value",
    "secret" + "-value",
    "token" + "-value",
)

_PRIVATE_DOC_HOST = ".".join(("byte" + "dance", "lark" + "office"))
_PRIVATE_TEXT_MARKERS: tuple[str, ...] = (_PRIVATE_DOC_HOST, *PRIVATE_VALUE_HINTS)
_JSON_SCALAR_TYPES = frozenset((bool, int, float, type(None)))

_TodoRole = Literal["user", "agent"]
_GoalChannelMode = Literal["read_only"]
_GoalChannelWriteAuthority = Literal["none"]


class GoalChannelSourceRefs(TypedDict):
    status_generated_at: str | None
    active_state_updated_at: str | None
    latest_run_generated_at: str | None
    review_packet_generated_at: str | None
    event_ledger_source: Literal["run_history"]


class GoalChannelDecisionFrame(TypedDict):
    user_action_required: bool
    agent_action_required: bool
    quiet_noop_allowed: bool


class GoalChannelTruthContract(TypedDict):
    event_ledger_is_source_of_truth: Literal[True]
    projection_is_writable: Literal[False]
    write_authority: _GoalChannelWriteAuthority
    recompute_rule: str


class GoalChannelSourceWarning(TypedDict, total=False):
    kind: Literal["raw_or_private_material_omitted", "coordination_unavailable", "coordination_truncated"]
    key_names: list[str]
    message: str


def _mapping_or_empty(value: Mapping[str, object] | None) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def _as_mapping(value: Mapping[str, object] | None) -> dict[str, object]:
    return dict(value) if isinstance(value, Mapping) else {}


def _as_mappings(values: Sequence[Mapping[str, object]] | None) -> list[dict[str, object]]:
    if not values:
        return []
    return [dict(item) for item in values if isinstance(item, Mapping)]


def _private_str(text: str) -> bool:
    if len(text) < 7:
        return False
    has_slash = "/" in text
    has_dash = "-" in text
    has_dot = "." in text
    if not (has_slash or has_dash or has_dot):
        return False
    lowered = text.lower()
    if has_slash and ("/private/" in lowered or "/users/" in lowered):
        return True
    if has_dash and "-value" in lowered and (
        "credential-value" in lowered
        or "secret-value" in lowered
        or "token-value" in lowered
    ):
        return True
    if has_dot and _PRIVATE_DOC_HOST in lowered:
        return True
    return False


def _private_value(value: object) -> bool:
    value_type = type(value)
    if value_type is str:
        return _private_str(cast(str, value))
    if value_type in _JSON_SCALAR_TYPES:
        return False
    return _private_str(str(value))


def _has_raw_material_key_hint(lowered_key: str) -> bool:
    for hint in RAW_MATERIAL_KEY_HINTS:
        if hint in lowered_key:
            return True
    return False


def compact_goal_channel_text(value: object, *, limit: int = 180) -> str | None:
    if value is None or _private_value(value):
        return None
    text = " ".join(str(value).split())
    if not text:
        return None
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "..."


def _text(value: object, *, limit: int = 180) -> str | None:
    return compact_goal_channel_text(value, limit=limit)


def _copy_compact_text_fields(
    target: dict[str, object],
    source: Mapping[str, object],
    keys: tuple[str, ...],
    *,
    limit: int,
) -> None:
    for key in keys:
        value = _text(source.get(key), limit=limit)
        if value is not None:
            target[key] = value


def _raw_material_keys(*values: object) -> list[str]:
    keys: set[str] = set()

    def visit(value: object) -> bool:
        value_type = type(value)
        if value_type is str:
            return _private_str(cast(str, value))
        if value_type in _JSON_SCALAR_TYPES:
            return False
        if value_type is dict or isinstance(value, Mapping):
            has_private = False
            mapping = cast(Mapping[object, object], value)
            for key, child in mapping.items():
                key_str = key if type(key) is str else str(key)
                child_private = visit(child)
                lowered = key_str.lower()
                if child_private or _has_raw_material_key_hint(lowered):
                    keys.add(key_str)
                if child_private or _private_str(key_str):
                    has_private = True
            return has_private
        if value_type is list or value_type is tuple:
            has_private = False
            seq = cast(Sequence[object], value)
            for child in seq:
                if visit(child):
                    has_private = True
            return has_private
        return _private_str(str(value))

    for value in values:
        visit(value)
    return sorted(keys)


def _first_text(*values: object, limit: int = 180) -> str | None:
    for value in values:
        text = _text(value, limit=limit)
        if text:
            return text
    return None


def _project_asset(status_item: Mapping[str, object]) -> Mapping[str, object]:
    asset = status_item.get("project_asset")
    return asset if isinstance(asset, Mapping) else {}


def _interaction_channel(interaction: object, key: str) -> Mapping[str, object]:
    if not isinstance(interaction, Mapping):
        return {}
    channel = interaction.get(key)
    return channel if isinstance(channel, Mapping) else {}
