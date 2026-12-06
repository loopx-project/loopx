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

EFFECT_MIN_NODE = (22, 22, 3)
EFFECT_MIN_NODE_TEXT = ".".join(str(part) for part in EFFECT_MIN_NODE)
OAR_MIN_NODE = (24, 21, 0)
OAR_MIN_NODE_TEXT = ".".join(str(part) for part in OAR_MIN_NODE)
MINIMUM_NODE_VERSION = EFFECT_MIN_NODE
MINIMUM_NODE_VERSION_TEXT = EFFECT_MIN_NODE_TEXT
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
_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-(.*?))?(?:\+.*)?$")


def _version_text(version: tuple[int, int, int]) -> str:
    return ".".join(str(part) for part in version)


def _runtime_label(min_version: tuple[int, int, int]) -> str:
    if min_version == EFFECT_MIN_NODE:
        return "LoopX Effect runtime"
    if min_version == OAR_MIN_NODE:
        return "LoopX OAR runtime"
    return "LoopX runtime"


def is_supported_node_version(
    version_text: str,
    *,
    min_version: tuple[int, int, int] = MINIMUM_NODE_VERSION,
) -> bool:
    """Return whether a version string satisfies ``min_version`` under SemVer precedence."""
    match = _VERSION_RE.fullmatch(version_text.strip())
    if match is None:
        return False
    version = tuple(int(part) for part in match.groups()[:3])
    prerelease = match.group(4)
    return not (version < min_version or (version == min_version and prerelease is not None))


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
        f"LoopX Effect runtime requires Node.js {MINIMUM_NODE_VERSION_TEXT} or newer on PATH "
        "or in the current Python environment's scripts directory",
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


def node_probe_remediation(
    diagnostic_code: str,
    *,
    min_version: tuple[int, int, int] = MINIMUM_NODE_VERSION,
) -> str | None:
    if diagnostic_code == "node_unavailable":
        return (
            f"Install or activate Node.js {_version_text(min_version)} or newer "
            "on PATH, then run `loopx doctor --deep`."
        )
    return _REMEDIATION.get(diagnostic_code)


@dataclass(frozen=True)
class NodeProbe:
    outcome: NodeProbeOutcome
    executable: str | None = None
    version: str | None = None
    min_version: tuple[int, int, int] = MINIMUM_NODE_VERSION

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
        if self.outcome is NodeProbeOutcome.MISSING:
            return (
                f"{_runtime_label(self.min_version)} requires Node.js "
                f"{_version_text(self.min_version)} or newer on PATH "
                "or in the current Python environment's scripts directory"
            )
        if self.outcome is NodeProbeOutcome.UNSUPPORTED:
            return (
                f"{_runtime_label(self.min_version)} requires Node.js "
                f"{_version_text(self.min_version)} or newer"
            )
        return _FAILURES[self.outcome][1]

    @property
    def recommended_action(self) -> str | None:
        return node_probe_remediation(self.diagnostic_code or "", min_version=self.min_version)

    def with_min_version(self, min_version: tuple[int, int, int]) -> NodeProbe:
        """Re-evaluate this observed probe against another capability floor without respawning Node."""
        if self.outcome not in {NodeProbeOutcome.READY, NodeProbeOutcome.UNSUPPORTED} or self.version is None:
            return NodeProbe(self.outcome, self.executable, self.version, min_version=min_version)
        outcome = (
            NodeProbeOutcome.READY
            if is_supported_node_version(self.version, min_version=min_version)
            else NodeProbeOutcome.UNSUPPORTED
        )
        return NodeProbe(outcome, self.executable, self.version, min_version=min_version)


def resolve_node_executable() -> str | None:
    """Find Node on PATH or among scripts installed for this Python interpreter."""
    executable = shutil.which("node")
    if executable is not None:
        return executable

    # Exported tool commands can use a private interpreter without putting
    # that interpreter's other installed scripts on the caller's PATH.
    from sysconfig import get_path

    name = "node.exe" if sys.platform == "win32" else "node"
    executable = os.path.join(get_path("scripts"), name)
    if os.path.isfile(executable) and os.access(executable, os.X_OK):
        return executable
    return None


def probe_node(
    *,
    timeout: float = STARTUP_READY_TIMEOUT_SECONDS,
    min_version: tuple[int, int, int] = MINIMUM_NODE_VERSION,
) -> NodeProbe:
    # Pure callers import this module cold; the process transport stays
    # unselected until a probe actually launches a child (see
    # tests/test_process_runtime_loading.py).
    from ...extensions.process_runtime import no_console_creationflags

    executable = resolve_node_executable()
    if executable is None:
        return NodeProbe(NodeProbeOutcome.MISSING, min_version=min_version)
    try:
        # run kills and waits for the probe child on timeout/cancellation. No
        # retry, version cache, shell or semantic request is involved.
        completed = subprocess.run(
            [executable, "--version"], check=False, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=timeout,
            creationflags=no_console_creationflags(),
        )
    except subprocess.TimeoutExpired:
        return NodeProbe(NodeProbeOutcome.TIMED_OUT, executable, min_version=min_version)
    except PermissionError:
        return NodeProbe(NodeProbeOutcome.PERMISSION_DENIED, executable, min_version=min_version)
    except OSError:
        return NodeProbe(NodeProbeOutcome.LAUNCH_FAILED, executable, min_version=min_version)
    if completed.returncode != 0:
        return NodeProbe(NodeProbeOutcome.EXIT_FAILED, executable, min_version=min_version)
    match = _VERSION_RE.fullmatch(completed.stdout.strip())
    if match is None:
        return NodeProbe(NodeProbeOutcome.INVALID_VERSION, executable, min_version=min_version)
    version = tuple(int(part) for part in match.groups()[:3])
    prerelease = match.group(4)
    below_minimum = version < min_version or (
        version == min_version and prerelease is not None
    )
    outcome = NodeProbeOutcome.UNSUPPORTED if below_minimum else NodeProbeOutcome.READY
    version_text = ".".join(str(part) for part in version)
    if prerelease is not None:
        version_text += f"-{prerelease}"
    return NodeProbe(outcome, executable, version_text, min_version=min_version)


def probe_oar_node(*, timeout: float = STARTUP_READY_TIMEOUT_SECONDS) -> NodeProbe:
    """Probe local Node against the OAR execution runtime floor (24.21.0+)."""
    return probe_node(timeout=timeout, min_version=OAR_MIN_NODE)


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
