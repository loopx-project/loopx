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

from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from ...hosts.oar_client import oar_execution_engine_selected
from ...hosts.dsh_capabilities import DSH_HOST_CAPABILITIES
from ...hosts.dsh_executor import (
    DEFAULT_DSH_OUTPUT_TOKEN_LIMIT as DEFAULT_DSH_OUTPUT_TOKEN_LIMIT,
    DSH_OUTPUT_TOKEN_BUDGET_SCHEMA_VERSION as DSH_OUTPUT_TOKEN_BUDGET_SCHEMA_VERSION,
    DSH_RUNTIME_MODULE as DSH_RUNTIME_MODULE,
    DSH_RUNTIME_UNAVAILABLE as DSH_RUNTIME_UNAVAILABLE,
    INVALID_OUTPUT_TOKEN_LIMIT as INVALID_OUTPUT_TOKEN_LIMIT,
    MAX_DSH_OPERATION_OUTPUT_TOKENS as MAX_DSH_OPERATION_OUTPUT_TOKENS,
    OUTPUT_TOKEN_LIMIT_SCOPE as OUTPUT_TOKEN_LIMIT_SCOPE,
    REMEDY_CONFIGURE_DSH_RUNTIME as REMEDY_CONFIGURE_DSH_RUNTIME,
    dsh_output_token_budget as dsh_output_token_budget,
    dsh_runtime_importable as dsh_runtime_importable,
)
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
from .turn_contract_generated import LoopXTurnResultKind


class HostResultWithSessionCandidate(dict[str, Any]):
    """Carry local transport evidence outside the model's result object."""

    def __init__(self, result: dict[str, Any], candidate: dict[str, Any]) -> None:
        super().__init__(result)
        self.candidate = candidate


def settle_validated_session_candidate(
    journal: dict[str, Any],
    result_kind: str,
    adopt: Callable[[Mapping[str, Any]], bool] | None,
) -> None:
    """Record native adoption only after the typed settlement has succeeded."""
    candidate = journal.get("host_session_candidate")
    if (
        adopt is not None
        and isinstance(candidate, Mapping)
        and "session_binding_updated" not in journal
        and journal["task_validation"].get("status") == "passed"
        and result_kind in (
            LoopXTurnResultKind.VALIDATED_PROGRESS,
            LoopXTurnResultKind.VALIDATED_COMPLETION,
        )
    ):
        journal["session_binding_updated"] = adopt(candidate)

# The shipped default is resolved from one fact: whether the operator configured
# a credential for the managed endpoint. An explicit selection always wins over
# this default, and nothing else in this module reads the environment to decide
# *which* host runs.
MANAGED_TURN_HOST = DSH_HOST_CAPABILITIES.host_id
INDIVIDUAL_TURN_HOST = "codex-cli"
TURN_HOST_ENV_VAR = "LOOPX_TURN_HOST"
TURN_HOST_SOURCE_EXPLICIT_CONFIG = "explicit_config"
TURN_HOST_SOURCE_OPERATOR_CREDENTIAL = "operator_credential"
TURN_HOST_SOURCE_NO_OPERATOR_CREDENTIAL = "no_operator_credential"

MANAGED_EXECUTOR_BINDING_SCHEMA_VERSION = "managed_executor_binding_v0"
# Executor kinds name where a Turn's model work is billed and bounded rather
# than which adapter is launched: a managed executor runs on an
# operator-supplied credential, an individual executor on one person's own CLI
# login, and a generic executor on a caller-supplied adapter command.
EXECUTOR_KIND_MANAGED = "managed"
EXECUTOR_KIND_INDIVIDUAL = "individual"
EXECUTOR_KIND_GENERIC = "generic"
INDIVIDUAL_CLI_HOSTS = frozenset({INDIVIDUAL_TURN_HOST, "claude-code"})
MANAGED_HOST = MANAGED_TURN_HOST
OAR_OPERATION_SELECTOR = "oar"
OAR_DSH_OUTPUT_LIMIT_UNSUPPORTED = "oar_dsh_output_token_limit_unsupported"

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


def _resolve_dsh_operation_module_path(selector: str, cordis: str | None = None) -> Path | None:
    """Resolve the CLI selector without treating a module path as built-in tools."""
    if selector == OAR_OPERATION_SELECTOR:
        if cordis:
            raise ValueError("--dsh-cordis requires an absolute native DSH operation module")
        return None
    path = Path(selector)
    if not path.is_absolute():
        raise ValueError("--dsh-operation-module must be an absolute compiled module path or 'oar'")
    return path


dsh_operation_module_path = _resolve_dsh_operation_module_path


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
    dsh_operation_module_path: str | None = None,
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

    if dsh_operation_module_path is not None:
        if dsh_operation_module is not None and dsh_operation_module != dsh_operation_module_path:
            raise ValueError("Conflicting DSH operation module selectors")
        dsh_operation_module = dsh_operation_module_path
    dsh_oar_tools = dsh_operation_module == OAR_OPERATION_SELECTOR
    dsh_module_valid = True
    if dsh_operation_module:
        dsh_operation_module_configured = True
        try:
            _resolve_dsh_operation_module_path(dsh_operation_module, dsh_cordis)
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


def _turn_host_option_values(host_args: Sequence[str], name: str, *, strip: bool = True) -> Iterator[str | None]:
    args = [str(value) for value in host_args]
    for index, arg in enumerate(args):
        if arg == name:
            if index + 1 >= len(args):
                yield None
                return
            raw = args[index + 1]
        elif arg.startswith(f"{name}="):
            raw = arg.partition("=")[2]
        else:
            continue
        value = raw.strip() if strip else raw
        if (strip and not value) or (arg == name and value.startswith("--")):
            yield None
            return
        yield value


def turn_host_arg_option(host_args: Sequence[str], name: str, *, strip: bool = True) -> str | None:
    """Return the value the Turn CLI will use for one repeatable argv option."""
    selected = None
    for value in _turn_host_option_values(host_args, name, strip=strip):
        selected = value or None
    return selected


def _turn_host_max_tokens(host_args: Sequence[str]) -> int | None:
    # Argparse converts each occurrence before selecting the final value.
    selected = None
    for value in _turn_host_option_values(host_args, "--dsh-max-tokens"):
        try:
            selected = int(value or "")
        except ValueError:
            return 0  # Preserve the binding's typed invalid-limit refusal.
    return selected


def managed_executor_binding_from_options(
    host: str,
    option: Callable[[str], Any],
    *,
    environ: Mapping[str, str] | None = None,
    module_probe: Callable[[str], bool] | None = None,
) -> dict[str, Any]:
    """Use the same host and option mapping for Turn CLI and delegation readback."""

    profile_prefix = {MANAGED_HOST: "dsh", INDIVIDUAL_TURN_HOST: "codex"}.get(host)
    is_managed = host == MANAGED_HOST
    return managed_executor_binding(
        host,
        environ=environ,
        module_probe=module_probe,
        dsh_runner_configured=bool(option("dsh_runner")),
        provider=option("dsh_provider") if is_managed else None,
        model=option(f"{profile_prefix}_model") if profile_prefix else None,
        reasoning_effort=option(f"{profile_prefix}_reasoning_effort") if profile_prefix else None,
        max_tokens=option("dsh_max_tokens") if is_managed else None,
        codex_operation_tools=bool(option("codex_operation_tools")),
        dsh_operation_module=option("dsh_operation_module"),
        dsh_cordis=option("dsh_cordis"),
        ordinary_dsh_uses_oar=oar_execution_engine_selected(dict(environ) if environ is not None else None),
        codex_sandbox=option("codex_sandbox") or "read-only",
    )


def managed_executor_binding_from_host_args(
    host_args: Sequence[str],
    *,
    environ: Mapping[str, str] | None = None,
    module_probe: Callable[[str], bool] | None = None,
) -> dict[str, Any]:
    """Read a trusted Turn argv without claiming to have loaded its runner."""

    def option(name: str) -> Any:
        flag = "--" + name.replace("_", "-")
        if name == "codex_operation_tools":
            return flag in host_args
        if name == "dsh_max_tokens":
            return _turn_host_max_tokens(host_args)
        if name == "dsh_runner":
            # A declared runner conflicts with a native operation module. Its
            # path alone does not establish ordinary delegation readiness.
            return (turn_host_arg_option(host_args, "--dsh-operation-module", strip=False)
                    and turn_host_arg_option(host_args, flag, strip=False))
        return turn_host_arg_option(host_args, flag, strip=name != "dsh_operation_module")

    return managed_executor_binding_from_options(
        turn_host_arg_option(host_args, "--host") or "unknown",
        option,
        environ=environ,
        module_probe=module_probe,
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
