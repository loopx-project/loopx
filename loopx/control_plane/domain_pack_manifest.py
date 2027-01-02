"""Thin Python transport adapter for the TypeScript DomainPackManifest owner.

All manifest validation, canonical digesting, authority-ceiling enforcement,
VerifyTree binding verification, and BYOC zero-egress qualification rules live
exclusively in ``loopx/control_plane/domain_pack/manifest.ts``. This module
routes Python callers through the persistent ``effect_runtime`` bridge rather
than cold-spawning ``node`` subprocesses on every call.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Mapping, Sequence
from typing import Any

from loopx.control_plane.effect_runtime import effect_runtime_result
from loopx.control_plane.runtime.byoc_zero_egress import (
    ByocZeroEgressStatus,
    inspect_byoc_zero_egress,
)
from loopx.control_plane.runtime.effect_client_errors import (
    EffectRuntimeHostPermissionError,
    EffectRuntimeRemoteError,
    EffectRuntimeStartupError,
)

_UNSET = object()
_ENV_LOCK = threading.Lock()


class DomainPackManifestTransportError(RuntimeError):
    """Raised when the TypeScript DomainPackManifest runtime bridge fails."""


def _invoke_domain_pack_runtime(
    method: str,
    params: Mapping[str, object],
) -> dict[str, Any]:
    try:
        result = effect_runtime_result(method, params)
    except EffectRuntimeHostPermissionError:
        raise
    except (EffectRuntimeRemoteError, EffectRuntimeStartupError) as exc:
        raise DomainPackManifestTransportError(
            f"DomainPackManifest TS runtime bridge failed ({method}): {exc}"
        ) from exc
    if not isinstance(result, dict):
        raise DomainPackManifestTransportError(
            f"DomainPackManifest TS runtime bridge returned non-object JSON ({method})"
        )
    return result


def validate_domain_pack_manifest(raw_manifest: Mapping[str, Any] | Any) -> dict[str, Any]:
    """Validate and canonicalize a ``loopx_domain_pack_manifest_v0`` payload."""
    return _invoke_domain_pack_runtime(
        "domain_pack.manifest.validate",
        {"manifest": raw_manifest},
    )


def qualify_domain_pack_execution(
    manifest: Mapping[str, Any] | Any,
    *,
    env: Mapping[str, str] | None = None,
    byoc_guard: ByocZeroEgressStatus | None | object = _UNSET,
    mounted_verify_tree_packs: Sequence[Mapping[str, Any]] | None = None,
    available_capabilities: Sequence[str] | None = None,
    registered_capabilities: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Qualify a DomainPack manifest against BYOC zero-egress and VerifyTree bindings.

    When ``byoc_guard`` is omitted, this adapter reads the live process
    isolation status from ``inspect_byoc_zero_egress()`` (respecting ``env`` if
    provided) and forwards the observation to the TypeScript policy owner.
    """
    effective_env: dict[str, str] = (
        dict(env)
        if env is not None
        else {
            key: value
            for key, value in os.environ.items()
            if key == "LOOPX_BYOC_ZERO_EGRESS"
        }
    )

    resolved_guard: ByocZeroEgressStatus | None
    if byoc_guard is _UNSET:
        if env is None:
            resolved_guard = inspect_byoc_zero_egress()
        else:
            with _ENV_LOCK:
                previous = os.environ.get("LOOPX_BYOC_ZERO_EGRESS")
                try:
                    if "LOOPX_BYOC_ZERO_EGRESS" in effective_env:
                        os.environ["LOOPX_BYOC_ZERO_EGRESS"] = effective_env[
                            "LOOPX_BYOC_ZERO_EGRESS"
                        ]
                    else:
                        os.environ.pop("LOOPX_BYOC_ZERO_EGRESS", None)
                    resolved_guard = inspect_byoc_zero_egress()
                finally:
                    if previous is None:
                        os.environ.pop("LOOPX_BYOC_ZERO_EGRESS", None)
                    else:
                        os.environ["LOOPX_BYOC_ZERO_EGRESS"] = previous
    else:
        resolved_guard = byoc_guard  # type: ignore[assignment]

    request_payload: dict[str, object] = {
        "manifest": manifest,
        "env": effective_env,
        "byoc_guard": resolved_guard,
    }
    if mounted_verify_tree_packs is not None:
        request_payload["mounted_verify_tree_packs"] = list(mounted_verify_tree_packs)
    if available_capabilities is not None:
        request_payload["available_capabilities"] = list(available_capabilities)
    if registered_capabilities is not None:
        request_payload["registered_capabilities"] = list(registered_capabilities)

    return _invoke_domain_pack_runtime("domain_pack.manifest.qualify", request_payload)
