from __future__ import annotations

import json
import re
import shlex
import tomllib
from pathlib import Path

import yaml

from loopx.control_plane.effect_runtime import MINIMUM_NODE_VERSION_TEXT


REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
CONTRIBUTING = REPO_ROOT / "CONTRIBUTING.md"
PYPROJECT = REPO_ROOT / "pyproject.toml"
TESTING_AND_QUALITY = REPO_ROOT / "docs" / "development" / "testing-and-quality.md"
PYTHON_TESTS_WORKFLOW = WORKFLOWS / "python-tests.yml"

# Every surface a user or contributor reads before the runtime check can fire.
NODE_REQUIREMENT_SURFACES = (
    "README.md",
    "README.zh-CN.md",
    "README.ja.md",
    "CONTRIBUTING.md",
    "pyproject.toml",
    "docs/guides/installing-loopx.md",
    "docs/reference/protocols/host-integration-surface-v0.md",
    "docs/development/frontend-delivery.md",
    "apps/desktop/loopx-control-plane/README.md",
    "packages/loopx-core/README.md",
    "loopx/entrypoint.py",
)


def _section(text: str, heading: str) -> str:
    start = text.index(heading)
    following = re.search(r"^#{2,3} ", text[start + len(heading):], re.MULTILINE)
    end = start + len(heading) + following.start() if following else len(text)
    return text[start:end]


def test_node_minimum_is_stated_once_everywhere() -> None:
    for relative in NODE_REQUIREMENT_SURFACES:
        text = (REPO_ROOT / relative).read_text(encoding="utf-8")
        versions = set(re.findall(r"Node\.js (\d+\.\d+\.\d+)", text))
        assert versions == {MINIMUM_NODE_VERSION_TEXT}, (
            f"{relative} states Node.js {sorted(versions)}; "
            f"the runtime minimum is {MINIMUM_NODE_VERSION_TEXT}"
        )

    package = json.loads((REPO_ROOT / "package.json").read_text(encoding="utf-8"))
    assert package["engines"]["node"] == f">={MINIMUM_NODE_VERSION_TEXT}"

    for workflow in sorted(WORKFLOWS.glob("*.yml")):
        pinned = set(
            re.findall(r'node-version: "(\d+\.\d+\.\d+)"', workflow.read_text(encoding="utf-8"))
        )
        assert pinned <= {MINIMUM_NODE_VERSION_TEXT}, (
            f"{workflow.name} pins Node.js {sorted(pinned)}; exact pins qualify the "
            f"minimum {MINIMUM_NODE_VERSION_TEXT}, other lanes use a major version"
        )
        if workflow.name == "python-tests.yml":
            assert pinned == {MINIMUM_NODE_VERSION_TEXT}, (
                f"{workflow.name} must qualify the unified {MINIMUM_NODE_VERSION_TEXT} "
                f"floor, got {sorted(pinned)}"
            )


def test_contributing_ci_table_lists_every_workflow() -> None:
    section = _section(
        CONTRIBUTING.read_text(encoding="utf-8"), "### What CI runs on a pull request"
    )
    listed = set(re.findall(r"^\| `([^`]+\.yml)` \|", section, re.MULTILINE))
    present = {path.name for path in WORKFLOWS.glob("*.yml")}
    assert listed == present, (
        f"CONTRIBUTING.md CI table is missing {sorted(present - listed)} "
        f"and lists removed {sorted(listed - present)}"
    )


def test_contributing_names_every_merge_gate_dependency() -> None:
    section = _section(
        CONTRIBUTING.read_text(encoding="utf-8"), "### What CI runs on a pull request"
    )
    workflow = yaml.safe_load(PYTHON_TESTS_WORKFLOW.read_text(encoding="utf-8"))
    needs = set(workflow["jobs"]["merge-gate"]["needs"]) - {"changes"}
    missing = sorted(job for job in needs if f"`{job}`" not in section)
    assert not missing, f"CONTRIBUTING.md does not name merge-gate jobs {missing}"


def test_python_tests_changes_job_runs_loopx_check() -> None:
    workflow = yaml.safe_load(PYTHON_TESTS_WORKFLOW.read_text(encoding="utf-8"))
    changes_steps = workflow["jobs"]["changes"]["steps"]
    expected = "loopx check --scan-path loopx/ --scan-path tests/ --scan-path examples/ --scan-path docs/"
    matching = [step for step in changes_steps if expected in str(step.get("run", ""))]
    assert matching, f"python-tests.yml changes job must invoke `{expected}`"
    assert all(
        step.get("if") == "steps.pr_freshness.outputs.active == 'true'" for step in matching
    ), "the boundary scan must run only after the PR freshness check"


def _bash_commands(section: str) -> list[str]:
    commands: list[str] = []
    for block in re.findall(r"```bash\n(.*?)```", section, re.DOTALL):
        for raw_line in block.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            commands.append(" ".join(line.split()))
    return commands


def _workflow_step_run(workflow: dict[str, object], job_name: str, step_name: str) -> str:
    jobs = workflow["jobs"]
    assert isinstance(jobs, dict)
    steps = jobs[job_name]["steps"]
    for step in steps:
        if isinstance(step, dict) and step.get("name") == step_name:
            run = step["run"]
            assert isinstance(run, str)
            return run
    raise AssertionError(f"Step {step_name!r} not found in job {job_name!r}")


def _extract_extend_select_rules(tokens: list[str]) -> tuple[list[str], list[str]]:
    rules: list[str] = []
    remaining: list[str] = []
    idx = 0
    while idx < len(tokens):
        token = tokens[idx]
        if token == "--extend-select":
            assert idx + 1 < len(tokens), "--extend-select requires a rule argument"
            rules.extend(part for part in tokens[idx + 1].split(",") if part)
            idx += 2
        elif token.startswith("--extend-select="):
            rules.extend(
                part for part in token.split("=", 1)[1].split(",") if part
            )
            idx += 1
        else:
            remaining.append(token)
            idx += 1
    return rules, remaining


def test_pyproject_static_gate_defaults_match_ci() -> None:
    pyproject = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    workflow = yaml.safe_load(PYTHON_TESTS_WORKFLOW.read_text(encoding="utf-8"))

    norecursedirs = pyproject["tool"]["pytest"]["ini_options"]["norecursedirs"]
    assert "deprecated" in norecursedirs, "pyproject.toml must exclude the deprecated/ directory"
    assert "deprecate" not in norecursedirs, "pyproject.toml must not keep the misspelled 'deprecate' entry"

    mypy_cfg = pyproject["tool"]["mypy"]
    assert mypy_cfg.get("strict") is True
    assert mypy_cfg.get("follow_imports") == "silent", (
        "[tool.mypy] must set follow_imports = 'silent' so bare `python -m mypy` matches CI"
    )
    declared_files = mypy_cfg.get("files", [])
    assert declared_files, "[tool.mypy].files must declare the kernel contract files"
    missing_files = [path for path in declared_files if not (REPO_ROOT / path).is_file()]
    assert not missing_files, f"[tool.mypy].files references missing paths: {missing_files}"

    kernel_mypy_cmd = " ".join(
        _workflow_step_run(workflow, "kernel-contracts", "Type-check kernel contracts").split()
    )
    assert kernel_mypy_cmd == "python -m mypy", (
        "CI 'Type-check kernel contracts' must rely on [tool.mypy] defaults "
        f"(`python -m mypy`), got: {kernel_mypy_cmd!r}"
    )

    ci_ruff_tokens = shlex.split(_workflow_step_run(workflow, "kernel-static-checks", "Lint test suite"))
    ci_extend_select, _ = _extract_extend_select_rules(ci_ruff_tokens)
    ruff_extend_select = pyproject.get("tool", {}).get("ruff", {}).get("lint", {}).get("extend-select", [])
    missing_rules = sorted(set(ci_extend_select) - set(ruff_extend_select))
    assert not missing_rules, (
        "pyproject.toml [tool.ruff.lint].extend-select is missing CI rules "
        f"{missing_rules}; configured={ruff_extend_select}"
    )
    assert "W191" in ruff_extend_select
    assert "UP035" in ruff_extend_select


def test_static_verification_commands_match_ci_in_contributing_and_quality_docs() -> None:
    workflow = yaml.safe_load(PYTHON_TESTS_WORKFLOW.read_text(encoding="utf-8"))

    boundary_run = _workflow_step_run(
        workflow, "kernel-static-checks", "Lint external request dispatch boundaries"
    )
    boundary_cmds = [
        " ".join(line.split())
        for line in boundary_run.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert len(boundary_cmds) >= 2, "Expected external request and transport boundary lint commands in CI"

    ci_ruff_tokens = shlex.split(_workflow_step_run(workflow, "kernel-static-checks", "Lint test suite"))
    _, canonical_ruff_tokens = _extract_extend_select_rules(ci_ruff_tokens)
    canonical_ruff_cmd = " ".join(canonical_ruff_tokens)

    kernel_mypy_cmd = " ".join(
        _workflow_step_run(workflow, "kernel-contracts", "Type-check kernel contracts").split()
    )
    todo_mypy_cmd = " ".join(
        _workflow_step_run(workflow, "kernel-contracts", "Type-check Todo CLI adapters").split()
    )

    expected_local_commands = [
        f"uv run --extra test {cmd}"
        for cmd in [
            *boundary_cmds,
            canonical_ruff_cmd,
            kernel_mypy_cmd,
            todo_mypy_cmd,
        ]
    ]

    doc_surfaces = (
        (
            "CONTRIBUTING.md",
            _section(CONTRIBUTING.read_text(encoding="utf-8"), "### Fast loop and full check"),
        ),
        (
            "docs/development/testing-and-quality.md",
            _section(
                TESTING_AND_QUALITY.read_text(encoding="utf-8"),
                "### Local Validation Environment / 本地验证环境",
            ),
        ),
    )

    for label, section in doc_surfaces:
        documented = set(_bash_commands(section))
        missing = [cmd for cmd in expected_local_commands if cmd not in documented]
        assert not missing, (
            f"{label} is out of sync with .github/workflows/python-tests.yml; "
            f"missing commands:\n" + "\n".join(f"  - {cmd}" for cmd in missing)
        )
