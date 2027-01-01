from __future__ import annotations

import importlib
from concurrent.futures import ThreadPoolExecutor
import os
import sys
from importlib.metadata import PackageNotFoundError, distribution
import subprocess
from pathlib import Path
from typing import Any, Sequence

from .command_invocation import command_argv
from .python_install_owner import (
    distribution_record_path,
    installed_loopx_distribution,
    resolve_loopx_distribution,
    verified_distribution_console,
)
from .release_manifest import release_runtime_identity


REPRESENTATIVE_CLI_IMPORTS = (
    "loopx.cli",
    "loopx.history",
    "loopx.quota",
    "loopx.status",
)
REPRESENTATIVE_CLI_COMMANDS = (
    ("version", ("--version",)),
    ("commands", ("commands", "--format", "json")),
    ("status_help", ("status", "--help")),
    ("quota_help", ("quota", "--help")),
)
REPRESENTATIVE_DISTRIBUTION_PATHS = (
    "loopx/cli.py",
    "loopx/doctor.py",
    "loopx/history.py",
    "loopx/quota.py",
    "loopx/release_candidate.py",
    "loopx/status.py",
    "loopx/cli_commands/doctor.py",
    "loopx/cli_commands/quota.py",
    "loopx/cli_commands/status.py",
)
REPRESENTATIVE_PACKAGE_PATHS = (
    *REPRESENTATIVE_DISTRIBUTION_PATHS,
    "scripts/loopx",
)
CORE_CLI_IMPORTS = ("loopx.cli_runtime", *REPRESENTATIVE_CLI_IMPORTS[1:])
CORE_DISTRIBUTION_PATHS = (
    "loopx/entrypoint.py", "loopx/cli_runtime.py", *REPRESENTATIVE_DISTRIBUTION_PATHS[1:],
)


def _import_summary(module_names: Sequence[str] = REPRESENTATIVE_CLI_IMPORTS) -> dict[str, Any]:
    results: dict[str, str] = {}
    for module_name in module_names:
        try:
            importlib.import_module(module_name)
        except Exception as exc:  # pragma: no cover - partial-package errors vary
            results[module_name] = f"{type(exc).__name__}: {exc}"
        else:
            results[module_name] = "ok"
    failed = sorted(name for name, result in results.items() if result != "ok")
    return {
        "ok": not failed,
        "results": results,
        "failed": failed,
    }


def _command_summary(
    command_path: Path | None, *, invocation_argv: Sequence[str] | None = None,
) -> dict[str, Any]:
    if command_path is None:
        return {"ok": False, "results": {}, "failed": ["command_missing"]}

    def probe(item: tuple[str, tuple[str, ...]]) -> tuple[str, dict[str, Any]]:
        probe_name, args = item
        try:
            result = subprocess.run(
                [*invocation_argv, *args] if invocation_argv is not None else command_argv(command_path, args),
                check=False,
                capture_output=True,
                text=True, encoding="utf-8", errors="replace",
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return probe_name, {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}
        return probe_name, {"ok": result.returncode == 0, "returncode": result.returncode}

    # These are read-only version/catalog/help probes. Preserve every result
    # and its timeout while avoiding serial interpreter startup costs.
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = dict(executor.map(probe, REPRESENTATIVE_CLI_COMMANDS))
    failed = sorted(name for name, result in results.items() if not result.get("ok"))
    return {
        "ok": not failed,
        "results": results,
        "failed": failed,
    }


def _package_path_summary(
    package_root: Path,
    required_paths: Sequence[str] = REPRESENTATIVE_PACKAGE_PATHS,
) -> dict[str, Any]:
    missing = [
        relative
        for relative in required_paths
        if not (package_root / relative).is_file()
    ]
    return {
        "ok": not missing,
        "required": list(required_paths),
        "missing": missing,
    }


def _distribution_command_summary(command_path: Path | None) -> dict[str, Any]:
    if command_path is None:
        return {
            "ok": False,
            "command": None,
            "recorded_commands": [],
            "error": "command_missing",
        }

    try:
        installed = installed_loopx_distribution(distribution)
    except PackageNotFoundError:
        return {
            "ok": False,
            "command": str(command_path),
            "recorded_commands": [],
            "error": "distribution_missing",
        }

    recorded_commands: set[Path] = set()
    verified_commands: set[Path] = set()
    recorded_module = False
    resolved_command = command_path.resolve()
    standalone_core = getattr(installed, "name", None) == "loopx-core"
    for item in installed.files or ():
        if standalone_core and str(item) == "loopx/entrypoint.py":
            recorded_module = (
                distribution_record_path(item).resolve() == resolved_command
                == Path(__file__).with_name("entrypoint.py").resolve()
            )
        if Path(str(item)).name.lower() not in {
            "loopx",
            "loopx.exe",
            "loopx-script.py",
        }:
            continue
        recorded = distribution_record_path(item)
        verified = verified_distribution_console(recorded)
        recorded_commands.add(verified if verified is not None else recorded)
        if verified is not None:
            verified_commands.add(verified)
    return {
        "ok": resolved_command in verified_commands or (recorded_module and bool(verified_commands)),
        **({"distribution_name": "loopx-core"} if getattr(installed, "name", None) == "loopx-core" else {}),
        "command": str(resolved_command),
        "recorded_commands": sorted(str(path) for path in recorded_commands),
        "error": None if recorded_commands else "console_script_not_recorded",
    }


def _representative_cli_checks(
    imports: dict[str, Any],
    commands: dict[str, Any],
) -> list[dict[str, Any]]:
    return [
        {
            "id": "representative_cli_imports",
            "required": True,
            "ok": bool(imports.get("ok")),
            "detail": ",".join(imports.get("failed") or []) or "ok",
        },
        {
            "id": "representative_cli_commands",
            "required": True,
            "ok": bool(commands.get("ok")),
            "detail": ",".join(commands.get("failed") or []) or "ok",
        },
    ]


def collect_release_candidate_checks(
    *,
    command_path: Path | None,
    package_root: Path,
    invocation_root: Path | None,
) -> dict[str, Any]:
    """Run the slower checks used only before promoting a release candidate."""

    imports = _import_summary()
    commands = _command_summary(command_path)
    package_paths = _package_path_summary(package_root)
    command_package_same_root = bool(
        invocation_root and package_root.resolve() == invocation_root.resolve()
    )
    checks = [
        {
            "id": "command_package_same_root",
            "required": True,
            "ok": command_package_same_root,
            "detail": (
                f"invocation_root={invocation_root}; package_root={package_root}"
            ),
        },
        *_representative_cli_checks(imports, commands),
        {
            "id": "representative_package_paths",
            "required": True,
            "ok": bool(package_paths.get("ok")),
            "detail": ",".join(package_paths.get("missing") or []) or "ok",
        },
    ]
    return {
        "schema_version": "loopx_release_candidate_checks_v0",
        "ok": all(check["ok"] for check in checks),
        "checks": checks,
        "representative_cli": {
            "imports": imports,
            "commands": commands,
            "package_paths": package_paths,
        },
    }


def collect_python_distribution_checks(
    *,
    command_path: Path | None,
    package_root: Path,
) -> dict[str, Any]:
    """Validate a wheel/sdist install without requiring source-only wrappers."""

    distribution_command = _distribution_command_summary(command_path)
    verified_command = Path(distribution_command["command"]) if distribution_command["ok"] else None
    standalone_core = distribution_command.get("distribution_name") == "loopx-core"
    imports = _import_summary(CORE_CLI_IMPORTS) if standalone_core else _import_summary()
    if standalone_core and verified_command == Path(__file__).with_name("entrypoint.py").resolve():
        commands = _command_summary(
            verified_command, invocation_argv=[sys.executable, "-I", "-m", "loopx.entrypoint"],
        )
    else:
        commands = _command_summary(verified_command)
    package_paths = _package_path_summary(
        package_root,
        CORE_DISTRIBUTION_PATHS if standalone_core else REPRESENTATIVE_DISTRIBUTION_PATHS,
    )
    checks = [
        {
            "id": "command_package_same_distribution",
            "required": True,
            "ok": bool(distribution_command.get("ok")),
            "detail": (
                f"command={distribution_command.get('command')}; "
                "recorded_commands="
                f"{','.join(distribution_command.get('recorded_commands') or []) or 'none'}"
            ),
        },
        *_representative_cli_checks(imports, commands),
        {
            "id": "representative_distribution_paths",
            "required": True,
            "ok": bool(package_paths.get("ok")),
            "detail": ",".join(package_paths.get("missing") or []) or "ok",
        },
    ]
    return {
        "schema_version": "loopx_python_distribution_checks_v0",
        "ok": all(check["ok"] for check in checks),
        "checks": checks,
        "representative_cli": {
            "imports": imports,
            "commands": commands,
            "package_paths": package_paths,
        },
        "distribution_command": distribution_command,
    }


def collect_deep_install_checks(
    *,
    command_path: Path | None,
    invocation_path: Path | None,
    package_root: Path,
    invocation_root: Path | None,
    distribution_root: str | Path | None,
) -> dict[str, Any]:
    """Select the deep-check contract for the proven installation shape."""

    if distribution_root is not None:
        return collect_python_distribution_checks(
            command_path=invocation_path or command_path,
            package_root=Path(distribution_root),
        )
    return collect_release_candidate_checks(
        command_path=command_path,
        package_root=package_root,
        invocation_root=invocation_root,
    )


def collect_companion_distribution_diagnostics(
    *,
    runtime_identity: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str | None]:
    """Inspect installed companions and companions required by the matching Meta."""
    from .python_install_owner import (
        WORKSPACE_DISTRIBUTION, active_core_distribution,
        inspect_cli_compatibility_distribution, monolithic_cli_available,
    )

    if monolithic_cli_available():
        return [], [], None
    try:
        owner = resolve_loopx_distribution(distribution)
    except PackageNotFoundError:
        return [], [], None
    if getattr(owner.distribution, "name", None) != "loopx-core":
        # A full wheel and Core overwrite the same files in either install
        # order. A dependency-only Meta does not own these runtime files.
        if active_core_distribution() is not None and any(
            str(item) == "loopx/python_install_owner.py"
            and distribution_record_path(item).resolve()
            == Path(__file__).with_name("python_install_owner.py").resolve()
            for item in owner.distribution.files or ()
        ):
            return [], [{
                "id": "python_runtime_distribution_exclusive",
                "required": True,
                "ok": False,
                "detail": "The ordinary loopx distribution and loopx-core own the same runtime files.",
            }], (
                "Install either the ordinary loopx distribution or a matching split package set "
                "in a separate clean environment, run `loopx doctor --installation-only --deep` "
                "there, then switch executables. Do not uninstall either overlapping package "
                "to repair this environment: uninstalling can remove the other package's files."
            )
        return [], [], None
    required_pins = owner.matched_meta_requirements
    from .capabilities.agent_turn_recall.catalog_entry import inspect_agent_turn_recall_distribution
    from .capabilities.benchmark_catalog.catalog_entry import inspect_benchmark_toolkit_distribution
    from .capabilities.content_ops.catalog_entry import inspect_content_ops_distribution
    from .capabilities.deep_research.catalog_entry import inspect_research_workflow_distribution
    from .capabilities.issue_fix.catalog_entry import inspect_issue_fix_workflow_distribution
    from .capabilities.material_lifecycle.catalog_entry import inspect_material_lifecycle_distribution
    from .capabilities.pr_review_queue.catalog_entry import inspect_pull_request_review_distribution
    from .cli_runtime import inspect_workspace_distribution

    inspectors = (
        inspect_workspace_distribution,
        inspect_benchmark_toolkit_distribution,
        inspect_agent_turn_recall_distribution,
        inspect_pull_request_review_distribution,
        inspect_issue_fix_workflow_distribution,
        inspect_material_lifecycle_distribution,
        inspect_content_ops_distribution,
        inspect_research_workflow_distribution,
        inspect_cli_compatibility_distribution,
    )
    companions = [
        item
        for item in (inspect_fn(builtin_cli_present=False) for inspect_fn in inspectors)
        if item["installed"] or f"{item['distribution']}=={item['core_version']}" in required_pins
    ]
    boundary_error = owner.node_runtime_dependency_error()
    checks: list[dict[str, Any]] = [{
        "id": "node_runtime_dependency_boundary",
        "required": True,
        "ok": boundary_error is None,
        "detail": boundary_error or "loopx-node-runtime is optional in the split installation.",
    }]
    fix_parts: list[str] = []
    if boundary_error:
        fix_parts.append(
            "Reinstall matching split packages that keep loopx-node-runtime optional "
            "under `loopx-core[runtime]`."
        )
    # RECORD ownership alone cannot prove the dashboard can serve the bundle.
    # Keep content verification on the Doctor path, off ordinary CLI dispatch.
    for item in companions:
        if item["distribution"] == WORKSPACE_DISTRIBUTION and item["ready"]:
            from .presentation.chat_bundle import validate_bundle

            try:
                validate_bundle(Path(__file__).resolve().parent / "web" / "chat")
            except RuntimeError:
                item.update(ready=False, reason="invalid_chat_bundle", reasons=["invalid_chat_bundle"])
    if companions:
        failing = [item for item in companions if not item["ready"]]
        if failing:
            details: list[str] = []
            for item in failing:
                missing = [
                    *item["missing_modules"],
                    *item["missing_resources"],
                    *item["unowned_modules"],
                    *item["unowned_resources"],
                    *item.get("unavailable_dependencies", ()),
                ]
                name = item["distribution"]
                core_version = item["core_version"]
                installed_version = item["version"]
                matching_pin = f"{name}=={core_version}"
                subject = matching_pin
                if item["installed"]:
                    label = f"{name}=={installed_version}" if installed_version is not None else name
                    subject = f"{label} (core=={core_version})"
                summary = f"{subject}: {','.join(item['reasons'])}"
                if missing:
                    summary += f" [{', '.join(missing)}]"
                details.append(summary)
                if matching_pin in required_pins:
                    action = "Reinstall" if item["installed"] else "Install"
                    fix_parts.append(f"{action} matching `{matching_pin}` to repair the split LoopX installation.")
                elif core_version:
                    fix_parts.append(
                        f"Reinstall matching `{matching_pin}` or uninstall `{name}`."
                    )
                else:
                    fix_parts.append(f"Reinstall matching `{name}` or uninstall `{name}`.")
            checks.append(
                {
                    "id": "companion_distributions_compatible",
                    "required": True,
                    "ok": False,
                    "detail": "; ".join(details),
                }
            )
        else:
            checks.append(
                {
                    "id": "companion_distributions_compatible",
                    "required": True,
                    "ok": True,
                    "detail": "; ".join(
                        f"{item['distribution']}=={item['version']} (core=={item['core_version']})"
                        for item in companions
                    ),
                }
            )
    else:
        checks.append(
            {
                "id": "companion_distributions_compatible",
                "required": False,
                "ok": True,
                "applicable": False,
                "detail": "no optional companion distributions installed",
            }
        )
    if runtime_identity is not None and not runtime_identity.get("release_id"):
        fingerprint = runtime_identity.get("package_fingerprint")
        fingerprint_ok = isinstance(fingerprint, str) and fingerprint.startswith("sha256:")
        checks.append(
            {
                "id": "package_runtime_fingerprint",
                "required": True,
                "ok": fingerprint_ok,
                "detail": (
                    str(fingerprint)
                    if fingerprint_ok
                    else "runtime fingerprint unavailable (version mismatch, missing recorded files, or unowned files in package tree)"
                ),
            }
        )
        if not fingerprint_ok and not fix_parts:
            companion_names = ", ".join(f"`{item['distribution']}`" for item in companions)
            if companion_names:
                fix_parts.append(
                    f"Repair or reinstall `loopx-core` and installed companions ({companion_names}) at the exact Core version."
                )
            else:
                fix_parts.append(
                    "Repair or reinstall `loopx-core` and any optional companion wheel at the exact Core version."
                )
    return companions, checks, " ".join(fix_parts) if fix_parts else None


def progress_review_api_check() -> dict[str, Any]:
    """Check Core's observer API without installing or invoking an observer."""
    check = {"id": "progress_review_api", "required": True, "ok": False}
    try:
        from .extensions import PROGRESS_REVIEW_EXPORTS

        if not PROGRESS_REVIEW_EXPORTS:
            return {**check, "detail": "Empty loopx.extensions.progress_review export declaration"}
        api = importlib.import_module(".extensions.progress_review", __package__)
        missing = [name for name in PROGRESS_REVIEW_EXPORTS if not hasattr(api, name)]
    except Exception as exc:
        # A damaged installation can fail during module initialization as well
        # as lookup. Report only the failure class in the public diagnostic.
        return {**check, "detail": f"Cannot load loopx.extensions.progress_review ({type(exc).__name__})"}
    if missing:
        return {**check, "detail": "Missing loopx.extensions.progress_review exports: " + ", ".join(missing)}
    return {**check, "ok": True}


def collect_installation_doctor(*, deep: bool) -> dict[str, Any]:
    """Validate the package/toolchain without opening registered user projects.

    Installers must not depend on workspace availability or macOS folder
    consent. Keep the same representative package and runtime semantic checks
    as deep doctor; ambient Goal, skill and provider health is a separate read.
    """
    from .control_plane.effect_runtime import collect_effect_runtime_readiness
    from .command_invocation import resolve_command_path
    from .doctor import doctor_invocation_path, python_distribution_install

    invocation, module_owns_route = doctor_invocation_path()
    command = invocation if module_owns_route else invocation or resolve_command_path("loopx")
    package_root = Path(__file__).resolve().parents[1]
    selected = os.environ.get("LOOPX_RELEASE_ROOT")
    runtime = collect_effect_runtime_readiness(deep=deep)
    runtime_identity = release_runtime_identity()
    companions, companion_checks, companion_fix = collect_companion_distribution_diagnostics(
        runtime_identity=runtime_identity,
    )
    checks = [
        {"id": "command_available", "required": True, "ok": command is not None},
        {"id": "typescript_effect_runtime_ready", "required": True,
         "ok": bool(runtime.get("ready")), "detail": runtime.get("status")},
        *companion_checks,
    ]
    if deep:
        checks.append(progress_review_api_check())
    payload: dict[str, Any] = {
        "mode": "deep" if deep else "standard",
        "scope": "installation_only",
        "service_runtime_identity": runtime_identity,
        "python": {"executable": sys.executable},
        "checks": checks,
        "typescript_control_plane": runtime,
        "path": {"loopx": str(command) if command else None},
    }
    if companions:
        payload["companion_distributions"] = companions
    if companion_fix:
        payload["fix"] = companion_fix
    if deep:
        candidate = collect_deep_install_checks(
            command_path=command,
            invocation_path=invocation,
            package_root=package_root,
            invocation_root=Path(selected).expanduser().resolve() if selected else package_root,
            distribution_root=python_distribution_install(
                Path(__file__).with_name("doctor.py").resolve()
            ).get("root"),
        )
        checks.extend(candidate["checks"])
        payload["release_candidate"] = candidate
    payload["ok"] = all(check["ok"] for check in checks)
    return payload
