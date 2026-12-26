"""Content Operations & Value Connectors wheel ownership and installed Core journeys."""
from __future__ import annotations

import ast
import importlib.util
import json
import os
from pathlib import Path
import subprocess

import pytest

from loopx.capabilities.content_ops.catalog_entry import (
    CONTENT_OPS_INSTALL_HINT,
    CONTENT_OPS_MODULES,
    CONTENT_OPS_RESOURCES,
    VALUE_CONNECTORS_DOCS,
)
from tests.test_core_distribution import _environment, _run, core_python as core_python

DISTRIBUTION = "loopx-capability-content-ops"
CONTENT_OPS_ENABLED = os.environ.get("LOOPX_CONTENT_OPS_TEST_ENABLED") == "1"
REPOSITORY = Path(__file__).resolve().parents[1]


def _load_prepare():
    spec = importlib.util.spec_from_file_location(
        "loopx_core_prepare_content_ops_test",
        REPOSITORY / "packages/loopx-core/prepare.py",
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_core_and_content_ops_bidirectional_staging_ownership(tmp_path):
    prepare = _load_prepare()
    tracked = prepare._tracked_loopx_sources(REPOSITORY)
    content_ops_sources = {
        path.as_posix()
        for path in prepare._optional_capability_sources(tracked)[DISTRIBUTION]
    }
    expected_python = {f"{module.replace('.', '/')}.py" for module in CONTENT_OPS_MODULES}
    assert content_ops_sources == expected_python | set(CONTENT_OPS_RESOURCES) | set(VALUE_CONNECTORS_DOCS)

    core_staged = prepare.prepare_core_source(tmp_path / "core", repository=REPOSITORY)
    ops_staged = prepare.prepare_capability_source(
        tmp_path / "content-ops", DISTRIBUTION, repository=REPOSITORY,
    )
    core_files = {p.relative_to(core_staged).as_posix() for p in (core_staged / "loopx").rglob("*") if p.is_file()}
    ops_files = {p.relative_to(ops_staged).as_posix() for p in (ops_staged / "loopx").rglob("*") if p.is_file()}
    assert ops_files == content_ops_sources
    assert ops_files.isdisjoint(core_files)
    for retained in (
        "loopx/capabilities/content_ops/__init__.py",
        "loopx/capabilities/content_ops/catalog_entry.py",
        "loopx/capabilities/content_ops/surface.py",
        "loopx/capabilities/content_ops/README.md",
        "loopx/capabilities/value_connectors/__init__.py",
        "loopx/capabilities/value_connectors/catalog_entry.py",
        "loopx/capabilities/value_connectors/README.md",
    ):
        assert retained in core_files and retained not in ops_files
    for moved in content_ops_sources:
        assert moved in ops_files and moved not in core_files


def _scan_unconditional_imports(staged: Path, target_modules: set[str]) -> list[str]:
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
                    if target in target_modules or any(target.startswith(m + ".") for m in target_modules):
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
    return offenders


def test_core_and_workspace_staging_have_zero_unconditional_content_ops_imports(tmp_path):
    prepare = _load_prepare()
    target_modules = set(CONTENT_OPS_MODULES)
    core_staged = prepare.prepare_core_source(tmp_path / "core", repository=REPOSITORY)
    assert _scan_unconditional_imports(core_staged, target_modules) == []
    # Scan tracked Workspace Python files directly so this check runs without a built chat bundle.
    workspace_root = tmp_path / "workspace"
    for rel in prepare._tracked_loopx_sources(REPOSITORY):
        if rel.suffix == ".py" and prepare._workspace_source(rel):
            dst = workspace_root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes((REPOSITORY / rel).read_bytes())
    assert _scan_unconditional_imports(workspace_root, target_modules) == []


def test_installed_core_content_ops_availability(core_python, tmp_path):
    content_detail = json.loads(
        _run(core_python, ["capability", "show", "content-ops", "--format", "json"], tmp_path).stdout
    )["capability"]
    vc_detail = json.loads(
        _run(core_python, ["capability", "show", "value-connectors", "--format", "json"], tmp_path).stdout
    )["capability"]
    assert content_detail["provider_id"] == DISTRIBUTION
    assert vc_detail["provider_id"] == DISTRIBUTION

    # Passive discovery must never import moved execution modules.
    loaded_probe = subprocess.run(
        [str(core_python), "-I", "-c", (
            "import json, sys\n"
            "from loopx.capabilities.catalog import build_capability_catalog_packet\n"
            "from loopx.capabilities.content_ops.catalog_entry import CONTENT_OPS_MODULES\n"
            "build_capability_catalog_packet()\n"
            "loaded = sorted(set(CONTENT_OPS_MODULES) & set(sys.modules))\n"
            "assert loaded == [], loaded\n"
            "print(json.dumps({'loaded': loaded}))\n"
        )],
        cwd=tmp_path,
        env=_environment(core_python),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert loaded_probe.returncode == 0, (loaded_probe.stdout, loaded_probe.stderr)
    assert json.loads(loaded_probe.stdout) == {"loaded": []}

    commands_out = _run(core_python, ["commands", "--registered"], tmp_path).stdout.splitlines()
    registered = {line.strip().lstrip("- `").split("`")[0].split()[0] for line in commands_out if line.strip()}
    if CONTENT_OPS_ENABLED:
        ready = {"declared": True, "installed": True, "enabled": True, "ready": True}
        assert content_detail["provider_state"] == ready
        assert vc_detail["provider_state"] == ready
        assert {"content-ops", "value-connectors"} <= registered
        templates = json.loads(
            _run(core_python, ["content-ops", "template-list", "--format", "json"], tmp_path).stdout
        )
        assert templates["ok"] is True and templates["template_count"] > 0
        # Exercise a TS-backed content_reference operation to verify bundled TS + JSON resolution.
        lib_path = tmp_path / "ref-lib.json"
        lib_path.write_text(
            json.dumps({
                "schema_version": "content_reference_library_v0",
                "entries": [],
            }),
            encoding="utf-8",
        )
        ref_out = json.loads(
            _run(
                core_python,
                ["content-ops", "reference", "search", "--library-json", str(lib_path), "--format", "json"],
                tmp_path,
            ).stdout
        )
        assert ref_out["ok"] is True
        has_material = os.environ.get("LOOPX_MATERIAL_LIFECYCLE_TEST_ENABLED") == "1"
        before = lib_path.read_bytes()
        inspection = json.loads(_run(
            core_python,
            ["content-ops", "reference", "inventory", "--library-json", str(lib_path),
             "--goal-id", "g", "--store-id", "s", "--observed-at", "2026-01-01T00:00:00Z",
             "--format", "json"],
            tmp_path, expected=0 if has_material else 1,
        ).stdout)
        assert lib_path.read_bytes() == before
        assert inspection["ok"] is has_material
        if has_material:
            assert inspection["inventory"]["item_count"] == 0
            assert inspection["inventory"]["source_mutation_authorized"] is False
        else:
            assert "loopx-capability-material-lifecycle" in inspection["error"]
        vc_out = json.loads(
            _run(core_python, ["value-connectors", "install-check", "--format", "json"], tmp_path).stdout
        )
        assert vc_out["ok"] is True
    else:
        unavailable = {"declared": True, "installed": False, "enabled": False, "ready": False}
        assert content_detail["provider_state"] == unavailable
        assert vc_detail["provider_state"] == unavailable
        assert "content-ops" not in registered
        assert "value-connectors" not in registered
        assert CONTENT_OPS_INSTALL_HINT in content_detail["next_real_step"]
        assert CONTENT_OPS_INSTALL_HINT in vc_detail["next_real_step"]
        refused_ops = _run(core_python, ["content-ops", "template-list", "--format", "json"], tmp_path, expected=2)
        assert DISTRIBUTION in refused_ops.stderr
        refused_vc = _run(core_python, ["value-connectors", "install-check", "--format", "json"], tmp_path, expected=2)
        assert DISTRIBUTION in refused_vc.stderr


@pytest.mark.skipif(not CONTENT_OPS_ENABLED, reason="content-ops wheel not installed")
def test_installed_content_ops_doctor_companion_ready(core_python, tmp_path):
    doctor = json.loads(
        _run(core_python, ["doctor", "--installation-only", "--format", "json"], tmp_path).stdout
    )
    companion = next(item for item in doctor["companion_distributions"] if item["distribution"] == DISTRIBUTION)
    assert companion["installed"] is True and companion["ready"] is True


def test_inventory_rejects_importable_material_without_distribution(tmp_path, monkeypatch):
    from loopx import python_install_owner
    from loopx.capabilities.content_ops.reference import inspect_reference_materials

    # Source modules remain importable, as after losing only the wheel metadata.
    assert importlib.util.find_spec("loopx.capabilities.material_lifecycle.inventory")
    monkeypatch.setattr(python_install_owner, "monolithic_cli_available", lambda: False)
    monkeypatch.setattr(python_install_owner, "_lookup_distribution", lambda name: (None, False))
    with pytest.raises(ValueError, match="loopx-capability-material-lifecycle"):
        inspect_reference_materials(
            library_path=tmp_path / "must-not-be-read.json", goal_id="g", store_id="s",
            observed_at="2026-01-01T00:00:00Z",
        )


def test_missing_ts_resource_reports_not_ready(tmp_path, monkeypatch):
    from importlib.machinery import ModuleSpec
    from importlib.metadata import PathDistribution
    import loopx.python_install_owner as install_owner
    from loopx.capabilities.content_ops.catalog_entry import inspect_content_ops_distribution

    dist_info = tmp_path / "loopx_capability_content_ops-2.4.5.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: loopx-capability-content-ops\nVersion: 2.4.5\n"
        "Requires-Dist: loopx-core==2.4.5\n",
        encoding="utf-8",
    )
    record_lines = [
        *[f"{module.replace('.', '/')}.py,,\n" for module in CONTENT_OPS_MODULES],
        *[f"{resource},,\n" for resource in CONTENT_OPS_RESOURCES],
    ]
    (dist_info / "RECORD").write_text("".join(record_lines), encoding="utf-8")
    core_info = tmp_path / "loopx_core-2.4.5.dist-info"
    core_info.mkdir()
    (core_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: loopx-core\nVersion: 2.4.5\n",
        encoding="utf-8",
    )
    for module in CONTENT_OPS_MODULES:
        target = tmp_path.joinpath(*module.split(".")).with_suffix(".py")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("", encoding="utf-8")
    for resource in CONTENT_OPS_RESOURCES:
        # Intentionally omit content_reference.ts to assert fail-closed readiness.
        if resource == "loopx/control_plane/capabilities/content_reference.ts":
            continue
        target = tmp_path / resource
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("", encoding="utf-8")
    fake_dists = {"loopx-core": PathDistribution(core_info), DISTRIBUTION: PathDistribution(dist_info)}
    monkeypatch.setattr(install_owner, "_lookup_distribution", lambda name: (fake_dists.get(name), False))
    monkeypatch.setattr(install_owner, "__file__", str(tmp_path / "loopx/python_install_owner.py"))
    monkeypatch.setattr(
        install_owner,
        "find_spec",
        lambda name: ModuleSpec(name, loader=None, origin=str(tmp_path.joinpath(*name.split(".")).with_suffix(".py"))),
    )
    state = inspect_content_ops_distribution(builtin_cli_present=False)
    assert state["ready"] is False
    assert "loopx/control_plane/capabilities/content_reference.ts" in state["missing_resources"]


def test_optional_issue_fix_content_ops_cli_returns_none_when_module_missing(monkeypatch):
    import importlib
    from loopx.capabilities.content_ops import cli as content_ops_cli

    def _missing_target(name):
        raise ModuleNotFoundError(f"No module named {name!r}", name=name)

    monkeypatch.setattr(importlib, "import_module", _missing_target)
    assert content_ops_cli._optional_issue_fix_content_ops_cli() is None

    def _missing_transitive(_name):
        raise ModuleNotFoundError("No module named 'missing_dep'", name="missing_dep")

    monkeypatch.setattr(importlib, "import_module", _missing_transitive)
    with pytest.raises(ModuleNotFoundError, match="missing_dep"):
        content_ops_cli._optional_issue_fix_content_ops_cli()
