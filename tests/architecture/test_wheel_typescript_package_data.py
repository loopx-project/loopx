"""Guard that every TypeScript source under loopx/ is covered by wheel package-data."""

from __future__ import annotations

import fnmatch
import pathlib
import tomllib

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
LOOPX_ROOT = REPO_ROOT / "loopx"


def _package_data_globs() -> dict[str, list[str]]:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    raw = pyproject.get("tool", {}).get("setuptools", {}).get("package-data", {})
    assert isinstance(raw, dict)
    return {str(pkg): [str(pattern) for pattern in patterns] for pkg, patterns in raw.items()}


def _is_covered_by_package_data(rel_path: pathlib.PurePosixPath, pkg_data: dict[str, list[str]]) -> bool:
    for pkg, patterns in pkg_data.items():
        if pkg == "*":
            continue
        pkg_dir = pathlib.PurePosixPath(*pkg.split("."))
        try:
            inner = rel_path.relative_to(pkg_dir)
        except ValueError:
            continue
        # Only match if the declared package itself has an __init__.py directory in source.
        if not (REPO_ROOT / pkg_dir / "__init__.py").is_file():
            continue
        inner_posix = inner.as_posix()
        for pattern in patterns:
            if fnmatch.fnmatch(inner_posix, pattern):
                return True
    return False


def test_every_loopx_typescript_file_is_included_in_setuptools_package_data() -> None:
    pkg_data = _package_data_globs()
    ts_files = sorted(
        p.relative_to(REPO_ROOT).as_posix()
        for p in LOOPX_ROOT.rglob("*.ts")
        if "node_modules" not in p.parts
    )
    assert ts_files, "expected TypeScript control-plane sources under loopx/"
    uncovered = [
        rel for rel in ts_files if not _is_covered_by_package_data(pathlib.PurePosixPath(rel), pkg_data)
    ]
    assert uncovered == [], (
        "TypeScript files under loopx/ missing from [tool.setuptools.package-data] in pyproject.toml "
        "(would be omitted from built wheels): " + ", ".join(uncovered)
    )


def test_every_effect_snapshot_manifest_is_included_in_setuptools_package_data() -> None:
    pkg_data = _package_data_globs()
    cp_root = LOOPX_ROOT / "control_plane"
    manifests = sorted(
        p.relative_to(REPO_ROOT).as_posix()
        for p in (
            *cp_root.glob("effect_runtime_snapshot_methods.json"),
            *cp_root.glob("*/effect_snapshot_methods.json"),
        )
    )
    assert manifests, "expected snapshot method manifests under loopx/control_plane/"
    uncovered = [
        rel for rel in manifests if not _is_covered_by_package_data(pathlib.PurePosixPath(rel), pkg_data)
    ]
    assert uncovered == [], (
        "Effect runtime snapshot manifests missing from [tool.setuptools.package-data] in pyproject.toml "
        "(would be omitted from built wheels): " + ", ".join(uncovered)
    )
