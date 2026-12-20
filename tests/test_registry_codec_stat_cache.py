from __future__ import annotations

import json
from pathlib import Path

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
    orig_read_bytes = Path.read_bytes

    def counted_read_bytes(self: Path) -> bytes:
        nonlocal reads
        if self == registry_path:
            reads += 1
        return orig_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", counted_read_bytes)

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
