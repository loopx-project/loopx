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


def _clone_memoized(value: object, memo: dict[int, object]) -> object:
    value_type = type(value)
    if value_type is str or value_type in _ATOM_TYPES:
        return value
    obj_id = id(value)
    cached = memo.get(obj_id)
    if cached is not None:
        return cached
    if value_type is dict:
        source_dict = cast(dict[object, object], value)
        out: dict[object, object] = {}
        memo[obj_id] = out
        for k, v in source_dict.items():
            kt = type(k)
            vt = type(v)
            ck = k if (kt is str or kt in _ATOM_TYPES) else _clone_memoized(k, memo)
            cv = v if (vt is str or vt in _ATOM_TYPES) else _clone_memoized(v, memo)
            out[ck] = cv
        return out
    if value_type is list:
        source_list = cast(list[object], value)
        out_list: list[object] = []
        memo[obj_id] = out_list
        append = out_list.append
        for item in source_list:
            it = type(item)
            append(item if (it is str or it in _ATOM_TYPES) else _clone_memoized(item, memo))
        return out_list
    if value_type is tuple:
        source_tuple = cast(tuple[object, ...], value)
        out_tuple = tuple(
            item if (type(item) is str or type(item) in _ATOM_TYPES) else _clone_memoized(item, memo)
            for item in source_tuple
        )
        memo[obj_id] = out_tuple
        return out_tuple
    return deepcopy(value, memo)


def clone_json_value(value: _T, *, memo: dict[int, object] | None = None) -> _T:
    """Deep-copy JSON containers without stdlib deepcopy dispatch overhead.

    Exact ``dict``, ``list``, and ``tuple`` containers are cloned recursively,
    immutable JSON atoms are returned directly, and subclasses or cyclic graphs
    fall back to ``copy.deepcopy`` so custom ``__deepcopy__`` semantics remain
    intact. Pass ``memo`` when nested shared references inside an outer
    ``deepcopy`` call must preserve object aliasing.
    """
    if memo is not None:
        return cast(_T, _clone_memoized(value, memo))
    try:
        return cast(_T, _clone_unchecked(value))
    except RecursionError:
        return deepcopy(value)


def clone_json_mapping(
    mapping: Mapping[_K, _V],
    *,
    memo: dict[int, object] | None = None,
) -> dict[_K, _V]:
    """Return an isolated plain ``dict`` deep copy of ``mapping``."""
    if memo is not None:
        out_memoized: dict[object, object] = {}
        for k, v in mapping.items():
            kt = type(k)
            vt = type(v)
            ck = k if (kt is str or kt in _ATOM_TYPES) else _clone_memoized(k, memo)
            cv = v if (vt is str or vt in _ATOM_TYPES) else _clone_memoized(v, memo)
            out_memoized[ck] = cv
        return cast(dict[_K, _V], out_memoized)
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
