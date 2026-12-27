"""Strict wire decoding for Turn inputs that can authorize effects."""
from __future__ import annotations

import json
import math
from typing import Any


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def _finite(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON value")
    return value


def strict_decoder() -> json.JSONDecoder:
    return json.JSONDecoder(object_pairs_hook=_unique, parse_constant=_finite, parse_float=_finite)


def strict_object(text: str) -> dict[str, Any]:
    value = strict_decoder().decode(text)
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value
