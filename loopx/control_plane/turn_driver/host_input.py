"""Render the input of measurable Turn host transports without loading unselected adapters."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, cast


HostInputRenderer = Callable[[Mapping[str, Any]], str | None]
UNSET_HOST_INPUT_RENDERER: object = object()


def _render_codex_cli_host_input(request: Mapping[str, Any]) -> str:
    from .codex_cli import _prompt

    return _prompt(request)


def _render_generic_cli_host_input(request: Mapping[str, Any]) -> str:
    from .host_process_transport import serialize_generic_cli_host_input

    return serialize_generic_cli_host_input(request)


def _render_dsh_host_input(request: Mapping[str, Any]) -> str | None:
    from .host_candidate import render_dsh_host_prompt

    return render_dsh_host_prompt(request)


@dataclass(frozen=True)
class _HostInput:
    render: HostInputRenderer
    late_options: tuple[str, ...] = ()


_CODEX_CLI_INPUT = _HostInput(_render_codex_cli_host_input, ("codex_operation_tools",))
_HOST_INPUTS = {
    "codex": _CODEX_CLI_INPUT,
    "codex-cli": _CODEX_CLI_INPUT,
    "generic-cli": _HostInput(_render_generic_cli_host_input),
    "dsh": _HostInput(_render_dsh_host_input, ("dsh_operation_module", "dsh_context_pages")),
}


def resolve_host_input_renderer(
    host: str | None, *,
    options: Mapping[str, object] | None = None,
) -> HostInputRenderer | None:
    """Select the serializer for the bound transport's prelaunch input.

    The ordinary CLI serializers above match their launchers. Operation tools
    assemble their native input later, and DSH native page locations are assigned
    after admission. Their input cannot be measured by an ordinary serializer.
    """
    adapter = _HOST_INPUTS.get((host or "").strip())
    if adapter is None or (options is not None and any(options.get(name) for name in adapter.late_options)):
        return None
    return adapter.render


def resolve_active_host_renderer(
    *,
    host: str | None,
    host_input_renderer: HostInputRenderer | None | object,
) -> HostInputRenderer | None:
    if host_input_renderer is not UNSET_HOST_INPUT_RENDERER:
        return cast(HostInputRenderer | None, host_input_renderer)
    if host is not None:
        return resolve_host_input_renderer(host)
    return _render_codex_cli_host_input


def _safe_rendered_prompt(
    request: Mapping[str, Any],
    *,
    renderer: HostInputRenderer | None = _render_codex_cli_host_input,
) -> str | None:
    """Render the exact delivered host input when the host adapter is measurable."""
    if renderer is None:
        return None
    try:
        return renderer(request)
    except (ValueError, RuntimeError, TypeError, KeyError):
        return None
