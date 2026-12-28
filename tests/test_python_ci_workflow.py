from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import time
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
import yaml
from coverage import CoverageData

WORKFLOW_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (WORKFLOW_ROOT / ".github/workflows/python-tests.yml").read_text(encoding="utf-8")


@pytest.mark.parametrize("provider", ["loopx-memt-turn"])
def test_core_collection_keeps_optional_provider_tests_explicit(tmp_path: Path, provider: str) -> None:
    (tmp_path / "pyproject.toml").write_text(
        (WORKFLOW_ROOT / "pyproject.toml").read_text(encoding="utf-8"), encoding="utf-8",
    )
    (tmp_path / "test_core.py").write_text("def test_core_contract(): pass\n", encoding="utf-8")
    optional = tmp_path / "packages" / provider / "tests"
    optional.mkdir(parents=True)
    (optional / "test_provider.py").write_text("def test_optional_contract(): pass\n", encoding="utf-8")
    (optional / "conftest.py").write_text(
        "from pathlib import Path\nPath(__file__).with_name('dependency-imported').touch()\n", encoding="utf-8",
    )
    args = [sys.executable, "-m", "pytest", "--collect-only", "-q"]
    options = {"cwd": tmp_path, "env": {**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
               "capture_output": True, "text": True, "timeout": 15, "check": False}
    core = subprocess.run(args, **options)
    assert core.returncode == 0, core.stdout + core.stderr
    assert "test_core_contract" in core.stdout
    assert "test_optional_contract" not in core.stdout, "Core discovery must not import optional provider dependencies"
    assert not (optional / "dependency-imported").exists()
    explicit = subprocess.run([*args, str(optional.relative_to(tmp_path))], **options)
    assert explicit.returncode == 0, explicit.stdout + explicit.stderr
    assert "test_optional_contract" in explicit.stdout, "The dedicated provider workflow must still collect its suite"
    assert (optional / "dependency-imported").exists()
    assert "test_core_contract" not in explicit.stdout


def test_dashboard_acceptance_and_kernel_checks_run_independently() -> None:
    kernel = WORKFLOW.split("  kernel-static-checks:\n", 1)[1].split(
        "  dashboard-browser:\n", 1,
    )[0]
    dashboard = WORKFLOW.split("  dashboard-browser:\n", 1)[1].split(
        "  dashboard-acceptance:\n", 1,
    )[0]
    coverage = WORKFLOW.split("  dashboard-acceptance:\n", 1)[1].split(
        "  checks:\n", 1,
    )[0]
    aggregate = WORKFLOW.split("  checks:\n", 1)[1].split(
        "  node-minimum-compatibility:\n", 1,
    )[0]

    assert "python -m ruff check" in kernel
    assert "python -m mypy" in kernel
    assert "cli-output-budget-regression-smoke.py" in kernel
    assert "personal-workspace-browser-smoke.mjs" not in kernel
    assert "test:dashboard:coverage" not in kernel

    assert "test:dashboard:coverage" in dashboard
    assert "personal-workspace-browser-smoke.mjs" in dashboard
    dashboard_timeout = re.search(r"(?m)^    timeout-minutes: (\d+)$", dashboard)
    assert dashboard_timeout is not None
    assert int(dashboard_timeout.group(1)) >= 25
    assert "python -m ruff check" not in dashboard
    assert "python -m mypy" not in dashboard
    assert "shard: [1, 2, 3]" in dashboard
    assert "LOOPX_PERSONAL_WORKSPACE_SHARD" in dashboard
    assert "needs: [changes, dashboard-browser]" in coverage
    assert "merge-dashboard-coverage.mjs" in coverage
    assert "name: dashboard-coverage\n" in coverage

    assert "if: always() && needs.changes.outputs.core_tests == 'true'" in aggregate
    assert "NEEDS_JSON: ${{ toJSON(needs) }}" in aggregate
    assert "scripts/ci/review_gate.py verify-core" in aggregate
    assert (
        "needs: [changes, kernel-static-checks, kernel-contracts, typescript-coverage, "
        "dashboard-acceptance, chat-bundle-browser]"
    ) in aggregate


def test_cli_output_uses_the_base_of_the_tested_pull_request_merge(tmp_path: Path) -> None:
    step = next(
        step for step in yaml.load(WORKFLOW, Loader=yaml.BaseLoader)["jobs"]["kernel-contracts"]["steps"]
        if step.get("name") == "Qualify agent-facing CLI output"
    )
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Workflow Test",
        "GIT_AUTHOR_EMAIL": "workflow@example.invalid",
        "GIT_COMMITTER_NAME": "Workflow Test",
        "GIT_COMMITTER_EMAIL": "workflow@example.invalid",
    }

    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=tmp_path, env=env, text=True).strip()

    git("init", "--quiet", "--initial-branch=main")
    tree = git("write-tree")
    event_base = git("commit-tree", tree, "-m", "Event base")
    checkout_base = git("commit-tree", tree, "-p", event_base, "-m", "Newer target branch")
    pr_head = git("commit-tree", tree, "-p", event_base, "-m", "Pull request head")
    merge = git("commit-tree", tree, "-p", checkout_base, "-p", pr_head, "-m", "Synthetic merge")
    git("checkout", "--quiet", "--detach", merge)

    smoke = tmp_path / "examples/control_plane/cli-output-budget-regression-smoke.py"
    smoke.parent.mkdir(parents=True)
    smoke.write_text(
        "import os\n"
        'print(os.environ["LOOPX_CLI_OUTPUT_BASE_REF"])\n'
        'print(os.environ["LOOPX_CLI_OUTPUT_MAIN_REF"])\n',
        encoding="utf-8",
    )
    env.update(
        PR_HEAD_SHA=pr_head,
        LOOPX_CLI_OUTPUT_BASE_REF=event_base,
        LOOPX_CLI_OUTPUT_MAIN_REF=event_base,
    )

    def run(event: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", "-e", "-o", "pipefail", "-c", step["run"]],
            cwd=tmp_path, env={**env, "GITHUB_EVENT_NAME": event},
            capture_output=True, text=True, check=False,
        )

    pr = run("pull_request")
    assert pr.returncode == 0, pr.stderr
    assert pr.stdout.splitlines() == [checkout_base, checkout_base]

    for event in ("merge_group", "push"):
        other = run(event)
        assert other.returncode == 0, other.stderr
        assert other.stdout.splitlines() == [event_base, event_base]

    env["PR_HEAD_SHA"] = event_base
    mismatch = run("pull_request")
    assert mismatch.returncode != 0
    assert mismatch.stdout.strip() == "::error::The checkout does not merge the expected pull request head."


def test_minimum_node_lane_exercises_sqlite_without_a_skip_list() -> None:
    minimum = WORKFLOW.split("  node-minimum-compatibility:\n", 1)[1].split(
        "  node-forward-compatibility:\n", 1,
    )[0]

    assert 'node-version: "24.21.0"' in minimum
    assert 'LOOPX_TEST_REQUIRE_SQLITE_QUALIFIED: "1"' in minimum
    assert "tests/control_plane_ts/sqlite_runtime_admission.test.ts" in minimum
    assert "tests/control_plane_ts/deferred_hard_lease_lifecycle.test.ts" in minimum
    assert "for test in tests/control_plane_ts/*.test.ts" not in minimum
    assert "--test-name-pattern" not in minimum
    assert "shard" not in minimum


@pytest.mark.parametrize("result", ["success", "failure", "cancelled", "skipped", ""])
def test_stage2c_gate_requires_all_lanes(result: str) -> None:
    gate = WORKFLOW.split("  stage2c-correctness-e2e:", 1)[1].split("  windows-powershell:", 1)[0]
    assert "if: always()" in gate
    assert "needs: [changes, stage2c-suite]" in gate
    assert "if: always() && needs.changes.outputs.stage2c_tests == 'true'" in gate
    assert "STAGE2C_RESULT: ${{ needs.stage2c-suite.result }}" in gate
    script = gate.split("run: ", 1)[1].strip()
    actual = subprocess.run(
        ["bash", "-e", "-c", script],
        env={**os.environ, "STAGE2C_RESULT": result}, check=False,
    )
    assert (actual.returncode == 0) == (result == "success")
    suite = WORKFLOW.split("  stage2c-suite:", 1)[1].split("  stage2c-correctness-e2e:", 1)[0]
    assert "fail-fast: false" in suite
    for entry in ("{suite: e2e, shard: 1}", "{suite: e2e, shard: 2}", "{suite: mutants, shard: 0}", "{suite: installed, shard: 0}"):
        assert entry in suite
    assert "if: needs.changes.outputs.stage2c_tests == 'true'" in suite.split("    steps:", 1)[0]
    steps = {step.splitlines()[0]: step for step in suite.split("      - name: ")[1:]}
    for name, lane in [
        ("Qualify real CLI, mixed writers, process death, and recovery", "e2e"),
        ("Reject deliberate correctness regressions", "mutants"),
        ("Build independently installed distributions", "installed"),
        ("Qualify wheel outside the repository", "installed"),
        ("Qualify sdist outside the repository", "installed"),
    ]:
        assert f"if: matrix.suite == '{lane}'" in steps[name]
    assert "--case" not in steps["Reject deliberate correctness regressions"]
    artifact = steps["Retain bounded acceptance evidence"]
    assert "if: always()" in artifact
    assert "name: stage2c-correctness-evidence-${{ matrix.suite }}-${{ matrix.shard }}" in artifact
    assert "if-no-files-found: error" in artifact


def test_stage2c_workers_preserve_module_state_and_execute_every_row(tmp_path: Path) -> None:
    step = WORKFLOW.split("name: Qualify real CLI, mixed writers, process death, and recovery", 1)[1]
    command = step.split("run: ", 1)[1].splitlines()[0]
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("PYTEST", "COVERAGE", "COV_CORE"))}
    env["PYTHONPATH"] = str(WORKFLOW_ROOT)
    visited = set()
    for shard in (1, 2):
        root = tmp_path / f"shard-{shard}"
        root.mkdir()
        args = shlex.split(command.replace("${{ matrix.shard }}", str(shard)))
        args[0] = sys.executable
        for name in ("first", "second", "third", "fourth"):
            (root / f"test_{name}.py").write_text(
                "import os\nfrom pathlib import Path\nimport pytest\n"
                "pytestmark = pytest.mark.stage2c_e2e\n"
                "@pytest.fixture(scope='module')\ndef state():\n    return []\n"
                "@pytest.mark.parametrize('row', range(4))\n"
                "def test_order(state, row):\n"
                "    assert state == list(range(row))\n    state.append(row)\n"
                f"    with Path('{name}.visits').open('a') as stream:\n"
                "        stream.write(f'{os.getpid()}:{row}\\n')\n", encoding="utf-8")
        (root / "pytest.ini").write_text("[pytest]\nmarkers = stage2c_e2e\n")
        actual = subprocess.run(args, cwd=root, env=env, capture_output=True,
                                text=True, timeout=60, check=False)
        assert actual.returncode == 0, actual.stdout + actual.stderr
        assert len(ET.parse(root / "stage2c-e2e.xml").findall(".//testcase")) == 8
        workers = set()
        for report in root.glob("*.visits"):
            assert report.stem not in visited
            visited.add(report.stem)
            rows = [line.split(":") for line in report.read_text().splitlines()]
            assert [row for _, row in rows] == ["0", "1", "2", "3"]
            assert len({pid for pid, _ in rows}) == 1
            workers.add(rows[0][0])
        assert len(workers) == 2
    assert visited == {"first", "second", "third", "fourth"}


def test_module_sharding_is_deterministic_and_balances_complete_modules() -> None:
    from scripts.ci.module_shard import assign_modules
    counts = {"large": 100, "medium": 60, "small": 40, "tiny": 1}
    expected = {"large": 1, "medium": 2, "small": 2, "tiny": 1}
    assert assign_modules(counts, 2) == expected
    assert assign_modules(dict(reversed(list(counts.items()))), 2) == expected
    assert assign_modules(counts, 1) == dict.fromkeys(counts, 1)
    with pytest.raises(ValueError):
        assign_modules(counts, 0)


@pytest.mark.parametrize("checks", ["success", "failure", "cancelled", "skipped"])
@pytest.mark.parametrize("shards", ["success", "failure", "cancelled", "skipped"])
def test_required_pytest_check_rejects_incomplete_upstream_jobs(
    checks: str, shards: str,
) -> None:
    # Execute the actual gate, including the runner's fail-fast shell behavior.
    gate = WORKFLOW.split("name: Require every upstream check", 1)[1]
    script = gate.split("run: |", 1)[1].split("      - uses:", 1)[0]
    result = subprocess.run(
        ["bash", "-e", "-c", script],
        env={**os.environ, "CHECKS_RESULT": checks, "SHARDS_RESULT": shards},
        capture_output=True,
        check=False,
    )
    assert (result.returncode == 0) == (checks == shards == "success")
    assert "if: always() && needs.changes.outputs.python_tests == 'true'" in WORKFLOW
    assert "needs: [changes, checks, test-shard]" in WORKFLOW


def test_merge_gate_runs_on_all_prs_and_checks_every_core_aggregate() -> None:
    trigger = WORKFLOW.split("  pull_request:", 1)[1].split("  push:", 1)[0]
    assert "paths:" not in trigger and "paths-ignore:" not in trigger
    gate = WORKFLOW.split("  merge-gate:", 1)[1]
    assert "if: always()" in gate
    assert (
        "needs: [changes, checks, pytest, node-minimum-compatibility, "
        "stage2c-correctness-e2e, windows-powershell, presentation]"
    ) in gate
    assert "NEEDS_JSON: ${{ toJSON(needs) }}" in gate
    assert "run: python scripts/ci/review_gate.py verify" in gate
    gate_policy = yaml.safe_load(WORKFLOW)["jobs"]["merge-gate"]
    assert "continue-on-error" not in gate_policy
    # Only the read-only diagnostic report may fail independently. Checkout,
    # setup and the qualification verdict must still fail the required check.
    assert [step["name"] for step in gate_policy["steps"] if step.get("continue-on-error")] == [
        "Explain qualification with current-attempt job evidence",
    ]
    for name, output in (("checks", "core_tests"), ("test-shard", "python_tests"), ("stage2c-suite", "stage2c_tests"), ("windows-powershell", "python_tests"), ("presentation", "presentation_tests")):
        job = WORKFLOW.split(f"  {name}:\n", 1)[1].split("    steps:", 1)[0]
        if name == "checks":
            assert (
                "needs: [changes, kernel-static-checks, kernel-contracts, typescript-coverage, "
                "dashboard-acceptance, chat-bundle-browser]"
            ) in job
            assert "if: always() && needs.changes.outputs.core_tests == 'true'" in job
        elif name == "test-shard":
            # One addition over the original admission: the shared duration
            # snapshot, so all six shards split from one input. changes and
            # chat-bundle still gate the job exactly as before.
            assert "needs: [changes, chat-bundle, test-durations-snapshot]" in job
            assert f"needs.changes.outputs.{output} == 'true'" in job
        else:
            assert "needs: [changes, chat-bundle]" in job
            assert f"if: needs.changes.outputs.{output} == 'true'" in job


def test_presentation_exemption_retains_real_frontend_checks_and_force_full() -> None:
    job = WORKFLOW.split("  presentation:\n", 1)[1].split("  merge-gate:\n", 1)[0]
    assert "name: chat-bundle-${{ github.sha }}" in job
    producer = WORKFLOW.split("  chat-bundle:\n", 1)[1].split("  chat-bundle-browser:\n", 1)[0]
    browser = WORKFLOW.split("  chat-bundle-browser:\n", 1)[1].split("  kernel-static-checks:\n", 1)[0]
    # The producer publishes a built, verified bundle; the browser lane
    # qualifies that same artifact in parallel and `checks` requires it.
    assert producer.index("chat_bundle.py verify --source") < producer.index("actions/upload-artifact")
    assert "smoke:" not in producer
    assert "needs: [changes, chat-bundle]" in browser
    assert "if: needs.changes.outputs.frontend_tests == 'true'" in browser
    assert "name: chat-bundle-${{ github.sha }}" in browser
    assert "chat_bundle.py build" not in browser
    assert (
        browser.index("actions/download-artifact")
        < browser.index("npm run smoke:personal-workspace-packaged")
        < browser.index("npm run smoke:chat-turn-acceptance-retry")
        < browser.index("npm run smoke:chat-upgrade")
    )
    assert "continue-on-error" not in browser
    for name in ("kernel-static-checks", "kernel-contracts", "typescript-core", "typescript-coverage"):
        header = WORKFLOW.split(f"  {name}:\n", 1)[1].split("    steps:", 1)[0]
        assert "if: needs.changes.outputs.backend_tests == 'true'" in header
    compat_header = WORKFLOW.split("  node-minimum-compatibility:\n", 1)[1].split("    steps:", 1)[0]
    assert "if: needs.changes.outputs.compat_tests == 'true'" in compat_header
    for name in ("dashboard-browser", "dashboard-acceptance"):
        dashboard = WORKFLOW.split(f"  {name}:\n", 1)[1].split("    steps:", 1)[0]
        assert "if: needs.changes.outputs.frontend_tests == 'true'" in dashboard
    assert "scripts/chat_bundle.py verify --source" in job
    assert "status --short --untracked-files=all -- loopx/web/chat" not in job
    assert "continue-on-error" not in job
    assert "labels.*.name, 'ci:full'" in WORKFLOW
    assert "labeled, unlabeled" in WORKFLOW
    assert "workflow_dispatch:" in WORKFLOW
    assert "--force-full" in WORKFLOW
    assert "impact-shadow" not in WORKFLOW
    assert "matrix:\n        shard: [1, 2, 3, 4, 5, 6, 7, 8]" in WORKFLOW


def test_windows_lane_rebuilds_the_frontend_without_a_usable_python3() -> None:
    job = WORKFLOW.split("  windows-powershell:\n", 1)[1].split("  presentation:\n", 1)[0]
    assert "timeout-minutes: 30" in job
    assert "id: legacy-dashboard" in job
    assert "cache-dependency-path: ${{ steps.legacy-dashboard.outputs.dir }}/package-lock.json" in job
    assert "working-directory: ${{ steps.legacy-dashboard.outputs.dir }}" in job
    assert "npm ci --ignore-scripts" in job
    assert "npm run build:chat" in job
    assert "shell: pwsh" in job
    # `python3` must be unusable, so a hardcoded POSIX name fails the lane.
    assert 'Join-Path $shadow "python3.exe"' in job
    assert "$env:PATH = \"$shadow;$env:PATH\"" in job
    assert job.index("npm ci --ignore-scripts") < job.index("npm run build:chat")
    assert job.index("npm run build:chat") < job.index(
        "python scripts/chat_bundle.py verify --source"
    )


def test_windows_lifecycle_suite_references_existing_tests() -> None:
    job = WORKFLOW.split("  windows-powershell:\n", 1)[1].split(
        "  presentation:\n", 1,
    )[0]
    step = job.split("name: Run native Windows lifecycle tests", 1)[1].split(
        "\n\n      - name:", 1,
    )[0]
    test_paths = re.findall(r"^\s+(tests/\S+\.py)\s*$", step, re.MULTILINE)

    assert test_paths
    assert [
        path for path in test_paths if not (WORKFLOW_ROOT / path).is_file()
    ] == []
    fixture_step = next(
        step for step in yaml.safe_load(WORKFLOW)["jobs"]["windows-powershell"]["steps"]
        if step.get("name") == "Qualify native CLI output fixture and diagnostic boundaries"
    )
    args = shlex.split(fixture_step["run"])
    assert args[args.index("--basetemp") + 1] == (
        "${{ runner.temp }}/lxb-${{ github.run_id }}-${{ github.run_attempt }}"
    )
    assert "tests/control_plane/test_cli_output_budget.py" in args
    assert "tests/control_plane/test_cli_output_differential.py" in args
    assert set(args[args.index("-k") + 1].split(" or ")) == {
        "stable_budget_fixture", "long_path_budget",
        "probe_process_failure_preserves_utf8_diagnostics", "pinned_reader_follows",
    }


# The settlement plan renders the Turn reference for the shell that runs it,
# so only a native Windows host can observe that the generated command
# forwards $LOOPX_TURN instead of the POSIX-only ${LOOPX_TURN:?}. The case is
# guarded by ``skipif(os.name != "nt")``, so a lane that does not run the file
# reports green while the Windows-only rendering stays unqualified.
SETTLEMENT_TURN_SUITE = "tests/control_plane/test_quota_settlement.py"
SETTLEMENT_TURN_NODE_ID = (
    SETTLEMENT_TURN_SUITE
    + "::test_codex_app_windows_settlement_command_substitutes_powershell_turn"
)


def test_windows_lane_qualifies_the_host_native_settlement_turn_rendering() -> None:
    suite = WORKFLOW_ROOT / SETTLEMENT_TURN_SUITE
    assert suite.is_file(), f"{SETTLEMENT_TURN_SUITE} is not a suite in this checkout"
    assert 'skipif(os.name != "nt"' in suite.read_text(encoding="utf-8"), (
        "the settlement Turn rendering case must stay native Windows only"
    )

    steps = yaml.safe_load(WORKFLOW)["jobs"]["windows-powershell"]["steps"]
    step = next(
        (
            candidate
            for candidate in steps
            if candidate.get("name") == "Qualify native Windows quota settlement Turn rendering"
        ),
        None,
    )
    assert step is not None, "the native Windows settlement step is missing"
    assert "if" not in step, "the native Windows settlement step must not be skipped"
    assert "continue-on-error" not in step, (
        "the native Windows settlement step must block the lane"
    )
    arguments = shlex.split(step["run"])
    assert SETTLEMENT_TURN_NODE_ID in arguments, (
        "the native Windows lane must run the exact settlement rendering case"
    )


def _run_shard_with_stack(args: list[str], *, root: Path, env: dict[str, str]) -> None:
    log = root / "shard-output.log"
    release = root / "release-stall"
    deadline = time.monotonic() + 60
    with log.open("w", encoding="utf-8") as output, subprocess.Popen(
        [*args, "--junitxml=results.xml"], cwd=root, env=env,
        stdout=output, stderr=subprocess.STDOUT,
    ) as process:
        try:
            while True:
                text = log.read_text(encoding="utf-8", errors="replace")
                if "LOOPX_PYTEST_STACK test_subject.py::" in text:
                    break
                assert process.poll() is None, text
                assert time.monotonic() < deadline, text
                time.sleep(0.01)
            release.touch()
            assert process.wait(timeout=max(0, deadline - time.monotonic())) == 0, log.read_text(
                encoding="utf-8", errors="replace",
            )
        finally:
            if process.poll() is None:
                release.touch()
                process.kill()


def test_six_shards_execute_each_test_once_and_merge_portable_coverage(
    tmp_path: Path,
) -> None:
    # Real pytest-split + xdist + coverage, in six distinct checkout roots.
    # Each shard alone misses a function; their union must cover the whole file.
    # Each shard measures its own checkout, including when a test runs another.
    shard_step = WORKFLOW.split("name: Run test shard", 1)[1]
    template = shard_step.split("run: >-", 1)[1].split("      - name:", 1)[0]
    env = {
        key: value for key, value in os.environ.items()
        if not key.startswith(("COVERAGE", "COV_CORE", "PYTEST"))
        and key not in ("LOOPX_SHARD_JOB_START_EPOCH", "GITHUB_ACTIONS")
    }
    env["PYTHONPATH"] = str(WORKFLOW_ROOT)
    coverage_config = '[tool.coverage.run]\nsource = ["loopx"]\nrelative_files = true\n'
    foreign_checkout = tmp_path / "foreign-checkout"
    foreign_package = foreign_checkout / "loopx"
    foreign_package.mkdir(parents=True)
    (foreign_package / "__init__.py").touch()
    (foreign_checkout / "pyproject.toml").write_text(coverage_config, encoding="utf-8")
    (foreign_package / "ci_subject.py").write_text(
        "def first():\n    return 10\n\ndef second():\n    return 20\n", encoding="utf-8",
    )
    (foreign_package / "foreign_only.py").write_text("value = 3\n", encoding="utf-8")
    seen: list[set[str]] = []
    for shard in range(1, 9):
        root = tmp_path / f"checkout-{shard}"
        package = root / "loopx"
        package.mkdir(parents=True)
        (package / "__init__.py").touch()
        (package / "ci_subject.py").write_text(
            "def first():\n    return 1\n\ndef second():\n    return 2\n",
            encoding="utf-8",
        )
        (root / "test_subject.py").write_text(
            "from loopx.ci_subject import first, second\n"
            "import pytest, subprocess, sys, time\n"
            "from pathlib import Path\n"
            "@pytest.fixture(autouse=True)\n"
            "def wait_for_stack():\n"
            "    while not Path('release-stall').exists(): time.sleep(0.01)\n"
            "def test_first_one():\n"
            "    subprocess.run([sys.executable, '-c',\n"
            "                    'from loopx.ci_subject import second; from loopx.foreign_only import value; '\n"
            "                    'assert (second(), value) == (20, 3)'],\n"
            f"                   cwd={str(foreign_checkout)!r}, check=True)\n"
            "    assert first() == 1\n"
            "def test_first_two():\n    assert first() == 1\n"
            "def test_second_one():\n    assert second() == 2\n"
            "def test_second_two():\n    assert second() == 2\n"
            "def test_first_three():\n    assert first() == 1\n"
            "def test_second_three():\n    assert second() == 2\n"
            "def test_first_four():\n    assert first() == 1\n"
            "def test_second_four():\n    assert second() == 2\n",
            encoding="utf-8",
        )
        (root / "pyproject.toml").write_text(
            coverage_config, encoding="utf-8",
        )
        run = template.replace("${{ matrix.shard }}", str(shard)).replace("$PWD", str(root))
        args = shlex.split(run)
        assert args[args.index("--ci-stall-after") + 1] == "120"
        # Exercise the same diagnostic on a bounded real fixture. Dumping a
        # stack must still permit complete collection, success and coverage.
        args[args.index("--ci-stall-after") + 1] = "0.01"
        args[0] = sys.executable
        _run_shard_with_stack(args, root=root, env=env)
        diag = json.loads((root / "ci-shard-diagnostics.json").read_text(encoding="utf-8"))
        assert diag["execution_complete"] is True and diag["deadline_exceeded"] is False
        cases = ET.parse(root / "results.xml").findall(".//testcase")
        seen.append({name for case in cases if (name := case.attrib.get("name"))})
        if "test_first_one" in seen[-1]:
            data = CoverageData(basename=str(root / ".coverage"))
            data.read()
            assert set(data.measured_files()) == {"loopx/__init__.py", "loopx/ci_subject.py"}
            assert sorted(data.lines("loopx/ci_subject.py") or []) == [1, 2, 4]
        partial = subprocess.run(
            [sys.executable, "-m", "coverage", "report", "--fail-under=100"],
            cwd=root, env=env, capture_output=True, check=False,
        )
        assert partial.returncode == 2
        destination = tmp_path / "coverage-shards" / f"python-coverage-{shard}"
        destination.mkdir(parents=True)
        (root / ".coverage").rename(destination / ".coverage")

    assert all(seen)
    assert sum(map(len, seen)) == len(set.union(*seen)) == 8
    assert set.union(*seen) == {"test_first_one", "test_first_two", "test_second_one", "test_second_two", "test_first_three", "test_second_three", "test_first_four", "test_second_four"}
    foreign_checkout.rename(tmp_path / "unmounted-checkout")
    # Reuse the real aggregate shell commands, with a 100% synthetic oracle.
    step = WORKFLOW.split("name: Combine complete coverage", 1)[1]
    script = step.split("run: |", 1)[1].split("      - uses:", 1)[0]
    script = script.replace("python -m", f"{shlex.quote(sys.executable)} -m")
    script = script.replace("--fail-under=19.6", "--fail-under=100")
    root = tmp_path / "checkout-1"
    (tmp_path / "coverage-shards").rename(root / "coverage-shards")
    for shard in range(1, 9):
        data = root / "coverage-shards" / f"python-coverage-{shard}" / ".coverage"
        held = data.with_name("held")
        data.rename(held)
        missing = subprocess.run(
            ["bash", "-e", "-c", script], cwd=root, env=env,
            capture_output=True, check=False,
        )
        assert missing.returncode != 0
        assert not (root / "coverage.xml").exists()
        held.rename(data)
    result = subprocess.run(
        ["bash", "-e", "-c", script], cwd=root, env=env,
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert ET.parse(root / "coverage.xml").getroot().attrib["line-rate"] == "1"
    (root / "loopx" / "ci_subject.py").rename(root / "missing-checkout-source.py")
    missing_source = subprocess.run(
        [sys.executable, "-m", "coverage", "report"],
        cwd=root, env=env, capture_output=True, text=True, check=False,
    )
    assert missing_source.returncode == 1
    assert "No source for code" in missing_source.stdout + missing_source.stderr
    # The combine consumed the inputs: replay with absent artifacts must fail.
    missing = subprocess.run(
        ["bash", "-e", "-c", script], cwd=root, env=env,
        capture_output=True, check=False,
    )
    assert missing.returncode != 0
    assert re.search(r"shard: \[1, 2, 3, 4, 5, 6, 7, 8\]", WORKFLOW)
    assert "include-hidden-files: true" in WORKFLOW
    assert "--cov-fail-under" not in template


def test_shard_names_failed_cases_before_the_remaining_tests_finish(tmp_path: Path) -> None:
    # Drive the real shard command: one worker fails while the other waits.
    # A runner deadline must not leave only an anonymous F in the progress log.
    step = WORKFLOW.split("name: Run test shard", 1)[1]
    template = step.split("run: >-", 1)[1].split("      - name:", 1)[0]
    args = shlex.split(template.replace("${{ matrix.shard }}", "1"))
    args[0] = sys.executable
    args[args.index("--cov=$PWD/loopx")] = "--cov=ci_subject"
    (tmp_path / "ci_subject.py").write_text("def value(case):\n    return case\n")
    (tmp_path / "test_subject.py").write_text(
        "from pathlib import Path\nimport time\nimport pytest\n"
        "from ci_subject import value\n"
        "@pytest.mark.parametrize('case', range(16))\n"
        "def test_outcome(case):\n"
        "    if case == 0:\n        assert value(case) < 0, 'synthetic failure'\n"
        "    Path('waiting').touch()\n"
        "    while not Path('release').exists():\n        time.sleep(0.01)\n"
        "    assert value(case) >= 1\n",
    )
    env = {
        key: value for key, value in os.environ.items()
        if not key.startswith(("COVERAGE", "COV_CORE", "PYTEST"))
        and key not in ("LOOPX_SHARD_JOB_START_EPOCH", "GITHUB_ACTIONS")
    }
    env["PYTHONPATH"] = str(WORKFLOW_ROOT)
    log = tmp_path / "progress.log"
    with log.open("w") as output:
        process = subprocess.Popen(args, cwd=tmp_path, env=env, stdout=output, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                progress = log.read_text()
                if (tmp_path / "waiting").exists() and re.search(
                    r"FAILED test_subject.py::test_outcome\[\d+\]", progress,
                ):
                    break
                time.sleep(0.05)
            assert process.poll() is None, log.read_text()
            assert (tmp_path / "waiting").exists(), log.read_text()
            assert re.search(r"FAILED test_subject.py::test_outcome\[\d+\]", log.read_text())
        finally:
            (tmp_path / "release").touch()
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
    assert process.returncode == 1, log.read_text()
    cases = ET.parse(tmp_path / "junit.xml").findall(".//testcase")
    assert len(cases) == 2
    assert len([case for case in cases if case.find("failure") is not None]) == 1


def test_python_shards_use_three_workers_and_preserve_deadline_diagnostics() -> None:
    shard_job = yaml.safe_load(WORKFLOW)["jobs"]["test-shard"]
    assert shard_job["timeout-minutes"] == 60
    steps = {step.get("name", f"idx-{idx}"): step for idx, step in enumerate(shard_job["steps"])}
    start_step = shard_job["steps"][0]
    assert start_step["name"] == "Record job start time"
    assert "LOOPX_SHARD_JOB_START_EPOCH=" in start_step["run"]
    assert "GITHUB_ENV" in start_step["run"]
    uv_setup = steps["Install uv for wheel tests"]
    assert uv_setup["uses"].startswith("astral-sh/setup-uv@")
    assert "if" not in uv_setup
    assert shard_job["steps"].index(uv_setup) < shard_job["steps"].index(steps["Run test shard"])
    isolation = steps["Prepare native shell isolation"]["run"]
    assert "if ! command -v bwrap >/dev/null 2>&1; then" in isolation
    run_args = shlex.split(steps["Run test shard"]["run"])
    sep_index = run_args.index("--")
    wrapper_args, pytest_args = run_args[:sep_index], run_args[sep_index + 1 :]
    assert wrapper_args[:3] == ["python", "-m", "scripts.ci.shard_budget"]
    assert wrapper_args[wrapper_args.index("--job-budget-seconds") + 1] == "3600"
    assert wrapper_args[wrapper_args.index("--upload-reserve-seconds") + 1] == "300"
    assert wrapper_args[wrapper_args.index("--min-session-seconds") + 1] == "300"
    assert wrapper_args[wrapper_args.index("--diagnostics-file") + 1] == "ci-shard-diagnostics.json"
    assert "--ci-session-deadline" not in " ".join(pytest_args)
    assert pytest_args[pytest_args.index("-n") + 1] == "3"
    assert pytest_args[pytest_args.index("-p") + 1] == "scripts.ci.pytest_timing"
    assert pytest_args[pytest_args.index("--ci-stall-after") + 1] == "120"
    assert pytest_args[pytest_args.index("--ci-diagnostics-file") + 1] == "ci-shard-diagnostics.json"
    assert pytest_args[pytest_args.index("--splits") + 1] == "8"
    group_idx = pytest_args.index("--group")
    assert pytest_args[group_idx + 1 : group_idx + 4] == ["${{", "matrix.shard", "}}"]
    assert "--junitxml=junit.xml" in pytest_args
    assert {"--cov=$PWD/loopx", "--cov-report="} <= set(pytest_args)
    junit_upload = steps["Upload full-shard outcomes for selection audit"]
    assert junit_upload["if"] == "${{ !cancelled() }}"
    assert junit_upload["with"]["path"] == "junit.xml"
    diag_upload = steps["Upload shard timeout and progress diagnostics"]
    assert diag_upload["if"] == "always()"
    assert diag_upload["with"]["name"] == "python-diagnostics-${{ matrix.shard }}"
    assert diag_upload["with"]["path"] == "ci-shard-diagnostics.json"
    assert diag_upload["with"]["if-no-files-found"] == "warn"


def test_every_shard_must_fetch_the_shared_snapshot() -> None:
    # A shard that silently falls back to equal weights while the other five
    # split by measured cost produces overlapping partitions: duplicated and
    # dropped cases with all six shards exiting 0. The fetch must therefore be
    # a hard requirement, and the producer must always publish an artifact.
    shard_job = yaml.safe_load(WORKFLOW)["jobs"]["test-shard"]
    snapshot_step = next(
        step for step in shard_job["steps"]
        if step.get("with", {}).get("name") == "python-durations-baseline"
    )
    assert snapshot_step.get("continue-on-error") is not True
    snapshot_job = yaml.safe_load(WORKFLOW)["jobs"]["test-durations-snapshot"]
    publish = next(
        step for step in snapshot_job["steps"]
        if step.get("with", {}).get("name") == "python-durations-baseline"
    )
    assert publish["with"]["if-no-files-found"] == "error"
    pin = next(
        step for step in snapshot_job["steps"]
        if step.get("name") == "Pin an empty baseline when no history exists"
    )
    # The heredoc/printf text in YAML keeps a literal backslash-n.
    assert "printf '{}\\n' > .test_durations" in pin["run"]


def test_a_shard_rejects_a_snapshot_the_producer_did_not_publish() -> None:
    """Every shard must prove it split from the same map as the other five.

    Hashing what the shard downloaded proves nothing on its own: two different
    but valid maps would each hash cleanly and both proceed, which is precisely
    the divergent-partition failure. The check therefore compares against the
    digest the producer exported, and it has to fail on a missing, empty,
    malformed or non-object snapshot as well.
    """
    jobs = yaml.safe_load(WORKFLOW)["jobs"]
    producer = jobs["test-durations-snapshot"]
    digest_step = next(
        step for step in producer["steps"]
        if step.get("id") == "digest"
    )
    # The producer has to derive the digest with a real hash and export it, or
    # the shard has nothing trustworthy to compare against.
    assert "hashlib.sha256" in digest_step["run"]
    assert "$GITHUB_OUTPUT" in digest_step["run"]
    assert "snapshot_sha256" in {key for key in producer.get("outputs", {})}
    assert "${{ steps.digest.outputs.sha256 }}" in producer["outputs"]["snapshot_sha256"]
    # The digest must describe the bytes that are then uploaded, not a different
    # intermediate file.
    publish = next(
        step for step in producer["steps"]
        if step.get("with", {}).get("name") == "python-durations-baseline"
    )
    assert publish["with"]["path"] == ".test_durations"
    assert ".test_durations" in digest_step["run"]

    shard_job = jobs["test-shard"]
    verify = next(
        step for step in shard_job["steps"]
        if step.get("name") == "Verify the shared snapshot identity"
    )
    run = verify["run"]
    assert "hashlib.sha256" in run
    assert "GITHUB_STEP_SUMMARY" in run
    assert "continue-on-error" not in verify
    for guard in (
        "shared duration snapshot is missing or empty",
        "shared duration snapshot is not valid JSON",
        "shared duration snapshot must be a JSON object",
    ):
        assert guard in run, f"identity check lost its {guard!r} guard"
    # The comparison is the point of the step: it must read the producer's
    # output and exit non-zero on a mismatch.
    assert "EXPECTED_SNAPSHOT_SHA256" in verify["env"]
    assert "needs.test-durations-snapshot.outputs.snapshot_sha256" in verify["env"]["EXPECTED_SNAPSHOT_SHA256"]
    assert "producer did not publish a snapshot digest" in run
    assert "differs from the published one" in run
    # It has to sit between the download and the run, or the shard would split
    # before the identity was ever checked.
    names = [step.get("name") for step in shard_job["steps"]]
    assert names.index("Take the shared duration snapshot") < names.index(
        "Verify the shared snapshot identity"
    ) < names.index("Run test shard")


def test_the_snapshot_job_does_not_run_without_python_selection() -> None:
    """The producer exists only to feed the shard matrix.

    Starting it on a docs-only or frontend-only change checks out the tree and
    restores a cache to publish an artifact nothing downloads. Sharing the
    shards' admission keeps the two from disagreeing: a snapshot that runs
    while the matrix is skipped is wasted work, and a matrix that runs while
    the producer is skipped would fail at the download step.
    """
    jobs = yaml.safe_load(WORKFLOW)["jobs"]
    producer = jobs["test-durations-snapshot"]
    shard = jobs["test-shard"]
    assert "needs.changes.outputs.python_tests == 'true'" in producer["if"]
    assert "needs.changes.result == 'success'" in producer["if"]
    assert producer["needs"] == ["changes"]
    assert "needs.changes.outputs.python_tests == 'true'" in shard["if"]
    # The shard still waits on the producer, so a skipped producer cannot leave
    # a shard downloading a nonexistent artifact.
    assert "test-durations-snapshot" in shard["needs"]


def test_the_snapshot_outlives_the_shard_rerun_window() -> None:
    """A retried shard reuses the successful producer job, not a fresh one.

    Re-running a failed shard keeps the upstream snapshot job from the original
    attempt, so the shard downloads the artifact that was published hours
    earlier. With a one-day retention a retry the next day failed at the
    download step, and the only recovery left was a whole new run. The artifact
    has to live at least as long as the shard measurement artifacts it feeds.
    """
    jobs = yaml.safe_load(WORKFLOW)["jobs"]
    publish = next(
        step for step in jobs["test-durations-snapshot"]["steps"]
        if step.get("with", {}).get("name") == "python-durations-baseline"
    )
    shard_measurement = next(
        step for step in jobs["test-shard"]["steps"]
        if step.get("with", {}).get("name", "").startswith("python-durations-shard-")
    )
    retention = int(publish["with"]["retention-days"])
    assert retention >= int(shard_measurement["with"]["retention-days"]), (
        "the shared snapshot expires before the measurements it feeds"
    )
    assert retention >= 7, f"snapshot retention too short for a rerun: {retention}d"


def test_a_rerun_can_save_its_own_measurement() -> None:
    """A saved cache key is immutable, so the key has to distinguish attempts.

    `run_id` is stable across re-run attempts. A key built from it alone is
    always already taken on the second attempt, and `actions/cache/save` refuses
    to overwrite — the rerun reports success while its fresh measurement is
    discarded, so the next run still splits on the failed attempt's weights.
    """
    jobs = yaml.safe_load(WORKFLOW)["jobs"]
    save = next(
        step for step in jobs["test-durations-merge"]["steps"]
        if str(step.get("uses", "")).startswith("actions/cache/save")
    )
    key = save["with"]["key"]
    assert "github.run_id" in key
    assert "github.run_attempt" in key, f"cache key cannot distinguish attempts: {key}"
    restore = next(
        step for step in jobs["test-durations-snapshot"]["steps"]
        if str(step.get("uses", "")).startswith("actions/cache/restore")
    )
    # The save key must stay reachable through the restore prefix, or the
    # written measurement is never read back.
    assert "github.run_id" not in restore["with"]["key"]
    assert any(
        prefix in key
        for prefix in restore["with"]["restore-keys"].split()
    ), f"save key {key} is not restorable by {restore['with']['restore-keys']!r}"


def test_backend_and_mixed_prs_require_the_browser_qualified_artifact() -> None:
    producer = WORKFLOW.split("  chat-bundle:\n", 1)[1].split("  chat-bundle-browser:\n", 1)[0]
    assert "needs.changes.outputs.core_tests == 'true'" in producer
    aggregate = WORKFLOW.split("  checks:\n", 1)[1].split("    steps:", 1)[0]
    assert "chat-bundle-browser" in aggregate
    jobs = yaml.safe_load(WORKFLOW)["jobs"]
    for name in ("chat-bundle-browser", "kernel-contracts", "typescript-core", "dashboard-browser", "test-shard", "stage2c-suite", "windows-powershell", "presentation"):
        job = WORKFLOW.split(f"  {name}:\n", 1)[1].split("      - uses: actions/setup-", 1)[0]
        assert "name: chat-bundle-${{ github.sha }}" in job
        # The original admission still holds; test-shard additionally waits for
        # the shared duration snapshot. Checked as a set so the assertion states
        # which dependency was added rather than matching one exact string.
        needs = jobs[name]["needs"]
        assert {"changes", "chat-bundle"} <= set(needs), f"{name} lost original admission: {needs}"
        extra = set(needs) - {"changes", "chat-bundle"}
        expected = {"test-durations-snapshot"} if name == "test-shard" else set()
        assert extra == expected, f"{name} gained unexpected needs: {extra}"


def test_typescript_shards_select_every_test_file_exactly_once() -> None:
    expected = sorted(
        f"tests/control_plane_ts/{path.name}"
        for path in (WORKFLOW_ROOT / "tests/control_plane_ts").glob("*.test.ts")
    )
    for shards in (1, 3, 4):
        selected = []
        for shard in range(1, shards + 1):
            result = subprocess.run(
                [sys.executable, "-m", "scripts.ci.ts_test_shard", "--shards", str(shards), "--shard", str(shard)],
                cwd=WORKFLOW_ROOT, capture_output=True, text=True, check=True,
            )
            assert result.stdout.strip(), (shards, shard)
            selected += result.stdout.split()
        assert sorted(selected) == expected, shards
    invalid = subprocess.run(
        [sys.executable, "-m", "scripts.ci.ts_test_shard", "--shards", "3", "--shard", "4"],
        cwd=WORKFLOW_ROOT, capture_output=True, check=False,
    )
    assert invalid.returncode != 0


def test_typescript_core_shards_feed_one_complete_coverage_report() -> None:
    core = WORKFLOW.split("  typescript-core:\n", 1)[1].split("  typescript-coverage:\n", 1)[0]
    report = WORKFLOW.split("  typescript-coverage:\n", 1)[1].split("  dashboard-browser:\n", 1)[0]
    assert "shard: [1, 2, 3]" in core
    assert "fail-fast: false" in core
    assert 'node-version: "24.21.0"' in core
    assert 'LOOPX_TEST_REQUIRE_SQLITE_QUALIFIED: "1"' in core
    assert "--shards 3 --shard ${{ matrix.shard }}" in core
    assert "--test-name-pattern" not in core
    assert "npm run typecheck:control-plane" in core
    assert "needs: [changes, typescript-core]" in report
    assert "for shard in 1 2 3; do" in report
    assert "c8 report --temp-directory=coverage/v8 --all" in report
    assert "name: typescript-control-plane-coverage" in report
    assert "path: coverage/control-plane/lcov.info" in report
    forward = WORKFLOW.split("  node-forward-compatibility:\n", 1)[1].split("  test-shard:\n", 1)[0]
    assert "(github.event_name == 'schedule' || github.event_name == 'workflow_dispatch')" in forward
    assert "continue-on-error: true" in forward


def test_merge_queue_candidates_run_full_qualification() -> None:
    import yaml

    workflow = yaml.safe_load(WORKFLOW)
    assert "merge_group" in workflow[True]
    classify = WORKFLOW.split("name: Classify the exact pull-request change", 1)[1].split("      - uses:", 1)[0]
    # Only pull_request may classify an exemption; queue candidates take the
    # non-PR branch, which the classifier always plans as full.
    assert 'if [[ "$EVENT_NAME" == pull_request ]]; then' in classify
    assert "--non-pr" in classify.split("else", 1)[1]
    assert "github.event_name != 'merge_group'" in WORKFLOW.split("  sonar:\n", 1)[1].split("    uses:", 1)[0]
    # The required check list is unchanged: merge-gate always reports.
    assert "if: always()" in WORKFLOW.split("  merge-gate:\n", 1)[1]


def test_pytest_timeout_dumps_blocked_test_and_exits(tmp_path: Path) -> None:
    project_config = (WORKFLOW_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    ini = tomllib.loads(project_config)["tool"]["pytest"]["ini_options"]
    assert ini["faulthandler_timeout"] == 180
    assert ini["faulthandler_exit_on_timeout"] is True

    (tmp_path / "pyproject.toml").write_text(project_config, encoding="utf-8")
    (tmp_path / "test_blocked.py").write_text(
        "from threading import Event\n\ndef test_blocked():\n    Event().wait()\n",
        encoding="utf-8",
    )
    env = {name: value for name, value in os.environ.items() if not name.startswith("PYTEST")}
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-o", "faulthandler_timeout=0.25"],
        cwd=tmp_path,
        env={**env, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert completed.returncode == 1, completed.stdout + completed.stderr
    assert "Timeout (" in completed.stderr
    assert "in test_blocked" in completed.stderr


def test_windows_long_path_control_distinguishes_path_limit_from_permission_errors(
    tmp_path: Path,
) -> None:
    import ast
    import io
    import re
    from contextlib import redirect_stdout

    jobs = yaml.safe_load(WORKFLOW)["jobs"]
    step = next(
        entry
        for entry in jobs["windows-powershell"]["steps"]
        if entry.get("name") == "Qualify source-scoped research long paths on native Windows"
    )
    match = re.search(r"\$probe = '\n(.*?)\n'", step["run"], re.S)
    assert match is not None, "missing $probe Python block in Windows long-path step"
    probe_src = match.group(1)
    assert "'" not in probe_src, "PowerShell single-quoted probe must not contain single quotes"
    ast.parse(probe_src, feature_version=(3, 11))

    def run_probe(root: Path, *, file_exc: OSError | None = None, cwd_exc: OSError | None = None) -> tuple[str, Exception | None]:
        orig_write_bytes = Path.write_bytes
        orig_run = subprocess.run

        def fake_write_bytes(self: Path, data: bytes) -> int:
            if file_exc is not None and data == b"plain-probe":
                raise file_exc
            return orig_write_bytes(self, data)

        def fake_run(*args, **kwargs):
            cwd = str(kwargs.get("cwd", ""))
            if cwd_exc is not None and ("p" * 64) in cwd:
                raise cwd_exc
            return orig_run(*args, **kwargs)

        buf = io.StringIO()
        caught: Exception | None = None
        old_argv = sys.argv
        old_write_bytes = Path.write_bytes
        old_run = subprocess.run
        try:
            sys.argv = ["probe", str(root)]
            Path.write_bytes = fake_write_bytes  # type: ignore[method-assign]
            subprocess.run = fake_run  # type: ignore[assignment]
            with redirect_stdout(buf):
                exec(compile(probe_src, "<windows-long-path-probe>", "exec"), {"__name__": "__main__"})
        except Exception as exc:
            caught = exc
        finally:
            sys.argv = old_argv
            Path.write_bytes = old_write_bytes  # type: ignore[method-assign]
            subprocess.run = old_run  # type: ignore[assignment]
        return buf.getvalue(), caught

    def win_oserror(cls: type[OSError], code: int, message: str) -> OSError:
        err = cls(message)
        err.winerror = code  # type: ignore[attr-defined]
        return err

    # 1. Permitted host (POSIX or LongPathsEnabled=1): baseline passes and both report UNCOVERED.
    out, err = run_probe(tmp_path / "permitted")
    assert err is None
    assert "short_baseline=OK" in out
    assert "plain_long_path_write=PERMITTED" in out and "UNCOVERED" in out
    assert "extended_path_write=OK" in out
    assert "plain_long_cwd=PERMITTED" in out and "UNCOVERED" in out

    # 2. Confirmed Win32 path-limit errors (206 file, 267 cwd): both report DISCRIMINATING.
    out, err = run_probe(
        tmp_path / "restricted",
        file_exc=win_oserror(OSError, 206, "filename too long"),
        cwd_exc=win_oserror(NotADirectoryError, 267, "invalid directory name"),
    )
    assert err is None
    assert "short_baseline=OK" in out
    assert "plain_long_path_write=RESTRICTED" in out and "winerror=206" in out and "DISCRIMINATING" in out
    assert "extended_path_write=OK" in out
    assert "plain_long_cwd=RESTRICTED" in out and "winerror=267" in out and "DISCRIMINATING" in out

    # 3. Unrelated PermissionError (winerror=5) on plain file write -> INDETERMINATE and fails closed.
    out, err = run_probe(
        tmp_path / "perm-file",
        file_exc=win_oserror(PermissionError, 5, "access denied"),
    )
    assert isinstance(err, PermissionError)
    assert "short_baseline=OK" in out
    assert "plain_long_path_write=INDETERMINATE" in out and "winerror=5" in out
    assert "DISCRIMINATING" not in out

    # 4. Unrelated PermissionError (winerror=5) on subprocess cwd -> INDETERMINATE and fails closed.
    out, err = run_probe(
        tmp_path / "perm-cwd",
        cwd_exc=win_oserror(PermissionError, 5, "access denied"),
    )
    assert isinstance(err, PermissionError)
    assert "short_baseline=OK" in out
    assert "plain_long_cwd=INDETERMINATE" in out and "winerror=5" in out
    assert "DISCRIMINATING" not in out


def test_lint_test_suite_covers_all_loopx_packages_and_tab_indentation() -> None:
    workflow = yaml.load(WORKFLOW, Loader=yaml.BaseLoader)
    lint_step = next(
        step
        for step in workflow["jobs"]["kernel-static-checks"]["steps"]
        if step.get("name") == "Lint test suite"
    )
    tokens = shlex.split(lint_step["run"])
    assert tokens[:4] == ["python", "-m", "ruff", "check"]
    assert "--extend-select" in tokens
    select_index = tokens.index("--extend-select")
    selected_rules = tokens[select_index + 1].split(",")
    assert "W191" in selected_rules
    assert "UP035" in selected_rules
    positional = [
        token
        for idx, token in enumerate(tokens[4:], start=4)
        if not token.startswith("-") and tokens[idx - 1] != "--extend-select"
    ]
    assert "tests" in positional
    assert "loopx" in positional
    assert "scripts" in positional
    assert "packages" in positional
