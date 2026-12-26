"""Disposable pytest namespaces must not retain managed runtime processes."""
from __future__ import annotations

import ast
import errno
import hashlib
import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from managed_effect_runtime_fixture import (
    capture_disposable_effect_runtimes,
    stop_disposable_effect_runtimes,
)

from loopx.control_plane import effect_runtime


def test_capture_continues_after_a_runtime_directory_disappears(tmp_path, monkeypatch):
    disappearing = tmp_path / "retiring"
    removed = disappearing / "loopx-effect-runtime-gone" / "runtime-gone.json"
    retained = tmp_path / "remaining" / "loopx-effect-runtime-live" / "runtime-live.json"
    for locator in (removed, retained):
        locator.parent.mkdir(parents=True)
        locator.write_text("synthetic locator", encoding="utf-8")
    scandir = os.scandir
    removals = []

    def retire_before_scan(path):
        if isinstance(path, (str, bytes, os.PathLike)) and Path(path) == disappearing:
            if not removals:
                shutil.rmtree(disappearing)
                removals.append(disappearing)
        return scandir(path)

    monkeypatch.setattr(os, "scandir", retire_before_scan)
    captured = capture_disposable_effect_runtimes(tmp_path)
    assert removals == [disappearing]
    assert captured == [(retained, "synthetic locator")]
    assert retained.read_text(encoding="utf-8") == "synthetic locator"


def test_capture_preserves_unexpected_directory_read_errors(tmp_path, monkeypatch):
    scandir = os.scandir

    def unreadable(path):
        if isinstance(path, (str, bytes, os.PathLike)) and Path(path) == tmp_path:
            raise OSError(errno.EIO, "synthetic directory read failure")
        return scandir(path)

    with monkeypatch.context() as failing:
        failing.setattr(os, "scandir", unreadable)
        with pytest.raises(OSError, match="synthetic directory read failure"):
            capture_disposable_effect_runtimes(tmp_path)


@pytest.fixture
def nested_pytest_environment(tmp_path):
    repository = Path(__file__).resolve().parents[1]
    # The nested session's import-time leak census must not claim caller writes.
    home = tmp_path / "nested-home"
    home.mkdir()
    return {**os.environ, "HOME": str(home), "USERPROFILE": str(home), "PYTHONPATH": os.pathsep.join([
        str(repository / "tests"), str(repository),
    ])}


def test_pytest_reclaims_finished_cases_and_keeps_failed_phases(tmp_path, nested_pytest_environment):
    probe = tmp_path / "test_artifacts.py"
    evidence_file = tmp_path / "artifacts.json"
    probe.write_text(textwrap.dedent(f'''
        import json
        import os
        from pathlib import Path

        import pytest

        artifacts = {{}}

        @pytest.fixture
        def evidence(request, tmp_path, case_mktemp):
            paths = [tmp_path, case_mktemp("short"), Path(os.environ["HOME"])]
            for path in paths:
                (path / "witness").write_text(request.node.name)
            artifacts[request.node.name] = paths
            yield
            # Finalizers must run before per-case cleanup.
            assert all((path / "witness").exists() for path in paths)

        @pytest.fixture
        def broken_setup(evidence):
            pytest.fail("setup failed")

        @pytest.fixture
        def broken_teardown(evidence):
            yield
            pytest.fail("teardown failed")

        def test_success(evidence):
            pass

        def test_failed_setup(broken_setup):
            pass

        def test_failed_call(evidence):
            pytest.fail("call failed")

        def test_failed_teardown(broken_teardown):
            pass

        def test_observe():
            assert all(not path.exists() for path in artifacts.pop("test_success"))
            assert len(artifacts) == 3
            for name, paths in artifacts.items():
                assert all((path / "witness").read_text() == name for path in paths)
            Path({str(evidence_file)!r}).write_text(json.dumps({{
                name: [str(path) for path in paths] for name, paths in artifacts.items()
            }}))
    '''), encoding="utf-8")
    result = subprocess.run([
        sys.executable, "-m", "pytest", "-q", "-p", "conftest",
        "--basetemp", str(tmp_path / "cases"), str(probe),
    ], cwd=tmp_path, env=nested_pytest_environment, capture_output=True, text=True, timeout=60)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "1 failed, 3 passed, 2 errors" in result.stdout, result.stdout
    artifacts = json.loads(evidence_file.read_text(encoding="utf-8"))
    assert set(artifacts) == {"test_failed_setup", "test_failed_call", "test_failed_teardown"}
    for name, paths in artifacts.items():
        assert all((Path(path) / "witness").read_text() == name for path in paths)


def test_pytest_reclaims_read_only_trees_without_warning_errors(tmp_path, nested_pytest_environment):
    probe = tmp_path / "test_read_only_tree.py"
    evidence_file = tmp_path / "read-only.json"
    probe.write_text(textwrap.dedent(f'''
        import json
        import os
        from pathlib import Path

        import pytest

        @pytest.mark.filterwarnings("error")
        def test_read_only(tmp_path):
            read_only = tmp_path / "read-only"
            read_only.mkdir()
            target = read_only / "git-object"
            target.write_text("synthetic")
            os.chmod(target, 0o444)
            os.chmod(read_only, 0o555)
            Path({str(evidence_file)!r}).write_text(json.dumps({{
                "root": str(tmp_path), "target": str(target)
            }}))
    '''), encoding="utf-8")
    result = subprocess.run([
        sys.executable, "-m", "pytest", "-q", "-W", "error", "-p", "conftest",
        "--basetemp", str(tmp_path / "cases"), str(probe),
    ], cwd=tmp_path, env=nested_pytest_environment, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    evidence = json.loads(evidence_file.read_text(encoding="utf-8"))
    assert not Path(evidence["root"]).exists()
    assert not Path(evidence["target"]).exists()


@pytest.mark.parametrize("workers", [0, 2], ids=["serial", "xdist"])
def test_pytest_stops_before_fixtures_on_low_disk(tmp_path, nested_pytest_environment, workers):
    probe = tmp_path / "test_disk_guard.py"
    probe.write_text(textwrap.dedent("""
        def test_first():
            raise AssertionError("case must not start")

        def test_second():
            raise AssertionError("case must not start")
    """), encoding="utf-8")
    base = tmp_path / "low-space"
    parallel = []
    if workers:
        pytest.importorskip("xdist")
        parallel = ["-n", str(workers)]
    result = subprocess.run([
        sys.executable, "-m", "pytest", "-q", "-p", "conftest",
        "--basetemp", str(base), "--loopx-min-free-tmp-mib=1099511627776", *parallel, str(probe),
    ], cwd=tmp_path, env=nested_pytest_environment, capture_output=True, text=True, timeout=60)
    assert result.returncode == pytest.ExitCode.INTERRUPTED, result.stdout + result.stderr
    assert "LoopX pytest temporary storage is low" in result.stdout
    assert "case must not start" not in result.stdout
    assert not list(base.glob("**/effect-runtime*"))


@pytest.mark.parametrize("caller_floor", [None, 1536], ids=["smoke-default", "caller-floor"])
def test_pytest_facade_preserves_explicit_temp_floor(tmp_path, nested_pytest_environment, caller_floor):
    (tmp_path / "sitecustomize.py").write_text(
        "import shutil\n"
        "available = shutil.disk_usage('.')._replace(free=1024 * 1024 * 1024)\n"
        "shutil.disk_usage = lambda path: available\n",
        encoding="utf-8",
    )
    env = nested_pytest_environment.copy()
    env["PYTHONPATH"] = os.pathsep.join([str(tmp_path), env["PYTHONPATH"]])
    env.pop("PYTEST_ADDOPTS", None)
    if caller_floor is not None:
        env["PYTEST_ADDOPTS"] = f"--loopx-min-free-tmp-mib={caller_floor}"
    smoke = Path(__file__).resolve().parents[1] / "examples/canary/pytest-smoke-suite-facade-smoke.py"
    result = subprocess.run(
        [sys.executable, str(smoke)], env=env, capture_output=True, text=True, timeout=130,
    )
    output = result.stdout + result.stderr
    if caller_floor is None:
        assert result.returncode == 0, output
        assert "pytest-smoke-suite-facade-smoke ok" in output
    else:
        assert result.returncode != 0, output
        assert f"1024 MiB available, {caller_floor} MiB required" in output


@pytest.mark.parametrize("warm", [True, False], ids=["warm", "cold-read-only"])
def test_pytest_preserves_the_callers_tokenizer_cache(tmp_path, nested_pytest_environment, warm):
    pytest.importorskip("xdist")
    caller_temp = tmp_path / "caller-temp"
    caller_cache = caller_temp / "data-gym-cache"
    caller_cache.mkdir(parents=True)
    blob = "https://example.invalid/vocabulary"
    vocabulary = b"YQ== 0"
    if warm:
        # Some Windows users cannot create directory symlinks.
        try:
            (tmp_path / "cache-link-probe").symlink_to(caller_cache, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"Directory symlinks unavailable: {exc}")
        (caller_cache / hashlib.sha1(blob.encode()).hexdigest()).write_bytes(vocabulary)
    env = {**nested_pytest_environment, "TMPDIR": str(caller_temp)}
    env.pop("TIKTOKEN_CACHE_DIR", None)
    env.pop("DATA_GYM_CACHE_DIR", None)
    probe = tmp_path / "test_tokenizer_cache.py"
    probe.write_text(textwrap.dedent(f"""
        import os
        from pathlib import Path
        import tempfile

        from tiktoken import load
        from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime

        def test_cache_and_runtime_roots(monkeypatch, tmp_path_factory):
            runtime_root = Path(tempfile.gettempdir())
            assert runtime_root.parent == tmp_path_factory.getbasetemp()
            with monkeypatch.context() as scoped:
                probe_vocabulary(scoped)
            with managed_module_sqlite_runtime(tmp_path_factory, prefix="nested-") as nested:
                assert Path(tempfile.gettempdir()) == nested != runtime_root
                with monkeypatch.context() as scoped:
                    probe_vocabulary(scoped)
            assert Path(tempfile.gettempdir()) == runtime_root

        def probe_vocabulary(monkeypatch):
            blob = {blob!r}
            vocabulary = {vocabulary!r}

            source_reads = []
            def read_source(path):
                source_reads.append(path)
                return vocabulary
            monkeypatch.setattr(load, "read_file", read_source)

            cache_writes = []
            makedirs = os.makedirs
            def read_only_cache(path, *args, **kwargs):
                if Path(path).name == "data-gym-cache":
                    cache_writes.append(path)
                    raise PermissionError("cache is read-only")
                return makedirs(path, *args, **kwargs)
            monkeypatch.setattr(os, "makedirs", read_only_cache)

            ranks = load.load_tiktoken_bpe(blob, expected_hash={hashlib.sha256(vocabulary).hexdigest()!r})
            assert ranks == {{b"a": 0}}
            if {warm!r}:
                assert source_reads == cache_writes == []
            else:
                assert source_reads == [blob]
                assert len(cache_writes) == 1
            assert "TIKTOKEN_CACHE_DIR" not in os.environ
            assert "DATA_GYM_CACHE_DIR" not in os.environ
    """), encoding="utf-8")
    result = subprocess.run([
        sys.executable, "-m", "pytest", "-q", "-p", "conftest", "-n", "2", "--dist", "each",
        "--basetemp", str(tmp_path / "runtime-temp"), str(probe),
    ], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "2 passed" in result.stdout


def _has_exited(pid):
    if not effect_runtime._pid_is_alive(pid):
        return True
    if sys.platform == "linux":
        # A detached child's zombie has exited but can await the container
        # init's reap. kill(pid, 0) alone incorrectly calls it a live runtime.
        try:
            state = (Path("/proc") / str(pid) / "status").read_text(encoding="utf-8")
        except FileNotFoundError:
            return True
        return "\nState:\tZ" in "\n" + state
    return False


@pytest.mark.parametrize("failing", [False, True])
@pytest.mark.parametrize("retention", ["all", "none"])
def test_pytest_retires_source_and_copied_package_runtimes(
    tmp_path, failing, retention, nested_pytest_environment,
):
    repository = Path(__file__).resolve().parents[1]
    records = tmp_path / "runtimes.jsonl"
    probe = tmp_path / "test_disposable_namespace.py"
    child_script = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from loopx.control_plane import effect_runtime
effect_runtime.effect_runtime_result("runtime.ping", {})
locator = effect_runtime._runtime_info_path(effect_runtime._runtime_fingerprint())
print(json.dumps({"path": str(locator), "info": json.loads(locator.read_text(encoding="utf-8"))}))
"""
    probe.write_text(textwrap.dedent(f'''
        import json, os, shutil, subprocess, sys
        from pathlib import Path
        import pytest

        @pytest.mark.parametrize("copied", [False, True])
        def test_owned_runtime(tmp_path, copied):
            source = Path({str(repository)!r})
            if copied:
                receiver = tmp_path / "receiver"
                shutil.copytree(source / "loopx", receiver / "loopx",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
                source = receiver
            script = {child_script!r}
            environment = {{**os.environ, "TMPDIR": str(tmp_path), "TEMP": str(tmp_path),
                "TMP": str(tmp_path), "PYTHONPATH": str(source)}}
            child = subprocess.run([sys.executable, "-c", script, str(source)],
                cwd=tmp_path, env=environment, capture_output=True, text=True, timeout=60)
            assert child.returncode == 0, child.stdout + child.stderr
            with Path({str(records)!r}).open("a", encoding="utf-8") as stream:
                stream.write(child.stdout.strip() + "\\n")
            assert not {failing!r}, "fixture failure retained"
    '''), encoding="utf-8")
    observed = []
    try:
        result = subprocess.run([
            sys.executable, "-m", "pytest", "-q", "-p", "conftest",
            "-o", f"tmp_path_retention_policy={retention}", str(probe),
        ], cwd=tmp_path, env=nested_pytest_environment, capture_output=True, text=True, timeout=120)
        assert result.returncode == (1 if failing else 0), result.stdout + result.stderr
        if failing:
            assert "2 failed" in result.stdout and "fixture failure retained" in result.stdout
        observed = [json.loads(line) for line in records.read_text(encoding="utf-8").splitlines()]
        assert len(observed) == 2
        assert all(_has_exited(row["info"]["pid"]) for row in observed), (
            "pytest retained a source or copied-package runtime after its test namespace ended"
        )
    finally:
        # Keep the failing baseline bounded too; these exact locators came from
        # the two child fixtures above, never from a developer's runtime.
        if records.exists() and not observed:
            observed = [json.loads(line) for line in records.read_text(encoding="utf-8").splitlines()]
        for row in observed:
            effect_runtime._stop_effect_runtime(
                Path(row["path"]), row["info"], timeout=5, wait_for_process_exit=True,
            )


@pytest.mark.parametrize("writer_home", ["caller", "nested"])
def test_nested_pytest_attributes_default_route_writes_to_its_own_home(
    tmp_path, nested_pytest_environment, writer_home,
):
    home = Path(os.environ["HOME"] if writer_home == "caller" else nested_pytest_environment["HOME"])
    leaked_route = home / ".loopx"
    assert not leaked_route.exists()
    probe = tmp_path / "test_default_route_writer.py"
    probe.write_text(textwrap.dedent(f'''
        from pathlib import Path

        def test_writer():
            Path({str(leaked_route)!r}).mkdir()
    '''), encoding="utf-8")
    result = subprocess.run([
        sys.executable, "-m", "pytest", "-q", "-p", "conftest", str(probe),
    ], cwd=tmp_path, env=nested_pytest_environment, capture_output=True, text=True, timeout=120)
    owns_write = writer_home == "nested"
    assert result.returncode == (1 if owns_write else 0), result.stdout + result.stderr
    assert ("loopx default runtime route leak" in result.stdout) == owns_write


def test_cleanup_preserves_foreign_namespace_and_rejects_wrong_pid(tmp_path, monkeypatch):
    foreign = tmp_path / "foreign"
    owned = tmp_path / "owned"
    foreign.mkdir()
    owned.mkdir()
    with monkeypatch.context() as isolated:
        isolated.setattr(effect_runtime.tempfile, "tempdir", str(foreign))
        effect_runtime.effect_runtime_result("runtime.ping", {})
        locator = effect_runtime._runtime_info_path(effect_runtime._runtime_fingerprint())
        info = json.loads(locator.read_text(encoding="utf-8"))
        try:
            # A directory link must not turn an unrelated namespace into ours.
            (owned / locator.parent.name).symlink_to(locator.parent, target_is_directory=True)
            stop_disposable_effect_runtimes(owned)
            assert effect_runtime.effect_runtime_result("runtime.ping", {})["pid"] == info["pid"]
            (owned / locator.parent.name).unlink()
            forged = owned / locator.parent.name / locator.name
            forged.parent.mkdir()
            forged.write_text(json.dumps({**info, "pid": os.getpid()}), encoding="utf-8")
            stop_disposable_effect_runtimes(owned)
            assert effect_runtime.effect_runtime_result("runtime.ping", {})["pid"] == info["pid"]
            forged.write_text("not JSON", encoding="utf-8")
            stop_disposable_effect_runtimes(owned)
            forged.write_bytes(b"\xff")
            stop_disposable_effect_runtimes(owned)
            assert effect_runtime.effect_runtime_result("runtime.ping", {})["pid"] == info["pid"]
        finally:
            assert effect_runtime.restart_effect_runtime(wait_for_exit=True)["stopped"]


def test_cleanup_does_not_hide_an_unfinished_shutdown(tmp_path, monkeypatch):
    fingerprint = "a" * 64
    locator = tmp_path / "loopx-effect-runtime-fixture" / f"runtime-{fingerprint[:16]}.json"
    locator.parent.mkdir()
    locator.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(effect_runtime, "_read_info", lambda *_a, **_k: {
        "pid": 123, "fingerprint": fingerprint,
    })
    monkeypatch.setattr(effect_runtime, "_request_with_info", lambda *_a, **_k: {
        "result": {"ready": True, "pid": 123, "fingerprint": fingerprint,
                   "info_path": str(locator.resolve())},
    })
    monkeypatch.setattr(effect_runtime, "_stop_effect_runtime", lambda *_a, **_k: {"stopped": False})
    with pytest.raises(AssertionError, match="Disposable runtime did not exit"):
        stop_disposable_effect_runtimes(tmp_path)


@pytest.mark.parametrize("removed", [False, True])
def test_regular_locator_copy_cannot_authorize_foreign_runtime_shutdown(tmp_path, monkeypatch, removed):
    foreign, owned = tmp_path / "foreign", tmp_path / "owned"
    foreign.mkdir()
    owned.mkdir()
    with monkeypatch.context() as isolated:
        isolated.setattr(effect_runtime.tempfile, "tempdir", str(foreign))
        effect_runtime.effect_runtime_result("runtime.ping", {})
        locator = effect_runtime._runtime_info_path(effect_runtime._runtime_fingerprint())
        info = json.loads(locator.read_text(encoding="utf-8"))
        try:
            copied = owned / locator.parent.name / locator.name
            copied.parent.mkdir()
            # Even a claimed publication path in the untrusted JSON is not
            # proof of where the authenticated server originally published.
            copied.write_text(json.dumps({**info, "info_path": str(copied)}), encoding="utf-8")
            captured = capture_disposable_effect_runtimes(owned)
            assert len(captured) == 1 and not copied.is_symlink()
            if removed:
                copied.unlink()
                copied.parent.rmdir()
                owned.rmdir()
            stop_disposable_effect_runtimes(owned, captured if removed else None)
            # Do not use normal ping: it could restart a killed server and
            # obscure the original runtime's loss.
            response = effect_runtime._request_with_info(info, request_id="foreign-survives",
                method="runtime.ping", params={}, timeout=2)
            assert response["result"]["pid"] == info["pid"]
        finally:
            effect_runtime._stop_effect_runtime(locator, info, timeout=5, wait_for_process_exit=True)


_DEFAULT_ROUTE_ATTRS = frozenset({"DEFAULT_RUNTIME_ROOT", "LEGACY_RUNTIME_ROOT"})


def _rebound_default_route_attrs(node: ast.AST) -> set[str]:
    rebound: set[str] = set()
    for child in ast.walk(node):
        if not isinstance(child, ast.Call):
            continue
        func = child.func
        func_name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
        if func_name not in {"setattr", "object", "patch"}:
            continue
        for arg in child.args[:2]:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                tail = arg.value.rsplit(".", 1)[-1]
                if tail in _DEFAULT_ROUTE_ATTRS:
                    rebound.add(tail)
    return rebound


def _referenced_default_route_attrs(node: ast.AST) -> set[str]:
    referenced: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Attribute) and child.attr in _DEFAULT_ROUTE_ATTRS:
            referenced.add(child.attr)
        elif isinstance(child, ast.Name) and child.id in _DEFAULT_ROUTE_ATTRS:
            referenced.add(child.id)
    return referenced


def _is_pytest_fixture(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for decorator in node.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        name = target.attr if isinstance(target, ast.Attribute) else target.id if isinstance(target, ast.Name) else ""
        if name == "fixture":
            return True
    return False


def _unisolated_default_runtime_root_functions(source: str, *, filename: str) -> list[str]:
    """Find test/fixture functions referencing default runtime roots without isolating both."""
    tree = ast.parse(source, filename=filename)
    functions = [
        node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    isolated_fixtures = {
        node.name for node in functions
        if _is_pytest_fixture(node) and _rebound_default_route_attrs(node) == _DEFAULT_ROUTE_ATTRS
    }
    violations: list[str] = []
    for node in sorted(functions, key=lambda item: item.lineno):
        if not _referenced_default_route_attrs(node):
            continue
        rebound = _rebound_default_route_attrs(node)
        param_names = {arg.arg for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)}
        if rebound == _DEFAULT_ROUTE_ATTRS or (param_names & isolated_fixtures):
            continue
        violations.append(f"{filename}:{node.lineno}:{node.name}")
    return violations


def test_tests_referencing_default_runtime_roots_self_isolate():
    """Tests referencing default runtime roots must rebind both roots rather than relying on conftest."""
    synthetic_leak = textwrap.dedent('''
        from loopx import paths

        def test_unisolated_conflict_writer():
            for root in (paths.DEFAULT_RUNTIME_ROOT, paths.LEGACY_RUNTIME_ROOT):
                paths.global_registry_path(root).write_text('{"goals": []}')
    ''')
    assert _unisolated_default_runtime_root_functions(
        synthetic_leak, filename="synthetic_leak.py",
    ) == ["synthetic_leak.py:4:test_unisolated_conflict_writer"]

    synthetic_isolated = textwrap.dedent('''
        from loopx import paths

        def test_isolated_conflict_writer(tmp_path, monkeypatch):
            fake_home = tmp_path / "isolated-home"
            monkeypatch.setattr(paths, "DEFAULT_RUNTIME_ROOT", fake_home / ".loopx")
            monkeypatch.setattr(paths, "LEGACY_RUNTIME_ROOT", fake_home / ".codex" / "loopx")
            for root in (paths.DEFAULT_RUNTIME_ROOT, paths.LEGACY_RUNTIME_ROOT):
                paths.global_registry_path(root).write_text('{"goals": []}')
    ''')
    assert _unisolated_default_runtime_root_functions(
        synthetic_isolated, filename="synthetic_isolated.py",
    ) == []

    tests_root = Path(__file__).resolve().parent
    violations: list[str] = []
    for path in sorted(tests_root.rglob("*.py")):
        if path.name == "conftest.py":
            continue
        rel = path.relative_to(tests_root.parent).as_posix()
        violations.extend(
            _unisolated_default_runtime_root_functions(
                path.read_text(encoding="utf-8"), filename=rel,
            )
        )
    assert violations == []


def test_default_route_conflict_tests_preserve_live_home_without_conftest(tmp_path):
    """Default-route conflict tests must stay hermetic even when run with --noconftest."""
    _check_default_routes_without_conftest(tmp_path, (
        "tests/test_host_loop_activation.py"
        "::test_standalone_project_previews_use_their_declared_runtime_when_defaults_conflict",
        "tests/test_bootstrap_command_pack_platform.py"
        "::test_activation_uses_explicit_runtime_for_linked_project_discovery[bootstrap-command-pack---host-surface-antigravity-app]",
        "tests/control_plane/test_context_capture_registry_independence.py"
        "::test_explicit_capture_and_selected_details_ignore_conflicting_defaults[loopx.cli]",
        "tests/control_plane/test_progressive_context_entrypoints.py"
        "::test_antigravity_goal_reads_and_reuses_a_capture_without_hooks",
    ))


def test_scheduler_preserves_live_home_without_conftest(tmp_path):
    _check_default_routes_without_conftest(tmp_path, (
        "tests/control_plane/test_scheduler_context_observation.py"
        "::test_quota_uses_explicit_runtime_for_unbound_project",
        "tests/control_plane/test_scheduler_context_observation.py"
        "::test_legacy_default_global_registry_keeps_source_route_with_undeclared_runtime",
    ))


def _check_default_routes_without_conftest(tmp_path: Path, nodes: tuple[str, ...]) -> None:
    repository = Path(__file__).resolve().parents[1]
    canary_home = tmp_path / "canary-home"
    canary_tmp = tmp_path / "canary-tmp"
    canary_tmp.mkdir()
    live_registry = canary_home / ".loopx" / "registry.global.json"
    live_registry.parent.mkdir(parents=True)
    live_registry.write_text(
        json.dumps({"goals": [{"id": "live-operator-goal"}, {"id": "managed-agent-goal"}]}) + "\n",
        encoding="utf-8",
    )
    before_bytes = live_registry.read_bytes()
    before_mtime = live_registry.stat().st_mtime_ns

    env = {
        key: value for key, value in os.environ.items()
        if key not in {"LOOPX_REGISTRY", "LOOPX_RUNTIME_ROOT", "CODEX_HOME", "ANTIGRAVITY_CONVERSATION_ID"}
    }
    env.update({
        "HOME": str(canary_home),
        "USERPROFILE": str(canary_home),
        "TMPDIR": str(canary_tmp),
        "TEMP": str(canary_tmp),
        "TMP": str(canary_tmp),
        "LOOPX_USAGE_PING": "0",
        "PYTHONPATH": os.pathsep.join([
            str(repository),
            str(repository / "tests"),
            str(repository / "tests" / "control_plane"),
        ]),
    })
    result = subprocess.run(
        [
            sys.executable, "-m", "pytest", "-q", "--noconftest",
            "--basetemp", str(tmp_path / "pytest-basetemp"),
            *(str(repository / node) for node in nodes),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert live_registry.read_bytes() == before_bytes
    assert live_registry.stat().st_mtime_ns == before_mtime
    assert not (canary_home / ".codex" / "loopx").exists()


def test_conftest_restores_lazy_effect_runtime_bindings_without_clobbering_source_wrappers(
    tmp_path, nested_pytest_environment,
):
    probe = tmp_path / "test_lazy_effect_runtime_isolation.py"
    probe.write_text(textwrap.dedent('''
        import importlib
        import sys

        import pytest

        from loopx.control_plane import effect_runtime


        def test_monkeypatch_lazy_import_and_alias_even_on_failure(monkeypatch):
            sys.modules.pop("loopx.control_plane.todos.decision_scope", None)
            sys.modules.pop("loopx.control_plane.work_items.progress_observation", None)

            def leaked_stub(*_args, **_kwargs):
                raise AssertionError("stale test stub leaked across tests")

            monkeypatch.setattr(effect_runtime, "effect_runtime_result", leaked_stub)
            decision_scope = importlib.import_module("loopx.control_plane.todos.decision_scope")
            progress_observation = importlib.import_module(
                "loopx.control_plane.work_items.progress_observation"
            )
            assert decision_scope.effect_runtime_result is leaked_stub
            assert progress_observation._ts_progress_runtime is leaked_stub
            pytest.fail("intentional failure to verify teardown restoration")


        def test_context_monkeypatch_restores_before_teardown_still_repairs_lazy_binding(monkeypatch):
            sys.modules.pop("loopx.control_plane.todos.decision_scope", None)

            def context_stub(*_args, **_kwargs):
                raise AssertionError("context stub leaked across tests")

            with monkeypatch.context() as scoped:
                scoped.setattr(effect_runtime, "effect_runtime_result", context_stub)
                decision_scope = importlib.import_module("loopx.control_plane.todos.decision_scope")
                assert decision_scope.effect_runtime_result is context_stub


        def test_subsequent_test_sees_canonical_bindings_and_intact_source_wrappers():
            from loopx.control_plane.coordination import (
                authority_source_capture,
                local_authority_shadow_projection,
                runtime_shadow,
            )
            from loopx.control_plane.todos import decision_scope
            from loopx.control_plane.work_items import progress_observation

            assert decision_scope.effect_runtime_result is effect_runtime.effect_runtime_result
            assert progress_observation._ts_progress_runtime is effect_runtime.effect_runtime_result
            assert progress_observation.effect_runtime_result is effect_runtime.effect_runtime_result
            # Distinct loopx wrapper imports must never be overwritten.
            assert (
                authority_source_capture.effect_runtime_result
                is local_authority_shadow_projection.source_effect_runtime_result
            )
            assert (
                runtime_shadow.effect_runtime_result
                is local_authority_shadow_projection.source_effect_runtime_result
            )
    '''), encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable, "-m", "pytest", "-q", "-p", "conftest",
            "--basetemp", str(tmp_path / "cases"),
            str(probe),
        ],
        cwd=tmp_path,
        env=nested_pytest_environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    # Only the intentional first test fails; the next two must pass cleanly.
    assert result.returncode == 1, result.stdout + result.stderr
    assert "1 failed, 2 passed" in result.stdout, result.stdout + result.stderr
    assert "test_monkeypatch_lazy_import_and_alias_even_on_failure" in result.stdout
    assert "test_subsequent_test_sees_canonical_bindings_and_intact_source_wrappers" not in result.stdout.split("short test summary info")[-1]
