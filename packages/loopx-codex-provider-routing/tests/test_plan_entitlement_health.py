"""Focused tests for Codex native account plan_type entitlement preservation."""

from __future__ import annotations

import importlib
from pathlib import Path
import sys

PACKAGE_SRC = Path(__file__).resolve().parents[1] / "src"
if str(PACKAGE_SRC) not in sys.path:
    sys.path.insert(0, str(PACKAGE_SRC))

native_host = importlib.import_module("loopx_codex_provider_routing.native_host")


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
