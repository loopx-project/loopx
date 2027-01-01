from __future__ import annotations

import json
import subprocess
from typing import Any

import pytest

from loopx.extensions.lark.conversation_identity import observe_lark_conversation_identity


def _verified_payload() -> str:
    return json.dumps({
        "appId": "cli_aa4b83b5fd78dcc6",
        "identities": {
            "bot": {
                "status": "ready",
                "available": True,
                "verified": True,
                "openId": "ou_5623e0b63bc137e86dac4f2756420785",
                "appName": "LoopX Steward",
            },
            "user": {
                "status": "ready",
                "available": True,
                "verified": True,
                "openId": "ou_d5e2af12e8c3ff85e616f132e027018e",
            },
        },
    })


def test_observe_retries_on_transient_timeout_and_proxy_eof() -> None:
    calls = 0
    sleeps: list[float] = []

    def runner(args: list[str], stdin: str | None, timeout: int) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise subprocess.TimeoutExpired(cmd=args, timeout=timeout)
        if calls == 2:
            return {"returncode": 1, "stdout": "", "stderr": "proxyconnect tcp: unexpected EOF"}
        return {"returncode": 0, "stdout": _verified_payload(), "stderr": ""}

    observed = observe_lark_conversation_identity(
        profile="personal-steward",
        runner=runner,
        cli_bin="lark-cli",
        sleep=sleeps.append,
    )
    assert calls == 3
    assert sleeps == [0.25, 0.5]
    assert observed["verified"] is True
    assert observed["bot_app_id"] == "cli_aa4b83b5fd78dcc6"


def test_observe_retries_when_available_bot_fails_verify_with_transient_network_message() -> None:
    calls = 0
    sleeps: list[float] = []

    def runner(args: list[str], stdin: str | None, timeout: int) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return {
                "returncode": 0,
                "stdout": json.dumps({
                    "appId": "cli_aa4b83b5fd78dcc6",
                    "identities": {
                        "bot": {
                            "available": True,
                            "verified": False,
                            "message": "TLS handshake timeout",
                        },
                        "user": {"available": True, "verified": True, "openId": "ou_d5e2af12e8c3ff85e616f132e027018e"},
                    },
                }),
                "stderr": "",
            }
        return {"returncode": 0, "stdout": _verified_payload(), "stderr": ""}

    observed = observe_lark_conversation_identity(
        profile="personal-steward",
        runner=runner,
        cli_bin="lark-cli",
        sleep=sleeps.append,
    )
    assert calls == 2
    assert sleeps == [0.25]
    assert observed["verified"] is True


def test_observe_fails_fast_without_retry_on_deterministic_validation_or_unconfigured_bot() -> None:
    calls = 0
    sleeps: list[float] = []

    def validation_runner(args: list[str], stdin: str | None, timeout: int) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return {
            "returncode": 1,
            "stdout": json.dumps({"ok": False, "error": {"type": "validation", "subtype": "not_found"}}),
            "stderr": "profile not found: EOF",
        }

    with pytest.raises(ValueError, match="the selected App identity could not be verified"):
        observe_lark_conversation_identity(
            profile="missing-profile",
            runner=validation_runner,
            cli_bin="lark-cli",
            sleep=sleeps.append,
        )
    assert calls == 1
    assert sleeps == []

    calls = 0

    def unconfigured_runner(args: list[str], stdin: str | None, timeout: int) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return {
            "returncode": 0,
            "stdout": json.dumps({
                "appId": "cli_aa4b83b5fd78dcc6",
                "identities": {
                    "bot": {"available": False, "verified": False, "message": "not configured"},
                    "user": {"available": False, "verified": False},
                },
            }),
            "stderr": "",
        }

    with pytest.raises(ValueError, match="the selected App identity could not be verified"):
        observe_lark_conversation_identity(
            profile="personal-steward",
            runner=unconfigured_runner,
            cli_bin="lark-cli",
            sleep=sleeps.append,
        )
    assert calls == 1
    assert sleeps == []


def test_observe_raises_exact_error_when_transient_retries_exhausted() -> None:
    calls = 0
    sleeps: list[float] = []

    def runner(args: list[str], stdin: str | None, timeout: int) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return {"returncode": 1, "stdout": "", "stderr": "502 Bad Gateway"}

    with pytest.raises(ValueError, match="the selected App identity could not be verified"):
        observe_lark_conversation_identity(
            profile="personal-steward",
            runner=runner,
            cli_bin="lark-cli",
            sleep=sleeps.append,
        )
    assert calls == 3
    assert sleeps == [0.25, 0.5]


@pytest.mark.parametrize(("failed", "audience", "expected_calls"), [
    ("bot", "group", 2), ("bot", "owner", 2), ("user", "owner", 2), ("user", "group", 1),
])
def test_zero_exit_verify_failure_rechecks_only_required_identities(failed, audience, expected_calls):
    first = json.loads(_verified_payload())
    first["identities"][failed] = {"available": False, "verified": False, "status": "verify_failed"}
    calls = []

    def runner(args, cwd, timeout):
        calls.append(args)
        return {"returncode": 0, "stdout": json.dumps(first) if len(calls) == 1 else _verified_payload()}

    sleeps = []
    observed = observe_lark_conversation_identity(
        profile="test-app", audience=audience, runner=runner, cli_bin="lark-cli", sleep=sleeps.append)
    assert observed["verified"] is True
    assert calls == [["lark-cli", "--profile", "test-app", "auth", "status", "--verify", "--json"]] * expected_calls
    assert sleeps == [0.25] * (expected_calls - 1)


def test_owner_retry_requires_both_proofs_in_same_probe():
    first, second = json.loads(_verified_payload()), json.loads(_verified_payload())
    first["identities"]["user"] = {"available": False, "verified": False, "status": "verify_failed"}
    second["identities"]["bot"] = {"available": False, "verified": False, "status": "not_configured"}
    payloads = iter([first, second])
    with pytest.raises(ValueError, match="selected App identity"):
        observe_lark_conversation_identity(
            profile="test-app", cli_bin="lark-cli", sleep=lambda _: None,
            runner=lambda *_: {"returncode": 0, "stdout": json.dumps(next(payloads))})


@pytest.mark.parametrize(("denied", "attempts"), [(True, 1), (False, 3)])
def test_failed_probe_stays_closed_and_explicit_denial_wins(denied, attempts, caplog):
    payload = json.loads(_verified_payload())
    payload["identities"]["bot"] = {
        "status": "verify_failed", "available": False, "verified": False, "message": "private diagnostic",
    }
    if denied:
        payload["error"] = {"type": "permission"}
    sleeps = []
    with pytest.raises(ValueError, match="selected App identity"):
        observe_lark_conversation_identity(
            profile="test-app", cli_bin="lark-cli", sleep=sleeps.append,
            runner=lambda *_: {"returncode": 0, "stdout": json.dumps(payload)})
    assert len(sleeps) == attempts - 1
    assert ("identity=bot attempts=3" in caplog.text) == (not denied)
    assert "private diagnostic" not in caplog.text
