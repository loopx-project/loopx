"""A downstream claim must survive later watch-only observations."""

import pytest
from canonical_authority_fixture import isolate_sqlite_runtime
from monitor_poll_canonical_fixture import AGENT, GOAL, _cli, _fixture, _ok, _poll_events, _quota_receipt

from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted
from loopx.control_plane.testing.canary_harness import read_run_index, run_json_cli


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_peer_claim_fences_later_poll_before_commit(tmp_path, monkeypatch, provider):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    peer = "synthetic-delivery"
    registry, runtime, _, monitor, command = _fixture(tmp_path, provider=provider, peers=(peer,))
    first = [*command, "--next-target-key", "validate-latest", "--next-due-at", "2001-01-01T00:00:00Z"]
    agent, _ = _ok(registry, runtime, *first)["successor_receipts"]
    receipt = _quota_receipt(runtime).read_bytes()
    peer_args = ("--goal-id", GOAL, "--agent-id", peer, "--todo-id", agent["todo_id"])
    _ok(registry, runtime, "todo", "claim", *peer_args, "--claimed-by", peer)
    selection = run_json_cli("quota", "should-run", *peer_args,
                             "--runtime-profile", "generic_cli", "--turn-instance-id", "peer-turn",
                             registry_path=registry, runtime_root=runtime)
    assert selection["selected_todo"]["todo_id"] == agent["todo_id"]
    before = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=GOAL)
    assert next(t for t in before["todos"] if t["todo_id"] == agent["todo_id"])["claimed_by"] == peer

    turn = "second-monitor-turn"
    _ok(registry, runtime, "quota", "should-run", "--goal-id", GOAL, "--agent-id", AGENT,
        "--runtime-profile", "generic_cli", "--turn-instance-id", turn, "--todo-id", monitor)
    second = first.copy()
    second[second.index("--turn-instance-id") + 1] = turn
    second[second.index("--result-hash") + 1] = "synthetic-head-2"
    code, result = _cli(registry, runtime, *second)
    assert code == 1 and "claimed_by" in result["reason"], result
    assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=GOAL) == before
    assert len(_poll_events(runtime)) == 1
    assert _quota_receipt(runtime).read_bytes() == receipt

    # A new independent target may proceed after the original rejection proved no effect.
    second[second.index("--next-target-key") + 1] = "validate-next"
    successor, _ = _ok(registry, runtime, *second)["successor_receipts"]
    assert successor["todo_id"] != agent["todo_id"] and not successor.get("claimed_by")
    after = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=GOAL)
    assert next(t for t in after["todos"] if t["todo_id"] == agent["todo_id"])["claimed_by"] == peer
    assert next(t for t in after["todos"] if t["todo_id"] == monitor)["material_change_generation"] == 2
    assert len(_poll_events(runtime)) == 2
    assert all(row["classification"] != "quota_slot_spent" for row in read_run_index(runtime, GOAL))
