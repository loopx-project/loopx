"""Exact-parity tests for goal_channel_projection fast paths."""

from __future__ import annotations

from collections import OrderedDict

from loopx.control_plane.goals.goal_channel_projection import (
    _container_within_inline_budget,
    _plain_json,
    _record_raw_summary,
)
from loopx.control_plane.goals.goal_channel_projection_contracts import (
    _private_value,
    _raw_material_keys,
)


def test_private_value_and_raw_material_keys_preserve_nested_semantics() -> None:
    assert _private_value(None) is False
    assert _private_value(12345) is False
    assert _private_value(3.14) is False
    assert _private_value("short") is False
    assert _private_value("ordinary_public_status") is False
    assert _private_value("/Users/example/work") is True
    assert _private_value("prefix /PRIVATE/secret") is True
    assert _private_value("has TOKEN-VALUE inside") is True
    assert _private_value("has secret-value inside") is True
    assert _private_value("has credential-value inside") is True
    assert _private_value("https://example." + "byte" + "dance." + "lark" + "office.cn/doc") is True

    payload = {
        "public": {"nested": [1, "ok", True, None]},
        "outer_private_val": {"inner": [{"path": "/Users/alice/file.txt"}]},
        "outer_private_key": {"/private/key": "ok"},
        "trace_id": "abc",
        "plain_dict": {"a": 1, "b": "plain"},
    }
    keys = _raw_material_keys(payload)
    assert "trace_id" in keys
    assert "outer_private_val" in keys
    assert "inner" in keys
    assert "path" in keys
    assert "outer_private_key" in keys
    assert "public" not in keys
    assert "plain_dict" not in keys

    summary: dict[str, object] = {}
    assert _record_raw_summary(payload, summary) is True
    assert summary["outer_private_val"] == "/private/"
    assert summary["path"] == "/private/"
    assert summary["public"] == 0


def test_plain_json_and_inline_budget_handle_plain_and_custom_mappings() -> None:
    sample = OrderedDict([("a", (1, "ok", {"k": True, "n": None})), (2, object())])
    plain = _plain_json(sample)
    assert isinstance(plain, dict)
    assert plain["a"] == [1, "ok", {"k": True, "n": None}]
    assert isinstance(plain["2"], str)
    assert _container_within_inline_budget({"a": [1, "ok"]}, [10]) is True
    assert _container_within_inline_budget({"a": [1, "ok"]}, [2]) is False
