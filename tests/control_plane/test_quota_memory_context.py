"""The App guard must deliver enabled guidance, not only a recall receipt."""
from __future__ import annotations

from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import shlex

import pytest

from loopx.cli import main
from loopx.capabilities.agent_turn_recall.runtime import (
    run_configured_agent_turn_recall_fail_open,
)
from loopx.capabilities.reward_memory.experiment import resolve_reward_memory_experiment
from loopx.capabilities.reward_memory.turn_hooks import memory_context_result
from loopx.control_plane.capability_hooks import (
    TurnContextHookRegistration, dispatch_turn_context_hooks, project_turn_context,
)
from tests.capabilities.test_agent_turn_recall import RecallProvider, active_record
from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime
from tests.control_plane.codex_checkpoint_fixture import read_cli_policy_payload
from tests.control_plane.reward_memory_host_fixture import enable_live_memory
from tests.control_plane.test_quota_settlement_cli import (
    AGENT_ID, ALTERNATIVE_TODO_ID, GOAL_ID, _configure_selectable_alternative,
    _initialize_fixture_authority, _write_fixture,
)


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory: pytest.TempPathFactory):
    """Share one disposable SQLite-enabled Effect runtime across this module."""
    with managed_module_sqlite_runtime(tmp_path_factory, "quota-memory-context-runtime"):
        yield


def run_cli(args: list[str]) -> dict:
    output = StringIO()
    with redirect_stdout(output):
        code = main(args)
    assert code == 0, output.getvalue()[:1200]
    return read_cli_policy_payload(output.getvalue(), returncode=code)


def quota_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
    *, selectable_alternative: bool = False,
):
    project, runtime, registry = _write_fixture(tmp_path)
    state = project / f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md"
    state.write_text(state.read_text().replace(
        "action_kind=validate", "action_kind=validate continuation_policy=same_agent_non_delivery"))
    if selectable_alternative:
        _configure_selectable_alternative(project)
    _initialize_fixture_authority(project, runtime, provider=provider)
    monkeypatch.chdir(project)
    return registry, ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("entry", ["quota", "thin-heartbeat"])
def test_real_app_guard_delivers_scoped_memory_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, entry: str,
) -> None:
    registry, route = quota_fixture(tmp_path, monkeypatch, provider)
    enable_live_memory(registry, recall=True, ingest=True)
    _, config = resolve_reward_memory_experiment(
        registry_path=registry, goal_id=GOAL_ID, agent_id=AGENT_ID)
    memory = RecallProvider(active_record(config, expires_at="2099-01-01T00:00:00+00:00"))
    monkeypatch.setattr(
        "loopx.capabilities.agent_turn_recall.run_configured_agent_turn_recall_fail_open",
        lambda **kwargs: run_configured_agent_turn_recall_fail_open(**kwargs, provider=memory))
    turn = "app-memory-delivery"
    if entry == "thin-heartbeat":
        bootstrap = run_cli(route + ["heartbeat-prompt", "--thin", "--codex-app",
            "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
            "--available-capability", "filesystem_read"])
        command = next(line for line in bootstrap["task_body"].splitlines()
            if line.startswith("loopx ") and "quota should-run" in line)
        args = shlex.split(command.replace('${LOOPX_TURN:?}', turn))[1:]
    else:
        args = route + ["quota", "should-run", "--goal-id", GOAL_ID,
            "--agent-id", AGENT_ID, "--codex-app", "--turn-instance-id", turn,
            "--available-capability", "filesystem_read"]
    first = run_cli(args)
    assert first["should_run"] is True
    assert first["reward_memory_recall"]["status"] == "applied"
    assert memory.calls == 1
    # Participation stays small. The complete private input has one carrier.
    assert first["reward_memory_recall"]["context"] is None
    contributions = first.get("turn_context_contributions", [])
    assert len(contributions) == 1
    contribution = contributions[0]
    guidance = contribution["context_fields"]["reward_memory_recall"]["context"]["guidance"]
    assert len(guidance) == 1 and guidance[0]["content_summary"]
    assert project_turn_context(first)["reward_memory_recall"]["context"]["guidance"] == guidance
    assert contribution["result_fields"]["reward_memory_reflection_json"]["maxLength"] == 2400
    assert "private, non-authoritative" in contribution["instructions"][0]
    assert any(
        "compare independent task evidence" in item
        for item in contribution["instructions"]
    )
    repeated = run_cli(args)
    assert repeated["ok"] and memory.calls == 1
    assert not repeated.get("reward_memory_recall", {}).get("external_writes_performed")


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("context_delivery", ["off", "auto"])
def test_real_app_guard_recalls_for_explicit_selection_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, context_delivery: str,
) -> None:
    registry, route = quota_fixture(tmp_path, monkeypatch, provider, selectable_alternative=True)
    enable_live_memory(registry, recall=True, ingest=True)
    _, config = resolve_reward_memory_experiment(
        registry_path=registry, goal_id=GOAL_ID, agent_id=AGENT_ID)
    memory = RecallProvider(active_record(config, expires_at="2099-01-01T00:00:00+00:00"))
    monkeypatch.setattr(
        "loopx.capabilities.agent_turn_recall.run_configured_agent_turn_recall_fail_open",
        lambda **kwargs: run_configured_agent_turn_recall_fail_open(**kwargs, provider=memory),
    )
    args = route + [
        "quota", "should-run", "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
        "--codex-app", "--turn-instance-id", "memory-selection", "--context-delivery", context_delivery,
    ]
    if context_delivery == "auto":
        capture_root = tmp_path / "native-captures"
        capture_root.mkdir(mode=0o700)
        args.extend(["--decision-output-root", str(capture_root), "--codex-context-root", str(capture_root)])
    initial = run_cli(args)
    assert initial["interaction_contract"]["agent_channel"]["selection_required"] is True
    assert "reward_memory_recall" not in initial
    assert memory.calls == 0

    selection = [*args, "--todo-id", ALTERNATIVE_TODO_ID]
    choice = run_cli(selection)
    assert choice["heartbeat_receipt"]["status"] == "upgraded"
    assert choice["interaction_contract"]["agent_channel"]["delivery_allowed"] is True
    identity = choice["heartbeat_receipt"]["settlement_identity"]
    assert identity["todo_id"] == ALTERNATIVE_TODO_ID
    recall = project_turn_context(choice)["reward_memory_recall"]
    assert recall["context"]["situation"]["selected_todo"]["todo_id"] == ALTERNATIVE_TODO_ID
    assert recall["context"]["guidance"]
    assert memory.calls == 1

    repeated = run_cli(selection)
    assert repeated["heartbeat_receipt"]["settlement_identity"] == identity
    assert memory.calls == 1
    assert not repeated.get("reward_memory_recall", {}).get("external_writes_performed")


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("mode", ["unconfigured", "disabled", "stale", "provider-unavailable"])
def test_real_app_guard_keeps_base_work_without_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, mode: str,
) -> None:
    registry, route = quota_fixture(tmp_path, monkeypatch, provider)
    if mode != "unconfigured":
        config_path = enable_live_memory(registry)
        if mode == "disabled":
            data = json.loads(registry.read_text())
            data["goals"][0]["control_plane"]["reward_memory"]["enabled"] = False
            registry.write_text(json.dumps(data))
        elif mode == "stale":
            config_path.write_text(config_path.read_text() + "\n")
    memory = RecallProvider(unavailable=True)
    monkeypatch.setattr(
        "loopx.capabilities.agent_turn_recall.run_configured_agent_turn_recall_fail_open",
        lambda **kwargs: run_configured_agent_turn_recall_fail_open(**kwargs, provider=memory))
    guard = run_cli(route + ["quota", "should-run", "--goal-id", GOAL_ID,
        "--agent-id", AGENT_ID, "--codex-app", "--turn-instance-id", "memory-unavailable",
        "--available-capability", "filesystem_read"])
    assert guard["should_run"] is True
    assert guard["interaction_contract"]["agent_channel"]["must_attempt"] is True
    assert memory.calls == (1 if mode == "provider-unavailable" else 0)
    recall = guard["reward_memory_recall"]
    assert recall["status"] != "applied" and not recall["external_writes_performed"]
    for contribution in guard.get("turn_context_contributions", []):
        context = contribution["context_fields"]["reward_memory_recall"].get("context")
        assert not context or not context.get("guidance")
        # Provider degradation does not disable independently enabled reflection.
        assert mode == "provider-unavailable"
        assert contribution["result_fields"]["reward_memory_reflection_json"]["maxLength"] == 2400


def quota_context():
    policy = {"automatic_recall": True, "automatic_ingest": True}
    guard = {"ok": True, "should_run": True, "goal_id": "memory-fixture",
        "mode": "should-run", "effective_action": "normal_run",
        "interaction_contract": {"schema_version": "loopx_interaction_contract_v0",
            "mode": "bounded_delivery", "user_channel": {"action_required": False, "notify": "DONT_NOTIFY"},
            "agent_channel": {"must_attempt": True, "delivery_allowed": True,
                "quiet_noop_allowed": False}, "cli_channel": {}},
        "agent_identity": {"agent_id": "writer", "registered": True},
        "heartbeat_receipt": {"status": "committed", "turn_instance_id": "memory-turn"},
        "goal_boundary": {"capabilities": {"reward_memory": {
            "enabled": True, "configured_for_agent": True, "experiment_available": True,
            **policy}}}}
    recall = {"status": "applied", "context": {"guidance": [{"content_summary": "Scoped guidance."}]},
        "experiment": {"goal_id": "memory-fixture", "agent_id": "writer",
            "enabled": True, "available": True, "configured_for_agent": True, **policy}}
    return guard, recall


@pytest.mark.parametrize("changed", ["goal", "agent", "conflicting-agent", "unregistered",
    "missing-receipt", "uncommitted", "missing-turn", "failed", "skipped",
    "unavailable", "unconfigured", "policy-off", "malformed-envelope"])
def test_app_memory_does_not_outlive_its_binding_or_admission(changed: str) -> None:
    guard, recall = quota_context()
    if changed == "goal":
        guard["goal_id"] = "another-goal"
    elif changed == "agent":
        guard["agent_identity"]["agent_id"] = "another-agent"
    elif changed == "conflicting-agent":
        guard["agent_id"] = "another-agent"
    elif changed == "unregistered":
        guard["agent_identity"]["registered"] = False
    elif changed == "missing-receipt":
        del guard["heartbeat_receipt"]
    elif changed == "uncommitted":
        guard["heartbeat_receipt"]["status"] = "failed"
    elif changed == "missing-turn":
        del guard["heartbeat_receipt"]["turn_instance_id"]
    elif changed == "failed":
        guard["ok"] = False
    elif changed == "skipped":
        guard["should_run"] = False
    elif changed == "unavailable":
        recall["experiment"]["available"] = False
    elif changed == "unconfigured":
        recall["experiment"]["configured_for_agent"] = False
    elif changed == "policy-off":
        guard["goal_boundary"]["capabilities"]["reward_memory"] = {}
    else:
        guard["turn_envelope"] = None
    result = memory_context_result(guard, recall)
    assert result["context_fields"] == {}
    assert result["instructions"] == [] and result["result_fields"] == {}
    assert result["readback"]["reward_memory_recall"]["context"] is None


@pytest.mark.parametrize("changed", ["agent", "policy", "write-scope"])
def test_quota_contribution_is_bound_to_the_projected_authority(changed: str) -> None:
    guard, recall = quota_context()
    result = memory_context_result(guard, recall)
    dispatch_turn_context_hooks(guard, (TurnContextHookRegistration(
        "reward-memory.turn-context", "reward-memory", ("reward_memory_recall",), lambda: result),))
    assert project_turn_context(guard)["reward_memory_recall"]["context"] == recall["context"]
    other = deepcopy(guard)
    if changed == "agent":
        other["agent_identity"]["agent_id"] = "another-agent"
    elif changed == "policy":
        other["goal_boundary"]["capabilities"]["reward_memory"]["automatic_recall"] = False
    else:
        other["goal_boundary"]["write_scope"] = ["another-scope"]
    assert project_turn_context(other) == {}


@pytest.mark.parametrize(("ingest", "summary_bytes"), [(False, 64_782), (True, 63_622)])
def test_recall_preserves_guidance_at_previous_byte_boundary(ingest: bool, summary_bytes: int) -> None:
    guard, recall = quota_context()
    guard["goal_boundary"]["capabilities"]["reward_memory"]["automatic_ingest"] = ingest
    recall["experiment"]["automatic_ingest"] = ingest
    guidance = recall["context"]["guidance"]
    guidance[0]["content_summary"] = "x" * summary_bytes

    result = memory_context_result(guard, recall)
    assert result["context_fields"]["reward_memory_recall"]["context"]["guidance"] == guidance
    assert len(json.dumps(result, separators=(",", ":")).encode()) <= 65_536


@pytest.mark.parametrize("size", [40_000, 70_000])
def test_quota_recall_size_limit_preserves_independently_enabled_ingest(size: int) -> None:
    guard, recall = quota_context()
    recall["context"]["guidance"][0]["content_summary"] = "x" * size
    result = memory_context_result(guard, recall)
    delivered = result["context_fields"]["reward_memory_recall"]
    assert (delivered["context"] is not None) is (size == 40_000)
    assert result["result_fields"]["reward_memory_reflection_json"]["maxLength"] == 2400
    assert any(
        "compare independent task evidence" in item
        for item in result["instructions"]
    ) is (size == 40_000)
    assert len(json.dumps(result, separators=(",", ":")).encode()) <= 65536



def _complete_native_memory_source():
    from loopx.control_plane.quota.turn_envelope import compose_turn_decision

    guard, recall = quota_context()
    guard["retained_provider_evidence"] = {"revision": 1, "integer": 2**80, "float": -0.0}
    result = memory_context_result(guard, recall)
    dispatch_turn_context_hooks(guard, (TurnContextHookRegistration(
        "reward-memory.turn-context", "reward-memory", ("reward_memory_recall",), lambda: result),))
    return compose_turn_decision(guard), recall


def test_complete_native_memory_keeps_exact_source_and_existing_guidance() -> None:
    from loopx.control_plane.quota.turn_envelope import (
        assert_complete_turn_decision, quota_capability_automation_source,
    )

    source, recall = _complete_native_memory_source()
    before = json.dumps(source, ensure_ascii=False, sort_keys=True)
    assert_complete_turn_decision(source)
    assert quota_capability_automation_source(source)["agent_id"] == "writer"
    assert project_turn_context(source)["reward_memory_recall"]["context"] == recall["context"]
    result = memory_context_result(source, recall)
    assert result["context_fields"]["reward_memory_recall"]["context"] == recall["context"]
    assert json.dumps(source, ensure_ascii=False, sort_keys=True) == before


@pytest.mark.parametrize("consumer", ["participation", "guidance"])
@pytest.mark.parametrize("corruption", [
    "content-hash", "retained-evidence", "codec", "future-version", "missing-version", "missing-binding",
])
def test_complete_native_memory_never_uses_legacy_binding_for_damaged_source(
    consumer: str, corruption: str,
) -> None:
    from loopx.control_plane.quota.turn_envelope import (
        assert_complete_turn_decision, quota_capability_automation_source,
    )

    source, recall = _complete_native_memory_source()
    before = json.dumps(source, ensure_ascii=False, sort_keys=True)
    damaged = deepcopy(source)
    if corruption == "content-hash":
        damaged["contract_binding"]["content_hash"] = "sha256:" + "0" * 64
    elif corruption == "retained-evidence":
        # This field is outside the historical action-signature coverage.
        damaged["retained_provider_evidence"]["revision"] += 1
    elif corruption == "codec":
        damaged["contract_binding"]["hash_codec"] = "unsupported-codec"
    elif corruption == "future-version":
        damaged["schema_version"] = "unsupported-native-version"
    elif corruption == "missing-version":
        del damaged["schema_version"]
    else:
        del damaged["contract_binding"]
    with pytest.raises((RuntimeError, ValueError)):
        assert_complete_turn_decision(damaged)
    if consumer == "participation":
        with pytest.raises((RuntimeError, ValueError)):
            quota_capability_automation_source(damaged)
        result = memory_context_result(damaged, recall)
        assert result["context_fields"] == {} and result["result_fields"] == {}
    else:
        assert project_turn_context(damaged) == {}
    assert json.dumps(source, ensure_ascii=False, sort_keys=True) == before


def test_source_free_status_observation_survives_damaged_complete_native_source() -> None:
    source, _ = _complete_native_memory_source()
    source["contract_binding"]["content_hash"] = "sha256:" + "0" * 64
    status = {"status": "unavailable"}
    dispatch_turn_context_hooks(source, (TurnContextHookRegistration(
        "observation.status", "observation", ("context_status",), lambda: {
            "context_fields": {}, "instructions": [], "result_fields": {},
            "readback": {"context_status": status},
        }),))
    assert source["context_status"] == status
    assert project_turn_context(source) == {}


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("entry", ["quota", "thin-heartbeat"])
def test_real_guard_complete_memory_rejects_changed_source_without_provider_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, entry: str,
) -> None:
    from loopx.control_plane.quota.turn_envelope import (
        assert_complete_turn_decision, compose_turn_decision, quota_capability_automation_source,
    )

    registry, route = quota_fixture(tmp_path, monkeypatch, provider)
    enable_live_memory(registry, recall=True, ingest=True)
    _, config = resolve_reward_memory_experiment(
        registry_path=registry, goal_id=GOAL_ID, agent_id=AGENT_ID)
    memory = RecallProvider(active_record(config, expires_at="2099-01-01T00:00:00+00:00"))
    monkeypatch.setattr(
        "loopx.capabilities.agent_turn_recall.run_configured_agent_turn_recall_fail_open",
        lambda **kwargs: run_configured_agent_turn_recall_fail_open(**kwargs, provider=memory))
    turn = "complete-memory-source-check"
    if entry == "thin-heartbeat":
        bootstrap = run_cli(route + ["heartbeat-prompt", "--thin", "--codex-app",
            "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
            "--available-capability", "filesystem_read"])
        command = next(line for line in bootstrap["task_body"].splitlines()
            if line.startswith("loopx ") and "quota should-run" in line)
        args = shlex.split(command.replace('${LOOPX_TURN:?}', turn))[1:]
    else:
        args = route + ["quota", "should-run", "--goal-id", GOAL_ID,
            "--agent-id", AGENT_ID, "--codex-app", "--turn-instance-id", turn,
            "--available-capability", "filesystem_read"]
    guard = run_cli(args + ["--context-delivery", "off", "--delta-delivery", "off"])
    # Main's raw quota and the migrated caller both reach the same complete
    # source owner. Never reinterpret an already composed Host binding.
    source = guard if "contract_binding" in guard else compose_turn_decision(guard)
    assert_complete_turn_decision(source)
    assert project_turn_context(source)["reward_memory_recall"]["context"]["guidance"]
    before = json.dumps(source, ensure_ascii=False, sort_keys=True)
    damaged = deepcopy(source)
    damaged["retained_provider_evidence"] = {"revision": 2}
    assert project_turn_context(damaged) == {}
    with pytest.raises((RuntimeError, ValueError)):
        quota_capability_automation_source(damaged)
    assert memory.calls == 1
    assert json.dumps(source, ensure_ascii=False, sort_keys=True) == before


def test_attach_complete_turn_context_preserves_tokenless_and_numeric_roundtrip() -> None:
    from loopx.control_plane.effect_runtime import source_number_tokens
    from loopx.control_plane.quota.turn_envelope import (
        assert_complete_turn_decision,
        attach_complete_turn_context,
        compose_turn_decision,
    )

    guard, _ = quota_context()
    assert not source_number_tokens(guard)
    base = compose_turn_decision(guard)
    assert not source_number_tokens(base)

    tokenless_addition = {"reward_memory_recall": {"status": "empty"}}
    assert not source_number_tokens(tokenless_addition)
    tokenless_attached = attach_complete_turn_context(base, tokenless_addition)
    assert tokenless_attached["reward_memory_recall"] == {"status": "empty"}
    assert_complete_turn_decision(tokenless_attached)

    big_int = 2**80
    numeric_attached = attach_complete_turn_context(
        tokenless_attached,
        {"post_attach_recall": {"val": 1.0, "big": big_int}},
    )
    post_attach = numeric_attached["post_attach_recall"]
    assert isinstance(post_attach["val"], float)
    assert post_attach["val"] == 1.0
    assert type(post_attach["big"]) is int
    assert post_attach["big"] == big_int
    assert_complete_turn_decision(numeric_attached)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_real_guard_complete_memory_accepts_auto_context_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    registry, route = quota_fixture(tmp_path, monkeypatch, provider)
    enable_live_memory(registry, recall=True, ingest=True)
    _, config = resolve_reward_memory_experiment(
        registry_path=registry, goal_id=GOAL_ID, agent_id=AGENT_ID)
    memory = RecallProvider(active_record(config, expires_at="2099-01-01T00:00:00+00:00"))
    monkeypatch.setattr(
        "loopx.capabilities.agent_turn_recall.run_configured_agent_turn_recall_fail_open",
        lambda **kwargs: run_configured_agent_turn_recall_fail_open(**kwargs, provider=memory))
    guard = run_cli(
        route + [
            "quota", "should-run", "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
            "--turn-instance-id", "auto-delivery-memory-check",
            "--context-delivery", "auto", "--available-capability", "filesystem_read",
        ],
    )
    assert guard["should_run"] is True
    assert guard["reward_memory_recall"]["status"] == "applied"
    assert memory.calls == 1
    assert project_turn_context(guard)["reward_memory_recall"]["context"]["guidance"]
