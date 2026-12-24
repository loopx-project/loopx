"""Thin zero-Any facade delegating Lark Kanban sync receipts to TypeScript `@loopx/lark`."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from ...ts_runtime import invoke_ts_module_export

_TS_KANBAN_RECEIPT_MODULE = "packages/loopx-lark/src/kanban-receipt.ts"
OUTPUT_LIMIT = 1800


def _plain(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def compact_lark_kanban_sync_receipt(
    payload: Mapping[str, object],
    *,
    include_command_details: bool = False,
) -> dict[str, object]:
    return cast(
        dict[str, object],
        invoke_ts_module_export(
            _TS_KANBAN_RECEIPT_MODULE,
            "kanbanReceiptRpcDispatch",
            {
                "op": "compact",
                "payload": _plain(payload),
                "includeCommandDetails": include_command_details,
            },
        ),
    )


def render_lark_kanban_markdown(payload: Mapping[str, object]) -> str:
    return cast(
        str,
        invoke_ts_module_export(
            _TS_KANBAN_RECEIPT_MODULE,
            "kanbanReceiptRpcDispatch",
            {"op": "render_markdown", "payload": _plain(payload)},
        ),
    )
