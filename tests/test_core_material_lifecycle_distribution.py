"""Material Lifecycle wheel ownership and installed standalone Core journeys."""
from __future__ import annotations

import ast
import importlib.util
import json
import os
from pathlib import Path
import subprocess

import pytest

from loopx.capabilities.material_lifecycle.catalog_entry import (
    MATERIAL_LIFECYCLE_INSTALL_HINT,
    MATERIAL_LIFECYCLE_MODULES,
    MATERIAL_LIFECYCLE_RESOURCES,
)
from tests.test_core_distribution import _environment, _run, core_python as core_python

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


def test_missing_ts_resource_reports_not_ready(tmp_path, monkeypatch):
    from importlib.machinery import ModuleSpec
    from importlib.metadata import PathDistribution
    import loopx.python_install_owner as install_owner
    from loopx.capabilities.material_lifecycle.catalog_entry import (
        inspect_material_lifecycle_distribution,
    )

    dist_info = tmp_path / "loopx_capability_material_lifecycle-2.4.5.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: loopx-capability-material-lifecycle\nVersion: 2.4.5\n"
        "Requires-Dist: loopx-core==2.4.5\n",
        encoding="utf-8",
    )
    record_lines = [
        *[f"{module.replace('.', '/')}.py,,\n" for module in MATERIAL_LIFECYCLE_MODULES],
        "loopx/control_plane/capabilities/material_wave_ranking.ts,,\n",
    ]
    (dist_info / "RECORD").write_text("".join(record_lines), encoding="utf-8")
    core_info = tmp_path / "loopx_core-2.4.5.dist-info"
    core_info.mkdir()
    (core_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: loopx-core\nVersion: 2.4.5\n",
        encoding="utf-8",
    )
    for module in MATERIAL_LIFECYCLE_MODULES:
        target = tmp_path.joinpath(*module.split(".")).with_suffix(".py")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("", encoding="utf-8")
    # Intentionally omit material_wave_ranking.ts to assert fail-closed readiness.
    fake_dists = {"loopx-core": PathDistribution(core_info), DISTRIBUTION: PathDistribution(dist_info)}
    monkeypatch.setattr(install_owner, "_lookup_distribution", lambda name: (fake_dists.get(name), False))
    monkeypatch.setattr(install_owner, "__file__", str(tmp_path / "loopx/python_install_owner.py"))
    monkeypatch.setattr(
        install_owner,
        "find_spec",
        lambda name: ModuleSpec(name, loader=None, origin=str(tmp_path.joinpath(*name.split(".")).with_suffix(".py"))),
    )
    state = inspect_material_lifecycle_distribution(builtin_cli_present=False)
    assert state["installed"] is True
    assert state["ready"] is False
    assert "loopx/control_plane/capabilities/material_wave_ranking.ts" in state["missing_resources"]


def test_installed_core_material_lifecycle_availability(core_python, tmp_path):
    detail = json.loads(
        _run(core_python, ["capability", "show", "material-lifecycle", "--format", "json"], tmp_path).stdout
    )["capability"]
    assert detail["provider_id"] == DISTRIBUTION
    # Passive discovery must never import moved execution modules.
    loaded_probe = subprocess.run(
        [str(core_python), "-I", "-c", (
            "import json, sys\n"
            "from loopx.capabilities.catalog import build_capability_catalog_packet\n"
            "from loopx.capabilities.material_lifecycle.catalog_entry import MATERIAL_LIFECYCLE_MODULES\n"
            "build_capability_catalog_packet()\n"
            "loaded = sorted(set(MATERIAL_LIFECYCLE_MODULES) & set(sys.modules))\n"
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
    if MATERIAL_LIFECYCLE_ENABLED:
        assert detail["provider_state"] == {"declared": True, "installed": True, "enabled": True, "ready": True}
        assert "material-lifecycle" in registered
        packet = json.loads(
            _run(core_python, ["material-lifecycle", "architecture", "--format", "json"], tmp_path).stdout
        )
        assert packet["schema_version"] == "material_lifecycle_architecture_v0"
        assert packet["capability"]["capability_id"] == "material_lifecycle"
        # Prove Node + effect_runtime_handlers.ts loads and executes the moved TS resource.
        wave_input = tmp_path / "wave-request.json"
        wave_input.write_text(
            json.dumps({
                "ordered_material_refs": ["material-orthogonal", "material-primary"],
                "top_window_size": 1,
                "max_orthogonal_in_top_window": 0,
                "required_load_bearing_refs": ["material-primary"],
                "annotations": [
                    {
                        "material_ref": "material-primary",
                        "horizon_wave": "imminent_gate",
                        "effort_band": "quick_slice",
                        "decision_gain_score": 90,
                        "evidence_role": "load_bearing_primary",
                        "blocks_active_deliverable": True,
                    },
                    {
                        "material_ref": "material-orthogonal",
                        "evidence_role": "orthogonal_signal",
                    },
                ],
            }),
            encoding="utf-8",
        )
        wave = json.loads(
            _run(
                core_python,
                ["material-lifecycle", "plan-wave-rerank", "--input", str(wave_input), "--format", "json"],
                tmp_path,
            ).stdout
        )
        assert wave["ok"] is True
        assert wave["schema_version"] == "material_wave_rerank_plan_v0"
        assert wave["apply_authorized"] is False
        assert wave["reordered_material_refs"] == ["material-primary", "material-orthogonal"]
    else:
        assert detail["provider_state"] == {"declared": True, "installed": False, "enabled": False, "ready": False}
        assert "material-lifecycle" not in registered
        assert MATERIAL_LIFECYCLE_INSTALL_HINT in detail["next_real_step"]
        refused = _run(core_python, ["material-lifecycle", "architecture", "--format", "json"], tmp_path, expected=2)
        assert DISTRIBUTION in refused.stderr
        # content_ops.reference.inspect_reference_materials must fail with actionable ValueError.
        ref_check = subprocess.run(
            [str(core_python), "-I", "-c", (
                "from pathlib import Path\n"
                "from loopx.capabilities.content_ops.reference import inspect_reference_materials\n"
                "try:\n"
                "    inspect_reference_materials(library_path=Path('missing.json'), goal_id='g', store_id='s', observed_at='2026-01-01T00:00:00Z')\n"
                "except ValueError as exc:\n"
                "    assert 'loopx-capability-material-lifecycle' in str(exc), str(exc)\n"
                "    print('ok')\n"
                "else:\n"
                "    raise AssertionError('expected ValueError')\n"
            )],
            cwd=tmp_path,
            env=_environment(core_python),
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert ref_check.returncode == 0, (ref_check.stdout, ref_check.stderr)
        assert ref_check.stdout.strip() == "ok"


@pytest.mark.skipif(not MATERIAL_LIFECYCLE_ENABLED, reason="material-lifecycle wheel not installed")
def test_installed_material_lifecycle_content_ops_inventory_and_doctor(core_python, tmp_path):
    doctor = json.loads(
        _run(core_python, ["doctor", "--installation-only", "--format", "json"], tmp_path).stdout
    )
    companion = next(item for item in doctor["companion_distributions"] if item["distribution"] == DISTRIBUTION)
    assert companion["installed"] is True and companion["ready"] is True
