from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from functools import lru_cache
import json
from pathlib import Path
import re
from typing import cast
from urllib.parse import quote, unquote

from ..effect_runtime import EffectRuntimeRejected, effect_runtime_result
from .resume_condition import (
    TODO_RESUME_KIND_CAPACITY_AVAILABLE as TODO_RESUME_KIND_CAPACITY_AVAILABLE,
    TODO_RESUME_KIND_MONITOR_CHANGED as TODO_RESUME_KIND_MONITOR_CHANGED,
    TODO_RESUME_KIND_PR_MERGED as TODO_RESUME_KIND_PR_MERGED,
    TODO_RESUME_KIND_RESUME_AT as TODO_RESUME_KIND_RESUME_AT,
    TODO_RESUME_KIND_TODO_DONE as TODO_RESUME_KIND_TODO_DONE,
    TODO_RESUME_KIND_VALUES as TODO_RESUME_KIND_VALUES,
    normalize_supported_todo_resume_when as normalize_supported_todo_resume_when,
    normalize_todo_generation as normalize_todo_generation,
    normalize_todo_resume_when as normalize_todo_resume_when,
    require_supported_todo_resume_when as require_supported_todo_resume_when,
)
from .text import (
    NEXT_ACTION_ADVANCEMENT_HINT_PATTERNS as NEXT_ACTION_ADVANCEMENT_HINT_PATTERNS,
    NEXT_ACTION_HARD_MONITOR_PATTERNS as NEXT_ACTION_HARD_MONITOR_PATTERNS,
    TODO_ACTION_KIND_ADVANCEMENT_VALUES as TODO_ACTION_KIND_ADVANCEMENT_VALUES,
    TODO_ACTION_KIND_MONITOR_VALUES as TODO_ACTION_KIND_MONITOR_VALUES,
    TODO_ACTION_KIND_PATTERN as TODO_ACTION_KIND_PATTERN,
    TODO_ADVANCEMENT_OVERRIDE_PATTERNS as TODO_ADVANCEMENT_OVERRIDE_PATTERNS,
    TODO_ADVANCEMENT_PATTERNS as TODO_ADVANCEMENT_PATTERNS,
    TODO_AGENT_CLAIM_PATTERN as TODO_AGENT_CLAIM_PATTERN,
    TODO_BLOCKED_MONITOR_PATTERNS as TODO_BLOCKED_MONITOR_PATTERNS,
    TODO_CAPABILITY_BINDING_REF_PATTERN as TODO_CAPABILITY_BINDING_REF_PATTERN,
    TODO_CAPABILITY_PATTERN as TODO_CAPABILITY_PATTERN,
    TODO_CONTINUATION_POLICY_VALUES as TODO_CONTINUATION_POLICY_VALUES,
    TODO_EXPLORE_RESULT_NODE_REF_PATTERN as TODO_EXPLORE_RESULT_NODE_REF_PATTERN,
    TODO_HARD_MONITOR_PATTERNS as TODO_HARD_MONITOR_PATTERNS,
    TODO_ID_PATTERN as TODO_ID_PATTERN,
    TODO_LEGACY_TERMINAL_STATUS_VALUES as TODO_LEGACY_TERMINAL_STATUS_VALUES,
    TODO_MONITOR_METADATA_FIELDS as TODO_MONITOR_METADATA_FIELDS,
    TODO_MONITOR_PATTERNS as TODO_MONITOR_PATTERNS,
    TODO_REMOVED_REVIEW_CONTINUATION_POLICY_VALUES as TODO_REMOVED_REVIEW_CONTINUATION_POLICY_VALUES,
    TODO_REPLAN_OBLIGATION_ID_PATTERN as TODO_REPLAN_OBLIGATION_ID_PATTERN,
    TODO_STATUS_BLOCKED as TODO_STATUS_BLOCKED,
    TODO_STATUS_DEFERRED as TODO_STATUS_DEFERRED,
    TODO_STATUS_DONE as TODO_STATUS_DONE,
    TODO_STATUS_OPEN as TODO_STATUS_OPEN,
    TODO_STATUS_VALUES as TODO_STATUS_VALUES,
    TODO_TASK_CLASS_ADVANCEMENT as TODO_TASK_CLASS_ADVANCEMENT,
    TODO_TASK_CLASS_BLOCKER as TODO_TASK_CLASS_BLOCKER,
    TODO_TASK_CLASS_MONITOR as TODO_TASK_CLASS_MONITOR,
    TODO_TASK_CLASS_USER_ACTION as TODO_TASK_CLASS_USER_ACTION,
    TODO_TASK_CLASS_USER_GATE as TODO_TASK_CLASS_USER_GATE,
    TODO_TASK_CLASS_VALUES as TODO_TASK_CLASS_VALUES,
    TODO_TASK_DOMAIN_PATTERN as TODO_TASK_DOMAIN_PATTERN,
    TODO_TASK_PATTERN as TODO_TASK_PATTERN,
    TODO_TERMINAL_STATUS_VALUES as TODO_TERMINAL_STATUS_VALUES,
    TODO_WRITE_SCOPE_MAX_CHARS as TODO_WRITE_SCOPE_MAX_CHARS,
    ReplanSuccessorSemanticBinding as ReplanSuccessorSemanticBinding,
    TodoContinuationPolicy as TodoContinuationPolicy,
    _READ_LEGACY_CODEC as _READ_LEGACY_CODEC,
    _TODO_TEXT_CLASS_RULES as _TODO_TEXT_CLASS_RULES,
    _choice_token as _choice_token,
    _dedupe_normalized as _dedupe_normalized,
    _match_token as _match_token,
    _normalize_single_capability as _normalize_single_capability,
    _normalize_single_explore_ref as _normalize_single_explore_ref,
    _normalize_single_write_scope as _normalize_single_write_scope,
    _normalize_todo_excluded_agents as _normalize_todo_excluded_agents,
    _split_delimited_items as _split_delimited_items,
    build_todo_id as build_todo_id,
    compact_todo_text as compact_todo_text,
    merge_todo_id_lists as merge_todo_id_lists,
    next_action_requires_advancement_text as next_action_requires_advancement_text,
    normalize_explicit_todo_task_class as normalize_explicit_todo_task_class,
    normalize_explore_result_node_refs as normalize_explore_result_node_refs,
    normalize_removed_todo_continuation_policy as normalize_removed_todo_continuation_policy,
    normalize_required_capabilities as normalize_required_capabilities,
    normalize_required_write_scopes as normalize_required_write_scopes,
    normalize_target_capabilities as normalize_target_capabilities,
    normalize_todo_action_kind as normalize_todo_action_kind,
    normalize_todo_blocks_agent as normalize_todo_blocks_agent,
    normalize_todo_bound_agent as normalize_todo_bound_agent,
    normalize_todo_capability_binding_ref as normalize_todo_capability_binding_ref,
    normalize_todo_claimed_by as normalize_todo_claimed_by,
    normalize_todo_continuation_policy as normalize_todo_continuation_policy,
    normalize_todo_excluded_agents as normalize_todo_excluded_agents,
    normalize_todo_global_gate as normalize_todo_global_gate,
    normalize_todo_goal_bound as normalize_todo_goal_bound,
    normalize_todo_id as normalize_todo_id,
    normalize_todo_id_list as normalize_todo_id_list,
    normalize_todo_replan_obligation_id as normalize_todo_replan_obligation_id,
    normalize_todo_role as normalize_todo_role,
    normalize_todo_status as normalize_todo_status,
    normalize_todo_task_class as normalize_todo_task_class,
    normalize_todo_task_domain as normalize_todo_task_domain,
    normalize_todo_task_repository as normalize_todo_task_repository,
    normalize_todo_watch_only as normalize_todo_watch_only,
    replan_successor_semantic_binding as replan_successor_semantic_binding,
    require_todo_excluded_agents as require_todo_excluded_agents,
    resolve_next_user_task_class as resolve_next_user_task_class,
    todo_done_for_status as todo_done_for_status,
    todo_marker_for_status as todo_marker_for_status,
    todo_status_from_marker as todo_status_from_marker,
    todo_task_class_for_text as todo_task_class_for_text,
    todo_terminal_for_status as todo_terminal_for_status,
)

# ---------------------------------------------------------------------------
# Todo completion state facade (TypeScript-owned wire vocabulary)
# ---------------------------------------------------------------------------

TODO_COMPLETION_STATE_REQUEST_SCHEMA = "loopx_todo_completion_state_request_v0"
TODO_COMPLETION_STATE_RESULT_SCHEMA = "loopx_todo_completion_state_result_v0"
_COMPLETION_VALUE_CODEC = json.loads(
    Path(__file__).with_name("completion_value_codec.json").read_text(encoding="utf-8")
)


class TodoCompletionContinuation(str, Enum):
    """Stable Python import compatibility for the persisted wire values."""

    ACTIVE_GOAL = "active_goal"
    SUCCESSOR = "successor"
    NO_FOLLOWUP = "no_followup"


class TodoCompletionRecovery(str, Enum):
    """Stable Python import compatibility for the persisted wire value."""

    SAME_TURN_TERMINAL_CLOSEOUT = "same_turn_terminal_closeout"
    LIFECYCLE_REENTRY_TERMINAL_CLOSEOUT = "lifecycle_reentry_terminal_closeout"


def _completion_string_value(value: object) -> str:
    return str(value or "")


def _completion_no_followup_value(value: object) -> bool | str:
    return value if isinstance(value, bool) else _completion_string_value(value)


@lru_cache(maxsize=64)
def _normalize_completion_cached(kind: str, value: bool | str) -> bool | str | None:
    if kind == "no_followup":
        if isinstance(value, bool):
            return value
        candidate = value.strip(_COMPLETION_VALUE_CODEC["ecmascript_trim"]).lower()
        if candidate in _COMPLETION_VALUE_CODEC["true_tokens"]:
            return True
        if candidate in _COMPLETION_VALUE_CODEC["false_tokens"]:
            return False
        return None
    candidate = str(value).strip(_COMPLETION_VALUE_CODEC["ecmascript_trim"]).lower()
    vocabulary = TodoCompletionContinuation if kind == "continuation" else TodoCompletionRecovery
    return candidate if candidate in {item.value for item in vocabulary} else None


def normalize_todo_no_followup(value: object) -> bool | None:
    normalized = _normalize_completion_cached("no_followup", _completion_no_followup_value(value))
    return normalized if isinstance(normalized, bool) else None


def normalize_todo_completion_continuation(value: object) -> str | None:
    normalized = _normalize_completion_cached("continuation", _completion_string_value(value))
    return normalized if isinstance(normalized, str) else None


def normalize_todo_completion_recovery(value: object) -> str | None:
    normalized = _normalize_completion_cached("recovery", _completion_string_value(value))
    return normalized if isinstance(normalized, str) else None


def require_todo_completion_metadata(key: str, value: object) -> str | None:
    raw = _completion_string_value(value)
    if key == "completion_continuation":
        normalized = _normalize_completion_cached("continuation", raw)
        if normalized is None:
            raise ValueError(
                "completion_continuation must be one of: active_goal, successor, no_followup"
            )
    else:
        normalized = _normalize_completion_cached("recovery", raw)
        if normalized is None and raw != "":
            raise ValueError(
                "completion_recovery must be same_turn_terminal_closeout "
                "or lifecycle_reentry_terminal_closeout"
            )
    return cast(str | None, normalized)


TODO_METADATA_PATTERN = re.compile(r"^\s*<!--\s*loopx:(?:todo\s+)?(?P<body>.*?)\s*-->\s*$")
TODO_METADATA_TOKEN_PATTERN = re.compile(
    r"(?<!\S)(?P<key>[a-z_][a-z0-9_]*)=(?P<value>[^\s<>]+)"
)
TODO_DECISION_SCOPE_KEY_PATTERN = re.compile(r"^(?:\*|[a-z0-9][a-z0-9_.:@*/-]{0,95})$")


TODO_DECISION_SCOPE_SCHEMA_VERSION = "decision_scope_v0"
TODO_DECISION_SCOPE_OUTCOME_SCHEMA_VERSION = "todo_decision_scope_outcome_v0"
TODO_DECISION_OUTCOME_VALUES = {"approve", "reject", "cancel"}
TODO_DECISION_SCOPE_KIND_VALUES = {
    "private_read",
    "write_scope",
    "resource",
    "production",
    "public_claim",
    "direction",
    "other",
}
TODO_DECISION_SCOPE_GRANULARITY_VALUES = {
    "action",
    "lane",
    "goal",
    "project",
    "global",
}

def _format_scope_identity(scope: Mapping[str, object]) -> str:
    return f"{scope['kind']}:{scope['granularity']}:{scope['scope_key']}"


def normalize_todo_decision_scope(value: object) -> dict[str, str] | None:
    """Normalize the compact decision-scope metadata token.

    Markdown todo metadata stores the v0 shape as
    ``kind:granularity:scope_key`` so authors do not need to embed JSON in
    active-state comments. Status and quota expose the normalized object.
    """

    raw_kind: object = None
    raw_granularity: object = None
    raw_scope_key: object = None
    raw_decision_id: object = None
    if isinstance(value, dict):
        raw_kind = value.get("kind")
        raw_granularity = value.get("granularity")
        raw_scope_key = value.get("scope_key")
        raw_decision_id = value.get("decision_id")
    else:
        candidate = compact_todo_text(value).lower()
        parts = candidate.split(":", 2)
        if len(parts) != 3:
            return None
        raw_kind, raw_granularity, raw_scope_key = parts

    kind = compact_todo_text(raw_kind).lower()
    granularity = compact_todo_text(raw_granularity).lower()
    scope_key = compact_todo_text(raw_scope_key).lower()
    if kind not in TODO_DECISION_SCOPE_KIND_VALUES:
        return None
    if granularity not in TODO_DECISION_SCOPE_GRANULARITY_VALUES:
        return None
    if not TODO_DECISION_SCOPE_KEY_PATTERN.match(scope_key):
        return None

    payload: dict[str, str] = {
        "schema_version": TODO_DECISION_SCOPE_SCHEMA_VERSION,
        "kind": kind,
        "granularity": granularity,
        "scope_key": scope_key,
    }
    decision_id = normalize_todo_id(raw_decision_id)
    if decision_id:
        payload["decision_id"] = decision_id
    return payload


def normalize_todo_decision_outcome(value: object) -> str | None:
    return _choice_token(value, TODO_DECISION_OUTCOME_VALUES)


def require_todo_decision_outcome(value: object) -> str:
    outcome = normalize_todo_decision_outcome(value)
    if not outcome:
        raise ValueError(
            "decision_outcome must be one of: "
            + ", ".join(sorted(TODO_DECISION_OUTCOME_VALUES))
        )
    return outcome


def require_todo_decision_scope(value: object) -> dict[str, str]:
    scope = normalize_todo_decision_scope(value)
    if not scope:
        raise ValueError(
            "decision_scope must use kind:granularity:scope_key, such as "
            "private_read:project:authority"
        )
    return scope


def _normalize_todo_required_decision_scopes(
    value: object,
    *,
    strict: bool,
) -> list[dict[str, str]]:
    scopes: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for raw in _split_delimited_items(value):
        scope = normalize_todo_decision_scope(raw)
        if not scope:
            if strict:
                raise ValueError(
                    "required_decision_scopes must contain "
                    "kind:granularity:scope_key tokens"
                )
            continue
        identity = (scope["kind"], scope["granularity"], scope["scope_key"])
        if identity in seen:
            continue
        seen.add(identity)
        scopes.append(scope)
    return scopes


def normalize_todo_required_decision_scopes(value: object) -> list[dict[str, str]]:
    return _normalize_todo_required_decision_scopes(value, strict=False)


def require_todo_required_decision_scopes(value: object) -> list[dict[str, str]]:
    return _normalize_todo_required_decision_scopes(value, strict=True)


def decision_scope_metadata_value(value: object) -> str | None:
    return None if value is None else _format_scope_identity(require_todo_decision_scope(value))


def required_decision_scopes_metadata_value(value: object) -> str | None:
    if value is None:
        return None
    scopes = require_todo_required_decision_scopes(value)
    return ",".join(_format_scope_identity(scope) for scope in scopes) or None


def normalize_todo_decision_scope_outcomes(value: object) -> list[dict[str, object]]:
    raw_values = _split_delimited_items(value, split_regex=False)
    outcomes: list[dict[str, object]] = []
    positions: dict[tuple[str, str, str], int] = {}
    for raw in raw_values:
        raw_outcome: object = None
        raw_scope: object = None
        raw_source_todo_id: object = None
        if isinstance(raw, dict):
            raw_outcome = raw.get("outcome")
            raw_scope = raw.get("decision_scope") or raw.get("scope")
            raw_source_todo_id = raw.get("source_todo_id")
        else:
            parts = str(raw or "").split("|", 2)
            if len(parts) == 3:
                raw_outcome, raw_scope, raw_source_todo_id = parts
        outcome = normalize_todo_decision_outcome(raw_outcome)
        scope = normalize_todo_decision_scope(raw_scope)
        source_todo_id = normalize_todo_id(raw_source_todo_id)
        if not outcome or not scope or not source_todo_id:
            continue
        payload: dict[str, object] = {
            "schema_version": TODO_DECISION_SCOPE_OUTCOME_SCHEMA_VERSION,
            "outcome": outcome,
            "decision_scope": scope,
            "source_todo_id": source_todo_id,
        }
        identity = (scope["kind"], scope["granularity"], scope["scope_key"])
        if identity in positions:
            outcomes[positions[identity]] = payload
        else:
            positions[identity] = len(outcomes)
            outcomes.append(payload)
    return outcomes


def _format_decision_scope_outcome_token(item: Mapping[str, object]) -> str:
    raw_scope = item.get("decision_scope")
    scope = raw_scope if isinstance(raw_scope, Mapping) else {}
    return f"{item.get('outcome', '')}|{_format_scope_identity(scope)}|{item.get('source_todo_id', '')}"


def decision_scope_outcomes_metadata_value(value: object) -> str | None:
    outcomes = normalize_todo_decision_scope_outcomes(value)
    if not outcomes:
        return None
    return ",".join(_format_decision_scope_outcome_token(item) for item in outcomes)


def encode_metadata_value(value: object, *, preserve_whitespace: bool = False) -> str:
    text = str(value or "") if preserve_whitespace else compact_todo_text(value)
    return quote(text, safe="ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.:-")


def decode_metadata_value(value: object, *, preserve_whitespace: bool = False) -> str:
    text = unquote(str(value or ""))
    return text if preserve_whitespace else compact_todo_text(text)


MetadataValueNormalizer = Callable[[object], object]
MetadataValueEncoder = Callable[[object], str | None]
MetadataInvalidPredicate = Callable[[object], bool]


def _truthy_value(value: object) -> object:
    return value if value else None


def _nonempty_metadata_text(value: object) -> str | None:
    return compact_todo_text(value) or None


def _nonblank_verbatim_metadata_text(value: object) -> str | None:
    if not isinstance(value, str):
        text = str(value or "")
        return text if text.strip() else None
    return value if value.strip() else None


def _optional_output_bool(value: object) -> bool | None:
    return None if value is None else bool(value)


def _metadata_bool_text(value: object) -> str:
    return "true" if value else "false"


def _metadata_csv(value: object) -> str:
    if isinstance(value, Iterable) and not isinstance(value, (str, bytes)):
        return ",".join(str(item) for item in value)
    return str(value or "")


def _normalize_optional_decision_scope_for_write(value: object) -> dict[str, str] | None:
    return None if value is None else require_todo_decision_scope(value)


TODO_SUPERVISE_RECOMMENDATION_SCHEMA_VERSION = "todo_supervise_recommendation_v0"
TODO_SUPERVISE_RECOMMENDATION_ACTIONS = frozenset({"complete", "delegate"})
_SUPERVISE_REC_FIELDS = frozenset({"schema_version", "action", "summary", "reversible", "note"})


def normalize_todo_supervise_recommendation(value: object) -> dict[str, object] | None:
    """Thin Python transport validator for `supervise_recommendation_v0` (canonical rules in TS)."""
    import json
    import re

    if value is None:
        return None
    candidate: object = value
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            candidate = json.loads(stripped)
        except json.JSONDecodeError:
            return None
    if not isinstance(candidate, dict):
        return None
    if set(candidate) - _SUPERVISE_REC_FIELDS:
        return None
    if candidate.get("schema_version") not in (None, TODO_SUPERVISE_RECOMMENDATION_SCHEMA_VERSION):
        return None
    action = str(candidate.get("action") or "").strip().lower()
    if action not in TODO_SUPERVISE_RECOMMENDATION_ACTIONS:
        return None
    reversible = candidate.get("reversible")
    if not isinstance(reversible, bool):
        return None
    raw_summary = candidate.get("summary")
    if not isinstance(raw_summary, str):
        return None
    summary = " ".join(raw_summary.split())
    if not summary or len(summary) > 240:
        return None
    private_pat = re.compile(r"(?:^|[\s\"'`])(?:/(?:Users|home|data\d+|root|private/var)/|[A-Za-z]:\\|\\\\[A-Za-z0-9._-]+\\)")
    if private_pat.search(summary):
        return None
    out: dict[str, object] = {
        "schema_version": TODO_SUPERVISE_RECOMMENDATION_SCHEMA_VERSION,
        "action": action,
        "summary": summary,
        "reversible": reversible,
    }
    raw_note = candidate.get("note")
    if raw_note is not None:
        if not isinstance(raw_note, str):
            return None
        note = " ".join(raw_note.split())
        if len(note) > 400 or (note and private_pat.search(note)):
            return None
        if note:
            out["note"] = note
    return out


def _normalize_optional_supervise_recommendation_for_write(value: object) -> dict[str, object] | None:
    if value is None:
        return None
    normalized = normalize_todo_supervise_recommendation(value)
    if normalized is None:
        raise ValueError("supervise_recommendation must be a valid todo_supervise_recommendation_v0 object")
    return normalized


def supervise_recommendation_metadata_value(value: object) -> str | None:
    import json

    normalized = _normalize_optional_supervise_recommendation_for_write(value)
    return None if normalized is None else json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))


def _normalize_optional_required_decision_scopes_for_write(
    value: object,
) -> list[dict[str, str]]:
    return [] if value is None else require_todo_required_decision_scopes(value)


@dataclass(frozen=True)
class _TodoMetadataField:
    key: str
    read_normalizer: MetadataValueNormalizer
    write_normalizer: MetadataValueNormalizer | None = None
    encoder: MetadataValueEncoder = str
    invalid_when: MetadataInvalidPredicate = bool
    invalid_message: str | None = None
    read_fallback_key: str | None = None
    read_fallback_normalizer: MetadataValueNormalizer | None = None
    block_field: bool = True
    preserve_whitespace: bool = False

    def normalize_for_write(self, value: object) -> object:
        normalizer = self.write_normalizer or self.read_normalizer
        normalized = normalizer(value)
        if (
            self.invalid_message
            and self.invalid_when(value)
            and not _metadata_value_is_present(normalized)
        ):
            raise ValueError(self.invalid_message)
        return normalized


def _metadata_value_is_present(value: object) -> bool:
    return value is not None and value != "" and value != []


def _bool_field(key: str, read_normalizer: MetadataValueNormalizer) -> _TodoMetadataField:
    return _TodoMetadataField(
        key,
        read_normalizer,
        write_normalizer=_optional_output_bool,
        encoder=_metadata_bool_text,
        invalid_when=lambda value: value is not None,
    )


def _todo_id_message(key: str) -> str:
    return f"{key} must use the public token shape todo_<letters-digits-underscore-hyphen>"


def _csv_field(
    key: str,
    read_normalizer: MetadataValueNormalizer,
    *,
    write_normalizer: MetadataValueNormalizer | None = None,
    invalid_message: str | None = None,
) -> _TodoMetadataField:
    return _TodoMetadataField(
        key,
        read_normalizer,
        write_normalizer=write_normalizer,
        encoder=_metadata_csv,
        invalid_message=invalid_message,
    )


_TODO_METADATA_FIELD_SCHEMA = (
    _TodoMetadataField("todo_id", normalize_todo_id, invalid_message=_todo_id_message("todo_id")),
    _TodoMetadataField(
        "status", normalize_todo_status,
        invalid_message="todo status must be one of: " + ", ".join(sorted(TODO_STATUS_VALUES)),
    ),
    _TodoMetadataField("role", normalize_todo_role, invalid_message="todo role must be one of: agent, user"),
    _TodoMetadataField(
        "task_class", normalize_explicit_todo_task_class,
        invalid_message="todo task_class must be one of: " + ", ".join(sorted(TODO_TASK_CLASS_VALUES)),
    ),
    _TodoMetadataField(
        "action_kind", normalize_todo_action_kind,
        invalid_message="todo action_kind must be a public-safe token: lowercase letters, digits, '_' or '-'",
    ),
    _TodoMetadataField(
        "task_domain", normalize_todo_task_domain,
        invalid_message="todo task_domain must be a public-safe token: lowercase letters, digits, '_', '-' or '.'",
    ),
    _TodoMetadataField(
        "capability_binding_ref", normalize_todo_capability_binding_ref,
        invalid_message="capability_binding_ref must be a public-safe namespaced token",
    ),
    _TodoMetadataField(
        "task_repository", normalize_todo_task_repository,
        invalid_message="todo task_repository must be a credential-free Git remote or canonical git:<host>/<path> identity",
    ),
    _TodoMetadataField(
        "continuation_policy", normalize_todo_continuation_policy,
        invalid_message="todo continuation_policy must be one of: " + ", ".join(sorted(TODO_CONTINUATION_POLICY_VALUES)),
        read_fallback_key="removed_continuation_policy",
        read_fallback_normalizer=normalize_removed_todo_continuation_policy,
    ),
    _TodoMetadataField(
        "removed_continuation_policy", normalize_removed_todo_continuation_policy,
        invalid_message=(
            "removed_continuation_policy must be one of: "
            + ", ".join(sorted(TODO_REMOVED_REVIEW_CONTINUATION_POLICY_VALUES))
        ),
        block_field=False,
    ),
    _csv_field(
        "required_write_scopes", normalize_required_write_scopes,
        invalid_message="required_write_scopes must contain public-safe relative scope tokens",
    ),
    _csv_field(
        "required_capabilities", normalize_required_capabilities,
        invalid_message="required_capabilities must contain public-safe capability tokens",
    ),
    _csv_field(
        "target_capabilities", normalize_target_capabilities,
        invalid_message="target_capabilities must contain public-safe capability tokens",
    ),
    _csv_field(
        "explore_result_node_refs", normalize_explore_result_node_refs,
        invalid_message="explore_result_node_refs must contain public-safe Explore node ids",
    ),
    _TodoMetadataField(
        "decision_scope", normalize_todo_decision_scope,
        write_normalizer=_normalize_optional_decision_scope_for_write,
        encoder=decision_scope_metadata_value,
        invalid_when=lambda value: value is not None,
    ),
    _TodoMetadataField(
        "supervise_recommendation", normalize_todo_supervise_recommendation,
        write_normalizer=_normalize_optional_supervise_recommendation_for_write,
        encoder=supervise_recommendation_metadata_value,
        invalid_when=lambda value: value is not None,
    ),
    _TodoMetadataField(
        "required_decision_scopes", normalize_todo_required_decision_scopes,
        write_normalizer=_normalize_optional_required_decision_scopes_for_write,
        encoder=required_decision_scopes_metadata_value,
    ),
    _TodoMetadataField(
        "decision_outcome", normalize_todo_decision_outcome,
        invalid_message="decision_outcome must be one of: " + ", ".join(sorted(TODO_DECISION_OUTCOME_VALUES)),
    ),
    _TodoMetadataField(
        "decision_scope_outcomes", normalize_todo_decision_scope_outcomes,
        encoder=decision_scope_outcomes_metadata_value,
        invalid_message="decision_scope_outcomes must contain outcome, decision_scope, and source_todo_id",
    ),
    _TodoMetadataField(
        "claimed_by", normalize_todo_claimed_by,
        invalid_message="claimed_by must be a public-safe agent token such as codex-main-control",
    ),
    _TodoMetadataField(
        "last_actor_agent_id", normalize_todo_claimed_by,
        invalid_message="last_actor_agent_id must be a public-safe agent token",
    ),
    _TodoMetadataField(
        "bound_agent", normalize_todo_bound_agent,
        invalid_message="bound_agent must be a public-safe agent token such as codex-main-control",
    ),
    _bool_field("goal_bound", normalize_todo_goal_bound),
    _TodoMetadataField(
        "blocks_agent", normalize_todo_blocks_agent,
        invalid_message="blocks_agent must be a public-safe agent token such as codex-side-bypass",
    ),
    _csv_field("excluded_agents", normalize_todo_excluded_agents, write_normalizer=require_todo_excluded_agents),
    _bool_field("global_gate", normalize_todo_global_gate),
    _TodoMetadataField("unblocks_todo_id", normalize_todo_id, invalid_message=_todo_id_message("unblocks_todo_id")),
    _csv_field(
        "successor_todo_ids", normalize_todo_id_list,
        invalid_message="successor_todo_ids must contain public todo_<letters-digits-underscore-hyphen> tokens",
    ),
    _TodoMetadataField(
        "completion_continuation", normalize_todo_completion_continuation,
        invalid_message="completion_continuation must be one of: active_goal, successor, no_followup",
    ),
    _TodoMetadataField(
        "completion_recovery", normalize_todo_completion_recovery,
        invalid_message="completion_recovery must be same_turn_terminal_closeout or lifecycle_reentry_terminal_closeout",
    ),
    _TodoMetadataField(
        "replan_obligation_id", normalize_todo_replan_obligation_id,
        invalid_message="replan_obligation_id must use the current replan-<16 lowercase hex> identity",
    ),
    _TodoMetadataField(
        "resume_when", normalize_todo_resume_when,
        invalid_message=(
            "resume_when must be public-safe, e.g. todo_done:todo_ab12cd34ef56, "
            "monitor_changed:todo_monitor123, pr_merged:#532, or capacity_available:short_pool"
        ),
    ),
    _TodoMetadataField(
        "resume_monitor_generation", normalize_todo_generation,
        invalid_message="resume_monitor_generation must be a non-negative integer",
    ),
    _bool_field("no_followup", normalize_todo_no_followup),
    *(
        _TodoMetadataField(
            key, _nonempty_metadata_text,
            write_normalizer=normalize_todo_generation if key == "material_change_generation" else _truthy_value,
        )
        for key in TODO_MONITOR_METADATA_FIELDS
    ),
    *(
        _TodoMetadataField(key, _nonempty_metadata_text, write_normalizer=_truthy_value)
        for key in (
            "note", "evidence", "reason", "created_at", "completed_at", "updated_at",
            "completion_turn_key", "completion_receipt_id",
        )
    ),
    # The declaration digest includes exact command arguments and label text.
    # Percent encoding keeps these values within one Markdown comment line.
    *(
        _TodoMetadataField(key, _nonblank_verbatim_metadata_text, write_normalizer=_truthy_value, preserve_whitespace=True)
        for key in ("validation_command", "validation_command_argv")
    ),
    _TodoMetadataField("validation_label", _truthy_value, preserve_whitespace=True),
    _TodoMetadataField("validation_timeout_seconds", _nonempty_metadata_text, write_normalizer=_truthy_value),
    _TodoMetadataField("superseded_by", normalize_todo_id, invalid_message=_todo_id_message("superseded_by")),
)

_TODO_METADATA_FIELD_BY_TOKEN = {
    field.key: field for field in _TODO_METADATA_FIELD_SCHEMA
}


def parse_todo_metadata_tokens(line: str) -> list[tuple[str, str]] | None:
    match = TODO_METADATA_PATTERN.match(line)
    if not match:
        return None
    tokens = []
    for token in TODO_METADATA_TOKEN_PATTERN.finditer(match.group("body")):
        key = token.group("key")
        field = _TODO_METADATA_FIELD_BY_TOKEN.get(key)
        value = decode_metadata_value(
            token.group("value"),
            preserve_whitespace=field is not None and field.preserve_whitespace,
        )
        tokens.append((key, value))
    return tokens


def _todo_metadata_block_fields() -> tuple[str, ...]:
    fields = [
        field.key for field in _TODO_METADATA_FIELD_SCHEMA if field.block_field
    ]
    repository_index = fields.index("task_repository")
    continuation_index = fields.index("continuation_policy")
    fields[repository_index], fields[continuation_index] = (
        fields[continuation_index],
        fields[repository_index],
    )
    return tuple(fields)


TODO_METADATA_FIELDS = _todo_metadata_block_fields()


def parse_todo_metadata_line(line: str) -> dict[str, object] | None:
    tokens = parse_todo_metadata_tokens(line)
    if tokens is None:
        return None
    metadata: dict[str, object] = {}
    for key, value in tokens:
        field = _TODO_METADATA_FIELD_BY_TOKEN.get(key)
        if field is None:
            continue
        normalized = field.read_normalizer(value)
        output_key = field.key
        if (
            not _metadata_value_is_present(normalized)
            and field.read_fallback_key
            and field.read_fallback_normalizer
        ):
            normalized = field.read_fallback_normalizer(value)
            output_key = field.read_fallback_key
        if _metadata_value_is_present(normalized):
            metadata[output_key] = normalized
    return metadata or None


def _normalize_todo_metadata_for_write(values: Mapping[str, object]) -> dict[str, object]:
    normalized: dict[str, object] = {}
    for field in _TODO_METADATA_FIELD_SCHEMA:
        value = field.normalize_for_write(values.get(field.key))
        if _metadata_value_is_present(value):
            normalized[field.key] = value
        if field.key == "removed_continuation_policy" and {
            "continuation_policy",
            "removed_continuation_policy",
        }.issubset(normalized):
            raise ValueError(
                "continuation_policy and removed_continuation_policy are mutually exclusive"
            )
        if field.key == "excluded_agents":
            claimed_by = normalized.get("claimed_by")
            excluded = normalized.get("excluded_agents")
            if (
                isinstance(claimed_by, str)
                and claimed_by
                and isinstance(excluded, list)
                and claimed_by in excluded
            ):
                raise ValueError(
                    f"claimed_by={claimed_by!r} cannot also appear in excluded_agents"
                )
    return normalized


def normalize_todo_metadata_for_write(values: Mapping[str, object]) -> dict[str, object]:
    """Return canonical typed Todo metadata without Markdown encoding."""

    return _normalize_todo_metadata_for_write(values)


def _format_todo_metadata_values(values: Mapping[str, object]) -> str | None:
    normalized = _normalize_todo_metadata_for_write(values)
    fields = []
    for field in _TODO_METADATA_FIELD_SCHEMA:
        if field.key in normalized:
            value = encode_metadata_value(
                field.encoder(normalized[field.key]),
                preserve_whitespace=field.preserve_whitespace,
            )
            fields.append(f"{field.key}={value}")
    if not fields:
        return None
    return f"  <!-- loopx:todo {' '.join(fields)} -->"


def format_todo_metadata_line(
    *,
    todo_id: str | None = None,
    status: str | None = None,
    role: str | None = None,
    task_class: str | None = None,
    action_kind: str | None = None,
    task_domain: str | None = None,
    capability_binding_ref: str | None = None,
    task_repository: str | None = None,
    continuation_policy: str | None = None,
    removed_continuation_policy: str | None = None,
    required_write_scopes: object = None,
    required_capabilities: object = None,
    target_capabilities: object = None,
    explore_result_node_refs: object = None,
    decision_scope: object = None,
    required_decision_scopes: object = None,
    decision_outcome: str | None = None,
    decision_scope_outcomes: object = None,
    claimed_by: str | None = None,
    last_actor_agent_id: str | None = None,
    bound_agent: str | None = None,
    goal_bound: bool | None = None,
    blocks_agent: str | None = None,
    excluded_agents: object = None,
    global_gate: bool | None = None,
    unblocks_todo_id: str | None = None,
    successor_todo_ids: object = None,
    completion_continuation: str | None = None,
    completion_recovery: str | None = None,
    completion_receipt_id: str | None = None,
    replan_obligation_id: str | None = None,
    resume_when: str | None = None,
    resume_monitor_generation: int | str | None = None,
    no_followup: bool | None = None,
    target_key: str | None = None,
    monitor_effect_id: str | None = None,
    cadence: str | None = None,
    next_due_at: str | None = None,
    expires_at: str | None = None,
    last_checked_at: str | None = None,
    result_hash: str | None = None,
    consecutive_no_change: str | None = None,
    material_change: str | None = None,
    material_change_generation: int | str | None = None,
    material_change_scope: str | None = None,
    material_change_scope_generations: str | None = None,
    max_no_change_before_replan: str | None = None,
    watch_only: str | None = None,
    note: str | None = None,
    evidence: str | None = None,
    completion_turn_key: str | None = None,
    validation_command: str | None = None,
    validation_command_argv: str | None = None,
    validation_label: str | None = None,
    validation_timeout_seconds: str | None = None,
    reason: str | None = None,
    created_at: str | None = None,
    completed_at: str | None = None,
    updated_at: str | None = None,
    superseded_by: str | None = None,
) -> str | None:
    values = locals()
    return _format_todo_metadata_values(values)


_BLOCK_READ_NORMALIZERS: dict[str, MetadataValueNormalizer] = {
    "required_write_scopes": normalize_required_write_scopes,
    "task_domain": normalize_todo_task_domain,
    "task_repository": normalize_todo_task_repository,
    "required_capabilities": normalize_required_capabilities,
    "target_capabilities": normalize_target_capabilities,
    "excluded_agents": normalize_todo_excluded_agents,
    "explore_result_node_refs": normalize_explore_result_node_refs,
    "continuation_policy": normalize_todo_continuation_policy,
    "decision_scope": normalize_todo_decision_scope,
    "required_decision_scopes": normalize_todo_required_decision_scopes,
    "decision_outcome": normalize_todo_decision_outcome,
    "decision_scope_outcomes": normalize_todo_decision_scope_outcomes,
    "no_followup": normalize_todo_no_followup,
    "completion_continuation": normalize_todo_completion_continuation,
    "completion_recovery": normalize_todo_completion_recovery,
    "global_gate": normalize_todo_global_gate,
    "goal_bound": normalize_todo_global_gate,
}

_BLOCK_TRUTHY_OR_POP_NORMALIZERS: dict[str, MetadataValueNormalizer] = {
    "required_write_scopes": normalize_required_write_scopes,
    "task_repository": normalize_todo_task_repository,
    "required_capabilities": normalize_required_capabilities,
    "target_capabilities": normalize_target_capabilities,
    "excluded_agents": normalize_todo_excluded_agents,
    "explore_result_node_refs": normalize_explore_result_node_refs,
    "required_decision_scopes": require_todo_required_decision_scopes,
    "decision_scope_outcomes": normalize_todo_decision_scope_outcomes,
    "successor_todo_ids": normalize_todo_id_list,
}

_BLOCK_OPTIONAL_BOOL_NORMALIZERS: dict[str, Callable[[object], bool | None]] = {
    "no_followup": normalize_todo_no_followup,
    "global_gate": normalize_todo_global_gate,
    "goal_bound": normalize_todo_global_gate,
}

_BLOCK_STRICT_SETTERS: dict[str, MetadataValueNormalizer] = {
    "task_domain": _TODO_METADATA_FIELD_BY_TOKEN["task_domain"].normalize_for_write,
    "decision_scope": require_todo_decision_scope,
    "decision_outcome": require_todo_decision_outcome,
}


def todo_block_metadata(block: Mapping[str, object]) -> dict[str, object]:
    metadata: dict[str, object] = {}
    for key in TODO_METADATA_FIELDS:
        value = block.get(key)
        if value is None:
            continue
        normalizer = _BLOCK_READ_NORMALIZERS.get(key)
        if normalizer is not None:
            normalized = normalizer(value)
        elif _TODO_METADATA_FIELD_BY_TOKEN[key].preserve_whitespace:
            normalized = value
        else:
            normalized = str(value).strip()
        if _metadata_value_is_present(normalized):
            metadata[key] = normalized
    return metadata


def _apply_todo_block_update(
    metadata: dict[str, object],
    key: str,
    value: object,
) -> None:
    if value is None:
        metadata.pop(key, None)
    elif (truthy_norm := _BLOCK_TRUTHY_OR_POP_NORMALIZERS.get(key)) is not None:
        normalized = truthy_norm(value)
        if normalized:
            metadata[key] = normalized
        else:
            metadata.pop(key, None)
    elif (strict_setter := _BLOCK_STRICT_SETTERS.get(key)) is not None:
        metadata[key] = strict_setter(value)
    elif key == "continuation_policy":
        normalized_policy = normalize_todo_continuation_policy(value)
        if normalized_policy:
            metadata[key] = normalized_policy
        elif value:
            raise ValueError(
                "todo continuation_policy must be one of: "
                + ", ".join(sorted(TODO_CONTINUATION_POLICY_VALUES))
            )
        else:
            metadata.pop(key, None)
    elif (bool_norm := _BLOCK_OPTIONAL_BOOL_NORMALIZERS.get(key)) is not None:
        normalized_bool = bool_norm(value)
        if normalized_bool is not None:
            metadata[key] = normalized_bool
        else:
            metadata.pop(key, None)
    elif key in {"completion_continuation", "completion_recovery"}:
        normalized_completion = require_todo_completion_metadata(key, value)
        if normalized_completion:
            metadata[key] = normalized_completion
        else:
            metadata.pop(key, None)
    elif _TODO_METADATA_FIELD_BY_TOKEN[key].preserve_whitespace:
        metadata[key] = value
    elif str(value).strip():
        metadata[key] = str(value).strip()


def metadata_line_for_todo_block(
    block: Mapping[str, object],
    updates: Mapping[str, object],
) -> str | None:
    metadata = todo_block_metadata(block)
    for key, value in updates.items():
        if key in TODO_METADATA_FIELDS:
            _apply_todo_block_update(metadata, key, value)
    if "todo_id" not in metadata and block.get("todo_id"):
        metadata["todo_id"] = str(block["todo_id"])
    if "status" not in metadata:
        metadata["status"] = TODO_STATUS_DONE if block.get("done") else TODO_STATUS_OPEN
    return _format_todo_metadata_values(metadata)


# ---------------------------------------------------------------------------
# Todo authoring scope transport (TypeScript-owned planning & diagnostics)
# ---------------------------------------------------------------------------

def todo_authoring_facts(source: Mapping[str, object]) -> dict[str, object]:
    facts: dict[str, object] = {
        key: source.get(key)
        for key in ("status", "task_class", "resume_when", "excluded_agents")
    }
    facts.update(
        {
            "blocks_agent": normalize_todo_blocks_agent(source.get("blocks_agent")),
            "bound_agent": normalize_todo_bound_agent(source.get("bound_agent")),
            "global_gate": normalize_todo_global_gate(source.get("global_gate")),
            "goal_bound": normalize_todo_goal_bound(source.get("goal_bound")),
        }
    )
    return facts


def plan_todo_authoring_scope(
    *,
    command: str,
    role: str,
    intent: Mapping[str, object],
    registered_agents: list[str],
    goal_id: str,
    todo: Mapping[str, object] | None = None,
) -> dict[str, object]:
    facts = todo_authoring_facts(todo or {})
    try:
        result = effect_runtime_result(
            "todo.authoring_scope.plan",
            {
                "schema_version": "todo_authoring_scope_request_v0",
                "command": command,
                "role": role,
                "todo": facts,
                "intent": dict(intent),
                "registered_agents": registered_agents,
                "goal_id": goal_id,
            },
        )
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from None
    if (
        not isinstance(result, dict)
        or result.get("schema_version") != "todo_authoring_scope_result_v0"
    ):
        raise RuntimeError("TypeScript Todo authoring scope result shape mismatch")
    return cast(dict[str, object], result)


def plan_todo_creation_scope(
    *,
    role: str,
    intent: Mapping[str, object],
    registered_agents: list[str],
    goal_id: str,
    unblocks_todo_id: str | None,
    unblocks_todo_id_declared: bool,
    monitor_metadata: Mapping[str, object] | None,
) -> dict[str, object]:
    """Transport one fresh draft; the existing typed owners compose admission."""
    try:
        result = effect_runtime_result(
            "todo.creation_scope.plan",
            {
                "schema_version": "todo_creation_scope_request_v0",
                "role": role,
                "intent": dict(intent),
                "registered_agents": registered_agents,
                "goal_id": goal_id,
                "unblocks_todo_id": unblocks_todo_id,
                "unblocks_todo_id_declared": unblocks_todo_id_declared,
                "monitor_metadata": dict(monitor_metadata) if monitor_metadata is not None else None,
            },
        )
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from None
    if (
        not isinstance(result, dict)
        or result.get("schema_version") != "todo_creation_scope_result_v0"
        or not isinstance(result.get("monitor_metadata"), dict)
    ):
        raise RuntimeError("TypeScript Todo creation scope result shape mismatch")
    return cast(dict[str, object], result)


def require_user_todo_task_class(
    *,
    role: str,
    task_class: str | None,
    blocks_agent: str | None = None,
    global_gate: bool | None = None,
) -> None:
    # Early syntactic check used by create and the Markdown import codec.
    plan_todo_authoring_scope(
        command="class",
        role=role,
        intent={
            "task_class": task_class,
            "blocks_agent": blocks_agent,
            "global_gate": global_gate,
        },
        registered_agents=[],
        goal_id="",
    )


# Status asks the canonical reader for these same facts. Keep the wire
# projection and the standalone diagnostics adapter on one field inventory.
TODO_CONTRACT_DIAGNOSTIC_FIELDS = (
    "todo_id",
    "role",
    "status",
    "task_class",
    "blocks_agent",
    "global_gate",
    "bound_agent",
    "goal_bound",
    "claimed_by",
    "excluded_agents",
    "removed_continuation_policy",
    "archive_state",
)


def todo_contract_diagnostics(
    *,
    todos: list[dict[str, object]],
    registered_agents: list[str],
    terminal_statuses: set[str] | frozenset[str],
) -> dict[str, object]:
    """Read-only canonical Todo diagnostics; the shared TS owner keeps the rule."""
    # Transport only bounded semantic facts, never narrative text.
    rows = [
        {field: todo.get(field) for field in TODO_CONTRACT_DIAGNOSTIC_FIELDS}
        for todo in todos
    ]
    diagnostics: list[dict[str, object]] = []
    checked = 0
    for offset in range(0, len(rows), 512):
        result = effect_runtime_result(
            "todo.contract_diagnostics.evaluate",
            {
                "schema_version": "todo_contract_diagnostics_request_v0",
                "todos": rows[offset : offset + 512],
                "registered_agents": registered_agents,
                "terminal_statuses": sorted(terminal_statuses),
            },
        )
        if (
            not isinstance(result, dict)
            or result.get("schema_version") != "todo_contract_diagnostics_result_v0"
            or not isinstance(result.get("diagnostics"), list)
            or not isinstance(result.get("checked"), int)
        ):
            raise RuntimeError("TypeScript Todo contract diagnostics result shape mismatch")
        checked += result["checked"]
        diagnostics.extend(result["diagnostics"])
    return {"checked": checked, "diagnostics": diagnostics}
