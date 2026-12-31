"""Focused tests for Codex native account plan_type entitlement preservation."""

from __future__ import annotations

import importlib
from pathlib import Path
import sys

import pytest

PACKAGE_SRC = Path(__file__).resolve().parents[1] / "src"
if str(PACKAGE_SRC) not in sys.path:
    sys.path.insert(0, str(PACKAGE_SRC))

native_host = importlib.import_module("loopx_codex_provider_routing.native_host")
native = importlib.import_module("loopx_codex_provider_routing.native")


def test_quota_fields_preserves_typed_plan_type_from_wham_and_app_server() -> None:
    wham = {
        "plan_type": "free",
        "rate_limit": {
            "allowed": True,
            "limit_reached": False,
            "primary_window": {"used_percent": 0, "reset_at": 1799143508},
        },
        "credits": {"has_credits": False, "balance": None, "unlimited": False},
        "email": "private@example.com",
        "account_id": "secret-account-id",
    }
    filtered = native_host.quota_fields(wham)
    assert filtered["plan_type"] == "free"
    assert "email" not in filtered
    assert "account_id" not in filtered

    app_server = {
        "rateLimitsByLimitId": {
            "codex": {
                "planType": "PRO",
                "primary": {"usedPercent": 98, "resetsAt": 1797064118},
            }
        }
    }
    filtered_app = native_host.quota_fields(app_server)
    assert filtered_app["plan_type"] == "pro"

    fallback_plan = native_host.quota_fields(
        {"rateLimits": {"primary": {"usedPercent": 12, "resetsAt": 1797064118}}},
        plan_type="Team",
    )
    assert fallback_plan["plan_type"] == "team"


def test_quota_fields_drops_unsafe_or_private_plan_type_values() -> None:
    for bad in ("free org secret", "x" * 64, "", None, 123, {"nested": "free"}):
        filtered = native_host.quota_fields(
            {"plan_type": bad, "rate_limit": {"primary_window": {"used_percent": 0, "reset_at": 2000}}}
        )
        assert "plan_type" not in filtered


@pytest.mark.parametrize(
    "codex_plan,legacy_plan,account_plan,has_credits,include_codex,enabled,expected",
    [
        pytest.param("free", "pro", None, False, True, True,
                     ("free", "plan_ineligible", "switch", "available"), id="free-codex"),
        pytest.param("pro", "free", None, False, True, True,
                     ("pro", "available", "ready", None), id="paid-codex"),
        pytest.param(None, "pro", "free", False, True, True,
                     ("free", "plan_ineligible", "switch", "available"), id="account-fallback"),
        pytest.param("free", "pro", None, True, True, True,
                     ("free", "available", "ready", None), id="explicit-credits"),
        pytest.param(None, "pro", None, False, False, True,
                     (None, "unknown", "quota_unknown", None), id="other-product-only"),
        pytest.param("free", "pro", None, False, True, False,
                     ("free", "plan_ineligible", "disabled", None), id="default-off"),
    ],
)
def test_native_readiness_uses_the_selected_codex_bucket(
    codex_plan, legacy_plan, account_plan, has_credits, include_codex, enabled, expected,
) -> None:
    primary = {"usedPercent": 0, "resetsAt": 2000}
    buckets = {"review": {"planType": "pro", "primary": primary}}
    if include_codex:
        buckets["codex"] = {"primary": primary, "credits": {"hasCredits": has_credits}}
        if codex_plan is not None:
            buckets["codex"]["planType"] = codex_plan
    usage = native_host.quota_fields(
        {"rateLimits": {"planType": legacy_plan, "primary": primary}, "rateLimitsByLimitId": buckets},
        plan_type=account_plan,
    )
    alternative = native_host.quota_fields({"rateLimits": {"planType": "pro", "primary": primary}})
    result = native.policy({
        "now": 1000,
        "policy": {"enabled": enabled, "slots": ["current", "available"], "cooldown_seconds": 300},
        "active": "current",
        "observations": [
            {"slot": "current", "observed_at": 1000, "status": "ok", "usage": usage},
            {"slot": "available", "observed_at": 1000, "status": "ok", "usage": alternative},
        ],
        "last_switch_at": None,
        "recovery_required": False,
        "login_matches": True,
    })
    assert (
        usage.get("plan_type"), result["accounts"][0]["availability"], result["action"], result["target"],
    ) == expected


@pytest.mark.skipif(sys.platform == "win32", reason="fixture uses a POSIX executable")
@pytest.mark.parametrize(
    "used,reset,now,expected",
    [
        (100, 2000, 1000, "exhausted"),
        (100, 1000, 1000, "unknown"),
        (0, 2000, 1000, "available"),
    ],
)
def test_app_server_usage_observes_capacity_without_starting_turn(
    tmp_path, used, reset, now, expected,
) -> None:
    import json

    trace = tmp_path / "rpc-methods"
    binary = tmp_path / "fake-codex"
    binary.write_text(
        f"#!{sys.executable}\n"
        + '''
import json, os, sys
replies = json.loads(os.environ["FIXTURE_REPLIES"])
with open(os.environ["FIXTURE_TRACE"], "a") as trace:
    for line in sys.stdin:
        request = json.loads(line)
        method = request["method"]
        trace.write(method + "\\n")
        trace.flush()
        if method == "initialized":
            continue
        if method not in replies:
            raise AssertionError("Unexpected RPC: " + method)
        print(json.dumps({"id": request["id"], "result": replies[method]}), flush=True)
'''
    )
    binary.chmod(0o700)
    replies = {
        "initialize": {},
        "account/read": {"account": {"planType": "pro", "email": "private@example.com"}},
        "account/rateLimits/read": {
            "rateLimitsByLimitId": {
                "codex": {
                    "primary": {"usedPercent": used, "resetsAt": reset},
                    "credits": {"hasCredits": False},
                    "private": "discard-this",
                },
                "review": {"primary": {"usedPercent": 0, "resetsAt": 2000}},
            },
        },
    }
    usage = native_host.app_server_usage(
        str(binary),
        {"FIXTURE_TRACE": str(trace), "FIXTURE_REPLIES": json.dumps(replies)},
    )
    assert trace.read_text().splitlines() == [
        "initialize", "initialized", "account/read", "account/rateLimits/read",
    ]
    assert "private@example.com" not in json.dumps(usage)
    assert "discard-this" not in json.dumps(usage)
    result = native.policy({
        "now": now,
        "policy": {"enabled": False, "slots": ["current"], "cooldown_seconds": 300},
        "active": "current",
        "observations": [{"slot": "current", "observed_at": now, "status": "ok", "usage": usage}],
        "last_switch_at": None,
        "recovery_required": False,
        "login_matches": True,
    })
    assert result["accounts"][0]["availability"] == expected
