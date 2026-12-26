"""Adversarial fail-closed I/O tests for loopx.capabilities.benchmark_toolkit."""

from __future__ import annotations

import base64
import errno
import hashlib
import json
import os
from pathlib import Path
import stat

import pytest

from loopx.capabilities.benchmark_toolkit import (
    artifacts,
    benchmark_regular_file_io as io_helper,
    concurrency_envelope,
    experiment_board,
    frontier_qualification,
    native_codex_process,
    reward_contract,
    study_projection,
    token_capacity,
    traex_evidence,
    trajectory_assessment,
    trajectory_assessment_store,
    trajectory_human_attention_capture,
    trajectory_input_capture,
)

_IS_POSIX = os.name == "posix"


def _make_fifo(path: Path) -> Path:
    os.mkfifo(path)
    return path


def test_benchmark_regular_file_io_primitives_fail_closed(tmp_path: Path) -> None:
    target = tmp_path / "data.json"
    io_helper.atomic_write_regular_bytes(target, b'{"ok":true}\n', mode=0o600)
    assert io_helper.read_regular_json(target) == {"ok": True}
    if _IS_POSIX:
        assert stat.S_IMODE(os.lstat(target).st_mode) == 0o600

    with pytest.raises(OSError) as oversize:
        io_helper.read_regular_bytes(target, max_bytes=4)
    assert oversize.value.errno == errno.EFBIG

    lock = tmp_path / "run.lock"
    fd = io_helper.open_exclusive_regular_write(lock, mode=0o600)
    os.close(fd)
    if _IS_POSIX:
        assert stat.S_IMODE(os.lstat(lock).st_mode) == 0o600
    with pytest.raises(FileExistsError):
        io_helper.open_exclusive_regular_write(lock, mode=0o600)

    out_log = tmp_path / "events.jsonl"
    with io_helper.open_regular_text_write_truncate(out_log, mode=0o600) as handle:
        handle.write('{"event":1}\n')
    assert io_helper.read_regular_text(out_log) == '{"event":1}\n'

    if _IS_POSIX:
        assert stat.S_IMODE(os.lstat(out_log).st_mode) == 0o600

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
            io_helper.open_regular_text_write_truncate(sym)
        assert exc.value.errno == errno.ELOOP

        dangling = tmp_path / "dangling.json"
        dangling.symlink_to(tmp_path / "missing.json")
        with pytest.raises(OSError) as exc:
            io_helper.read_regular_bytes(dangling)
        assert exc.value.errno == errno.ELOOP

        hard = tmp_path / "hard.json"
        os.link(target, hard)
        with pytest.raises(OSError) as exc:
            io_helper.read_regular_bytes(hard)
        assert exc.value.errno == errno.EMLINK
        assert io_helper.read_regular_bytes(hard, reject_hardlinks=False) == b'{"ok":true}\n'

        fifo = _make_fifo(tmp_path / "pipe.json")
        with pytest.raises(OSError) as exc:
            io_helper.read_regular_bytes(fifo)
        assert exc.value.errno == errno.EINVAL
        with pytest.raises(OSError) as exc:
            io_helper.open_regular_text_write_truncate(fifo)
        assert exc.value.errno == errno.EINVAL

        subdir = tmp_path / "subdir"
        subdir.mkdir()
        with pytest.raises(OSError) as exc:
            io_helper.read_regular_bytes(subdir)
        assert exc.value.errno == errno.EINVAL


def test_artifacts_materialization_blocks_symlink_and_tmp_trap(tmp_path: Path) -> None:
    out_dir = tmp_path / "public_out"
    out_dir.mkdir()
    content = b'{"status":"ok"}\n'
    artifact = {
        "relative_path": "paired_comparison.compact.json",
        "content_base64": base64.b64encode(content).decode("ascii"),
        "sha256": hashlib.sha256(content).hexdigest(),
    }

    if _IS_POSIX:
        victim = tmp_path / "victim.txt"
        victim.write_text("intact", encoding="utf-8")
        # Predictable .tmp symlink trap must not be followed
        trap = out_dir / "paired_comparison.compact.json.tmp"
        trap.symlink_to(victim)

    res = artifacts.materialize_public_benchmark_artifacts([artifact], output_dir=out_dir)
    assert res["ok"] is True
    assert (out_dir / "paired_comparison.compact.json").read_bytes() == content
    if _IS_POSIX:
        assert (tmp_path / "victim.txt").read_text(encoding="utf-8") == "intact"

        # Existing symlink destination inside output_dir must be blocked
        sym_dir = tmp_path / "public_out_sym"
        sym_dir.mkdir()
        inner_target = sym_dir / "other.json"
        inner_target.write_bytes(b"original")
        (sym_dir / "paired_comparison.compact.json").symlink_to(inner_target)
        blocked = artifacts.materialize_public_benchmark_artifacts([artifact], output_dir=sym_dir)
        assert blocked["ok"] is False
        assert blocked["blocked_reasons"].get("artifact_destination_escape") == 1
        assert inner_target.read_bytes() == b"original"


def test_trajectory_assessment_and_store_fail_closed(tmp_path: Path) -> None:
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    receipt = {
        "schema_version": "trajectory_assessment_job_v1",
        "ok": True,
        "status": "succeeded",
        "attempt": 1,
    }
    if _IS_POSIX:
        victim = tmp_path / "victim_ta.txt"
        victim.write_text("safe", encoding="utf-8")
        # Predictable .tmp symlink trap must not be followed
        (job_dir / "receipt.tmp").symlink_to(victim)

    trajectory_assessment._write(job_dir / "receipt.json", receipt)
    assert trajectory_assessment.read_job(job_dir)["status"] == "succeeded"
    if _IS_POSIX:
        assert (tmp_path / "victim_ta.txt").read_text(encoding="utf-8") == "safe"
        assert stat.S_IMODE(os.lstat(job_dir / "receipt.json").st_mode) == 0o600

        # Symlink / dangling symlink / FIFO on receipt.json and events.jsonl fail closed
        sym_job = tmp_path / "sym_job"
        sym_job.mkdir()
        (sym_job / "receipt.json").symlink_to(job_dir / "receipt.json")
        with pytest.raises(OSError):
            trajectory_assessment.read_job(sym_job)
        with pytest.raises(OSError):
            trajectory_assessment._write(sym_job / "receipt.json", receipt)

        dangling_job = tmp_path / "dangling_job"
        dangling_job.mkdir()
        (dangling_job / "receipt.json").symlink_to(tmp_path / "missing_receipt.json")
        with pytest.raises(OSError):
            trajectory_assessment.read_job(dangling_job)
        (dangling_job / "events.jsonl").symlink_to(tmp_path / "missing_events.jsonl")
        with pytest.raises(OSError):
            trajectory_assessment._observed_usage(dangling_job)

        fifo_job = tmp_path / "fifo_job"
        fifo_job.mkdir()
        _make_fifo(fifo_job / "receipt.json")
        with pytest.raises(OSError):
            trajectory_assessment.read_job(fifo_job)
        _make_fifo(fifo_job / "events.jsonl")
        with pytest.raises(OSError):
            trajectory_assessment._observed_usage(fifo_job)

        # trajectory_assessment_store._index fails closed on dangling symlink at packs.json
        owner = tmp_path / "owner"
        owner.mkdir()
        (owner / "packs.json").symlink_to(tmp_path / "missing_packs.json")
        with pytest.raises(OSError):
            trajectory_assessment_store._index(owner)


def test_study_projection_process_observation_and_state_readers_fail_closed(
    tmp_path: Path,
) -> None:
    obs_path = tmp_path / "obs.json"
    native_codex_process.write_process_observation(obs_path, {"status": "ok"})
    assert io_helper.read_regular_json(obs_path) == {"status": "ok"}

    # Missing state files still return empty defaults
    assert study_projection._read_jsonl_objects(tmp_path / "absent.jsonl") == []
    assert concurrency_envelope.read_benchmark_concurrency_envelope(tmp_path / "absent.json") is None
    assert experiment_board.read_benchmark_experiment_board_rows(tmp_path / "absent.jsonl") == []
    assert token_capacity.read_benchmark_token_capacity_state(tmp_path / "absent.json") is None

    if _IS_POSIX:
        assert stat.S_IMODE(os.lstat(obs_path).st_mode) == 0o600
        sym_obs = tmp_path / "sym_obs.json"
        sym_obs.symlink_to(obs_path)
        with pytest.raises(OSError):
            native_codex_process.write_process_observation(sym_obs, {"status": "bad"})
        assert io_helper.read_regular_json(obs_path) == {"status": "ok"}

        dangling = tmp_path / "dangling_state.json"
        dangling.symlink_to(tmp_path / "nonexistent_target.json")
        fifo = _make_fifo(tmp_path / "fifo_state.json")

        for bad in (dangling, fifo):
            with pytest.raises(OSError):
                study_projection._read_jsonl_objects(bad)
            with pytest.raises(OSError):
                concurrency_envelope.read_benchmark_concurrency_envelope(bad)
            with pytest.raises(OSError):
                experiment_board.read_benchmark_experiment_board_rows(bad)
            with pytest.raises(OSError):
                token_capacity.read_benchmark_token_capacity_state(bad)
            with pytest.raises(OSError):
                traex_evidence._read_jsonl(bad)


def test_frontier_reward_attention_and_input_capture_fail_closed(tmp_path: Path) -> None:
    good_reward = tmp_path / "reward.json"
    good_reward.write_text(json.dumps({"score": 1.0}), encoding="utf-8")
    assert reward_contract.verify_verifier_reward_file(good_reward)["valid"] is True
    assert (
        reward_contract.verify_verifier_reward_file(tmp_path / "absent_reward.json")["reason_code"]
        == "reward_file_missing"
    )

    att_file = tmp_path / "attention.json"
    trajectory_human_attention_capture._publish(att_file, '{"ok":true}\n')
    # Idempotent replay on identical regular file succeeds
    trajectory_human_attention_capture._publish(att_file, '{"ok":true}\n')

    if _IS_POSIX:
        sym_reward = tmp_path / "sym_reward.json"
        sym_reward.symlink_to(good_reward)
        assert reward_contract.verify_verifier_reward_file(sym_reward)["reason_code"] == "reward_file_invalid"

        dangling_reward = tmp_path / "dangling_reward.json"
        dangling_reward.symlink_to(tmp_path / "missing_reward.json")
        assert (
            reward_contract.verify_verifier_reward_file(dangling_reward)["reason_code"]
            == "reward_file_invalid"
        )

        fifo_reward = _make_fifo(tmp_path / "fifo_reward.json")
        assert (
            reward_contract.verify_verifier_reward_file(fifo_reward)["reason_code"]
            == "reward_file_invalid"
        )

        # frontier_qualification rejects leaf symlinks (no .resolve() bypass) and FIFOs
        real_tree = tmp_path / "real_tree.json"
        real_tree.write_text(json.dumps({"gates": []}), encoding="utf-8")
        sym_tree = tmp_path / "sym_tree.json"
        sym_tree.symlink_to(real_tree)
        with pytest.raises(OSError) as exc:
            frontier_qualification._load_acceptance_tree_json(sym_tree)
        assert exc.value.errno == errno.ELOOP
        with pytest.raises(OSError):
            frontier_qualification.extract_codex_rollout_efficiency_metrics(sym_tree)
        with pytest.raises(OSError):
            frontier_qualification.extract_codex_rollout_efficiency_metrics(fifo_reward)

        # trajectory_human_attention_capture._publish rejects symlinks and FIFOs
        sym_att = tmp_path / "sym_att.json"
        sym_att.symlink_to(att_file)
        with pytest.raises(ValueError, match="symlink"):
            trajectory_human_attention_capture._publish(sym_att, '{"ok":true}\n')
        fifo_att = _make_fifo(tmp_path / "fifo_att.json")
        with pytest.raises(ValueError, match="conflicts"):
            trajectory_human_attention_capture._publish(fifo_att, '{"ok":true}\n')

        # trajectory_input_capture._read rejects leaf symlinks inside source_root and FIFOs
        src_root = tmp_path / "src"
        src_root.mkdir()
        real_in = src_root / "real.json"
        real_in.write_text(json.dumps({"k": "v"}), encoding="utf-8")
        sym_in = src_root / "alias.json"
        sym_in.symlink_to(real_in)
        with pytest.raises(ValueError, match="escapes"):
            trajectory_input_capture._read(src_root, "alias.json")
        _make_fifo(src_root / "pipe.json")
        with pytest.raises(OSError):
            trajectory_input_capture._read(src_root, "pipe.json")
