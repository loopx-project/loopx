from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from loopx.control_plane.projects import registry_codec as rc


def test_load_registry_stat_cache_hits_isolates_mutations_and_invalidates_on_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(json.dumps({"goals": [], "version": 1}), encoding="utf-8")

    with rc._REGISTRY_READ_CACHE_LOCK:
        rc._REGISTRY_READ_CACHE.clear()

    reads = 0
    orig_open = Path.open

    def counted_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        nonlocal reads
        mode = args[0] if args else kwargs.get("mode", "r")
        if self == registry_path and "r" in str(mode):
            reads += 1
        return orig_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", counted_open)

    first = rc.load_registry(registry_path)
    assert first == {"goals": [], "version": 1}
    assert reads == 1

    # Mutating the returned dict must not corrupt the cached value.
    first["goals"].append({"id": "mutated"})
    second = rc.load_registry(registry_path)
    assert second == {"goals": [], "version": 1}
    assert reads == 1

    # source_snapshots capture path still records exact raw bytes independently.
    snapshots: dict[Path, bytes | None] = {}
    captured = rc.load_registry(registry_path, source_snapshots=snapshots)
    assert captured == {"goals": [], "version": 1}
    assert registry_path.resolve() in snapshots
    assert reads == 2

    # Updating the registry atomically invalidates the stat-validated cache.
    tmp_file = tmp_path / "registry.json.tmp"
    tmp_file.write_text(json.dumps({"goals": [], "version": 2}), encoding="utf-8")
    tmp_file.replace(registry_path)

    updated = rc.load_registry(registry_path)
    assert updated == {"goals": [], "version": 2}
    assert reads == 3

    # Missing files return {} without caching stale errors.
    registry_path.unlink()
    assert rc.load_registry(registry_path) == {}

    # load_project_registry uses its own cache namespace and isolates mutations too.
    registry_path.write_text(json.dumps({"goals": [], "version": 3}), encoding="utf-8")
    p1 = rc.load_project_registry(registry_path)
    p1["version"] = 999
    p2 = rc.load_project_registry(registry_path)
    assert p2 == {"goals": [], "version": 3}
    assert reads == 4


@pytest.mark.parametrize("loader_name", ["load_registry", "load_project_registry"])
def test_registry_stat_cache_binds_insertion_to_fstat_across_alias_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loader_name: str
) -> None:
    file_a = tmp_path / "registry-a.json"
    file_b = tmp_path / "registry-b.json"
    file_a.write_text(json.dumps({"goals": [], "version": 1}), encoding="utf-8")
    file_b.write_text(json.dumps({"goals": [], "version": 2}), encoding="utf-8")

    alias = tmp_path / "registry-alias.json"
    alias.symlink_to(file_a)

    with rc._REGISTRY_READ_CACHE_LOCK:
        rc._REGISTRY_READ_CACHE.clear()

    def switch_alias(target: Path) -> None:
        swap = tmp_path / "registry-alias.swap"
        swap.symlink_to(target)
        swap.replace(alias)

    flipped = False
    orig_open = Path.open

    def racing_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        nonlocal flipped
        if self == alias and not flipped:
            flipped = True
            switch_alias(file_b)
            try:
                return orig_open(self, *args, **kwargs)
            finally:
                switch_alias(file_a)
        return orig_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", racing_open)
    loader = getattr(rc, loader_name)

    first = loader(alias)
    assert first == {"goals": [], "version": 2}

    # Once the alias is stably pointing back to A, both loaders must read A (not cached B).
    steady = loader(alias)
    assert steady == {"goals": [], "version": 1}


@pytest.mark.parametrize("loader_name", ["load_registry", "load_project_registry"])
def test_registry_stat_cache_skips_caching_when_fstat_changes_during_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loader_name: str
) -> None:
    registry_path = tmp_path / "registry-changing.json"
    registry_path.write_text(json.dumps({"goals": [], "version": 1}), encoding="utf-8")

    with rc._REGISTRY_READ_CACHE_LOCK:
        rc._REGISTRY_READ_CACHE.clear()

    orig_fstat = os.fstat
    calls = 0

    def shifting_fstat(fd: int) -> os.stat_result:
        nonlocal calls
        calls += 1
        st = orig_fstat(fd)
        if calls == 2:
            return os.stat_result(
                (
                    st.st_mode,
                    st.st_ino,
                    st.st_dev,
                    st.st_nlink,
                    st.st_uid,
                    st.st_gid,
                    st.st_size,
                    st.st_atime,
                    st.st_mtime + 1,
                    st.st_ctime,
                )
            )
        return st

    monkeypatch.setattr(os, "fstat", shifting_fstat)
    loader = getattr(rc, loader_name)
    loaded = loader(registry_path)
    assert loaded == {"goals": [], "version": 1}
    with rc._REGISTRY_READ_CACHE_LOCK:
        assert len(rc._REGISTRY_READ_CACHE) == 0
