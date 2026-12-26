"""Lark/Feishu collaboration surface capability."""
from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "periodic_report_lark_sink_adapter": ".periodic_report",
    "periodic_report_miaoda_html_sink_adapter": ".periodic_report",
    "PRESET_CARD_TEMPLATE_SCHEMA_VERSION": "..ts_bridge",
    "PRESET_CARD_TEMPLATES": "..ts_bridge",
    "get_preset_card_template": "..ts_bridge",
    "list_preset_card_templates": "..ts_bridge",
    "render_preset_card_template": "..ts_bridge",
}

__all__ = list(_EXPORTS)


def __getattr__(name: str) -> Any:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module_name, __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
