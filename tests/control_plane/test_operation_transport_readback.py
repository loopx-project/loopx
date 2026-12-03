"""The original delegation CLI distinguishes transport from model readiness."""

import json

import pytest

from test_delegation_cli import cli
from test_local_delegation import service as delegation_service

service = delegation_service


@pytest.mark.parametrize("configured", [False, None, "true", 1, [True]])
def test_dsh_transport_requires_explicit_native_module_observation(configured):
    from loopx.control_plane.effect_runtime import effect_runtime_result

    result = effect_runtime_result("operation.managed_transport.project", {
        "host": "dsh", "dsh_operation_module_configured": configured,
        "model": "fixture-model", "reasoning_effort": "high",
    })
    assert result["reason"] == "operation_transport_host_unsupported"
    assert result["transport"]["configuration_valid"] is False
    assert result["transport"]["runtime_qualified"] is False


@pytest.mark.parametrize("host", [["codex-cli"], {"host": "codex-cli"}, None, True, 1])
def test_supported_host_readback_never_coerces_an_invalid_host(host):
    from loopx.control_plane.effect_runtime import effect_runtime_result

    result = effect_runtime_result("operation.managed_transport.project", {
        "host": host, "sandbox": "read-only", "model": "test-model",
        "reasoning_effort": "high",
    })
    assert result["reason"] == "operation_transport_host_unsupported"
    assert result["remediation"] == ["select_supported_operation_host"]
    assert result["transport"]["configuration_valid"] is False


@pytest.mark.parametrize("sandbox", [["read-only"], ["workspace-write"], {"sandbox": "read-only"}, None, True, 1])
def test_supported_sandbox_readback_never_coerces_an_invalid_sandbox(sandbox):
    from loopx.control_plane.effect_runtime import effect_runtime_result

    result = effect_runtime_result("operation.managed_transport.project", {
        "host": "codex-cli", "sandbox": sandbox, "model": "test-model",
        "reasoning_effort": "high",
    })
    assert result["reason"] == "operation_transport_sandbox_unsupported"
    assert result["remediation"] == ["select_supported_operation_sandbox"]
    assert result["transport"]["configuration_valid"] is False


@pytest.mark.parametrize(
    ("options", "reason", "remedy"),
    [
        (
            ["--host", "codex-cli", "--codex-model", "test-model",
             "--codex-reasoning-effort", "high", "--codex-sandbox", "danger-full-access"],
            "operation_transport_sandbox_unsupported", "select_supported_operation_sandbox",
        ),
        (
            ["--host", "codex-cli"],
            "operation_transport_profile_required", "correct_execution_profile",
        ),
    ],
)
def test_original_cli_inspection_returns_typed_transport_recovery_without_effects(
    service, options, reason, remedy,
):
    root, runner = service
    config = json.loads(runner.config.read_text())
    config["bindings"][0]["host_args"] = [*options, "--codex-operation-tools"]
    runner.config.write_text(json.dumps(config))
    before = runner.config.read_bytes(), runner.registry.read_bytes()

    status, result = cli(runner, "inspect", "--binding-id", "analysis")

    assert status == 0, result
    assert result["executor"]["host"] == options[1]
    assert result["executor"]["available"] is False
    assert result["executor"]["reason"] == reason
    assert result["executor"]["unavailable_remediation"] == [remedy]
    transport = result["executor"]["operation_transport"]
    assert transport["supported_hosts"] == ["codex-cli"]
    assert transport["supported_sandboxes"] == ["read-only", "workspace-write"]
    assert transport["configuration_valid"] is False
    assert transport["runtime_qualified"] is False
    assert transport["human_confirmation_required"] is True
    assert transport["first_consumption_required"] is True
    assert not any(result["effects"].values())
    assert not (root / "host-started").exists()
    assert before == (runner.config.read_bytes(), runner.registry.read_bytes())


def test_cli_does_not_repurpose_codex_operation_flag_for_a_dsh_executor(service):
    root, runner = service
    config = json.loads(runner.config.read_text())
    config["bindings"][0]["host_args"] = [
        "--host", "dsh", "--dsh-runner", "fixture-runner.py",
        "--dsh-provider", "deepseek-official", "--dsh-model", "deepseek-flash",
        "--dsh-reasoning-effort", "high", "--codex-operation-tools",
    ]
    runner.config.write_text(json.dumps(config))
    before = runner.config.read_bytes(), runner.registry.read_bytes()

    status, result = cli(runner, "inspect", "--binding-id", "analysis")

    # The original argv owner rejects this before executor projection. Keep
    # that boundary; direct binding readback does not qualify a DSH CLI route.
    assert status == 1
    assert result["ok"] is False
    assert "--codex-operation-tools requires the codex-cli host" in result["error"]
    assert not (root / "host-started").exists()
    assert before == (runner.config.read_bytes(), runner.registry.read_bytes())


@pytest.mark.parametrize(("limit", "reason"), [(1024, "oar_dsh_output_token_limit_unsupported"), (32_768, "oar_dsh_output_token_limit_unsupported"), (32_769, "invalid_output_token_limit")])
def test_dsh_operation_budget_matches_cli_inspection(service, monkeypatch, limit, reason):
    from loopx.control_plane.turn_driver.host_binding import managed_executor_binding_from_host_args

    root, runner = service
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-token")
    argv = ["--host=dsh", "--dsh-operation-module", "oar",
            "--dsh-max-tokens", str(limit)]
    config = json.loads(runner.config.read_text())
    config["bindings"][0]["host_args"] = argv
    runner.config.write_text(json.dumps(config))
    planned = managed_executor_binding_from_host_args(argv)

    status, inspected = cli(runner, "inspect", "--binding-id", "analysis")
    assert status == 0, inspected
    assert inspected["executor"]["reason"] == planned["unavailable_reason"] == reason
    assert inspected["executor"]["available"] is planned["available"]
    assert not (root / "host-started").exists()


@pytest.mark.parametrize("selector", ["oar", "/fixture/operation.js"])
def test_operation_runner_conflict_reaches_delegation_planning_and_cli(service, monkeypatch, selector):
    from loopx.control_plane.agent_context import project_goal_agent_context
    from loopx.control_plane.turn_driver.host_binding import managed_executor_binding_from_host_args

    root, runner = service
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-token")
    config = json.loads(runner.config.read_text())
    argv = ["--host=dsh", "--dsh-operation-module", selector, "--dsh-runner=fixture-runner.py"]
    config["bindings"][0]["host_args"] = argv
    config_ref = ".loopx/config/delegations.json"
    runner.config = root / config_ref
    runner.config.parent.mkdir(parents=True, exist_ok=True)
    runner.config.write_text(json.dumps(config))
    policy = {"mode": "multi_subagent", "allowed": True, "max_children": 2,
              "execution_config": config_ref}
    packet = project_goal_agent_context(
        phase="before_delegate",
        scope={"goal_id": runner.goal_id, "agent_id": runner.agent_id, "todo_id": None},
        goal={"id": runner.goal_id, "repo": str(root), "spawn_policy": policy},
        registry_path=runner.registry, runtime_root=runner.root,
    )
    route, = packet["contributions"][0]["facts"]["delegation_context"]["routes"]
    binding = managed_executor_binding_from_host_args(argv)
    assert binding["operation_transport"]["configuration_valid"] is False
    assert binding["available"] is False
    assert route["runtime_readiness"] == route["readiness"] == "blocked"
    assert route["reason_code"] == binding["unavailable_reason"] == "operation_transport_runner_conflict"
    assert binding["unavailable_remediation"] == ["remove_dsh_runner"]
    status, inspected = cli(runner, "inspect", "--binding-id", "analysis")
    assert status == 1 and "without --dsh-runner" in inspected["error"]
    assert not (root / "host-started").exists()
