"""End-to-end CLI verification for zero-ceremony archival of side-effect-free Turns."""
from __future__ import annotations

from datetime import datetime, timedelta
import json

import pytest

from canonical_authority_fixture import (
    initialize_canonical_source_fixture,
    managed_module_sqlite_runtime,
)
from codex_checkpoint_fixture import read_cli_policy_payload
from loopx.control_plane.runtime import time as runtime_time
from loopx.entrypoint import main as cli_main
from loopx.rollout_event_log import append_rollout_event, build_rollout_event, rollout_event_log_path
from tests.control_plane.test_quota_settlement_cli import (
    _classification_count,
    _spend_run_count,
    _write_fixture as write_legacy_fixture,
)


OWNER = "owner-worker"
PEER = "peer-worker"
TURN = "turn-archival-1"


def _freeze_clock(monkeypatch, instant: datetime) -> None:
    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant.astimezone(tz) if tz else instant.astimezone().replace(tzinfo=None)

    monkeypatch.setattr(runtime_time, "datetime", FrozenDatetime)


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, "side-effect-free-arch-rt-"):
        yield


def _setup_cli_fixture(
    tmp_path,
    monkeypatch,
    capsys,
    provider: str,
    *,
    compute_slots: int | None = None,
    replan_after_effective_turns: int | None = None,
):
    project, runtime, registry = write_legacy_fixture(tmp_path)
    config = json.loads(registry.read_text(encoding="utf-8"))
    goal = config["goals"][0]
    goal["coordination"]["registered_agents"] = [OWNER, PEER]
    if compute_slots is not None:
        goal.setdefault("quota", {})["compute"] = float(compute_slots)
        goal["quota"]["allowed_slots"] = compute_slots
    if replan_after_effective_turns is not None:
        goal.setdefault("execution_profile", {})["replan_after_effective_turns"] = (
            replan_after_effective_turns
        )
    registry.write_text(json.dumps(config), encoding="utf-8")
    goal_id = goal["id"]
    state = project / goal["state_file"]
    state.write_text(state.read_text(encoding="utf-8").split("## Agent Todo")[0] + "## Agent Todo\n\n", encoding="utf-8")
    initialize_canonical_source_fixture(
        runtime,
        goal_id,
        state_path=state,
        provider=provider,
        handoff_mode="hard_lease",
    )

    def cli(*argv: str):
        with monkeypatch.context() as ctx:
            ctx.chdir(project)
            code = cli_main([
                "--registry", str(registry),
                "--runtime-root", str(runtime),
                "--format", "json",
                *argv,
            ])
        return code, read_cli_policy_payload(capsys.readouterr().out, returncode=code)

    code, added = cli(
        "todo", "add",
        "--goal-id", goal_id,
        "--role", "agent",
        "--text", "Advance Slice 1B.1 work without leaving debt.",
        "--claimed-by", OWNER,
        "--operation-id", "archival-fixture-todo",
        "--execute",
    )
    assert code == 0, added
    todo_id = added["todo_id"]
    code, claimed = cli(
        "todo", "claim",
        "--goal-id", goal_id,
        "--todo-id", todo_id,
        "--agent-id", OWNER,
        "--claimed-by", OWNER,
    )
    assert code == 0, claimed

    code, admitted = cli(
        "quota", "should-run",
        "--context-delivery", "off",
        "--codex-app",
        "--goal-id", goal_id,
        "--agent-id", OWNER,
        "--turn-instance-id", TURN,
        "--available-capability", "network",
    )
    assert code == 0, admitted
    assert admitted["normal_delivery_allowed"] is True, admitted
    assert admitted["heartbeat_receipt"]["closeout_required"] is True
    recorded_at = datetime.fromisoformat(
        admitted["heartbeat_receipt"]["recorded_at"].replace("Z", "+00:00"),
    )

    return {
        "cli": cli,
        "guard": ("quota", "should-run", "--context-delivery", "off", "--codex-app",
                  "--goal-id", goal_id, "--agent-id", OWNER, "--turn-instance-id"),
        "archive": ("refresh-state", "--archive-unsettled-turn", "--goal-id", goal_id,
                    "--agent-id", OWNER, "--todo-id", todo_id, "--turn-instance-id"),
        "recorded_at": recorded_at,
        "project": project,
        "runtime": runtime,
        "registry": registry,
        "goal_id": goal_id,
        "todo_id": todo_id,
        "lease_proof": admitted["execution_preparation"]["lease_proof"],
    }


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_stale_side_effect_free_turn_auto_archives_in_single_should_run(
    tmp_path, monkeypatch, capsys, provider,
):
    fx = _setup_cli_fixture(tmp_path, monkeypatch, capsys, provider)
    cli = fx["cli"]

    _freeze_clock(monkeypatch, fx["recorded_at"] + timedelta(hours=4, seconds=10))
    code, should_run = cli(*fx["guard"], "turn-after-stale", "--available-capability", "network")
    assert code == 0, should_run
    assert should_run.get("unsettled_host_turn_recovery") is None
    assert should_run["decision"] != "unsettled_host_turn_recovery"
    assert should_run["auto_archived_unsettled_turns"] == [{
        "turn_instance_id": TURN,
        "binding_kind": "todo",
        "binding_id": fx["todo_id"],
        "classification": "side_effect_free_turn_archived",
        "replay_phase": "settled",
    }]
    assert _spend_run_count(fx["runtime"], goal_id=fx["goal_id"]) == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("count", [8, 9])
def test_auto_archive_limit_projects_only_remaining_turns(
    tmp_path, monkeypatch, capsys, provider, count,
):
    fx = _setup_cli_fixture(tmp_path, monkeypatch, capsys, provider)
    goal_id, todo_id = fx["goal_id"], fx["todo_id"]
    log = rollout_event_log_path(fx["runtime"], goal_id)
    # Model a backlog of admitted Turns in append order, oldest first.
    recorded = fx["recorded_at"].replace(microsecond=500000) + timedelta(seconds=1)
    turns = [TURN]
    for idx in range(2, count + 1):
        turn = f"turn-archival-{idx}"
        turns.append(turn)
        append_rollout_event(log, build_rollout_event(
            goal_id=goal_id, event_kind="quota_should_run", agent_id=OWNER,
            todo_id=todo_id, run_id=turn, status="normal_run", recorded_at=recorded.isoformat(),
            details={
                "todo_id": todo_id, "closeout_required": True,
                "settlement_effect_id": f"{goal_id}:{OWNER}:{todo_id}:{turn}",
            },
        ))
    guard = fx["guard"]
    expires = recorded + timedelta(hours=4)
    _freeze_clock(monkeypatch, expires - timedelta(microseconds=1))
    code, fresh = fx["cli"](*guard, "turn-before-expiry")
    assert code == 0 and fresh["decision"] == "unsettled_host_turn_recovery", fresh
    assert fresh["unsettled_host_turn_recovery"]["prior_turn_instance_id"] == turns[-1]
    assert "auto_archived_unsettled_turns" not in fresh
    _freeze_clock(monkeypatch, expires)
    code, result = fx["cli"](*guard, "turn-after-batch")
    assert code == 0, result
    archived = result["auto_archived_unsettled_turns"]
    assert [row["turn_instance_id"] for row in archived] == list(reversed(turns[-8:]))
    assert _classification_count(fx["runtime"], "side_effect_free_turn_archived") == 8
    if count == 9:
        assert result["decision"] == "unsettled_host_turn_recovery"
        assert result["normal_delivery_allowed"] is False
        assert result["unsettled_host_turn_recovery"]["prior_turn_instance_id"] == TURN
        code, result = fx["cli"](*guard, "turn-after-remainder")
        assert code == 0, result
        assert [row["turn_instance_id"] for row in result["auto_archived_unsettled_turns"]] == [TURN]
        assert _classification_count(fx["runtime"], "side_effect_free_turn_archived") == 9
    assert result.get("unsettled_host_turn_recovery") is None
    assert result["effective_action"] == "normal_run"
    # The original lease expired before archival. Archival cannot renew it.
    assert result["execution_preparation"]["state"] == "claim_required"
    assert result["normal_delivery_allowed"] is False
    assert _spend_run_count(fx["runtime"], goal_id=goal_id) == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_fresh_side_effect_free_turn_explicit_single_step_archive_and_replay(
    tmp_path, monkeypatch, capsys, provider,
):
    fx = _setup_cli_fixture(tmp_path, monkeypatch, capsys, provider)
    cli = fx["cli"]

    # Within 3h (< 10,800s): not auto-archived yet; blocked on unsettled_host_turn_recovery.
    _freeze_clock(monkeypatch, fx["recorded_at"] + timedelta(minutes=10))
    code, blocked = cli(*fx["guard"], "turn-blocked-fresh")
    assert code == 0, blocked
    assert blocked["decision"] == "unsettled_host_turn_recovery"
    assert blocked["unsettled_host_turn_recovery"]["prior_turn_instance_id"] == TURN
    assert "auto_archived_unsettled_turns" not in blocked

    archive_args = (*fx["archive"], TURN)
    # Neither preview nor commit may silently discard writeback options.
    for extra in (
        ("--execution-loss-closeout",), ("--settle-turn",), ("--settlement-receipt",),
        ("--agent-vision-json", "@unread-vision.json", "--dry-run"),
        ("--progress-result-class", "advanced"),
        ("--goal-outcome-update-json", "@unread-update.json"),
        ("--task-lease-expected-version", "0"),
        ("--resume-external-sinks", "private-resume-key"),
    ):
        code, rejected = cli(*archive_args, *extra)
        assert code != 0 and rejected["ok"] is False and rejected["appended"] is False
        assert "private-resume-key" not in json.dumps(rejected)
    assert _classification_count(fx["runtime"], "side_effect_free_turn_archived") == 0
    code, preview = cli(*archive_args, "--dry-run")
    assert code == 0, preview
    assert preview["ok"] is True
    assert preview["appended"] is False
    assert preview["would_close_without_spend"] is True
    assert preview["side_effect_free_turn_archival"]["trigger"] == "explicit_archive"

    # Dry-run leaves history untouched.
    code, still_blocked = cli(*fx["guard"], "turn-still-blocked")
    assert code == 0 and still_blocked["decision"] == "unsettled_host_turn_recovery"

    # Execute single-step archival and verify idempotent replay.
    code, archived = cli(*archive_args)
    assert code == 0, archived
    assert archived["ok"] is True
    assert archived["appended"] is True
    assert archived["idempotent_replay"] is False
    assert archived["replay_phase"] == "settled"
    assert archived["settlement_progress"]["state"] == "settled"
    assert archived["side_effect_free_turn_archival"]["trigger"] == "explicit_archive"
    assert _spend_run_count(fx["runtime"], goal_id=fx["goal_id"]) == 0

    code, replayed = cli(*archive_args)
    assert code == 0, replayed
    assert replayed["ok"] is True
    assert replayed["appended"] is False
    assert replayed["idempotent_replay"] is True
    code, mixed_replay = cli(*archive_args, "--vision-todo-delta", "retain:todo_other")
    assert code != 0 and mixed_replay["appended"] is False
    assert _classification_count(fx["runtime"], "side_effect_free_turn_archived") == 1
    assert _spend_run_count(fx["runtime"], goal_id=fx["goal_id"]) == 0

    # Subsequent quota should-run clears immediately and admits the next Turn.
    code, unblocked = cli(*fx["guard"], "turn-after-explicit-archive", "--available-capability", "network")
    assert code == 0, unblocked
    assert unblocked.get("unsettled_host_turn_recovery") is None
    assert unblocked["normal_delivery_allowed"] is True


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_missing_dispatch_journal_keeps_original_turn_unsettled(tmp_path, monkeypatch, capsys, provider):
    fx = _setup_cli_fixture(tmp_path, monkeypatch, capsys, provider)
    goal_id, todo_id = fx["goal_id"], fx["todo_id"]
    append_rollout_event(rollout_event_log_path(fx["runtime"], goal_id), build_rollout_event(
        goal_id=goal_id, event_kind="quota_should_run", agent_id=OWNER,
        todo_id=todo_id, run_id=TURN, status="normal_run",
        details={"todo_id": todo_id, "closeout_required": True,
                 "settlement_effect_id": f"{goal_id}:{OWNER}:{todo_id}:{TURN}",
                 "host_dispatch_turn_key": "sha256:" + "a" * 64},
    ))
    _freeze_clock(monkeypatch, fx["recorded_at"] + timedelta(hours=5))
    code, blocked = fx["cli"](*fx["guard"], "turn-after-dispatch")
    assert code == 0, blocked
    assert blocked["decision"] == "unsettled_host_turn_recovery"
    assert blocked["unsettled_host_turn_recovery"]["prior_turn_instance_id"] == TURN
    assert blocked["normal_delivery_allowed"] is False
    assert "auto_archived_unsettled_turns" not in blocked
    for flags in [("--dry-run",), ()]:
        code, denied = fx["cli"](*fx["archive"], TURN, *flags)
        assert code != 0 and denied["appended"] is False
        assert denied["error_code"] == "side_effect_free_turn_archival_unavailable"
    assert _classification_count(fx["runtime"], "side_effect_free_turn_archived") == 0
    assert _spend_run_count(fx["runtime"], goal_id=goal_id) == 0


def test_archival_cli_rejects_conflicting_flags_and_turns_with_side_effects(
    tmp_path, monkeypatch, capsys,
):
    fx = _setup_cli_fixture(tmp_path, monkeypatch, capsys, "file")
    cli = fx["cli"]

    # Commit a real durable writeback (no quota spend receipt yet).
    lease_proof = fx["lease_proof"]
    code, written = cli(
        "refresh-state",
        "--goal-id", fx["goal_id"],
        "--agent-id", OWNER,
        "--todo-id", fx["todo_id"],
        "--turn-instance-id", TURN,
        "--classification", "validated_progress",
        "--delivery-outcome", "outcome_progress",
        "--vision-summary", "Recorded real execution writeback on Turn 1.",
        "--next-action", "Debit quota for the completed Turn 1 writeback.",
        "--task-lease-idempotency-key", lease_proof["idempotency_key"],
        "--task-lease-expected-version", str(lease_proof["expected_version"]),
    )
    assert code == 0, written

    # Even after > 4h, a Turn with committed writeback never auto-archives...
    _freeze_clock(monkeypatch, fx["recorded_at"] + timedelta(hours=5))
    code, blocked = cli(*fx["guard"], "turn-after-writeback")
    assert code == 0, blocked
    assert "auto_archived_unsettled_turns" not in blocked
    assert blocked["decision"] == "unsettled_host_turn_recovery"
    assert blocked["unsettled_host_turn_recovery"]["prior_turn_instance_id"] == TURN
    assert blocked["unsettled_host_turn_recovery"]["missing_receipts"] == ["quota_spend_receipt"]

    # ...and explicit archival fails closed with turn_has_side_effects.
    code, denied = cli(*fx["archive"], TURN)
    assert code != 0
    assert denied["ok"] is False
    assert denied.get("error_code") == "turn_has_side_effects"
    assert _spend_run_count(fx["runtime"], goal_id=fx["goal_id"]) == 0


def test_six_archivals_do_not_trigger_periodic_replan_vs_real_work_control(
    tmp_path, monkeypatch, capsys,
):
    # Six consecutive empty archival closeouts keep normal quota admission (0 debits, no periodic replan).
    fx_arch = _setup_cli_fixture(
        tmp_path / "archival",
        monkeypatch,
        capsys,
        "sqlite",
        compute_slots=12,
        replan_after_effective_turns=6,
    )
    cli_arch = fx_arch["cli"]
    for idx in range(1, 7):
        turn_id = TURN if idx == 1 else f"turn-archival-{idx}"
        if idx > 1:
            code, adm = cli_arch(*fx_arch["guard"], turn_id, "--available-capability", "network")
            assert code == 0 and adm["normal_delivery_allowed"] is True, adm
        code, arch = cli_arch(*fx_arch["archive"], turn_id)
        assert code == 0 and arch["replay_phase"] == "settled", arch
    assert _spend_run_count(fx_arch["runtime"], goal_id=fx_arch["goal_id"]) == 0

    code, seventh_adm = cli_arch(*fx_arch["guard"], "turn-archival-7", "--available-capability", "network")
    assert code == 0, seventh_adm
    assert seventh_adm["decision"] == "run", seventh_adm
    assert seventh_adm["effective_action"] == "normal_run", seventh_adm
    assert seventh_adm["normal_delivery_allowed"] is True, seventh_adm
    assert seventh_adm.get("autonomous_replan_obligation") is None, seventh_adm

    # Control: six genuine settled work Turns still trigger periodic_review_due.
    fx_work = _setup_cli_fixture(
        tmp_path / "real-work",
        monkeypatch,
        capsys,
        "sqlite",
        compute_slots=12,
        replan_after_effective_turns=6,
    )
    cli_work = fx_work["cli"]
    lease_proof = fx_work["lease_proof"]
    for idx in range(1, 7):
        turn_id = TURN if idx == 1 else f"turn-work-{idx}"
        if idx > 1:
            code, adm = cli_work(*fx_work["guard"], turn_id, "--available-capability", "network")
            assert code == 0 and adm["normal_delivery_allowed"] is True, adm
        code, settled = cli_work(
            "refresh-state",
            "--goal-id", fx_work["goal_id"],
            "--agent-id", OWNER,
            "--todo-id", fx_work["todo_id"],
            "--turn-instance-id", turn_id,
            "--classification", "validated_progress",
            "--delivery-batch-scale", "single_surface",
            "--delivery-outcome", "outcome_progress",
            "--delivery-boundary", "in_flight_continuation",
            "--progress-result-class", "advanced",
            "--progress-evidence-id", f"evidence:work-{idx}",
            "--task-lease-idempotency-key", lease_proof["idempotency_key"],
            "--task-lease-expected-version", str(lease_proof["expected_version"]),
            "--settle-turn",
            "--settlement-receipt",
        )
        assert code == 0 and settled["settlement_progress"]["state"] == "settled", settled
    assert _spend_run_count(fx_work["runtime"], goal_id=fx_work["goal_id"]) == 6

    code, replan = cli_work(*fx_work["guard"], "turn-work-7", "--available-capability", "network")
    assert code == 0, replan
    assert replan["effective_action"] == "autonomous_replan_required", replan
    assert replan["normal_delivery_allowed"] is False, replan
    assert "periodic_review_due" in json.dumps(replan.get("autonomous_replan_obligation")), replan
