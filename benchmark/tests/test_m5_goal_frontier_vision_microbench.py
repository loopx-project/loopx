"""Tests for M5 Goal/Frontier/Vision P0 deterministic microbenchmark suite."""

from __future__ import annotations

import json
import pytest

from benchmark.microbench import (
    M4_SCENARIO_IDS,
    M5_SCENARIO_IDS,
    M5A_SCENARIO_ID,
    M5B_SCENARIO_ID,
    assert_public_safe_payload,
    run_m5_tier0_gate,
    run_tier0_differential,
)
from benchmark.microbench.m5_goal_frontier_vision import normalize_m5_scenario_id
from benchmark.microbench.run import main as microbench_cli_main


def test_m5_scenario_ids_disjoint_from_m4_and_aliases_normalize() -> None:
    assert set(M5_SCENARIO_IDS).isdisjoint(set(M4_SCENARIO_IDS))
    assert normalize_m5_scenario_id("m5a") == M5A_SCENARIO_ID
    assert normalize_m5_scenario_id("M5B") == M5B_SCENARIO_ID
    assert normalize_m5_scenario_id("M4a_handoff_and_peer_diagnosis") == "M4a_handoff_and_peer_diagnosis"


def test_run_m5_tier0_gate_rejects_unknown_scenario_and_invalid_repeats() -> None:
    with pytest.raises(ValueError, match="Unsupported M5 scenario"):
        run_m5_tier0_gate(scenarios=("M4a_handoff_and_peer_diagnosis",))
    with pytest.raises(ValueError, match="warm_repeats must be a positive integer"):
        run_m5_tier0_gate(warm_repeats=0)
    with pytest.raises(ValueError, match="warm_repeats must be a positive integer"):
        run_m5_tier0_gate(warm_repeats=True)  # type: ignore[arg-type]


def test_run_m5_tier0_gate_real_paths_and_telemetry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LOOPX_TEST_POSTGRES_DSN", raising=False)
    monkeypatch.delenv("LOOPX_POSTGRES_DSN", raising=False)

    report = run_m5_tier0_gate(warm_repeats=2)
    assert_public_safe_payload(report, label="test_m5_tier0_gate")
    assert report["passed"] is True
    assert report["backends"]["sqlite"] == "verified"
    assert report["backends"]["file_state"] == "verified"
    assert report["backends"]["postgresql"] == "unavailable_not_mounted"
    assert report["claim_boundary"]["deterministic_p0_only"] is True
    assert report["claim_boundary"]["proves_long_horizon_gain"] is False

    by_id = {row["scenario_id"]: row for row in report["scenarios"]}
    assert set(by_id) == {M5A_SCENARIO_ID, M5B_SCENARIO_ID}

    m5a = by_id[M5A_SCENARIO_ID]
    assert m5a["passed"] is True
    assert m5a["violations"] == []
    m5a_m = m5a["measurements"]
    assert m5a_m["idle_spurious_wakes"] == 0
    for key in (
        "acceptance_inspect_compact",
        "acceptance_inspect_scaled",
        "frontier_should_run_compact",
        "frontier_should_run_idle_wait",
        "frontier_should_run_scaled",
    ):
        block = m5a_m[key]
        assert block["cold_ms"] >= 0.0
        assert block["warm_median_ms"] >= 0.0
        assert block["warm_p95_ms"] >= block["warm_median_ms"]
        assert block["wire_bytes"] > 0
        assert block["prompt_tokens"] > 0
        assert block["cold_bridge_calls"] >= 1
    assert m5a_m["acceptance_inspect_scaled"]["wire_bytes"] > m5a_m["acceptance_inspect_compact"]["wire_bytes"]

    m5b = by_id[M5B_SCENARIO_ID]
    assert m5b["passed"] is True
    assert m5b["violations"] == []
    m5b_m = m5b["measurements"]
    assert m5b_m["spend_run_count_after_replay"] == 1
    assert m5b_m["first_settlement_ms"] is not None
    assert m5b_m["replay_settlement_ms"] is not None
    assert m5b_m["settlement_wire_bytes"] > 0


def test_m5_default_off_isolation_and_cli_routing(capsys: pytest.CaptureFixture[str]) -> None:
    # Default m1_m3 suite must not include m5_tier0_gate.
    default_t0 = run_tier0_differential()
    assert default_t0["passed"] is True
    assert "m5_tier0_gate" not in default_t0

    # Explicit --suite m5 runs M5 only and emits valid JSON and Markdown.
    rc_json = microbench_cli_main(["--tier", "0", "--suite", "m5", "--format", "json"])
    assert rc_json == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["passed"] is True
    assert "m5_tier0_gate" in payload["tier0"]
    assert "m4_tier0_gate" not in payload["tier0"]

    rc_md = microbench_cli_main(["--tier", "0", "--suite", "m5", "--format", "markdown"])
    assert rc_md == 0
    md = capsys.readouterr().out
    assert "M5 Goal/Frontier/Vision P0 Baseline" in md
    assert M5A_SCENARIO_ID in md
    assert M5B_SCENARIO_ID in md

    # --tier 1 --suite m5 fails closed with explicit unimplemented marker.
    rc_t1 = microbench_cli_main(["--tier", "1", "--suite", "m5", "--format", "json"])
    assert rc_t1 == 1
    t1_payload = json.loads(capsys.readouterr().out)
    assert t1_payload["m5_live_replay"] == "unimplemented"
    assert t1_payload["passed"] is False
