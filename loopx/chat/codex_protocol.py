"""Codex app-server protocol errors, host-tool gates, and stream helpers.

Keeps stateless error classification, endpoint/toolchain gate builders,
model-catalog compatibility probing, and low-level JSON-RPC line/event
extractors separated from :class:`loopx.chat_agent.CodexChatAgentSession`.
"""
from __future__ import annotations

import json
import os
import queue
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from ..hosts.errors import CodexChatAgentError as CodexChatAgentError


class CodexChatTimeoutError(CodexChatAgentError):
    pass


class _LegacyModelCatalogSchemaError(RuntimeError):
    pass


def _host_tool_gate(summary: str, next_action: str) -> dict[str, str]:
    return {
        "kind": "host_tool_gate",
        "summary": summary,
        "next_action": next_action,
    }


# One typed endpoint-unavailability error plus the next step for each reason the
# executor readback can publish. A surface that cannot serve a request names the
# blocking fact and what clears it, so an operator never has to infer why an
# endpoint that is listed as a capability refused the session.
AGENT_ENDPOINT_UNAVAILABLE = "agent_endpoint_unavailable"
AGENT_ENDPOINT_NEXT_ACTIONS = {
    "oar_read_only_unavailable": "Select a Core Chat endpoint that supports read-only sessions.",
    "antigravity_unavailable": (
        "Open Antigravity and sign in to its local Language Server, then retry this session."
    ),
    "oar_dsh_runtime_unavailable": (
        "Run `loopx doctor` in the LoopX Chat service environment. Check the OAR host and the supported "
        "DeepSeek Harness executable selected by OAR_DSH_BIN or dsh on PATH."
    ),
    "dsh_runtime_unavailable": (
        "The LoopX Chat service interpreter cannot import deepseek_harness. "
        "Run `loopx doctor` in that service environment and check python.executable; "
        "install `loopx[deepseek-harness]` in the same environment, then restart LoopX Chat."
    ),
    "operator_credential_unconfigured": (
        "Set the managed executor credential (DEEPSEEK_API_KEY, with "
        "DEEPSEEK_BASE_URL when the endpoint is not the provider default) in the "
        "LoopX Chat service environment, then restart it."
    ),
    "invalid_reasoning_effort": (
        "Fix the configured reasoning effort (LOOPX_MANAGER_REASONING_EFFORT or "
        "LOOPX_TURN_REASONING_EFFORT) and restart LoopX Chat."
    ),
}


def agent_endpoint_error(agent_id: str, *, reason: str = "") -> CodexChatAgentError | ValueError:
    """Return the typed error for an Agent id this runtime cannot serve.

    A known blocking reason becomes a typed host-tool gate with an actionable
    next step; an unrestricted id keeps the existing untyped fallback.
    """

    if reason:
        return CodexChatAgentError(
            f"The Agent endpoint '{agent_id}' cannot serve this request: {reason}.",
            error_code=AGENT_ENDPOINT_UNAVAILABLE,
            gate=_host_tool_gate(
                f"'{agent_id}' is unavailable: {reason}.",
                AGENT_ENDPOINT_NEXT_ACTIONS.get(
                    reason,
                    "Select another Agent endpoint for this session.",
                ),
            ),
        )
    return ValueError(f"unknown Agent endpoint: {agent_id}")


def _approval_gate(summary: str) -> dict[str, str]:
    return {
        "kind": "approval_gate",
        "summary": summary,
        "next_action": "Review the request in the active host before continuing.",
    }


def _workspace_system_tools(config: dict[str, Any], profile_id: str) -> dict[str, Any]:
    """Adapt Core's workspace profile to public native macOS dependencies.

    Apple's /usr/bin/git dispatches through Xcode, outside Codex's minimal
    system roots. Discover the installed toolchain in the trusted host, never
    from project configuration, inherited DEVELOPER_DIR or the user's PATH.
    """
    if sys.platform != "darwin":
        return config
    try:
        selected = subprocess.run(
            ["/usr/bin/xcode-select", "--print-path"], cwd="/",
            env={"PATH": os.defpath}, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, encoding="utf-8", timeout=2, check=False,
        )
        root = Path(selected.stdout.strip())
        if selected.returncode or root not in {
            Path("/Library/Developer/CommandLineTools"),
            Path("/Applications/Xcode.app/Contents/Developer"),
        }:
            return config
        binary = root / "usr/bin/git"
        # A writable ancestor can replace an otherwise root-owned descendant.
        # Check the complete canonical chain, including effective ACL access.
        for path in (binary, *binary.parents):
            metadata = path.stat()
            expected_type = stat.S_ISREG if path == binary else stat.S_ISDIR
            if (path.resolve() != path or metadata.st_uid != 0
                    or metadata.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
                    or os.access(path, os.W_OK)
                    or not expected_type(metadata.st_mode)):
                return config
        if not os.access(binary, os.X_OK):
            return config
    except (OSError, subprocess.TimeoutExpired):
        # Optional native dependency discovery must not open a private path or
        # change the profile when developer tools are missing or unsupported.
        return config
    profiles = config["permissions"]
    profile = profiles[profile_id]
    environment = config["shell_environment_policy"]
    return {
        **config,
        "permissions": {**profiles, profile_id: {
            **profile, "filesystem": {**profile["filesystem"], str(root): "read"},
        }},
        "shell_environment_policy": {**environment, "set": {
            **environment["set"],
            "PATH": str(binary.parent) + os.pathsep + environment["set"]["PATH"],
        }},
    }


def _retry_error_details(error: Any) -> dict[str, Any]:
    """Keep the app-server v2 discriminator, not its private error prose.

    These are provider protocol values, not Core failure classifications. An
    unknown shape keeps the existing generic retry phase and retry behavior.
    """
    info = error.get("codexErrorInfo") if isinstance(error, dict) else None
    if isinstance(info, str):
        if info not in {
            "contextWindowExceeded", "sessionBudgetExceeded", "usageLimitExceeded",
            "rateLimitExceeded", "flexUnavailable", "serverOverloaded", "cyberPolicy",
            "misalignmentPolicyViolation", "tooManyDenials", "internalServerError",
            "unauthorized", "badRequest", "threadRollbackFailed", "sandboxError", "other",
        }:
            return {}
        safe_info: Any = info
    elif isinstance(info, dict) and len(info) == 1:
        variant, detail = next(iter(info.items()))
        if not isinstance(detail, dict):
            return {}
        if variant in {
            "httpConnectionFailed", "responseStreamConnectionFailed",
            "responseStreamDisconnected", "responseTooManyFailedAttempts",
        }:
            safe_detail: dict[str, Any] = {}
            status = detail.get("httpStatusCode")
            if "httpStatusCode" in detail and (
                status is None or (type(status) is int and 0 <= status <= 65535)
            ):
                safe_detail["httpStatusCode"] = status
        elif (
            variant == "activeTurnNotSteerable"
            and isinstance(detail.get("turnKind"), str)
            and detail["turnKind"] in {"review", "compact"}
        ):
            safe_detail = {"turnKind": detail["turnKind"]}
        else:
            return {}
        safe_info = {variant: safe_detail}
    else:
        return {}
    return {"retry": {"codex_error_info": safe_info}}


def _routing_discovery_timeout(error: Any) -> bool:
    # A fixed native provider diagnostic, never a substring/prose retry grant.
    return (isinstance(error, dict) and error.get("codexErrorInfo") == "other"
            and error.get("message") in (
                "workspace routing discovery timed out",
                "Error running remote compact task: workspace routing discovery timed out",
                "workspace routing discovery failed",
                "Error running remote compact task: workspace routing discovery failed",
            ))


def _terminal_turn_error(error: Any, fallback: str) -> CodexChatAgentError:
    """Project only the app-server's typed error, never its arbitrary prose."""
    info = error.get("codexErrorInfo") if isinstance(error, dict) else None
    if _routing_discovery_timeout(error):
        failure = CodexChatAgentError(
            "Codex 上游工作区路由暂时不可用，本轮未完成。",
            error_code="upstream_transport_failure",
            gate=_host_tool_gate(
                "Codex 上游工作区路由暂时不可用，本轮未完成。",
                "保留原请求；仅在独立核验原生执行项、原消息和授权后允许有界接续。",
            ),
        )
        failure.native_routing_timeout = True
        return failure
    # Some Responses providers return a structured error without an HTTP
    # status. The typed error still identifies a rejected request; arbitrary
    # nested prose may contain private request details and is never projected.
    if info == "other" and isinstance(error.get("message"), str):
        try:
            upstream = json.loads(error["message"])
        except (TypeError, ValueError):
            upstream = None
        if (
            isinstance(upstream, dict)
            and ("status" not in upstream or (
                type(upstream["status"]) is int and upstream["status"] == 400
            ))
            and isinstance(upstream.get("error"), dict)
            and upstream["error"].get("type") == "invalid_request_error"
        ):
            summary = "Codex 上游拒绝了本轮请求参数。"
            return CodexChatAgentError(
                summary,
                error_code="upstream_invalid_request",
                gate=_host_tool_gate(
                    summary,
                    "在设置中核对所选模型与 Codex 账户、服务商配置是否匹配，再重试；本次请求不会自动重放。",
                ),
            )
    # App-server v2 exposes camel-case discriminators. Unknown/new variants
    # retain the generic failure; message/additionalDetails may contain private
    # upstream content.
    known = {
        "cyberPolicy": ("cyber_policy", "Codex 上游返回了安全策略拦截，本轮未完成。"),
        "misalignmentPolicyViolation": (
            "misalignment_policy_violation",
            "Codex 上游返回了策略违规拦截，本轮未完成。",
        ),
        "usageLimitExceeded": ("usage_limit_exceeded", "Codex 上游用量已达限制，本轮未完成。"),
        "rateLimitExceeded": ("rate_limit_exceeded", "Codex 上游请求频率受限，本轮未完成。"),
        "serverOverloaded": ("server_overloaded", "当前模型繁忙，本轮未完成。"),
        "contextWindowExceeded": ("context_window_exceeded", "Codex 上下文超过限制，本轮未完成。"),
        "unauthorized": ("unauthorized", "Codex 上游身份验证失败，本轮未完成。"),
        "badRequest": ("upstream_invalid_request", "Codex 上游拒绝了本轮请求参数。"),
    }
    selected = known.get(info) if isinstance(info, str) else None
    # Reuse the v2 envelope validator. A prior retry is not the terminal
    # classification; only an explicit terminal transport variant selects this.
    safe_info = _retry_error_details(error).get("retry", {}).get("codex_error_info")
    if isinstance(safe_info, dict) and "activeTurnNotSteerable" not in safe_info:
        selected = ("upstream_transport_failure", "Codex 上游响应连接失败，本轮未完成。")
    if selected is None:
        failure = CodexChatAgentError(
            fallback,
            gate=_host_tool_gate(
                fallback, "Inspect the Codex host error before continuing."
            ),
        )
        failure.native_routing_timeout = _routing_discovery_timeout(error)
        return failure
    code, summary = selected
    policy = isinstance(info, str) and info in {"cyberPolicy", "misalignmentPolicyViolation"}
    return CodexChatAgentError(
        summary,
        error_code=code,
        gate={
            "kind": "policy_gate" if policy else "host_tool_gate",
            "summary": summary,
            "next_action": (
                "本轮已终止，不会自动重放；请查看上游说明。"
                if policy
                else "请先核对已有结果，再决定是否稍后重试；本次请求不会自动重放。"
                if code == "server_overloaded"
                else "保留原会话并核对已有结果；连接错误不证明本轮没有产生副作用，不自动重放。"
                if code == "upstream_transport_failure"
                else "在设置中核对所选模型与 Codex 账户、服务商配置是否匹配，再重试；本次请求不会自动重放。"
                if code == "upstream_invalid_request"
                else "请处理对应的上游限制后再继续。"
            ),
        },
    )


def _is_legacy_model_catalog_error(value: Any) -> bool:
    # App-server currently reports catalog schema failures only as JSON-RPC
    # prose. Keep this compatibility classifier bound to its three stable
    # schema tokens until the host exposes a typed configuration error code.
    if not isinstance(value, dict):
        return False
    message = str(value.get("message") or "").lower()
    return (
        "model_catalog_json" in message
        and "missing field" in message
        and "base_instructions" in message
    )


def _model_catalog_compatibility_error() -> CodexChatAgentError:
    return CodexChatAgentError(
        "Codex app-server model catalog compatibility retry failed",
        gate=_host_tool_gate(
            "Codex app-server could not load a compatible model catalog for LoopX Chat.",
            "Update the Codex CLI model catalog or remove its legacy override, then retry the session.",
        ),
    )


@contextmanager
def _current_builtin_model_catalog(
    codex_bin: str, *, environment: dict[str, str] | None = None
) -> Iterator[Path]:
    """Materialize the selected Codex binary's current built-in catalog only."""

    with tempfile.TemporaryDirectory(prefix="loopx-chat-codex-home-") as codex_home:
        env = dict(os.environ if environment is None else environment)
        env["CODEX_HOME"] = codex_home
        try:
            result = subprocess.run(
                [codex_bin, "debug", "models"],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace",
                timeout=15,
                check=False,
            )
            payload = json.loads(result.stdout) if result.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
            raise _model_catalog_compatibility_error() from exc
        models = payload.get("models") if isinstance(payload, dict) else None
        if (
            not isinstance(models, list)
            or not models
            or any(
                not isinstance(model, dict)
                or not str(model.get("base_instructions") or "").strip()
                for model in models
            )
        ):
            raise _model_catalog_compatibility_error()
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            prefix="loopx-chat-model-catalog-",
            suffix=".json",
            delete=False,
        ) as handle:
            json.dump(payload, handle, ensure_ascii=False)
            catalog_path = Path(handle.name)
        try:
            yield catalog_path
        finally:
            catalog_path.unlink(missing_ok=True)


def _reader(
    stream: Any,
    messages: "queue.Queue[dict[str, Any] | Exception]",
    *,
    eof_message: str = "Codex app-server stream closed",
) -> None:
    try:
        for line in stream:
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
            except Exception as exc:  # pragma: no cover - defensive transport path.
                messages.put(exc)
                continue
            if isinstance(payload, dict):
                messages.put(payload)
    finally:
        messages.put(EOFError(eof_message))


def _extract_id(result: dict[str, Any], container: str, fallback: str) -> str:
    nested = result.get(container)
    if isinstance(nested, dict):
        value = nested.get("id") or nested.get(fallback)
        return str(value or "")
    return str(result.get(fallback) or "")


def _event_turn_id(message: dict[str, Any]) -> str:
    params = message.get("params")
    if not isinstance(params, dict):
        return ""
    turn = params.get("turn")
    if isinstance(turn, dict):
        return str(turn.get("id") or turn.get("turnId") or "")
    return str(params.get("turnId") or "")


def _event_thread_id(message: dict[str, Any]) -> str:
    params = message.get("params")
    return str(params.get("threadId") or "") if isinstance(params, dict) else ""


def _agent_item_text(message: dict[str, Any]) -> str:
    params = message.get("params")
    if not isinstance(params, dict):
        return ""
    item = params.get("item")
    if not isinstance(item, dict) or item.get("type") != "agentMessage":
        return ""
    content = item.get("content")
    if isinstance(content, list):
        return "".join(
            str(part.get("text") or "")
            for part in content
            if isinstance(part, dict) and part.get("type") in {"text", "outputText"}
        )
    return str(item.get("text") or "")
