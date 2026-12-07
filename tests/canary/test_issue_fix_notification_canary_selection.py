from __future__ import annotations

import pytest

from loopx.canary.planner import (
    build_catalog_canary_plan,
    flatten_catalog_canary_checks,
)
from loopx.canary.premerge import build_premerge_validation_gate
from loopx.canary.runner import build_canary_smoke_suite_run


POSTWRITE = "python3 examples/issue-fix-reviewer-notification-drain-postwrite-smoke.py"
SINK = "python3 examples/issue-fix-reviewer-notification-sink-smoke.py"
REQUEST = "python3 examples/issue-fix-reviewer-request-smoke.py"


@pytest.mark.parametrize(
    "path",
    [
        "loopx/capabilities/issue_fix/reviewer_request.py",
        "loopx/capabilities/issue_fix/reviewer_notification_drain.py",
        "loopx/capabilities/issue_fix/reviewer_notification.py",
        "loopx/extensions/lark/reviewer_notification.py",
    ],
)
def test_notification_changes_select_drain_under_default_limits(path: str) -> None:
    changed_files = [path]
    plan = build_catalog_canary_plan(changed_files=changed_files)
    assert POSTWRITE in [
        check["command"] for check in flatten_catalog_canary_checks(plan)
    ]

    quick = build_premerge_validation_gate(
        changed_files=changed_files, tier="quick", execute=False
    )
    quick_commands = [
        check["command"] for check in quick["catalog_run"]["selected_checks"]
    ]
    assert len(quick_commands) <= 3
    assert POSTWRITE in quick_commands

    standard = build_premerge_validation_gate(
        changed_files=changed_files, tier="standard", execute=False
    )
    standard_commands = [
        check["command"] for check in standard["catalog_run"]["selected_checks"]
    ]
    assert len(standard_commands) <= 10
    assert POSTWRITE in standard_commands
    assert SINK in standard_commands

    suite = build_canary_smoke_suite_run(
        suite="catalog-plan",
        changed_files=changed_files,
        limit=3,
        execute=False,
    )
    assert POSTWRITE in [check["command"] for check in suite["selected_checks"]]


def test_standard_gate_keeps_reviewer_request_check() -> None:
    gate = build_premerge_validation_gate(
        changed_files=["loopx/capabilities/issue_fix/reviewer_request.py"],
        tier="standard",
        execute=False,
    )
    assert REQUEST in [
        check["command"] for check in gate["catalog_run"]["selected_checks"]
    ]


@pytest.mark.parametrize(
    "path",
    [
        "loopx/capabilities/issue_fix/workflow_plan.py",
        "loopx/capabilities/issue_fix/reviewer_recommendation.py",
        "loopx/capabilities/issue_fix/cli_input.py",
    ],
)
def test_unrelated_issue_fix_changes_skip_notification_checks(path: str) -> None:
    plan = build_catalog_canary_plan(changed_files=[path])
    assert POSTWRITE not in [
        check["command"] for check in flatten_catalog_canary_checks(plan)
    ]
