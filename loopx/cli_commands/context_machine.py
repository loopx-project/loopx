"""Compose machine defaults into omitted native CLI options, without Goal authority.

The machine-configuration transaction owns persistence; packet semantics stay
with the existing TypeScript transport. This layer performs native path IO.
"""
from __future__ import annotations

import argparse
from functools import partial
import os
from pathlib import Path
import stat
import threading
from typing import Any

from ..control_plane.turn_driver.native_context_profile import context_delivery_for_arguments
from ..control_plane.turn_driver.decision_capture import (
    capture_context_recovery as _capture_context_recovery,
)


def has_explicit_context_read_source(args: argparse.Namespace) -> bool:
    """Captured pages and explicit native locations need no Goal/default route.

    Partial capture arguments also belong to the reader's existing validation;
    unrelated machine discovery must not replace their recovery errors.
    """
    return getattr(args, "quota_command", None) == "context-read" and any(
        getattr(args, key, None) for key in (
            "capture_file", "capture_sha256", "reference_file", "codex_context_dir", "codex_context_root"
        )
    )


def _private_transport_root(runtime_root: Path) -> str:
    """Create only our leaf; never repair permissions or follow a replaced leaf."""
    if os.name != "posix":
        raise ValueError("native context continuity is unavailable on this platform")
    runtime_root = runtime_root.expanduser().resolve()
    runtime_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    root = runtime_root / "context-delivery"
    root.mkdir(mode=0o700, exist_ok=True)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("machine context transport requires a private physical directory owned by this user")
    return str(root)


def prune_context_delivery_before_allocate(
    root: Path, runtime_root: Path, value: object = None
) -> None:
    """Run bounded opportunistic retention pruning before allocating a new capture directory."""
    from .context_delivery_retention import (
        maybe_prune_context_delivery_root,
        protected_context_delivery_names,
    )

    maybe_prune_context_delivery_root(
        root,
        runtime_root=runtime_root,
        protected_names=lambda: protected_context_delivery_names(root, value),
    )


def capture_context_recovery(
    value: dict[str, Any], *, runtime_root: Path, index_and_select: bool = True
) -> dict[str, Any]:
    """Publish exact write-time facts through the existing generic file reader."""
    return _capture_context_recovery(
        value,
        runtime_root=runtime_root,
        index_and_select=index_and_select,
        before_allocate=prune_context_delivery_before_allocate,
    )


class OpeningRetention:
    """Share one opportunistic Quota sweep across a long-lived host's opening captures."""

    def __init__(self) -> None:
        self._sources: dict[Path, list[object]] = {}

    def retain(self, directory: Path) -> None:
        self._sources.setdefault(directory.parent, []).append(directory)

    def capture(self, value: dict[str, Any], *, runtime_root: Path, index_and_select: bool = True) -> dict[str, Any]:
        reference = _capture_context_recovery(value, runtime_root=runtime_root, index_and_select=index_and_select)
        if reference.get("path"):
            directory = Path(reference["path"]).parent
            self.retain(directory)
            self._sources[directory.parent].append(value)
        return reference

    def submit(self) -> None:
        if not self._sources:
            return
        from .context_delivery_session_retention import maybe_prune_for_capture_location, protected_context_delivery_names

        sources, self._sources = self._sources, {}

        def sweep() -> None:
            for root, values in sources.items():
                maybe_prune_for_capture_location(
                    root, protected_names=partial(protected_context_delivery_names, root, *values),
                )

        # Quota still owns the nonblocking per-root lock, throttle and reference checks.
        # Host shutdown can skip best-effort maintenance, never a capture or an Inbox receipt.
        try:
            threading.Thread(target=sweep, name="loopx-capture-retention", daemon=True).start()
        except RuntimeError:
            pass


def apply_context_machine_options(
    args: argparse.Namespace, *, registry_path: Path, runtime_root_arg: str | None,
    heartbeat: bool = False,
) -> None:
    """Resolve each invocation afresh; explicit options skip this default lookup.

    Saved capture pages stay registry/configuration independent. Other native
    commands share the machine-configuration owner's registry runtime route.
    No hook, trust, tracing or automation is installed.
    """
    explicit = getattr(args, "context_delivery", None)
    if explicit == "off" and getattr(args, "delta_delivery", None) != "auto":
        return
    args.context_delivery = explicit or "off"
    # Existing benchmark workers retain their explicit opt-out. A machine
    # default must not silently change a frozen worker's disabled transport.
    # An environment on alone still supplies no activation or host proof.
    if explicit is None and os.environ.get("LOOPX_CONTEXT_DELIVERY") == "off":
        args.delta_delivery = "off"
        return
    command = getattr(args, "quota_command", None)
    if not heartbeat and command not in {"should-run", "context-config", "context-project", "context-hook", "context-read"}:
        return
    if has_explicit_context_read_source(args):
        return
    from ..paths import effective_runtime_root
    runtime_root = effective_runtime_root(registry_path, runtime_root_arg)
    using_default = False
    value: dict[str, Any] = {}
    if explicit is None:
        from ..capabilities.machine_configuration.context_delivery import read_context_delivery_defaults

        value, using_default = read_context_delivery_defaults(runtime_root)
        if value["mode"] == "off":
            from ..capabilities.machine_configuration.context_delivery import INDEPENDENT_CONTEXT_SCHEMA

            if value["schema_version"] != INDEPENDENT_CONTEXT_SCHEMA:
                args.delta_delivery = "off"
                return
    # Presentation is host-neutral. Only Delta needs declared lifecycle
    # continuity. A read-only query must not manufacture an admitted Turn.
    args.context_delivery = explicit or ("auto" if value["mode"] == "on" else "off")
    if getattr(args, "delta_delivery", None) is None:
        args.delta_delivery = value.get("delta_delivery", "auto")
    if args.context_delivery == "off" and args.delta_delivery == "off":
        return
    if ((command == "should-run" and not (getattr(args, "turn_instance_id", None)
            or bool(getattr(args, "begin_turn", False)))) or os.name != "posix") and explicit != "on":
        args.delta_delivery = "off"
    # Recovery does not activate a run mode or create a missing session.
    captured_file = False
    if command != "context-read":
        try:
            activation = context_delivery_for_arguments(args, codex_machine_preference=explicit is None)
            enabled = activation["enabled"]
            captured_file = bool(activation.get("captured_file_host"))
        except ValueError:
            if not using_default:
                raise
            # An absent preference enables only the supported native hosts.
            # Ordinary CLI and unknown declarations retain their original path;
            # explicit on still rejects an unsupported or conflicting host.
            enabled = False
        if command == "should-run" and args.format != "json" and enabled:
            raise ValueError("native Codex context delivery needs JSON and a capture destination")
    if explicit is None:
        args._context_delivery_machine_runtime = str(runtime_root.expanduser().resolve())
    if command == "should-run" and args.format == "json":
        args._progressive_context_runtime = str(runtime_root.expanduser().resolve())
    if command != "context-read" and not enabled:
        return
    if (heartbeat and explicit != "on" and any(getattr(args, field, False) for field in ("brief", "compact", "full"))
            and not any(getattr(args, field, None) for field in ("codex_context_dir", "codex_context_root",
                "decision_output_dir", "decision_output_root", "decision_handoff_socket"))):
        # Rendering an expanded prompt does not start native transport. Its
        # generated guard retains AUTO and resolves paths when actually run.
        return
    # An off/on round trip can miss lifecycle events. Store replacement
    # invalidates reuse even when its content hash returns to the old value.
    # This metadata only narrows reuse; it is not retention or work authority.
    from ..capabilities.machine_configuration.store import machine_configuration_store_path
    import hashlib

    try:
        info = machine_configuration_store_path(runtime_root).stat()
        generation = (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)
        args._context_delivery_generation = hashlib.sha256(repr(generation).encode()).hexdigest()
    except FileNotFoundError:
        args._context_delivery_generation = None
    location_missing = not captured_file and not (
        getattr(args, "codex_context_dir", None) or getattr(args, "codex_context_root", None)
        or getattr(args, "decision_handoff_socket", None)
    )
    capture_missing = (heartbeat or command == "should-run") and not (
        getattr(args, "decision_output_dir", None) or getattr(args, "decision_output_root", None)
    )
    if command == "context-read":
        if location_missing:
            args.codex_context_root = str(runtime_root.expanduser().resolve() / "context-delivery")
        return
    if location_missing or capture_missing:
        root = _private_transport_root(runtime_root)
        if location_missing:
            args.codex_context_root = root
        if capture_missing:
            args.decision_output_root = root
