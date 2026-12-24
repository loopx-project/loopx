from __future__ import annotations

from enum import Enum
from types import MappingProxyType

from loopx.control_plane.runtime.reward_rendering import _wire_json as reward_wire_json
from loopx.control_plane.status.diagnose_projection import _wire_json as diagnose_wire_json


class _StrStatus(str, Enum):
    ACTIVE = "active"


class _IntCode(int, Enum):
    OK = 200


class _PlainEnum(Enum):
    MARKER = "marker"


class _CustomObj:
    def __str__(self) -> str:
        return "custom-value"


def test_wire_json_exact_type_fast_path_preserves_enum_proxy_set_and_float_parity() -> None:
    sample = {
        "plain": ["text", 42, True, False, None, 1.5],
        "non_finite": [float("nan"), float("inf"), float("-inf")],
        "enums": [_StrStatus.ACTIVE, _IntCode.OK, _PlainEnum.MARKER],
        "proxy": MappingProxyType({"nested": (1, _StrStatus.ACTIVE), 7: _CustomObj()}),
        "sets": {3, "a", 1},
        "frozenset": frozenset({"z", "b"}),
        99: "int-key",
    }
    expected = {
        "plain": ["text", 42, True, False, None, 1.5],
        "non_finite": ["nan", "inf", "-inf"],
        "enums": ["active", 200, "marker"],
        "proxy": {"nested": [1, "active"], "7": "custom-value"},
        "sets": [1, 3, "a"],
        "frozenset": ["b", "z"],
        "99": "int-key",
    }
    assert diagnose_wire_json(sample) == expected
    assert reward_wire_json(sample) == expected
