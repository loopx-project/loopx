"""Host-local launch locations; package manifests remain portable and unchanged."""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .readiness import (
    declared_ts_hook_factories,
    declared_view_validators,
    extension_doctor,
    extension_runtime,
    resolve_runtime_entrypoint,
)
from .ts_runtime import derive_extension_root_from_ts_location


def located_runtime(manifest: Mapping[str, Any], location: Any = None) -> Mapping[str, Any]:
    runtime = extension_runtime(manifest)
    if location is None:
        return runtime
    if (
        not isinstance(location, str)
        or not Path(location).is_absolute()
        or "python_module" in runtime
    ):
        raise ValueError("extension local executable location is invalid")
    if "ts_module" in runtime:
        return {**runtime, "ts_module": location}
    return {**runtime, "entrypoint": location}


def runtime_search_roots(
    manifest: Mapping[str, Any],
    location: Any = None,
    *,
    manifest_dir: Path | None = None,
) -> tuple[Path, ...]:
    roots: list[Path] = []
    if manifest_dir is not None:
        roots.append(manifest_dir.expanduser().resolve())
    runtime = extension_runtime(manifest)
    derived = derive_extension_root_from_ts_location(
        runtime.get("ts_module"),
        location,
    )
    if derived is not None:
        resolved_derived = derived.resolve()
        if resolved_derived not in roots:
            roots.append(resolved_derived)
    if isinstance(location, str) and Path(location).is_absolute():
        parent = Path(location).resolve().parent
        if parent not in roots:
            roots.append(parent)
    return tuple(roots)


def probe_runtime_location(
    manifest: Mapping[str, Any],
    *,
    location: Any = None,
    execute: bool = False,
    manifest_dir: Path | None = None,
) -> tuple[dict[str, Any], str | None]:
    search_roots = runtime_search_roots(
        manifest,
        location,
        manifest_dir=manifest_dir,
    )
    runtime = located_runtime(manifest, location)
    resolved = resolve_runtime_entrypoint(
        runtime,
        view_validators=declared_view_validators(manifest),
        ts_hook_factories=declared_ts_hook_factories(manifest),
        search_roots=search_roots,
    )
    # Resolve once before probing so the saved location is the one actually
    # checked, even if the parent process changes PATH during the probe.
    if resolved is not None and "python_module" not in runtime:
        if "ts_module" in runtime and resolved.ts_module is not None:
            location = resolved.ts_module
            runtime = {**runtime, "ts_module": location}
        else:
            location = resolved.argv_prefix[0]
            runtime = {**runtime, "entrypoint": location}
        search_roots = runtime_search_roots(
            manifest,
            location,
            manifest_dir=manifest_dir,
        )
    return (
        extension_doctor(
            {**manifest, "runtime": runtime},
            execute=execute,
            search_roots=search_roots,
        ),
        location,
    )


def record_runtime_location(
    snapshot: dict[str, Any], *, location: str | None, expected: Any,
) -> None:
    if snapshot.get("entrypoint_path") != expected:
        raise ValueError("extension runtime location changed during doctor; retry")
    if location is not None:
        snapshot["entrypoint_path"] = location
