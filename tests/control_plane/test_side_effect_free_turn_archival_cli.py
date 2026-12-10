"""End-to-end CLI verification for zero-ceremony archival of side-effect-free Turns."""
from __future__ import annotations

from datetime import datetime, timedelta
import json

import pytest

from canonical_authority_fixture import initialize_canonical_source_fixture, isolate_sqlite_runtime
from codex_checkpoint_fixture import read_cli_policy_payload
from loopx.control_plane.runtime import time as runtime_time
from loopx.entrypoint import main as cli_main
from tests.control_plane.test_quota_settlement_cli import (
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


def _setup_cli_fixture(tmp_path, monkeypatch, capsys, provider: str):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = write_legacy_fixture(tmp_path)
    config = json.loads(registry.read_text(encoding="utf-8"))
    goal = config["goals"][0]
    goal["coordination"]["registered_agents"] = [OWNER, PEER]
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

    # Advance clock past the 4h (TTL + 1h = 14,400s) auto-archival threshold.
    _freeze_clock(monkeypatch, fx["recorded_at"] + timedelta(hours=4, seconds=10))
    code, should_run = cli(
        "quota", "should-run",
        "--context-delivery", "off",
        "--codex-app",
        "--goal-id", fx["goal_id"],
        "--agent-id", OWNER,
        "--turn-instance-id", "turn-after-stale",
        "--available-capability", "network",
    )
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
def test_fresh_side_effect_free_turn_explicit_single_step_archive_and_replay(
    tmp_path, monkeypatch, capsys, provider,
):
    fx = _setup_cli_fixture(tmp_path, monkeypatch, capsys, provider)
    cli = fx["cli"]

    # Within 3h (< 10,800s): not auto-archived yet; blocked on unsettled_host_turn_recovery.
    _freeze_clock(monkeypatch, fx["recorded_at"] + timedelta(minutes=10))
    code, blocked = cli(
        "quota", "should-run",
        "--context-delivery", "off",
        "--codex-app",
        "--goal-id", fx["goal_id"],
        "--agent-id", OWNER,
        "--turn-instance-id", "turn-blocked-fresh",
    )
    assert code == 0, blocked
    assert blocked["decision"] == "unsettled_host_turn_recovery"
    assert blocked["unsettled_host_turn_recovery"]["prior_turn_instance_id"] == TURN
    assert "auto_archived_unsettled_turns" not in blocked

    archive_args = (
        "refresh-state",
        "--archive-unsettled-turn",
        "--goal-id", fx["goal_id"],
        "--agent-id", OWNER,
        "--todo-id", fx["todo_id"],
        "--turn-instance-id", TURN,
    )
    code, preview = cli(*archive_args, "--dry-run")
    assert code == 0, preview
    assert preview["ok"] is True
    assert preview["appended"] is False
    assert preview["would_close_without_spend"] is True
    assert preview["side_effect_free_turn_archival"]["trigger"] == "explicit_archive"

    # Dry-run leaves history untouched.
    code, still_blocked = cli(
        "quota", "should-run",
        "--context-delivery", "off",
        "--codex-app",
        "--goal-id", fx["goal_id"],
        "--agent-id", OWNER,
        "--turn-instance-id", "turn-still-blocked",
    )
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
    assert _spend_run_count(fx["runtime"], goal_id=fx["goal_id"]) == 0

    # Subsequent quota should-run clears immediately and admits the next Turn.
    code, unblocked = cli(
        "quota", "should-run",
        "--context-delivery", "off",
        "--codex-app",
        "--goal-id", fx["goal_id"],
        "--agent-id", OWNER,
        "--turn-instance-id", "turn-after-explicit-archive",
        "--available-capability", "network",
    )
    assert code == 0, unblocked
    assert unblocked.get("unsettled_host_turn_recovery") is None
    assert unblocked["normal_delivery_allowed"] is True


def test_archival_cli_rejects_conflicting_flags_and_turns_with_side_effects(
    tmp_path, monkeypatch, capsys,
):
    fx = _setup_cli_fixture(tmp_path, monkeypatch, capsys, "file")
    cli = fx["cli"]

    for extra_flag in ("--execution-loss-closeout", "--settle-turn"):
        code, rejected = cli(
            "refresh-state",
            "--archive-unsettled-turn",
            extra_flag,
            "--goal-id", fx["goal_id"],
            "--agent-id", OWNER,
            "--todo-id", fx["todo_id"],
            "--turn-instance-id", TURN,
        )
        assert code != 0
        assert rejected["ok"] is False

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
    code, blocked = cli(
        "quota", "should-run",
        "--context-delivery", "off",
        "--codex-app",
        "--goal-id", fx["goal_id"],
        "--agent-id", OWNER,
        "--turn-instance-id", "turn-after-writeback",
    )
    assert code == 0, blocked
    assert "auto_archived_unsettled_turns" not in blocked
    assert blocked["decision"] == "unsettled_host_turn_recovery"
    assert blocked["unsettled_host_turn_recovery"]["prior_turn_instance_id"] == TURN
    assert blocked["unsettled_host_turn_recovery"]["missing_receipts"] == ["quota_spend_receipt"]

    # ...and explicit archival fails closed with turn_has_side_effects.
    code, denied = cli(
        "refresh-state",
        "--archive-unsettled-turn",
        "--goal-id", fx["goal_id"],
        "--agent-id", OWNER,
        "--todo-id", fx["todo_id"],
        "--turn-instance-id", TURN,
    )
    assert code != 0
    assert denied["ok"] is False
    assert denied.get("error_code") == "turn_has_side_effects"
    assert _spend_run_count(fx["runtime"], goal_id=fx["goal_id"]) == 0
