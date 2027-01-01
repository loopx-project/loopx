"""Identify the Python installer that owns this LoopX install, and render the
commands that installer needs so the host that prints them can run them.

Native Windows prints PowerShell guidance, where a quoted executable path is a
string literal rather than a command; POSIX keeps shell quoting.
"""

from __future__ import annotations

import base64
import csv
import hashlib
from dataclasses import dataclass
from functools import cache
from collections.abc import Callable
from importlib.metadata import Distribution, PackageNotFoundError, PackagePath, distribution, distributions
from importlib.util import find_spec
import json
import os
from pathlib import Path
import re
import shlex
from typing import Any


CLI_COMPAT_DISTRIBUTION = "loopx-cli-compat"
# RECORD alone cannot reveal a file removed along with its ownership entry.
CLI_COMPAT_RESOURCES = (
    "loopx/canary/__init__.py",
    "loopx/canary/catalog_markdown.py",
    "loopx/canary/core_domain_profiles.py",
    "loopx/canary/family_profiles.py",
    "loopx/canary/maintainability_ratchet.py",
    "loopx/canary/module_metric_baseline.json",
    "loopx/canary/package_profiles.py",
    "loopx/canary/planner.py",
    "loopx/canary/premerge.py",
    "loopx/canary/qualification_profiles.py",
    "loopx/canary/quality_surface_catalog.py",
    "loopx/canary/release_profiles.py",
    "loopx/canary/runner.py",
    "loopx/canary/smoke_health.py",
    "loopx/canary/smoke_profiles.py",
    "loopx/canary/workflow_domain_profiles.py",
    "loopx/cli.py",
    "loopx/cli_commands/canary.py",
    "loopx/cli_commands/canary_release_qualification.py",
    "loopx/cli_commands/goal_channel.py",
    "loopx/cli_commands/goal_channel_operation.py",
    "loopx/control_plane/testing/__init__.py",
    "loopx/control_plane/testing/action_portfolio_scenarios.py",
    "loopx/control_plane/testing/actual_default_model_behavior_catalog.py",
    "loopx/control_plane/testing/actual_default_model_behavior_portfolio.py",
    "loopx/control_plane/testing/actual_default_model_behavior_sources.py",
    "loopx/control_plane/testing/actual_default_model_behavior_validators.py",
    "loopx/control_plane/testing/authority_e2e_fixtures.py",
    "loopx/control_plane/testing/authority_e2e_ladder.py",
    "loopx/control_plane/testing/authority_e2e_row_support.py",
    "loopx/control_plane/testing/canary_harness.py",
    "loopx/control_plane/testing/capability_monitor_repair_tool_behavior.py",
    "loopx/control_plane/testing/cli_output_budget.py",
    "loopx/control_plane/testing/cli_output_differential.py",
    "loopx/control_plane/testing/cli_output_differential_allowances.py",
    "loopx/control_plane/testing/cli_output_differential_carriers.py",
    "loopx/control_plane/testing/cli_output_differential_migrations.py",
    "loopx/control_plane/testing/cli_output_semantics.py",
    "loopx/control_plane/testing/continuation_verb_guard.py",
    "loopx/control_plane/testing/control_plane_composition_scenarios.py",
    "loopx/control_plane/testing/decision_replay.py",
    "loopx/control_plane/testing/doubao_model_behavior_actor.py",
    "loopx/control_plane/testing/host_prompt_behavior.py",
    "loopx/control_plane/testing/model_behavior_action_oracles.py",
    "loopx/control_plane/testing/model_behavior_corpus.py",
    "loopx/control_plane/testing/model_behavior_packet_safety.py",
    "loopx/control_plane/testing/model_behavior_qualification.py",
    "loopx/control_plane/testing/model_behavior_retained_cases.py",
    "loopx/control_plane/testing/model_tool_behavior.py",
    "loopx/control_plane/testing/onboarding_model_behavior_qualification.py",
    "loopx/control_plane/testing/quota_fixtures.py",
    "loopx/control_plane/testing/quota_should_run_parity.py",
    "loopx/control_plane/testing/release_commit_qualification.py",
    "loopx/control_plane/testing/release_evaluation_gate.py",
    "loopx/control_plane/testing/release_evaluation_guardrails.py",
    "loopx/control_plane/testing/patch_reevaluation_policy.py",
    "loopx/control_plane/testing/release_metadata.py",
    "loopx/control_plane/testing/replan_semantic_action_behavior.py",
    "loopx/control_plane/testing/replan_semantic_action_fixture.py",
    "loopx/control_plane/testing/replan_vision_closeout_behavior.py",
    "loopx/control_plane/testing/scoped_gate_successor_tool_behavior.py",
    "loopx/control_plane/testing/selected_todo_tool_behavior.py",
    "loopx/control_plane/testing/terminal_settlement_tool_behavior.py",
    "loopx/control_plane/testing/turn_journal_characterization.py",
    "loopx/control_plane/testing/vision_shell_host.py",
)


def _lookup_distribution(name: str) -> tuple[Distribution | None, bool]:
    """Return the installation and whether metadata failed during lookup."""
    try:
        return distribution(name), False
    except PackageNotFoundError:
        return None, False
    except (OSError, UnicodeError):
        # Python 3.15 can read metadata while selecting a distribution.
        # Discovery can still identify the installation by location.
        return next(iter(Distribution.discover(name=name)), None), True


def core_distribution_version(core: Distribution) -> str | None:
    """An unreadable or absent version cannot establish a release match."""
    try:
        return core.version or None
    except (OSError, UnicodeError, KeyError):
        return None


def active_core_distribution() -> Distribution | None:
    """Identify Core from the active package location, including meta installs."""
    try:
        core, _ = _lookup_distribution("loopx-core")
        if core is None:
            return None
        installed = Path(core.locate_file("loopx/python_install_owner.py")).resolve()
    except (PackageNotFoundError, OSError, RuntimeError):
        return None
    return core if installed == Path(__file__).resolve() else None


def monolithic_cli_available() -> bool:
    """The full parser can also be supplied by a separate split distribution."""
    return active_core_distribution() is None and find_spec("loopx.cli") is not None


def inspect_cli_compatibility_distribution(
    *, builtin_cli_present: bool | None = False,
) -> dict[str, Any]:
    """Inspect the fallback and the exact release assembly that can run it."""
    state = inspect_builtin_capability_distribution(
        CLI_COMPAT_DISTRIBUTION,
        ("loopx.cli", "loopx.canary"),
        builtin_cli_present=builtin_cli_present,
        resources=CLI_COMPAT_RESOURCES,
    )
    if not state["ready"] or state["core_version"] is None:
        return state

    version = state["core_version"]
    names = ("loopx-core", *CORE_RUNTIME_COMPANION_DISTRIBUTIONS)
    from .capabilities.benchmark_catalog.catalog_entry import benchmark_toolkit_installed

    unavailable = []
    for name in names:
        try:
            dependency = distribution(name)
            if name == "loopx-core":
                if dependency.version == version:
                    continue
            elif _companion_metadata_matches(dependency, name, version) and (
                name != BENCHMARK_TOOLKIT_DISTRIBUTION or benchmark_toolkit_installed(builtin_cli_present=False)
            ):
                continue
        except (PackageNotFoundError, KeyError, OSError, ValueError):
            pass
        unavailable.append(f"{name}=={version}")
    if not unavailable:
        # Even unrelated fallback commands import the Chat server. Check its
        # ownership here so discovery and direct dispatch see the same state.
        from .cli_runtime import inspect_workspace_distribution

        if not inspect_workspace_distribution(builtin_cli_present=False)["ready"]:
            unavailable.append(f"{WORKSPACE_DISTRIBUTION}=={version}")
    if unavailable:
        state.update(
            ready=False, reason="release_dependency_unavailable", reasons=["release_dependency_unavailable"],
            unavailable_dependencies=unavailable,
        )
    return state


def split_cli_command_order() -> tuple[str, ...]:
    """Use only an intact wheel index. Older installations retain the full parser."""
    try:
        files = distribution(CLI_COMPAT_DISTRIBUTION).files or ()
        for item in files:
            if item.as_posix() != "loopx/cli-command-order.json":
                continue
            if item.hash is None or item.hash.mode != "sha256":
                return ()
            content = distribution_record_path(item).read_bytes()
            digest = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).rstrip(b"=")
            if digest.decode("ascii") != item.hash.value:
                return ()
            names = json.loads(content)
            if isinstance(names, list) and all(isinstance(n, str) and n for n in names):
                return tuple(names)
    except (OSError, PackageNotFoundError, ValueError, csv.Error):
        pass
    return ()


def split_cli_compatibility_ready() -> bool:
    return bool(inspect_cli_compatibility_distribution()["ready"])


@dataclass(frozen=True)
class PythonRuntimeDistribution:
    distribution: Distribution
    raw_meta_requirements: tuple[str, ...] = ()

    @property
    def matched_meta_requirements(self) -> frozenset[str]:
        return frozenset(line.replace(" ", "") for line in self.raw_meta_requirements)

    def node_runtime_dependency_error(self) -> str | None:
        """Check split metadata without changing which RECORD owns the runtime."""
        try:
            from packaging.requirements import Requirement
            from packaging.utils import canonicalize_name

            for name, lines in (
                ("loopx", self.raw_meta_requirements),
                ("loopx-core", self.distribution.requires or ()),
            ):
                for line in lines:
                    requirement = Requirement(line)
                    if canonicalize_name(requirement.name) != "loopx-node-runtime":
                        continue
                    if name == "loopx":
                        return "The split loopx metapackage must not require loopx-node-runtime."
                    if str(requirement.marker) != 'extra == "runtime"':
                        return 'loopx-core may require loopx-node-runtime only with extra == "runtime".'
        except (ImportError, OSError, ValueError):
            return "Cannot verify the optional Node runtime boundary in split package requirements."
        return None


def installed_loopx_distribution(lookup: Callable[[str], Distribution]) -> Distribution:
    """Select the runtime distribution whose RECORD callers can verify."""
    return resolve_loopx_distribution(lookup).distribution


def resolve_loopx_distribution(lookup: Callable[[str], Distribution]) -> PythonRuntimeDistribution:
    """Resolve the runtime owner and any matching dependency-only Meta requirements."""
    try:
        installed = lookup("loopx")
    except PackageNotFoundError:
        return PythonRuntimeDistribution(lookup("loopx-core"))

    # The split release's loopx wheel contains only metadata and pins its Core
    # owner. A full loopx wheel or an editable source install owns its own code.
    try:
        declared = getattr(installed, "requires", None)
        if not declared:
            return PythonRuntimeDistribution(installed)
        version = installed.version
        if not any(line.replace(" ", "") == f"loopx-core=={version}" for line in declared):
            return PythonRuntimeDistribution(installed)
        info = Path(f"loopx-{version}.dist-info")
        records = distribution_recorded_files(installed)
        if not records or any(
            not path.is_relative_to(info) or ".." in path.parts or path in (info, info / "entry_points.txt")
            for path in (Path(name) for name, _ in records)
        ):
            return PythonRuntimeDistribution(installed)
        core = lookup("loopx-core")
        if core.name == "loopx-core" and core.version == version:
            # Preserve original syntax for Doctor, including malformed lines.
            return PythonRuntimeDistribution(core, tuple(declared))
    except (PackageNotFoundError, OSError, ValueError):
        # Missing dependencies or unreadable metadata cannot establish ownership.
        pass
    return PythonRuntimeDistribution(installed)


def distribution_record_path(item: PackagePath) -> Path:
    # PackagePath uses POSIX components and can lose a Windows drive root on
    # Python 3.11. Interpret absolute RECORD entries under native path rules.
    path = Path(str(item))
    return path if path.is_absolute() else Path(item.locate())


def verified_distribution_console(recorded: Path) -> Path | None:
    """Keep the recorded launcher identity when resolving its directory."""
    try:
        expected = recorded.parent.resolve(strict=True) / recorded.name
        resolved = recorded.resolve(strict=True)
        if resolved == expected and resolved.is_file():
            return resolved
    except (OSError, RuntimeError):
        pass
    return None


def is_distribution_artifact(path: Path) -> bool:
    """Whether a recorded package path is an installed runtime artifact rather than bytecode."""
    return "__pycache__" not in path.parts and path.suffix not in {".pyc", ".pyo"}


def distribution_recorded_files(installed: Distribution) -> list[tuple[str, Path]] | None:
    """Read raw wheel RECORD entries without filtering deleted files on disk."""
    try:
        record_text = installed.read_text("RECORD")
    except (OSError, ValueError):
        return None
    if record_text is None:
        if installed.files is None:
            return None
        return [
            (
                item.as_posix(),
                distribution_record_path(item)
                if isinstance(item, PackagePath)
                else Path(item.locate()),
            )
            for item in installed.files
        ]
    # csv accepts NULs, but a recorded path containing one cannot be resolved.
    if "\x00" in record_text:
        return None
    try:
        rows = list(csv.reader(record_text.splitlines()))
    except csv.Error:
        return None
    entries: list[tuple[str, Path]] = []
    for row in rows:
        if not row or not row[0]:
            continue
        # An invalid path makes the ownership manifest unverifiable.
        if "\x00" in row[0]:
            return None
        item = PackagePath(row[0])
        item.dist = installed
        entries.append((item.as_posix(), distribution_record_path(item)))
    return entries


def read_editable_direct_url(installed: Distribution) -> bool | None:
    """Inspect ``direct_url.json`` for editable metadata, returning ``None`` when malformed."""
    try:
        raw_direct_url = installed.read_text("direct_url.json")
        if raw_direct_url is None:
            dist_path = getattr(installed, "_path", None)
            if isinstance(dist_path, (str, os.PathLike)):
                direct_url_path = Path(dist_path) / "direct_url.json"
                try:
                    direct_url_path.lstat()
                except FileNotFoundError:
                    raw_direct_url = None
                else:
                    # PathDistribution.read_text swallows PermissionError and IsADirectoryError as None.
                    raw_direct_url = direct_url_path.read_text(encoding="utf-8")
        direct_url = json.loads(raw_direct_url) if raw_direct_url is not None else {}
    except (OSError, ValueError):
        return None
    if not isinstance(direct_url, dict):
        return None
    if "dir_info" in direct_url:
        dir_info = direct_url["dir_info"]
        if not isinstance(dir_info, dict):
            return None
        return bool(dir_info.get("editable"))
    return False


def inspect_builtin_capability_distribution(
    distribution_name: str,
    modules: tuple[str, ...],
    *,
    builtin_cli_present: bool | None = None,
    resources: tuple[str, ...] = (),
    verify_content: bool = False,
) -> dict[str, Any]:
    """Inspect companion capability installation, version, and file ownership."""
    if builtin_cli_present is None:
        builtin_cli_present = monolithic_cli_available()
    if builtin_cli_present:
        return {
            "distribution": distribution_name,
            "installed": True,
            "ready": True,
            "version": None,
            "core_version": None,
            "reason": None,
            "reasons": [],
            "missing_modules": [],
            "missing_resources": [],
            "unowned_modules": [],
            "unowned_resources": [],
        }
    core, invalid_core = _lookup_distribution("loopx-core")
    core_version = core_distribution_version(core) if core is not None and not invalid_core else None
    implementation, metadata_unreadable = _lookup_distribution(distribution_name)
    if implementation is None:
        return {
            "distribution": distribution_name,
            "installed": False,
            "ready": False,
            "version": None,
            "core_version": core_version,
            "reason": "not_installed",
            "reasons": ["not_installed"],
            "missing_modules": [],
            "missing_resources": [],
            "unowned_modules": [],
            "unowned_resources": [],
        }

    version = None
    if not metadata_unreadable:
        try:
            version = implementation.metadata.get("Version") or None
        except (OSError, UnicodeError):
            pass
    editable_flag = read_editable_direct_url(implementation)
    invalid_metadata = version is None or editable_flag is None or (
        (distribution_name == CLI_COMPAT_DISTRIBUTION or distribution_name in CORE_RUNTIME_COMPANION_DISTRIBUTIONS)
        and not _companion_metadata_matches(implementation, distribution_name, version)
    )
    editable = bool(editable_flag)
    entries = distribution_recorded_files(implementation)
    package_parent = Path(__file__).resolve().parent.parent
    # RECORD, module origins and resources overlap. Resolve each exact spelling
    # once per inspection so a later call still observes repairs and removals.
    @cache
    def resolved(name: str) -> Path:
        return Path(name).resolve()

    recorded = {resolved(str(path)) for _name, path in entries or ()}
    missing_recorded_assets: list[str] = []
    unowned_recorded_assets: list[str] = []
    if entries is None:
        missing_recorded_assets.append("RECORD")
    else:
        for name, path in entries:
            if not (name.startswith("loopx/") and is_distribution_artifact(Path(name))):
                continue
            target = package_parent / name
            if ".." in Path(name).parts or target.is_symlink() or not target.is_file():
                missing_recorded_assets.append(name)
            elif resolved(str(path)) != resolved(str(target)):
                unowned_recorded_assets.append(name)

    missing_modules: list[str] = []
    unowned_modules: list[str] = []
    for module in modules:
        spec = find_spec(module)
        if spec is None or spec.origin is None or not Path(spec.origin).is_file():
            missing_modules.append(module)
            continue
        if resolved(spec.origin) not in recorded:
            unowned_modules.append(module)
    missing_resources: list[str] = list(missing_recorded_assets)
    unowned_resources: list[str] = list(unowned_recorded_assets)
    for resource in resources:
        target = package_parent / resource
        if target.is_symlink() or not target.is_file():
            if resource not in missing_resources:
                missing_resources.append(resource)
        elif resolved(str(target)) not in recorded:
            if resource not in unowned_resources:
                unowned_resources.append(resource)

    reasons: list[str] = []
    if invalid_core or (core is not None and not core_version):
        reasons.append("invalid_core_metadata")
    elif core_version is None:
        reasons.append("core_distribution_missing")
    elif version is not None and version != core_version:
        reasons.append("version_mismatch")
    if invalid_metadata:
        reasons.append("invalid_companion_metadata")
    if editable:
        reasons.append("editable_companion_unsupported")
    if missing_modules or missing_resources:
        reasons.append("missing_files")
    if unowned_modules or unowned_resources:
        reasons.append("unowned_files")
    if verify_content and not reasons:
        sources = tuple(module.replace(".", "/") + ".py" for module in modules)
        if not _recorded_sources_match(implementation, package_parent, sources + resources):
            reasons.append("invalid_companion_metadata")
    return {
        "distribution": distribution_name,
        "installed": True,
        "ready": not reasons,
        "version": version,
        "core_version": core_version,
        "reason": reasons[0] if reasons else None,
        "reasons": reasons,
        "missing_modules": missing_modules,
        "missing_resources": missing_resources,
        "unowned_modules": unowned_modules,
        "unowned_resources": unowned_resources,
    }


def builtin_capability_installed(
    distribution_name: str,
    modules: tuple[str, ...],
    *,
    builtin_cli_present: bool | None = None,
    resources: tuple[str, ...] = (),
) -> bool:
    """Check import locations and matching installed wheel ownership without loading code."""
    return bool(
        inspect_builtin_capability_distribution(
            distribution_name,
            modules,
            builtin_cli_present=builtin_cli_present,
            resources=resources,
        )["ready"]
    )


WORKSPACE_DISTRIBUTION = "loopx-workspace"
# The split build and the installed ownership check use the same boundary.
# Keep shared configuration, evidence and Inbox admission in Core.
WORKSPACE_NATIVE_CHAT_MODULES = (
    "loopx.capabilities.native_chat.codex_task_fold",
    "loopx.capabilities.native_chat.managed_goal_continuation",
    "loopx.capabilities.native_chat.managed_history",
    "loopx.capabilities.native_chat.managed_inbox_read",
    "loopx.capabilities.native_chat.managed_material_review_recovery",
    "loopx.capabilities.native_chat.managed_progress",
    "loopx.capabilities.native_chat.managed_retry",
    "loopx.capabilities.native_chat.managed_route",
    "loopx.capabilities.native_chat.managed_watch",
    "loopx.capabilities.native_chat.managed_worktree",
    "loopx.capabilities.native_chat.model_settings_api",
    "loopx.capabilities.native_chat.pump_witness",
    "loopx.capabilities.native_chat.queue_api",
    "loopx.capabilities.native_chat.report_failure_ledger",
    "loopx.capabilities.native_chat.report_failure_probe",
    "loopx.capabilities.native_chat.report_failure_proof",
    "loopx.capabilities.native_chat.session_calendar_tasks",
    "loopx.capabilities.native_chat.session_queue",
    "loopx.capabilities.native_chat.steward_followup_reconcile",
    "loopx.capabilities.native_chat.steward_managed_mode",
    "loopx.capabilities.native_chat.steward_monitor",
    "loopx.capabilities.native_chat.steward_monitor_config",
    "loopx.capabilities.native_chat.steward_monitor_pump",
    "loopx.capabilities.native_chat.steward_monitor_signals",
    "loopx.capabilities.native_chat.steward_monitor_turns",
    "loopx.capabilities.native_chat.steward_reports",
    "loopx.capabilities.native_chat.steward_turn",
    "loopx.capabilities.native_chat.steward_turn_common",
    "loopx.capabilities.native_chat.steward_turn_context",
    "loopx.capabilities.native_chat.steward_turn_execution",
    "loopx.capabilities.native_chat.steward_turn_recovery",
    "loopx.capabilities.native_chat.transports",
    "loopx.capabilities.native_chat.turn_feedback",
    "loopx.capabilities.native_chat.turn_release",
)
MATERIAL_LIFECYCLE_DISTRIBUTION = "loopx-capability-material-lifecycle"
CONTENT_OPS_DISTRIBUTION = "loopx-capability-content-ops"
RESEARCH_DISTRIBUTION = "loopx-capability-research"
BENCHMARK_TOOLKIT_DISTRIBUTION = "loopx-capability-benchmark-toolkit"
CORE_RUNTIME_COMPANION_DISTRIBUTIONS = (
    WORKSPACE_DISTRIBUTION,
    BENCHMARK_TOOLKIT_DISTRIBUTION,
    "loopx-capability-agent-turn-recall",
    "loopx-capability-pull-request-review",
    "loopx-capability-issue-fix",
    MATERIAL_LIFECYCLE_DISTRIBUTION,
    CONTENT_OPS_DISTRIBUTION,
    RESEARCH_DISTRIBUTION,
)

_CORE_DEPENDENCY_CONSTRAINT = re.compile(
    r"^\s*loopx[-_.]+core\s*(?:\[[^\]]+\]\s*)?\(?\s*(?:==|!=|<=?|>=?|~=|@)",
    re.IGNORECASE,
)


def core_upgrade_requires_matched_release() -> bool:
    """Preserve installed Core constraints that can apply to this environment."""
    try:
        for installed in distributions():
            metadata = installed.metadata
            if metadata is None or any(
                not isinstance(value, str) or not value.strip()
                for value in (metadata.get("Metadata-Version"), metadata.get("Name"), metadata.get("Version"))
            ):
                return True
            if any(
                _CORE_DEPENDENCY_CONSTRAINT.match(requirement) and _core_constraint_applies(requirement, installed)
                for requirement in installed.requires or ()
            ):
                return True
            if not _recorded_metadata_matches(installed):
                return True
        return False
    except (OSError, ValueError, csv.Error):
        # Unreadable peer metadata may contain a constraint on Core.
        return True


def _companion_metadata_matches(installed: Distribution, name: str, version: str) -> bool:
    """Match the split builder's exact, unconditional release pins before dispatch."""
    expected = {"loopx-core"}
    if name == CLI_COMPAT_DISTRIBUTION:
        expected.update(CORE_RUNTIME_COMPANION_DISTRIBUTIONS)
    try:
        metadata = installed.metadata
        names = metadata.get_all("Name") or []
        if len(names) != 1 or re.sub(r"[-_.]+", "-", names[0]).lower() != name:
            return False
        if metadata.get_all("Version") != [version]:
            return False
        for requirement in metadata.get_all("Requires-Dist") or ():
            match = re.fullmatch(r"([A-Za-z0-9_.-]+)\s*==\s*" + re.escape(version), requirement.strip())
            if not match:
                return False
            dependency = re.sub(r"[-_.]+", "-", match[1]).lower()
            if dependency not in expected:
                return False
            expected.remove(dependency)
        return not expected and _recorded_metadata_matches(installed)
    except (KeyError, OSError, ValueError, csv.Error):
        return False


def _recorded_sources_match(installed: Distribution, root: Path, sources: tuple[str, ...]) -> bool:
    """Check selected wheel sources against RECORD without importing their parent."""
    expected = {root / source for source in sources}
    seen: set[Path] = set()
    try:
        # RECORD may use the virtualenv's launch path while the package root is
        # canonical. Accept only an alias of that root, keeping the file checks below.
        prefix = Path(installed.locate_file(""))
        aliases = {}
        if prefix != root and prefix.resolve() == root:
            aliases = {prefix / source: root / source for source in sources}
        for item in installed.files or ():
            path = distribution_record_path(item)
            path = aliases.get(path, path)
            if path not in expected:
                continue
            if path in seen or path.is_symlink() or not path.is_file() or path.stat().st_size != item.size:
                return False
            if item.hash is None or item.hash.mode != "sha256":
                return False
            if _record_digest(path.read_bytes(), item.hash.mode) != item.hash.value:
                return False
            seen.add(path)
    except (OSError, RuntimeError, TypeError, ValueError, csv.Error):
        return False
    return seen == expected


def _record_digest(content: bytes, algorithm: str) -> str | None:
    digest = hashlib.new(algorithm, content)
    if not digest.digest_size:
        return None
    return base64.urlsafe_b64encode(digest.digest()).rstrip(b"=").decode("ascii")


def _recorded_metadata_matches(installed: Distribution) -> bool:
    # A truncated METADATA can still contain every required header. Check
    # available wheel RECORD evidence before trusting an absent dependency.
    record = installed.read_text("RECORD")
    if record is None:
        return True
    for row in csv.reader(record.splitlines()):
        if not row:
            continue
        # RECORD can use either separator on Windows.
        name = row[0].replace("\\", "/")
        if not name.endswith(".dist-info/METADATA"):
            continue
        _, checksum, size = row
        if checksum or size:
            content = installed.locate_file(name).read_bytes()
            if size and len(content) != int(size):
                return False
            if checksum:
                algorithm, expected = checksum.split("=", 1)
                if _record_digest(content, algorithm) != expected:
                    return False
    return True


def _core_constraint_applies(requirement: str, installed: Distribution) -> bool:
    if ";" not in requirement:
        return True
    try:
        from packaging.requirements import Requirement

        marker = Requirement(requirement).marker
        if marker is None:
            return True
        provided_extras = installed.metadata.get_all("Provides-Extra")
        if not provided_extras:
            # Legacy metadata can reference an extra without declaring it.
            return marker.evaluate(context="requirement")
        # Installed metadata records possible extras, not the selected ones.
        return any(marker.evaluate(environment={"extra": extra}) for extra in ("", *provided_extras))
    except (KeyError, ModuleNotFoundError, ValueError):
        # An unreadable condition cannot justify a standalone Core upgrade.
        return True


@dataclass(frozen=True)
class PythonInstallOwner:
    manager: str
    environment: str | None = None


SPLIT_UPDATE_GUIDANCE = (
    "Install the intended split release in a separate environment and run "
    "`loopx doctor --installation-only --deep` there. Reconcile outstanding work "
    "before switching to that environment's executable."
)


def _powershell_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _is_windows_host() -> bool:
    """Whether printed guidance targets PowerShell instead of a POSIX shell."""

    return os.name == "nt"


def interpreter_invocation(python_executable: str, arguments: list[str] | None = None) -> str:
    """The text that runs an interpreter path on the host that prints it.

    POSIX shells run a quoted path directly. PowerShell reads a bare quoted
    path as a string literal, so the ``&`` call operator with a single-quoted
    literal is required; that form also carries spaces and apostrophes in the
    interpreter path. This module owns the renderer because the pip-owned
    upgrade command is the first caller; doctor and update reuse it.
    Arguments, when supplied, use the same host quoting and retain empty values.
    """

    if _is_windows_host():
        return " ".join(
            [f"& {_powershell_literal(python_executable)}",
             *(_powershell_literal(value) for value in arguments or [])]
        )
    return shlex.join([python_executable, *(arguments or [])])


def resolve_python_install_owner(
    *,
    default_installer: str,
    prefix: Path,
) -> PythonInstallOwner:
    """Preserve pipx ownership instead of treating its internal pip as plain pip."""

    metadata_path = prefix / "pipx_metadata.json"
    if not metadata_path.is_file():
        return PythonInstallOwner(manager=default_installer)
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        metadata = {}
    recorded_environment = metadata.get("environment") if isinstance(metadata, dict) else None
    environment = (
        recorded_environment
        if isinstance(recorded_environment, str) and recorded_environment
        else prefix.name
    )
    return PythonInstallOwner(manager="pipx", environment=environment)


def python_distribution_upgrade_command(
    *,
    owner: PythonInstallOwner,
    python_executable: str,
    doctor_command: str,
    distribution_name: str = "loopx",
    standalone_core_qualified: bool = False,
) -> str | None:
    if distribution_name == "loopx-core" and not standalone_core_qualified:
        # Doctor qualifies its installed Core and checks for companion constraints.
        return None
    if owner.manager == "pipx":
        package_command = f"pipx upgrade {shlex.quote(owner.environment or distribution_name)}"
    elif owner.manager == "pip":
        package_command = (
            f"{interpreter_invocation(python_executable)} -m pip install --upgrade {shlex.quote(distribution_name)}"
        )
    else:
        return None
    steps = [package_command]
    if distribution_name == "loopx":
        steps.extend(["loopx workflow-skills --install", "loopx slash-commands --install"])
    return "\n".join([*steps, doctor_command])
