"""Generic OAR-backed Turn host for ``loopx turn run-once --host oar``.

Routes any of LoopX's 16 OAR built-in runtimes (``pi``, ``opencode``,
``antigravity``, ``kimi``, ``qwen``, ``claude``, ``grok``, ``factory``,
``devin``, ``codebuddy``, ``qoder``, ``bottega``, ``cursor``, ``pi-durable``,
``codex``, ``dsh``, plus test-only ``scripted``) through the shared persistent
``OarSessionHost`` while preserving LoopX's Goal admission, launch fence,
periodic ``require_running()`` abort watcher, structured result parsing, and
typed failure taxonomy.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import nullcontext
import hashlib
import json
import math
from pathlib import Path
import threading
from typing import Any
import uuid

from ...hosts.capabilities import NativeSessionFile
from ...hosts.oar_deadline import OarTurnDeadline
from ...hosts.oar_client import (
    OarHostError,
    OarSessionClient,
    default_oar_client,
    run_guarded_oar_turn,
)
from ..quota.turn_envelope import turn_host_lineage
from ..goals.first_party_host_admission import (
    FirstPartyHostGoalAdmission,
    FirstPartyHostRuntimeRejected,
)
from .host_candidate import (
    assert_turn_host_request_version,
    build_result as build_host_result,
    extract_turn_authority,
    parse_model_json,
    render_prompt,
)
from .codex_sessions import (
    _select_codex_cli_session_snapshot,
    _session_path,
    _store_codex_cli_session,
    codex_cli_session_binding,
)
from .execution_profile import OAR_TURN_RUNTIME_CHOICES as OAR_TURN_RUNTIME_CHOICES
from .host_failure import BuiltInHostError, bind_recovery_native_session

_OAR_RUNTIME_ALIASES: dict[str, str] = {
    "codex-cli": "codex",
    "claude-code": "claude",
    "deepseek-harness": "dsh",
    "opencode2": "opencode",
    "agy": "antigravity",
    "droid": "factory",
    "qodercli": "qoder",
    "pi_durable": "pi-durable",
    "cursor-cli": "cursor",
}

_OAR_SANDBOX_PERMISSION_MODES: dict[str, str] = {
    "read-only": "read_only",
    "workspace-write": "workspace_write",
    "danger-full-access": "unrestricted_explicit",
}

_RUNNING_GOAL_CHECK_SECONDS = 1.0


def normalize_oar_turn_runtime_id(raw: str, *, allow_scripted: bool = False) -> str:
    token = str(raw or "").strip().lower()
    if not token:
        raise ValueError("--oar-runtime is required when --host oar is selected")
    if token == "scripted" and allow_scripted:
        return "scripted"
    resolved = _OAR_RUNTIME_ALIASES.get(token, token)
    if resolved not in OAR_TURN_RUNTIME_CHOICES:
        raise ValueError(
            f"Unsupported OAR runtime '{raw}'. Supported runtimes: {', '.join(OAR_TURN_RUNTIME_CHOICES)}"
        )
    return resolved


def oar_turn_session_file(runtime_id: str) -> NativeSessionFile:
    resolved = normalize_oar_turn_runtime_id(runtime_id, allow_scripted=True)
    return NativeSessionFile(f".oar-{resolved}.json", profile_host="oar")


def oar_turn_session_binding(
    runtime_root: Path, *, runtime_id: str, work_contract: Mapping[str, Any],
    goal_admission: FirstPartyHostGoalAdmission | None = None,
    session_scope: str = "todo",
    read_only: bool = False,
) -> dict[str, str] | None:
    """Read OAR conversations through the existing identity and Goal lifetime owner."""
    return codex_cli_session_binding(
        runtime_root, work_contract=work_contract, host="oar",
        goal_admission=goal_admission, session_scope=session_scope,
        session_file=oar_turn_session_file(runtime_id),
        include_native_session_digest=True, read_only=read_only,
    )


def _require_oar_turn_completed(
    prompt_result: Mapping[str, Any], runtime_id: str, native_session_id: str,
) -> None:
    run_kind = str(prompt_result.get("kind") or "")
    raw_outcome = prompt_result.get("outcome")
    outcome: dict[str, Any] = raw_outcome if isinstance(raw_outcome, dict) else {}
    outcome_kind = str(outcome.get("kind") or "")
    if run_kind == "rejected":
        reason = str(prompt_result.get("reason") or prompt_result.get("code") or "prompt rejected")
        raise BuiltInHostError(
            f"OAR runtime '{runtime_id}' rejected turn prompt: {reason}",
            failure_kind="contract_rejected",
        )
    if run_kind == "interrupted" or outcome_kind in {"aborted", "interrupted"}:
        timed_out = prompt_result.get("interrupted_by") == "timeout"
        raise BuiltInHostError(
            f"OAR runtime '{runtime_id}' turn was interrupted",
            failure_kind="executor_timeout" if timed_out else "contract_rejected",
            native_session_id=(native_session_id or None) if timed_out else None,
        )
    if outcome_kind == "failed":
        raw_failure = prompt_result.get("loopx_failure")
        failure_kind = (
            str(raw_failure.get("failure_kind") or "unknown")
            if isinstance(raw_failure, dict)
            else "unknown"
        )
        raise BuiltInHostError(
            str(outcome.get("reason") or f"OAR runtime '{runtime_id}' turn failed"),
            failure_kind=failure_kind,
        )
    if run_kind != "ended" or outcome_kind != "completed":
        raise BuiltInHostError(
            f"OAR runtime '{runtime_id}' turn did not complete",
            failure_kind="contract_rejected",
        )


_OAR_COMPACTION_EVENT_KINDS = frozenset(
    {
        "context_compaction",
        "contextCompaction",
        "compacted",
        "session.context_compaction",
        "thread/compacted",
    }
)


def _oar_event_indicates_compaction(event: Mapping[str, Any] | object) -> bool:
    if not isinstance(event, Mapping):
        return False
    for key in ("kind", "type", "event", "method"):
        val = str(event.get(key) or "").strip()
        if val in _OAR_COMPACTION_EVENT_KINDS:
            return True
    if event.get("compacted") is True or event.get("compaction_observed") is True:
        return True
    payload = event.get("payload")
    if isinstance(payload, Mapping):
        return _oar_event_indicates_compaction(payload)
    return False


def _observe_oar_terminal_compaction(
    prompt_result: Any,
    current_session_id: str,
    compaction_observed: bool,
) -> tuple[str, bool]:
    if not isinstance(prompt_result, Mapping):
        return current_session_id, compaction_observed
    observed_final_id = prompt_result.get("native_session_id")
    next_session_id = (
        observed_final_id
        if isinstance(observed_final_id, str) and observed_final_id and not current_session_id
        else current_session_id
    )
    terminal_compacted = (
        prompt_result.get("compacted") is True or prompt_result.get("compaction_observed") is True
    )
    return next_session_id, (compaction_observed or terminal_compacted)


_UNCONFIRMED_COMPACTION_LOCK = threading.Lock()
_UNCONFIRMED_COMPACTION_EPOCHS: set[tuple[str, str, str]] = set()


def _oar_epoch_state_path(runtime_root: Path, runtime: str, session_id: str) -> Path:
    digest = hashlib.sha256(f"{runtime}:{session_id}".encode("utf-8")).hexdigest()[:24]
    return runtime_root / "context-delivery" / "oar-epochs" / f"{digest}.json"


def _oar_compaction_taint_path(runtime_root: Path, runtime: str, session_id: str) -> Path:
    digest = hashlib.sha256(f"{runtime}:{session_id}".encode("utf-8")).hexdigest()[:24]
    return runtime_root / "context-delivery" / "oar-compaction-taints" / f"{digest}.taint"


def _oar_compaction_taint_key(runtime_root: Path, runtime: str, session_id: str) -> tuple[str, str, str]:
    return (str(runtime_root.expanduser().resolve(strict=False)), runtime, session_id)


def _mark_oar_compaction_unconfirmed(runtime_root: Path, runtime: str, session_id: str) -> None:
    key = _oar_compaction_taint_key(runtime_root, runtime, session_id)
    with _UNCONFIRMED_COMPACTION_LOCK:
        _UNCONFIRMED_COMPACTION_EPOCHS.add(key)
    taint_path = _oar_compaction_taint_path(runtime_root, runtime, session_id)
    try:
        taint_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        taint_path.write_text(
            json.dumps({"runtime": runtime, "session_id": session_id, "unconfirmed": True}),
            encoding="utf-8",
        )
        taint_path.chmod(0o600)
    except OSError:
        pass


def _clear_oar_compaction_unconfirmed(runtime_root: Path, runtime: str, session_id: str) -> None:
    key = _oar_compaction_taint_key(runtime_root, runtime, session_id)
    with _UNCONFIRMED_COMPACTION_LOCK:
        _UNCONFIRMED_COMPACTION_EPOCHS.discard(key)
    taint_path = _oar_compaction_taint_path(runtime_root, runtime, session_id)
    try:
        taint_path.unlink(missing_ok=True)
    except OSError:
        pass


def _is_oar_compaction_unconfirmed(runtime_root: Path, runtime: str, session_id: str) -> bool:
    key = _oar_compaction_taint_key(runtime_root, runtime, session_id)
    with _UNCONFIRMED_COMPACTION_LOCK:
        if key in _UNCONFIRMED_COMPACTION_EPOCHS:
            return True
    taint_path = _oar_compaction_taint_path(runtime_root, runtime, session_id)
    try:
        return taint_path.exists()
    except OSError:
        return True


def _read_oar_session_epoch(runtime_root: Path, runtime: str, session_id: str) -> str:
    if _is_oar_compaction_unconfirmed(runtime_root, runtime, session_id):
        # Previous compaction invalidation was unconfirmed; ignore any stale
        # readable epoch marker on disk and force a full baseline rebuild.
        return f"unconfirmed-compaction:{uuid.uuid4().hex}"
    path = _oar_epoch_state_path(runtime_root, runtime, session_id)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return session_id
    except (OSError, ValueError):
        # Fail closed when an existing epoch marker cannot be read: force a fresh baseline.
        return f"unreadable:{uuid.uuid4().hex}"
    if isinstance(data, dict) and isinstance(data.get("epoch"), str) and data["epoch"]:
        return str(data["epoch"])
    return f"invalid:{uuid.uuid4().hex}"


def _invalidate_oar_context_baseline(
    runtime_root: Path,
    runtime: str,
    session_id: str,
    *,
    session_scope: str | None,
    identity: Mapping[str, Any] | None,
) -> bool:
    if not session_scope or not isinstance(identity, Mapping):
        return False
    goal_id = identity.get("goal_id")
    agent_id = identity.get("agent_id")
    if not isinstance(goal_id, str) or not isinstance(agent_id, str):
        return False
    from .codex_context import captured_file_context_directory

    scope = json.dumps([session_scope, session_id])
    cursor = captured_file_context_directory(
        runtime_root / "context-delivery",
        host=f"oar:{runtime}",
        session=scope,
        goal_id=goal_id,
        agent_id=agent_id,
    )
    session_file = Path(cursor) / "session.json"
    try:
        session_file.unlink()
        return True
    except FileNotFoundError:
        return True
    except OSError:
        return not session_file.exists()


def _rotate_oar_session_epoch(
    runtime_root: Path,
    runtime: str,
    session_id: str,
    *,
    session_scope: str | None = None,
    identity: Mapping[str, Any] | None = None,
) -> bool:
    path = _oar_epoch_state_path(runtime_root, runtime, session_id)
    next_epoch = uuid.uuid4().hex
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"runtime": runtime, "session_id": session_id, "epoch": next_epoch}),
            encoding="utf-8",
        )
        path.chmod(0o600)
        _clear_oar_compaction_unconfirmed(runtime_root, runtime, session_id)
        return True
    except OSError:
        invalidated = _invalidate_oar_context_baseline(
            runtime_root,
            runtime,
            session_id,
            session_scope=session_scope,
            identity=identity,
        )
        if invalidated:
            _clear_oar_compaction_unconfirmed(runtime_root, runtime, session_id)
            return True
        _mark_oar_compaction_unconfirmed(runtime_root, runtime, session_id)
        return False


def _build_oar_model_delivery(
    *,
    runtime_root: Path,
    resolved_runtime: str,
    native_session_id: str,
    session_scope: str,
    authority: Mapping[str, Any],
    permission_mode: str,
    profile_digest: str,
    turn_key: str,
) -> Any:
    if not native_session_id or not isinstance(authority.get("_work_identity"), Mapping):
        return None
    from .session_context import managed_session_model_delivery

    epoch = _read_oar_session_epoch(runtime_root, resolved_runtime, native_session_id)
    return managed_session_model_delivery(
        root=runtime_root / "context-delivery",
        host=f"oar:{resolved_runtime}",
        native_session=native_session_id,
        session_id=session_scope,
        identity=authority["_work_identity"],
        policy={"permission_mode": permission_mode, "profile_digest": profile_digest},
        capture_id=turn_key,
        epoch=epoch,
    )


def _execute_oar_guarded_prompt(
    client: Any,
    *,
    session_key: str,
    prompt: dict[str, object],
    deadline: Any,
    on_event: Callable[[Any], None],
    launch_guard: Callable[[], Any] | None,
    check_running: Callable[[], None] | None,
    resolved_runtime: str,
) -> dict[str, Any]:
    watcher_name = f"loopx-oar-turn-{resolved_runtime}-watch"
    if isinstance(client, OarSessionClient):
        return client.run_guarded_turn(
            session_key, prompt, deadline=deadline, on_event=on_event,
            launch_guard=launch_guard, check_running=check_running,
            check_interval=_RUNNING_GOAL_CHECK_SECONDS, watcher_name=watcher_name,
        )
    return run_guarded_oar_turn(
        client, session_key, prompt, deadline=deadline, on_event=on_event,
        launch_guard=launch_guard, check_running=check_running,
        check_interval=_RUNNING_GOAL_CHECK_SECONDS, watcher_name=watcher_name,
    )


def _fail_unconfirmed_oar_compaction(
    *,
    runtime_root: Path,
    resolved_runtime: str,
    rotation_session_id: str,
    session_file: Any,
    lineage: Mapping[str, str] | None = None,
    session_scope: str = "todo",
    raise_error: bool = True,
) -> None:
    if rotation_session_id:
        _mark_oar_compaction_unconfirmed(runtime_root, resolved_runtime, rotation_session_id)
    if session_file is not None:
        try:
            if isinstance(session_file, NativeSessionFile) and isinstance(lineage, Mapping):
                _session_path(
                    runtime_root, lineage, session_scope, session_file=session_file,
                ).unlink(missing_ok=True)
            else:
                target = getattr(session_file, "path", session_file)
                if isinstance(target, Path):
                    target.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass
    if raise_error:
        raise BuiltInHostError(
            "OAR compaction observed but context epoch could not be persisted or invalidated",
            failure_kind="unknown",
            native_session_id=None,
        )


def run_oar_turn_host(
    request: Mapping[str, Any],
    *,
    runtime_id: str,
    runtime_root: Path,
    project: Path,
    model: str | None = None,
    reasoning_effort: str | None = None,
    executable_path: str | None = None,
    permission_mode: str = "workspace_write",
    goal_admission: FirstPartyHostGoalAdmission | None = None,
    oar_client: OarSessionClient | None = None,
    oar_scripted_turns: list[dict[str, Any]] | None = None,
    timeout_seconds: float | None = None,
) -> dict[str, Any]:
    """Execute one governed LoopX Turn on any OAR runtime via ``OarSessionHost``."""
    assert_turn_host_request_version(request)
    if timeout_seconds is not None and (not math.isfinite(timeout_seconds) or timeout_seconds <= 0):
        raise ValueError("OAR Turn execution deadline must be finite and positive")
    deadline = OarTurnDeadline(timeout_seconds)
    resolved_runtime = normalize_oar_turn_runtime_id(
        runtime_id,
        allow_scripted=(oar_client is not None),
    )
    if permission_mode not in {"read_only", "workspace_write", "unrestricted_explicit"}:
        raise ValueError(f"Unsupported OAR turn permission_mode: {permission_mode}")

    # Validate the original authority before launching a native process. The
    # shared owner handles both complete v1 requests and historical envelopes.
    authority = extract_turn_authority(request)
    lineage = turn_host_lineage(request)
    plan = request.get("session") or {}
    context_policy = plan.get("context_policy") or {}
    session_scope = str(context_policy.get("binding_scope") or "todo")
    required_lineage_keys = ("goal_id", "agent_id") if session_scope == "agent" else ("goal_id", "agent_id", "todo_id")
    if not all(lineage.get(key) for key in required_lineage_keys):
        raise ValueError("OAR turn request has incomplete session lineage")
    client = oar_client or default_oar_client()
    session_action = str(plan.get("action") or "start_new")
    fresh = context_policy.get("mode") == "fresh"
    if session_action not in {"start_new", "resume"}:
        raise ValueError("OAR turn requires an admitted start_new or resume session")
    session_file = oar_turn_session_file(resolved_runtime)
    original, binding = _select_codex_cli_session_snapshot(
        runtime_root, lineage=lineage, session_scope=session_scope, host="oar",
        session_file=session_file, goal_admission=goal_admission, fresh=fresh,
    )
    if session_action == "start_new" and binding is not None:
        raise BuiltInHostError("OAR session binding changed after planning", failure_kind="contract_rejected")
    profile_digest = hashlib.sha256(json.dumps({
        "runtime_id": resolved_runtime, "cwd": str(project.resolve()),
        "executable": executable_path, "model": model, "effort": reasoning_effort,
        "permission_mode": permission_mode,
    }, sort_keys=True).encode()).hexdigest()
    if session_action == "resume" and (
        binding is None or binding.get("session_profile_digest") != profile_digest
    ):
        raise BuiltInHostError(
            "OAR session binding is missing or its profile changed; select a fresh iteration",
            failure_kind="session_missing" if binding is None else "contract_rejected",
        )
    resume_id = str(binding["session_id"]) if binding is not None else None
    request = bind_recovery_native_session(request, resume_id)

    if goal_admission is not None:
        goal_admission.require_running(operation=f"oar_{resolved_runtime}_turn_open")

    open_params: dict[str, object] = {
        "runtimeId": resolved_runtime,
        "cwd": str(project.resolve()),
        "permissionMode": permission_mode,
    }
    if executable_path:
        open_params["executablePath"] = executable_path
    if model:
        open_params["model"] = model
    if reasoning_effort:
        open_params["effort"] = reasoning_effort
    if resume_id:
        open_params["resume"] = resume_id
    if oar_scripted_turns is not None:
        open_params["scriptedTurns"] = oar_scripted_turns

    launch_ctx = (
        (lambda: goal_admission.launch_lifetime(operation=f"oar_{resolved_runtime}_turn_launch"))
        if goal_admission is not None
        else nullcontext
    )

    try:
        with launch_ctx():
            opened = deadline.open(client, open_params, startup_timeout=120.0)
    except FirstPartyHostRuntimeRejected:
        raise
    except OarHostError as exc:
        raise BuiltInHostError(
            f"OAR runtime '{resolved_runtime}' failed to start session: {exc}",
            failure_kind=exc.failure_kind or "contract_rejected",
        ) from exc

    session_key = str(opened["session_key"])
    observed_id = opened.get("native_session_id")
    native_session_id = observed_id if isinstance(observed_id, str) else ""

    def store_session(native_id: str) -> None:
        nonlocal original
        if not native_id:
            return

        def commit() -> None:
            nonlocal original
            original = _store_codex_cli_session(
                runtime_root, lineage=lineage, session_scope=session_scope, host="oar",
                session_id=native_id, goal_ref=request.get("goal_ref"),
                session_profile_digest=profile_digest, session_file=session_file,
                expected_document=original,
            )

        if goal_admission is None:
            commit()
        else:
            goal_admission.accept_result(commit)

    check_running_cb: Callable[[], None] | None = (
        (lambda: goal_admission.require_running(operation=f"oar_{resolved_runtime}_turn_running"))
        if goal_admission is not None
        else None
    )

    compaction_observed = False
    epoch_invalidated = True
    rotation_session_id = native_session_id
    try:
        if resume_id and native_session_id != resume_id:
            raise BuiltInHostError("OAR did not resume the selected native session", failure_kind="contract_rejected")
        store_session(native_session_id)

        def _observe_oar_event(event: Any) -> None:
            nonlocal compaction_observed
            if _oar_event_indicates_compaction(event):
                compaction_observed = True

        deliver_model_input = _build_oar_model_delivery(
            runtime_root=runtime_root,
            resolved_runtime=resolved_runtime,
            native_session_id=native_session_id,
            session_scope=session_scope,
            authority=authority,
            permission_mode=permission_mode,
            profile_digest=profile_digest,
            turn_key=str(request["turn_key"]),
        )
        prompt_text = render_prompt(authority, deliver_model_input=deliver_model_input)
        prompt: dict[str, object] = {"sessionKey": session_key, "input": prompt_text}
        prompt_result = _execute_oar_guarded_prompt(
            client, session_key=session_key, prompt=prompt, deadline=deadline,
            on_event=_observe_oar_event,
            launch_guard=launch_ctx if goal_admission is not None else None,
            check_running=check_running_cb, resolved_runtime=resolved_runtime,
        )
        rotation_session_id, compaction_observed = _observe_oar_terminal_compaction(
            prompt_result, rotation_session_id, compaction_observed
        )
    except FirstPartyHostRuntimeRejected:
        raise
    except OarHostError as exc:
        raise BuiltInHostError(
            f"OAR runtime '{resolved_runtime}' turn failed: {exc}",
            failure_kind=exc.failure_kind or "unknown",
            native_session_id=(native_session_id or None) if exc.failure_kind == "executor_timeout" else None,
        ) from exc
    finally:
        if compaction_observed and rotation_session_id:
            epoch_invalidated = _rotate_oar_session_epoch(
                runtime_root,
                resolved_runtime,
                rotation_session_id,
                session_scope=session_scope,
                identity=authority.get("_work_identity") if isinstance(authority.get("_work_identity"), Mapping) else None,
            )
            if not epoch_invalidated:
                _fail_unconfirmed_oar_compaction(
                    runtime_root=runtime_root,
                    resolved_runtime=resolved_runtime,
                    rotation_session_id=rotation_session_id,
                    session_file=session_file,
                    lineage=lineage,
                    session_scope=session_scope,
                    raise_error=False,
                )
        try:
            deadline.close(client, session_key)
        except Exception:
            pass

    if not epoch_invalidated:
        raise BuiltInHostError(
            "OAR compaction observed but context epoch could not be persisted or invalidated",
            failure_kind="unknown",
            native_session_id=None,
        )

    if goal_admission is not None:
        goal_admission.require_running(operation=f"oar_{resolved_runtime}_turn_complete")

    _require_oar_turn_completed(prompt_result, resolved_runtime, native_session_id)
    final_id = prompt_result.get("native_session_id")
    if final_id is not None and (not isinstance(final_id, str) or (native_session_id and final_id != native_session_id)):
        raise BuiltInHostError("OAR native session identity changed during Turn", failure_kind="contract_rejected")
    store_session(final_id or native_session_id)

    raw_text = str(prompt_result.get("text") or "")
    parsed = parse_model_json(raw_text)
    result = build_host_result(
        request,
        parsed,
        fallback_reason=(
            f"OAR runtime '{resolved_runtime}' returned no typed JSON result; rerun or inspect the session."
            if parsed is None
            else ""
        ),
        host_name=f"OAR ({resolved_runtime})",
    )
    return result


def build_oar_turn_host_runner(
    args: Any,
    *,
    runtime_root: Path,
    registry_path: Path,
    project: Path,
    goal_ref: Mapping[str, Any] | None = None,
    goal_admission: FirstPartyHostGoalAdmission | None = None,
    current_launch_decision: Callable[[Path], Mapping[str, Any]] | None = None,
) -> Callable[[Mapping[str, Any]], dict[str, Any]]:
    """Create a ``host_runner`` callable for ``loopx turn run-once --host oar``."""
    raw_runtime = getattr(args, "oar_runtime", None) or ""
    runtime_id = normalize_oar_turn_runtime_id(raw_runtime)
    sandbox = str(getattr(args, "oar_sandbox", None) or "workspace-write")
    permission_mode = _OAR_SANDBOX_PERMISSION_MODES.get(sandbox)
    if permission_mode is None:
        raise ValueError(f"Unsupported --oar-sandbox value: {sandbox}")
    model = getattr(args, "oar_model", None)
    reasoning_effort = getattr(args, "oar_reasoning_effort", None)
    executable_path = getattr(args, "oar_executable", None)
    timeout_seconds = getattr(args, "timeout_seconds", None)
    admission = goal_admission
    if admission is None and getattr(args, "goal_id", None):
        admission = FirstPartyHostGoalAdmission.for_plan(
            registry_path=registry_path,
            goal_id=str(args.goal_id),
            planned_goal_ref=goal_ref,
            agent_id=getattr(args, "agent_id", None),
        )
    if admission is not None and current_launch_decision is not None:
        admission = admission.with_launch_decision(current_launch_decision)

    def _run(request: Mapping[str, Any]) -> dict[str, Any]:
        return run_oar_turn_host(
            request,
            runtime_id=runtime_id,
            runtime_root=runtime_root,
            project=project,
            model=model,
            reasoning_effort=reasoning_effort,
            executable_path=executable_path,
            permission_mode=permission_mode,
            goal_admission=admission,
            timeout_seconds=timeout_seconds,
        )

    return _run
