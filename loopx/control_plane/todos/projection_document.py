"""Parse replaceable Todo regions once, preserving every byte of surrounding prose.

Owns Todo projection document parsing/replacement, bounded active-view selection
and compaction, SQLite archive/omission pointer comments, and projection marker
inspection.
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from .contract import normalize_todo_id, normalize_todo_status
from .machine_region import TodoRegion, find_todo_regions, visible_markdown_lines
from .todo_summary import normalize_todo_text, todo_priority_parts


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


def format_sqlite_archive_pointer_comment(
    *,
    archived_count: int,
    active_done_omitted: int = 0,
    active_fields_omitted: int = 0,
    omitted_fields: Sequence[str] = (),
    omitted_todo_ids: Sequence[str] = (),
    goal_id: str | None = None,
) -> str:
    resolved_goal = (
        goal_id.strip()
        if isinstance(goal_id, str) and goal_id.strip()
        else "<goal-id>"
    )
    extra_parts: list[str] = []
    if active_fields_omitted > 0:
        extra_parts.append(f"active_fields_omitted={active_fields_omitted}")
    if omitted_todo_ids:
        extra_parts.append(f"omitted_todo_ids={','.join(omitted_todo_ids)}")
    if omitted_fields:
        extra_parts.append(f"omitted_fields={','.join(omitted_fields)}")
    if goal_id and isinstance(goal_id, str) and goal_id.strip():
        extra_parts.append(f"goal_id={resolved_goal}")
    if omitted_todo_ids:
        extra_parts.append(
            f'todo_query="loopx todo list --goal-id {resolved_goal} '
            f'--todo-id {omitted_todo_ids[0]}"'
        )
    extra_suffix = (" " + " ".join(extra_parts)) if extra_parts else ""
    return (
        f"{_SQLITE_ARCHIVE_POINTER_PREFIX}archived_count={archived_count} "
        f"active_done_omitted={active_done_omitted}"
        f"{extra_suffix} "
        f'query="loopx todo list --goal-id {resolved_goal} --include-archived" -->'
    )


def is_sqlite_archive_summary_pointer(line: str, *, goal_id: str) -> bool:
    """Recognize complete generated summaries from the current and older writers."""
    text = line.rstrip("\r\n")
    if not text.startswith(_SQLITE_ARCHIVE_POINTER_PREFIX) or not text.endswith(" -->"):
        return False
    if text in (
        SQLITE_ARCHIVE_POINTER_COMMENT,
        SQLITE_ARCHIVE_POINTER_COMMENT.replace(" --goal-id <goal-id>", ""),
    ):
        return True

    try:
        fields = dict(token.split("=", 1) for token in shlex.split(
            text[len(_SQLITE_ARCHIVE_POINTER_PREFIX):-4]
        ))
        archived_count = int(fields["archived_count"])
        active_done_omitted = int(fields["active_done_omitted"])
        active_fields_omitted = int(fields.get("active_fields_omitted", "0"))
    except (KeyError, ValueError):
        return False

    pointer_goal = fields.get("goal_id")
    if pointer_goal is not None and pointer_goal != goal_id:
        return False
    todo_ids = tuple(fields["omitted_todo_ids"].split(",")) if "omitted_todo_ids" in fields else ()
    omitted_fields = tuple(fields["omitted_fields"].split(",")) if "omitted_fields" in fields else ()
    if (
        archived_count < 0
        or active_done_omitted < 0
        or active_fields_omitted != len(todo_ids)
        or bool(omitted_fields) != bool(todo_ids)
        or any(normalize_todo_id(todo_id) != todo_id for todo_id in todo_ids)
        or tuple(field for field in _SQLITE_ARCHIVE_OMITTABLE_FIELDS if field in omitted_fields) != omitted_fields
    ):
        return False
    generated = format_sqlite_archive_pointer_comment(
        archived_count=archived_count,
        active_done_omitted=active_done_omitted,
        active_fields_omitted=active_fields_omitted,
        omitted_fields=omitted_fields,
        omitted_todo_ids=todo_ids,
        goal_id=pointer_goal,
    )
    # The pre-goal-scoped writer used only the two archive counts.
    return text == generated or (
        pointer_goal is None and not todo_ids
        and text == generated.replace(" --goal-id <goal-id>", "")
    )


def format_sqlite_active_omission_pointer_comment(
    *,
    goal_id: str | None,
    role: str,
    todo_id: str,
    omitted_fields: Sequence[str],
) -> str:
    resolved_goal = (
        goal_id.strip()
        if isinstance(goal_id, str) and goal_id.strip()
        else "<goal-id>"
    )
    fields_token = ",".join(omitted_fields)
    return (
        f"<!-- loopx:todo-archive-pointer authority=sqlite_v0 "
        f"scope=active_todo goal_id={resolved_goal} role={role} "
        f"todo_id={todo_id} omitted_fields={fields_token} "
        f'query="loopx todo list --goal-id {resolved_goal} --todo-id {todo_id}" -->'
    )


def _active_referenced_todo_ids(
    active_records: Sequence[Mapping[str, object]],
) -> set[str]:
    referenced: set[str] = set()
    for record in active_records:
        raw_resume = record.get("resume_when")
        if not isinstance(raw_resume, str):
            continue
        for clause in re.split(r"[,;]", raw_resume):
            token = clause.strip()
            if token.startswith("todo_done:"):
                target_id = token.partition(":")[2].strip()
                if target_id:
                    referenced.add(target_id)
    return referenced


def _select_bounded_active_role_records(
    records: Sequence[dict[str, object]],
    *,
    referenced_ids: set[str],
    max_done_items: int = BOUNDED_ACTIVE_VIEW_MAX_DONE_ITEMS,
) -> tuple[list[dict[str, object]], int]:
    done_records = [
        record
        for record in records
        if normalize_todo_status(record.get("status")) == "done"
        or record.get("done") is True
    ]
    if len(done_records) <= max_done_items:
        return list(records), 0
    tail_done_ids = {
        str(record.get("todo_id") or "")
        for record in (done_records[-max_done_items:] if max_done_items > 0 else [])
    }
    retained_done_ids = tail_done_ids | referenced_ids
    selected: list[dict[str, object]] = []
    omitted_done = 0
    for record in records:
        is_done = (
            normalize_todo_status(record.get("status")) == "done"
            or record.get("done") is True
        )
        todo_id = str(record.get("todo_id") or "")
        if not is_done or todo_id in retained_done_ids:
            selected.append(record)
        else:
            omitted_done += 1
    return selected, omitted_done


def _compact_record_for_bounded_active_view_with_omissions(
    record: Mapping[str, object],
) -> tuple[dict[str, object], tuple[str, ...]]:
    is_done_or_archived = (
        normalize_todo_status(record.get("status")) == "done"
        or record.get("done") is True
        or record.get("archive_state") == "archive"
    )
    compacted: dict[str, object] = {}
    omitted_fields: list[str] = []
    for key, value in record.items():
        if key in BOUNDED_ACTIVE_VIEW_OMITTED_PROSE_FIELDS:
            if (
                not is_done_or_archived
                and key == "note"
                and isinstance(value, str)
                and len(value) <= BOUNDED_ACTIVE_VIEW_MAX_ACTIVE_NOTE_CHARS
            ):
                compacted[key] = value
            elif value not in (None, "", []):
                omitted_fields.append(key)
            continue
        compacted[key] = value
    scopes = compacted.get("required_write_scopes")
    if (
        isinstance(scopes, list)
        and sum(len(str(item)) for item in scopes) > BOUNDED_ACTIVE_VIEW_MAX_SCOPE_CHARS
    ):
        compacted.pop("required_write_scopes", None)
        omitted_fields.append("required_write_scopes")
    raw_text = " ".join(str(compacted.get("text") or "").strip().split())
    if len(raw_text) > BOUNDED_ACTIVE_VIEW_TEXT_LIMIT:
        truncated_text = (
            raw_text[: BOUNDED_ACTIVE_VIEW_TEXT_LIMIT - 3].rstrip() + "..."
        )
        compacted["text"] = truncated_text
        omitted_fields.append("text")
        priority, title = todo_priority_parts(truncated_text)
        if priority:
            compacted["priority"] = priority
            compacted["title"] = normalize_todo_text(title, limit=None)
        else:
            compacted.pop("priority", None)
            compacted.pop("title", None)
    ordered_omitted = tuple(
        field
        for field in (
            "text",
            "note",
            "evidence",
            "reason",
            "completion_result",
            "required_write_scopes",
        )
        if field in omitted_fields
    )
    return compacted, ordered_omitted


def _compact_record_for_bounded_active_view(
    record: Mapping[str, object],
) -> dict[str, object]:
    compacted, _ = _compact_record_for_bounded_active_view_with_omissions(record)
    return compacted


def _extract_frontmatter_goal_id(markdown: str) -> str | None:
    lines = markdown.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:40]:
        stripped = line.strip()
        if stripped in {"---", "..."}:
            break
        for prefix in ("goal_id:", "adapter_id:"):
            if stripped.startswith(prefix):
                candidate = stripped.partition(":")[2].strip().strip("\"'")
                if candidate and re.fullmatch(r"[A-Za-z0-9_.:-]+", candidate):
                    return candidate
    return None


def recovered_todo_projection_skeleton(goal_id: str) -> str:
    """The display recovery codec; it does not restore missing Goal intent."""
    return (
        f"---\ngoal_id: {json.dumps(goal_id, ensure_ascii=False)}\n---\n\n"
        "# Recovered Todo projection\n\n"
        "> Regenerated from canonical Todo authority. Non-Todo sections "
        "are not in this provider snapshot and were not recovered. "
        "This is a Todo projection, not a complete Goal-state restore.\n\n"
        "## Agent Todo\n"
    )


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
    markers = []
    omitted_active_records: list[dict[str, object]] = []
    for region in document.regions:
        for line in document.lines[region.start:region.body_end]:
            stripped = line.rstrip("\r\n")
            match = _MARKER_PATTERN.fullmatch(stripped)
            if match is not None and match["role"] == region.role:
                markers.append(match.groupdict())
            omission = _ACTIVE_OMISSION_POINTER_PATTERN.fullmatch(stripped)
            if omission is not None and omission["role"] == region.role:
                omitted_active_records.append(
                    {
                        "todo_id": omission["todo_id"],
                        "role": omission["role"],
                        "goal_id": omission["goal_id"],
                        "omitted_fields": [
                            item
                            for item in omission["omitted_fields"].split(",")
                            if item
                        ],
                        "query": omission["query"],
                    }
                )
    return {
        "schema_version": TODO_SECTION_PROJECTION_SCHEMA_VERSION,
        "section_count": len(markers),
        "sections": markers,
        "active_fields_omitted": len(omitted_active_records),
        "omitted_active_records": omitted_active_records,
    }
