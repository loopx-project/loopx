"""Independent Monitor observations keep separate successors through lost receipts."""

import json

import pytest
from canonical_authority_fixture import isolate_sqlite_runtime
from monitor_poll_canonical_fixture import AGENT, GOAL, _cli, _fixture, _ok, _poll_events

from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("second_scope,second_hash,explicit_target", [
    (None, "synthetic-head-2", False),
    ("region-b", "synthetic-head-1", False),
    ("region-a", "synthetic-head-2", False),
    ("region-b", "synthetic-head-1", True),
], ids=["new-result-unscoped", "same-result-other-scope", "new-result-same-scope", "explicit-targets"])
def test_poll_replay_keeps_each_successor(tmp_path, monkeypatch, provider, second_scope, second_hash, explicit_target):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    registry, runtime, _display, monitor, command = _fixture(tmp_path / "case", provider=provider)

    def successors():
        state = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=GOAL)
        return {todo["todo_id"]: todo["target_key"] for todo in state["todos"] if todo["todo_id"] != monitor}

    first = list(command)
    for flag in ("--next-user-todo", "--next-user-task-class"):
        position = first.index(flag)
        del first[position:position + 2]
    first.extend(("--next-due-at", "2001-01-01T00:00:00Z"))
    if second_scope:
        first.extend(("--material-change-scope", "region-a"))
    if explicit_target:
        first.extend(("--next-target-key", "review-region-a"))

    status, _ = _cli(registry, runtime, *first, fault="quota_commit")
    assert status == 73
    after_commit = successors()
    assert len(after_commit) == 1 and not _poll_events(runtime)
    original = _ok(registry, runtime, *first)["successor_receipts"]
    for _ in range(2):
        assert _ok(registry, runtime, *first)["successor_receipts"] == original
    assert successors() == after_commit and len(_poll_events(runtime)) == 1

    turn = "synthetic-scoped-followup-turn"
    _ok(registry, runtime, "quota", "should-run", "--goal-id", GOAL, "--agent-id", AGENT,
        "--runtime-profile", "generic_cli", "--turn-instance-id", turn, "--todo-id", original[0]["todo_id"])
    second = first.copy()
    second[second.index("--turn-instance-id") + 1] = turn
    second[second.index("--result-hash") + 1] = second_hash
    if second_scope:
        second[second.index("--material-change-scope") + 1] = second_scope
    if explicit_target:
        second[second.index("--next-target-key") + 1] = "review-region-b"

    status, result = _cli(registry, runtime, *second)
    after_second = successors()
    late = _ok(registry, runtime, *first)["successor_receipts"]
    history = {"provider": provider, "first": original, "original_visible_after_commit": after_commit,
               "second_scope": second_scope, "second_hash": second_hash, "explicit_target": explicit_target,
               "second_exit": status, "second_response": (result or {}).get("successor_receipts"),
               "second_reason": (result or {}).get("reason"), "visible_after_second": after_second,
               "after_late_replay": successors(), "late": late, "poll_count": len(_poll_events(runtime))}
    (tmp_path / "observations.json").write_text(json.dumps(history, indent=2))

    assert status == 0, history["second_reason"]
    independent, = result["successor_receipts"]
    assert independent["todo_id"] != original[0]["todo_id"]
    assert independent["target_key"] != original[0]["target_key"]
    assert after_second == {**after_commit, independent["todo_id"]: independent["target_key"]}
    assert late == original and successors() == after_second and history["poll_count"] == 2
