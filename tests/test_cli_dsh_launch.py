from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from loopx.cli_commands.dsh_launch import (
    handle_dsh_launch_command,
    resolve_dsh_launch,
)
from loopx.control_plane.operator_provider import write_operator_provider


def _args(tmp_path: Path, **overrides: object) -> argparse.Namespace:
    values: dict[str, object] = {
        "dsh_bin": sys.executable,
        "dsh_home": str(tmp_path / "dsh-home"),
        "dsh_agents_home": str(tmp_path / "dsh-agents"),
        "runtime_root": str(tmp_path / "runtime"),
        "dsh_args": ["--", "web", "--port", "0"],
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def test_dsh_launch_resolves_credential_into_child_environment_only(
    tmp_path: Path,
) -> None:
    secret = "synthetic-provider-key"
    write_operator_provider(
        runtime_root=tmp_path / "runtime",
        environ={},
        api_key=secret,
        base_url="https://provider.invalid/v1",
    )

    dsh_bin, dsh_args, environment = resolve_dsh_launch(
        _args(tmp_path),
        environ={},
    )

    assert dsh_bin == sys.executable
    assert dsh_args == ["web", "--port", "0"]
    assert environment["DEEPSEEK_API_KEY"] == secret
    assert environment["DEEPSEEK_BASE_URL"] == "https://provider.invalid/v1"
    assert environment["DSH_HOME"] == str(tmp_path / "dsh-home")
    assert environment["DSH_AGENTS_HOME"] == str(tmp_path / "dsh-agents")
    assert secret not in " ".join([dsh_bin, *dsh_args])


def test_dsh_launch_exec_preserves_arguments_and_defaults_to_web(
    tmp_path: Path,
) -> None:
    secret = "synthetic-provider-key"
    write_operator_provider(
        runtime_root=tmp_path / "runtime",
        environ={},
        api_key=secret,
    )
    calls: list[tuple[str, list[str], dict[str, str]]] = []

    def record(
        executable: str,
        argv: list[str],
        environment: dict[str, str],
    ) -> None:
        calls.append((executable, argv, environment))

    code = handle_dsh_launch_command(
        _args(tmp_path, dsh_args=[]),
        environ={},
        exec_environment=record,
    )

    assert code == 0
    assert calls[0][0] == sys.executable
    assert calls[0][1][1:] == ["web"]
    assert calls[0][2]["DEEPSEEK_API_KEY"] == secret
    assert secret not in " ".join(calls[0][1])


def test_dsh_launch_fails_closed_without_executable(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = handle_dsh_launch_command(
        _args(tmp_path, dsh_bin=str(tmp_path / "missing-dsh")),
        environ={},
        exec_environment=lambda *_: None,
    )

    assert code == 2
    assert "DSH executable not found" in capsys.readouterr().err


def _write_exec_capture_launcher(tmp_path: Path) -> Path:
    launcher = tmp_path / "capture-launcher.py"
    launcher.write_text(
        "import hashlib, json, os, sys\n"
        "from pathlib import Path\n"
        "api_key = os.environ.get('DEEPSEEK_API_KEY')\n"
        "Path(os.environ['LOOPX_TEST_CAPTURE']).write_text(json.dumps({\n"
        "    'argv': sys.argv,\n"
        "    'api_key_sha256': (\n"
        "        hashlib.sha256(api_key.encode()).hexdigest() if api_key else None\n"
        "    ),\n"
        "    'base_url': os.environ.get('DEEPSEEK_BASE_URL'),\n"
        "    'dsh_home': os.environ.get('DSH_HOME'),\n"
        "    'dsh_agents_home': os.environ.get('DSH_AGENTS_HOME'),\n"
        "}))\n"
        "print('synthetic-dsh-child')\n",
        encoding="utf-8",
    )
    return launcher


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _cli_environment(tmp_path: Path, capture_path: Path) -> dict[str, str]:
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    excluded = {
        "DEEPSEEK_API_KEY",
        "DEEPSEEK_BASE_URL",
        "DSH_BIN",
        "DSH_HOME",
        "DSH_AGENTS_HOME",
        "LOOPX_RUNTIME_ROOT",
        "LOOPX_TEST_CAPTURE",
    }
    environment = {
        key: value for key, value in os.environ.items() if key not in excluded
    }
    environment.update(
        {
            "HOME": str(home),
            "USERPROFILE": str(home),
            "CODEX_HOME": str(home / ".codex"),
            "LOOPX_USAGE_PING": "0",
            "LOOPX_TEST_CAPTURE": str(capture_path),
        }
    )
    return environment


@pytest.mark.parametrize(
    ("placement", "expected_credential"),
    [
        ("default", "default"),
        ("global", "explicit"),
        ("subcommand", "explicit"),
    ],
)
def test_dsh_launch_normal_cli_preserves_the_selected_runtime_root(
    tmp_path: Path,
    placement: str,
    expected_credential: str,
) -> None:
    home = tmp_path / "home"
    explicit_runtime = tmp_path / "explicit-runtime"
    default_runtime = home / ".loopx"
    credentials = {
        "default": ("default-synthetic-key", "https://default.invalid/v1"),
        "explicit": ("explicit-synthetic-key", "https://explicit.invalid/v1"),
    }
    for owner, runtime_root in (
        ("default", default_runtime),
        ("explicit", explicit_runtime),
    ):
        api_key, base_url = credentials[owner]
        write_operator_provider(
            runtime_root=runtime_root,
            environ={},
            api_key=api_key,
            base_url=base_url,
        )

    capture_path = tmp_path / "capture.json"
    launcher = _write_exec_capture_launcher(tmp_path)
    command = [sys.executable, "-m", "loopx.cli"]
    if placement == "global":
        command += ["--runtime-root", str(explicit_runtime)]
    command += [
        "dsh-launch",
        "--dsh-bin",
        sys.executable,
        "--dsh-home",
        str(tmp_path / "dsh-home"),
        "--dsh-agents-home",
        str(tmp_path / "dsh-agents"),
    ]
    if placement == "subcommand":
        command += ["--runtime-root", str(explicit_runtime)]
    command += [
        "--",
        str(launcher),
        "web",
        "--port",
        "0",
    ]

    completed = subprocess.run(
        command,
        cwd=Path(__file__).parents[1],
        env=_cli_environment(tmp_path, capture_path),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "synthetic-dsh-child"
    assert completed.stderr == ""
    captured = json.loads(capture_path.read_text(encoding="utf-8"))
    expected_key, expected_endpoint = credentials[expected_credential]
    assert captured["api_key_sha256"] == _sha256(expected_key)
    assert captured["base_url"] == expected_endpoint
    assert captured["dsh_home"] == str(tmp_path / "dsh-home")
    assert captured["dsh_agents_home"] == str(tmp_path / "dsh-agents")
    assert captured["argv"][1:] == ["web", "--port", "0"]
    assert all(
        "synthetic-key" not in text
        for text in (completed.stdout, completed.stderr, json.dumps(captured["argv"]))
    )


@pytest.mark.parametrize("placement", ["global", "subcommand"])
def test_dsh_launch_missing_explicit_credential_never_falls_back(
    tmp_path: Path,
    placement: str,
) -> None:
    default_runtime = tmp_path / "home" / ".loopx"
    explicit_runtime = tmp_path / "explicit-runtime"
    explicit_runtime.mkdir()
    write_operator_provider(
        runtime_root=default_runtime,
        environ={},
        api_key="default-synthetic-key",
        base_url="https://default.invalid/v1",
    )

    capture_path = tmp_path / "capture.json"
    launcher = _write_exec_capture_launcher(tmp_path)
    command = [sys.executable, "-m", "loopx.cli"]
    if placement == "global":
        command += ["--runtime-root", str(explicit_runtime)]
    command += ["dsh-launch", "--dsh-bin", sys.executable]
    if placement == "subcommand":
        command += ["--runtime-root", str(explicit_runtime)]
    command += ["--", str(launcher), "web"]

    completed = subprocess.run(
        command,
        cwd=Path(__file__).parents[1],
        env=_cli_environment(tmp_path, capture_path),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    captured = json.loads(capture_path.read_text(encoding="utf-8"))
    assert captured["api_key_sha256"] is None
    assert captured["base_url"] is None
    assert "default-synthetic-key" not in (
        completed.stdout + completed.stderr + json.dumps(captured["argv"])
    )


@pytest.mark.parametrize(
    ("overrides", "expected_fragment"),
    [
        ({"dsh_bin": ""}, "--dsh-bin must not be blank"),
        ({"dsh_bin": "   "}, "--dsh-bin must not be blank"),
        ({"dsh_home": ""}, "--dsh-home must not be blank"),
        ({"dsh_home": "   "}, "--dsh-home must not be blank"),
        ({"runtime_root": ""}, "--runtime-root must not be blank"),
        ({"runtime_root": "   "}, "--runtime-root must not be blank"),
        ({"dsh_agents_home": ""}, "--dsh-agents-home must not be blank"),
        ({"dsh_agents_home": "   "}, "--dsh-agents-home must not be blank"),
    ],
)
def test_dsh_launch_rejects_blank_explicit_flags_without_fallback(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, object],
    expected_fragment: str,
) -> None:
    exec_called = False

    def fail_exec(*_: object) -> None:
        nonlocal exec_called
        exec_called = True

    code = handle_dsh_launch_command(
        _args(tmp_path, **overrides),
        environ={"DSH_BIN": sys.executable, "DSH_HOME": str(tmp_path / "env-home")},
        exec_environment=fail_exec,
    )

    assert code == 2
    assert exec_called is False
    stderr = capsys.readouterr().err
    assert expected_fragment in stderr
    assert "Traceback" not in stderr


def test_dsh_launch_rejects_file_and_dangling_symlink_directory_targets(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    regular_file = tmp_path / "not-a-dir.txt"
    regular_file.write_text("file\n", encoding="utf-8")
    dangling = tmp_path / "dangling-dir"
    dangling.symlink_to(tmp_path / "missing-target")

    for field, flag in (
        ("dsh_home", "--dsh-home"),
        ("runtime_root", "--runtime-root"),
        ("dsh_agents_home", "--dsh-agents-home"),
    ):
        for target in (regular_file, dangling):
            code = handle_dsh_launch_command(
                _args(tmp_path, **{field: str(target)}),
                environ={},
                exec_environment=lambda *_: (_ for _ in ()).throw(AssertionError("should not exec")),
            )
            assert code == 2
            stderr = capsys.readouterr().err
            assert f"{flag} must be a directory" in stderr
            assert "Traceback" not in stderr


@pytest.mark.skipif(os.name == "nt", reason="POSIX ~user home expansion behavior")
@pytest.mark.parametrize(
    ("extra_argv", "expected_fragment"),
    [
        (["--dsh-bin", "~loopx-missing-account/dsh"], "--dsh-bin"),
        (["--dsh-bin", sys.executable, "--dsh-home", "~loopx-missing-account/dsh-home"], "--dsh-home"),
        (["--dsh-bin", sys.executable, "--dsh-agents-home", "~loopx-missing-account/agents"], "--dsh-agents-home"),
    ],
)
def test_dsh_launch_cli_handles_unknown_tilde_user_without_traceback(
    tmp_path: Path,
    extra_argv: list[str],
    expected_fragment: str,
) -> None:
    capture_path = tmp_path / "capture.json"
    completed = subprocess.run(
        [sys.executable, "-m", "loopx.entrypoint", "dsh-launch", *extra_argv],
        cwd=str(tmp_path),
        env=_cli_environment(tmp_path, capture_path),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert completed.returncode == 2
    assert completed.stdout == ""
    assert "Traceback" not in completed.stderr
    assert f"invalid {expected_fragment}" in completed.stderr
    assert not capture_path.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX ~user home expansion behavior")
@pytest.mark.parametrize("has_registry", [False, True])
@pytest.mark.parametrize("option_position", ["before_subcommand", "after_subcommand"])
def test_dsh_launch_cli_handles_unknown_tilde_runtime_root_without_traceback(
    tmp_path: Path,
    has_registry: bool,
    option_position: str,
) -> None:
    if has_registry:
        registry_path = tmp_path / ".loopx" / "registry.json"
        registry_path.parent.mkdir(parents=True, exist_ok=True)
        registry_path.write_text('{"schema_version":"loopx_registry_v0","goals":[]}\n', encoding="utf-8")

    launcher = _write_exec_capture_launcher(tmp_path)
    capture_path = tmp_path / "capture.json"
    if option_position == "before_subcommand":
        argv = [
            sys.executable,
            "-m",
            "loopx.entrypoint",
            "--runtime-root",
            "~loopx-missing-account/rt",
            "dsh-launch",
            "--dsh-bin",
            sys.executable,
            "--",
            str(launcher),
            "web",
        ]
    else:
        argv = [
            sys.executable,
            "-m",
            "loopx.entrypoint",
            "dsh-launch",
            "--dsh-bin",
            sys.executable,
            "--runtime-root",
            "~loopx-missing-account/rt",
            "--",
            str(launcher),
            "web",
        ]

    completed = subprocess.run(
        argv,
        cwd=str(tmp_path),
        env=_cli_environment_with_repo_pythonpath(tmp_path, capture_path),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert completed.returncode == 2
    assert completed.stdout == ""
    assert "Traceback" not in completed.stderr
    assert "invalid --runtime-root" in completed.stderr
    assert not capture_path.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX ~user home expansion behavior")
def test_dsh_launch_handler_handles_unknown_tilde_runtime_root_without_traceback(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = handle_dsh_launch_command(
        _args(tmp_path, runtime_root="~loopx-missing-account/runtime"),
        environ={},
        exec_environment=lambda *_: (_ for _ in ()).throw(AssertionError("should not exec")),
    )
    assert code == 2
    stderr = capsys.readouterr().err
    assert "invalid --runtime-root" in stderr
    assert "Traceback" not in stderr


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable bit and ~/ expansion")
def test_dsh_launch_expands_tilde_in_dsh_bin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_home = tmp_path / "fake-home"
    bin_dir = fake_home / "bin"
    bin_dir.mkdir(parents=True)
    fake_dsh = bin_dir / "dsh"
    fake_dsh.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_dsh.chmod(0o755)
    monkeypatch.setenv("HOME", str(fake_home))

    dsh_bin, _, _ = resolve_dsh_launch(
        _args(tmp_path, dsh_bin="~/bin/dsh"),
        environ={},
    )
    assert Path(dsh_bin) == fake_dsh


def _cli_environment_with_repo_pythonpath(
    tmp_path: Path,
    capture_path: Path,
) -> dict[str, str]:
    environment = _cli_environment(tmp_path, capture_path)
    repo_root = str(Path(__file__).parents[1])
    existing = environment.get("PYTHONPATH")
    environment["PYTHONPATH"] = (
        f"{repo_root}{os.pathsep}{existing}" if existing else repo_root
    )
    return environment


@pytest.mark.skipif(os.name == "nt", reason="POSIX trailing-space directory names")
def test_dsh_launch_cli_preserves_whitespace_in_directory_paths(
    tmp_path: Path,
) -> None:
    (tmp_path / "profile").mkdir()
    (tmp_path / "profile ").mkdir()
    (tmp_path / "agents").mkdir()
    (tmp_path / "agents ").mkdir()
    plain_runtime = tmp_path / "runtime"
    spaced_runtime = tmp_path / "runtime "
    plain_runtime.mkdir()
    spaced_runtime.mkdir()
    write_operator_provider(
        runtime_root=plain_runtime,
        environ={},
        api_key="plain-runtime-key",
        base_url="https://plain.invalid/v1",
    )
    write_operator_provider(
        runtime_root=spaced_runtime,
        environ={},
        api_key="spaced-runtime-key",
        base_url="https://spaced.invalid/v1",
    )

    launcher = _write_exec_capture_launcher(tmp_path)
    capture_cli = tmp_path / "capture-cli.json"
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "dsh-launch",
            "--dsh-bin",
            sys.executable,
            "--dsh-home",
            "profile ",
            "--dsh-agents-home",
            "agents ",
            "--runtime-root",
            "runtime ",
            "--",
            str(launcher),
            "web",
        ],
        cwd=tmp_path,
        env=_cli_environment_with_repo_pythonpath(tmp_path, capture_cli),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    captured = json.loads(capture_cli.read_text(encoding="utf-8"))
    assert captured["dsh_home"] == "profile "
    assert captured["dsh_agents_home"] == "agents "
    assert captured["api_key_sha256"] == _sha256("spaced-runtime-key")
    assert captured["base_url"] == "https://spaced.invalid/v1"

    capture_env = tmp_path / "capture-env.json"
    env_with_dsh_home = _cli_environment_with_repo_pythonpath(tmp_path, capture_env)
    env_with_dsh_home["DSH_HOME"] = "profile "
    completed_env = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "dsh-launch",
            "--dsh-bin",
            sys.executable,
            "--runtime-root",
            "runtime ",
            "--",
            str(launcher),
            "web",
        ],
        cwd=tmp_path,
        env=env_with_dsh_home,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert completed_env.returncode == 0, completed_env.stderr
    captured_env = json.loads(capture_env.read_text(encoding="utf-8"))
    assert captured_env["dsh_home"] == "profile "


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink semantics")
@pytest.mark.parametrize(
    ("extra_argv", "env_overrides", "expected_flag"),
    [
        (["--dsh-home", "link/new"], {}, "--dsh-home"),
        (["--dsh-agents-home", "link/new"], {}, "--dsh-agents-home"),
        (["--runtime-root", "link/new"], {}, "--runtime-root"),
        ([], {"DSH_HOME": "link/new"}, "DSH_HOME"),
    ],
)
def test_dsh_launch_cli_rejects_dangling_symlink_parent_without_launching_child(
    tmp_path: Path,
    extra_argv: list[str],
    env_overrides: dict[str, str],
    expected_flag: str,
) -> None:
    dangling_parent = tmp_path / "link"
    dangling_parent.symlink_to(tmp_path / "missing-target")
    launcher = _write_exec_capture_launcher(tmp_path)
    capture_path = tmp_path / "capture.json"
    env = _cli_environment_with_repo_pythonpath(tmp_path, capture_path)
    env.update(env_overrides)

    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "dsh-launch",
            "--dsh-bin",
            sys.executable,
            *extra_argv,
            "--",
            str(launcher),
            "web",
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert completed.returncode == 2
    assert completed.stdout == ""
    assert f"{expected_flag} parent must be a directory" in completed.stderr
    assert "Traceback" not in completed.stderr
    assert not capture_path.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink semantics")
def test_dsh_launch_cli_allows_new_directory_under_valid_symlink_parent(
    tmp_path: Path,
) -> None:
    real_parent = tmp_path / "real-parent"
    real_parent.mkdir()
    valid_link = tmp_path / "valid-link"
    valid_link.symlink_to(real_parent)
    launcher = _write_exec_capture_launcher(tmp_path)
    capture_path = tmp_path / "capture.json"

    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "dsh-launch",
            "--dsh-bin",
            sys.executable,
            "--dsh-home",
            "valid-link/new-home",
            "--dsh-agents-home",
            "valid-link/new-agents",
            "--runtime-root",
            "valid-link/new-runtime",
            "--",
            str(launcher),
            "web",
        ],
        cwd=tmp_path,
        env=_cli_environment_with_repo_pythonpath(tmp_path, capture_path),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    captured = json.loads(capture_path.read_text(encoding="utf-8"))
    assert captured["dsh_home"] == "valid-link/new-home"
    assert captured["dsh_agents_home"] == "valid-link/new-agents"


def test_dsh_launch_validates_dsh_agents_home_before_reading_provider(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    provider_called = False

    def fail_provider(*_args: object, **_kwargs: object) -> dict[str, str]:
        nonlocal provider_called
        provider_called = True
        raise AssertionError("provider lookup must not run before --dsh-agents-home validation")

    monkeypatch.setattr(
        "loopx.cli_commands.dsh_launch.operator_provider_environ",
        fail_provider,
    )
    regular_file = tmp_path / "not-a-dir"
    regular_file.write_text("x\n", encoding="utf-8")
    dangling = tmp_path / "broken-parent"
    dangling.symlink_to(tmp_path / "missing-target")

    for invalid_agents_home in ("   ", str(regular_file), str(dangling / "child")):
        code = handle_dsh_launch_command(
            _args(tmp_path, dsh_agents_home=invalid_agents_home),
            environ={},
            exec_environment=lambda *_: (_ for _ in ()).throw(AssertionError("should not exec")),
        )
        assert code == 2
        assert provider_called is False
        stderr = capsys.readouterr().err
        assert "--dsh-agents-home" in stderr
        assert "Traceback" not in stderr
