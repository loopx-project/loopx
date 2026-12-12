"""Typed tests for the managed-step consumer of same-Turn continuation.

Each test drives ``decide_managed_step`` off a journal shaped exactly as
``loopx turn run-once`` leaves one after a retryable host failure, paired with a
fresh ``loopx_turn_envelope_v0`` decision. The reader must stay pure: it grants
no execution authority, never spends or writes, and treats the Turn journal as
the sole authority for the attempt budget.
"""

from __future__ import annotations

from typing import Any

import pytest

from loopx.control_plane.turn_driver import (
    LOOPX_TURN_RESULT_SCHEMA_VERSION,
    LoopXTurnResultKind,
    build_loopx_turn_transaction_plan,
    validate_loopx_turn_receipt,
)
from loopx.control_plane.turn_driver.host_failure import build_host_failure_record
from loopx.control_plane.turn_driver.managed_step import (
    LOOPX_TURN_MANAGED_STEP_SCHEMA_VERSION,
    decide_managed_step,
)
from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime


@pytest.fixture(autouse=True, scope="module")
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="loopx-turn-managed-"):
        yield

GOAL_ID = "goal-managed-step"
AGENT_ID = "agent-managed-step"
TODO_ID = "todo-managed-step"


def _lineage() -> dict[str, str]:
    return {"goal_id": GOAL_ID, "agent_id": AGENT_ID, "todo_id": TODO_ID}


def _plan() -> dict[str, Any]:
    """A stored Turn plan shaped as ``build_loopx_turn_plan`` returns it."""

    transaction = build_loopx_turn_transaction_plan(
        planned=True,
        lineage=_lineage(),
        host="dsh",
        execution_mode="interactive-visible",
        session_action="resume",
    )
    return {"transaction": transaction}


def _failed_journal(
    *,
    kind: str = "provider_capacity",
    attempt: int = 1,
    result_kind: LoopXTurnResultKind = LoopXTurnResultKind.HOST_FAILURE,
    status: str = "failed",
    lineage: dict[str, str] | None = None,
) -> dict[str, Any]:
    transaction = build_loopx_turn_transaction_plan(
        planned=True,
        lineage=_lineage() if lineage is None else lineage,
        host="dsh",
        execution_mode="interactive-visible",
        session_action="resume",
    )
    plan = {"transaction": transaction, "turn_envelope": {
        **(_lineage() if lineage is None else lineage),
        "action": {"selected_todo": {"todo_id": (_lineage() if lineage is None else lineage)["todo_id"]}},
    }}
    failure_kind = result_kind in {
        LoopXTurnResultKind.HOST_FAILURE,
        LoopXTurnResultKind.VALIDATION_FAILED,
        LoopXTurnResultKind.WRITEBACK_FAILED,
        LoopXTurnResultKind.QUOTA_SPEND_FAILED,
    }
    if failure_kind:
        completed: list[str] = []
        result: dict[str, Any] = {
            "schema_version": LOOPX_TURN_RESULT_SCHEMA_VERSION,
            "turn_key": transaction["turn_key"],
            "result_kind": result_kind.value,
            "completed_phases": completed,
            "failed_phase": "host_execute",
        }
    else:
        completed = ["host_execute", "typed_result", "validation"]
        result = {
            "schema_version": LOOPX_TURN_RESULT_SCHEMA_VERSION,
            "turn_key": transaction["turn_key"],
            "result_kind": result_kind.value,
            "completed_phases": completed,
        }
    receipt = validate_loopx_turn_receipt(transaction, result)
    assert receipt["ok"] is True, receipt
    journal: dict[str, Any] = {
        "schema_version": "loopx_turn_journal_v0",
        "goal_id": (_lineage() if lineage is None else lineage)["goal_id"],
        "status": status,
        "turn_key": transaction["turn_key"],
        "result_kind": result_kind.value,
        "plan": plan,
        "receipt": receipt,
        "completed_phases": completed,
        "host_attempt_count": attempt,
    }
    if result_kind is LoopXTurnResultKind.HOST_FAILURE:
        journal["host_failure"] = build_host_failure_record(kind, attempt=attempt)
    return journal


def _envelope(
    *,
    should_run: bool = True,
    effective_action: str = "deliver",
    selected_todo_id: str | None = TODO_ID,
    user_action_required: bool = False,
    lineage: dict[str, str] | None = None,
    predecessor_turn_key: str | None = None,
) -> dict[str, Any]:
    lin = _lineage() if lineage is None else lineage
    envelope: dict[str, Any] = {
        "schema_version": "loopx_turn_envelope_v0",
        "goal_id": lin["goal_id"],
        "agent_id": lin["agent_id"],
        "should_run": should_run,
        "effective_action": effective_action,
        "action_signature": {"matches": True, "source_hash": "sha256:test", "envelope_hash": "sha256:test"},
        "compaction": {"within_budget": True},
        "action": {
            "delivery_allowed": True,
            "must_attempt": True,
            "quiet_noop_allowed": False,
            "selected_todo": (
                {"todo_id": selected_todo_id} if selected_todo_id else None
            ),
        },
        "user": {"action_required": user_action_required},
    }
    if predecessor_turn_key is not None:
        envelope["predecessor_turn_key"] = predecessor_turn_key
    return envelope


def _decide(
    journal: dict[str, Any],
    *,
    envelope: dict[str, Any] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Decide one managed step, binding the fresh decision to the receipt."""

    return decide_managed_step(
        journal,
        (
            _envelope(predecessor_turn_key=str(journal["turn_key"]))
            if envelope is None
            else envelope
        ),
        goal_id=GOAL_ID,
        agent_id=AGENT_ID,
        turn_key=str(journal["turn_key"]),
        **kwargs,
    )


def test_retryable_failure_with_budget_returns_wait_with_typed_continuation() -> None:
    journal = _failed_journal(kind="provider_capacity", attempt=1)

    payload = _decide(journal)

    assert payload["schema_version"] == LOOPX_TURN_MANAGED_STEP_SCHEMA_VERSION
    assert payload["disposition"] == "wait"
    assert payload["turn_key"] == journal["turn_key"]
    assert payload["attempt"] == 1
    continuation = payload["retry_continuation"]
    assert continuation == {
        "same_turn": True,
        "retry_failed_turn": True,
        "strategy": "same_configuration",
        "retry_after_seconds": 30,
        "attempt": 1,
        "max_attempts": 3,
        "fresh_envelope_required": True,
        "model_fallback_allowed": False,
    }
    assert payload["max_attempts"] == 3


def test_exhausted_budget_requests_repair_instead_of_waiting() -> None:
    journal = _failed_journal(kind="provider_capacity", attempt=3)

    payload = _decide(journal)

    assert payload["disposition"] == "repair"
    assert "retry_continuation" not in payload
    assert payload["attempt"] == 3


def test_non_retryable_failure_is_refused_before_the_controller() -> None:
    journal = _failed_journal(kind="auth_failed", attempt=1)

    with pytest.raises(ValueError, match="not retryable"):
        _decide(journal)


def test_committed_journal_is_not_a_managed_step_input() -> None:
    journal = _failed_journal(
        result_kind=LoopXTurnResultKind.VALIDATED_PROGRESS,
        status="committed",
    )

    with pytest.raises(ValueError, match="failed Turn journal"):
        _decide(journal)


def test_forged_observed_attempt_is_refused() -> None:
    journal = _failed_journal(kind="provider_capacity", attempt=1)

    with pytest.raises(ValueError, match="observed_attempt disagrees"):
        _decide(journal, observed_attempt=99)


def test_forged_observed_max_attempts_is_refused() -> None:
    journal = _failed_journal(kind="provider_capacity", attempt=1)

    with pytest.raises(ValueError, match="observed_max_attempts disagrees"):
        _decide(journal, observed_max_attempts=99)


def test_matching_observation_is_accepted() -> None:
    journal = _failed_journal(kind="rate_limited", attempt=2)

    payload = _decide(journal, observed_attempt=2, observed_max_attempts=3)

    assert payload["disposition"] == "wait"
    # Backoff doubles per attempt off the policy base (60s for rate_limited).
    assert payload["retry_continuation"]["retry_after_seconds"] == 120


def test_observation_must_be_a_positive_integer() -> None:
    journal = _failed_journal(kind="provider_capacity", attempt=1)

    with pytest.raises(ValueError, match="positive integer"):
        _decide(journal, observed_attempt=0)
    with pytest.raises(ValueError, match="positive integer"):
        _decide(journal, observed_attempt=True)
    with pytest.raises(ValueError, match="positive integer"):
        _decide(journal, observed_attempt=1.0)


@pytest.mark.parametrize("field", ["host_attempt_count", "failure_attempt"])
def test_json_transport_preserves_python_integer_qualification(field):
    journal = _failed_journal()
    if field == "host_attempt_count":
        journal[field] = 1.0
    else:
        journal["host_failure"]["attempt"] = 1.0
    with pytest.raises(ValueError, match="positive integer|invalid attempt"):
        _decide(journal)


def test_large_attempts_keep_exact_equality_and_readback():
    attempt = 2**60 + 1
    journal = _failed_journal()
    # The native producer computes exponential backoff before capping it. This
    # fixture tests the transport's integer identity without that unrelated cost.
    journal["host_attempt_count"] = attempt
    journal["host_failure"]["attempt"] = attempt
    journal["host_failure"]["retry"]["backoff_seconds"] = 300
    assert _decide(journal)["attempt"] == attempt
    from loopx.control_plane.turn_driver.loop_controller import (
        ValidatedTurnReceipt, decide_loop_disposition,
    )

    receipt = ValidatedTurnReceipt.from_execution({
        "schema_version": "loopx_turn_execution_v0", "status": "failed",
        "result_kind": "host_failure", "receipt": journal["receipt"],
        "host_failure": journal["host_failure"],
    })
    assert receipt.host_failure["attempt"] == attempt
    assert decide_loop_disposition(
        turn_receipt=receipt, quota_decision=_envelope(),
        predecessor_turn_key=journal["turn_key"],
    )["disposition"] == "repair"
    journal["host_attempt_count"] = attempt - 1
    with pytest.raises(ValueError, match="host_failure attempt disagrees"):
        _decide(journal)


def test_journal_attempt_divergence_is_refused() -> None:
    """The two persisted attempt fields must agree, in both directions.

    The executor increments ``host_attempt_count`` while the controller reads
    ``host_failure.attempt`` for the retry ceiling. A journal that reports one
    value at the top level and another inside the typed failure would present
    ``3/3`` while still authorizing a retry, so it must fail closed.
    """

    consumed = _failed_journal(kind="provider_capacity", attempt=3)
    consumed["host_failure"] = build_host_failure_record("provider_capacity", attempt=1)

    with pytest.raises(ValueError, match="host_failure attempt disagrees"):
        _decide(consumed)

    # The opposite direction is refused the same way: a nested attempt ahead of
    # the journal's own counter.
    ahead = _failed_journal(kind="provider_capacity", attempt=1)
    ahead["host_failure"] = build_host_failure_record("provider_capacity", attempt=3)

    with pytest.raises(ValueError, match="host_failure attempt disagrees"):
        _decide(ahead)

    # An agreeing journal still decides normally, so the binding is not a blanket
    # rejection of the retryable path.
    agreeing = _failed_journal(kind="provider_capacity", attempt=1)
    decided = _decide(agreeing)
    assert decided["disposition"] == "wait"
    assert decided["attempt"] == 1


def test_foreign_lineage_is_refused() -> None:
    journal = _failed_journal(
        lineage={"goal_id": "other-goal", "agent_id": AGENT_ID, "todo_id": TODO_ID}
    )

    with pytest.raises(ValueError, match="lineage does not match"):
        _decide(journal)


def test_historical_recovery_audit_does_not_override_current_journal() -> None:
    journal = _failed_journal(kind="provider_capacity", attempt=1)
    journal["recovery_audit"] = {
        "schema_version": "loopx_turn_recovery_audit_v0",
        "planned": {
            "schema_version": "loopx_turn_recovery_decision_v0",
            "action": "blocked",
            "can_continue": False,
            "resume_from": None,
            "reinvoke_host": False,
            "reason": "journal consistency violation",
            "retry_failed": True,
            "checks": [],
        },
        "actual": {
            "status": "finished",
            "journal_status": "failed",
            "completed_phases": [],
            "host_invoked": True,
        },
    }

    assert _decide(journal)["disposition"] == "wait"
    # The inverse matters too: a previous success audit cannot admit a now
    # inconsistent journal. The TS owner independently defines phase order.
    journal["recovery_audit"]["planned"]["action"] = "continue"
    journal["completed_phases"] = ["quota_spend"]
    with pytest.raises(ValueError, match="completed_phases_not_ordered_prefix"):
        _decide(journal)


@pytest.mark.parametrize("mutation", ["goal", "receipt_key", "settlement"])
def test_current_journal_uses_canonical_identity_checks(mutation):
    journal = _failed_journal()
    if mutation == "goal":
        journal["goal_id"] = "other-goal"
    elif mutation == "receipt_key":
        journal["receipt"]["turn_key"] = "sha256:" + "0" * 64
    else:
        journal["plan"]["transaction"]["settlement_plan"]["identity"]["effect_id"] = "invalid"
    with pytest.raises(ValueError, match="replay is blocked"):
        _decide(journal)


def test_fresh_decision_must_agree_on_goal_and_agent_lineage() -> None:
    journal = _failed_journal(kind="provider_capacity", attempt=1)
    foreign = _envelope(
        lineage={"goal_id": "other-goal", "agent_id": AGENT_ID, "todo_id": TODO_ID}
    )

    with pytest.raises(ValueError, match="fresh decision goal_id"):
        _decide(journal, envelope=foreign)


def test_managed_step_never_spends_or_writes() -> None:
    """The reader is pure: no effects, no host invocation, no quota spend."""

    journal = _failed_journal(kind="provider_capacity", attempt=1)

    payload = _decide(journal)

    for forbidden in ("effects", "quota_slot_spend_count", "host_invoked", "writeback"):
        assert forbidden not in payload
    # A wait decision must not carry any field that could be mistaken for
    # authority to execute now.
    assert "accepted_turn_keys" not in payload
    assert payload["disposition"] == "wait"


def test_reconcile_accepts_omitted_observations() -> None:
    journal = _failed_journal(kind="provider_capacity", attempt=1)

    assert _decide(journal, observed_attempt=None, observed_max_attempts=None)["disposition"] == "wait"


def test_receipt_from_journal_projects_lineage_and_kind() -> None:
    journal = _failed_journal(kind="provider_capacity", attempt=1)

    payload = _decide(journal)
    assert payload["lineage"]["todo_id"] == TODO_ID
    assert payload["retry_continuation"]["attempt"] == 1
    assert "provider_capacity" in payload["reason"]


def test_journal_without_stored_plan_is_refused() -> None:
    journal = _failed_journal(kind="provider_capacity", attempt=1)
    journal.pop("plan")

    with pytest.raises(TypeError, match="no stored plan"):
        _decide(journal)


def test_journal_turn_key_mismatch_is_refused() -> None:
    journal = _failed_journal(kind="provider_capacity", attempt=1)
    journal["turn_key"] = "sha256:" + "0" * 64

    with pytest.raises(ValueError, match="turn_key"):
        _decide(journal)


def test_shared_decision_owner_binds_both_turn_owners_to_one_set_of_inputs(monkeypatch) -> None:
    """``run-once`` and ``managed-step`` must resolve through the shared owner.

    A registry that declares ``common_runtime_root`` while the command omits
    ``--runtime-root`` passes ``None`` as the raw argument, so the activation
    check must receive the resolved root instead. Deriving the status, the
    scheduler context or the capability hooks per command would additionally
    let the two owners disagree about the current governing decision.
    """

    import argparse
    from pathlib import Path

    from loopx.cli_commands import turn_decision

    roots: list[object] = []
    captured: list[dict[str, Any]] = []
    status_payload = {
        "ok": True,
        "attention_queue": {"items": []},
        "run_history": {"goals": []},
    }

    def _projector(**_kwargs: object) -> dict[str, object]:
        return {"schema_version": "lark_event_inbox_urgency_v0"}

    def _record_projector(*, runtime_root_arg):
        roots.append(runtime_root_arg)
        return _projector

    def _record_decision(payload, **kwargs):
        captured.append({"status_payload": payload, **kwargs})
        return {"selected_todo": None}

    monkeypatch.setattr(
        turn_decision, "build_lark_operator_inbox_urgency_projector", _record_projector
    )
    monkeypatch.setattr(
        turn_decision, "build_live_quota_should_run_decision", _record_decision
    )
    monkeypatch.setattr(
        turn_decision,
        "collect_turn_status_payload",
        lambda *_args, **_kwargs: status_payload,
    )
    args = argparse.Namespace(
        goal_id=GOAL_ID,
        agent_id="agent-a",
        host="codex-cli",
        execution_mode=None,
        scheduler_owner=None,
        available_capabilities=[],
    )
    resolved_root = Path("/tmp/registry-scoped-runtime-root")
    registry_path = Path("/tmp/registry.json")
    owner = turn_decision.build_fresh_turn_decision_owner(
        args,
        registry_path=registry_path,
        runtime_root=resolved_root,
        runtime_root_arg=None,
    )

    assert owner.resolve() == {"selected_todo": None}
    assert captured[-1]["status_payload"] is status_payload
    assert (
        captured[-1]["scheduler_execution_context"] is owner.scheduler_execution_context
    )
    assert (
        captured[-1]["operator_inbox_urgency_projector"]
        is owner.operator_inbox_urgency_projector
    )
    assert captured[-1]["route_source"] == turn_decision.TURN_DECISION_ROUTE_SOURCE

    envelopes: list[object] = []

    def _record_envelope(decision, *, scheduler_execution_context):
        envelopes.append((decision, scheduler_execution_context))
        return {"schema_version": "loopx_turn_envelope_v1"}

    monkeypatch.setattr(turn_decision, "compose_turn_decision", _record_envelope)
    turn_decision.build_fresh_envelope_for_managed_step(
        args,
        registry_path=registry_path,
        runtime_root=resolved_root,
        runtime_root_arg=None,
    )
    assert captured[-1]["status_payload"] is status_payload
    assert len(envelopes) == 1
    signed_decision, signed_context = envelopes[0]
    assert signed_decision == {"selected_todo": None}
    assert signed_context == captured[-1]["scheduler_execution_context"]
    assert roots == [resolved_root, resolved_root], (
        "both Turn owners must receive the resolved runtime root, not the raw "
        f"argument that is None when the registry declares common_runtime_root: {roots}"
    )


@pytest.mark.parametrize(
    ("provider", "invalid_result", "binding_change"),
    [
        ("file", "non_object", "none"),
        ("sqlite", "malformed_json", "none"),
        ("file", "decoder_rejected", "none"),
        ("sqlite", "missing_evidence", "none"),
        ("file", "non_object", "before_retry"),
        ("sqlite", "non_object", "before_launch"),
    ],
    ids=[
        "file-non-object",
        "sqlite-malformed-json",
        "file-decoder-rejected",
        "sqlite-missing-evidence",
        "file-binding-before-retry",
        "sqlite-binding-before-launch",
    ],
)
def test_native_cli_retry_after_invalid_final_result(tmp_path, monkeypatch, provider, invalid_result, binding_change):
    import json
    import sys

    from loopx.cli_commands import turn_run_once
    from loopx.control_plane.runtime.document_io import atomic_write_private_json
    from loopx.control_plane.turn_driver import load_turn_journal, turn_journal_path
    from loopx.control_plane.turn_driver.session_recovery import native_session_digest
    from tests.capabilities.test_pr_wait_observation import _invoke_turn
    from tests.test_loopx_turn_codex_cli import _fake_codex, _session_files
    from tests.test_loopx_turn_driver import _write_live_fixture

    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    executable, invocations = _fake_codex(tmp_path)
    final_text = '"text": json.dumps(result)'
    source = executable.read_text()
    assert source.count(final_text) == 1
    executable.write_text(source.replace(
        final_text, '"text": os.environ.get("FAKE_CODEX_RAW_FINAL", json.dumps(result))',
    ))
    monkeypatch.setenv("FAKE_CODEX_LOG", str(invocations))
    expected_reason = {
        "non_object": "codex_cli_final_result_not_object",
        "malformed_json": "codex_cli_final_result_missing",
        "decoder_rejected": "codex_cli_final_result_missing",
        "missing_evidence": "codex_material_result_missing_evidence",
    }[invalid_result]
    if invalid_result == "missing_evidence":
        monkeypatch.setenv("FAKE_CODEX_RESULT_FIELDS", json.dumps({"work_evidence": None}))
    else:
        raw_final = {
            "non_object": "[]",
            "malformed_json": "{",
            "decoder_rejected": '{"decoder_fixture": true}',
        }[invalid_result]
        monkeypatch.setenv("FAKE_CODEX_RAW_FINAL", raw_final)
        if invalid_result == "decoder_rejected":
            original_loads = json.loads

            def reject_final_text(value, *args, **kwargs):
                if value == raw_final:
                    raise RecursionError("synthetic decoder limit")
                return original_loads(value, *args, **kwargs)

            monkeypatch.setattr(json, "loads", reject_final_text)
    prompt = tmp_path / "fixture-prompt"
    monkeypatch.setenv("FAKE_CODEX_PROMPT_CAPTURE", str(prompt))
    command = [
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--host", "codex-cli", "--codex-bin", str(executable), "--project", str(project),
        "--session-scope", "todo",
        "--validation-command-json", json.dumps([sys.executable, "-c", "raise SystemExit(0)"]),
        "--no-global-sync", "--execute",
    ]
    code, failed = _invoke_turn([
        *command, "--todo-id", "todo_fixture0001", "--turn-instance-id", "invalid-final-result",
    ])
    assert code == 1 and failed["reason"] == expected_reason, failed
    key = failed["resume_turn_key"]
    journal_path = turn_journal_path(runtime, goal_id="loopx-turn-fixture", turn_key=key)
    failed_journal = load_turn_journal(journal_path)
    assert failed_journal["plan"]["session"]["action"] == "start_new"
    assert failed["effects"]["quota_spent"] is False

    binding_path, = _session_files(runtime)
    original = json.loads(binding_path.read_text())
    witness = failed_journal["host_recovery"]
    assert witness is not None and witness["kind"] == "resume_session"
    assert witness["native_session_sha256"] == native_session_digest(original["session_id"])

    def replace_binding() -> None:
        atomic_write_private_json(binding_path, {**original, "session_id": "replacement-session"})

    if binding_change == "before_retry":
        replace_binding()
    elif binding_change == "before_launch":
        run_host = turn_run_once.run_codex_cli_host

        def replace_and_launch(request, **options):
            replace_binding()
            return run_host(request, **options)

        monkeypatch.setattr(turn_run_once, "run_codex_cli_host", replace_and_launch)

    monkeypatch.delenv("FAKE_CODEX_RAW_FINAL", raising=False)
    monkeypatch.delenv("FAKE_CODEX_RESULT_FIELDS", raising=False)
    retry = [*command, "--resume-turn-key", key, "--retry-failed-turn"]
    code, committed = _invoke_turn(retry)
    if binding_change != "none":
        assert len(invocations.read_text().splitlines()) == 1, (
            committed["status"], committed["effects"]["quota_spent"],
        )
        assert code != 0 and not committed["effects"]["quota_spent"]
        assert load_turn_journal(journal_path)["host_recovery"] == witness
        again, _ = _invoke_turn(retry)
        assert again != 0 and len(invocations.read_text().splitlines()) == 1
        attempt_count = 1 if binding_change == "before_retry" else 2
        assert load_turn_journal(journal_path)["host_attempt_count"] == attempt_count
        assert json.loads(binding_path.read_text())["session_id"] == "replacement-session"
        return

    assert code == 0 and committed["status"] == "committed", committed
    assert load_turn_journal(journal_path)["host_attempt_count"] == 2
    first, retry = (json.loads(line) for line in invocations.read_text().splitlines())
    assert "resume" not in first and "resume" in retry and "session-fixture-0001" in retry
    assert witness["native_session_sha256"] not in prompt.read_text()
    code, replay = _invoke_turn([*command, "--resume-turn-key", key])
    assert code == 0 and replay["replayed"] and not replay["effects"]["host_invoked"]
    assert len(invocations.read_text().splitlines()) == 2


@pytest.mark.parametrize(
    ("provider", "lost_spend_response", "meter_failed_attempt"),
    [
        ("file", False, False),
        ("sqlite", True, False),
        ("file", True, True),
        ("sqlite", False, True),
    ],
    ids=[
        "file-normal-unmetered",
        "sqlite-lost-spend-unmetered",
        "file-lost-spend-metered",
        "sqlite-normal-metered",
    ],
)
def test_native_cli_retry_and_saved_result_keep_one_original_settlement(
    tmp_path, monkeypatch, provider, lost_spend_response, meter_failed_attempt,
):
    """Real CLI, authority and journal with a deterministic native subprocess.

    A capacity refusal may be observed without effects, an explicit same-Turn
    retry can finish, and a committed spend with a lost response is read back.
    No live model, active Goal or production state participates.
    """
    import json
    import shlex
    import sys

    from loopx.cli_commands import turn_run_once
    from loopx.control_plane.turn_driver import load_turn_journal, turn_journal_path
    from loopx.rollout_event_log import load_rollout_events, rollout_event_log_path
    from loopx.todos import list_goal_todos
    from tests.capabilities.test_pr_wait_observation import _invoke_turn
    from tests.test_loopx_turn_codex_cli import _fake_codex
    from tests.test_loopx_turn_driver import _link_fixture_goal_source, _write_live_fixture

    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    executable, invocations = _fake_codex(tmp_path)
    output = 'result.update(json.loads(os.environ.get("FAKE_CODEX_RESULT_FIELDS", "{}")))'
    assert executable.read_text().count(output) == 1
    source = executable.read_text().replace(
        output, "pathlib.Path('validated-artifact').write_text('independent marker')\n" + output,
    )
    assert "Path('validated-artifact')" in source
    executable.write_text(source)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(invocations))
    monkeypatch.setenv("FAKE_CODEX_FAIL", "1")
    monkeypatch.setenv("FAKE_CODEX_FAILURE_CATEGORY", "capacity-event")
    first_usage = {"input_tokens": 91, "output_tokens": 7, "cache_tokens": 44}
    if meter_failed_attempt:
        monkeypatch.setenv("FAKE_CODEX_TURN_EVENTS", json.dumps([{
            "type": "turn.completed",
            "usage": {"input_tokens": 91, "output_tokens": 7, "cached_input_tokens": 44},
        }]))
    prefix = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]
    run = [*prefix, "turn", "run-once", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--host", "codex-cli", "--codex-bin", str(executable), "--project", str(project),
        "--codex-model", "fixture-model",
        "--validation-command-json", json.dumps([sys.executable, "-c",
            "from pathlib import Path; assert Path('validated-artifact').read_text() == 'independent marker'"]),
        "--no-global-sync", "--execute"]
    code, failed = _invoke_turn([*run, "--todo-id", "todo_fixture0001", "--turn-instance-id", "controller-retry"])
    assert code == 1 and failed["result_kind"] == "host_failure", failed
    turn_key = failed["resume_turn_key"]
    path = turn_journal_path(runtime, goal_id="loopx-turn-fixture", turn_key=turn_key)
    snapshot = path.read_bytes()
    events_path = rollout_event_log_path(runtime, "loopx-turn-fixture")
    events = load_rollout_events(events_path)
    task = list_goal_todos(registry_path=registry, goal_id="loopx-turn-fixture", todo_id="todo_fixture0001")
    shared_runtime, shared_registry = _link_fixture_goal_source(tmp_path, registry)
    linked = ["--registry", str(shared_registry), "--format", "json"]
    inspect = ["turn", "inspect-journal", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--turn-key", turn_key]
    direct_code, direct_inspection = _invoke_turn([*prefix, *inspect])
    linked_code, linked_inspection = _invoke_turn([*linked, *inspect])
    assert direct_code == linked_code == 0 and direct_inspection == linked_inspection
    assert linked_inspection["journal_status"] == "failed"
    failed_usage = linked_inspection["host_attempt_usage"]
    assert failed_usage["recorded_attempts"] == 1
    assert failed_usage["unobserved_attempts"] == int(not meter_failed_attempt)
    observed = failed_usage["measurements"]
    if meter_failed_attempt:
        measurement, = observed
        assert measurement["attempt"] == 1
        assert {key: measurement["usage"][key] for key in first_usage} == first_usage
    else:
        assert not observed
    assert failed["effects"]["quota_spent"] is False

    managed = [*linked, "turn", "managed-step", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--host", "codex-cli", "--turn-key", turn_key]
    code, continuation = _invoke_turn([*managed, "--observed-attempt", "1", "--observed-max-attempts", "3"])
    assert code == 0 and continuation["disposition"] == "wait", continuation
    assert continuation["retry_continuation"]["same_turn"] is True
    assert continuation["retry_continuation"]["retry_after_seconds"] == 30
    code, refused = _invoke_turn([*managed, "--observed-attempt", "2"])
    assert code == 1 and "observed_attempt disagrees" in refused["error"], refused
    assert path.read_bytes() == snapshot
    assert load_rollout_events(events_path) == events
    assert list_goal_todos(registry_path=registry, goal_id="loopx-turn-fixture", todo_id="todo_fixture0001")["todo"] == task["todo"]
    assert len(invocations.read_text().splitlines()) == 1

    monkeypatch.setenv("FAKE_CODEX_FAIL", "0")
    monkeypatch.setenv("FAKE_CODEX_TURN_EVENTS", json.dumps([
        {"type": "turn.started"},
        {"type": "turn.completed", "usage": {"input_tokens": 150, "cached_input_tokens": 12, "output_tokens": 9}},
    ]))
    original_spend = turn_run_once.spend_quota_slot
    lost = []

    agent = ["--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture"]
    turn = ["--turn-instance-id", "controller-retry"]
    guard = [*prefix, "quota", "should-run", *agent, *turn, "--codex-app", "--context-delivery", "off"]

    def lose_response(*args, **kwargs):
        code, pending = _invoke_turn(guard)
        assert code == 0 and pending["effective_action"] == "unsettled_host_turn_recovery"
        result = original_spend(*args, **kwargs)
        if lost_spend_response and not lost:
            assert result["ok"] is True
            lost.append(True)
            raise OSError("synthetic response lost after durable spend")
        return result

    monkeypatch.setattr(turn_run_once, "spend_quota_slot", lose_response)
    run = [*linked, *run[len(prefix):]]
    stopped_turn = [*run[len(linked):], "--turn-instance-id", "linked-stopped-new-turn"]
    if lost_spend_response:
        run.append("--quiet-turn")
    code, committed = _invoke_turn([*run, "--resume-turn-key", turn_key, "--retry-failed-turn"])
    if lost_spend_response:
        assert code == 1 and "synthetic response lost" in json.dumps(committed), committed
        assert lost == [True]
        code, committed = _invoke_turn([*run, "--resume-turn-key", turn_key])
    assert code == 0 and committed["status"] == "committed", json.dumps(committed)
    saved = load_turn_journal(path)
    assert saved["turn_key"] == turn_key and saved["host_attempt_count"] == 2
    assert "resume" in json.loads(invocations.read_text().splitlines()[-1])
    code, inspection = _invoke_turn([*linked, *inspect])
    assert code == 0 and inspection["host_attempt_usage"] == {
        "recorded_attempts": 2, "unobserved_attempts": 2 - len(observed), "measurements": observed,
    }
    assert [receipt["step_kind"] for receipt in saved["settlement_result"]["receipts"]] == [
        "validation", "durable_writeback", "quota_spend"]
    identity = saved["receipt"]["settlement_effect_id"]
    assert all(receipt["effect_id"] == identity for receipt in saved["settlement_result"]["receipts"])
    # A committed debit closes accounting even if this open Todo still owes a checkpoint.
    code, recovery = _invoke_turn(guard)
    assert code == 0 and recovery["effective_action"] == "unsettled_host_turn_recovery"
    assert recovery["normal_delivery_allowed"] is False
    channel = recovery["interaction_contract"]["cli_channel"]
    assert channel["spend_allowed_now"] is False and channel["spend_after_validation"] is False
    command, = channel["next_cli_actions"]
    argv = shlex.split(command)
    code, context = _invoke_turn([*prefix, *argv[argv.index("checkpoint-context"):]])
    assert code == 0 and context["settlement_identity"]["effect_id"] == identity
    refresh = [*prefix, "refresh-state", *agent, "--no-global-sync", "--suppress-external-sinks"]
    if lost_spend_response:
        packet = tmp_path / "checkpoint.json"
        packet.write_text(json.dumps({
            "schema_version": "goal_vision_replan_contract_v0", "state": "vision_patch_proposed",
            "vision_patch": {"acceptance_summary": "Validate the generated marker."},
            "path_delta": {
                "schema_version": "goal_path_delta_v0", "outcome": "continue",
                "prior_assumption": "The marker awaited validation.",
                "observed_reality": "The validator checked the generated marker.",
                "retained": ["Keep the existing Todo."], "evidence_refs": ["artifact:validated-artifact"],
            },
        }))
        code, supplement = _invoke_turn([
            *refresh, *turn, "--todo-id", "todo_fixture0001", "--classification", "fixture_progress",
            "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
            "--checkpoint-read-context", context["read_context_id"],
            "--agent-vision-json", str(packet),
        ])
        assert code == 0, supplement.get("error", supplement)
        assert supplement["vision_checkpoint"]["satisfied"]
    else:
        # A later decision by the same agent supersedes the missing original checkpoint.
        code, later = _invoke_turn([*refresh, "--vision-summary", "Check the next artifact.",
                                   "--vision-acceptance", "The next artifact passes its validator."])
        assert code == 0, later
    code, quiet = _invoke_turn(guard)
    assert code == 0 and quiet["effective_action"] == "heartbeat_settled_skip", quiet["effective_action"]
    code, replay = _invoke_turn([*run, "--resume-turn-key", turn_key])
    assert code == 0 and replay["replayed"] is True, replay
    assert replay["effects"]["host_invoked"] is False
    assert replay["effects"]["state_written"] is False and replay["effects"]["quota_spent"] is False
    code, replay_inspection = _invoke_turn([*linked, *inspect])
    assert code == 0 and replay_inspection["host_attempt_usage"] == inspection["host_attempt_usage"]
    assert len(invocations.read_text().splitlines()) == 2
    assert sum(event["event_kind"] == "quota_spend" for event in load_rollout_events(events_path)) == 1

    stop_code, stopped = _invoke_turn([*prefix, "goal-lifecycle", "--goal-id", "loopx-turn-fixture",
        "--operation", "stop", "--actor-kind", "owner", "--execute"])
    assert stop_code == 0 and stopped["ok"], stopped
    direct_code, direct_blocked = _invoke_turn([*prefix, *stopped_turn])
    linked_code, linked_blocked = _invoke_turn([*linked, *stopped_turn])
    assert direct_code == linked_code == 1
    assert linked_blocked["error"] == direct_blocked["error"]
    assert linked_blocked["effects"] == direct_blocked["effects"]
    assert len(invocations.read_text().splitlines()) == 2
    assert sum(event["event_kind"] == "quota_spend" for event in load_rollout_events(events_path)) == 1
    assert not (shared_runtime / "goals" / "loopx-turn-fixture").exists()
