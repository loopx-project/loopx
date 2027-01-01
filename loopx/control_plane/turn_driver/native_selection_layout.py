"""Reversible wire encoding for an ordered native captured selection."""
from __future__ import annotations

import json
from typing import Any

PREFIX_SELECTION_SCHEMA = "context_capture_selection_v2"
# Keep this ahead of the read. Changing the instruction inside a saved
# selection would invalidate the digest of an existing recovery reference.
SELECTION_DECODING_GUIDANCE = (
    "Keep each document until decoded. Map selections by schema_version. "
    "v1 uses {pointer,value}. v2 uses [i,suffix,value,metadata?] with pointer=pointer_prefixes[i]+suffix. Keep row metadata."
)


def _packed_selection_start(content: str, decoder: json.JSONDecoder) -> tuple[list[str], int] | None:
    instruction = '{"instruction":'
    table = ',"pointer_prefixes":'
    selections = f',"schema_version":"{PREFIX_SELECTION_SCHEMA}","selections":['
    if not content.startswith(instruction):
        return None
    try:
        _, offset = decoder.raw_decode(content, len(instruction))
        if not content.startswith(table, offset):
            return None
        prefixes, offset = decoder.raw_decode(content, offset + len(table))
    except json.JSONDecodeError:
        return None
    if (not isinstance(prefixes, list) or not all(isinstance(prefix, str) for prefix in prefixes)
            or not content.startswith(selections, offset)):
        return None
    return prefixes, offset + len(selections)


def selection_prefix_has_pointers(content: str, required: set[str]) -> bool:
    """Require complete top-level rows in either layout, even on a clipped page."""
    flat_header = '{"schema_version":"context_capture_selection_v1","selections":['
    decoder = json.JSONDecoder()
    prefixes: list[str] | None = None
    if content.startswith(flat_header):
        offset = len(flat_header)
    else:
        packed = _packed_selection_start(content, decoder)
        if packed is None:
            return False
        prefixes, offset = packed

    missing = set(required)
    while offset < len(content):
        try:
            row, offset = decoder.raw_decode(content, offset)
        except json.JSONDecodeError:
            return False
        if prefixes is None:
            if not isinstance(row, dict) or not isinstance(row.get("pointer"), str) or "value" not in row:
                return False
            pointer = row["pointer"]
        else:
            if not isinstance(row, list) or len(row) not in (3, 4):
                return False
            alias, suffix = row[:2]
            if type(alias) is not int or not 0 <= alias < len(prefixes) or not isinstance(suffix, str):
                return False
            pointer = prefixes[alias] + suffix
        missing.discard(pointer)
        if not missing:
            return True
        if content[offset:offset + 1] != ",":
            return False
        offset += 1
    return False


def native_opening_prefix_threshold(plan: dict[str, Any] | None, output_bytes: int | None) -> int | None:
    """Compare layouts on budgeted openings, even when raw JSON fits.

    The outer page escapes the selection and adds the capture address. Its
    output limit is not a lower bound on the bytes that can spill. The writer
    still pins the flat layout if prefix encoding would not save space.
    """
    return 0 if output_bytes is not None and plan and plan.get("initial") is True else None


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
