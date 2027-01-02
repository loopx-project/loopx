"""Fail-closed I/O convergence tests for safe_state_io and its three control-plane consumers."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat
from types import SimpleNamespace

import pytest

from loopx.control_plane.collaboration import result_files
from loopx.control_plane.heartbeat import prompt_upgrade_hook as hooks
from loopx.control_plane.runtime import safe_state_io, status_projection_cache as cache


_POSIX = os.name == "posix"


def _make_valid_cache_payload(runtime_root: Path, *, goal_id: str = "goal-a") -> dict[str, object]:
    return {
        "schema_version": "status_v0",
        "projection_envelope": {
            "schema_version": "projection_envelope_v0",
            "mode": "status",
            "goal_id": goal_id,
            "runtime_root": str(runtime_root),
            "generated_at": cache.now_utc_iso(),
            "authority_source": "sqlite_v0",
            "source_revision": "rev-1",
            "fields": {},
        },
        "run_history": {"goals": [{"id": goal_id, "index_digest": None}]},
    }


def _make_registry(tmp_path: Path, runtime_root: Path) -> Path:
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "schema_version": "loopx_registry_v0",
                "runtime_root": str(runtime_root),
                "goals": [],
            }
        ),
        encoding="utf-8",
    )
    return registry


def test_safe_state_io_rejects_escape_and_nul_and_nonpositive_bound(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")

    with pytest.raises(ValueError, match="escapes trusted root"):
        safe_state_io.ensure_unlinked_directory_chain(root, outside.parent)
    with pytest.raises(ValueError, match="escapes trusted root"):
        safe_state_io.read_bounded_regular_bytes(root, outside, max_bytes=128)
    with pytest.raises(ValueError, match="NUL byte"):
        safe_state_io.read_bounded_regular_bytes(root, root / "bad\x00name", max_bytes=128)
    with pytest.raises(ValueError, match="positive"):
        safe_state_io.read_bounded_regular_bytes(root, root / "x.json", max_bytes=0)


@pytest.mark.skipif(not _POSIX, reason="POSIX symlink and FIFO checks")
def test_safe_state_io_rejects_symlinks_dangling_dirs_fifos_and_oversized(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    secret = external / "secret.txt"
    secret.write_bytes(b"secret-payload")

    # Symlinked intermediate directory
    (root / "linked-dir").symlink_to(external)
    with pytest.raises(ValueError, match="symlink|non-directory"):
        safe_state_io.ensure_unlinked_directory_chain(root, root / "linked-dir", create=False)
    with pytest.raises(ValueError, match="symlink|non-directory"):
        safe_state_io.ensure_unlinked_directory_chain(root, root / "linked-dir" / "sub", create=True)
    with pytest.raises(ValueError, match="symlink|non-directory"):
        safe_state_io.read_bounded_regular_bytes(
            root, root / "linked-dir" / "secret.txt", max_bytes=1024, missing_ok=True
        )
    with pytest.raises(ValueError, match="symlink|non-directory"):
        safe_state_io.unlink_regular_under_root(root, root / "linked-dir" / "secret.txt")
    assert secret.exists()

    # Live symlink leaf and dangling symlink leaf
    sub = root / "sub"
    sub.mkdir()
    live_link = sub / "live.txt"
    live_link.symlink_to(secret)
    dangling_link = sub / "dangling.txt"
    dangling_link.symlink_to(external / "missing.txt")

    for target in (live_link, dangling_link):
        with pytest.raises(ValueError, match="symlink"):
            safe_state_io.ensure_unlinked_regular_leaf(target)
        with pytest.raises(ValueError, match="symlink"):
            safe_state_io.read_bounded_regular_bytes(root, target, max_bytes=1024, missing_ok=True)
        with pytest.raises(ValueError, match="symlink"):
            safe_state_io.unlink_regular_under_root(root, target)
    assert secret.exists() and live_link.is_symlink() and dangling_link.is_symlink()

    # Directory leaf and FIFO leaf
    dir_leaf = sub / "folder"
    dir_leaf.mkdir()
    fifo_leaf = sub / "pipe"
    os.mkfifo(fifo_leaf)
    for target in (dir_leaf, fifo_leaf):
        with pytest.raises(ValueError, match="regular|non-regular"):
            safe_state_io.ensure_unlinked_regular_leaf(target)
        with pytest.raises(ValueError, match="regular"):
            safe_state_io.read_bounded_regular_bytes(root, target, max_bytes=1024, missing_ok=True)
        with pytest.raises(ValueError, match="non-regular"):
            safe_state_io.unlink_regular_under_root(root, target)

    # Oversized regular file and valid regular file + unlink
    regular = sub / "ok.bin"
    regular.write_bytes(b"0123456789")
    with pytest.raises(ValueError, match="maximum size"):
        safe_state_io.read_bounded_regular_bytes(root, regular, max_bytes=5)
    assert safe_state_io.read_bounded_regular_bytes(root, regular, max_bytes=10) == b"0123456789"
    assert safe_state_io.unlink_regular_under_root(root, regular) is True
    assert not regular.exists()
    assert safe_state_io.unlink_regular_under_root(root, regular) is False


@pytest.mark.skipif(not _POSIX, reason="POSIX symlink and FIFO checks")
def test_status_projection_cache_fails_closed_on_symlinks_fifos_and_oversized(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    registry = _make_registry(tmp_path, runtime_root)
    external = tmp_path / "external"
    external.mkdir()

    # Run-index fence: valid file, symlinked dir, symlinked file, and FIFO
    runs_dir = runtime_root / "goals" / "goal-a" / "runs"
    runs_dir.mkdir(parents=True)
    index_file = runs_dir / "index.jsonl"
    index_bytes = b'{"run_id":"r1"}\n'
    index_file.write_bytes(index_bytes)
    expected_digest = f"sha256:{hashlib.sha256(index_bytes).hexdigest()}"
    payload_with_digest = {"run_history": {"goals": [{"id": "goal-a", "index_digest": expected_digest}]}}
    assert cache.cached_goal_run_index_is_current(
        payload_with_digest, runtime_root=runtime_root, goal_id="goal-a"
    )

    # Replace index.jsonl with symlink to external copy having identical bytes -> must reject!
    ext_index = external / "index.jsonl"
    ext_index.write_bytes(index_bytes)
    index_file.unlink()
    index_file.symlink_to(ext_index)
    assert not cache.cached_goal_run_index_is_current(
        payload_with_digest, runtime_root=runtime_root, goal_id="goal-a"
    )

    # Replace index.jsonl with FIFO -> must not hang and must return False
    index_file.unlink()
    os.mkfifo(index_file)
    assert not cache.cached_goal_run_index_is_current(
        payload_with_digest, runtime_root=runtime_root, goal_id="goal-a"
    )

    # Symlinked status-projection-cache directory blocks both write and read
    cache_dir = cache.status_projection_cache_dir(runtime_root)
    cache_dir.symlink_to(external)

    def _write_cache() -> dict[str, object]:
        return cache.write_status_projection_cache(
            registry_path=registry,
            runtime_root=runtime_root,
            limit=5,
            include_task_graph=False,
            goal_id="goal-a",
            max_age_seconds=60,
            payload=_make_valid_cache_payload(runtime_root),
        )

    def _load_cache() -> tuple[dict[str, object] | None, dict[str, object]]:
        return cache.load_status_projection_cache(
            registry_path=registry,
            runtime_root=runtime_root,
            limit=5,
            include_task_graph=False,
            goal_id="goal-a",
            max_age_seconds=60,
        )

    with pytest.raises(ValueError, match="symlink|non-directory"):
        _write_cache()
    loaded, meta = _load_cache()
    assert loaded is None and meta["miss_reason"] == "unreadable"

    # Normal write sets private 0600 permissions and loads cleanly
    cache_dir.unlink()
    written = _write_cache()
    cache_file = Path(str(written["path"]))
    assert stat.S_IMODE(cache_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(cache_dir.stat().st_mode) == 0o700

    # Oversized cache file fails closed as unreadable
    monkeypatch.setattr(cache, "MAX_STATUS_PROJECTION_CACHE_BYTES", 16)
    loaded, meta = _load_cache()
    assert loaded is None and meta["miss_reason"] == "unreadable"

    # Dangling symlink leaf blocks write and fails closed on load
    monkeypatch.setattr(cache, "MAX_STATUS_PROJECTION_CACHE_BYTES", 32 * 1024 * 1024)
    cache_file.unlink()
    cache_file.symlink_to(external / "missing-cache.json")
    with pytest.raises(ValueError, match="symlink"):
        _write_cache()
    loaded, meta = _load_cache()
    assert loaded is None and meta["miss_reason"] == "unreadable"


@pytest.mark.skipif(not _POSIX, reason="POSIX symlink and FIFO checks")
def test_prompt_upgrade_hook_fails_closed_on_symlinked_dir_dangling_leaf_and_oversized(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    registry = _make_registry(tmp_path, runtime_root)
    home = tmp_path / "codex-home"
    home.mkdir()
    external = tmp_path / "external"
    external.mkdir()

    receipt = hooks.receipt_path(runtime_root, registry, home)
    receipt.parent.symlink_to(external)
    with pytest.raises(ValueError, match="symlink|non-directory"):
        hooks._read_receipts(receipt, runtime_root=runtime_root)
    with pytest.raises(ValueError, match="symlink|non-directory"):
        hooks.record_deferred_upgrades(
            registry=registry,
            home=home,
            runtime_root=str(runtime_root),
            cli_bin="loopx",
            entries={},
            results=[{"automation_id": "watch", "status": "current"}],
        )

    # Dangling symlink receipt must fail closed even when no result is deferred
    receipt.parent.unlink()
    receipt.parent.mkdir(parents=True)
    receipt.symlink_to(external / "dangling-receipt.json")
    with pytest.raises(ValueError, match="symlink"):
        hooks._read_receipts(receipt, runtime_root=runtime_root)
    with pytest.raises(ValueError, match="symlink"):
        hooks.record_deferred_upgrades(
            registry=registry,
            home=home,
            runtime_root=str(runtime_root),
            cli_bin="loopx",
            entries={},
            results=[{"automation_id": "watch", "status": "current"}],
        )

    # Symlinked lock file fails closed before locking
    receipt.unlink()
    lock_file = receipt.with_name(f"{receipt.name}.lock")
    lock_file.symlink_to(external / "escape.lock")
    entry = {
        "goal_id": "goal-a",
        "agent_id": "agent-a",
        "prompt_sha256": "a" * 64,
        "target_thread_id": "thread-1",
    }
    with pytest.raises(ValueError, match="symlink"):
        hooks.record_deferred_upgrades(
            registry=registry,
            home=home,
            runtime_root=str(runtime_root),
            cli_bin="loopx",
            entries={"watch": entry},
            results=[{"automation_id": "watch", "status": "deferred"}],
        )
    lock_file.unlink()

    # Normal write sets 0600, oversized read fails closed, and clear unlinks safely
    hooks.record_deferred_upgrades(
        registry=registry,
        home=home,
        runtime_root=str(runtime_root),
        cli_bin="loopx",
        entries={"watch": entry},
        results=[{"automation_id": "watch", "status": "deferred"}],
    )
    assert stat.S_IMODE(receipt.stat().st_mode) == 0o600
    monkeypatch.setattr(hooks, "_MAX_RECEIPT_BYTES", 16)
    with pytest.raises(ValueError, match="maximum size"):
        hooks._read_receipts(receipt, runtime_root=runtime_root)
    monkeypatch.setattr(hooks, "_MAX_RECEIPT_BYTES", 256 * 1024)
    hooks.record_deferred_upgrades(
        registry=registry,
        home=home,
        runtime_root=str(runtime_root),
        cli_bin="loopx",
        entries={},
        results=[{"automation_id": "watch", "status": "current"}],
    )
    assert not receipt.exists()


@pytest.mark.skipif(not _POSIX, reason="POSIX symlink and FIFO checks")
def test_result_files_fails_closed_on_symlinked_store_dirs_and_dangling_leaf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    external = tmp_path / "external"
    external.mkdir()

    payload = b"hello-result-snapshot"
    digest = hashlib.sha256(payload).hexdigest()
    (workspace / "artifact.txt").write_bytes(payload)
    attachment = {"ref": "artifact.txt", "name": "artifact.txt", "size": len(payload), "sha256": digest}

    # Symlinked result-files directory must fail closed on both read and snapshot write
    store_root = runtime_root / ".local" / "manager-context"
    store_root.mkdir(parents=True)
    (store_root / "result-files").symlink_to(external)
    (external / digest).write_bytes(payload)

    with pytest.raises(ValueError, match="symlink|non-directory"):
        result_files.read_result_file(runtime_root, attachment)

    monkeypatch.setattr(
        result_files,
        "effect_runtime_result",
        lambda method, facts: {"refs": list(facts["refs"])},
    )
    scope = SimpleNamespace(
        exact=False,
        caller_goal_ref=None,
        current_goal_ref=None,
        goal={"repo": str(workspace)},
        goal_id="goal-a",
        registry_path=tmp_path / "registry.json",
    )
    with pytest.raises(ValueError, match="symlink|non-directory"):
        result_files.snapshot_result_files(runtime_root, scope, ["artifact.txt"])

    # Dangling symlink at target digest leaf must fail closed instead of overwriting symlink
    (store_root / "result-files").unlink()
    (store_root / "result-files").mkdir()
    leaf = store_root / "result-files" / digest
    leaf.symlink_to(external / "missing-leaf")
    with pytest.raises(ValueError, match="symlink"):
        result_files.snapshot_result_files(runtime_root, scope, ["artifact.txt"])
    with pytest.raises(ValueError, match="symlink"):
        result_files.read_result_file(runtime_root, attachment)

    # Normal snapshot writes regular 0600 file and reads back cleanly
    leaf.unlink()
    saved = result_files.snapshot_result_files(runtime_root, scope, ["artifact.txt"])
    assert saved == [attachment]
    assert stat.S_IMODE(leaf.stat().st_mode) == 0o600
    assert result_files.read_result_file(runtime_root, attachment) == payload


def test_safe_state_io_rejects_windows_reparse_point_attribute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    sub = root / "sub"
    sub.mkdir(parents=True)
    leaf = sub / "state.json"
    leaf.write_bytes(b"{}")

    real_lstat = os.lstat
    real_fstat = os.fstat

    class _ReparseStat:
        def __init__(self, inner: os.stat_result) -> None:
            self._inner = inner
            self.st_file_attributes = 0x400

        def __getattr__(self, name: str) -> object:
            return getattr(self._inner, name)

    monkeypatch.setattr(safe_state_io, "_supports_dir_fd_nofollow", lambda: False)
    monkeypatch.setattr(
        os,
        "lstat",
        lambda p, *args, **kwargs: _ReparseStat(real_lstat(p, *args, **kwargs)),
    )
    with pytest.raises(ValueError, match="symlink"):
        safe_state_io.ensure_unlinked_directory_chain(root, sub, create=False)
    with pytest.raises(ValueError, match="symlink"):
        safe_state_io.ensure_unlinked_regular_leaf(leaf)
    with pytest.raises(ValueError, match="symlink"):
        safe_state_io.read_bounded_regular_bytes(root, leaf, max_bytes=128)

    # Also verify fstat reparse-point check on the dir_fd path
    monkeypatch.undo()
    if safe_state_io._supports_dir_fd_nofollow():
        monkeypatch.setattr(
            os,
            "fstat",
            lambda fd: _ReparseStat(real_fstat(fd)),
        )
        with pytest.raises(ValueError, match="symlink"):
            safe_state_io.read_bounded_regular_bytes(root, leaf, max_bytes=128)


def test_safe_state_io_fallback_retries_concurrent_atomic_replace_and_rejects_symlink_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from loopx.file_lock import write_bytes_atomic

    root = tmp_path / "root"
    sub = root / "sub"
    sub.mkdir(parents=True)
    leaf = sub / "state.json"
    leaf.write_bytes(b"v1")

    monkeypatch.setattr(safe_state_io, "_supports_dir_fd_nofollow", lambda: False)
    monkeypatch.setattr(safe_state_io, "_FALLBACK_OPEN_RETRY_SLEEP_SECONDS", 0.0)
    real_lstat = os.lstat

    # 1. Single concurrent atomic replacement between lstat and open succeeds on retry.
    swapped_once = False

    def _lstat_then_atomic_replace(target: os.PathLike[str] | str, *args: object, **kwargs: object) -> os.stat_result:
        nonlocal swapped_once
        info = real_lstat(target, *args, **kwargs)
        if not swapped_once and Path(target) == leaf:
            swapped_once = True
            write_bytes_atomic(leaf, b"v2-atomic", mode=0o600)
        return info

    monkeypatch.setattr(os, "lstat", _lstat_then_atomic_replace)
    assert safe_state_io.read_bounded_regular_bytes(root, leaf, max_bytes=128) == b"v2-atomic"
    assert swapped_once is True

    # 2. Swap to symlink between lstat and open fails closed immediately without returning external data.
    external = tmp_path / "external.json"
    external.write_bytes(b"stolen")
    swapped_to_link = False

    def _lstat_then_symlink_swap(target: os.PathLike[str] | str, *args: object, **kwargs: object) -> os.stat_result:
        nonlocal swapped_to_link
        info = real_lstat(target, *args, **kwargs)
        if not swapped_to_link and Path(target) == leaf:
            swapped_to_link = True
            leaf.unlink()
            leaf.symlink_to(external)
        return info

    monkeypatch.setattr(os, "lstat", _lstat_then_symlink_swap)
    with pytest.raises(ValueError, match="symlink"):
        safe_state_io.read_bounded_regular_bytes(root, leaf, max_bytes=128)

    # 3. Persistent replacement exceeding retry budget fails closed.
    leaf.unlink()
    leaf.write_bytes(b"v3")

    def _lstat_always_replaced(target: os.PathLike[str] | str, *args: object, **kwargs: object) -> os.stat_result:
        info = real_lstat(target, *args, **kwargs)
        if Path(target) == leaf:
            write_bytes_atomic(leaf, b"churn", mode=0o600)
        return info

    monkeypatch.setattr(os, "lstat", _lstat_always_replaced)
    with pytest.raises(ValueError, match="changed concurrently"):
        safe_state_io.read_bounded_regular_bytes(root, leaf, max_bytes=128)
