"""Independent arithmetic, fault injection and next-wake oracles."""

from __future__ import annotations

from typing import Any

import pytest

from benchmark.microbench import m5_goal_frontier_vision as vision
from benchmark.microbench import metrics
from loopx.control_plane.testing.canary_harness import _run_json_cli_in_process
from benchmark.microbench.run import main
from benchmark.microbench.scenarios import MICROBENCH_SCENARIO_IDS
from benchmark.microbench.tier0 import run_tier0_differential


def test_peak_is_max_and_repeated_prefix_counts_again(monkeypatch: pytest.MonkeyPatch) -> None:
    def count(s: str) -> tuple[int | None, None]:
        return {"first": 100, "first\nread": 130, "reset": 40, "missing": None}[s], None

    monkeypatch.setattr(metrics, "measure_text_tokens", count)
    replay = metrics.EfficiencyMetrics(**metrics.replay_context(["first", "read"], ["reset"]))
    assert replay.per_turn_context_tokens == (100, 130, 40)
    assert replay.peak_context_tokens == 130
    assert replay.replay_input_tokens == 270 and replay.total_tokens is None
    gap = metrics.EfficiencyMetrics(**metrics.replay_context(["first"], ["missing"]))
    assert gap.peak_context_tokens is gap.replay_input_tokens is None
    assert metrics.EfficiencyMetrics(prompt_tokens=100, cached_tokens=75).uncached_input_tokens == 25
    assert metrics.EfficiencyMetrics(prompt_tokens=100).uncached_input_tokens is None


def test_vision_reentry_and_first_idle_fault(monkeypatch: pytest.MonkeyPatch) -> None:
    real = run_tier0_differential(scenarios=vision.M5_IDS)
    peer, own = real["scenarios"]
    assert real["passed"] and [peer["next_action"], own["next_action"]] == ["monitor_quiet_skip", "normal_run"]
    assert (peer["quiet_checks"], own["quiet_checks"]) == (4, 3)
    assert main(["--tier", "1", "--suite", "m5"]) == 1
    original = _run_json_cli_in_process

    def faulty(*args: str, **kwargs: Any) -> dict[str, Any]:
        result = original(*args, **kwargs)
        if "m5-idle-0" in args:
            result["should_run"] = True
        return result

    monkeypatch.setattr(vision, "_run_json_cli_in_process", faulty)
    broken = run_tier0_differential(scenarios=vision.M5_IDS[:1])
    assert not broken["passed"] and broken["scenarios"][0]["spurious_wakes"] == 1
    assert not broken["scenarios"][0]["source_attribution"]["production_hot_path_covered"]


def test_real_recovery_reduces_peak_and_cumulative_replay() -> None:
    report = run_tier0_differential(scenarios=MICROBENCH_SCENARIO_IDS[:1])
    row = report["scenarios"][0]
    samples = row["head"]["efficiency"]["per_turn_context_tokens"]
    assert report["passed"] and len(samples) == 3 and samples[0] < samples[1] < samples[2]
    assert row["head"]["efficiency"]["replay_input_tokens"] == sum(samples)
    assert row["comparison"]["deltas"]["peak_context_tokens"] < 0
    assert row["comparison"]["deltas"]["replay_input_tokens"] < 0
