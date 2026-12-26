"""Adversarial fail-closed I/O tests for loopx.capabilities.explore."""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path
import stat

import pytest

from loopx.capabilities.explore import (
    candidate_content,
    checkpoint_ratchet,
    explore_regular_file_io as io_helper,
    harness_checkpoint,
    harness_queue,
    recent_findings,
    research_frontier,
    result_log,
    turn_research_hooks,
)

_IS_POSIX = os.name == "posix"


def _make_fifo(path: Path) -> Path:
    os.mkfifo(path)
    return path


def test_regular_file_io_primitives_fail_closed(tmp_path: Path) -> None:
    target = tmp_path / "state.json"
    io_helper.atomic_write_regular_bytes(target, b'{"ok":true}\n', mode=0o600)
    assert io_helper.read_regular_json(target) == {"ok": True}
    if _IS_POSIX:
        assert stat.S_IMODE(os.lstat(target).st_mode) == 0o600

    with pytest.raises(OSError) as oversize:
        io_helper.read_regular_bytes(target, max_bytes=4)
    assert oversize.value.errno == errno.EFBIG

    if _IS_POSIX:
        # Symlink & dangling symlink rejected on read, write, append
        sym = tmp_path / "sym.json"
        sym.symlink_to(target)
        with pytest.raises(OSError) as exc:
            io_helper.read_regular_bytes(sym)
        assert exc.value.errno == errno.ELOOP
        with pytest.raises(OSError) as exc:
            io_helper.atomic_write_regular_bytes(sym, b"overwrite")
        assert exc.value.errno == errno.ELOOP
        assert target.read_bytes() == b'{"ok":true}\n'
        with pytest.raises(OSError) as exc:
            io_helper.append_regular_text(sym, "line\n")
        assert exc.value.errno == errno.ELOOP

        dangling = tmp_path / "dangling.json"
        dangling.symlink_to(tmp_path / "missing-target.json")
        with pytest.raises(OSError) as exc:
            io_helper.read_regular_bytes(dangling)
        assert exc.value.errno == errno.ELOOP
        with pytest.raises(OSError) as exc:
            io_helper.append_regular_text(dangling, "line\n")
        assert exc.value.errno == errno.ELOOP
        assert not (tmp_path / "missing-target.json").exists()

        # Hard link rejected by default, allowed when opted out
        hard = tmp_path / "hard.json"
        os.link(target, hard)
        with pytest.raises(OSError) as exc:
            io_helper.read_regular_bytes(hard)
        assert exc.value.errno == errno.EMLINK
        assert io_helper.read_regular_bytes(hard, reject_hardlinks=False) == b'{"ok":true}\n'
        with pytest.raises(OSError) as exc:
            io_helper.append_regular_text(hard, "line\n")
        assert exc.value.errno == errno.EMLINK

        # FIFO rejected non-blockingly
        fifo = _make_fifo(tmp_path / "pipe.json")
        with pytest.raises(OSError) as exc:
            io_helper.read_regular_bytes(fifo)
        assert exc.value.errno == errno.EINVAL
        with pytest.raises(OSError) as exc:
            io_helper.append_regular_text(fifo, "line\n")
        assert exc.value.errno == errno.EINVAL

        # Directory rejected
        subdir = tmp_path / "dir.json"
        subdir.mkdir()
        with pytest.raises(OSError) as exc:
            io_helper.read_regular_bytes(subdir)
        assert exc.value.errno == errno.EINVAL
        with pytest.raises(OSError) as exc:
            io_helper.atomic_write_regular_bytes(subdir, b"data")
        assert exc.value.errno == errno.EINVAL

    # Append creates regular 0o600 file and appends cleanly
    log_file = tmp_path / "events.jsonl"
    io_helper.append_regular_text(log_file, '{"seq":1}\n')
    io_helper.append_regular_text(log_file, '{"seq":2}\n')
    assert io_helper.read_regular_text(log_file) == '{"seq":1}\n{"seq":2}\n'
    if _IS_POSIX:
        assert stat.S_IMODE(os.lstat(log_file).st_mode) == 0o600


def test_harness_checkpoint_fail_closed_and_tmp_trap(tmp_path: Path) -> None:
    signature = {"arm_key": "baseline", "use_router": False}
    payload = harness_checkpoint.build_arm_checkpoint(
        arm_key="baseline",
        runtime_signature=signature,
        next_epoch=1,
        elapsed_minutes=0.0,
        epochs=[],
        checkpoints=[],
        novelty_seen=[],
        router_state=None,
        load_profile=None,
        catalog_consumed=[],
        coverage_first_seen={},
        raw_value_total=0.0,
        novel_value_total=0.0,
        variant_records_total=0,
    )
    cp_path = tmp_path / "arm.checkpoint.json"
    if _IS_POSIX:
        # Predictable .tmp symlink trap must not be followed
        victim = tmp_path / "victim.txt"
        victim.write_text("intact", encoding="utf-8")
        trap = tmp_path / f".{cp_path.name}.tmp"
        trap.symlink_to(victim)

    harness_checkpoint.write_arm_checkpoint(cp_path, payload)
    loaded = harness_checkpoint.load_arm_checkpoint(cp_path, expected_signature=signature)
    assert loaded["next_epoch"] == 1
    if _IS_POSIX:
        assert (tmp_path / "victim.txt").read_text(encoding="utf-8") == "intact"
        assert stat.S_IMODE(os.lstat(cp_path).st_mode) == 0o600

        # Missing file reports "does not exist"
        with pytest.raises(ValueError, match="does not exist"):
            harness_checkpoint.load_arm_checkpoint(
                tmp_path / "absent.json", expected_signature=signature
            )

        # Symlink, dangling symlink, FIFO report unreadable (never "does not exist")
        sym = tmp_path / "cp_sym.json"
        sym.symlink_to(cp_path)
        with pytest.raises(ValueError, match="unreadable or invalid JSON"):
            harness_checkpoint.load_arm_checkpoint(sym, expected_signature=signature)
        with pytest.raises(OSError):
            harness_checkpoint.write_arm_checkpoint(sym, payload)

        dangling = tmp_path / "cp_dangling.json"
        dangling.symlink_to(tmp_path / "no_such_cp.json")
        with pytest.raises(ValueError, match="unreadable or invalid JSON"):
            harness_checkpoint.load_arm_checkpoint(dangling, expected_signature=signature)

        fifo = _make_fifo(tmp_path / "cp_fifo.json")
        with pytest.raises(ValueError, match="unreadable or invalid JSON"):
            harness_checkpoint.load_arm_checkpoint(fifo, expected_signature=signature)


def test_harness_queue_json_fail_closed(tmp_path: Path) -> None:
    data_path = tmp_path / "queue.json"
    assert harness_queue._read_json(data_path) is None
    harness_queue._write_json(data_path, {"items": [1, 2]})
    assert harness_queue._read_json(data_path) == {"items": [1, 2]}
    if _IS_POSIX:
        assert stat.S_IMODE(os.lstat(data_path).st_mode) == 0o600

        sym = tmp_path / "queue_sym.json"
        sym.symlink_to(data_path)
        with pytest.raises(OSError):
            harness_queue._read_json(sym)
        with pytest.raises(OSError):
            harness_queue._write_json(sym, {"items": [99]})
        assert harness_queue._read_json(data_path) == {"items": [1, 2]}

        dangling = tmp_path / "queue_dangling.json"
        dangling.symlink_to(tmp_path / "ghost.json")
        with pytest.raises(OSError):
            harness_queue._read_json(dangling)

        fifo = _make_fifo(tmp_path / "queue_fifo.json")
        with pytest.raises(OSError):
            harness_queue._read_json(fifo)


def test_turn_research_hooks_state_and_profiles_fail_closed(tmp_path: Path) -> None:
    runtime_root = tmp_path / "runtime"
    goal_id = "goal-explore-sec"
    agent_id = "agent-1"
    node_id = "node:checkpoint_ratchet"
    scope_key = turn_research_hooks._scope_key(goal_id, agent_id, node_id)
    rm_dir, file_path, sqlite_path = turn_research_hooks._state_paths(
        runtime_root, goal_id, scope_key
    )
    rm_dir.mkdir(parents=True, exist_ok=True)

    # Atomic write ignores predictable .tmp.<pid> symlink trap and sets 0o600
    if _IS_POSIX:
        victim = tmp_path / "victim_rm.txt"
        victim.write_text("safe", encoding="utf-8")
        pid_trap = file_path.with_name(f".{file_path.name}.tmp.{os.getpid()}")
        pid_trap.symlink_to(victim)

    state = turn_research_hooks._empty_state(scope_key, goal_id, agent_id, node_id)
    turn_research_hooks._save_research_mode_state(
        runtime_root, goal_id=goal_id, scope_key=scope_key, state=state
    )
    read_back = turn_research_hooks.read_research_mode_state(
        runtime_root, goal_id=goal_id, agent_id=agent_id, node_id=node_id
    )
    assert read_back.get("state_conflict") is not True
    assert read_back["goal_id"] == goal_id
    if _IS_POSIX:
        assert (tmp_path / "victim_rm.txt").read_text(encoding="utf-8") == "safe"
        assert stat.S_IMODE(os.lstat(file_path).st_mode) == 0o600

        # Replace JSON state with dangling symlink -> must surface state_conflict=True
        file_path.unlink()
        file_path.symlink_to(tmp_path / "missing_rm.json")
        conflict_state = turn_research_hooks.read_research_mode_state(
            runtime_root, goal_id=goal_id, agent_id=agent_id, node_id=node_id
        )
        assert conflict_state.get("state_conflict") is True

        # Replace SQLite state with symlink -> must surface state_conflict=True and block writes
        file_path.unlink()
        real_db = tmp_path / "other.sqlite"
        sqlite_path.rename(real_db)
        sqlite_path.symlink_to(real_db)
        conflict_db = turn_research_hooks.read_research_mode_state(
            runtime_root, goal_id=goal_id, agent_id=agent_id, node_id=node_id
        )
        assert conflict_db.get("state_conflict") is True
        with pytest.raises(OSError):
            turn_research_hooks._write_sqlite_state(sqlite_path, scope_key, state, "abc")

        # Pending state symlink fails closed instead of silently skipping
        pending_path = turn_research_hooks._pending_state_path(file_path)
        pending_path.symlink_to(tmp_path / "missing_pending.json")
        with pytest.raises(OSError):
            turn_research_hooks._reconcile_pending_research_mode_state(
                runtime_root, goal_id=goal_id, scope_key=scope_key
            )

        # profiles_path rejects leaf symlinks (no .resolve() bypass before O_NOFOLLOW)
        workspace = tmp_path / "ws"
        workspace.mkdir()
        real_profiles = tmp_path / "outside_profiles.json"
        real_profiles.write_text(
            json.dumps({"authoritative": {"metric": "score"}}), encoding="utf-8"
        )
        sym_profiles = workspace / "profiles.json"
        sym_profiles.symlink_to(real_profiles)
        with pytest.raises(OSError) as exc:
            turn_research_hooks._load_research_profiles(
                {"profiles_path": "profiles.json"}, workspace_dir=workspace
            )
        assert exc.value.errno == errno.ELOOP


def test_checkpoint_ratchet_store_and_overview_fail_closed(tmp_path: Path) -> None:
    runtime_root = tmp_path / "runtime"
    goal_id = "goal-ratchet"
    store_path = checkpoint_ratchet._ratchet_store_path(runtime_root, goal_id)
    payload = {
        "schema_version": checkpoint_ratchet.CHECKPOINT_RATCHET_STORE_SCHEMA,
        "goal_id": goal_id,
        "overview": {"goal_id": goal_id, "series": [], "partial": False},
        "nodes": {"node:1": {"checkpoints": []}},
    }
    checkpoint_ratchet._atomic_write_json(store_path, payload, compact_overview=True)
    assert checkpoint_ratchet._load_ratchet_store(runtime_root, goal_id)["nodes"] == {
        "node:1": {"checkpoints": []}
    }
    overview = checkpoint_ratchet.read_checkpoint_ratchet_overview(runtime_root, goal_id)
    assert overview == {"goal_id": goal_id, "series": [], "partial": False}
    if _IS_POSIX:
        assert stat.S_IMODE(os.lstat(store_path).st_mode) == 0o600

        real_store = tmp_path / "real_store.json"
        store_path.rename(real_store)
        store_path.symlink_to(real_store)
        with pytest.raises(OSError):
            checkpoint_ratchet._load_ratchet_store(runtime_root, goal_id)
        with pytest.raises(OSError):
            checkpoint_ratchet.read_checkpoint_ratchet_overview(runtime_root, goal_id)
        with pytest.raises(OSError):
            checkpoint_ratchet._atomic_write_json(store_path, payload, compact_overview=True)

        store_path.unlink()
        store_path.symlink_to(tmp_path / "dangling_store.json")
        with pytest.raises(OSError):
            checkpoint_ratchet._load_ratchet_store(runtime_root, goal_id)
        with pytest.raises(OSError):
            checkpoint_ratchet.read_checkpoint_ratchet_overview(runtime_root, goal_id)

        store_path.unlink()
        _make_fifo(store_path)
        with pytest.raises(OSError):
            checkpoint_ratchet._load_ratchet_store(runtime_root, goal_id)
        with pytest.raises(OSError):
            checkpoint_ratchet.read_checkpoint_ratchet_overview(runtime_root, goal_id)


def test_result_log_and_recent_findings_fail_closed(tmp_path: Path) -> None:
    goal_id = "goal-log-sec"
    log_path = tmp_path / "explore_results.jsonl"
    node_event = result_log.build_explore_node_event(
        goal_id=goal_id,
        title="Root question",
        node_id="q_root",
        node_kind="question",
        status="open",
        summary="Test node",
    )
    finding_event = result_log.build_explore_finding_event(
        goal_id=goal_id,
        node_id="q_root",
        title="Confirmed finding",
        status="confirmed",
        evidence_refs=["ref:1"],
    )
    result_log.append_explore_result_event(log_path, node_event)
    result_log.append_explore_result_events(
        log_path, [node_event, finding_event], expected_goal_id=goal_id, require_ordered_prefix=True
    )
    events = result_log.load_explore_result_events(log_path, goal_id=goal_id)
    assert len(events) == 2
    findings, partial = recent_findings.read_recent_explore_findings(log_path, goal_id=goal_id)
    assert len(findings) == 1
    assert partial is False
    if _IS_POSIX:
        assert stat.S_IMODE(os.lstat(log_path).st_mode) == 0o600

        sym = tmp_path / "sym.jsonl"
        sym.symlink_to(log_path)
        with pytest.raises(OSError):
            result_log.load_explore_result_events(sym, goal_id=goal_id)
        with pytest.raises(OSError):
            recent_findings.read_recent_explore_findings(sym, goal_id=goal_id)
        with pytest.raises(OSError):
            result_log.append_explore_result_event(sym, finding_event)

        dangling = tmp_path / "dangling.jsonl"
        dangling.symlink_to(tmp_path / "missing.jsonl")
        with pytest.raises(OSError):
            result_log.load_explore_result_events(dangling, goal_id=goal_id)
        with pytest.raises(OSError):
            recent_findings.read_recent_explore_findings(dangling, goal_id=goal_id)
        with pytest.raises(OSError):
            result_log.append_explore_result_events(
                dangling, [node_event], expected_goal_id=goal_id, require_ordered_prefix=True
            )

        fifo = _make_fifo(tmp_path / "fifo.jsonl")
        with pytest.raises(OSError):
            result_log.load_explore_result_events(fifo, goal_id=goal_id)
        with pytest.raises(OSError):
            recent_findings.read_recent_explore_findings(fifo, goal_id=goal_id)
        with pytest.raises(OSError):
            result_log.append_explore_result_event(fifo, finding_event)


def test_candidate_snapshot_and_research_frontier_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    regular = workspace / "solver.py"
    regular.write_bytes(b"print(1)\n")
    digest, rows = candidate_content.candidate_snapshot([regular], workspace)
    assert digest and rows[0]["path"] == "solver.py"

    if _IS_POSIX:
        # Symlink inside workspace pointing to regular file inside workspace must fail closed
        sym = workspace / "alias.py"
        sym.symlink_to(regular)
        with pytest.raises(ValueError, match="existing files in the workspace"):
            candidate_content.candidate_snapshot([sym], workspace)

        fifo = _make_fifo(workspace / "fifo.py")
        with pytest.raises(ValueError, match="existing files in the workspace"):
            candidate_content.candidate_snapshot([fifo], workspace)

        # Research frontier file fallback rejects symlinked ACTIVE_GOAL_STATE.md
        from loopx.control_plane.coordination import local_authority

        monkeypatch.setattr(
            local_authority,
            "read_canonical_todos_if_promoted",
            lambda **_kwargs: None,
        )
        real_state = tmp_path / "real_state.md"
        real_state.write_text("# State\n", encoding="utf-8")
        sym_state = tmp_path / "sym_state.md"
        sym_state.symlink_to(real_state)
        with pytest.raises(OSError) as exc:
            research_frontier.read_research_todo_history(
                runtime_root=tmp_path / "empty_runtime",
                goal={
                    "id": "goal-frontier",
                    "repo": str(tmp_path),
                    "state_file": str(sym_state),
                },
            )
        assert exc.value.errno == errno.ELOOP
