"""Physical Node launch observation for the existing Effect transport.

This adapter does not select capabilities or authorize work. Startup and doctor
share its observations and public-safe remediation; neither interprets a failed
version probe as an unsupported version.
"""
from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from enum import StrEnum

MINIMUM_NODE_VERSION = (24, 21, 0)
MINIMUM_NODE_VERSION_TEXT = ".".join(str(part) for part in MINIMUM_NODE_VERSION)
NODE_BIN_ENV_VAR = "LOOPX_NODE_BIN"
# Compatibility aliases kept for callers referencing the legacy split names;
# LoopX enforces one unified Node 24 baseline across Effect, OAR, Workbench, and Desktop.
EFFECT_MIN_NODE = MINIMUM_NODE_VERSION
EFFECT_MIN_NODE_TEXT = MINIMUM_NODE_VERSION_TEXT
OAR_MIN_NODE = MINIMUM_NODE_VERSION
OAR_MIN_NODE_TEXT = MINIMUM_NODE_VERSION_TEXT
STARTUP_READY_TIMEOUT_SECONDS = 15.0
_LINUX_X86_MACHINES = frozenset({"x86_64", "amd64"})
_LINUX_X86_TYPESCRIPT_V8_FLAGS = (
    "--liftoff-only",
    "--no-wasm-tier-up",
    "--no-wasm-dynamic-tiering",
)
HOST_PERMISSION_RECOMMENDATION = (
    "retry the same registry, Goal, Agent and Turn through host-approved "
    "local runtime access; do not enable optional capabilities, replace "
    "authority or spend until the guard succeeds"
)
_VERSION_RE = re.compile(
    r"^v?([0-9]{1,15})\.([0-9]{1,15})\.([0-9]{1,15})"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$",
    re.ASCII,
)


def _parse_node_version(version_text: str) -> tuple[tuple[int, int, int], str | None] | None:
    match = _VERSION_RE.fullmatch(version_text.strip(" \t\r\n"))
    if match is None:
        return None
    version = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
    return version, match.group(4)


def _meets_minimum_version(version: tuple[int, int, int], prerelease: str | None) -> bool:
    return version > MINIMUM_NODE_VERSION or (
        version == MINIMUM_NODE_VERSION and prerelease is None
    )


def is_supported_node_version(version_text: str) -> bool:
    """Return whether a version string satisfies ``MINIMUM_NODE_VERSION`` under SemVer precedence."""
    parsed = _parse_node_version(version_text)
    return parsed is not None and _meets_minimum_version(*parsed)


class NodeProbeOutcome(StrEnum):
    """Local process facts, projected onto the existing readiness statuses."""

    READY = "ready"
    MISSING = "missing"
    UNSUPPORTED = "unsupported"
    TIMED_OUT = "timed_out"
    PERMISSION_DENIED = "permission_denied"
    LAUNCH_FAILED = "launch_failed"
    EXIT_FAILED = "exit_failed"
    INVALID_VERSION = "invalid_version"


_FAILURES = {
    NodeProbeOutcome.MISSING: (
        "node_unavailable",
        (
            f"LoopX Effect runtime requires Node.js {MINIMUM_NODE_VERSION_TEXT} or newer on PATH "
            "or in the current Python environment's scripts directory"
        ),
    ),
    NodeProbeOutcome.UNSUPPORTED: (
        "node_unavailable", f"LoopX Effect runtime requires Node.js {MINIMUM_NODE_VERSION_TEXT} or newer",
    ),
    NodeProbeOutcome.TIMED_OUT: (
        "node_probe_timeout", "Node.js version probe exceeded the bounded startup budget; compatibility is unknown",
    ),
    NodeProbeOutcome.PERMISSION_DENIED: (
        "runtime_host_permission_denied", "Host permission denied the Node.js version probe before request dispatch",
    ),
    NodeProbeOutcome.LAUNCH_FAILED: (
        "node_probe_launch_failed", "Node.js version probe could not be launched; compatibility is unknown",
    ),
    NodeProbeOutcome.EXIT_FAILED: (
        "node_probe_exit_failed", "Node.js version probe exited unsuccessfully; compatibility is unknown",
    ),
    NodeProbeOutcome.INVALID_VERSION: (
        "node_probe_invalid_version", "Node.js version probe returned no valid version; compatibility is unknown",
    ),
}
_REMEDIATION = {
    "node_unavailable": f"Install or activate Node.js {MINIMUM_NODE_VERSION_TEXT} or newer on PATH, then run `loopx doctor --deep`.",
    "node_probe_timeout": "Check host load and the selected Node.js launcher, then rerun `loopx doctor --deep`. A timed-out probe does not establish version incompatibility.",
    "node_probe_launch_failed": "Repair the Node.js launcher, then rerun `loopx doctor --deep`.",
    "node_probe_exit_failed": "Repair the Node.js launcher, then rerun `loopx doctor --deep`.",
    "node_probe_invalid_version": "Verify that the selected Node.js launcher returns a valid version, then rerun `loopx doctor --deep`.",
    "runtime_host_permission_denied": HOST_PERMISSION_RECOMMENDATION,
}


def _configured_node_bin() -> str | None:
    value = os.environ.get(NODE_BIN_ENV_VAR, "")
    return value if value.strip(" \t") else None


def node_probe_remediation(diagnostic_code: str) -> str | None:
    if diagnostic_code == "node_unavailable" and _configured_node_bin() is not None:
        return (
            f"Set `{NODE_BIN_ENV_VAR}` to a Node.js {MINIMUM_NODE_VERSION_TEXT} or newer executable, "
            "or unset it to use automatic discovery. Then run `loopx doctor --deep`."
        )
    return _REMEDIATION.get(diagnostic_code)


@dataclass(frozen=True)
class NodeProbe:
    outcome: NodeProbeOutcome
    executable: str | None = None
    version: str | None = None

    @property
    def ready(self) -> bool:
        return self.outcome is NodeProbeOutcome.READY

    @property
    def status(self) -> str:
        if self.outcome in {NodeProbeOutcome.READY, NodeProbeOutcome.MISSING, NodeProbeOutcome.UNSUPPORTED}:
            return self.outcome.value
        return "probe_failed"

    @property
    def diagnostic_code(self) -> str | None:
        failure = _FAILURES.get(self.outcome)
        return failure[0] if failure else None

    @property
    def failure_message(self) -> str:
        return _FAILURES[self.outcome][1]

    @property
    def recommended_action(self) -> str | None:
        return node_probe_remediation(self.diagnostic_code or "")


def _is_executable_file(path: str) -> bool:
    try:
        return os.path.isfile(path) and os.access(path, os.X_OK)
    except (OSError, ValueError):
        return False


def _resolve_explicit_node_executable(configured: str) -> str | None:
    if "\x00" in configured or "\n" in configured or "\r" in configured:
        return None
    has_separator = os.path.sep in configured or (
        os.path.altsep is not None and os.path.altsep in configured
    )
    if has_separator or os.path.dirname(configured):
        return os.path.abspath(configured) if _is_executable_file(configured) else None
    if configured.startswith("-"):
        return None
    resolved = shutil.which(configured)
    if resolved is not None and _is_executable_file(resolved):
        return os.path.abspath(resolved)
    return None


def resolve_node_executable() -> str | None:
    """Find Node via ``LOOPX_NODE_BIN``, on PATH, or in this Python's scripts directory.

    When ``LOOPX_NODE_BIN`` is explicitly set to a non-blank value it is
    authoritative and fails closed (returning ``None`` rather than falling back
    to PATH) if missing, non-executable, or malformed.
    """
    configured = _configured_node_bin()
    if configured is not None:
        return _resolve_explicit_node_executable(configured)

    executable = shutil.which("node")
    if executable is not None:
        return os.path.abspath(executable)

    # Exported tool commands can use a private interpreter without putting
    # that interpreter's other installed scripts on the caller's PATH.
    from sysconfig import get_path

    name = "node.exe" if sys.platform == "win32" else "node"
    executable = os.path.join(get_path("scripts"), name)
    if _is_executable_file(executable):
        return os.path.abspath(executable)
    return None


def probe_node(*, timeout: float = STARTUP_READY_TIMEOUT_SECONDS) -> NodeProbe:
    # Pure callers import this module cold; the process transport stays
    # unselected until a probe actually launches a child (see
    # tests/test_process_runtime_loading.py).
    from ...extensions.process_runtime import no_console_creationflags

    executable = resolve_node_executable()
    if executable is None:
        return NodeProbe(NodeProbeOutcome.MISSING)
    try:
        # run kills and waits for the probe child on timeout/cancellation. No
        # retry, version cache, shell or semantic request is involved.
        completed = subprocess.run(
            [executable, "--version"], check=False, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=timeout,
            creationflags=no_console_creationflags(),
        )
    except subprocess.TimeoutExpired:
        return NodeProbe(NodeProbeOutcome.TIMED_OUT, executable)
    except PermissionError:
        return NodeProbe(NodeProbeOutcome.PERMISSION_DENIED, executable)
    except OSError:
        return NodeProbe(NodeProbeOutcome.LAUNCH_FAILED, executable)
    if completed.returncode != 0:
        return NodeProbe(NodeProbeOutcome.EXIT_FAILED, executable)
    parsed = _parse_node_version(completed.stdout)
    if parsed is None:
        return NodeProbe(NodeProbeOutcome.INVALID_VERSION, executable)
    version, prerelease = parsed
    outcome = (
        NodeProbeOutcome.READY
        if _meets_minimum_version(version, prerelease)
        else NodeProbeOutcome.UNSUPPORTED
    )
    version_text = ".".join(str(part) for part in version)
    if prerelease is not None:
        version_text += f"-{prerelease}"
    return NodeProbe(outcome, executable, version_text)


def probe_oar_node(*, timeout: float = STARTUP_READY_TIMEOUT_SECONDS) -> NodeProbe:
    """Compatibility alias for ``probe_node`` on the unified Node 24 floor."""
    return probe_node(timeout=timeout)


def node_typescript_flags(
    *,
    system: str | None = None,
    machine: str | None = None,
) -> tuple[str, ...]:
    """Return V8 Wasm baseline flags for Node TypeScript stripping on Linux x86_64.

    Under QEMU/TCG or Linux PKU environments Node's Amaro Wasm TypeScript
    stripper can trap in V8 ThreadIsolation during TurboFan Wasm tier-up.
    """
    resolved_system = (sys.platform if system is None else system).lower()
    resolved_machine = (platform.machine() if machine is None else machine).lower()
    if resolved_system.startswith("linux") and resolved_machine in _LINUX_X86_MACHINES:
        return _LINUX_X86_TYPESCRIPT_V8_FLAGS
    return ()
