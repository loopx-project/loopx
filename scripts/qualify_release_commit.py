#!/usr/bin/env python3
"""Run exact-commit VerifyTree, pytest preflight and single-wave shard qualification."""

from __future__ import annotations

import argparse
import concurrent.futures
import fnmatch
import hashlib
import importlib.util
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple

REPO_ROOT = Path(__file__).resolve().parents[1]
if sys.path[0] != str(REPO_ROOT):
    sys.path.insert(0, str(REPO_ROOT))

# Ensure the checked-out source tree beats any foreign installed loopx package.
from loopx.control_plane.testing.release_commit_qualification import (  # noqa: E402
    EXACT_RELEASE_CHECK_RECEIPT_SCHEMA_VERSION,
    EXPECTED_RESULT_SCHEMA_BY_QUALIFICATION,
    collect_release_source_identity,
    release_input_delta,
    validate_release_verify_tree,
)
from loopx.control_plane.testing.release_metadata import (  # noqa: E402
    read_release_json,
    release_payload_digest as _canonical_sha256,
)
from loopx.file_lock import LockAcquireTimeoutError, exclusive_file_lock, write_bytes_atomic  # noqa: E402

PYTEST_SUMMARY_SCHEMA_VERSION = EXPECTED_RESULT_SCHEMA_BY_QUALIFICATION["pytest"]
_STRIPPED_ENV_PREFIXES = ("CODEX_", "LOOPX_", "ANTIGRAVITY_")
# Local options can deselect tests or strip assertions from imported helpers.
_PYTEST_EXCLUDED_ENV = ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTHONOPTIMIZE")
_MAX_DEFAULT_SHARDS = 12
_MAX_DARWIN_DEFAULT_SHARDS = 8
_MAX_SHARD_TEMP_BASE_DIR_LEN = 32
_PUBLIC_SAFETY_SURFACE_PREFIXES = (
    "loopx/public_safe_text.py",
    "loopx/chat.py",
    "packages/dsh-loopx-plugin/src/observer.ts",
    "packages/dsh-loopx-plugin/tests/observer.spec.ts",
)
_PUBLIC_SAFETY_TESTS = (
    "tests/capabilities/test_reliability_diagnostics_dsh_provider.py",
    "tests/control_plane/test_public_safe_local_path_owner.py",
    "tests/test_chat_path_redaction.py",
)


def default_pytest_parallelism(
    cpu_count: int | None = None,
    *,
    platform_name: str | None = None,
) -> int:
    """Size one wave. An explicit CPU count models a host without probing this one."""
    cpus = cpu_count if cpu_count is not None else (os.cpu_count() or 4)
    if cpus < 1:
        cpus = 1
    platform = (platform_name or sys.platform).lower()
    if platform == "darwin":
        limit = min(_MAX_DARWIN_DEFAULT_SHARDS, max(1, cpus // 2))
        if cpu_count is not None or limit == 1:
            return limit
        # The fastest CPU tier can be smaller than half the logical CPUs.
        # An absent or unusable topology hint keeps the existing ceiling.
        try:
            raw = subprocess.check_output(
                ["/usr/sbin/sysctl", "-n", "hw.perflevel0.physicalcpu"],
                stderr=subprocess.DEVNULL, timeout=1,
            ).strip()
            if raw.isdigit() and 0 < (cores := int(raw)) < limit:
                return cores
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
        return limit
    return max(1, min(_MAX_DEFAULT_SHARDS, round(cpus * 2 / 3)))


def _pytest_layout(shards: int | None, max_workers: int | None) -> tuple[int, int]:
    """Size automatic partitions for one wave. Explicit partitions can span waves."""
    if shards is not None and shards < 1:
        raise ValueError("--shards must be at least 1")
    if shards is not None:
        limit = default_pytest_parallelism() if max_workers is None else max(1, max_workers)
        return shards, min(shards, limit)
    wave = default_pytest_parallelism()
    if max_workers is not None:
        wave = min(wave, max(1, max_workers))
    return wave, wave


def _is_direct_test_path(rel_path: str) -> bool:
    name = Path(rel_path).name
    if not name.endswith(".py") or not (name.startswith("test_") or name.endswith("_test.py")):
        return False
    return rel_path.startswith(("tests/", "benchmark/", "packages/", "scripts/"))


def _load_pytest_norecursedirs(repo_root: Path) -> tuple[str, ...]:
    pyproject = repo_root / "pyproject.toml"
    if not pyproject.is_file():
        return ()
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return ()
    tool = data.get("tool")
    if not isinstance(tool, Mapping):
        return ()
    pytest_cfg = tool.get("pytest")
    if not isinstance(pytest_cfg, Mapping):
        return ()
    ini_options = pytest_cfg.get("ini_options")
    if not isinstance(ini_options, Mapping):
        return ()
    raw = ini_options.get("norecursedirs")
    if not isinstance(raw, list):
        return ()
    patterns: list[str] = []
    for item in raw:
        if isinstance(item, str):
            normalized = item.strip().replace("\\", "/").strip("/")
            if normalized:
                patterns.append(normalized)
    return tuple(patterns)


def _normalize_rel_path(raw: str) -> str:
    normalized = raw.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized.lstrip("/")


def _is_excluded_by_norecursedirs(rel_path: str, patterns: Sequence[str]) -> bool:
    normalized = _normalize_rel_path(rel_path).strip("/")
    if not normalized or not patterns:
        return False
    parts = Path(normalized).parent.parts
    if not parts:
        return False
    dir_path = "/".join(parts)
    for raw_pattern in patterns:
        pattern = raw_pattern.replace("\\", "/").strip("/")
        if not pattern:
            continue
        if "/" in pattern:
            if dir_path == pattern or dir_path.startswith(f"{pattern}/"):
                return True
        elif any(fnmatch.fnmatchcase(part, pattern) for part in parts):
            return True
    return False


def select_preflight_tests(
    changed_paths: Sequence[str],
    *,
    repo_root: Path,
) -> list[str]:
    """Map changed repository paths to existing high-signal pytest modules."""
    norecursedirs = _load_pytest_norecursedirs(repo_root)
    selected: list[str] = []
    seen: set[str] = set()

    def add(rel_path: str) -> None:
        normalized = _normalize_rel_path(rel_path)
        if normalized in seen or _is_excluded_by_norecursedirs(normalized, norecursedirs):
            return
        if (repo_root / normalized).is_file():
            seen.add(normalized)
            selected.append(normalized)

    for raw in changed_paths:
        rel = _normalize_rel_path(raw)
        if not rel:
            continue
        if _is_direct_test_path(rel):
            if _is_excluded_by_norecursedirs(rel, norecursedirs):
                continue
            add(rel)
        if any(rel.startswith(prefix) for prefix in _PUBLIC_SAFETY_SURFACE_PREFIXES):
            for test_path in _PUBLIC_SAFETY_TESTS:
                add(test_path)
        if rel.startswith("loopx/cli_commands/turn"):
            add("tests/test_loopx_turn_driver.py")
        if rel.startswith("loopx/extensions/lark/"):
            add("tests/extensions/test_lark_realtime_dispatch.py")
            add("tests/test_chat_startup_isolation.py")
        if rel == "loopx/registry.py":
            add("tests/test_registry_git_probe.py")
        if rel in {
            "scripts/qualify_release_commit.py",
            "scripts/ci/release_pytest.py",
            "scripts/qualify-doubao-model-behavior-live.py",
            "loopx/control_plane/testing/release_commit_qualification.py",
            "loopx/control_plane/testing/release_evaluation_gate.py",
        } or rel.startswith("docs/product/releases/evaluations/"):
            add("tests/control_plane/test_release_commit_qualification.py")
            add("tests/control_plane/test_release_evaluation_gate.py")
            add("tests/control_plane/test_actual_default_model_behavior_live.py")
        if rel == "pyproject.toml":
            add("tests/test_python_ci_workflow.py")
        if rel.startswith("packages/dsh-loopx-plugin/") or rel in {
            ".github/workflows/dsh-plugin.yml",
            ".github/workflows/dsh-plugin-publish.yml",
        }:
            add("tests/test_dsh_plugin_publish_workflow.py")
        if rel.startswith(("scripts/desktop_", ".github/workflows/desktop-")):
            add("tests/desktop/test_desktop_signing_workflow.py")
            add("tests/desktop/test_update_feed.py")
        if rel in {
            "scripts/release_multi_surface_preflight.py",
            "docs/product/release-readiness.md",
        }:
            add("tests/control_plane/test_release_multi_surface_preflight.py")
        if rel.endswith(".py") and rel.startswith(("loopx/", "scripts/")):
            stem = Path(rel).stem
            if stem != "__init__" and len(stem) >= 4:
                for directory in (
                    "tests",
                    "tests/control_plane",
                    "tests/capabilities",
                    "tests/extensions",
                    "tests/cli_commands",
                ):
                    add(f"{directory}/test_{stem}.py")
    return selected


def git_changed_paths_since(repo_root: Path, git_ref: str) -> list[str]:
    completed = subprocess.run(
        ["git", "-C", str(repo_root), "diff", "--name-only", f"{git_ref}..HEAD"],
        check=True,
        capture_output=True,
        text=True,
    )
    return [line.strip() for line in completed.stdout.splitlines() if line.strip()]


def _load_runtime_stopper(repo_root: Path) -> Any:
    helper = repo_root / "tests" / "managed_effect_runtime_fixture.py"
    if not helper.is_file():
        return None
    repo_text = str(repo_root)
    if sys.path[0] != repo_text:
        sys.path.insert(0, repo_text)
    spec = importlib.util.spec_from_file_location("_qualify_runtime_cleanup", helper)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return getattr(module, "stop_disposable_effect_runtimes", None)


def _is_link_or_junction(path: Path | str) -> bool:
    is_junction = getattr(os.path, "isjunction", None)
    return os.path.islink(path) or bool(is_junction and is_junction(path))


def _make_owned_tree_removable(root: Path) -> None:
    """Restore owner access inside a script-owned tree without following links."""
    user_access = stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR
    root_stat = os.lstat(root)
    if not stat.S_ISDIR(root_stat.st_mode):
        return
    os.chmod(root, stat.S_IMODE(root_stat.st_mode) | user_access)
    for directory, subdirectories, files in os.walk(root, topdown=True, followlinks=False):
        subdirectories[:] = [
            name
            for name in subdirectories
            if not _is_link_or_junction(os.path.join(directory, name))
        ]
        for name in [directory, *(os.path.join(directory, item) for item in subdirectories)]:
            try:
                status = os.lstat(name)
                if stat.S_ISDIR(status.st_mode):
                    os.chmod(name, stat.S_IMODE(status.st_mode) | user_access)
            except FileNotFoundError:
                continue
        for name in files:
            target = os.path.join(directory, name)
            if _is_link_or_junction(target):
                continue
            try:
                status = os.lstat(target)
                # A hard link shares attributes with an entry outside this tree.
                if stat.S_ISREG(status.st_mode) and status.st_nlink == 1:
                    os.chmod(target, stat.S_IMODE(status.st_mode) | stat.S_IWUSR)
            except FileNotFoundError:
                continue


def _remove_tree_tolerant(root: Path) -> None:
    try:
        if _is_link_or_junction(root):
            root.unlink()
            return
        if not root.exists():
            return
        try:
            shutil.rmtree(root)
        except OSError:
            _make_owned_tree_removable(root)
            shutil.rmtree(root)
    except FileNotFoundError:
        return


def _shard_temp_base_dir(
    *,
    os_name: str | None = None,
    env: Mapping[str, str] | None = None,
    default_tempdir: str | None = None,
    short_base: Path = Path("/tmp"),
) -> str | None:
    """Prefer /tmp on POSIX when the default temp root is long (e.g. macOS /var/folders)."""
    effective_os = os.name if os_name is None else os_name
    if effective_os != "posix":
        return None
    effective_env = os.environ if env is None else env
    explicit_tmpdir = effective_env.get("TMPDIR")
    if explicit_tmpdir and len(explicit_tmpdir) <= _MAX_SHARD_TEMP_BASE_DIR_LEN:
        return None
    effective_default = tempfile.gettempdir() if default_tempdir is None else default_tempdir
    if (
        len(effective_default) > _MAX_SHARD_TEMP_BASE_DIR_LEN
        and short_base.is_dir()
        and os.access(short_base, os.W_OK | os.X_OK)
    ):
        return str(short_base)
    return None


def _isolated_env(
    root: Path,
    *,
    repo_root: Path,
    tool_path: str,
) -> dict[str, str]:
    home = root / "home"
    tmp = root / "tmp"
    hypothesis_dir = root / "hypothesis"
    for directory in (
        home,
        home / "config",
        home / "cache",
        home / "data",
        home / "state",
        home / ".codex",
        tmp,
        root / "pytest-cache",
        hypothesis_dir,
    ):
        directory.mkdir(parents=True, exist_ok=True)
    gitconfig = root / "gitconfig"
    gitconfig.write_text(
        "[user]\n name = LoopX Release\n email = 337587101+loopx-agent@users.noreply.github.com\n",
        encoding="utf-8",
    )
    env = {
        key: value
        for key, value in os.environ.items()
        if key != "PYTHONHOME"
        and key not in _PYTEST_EXCLUDED_ENV
        and not key.startswith(_STRIPPED_ENV_PREFIXES)
    }
    env.update(
        {
            "PATH": tool_path,
            "PYTHONPATH": str(repo_root),
            "HOME": str(home),
            "USERPROFILE": str(home),
            "TMPDIR": str(tmp),
            "TMP": str(tmp),
            "TEMP": str(tmp),
            "XDG_CONFIG_HOME": str(home / "config"),
            "XDG_CACHE_HOME": str(home / "cache"),
            "XDG_DATA_HOME": str(home / "data"),
            "XDG_STATE_HOME": str(home / "state"),
            "CODEX_HOME": str(home / ".codex"),
            "GIT_CONFIG_GLOBAL": str(gitconfig),
            "GIT_CONFIG_NOSYSTEM": "1",
            "LOOPX_USAGE_PING": "0",
            "HYPOTHESIS_STORAGE_DIRECTORY": str(hypothesis_dir),
        }
    )
    if "TIKTOKEN_CACHE_DIR" not in env and "DATA_GYM_CACHE_DIR" not in env:
        # Isolated workers lose the caller's implicit tokenizer cache. Seed only
        # the pinned public vocabulary, keeping all subsequent writes local.
        from loopx.control_plane.turn_driver.tiktoken_bundled_cache import (
            DEFAULT_TOKENIZER_ENCODING, read_verified_tiktoken_cache, tiktoken_cache_filename,
        )

        for source in (Path.home() / ".cache" / "tiktoken", Path(tempfile.gettempdir()) / "data-gym-cache"):
            data = read_verified_tiktoken_cache(source)
            if data is not None:
                cache = tmp / "data-gym-cache"
                cache.mkdir(mode=0o700)
                (cache / tiktoken_cache_filename(DEFAULT_TOKENIZER_ENCODING)).write_bytes(data)
                break
    if env.get("NODE_DISABLE_COMPILE_CACHE") != "1" and not env.get("NODE_V8_COVERAGE"):
        node_compile_cache = root / "node-compile-cache"
        node_compile_cache.mkdir(parents=True, exist_ok=True)
        os.chmod(node_compile_cache, 0o700)
        env["NODE_COMPILE_CACHE"] = str(node_compile_cache)
    else:
        env.pop("NODE_COMPILE_CACHE", None)
    return env


_SIG_DFL_EXEC_TRAMPOLINE = (
    "import os, signal, sys; "
    "signal.signal(signal.SIGINT, signal.SIG_DFL); "
    "os.execv(sys.executable, [sys.executable, *sys.argv[1:]])"
)


def _command_with_default_sigint(
    cmd: Sequence[str],
    *,
    sigint_handler: Any | None = None,
    os_name: str | None = None,
) -> list[str]:
    """Restore SIGINT=SIG_DFL in POSIX Python children when launched under SIG_IGN.

    Background shells commonly ignore SIGINT, which child processes inherit across
    exec and which causes SIGINT-sensitive tests to hang until timeout. Using an
    inline exec trampoline avoids preexec_fn inside ThreadPoolExecutor and leaves
    interactive runs completely unchanged.
    """
    argv = [str(part) for part in cmd]
    if not argv:
        return argv
    effective_os = os.name if os_name is None else os_name
    if effective_os != "posix":
        return argv
    handler = signal.getsignal(signal.SIGINT) if sigint_handler is None else sigint_handler
    if handler != signal.SIG_IGN:
        return argv
    return [argv[0], "-c", _SIG_DFL_EXEC_TRAMPOLINE, *argv[1:]]


def _split_inputs(
    repo_root: Path, durations_path: Path | None, *, store_durations: bool,
) -> tuple[str, bytes | None]:
    """Freeze pytest-split's seed before any worker can observe a cache refresh."""
    if durations_path is None or not durations_path.is_file():
        # Recording starts without timings unless explicitly seeded.
        durations_path = repo_root / ".test_durations"
        if store_durations or not durations_path.is_file():
            return "duration_based_chunks", None
    # Contiguous chunks can leave a group empty when slow tests come last.
    return "least_duration", durations_path.read_bytes()


def _workbench_pytest_inputs(repo_root: Path) -> str:
    """Include ignored build outputs and prerequisites used by Workbench CLI tests."""
    from loopx.cli_commands.workbench_build import digest

    app = repo_root / "apps/workbench"
    oar = repo_root / "node_modules/@botiverse/oar"
    inputs = (
        app / "packages/daemon/dist",
        app / "packages/web/dist",
        app / "node_modules/.bin/tsc",
        oar / "package.json",
        oar / "dist",
    )
    # A clean Git tree can have no build, a daemon-only build, or a full build.
    # npm launchers can be links. Bind their contents as well as availability.
    present = []
    missing = {}
    for path in inputs:
        if path.exists():
            present.append(path.resolve(strict=True))
            continue
        # A build can appear during pytest and disappear before verification
        # or restart. Track the directory entry without hashing its siblings.
        try:
            parent = path.parent.stat()
        except FileNotFoundError:
            continue
        missing[path.relative_to(repo_root).as_posix()] = (
            parent.st_dev, parent.st_ino, parent.st_mtime_ns, parent.st_ctime_ns,
        )
    return _canonical_sha256({
        "present": digest(repo_root, present, include_file_identity=True),
        "missing": missing,
    })


def shard_selection_fingerprint(
    *,
    repo_root: Path,
    python_bin: Path,
    tool_path: str,
    shards: int,
    split_algorithm: str | None,
    seed: bytes | None,
    extra_pytest_args: Sequence[str],
) -> str:
    """Bind resume to the worker command, search path and frozen partition inputs."""
    from scripts.qualify_release_verify_tree import release_toolchain

    return _canonical_sha256(
        {
            # Keep the launch path: different virtualenvs can symlink the same interpreter.
            "python": str(python_bin),
            "workbench": _workbench_pytest_inputs(repo_root),
            "toolchain": release_toolchain(tool_path, [
                Path(__file__), REPO_ROOT / "scripts/ci/release_pytest.py",
            ]),
            "path": tool_path,
            "shards": shards,
            "split_algorithm": split_algorithm,
            "durations_sha256": hashlib.sha256(seed).hexdigest() if seed is not None else None,
            "extra_pytest_args": list(extra_pytest_args),
            # Invalidate shards run before the current isolation rules.
            "collection_hook": "pytest_itemcollected",
            "excluded_pytest_env": _PYTEST_EXCLUDED_ENV,
            "plugin_autoload_disabled": bool(os.environ.get("PYTEST_DISABLE_PLUGIN_AUTOLOAD")),
        }
    )


class _JUnitReport(NamedTuple):
    sha256: str
    counts: dict[str, int]
    cases_sha256: str


def _junit_report(
    path: Path, *, publish_to: Path | None = None,
) -> _JUnitReport | None:
    """Hash and count the same pytest report, including skip-only shards."""
    try:
        raw = path.read_bytes()
        root = ET.fromstring(raw)
        cases: list[tuple[str, str, bool]] = []
        passed = failed = skipped = 0
        # Include the root and its descendants regardless of the optional wrapper.
        for suite in root.iter("testsuite"):
            tests, failures, errors, skips = (
                int(suite.attrib[key]) for key in ("tests", "failures", "errors", "skipped")
            )
            records = suite.findall("testcase")
            if tests < failures + errors + skips or tests != len(records):
                return None
            # Count direct outcome elements while collecting case identities.
            # Keep duplicate names and skip outcomes, ignoring order and timings.
            seen_failures = seen_errors = seen_skips = 0
            for case in records:
                is_skipped = False
                for child in case:
                    if child.tag == "failure":
                        seen_failures += 1
                    elif child.tag == "error":
                        seen_errors += 1
                    elif child.tag == "skipped":
                        seen_skips += 1
                        is_skipped = True
                cases.append((case.get("classname", ""), case.get("name", ""), is_skipped))
            if (seen_failures, seen_errors, seen_skips) != (failures, errors, skips):
                return None
            passed += tests - failures - errors - skips
            failed += failures + errors
            skipped += skips
    except (OSError, ET.ParseError, ValueError, LookupError):
        return None
    if not (passed or failed or skipped):
        return None
    if publish_to is not None:
        write_bytes_atomic(publish_to, raw)
    counts = {
        "passed_count": passed, "failed_count": failed, "skipped_count": skipped,
    }
    return _JUnitReport(
        hashlib.sha256(raw).hexdigest(), counts, hashlib.sha256(json.dumps(sorted(cases)).encode()).hexdigest(),
    )


def _with_junit(row: dict[str, Any], report: _JUnitReport | None) -> dict[str, Any]:
    # Counts and case identities are reconstructed from XML on every resume.
    return {
        **row, "counts": report.counts if report else {},
        "junit_cases_sha256": report.cases_sha256 if report else None,
    }


def _reusable_shard(
    summary_path: Path,
    xml_path: Path,
    *,
    expected_source: Mapping[str, Any],
    group: int,
    groups: int,
    selection_fingerprint: str,
) -> dict[str, Any] | None:
    """A group and its JUnit output must come from the same successful run."""
    try:
        data = read_release_json(summary_path)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or expected_source.get("git_dirty") is not False:
        return None
    for key, expected in (("exit_code", 0), ("group", group), ("groups", groups)):
        if type(data.get(key)) is not int or data[key] != expected:
            return None
    if data.get("selection_fingerprint") != selection_fingerprint or data.get("operator_state_used") is not False:
        return None
    for key in ("source", "current_source"):
        source = data.get(key)
        # Dict equality alone accepts numeric zero in place of JSON false.
        if not isinstance(source, dict) or source.get("git_dirty") is not False or source != expected_source:
            return None
    report = _junit_report(xml_path)
    if not report or report.sha256 != data.get("junit_sha256") or report.counts["failed_count"]:
        return None
    row = _with_junit({**data, "resumed": True}, report)
    return row if _valid_partition(row) else None


def _partition_matches_junit(
    part: Mapping[str, Any], counts: Mapping[str, int], cases_sha256: str,
) -> bool:
    """Each completed item contributes one parent case, even with successful subtests."""
    if not isinstance(part.get("completed"), list):
        return False
    collected, skipped = part.get("collection_skips"), part.get("item_skips")
    return (
        part.get("cases_sha256") == cases_sha256
        and type(collected) is int and collected >= 0
        and type(skipped) is int and 0 <= skipped <= len(part["completed"])
        and counts.get("skipped_count") == collected + skipped
        and counts.get("passed_count") == len(part["completed"]) - skipped
    )


def _valid_partition(row: Mapping[str, Any]) -> bool:
    part = row.get("partition")
    if not isinstance(part, dict) or not _partition_matches_junit(
        part, row["counts"], row["junit_cases_sha256"],
    ):
        return False
    size, completed = part.get("size"), part["completed"]
    return (
        type(size) is int and size > 0
        and isinstance(part.get("collection_sha256"), str)
        and re.fullmatch("[0-9a-f]{64}", part["collection_sha256"]) is not None
        and bool(completed)
        and all(type(i) is int and 0 <= i < size for i in completed)
        and row.get("partition_digest") == _canonical_sha256([row["junit_sha256"], part])
    )


def _complete_partition(results: list[dict[str, Any]]) -> bool:
    # Matching totals alone can hide a duplicate in place of a missing test.
    if not all(_valid_partition(row) for row in results):
        return False
    parts = [row["partition"] for row in results]
    if len({(part["collection_sha256"], part["size"]) for part in parts}) != 1:
        return False
    completed = [i for part in parts for i in part["completed"]]
    size: int = parts[0]["size"]
    return len(completed) == len(set(completed)) == size


def _reduce_shards(output_dir: Path, results: list[dict[str, Any]]) -> tuple[dict[str, int], bool]:
    counts = {"passed_count": 0, "failed_count": 0, "skipped_count": 0}
    ok = True
    for row in results:
        # Another attempt may have replaced the report while slower shards ran.
        xml = output_dir / f"pytest-shard-{row['group']}.xml"
        try:
            digest = hashlib.sha256(xml.read_bytes()).hexdigest()
        except OSError:
            ok = False
            continue
        if digest != row["junit_sha256"]:
            ok = False
            continue
        for key in counts:
            counts[key] += row["counts"][key]
        ok = ok and row["exit_code"] == 0
    return counts, ok and counts["failed_count"] == 0


def _require_clean_source(repo_root: Path) -> dict[str, Any]:
    source = collect_release_source_identity(repo_root)
    if source["git_dirty"]:
        raise RuntimeError("clean candidate checkout required (git_dirty must be false)")
    return source


def _packages_chat_bundle(repo_root: Path) -> bool:
    # Use the candidate's distribution inputs. Neither generated assets nor
    # the verifier itself are reliable indicators when a checkout is incomplete.
    with (repo_root / "pyproject.toml").open("rb") as stream:
        tool = tomllib.load(stream).get("tool", {})
    packages = tool.get("setuptools", {}).get("package-data", {})
    return any(pattern.startswith("web/chat/") for pattern in packages.get("loopx", ()))


def _ensure_chat_bundle(
    *,
    repo_root: Path,
    python_bin: Path,
    allow_build: bool,
    tool_path: str,
) -> None:
    """Check source assets before the wave. Only explicit repair may install dependencies."""
    script_path = repo_root / "scripts" / "chat_bundle.py"
    if not script_path.is_file():
        raise RuntimeError(f"chat bundle script not found: {script_path}")
    env = dict(os.environ)
    env["PATH"] = tool_path

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(python_bin), str(script_path), *args],
            cwd=repo_root, env=env, capture_output=True, text=True, check=False,
        )

    verified = run("verify", "--source")
    if verified.returncode == 0:
        return
    if not allow_build:
        raise RuntimeError(
            f"chat_bundle.py verify --source failed (exit {verified.returncode}). "
            "Check the candidate assets or retry with --ensure-chat-bundle to install and rebuild. "
            f"{(verified.stderr or verified.stdout).strip()}"
        )
    built = run("build", "--install")
    if built.returncode != 0:
        raise RuntimeError(
            f"chat_bundle.py build --install failed (exit {built.returncode}): "
            f"{(built.stderr or built.stdout).strip()}"
        )
    verified = run("verify", "--source")
    if verified.returncode != 0:
        raise RuntimeError(
            f"chat_bundle.py verify --source failed after build (exit {verified.returncode}): "
            f"{(verified.stderr or verified.stdout).strip()}"
        )


class _PytestNamespace:
    """Keep failed attempts for diagnosis unless the caller opts out."""

    def __init__(self, prefix: str, *, keep_failed: bool) -> None:
        self.root = Path(tempfile.mkdtemp(prefix=prefix, dir=_shard_temp_base_dir())).resolve()
        self.remove = not keep_failed

    def command(self, python_bin: Path) -> list[str]:
        # Keep the candidate first on PYTHONPATH, never the helper directory.
        return [
            str(python_bin), "-P", str(REPO_ROOT / "scripts/ci/release_pytest.py"),
            str(self.root / "partition.json"), "-q",
            "-o", "tmp_path_retention_policy=failed",
            "-o", f"cache_dir={self.root / 'pytest-cache'}",
        ]

    def partition_evidence(self, report: _JUnitReport | None, exit_code: int) -> dict[str, Any]:
        evidence: dict[str, Any] = {"junit_sha256": report.sha256 if report else None}
        if exit_code == 0:
            try:
                partition = read_release_json(self.root / "partition.json")
            except (OSError, ValueError):
                return evidence  # Missing partition fails validation and prevents reuse.
            evidence["partition"] = partition
            evidence["partition_digest"] = _canonical_sha256([evidence["junit_sha256"], partition])
        return evidence

    def shutdown(self, runtime_stopper: Any) -> None:
        if runtime_stopper is not None:
            try:
                runtime_stopper(self.root)
            except BaseException:
                # A runtime whose shutdown failed may still need its files.
                self.remove = False
                raise

    def __enter__(self) -> _PytestNamespace:
        return self

    def __exit__(self, *exc: object) -> None:
        if self.remove:
            _remove_tree_tolerant(self.root)


def run_preflight(
    *,
    repo_root: Path,
    output_dir: Path,
    python_bin: Path,
    tool_path: str,
    git_ref: str,
    runtime_stopper: Any,
    keep_failed_namespaces: bool = True,
) -> dict[str, Any]:
    summary = output_dir / "preflight-summary.json"
    summary.unlink(missing_ok=True)
    published = output_dir / "preflight.xml"
    published.unlink(missing_ok=True)
    changed = git_changed_paths_since(repo_root, git_ref)
    selected = select_preflight_tests(changed, repo_root=repo_root)
    receipt: dict[str, Any] = {
        "git_ref": git_ref,
        "changed_file_count": len(changed),
        "selected_tests": selected,
        "exit_code": 0,
        "wall_seconds": 0.0,
    }
    if not selected:
        summary.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
        return receipt
    with _PytestNamespace("lxq-preflight-", keep_failed=keep_failed_namespaces) as attempt:
        root = attempt.root
        env = _isolated_env(root, repo_root=repo_root, tool_path=tool_path)
        cmd = attempt.command(python_bin)
        cmd.extend(["--junitxml=" + str(root / "report.xml"), *selected])
        start = time.perf_counter()
        try:
            with (output_dir / "preflight.log").open("w", encoding="utf-8") as stream:
                result = subprocess.run(
                    _command_with_default_sigint(cmd),
                    cwd=repo_root, env=env, stdout=stream, stderr=subprocess.STDOUT, check=False
                )
        finally:
            attempt.shutdown(runtime_stopper)
        report = _junit_report(root / "report.xml", publish_to=published)
        exit_code = result.returncode
        if exit_code == 0 and (report is None or report.counts["failed_count"]):
            reason = "is missing or invalid" if report is None else "contains failures or errors"
            print(f"Release preflight JUnit report {reason}. See preflight.log.", file=sys.stderr)
            exit_code = 1
        if exit_code == 0:
            evidence = attempt.partition_evidence(report, exit_code)
            if _complete_partition([_with_junit(evidence, report)]):
                attempt.remove = True
            else:
                print(
                    "Release preflight partition is incomplete or disagrees with JUnit. See preflight.log.",
                    file=sys.stderr,
                )
                exit_code = 1
        receipt["wall_seconds"] = time.perf_counter() - start
        receipt["exit_code"] = exit_code
    summary.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return receipt


def _affected_test_modules(
    repo_root: Path, commit: str, changed: frozenset[str], collected: set[str],
) -> frozenset[str] | None:
    """Expand a test-only delta through possible Python consumers in the frozen tree."""
    affected = pending = changed
    while pending:
        # Test modules export helpers, including via local imports and re-exports.
        # Literal references can only exclude reuse. A consumer without a known
        # test ordinal (e.g. conftest.py) invalidates the whole prior partition.
        if not pending <= collected:
            return None
        names = {Path(path).stem for path in pending}
        try:
            result = subprocess.run(
                ["git", "grep", "-a", "-l", "-z", "-w", "-F", "-f", "-", commit, "--", "*.py"],
                cwd=repo_root, input="\n".join(sorted(names)).encode(), capture_output=True,
            )
        except OSError:
            return None
        if result.stderr or result.returncode not in (0, 1):
            return None
        pending = frozenset(
            os.fsdecode(path).removeprefix(commit + ":")
            for path in result.stdout.split(b"\0") if path
        ) - affected
        affected |= pending
    return affected


def _ancestor_shards(
    *, output_dir: Path, repo_root: Path, source: Mapping[str, Any], shards: int,
    selection_fingerprint: str, python_bin: Path, tool_path: str, runtime_stopper: Any,
) -> dict[int, tuple[dict[str, Any], str]]:
    """Keep original provenance. Recollect once to locate affected test ordinals."""
    reusable: dict[int, tuple[dict[str, Any], str]] = {}
    changes: dict[str, frozenset[str] | None] = {}
    impacts: dict[frozenset[str], frozenset[str] | None] = {}
    collection = None
    for group in range(1, shards + 1):
        try:
            row = read_release_json(output_dir / f"pytest-shard-{group}-process-summary.json")
        except (OSError, ValueError):
            continue
        if (not isinstance(row, dict) or row.get("selection_fingerprint") != selection_fingerprint
                or row.get("exit_code") != 0 or row.get("groups") != shards):
            continue
        prior = row.get("source")
        if not isinstance(prior, dict) or prior == source:
            continue
        key = _canonical_sha256(prior)
        if key not in changes:
            changes[key] = release_input_delta(repo_root, source, prior)
        delta = changes[key]
        part = row.get("partition")
        digest = row.get("partition_digest")
        if delta is None or not isinstance(part, dict) or not isinstance(digest, str):
            continue
        if delta:
            if collection is None:
                with _PytestNamespace("lxq-collect-", keep_failed=False) as attempt:
                    try:
                        result = subprocess.run(
                            [*attempt.command(python_bin), "--collect-only"], cwd=repo_root,
                            env=_isolated_env(attempt.root, repo_root=repo_root, tool_path=tool_path),
                            stdout=subprocess.DEVNULL, check=False,
                        )
                        if result.returncode:
                            raise RuntimeError("cannot verify the release test collection")
                        nodes = json.loads((attempt.root / "partition.json").read_bytes())
                    finally:
                        attempt.shutdown(runtime_stopper)
                collection = hashlib.sha256(json.dumps(nodes).encode()).hexdigest()
                modules = [node.partition("::")[0] for node in nodes]
                present = set(modules)
            if part.get("collection_sha256") != collection:
                continue
            if delta not in impacts:
                impacts[delta] = _affected_test_modules(repo_root, source["git_commit"], delta, present)
            affected = impacts[delta]
            if (affected is None
                    or part.get("size") != len(modules) or not isinstance(part.get("completed"), list)
                    or any(type(n) is not int or not 0 <= n < len(modules) or modules[n] in affected
                           for n in part["completed"])):
                continue
        reusable[group] = prior, digest
    return reusable


def _run_shard(
    *,
    group: int,
    shards: int,
    repo_root: Path,
    output_dir: Path,
    python_bin: Path,
    tool_path: str,
    source: Mapping[str, Any],
    selection_fingerprint: str,
    split_algorithm: str | None,
    seed: bytes | None,
    store_durations: bool,
    extra_pytest_args: Sequence[str],
    keep_failed_namespaces: bool,
    runtime_stopper: Any,
    resume: bool,
    ancestor: tuple[dict[str, Any], str] | None = None,
) -> tuple[dict[str, Any], bytes | None]:
    name = f"pytest-shard-{group}"
    summary_path = output_dir / f"{name}-process-summary.json"
    xml_path = output_dir / f"{name}.xml"
    timing_cache = output_dir / f"{name}-durations.json"
    if resume:
        cached = _reusable_shard(
            summary_path, xml_path, expected_source=ancestor[0] if ancestor else source, group=group, groups=shards,
            selection_fingerprint=selection_fingerprint,
        )
        if cached is not None and (ancestor is None or cached["partition_digest"] == ancestor[1]):
            if not store_durations:
                return cached, None
            # Only reuse measurements from this exact successful attempt.
            try:
                raw = timing_cache.read_bytes()
            except OSError:
                pass
            else:
                if hashlib.sha256(raw).hexdigest() == cached.get("timings_sha256"):
                    return cached, raw

    # A failed or interrupted rerun must never adopt the previous attempt's files.
    summary_path.unlink(missing_ok=True)
    xml_path.unlink(missing_ok=True)
    with _PytestNamespace(f"lxq-{group}-", keep_failed=keep_failed_namespaces) as attempt:
        root = attempt.root
        env = _isolated_env(root, repo_root=repo_root, tool_path=tool_path)
        timings = root / "durations.json"
        cmd = attempt.command(python_bin)
        if (repo_root / "scripts" / "ci" / "pytest_timing.py").is_file():
            cmd.extend(["-p", "scripts.ci.pytest_timing", "--ci-stall-after", "120"])
        # A child may outlive its runner. Only the parent holding the output
        # lock can publish evidence from this attempt's private directory.
        attempt_xml = root / "report.xml"
        cmd.extend([*extra_pytest_args, "--junitxml=" + str(attempt_xml)])
        if split_algorithm is not None:
            # Always specify a private path, even when no seed existed at wave start.
            if store_durations:
                cmd.extend(["--clean-durations", "--store-durations"])
            if seed is not None:
                timings.write_bytes(seed)
            cmd.extend([
                # Load this test-extra entry point even with ambient plugin discovery off.
                "-p", "pytest-split", "--splits", str(shards), "--group", str(group),
                "--splitting-algorithm", split_algorithm, f"--durations-path={timings}",
            ])
        elif shards > 1:
            cmd.extend(
                [
                    "-p",
                    "scripts.ci.module_shard",
                    "--ci-module-shards",
                    str(shards),
                    "--ci-module-shard",
                    str(group),
                ]
            )
        start = time.perf_counter()
        try:
            with (output_dir / f"{name}.log").open("w", encoding="utf-8") as stream:
                result = subprocess.run(
                    _command_with_default_sigint(cmd),
                    cwd=repo_root, env=env, stdout=stream, stderr=subprocess.STDOUT, check=False
                )
            wall_seconds = time.perf_counter() - start
            completed_at_unix = time.time()
            current_source = collect_release_source_identity(repo_root)
            if current_source != dict(source):
                raise RuntimeError(f"candidate source mutated during shard {group}")
        finally:
            attempt.shutdown(runtime_stopper)
        report = _junit_report(attempt_xml, publish_to=xml_path)
        evidence = attempt.partition_evidence(report, result.returncode)
        measured = timings.read_bytes() if result.returncode == 0 and store_durations else None
        if measured is not None:
            write_bytes_atomic(timing_cache, measured)
        # Keep the originals until the shard's evidence has been published.
        if (
            result.returncode == 0 and report is not None and not report.counts["failed_count"]
            and _valid_partition(_with_junit(evidence, report))
        ):
            attempt.remove = True
        cleanup = "removed_after_runtime_shutdown" if attempt.remove else "retained_for_diagnosis"
    receipt: dict[str, Any] = {
        "source": dict(source),
        "current_source": current_source,
        "selection_fingerprint": selection_fingerprint,
        "group": group,
        "groups": shards,
        "exit_code": result.returncode,
        "wall_seconds": wall_seconds,
        "completed_at_unix": completed_at_unix,
        "completed_at": datetime.fromtimestamp(completed_at_unix, timezone.utc).isoformat(),
        "cleanup": cleanup,
        "resumed": False,
        "operator_state_used": False,
    }
    receipt.update(evidence)
    if measured is not None:
        receipt["timings_sha256"] = hashlib.sha256(measured).hexdigest()
    write_bytes_atomic(summary_path, (json.dumps(receipt, indent=2) + "\n").encode())
    return _with_junit(receipt, report), measured


def _load_durations_mapping(raw: bytes) -> dict[str, float]:
    data = json.loads(raw)
    if not isinstance(data, Mapping):
        return {}
    return {
        key: float(value)
        for key, value in data.items()
        if isinstance(key, str) and isinstance(value, (int, float)) and not isinstance(value, bool)
    }


def _merge_shard_durations(
    measurements: Mapping[int, tuple[bool, bytes]],
    out_path: Path,
    *,
    seed: bytes | None,
) -> None:
    baseline = _load_durations_mapping(seed) if seed is not None else {}
    merged: dict[str, float] = {}
    for group in sorted(measurements):
        resumed, raw = measurements[group]
        current = _load_durations_mapping(raw)
        # Retain explicit seed values only for tests actually reused. Deleted
        # tests stay deleted and previously unseeded tests keep their timings.
        if resumed and baseline:
            current = {key: baseline.get(key, value) for key, value in current.items()}
        merged.update(current)
    write_bytes_atomic(
        out_path, (json.dumps(merged, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        preserve_mode=True,
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run isolated, single-wave exact-commit pytest release qualification."
    )
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--release-repo", help="Verify the frozen branch and main integration on GitHub (OWNER/REPO).")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--python", type=Path, default=Path(sys.executable))
    parser.add_argument(
        "--shards", type=int,
        help="Fix the partition count for retries. Defaults to the previous matching layout or one fresh wave.",
    )
    parser.add_argument(
        "--max-workers", type=int,
        help="Limit simultaneous pytest processes. The default respects the macOS performance-core limit "
             "even with --shards. Set both options to override it.",
    )
    parser.add_argument("--preflight-since", metavar="REF",
                        help="Run changed-path diagnostics only. Use --finalize to continue to full qualification.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--only-preflight", action="store_true")
    mode.add_argument("--finalize", action="store_true",
                      help="Run full qualification on the frozen candidate after any requested preflight.")
    parser.add_argument("--verify-tree-repo", type=Path,
                        help="Run the full offline release profile from this trusted, clean Git checkout.")
    parser.add_argument("--verify-tree-revision", help="Required with --verify-tree-repo. Supply the reviewed full commit SHA.")
    parser.add_argument("--verify-tree-diagnostics-dir", type=Path,
                        help="New private directory outside both checkouts and the receipt directory. "
                             "Retain only the last 64 KiB of a failed pack's output locally.")
    mode.add_argument("--only-verify-tree", action="store_true",
                        help="Write only the required VerifyTree release receipt, without running pytest shards.")
    parser.add_argument("--resume", action=argparse.BooleanOptionalAction, default=True,
                        help="Reuse verified shards and whole packs by default. --no-resume forces fresh execution.")
    parser.add_argument("--durations-path", type=Path, default=None)
    parser.add_argument("--durations-out", type=Path, default=None)
    parser.add_argument("--no-pytest-split", action="store_true")
    parser.add_argument("--extra-bin-dir", type=Path, action="append", default=[])
    parser.add_argument(
        "--pytest-arg", type=str, action="append", default=[],
        help="Forward a reporting option such as --tb=short, -ra or --durations=20. Run custom selections directly with pytest.",
    )
    parser.add_argument("--no-keep-failed-namespaces", action="store_true")
    parser.add_argument(
        "--ensure-chat-bundle",
        action="store_true",
        help="Full runs verify packaged Chat assets automatically. Allow build --install and "
             "re-verification on failure. Also request the check on standalone runs.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    os.umask(0o022)
    parser = _parser()
    args = parser.parse_args(argv)
    output_dir = args.output_dir.expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        try:
            stack.enter_context(exclusive_file_lock(
                output_dir / ".qualification", timeout_seconds=0, operation="release-qualification",
            ))
        except LockAcquireTimeoutError:
            parser.error("release output directory is busy. Wait for that run or use another directory.")
        return _qualify(parser, args, output_dir)


def _qualify(parser: argparse.ArgumentParser, args: argparse.Namespace, output_dir: Path) -> int:
    # A full retry supersedes its aggregate even if preparation or preflight fails.
    # Keep individual shard evidence for validated resume and standalone checks.
    pytest_receipt = output_dir / "receipt-pytest.json"
    full_run = not args.only_verify_tree and (args.preflight_since is None or args.finalize)
    if not args.only_verify_tree and not args.only_preflight:
        pytest_receipt.unlink(missing_ok=True)
    receipt_path = output_dir / "receipt-verify-tree.json"
    previous = None
    reviewed_revision = args.verify_tree_revision or ""
    if (args.only_verify_tree or args.verify_tree_repo or args.verify_tree_revision is not None
            or args.verify_tree_diagnostics_dir):
        if args.resume and not receipt_path.is_symlink() and receipt_path.is_file():
            try:
                previous = read_release_json(receipt_path)
            except (OSError, ValueError, RecursionError):
                pass
        # Even an omitted release pin must invalidate an older success.
        receipt_path.unlink(missing_ok=True)
        if not args.verify_tree_repo or not reviewed_revision:
            parser.error("VerifyTree requires --verify-tree-repo and a reviewed --verify-tree-revision")
    if args.preflight_since is not None:
        if not args.preflight_since.strip():
            parser.error("--preflight-since requires a nonempty revision")
        if args.only_verify_tree:
            parser.error("--only-verify-tree cannot run a pytest preflight")
        if args.verify_tree_repo and not args.finalize:
            parser.error("Use --finalize to qualify release packs after --preflight-since")
    if args.only_preflight and not args.preflight_since:
        parser.error("--only-preflight requires --preflight-since")
    # Hashing arbitrary argv cannot freeze response files, external ini
    # options, selectors or plugins. Only standalone reporting options are
    # meaningful for a full-suite receipt. Validate before launching any lane.
    for arg in args.pytest_arg:
        if not re.fullmatch(
            r"-q+|-v+|-s|-l|-r[a-zA-Z]+|--quiet|--verbose|--showlocals|--disable-warnings|--no-header"
            r"|--no-summary|--tb=(?:auto|long|short|line|native|no)|--color=(?:yes|no|auto)"
            r"|--durations=[0-9]+|--durations-min=[0-9]+(?:[.][0-9]+)?", arg,
        ):
            parser.error("release --pytest-arg accepts reporting options only. Run custom selections with pytest.")
    shards, workers = _pytest_layout(args.shards, args.max_workers)
    repo_root = args.repo_root.expanduser().resolve()
    python_bin = Path(os.path.abspath(os.fspath(args.python.expanduser())))
    # Freeze the same search order for Chat, preflight and every pytest worker.
    bins = [str(python_bin.parent), *(str(path.expanduser().resolve()) for path in args.extra_bin_dir)]
    if inherited := os.environ.get("PATH"):
        bins.append(inherited)
    tool_path = os.pathsep.join(bins)

    source = _require_clean_source(repo_root)

    def check_branch() -> None:
        if args.release_repo is None:
            return
        from scripts.release_artifacts import ReleaseArtifactError, load_identity, release_branch

        try:
            checked = release_branch(repo_root, load_identity(repo_root), args.release_repo)
        except (ReleaseArtifactError, subprocess.CalledProcessError, OSError) as exc:
            parser.error(f"release branch verification failed: {exc}")
        if checked["candidate"] != source["git_commit"]:
            parser.error("release checkout changed during qualification")

    if full_run and (repo_root / "loopx/control_plane/oar/session_host_server.ts").is_file():
        # The tool and the product may be separate checkouts. Chat installs
        # dashboard dependencies only, while Turn tests use the root adapter.
        from loopx.hosts.oar_client import oar_dependency

        _, error = oar_dependency(checkout=repo_root)
        if error:
            raise RuntimeError(error)
    check_branch()
    if args.ensure_chat_bundle or (full_run and _packages_chat_bundle(repo_root)):
        _ensure_chat_bundle(
            allow_build=args.ensure_chat_bundle,
            repo_root=repo_root,
            python_bin=python_bin,
            tool_path=tool_path,
        )
        post_bundle_source = _require_clean_source(repo_root)
        if post_bundle_source != source:
            raise RuntimeError("candidate source changed while ensuring chat bundle")
    stopper = None if args.only_verify_tree else _load_runtime_stopper(repo_root)

    if args.preflight_since:
        preflight = run_preflight(
            repo_root=repo_root,
            output_dir=output_dir,
            python_bin=python_bin,
            tool_path=tool_path,
            git_ref=args.preflight_since,
            keep_failed_namespaces=not args.no_keep_failed_namespaces,
            runtime_stopper=stopper,
        )
        if preflight["exit_code"] == 0:
            if _require_clean_source(repo_root) != source:
                raise RuntimeError("candidate source changed during preflight")
            check_branch()
        if preflight["exit_code"] != 0 or not full_run:
            print(json.dumps({"source": source, "preflight": preflight, "diagnostic_only": True}, indent=2))
            return int(preflight["exit_code"])

    (output_dir / "source-identity.json").write_text(
        json.dumps(source, indent=2) + "\n", encoding="utf-8"
    )
    if args.verify_tree_repo:
        from scripts.qualify_release_verify_tree import run_release_verify_tree

        try:
            diagnostics = args.verify_tree_diagnostics_dir
            if diagnostics is not None:
                diagnostics = diagnostics.expanduser()
                if diagnostics.is_symlink():
                    raise ValueError("VerifyTree diagnostics require a new private directory")
                # A case-insensitive filesystem can resolve two differently spelt
                # paths to the same directory without normalizing their spelling.
                try:
                    diagnostics = diagnostics.parent.resolve(strict=True) / diagnostics.name
                    protected = (repo_root, args.verify_tree_repo.expanduser(), output_dir)
                    if any(parent.samefile(root) for parent in diagnostics.parents for root in protected):
                        raise ValueError("Keep VerifyTree diagnostics outside both checkouts and release receipts")
                except (OSError, RuntimeError):
                    raise ValueError("Cannot verify private VerifyTree diagnostics directory") from None
            summary, retained = run_release_verify_tree(
                core=repo_root, source=source, pack_repo=args.verify_tree_repo,
                expected_revision=reviewed_revision, diagnostics=diagnostics,
                output_dir=output_dir, resume=args.resume, previous=previous,
            )
            digest = _canonical_sha256(summary)
            origin = retained["source"] if retained else source
            issues = validate_release_verify_tree(summary, commit=origin["git_commit"], digest=digest)
            if issues:
                raise ValueError("incomplete VerifyTree release evidence")
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        check_branch()
        evidence = retained or {
            "schema_version": EXACT_RELEASE_CHECK_RECEIPT_SCHEMA_VERSION,
            "source": source, "status": "passed",
            "result_schema_version": EXPECTED_RESULT_SCHEMA_BY_QUALIFICATION["verify_tree"],
            "result_digest": digest, "completed_at": datetime.now(timezone.utc).isoformat(),
            "summary": summary,
        }
        with tempfile.NamedTemporaryFile("w", dir=output_dir, delete=False, encoding="utf-8") as tmp:
            json.dump(evidence, tmp, indent=2)
        os.replace(tmp.name, receipt_path)
        if args.only_verify_tree:
            print(json.dumps(evidence, indent=2))
            return 0
    started = time.perf_counter()
    results: list[dict[str, Any]] = []
    measurements: dict[int, tuple[bool, bytes]] = {}
    store_durations = not args.no_pytest_split and args.durations_out is not None
    split_algorithm = seed = None
    if not args.no_pytest_split:
        split_algorithm, seed = _split_inputs(
            repo_root, args.durations_path.expanduser() if args.durations_path else None,
            store_durations=store_durations,
        )

    def fingerprint(groups: int) -> str:
        return shard_selection_fingerprint(
            repo_root=repo_root,
            python_bin=python_bin,
            tool_path=tool_path,
            shards=groups,
            split_algorithm=split_algorithm,
            seed=seed,
            extra_pytest_args=args.pytest_arg,
        )

    # A different venv can symlink this executable and load different packages.
    resume_shards = args.resume and python_bin == Path(sys.executable)
    # Share toolchain scans for equal layouts only during selection. After
    # the wave, fingerprint the chosen layout again to detect tool changes.
    layouts: dict[int, str] = {}
    if resume_shards and args.shards is None:
        # A previous wave may have stopped before publishing its aggregate.
        # Use a matching worker only to size the grid. _run_shard still checks
        # every report and timing cache before skipping any work.
        for group in range(1, _MAX_DEFAULT_SHARDS + 1):
            try:
                row = read_release_json(output_dir / f"pytest-shard-{group}-process-summary.json")
            except (OSError, ValueError):
                continue
            if not isinstance(row, dict) or row.get("source") != source:
                continue
            previous = row.get("groups")
            if (
                type(previous) is not int or not group <= previous <= _MAX_DEFAULT_SHARDS
                or type(row.get("group")) is not int or row["group"] != group
                or type(row.get("exit_code")) is not int or row["exit_code"] != 0
            ):
                continue
            if previous not in layouts:
                layouts[previous] = fingerprint(previous)
            if row.get("selection_fingerprint") == layouts[previous]:
                shards, workers = previous, min(previous, workers)
                break
    selection_fp = layouts.get(shards) or fingerprint(shards)
    ancestors = _ancestor_shards(
        output_dir=output_dir, repo_root=repo_root, source=source, shards=shards,
        selection_fingerprint=selection_fp, python_bin=python_bin, tool_path=tool_path,
        runtime_stopper=stopper,
    ) if resume_shards else {}

    def verify_wave() -> None:
        try:
            if _require_clean_source(repo_root) != source:
                raise RuntimeError("candidate source changed during qualification")
            if fingerprint(shards) != selection_fp:
                raise RuntimeError("release inputs changed during qualification")
        except BaseException:
            # A worker can have published a passing report for transient inputs.
            # Keep diagnostics but revoke reuse before releasing the output lock.
            for group in range(1, shards + 1):
                (output_dir / f"pytest-shard-{group}-process-summary.json").unlink(missing_ok=True)
            raise

    with ExitStack() as checks, concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        # Drain the pool first, including when one of the workers raised.
        checks.callback(verify_wave)
        futures = {
            pool.submit(
                _run_shard,
                group=group,
                shards=shards,
                repo_root=repo_root,
                output_dir=output_dir,
                python_bin=python_bin,
                tool_path=tool_path,
                source=source,
                selection_fingerprint=selection_fp,
                split_algorithm=split_algorithm,
                seed=seed,
                store_durations=store_durations,
                extra_pytest_args=args.pytest_arg,
                keep_failed_namespaces=not args.no_keep_failed_namespaces,
                runtime_stopper=stopper,
                resume=resume_shards, ancestor=ancestors.get(group),
            ): group
            for group in range(1, shards + 1)
        }
        for future in concurrent.futures.as_completed(futures):
            receipt, measured = future.result()
            results.append(receipt)
            if measured is not None:
                measurements[receipt["group"]] = (receipt["resumed"], measured)

    counts, all_ok = _reduce_shards(output_dir, results)
    if all_ok and not _complete_partition(results):
        print(
            "Pytest partition is incomplete, overlaps or disagrees with JUnit cases. "
            "Check shard reports and rerun with --no-resume if collection changed.",
            file=sys.stderr,
        )
        all_ok = False
    passed = all_ok and counts["passed_count"] > 0
    if passed:
        check_branch()
    if passed and store_durations and args.durations_out is not None:
        _merge_shard_durations(measurements, args.durations_out.expanduser().resolve(), seed=seed)
    completed_at = datetime.now(timezone.utc).isoformat()
    (output_dir / "pytest-summary.json").write_text(
        json.dumps(counts, indent=2) + "\n", encoding="utf-8"
    )
    receipt_payload = {
        "schema_version": EXACT_RELEASE_CHECK_RECEIPT_SCHEMA_VERSION,
        "source": source,
        "status": "passed" if passed else "failed",
        "result_schema_version": PYTEST_SUMMARY_SCHEMA_VERSION,
        "result_digest": _canonical_sha256(counts),
        "completed_at": completed_at,
        "summary": counts,
    }
    shards_summary = {
        "source": source,
        "shards": sorted(results, key=lambda row: int(row["group"])),
        "passed": receipt_payload["status"] == "passed",
        "wall_seconds": time.perf_counter() - started,
        "completed_at": completed_at,
        "summary": counts,
    }
    (output_dir / "pytest-shards-process-summary.json").write_text(
        json.dumps(shards_summary, indent=2) + "\n", encoding="utf-8"
    )
    write_bytes_atomic(pytest_receipt, (json.dumps(receipt_payload, indent=2) + "\n").encode())
    print(json.dumps(receipt_payload, indent=2))
    return 0 if receipt_payload["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
