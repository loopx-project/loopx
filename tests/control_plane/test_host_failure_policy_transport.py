"""Native failure records keep their historical API and refusal ordering."""
from copy import deepcopy
import json
from types import MappingProxyType

import pytest

from loopx.control_plane.turn_driver.host_failure import (
    BuiltInHostError, build_host_failure_record, host_failure_retry_available,
    classify_host_runner_exception, normalize_host_failure_record,
)


@pytest.mark.parametrize("attempt", [2**53 + 1, 10**40, 10**5000],
    ids=["json-safe-range-exceeded", "wide-integer", "decimal-codec-limit"])
def test_non_retryable_attempts_keep_exact_python_integer_readback(attempt):
    failure = build_host_failure_record("auth_failed", attempt=attempt)
    assert failure == {"schema_version": "loopx_turn_host_failure_v0", "kind": "auth_failed",
        "attempt": attempt, "retryable": False}
    assert type(failure["attempt"]) is int
    assert normalize_host_failure_record(failure) == failure
    assert host_failure_retry_available(failure) is False


@pytest.mark.parametrize(("changes", "message"), [
    ({"schema_version": "future", "kind": "bad", "attempt": False}, "unsupported schema"),
    ({"kind": "bad", "attempt": False}, "unsupported built-in host failure kind"),
    ({"attempt": False, "retryable": "true"}, "invalid attempt"),
    ({"retryable": "true", "retry": {}}, "invalid retryable marker"),
    ({"retryable": False, "retry": {}}, "retryability does not match its kind"),
    ({"retry": {}, "extra": "ignored only after validation"}, "invalid retry policy"),
    ({"extra": "private provider prose"}, "contains unsupported fields"),
])
def test_record_refusal_keeps_its_original_precedence_and_input(changes, message):
    record = {**build_host_failure_record("provider_capacity", attempt=1), **changes}
    before = deepcopy(record)
    with pytest.raises(ValueError, match=message):
        normalize_host_failure_record(record)
    assert record == before


def test_mapping_retry_and_equal_float_metadata_keep_the_original_record():
    raw = {"schema_version": "loopx_turn_host_failure_v0", "kind": "executor_timeout",
        "attempt": 1, "retryable": True, "retry": MappingProxyType({
            "strategy": "same_configuration", "max_attempts": 2.0, "backoff_seconds": 5.0})}
    normalized = normalize_host_failure_record(MappingProxyType(raw))
    assert normalized == {**raw, "retry": {"strategy": "same_configuration",
        "max_attempts": 2, "backoff_seconds": 5}}
    assert type(normalized["retry"]["max_attempts"]) is int
    assert normalized["retry"] is not raw["retry"]


def test_native_error_construction_does_not_need_the_effect_runtime(monkeypatch):
    from loopx.control_plane import effect_runtime

    def unavailable(*args, **kwargs):
        pytest.fail("Native protocol error creation must remain independent of the policy RPC")

    monkeypatch.setattr(effect_runtime, "effect_runtime_result", unavailable)
    failure = BuiltInHostError("provider_unavailable", failure_kind="provider_capacity")
    assert str(failure) == "provider_unavailable" and failure.failure_kind == "provider_capacity"
    with pytest.raises(ValueError, match="unsupported built-in host failure kind"):
        BuiltInHostError("provider_unavailable", failure_kind="unregistered")


@pytest.mark.parametrize("kind", ["provider_capacity", "rate_limited", "executor_timeout"])
def test_valid_failure_kind_is_checked_before_bad_attempt(kind):
    with pytest.raises(ValueError, match="positive integer"):
        build_host_failure_record(kind, attempt=True)
    with pytest.raises(ValueError, match="unsupported built-in host failure kind"):
        build_host_failure_record("unregistered", attempt=True)


@pytest.mark.parametrize(("change", "kind", "session", "transport"), [
    ({}, "provider_capacity", "session-a", None),
    ({"timed_out": [], "error_kind": {}}, "provider_capacity", "session-a", None),
    ({"ok": True}, "unknown", "session-a", None),
    ({"session": {"binding_scope": "agent", "session_id": "session-b"}}, "unknown", "session-a", None),
    ({"session": {}}, "unknown", "session-a", None),
    ({"host_failure": {"schema_version": "future"}}, "unknown", "session-a", None),
    ({}, "unknown", "session-a", "timeout"),
])
def test_native_observation_keeps_scope_truth_encoding_and_private_receipt_fields(
    change, kind, session, transport, monkeypatch,
):
    from tests.test_external_scheduler_worker import worker
    from loopx.control_plane import effect_runtime

    attempt = {"attempt": 2, "session_id": "session-a", "scope": "original", "attempt_id": "original-attempt"}
    receipt = {"ok": False, "timed_out": False, "error_kind": None, "host_attempt_id": attempt["attempt_id"],
        "session": {"binding_scope": "agent", "session_id": "session-a"},
        "host_failure": {"schema_version": "loopx_turn_host_failure_v0", "kind": "provider_capacity",
            "attempt": 1, "retryable": True, "retry": {"strategy": "same_configuration",
                "max_attempts": 3, "backoff_seconds": 30}},
        "private_diagnostic": "private-provider-sentinel", **change}
    before = deepcopy((receipt, attempt))
    observed = []
    invoke = effect_runtime.effect_runtime_result

    def record(method, params, **kwargs):
        observed.append((method, params))
        return invoke(method, params, **kwargs)

    monkeypatch.setattr(effect_runtime, "effect_runtime_result", record)
    result = worker._host_result(worker.CappedProcessResult(1, json.dumps(receipt).encode(), transport), attempt, 100)
    assert result == {**attempt, "status": "failed", "session_id": session,
        "host_failure": {"schema_version": "loopx_turn_host_failure_v0", "kind": kind,
            "attempt": 2, "retryable": kind == "provider_capacity",
            **({"retry": {"strategy": "same_configuration", "max_attempts": 3, "backoff_seconds": 60}}
               if kind == "provider_capacity" else {})},
        "not_before": 160 if kind == "provider_capacity" else 100}
    assert "private-provider-sentinel" not in json.dumps(observed)
    assert (receipt, attempt) == before


def test_host_runner_classifies_chat_agent_errors_and_persists_journal_readback(tmp_path):
    from contextlib import nullcontext
    from pathlib import Path

    from loopx.chat.ark_ma_chat_adapter import ArkMaChatAdapter
    from loopx.chat.oar_chat_adapter import OarChatAdapter
    from loopx.chat_agent import CodexChatTimeoutError
    from loopx.control_plane.turn_driver.ark_ma_http_transport import ArkMaClientError
    from loopx.control_plane.turn_driver.executor import _host_result_stage, _run_host_runner
    from loopx.control_plane.turn_driver.journal_store import (
        load_turn_journal,
        write_turn_journal_checkpoint,
    )
    from loopx.hosts.errors import CodexChatAgentError
    from loopx.hosts.oar_client import OarHostError

    def run_and_read_journal(name: str, runner):
        turn_key = f"sha256:{name.ljust(64, '0')[:64]}"
        effect_id = f"goal-host-failure:worker-1:todo_host_failure:{turn_key}"
        identity = {
            "schema_version": "quota_settlement_identity_v0",
            "effect_id": effect_id,
            "goal_id": "goal-host-failure",
            "agent_id": "worker-1",
            "todo_id": "todo_host_failure",
            "turn_instance_id": turn_key,
        }
        plan = {
            "schema_version": "loopx_turn_plan_v0",
            "executable": True,
            "execution_mode": "isolated-headless",
            "turn_envelope": {
                "goal_id": "goal-host-failure",
                "agent_id": "worker-1",
                "action": {"selected_todo": {"todo_id": "todo_host_failure"}},
            },
            "transaction": {
                "turn_key": turn_key,
                "lineage": {
                    "goal_id": "goal-host-failure",
                    "agent_id": "worker-1",
                    "todo_id": "todo_host_failure",
                },
                "settlement_plan": {
                    "schema_version": "quota_settlement_plan_v1",
                    "identity": identity,
                },
            },
            "host": {"kind": "ark-managed-agent", "executable": "built-in"},
        }
        journal = {
            "schema_version": "loopx_turn_journal_v0",
            "turn_key": turn_key,
            "goal_id": "goal-host-failure",
            "host": {"kind": "ark-managed-agent", "executable": "built-in"},
            "status": "in_progress",
            "completed_phases": [],
            "plan": plan,
            "host_attempt_count": 0,
        }
        journal_path = tmp_path / f"{name}.journal.json"
        effects = {
            "host_invoked": False,
            "state_written": False,
            "quota_spent": False,
            "scheduler_acknowledged": False,
        }
        _host_result_stage(
            plan,
            {"turn_key": turn_key},
            host_runner=runner,
            argv=None,
            completion_lifecycle_configured=False,
            project=Path(tmp_path),
            timeout_seconds=30.0,
            journal=journal,
            persist_journal=lambda row: write_turn_journal_checkpoint(journal_path, row),
            effects=effects,
        )
        reloaded = load_turn_journal(journal_path)
        assert reloaded is not None
        record = normalize_host_failure_record(reloaded["host_failure"])
        return reloaded, record, host_failure_retry_available(record)

    class _ScriptedArkClient:
        def __init__(self, events):
            self._events = events

        def send_turn_events(self, **_kwargs):
            return list(self._events)

    def run_ark_error(name: str, error_type: str, message: str):
        adapter = ArkMaChatAdapter(
            work_dir=tmp_path,
            ark_agent_id="agent-fixture",
            session_id="sesn-fixture",
            client=_ScriptedArkClient(
                [
                    {
                        "type": "session.error",
                        "error": {"type": error_type, "message": message},
                    }
                ]
            ),
        )
        adapter._launch_guard = nullcontext
        return run_and_read_journal(name, lambda _req: adapter.start_turn("hello", None))

    reloaded, record, retryable = run_ark_error("a", "model_request_failed_error", "private-provider-sentinel")
    assert reloaded["reason"] == "CodexChatAgentError:ark_ma_session_error:model_request_failed_error"
    assert record["kind"] == "provider_overloaded" and retryable is True
    assert "private-provider-sentinel" not in json.dumps(reloaded)

    reloaded, record, retryable = run_ark_error("b", "rate_limit_error", "private-rate-limit")
    assert reloaded["reason"] == "CodexChatAgentError:ark_ma_session_error:rate_limit_error"
    assert record["kind"] == "rate_limited" and retryable is True

    # Compound error.type with closing paren must never match via prefix regex.
    reloaded, record, retryable = run_ark_error("c", "rate_limit_error): unknown", "private-compound")
    assert reloaded["reason"] == "CodexChatAgentError:ark_ma_session_error"
    assert record["kind"] == "unknown" and retryable is False
    assert "private-compound" not in json.dumps(reloaded)

    reloaded, record, retryable = run_ark_error("d", "authentication_error", "secret-key-leak")
    assert reloaded["reason"] == "CodexChatAgentError:ark_ma_session_error:authentication_error"
    assert record["kind"] == "auth_failed" and retryable is False
    assert "secret-key-leak" not in json.dumps(reloaded)

    # Scripted OarChatAdapter: unconfirmed aborts must NEVER inherit retryable cause;
    # confirmed timeout and OAR loopx_failure=rate_limited must remain retryable.
    class _ScriptedOarClient:
        def __init__(self, *, prompt_exc=None, prompt_result=None, telemetry_exc=None, telemetry_result=None):
            self._prompt_exc = prompt_exc
            self._prompt_result = prompt_result
            self._telemetry_exc = telemetry_exc
            self._telemetry_result = telemetry_result

        def ensure_session(self, **_kwargs):
            return {"sessionKey": "oar-sess-1", "nativeSessionId": "native-1"}

        def open_session(self, **_kwargs):
            return {"sessionKey": "oar-sess-1", "nativeSessionId": "native-1", "model": "scripted-model"}

        def prompt_stream(self, *_args, **_kwargs):
            if self._prompt_exc is not None:
                raise self._prompt_exc
            return self._prompt_result

        def session_telemetry(self, *_args, **_kwargs):
            if self._telemetry_exc is not None:
                raise self._telemetry_exc
            return self._telemetry_result or {"running": False, "activeTurn": False}

        def abort_turn(self, *_args, **_kwargs):
            return {"ok": True}

    def run_oar(name: str, client: _ScriptedOarClient):
        adapter = OarChatAdapter(
            runtime_id="scripted",
            display_name="Scripted OAR",
            work_dir=tmp_path,
            session_id="native-1",
            permission_mode="unrestricted_explicit",
            oar_client=client,
            hard_timeout_sec=30.0,
        )
        adapter._oar_session_key = "oar-sess-1"
        adapter._launch_guard = nullcontext
        policy = {
            "type": "unrestricted_explicit",
            "permissionMode": "unrestricted_explicit",
            "sandboxEnforced": False,
            "readOnlyEnforced": False,
        }
        return run_and_read_journal(
            name,
            lambda _req: adapter.start_native_task_turn("run task", None, policy),
        )

    reloaded, record, retryable = run_oar(
        "e",
        _ScriptedOarClient(
            prompt_exc=OarHostError("oar_abort_unconfirmed", "fixture", failure_kind="transport_lost"),
        ),
    )
    assert reloaded["reason"] == "CodexChatAgentError:oar_abort_unconfirmed"
    assert record["kind"] == "unknown" and retryable is False

    reloaded, record, retryable = run_oar(
        "f",
        _ScriptedOarClient(
            prompt_exc=OarHostError("oar_prompt_timeout", "fixture", failure_kind="executor_timeout"),
            telemetry_exc=TimeoutError("telemetry timed out"),
        ),
    )
    assert reloaded["reason"] == "CodexChatAgentError:oar_abort_unconfirmed"
    assert record["kind"] == "unknown" and retryable is False

    reloaded, record, retryable = run_oar(
        "g",
        _ScriptedOarClient(
            prompt_exc=OarHostError("oar_prompt_timeout", "fixture", failure_kind="executor_timeout"),
            telemetry_result={"exited": True},
        ),
    )
    assert reloaded["reason"] == "CodexChatTimeoutError:hard_timeout"
    assert record["kind"] == "executor_timeout" and retryable is True

    reloaded, record, retryable = run_oar(
        "h",
        _ScriptedOarClient(
            prompt_result={
                "kind": "completed",
                "outcome": {"kind": "failed", "reason": "private-upstream-429"},
                "loopx_failure": {"failure_kind": "rate_limited"},
            },
        ),
    )
    assert reloaded["reason"] == "CodexChatAgentError:rate_limited"
    assert record["kind"] == "rate_limited" and retryable is True
    assert "private-upstream-429" not in json.dumps(reloaded)

    # Unlisted error_code must never leak into reason.
    unlisted = CodexChatAgentError("private-msg", error_code="example_unlisted_17", gate=None)
    obs_unlisted = _run_host_runner({}, runner=lambda _req: (_ for _ in ()).throw(unlisted))
    assert obs_unlisted == {
        "ok": False,
        "reason": "CodexChatAgentError",
        "returncode": None,
        "failure_kind": "unknown",
    }
    assert "example_unlisted_17" not in obs_unlisted["reason"]

    timeout_err = CodexChatTimeoutError("private-timeout-detail", gate=None)
    obs_timeout = _run_host_runner({}, runner=lambda _req: (_ for _ in ()).throw(timeout_err))
    assert obs_timeout["failure_kind"] == "executor_timeout"
    assert "private-timeout-detail" not in obs_timeout["reason"]

    try:
        try:
            raise ArkMaClientError("private-http-detail", failure_kind="executor_timeout")
        except ArkMaClientError as cause:
            raise CodexChatAgentError(
                "Ark Managed Agent turn failed: private-http-detail",
                error_code="ark_ma_turn_failed",
                failure_kind=cause.failure_kind,
                gate=None,
            ) from cause
    except CodexChatAgentError as chained:
        reason, kind = classify_host_runner_exception(chained)
        assert reason == "CodexChatAgentError:ark_ma_turn_failed"
        assert kind == "executor_timeout"
        assert "private-http-detail" not in reason

    obs_generic = _run_host_runner(
        {},
        runner=lambda _req: (_ for _ in ()).throw(RuntimeError("private-runtime-secret")),
    )
    assert obs_generic == {
        "ok": False,
        "reason": "RuntimeError",
        "returncode": None,
        "failure_kind": "unknown",
    }


def test_confirmed_native_success_does_not_require_later_failure_facts():
    from tests.test_external_scheduler_worker import worker

    attempt = {"attempt": False, "session_id": "session-a", "attempt_id": "original-attempt"}
    receipt = {"ok": True, "host_attempt_id": attempt["attempt_id"],
        "session": {"binding_scope": "agent", "session_id": "session-a"}}
    assert worker._host_result(worker.CappedProcessResult(0, json.dumps(receipt).encode(), None), attempt, 0) is None
