from __future__ import annotations

import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Callable, Optional

# Refs #5136: the text-shape definitions live in one owner now
# (loopx/public_safe_text.py). This module consumes them for recursive payload
# validation and public-output policy instead of restating a competing set. The
# redundant-alias form makes each an explicit re-export (house style under
# --no-implicit-reexport), so the existing importers of these names from this
# module are unchanged.
from ...public_safe_text import (
    IDENTITY_TOKEN_PATTERN as LOOPX_COMMAND_RECORD_GOAL_ID_PATTERN,
    find_public_safe_local_path as find_public_safe_local_path,
    has_secret_like_surface as has_secret_like_surface,
    mask_http_url_paths as mask_http_url_paths,
)

if TYPE_CHECKING:
    from ...public_safe_text import (
        LOCAL_PATH_SURFACE_PATTERN as LOCAL_PATH_SURFACE_PATTERN,
        PUBLIC_SAFE_LOCAL_PATH_PATTERNS as PUBLIC_SAFE_LOCAL_PATH_PATTERNS,
        REMOTE_LOCATION_SURFACE_PATTERN as REMOTE_LOCATION_SURFACE_PATTERN,
        SECRET_LIKE_SURFACE_PATTERN as SECRET_LIKE_SURFACE_PATTERN,
    )

_LAZY_PUBLIC_SAFE_TEXT_EXPORTS = frozenset(
    {
        "LOCAL_PATH_SURFACE_PATTERN",
        "PUBLIC_SAFE_LOCAL_PATH_PATTERNS",
        "REMOTE_LOCATION_SURFACE_PATTERN",
        "SECRET_LIKE_SURFACE_PATTERN",
    }
)
_DEFAULT_PATTERN = object()


def _lazy_pattern(name: str) -> Any:
    module_globals = globals()
    if name in module_globals:
        return module_globals[name]
    from ... import public_safe_text

    value = getattr(public_safe_text, name)
    module_globals[name] = value
    return value


def _is_default_owner_pattern(value: Any, name: str) -> bool:
    if value is _DEFAULT_PATTERN:
        return True
    from ... import public_safe_text

    # __dict__ avoids invoking the owner's lazy __getattr__ just to compare
    # identity; a caller can only hold the default object after it was built.
    return value is public_safe_text.__dict__.get(name)


def __getattr__(name: str) -> Any:
    if name in _LAZY_PUBLIC_SAFE_TEXT_EXPORTS:
        return _lazy_pattern(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_PUBLIC_SAFE_TEXT_EXPORTS))

NormalizeText = Callable[..., str]
CompactText = Callable[..., Optional[str]]
DEFAULT_PUBLIC_SAFE_LIST_LIMIT = 4
_CREDENTIAL_FIELD_FAMILIES = frozenset(
    {
        "accesskey",
        "accesstoken",
        "apikey",
        "authtoken",
        "authorization",
        "clientsecret",
        "cookie",
        "credential",
        "credentials",
        "password",
        "privatekey",
        "refreshtoken",
        "secret",
        "sessiontoken",
        "token",
    }
)
_UNBOUNDED_PAYLOAD_FIELD_FAMILIES = frozenset({"requestbody", "responsebody"})
LOOPX_COMMAND_RECORD_ALLOWED_SUBCOMMANDS = {
    "start-goal",
    "quota should-run",
    "todo add",
    "todo claim",
    "todo update",
    "todo complete",
    "refresh-state",
    "quota spend-slot",
    "status",
    "diagnose",
}
LOOPX_COMMAND_RECORD_TODO_ID_PATTERN = re.compile(r"^todo_[A-Za-z0-9_-]{6,80}$")


def compact_text(text: str, *, limit: int) -> str:
    compact = " ".join(str(text or "").strip().split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1].rstrip() + "…"


def normalize_public_safe_field_name(value: object) -> str:
    """Normalize one structured-output key before exact risk classification."""

    text = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(value or "").strip())
    return re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_").casefold()


def _is_credential_field(normalized_key: str) -> bool:
    flattened_key = normalized_key.replace("_", "")
    return flattened_key in _CREDENTIAL_FIELD_FAMILIES or normalized_key.endswith(
        ("_token", "_secret", "_password", "_credential", "_credentials")
    )


def validate_public_safe_value(
    value: object,
    *,
    path: str = "public_payload",
) -> None:
    """Fail closed for private material in a typed public-output payload.

    Mapping field names must be strings. Field classification is exact after
    case, separator, and camelCase normalization. Values are then checked
    recursively so nested maps and lists cannot bypass the same credential
    and local-path boundary. This public-export policy rejects home-relative,
    explicit path-prefixed and file-URL locators as well as absolute paths;
    ordinary remote URLs and repository-relative references remain allowed.
    """

    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(
                    f"{path} contains a non-string field name ({type(key).__name__})"
                )
            key_text = key
            if find_public_safe_local_path(
                key_text
            ) or has_secret_like_surface(key_text):
                raise ValueError(f"{path} contains an unsafe field name")
            normalized_key = normalize_public_safe_field_name(key_text)
            flattened_key = normalized_key.replace("_", "")
            item_path = f"{path}.{key}"
            if _is_credential_field(normalized_key):
                raise ValueError(f"{item_path} is a credential-bearing field")
            if flattened_key in _UNBOUNDED_PAYLOAD_FIELD_FAMILIES:
                raise ValueError(f"{item_path} is an unbounded payload field")
            if normalized_key == "raw" or normalized_key.startswith("raw_"):
                raise ValueError(f"{item_path} is an unbounded raw payload field")
            validate_public_safe_value(item, path=item_path)
        return
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            validate_public_safe_value(item, path=f"{path}[{index}]")
        return
    if not isinstance(value, str):
        return
    if find_public_safe_local_path(value):
        # Preserve the existing diagnostic for the historical absolute shapes.
        kind = (
            "an absolute local path"
            if _lazy_pattern("LOCAL_PATH_SURFACE_PATTERN").search(value)
            else "a local path"
        )
        raise ValueError(f"{path} contains {kind}")
    if has_secret_like_surface(value):
        raise ValueError(f"{path} contains a credential-like value")


def public_safe_compact_text(
    value: Any,
    *,
    limit: int = 220,
    normalize_text: NormalizeText | None = None,
    local_path_surface_pattern: Any = _DEFAULT_PATTERN,
    secret_like_surface_pattern: Any = _DEFAULT_PATTERN,
) -> str | None:
    normalize = normalize_text or compact_text
    text = normalize(str(value or ""), limit=limit)
    if not text:
        return None
    if _is_default_owner_pattern(
        local_path_surface_pattern, "LOCAL_PATH_SURFACE_PATTERN"
    ):
        if "/" in text or "\\" in text:
            local_path_text = mask_http_url_paths(text)
            if _lazy_pattern("LOCAL_PATH_SURFACE_PATTERN").search(local_path_text):
                return None
    elif local_path_surface_pattern.search(text):
        return None
    if _is_default_owner_pattern(
        secret_like_surface_pattern, "SECRET_LIKE_SURFACE_PATTERN"
    ):
        if has_secret_like_surface(text):
            return None
    elif secret_like_surface_pattern.search(text):
        return None
    return text


def public_safe_compact_list(
    value: Any,
    *,
    limit: int = DEFAULT_PUBLIC_SAFE_LIST_LIMIT,
    compact_text: CompactText | None = None,
    item_limit: int = 160,
) -> list[str]:
    values = value if isinstance(value, list) else [value] if value else []
    result: list[str] = []
    compact_item = compact_text or public_safe_compact_text
    for item in values:
        text = compact_item(item, limit=item_limit)
        if not text:
            continue
        result.append(text)
        if len(result) >= limit:
            break
    return result


def compact_numeric_map(
    value: Any, *, keys: tuple[str, ...] | None = None
) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    selected_keys = keys or tuple(str(key) for key in value.keys())
    compact: dict[str, Any] = {}
    for key in selected_keys:
        raw = value.get(key)
        if isinstance(raw, bool) or raw is None:
            continue
        if isinstance(raw, (int, float)):
            compact[key] = raw
            continue
        try:
            if isinstance(raw, str) and raw.strip():
                compact[key] = float(raw) if "." in raw else int(raw)
        except ValueError:
            continue
    return compact


def compact_loopx_command_records(
    value: Any, *, limit: int = 128
) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    records: list[dict[str, str]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        subcommand = public_safe_compact_text(item.get("subcommand"), limit=80)
        if subcommand not in LOOPX_COMMAND_RECORD_ALLOWED_SUBCOMMANDS:
            continue
        record: dict[str, str] = {"subcommand": subcommand}
        todo_id = public_safe_compact_text(item.get("todo_id"), limit=100)
        if todo_id and LOOPX_COMMAND_RECORD_TODO_ID_PATTERN.match(todo_id):
            record["todo_id"] = todo_id
        goal_id = public_safe_compact_text(item.get("goal_id"), limit=140)
        if goal_id and LOOPX_COMMAND_RECORD_GOAL_ID_PATTERN.match(goal_id):
            record["goal_id"] = goal_id
        records.append(record)
        if len(records) >= limit:
            break
    return records
