"""Reversible wire encoding for an ordered native captured selection."""
from __future__ import annotations

from typing import Any

PREFIX_SELECTION_SCHEMA = "context_capture_selection_v2"


def native_opening_prefix_threshold(plan: dict[str, Any] | None, output_bytes: int) -> int | None:
    """Use the prefix table only for a complete, unsplit initial selection."""
    if not plan or plan.get("initial") is not True or plan.get("linked_opening_detail"):
        return None
    return output_bytes


def prefix_selection_document(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Factor repeated pointer tokens while retaining row order and values."""
    members: dict[str, list[int]] = {}
    pointers = [row["pointer"] for row in rows]
    for index, pointer in enumerate(pointers):
        for offset, character in enumerate(pointer):
            if offset >= 12 and character == "/":
                members.setdefault(pointer[:offset], []).append(index)

    def estimated_savings(prefix: str) -> int:
        return len(prefix.encode("utf-8")) * (len(members[prefix]) - 1)

    prefixes = [""]
    aliases = [0] * len(rows)
    for prefix in sorted(members, key=lambda key: (estimated_savings(key), key), reverse=True):
        remaining = [index for index in members[prefix] if aliases[index] == 0]
        if len(remaining) < 2:
            continue
        for index in remaining:
            aliases[index] = len(prefixes)
        prefixes.append(prefix)

    selections = []
    for row, pointer, alias in zip(rows, pointers, aliases, strict=True):
        packed = [alias, pointer[len(prefixes[alias]):], row["value"]]
        presentation = {key: value for key, value in row.items() if key not in {"pointer", "value"}}
        if presentation:
            packed.append(presentation)
        selections.append(packed)
    return {"schema_version": PREFIX_SELECTION_SCHEMA, "pointer_prefixes": prefixes,
            "instruction": "Each selection is [prefix index, suffix, value, optional presentation]. "
                           "Join pointer_prefixes[index] with suffix to recover the absolute pointer.",
            "selections": selections}
