"""Single-track OAR Codex CLI host fail-closed contract and rollout error classification."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from loopx.control_plane.turn_driver.codex_cli import (
    CodexFailureObservation,
    _codex_error_info_category,
    run_codex_cli_host,
)
from loopx.control_plane.turn_driver.host_failure import BuiltInHostError, build_host_failure_record
from loopx.hosts.oar_client import OAR_LEGACY_ENGINE_REMOVED_CODE, OarHostError, OarSessionClient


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
        ("unauthorized", ("auth_failed", True)),
        ({"httpConnectionFailed": {"httpStatusCode": 429}}, ("rate_limited", True)),
        ({"httpConnectionFailed": {"httpStatusCode": 503}}, ("provider_overloaded", True)),
        ({"httpConnectionFailed": {"httpStatusCode": 401}}, ("auth_failed", True)),
        ("new_unknown_variant", (None, True)),
        (None, (None, False)),
    ],
)
def test_codex_error_info_category_classifies_rollout_recovery_codes(
    raw_info: object,
    expected: tuple[str | None, bool],
) -> None:
    assert _codex_error_info_category(raw_info) == expected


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


@pytest.mark.parametrize(
    ("fault", "reason", "kind"),
    [
        (OarHostError("oar_host_startup_failed", "daemon exited", failure_kind="transport_lost"),
         "codex_cli_oar_host_startup_failed", "transport_lost"),
        (ConnectionResetError(), "codex_cli_oar_probe_failed", "transport_lost"),
        (TimeoutError(), "codex_cli_timeout", "executor_timeout"),
    ],
)
def test_managed_codex_probe_failure_keeps_bounded_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: Exception, reason: str, kind: str,
) -> None:
    codex = tmp_path / "codex"
    codex.touch(mode=0o700)
    monkeypatch.delenv("LOOPX_EXECUTION_ENGINE", raising=False)

    def fail_probe(*args, **kwargs):
        raise fault

    monkeypatch.setattr(OarSessionClient, "probe_runtime", fail_probe)
    with pytest.raises(BuiltInHostError) as caught:
        run_codex_cli_host(
            _minimal_request(), runtime_root=tmp_path / "runtime", project=tmp_path,
            codex_bin=str(codex), timeout_seconds=5,
        )
    assert (caught.value.reason, caught.value.failure_kind) == (reason, kind)
    failure = build_host_failure_record(kind, attempt=1)
    assert failure["retryable"] is True
    assert failure["retry"]["strategy"] == "same_configuration"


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
