"""Parse replaceable Todo regions once, preserving every byte of surrounding prose.

Owns Todo projection document parsing/replacement; pointer comments, bounded
active-view selection/compaction, frontmatter goal_id extraction, recovery
skeletons, and projection marker inspection are delegated to the single
TypeScript owner (`todos/projection_document_policy.ts`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
import re
from typing import Any, cast

from ..effect_runtime import effect_runtime_projection_result
from .machine_region import TodoRegion, find_todo_regions, visible_markdown_lines

TODO_PROJECTION_DOCUMENT_METHOD = "todo.projection_document.evaluate"
TODO_PROJECTION_DOCUMENT_REQUEST_SCHEMA = "todo_projection_document_policy_request_v0"
TODO_PROJECTION_DOCUMENT_RESULT_SCHEMA = "todo_projection_document_policy_result_v0"

TODO_SECTION_PROJECTION_SCHEMA_VERSION = "loopx_todo_section_projection_v0"
BOUNDED_ACTIVE_VIEW_MAX_DONE_ITEMS = 5
_SQLITE_ARCHIVE_POINTER_PREFIX = "<!-- loopx:todo-archive-pointer authority=sqlite_v0 "
_SQLITE_ARCHIVE_OMITTABLE_FIELDS = (
    "text", "note", "evidence", "reason", "completion_result", "required_write_scopes",
)
SQLITE_ARCHIVE_POINTER_COMMENT = (
    _SQLITE_ARCHIVE_POINTER_PREFIX
    + 'query="loopx todo list --goal-id <goal-id> --include-archived" -->'
)
BOUNDED_ACTIVE_VIEW_TEXT_LIMIT = 160
BOUNDED_ACTIVE_VIEW_MAX_SCOPE_CHARS = 120
BOUNDED_ACTIVE_VIEW_MAX_ACTIVE_NOTE_CHARS = 512
BOUNDED_ACTIVE_VIEW_OMITTED_PROSE_FIELDS = frozenset(
    {"note", "evidence", "reason", "completion_result"}
)
_MARKER_PATTERN = re.compile(
    r"(?m)^<!-- loopx:todo-section-projection-v0 "
    r"role=(?P<role>user|agent|archive) "
    r"provider_revision=(?P<revision>[A-Za-z0-9_.:-]+) "
    r"records_sha256=(?P<digest>[a-f0-9]{64}) -->\r?$"
)
_ACTIVE_OMISSION_POINTER_PATTERN = re.compile(
    r"^<!-- loopx:todo-archive-pointer authority=sqlite_v0 "
    r"scope=active_todo goal_id=(?P<goal_id>[^ ]+) role=(?P<role>user|agent) "
    r"todo_id=(?P<todo_id>[A-Za-z0-9_.:-]+) "
    r"omitted_fields=(?P<omitted_fields>[a-z_,]+) "
    r'query="(?P<query>[^"]+)" -->$'
)


class TodoSectionProjectionError(ValueError):
    """Canonical records or Markdown violate the projection contract."""


@dataclass(frozen=True)
class TodoSectionProjectionResult:
    markdown: str
    changed: bool
    source_sha256: str
    rendered_sha256: str
    narrative_sha256: str
    provider_revision: str
    todo_count: int
    section_record_sha256: dict[str, str]
    active_fields_omitted: int = 0
    omitted_active_records: tuple[dict[str, object], ...] = ()


def _wire_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return _wire_value(value.value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _wire_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_wire_value(item) for item in value]
    return value


def _call_policy(operation: str, payload: dict[str, Any]) -> Any:
    response = effect_runtime_projection_result(
        TODO_PROJECTION_DOCUMENT_METHOD,
        {
            "schema_version": TODO_PROJECTION_DOCUMENT_REQUEST_SCHEMA,
            "operation": operation,
            **payload,
        },
    )
    if (
        not isinstance(response, Mapping)
        or response.get("schema_version") != TODO_PROJECTION_DOCUMENT_RESULT_SCHEMA
    ):
        raise RuntimeError(
            "TypeScript todo.projection_document.evaluate returned an invalid response"
        )
    return response.get("result")


def format_sqlite_archive_pointer_comment(
    *,
    archived_count: int,
    active_done_omitted: int = 0,
    active_fields_omitted: int = 0,
    omitted_fields: Sequence[str] = (),
    omitted_todo_ids: Sequence[str] = (),
    goal_id: str | None = None,
) -> str:
    return cast(
        str,
        _call_policy(
            "format_archive_pointer",
            {
                "archived_count": archived_count,
                "active_done_omitted": active_done_omitted,
                "active_fields_omitted": active_fields_omitted,
                "omitted_fields": list(omitted_fields),
                "omitted_todo_ids": list(omitted_todo_ids),
                "goal_id": goal_id,
            },
        ),
    )


def is_sqlite_archive_summary_pointer(line: str, *, goal_id: str) -> bool:
    """Recognize complete generated summaries from the current and older writers."""
    if not line.startswith(_SQLITE_ARCHIVE_POINTER_PREFIX):
        return False
    return bool(
        _call_policy(
            "is_archive_summary_pointer",
            {"line": line, "goal_id": goal_id},
        )
    )


def format_sqlite_active_omission_pointer_comment(
    *,
    goal_id: str | None,
    role: str,
    todo_id: str,
    omitted_fields: Sequence[str],
) -> str:
    return cast(
        str,
        _call_policy(
            "format_active_omission_pointer",
            {
                "goal_id": goal_id,
                "role": role,
                "todo_id": todo_id,
                "omitted_fields": list(omitted_fields),
            },
        ),
    )


def _active_referenced_todo_ids(
    active_records: Sequence[Mapping[str, object]],
) -> set[str]:
    if not active_records:
        return set()
    ids = _call_policy(
        "active_referenced_ids",
        {"active_records": [_wire_value(record) for record in active_records]},
    )
    return set(ids) if isinstance(ids, list) else set()


def _select_bounded_active_role_records(
    records: Sequence[dict[str, object]],
    *,
    referenced_ids: set[str],
    max_done_items: int = BOUNDED_ACTIVE_VIEW_MAX_DONE_ITEMS,
) -> tuple[list[dict[str, object]], int]:
    if not records:
        return [], 0
    result = _call_policy(
        "select_bounded_active",
        {
            "records": [_wire_value(record) for record in records],
            "referenced_ids": sorted(referenced_ids),
            "max_done_items": max_done_items,
        },
    )
    return cast(list[dict[str, object]], result["selected"]), int(result["omitted_done"])


def _compact_record_for_bounded_active_view_with_omissions(
    record: Mapping[str, object],
) -> tuple[dict[str, object], tuple[str, ...]]:
    result = _call_policy(
        "compact_record",
        {"record": _wire_value(record)},
    )
    return (
        cast(dict[str, object], result["compacted"]),
        tuple(cast(list[str], result["omitted_fields"])),
    )


def _compact_record_for_bounded_active_view(
    record: Mapping[str, object],
) -> dict[str, object]:
    compacted, _ = _compact_record_for_bounded_active_view_with_omissions(record)
    return compacted


def _project_bounded_active_role_records(
    records: Sequence[dict[str, object]],
    *,
    referenced_ids: set[str],
    goal_id: str | None,
    role: str,
    max_done_items: int = BOUNDED_ACTIVE_VIEW_MAX_DONE_ITEMS,
) -> tuple[list[dict[str, object]], int, list[dict[str, object]], list[str]]:
    if not records:
        return [], 0, [], []
    result = _call_policy(
        "project_bounded_active_role",
        {
            "records": [_wire_value(record) for record in records],
            "referenced_ids": sorted(referenced_ids),
            "goal_id": goal_id,
            "role": role,
            "max_done_items": max_done_items,
        },
    )
    return (
        cast(list[dict[str, object]], result["selected"]),
        int(result["omitted_done"]),
        cast(list[dict[str, object]], result["omitted_entries"]),
        cast(list[str], result["pointer_comments"]),
    )


def _extract_frontmatter_goal_id(markdown: str) -> str | None:
    if not markdown.lstrip().startswith("---"):
        return None
    result = _call_policy("extract_frontmatter_goal_id", {"markdown": markdown})
    return result if isinstance(result, str) else None


def recovered_todo_projection_skeleton(goal_id: str) -> str:
    """The display recovery codec; it does not restore missing Goal intent."""
    return cast(str, _call_policy("recovered_skeleton", {"goal_id": goal_id}))


@dataclass(frozen=True)
class TodoProjectionDocument:
    markdown: str
    lines: list[str]
    visible: frozenset[int]
    regions: tuple[TodoRegion, ...]
    spans: Mapping[str, tuple[int, int]]
    narrative: str

    @classmethod
    def parse(cls, markdown: str) -> TodoProjectionDocument:
        lines = markdown.splitlines(keepends=True)
        visible = visible_markdown_lines(lines)
        regions = tuple(find_todo_regions(lines, visible=visible))
        offsets = [0]
        for line in lines:
            offsets.append(offsets[-1] + len(line))
        spans: dict[str, tuple[int, int]] = {}
        narrative: list[str] = []
        cursor = 0
        for region in regions:
            if region.role in spans:
                raise ValueError(f"active Markdown contains multiple {region.role} Todo sections")
            start, end = offsets[region.start], offsets[region.end]
            spans[region.role] = start, end
            narrative.append(markdown[cursor:start])
            cursor = end
        narrative.append(markdown[cursor:])
        return cls(markdown, lines, visible, regions, spans, "".join(narrative))

    def replace(self, sections: Mapping[str, str]) -> str:
        if not self.spans:
            raise ValueError("active Markdown omits required Todo sections: no projection anchor")
        replacements = {role: sections[role] for role in self.spans}
        roles = list(replacements)
        prefix = sections["user"] if "user" not in replacements else ""
        if "agent" not in replacements:
            if "user" in replacements:
                replacements["user"] += sections["agent"]
            else:
                prefix += sections["agent"]
        if "archive" in sections and "archive" not in replacements:
            replacements[roles[-1]] += sections["archive"]
        replacements[roles[0]] = prefix + replacements[roles[0]]
        result = self.markdown
        for role, (start, end) in reversed(list(self.spans.items())):
            result = result[:start] + replacements[role] + result[end:]
        return result


def inspect_todo_section_projection(markdown: str) -> dict[str, object]:
    """Return compact marker diagnostics without treating Markdown as truth."""
    document = TodoProjectionDocument.parse(markdown)
    regions = [
        {"role": region.role, "lines": document.lines[region.start:region.body_end]}
        for region in document.regions
    ]
    return cast(dict[str, object], _call_policy("inspect_markers", {"regions": regions}))
