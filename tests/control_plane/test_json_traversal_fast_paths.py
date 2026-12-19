from __future__ import annotations

from collections import OrderedDict

import pytest

from loopx.control_plane.runtime.tcp_pool import source_number_tokens


def test_source_number_tokens_fast_path_preserves_exact_semantics() -> None:
    payload = {
        "str": "hello",
        "bool_true": True,
        "none_val": None,
        "safe_int": 2**53 - 1,
        "unsafe_int": 2**53,
        "neg_unsafe_int": -(2**53),
        "frac_float": 1.5,
        "int_float": 42.0,
        "nested_list": [1, "x", 3.0, 2**53 + 7, {"inner": -0.0}],
        "nested_tuple": (10.0, 2**54),
        "ordered": OrderedDict([("k", 5.0)]),
    }
    assert source_number_tokens(payload) == [
        [["unsafe_int"], str(2**53)],
        [["neg_unsafe_int"], str(-(2**53))],
        [["int_float"], "42.0"],
        [["nested_list", 2], "3.0"],
        [["nested_list", 3], str(2**53 + 7)],
        [["nested_list", 4, "inner"], "-0.0"],
        [["nested_tuple", 0], "10.0"],
        [["nested_tuple", 1], str(2**54)],
        [["ordered", "k"], "5.0"],
    ]
    with pytest.raises(ValueError, match="finite"):
        source_number_tokens({"bad": float("nan")})
    with pytest.raises(ValueError, match="finite"):
        source_number_tokens({"bad": [float("inf")]})
