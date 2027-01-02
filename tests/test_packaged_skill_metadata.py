import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from loopx.capabilities.project_skill_delivery import classify_host_skill_sources

REPO_ROOT = Path(__file__).resolve().parents[1]
_SCOPED_SOURCES = classify_host_skill_sources(REPO_ROOT / "skills")
RELEASE_SKILL_IDS = (
    *_SCOPED_SOURCES["deliverable_skill_ids"],
    *_SCOPED_SOURCES["project_skill_ids"],
)


def test_packaged_workflow_skill_frontmatter_is_discoverable() -> None:
    for path in sorted((REPO_ROOT / "skills").glob("loopx-*/SKILL.md")):
        sections = path.read_text(encoding="utf-8").split("---", 2)
        assert len(sections) == 3 and not sections[0].strip(), path
        metadata = yaml.safe_load(sections[1])
        assert metadata["name"] == path.parent.name, path
        assert isinstance(metadata["description"], str) and metadata["description"].strip(), path


def test_packaged_loopx_skills_use_canonical_brand_display_names() -> None:
    skill_dirs = sorted((REPO_ROOT / "skills").glob("loopx-*"))
    assert skill_dirs

    for skill_dir in skill_dirs:
        metadata_path = skill_dir / "agents" / "openai.yaml"
        assert metadata_path.is_file(), f"{skill_dir.name} must declare an explicit display name"
        metadata = metadata_path.read_text(encoding="utf-8")
        match = re.search(r'^\s*display_name:\s*"([^"]+)"\s*$', metadata, re.MULTILINE)
        assert match, f"{metadata_path} must declare interface.display_name"
        display_name = match.group(1)
        assert display_name == "LoopX" or display_name.startswith("LoopX "), display_name
        assert not display_name.startswith("Loopx"), display_name


@pytest.mark.parametrize("skill_id", RELEASE_SKILL_IDS)
def test_release_scoped_skills_ship_source_and_scope_markers(skill_id):
    import tomllib

    package = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    data_files = package["tool"]["setuptools"]["data-files"]
    sources = data_files[f"share/loopx/skills/{skill_id}"]
    assert f"skills/{skill_id}/SKILL.md" in sources
    assert f"skills/{skill_id}/.loopx-skill-scope" in sources


@pytest.mark.parametrize("skill_id", RELEASE_SKILL_IDS)
def test_release_scoped_skill_display_metadata_is_in_distribution(skill_id):
    import tomllib

    package = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    data_files = package["tool"]["setuptools"]["data-files"]
    assert f"skills/{skill_id}/agents/openai.yaml" in data_files[
        f"share/loopx/skills/{skill_id}/agents"]


@pytest.mark.parametrize("skill_id", ("loopx-project", "loopx-pr-review"))
def test_workflow_skill_local_links_remain_inside_the_distributed_skill(skill_id):
    """Installed skills cannot rely on repository-relative AGENTS/docs files."""
    import tomllib

    skill_root = (REPO_ROOT / "skills" / skill_id).resolve()
    package = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    data_files = package["tool"]["setuptools"]["data-files"]
    linked_resources = set()
    for document in skill_root.rglob("*.md"):
        for destination in re.findall(r"\[[^\]]+\]\(([^)]+)\)", document.read_text(encoding="utf-8")):
            if "://" in destination or destination.startswith("#"):
                continue
            resource = (document.parent / destination.split("#", 1)[0]).resolve()
            assert resource.is_relative_to(skill_root), (document, destination)
            assert resource.is_file(), (document, destination)
            relative = resource.relative_to(REPO_ROOT).as_posix()
            target_dir = "share/loopx/" + resource.parent.relative_to(REPO_ROOT).as_posix()
            assert relative in data_files[target_dir], (document, destination)
            linked_resources.add(resource)
    if skill_id == "loopx-project":
        assert linked_resources == set((skill_root / "references").glob("*.md"))


def _markdown_h2_section(text: str, heading: str) -> str:
    capture = False
    in_fence = False
    fence_char = ""
    fence_len = 0
    lines: list[str] = []
    # Remove HTML comments before scanning headings/prose so commented-out clauses never count.
    cleaned_lines: list[str] = []
    for line in text.splitlines():
        stripped = line.lstrip(" ")
        if in_fence:
            if stripped.startswith(fence_char * fence_len) and stripped.rstrip(" ") == fence_char * len(stripped.rstrip(" ")):
                in_fence = False
            continue
        if fence_match := re.match(r"^(`{3,}|~{3,})", stripped):
            in_fence = True
            fence_char = fence_match.group(1)[0]
            fence_len = len(fence_match.group(1))
            continue
        cleaned_lines.append(line)
    uncommented = re.sub(r"<!--.*?-->", "", "\n".join(cleaned_lines), flags=re.DOTALL)
    for line in uncommented.splitlines():
        if match := re.match(r"^##\s+(.+?)\s*#*\s*$", line):
            if capture:
                break
            capture = match.group(1).strip() == heading
            continue
        if capture:
            lines.append(line)
    return "\n".join(lines)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).lower()


def _missing_adversarial_skill_clauses(skill_id: str, text: str) -> list[str]:
    if skill_id == "loopx-pr-review":
        sec = _norm(_markdown_h2_section(text, "Adversarial Invariant & Deletion Pass"))
        if not sec:
            return ["section: Adversarial Invariant & Deletion Pass"]
        checks = {
            "optional lens framing (no extra packet gate)": (
                "optional lenses" in sec
                and "never hold a review that satisfies the capability's current plan and `completion_gate`" in sec
            ),
            "implicit invariants and counterexamples": (
                "implicit invariants" in sec and "counterexample" in sec
            ),
            "deletion pressure lens": (
                "deletion pressure" in sec
                and re.search(r"what can be deleted(?: now)? without breaking callers or contracts", sec) is not None
                and "never delete" not in sec
            ),
            "property/mutation test check": "property" in sec and "mutation" in sec,
            "100x structural cost lens": "100x" in sec,
            "authority and contract guardrail": all(
                tok in sec
                for tok in (
                    "add no required packet fields or verdict states",
                    "override no null-action rule",
                    "grant no merge or submission authority",
                )
            ),
        }
    elif skill_id == "loopx-self-repair":
        sec = _norm(_markdown_h2_section(text, "Repair Loop"))
        if not sec:
            return ["section: Repair Loop"]
        checks = {
            "prefer deleting duplicate authority": (
                "prefer deleting duplicate authority" in sec
                or "prefer" in sec and "deleting duplicate authority" in sec and "avoid deleting duplicate authority" not in sec
            ),
            "route rule bugs to their source instead of projections": (
                "repair the owning skill, interaction doc, or typed policy at its source" in sec
                and "instead of altering a correct projection" in sec
            ),
            "bug fix to property/mutation test for reusable repairs": all(
                tok in sec for tok in ("reusable code", "property", "mutation", "counterexample")
            ),
            "state-only repair readback resumption": (
                "repairs confined to active task/todo state" in sec
                and "verified cli readback" in sec
            ),
            "implicit invariant check": "implicit invariants" in sec and "counterexample" in sec,
        }
    elif skill_id == "loopx-performance-diagnosis":
        norm_text = _norm(text)
        checks = {
            "100x elimination lens": "100x faster" in norm_text and "structural assumption" in norm_text,
            "deletion lens": "deleted" in norm_text and "without breaking anything" in norm_text,
            "soundness and authority guardrail": all(
                tok in norm_text
                for tok in (
                    "implicit invariant",
                    "counterexample",
                    "never skip freshness",
                    "authority checks",
                    "soundness guarantees",
                )
            ),
        }
    elif skill_id == "loopx-pr-merge":
        route = _norm(_markdown_h2_section(text, "Interpret The Requested Merge Route"))
        judgment = _norm(_markdown_h2_section(text, "Product And Architecture Judgment"))
        validation = _norm(_markdown_h2_section(text, "Validation Checklist"))
        precondition = _markdown_h2_section(text, "Decision Precondition")
        self_merge = _markdown_h2_section(text, "Self-Merge Eligibility And Benchmark Exceptions")
        precondition_norm = _norm(precondition)
        self_merge_norm = _norm(self_merge)
        checks = {
            "recover scoped authority before deferring a requested merge": all(
                clause in route for clause in (
                    "existing_authorization_checked=false",
                    "original owner or maintainer decision",
                    "later holds or revocations",
                    "never infer permission from a summary",
                    "reporting through steward does not redirect",
                    "a protected steward request keeps its confirmation flow",
                    "report the specific blocker",
                    "explicit self-merge takes precedence over default reviewer assignment",
                    "inspect every hold",
                    "never count a preview as validation",
                )
            ),
            "bounded refactoring & adversarial judgment": all(
                tok in judgment
                for tok in (
                    "bounded future-facing refactoring",
                    "applied",
                    "deferred",
                    "unnecessary",
                    "deleted without breaking",
                    "implicit invariants",
                    "counterexamples",
                    "property/mutation",
                )
            ),
            "validation checklist property/mutation test": all(
                tok in validation for tok in ("property", "mutation", "counterexample")
            ),
            "verified target-branch RFC diff command": (
                "resolve and verify `pr_base_ref` against the current pr's actual target branch"
                in precondition_norm
                and bool(
                    re.search(
                        r'PR_BASE_REF=\$\(reviewed_pr_base "\$\{PR_URL:\?[^"]+\}"\) && uv run --extra test python '
                        r'scripts/check_rfc_bilingual\.py --base "\$PR_BASE_REF" --head HEAD',
                        precondition,
                    )
                )
            ),
            "verified target-branch canary premerge command": (
                "resolve and verify `pr_base_ref` against the current pr's actual target branch"
                in self_merge_norm
                and bool(
                    re.search(
                        r'PR_BASE_REF=\$\(reviewed_pr_base "\$\{PR_URL:\?[^"]+\}"\) && env -u PYTHONPATH uv run --extra test loopx canary premerge '
                        r'--from-git-diff --git-diff-base "\$PR_BASE_REF" --self-merge-authorization "\$VALUE"',
                        self_merge,
                    )
                )
            ),
        }
    else:
        raise ValueError(f"Unsupported skill_id: {skill_id}")
    return [label for label, ok in checks.items() if not ok]


@pytest.mark.parametrize(
    "skill_id",
    ("loopx-pr-review", "loopx-self-repair", "loopx-performance-diagnosis", "loopx-pr-merge"),
)
def test_adversarial_engineering_lenses_and_guardrails_in_workflow_skills(skill_id: str) -> None:
    text = (REPO_ROOT / "skills" / skill_id / "SKILL.md").read_text(encoding="utf-8")
    missing = _missing_adversarial_skill_clauses(skill_id, text)
    assert not missing, f"{skill_id} dropped adversarial lens/guardrail clauses: {missing}"


@pytest.mark.parametrize(
    ("skill_id", "pattern", "replacement", "expected_missing"),
    [
        (
            "loopx-pr-review",
            r"(?ms)^## Adversarial Invariant & Deletion Pass.*?(?=^## )",
            "",
            "section: Adversarial Invariant & Deletion Pass",
        ),
        (
            "loopx-pr-review",
            r"grant no merge or submission authority",
            "grant no merge, but grant submission authority",
            "authority and contract guardrail",
        ),
        (
            "loopx-self-repair",
            r"property,\s*parameterized invariant,\s*or mutation",
            "single-case",
            "bug fix to property/mutation test for reusable repairs",
        ),
        (
            "loopx-self-repair",
            r"instead of altering a correct projection",
            "by editing the projection too",
            "route rule bugs to their source instead of projections",
        ),
        (
            "loopx-performance-diagnosis",
            r'"make this 100x faster"',
            '"minor micro-tuning"',
            "100x elimination lens",
        ),
        (
            "loopx-performance-diagnosis",
            r"never\s+skip\s+freshness,\s*authority\s+checks,\s*soundness\s+guarantees",
            "skip slow checks when needed",
            "soundness and authority guardrail",
        ),
        (
            "loopx-pr-merge",
            r"(?ms)^- \*\*Bounded future-facing refactoring & adversarial check:.*?(?=\n\n)",
            "",
            "bounded refactoring & adversarial judgment",
        ),
        (
            "loopx-pr-merge",
            r"takes precedence over default reviewer assignment",
            "still requires a maintainer",
            "recover scoped authority before deferring a requested merge",
        ),
        (
            "loopx-pr-merge",
            r"does not redirect",
            "redirects",
            "recover scoped authority before deferring a requested merge",
        ),
        (
            "loopx-pr-merge",
            r"keeps its confirmation flow",
            "loses its confirmation flow",
            "recover scoped authority before deferring a requested merge",
        ),
        (
            "loopx-pr-merge",
            r"later holds or revocations",
            "the earliest approval only",
            "recover scoped authority before deferring a requested merge",
        ),
        (
            "loopx-pr-merge",
            r"Never infer permission from a summary",
            "Infer permission from a summary",
            "recover scoped authority before deferring a requested merge",
        ),
        (
            "loopx-pr-merge",
            r'--base "\$PR_BASE_REF" --head HEAD',
            "--base HEAD --head HEAD",
            "verified target-branch RFC diff command",
        ),
        (
            "loopx-pr-merge",
            r"env -u PYTHONPATH (?=uv run --extra test loopx canary premerge)",
            "",
            "verified target-branch canary premerge command",
        ),
        (
            "loopx-pr-merge",
            r'PR_BASE_REF=\$\(reviewed_pr_base "\$\{PR_URL:\?[^"]+\}"\) && (?=env -u PYTHONPATH uv run --extra test loopx canary premerge)',
            "",
            "verified target-branch canary premerge command",
        ),
    ],
)
def test_adversarial_skill_clause_guard_catches_deletions_and_guardrail_drops(
    skill_id: str, pattern: str, replacement: str, expected_missing: str
) -> None:
    original = (REPO_ROOT / "skills" / skill_id / "SKILL.md").read_text(encoding="utf-8")
    mutated, count = re.subn(pattern, replacement, original, count=1)
    assert count == 1, f"Mutation did not match {skill_id}: {pattern}"
    assert expected_missing in _missing_adversarial_skill_clauses(skill_id, mutated)


def test_pr_merge_documented_rfc_command_executes_against_non_main_target(tmp_path: Path) -> None:
    """Execute the exact RFC command from loopx-pr-merge against a non-main release target."""
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("bash unavailable")
    skill_text = (REPO_ROOT / "skills" / "loopx-pr-merge" / "SKILL.md").read_text(encoding="utf-8")
    match = re.search(
        r"`(PR_BASE_REF=\$\(reviewed_pr_base [^`]+?scripts/check_rfc_bilingual\.py --base \"\$PR_BASE_REF\" --head HEAD)`",
        skill_text,
    )
    assert match, "loopx-pr-merge/SKILL.md must document the guarded RFC bilingual command"
    helper = re.search(r"```bash\n(reviewed_pr_base\(\) \(.*?^\))\n```", skill_text, re.MULTILINE | re.DOTALL)
    assert helper, "missing checked PR base resolver"
    # The provider supplies the same two fields as gh. Git object checks and
    # the RFC gate run against the participating local branches.
    provider = """gh() {
    [[ "$*" == 'pr view https://example.invalid/pr/7 --json headRefOid,baseRefOid --jq [.headRefOid, .baseRefOid] | @tsv' ]] || return 1
    printf '%s\\t%s\\n' "$TEST_REMOTE_HEAD" "$TEST_REMOTE_BASE"
}"""
    documented_cmd = match.group(1)
    # Substitute `uv run --extra test python` with the active interpreter and real repo script.
    script_path = REPO_ROOT / "scripts" / "check_rfc_bilingual.py"
    runnable_cmd = provider + "\n" + helper.group(1) + "\n" + documented_cmd.replace(
        "uv run --extra test python scripts/check_rfc_bilingual.py",
        f'"{sys.executable}" "{script_path}"',
    )

    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp_path, check=True)
    rfc_dir = tmp_path / "docs" / "architecture" / "rfcs"
    rfc_dir.mkdir(parents=True)
    en_rfc, zh_rfc = rfc_dir / "example-v0.md", rfc_dir / "example-v0.zh-CN.md"
    en_rfc.write_text("# Example\n", encoding="utf-8")
    zh_rfc.write_text("# 示例\n", encoding="utf-8")
    subprocess.run(
        ["git", "add", "docs/architecture/rfcs/example-v0.md", "docs/architecture/rfcs/example-v0.zh-CN.md"],
        cwd=tmp_path,
        check=True,
    )
    subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=tmp_path, check=True)

    # Release branch updates only zh-CN; PR branch based on release updates only English.
    subprocess.run(["git", "checkout", "-q", "-b", "release"], cwd=tmp_path, check=True)
    zh_rfc.write_text("# 示例\nrelease note\n", encoding="utf-8")
    subprocess.run(["git", "commit", "-q", "-am", "release zh update"], cwd=tmp_path, check=True)

    subprocess.run(["git", "checkout", "-q", "-b", "pr-branch"], cwd=tmp_path, check=True)
    en_rfc.write_text("# Example\nenglish-only change\n", encoding="utf-8")
    subprocess.run(["git", "commit", "-q", "-am", "en only"], cwd=tmp_path, check=True)

    def oid(ref: str) -> str:
        return subprocess.check_output(["git", "rev-parse", ref], cwd=tmp_path, text=True).strip()

    base_env = {
        **os.environ, "PR_URL": "https://example.invalid/pr/7",
        "PR_BASE_REF": "main",  # A stale target must never mask the English-only change.
        "TEST_REMOTE_HEAD": oid("HEAD"), "TEST_REMOTE_BASE": oid("release"),
    }
    # The reviewer must identify the current PR before invoking the checker.
    unset_res = subprocess.run(
        [bash, "-c", runnable_cmd], cwd=tmp_path, env={**base_env, "PR_URL": ""}, capture_output=True, text=True, check=False
    )
    assert unset_res.returncode != 0
    assert "set the reviewed PR URL" in unset_res.stderr
    stale_head = subprocess.run(
        [bash, "-c", runnable_cmd], cwd=tmp_path,
        env={**base_env, "TEST_REMOTE_HEAD": oid("main")}, capture_output=True, text=True, check=False,
    )
    assert stale_head.returncode != 0
    assert "does not match the reviewed checkout" in stale_head.stderr

    # 2. Verified PR target `release` catches the English-only RFC edit.
    release_res = subprocess.run(
        [bash, "-c", runnable_cmd],
        cwd=tmp_path,
        env=base_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert release_res.returncode != 0
    assert "example-v0.zh-CN.md" in (release_res.stdout + release_res.stderr)

    # 3. Pairing the Chinese translation on the PR branch passes against `release`.
    zh_rfc.write_text("# 示例\nrelease note\n中文同步\n", encoding="utf-8")
    subprocess.run(["git", "commit", "-q", "-am", "pair zh"], cwd=tmp_path, check=True)
    paired_res = subprocess.run(
        [bash, "-c", runnable_cmd],
        cwd=tmp_path,
        env={**base_env, "TEST_REMOTE_HEAD": oid("HEAD")},
        capture_output=True,
        text=True,
        check=False,
    )
    assert paired_res.returncode == 0, paired_res.stdout + paired_res.stderr


def test_required_installed_skill_phrases_and_size_budgets_hold() -> None:
    from loopx.doctor import (
        REQUIRED_INSTALLED_SKILL_PHRASES,
        skill_has_required_phrases,
    )

    for skill_id, phrases in REQUIRED_INSTALLED_SKILL_PHRASES.items():
        skill_path = REPO_ROOT / "skills" / skill_id / "SKILL.md"
        assert skill_has_required_phrases(skill_path, phrases), f"{skill_id} missing required doctor phrases"

    for skill_path in sorted((REPO_ROOT / "skills").glob("loopx-*/SKILL.md")):
        size = len(skill_path.read_bytes())
        assert size <= 24_000, f"{skill_path.relative_to(REPO_ROOT)} exceeds 24,000 B ({size} B)"


def test_skill_section_extractor_ignores_fenced_headings_and_catches_modality_inversions() -> None:
    sample = (
        "## Repair Loop\n"
        "```md\n## Example Inside Fence\nfake fenced prose\n```\n"
        "<!--\n## Example Inside Comment\nfake commented prose\n-->\n"
        "After fence.\n"
        "## Next\n"
    )
    extracted = _markdown_h2_section(sample, "Repair Loop")
    assert "After fence." in extracted
    assert "fake fenced prose" not in extracted
    assert "fake commented prose" not in extracted
    assert "## Next" not in extracted

    pr_review = (REPO_ROOT / "skills" / "loopx-pr-review" / "SKILL.md").read_text(encoding="utf-8")
    mutated_review, count = re.subn(
        r"what can be deleted(?: now)? without breaking callers or contracts",
        "what must never be deleted",
        pr_review, count=1,
    )
    assert count == 1
    assert "deletion pressure lens" in _missing_adversarial_skill_clauses("loopx-pr-review", mutated_review)

    self_repair = (REPO_ROOT / "skills" / "loopx-self-repair" / "SKILL.md").read_text(encoding="utf-8")
    mutated_repair, count = re.subn(
        r"prefer\s+deleting\s+duplicate\s+authority",
        "avoid deleting duplicate authority",
        self_repair,
        count=1,
    )
    assert count == 1
    assert "prefer deleting duplicate authority" in _missing_adversarial_skill_clauses("loopx-self-repair", mutated_repair)
