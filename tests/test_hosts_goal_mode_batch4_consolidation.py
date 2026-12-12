"""Contracts protecting Batch 4 host convergence and thin compatibility shims."""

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

SHIM_TARGETS: dict[str, tuple[set[str], str]] = {
    "claude_goal_mode": (
        {
            "__init__.py",
            "hooks/goal_policy.py",
            "hooks/goal_state.py",
            "hooks/stdio_utf8.py",
            "mcp/loopx_mcp.py",
            "scripts/connect.py",
            "scripts/goalmode_cmd.py",
            "scripts/install.py",
            "statusline/goal_status.py",
        },
        "loopx.hosts.claude_goal_mode",
    ),
    "kunluncode_goal_mode": (
        {
            "__init__.py",
            "app_server.py",
            "cli.py",
            "context.py",
            "control_plane.py",
            "guards.py",
            "runtime.py",
            "server.py",
        },
        "loopx.hosts.kunluncode_goal_mode",
    ),
    "zcode_goal_mode": (
        {
            "__init__.py",
            "api.py",
            "bridge.py",
            "diagnostics.py",
        },
        "loopx.hosts.zcode_goal_mode",
    ),
}


def _module_name(path: Path) -> str:
    relative = path.relative_to(PACKAGE_ROOT).with_suffix("")
    parts = list(relative.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(("loopx", *parts))


def _resolved_imports(path: Path) -> set[str]:
    module_name = _module_name(path)
    package_name = (
        module_name if path.name == "__init__.py" else module_name.rpartition(".")[0]
    )
    tree = ast.parse(path.read_bytes(), filename=str(path))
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
                    rel_parts = module.split(".")[1:]
                    for alias in node.names:
                        if alias.name == "*":
                            continue
                        candidate_path = PACKAGE_ROOT.joinpath(*rel_parts, alias.name)
                        if (
                            candidate_path.with_suffix(".py").is_file()
                            or candidate_path.is_dir()
                        ):
                            imports.add(f"{module}.{alias.name}")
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
    assert "loopx.kunluncode_goal_mode" not in package_data
    assert "loopx.zcode_goal_mode" not in package_data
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


def test_no_internal_loopx_production_module_imports_legacy_batch4_shims() -> None:
    legacy_prefixes = tuple(f"loopx.{name}" for name in SHIM_TARGETS)
    shim_dirs = tuple(f"{name}/" for name in SHIM_TARGETS)
    offenders: list[tuple[str, str]] = []
    for py_path in sorted(PACKAGE_ROOT.rglob("*.py")):
        rel = py_path.relative_to(PACKAGE_ROOT).as_posix()
        if rel.startswith(shim_dirs):
            continue
        for imported in sorted(_resolved_imports(py_path)):
            for prefix in legacy_prefixes:
                if imported == prefix or imported.startswith(prefix + "."):
                    offenders.append((rel, imported))
    assert offenders == [], (
        "Internal modules must import loopx.hosts.{claude,kunluncode,zcode}_goal_mode: "
        f"{offenders}"
    )


def test_legacy_batch4_packages_are_thin_forwarding_shims_only() -> None:
    for pkg_name, (expected_files, target_prefix) in SHIM_TARGETS.items():
        pkg_dir = PACKAGE_ROOT / pkg_name
        assert pkg_dir.is_dir(), pkg_name
        actual_files = {
            path.relative_to(pkg_dir).as_posix()
            for path in pkg_dir.rglob("*")
            if path.is_file()
            and "__pycache__" not in path.parts
            and not path.name.endswith(".pyc")
        }
        assert actual_files == expected_files, f"{pkg_name}: {actual_files}"
        assert not (pkg_dir / "README.md").exists()

        for rel_py in expected_files:
            py_path = pkg_dir / rel_py
            tree = ast.parse(
                py_path.read_text(encoding="utf-8"), filename=str(py_path)
            )
            classes = [
                node.name for node in tree.body if isinstance(node, ast.ClassDef)
            ]
            functions = [
                node.name
                for node in tree.body
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            ]
            assert classes == [], f"{pkg_name}/{rel_py} defines classes: {classes}"
            assert set(functions) <= {"__getattr__", "__dir__"}, (
                f"{pkg_name}/{rel_py} defines logic functions: {functions}"
            )
            imported = _resolved_imports(py_path)
            assert any(
                mod == target_prefix or mod.startswith(target_prefix + ".")
                for mod in imported
            ), f"{pkg_name}/{rel_py} does not delegate to {target_prefix}: {imported}"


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


def test_legacy_imports_resolve_to_canonical_symbols_and_warn_once(
    tmp_path: Path,
) -> None:
    probe_script = (
        "import importlib\n"
        "import warnings\n"
        "warnings.simplefilter('always', DeprecationWarning)\n"
        "from loopx.claude_goal_mode import CLAUDE_HOST_CAPABILITIES as L_CLAUDE\n"
        "from loopx.claude_goal_mode.hooks.goal_state import goal_context as L_C_CTX\n"
        "from loopx.claude_goal_mode.hooks.goal_policy import decide as L_C_DECIDE\n"
        "from loopx.claude_goal_mode.hooks.stdio_utf8 import pin_utf8_stdio as L_C_PIN\n"
        "from loopx.claude_goal_mode.mcp.loopx_mcp import should_run as L_C_MCP\n"
        "from loopx.claude_goal_mode.scripts.install import add_hardening as L_C_INST\n"
        "from loopx.claude_goal_mode.scripts.connect import main as L_C_CONN\n"
        "from loopx.claude_goal_mode.scripts.goalmode_cmd import loop_execution_content as L_C_CMD\n"
        "from loopx.claude_goal_mode.statusline.goal_status import _render as L_C_STAT\n"
        "from loopx.hosts.claude_goal_mode import CLAUDE_HOST_CAPABILITIES as C_CLAUDE\n"
        "from loopx.hosts.claude_goal_mode.hooks.goal_state import goal_context as C_C_CTX\n"
        "from loopx.hosts.claude_goal_mode.hooks.goal_policy import decide as C_C_DECIDE\n"
        "from loopx.hosts.claude_goal_mode.hooks.stdio_utf8 import pin_utf8_stdio as C_C_PIN\n"
        "from loopx.hosts.claude_goal_mode.mcp.loopx_mcp import should_run as C_C_MCP\n"
        "from loopx.hosts.claude_goal_mode.scripts.install import add_hardening as C_C_INST\n"
        "from loopx.hosts.claude_goal_mode.scripts.connect import main as C_C_CONN\n"
        "from loopx.hosts.claude_goal_mode.scripts.goalmode_cmd import loop_execution_content as C_C_CMD\n"
        "from loopx.hosts.claude_goal_mode.statusline.goal_status import _render as C_C_STAT\n"
        "assert L_CLAUDE is C_CLAUDE\n"
        "assert L_C_CTX is C_C_CTX and L_C_DECIDE is C_C_DECIDE and L_C_PIN is C_C_PIN\n"
        "assert L_C_MCP is C_C_MCP and L_C_INST is C_C_INST and L_C_CONN is C_C_CONN\n"
        "assert L_C_CMD is C_C_CMD and L_C_STAT is C_C_STAT\n"
        "from loopx.kunluncode_goal_mode import DEFAULT_AGENT_ID as L_K_AGENT, MCP_SERVER_NAME as L_K_MCP\n"
        "from loopx.kunluncode_goal_mode.app_server import build_app_server_command as L_K_APP\n"
        "from loopx.kunluncode_goal_mode.cli import main as L_K_CLI\n"
        "from loopx.kunluncode_goal_mode.context import write_binding as L_K_BIND\n"
        "from loopx.kunluncode_goal_mode.control_plane import LoopXControlPlane as L_K_CP\n"
        "from loopx.kunluncode_goal_mode.guards import guard_native_controller_writeback as L_K_GUARD\n"
        "from loopx.kunluncode_goal_mode.runtime import run_native_goal as L_K_RUN\n"
        "from loopx.kunluncode_goal_mode.server import main as L_K_SRV\n"
        "from loopx.hosts.kunluncode_goal_mode import DEFAULT_AGENT_ID as C_K_AGENT, MCP_SERVER_NAME as C_K_MCP\n"
        "from loopx.hosts.kunluncode_goal_mode.app_server import build_app_server_command as C_K_APP\n"
        "from loopx.hosts.kunluncode_goal_mode.cli import main as C_K_CLI\n"
        "from loopx.hosts.kunluncode_goal_mode.context import write_binding as C_K_BIND\n"
        "from loopx.hosts.kunluncode_goal_mode.control_plane import LoopXControlPlane as C_K_CP\n"
        "from loopx.hosts.kunluncode_goal_mode.guards import guard_native_controller_writeback as C_K_GUARD\n"
        "from loopx.hosts.kunluncode_goal_mode.runtime import run_native_goal as C_K_RUN\n"
        "from loopx.hosts.kunluncode_goal_mode.server import main as C_K_SRV\n"
        "assert L_K_AGENT == C_K_AGENT and L_K_MCP == C_K_MCP\n"
        "assert L_K_APP is C_K_APP and L_K_CLI is C_K_CLI and L_K_BIND is C_K_BIND\n"
        "assert L_K_CP is C_K_CP and L_K_GUARD is C_K_GUARD and L_K_RUN is C_K_RUN and L_K_SRV is C_K_SRV\n"
        "from loopx.zcode_goal_mode import zcode_home as L_Z_HOME, native_goal_activation as L_Z_ACT\n"
        "from loopx.zcode_goal_mode.api import ZCodeGoalRequestMixin as L_Z_API\n"
        "from loopx.zcode_goal_mode.bridge import zcode_goal_operation as L_Z_OP\n"
        "from loopx.zcode_goal_mode.diagnostics import collect_zcode_host_diagnostics as L_Z_DIAG\n"
        "from loopx.hosts.zcode_goal_mode import zcode_home as C_Z_HOME, native_goal_activation as C_Z_ACT\n"
        "from loopx.hosts.zcode_goal_mode.api import ZCodeGoalRequestMixin as C_Z_API\n"
        "from loopx.hosts.zcode_goal_mode.bridge import zcode_goal_operation as C_Z_OP\n"
        "from loopx.hosts.zcode_goal_mode.diagnostics import collect_zcode_host_diagnostics as C_Z_DIAG\n"
        "assert L_Z_HOME is C_Z_HOME and L_Z_ACT is C_Z_ACT\n"
        "assert L_Z_API is C_Z_API and L_Z_OP is C_Z_OP and L_Z_DIAG is C_Z_DIAG\n"
        "for mod in ('loopx.claude_goal_mode', 'loopx.kunluncode_goal_mode', 'loopx.zcode_goal_mode'):\n"
        "    importlib.reload(importlib.import_module(mod))\n"
    )
    env = {**os.environ, "PYTHONPATH": str(REPO_ROOT)}
    probe = subprocess.run(
        [sys.executable, "-c", probe_script],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert probe.returncode == 0, probe.stderr
    for legacy in (
        "loopx.claude_goal_mode",
        "loopx.kunluncode_goal_mode",
        "loopx.zcode_goal_mode",
    ):
        warning = f"DeprecationWarning: {legacy} is deprecated."
        assert probe.stderr.count(warning) == 1, probe.stderr


def test_legacy_cli_and_script_entrypoints_work_without_pythonpath(
    tmp_path: Path,
) -> None:
    clean_env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}

    for rel_script in (
        "loopx/claude_goal_mode/scripts/install.py",
        "loopx/claude_goal_mode/scripts/connect.py",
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
    for module in (
        "loopx.kunluncode_goal_mode.cli",
        "loopx.hosts.kunluncode_goal_mode.cli",
    ):
        proc = subprocess.run(
            [sys.executable, "-m", module, "--help"],
            cwd=tmp_path,
            env=env_with_repo,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"{module}: {proc.stderr}"
        assert "connect" in proc.stdout

    for module in (
        "loopx.zcode_goal_mode.bridge",
        "loopx.hosts.zcode_goal_mode.bridge",
    ):
        proc = subprocess.run(
            [sys.executable, "-m", module, "--validate-binding"],
            input="{}",
            cwd=tmp_path,
            env=env_with_repo,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 1
        assert json.loads(proc.stdout)["ok"] is False

    spec = importlib.util.spec_from_file_location(
        "batch4_core_prepare", REPO_ROOT / "packages" / "loopx-core" / "prepare.py"
    )
    assert spec is not None and spec.loader is not None
    prepare_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(prepare_mod)

    staged = prepare_mod.prepare_core_source(tmp_path / "core-stage")
    for rel in (
        "loopx/claude_goal_mode/__init__.py",
        "loopx/claude_goal_mode/scripts/install.py",
        "loopx/hosts/claude_goal_mode/__init__.py",
        "loopx/hosts/claude_goal_mode/scripts/install.py",
        "loopx/hosts/claude_goal_mode/.claude-plugin/plugin.json",
        "loopx/kunluncode_goal_mode/__init__.py",
        "loopx/kunluncode_goal_mode/cli.py",
        "loopx/hosts/kunluncode_goal_mode/__init__.py",
        "loopx/hosts/kunluncode_goal_mode/cli.py",
        "loopx/zcode_goal_mode/__init__.py",
        "loopx/zcode_goal_mode/bridge.py",
        "loopx/hosts/zcode_goal_mode/__init__.py",
        "loopx/hosts/zcode_goal_mode/bridge.py",
        "loopx/hosts/zcode_goal_mode/contract.json",
        "loopx/hosts/zcode_goal_mode/contract.ts",
    ):
        assert (staged / rel).is_file(), rel
