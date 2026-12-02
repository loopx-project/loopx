"""Read the process-isolation facts for the opt-in BYOC runtime."""

from __future__ import annotations

import os
import socket
import sys
from pathlib import Path
from typing import TypedDict


class ByocZeroEgressStatus(TypedDict):
    ready: bool
    reason: str
    telemetry_suppressed: bool


def _process_is_unprivileged() -> bool:
    status = {}
    for line in Path("/proc/self/status").read_bytes().decode("ascii").splitlines():
        name, _, value = line.partition(":")
        status[name] = value.strip()
    capability_fields = ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb")
    return status["NoNewPrivs"] == "1" and all(int(status[field], 16) == 0 for field in capability_fields)


def _has_inherited_socket() -> bool:
    for descriptor in Path("/proc/self/fd").iterdir():
        try:
            if os.readlink(descriptor).startswith("socket:["):
                return True
        except FileNotFoundError:
            # Enumerating the directory temporarily opens its own descriptor.
            continue
    return False


def inspect_byoc_zero_egress() -> ByocZeroEgressStatus | None:
    """Require a Linux process with loopback only and no privilege to add egress."""
    mode = os.environ.get("LOOPX_BYOC_ZERO_EGRESS", "0")
    if mode == "0":
        return None
    # An invalid value cannot silently disable the network boundary.
    if mode != "1":
        return {"ready": False, "reason": "invalid_mode", "telemetry_suppressed": True}
    if sys.platform != "linux":
        return {"ready": False, "reason": "linux_isolation_required", "telemetry_suppressed": True}
    try:
        if [name for _, name in socket.if_nameindex()] != ["lo"]:
            return {"ready": False, "reason": "non_loopback_interface", "telemetry_suppressed": True}
        if Path("/sys/class/net/lo/type").read_bytes().decode("ascii").strip() != "772":
            return {"ready": False, "reason": "loopback_identity_invalid", "telemetry_suppressed": True}
        if not _process_is_unprivileged():
            return {"ready": False, "reason": "process_can_gain_privileges", "telemetry_suppressed": True}
        if _has_inherited_socket():
            return {"ready": False, "reason": "inherited_socket", "telemetry_suppressed": True}
    except (OSError, ValueError, KeyError):
        return {"ready": False, "reason": "isolation_observation_unavailable", "telemetry_suppressed": True}
    return {"ready": True, "reason": "loopback_only", "telemetry_suppressed": True}
