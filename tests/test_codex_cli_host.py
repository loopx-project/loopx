"""Single-track OAR Codex CLI host fail-closed contract and rollout error classification."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from loopx.control_plane.turn_driver.codex_cli import (
    _OAR_CODEX_BINARY_CACHE,
    _codex_binary_cache_key,
    _codex_binary_supports_oar,
    _require_codex_oar_binary,
    run_codex_cli_host,
)
from loopx.control_plane.turn_driver.host_failure import (
    BuiltInHostError,
    build_host_failure_record,
    host_failure_retry_available,
)
from loopx.hosts.codex_exec import CodexFailureObservation, codex_error_info_category
from loopx.hosts.oar_client import (
    OAR_EXECUTION_ENGINE_ENV,
    OAR_LEGACY_ENGINE_REMOVED_CODE,
    OarHostError,
    OarSessionClient,
    _client_environment,
    _decode_error,
    ensure_oar_execution_engine,
    legacy_execution_engine_env_error,
)


def _minimal_request() -> dict[str, object]:
    return {
        "schema_version": "loopx_turn_host_request_v0",
        "turn_key": "sha256:" + "a" * 64,
        "route": "ready_for_host",
        "session": {
            "schema_version": "loopx_turn_session_binding_v0",
            "action": "start_new",
        },
        "turn_envelope": {
            "schema_version": "loopx_turn_envelope_v0",
            "goal_id": "fixture-goal",
            "agent_id": "codex-fixture",
            "action": {
                "selected_todo": {
                    "todo_id": "todo_fixture0001",
                    "text": "Advance one public fixture",
                }
            },
        },
        "result_contract": {
            "schema_version": "loopx_turn_result_v0",
            "completed_phases": ["host_execute", "typed_result"],
        },
    }


@pytest.mark.parametrize(
    ("raw_info", "expected"),
    [
        ("UsageLimitExceeded", ("quota_exhausted", True)),
        ("serverOverloaded", ("provider_overloaded", True)),
        ("internalServerError", ("provider_overloaded", True)),
        ("badGateway", ("provider_overloaded", True)),
        ("responseStreamDisconnected", ("transport_lost", True)),
        ({"responseStreamDisconnected": {}}, ("transport_lost", True)),
        ({"responseStreamDisconnected": {"httpStatusCode": None}}, ("transport_lost", True)),
        ({"responseStreamDisconnected": {"httpStatusCode": 503}}, ("provider_overloaded", True)),
        ({"responseStreamDisconnected": {"httpStatusCode": 401}}, ("auth_failed", True)),
        ({"responseStreamDisconnected": {"httpStatusCode": 418}}, (None, True)),
        ("unauthorized", ("auth_failed", True)),
        ({"httpConnectionFailed": {"httpStatusCode": 429}}, ("rate_limited", True)),
        ({"httpConnectionFailed": {"httpStatusCode": 500}}, ("provider_overloaded", True)),
        ({"httpConnectionFailed": {"httpStatusCode": 502}}, ("provider_overloaded", True)),
        ({"httpConnectionFailed": {"httpStatusCode": 503}}, ("provider_overloaded", True)),
        ({"httpConnectionFailed": {"httpStatusCode": 504}}, ("provider_overloaded", True)),
        ({"httpConnectionFailed": {"httpStatusCode": 401}}, ("auth_failed", True)),
        ("new_unknown_variant", (None, True)),
        (None, (None, False)),
    ],
)
def test_codex_error_info_category_classifies_rollout_recovery_codes(
    raw_info: object,
    expected: tuple[str | None, bool],
) -> None:
    assert codex_error_info_category(raw_info) == expected
    if raw_info is not None:
        event = {
            "method": "turn/completed",
            "params": {
                "threadId": "thr-1",
                "turn": {
                    "id": "turn-1",
                    "status": "failed",
                    "items": [],
                    "error": {"message": "stream fault", "codexErrorInfo": raw_info},
                },
            },
        }
        expected_cat = expected[0] if expected[0] is not None else "unknown"
        observation = CodexFailureObservation()
        observation.observe_event(event)
        assert observation.category() == expected_cat


@pytest.mark.parametrize(
    ("unavailable_reason", "expected_error"),
    [
        ("version_unsupported", "codex_cli_oar_upgrade_required"),
        ("unrecognized_executable", "codex_cli_oar_runtime_unavailable"),
    ],
)
def test_codex_cli_host_fails_closed_when_binary_is_unsupported_by_oar(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    unavailable_reason: str,
    expected_error: str,
) -> None:
    old_codex = tmp_path / "old-codex"
    old_codex.write_text(
        f"#!{sys.executable}\nimport sys\nprint('codex-cli 0.1.0')\n",
        encoding="utf-8",
    )
    old_codex.chmod(0o700)
    monkeypatch.delenv("LOOPX_EXECUTION_ENGINE", raising=False)
    monkeypatch.setattr(
        OarSessionClient, "probe_runtime",
        lambda *_args, **_kwargs: {"available": False, "unavailable_reason": unavailable_reason},
    )

    with pytest.raises(BuiltInHostError) as raised:
        run_codex_cli_host(
            _minimal_request(),
            runtime_root=tmp_path / "runtime",
            project=tmp_path,
            codex_bin=str(old_codex),
            timeout_seconds=5,
        )

    assert raised.value.reason == expected_error
    assert raised.value.failure_kind == "contract_rejected"
    assert (str(old_codex), old_codex.stat().st_mtime_ns) not in _OAR_CODEX_BINARY_CACHE
    failure = build_host_failure_record(raised.value.failure_kind, attempt=1)
    assert failure["retryable"] is False
    assert host_failure_retry_available(failure) is False


@pytest.mark.parametrize(
    ("fault", "reason", "kind", "max_attempts"),
    [
        (OarHostError("oar_host_startup_failed", "daemon exited", failure_kind="transport_lost"),
         "codex_cli_oar_host_startup_failed", "transport_lost", 3),
        (ConnectionResetError(), "codex_cli_oar_probe_failed", "transport_lost", 3),
        (TimeoutError(), "codex_cli_timeout", "executor_timeout", 2),
    ],
)
def test_managed_codex_probe_failure_keeps_bounded_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fault: Exception,
    reason: str,
    kind: str,
    max_attempts: int,
) -> None:
    codex = tmp_path / "codex"
    codex.touch(mode=0o700)
    monkeypatch.delenv("LOOPX_EXECUTION_ENGINE", raising=False)
    probe_calls = 0

    def fail_probe(*args, **kwargs):
        nonlocal probe_calls
        probe_calls += 1
        raise fault

    monkeypatch.setattr(OarSessionClient, "probe_runtime", fail_probe)
    for expected_calls in (1, 2):
        with pytest.raises(BuiltInHostError) as caught:
            run_codex_cli_host(
                _minimal_request(), runtime_root=tmp_path / "runtime", project=tmp_path,
                codex_bin=str(codex), timeout_seconds=5,
            )
        assert (caught.value.reason, caught.value.failure_kind) == (reason, kind)
        assert probe_calls == expected_calls
        assert (str(codex), codex.stat().st_mtime_ns) not in _OAR_CODEX_BINARY_CACHE

    failure = build_host_failure_record(caught.value.failure_kind, attempt=1)
    assert failure["retryable"] is True
    assert failure["retry"]["strategy"] == "same_configuration"
    assert failure["retry"]["max_attempts"] == max_attempts
    assert host_failure_retry_available(failure) is True
    assert host_failure_retry_available(
        build_host_failure_record(caught.value.failure_kind, attempt=max_attempts),
    ) is False


def test_codex_cli_host_rejects_retired_legacy_engine_toggle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex_bin = tmp_path / "codex"
    codex_bin.write_text(f"#!{sys.executable}\n", encoding="utf-8")
    codex_bin.chmod(0o700)
    monkeypatch.setenv("LOOPX_EXECUTION_ENGINE", "legacy")

    with pytest.raises(OarHostError) as raised:
        run_codex_cli_host(
            _minimal_request(),
            runtime_root=tmp_path / "runtime",
            project=tmp_path,
            codex_bin=str(codex_bin),
            timeout_seconds=5,
        )

    assert raised.value.code == OAR_LEGACY_ENGINE_REMOVED_CODE
    assert raised.value.failure_kind == "contract_rejected"


def test_codex_failure_observation_classifies_structured_and_incomplete_streams() -> None:
    obs = CodexFailureObservation()
    assert obs.observe_stdout('{"type":"turn.failed","error":{"code":"model_at_capacity"}}') is True
    assert obs.failure_kind(complete=True) == "provider_capacity"
    assert obs.failure_kind(complete=False) == "unknown"

    diag = CodexFailureObservation()
    assert diag.observe_stdout("{truncated") is False
    diag.observe_stderr("Server overloaded; please retry.")
    assert diag.failure_kind(complete=True) == "provider_overloaded"
    assert diag.failure_kind(complete=False) == "unknown"


def test_codex_failure_observation_preserves_benchmark_consumers_and_heartbeat_adapter(
    tmp_path: Path,
) -> None:
    import importlib

    microbench_models = importlib.import_module("benchmark.microbench.models")
    assert microbench_models.CodexFailureObservation is CodexFailureObservation

    from benchmark.runtime.worker import heartbeat_host_failure

    wake_structured = tmp_path / "wake_structured"
    wake_structured.mkdir()
    (wake_structured / "stdout.jsonl").write_text(
        '{"type":"turn.failed","error":{"code":"model_at_capacity"}}\n',
        encoding="utf-8",
    )
    (wake_structured / "stderr.log").write_text("", encoding="utf-8")
    structured = heartbeat_host_failure(wake_structured, {"ok": False})
    assert structured["schema_version"] == "loopx_turn_host_failure_v0"
    assert structured["kind"] == "provider_capacity"
    assert structured["attempt"] == 1

    wake_truncated = tmp_path / "wake_truncated"
    wake_truncated.mkdir()
    (wake_truncated / "stdout.jsonl").write_text("{truncated\n", encoding="utf-8")
    (wake_truncated / "stderr.log").write_text("Server overloaded; please retry.\n", encoding="utf-8")
    truncated = heartbeat_host_failure(wake_truncated, {"ok": False})
    assert truncated["kind"] == "unknown"
    assert truncated["attempt"] == 1


def test_run_codex_cli_host_normalizes_unrecognized_oar_failure_kind(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    runtime = tmp_path / "rt"
    runtime.mkdir()
    fake_bin = tmp_path / "codex"
    fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_bin.chmod(0o755)

    class _BadFailureKindClient:
        def open_session(self, params, *, timeout=None):
            return {"session_key": "sk-bad", "native_session_id": "thread-bad"}

        def prompt_stream(self, params, *, on_event=None, timeout=None, launch_guard=None, **kwargs):
            raise OarHostError("custom_code", "weird error", failure_kind="unrecognized_vendor_kind")

        def close_session(self, session_key, *, timeout=None):
            return {"closed": True}

    with pytest.raises(BuiltInHostError) as raised:
        run_codex_cli_host(
            _minimal_request(),
            runtime_root=runtime,
            project=project,
            codex_bin=str(fake_bin),
            oar_client=_BadFailureKindClient(),  # type: ignore[arg-type]
            timeout_seconds=10,
        )
    assert raised.value.reason == "codex_cli_custom_code"
    assert raised.value.failure_kind == "unknown"


def test_oar_codex_binary_cache_keys_on_environment_and_file_identity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    codex_bin = tmp_path / "codex"
    codex_bin.write_text("#!/bin/sh\necho v1\n", encoding="utf-8")
    codex_bin.chmod(0o755)
    probes: list[dict[str, str] | None] = []

    class _FakeProbeClient:
        def probe_runtime(
            self,
            runtime_id: str,
            *,
            executable_path: str | None = None,
            client_environment: dict[str, str] | None = None,
            timeout: float | None = None,
        ) -> dict[str, object]:
            probes.append(dict(client_environment) if client_environment else None)
            return {"available": True}

    _OAR_CODEX_BINARY_CACHE.clear()
    try:
        client = _FakeProbeClient()
        _require_codex_oar_binary(str(codex_bin), client_environment={"PATH": "/a"}, oar_client=client)  # type: ignore[arg-type]
        _require_codex_oar_binary(str(codex_bin), client_environment={"PATH": "/a"}, oar_client=client)  # type: ignore[arg-type]
        assert len(probes) == 1
        # Different client_environment must not reuse cached probe from /a.
        _require_codex_oar_binary(str(codex_bin), client_environment={"PATH": "/b"}, oar_client=client)  # type: ignore[arg-type]
        assert len(probes) == 2
        # Preserving mtime while changing file content size must also miss cache.
        old_stat = codex_bin.stat()
        codex_bin.write_text("#!/bin/sh\necho version-two-longer\n", encoding="utf-8")
        import os

        os.utime(codex_bin, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
        _require_codex_oar_binary(str(codex_bin), client_environment={"PATH": "/b"}, oar_client=client)  # type: ignore[arg-type]
        assert len(probes) == 3
        monkeypatch.setenv("LANG", "first")
        _require_codex_oar_binary(str(codex_bin), oar_client=client)  # type: ignore[arg-type]
        monkeypatch.setenv("LANG", "second")
        _require_codex_oar_binary(str(codex_bin), oar_client=client)  # type: ignore[arg-type]
        _require_codex_oar_binary(str(codex_bin), client_environment={}, oar_client=client)  # type: ignore[arg-type]
        assert [env.get("LANG") if env else None for env in probes[3:]] == ["first", "second", None]
        monkeypatch.setenv("LOOPX_WORKBENCH_TOKEN", "excluded-from-runtime")
        _require_codex_oar_binary(str(codex_bin), oar_client=client)  # type: ignore[arg-type]
        assert len(probes) == 6
    finally:
        _OAR_CODEX_BINARY_CACHE.clear()


@pytest.mark.parametrize(
    ("probe_action", "expected_reason", "expected_kind", "expected_retryable", "expected_max_attempts"),
    [
        # Retryable transport failures
        (
            OarHostError("oar_host_startup_failed", "daemon exited", failure_kind="transport_lost"),
            "codex_cli_oar_host_startup_failed",
            "transport_lost",
            True,
            3,
        ),
        (
            OarHostError("transport_lost", "socket reset", failure_kind="transport_lost"),
            "codex_cli_transport_lost",
            "transport_lost",
            True,
            3,
        ),
        (
            ConnectionResetError("peer reset"),
            "codex_cli_oar_probe_failed",
            "transport_lost",
            True,
            3,
        ),
        (
            {"available": None},
            "codex_cli_oar_probe_failed",
            "transport_lost",
            True,
            3,
        ),
        (
            None,  # malformed non-mapping probe response
            "codex_cli_oar_probe_failed",
            "transport_lost",
            True,
            3,
        ),
        # Retryable timeout failures
        (
            TimeoutError("probe deadline"),
            "codex_cli_timeout",
            "executor_timeout",
            True,
            2,
        ),
        (
            OarHostError("oar_host_startup_timeout", "startup timed out", failure_kind="executor_timeout"),
            "codex_cli_timeout",
            "executor_timeout",
            True,
            2,
        ),
        (
            OarHostError("oar_request_timeout", "rpc timed out", failure_kind=None),
            "codex_cli_timeout",
            "executor_timeout",
            True,
            2,
        ),
        # Non-retryable auth failures
        (
            OarHostError("oar_auth_failed", "unauthorized", failure_kind="auth_failed"),
            "codex_cli_oar_auth_failed",
            "auth_failed",
            False,
            None,
        ),
        # Non-retryable contract / binary-version rejections
        (
            OarHostError("oar_unsupported_session_option", "refused", failure_kind="contract_rejected"),
            "codex_cli_oar_unsupported_session_option",
            "contract_rejected",
            False,
            None,
        ),
        (
            {"available": False, "unavailable_reason": "version_unsupported"},
            "codex_cli_oar_upgrade_required",
            "contract_rejected",
            False,
            None,
        ),
        (
            {"available": False, "unavailable_reason": "unrecognized_executable"},
            "codex_cli_oar_runtime_unavailable",
            "contract_rejected",
            False,
            None,
        ),
        (
            {"available": False, "unavailable_reason": "readiness_failed"},
            "codex_cli_oar_runtime_unavailable",
            "contract_rejected",
            False,
            None,
        ),
        # Non-canonical OarHostError.failure_kind normalizes safely to unknown (never crashes)
        (
            OarHostError("oar_unexpected", "strange failure", failure_kind="unrecognized_kind"),
            "codex_cli_oar_unexpected",
            "unknown",
            False,
            None,
        ),
    ],
)
def test_codex_probe_error_kind_retry_and_cache_non_poisoning_matrix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    probe_action: object,
    expected_reason: str,
    expected_kind: str,
    expected_retryable: bool,
    expected_max_attempts: int | None,
) -> None:
    codex = tmp_path / "codex-matrix"
    codex.write_text(f"#!{sys.executable}\n", encoding="utf-8")
    codex.chmod(0o700)
    cache_key = _codex_binary_cache_key(str(codex), _client_environment())
    _OAR_CODEX_BINARY_CACHE.pop(cache_key, None)
    monkeypatch.delenv(OAR_EXECUTION_ENGINE_ENV, raising=False)

    probe_calls = 0

    def fake_probe(*_args: object, **_kwargs: object) -> object:
        nonlocal probe_calls
        probe_calls += 1
        if isinstance(probe_action, BaseException):
            raise probe_action
        return probe_action

    monkeypatch.setattr(OarSessionClient, "probe_runtime", fake_probe)

    for attempt in (1, 2):
        with pytest.raises(BuiltInHostError) as caught:
            run_codex_cli_host(
                _minimal_request(),
                runtime_root=tmp_path / "runtime",
                project=tmp_path,
                codex_bin=str(codex),
                timeout_seconds=5,
            )
        assert caught.value.reason == expected_reason
        assert caught.value.failure_kind == expected_kind
        assert probe_calls == attempt
        assert cache_key not in _OAR_CODEX_BINARY_CACHE

    failure = build_host_failure_record(caught.value.failure_kind, attempt=1)
    assert failure["retryable"] is expected_retryable
    assert host_failure_retry_available(failure) is expected_retryable
    if expected_retryable:
        assert expected_max_attempts is not None
        assert failure["retry"]["max_attempts"] == expected_max_attempts
        assert (
            host_failure_retry_available(
                build_host_failure_record(caught.value.failure_kind, attempt=expected_max_attempts),
            )
            is False
        )


def test_codex_binary_cache_recovers_after_failed_probe_and_ignores_false_entries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex = tmp_path / "codex-recover"
    codex.write_text(f"#!{sys.executable}\n", encoding="utf-8")
    codex.chmod(0o700)
    cache_key = _codex_binary_cache_key(str(codex), _client_environment())
    monkeypatch.delenv(OAR_EXECUTION_ENGINE_ENV, raising=False)
    # Even if a caller pre-seeds False, _require_codex_oar_binary must still re-probe.
    monkeypatch.setitem(_OAR_CODEX_BINARY_CACHE, cache_key, False)

    calls = 0

    def succeed_probe(*_args: object, **_kwargs: object) -> dict[str, object]:
        nonlocal calls
        calls += 1
        return {"available": True}

    monkeypatch.setattr(OarSessionClient, "probe_runtime", succeed_probe)
    _require_codex_oar_binary(str(codex))
    assert calls == 1
    assert _OAR_CODEX_BINARY_CACHE.get(cache_key) is True

    # Subsequent call hits verified cache without re-probing.
    _require_codex_oar_binary(str(codex))
    assert calls == 1

    # _codex_binary_supports_oar falls back cleanly on transient socket TimeoutError without poisoning cache.
    codex_timeout = tmp_path / "codex-timeout"
    codex_timeout.write_text(f"#!{sys.executable}\n", encoding="utf-8")
    codex_timeout.chmod(0o700)
    monkeypatch.setattr(
        OarSessionClient,
        "probe_runtime",
        lambda *_a, **_kw: (_ for _ in ()).throw(TimeoutError("probe hung")),
    )
    assert _codex_binary_supports_oar(str(codex_timeout)) is False
    assert _codex_binary_cache_key(str(codex_timeout), _client_environment()) not in _OAR_CODEX_BINARY_CACHE


@pytest.mark.parametrize(
    ("raw_value", "allowed", "expected_fragment"),
    [
        (None, True, None),
        ("", True, None),
        ("   ", True, None),
        ("oar", True, None),
        ("OAR", True, None),
        (" oar ", True, None),
        ("legacy", False, "has been removed"),
        ("LEGACY", False, "has been removed"),
        (" legacy ", False, "has been removed"),
        ("unknown", False, "Unsupported"),
        ("direct", False, "Unsupported"),
    ],
)
def test_execution_engine_env_matrix_and_client_env_secret_stripping(
    raw_value: str | None,
    allowed: bool,
    expected_fragment: str | None,
) -> None:
    env: dict[str, str] = {} if raw_value is None else {OAR_EXECUTION_ENGINE_ENV: raw_value}
    error_message = legacy_execution_engine_env_error(env)
    if allowed:
        assert error_message is None
        ensure_oar_execution_engine(env)
    else:
        assert error_message is not None
        assert expected_fragment is not None and expected_fragment in error_message
        with pytest.raises(OarHostError) as caught:
            ensure_oar_execution_engine(env)
        assert caught.value.code == OAR_LEGACY_ENGINE_REMOVED_CODE
        assert caught.value.failure_kind == "contract_rejected"

    # Case-insensitive secret stripping in _client_environment and transport_lost decoding.
    cleaned = _client_environment(
        {
            "LOOPX_OAR_HOST_TOKEN": "s1",
            "loopx_oar_host_token": "s2",
            "loochat_token": "s3",
            "loopx_workbench_oar_core_token": "s4",
            "loopx_oar_quota_bridge_secret": "s5",
            "SAFE_VAR": "ok",
        }
    )
    assert cleaned == {"SAFE_VAR": "ok"}
    assert _decode_error({"ok": False, "error": {"code": "transport_lost", "message": "gone"}}).failure_kind == "transport_lost"
    assert _decode_error({"ok": False, "error": {"code": "oar_unknown_runtime", "message": "bad"}}).failure_kind == "contract_rejected"
