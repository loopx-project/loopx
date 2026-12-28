"""Unit & cross-language integration tests for ActiveClockLedger and TS-owned Auto Fold preflight."""
from __future__ import annotations

import json
from pathlib import Path
import pytest

from benchmark.runtime.active_clock_ledger import (
    FORMAL_SLOT_MIN_ACTIVE_SECONDS,
    ActiveClockLedger,
    main,
    split_turn_interval_with_retries,
    verify_auto_fold_resume_readiness,
)


def test_resumable_multi_epoch_ledger_reaches_8h_pure_active_and_excludes_waits(tmp_path: Path) -> None:
    ledger_path = tmp_path / "slot-a.jsonl"

    # Epoch 1: 4h pure active compute + control plane + judge + 12h quota wait
    epoch1 = ActiveClockLedger.open(ledger_path, epoch_id="epoch-1")
    epoch1.begin("control_plane", at_s=0.0, detail={"phase": "boot"})
    epoch1.transition("judge_scoring", at_s=10.0, next_detail={"phase": "baseline_score"})
    epoch1.transition("active_compute", at_s=12.0, next_detail={"phase": "run_1"})
    epoch1.transition("quota_wait", at_s=14412.0, next_detail={"reason": "pro_slot_reset"})
    epoch1.end(at_s=57612.0)

    # Verify short run cannot claim formal 8h completion even with 57,612s total wall clock
    mid = epoch1.summarize()
    assert mid["active_compute_seconds"] == 14400.0
    assert mid["excluded_wait_seconds"] == 43200.0
    assert mid["excluded_judge_seconds"] == 2.0
    assert mid["remaining_active_seconds"] == 14400.0
    assert mid["active_budget_met"] is False

    # Epoch 2 (after process restart): pause + 2h active + retry_backoff + 2h active
    epoch2 = ActiveClockLedger.open(ledger_path, epoch_id="epoch-2")
    assert epoch2.last_end_s == 57612.0
    epoch2.append_interval("pause", 57612.0, 72012.0, detail={"reason": "host_sleep"})
    epoch2.append_interval("active_compute", 72012.0, 79212.0, detail={"phase": "run_2"})
    epoch2.append_interval("retry_backoff", 79212.0, 80412.0, detail={"retries": 3})
    epoch2.append_interval("active_compute", 80412.0, 87612.0, detail={"phase": "run_3"})
    epoch2.append_interval("control_plane", 87612.0, 87632.0, detail={"phase": "teardown"})

    # Reload from disk in Epoch 3 to verify persistence & export compatibility
    reloaded = ActiveClockLedger.open(ledger_path, epoch_id="epoch-3")
    summary = reloaded.summarize(
        control_plane_tool_calls=6,
        total_tool_calls=300,
        control_plane_context_tokens=12000,
        total_context_tokens=600000,
    )
    assert summary["record_count"] == 9
    assert summary["epochs"] == ["epoch-1", "epoch-2"]
    assert summary["active_compute_verified"] is True
    assert summary["retry_splitting_verified"] is True
    assert summary["active_compute_seconds"] == float(FORMAL_SLOT_MIN_ACTIVE_SECONDS)
    assert summary["control_plane_seconds"] == 30.0
    assert summary["excluded_wait_seconds"] == 43200.0
    assert summary["excluded_pause_seconds"] == 14400.0
    assert summary["excluded_retry_seconds"] == 1200.0
    assert summary["excluded_judge_seconds"] == 2.0
    assert summary["excluded_non_active_seconds"] == 58802.0
    assert summary["remaining_active_seconds"] == 0.0
    assert summary["active_budget_met"] is True

    # Wall overhead uses verified active_compute + control_plane (NOT 87,632s wall with waits)
    overhead = summary["control_plane_overhead"]
    assert overhead["wall_seconds"]["denominator"] == 28830.0
    assert overhead["wall_seconds"]["ratio"] == round(30.0 / 28830.0, 6)
    assert overhead["wall_seconds"]["within_limit"] is True
    assert overhead["tool_calls"]["ratio"] == 0.02
    assert overhead["context_tokens"]["ratio"] == 0.02
    assert overhead["all_dimensions_measured"] is True
    assert overhead["all_dimensions_within_limit"] is True

    exported = reloaded.export_execution_intervals()
    assert len(exported) == 9
    assert all(set(item.keys()) == {"kind", "start_s", "end_s"} for item in exported)


def test_turn_retry_splitting_conserves_duration_and_fails_closed_on_unsplit_retries(tmp_path: Path) -> None:
    # Reproduce VLIW turn 55 window [11.89485, 163.773925] with 4 transport retry windows
    retry_windows = [
        (25.0, 29.5),
        (60.0, 66.25),
        (100.0, 108.0),
        (140.0, 144.25),
    ]
    slices, unsplit = split_turn_interval_with_retries(
        11.89485,
        163.773925,
        retry_windows,
        reported_retry_count=4,
    )
    assert unsplit == 0
    active_sum = sum(end - start for kind, start, end in slices if kind == "active_compute")
    retry_sum = sum(end - start for kind, start, end in slices if kind == "retry_backoff")
    assert round(retry_sum, 6) == 23.0
    assert round(active_sum + retry_sum, 6) == round(163.773925 - 11.89485, 6)

    # Persist into ledger and check clean accounting
    clean_ledger = ActiveClockLedger.open(tmp_path / "split.jsonl")
    clean_ledger.append_interval("control_plane", 0.0, 11.070302)
    clean_ledger.append_interval("judge_scoring", 11.070302, 11.89485)
    clean_ledger.record_turn_with_retry_slices(
        11.89485,
        163.773925,
        retry_windows,
        reported_retry_count=4,
        detail={"turn": 55},
    )
    clean_summary = clean_ledger.summarize(min_active_compute_seconds=100)
    assert clean_summary["retry_splitting_verified"] is True
    assert clean_summary["excluded_retry_seconds"] == 23.0
    assert clean_summary["active_compute_seconds"] == round(151.879075 - 23.0, 6)
    assert clean_summary["active_budget_met"] is True

    # Negative case: reported retries without retry timestamps must fail closed even above 28,800s!
    unsplit_ledger = ActiveClockLedger.open(tmp_path / "unsplit.jsonl")
    unsplit_ledger.record_turn_with_retry_slices(
        0.0,
        30000.0,
        retry_windows=(),
        reported_retry_count=4,
    )
    reloaded = ActiveClockLedger.open(tmp_path / "unsplit.jsonl")
    bad_summary = reloaded.summarize(min_active_compute_seconds=FORMAL_SLOT_MIN_ACTIVE_SECONDS)
    assert bad_summary["unsplit_retry_count"] == 4
    assert bad_summary["retry_splitting_verified"] is False
    assert bad_summary["active_compute_verified"] is False
    assert bad_summary["active_budget_met"] is False


def test_ledger_fails_closed_on_overlap_private_paths_and_unknown_denominators(tmp_path: Path) -> None:
    ledger = ActiveClockLedger.open(tmp_path / "strict.jsonl")
    ledger.append_interval("control_plane", 0.0, 5.0)
    with pytest.raises(ValueError, match="overlaps"):
        ledger.append_interval("active_compute", 4.0, 10.0)
    private_path_sample = "/" + "Users/" + "sample_user/secret"
    with pytest.raises(ValueError, match="disallowed private path"):
        ledger.append_interval("active_compute", 5.0, 10.0, detail={"note": private_path_sample})
    with pytest.raises(ValueError, match="forbidden secret-like key"):
        ledger.append_interval("active_compute", 5.0, 10.0, detail={"api_key": "placeholder"})

    # Zero active compute and unmeasured tool/context dims must stay None (never fabricated 0.0)
    summary = ledger.summarize()
    overhead = summary["control_plane_overhead"]
    assert overhead["wall_seconds"]["ratio"] is None
    assert overhead["wall_seconds"]["within_limit"] is None
    assert overhead["tool_calls"]["ratio"] is None
    assert overhead["context_tokens"]["ratio"] is None
    assert overhead["all_dimensions_measured"] is False
    assert overhead["all_dimensions_within_limit"] is None

    # Corrupt JSONL line must fail closed on reload
    corrupt_path = tmp_path / "corrupt.jsonl"
    corrupt_path.write_text('{"schema_version":"bench_active_clock_ledger_v0","seq":0,"kind":"bogus","start_s":0,"end_s":1,"epoch_id":"e1","detail":{}}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="Unknown interval kind"):
        ActiveClockLedger.open(corrupt_path)

    # Overlapping retry windows must fail closed
    with pytest.raises(ValueError, match="non-overlapping"):
        split_turn_interval_with_retries(0.0, 100.0, [(10.0, 30.0), (25.0, 40.0)])


def test_ts_owned_auto_fold_resume_readiness_matches_vliw_empirical_cases() -> None:
    def check(**kwargs):
        return verify_auto_fold_resume_readiness(context_window=475000, high_watermark_ratio=0.75, **kwargs)

    for occupied in (105576, 337231):  # Early and mid checkpoints below the watermark.
        below = check(occupied_tokens=occupied, anchor_committed=True)
        assert below["ts_decision"] == "keep_raw"
        assert below["ts_fallback_reason"] == "context_below_high_watermark"
        assert below["ready_for_auto_fold_ablation"] is False

    # 3. Deep VLIW turn 55 tool-schema stripped counterexample (345,745 / 475,000 = 72.79% < 75%)
    stripped = check(
        occupied_tokens=345745,
        anchor_committed=True,
        checkpoint_tool_flags={"shell_tool": True, "unified_exec": True, "multi_agent": False},
        resume_tool_flags={"shell_tool": False, "unified_exec": False, "multi_agent": False},
    )
    assert stripped["ts_decision"] == "keep_raw"
    assert stripped["ts_fallback_reason"] == "context_below_high_watermark"
    assert stripped["tool_schema_preserved"] is False
    assert stripped["tool_schema_stripped_keys"] == ["shell_tool", "unified_exec"]
    assert stripped["ready_for_auto_fold_ablation"] is False
    assert "tool_schema_stripped:shell_tool,unified_exec" in stripped["blocking_reasons"]

    # 4. Deep VLIW turn 54 sealed (368,048 / 475,000 = 77.48% >= 75%) without committed anchor -> missing_revert_anchor
    uncommitted = check(
        occupied_tokens=368048,
        anchor_committed=False,
    )
    assert uncommitted["ts_decision"] == "keep_raw"
    assert uncommitted["ts_fallback_reason"] == "missing_revert_anchor"
    assert uncommitted["ready_for_auto_fold_ablation"] is False

    # 5. Deep VLIW turn 54 sealed (368,048 / 475,000) with committed tool anchor + preserved tool schema -> FoldToReceipt
    ready = check(
        occupied_tokens=368048,
        anchor_committed=True,
        checkpoint_tool_flags={"shell_tool": True, "unified_exec": True, "multi_agent": False},
        resume_tool_flags={"shell_tool": True, "unified_exec": True, "multi_agent": False},
    )
    assert ready["ts_decision"] == "committed"
    assert ready["ts_operator"] == "FoldToReceipt"
    assert ready["ts_history_erasure_mode"] == "in_session_surface_replace"
    assert ready["ts_fallback_reason"] is None
    assert ready["tool_schema_preserved"] is True
    assert ready["tool_schema_stripped_keys"] == []
    assert ready["ready_for_auto_fold_ablation"] is True
    assert ready["blocking_reasons"] == []

    # 6. Above watermark + committed anchor, but tool schema stripped -> still fail-closed!
    above_but_stripped = check(
        occupied_tokens=368048,
        anchor_committed=True,
        checkpoint_tool_flags={"shell_tool": True, "unified_exec": True},
        resume_tool_flags={"shell_tool": True, "unified_exec": False},
    )
    assert above_but_stripped["ts_decision"] == "committed"
    assert above_but_stripped["tool_schema_preserved"] is False
    assert above_but_stripped["tool_schema_stripped_keys"] == ["unified_exec"]
    assert above_but_stripped["ready_for_auto_fold_ablation"] is False


def test_cli_summarize_and_preflight_subcommands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ledger_path = tmp_path / "cli.jsonl"
    ledger = ActiveClockLedger.open(ledger_path)
    ledger.append_interval("active_compute", 0.0, 28800.0)
    rc_ok = main(["summarize", "--ledger", str(ledger_path)])
    assert rc_ok == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["active_budget_met"] is True

    rc_fold = main(
        [
            "preflight-auto-fold",
            "--occupied-tokens",
            "368048",
            "--context-window",
            "475000",
            "--checkpoint-tools-json",
            '{"shell_tool": true}',
            "--resume-tools-json",
            '{"shell_tool": true}',
        ]
    )
    assert rc_fold == 0
    fold_out = json.loads(capsys.readouterr().out)
    assert fold_out["ts_decision"] == "committed"
    assert fold_out["ts_operator"] == "FoldToReceipt"
    assert fold_out["ready_for_auto_fold_ablation"] is True

    rc_fail = main(
        [
            "preflight-auto-fold",
            "--occupied-tokens",
            "345745",
            "--context-window",
            "475000",
        ]
    )
    assert rc_fail == 2
    fold_fail = json.loads(capsys.readouterr().out)
    assert fold_fail["ts_fallback_reason"] == "context_below_high_watermark"
    assert fold_fail["ready_for_auto_fold_ablation"] is False


def test_overhead_strict_5pct_boundary_and_partial_3d_fail_closed(tmp_path: Path) -> None:
    ledger = ActiveClockLedger.open(tmp_path / "strict_overhead.jsonl")
    ledger.append_interval("active_compute", 0.0, 950.0)
    ledger.append_interval("control_plane", 950.0, 1000.0)  # exact 50 / 1000 = 0.05 (5.00%)

    # 1. Exact 5.00% boundary MUST fail strict <5% gate on all dimensions.
    exact_boundary = ledger.summarize(
        control_plane_tool_calls=5,
        total_tool_calls=100,
        control_plane_context_tokens=500,
        total_context_tokens=10000,
    )["control_plane_overhead"]
    assert exact_boundary["wall_seconds"]["ratio"] == 0.05
    assert exact_boundary["wall_seconds"]["within_limit"] is False
    assert exact_boundary["tool_calls"]["within_limit"] is False
    assert exact_boundary["context_tokens"]["within_limit"] is False
    assert exact_boundary["all_dimensions_measured"] is True
    assert exact_boundary["all_dimensions_within_limit"] is False

    # 2. Partial 3D coverage with a definite >=5% context violation MUST fail closed (False, never None).
    ledger_partial = ActiveClockLedger.open(tmp_path / "partial_overhead.jsonl")
    ledger_partial.append_interval("active_compute", 0.0, 1000.0)
    ledger_partial.append_interval("control_plane", 1000.0, 1001.0)  # wall ~0.1% (<5%)
    partial_violation = ledger_partial.summarize(
        control_plane_context_tokens=767,
        total_context_tokens=10000,  # 7.67% >= 5% (tool omitted -> None)
    )["control_plane_overhead"]
    assert partial_violation["wall_seconds"]["within_limit"] is True
    assert partial_violation["tool_calls"]["within_limit"] is None
    assert partial_violation["context_tokens"]["within_limit"] is False
    assert partial_violation["all_dimensions_measured"] is False
    assert partial_violation["all_dimensions_within_limit"] is False

    # 3. Partial 3D coverage with only <5% measured dims MUST stay None (never True).
    partial_under = ledger_partial.summarize()["control_plane_overhead"]
    assert partial_under["wall_seconds"]["within_limit"] is True
    assert partial_under["tool_calls"]["within_limit"] is None
    assert partial_under["context_tokens"]["within_limit"] is None
    assert partial_under["all_dimensions_measured"] is False
    assert partial_under["all_dimensions_within_limit"] is None


def test_reopen_append_preserves_jsonl_boundary_when_trailing_newline_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 1. Normal newline control
    normal_path = tmp_path / "normal.jsonl"
    first_normal = ActiveClockLedger.open(normal_path)
    first_normal.append_interval("active_compute", 0.0, 1.0)
    reopened_normal = ActiveClockLedger.open(normal_path)
    reopened_normal.append_interval("active_compute", 1.0, 2.0)
    assert main(["summarize", "--ledger", str(normal_path), "--min-active-seconds", "2"]) == 0
    normal_summary = json.loads(capsys.readouterr().out)
    assert normal_summary["record_count"] == 2
    assert normal_summary["active_compute_seconds"] == pytest.approx(2.0)

    # 2. Valid final JSON object with missing trailing newline -> reopen + append MUST restore newline boundary
    no_nl_path = tmp_path / "missing_newline.jsonl"
    first = ActiveClockLedger.open(no_nl_path)
    first.append_interval("active_compute", 0.0, 1.0)
    raw = no_nl_path.read_bytes()
    assert raw.endswith(b"\n")
    no_nl_path.write_bytes(raw[:-1])

    reopened = ActiveClockLedger.open(no_nl_path)
    assert len(reopened.records) == 1
    reopened.append_interval("active_compute", 1.0, 2.0)
    assert len(no_nl_path.read_text(encoding="utf-8").splitlines()) == 2
    assert main(["summarize", "--ledger", str(no_nl_path), "--min-active-seconds", "2"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["record_count"] == 2
    assert summary["active_compute_seconds"] == pytest.approx(2.0)
    assert summary["active_budget_met"] is True
    assert len(ActiveClockLedger.open(no_nl_path).records) == 2

    # 3. Truncated / corrupt final JSON object MUST still fail closed on open without modifying the file
    trunc_path = tmp_path / "truncated.jsonl"
    trunc_ledger = ActiveClockLedger.open(trunc_path)
    trunc_ledger.append_interval("active_compute", 0.0, 1.0)
    corrupt_bytes = trunc_path.read_bytes()[:-5]
    trunc_path.write_bytes(corrupt_bytes)
    with pytest.raises(ValueError, match="Corrupt ledger JSONL"):
        ActiveClockLedger.open(trunc_path)
    assert trunc_path.read_bytes() == corrupt_bytes


def test_crash_after_first_slice_fsync_preserves_unsplit_retry_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Partial crash after persisting & fsyncing slice 0 of a turn with unsplit retries
    # MUST NOT report active_budget_met=True / exit 0 when reopened.
    crash_path = tmp_path / "crash_prefix.jsonl"
    ledger = ActiveClockLedger.open(crash_path)
    ledger.append_interval("active_compute", 0.0, 28_790.0)

    orig_persist = ledger._persist_record
    persisted_in_turn = 0

    def _persist_then_crash(record: object) -> None:
        nonlocal persisted_in_turn
        orig_persist(record)  # type: ignore[arg-type]
        persisted_in_turn += 1
        if persisted_in_turn == 1:
            raise RuntimeError("simulated_crash_after_first_slice_fsync")

    monkeypatch.setattr(ledger, "_persist_record", _persist_then_crash)
    with pytest.raises(RuntimeError, match="simulated_crash_after_first_slice_fsync"):
        ledger.record_turn_with_retry_slices(
            28_790.0,
            28_820.0,
            retry_windows=[(28_800.0, 28_805.0)],
            reported_retry_count=2,
        )

    rc = main(["summarize", "--ledger", str(crash_path), "--min-active-seconds", "28800"])
    assert rc == 2
    crash_summary = json.loads(capsys.readouterr().out)
    assert crash_summary["active_compute_seconds"] == pytest.approx(28_800.0)
    assert crash_summary["unsplit_retry_count"] == 1
    assert crash_summary["retry_splitting_verified"] is False
    assert crash_summary["active_budget_met"] is False

    # 2. Full turn persistence without crash MUST record unsplit_retry_count once (no double count).
    full_path = tmp_path / "full_turn.jsonl"
    full_ledger = ActiveClockLedger.open(full_path)
    full_ledger.append_interval("active_compute", 0.0, 28_790.0)
    created = full_ledger.record_turn_with_retry_slices(
        28_790.0,
        28_820.0,
        retry_windows=[(28_800.0, 28_805.0)],
        reported_retry_count=2,
    )
    assert len(created) == 3
    assert [r.unsplit_retry_count for r in created] == [1, 0, 0]
    rc_full = main(["summarize", "--ledger", str(full_path), "--min-active-seconds", "28800"])
    assert rc_full == 2
    full_summary = json.loads(capsys.readouterr().out)
    assert full_summary["unsplit_retry_count"] == 1
    assert full_summary["retry_splitting_verified"] is False
    assert full_summary["active_budget_met"] is False


def test_preflight_auto_fold_rejects_non_boolean_tool_flags(capsys: pytest.CaptureFixture[str]) -> None:
    # 1. String "false" in resume_tool_flags MUST NOT be coerced to True by bool("false").
    with pytest.raises(ValueError, match="must be a boolean"):
        verify_auto_fold_resume_readiness(
            occupied_tokens=368_048,
            context_window=475_000,
            checkpoint_tool_flags={"shell_tool": True},
            resume_tool_flags={"shell_tool": "false"},  # type: ignore[dict-item]
        )

    # 2. Non-boolean values in checkpoint_tool_flags (e.g. int 1 or string "true") or non-dict inputs fail closed.
    with pytest.raises(ValueError, match="must be a boolean"):
        verify_auto_fold_resume_readiness(
            occupied_tokens=368_048,
            context_window=475_000,
            checkpoint_tool_flags={"shell_tool": 1},  # type: ignore[dict-item]
            resume_tool_flags={"shell_tool": True},
        )
    with pytest.raises(ValueError, match="must be JSON objects"):
        verify_auto_fold_resume_readiness(
            occupied_tokens=368_048,
            context_window=475_000,
            checkpoint_tool_flags=["shell_tool"],  # type: ignore[arg-type]
            resume_tool_flags={"shell_tool": True},
        )

    # 3. CLI preflight-auto-fold rejects string "false" instead of returning ready=True / exit 0.
    with pytest.raises(ValueError, match="must be a boolean"):
        main(
            [
                "preflight-auto-fold",
                "--occupied-tokens",
                "368048",
                "--context-window",
                "475000",
                "--checkpoint-tools-json",
                '{"shell_tool": true}',
                "--resume-tools-json",
                '{"shell_tool": "false"}',
            ]
        )

    # 4. Real boolean False in resume_tool_flags blocks with stripped key; boolean True passes.
    rc_stripped = main(
        [
            "preflight-auto-fold",
            "--occupied-tokens",
            "368048",
            "--context-window",
            "475000",
            "--checkpoint-tools-json",
            '{"shell_tool": true}',
            "--resume-tools-json",
            '{"shell_tool": false}',
        ]
    )
    assert rc_stripped == 2
    stripped_out = json.loads(capsys.readouterr().out)
    assert stripped_out["tool_schema_preserved"] is False
    assert stripped_out["tool_schema_stripped_keys"] == ["shell_tool"]
    assert stripped_out["ready_for_auto_fold_ablation"] is False


def test_begin_and_transition_reject_invalid_detail_atomically_without_phantom_open_interval(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 1. Invalid detail in begin() MUST leave no open interval so cleanup end() cannot credit phantom time.
    ledger_path = tmp_path / "atomic_begin.jsonl"
    ledger = ActiveClockLedger.open(ledger_path)
    ledger.append_interval("active_compute", 0.0, 28_790.0)

    with pytest.raises(ValueError, match="must be finite"):
        ledger.begin("active_compute", at_s=28_790.0, detail={"case": float("nan")})
    assert ledger.open_kind is None
    with pytest.raises(ValueError, match="No open execution interval to end"):
        ledger.end(at_s=28_800.0)

    rc = main(["summarize", "--ledger", str(ledger_path), "--min-active-seconds", "28800"])
    assert rc == 2
    summary = json.loads(capsys.readouterr().out)
    assert summary["active_compute_seconds"] == pytest.approx(28_790.0)
    assert summary["active_budget_met"] is False

    # 2. Invalid next_detail in transition() MUST fail before closing/persisting the current open interval.
    ledger.begin("active_compute", at_s=28_790.0, detail={"step": "open"})
    with pytest.raises(ValueError, match="must be finite"):
        ledger.transition(
            "quota_wait",
            at_s=28_795.0,
            end_detail={"step": "end"},
            next_detail={"bad": float("nan")},
        )
    assert ledger.open_kind == "active_compute"
    assert len(ledger.records) == 1

    # Valid transition afterwards closes the intact interval cleanly and opens quota_wait.
    closed = ledger.transition(
        "quota_wait",
        at_s=28_795.0,
        end_detail={"step": "closed_ok"},
        next_detail={"wait": "pool"},
    )
    assert closed.kind == "active_compute"
    assert (closed.end_s - closed.start_s) == pytest.approx(5.0)
    assert ledger.open_kind == "quota_wait"
    assert len(ledger.records) == 2


def test_overhead_unrounded_boundary_and_subset_exceeds_total(
    tmp_path: Path,
) -> None:
    # 1. Unrounded boundary: 4,999,999 / 100,000,000 = 0.04999999 < 0.05 passes even though round(..., 6) == 0.05;
    #    5,000,000 / 100,000,000 == 0.05 fails closed.
    edge_ledger = ActiveClockLedger.open(tmp_path / "edge.jsonl")
    edge_ledger.append_interval("active_compute", 0.0, 1000.0)
    edge_ledger.append_interval("control_plane", 1000.0, 1010.0)
    sum_edge = edge_ledger.summarize(
        control_plane_tool_calls=4_999_999,
        total_tool_calls=100_000_000,
        control_plane_context_tokens=4_999_999,
        total_context_tokens=100_000_000,
    )
    assert sum_edge["control_plane_overhead"]["tool_calls"]["within_limit"] is True
    assert sum_edge["control_plane_overhead"]["context_tokens"]["within_limit"] is True
    assert sum_edge["control_plane_overhead"]["all_dimensions_within_limit"] is True

    sum_at = edge_ledger.summarize(
        control_plane_tool_calls=5_000_000,
        total_tool_calls=100_000_000,
        control_plane_context_tokens=4_999_999,
        total_context_tokens=100_000_000,
    )
    assert sum_at["control_plane_overhead"]["tool_calls"]["within_limit"] is False
    assert sum_at["control_plane_overhead"]["all_dimensions_within_limit"] is False

    # 2. Subset > total tool calls or context tokens raises ValueError instead of reporting >100% ratio.
    with pytest.raises(ValueError, match="control_plane_tool_calls cannot exceed total_tool_calls"):
        edge_ledger.summarize(control_plane_tool_calls=12, total_tool_calls=10)
    with pytest.raises(ValueError, match="control_plane_context_tokens cannot exceed total_context_tokens"):
        edge_ledger.summarize(control_plane_context_tokens=1000, total_context_tokens=500)


def test_explicit_limit_uses_inclusive_clock_and_unrounded_counters(tmp_path, capsys):
    path = tmp_path / "limits.jsonl"
    ledger = ActiveClockLedger.open(path)
    ledger.append_interval("active_compute", 0, 900)
    ledger.append_interval("control_plane", 900, 1000)
    before = path.read_bytes()
    args = [
        "summarize", "--ledger", str(path), "--min-active-seconds", "900",
        "--control-plane-tool-calls", "1", "--total-tool-calls", "10",
        "--control-plane-context-tokens", "100", "--total-context-tokens", "1000",
    ]
    for limit, expected in (("0.099", False), ("0.100", True), ("0.101", True)):
        assert main([*args, "--max-overhead-ratio", limit]) == 0
        overhead = json.loads(capsys.readouterr().out)["control_plane_overhead"]
        assert overhead["max_overhead_ratio"] == float(limit)
        assert overhead["overhead_comparison"] == "<="
        assert overhead["all_dimensions_within_limit"] is expected
        for name in ("wall_seconds", "tool_calls", "context_tokens"):
            assert overhead[name]["within_limit"] is expected
    partial = ledger.summarize(max_overhead_ratio=0.1)["control_plane_overhead"]
    assert partial["all_dimensions_within_limit"] is None
    breached = ledger.summarize(
        max_overhead_ratio=0.1, control_plane_context_tokens=10**18 + 1, total_context_tokens=10**19,
    )["control_plane_overhead"]
    assert breached["all_dimensions_within_limit"] is False
    assert path.read_bytes() == before


@pytest.mark.parametrize("end, expected", [(1000.199999, True), (1000.2, True), (1000.200001, False)])
def test_explicit_clock_limit_after_reload(tmp_path, capsys, end, expected):
    ledger = ActiveClockLedger.open(tmp_path / "intervals.jsonl")
    ledger.append_interval("active_compute", 0, 900.18)
    ledger.append_interval("control_plane", 900.18, end)
    assert main([
        "summarize", "--ledger", str(ledger.path), "--min-active-seconds", "900",
        "--max-overhead-ratio", "0.10",
    ]) == 0
    wall = json.loads(capsys.readouterr().out)["control_plane_overhead"]["wall_seconds"]
    assert wall["within_limit"] is expected


@pytest.mark.parametrize("delta_us", [-1, 0, 1])
@pytest.mark.parametrize("unit", [320_000_006, 320_000_009])
def test_split_clock_uses_persisted_decimal_endpoints(tmp_path, delta_us, unit):
    path = tmp_path / "split.jsonl"
    ledger = ActiveClockLedger.open(path)
    # Ten cycles of nine active units to one control unit. Subtracting
    # binary timestamps before summing can either add or lose a microsecond.
    start = 1_780_000_000_000_000
    for i in range(10):
        if i == 5:
            ledger = ActiveClockLedger.open(path, epoch_id="resumed")
        boundary = start + 9 * unit
        end = boundary + unit + (delta_us if i == 9 else 0)
        ledger.append_interval("active_compute", start / 1e6, boundary / 1e6)
        ledger.append_interval("control_plane", boundary / 1e6, end / 1e6)
        start = end + 5_000_000
        ledger.append_interval("quota_wait", end / 1e6, start / 1e6)
    before = path.read_bytes()
    summary = ActiveClockLedger.open(path).summarize(max_overhead_ratio=0.1)
    assert summary["active_budget_met"]
    assert summary["excluded_wait_seconds"] == 50
    assert summary["active_compute_seconds"] == 90 * unit / 1e6
    wall = summary["control_plane_overhead"]["wall_seconds"]
    assert wall["numerator"] == (10 * unit + delta_us) / 1e6
    assert wall["denominator"] == (100 * unit + delta_us) / 1e6
    assert wall["within_limit"] is (delta_us <= 0)
    assert path.read_bytes() == before
