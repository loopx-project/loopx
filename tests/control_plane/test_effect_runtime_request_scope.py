from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from itertools import count
from pathlib import Path
from threading import Barrier, Event, Lock
from time import sleep
from types import SimpleNamespace

import pytest

import loopx.cli_runtime as cli_runtime_module
import loopx.status as status_module
from loopx.control_plane import effect_runtime


def _install_fingerprint_counter(
    monkeypatch: pytest.MonkeyPatch,
) -> list[str]:
    fingerprints: list[str] = []
    counter_lock = Lock()

    def fingerprint() -> str:
        with counter_lock:
            value = f"revision-{len(fingerprints) + 1}"
            fingerprints.append(value)
            return value

    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint", fingerprint)
    return fingerprints


def test_scope_reuses_one_revision_and_nested_scopes_join_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fingerprints = _install_fingerprint_counter(monkeypatch)

    assert effect_runtime._runtime_fingerprint_for_request() == "revision-1"
    assert effect_runtime._runtime_fingerprint_for_request() == "revision-2"
    with effect_runtime.effect_runtime_request_scope():
        assert effect_runtime._runtime_fingerprint_for_request() == "revision-3"
        with effect_runtime.effect_runtime_request_scope():
            assert effect_runtime._runtime_fingerprint_for_request() == "revision-3"
        assert effect_runtime._runtime_fingerprint_for_request() == "revision-3"
    assert effect_runtime._runtime_fingerprint_for_request() == "revision-4"

    assert fingerprints == [
        "revision-1",
        "revision-2",
        "revision-3",
        "revision-4",
    ]


def test_scope_retries_resolution_after_a_fingerprint_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts = count(1)

    def fingerprint() -> str:
        attempt = next(attempts)
        if attempt == 1:
            raise FileNotFoundError("source changed during the scan")
        return "stable-revision"

    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint", fingerprint)

    with effect_runtime.effect_runtime_request_scope():
        with pytest.raises(FileNotFoundError):
            effect_runtime._runtime_fingerprint_for_request()
        assert (
            effect_runtime._runtime_fingerprint_for_request()
            == "stable-revision"
        )

    assert next(attempts) == 3


def test_copied_context_cannot_reuse_a_closed_request_revision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fingerprints = _install_fingerprint_counter(monkeypatch)

    with effect_runtime.effect_runtime_request_scope():
        assert effect_runtime._runtime_fingerprint_for_request() == "revision-1"
        inherited = copy_context()

    assert inherited.run(
        effect_runtime._runtime_fingerprint_for_request
    ) == "revision-2"
    assert inherited.run(
        effect_runtime._runtime_fingerprint_for_request
    ) == "revision-3"
    assert fingerprints == ["revision-1", "revision-2", "revision-3"]


def test_source_changes_become_visible_on_the_next_request(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "runtime.ts"
    source.write_text("export const revision = 1;\n", encoding="utf-8")
    monkeypatch.setattr(
        effect_runtime,
        "_control_plane_root",
        lambda: tmp_path,
    )

    with effect_runtime.effect_runtime_request_scope():
        first = effect_runtime._runtime_fingerprint_for_request()
        source.write_text("export const revision = 2;\n", encoding="utf-8")
        assert effect_runtime._runtime_fingerprint_for_request() == first

    with effect_runtime.effect_runtime_request_scope():
        assert effect_runtime._runtime_fingerprint_for_request() != first


def test_recent_write_rehashes_even_when_file_metadata_is_equal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "runtime.ts"
    source.write_text("export const revision = 1;\n", encoding="utf-8")
    timestamp = 10_000
    snapshot = ((source.name, timestamp, timestamp, source.stat().st_size),)
    monkeypatch.setattr(effect_runtime, "_control_plane_root", lambda: tmp_path)
    monkeypatch.setattr(effect_runtime, "_runtime_source_snapshot", lambda _root: snapshot)
    monkeypatch.setattr(effect_runtime, "time", SimpleNamespace(time_ns=lambda: timestamp + 1))

    with effect_runtime.effect_runtime_request_scope():
        first = effect_runtime._runtime_fingerprint_for_request()
        source.write_text("export const revision = 2;\n", encoding="utf-8")
        assert effect_runtime._runtime_fingerprint_for_request() == first

    with effect_runtime.effect_runtime_request_scope():
        assert effect_runtime._runtime_fingerprint_for_request() != first


def test_concurrent_requests_resolve_independent_revisions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fingerprints = _install_fingerprint_counter(monkeypatch)
    ready = Barrier(2)

    def resolve_request() -> tuple[str, str]:
        with effect_runtime.effect_runtime_request_scope():
            ready.wait()
            first = effect_runtime._runtime_fingerprint_for_request()
            second = effect_runtime._runtime_fingerprint_for_request()
            return first, second

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _index: resolve_request(), range(2)))

    assert all(first == second for first, second in results)
    assert len({first for first, _second in results}) == 2
    assert fingerprints == ["revision-1", "revision-2"]


def test_one_request_serializes_concurrent_first_resolution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0
    calls_lock = Lock()

    def fingerprint() -> str:
        nonlocal calls
        with calls_lock:
            calls += 1
        sleep(0.01)
        return "shared-revision"

    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint", fingerprint)
    state = effect_runtime._RequestRuntimeRevision()

    with ThreadPoolExecutor(max_workers=4) as executor:
        revisions = list(executor.map(lambda _index: state.resolve(), range(8)))

    assert {revision.fingerprint for revision in revisions} == {
        "shared-revision"
    }
    assert calls == 1


def test_copied_contexts_share_one_concurrent_first_resolution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0
    calls_lock = Lock()
    ready = Barrier(2)

    def fingerprint() -> str:
        nonlocal calls
        with calls_lock:
            calls += 1
        sleep(0.01)
        return "shared-revision"

    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint", fingerprint)

    with effect_runtime.effect_runtime_request_scope():
        inherited = [copy_context(), copy_context()]

        def resolve(context_index: int) -> str:
            ready.wait()
            return inherited[context_index].run(
                effect_runtime._runtime_fingerprint_for_request
            )

        with ThreadPoolExecutor(max_workers=2) as executor:
            revisions = list(executor.map(resolve, range(2)))

    assert revisions == ["shared-revision", "shared-revision"]
    assert calls == 1


def test_joined_copied_context_keeps_revision_after_parent_exits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fingerprints = _install_fingerprint_counter(monkeypatch)
    joined = Event()
    parent_exited = Event()

    def resolve_after_parent_exit() -> tuple[str, str]:
        with effect_runtime.effect_runtime_request_scope():
            joined.set()
            assert parent_exited.wait(timeout=2)
            return (
                effect_runtime._runtime_fingerprint_for_request(),
                effect_runtime._runtime_fingerprint_for_request(),
            )

    with ThreadPoolExecutor(max_workers=1) as executor:
        with effect_runtime.effect_runtime_request_scope():
            inherited = copy_context()
            future = executor.submit(inherited.run, resolve_after_parent_exit)
            assert joined.wait(timeout=2)
        parent_exited.set()
        first, second = future.result(timeout=2)

    assert first == second == "revision-1"
    assert fingerprints == ["revision-1"]


def test_common_command_dispatch_defines_one_effect_runtime_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fingerprints = _install_fingerprint_counter(monkeypatch)
    observed: list[str] = []

    def run_command(
        _args: object,
        *,
        registry_path: Path,
        allow_missing_registry: bool,
        registry_was_configured: bool | None = None,
    ) -> int:
        assert registry_path == Path("registry.json")
        assert allow_missing_registry is False
        observed.append(effect_runtime._runtime_fingerprint_for_request())
        observed.append(effect_runtime._runtime_fingerprint_for_request())
        return 17

    monkeypatch.setattr(
        cli_runtime_module,
        "_dispatch_common_command",
        run_command,
    )

    assert cli_runtime_module.dispatch_common_command(
        object(),
        registry_path=Path("registry.json"),
        allow_missing_registry=False,
    ) == 17
    assert observed == ["revision-1", "revision-1"]
    assert fingerprints == ["revision-1"]


def test_long_running_full_cli_does_not_pin_a_revision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fingerprints = _install_fingerprint_counter(monkeypatch)

    def run_command(_argv: list[str]) -> int:
        effect_runtime._runtime_fingerprint_for_request()
        effect_runtime._runtime_fingerprint_for_request()
        return 0

    monkeypatch.setattr(cli_runtime_module, "_run_full_cli", run_command)

    assert cli_runtime_module.main(["serve-status"]) == 0
    assert fingerprints == ["revision-1", "revision-2"]


def test_collect_status_defines_one_programmatic_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fingerprints = _install_fingerprint_counter(monkeypatch)

    def collect(**_kwargs: object) -> dict[str, object]:
        return {
            "first": effect_runtime._runtime_fingerprint_for_request(),
            "second": effect_runtime._runtime_fingerprint_for_request(),
        }

    monkeypatch.setattr(status_module, "_collect_status_read_model", collect)

    payload = status_module.collect_status(
        registry_path=Path("registry.json"),
        runtime_root_override=None,
        limit=1,
    )

    assert payload == {"first": "revision-1", "second": "revision-1"}
    assert fingerprints == ["revision-1"]


def test_repeated_todo_lenses_share_only_exact_request_inputs(monkeypatch):
    calls = []

    def request(method, params, **kwargs):
        calls.append((method, params))
        return {"result": {"items": [{"text": params["text"]}]}}

    monkeypatch.setattr(effect_runtime, "effect_runtime_request", request)
    with effect_runtime.effect_runtime_request_scope():
        first = effect_runtime.effect_runtime_result("todo.context.page", {"text": "original"})
        first["items"][0]["text"] = "caller edit"
        assert effect_runtime.effect_runtime_result("todo.context.page", {"text": "original"}) == {
            "items": [{"text": "original"}]}
        assert effect_runtime.effect_runtime_result("todo.context.page", {"text": "revised"}) == {
            "items": [{"text": "revised"}]}
        # JSON equality must not use Python's bool/int equality or lose -0.0.
        for value in (True, 1, 1.0, 0.0, -0.0, 2**60, 2**60 + 1):
            effect_runtime.effect_runtime_result("todo.context.page", {"text": value})
    assert len(calls) == 9


def test_todo_reuse_ends_with_request_even_for_a_copied_context(monkeypatch):
    calls = []

    def request(method, params, **kwargs):
        calls.append(method)
        return {"result": {"observed": len(calls)}}

    monkeypatch.setattr(effect_runtime, "effect_runtime_request", request)
    with effect_runtime.effect_runtime_request_scope():
        first = effect_runtime.effect_runtime_result("todo.context.page", {})
        inherited = copy_context()
        assert inherited.run(effect_runtime.effect_runtime_result, "todo.context.page", {}) == first
    assert inherited.run(effect_runtime.effect_runtime_result, "todo.context.page", {}) != first
    with effect_runtime.effect_runtime_request_scope():
        assert effect_runtime.effect_runtime_result("todo.context.page", {}) != first
    assert len(calls) == 3


def test_authority_reads_settlement_and_failed_lenses_are_never_reused(monkeypatch):
    calls = []

    def request(method, params, **kwargs):
        calls.append(method)
        if method == "todo.context.page" and calls.count(method) == 1:
            raise effect_runtime.EffectRuntimeRejected("invalid fixture")
        return {"result": {"observed": len(calls)}}

    monkeypatch.setattr(effect_runtime, "effect_runtime_request", request)
    with effect_runtime.effect_runtime_request_scope():
        for method in ("coordination.local_authority.todo_snapshot", "quota.settlement.read", "quota.spend.commit"):
            assert effect_runtime.effect_runtime_result(method, {}) != effect_runtime.effect_runtime_result(method, {})
        with pytest.raises(effect_runtime.EffectRuntimeRejected):
            effect_runtime.effect_runtime_result("todo.context.page", {})
        assert effect_runtime.effect_runtime_result("todo.context.page", {}) == {"observed": 8}
        assert effect_runtime.effect_runtime_result("todo.context.page", {}) == {"observed": 8}
    assert len(calls) == 8


def test_todo_reuse_is_bounded_and_unscoped_calls_keep_original_behavior(monkeypatch):
    calls = []

    def request(method, params, **kwargs):
        calls.append(method)
        return {"result": {"text": "preserve all original output"}}

    monkeypatch.setattr(effect_runtime, "effect_runtime_request", request)
    monkeypatch.setattr(effect_runtime, "MAX_REQUEST_BYTES", 1)
    with effect_runtime.effect_runtime_request_scope():
        for _ in range(2):
            assert effect_runtime.effect_runtime_result("todo.context.page", {}) == {
                "text": "preserve all original output"}
    for _ in range(2):
        effect_runtime.effect_runtime_result("todo.context.page", {})
    assert len(calls) == 4


def test_pure_projection_methods_share_exact_inputs_without_cross_method_collisions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict[str, object]]] = []

    def request(method: str, params: dict[str, object], **kwargs: object) -> dict[str, object]:
        calls.append((method, dict(params)))
        return {"result": {"method": method, "echo": dict(params), "call": len(calls)}}

    monkeypatch.setattr(effect_runtime, "effect_runtime_request", request)
    pure_methods = (
        "agent.capability_gate.evaluate",
        "agents.scope.evaluate",
        "quota.delivery_workspace_causality.evaluate",
        "work_item.interaction_execution.project",
        "work_item.interaction_cli_channel.project",
    )
    with effect_runtime.effect_runtime_request_scope():
        for method in pure_methods:
            first = effect_runtime.effect_runtime_result(method, {"goal_id": "g1"})
            first["echo"]["goal_id"] = "mutated"
            second = effect_runtime.effect_runtime_result(method, {"goal_id": "g1"})
            assert second["method"] == method
            assert second["echo"] == {"goal_id": "g1"}
            assert second["call"] == first["call"]
        # Disk-backed capability memory must never be memoized as a pure projection.
        mem_first = effect_runtime.effect_runtime_result("agent.capability_memory", {"goal_id": "g1"})
        mem_second = effect_runtime.effect_runtime_result("agent.capability_memory", {"goal_id": "g1"})
        assert mem_first["call"] != mem_second["call"]

    assert len(calls) == len(pure_methods) + 2


def test_scan_runtime_source_snapshot_matches_walk_and_skips_pycache(tmp_path: Path) -> None:
    import os
    import stat

    real_root = effect_runtime._control_plane_root().resolve()
    reference: list[tuple[str, int, int, int]] = []
    for directory, child_directories, filenames in os.walk(real_root):
        child_directories[:] = [name for name in sorted(child_directories) if name not in {"__pycache__", "node_modules"}]
        relative_directory = os.path.relpath(directory, real_root)
        relative_prefix = "" if relative_directory == "." else relative_directory.replace(os.sep, "/") + "/"
        for filename in sorted(filenames):
            relative = relative_prefix + filename
            dot = filename.rfind(".")
            is_meter_module = filename.endswith(".js") and relative_prefix.startswith("meter_assets/cjs/")
            if (
                (dot <= 0 or filename[dot:] not in effect_runtime._RUNTIME_SOURCE_SUFFIXES)
                and relative not in effect_runtime._RUNTIME_SOURCE_PATHS
                and not is_meter_module
            ):
                continue
            metadata = (Path(directory) / filename).stat()
            if stat.S_ISREG(metadata.st_mode):
                reference.append((relative, metadata.st_mtime_ns, metadata.st_ctime_ns, metadata.st_size))
    assert effect_runtime._scan_runtime_source_snapshot(real_root) == tuple(sorted(reference))

    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "ignored.json").write_text("{}", encoding="utf-8")
    (tmp_path / "runtime").mkdir()
    (tmp_path / "runtime" / "private_permissions.py").write_text("pass\n", encoding="utf-8")
    (tmp_path / "ignored.py").write_text("pass\n", encoding="utf-8")
    linked_target = tmp_path / "outside.ts"
    linked_target.write_text("export const x = 1;\n", encoding="utf-8")
    outside_dir = tmp_path.parent / f"{tmp_path.name}-outside"
    outside_dir.mkdir()
    (outside_dir / "skipped.ts").write_text("export const y = 2;\n", encoding="utf-8")
    root = tmp_path / "pkg"
    root.mkdir()
    (root / "runtime").mkdir()
    (root / "__pycache__").mkdir()
    (root / "__pycache__" / "cached.json").write_text("{}", encoding="utf-8")
    (root / "node_modules").mkdir()
    (root / "node_modules" / "types.d.ts").write_text("export {};\n", encoding="utf-8")
    (root / "runtime" / "private_permissions.py").write_text("pass\n", encoding="utf-8")
    (root / "runtime" / "other.py").write_text("pass\n", encoding="utf-8")
    (root / "meter_assets" / "cjs").mkdir(parents=True)
    (root / "meter_assets" / "cjs" / "vendored.js").write_text("module.exports = {};\n", encoding="utf-8")
    (root / "ignored.js").write_text("module.exports = {};\n", encoding="utf-8")
    (root / "linked.ts").symlink_to(linked_target)
    (root / "linked_dir").symlink_to(outside_dir, target_is_directory=True)

    names = [relative for relative, *_meta in effect_runtime._scan_runtime_source_snapshot(root)]
    assert names == ["linked.ts", "meter_assets/cjs/vendored.js", "runtime/private_permissions.py"]


def test_scan_runtime_source_snapshot_preserves_path_is_file_error_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os

    root = tmp_path / "src"
    root.mkdir()
    blocked = root / "blocked.ts"
    blocked.write_text("export const blocked = true;\n", encoding="utf-8")

    # Simulate an entry whose DirEntry.stat raises OSError (for instance EACCES on
    # dereference), verifying delegation to Path.is_file() propagates PermissionError
    # just like pathlib on Python 3.11/3.12 instead of collapsing via os.path.isfile.
    class _FailingEntry:
        name = "blocked.ts"
        path = str(blocked)

        def is_dir(self, *, follow_symlinks: bool = True) -> bool:
            return False

        def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
            raise PermissionError(13, "Permission denied", self.path)

    class _FakeScandir:
        def __enter__(self) -> list[_FailingEntry]:
            return [_FailingEntry()]

        def __exit__(self, *args: object) -> None:
            return None

    original_is_file = Path.is_file

    def raise_permission(path: Path) -> bool:
        if path == blocked:
            raise PermissionError(13, "Permission denied", str(path))
        return original_is_file(path)

    monkeypatch.setattr(effect_runtime.os, "scandir", lambda _directory: _FakeScandir())
    monkeypatch.setattr(Path, "is_file", raise_permission)
    with pytest.raises(PermissionError):
        effect_runtime._scan_runtime_source_snapshot(root)
    monkeypatch.undo()

    if os.name != "nt" and getattr(os, "geteuid", lambda: 0)() != 0:
        outside = tmp_path / "restricted"
        outside.mkdir()
        target = outside / "target.ts"
        target.write_text("export const ok = 1;\n", encoding="utf-8")
        link_root = tmp_path / "pkg_perm"
        link_root.mkdir()
        link = link_root / "alias.ts"
        link.symlink_to(target)
        outside.chmod(0o000)
        try:
            try:
                expected_is_file = link.is_file()
            except PermissionError:
                with pytest.raises(PermissionError):
                    effect_runtime._scan_runtime_source_snapshot(link_root)
            else:
                expected = () if not expected_is_file else (
                    ("alias.ts", target.stat().st_mtime_ns, target.stat().st_ctime_ns, target.stat().st_size),
                )
                assert effect_runtime._scan_runtime_source_snapshot(link_root) == expected
        finally:
            outside.chmod(0o700)
        restored = effect_runtime._scan_runtime_source_snapshot(link_root)
        assert [relative for relative, *_meta in restored] == ["alias.ts"]
