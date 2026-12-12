from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

from loopx.canary.maintainability_ratchet import (
    MODULE_LINE_LIMIT,
    MODULE_METRIC_BASELINE_SCHEMA_VERSION,
    build_control_plane_maintainability_report,
    collect_dependency_debt,
    collect_module_metric_findings,
    collect_oversized_decision_functions,
    diff_scoped_module_ceiling_violations,
    diff_scoped_pseudo_refactor_violations,
    evaluate_maintainability_findings,
    module_metric_baseline,
    module_metrics,
    render_control_plane_maintainability_report,
)


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


def test_current_repository_debt_is_reviewed_without_line_count_pins() -> None:
    report = build_control_plane_maintainability_report(REPOSITORY_ROOT)

    assert report["ok"] is True, render_control_plane_maintainability_report(report)
    assert report["policy"]["freezes_exact_line_counts"] is False
    assert "coarse 2000-line default hotspot limit" in report["policy"][
        "repository_scope_decision"
    ]
    assert report["unreviewed_count"] == 0
    assert report["stale_exception_count"] == 0
    assert report["category_counts"] == {"compatibility_facade": 2}
    assert report["category_counts"].get("oversized_decision_function", 0) == 0
    assert report["reviewed_exception_count"] == report["finding_count"]
    # One scan of the immutable checkout owns both debt and metric assertions.
    # Mutated temporary repositories below must still be evaluated afresh.
    assert report["policy"]["module_line_limit"] == 2000
    assert report["policy"]["module_any_limit"] == 300
    assert report["policy"]["module_dict_any_limit"] == 300
    assert report["category_counts"].get("module_metric_budget", 0) == 0

    baseline = module_metric_baseline(
        REPOSITORY_ROOT / "loopx" / "canary" / "module_metric_baseline.json"
    )
    assert "lines" not in baseline["loopx/canary/planner.py"]
    assert baseline["loopx/heartbeat_prompt.py"]["lines"] == 1199
    for relative_path, ceilings in baseline.items():
        if ceilings.get("lines", MODULE_LINE_LIMIT) > MODULE_LINE_LIMIT:
            assert module_metrics(REPOSITORY_ROOT / relative_path)["lines"] > (
                MODULE_LINE_LIMIT
            )


def test_module_metric_baseline_rejects_stale_runtime_defaults(tmp_path: Path) -> None:
    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text(
        json.dumps(
            {
                "schema_version": MODULE_METRIC_BASELINE_SCHEMA_VERSION,
                "default_limits": {
                    "lines": 1500,
                    "any_count": 300,
                    "dict_any_count": 300,
                },
                "module_metric_ceilings": {},
            }
        ),
        encoding="utf-8",
    )

    try:
        module_metric_baseline(baseline_path)
    except ValueError as error:
        assert "default_limits must match runtime defaults" in str(error)
    else:
        raise AssertionError("stale default_limits must be rejected")


def test_module_metric_ratchet_detects_new_oversized_module(tmp_path: Path) -> None:
    module_path = tmp_path / "loopx" / "sample.py"
    module_path.parent.mkdir(parents=True)
    module_path.write_text(
        "\n".join(["# padding"] * 2000),
        encoding="utf-8",
    )
    tracked_paths = {module_path}

    assert collect_module_metric_findings(
        tmp_path,
        tracked_paths=tracked_paths,
    ) == []

    module_path.write_text(
        "\n".join(["# padding"] * 2001),
        encoding="utf-8",
    )

    findings = collect_module_metric_findings(
        tmp_path,
        tracked_paths=tracked_paths,
    )

    assert len(findings) == 1
    assert findings[0]["category"] == "module_metric_budget"
    assert findings[0]["path"] == "loopx/sample.py"
    assert findings[0]["metrics"]["lines"] == 2001
    assert findings[0]["regressions"] == {"lines": 2001}


def test_module_metric_ratchet_rejects_growth_above_checked_in_baseline(
    tmp_path: Path,
) -> None:
    module_path = tmp_path / "loopx" / "sample.py"
    module_path.parent.mkdir(parents=True)
    module_path.write_text(
        "from typing import Any\n"
        "value: dict[str, Any] = {}\n"
        "extra = 'padding'\n",
        encoding="utf-8",
    )
    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text(
        (
            '{"schema_version": "'
            + MODULE_METRIC_BASELINE_SCHEMA_VERSION
            + '", "default_limits": {"lines": 2000, "any_count": 300, '
            '"dict_any_count": 300}, "module_metric_ceilings": {'
            '"loopx/sample.py": {"lines": 2, "any_count": 1, "dict_any_count": 1}}}'
        ),
        encoding="utf-8",
    )

    findings = collect_module_metric_findings(
        tmp_path,
        tracked_paths={module_path},
        baseline_path=baseline_path,
    )

    assert len(findings) == 1
    assert findings[0]["regressions"] == {"lines": 3}
    assert module_metrics(module_path)["any_count"] == 1
    assert module_metrics(module_path)["dict_any_count"] == 1


def test_module_metrics_counts_real_dict_str_any_forms_and_ignores_non_matches(
    tmp_path: Path,
) -> None:
    module_path = tmp_path / "loopx" / "sample.py"
    module_path.parent.mkdir(parents=True)
    module_path.write_text(
        "from __future__ import annotations\n"
        "import typing\n"
        "from typing import Any, Dict\n"
        "a: dict[str, Any] = {}\n"
        "b: Dict[str, Any] = {}\n"
        "c: typing.Dict[str, typing.Any] = {}\n"
        "d: dict['str', Any] = {}\n"
        "e: dict[str, str] = {}\n"
        "f: dict[int, Any] = {}\n"
        "g: dict[str, object] = {}\n"
        "h: list[Any] = []\n"
        "lookup = e['str', g]\n",
        encoding="utf-8",
    )

    metrics = module_metrics(module_path)
    assert metrics["dict_any_count"] == 4
    assert metrics["any_count"] == 6


def test_module_metric_ratchet_catches_dict_str_any_regression_against_baseline(
    tmp_path: Path,
) -> None:
    module_path = tmp_path / "loopx" / "sample.py"
    module_path.parent.mkdir(parents=True)
    module_path.write_text(
        "from typing import Any\n"
        "payload: dict[str, Any] = {}\n",
        encoding="utf-8",
    )
    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text(
        json.dumps(
            {
                "schema_version": MODULE_METRIC_BASELINE_SCHEMA_VERSION,
                "default_limits": {
                    "lines": 2000,
                    "any_count": 300,
                    "dict_any_count": 300,
                },
                "module_metric_ceilings": {
                    "loopx/sample.py": {
                        "lines": 50,
                        "any_count": 5,
                        "dict_any_count": 0,
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    findings = collect_module_metric_findings(
        tmp_path,
        tracked_paths={module_path},
        baseline_path=baseline_path,
    )
    assert len(findings) == 1
    assert findings[0]["regressions"] == {"dict_any_count": 1}


def test_module_metric_debt_names_the_reviewed_ledger_to_refresh(
    tmp_path: Path,
) -> None:
    """Module metric growth is settled in the checked-in ledger, not by exception."""

    module_path = tmp_path / "loopx" / "sample.py"
    module_path.parent.mkdir(parents=True)
    module_path.write_text("\n".join(["# padding"] * 2001), encoding="utf-8")

    payload = evaluate_maintainability_findings(
        collect_module_metric_findings(tmp_path, tracked_paths={module_path}),
        reviewed_exceptions={},
    )
    rendered = render_control_plane_maintainability_report(
        {
            **payload,
            "policy": {
                "module_metric_baseline_path": "loopx/canary/module_metric_baseline.json"
            },
        }
    )

    assert payload["ok"] is False
    assert "module metric debt" in rendered
    assert "loopx/canary/module_metric_baseline.json" in rendered


def test_review_without_module_metric_debt_keeps_the_report_unchanged() -> None:
    finding = {
        "id": "compatibility_facade:loopx.sample",
        "category": "compatibility_facade",
        "path": "loopx/sample.py",
    }

    rendered = render_control_plane_maintainability_report(
        evaluate_maintainability_findings(
            [finding],
            reviewed_exceptions={
                finding["id"]: {
                    "reason": "A public compatibility window still exists.",
                    "retirement_plan": "Delete the edge after the window closes.",
                }
            },
        )
    )

    assert "module metric debt" not in rendered


def test_reviewed_exception_lifecycle_rejects_new_debt_and_stale_entries() -> None:
    finding = {
        "id": "dependency_debt:loopx.sample->loopx.presentation",
        "category": "dependency_debt",
        "path": "loopx/sample.py",
    }
    exception = {
        finding["id"]: {
            "reason": "A public compatibility window still exists.",
            "retirement_plan": "Delete the edge after the compatibility window closes.",
        }
    }

    unreviewed = evaluate_maintainability_findings(
        [finding],
        reviewed_exceptions={},
    )
    assert unreviewed["ok"] is False
    assert unreviewed["unreviewed_findings"] == [
        {**finding, "review_state": "unreviewed"}
    ]

    reviewed = evaluate_maintainability_findings(
        [finding],
        reviewed_exceptions=exception,
    )
    assert reviewed["ok"] is True
    assert reviewed["reviewed_exception_count"] == 1

    stale = evaluate_maintainability_findings(
        [],
        reviewed_exceptions=exception,
    )
    assert stale["ok"] is False
    assert stale["stale_exceptions"][0]["id"] == finding["id"]


def test_reviewed_metric_debt_rejects_growth_and_accepts_improvement() -> None:
    finding = {
        "id": "oversized_decision_function:loopx.sample:large",
        "category": "oversized_decision_function",
        "path": "loopx/sample.py",
        "metrics": {"statements": 100, "decision_points": 70},
    }
    exception = {
        finding["id"]: {
            "reason": "Existing debt predates the ratchet.",
            "retirement_plan": "Extract bounded policy helpers.",
            "metric_ceilings": {"statements": 100, "decision_points": 70},
        }
    }

    improved = evaluate_maintainability_findings(
        [{**finding, "metrics": {"statements": 90, "decision_points": 60}}],
        reviewed_exceptions=exception,
    )
    assert improved["ok"] is True
    assert improved["magnitude_regression_count"] == 0

    worsened = evaluate_maintainability_findings(
        [{**finding, "metrics": {"statements": 101, "decision_points": 70}}],
        reviewed_exceptions=exception,
    )
    assert worsened["ok"] is False
    assert worsened["magnitude_regressions"][0]["metric_regressions"] == [
        {"metric": "statements", "actual": 101, "ceiling": 100}
    ]

    missing_ceiling = evaluate_maintainability_findings(
        [finding],
        reviewed_exceptions={
            finding["id"]: {
                "reason": "Existing debt predates the ratchet.",
                "retirement_plan": "Extract bounded policy helpers.",
            }
        },
    )
    assert missing_ceiling["ok"] is False
    assert missing_ceiling["invalid_exceptions"] == [finding["id"]]


def test_dependency_ratchet_normalizes_equivalent_module_imports(
    tmp_path: Path,
) -> None:
    package_root = tmp_path / "loopx"
    control_plane = package_root / "control_plane"
    control_plane.mkdir(parents=True)
    (package_root / "presentation.py").write_text("", encoding="utf-8")
    (package_root / "cli_commands").mkdir()
    (package_root / "quota.py").write_text(
        "from loopx.control_plane.quota import build_quota\n",
        encoding="utf-8",
    )
    (package_root / "status.py").write_text("", encoding="utf-8")
    (control_plane / "sample.py").write_text(
        "from loopx import cli_commands, presentation\n",
        encoding="utf-8",
    )
    direct_consumer = package_root / "direct_consumer.py"
    direct_consumer.write_text("import loopx.quota as quota\n", encoding="utf-8")
    parent_consumer = package_root / "parent_consumer.py"
    parent_consumer.write_text("from loopx import quota\n", encoding="utf-8")
    tracked_paths = set(tmp_path.rglob("*.py"))

    findings = collect_dependency_debt(tmp_path, tracked_paths=tracked_paths)
    finding_ids = {finding["id"] for finding in findings}

    assert (
        "dependency_debt:loopx.control_plane.sample->loopx.cli_commands" in finding_ids
    )
    assert (
        "dependency_debt:loopx.control_plane.sample->loopx.presentation" in finding_ids
    )
    assert "dependency_debt:loopx.direct_consumer->loopx.quota:*" in finding_ids
    assert "dependency_debt:loopx.parent_consumer->loopx.quota:*" in finding_ids


def test_decision_ratchet_measures_function_ast_not_file_length(tmp_path: Path) -> None:
    control_plane = tmp_path / "loopx" / "control_plane"
    control_plane.mkdir(parents=True)
    (tmp_path / "loopx" / "quota.py").write_text("", encoding="utf-8")
    (tmp_path / "loopx" / "status.py").write_text("", encoding="utf-8")
    (control_plane / "large_file.py").write_text(
        "\n".join(["# padding"] * 500 + ["def small():", "    return 1", ""]),
        encoding="utf-8",
    )
    (control_plane / "decisions.py").write_text(
        "def oversized(value):\n"
        "    total = 0\n"
        "    if value > 0:\n"
        "        total += 1\n"
        "    if value > 1:\n"
        "        total += 1\n"
        "    if value > 2:\n"
        "        total += 1\n"
        "    if value > 3:\n"
        "        total += 1\n"
        "    return total\n",
        encoding="utf-8",
    )

    findings = collect_oversized_decision_functions(
        tmp_path,
        statement_limit=100,
        decision_point_limit=3,
    )

    assert [finding["symbol"] for finding in findings] == ["oversized"]
    assert findings[0]["metrics"]["decision_points"] == 4
    assert all(
        finding["path"] != "loopx/control_plane/large_file.py" for finding in findings
    )


def test_decision_ratchet_covers_quota_cli_orchestration(tmp_path: Path) -> None:
    package_root = tmp_path / "loopx"
    cli_commands = package_root / "cli_commands"
    cli_commands.mkdir(parents=True)
    (package_root / "quota.py").write_text("", encoding="utf-8")
    (package_root / "status.py").write_text("", encoding="utf-8")
    (cli_commands / "quota.py").write_text(
        "def handle_quota_command(value):\n"
        "    if value > 0:\n"
        "        return 'run'\n"
        "    if value < 0:\n"
        "        return 'skip'\n"
        "    return 'wait'\n",
        encoding="utf-8",
    )

    findings = collect_oversized_decision_functions(
        tmp_path,
        statement_limit=100,
        decision_point_limit=1,
    )

    assert findings == [
        {
            "id": (
                "oversized_decision_function:"
                "loopx.cli_commands.quota:handle_quota_command"
            ),
            "category": "oversized_decision_function",
            "path": "loopx/cli_commands/quota.py",
            "module": "loopx.cli_commands.quota",
            "symbol": "handle_quota_command",
            "line": 1,
            "metrics": {"statements": 5, "decision_points": 2},
            "thresholds": {
                "max_statements": 100,
                "max_decision_points": 1,
            },
        }
    ]


def _git(repo: Path, args: list[str]) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
        },
    )


def _write_baseline(repo: Path, ceilings: dict[str, dict[str, int]]) -> None:
    (repo / "loopx" / "canary" / "module_metric_baseline.json").write_text(
        json.dumps(
            {
                "schema_version": MODULE_METRIC_BASELINE_SCHEMA_VERSION,
                "default_limits": {"lines": 2000, "any_count": 300, "dict_any_count": 300},
                "module_metric_ceilings": ceilings,
            }
        ),
        encoding="utf-8",
    )


def test_module_ceiling_growth_must_settle_in_the_same_diff(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "loopx" / "canary").mkdir(parents=True)
    (repo / "loopx" / "grown.py").write_text("\n".join(["# x"] * 5) + "\n", encoding="utf-8")
    _write_baseline(
        repo,
        {"loopx/grown.py": {"lines": 10, "any_count": 0, "dict_any_count": 0}},
    )
    _git(repo, ["init", "-q"])
    _git(repo, ["add", "."])
    _git(repo, ["commit", "-q", "-m", "base"])

    # Grow past the inherited ceiling (10) without settling the ledger here.
    (repo / "loopx" / "grown.py").write_text("\n".join(["# x"] * 20) + "\n", encoding="utf-8")
    violations = diff_scoped_module_ceiling_violations(
        repo, ["loopx/grown.py"], base_ref="HEAD"
    )
    assert [item["path"] for item in violations] == ["loopx/grown.py"]
    assert violations[0]["base_lines"] == 5
    assert violations[0]["base_ceiling"] == 10
    assert violations[0]["head_lines"] == 20

    # Settling the ceiling in the same tree clears the violation.
    _write_baseline(
        repo,
        {"loopx/grown.py": {"lines": 20, "any_count": 0, "dict_any_count": 0}},
    )
    assert (
        diff_scoped_module_ceiling_violations(
            repo, ["loopx/grown.py"], base_ref="HEAD"
        )
        == []
    )


def test_module_ceiling_growth_below_ceiling_does_not_require_settlement(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    (repo / "loopx" / "canary").mkdir(parents=True)
    (repo / "loopx" / "grown.py").write_text("\n".join(["# x"] * 5) + "\n", encoding="utf-8")
    _write_baseline(
        repo,
        {"loopx/grown.py": {"lines": 100, "any_count": 0, "dict_any_count": 0}},
    )
    _git(repo, ["init", "-q"])
    _git(repo, ["add", "."])
    _git(repo, ["commit", "-q", "-m", "base"])

    # Growth that stays under the inherited ceiling needs no ledger change.
    (repo / "loopx" / "grown.py").write_text("\n".join(["# x"] * 50) + "\n", encoding="utf-8")
    assert (
        diff_scoped_module_ceiling_violations(
            repo, ["loopx/grown.py"], base_ref="HEAD"
        )
        == []
    )


def test_module_ceiling_colocation_ignores_non_python_and_deleted_files(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    (repo / "loopx" / "canary").mkdir(parents=True)
    _write_baseline(repo, {})
    _git(repo, ["init", "-q"])
    _git(repo, ["add", "."])
    _git(repo, ["commit", "-q", "-m", "base"])

    assert (
        diff_scoped_module_ceiling_violations(
            repo,
            ["loopx/README.md", "loopx/removed.py", "docs/notes.py"],
            base_ref="HEAD",
        )
        == []
    )


def test_pseudo_refactor_guardrail_catches_ast_mixin_glue_split_and_allows_real_shrink(
    tmp_path: Path,
) -> None:
    from loopx.canary.premerge import _pseudo_refactor_guardrail_check

    repo = tmp_path / "repo"
    (repo / "loopx" / "pkg").mkdir(parents=True)
    (repo / "loopx" / "pkg" / "engine.py").write_text(
        "\n".join([f"x_{i} = {i}" for i in range(120)]) + "\n",
        encoding="utf-8",
    )
    _git(repo, ["init", "-q"])
    _git(repo, ["add", "."])
    _git(repo, ["commit", "-q", "-m", "base"])

    # Carve out an AST *Mixin class in a new sibling while net-increasing package lines (+30 glue).
    (repo / "loopx" / "pkg" / "engine.py").write_text(
        "\n".join([f"x_{i} = {i}" for i in range(60)]) + "\n",
        encoding="utf-8",
    )
    (repo / "loopx" / "pkg" / "extra.py").write_text(
        "class EngineExtraMixin:\n" + "\n".join([f"    y_{i} = {i}" for i in range(89)]) + "\n",
        encoding="utf-8",
    )
    violations = diff_scoped_pseudo_refactor_violations(
        repo,
        ["loopx/pkg/engine.py", "loopx/pkg/extra.py"],
        base_ref="HEAD",
    )
    assert len(violations) == 1
    assert violations[0]["category"] == "mechanical_mixin_glue_split"
    assert violations[0]["net_glue_lines"] == 30

    check = _pseudo_refactor_guardrail_check(
        changed_files=["loopx/pkg/engine.py", "loopx/pkg/extra.py"],
        base_ref="HEAD",
        execute=True,
        repo_root=repo,
    )
    assert check is not None and check["ok"] is False
    assert "mechanical Mixin/helper split" in check["detail"][0]

    # Genuine shrink (total lines drop from 120 -> 100) clears the guardrail.
    (repo / "loopx" / "pkg" / "extra.py").write_text(
        "class EngineExtraMixin:\n" + "\n".join([f"    y_{i} = {i}" for i in range(39)]) + "\n",
        encoding="utf-8",
    )
    assert (
        diff_scoped_pseudo_refactor_violations(
            repo,
            ["loopx/pkg/engine.py", "loopx/pkg/extra.py"],
            base_ref="HEAD",
        )
        == []
    )


def test_pseudo_refactor_guardrail_catches_additive_only_refactor_and_branch_merge_pollution(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    (repo / "loopx" / "core").mkdir(parents=True)
    (repo / "loopx" / "core" / "existing.py").write_text("a = 1\n", encoding="utf-8")
    _git(repo, ["init", "-q"])
    _git(repo, ["add", "."])
    _git(repo, ["commit", "-q", "-m", "base"])
    base_sha = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
    ).strip()

    # Additive-only refactor commit: claims refactor/unify, 0 deleted files, +180 production lines.
    (repo / "loopx" / "core" / "wrapper.py").write_text(
        "\n".join([f"line_{i} = {i}" for i in range(180)]) + "\n",
        encoding="utf-8",
    )
    _git(repo, ["add", "."])
    _git(repo, ["commit", "-q", "-m", "refactor: unify core wrapper"])

    violations = diff_scoped_pseudo_refactor_violations(
        repo, ["loopx/core/wrapper.py"], base_ref=base_sha
    )
    assert [v["category"] for v in violations] == ["additive_only_pseudo_refactor"]

    # Deleting the old module turns it into genuine retirement and clears additive-only flag.
    (repo / "loopx" / "core" / "existing.py").unlink()
    _git(repo, ["add", "-A"])
    _git(repo, ["commit", "-q", "-m", "refactor: retire existing module"])
    assert (
        diff_scoped_pseudo_refactor_violations(
            repo, ["loopx/core/wrapper.py", "loopx/core/existing.py"], base_ref=base_sha
        )
        == []
    )

    # Merge commit + >= 25 changed files triggers branch_history_pollution.
    _git(repo, ["checkout", "-q", "-b", "side", base_sha])
    for i in range(25):
        (repo / "loopx" / "core" / f"f_{i}.py").write_text("v = 1\n", encoding="utf-8")
    _git(repo, ["add", "."])
    _git(repo, ["commit", "-q", "-m", "side changes"])
    _git(repo, ["checkout", "-q", "-"])
    _git(repo, ["merge", "--no-ff", "-q", "side", "-m", "Merge branch 'side'"])

    polluted = diff_scoped_pseudo_refactor_violations(
        repo,
        [f"loopx/core/f_{i}.py" for i in range(25)],
        base_ref=base_sha,
    )
    assert any(v["category"] == "branch_history_pollution" for v in polluted)


def test_pseudo_refactor_guardrail_allows_feat_commit_describing_refactor_rules_and_flags_deletion_only_mod(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    (repo / "loopx" / "core").mkdir(parents=True)
    (repo / "loopx" / "core" / "a.py").write_text("a = 1\n", encoding="utf-8")
    (repo / "loopx" / "core" / "b.py").write_text("b = 1\nc = 2\n", encoding="utf-8")
    _git(repo, ["init", "-q"])
    _git(repo, ["add", "."])
    _git(repo, ["commit", "-q", "-m", "base"])
    base_sha = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
    ).strip()

    # Ordinary feat(...) commit whose title mentions anti-pseudo-refactor / refactor rules must pass.
    (repo / "loopx" / "core" / "a.py").write_text(
        "a = 1\n" + "\n".join(f"rule_{i} = {i}" for i in range(220)) + "\n",
        encoding="utf-8",
    )
    (repo / "loopx" / "core" / "b.py").write_text("b = 1\n", encoding="utf-8")
    _git(repo, ["add", "."])
    _git(
        repo,
        [
            "commit",
            "-q",
            "-m",
            "feat(pr-review,canary): codify anti-pseudo-refactor guardrails for additive inflation",
        ],
    )
    assert (
        diff_scoped_pseudo_refactor_violations(
            repo, ["loopx/core/a.py", "loopx/core/b.py"], base_ref=base_sha
        )
        == []
    )
    # Explicit refactor_intent=True still blocks the same +220/-1 deletion-only MODIFIED diff.
    flagged_explicit = diff_scoped_pseudo_refactor_violations(
        repo,
        ["loopx/core/a.py", "loopx/core/b.py"],
        base_ref=base_sha,
        refactor_intent=True,
    )
    assert [v["category"] for v in flagged_explicit] == ["additive_only_pseudo_refactor"]

    # Amending commit subject to refactor(...) with deletion-only MODIFIED file triggers the guardrail.
    _git(repo, ["commit", "--amend", "-q", "-m", "refactor(core): unify runtime flow"])
    flagged_refactor = diff_scoped_pseudo_refactor_violations(
        repo, ["loopx/core/a.py", "loopx/core/b.py"], base_ref=base_sha
    )
    assert [v["category"] for v in flagged_refactor] == ["additive_only_pseudo_refactor"]
