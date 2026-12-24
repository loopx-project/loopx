"""Fail-closed I/O tests for source-session Turn effect gates and admissions."""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat

import pytest

from loopx.control_plane.goals.source_session_turn_effects import (
    _MAX_SOURCE_TURN_EFFECT_FILE_BYTES,
    _admission_directory,
    _admission_paths,
    _read_object,
    _remove_admission,
    _settlement_dir_chain,
    source_turn_effect_gate_path,
    write_source_turn_effect_gate_locked,
)


def test_source_turn_effect_gate_and_admission_roundtrip(tmp_path: Path) -> None:
    reg = tmp_path / "project" / "registry.json"
    reg.parent.mkdir(parents=True)
    gate_path = source_turn_effect_gate_path(reg, "goal-1")
    write_source_turn_effect_gate_locked(
        registry_path=reg,
        goal_id="goal-1",
        gate={"schema_version": "loopx_source_turn_effect_gate_v1", "status": "open"},
    )
    loaded = _read_object(
        gate_path,
        label="source Turn effect gate",
        dir_chain=_settlement_dir_chain(reg, "goal-1"),
    )
    assert loaded == {
        "schema_version": "loopx_source_turn_effect_gate_v1",
        "status": "open",
    }

    adm_dir = _admission_directory(reg, "goal-1")
    adm_dir.mkdir(parents=True, exist_ok=True)
    adm_file = adm_dir / "abc.json"
    adm_file.write_text(json.dumps({"ok": True}), encoding="utf-8")
    assert _admission_paths(reg, "goal-1") == [adm_file]
    _remove_admission(
        adm_file,
        dir_chain=_settlement_dir_chain(reg, "goal-1", include_admissions=True),
    )
    assert not adm_file.exists()


@pytest.mark.parametrize("symlink_level", ["turn-settlement", "goal-dir", "admissions"])
def test_source_turn_effect_rejects_symlinked_directories(
    tmp_path: Path, symlink_level: str
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "victim.json"
    victim.write_text(json.dumps({"ok": True}), encoding="utf-8")

    reg = tmp_path / "project" / "registry.json"
    reg.parent.mkdir(parents=True)
    chain = _settlement_dir_chain(reg, "goal-1", include_admissions=True)
    if symlink_level == "turn-settlement":
        chain[3].parent.mkdir(parents=True)
        chain[3].symlink_to(outside)
    elif symlink_level == "goal-dir":
        chain[4].parent.mkdir(parents=True)
        chain[4].symlink_to(outside)
    else:
        chain[5].parent.mkdir(parents=True)
        chain[5].symlink_to(outside)

    with pytest.raises(ValueError, match="must not be a symlink"):
        _admission_paths(reg, "goal-1")

    with pytest.raises(ValueError, match="must not be a symlink"):
        _remove_admission(chain[5] / "victim.json", dir_chain=chain)
    assert victim.is_file()

    if symlink_level != "admissions":
        with pytest.raises(ValueError, match="must not be a symlink"):
            write_source_turn_effect_gate_locked(
                registry_path=reg,
                goal_id="goal-1",
                gate={"ok": True},
            )
        assert not (outside / "gate.json").exists()


def test_source_turn_effect_rejects_dangling_symlinks_non_regular_and_oversized(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    reg = tmp_path / "project" / "registry.json"
    reg.parent.mkdir(parents=True)

    # 1. Dangling symlink at admissions/ must fail closed rather than return [].
    adm_dir = _admission_directory(reg, "goal-1")
    adm_dir.parent.mkdir(parents=True)
    adm_dir.symlink_to(outside / "missing")
    with pytest.raises(ValueError, match="must not be a symlink"):
        _admission_paths(reg, "goal-1")
    adm_dir.unlink()
    adm_dir.mkdir()

    # 2. Live and dangling symlink leaves fail closed on read, write, and remove.
    ext = outside / "ext.json"
    ext.write_text(json.dumps({"ok": True}), encoding="utf-8")
    gate = source_turn_effect_gate_path(reg, "goal-1")
    gate.symlink_to(ext)
    with pytest.raises(ValueError, match="must not be a symlink"):
        _read_object(gate, label="source Turn effect gate")
    with pytest.raises(ValueError, match="must not be a symlink"):
        write_source_turn_effect_gate_locked(
            registry_path=reg, goal_id="goal-1", gate={"ok": True}
        )
    ext.unlink()
    with pytest.raises(ValueError, match="must not be a symlink"):
        _read_object(gate, label="source Turn effect gate")
    gate.unlink()

    adm_link = adm_dir / "link.json"
    adm_link.symlink_to(outside / "missing-adm.json")
    with pytest.raises(ValueError, match="must not be a symlink"):
        _remove_admission(adm_link)
    assert adm_link.is_symlink()
    adm_link.unlink()

    # 3. Directory leaf fails closed on read, write, and remove.
    dir_leaf = adm_dir / "dir.json"
    dir_leaf.mkdir()
    with pytest.raises(ValueError, match="must be a regular file"):
        _read_object(dir_leaf, label="source Turn effect admission")
    with pytest.raises(ValueError, match="must be a regular file"):
        _remove_admission(dir_leaf)
    assert dir_leaf.is_dir()

    # 4. FIFO leaf fails closed without blocking on read or remove.
    if hasattr(os, "mkfifo"):
        fifo_leaf = adm_dir / "fifo.json"
        os.mkfifo(fifo_leaf)
        with pytest.raises(ValueError, match="must be a regular file"):
            _read_object(fifo_leaf, label="source Turn effect admission")
        with pytest.raises(ValueError, match="must be a regular file"):
            _remove_admission(fifo_leaf)
        assert stat.S_ISFIFO(os.lstat(fifo_leaf).st_mode)

    # 5. Oversized file and invalid UTF-8 fail closed cleanly with ValueError.
    big = adm_dir / "big.json"
    big.write_bytes(b" " * (_MAX_SOURCE_TURN_EFFECT_FILE_BYTES + 16))
    with pytest.raises(ValueError, match="exceeds the size limit"):
        _read_object(big, label="source Turn effect admission")

    bad_utf8 = adm_dir / "bad_utf8.json"
    bad_utf8.write_bytes(b"\xff\xfe\x80")
    with pytest.raises(ValueError, match="is unreadable"):
        _read_object(bad_utf8, label="source Turn effect admission")
