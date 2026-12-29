"""Run the release branch gates against a product predating verify-branch."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/release-artifacts.yml"
pytestmark = pytest.mark.skipif(os.name == "nt", reason="Release jobs run in Bash on Ubuntu")


@pytest.mark.parametrize("job", ["prepare", "upload-release"])
def test_reviewed_tooling_checks_older_product_before_build_or_recovery(tmp_path, job):
    steps = yaml.safe_load(WORKFLOW.read_text())["jobs"][job]["steps"]
    product = tmp_path / "old product"
    product.mkdir()

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=product, text=True).strip()

    def commit(content):
        (product / "source").write_text(content)
        git("add", "source")
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-qm", content)
        return git("rev-parse", "HEAD")

    git("init", "-q", "-b", "main")
    (product / "loopx").mkdir()
    (product / "loopx/__init__.py").write_text('__version__ = "1.2.3"\n')
    (product / "pyproject.toml").write_text('[project]\nname = "loopx"\nversion = "1.2.3"\n')
    (product / "scripts").mkdir()
    (product / "scripts/release_artifacts.py").write_text("raise SystemExit(2)\n")
    git("add", "loopx", "scripts", "pyproject.toml")
    base = commit("old product")
    conflict = commit("divergent fix")
    git("switch", "-qc", "release", base)
    head = commit("required fix")

    # Only GitHub transport is simulated. Keep the real product Git checkout and tool CLI.
    gh = tmp_path / "gh"
    gh.write_text("""#!/usr/bin/env python3
import json, os, sys
path = sys.argv[2]
with open(os.environ["CALLS"], "a") as log:
    print(path, file=log)
if os.environ["FAULT"] == "permission":
    sys.exit(1)
head = os.environ["PRODUCT"]
branch = "heads/codex/release-v1.2.3"
wrong = "0" * 40
responses = {
    "git/ref/heads/main": os.environ["MAIN"],
    "git/matching-refs/" + branch: json.dumps([{"ref": "refs/" + branch,
        "object": {"sha": wrong if os.environ["FAULT"] == "branch" else head}}]),
    "commits/refs/tags/v1.2.3": wrong if os.environ["FAULT"] == "tag" else head,
    "actions/runs/123": json.dumps({"repository": {"full_name": "owner/repo"},
        "event": "release", "path": ".github/workflows/release-artifacts.yml",
        "head_sha": head, "head_branch": "v1.2.3"}),
    "actions/runs/123/jobs?per_page=100": json.dumps({"jobs": [{"name": "build", "conclusion": "success"}]}),
}
assert sys.argv[1] == "api" and path.startswith("repos/owner/repo/")
print(responses[path.removeprefix("repos/owner/repo/")])
""")
    gh.chmod(0o700)
    calls = tmp_path / "calls"
    env = dict(
        PATH=os.pathsep.join([str(tmp_path), str(Path(sys.executable).parent), os.environ["PATH"]]),
        HOME=str(tmp_path), GITHUB_WORKSPACE=str(product), GITHUB_REPOSITORY="owner/repo",
        RUNNER_TEMP=str(tmp_path), PRODUCT=head, CALLS=str(calls), VALIDATED_RUN_ID="123", BROWSER_FIXTURE_COMMIT="",
    )
    gate = next(s for s in steps if "verify-branch" in s.get("run", ""))
    checkout = next(s for s in steps if s.get("with", {}).get("path") == "publication-tooling")
    assert checkout["with"]["ref"] == "${{ github.sha }}"
    assert steps.index(checkout) < steps.index(gate)
    assert '--project-root "$GITHUB_WORKSPACE"' in gate["run"]
    if job == "prepare":
        assert checkout["if"] == gate["if"] == "github.event_name == 'release' || github.event_name == 'workflow_dispatch'"
    else:
        assert "if" not in gate
        assert gate["env"]["RELEASE_TAG"] == steps[0]["with"]["ref"]
    assert steps[0]["with"]["fetch-depth"] == 0
    tooling = product / checkout["with"]["path"]
    files = ("scripts/release_artifacts.py", "loopx/control_plane/testing/release_metadata.py")
    if job == "prepare":
        assert checkout["with"]["sparse-checkout-cone-mode"] is False
        assert checkout["with"]["sparse-checkout"].splitlines() == [f"/{name}" for name in files]
    for name in files:
        (tooling / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, tooling / name)

    def run(step, fault="", main=head, tag="v1.2.3"):
        return subprocess.run(
            ["bash", "-e", "-c", step["run"]], cwd=product, env=dict(env, FAULT=fault, MAIN=main, RELEASE_TAG=tag),
            capture_output=True, text=True, timeout=30,
        )

    for fault in ("permission", "branch", "tag"):
        assert run(gate, fault).returncode == 2
    for divergent in (base, conflict):
        rejected = run(gate, main=divergent)
        assert rejected.returncode == 2 and "missing or conflicting" in rejected.stderr
    if job == "upload-release":
        assert run(gate, tag="v1.2.4").returncode == 2
    calls.write_text("")
    result = run(gate)
    assert result.returncode == 0, result.stderr
    assert "commits/refs/tags/v1.2.3" in calls.read_text()
    assert git("rev-parse", "HEAD") == head
    if job == "prepare":
        build = next(s for s in steps if "release-build" in s.get("run", ""))
        assert steps.index(gate) < steps.index(build)
        assert not git("status", "--porcelain")
    else:
        verify = next(s for s in steps if "verify-publication-run" in s.get("run", ""))
        download = next(s for s in steps if "download-artifact" in s.get("uses", ""))
        assert steps.index(gate) < steps.index(verify) < steps.index(download)
        recovered = run(verify)
        assert recovered.returncode == 0, recovered.stderr
        assert f"verified successful build 123 for v1.2.3@{head}" in recovered.stdout
