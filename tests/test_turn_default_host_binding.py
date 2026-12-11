"""The default Turn host follows the operator credential; explicit selection wins."""

from __future__ import annotations

import pytest

from loopx.cli import build_parser
from loopx.cli_commands.turn_registration import turn_cli_execution_mode
from loopx.control_plane import operator_provider
from loopx.control_plane.operator_credential import configured_operator_credential
from loopx.control_plane.turn_driver.host_binding import (
    INDIVIDUAL_TURN_HOST,
    MANAGED_TURN_HOST,
    TURN_HOST_ENV_VAR,
    TURN_HOST_SOURCE_EXPLICIT_CONFIG,
    TURN_HOST_SOURCE_NO_OPERATOR_CREDENTIAL,
    TURN_HOST_SOURCE_OPERATOR_CREDENTIAL,
    resolve_default_turn_host,
    selected_turn_host,
)


@pytest.fixture(autouse=True)
def isolated_machine_credential_store(tmp_path, monkeypatch):
    """CLI default tests must not read the developer machine's provider store."""
    monkeypatch.setattr(operator_provider, "select_default_runtime_root", lambda: tmp_path / "machine")


def test_managed_credential_selects_the_managed_default_host():
    assert MANAGED_TURN_HOST == "dsh"
    environ = {"DEEPSEEK_API_KEY": "sk-operator"}

    assert resolve_default_turn_host(environ) == MANAGED_TURN_HOST
    assert selected_turn_host(environ) == (
        MANAGED_TURN_HOST,
        TURN_HOST_SOURCE_OPERATOR_CREDENTIAL,
    )


@pytest.mark.parametrize(
    "environ",
    [
        {"DEEPSEEK_API_KEY": ""},
        {"DEEPSEEK_API_KEY": "   "},
        {"DEEPSEEK_BASE_URL": "https://example.invalid"},
        {},
    ],
)
def test_no_usable_credential_defaults_to_the_individual_host(environ):
    """Without an operator credential the default is the host that can run."""

    assert INDIVIDUAL_TURN_HOST == "codex-cli"
    assert resolve_default_turn_host(environ) == INDIVIDUAL_TURN_HOST
    assert selected_turn_host(environ) == (
        INDIVIDUAL_TURN_HOST,
        TURN_HOST_SOURCE_NO_OPERATOR_CREDENTIAL,
    )


@pytest.mark.parametrize(
    "environ",
    [
        {TURN_HOST_ENV_VAR: "codex-cli", "DEEPSEEK_API_KEY": "sk-operator"},
        {TURN_HOST_ENV_VAR: "codex-cli"},
        {TURN_HOST_ENV_VAR: "dsh", "DEEPSEEK_API_KEY": ""},
    ],
)
def test_an_explicit_selection_ignores_the_credential(environ):
    """A credential resolves the shipped default only, never an explicit host."""

    assert selected_turn_host(environ) == (
        environ[TURN_HOST_ENV_VAR],
        TURN_HOST_SOURCE_EXPLICIT_CONFIG,
    )
    assert resolve_default_turn_host(environ) == environ[TURN_HOST_ENV_VAR]


def test_explicit_config_repoints_the_default_host():
    environ = {TURN_HOST_ENV_VAR: "codex-cli", "DEEPSEEK_API_KEY": "sk-operator"}

    assert selected_turn_host(environ) == (
        "codex-cli",
        TURN_HOST_SOURCE_EXPLICIT_CONFIG,
    )
    assert resolve_default_turn_host(environ) == "codex-cli"


def test_configured_credential_names_the_env_var():
    assert (
        configured_operator_credential({"DEEPSEEK_API_KEY": "sk-operator"})
        == "DEEPSEEK_API_KEY"
    )
    assert configured_operator_credential({}) is None


def _turn_argv(command: str) -> list[str]:
    argv = ["turn", command, "--goal-id", "goal-x", "--agent-id", "agent-x"]
    if command == "run-once":
        argv.extend(["--project", "."])
    return argv


def test_run_once_help_separates_user_inputs_from_recovery_and_validation(capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "120")
    with pytest.raises(SystemExit) as exit_info:
        build_parser().parse_args(["turn", "run-once", "--help"])
    assert exit_info.value.code == 0
    help_text = capsys.readouterr().out
    usage = help_text.split("\n\n", 1)[0]
    assert "--goal-id GOAL_ID --agent-id AGENT_ID --project PROJECT [options]" in usage
    assert "--resume-turn-key" not in usage

    headings = [
        ("Turn and host", ("--host", "--execute")),
        (
            "Context and Controller roles",
            ("--context-strategy-mode", "--codex-controller-worker-preview", "--fold-mode", "--research-mode"),
        ),
        ("Permissions and validation", ("--codex-sandbox", "--validation-command-json", "--validation-from-task")),
        ("Recovery and orchestration", ("--resume-turn-key", "--confirmed-operation-id")),
        ("Host adapter configuration", ("--host-command-json", "--host-recovery-command-json", "--ark-ma-agent-id")),
        ("DeepSeek Harness", ("--dsh-cordis",)),
    ]
    remaining = help_text
    for (heading, options), (next_heading, _) in zip(headings, headings[1:] + [("End of options", ())]):
        before, separator, remaining = remaining.partition(f"\n{heading}:\n")
        assert separator, f"{heading} missing after {before[-80:]}"
        section = remaining.split(f"\n{next_heading}:\n", 1)[0]
        assert all(option in section for option in options)

    normalized_help = " ".join(help_text.replace("-\n", "-").split())
    assert "Only eligible interrupted host sessions resume" in normalized_help
    assert "terminal startup or missing-session failures" in normalized_help
    assert "repair the host or pass --iteration-context fresh" in normalized_help
    assert "terminal startup or missing agent-scoped sessions require host repair or explicit fresh" in normalized_help


@pytest.mark.parametrize("command", ["plan", "run-once"])
@pytest.mark.parametrize(
    "environ, expected_host",
    [
        ({}, "codex-cli"),
        ({"DEEPSEEK_API_KEY": "sk-operator"}, "dsh"),
        ({"DEEPSEEK_API_KEY": "   "}, "codex-cli"),
    ],
)
def test_cli_default_follows_the_operator_credential(
    command, environ, expected_host, monkeypatch
):
    for name in ("DEEPSEEK_API_KEY", TURN_HOST_ENV_VAR):
        monkeypatch.delenv(name, raising=False)
    for name, value in environ.items():
        monkeypatch.setenv(name, value)

    assert build_parser().parse_args(_turn_argv(command)).host == expected_host


@pytest.mark.parametrize("command", ["plan", "run-once"])
def test_explicit_config_environment_repoints_the_cli_default(command, monkeypatch):
    monkeypatch.setenv(TURN_HOST_ENV_VAR, "codex-cli")

    assert build_parser().parse_args(_turn_argv(command)).host == "codex-cli"


def test_explicit_host_flag_wins_over_the_default(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-operator")
    monkeypatch.setenv(TURN_HOST_ENV_VAR, "dsh")

    args = build_parser().parse_args([*_turn_argv("run-once"), "--host", "generic-cli"])

    assert args.host == "generic-cli"


def test_codex_managed_agent_profile_is_explicit_cli_configuration():
    args = build_parser().parse_args(
        [
            *_turn_argv("run-once"),
            "--host",
            "codex-cli",
            "--codex-model",
            "gpt-5.6-sol",
            "--codex-reasoning-effort",
            "xhigh",
        ]
    )

    assert args.codex_model == "gpt-5.6-sol"
    assert args.codex_reasoning_effort == "xhigh"


@pytest.mark.parametrize("command", ["plan", "run-once"])
def test_default_execution_mode_follows_the_selected_host(command, monkeypatch):
    for name in ("DEEPSEEK_API_KEY", TURN_HOST_ENV_VAR):
        monkeypatch.delenv(name, raising=False)
    individual_default = build_parser().parse_args(_turn_argv(command))

    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-operator")
    managed = build_parser().parse_args(_turn_argv(command))

    # The managed host runs bounded headless Turns; pairing it with a visible
    # interactive mode would make that default unschedulable.
    # run-once ships only the isolated-headless mode, so it keeps that either way.
    assert managed.host == MANAGED_TURN_HOST
    assert turn_cli_execution_mode(managed.host, managed.execution_mode) == "isolated-headless"
    assert individual_default.host == INDIVIDUAL_TURN_HOST
    assert turn_cli_execution_mode(individual_default.host, individual_default.execution_mode) == (
        "interactive-visible" if command == "plan" else "isolated-headless"
    )
