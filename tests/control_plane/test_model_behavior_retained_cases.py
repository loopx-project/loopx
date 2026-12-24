from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
import stat
from pathlib import Path
from typing import Any

import pytest

from loopx.control_plane.testing.model_behavior_corpus import (
    build_model_behavior_corpus,
)
from loopx.control_plane.testing.model_behavior_retained_cases import (
    MAX_RETAINED_CASE_BYTES,
    MAX_RETAINED_CASE_FILE_BYTES,
    MAX_RETAINED_CASES,
    build_model_behavior_retained_case,
    load_model_behavior_retained_cases,
    retained_cases_as_corpus_inputs,
    write_model_behavior_retained_case,
)


def _full_packet() -> dict[str, Any]:
    return {
        "ok": True,
        "mode": "should-run",
        "goal_id": "fixture-goal",
        "decision": "run",
        "should_run": True,
        "effective_action": "normal_run",
        "state": "eligible",
        "action_required": False,
        "open_count": 0,
        "recommended_action": "Implement one bounded public-safe slice.",
        "selected_todo": {
            "todo_id": "todo_fixture001",
            "status": "open",
            "task_class": "advancement_task",
            "text": "Implement one bounded public-safe slice.",
        },
        "interaction_contract": {
            "schema_version": "loopx_interaction_contract_v0",
            "mode": "bounded_delivery",
            "user_channel": {"action_required": False, "notify": "DONT_NOTIFY"},
            "agent_channel": {
                "must_attempt": True,
                "delivery_allowed": True,
                "quiet_noop_allowed": False,
                "primary_action": "Implement one bounded public-safe slice.",
            },
            "cli_channel": {
                "next_cli_actions": ["loopx refresh-state --goal-id fixture-goal"],
                "spend_allowed_now": False,
                "spend_after_validation": True,
            },
        },
        "goal_boundary": {
            "write_scope": ["loopx/**", "tests/**"],
            "guards": ["stop before external writes"],
        },
    }


def _case() -> dict[str, Any]:
    return build_model_behavior_retained_case(
        _full_packet(),
        case_id="real-shadow-001",
        source_kind="real_quota_shadow",
        recorded_at="2026-07-13T04:00:00+08:00",
    )


def test_retained_case_round_trip_is_bounded_private_and_corpus_ready(
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "runtime"
    first = write_model_behavior_retained_case(
        _case(),
        runtime_root=runtime_root,
        goal_id="fixture-goal",
    )
    second = write_model_behavior_retained_case(
        _case(),
        runtime_root=runtime_root,
        goal_id="fixture-goal",
    )

    assert first["created"] is True
    assert second["created"] is False
    stored = runtime_root / "goals/fixture-goal/model-behavior/retained-cases"
    path = stored / "real-shadow-001.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    loaded = load_model_behavior_retained_cases(
        runtime_root=runtime_root,
        goal_id="fixture-goal",
    )
    assert loaded == [_case()]
    corpus = build_model_behavior_corpus(
        _full_packet(),
        retained_packets=retained_cases_as_corpus_inputs(loaded),
    )
    assert corpus["cases"][0]["source_kind"] == "retained_public_decision"
    assert "full_packet" not in first
    assert "path" not in first


def test_complete_source_round_trip_preserves_its_original_binding(tmp_path: Path) -> None:
    from loopx.control_plane.quota.turn_envelope import compose_turn_decision

    packet = compose_turn_decision({**_full_packet(),
        "supporting_evidence": {"count": 9007199254740993, "ratio": 1.0}})
    case = build_model_behavior_retained_case(packet, case_id="complete-shadow-001",
        source_kind="owner_approved_public_fixture", recorded_at="2026-07-13T04:00:00+08:00")
    runtime = tmp_path / "runtime"
    receipt = write_model_behavior_retained_case(case, runtime_root=runtime, goal_id="fixture-goal")
    loaded = load_model_behavior_retained_cases(runtime_root=runtime, goal_id="fixture-goal")
    corpus = build_model_behavior_corpus(packet,
        retained_packets=retained_cases_as_corpus_inputs(loaded))
    assert loaded == [case]
    for arm in ("full_packet", "candidate_packet"):
        restored = corpus["cases"][0][arm]
        assert json.dumps(restored, sort_keys=True) == json.dumps(packet, sort_keys=True)
        assert restored["contract_binding"] == packet["contract_binding"]
        assert "action_signature" not in restored
    assert "packet" not in receipt and "path" not in receipt


@pytest.mark.parametrize(
    "patch, message",
    [
        ({"api_key": "fixture-value"}, "credential-shaped field"),
        (
            {"detail": "".join(("/", "Users", "/example/private.json"))},
            "local absolute path",
        ),
    ],
)
def test_retained_case_rejects_private_or_credential_material(
    patch: dict[str, Any], message: str
) -> None:
    packet = _full_packet()
    packet.update(patch)
    with pytest.raises(ValueError, match=message):
        build_model_behavior_retained_case(
            packet,
            case_id="unsafe-shadow-001",
            source_kind="real_quota_shadow",
            recorded_at="2026-07-13T04:00:00+08:00",
        )


def test_retained_case_rejects_oversize_and_path_traversal() -> None:
    packet = _full_packet()
    packet["large_diagnostic"] = "x" * MAX_RETAINED_CASE_BYTES
    with pytest.raises(ValueError, match="size limit"):
        build_model_behavior_retained_case(
            packet,
            case_id="oversize-shadow-001",
            source_kind="real_quota_shadow",
            recorded_at="2026-07-13T04:00:00+08:00",
        )
    with pytest.raises(ValueError, match="case_id"):
        build_model_behavior_retained_case(
            _full_packet(),
            case_id="../escape",
            source_kind="real_quota_shadow",
            recorded_at="2026-07-13T04:00:00+08:00",
        )


def test_retained_case_rejects_collision_and_tampering(tmp_path: Path) -> None:
    runtime_root = tmp_path / "runtime"
    case = _case()
    write_model_behavior_retained_case(
        case,
        runtime_root=runtime_root,
        goal_id="fixture-goal",
    )
    changed = _case()
    changed["recorded_at"] = "2026-07-13T04:01:00+08:00"
    with pytest.raises(ValueError, match="different content"):
        write_model_behavior_retained_case(
            changed,
            runtime_root=runtime_root,
            goal_id="fixture-goal",
        )

    path = (
        runtime_root
        / "goals/fixture-goal/model-behavior/retained-cases/real-shadow-001.json"
    )
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["packet_digest"] = "sha256:" + "0" * 64
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="digest does not match"):
        load_model_behavior_retained_cases(
            runtime_root=runtime_root,
            goal_id="fixture-goal",
        )


def test_retained_case_store_must_be_outside_git_worktree(tmp_path: Path) -> None:
    repository = tmp_path / "repository"
    (repository / ".git").mkdir(parents=True)
    with pytest.raises(ValueError, match="outside a git worktree"):
        write_model_behavior_retained_case(
            _case(),
            runtime_root=repository / ".local/runtime",
            goal_id="fixture-goal",
        )


@pytest.mark.parametrize(
    "symlink_segment",
    ["goals", "goal", "model-behavior", "retained-cases"],
)
def test_retained_case_rejects_symlinked_ancestor_and_store_dirs(
    tmp_path: Path, symlink_segment: str
) -> None:
    repository = tmp_path / "repository"
    (repository / ".git").mkdir(parents=True)
    runtime_root = tmp_path / "runtime"
    if symlink_segment == "goals":
        runtime_root.mkdir()
        (runtime_root / "goals").symlink_to(repository)
    elif symlink_segment == "goal":
        (runtime_root / "goals").mkdir(parents=True)
        (runtime_root / "goals" / "fixture-goal").symlink_to(repository)
    elif symlink_segment == "model-behavior":
        (runtime_root / "goals" / "fixture-goal").mkdir(parents=True)
        (runtime_root / "goals" / "fixture-goal" / "model-behavior").symlink_to(
            repository
        )
    else:
        (runtime_root / "goals" / "fixture-goal" / "model-behavior").mkdir(parents=True)
        (
            runtime_root / "goals" / "fixture-goal" / "model-behavior" / "retained-cases"
        ).symlink_to(repository)

    with pytest.raises(ValueError, match="must not be a symlink"):
        write_model_behavior_retained_case(
            _case(),
            runtime_root=runtime_root,
            goal_id="fixture-goal",
        )
    with pytest.raises(ValueError, match="must not be a symlink"):
        load_model_behavior_retained_cases(
            runtime_root=runtime_root,
            goal_id="fixture-goal",
        )


def test_retained_case_rejects_dangling_store_symlink_and_non_regular_leaves(
    tmp_path: Path,
) -> None:
    # Dangling symlink at store must raise instead of returning [].
    rt_dangling = tmp_path / "rt-dangling"
    parent = rt_dangling / "goals" / "fixture-goal" / "model-behavior"
    parent.mkdir(parents=True)
    (parent / "retained-cases").symlink_to(tmp_path / "nonexistent-target")
    with pytest.raises(ValueError, match="must not be a symlink"):
        load_model_behavior_retained_cases(
            runtime_root=rt_dangling,
            goal_id="fixture-goal",
        )
    with pytest.raises(ValueError, match="must not be a symlink"):
        write_model_behavior_retained_case(
            _case(),
            runtime_root=rt_dangling,
            goal_id="fixture-goal",
        )

    # Symlinked leaf (live and dangling).
    rt_link = tmp_path / "rt-link"
    store_link = rt_link / "goals" / "fixture-goal" / "model-behavior" / "retained-cases"
    store_link.mkdir(parents=True)
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(_case()), encoding="utf-8")
    (store_link / "real-shadow-001.json").symlink_to(outside)
    with pytest.raises(ValueError, match="must not be a symlink"):
        write_model_behavior_retained_case(
            _case(), runtime_root=rt_link, goal_id="fixture-goal"
        )
    with pytest.raises(ValueError, match="must not be symlinks"):
        load_model_behavior_retained_cases(
            runtime_root=rt_link, goal_id="fixture-goal"
        )
    outside.unlink()
    with pytest.raises(ValueError, match="must not be a symlink"):
        write_model_behavior_retained_case(
            _case(), runtime_root=rt_link, goal_id="fixture-goal"
        )
    with pytest.raises(ValueError, match="must not be symlinks"):
        load_model_behavior_retained_cases(
            runtime_root=rt_link, goal_id="fixture-goal"
        )

    # Directory leaf fails closed with ValueError.
    rt_dir = tmp_path / "rt-dir"
    dir_leaf = (
        rt_dir
        / "goals"
        / "fixture-goal"
        / "model-behavior"
        / "retained-cases"
        / "real-shadow-001.json"
    )
    dir_leaf.mkdir(parents=True)
    with pytest.raises(ValueError, match="regular file"):
        write_model_behavior_retained_case(
            _case(), runtime_root=rt_dir, goal_id="fixture-goal"
        )
    with pytest.raises(ValueError, match="regular files"):
        load_model_behavior_retained_cases(
            runtime_root=rt_dir, goal_id="fixture-goal"
        )

    # FIFO leaf fails closed without blocking.
    if hasattr(os, "mkfifo"):
        rt_fifo = tmp_path / "rt-fifo"
        store_fifo = (
            rt_fifo / "goals" / "fixture-goal" / "model-behavior" / "retained-cases"
        )
        store_fifo.mkdir(parents=True)
        os.mkfifo(store_fifo / "real-shadow-001.json")
        with pytest.raises(ValueError, match="regular file"):
            write_model_behavior_retained_case(
                _case(), runtime_root=rt_fifo, goal_id="fixture-goal"
            )
        with pytest.raises(ValueError, match="regular files"):
            load_model_behavior_retained_cases(
                runtime_root=rt_fifo, goal_id="fixture-goal"
            )


def test_retained_case_load_rejects_oversized_file_and_filename_mismatch(
    tmp_path: Path,
) -> None:
    rt = tmp_path / "rt"
    write_model_behavior_retained_case(
        _case(), runtime_root=rt, goal_id="fixture-goal"
    )
    store = rt / "goals" / "fixture-goal" / "model-behavior" / "retained-cases"
    (store / "real-shadow-001.json").rename(store / "wrong-name.json")
    with pytest.raises(ValueError, match="filename does not match case_id"):
        load_model_behavior_retained_cases(runtime_root=rt, goal_id="fixture-goal")

    rt_big = tmp_path / "rt-big"
    store_big = rt_big / "goals" / "fixture-goal" / "model-behavior" / "retained-cases"
    store_big.mkdir(parents=True)
    (store_big / "real-shadow-001.json").write_bytes(
        b" " * (MAX_RETAINED_CASE_FILE_BYTES + 16)
    )
    with pytest.raises(ValueError, match="exceeds the size limit"):
        load_model_behavior_retained_cases(
            runtime_root=rt_big, goal_id="fixture-goal"
        )


def test_retained_case_concurrent_same_pid_writes_are_serialized_and_bounded(
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "rt-concurrent"
    case = _case()
    with ThreadPoolExecutor(max_workers=8) as pool:
        receipts = list(
            pool.map(
                lambda _: write_model_behavior_retained_case(
                    case, runtime_root=runtime_root, goal_id="fixture-goal"
                ),
                range(8),
            )
        )
    assert sum(1 for item in receipts if item["created"]) == 1
    assert all(item["case_count"] == 1 for item in receipts)
    assert load_model_behavior_retained_cases(
        runtime_root=runtime_root, goal_id="fixture-goal"
    ) == [case]

    # Concurrent distinct writes beyond MAX_RETAINED_CASES never exceed the cap.
    rt_cap = tmp_path / "rt-cap"
    distinct_cases = [
        build_model_behavior_retained_case(
            _full_packet(),
            case_id=f"cap-case-{index:03d}",
            source_kind="real_quota_shadow",
            recorded_at="2026-07-13T04:00:00+08:00",
        )
        for index in range(MAX_RETAINED_CASES + 4)
    ]
    succeeded = 0
    rejected = 0

    def _attempt(item: dict[str, Any]) -> bool:
        try:
            write_model_behavior_retained_case(
                item, runtime_root=rt_cap, goal_id="fixture-goal"
            )
            return True
        except ValueError as exc:
            assert "case limit" in str(exc)
            return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        for ok in pool.map(_attempt, distinct_cases):
            if ok:
                succeeded += 1
            else:
                rejected += 1
    assert succeeded == MAX_RETAINED_CASES
    assert rejected == 4
    assert len(
        load_model_behavior_retained_cases(runtime_root=rt_cap, goal_id="fixture-goal")
    ) == MAX_RETAINED_CASES
