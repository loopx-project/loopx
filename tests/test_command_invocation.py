from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess

import pytest

from loopx.command_invocation import (
    command_argv,
    current_loopx_cli_argv,
    explicit_global_cli_argv,
    pin_cli_path,
    resolve_command_path,
)


def test_explicit_global_cli_argv_preserves_explicit_sources_and_omits_defaults(
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace
    from loopx.command_invocation import loopx_cli_route

    default_args = SimpleNamespace(registry=str(tmp_path / ".loopx" / "registry.json"), runtime_root=None)
    assert explicit_global_cli_argv(
        default_args,
        registry_path=tmp_path / ".loopx" / "registry.json",
        registry_was_supplied=False,
        env={},
    ) == ["loopx"]

    reg = tmp_path / "custom" / "registry.json"
    rt = tmp_path / "custom" / "runtime"
    explicit_args = SimpleNamespace(registry=str(reg), runtime_root=str(rt))
    assert explicit_global_cli_argv(
        explicit_args,
        registry_path=reg,
        registry_was_supplied=True,
        env={},
    ) == ["loopx", "--registry", str(reg), "--runtime-root", str(rt)]

    host_global_args = SimpleNamespace(registry="@host-global", runtime_root=str(rt))
    assert explicit_global_cli_argv(
        host_global_args,
        registry_path=rt / "registry.global.json",
        registry_was_supplied=True,
        env={},
    ) == ["loopx", "--registry", "@host-global", "--runtime-root", str(rt)]

    with loopx_cli_route("/opt/loopx/bin/loopx"):
        assert explicit_global_cli_argv(
            default_args,
            registry_path=reg,
            registry_was_supplied=False,
            env={"LOOPX_REGISTRY": str(reg)},
        ) == ["/opt/loopx/bin/loopx", "--cli-bin", "/opt/loopx/bin/loopx", "--registry", str(reg)]

    global_reg = rt / "registry.global.json"
    assert explicit_global_cli_argv(
        explicit_args,
        registry_path=global_reg,
        registry_was_supplied=True,
        registry_override=str(global_reg),
        env={"LOOPX_REGISTRY": str(reg)},
    ) == ["loopx", "--registry", str(global_reg), "--runtime-root", str(rt)]


def test_pin_cli_path_preserves_parent_segments_after_directory_symlinks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    actual_child = tmp_path / "actual" / "child"
    actual_child.mkdir(parents=True)
    actual_reg = tmp_path / "actual" / "registry.json"
    actual_reg.write_text('{"schema_version": "0.1", "goals": []}\n', encoding="utf-8")
    actual_rt = tmp_path / "actual" / "runtime"
    actual_rt.mkdir()
    decoy_reg = tmp_path / "registry.json"
    decoy_reg.write_text('{"schema_version": "0.1", "goals": []}\n', encoding="utf-8")
    decoy_rt = tmp_path / "runtime"
    decoy_rt.mkdir()

    view = tmp_path / "view"
    try:
        view.symlink_to(actual_child, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks are unavailable in this environment")

    monkeypatch.chdir(tmp_path)
    # Record what the caller actually opened. Windows and POSIX differ on
    # how native file lookup handles a parent segment after a directory link.
    registry_identity = os.stat("view/../registry.json")
    runtime_identity = os.stat("view/../runtime")
    pinned = pin_cli_path("view/../registry.json")
    assert Path(pinned).is_absolute() and ".." in Path(pinned).parts
    assert os.path.samestat(os.stat(pinned), registry_identity)

    argv = explicit_global_cli_argv(
        SimpleNamespace(registry="view/../registry.json", runtime_root="view/../runtime"),
        registry_path=Path("view/../registry.json"),
        registry_was_supplied=True,
        env={},
    )
    other_cwd = tmp_path / "elsewhere"
    other_cwd.mkdir()
    monkeypatch.chdir(other_cwd)
    for flag, identity in (("--registry", registry_identity), ("--runtime-root", runtime_identity)):
        forwarded = Path(argv[argv.index(flag) + 1])
        assert forwarded.is_absolute() and ".." in forwarded.parts
        assert os.path.samestat(forwarded.stat(), identity)


def test_pin_cli_path_anchors_leading_and_trailing_space_filenames_across_cwds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dir_a = tmp_path / "dir-a"
    dir_b = tmp_path / "dir-b"
    dir_a.mkdir()
    dir_b.mkdir()
    for name in (" notes.txt", "notes.txt ", "  spaced.md  "):
        (dir_a / name).write_text(f"file:{name}\n", encoding="utf-8")
        (dir_b / name).mkdir()

    monkeypatch.chdir(dir_a)
    pinned = {name: pin_cli_path(name) for name in (" notes.txt", "notes.txt ", "  spaced.md  ")}
    assert pin_cli_path("") == ""
    assert pin_cli_path("bad\x00name") == "bad\x00name"

    monkeypatch.chdir(dir_b)
    for name, anchored in pinned.items():
        target = Path(anchored)
        assert target.is_absolute()
        assert target.is_file()
        assert not target.is_dir()
        assert os.path.samefile(target, dir_a / name)
        assert not os.path.samefile(target, dir_b / name)


def test_recovery_route_preserves_the_verb_and_quoted_arguments() -> None:
    import shlex

    from loopx.command_invocation import route_next_action_command

    route = ["alternate cli", "--registry", "synthetic registry"]
    for action in ["loopx todo list --todo-id a", "loopx task-lease inspect --todo-id 'a b'"]:
        payload: dict[str, object] = {"next_action_command": action}
        route_next_action_command(payload, route)
        assert isinstance(payload["next_action_command"], str)
        assert shlex.split(payload["next_action_command"]) == [*route, *shlex.split(action)[1:]]
    for raw in ("loopx '", "unknown todo list", "", None):
        other: dict[str, object] = {"next_action_command": raw}
        route_next_action_command(other, route)
        assert other == {"next_action_command": raw}


def test_loopx_route_is_one_argument_and_does_not_leak_on_failure() -> None:
    from loopx.command_invocation import loopx_cli_argv, loopx_cli_route

    assert loopx_cli_argv() == ["loopx"]
    with loopx_cli_route("candidate's CLI"):
        assert loopx_cli_argv() == ["candidate's CLI", "--cli-bin", "candidate's CLI"]
        with pytest.raises(RuntimeError), loopx_cli_route("another-cli"):
            assert loopx_cli_argv()[0] == "another-cli"
            raise RuntimeError("failed invocation")
        assert loopx_cli_argv()[0] == "candidate's CLI"
    assert loopx_cli_argv() == ["loopx"]


def test_current_cli_uses_exact_active_release_launcher(monkeypatch: pytest.MonkeyPatch) -> None:
    import loopx.command_invocation as invocation

    release_root = Path(invocation.__file__).resolve().parents[1]
    launcher = release_root / "scripts" / ("loopx.ps1" if os.name == "nt" else "loopx")
    monkeypatch.setenv("LOOPX_RELEASE_ROOT", str(release_root))

    assert current_loopx_cli_argv() == [
        str(launcher), "--cli-bin", str(launcher),
    ]


def test_current_cli_ignores_foreign_release_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    launcher = tmp_path / "scripts" / ("loopx.ps1" if os.name == "nt" else "loopx")
    launcher.parent.mkdir()
    launcher.write_text("foreign release")
    monkeypatch.setenv("LOOPX_RELEASE_ROOT", str(tmp_path))

    assert current_loopx_cli_argv() == [
        __import__("sys").executable, "-m", "loopx.entrypoint",
    ]


@pytest.mark.parametrize("value", ["", " ", "-invalid", "name\nnext", "name\x00next"])
def test_invalid_cli_route_is_rejected_before_dispatch(value: str) -> None:
    from loopx.cli_runtime import build_cli_parser

    parser, sub = build_cli_parser()
    sub.add_parser("example")
    with pytest.raises(SystemExit) as failure:
        parser.parse_args(["--cli-bin", value, "example"])
    assert failure.value.code == 2


@pytest.mark.parametrize("module_name", ["loopx.cli", "loopx.cli_runtime"])
def test_full_and_selected_dispatch_reset_their_program_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, module_name: str,
) -> None:
    import importlib
    from loopx import cli, cli_runtime
    from loopx.command_invocation import loopx_cli_argv

    observed: list[list[str]] = []

    def dispatch(_args: object, **_kwargs: object) -> int:
        observed.append(loopx_cli_argv())
        return 0

    monkeypatch.setattr(cli, "dispatch_common_command", dispatch)
    monkeypatch.setattr(cli_runtime, "dispatch_common_command", dispatch)
    entry = importlib.import_module(module_name)
    route = ["--registry", str(tmp_path / "unused.json")]
    assert entry.main([*route, "--cli-bin", "candidate-cli", "doctor"]) == 0
    assert entry.main([*route, "doctor"]) == 0
    assert observed == [["candidate-cli", "--cli-bin", "candidate-cli"], ["loopx"]]
    assert loopx_cli_argv() == ["loopx"]


@pytest.mark.skipif(os.name != "nt", reason="PowerShell script discovery is Windows-specific")
def test_resolve_and_run_powershell_script_from_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pwsh = shutil.which("pwsh")
    if pwsh is None:
        pytest.skip("PowerShell 7 is not installed")
    script = tmp_path / "loopx.ps1"
    script.write_text(
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8\n"
        'Write-Output ($args -join "|")\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ.get("PATH", ""))

    resolved = resolve_command_path("loopx")

    assert resolved == script
    argv = command_argv(resolved, ["alpha", "two words"], pwsh=pwsh)
    result = subprocess.run(
        argv,
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "alpha|two words"
