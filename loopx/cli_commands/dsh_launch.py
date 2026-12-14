from __future__ import annotations

import argparse
import os
import shutil
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

from ..control_plane.operator_provider import operator_provider_environ
from ..paths import select_default_runtime_root


DEFAULT_DSH_HOME = Path.home() / ".local" / "state" / "loopx" / "dsh-home"


def register_dsh_launch_command(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    add_format: object,
) -> None:
    del add_format
    parser = subparsers.add_parser(
        "dsh-launch",
        help=(
            "Launch DeepSeek Harness with this machine's stored LoopX provider "
            "credential and no secret in argv or output."
        ),
    )
    parser.add_argument(
        "--dsh-bin",
        help="DSH executable to launch. Defaults to DSH_BIN, then `dsh` on PATH.",
    )
    parser.add_argument(
        "--dsh-home",
        help=(
            "DSH home. Defaults to DSH_HOME, then "
            "~/.local/state/loopx/dsh-home."
        ),
    )
    parser.add_argument(
        "--dsh-agents-home",
        help="Optional DSH_AGENTS_HOME override for an isolated profile or skills root.",
    )
    parser.add_argument(
        "--runtime-root",
        # The main parser owns the same destination. Keep this alias for
        # `dsh-launch --runtime-root ...`, but an omitted alias must not replace
        # a value selected before the subcommand with None.
        default=argparse.SUPPRESS,
        help=(
            "LoopX machine runtime root that owns the provider credential. "
            "Defaults to this machine's selected runtime root."
        ),
    )
    parser.add_argument(
        "dsh_args",
        nargs=argparse.REMAINDER,
        help="Arguments passed to DSH. Defaults to `web`.",
    )


def _require_non_empty_text(raw: str, *, flag: str) -> str:
    stripped = raw.strip()
    if not stripped:
        raise ValueError(f"{flag} must not be blank")
    return stripped


def _require_non_blank_path_text(raw: str, *, flag: str) -> str:
    if not raw.strip():
        raise ValueError(f"{flag} must not be blank")
    return raw


def _expand_path(raw: str | Path, *, flag: str) -> Path:
    if isinstance(raw, Path):
        candidate = raw
    else:
        candidate = Path(_require_non_blank_path_text(raw, flag=flag))
    try:
        return candidate.expanduser()
    except RuntimeError as exc:
        raise ValueError(f"invalid {flag}: {exc}") from exc


def _validate_directory_target(path: Path, *, flag: str) -> Path:
    if path.is_symlink() and not path.is_dir():
        raise ValueError(
            f"{flag} must be a directory, not a non-directory or broken symlink: {path}"
        )
    if path.exists() and not path.is_dir():
        raise ValueError(f"{flag} must be a directory, not a file: {path}")
    for parent in path.parents:
        if parent.is_symlink() and not parent.is_dir():
            raise ValueError(
                f"{flag} parent must be a directory, not a non-directory or broken symlink: {parent}"
            )
        if parent.exists() and not parent.is_dir():
            raise ValueError(f"{flag} parent must be a directory: {parent}")
    return path


def resolve_dsh_launch(
    args: argparse.Namespace,
    *,
    environ: Mapping[str, str] | None = None,
) -> tuple[str, list[str], dict[str, str]]:
    source_environment = os.environ if environ is None else environ
    raw_dsh_bin = getattr(args, "dsh_bin", None)
    if raw_dsh_bin is not None:
        configured_bin = _require_non_empty_text(str(raw_dsh_bin), flag="--dsh-bin")
        if configured_bin.startswith("~"):
            configured_bin = str(_expand_path(configured_bin, flag="--dsh-bin"))
    else:
        env_bin = str(source_environment.get("DSH_BIN") or "").strip()
        if env_bin.startswith("~"):
            env_bin = str(_expand_path(env_bin, flag="DSH_BIN"))
        configured_bin = env_bin
    dsh_bin = (
        shutil.which(configured_bin)
        if configured_bin
        else shutil.which("dsh")
    )
    if not dsh_bin:
        raise FileNotFoundError(
            "DSH executable not found; install @deepseek-ai/dsh or pass --dsh-bin"
        )

    raw_dsh_home = getattr(args, "dsh_home", None)
    if raw_dsh_home is not None:
        dsh_home = _validate_directory_target(
            _expand_path(str(raw_dsh_home), flag="--dsh-home"),
            flag="--dsh-home",
        )
    else:
        raw_env_dsh_home = source_environment.get("DSH_HOME")
        if raw_env_dsh_home is not None and str(raw_env_dsh_home).strip():
            dsh_home = _validate_directory_target(
                _expand_path(str(raw_env_dsh_home), flag="DSH_HOME"),
                flag="DSH_HOME",
            )
        else:
            dsh_home = _validate_directory_target(
                _expand_path(DEFAULT_DSH_HOME, flag="DSH_HOME"),
                flag="DSH_HOME",
            )

    raw_runtime_root = getattr(args, "runtime_root", None)
    if raw_runtime_root is not None:
        runtime_root = _validate_directory_target(
            _expand_path(str(raw_runtime_root), flag="--runtime-root"),
            flag="--runtime-root",
        )
    else:
        runtime_root = select_default_runtime_root()

    raw_agents_home = getattr(args, "dsh_agents_home", None)
    agents_home: Path | None = None
    if raw_agents_home is not None:
        agents_home = _validate_directory_target(
            _expand_path(str(raw_agents_home), flag="--dsh-agents-home"),
            flag="--dsh-agents-home",
        )

    environment = operator_provider_environ(
        runtime_root,
        environ=source_environment,
    )
    environment["DSH_HOME"] = str(dsh_home)
    if agents_home is not None:
        environment["DSH_AGENTS_HOME"] = str(agents_home)

    dsh_args = list(args.dsh_args)
    if dsh_args[:1] == ["--"]:
        dsh_args = dsh_args[1:]
    if not dsh_args:
        dsh_args = ["web"]
    return dsh_bin, dsh_args, environment


def handle_dsh_launch_command(
    args: argparse.Namespace,
    *,
    environ: Mapping[str, str] | None = None,
    exec_environment: Callable[[str, list[str], Mapping[str, str]], object] | None = None,
) -> int:
    try:
        dsh_bin, dsh_args, environment = resolve_dsh_launch(
            args,
            environ=environ,
        )
    except (FileNotFoundError, OSError, TypeError, ValueError) as error:
        print(f"loopx dsh-launch: {error}", file=sys.stderr)
        return 2

    if exec_environment is None:
        os.execvpe(dsh_bin, [dsh_bin, *dsh_args], environment)
        raise AssertionError("os.execvpe returned unexpectedly")

    exec_environment(dsh_bin, [dsh_bin, *dsh_args], environment)
    return 0
