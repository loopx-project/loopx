"""The managed executor readback names the executor and whether it can launch."""

from __future__ import annotations

import json

import pytest

from loopx.reasoning_effort import REASONING_EFFORTS

from loopx.control_plane.turn_driver.host_binding import (
    DEFAULT_DSH_OUTPUT_TOKEN_LIMIT,
    DSH_OUTPUT_TOKEN_BUDGET_SCHEMA_VERSION,
    DSH_RUNTIME_MODULE,
    DSH_RUNTIME_UNAVAILABLE,
    EXECUTOR_KIND_GENERIC,
    EXECUTOR_KIND_INDIVIDUAL,
    EXECUTOR_KIND_MANAGED,
    INDIVIDUAL_TURN_HOST,
    INVALID_OUTPUT_TOKEN_LIMIT,
    MANAGED_EXECUTOR_BINDING_SCHEMA_VERSION,
    MANAGED_RUNTIME_PROBE_SCHEMA_VERSION,
    MANAGED_TURN_HOST,
    OPERATOR_CREDENTIAL_UNCONFIGURED,
    OUTPUT_TOKEN_LIMIT_SCOPE,
    REMEDY_CONFIGURE_DSH_RUNTIME,
    REMEDY_CONFIGURE_OPERATOR_CREDENTIAL,
    REMEDY_CORRECT_EXECUTION_PROFILE,
    REMEDY_SELECT_INDIVIDUAL_HOST,
    RUNTIME_PROBE_SCOPE_INTERPRETER,
    managed_executor_unavailable_payload,
    managed_executor_binding,
    managed_executor_binding_from_host_args,
    resolve_default_turn_host,
    turn_host_arg_option,
)
from loopx.control_plane.turn_driver.execution_profile import (
    INVALID_REASONING_EFFORT,
    MANAGED_MODEL_DEFAULT,
    MANAGED_PROVIDER_DEFAULT,
    MANAGED_REASONING_EFFORT_DEFAULT,
    managed_execution_profile,
    managed_execution_profile_line,
)

_NO_RUNTIME = lambda _module: False  # noqa: E731 - tiny probe fixture
_RUNTIME = lambda _module: True  # noqa: E731 - tiny probe fixture


def test_trusted_host_args_project_the_same_last_explicit_profile_without_raw_argv():
    binding = managed_executor_binding_from_host_args(
        [
            "--host",
            "generic-cli",
            "--host=dsh",
            "--dsh-provider=fixture-provider",
            "--dsh-model",
            "fixture-model",
            "--dsh-reasoning-effort=max",
            "--dsh-max-tokens", "1024", "--dsh-max-tokens=2048",
        ],
        environ={"DEEPSEEK_API_KEY": "fixture-operator-token"},
        module_probe=lambda _: pytest.fail("ordinary OAR Turn probed the Python SDK"),
    )

    assert binding["executor"] == "dsh"
    assert binding["execution_profile"] == "fixture-provider/fixture-model@max"
    assert binding["available"] is None
    assert binding["runtime_probe"] is None
    assert binding["output_token_budget"]["max_tokens"] == 2048
    assert binding["output_token_budget"]["source"] == "explicit_argument"
    assert "host_args" not in binding
    assert "fixture-operator-token" not in json.dumps(binding)
    assert (
        turn_host_arg_option(
            ["--host", "generic-cli", "--host=dsh"], "--host"
        )
        == "dsh"
    )
    assert turn_host_arg_option(["--host=dsh"], "--host") == "dsh"
    assert (
        turn_host_arg_option(
            ["--dsh-model", "fixture-model", "--host", "dsh"], "--host"
        )
        == "dsh"
    )
    assert turn_host_arg_option(["--host", "--dsh-model", "fixture"], "--host") is None
    assert (
        turn_host_arg_option(
            ["--host", "--dsh-model", "fixture", "--host=dsh"], "--host"
        )
        is None
    )
    assert turn_host_arg_option(["--dsh-model", "fixture"], "--host") is None


@pytest.mark.parametrize("token_args", [
    ["--dsh-max-tokens=0"],
    ["--dsh-max-tokens", "-1"],
    ["--dsh-max-tokens="],
    ["--dsh-max-tokens", "not-an-integer"],
    ["--dsh-max-tokens", "bad", "--dsh-max-tokens=2048"],
    ["--dsh-max-tokens=", "--dsh-max-tokens", "2048"],
])
def test_trusted_dsh_binding_refuses_an_explicit_invalid_token_limit(token_args):
    binding = managed_executor_binding_from_host_args(
        ["--host=dsh", *token_args],
        environ={"DEEPSEEK_API_KEY": "disposable-fixture"},
        module_probe=_RUNTIME,
    )

    assert binding["available"] is False
    assert binding["unavailable_reason"] == "invalid_output_token_limit"
    assert binding["unavailable_remediation"] == [
        REMEDY_CORRECT_EXECUTION_PROFILE, REMEDY_SELECT_INDIVIDUAL_HOST,
    ]
    assert binding["output_token_budget"]["max_tokens"] is None
    assert binding["output_token_budget"]["source"] == "explicit_argument"


@pytest.mark.parametrize(("limit", "ordinary", "operation"), [
    (0, False, False), (1, True, True), (32768, True, True), (32769, True, False),
])
@pytest.mark.parametrize("engine", ["legacy", "oar"])
def test_delegated_token_limit_matches_selected_transport(limit, ordinary, operation, engine):
    argv = ["--host=dsh", "--dsh-model=test-model", "--dsh-reasoning-effort=high",
            f"--dsh-max-tokens={limit}"]
    options = {"environ": {"DEEPSEEK_API_KEY": "fixture-key", "LOOPX_EXECUTION_ENGINE": engine}, "module_probe": _RUNTIME}
    plain = managed_executor_binding_from_host_args(argv, **options)
    native = managed_executor_binding_from_host_args(
        [*argv, "--dsh-operation-module=/fixture/native.js"], **options,
    )
    assert plain["available"] is (None if ordinary and engine == "oar" else ordinary)
    assert plain["output_token_budget"]["valid"] is ordinary
    assert native["available"] is operation
    if not operation:
        assert native["unavailable_reason"] == "invalid_output_token_limit"


def test_trusted_codex_binding_projects_its_independent_agent_profile():
    binding = managed_executor_binding_from_host_args(
        [
            "--host",
            "codex-cli",
            "--codex-model",
            "gpt-5.6-sol",
            "--codex-reasoning-effort",
            "xhigh",
        ],
        environ={"DEEPSEEK_API_KEY": "unrelated-managed-credential"},
    )

    assert binding["executor"] == "codex-cli"
    assert binding["executor_kind"] == EXECUTOR_KIND_INDIVIDUAL
    assert binding["execution_profile"] == "gpt-5.6-sol@xhigh"
    assert binding["available"] is None
    assert binding["operator_credential_bound"] is False
    assert "unrelated-managed-credential" not in json.dumps(binding)


@pytest.mark.parametrize("effort", REASONING_EFFORTS)
def test_owned_operation_transport_is_opt_in_and_read_back_by_the_existing_host_owner(effort):
    options = ["--host", "codex-cli", "--codex-operation-tools"]
    blocked = managed_executor_binding_from_host_args(options, environ={})
    assert blocked["available"] is False
    assert blocked["unavailable_reason"] == "operation_transport_profile_required"
    assert blocked["unavailable_remediation"] == ["correct_execution_profile"]
    pinned = managed_executor_binding_from_host_args(
        [*options, "--codex-model", "test-model", "--codex-reasoning-effort", effort],
        environ={},
    )
    assert pinned["available"] is None  # argv cannot qualify a real host
    assert pinned["execution_profile"] == f"test-model@{effort}"
    assert pinned["operation_transport"]["configuration_valid"] is True
    assert pinned["operation_transport"]["identity_source"] == "native_thread_turn_metadata"
    assert pinned["operation_transport"]["runtime_qualified"] is False
    assert "operation_transport" not in managed_executor_binding("codex-cli")


@pytest.mark.parametrize("host", ["dsh", "claude-code", "generic-cli"])
def test_operation_transport_never_disappears_or_falls_back_on_another_host(host):
    observed = managed_executor_binding(
        host, environ={}, dsh_runner_configured=True,
        codex_operation_tools=True, model="test-model", reasoning_effort="xhigh",
    )
    assert observed["available"] is False
    assert observed["unavailable_reason"] == "operation_transport_host_unsupported"
    assert observed["executor"] == host
    assert observed["unavailable_remediation"] == ["select_supported_operation_host"]
    assert observed["operation_transport"]["supported_hosts"] == ["codex-cli"]
    assert observed["operation_transport"]["supported_sandboxes"] == ["read-only", "workspace-write"]
    assert observed["operation_transport"]["configuration_valid"] is False
    assert observed["operation_transport"]["runtime_qualified"] is False


def test_operation_transport_sandbox_refusal_is_not_a_model_or_credential_remedy():
    binding = managed_executor_binding(
        "codex-cli", environ={}, codex_operation_tools=True,
        codex_sandbox="danger-full-access", model="test-model", reasoning_effort="high",
    )
    assert binding["available"] is False
    assert binding["unavailable_reason"] == "operation_transport_sandbox_unsupported"
    assert binding["unavailable_remediation"] == ["select_supported_operation_sandbox"]
    payload = managed_executor_unavailable_payload(
        {"managed_executor": binding}, execute=True, host_projection={"kind": "codex-cli"},
    )
    assert payload["remediation"] == binding["unavailable_remediation"]
    assert payload["remediation_env_vars"] == []


def test_configured_dsh_model_does_not_qualify_operation_transport_or_change_host():
    kwargs = dict(
        environ={"DEEPSEEK_API_KEY": "fixture-token"}, module_probe=_RUNTIME,
        provider="deepseek-official", model="deepseek-flash", reasoning_effort="high",
    )
    ordinary = managed_executor_binding("dsh", **kwargs)
    assert ordinary["available"] is True
    assert "operation_transport" not in ordinary
    blocked = managed_executor_binding("dsh", codex_operation_tools=True, **kwargs)
    assert blocked["executor"] == ordinary["executor"] == "dsh"
    assert blocked["execution_profile"] == ordinary["execution_profile"]
    assert blocked["runtime_probe"] == ordinary["runtime_probe"]
    assert blocked["unavailable_remediation"] == ["select_supported_operation_host"]
    payload = managed_executor_unavailable_payload(
        {"managed_executor": blocked}, execute=True, host_projection={"kind": "dsh"},
    )
    assert payload["status"] == "unavailable"
    assert payload["host"] == {"kind": "dsh"}
    assert payload["remediation_env_vars"] == []
    assert "fixture-token" not in json.dumps([ordinary, blocked, payload])


def test_explicit_dsh_oar_transport_skips_the_sdk_probe_and_defers_runtime_qualification():
    kwargs = dict(
        environ={"DEEPSEEK_API_KEY": "fixture-token"}, module_probe=_RUNTIME,
        provider="deepseek-official", model="fixture-model", reasoning_effort="high",
    )
    ordinary = managed_executor_binding("dsh", **kwargs)
    kwargs["module_probe"] = lambda module: pytest.fail(f"OAR preflight probed {module}")
    observed = managed_executor_binding("dsh", dsh_operation_module="oar", **kwargs)
    assert "operation_transport" not in ordinary
    assert observed["available"] is False
    assert observed["unavailable_reason"] == "oar_dsh_output_token_limit_unsupported"
    assert observed["unavailable_remediation"] == ["select_budget_capable_operation_transport"]
    assert observed["runtime_probe"] is None
    assert observed["execution_profile"] == ordinary["execution_profile"]
    transport = observed["operation_transport"]
    assert transport["kind"] == "owned_oar_mcp"
    assert transport["revision"] == "oar-dsh-operation-mcp-v0"
    assert transport["configuration_valid"] is True
    assert transport["runtime_qualified"] is False
    assert transport["human_confirmation_required"] is True
    assert transport["first_consumption_required"] is True
    assert transport["source_conversation_is_executor"] is False


@pytest.mark.parametrize(("overrides", "reason"), [
    ({"environ": {}}, OPERATOR_CREDENTIAL_UNCONFIGURED),
    ({"max_tokens": 0}, INVALID_OUTPUT_TOKEN_LIMIT),
    ({"max_tokens": 32_769}, INVALID_OUTPUT_TOKEN_LIMIT),
    ({"reasoning_effort": "turbo"}, "operation_transport_profile_required"),
])
def test_oar_preflight_preserves_configuration_refusals(overrides, reason):
    options = {"environ": {"DEEPSEEK_API_KEY": "fixture-token"}, **overrides}
    binding = managed_executor_binding(
        "dsh", dsh_operation_module="oar", module_probe=_NO_RUNTIME, **options,
    )
    assert binding["available"] is False
    assert binding["unavailable_reason"] == reason
    assert binding["runtime_probe"] is None


@pytest.mark.parametrize(("options", "limit"), [
    ([], DEFAULT_DSH_OUTPUT_TOKEN_LIMIT),
    (["--dsh-max-tokens", "1"], 1),
    (["--dsh-max-tokens=32769", "--dsh-max-tokens=32768"], 32_768),
    (["--dsh-max-tokens=32769"], None),
    (["--dsh-max-tokens=invalid", "--dsh-max-tokens=1"], None),
    (["--dsh-max-tokens"], None),
])
def test_planned_oar_args_use_the_operation_budget(options, limit):
    binding = managed_executor_binding_from_host_args(
        ["--host=dsh", "--dsh-operation-module=", "--dsh-operation-module=oar", *options],
        environ={"DEEPSEEK_API_KEY": "fixture-token"},
    )
    assert binding["output_token_budget"]["max_tokens"] == limit
    assert binding["output_token_budget"]["valid"] is (limit is not None)
    assert binding["unavailable_reason"] == (INVALID_OUTPUT_TOKEN_LIMIT if limit is None else "oar_dsh_output_token_limit_unsupported")


@pytest.mark.parametrize(("module", "patch", "kind", "reason"), [
    ("/plugins/oar", "patched.yml", "owned_native_sdk", DSH_RUNTIME_UNAVAILABLE),
    ("oar", "patched.yml", "owned_oar_mcp", "operation_transport_cordis_unsupported"),
    ("oar ", None, "owned_native_sdk", "operation_transport_module_path_relative"),
    ("./oar", None, "owned_native_sdk", "operation_transport_module_path_relative"),
])
def test_explicit_dsh_transport_and_config_match_the_execution_path(module, patch, kind, reason):
    argv = ["--host=dsh", "--dsh-operation-module", module]
    if patch:
        argv.extend(["--dsh-cordis", patch])
    observed = managed_executor_binding_from_host_args(
        argv, environ={"DEEPSEEK_API_KEY": "fixture-token"}, module_probe=_NO_RUNTIME,
    )
    assert observed["operation_transport"]["kind"] == kind
    assert observed["unavailable_reason"] == reason
    assert observed["available"] is False


@pytest.mark.parametrize("selector", ["oar", "/fixture/operation.js"])
def test_runner_conflict_does_not_supply_credentials_or_runtime_readiness(selector):
    options = {"environ": {}, "module_probe": _NO_RUNTIME}
    args = ["--host=dsh", "--dsh-runner", "runner.py", "--dsh-operation-module", selector]
    conflicting = managed_executor_binding_from_host_args(args, **options)
    assert conflicting["unavailable_reason"] == "operation_transport_runner_conflict"
    assert conflicting["operator_credential_bound"] is False
    assert conflicting["runtime_probe"] is None or conflicting["runtime_probe"]["available"] is False
    # Removing either option restores the remaining transport's own checks.
    # A declared runner path in delegated argv does not prove the callable was loaded.
    assert managed_executor_binding_from_host_args(args[:-2], **options) == managed_executor_binding(
        "dsh", ordinary_dsh_uses_oar=True, **options,
    )
    selected = managed_executor_binding_from_host_args([*args, "--dsh-runner="], **options)
    assert selected == managed_executor_binding("dsh", dsh_operation_module=selector, **options)


def test_ordinary_dsh_keeps_its_existing_token_budget():
    binding = managed_executor_binding("dsh", dsh_runner_configured=True, max_tokens=32_769)
    assert binding["available"] is True
    assert binding["output_token_budget"]["max_tokens"] == 32_769


def test_ordinary_dsh_host_args_project_explicit_and_invalid_token_budgets():
    valid = managed_executor_binding_from_host_args(
        ["--host", "dsh", "--dsh-max-tokens", "1024"],
        environ={"DEEPSEEK_API_KEY": "fixture-token"},
        module_probe=lambda _: pytest.fail("ordinary OAR Turn probed the Python SDK"),
    )
    assert valid["available"] is None
    assert valid["output_token_budget"]["max_tokens"] == 1024
    assert valid["output_token_budget"]["source"] == "explicit_argument"

    invalid = managed_executor_binding_from_host_args(
        ["--host", "dsh", "--dsh-max-tokens", "0"],
        environ={"DEEPSEEK_API_KEY": "fixture-token"},
        module_probe=lambda _: pytest.fail("ordinary OAR Turn probed the Python SDK"),
    )
    assert invalid["available"] is False
    assert invalid["unavailable_reason"] == INVALID_OUTPUT_TOKEN_LIMIT
    assert invalid["output_token_budget"]["valid"] is False


def test_managed_executor_reports_the_operator_credential_and_endpoint():
    binding = managed_executor_binding(
        "dsh",
        environ={
            "DEEPSEEK_API_KEY": "sk-operator",
            "DEEPSEEK_BASE_URL": "https://example.invalid",
        },
        module_probe=_RUNTIME,
    )

    assert binding == {
        "schema_version": MANAGED_EXECUTOR_BINDING_SCHEMA_VERSION,
        "executor": "dsh",
        "executor_kind": EXECUTOR_KIND_MANAGED,
        "credential_env": "DEEPSEEK_API_KEY",
        "endpoint_env": "DEEPSEEK_BASE_URL",
        # The agent-facing payload names what would run, not the shipped
        # constants it agrees with.
        "execution_profile": (
            f"{MANAGED_MODEL_DEFAULT}@{MANAGED_REASONING_EFFORT_DEFAULT}"
        ),
        "output_token_budget": {
            "schema_version": DSH_OUTPUT_TOKEN_BUDGET_SCHEMA_VERSION,
            "scope": OUTPUT_TOKEN_LIMIT_SCOPE,
            "max_tokens": DEFAULT_DSH_OUTPUT_TOKEN_LIMIT,
            "valid": True,
            "source": "product_default",
            "final_response_reserve_supported": False,
            "hard_tool_budget_supported": False,
        },
        "operator_credential_bound": True,
        "available": True,
        "unavailable_reason": None,
        "unavailable_remediation": [],
        "runtime_probe": {
            "schema_version": MANAGED_RUNTIME_PROBE_SCHEMA_VERSION,
            "module": DSH_RUNTIME_MODULE,
            "scope": RUNTIME_PROBE_SCOPE_INTERPRETER,
            "available": True,
        },
    }


def test_the_runtime_verdict_states_what_it_is_a_claim_about():
    """A process-level answer must not read as a machine-level fact."""

    present = managed_executor_binding(
        "dsh",
        environ={"DEEPSEEK_API_KEY": "sk-operator"},
        module_probe=_RUNTIME,
    )
    absent = managed_executor_binding(
        "dsh",
        environ={"DEEPSEEK_API_KEY": "sk-operator"},
        module_probe=_NO_RUNTIME,
    )
    individual = managed_executor_binding("codex-cli")

    # The probe follows the same seam the verdict does, so a caller that
    # injects one gets both facts from one answer.
    assert present["runtime_probe"]["available"] is True
    assert absent["runtime_probe"]["available"] is False
    assert absent["runtime_probe"]["scope"] == RUNTIME_PROBE_SCOPE_INTERPRETER
    assert absent["runtime_probe"]["module"] == DSH_RUNTIME_MODULE
    # An individual executor probes no runtime, and the field is still present
    # so no reader branches on its absence.
    assert individual["runtime_probe"] is None
    # This readback travels into the Turn execution payload, so it must stay
    # public-safe: no absolute path, no credential value.
    serialized = json.dumps(absent["runtime_probe"])
    assert "/" not in serialized and "sk-operator" not in serialized, serialized


def test_managed_executor_fails_closed_when_the_runtime_is_missing():
    binding = managed_executor_binding(
        "dsh",
        environ={"DEEPSEEK_API_KEY": "sk-operator"},
        module_probe=_NO_RUNTIME,
    )

    assert binding["available"] is False
    assert binding["unavailable_reason"] == DSH_RUNTIME_UNAVAILABLE
    assert binding["unavailable_remediation"] == [
        REMEDY_CONFIGURE_DSH_RUNTIME,
        REMEDY_SELECT_INDIVIDUAL_HOST,
    ]


def test_the_refusal_names_the_operator_reachable_exits():
    """A typed reason alone leaves the operator to guess the way out."""

    binding = managed_executor_binding("dsh", environ={}, module_probe=_RUNTIME)
    refusal = managed_executor_unavailable_payload(
        {"managed_executor": binding},
        execute=True,
        host_projection={"host": "dsh"},
    )

    assert binding["unavailable_remediation"] == [
        REMEDY_CONFIGURE_OPERATOR_CREDENTIAL,
        REMEDY_SELECT_INDIVIDUAL_HOST,
    ]
    assert refusal is not None
    assert refusal["reason"] == OPERATOR_CREDENTIAL_UNCONFIGURED
    # The exits travel as data: the credential variable to set and the host to
    # select instead, so no caller has to re-derive them from the reason.
    assert refusal["remediation"] == binding["unavailable_remediation"]
    assert refusal["remediation_host"] == "codex-cli"
    assert refusal["remediation_env_vars"] == ["DEEPSEEK_API_KEY"]


def test_a_refused_execution_profile_names_its_own_remedy():
    binding = managed_executor_binding(
        "dsh",
        environ={
            "DEEPSEEK_API_KEY": "sk-operator",
            "LOOPX_TURN_REASONING_EFFORT": "turbo",
        },
        module_probe=_RUNTIME,
    )

    assert binding["unavailable_reason"] == INVALID_REASONING_EFFORT
    assert binding["unavailable_remediation"] == [
        REMEDY_CORRECT_EXECUTION_PROFILE,
        REMEDY_SELECT_INDIVIDUAL_HOST,
    ]


def test_a_launchable_executor_offers_no_remedy():
    binding = managed_executor_binding(
        "dsh",
        environ={"DEEPSEEK_API_KEY": "sk-operator"},
        module_probe=_RUNTIME,
    )

    assert binding["available"] is True
    assert binding["unavailable_remediation"] == []


def test_configured_runner_hook_makes_the_managed_host_launchable():
    binding = managed_executor_binding(
        "dsh",
        environ={"DEEPSEEK_API_KEY": "sk-operator"},
        dsh_runner_configured=True,
        module_probe=_NO_RUNTIME,
    )

    assert binding["available"] is True
    assert binding["unavailable_reason"] is None


def test_managed_executor_reports_an_unconfigured_credential_without_inventing_one():
    binding = managed_executor_binding(
        "dsh",
        environ={},
        dsh_runner_configured=True,
        module_probe=_RUNTIME,
    )

    assert binding["credential_env"] is None
    assert binding["endpoint_env"] is None


def test_managed_selection_without_the_operator_credential_fails_closed():
    """The managed host authenticates with the operator credential or not at all."""

    binding = managed_executor_binding("dsh", environ={}, module_probe=_RUNTIME)

    assert binding["executor_kind"] == EXECUTOR_KIND_MANAGED
    assert binding["operator_credential_bound"] is False
    assert binding["available"] is False
    assert binding["unavailable_reason"] == OPERATOR_CREDENTIAL_UNCONFIGURED


@pytest.mark.parametrize("blank", ["", "   "])
def test_blank_credential_counts_as_unconfigured(blank):
    binding = managed_executor_binding(
        "dsh", environ={"DEEPSEEK_API_KEY": blank}, module_probe=_RUNTIME
    )

    assert binding["credential_env"] is None
    assert binding["available"] is False
    assert binding["unavailable_reason"] == OPERATOR_CREDENTIAL_UNCONFIGURED


def test_configured_runner_hook_counts_as_an_operator_credential_boundary():
    binding = managed_executor_binding(
        "dsh",
        environ={},
        dsh_runner_configured=True,
        module_probe=_NO_RUNTIME,
    )

    assert binding["operator_credential_bound"] is True
    assert binding["available"] is True
    assert binding["runtime_probe"] == {
        "schema_version": MANAGED_RUNTIME_PROBE_SCHEMA_VERSION,
        "scope": "configured_runner",
        "module": None,
        "available": True,
    }


def test_individual_and_generic_executors_are_not_operator_credential_bound():
    for host in ("codex-cli", "generic-cli"):
        binding = managed_executor_binding(host, environ={"DEEPSEEK_API_KEY": "sk-x"})

        assert binding["operator_credential_bound"] is False, binding


@pytest.mark.parametrize(
    ("host", "expected_kind"),
    [
        ("codex-cli", EXECUTOR_KIND_INDIVIDUAL),
        ("claude-code", EXECUTOR_KIND_INDIVIDUAL),
        ("generic-cli", EXECUTOR_KIND_GENERIC),
    ],
)
def test_other_hosts_make_no_launch_claim_and_carry_no_operator_env(
    host, expected_kind
):
    binding = managed_executor_binding(
        host,
        environ={"DEEPSEEK_API_KEY": "sk-operator"},
        module_probe=_RUNTIME,
    )

    assert binding["executor_kind"] == expected_kind
    assert binding["available"] is None
    assert binding["unavailable_reason"] is None
    assert binding["credential_env"] is None
    assert binding["endpoint_env"] is None
    assert binding["operator_credential_bound"] is False


@pytest.mark.parametrize(
    "environ, expected_host, expected_kind",
    [
        ({}, INDIVIDUAL_TURN_HOST, EXECUTOR_KIND_INDIVIDUAL),
        (
            {"DEEPSEEK_API_KEY": "sk-operator"},
            MANAGED_TURN_HOST,
            EXECUTOR_KIND_MANAGED,
        ),
        ({"DEEPSEEK_API_KEY": "   "}, INDIVIDUAL_TURN_HOST, EXECUTOR_KIND_INDIVIDUAL),
    ],
)
def test_default_resolution_reads_back_the_executor_it_selected(
    environ, expected_host, expected_kind
):
    default_host = resolve_default_turn_host(environ)
    binding = managed_executor_binding(
        default_host,
        environ=environ,
        module_probe=_RUNTIME,
    )

    # The default follows the operator credential, and the readback names the
    # executor that default resolved to. Whether a managed executor may run here
    # stays a separate, explicitly projected fact.
    assert default_host == expected_host
    assert binding["executor_kind"] == expected_kind
    if expected_kind == EXECUTOR_KIND_MANAGED:
        assert binding["available"] is True
        assert binding["unavailable_reason"] is None


def test_endpoint_without_credential_does_not_select_the_managed_default():
    environ = {"DEEPSEEK_BASE_URL": "https://example.invalid"}
    binding = managed_executor_binding("codex-cli", environ=environ)

    assert resolve_default_turn_host(environ) == INDIVIDUAL_TURN_HOST
    assert binding["endpoint_env"] is None


def test_managed_binding_projects_the_execution_profile_and_its_source():
    binding = managed_executor_binding(
        "dsh",
        environ={
            "DEEPSEEK_API_KEY": "sk-operator",
            "LOOPX_TURN_MODEL": "fixture-model",
            "LOOPX_TURN_REASONING_EFFORT": "max",
        },
        module_probe=_RUNTIME,
    )

    # An owner-set value appears as itself, so it is never read as the shipped
    # default; the shipped provider is not restated.
    assert binding["execution_profile"] == "fixture-model@max"
    # An explicit argument outranks the environment and says so.
    overridden = managed_executor_binding(
        "dsh",
        environ={"DEEPSEEK_API_KEY": "sk-operator", "LOOPX_TURN_MODEL": "fixture-model"},
        module_probe=_RUNTIME,
        model="cli-model",
    )["execution_profile"]
    assert overridden == "cli-model@high"


def test_a_deviating_provider_is_named_in_the_profile_line():
    # Dropping the provider unconditionally would let the line claim a profile
    # this Turn would not use, so a non-shipped provider is spelled out.
    binding = managed_executor_binding(
        "dsh",
        environ={
            "DEEPSEEK_API_KEY": "sk-operator",
            "LOOPX_TURN_PROVIDER": "fixture-provider",
        },
        module_probe=_RUNTIME,
    )

    assert binding["execution_profile"] == "fixture-provider/deepseek-flash@high"


def test_unconfigured_non_managed_hosts_carry_no_execution_profile():
    for host in ("codex-cli", "generic-cli"):
        binding = managed_executor_binding(
            host, environ={"DEEPSEEK_API_KEY": "sk-operator"}, module_probe=_RUNTIME
        )

        assert binding["execution_profile"] is None, binding
        assert binding.get("output_token_budget") is None, binding


def test_managed_binding_projects_the_per_request_output_budget() -> None:
    defaulted = managed_executor_binding(
        "dsh",
        environ={"DEEPSEEK_API_KEY": "sk-operator"},
        module_probe=_RUNTIME,
    )
    explicit = managed_executor_binding(
        "dsh",
        environ={"DEEPSEEK_API_KEY": "sk-operator"},
        module_probe=_RUNTIME,
        max_tokens=5_000,
    )

    assert defaulted["output_token_budget"] == {
        "schema_version": DSH_OUTPUT_TOKEN_BUDGET_SCHEMA_VERSION,
        "scope": "per_model_request",
        "max_tokens": DEFAULT_DSH_OUTPUT_TOKEN_LIMIT,
        "valid": True,
        "source": "product_default",
        "final_response_reserve_supported": False,
        "hard_tool_budget_supported": False,
    }
    assert explicit["output_token_budget"]["max_tokens"] == 5_000
    assert explicit["output_token_budget"]["source"] == "explicit_argument"


@pytest.mark.parametrize("invalid", [0, -1, True])
def test_invalid_output_token_limit_fails_closed(invalid: object) -> None:
    binding = managed_executor_binding(
        "dsh",
        environ={"DEEPSEEK_API_KEY": "sk-operator"},
        module_probe=_RUNTIME,
        max_tokens=invalid,  # type: ignore[arg-type]
    )

    assert binding["available"] is False
    assert binding["unavailable_reason"] == "invalid_output_token_limit"
    assert binding["output_token_budget"]["valid"] is False
    assert binding["output_token_budget"]["max_tokens"] is None


def test_an_unsupported_effort_fails_closed_before_launch():
    # The endpoint rejects an effort outside its vocabulary, so the readback
    # refuses instead of letting a bounded Turn spend itself on that request.
    binding = managed_executor_binding(
        "dsh",
        environ={
            "DEEPSEEK_API_KEY": "sk-operator",
            "LOOPX_TURN_REASONING_EFFORT": "turbo",
        },
        module_probe=_RUNTIME,
    )

    # The refused effort is visible next to the typed verdict, so a reader does
    # not have to re-derive which configured value the endpoint rejected.
    assert binding["execution_profile"] == "deepseek-flash@turbo"
    assert binding["available"] is False
    assert binding["unavailable_reason"] == INVALID_REASONING_EFFORT


def test_a_missing_launch_fact_still_outranks_the_profile_verdict():
    binding = managed_executor_binding(
        "dsh",
        environ={"LOOPX_TURN_REASONING_EFFORT": "turbo"},
        module_probe=_RUNTIME,
    )

    # One typed reason per readback: the missing credential is the fact that
    # decides whether this executor launches at all.
    assert binding["unavailable_reason"] == OPERATOR_CREDENTIAL_UNCONFIGURED
    assert binding["execution_profile"] == "deepseek-flash@turbo"


def test_the_agent_facing_profile_line_stays_one_bounded_line():
    shipped = managed_execution_profile_line(managed_execution_profile({}))

    assert shipped == f"{MANAGED_MODEL_DEFAULT}@{MANAGED_REASONING_EFFORT_DEFAULT}"
    assert MANAGED_PROVIDER_DEFAULT not in shipped
    # The budget this line has to fit is per planned Turn, so it must stay far
    # below the object form's ~360 characters.
    assert len(shipped) < 64
