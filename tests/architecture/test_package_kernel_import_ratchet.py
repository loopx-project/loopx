"""Co-located packages do not grow new imports of `loopx` internals.

Anchored on `docs/architecture/rfcs/monorepo-distribution-split-v0.md`
Section 5: a capability package "may only register providers, capability
contracts and CLI subcommands through `CapabilityRegistry`; it never imports
kernel-private modules." Existing private edges are migration debt. The
Section 5 supported host integration decision records the public Turn
facade and file-lock API used by Ark and MemT. This guard pins every
edge exactly so a new one needs a recorded decision and a removed one
lowers the pin in the same PR, following `test_top_level_module_budget`.
"""

from __future__ import annotations

import ast
import json
import re
import runpy
import sys
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGES_ROOT = REPO_ROOT / "packages"
PINS_FIXTURE = Path(__file__).with_name("package_kernel_import_pins.json")
PINS_SCHEMA = "loopx_package_kernel_import_pins_v0"
_COMMIT_SHA = re.compile(r"^[0-9a-f]{40}$")


def _loopx_imports(source: str) -> set[str]:
    """Every `loopx.*` module a source file imports, at any nesting depth."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module and node.module.split(".")[0] == "loopx":
                found.add(node.module)
        elif isinstance(node, ast.Import):
            found.update(
                alias.name for alias in node.names if alias.name.split(".")[0] == "loopx"
            )
    return found


def _observed(packages_root: Path | None = None) -> dict[str, list[str]]:
    root = packages_root or PACKAGES_ROOT
    observed: dict[str, set[str]] = {}
    for path in sorted(root.glob("*/src/**/*.py")):
        modules = _loopx_imports(path.read_text(encoding="utf-8"))
        if modules:
            observed.setdefault(path.relative_to(root).parts[0], set()).update(modules)
    return {package: sorted(modules) for package, modules in sorted(observed.items())}


def _pins() -> dict[str, Any]:
    payload = json.loads(PINS_FIXTURE.read_text(encoding="utf-8"))
    assert payload["schema"] == PINS_SCHEMA, (
        f"{PINS_FIXTURE.name} schema is {payload['schema']!r}, expected {PINS_SCHEMA!r}"
    )
    assert _COMMIT_SHA.match(str(payload["baseline_commit"])), (
        "baseline_commit must be the full 40-character commit the pins were measured at"
    )
    imports = payload["imports"]
    assert isinstance(imports, dict) and all(
        isinstance(modules, list) and modules == sorted(set(modules))
        for modules in imports.values()
    ), "imports must map package directory -> sorted, duplicate-free module list"
    return payload


def test_packages_import_exactly_the_pinned_loopx_modules() -> None:
    pinned = {package: set(modules) for package, modules in _pins()["imports"].items()}
    observed = {package: set(modules) for package, modules in _observed().items()}

    added = {
        package: sorted(observed.get(package, set()) - pinned.get(package, set()))
        for package in observed
        if observed.get(package, set()) - pinned.get(package, set())
    }
    assert not added, (
        f"co-located packages gained imports of loopx internals: {added}. The "
        "monorepo-distribution-split RFC routes packages through CapabilityRegistry; "
        "a new kernel import needs a recorded design decision, not a pin update."
    )

    removed = {
        package: sorted(pinned.get(package, set()) - observed.get(package, set()))
        for package in pinned
        if pinned.get(package, set()) - observed.get(package, set())
    }
    assert not removed, (
        f"pinned package imports no longer exist: {removed}. Lower the pin in "
        f"{PINS_FIXTURE.name} in the same PR so the ratchet records the retirement."
    )


def test_import_scan_sees_nested_and_aliased_imports() -> None:
    source = (
        "import loopx.file_lock as fl\n"
        "def f():\n"
        "    from loopx.control_plane import effect_runtime\n"
        "    from .local import helper\n"
        "    import json\n"
    )
    assert _loopx_imports(source) == {"loopx.file_lock", "loopx.control_plane"}


def test_jev_private_review_imports_are_limited_to_pre_sdk_core() -> None:
    source = PACKAGES_ROOT / "loopx-jev" / "src" / "loopx_jev"
    for path in source.rglob("*.py"):
        if path == source / "_review.py":
            continue
        imports = _loopx_imports(path.read_text(encoding="utf-8"))
        assert not imports - {"loopx.entrypoint", "loopx.file_lock"}, (path, imports)


def test_jev_uses_the_installed_review_api_or_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    from loopx.extensions import progress_review

    adapter = PACKAGES_ROOT / "loopx-jev" / "src" / "loopx_jev" / "_review.py"
    # Once Core has provided its public API, JEV must not reach back into
    # private modules even when those imports would return identical objects.
    public = {"loopx.extensions", "loopx.entrypoint", "loopx.file_lock", progress_review.__name__}
    with monkeypatch.context() as isolated:
        for module in set(_pins()["imports"]["loopx-jev"]) - public:
            isolated.setitem(sys.modules, module, None)
        operations = runpy.run_path(str(adapter))
    for name in operations["__all__"]:
        assert operations[name] is getattr(progress_review, name)

    from loopx.release_candidate import progress_review_api_check

    assert progress_review_api_check()["ok"]
    incomplete = ModuleType(progress_review.__name__)
    incomplete.__spec__ = ModuleSpec(incomplete.__name__, loader=None)
    monkeypatch.setitem(sys.modules, incomplete.__name__, None)
    assert not progress_review_api_check()["ok"]
    monkeypatch.setitem(sys.modules, incomplete.__name__, incomplete)
    assert not progress_review_api_check()["ok"]
    with pytest.raises(ImportError):
        runpy.run_path(str(adapter))


def test_deep_doctor_reports_broken_review_declarations(monkeypatch: pytest.MonkeyPatch) -> None:
    from loopx import extensions, release_candidate

    with monkeypatch.context() as isolated:
        isolated.delattr(extensions, "PROGRESS_REVIEW_EXPORTS")
        assert not release_candidate.progress_review_api_check()["ok"]
    with monkeypatch.context() as isolated:
        isolated.setattr(extensions, "PROGRESS_REVIEW_EXPORTS", ())
        assert not release_candidate.progress_review_api_check()["ok"]

    def fail_import(*args):
        raise RuntimeError("private initialization details")

    monkeypatch.setattr(release_candidate.importlib, "import_module", fail_import)
    check = release_candidate.progress_review_api_check()
    assert not check["ok"] and check["required"]
    assert "RuntimeError" in check["detail"] and "private" not in check["detail"]


def test_jev_rejects_missing_declared_api_without_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx import extensions

    adapter = PACKAGES_ROOT / "loopx-jev" / "src" / "loopx_jev" / "_review.py"
    paths = [str(tmp_path / "loopx/extensions")]
    monkeypatch.setattr(extensions, "__path__", paths)
    monkeypatch.setattr(extensions.__spec__, "submodule_search_locations", paths)
    monkeypatch.delitem(sys.modules, "loopx.extensions.progress_review", raising=False)
    with pytest.raises(ImportError, match="loopx.extensions.progress_review"):
        runpy.run_path(str(adapter))


@pytest.mark.parametrize("owner", ["loopx", "loopx-core"])
@pytest.mark.parametrize("prefix", ["", "./", "loopx/../", "absolute"])
def test_jev_rejects_missing_recorded_review_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, owner: str, prefix: str
) -> None:
    from loopx import extensions

    adapter = PACKAGES_ROOT / "loopx-jev" / "src" / "loopx_jev" / "_review.py"
    info = tmp_path / f"{owner.replace('-', '_')}-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(f"Name: {owner}\nVersion: 1.0\n", encoding="utf-8")
    sdk = "loopx/extensions/progress_review.py"
    recorded = (tmp_path / sdk).as_posix() if prefix == "absolute" else prefix + sdk
    (info / "RECORD").write_text(f'"{recorded}",,\n', encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "loopx.extensions.progress_review", raising=False)
    paths = [str(tmp_path / "other/loopx/extensions")]
    monkeypatch.setattr(extensions, "__path__", paths)
    monkeypatch.setattr(extensions.__spec__, "submodule_search_locations", paths)
    monkeypatch.delattr(extensions, "PROGRESS_REVIEW_EXPORTS")
    # Metadata from a second installation must not disable legacy support.
    assert runpy.run_path(str(adapter))["criterion_basis"].__module__ == "<run_path>"
    paths[:] = [str(tmp_path / "loopx/extensions")]
    with pytest.raises(ImportError, match="loopx.extensions.progress_review"):
        runpy.run_path(str(adapter))

    # A second distribution can precede the active package on sys.path.
    shadow = tmp_path / "shadow"
    other = shadow / info.name
    other.mkdir(parents=True)
    (other / "METADATA").write_bytes((info / "METADATA").read_bytes())
    (other / "RECORD").write_text("", encoding="utf-8")
    monkeypatch.syspath_prepend(str(shadow))
    with pytest.raises(ImportError, match="loopx.extensions.progress_review"):
        runpy.run_path(str(adapter))
