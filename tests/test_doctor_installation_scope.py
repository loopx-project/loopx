from __future__ import annotations

import base64
import csv
import hashlib
from importlib.metadata import PackageNotFoundError, PathDistribution, distributions
import json
import os
from pathlib import Path
import sys
import threading
import time

import pytest

from loopx import doctor, python_install_owner
from loopx.control_plane.runtime import runtime_projection_route


def test_python_distribution_does_not_require_release_installation_scripts(
    tmp_path: Path,
) -> None:
    absent_script = tmp_path / "site-packages" / "scripts" / "install-windows.ps1"

    check = doctor.optional_installation_script_check(
        "install_script_exists",
        exists=absent_script.exists(),
        path=absent_script,
        distribution_install=True,
    )

    assert check == {
        "id": "install_script_exists",
        "required": False,
        "ok": True,
        "applicable": False,
        "detail": "not applicable: Python package installs do not include release installer scripts",
    }


def test_release_installation_still_reports_missing_scripts(tmp_path: Path) -> None:
    absent_script = tmp_path / "release" / "scripts" / "install-windows.ps1"

    check = doctor.optional_installation_script_check(
        "install_script_exists",
        exists=absent_script.exists(),
        path=absent_script,
        distribution_install=False,
    )

    assert check["ok"] is False
    assert check["applicable"] is True
    assert check["detail"] == str(absent_script)


def test_doctor_cli_forwards_the_selected_registry_and_runtime(monkeypatch, tmp_path):
    import argparse
    from loopx.cli_commands import doctor as command
    registry = tmp_path / "registry.json"
    root = tmp_path / "runtime"
    captured = {}
    def collect(**kwargs):
        captured.update(kwargs)
        return {"ok": True}
    monkeypatch.setattr(command, "collect_doctor", collect)
    args = argparse.Namespace(deep=False, agent_type=None, installation_only=False,
                              runtime_root=str(root), format="json")
    assert command.handle_doctor_command(args, lambda *args: None, registry_path=registry) == 0
    assert captured["registry_path"] == registry
    assert captured["runtime_root_override"] == str(root)


def test_configured_doctor_route_does_not_hide_implicit_conflict(monkeypatch, tmp_path):
    from loopx import paths
    legacy, current = tmp_path / "legacy", tmp_path / "current"
    for root in [legacy, current]:
        root.mkdir()
        (root / "registry.global.json").write_text(json.dumps({"common_runtime_root": str(root), "goals": []}))
    monkeypatch.setattr(paths, "DEFAULT_RUNTIME_ROOT", current)
    monkeypatch.setattr(paths, "LEGACY_RUNTIME_ROOT", legacy)
    implicit = paths.default_runtime_route()
    assert implicit["status"] == "conflict"
    configured = paths.configured_runtime_route(registry_path=legacy / "registry.global.json")
    assert configured["status"] == "configured"
    assert configured["selected_runtime_root"] == str(legacy)
    assert configured["default_status"] == "conflict"
    assert paths.default_runtime_route() == implicit


@pytest.mark.parametrize(
    "failed_check",
    [None, "typescript_effect_runtime_ready", "representative_cli_imports"],
)
def test_installation_scope_preserves_required_checks_without_opening_user_state(
    monkeypatch, failed_check
):
    def forbidden(*args, **kwargs):
        raise AssertionError(
            "installation validation must not inspect user projects/integrations"
        )

    for name in [
        "installed_skill_summary",
        "probe_registry_write_path",
        "latest_promotion_readiness_event",
    ]:
        monkeypatch.setattr(doctor, name, forbidden)
    monkeypatch.setattr(
        "loopx.control_plane.runtime.runtime_projection_route.collect_runtime_projection_route_diagnostics",
        forbidden,
    )
    monkeypatch.setattr(
        "loopx.control_plane.effect_runtime.collect_effect_runtime_readiness",
        lambda *, deep: {
            "ready": failed_check != "typescript_effect_runtime_ready",
            "status": "ready"
            if failed_check != "typescript_effect_runtime_ready"
            else "missing",
            "deep": deep,
        },
    )
    required = [
        "command_package_same_root",
        "representative_cli_commands",
        "representative_cli_imports",
        "representative_package_paths",
    ]
    monkeypatch.setattr(
        "loopx.release_candidate.collect_deep_install_checks",
        lambda **kwargs: {
            "checks": [
                {"id": name, "required": True, "ok": name != failed_check}
                for name in required
            ]
        },
    )
    result = doctor.collect_doctor(deep=True, installation_only=True)
    assert result["scope"] == "installation_only"
    assert result["mode"] == "deep"
    assert result["ok"] is (failed_check is None)
    assert result["typescript_control_plane"]["deep"] is True
    assert set(required) <= {check["id"] for check in result["checks"]}


def test_installation_scope_cannot_claim_host_integration_health():
    from loopx.cli import build_parser

    parser = build_parser()
    assert parser.parse_args(
        ["doctor", "--deep", "--installation-only"]
    ).installation_only
    with pytest.raises(SystemExit):
        parser.parse_args(["doctor", "--installation-only", "--agent-type", "codex"])


def test_installation_scope_uses_current_distribution_and_console_script(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from loopx import release_candidate

    invocation = tmp_path / "current" / "bin" / "loopx"
    other_command = tmp_path / "old" / "bin" / "loopx"
    distribution_root = tmp_path / "current" / "site-packages"
    observed: dict = {}
    monkeypatch.setattr(doctor, "doctor_invocation_path", lambda: (invocation, True))
    monkeypatch.setattr(
        "loopx.command_invocation.resolve_command_path", lambda _name: other_command
    )

    def distribution_install(module_path: Path) -> dict:
        observed["module_path"] = module_path
        return {"root": str(distribution_root)}

    def deep_checks(**kwargs) -> dict:
        observed["deep_checks"] = kwargs
        return {"checks": [{"id": "distribution_check", "required": True, "ok": True}]}

    monkeypatch.setattr(doctor, "python_distribution_install", distribution_install)
    monkeypatch.setattr(release_candidate, "collect_deep_install_checks", deep_checks)
    monkeypatch.setattr(
        "loopx.control_plane.effect_runtime.collect_effect_runtime_readiness",
        lambda *, deep: {"ready": True, "status": "ready"},
    )

    result = release_candidate.collect_installation_doctor(deep=True)
    assert result["ok"] is True
    assert result["path"]["loopx"] == str(invocation)
    assert observed["module_path"] == Path(doctor.__file__).resolve()
    assert observed["deep_checks"]["invocation_path"] == invocation
    assert observed["deep_checks"]["distribution_root"] == str(distribution_root)


@pytest.mark.parametrize("module", ["cli.py", "entrypoint.py"])
@pytest.mark.parametrize(
    "launcher_record",
    ["owned", "missing", "missing_file", "redirected", "ambiguous", "other_distribution", "source_manifest"],
)
def test_both_doctors_keep_packaged_module_readback_on_its_python_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, module: str, launcher_record: str,
) -> None:
    module_path = Path(doctor.__file__).resolve()
    owned_console = tmp_path / ("loopx.exe" if os.name == "nt" else "loopx")
    if launcher_record not in {"missing_file", "redirected"}:
        owned_console.touch(mode=0o700)
    foreign_console = tmp_path / "other" / owned_console.name
    foreign_console.parent.mkdir()
    foreign_console.touch(mode=0o700)
    if launcher_record == "redirected":
        try:
            owned_console.symlink_to(foreign_console)
        except OSError:
            if os.name != "nt":
                raise
            pytest.skip("console script symlinks unavailable")
    dist_info = tmp_path / "loopx.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text("Name: loopx\nVersion: 2.4.0\n", encoding="utf-8")
    recorded_module = (
        tmp_path / "other/loopx/doctor.py" if launcher_record == "other_distribution" else module_path
    )
    if launcher_record == "source_manifest":
        (dist_info / "SOURCES.txt").write_text(f"{module_path.as_posix()}\n", encoding="utf-8")
    else:
        with (dist_info / "RECORD").open("w", encoding="utf-8", newline="") as record:
            writer = csv.writer(record)
            writer.writerow([recorded_module.as_posix(), "", ""])
            if launcher_record != "missing":
                writer.writerow([owned_console.as_posix(), "", ""])
            if launcher_record == "ambiguous":
                writer.writerow([foreign_console.as_posix(), "", ""])
    monkeypatch.setattr(doctor, "distribution", lambda _name: PathDistribution(dist_info))
    monkeypatch.setattr(doctor.sys, "argv", [str(module_path.with_name(module)), "doctor"])
    def find_command(name):
        return foreign_console if name == "loopx" else None

    monkeypatch.setattr(doctor, "resolve_command_path", find_command)
    monkeypatch.setattr("loopx.command_invocation.resolve_command_path", find_command)
    monkeypatch.setattr(
        "loopx.control_plane.effect_runtime.collect_effect_runtime_readiness",
        lambda *, deep: {"ready": True, "status": "ready"},
    )

    runtime = tmp_path / "runtime"
    result = doctor.collect_doctor(runtime_root_override=str(runtime))
    installation = doctor.collect_doctor(installation_only=True)
    assert result["path"]["loopx_on_path"] == str(foreign_console)
    expected = {
        "owned": str(owned_console),
        "missing": None,
        "missing_file": None,
        "redirected": None,
        "ambiguous": None,
        "other_distribution": str(foreign_console),
        "source_manifest": str(foreign_console),
    }
    assert result["path"]["loopx"] == installation["path"]["loopx"] == expected[launcher_record]
    checks = {check["id"]: check for check in result["checks"]}
    available = expected[launcher_record] is not None
    assert checks["command_available"]["ok"] is available
    assert checks["command_resolves"]["ok"] is available
    assert installation["ok"] is available


def test_owned_python_module_does_not_retarget_bound_macos_services(monkeypatch, tmp_path):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from loopx import runtime_activation

    script = tmp_path / "loopx"
    script.touch(mode=0o700)
    distribution = SimpleNamespace(
        name="loopx",
        read_text=lambda name: "" if name == "RECORD" else None,
        files=[script],
    )
    monkeypatch.setattr(doctor, "_python_distribution_owning_module", lambda _path: distribution)
    monkeypatch.setattr(doctor.sys, "argv", [str(Path(doctor.__file__).with_name("cli.py")), "update"])
    monkeypatch.setattr(runtime_activation.sys, "platform", "darwin")
    monkeypatch.setattr(runtime_activation, "_managed_service_plists", lambda: [])
    monkeypatch.setattr(runtime_activation, "managed_chat_activation_guard", lambda _plists: nullcontext())
    monkeypatch.setattr("loopx.hosts.managed_service_runtime.has_runtime_binding", lambda: True)
    aligned = []
    monkeypatch.setattr(
        "loopx.hosts.managed_service_runtime.align_managed_runtime",
        lambda path: aligned.append(path) or {"restarted_services": []},
    )

    result = runtime_activation.restart_services_for_runtime_activation(
        changes_applied=True, runtime_ready=True,
    )

    assert result["restart_status"] == "deferred"
    assert result["restart_reason"] == "service_runtime_unverified"
    assert result["activation_pending"] is True
    assert not aligned


def test_runtime_projection_diagnostics_bound_one_stalled_source_and_retry(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    global_registry = runtime_root / "registry.global.json"
    stalled_registry = tmp_path / "offline" / "registry.json"
    healthy_registry = tmp_path / "healthy" / "registry.json"
    healthy_registry.parent.mkdir()
    healthy_registry.write_text(
        json.dumps(
            {
                "common_runtime_root": str(runtime_root),
                "goals": [{"id": "healthy-goal"}],
            }
        ),
        encoding="utf-8",
    )
    global_registry.write_text(
        json.dumps(
            {
                "registry_role": "global-local",
                "common_runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": "offline-goal",
                        "source_registry": str(stalled_registry),
                    },
                    {
                        "id": "healthy-goal",
                        "source_registry": str(healthy_registry),
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    stalled_registry.parent.mkdir()
    stalled_registry.write_text(
        json.dumps(
            {
                "common_runtime_root": str(runtime_root),
                "goals": [{"id": "offline-goal"}],
            }
        ),
        encoding="utf-8",
    )

    real_load_registry = runtime_projection_route.load_registry
    release_stalled_read = threading.Event()

    def load_registry(path: Path):
        if path == stalled_registry:
            release_stalled_read.wait(timeout=2)
        return real_load_registry(path)

    monkeypatch.setattr(runtime_projection_route, "load_registry", load_registry)
    started = time.monotonic()
    first = runtime_projection_route.collect_runtime_projection_route_diagnostics(
        registry_path=global_registry,
        runtime_root=runtime_root,
        source_registry_read_timeout_seconds=0.02,
    )
    elapsed = time.monotonic() - started

    assert elapsed < 0.5
    assert first["healthy"] is False
    assert first["counts"]["unavailable"] == 1
    assert first["counts"]["single_runtime"] == 1
    unavailable = next(
        item for item in first["items"] if item["goal_id"] == "offline-goal"
    )
    assert unavailable == {
        "goal_id": "offline-goal",
        "status": "unavailable",
        "reason": "source_registry_timeout",
    }
    assert str(tmp_path) not in json.dumps(unavailable)

    release_stalled_read.set()
    second = runtime_projection_route.collect_runtime_projection_route_diagnostics(
        registry_path=global_registry,
        runtime_root=runtime_root,
        source_registry_read_timeout_seconds=0.2,
    )

    assert second["counts"]["unavailable"] == 0
    assert second["counts"]["single_runtime"] == 2


@pytest.mark.parametrize(("core_location", "loopx_location", "loopx_record", "conflict"), [
    ("active", "active", "loopx/python_install_owner.py", True),
    ("active", "active", "loopx-0.1.0.dist-info/METADATA", False),
    ("active", "other", "loopx/python_install_owner.py", False),
    ("other", "active", "loopx/python_install_owner.py", False),
    (None, "active", "loopx/python_install_owner.py", False),
])
def test_doctor_rejects_overlapping_runtime_owners_only(
    tmp_path, monkeypatch, core_location, loopx_location, loopx_record, conflict,
):
    from loopx import release_candidate

    installed = {}
    for name, location in (("loopx", loopx_location), ("loopx-core", core_location)):
        if location is None:
            continue
        info = tmp_path / location / f"{name.replace('-', '_')}-0.1.0.dist-info"
        info.mkdir(parents=True)
        (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: 0.1.0\n")
        record = loopx_record if name == "loopx" else "loopx/python_install_owner.py"
        (info / "RECORD").write_text(f"{record},,\n")
        member = info.parent / record
        if not member.exists():
            member.parent.mkdir(parents=True, exist_ok=True)
            member.write_text("# installed runtime\n")
        installed[name] = PathDistribution(info)

    def lookup(name):
        if name not in installed:
            raise PackageNotFoundError(name)
        return installed[name]

    package = tmp_path / "active" / "loopx"
    monkeypatch.setattr(python_install_owner, "__file__", str(package / "python_install_owner.py"))
    monkeypatch.setattr(release_candidate, "__file__", str(package / "release_candidate.py"))
    monkeypatch.setattr(python_install_owner, "distribution", lookup)
    monkeypatch.setattr(release_candidate, "distribution", lookup)
    companions, checks, fix = release_candidate.collect_companion_distribution_diagnostics()
    assert companions == []
    if conflict:
        assert checks == [{
            "id": "python_runtime_distribution_exclusive", "required": True, "ok": False,
            "detail": "The ordinary loopx distribution and loopx-core own the same runtime files.",
        }]
        assert "separate clean environment" in fix
        assert "Do not uninstall" in fix
    else:
        assert checks == []
        assert fix is None


def test_collect_companion_distribution_diagnostics_covers_all_core_companions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from importlib.metadata import PackageNotFoundError

    from loopx import release_candidate, release_manifest
    from loopx.capabilities.agent_turn_recall import catalog_entry as recall_catalog
    from loopx.capabilities.benchmark_catalog import catalog_entry as benchmark_catalog
    from loopx.capabilities.content_ops import catalog_entry as content_ops_catalog
    from loopx.capabilities.deep_research import catalog_entry as research_catalog
    from loopx.capabilities.issue_fix import catalog_entry as issue_fix_catalog
    from loopx.capabilities.material_lifecycle import catalog_entry as material_lifecycle_catalog
    from loopx.capabilities.pr_review_queue import catalog_entry as pr_review_catalog
    from loopx import cli_runtime, python_install_owner

    monkeypatch.setattr(python_install_owner, "monolithic_cli_available", lambda: False)
    core_metadata = tmp_path / "loopx_core-0.1.0.dist-info"
    core_metadata.mkdir()
    (core_metadata / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: loopx-core\nVersion: 0.1.0\n", encoding="utf-8",
    )
    meta_metadata = tmp_path / "loopx-0.1.0.dist-info"

    def installed_distribution(name: str) -> PathDistribution:
        metadata = {"loopx-core": core_metadata, "loopx": meta_metadata}[name]
        if not metadata.is_dir():
            raise PackageNotFoundError(name)
        return PathDistribution(metadata)

    monkeypatch.setattr(release_candidate, "distribution", installed_distribution)

    def _stub(
        dist: str,
        *,
        installed: bool = False,
        ready: bool = False,
        version: str | None = None,
        core_version: str | None = "0.1.0",
        reasons: list[str] | None = None,
        missing_modules: list[str] | None = None,
    ) -> dict[str, object]:
        actual_reasons = list(reasons or ([] if ready else ["not_installed"]))
        return {
            "distribution": dist,
            "installed": installed,
            "ready": ready,
            "version": version,
            "core_version": core_version,
            "reason": actual_reasons[0] if actual_reasons else None,
            "reasons": actual_reasons,
            "missing_modules": list(missing_modules or []),
            "missing_resources": [],
            "unowned_modules": [],
            "unowned_resources": [],
        }

    states: dict[str, dict[str, object]] = {}
    recorded_order: list[str] = []

    def _bind(module: object, attr: str, dist: str) -> None:
        def _inspect(*, builtin_cli_present: bool | None = None) -> dict[str, object]:
            assert builtin_cli_present is False
            recorded_order.append(dist)
            return states[dist]

        monkeypatch.setattr(module, attr, _inspect)

    bindings = (
        (cli_runtime, "inspect_workspace_distribution", "loopx-workspace"),
        (benchmark_catalog, "inspect_benchmark_toolkit_distribution", "loopx-capability-benchmark-toolkit"),
        (recall_catalog, "inspect_agent_turn_recall_distribution", "loopx-capability-agent-turn-recall"),
        (pr_review_catalog, "inspect_pull_request_review_distribution", "loopx-capability-pull-request-review"),
        (issue_fix_catalog, "inspect_issue_fix_workflow_distribution", "loopx-capability-issue-fix"),
        (material_lifecycle_catalog, "inspect_material_lifecycle_distribution", "loopx-capability-material-lifecycle"),
        (content_ops_catalog, "inspect_content_ops_distribution", "loopx-capability-content-ops"),
        (research_catalog, "inspect_research_workflow_distribution", "loopx-capability-research"),
        (python_install_owner, "inspect_cli_compatibility_distribution", "loopx-cli-compat"),
    )
    assert tuple(dist for _, _, dist in bindings) == release_manifest._CORE_COMPANION_DISTRIBUTIONS
    for module, attr, dist in bindings:
        _bind(module, attr, dist)

    # 1. Bare loopx-core: no companions installed, healthy fingerprint.
    states = {dist: _stub(dist) for dist in release_manifest._CORE_COMPANION_DISTRIBUTIONS}
    companions, checks, fix = release_candidate.collect_companion_distribution_diagnostics(
        runtime_identity={"package_fingerprint": "sha256:abc"},
    )
    assert recorded_order == list(release_manifest._CORE_COMPANION_DISTRIBUTIONS)
    assert companions == []
    assert fix is None
    assert {c["id"]: c for c in checks}["companion_distributions_compatible"] == {
        "id": "companion_distributions_compatible",
        "required": False,
        "ok": True,
        "applicable": False,
        "detail": "no optional companion distributions installed",
    }

    # 2. [standard] installed cleanly + missing fingerprint -> fix names installed companions, not research.
    for dist in (
        "loopx-capability-agent-turn-recall",
        "loopx-capability-pull-request-review",
        "loopx-capability-issue-fix",
    ):
        states[dist] = _stub(dist, installed=True, ready=True, version="0.1.0", core_version="0.1.0")
    companions, checks, fix = release_candidate.collect_companion_distribution_diagnostics(
        runtime_identity={},
    )
    assert [c["distribution"] for c in companions] == [
        "loopx-capability-agent-turn-recall",
        "loopx-capability-pull-request-review",
        "loopx-capability-issue-fix",
    ]
    checks_by_id = {c["id"]: c for c in checks}
    assert checks_by_id["companion_distributions_compatible"]["required"] is True
    assert checks_by_id["companion_distributions_compatible"]["ok"] is True
    assert checks_by_id["package_runtime_fingerprint"]["required"] is True
    assert checks_by_id["package_runtime_fingerprint"]["ok"] is False
    assert fix is not None
    assert "loopx-core" in fix
    assert "loopx-capability-research" not in fix
    for dist in (
        "loopx-capability-agent-turn-recall",
        "loopx-capability-pull-request-review",
        "loopx-capability-issue-fix",
    ):
        assert dist in fix

    # 3. Failing non-research companion -> companion_distributions_compatible fails with exact distribution & fix.
    states["loopx-capability-issue-fix"] = _stub(
        "loopx-capability-issue-fix",
        installed=True,
        ready=False,
        version="0.0.9",
        core_version="0.1.0",
        reasons=["version_mismatch", "missing_files"],
        missing_modules=["loopx.capabilities.issue_fix.workflow_plan"],
    )
    companions, checks, fix = release_candidate.collect_companion_distribution_diagnostics(
        runtime_identity={},
    )
    checks_by_id = {c["id"]: c for c in checks}
    assert checks_by_id["companion_distributions_compatible"]["required"] is True
    assert checks_by_id["companion_distributions_compatible"]["ok"] is False
    assert "loopx-capability-issue-fix==0.0.9" in checks_by_id["companion_distributions_compatible"]["detail"]
    assert "loopx.capabilities.issue_fix.workflow_plan" in checks_by_id["companion_distributions_compatible"]["detail"]
    assert fix == "Reinstall matching `loopx-capability-issue-fix==0.1.0` or uninstall `loopx-capability-issue-fix`."

    # 4. A metadata-only Meta requires every companion named by its exact pins.
    meta_metadata.mkdir()
    (meta_metadata / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: loopx\nVersion: 0.1.0\n"
        + "".join(
            f"Requires-Dist: {dist}==0.1.0\n"
            for dist in ("loopx-core", *release_manifest._CORE_COMPANION_DISTRIBUTIONS)
        ),
        encoding="utf-8",
    )
    (meta_metadata / "RECORD").write_text(
        "".join(f"{meta_metadata.name}/{name},,\n" for name in ("METADATA", "RECORD")),
        encoding="utf-8",
    )
    for dist in states:
        states[dist] = _stub(dist, installed=True, ready=True, version="0.1.0")
    states["loopx-workspace"] = _stub("loopx-workspace")

    companions, checks, fix = release_candidate.collect_companion_distribution_diagnostics()
    missing = next((item for item in companions if item["distribution"] == "loopx-workspace"), None)
    assert missing is not None and not missing["installed"]
    check = next(item for item in checks if item["id"] == "companion_distributions_compatible")
    assert check["required"] and not check["ok"]
    assert check["detail"] == "loopx-workspace==0.1.0: not_installed"
    assert fix == "Install matching `loopx-workspace==0.1.0` to repair the split LoopX installation."

    states["loopx-workspace"] = _stub(
        "loopx-workspace", installed=True, reasons=["invalid_companion_metadata"],
    )
    companions, checks, fix = release_candidate.collect_companion_distribution_diagnostics()
    unreadable = next(item for item in companions if item["distribution"] == "loopx-workspace")
    assert unreadable["installed"] and unreadable["version"] is None
    check = next(item for item in checks if item["id"] == "companion_distributions_compatible")
    assert check["required"] and not check["ok"]
    assert check["detail"] == "loopx-workspace (core==0.1.0): invalid_companion_metadata"
    assert fix == "Reinstall matching `loopx-workspace==0.1.0` to repair the split LoopX installation."


@pytest.mark.parametrize(
    ("damaged", "lookup_fails", "reason"),
    [
        pytest.param("companion", False, "invalid_companion_metadata", id="non-utf8"),
        pytest.param("companion", True, "invalid_companion_metadata", id="non-utf8-lookup"),
        pytest.param("missing", False, "invalid_companion_metadata", id="missing-version"),
        pytest.param("core", False, "invalid_core_metadata", id="core-non-utf8"),
        pytest.param("core", True, "invalid_core_metadata", id="core-non-utf8-lookup"),
        pytest.param("record", False, "missing_files", id="invalid-record-path"),
    ],
)
def test_installed_companion_with_unverifiable_metadata_is_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damaged: str, lookup_fails: bool, reason: str,
) -> None:
    from types import SimpleNamespace

    from loopx import python_install_owner
    from loopx.capabilities import catalog
    from loopx.capabilities.issue_fix.catalog_entry import issue_fix_workflow_installed

    core_info = tmp_path / "loopx_core-2.4.1.dist-info"
    core_info.mkdir()
    (core_info / "METADATA").write_text("Name: loopx-core\nVersion: 2.4.1\n", encoding="utf-8")
    companion = "loopx-capability-issue-fix"
    companion_info = tmp_path / "loopx_capability_issue_fix-2.4.1.dist-info"
    companion_info.mkdir()
    version_header = b"" if damaged == "missing" else b"Version: 2.4.1\n"
    (companion_info / "METADATA").write_bytes(b"Name: loopx-capability-issue-fix\n" + version_header)
    # Keep the mandatory Core pin intact when isolating a damaged version header.
    with (companion_info / "METADATA").open("ab") as metadata:
        metadata.write(b"Requires-Dist: loopx-core==2.4.1\n")
    member = tmp_path / "loopx/capabilities/issue_fix/workflow_plan.py"
    member.parent.mkdir(parents=True)
    member.touch()
    (companion_info / "RECORD").write_text(f"{member.relative_to(tmp_path).as_posix()},,\n", encoding="utf-8")
    broken = "loopx-core" if damaged == "core" else companion
    if damaged in {"core", "companion"}:
        info = core_info if damaged == "core" else companion_info
        (info / "METADATA").write_bytes(f"Name: {broken}\n".encode() + b"Version: \xff\n")
    if damaged == "record":
        with (companion_info / "RECORD").open("ab") as stream:
            stream.write(b"loopx/invalid\x00.py,,\n")
    installed = {"loopx-core": PathDistribution(core_info), companion: PathDistribution(companion_info)}

    def lookup(name: str) -> PathDistribution:
        if name not in installed:
            raise PackageNotFoundError(name)
        if lookup_fails and name == broken:
            installed[name].read_text("METADATA")
        return installed[name]

    def discover(*, name: str) -> list[PathDistribution]:
        assert name == broken
        return [installed[name]]

    monkeypatch.setattr(python_install_owner, "distribution", lookup)
    monkeypatch.setattr(python_install_owner.Distribution, "discover", discover)
    monkeypatch.setattr(python_install_owner, "find_spec", lambda _: SimpleNamespace(origin=str(member)))
    monkeypatch.setattr(python_install_owner, "__file__", str(tmp_path / "loopx/python_install_owner.py"))

    state = python_install_owner.inspect_builtin_capability_distribution(
        companion, ("loopx.capabilities.issue_fix.workflow_plan",), builtin_cli_present=False,
    )
    assert state["installed"] is True
    assert state["ready"] is False
    assert state["version"] == (None if damaged in {"companion", "missing"} else "2.4.1")
    assert state["core_version"] == (None if damaged == "core" else "2.4.1")
    assert state["reason"] == reason
    if damaged == "record":
        assert "RECORD" in state["missing_resources"]
    else:
        assert state["reasons"] == [reason]
    if damaged == "core":
        for installation_only in (False, True):
            report = doctor.collect_doctor(deep=True, installation_only=installation_only)
            assert not report["ok"] and report["checks"][0]["id"] == reason
            assert "loopx-core" in doctor.render_doctor_markdown(report)
    packet = catalog.build_capability_catalog_packet()
    capability = next(row for row in packet["capabilities"] if row["id"] == "issue-fix")
    provider = next(row for row in packet["providers"] if row["id"] == companion)
    assert provider["unavailable_reason"] == reason
    assert capability["provider_id"] == companion
    assert capability["provider_state"] == {
        "declared": True, "installed": True, "enabled": True, "ready": False,
    }
    assert not issue_fix_workflow_installed(builtin_cli_present=False)


@pytest.mark.parametrize(
    "raw_direct_url",
    [
        "{corrupt-json",
        "",
        "[]",
        json.dumps({"dir_info": None}),
        json.dumps({"dir_info": "invalid"}),
        OSError("unreadable"),
    ],
)
def test_inspect_builtin_capability_distribution_handles_corrupt_direct_url_metadata(
    monkeypatch: pytest.MonkeyPatch,
    raw_direct_url: str | Exception,
) -> None:
    from types import SimpleNamespace

    from loopx import python_install_owner

    package_parent = Path(python_install_owner.__file__).resolve().parent.parent
    module_path = package_parent / "loopx" / "capabilities" / "issue_fix" / "workflow_plan.py"
    assert module_path.is_file()

    def _read_text(name: str) -> str | None:
        if name == "direct_url.json":
            if isinstance(raw_direct_url, Exception):
                raise raw_direct_url
            return raw_direct_url
        if name == "RECORD":
            return "loopx/capabilities/issue_fix/workflow_plan.py,,\n"
        return None

    fake_dist = SimpleNamespace(
        version="2.4.1",
        metadata={"Version": "2.4.1"},
        read_text=_read_text,
        files=[],
        locate_file=lambda path: package_parent / str(path),
    )
    monkeypatch.setattr(
        python_install_owner,
        "distribution",
        lambda name: fake_dist if name in {"loopx-core", "loopx-capability-issue-fix"} else (_ for _ in ()).throw(KeyError(name)),
    )
    monkeypatch.setattr(
        python_install_owner,
        "find_spec",
        lambda module: SimpleNamespace(origin=str(module_path)) if module == "loopx.capabilities.issue_fix.workflow_plan" else None,
    )

    state = python_install_owner.inspect_builtin_capability_distribution(
        "loopx-capability-issue-fix",
        ("loopx.capabilities.issue_fix.workflow_plan",),
        builtin_cli_present=False,
    )

    assert state["installed"] is True
    assert state["ready"] is False
    assert "invalid_companion_metadata" in state["reasons"]
    assert state["reason"] == "invalid_companion_metadata"
    assert not python_install_owner.builtin_capability_installed(
        "loopx-capability-issue-fix",
        ("loopx.capabilities.issue_fix.workflow_plan",),
        builtin_cli_present=False,
    )


@pytest.mark.parametrize(
    ("core_version", "record_kind", "pins_core", "expected"),
    [
        pytest.param("2.4.1", "metadata", True, "loopx-core", id="matching-meta"),
        pytest.param("2.4.0", "metadata", True, "loopx", id="different-release"),
        pytest.param("2.4.1", "runtime", True, "loopx", id="monolith-with-shared-files"),
        pytest.param("2.4.1", "missing", True, "loopx", id="missing-record"),
        pytest.param("2.4.1", "metadata", False, "loopx", id="no-exact-core-dependency"),
        pytest.param(None, "metadata", True, "loopx", id="missing-core"),
    ],
)
def test_runtime_distribution_only_defers_for_matching_meta(
    tmp_path: Path, core_version: str | None, record_kind: str, pins_core: bool, expected: str,
) -> None:
    from importlib.metadata import PackageNotFoundError

    from loopx.python_install_owner import installed_loopx_distribution

    metadata = tmp_path / "loopx-2.4.1.dist-info"
    metadata.mkdir()
    requirement = "Requires-Dist: loopx-core==2.4.1\n" if pins_core else ""
    (metadata / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: loopx\nVersion: 2.4.1\n{requirement}", encoding="utf-8",
    )
    if record_kind != "missing":
        records = [f"{metadata.name}/{name},,\n" for name in ("METADATA", "WHEEL", "RECORD")]
        if record_kind == "runtime":
            records.append("loopx/__init__.py,,\n")
        (metadata / "RECORD").write_text("".join(records), encoding="utf-8")

    distributions = {"loopx": PathDistribution(metadata)}
    if core_version is not None:
        core_metadata = tmp_path / f"loopx_core-{core_version}.dist-info"
        core_metadata.mkdir()
        (core_metadata / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: loopx-core\nVersion: {core_version}\n", encoding="utf-8",
        )
        distributions["loopx-core"] = PathDistribution(core_metadata)

    def lookup(name: str) -> PathDistribution:
        if name not in distributions:
            raise PackageNotFoundError(name)
        return distributions[name]

    assert installed_loopx_distribution(lookup).name == expected


@pytest.mark.parametrize(
    ("requirement", "provided_extra", "constrained"),
    [
        (None, None, False),
        (b"loopx-core==2.4.1\nSummary: \xff", None, True),
        ("loopx-core", None, False),
        ("loopx-core-tools==2.4.1", None, False),
        ("loopx-core==2.4.1", None, True),
        ('LoopX_Core [standard] (== 2.4.1); extra == "installed-suite"', None, True),
        (f'loopx-core==2.4.1; sys_platform != "{sys.platform}"', None, False),
        (f'loopx-core==2.4.1; sys_platform == "{sys.platform}"', None, True),
        (f'loopx-core==2.4.1; sys_platform != "{sys.platform}" or python_version >= "3.11"', None, True),
        (f'loopx-core==2.4.1; sys_platform != "{sys.platform}" and extra == "suite"', "suite", False),
        (f'loopx-core==2.4.1; sys_platform == "{sys.platform}" and extra == "preview-suite"', "Preview_Suite", True),
    ],
)
def test_core_install_detects_reverse_dependency_from_installed_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    requirement: str | bytes | None,
    provided_extra: str | None,
    constrained: bool,
) -> None:
    core = tmp_path / "loopx_core-2.4.1.dist-info"
    core.mkdir()
    (core / "METADATA").write_text("Metadata-Version: 2.1\nName: loopx-core\nVersion: 2.4.1\n", encoding="utf-8")
    (core / "INSTALLER").write_text("pip\n", encoding="utf-8")
    if requirement is not None:
        peer = tmp_path / "loopx_workspace-2.4.1.dist-info"
        peer.mkdir()
        optional_feature = f"Provides-Extra: {provided_extra}\n" if provided_extra else ""
        header = f"Metadata-Version: 2.1\nName: loopx-workspace\nVersion: 2.4.1\n{optional_feature}Requires-Dist: "
        raw = requirement if isinstance(requirement, bytes) else requirement.encode("utf-8")
        (peer / "METADATA").write_bytes(header.encode("utf-8") + raw + b"\n")
    monkeypatch.setattr(doctor, "_python_distribution_owning_module", lambda _: PathDistribution(core))
    monkeypatch.setattr(python_install_owner, "distributions", lambda: distributions(path=[str(tmp_path)]))

    installation = doctor.python_distribution_install(tmp_path / "loopx/doctor.py")

    assert installation["distribution_name"] == "loopx-core"
    assert installation["requires_matched_release"] is constrained


@pytest.mark.parametrize(
    ("metadata_state", "separator", "algorithm", "constrained"),
    [
        ("missing", "/", "sha256", True),
        ("directory", "/", "sha256", True),
        ("missing_version", "/", "sha256", True),
        ("truncated", "/", "sha256", True),
        ("changed", "/", "sha256", True),
        ("healthy", "/", "sha256", False),
        ("changed", "\\", "sha256", True),
        ("healthy", "\\", "sha256", False),
        ("healthy", "/", "shake_128", True),
    ],
)
def test_core_upgrade_with_peer_without_reported_dependencies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, metadata_state: str,
    separator: str, algorithm: str, constrained: bool,
) -> None:
    peer = tmp_path / "sample_peer-1.dist-info"
    peer.mkdir()
    complete = b"Metadata-Version: 2.1\nName: sample-peer\nVersion: 1\n"
    recorded = complete
    if metadata_state in {"truncated", "changed"}:
        recorded += b"Requires-Dist: loopx-core==2.4.1\n"
    digest = hashlib.new(algorithm, recorded)
    checksum = digest.digest() if digest.digest_size else digest.digest(32)
    encoded = base64.urlsafe_b64encode(checksum).rstrip(b"=").decode()
    (peer / "RECORD").write_text(
        f"sample_peer.py,,\n{peer.name}{separator}METADATA,{algorithm}={encoded},{len(recorded)}\n",
        encoding="utf-8",
    )
    metadata = peer / "METADATA"
    if metadata_state == "directory":
        metadata.mkdir()
    elif metadata_state == "missing_version":
        metadata.write_bytes(complete.rsplit(b"Version: ", 1)[0])
    elif metadata_state == "changed":
        metadata.write_bytes(recorded.replace(b"loopx-core", b"other-core"))
    elif metadata_state != "missing":
        metadata.write_bytes(complete)
    monkeypatch.setattr(python_install_owner, "distributions", lambda: distributions(path=[str(tmp_path)]))

    assert python_install_owner.core_upgrade_requires_matched_release() is constrained


def test_read_editable_direct_url_rejects_null_dir_info_and_unreadable_file_on_path_distribution(
    tmp_path: Path,
) -> None:
    from loopx import __version__, python_install_owner, release_manifest

    dist_info = tmp_path / "loopx_capability_issue_fix-2.4.1.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: loopx-capability-issue-fix\nVersion: {__version__}\n",
        encoding="utf-8",
    )
    (dist_info / "RECORD").write_text(
        "loopx/capabilities/issue_fix/workflow_plan.py,,\n",
        encoding="utf-8",
    )
    installed = PathDistribution(dist_info)

    # Absent direct_url.json is a valid non-editable wheel install.
    assert python_install_owner.read_editable_direct_url(installed) is False
    assert "loopx/capabilities/issue_fix/workflow_plan.py" in release_manifest._owned_runtime_files(installed)

    direct_url = dist_info / "direct_url.json"
    direct_url.write_text(json.dumps({"dir_info": None}), encoding="utf-8")
    assert python_install_owner.read_editable_direct_url(installed) is None
    assert release_manifest._owned_runtime_files(installed) == {}

    if os.name != "nt" and os.geteuid() != 0:
        direct_url.write_text(json.dumps({"url": "file:///wheel.whl"}), encoding="utf-8")
        direct_url.chmod(0o000)
        try:
            assert python_install_owner.read_editable_direct_url(installed) is None
            assert release_manifest._owned_runtime_files(installed) == {}
        finally:
            direct_url.chmod(0o644)

    direct_url.unlink()
    direct_url.mkdir()
    try:
        assert python_install_owner.read_editable_direct_url(installed) is None
        assert release_manifest._owned_runtime_files(installed) == {}
    finally:
        direct_url.rmdir()


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs POSIX permission bits")
def test_doctor_survives_unreadable_skill_roots_and_project_state(tmp_path: Path) -> None:
    import subprocess
    import sys

    home, project = tmp_path / "home", tmp_path / "project"
    skills = home / ".codex" / "skills"
    (skills / "loopx-project").mkdir(parents=True)
    (project / ".loopx").mkdir(parents=True)
    (project / ".loopx" / "registry.json").write_text('{"goals": []}', encoding="utf-8")
    env = {key: value for key, value in os.environ.items()
           if key not in {"CODEX_HOME", "AGY_HOME", "ANTIGRAVITY_HOME", "LOOPX_RUNTIME_ROOT", "LOOPX_RELEASE_ROOT"}}
    # A host sandbox can deny listing these; doctor must report, not abort.
    unreadable = (skills, project / ".loopx")
    for path in unreadable:
        path.chmod(0o000)
    try:
        result = subprocess.run(
            [sys.executable, "-m", "loopx.entrypoint", "--format", "json", "doctor"],
            cwd=project, env={**env, "HOME": str(home), "LOOPX_USAGE_PING": "0"},
            capture_output=True, text=True, timeout=180,
        )
    finally:
        for path in unreadable:
            path.chmod(0o700)
    assert "Traceback" not in result.stderr
    assert isinstance(json.loads(result.stdout), dict)


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs POSIX permission bits")
@pytest.mark.parametrize("unreadable_target", ["skills", "home"])
def test_doctor_survives_unreadable_antigravity_skill_root(
    tmp_path: Path, unreadable_target: str
) -> None:
    import subprocess
    import sys

    agy_home = tmp_path / "agy-home"
    skills = agy_home / "skills"
    skills.mkdir(parents=True)
    env = {
        key: value
        for key, value in os.environ.items()
        if key
        not in {
            "AGY_HOME",
            "ANTIGRAVITY_HOME",
            "CODEX_HOME",
            "LOOPX_RUNTIME_ROOT",
            "LOOPX_RELEASE_ROOT",
        }
    }
    locked = skills if unreadable_target == "skills" else agy_home
    locked.chmod(0o000)
    try:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "loopx.entrypoint",
                "--format",
                "json",
                "doctor",
                "--agent-type",
                "agy",
            ],
            cwd=tmp_path,
            env={
                **env,
                "HOME": str(tmp_path / "home"),
                "AGY_HOME": str(agy_home),
                "LOOPX_USAGE_PING": "0",
            },
            capture_output=True,
            text=True,
            timeout=180,
        )
    finally:
        locked.chmod(0o700)
    assert "Traceback" not in result.stderr
    assert isinstance(json.loads(result.stdout), dict)


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs POSIX permission bits")
def test_antigravity_thread_activity_helpers_survive_unreadable_paths(
    tmp_path: Path,
) -> None:
    from loopx.hosts.agy import thread_activity

    locked_parent = tmp_path / "locked-parent"
    hooks_file = locked_parent / "hooks.json"
    launch_agents = locked_parent / "LaunchAgents"
    state_dir = locked_parent / "watchdog-state"
    brain_root = locked_parent / "brain"
    conv_dir = brain_root / "conv-123"
    launch_agents.mkdir(parents=True)
    state_dir.mkdir(parents=True)
    conv_dir.mkdir(parents=True)
    hooks_file.write_text('{"loopx":{"Stop":[]}}\n', encoding="utf-8")

    # Symlink rejection remains fail-closed even when readable.
    symlink_hooks = tmp_path / "hooks-link.json"
    symlink_hooks.symlink_to(hooks_file)
    assert thread_activity._inspect_hooks_antigravity_watchdogs(
        symlink_hooks, platform="darwin"
    ) == ([], [])

    locked_parent.chmod(0o000)
    try:
        assert thread_activity._inspect_hooks_antigravity_watchdogs(
            hooks_file, platform="darwin"
        ) == ([], [])
        assert (
            thread_activity.inspect_antigravity_watchdog_states(
                launch_agents_dir=launch_agents
            )
            == {}
        )
        assert (
            thread_activity._read_watchdog_confirmed_deliveries(
                state_dir,
                goal_id="goal-1",
                agent_id="agent-1",
                conversation_id="conv-123",
            )
            == []
        )
        assert thread_activity.observe_antigravity_thread_execution_identity(
            "conv-123", brain_root=brain_root
        ) == {"status": "unavailable", "reason": "host_store_unavailable"}
        assert thread_activity._safe_conversation_dir(brain_root, "conv-123") is None
    finally:
        locked_parent.chmod(0o700)


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs POSIX permission bits")
def test_doctor_and_skill_readback_helpers_survive_unreadable_targets(tmp_path: Path) -> None:
    from loopx import skill_install_readback

    runtime_root = tmp_path / "runtime"
    (runtime_root / "goals").mkdir(parents=True)
    runtime_root.chmod(0o000)
    try:
        event = doctor.latest_promotion_readiness_event(runtime_root)
    finally:
        runtime_root.chmod(0o700)
    assert event["available"] is False

    skill_dir = tmp_path / "skill"
    skill_dir.mkdir()
    skill_md = skill_dir / "SKILL.md"
    skill_md.write_text("required phrase\n", encoding="utf-8")

    for locked_target, restore_mode in ((skill_md, 0o600), (skill_dir, 0o700)):
        locked_target.chmod(0o000)
        try:
            assert doctor.skill_has_required_phrases(skill_md, ("required phrase",)) is False
            assert skill_install_readback.hash_skill_tree(skill_dir) == {
                "available": False,
                "sha256": None,
                "file_count": 0,
            }
        finally:
            locked_target.chmod(restore_mode)

    nested_parent = tmp_path / "nested"
    nested_skill = nested_parent / "skill"
    nested_skill.mkdir(parents=True)
    (nested_skill / "SKILL.md").write_text("required phrase\n", encoding="utf-8")
    nested_parent.chmod(0o000)
    try:
        assert skill_install_readback.hash_skill_tree(nested_skill) == {
            "available": False,
            "sha256": None,
            "file_count": 0,
        }
    finally:
        nested_parent.chmod(0o700)
@pytest.mark.parametrize(
    ("layout", "expected_core", "expected_monolithic"),
    [
        ("bare-core", True, False),
        ("split-meta", True, False),
        ("monolithic", False, True),
        ("unrelated-core", False, True),
    ],
)
def test_cli_install_mode_follows_the_loaded_core(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, layout, expected_core, expected_monolithic,
) -> None:
    from importlib.metadata import PackageNotFoundError
    from importlib.machinery import ModuleSpec

    from loopx import python_install_owner

    active = tmp_path / "active"
    core_root = tmp_path / "elsewhere" if layout == "unrelated-core" else active
    core = PathDistribution(core_root / "loopx_core-2.0.0.dist-info")
    installed = {}
    if layout != "monolithic":
        installed["loopx-core"] = core
    if layout != "bare-core":
        installed["loopx"] = PathDistribution(active / "loopx-2.0.0.dist-info")

    def lookup(name: str) -> PathDistribution:
        if name not in installed:
            raise PackageNotFoundError(name)
        return installed[name]

    def find_parser(name: str) -> ModuleSpec | None:
        assert name == "loopx.cli"
        return None if layout == "bare-core" else ModuleSpec(name, loader=None)

    monkeypatch.setattr(python_install_owner, "__file__", str(active / "loopx/python_install_owner.py"))
    monkeypatch.setattr(python_install_owner, "distribution", lookup)
    monkeypatch.setattr(python_install_owner, "find_spec", find_parser)

    assert python_install_owner.active_core_distribution() is (core if expected_core else None)
    assert python_install_owner.monolithic_cli_available() is expected_monolithic


@pytest.mark.parametrize(
    ("assembly", "reason"),
    [
        ("complete", None),
        ("unowned-workspace", "release_dependency_unavailable"),
        ("normalized-pins", None),
        ("missing-pin", "invalid_companion_metadata"),
        ("duplicate-pin", "invalid_companion_metadata"),
        ("wrong-cli-name", "invalid_companion_metadata"),
        ("wrong-cli-digest", "invalid_companion_metadata"),
        ("damaged-toolkit", "release_dependency_unavailable"),
        ("missing-dependency", "release_dependency_unavailable"),
        ("unreadable-dependency-metadata", "release_dependency_unavailable"),
        ("wrong-companion-name", "release_dependency_unavailable"),
        ("missing-core-pin", "release_dependency_unavailable"),
        ("duplicate-core-pin", "release_dependency_unavailable"),
        ("wrong-core-pin", "release_dependency_unavailable"),
        ("truncated-description", "release_dependency_unavailable"),
        ("different-version", "release_dependency_unavailable"),
        ("unowned-handler", "unowned_files"),
        ("aliased-prefix", None),
        ("missing-helper", "missing_files"),
        ("missing-catalog", "missing_files"),
    ],
)
def test_split_cli_compatibility_requires_exact_release_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, assembly: str, reason: str | None,
) -> None:
    from importlib.metadata import PackageNotFoundError
    from importlib.machinery import ModuleSpec

    from loopx import cli_runtime, python_install_owner

    from loopx.capabilities.benchmark_catalog.catalog_entry import BENCHMARK_TOOLKIT_STARTUP_MODULES

    version = "2.0.0"
    packages = (
        "loopx-core", "loopx-workspace", "loopx-capability-agent-turn-recall",
        "loopx-capability-benchmark-toolkit", "loopx-capability-content-ops", "loopx-capability-issue-fix",
        "loopx-capability-material-lifecycle", "loopx-capability-pull-request-review",
        "loopx-capability-research",
    )
    compatibility_assets = python_install_owner.CLI_COMPAT_RESOURCES
    if assembly == "unowned-handler":
        handler = "loopx/cli_commands/canary.py"
        compatibility_assets = tuple(asset for asset in compatibility_assets if asset != handler)
        (tmp_path / handler).parent.mkdir(parents=True)
        (tmp_path / handler).touch()
    elif assembly == "missing-catalog":
        compatibility_assets = tuple(asset for asset in compatibility_assets if asset != "loopx/canary/catalog_markdown.py")
    elif assembly == "missing-helper":
        helper = "loopx/control_plane/testing/release_commit_qualification.py"
        compatibility_assets = tuple(asset for asset in compatibility_assets if asset != helper)
    origins = {
        "loopx.cli": tmp_path / "loopx/cli.py",
        "loopx.canary": tmp_path / "loopx/canary/__init__.py",
    }

    toolkit = python_install_owner.BENCHMARK_TOOLKIT_DISTRIBUTION
    origins.update({name: tmp_path.joinpath(*name.split(".")).with_suffix(".py")
                    for name in BENCHMARK_TOOLKIT_STARTUP_MODULES})
    initializer = "loopx/capabilities/benchmark_toolkit/__init__.py"
    toolkit_assets = (
        initializer,
        *(name.replace(".", "/") + ".py" for name in BENCHMARK_TOOLKIT_STARTUP_MODULES
          if name != "loopx.capabilities.benchmark_toolkit"),
    )

    install_prefix = tmp_path
    if assembly == "aliased-prefix":
        install_prefix = tmp_path / "prefix-alias"
        try:
            install_prefix.symlink_to(tmp_path, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"directory symlink unavailable: {exc}")

    def write_distribution(name: str, release: str, *, pins=(), assets=()) -> PathDistribution:
        info = tmp_path / f"{name.replace('-', '_')}-{release}.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {release}\n"
            + "".join(f"Requires-Dist: {pin}\n" for pin in pins),
            encoding="utf-8",
        )
        digest = base64.urlsafe_b64encode(hashlib.sha256(b"\n").digest()).rstrip(b"=").decode()
        (info / "RECORD").write_text(
            "".join(f"{asset},sha256={digest},1\n" for asset in assets), encoding="utf-8",
        )
        for asset in assets:
            path = tmp_path / asset
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"\n")
        return PathDistribution(install_prefix / info.name)

    installed = {}
    for name in packages:
        if name == "loopx-workspace" and assembly == "missing-dependency":
            continue
        release = "1.9.0" if name == "loopx-workspace" and assembly == "different-version" else version
        pins = () if name == "loopx-core" else (f"loopx-core=={release}",)
        if name == "loopx-workspace":
            if assembly == "missing-core-pin":
                pins = ()
            elif assembly == "wrong-core-pin":
                pins = ("loopx-core==1.9.0",)
            elif assembly == "duplicate-core-pin":
                pins = pins * 2
            elif assembly == "normalized-pins":
                pins = (f"LoopX_Core == {version}",)
        installed[name] = write_distribution(name, release, pins=pins, assets=toolkit_assets if name == toolkit else ())
        if name == toolkit and assembly == "damaged-toolkit":
            (tmp_path / initializer).write_bytes(b"!")
        if name != "loopx-workspace":
            continue
        info = tmp_path / f"loopx_workspace-{release}.dist-info"
        metadata = info / "METADATA"
        if assembly == "unreadable-dependency-metadata":
            metadata.write_bytes(b"\xff")
        elif assembly == "wrong-companion-name":
            metadata.write_bytes(metadata.read_bytes().replace(b"loopx-workspace", b"loopx-unrelated"))
        elif assembly == "truncated-description":
            full = metadata.read_bytes() + b"\nWorkspace description\n"
            (info / "RECORD").write_text(f"{info.name}/METADATA,,{len(full)}\n", encoding="utf-8")
    pins = tuple(f"{name}=={version}" for name in packages)
    if assembly == "duplicate-pin":
        pins += pins[:1]
    elif assembly == "normalized-pins":
        pins = tuple(pin.replace("==", " == ") for pin in pins)
    installed["loopx-cli-compat"] = write_distribution(
        "loopx-cli-compat", version,
        pins=pins[:-1] if assembly == "missing-pin" else pins, assets=compatibility_assets,
    )

    cli_info = tmp_path / f"loopx_cli_compat-{version}.dist-info"
    if assembly == "wrong-cli-name":
        metadata = cli_info / "METADATA"
        metadata.write_bytes(metadata.read_bytes().replace(b"loopx-cli-compat", b"loopx-unrelated"))
    elif assembly == "wrong-cli-digest":
        with (cli_info / "RECORD").open("a", encoding="utf-8") as record:
            record.write(f"{cli_info.name}/METADATA,sha256=wrong,\n")

    def lookup(name: str) -> PathDistribution:
        if name not in installed:
            raise PackageNotFoundError(name)
        return installed[name]

    monkeypatch.setattr(python_install_owner, "__file__", str(tmp_path / "loopx/python_install_owner.py"))
    monkeypatch.setattr(python_install_owner, "distribution", lookup)
    monkeypatch.setattr(
        python_install_owner, "find_spec", lambda name: ModuleSpec(name, loader=None, origin=str(origins[name])),
    )

    def inspect_workspace(*, builtin_cli_present: bool) -> dict[str, bool]:
        assert builtin_cli_present is False
        assert reason is None or assembly == "unowned-workspace"
        return {"ready": assembly != "unowned-workspace"}

    monkeypatch.setattr(cli_runtime, "inspect_workspace_distribution", inspect_workspace)
    state = python_install_owner.inspect_cli_compatibility_distribution()
    assert python_install_owner.split_cli_compatibility_ready() is state["ready"]

    assert state["installed"] is True
    assert state["ready"] is (reason is None)
    assert state["reason"] == reason
    if assembly == "unowned-handler":
        assert state["unowned_resources"] == ["loopx/cli_commands/canary.py"]
    elif assembly == "missing-catalog":
        assert state["missing_resources"] == ["loopx/canary/catalog_markdown.py"]
    elif assembly == "missing-helper":
        assert state["missing_resources"] == ["loopx/control_plane/testing/release_commit_qualification.py"]
    dependency = toolkit if assembly == "damaged-toolkit" else "loopx-workspace"
    assert state.get("unavailable_dependencies", []) == (
        [f"{dependency}=={version}"] if reason == "release_dependency_unavailable" else []
    )

    if assembly in {
        "wrong-companion-name", "missing-core-pin", "wrong-core-pin", "duplicate-core-pin", "truncated-description",
    }:
        companion = python_install_owner.inspect_builtin_capability_distribution(
            "loopx-workspace", (), builtin_cli_present=False,
        )
        assert not companion["ready"]
        assert "invalid_companion_metadata" in companion["reasons"]
