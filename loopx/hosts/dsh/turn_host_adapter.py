"""OAR-backed DeepSeek Harness (dsh) host adapter for the LoopX governed Turn contract.

Runs bounded DeepSeek Harness segments through LoopX's persistent Node 24
``OarSessionHost`` (``@botiverse/oar/runtimes/dsh``, requiring DSH >=0.2.1-rc.5)
with ``LOOPX_EXECUTION_ENGINE=legacy`` retaining the SDK transport and
``--dsh-runner`` retaining the explicit custom-script / hermetic test bypass, preserving the ``python -m loopx.hosts.dsh`` CLI contract.
"""
from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
import importlib.util
import json
import os
from pathlib import Path
import sys
from typing import Any, Literal, cast

from ...control_plane.turn_driver.execution_profile import (
    MANAGED_MODEL_DEFAULT,
    MANAGED_PROVIDER_DEFAULT,
    MANAGED_REASONING_EFFORT_DEFAULT,
    managed_execution_profile,
    managed_profile_unavailable_reason,
    require_supported_reasoning_effort,
)
from ...control_plane.turn_driver.host_binding import (
    DEFAULT_DSH_OUTPUT_TOKEN_LIMIT,
    dsh_output_token_budget,
)
from ...control_plane.turn_driver.host_candidate import (
    ACCEPTED_RESULT_KINDS as ACCEPTED_RESULT_KINDS,
    COMPLETED_PHASES as COMPLETED_PHASES,
    LOOPX_TURN_HOST_REQUEST_SCHEMA as LOOPX_TURN_HOST_REQUEST_SCHEMA,
    LOOPX_TURN_RESULT_SCHEMA as LOOPX_TURN_RESULT_SCHEMA,
    MATERIAL_KINDS as MATERIAL_KINDS,
    TEXT_LIMITS as TEXT_LIMITS,
    _canonical_hash,
    _mapping,
    assert_turn_host_request_version,
    build_result as _build_host_result,
    extract_action_text as extract_action_text,
    extract_turn_authority as extract_turn_authority,
    extract_turn_work_identity,
    parse_model_json as parse_model_json,
    render_prompt as render_prompt,
)
from ...control_plane.turn_driver.host_failure import BuiltInHostError
from ...entrypoint import pin_utf8_stdio
from ..dsh_capabilities import DSH_HOST_CAPABILITIES as DSH_HOST_CAPABILITIES
from ..oar_deadline import oar_timeout_ms
from ..oar_client import OarHostError, OarSessionClient, default_oar_client, oar_execution_engine_selected
from .host_failure_map import classify_dsh_failure, classify_dsh_terminal_reason
from .turn_session import DshSession as DshSession, DshSessionPreparer

DEFAULT_MODEL = MANAGED_MODEL_DEFAULT
DEFAULT_PROVIDER = MANAGED_PROVIDER_DEFAULT
DEFAULT_REASONING_EFFORT = MANAGED_REASONING_EFFORT_DEFAULT
DEFAULT_SESSION_ROOT_NAME = ".dsh-sessions"


def build_sdk_config(
    *,
    provider: str,
    model: str,
    reasoning_effort: str | None,
    workspace: Path,
    dsh_home: Path,
    max_tokens: int | None,
    cordis: Path | None,
    runtime_bin: str | None,
    request_timeout_seconds: float | None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Build kwargs for the current ``DeepSeekHarnessConfig`` surface.

    The current SDK config calls its explicit local runtime root ``dsh_home``;
    the adapter's legacy ``session_root`` spelling maps to that field. The
    runtime binary maps to ``dsh_bin`` and a cordis file rides as one
    ``patches`` entry. ``reasoning_effort`` rides the SDK's own field so the
    effort the operator configured reaches the provider request instead of
    staying a LoopX-side note.

    ``env`` carries caller-owned runtime variables, such as the dsh permission
    mode a Chat channel pins for its own segments. A caller that pins nothing
    passes ``None`` and the runtime keeps the operator's composed default.
    """

    config: dict[str, Any] = {
        "provider": provider,
        "model": model,
        "cwd": str(workspace),
        "dsh_home": str(dsh_home),
    }
    if reasoning_effort is not None:
        config["reasoning_effort"] = reasoning_effort
    if max_tokens is not None:
        config["max_tokens"] = max_tokens
    if cordis is not None:
        config["patches"] = (str(cordis.expanduser().resolve()),)
    if runtime_bin is not None:
        config["dsh_bin"] = runtime_bin
    if request_timeout_seconds is not None:
        config["request_timeout_seconds"] = request_timeout_seconds
    if env:
        config["env"] = dict(env)
    return config


class DshHostResultError(ValueError):
    """The runtime or an explicit runner returned an invalid result shape."""


def build_result(
    request: Mapping[str, Any],
    candidate: Mapping[str, Any] | None,
    *,
    fallback_reason: str = "",
) -> dict[str, Any]:
    if candidate is None and not fallback_reason:
        fallback_reason = (
            "DeepSeek Harness returned no typed JSON result; rerun or inspect the dsh session."
        )
    return _build_host_result(
        request, candidate, fallback_reason=fallback_reason, host_name="DeepSeek Harness",
    )


def build_oar_dsh_session_params(
    *,
    provider: str,
    model: str,
    reasoning_effort: str | None,
    workspace: Path,
    dsh_home: Path,
    max_tokens: int | None,
    cordis: Path | None,
    runtime_bin: str | None,
    env: Mapping[str, str] | None = None,
    resume_session_id: str | None = None,
) -> dict[str, Any]:
    """Build ``oar.open_session`` parameters for OAR's native ``dshRuntime``."""
    # OAR refuses arbitrary overlays because they can disable its native bridge.
    # The explicit legacy engine still forwards this patch to the DSH SDK.
    if cordis is not None:
        raise BuiltInHostError("dsh_cordis_requires_legacy_engine", failure_kind="contract_rejected")
    merged_env: dict[str, str] = dict(env or {})
    merged_env["DSH_HOME"] = str(dsh_home)
    if max_tokens is not None:
        merged_env.setdefault("DSH_MAX_TOKENS", str(max_tokens))
    permission_mode = (
        "read_only"
        if merged_env.get("DSH_PERMISSION_MODE", "").strip().lower() in {"read-only", "plan"}
        else "workspace_write"
    )
    params: dict[str, Any] = {
        "runtimeId": "dsh",
        "cwd": str(workspace),
        "permissionMode": permission_mode,
        "provider": provider,
        "model": model,
        "env": merged_env,
        "sessionLogUpload": "off",
    }
    if reasoning_effort is not None:
        params["effort"] = reasoning_effort
    if max_tokens is not None:
        params["maxTokens"] = max_tokens
    if runtime_bin is not None:
        params["executablePath"] = str(runtime_bin)
    if resume_session_id is not None:
        params["resume"] = resume_session_id
    return params


def _result_field(result: object, name: str) -> object:
    return result.get(name) if isinstance(result, Mapping) else getattr(result, name, None)


def _last_turn_end_reason(events: object) -> dict[str, Any] | None:
    if events is None:
        return None
    if not isinstance(events, Sequence) or isinstance(events, (str, bytes)):
        raise DshHostResultError("dsh runner events must be a sequence or null")
    if not all(isinstance(event, Mapping) for event in events):
        raise DshHostResultError("dsh runner events must contain only objects")
    for event in reversed(events):
        if event.get("type") != "turn/end":
            continue
        data = event.get("data")
        if not isinstance(data, Mapping):
            raise DshHostResultError("dsh turn/end event requires object data")
        reason = data.get("reason")
        if not isinstance(reason, Mapping) or not isinstance(reason.get("kind"), str):
            raise DshHostResultError("dsh turn/end event requires object reason with string kind")
        return dict(reason)
    return None


def normalize_runner_outcome(value: object) -> dict[str, Any]:
    if isinstance(value, str):
        return {"final_response": value, "finish_reason": None, "events": []}
    final_response = _result_field(value, "final_response")
    if not isinstance(final_response, str):
        raise DshHostResultError("dsh runner result requires string final_response")
    finish_reason = _result_field(value, "finish_reason")
    if finish_reason is not None and not isinstance(finish_reason, str):
        raise DshHostResultError("dsh runner finish_reason must be a string or null")
    raw_events = _result_field(value, "events")
    terminal_reason = _last_turn_end_reason(raw_events)
    terminal_kind = str(terminal_reason["kind"]) if terminal_reason is not None else None
    if finish_reason is None:
        finish_reason = terminal_kind
    elif terminal_kind is not None and terminal_kind != finish_reason:
        raise DshHostResultError("dsh runner finish_reason does not match the last turn/end reason")
    events = (
        []
        if raw_events is None
        else list(raw_events)
        if isinstance(raw_events, Sequence) and not isinstance(raw_events, (str, bytes))
        else []
    )
    return {"final_response": final_response, "finish_reason": finish_reason, "events": events}


def _oar_prompt_result_to_outcome(
    prompt_result: Mapping[str, Any],
    *,
    session_id: str,
) -> dict[str, Any]:
    run_kind = prompt_result.get("kind")
    if run_kind in {"rejected", "handled"}:
        raise BuiltInHostError("dsh_prompt_rejected", failure_kind="contract_rejected")
    if run_kind == "interrupted":
        raise BuiltInHostError(
            "dsh_turn_interrupted",
            failure_kind="executor_timeout" if prompt_result.get("interrupted_by") == "timeout" else "unknown",
        )
    text = str(prompt_result.get("text") or "")
    outcome = _mapping(prompt_result.get("outcome"))
    loopx_failure = _mapping(prompt_result.get("loopx_failure"))
    outcome_kind = str(outcome.get("kind") or "")
    if outcome_kind not in {"completed", "failed"}:
        raise BuiltInHostError("dsh_turn_not_completed")
    if outcome_kind == "failed":
        failure_class = str(outcome.get("failure") or "unknown")
        if failure_class == "limit_reached":
            return {
                "final_response": text,
                "finish_reason": "max-tokens",
                "events": [{"type": "turn/end", "data": {"reason": {"kind": "max-tokens"}}}],
                "session_id": session_id,
            }
        reason_payload: dict[str, Any] = {
            "kind": "error",
            "code": loopx_failure.get("failure_kind") or failure_class,
            "message": str(outcome.get("reason") or ""),
        }
        if isinstance(outcome.get("status"), int):
            reason_payload["status"] = outcome["status"]
        return {
            "final_response": text,
            "finish_reason": "error",
            "events": [{"type": "turn/end", "data": {"reason": reason_payload}}],
            "session_id": session_id,
        }
    return {
        "final_response": text,
        "finish_reason": "stop",
        "events": [{"type": "turn/end", "data": {"reason": {"kind": "stop"}}}],
        "session_id": session_id,
    }


def _run_legacy_dsh_turn(
    *,
    prompt: str,
    session_id: str | None,
    workspace: Path,
    session_root: Path,
    provider: str,
    model: str,
    reasoning_effort: str | None,
    max_tokens: int | None,
    cordis: Path | None,
    runtime_bin: str | None,
    request_timeout_seconds: float | None,
    env: Mapping[str, str] | None = None,
    resume_existing: bool = False,
    confirm_resume: Callable[[], None] | None = None,
    store_created_session: Callable[[str], None] | None = None,
    before_prompt: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Run one bounded DeepSeek Harness session through the Python SDK.

    Returns the terminal outcome (final response, finish reason, events)
    instead of only the final response: the SDK reports provider failures
    through ``RunResult.finish_reason`` and the last ``turn/end`` event
    rather than raising a Python exception.
    """

    try:
        from deepseek_harness import DeepSeekHarness, DeepSeekHarnessConfig
    except ImportError as exc:
        raise RuntimeError(
            "deepseek-harness-sdk is required; install it with "
            "`python -m pip install 'loopx[deepseek-harness]'`"
        ) from exc

    config = build_sdk_config(
        provider=provider,
        model=model,
        reasoning_effort=(
            require_supported_reasoning_effort(reasoning_effort)
            if reasoning_effort is not None
            else None
        ),
        workspace=workspace,
        dsh_home=session_root,
        max_tokens=max_tokens,
        cordis=cordis,
        runtime_bin=runtime_bin,
        request_timeout_seconds=request_timeout_seconds,
        env=env,
    )
    with DeepSeekHarness(DeepSeekHarnessConfig(**config)) as harness:
        if resume_existing:
            if session_id is None:
                raise BuiltInHostError("dsh_session_binding_missing", failure_kind="contract_rejected")
            try:
                session = harness.resume_session(session_id)
                if session.id != session_id:
                    raise ValueError("DSH restored a different session")
            except Exception as exc:  # noqa: BLE001 - never send input after a failed restore
                raise BuiltInHostError(
                    "dsh_session_restore_failed", failure_kind="contract_rejected",
                ) from exc
            if confirm_resume is not None:
                confirm_resume()
            if before_prompt is not None:
                before_prompt()
            result = session.run(prompt)
        else:
            if before_prompt is not None:
                before_prompt()
            result = harness.run(prompt, session_id=session_id)
    outcome = normalize_runner_outcome(result)
    if resume_existing or store_created_session is not None:
        if getattr(result, "session_id", None) != session_id:
            raise DshHostResultError("DSH returned a different session")
    # A proven new SDK session may be bound after the owned runtime has flushed
    # its history. A failed start must not adopt an unbound historical ID.
    if store_created_session is not None and terminal_error_reason(outcome) is None:
        store_created_session(result.session_id)
    return outcome


def run_dsh_turn(
    *,
    prompt: str,
    session_id: str | None,
    workspace: Path,
    session_root: Path,
    provider: str,
    model: str,
    reasoning_effort: str | None,
    max_tokens: int | None,
    cordis: Path | None,
    runtime_bin: str | None,
    request_timeout_seconds: float | None,
    env: Mapping[str, str] | None = None,
    resume_existing: bool = False,
    confirm_resume: Callable[[], None] | None = None,
    store_created_session: Callable[[str], None] | None = None,
    before_prompt: Callable[[], None] | None = None,
    oar_client: OarSessionClient | None = None,
) -> dict[str, Any]:
    """Run one bounded turn with the selected OAR or legacy SDK transport."""
    if oar_client is None and not oar_execution_engine_selected():
        return _run_legacy_dsh_turn(
            prompt=prompt, session_id=session_id, workspace=workspace,
            session_root=session_root, provider=provider, model=model,
            reasoning_effort=reasoning_effort, max_tokens=max_tokens, cordis=cordis,
            runtime_bin=runtime_bin, request_timeout_seconds=request_timeout_seconds,
            env=env, resume_existing=resume_existing, confirm_resume=confirm_resume,
            store_created_session=store_created_session, before_prompt=before_prompt,
        )
    validated_effort = (
        require_supported_reasoning_effort(reasoning_effort)
        if reasoning_effort is not None
        else None
    )
    if resume_existing and not session_id:
        raise BuiltInHostError("dsh_session_binding_missing", failure_kind="contract_rejected")
    open_params = build_oar_dsh_session_params(
        provider=provider,
        model=model,
        reasoning_effort=validated_effort,
        workspace=workspace,
        dsh_home=session_root,
        max_tokens=max_tokens,
        cordis=cordis,
        runtime_bin=runtime_bin,
        env=env,
        resume_session_id=session_id if resume_existing else None,
    )
    client = oar_client or default_oar_client()
    try:
        opened = client.open_session(open_params)
    except OarHostError as exc:
        if exc.code in {"oar_runtime_unavailable", "oar_dsh_output_token_limit_unsupported"}:
            raise BuiltInHostError(exc.code, failure_kind="contract_rejected") from exc
        if resume_existing:
            raise BuiltInHostError(
                "dsh_session_restore_failed", failure_kind="contract_rejected",
            ) from exc
        raise
    session_key = str(opened["session_key"])
    native_session_id = opened.get("native_session_id")
    try:
        if not isinstance(native_session_id, str) or not native_session_id.strip():
            if resume_existing or store_created_session is not None or not session_id:
                raise BuiltInHostError("dsh_session_identity_missing", failure_kind="contract_rejected")
            native_session_id = session_id
        if resume_existing and native_session_id != session_id:
            raise BuiltInHostError("dsh_session_restore_failed", failure_kind="contract_rejected")
        if confirm_resume is not None:
            confirm_resume()
        if before_prompt is not None:
            before_prompt()
        prompt_payload: dict[str, object] = {"sessionKey": session_key, "input": prompt}
        if request_timeout_seconds is not None:
            prompt_payload["timeoutMs"] = oar_timeout_ms(request_timeout_seconds)
        try:
            prompt_result = client.prompt_stream(
                prompt_payload,
                timeout=(request_timeout_seconds + 15.0) if request_timeout_seconds is not None else None,
            )
        except OarHostError as exc:
            if exc.code == "oar_dsh_output_token_limit_unsupported":
                raise BuiltInHostError(exc.code, failure_kind="contract_rejected") from exc
            raise
    finally:
        try:
            client.close_session(session_key)
        except Exception:
            pass
    outcome = normalize_runner_outcome(
        _oar_prompt_result_to_outcome(prompt_result, session_id=native_session_id)
    )
    if store_created_session is not None and terminal_error_reason(outcome) is None:
        store_created_session(native_session_id)
    return outcome


def terminal_error_reason(outcome: Mapping[str, Any]) -> dict[str, Any] | None:
    reason: dict[str, Any] | None = None
    for event in reversed(list(outcome.get("events") or [])):
        if not isinstance(event, Mapping) or event.get("type") != "turn/end":
            continue
        candidate = _mapping(_mapping(event.get("data")).get("reason"))
        if candidate:
            reason = candidate
        break
    if reason is not None and reason.get("kind") == "error":
        return reason
    if outcome.get("finish_reason") == "error":
        return {"kind": "error"}
    return None


def terminal_output_budget_state(
    outcome: Mapping[str, Any],
) -> Literal["partial", "no_final"] | None:
    if outcome.get("finish_reason") != "max-tokens":
        return None
    final_response = outcome.get("final_response")
    return "partial" if isinstance(final_response, str) and final_response.strip() else "no_final"


def load_dsh_runner(path: Path) -> Callable[..., object]:
    """Load an explicit ``--dsh-runner`` script exposing ``run_dsh_turn``."""
    spec = importlib.util.spec_from_file_location("dsh_turn_runner", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load dsh runner: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    runner = getattr(module, "run_dsh_turn", None)
    if not callable(runner):
        raise DshHostResultError(f"{path} must define callable run_dsh_turn(...)")
    return cast(Callable[..., object], runner)


def resolve_dsh_home(workspace: Path, configured: Path | None = None) -> Path:
    if configured is not None:
        return configured.expanduser().resolve()
    environment = os.environ.get("DSH_HOME", "").strip()
    if environment:
        return Path(environment).expanduser().resolve()
    return (workspace / ".local" / DEFAULT_SESSION_ROOT_NAME).expanduser().resolve()


@dataclass(frozen=True)
class DshHostConfig:
    workspace: Path
    provider: str | None = None
    model: str | None = None
    reasoning_effort: str | None = None
    max_tokens: int | None = DEFAULT_DSH_OUTPUT_TOKEN_LIMIT
    dsh_home: Path | None = None
    cordis: Path | None = None
    runtime_bin: str | None = None
    request_timeout_seconds: float | None = None
    dsh_runner: Path | None = None
    env: Mapping[str, str] | None = None
    decision_capture_dir: Path | None = None

    def resolved_profile(self) -> dict[str, Any]:
        return managed_execution_profile(
            provider=self.provider, model=self.model, reasoning_effort=self.reasoning_effort,
        )


def _work_identity(
    request: Mapping[str, Any], *, authority: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if "work_contract" in request:
        if authority is None:
            return extract_turn_work_identity(request)
        identity = authority.get("_work_identity")
        if not isinstance(identity, Mapping):
            raise ValueError("complete Turn work identity is unavailable")
        return dict(identity)
    envelope = _mapping(request.get("turn_envelope"))
    selected = _mapping(_mapping(envelope.get("action")).get("selected_todo"))
    return {"goal_id": envelope.get("goal_id"), "agent_id": envelope.get("agent_id"),
            "todo_id": selected.get("todo_id")}


def _derive_session_id(
    request: Mapping[str, Any], turn_key: str, *, work_identity: Mapping[str, Any] | None = None,
) -> str:
    context_policy = _mapping(_mapping(request.get("session")).get("context_policy"))
    if context_policy.get("mode") == "fresh":
        return "dsh-iteration-v1-" + _canonical_hash([turn_key]).removeprefix("sha256:")
    identity = _work_identity(request) if work_identity is None else work_identity
    lineage = [value if value else None for value in (identity.get(k) for k in ("goal_id", "agent_id", "todo_id"))]
    if any(lineage):
        goal_instance_id = _mapping(request.get("goal_ref")).get("goal_instance_id")
        if goal_instance_id:
            return "dsh-lineage-v2-" + _canonical_hash([*lineage, goal_instance_id]).removeprefix("sha256:")
        return "dsh-lineage-v1-" + _canonical_hash(lineage).removeprefix("sha256:")
    return f"dsh-{turn_key.removeprefix('sha256:')[:24]}"


def _execute_turn_host_request(
    request: Mapping[str, Any],
    authority: Mapping[str, Any],
    *,
    config: DshHostConfig,
    terminal_errors_as_host_failure: bool,
    prepare_session: DshSessionPreparer | None = None,
    before_prompt: Callable[[], None] | None = None,
    warn: Callable[[str], None] | None = None,
    detail_read_instruction: str | None = None,
) -> dict[str, Any]:
    workspace = config.workspace.expanduser().resolve()
    dsh_home = resolve_dsh_home(workspace, config.dsh_home)
    work_identity = _work_identity(request, authority=authority)
    session_id = _derive_session_id(request, str(request.get("turn_key") or ""), work_identity=work_identity)
    profile = config.resolved_profile()
    if managed_profile_unavailable_reason(profile) is not None:
        raise BuiltInHostError("dsh_execution_profile_rejected", failure_kind="contract_rejected")
    output_token_budget = dsh_output_token_budget(config.max_tokens)
    if not output_token_budget["valid"]:
        raise BuiltInHostError("dsh_output_token_limit_rejected", failure_kind="contract_rejected")

    try:
        prompt = render_prompt(authority, detail_read_instruction=detail_read_instruction)
        runner = load_dsh_runner(config.dsh_runner.expanduser().resolve()) if config.dsh_runner else run_dsh_turn
        runner_arguments: dict[str, Any] = {
            "prompt": prompt,
            "session_id": session_id,
            "workspace": workspace,
            "session_root": dsh_home,
            "provider": str(profile["provider"]),
            "model": str(profile["model"]),
            "reasoning_effort": str(profile["reasoning_effort"]),
            "max_tokens": output_token_budget["max_tokens"],
            "cordis": config.cordis,
            "runtime_bin": config.runtime_bin,
            "request_timeout_seconds": config.request_timeout_seconds,
        }
        if config.dsh_runner is None:
            runner_arguments["env"] = {
                **dict(config.env or {}),
                "LOOPX_TURN_KEY": str(request.get("turn_key") or ""),
                "LOOPX_TURN_GOAL_ID": str(work_identity.get("goal_id") or ""),
                "LOOPX_TURN_AGENT_ID": str(work_identity.get("agent_id") or ""),
                "LOOPX_TURN_TODO_ID": str(work_identity.get("todo_id") or ""),
                "LOOPX_TURN_WORKSPACE": str(workspace),
            }
            if prepare_session is not None:
                session = prepare_session(request, work_identity, runner_arguments)
                if session is None and _mapping(request.get("session")).get("action") == "start_new":
                    # The SDK allocates a fresh ID for every unbound launch, including retries.
                    # A failed prompt may already have created native session history.
                    runner_arguments["session_id"] = None
                if session is not None:
                    runner_arguments.update(session.runner_options())
            if before_prompt is not None:
                runner_arguments["before_prompt"] = before_prompt
        dsh_home.mkdir(parents=True, exist_ok=True)
        outcome = normalize_runner_outcome(runner(**runner_arguments))
    except BuiltInHostError:
        raise
    except DshHostResultError as exc:
        raise BuiltInHostError("dsh_host_result_rejected", failure_kind="contract_rejected") from exc
    except Exception as exc:  # noqa: BLE001
        raise BuiltInHostError("dsh_execution_failed", failure_kind=classify_dsh_failure(exc)) from exc

    failure_reason = terminal_error_reason(outcome)
    if failure_reason is not None and terminal_errors_as_host_failure:
        raise BuiltInHostError("dsh_execution_failed", failure_kind=classify_dsh_terminal_reason(failure_reason))

    output_budget_state = terminal_output_budget_state(outcome)
    if output_budget_state is not None:
        reason = f"dsh_output_budget_exhausted_{output_budget_state}"
        if terminal_errors_as_host_failure:
            raise BuiltInHostError(reason, failure_kind="output_budget_exhausted")
        return build_result(
            request,
            {
                "result_kind": "iteration_failed",
                "classification": reason,
                "summary": "DeepSeek Harness exhausted the per-request output budget before a trustworthy typed result was available.",
                "next_action": "Inspect the retained local session and start a fresh bounded recovery only with an explicit remaining budget and reusable evidence; do not blindly rerun the request.",
                "vision_unchanged_reason": "the token-limited host response was not admitted as progress",
            },
        )

    try:
        candidate = parse_model_json(outcome["final_response"])
        if candidate is None and warn is not None:
            warn("adapter: dsh final response did not contain a JSON result object")
        return build_result(
            request, candidate, fallback_reason="dsh returned no typed JSON result; inspect the local dsh session",
        )
    except Exception as exc:  # noqa: BLE001
        raise BuiltInHostError("dsh_host_result_rejected", failure_kind="contract_rejected") from exc


def run_dsh_host(
    request: Mapping[str, Any],
    *,
    config: DshHostConfig,
    prepare_session: DshSessionPreparer | None = None,
    before_prompt: Callable[[], None] | None = None,
) -> dict[str, Any]:
    try:
        if not isinstance(request, Mapping):
            raise ValueError("Host request must be an object")
        assert_turn_host_request_version(request)
    except ValueError as exc:
        raise BuiltInHostError("dsh_request_schema_mismatch", failure_kind="contract_rejected") from exc
    try:
        authority = extract_turn_authority(request)
    except ValueError as exc:
        raise BuiltInHostError("dsh_turn_authority_rejected", failure_kind="contract_rejected") from exc
    detail_read_instruction = None
    with ExitStack() as cleanup:
        if config.decision_capture_dir is not None:
            from .context_pages import (
                DSH_CAPTURE_READ_INSTRUCTION,
                DSH_CAPTURE_RECOVERY_INSTRUCTION,
                dsh_context_pages,
            )

            delivery = cleanup.enter_context(
                dsh_context_pages(request, capture_dir=config.decision_capture_dir)
            )
            if delivery is not None:
                reader, native_read = delivery
                model_input = authority["_model_input"]
                detail = {**model_input["detail_ref"], "full_decision": reader}
                detail_read_instruction = DSH_CAPTURE_RECOVERY_INSTRUCTION
                if native_read is not None:
                    detail["dsh_read"] = native_read
                    detail_read_instruction += DSH_CAPTURE_READ_INSTRUCTION
                authority = {**authority, "_model_input": {**model_input, "detail_ref": detail}}
        return _execute_turn_host_request(
            request,
            authority,
            config=config,
            terminal_errors_as_host_failure=True,
            prepare_session=prepare_session,
            before_prompt=before_prompt,
            detail_read_instruction=detail_read_instruction,
        )


def main(argv: Sequence[str] | None = None) -> int:
    if argv is None:
        pin_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", default=None)
    parser.add_argument("--model", default=None)
    parser.add_argument("--reasoning-effort", default=None)
    parser.add_argument("--max-tokens", type=int, default=DEFAULT_DSH_OUTPUT_TOKEN_LIMIT)
    parser.add_argument("--workspace", default=os.getcwd())
    parser.add_argument("--dsh-home", "--session-root", dest="dsh_home", default=None)
    parser.add_argument("--cordis", default=None)
    parser.add_argument("--runtime-bin", default=None)
    parser.add_argument("--request-timeout-seconds", type=float, default=None)
    parser.add_argument("--dsh-runner", default=None)
    args = parser.parse_args(argv)

    try:
        request = json.load(sys.stdin)
        if not isinstance(request, dict):
            raise ValueError("Host request must be an object")
        assert_turn_host_request_version(request)
        authority = extract_turn_authority(request)
    except (json.JSONDecodeError, ValueError) as exc:
        print(f"adapter: invalid LoopX Turn host request: {exc}", file=sys.stderr)
        return 2

    config = DshHostConfig(
        workspace=Path(args.workspace),
        provider=args.provider,
        model=args.model,
        reasoning_effort=args.reasoning_effort,
        max_tokens=args.max_tokens,
        dsh_home=Path(args.dsh_home) if args.dsh_home else None,
        cordis=Path(args.cordis).expanduser().resolve() if args.cordis else None,
        runtime_bin=args.runtime_bin,
        request_timeout_seconds=args.request_timeout_seconds,
        dsh_runner=Path(args.dsh_runner) if args.dsh_runner else None,
    )
    try:
        result = _execute_turn_host_request(
            request,
            authority,
            config=config,
            terminal_errors_as_host_failure=False,
            warn=lambda message: print(message, file=sys.stderr),
        )
    except BuiltInHostError as exc:
        cause = exc.__cause__
        detail = f"{type(cause).__name__}: {cause}" if cause is not None else exc.reason
        print(f"adapter: dsh execution failed: {detail}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
