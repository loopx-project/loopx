"""Production CLI coverage for the host-local Decision Context hook binding."""
import pytest

from tests.control_plane.test_agent_preferences import _run_cli
from tests.control_plane.test_quota_settlement_cli import (
    AGENT_ID, GOAL_ID, _write_fixture,
)


@pytest.mark.parametrize(
    ("action", "extra", "reason"),
    [
        ("read", (), "agent must be registered in this Goal"),
        ("unbind", ("--expected-revision", "none", "--operation-id", "op-1"),
         "agent must be registered in this Goal"),
    ],
)
def test_rejected_hook_request_reports_its_reason(tmp_path, action, extra, reason):
    _, runtime, registry = _write_fixture(tmp_path, provider="sqlite")
    args = [
        "decision-context", "hook", action,
        "--goal-id", GOAL_ID, "--agent-id", "unregistered-agent",
        *extra,
    ]
    rc, payload = _run_cli(registry, runtime, *args)
    assert rc != 0 and payload["ok"] is False and payload["status"] == "invalid_request"
    # Not the effect runtime's generic internal-failure text.
    assert reason in payload["error"]


def test_unbind_without_existing_binding_reports_its_reason(tmp_path):
    _, runtime, registry = _write_fixture(tmp_path, provider="sqlite")
    rc, payload = _run_cli(
        registry, runtime,
        "decision-context", "hook", "unbind",
        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
        "--expected-revision", "none", "--operation-id", "op-1",
    )
    assert rc != 0 and payload["ok"] is False and payload["status"] == "invalid_request"
    # Not the effect runtime's generic internal-failure text.
    assert "unbind requires an existing decision-context hook binding" in payload["error"]
