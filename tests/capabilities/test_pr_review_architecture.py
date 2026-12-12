"""Architecture judgment must affect the verdict and reach the published body."""

import copy
import json

import pytest

from loopx.capabilities.pr_review_queue.result_check import check_review_result
from loopx.capabilities.pr_review_queue.review_contract import build_agent_response_contract
from loopx.cli import main
from tests.capabilities.test_pr_review_result_check import _review


KEY = "change_proportionality:architecture_assessment"


def _architecture_review(decision="retain"):
    packet, result = _review()
    assessment = {
        "decision": decision,
        "reason": "依据检查属于已有提交 owner；独立复核属于可选策略，两者不能靠一个开关捆绑。",
        "current_pr_boundary": "当前 PR 交付原 Turn 的结果保留和恢复；默认入口由已有宿主 owner 接入并验证，额外 reviewer 留给可选能力。",
        "validation_evidence": "Synthetic consistency fixture: actual reviewed evidence must name callers and real tests.",
        "mechanisms": [
            {"mechanism": "result basis check", "responsibility": "invariant",
             "owning_boundary": "Existing commit owner; keep its fence and receipt authority.",
             "activation_and_default": "Required within admitted commit scope; no blanket new trigger.",
             "failure_and_recovery": "Reject stale new writes; replay original committed receipt first.",
             "placement_basis": "Accepted commit contract, not the existence of a helper."},
            {"mechanism": "independent direction review", "responsibility": "policy",
             "owning_boundary": "Optional outcome capability; Host provider computes only.",
             "activation_and_default": "Explicit opt-in, separate from base integrity.",
             "failure_and_recovery": "When selected for a required checkpoint, retain result and recover original Turn.",
             "placement_basis": "Current maintainer direction; existing observer hook remains isolated."},
        ],
    }
    result["evidence"]["change_proportionality"]["architecture_assessment"] = assessment
    text = "\n\n".join([assessment["reason"], assessment["current_pr_boundary"]])
    result["review_body"] = result["review_body"].replace("## 改动思路\n", "## 改动思路\n\n" + text + "\n")
    return packet, result


def test_real_packet_exposes_architecture_in_the_existing_proportionality_owner():
    contract = build_agent_response_contract()["review_execution_contract"]
    requirement = next(r for r in contract["evidence_requirements"]
                       if r["evidence_id"] == "change_proportionality")
    assert "architecture_assessment" in requirement["fields"]
    assessment = requirement["architecture_assessment"]
    assert set(assessment["blocking_decisions"]) == {"simplify_now", "not_yet_proven"}
    assert assessment["publication"]["fields"] == ["reason", "current_pr_boundary"]
    assert "activation_and_default" in assessment["mechanism_fields"]
    assert "failure_and_recovery" in assessment["mechanism_fields"]


@pytest.mark.parametrize("decision", ["simplify_now", "not_yet_proven"])
def test_green_parent_approval_cannot_hide_required_architecture_work(decision):
    packet, result = _architecture_review(decision)
    # All other evidence stays verified/proportionate with no finding or red check.
    assert result["evidence"]["change_proportionality"]["verdict"] == "proportionate"
    checked = check_review_result(packet, result)
    assert f"{KEY}:blocking_decision" in checked["approval_blockers"]
    assert "approval_contradicts_evidence" in checked["errors"]
    result["verdict"] = "REQUEST_CHANGES"
    result["review_body"] = result["review_body"].replace("English verdict: APPROVE", "English verdict: REQUEST_CHANGES")
    assert check_review_result(packet, result)["ok"]


@pytest.mark.parametrize("decision", ["retain", "follow_up"])
def test_supported_design_or_nonblocking_future_work_can_still_approve(decision):
    packet, result = _architecture_review(decision)
    assert check_review_result(packet, result)["approval_consistent"]


@pytest.mark.parametrize("mutation", ["missing", "generic_prose", "empty_mechanisms",
    "unknown_role", "missing_failure_owner", "unknown_decision", "non_text_basis"])
def test_declared_verification_cannot_replace_mechanism_judgment(mutation):
    packet, result = _architecture_review()
    row = result["evidence"]["change_proportionality"]
    value = row["architecture_assessment"]
    if mutation == "missing":
        row.pop("architecture_assessment")
    elif mutation == "generic_prose":
        row["architecture_assessment"] = "Tests pass; architecture looks good."
    elif mutation == "empty_mechanisms":
        value["mechanisms"] = []
    elif mutation == "unknown_role":
        value["mechanisms"][0]["responsibility"] = "anything"
    elif mutation == "missing_failure_owner":
        value["mechanisms"][0].pop("failure_and_recovery")
    elif mutation == "unknown_decision":
        value["decision"] = ["retain"]
    else:
        value["mechanisms"][0]["placement_basis"] = True
    checked = check_review_result(packet, result)
    assert any(blocker.startswith(KEY) for blocker in checked["approval_blockers"])
    assert not checked["approval_consistent"]


@pytest.mark.parametrize("hiding", ["omit", "comment", "code", "wrong_section"])
def test_decisive_architecture_cannot_stay_in_private_result_or_hidden_prose(hiding):
    packet, result = _architecture_review()
    text = result["evidence"]["change_proportionality"]["architecture_assessment"]["reason"]
    result["review_body"] = result["review_body"].replace(text, "")
    if hiding == "comment":
        result["review_body"] += f"\n<!-- {text} -->\n"
    elif hiding == "code":
        result["review_body"] += f"\n```text\n{text}\n```\n"
    elif hiding == "wrong_section":
        result["review_body"] = result["review_body"].replace("## 动机\n", f"## 动机\n\n{text}\n")
    assert "review_body:architecture_not_published:reason" in check_review_result(packet, result)["errors"]


def test_saved_packet_cannot_weaken_the_live_architecture_gate():
    packet, result = _architecture_review("simplify_now")
    packet["agent_response_contract"] = {"review_execution_contract": {"evidence_requirements": []}}
    assert f"{KEY}:blocking_decision" in check_review_result(packet, result)["approval_blockers"]


@pytest.mark.parametrize("field", ["reason", "current_pr_boundary"])
@pytest.mark.parametrize("text", ["[](https://example.com/empty)", "![](https://example.com/empty)", "` _ `", "**__**", " \n\t "])
def test_empty_visible_architecture_text_cannot_count_as_publication(field, text):
    packet, result = _architecture_review()
    assessment = result["evidence"]["change_proportionality"]["architecture_assessment"]
    result["review_body"] = result["review_body"].replace(assessment[field], "")
    assessment[field] = text
    checked = check_review_result(packet, result)
    assert f"review_body:architecture_not_text:{field}" in checked["errors"]
    assert not checked["approval_consistent"]


@pytest.mark.parametrize("field", ["reason", "current_pr_boundary"])
def test_visible_formatted_architecture_text_remains_accepted(field):
    packet, result = _architecture_review()
    assessment = result["evidence"]["change_proportionality"]["architecture_assessment"]
    original = assessment[field]
    assessment[field] = f"**{original}**"
    result["review_body"] = result["review_body"].replace(original, f"[{original}](https://example.com/basis)")
    assert check_review_result(packet, result)["approval_consistent"]


def test_real_cli_checks_the_same_gate_and_preserves_publication(tmp_path, capsys):
    packet, result = _architecture_review("simplify_now")
    packet_path, result_path = tmp_path / "packet.json", tmp_path / "result.json"
    packet_path.write_text(json.dumps(packet))
    result_path.write_text(json.dumps(result))
    args = ["--format", "json", "pr-review", "--check-result", str(result_path), "--packet", str(packet_path)]
    main(args)
    checked = json.loads(capsys.readouterr().out)
    assert f"{KEY}:blocking_decision" in checked["approval_blockers"]
    result = copy.deepcopy(result)
    result["verdict"] = "REQUEST_CHANGES"
    result["review_body"] = result["review_body"].replace("English verdict: APPROVE", "English verdict: REQUEST_CHANGES")
    result_path.write_text(json.dumps(result))
    main(args)
    assert json.loads(capsys.readouterr().out)["ok"]


@pytest.mark.parametrize("field,text", [
    ("reason", "[](https://example.com/empty)"),
    ("current_pr_boundary", "` _ `"),
])
def test_real_cli_rejects_empty_publication_and_recovers_with_visible_text(tmp_path, capsys, field, text):
    packet, result = _architecture_review()
    assessment = result["evidence"]["change_proportionality"]["architecture_assessment"]
    original = assessment[field]
    assessment[field] = text
    packet_path, result_path = tmp_path / "packet.json", tmp_path / "result.json"
    packet_path.write_text(json.dumps(packet))
    result_path.write_text(json.dumps(result))
    args = ["--format", "json", "pr-review", "--check-result", str(result_path), "--packet", str(packet_path)]
    main(args)
    checked = json.loads(capsys.readouterr().out)
    assert f"review_body:architecture_not_text:{field}" in checked["errors"]
    assert not checked["approval_consistent"]
    assessment[field] = f"**{original}**"
    result_path.write_text(json.dumps(result))
    main(args)
    assert json.loads(capsys.readouterr().out)["ok"]


def test_pseudo_refactor_signals_detect_all_three_anti_patterns_and_stay_clear_on_real_subtraction():
    from loopx.capabilities.pr_review_queue.architecture_assessment import (
        assess_pr_pseudo_refactor_signals,
    )

    # 1. Additive-only pseudo-refactor: claims refactor/unify, 0 deleted files, +240/-20 net +220
    additive = assess_pr_pseudo_refactor_signals(
        {
            "title": "refactor: unify context strategy layer",
            "headRefName": "codex/unify-context",
            "files": [
                {"path": "loopx/core/new_adapter.py", "additions": 220, "deletions": 0},
                {"path": "loopx/core/old_adapter.py", "additions": 20, "deletions": 20},
            ],
        }
    )
    assert additive["status"] == "flagged"
    assert [s["id"] for s in additive["signals"]] == ["additive_only_pseudo_refactor"]

    # Negative: genuine subtraction deleting old files is clean
    real_subtraction = assess_pr_pseudo_refactor_signals(
        {
            "title": "refactor(control-plane): retire 6 leaf twin modules",
            "files": [
                {"path": "loopx/control_plane/old_leaf.py", "changeType": "DELETED", "additions": 0, "deletions": 200},
                {"path": "loopx/control_plane/owner.py", "changeType": "MODIFIED", "additions": 180, "deletions": 10},
            ],
        }
    )
    assert real_subtraction["status"] == "clear"
    assert real_subtraction["coverage"] == "full"

    # Negative: ordinary feature addition (including feat titles describing refactor rules) is clean
    feature = assess_pr_pseudo_refactor_signals(
        {
            "title": "feat(pr-review,canary): codify anti-pseudo-refactor guardrails",
            "headRefName": "codex/anti-pseudo-refactor-guardrails-20261208",
            "files": [{"path": "loopx/cli_commands/diag.py", "changeType": "ADDED", "additions": 300, "deletions": 0}],
        }
    )
    assert feature["status"] == "clear"
    assert feature["metrics"]["claims_refactor_intent"] is False

    # 2. Mechanical Mixin/helper split adding glue lines under 2,000-line cap
    mixin_split = assess_pr_pseudo_refactor_signals(
        {
            "title": "chore: split big module",
            "files": [
                {"path": "loopx/pkg/big_module.py", "changeType": "MODIFIED", "additions": 10, "deletions": 120},
                {"path": "loopx/pkg/big_module_mixin.py", "changeType": "ADDED", "additions": 160, "deletions": 0},
            ],
        }
    )
    assert mixin_split["status"] == "flagged"
    assert [s["id"] for s in mixin_split["signals"]] == ["mechanical_mixin_glue_split"]

    # Negative: genuine split that shrinks total package lines is clean
    shrinking_split = assess_pr_pseudo_refactor_signals(
        {
            "title": "chore: extract shared helper",
            "files": [
                {"path": "loopx/pkg/big_module.py", "changeType": "MODIFIED", "additions": 5, "deletions": 200},
                {"path": "loopx/pkg/big_module_helpers.py", "changeType": "ADDED", "additions": 140, "deletions": 0},
            ],
        }
    )
    assert shrinking_split["status"] == "clear"

    # 3. Un-squashed branch-history pollution (merge commit + large diff)
    polluted = assess_pr_pseudo_refactor_signals(
        {
            "title": "fix: small adjustment",
            "changedFiles": 30,
            "additions": 1200,
            "deletions": 500,
            "commits": [
                {"oid": "1" * 40, "messageHeadline": "feat: initial"},
                {"oid": "2" * 40, "messageHeadline": "Merge branch 'main' into codex/x"},
            ],
        }
    )
    assert polluted["status"] == "flagged"
    assert [s["id"] for s in polluted["signals"]] == ["branch_history_pollution_diff"]


def test_flagged_pseudo_refactor_blocks_blind_approve_and_requires_block_or_published_rebuttal():
    packet, result = _architecture_review("retain")
    # Flag the PR as an additive-only pseudo-refactor inside the packet item.
    packet["pull_requests"][0].update(
        title="refactor: unify old runtime path",
        key_files=[
            {"path": "loopx/core/new_layer.py", "additions": 260, "deletions": 0},
            {"path": "loopx/core/existing.py", "additions": 10, "deletions": 20},
        ],
    )
    checked = check_review_result(packet, result)
    assert f"{KEY}:pseudo_refactor_signal_unaddressed:additive_only_pseudo_refactor" in checked["approval_blockers"]
    assert "approval_contradicts_evidence" in checked["errors"]

    # not_applicable cannot bypass a flagged pseudo-refactor either.
    na_result = copy.deepcopy(result)
    na_result["evidence"]["change_proportionality"]["architecture_assessment"] = {
        "decision": "not_applicable",
        "reason": "Local change only.",
    }
    na_checked = check_review_result(packet, na_result)
    assert f"{KEY}:pseudo_refactor_not_applicable_blocked" in na_checked["approval_blockers"]

    # Blocking with simplify_now + REQUEST_CHANGES succeeds cleanly.
    block_result = copy.deepcopy(result)
    block_result["evidence"]["change_proportionality"]["architecture_assessment"]["decision"] = "simplify_now"
    block_result["verdict"] = "REQUEST_CHANGES"
    block_result["review_body"] = block_result["review_body"].replace(
        "English verdict: APPROVE", "English verdict: REQUEST_CHANGES"
    )
    assert check_review_result(packet, block_result)["ok"]

    # Private-only rebuttal fails publication check; publishing it in 改动思路 clears the gate.
    rebuttal = "旧入口保留由外部协议兼容期约束，非伪重构膨胀，下一步在 v1 下线。"
    result["evidence"]["change_proportionality"]["architecture_assessment"]["pseudo_refactor_rebuttal"] = rebuttal
    unpublished = check_review_result(packet, result)
    assert "review_body:architecture_not_published:pseudo_refactor_rebuttal" in unpublished["errors"]
    result["review_body"] = result["review_body"].replace("## 改动思路\n", f"## 改动思路\n\n{rebuttal}\n")
    assert check_review_result(packet, result)["approval_consistent"]


def test_pr_review_packet_surfaces_pseudo_refactor_signals_and_escalates_risk():
    from loopx.pr_review import build_pr_review_packet

    pr = {
        "number": 999,
        "title": "refactor: consolidate handler without deleting old path",
        "url": "https://github.com/example/repo/pull/999",
        "state": "OPEN",
        "isDraft": False,
        "headRefName": "codex/consolidate-handler",
        "headRefOid": "b" * 40,
        "baseRefName": "main",
        "baseRefOid": "c" * 40,
        "author": {"login": "tester"},
        "createdAt": "2026-12-08T00:00:00Z",
        "updatedAt": "2026-12-08T00:00:00Z",
        "changedFiles": 2,
        "additions": 240,
        "deletions": 10,
        "files": [
            {"path": "loopx/core/new_handler.py", "additions": 230, "deletions": 0},
            {"path": "loopx/core/old_handler.py", "additions": 10, "deletions": 10},
        ],
        "commits": [{"oid": "b" * 40, "messageHeadline": "refactor: consolidate handler"}],
        "reviews": [],
        "statusCheckRollup": [],
    }
    packet = build_pr_review_packet(
        pull_requests=[pr],
        repository="example/repo",
        limit=10,
        source="test",
        wait_for_ci=False,
    )
    row = packet["pull_requests"][0]
    assert row["pseudo_refactor_signals"]["status"] == "flagged"
    assert row["review_plan"]["applicability"]["pseudo_refactor_flagged"] is True
    assert row["main_regression_analysis"]["risk_level"] == "high"
    assert any("additive_only_pseudo_refactor" in note for note in row["risk_notes"])


def test_display_window_order_never_reverses_full_diff_pseudo_refactor_verdict():
    from loopx.capabilities.pr_review_queue.architecture_assessment import (
        assess_pr_pseudo_refactor_signals,
    )
    from loopx.pr_review import build_pr_review_packet

    retired_file = {
        "path": "loopx/core/retired_legacy.py",
        "changeType": "DELETED",
        "additions": 0,
        "deletions": 450,
    }
    other_files = [
        {
            "path": "loopx/core/new_owner.py",
            "changeType": "ADDED",
            "additions": 300,
            "deletions": 0,
        },
        *[
            {
                "path": f"loopx/core/caller_{idx}.py",
                "changeType": "MODIFIED",
                "additions": 2,
                "deletions": 1,
            }
            for idx in range(9)
        ],
    ]

    for files in ([retired_file, *other_files], [*other_files, retired_file]):
        pr = {
            "number": 1001,
            "title": "refactor(core): retire legacy module into owner",
            "url": "https://github.com/example/repo/pull/1001",
            "state": "OPEN",
            "isDraft": False,
            "headRefName": "codex/retire-legacy",
            "headRefOid": "d" * 40,
            "baseRefName": "main",
            "baseRefOid": "e" * 40,
            "author": {"login": "tester"},
            "createdAt": "2026-12-08T00:00:00Z",
            "updatedAt": "2026-12-08T00:00:00Z",
            "changedFiles": len(files),
            "additions": sum(f["additions"] for f in files),
            "deletions": sum(f["deletions"] for f in files),
            "files": files,
            "commits": [{"oid": "d" * 40, "messageHeadline": "refactor(core): retire legacy module"}],
            "reviews": [],
            "statusCheckRollup": [],
        }
        packet = build_pr_review_packet(
            pull_requests=[pr],
            repository="example/repo",
            limit=10,
            source="test",
            wait_for_ci=False,
        )
        row = packet["pull_requests"][0]
        assert len(row["key_files"]) == 10
        assert row["pseudo_refactor_signals"]["status"] == "clear"
        assert row["pseudo_refactor_signals"]["coverage"] == "full"
        assert row["review_plan"]["applicability"]["pseudo_refactor_flagged"] is False

        review_packet, review_result = _architecture_review("retain")
        review_packet["pull_requests"][0].update(
            title=row["title"],
            scale=row["scale"],
            key_files=row["key_files"],
            pseudo_refactor_signals=row["pseudo_refactor_signals"],
        )
        checked = check_review_result(review_packet, review_result)
        assert checked["approval_consistent"] is True

    # Standalone truncated display sample without recorded full signals must not invent additive-only failure.
    partial = assess_pr_pseudo_refactor_signals(
        {
            "title": "refactor(core): retire legacy module",
            "scale": {"changed_files": 11, "additions": 318, "deletions": 459},
            "key_files": other_files,
        }
    )
    assert partial["coverage"] == "partial"
    assert partial["status"] == "clear"


def test_real_git_diff_distinguishes_deletion_only_modified_from_retired_across_all_entrypoints(tmp_path):
    import subprocess
    from loopx.canary.maintainability_ratchet import diff_scoped_pseudo_refactor_violations
    from loopx.pr_review import build_pr_review_packet

    def _git(repo, *args):
        return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()

    def _init_repo(name):
        repo = tmp_path / name
        (repo / "loopx" / "core").mkdir(parents=True)
        (repo / "loopx" / "core" / "keep_a.py").write_text("a = 1\n", encoding="utf-8")
        (repo / "loopx" / "core" / "keep_b.py").write_text("b = 1\nc = 2\n", encoding="utf-8")
        _git(repo, "init", "-q")
        _git(repo, "config", "user.name", "Tester")
        _git(repo, "config", "user.email", "tester@example.test")
        _git(repo, "add", ".")
        _git(repo, "commit", "-q", "-m", "base")
        return repo, _git(repo, "rev-parse", "HEAD")

    def _make_pr(base_sha, head_sha, files, *, title="refactor(core): unify runtime flow"):
        return {
            "number": 1002,
            "title": title,
            "url": "https://github.com/example/repo/pull/1002",
            "state": "OPEN",
            "isDraft": False,
            "headRefName": "codex/unify-runtime",
            "headRefOid": head_sha,
            "baseRefName": "main",
            "baseRefOid": base_sha,
            "author": {"login": "tester"},
            "createdAt": "2026-12-08T00:00:00Z",
            "updatedAt": "2026-12-08T00:00:00Z",
            "changedFiles": len(files),
            "additions": sum(f["additions"] for f in files),
            "deletions": sum(f["deletions"] for f in files),
            "files": files,
            "commits": [{"oid": head_sha, "messageHeadline": title}],
            "reviews": [],
            "statusCheckRollup": [],
        }

    # Case 1 & 3a: Both files are MODIFIED in Git (+180 in keep_a.py, -1 line in keep_b.py still present).
    repo_mod, base_mod = _init_repo("deletion_only_modified")
    (repo_mod / "loopx" / "core" / "keep_a.py").write_text(
        "a = 1\n" + "\n".join(f"x_{i} = {i}" for i in range(180)) + "\n",
        encoding="utf-8",
    )
    (repo_mod / "loopx" / "core" / "keep_b.py").write_text("b = 1\n", encoding="utf-8")
    _git(repo_mod, "add", ".")
    _git(repo_mod, "commit", "-q", "-m", "refactor(core): unify runtime flow")
    head_mod = _git(repo_mod, "rev-parse", "HEAD")

    premerge_mod = diff_scoped_pseudo_refactor_violations(
        repo_mod,
        ["loopx/core/keep_a.py", "loopx/core/keep_b.py"],
        base_ref=base_mod,
    )
    assert [v["category"] for v in premerge_mod] == ["additive_only_pseudo_refactor"]

    for variant_files in (
        # Explicit MODIFIED on both files
        [
            {"path": "loopx/core/keep_a.py", "changeType": "MODIFIED", "additions": 180, "deletions": 0},
            {"path": "loopx/core/keep_b.py", "changeType": "MODIFIED", "additions": 0, "deletions": 1},
        ],
        # Missing changeType resolved via exact git base/head
        [
            {"path": "loopx/core/keep_a.py", "additions": 180, "deletions": 0},
            {"path": "loopx/core/keep_b.py", "additions": 0, "deletions": 1},
        ],
    ):
        packet = build_pr_review_packet(
            pull_requests=[_make_pr(base_mod, head_mod, variant_files)],
            repository="example/repo",
            limit=10,
            source="test",
            wait_for_ci=False,
            cwd=repo_mod,
        )
        row = packet["pull_requests"][0]
        assert row["pseudo_refactor_signals"]["status"] == "flagged"
        assert [s["id"] for s in row["pseudo_refactor_signals"]["signals"]] == ["additive_only_pseudo_refactor"]
        assert row["pseudo_refactor_signals"]["metrics"]["deleted_production_files"] == 0
        assert row["review_plan"]["applicability"]["pseudo_refactor_flagged"] is True

        review_packet, review_result = _architecture_review("retain")
        review_packet["pull_requests"][0].update(
            title=row["title"],
            scale=row["scale"],
            key_files=row["key_files"],
            pseudo_refactor_signals=row["pseudo_refactor_signals"],
        )
        checked = check_review_result(review_packet, review_result)
        assert f"{KEY}:pseudo_refactor_signal_unaddressed:additive_only_pseudo_refactor" in checked["approval_blockers"]
        assert checked["approval_consistent"] is False

    # Even without git commits available, missing changeType stays unknown (never falsely counts as deleted).
    packet_no_git = build_pr_review_packet(
        pull_requests=[
            _make_pr(
                "1" * 40,
                "2" * 40,
                [
                    {"path": "loopx/core/keep_a.py", "additions": 180, "deletions": 0},
                    {"path": "loopx/core/keep_b.py", "additions": 0, "deletions": 1},
                ],
            )
        ],
        repository="example/repo",
        limit=10,
        source="test",
        wait_for_ci=False,
        cwd=repo_mod,
    )
    assert packet_no_git["pull_requests"][0]["pseudo_refactor_signals"]["status"] == "flagged"
    assert packet_no_git["pull_requests"][0]["pseudo_refactor_signals"]["metrics"]["deleted_production_files"] == 0

    # Case 2 & 3b: Real file retirement (keep_b.py actually DELETED in Git).
    repo_del, base_del = _init_repo("real_delete")
    (repo_del / "loopx" / "core" / "keep_a.py").write_text(
        "a = 1\n" + "\n".join(f"x_{i} = {i}" for i in range(180)) + "\n",
        encoding="utf-8",
    )
    (repo_del / "loopx" / "core" / "keep_b.py").unlink()
    _git(repo_del, "add", "-A")
    _git(repo_del, "commit", "-q", "-m", "refactor(core): retire keep_b")
    head_del = _git(repo_del, "rev-parse", "HEAD")

    assert (
        diff_scoped_pseudo_refactor_violations(
            repo_del,
            ["loopx/core/keep_a.py", "loopx/core/keep_b.py"],
            base_ref=base_del,
        )
        == []
    )

    for variant_files in (
        # Explicit DELETED
        [
            {"path": "loopx/core/keep_a.py", "changeType": "MODIFIED", "additions": 180, "deletions": 0},
            {"path": "loopx/core/keep_b.py", "changeType": "DELETED", "additions": 0, "deletions": 2},
        ],
        # Missing changeType resolved via exact git base/head
        [
            {"path": "loopx/core/keep_a.py", "additions": 180, "deletions": 0},
            {"path": "loopx/core/keep_b.py", "additions": 0, "deletions": 2},
        ],
    ):
        packet = build_pr_review_packet(
            pull_requests=[_make_pr(base_del, head_del, variant_files, title="refactor(core): retire keep_b")],
            repository="example/repo",
            limit=10,
            source="test",
            wait_for_ci=False,
            cwd=repo_del,
        )
        row = packet["pull_requests"][0]
        assert row["pseudo_refactor_signals"]["status"] == "clear"
        assert row["pseudo_refactor_signals"]["metrics"]["deleted_production_files"] == 1
        assert row["review_plan"]["applicability"]["pseudo_refactor_flagged"] is False

        review_packet, review_result = _architecture_review("retain")
        review_packet["pull_requests"][0].update(
            title=row["title"],
            scale=row["scale"],
            key_files=row["key_files"],
            pseudo_refactor_signals=row["pseudo_refactor_signals"],
        )
        assert check_review_result(review_packet, review_result)["approval_consistent"] is True
