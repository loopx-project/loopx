from __future__ import annotations

import enum
import math
from pathlib import Path
from typing import Any, cast

from loopx.control_plane.todos.handoff_note import todo_read_source


def _reference_todo_read_source(item: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    facts: list[Any] = []

    def encode(value: Any, path: list[Any]) -> Any:
        result: Any
        if isinstance(value, dict):
            result = {str(key): encode(val, [*path, str(key)]) for key, val in value.items()}
        elif isinstance(value, (list, tuple, set)):
            result = [encode(val, [*path, index]) for index, val in enumerate(value)]
        elif value is None or isinstance(value, (str, bool, int, float)):
            result = str(value) if isinstance(value, float) and not math.isfinite(value) else value
        else:
            result = str(value or "")
        if isinstance(value, (tuple, set, float)) or not isinstance(
            value, (dict, list, str, bool, int, type(None))
        ):
            scalar_integer: str | None = None
            try:
                scalar_integer = str(int(cast(Any, value)))
            except (TypeError, ValueError, OverflowError):
                pass
            facts.append([path, str(value or ""), repr(value), scalar_integer])
        return result

    record = encode(item, [])
    return {"record": record, **({"python_values": facts} if facts else {}), **overrides}


class _SampleIntEnum(enum.IntEnum):
    ALPHA = 7


class _SampleStrSubclass(str):
    pass


def test_todo_read_source_fast_encode_matches_reference_for_plain_and_python_types() -> None:
    plain = {
        "todo_id": "todo_123",
        "status": "open",
        "done": False,
        "count": 42,
        "none_val": None,
        "nested": {"tags": ["a", "b", 3, True, None], "meta": {"owner": "agent-a"}},
    }
    got_plain = todo_read_source(plain, extra="kept")
    assert got_plain == _reference_todo_read_source(plain, extra="kept")
    assert "python_values" not in got_plain
    # Ensure returned record does not alias caller containers.
    got_plain["record"]["nested"]["tags"].append("mutated")
    assert plain["nested"]["tags"] == ["a", "b", 3, True, None]

    exotic: dict[Any, Any] = {
        "float_val": 3.5,
        "nan_val": float("nan"),
        "inf_val": float("inf"),
        "tuple_val": (1, 2.5, ("nested",)),
        "set_val": {"only"},
        "path_val": Path("/tmp/synthetic-path"),
        99: "non-str-key",
        "enum_val": _SampleIntEnum.ALPHA,
        "str_sub": _SampleStrSubclass("custom"),
    }
    assert todo_read_source(exotic) == _reference_todo_read_source(exotic)
