"""Credential-resolved default Turn host and managed executor readback.

The Turn host is **selected, never inferred from a launch-time surprise**. An
explicit ``--host`` or ``LOOPX_TURN_HOST`` is always honoured, and the shipped
default is resolved once from the operator's own credential facts.

- an operator credential (``DEEPSEEK_API_KEY``) selects the managed default
  ``dsh``: the managed execution unit the steward drives runs on the DeepSeek
  Harness host, billed to the operator's own endpoint;
- with no credential configured the individual default ``codex-cli`` applies
  instead, because the managed host cannot be authenticated without one -- and
  refusing to run is worse than running the individual CLI host this machine
  can already use;
- an explicit selection is never re-pointed by a credential: configuring or
  removing ``DEEPSEEK_API_KEY`` moves the shipped default only, never a host
  the operator already selected.

Both defaults are read back with their source, so an operator can always tell a
product default from an explicit selection instead of inferring it.

``managed_executor_binding`` turns the selection plus the operator environment
into the readback a caller can act on before a Turn runs: which executor the
plan would use, how that executor is billed and bounded, whether it can launch
here, which execution profile (provider, model, reasoning effort) runs on it,
and -- when it cannot launch -- one typed reason naming the missing fact. The
Turn executor fails closed on that verdict, so a bounded Turn never drifts onto
a host the operator did not select, nor onto a profile the endpoint is known to
reject.
"""

from __future__ import annotations

from ...hosts.oar_client import oar_execution_engine_selected

import argparse
import importlib.util
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Callable

from ..operator_credential import (
    OPERATOR_CREDENTIAL_ENV_VARS,
    OPERATOR_ENDPOINT_ENV_VAR,
    configured_operator_credential,
    env_text,
)
from .execution_profile import (
    managed_execution_profile,
    managed_execution_profile_line,
    managed_profile_unavailable_reason,
)

# The shipped default is resolved from one fact: whether the operator configured
# a credential for the managed endpoint. An explicit selection always wins over
# this default, and nothing else in this module reads the environment to decide
# *which* host runs.
MANAGED_TURN_HOST = "dsh"
INDIVIDUAL_TURN_HOST = "codex-cli"
TURN_HOST_ENV_VAR = "LOOPX_TURN_HOST"
TURN_HOST_SOURCE_EXPLICIT_CONFIG = "explicit_config"
TURN_HOST_SOURCE_OPERATOR_CREDENTIAL = "operator_credential"
TURN_HOST_SOURCE_NO_OPERATOR_CREDENTIAL = "no_operator_credential"

MANAGED_EXECUTOR_BINDING_SCHEMA_VERSION = "managed_executor_binding_v0"
DSH_OUTPUT_TOKEN_BUDGET_SCHEMA_VERSION = "dsh_output_token_budget_v0"
DEFAULT_DSH_OUTPUT_TOKEN_LIMIT = 16_384
MAX_DSH_OPERATION_OUTPUT_TOKENS = 32_768
OAR_OPERATION_SELECTOR = "oar"
OUTPUT_TOKEN_LIMIT_SCOPE = "per_model_request"
INVALID_OUTPUT_TOKEN_LIMIT = "invalid_output_token_limit"
OAR_DSH_OUTPUT_LIMIT_UNSUPPORTED = "oar_dsh_output_token_limit_unsupported"
# Executor kinds name where a Turn's model work is billed and bounded rather
# than which adapter is launched: a managed executor runs on an
# operator-supplied credential, an individual executor on one person's own CLI
# login, and a generic executor on a caller-supplied adapter command.
EXECUTOR_KIND_MANAGED = "managed"
EXECUTOR_KIND_INDIVIDUAL = "individual"
EXECUTOR_KIND_GENERIC = "generic"
INDIVIDUAL_CLI_HOSTS = frozenset({INDIVIDUAL_TURN_HOST, "claude-code"})
MANAGED_HOST = MANAGED_TURN_HOST

# SDK-backed callers can check the Python package without launching it.
DSH_RUNTIME_MODULE = "deepseek_harness"
DSH_RUNTIME_UNAVAILABLE = "dsh_runtime_unavailable"
# Module availability is scoped to this interpreter, not the whole machine.
MANAGED_RUNTIME_PROBE_SCHEMA_VERSION = "managed_runtime_probe_v0"
RUNTIME_PROBE_SCOPE_INTERPRETER = "probing_interpreter"
# A managed host is billed to the operator's own endpoint. Without the operator
# credential (or an explicit injected runner) LoopX cannot authenticate that
# endpoint, so it refuses instead of letting the managed default consume
# whatever personal login happens to exist on the machine.
OPERATOR_CREDENTIAL_UNCONFIGURED = "operator_credential_unconfigured"
# Operator-reachable exits from a fail-closed managed executor. A refusal that
# names only the missing fact leaves the operator to guess the way out, so the
# same typed readback names the exits as codes. These describe what the operator
# can change here; they never select a host, endpoint, or model themselves.
REMEDY_CONFIGURE_OPERATOR_CREDENTIAL = "configure_operator_credential"
REMEDY_CONFIGURE_DSH_RUNTIME = "configure_dsh_runtime"
REMEDY_CORRECT_EXECUTION_PROFILE = "correct_execution_profile"
REMEDY_SELECT_INDIVIDUAL_HOST = "select_individual_host"


def selected_turn_host(
    environ: Mapping[str, str] | None = None,
) -> tuple[str, str]:
    """Return the selected default Turn host and the source that selected it.

    An explicit ``LOOPX_TURN_HOST`` wins. Otherwise the operator's own
    credential facts resolve the shipped default: a configured operator
    credential runs the managed host on that credential, and its absence runs
    the individual CLI host instead of a managed host nothing can authenticate.
    """

    explicit = env_text(TURN_HOST_ENV_VAR, environ)
    if explicit:
        return explicit, TURN_HOST_SOURCE_EXPLICIT_CONFIG
    if configured_operator_credential(environ):
        return MANAGED_TURN_HOST, TURN_HOST_SOURCE_OPERATOR_CREDENTIAL
    return (
        INDIVIDUAL_TURN_HOST,
        TURN_HOST_SOURCE_NO_OPERATOR_CREDENTIAL,
    )


def resolve_default_turn_host(environ: Mapping[str, str] | None = None) -> str:
    """Return the selected default Turn host."""

    return selected_turn_host(environ)[0]


def _configured_env_name(name: str, environ: Mapping[str, str] | None) -> str | None:
    return env_text(name, environ) and name


def dsh_runtime_importable(
    module_probe: Callable[[str], bool] | None = None,
) -> bool:
    """Whether this interpreter can import the DeepSeek Harness SDK."""

    if module_probe is not None:
        return bool(module_probe(DSH_RUNTIME_MODULE))
    try:
        return importlib.util.find_spec(DSH_RUNTIME_MODULE) is not None
    except (ImportError, ValueError):
        return False


def _managed_unavailable_remediation(reason: str | None) -> list[str]:
    """Name the operator-reachable exits from one managed refusal.

    The list is empty whenever the managed executor can launch, so a caller
    reads the same field in both states instead of branching on its presence.
    Selecting an individual host is always one exit, because it is the
    documented alternative to a managed host nothing here can authenticate.
    """

    if reason is None:
        return []
    if reason == OAR_DSH_OUTPUT_LIMIT_UNSUPPORTED:
        return ["select_budget_capable_operation_transport"]
    remedy_by_reason = {
        DSH_RUNTIME_UNAVAILABLE: REMEDY_CONFIGURE_DSH_RUNTIME,
        OPERATOR_CREDENTIAL_UNCONFIGURED: REMEDY_CONFIGURE_OPERATOR_CREDENTIAL,
    }
    return [
        remedy_by_reason.get(reason, REMEDY_CORRECT_EXECUTION_PROFILE),
        REMEDY_SELECT_INDIVIDUAL_HOST,
    ]


def dsh_operation_module_path(selector: str, cordis: str | None = None) -> Path | None:
    """Resolve the CLI selector without treating a module path as built-in tools."""
    if selector == OAR_OPERATION_SELECTOR:
        if cordis:
            raise ValueError("--dsh-cordis requires an absolute native DSH operation module")
        return None
    path = Path(selector)
    if not path.is_absolute():
        raise ValueError("--dsh-operation-module must be an absolute compiled module path or 'oar'")
    return path


def dsh_output_token_budget(max_tokens: int | None = None, *, operation: bool = False) -> dict[str, Any]:
    """Resolve the per-request limit shared by execution and its readback."""
    limit = DEFAULT_DSH_OUTPUT_TOKEN_LIMIT if max_tokens is None else max_tokens
    valid = isinstance(limit, int) and not isinstance(limit, bool) and limit > 0
    if operation:
        valid = type(limit) is int and 1 <= limit <= MAX_DSH_OPERATION_OUTPUT_TOKENS
    return {
        "schema_version": DSH_OUTPUT_TOKEN_BUDGET_SCHEMA_VERSION,
        "scope": OUTPUT_TOKEN_LIMIT_SCOPE,
        "max_tokens": limit if valid else None,
        "valid": valid,
        "source": "product_default" if max_tokens is None else "explicit_argument",
        # DeepSeek Harness 0.1.5rc1 exposes neither of these controls.
        "final_response_reserve_supported": False,
        "hard_tool_budget_supported": False,
    }


def _with_operation_transport(
    binding: dict[str, Any],
    *,
    codex_operation_tools: bool,
    host: str,
    sandbox: str,
    model: str | None,
    reasoning_effort: str | None,
    dsh_operation_module_configured: bool = False,
    dsh_oar_tools: bool = False,
    dsh_module_valid: bool = True,
    dsh_runner_configured: bool = False,
) -> dict[str, Any]:
    if codex_operation_tools or dsh_operation_module_configured:
        from ..effect_runtime import effect_runtime_result

        observed = effect_runtime_result(
            "operation.managed_transport.project",
            {
                "host": host,
                "sandbox": sandbox,
                "codex_operation_tools": codex_operation_tools,
                "dsh_operation_module_configured": dsh_operation_module_configured,
                "dsh_oar_tools": dsh_oar_tools,
                "dsh_module_valid": dsh_module_valid,
                "dsh_runner_configured": dsh_runner_configured,
                "model": model,
                "reasoning_effort": reasoning_effort,
            },
        )
        binding["operation_transport"] = observed["transport"]
        if observed["reason"]:
            binding["available"] = False
            binding["unavailable_reason"] = observed["reason"]
            binding["unavailable_remediation"] = observed["remediation"]
    return binding


def managed_executor_binding(
    host: str,
    *,
    environ: Mapping[str, str] | None = None,
    dsh_runner_configured: bool = False,
    module_probe: Callable[[str], bool] | None = None,
    ordinary_dsh_uses_oar: bool = False,
    provider: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    max_tokens: int | None = None,
    codex_operation_tools: bool = False,
    dsh_operation_module_configured: bool = False,
    dsh_operation_module: str | None = None,
    dsh_cordis: str | None = None,
    codex_sandbox: str = "read-only",
) -> dict[str, Any]:
    """Project the executor one planned Turn would run on.

    ``available`` is ``False`` only when LoopX can prove the planned executor
    cannot launch here, which is what a caller has to fail closed on. ``None``
    records that this projection does not probe that executor kind, so it makes
    no claim rather than an unproven ``True``.

    ``execution_profile`` is the explicit profile this executor would run.
    Managed DSH resolves its complete provider profile. An individual Codex
    executor projects only operator-pinned model/effort arguments; absent fields
    remain ``host-default`` rather than being guessed. Generic hosts have no
    shared profile contract and keep this field ``None``.

    ``runtime_probe`` states what the ``dsh_runtime_unavailable`` verdict is a
    claim about, so a reader does not take a process-level answer for a
    machine-level fact.
    """

    dsh_oar_tools = dsh_operation_module == OAR_OPERATION_SELECTOR
    dsh_module_valid = True
    if dsh_operation_module:
        dsh_operation_module_configured = True
        try:
            dsh_operation_module_path(dsh_operation_module, dsh_cordis)
        except ValueError:
            dsh_module_valid = False
    if host == MANAGED_HOST:
        credential_env = configured_operator_credential(environ)
        # OAR checks its executable when opening a session. A passive plan
        # cannot infer its availability from the legacy Python SDK.
        runner_selected = dsh_runner_configured and not dsh_operation_module_configured
        if runner_selected:
            runtime_available = True
        elif dsh_oar_tools or (ordinary_dsh_uses_oar and not dsh_operation_module_configured):
            runtime_available = None
        else:
            runtime_available = dsh_runtime_importable(module_probe)
        operator_credential_bound = bool(credential_env or runner_selected)
        profile = managed_execution_profile(
            environ,
            provider=provider,
            model=model,
            reasoning_effort=reasoning_effort,
        )
        profile_reason = managed_profile_unavailable_reason(profile)
        output_token_budget = dsh_output_token_budget(max_tokens, operation=dsh_operation_module_configured)
        if runtime_available is False:
            unavailable_reason: str | None = DSH_RUNTIME_UNAVAILABLE
        elif not operator_credential_bound:
            unavailable_reason = OPERATOR_CREDENTIAL_UNCONFIGURED
        elif not output_token_budget["valid"]:
            unavailable_reason = INVALID_OUTPUT_TOKEN_LIMIT
        elif dsh_oar_tools and profile_reason is None:
            unavailable_reason = OAR_DSH_OUTPUT_LIMIT_UNSUPPORTED
        else:
            unavailable_reason = profile_reason
        binding = {
            "schema_version": MANAGED_EXECUTOR_BINDING_SCHEMA_VERSION,
            "executor": host,
            "executor_kind": EXECUTOR_KIND_MANAGED,
            "credential_env": credential_env,
            "endpoint_env": _configured_env_name(OPERATOR_ENDPOINT_ENV_VAR, environ),
            "execution_profile": managed_execution_profile_line(profile),
            "output_token_budget": output_token_budget,
            # Billing boundary, stated instead of assumed: a managed executor is
            # operator-credential-bound only when the credential or an explicit
            # runner hook is configured here.
            "operator_credential_bound": operator_credential_bound,
            "available": runtime_available if unavailable_reason is None else False,
            "unavailable_reason": unavailable_reason,
            "unavailable_remediation": _managed_unavailable_remediation(
                unavailable_reason
            ),
            "runtime_probe": None if runtime_available is None else {
                "schema_version": MANAGED_RUNTIME_PROBE_SCHEMA_VERSION,
                "scope": "configured_runner" if runner_selected else RUNTIME_PROBE_SCOPE_INTERPRETER,
                "module": None if runner_selected else DSH_RUNTIME_MODULE,
                "available": runtime_available,
            },
        }
        return _with_operation_transport(
            binding, codex_operation_tools=codex_operation_tools, host=host,
            sandbox=codex_sandbox, model=profile["model"], reasoning_effort=profile["reasoning_effort"],
            dsh_operation_module_configured=dsh_operation_module_configured,
            dsh_oar_tools=dsh_oar_tools, dsh_module_valid=dsh_module_valid,
            dsh_runner_configured=dsh_runner_configured,
        )
    individual_profile: str | None = None
    if host == INDIVIDUAL_TURN_HOST and (model or reasoning_effort):
        individual_profile = (
            f"{model or 'host-default'}@{reasoning_effort or 'host-default'}"
        )
    binding = {
        "schema_version": MANAGED_EXECUTOR_BINDING_SCHEMA_VERSION,
        "executor": host,
        "executor_kind": (
            EXECUTOR_KIND_INDIVIDUAL
            if host in INDIVIDUAL_CLI_HOSTS
            else EXECUTOR_KIND_GENERIC
        ),
        "credential_env": None,
        "endpoint_env": None,
        "execution_profile": individual_profile,
        "operator_credential_bound": False,
        "available": None,
        "unavailable_reason": None,
        "unavailable_remediation": [],
        # The same field exists for every executor kind so a reader never
        # branches on its presence; only a managed executor probes a runtime.
        "runtime_probe": None,
    }
    return _with_operation_transport(
        binding, codex_operation_tools=codex_operation_tools, host=host,
        sandbox=codex_sandbox, model=model, reasoning_effort=reasoning_effort,
        dsh_operation_module_configured=dsh_operation_module_configured,
        dsh_oar_tools=dsh_oar_tools, dsh_module_valid=dsh_module_valid,
        dsh_runner_configured=dsh_runner_configured,
    )


def turn_host_arg_option(host_args: Sequence[str], name: str, *, strip: bool = True) -> str | None:
    """Return the value the Turn CLI will use for one repeatable argv option."""
    args = [str(value) for value in host_args]
    selected: str | None = None
    for index, value in enumerate(args):
        if value == name:
            if index + 1 >= len(args):
                return None
            raw = args[index + 1]
        elif value.startswith(f"{name}="):
            raw = value.partition("=")[2]
        else:
            continue
        candidate = raw.strip() if strip else raw
        if (strip and not candidate) or (value == name and candidate.startswith("--")):
            return None
        selected = candidate or None
    return selected


def managed_executor_binding_from_host_args(
    host_args: Sequence[str],
    *,
    environ: Mapping[str, str] | None = None,
    module_probe: Callable[[str], bool] | None = None,
) -> dict[str, Any]:
    """Project one trusted Turn argv binding through the existing host owner.

    This is deliberately a read model: it selects no host, executes no probe
    command and returns none of the raw argv. Optional host-specific profile
    flags are interpreted here, beside their owning Turn host, so coordinator
    capabilities can consume one provider-neutral executor projection.
    """

    host = turn_host_arg_option(host_args, "--host") or "unknown"
    operation_module = turn_host_arg_option(host_args, "--dsh-operation-module", strip=False)
    max_tokens = None
    if host == MANAGED_HOST:
        parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False, exit_on_error=False)
        parser.add_argument("--dsh-max-tokens", type=int)
        try:
            options, _ = parser.parse_known_args(host_args)
            max_tokens = options.dsh_max_tokens
        except argparse.ArgumentError:
            max_tokens = 0  # Report an invalid explicit limit through the budget owner.
    return managed_executor_binding(
        host,
        environ=environ,
        module_probe=module_probe,
        ordinary_dsh_uses_oar=oar_execution_engine_selected(dict(environ) if environ is not None else None),
        dsh_runner_configured=bool(turn_host_arg_option(host_args, "--dsh-runner", strip=False)),
        provider=(
            turn_host_arg_option(host_args, "--dsh-provider")
            if host == MANAGED_HOST
            else None
        ),
        model=(
            turn_host_arg_option(host_args, "--dsh-model")
            if host == MANAGED_HOST
            else turn_host_arg_option(host_args, "--codex-model")
            if host == INDIVIDUAL_TURN_HOST
            else None
        ),
        reasoning_effort=(
            turn_host_arg_option(host_args, "--dsh-reasoning-effort")
            if host == MANAGED_HOST
            else turn_host_arg_option(host_args, "--codex-reasoning-effort")
            if host == INDIVIDUAL_TURN_HOST
            else None
        ),
        codex_operation_tools="--codex-operation-tools" in host_args,
        dsh_operation_module=operation_module,
        dsh_cordis=turn_host_arg_option(host_args, "--dsh-cordis", strip=False),
        max_tokens=max_tokens,
        codex_sandbox=turn_host_arg_option(host_args, "--codex-sandbox") or "read-only",
    )


def managed_executor_payload_entry(plan: Mapping[str, Any]) -> dict[str, Any]:
    """Return the execution payload's ``managed_executor`` entry, when planned.

    Reading the entry from the plan keeps one authority for the executor
    identity: the payload quotes the binding the plan resolved instead of
    re-deriving an executor from the launched host.
    """

    binding = plan.get("managed_executor")
    return {"managed_executor": dict(binding)} if isinstance(binding, Mapping) else {}


def managed_executor_unavailable_payload(
    plan: Mapping[str, Any],
    *,
    execute: bool,
    host_projection: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Return the fail-closed execution payload for an unlaunchable executor.

    ``None`` means the plan makes no claim that its executor cannot launch, so
    the Turn continues normally. A returned payload stops the Turn before the
    journal, the host, and quota with no effect recorded, so a bounded Turn
    cannot quietly move onto a different executor than the plan read back.
    """

    if not execute:
        return None
    binding = plan.get("managed_executor")
    if not isinstance(binding, Mapping) or binding.get("available") is not False:
        return None
    remediation = binding.get("unavailable_remediation")
    return {
        "status": "unavailable",
        "host": dict(host_projection),
        "reason": str(binding.get("unavailable_reason") or ""),
        # The operator-facing refusal carries the exits as data, so a caller
        # does not have to re-derive them from the reason string.
        "remediation": [
            str(code)
            for code in (remediation if isinstance(remediation, list) else [])
            if str(code)
        ],
        "remediation_host": INDIVIDUAL_TURN_HOST,
        # An operation transport refusal is not an instruction to configure
        # model credentials. The existing typed transport owner supplies its
        # remedies and supported hosts/sandboxes independently of launchability.
        "remediation_env_vars": (
            [] if "operation_transport" in binding
            else list(OPERATOR_CREDENTIAL_ENV_VARS)
        ),
    }


def managed_executor_remediation_projection(
    journal: Mapping[str, Any],
) -> dict[str, Any]:
    """Return the refusal's remediation entry for a public payload, else ``{}``.

    Only a refusal that named at least one exit projects anything, so a payload
    that can launch stays byte-identical to the one before this field existed.
    """

    remediation = journal.get("remediation")
    if not isinstance(remediation, list) or not remediation:
        return {}
    projection: dict[str, Any] = {
        "remediation": [str(code) for code in remediation if str(code)]
    }
    host = journal.get("remediation_host")
    if isinstance(host, str) and host:
        projection["remediation_host"] = host
    env_vars = journal.get("remediation_env_vars")
    if isinstance(env_vars, list):
        projection["remediation_env_vars"] = [
            str(name) for name in env_vars if str(name)
        ]
    return projection
