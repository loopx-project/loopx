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
from contextlib import nullcontext, suppress
import hashlib
import json
import math
from pathlib import Path
import secrets
from typing import Any

from ...hosts.capabilities import NativeSessionFile
from ...hosts.oar_deadline import OarTurnDeadline
from ...hosts.oar_client import (
    OarHostError,
    OarSessionClient,
    default_oar_client,
    is_oar_root_event,
    run_guarded_oar_turn,
)
from ..content_digest import BARE_SHA256_PATTERN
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
    prompt_result: Mapping[str, Any], runtime_id: str, native_session_id: str, *, resume_id: str | None,
) -> None:
    run_kind = str(prompt_result.get("kind") or "")
    raw_outcome = prompt_result.get("outcome")
    outcome: dict[str, Any] = raw_outcome if isinstance(raw_outcome, dict) else {}
    outcome_kind = str(outcome.get("kind") or "")
    if run_kind == "rejected":
        reason = str(prompt_result.get("reason") or prompt_result.get("code") or "prompt rejected")
        raise BuiltInHostError(
            f"OAR runtime '{runtime_id}' rejected turn prompt: {reason}",
            failure_kind="contract_rejected", native_session_id=resume_id,
        )
    if run_kind == "interrupted" or outcome_kind in {"aborted", "interrupted"}:
        timed_out = prompt_result.get("interrupted_by") == "timeout"
        raise BuiltInHostError(
            f"OAR runtime '{runtime_id}' turn was interrupted",
            failure_kind="executor_timeout" if timed_out else "contract_rejected",
            native_session_id=(native_session_id or None) if timed_out else resume_id,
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
            failure_kind=failure_kind, native_session_id=resume_id,
        )
    if run_kind != "ended" or outcome_kind != "completed":
        raise BuiltInHostError(
            f"OAR runtime '{runtime_id}' turn did not complete",
            failure_kind="contract_rejected", native_session_id=resume_id,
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


def _oar_event_indicates_compaction(event: object, session_id: str) -> bool:
    """The OAR host forwards the projected event for both root and child sessions."""
    if not isinstance(event, Mapping):
        return False
    kind = event.get("kind")
    if kind == "compaction_ended":
        return is_oar_root_event(event, session_id) and event.get("outcome") == "completed"
    if ("agentPath" in event or "sessionId" in event) and not is_oar_root_event(event, session_id):
        return False
    # Older adapters report a direct notification. Never interpret the contents of a tool event.
    tag = kind or event.get("type") or event.get("event") or event.get("method")
    if tag is None:
        return event.get("compacted") is True or event.get("compaction_observed") is True
    return isinstance(tag, str) and tag in _OAR_COMPACTION_EVENT_KINDS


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
    epoch: str,
) -> Any:
    if not native_session_id or not isinstance(authority.get("_work_identity"), Mapping):
        return None
    from .session_context import managed_session_model_delivery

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
    on_session_stored: Callable[[dict[str, Any]], None] | None = None,
    on_usage_observed: Callable[[Mapping[str, Any]], None] | None = None,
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
            native_session_id=resume_id,
        ) from exc

    session_key = str(opened["session_key"])
    observed_id = opened.get("native_session_id")
    native_session_id = observed_id if isinstance(observed_id, str) else ""

    def store_session(native_id: str, epoch: str) -> None:
        nonlocal original
        if not native_id:
            return

        def commit() -> None:
            nonlocal original
            original = _store_codex_cli_session(
                runtime_root, lineage=lineage, session_scope=session_scope, host="oar",
                session_id=native_id, goal_ref=request.get("goal_ref"), context_epoch=epoch,
                session_profile_digest=profile_digest, session_file=session_file,
                expected_document=original,
            )
            if original is not None and on_session_stored is not None:
                on_session_stored(original)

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
    # Reserve a cold generation in the binding before the prompt can run.
    # The offered context uses the last confirmed generation. Only a completed,
    # uncompacted Turn can make that generation eligible for the next delta.
    delivered_epoch = binding.get("context_epoch") if binding else None
    if not isinstance(delivered_epoch, str) or not BARE_SHA256_PATTERN.fullmatch(delivered_epoch):
        delivered_epoch = secrets.token_hex(32)
    reserved_epoch = secrets.token_hex(32)
    try:
        if resume_id and native_session_id != resume_id:
            raise BuiltInHostError(
                "OAR did not resume the selected native session",
                failure_kind="contract_rejected", native_session_id=resume_id,
            )
        store_session(native_session_id, reserved_epoch)

        def _observe_oar_event(event: object) -> None:
            nonlocal compaction_observed
            if _oar_event_indicates_compaction(event, native_session_id):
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
            epoch=delivered_epoch,
        )
        prompt_text = render_prompt(authority, deliver_model_input=deliver_model_input)
        prompt: dict[str, object] = {"sessionKey": session_key, "input": prompt_text}
        prompt_result = run_guarded_oar_turn(
            client, session_key, prompt, deadline=deadline, on_event=_observe_oar_event,
            launch_guard=launch_ctx if goal_admission is not None else None,
            check_running=check_running_cb, check_interval=_RUNNING_GOAL_CHECK_SECONDS,
            watcher_name=f"loopx-oar-turn-{resolved_runtime}-watch",
        )
    except FirstPartyHostRuntimeRejected:
        raise
    except OarHostError as exc:
        raise BuiltInHostError(
            f"OAR runtime '{resolved_runtime}' turn failed: {exc}",
            failure_kind=exc.failure_kind or "unknown",
            native_session_id=(native_session_id or None) if exc.failure_kind == "executor_timeout" else resume_id,
        ) from exc
    finally:
        try:
            deadline.close(client, session_key)
        except Exception:
            pass

    if goal_admission is not None:
        goal_admission.require_running(operation=f"oar_{resolved_runtime}_turn_complete")

    _require_oar_turn_completed(prompt_result, resolved_runtime, native_session_id, resume_id=resume_id)
    final_id = prompt_result.get("native_session_id")
    if final_id is not None and (not isinstance(final_id, str) or (native_session_id and final_id != native_session_id)):
        raise BuiltInHostError(
            "OAR native session identity changed during Turn",
            failure_kind="contract_rejected", native_session_id=resume_id,
        )
    compacted = (
        compaction_observed or prompt_result.get("compacted") is True
        or prompt_result.get("compaction_observed") is True
    )
    store_session(final_id or native_session_id, reserved_epoch if compacted else delivered_epoch)
    if on_usage_observed is not None:
        from .codex_cli import _observe_oar_codex_usage

        _observe_oar_codex_usage(
            prompt_result,
            model=model or (opened.get("model") if isinstance(opened.get("model"), str) else None),
            observe=on_usage_observed,
        )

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
    on_session_stored: Callable[[dict[str, Any]], None] | None = None,
    on_usage_observed: Callable[[Mapping[str, Any]], None] | None = None,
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
            on_session_stored=on_session_stored,
            on_usage_observed=on_usage_observed,
        )

    return _run


def choose_oar_todo(
    *, project: Path, admission: FirstPartyHostGoalAdmission | None, runtime_id: str,
    executable_path: str | None = None, model: str | None = None, reasoning_effort: str | None = None,
    timeout_seconds: float | None = None, input_text: str,
    admit_start: Callable[[], None] | None = None, on_dispatch: Callable[[], None] | None = None,
    oar_client: OarSessionClient | None = None,
) -> str:
    """Run a read-only OAR observation Turn to select one eligible Todo from `action_portfolio`."""
    from ..work_items.action_selection_contract import parse_todo_choice

    resolved_runtime, deadline, client = normalize_oar_turn_runtime_id(runtime_id), OarTurnDeadline(timeout_seconds), oar_client or default_oar_client()
    if admit_start is not None:
        admit_start()
    if admission is not None:
        admission.require_running(operation=f"oar_{resolved_runtime}_choice_open")
    open_params: dict[str, object] = {
        "runtimeId": resolved_runtime, "cwd": str(project.resolve()),
        "permissionMode": "read_only", "toolScope": "read_only",
        **({"executablePath": executable_path} if executable_path else {}),
        **({"model": model} if model else {}),
        **({"effort": reasoning_effort} if reasoning_effort else {}),
    }
    launch_ctx = (lambda: admission.launch_lifetime(operation=f"oar_{resolved_runtime}_choice_launch")) if admission is not None else nullcontext
    with launch_ctx():
        if on_dispatch is not None:
            on_dispatch()
        session_key = str(deadline.open(client, open_params, startup_timeout=120.0)["session_key"])
    try:
        prompt_result = run_guarded_oar_turn(
            client, session_key, {"sessionKey": session_key, "input": input_text}, deadline=deadline, on_event=lambda _: None,
            check_running=(lambda: admission.require_running(operation=f"oar_{resolved_runtime}_choice_running")) if admission is not None else None,
            check_interval=_RUNNING_GOAL_CHECK_SECONDS, watcher_name=f"loopx-oar-choice-{resolved_runtime}-watch",
        )
        _require_oar_turn_completed(prompt_result, resolved_runtime, "", resume_id=None)
        return str(parse_todo_choice(str(prompt_result.get("final_text") or prompt_result.get("text") or ""))["todo_id"])
    finally:
        with suppress(Exception):
            deadline.close(client, session_key)
