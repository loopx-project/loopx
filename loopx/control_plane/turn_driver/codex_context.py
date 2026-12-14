"""Opt-in native lifecycle IO for the existing quota context projector.

The private directory belongs to one native session/workspace. Completed reader
pages establish an explicit continuity assumption; hooks invalidate known loss.
"""
from __future__ import annotations

from contextlib import AbstractContextManager, contextmanager, nullcontext
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any
import json
import os
from pathlib import Path
import stat
import uuid

from ...hosts.codex_capabilities import (
    CODEX_CLI_HOOKS_HOST_CAPABILITIES as CODEX_CLI_HOOKS_HOST_CAPABILITIES,
)
from .decision_capture import (
    write_decision_capture, capture_context_projection, CONTEXT_CAPTURE_PAGE_GUIDANCE,
    capture_page_range, read_context_capture_file, CONTEXT_CAPTURE_NAVIGATION_GUIDANCE,
    CONTEXT_CAPTURE_SELECTION_GUIDANCE, CONTEXT_CAPTURE_CODE_MODE_GUIDANCE,
    context_capture_read_command,
)
from .native_context_profile import (
    NATIVE_CONTEXT_FIRST_READ_FALLBACK_BYTES, NATIVE_CONTEXT_PAGE_BYTES, NATIVE_CONTEXT_PAGE_OUTPUT_BYTES,
    NATIVE_CONTEXT_LARGE_OUTPUT_BYTES, NATIVE_CONTEXT_HISTORY_TOKENS, NATIVE_CONTEXT_OUTPUT_ENV,
    NATIVE_CONTEXT_STDIO_CONFIG_KEY, NATIVE_CONTEXT_OUTPUT_GUIDANCE,
    native_context_page_budget, private_capture_supported,
)
from ..content_digest import BARE_SHA256_PATTERN
from ..quota.execution_preparation import native_preparation_workspace, native_workspace_digest
from .codex_execution_preparation import (
    compact_execution_preparation_request,
    native_claim_operation_id,
)

# Native adapter activation reuses scheduler-owned host declarations. These
# settings are presentation opt-ins, never host authentication or authority.
CONTEXT_DELIVERY_SETTINGS = ("off", "on", "auto")
DELTA_DELIVERY_SETTINGS = ("off", "auto")
CONTEXT_DELIVERY_SCENARIOS = ("codex_benchmark_heartbeat", "codex_app_heartbeat", "codex_app_ssh_goal")
CONTEXT_LIFECYCLE_HOOKS = CODEX_CLI_HOOKS_HOST_CAPABILITIES.hook_events


class NativeContextSessionUnavailable(ValueError):
    """No native identity for a session journal; explicit file reads still work."""


def native_context_event_eligible(event: Mapping[str, Any]) -> bool:
    """Reject subagent hooks before parent-session context or lease effects."""
    agent_id = event.get("agent_id")
    return not (isinstance(agent_id, str) and agent_id)


def context_delivery_for_arguments(args: Any, *, codex_machine_preference: bool = False) -> dict[str, Any]:
    """One declaration adapter for explicit CLI and inherited machine opt-ins."""
    fields = {key: getattr(args, key, None) for key in ("host_surface", "scheduler_owner", "execution_mode")}
    profiles = [value for value in (getattr(args, "runtime_profile", None),
        "codex_app_heartbeat" if getattr(args, "codex_app", False) else None,
        "trae_app" if getattr(args, "trae_app", False) else None,
        "antigravity_app" if getattr(args, "antigravity_app", False) else None) if value is not None]
    setting = getattr(args, "context_delivery", None)
    setting = ("off" if os.environ.get("LOOPX_CONTEXT_DELIVERY") == "off" else "auto") if setting is None else setting
    delta = getattr(args, "delta_delivery", None)
    if len(profiles) > 1:
        return context_delivery_activation(setting, delta_delivery=delta)
    return context_delivery_activation(setting, runtime_profile=profiles[0] if profiles else None,
        scheduler_execution_context=fields if any(fields.values()) else None,
        benchmark_mode=os.environ.get("LOOPX_EXECUTION_MODE")
            if os.environ.get("LOOPX_CONTEXT_DELIVERY") == "on" else None,
        codex_machine_preference=codex_machine_preference, delta_delivery=delta)


def context_delivery_activation(setting: str, *, runtime_profile: str | None = None,
                                scheduler_execution_context: dict[str, Any] | None = None,
                                benchmark_mode: str | None = None,
                                codex_machine_preference: bool = False,
                                delta_delivery: str | None = None) -> dict[str, Any]:
    from ..scheduler.execution_context import (
        ExecutionMode, HostSurface, SchedulerOwner, resolve_scheduler_execution_context,
        scheduler_execution_context_for_runtime_profile,
    )

    if setting not in CONTEXT_DELIVERY_SETTINGS:
        raise ValueError("context-delivery must be off, on or auto")
    if delta_delivery is not None and delta_delivery not in DELTA_DELIVERY_SETTINGS:
        raise ValueError("delta-delivery must be off or auto")
    scenario = None
    captured_file_host = None
    # A lone legacy off is raw. An explicit pair can qualify Delta on the
    # full document without opting into progressive presentation.
    if delta_delivery == "auto" or (delta_delivery is None and setting != "off"):
        # Conflicting declarations cannot activate transport. The scheduler
        # owner still validates execution; this adapter does not repair it.
        if runtime_profile is not None and scheduler_execution_context is not None:
            resolution = resolve_scheduler_execution_context(None)
        elif runtime_profile is not None:
            resolution = scheduler_execution_context_for_runtime_profile(runtime_profile)
        else:
            resolution = resolve_scheduler_execution_context(scheduler_execution_context)
        context = resolution.context if resolution.ok else None
        if context is not None:
            # An inherited Codex preference cannot activate other hosts.
            if codex_machine_preference and context.host_surface in {
                HostSurface.ARK_MANAGED_AGENT, HostSurface.TRAE_APP, HostSurface.ANTIGRAVITY_APP,
                HostSurface.CLAUDE_CODE, HostSurface.KUNLUNCODE, HostSurface.KIRO_CLI,
                HostSurface.LOCAL_SCHEDULER,
            }:
                context = None
            if (context is not None and context.host_surface is HostSurface.CODEX_APP
                    and context.scheduler_owner is SchedulerOwner.HOST_AUTOMATION
                    and context.execution_mode is ExecutionMode.HOSTED_AUTOMATION):
                scenario = "codex_app_heartbeat"
            elif (context is not None and context.host_surface is HostSurface.CODEX_APP_SSH
                    and context.scheduler_owner is SchedulerOwner.AGENT_CLI_LOOP
                    and context.execution_mode is ExecutionMode.INTERACTIVE):
                scenario = "codex_app_ssh_goal"
            elif (context is not None and context.host_surface is HostSurface.GENERIC_CLI
                    and context.scheduler_owner is SchedulerOwner.AGENT_CLI_LOOP
                    and context.execution_mode is ExecutionMode.INTERACTIVE
                    and benchmark_mode == "heartbeat"):
                scenario = "codex_benchmark_heartbeat"
            elif (context is not None and context.scheduler_owner is SchedulerOwner.HOST_AUTOMATION
                    and context.execution_mode is ExecutionMode.HOSTED_AUTOMATION and setting == "on"):
                from ...hosts.capabilities import builtin_captured_file_host

                captured_file_host = builtin_captured_file_host(context.host_surface.value)
                if captured_file_host is not None:
                    scenario = context.host_surface.value
        if scenario is None and setting == "on":
            raise ValueError(
                "--context-delivery on requires a supported declared run mode: "
                "Codex App heartbeat (--codex-app or --runtime-profile codex_app_heartbeat), "
                "Codex App SSH Goal (--runtime-profile codex_app_ssh_goal), "
                "the Codex benchmark heartbeat worker, or Antigravity App (--antigravity_app). "
                "Missing, contradictory or unsupported "
                "declarations are rejected; use --context-delivery off for ordinary full delivery."
            )
    return {"requested": setting, "enabled": scenario is not None, "scenario": scenario,
        "progressive_enabled": setting != "off", "delta_delivery": "auto" if scenario else "off",
        "reason": "supported_declared_run_mode" if scenario else "progressive_only" if setting != "off" else "disabled",
        "supported_scenarios": list(CONTEXT_DELIVERY_SCENARIOS) + ([scenario] if captured_file_host else []),
        **({"captured_file_host": captured_file_host} if captured_file_host is not None else {})}


def _read(path: Path, *, private: bool = True) -> dict[str, Any]:
    from ..effect_runtime import MAX_REQUEST_BYTES

    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or (private and info.st_mode & 0o077) or info.st_size > MAX_REQUEST_BYTES):
            raise ValueError("context transport needs a bounded private regular file")
        raw = stream.read(info.st_size + 1)
    if len(raw) != info.st_size:
        raise ValueError("context transport file is too large")
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise ValueError("context transport file must contain an object")
    return result


def _validate_context_identifier(value: object, *, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("context configuration requires exact goal-id and agent-id")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise ValueError(f"{label} contains invalid control characters")
    if value != value.strip():
        raise ValueError(f"{label} must not have leading or trailing whitespace")
    return value


def _private_root(directory: str) -> Path:
    if not isinstance(directory, str) or not directory.strip():
        raise ValueError("context directory must be a non-empty path")
    if "\x00" in directory:
        raise ValueError("context directory contains an invalid NUL byte")
    try:
        expanded = Path(directory).expanduser()
    except RuntimeError as exc:
        raise ValueError("context directory home path could not be expanded") from exc
    try:
        root = expanded.absolute()
        root = root.parent.resolve(strict=True) / root.name
        info = root.lstat()
    except OSError as exc:
        raise ValueError(
            "context directory must already exist, be private and belong to this user"
        ) from exc
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("context directory must already exist, be private and belong to this user")
    return root


def codex_context_directory(*, directory: str | None = None, root: str | None = None,
                            session: str | None = None, create: bool = False) -> str | None:
    """Namespace shared host configuration without sharing session journals.

    A native session id selects a directory, never supplies a filesystem path
    or proves retained context. Read-only recovery must not create directories.
    """
    if directory is not None and root is not None:
        raise ValueError("choose codex-context-dir or codex-context-root")
    if root is None:
        if directory is not None:
            if not isinstance(directory, str) or not directory.strip():
                raise ValueError("context directory must be a non-empty path")
            if "\x00" in directory:
                raise ValueError("context directory contains an invalid NUL byte")
        return directory
    parent = _private_root(root)
    session = session if session is not None else os.environ.get("CODEX_THREAD_ID")
    if not isinstance(session, str) or not session:
        raise NativeContextSessionUnavailable("native session context requires CODEX_THREAD_ID or a native hook session")
    return _session_context_directory(parent, session, create=create)


def _session_context_directory(root: Path, key: str, *, create: bool) -> str:
    import hashlib

    child = root / hashlib.sha256(key.encode()).hexdigest()
    if create:
        child.mkdir(mode=0o700, exist_ok=True)
    return str(_private_root(str(child)))


def captured_file_context_directory(root: Path, *, host: str, session: str,
                                    goal_id: str, agent_id: str) -> str:
    """A private cursor for one host, conversation, and work lane."""
    key = json.dumps([host, session, goal_id, agent_id], separators=(",", ":"))
    return _session_context_directory(_private_root(str(root)), key, create=True)


@contextmanager
def _locked(directory: str) -> Iterator[Path]:
    if os.name != "posix":
        raise ValueError("native context continuity is unavailable on this platform")
    import fcntl

    root = _private_root(directory)
    fd = os.open(root / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "r+", encoding="utf-8") as lock:
        if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
            raise ValueError("context lock is not a regular file")
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield root
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _state(root: Path) -> dict[str, Any]:
    try:
        return _read(root / "session.json")
    except FileNotFoundError:
        return {}


def _save(root: Path, state: dict[str, Any]) -> None:
    if isinstance(prepared := state.get("host_execution_preparation"), dict):
        prepared.pop("settlement_observed", None)  # Retire the old display journal field on its next save.
        prepared.pop("ready_read_observed", None)  # Old observations did not identify the delivered section.
    write_decision_capture(root / "session.json", state, publish=os.replace)


def _write_native_claim_source(root: Path, session: str | None, digest: str) -> None:
    # Only a live guard records its process workdir. Projecting a saved
    # capture, including from another checkout, cannot select it again.
    write_decision_capture(root / "claim-source.json", {
        "session_id": session, "sha256": digest, "workspace": native_preparation_workspace(Path.cwd()),
    }, publish=os.replace)


def record_native_claim_source(
    payload: Mapping[str, Any], digest: str, *, directory: str | None, context_root: str | None,
) -> None:
    """Remember the live guard's latest eligible capture outside its JSON."""
    preparation = compact_execution_preparation_request(payload)
    session = os.environ.get("CODEX_THREAD_ID") or None
    if not preparation or not preparation.get("turn_instance_id") or (not session and directory is None):
        return
    location = codex_context_directory(directory=directory, root=context_root, session=session, create=True)
    if location is None:
        return
    with _locked(location) as root:
        active_session = _state(root).get("session_id")
        if session and active_session not in (None, session):
            return
        # A caller outside the Host can explicitly select its private directory.
        # The journal identifies that session even without an ambient thread ID.
        _write_native_claim_source(root, session or active_session, digest)


def _original_native_claim_source(
    root: Path, session: str, digest: object, *, bind_unattached: bool = False,
) -> dict[str, Any] | None:
    if not isinstance(digest, str):
        return None
    try:
        path = root / "claim-source.json"
        saved = _read(path)
    except (OSError, ValueError):
        return None
    bound: dict[str, Any] = {"session_id": session, "sha256": digest}
    if "workspace" in saved:
        bound["workspace"] = saved["workspace"]
    if bind_unattached and saved == {**bound, "session_id": None}:
        # Adopt a guard captured before startup, retaining its actual workdir.
        write_decision_capture(path, bound, publish=os.replace)
        return bound
    return bound if saved == bound else None


def read_codex_context_reference(directory: str, *, goal_id: str | None, agent_id: str | None) -> tuple[str, str]:
    """Select an original capture after a lost hook; never assert retention.

    The journal is atomically replaced, so this read needs no lock or write.
    Later pages use the returned explicit path/digest, not a moving selector.
    """
    state = _state(_private_root(directory))
    session = os.environ.get("CODEX_THREAD_ID")
    if (not session or state.get("session_id") != session
            or not isinstance(state.get("cwd"), str) or not state["cwd"]):
        raise ValueError("original capture lookup requires the same native session and workspace")
    recovery = state.get("recovery")
    if (not goal_id or not agent_id or not isinstance(recovery, dict)
            or recovery.get("goal_id") != goal_id or recovery.get("agent_id") != agent_id):
        raise ValueError("no original capture for this Goal/Agent; use its explicit capture reference")
    path, digest = recovery.get("path"), recovery.get("sha256")
    if not isinstance(path, str) or not isinstance(digest, str):
        raise ValueError("original capture reference is incomplete")
    return path, digest


def write_codex_context_retry_reference(directory: str, path: Path, digest: str, reader_argv: list[str]) -> Path:
    """Shorten a verified recovery route without changing the session journal."""
    from .decision_capture import decision_capture_sha256, write_context_read_reference

    root = _private_root(directory)
    identity = decision_capture_sha256({"path": str(path), "sha256": digest, "reader_argv": reader_argv})
    return write_context_read_reference(path, digest, reader_argv=reader_argv,
        reference_file=root / f"read-{identity[:16]}.reader.json")


@dataclass(frozen=True, slots=True)
class NativeInboxReadScope:
    turn_instance_id: str | None = None
    summarize_assessed_requests: bool = False


def native_inbox_read_scope(
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str,
    agent_id: str,
    requested_turn_id: str | None,
    context_directory: str | None = None,
    context_root: str | None = None,
) -> NativeInboxReadScope | None:
    """Qualify the Inbox read against its current Codex App receipt."""
    session = os.environ.get("CODEX_THREAD_ID")
    if not session or os.environ.get("LOOPX_CONTEXT_DELIVERY") == "off" or not private_capture_supported():
        return None

    from ...thread_agent_binding import resolve_registry_thread_agent_binding
    from ..effect_program import SettlementBindingKind, SettlementIdentity
    from ..quota.effective_action import EffectiveAction
    from ..quota.execution_preparation import active_task_lease_matches_prepared_receipt
    from ..quota.settlement import read_heartbeat_settlement

    if context_directory is None and context_root is None:
        context_root = str(runtime_root / "context-delivery")
    try:
        directory = codex_context_directory(directory=context_directory, root=context_root, session=session)
        if directory is None:
            return None
        state = _state(_private_root(directory))
        recovery = state.get("recovery")
        if (
            state.get("session_id") != session
            or not isinstance(recovery, dict)
            or recovery.get("goal_id") != goal_id
            or recovery.get("agent_id") != agent_id
        ):
            return None
        _, _, guard = read_context_capture_file(recovery["path"], recovery["sha256"], private=True)
        receipt = guard.get("heartbeat_receipt")
        if (
            guard.get("registry") != str(registry_path)
            or guard.get("runtime_root") != str(runtime_root)
            or guard.get("goal_id") != goal_id
            or not isinstance(receipt, dict)
        ):
            return None
        turn_id = receipt.get("turn_instance_id")
        if not isinstance(turn_id, str) or not turn_id:
            return None
        if requested_turn_id is not None and requested_turn_id != turn_id:
            return None
        replan_identity = None
        todo_id = None
        if guard.get("normal_delivery_allowed") is True:
            preparation = guard.get("execution_preparation")
            if (
                not isinstance(preparation, dict)
                or preparation.get("agent_id") != agent_id
                or preparation.get("state") != "ready"
            ):
                return None
            todo_id = preparation.get("todo_id")
            if not isinstance(todo_id, str) or not todo_id:
                return None
        elif (
            requested_turn_id == turn_id
            and guard.get("normal_delivery_allowed") is False
            and guard.get("should_run") is True
            and guard.get("effective_action") == EffectiveAction.AUTONOMOUS_REPLAN_REQUIRED.value
            and receipt.get("native_inbox_directory_bound") is True
        ):
            replan_identity = SettlementIdentity.from_runtime_payload(receipt.get("settlement_identity"))
            if (
                replan_identity.binding_kind is not SettlementBindingKind.AUTONOMOUS_REPLAN
                or (replan_identity.goal_id, replan_identity.agent_id, replan_identity.turn_instance_id)
                != (goal_id, agent_id, turn_id)
                or replan_identity.replan_obligation_id != receipt.get("semantic_replan_obligation_id")
            ):
                return None
        else:
            return None
        binding = resolve_registry_thread_agent_binding(
            registry_path=registry_path, host_surface="codex-app", thread_id=session,
        )
        if (binding.get("status"), binding.get("goal_id"), binding.get("agent_id")) != (
            "bound", goal_id, agent_id,
        ):
            return None
        cwd = Path.cwd()
        directory_observation = native_preparation_workspace(cwd)
        readback = read_heartbeat_settlement(
            runtime_root, registry_path=registry_path, goal_id=goal_id, agent_id=agent_id,
            todo_id=todo_id, turn_instance_id=turn_id, include_record_bodies=False,
            replan_obligation_id=replan_identity.replan_obligation_id if replan_identity else None,
            inbox_observed_directory_sha256=native_workspace_digest(directory_observation),
        )
        if (
            readback is None
            or (readback.progress or {}).get("state") != "writeback_required"
            or (readback.heartbeat_receipt or {}).get("event_id") != receipt.get("event_id")
        ):
            return None
        if replan_identity is not None:
            current_identity = readback.identity.value
            if (
                readback.native_inbox_directory_matches is not True
                or current_identity is None
                or current_identity.as_dict() != replan_identity.as_dict()
            ):
                return None
            return NativeInboxReadScope(summarize_assessed_requests=True)
        if (
            readback.native_inbox_directory_matches is False
            or (readback.native_inbox_directory_matches is None and recovery.get("inbox_workspace") != directory_observation)
        ):
            return None
        if (readback.prepared_lease_required or readback.prepared_lease is not None) and not (
            active_task_lease_matches_prepared_receipt(
                runtime_root=runtime_root, goal_id=goal_id, todo_id=todo_id,
                agent_id=agent_id, prepared_lease=readback.prepared_lease, workspace_path=cwd,
            )
        ):
            return None
    except (KeyError, OSError, RuntimeError, TypeError, ValueError):
        return None
    return NativeInboxReadScope(turn_instance_id=turn_id)


def _context_continuation_instructions(command: str) -> str:
    """Separate transport continuity from the lifetime of the admitted work.

    Losing a delta baseline says nothing about which facts the working brief
    preserved. Do not turn every compaction into another full-input loop.
    """
    return (
        "A new work Turn needs its current guard and the facts its work depends on; never prefetch an old packet to seed a delta. "
        "Compaction or a failed hook starts a new baseline epoch for the next work Turn; it does not invalidate the existing Turn or its saved recovery files. "
        "Continue from its working brief, preserving Goal, requirements/stops and original task/capture/settlement identity. "
        "Do not replay read context or rerun admission solely because the baseline was invalidated. "
        "Read missing necessary facts from this same capture with: " + command + " --select '<pointer>'. "
        "Replace the placeholder with a required pointer; full-file traversal is not a prerequisite. "
        "Finish an interrupted selected section only if the next decision needs it; do not claim unread content was read. "
        "Never repeat completed effects or settlement. If the original reference is lost, repair it first; "
        "independently authorized work can continue. A brief or recovery grants no new authority/freshness, "
        "delta baseline or retention proof. "
    )


def codex_context_recovery_instructions(directory: str, *, goal_id: str, agent_id: str,
                                         cli_argv: list[str], session_root: bool = False,
                                         page_output_bytes: int = NATIVE_CONTEXT_PAGE_OUTPUT_BYTES) -> str:
    """Host-owned persistent instructions, independent of event-hook delivery."""
    import shlex

    command = shlex.join([*cli_argv, "--format", "json", "quota", "context-read",
        "--codex-context-root" if session_root else "--codex-context-dir", directory,
        "--goal-id", goal_id, "--agent-id", agent_id, "--page-bytes", str(max(NATIVE_CONTEXT_PAGE_BYTES, page_output_bytes)),
        "--max-page-output-bytes", str(page_output_bytes)])
    return (
        _context_continuation_instructions(command) +
        CONTEXT_CAPTURE_NAVIGATION_GUIDANCE + CONTEXT_CAPTURE_CODE_MODE_GUIDANCE +
        ("The generated native configuration supports 64000-byte context-read outputs and a 20000-token history limit. "
         + NATIVE_CONTEXT_OUTPUT_GUIDANCE +
         "Read one continuation per tool call. "
         if page_output_bytes == NATIVE_CONTEXT_LARGE_OUTPUT_BYTES else "") +
        "For code-mode reads, size batches against both direct-result and retained-history output limits; "
        "max_output_tokens alone does not establish the latter. Read one output at a time with "
        "--max-page-output-bytes when the effective history limit is unknown; for legacy default pages, "
        "start with at most two. With a known sufficient limit, larger batches can reduce "
        "round trips; emit each stdout separately and check complete model-visible bytes. This advice "
        "grants no authority to change host limits or treat complete runtime output as retention proof."
    )


def codex_context_configuration(directory: str, *, goal_id: str, agent_id: str,
                                 cli_argv: list[str], scenario: str, session_root: bool = False,
                                 inherit_machine: bool = False, progressive_enabled: bool = True) -> dict[str, Any]:
    """Native configuration data shared by the worker and CLI setup journey.

    This renders no trust hashes and writes no host configuration. The native
    host remains responsible for reviewing/trusting the exact discovered hook.
    Authentication, endpoints, providers and connection modes remain native.
    """
    import shlex
    from ...paths import validate_goal_id_path_segment

    if scenario not in CONTEXT_DELIVERY_SCENARIOS:
        raise ValueError("unsupported native context configuration scenario")
    goal_id = validate_goal_id_path_segment(
        _validate_context_identifier(goal_id, label="goal_id")
    )
    agent_id = _validate_context_identifier(agent_id, label="agent_id")
    directory = str(_private_root(directory))
    option = "--codex-context-root" if session_root else "--codex-context-dir"
    activation_args = ["--context-delivery", "on"] if progressive_enabled else [
        "--context-delivery", "off", "--delta-delivery", "auto"]
    handler = {"type": "command", "command": shlex.join([
        *cli_argv, "--format", "json", "quota", "context-hook",
        *([] if inherit_machine else activation_args),
        *(["--codex-app"] if scenario == "codex_app_heartbeat" else
          ["--runtime-profile", "codex_app_ssh_goal" if scenario == "codex_app_ssh_goal" else "generic_cli"]),
        option, directory]), "timeout": 10}
    config_overrides = {
        "tool_output_token_limit": NATIVE_CONTEXT_HISTORY_TOKENS,
        "shell_environment_policy.set." + NATIVE_CONTEXT_OUTPUT_ENV: str(NATIVE_CONTEXT_LARGE_OUTPUT_BYTES),
    }
    # The App shell sandbox can deny even loopback TCP. Use the existing local
    # pipe transport for POSIX App shell calls without opening sandbox networking.
    if scenario == "codex_app_heartbeat" and os.name == "posix":
        config_overrides[NATIVE_CONTEXT_STDIO_CONFIG_KEY] = "stdio"
    # Native Interrupt handlers have a 3s ceiling. Declare the effective value
    # rather than letting discovery silently clamp a different configuration.
    return {"config_overrides": config_overrides,
        "hooks": {event: [{**({"matcher": "^Bash$"} if event == "PostToolUse" else {}),
                              "hooks": [{**handler, "timeout": 3} if event == "Interrupt" else handler]}]
                      for event in CONTEXT_LIFECYCLE_HOOKS},
        "developer_instructions": codex_context_recovery_instructions(directory, goal_id=goal_id,
            agent_id=agent_id, cli_argv=cli_argv, session_root=session_root,
            page_output_bytes=NATIVE_CONTEXT_LARGE_OUTPUT_BYTES)}


def codex_context_hook(directory: str | None, event: dict[str, Any]) -> dict[str, Any]:
    """Native IO around the shared typed lifecycle owner, without input tracing.

    PostToolUse supplies completed reader pages. Assuming their normal delivery
    is intentional; an unseen downstream loss or missed hook can escape detection.
    Known invalidation/IO failures cannot leave a usable stale baseline.
    """
    from ..quota.turn_envelope import update_native_context_lifecycle
    from ..effect_runtime import (
        EffectRuntimeRemoteError, EffectRuntimeStartupError, effect_runtime_request_scope,
    )
    from .codex_context_history import (
        checkpoint_native_read, checkpoint_native_selection, native_resume_sections, native_resume_verified,
        observe_completed_native_reread, observe_native_read,
    )

    from .semantic_unit_hook import run_locked_semantic_unit_hook, semantic_unit_event_active

    if directory is None:
        return {}
    name, session = event.get("hook_event_name"), event.get("session_id")
    if not isinstance(session, str) or not session:
        return {}
    if not native_context_event_eligible(event):
        return {}  # no parent recovery reference may escape to a subagent
    pages = _context_pages(event.get("tool_response")) if name == "PostToolUse" else []
    raw_pages = pages
    if name == "PostToolUse" and not pages and not semantic_unit_event_active(event):
        return {}  # ordinary tool use neither invalidates nor rewrites the journal
    state: dict[str, Any] = {}
    recovery = None
    semantic_unit_output: dict[str, Any] | None = None
    with effect_runtime_request_scope():
        try:
            with _locked(directory) as root:
                try:
                    state = _state(root)
                    read_state = state
                    same_session = state.get("session_id") == session
                    same = same_session and state.get("cwd") == event.get("cwd")
                    full_pages: list[dict[str, Any]] = []
                    if same:
                        recovery = state.get("recovery")
                        if name == "PostToolUse":
                            pages = _verified_context_pages(state, pages, event=event)
                            full_pages = [page for page in pages if "read_sections" not in page
                                          and page.get("schema_version") != "heartbeat_agent_input_v1"]
                            read_state = observe_native_read(state, event, full_pages)
                    elif same_session and name == "PostToolUse":
                        # Tool workdirs are not host lifecycle transitions. Keep
                        # only byte-verified selections from the current capture.
                        pages = _verified_context_pages(state, pages, selected_only=True)
                        if not pages or not isinstance(event.get("cwd"), str) or not event["cwd"]:
                            return {}
                    resume_verified = name == "SessionStart" and native_resume_verified(state, event)
                    updated = update_native_context_lifecycle(read_state, event,
                        new_epoch=uuid.uuid4().hex, pages=pages, pages_verified=True,
                        resume_verified=resume_verified,
                        resume_sections=native_resume_sections(state, event) if name == "SessionStart" and not resume_verified else None)
                    if name == "PostToolUse" and same:
                        checkpoint_native_read(read_state, updated, event, full_pages)
                        observe_completed_native_reread(read_state, updated, event, full_pages)
                        checkpoint_native_selection(state, updated, event, raw_pages, pages)
                        _mark_ready_capture_presented(updated, pages)
                    if updated != state:
                        _save(root, updated)
                    before_semantic_state = (
                        updated.get("semantic_unit_anchors"),
                        updated.get("semantic_unit_folds"),
                        updated.get("compaction_fold_handoff"),
                    )
                    semantic_unit_output = run_locked_semantic_unit_hook(
                        hook_name=name, session=session,
                        state=state, updated=updated, event=event,
                    )
                    if (
                        updated.get("semantic_unit_anchors"),
                        updated.get("semantic_unit_folds"),
                        updated.get("compaction_fold_handoff"),
                    ) != before_semantic_state:
                        _save(root, updated)
                    saved = updated.get("recovery")
                    current_file_epoch = (isinstance(saved, dict)
                        and saved.get("continuity_basis") == "captured_file"
                        and isinstance(saved.get("target"), dict)
                        and saved["target"].get("context_epoch") == updated.get("context_epoch"))
                    recovery_needed = same and not updated.get("candidate") and not current_file_epoch
                except (OSError, ValueError, TypeError, RecursionError, EffectRuntimeRemoteError, EffectRuntimeStartupError):
                    # A transient read/reduction failure can miss invalidation just
                    # as a failed write can. While holding the same lock, retire
                    # this journal before IO recovery can revive its old candidate.
                    # Immutable full captures and explicit references stay intact.
                    _discard_recovery(root)
                    raise
        except (OSError, ValueError, TypeError, RecursionError, EffectRuntimeRemoteError, EffectRuntimeStartupError):
            recovery_needed = True
        return _resolve_codex_context_hook_output(
            directory=directory, name=name, state=state, event=event,
            recovery=recovery, recovery_needed=recovery_needed,
            semantic_unit_output=semantic_unit_output,
        )


def _mark_ready_capture_presented(updated: dict[str, Any], pages: list[dict[str, Any]]) -> None:
    previous = updated.get("host_execution_preparation")
    ready = previous.get("ready_capture") if isinstance(previous, dict) else None
    ready_digest = ready.get("sha256") if isinstance(ready, dict) else None
    if not isinstance(previous, dict) or not isinstance(ready_digest, str) or previous.get("retired_context_readback"):
        return
    consumed = updated.get("consumed_pointers")
    for page in pages:
        if page.get("ok") is not True or ready_digest not in (page.get("sha256"), page.get("source_sha256")):
            continue
        if _ready_preparation_page_confirmed(page, consumed):
            updated["host_execution_preparation"] = {**previous, "ready_presented_sha256": ready_digest}
            return


def _ready_preparation_page_confirmed(page: Mapping[str, Any], consumed: Any) -> bool:
    sections = page.get("read_sections")
    if sections is None:
        return True  # Preserve the verified original-view reader behavior.
    if not isinstance(sections, Mapping) or not isinstance(consumed, Mapping):
        return False
    readiness = (
        "/execution_preparation",
        "/interaction_contract/agent_channel/execution_preparation",
        "/interaction_contract/cli_channel/execution_preparation",
        "/heartbeat_receipt/settlement_identity",
        "/interaction_contract/cli_channel/settlement_plan/identity",
    )
    # The lifecycle reducer records consumed sections only after all bytes of
    # the selected view have been observed. A different section of the same
    # capture or a partial readiness selection cannot retire the recovery tip.
    return any(
        isinstance(proof, str) and consumed.get(pointer) == proof
        and any(path == pointer or path.startswith(pointer + "/") for path in readiness)
        for pointer, proof in sections.items()
    )


def _resolve_codex_context_hook_output(
    *,
    directory: str,
    name: Any,
    state: Mapping[str, Any],
    event: Mapping[str, Any],
    recovery: Any,
    recovery_needed: bool,
    semantic_unit_output: dict[str, Any] | None,
) -> dict[str, Any]:
    from ..effect_runtime import EffectRuntimeRejected
    from .epoch_prefetch import resolve_codex_context_epoch_prefetch_hook, resolve_codex_context_quiet_turn_hook
    from .semantic_unit_hook import merge_semantic_unit_hook_output

    if name == "SessionStart" and recovery_needed and isinstance(recovery, dict) and recovery.get("command"):
        continuation_text = _context_continuation_instructions(recovery["command"])
        raw_recovery_text = (
            "LoopX model-context baseline invalidated. Saved files remain available. "
            + continuation_text
            + CONTEXT_CAPTURE_SELECTION_GUIDANCE
            + NATIVE_CONTEXT_OUTPUT_GUIDANCE
            + "If you choose to read an entire file: " + CONTEXT_CAPTURE_PAGE_GUIDANCE
        )
        try:
            prefetch_hook = resolve_codex_context_epoch_prefetch_hook(
                directory=directory,
                hook_name=name,
                state=state,
                event=event,
                recovery=recovery,
                lock_ctx=_locked,
                read_state_fn=_state,
                save_state_fn=_save,
                continuation_text=continuation_text,
                raw_recovery_text=raw_recovery_text,
            )
        except EffectRuntimeRejected:
            # An invalid optional prefetch must leave raw recovery reachable.
            prefetch_hook = None
        if prefetch_hook is not None:
            return merge_semantic_unit_hook_output(prefetch_hook, semantic_unit_output)
        fallback_out = {"hookSpecificOutput": {"hookEventName": name, "additionalContext": raw_recovery_text}}
        return merge_semantic_unit_hook_output(fallback_out, semantic_unit_output)
    if semantic_unit_output is not None:
        return semantic_unit_output
    quiet_hook = resolve_codex_context_quiet_turn_hook(
        hook_name=name, state=state, event=event, recovery=recovery, root_dir=_private_root(directory),
    )
    return quiet_hook if quiet_hook is not None else {}


def _preparation_readback(action: dict[str, Any], previous: dict[str, Any], *,
                          event_name: str) -> dict[str, Any] | None:
    ready = previous.get("ready_capture")
    shown = previous.get("ready_presented_sha256")
    if event_name != "SessionStart" and isinstance(shown, str) and isinstance(ready, dict) and shown == ready.get("sha256"):
        return None
    readback = {**action, "readback_only": True}
    if isinstance(previous.get("claim_operation_id"), str) and previous["claim_operation_id"]:
        readback["claim_operation_id"] = previous["claim_operation_id"]
    if isinstance(ready, dict):
        readback["ready_capture"] = dict(ready)
    return readback


def _restore_legacy_preparation_capabilities(
    action: dict[str, Any], source: object,
) -> dict[str, Any]:
    if "runtime_available_capabilities" in action or "ready_capture" in action:
        return action
    # Older journals omitted the capability inputs. The private full capture
    # retains them even when the active recovery view has been projected.
    if isinstance(source, dict):
        try:
            _, _, payload = read_context_capture_file(source["path"], source["sha256"], private=True)
            identity = payload.get("agent_identity")
            original = (
                compact_execution_preparation_request(payload)
                if isinstance(identity, dict) and isinstance(identity.get("runtime_available_capabilities"), list)
                else None
            )
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            original = None
        if original and all(original.get(key) == action.get(key) for key in (
            "goal_id", "agent_id", "todo_id", "turn_instance_id", "authority_route",
        )):
            return {
                **action,
                "runtime_available_capabilities": original["runtime_available_capabilities"],
                **(
                    {"caller_guidance": original["caller_guidance"]}
                    if "caller_guidance" not in action and "caller_guidance" in original
                    else {}
                ),
            }
    return {**action, "readback_only": True, "runtime_capability_capture_unavailable": True}


def _retired_preparation_readback(root: Path, state: dict[str, Any], *,
                                  session: str, event_name: str,
                                  readback_for: str | None) -> dict[str, Any] | None:
    previous = state.get("host_execution_preparation")
    if not isinstance(previous, dict) or previous.get("state") != "ready":
        return None
    action = previous.get("retired_context_readback")
    source = previous.get("source_sha256")
    claim_source = previous.get("claim_source_sha256")
    if (not isinstance(action, dict) or (readback_for is not None and readback_for != source)
            or not _original_native_claim_source(root, session, claim_source)):
        return None
    return _preparation_readback({**action, "source_sha256": source,
        "claim_source_sha256": claim_source}, previous, event_name=event_name)


def native_execution_preparation_request(
    directory: str | None, event: dict[str, Any], *, readback_for: str | None = None,
) -> dict[str, Any] | None:
    """Reserve one automatic try or surface readback for the same source."""

    if (directory is None or not native_context_event_eligible(event)
            or event.get("hook_event_name") not in {"SessionStart", "PostToolUse"}):
        return None
    session, cwd = event.get("session_id"), event.get("cwd")
    if not isinstance(session, str) or not session or not isinstance(cwd, str) or not cwd:
        return None
    try:
        with _locked(directory) as root:
            state = _state(root)
            if state.get("session_id") != session or state.get("cwd") != cwd:
                return None
            recovery = state.get("recovery")
            if not isinstance(recovery, dict):
                return _retired_preparation_readback(root, state, session=session,
                    event_name=event["hook_event_name"], readback_for=readback_for)
            request = recovery.get("execution_preparation")
            source_sha256 = recovery.get("sha256")
            if (not isinstance(request, dict) or not isinstance(source_sha256, str)
                    or BARE_SHA256_PATTERN.fullmatch(source_sha256) is None):
                return None
            if readback_for is not None and readback_for != source_sha256:
                return None
            action = {**request, "source_sha256": source_sha256}
            action.pop("claim_workspace", None)  # Only the live guard marker supplies the workdir.
            claim_source_sha256 = action.get("claim_source_sha256")
            marker = _original_native_claim_source(root, session, claim_source_sha256)
            if marker is None:
                action.pop("claim_source_sha256", None)
                if readback_for is not None:
                    return None
                return action
            if "workspace" in marker:
                action["claim_workspace"] = marker["workspace"]
            previous = state.get("host_execution_preparation")
            if isinstance(previous, dict) and (
                previous.get("source_sha256") == source_sha256
                or (
                    isinstance(claim_source_sha256, str)
                    and previous.get("claim_source_sha256") == claim_source_sha256
                )
            ):
                if previous.get("state") == "rejected":
                    return None
                if previous.get("state") in {"attempted", "ready"}:
                    readback = _preparation_readback(action, previous, event_name=event["hook_event_name"])
                    if readback is None:
                        return None
                    return _restore_legacy_preparation_capabilities(readback, state.get("source_recovery"))
            if readback_for is not None:
                return None
            if request.get("turn_instance_id"):
                action = _restore_legacy_preparation_capabilities(action, state.get("source_recovery"))
                if action.get("readback_only"):
                    return action
                # Commit the reservation before the ordinary claim can run.
                # An interrupted Hook may have committed the claim; only the
                # exact provider receipt and current lease answer that question.
                state["host_execution_preparation"] = {
                    "source_sha256": source_sha256,
                    "journal_directory": native_preparation_workspace(root),
                    **(
                        {"claim_source_sha256": claim_source_sha256}
                        if isinstance(claim_source_sha256, str)
                        else {}
                    ),
                    "state": "attempted",
                    "todo_id": request.get("todo_id"),
                    "turn_instance_id": request.get("turn_instance_id"),
                }
                _save(root, state)
            return action
    except (OSError, ValueError, TypeError, RecursionError):
        return None


def record_native_execution_preparation(
    directory: str | None,
    event: dict[str, Any],
    *,
    source_sha256: str,
    receipt: Mapping[str, Any] | None,
    claim_rejected: bool = False,
) -> None:
    """Publish readiness, or retire a refused claim, for the same saved source."""

    if (directory is None or not native_context_event_eligible(event)
            or (receipt is not None and receipt.get("event") != "host_execution_prepared")):
        return
    with _locked(directory) as root:
        state = _state(root)
        recovery = state.get("recovery")
        if (
            state.get("session_id") != event.get("session_id")
            or state.get("cwd") != event.get("cwd")
            or not isinstance(recovery, dict)
            or recovery.get("sha256") != source_sha256
        ):
            raise ValueError("execution-preparation source moved before receipt publication")
        previous = state.get("host_execution_preparation")
        journal_directory = (previous.get("journal_directory")
            if isinstance(previous, dict) and previous.get("source_sha256") == source_sha256 else None)
        if journal_directory is not None and native_preparation_workspace(root) != journal_directory:
            raise ValueError("execution-preparation journal moved before receipt publication")
        if receipt is None:
            if (claim_rejected and isinstance(previous, dict) and previous.get("source_sha256") == source_sha256
                    and previous.get("state") == "attempted"):
                previous["state"] = "rejected"
            recovery.pop("execution_preparation", None)
            try:
                _save(root, state)
            except (OSError, ValueError, TypeError, RecursionError):
                # Keep the saved capture available without retaining an
                # apparent claim attempt when the retirement cannot be saved.
                _discard_recovery(root)
            return
        request = recovery.get("execution_preparation")
        claim_source_sha256 = request.get("claim_source_sha256") if isinstance(request, dict) else None
        ready_capture = None
        capture_path = receipt.get("capture_path")
        capture_sha256 = receipt.get("capture_sha256")
        if (
            isinstance(capture_path, str)
            and capture_path
            and isinstance(capture_sha256, str)
            and BARE_SHA256_PATTERN.fullmatch(capture_sha256) is not None
        ):
            ready_capture = {"path": capture_path, "sha256": capture_sha256}
        state["host_execution_preparation"] = {
            "source_sha256": source_sha256,
            **({"journal_directory": journal_directory} if journal_directory is not None else {}),
            **(
                {"claim_source_sha256": claim_source_sha256}
                if isinstance(claim_source_sha256, str)
                else {}
            ),
            "state": "ready",
            "todo_id": receipt.get("todo_id"),
            **(
                {"turn_instance_id": receipt["turn_instance_id"]}
                if receipt.get("turn_instance_id")
                else {}
            ),
            **(
                {"claim_operation_id": receipt["claim_operation_id"]}
                if isinstance(receipt.get("claim_operation_id"), str) and receipt["claim_operation_id"]
                else {}
            ),
            **({"ready_capture": ready_capture} if ready_capture is not None else {}),
        }
        _save(root, state)


def _context_pages(value: object) -> list[dict[str, Any]]:
    """Decode native shell/MCP JSON records; never classify arbitrary prose.

    Incomplete JSON has no successful page. The pending delivery stays pending.
    Enclosing tool failures override embedded successful reader pages.
    Native output truncation that is not reported here remains an assumption gap.
    """
    if isinstance(value, str):
        source_text = value
        try:
            value = json.loads(source_text)
        except ValueError:
            # CLI stdout is one complete JSON record per line. Other commands
            # may precede/follow it in the same shell result; do not search for
            # embedded JSON substrings or accept an incomplete record. Capture
            # identity and every reported byte are still verified below.
            pages = []
            for line in source_text.splitlines():
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if isinstance(record, dict):
                    pages.extend(_context_pages(record))
            return pages
    if not isinstance(value, dict):
        return []
    if value.get("schema_version") == "heartbeat_agent_input_v1":
        # Keep the full record until the IO adapter can hash the actual body.
        return [value] if value.get("ok") is True and value.get("wake_nonce") else []
    if value.get("schema_version") in ("context_capture_page_v1", "context_capture_selection_page_v1"):
        return [value]
    if isinstance(value.get("output"), str):
        pages = _context_pages(value["output"])
        failed = "exit_code" in value and value["exit_code"] != 0
    else:
        content = value.get("content")
        pages = [page for item in content if isinstance(item, dict)
                 for page in _context_pages(item.get("text"))] if isinstance(content, list) else []
        failed = False
    if value.get("session_id") is not None or value.get("truncated") is True:
        pages = [p for p in pages if p["schema_version"] != "heartbeat_agent_input_v1"]
    if pages and (failed or value.get("isError") is True):
        return ([{"schema_version": "context_capture_page_v1", "ok": False}]
                if any(p["schema_version"] != "heartbeat_agent_input_v1" for p in pages) else [])
    return pages


def _verified_context_pages(state: dict[str, Any], pages: list[dict[str, Any]], *,
                            selected_only: bool = False, event: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """Compare observed output with trusted journal references before reduction.

    Cache each bounded immutable file only within this hook. Neither output
    paths nor its self-reported digest can introduce another capture source.
    This verifies tool-output bytes, not downstream model-input retention.
    """
    references = [value for key in ("recovery", "pending")
                  if isinstance(value := state.get(key), dict)]
    prepared = state.get("host_execution_preparation")
    if isinstance(prepared, dict) and isinstance(ready_ref := prepared.get("ready_capture"), dict):
        references.append(ready_ref)
    files: dict[str, bytes] = {}
    result = []
    # One tool response can contain the terminal page anywhere in its batch.
    defer_section_digests = not any(page.get("eof") is True for page in pages)
    for page in pages:
        if page.get("schema_version") == "heartbeat_agent_input_v1":
            from .native_heartbeat_wake import verified_wake_receipt, wake_output_anchor

            if not selected_only and (receipt := verified_wake_receipt(state, page)):
                if anchor := wake_output_anchor(event, state):
                    result.append({**receipt, "output_anchor": anchor})
            continue
        # These observations originate only below, after byte/source checks.
        page = {key: value for key, value in page.items() if key not in ("read_sections", "source_sha256")}
        source = state.get("source_recovery")
        preview = isinstance(source, dict) and source.get("selection_preview") is True
        if preview and page.get("ok") is True:
            pending = state.get("pending")
            if not isinstance(pending, dict) or not pending.get("full_read_sections") or not (
                    "reference_file" in page or "selection_sha256" in page):
                continue  # No eligible pinned selection. Never observe a candidate as a full input.
        if (any(key in page for key in ("selection_sha256", "selected_pointers", "list_fields", "reference_file"))
                or isinstance(source, dict) and page.get("sha256") == source.get("sha256")
                and page.get("sha256") != (state.get("recovery") or {}).get("sha256")):
            from .native_context_selection import verified_context_selection

            try:
                observed = verified_context_selection(state, page, defer_section_digests=defer_section_digests)
            except (OSError, ValueError, KeyError, TypeError, RecursionError):
                observed = None
            if observed is not None:
                result.append(observed)
            continue  # Never promote a selected read to full-delivery proof.
        if selected_only:
            continue
        reference = next((value for value in references if value.get("sha256") == page.get("sha256")), None)
        if reference is None or page.get("ok") is not True:
            result.append(page)  # the typed owner handles failures and unrelated reads
            continue
        try:
            digest = reference["sha256"]
            if digest not in files:
                _, files[digest], _ = read_context_capture_file(reference["path"], digest, private=True)
            if capture_page_range(page, raw=files[digest], digest=digest) is None:
                raise ValueError("observed context page differs from the immutable capture")
            result.append(page)
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            return [{**page, "ok": False}]
    return result


def _discard_recovery(root: Path) -> None:
    """Invalidate only this adapter's journal while its private root is locked."""
    path = root / "session.json"
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if info.st_uid != os.getuid() or not (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)):
        raise ValueError("context recovery journal is not an owned file")
    # unlink never follows a rejected symlink or deletes its target.
    path.unlink()


def _prepare_native_read_scope(state: dict[str, Any], scope: dict[str, Any], surface: str,
                               payload: dict[str, Any], *, observe: bool) -> tuple[bool, dict[str, Any]]:
    """Keep prior work and the current preview separate until the next scope is known."""
    selected = payload.get("selected_todo")
    read_scope = {**scope, "surface": surface,
        "todo_id": selected.get("todo_id") if isinstance(selected, dict) else None}
    receipt = payload.get("heartbeat_receipt")
    selection_preview = (
        isinstance(receipt, dict) and receipt.get("selection_required") is True
        and receipt.get("settlement_identity") is None
    )
    previous_scope = state.get("read_scope")
    retained_scope = (
        selection_preview and isinstance(previous_scope, dict)
        and isinstance(previous_scope.get("todo_id"), str)
        and {**previous_scope, "todo_id": read_scope["todo_id"]} == read_scope
    )
    pending = state.get("pending")
    # Compare the actual bound scope before offering any preview evidence.
    if not retained_scope and previous_scope != read_scope:
        for key in ("consumed_pointers", "confirmed_read_sections", "section_reads", "selected_resume"):
            state.pop(key, None)
        if isinstance(pending, dict):
            pending.pop("preview_sections", None)
        state["read_scope"] = read_scope
    elif observe and not selection_preview and isinstance(pending, dict):
        preview = pending.get("preview_sections")
        if isinstance(preview, dict) and preview:
            return False, {"preview_sections": preview}
    return selection_preview, {}


def _native_context_request(state: dict[str, Any], scope: dict[str, Any], capture_id: str) -> dict[str, Any]:
    """Compare verified durable versions independently of model retention.

    The same session's last full capture is a file baseline after partial reads
    within one context epoch. Compaction starts a fresh full baseline on the
    next work Turn. Missing/replaced/unreadable files also fall back to full.
    The shared codec verifies scope and content; no ACK is fabricated.
    """
    request: dict[str, Any] = {"scope": scope}
    previous = state.get("recovery")
    target = previous.get("target") if isinstance(previous, dict) else None
    if isinstance(target, dict) and target.get("capture_id") == capture_id:
        #  A retry may use
        # the original predecessor, but never this offer as its own baseline.
        previous = previous.get("comparison_base") if isinstance(previous, dict) else None
    if isinstance(previous, dict) and isinstance(previous.get("target"), dict):
        try:
            path, raw, payload = read_context_capture_file(previous["path"], previous["sha256"], private=True)
            baseline = dict(schema_version="context_delivery_v1", mode="full",
                target=previous["target"], ancestry=0, context=payload)
            request.update(baseline=baseline,
                baseline_reference={"path": str(path), "sha256": previous["sha256"], "total_bytes": len(raw),
                    "command": context_capture_read_command(path, previous["sha256"])},
                continuity={"basis": "captured_file", "target": previous["target"], "capture_bytes_verified": True})
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            pass
    return request


def register_native_context_view(directory: str | None, view: dict[str, Any], *,
                                 hook_session: str | None = None) -> dict[str, Any] | None:
    """Bind the existing pending delivery to its actual paged wire, under lock."""
    if directory is None or not isinstance(view.get("target"), dict):
        return None
    with _locked(directory) as root:
        state = _state(root)
        pending = state.get("pending")
        if (not isinstance(pending, dict) or pending.get("target") != view["target"]
                or state.get("session_id") != (hook_session or os.environ.get("CODEX_THREAD_ID"))):
            raise ValueError("native page view does not match the current pending capture")
        pending.update(path=view["path"], sha256=view["sha256"], total_bytes=view["total_bytes"],
            ancestry=view.get("ancestry", 0),
            read_sections=pending.get("full_read_sections", {}) if view.get("mode") == "full" else {})
        _save(root, state)
        observed = pending.get("observed_first_read")
        return observed if isinstance(observed, dict) else None


@dataclass(frozen=True)
class NativeContextPreparation:
    """One invocation's wire and optional read plan; never native journal state."""

    delivery: dict[str, Any]
    initial_read_plan: dict[str, Any] | None = None
    published_natively: bool = False


@dataclass(frozen=True)
class NativePreparedSource:
    """The original claim and physical source of a ready recovery."""

    claim_operation_id: str
    capture_path: Path

    def matches(self, root: Path, state: dict[str, Any], session: str, *,
                todo_id: object, turn_id: object, capture_id: str) -> bool:
        previous = state.get("host_execution_preparation")
        if (not isinstance(previous, dict)
                or previous.get("state") not in {"attempted", "ready"}
                or previous.get("todo_id") != todo_id or previous.get("turn_instance_id") != turn_id
                or previous.get("journal_directory") != native_preparation_workspace(root)
                or not _original_native_claim_source(root, session, previous.get("claim_source_sha256"))
                or native_claim_operation_id(previous) != self.claim_operation_id):
            return False
        ready = previous.get("ready_capture")
        if isinstance(ready, dict):
            ready_path = ready.get("path")
            return (ready.get("sha256") == capture_id and isinstance(ready_path, str)
                    and Path(ready_path).resolve() == self.capture_path
                    and self.capture_path.is_relative_to(root))
        # The lost-result recovery template stages the capture directly
        # beneath the journal that reserved the original claim.
        return self.capture_path.parent.parent == root


def _preserve_preparation_readback(state: dict[str, Any], recovery: dict[str, Any], *, capture_sha256: str) -> None:
    """Keep only the existing claim/lease readback for this exact ready capture."""
    previous = state.get("host_execution_preparation")
    if (not isinstance(previous, dict) or previous.get("state") != "ready"
            or previous.get("source_sha256") != recovery.get("sha256")):
        return
    ready = previous.get("ready_capture")
    request = recovery.get("execution_preparation")
    if (not isinstance(ready, dict) or ready.get("sha256") != capture_sha256
            or not isinstance(request, dict) or request.get("turn_instance_id") != previous.get("turn_instance_id")):
        return
    previous["retired_context_readback"] = {key: request[key]
        for key in ("goal_id", "agent_id", "todo_id", "turn_instance_id", "authority_route", "goal_ref") if key in request}


def _retire_native_recovery_lookup(root: Path, state: dict[str, Any], *,
                                   goal_id: str, agent_id: str, capture_sha256: str) -> None:
    """Retire the current lookup for this work scope while its journal is locked."""
    recovery = state.get("recovery")
    if (not isinstance(recovery, dict) or recovery.get("goal_id") != goal_id
            or recovery.get("agent_id") != agent_id):
        return
    _preserve_preparation_readback(state, recovery, capture_sha256=capture_sha256)
    for key in ("recovery", "source_recovery", "pending", "candidate"):
        state.pop(key, None)
    try:
        _save(root, state)
    except (OSError, ValueError, TypeError, RecursionError):
        _discard_recovery(root)
        raise


def retire_rejected_saved_context(*, directory: str | None, context_root: str | None,
                                  goal_id: str, agent_id: str, capture_sha256: str,
                                  hook_session: str | None) -> None:
    """Retire the lookup after the saved file and identity have been checked."""
    from ..quota.error_codes import QuotaDecisionTransportError

    session = hook_session or os.environ.get("CODEX_THREAD_ID")
    if not session:
        return
    try:
        location = codex_context_directory(directory=directory, root=context_root, session=session)
        if location is None:
            return
        with _locked(location) as root:
            state = _state(root)
            if state.get("session_id") == session and isinstance(state.get("cwd"), str) and state["cwd"]:
                _retire_native_recovery_lookup(root, state, goal_id=goal_id, agent_id=agent_id,
                    capture_sha256=capture_sha256)
    except FileNotFoundError:
        return  # There is no initialized journal at this location.
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        raise QuotaDecisionTransportError(
            "The saved source was rejected and its native recovery lookup could not be safely retired."
        ) from exc


def _prepared_inbox_workspace(
    root: Path, state: Mapping[str, Any], *, session: str, capture_id: str,
) -> dict[str, Any] | None:
    """Recover the workdir of the live claim that produced this saved readiness."""
    prepared = state.get("host_execution_preparation")
    if not isinstance(prepared, dict) or prepared.get("state") != "ready":
        return None
    ready = prepared.get("ready_capture")
    if not isinstance(ready, dict) or ready.get("sha256") != capture_id:
        return None
    claim_source = prepared.get("claim_source_sha256")
    if not isinstance(claim_source, str) or prepared.get("claim_operation_id") != f"todo-claim:codex-capture:{claim_source}":
        return None
    marker = _original_native_claim_source(root, session, claim_source)
    workspace = marker.get("workspace") if marker else None
    return workspace if isinstance(workspace, dict) else None


def _commit_native_context_recovery(
    root: Path, state: dict[str, Any], reference: dict[str, Any], *,
    scope: Mapping[str, str], source: dict[str, Any],
    payload: dict[str, Any], capture_id: str, saved_capture: bool,
    page_budget: tuple[int, int], hook_preparation: bool,
) -> None:
    """Publish the original source and the active recovery view together."""
    from ...command_invocation import current_loopx_cli_argv

    preparation = compact_execution_preparation_request(payload) if hook_preparation else None
    if preparation:
        session = scope["session_id"]
        claim_source = None
        if _original_native_claim_source(root, session, capture_id, bind_unattached=True):
            claim_source = capture_id
        elif not saved_capture and preparation.get("turn_instance_id"):
            claim_source = capture_id if BARE_SHA256_PATTERN.fullmatch(capture_id) else reference["sha256"]
            _write_native_claim_source(root, session, claim_source)
        if claim_source is not None:
            preparation = compact_execution_preparation_request(payload, claim_source_sha256=claim_source)
    page_bytes, output_bytes = page_budget
    reference["command"] = context_capture_read_command(Path(reference["path"]), reference["sha256"],
        page_bytes=page_bytes, max_page_output_bytes=output_bytes, reader_argv=current_loopx_cli_argv())
    state["source_recovery"] = source
    state["recovery"] = {**{key: reference[key] for key in ("path", "sha256", "command")},
        "goal_id": scope["goal_id"], "agent_id": scope["agent_id"],
        "total_bytes": Path(reference["path"]).stat().st_size,
        **({"execution_preparation": preparation} if preparation else {})}
    receipt = payload.get("heartbeat_receipt")
    if payload.get("normal_delivery_allowed") is True and not (
        isinstance(receipt, Mapping) and receipt.get("native_inbox_directory_bound") is True
    ):
        try:
            workspace = (
                _prepared_inbox_workspace(root, state, session=scope["session_id"], capture_id=capture_id)
                if saved_capture else native_preparation_workspace(Path.cwd())
            )
            if workspace is not None:
                state["recovery"]["inbox_workspace"] = workspace
        except (OSError, ValueError):
            pass  # An unavailable worktree witness leaves Inbox reads in preview.
    state["pending"] = {"path": reference["path"], "sha256": reference["sha256"],
        "total_bytes": state["recovery"]["total_bytes"], "ranges": {}}
    if isinstance(prepared := state.get("host_execution_preparation"), dict):
        prepared.pop("retired_context_readback", None)
    _save(root, state)


def _record_native_delivery(root: Path, state: dict[str, Any], result: dict[str, Any],
                            transaction: dict[str, Any], request: dict[str, Any], *,
                            directory: str, progressive: bool,
                            prefix_layout_output_bytes: int | None = None) -> dict[str, Any] | None:
    """Record the validated delivery and its associated page observations."""
    recovery = result["recovery"]
    read_plan = transaction.get("initial_read_plan")
    captured_delta = result.get("continuity_basis") == "captured_file" and result.get("mode") == "delta"
    if captured_delta:
        result["baseline_reference"] = request["baseline_reference"]
    if result.get("schema_version") == "context_delivery_v1":
        state["recovery"].update(target=result["target"], continuity_basis="captured_file")
        if captured_delta:
            base = request["baseline_reference"]
            state["recovery"]["comparison_base"] = {
                "path": base["path"], "sha256": base["sha256"], "target": result["base"]}
        read_sections = transaction["read_sections"] if progressive else {}
        state["pending"].update(target=result["target"], ancestry=result["ancestry"],
            full_read_sections=read_sections, read_sections=read_sections if result["mode"] == "full" else {})
        if plan := transaction.get("observed_first_read"):
            from .native_first_read import observed_first_read_reference
            from .native_selection_layout import native_opening_prefix_threshold

            context = transaction["context"]
            prefix_threshold = native_opening_prefix_threshold(read_plan, prefix_layout_output_bytes)
            pinned = observed_first_read_reference(directory, result["target"], recovery,
                context, plan, read_plan, prefix_layout_minimum_bytes=prefix_threshold)
            if pinned is not None:
                reference, opening = pinned
                state["pending"]["observed_first_read"] = reference
                # The typed owner has checked the binding and the current
                # source. Publish only proofs actually used by the pinned read.
                state["consumed_pointers"] = {**state.get("consumed_pointers", {}), **plan["reused"]}
                state["confirmed_read_sections"] = list(state["consumed_pointers"])
                if opening is not None and read_plan is not None:
                    read_plan = {**read_plan, "observed_opening": opening}
        _save(root, state)
    if read_plan is None:
        return None
    return {**read_plan, "capture": {key: recovery[key] for key in ("path", "sha256")}}


def prepare_codex_context(payload: dict[str, Any], *, directory: str | None, capture_directory: Path,
                          goal_id: str, agent_id: str, surface: str, capture_id: str,
                          continuity_generation: str | None = None,
                          include_initial_read_plan: bool = True,
                          include_work_opening: bool = False,
                          progressive_enabled: bool | None = None,
                          max_page_output_bytes: int | None = None,
                          selection_command_args_template: str | None = None,
                          captured_decision: dict[str, str] | None = None,
                          hook_session: str | None = None,
                          captured_file_session: str | None = None,
                          saved_capture: bool = False,
                          prepared_source: NativePreparedSource | None = None,
                          publication_guard: Callable[[], AbstractContextManager[None]] = nullcontext,
                          include_vision_detail: bool = False,
                          include_goal_acceptance_detail: bool = False,
                          include_agent_todos_detail: bool = False,
                          ) -> NativeContextPreparation:
    """Commit current recovery before optional projection or candidate updates.

    Serialization prevents invalidation from moving the epoch during preparation.
    Full fallback must recover this capture or refuse lookup, never an older one.
    Saved-file comparison is independent of any complete model-read observation.
    """
    from ..quota.error_codes import QuotaDecisionTransportError
    from ..quota.turn_envelope import assert_complete_turn_decision, prepare_context_delivery
    from ..effect_runtime import EffectRuntimeRejected, EffectRuntimeRemoteError, EffectRuntimeStartupError

    check_saved_source = saved_capture and surface == "complete_turn"
    if directory is None:
        if not progressive_enabled:
            if check_saved_source:
                assert_complete_turn_decision(payload)
            return NativeContextPreparation(payload)
        from .decision_capture import capture_progressive_context

        return NativeContextPreparation(capture_progressive_context(
            payload,
            directory=capture_directory,
            surface=surface,
            selection_command_args_template=selection_command_args_template,
            captured_decision=captured_decision,
            max_page_output_bytes=max_page_output_bytes,
            include_vision_detail=include_vision_detail,
            include_goal_acceptance_detail=include_goal_acceptance_detail,
            include_agent_todos_detail=include_agent_todos_detail,
        )[0])
    try:
        with _locked(directory) as root:
            recovery_committed = False
            try:
                state = _state(root)
                file_backed_only = captured_file_session is not None
                if file_backed_only and (
                    state.get("session_id") != captured_file_session
                    or not isinstance(state.get("context_epoch"), str)
                    or not state["context_epoch"]
                ):
                    state = {"session_id": captured_file_session, "context_epoch": uuid.uuid4().hex}
                session, epoch = state.get("session_id"), state.get("context_epoch")
                native_session = captured_file_session if file_backed_only else hook_session or os.environ.get("CODEX_THREAD_ID")
                if (not isinstance(session, str) or not session
                        or (native_session and session != native_session)):
                    if check_saved_source:
                        assert_complete_turn_decision(payload)
                    with publication_guard():
                        return NativeContextPreparation(payload)  # Do not replace another session's recovery.
                # Native lifecycle events own workspace identity and epoch.
                # A shell tool may run in another checkout without changing
                # the host session or losing its previously delivered context.
                if not native_session or (
                    not file_backed_only and (not isinstance(state.get("cwd"), str) or not state["cwd"])
                ):
                    raise ValueError("context recovery requires the same native session and workspace")
                if not isinstance(epoch, str) or not epoch:
                    raise ValueError("context recovery requires a native context epoch")
                if prepared_source is not None:
                    receipt = payload["heartbeat_receipt"]
                    selected = payload["selected_todo"]
                    if not prepared_source.matches(root, state, session,
                            todo_id=selected["todo_id"], turn_id=receipt["turn_instance_id"],
                            capture_id=capture_id):
                        return NativeContextPreparation(payload)
                scope = dict(goal_id=goal_id, agent_id=agent_id, session_id=session, context_epoch=epoch)
                if continuity_generation is not None:
                    scope["continuity_generation"] = continuity_generation
                # Legacy direct native callers omitted the presentation option.
                progressive = progressive_enabled is not False
                observe = progressive and not file_backed_only
                selection_preview, preview = _prepare_native_read_scope(state, scope, surface, payload, observe=observe)
                request = _native_context_request(state, scope, capture_id)
                if check_saved_source:
                    # Snapshot a file baseline, then retire implicit recovery
                    # before any operation can fail or publish the new source.
                    _retire_native_recovery_lookup(root, state, goal_id=goal_id, agent_id=agent_id,
                        capture_sha256=capture_id)
                recovery = capture_context_projection(
                    payload, directory=capture_directory, read_guidance=CONTEXT_CAPTURE_PAGE_GUIDANCE,
                    max_page_output_bytes=max_page_output_bytes)
                source_recovery: dict[str, Any] = {key: recovery[key] for key in ("path", "sha256")}
                if selection_preview:
                    source_recovery["selection_preview"] = True
                state.pop("section_reads", None)  # partial reads of an older source are not current coverage
                page_bytes, output_bytes = native_context_page_budget(max_page_output_bytes)

                def publish_recovery(reference: dict[str, Any]) -> None:
                    nonlocal recovery_committed
                    _commit_native_context_recovery(root, state, reference, scope=scope, source=source_recovery,
                        payload=payload, capture_id=capture_id, saved_capture=saved_capture,
                        page_budget=(page_bytes, output_bytes), hook_preparation=not file_backed_only)
                    recovery_committed = True

                if not check_saved_source:
                    # Live and historical callers keep their original
                    # recovery checkpoint before optional planning.
                    publish_recovery(recovery)
                presentation = progressive or selection_command_args_template is not None
                first_read_output_bytes = (
                    output_bytes
                    if max_page_output_bytes is not None and max_page_output_bytes > 0
                    else min(output_bytes, NATIVE_CONTEXT_FIRST_READ_FALLBACK_BYTES)
                )
                try:
                    transaction = prepare_context_delivery(payload, scope=scope, capture_id=capture_id,
                        surface=surface, baseline=request.get("baseline"),
                        retained=request.get("retained"), continuity=request.get("continuity"),
                        include_initial_read_plan=include_initial_read_plan and progressive, native_projection={
                            "path": recovery["path"], "sha256": recovery["sha256"],
                            "source_path": recovery["path"],
                            **preview,
                            **({"selection_command_args_template": selection_command_args_template}
                                if selection_command_args_template is not None else {}),
                            **({"captured_decision": captured_decision} if captured_decision is not None else {}),
                            **({"progressive_enabled": False} if not progressive else {}),
                            **({"initial_read_output_bytes": first_read_output_bytes}
                                if include_initial_read_plan and progressive else {}),
                            "command_template": recovery["command"] + " --select '<pointer>'",
                        } if presentation else None,
                        consumed_pointers=None if selection_preview else state.get("consumed_pointers"),
                        observe_first_read=observe and not selection_preview,
                        include_vision_detail=include_vision_detail,
                        include_goal_acceptance_detail=include_goal_acceptance_detail,
                        include_agent_todos_detail=include_agent_todos_detail)
                except (EffectRuntimeRemoteError, EffectRuntimeStartupError) as exc:
                    if check_saved_source and isinstance(exc, EffectRuntimeRejected):
                        raise QuotaDecisionTransportError(str(exc)) from exc
                    if check_saved_source or (captured_decision is not None
                            and isinstance(payload.get("replan_read_path"), str)):
                        raise QuotaDecisionTransportError(
                            "Saved context presentation could not be prepared. Read the original capture and do not rerun admission."
                        ) from exc
                    return NativeContextPreparation(payload)
                projected = presentation and transaction["projected"]
                if projected:
                    recovery = capture_context_projection(transaction["context"], directory=capture_directory,
                        filename="required-context.json", read_guidance=CONTEXT_CAPTURE_PAGE_GUIDANCE,
                        max_page_output_bytes=max_page_output_bytes)
                if check_saved_source:
                    state.pop("candidate", None)
                result: dict[str, Any] = transaction["delivery"] if presentation else transaction
                result["recovery"] = recovery
                with publication_guard():
                    if check_saved_source or projected:
                        publish_recovery(recovery)
                    read_plan = _record_native_delivery(root, state, result, transaction, request,
                        directory=directory, progressive=progressive,
                        prefix_layout_output_bytes=first_read_output_bytes
                        if include_work_opening and not include_vision_detail else None)
                return NativeContextPreparation(result, read_plan, published_natively=True)
            except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
                if check_saved_source:
                    raise QuotaDecisionTransportError(
                        "Saved context presentation could not be prepared. Read the original capture and do not rerun admission."
                    ) from exc
                if not recovery_committed:
                    _discard_recovery(root)
                return NativeContextPreparation(payload)
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        # No safe fallback if the old selector cannot be invalidated under lock.
        raise QuotaDecisionTransportError(
            "Current context recovery could not be published or safely invalidated. "
            "Read the saved original decision and receipt; do not rerun admission."
        ) from exc
