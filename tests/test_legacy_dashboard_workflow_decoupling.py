"""Verify GitHub Actions workflows resolve the legacy dashboard across deprecation migration."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_NAMES = (
    "desktop-release-artifacts.yml",
    "frontstage-pages.yml",
    "full-public-smokes.yml",
    "package-smoke.yml",
    "python-tests.yml",
    "release-artifacts.yml",
)


def _step_references_legacy_output(step: dict) -> bool:
    return "steps.legacy-dashboard.outputs.dir" in yaml.safe_dump(step)


def test_workflows_parse_and_order_legacy_dashboard_resolver_before_consumers():
    for name in WORKFLOW_NAMES:
        raw = (REPO_ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
        parsed = yaml.safe_load(raw)
        assert isinstance(parsed, dict), name
        jobs = parsed.get("jobs") or {}
        assert jobs, name

        for job_name, job in jobs.items():
            steps = job.get("steps") or []
            resolver_indices = [
                idx for idx, step in enumerate(steps) if step.get("id") == "legacy-dashboard"
            ]
            consumer_indices = [
                idx for idx, step in enumerate(steps) if _step_references_legacy_output(step)
            ]
            if consumer_indices:
                assert len(resolver_indices) == 1, f"{name}:{job_name} needs one legacy-dashboard resolver"
                assert resolver_indices[0] < consumer_indices[0], (
                    f"{name}:{job_name} resolver must precede consumers"
                )
            for step in steps:
                assert step.get("working-directory") != "apps/presentation/dashboard", (
                    f"{name}:{job_name}:{step.get('name')} still hardcodes working-directory"
                )


def test_legacy_dashboard_resolver_shell_block_handles_both_layouts(tmp_path: Path):
    workflow = yaml.safe_load(
        (REPO_ROOT / ".github" / "workflows" / "python-tests.yml").read_text(encoding="utf-8")
    )
    resolver_step = next(
        step
        for step in workflow["jobs"]["chat-bundle"]["steps"]
        if step.get("id") == "legacy-dashboard"
    )
    script = resolver_step["run"]

    legacy_repo = tmp_path / "legacy"
    (legacy_repo / "apps/presentation/dashboard").mkdir(parents=True)
    (legacy_repo / "apps/presentation/dashboard/package.json").write_text("{}\n", encoding="utf-8")
    out_legacy = tmp_path / "out_legacy.txt"
    subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script],
        cwd=legacy_repo,
        env={**os.environ, "GITHUB_OUTPUT": str(out_legacy)},
        check=True,
    )
    assert out_legacy.read_text(encoding="utf-8").strip() == "dir=apps/presentation/dashboard"

    deprecated_repo = tmp_path / "deprecated"
    (deprecated_repo / "deprecated/dashboard").mkdir(parents=True)
    (deprecated_repo / "deprecated/dashboard/package.json").write_text("{}\n", encoding="utf-8")
    out_deprecated = tmp_path / "out_deprecated.txt"
    subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script],
        cwd=deprecated_repo,
        env={**os.environ, "GITHUB_OUTPUT": str(out_deprecated)},
        check=True,
    )
    assert out_deprecated.read_text(encoding="utf-8").strip() == "dir=deprecated/dashboard"


def test_windows_python_exe_rebuild_step_uses_resolved_dashboard_and_npm_entry():
    workflow = yaml.safe_load(
        (REPO_ROOT / ".github" / "workflows" / "python-tests.yml").read_text(encoding="utf-8")
    )
    steps = workflow["jobs"]["windows-powershell"]["steps"]
    rebuild = next(
        step
        for step in steps
        if step.get("name") == "Rebuild the Chat bundle where only python.exe is usable"
    )
    assert rebuild.get("working-directory") == "${{ steps.legacy-dashboard.outputs.dir }}"
    assert "python3.exe" in rebuild.get("run", "")
    assert "npm run build:chat" in rebuild.get("run", "")
    verify = next(
        step
        for step in steps
        if step.get("name") == "Verify the Windows-built Chat bundle"
    )
    assert "python scripts/chat_bundle.py verify --source" in verify.get("run", "")


def test_site_analytics_smoke_resolves_playwright_from_existing_dashboard():
    """The #10852 dashboard move must not orphan the analytics smoke's playwright require."""
    script = REPO_ROOT / "apps/presentation/site/scripts/analytics-smoke.mjs"
    source = script.read_text(encoding="utf-8")
    assert '"../dashboard/package.json"' not in source, (
        "analytics smoke must not anchor playwright at the retired dashboard path"
    )
    specifier_match = re.search(
        r'import\s*\{\s*legacyDashboardPath\s*\}\s*from\s*"([^"]+)"', source
    )
    assert specifier_match, (
        "analytics smoke must resolve playwright through the canonical dashboard locator"
    )
    specifier = specifier_match.group(1)

    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is required to execute the analytics smoke's resolution")
    probe = (
        "import { existsSync } from 'node:fs';\n"
        "import { createRequire } from 'node:module';\n"
        "import { pathToFileURL } from 'node:url';\n"
        f"const scriptUrl = pathToFileURL({json.dumps(str(script))});\n"
        "const { legacyDashboardPath } = await import(\n"
        f"  new URL({json.dumps(specifier)}, scriptUrl).href\n"
        ");\n"
        f"const anchor = legacyDashboardPath({json.dumps(str(REPO_ROOT))}, 'package.json');\n"
        "if (!existsSync(anchor)) throw new Error(`missing playwright anchor: ${anchor}`);\n"
        "const manifest = createRequire(anchor)('./package.json');\n"
        "const declared = manifest.devDependencies?.playwright ?? manifest.dependencies?.playwright;\n"
        "if (!declared) throw new Error(`anchored dashboard does not declare playwright: ${anchor}`);\n"
        "console.log(anchor);\n"
    )
    completed = subprocess.run(
        [node, "--input-type=module", "--eval", probe],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=60, check=False,
    )
    assert completed.returncode == 0, completed.stderr
    anchor = Path(completed.stdout.strip())
    assert anchor.is_file(), anchor
    assert anchor != REPO_ROOT / "apps/presentation/dashboard/package.json"


def test_dashboard_coverage_workflow_passes_resolved_dir_to_portable_npm_entry():
    workflow = yaml.safe_load(
        (REPO_ROOT / ".github" / "workflows" / "python-tests.yml").read_text(encoding="utf-8")
    )
    steps = workflow["jobs"]["dashboard-browser"]["steps"]
    coverage_step = next(
        step
        for step in steps
        if step.get("name") == "Check Dashboard startup ownership and measure unit coverage once"
    )
    assert coverage_step.get("env", {}).get("LOOPX_DASHBOARD_DIR") == (
        "${{ steps.legacy-dashboard.outputs.dir }}"
    )
    assert "npm run test:dashboard:coverage" in coverage_step.get("run", "")

    package_json = json.loads((REPO_ROOT / "package.json").read_text(encoding="utf-8"))
    coverage_script = package_json["scripts"]["test:dashboard:coverage"]
    assert coverage_script == "node scripts/ci/run-dashboard-coverage.mjs"
    assert "apps/presentation/dashboard" not in coverage_script
