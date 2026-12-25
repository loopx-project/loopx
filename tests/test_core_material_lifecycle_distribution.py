"""Material Lifecycle wheel ownership and installed standalone Core journeys."""
from __future__ import annotations

import ast
import importlib.util
import json
import os
from pathlib import Path

import pytest

from loopx.capabilities.material_lifecycle.catalog_entry import (
    MATERIAL_LIFECYCLE_INSTALL_HINT,
    MATERIAL_LIFECYCLE_MODULES,
    MATERIAL_LIFECYCLE_RESOURCES,
)
from tests.test_core_distribution import _run, core_python as core_python

DISTRIBUTION = "loopx-capability-material-lifecycle"
MATERIAL_LIFECYCLE_ENABLED = os.environ.get("LOOPX_MATERIAL_LIFECYCLE_TEST_ENABLED") == "1"
REPOSITORY = Path(__file__).resolve().parents[1]


def _load_prepare():
    spec = importlib.util.spec_from_file_location(
        "loopx_core_prepare_material_lifecycle_test",
        REPOSITORY / "packages/loopx-core/prepare.py",
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_core_and_material_lifecycle_bidirectional_staging_ownership(tmp_path):
    prepare = _load_prepare()
    tracked = prepare._tracked_loopx_sources(REPOSITORY)
    material_sources = {
        path.as_posix()
        for path in prepare._optional_capability_sources(tracked)[DISTRIBUTION]
    }
    expected_python = {f"{module.replace('.', '/')}.py" for module in MATERIAL_LIFECYCLE_MODULES}
    assert material_sources == expected_python | set(MATERIAL_LIFECYCLE_RESOURCES)

    core_staged = prepare.prepare_core_source(tmp_path / "core", repository=REPOSITORY)
    mat_staged = prepare.prepare_capability_source(
        tmp_path / "material-lifecycle", DISTRIBUTION, repository=REPOSITORY,
    )
    core_files = {p.relative_to(core_staged).as_posix() for p in (core_staged / "loopx").rglob("*") if p.is_file()}
    mat_files = {p.relative_to(mat_staged).as_posix() for p in (mat_staged / "loopx").rglob("*") if p.is_file()}
    assert mat_files == material_sources
    assert mat_files.isdisjoint(core_files)
    for retained in (
        "loopx/capabilities/material_lifecycle/__init__.py",
        "loopx/capabilities/material_lifecycle/catalog_entry.py",
        "loopx/capabilities/material_lifecycle/README.md",
        "loopx/capabilities/material_lifecycle/README.zh-CN.md",
    ):
        assert retained in core_files and retained not in mat_files
    for moved in material_sources:
        assert moved in mat_files and moved not in core_files


def test_core_staging_has_zero_unconditional_material_lifecycle_wheel_imports(tmp_path):
    prepare = _load_prepare()
    staged = prepare.prepare_core_source(tmp_path / "source", repository=REPOSITORY)
    material_modules = set(MATERIAL_LIFECYCLE_MODULES)

    def _imported(node, mod_parts):
        if isinstance(node, ast.Import):
            return [a.name for a in node.names]
        if isinstance(node, ast.ImportFrom):
            base = mod_parts[:-node.level] if node.level else []
            mod = ".".join([*base, *([node.module] if node.module else [])])
            return [mod, *(f"{mod}.{a.name}" for a in node.names if mod)]
        return []

    def _is_guarded_module_not_found(stmt: ast.Try) -> bool:
        for handler in stmt.handlers:
            if handler.type is None:
                return True
            names = ast.unparse(handler.type)
            if "ModuleNotFoundError" in names or "ImportError" in names:
                return True
        return False

    def _scan(stmts, mod_parts, offenders, rel):
        for stmt in stmts:
            if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                for target in _imported(stmt, mod_parts):
                    if target in material_modules or any(target.startswith(m + ".") for m in material_modules):
                        offenders.append(f"{rel}:{stmt.lineno}->{target}")
            elif isinstance(stmt, ast.ClassDef):
                _scan(stmt.body, mod_parts, offenders, rel)
            elif isinstance(stmt, (ast.If, ast.For, ast.AsyncFor, ast.With, ast.AsyncWith, ast.While)):
                if isinstance(stmt, ast.If) and ast.unparse(stmt.test) in {"TYPE_CHECKING", "typing.TYPE_CHECKING"}:
                    continue
                _scan(stmt.body, mod_parts, offenders, rel)
                if not isinstance(stmt, (ast.With, ast.AsyncWith)):
                    _scan(stmt.orelse, mod_parts, offenders, rel)
            elif isinstance(stmt, ast.Try):
                if not _is_guarded_module_not_found(stmt):
                    _scan(stmt.body, mod_parts, offenders, rel)
                _scan(stmt.orelse, mod_parts, offenders, rel)
                _scan(stmt.finalbody, mod_parts, offenders, rel)
                for handler in stmt.handlers:
                    _scan(handler.body, mod_parts, offenders, rel)

    offenders: list[str] = []
    for py_file in (staged / "loopx").rglob("*.py"):
        rel = py_file.relative_to(staged).as_posix()
        parts = list(py_file.relative_to(staged).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=rel)
        _scan(tree.body, parts, offenders, rel)
    assert offenders == [], f"Core staging contains unguarded imports into {DISTRIBUTION}: {offenders}"


def test_installed_core_material_lifecycle_availability(core_python, tmp_path):
    detail = json.loads(
        _run(core_python, ["capability", "show", "material-lifecycle", "--format", "json"], tmp_path).stdout
    )["capability"]
    assert detail["provider_id"] == DISTRIBUTION
    if MATERIAL_LIFECYCLE_ENABLED:
        assert detail["provider_state"] == {"declared": True, "installed": True, "enabled": True, "ready": True}
        packet = json.loads(
            _run(core_python, ["material-lifecycle", "architecture", "--format", "json"], tmp_path).stdout
        )
        assert packet["schema_version"] == "material_lifecycle_architecture_v0"
        assert packet["capability"]["capability_id"] == "material_lifecycle"
    else:
        assert detail["provider_state"] == {"declared": True, "installed": False, "enabled": False, "ready": False}
        assert MATERIAL_LIFECYCLE_INSTALL_HINT in detail["next_real_step"]
        refused = _run(core_python, ["material-lifecycle", "architecture", "--format", "json"], tmp_path, expected=2)
        assert DISTRIBUTION in refused.stderr


@pytest.mark.skipif(not MATERIAL_LIFECYCLE_ENABLED, reason="material-lifecycle wheel not installed")
def test_installed_material_lifecycle_content_ops_inventory_and_doctor(core_python, tmp_path):
    doctor = json.loads(
        _run(core_python, ["doctor", "--installation-only", "--format", "json"], tmp_path).stdout
    )
    companion = next(item for item in doctor["companion_distributions"] if item["distribution"] == DISTRIBUTION)
    assert companion["installed"] is True and companion["ready"] is True
