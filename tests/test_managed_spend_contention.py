"""A busy quota index must not replay the work or create an unbounded retry."""
import json

import pytest

from loopx.capabilities.native_chat import managed_goal_continuation as continuation
from loopx.capabilities.native_chat import managed_progress, steward_commands
from loopx.control_plane.goals.source_session_registry_state import guard_path
from loopx.control_plane.quota import slot_accounting
from loopx.file_lock import exclusive_file_lock, exclusive_mutation_file_lock
from test_managed_progress_recovery import _managed_progress
from test_native_steward_private import finish, steward as steward_fixture

steward = steward_fixture


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("contention", ["once", "persistent", "after_commit", "other_lock", "publication", "publication_busy", "publication_race"])
def test_automatic_task_rechecks_only_an_unspent_original(steward, tmp_path, monkeypatch, provider, contention):
    service, sid, actor, tid, _ = _managed_progress(steward, tmp_path, monkeypatch, provider, checkpoint=True)
    _, runtime, *_ = steward
    actor = service._request(sid, actor["agent_id"], "preview")["actor"]
    registry, root = steward_commands.native_goal_source(runtime, actor["goal_id"])
    index = root / "goals" / actor["goal_id"] / "runs" / "index.jsonl"
    record = slot_accounting.record_quota_slot_spend_from_preview
    attempts = []

    def contend(preview, status, **kwargs):
        attempts.append(preview["effect_ref"])
        if contention in {"publication", "publication_busy", "publication_race"}:
            if len(attempts) <= (2 if contention != "publication" else 1):
                with exclusive_mutation_file_lock(guard_path(registry, actor["goal_id"]), operation="peer"):
                    return record(preview, status, **kwargs)
            if contention == "publication_race" and len(attempts) <= 6:
                from test_native_steward_turn_host import cli

                with monkeypatch.context() as patch:
                    patch.setattr(slot_accounting, "record_quota_slot_spend_from_preview", record)
                    assert cli(runtime, "quota", "spend-slot", "--execute", "--source", "controller",
                               "--goal-id", actor["goal_id"], "--agent-id", actor["agent_id"])["appended"]
            return record(preview, status, **kwargs)
        if contention == "after_commit":
            record(preview, status, **kwargs)
        if len(attempts) == 1 or contention == "persistent":
            operation = "other" if contention == "other_lock" else "quota_spend_commit"
            with exclusive_file_lock(index, operation="peer"):
                with exclusive_file_lock(index, operation=operation, timeout_seconds=0):
                    pytest.fail("the peer still holds the run index")
        return record(preview, status, **kwargs)

    monkeypatch.setattr(slot_accounting, "record_quota_slot_spend_from_preview", contend)
    turn = finish(runtime, continuation.advance_idle_session(service, actor))
    result = turn["response"]["native_loopx"]
    rows = [json.loads(line) for line in index.read_text().splitlines()]
    work = [row for row in rows if row.get("todo_id") == tid and row.get("settlement_identity")
            and row["classification"] != "quota_slot_spent"]
    assert len(work) == 1
    identity = work[0]["settlement_identity"]
    ref = identity["effect_id"] + "#quota_spend"
    assert attempts == [ref] * (2 if contention in {"once", "persistent", "publication", "publication_busy", "publication_race"} else 1)
    charges = [row for row in rows if row.get("effect_ref") == ref]
    assert [row["settlement_identity"] for row in charges] == (
        [identity] if contention in {"once", "after_commit", "publication"} else [])
    journal = managed_progress.load_turn_journal(managed_progress.turn_journal_path(
        root, goal_id=actor["goal_id"], turn_key=result["resume_turn_key"],
    ))
    assert journal["host_attempt_count"] == 1 and journal["writeback"]["appended"]
    if contention in {"once", "publication"}:
        assert result["status"] == "committed" and result["result_kind"] == "validated_progress"
        assert result["quota_slot_spend_count"] == 1 and result["scheduler"]["completed"]
    else:
        assert result["error_code"] == "lock_acquire_timeout"

    if contention == "publication_race":
        for expected in (4, 6):
            assert managed_progress.settle_idle_progress(service, actor)
            assert len(attempts) == expected
            facts = managed_progress._settlement_facts(service, turn, result, root)
            assert facts["pending_spend"] and facts["spend_refusal"]["error_code"] == "index_digest_conflict"
            for change in (
                {"failure": {**facts["failure"], "error_code": None}},
                {"journal_receipt": {**facts["journal_receipt"], "lineage": {"todo_id": "other"}}},
                {"inspection": {**facts["inspection"], "last_recovery": None}},
                {"spend_refusal": {**facts["spend_refusal"], "error_code": "quota_exhausted"}},
                {"pending_spend": False}, {"writeback_confirmed": False}, {"later": []},
            ):
                assert not service.admit(turn["loopx_request"], progress_settlement={**facts, **change})["resume_progress"]
    if contention in {"publication_busy", "publication_race"}:
        assert managed_progress.settle_idle_progress(service, actor)
        assert not managed_progress.settle_idle_progress(service, actor)
        assert managed_progress.recovered_progress(service.store, turn, controller=runtime)
        rows = [json.loads(line) for line in index.read_text().splitlines()]
        assert [row["settlement_identity"] for row in rows if row.get("effect_ref") == ref] == [identity]
        assert attempts == [ref] * (7 if contention == "publication_race" else 3)
        assert [row for row in rows if row.get("settlement_identity") == identity
                and row["classification"] != "quota_slot_spent"] == work
