"""Tests for trusted Base-branch `.loopx/pr-review-profile.json` overlays."""
from __future__ import annotations

import base64
import json
from pathlib import Path
import subprocess
from typing import Any

import pytest

import loopx.cli as cli_module
import loopx.cli_commands.pr_review as pr_review_cli_module
import loopx.pr_review as pr_review_module
import loopx.pr_review_merge_readiness as merge_readiness_module
from loopx.capabilities.pr_review_queue.github_source import scan_github_pull_request_targets
from loopx.capabilities.pr_review_queue.readiness_observation import (
    observation_key,
    record_readiness_observation,
    read_readiness_observations,
)
from loopx.capabilities.pr_review_queue.repository_profile import (
    REPOSITORY_REVIEW_PROFILE_APPLIED_SCHEMA,
    REPOSITORY_REVIEW_PROFILE_PATH,
    REPOSITORY_REVIEW_PROFILE_SCHEMA,
    ReviewProfileValidationError,
    attach_base_review_profiles_from_github,
    load_repository_review_profile_from_git,
    load_repository_review_profile_from_github,
    parse_repository_review_profile,
)
from loopx.capabilities.pr_review_queue.result_check import check_review_result
from loopx.capabilities.pr_review_queue.review_body import REVIEW_PROFILE_DIGEST_MARKER
from loopx.capabilities.pr_review_queue.review_contract import REVIEW_POLICY_REVISION, build_review_plan

HEAD_A = "a" * 40
BASE_A = "b" * 40
BASE_B = "c" * 40


def _sample_profile(*, revision: int = 1, extra_slot: bool = False) -> dict[str, Any]:
    overlays: list[dict[str, Any]] = [
        {
            "evidence_id": "blackbox_invariant_integrity",
            "mode": "add",
            "when_areas": ["verification_suite"],
            "title": "Black-box invariant integrity",
            "rule": (
                "Verify that tests assert public black-box invariants rather than "
                "coupling to private internal implementation details."
            ),
            "fields": ["checked_invariants", "anti_rewrite_basis"],
            "verdict_values": [
                "verified_blackbox",
                "coupled_to_internals",
                "not_yet_proven",
            ],
            "blocking_verdicts": ["coupled_to_internals", "not_yet_proven"],
        },
        {
            "evidence_id": "validation_matrix",
            "mode": "augment_guidance",
            "when_areas": ["verification_suite"],
            "rule": "Include repository static suite integrity check alongside targeted test runs.",
        },
    ]
    if extra_slot:
        overlays.append({
            "evidence_id": "mutation_resistance_check",
            "mode": "add",
            "when_areas": ["verification_suite"],
            "rule": "Verify that at least one counterexample fails when the asserted invariant is broken.",
            "fields": ["counterexample_ref"],
        })
    return {
        "schema_version": REPOSITORY_REVIEW_PROFILE_SCHEMA,
        "profile_id": "verification-suite-repo",
        "profile_revision": revision,
        "description": "Domain-neutral profile for standalone black-box verification suite repositories.",
        "path_area_overrides": [
            {
                "path_glob": "suites/*/cases/test_*.py",
                "area": "verification_suite",
                "label": "Verification Suite",
                "classification": "test_or_example",
            },
            {
                "path_prefix": "suites/fixtures/",
                "area": "test_or_example",
            },
        ],
        "required_evidence_overlays": overlays,
        "validation_guidance": [
            {
                "label": "Static suite integrity check",
                "command": "python3 scripts/check_suite_integrity.py",
                "when_areas": ["verification_suite"],
                "note": "Run before approving verification-suite changes.",
            }
        ],
    }


def _sample_pr(
    *,
    number: int = 42,
    files: list[dict[str, Any]],
    base_oid: str = BASE_A,
    head_oid: str = HEAD_A,
    base_review_profile: dict[str, Any] | None = None,
    reviews: list[dict[str, Any]] | None = None,
    repository: str = "example-org/verification-repo",
) -> dict[str, Any]:
    pr: dict[str, Any] = {
        "repository": repository,
        "number": number,
        "title": "Add black-box contract coverage",
        "url": f"https://github.com/{repository}/pull/{number}",
        "state": "OPEN",
        "isDraft": False,
        "author": {"login": "contributor"},
        "createdAt": "2026-12-08T10:00:00Z",
        "updatedAt": "2026-12-08T11:00:00Z",
        "baseRefName": "main",
        "baseRefOid": base_oid,
        "headRefName": "feat/contract-case",
        "headRefOid": head_oid,
        "reviewDecision": "REVIEW_REQUIRED",
        "mergeStateStatus": "CLEAN",
        "mergeable": "MERGEABLE",
        "body": "Adds standalone verification cases.",
        "files": files,
        "changedFiles": len(files),
        "additions": sum(int(f.get("additions") or 0) for f in files),
        "deletions": sum(int(f.get("deletions") or 0) for f in files),
        "commits": [{"messageHeadline": "Add contract test", "committedDate": "2026-12-08T10:30:00Z"}],
        "reviews": reviews or [],
    }
    if base_review_profile is not None:
        pr["base_review_profile"] = base_review_profile
    return pr


def _valid_bilingual_body(head_oid: str, *, extra_text: str = "") -> str:
    return (
        "Reviewer: model_agent · Gemini · Google · self_reported\n\n"
        f"Reviewed exact head `{head_oid}`.\n"
        f"{extra_text}\n\n"
        "## 动机\n"
        "- 受影响的调用方/操作者：verification suite maintainers。\n"
        "- 改动前后场景：补充独立黑盒契约测试，覆盖核心公开行为。\n"
        "- 可观测结果：测试套件验证公开接口契约并在破坏不变量时失败。\n"
        "- 非目标：不改动任何产品运行时代码或默认开关。\n\n"
        "## 改动思路\n"
        "采用独立黑盒验证思路，通过公开接口断言系统行为，不依赖私有实现细节。本评审覆盖当前套件边界。\n\n"
        "## 具体改动\n"
        "- `suites/core/cases/test_contract.py`：新增公开契约测试，验证正常与异常路径，覆盖关键边界行为与可复现反例。\n"
        "- 无运行时或配置修改，测试可独立执行并稳定复现结果。\n\n"
        "## 对主干的风险\n"
        "仅涉及验证套件文件，不影响主干运行时行为；风险低且完全可回滚。本地运行静态完整性校验与目标测试全部通过。\n\n"
        "## 我的整体评价\n"
        "改动范围清晰，黑盒不变量断言独立于实现细节，验证充分。\n\n"
        "English Verdict: APPROVE\n"
    )


def _smoke_only_verified_evidence(head_oid: str) -> dict[str, Any]:
    return {
        "problem_context": {
            "status": "verified",
            "verdict": "goal_achieved",
            "goal_basis": "Adds black-box verification coverage.",
            "author_claim": "Adds standalone contract tests.",
            "old_behavior": "Contract behavior lacked black-box coverage.",
            "affected_caller_or_operator": "verification suite maintainers",
            "compounding_cost": "Regressions could slip through refactors.",
            "before_after_scenario": "补充独立黑盒契约测试，覆盖核心公开行为",
            "smaller_fix_analysis": "Minimal single-file suite addition.",
            "observable_outcome": "测试套件验证公开接口契约并在破坏不变量时失败",
            "non_goals": "不改动任何产品运行时代码或默认开关",
            "spec_basis": {
                "decision": "no_spec",
                "spec_source": "none",
                "reason": "Standalone test coverage addition without a separate RFC.",
            },
            "outcome_impact": {
                "long_horizon": {
                    "decision": "improved",
                    "reason": "Improves long-horizon regression detection.",
                    "inspected_path": "suites/core/cases/test_contract.py",
                    "before_after": "Adds black-box contract assertions.",
                    "evidence_refs": ["pytest suites/core/cases/test_contract.py"],
                },
                "user_experience": {
                    "decision": "not_applicable",
                    "reason": "Test suite only; no user-facing surface changes.",
                    "inspected_path": "suites/core/cases/test_contract.py",
                    "visual_review": {
                        "decision": "not_applicable",
                        "reason": "Inspected suites/core/cases/test_contract.py; no rendered UI changes.",
                    },
                },
            },
        },
        "architecture_flow": {
            "status": "verified",
            "entry_point": "pytest suites/core/cases/test_contract.py",
            "authoritative_input_or_state": "Public CLI and contract fixtures.",
            "decision_owner": "Verification test assertions.",
            "side_effect_or_transition": "Read-only test assertions on temporary workspace.",
            "receipt_or_consumer": "CI/local test runner output.",
            "failure_or_retry_owner": "Fails loudly with assertion diff.",
        },
        "changed_line_classification": {
            "status": "verified",
            "files": 1,
            "additions": 45,
            "deletions": 0,
            "behavior_role": "tests_or_fixtures",
        },
        "walkthroughs": {
            "status": "verified",
            "positive": {
                "trigger": "Run pytest on new verification case",
                "ordered_symbols_or_steps": ["setup fixture", "invoke public entrypoint", "assert contract"],
                "state_transitions": "Isolated temp dir cleaned up after run.",
                "observable_result": "All assertions pass.",
            },
        },
        "validation_matrix": {
            "status": "verified",
            "ci_policy": "not_consulted",
            "wait_for_ci": False,
            "items": [
                {
                    "case_id": "changed_invariant_positive",
                    "invariant_or_case": "Public contract test passes",
                    "command_or_check": "pytest suites/core/cases/test_contract.py",
                    "status": "passed",
                    "result": "passed",
                    "required": True,
                    "skip_or_failure_reason": "none",
                },
                {
                    "case_id": "material_negative_or_failure",
                    "invariant_or_case": "Broken invariant fails assertion",
                    "command_or_check": "pytest suites/core/cases/test_contract.py -k negative",
                    "status": "passed",
                    "result": "passed",
                    "required": True,
                    "skip_or_failure_reason": "none",
                },
                {
                    "case_id": "repository_required_checks",
                    "invariant_or_case": "Static suite integrity check passes",
                    "command_or_check": "python3 scripts/check_suite_integrity.py",
                    "status": "passed",
                    "result": "passed",
                    "required": True,
                    "skip_or_failure_reason": "none",
                },
            ],
        },
        "failure_analysis": {
            "status": "verified",
            "strongest_regression_scenario": "Flaky test coupled to internal timing.",
            "triggering_state": "Refactored internals preserving public contract.",
            "permitting_or_preventing_code_path": "Black-box assertions only inspect public outputs.",
            "blast_radius": "Verification suite only.",
            "observability": "Pytest failure output.",
            "rollback_or_recovery": "Revert single test file.",
            "minimum_repair": "Revert test file.",
            "regression_test": "suites/core/cases/test_contract.py",
            "claim_under_test": "Public contract holds independently of implementation.",
            "counterexample_when_existing_tests_pass": "Breaking public output fails the new test.",
            "real_boundary_and_mock_limits": "Runs real CLI entrypoint.",
            "related_contract_changes": "None.",
        },
        "code_volume": {
            "status": "verified",
            "changed_line_shape": "45 test lines in 1 file.",
            "largest_production_hotspots": ["none"],
            "active_call_site_evidence": "Executed by pytest.",
            "compatibility_assessment": {
                "decision": "not_applicable",
                "reason": "No production compatibility boundary touched.",
            },
            "verdict": "necessary",
            "highest_value_simplification": "Already minimal single test file.",
            "behavior_preserving_validation": "pytest passed.",
        },
        "durable_smoke_value": {
            "status": "verified",
            "shipped_behavior_or_boundary_guarded": "Public contract stability across rewrites.",
            "active_call_site_or_consumer": "Repository verification suite runner.",
            "existing_coverage_scan": "No duplicate case existed.",
            "duplication_verdict": "unique_coverage",
            "same_author_batch_scan": "Single PR.",
            "consolidation_or_thinning_recommendation": "None needed.",
            "repository_local_case_ids": ["changed_invariant_positive"],
            "repeat_offender_escalation": "not_applicable",
            "verdict": "durable_value",
        },
    }


def test_absent_base_profile_keeps_review_plan_identical() -> None:
    pr = _sample_pr(files=[{"path": "loopx/pr_review.py", "additions": 10, "deletions": 2}])
    packet = pr_review_module.build_pr_review_packet(
        pull_requests=[pr],
        repository="example-org/repo",
        limit=5,
        source="fixture",
        reviewer_login="reviewer",
        wait_for_ci=False,
    )
    item = packet["pull_requests"][0]
    assert "repository_review_profile" not in item
    assert "governance_profile_change" not in item
    plan = item["review_plan"]
    assert plan["schema_version"] == "pull_request_review_plan_v1"
    assert "repository_profile" not in plan
    assert "review_profile_digest" not in plan["target"]
    assert "review_profile_digest" not in plan["result_template"]
    assert build_review_plan(item) == plan


def test_base_profile_overrides_area_avoids_runtime_misclassification_and_adds_evidence_slot() -> None:
    profile = _sample_profile()
    pr = _sample_pr(
        files=[{"path": "suites/core/cases/test_contract.py", "additions": 45, "deletions": 0}],
        base_review_profile=profile,
    )
    packet = pr_review_module.build_pr_review_packet(
        pull_requests=[pr],
        repository="example-org/verification-repo",
        limit=5,
        source="fixture",
        reviewer_login="reviewer",
        wait_for_ci=False,
    )
    item = packet["pull_requests"][0]
    assert item["areas"] == {"verification_suite": 1}
    assert item["key_files"][0]["area"] == "verification_suite"

    plan = item["review_plan"]
    assert plan["applicability"]["code_change"] is False
    assert plan["applicability"]["behavior_bearing_change"] is False
    assert plan["applicability"]["default_off_isolation_required"] is False
    assert plan["applicability"]["repository_reuse_required"] is False
    assert plan["applicability"]["smoke_or_example_only"] is True
    assert "default_off_isolation" not in plan["required_evidence_ids"]
    assert "repository_reuse" not in plan["required_evidence_ids"]
    assert "blackbox_invariant_integrity" in plan["required_evidence_ids"]
    assert "blackbox_invariant_integrity" in plan["result_template"]["evidence"]

    applied = plan["repository_profile"]
    assert applied["schema_version"] == REPOSITORY_REVIEW_PROFILE_APPLIED_SCHEMA
    assert applied["status"] == "applied"
    assert applied["profile_id"] == "verification-suite-repo"
    assert applied["profile_revision"] == 1
    assert applied["profile_digest"].startswith("sha256:")
    assert plan["target"]["review_profile_digest"] == applied["profile_digest"]
    assert plan["result_template"]["review_profile_digest"] == applied["profile_digest"]
    assert applied["governance_contract_change"] is False
    assert applied["added_evidence_ids"] == ["blackbox_invariant_integrity"]
    assert "validation_matrix" in applied["guidance_overlays"]
    assert applied["validation_guidance"][0]["command"] == "python3 scripts/check_suite_integrity.py"

    # Mixed PR touching both verification_suite and product runtime still requires code gates.
    mixed_pr = _sample_pr(
        number=43,
        files=[
            {"path": "suites/core/cases/test_contract.py", "additions": 20, "deletions": 0},
            {"path": "src/engine.py", "additions": 15, "deletions": 2},
        ],
        base_review_profile=profile,
    )
    mixed_packet = pr_review_module.build_pr_review_packet(
        pull_requests=[mixed_pr],
        repository="example-org/verification-repo",
        limit=5,
        source="fixture",
        reviewer_login="reviewer",
        wait_for_ci=False,
    )
    mixed_plan = mixed_packet["pull_requests"][0]["review_plan"]
    assert mixed_plan["applicability"]["code_change"] is True
    assert "default_off_isolation" in mixed_plan["required_evidence_ids"]
    assert "repository_reuse" in mixed_plan["required_evidence_ids"]
    assert "blackbox_invariant_integrity" in mixed_plan["required_evidence_ids"]


def test_pr_head_cannot_weaken_or_bypass_base_profile_and_triggers_governance_disclosure(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git_env = {
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }

    def git(*args: str) -> str:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(repo),
            capture_output=True,
            text=True,
            check=True,
            env=git_env,
        )
        return proc.stdout.strip()

    git("init", "-b", "main")
    git("remote", "add", "origin", "https://github.com/example-org/verification-repo.git")
    git("commit", "--allow-empty", "-m", "Establish base without a review profile")
    base_without_profile = git("rev-parse", "HEAD")
    profile_file = repo / REPOSITORY_REVIEW_PROFILE_PATH
    profile_file.parent.mkdir(parents=True, exist_ok=True)
    profile_file.write_text(json.dumps(_sample_profile(), indent=2), encoding="utf-8")
    git("add", REPOSITORY_REVIEW_PROFILE_PATH)
    git("commit", "-m", "Add trusted base review profile")
    base_oid = git("rev-parse", "HEAD")

    # PR branch tries to weaken/remove required_evidence_overlays in .loopx/pr-review-profile.json
    git("checkout", "-b", "pr-tamper")
    weakened = {
        "schema_version": REPOSITORY_REVIEW_PROFILE_SCHEMA,
        "profile_id": "verification-suite-repo",
        "profile_revision": 2,
        "path_area_overrides": [
            {
                "path_glob": "suites/*/cases/test_*.py",
                "area": "public_docs",
            }
        ],
        "required_evidence_overlays": [],
    }
    profile_file.write_text(json.dumps(weakened, indent=2), encoding="utf-8")
    git("add", REPOSITORY_REVIEW_PROFILE_PATH)
    git("commit", "-m", "Attempt to weaken profile in PR head")

    # Loading from trusted base_ref strictly returns main's profile, never the PR head's.
    loaded = load_repository_review_profile_from_git(repo, base_oid, repository="example-org/verification-repo")
    assert loaded is not None
    assert loaded["profile_revision"] == 1
    assert len(loaded["required_evidence_overlays"]) == 2

    # A local, repository-bound immutable base proves presence or absence
    # without reading the PR branch, working copy or GitHub contents endpoint.
    def unavailable_profile(args: list[str], *, cwd: Path | None = None) -> Any:
        raise RuntimeError("TLS handshake timeout")

    pinned = _sample_pr(number=1, files=[], base_oid=base_oid)
    empty = _sample_pr(number=2, files=[], base_oid=base_without_profile)
    git("replace", base_oid, git("rev-parse", "HEAD"))
    attach_base_review_profiles_from_github(
        [pinned, empty], repository="example-org/verification-repo",
        cwd=repo, run_gh_json=unavailable_profile,
    )
    git("replace", "-d", base_oid)
    assert pinned["base_review_profile"]["profile_digest"] == loaded["profile_digest"]
    assert "base_review_profile" not in empty

    for repository, ref in (
        ("example-org/other", base_oid),
        ("example-org/verification-repo", BASE_A),
        ("example-org/verification-repo", "main"),
    ):
        unknown = _sample_pr(number=3, files=[], base_oid=ref, repository=repository)
        with pytest.raises(ReviewProfileValidationError, match="TLS handshake timeout"):
            attach_base_review_profiles_from_github(
                [unknown], repository=repository, cwd=repo, run_gh_json=unavailable_profile,
            )
        assert "base_review_profile" not in unknown

    pr = _sample_pr(
        files=[
            {"path": REPOSITORY_REVIEW_PROFILE_PATH, "additions": 5, "deletions": 20},
            {"path": "suites/core/cases/test_contract.py", "additions": 30, "deletions": 0},
        ],
        base_oid=base_oid,
        base_review_profile=loaded,
    )
    # Even if an untrusted caller attaches head_review_profile, it is completely ignored.
    pr["head_review_profile"] = weakened

    packet = pr_review_module.build_pr_review_packet(
        pull_requests=[pr],
        repository="example-org/verification-repo",
        limit=5,
        source="fixture",
        reviewer_login="reviewer",
        wait_for_ci=False,
    )
    item = packet["pull_requests"][0]
    assert item["governance_profile_change"] is True
    assert item["areas"]["public_entry_or_policy"] == 1
    assert item["areas"]["verification_suite"] == 1
    assert any(REPOSITORY_REVIEW_PROFILE_PATH in note for note in item["risk_notes"])

    plan = item["review_plan"]
    assert "blackbox_invariant_integrity" in plan["required_evidence_ids"]
    assert plan["applicability"]["behavioral_policy_change"] is True
    assert plan["repository_profile"]["profile_revision"] == 1
    assert plan["repository_profile"]["governance_contract_change"] is True
    assert "disclosure" in plan["repository_profile"]

    # When base has no profile and PR introduces one, head profile is NOT activated,
    # while governance disclosure is explicitly emitted.
    add_pr = _sample_pr(
        number=44,
        files=[{"path": REPOSITORY_REVIEW_PROFILE_PATH, "additions": 35, "deletions": 0}],
        base_review_profile=None,
    )
    add_packet = pr_review_module.build_pr_review_packet(
        pull_requests=[add_pr],
        repository="example-org/new-repo",
        limit=5,
        source="fixture",
        reviewer_login="reviewer",
        wait_for_ci=False,
    )
    add_item = add_packet["pull_requests"][0]
    assert add_item["areas"] == {"public_entry_or_policy": 1}
    assert add_item["review_plan"]["repository_profile"]["status"] == "absent_on_base_modified_in_pr"
    assert add_item["review_plan"]["repository_profile"]["governance_contract_change"] is True


@pytest.mark.parametrize(("count", "requests"), [(3, 1), (32, 1), (33, 2), (66, 4), (68, 3)])
def test_absent_profiles_cost_one_read_per_batch_of_unique_bases(count: int, requests: int) -> None:
    bases = [f"{i:040x}" for i in range(1, count + 1)]
    rows = [{"baseRefOid": oid, "headRefOid": HEAD_A} for oid in bases * 2]
    calls = []

    def read(args, *, cwd):
        calls.append(args)
        if args[1] != "graphql":
            assert args[1].endswith(tuple(f"?ref={oid}" for oid in bases[-2:]))
            raise RuntimeError("HTTP 404")
        assert "owner=owner" in args and "name=repo" in args
        query = next(arg for arg in args if arg.startswith("query="))
        assert HEAD_A not in query
        group = bases[(len(calls) - 1) * 32:len(calls) * 32]
        result = {"nameWithOwner": "Owner/Repo"}
        for i, oid in enumerate(group):
            assert f'b{i}:object(oid:"{oid}")' in query
            assert f'p{i}:object(expression:"{oid}:{REPOSITORY_REVIEW_PROFILE_PATH}")' in query
            result[f"b{i}"] = {"oid": oid}
            result[f"p{i}"] = None
        return {"data": {"repository": result}}

    attach_base_review_profiles_from_github(rows, repository="Owner/Repo", run_gh_json=read)
    assert len(calls) == requests
    assert all("base_review_profile" not in row for row in rows)


@pytest.mark.parametrize("fault", ["present", "missing_alias", "wrong_base", "wrong_repo", "error", "offline"])
def test_batch_never_supplies_policy_or_hides_uncertain_profiles(fault: str) -> None:
    bases = [BASE_A, BASE_B, "d" * 40]
    rows = [{"baseRefOid": oid} for oid in bases + [BASE_A]]
    rows.extend([{"repository": "other/repo", "baseRefOid": BASE_B}, {"baseRefName": "main"}])
    encoded = base64.b64encode(json.dumps(_sample_profile()).encode()).decode()
    reads = []

    def read(args, *, cwd):
        if args[1] != "graphql":
            reads.append(args[1])
            return {"type": "file", "content": encoded}
        if fault == "offline":
            raise subprocess.CalledProcessError(1, args)
        repo = {"nameWithOwner": "other/repo" if fault == "wrong_repo" else "owner/repo"}
        for i, oid in enumerate(bases):
            repo[f"b{i}"] = {"oid": oid}
            repo[f"p{i}"] = None
        if fault == "present":
            repo["p0"] = {"oid": HEAD_A}
        if fault == "wrong_base":
            repo["b0"] = {"oid": HEAD_A}
        if fault == "missing_alias":
            del repo["p0"]
        result = {"data": {"repository": repo}}
        if fault == "error":
            result["errors"] = [{"path": ["repository", "p0"]}]
        return result

    attach_base_review_profiles_from_github(rows, repository="owner/repo", run_gh_json=read)
    full = fault in {"wrong_repo", "error", "offline"}
    assert ["base_review_profile" in row for row in rows] == [True, full, full, True, True, True]
    assert len(reads) == (5 if full else 3)
    assert reads[0].endswith(f"?ref={BASE_A}")
    assert reads[-2].startswith("repos/other/repo/") and reads[-1].endswith("?ref=main")
    assert rows[0]["base_review_profile"]["profile_id"] == "verification-suite-repo"


def test_profile_transport_error_with_404_in_commit_is_not_absence() -> None:
    def read(args, *, cwd):
        raise subprocess.CalledProcessError(1, args, output='{"status":"500"}', stderr="gh: HTTP 500")

    with pytest.raises(ReviewProfileValidationError, match="HTTP 500"):
        load_repository_review_profile_from_github("owner/repo", "404" + "d" * 37, run_gh_json=read)


def test_github_profile_loader_pins_base_ref_deduplicates_and_handles_404() -> None:
    profile_bytes = json.dumps(_sample_profile()).encode("utf-8")
    encoded = base64.b64encode(profile_bytes).decode("ascii")
    calls: list[list[str]] = []

    def fake_gh(args: list[str], *, cwd: Path | None = None) -> Any:
        del cwd
        calls.append(args)
        endpoint = args[1]
        assert HEAD_A not in endpoint, "must never query PR headRefOid"
        if f"ref={BASE_A}" in endpoint:
            return {"type": "file", "content": encoded}
        raise RuntimeError("gh api failed: HTTP 404 Not Found")

    pr1 = _sample_pr(number=1, files=[{"path": "suites/a/cases/test_x.py", "additions": 5, "deletions": 0}], base_oid=BASE_A)
    pr2 = _sample_pr(number=2, files=[{"path": "suites/b/cases/test_y.py", "additions": 5, "deletions": 0}], base_oid=BASE_A)
    pr3 = _sample_pr(number=3, files=[{"path": "suites/c/cases/test_z.py", "additions": 5, "deletions": 0}], base_oid=BASE_B)

    attach_base_review_profiles_from_github(
        [pr1, pr2, pr3],
        repository="example-org/verification-repo",
        run_gh_json=fake_gh,
    )
    # Only 2 GitHub API calls: one cached for BASE_A (reused for pr1+pr2) and one 404 for BASE_B.
    assert len(calls) == 2
    assert pr1["base_review_profile"]["profile_digest"] == pr2["base_review_profile"]["profile_digest"]
    assert "base_review_profile" not in pr3

    # Real gh CLI raises subprocess.CalledProcessError on HTTP 404 (Not Found in stderr/stdout),
    # which must degrade cleanly to None, while non-404 errors (e.g. HTTP 500) must fail closed.
    def fake_gh_404_subprocess(args: list[str], *, cwd: Path | None = None) -> Any:
        del cwd
        raise subprocess.CalledProcessError(
            1,
            ["gh", *args],
            output='{"message":"Not Found","status":"404"}',
            stderr="gh: Not Found (HTTP 404)\n",
        )

    assert (
        load_repository_review_profile_from_github(
            "example-org/plain-repo",
            BASE_A,
            run_gh_json=fake_gh_404_subprocess,
        )
        is None
    )

    def fake_gh_500_subprocess(args: list[str], *, cwd: Path | None = None) -> Any:
        del cwd
        raise subprocess.CalledProcessError(
            1,
            ["gh", *args],
            output='{"message":"Internal Server Error","status":"500"}',
            stderr="gh: Internal Server Error (HTTP 500)\n",
        )

    with pytest.raises(ReviewProfileValidationError) as err_500:
        load_repository_review_profile_from_github(
            "example-org/plain-repo",
            BASE_A,
            run_gh_json=fake_gh_500_subprocess,
        )
    assert err_500.value.error_code == "review_profile_read_error"

    def fake_gh_connection_failure(args: list[str], *, cwd: Path | None = None) -> Any:
        raise subprocess.CalledProcessError(1, ["gh", *args], stderr="TLS handshake timeout")

    # The numeric substring in a commit SHA is part of the command, not an HTTP response.
    with pytest.raises(ReviewProfileValidationError, match="TLS handshake timeout"):
        load_repository_review_profile_from_github(
            "example-org/verification-repo", "404" + "a" * 37,
            run_gh_json=fake_gh_connection_failure,
        )

    # Direct loader raises typed ReviewProfileValidationError when remote profile is malformed.
    bad_encoded = base64.b64encode(b'{"schema_version": "wrong"}').decode("ascii")
    with pytest.raises(ReviewProfileValidationError) as exc_info:
        load_repository_review_profile_from_github(
            "example-org/verification-repo",
            BASE_A,
            run_gh_json=lambda args, cwd=None: {"type": "file", "content": bad_encoded},
        )
    assert exc_info.value.error_code == "invalid_review_profile_schema"

    # End-to-end target scan attaches base_review_profile strictly via baseRefOid.
    target_calls: list[list[str]] = []

    def fake_target_gh(args: list[str], *, cwd: Path | None = None) -> Any:
        del cwd
        target_calls.append(args)
        if args[0] == "pr" and args[1] == "view":
            return {
                "number": 9,
                "title": "Suite update",
                "url": "https://github.com/example-org/verification-repo/pull/9",
                "state": "OPEN",
                "isDraft": False,
                "author": {"login": "contributor"},
                "createdAt": "2026-12-08T10:00:00Z",
                "updatedAt": "2026-12-08T11:00:00Z",
                "baseRefName": "main",
                "baseRefOid": BASE_A,
                "headRefName": "feat/suite",
                "headRefOid": HEAD_A,
                "files": [{"path": "suites/core/cases/test_a.py", "additions": 10, "deletions": 0}],
                "changedFiles": 1,
                "additions": 10,
                "deletions": 0,
                "commits": [{"messageHeadline": "Add case", "committedDate": "2026-12-08T10:30:00Z"}],
                "reviews": [],
                "comments": [],
                "body": "Suite change",
                "reviewDecision": "REVIEW_REQUIRED",
                "mergeStateStatus": "CLEAN",
                "mergeable": "MERGEABLE",
            }
        if args[0] == "api" and f"contents/{REPOSITORY_REVIEW_PROFILE_PATH}?ref={BASE_A}" in args[1]:
            return {"type": "file", "content": encoded}
        return []

    scan = scan_github_pull_request_targets(
        repository="example-org/verification-repo",
        exact_heads=[f"9@{HEAD_A}"],
        run_gh_json=fake_target_gh,
        wait_for_ci=False,
        load_base_profiles=True,
    )
    assert scan["pull_requests"][0]["base_review_profile"]["profile_id"] == "verification-suite-repo"


@pytest.mark.parametrize(
    ("raw", "expected_code", "match"),
    [
        ("{not-json", "invalid_review_profile_json", "malformed JSON"),
        ({"schema_version": "wrong"}, "invalid_review_profile_schema", "schema_version"),
        ({**_sample_profile(), "unexpected_key": True}, "invalid_review_profile_schema", "unknown top-level"),
        ({**_sample_profile(), "profile_id": "../bad"}, "invalid_review_profile_schema", "profile_id"),
        ({**_sample_profile(), "profile_revision": True}, "invalid_review_profile_schema", "profile_revision"),
        (
            {
                **_sample_profile(),
                "path_area_overrides": [{"path_prefix": "../escape/", "area": "test_or_example"}],
            },
            "invalid_review_profile_schema",
            "\\.\\.",
        ),
        (
            {
                **_sample_profile(),
                "path_area_overrides": [{"path_prefix": "suites/*/cases/", "area": "test_or_example"}],
            },
            "invalid_review_profile_schema",
            "path_glob",
        ),
        (
            {
                **_sample_profile(),
                "path_area_overrides": [{"path_prefix": REPOSITORY_REVIEW_PROFILE_PATH, "area": "public_docs"}],
            },
            "invalid_review_profile_schema",
            "cannot override governance file",
        ),
        (
            {
                **_sample_profile(),
                "path_area_overrides": [{"path_prefix": "src/", "area": "product_runtime", "classification": "public_docs"}],
            },
            "invalid_review_profile_schema",
            "cannot reclassify built-in area",
        ),
        (
            {
                **_sample_profile(),
                "path_area_overrides": [{"path_prefix": "suites/", "area": "verification_suite"}],
            },
            "invalid_review_profile_schema",
            "classification is required",
        ),
        (
            {
                **_sample_profile(),
                "required_evidence_overlays": [
                    {"evidence_id": "problem_context", "mode": "add", "rule": "x", "fields": ["a"]},
                ],
            },
            "invalid_review_profile_schema",
            "cannot use mode='add' for built-in",
        ),
        (
            {
                **_sample_profile(),
                "required_evidence_overlays": [
                    {
                        "evidence_id": "validation_matrix",
                        "mode": "replace_guidance",
                        "rule": "updated guidance",
                        "fields": ["attempted_override"],
                    },
                ],
            },
            "invalid_review_profile_schema",
            "cannot override 'fields'",
        ),
        (
            {
                **_sample_profile(),
                "required_evidence_overlays": [
                    {
                        "evidence_id": "custom_slot",
                        "mode": "add",
                        "rule": "check invariant",
                        "fields": ["basis"],
                        "verdict_values": ["ok"],
                        "blocking_verdicts": ["unknown_blocker"],
                    },
                ],
            },
            "invalid_review_profile_schema",
            "subset of verdict_values",
        ),
    ],
)
def test_invalid_profile_schema_raises_typed_error(
    raw: Any, expected_code: str, match: str
) -> None:
    with pytest.raises(ReviewProfileValidationError, match=match) as exc_info:
        parse_repository_review_profile(raw)
    assert exc_info.value.error_code == expected_code


def test_check_review_result_and_fresh_audit_enforce_profile_digest_and_added_slots() -> None:
    profile_v1 = parse_repository_review_profile(_sample_profile(revision=1))
    profile_v2 = parse_repository_review_profile(_sample_profile(revision=2, extra_slot=True))
    assert profile_v1["profile_digest"] != profile_v2["profile_digest"]

    # 1. Active PR under profile_v1: result checking enforces profile digest + custom slot.
    pr_v1 = _sample_pr(
        files=[{"path": "suites/core/cases/test_contract.py", "additions": 45, "deletions": 0}],
        base_review_profile=profile_v1,
    )
    packet_v1 = pr_review_module.build_pr_review_packet(
        pull_requests=[pr_v1],
        repository="example-org/verification-repo",
        limit=5,
        source="fixture",
        reviewer_login="reviewer",
        wait_for_ci=False,
    )
    body_v1 = _valid_bilingual_body(HEAD_A, extra_text=f"Profile digest: {profile_v1['profile_digest']}")
    base_result = {
        "schema_version": "pull_request_review_result_v1",
        "review_policy_revision": REVIEW_POLICY_REVISION,
        "target_repository": "example-org/verification-repo",
        "target_exact_head": f"42@{HEAD_A}",
        "review_profile_digest": profile_v1["profile_digest"],
        "reviewer": {
            "actor_kind": "model_agent",
            "declaration_source": "self_reported",
            "declared_model": "Gemini",
            "declared_provider": "Google",
        },
        "evidence": {
            **_smoke_only_verified_evidence(HEAD_A),
            "blackbox_invariant_integrity": {
                "status": "verified",
                "checked_invariants": ["public CLI output contract"],
                "anti_rewrite_basis": "Asserts only public JSON schema and exit code.",
                "verdict": "verified_blackbox",
            },
        },
        "findings": [],
        "residual_risk": "Low risk.",
        "review_body": body_v1,
        "verdict": "APPROVE",
    }
    checked_ok = check_review_result(packet_v1, base_result)
    assert checked_ok["ok"] is True, checked_ok

    # Blocking verdict on custom profile slot blocks approval.
    blocked_result = json.loads(json.dumps(base_result))
    blocked_result["evidence"]["blackbox_invariant_integrity"]["verdict"] = "coupled_to_internals"
    checked_blocked = check_review_result(packet_v1, blocked_result)
    assert checked_blocked["ok"] is False
    assert "blackbox_invariant_integrity:blocking_verdict:coupled_to_internals" in checked_blocked["approval_blockers"]

    # Missing profile digest blocks approval.
    stale_digest_result = {k: v for k, v in base_result.items() if k != "review_profile_digest"}
    checked_stale = check_review_result(packet_v1, stale_digest_result)
    assert checked_stale["ok"] is False
    assert "review_profile_digest:stale_or_missing" in checked_stale["approval_blockers"]

    # 2. After Base branch updates profile to v2, concluded PR detects digest drift
    # and --fresh-audit-exact-head re-audits strictly under v2's new slots and digest.
    concluded_review = {
        "state": "APPROVED",
        "body": body_v1,
        "author": {"login": "reviewer"},
        "submittedAt": "2026-12-08T12:00:00Z",
        "commit": {"oid": HEAD_A},
    }
    pr_v2 = _sample_pr(
        files=[{"path": "suites/core/cases/test_contract.py", "additions": 45, "deletions": 0}],
        base_oid=BASE_B,
        base_review_profile=profile_v2,
        reviews=[concluded_review],
    )
    inventory_packet = pr_review_module.build_pr_review_packet(
        pull_requests=[pr_v2],
        repository="example-org/verification-repo",
        limit=5,
        source="fixture",
        reviewer_login="reviewer",
        wait_for_ci=False,
    )
    inv_item = inventory_packet["pull_requests"][0]
    assert inv_item["review_action_kind"] == "qualify_pull_request_merge_readiness"
    assert inv_item["review_profile_status"]["prior_review_matches_profile"] is False
    assert inv_item["review_profile_status"]["fresh_audit_recommended"] is True
    assert f"--fresh-audit-exact-head 42@{HEAD_A}" in inv_item["review_profile_status"]["fresh_audit_command"]

    fresh_packet = pr_review_module.build_pr_review_packet(
        pull_requests=[pr_v2],
        repository="example-org/verification-repo",
        limit=5,
        source="fixture",
        reviewer_login="reviewer",
        fresh_audit_exact_heads=[f"42@{HEAD_A}"],
        wait_for_ci=False,
    )
    fresh_item = fresh_packet["pull_requests"][0]
    assert fresh_item["review_action_kind"] == "audit_pull_request_exact_head"
    assert fresh_item["review_plan"]["target"]["review_profile_digest"] == profile_v2["profile_digest"]
    assert "mutation_resistance_check" in fresh_item["review_plan"]["required_evidence_ids"]

    # Old v1 result fails against v2 fresh-audit packet (both stale digest and missing new slot).
    recheck_old = check_review_result(fresh_packet, base_result)
    assert recheck_old["ok"] is False
    assert "review_profile_digest:stale_or_missing" in recheck_old["approval_blockers"]
    assert "mutation_resistance_check:missing" in recheck_old["approval_blockers"]

    # Updated v2 result with obsolete v1 body or missing body digest MUST fail check_review_result.
    result_v2 = json.loads(json.dumps(base_result))
    result_v2["review_profile_digest"] = profile_v2["profile_digest"]
    result_v2["evidence"]["mutation_resistance_check"] = {
        "status": "verified",
        "counterexample_ref": "Inverting exit-code check fails test_contract.py",
    }
    recheck_stale_body = check_review_result(fresh_packet, result_v2)
    assert recheck_stale_body["ok"] is False
    assert "review_body:review_profile_digest_mismatch" in recheck_stale_body["errors"]

    result_v2_missing_body = json.loads(json.dumps(result_v2))
    result_v2_missing_body["review_body"] = _valid_bilingual_body(HEAD_A)
    recheck_missing_body = check_review_result(fresh_packet, result_v2_missing_body)
    assert recheck_missing_body["ok"] is False
    assert "review_body:review_profile_digest_missing" in recheck_missing_body["errors"]

    # Updated v2 result with explicit current v2 body binding passes.
    body_v2 = _valid_bilingual_body(
        HEAD_A,
        extra_text=f"{REVIEW_PROFILE_DIGEST_MARKER} {profile_v2['profile_digest']}",
    )
    result_v2["review_body"] = body_v2
    recheck_new = check_review_result(fresh_packet, result_v2)
    assert recheck_new["ok"] is True, recheck_new
    assert fresh_item["review_plan"]["repository_profile"]["required_body_line"] == (
        f"{REVIEW_PROFILE_DIGEST_MARKER} {profile_v2['profile_digest']}"
    )
    assert fresh_item["review_template"]["required_profile_digest_line"] == (
        f"{REVIEW_PROFILE_DIGEST_MARKER} {profile_v2['profile_digest']}"
    )


def _merge_ready_profile_pr(
    *,
    profile: dict[str, Any] | None,
    reviews: list[dict[str, Any]],
    base_oid: str = BASE_B,
) -> dict[str, Any]:
    pr = _sample_pr(
        number=42,
        files=[{"path": "suites/core/cases/test_contract.py", "additions": 45, "deletions": 0}],
        base_oid=base_oid,
        head_oid=HEAD_A,
        base_review_profile=profile,
        reviews=reviews,
    )
    pr["reviewDecision"] = "APPROVED"
    pr["reviews_complete"] = True
    pr["review_thread_summary"] = {
        "schema_version": "github_review_thread_summary_v0",
        "complete": True,
        "total_count": 0,
        "unresolved_count": 0,
    }
    return pr


def _setup_no_ci_goal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> tuple[Path, Path]:
    runtime_root = tmp_path / "runtime"
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "common_runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": "profile-goal",
                        "repo": str(tmp_path),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert (
        cli_module.main(
            [
                "--registry",
                str(registry_path),
                "--runtime-root",
                str(runtime_root),
                "configure-goal",
                "--goal-id",
                "profile-goal",
                "--no-pr-review-wait-for-ci",
                "--execute",
            ]
        )
        == 0
    )
    capsys.readouterr()
    return registry_path, runtime_root


def test_cli_profile_digest_binding_across_check_result_readback_and_merge_readiness(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real CLI regression for obsolete v1, missing, current v2, invalid/ambiguous, and no-profile parity."""
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    profile_v1 = parse_repository_review_profile(_sample_profile(revision=1))
    profile_v2 = parse_repository_review_profile(_sample_profile(revision=2, extra_slot=True))
    registry_path, runtime_root = _setup_no_ci_goal(tmp_path, capsys)
    common = ["--registry", str(registry_path), "--runtime-root", str(runtime_root)]

    # Build an actionable v2 packet via the real CLI so --check-result uses the real packet shape.
    actionable_fixture = tmp_path / "actionable_v2.json"
    actionable_fixture.write_text(
        json.dumps(
            {
                "repository": "example-org/verification-repo",
                "reviewer_login": "reviewer",
                "pull_requests": [_merge_ready_profile_pr(profile=profile_v2, reviews=[])],
            }
        ),
        encoding="utf-8",
    )
    assert (
        cli_module.main(
            [
                *common,
                "pr-review",
                "--goal-id",
                "profile-goal",
                "--fixture",
                str(actionable_fixture),
                "--target-exact-head",
                f"42@{HEAD_A}",
                "--format",
                "json",
            ]
        )
        == 0
    )
    packet_path = tmp_path / "packet_v2.json"
    packet_path.write_text(capsys.readouterr().out, encoding="utf-8")

    base_v2_result: dict[str, Any] = {
        "schema_version": "pull_request_review_result_v1",
        "review_policy_revision": REVIEW_POLICY_REVISION,
        "target_repository": "example-org/verification-repo",
        "target_exact_head": f"42@{HEAD_A}",
        "review_profile_digest": profile_v2["profile_digest"],
        "reviewer": {
            "actor_kind": "model_agent",
            "declaration_source": "self_reported",
            "declared_model": "Gemini",
            "declared_provider": "Google",
        },
        "evidence": {
            **_smoke_only_verified_evidence(HEAD_A),
            "blackbox_invariant_integrity": {
                "status": "verified",
                "checked_invariants": ["public CLI output contract"],
                "anti_rewrite_basis": "Asserts only public JSON schema and exit code.",
                "verdict": "verified_blackbox",
            },
            "mutation_resistance_check": {
                "status": "verified",
                "counterexample_ref": "Inverting exit-code check fails test_contract.py",
            },
        },
        "findings": [],
        "residual_risk": "Low risk.",
        "verdict": "APPROVE",
    }

    cases = [
        (
            "obsolete_v1",
            _valid_bilingual_body(
                HEAD_A,
                extra_text=f"{REVIEW_PROFILE_DIGEST_MARKER} {profile_v1['profile_digest']}",
            ),
            False,
            "review_body:review_profile_digest_mismatch",
            "bound",
            profile_v1["profile_digest"],
            "review_profile_digest_stale",
        ),
        (
            "missing_digest",
            _valid_bilingual_body(HEAD_A),
            False,
            "review_body:review_profile_digest_missing",
            "missing",
            None,
            "review_profile_digest_missing_or_invalid",
        ),
        (
            "current_v2",
            _valid_bilingual_body(
                HEAD_A,
                extra_text=f"{REVIEW_PROFILE_DIGEST_MARKER} {profile_v2['profile_digest']}",
            ),
            True,
            None,
            "bound",
            profile_v2["profile_digest"],
            None,
        ),
        (
            "code_fenced_only",
            _valid_bilingual_body(
                HEAD_A,
                extra_text=f"```text\n{REVIEW_PROFILE_DIGEST_MARKER} {profile_v2['profile_digest']}\n```",
            ),
            False,
            "review_body:review_profile_digest_missing",
            "missing",
            None,
            "review_profile_digest_missing_or_invalid",
        ),
        (
            "unmarked_prose_only",
            _valid_bilingual_body(
                HEAD_A,
                extra_text=f"Mentioning {profile_v2['profile_digest']} without an explicit binding line.",
            ),
            False,
            "review_body:review_profile_digest_missing",
            "missing",
            None,
            "review_profile_digest_missing_or_invalid",
        ),
        (
            "ambiguous_two_lines",
            _valid_bilingual_body(
                HEAD_A,
                extra_text=(
                    f"{REVIEW_PROFILE_DIGEST_MARKER} {profile_v1['profile_digest']}\n"
                    f"{REVIEW_PROFILE_DIGEST_MARKER} {profile_v2['profile_digest']}"
                ),
            ),
            False,
            "review_body:review_profile_digest_ambiguous",
            "ambiguous",
            None,
            "review_profile_digest_missing_or_invalid",
        ),
    ]

    for (
        case_name,
        body_text,
        should_pass,
        expected_check_error,
        expected_binding_status,
        expected_observed_digest,
        expected_readiness_blocker,
    ) in cases:
        result_path = tmp_path / f"result_{case_name}.json"
        result_path.write_text(
            json.dumps(base_v2_result | {"review_body": body_text}),
            encoding="utf-8",
        )
        # 1. --check-result
        check_rc = cli_module.main(
            [
                *common,
                "pr-review",
                "--check-result",
                str(result_path),
                "--packet",
                str(packet_path),
                "--format",
                "json",
            ]
        )
        check_payload = json.loads(capsys.readouterr().out)
        assert check_rc == (0 if should_pass else 1), (case_name, check_payload)
        assert check_payload["ok"] is should_pass, (case_name, check_payload)
        assert check_payload["approval_consistent"] is should_pass, (case_name, check_payload)
        if expected_check_error:
            assert expected_check_error in check_payload["errors"], (case_name, check_payload)

        # 2. Same-head queue readback
        concluded_fixture = tmp_path / f"concluded_{case_name}.json"
        concluded_fixture.write_text(
            json.dumps(
                {
                    "repository": "example-org/verification-repo",
                    "reviewer_login": "reviewer",
                    "pull_requests": [
                        _merge_ready_profile_pr(
                            profile=profile_v2,
                            reviews=[
                                {
                                    "id": "PRR_1",
                                    "state": "APPROVED",
                                    "body": body_text,
                                    "author": {"login": "reviewer"},
                                    "submittedAt": "2026-12-08T12:00:00Z",
                                    "commit": {"oid": HEAD_A},
                                }
                            ],
                        )
                    ],
                }
            ),
            encoding="utf-8",
        )
        readback_rc = cli_module.main(
            [
                *common,
                "pr-review",
                "--goal-id",
                "profile-goal",
                "--fixture",
                str(concluded_fixture),
                "--target-exact-head",
                f"42@{HEAD_A}",
                "--format",
                "json",
            ]
        )
        readback_payload = json.loads(capsys.readouterr().out)
        assert readback_rc == 0, (case_name, readback_payload)
        status = readback_payload["pull_requests"][0]["review_profile_status"]
        assert status["active_profile_digest"] == profile_v2["profile_digest"]
        assert status["observed_profile_binding_status"] == expected_binding_status
        assert status["observed_profile_digest"] == expected_observed_digest
        assert status["prior_review_matches_profile"] is should_pass
        assert status["fresh_audit_recommended"] is (not should_pass)

        # 3. --check-merge-readiness
        readiness_rc = cli_module.main(
            [
                *common,
                "pr-review",
                "--goal-id",
                "profile-goal",
                "--fixture",
                str(concluded_fixture),
                "--self-merge-authorization", "unknown", "--check-merge-readiness",
                f"42@{HEAD_A}",
                "--format",
                "json",
            ]
        )
        readiness_payload = json.loads(capsys.readouterr().out)
        assert readiness_rc == (0 if should_pass else 1), (case_name, readiness_payload)
        assert readiness_payload["ready"] is should_pass, (case_name, readiness_payload)
        assert readiness_payload["review_profile_status"]["prior_review_matches_profile"] is should_pass
        if expected_readiness_blocker:
            assert expected_readiness_blocker in readiness_payload["blocking_reasons"]
            assert readiness_payload["authority"]["admin_bypass_overrides_this_gate"] is False
        else:
            assert readiness_payload["blocking_reasons"] == []

    # 4. Default-off parity when no repository profile exists on base ref:
    # A review body without any profile digest passes check-result, queue readback, and merge readiness.
    no_profile_body = _valid_bilingual_body(HEAD_A)
    plain_pr = _merge_ready_profile_pr(
        profile=None,
        reviews=[
            {
                "id": "PRR_PLAIN",
                "state": "APPROVED",
                "body": no_profile_body,
                "author": {"login": "reviewer"},
                "submittedAt": "2026-12-08T12:00:00Z",
                "commit": {"oid": HEAD_A},
            }
        ],
    )
    plain_pr["files"] = [{"path": "tests/test_contract.py", "additions": 45, "deletions": 0}]
    no_profile_fixture = tmp_path / "no_profile.json"
    no_profile_fixture.write_text(
        json.dumps(
            {
                "repository": "example-org/plain-repo",
                "reviewer_login": "reviewer",
                "pull_requests": [plain_pr],
            }
        ),
        encoding="utf-8",
    )
    assert (
        cli_module.main(
            [
                *common,
                "pr-review",
                "--goal-id",
                "profile-goal",
                "--fixture",
                str(no_profile_fixture),
                "--target-exact-head",
                f"42@{HEAD_A}",
                "--format",
                "json",
            ]
        )
        == 0
    )
    plain_readback = json.loads(capsys.readouterr().out)
    assert "review_profile_status" not in plain_readback["pull_requests"][0]

    assert (
        cli_module.main(
            [
                *common,
                "pr-review",
                "--goal-id",
                "profile-goal",
                "--fixture",
                str(no_profile_fixture),
                "--self-merge-authorization", "unknown", "--check-merge-readiness",
                f"42@{HEAD_A}",
                "--format",
                "json",
            ]
        )
        == 0
    )
    plain_readiness = json.loads(capsys.readouterr().out)
    assert plain_readiness["ready"] is True
    assert plain_readiness["blocking_reasons"] == []
    assert "review_profile_status" not in plain_readiness
    assert "review_profile_status" not in plain_readiness["material_state"]


def test_selected_conclusion_binding_ignores_unrelated_comment_and_live_readiness_loads_base_profile(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Selected conclusion reader owns digest binding; unrelated newer comments cannot spoof v2."""
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    profile_v1 = parse_repository_review_profile(_sample_profile(revision=1))
    profile_v2 = parse_repository_review_profile(_sample_profile(revision=2, extra_slot=True))
    body_v1 = _valid_bilingual_body(
        HEAD_A,
        extra_text=f"{REVIEW_PROFILE_DIGEST_MARKER} {profile_v1['profile_digest']}",
    )
    body_v2 = _valid_bilingual_body(
        HEAD_A,
        extra_text=f"{REVIEW_PROFILE_DIGEST_MARKER} {profile_v2['profile_digest']}",
    )

    # A valid APPROVED review bound to v1, followed by a newer non-conclusion COMMENTED review
    # carrying v2's digest: readback and merge readiness MUST bind to the selected APPROVED review.
    reviews_with_spoof_comment = [
        {
            "id": "PRR_APPROVED_V1",
            "state": "APPROVED",
            "body": body_v1,
            "author": {"login": "reviewer"},
            "submittedAt": "2026-12-08T12:00:00Z",
            "commit": {"oid": HEAD_A},
        },
        {
            "id": "PRR_NOISE_COMMENT",
            "state": "COMMENTED",
            "body": f"LGTM follow-up note\n{REVIEW_PROFILE_DIGEST_MARKER} {profile_v2['profile_digest']}",
            "author": {"login": "contributor"},
            "submittedAt": "2026-12-08T12:05:00Z",
            "commit": {"oid": HEAD_A},
        },
    ]
    pr_spoof = _merge_ready_profile_pr(
        profile=profile_v2,
        reviews=reviews_with_spoof_comment,
    )
    packet = pr_review_module.build_pr_review_packet(
        pull_requests=[pr_spoof],
        repository="example-org/verification-repo",
        limit=5,
        source="fixture",
        reviewer_login="reviewer",
        wait_for_ci=False,
    )
    item = packet["pull_requests"][0]
    assert item["review_conclusion"]["valid"] is True
    assert item["review_conclusion"]["verdict"] == "APPROVE"
    assert item["review_profile_status"]["prior_review_matches_profile"] is False
    assert item["review_profile_status"]["observed_profile_digest"] == profile_v1["profile_digest"]

    readiness_spoof = merge_readiness_module.build_pr_merge_readiness_packet(
        pull_request=pr_spoof,
        repository="example-org/verification-repo",
        expected_exact_head=f"42@{HEAD_A}",
        reviewer_login="reviewer",
        review_threads=pr_spoof["review_thread_summary"],
        source="fixture",
        wait_for_ci=False,
    )
    assert readiness_spoof["ready"] is False
    assert "review_profile_digest_stale" in readiness_spoof["blocking_reasons"]
    assert readiness_spoof["authority"]["admin_bypass_overrides_this_gate"] is False

    # Readiness observation detects material_transition when Base upgrades from Profile v1 to v2.
    registry_path, runtime_root = _setup_no_ci_goal(tmp_path, capsys)
    pr_v1_ready = _merge_ready_profile_pr(
        profile=profile_v1,
        base_oid=BASE_A,
        reviews=[reviews_with_spoof_comment[0]],
    )
    readiness_v1 = merge_readiness_module.build_pr_merge_readiness_packet(
        pull_request=pr_v1_ready,
        repository="example-org/verification-repo",
        expected_exact_head=f"42@{HEAD_A}",
        reviewer_login="reviewer",
        review_threads=pr_v1_ready["review_thread_summary"],
        source="fixture",
        wait_for_ci=False,
    )
    assert readiness_v1["ready"] is True
    record_readiness_observation(
        runtime_root=runtime_root,
        goal_id="profile-goal",
        readiness=readiness_v1,
    )
    observations = read_readiness_observations(
        runtime_root=runtime_root,
        goal_id="profile-goal",
    )
    assert observation_key("example-org/verification-repo", f"42@{HEAD_A}") in observations
    upgraded_packet = pr_review_module.build_pr_review_packet(
        pull_requests=[pr_spoof],
        repository="example-org/verification-repo",
        limit=5,
        source="fixture",
        reviewer_login="reviewer",
        wait_for_ci=False,
        readiness_observations=observations,
    )
    upgraded_item = upgraded_packet["pull_requests"][0]
    assert upgraded_item["merge_readiness_observation"]["observation_state"] == "material_transition"
    assert upgraded_item["review_action_kind"] == "qualify_pull_request_merge_readiness"

    # Live GitHub CLI --check-merge-readiness loads .loopx/pr-review-profile.json strictly from baseRefOid.
    encoded_v2 = base64.b64encode(
        json.dumps(_sample_profile(revision=2, extra_slot=True)).encode("utf-8")
    ).decode("ascii")
    live_calls: list[list[str]] = []
    active_reviews: list[dict[str, Any]] = list(reviews_with_spoof_comment)

    def fake_live_gh(args: list[str], *, cwd: Path | None = None) -> Any:
        del cwd
        live_calls.append(args)
        if args[:2] == ["pr", "view"]:
            raw_pr = _merge_ready_profile_pr(profile=None, reviews=active_reviews, base_oid=BASE_B)
            raw_pr.pop("review_thread_summary", None)
            return raw_pr
        if args[:1] == ["api"] and f"contents/{REPOSITORY_REVIEW_PROFILE_PATH}?ref={BASE_B}" in args[1]:
            assert HEAD_A not in args[1]
            return {"type": "file", "content": encoded_v2}
        raise AssertionError(f"unexpected gh call: {args}")

    monkeypatch.setattr(merge_readiness_module, "_run_gh_json", fake_live_gh)
    monkeypatch.setattr(pr_review_cli_module, "resolve_current_github_login", lambda: "reviewer")
    monkeypatch.setattr(
        pr_review_cli_module,
        "fetch_github_review_thread_summary",
        lambda *, repo, number: {
            "schema_version": "github_review_thread_summary_v0",
            "complete": True,
            "total_count": 0,
            "unresolved_count": 0,
        },
    )
    common = ["--registry", str(registry_path), "--runtime-root", str(runtime_root)]

    # Live check with obsolete v1 conclusion -> blocked.
    rc_stale = cli_module.main(
        [
            *common,
            "pr-review",
            "--goal-id",
            "profile-goal",
            "--repo",
            "example-org/verification-repo",
            "--self-merge-authorization", "unknown", "--check-merge-readiness",
            f"42@{HEAD_A}",
            "--format",
            "json",
        ]
    )
    live_stale = json.loads(capsys.readouterr().out)
    assert rc_stale == 1
    assert live_stale["ready"] is False
    assert "review_profile_digest_stale" in live_stale["blocking_reasons"]
    assert any(
        call[:1] == ["api"] and f"ref={BASE_B}" in call[1]
        for call in live_calls
    )

    # Live check after publishing a valid v2 APPROVED conclusion -> ready.
    active_reviews.append(
        {
            "id": "PRR_APPROVED_V2",
            "state": "APPROVED",
            "body": body_v2,
            "author": {"login": "reviewer"},
            "submittedAt": "2026-12-08T12:10:00Z",
            "commit": {"oid": HEAD_A},
        }
    )
    rc_ready = cli_module.main(
        [
            *common,
            "pr-review",
            "--goal-id",
            "profile-goal",
            "--repo",
            "example-org/verification-repo",
            "--self-merge-authorization", "unknown", "--check-merge-readiness",
            f"42@{HEAD_A}",
            "--format",
            "json",
        ]
    )
    live_ready = json.loads(capsys.readouterr().out)
    assert rc_ready == 0, live_ready
    assert live_ready["ready"] is True
    assert live_ready["blocking_reasons"] == []
    assert live_ready["review_profile_status"]["prior_review_matches_profile"] is True
    assert live_ready["review_profile_status"]["observed_profile_digest"] == profile_v2["profile_digest"]
