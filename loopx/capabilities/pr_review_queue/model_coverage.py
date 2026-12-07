"""Read model declarations for queue coverage without changing review authority."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from .review_body import parse_model_reviewer_line, reviewer_declaration_lines


# A product alias is evidence only when paired with its declared provider.
_PROVIDERS = {
    "gpt": {"openai"},
    "gemini": {"google", "google deepmind"},
    "claude": {"anthropic"},
    "deepseek": {"deepseek"},
    "qwen": {"alibaba", "alibaba cloud", "qwen"},
}
_MODEL_NAME = re.compile(r"([a-z][a-z0-9]*)(?:[ .-][a-z0-9]+)*")


def _model_family(model: object, provider: object) -> str | None:
    if not isinstance(model, str) or not isinstance(provider, str):
        return None
    name = _MODEL_NAME.fullmatch(model.strip().casefold())
    if name and provider.strip().casefold() in _PROVIDERS.get(name[1], ()):
        return name[1]
    return None


def current_review_model_family(execution: Mapping[str, Any] | None) -> str | None:
    if not execution or execution.get("status") != "runtime_reported":
        return None
    return _model_family(execution.get("model"), execution.get("provider"))


def published_review_model(body: object) -> tuple[str, str] | None:
    if not isinstance(body, str):
        return None
    lines = reviewer_declaration_lines(body)
    if len(lines) != 1:
        return None
    declaration = parse_model_reviewer_line(lines[0])
    if declaration is None or declaration.source is None:
        return None
    family = _model_family(declaration.model, declaration.provider)
    return (family, declaration.source) if family else None
