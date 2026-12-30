"""A runtime override selects storage, not a second policy for the same ledger."""

import json
from pathlib import Path

import pytest

import test_quota_settlement_cli as cli


@pytest.fixture(params=["file", "sqlite"])
def projected_goal(tmp_path: Path, request):
    project, runtime, registry = cli._write_fixture(tmp_path, provider=request.param)
    mirror = tmp_path / "registry.global.json"
    state = json.loads(registry.read_text())
    state["registry_role"] = "global-local"
    state["goals"][0]["source_registry"] = str(registry)
    mirror.write_text(json.dumps(state))

    def spend(root, *, execute=True):
        return cli._run_cli(
            mirror, root, "quota", "spend-slot", "--source", "controller",
            "--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID,
            *(["--execute"] if execute else []), cwd=project,
        )

    return project, runtime, registry, request.param, spend


def test_explicit_source_runtime_checks_current_member_even_for_preview(projected_goal):
    _, runtime, registry, _, spend = projected_goal
    source = json.loads(registry.read_text())
    source["goals"][0]["coordination"]["registered_agents"] = ["other-agent"]
    registry.write_text(json.dumps(source))
    for execute in (False, True):
        code, reply = spend(runtime, execute=execute)
        assert code == 1 and reply["error_code"] == "quota_agent_not_registered"
        assert cli._spend_run_count(runtime) == 0


@pytest.mark.parametrize("relative", [False, True])
def test_override_uses_registry_root_and_current_quota(projected_goal, relative):
    _, runtime, registry, _, spend = projected_goal
    source = json.loads(registry.read_text())
    source["goals"][0]["quota"]["allowed_slots"] = 0
    registry.write_text(json.dumps(source))
    root = Path(runtime.name) if relative else runtime
    assert spend(root)[0] == 1
    assert cli._spend_run_count(runtime) == 0
    source["goals"][0]["quota"]["allowed_slots"] = 1
    registry.write_text(json.dumps(source))
    assert spend(root)[0] == 0
    assert cli._spend_run_count(runtime) == 1


def test_unresolved_source_does_not_authorize_a_mirror_spend(projected_goal):
    _, runtime, registry, _, spend = projected_goal
    source = json.loads(registry.read_text())
    source["goals"] = []
    registry.write_text(json.dumps(source))
    code, reply = spend(runtime)
    assert code == 1 and reply["error_code"] == "QUOTA_VALIDATION_FAILED"
    assert cli._spend_run_count(runtime) == 0


def test_distinct_recovery_ledger_is_not_redirected(projected_goal, tmp_path):
    project, runtime, registry, provider, spend = projected_goal
    source = json.loads(registry.read_text())
    source["goals"][0]["quota"]["allowed_slots"] = 0
    registry.write_text(json.dumps(source))
    separate = tmp_path / "recovery"
    cli._initialize_fixture_authority(project, separate, provider=provider)
    assert spend(separate)[0] == 0
    assert cli._spend_run_count(separate) == 1
    assert cli._spend_run_count(runtime) == 0
