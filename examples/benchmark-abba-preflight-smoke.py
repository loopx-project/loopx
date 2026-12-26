#!/usr/bin/env python3
"""Public offline smoke for unified 4-factor 8h/slot ABBA preflight gate.

Verifies all 4 canonical ABBA factors (auto_fold, stride, session_retrieval,
turn_memory) pass preflight on a ready Pro pool and fail closed when Pro
headroom is tight (without falling back to free tier or external APIs).
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from benchmark.runtime.abba_preflight import (  # noqa: E402
    FORMAL_SLOT_ACTIVE_SECONDS_MIN,
    SCHEMA_VERSION,
    evaluate_abba_preflight,
)


def _request_for(factor_name: str, *, pro_c_used: int | None) -> dict[str, object]:
    ckpt_sha = "1" * 64
    tool_sha = "2" * 64
    base_cfg = {"auto_fold": False, "stride": 1, "session_retrieval": False, "turn_memory": False}
    treat_cfg = dict(base_cfg)
    treat_cfg[factor_name] = 4 if factor_name == "stride" else True
    params = {
        "auto_fold": {
            "fold_watermark_tokens": 100_000,
            "resume_context_tokens": 118_000,
            "resume_tool_schema_sha256": tool_sha,
        },
        "stride": {"base_stride_turns": 1, "treatment_stride_turns": 4, "max_stride_turns": 16},
        "session_retrieval": {
            "max_hit_chars": 240,
            "max_search_total_chars": 2400,
            "max_slice_chars": 4000,
        },
        "turn_memory": {
            "clone_private_memory_isolated": True,
            "baseline_memory_scope": "clone-a-mem",
            "treatment_memory_scope": "clone-b-mem",
        },
    }[factor_name]
    pool: list[dict[str, object]] = [
        {
            "slot": "a",
            "status": "ok",
            "usage": {
                "plan_type": "pro",
                "rate_limit": {
                    "allowed": True,
                    "limit_reached": False,
                    "primary_window": {"used_percent": 97, "reset_at": 1798344524},
                },
            },
        },
        {
            "slot": "b",
            "status": "ok",
            "usage": {
                "plan_type": "free",
                "rate_limit": {
                    "allowed": True,
                    "limit_reached": False,
                    "primary_window": {"used_percent": 1, "reset_at": 1799489955},
                },
            },
        },
        {
            "slot": "d",
            "status": "ok",
            "usage": {
                "plan_type": "pro",
                "rate_limit": {
                    "allowed": False,
                    "limit_reached": True,
                    "primary_window": {"used_percent": 100, "reset_at": 1798358079},
                },
            },
        },
    ]
    if pro_c_used is None:
        pool.append({"slot": "c", "status": "unavailable"})
    else:
        pool.append(
            {
                "slot": "c",
                "status": "ok",
                "usage": {
                    "plan_type": "pro",
                    "rate_limit": {
                        "allowed": True,
                        "limit_reached": False,
                        "primary_window": {"used_percent": pro_c_used, "reset_at": 1798360000},
                    },
                },
            }
        )
    return {
        "campaign_id": f"smoke-{factor_name}",
        "factor_name": factor_name,
        "mode": "formal_8h",
        "checkpoint": {
            "checkpoint_sha256": ckpt_sha,
            "entity_archive_verified": True,
            "double_restore_score_match": True,
            "paired_eligible": True,
            "frozen_judge_digest": "3" * 64,
            "tool_schema_sha256": tool_sha,
            "visible_history_sha256": "4" * 64,
            "event_count": 54,
        },
        "baseline_arm": {
            "checkpoint_sha256": ckpt_sha,
            "model": "gpt-5.4",
            "reasoning_effort": "xhigh",
            "budget_policy": "active_8h_per_slot",
            "factor_config": base_cfg,
        },
        "treatment_arm": {
            "checkpoint_sha256": ckpt_sha,
            "model": "gpt-5.4",
            "reasoning_effort": "xhigh",
            "budget_policy": "active_8h_per_slot",
            "factor_config": treat_cfg,
        },
        "factor_params": params,
        "budget": {
            "slot_active_compute_seconds": FORMAL_SLOT_ACTIVE_SECONDS_MIN,
            "excludes_non_active_time": True,
        },
        "compute": {"compute_origin": "local_fixed_subscription", "desktop_unchanged": True},
        "pool_observations": pool,
    }


def main() -> int:
    passed_factors: list[str] = []
    for factor in ("auto_fold", "stride", "session_retrieval", "turn_memory"):
        rec = evaluate_abba_preflight(_request_for(factor, pro_c_used=15))
        assert rec["schema_version"] == SCHEMA_VERSION
        assert rec["preflight_passed"] is True
        assert rec["selected_pro_slot"] == "c"
        assert rec["execution_authority_granted"] is False
        passed_factors.append(factor)

    # Tight pool must fail closed with CLI exit 1
    tight_req = _request_for("auto_fold", pro_c_used=None)
    with tempfile.TemporaryDirectory() as tmp:
        inp = Path(tmp) / "tight.json"
        inp.write_text(json.dumps(tight_req), encoding="utf-8")
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "benchmark.runtime.abba_preflight",
                "check",
                "--input",
                str(inp),
                "--format",
                "json",
            ],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 1
        cli_rec = json.loads(proc.stdout)
        assert cli_rec["preflight_passed"] is False
        assert cli_rec["earliest_pro_reset_at"] == 1798344524

    print(
        json.dumps(
            {
                "ok": True,
                "schema_version": SCHEMA_VERSION,
                "passed_factors": passed_factors,
                "tight_pool_blocked": True,
                "earliest_pro_reset_at": cli_rec["earliest_pro_reset_at"],
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
