"""Independent arithmetic, fault injection and next-wake oracles."""

from __future__ import annotations

from pathlib import Path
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


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_same_evidence_reuse_costs_less_than_reauthoring(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """Compare complete replies only after both arms preserve the same outcome."""
    from tests.control_plane import test_checkpoint_read_context as checkpoint
    from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime

    monkeypatch.setattr(checkpoint, "_run_cli", checkpoint._run_cli_in_process)
    packet = checkpoint._export_vision(tmp_path)
    author = ("--agent-vision-json", str(packet))

    def recover(root: Path, *, reuse: bool) -> list[dict]:
        root.mkdir()
        project, runtime, registry, binding, delivery, original = checkpoint._missing(
            root, provider=provider, vision=packet)

        def cli(*args: str) -> dict:
            code, result = checkpoint._run_cli_in_process(registry, runtime, *args, cwd=project)
            assert code == 0, result
            return result

        read = cli("checkpoint-context", *binding)
        prior = read["basis"]["agent_vision"]
        assert prior["path_delta"]["evidence_refs"] == ["requirement:export"]
        update = ("--vision-unchanged-reason", "The evidence still supports the scoped export.") if reuse else author
        result = cli(*delivery, "--checkpoint-read-context", read["read_context_id"], *update)
        saved = result["vision_checkpoint"]
        assert saved["satisfied"] and not saved.get("acceptance_gaps")
        assert result["settlement_identity"] == original["settlement_identity"]
        assert checkpoint._spend_run_count(runtime) == 0
        if reuse:
            assert saved["decision"] == "unchanged_with_reason" and result.get("agent_vision") is None
            assert saved["continuity_basis"]["vision_generated_at"] == prior["generated_at"]
        else:
            assert saved["decision"] == "patched"
            for field in ("path_delta", "vision_patch"):
                assert result["agent_vision"][field] == prior[field]
        return [read, result]

    with managed_module_sqlite_runtime(tmp_path_factory, prefix="vision-replay-"):
        rewritten = recover(tmp_path / "a", reuse=False)
        reused = recover(tmp_path / "b", reuse=True)
    # Count outside the isolated provider temp directory so both use the host tokenizer cache.
    rewrite = metrics.EfficiencyMetrics(**metrics.replay_context(rewritten))
    reuse = metrics.EfficiencyMetrics(**metrics.replay_context(reused))
    assert 0 < reuse.peak_context_tokens < rewrite.peak_context_tokens
    assert 0 < reuse.replay_input_tokens < rewrite.replay_input_tokens


def test_first_vision_settlement_under_peer_churn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Compare existing settlement routes after identical work and independent receipt checks."""
    guards = []
    contexts = []
    decisions = []
    receipts = []

    def cli(*args: str, **kwargs: Any) -> dict[str, Any]:
        first_write = args[0] == "refresh-state" and "m5-original" in args
        if first_write:
            vision.add_goal_todo(
                registry_path=kwargs["registry_path"], runtime_root_arg=str(kwargs["runtime_root"]),
                goal_id=vision.GOAL, role="agent", text="Check unrelated input.", priority="P1",
                task_class="advancement_task", action_kind="validate", claimed_by="codex-fixture-peer",
                agent_id="codex-fixture-peer", operation_id="extra-peer")
        reply = _run_json_cli_in_process(*args, **kwargs)
        if args[:2] == ("quota", "should-run") and reply.get("effective_action") == "autonomous_replan_required":
            guards.append(reply["heartbeat_receipt"]["settlement_identity"])
            contexts.append(reply["autonomous_replan_obligation"]["replan_context"]["context_id"])
        if first_write:
            # The two disposable roots have distinct source identities. Verify
            # each reference against its own admission before comparing decisions.
            decision = reply["agent_vision"]
            stride = decision["stride_decision"]
            assert stride["reference_context_id"] == contexts[-1]
            decisions.append({**decision, "stride_decision": {
                k: v for k, v in stride.items() if k != "reference_context_id"}})
        if first_write or args[:2] == ("quota", "spend-slot"):
            if reply.get("settlement_progress", {}).get("state") == "settled":
                assert reply["settlement_identity"] == guards[-1]
                chain = reply["settlement_result"]["receipts"]
                assert [r["step_kind"] for r in chain] == ["validation", "durable_writeback", "quota_spend"]
                assert all(r["status"] == "committed" and r["effect_id"] == guards[-1]["effect_id"] for r in chain)
                receipts.append(reply["settlement_identity"])
        return reply

    monkeypatch.setattr(vision, "_run_json_cli_in_process", cli)
    cases = [vision._exercise_reentry(tmp_path / name, vision.M5_IDS[1], combined=combined)
             for name, combined in (("separate", False), ("combined", True))]
    assert all(case["passed"] and case["spurious_wakes"] == 0 and case["next_action"] == "normal_run"
               for case in cases)
    assert len(guards) == len(decisions) == len(receipts) == 2
    assert guards[0] == guards[1] and decisions[0] == decisions[1]
    separate, combined = [case["head"]["efficiency"] for case in cases]
    assert len(combined["per_turn_context_tokens"]) + 1 == len(separate["per_turn_context_tokens"])
    for key in ("peak_context_tokens", "replay_input_tokens"):
        assert 0 < combined[key] < separate[key]
