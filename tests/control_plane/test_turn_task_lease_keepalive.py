"""Verify in-process task-lease keepalive during long-running Turn host execution."""

from __future__ import annotations

import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from loopx.control_plane.turn_driver.host_process_transport import HOST_LEASE_SUPERVISED_ENV
from loopx.control_plane.turn_driver.task_lease_keepalive import ActiveTaskLeaseKeepalive
from loopx.control_plane.work_items.task_lease import inspect_task_lease, release_task_lease
from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
from tests.test_codex_turn_completion import _cli
from tests.test_loopx_turn_driver import _write_live_fixture


def _sleeping_host_script(tmp_path: Path, *, sleep_seconds: float, result_kind: str) -> Path:
    script = tmp_path / f"host_{result_kind}.py"
    script.write_text(
        f"""import json, sys, time
req = json.loads(sys.stdin.read())
time.sleep({sleep_seconds!r})
out = {{
    "schema_version": "loopx_turn_result_v0",
    "turn_key": req["turn_key"],
    "result_kind": {result_kind!r},
    "completed_phases": ["host_execute", "typed_result"],
    "classification": "verified_keepalive_fixture",
    "recommended_action": "Continue or finish after lease renewal.",
    "summary": "Completed host work after automatic same-generation lease keepalive.",
    "next_action": "Continue verified work.",
    "delivery_batch_scale": "implementation",
    "delivery_outcome": "outcome_progress",
    "vision_unchanged_reason": "Keepalive fixture preserves the existing goal path.",
    "work_evidence": ["host execution outlived the initial lease window"],
    "validation_evidence": ["real turn writeback succeeded after same-generation renewal"],
}}
print(json.dumps(out))
""",
        encoding="utf-8",
    )
    return script


@pytest.mark.parametrize("result_kind", ["validated_progress", "validated_completion"])
def test_turn_run_once_auto_renews_active_lease_across_initial_expiry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, result_kind: str,
) -> None:
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    monkeypatch.delenv(HOST_LEASE_SUPERVISED_ENV, raising=False)
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    project, runtime, registry = _write_live_fixture(
        tmp_path, provider="sqlite", handoff_mode="hard_lease",
    )
    ttl = 4
    selected = ["--goal-id", "loopx-turn-fixture", "--todo-id", "todo_fixture0001"]
    agent = ["--agent-id", "codex-fixture"]
    code, claim = _cli(
        registry,
        runtime,
        "todo",
        "claim",
        *selected,
        *agent,
        "--claimed-by",
        "codex-fixture",
        "--claim-operation-id",
        f"keepalive-{result_kind}",
        "--task-lease-idempotency-key",
        f"keepalive-key-{result_kind}",
        "--ttl-seconds",
        str(ttl),
    )
    assert code == 0 and claim["ok"], claim
    initial_lease = claim["lease"]
    host_script = _sleeping_host_script(tmp_path, sleep_seconds=ttl + 1.5, result_kind=result_kind)

    code, payload = _cli(
        registry,
        runtime,
        "turn",
        "run-once",
        *selected,
        *agent,
        "--host",
        "generic-cli",
        "--host-adapter-request-schema",
        "loopx_turn_host_request_v1",
        "--project",
        str(project),
        "--host-command-json",
        json.dumps([sys.executable, str(host_script)]),
        "--validation-command-json",
        json.dumps([sys.executable, "-c", "pass"]),
        "--timeout-seconds",
        "30",
        "--turn-instance-id",
        f"keepalive-turn-{result_kind}",
        "--no-global-sync",
        "--execute",
    )
    assert code == 0 and payload["ok"] and payload["status"] == "committed", payload
    assert datetime.now(UTC) >= datetime.fromisoformat(initial_lease["expires_at"])

    inspected = inspect_task_lease(
        registry_path=registry,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        todo_id="todo_fixture0001",
    )
    assert inspected["ok"], inspected
    after_lease = inspected["lease"]
    assert after_lease["owner"] == initial_lease["owner"]
    assert after_lease["idempotency_key"] == initial_lease["idempotency_key"]
    assert after_lease["lease_epoch"] == initial_lease["lease_epoch"]
    if result_kind == "validated_progress":
        assert after_lease["status"] == "active"
        assert after_lease["version"] > initial_lease["version"]
    else:
        assert after_lease["status"] == "released"
        assert after_lease["version"] >= initial_lease["version"] + 2


def test_keepalive_skips_when_externally_supervised_and_stops_on_external_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    _project, runtime, registry = _write_live_fixture(
        tmp_path, provider="sqlite", handoff_mode="hard_lease",
    )
    selected = ["--goal-id", "loopx-turn-fixture", "--todo-id", "todo_fixture0001"]
    agent = ["--agent-id", "codex-fixture"]
    code, claim = _cli(
        registry,
        runtime,
        "todo",
        "claim",
        *selected,
        *agent,
        "--claimed-by",
        "codex-fixture",
        "--claim-operation-id",
        "keepalive-negatives",
        "--task-lease-idempotency-key",
        "keepalive-key-neg",
        "--ttl-seconds",
        "4",
    )
    assert code == 0 and claim["ok"], claim
    lease = claim["lease"]
    proof = {"idempotency_key": lease["idempotency_key"], "expected_version": lease["version"]}

    # 1. Externally supervised processes must not compete with runLeasedHostProcess.
    monkeypatch.setenv(HOST_LEASE_SUPERVISED_ENV, "1")
    keepalive_ext = ActiveTaskLeaseKeepalive(
        registry_path=registry,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        todo_id="todo_fixture0001",
        agent_id="codex-fixture",
        lease_proof=proof,
        lease_epoch=int(lease["lease_epoch"]),
    )
    with keepalive_ext:
        time.sleep(0.2)
    assert keepalive_ext.renewal_count == 0
    assert keepalive_ext.renewed_lease_proof() is None

    # 2. If the lease is externally released mid-turn, keepalive exits cleanly without re-acquiring.
    monkeypatch.delenv(HOST_LEASE_SUPERVISED_ENV, raising=False)
    keepalive_rel = ActiveTaskLeaseKeepalive(
        registry_path=registry,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        todo_id="todo_fixture0001",
        agent_id="codex-fixture",
        lease_proof=proof,
        lease_epoch=int(lease["lease_epoch"]),
    )
    with keepalive_rel:
        released = release_task_lease(
            registry_path=registry,
            runtime_root=runtime,
            goal_id="loopx-turn-fixture",
            todo_id="todo_fixture0001",
            owner="codex-fixture",
            idempotency_key=lease["idempotency_key"],
            expected_version=lease["version"],
        )
        assert released["ok"], released
        time.sleep(2.5)
    assert keepalive_rel.renewal_count == 0
    inspected = inspect_task_lease(
        registry_path=registry,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        todo_id="todo_fixture0001",
    )
    assert inspected["active"] is False
    assert inspected["lease"]["status"] == "released"


def test_turn_run_once_renews_immediately_when_lease_already_in_latter_half(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reproduce the VLIW turn_159 / Grid turn_039 failure mode: a short turn
    admitted near the end of an existing lease must renew synchronously before
    crossing the original expires_at."""
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    monkeypatch.delenv(HOST_LEASE_SUPERVISED_ENV, raising=False)
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    project, runtime, registry = _write_live_fixture(
        tmp_path, provider="sqlite", handoff_mode="hard_lease",
    )
    ttl = 4
    selected = ["--goal-id", "loopx-turn-fixture", "--todo-id", "todo_fixture0001"]
    agent = ["--agent-id", "codex-fixture"]
    code, claim = _cli(
        registry,
        runtime,
        "todo",
        "claim",
        *selected,
        *agent,
        "--claimed-by",
        "codex-fixture",
        "--claim-operation-id",
        "keepalive-latter-half",
        "--task-lease-idempotency-key",
        "keepalive-key-latter-half",
        "--ttl-seconds",
        str(ttl),
    )
    assert code == 0 and claim["ok"], claim
    initial_lease = claim["lease"]
    # Advance into the latter half (remaining < ttl / 2) before starting the turn.
    time.sleep(2.2)
    host_script = _sleeping_host_script(
        tmp_path, sleep_seconds=2.2, result_kind="validated_progress",
    )
    code, payload = _cli(
        registry,
        runtime,
        "turn",
        "run-once",
        *selected,
        *agent,
        "--host",
        "generic-cli",
        "--host-adapter-request-schema",
        "loopx_turn_host_request_v1",
        "--project",
        str(project),
        "--host-command-json",
        json.dumps([sys.executable, str(host_script)]),
        "--validation-command-json",
        json.dumps([sys.executable, "-c", "pass"]),
        "--timeout-seconds",
        "30",
        "--turn-instance-id",
        "keepalive-turn-latter-half",
        "--no-global-sync",
        "--execute",
    )
    assert code == 0 and payload["ok"] and payload["status"] == "committed", payload
    assert datetime.now(UTC) >= datetime.fromisoformat(initial_lease["expires_at"])

    inspected = inspect_task_lease(
        registry_path=registry,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        todo_id="todo_fixture0001",
    )
    assert inspected["ok"] and inspected["active"] is True, inspected
    after_lease = inspected["lease"]
    assert after_lease["owner"] == initial_lease["owner"]
    assert after_lease["idempotency_key"] == initial_lease["idempotency_key"]
    assert after_lease["lease_epoch"] == initial_lease["lease_epoch"]
    assert after_lease["version"] > initial_lease["version"]


@pytest.mark.parametrize("result_kind", ["validated_progress", "validated_completion"])
def test_turn_run_once_keeps_lease_alive_through_slow_independent_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, result_kind: str,
) -> None:
    """Keepalive must remain active through independent task validation and stop before writeback."""
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    monkeypatch.delenv(HOST_LEASE_SUPERVISED_ENV, raising=False)
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    project, runtime, registry = _write_live_fixture(
        tmp_path, provider="sqlite", handoff_mode="hard_lease",
    )
    ttl = 4
    selected = ["--goal-id", "loopx-turn-fixture", "--todo-id", "todo_fixture0001"]
    agent = ["--agent-id", "codex-fixture"]
    code, claim = _cli(
        registry,
        runtime,
        "todo",
        "claim",
        *selected,
        *agent,
        "--claimed-by",
        "codex-fixture",
        "--claim-operation-id",
        f"keepalive-val-{result_kind}",
        "--task-lease-idempotency-key",
        f"keepalive-val-key-{result_kind}",
        "--ttl-seconds",
        str(ttl),
    )
    assert code == 0 and claim["ok"], claim
    initial_lease = claim["lease"]
    host_script = _sleeping_host_script(tmp_path, sleep_seconds=ttl + 1.5, result_kind=result_kind)

    code, payload = _cli(
        registry,
        runtime,
        "turn",
        "run-once",
        *selected,
        *agent,
        "--host",
        "generic-cli",
        "--host-adapter-request-schema",
        "loopx_turn_host_request_v1",
        "--project",
        str(project),
        "--host-command-json",
        json.dumps([sys.executable, str(host_script)]),
        "--validation-command-json",
        json.dumps([sys.executable, "-c", "import time; time.sleep(5.0)"]),
        "--timeout-seconds",
        "30",
        "--turn-instance-id",
        f"keepalive-val-turn-{result_kind}",
        "--no-global-sync",
        "--execute",
    )
    assert code == 0 and payload["ok"] and payload["status"] == "committed", payload
    assert datetime.now(UTC) >= datetime.fromisoformat(initial_lease["expires_at"])

    inspected = inspect_task_lease(
        registry_path=registry,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        todo_id="todo_fixture0001",
    )
    assert inspected["ok"], inspected
    after_lease = inspected["lease"]
    assert after_lease["owner"] == initial_lease["owner"]
    assert after_lease["idempotency_key"] == initial_lease["idempotency_key"]
    assert after_lease["lease_epoch"] == initial_lease["lease_epoch"]
    if result_kind == "validated_progress":
        assert after_lease["status"] == "active"
        assert after_lease["version"] >= initial_lease["version"] + 3
    else:
        assert after_lease["status"] == "released"
        assert after_lease["version"] >= initial_lease["version"] + 4


def test_turn_run_once_slow_validation_fails_closed_when_lease_externally_released(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """External lease release during independent validation must still block writeback fail-closed."""
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    monkeypatch.delenv(HOST_LEASE_SUPERVISED_ENV, raising=False)
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    project, runtime, registry = _write_live_fixture(
        tmp_path, provider="sqlite", handoff_mode="hard_lease",
    )
    ttl = 4
    selected = ["--goal-id", "loopx-turn-fixture", "--todo-id", "todo_fixture0001"]
    agent = ["--agent-id", "codex-fixture"]
    code, claim = _cli(
        registry,
        runtime,
        "todo",
        "claim",
        *selected,
        *agent,
        "--claimed-by",
        "codex-fixture",
        "--claim-operation-id",
        "keepalive-val-ext-rel",
        "--task-lease-idempotency-key",
        "keepalive-val-ext-rel-key",
        "--ttl-seconds",
        str(ttl),
    )
    assert code == 0 and claim["ok"], claim
    initial_lease = claim["lease"]
    host_script = _sleeping_host_script(tmp_path, sleep_seconds=1.0, result_kind="validated_progress")
    release_validator = tmp_path / "release_during_validation.py"
    release_validator.write_text(
        f"""import time
from pathlib import Path
from loopx.control_plane.work_items.task_lease import inspect_task_lease, release_task_lease

inspected = inspect_task_lease(
    registry_path=Path({str(registry)!r}),
    runtime_root=Path({str(runtime)!r}),
    goal_id="loopx-turn-fixture",
    todo_id="todo_fixture0001",
)
lease = inspected["lease"]
res = release_task_lease(
    registry_path=Path({str(registry)!r}),
    runtime_root=Path({str(runtime)!r}),
    goal_id="loopx-turn-fixture",
    todo_id="todo_fixture0001",
    owner=lease["owner"],
    idempotency_key=lease["idempotency_key"],
    expected_version=lease["version"],
)
assert res["ok"], res
time.sleep(2.5)
""",
        encoding="utf-8",
    )

    code, payload = _cli(
        registry,
        runtime,
        "turn",
        "run-once",
        *selected,
        *agent,
        "--host",
        "generic-cli",
        "--host-adapter-request-schema",
        "loopx_turn_host_request_v1",
        "--project",
        str(project),
        "--host-command-json",
        json.dumps([sys.executable, str(host_script)]),
        "--validation-command-json",
        json.dumps([sys.executable, str(release_validator)]),
        "--timeout-seconds",
        "30",
        "--turn-instance-id",
        "keepalive-val-ext-rel-turn",
        "--no-global-sync",
        "--execute",
    )
    assert code != 0 or payload.get("ok") is False, payload
    assert payload.get("status") != "committed", payload
    inspected = inspect_task_lease(
        registry_path=registry,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        todo_id="todo_fixture0001",
    )
    assert inspected["active"] is False
    assert inspected["lease"]["status"] == "released"
    assert inspected["lease"]["lease_epoch"] == initial_lease["lease_epoch"]
