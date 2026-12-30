"""Focused CLI entrypoint regression counterexamples, lazy-import invariants, and parity guards.

Core caller-visible black-box CLI entrypoint contracts (VT-CLI-ENTRY-01..05) live in
`tests/verify_tree/test_nextgen_cli_entrypoint_tree.py`. This module retains:
- Shared subprocess/fixture helpers imported by sibling CLI tests (`test_heartbeat_cli.py`).
- Packaging, launcher fallback, and native-scheduler shim invariants.
- Security/path-traversal, audit-hook no-activation, permission, and git-boundary counterexamples.
- UTF-8 stdio/JSON surrogate safety and exit-code propagation boundaries.
- Batched `loopx.entrypoint` vs `loopx.cli` parser/diagnostic/read-only parity and lazy-import guards.
"""
from __future__ import annotations

import argparse
import builtins
import errno
import hashlib
import importlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
import types
from copy import deepcopy
from datetime import datetime
from pathlib import Path

import pytest

from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime


@pytest.fixture(autouse=True, scope="module")
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="cli-entrypoint-rt-"):
        yield


REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# Shared helpers (imported by tests/control_plane/test_heartbeat_cli.py)
# ---------------------------------------------------------------------------


def run_isolated_script(
    script: str,
    *,
    environment: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", script],
        cwd=REPO_ROOT,
        env={**os.environ, **(environment or {}), "PYTHONPATH": str(REPO_ROOT)},
        text=True,
        capture_output=True,
        check=False,
    )


def run_cli_main(
    module: str,
    argv: list[str],
    *,
    forbidden_modules: tuple[str, ...] = (),
    environment: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    script = f"""
import sys

sys.argv[0] = "loopx"
from {module} import main

try:
    exit_code = main({argv!r})
except SystemExit as exc:
    exit_code = exc.code
for forbidden_module in {forbidden_modules!r}:
    assert forbidden_module not in sys.modules, "unexpected module import: " + forbidden_module
raise SystemExit(exit_code)
"""
    return run_isolated_script(script, environment=environment)


def run_cli_batch(
    module: str,
    argv_cases: list[list[str]],
    *,
    forbidden_modules: tuple[str, ...] = (),
    environment: dict[str, str] | None = None,
) -> list[dict[str, object]]:
    script = f"""
import contextlib
import io
import json
import sys

from {module} import main

sys.argv[0] = "loopx"
results = []
for argv in {argv_cases!r}:
    stdout = io.StringIO()
    stderr = io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            exit_code = main(argv)
        except SystemExit as exc:
            exit_code = exc.code
    results.append(
        {{
            "returncode": 0 if exit_code is None else exit_code,
            "stdout": stdout.getvalue(),
            "stderr": stderr.getvalue(),
        }}
    )
for forbidden_module in {forbidden_modules!r}:
    assert forbidden_module not in sys.modules, "unexpected module import: " + forbidden_module
print(json.dumps(results))
"""
    completed = run_isolated_script(script, environment=environment)
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def write_command_fixture(tmp_path: Path) -> tuple[Path, Path]:
    project = tmp_path / "project"
    runtime_root = tmp_path / "runtime"
    registry = project / ".loopx" / "registry.json"
    state_file = project / ".codex" / "goals" / "perf-goal" / "ACTIVE_GOAL_STATE.md"
    state_file.parent.mkdir(parents=True)
    state_file.write_text(
        """---
status: active-read-only
owner_mode: goal
objective: "Exercise selected CLI dispatch."
updated_at: 2026-08-28T00:00:00+00:00
---

# CLI Dispatch Fixture

## Agent Todo

- [ ] [P0] Read one bounded command projection.
  <!-- loopx:todo todo_id=todo_cli_dispatch status=open task_class=advancement_task action_kind=read_projection claimed_by=perf-agent required_capabilities=filesystem_read -->
""",
        encoding="utf-8",
    )
    registry.parent.mkdir(parents=True)
    registry.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "updated_at": "2026-08-28T00:00:00+00:00",
                "common_runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": "perf-goal",
                        "domain": "cli-dispatch-test",
                        "status": "active-read-only",
                        "repo": str(project),
                        "state_file": ".codex/goals/perf-goal/ACTIVE_GOAL_STATE.md",
                        "adapter": {
                            "kind": "read_only_project_map_v0",
                            "status": "connected-read-only",
                        },
                        "coordination": {
                            "registered_agents": ["perf-agent"],
                            "agent_model": "peer_v1",
                        },
                        "authority_sources": [],
                    },
                ],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return registry, runtime_root


@pytest.mark.parametrize("module", ["loopx.entrypoint", "loopx.cli"])
@pytest.mark.parametrize(
    ("argv", "suggestion"),
    [
        (["stauts"], "did you mean 'status'?"),
        (["todo", "lst", "--goal-id", "example-goal"], "did you mean 'list'?"),
        (["quota", "--goal-id", "example-goal", "--include-detail", "vison"], "did you mean 'vision'?"),
    ],
)
def test_mistyped_choice_names_the_closest_match_without_listing_every_command(
    tmp_path: Path, module: str, argv: list[str], suggestion: str,
) -> None:
    registry, runtime = write_command_fixture(tmp_path)
    result = run_cli_main(module, [
        "--registry", str(registry), "--runtime-root", str(runtime), *argv,
    ], environment={"LOOPX_USAGE_PING": "0"})
    assert result.returncode == 2, result.stderr
    assert not result.stdout
    assert "invalid choice" in result.stderr and suggestion in result.stderr
    # Neither the top-level command list nor a multi-kilobyte option list
    # is repeated for one mistyped word.
    assert "Actions:" not in result.stderr and "Related commands:" not in result.stderr
    assert "bootstrap-command-pack" not in result.stderr
    assert len(result.stderr) < 1000, result.stderr


@pytest.mark.parametrize("module", ["loopx.entrypoint", "loopx.cli"])
@pytest.mark.parametrize(
    ("argv", "expected", "unrelated", "suffix"),
    [
        (["goal", "show"], ["goal-acceptance", "goal-direction"], "configure-goal", "commands --registered"),
        (["todo", "show"], ["list", "receipt", "supersede"], "--validation-command", "todo --help"),
    ],
)
def test_unknown_family_or_action_exposes_local_choices_without_dispatch(
    tmp_path: Path, module: str, argv: list[str], expected: list[str], unrelated: str, suffix: str,
) -> None:
    registry = tmp_path / "missing.json"
    result = run_cli_main(module, [
        "--format", "json", "--registry", str(registry), *argv,
    ], environment={"LOOPX_USAGE_PING": "0"})
    assert result.returncode == 2 and result.stdout == ""
    assert not registry.exists()
    error = result.stderr
    assert "invalid choice" in error and _extract_see_hint(error).endswith(suffix)
    assert all(re.search(rf"(?<![\w-]){name}(?![\w-])", error) for name in expected), error
    assert unrelated not in error and len(error.encode()) < 1000


def test_choice_index_never_expands_an_unrelated_enum_or_a_large_family(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from loopx.cli_runtime import build_cli_parser

    parser, sub = build_cli_parser()
    names = [f"demo-command-{number:02}" for number in range(20)]
    for name in names:
        sub.add_parser(name)
    parser.add_argument("--sample", choices=names)
    for argv in (["demo"], ["--sample", "demo"]):
        with pytest.raises(SystemExit) as exc:
            parser.parse_args(argv)
        assert exc.value.code == 2
        error = capsys.readouterr().err
        assert "invalid choice" in error
        assert "Related commands" not in error and "Actions:" not in error


_MODULE_HINT_CASES = [
    (["stauts"], "commands --registered"),
    (["todo", "lst", "--goal-id", "example-goal"], "todo --help"),
    (["quota", "--goal-id", "example-goal", "--runtime-profile", "codex"], "quota --help"),
]
_POWERSHELL = shutil.which("pwsh") or (shutil.which("powershell") if os.name == "nt" else None)


def _extract_see_hint(stderr: str) -> str:
    match = re.search(r"see: ([^\n]+?)\)(?:;|\n|$)", stderr)
    assert match is not None, stderr
    return match.group(1)


def _run_host_hint(
    command: str, *, cwd: Path, env: dict[str, str], timeout: int = 180,
) -> subprocess.CompletedProcess[str]:
    if os.name == "nt":
        assert _POWERSHELL is not None, "Windows host requires PowerShell to run printed CLI hints"
        return subprocess.run(
            [_POWERSHELL, "-NoLogo", "-NoProfile", "-Command", f"{command}; exit $LASTEXITCODE"],
            cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout,
        )
    return subprocess.run(
        ["/bin/sh", "-c", command],
        cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout,
    )


@pytest.mark.parametrize("module", ["loopx.entrypoint", "loopx.cli"])
@pytest.mark.parametrize(("argv", "suffix"), _MODULE_HINT_CASES)
def test_module_launch_help_hint_runs(
    tmp_path: Path, module: str, argv: list[str], suffix: str,
) -> None:
    # Before Python 3.14 argparse names a module launch after its file
    # (`cli.py`). The hint printed in the error must be a command that runs.
    # This is the Python 3.11 regression for both public module entries,
    # across a root command, a subcommand, and an enum value.
    environment = {**os.environ, "LOOPX_USAGE_PING": "0", "PYTHONPATH": str(REPO_ROOT)}
    rejected = subprocess.run([sys.executable, "-m", module, *argv], cwd=tmp_path,
                              env=environment, capture_output=True, text=True, timeout=120)
    assert rejected.returncode == 2, rejected.stderr
    hint = _extract_see_hint(rejected.stderr)
    assert hint.endswith(suffix), rejected.stderr
    assert not re.search(r"\b(cli|entrypoint)\.py\b", rejected.stderr), rejected.stderr
    if os.name == "nt":
        assert hint.startswith("& "), rejected.stderr
    shown = _run_host_hint(hint, cwd=tmp_path, env=environment, timeout=180)
    assert shown.returncode == 0, (hint, shown.stderr)
    assert shown.stdout.strip()


@pytest.mark.parametrize(
    ("windows_host", "executable"),
    [
        (True, r"C:\Program Files\Python311\python.exe"),
        (True, r"C:\O'Brien\Python 311\python.exe"),
        (False, "/opt/Python 3.11/bin/python3"),
    ],
)
@pytest.mark.parametrize("module", ["loopx.entrypoint", "loopx.cli"])
@pytest.mark.parametrize(("argv", "suffix"), _MODULE_HINT_CASES)
def test_module_launch_help_hint_renders_host_shell_for_spaced_paths(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    windows_host: bool,
    executable: str,
    module: str,
    argv: list[str],
    suffix: str,
) -> None:
    from loopx import install_contract

    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    monkeypatch.setattr(install_contract, "_is_windows_host", lambda: windows_host)
    monkeypatch.setattr(sys, "executable", executable)
    monkeypatch.setitem(
        sys.modules,
        "__main__",
        types.SimpleNamespace(__spec__=types.SimpleNamespace(name=module)),
    )
    entry_main = importlib.import_module(module).main
    with pytest.raises(SystemExit) as exc_info:
        entry_main(argv)
    assert exc_info.value.code == 2
    captured = capsys.readouterr()
    assert not captured.out
    hint = _extract_see_hint(captured.err)
    expected_prog = install_contract.render_host_cli_command([executable, "-m", module])
    assert hint == f"{expected_prog} {suffix}", captured.err
    if windows_host:
        assert hint.startswith("& '"), hint
        assert f"'{module}'" in hint
    else:
        assert not hint.startswith("& "), hint
        assert shlex.split(hint)[:3] == [executable, "-m", module]


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell quoting execution check")
@pytest.mark.parametrize("module", ["loopx.entrypoint", "loopx.cli"])
@pytest.mark.parametrize(("argv", "suffix"), _MODULE_HINT_CASES)
def test_posix_spaced_interpreter_help_hint_runs_in_shell(
    tmp_path: Path, module: str, argv: list[str], suffix: str,
) -> None:
    spaced_dir = tmp_path / "python with spaces"
    spaced_dir.mkdir()
    spaced_python = spaced_dir / "python3"
    spaced_python.symlink_to(sys.executable)
    pythonpath_entries = [str(REPO_ROOT), *(entry for entry in sys.path if entry)]
    environment = {
        **os.environ,
        "LOOPX_USAGE_PING": "0",
        "PYTHONPATH": os.pathsep.join(dict.fromkeys(pythonpath_entries)),
    }
    rejected = subprocess.run(
        [str(spaced_python), "-m", module, *argv],
        cwd=tmp_path, env=environment, capture_output=True, text=True, timeout=120,
    )
    assert rejected.returncode == 2, rejected.stderr
    assert not rejected.stdout
    hint = _extract_see_hint(rejected.stderr)
    assert hint == f"{shlex.quote(str(spaced_python))} -m {module} {suffix}", rejected.stderr
    assert not hint.startswith("& "), hint
    shown = subprocess.run(
        ["/bin/sh", "-c", hint],
        cwd=tmp_path, env=environment, capture_output=True, text=True, timeout=180,
    )
    assert shown.returncode == 0, (hint, shown.stderr)
    assert shown.stdout.strip()


@pytest.mark.skipif(_POWERSHELL is None, reason="requires PowerShell to execute stderr hints")
@pytest.mark.parametrize("module", ["loopx.entrypoint", "loopx.cli"])
@pytest.mark.parametrize(("argv", "suffix"), _MODULE_HINT_CASES)
def test_powershell_module_launch_help_hint_executes_stderr_hint(
    tmp_path: Path, module: str, argv: list[str], suffix: str,
) -> None:
    assert _POWERSHELL is not None
    pythonpath_entries = [str(REPO_ROOT), *(entry for entry in sys.path if entry)]
    environment = {
        **os.environ,
        "LOOPX_USAGE_PING": "0",
        "PYTHONPATH": os.pathsep.join(dict.fromkeys(pythonpath_entries)),
    }
    if os.name == "nt":
        rejected = subprocess.run(
            [sys.executable, "-m", module, *argv],
            cwd=tmp_path, env=environment, capture_output=True, text=True, timeout=120,
        )
    else:
        spaced_dir = tmp_path / "python with spaces"
        spaced_dir.mkdir()
        spaced_python = spaced_dir / "python3"
        spaced_python.symlink_to(sys.executable)
        probe = (
            "import importlib, sys, types; "
            "from loopx import install_contract; "
            "install_contract._is_windows_host = lambda: True; "
            f"sys.modules['__main__'] = types.SimpleNamespace(__spec__=types.SimpleNamespace(name={module!r})); "
            f"raise SystemExit(importlib.import_module({module!r}).main({argv!r}))"
        )
        rejected = subprocess.run(
            [str(spaced_python), "-c", probe],
            cwd=tmp_path, env=environment, capture_output=True, text=True, timeout=120,
        )
    assert rejected.returncode == 2, rejected.stderr
    hint = _extract_see_hint(rejected.stderr)
    assert hint.startswith("& "), rejected.stderr
    assert hint.endswith(suffix), rejected.stderr
    shown = subprocess.run(
        [_POWERSHELL, "-NoLogo", "-NoProfile", "-Command", f"{hint}; exit $LASTEXITCODE"],
        cwd=tmp_path, env=environment, capture_output=True, text=True, timeout=180,
    )
    assert shown.returncode == 0, (hint, shown.stderr)
    assert shown.stdout.strip()


@pytest.mark.parametrize("module", ["loopx.entrypoint", "loopx.cli"])
def test_registered_command_list_includes_command_absent_from_home_page(
    tmp_path: Path, module: str,
) -> None:
    environment = {**os.environ, "LOOPX_USAGE_PING": "0", "PYTHONPATH": str(REPO_ROOT)}
    rejected = subprocess.run(
        [sys.executable, "-m", module, "zzzzzzzzzz"], cwd=tmp_path,
        env=environment, capture_output=True, text=True, timeout=120,
    )
    assert rejected.returncode == 2, rejected.stderr
    hint = _extract_see_hint(rejected.stderr)
    assert hint.endswith("commands --registered"), rejected.stderr
    listed = _run_host_hint(hint, cwd=tmp_path, env=environment, timeout=180)
    assert listed.returncode == 0, listed.stderr
    home = subprocess.run(
        [sys.executable, "-m", module, "--help"], cwd=tmp_path,
        env=environment, capture_output=True, text=True, timeout=120,
    )
    assert home.returncode == 0, home.stderr
    assert "pr-review" not in home.stdout
    assert re.search(r"(?m)^- pr-review$", listed.stdout), listed.stdout
    direct = subprocess.run(
        [sys.executable, "-m", module, "pr-review", "--help"], cwd=tmp_path,
        env=environment, capture_output=True, text=True, timeout=120,
    )
    assert direct.returncode == 0, direct.stderr
    assert direct.stdout.strip()


@pytest.mark.parametrize("on_path", [True, False])
@pytest.mark.parametrize(("argv", "suffix"), _MODULE_HINT_CASES)
def test_console_script_help_hint_stays_runnable(
    tmp_path: Path, on_path: bool, argv: list[str], suffix: str,
) -> None:
    bindir = tmp_path / "operator's tools"
    bindir.mkdir()
    if os.name == "nt":
        # Use the installed console launcher instead of a POSIX shebang.
        script = Path(sys.executable).with_name("loopx.exe")
        assert script.is_file()
        bindir = script.parent
    else:
        script = bindir / "loopx"
        script.write_text(
            f"#!{sys.executable}\n"
            "from loopx.entrypoint import main\n"
            "raise SystemExit(main())\n",
            encoding="utf-8",
        )
        script.chmod(0o755)
    environment = {
        **os.environ,
        "LOOPX_USAGE_PING": "0",
        "PYTHONPATH": str(REPO_ROOT),
        "PATH": os.pathsep.join([str(bindir), os.defpath]) if on_path else os.defpath,
    }
    program = "loopx" if on_path else str(script)
    rejected = subprocess.run(
        [program, *argv], cwd=tmp_path,
        env=environment, capture_output=True, text=True, timeout=120,
    )
    assert rejected.returncode == 2, rejected.stderr
    assert not rejected.stdout
    hint = _extract_see_hint(rejected.stderr)
    if os.name == "nt":
        from loopx.install_contract import render_host_cli_command

        assert hint == f"{render_host_cli_command([program])} {suffix}", rejected.stderr
    else:
        assert shlex.split(hint) == [program, *suffix.split()], rejected.stderr
    shown = _run_host_hint(hint, cwd=tmp_path, env=environment)
    assert shown.returncode == 0, (hint, shown.stderr)
    assert shown.stdout.strip()


# ---------------------------------------------------------------------------
# Packaging, broken-shim fallback & native scheduler entrypoint guards
# ---------------------------------------------------------------------------


def test_console_script_uses_lightweight_entrypoint() -> None:
    project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert project["project"]["scripts"]["loopx"] == "loopx.entrypoint:main"


def test_release_launchers_use_lightweight_entrypoint() -> None:
    posix_launcher = (REPO_ROOT / "scripts" / "loopx").read_text(encoding="utf-8")
    windows_entry = (REPO_ROOT / "scripts" / "loopx_entry.py").read_text(encoding="utf-8")

    assert "LOOPX_MANAGED_RELEASE_LAUNCHER_V1" in posix_launcher
    assert "LOOPX_MANAGED_RELEASE_LAUNCHER_V1" in windows_entry
    assert '"loopx.entrypoint"' in posix_launcher
    assert '"loopx.entrypoint"' in windows_entry
    assert 'else "loopx.cli"' in posix_launcher
    assert 'else "loopx.cli"' in windows_entry


def test_console_entrypoint_selects_only_receipt_bound_native_scheduler_followup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import sysconfig

    from loopx import entrypoint

    monkeypatch.setattr(shutil, "which", lambda _: None)
    monkeypatch.setattr(sysconfig, "get_path", lambda key: {"scripts": str(tmp_path)}[key])
    node = tmp_path / ("node.exe" if sys.platform == "win32" else "node")
    node.touch(mode=0o755)
    args = [
        "--format",
        "json",
        "--runtime-root",
        "runtime",
        "quota",
        "scheduler-ack-current",
        "--goal-id",
        "goal",
        "--agent-id",
        "agent",
        "--scheduler-host-facts-chunk",
        "facts",
        "--turn-instance-id",
        "turn",
        "--execute",
    ]

    native = entrypoint._native_scheduler_followup_argv(args)
    assert native is not None
    assert native[:3] == [str(node), "--no-warnings", "--experimental-strip-types"]
    assert native[-len(args) :] == args
    assert (
        entrypoint._native_scheduler_followup_argv(
            [v for v in args if v not in {"facts", "--scheduler-host-facts-chunk"}]
        )
        is None
    )
    assert (
        entrypoint._native_scheduler_followup_argv(
            [v for v in args if v not in {"turn", "--turn-instance-id"}]
        )
        is None
    )


@pytest.mark.parametrize(
    "observation",
    [
        {"available": True, "rrule": "FREQ=MINUTELY;INTERVAL=3"},
        {"available": False},
    ],
)
def test_native_scheduler_reads_host_instead_of_the_applied_claim(
    monkeypatch: pytest.MonkeyPatch,
    observation: dict[str, object],
) -> None:
    from loopx import entrypoint, upgrade

    monkeypatch.setattr(shutil, "which", lambda _value: "/fixture/node")
    seen: list[dict[str, object]] = []
    monkeypatch.setattr(
        upgrade, "resolve_codex_app_automation_rrule", lambda **kw: seen.append(kw) or observation
    )
    args = [
        "quota",
        "scheduler-ack-current",
        "--goal-id",
        "goal",
        "--agent-id",
        "agent",
        "--scheduler-host-facts-chunk",
        "facts",
        "--turn-instance-id",
        "turn",
        "--host-match-observed",
        "--applied-rrule",
        "FREQ=MINUTELY;INTERVAL=30",
        "--app-automation-current-rrule",
        "FREQ=MINUTELY;INTERVAL=30",
    ]
    native = entrypoint._native_scheduler_followup_argv(args)
    assert native is not None
    assert seen == [{"goal_id": "goal", "agent_id": "agent"}]
    assert native[-2:] == ["--app-automation-current-rrule", observation.get("rrule", "")]


def test_explicit_main_argv_remains_an_in_process_compatibility_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx import entrypoint

    seen: list[list[str]] = []
    monkeypatch.setattr(
        entrypoint,
        "_native_scheduler_followup_argv",
        lambda _args: (_ for _ in ()).throw(AssertionError("must not process-replace")),
    )
    monkeypatch.setattr("loopx.cli_runtime.main", lambda args: seen.append(list(args)) or 0)

    assert entrypoint.main(["--format", "json", "version"]) == 0
    assert seen == [["--format", "json", "version"]]


def test_windows_native_scheduler_followup_preserves_child_exit_status(
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    from loopx import entrypoint

    native_argv = [
        sys.executable,
        "-c",
        "import sys; print('native refusal'); sys.exit(73)",
    ]
    with monkeypatch.context() as patch:
        patch.setattr(entrypoint.os, "name", "nt")
        patch.setattr(sys, "argv", ["loopx", "quota", "scheduler-ack-current"])
        patch.setattr(entrypoint, "_native_scheduler_followup_argv", lambda _args: native_argv)
        result = entrypoint.main()

    assert result == 73
    assert capfd.readouterr().out.strip() == "native refusal"


def test_console_native_scheduler_followup_fails_closed_without_node(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from loopx import entrypoint

    monkeypatch.setattr(shutil, "which", lambda _value: None)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "loopx",
            "--runtime-root",
            "runtime",
            "quota",
            "scheduler-ack-current",
            "--scheduler-host-facts-chunk",
            "facts",
            "--turn-instance-id",
            "turn",
        ],
    )

    assert entrypoint.main() == 2
    assert "requires Node.js 24.21.0 or newer" in capsys.readouterr().err


def test_history_reader_retains_required_native_runtime_failure(tmp_path: Path) -> None:
    registry, runtime = write_command_fixture(tmp_path)
    index = runtime / "goals/perf-goal/runs/index.jsonl"
    index.parent.mkdir(parents=True)
    index.write_text(
        json.dumps(
            {
                "goal_id": "perf-goal",
                "agent_id": "perf-agent",
                "generated_at": "2026-08-18T17:00:00Z",
                "classification": "bounded_probe",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    argv = [
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime),
        "--format",
        "json",
        "history",
        "--goal-id",
        "perf-goal",
    ]
    temporary = tmp_path / "no-node-runtime"
    temporary.mkdir()
    environment = {
        "PATH": "",
        "LOOPX_USAGE_PING": "0",
        **{key: str(temporary) for key in ("TMPDIR", "TEMP", "TMP")},
    }
    selected = run_cli_main(
        "loopx.entrypoint", argv, forbidden_modules=("loopx.cli",), environment=environment
    )
    assert selected.returncode == 1
    assert selected.stderr == ""
    assert json.loads(selected.stdout)["error"] == (
        "LoopX Effect runtime requires Node.js 24.21.0 or newer on PATH "
        "or in the current Python environment's scripts directory"
    )


def test_standalone_core_keeps_explore_turn_context_and_refuses_research_workflows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import loopx.cli_runtime as cli_runtime
    from loopx.capabilities.deep_research import catalog_entry

    monkeypatch.setattr(cli_runtime, "_standalone_core", lambda: True)
    monkeypatch.setattr(catalog_entry, "research_workflows_installed", lambda **kwargs: False)
    assert "explore" not in cli_runtime._available_selected_commands()

    real_import = builtins.__import__

    def _missing_full_cli(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "cli" and level == 1 and (globals or {}).get("__package__") == "loopx":
            raise ModuleNotFoundError("No module named 'loopx.cli'", name="loopx.cli")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", _missing_full_cli)
    for argv in (["explore", "--help"], ["explore", "summary", "--goal-id", "g"]):
        with pytest.raises(SystemExit) as exc:
            cli_runtime.main(argv)
        assert exc.value.code == 2
        error = capsys.readouterr().err
        assert "unavailable in the standalone core" in error
        assert "loopx-capability-research" in error

    registry = tmp_path / "registry.json"
    registry.write_text('{"goals": []}', encoding="utf-8")
    assert (
        cli_runtime.main(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(tmp_path / "runtime"),
                "--format",
                "json",
                "explore",
                "turn-context",
                "--goal-id",
                "g",
                "--agent-id",
                "a",
            ]
        )
        == 1
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_version"] == "loopx_explore_error_v0"
    assert payload["ok"] is False


def test_standalone_core_keeps_canary_excluded_and_refused(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import loopx.cli_runtime as cli_runtime

    monkeypatch.setattr(cli_runtime, "_standalone_core", lambda: True)
    assert "canary" not in cli_runtime._available_selected_commands()

    real_import = builtins.__import__

    def _missing_full_cli(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "cli" and level == 1 and (globals or {}).get("__package__") == "loopx":
            raise ModuleNotFoundError("No module named 'loopx.cli'", name="loopx.cli")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", _missing_full_cli)
    with pytest.raises(SystemExit) as exc:
        cli_runtime.main(["canary", "--help"])
    assert exc.value.code == 2
    assert "unavailable in the standalone core" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# UTF-8 stdio/JSON, security/path-traversal, permission & git-boundary guards
# ---------------------------------------------------------------------------


def test_machine_json_keeps_values_capture_and_human_renderer(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx import usage_ping
    from loopx.cli_runtime import print_payload

    payload = {
        "ok": False,
        "error": '保留空格、换行\n和 \\" 引号',
        "future": {"unknown": [None, True, 3, {"projection_ref": "$.future"}]},
        "instruction": "Read before work. Continue when evidence is missing.",
    }
    original = deepcopy(payload)
    captured: list[dict[str, object]] = []
    monkeypatch.setattr(usage_ping, "capture_result", lambda value: captured.append(deepcopy(value)))
    print_payload(payload, "json", lambda _: pytest.fail("JSON cannot use Markdown"))
    stdout = capsys.readouterr().out
    assert json.loads(stdout) == original
    assert stdout.count("\n") == 1
    assert "保留空格" in stdout
    assert payload == original
    assert captured == [original]

    print_payload(payload, "markdown", lambda value: "Readable result\n" + str(value["error"]))
    assert capsys.readouterr().out == "Readable result\n" + str(original["error"]) + "\n"
    assert captured == [original, original]


def test_pin_utf8_stdio_and_lone_surrogate_json_roundtrip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.cli_runtime import report_json_text
    from loopx.entrypoint import pin_utf8_stdio

    # 1. Lone surrogate from an undecodable path byte stays strictly UTF-8 JSON parseable.
    surrogate_payload = {"path": "bad-\udcff-segment", "label": "总计"}
    encoded = report_json_text(surrogate_payload)
    assert encoded.encode("utf-8")
    assert json.loads(encoded) == surrogate_payload

    # 2. pin_utf8_stdio sets strict decoding on stdin and replace encoding on stdout/stderr,
    # leaving already-UTF-8 streams untouched.
    calls: list[tuple[str, str, str]] = []

    class _FakeStream:
        def __init__(self, name: str, encoding: str) -> None:
            self.name = name
            self.encoding = encoding

        def reconfigure(self, *, encoding: str, errors: str) -> None:
            calls.append((self.name, encoding, errors))

    monkeypatch.setattr(sys, "stdin", _FakeStream("stdin", "cp936"))
    monkeypatch.setattr(sys, "stdout", _FakeStream("stdout", "cp936"))
    monkeypatch.setattr(sys, "stderr", _FakeStream("stderr", "utf-8"))
    pin_utf8_stdio()
    assert calls == [
        ("stdin", "utf-8", "strict"),
        ("stdout", "utf-8", "replace"),
    ]


def test_goal_id_path_traversal_and_unsearchable_registry_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.cli_runtime import _registry_path_exists
    from loopx.paths import validate_goal_id_path_segment

    for bad_goal_id in ("", " ", ".", "..", "../escape", "a/b", "a\\b"):
        with pytest.raises(ValueError):
            validate_goal_id_path_segment(bad_goal_id)
    assert validate_goal_id_path_segment("valid-goal_1.0") == "valid-goal_1.0"

    # Unsearchable registry directory (EACCES) must fail closed rather than silently falling back.
    denied = tmp_path / "locked" / "registry.json"
    original_stat = Path.stat

    def _stat_with_denied_registry(self: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        if self == denied:
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(self))
        return original_stat(self, follow_symlinks=follow_symlinks)

    with monkeypatch.context() as registry_stat:
        registry_stat.setattr(Path, "stat", _stat_with_denied_registry)
        with pytest.raises(SystemExit) as exc:
            _registry_path_exists(denied)
        assert tmp_path.is_dir()
    assert "Cannot inspect registry" in str(exc.value)


@pytest.mark.parametrize(
    "git, require_not_tracked, require_gitignored, push_allowed, should_ignore, ok",
    [
        ({"inside_worktree": True, "probe_status": "git_unavailable"}, True, False, False, True, False),
        ({"worktree_discovery_unknown": True, "probe_status": "git_unavailable"}, True, False, False, True, False),
        ({"inside_worktree": False, "probe_status": "git_unavailable"}, True, False, False, True, True),
        ({"inside_worktree": True, "probe_status": "git_unavailable"}, True, False, True, False, True),
        ({"inside_worktree": True, "ignored": False, "tracked": False}, False, True, False, True, False),
        ({"inside_worktree": True, "ignored": True, "tracked": False}, False, True, False, True, True),
        ({"inside_worktree": True, "ignored": False, "tracked": True}, False, True, False, True, False),
        ({"inside_worktree": True, "ignored": False, "tracked": False}, False, True, True, False, True),
    ],
)
def test_registry_inspection_preserves_git_requirement_precedence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    git: dict[str, object],
    require_not_tracked: bool,
    require_gitignored: bool,
    push_allowed: bool,
    should_ignore: bool,
    ok: bool,
) -> None:
    from loopx.cli_commands import support_control

    registry = tmp_path / "registry.json"
    selected = tmp_path / "selected.json"
    calls: list[Path] = []
    owner_rejected = bool(git.get("tracked") and not push_allowed)
    payload = {
        "ok": not owner_rejected,
        "git": git,
        "github_push_allowed": push_allowed,
        "should_be_gitignored": should_ignore,
        "future": {"retained": None},
        "risks": ["registry_tracked_but_not_push_allowed"] if owner_rejected else [],
    }
    monkeypatch.setattr(
        support_control, "inspect_registry_boundary", lambda path: calls.append(path) or payload
    )
    printed: list[tuple[dict[str, object], str]] = []
    args = argparse.Namespace(
        command="registry-boundary",
        path=str(selected),
        format="json",
        require_not_tracked=require_not_tracked,
        require_gitignored=require_gitignored,
    )
    result = support_control.handle_support_control_command(
        args,
        registry_path=registry,
        registry_was_supplied=True,
        print_payload=lambda value, fmt, _render: printed.append((value, fmt)),
        output_format=lambda ns: ns.format,
    )
    assert result == (0 if ok else 1)
    assert calls == [selected]
    assert len(printed) == 1 and printed[0][1] == "json"
    assert printed[0][0]["ok"] is ok
    assert printed[0][0]["future"] == {"retained": None}
    if not ok and require_not_tracked:
        assert printed[0][0]["error"] == "Could not determine whether the registry is tracked by Git."
    if not ok and require_gitignored and not owner_rejected:
        assert "registry_should_be_gitignored" in printed[0][0]["risks"]


@pytest.mark.parametrize("ok", [False, True])
def test_full_registry_inspection_keeps_support_patch_points(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ok: bool,
) -> None:
    from loopx.cli import main
    from loopx.cli_commands import support_control

    registry, runtime = write_command_fixture(tmp_path)
    calls: list[Path] = []
    payload = {"ok": ok, "future": {"unknown": [None, True]}}
    monkeypatch.setattr(support_control, "inspect_registry", lambda path: calls.append(path) or payload)
    printed: list[tuple[dict[str, object], str, str]] = []
    monkeypatch.setattr(support_control, "render_registry_markdown", lambda _value: "preserved renderer")
    monkeypatch.setattr(
        "loopx.cli.print_payload",
        lambda value, fmt, render: printed.append((value, fmt, render(value))),
    )
    assert main(["--registry", str(registry), "--runtime-root", str(runtime), "registry"]) == (
        0 if ok else 1
    )
    assert calls == [registry]
    assert printed == [(payload, "markdown", "preserved renderer")]


def test_outer_controller_write_fence_allows_unowned_goal_and_disabled_controller(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from loopx.entrypoint import main

    for controller, owned_goal in (("0", "perf-goal"), ("1", "other-goal")):
        case_dir = tmp_path / f"c_{controller}_{owned_goal}"
        case_dir.mkdir()
        registry, runtime = write_command_fixture(case_dir)
        monkeypatch.setenv("LOOPX_KUNLUNCODE_OUTER_CONTROLLER", controller)
        monkeypatch.setenv("LOOPX_KUNLUNCODE_OUTER_GOAL_ID", owned_goal)
        monkeypatch.setenv("LOOPX_USAGE_PING", "0")
        argv = [
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime),
            "--format",
            "json",
            "goal-lifecycle",
            "--goal-id",
            "perf-goal",
            "--actor-kind",
            "owner",
            "--operation",
            "stop",
            "--execute",
        ]
        assert main(argv) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["written"] is True and payload["readback"]["verified"] is True
        assert json.loads(registry.read_text(encoding="utf-8"))["goals"][0]["activation"]["state"] == "stopped"


def test_selected_host_mode_plan_does_not_start_processes_or_use_network(tmp_path: Path) -> None:
    script = f"""
import os
import sys
os.environ["LOOPX_USAGE_PING"] = "0"
sys.dont_write_bytecode = True
os.chdir({str(tmp_path)!r})

def reject_activation(event, args):
    assert event not in ("subprocess.Popen", "os.system", "os.posix_spawn", "socket.connect"), event
    if event == "open":
        mode, flags = args[1:3]
        assert not (isinstance(mode, str) and any(c in mode for c in "wax+")), args
        assert not (isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)), args

sys.addaudithook(reject_activation)
from loopx.entrypoint import main
assert main(["host-mode-plan", "--goal-id", "fixture-goal", "--intent", "watch_each_turn",
             "--host-capability", "visible_session", "--host-identity", "codex-cli",
             "--agent-id", "fixture-agent", "--format", "json"]) == 0
assert "loopx.cli" not in sys.modules
"""
    result = run_isolated_script(script)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["selected_connector_id"] == "codex_cli_tui"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("operation", ["list", "show"])
def test_capability_discovery_does_not_activate_providers_and_keeps_disabled_default_off(
    tmp_path: Path,
    operation: str,
) -> None:
    from loopx.extensions.runtime import default_extension_state_file, disable_extension, install_extension
    from tests.capabilities.test_capability_extension_registry import _write_manifest

    provider = tmp_path / "provider.py"
    provider.write_text(f"#!{sys.executable}\nraise SystemExit(0)\n", encoding="utf-8")
    provider.chmod(0o755)
    manifest = _write_manifest(tmp_path / "extension.toml", entrypoint=provider)
    runtime = tmp_path / "runtime"
    state_file = default_extension_state_file(runtime)
    install_extension(manifest, state_file=state_file, execute=True)
    disable_extension("sample-extension", state_file=state_file, execute=True)
    provider.write_text(
        f"#!{sys.executable}\nraise AssertionError('discovery cannot run a provider')\n",
        encoding="utf-8",
    )
    discovery_args = [operation, "sample-report"] if operation == "show" else [operation]

    script = f"""
import json
import os
import sys
os.environ["LOOPX_USAGE_PING"] = "0"
sys.dont_write_bytecode = True
os.chdir({str(tmp_path)!r})

def reject_activation(event, args):
    assert event not in ("subprocess.Popen", "os.system", "os.posix_spawn", "socket.connect"), event
    if event == "open":
        mode, flags = args[1:3]
        assert not (isinstance(mode, str) and any(c in mode for c in "wax+")), args
        assert not (isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)), args

sys.addaudithook(reject_activation)
from loopx.entrypoint import main
assert main([
    "--registry", {str(tmp_path / "absent.json")!r},
    "--runtime-root", {str(runtime)!r},
    "--format", "json", "capability", *{discovery_args!r},
    "--extension-manifest", {str(manifest)!r},
]) == 0
assert "loopx.cli" not in sys.modules
assert "loopx.extensions.capability_admission" not in sys.modules
assert "loopx.history" not in sys.modules
assert "loopx.capabilities.repository_change_window.git_hook" not in sys.modules
assert "loopx.capabilities.repository_change_window.interaction_hook" not in sys.modules
assert "loopx.control_plane.capability_hooks" not in sys.modules
"""
    before = {str(p): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    result = run_isolated_script(script, environment={"PATH": str(tmp_path / "no-node")})
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    if operation == "show":
        assert payload["schema_version"] == "loopx_capability_detail_v0"
        capability = payload["capability"]
    else:
        assert payload["schema_version"] == "loopx_capability_catalog_v0"
        capability = next(
            item for item in payload["capabilities"] if item["id"] == "sample-report"
        )
    assert capability["origin"] == "extension"
    assert capability["provider_state"] == {
        "declared": True,
        "installed": True,
        "enabled": False,
        "ready": False,
    }
    assert {str(p): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before


def test_pr_wait_provider_import_obeys_permission_and_failure_owner() -> None:
    script = """
import importlib.abc
import sys
from pathlib import Path

attempts = []
class UnavailableProvider(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "loopx.capabilities.issue_fix.pr_wait_reconcile":
            attempts.append(fullname)
            raise ImportError("optional observation provider unavailable")

sys.meta_path.insert(0, UnavailableProvider())
from loopx.capabilities.issue_fix import pr_wait_hook

grant = ["external_evidence_poll"]
cases = {
    "denied": [[]],
    "revoked": [grant, []],
    "source-unavailable": [OSError("permission source unavailable")] * 2,
    "recheck-unavailable": [grant, OSError("permission source unavailable")],
    "granted": [grant, grant],
}
for permission, seq in cases.items():
    attempts.clear()
    states = iter(seq)
    checks = []
    def availability(*args):
        value = next(states)
        checks.append(value)
        if isinstance(value, Exception):
            raise value
        return {"effective": value}

    pr_wait_hook._availability = availability
    hook = pr_wait_hook.turn_start_hook(
        registry_path=Path("unused"), runtime_root=Path("unused"),
        goal_id="fixture", agent_id="fixture", available=None,
    )
    assert attempts == [], (permission, attempts)
    if permission == "denied":
        assert hook is None and len(checks) == 1
    else:
        assert hook is not None
        result = hook.producer()
        assert len(checks) == 2
        assert result["external_writes_performed"] is False
        if permission == "granted":
            assert len(attempts) == 1
            assert result["status"] == "failed"
            assert result["error_code"] == "dependency_observation_failed"
            assert result["external_reads_performed"] is None
            assert result["local_private_state_mutated"] is None
            assert result["readback"]["external_read_count"] is None
            assert result["readback"]["state_written"] is None
            assert result["readback"]["error_category"] == "ImportError"
        else:
            assert attempts == []
            assert result["external_reads_performed"] is False
            assert result["local_private_state_mutated"] is False
            assert result["status"] == ("not_applicable" if permission == "revoked" else "unavailable")
            if permission != "revoked":
                assert result["error_code"] == "capability_source_unavailable"
                assert result["readback"]["external_read_count"] == 0
for name in ("pr_wait_reconcile", "pr_lifecycle", "metadata_preview"):
    assert "loopx.capabilities.issue_fix." + name not in sys.modules
assert "loopx.capabilities.content_ops.surface" not in sys.modules
"""
    completed = run_isolated_script(script)
    assert completed.returncode == 0, completed.stderr


# ---------------------------------------------------------------------------
# Lazy-import & entrypoint-vs-full-CLI parity guards (batched for speed)
# ---------------------------------------------------------------------------


def test_version_and_top_level_help_skip_full_cli_import() -> None:
    script = """
import contextlib
import io
import sys

from loopx.entrypoint import main

out_v = io.StringIO()
with contextlib.redirect_stdout(out_v):
    assert main(["--version"]) == 0
assert out_v.getvalue().startswith("loopx ")
assert "loopx.cli_runtime" not in sys.modules
assert "loopx.cli" not in sys.modules

out_h = io.StringIO()
with contextlib.redirect_stdout(out_h):
    assert main([]) == 0
assert out_h.getvalue().startswith("LoopX keeps long-running agent work moving")
assert "loopx.cli" not in sys.modules
"""
    completed = run_isolated_script(script)
    assert completed.returncode == 0, completed.stderr


def test_full_parser_registers_chat_and_release_routes_before_loading_execution() -> None:
    result = run_isolated_script(
        """
import sys
from loopx.cli import build_parser

parser = build_parser()
chat = parser.parse_args(["chat"])
dashboard = parser.parse_args(["dashboard"])
release = parser.parse_args([
    "canary", "release-qualification", "--manifest-json", "receipt.json",
])
assert (chat.host, chat.port) == ("127.0.0.1", 8767)
assert (dashboard.host, dashboard.port) == (chat.host, chat.port)
assert release.canary_command == "release-qualification"
assert release.manifest_json.name == "receipt.json"
assert "loopx.chat.server" not in sys.modules
assert "loopx.control_plane.testing.release_commit_qualification" not in sys.modules
"""
    )
    assert result.returncode == 0, (result.stdout, result.stderr)


def test_filtered_command_reference_lists_controller_readback_only_with_turn() -> None:
    from loopx.help_surface import build_command_reference_payload

    payload = build_command_reference_payload(available_commands={"commands"})
    assert payload["features"]["codex_controller_session_readback"] is False


def test_selected_routes_defer_heavy_subsystems(tmp_path: Path) -> None:
    # 1. Entrypoint routes (`start-goal` preview, `todo plan-batch --schema`, `quota context-read`)
    # keep `loopx.cli` and unrelated heavy subsystems unloaded.
    capture = tmp_path / "decision.json"
    capture.write_text('{"ok": true, "goal_id": "perf-goal"}\n', encoding="utf-8")
    digest = hashlib.sha256(capture.read_bytes()).hexdigest()
    registry, runtime = write_command_fixture(tmp_path)

    results = run_cli_batch(
        "loopx.entrypoint",
        [
            [
                "--runtime-root",
                str(tmp_path / "rt-start"),
                "--format",
                "json",
                "start-goal",
                "--guided",
                "--project",
                str(tmp_path / "start-proj"),
                "--goal-id",
                "fixture",
                "--host-surface",
                "shell",
                "--goal-text",
                "Produce a verified report; preserve 总计.",
            ],
            [
                "--runtime-root",
                str(tmp_path / "rt-schema"),
                "--format",
                "json",
                "todo",
                "plan-batch",
                "--schema",
            ],
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime),
                "--format",
                "json",
                "quota",
                "context-read",
                "--capture-file",
                str(capture),
                "--capture-sha256",
                digest,
            ],
            ["refresh-state", "--help"],
            ["reward", "--help"],
            ["turn", "run-once", "--help"],
        ],
        forbidden_modules=(
            "loopx.cli",
            "loopx.chat.server",
            "loopx.dashboard_launcher",
            "loopx.cli_commands.benchmark_dispatch",
            "loopx.capabilities.issue_fix.workflow_plan",
            "loopx.capabilities.issue_fix.acceptance_loop",
            "loopx.capabilities.periodic_report.post_writeback_hook",
            "loopx.cli_commands.turn_run_once",
            "loopx.control_plane.quota.live_decision",
        ),
        environment={"LOOPX_USAGE_PING": "0"},
    )
    assert all(r["returncode"] == 0 for r in results), results
    assert json.loads(str(results[0]["stdout"]))["guided_transaction"]["writes_now"] is False
    assert not runtime.exists()

    # 2. Importing `loopx.cli_commands` and `loopx.cli_commands.turn` defers heavy subpackages.
    defer_script = """
import sys
import loopx.cli_commands as cmds
import loopx.cli_commands.turn

for mod in (
    "loopx.cli",
    "loopx.cli_commands.benchmark_dispatch",
    "loopx.cli_commands.quota",
    "loopx.cli_commands.explore",
    "loopx.capabilities.agent_turn_recall",
    "loopx.capabilities.reward_memory",
    "loopx.capabilities.issue_fix",
    "loopx.todos",
    "loopx.control_plane.turn_driver.executor",
    "loopx.control_plane.quota.slot_accounting",
):
    assert mod not in sys.modules, f"eager import leaked {mod}"
assert callable(cmds.handle_version_command)
try:
    getattr(cmds, "nonexistent_command_handler")
except AttributeError:
    pass
else:
    raise AssertionError("expected AttributeError for unknown cli_commands export")
"""
    defer_res = run_isolated_script(defer_script)
    assert defer_res.returncode == 0, defer_res.stderr


def test_heartbeat_chain_routes_leave_unselected_capabilities_unloaded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.control_plane.canonical_authority_fixture import (
        initialize_canonical_source_fixture,
    )

    registry, runtime = write_command_fixture(tmp_path)
    state = registry.parent.parent / ".codex/goals/perf-goal/ACTIVE_GOAL_STATE.md"
    initialize_canonical_source_fixture(runtime, "perf-goal", state_path=state, provider="sqlite")
    base = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]
    cases = [
        [
            *base,
            "heartbeat-prompt",
            "--thin",
            "--codex-app",
            "--goal-id",
            "perf-goal",
            "--agent-id",
            "perf-agent",
            "--agent-scope",
            "fixture",
            "--available-capability",
            "shell",
        ],
        [
            *base,
            "quota",
            "should-run",
            "--goal-id",
            "perf-goal",
            "--agent-id",
            "perf-agent",
            "--available-capability",
            "shell",
            "--codex-app",
            "--turn-instance-id",
            "2026-10-31T00:00:00Z",
        ],
        [*base, "status", "--goal-id", "perf-goal"],
        [*base, "agent-context", "--goal-id", "perf-goal", "--agent-id", "perf-agent", "--phase", "before_plan"],
        [
            *base,
            "refresh-state",
            "--goal-id",
            "perf-goal",
            "--agent-id",
            "perf-agent",
            "--next-action",
            "Continue bounded fixture work.",
            "--no-global-sync",
            "--dry-run",
        ],
    ]
    results = run_cli_batch(
        "loopx.entrypoint",
        cases,
        forbidden_modules=(
            "loopx.cli",
            "loopx.chat.manager",
            "loopx.chat.agent",
            "loopx.chat.store",
            "loopx.capabilities.issue_fix.pr_wait_reconcile",
            "loopx.capabilities.explore.result_log",
            "loopx.capabilities.progress_review.receipt",
            "loopx.capabilities.multi_subagent.native_child_receipts",
            "loopx.doctor",
        ),
        environment={"LOOPX_USAGE_PING": "0"},
    )
    assert all(r["returncode"] == 0 for r in results), results
    assert all(json.loads(str(r["stdout"]))["ok"] is True for r in results)


def test_selected_subcommand_errors_keep_full_diagnostics_without_loading_the_facade() -> None:
    cases = [
        ["registry", "--limit", "not-a-number"],
        ["history", "--limit", "invalid"],
        ["canary", "--bad-flag"],
        ["canary", "profiles", "--format", "bad"],
        ["canary", "release-qualification"],
    ]
    env = {"LOOPX_USAGE_PING": "0"}
    selected = run_cli_batch("loopx.entrypoint", cases, forbidden_modules=("loopx.cli",), environment=env)
    assert all(result["returncode"] == 2 and result["stderr"] for result in selected)
    assert selected == run_cli_batch("loopx.cli", cases, environment=env)


def test_automation_cadence_uses_existing_cli_without_loading_full_facade(tmp_path: Path) -> None:
    registry, runtime = write_command_fixture(tmp_path)
    prefix = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]
    cases = [
        ["automation-cadence", "--help"],
        [*prefix, "automation-cadence", "--goal-id", "unregistered"],
        [*prefix, "automation-cadence", "--goal-id", "perf-goal", "--execute"],
    ]
    selected = run_cli_batch("loopx.entrypoint", cases, forbidden_modules=("loopx.cli", "loopx.chat"))
    assert selected == run_cli_batch("loopx.cli", cases)


def test_selected_parser_and_diagnostic_parity_with_full_cli(tmp_path: Path) -> None:
    invalid_manifest = tmp_path / "invalid.toml"
    invalid_manifest.write_text("not valid TOML [", encoding="utf-8")
    cap_prefix = [
        "--registry",
        str(tmp_path / "absent.json"),
        "--runtime-root",
        str(tmp_path / "runtime"),
        "capability",
    ]
    argv_cases: list[list[str]] = [
        ["preset", "--help"],
        ["preset", "show", "unknown-preset"],
        ["preset", "list", "--unknown"],
        # Version & registry parser diagnostics
        ["version", "--help"],
        ["version", "--unknown-option"],
        ["version", "--format", "yaml"],
        ["--for", "json", "version"],
        ["--cli-bin", "", "version"],
        ["--format", "unknown", "lark-inbox", "drain"],
        ["--cli-bin", "", "lark-inbox", "drain"],
        ["registry", "--format", "json"],
        ["registry", "--unknown"],
        ["registry-boundary", "--require-not-tr"],
        ["--reg", "unused", "registry"],
        # Lifecycle, prequota, doctor, admin, status, todo, quota, task-lease, delegation, turn
        ["bootstrap", "--help"],
        ["connect", "--max-children", "invalid"],
        ["configure-goal", "--help"],
        ["heartbeat-prequota", "--help"],
        ["heartbeat-prequota"],
        ["heartbeat-prequota", "-g", "goal", "-a", "agent", "--fetch-timeout-seconds", "bad"],
        ["heartbeat-prequota", "--goal-i", "goal", "-a", "agent"],
        ["refresh-state", "--goal-id", "goal", "--delivery-outcome", "invalid"],
        ["checkpoint-context", "--help"],
        ["read-only-map", "--help"],
        ["reward", "--help"],
        ["operator-gate", "--help"],
        ["commands", "--help"],
        ["doctor", "--help"],
        ["doctor", "--agent-type", "unknown-host"],
        ["authority-archive", "upgrade", "--execute", "--require-current"],
        ["extension", "install"],
        ["slash-commands", "--surface", "unknown-host"],
        ["check", "--help"],
        ["status", "--unknown-option"],
        ["diagnose", "--help"],
        ["review-packet", "--help"],
        ["todo", "list"],
        ["quota", "unknown-command"],
        ["task-lease", "unknown-action"],
        ["task-lease", "renew", "--goal-id", "goal", "--todo-id", "todo", "--ttl-seconds", "bad"],
        ["delegation", "inspect", "--unknown-option"],
        ["manager-inbox", "acknowledge", "--decision", "unknown-decision"],
        ["turn", "run-once", "--exec"],
        ["turn", "unknown-command"],
        ["goal-portfolio", "--manager-view", "unknown"],
        ["global-summary", "--limit", "invalid"],
        ["agent-context", "--goal-id", "goal", "--agent-id", "agent", "--phase", "unknown"],
        ["agent-directory", "--help"],
        ["agent-capabilities", "--help"],
        ["goal-acceptance", "unknown-action", "--goal-id", "goal"],
        ["goal-lifecycle", "--goal-id", "goal", "--operation", "unknown"],
        # Handoff, host-mode-plan, capability, history, guided core, full-install commands
        ["handoff"],
        ["handoff", "inspect", "--format", "yaml"],
        ["handoff-mode", "set", "--mode", "invalid"],
        ["host-mode-plan"],
        ["host-mode-plan", "--goal-id", "fixture-goal", "--host-identity", "unknown"],
        [*cap_prefix, "list", "--unknown"],
        [*cap_prefix, "show", "absent-capability"],
        [*cap_prefix, "inspect", "--goal-id", ""],
        [*cap_prefix, "list", "--extension-manifest", str(invalid_manifest)],
        ["history", "unknown-action"],
        ["history", "--limit", "invalid"],
        ["history", "--agent-i", "agent"],
        ["start-goal", "--guided", "--goal-text", "完整 goal", "--host-surface", "unsupported"],
        ["register-agent", "--help"],
        ["bind-agent-thread", "--help"],
        ["explore", "--help"],
        ["canary", "--help"],
        ["canary", "--unknown-flag"],
        ["pr-review", "--help"],
        ["pr-review", "--unknown-flag"],
        ["benchmark", "--help"],
        ["issue-fix", "--help"],
        ["deepresearch", "--help"],
        ["external-evidence", "--help"],
        ["agent-turn-recall", "--help"],
        ["chat", "--help"],
        ["chat-endpoint", "--help"],
        ["dashboard", "--help"],
    ]
    env = {"LOOPX_USAGE_PING": "0"}
    selected = run_cli_batch("loopx.entrypoint", argv_cases, environment=env)
    full = run_cli_batch("loopx.cli", argv_cases, environment=env)
    assert selected == full
    assert not (tmp_path / "runtime").exists()


def test_selected_read_and_refusal_parity_without_loading_full_cli(tmp_path: Path) -> None:
    registry, runtime = write_command_fixture(tmp_path)
    empty_registry = tmp_path / "empty_registry.json"
    empty_runtime = tmp_path / "empty_runtime"
    empty_runtime.mkdir()
    empty_registry.write_text(
        json.dumps({"goals": [], "common_runtime_root": str(empty_runtime)}), encoding="utf-8"
    )
    row_path = tmp_path / "row.json"
    row_path.write_text("[]", encoding="utf-8")
    host_home = tmp_path / "host-home"
    host_home.mkdir()

    base = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]
    empty_base = [
        "--registry",
        str(empty_registry),
        "--runtime-root",
        str(empty_runtime),
        "--format",
        "json",
    ]
    cases = [
        [*base, "registry"],
        [*base, "registry-boundary"],
        [*base, "preset", "list"],
        ["preset", "show", "pr-watch", "--cli-bin", "my loopx"],
        ["--registry", str(tmp_path / "missing.json"), "--runtime-root", str(runtime), "--format", "json", "registry"],
        [*empty_base, "goal-portfolio"],
        [*empty_base, "global-summary"],
        [*base, "host-mode-plan", "--goal-id", "perf-goal", "--intent", "unsupported-intent"],
        [*base, "manager-inbox", "report", "--request-id", "a" * 64, "--reply-text", "ok", "--goal-id", "perf-goal", "--agent-id", "perf-agent"],
        [*base, "handoff", "inspect"],
        [*base, "handoff-mode", "migrate", "--goal-id", "perf-goal"],
        [*base, "refresh-state", "--dry-run", "--goal-id", "missing-goal"],
        [*base, "goal-acceptance", "inspect", "--goal-id", "missing-goal"],
        [*base, "goal-lifecycle", "--goal-id", "perf-goal", "--operation", "stop", "--execute"],
        [*base, "task-lease", "renew", "--goal-id", "perf-goal", "--todo-id", "todo_cli_dispatch"],
        [*base, "explore", "turn-context", "--goal-id", "perf-goal", "--agent-id", "perf-agent"],
        [*base, "heartbeat-prequota", "--goal-id", "perf-goal", "--agent-id", "perf-agent"],
        [*base, "history", "--agent-id", "perf-agent"],
        [*base, "history", "--evidence-ref", "absent", "--goal-id", "perf-goal"],
        [
            "--registry",
            str(tmp_path / "new-proj/.loopx/registry.json"),
            "--runtime-root",
            str(tmp_path / "new-rt"),
            "--format",
            "json",
            "connect",
            "--project",
            str(tmp_path / "new-proj"),
            "--objective",
            "Write and validate one artifact.",
            "--goal-id",
            "preview-goal",
            "--no-global-sync",
            "--dry-run",
        ],
        [
            "--registry",
            str(registry),
            "--runtime-root",
            str(empty_runtime),
            "--format",
            "json",
            "slash-commands",
            "--install",
            "--dry-run",
            "--surface",
            "codex",
            "--codex-home",
            str(host_home / ".codex"),
        ],
        ["canary", "profiles", "--format", "json"],
        [
            "benchmark",
            "experiment-board-upsert",
            "--goal-id",
            "fixture",
            "--project",
            str(tmp_path),
            "--row-json",
            str(row_path),
            "--format",
            "json",
        ],
    ]
    before = {str(p.relative_to(tmp_path)): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    env = {
        "HOME": str(host_home),
        "USERPROFILE": str(host_home),
        "CODEX_HOME": str(host_home / ".codex"),
        "LOOPX_USAGE_PING": "0",
    }
    selected = run_cli_batch("loopx.entrypoint", cases, forbidden_modules=("loopx.cli",), environment=env)
    full = run_cli_batch("loopx.cli", cases, environment=env)

    volatile_ts_keys = {
        "collected_at",
        "collection_completed_at",
        "generated_at",
        "observed_at",
        "served_at",
        "last_read_at",
        "updated_at",
    }

    def _scrub_volatile(obj: object) -> object:
        if isinstance(obj, dict):
            cleaned: dict[str, object] = {}
            for k, v in obj.items():
                if k in volatile_ts_keys and isinstance(v, str) and v:
                    cleaned[k] = "<timestamp>"
                elif k == "snapshot_id" and isinstance(v, str):
                    assert v.startswith("sha256:") and len(v.removeprefix("sha256:")) == 64
                    cleaned[k] = "<sha256>"
                else:
                    cleaned[k] = _scrub_volatile(v)
            return cleaned
        if isinstance(obj, list):
            return [_scrub_volatile(item) for item in obj]
        return obj

    def _normalize_batch_row(row: dict[str, object]) -> dict[str, object]:
        out = dict(row)
        stdout = str(out.get("stdout") or "")
        if stdout.startswith("{"):
            payload = json.loads(stdout)
            if envelope := payload.get("projection_envelope"):
                # Independent CLI runs can cross a second boundary. Check each
                # age against its own clock and still compare status and alerts.
                served = datetime.fromisoformat(envelope["served_at"])
                for source in envelope["sources"]:
                    last_read = source["last_read_at"]
                    if last_read is None:
                        assert source["staleness_seconds"] is None
                        continue
                    elapsed = served - datetime.fromisoformat(last_read)
                    age = source["staleness_seconds"]
                    assert type(age) is int and age == max(0, int(elapsed.total_seconds()))
                    source["staleness_seconds"] = "<verified age>"
            out["stdout"] = json.dumps(_scrub_volatile(payload), sort_keys=True)
        return out

    assert [_normalize_batch_row(r) for r in selected] == [_normalize_batch_row(r) for r in full]
    after = {
        str(p.relative_to(tmp_path)): p.read_bytes()
        for p in tmp_path.rglob("*")
        if p.is_file() and not p.name.endswith(".guard.lock")
    }
    assert after == before
    assert not runtime.exists()
    assert not list(host_home.iterdir())


def test_history_reader_preserves_scope_chronology_and_limit(tmp_path: Path) -> None:
    registry, runtime = write_command_fixture(tmp_path)
    index = runtime / "goals/perf-goal/runs/index.jsonl"
    index.parent.mkdir(parents=True)
    rows = [
        {
            "goal_id": "perf-goal",
            "agent_id": "perf-agent",
            "generated_at": "2026-08-19T00:30:00+08:00",
            "classification": "offset-earlier",
        },
        {
            "goal_id": "perf-goal",
            "agent_id": "perf-agent",
            "generated_at": "2026-08-18T17:00:00Z",
            "classification": "utc-later",
        },
        {
            "goal_id": "perf-goal",
            "agent_id": "other-agent",
            "generated_at": "2026-08-18T18:00:00Z",
            "classification": "other-lane",
        },
    ]
    index.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    argv = [
        "--registry=" + str(registry),
        "--runtime-root=" + str(runtime),
        "--format",
        "json",
        "history",
        "--goal-id",
        "perf-goal",
        "--agent-id",
        "perf-agent",
        "--limit",
        "1",
    ]
    selected = run_cli_main(
        "loopx.entrypoint", argv, forbidden_modules=("loopx.cli",), environment={"LOOPX_USAGE_PING": "0"}
    )
    full = run_cli_main("loopx.cli", argv, environment={"LOOPX_USAGE_PING": "0"})
    assert selected.returncode == full.returncode == 0, (selected.stderr, full.stderr)
    assert selected.stdout == full.stdout
    assert "other-lane" not in selected.stdout
    payload = json.loads(selected.stdout)
    assert [row["classification"] for row in payload["runs"]] == ["utc-later"]
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize(
    ("provider", "observation"),
    [
        ("sqlite", "off"),
        ("sqlite", "merged"),
        ("file", "degraded"),
    ],
)
def test_prequota_real_authority_observation_and_zero_quota(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    provider: str,
    observation: str,
) -> None:
    from loopx.capabilities.issue_fix import pr_lifecycle
    from loopx.entrypoint import main
    from loopx.rollout_event_log import load_rollout_events, rollout_event_log_path
    from loopx.todos import add_goal_todo, list_goal_todos
    from tests.control_plane.canonical_authority_fixture import (
        promoted_create_fixture,
    )

    registry, runtime, _ = promoted_create_fixture(tmp_path, provider=provider)
    config = json.loads(registry.read_text(encoding="utf-8"))
    config["goals"][0]["quota"] = {"compute": 0}
    if observation != "off":
        config["goals"][0]["available_capabilities"] = ["external_evidence_poll"]
    registry.write_text(json.dumps(config), encoding="utf-8")
    todo_id = add_goal_todo(
        registry_path=registry,
        goal_id="goal-a",
        role="agent",
        claimed_by="agent-a",
        text="保留原始工作\n与 opaque data",
        resume_when="pr_merged:owner/repo#42",
    )["todo_id"]
    before = list_goal_todos(registry_path=registry, goal_id="goal-a", todo_id=todo_id)["todo"]
    calls: list[object] = []

    def fetch(reference: object, **_kwargs: object) -> dict[str, str]:
        calls.append(reference)
        if observation == "off":
            pytest.fail("an unconfigured observation must not fetch metadata")
        if observation == "degraded":
            raise subprocess.TimeoutExpired("synthetic-provider", 1)
        return {
            "state": "MERGED",
            "mergedAt": "2026-10-01T00:00:00Z",
            "url": "https://github.com/owner/repo/pull/42",
        }

    monkeypatch.setattr(pr_lifecycle, "fetch_github_pr_lifecycle_payload", fetch)
    monkeypatch.setenv("LOOPX_KUNLUNCODE_OUTER_CONTROLLER", "1")
    monkeypatch.setenv("LOOPX_KUNLUNCODE_OUTER_GOAL_ID", "goal-a")
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    argv = [
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime),
        "--format",
        "json",
        "heartbeat-prequota",
        "-g",
        "goal-a",
        "-a",
        "agent-a",
    ]
    assert main(argv) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["continue_to_quota"] is True
    assert payload["quota_spend_required"] is False
    assert payload["degraded"] is (observation == "degraded")
    assert len(calls) == (0 if observation == "off" else 1)
    after = list_goal_todos(registry_path=registry, goal_id="goal-a", todo_id=todo_id)["todo"]
    for field in ("text", "status", "claimed_by", "resume_when", "required_write_scopes"):
        assert after.get(field) == before.get(field)
    assert after.get("resume_ready", False) is (observation == "merged")
    events = load_rollout_events(rollout_event_log_path(runtime, "goal-a"))
    assert not any(e["event_kind"] in {"quota_spend", "todo_complete"} for e in events)
    assert main(argv) == 0
    replay = json.loads(capsys.readouterr().out)
    assert replay["continue_to_quota"] is True and replay["quota_spend_required"] is False
    assert len(calls) == (0 if observation == "off" else 1)


def test_split_unknown_command_keeps_full_diagnostic_without_importing_providers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    import base64
    from importlib.metadata import PathDistribution

    from loopx import cli_runtime, python_install_owner
    from loopx.cli import build_parser

    parser = build_parser()
    commands = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    content = json.dumps(list(commands.choices)).encode()
    index = tmp_path / "loopx/cli-command-order.json"
    index.parent.mkdir()
    index.write_bytes(content)
    info = tmp_path / "loopx_cli_compat-1.dist-info"
    info.mkdir()
    digest = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).rstrip(b"=").decode()
    (info / "RECORD").write_text(f"loopx/cli-command-order.json,sha256={digest},{len(content)}\n")
    monkeypatch.setattr(python_install_owner, "distribution", lambda name: PathDistribution(info))
    monkeypatch.setattr(python_install_owner, "inspect_cli_compatibility_distribution", lambda: {"ready": True})
    monkeypatch.setattr(cli_runtime, "_standalone_core", lambda: True)
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")

    def parsed_exit(parse, argv, code=2):
        with pytest.raises(SystemExit) as error:
            parse(argv)
        assert error.value.code == code
        return capsys.readouterr()

    with monkeypatch.context() as blocked:
        blocked.setitem(sys.modules, "loopx.cli", None)
        assert parsed_exit(cli_runtime.main, ["goal", "show"]) == parsed_exit(
            parser.parse_args, ["goal", "show"],
        )
        for prefix in ([], ["--format=json"], ["--format", "bad"]):
            argv = [*prefix, "no-such-command", "--help"]
            assert parsed_exit(cli_runtime.main, argv) == parsed_exit(parser.parse_args, argv)
        # A rejected global option can reach compatibility parsing without
        # a command. Keep the full usage text without loading its handlers.
        for argv in (["--registry"], ["--unknown"], ["--", "no-such-command"]):
            assert parsed_exit(cli_runtime._run_full_cli, argv) == parsed_exit(parser.parse_args, argv)

    # An unknown option can hide a known command from the initial route scan.
    # Its argument errors and help still belong to the complete parser.
    for tail, code in [(["list", "--format", "json"], 2), (["--help"], 0)]:
        argv = ["--bad", "preset", *tail]
        assert parsed_exit(cli_runtime._run_full_cli, argv, code) == parsed_exit(parser.parse_args, argv, code)

    # A truncated but valid JSON list must not hide a real command.
    index.write_bytes(b'["version"]')
    assert cli_runtime.main(["preset", "list", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["presets"]


def test_cli_runtime_version_skips_effect_runtime() -> None:
    result = run_cli_main(
        "loopx.cli_runtime", ["version", "--format", "json"],
        forbidden_modules=("loopx.cli", "loopx.control_plane.effect_runtime"),
        environment={"LOOPX_USAGE_PING": "0"},
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["schema_version"] == "loopx_version_v0"


@pytest.mark.parametrize("assembly", ["core", "complete", "missing-dependency", "invalid-metadata"])
def test_split_cli_uses_the_same_gate_for_discovery_and_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], assembly: str,
) -> None:
    from loopx import cli_runtime, python_install_owner

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    monkeypatch.setattr(cli_runtime, "_standalone_core", lambda: True)
    ready = assembly == "complete"
    state = {"installed": assembly != "core", "ready": ready, "distribution": "loopx-cli-compat"}
    if assembly == "missing-dependency":
        state["unavailable_dependencies"] = ["loopx-workspace==2.4.3rc1", "loopx-capability-research==2.4.3rc1"]
    monkeypatch.setattr(python_install_owner, "inspect_cli_compatibility_distribution", lambda: state)

    assert cli_runtime.main(["--help"]) == 0
    assert ("loopx preset list" in capsys.readouterr().out) is ready

    assert cli_runtime.main(["commands", "--format", "json"]) == 0
    reference = json.loads(capsys.readouterr().out)
    paths = {entry["command"] for group in reference["groups"] for entry in group["commands"]}
    assert ("loopx preset list" in paths) is ready

    for argv, detail in [
        (["--bad-global", "performance-diagnosis", "inspect", "--profile-json", "missing"], "--bad-global"),
        (["--format=json", "--bad-global", "version"], "--bad-global"),
        (["-", "version"], "invalid choice"),
        (["-1", "version"], "invalid choice"),
        (["--format", "yaml", "--bad-global", "version"], "invalid choice"),
        (["--registry"], "expected one argument"),
        (["performance-diagnosis", "unknown"], "invalid choice"),
        (["performance-diagnosis", "inspect"], "--profile-json"),
        (["performance-diagnosis", "inspect", "--profile-json", "missing", "--unknown"], "--unknown"),
    ]:
        with pytest.raises(SystemExit) as invalid:
            cli_runtime.main(argv)
        assert invalid.value.code == 2
        error = capsys.readouterr().err
        assert detail in error and "unavailable in the standalone core" not in error
        assert "choose from )" not in error
        if argv == ["--registry"]:
            assert "{}" not in error
            assert "COMMAND" in error.upper()

    with monkeypatch.context() as local:
        local.setattr(cli_runtime, "_run_full_cli", lambda *a, **kw: pytest.fail("unexpected full parser"))
        with pytest.raises(SystemExit) as missing:
            cli_runtime.main(["performance-diagnosis", "inspect"])
        assert missing.value.code == 2
        assert "--profile-json" in capsys.readouterr().err

    arguments = ["preset", "list", "--format", "json"]
    if ready:
        monkeypatch.setattr(cli_runtime, "_run_full_cli", lambda _: pytest.fail("preset loaded the full parser"))
        assert cli_runtime.main(arguments) == 0
        assert json.loads(capsys.readouterr().out)["presets"]
    else:
        with pytest.raises(SystemExit) as refused:
            cli_runtime.main(arguments)
        assert refused.value.code == 2
        error = capsys.readouterr().err
        assert "COMMAND" in error and "{}" not in error
        if assembly == "core":
            assert "unavailable in the standalone core" in error
        else:
            assert "standalone core" not in error
            assert "loopx-cli-compat" in error and "doctor" in error
            if assembly == "missing-dependency":
                assert "loopx-workspace==2.4.3rc1" in error
                assert "loopx-capability-research==2.4.3rc1" in error
