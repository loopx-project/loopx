"""Real CLI policy readback and App scheduling projections; no live automation mutation."""

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from examples.control_plane.quota_plan_fixtures import (
    SCOPED_AGENT_ID,
    write_cli_fixture,
)
from loopx.cli_commands.automation_cadence import _render_automation_cadence
from loopx.control_plane.effect_runtime import restart_effect_runtime
from loopx.control_plane.testing.canary_harness import run_json_cli_result
from loopx.entrypoint import main as entrypoint_main
from tests.control_plane.scheduler_arbitration_fixture import build_native_scheduler_hint as build_scheduler_hint
from loopx.control_plane.scheduler.execution_context import (
    scheduler_execution_context_for_runtime_profile,
)
from loopx.host_loop_activation import build_host_loop_activation_packet


@pytest.fixture(autouse=True)
def _cleanup_effect_runtime_after_test():
    yield
    restart_effect_runtime(wait_for_exit=True)


def _run_json_cli_fast(
    *args: str,
    registry_path: Path,
    runtime_root: Path,
    cwd: Path,
    via_subprocess: bool = False,
) -> tuple[int, dict]:
    if via_subprocess:
        return run_json_cli_result(
            *args,
            registry_path=registry_path,
            runtime_root=runtime_root,
            cwd=cwd,
        )
    argv = [
        "--registry",
        str(registry_path),
        "--runtime-root",
        str(runtime_root),
        "--format",
        "json",
        *args,
    ]
    stdout, stderr = io.StringIO(), io.StringIO()
    saved_cwd = Path.cwd()
    saved_delivery = os.environ.get("LOOPX_CONTEXT_DELIVERY")
    os.environ["LOOPX_CONTEXT_DELIVERY"] = "off"
    try:
        os.chdir(cwd)
        with redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                code = int(entrypoint_main(argv))
            except SystemExit as exc:
                raw_code = exc.code
                code = 0 if raw_code is None else (int(raw_code) if isinstance(raw_code, int) else 1)
    finally:
        os.chdir(saved_cwd)
        if saved_delivery is None:
            os.environ.pop("LOOPX_CONTEXT_DELIVERY", None)
        else:
            os.environ["LOOPX_CONTEXT_DELIVERY"] = saved_delivery
    out = stdout.getvalue()
    assert out.strip(), stderr.getvalue()
    return code, json.loads(out)


def _payload(floor: int | None = None):
    result = {
        "goal_id": "fixture",
        "agent_identity": {"agent_id": "agent"},
        "should_run": True,
        "effective_action": "normal_run",
        "execution_obligation": {"must_attempt_work": True},
    }
    if floor is not None:
        result["automation_cadence"] = {
            "min_interval_minutes": floor,
            "configuration_revision": 2,
            "enforcement": "scheduler_recommendation",
            "sources": [],
        }
    return result


def test_codex_app_daily_floor_survives_reset_and_retains_honest_guarantee():
    for action in ("normal_run", "monitor_quiet_skip", "user_gate_blocked"):
        source = _payload(1440)
        source["effective_action"] = action
        hint = build_scheduler_hint(
            source,
            scheduler_execution_context=scheduler_execution_context_for_runtime_profile(
                "codex_app_heartbeat"
            ),
            include_detail=True,
            codex_app_current_rrule="FREQ=MINUTELY;INTERVAL=3",
        )
        app = hint["app_automation"]
        assert app["recommended_interval_minutes"] >= 1440
        assert app["recommended_rrule"] == "FREQ=MINUTELY;INTERVAL=1440"
        assert app["stateful_backoff"]["apply_needed"] is True
        assert hint["reset_policy"]["app_automation_initial_interval_minutes"] >= 1440
        assert app["guarantee"]["pre_model_atomic_admission"] == "not_qualified"
        assert app["guarantee"]["model_wakeup_tokens_prevented"] is False
        assert "fallback_hint" not in app
    off = build_scheduler_hint(
        _payload(),
        scheduler_execution_context=scheduler_execution_context_for_runtime_profile(
            "codex_app_heartbeat"
        ),
        include_detail=True,
    )["app_automation"]
    assert "execution_interval_policy" not in off
    assert "guarantee" not in off
    matched = build_scheduler_hint(
        _payload(1440),
        scheduler_execution_context=scheduler_execution_context_for_runtime_profile(
            "codex_app_heartbeat"
        ),
        codex_app_current_rrule="FREQ=MINUTELY;INTERVAL=1440",
    )["app_automation"]
    assert matched["stateful_backoff"]["apply_needed"] is False


def test_policy_configured_by_real_cli_reaches_quota_app_hint(tmp_path: Path):
    registry, runtime, project = write_cli_fixture(
        tmp_path / "fixture", scoped_agents=True
    )
    kwargs = dict(registry_path=registry, runtime_root=runtime, cwd=project)
    common = [
        "automation-cadence",
        "--goal-id",
        "needs-operator",
        "--agent-id",
        SCOPED_AGENT_ID,
    ]
    code, original = _run_json_cli_fast(*common, **kwargs)
    assert code == 0 and original["configuration_revision"] == 0
    assert original["eligibility"]["state"] == "unconfigured"
    code, configured = _run_json_cli_fast(
        *common,
        "--min-interval-minutes",
        "1440",
        "--expected-revision",
        "0",
        "--owner-reference",
        "fixture-owner-instruction",
        "--execute",
        via_subprocess=True,
        **kwargs,
    )
    assert code == 0 and configured["written"] is True
    assert configured["eligibility"]["state"] == "eligible"
    assert configured["sources"][0]["revision"] == 1
    code, reread = _run_json_cli_fast(*common, **kwargs)
    assert code == 0 and reread["min_interval_minutes"] == 1440
    code, rejected = _run_json_cli_fast(
        *common,
        "--min-interval-minutes",
        "3",
        "--expected-revision",
        "1",
        "--owner-reference",
        "fixture",
        "--execute",
        **kwargs,
    )
    assert code != 0
    code, guard = _run_json_cli_fast(
        "quota",
        "should-run",
        "--goal-id",
        "needs-operator",
        "--agent-id",
        SCOPED_AGENT_ID,
        "--codex-app",
        "--turn-instance-id",
        "cadence-fixture",
        **kwargs,
    )
    assert code == 0, guard
    if guard.get("schema_version") == "context_capture_navigation_v1":
        code, page = _run_json_cli_fast(
            "quota", "context-read", "--reference-file", guard["reference_file"],
            "--select", "/scheduler_hint", "--page-bytes", "64000",
            "--max-page-output-bytes", "64000", **kwargs,
        )
        assert code == 0 and page["eof"] is True, page
        selected = json.loads(page["content"])["selections"]
        assert len(selected) == 1 and selected[0]["pointer"] == "/scheduler_hint"
        scheduler = selected[0]["value"]
    else:
        scheduler = guard["scheduler_hint"]
    assert scheduler["app_automation"]["recommended_interval_minutes"] >= 1440


def test_human_policy_readback_renders_owner_timestamp_without_countdown():
    rendered = _render_automation_cadence(
        {
            "min_interval_minutes": 60,
            "configuration_revision": 4,
            "sources": [{"revision": 3}, {"revision": 4}],
            "eligibility": {
                "state": "waiting",
                "reason": "minimum_interval_wait",
                "eligible_now": False,
                "next_eligible_at_ms": 1_000,
            },
            "enforcement": "managed_turn_atomic_admission_and_schedule_recommendation",
        }
    )

    assert "Source revisions: 3, 4" in rendered
    assert (
        "Minimum-interval condition: waiting (minimum_interval_wait)" in rendered
    )
    assert "Interval threshold time: 1970-01-01T00:00:01.000Z" in rendered
    assert "remaining" not in rendered


def test_activation_reads_owner_policy_before_selecting_schedule():
    packet = build_host_loop_activation_packet(
        agent_type="codex-app",
        goal_id="fixture",
        agent_id="agent",
        registered_agents=["agent"],
    )
    assert "automation-cadence" in packet["commands"]["automation_cadence_json"]
    assert any("configured minimum" in step for step in packet["activation_steps"])
    assert any("verify its actual RRULE" in step for step in packet["activation_steps"])


def test_cadence_update_execute_shares_single_effect_runtime_request_scope(tmp_path: Path, monkeypatch):
    from loopx.chat import automation_cadence_api
    from loopx.control_plane import effect_runtime

    values = {
        "goal_id": "goal-a",
        "agent_id": "agent-a",
        "automation_id": None,
        "min_interval_minutes": 15,
        "expected_revision": 0,
        "owner_reference": "owner-policy",
        "approve_reduction": False,
    }
    digest = hashlib.sha256(json.dumps(values, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    body = {**values, "preview_revision": digest}
    sent: list[dict] = []

    class Handler(automation_cadence_api.AutomationCadenceRequestMixin):
        def __init__(self) -> None:
            self.server = SimpleNamespace(runtime_root=tmp_path / "runtime")
            self.path = automation_cadence_api.CHAT_AUTOMATION_CADENCE_APPLY_PATH

        def _read_json(self):
            return body

        def _registry_and_goal(self, goal_id: str):
            assert goal_id == "goal-a"

        def _send_json(self, payload: dict) -> None:
            sent.append(payload)

        def _send_error(self, message: str, *, status: int, error_code: str) -> None:
            raise AssertionError(f"unexpected error {status} {error_code}: {message}")

    monkeypatch.setattr(
        automation_cadence_api,
        "automation_cadence_readback",
        lambda result, **_kwargs: {
            "min_interval_minutes": 15,
            "configuration_revision": result["configuration_revision"],
        },
    )
    seen: list[tuple[str, str | None]] = []

    def spy_result(effect, request, **kwargs):
        assert effect == "quota.automation_cadence.manage"
        seen.append((request["operation"], effect_runtime._REQUEST_RUNTIME_REVISION.get()))
        rule = {"agent_id": "agent-a", "automation_id": None, "min_interval_minutes": 15, "revision": 1}
        return {
            "written": True,
            "enabled": True,
            "enforcement": "managed_turn_atomic_admission_and_schedule_recommendation",
            "pre_model_admission": True,
            "configuration_revision": 1,
            "sources": [rule],
        }

    monkeypatch.setattr(automation_cadence_api, "effect_runtime_result", spy_result)
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    Handler()._cadence_update(execute=True)
    assert len(sent) == 1 and sent[0]["readback_verified"] is True
    assert [op for op, _ in seen] == ["configure", "read"]
    revisions = [revision for _, revision in seen]
    assert all(revision is not None for revision in revisions)
    assert len(set(revisions)) == 1
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None


def test_managed_cadence_start_legacy_retry_shares_single_effect_runtime_request_scope(tmp_path: Path, monkeypatch):
    from loopx.cli_commands import turn_cadence
    from loopx.control_plane import effect_runtime

    seen: list[tuple[str, str | None]] = []

    def spy_result(effect, request, **kwargs):
        assert effect == "quota.automation_cadence.admit"
        seen.append((request["request_id"], effect_runtime._REQUEST_RUNTIME_REVISION.get()))
        if request["request_id"] == "req-new:1":
            return {"admitted": False, "reason": "minimum_interval_wait"}
        return {"admitted": True, "reserved": True, "resumed": True}

    monkeypatch.setattr(turn_cadence, "effect_runtime_result", spy_result)
    starter = turn_cadence.managed_cadence_start(
        runtime_root=tmp_path / "runtime",
        goal_id="goal-a",
        agent_id="agent-a",
        automation_id=None,
        manual_reason=None,
        request_id="req-new",
    )
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    admitted = starter.admit({"turn_key": "legacy-turn", "attempt": 1})
    assert admitted["admitted"] is True
    assert [req_id for req_id, _ in seen] == ["req-new:1", "legacy-turn:1"]
    revisions = [revision for _, revision in seen]
    assert all(revision is not None for revision in revisions)
    assert len(set(revisions)) == 1
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
