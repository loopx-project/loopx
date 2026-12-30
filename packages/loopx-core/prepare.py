"""Prepare split LoopX Core, Workspace, capability, and meta distributions.

Build the returned directory with a PEP 517 frontend. No runtime code is copied
back into the repository and the ordinary distribution remains unchanged.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from runpy import run_path

REPOSITORY = Path(__file__).resolve().parents[2]
LARK_TS_SOURCE = Path("packages/loopx-lark/src")
LARK_VENDOR_LICENSE = LARK_TS_SOURCE / "vendor/agent-lark-ui/LICENSE"
CORE_METER_WORKER = Path("loopx/control_plane/measure-worker.cjs")
CORE_METER_ASSETS = Path("loopx/control_plane/meter_assets")
CORE_ZCODE_IMAGES = "loopx/hosts/zcode_goal_mode/images/*.png"
META_SOURCE_PACKAGE = "loopx-meta"
CLI_COMPAT_DISTRIBUTION = "loopx-cli-compat"
CLI_COMPAT_FILES = {
    Path("loopx/cli.py"),
    Path("loopx/cli_commands/canary.py"),
    Path("loopx/cli_commands/canary_release_qualification.py"),
    Path("loopx/cli_commands/goal_channel.py"),
    Path("loopx/cli_commands/goal_channel_operation.py"),
}
CLI_COMPAT_TREES = (Path("loopx/canary"), Path("loopx/control_plane/testing"))
WORKSPACE_DISTRIBUTION = "loopx-workspace"
# Read the installer's stdlib-only manifest without importing the checkout.
WORKSPACE_NATIVE_CHAT_MODULES = run_path(
    str(REPOSITORY / "loopx/python_install_owner.py")
)["WORKSPACE_NATIVE_CHAT_MODULES"]
WORKSPACE_MODULES = {
    "loopx/chat.py",
    *(module.replace(".", "/") + ".py" for module in WORKSPACE_NATIVE_CHAT_MODULES),
    "loopx/dashboard_launcher.py",
    "loopx/cli_commands/support_control.py",
    "loopx/cli_commands/support_control_chat.py",
    "loopx/cli_commands/support_control_chat_endpoint.py",
    "loopx/attached_session.py",
    "loopx/attached_session_api.py",
    "loopx/cli_commands/worker_bridge.py",
    "loopx/control_plane/collaboration/steward_reports.ts",
    "loopx/extensions/lark/steward_reports.py",
    # HTTP adapters that require the Workspace Chat package at import time.
    "loopx/presentation/codex_attached_api.py",
    "loopx/presentation/configuration_api.py",
    "loopx/presentation/explore_results_api.py",
    "loopx/presentation/goal_amendment_api.py",
    "loopx/presentation/goal_direction_api.py",
    "loopx/presentation/request_control_api.py",
    "loopx/presentation/research_analysis_api.py",
    "loopx/presentation/runtime_workspace.py",
}
WORKSPACE_ASSETS = Path("loopx/web/chat")
BENCHMARK_DISTRIBUTION = "loopx-capability-benchmark-toolkit"
BENCHMARK_EXECUTION_PREFIXES = (
    "loopx/capabilities/benchmark_toolkit/",
    "loopx/cli_commands/benchmark_",
)
# Keep the catalog in a namespace package so discovery skips the execution facade.
BENCHMARK_CATALOG_FILES = {
    "loopx/capabilities/benchmark_toolkit/README.md",
    "loopx/capabilities/benchmark_toolkit/catalog_entry.py",
    "loopx/capabilities/benchmark_toolkit/four_arm_contract.py",
}
SOURCE_SUFFIXES = {".py", ".ts", ".mts", ".json", ".mjs", ".js", ".md", ".toml"}
RECALL_DISTRIBUTION = "loopx-capability-agent-turn-recall"
PR_REVIEW_DISTRIBUTION = "loopx-capability-pull-request-review"
ISSUE_FIX_DISTRIBUTION = "loopx-capability-issue-fix"
MATERIAL_LIFECYCLE_DISTRIBUTION = "loopx-capability-material-lifecycle"
CONTENT_OPS_DISTRIBUTION = "loopx-capability-content-ops"
RESEARCH_DISTRIBUTION = "loopx-capability-research"
STANDARD_CAPABILITY_DISTRIBUTIONS = (
    RECALL_DISTRIBUTION,
    PR_REVIEW_DISTRIBUTION,
    ISSUE_FIX_DISTRIBUTION,
)
PR_REVIEW_DIRECTORY = Path("loopx/capabilities/pr_review_queue")
PR_REVIEW_CORE_FILES = {
    "__init__.py", "catalog_entry.py", "goal_configuration.py", "machine_defaults.py",
    "markdown_images.py", "order.py", "review_body.py", "scheduling.py", "README.md",
}
ISSUE_FIX_DIRECTORY = Path("loopx/capabilities/issue_fix")
# Generic PR dependencies and existing acknowledgements retain their readback
# and continuation even when the authoring workflow is absent.
ISSUE_FIX_CORE_FILES = {
    "__init__.py", "catalog_entry.py", "command_templates.py", "correction_settlement.py",
    "correction_settlement_gates.py", "correction_settlement_input.py",
    "README.md", "README.zh-CN.md", "github_public.py", "metadata_preview.py",
    "pr_gate_reconcile.py", "pr_lifecycle.py", "pr_lifecycle_rollout.py",
    "pr_review_ack.py", "pr_wait_hook.py", "pr_wait_reconcile.py",
}
EXPLORE_DIRECTORY = Path("loopx/capabilities/explore")
# Core retains Explore's result event schema, lightweight projection, machine/goal
# configuration adapters, and Goal permission/settlement interfaces.
EXPLORE_CORE_FILES = {
    "__init__.py", "activation.py", "candidate_content.py", "catalog_entry.py",
    "composition_frontier.py", "execution_observation.py", "harness_gate.py",
    "machine_defaults.py", "measurements.py", "research_evidence.py",
    "recent_findings.py", "research_frontier.py", "result_log.py", "result_writeback.py",
    "turn_context.py", "README.md", "README.zh-CN.md",
}
RESEARCH_FILES = {
    Path("loopx/cli_commands/explore.py"),
    Path("loopx/cli_commands/explore_planning_commands.py"),
    Path("loopx/cli_commands/explore_feishu_commands.py"),
    Path("loopx/capabilities/deep_research/runtime.py"),
    Path("loopx/capabilities/external_research/cli.py"),
    Path("loopx/capabilities/external_research/projection.py"),
    Path("loopx/capabilities/external_research/provider_probe.py"),
    Path("loopx/cli_commands/deepresearch.py"),
    Path("loopx/control_plane/capabilities/external_evidence.ts"),
    Path("loopx/extensions/public_github_research.py"),
    EXPLORE_DIRECTORY / "harness_runtime.py",
    EXPLORE_DIRECTORY / "harness_frontier.py",
    EXPLORE_DIRECTORY / "replay_runtime.py",
    EXPLORE_DIRECTORY / "research_bridge.py",
    EXPLORE_DIRECTORY / "todo_branch_plan.py",
    EXPLORE_DIRECTORY / "worker_branch_plan.py",
}
MATERIAL_LIFECYCLE_DIRECTORY = Path("loopx/capabilities/material_lifecycle")
MATERIAL_LIFECYCLE_CORE_FILES = {
    "__init__.py", "catalog_entry.py", "README.md", "README.zh-CN.md",
}
MATERIAL_LIFECYCLE_FILES = {
    Path("loopx/control_plane/capabilities/material_wave_ranking.ts"),
}
CONTENT_OPS_DIRECTORY = Path("loopx/capabilities/content_ops")
CONTENT_OPS_CORE_FILES = {
    "__init__.py",
    "catalog_entry.py",
    "connector_packets.py",
    "experiences/x-composer-preflight-v1.json",
    "markdown.py",
    "schemas.py",
    "social_browser_x.py",
    "surface.py",
    "README.md",
}
VALUE_CONNECTORS_DIRECTORY = Path("loopx/capabilities/value_connectors")
VALUE_CONNECTORS_CORE_FILES = {
    "__init__.py", "catalog_entry.py", "README.md",
}
CONTENT_OPS_FILES = {
    Path("loopx/control_plane/capabilities/content_media.ts"),
    Path("loopx/control_plane/capabilities/content_media_generation.ts"),
    Path("loopx/control_plane/capabilities/content_media_image.ts"),
    Path("loopx/control_plane/capabilities/content_reference.ts"),
}
CAPABILITY_ENTRY_MODULES = {
    BENCHMARK_DISTRIBUTION: {
        Path("loopx/cli_commands/benchmark_dispatch.py"),
        Path("loopx/capabilities/benchmark_toolkit/trajectory_assessment_store.py"),
    },
    RECALL_DISTRIBUTION: {
        Path("loopx/capabilities/agent_turn_recall/cli.py"),
        Path("loopx/capabilities/agent_turn_recall/core.py"),
        Path("loopx/capabilities/agent_turn_recall/turn_memory.py"),
    },
    PR_REVIEW_DISTRIBUTION: {
        Path("loopx/cli_commands/pr_review.py"),
        Path("loopx/cli_commands/pr_review_registration.py"),
        Path("loopx/pr_review.py"),
        Path("loopx/pr_review_merge_readiness.py"),
        PR_REVIEW_DIRECTORY / "core.py",
    },
    ISSUE_FIX_DISTRIBUTION: {
        ISSUE_FIX_DIRECTORY / name for name in ("cli.py", "candidate_preflight.py", "workflow_plan.py", "acceptance_loop.py")
    },
    MATERIAL_LIFECYCLE_DISTRIBUTION: {
        *(MATERIAL_LIFECYCLE_DIRECTORY / name for name in ("cli.py", "architecture.py", "inventory.py", "lifecycle.py", "ranking.py")),
        *MATERIAL_LIFECYCLE_FILES,
    },
    CONTENT_OPS_DISTRIBUTION: {
        CONTENT_OPS_DIRECTORY / "cli.py",
        CONTENT_OPS_DIRECTORY / "media.py",
        CONTENT_OPS_DIRECTORY / "reference.py",
        VALUE_CONNECTORS_DIRECTORY / "cli.py",
        *CONTENT_OPS_FILES,
    },
    RESEARCH_DISTRIBUTION: RESEARCH_FILES,
}


def _implementation_paths(sources: list[Path], directory: Path, core_files: set[str]) -> set[Path]:
    return {
        path for path in sources
        if path.is_relative_to(directory)
        and path.relative_to(directory).as_posix() not in core_files
        and path.suffix in SOURCE_SUFFIXES
    }


def _optional_capability_sources(sources: list[Path]) -> dict[str, set[Path]]:
    tracked = set(sources)
    return {
        BENCHMARK_DISTRIBUTION: {
            path for path in sources
            if path.suffix in SOURCE_SUFFIXES and _benchmark_execution_source(path)
        },
        RECALL_DISTRIBUTION: tracked & CAPABILITY_ENTRY_MODULES[RECALL_DISTRIBUTION],
        PR_REVIEW_DISTRIBUTION: (
            _implementation_paths(sources, PR_REVIEW_DIRECTORY, PR_REVIEW_CORE_FILES)
            | (tracked & CAPABILITY_ENTRY_MODULES[PR_REVIEW_DISTRIBUTION])
        ),
        ISSUE_FIX_DISTRIBUTION: _implementation_paths(sources, ISSUE_FIX_DIRECTORY, ISSUE_FIX_CORE_FILES),
        MATERIAL_LIFECYCLE_DISTRIBUTION: (
            _implementation_paths(sources, MATERIAL_LIFECYCLE_DIRECTORY, MATERIAL_LIFECYCLE_CORE_FILES)
            | (tracked & MATERIAL_LIFECYCLE_FILES)
        ),
        CONTENT_OPS_DISTRIBUTION: (
            _implementation_paths(sources, CONTENT_OPS_DIRECTORY, CONTENT_OPS_CORE_FILES)
            | _implementation_paths(sources, VALUE_CONNECTORS_DIRECTORY, VALUE_CONNECTORS_CORE_FILES)
            | (tracked & CONTENT_OPS_FILES)
        ),
        RESEARCH_DISTRIBUTION: (
            _implementation_paths(sources, EXPLORE_DIRECTORY, EXPLORE_CORE_FILES)
            | (tracked & RESEARCH_FILES)
        ),
    }


def _workspace_source(path: Path) -> bool:
    return (
        path.as_posix() in WORKSPACE_MODULES
        or path.is_relative_to("loopx/chat")
        or path.is_relative_to("loopx/managed_runtime")
        or (path.parent == Path("loopx") and path.name.startswith("chat_"))
    )


def _benchmark_execution_source(path: Path) -> bool:
    name = path.as_posix()
    return name.startswith(BENCHMARK_EXECUTION_PREFIXES) and name not in BENCHMARK_CATALOG_FILES


def _cli_compat_source(path: Path) -> bool:
    return path in CLI_COMPAT_FILES or any(path.is_relative_to(tree) for tree in CLI_COMPAT_TREES)


def prepare_core_source(output: Path, *, repository: Path = REPOSITORY) -> Path:
    repository = repository.resolve()
    sources = _tracked_loopx_sources(repository, LARK_TS_SOURCE.as_posix())
    if LARK_TS_SOURCE / "index.ts" not in sources:
        raise ValueError("missing shared @loopx/lark sources")
    optional = set().union(*_optional_capability_sources(sources).values())
    sources = [path for path in sources if (
                   path.suffix in SOURCE_SUFFIXES
                   or path == LARK_VENDOR_LICENSE
                   or path == CORE_METER_WORKER
                   or path.is_relative_to(CORE_METER_ASSETS)
                   or path.match(CORE_ZCODE_IMAGES)
               )
               and path not in optional
               and not _cli_compat_source(path)
               and not _workspace_source(path)
               and not path.is_relative_to("loopx/web")]
    if not sources or not (repository / "loopx/entrypoint.py").is_file():
        raise ValueError("a complete LoopX source checkout is required")
    with (repository / "pyproject.toml").open("rb") as project:
        release_data_files = tomllib.load(project)["tool"]["setuptools"]["data-files"]
    skill_data_files = {
        target: files for target, files in release_data_files.items()
        if target.startswith("share/loopx/skills/")
    }
    skill_sources = {Path(filename) for files in skill_data_files.values() for filename in files}
    output = _stage_source(output, repository, "loopx-core", sorted(set(sources) | skill_sources))
    # Core starts the same OAR host as the ordinary distribution. Keep staging
    # cheap; the shared build-time helper prepares or verifies its locked bundle.
    shutil.copyfile(repository / "packages/loopx-core/setup.py", output / "setup.py")
    for name in ("package.json", "package-lock.json"):
        shutil.copyfile(repository / name, output / name)
    with (output / "MANIFEST.in").open("a", encoding="utf-8") as manifest:
        manifest.write("include package.json package-lock.json\n")
    # The normal release and Core deliver the same declared host skill data.
    with (output / "pyproject.toml").open("a", encoding="utf-8") as project:
        project.write("\n[tool.setuptools.data-files]\n")
        for target, files in skill_data_files.items():
            project.write(f"{json.dumps(target, ensure_ascii=False)} = {json.dumps(files, ensure_ascii=False)}\n")
    version = run_path(str(repository / "loopx/__init__.py"))["__version__"]
    (output / "requires-standard.txt").write_text(
        "".join(f"{distribution}=={version}\n" for distribution in STANDARD_CAPABILITY_DISTRIBUTIONS),
        encoding="utf-8",
    )
    (output / "requires-runtime.txt").write_text(
        f"loopx-node-runtime=={version}\n", encoding="utf-8",
    )
    return output


def _stage_source(output: Path, repository: Path, distribution: str, sources: list[Path]) -> Path:
    output = output.resolve()
    if output == repository or output.is_relative_to(repository):
        raise ValueError("prepare the distribution outside the source checkout")
    if output.exists() and any(output.iterdir()):
        raise ValueError("the output directory must be empty")
    output.mkdir(parents=True, exist_ok=True)
    for relative in sources:
        source = repository / relative
        if source.is_symlink() or not source.resolve().is_relative_to(repository):
            raise ValueError("distribution source must stay inside the checkout")
        # Resolve @loopx/lark under the same package root as the full wheel.
        target = output / "loopx" / relative if relative.is_relative_to(LARK_TS_SOURCE) else output / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    package = repository / "packages" / distribution
    for name in ("pyproject.toml", "README.md"):
        shutil.copyfile(package / name, output / name)
    for name in ("LICENSE", "LICENSE-MIT", "NOTICE"):
        shutil.copyfile(repository / name, output / name)
    manifest = "recursive-include loopx *.py *.ts *.mts *.json *.mjs *.js *.md *.toml LICENSE\n"
    if distribution == META_SOURCE_PACKAGE:
        manifest = "include VERSION requires-release.txt\n"
    elif distribution == WORKSPACE_DISTRIBUTION:
        manifest += "graft loopx/web/chat\n"
    elif distribution == "loopx-core":
        manifest += f"include {CORE_METER_WORKER.as_posix()}\ngraft {CORE_METER_ASSETS.as_posix()}\n"
        manifest += f"include {CORE_ZCODE_IMAGES}\n"
    elif distribution == CLI_COMPAT_DISTRIBUTION:
        manifest += "include VERSION requires-release.txt\n"
    (output / "MANIFEST.in").write_text(manifest, encoding="utf-8")
    return output


def _tracked_loopx_sources(repository: Path, *extra: str) -> list[Path]:
    names = subprocess.check_output(
        ["git", "ls-files", "--cached", "-z", "--", "loopx", *extra], cwd=repository,
    ).split(b"\0")
    return [Path(name.decode("utf-8")) for name in names if name]


def prepare_workspace_source(output: Path, *, repository: Path = REPOSITORY) -> Path:
    repository = repository.resolve()
    sources = [path for path in _tracked_loopx_sources(repository)
               if path.suffix in SOURCE_SUFFIXES and _workspace_source(path)]
    if not WORKSPACE_MODULES <= {path.as_posix() for path in sources}:
        raise ValueError("the complete LoopX Workspace source is required")
    bundle = repository / WORKSPACE_ASSETS
    if bundle.is_symlink() or not bundle.resolve().is_relative_to(repository):
        raise ValueError("Workspace assets must stay inside the checkout")
    verify = [sys.executable, str(repository / "scripts/chat_bundle.py"), "verify", "--source"]
    subprocess.run([*verify, "--bundle", str(bundle)], cwd=repository, check=True)
    manifest_path = WORKSPACE_ASSETS / "bundle-manifest.json"
    manifest = json.loads((repository / manifest_path).read_text(encoding="utf-8"))
    assets = [WORKSPACE_ASSETS / name for name in sorted(manifest["files"])]
    output = _stage_source(output, repository, WORKSPACE_DISTRIBUTION, [*sources, manifest_path, *assets])
    subprocess.run([*verify, "--bundle", str(output / WORKSPACE_ASSETS)], cwd=repository, check=True)
    version = run_path(str(repository / "loopx/__init__.py"))["__version__"]
    (output / "VERSION").write_text(f"{version}\n", encoding="utf-8")
    (output / "requires-core.txt").write_text(f"loopx-core=={version}\n", encoding="utf-8")
    return output


def prepare_capability_source(
    output: Path, distribution: str, *, repository: Path = REPOSITORY,
) -> Path:
    repository = repository.resolve()
    sources = _optional_capability_sources(_tracked_loopx_sources(repository))[distribution]
    if not CAPABILITY_ENTRY_MODULES[distribution].issubset(sources):
        raise ValueError(f"the complete {distribution} source is required")
    version = run_path(str(repository / "loopx/__init__.py"))["__version__"]
    output = _stage_source(output, repository, distribution, sorted(sources))
    (output / "VERSION").write_text(f"{version}\n", encoding="utf-8")
    (output / "requires-core.txt").write_text(f"loopx-core=={version}\n", encoding="utf-8")
    return output


def prepare_research_source(output: Path, *, repository: Path = REPOSITORY) -> Path:
    return prepare_capability_source(output, RESEARCH_DISTRIBUTION, repository=repository)


SPLIT_RUNTIME_DISTRIBUTIONS = ("loopx-core", WORKSPACE_DISTRIBUTION, *sorted(CAPABILITY_ENTRY_MODULES))


def _pin_release_dependencies(output: Path, repository: Path, distributions: tuple[str, ...]) -> None:
    version = run_path(str(repository / "loopx/__init__.py"))["__version__"]
    (output / "VERSION").write_text(f"{version}\n", encoding="utf-8")
    (output / "requires-release.txt").write_text(
        "".join(f"{distribution}=={version}\n" for distribution in distributions),
        encoding="utf-8",
    )


def prepare_cli_compat_source(output: Path, *, repository: Path = REPOSITORY) -> Path:
    repository = repository.resolve()
    sources = sorted(
        path for path in _tracked_loopx_sources(repository)
        if path.suffix in SOURCE_SUFFIXES and _cli_compat_source(path)
    )
    required = CLI_COMPAT_FILES | {tree / "__init__.py" for tree in CLI_COMPAT_TREES}
    if not required <= set(sources):
        raise ValueError("the complete LoopX CLI source is required")
    output = _stage_source(output, repository, CLI_COMPAT_DISTRIBUTION, sources)
    # Preserve argparse's exact choice order, including aliases. Inspect this
    # checkout, never a previously installed CLI or its providers.
    order = subprocess.check_output([sys.executable, "-I", "-S", "-c", """
import argparse, json, sys
sys.path.insert(0, ".")
from loopx.cli import build_parser
commands = next(a for a in build_parser()._actions if isinstance(a, argparse._SubParsersAction))
print(json.dumps(list(commands.choices)))
"""], cwd=repository)
    (output / "loopx/cli-command-order.json").write_text(
        json.dumps(json.loads(order)), encoding="ascii",
    )
    _pin_release_dependencies(output, repository, SPLIT_RUNTIME_DISTRIBUTIONS)
    return output


def prepare_meta_source(output: Path, *, repository: Path = REPOSITORY) -> Path:
    repository = repository.resolve()
    output = _stage_source(output, repository, META_SOURCE_PACKAGE, [])
    _pin_release_dependencies(output, repository, (*SPLIT_RUNTIME_DISTRIBUTIONS, CLI_COMPAT_DISTRIBUTION))
    return output


def prepare_node_runtime_source(output: Path, *, repository: Path = REPOSITORY) -> Path:
    # Packaging adapter only: the Desktop owner retains official pins, download
    # and safe extraction. Its Core-only staging imports are lazy, so the sdist
    # builds without Core or a source checkout and installs no build support.
    repository = repository.resolve()
    output = _stage_source(output, repository, "loopx-node-runtime", [])
    for source, name in (
        ("scripts/desktop_node_sidecar.py", "desktop_node_sidecar.py"),
        ("packages/loopx-node-runtime/setup.py", "setup.py"),
    ):
        shutil.copyfile(repository / source, output / name)
    version = run_path(str(repository / "loopx/__init__.py"))["__version__"]
    (output / "VERSION").write_text(f"{version}\n", encoding="utf-8")
    package = output / "loopx_node_runtime"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "__main__.py").write_text(
        'from pathlib import Path\nimport os\n'
        'print(Path(__file__).resolve().with_name("node.exe" if os.name == "nt" else "node"))\n',
        encoding="utf-8",
    )
    (output / "MANIFEST.in").write_text(
        "include VERSION desktop_node_sidecar.py\nrecursive-include loopx_node_runtime *.py\n",
        encoding="utf-8",
    )
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--distribution",
        choices=["loopx", *SPLIT_RUNTIME_DISTRIBUTIONS, CLI_COMPAT_DISTRIBUTION, "loopx-node-runtime"],
        default="loopx-core",
    )
    args = parser.parse_args()
    if args.distribution == "loopx":
        output = prepare_meta_source(args.output)
    elif args.distribution == "loopx-node-runtime":
        output = prepare_node_runtime_source(args.output)
    elif args.distribution == "loopx-core":
        output = prepare_core_source(args.output)
    elif args.distribution == WORKSPACE_DISTRIBUTION:
        output = prepare_workspace_source(args.output)
    elif args.distribution == CLI_COMPAT_DISTRIBUTION:
        output = prepare_cli_compat_source(args.output)
    else:
        output = prepare_capability_source(args.output, args.distribution)
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
