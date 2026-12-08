"""Fast defensive cloning for JSON-shaped control-plane payloads."""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from typing import TypeVar, cast

_T = TypeVar("_T")
_K = TypeVar("_K")
_V = TypeVar("_V")
_ATOM_TYPES = frozenset((str, int, float, bool, type(None), bytes))


def _clone_unchecked(value: object) -> object:
    value_type = type(value)
    if value_type is str or value_type in _ATOM_TYPES:
        return value
    if value_type is dict:
        source_dict = cast(dict[object, object], value)
        out: dict[object, object] = {}
        for k, v in source_dict.items():
            kt = type(k)
            vt = type(v)
            ck = k if (kt is str or kt in _ATOM_TYPES) else _clone_unchecked(k)
            cv = v if (vt is str or vt in _ATOM_TYPES) else _clone_unchecked(v)
            out[ck] = cv
        return out
    if value_type is list:
        source_list = cast(list[object], value)
        return [
            item if (type(item) is str or type(item) in _ATOM_TYPES) else _clone_unchecked(item)
            for item in source_list
        ]
    if value_type is tuple:
        source_tuple = cast(tuple[object, ...], value)
        return tuple(
            item if (type(item) is str or type(item) in _ATOM_TYPES) else _clone_unchecked(item)
            for item in source_tuple
        )
    return deepcopy(value)


def clone_json_value(value: _T) -> _T:
    """Deep-copy JSON containers without stdlib deepcopy dispatch overhead.

    Exact ``dict``, ``list``, and ``tuple`` containers are cloned recursively,
    immutable JSON atoms are returned directly, and subclasses or cyclic graphs
    fall back to ``copy.deepcopy`` so custom ``__deepcopy__`` semantics remain
    intact.
    """
    try:
        return cast(_T, _clone_unchecked(value))
    except RecursionError:
        return deepcopy(value)


def clone_json_mapping(mapping: Mapping[_K, _V]) -> dict[_K, _V]:
    """Return an isolated plain ``dict`` deep copy of ``mapping``."""
    try:
        out: dict[object, object] = {}
        for k, v in mapping.items():
            kt = type(k)
            vt = type(v)
            ck = k if (kt is str or kt in _ATOM_TYPES) else _clone_unchecked(k)
            cv = v if (vt is str or vt in _ATOM_TYPES) else _clone_unchecked(v)
            out[ck] = cv
        return cast(dict[_K, _V], out)
    except RecursionError:
        return deepcopy(dict(mapping))
