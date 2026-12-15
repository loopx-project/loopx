"""Contracts protecting the single import and installation path for the last three hosts."""

from __future__ import annotations

import ast
import importlib.util
from importlib.util import resolve_name
import json
import os
from pathlib import Path
import subprocess
import sys
import tomllib

from loopx.hosts import claude_goal_mode, kunluncode_goal_mode, zcode_goal_mode

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_ROOT = REPO_ROOT / "loopx"

MOVED_PACKAGES = ("claude_goal_mode", "kunluncode_goal_mode", "zcode_goal_mode")


def _module_name(path: Path) -> str:
    relative = path.relative_to(PACKAGE_ROOT).with_suffix("")
    parts = list(relative.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(("loopx", *parts))


def _resolved_imports(path: Path, source: str) -> set[str]:
    module_name = _module_name(path)
    package_name = (
        module_name if path.name == "__init__.py" else module_name.rpartition(".")[0]
    )
    tree = ast.parse(source, filename=str(path))
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                module = resolve_name("." * node.level + module, package_name)
            if module:
                imports.add(module)
                if module == "loopx" or module.startswith("loopx."):
                    imports.update(f"{module}.{alias.name}" for alias in node.names)
    return imports


def test_batch4_hosts_packages_and_pyproject_package_data() -> None:
    expected_canonical = (
        "claude_goal_mode/__init__.py",
        "claude_goal_mode/README.md",
        "claude_goal_mode/settings.example.json",
        "claude_goal_mode/.claude-plugin/plugin.json",
        "claude_goal_mode/commands/loopx.md",
        "claude_goal_mode/hooks/goal_policy.py",
        "claude_goal_mode/hooks/goal_state.py",
        "claude_goal_mode/hooks/hooks.json",
        "claude_goal_mode/hooks/stdio_utf8.py",
        "claude_goal_mode/mcp/loopx_mcp.py",
        "claude_goal_mode/scripts/connect.py",
        "claude_goal_mode/scripts/goalmode_cmd.py",
        "claude_goal_mode/scripts/install.py",
        "claude_goal_mode/statusline/goal_status.py",
        "kunluncode_goal_mode/__init__.py",
        "kunluncode_goal_mode/README.md",
        "kunluncode_goal_mode/app_server.py",
        "kunluncode_goal_mode/cli.py",
        "kunluncode_goal_mode/context.py",
        "kunluncode_goal_mode/control_plane.py",
        "kunluncode_goal_mode/guards.py",
        "kunluncode_goal_mode/runtime.py",
        "kunluncode_goal_mode/server.py",
        "zcode_goal_mode/__init__.py",
        "zcode_goal_mode/README.md",
        "zcode_goal_mode/api.py",
        "zcode_goal_mode/app-server.ts",
        "zcode_goal_mode/bridge.py",
        "zcode_goal_mode/cli.ts",
        "zcode_goal_mode/contract.json",
        "zcode_goal_mode/contract.ts",
        "zcode_goal_mode/diagnostics.py",
        "zcode_goal_mode/guard.ts",
        "zcode_goal_mode/images/native-error-mobile.png",
        "zcode_goal_mode/images/native-quota-desktop.png",
        "zcode_goal_mode/runtime.ts",
    )
    for rel in expected_canonical:
        assert (PACKAGE_ROOT / "hosts" / rel).is_file(), rel

    pyproject = tomllib.loads(
        (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )
    assert (
        pyproject["project"]["scripts"]["loopx-kunluncode"]
        == "loopx.hosts.kunluncode_goal_mode.cli:main"
    )
    package_data = pyproject["tool"]["setuptools"]["package-data"]
    for name in MOVED_PACKAGES:
        assert f"loopx.{name}" not in package_data
    assert "loopx.hosts.claude_goal_mode" in package_data
    assert package_data["loopx.hosts.kunluncode_goal_mode"] == ["README.md"]
    assert package_data["loopx.hosts.zcode_goal_mode"] == [
        "README.md",
        "*.ts",
        "contract.json",
        "images/*.png",
    ]

    core_pyproject = tomllib.loads(
        (REPO_ROOT / "packages" / "loopx-core" / "pyproject.toml").read_text(
            encoding="utf-8"
        )
    )
    assert (
        core_pyproject["project"]["scripts"]["loopx-kunluncode"]
        == "loopx.hosts.kunluncode_goal_mode.cli:main"
    )


def test_no_retired_entrypoints_or_imports() -> None:
    for name in MOVED_PACKAGES:
        assert not (PACKAGE_ROOT / f"{name}.py").exists()
        # A previous checkout may have left an untracked bytecode cache.
        assert not list((PACKAGE_ROOT / name).rglob("*.py"))
    retired = tuple(f"loopx.{name}" for name in MOVED_PACKAGES)
    for path in PACKAGE_ROOT.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        if source.isascii() and not any(name in source for name in MOVED_PACKAGES):
            continue
        for imported in _resolved_imports(path, source):
            assert not any(imported == key or imported.startswith(key + ".") for key in retired), (
                path, imported
            )


def test_canonical_relative_roots_resolve_to_repo_root() -> None:
    from loopx.hosts.claude_goal_mode.hooks import goal_state as claude_goal_state
    from loopx.hosts.claude_goal_mode.mcp import loopx_mcp as claude_mcp
    from loopx.hosts.claude_goal_mode.scripts import install as claude_install
    from loopx.hosts.kunluncode_goal_mode import cli as kunlun_cli

    assert claude_goal_mode.CLAUDE_HOST_CAPABILITIES.adapter_module == (
        "loopx.hosts.claude_goal_mode"
    )
    assert kunluncode_goal_mode.DEFAULT_AGENT_ID == "kunlun"
    assert zcode_goal_mode.ZCODE_INSTALL_SURFACE == "zcode"
    assert claude_goal_state.REPO_ROOT == REPO_ROOT
    assert claude_mcp.REPO_ROOT == REPO_ROOT
    assert claude_install.REPO_ROOT == REPO_ROOT
    assert claude_install.PLUGIN_ROOT == PACKAGE_ROOT / "hosts" / "claude_goal_mode"
    assert kunlun_cli._source_root() == REPO_ROOT


def test_canonical_scripts_run_outside_the_checkout(
    tmp_path: Path,
) -> None:
    clean_env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}

    for rel_script in (
        "loopx/hosts/claude_goal_mode/scripts/install.py",
        "loopx/hosts/claude_goal_mode/scripts/connect.py",
    ):
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / rel_script), "--help"],
            cwd=tmp_path,
            env=clean_env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"{rel_script}: {proc.stderr}"

    env_with_repo = {**clean_env, "PYTHONPATH": str(REPO_ROOT)}
    help_result = subprocess.run(
        [sys.executable, "-m", "loopx.hosts.kunluncode_goal_mode.cli", "--help"],
        cwd=tmp_path, env=env_with_repo, capture_output=True, text=True, check=True,
    )
    assert "connect" in help_result.stdout
    invalid = subprocess.run(
        [sys.executable, "-m", "loopx.hosts.zcode_goal_mode.bridge", "--validate-binding"],
        input="{}", cwd=tmp_path, env=env_with_repo, capture_output=True, text=True, check=False,
    )
    assert invalid.returncode == 1
    assert json.loads(invalid.stdout)["ok"] is False


def test_core_stages_only_canonical_adapters(tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location(
        "batch4_core_prepare", REPO_ROOT / "packages" / "loopx-core" / "prepare.py"
    )
    assert spec is not None and spec.loader is not None
    prepare_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(prepare_mod)

    staged = prepare_mod.prepare_core_source(tmp_path / "core-stage")
    for name in MOVED_PACKAGES:
        assert not (staged / "loopx" / name).exists()
    for rel in (
        "loopx/hosts/claude_goal_mode/__init__.py",
        "loopx/hosts/claude_goal_mode/scripts/install.py",
        "loopx/hosts/claude_goal_mode/.claude-plugin/plugin.json",
        "loopx/hosts/kunluncode_goal_mode/__init__.py",
        "loopx/hosts/kunluncode_goal_mode/cli.py",
        "loopx/hosts/zcode_goal_mode/__init__.py",
        "loopx/hosts/zcode_goal_mode/bridge.py",
        "loopx/hosts/zcode_goal_mode/contract.json",
        "loopx/hosts/zcode_goal_mode/contract.ts",
    ):
        assert (staged / rel).is_file(), rel
