"""Core runtime used by independently installed Domain Pack operator hosts."""

from pathlib import Path

from ..control_plane.runtime.byoc_zero_egress import inspect_byoc_zero_egress
from ..control_plane.runtime.node_probe import node_typescript_flags, probe_node

__all__ = ["inspect_byoc_zero_egress", "operator_module_uri", "operator_node_command"]


def operator_module_uri() -> str | None:
    """Locate the installed operator runner and its manifest validator."""
    root = Path(__file__).resolve().parents[1] / "control_plane"
    runner = root / "verify_tree/domain_pack_validation.ts"
    if runner.is_file() and (root / "domain_pack/manifest.ts").is_file():
        return runner.as_uri()
    return None


def operator_node_command(*, timeout: float) -> tuple[str, ...]:
    """Return the supported Node command, or an empty tuple when unavailable."""
    node = probe_node(timeout=timeout)
    if not node.ready or node.executable is None:
        return ()
    return (node.executable, "--no-warnings", *node_typescript_flags())
