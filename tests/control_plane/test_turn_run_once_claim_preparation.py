from __future__ import annotations

import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from loopx.control_plane.turn_driver.codex_execution_preparation import (
    ExecutionPreparationClaimFailed,
    builtin_execution_preparation_claim,
)


GOAL = "goal-claim-preparation"
TODO = "todo_claim_preparation"
AGENT = "agent-a"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize(("result_kind", "lease_change", "accepts"), [
    ("validated_completion", "unchanged", True),
    ("validated_completion", "renew", False),
    ("validated_completion", "release", False),
    ("validated_completion", "replace", False),
    ("validated_progress", "renew", True),
    ("validated_progress", "release", False),
    ("validated_progress", "replace", False),
    ("repair_required", "renew", True),
    ("replan_required", "renew", True),
])
def test_generic_cli_validator_uses_the_result_writeback_lease_policy(
    tmp_path, monkeypatch, provider, result_kind, lease_change, accepts,
):
    from loopx.control_plane.testing.canary_harness import run_json_cli_result
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
    from tests.test_loopx_turn_driver import _write_live_fixture

    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(
        tmp_path, provider=provider, handoff_mode="hard_lease",
    )
    goal = "loopx-turn-fixture"
    agent = "codex-fixture"
    binding = ["--goal-id", goal, "--todo-id", "todo_fixture0001", "--owner", agent]
    code, acquired = run_json_cli_result(
        "task-lease", "acquire", *binding, "--idempotency-key", "original-validation-lease",
        "--ttl-seconds", "600", registry_path=registry, runtime_root=runtime,
    )
    assert code == 0, acquired
    lease = acquired["lease"]
    prefix = [sys.executable, "-m", "loopx.entrypoint", "--registry", str(registry),
              "--runtime-root", str(runtime), "--format", "json", "task-lease"]
    changes = []
    if lease_change != "unchanged":
        operation = "renew" if lease_change == "renew" else "release"
        changes.append([*prefix, operation, *binding, "--idempotency-key",
                        lease["idempotency_key"], "--expected-version", str(lease["version"])])
    replacement = [*prefix, "acquire", *binding, "--idempotency-key", "replacement-validation-lease",
                   "--ttl-seconds", "600"] if lease_change == "replace" else None
    result = {
        "schema_version": "loopx_turn_result_v0",
        "result_kind": result_kind,
        "completed_phases": ["host_execute", "typed_result"],
        "classification": "fixture_lease_validation",
        "recommended_action": "Continue the fixture work.",
        "next_action": "Run the next bounded fixture check.",
        "delivery_batch_scale": "implementation",
        "delivery_outcome": "outcome_progress",
        "vision_unchanged_reason": "The fixture objective has not changed.",
        "summary": "The fixture host produced a typed result.",
    }
    host_script = tmp_path / "lease-host.py"
    host_script.write_text(
        "import json, subprocess, sys\n"
        "request = json.load(sys.stdin)\n"
        f"for command in {changes!r}:\n"
        "    receipt = json.loads(subprocess.check_output(command, timeout=20))\n"
        "    assert receipt['ok']\n"
        f"replacement = {replacement!r}\n"
        "if replacement is not None:\n"
        "    receipt = json.loads(subprocess.check_output(\n"
        "        [*replacement, '--expected-version', str(receipt['lease']['version'])], timeout=20))\n"
        "    assert receipt['ok']\n"
        f"    assert receipt['lease']['lease_epoch'] != {lease['lease_epoch']!r}\n"
        f"result = {result!r}\n"
        "json.dump(dict(result, turn_key=request['turn_key']), sys.stdout)\n",
        encoding="utf-8",
    )
    marker = project / "validator-called"
    validator = f"import sys; from pathlib import Path; sys.stdin.read(); Path({str(marker)!r}).touch()"
    code, payload = run_json_cli_result(
        "turn", "run-once", "--goal-id", goal, "--agent-id", agent, "--host", "generic-cli",
        "--project", str(project), "--host-adapter-request-schema", "loopx_turn_host_request_v1",
        "--host-adapter-command-json", json.dumps([sys.executable, str(host_script)]),
        "--validation-command-json", json.dumps([sys.executable, "-c", validator]),
        "--no-global-sync", "--execute", registry_path=registry, runtime_root=runtime,
    )
    assert payload["effects"]["host_invoked"] is True, payload
    assert marker.exists() is accepts, payload
    assert payload["effects"]["state_written"] is accepts and payload["effects"]["quota_spent"] is accepts
    if accepts:
        assert code == 0 and payload["status"] == "committed", payload
        assert payload["result_kind"] == result_kind
    else:
        assert code == 1 and payload["validation"]["status"] == "unavailable", payload
        assert "original task lease" in payload["validation"]["summary"].lower()


def _decision(*, state: str = "claim_required", host_execution_allowed: bool = True,
              cli_args: list[str] | None = None, should_run: bool = True,
              todo_id: str = TODO, normal_delivery_allowed: bool | None = None,
              decision_agent_id: str = AGENT) -> dict[str, object]:
    advertised = ["todo", "claim", "--goal-id", GOAL, "--todo-id", TODO,
                  "--agent-id", AGENT, "--claimed-by", AGENT]
    return {
        "ok": True,
        "schema_version": "quota_should_run_decision_v0",
        "goal_id": GOAL,
        "agent_id": decision_agent_id,
        "should_run": should_run,
        "normal_delivery_allowed": (
            state == "ready" if normal_delivery_allowed is None
            else normal_delivery_allowed
        ),
        "selected_todo": {"todo_id": TODO},
        "execution_preparation": {
            "schema_version": "execution_preparation_v0",
            "todo_id": todo_id,
            "agent_id": AGENT,
            "handoff_mode": "hard_lease",
            "state": state,
            "delivery_allowed": state == "ready",
            "reason_code": "task_lease_missing",
            "claim": {
                "command": "loopx todo claim",
                "command_line": shlex.join(["loopx", *advertised, "--thin"]),
                "cli_args": advertised if cli_args is None else cli_args,
                "host_execution_allowed": host_execution_allowed,
                "postcondition": (
                    "rerun quota should-run and require "
                    "execution_preparation.state=ready"
                ),
            },
        },
    }


class _Completed:
    returncode = 0

    def __init__(self, payload: dict[str, object]) -> None:
        self.stdout = json.dumps(payload, ensure_ascii=False)
        self.stderr = ""


def test_the_advertised_claim_runs_once_before_delivery(tmp_path: Path) -> None:
    registry = tmp_path / "registry.json"
    runtime_root = tmp_path / "runtime"
    project = tmp_path / "project"
    project.mkdir()
    calls: list[tuple[list[str], Path]] = []

    def run(command, *, cwd, timeout):
        calls.append((list(command), cwd))
        return _Completed({"ok": True})

    prepared = builtin_execution_preparation_claim(
        _decision(), registry_path=registry, runtime_root=runtime_root,
        cwd=project, agent_id=AGENT, runner=run,
    )

    assert prepared == TODO
    assert len(calls) == 1
    command, cwd = calls[0]
    assert cwd == project
    assert command[-16:] == [
        "--registry", str(registry), "--runtime-root", str(runtime_root),
        "--format", "json", "todo", "claim", "--goal-id", GOAL,
        "--todo-id", TODO, "--agent-id", AGENT, "--claimed-by", AGENT,
    ]


def test_powershell_launcher_is_invoked_through_pwsh(
    tmp_path: Path, monkeypatch,
) -> None:
    from loopx.command_invocation import shutil as invocation_shutil
    from loopx.control_plane.turn_driver import codex_execution_preparation

    launcher = tmp_path / "loopx.ps1"
    monkeypatch.setattr(
        codex_execution_preparation,
        "current_loopx_cli_argv",
        lambda: [str(launcher), "--cli-bin", str(launcher)],
    )
    monkeypatch.setattr(
        invocation_shutil,
        "which",
        lambda command: "pwsh" if command == "pwsh" else None,
    )
    calls = []

    def run(command, *, cwd, timeout):
        calls.append(list(command))
        return _Completed({"ok": True})

    assert builtin_execution_preparation_claim(
        _decision(), agent_id=AGENT,
        registry_path=tmp_path / "registry.json",
        runtime_root=tmp_path / "runtime", cwd=tmp_path, runner=run,
    ) == TODO
    assert calls == [[
        "pwsh", "-NoLogo", "-NoProfile", "-File", str(launcher),
        "--cli-bin", str(launcher), "--registry", str(tmp_path / "registry.json"),
        "--runtime-root", str(tmp_path / "runtime"), "--format", "json",
        "todo", "claim", "--goal-id", GOAL, "--todo-id", TODO,
        "--agent-id", AGENT, "--claimed-by", AGENT,
    ]]


@pytest.mark.parametrize(
    "state, host_execution_allowed",
    [("ready", True), ("claim_required", False), ("selection_required", True)],
)
def test_preparation_this_adapter_cannot_own_stays_a_typed_wait(
    tmp_path: Path, state: str, host_execution_allowed: bool,
) -> None:
    def run(command, *, cwd, timeout):  # pragma: no cover - must not run
        raise AssertionError(f"unexpected claim: {command}")

    assert builtin_execution_preparation_claim(
        _decision(state=state, host_execution_allowed=host_execution_allowed),
        registry_path=tmp_path / "registry.json", runtime_root=tmp_path / "runtime",
        cwd=tmp_path, agent_id=AGENT, runner=run,
    ) is None


@pytest.mark.parametrize(
    "cli_args, should_run, todo_id",
    [
        (["todo", "claim", "--goal-id", GOAL, "--todo-id", TODO,
          "--agent-id", "agent-b", "--claimed-by", "agent-b"], True, TODO),
        (["todo", "claim"], True, TODO),
        (None, False, TODO),
        (None, True, "todo_other"),
    ],
)
def test_only_the_exact_advertised_claim_is_executed(
    tmp_path: Path, cli_args: list[str] | None, should_run: bool, todo_id: str,
) -> None:
    def run(command, *, cwd, timeout):  # pragma: no cover - must not run
        raise AssertionError(f"unexpected claim: {command}")

    assert builtin_execution_preparation_claim(
        _decision(cli_args=cli_args, should_run=should_run, todo_id=todo_id),
        registry_path=tmp_path / "registry.json", runtime_root=tmp_path / "runtime",
        cwd=tmp_path, agent_id=AGENT, runner=run,
    ) is None


@pytest.mark.parametrize(
    "normal_delivery_allowed, decision_agent_id",
    [(True, AGENT), (False, "agent-b")],
)
def test_inconsistent_decision_identity_is_not_claimed(
    tmp_path: Path, normal_delivery_allowed: bool, decision_agent_id: str,
) -> None:
    def run(command, *, cwd, timeout):  # pragma: no cover - must not run
        raise AssertionError(f"unexpected claim: {command}")

    assert builtin_execution_preparation_claim(
        _decision(
            normal_delivery_allowed=normal_delivery_allowed,
            decision_agent_id=decision_agent_id,
        ),
        registry_path=tmp_path / "registry.json", runtime_root=tmp_path / "runtime",
        cwd=tmp_path, agent_id=AGENT, runner=run,
    ) is None


def test_a_timed_out_claim_surfaces_as_preparation_failure(tmp_path: Path) -> None:
    def run(command, *, cwd, timeout):
        raise subprocess.TimeoutExpired(command, timeout)

    with pytest.raises(ExecutionPreparationClaimFailed) as refused:
        builtin_execution_preparation_claim(
                _decision(), registry_path=tmp_path / "registry.json",
            runtime_root=tmp_path / "runtime", cwd=tmp_path, agent_id=AGENT, runner=run,
        )

    assert refused.value.code == "turn_execution_preparation_claim_failed"
    assert TODO in str(refused.value)


def test_a_refused_claim_surfaces_the_atomic_authority_reason(tmp_path: Path) -> None:
    def run(command, *, cwd, timeout):
        return _Completed({
            "ok": False,
            "reason": "Todo claimed_by does not grant this actor update authority",
            "reason_code": "update_owner_mismatch",
        })

    with pytest.raises(ExecutionPreparationClaimFailed) as refused:
        builtin_execution_preparation_claim(
                _decision(), registry_path=tmp_path / "registry.json",
            runtime_root=tmp_path / "runtime", cwd=tmp_path, agent_id=AGENT, runner=run,
        )

    assert refused.value.code == "turn_execution_preparation_claim_failed"
    assert "Todo claimed_by does not grant this actor update authority" in str(refused.value)
    assert TODO in str(refused.value)


def _identity_decision(**changes: object) -> dict[str, object]:
    decision = _decision()
    preparation = decision["execution_preparation"]
    selected = decision["selected_todo"]
    assert isinstance(preparation, dict) and isinstance(selected, dict)
    decision["goal_id"] = changes.get("goal_id", GOAL)
    decision["agent_id"] = changes.get("decision_agent_id", AGENT)
    preparation["agent_id"] = changes.get("preparation_agent_id", AGENT)
    preparation["todo_id"] = changes.get("todo_id", TODO)
    selected["todo_id"] = changes.get("selected_todo_id", TODO)
    if "selected_agent_id" in changes:
        selected["agent_id"] = changes["selected_agent_id"]
    if "identity_agent_id" in changes:
        decision["agent_identity"] = {"agent_id": changes["identity_agent_id"]}
    return decision


@pytest.mark.parametrize(
    "changes",
    [
        {"goal_id": f" {GOAL}"},
        {"preparation_agent_id": f" {AGENT}"},
        {"todo_id": f" {TODO}"},
        {"selected_todo_id": f"{TODO} "},
        {"decision_agent_id": f" {AGENT}"},
        {"selected_agent_id": f"{AGENT} "},
        {"identity_agent_id": "agent-b"},
        {"decision_agent_id": "agent-b"},
        {"goal_id": 7},
        {"todo_id": None},
    ],
)
def test_an_identity_that_would_change_the_claim_is_not_normalized(
    tmp_path: Path, changes: dict[str, object],
) -> None:
    def run(command, *, cwd, timeout):  # pragma: no cover - must not run
        raise AssertionError(f"unexpected claim: {command}")

    assert builtin_execution_preparation_claim(
        _identity_decision(**changes), agent_id=AGENT,
        registry_path=tmp_path / "registry.json", runtime_root=tmp_path / "runtime",
        cwd=tmp_path, runner=run,
    ) is None


def test_a_call_for_another_agent_does_not_claim(tmp_path: Path) -> None:
    def run(command, *, cwd, timeout):  # pragma: no cover - must not run
        raise AssertionError(f"unexpected claim: {command}")

    assert builtin_execution_preparation_claim(
        _decision(), agent_id="agent-b",
        registry_path=tmp_path / "registry.json", runtime_root=tmp_path / "runtime",
        cwd=tmp_path, runner=run,
    ) is None


def test_matching_identity_contracts_still_run_the_exact_claim(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def run(command, *, cwd, timeout):
        calls.append(list(command))
        return _Completed({"ok": True})

    assert builtin_execution_preparation_claim(
        _identity_decision(selected_agent_id=AGENT, identity_agent_id=AGENT),
        agent_id=AGENT, registry_path=tmp_path / "registry.json",
        runtime_root=tmp_path / "runtime", cwd=tmp_path, runner=run,
    ) == TODO
    assert calls[0][-10:] == [
        "todo", "claim", "--goal-id", GOAL, "--todo-id", TODO,
        "--agent-id", AGENT, "--claimed-by", AGENT,
    ]


def test_a_legacy_unstarted_cadence_reservation_recovers_without_a_second_start(tmp_path: Path) -> None:
    from loopx.cli_commands.turn_cadence import managed_cadence_start
    from loopx.control_plane.effect_runtime import effect_runtime_result

    runtime = tmp_path / "cadence-runtime"
    effect_runtime_result("quota.automation_cadence.manage", {
        "runtime_root": str(runtime), "goal_id": GOAL, "agent_id": AGENT,
        "operation": "configure", "min_interval_minutes": 1440, "expected_revision": 0,
        "owner_reference": "fixture-owner", "execute": True,
    })
    old = managed_cadence_start(runtime_root=runtime, goal_id=GOAL, agent_id=AGENT,
                               automation_id=None, manual_reason=None)
    attempt = {"turn_key": "sha256:" + "a" * 64, "attempt": 1}
    first = old.admit(attempt)
    assert first["admitted"] is True and first["reserved"] is True
    migrated = managed_cadence_start(runtime_root=runtime, goal_id=GOAL, agent_id=AGENT,
        automation_id=None, manual_reason=None, request_id=f"{GOAL}:{AGENT}:{TODO}:original-turn")
    recovered = migrated.admit(attempt)
    assert recovered["admitted"] is True and recovered["resumed"] is True
    migrated.confirm()
    duplicate = migrated.admit(attempt)
    assert duplicate["admitted"] is False and duplicate["reason"] == "duplicate_or_stale_trigger"


def test_unconsumed_preparation_refusal_names_the_advertised_claim() -> None:
    from loopx.control_plane.turn_driver.codex_execution_preparation import (
        unconsumed_preparation_refusal,
    )

    decision = _decision()
    refusal = unconsumed_preparation_refusal(decision, goal_id=GOAL, agent_id=AGENT)
    assert refusal is not None
    assert refusal.code == "turn_execution_preparation_claim_not_consumed"
    assert refusal.payload["todo_id"] == TODO
    assert refusal.payload["claim_command"] == decision["execution_preparation"]["claim"]["command_line"]


def test_unconsumed_preparation_refusal_leaves_other_states_alone() -> None:
    from loopx.control_plane.turn_driver.codex_execution_preparation import (
        unconsumed_preparation_refusal,
    )

    assert unconsumed_preparation_refusal(_decision(state="ready"), goal_id=GOAL, agent_id=AGENT) is None
    assert unconsumed_preparation_refusal({"ok": True}, goal_id=GOAL, agent_id=AGENT) is None


@pytest.mark.parametrize(
    "decision, goal_id, agent_id, altered_command", [
        (_decision(host_execution_allowed=False), GOAL, AGENT, None),
        (_decision(todo_id="todo_other"), GOAL, AGENT, None),
        (_decision(), "goal-other", AGENT, None),
        (_decision(), GOAL, "agent-b", None),
        (_decision(), GOAL, AGENT, "loopx todo claim --goal-id goal-other --thin"),
    ],
)
def test_unconsumed_preparation_refusal_never_advertises_an_unverified_claim(
    decision, goal_id, agent_id, altered_command,
) -> None:
    from loopx.control_plane.turn_driver.codex_execution_preparation import (
        unconsumed_preparation_refusal,
    )
    if altered_command:
        decision["execution_preparation"]["claim"]["command_line"] = altered_command
    refusal = unconsumed_preparation_refusal(decision, goal_id=goal_id, agent_id=agent_id)
    assert refusal is not None
    assert "claim_command" not in refusal.payload and "next_step" not in refusal.payload


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("output_format", ["default", "json"])
def test_run_once_refuses_typed_when_the_builtin_claim_is_not_consumed(
    tmp_path: Path, monkeypatch, provider: str, output_format: str,
) -> None:
    import contextlib
    import io

    from loopx.cli import main
    from loopx.control_plane.turn_driver import codex_execution_preparation
    from test_loopx_turn_codex_cli import _fake_codex
    from test_loopx_turn_driver import _write_live_fixture

    project, runtime, registry = _write_live_fixture(
        tmp_path, provider=provider, handoff_mode="hard_lease",
    )
    native, marker = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(marker))
    declined = []
    monkeypatch.setattr(
        codex_execution_preparation,
        "builtin_execution_preparation_claim",
        lambda decision, **kwargs: declined.append(decision["execution_preparation"]["state"]),
    )
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = main([
            "--registry", str(registry), "--runtime-root", str(runtime),
            *(["--format", "json"] if output_format == "json" else []),
            "turn", "run-once", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
            "--host", "codex-cli", "--project", str(project), "--codex-bin", str(native),
            "--codex-sandbox", "read-only", "--no-global-sync", "--iteration-context", "fresh",
            "--timeout-seconds", "15", "--execute",
        ])
    rendered = output.getvalue()
    claim_command = (
        "loopx todo claim --goal-id loopx-turn-fixture --todo-id todo_fixture0001 "
        "--agent-id codex-fixture --claimed-by codex-fixture --thin"
    )
    assert code == 1, rendered
    assert declined == ["claim_required"], rendered
    if output_format == "json":
        packet = json.loads(rendered)
        assert packet["schema_version"] == "loopx_turn_execution_v0"
        assert packet["ok"] is False and packet["executed"] is False
        assert packet["status"] == "execution_preparation_required"
        assert packet["error_code"] == "turn_execution_preparation_claim_not_consumed"
        assert packet["claim_command"] == claim_command
        assert "execution_preparation.state is ready" in packet["next_step"]
        assert not any(packet["effects"].values())
        assert "journal_ref" not in packet
    else:
        assert rendered.startswith("# LoopX Turn Run Once\n")
        assert "- status: execution_preparation_required" in rendered
        assert "- reason: turn_execution_preparation_claim_not_consumed" in rendered
        assert f"- claim_command: {claim_command}" in rendered
        assert "execution_preparation.state is ready" in rendered
        assert "- host_invoked: False" in rendered
        assert "- quota_spent: False" in rendered
    assert not marker.exists(), "the Host must not be invoked on a refused preparation"


def test_managed_cadence_start_enters_effect_runtime_request_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.cli_commands.turn_cadence import managed_cadence_start
    from loopx.control_plane import effect_runtime

    runtime = tmp_path / "cadence-scope-runtime"
    effect_runtime.effect_runtime_result("quota.automation_cadence.manage", {
        "runtime_root": str(runtime), "goal_id": GOAL, "agent_id": AGENT,
        "operation": "configure", "min_interval_minutes": 1440, "expected_revision": 0,
        "owner_reference": "fixture-owner", "execute": True,
    })

    real_request = effect_runtime.effect_runtime_request
    seen: list[tuple[str, object]] = []

    def spy_request(method, payload, **kwargs):
        seen.append((method, effect_runtime._REQUEST_RUNTIME_REVISION.get()))
        return real_request(method, payload, **kwargs)

    monkeypatch.setattr(effect_runtime, "effect_runtime_request", spy_request)
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None

    old = managed_cadence_start(
        runtime_root=runtime, goal_id=GOAL, agent_id=AGENT,
        automation_id=None, manual_reason=None,
    )
    attempt = {"turn_key": "sha256:" + "b" * 64, "attempt": 1}
    first = old.admit(attempt)
    assert first["admitted"] is True and first["reserved"] is True
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None

    migrated = managed_cadence_start(
        runtime_root=runtime, goal_id=GOAL, agent_id=AGENT,
        automation_id=None, manual_reason=None, request_id=f"{GOAL}:{AGENT}:{TODO}:scope-turn",
    )
    recovered = migrated.admit(attempt)
    assert recovered["admitted"] is True and recovered["resumed"] is True
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    assert len(seen) == 3
    assert id(seen[1][1]) == id(seen[2][1])
    assert id(seen[0][1]) != id(seen[1][1])

    migrated.confirm()
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    assert [m for m, _ in seen] == [
        "quota.automation_cadence.admit",
        "quota.automation_cadence.admit",
        "quota.automation_cadence.admit",
        "quota.automation_cadence.confirm_start",
    ]
    assert all(scope is not None for _, scope in seen)
