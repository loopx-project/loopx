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
from pathlib import Path
import threading
from typing import Any

from ...hosts.oar_client import OarHostError, OarSessionClient, default_oar_client
from ..goals.first_party_host_admission import (
    FirstPartyHostGoalAdmission,
    FirstPartyHostRuntimeRejected,
)
from .host_candidate import (
    assert_turn_host_request_version,
    build_result as build_host_result,
    parse_model_json,
    render_prompt,
)
from .host_failure import BuiltInHostError

OAR_TURN_RUNTIME_CHOICES: tuple[str, ...] = (
    "codex",
    "claude",
    "dsh",
    "pi",
    "pi-durable",
    "opencode",
    "antigravity",
    "kimi",
    "qwen",
    "devin",
    "factory",
    "grok",
    "codebuddy",
    "qoder",
    "bottega",
    "cursor",
)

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


def _session_store_path(runtime_root: Path, *, goal_id: str, agent_id: str, todo_id: str, runtime_id: str) -> Path:
    key = hashlib.sha256(f"{goal_id}\0{agent_id}\0{todo_id}\0{runtime_id}".encode("utf-8")).hexdigest()[:32]
    return runtime_root / "oar_turn_sessions" / f"{key}.json"


def _load_saved_session_id(path: Path) -> str | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    raw = payload.get("native_session_id") if isinstance(payload, dict) else None
    return raw.strip() if isinstance(raw, str) and raw.strip() else None


def _save_session_id(path: Path, *, native_session_id: str, runtime_id: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps({"runtime_id": runtime_id, "native_session_id": native_session_id}) + "\n",
        encoding="utf-8",
    )
    tmp.replace(path)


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
    timeout_seconds: float = 1800.0,
) -> dict[str, Any]:
    """Execute one governed LoopX Turn on any OAR runtime via ``OarSessionHost``."""
    assert_turn_host_request_version(request)
    resolved_runtime = normalize_oar_turn_runtime_id(
        runtime_id,
        allow_scripted=(oar_client is not None),
    )
    if permission_mode not in {"read_only", "workspace_write"}:
        raise ValueError(f"Unsupported OAR turn permission_mode: {permission_mode}")

    client = oar_client or default_oar_client()
    turn_envelope = request.get("turn_envelope")
    envelope_map = turn_envelope if isinstance(turn_envelope, Mapping) else {}
    goal_id = str(envelope_map.get("goal_id") or "")
    agent_id = str(envelope_map.get("agent_id") or "")
    action = envelope_map.get("action")
    selected_todo = action.get("selected_todo") if isinstance(action, Mapping) else None
    todo_id = str(selected_todo.get("todo_id") or "") if isinstance(selected_todo, Mapping) else ""
    session_action = str((request.get("session") or {}).get("action") or "start")
    store_path = _session_store_path(
        runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        todo_id=todo_id,
        runtime_id=resolved_runtime,
    )
    resume_id = _load_saved_session_id(store_path) if session_action == "resume" else None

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
            opened = client.open_session(open_params, timeout=max(30.0, min(timeout_seconds, 120.0)))
    except FirstPartyHostRuntimeRejected:
        raise
    except OarHostError as exc:
        raise BuiltInHostError(
            f"OAR runtime '{resolved_runtime}' failed to start session: {exc}",
            failure_kind=exc.failure_kind or "contract_rejected",
        ) from exc

    session_key = str(opened["session_key"])
    native_session_id = str(opened.get("native_session_id") or session_key)
    _save_session_id(store_path, native_session_id=native_session_id, runtime_id=resolved_runtime)

    prompt_text = render_prompt(request)
    stop_watch = threading.Event()
    admission_error: list[BaseException] = []

    def _watch_admission() -> None:
        while not stop_watch.wait(_RUNNING_GOAL_CHECK_SECONDS):
            if goal_admission is None:
                return
            try:
                goal_admission.require_running(operation=f"oar_{resolved_runtime}_turn_running")
            except BaseException as exc:  # noqa: BLE001
                admission_error.append(exc)
                try:
                    client.abort(session_key)
                except Exception:
                    pass
                return

    watcher: threading.Thread | None = None
    if goal_admission is not None:
        watcher = threading.Thread(
            target=_watch_admission,
            name=f"loopx-oar-turn-{resolved_runtime}-watch",
            daemon=True,
        )
        watcher.start()

    try:
        prompt_result = client.prompt_stream(
            {
                "sessionKey": session_key,
                "input": prompt_text,
                "timeoutMs": int(max(1.0, timeout_seconds) * 1000),
            },
            timeout=timeout_seconds + 15.0,
            launch_guard=launch_ctx if goal_admission is not None else None,
        )
    except FirstPartyHostRuntimeRejected:
        raise
    except OarHostError as exc:
        if admission_error:
            raise admission_error[0] from exc
        raise BuiltInHostError(
            f"OAR runtime '{resolved_runtime}' turn failed: {exc}",
            failure_kind=exc.failure_kind or "runtime_error",
        ) from exc
    finally:
        stop_watch.set()
        if watcher is not None:
            watcher.join(timeout=2.0)
        try:
            client.close_session(session_key)
        except Exception:
            pass

    if admission_error:
        raise admission_error[0]
    if goal_admission is not None:
        goal_admission.require_running(operation=f"oar_{resolved_runtime}_turn_complete")

    run_kind = str(prompt_result.get("kind") or "")
    raw_outcome = prompt_result.get("outcome")
    outcome: dict[str, Any] = raw_outcome if isinstance(raw_outcome, dict) else {}
    outcome_kind = str(outcome.get("kind") or "")
    if run_kind == "rejected":
        reason = str(prompt_result.get("reason") or prompt_result.get("code") or "prompt rejected")
        raise BuiltInHostError(
            f"OAR runtime '{resolved_runtime}' rejected turn prompt: {reason}",
            failure_kind="contract_rejected",
        )
    if run_kind == "interrupted" or outcome_kind in {"aborted", "interrupted"}:
        raise BuiltInHostError(
            f"OAR runtime '{resolved_runtime}' turn was interrupted",
            failure_kind="executor_timeout"
            if prompt_result.get("interrupted_by") == "timeout"
            else "interrupted",
        )
    if outcome_kind == "failed":
        raw_failure = prompt_result.get("loopx_failure")
        failure_kind = (
            str(raw_failure.get("failure_kind") or "runtime_error")
            if isinstance(raw_failure, dict)
            else "runtime_error"
        )
        raise BuiltInHostError(
            str(outcome.get("reason") or f"OAR runtime '{resolved_runtime}' turn failed"),
            failure_kind=failure_kind,
        )

    final_native_id = str(prompt_result.get("native_session_id") or native_session_id)
    if final_native_id:
        _save_session_id(store_path, native_session_id=final_native_id, runtime_id=resolved_runtime)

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
    result["session"] = {
        "session_id": final_native_id,
        "runtime_id": resolved_runtime,
    }
    return result


def build_oar_turn_host_runner(
    args: Any,
    *,
    runtime_root: Path,
    registry_path: Path,
    project: Path,
    goal_ref: Mapping[str, Any] | None = None,
    goal_admission: FirstPartyHostGoalAdmission | None = None,
    current_launch_decision: Callable[[], Mapping[str, Any]] | None = None,
) -> Callable[[Mapping[str, Any]], dict[str, Any]]:
    """Create a ``host_runner`` callable for ``loopx turn run-once --host oar``."""
    raw_runtime = getattr(args, "oar_runtime", None) or ""
    runtime_id = normalize_oar_turn_runtime_id(raw_runtime)
    sandbox = str(getattr(args, "oar_sandbox", None) or "workspace-write")
    permission_mode = "read_only" if sandbox == "read-only" else "workspace_write"
    model = getattr(args, "oar_model", None)
    reasoning_effort = getattr(args, "oar_reasoning_effort", None)
    executable_path = getattr(args, "oar_executable", None)
    timeout_seconds = float(getattr(args, "host_timeout_seconds", None) or 1800.0)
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
