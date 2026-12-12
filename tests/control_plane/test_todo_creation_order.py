from __future__ import annotations

from collections.abc import Sequence
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

STEPS = [f"step {number} of the export" for number in range(1, 7)]
_POWERSHELL_SINGLE_QUOTES = "'\u2018\u2019\u201a\u201b"

# Runs the real CLI with only the Todo creation clock pinned, so several Todos
# can be created at distinct microseconds inside one millisecond.
_PINNED_CLOCK_CLI = (
    "import os, sys\n"
    "from loopx.control_plane.todos import provider_create\n"
    "pinned = os.environ.get('LOOPX_TEST_TODO_CREATED_AT')\n"
    "if pinned:\n"
    "    provider_create.now_local = lambda: pinned\n"
    "from loopx.entrypoint import main\n"
    "sys.argv[0] = 'loopx'\n"
    "raise SystemExit(main())\n"
)


def _loopx(runtime: Path, project: Path, *arguments: str, created_at: str | None = None) -> str:
    environment = {**os.environ, "LOOPX_USAGE_PING": "0"}
    if created_at is not None:
        environment["LOOPX_TEST_TODO_CREATED_AT"] = created_at
    result = subprocess.run(
        [sys.executable, "-c", _PINNED_CLOCK_CLI, "--runtime-root", str(runtime), *arguments],
        cwd=project, capture_output=True, text=True, timeout=120, env=environment,
    )
    assert result.returncode == 0, (arguments, result.stdout, result.stderr)
    return result.stdout


def _goal(
    tmp_path: Path,
    created_at: Sequence[str | None],
    *,
    steps: list[str] | None = None,
    operation_ids: list[str] | None = None,
) -> tuple[Path, Path, list[str]]:
    chosen = list(STEPS if steps is None else steps)
    if len(created_at) != len(chosen) or (operation_ids is not None and len(operation_ids) != len(chosen)):
        raise AssertionError("creation times and operation ids must align with steps")
    project, runtime = tmp_path / "project", tmp_path / "runtime"
    project.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    _loopx(runtime, project, "bootstrap", "--project", ".", "--goal-id", "order-goal",
           "--objective", "Ship an export", "--adapter-kind", "read_only_project_map_v0",
           "--adapter-status", "connected-read-only")
    _loopx(runtime, project, "register-agent", "--goal-id", "order-goal", "--agent-id", "dev-a",
           "--require-new", "--execute")
    for index, step in enumerate(chosen):
        identity = ("--operation-id", operation_ids[index]) if operation_ids is not None else ()
        _loopx(runtime, project, "todo", "add", "--goal-id", "order-goal", "--project", ".",
               "--role", "agent", "--claimed-by", "dev-a", "--task-class", "advancement_task",
               "--action-kind", "implement", "--text", f"[P1] {step}", "--execute", *identity,
               created_at=created_at[index])
    return project, runtime, chosen


def _split_powershell_command(command: str) -> list[str]:
    """Decode argv rendered by loopx.install_contract.render_host_cli_command."""
    text = command.strip()
    if text.startswith("&") and len(text) > 1 and text[1].isspace():
        text = text[1:].lstrip()
    tokens: list[str] = []
    index = 0
    length = len(text)
    while index < length:
        while index < length and text[index].isspace():
            index += 1
        if index >= length:
            break
        if text[index] == "'":
            index += 1
            chars: list[str] = []
            closed = False
            while index < length:
                ch = text[index]
                if ch in _POWERSHELL_SINGLE_QUOTES:
                    if index + 1 < length and text[index + 1] == ch:
                        chars.append(ch)
                        index += 2
                        continue
                    if ch == "'":
                        index += 1
                        closed = True
                        break
                    raise ValueError(f"unescaped PowerShell single quote {ch!r} in {command!r}")
                chars.append(ch)
                index += 1
            if not closed:
                raise ValueError(f"unterminated PowerShell literal in {command!r}")
            if index < length and not text[index].isspace():
                raise ValueError(f"unexpected character after PowerShell literal in {command!r}")
            tokens.append("".join(chars))
        else:
            start = index
            while index < length and not text[index].isspace():
                index += 1
            tokens.append(text[start:index])
    return tokens


def _reader_argv(command: str, *, host_os: str | None = None) -> list[str]:
    # The quota reader is a host shell command: POSIX uses shlex.join while
    # Windows uses render_host_cli_command's PowerShell syntax (& '...' '...').
    platform_name = os.name if host_os is None else host_os
    argv = shlex.split(command) if platform_name == "posix" else _split_powershell_command(command)
    if not argv:
        raise AssertionError(f"empty quota reader command: {command!r}")
    return [sys.executable, *argv[1:]]


def _read_quota_selected_step(command: str, project: Path, *, host_os: str | None = None) -> str:
    if host_os is None and sys.platform == "win32":
        shell = shutil.which("pwsh") or shutil.which("powershell")
        invocation = (
            [shell, "-NoProfile", "-Command", f"{command}; exit $LASTEXITCODE"]
            if shell is not None
            else _reader_argv(command, host_os="nt")
        )
    else:
        invocation = _reader_argv(command, host_os=host_os)
    reader = subprocess.run(
        invocation,
        cwd=project, capture_output=True, text=True, timeout=120,
        env={**os.environ, "LOOPX_USAGE_PING": "0"},
    )
    assert reader.returncode == 0, reader.stderr
    selected = re.search(r'quota_selected_todo_v0.{0,400}?\[P1\] (step \d of the export)', reader.stdout)
    assert selected is not None, reader.stdout[:2000]
    return selected.group(1)


def _orders(project: Path, runtime: Path, steps: list[str]) -> tuple[list[str], list[str], str, list[str]]:
    listed = json.loads(_loopx(runtime, project, "--format", "json", "todo", "list", "--goal-id", "order-goal"))
    assert listed["source"] == "sqlite_v0"
    titles = [todo["title"] for todo in listed["todos"]]
    ids = [todo["todo_id"] for todo in listed["todos"]]

    quota = json.loads(_loopx(runtime, project, "--format", "json", "quota", "should-run",
                              "--goal-id", "order-goal", "--agent-id", "dev-a", "--runtime-profile", "codex_cli"))
    selected = _read_quota_selected_step(quota["first_read_command"], project)

    _loopx(runtime, project, "refresh-state", "--goal-id", "order-goal", "--project", ".")
    state = (project / ".loopx" / "goals" / "order-goal" / "ACTIVE_GOAL_STATE.md").read_text(encoding="utf-8")
    projected = sorted(steps, key=lambda step: state.index(f"[P1] {step}"))
    return titles, ids, selected, projected


def test_equal_priority_todos_keep_the_order_they_were_written(tmp_path: Path) -> None:
    # Canonical providers key Todos by a content-hash id. A planner's steps of
    # one priority must still be listed, recommended and projected in the order
    # they were written, not in id order.
    titles, _, selected, projected = _orders(*_goal(tmp_path, [None] * len(STEPS)))
    assert titles == STEPS
    assert selected == STEPS[0]
    assert projected == STEPS


def test_creation_order_keeps_microseconds_within_one_millisecond(tmp_path: Path) -> None:
    # The creation path stores microseconds. Distinct instants inside one
    # millisecond must order the same way for the list, quota and Markdown.
    instants = [f"2026-12-03T16:48:27.000{micro}+08:00" for micro in (100, 250, 400, 550, 700, 900)]
    titles, _, selected, projected = _orders(*_goal(tmp_path, instants))
    assert titles == STEPS
    assert selected == STEPS[0]
    assert projected == STEPS


def test_same_millisecond_creation_order_beats_reversed_todo_ids(tmp_path: Path) -> None:
    # These operation ids hash to Todo ids in the opposite order of the two
    # production microsecond timestamps below. Id order would list the later
    # write first; list, quota and Markdown must keep the earlier instant first.
    steps = ["step 1 of the export", "step 2 of the export"]
    operation_ids = ["op-7101", "op-10529"]
    instants = ["2026-12-03T16:48:27.000100+08:00", "2026-12-03T16:48:27.000900+08:00"]
    expected = ["todo_" + hashlib.sha256(operation.encode()).hexdigest()[:24] for operation in operation_ids]
    assert expected == sorted(expected, reverse=True)
    titles, ids, selected, projected = _orders(*_goal(
        tmp_path, instants, steps=steps, operation_ids=operation_ids,
    ))
    assert ids == expected
    assert titles == steps
    assert selected == steps[0]
    assert projected == steps


def test_quota_reader_keeps_a_path_that_contains_spaces(tmp_path: Path) -> None:
    spaced = tmp_path / "goal root"
    spaced.mkdir()
    titles, _, selected, projected = _orders(*_goal(spaced, [None] * len(STEPS)))
    assert titles == STEPS
    assert selected == STEPS[0]
    assert projected == STEPS


def test_windows_rendered_quota_reader_reads_back_reversed_todo_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Exercise the real PowerShell renderer (loopx.install_contract.render_host_cli_command)
    # against a real SQLite capture with reversed Todo IDs plus spaces and an apostrophe in
    # the path, ensuring the Windows branch never leaks literal single quotes into Python argv.
    from loopx import install_contract

    spaced = tmp_path / "goal's root"
    spaced.mkdir()
    steps = ["step 1 of the export", "step 2 of the export"]
    operation_ids = ["op-7101", "op-10529"]
    instants = ["2026-12-03T16:48:27.000100+08:00", "2026-12-03T16:48:27.000900+08:00"]
    expected = ["todo_" + hashlib.sha256(operation.encode()).hexdigest()[:24] for operation in operation_ids]
    assert expected == sorted(expected, reverse=True)

    project, runtime, _ = _goal(spaced, instants, steps=steps, operation_ids=operation_ids)
    quota = json.loads(_loopx(runtime, project, "--format", "json", "quota", "should-run",
                              "--goal-id", "order-goal", "--agent-id", "dev-a", "--runtime-profile", "codex_cli"))
    base_argv = _reader_argv(quota["first_read_command"])
    assert base_argv[1:3] == ["-m", "loopx.entrypoint"]

    monkeypatch.setattr(install_contract, "_is_windows_host", lambda: True)
    quoted_exec = install_contract.render_host_cli_command([r"C:\Program Files\Python\python.exe", *base_argv[1:]])
    bare_exec = install_contract.render_host_cli_command(["python", *base_argv[1:]])
    assert quoted_exec.startswith("& 'C:\\Program Files\\Python\\python.exe' '-m' 'loopx.entrypoint'")
    assert bare_exec.startswith("python '-m' 'loopx.entrypoint'")
    assert "goal''s root" in quoted_exec

    for windows_command in (quoted_exec, bare_exec):
        with monkeypatch.context() as win_env:
            win_env.setattr(os, "name", "nt")
            parsed = _reader_argv(windows_command)
        assert parsed == base_argv
        assert "'-m'" not in parsed
        reference_path = Path(parsed[parsed.index("--reference-file") + 1])
        assert reference_path.is_file()
        assert _read_quota_selected_step(windows_command, project, host_os="nt") == steps[0]


def test_creation_time_fallbacks_match_the_read_codec() -> None:
    # Same fixture the TypeScript read assigns positions for: one instant in two
    # spellings, then missing, blank, invalid, and non-string values. Markdown
    # orders that as time, then todo_id.
    from loopx.control_plane.todos.machine_section_projection import _record_sort_key

    records: list[dict[str, object]] = [
        {"todo_id": "todo_f", "created_at": 123},
        {"todo_id": "todo_e", "created_at": "   "},
        {"todo_id": "todo_d", "created_at": "not a time"},
        {"todo_id": "todo_c"},
        {"todo_id": "todo_b", "created_at": "2026-12-03T17:00:00+08:00"},
        {"todo_id": "todo_a", "created_at": "  2026-12-03T09:00:00Z  "},
        {"todo_id": "todo_ffff", "created_at": "2026-12-03T16:48:27.000100+08:00"},
        {"todo_id": "todo_0000", "created_at": "2026-12-03T16:48:27.000900+08:00"},
    ]
    assert [row["todo_id"] for row in sorted(records, key=_record_sort_key)] == [
        "todo_ffff", "todo_0000", "todo_a", "todo_b", "todo_c", "todo_d", "todo_e", "todo_f",
    ]
