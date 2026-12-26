from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

from loopx.canary.maintainability_ratchet import (
    MODULE_LINE_LIMIT,
    MODULE_METRIC_BASELINE_SCHEMA_VERSION,
    REVIEWED_MAINTAINABILITY_EXCEPTIONS,
    build_control_plane_maintainability_report,
    collect_dependency_debt,
    collect_module_metric_findings,
    collect_oversized_decision_functions,
    collect_ratchet_slack,
    diff_scoped_module_ceiling_violations,
    evaluate_maintainability_findings,
    module_metric_baseline,
    module_metrics,
    render_control_plane_maintainability_report,
    tracked_control_plane_typescript_paths,
    tracked_python_paths,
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
    assert baseline["loopx/heartbeat_prompt.py"]["lines"] <= 175
    assert (
        REVIEWED_MAINTAINABILITY_EXCEPTIONS["compatibility_facade:loopx.quota"][
            "metric_ceilings"
        ]["package_reexport_count"]
        <= 47
    )
    assert (
        REVIEWED_MAINTAINABILITY_EXCEPTIONS["compatibility_facade:loopx.quota"][
            "metric_ceilings"
        ]["source_module_count"]
        <= 19
    )
    assert (
        REVIEWED_MAINTAINABILITY_EXCEPTIONS["compatibility_facade:loopx.status"][
            "metric_ceilings"
        ]["package_reexport_count"]
        <= 100
    )
    assert (
        REVIEWED_MAINTAINABILITY_EXCEPTIONS["compatibility_facade:loopx.status"][
            "metric_ceilings"
        ]["source_module_count"]
        <= 46
    )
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


def test_iter_import_nodes_covers_every_statement_container_and_nested_imports() -> None:
    import ast
    import tempfile
    from loopx.canary.maintainability_ratchet import _iter_import_nodes, resolved_imports

    suite_fields = {"body", "orelse", "finalbody", "handlers", "cases"}
    stmt_types = {ast.stmt}
    queue = [ast.stmt]
    while queue:
        cls = queue.pop()
        for sub in cls.__subclasses__():
            if sub not in stmt_types:
                stmt_types.add(sub)
                queue.append(sub)
    expected_containers = {
        ast.Module,
        ast.If,
        ast.For,
        ast.AsyncFor,
        ast.While,
        ast.FunctionDef,
        ast.AsyncFunctionDef,
        ast.ClassDef,
        ast.With,
        ast.AsyncWith,
        ast.Try,
        ast.TryStar,
        ast.Match,
        ast.Import,
        ast.ImportFrom,
    }
    for cls in stmt_types:
        if suite_fields & set(getattr(cls, "_fields", ())):
            assert cls in expected_containers, f"unhandled stmt container: {cls.__name__}"

    sample = """
import mod_top
if cond:
    import mod_if
else:
    from mod_else import sub_else
for x in items:
    import mod_for
else:
    import mod_for_else
async def f():
    async for y in aitems:
        import mod_afor
    else:
        import mod_afor_else
    async with ctx():
        import mod_awith
while cond:
    import mod_while
else:
    import mod_while_else
with ctx():
    import mod_with
class C:
    import mod_class
    def m(self):
        import mod_method
try:
    import mod_try
except Exception:
    import mod_except
else:
    import mod_try_else
finally:
    import mod_finally
try:
    import mod_trystar
except* ValueError:
    import mod_exceptstar
match val:
    case 1:
        import mod_match
"""
    tree = ast.parse(sample)
    expected = {id(node) for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))}
    actual = {id(node) for node in _iter_import_nodes(tree)}
    assert actual == expected
    with tempfile.TemporaryDirectory() as tmp:
        pkg = Path(tmp) / "loopx"
        pkg.mkdir()
        target = pkg / "sample.py"
        target.write_text(sample, encoding="utf-8")
        assert "mod_exceptstar" in resolved_imports(target, package_root=pkg)
        assert "mod_match" in resolved_imports(target, package_root=pkg)


def test_module_metrics_fast_paths_match_ast_walk_and_syntax_errors(tmp_path: Path) -> None:
    cases = {
        "no_any_ascii.py": "def add(x: int, y: int) -> int:\n    return x + y\n",
        "comment_only.py": "# Any dict[str, Any]\nx = 'dict[\"str\", Any]'\n",
        "str_any_and_quoted_key.py": (
            "import typing\n"
            "from typing import Any\n"
            "a: Any = None\n"
            "b: dict[str, Any] = {}\n"
            "c: dict['str', Any] = {}\n"
            "d: typing.Dict[str, typing.Any] = {}\n"
        ),
        "unicode_nfkc_any.py": (
            "from typing import Any as RealAny\n"
            "x: \U0001d400ny = 1\n"
        ),
        "syntax_err.py": "def broken(:\n    pass\n",
    }
    for name, content in cases.items():
        path = tmp_path / name
        path.write_text(content, encoding="utf-8")

    assert module_metrics(tmp_path / "no_any_ascii.py") == {
        "lines": 2, "any_count": 0, "dict_any_count": 0,
    }
    assert module_metrics(tmp_path / "comment_only.py") == {
        "lines": 2, "any_count": 0, "dict_any_count": 0,
    }
    assert module_metrics(tmp_path / "str_any_and_quoted_key.py") == {
        "lines": 6, "any_count": 4, "dict_any_count": 3,
    }
    assert module_metrics(tmp_path / "unicode_nfkc_any.py") == {
        "lines": 2, "any_count": 1, "dict_any_count": 0,
    }
    assert module_metrics(tmp_path / "syntax_err.py") == {
        "lines": 2, "any_count": 0, "dict_any_count": 0,
    }


def test_build_report_reflects_mutations_across_calls_without_stale_cache(tmp_path: Path) -> None:
    package_root = tmp_path / "loopx"
    control_plane = package_root / "control_plane"
    control_plane.mkdir(parents=True)
    (package_root / "__init__.py").write_text("", encoding="utf-8")
    (control_plane / "__init__.py").write_text("", encoding="utf-8")
    (package_root / "quota.py").write_text("", encoding="utf-8")
    (package_root / "status.py").write_text("", encoding="utf-8")
    (package_root / "presentation.py").write_text("", encoding="utf-8")
    sample = control_plane / "sample.py"
    sample.write_text("x = 1\n", encoding="utf-8")
    _git(tmp_path, ["init", "-q"])
    _git(tmp_path, ["add", "."])
    _git(tmp_path, ["commit", "-q", "-m", "base"])

    clean_report = build_control_plane_maintainability_report(tmp_path, reviewed_exceptions={})
    assert clean_report["ok"] is True

    sample.write_text("from loopx import presentation\n", encoding="utf-8")
    dirty_report = build_control_plane_maintainability_report(tmp_path, reviewed_exceptions={})
    assert dirty_report["ok"] is False
    assert any(
        f["id"] == "dependency_debt:loopx.control_plane.sample->loopx.presentation"
        for f in dirty_report["unreviewed_findings"]
    )


def test_syntax_error_still_raises_in_scan_cached_debt_while_metrics_stay_tolerant(tmp_path: Path) -> None:
    import pytest
    from loopx.canary.maintainability_ratchet import _resolved_from_imports, resolved_imports

    pkg = tmp_path / "loopx"
    (pkg / "control_plane").mkdir(parents=True)
    (pkg / "quota.py").write_text("", encoding="utf-8")
    (pkg / "status.py").write_text("", encoding="utf-8")
    bad = pkg / "control_plane" / "broken.py"
    bad.write_text("def broken(:\n    pass\n", encoding="utf-8")
    _git(tmp_path, ["init", "-q"])
    _git(tmp_path, ["add", "."])
    _git(tmp_path, ["commit", "-q", "-m", "base"])

    assert module_metrics(bad) == {"lines": 2, "any_count": 0, "dict_any_count": 0}
    with pytest.raises(SyntaxError):
        resolved_imports(bad, package_root=pkg)
    with pytest.raises(SyntaxError):
        _resolved_from_imports(bad, package_root=pkg)
    with pytest.raises(SyntaxError):
        build_control_plane_maintainability_report(tmp_path)


def test_symlinked_directory_does_not_admit_untracked_source_while_file_symlink_still_scans(
    tmp_path: Path,
) -> None:
    import os
    import shutil
    import pytest

    if os.name == "nt":
        pytest.skip("POSIX symlink directory semantics")

    repo = tmp_path / "repo"
    package_root = repo / "loopx"
    tracked_subdir = package_root / "control_plane" / "subpkg"
    tracked_subdir.mkdir(parents=True)
    (package_root / "__init__.py").write_text("", encoding="utf-8")
    (package_root / "control_plane" / "__init__.py").write_text("", encoding="utf-8")
    (tracked_subdir / "__init__.py").write_text("", encoding="utf-8")
    (package_root / "quota.py").write_text("", encoding="utf-8")
    (package_root / "status.py").write_text("", encoding="utf-8")
    (package_root / "presentation.py").write_text("", encoding="utf-8")
    (tracked_subdir / "clean_mod.py").write_text("VALUE = 1\n", encoding="utf-8")
    (package_root / "control_plane" / "nested_violation.py").write_text(
        "VALUE = 1\n", encoding="utf-8"
    )
    (package_root / "control_plane" / "file_link.py").write_text(
        "VALUE = 1\n", encoding="utf-8"
    )
    _git(repo, ["init", "-q"])
    _git(repo, ["add", "."])
    _git(repo, ["commit", "-q", "-m", "base"])

    # Baseline clean check passes.
    baseline = build_control_plane_maintainability_report(repo, reviewed_exceptions={})
    assert baseline["ok"] is True

    # Replace the tracked subdirectory with a symlink pointing to an untracked
    # directory containing a forbidden outward dependency. Matching Path.rglob,
    # directory symlinks must not be traversed so untracked source cannot create
    # dependency debt under the tracked module name.
    untracked_dir = repo / "untracked_target"
    untracked_dir.mkdir()
    (untracked_dir / "__init__.py").write_text("", encoding="utf-8")
    (untracked_dir / "clean_mod.py").write_text(
        "from loopx import presentation\n", encoding="utf-8"
    )
    shutil.rmtree(tracked_subdir)
    tracked_subdir.symlink_to(untracked_dir, target_is_directory=True)

    symlink_dir_report = build_control_plane_maintainability_report(
        repo, reviewed_exceptions={}
    )
    assert symlink_dir_report["ok"] is True
    assert symlink_dir_report["unreviewed_findings"] == []

    # Ordinary nested imports in a real directory are still caught.
    (package_root / "control_plane" / "nested_violation.py").write_text(
        "def f(flag: bool) -> None:\n    if flag:\n        from loopx import presentation\n",
        encoding="utf-8",
    )
    nested_report = build_control_plane_maintainability_report(
        repo, reviewed_exceptions={}
    )
    assert nested_report["ok"] is False
    assert {
        finding["id"] for finding in nested_report["unreviewed_findings"]
    } == {"dependency_debt:loopx.control_plane.nested_violation->loopx.presentation"}
    (package_root / "control_plane" / "nested_violation.py").write_text(
        "VALUE = 1\n", encoding="utf-8"
    )

    # File-level symlinks directly inside a real directory remain scanned (matching rglob).
    untracked_file = repo / "untracked_file.py"
    untracked_file.write_text("from loopx import presentation\n", encoding="utf-8")
    file_link = package_root / "control_plane" / "file_link.py"
    file_link.unlink()
    file_link.symlink_to(untracked_file)
    file_link_report = build_control_plane_maintainability_report(
        repo, reviewed_exceptions={}
    )
    assert file_link_report["ok"] is False
    assert {
        finding["id"] for finding in file_link_report["unreviewed_findings"]
    } == {"dependency_debt:loopx.control_plane.file_link->loopx.presentation"}


def test_build_report_parses_each_module_including_status_at_most_once(
    tmp_path: Path, monkeypatch: object
) -> None:
    import ast
    from collections import Counter

    pkg = tmp_path / "loopx"
    (pkg / "control_plane").mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "control_plane" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "quota.py").write_text("from . import control_plane\n", encoding="utf-8")
    (pkg / "status.py").write_text("from . import control_plane\n", encoding="utf-8")
    (pkg / "control_plane" / "mod.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(tmp_path, ["init", "-q"])
    _git(tmp_path, ["add", "."])
    _git(tmp_path, ["commit", "-q", "-m", "base"])

    counts: Counter[str] = Counter()
    real_parse = ast.parse

    def counting_parse(source: str, filename: str = "<unknown>", *args: object, **kwargs: object) -> ast.Module:
        counts[filename] += 1
        return real_parse(source, filename=filename, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(ast, "parse", counting_parse)  # type: ignore[attr-defined]
    report = build_control_plane_maintainability_report(tmp_path, reviewed_exceptions={})
    assert report["ok"] is True
    assert counts[str(pkg / "status.py")] == 1
    assert all(count <= 1 for count in counts.values())


def test_collect_ratchet_slack_reports_stale_line_and_facade_ceilings(
    tmp_path: Path,
) -> None:
    import pytest

    repo = tmp_path / "repo"
    pkg = repo / "loopx"
    (pkg / "canary").mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "shrunk.py").write_text("\n".join(["x = 1"] * 40) + "\n", encoding="utf-8")
    (pkg / "tight.py").write_text("\n".join(["x = 1"] * 40) + "\n", encoding="utf-8")
    (pkg / "type_only.py").write_text("x = 1\n", encoding="utf-8")
    (pkg / "quota.py").write_text(
        "from loopx.shrunk import x\n",
        encoding="utf-8",
    )
    (pkg / "status.py").write_text(
        "from loopx.shrunk import x\nfrom loopx.tight import x as y\n",
        encoding="utf-8",
    )
    _write_baseline(
        repo,
        {
            "loopx/shrunk.py": {"lines": 200, "any_count": 0, "dict_any_count": 0},
            "loopx/tight.py": {"lines": 55, "any_count": 0, "dict_any_count": 0},
            "loopx/type_only.py": {"any_count": 0, "dict_any_count": 0},
            "loopx/missing.py": {"lines": 500, "any_count": 0, "dict_any_count": 0},
        },
    )
    baseline_path = repo / "loopx" / "canary" / "module_metric_baseline.json"
    exceptions = {
        "compatibility_facade:loopx.quota": {
            "reason": "test facade",
            "retirement_plan": "shrink",
            "metric_ceilings": {"package_reexport_count": 5, "source_module_count": 1},
        },
        "compatibility_facade:loopx.status": {
            "reason": "test facade",
            "retirement_plan": "shrink",
            "metric_ceilings": {"package_reexport_count": 2, "source_module_count": 2},
        },
    }

    slack = collect_ratchet_slack(
        repo,
        min_line_slack=100,
        baseline_path=baseline_path,
        reviewed_exceptions=exceptions,
    )
    assert slack == [
        {
            "category": "module_metric_baseline_slack",
            "path": "loopx/shrunk.py",
            "metric": "lines",
            "actual": 40,
            "ceiling": 200,
            "slack": 160,
        },
        {
            "category": "reviewed_exception_slack",
            "id": "compatibility_facade:loopx.quota",
            "path": "loopx/quota.py",
            "metric": "package_reexport_count",
            "actual": 1,
            "ceiling": 5,
            "slack": 4,
        },
    ]

    with pytest.raises(ValueError, match="min_line_slack"):
        collect_ratchet_slack(repo, min_line_slack=0, baseline_path=baseline_path)


def test_tracked_control_plane_typescript_paths_excludes_generated_and_outside(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    control_plane = repo / "loopx" / "control_plane"
    nested = control_plane / "sub"
    workbench = repo / "loopx" / "workbench"
    nested.mkdir(parents=True)
    workbench.mkdir(parents=True)

    root_ts = control_plane / "root.ts"
    nested_ts = nested / "nested.ts"
    generated_ts = nested / "schema.generated.ts"
    untracked_ts = nested / "untracked.ts"
    outside_ts = workbench / "outside.ts"
    python_mod = control_plane / "mod.py"

    for path in (root_ts, nested_ts, generated_ts, untracked_ts, outside_ts):
        path.write_text("export const value = 1;\n", encoding="utf-8")
    python_mod.write_text("VALUE = 1\n", encoding="utf-8")

    _git(repo, ["init", "-q"])
    _git(
        repo,
        [
            "add",
            "loopx/control_plane/root.ts",
            "loopx/control_plane/sub/nested.ts",
            "loopx/control_plane/sub/schema.generated.ts",
            "loopx/workbench/outside.ts",
            "loopx/control_plane/mod.py",
        ],
    )
    _git(repo, ["commit", "-q", "-m", "base"])

    assert tracked_control_plane_typescript_paths(repo) == {root_ts, nested_ts}
    assert tracked_python_paths(repo) == {python_mod}


def test_typescript_module_metrics_and_scan_skip_python_ast_parse(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    import ast

    repo = tmp_path / "repo"
    pkg = repo / "loopx"
    control_plane = pkg / "control_plane"
    control_plane.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (control_plane / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "quota.py").write_text("", encoding="utf-8")
    (pkg / "status.py").write_text("", encoding="utf-8")
    ts_mod = control_plane / "typed.ts"
    ts_mod.write_text(
        "// Any café\n"
        "export interface AnyPayload { [key: string]: unknown; }\n"
        "export const dictAny = 'dict[str, Any]';\n",
        encoding="utf-8",
    )
    _git(repo, ["init", "-q"])
    _git(repo, ["add", "."])
    _git(repo, ["commit", "-q", "-m", "base"])

    real_parse = ast.parse

    def guarded_parse(
        source: str,
        filename: str = "<unknown>",
        *args: object,
        **kwargs: object,
    ) -> ast.Module:
        assert not str(filename).endswith(".ts"), f"ast.parse called on {filename}"
        return real_parse(source, filename=filename, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(ast, "parse", guarded_parse)  # type: ignore[attr-defined]

    assert module_metrics(ts_mod) == {
        "lines": 3,
        "any_count": 0,
        "dict_any_count": 0,
    }
    report = build_control_plane_maintainability_report(repo, reviewed_exceptions={})
    assert report["ok"] is True


def test_typescript_module_metric_ratchet_detects_oversized_and_excludes_generated(
    tmp_path: Path,
) -> None:
    control_plane = tmp_path / "loopx" / "control_plane"
    workbench = tmp_path / "loopx" / "workbench"
    control_plane.mkdir(parents=True)
    workbench.mkdir(parents=True)

    ts_module = control_plane / "sample.ts"
    generated_ts = control_plane / "schema.generated.ts"
    outside_ts = workbench / "outside.ts"

    ts_module.write_text("\n".join(["// padding"] * 2000) + "\n", encoding="utf-8")
    generated_ts.write_text("\n".join(["// generated"] * 2500) + "\n", encoding="utf-8")
    outside_ts.write_text("\n".join(["// outside"] * 2500) + "\n", encoding="utf-8")
    tracked_paths = {ts_module, generated_ts, outside_ts}

    assert collect_module_metric_findings(tmp_path, tracked_paths=tracked_paths) == []
    assert collect_module_metric_findings(tmp_path) == []

    ts_module.write_text("\n".join(["// padding"] * 2001) + "\n", encoding="utf-8")
    findings = collect_module_metric_findings(tmp_path, tracked_paths=tracked_paths)

    assert len(findings) == 1
    assert findings[0]["category"] == "module_metric_budget"
    assert findings[0]["path"] == "loopx/control_plane/sample.ts"
    assert findings[0]["metrics"] == {
        "lines": 2001,
        "any_count": 0,
        "dict_any_count": 0,
    }
    assert findings[0]["regressions"] == {"lines": 2001}


def test_typescript_module_metric_ratchet_rejects_growth_above_checked_in_baseline(
    tmp_path: Path,
) -> None:
    ts_module = tmp_path / "loopx" / "control_plane" / "pinned.ts"
    ts_module.parent.mkdir(parents=True)
    ts_module.write_text("\n".join(["// line"] * 2100) + "\n", encoding="utf-8")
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
                    "loopx/control_plane/pinned.ts": {"lines": 2100},
                },
            }
        ),
        encoding="utf-8",
    )

    assert (
        collect_module_metric_findings(
            tmp_path,
            tracked_paths={ts_module},
            baseline_path=baseline_path,
        )
        == []
    )

    ts_module.write_text("\n".join(["// line"] * 2101) + "\n", encoding="utf-8")
    findings = collect_module_metric_findings(
        tmp_path,
        tracked_paths={ts_module},
        baseline_path=baseline_path,
    )
    assert len(findings) == 1
    assert findings[0]["path"] == "loopx/control_plane/pinned.ts"
    assert findings[0]["regressions"] == {"lines": 2101}


def test_typescript_diff_scoped_ceiling_violations_and_premerge_colocation(
    tmp_path: Path,
) -> None:
    from loopx.canary.premerge import _module_ceiling_colocation_check

    repo = tmp_path / "repo"
    (repo / "loopx" / "canary").mkdir(parents=True)
    (repo / "loopx" / "control_plane").mkdir(parents=True)
    (repo / "loopx" / "workbench").mkdir(parents=True)

    pinned = repo / "loopx" / "control_plane" / "pinned.ts"
    sub_limit = repo / "loopx" / "control_plane" / "sub_limit.ts"
    generated = repo / "loopx" / "control_plane" / "schema.generated.ts"
    outside = repo / "loopx" / "workbench" / "outside.ts"

    for path in (pinned, sub_limit, generated, outside):
        path.write_text("\n".join(["// x"] * 5) + "\n", encoding="utf-8")
    _write_baseline(
        repo,
        {"loopx/control_plane/pinned.ts": {"lines": 10}},
    )
    _git(repo, ["init", "-q"])
    _git(repo, ["add", "."])
    _git(repo, ["commit", "-q", "-m", "base"])

    pinned.write_text("\n".join(["// x"] * 11) + "\n", encoding="utf-8")
    sub_limit.write_text("\n".join(["// x"] * 2001) + "\n", encoding="utf-8")
    generated.write_text("\n".join(["// x"] * 2500) + "\n", encoding="utf-8")
    outside.write_text("\n".join(["// x"] * 2500) + "\n", encoding="utf-8")

    changed = [
        "loopx/control_plane/pinned.ts",
        "loopx/control_plane/sub_limit.ts",
        "loopx/control_plane/schema.generated.ts",
        "loopx/workbench/outside.ts",
    ]
    violations = diff_scoped_module_ceiling_violations(repo, changed, base_ref="HEAD")
    assert [item["path"] for item in violations] == [
        "loopx/control_plane/pinned.ts",
        "loopx/control_plane/sub_limit.ts",
    ]

    check = _module_ceiling_colocation_check(
        changed_files=changed,
        base_ref="HEAD",
        execute=True,
        repo_root=repo,
    )
    assert check is not None
    assert check["ok"] is False
    assert check["status"] == "failed"
    assert len(check["detail"]) == 2
    assert all("loopx/canary/module_metric_baseline.json" in line for line in check["detail"])

    assert (
        _module_ceiling_colocation_check(
            changed_files=[
                "loopx/control_plane/schema.generated.ts",
                "loopx/workbench/outside.ts",
            ],
            base_ref="HEAD",
            execute=True,
            repo_root=repo,
        )
        is None
    )

    _write_baseline(
        repo,
        {
            "loopx/control_plane/pinned.ts": {"lines": 11},
            "loopx/control_plane/sub_limit.ts": {"lines": 2001},
        },
    )
    assert diff_scoped_module_ceiling_violations(repo, changed, base_ref="HEAD") == []
    settled_check = _module_ceiling_colocation_check(
        changed_files=changed,
        base_ref="HEAD",
        execute=True,
        repo_root=repo,
    )
    assert settled_check is not None
    assert settled_check["ok"] is True


def test_collect_ratchet_slack_reports_typescript_baseline_slack(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    (repo / "loopx" / "canary").mkdir(parents=True)
    control_plane = repo / "loopx" / "control_plane"
    control_plane.mkdir(parents=True)
    (control_plane / "shrunk.ts").write_text(
        "\n".join(["export const x = 1;"] * 40) + "\n",
        encoding="utf-8",
    )
    (control_plane / "tight.ts").write_text(
        "\n".join(["export const x = 1;"] * 40) + "\n",
        encoding="utf-8",
    )
    _write_baseline(
        repo,
        {
            "loopx/control_plane/shrunk.ts": {"lines": 200},
            "loopx/control_plane/tight.ts": {"lines": 55},
        },
    )
    _git(repo, ["init", "-q"])
    _git(repo, ["add", "."])
    _git(repo, ["commit", "-q", "-m", "base"])

    baseline_path = repo / "loopx" / "canary" / "module_metric_baseline.json"
    expected = [
        {
            "category": "module_metric_baseline_slack",
            "path": "loopx/control_plane/shrunk.ts",
            "metric": "lines",
            "actual": 40,
            "ceiling": 200,
            "slack": 160,
        }
    ]

    assert (
        collect_ratchet_slack(
            repo,
            min_line_slack=100,
            baseline_path=baseline_path,
            reviewed_exceptions={},
        )
        == expected
    )
    assert (
        collect_ratchet_slack(
            repo,
            min_line_slack=100,
            baseline_path=baseline_path,
            reviewed_exceptions={},
            tracked_paths=tracked_control_plane_typescript_paths(repo),
        )
        == expected
    )
