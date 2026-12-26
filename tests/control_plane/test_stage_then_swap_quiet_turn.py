"""End-to-end File + SQLite verification for Stage-then-Swap EpochReset, Quiet-Turn, and telemetry."""
from __future__ import annotations

from contextlib import closing, contextmanager, nullcontext, redirect_stdout
from datetime import UTC, datetime
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace

import pytest

from loopx.capabilities.benchmark_toolkit.experiment_board import (
    BENCHMARK_EXPERIMENT_BOARD_ROW_SCHEMA_VERSION,
    normalize_benchmark_experiment_board_row,
)
from loopx.capabilities.benchmark_toolkit.study_projection import _effort_aggregate
from loopx.capabilities.benchmark_toolkit.token_capacity import (
    BENCHMARK_TOKEN_USAGE_SAMPLE_SCHEMA_VERSION,
    build_benchmark_token_capacity_policy,
    build_benchmark_token_capacity_status,
    configure_benchmark_token_capacity,
    observe_benchmark_token_usage,
    read_benchmark_token_capacity_state,
)
from loopx.cli import main as cli_main
from loopx.control_plane.turn_driver import codex_context
from loopx.control_plane.turn_driver.decision_capture import write_decision_capture
from loopx.control_plane.turn_driver.epoch_prefetch import resolve_or_execute_epoch_prefetch
from loopx.control_plane.turn_driver.journal_store import turn_journal_path
from benchmark.runtime.session_observation import collect_context_policy_telemetry
from loopx.todos import add_goal_todo, complete_goal_todo
from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
from tests.test_loopx_turn_driver import _write_live_fixture


def _invoke_cli(route: list[str], args: list[str]) -> tuple[int, dict]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = cli_main([*route, "--format", "json", *args])
    return code, json.loads(buf.getvalue())


def _write_generic_host_and_validator(tmp_path: Path, seen_log: Path) -> tuple[Path, Path]:
    runner = tmp_path / "generic_host_runner.py"
    runner.write_text(
        "import json, pathlib, sys\n"
        "request = json.load(sys.stdin)\n"
        f"log_path = pathlib.Path({str(seen_log)!r})\n"
        "existing = json.loads(log_path.read_text()) if log_path.exists() else []\n"
        "existing.append({'turn_key': request['turn_key'], 'epoch_prefetch': request.get('epoch_prefetch'), 'exploratory_context': request.get('exploratory_context')})\n"
        "log_path.write_text(json.dumps(existing))\n"
        "result = {\n"
        "  'schema_version': 'loopx_turn_result_v0',\n"
        "  'turn_key': request['turn_key'],\n"
        "  'result_kind': 'validated_progress',\n"
        "  'completed_phases': ['host_execute', 'typed_result'],\n"
        "  'classification': 'fixture_stage_swap',\n"
        "  'recommended_action': 'continue verified step',\n"
        "  'next_action': 'continue verified step',\n"
        "  'delivery_batch_scale': 'single_surface',\n"
        "  'delivery_outcome': 'outcome_progress',\n"
        "  'vision_unchanged_reason': 'Fixture objective remains active.',\n"
        "  'summary': 'Fixture host completed bounded work.',\n"
        "  'work_evidence': ['artifact:fixture-prefetch'],\n"
        "  'validation_evidence': ['check:fixture-validator'],\n"
        "}\n"
        "json.dump(result, sys.stdout)\n",
        encoding="utf-8",
    )
    validator = tmp_path / "validator.py"
    validator.write_text("import sys; sys.stdin.read()\n", encoding="utf-8")
    return runner, validator


def _switch_fixture_to_idle_monitor(registry: Path, runtime: Path) -> None:
    """Close the open executable fixture Todo and leave one non-due monitor_task."""
    add_goal_todo(
        registry_path=registry,
        runtime_root_arg=str(runtime),
        goal_id="loopx-turn-fixture",
        role="agent",
        text="Observe public fixture quietly.",
        task_class="continuous_monitor",
        claimed_by="codex-fixture",
        monitor_metadata={
            "target_key": "quiet-public-target",
            "cadence": "1h",
            "next_due_at": "2099-01-01T00:00:00+00:00",
            "watch_only": "true",
        },
    )
    complete_goal_todo(
        registry_path=registry,
        runtime_root_arg=str(runtime),
        goal_id="loopx-turn-fixture",
        todo_id="todo_fixture0001",
        agent_id="codex-fixture",
        claimed_by="codex-fixture",
        evidence="Fixture executable step settled before quiet monitor wait.",
        no_followup=True,
    )


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_default_off_turn_and_hook_have_zero_behavior_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    seen_log = tmp_path / "host_seen.json"
    runner, validator = _write_generic_host_and_validator(tmp_path, seen_log)
    route = ["--registry", str(registry), "--runtime-root", str(runtime)]

    code, payload = _invoke_cli(
        route,
        [
            "turn",
            "run-once",
            "--goal-id",
            "loopx-turn-fixture",
            "--agent-id",
            "codex-fixture",
            "--host",
            "generic-cli",
            "--project",
            str(project),
            "--host-adapter-request-schema",
            "loopx_turn_host_request_v1",
            "--host-adapter-command-json",
            json.dumps([sys.executable, str(runner)]),
            "--validation-command-json",
            json.dumps([sys.executable, str(validator)]),
            "--no-global-sync",
            "--execute",
        ],
    )
    assert code == 0, payload
    assert payload["status"] == "committed"
    assert "epoch_prefetch" not in payload
    assert "quiet_turn" not in payload
    assert not (runtime / "goals" / "loopx-turn-fixture" / "turn_prefetch_state.sqlite").exists()
    seen = json.loads(seen_log.read_text())
    assert len(seen) == 1 and seen[0]["epoch_prefetch"] is None

    # Codex context hook default-off check.
    ctx_dir = tmp_path / "codex-ctx"
    ctx_dir.mkdir(mode=0o700)
    capture_file = tmp_path / "capture.json"
    capture_sha = write_decision_capture(capture_file, {"summary": "keep default behavior"})
    codex_context._save(
        ctx_dir,
        {
            "session_id": "s-default",
            "cwd": str(tmp_path),
            "context_epoch": "epoch-1",
            "recovery": {"path": str(capture_file), "sha256": capture_sha, "command": f"read {capture_file}"},
        },
    )
    hook_res = codex_context.codex_context_hook(
        str(ctx_dir),
        {"session_id": "s-default", "cwd": str(tmp_path), "hook_event_name": "SessionStart", "source": "compact"},
    )
    assert "epochPrefetch" not in hook_res.get("hookSpecificOutput", {})
    assert not (ctx_dir / "epoch_prefetch.sqlite").exists()


@pytest.mark.parametrize(
    ("provider", "source_change", "inline", "fallback"),
    [
        ("sqlite", "removed-at-launch", True, "source_digest_mismatch"),
        ("file", None, True, None),
        ("file", None, True, "negative_net_savings"),
        ("sqlite", None, True, "negative_net_savings"),
        ("file", None, True, "incomplete_receipt_facts"),
        ("sqlite", None, True, "incomplete_receipt_facts"),
    ],
)
def test_turn_epoch_reset_prefetch_file_sqlite_once_only_replay_and_savings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
    source_change: str | None, inline: bool, fallback: str | None,
) -> None:
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    seen_log = tmp_path / "host_seen.json"
    runner, validator = _write_generic_host_and_validator(tmp_path, seen_log)
    route = ["--registry", str(registry), "--runtime-root", str(runtime)]

    # Create a large capture (>10KB noisy raw turns + compact selected summary) clearing token & cold-prefill gate.
    raw_history = [{"turn": idx, "log": f"verbose exploratory tool output row {idx} " * 4} for idx in range(60)]
    capture_payload = {
        "ok": True,
        "summary": {"next_probe": "verify solver parity", "blocker_count": 0},
        "exploratory_history": raw_history,
    }
    capture_file = tmp_path / "capture.json"
    capture_sha = write_decision_capture(capture_file, capture_payload)
    baseline_bytes = capture_file.stat().st_size
    assert baseline_bytes > 3000

    # Safe D8 context-read command selecting ONLY `/summary` via a single-shot call.
    prefetch_argv = [
        sys.executable,
        "-m",
        "loopx.cli",
        "--format",
        "json",
        "quota",
        "context-read",
        "--capture-file",
        str(capture_file),
        "--capture-sha256",
        capture_sha,
        "--select",
        "/summary",
    ]
    call_counter = {"count": 0}
    from loopx.control_plane.turn_driver import epoch_prefetch as ep_mod, host_process_transport
    from loopx.control_plane.turn_driver import executor

    real_subproc = ep_mod.run_bounded_prefetch_subprocess

    def counting_subproc(*args, **kwargs):
        call_counter["count"] += 1
        return real_subproc(*args, **kwargs)

    def invalidate_source():
        if source_change and source_change.startswith("removed-"):
            capture_file.unlink()
        else:
            capture_file.write_text('{"summary":"a different capture"}', encoding="utf-8")

    def apply_after_source_change(request, receipt, **kwargs):
        assert receipt["operator"] == "EpochReset"
        invalidate_source()
        return real_apply(request, receipt, **kwargs)

    def run_after_source_change(*args, launch_guard=None, **kwargs):
        @contextmanager
        def change_at_launch():
            with launch_guard() if launch_guard is not None else nullcontext():
                invalidate_source()
                yield

        return real_transport(*args, launch_guard=change_at_launch, **kwargs)

    monkeypatch.setattr(ep_mod, "run_bounded_prefetch_subprocess", counting_subproc)
    if source_change and source_change.endswith("-before-apply"):
        real_apply = ep_mod.apply_turn_epoch_prefetch_to_request
        monkeypatch.setattr(ep_mod, "apply_turn_epoch_prefetch_to_request", apply_after_source_change)
    if source_change and source_change.endswith("-at-launch"):
        real_transport = host_process_transport.run_host_process
        monkeypatch.setattr(host_process_transport, "run_host_process", run_after_source_change)
    if inline:
        build_request = executor._build_staged_dispatch_request

        def request_with_raw_context(plan):
            return {**build_request(plan), "exploratory_context": raw_history}

        monkeypatch.setattr(executor, "_build_staged_dispatch_request", request_with_raw_context)

    epoch_cfg = {
        "enabled": True,
        "initiator": "turn_driver",
        "context_epoch": "epoch-swap-1",
        "prefetch_command": prefetch_argv,
        "timeout_ms": 10000,
        "max_output_bytes": 4096,
        "reclaimed_turns": 25,
        "dropped_failures": 1,
        "failure_facts": ["earlier solver iteration failed exit=1 before fix"],
        "open_obligations": ["preserve regression test coverage"],
        "source_ref": {"path": str(capture_file), "sha256": capture_sha},
        "baseline_bytes": baseline_bytes,
        "replace_exploratory_context": inline,
    }

    long_run = fallback == "negative_net_savings"
    if long_run:
        # A Goal can protect epoch resets without enabling Todo folds.
        registered = json.loads(registry.read_text(encoding="utf-8"))
        policy = {"workload_class": "long_horizon"}
        registered["goals"][0]["policy"] = policy if provider == "file" else {"turn_execution": policy}
        registry.write_text(json.dumps(registered), encoding="utf-8")
        epoch_cfg["workload_class"] = "routine_smoke"
    overflow = fallback == "incomplete_receipt_facts"
    if overflow:
        # These facts exist only in the receipt inputs, never in exploratory_context.
        epoch_cfg["failure_facts"] = ["f" * 512 + " full failure detail"]
        epoch_cfg["open_obligations"] = [f"open obligation {index}" for index in range(1, 66)]

    turn_args = [
        "turn",
        "run-once",
        "--goal-id",
        "loopx-turn-fixture",
        "--agent-id",
        "codex-fixture",
        "--turn-instance-id",
        "stage-swap-once",
        "--host",
        "generic-cli",
        "--project",
        str(project),
        "--host-adapter-request-schema",
        "loopx_turn_host_request_v1",
        "--host-adapter-command-json",
        json.dumps([sys.executable, str(runner)]),
        "--validation-command-json",
        json.dumps([sys.executable, str(validator)]),
        "--epoch-prefetch-json",
        json.dumps(epoch_cfg),
        "--no-global-sync",
        "--execute",
    ]
    if long_run:
        bad_args = turn_args.copy()
        field, value = ("min_net_savings_tokens", 4095) if provider == "file" else ("cold_prefill_amortization_tokens", 0)
        bad_args[bad_args.index("--epoch-prefetch-json") + 1] = json.dumps({**epoch_cfg, field: value})
        code, rejected = _invoke_cli(route, bad_args)
        assert code != 0 and field in json.dumps(rejected)
        assert call_counter["count"] == 0 and not seen_log.exists()
    code1, first = _invoke_cli(route, turn_args)
    assert code1 == 0, first
    assert first["status"] == "committed"
    assert first["replayed"] is False
    assert call_counter["count"] == 1

    ep = first["epoch_prefetch"]
    turn_key = first["resume_turn_key"]
    jpath = turn_journal_path(runtime, goal_id="loopx-turn-fixture", turn_key=turn_key)
    journal_data = json.loads(jpath.read_text(encoding="utf-8"))
    seen = json.loads(seen_log.read_text(encoding="utf-8"))
    assert len(seen) == 1
    assert seen[0]["turn_key"] == turn_key
    if fallback is not None:
        assert ep["operator"] == "KeepRaw"
        assert ep["fallback_reason"] == fallback
        delivered = seen[0]["epoch_prefetch"]
        assert seen[0]["exploratory_context"] == (raw_history if inline else None)
        for observed in (ep, delivered, journal_data["epoch_prefetch"]):
            assert observed["operator"] == "KeepRaw"
            assert observed["round_trips_saved"] == 0
            assert observed.get("hydrated_text") is None
            assert not observed.get("prefetched_output")
            assert observed["preserved_failure_facts"] == epoch_cfg["failure_facts"]
            expected_obligations = epoch_cfg["open_obligations"]
            assert observed["preserved_open_obligations"][:len(expected_obligations)] == expected_obligations
        for observed in (ep, journal_data["epoch_prefetch"]):
            assert observed["bytes_saved"] == observed["net_savings_bytes"] == 0
    else:
        assert ep["operator"] == "EpochReset"
        assert ep["trust_level"] == "tool"
        assert ep["exit_code"] == 0
        assert ep["truncated"] is False
        assert ep["round_trips_saved"] == 1
        assert ep["bytes_saved"] > 0
        assert ep["hydrated_bytes"] < baseline_bytes
        assert "[Stage-then-Swap EpochReset Receipt | trust=tool]" in ep["hydrated_text"]
        assert "reclaimed_turns: 25" in ep["hydrated_text"]
        assert "dropped_failures: 1" in ep["hydrated_text"]
        assert "preserve regression test coverage" in ep["hydrated_text"]
        assert "verify solver parity" in ep["hydrated_text"]
        assert ep["replayed"] is False
        assert seen[0]["epoch_prefetch"]["operator"] == "EpochReset"
        if inline:
            assert seen[0]["exploratory_context"]["replaced_by_epoch_reset"] is True

    # Verify BOTH File (turn_journal + turn_prefetch file) AND SQLite hold the persisted completion.
    assert journal_data["epoch_prefetch"]["receipt_sha256"] == ep["receipt_sha256"]
    file_store_dir = runtime / "goals" / "loopx-turn-fixture" / "turn_prefetch"
    file_records = list(file_store_dir.glob("*.json"))
    assert len(file_records) == 1
    sqlite_db = runtime / "goals" / "loopx-turn-fixture" / "turn_prefetch_state.sqlite"
    assert sqlite_db.exists()
    with closing(sqlite3.connect(sqlite_db)) as conn:
        rows = conn.execute("SELECT operator, receipt_sha256 FROM epoch_prefetch_records").fetchall()
    if long_run:
        staged = json.loads(file_records[0].read_text(encoding="utf-8"))["record"]
        assert staged["min_net_savings_tokens"] == 4096
        assert 0 < staged["amortized_net_savings_tokens"] < 4096
        assert "semantic_unit_fold" not in first
    stage_operator = "KeepRaw" if overflow or long_run else "EpochReset"
    assert rows == [(stage_operator, ep["receipt_sha256"])]

    # Replay the exact Turn via --resume-turn-key (without --turn-instance-id): prefetch_command MUST NEVER execute again.
    replay_args = [
        arg
        for idx, arg in enumerate(turn_args)
        if arg not in {"--turn-instance-id", "stage-swap-once"}
        and not (idx > 0 and turn_args[idx - 1] == "--turn-instance-id")
    ] + ["--resume-turn-key", turn_key]
    code2, replay = _invoke_cli(route, replay_args)
    assert code2 == 0, replay
    assert replay["replayed"] is True
    assert call_counter["count"] == 1
    assert replay["epoch_prefetch"]["replayed"] is True
    assert replay["epoch_prefetch"]["executed"] is False
    assert replay["epoch_prefetch"]["operator"] == ep["operator"]
    assert replay["epoch_prefetch"]["hydrated_text"] == ep["hydrated_text"]
    assert len(json.loads(seen_log.read_text(encoding="utf-8"))) == 1
    if fallback is not None:
        assert not replay["epoch_prefetch"]["prefetched_output"]
        return


@pytest.mark.parametrize("failure_mode", ["launch_error", "pipe_error", "timeout", "passive_plugin", "reject_truncation"])
def test_codex_context_hook_epoch_prefetch_fails_closed_to_keep_raw_and_replays_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_mode: str,
) -> None:
    cwd = tmp_path / "removed" if failure_mode == "launch_error" else tmp_path
    ctx_dir = tmp_path / "codex-ctx"
    ctx_dir.mkdir(mode=0o700)
    capture_file = tmp_path / "capture.json"
    capture_sha = write_decision_capture(capture_file, {"big_payload": "data " * 500})
    codex_context._save(
        ctx_dir,
        {
            "session_id": "s1",
            "cwd": str(cwd),
            "context_epoch": "epoch-hook-1",
            "goal_id": "goal-a",
            "agent_id": "agent-a",
            "candidate": {"capture_bytes_verified": True},
            "recovery": {"path": str(capture_file), "sha256": capture_sha, "command": f"read {capture_file}"},
        },
    )
    codex_context.codex_context_hook(str(ctx_dir), {"session_id": "s1", "cwd": str(cwd), "hook_event_name": "PreCompact"})

    fifo_path = tmp_path / "hang.fifo"
    large_file = tmp_path / "large.txt"
    large_file.write_text("Z" * 1024, encoding="utf-8")

    cfg: dict = {
        "enabled": True,
        "initiator": "turn_driver",
        "timeout_ms": 2000,
        "max_output_bytes": 256,
        "failure_facts": ["validator exited 2 on module X"],
        "open_obligations": ["keep failure facts visible"],
    }
    if failure_mode == "command_error":
        cfg["prefetch_command"] = ["cat", str(tmp_path / "does-not-exist.txt")]
    elif failure_mode == "pipe_error":
        from loopx.control_plane.turn_driver import epoch_prefetch_io as ep_mod

        def unavailable_selector():
            raise OSError("cannot observe child pipes")

        monkeypatch.setattr(ep_mod, "selectors", SimpleNamespace(DefaultSelector=unavailable_selector))
        cfg["prefetch_command"] = ["cat", str(large_file)]
    elif failure_mode == "launch_error":
        cfg["prefetch_command"] = ["cat", str(large_file)]
    elif failure_mode == "timeout":
        os.mkfifo(fifo_path)
        cfg["prefetch_command"] = ["cat", str(fifo_path)]
        cfg["timeout_ms"] = 60
    elif failure_mode == "policy_violation":
        cfg["prefetch_command"] = ["git", "push", "origin", "main"]
    elif failure_mode == "passive_plugin":
        cfg["initiator"] = "history_view_policy"
        cfg["prefetch_command"] = ["cat", str(large_file)]
    elif failure_mode == "reject_truncation":
        cfg["prefetch_command"] = ["cat", str(large_file)]
        cfg["reject_on_truncation"] = True
        cfg["baseline_bytes"] = 5000

    res1 = codex_context.codex_context_hook(
        str(ctx_dir),
        {
            "session_id": "s1",
            "cwd": str(cwd),
            "hook_event_name": "SessionStart",
            "source": "compact",
            "epoch_prefetch": cfg,
        },
    )
    hook_out = res1["hookSpecificOutput"]
    ep = hook_out["epochPrefetch"]
    if failure_mode == "launch_error":
        assert ep["executed"] is False
    elif failure_mode == "pipe_error":
        assert ep["executed"] is True
    assert ep["operator"] == "KeepRaw"
    assert ep["status"] == "fallback_keep_raw"
    assert ep["round_trips_saved"] == 0
    assert ep["bytes_saved"] == 0
    assert "validator exited 2 on module X" in hook_out["additionalContext"]
    assert "keep failure facts visible" in hook_out["additionalContext"]
    assert f"read {capture_file}" in hook_out["additionalContext"]

    # Replay SessionStart(compact) MUST NOT re-execute prefetch_command.
    from loopx.control_plane.turn_driver import epoch_prefetch as ep_mod

    def fail_if_executed(*args, **kwargs):
        raise AssertionError("prefetch_command must never re-execute on replay")

    monkeypatch.setattr(ep_mod, "run_bounded_prefetch_subprocess", fail_if_executed)
    res2 = codex_context.codex_context_hook(
        str(ctx_dir),
        {
            "session_id": "s1",
            "cwd": str(cwd),
            "hook_event_name": "SessionStart",
            "source": "compact",
            "epoch_prefetch": cfg,
        },
    )
    assert res2["hookSpecificOutput"]["epochPrefetch"]["replayed"] is True
    assert res2["hookSpecificOutput"]["epochPrefetch"]["executed"] is False
    if fifo_path.exists():
        fifo_path.unlink()


def test_benchmark_cost_schema_and_token_capacity_record_telemetry_without_legacy_drift(tmp_path: Path) -> None:
    now = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
    row = normalize_benchmark_experiment_board_row(
        {
            "schema_version": BENCHMARK_EXPERIMENT_BOARD_ROW_SCHEMA_VERSION,
            "benchmark_id": "fixture@1",
            "study_id": "pareto-study",
            "case_id": "case-1",
            "run_id": "run-epoch-1",
            "arm_id": "epoch-reset",
            "arm_role": "treatment",
            "comparison_anchor_run_id": "run-baseline-1",
            "attempt": 1,
            "status": "completed",
            "observed_at": now.isoformat(),
            "model_id": "solver-model-v1",
            "protocol_id": "proto-v1",
            "comparison_protocol_id": "proto-v1",
            "claim_scope": "matched_study",
            "primary_metric": "score",
            "metrics": {"score": {"value": 9, "total": 10, "higher_is_better": True}},
            "countability": {
                "integrity_qualified": True,
                "official_result_present": True,
                "score_countable": True,
            },
            "treatment_fidelity": "qualified",
            "effort": {
                "duration_ms": 1000,
                "agent_steps": 4,
                "goal_turns": 2,
                "token_count": 3000,
                "estimated_cost_usd": 0.12,
                "cached_prefix_kv_tokens": 1800,
                "uncached_prefix_kv_tokens": 1200,
                "cold_uncached_prefix_kv_tokens": 900,
                "cold_cached_prefix_kv_tokens": 0,
                "warm_uncached_prefix_kv_tokens": 300,
                "warm_cached_prefix_kv_tokens": 1800,
                "prefetch_latency_ms": 15,
                "prefetch_bytes": 240,
                "prefetch_bytes_saved": 2600,
                "quiet_turn_skips": 2,
                "operator_counts": {"KeepRaw": 1, "FoldToReceipt": 0, "EpochReset": 2},
            },
        }
    )
    assert row["effort"]["operator_counts"] == {"KeepRaw": 1, "FoldToReceipt": 0, "EpochReset": 2}
    agg = _effort_aggregate([row])
    assert agg["operator_counts"] == {"KeepRaw": 1, "FoldToReceipt": 0, "EpochReset": 2}
    assert agg["cold_uncached_prefix_kv_tokens"]["mean"] == 900.0
    assert agg["warm_cached_prefix_kv_tokens"]["mean"] == 1800.0

    # Token capacity telemetry records cold/warm KV & operator counts while keeping omit-when-absent parity.
    cap_path = tmp_path / "token-capacity.json"
    configure_benchmark_token_capacity(
        cap_path,
        build_benchmark_token_capacity_policy(quota_tokens_per_minute=1_000_000),
        execute=True,
        observed_at=now.isoformat(),
    )
    observe_benchmark_token_usage(
        cap_path,
        {
            "schema_version": BENCHMARK_TOKEN_USAGE_SAMPLE_SCHEMA_VERSION,
            "sample_id": "cold-epoch",
            "observed_at": now.isoformat(),
            "metering_state": "measured",
            "request_count": 1,
            "uncached_input_tokens": 900,
            "cached_input_tokens": 0,
            "output_tokens": 50,
            "cache_regime": "cold",
            "operator_counts": {"KeepRaw": 0, "FoldToReceipt": 0, "EpochReset": 1},
            "prefetch_latency_ms": 15,
            "prefetch_bytes": 240,
            "prefetch_bytes_saved": 2600,
        },
        execute=True,
        recorded_at=now.isoformat(),
    )
    observe_benchmark_token_usage(
        cap_path,
        {
            "schema_version": BENCHMARK_TOKEN_USAGE_SAMPLE_SCHEMA_VERSION,
            "sample_id": "warm-follow",
            "observed_at": now.isoformat(),
            "metering_state": "measured",
            "request_count": 1,
            "uncached_input_tokens": 300,
            "cached_input_tokens": 1800,
            "output_tokens": 40,
            "cache_regime": "warm",
            "operator_counts": {"KeepRaw": 1, "FoldToReceipt": 0, "EpochReset": 0},
            "quiet_turn_skips": 2,
        },
        execute=True,
        recorded_at=now.isoformat(),
    )
    status = build_benchmark_token_capacity_status(
        read_benchmark_token_capacity_state(cap_path), observed_at=now.isoformat()
    )
    usage = status["usage"]
    assert usage["prefix_kv"]["cold"] == {"request_count": 1, "uncached_prefix_kv_tokens": 900, "cached_prefix_kv_tokens": 0}
    assert usage["prefix_kv"]["warm"] == {"request_count": 1, "uncached_prefix_kv_tokens": 300, "cached_prefix_kv_tokens": 1800}
    assert usage["context_policy"]["operator_counts"] == {"KeepRaw": 1, "FoldToReceipt": 0, "EpochReset": 1}
    assert usage["context_policy"]["quiet_turn_skips"] == 2
    assert usage["context_policy"]["prefetch_latency_ms"] == 15
    assert usage["context_policy"]["prefetch_bytes"] == 240
    assert usage["context_policy"]["prefetch_bytes_saved"] == 2600


def _plan_isolated_turn(route, turn_id):
    return _invoke_cli(
        route,
        [
            "turn",
            "plan",
            "--goal-id",
            "loopx-turn-fixture",
            "--agent-id",
            "codex-fixture",
            "--turn-instance-id",
            turn_id,
            "--host",
            "generic-cli",
            "--execution-mode",
            "isolated-headless",
            "--scheduler-owner",
            "outer_controller",
            "--include-transaction-detail",
        ],
    )


def test_committed_turn_replay_with_altered_epoch_prefetch_never_reexecutes_and_partial_page_keeps_raw(
    tmp_path: Path,
) -> None:
    # Partial page (eof=false) via real context-read --page-bytes MUST fail closed to KeepRaw.
    # (Altered epoch_prefetch replay on committed Turn is enforced end-to-end in VT-STAGE-FOLD-01.)
    big_cap = tmp_path / "big_cap.json"
    big_raw = json.dumps({"big": "b" * 16000})
    big_cap.write_text(big_raw, encoding="utf-8")
    big_sha = hashlib.sha256(big_raw.encode("utf-8")).hexdigest()
    partial_receipt = resolve_or_execute_epoch_prefetch(
        epoch_prefetch={
            "enabled": True,
            "prefetch_command": [
                sys.executable,
                "-m",
                "loopx.cli",
                "--format",
                "json",
                "quota",
                "context-read",
                "--capture-file",
                str(big_cap),
                "--capture-sha256",
                big_sha,
                "--select",
                "/big",
                "--page-bytes",
                "1600",
            ],
            "timeout_ms": 10000,
            "max_output_bytes": 16384,
        },
        scope_key="partial:eof:test",
        context_epoch="epoch-partial-1",
        file_store_dir=tmp_path / "ep_partial",
        sqlite_path=tmp_path / "ep_partial.sqlite",
        source_ref={"path": str(big_cap), "sha256": big_sha},
        baseline_bytes=len(big_raw.encode("utf-8")),
        cwd=Path.cwd(),
    )
    assert partial_receipt is not None
    assert partial_receipt["operator"] == "KeepRaw"
    assert partial_receipt["fallback_reason"] == "incomplete_output"
    assert partial_receipt["truncated"] is True
    assert partial_receipt["preserves_raw_state"] is True
    assert partial_receipt["round_trips_saved"] == 0
    assert partial_receipt["bytes_saved"] == 0


def test_inflight_quiet_turn_settlement_recovery_after_spend_failure_never_skips(
    tmp_path: Path,
) -> None:
    from loopx.control_plane.turn_driver.epoch_prefetch import commit_quiet_turn_state
    from loopx.control_plane.turn_driver.executor import run_loopx_turn_once

    project, runtime, registry = _write_live_fixture(tmp_path)
    route = ["--registry", str(registry), "--runtime-root", str(runtime)]
    c, plan = _invoke_cli(
        route,
        [
            "turn",
            "plan",
            "--goal-id",
            "loopx-turn-fixture",
            "--agent-id",
            "codex-fixture",
            "--turn-instance-id",
            "qt-inflight-settle",
            "--host",
            "generic-cli",
            "--execution-mode",
            "isolated-headless",
            "--scheduler-owner",
            "outer_controller",
            "--include-transaction-detail",
        ],
    )
    assert c == 0, plan

    digest = hashlib.sha256(b"same-digest-after-host").hexdigest()
    qt_cfg = {
        "enabled": True,
        "quiet_noop_allowed": True,
        "current_state_digest": digest,
    }
    scope_key = "turn_driver:loopx-turn-fixture:codex-fixture"
    goal_root = runtime / "goals" / "loopx-turn-fixture"
    host_calls = {"n": 0}
    spend_calls = {"n": 0}

    def fake_host(req: dict) -> dict:
        host_calls["n"] += 1
        return {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": req["turn_key"],
            "result_kind": "validated_progress",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "quiet_probe",
            "recommended_action": "wait",
            "next_action": "wait",
            "delivery_batch_scale": "single_surface",
            "delivery_outcome": "outcome_progress",
            "vision_unchanged_reason": "Unchanged state.",
            "summary": "Host completed before transient spend error.",
            "work_evidence": ["artifact:inflight"],
            "validation_evidence": ["check:inflight"],
        }

    def ok_noop(*_a: object, **_k: object) -> dict[str, object]:
        return {"ok": True, "appended": True, "classification": "quiet_probe", "recommended_action": "wait"}

    def flaky_spend(*_a: object, **_k: object) -> dict[str, object]:
        spend_calls["n"] += 1
        if spend_calls["n"] == 1:
            raise RuntimeError("transient spend interruption")
        return {"ok": True, "appended": True, "receipt": {"status": "committed"}}

    with pytest.raises(RuntimeError, match="transient spend interruption"):
        run_loopx_turn_once(
            plan,
            host_runner=fake_host,
            project=project,
            runtime_root=runtime,
            goal_id="loopx-turn-fixture",
            timeout_seconds=10.0,
            execute=True,
            task_validator=lambda p, r: {"status": "passed", "validator_kind": "callback", "summary": "ok"},
            writeback=ok_noop,
            spend=flaky_spend,
            scheduler=lambda *a, **k: {"ok": True, "acknowledged": True, "completed": True},
            quiet_turn=qt_cfg,
        )
    assert host_calls["n"] == 1
    assert spend_calls["n"] == 1

    # Even if quiet_turn_state already records the exact same state_digest on disk
    # while this Turn's journal sits in flight waiting on settlement (needs_host=False),
    # resuming the in-flight journal MUST finish spend() instead of skipping!
    commit_quiet_turn_state(
        scope_key=scope_key,
        file_path=goal_root / "quiet_turn" / f"{hashlib.sha256(scope_key.encode()).hexdigest()}.json",
        sqlite_path=goal_root / "turn_prefetch_state.sqlite",
        state_digest=digest,
        metadata={"enabled": True},
    )
    r2 = run_loopx_turn_once(
        plan,
        host_runner=fake_host,
        project=project,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        timeout_seconds=10.0,
        execute=True,
        task_validator=lambda p, r: {"status": "passed", "validator_kind": "callback", "summary": "ok"},
        writeback=ok_noop,
        spend=flaky_spend,
        spend_resolver=lambda _ref: {"kind": "absent"},
        scheduler=lambda *a, **k: {"ok": True, "acknowledged": True, "completed": True},
        quiet_turn=qt_cfg,
    )
    assert host_calls["n"] == 1
    assert spend_calls["n"] == 2
    assert r2["status"] == "committed" and r2["ok"] is True
    tel = collect_context_policy_telemetry(runtime, goal_id="loopx-turn-fixture")
    assert tel["quiet_turn_skips"] == 0


def test_collect_context_policy_telemetry_prefers_usage_prefix_kv_and_compacted_cold(
    tmp_path: Path,
) -> None:
    runtime = tmp_path / "runtime"
    (runtime / "goals" / "g1").mkdir(parents=True)
    # 1) Prefers usage["context_policy_telemetry"]["prefix_kv"] over flat/request fallback
    usage_with_cpt = {
        "context_policy_telemetry": {
            "prefix_kv": {
                "cold": {"requests": 2, "uncached_prefix_kv_tokens": 500, "cached_prefix_kv_tokens": 100},
                "warm": {"requests": 3, "uncached_prefix_kv_tokens": 90, "cached_prefix_kv_tokens": 900},
            }
        },
        "request_coverage": {
            "requests": [{"input_tokens": 100, "cached_input_tokens": 80}],
        },
    }
    tel = collect_context_policy_telemetry(runtime, goal_id="g1", usage=usage_with_cpt)
    assert tel["prefix_kv"] == usage_with_cpt["context_policy_telemetry"]["prefix_kv"]

    # 2) Fallback on request_coverage classifies compacted=True as cold even when cached_input_tokens > 0
    usage_requests = {
        "request_coverage": {
            "requests": [
                {"input_tokens": 200, "cached_input_tokens": 150, "compacted": True},
                {"input_tokens": 120, "cached_input_tokens": 90, "compacted": False},
            ]
        }
    }
    tel2 = collect_context_policy_telemetry(runtime, goal_id="g1", usage=usage_requests)
    assert tel2["prefix_kv"]["cold"] == {
        "requests": 1,
        "uncached_prefix_kv_tokens": 50,
        "cached_prefix_kv_tokens": 150,
    }
    assert tel2["prefix_kv"]["warm"] == {
        "requests": 1,
        "uncached_prefix_kv_tokens": 30,
        "cached_prefix_kv_tokens": 90,
    }


def test_codex_cli_prompt_single_emission_and_rendered_prompt_net_byte_gate(tmp_path: Path) -> None:
    """PR #9213 P2: single-emission in _render_prompt + real rendered-prompt net byte check/gate."""
    from loopx.control_plane.turn_driver.codex_cli import _prompt
    from loopx.control_plane.turn_driver.epoch_prefetch import apply_turn_epoch_prefetch_to_request
    from loopx.control_plane.turn_driver.executor import build_loopx_turn_host_request

    _project, runtime, registry = _write_live_fixture(tmp_path, provider="file")
    c, plan = _invoke_cli(
        ["--registry", str(registry), "--runtime-root", str(runtime)],
        [
            "turn", "plan",
            "--goal-id", "loopx-turn-fixture",
            "--agent-id", "codex-fixture",
            "--turn-instance-id", "prompt-gate-1",
            "--host", "generic-cli",
            "--execution-mode", "isolated-headless",
            "--scheduler-owner", "outer_controller",
            "--include-transaction-detail",
        ],
    )
    assert c == 0, plan

    base_req = build_loopx_turn_host_request(plan)
    base_req["session"] = {**base_req["session"], "action": "resume"}
    base_req["exploratory_context"] = [
        {"turn": i, "summary": f"verbose exploratory tool output row {i} " * 5}
        for i in range(40)
    ]
    baseline_prompt = _prompt(base_req)
    baseline_prompt_bytes = len(baseline_prompt.encode("utf-8"))
    assert baseline_prompt_bytes > 10_000

    hydrated = "[Stage-then-Swap EpochReset Receipt | trust=tool]\ncontext_epoch: e-prompt\n--- prefetched_output ---\nSUMMARY_OK"
    receipt = {
        "schema_version": "loopx_epoch_prefetch_receipt_v0",
        "operator": "EpochReset",
        "status": "committed",
        "trust_level": "tool",
        "context_epoch": "e-prompt",
        "source_ref": None,
        "header_fields": {"failure_facts": ["earlier test failed"], "open_obligations": ["keep obligation"]},
        "hydrated_text": hydrated,
        "baseline_bytes": 8000,
        "bytes_saved": 7061,
        "net_savings_bytes": 7061,
        "round_trips_saved": 1,
        "replayed": False,
    }

    # 1. Default append mode (replace_exploratory_context=False) MUST NOT grow prompt while claiming savings!
    appended = apply_turn_epoch_prefetch_to_request(
        base_req, receipt, replace_exploratory_context=False, host="codex-cli",
    )
    appended_ep = appended["epoch_prefetch"]
    assert appended_ep["operator"] == "KeepRaw"
    assert appended_ep["fallback_reason"] == "negative_net_savings"
    assert appended_ep["bytes_saved"] == 0
    assert appended_ep["round_trips_saved"] == 0
    assert appended["exploratory_context"] == base_req["exploratory_context"]
    appended_prompt = _prompt(appended)
    assert hydrated not in appended_prompt
    assert appended_prompt.count("earlier test failed") == 1

    # 2. Explicit replace_exploratory_context=True shrinks rendered prompt and emits hydrated_text ONCE.
    replaced = apply_turn_epoch_prefetch_to_request(
        base_req, receipt, replace_exploratory_context=True, host="codex-cli",
    )
    replaced_ep = replaced["epoch_prefetch"]
    replaced_prompt = _prompt(replaced)
    replaced_prompt_bytes = len(replaced_prompt.encode("utf-8"))
    real_saved = baseline_prompt_bytes - replaced_prompt_bytes
    assert replaced_ep["operator"] == "EpochReset"
    assert replaced_prompt.count(hydrated) == 1
    assert real_saved > 0
    assert replaced_ep["bytes_saved"] == min(7061, real_saved)
    assert replaced_ep["rendered_prompt_baseline_bytes"] == baseline_prompt_bytes
    assert replaced_ep["rendered_prompt_delivered_bytes"] == replaced_prompt_bytes


def _quiet_turn_fixture_callbacks(seen_hosts: list[str] | None = None, admit_counter: dict[str, int] | None = None):
    def fake_admit(_payload: dict) -> dict:
        if admit_counter is not None:
            admit_counter["n"] += 1
        return {"admitted": True}

    def fake_host(req: dict) -> dict:
        if seen_hosts is not None:
            seen_hosts.append(req["turn_key"])
        return {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": req["turn_key"],
            "result_kind": "validated_progress",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "quiet_probe",
            "recommended_action": "wait",
            "next_action": "wait",
            "delivery_batch_scale": "single_surface",
            "delivery_outcome": "outcome_progress",
            "vision_unchanged_reason": "Unchanged state.",
            "summary": "Fixture host turn completed.",
            "work_evidence": ["artifact:turn-ok"],
            "validation_evidence": ["check:turn-ok"],
        }

    def ok_noop(*_args: object, **_kwargs: object) -> dict[str, object]:
        return {"ok": True, "appended": True, "classification": "quiet_probe", "recommended_action": "wait"}

    return fake_admit, fake_host, ok_noop


@pytest.mark.parametrize("provider", ["sqlite"])
def test_quiet_turn_skip_replay_idempotency_and_post_skip_host_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    route = ["--registry", str(registry), "--runtime-root", str(runtime)]
    from loopx.control_plane.turn_driver.executor import run_loopx_turn_once

    def _plan(turn_id: str) -> dict:
        c, p = _plan_isolated_turn(route, turn_id)
        assert c == 0, p
        return p

    digest_v1 = "b" * 64
    digest_v2 = "c" * 64
    seen_hosts: list[str] = []
    admit_calls = {"n": 0}
    fake_admit, fake_host, ok_noop = _quiet_turn_fixture_callbacks(seen_hosts, admit_calls)
    qt_v1 = {
        "enabled": True,
        "current_state_digest": digest_v1,
        "skip_host_when_unchanged": True,
    }

    # Commit initial digest on Turn 1, then move to non-due monitor wait Turn.
    r1 = run_loopx_turn_once(
        _plan("seed-skip-1"),
        host_runner=fake_host,
        admit_start=fake_admit,
        project=project,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        timeout_seconds=10.0,
        execute=True,
        task_validator=lambda p, r: {"status": "passed", "validator_kind": "callback", "summary": "ok"},
        writeback=ok_noop,
        spend=lambda *a, **k: {"ok": True, "appended": True, "receipt": {"status": "committed"}},
        scheduler=lambda *a, **k: {"ok": True, "acknowledged": True},
        quiet_turn=qt_v1,
    )
    assert r1["ok"] is True and admit_calls["n"] == 1 and len(seen_hosts) == 1

    _switch_fixture_to_idle_monitor(registry, runtime)
    skip_plan = _plan("quiet-skip-once")
    turn_key = skip_plan["transaction"]["turn_key"]

    r_skip = run_loopx_turn_once(
        skip_plan,
        host_runner=fake_host,
        admit_start=fake_admit,
        project=project,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        timeout_seconds=10.0,
        execute=True,
        task_validator=lambda p, r: {"status": "passed", "validator_kind": "callback", "summary": "ok"},
        writeback=ok_noop,
        spend=lambda *a, **k: {"ok": True, "appended": True, "receipt": {"status": "committed"}},
        scheduler=lambda *a, **k: {"ok": True, "acknowledged": True},
        quiet_turn=qt_v1,
    )
    assert r_skip["status"] == "skipped" and r_skip["replayed"] is False
    assert admit_calls["n"] == 1 and len(seen_hosts) == 1

    goal_root = runtime / "goals" / "loopx-turn-fixture"
    skip_file = goal_root / "quiet_turn" / "skips" / f"{hashlib.sha256(turn_key.encode('utf-8')).hexdigest()}.json"
    sqlite_path = goal_root / "turn_prefetch_state.sqlite"
    orig_file_bytes = skip_file.read_bytes()
    orig_file_mtime_ns = skip_file.stat().st_mtime_ns
    with closing(sqlite3.connect(sqlite_path, timeout=5.0)) as conn:
        sqlite_rows_before = conn.execute(
            "SELECT turn_key, scope_key, state_digest, receipt_json, recorded_at FROM quiet_turn_skips ORDER BY turn_key"
        ).fetchall()
    assert len(sqlite_rows_before) == 1

    # Retry 1: exact same Turn identity -> terminal replay, File & SQLite skip receipts UNTOUCHED!
    r_retry_same = run_loopx_turn_once(
        skip_plan,
        host_runner=fake_host,
        admit_start=fake_admit,
        project=project,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        timeout_seconds=10.0,
        execute=True,
        task_validator=lambda p, r: {"status": "passed", "validator_kind": "callback", "summary": "ok"},
        writeback=ok_noop,
        spend=lambda *a, **k: {"ok": True, "appended": True, "receipt": {"status": "committed"}},
        scheduler=lambda *a, **k: {"ok": True, "acknowledged": True},
        quiet_turn=qt_v1,
    )
    assert r_retry_same["status"] == "skipped" and r_retry_same["replayed"] is True
    assert r_retry_same["quiet_turn"]["replayed"] is True
    assert admit_calls["n"] == 1 and len(seen_hosts) == 1
    assert skip_file.read_bytes() == orig_file_bytes
    assert skip_file.stat().st_mtime_ns == orig_file_mtime_ns
    with closing(sqlite3.connect(sqlite_path, timeout=5.0)) as conn:
        assert conn.execute(
            "SELECT turn_key, scope_key, state_digest, receipt_json, recorded_at FROM quiet_turn_skips ORDER BY turn_key"
        ).fetchall() == sqlite_rows_before

    # Retry 2: same Turn identity after state_digest changes -> MUST still replay skip & block admission/host!
    r_retry_changed_digest = run_loopx_turn_once(
        skip_plan,
        host_runner=fake_host,
        admit_start=fake_admit,
        project=project,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        timeout_seconds=10.0,
        execute=True,
        task_validator=lambda p, r: {"status": "passed", "validator_kind": "callback", "summary": "ok"},
        writeback=ok_noop,
        spend=lambda *a, **k: {"ok": True, "appended": True, "receipt": {"status": "committed"}},
        scheduler=lambda *a, **k: {"ok": True, "acknowledged": True},
        quiet_turn={"enabled": True, "current_state_digest": digest_v2, "state_changed": True, "skip_host_when_unchanged": True},
    )
    assert r_retry_changed_digest["status"] == "skipped" and r_retry_changed_digest["replayed"] is True
    assert r_retry_changed_digest["quiet_turn"]["state_digest"] == digest_v1
    assert admit_calls["n"] == 1 and len(seen_hosts) == 1

    # Retry 3: same Turn identity with quiet_turn=False -> MUST still block host invocation & journal creation!
    r_retry_disabled = run_loopx_turn_once(
        skip_plan,
        host_runner=fake_host,
        admit_start=fake_admit,
        project=project,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        timeout_seconds=10.0,
        execute=True,
        task_validator=lambda p, r: {"status": "passed", "validator_kind": "callback", "summary": "ok"},
        writeback=ok_noop,
        spend=lambda *a, **k: {"ok": True, "appended": True, "receipt": {"status": "committed"}},
        scheduler=lambda *a, **k: {"ok": True, "acknowledged": True},
        quiet_turn=False,
    )
    assert r_retry_disabled["status"] == "skipped" and r_retry_disabled["replayed"] is True
    assert admit_calls["n"] == 1 and len(seen_hosts) == 1
    assert not turn_journal_path(runtime, goal_id="loopx-turn-fixture", turn_key=turn_key).exists()
    assert skip_file.read_bytes() == orig_file_bytes
    assert skip_file.stat().st_mtime_ns == orig_file_mtime_ns
    assert collect_context_policy_telemetry(runtime, goal_id="loopx-turn-fixture")["quiet_turn_skips"] == 1


@pytest.mark.parametrize("provider", ["file"])
def test_quiet_turn_skip_single_store_crash_healing_and_fail_closed_conflicts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    route = ["--registry", str(registry), "--runtime-root", str(runtime)]
    from loopx.control_plane.turn_driver.executor import run_loopx_turn_once

    def _plan(turn_id: str) -> dict:
        c, p = _plan_isolated_turn(route, turn_id)
        assert c == 0, p
        return p

    digest = "d" * 64
    seen_hosts: list[str] = []
    admit_calls = {"n": 0}
    fake_admit, fake_host, ok_noop = _quiet_turn_fixture_callbacks(seen_hosts, admit_calls)
    qt_cfg = {"enabled": True, "current_state_digest": digest, "skip_host_when_unchanged": True}

    run_loopx_turn_once(
        _plan("heal-seed"),
        host_runner=fake_host,
        admit_start=fake_admit,
        project=project,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        timeout_seconds=10.0,
        execute=True,
        task_validator=lambda p, r: {"status": "passed", "validator_kind": "callback", "summary": "ok"},
        writeback=ok_noop,
        spend=lambda *a, **k: {"ok": True, "appended": True, "receipt": {"status": "committed"}},
        scheduler=lambda *a, **k: {"ok": True, "acknowledged": True},
        quiet_turn=qt_cfg,
    )
    _switch_fixture_to_idle_monitor(registry, runtime)
    skip_plan = _plan("heal-skip")
    turn_key = skip_plan["transaction"]["turn_key"]
    r_skip = run_loopx_turn_once(
        skip_plan,
        host_runner=fake_host,
        admit_start=fake_admit,
        project=project,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        timeout_seconds=10.0,
        execute=True,
        task_validator=lambda p, r: {"status": "passed", "validator_kind": "callback", "summary": "ok"},
        writeback=ok_noop,
        spend=lambda *a, **k: {"ok": True, "appended": True, "receipt": {"status": "committed"}},
        scheduler=lambda *a, **k: {"ok": True, "acknowledged": True},
        quiet_turn=qt_cfg,
    )
    assert r_skip["status"] == "skipped" and admit_calls["n"] == 1 and len(seen_hosts) == 1

    goal_root = runtime / "goals" / "loopx-turn-fixture"
    skip_file = goal_root / "quiet_turn" / "skips" / f"{hashlib.sha256(turn_key.encode('utf-8')).hexdigest()}.json"
    sqlite_path = goal_root / "turn_prefetch_state.sqlite"
    orig_bytes = skip_file.read_bytes()
    orig_payload = json.loads(orig_bytes.decode("utf-8"))

    # 1. Drop SQLite row only -> replay crash-heals SQLite while leaving File untouched.
    with closing(sqlite3.connect(sqlite_path, timeout=5.0)) as conn:
        conn.execute("DELETE FROM quiet_turn_skips WHERE turn_key = ?", (turn_key,))
        conn.commit()
    mtime_before_heal = skip_file.stat().st_mtime_ns
    r_heal_sql = run_loopx_turn_once(
        skip_plan,
        host_runner=fake_host,
        admit_start=fake_admit,
        project=project,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        timeout_seconds=10.0,
        execute=True,
        task_validator=lambda p, r: {"status": "passed", "validator_kind": "callback", "summary": "ok"},
        writeback=ok_noop,
        spend=lambda *a, **k: {"ok": True, "appended": True, "receipt": {"status": "committed"}},
        scheduler=lambda *a, **k: {"ok": True, "acknowledged": True},
        quiet_turn=False,
    )
    assert r_heal_sql["status"] == "skipped" and r_heal_sql["replayed"] is True
    assert skip_file.stat().st_mtime_ns == mtime_before_heal
    with closing(sqlite3.connect(sqlite_path, timeout=5.0)) as conn:
        healed_row = conn.execute(
            "SELECT recorded_at, receipt_json FROM quiet_turn_skips WHERE turn_key = ?",
            (turn_key,),
        ).fetchone()
    assert healed_row is not None and healed_row[0] == orig_payload["recorded_at"]

    # 2. Delete File skip receipt only -> replay crash-heals File with identical recorded_at & skips host!
    skip_file.unlink()
    r_heal_file = run_loopx_turn_once(
        skip_plan,
        host_runner=fake_host,
        admit_start=fake_admit,
        project=project,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        timeout_seconds=10.0,
        execute=True,
        task_validator=lambda p, r: {"status": "passed", "validator_kind": "callback", "summary": "ok"},
        writeback=ok_noop,
        spend=lambda *a, **k: {"ok": True, "appended": True, "receipt": {"status": "committed"}},
        scheduler=lambda *a, **k: {"ok": True, "acknowledged": True},
        quiet_turn=qt_cfg,
    )
    assert r_heal_file["status"] == "skipped" and r_heal_file["replayed"] is True
    assert json.loads(skip_file.read_text(encoding="utf-8")) == orig_payload
    assert admit_calls["n"] == 1 and len(seen_hosts) == 1

    # 3. Conflict between File and SQLite skip receipts MUST fail closed without invoking Host.
    tampered = dict(orig_payload)
    tampered["state_digest"] = "0" * 64
    skip_file.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(ValueError, match="Conflicting File and SQLite Quiet-Turn skip receipts"):
        run_loopx_turn_once(
            skip_plan,
            host_runner=fake_host,
            admit_start=fake_admit,
            project=project,
            runtime_root=runtime,
            goal_id="loopx-turn-fixture",
            timeout_seconds=10.0,
            execute=True,
            task_validator=lambda p, r: {"status": "passed", "validator_kind": "callback", "summary": "ok"},
            writeback=ok_noop,
            spend=lambda *a, **k: {"ok": True, "appended": True, "receipt": {"status": "committed"}},
            scheduler=lambda *a, **k: {"ok": True, "acknowledged": True},
            quiet_turn=qt_cfg,
        )
    assert admit_calls["n"] == 1 and len(seen_hosts) == 1

    # 4. Corrupt File skip receipt MUST fail closed without falling back to Host.
    skip_file.write_text("{corrupt", encoding="utf-8")
    with pytest.raises(ValueError, match="Corrupt File Quiet-Turn skip receipt"):
        run_loopx_turn_once(
            skip_plan,
            host_runner=fake_host,
            admit_start=fake_admit,
            project=project,
            runtime_root=runtime,
            goal_id="loopx-turn-fixture",
            timeout_seconds=10.0,
            execute=True,
            task_validator=lambda p, r: {"status": "passed", "validator_kind": "callback", "summary": "ok"},
            writeback=ok_noop,
            spend=lambda *a, **k: {"ok": True, "appended": True, "receipt": {"status": "committed"}},
            scheduler=lambda *a, **k: {"ok": True, "acknowledged": True},
            quiet_turn=qt_cfg,
        )
    assert admit_calls["n"] == 1 and len(seen_hosts) == 1


def test_long_epoch_charges_session_start_wrapper_without_rewriting_history(tmp_path: Path) -> None:
    from loopx.control_plane.turn_driver.epoch_prefetch import count_verifiable_tokens

    ctx = tmp_path / "context"
    ctx.mkdir(mode=0o700)
    capture = tmp_path / "capture.json"
    digest = write_decision_capture(capture, {"summary": "next", "history": "detail " * 6200})
    session = {"session_id": "hook", "cwd": str(tmp_path)}
    codex_context._save(ctx, {
        **session, "context_epoch": "long",
        "candidate": {"capture_bytes_verified": True},
        "recovery": {"path": str(capture), "sha256": digest, "command": f"read {capture}"},
    })
    codex_context.codex_context_hook(str(ctx), {**session, "hook_event_name": "PreCompact"})

    def start(floor: int) -> dict:
        policy = {
            "enabled": True, "workload_class": "long_horizon",
            "min_net_savings_tokens": floor, "cold_prefill_amortization_tokens": 128,
            "prefetch_command": [
                sys.executable, "-m", "loopx.cli", "--format", "json", "quota", "context-read",
                "--capture-file", str(capture), "--capture-sha256", digest, "--select", "/summary",
            ],
        }
        return codex_context.codex_context_hook(str(ctx), {
            **session, "hook_event_name": "SessionStart", "source": "compact", "epoch_prefetch": policy,
        })["hookSpecificOutput"]

    first = start(4096)
    assert first["epochPrefetch"]["operator"] == "EpochReset"
    before = count_verifiable_tokens(capture.read_text(encoding="utf-8"))
    after = count_verifiable_tokens(first["additionalContext"])
    assert before and after
    net = before[0] - after[0] - 128
    assert net >= 4096
    denied = start(net + 1)
    assert denied["epochPrefetch"]["operator"] == "KeepRaw"
    assert denied["epochPrefetch"]["fallback_reason"] == "negative_net_savings"
    assert f"read {capture}" in denied["additionalContext"]
    exact = start(net)
    assert exact["epochPrefetch"]["replayed"] and not exact["epochPrefetch"]["executed"]
    assert exact["additionalContext"] == first["additionalContext"]


def test_long_horizon_epoch_budget_on_first_swap_and_replay(tmp_path: Path) -> None:
    capture = tmp_path / "capture.json"
    digest = write_decision_capture(capture, {"summary": "next", "history": "detail " * 2600})
    policy = {
        "enabled": True,
        "prefetch_command": [
            sys.executable, "-m", "loopx.cli", "--format", "json", "quota", "context-read",
            "--capture-file", str(capture), "--capture-sha256", digest, "--select", "/summary",
        ],
    }
    long_run = {**policy, "workload_class": "long_horizon"}

    def resolve(config: dict, epoch: str, *, replay: bool = False):
        def unexpected(*args, **kwargs):
            pytest.fail("replay executed the observation again")

        return resolve_or_execute_epoch_prefetch(
            epoch_prefetch=config,
            scope_key="session",
            context_epoch=epoch,
            file_store_dir=tmp_path / "records",
            sqlite_path=tmp_path / "records.sqlite",
            source_ref={"path": str(capture), "sha256": digest},
            failure_facts=[] if replay else ["first attempt failed"],
            open_obligations=["verify the next attempt"],
            runner=unexpected if replay else None,
        )

    # A cached interactive success cannot authorize a later long-horizon reset.
    initial = resolve(policy, "interactive")
    assert initial["operator"] == "EpochReset"
    assert 64 <= initial["amortized_net_savings_tokens"] < 4096
    fresh = resolve(long_run, "fresh")
    replayed = resolve(long_run, "interactive", replay=True)
    assert fresh["executed"] and not fresh["replayed"]
    assert replayed["replayed"] and not replayed["executed"]
    for result in (fresh, replayed):
        assert result["operator"] == "KeepRaw"
        assert result["fallback_reason"] == "negative_net_savings"
        assert result["min_net_savings_tokens"] == 4096
        assert result["cold_prefill_amortization_tokens"] > 0
        assert result["bytes_saved"] == result["round_trips_saved"] == 0
        assert result["preserved_failure_facts"] == ["first attempt failed"]
        assert result["preserved_open_obligations"] == ["verify the next attempt"]
    original = resolve(policy, "interactive", replay=True)
    assert original["receipt_sha256"] == initial["receipt_sha256"]


def test_stage_then_swap_token_gate_blocks_byte_shrink_when_tokens_grow_or_fail_cold_prefill(
    tmp_path: Path,
) -> None:
    """PR #9213 P2 #1: gate EpochReset on verifiable token net savings minus cold-prefill amortization."""
    from loopx.control_plane.turn_driver.codex_cli import _prompt
    from loopx.control_plane.turn_driver.epoch_prefetch import (
        apply_turn_epoch_prefetch_to_request,
        count_verifiable_tokens,
    )
    from loopx.control_plane.turn_driver.executor import build_loopx_turn_host_request

    project, runtime, registry = _write_live_fixture(tmp_path, provider="file")
    seen_log = tmp_path / "cf_seen.json"
    runner, validator = _write_generic_host_and_validator(tmp_path, seen_log)
    route = ["--registry", str(registry), "--runtime-root", str(runtime)]
    c, plan = _invoke_cli(
        route,
        [
            "turn",
            "plan",
            "--goal-id",
            "loopx-turn-fixture",
            "--agent-id",
            "codex-fixture",
            "--turn-instance-id",
            "token-gate-cf-1",
            "--host",
            "generic-cli",
            "--execution-mode",
            "isolated-headless",
            "--scheduler-owner",
            "outer_controller",
            "--include-transaction-detail",
        ],
    )
    assert c == 0, plan

    # 1. Exact counterfactual: low-token-density exploratory_context + high-token-density prefetched observation.
    # Compare both actual renderings so unrelated envelope growth cannot mask this case.
    raw_req = build_loopx_turn_host_request(plan)
    raw_req["exploratory_context"] = {"notes": "exploration " * 360}
    raw_prompt = _prompt(raw_req)
    raw_bytes = len(raw_prompt.encode("utf-8"))
    raw_tok_pair = count_verifiable_tokens(raw_prompt)
    assert raw_tok_pair is not None
    raw_tokens, tok_meta = raw_tok_pair
    assert tok_meta["encoding"] == "o200k_base"

    dense_obs = " ".join(f"{i % 10}{(i * 7) % 10}!" for i in range(230))
    dense_hydrated = (
        "[Stage-then-Swap EpochReset Receipt | trust=tool]\n"
        "context_epoch: epoch-cf-1\n--- prefetched_output ---\n" + dense_obs
    )
    dense_receipt = {
        "schema_version": "loopx_epoch_prefetch_receipt_v0",
        "operator": "EpochReset",
        "status": "committed",
        "trust_level": "tool",
        "context_epoch": "epoch-cf-1",
        "source_ref": None,
        "header_fields": {"failure_facts": ["earlier check failed"], "open_obligations": ["keep raw"]},
        "hydrated_text": dense_hydrated,
        "baseline_bytes": 4300,
        "bytes_saved": 2500,
        "net_savings_bytes": 2500,
        "round_trips_saved": 1,
        "replayed": False,
    }
    candidates = []

    def record_prompt(request):
        prompt = _prompt(request)
        if request.get("epoch_prefetch", {}).get("operator") == "EpochReset":
            candidates.append(prompt)
        return prompt

    blocked = apply_turn_epoch_prefetch_to_request(
        raw_req, dense_receipt, replace_exploratory_context=True, host_input_renderer=record_prompt,
    )
    assert candidates
    for candidate in candidates:
        assert dense_hydrated in candidate
        assert len(candidate.encode("utf-8")) < raw_bytes
        counted = count_verifiable_tokens(candidate)
        assert counted and counted[0] > raw_tokens
    blocked_ep = blocked["epoch_prefetch"]
    assert blocked_ep["operator"] == "KeepRaw"
    assert blocked_ep["fallback_reason"] == "negative_net_savings"
    assert blocked_ep["bytes_saved"] == 0
    assert blocked_ep["round_trips_saved"] == 0
    assert blocked_ep["rendered_prompt_baseline_bytes"] == raw_bytes
    assert blocked_ep["rendered_prompt_baseline_tokens"] == raw_tokens
    assert blocked_ep["net_savings_tokens"] < 0
    assert blocked_ep["amortized_net_savings_tokens"] < 0
    assert blocked["exploratory_context"] == raw_req["exploratory_context"]
    blocked_delivered_prompt = _prompt(blocked)
    assert dense_hydrated not in blocked_delivered_prompt
    blocked_delivered_bytes = len(blocked_delivered_prompt.encode("utf-8"))
    blocked_delivered_tok_pair = count_verifiable_tokens(blocked_delivered_prompt)
    assert blocked_delivered_tok_pair is not None
    assert blocked_ep["rendered_prompt_delivered_bytes"] == blocked_delivered_bytes
    assert blocked_ep["rendered_prompt_delta_bytes"] == blocked_delivered_bytes - raw_bytes
    assert blocked_ep["rendered_prompt_delivered_tokens"] == blocked_delivered_tok_pair[0]
    assert blocked_ep["rendered_prompt_delta_tokens"] == blocked_delivered_tok_pair[0] - raw_tokens

    # Custom host renderer that includes audit telemetry converges on stabilized KeepRaw bytes and tokens.
    def _custom_keep_renderer(req: dict) -> str:
        return json.dumps(req, sort_keys=True, separators=(",", ":"))

    custom_blocked = apply_turn_epoch_prefetch_to_request(
        raw_req,
        dense_receipt,
        replace_exploratory_context=True,
        host_input_renderer=_custom_keep_renderer,
    )
    custom_ep = custom_blocked["epoch_prefetch"]
    custom_prompt = _custom_keep_renderer(custom_blocked)
    assert custom_ep["operator"] == "KeepRaw"
    assert custom_ep["rendered_prompt_delivered_bytes"] == len(custom_prompt.encode("utf-8"))
    assert custom_ep["rendered_prompt_delivered_tokens"] == count_verifiable_tokens(custom_prompt)[0]

    # 2. Marginal positive token savings (~120 tokens) that fail cold-prefill amortization (~265 tokens) -> KeepRaw!
    marginal_obs = " ".join(f"item{i}" for i in range(110))
    marginal_receipt = {
        **dense_receipt,
        "hydrated_text": (
            "[Stage-then-Swap EpochReset Receipt | trust=tool]\n"
            "context_epoch: epoch-cf-marginal\n--- prefetched_output ---\n" + marginal_obs
        ),
    }
    marginal_res = apply_turn_epoch_prefetch_to_request(
        raw_req, marginal_receipt, replace_exploratory_context=True,
    )
    marginal_ep = marginal_res["epoch_prefetch"]
    assert marginal_ep["operator"] == "KeepRaw"
    assert marginal_ep["fallback_reason"] == "negative_net_savings"
    assert 0 < marginal_ep["net_savings_tokens"] < marginal_ep["cold_prefill_amortization_tokens"]
    assert marginal_ep["amortized_net_savings_tokens"] < marginal_ep["min_net_savings_tokens"]

    # 3. Missing/failing token estimator OR unverified external baseline (bytes-only without source_ref) -> KeepRaw!
    failing_est = apply_turn_epoch_prefetch_to_request(
        raw_req,
        dense_receipt,
        replace_exploratory_context=True,
        token_counter=lambda _text: -1,
    )
    assert failing_est["epoch_prefetch"]["operator"] == "KeepRaw"
    assert failing_est["epoch_prefetch"]["fallback_reason"] == "token_estimation_unavailable"
    assert failing_est["epoch_prefetch"]["rendered_prompt_delivered_bytes"] == len(
        _prompt(failing_est).encode("utf-8")
    )
    assert "rendered_prompt_delivered_tokens" not in failing_est["epoch_prefetch"]
    assert "rendered_prompt_delta_tokens" not in failing_est["epoch_prefetch"]

    no_source_req = build_loopx_turn_host_request(plan)
    unverified_ext = apply_turn_epoch_prefetch_to_request(
        no_source_req,
        {
            **dense_receipt,
            "hydrated_text": "[Stage-then-Swap EpochReset Receipt | trust=tool]\ncontext_epoch: e-ext\n--- prefetched_output ---\nOK",
            "baseline_bytes": 16000,
        },
        replace_exploratory_context=False,
    )
    assert unverified_ext["epoch_prefetch"]["operator"] == "KeepRaw"
    assert unverified_ext["epoch_prefetch"]["fallback_reason"] == "token_estimation_unavailable"

    # 4. Genuine net-token-saving contrast meeting threshold + cold-prefill amortization -> EpochReset!
    concise_hydrated = (
        "[Stage-then-Swap EpochReset Receipt | trust=tool]\n"
        "context_epoch: epoch-cf-ok\n--- prefetched_output ---\nSUMMARY_OK"
    )
    genuine_receipt = {
        **dense_receipt,
        "hydrated_text": concise_hydrated,
    }
    # Use a wider low-density exploratory section (~1,000 tokens) so net savings clear cold-prefill amortization (~255).
    wide_req = build_loopx_turn_host_request(plan)
    wide_req["exploratory_context"] = [
        {"turn": i, "summary": f"verbose exploratory tool output row {i} " * 4}
        for i in range(30)
    ]
    genuine = apply_turn_epoch_prefetch_to_request(
        wide_req, genuine_receipt, replace_exploratory_context=True,
    )
    genuine_ep = genuine["epoch_prefetch"]
    assert genuine_ep["operator"] == "EpochReset"
    assert genuine_ep["bytes_saved"] > 0
    assert genuine_ep["net_savings_tokens"] > 500
    assert genuine_ep["cold_prefill_amortization_tokens"] > 0
    assert genuine_ep["amortized_net_savings_tokens"] >= genuine_ep["min_net_savings_tokens"]
    assert genuine_ep["tokenizer"]["encoding"] == "o200k_base"
    delivered_prompt = _prompt(genuine)
    assert len(delivered_prompt.encode("utf-8")) == genuine_ep["rendered_prompt_delivered_bytes"]
    assert count_verifiable_tokens(delivered_prompt)[0] == genuine_ep["rendered_prompt_delivered_tokens"]

    # 5. End-to-end real CLI run where capture shrinks bytes (~4.6 KB -> ~1.5 KB) yet dense probe grows tokens!
    cap_low_density = tmp_path / "low_density_capture.json"
    cap_low_raw = json.dumps({"summary": "exploration " * 380}, separators=(",", ":"))
    cap_low_density.write_text(cap_low_raw, encoding="utf-8")
    cap_low_sha = hashlib.sha256(cap_low_raw.encode("utf-8")).hexdigest()
    dense_page = tmp_path / "dense_page.json"
    dense_page.write_text(
        json.dumps(
            {
                "ok": True,
                "schema_version": "context_capture_selection_page_v1",
                "sha256": cap_low_sha,
                "offset": 0,
                "next_offset": None,
                "total_bytes": len(dense_obs.encode("utf-8")),
                "eof": True,
                "content": dense_obs,
            }
        ),
        encoding="utf-8",
    )
    code_cli, res_cli = _invoke_cli(
        route,
        [
            "turn",
            "run-once",
            "--goal-id",
            "loopx-turn-fixture",
            "--agent-id",
            "codex-fixture",
            "--turn-instance-id",
            "cli-token-gate-cf",
            "--host",
            "generic-cli",
            "--project",
            str(project),
            "--host-adapter-request-schema",
            "loopx_turn_host_request_v1",
            "--host-adapter-command-json",
            json.dumps([sys.executable, str(runner)]),
            "--validation-command-json",
            json.dumps([sys.executable, str(validator)]),
            "--epoch-prefetch-json",
            json.dumps(
                {
                    "enabled": True,
                    "context_epoch": "epoch-cli-cf",
                    "prefetch_command": ["cat", str(dense_page)],
                    "source_ref": {"path": str(cap_low_density), "sha256": cap_low_sha},
                    "baseline_bytes": len(cap_low_raw.encode("utf-8")),
                    "timeout_ms": 2000,
                    "max_output_bytes": 4096,
                }
            ),
            "--no-global-sync",
            "--execute",
        ],
    )
    assert code_cli == 0, res_cli
    assert res_cli["epoch_prefetch"]["operator"] == "KeepRaw"
    assert res_cli["epoch_prefetch"]["bytes_saved"] == 0
    assert res_cli["epoch_prefetch"]["round_trips_saved"] == 0


def _write_raw_stdin_generic_host_and_validator(tmp_path: Path, seen_log: Path) -> tuple[Path, Path]:
    runner = tmp_path / "raw_stdin_generic_host_runner.py"
    runner.write_text(
        "import json, pathlib, sys\n"
        "raw_stdin = sys.stdin.read()\n"
        "request = json.loads(raw_stdin)\n"
        f"log_path = pathlib.Path({str(seen_log)!r})\n"
        "existing = json.loads(log_path.read_text()) if log_path.exists() else []\n"
        "existing.append({\n"
        "  'turn_key': request['turn_key'],\n"
        "  'raw_stdin': raw_stdin,\n"
        "  'stdin_utf8_bytes': len(raw_stdin.encode('utf-8')),\n"
        "  'epoch_prefetch': request.get('epoch_prefetch'),\n"
        "  'exploratory_context': request.get('exploratory_context'),\n"
        "})\n"
        "log_path.write_text(json.dumps(existing))\n"
        "result = {\n"
        "  'schema_version': 'loopx_turn_result_v0',\n"
        "  'turn_key': request['turn_key'],\n"
        "  'result_kind': 'validated_progress',\n"
        "  'completed_phases': ['host_execute', 'typed_result'],\n"
        "  'classification': 'fixture_stage_swap',\n"
        "  'recommended_action': 'continue verified step',\n"
        "  'next_action': 'continue verified step',\n"
        "  'delivery_batch_scale': 'single_surface',\n"
        "  'delivery_outcome': 'outcome_progress',\n"
        "  'vision_unchanged_reason': 'Fixture objective remains active.',\n"
        "  'summary': 'Fixture host completed bounded work.',\n"
        "  'work_evidence': ['artifact:fixture-prefetch'],\n"
        "  'validation_evidence': ['check:fixture-validator'],\n"
        "}\n"
        "json.dump(result, sys.stdout)\n",
        encoding="utf-8",
    )
    validator = tmp_path / "validator.py"
    validator.write_text("import sys; sys.stdin.read()\n", encoding="utf-8")
    return runner, validator


@pytest.mark.parametrize("provider", ["sqlite"])
def test_generic_cli_stdin_gate_rejects_codex_passing_counterexample_and_commits_positive_savings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """PR #9213 review 6042617569: gate EpochReset on actual generic-cli stdin JSON, not Codex prompt tokens."""
    from loopx.capabilities.issue_fix import pr_wait_hook
    from loopx.control_plane.turn_driver.epoch_prefetch import (
        apply_turn_epoch_prefetch_to_request,
        count_verifiable_tokens,
    )
    from loopx.control_plane.turn_driver.executor import (
        build_loopx_turn_host_request,
        serialize_generic_cli_host_input,
    )

    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    # The paired requests have the same work but run in independent lanes.
    # Keep unrelated PR observation timing out of their exact byte comparison.
    monkeypatch.setattr(pr_wait_hook, "time", SimpleNamespace(monotonic_ns=lambda: 0))
    facts = [f"prior failure trace {i}: exit=1 module=solver check=parity" for i in range(8)]
    obligations = [f"preserve acceptance gate {i}: check regression parity and readback" for i in range(8)]
    cap_obj = {
        "ok": True,
        "summary": {"next_probe": "verify solver parity", "status": "ok"},
        "history": [
            {"step": i, "detail": "verbose exploratory observation record payload " * 4}
            for i in range(154)
        ],
    }
    cap_raw = json.dumps(cap_obj, separators=(",", ":"))
    cap_file = tmp_path / "counterexample_capture.json"
    cap_file.write_text(cap_raw, encoding="utf-8")
    cap_sha = hashlib.sha256(cap_raw.encode("utf-8")).hexdigest()
    cap_tokens_pair = count_verifiable_tokens(cap_raw, encoding_name="o200k_base")
    assert cap_tokens_pair is not None
    cap_tokens, _ = cap_tokens_pair

    def _run_in_isolated_fixture(
        lane_name: str, epoch_cfg: dict | None = None,
    ) -> tuple[dict, dict, Path, Path, Path]:
        lane_dir = tmp_path / lane_name
        lane_dir.mkdir(parents=True)
        project, runtime, registry = _write_live_fixture(lane_dir, provider=provider)
        seen_log = lane_dir / "raw_stdin_seen.json"
        runner, validator = _write_raw_stdin_generic_host_and_validator(lane_dir, seen_log)
        route = ["--registry", str(registry), "--runtime-root", str(runtime)]
        cmd = [
            "turn",
            "run-once",
            "--goal-id",
            "loopx-turn-fixture",
            "--agent-id",
            "codex-fixture",
            "--turn-instance-id",
            "generic-stdin-turn",
            "--host",
            "generic-cli",
            "--project",
            str(project),
            "--host-adapter-request-schema",
            "loopx_turn_host_request_v1",
            "--host-adapter-command-json",
            json.dumps([sys.executable, str(runner)]),
            "--validation-command-json",
            json.dumps([sys.executable, str(validator)]),
            "--no-global-sync",
            "--execute",
        ]
        if epoch_cfg is not None:
            cmd.extend(["--epoch-prefetch-json", json.dumps(epoch_cfg)])
        code, res = _invoke_cli(route, cmd)
        assert code == 0, res
        seen = json.loads(seen_log.read_text(encoding="utf-8"))
        assert len(seen) == 1
        return res, seen[0], project, runtime, registry

    # 1. Baseline uncompacted generic-cli stdin payload (without --epoch-prefetch-json).
    baseline_res, baseline_host_entry, _, baseline_runtime, _ = _run_in_isolated_fixture("lane_baseline")
    assert baseline_res["status"] == "committed"
    baseline_journal = json.loads(
        turn_journal_path(
            baseline_runtime, goal_id="loopx-turn-fixture", turn_key=baseline_res["resume_turn_key"],
        ).read_text(encoding="utf-8")
    )
    assert baseline_host_entry["raw_stdin"] == serialize_generic_cli_host_input(
        build_loopx_turn_host_request(baseline_journal["plan"])
    )

    # 2. Reviewer's counterexample: min_net_savings_tokens=3241, cold_prefill_amortization_tokens=128.
    # Codex prompt clears >= 3241 (~3425 tokens), while actual generic-cli stdin JSON falls short (< 3241)!
    prefetch_argv = [
        sys.executable,
        "-m",
        "loopx.cli",
        "--format",
        "json",
        "quota",
        "context-read",
        "--capture-file",
        str(cap_file),
        "--capture-sha256",
        cap_sha,
        "--select",
        "/summary",
    ]
    counterexample_cfg = {
        "enabled": True,
        "initiator": "turn_driver",
        "context_epoch": "epoch-ce-3241",
        "prefetch_command": prefetch_argv,
        "timeout_ms": 10000,
        "max_output_bytes": 8192,
        "reclaimed_turns": 18,
        "dropped_failures": len(facts),
        "failure_facts": facts,
        "open_obligations": obligations,
        "source_ref": {"path": str(cap_file), "sha256": cap_sha},
        "baseline_bytes": len(cap_raw.encode("utf-8")),
        "min_net_savings_tokens": 3241,
        "cold_prefill_amortization_tokens": 128,
    }
    ce_res, ce_host_entry, project, runtime, registry = _run_in_isolated_fixture(
        "lane_counterexample", counterexample_cfg,
    )
    assert ce_res["status"] == "committed"
    ce_ep = ce_res["epoch_prefetch"]
    assert ce_ep["operator"] == "KeepRaw"
    assert ce_ep["fallback_reason"] == "negative_net_savings"
    assert ce_ep["preserves_raw_state"] is True
    assert ce_ep["bytes_saved"] == 0
    assert ce_ep["round_trips_saved"] == 0
    assert ce_ep["cold_prefill_amortization_tokens"] == 128
    assert ce_ep["min_net_savings_tokens"] == 3241
    assert ce_ep["amortized_net_savings_tokens"] < 3241
    assert ce_ep["hydrated_text"] is None
    assert ce_ep["prefetched_output"] == ""
    assert ce_ep["preserved_failure_facts"] == facts
    assert ce_ep["preserved_open_obligations"] == [*obligations, "todo:todo_fixture0001"]
    assert ce_ep["source_ref"] == counterexample_cfg["source_ref"]

    assert ce_host_entry["epoch_prefetch"]["operator"] == "KeepRaw"
    assert ce_host_entry["epoch_prefetch"]["fallback_reason"] == "negative_net_savings"
    assert ce_host_entry["epoch_prefetch"].get("hydrated_text") is None
    assert ce_host_entry["epoch_prefetch"]["preserved_failure_facts"] == facts
    assert "hydrated_text" not in ce_host_entry["raw_stdin"]
    assert "[Stage-then-Swap EpochReset Receipt" not in ce_host_entry["raw_stdin"]

    ce_stdin = ce_host_entry["raw_stdin"]
    ce_stdin_bytes = len(ce_stdin.encode("utf-8"))
    assert ce_host_entry["stdin_utf8_bytes"] == ce_stdin_bytes
    ce_tok_pair = count_verifiable_tokens(ce_stdin, encoding_name="o200k_base")
    assert ce_tok_pair is not None
    ce_stdin_tokens, _ = ce_tok_pair
    assert ce_ep["rendered_prompt_delivered_bytes"] == ce_stdin_bytes
    assert ce_ep["rendered_prompt_delivered_tokens"] == ce_stdin_tokens
    assert ce_ep["rendered_prompt_delta_bytes"] == ce_stdin_bytes - ce_ep["rendered_prompt_baseline_bytes"]
    assert ce_ep["rendered_prompt_delta_tokens"] == ce_stdin_tokens - ce_ep["rendered_prompt_baseline_tokens"]

    ce_journal_path = turn_journal_path(
        runtime, goal_id="loopx-turn-fixture", turn_key=ce_res["resume_turn_key"],
    )
    ce_journal = json.loads(ce_journal_path.read_text(encoding="utf-8"))
    assert ce_journal["epoch_prefetch"]["hydrated_text"] is None
    assert ce_journal["epoch_prefetch"]["prefetched_output"] == ""
    assert ce_journal["epoch_prefetch"]["rendered_prompt_delivered_bytes"] == ce_stdin_bytes
    assert ce_journal["epoch_prefetch"]["rendered_prompt_delivered_tokens"] == ce_stdin_tokens
    assert ce_journal["epoch_prefetch"]["rendered_prompt_delta_bytes"] == (
        ce_stdin_bytes - ce_ep["rendered_prompt_baseline_bytes"]
    )
    assert ce_journal["epoch_prefetch"]["rendered_prompt_delta_tokens"] == (
        ce_stdin_tokens - ce_ep["rendered_prompt_baseline_tokens"]
    )
    assert ce_journal["epoch_prefetch"]["amortized_net_savings_tokens"] == ce_ep["amortized_net_savings_tokens"]

    # Reproduce prior journals whose final KeepRaw verdict retained the Stage body.
    legacy_epoch = ce_journal["epoch_prefetch"]
    legacy_epoch["hydrated_text"] = "Rejected staged context in a historical receipt."
    legacy_epoch["prefetched_output"] = "Rejected staged context."
    legacy_journal = json.dumps(ce_journal).encode("utf-8")
    ce_journal_path.write_bytes(legacy_journal)

    ce_lane_dir = runtime.parent
    c_replay, ce_replay = _invoke_cli(
        ["--registry", str(registry), "--runtime-root", str(runtime)],
        [
            "turn",
            "run-once",
            "--goal-id",
            "loopx-turn-fixture",
            "--agent-id",
            "codex-fixture",
            "--resume-turn-key",
            ce_res["resume_turn_key"],
            "--host",
            "generic-cli",
            "--project",
            str(project),
            "--host-adapter-request-schema",
            "loopx_turn_host_request_v1",
            "--host-adapter-command-json",
            json.dumps([sys.executable, str(ce_lane_dir / "raw_stdin_generic_host_runner.py")]),
            "--validation-command-json",
            json.dumps([sys.executable, str(ce_lane_dir / "validator.py")]),
            "--no-global-sync",
            "--execute",
        ],
    )
    assert c_replay == 0, ce_replay
    assert ce_replay["epoch_prefetch"]["replayed"] is True
    assert ce_replay["epoch_prefetch"]["executed"] is False
    assert ce_replay["epoch_prefetch"]["operator"] == "KeepRaw"
    assert ce_replay["epoch_prefetch"]["hydrated_text"] is None
    assert ce_replay["epoch_prefetch"]["prefetched_output"] == ""
    assert ce_replay["epoch_prefetch"]["preserved_failure_facts"] == facts
    assert ce_replay["epoch_prefetch"]["preserved_open_obligations"] == ce_ep["preserved_open_obligations"]
    assert ce_journal_path.read_bytes() == legacy_journal
    assert ce_replay["epoch_prefetch"]["rendered_prompt_delivered_bytes"] == ce_stdin_bytes
    assert ce_replay["epoch_prefetch"]["rendered_prompt_delivered_tokens"] == ce_stdin_tokens
    assert ce_replay["epoch_prefetch"]["rendered_prompt_delta_bytes"] == (
        ce_stdin_bytes - ce_replay["epoch_prefetch"]["rendered_prompt_baseline_bytes"]
    )
    assert ce_replay["epoch_prefetch"]["rendered_prompt_delta_tokens"] == (
        ce_stdin_tokens - ce_replay["epoch_prefetch"]["rendered_prompt_baseline_tokens"]
    )
    assert len(json.loads((ce_lane_dir / "raw_stdin_seen.json").read_text(encoding="utf-8"))) == 1

    # Confirm the exact same plan + capture + policy clears >= 3241 when gated for codex-cli!
    # Use a fresh turn_instance_id (matching length) because reusing the already-settled
    # generic-stdin-turn rightly routes to settled-Turn recovery instead of reopening delivery.
    route = ["--registry", str(registry), "--runtime-root", str(runtime)]
    c_plan, plan_obj = _invoke_cli(
        route,
        [
            "turn",
            "plan",
            "--goal-id",
            "loopx-turn-fixture",
            "--agent-id",
            "codex-fixture",
            "--turn-instance-id",
            "generic-stdin-codx",
            "--host",
            "generic-cli",
            "--execution-mode",
            "isolated-headless",
            "--scheduler-owner",
            "outer_controller",
            "--include-transaction-detail",
        ],
    )
    assert c_plan == 0, plan_obj
    req_obj = build_loopx_turn_host_request(plan_obj)
    epoch_receipt_ce = resolve_or_execute_epoch_prefetch(
        epoch_prefetch=counterexample_cfg,
        scope_key="counterexample:compare",
        context_epoch="epoch-ce-3241",
        file_store_dir=tmp_path / "ce_cmp_f",
        sqlite_path=tmp_path / "ce_cmp.sqlite",
        reclaimed_turns=18,
        dropped_failures=len(facts),
        failure_facts=facts,
        open_obligations=obligations,
        source_ref={"path": str(cap_file), "sha256": cap_sha},
        baseline_bytes=len(cap_raw.encode("utf-8")),
        cwd=project,
    )
    assert epoch_receipt_ce is not None and epoch_receipt_ce["operator"] == "EpochReset"
    codex_gate = apply_turn_epoch_prefetch_to_request(
        req_obj,
        epoch_receipt_ce,
        epoch_prefetch=counterexample_cfg,
        host="codex-cli",
    )
    assert codex_gate["epoch_prefetch"]["operator"] == "EpochReset"
    assert codex_gate["epoch_prefetch"]["amortized_net_savings_tokens"] >= 3241

    resumed_req = {**req_obj, "session": {**req_obj["session"], "action": "resume"}}
    retained = apply_turn_epoch_prefetch_to_request(
        resumed_req, epoch_receipt_ce, epoch_prefetch=counterexample_cfg, host="codex-cli",
    )
    kept = retained["epoch_prefetch"]
    assert retained["session"] == resumed_req["session"]
    assert kept["operator"] == "KeepRaw"
    assert kept["fallback_reason"] == "host_input_unmeasurable"
    assert kept["bytes_saved"] == kept["round_trips_saved"] == 0
    assert "hydrated_text" not in kept

    # A staged measurement cannot authorize adoption after its source changes
    # or disappears. Keep the admitted raw input and report zero savings.
    cap_file.write_text("different source bytes", encoding="utf-8")
    try:
        for source_exists in (True, False):
            if not source_exists:
                cap_file.unlink()
            unavailable = apply_turn_epoch_prefetch_to_request(
                req_obj,
                epoch_receipt_ce,
                epoch_prefetch=counterexample_cfg,
                host="codex-cli",
            )
            unavailable_epoch = unavailable["epoch_prefetch"]
            assert unavailable_epoch["operator"] == "KeepRaw"
            assert unavailable_epoch["fallback_reason"] == "source_digest_mismatch"
            assert unavailable_epoch["bytes_saved"] == unavailable_epoch["round_trips_saved"] == 0
            assert "hydrated_text" not in unavailable_epoch
    finally:
        cap_file.write_text(cap_raw, encoding="utf-8")

    # 3. Positive generic-cli case clearing actual stdin JSON threshold commits EpochReset & matches stdin bytes/tokens.
    positive_cfg = {
        **counterexample_cfg,
        "context_epoch": "epoch-ce-positive",
        "min_net_savings_tokens": 2800,
    }
    pos_res, pos_host_entry, _, pos_runtime, _ = _run_in_isolated_fixture(
        "lane_positive", positive_cfg,
    )
    assert pos_res["status"] == "committed"
    pos_ep = pos_res["epoch_prefetch"]
    assert pos_ep["operator"] == "EpochReset"
    assert pos_ep["bytes_saved"] > 0
    assert pos_ep["round_trips_saved"] == 1
    assert pos_ep["cold_prefill_amortization_tokens"] == 128
    assert pos_ep["amortized_net_savings_tokens"] >= 2800
    assert pos_ep["hydrated_text"]
    assert pos_ep["prefetched_output"]

    pos_stdin = pos_host_entry["raw_stdin"]
    pos_tok_pair = count_verifiable_tokens(pos_stdin, encoding_name="o200k_base")
    assert pos_tok_pair is not None
    pos_stdin_tokens, _ = pos_tok_pair
    assert pos_host_entry["epoch_prefetch"]["operator"] == "EpochReset"
    assert pos_host_entry["stdin_utf8_bytes"] == pos_ep["rendered_prompt_delivered_bytes"]
    assert pos_stdin_tokens == pos_ep["rendered_prompt_delivered_tokens"]
    # Measure the positive lane against its own saved plan. Independent lanes
    # carry different receipt identities and can tokenize those fields differently.
    pos_journal = json.loads(
        turn_journal_path(
            pos_runtime, goal_id="loopx-turn-fixture", turn_key=pos_res["resume_turn_key"],
        ).read_text(encoding="utf-8")
    )
    pos_baseline_stdin = serialize_generic_cli_host_input(
        build_loopx_turn_host_request(pos_journal["plan"])
    )
    pos_baseline_tok_pair = count_verifiable_tokens(pos_baseline_stdin, encoding_name="o200k_base")
    assert pos_baseline_tok_pair is not None
    pos_baseline_tokens, _ = pos_baseline_tok_pair
    assert len(pos_baseline_stdin.encode("utf-8")) == pos_ep["rendered_prompt_baseline_bytes"]
    assert pos_baseline_tokens == pos_ep["rendered_prompt_baseline_tokens"]
    measured_amortized = cap_tokens - (pos_stdin_tokens - pos_baseline_tokens) - 128
    assert measured_amortized == pos_ep["amortized_net_savings_tokens"]
    assert measured_amortized >= 2800

    # 4. Inline exploratory_context replacement for generic-cli stabilizes digit counts & matches exact serializer.
    inline_req = dict(req_obj)
    inline_req["exploratory_context"] = [
        {"turn": i, "summary": f"verbose inline generic exploratory output row {i} " * 5}
        for i in range(40)
    ]
    inline_receipt = {
        **epoch_receipt_ce,
        "source_ref": None,
        "hydrated_text": "[Stage-then-Swap EpochReset Receipt | trust=tool]\ncontext_epoch: e-inline-gen\n--- prefetched_output ---\nOK",
        "header_fields": {"failure_facts": ["check failed"], "open_obligations": ["preserve test"]},
        "bytes_saved": 10_500,
        "net_savings_bytes": 10_500,
    }
    inline_res = apply_turn_epoch_prefetch_to_request(
        inline_req,
        inline_receipt,
        replace_exploratory_context=True,
        epoch_prefetch={"enabled": True, "min_net_savings_tokens": 200, "cold_prefill_amortization_tokens": 128},
        host="generic-cli",
    )
    inline_ep = inline_res["epoch_prefetch"]
    assert inline_ep["operator"] == "EpochReset"
    delivered_inline_stdin = serialize_generic_cli_host_input(inline_res)
    assert len(delivered_inline_stdin.encode("utf-8")) == inline_ep["rendered_prompt_delivered_bytes"]
    assert count_verifiable_tokens(delivered_inline_stdin)[0] == inline_ep["rendered_prompt_delivered_tokens"]


@pytest.mark.parametrize(
    ("host", "option"),
    [
        ("codex-cli", "codex_operation_tools"),
        ("dsh", "dsh_operation_module"),
    ],
)
def test_late_input_options_only_disable_the_selected_host_renderer(host: str, option: str) -> None:
    from loopx.control_plane.turn_driver.epoch_prefetch import resolve_host_input_renderer

    ordinary = resolve_host_input_renderer(host)
    assert ordinary is not None
    assert resolve_host_input_renderer(host, options={option: False}) is ordinary
    assert resolve_host_input_renderer(host, options={option: True}) is None
    assert resolve_host_input_renderer("generic-cli", options={option: True}) is not None


def test_unmeasurable_and_unsupported_hosts_fail_closed_to_keep_raw(tmp_path: Path) -> None:
    """PR #9213: non-Codex hosts never silently fall back to Codex prompt formatting."""
    from loopx.control_plane.turn_driver.epoch_prefetch import (
        apply_turn_epoch_prefetch_to_request,
        count_verifiable_tokens,
    )
    from loopx.control_plane.turn_driver.executor import (
        build_loopx_turn_host_request,
        run_loopx_turn_once,
    )
    from loopx.control_plane.turn_driver.host_candidate import render_dsh_host_prompt

    project, runtime, registry = _write_live_fixture(tmp_path, provider="file")
    route = ["--registry", str(registry), "--runtime-root", str(runtime)]
    c, plan = _invoke_cli(
        route,
        [
            "turn",
            "plan",
            "--goal-id",
            "loopx-turn-fixture",
            "--agent-id",
            "codex-fixture",
            "--turn-instance-id",
            "unmeasurable-host-1",
            "--host",
            "codex-cli",
            "--execution-mode",
            "isolated-headless",
            "--include-transaction-detail",
        ],
    )
    assert c == 0, plan
    base_req = build_loopx_turn_host_request(plan)
    base_req["exploratory_context"] = {"notes": "verbose exploration " * 200}

    receipt = {
        "schema_version": "loopx_epoch_prefetch_receipt_v0",
        "operator": "EpochReset",
        "status": "committed",
        "trust_level": "tool",
        "context_epoch": "epoch-unmeasurable",
        "source_ref": None,
        "header_fields": {"failure_facts": ["preserved fact"], "open_obligations": ["preserved obligation"]},
        "hydrated_text": "[Stage-then-Swap EpochReset Receipt | trust=tool]\ncontext_epoch: epoch-unmeasurable\n--- prefetched_output ---\nOK",
        "baseline_bytes": 4000,
        "bytes_saved": 3500,
        "net_savings_bytes": 3500,
        "round_trips_saved": 1,
        "replayed": False,
    }

    for host_name in ("codex-app-server", "claude-code", "unknown-custom-host", ""):
        res = apply_turn_epoch_prefetch_to_request(
            base_req,
            receipt,
            replace_exploratory_context=True,
            host=host_name,
        )
        ep = res["epoch_prefetch"]
        assert ep["operator"] == "KeepRaw", host_name
        assert ep["fallback_reason"] == "host_input_unmeasurable", host_name
        assert ep["preserves_raw_state"] is True
        assert ep["bytes_saved"] == 0
        assert ep["round_trips_saved"] == 0
        assert res["exploratory_context"] == base_req["exploratory_context"]

    explicit_none = apply_turn_epoch_prefetch_to_request(
        base_req,
        receipt,
        replace_exploratory_context=True,
        host="codex-cli",
        host_input_renderer=None,
    )
    assert explicit_none["epoch_prefetch"]["operator"] == "KeepRaw"
    assert explicit_none["epoch_prefetch"]["fallback_reason"] == "host_input_unmeasurable"

    # DSH host with work_contract uses render_dsh_host_prompt and matches byte/token counts; legacy without work_contract fails closed.
    dsh_req = dict(base_req)
    dsh_req["exploratory_context"] = [
        {"turn": i, "summary": f"verbose exploratory dsh context observation row {i} " * 5}
        for i in range(40)
    ]
    dsh_res = apply_turn_epoch_prefetch_to_request(
        dsh_req,
        receipt,
        replace_exploratory_context=True,
        host="dsh",
    )
    assert dsh_res["epoch_prefetch"]["operator"] == "EpochReset"
    dsh_prompt = render_dsh_host_prompt(dsh_res)
    assert dsh_prompt is not None
    assert len(dsh_prompt.encode("utf-8")) == dsh_res["epoch_prefetch"]["rendered_prompt_delivered_bytes"]
    assert count_verifiable_tokens(dsh_prompt)[0] == dsh_res["epoch_prefetch"]["rendered_prompt_delivered_tokens"]

    legacy_req = {k: v for k, v in base_req.items() if k != "work_contract"}
    assert render_dsh_host_prompt(legacy_req) is None
    legacy_dsh = apply_turn_epoch_prefetch_to_request(
        legacy_req,
        receipt,
        replace_exploratory_context=True,
        host="dsh",
    )
    assert legacy_dsh["epoch_prefetch"]["operator"] == "KeepRaw"
    assert legacy_dsh["epoch_prefetch"]["fallback_reason"] == "host_input_unmeasurable"

    # End-to-end Turn executor with codex-app-server (unmeasurable native host) fails closed to KeepRaw.
    cap_file = tmp_path / "unmeasurable_cap.json"
    cap_raw = json.dumps({"summary": "ok", "history": ["verbose row " * 5 for _ in range(120)]}, separators=(",", ":"))
    cap_file.write_text(cap_raw, encoding="utf-8")
    cap_sha = hashlib.sha256(cap_raw.encode("utf-8")).hexdigest()
    page_file = tmp_path / "unmeasurable_page.json"
    page_file.write_text(
        json.dumps(
            {
                "ok": True,
                "schema_version": "context_capture_selection_page_v1",
                "sha256": cap_sha,
                "offset": 0,
                "next_offset": None,
                "total_bytes": 16,
                "eof": True,
                "content": '{"summary":"ok"}',
            }
        ),
        encoding="utf-8",
    )
    app_server_plan = {
        **plan,
        "host": {**plan["host"], "kind": "codex-app-server"},
    }
    seen_host_requests: list[dict] = []

    def native_like_runner(req: dict) -> dict:
        seen_host_requests.append(dict(req))
        return {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": req["turn_key"],
            "result_kind": "validated_progress",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "fixture_unmeasurable",
            "recommended_action": "continue",
            "next_action": "continue",
            "delivery_batch_scale": "single_surface",
            "delivery_outcome": "outcome_progress",
            "vision_unchanged_reason": "Unchanged.",
            "summary": "Done.",
            "work_evidence": ["artifact:ok"],
            "validation_evidence": ["check:ok"],
        }

    run_res = run_loopx_turn_once(
        app_server_plan,
        host_runner=native_like_runner,
        project=project,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        timeout_seconds=10.0,
        execute=True,
        task_validator=lambda _p, _r: {"status": "passed", "validator_kind": "callback", "summary": "ok"},
        writeback=lambda *_a, **_k: {"ok": True, "appended": True, "classification": "ok", "recommended_action": "wait"},
        spend=lambda *_a, **_k: {"ok": True, "appended": True, "receipt": {"status": "committed"}},
        scheduler=lambda *_a, **_k: {"ok": True, "completed": True, "acknowledged": True},
        epoch_prefetch={
            "enabled": True,
            "context_epoch": "epoch-app-server",
            "prefetch_command": ["cat", str(page_file)],
            "source_ref": {"path": str(cap_file), "sha256": cap_sha},
            "baseline_bytes": len(cap_raw.encode("utf-8")),
            "timeout_ms": 2000,
            "max_output_bytes": 4096,
        },
    )
    assert run_res["status"] == "committed"
    assert run_res["epoch_prefetch"]["operator"] == "KeepRaw"
    assert run_res["epoch_prefetch"]["fallback_reason"] == "host_input_unmeasurable"
    assert run_res["epoch_prefetch"]["bytes_saved"] == 0
    assert run_res["epoch_prefetch"]["round_trips_saved"] == 0
    assert "rendered_prompt_delivered_bytes" not in run_res["epoch_prefetch"]
    assert "rendered_prompt_delivered_tokens" not in run_res["epoch_prefetch"]
    assert len(seen_host_requests) == 1
    assert seen_host_requests[0]["epoch_prefetch"]["operator"] == "KeepRaw"


@pytest.mark.parametrize("session_source", ["compact", "clear"])
def test_codex_context_hook_direct_session_start_binds_rotated_epoch_and_avoids_stale_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, session_source: str,
) -> None:
    """Direct SessionStart(compact|clear) without prior PreCompact must bind EpochReset to the rotated epoch."""
    ctx_dir = tmp_path / "codex-ctx"
    ctx_dir.mkdir(mode=0o700)
    raw_history = [{"turn": idx, "log": f"verbose exploratory tool output row {idx} " * 4} for idx in range(60)]

    capture_file_1 = tmp_path / "capture-1.json"
    capture_sha_1 = write_decision_capture(
        capture_file_1,
        {"ok": True, "summary": {"next_probe": "epoch-2 fresh summary"}, "exploratory_history": raw_history},
    )
    codex_context._save(
        ctx_dir,
        {
            "session_id": "s1",
            "cwd": str(tmp_path),
            "context_epoch": "epoch-1",
            "goal_id": "goal-a",
            "agent_id": "agent-a",
            "candidate": {"capture_bytes_verified": True},
            "recovery": {"path": str(capture_file_1), "sha256": capture_sha_1, "command": f"read {capture_file_1}"},
        },
    )

    def build_event(capture_file: Path, capture_sha: str) -> dict:
        return {
            "session_id": "s1",
            "cwd": str(tmp_path),
            "hook_event_name": "SessionStart",
            "source": session_source,
            "epoch_prefetch": {
                "enabled": True,
                "initiator": "turn_driver",
                "timeout_ms": 10000,
                "max_output_bytes": 4096,
                "prefetch_command": [
                    sys.executable,
                    "-m",
                    "loopx.cli",
                    "--format",
                    "json",
                    "quota",
                    "context-read",
                    "--capture-file",
                    str(capture_file),
                    "--capture-sha256",
                    capture_sha,
                    "--select",
                    "/summary",
                ],
                "reclaimed_turns": 25,
                "dropped_failures": 1,
                "failure_facts": ["fact-1"],
                "open_obligations": ["ob-1"],
            },
        }

    event1 = build_event(capture_file_1, capture_sha_1)

    # 1. Direct SessionStart rotates epoch-1 -> epoch_2 and runs prefetch under epoch_2.
    res1 = codex_context.codex_context_hook(str(ctx_dir), event1)
    disk1 = codex_context._state(ctx_dir)
    epoch_2 = disk1["context_epoch"]
    ep1 = res1["hookSpecificOutput"]["epochPrefetch"]
    assert epoch_2 != "epoch-1"
    assert ep1["context_epoch"] == epoch_2
    assert ep1["operator"] == "EpochReset"
    assert ep1["executed"] is True
    assert ep1["replayed"] is False
    assert "epoch-2 fresh summary" in res1["hookSpecificOutput"]["additionalContext"]
    assert disk1["epoch_prefetch"]["context_epoch"] == epoch_2
    assert disk1["epoch_prefetch"]["receipt_sha256"] == ep1["receipt_sha256"]

    # 2. Exact replay of SessionStart(compact|clear) MUST replay epoch_2 without re-executing.
    from loopx.control_plane.turn_driver import epoch_prefetch as ep_mod

    orig_run = ep_mod.run_bounded_prefetch_subprocess

    def fail_if_executed(*args, **kwargs):
        raise AssertionError("prefetch_command must never re-execute on same-epoch replay")

    monkeypatch.setattr(ep_mod, "run_bounded_prefetch_subprocess", fail_if_executed)
    res2 = codex_context.codex_context_hook(str(ctx_dir), event1)
    ep2 = res2["hookSpecificOutput"]["epochPrefetch"]
    assert ep2["context_epoch"] == epoch_2
    assert ep2["executed"] is False
    assert ep2["replayed"] is True
    assert ep2["receipt_sha256"] == ep1["receipt_sha256"]
    assert "epoch-2 fresh summary" in res2["hookSpecificOutput"]["additionalContext"]

    # 3. After re-establishing candidate in epoch_2 with a newer capture, a second direct
    #    SessionStart rotates epoch_2 -> epoch_3 and MUST execute fresh prefetch instead of
    #    replaying stale epoch_2 output.
    monkeypatch.setattr(ep_mod, "run_bounded_prefetch_subprocess", orig_run)
    capture_file_2 = tmp_path / "capture-2.json"
    capture_sha_2 = write_decision_capture(
        capture_file_2,
        {"ok": True, "summary": {"next_probe": "epoch-3 brand new summary"}, "exploratory_history": raw_history},
    )
    disk2 = codex_context._state(ctx_dir)
    disk2["candidate"] = {"capture_bytes_verified": True}
    disk2["recovery"] = {"path": str(capture_file_2), "sha256": capture_sha_2, "command": f"read {capture_file_2}"}
    codex_context._save(ctx_dir, disk2)

    res3 = codex_context.codex_context_hook(str(ctx_dir), build_event(capture_file_2, capture_sha_2))
    disk3 = codex_context._state(ctx_dir)
    epoch_3 = disk3["context_epoch"]
    ep3 = res3["hookSpecificOutput"]["epochPrefetch"]
    assert epoch_3 not in {"epoch-1", epoch_2}
    assert ep3["context_epoch"] == epoch_3
    assert ep3["operator"] == "EpochReset"
    assert ep3["executed"] is True
    assert ep3["replayed"] is False
    assert ep3["receipt_sha256"] != ep1["receipt_sha256"]
    assert "epoch-3 brand new summary" in res3["hookSpecificOutput"]["additionalContext"]
    assert "epoch-2 fresh summary" not in res3["hookSpecificOutput"]["additionalContext"]


def test_codex_context_hook_lifecycle_failure_skips_epoch_prefetch_and_keeps_journal_discarded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When lifecycle update fails and discards session.json, hook must fall back to raw recovery."""
    from loopx.control_plane import effect_runtime
    from loopx.control_plane.quota import turn_envelope
    from loopx.control_plane.turn_driver import epoch_prefetch as ep_mod

    ctx_dir = tmp_path / "codex-ctx"
    ctx_dir.mkdir(mode=0o700)
    capture_file = tmp_path / "capture.json"
    capture_sha = write_decision_capture(capture_file, {"big_payload": "data " * 500})
    summary_file = tmp_path / "summary.txt"
    summary_file.write_text("must not run", encoding="utf-8")
    codex_context._save(
        ctx_dir,
        {
            "session_id": "s1",
            "cwd": str(tmp_path),
            "context_epoch": "epoch-1",
            "goal_id": "goal-a",
            "agent_id": "agent-a",
            "candidate": {"capture_bytes_verified": True},
            "recovery": {"path": str(capture_file), "sha256": capture_sha, "command": f"read {capture_file}"},
        },
    )

    def fail_lifecycle(*args, **kwargs):
        raise effect_runtime.EffectRuntimeRemoteError("simulated lifecycle failure")

    def fail_if_prefetch_runs(*args, **kwargs):
        raise AssertionError("epoch_prefetch must not execute after lifecycle failure")

    monkeypatch.setattr(turn_envelope, "update_native_context_lifecycle", fail_lifecycle)
    monkeypatch.setattr(ep_mod, "run_bounded_prefetch_subprocess", fail_if_prefetch_runs)

    res = codex_context.codex_context_hook(
        str(ctx_dir),
        {
            "session_id": "s1",
            "cwd": str(tmp_path),
            "hook_event_name": "SessionStart",
            "source": "compact",
            "epoch_prefetch": {
                "enabled": True,
                "initiator": "turn_driver",
                "timeout_ms": 2000,
                "max_output_bytes": 256,
                "prefetch_command": ["cat", str(summary_file)],
                "baseline_bytes": 5000,
            },
        },
    )
    hook_out = res["hookSpecificOutput"]
    assert "epochPrefetch" not in hook_out
    assert f"read {capture_file}" in hook_out["additionalContext"]
    assert not (ctx_dir / "session.json").exists()


def test_resolve_codex_context_epoch_prefetch_hook_uses_locked_state_and_rejects_session_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Locked on-disk state is authoritative for context_epoch and blocks cross-session clobbering."""
    from loopx.control_plane.turn_driver import epoch_prefetch as ep_mod

    ctx_dir = tmp_path / "codex-ctx"
    ctx_dir.mkdir(mode=0o700)
    capture_file = tmp_path / "capture.json"
    capture_sha = write_decision_capture(capture_file, {"big_payload": "data " * 500})
    summary_file = tmp_path / "summary.txt"
    summary_file.write_text("locked epoch summary", encoding="utf-8")
    recovery = {"path": str(capture_file), "sha256": capture_sha, "command": f"read {capture_file}"}
    cfg = {
        "enabled": True,
        "initiator": "turn_driver",
        "timeout_ms": 2000,
        "max_output_bytes": 256,
        "prefetch_command": ["cat", str(summary_file)],
        "baseline_bytes": 5000,
    }

    # Case 1: On-disk journal already moved to epoch-locked for the SAME recovery source.
    codex_context._save(
        ctx_dir,
        {
            "session_id": "s1",
            "cwd": str(tmp_path),
            "context_epoch": "epoch-locked",
            "goal_id": "goal-a",
            "agent_id": "agent-a",
            "recovery": recovery,
        },
    )
    out = ep_mod.resolve_codex_context_epoch_prefetch_hook(
        directory=str(ctx_dir),
        hook_name="SessionStart",
        state={"session_id": "s1", "cwd": str(tmp_path), "context_epoch": "epoch-old", "goal_id": "goal-a", "agent_id": "agent-a"},
        event={"session_id": "s1", "cwd": str(tmp_path), "hook_event_name": "SessionStart", "source": "compact", "epoch_prefetch": cfg},
        recovery=recovery,
        lock_ctx=codex_context._locked,
        read_state_fn=codex_context._state,
        save_state_fn=codex_context._save,
        continuation_text=f"read {capture_file}",
        raw_recovery_text=f"raw {capture_file}",
    )
    assert out is not None
    assert out["hookSpecificOutput"]["epochPrefetch"]["context_epoch"] == "epoch-locked"
    assert codex_context._state(ctx_dir)["epoch_prefetch"]["context_epoch"] == "epoch-locked"

    # Case 2: Concurrent session s2 replaced session.json; s1 prefetch must fail closed without touching s2.
    codex_context._save(
        ctx_dir,
        {
            "session_id": "s2",
            "cwd": str(tmp_path),
            "context_epoch": "epoch-s2",
            "goal_id": "goal-b",
            "agent_id": "agent-b",
        },
    )

    def fail_if_executed(*args, **kwargs):
        raise AssertionError("prefetch_command must not run after concurrent session replacement")

    monkeypatch.setattr(ep_mod, "run_bounded_prefetch_subprocess", fail_if_executed)
    mismatched = ep_mod.resolve_codex_context_epoch_prefetch_hook(
        directory=str(ctx_dir),
        hook_name="SessionStart",
        state={"session_id": "s1", "cwd": str(tmp_path), "context_epoch": "epoch-locked", "goal_id": "goal-a", "agent_id": "agent-a"},
        event={"session_id": "s1", "cwd": str(tmp_path), "hook_event_name": "SessionStart", "source": "compact", "epoch_prefetch": cfg},
        recovery=recovery,
        lock_ctx=codex_context._locked,
        read_state_fn=codex_context._state,
        save_state_fn=codex_context._save,
        continuation_text=f"read {capture_file}",
        raw_recovery_text=f"raw {capture_file}",
    )
    assert mismatched == {}
    s2_disk = codex_context._state(ctx_dir)
    assert s2_disk["session_id"] == "s2"
    assert "epoch_prefetch" not in s2_disk

    # Case 3: Same session & cwd retired recovery between locks -> suppress stale fallback without writing receipt.
    codex_context._save(
        ctx_dir,
        {
            "session_id": "s1",
            "cwd": str(tmp_path),
            "context_epoch": "epoch-retired",
            "goal_id": "goal-a",
            "agent_id": "agent-a",
        },
    )
    retired = ep_mod.resolve_codex_context_epoch_prefetch_hook(
        directory=str(ctx_dir),
        hook_name="SessionStart",
        state={"session_id": "s1", "cwd": str(tmp_path), "context_epoch": "epoch-locked", "goal_id": "goal-a", "agent_id": "agent-a"},
        event={"session_id": "s1", "cwd": str(tmp_path), "hook_event_name": "SessionStart", "source": "compact", "epoch_prefetch": cfg},
        recovery=recovery,
        lock_ctx=codex_context._locked,
        read_state_fn=codex_context._state,
        save_state_fn=codex_context._save,
        continuation_text=f"read {capture_file}",
        raw_recovery_text=f"raw {capture_file}",
    )
    assert retired == {}
    retired_disk = codex_context._state(ctx_dir)
    assert retired_disk["context_epoch"] == "epoch-retired"
    assert "epoch_prefetch" not in retired_disk


@pytest.mark.parametrize("session_source", ["compact", "clear"])
def test_codex_context_hook_two_snapshot_race_skips_stale_prefetch_and_regenerates_current_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, session_source: str,
) -> None:
    """If same session+cwd advances epoch & capture between locks, never emit stale summary or receipt."""
    from contextlib import contextmanager
    from loopx.control_plane.turn_driver import epoch_prefetch as ep_mod

    ctx_dir = tmp_path / "codex-ctx"
    ctx_dir.mkdir(mode=0o700)
    raw_history = [{"turn": idx, "log": f"verbose exploratory tool output row {idx} " * 4} for idx in range(60)]

    capture_file_1 = tmp_path / "capture-1.json"
    capture_sha_1 = write_decision_capture(
        capture_file_1,
        {"ok": True, "summary": {"next_probe": "STALE CAPTURE 1 SUMMARY"}, "exploratory_history": raw_history},
    )
    capture_file_2 = tmp_path / "capture-2.json"
    capture_sha_2 = write_decision_capture(
        capture_file_2,
        {"ok": True, "summary": {"next_probe": "FRESH CAPTURE 2 SUMMARY"}, "exploratory_history": raw_history},
    )
    codex_context._save(
        ctx_dir,
        {
            "session_id": "s1",
            "cwd": str(tmp_path),
            "context_epoch": "epoch-1",
            "goal_id": "goal-a",
            "agent_id": "agent-a",
            "candidate": {"capture_bytes_verified": True},
            "recovery": {
                "path": str(capture_file_1),
                "sha256": capture_sha_1,
                "command": f"read-capture-1 {capture_file_1}",
            },
        },
    )

    orig_locked = codex_context._locked
    lock_entries = 0

    @contextmanager
    def racing_locked(directory: str):
        nonlocal lock_entries
        lock_entries += 1
        if lock_entries == 2:
            # Simulate another writer advancing the SAME session+cwd to a new epoch & second capture
            # between Lock 1 (lifecycle update) and Lock 2 (epoch prefetch resolution).
            with orig_locked(directory) as root:
                current = codex_context._state(root)
                current["context_epoch"] = "epoch-concurrent-2"
                current["recovery"] = {
                    "path": str(capture_file_2),
                    "sha256": capture_sha_2,
                    "command": f"read-capture-2 {capture_file_2}",
                }
                codex_context._save(root, current)
        with orig_locked(directory) as root:
            yield root

    executed_commands: list[list[str]] = []

    def spy_prefetch(argv, **kwargs):
        executed_commands.append(list(argv))
        raise AssertionError("stale prefetch_command must not execute after recovery source changed")

    monkeypatch.setattr(codex_context, "_locked", racing_locked)
    monkeypatch.setattr(ep_mod, "run_bounded_prefetch_subprocess", spy_prefetch)

    event = {
        "session_id": "s1",
        "cwd": str(tmp_path),
        "hook_event_name": "SessionStart",
        "source": session_source,
        "epoch_prefetch": {
            "enabled": True,
            "initiator": "turn_driver",
            "timeout_ms": 10000,
            "max_output_bytes": 4096,
            "prefetch_command": [
                sys.executable,
                "-m",
                "loopx.cli",
                "--format",
                "json",
                "quota",
                "context-read",
                "--capture-file",
                str(capture_file_1),
                "--capture-sha256",
                capture_sha_1,
                "--select",
                "/summary",
            ],
            "reclaimed_turns": 25,
            "dropped_failures": 1,
            "failure_facts": ["fact-1"],
            "open_obligations": ["ob-1"],
        },
    }

    res = codex_context.codex_context_hook(str(ctx_dir), event)
    hook_out = res["hookSpecificOutput"]
    assert lock_entries == 2
    assert executed_commands == []
    assert "epochPrefetch" not in hook_out
    assert "STALE CAPTURE 1 SUMMARY" not in hook_out["additionalContext"]
    assert f"read-capture-1 {capture_file_1}" not in hook_out["additionalContext"]
    assert f"read-capture-2 {capture_file_2}" in hook_out["additionalContext"]

    disk_after = codex_context._state(ctx_dir)
    assert disk_after["context_epoch"] == "epoch-concurrent-2"
    assert disk_after["recovery"]["path"] == str(capture_file_2)
    assert disk_after["recovery"]["sha256"] == capture_sha_2
    assert "epoch_prefetch" not in disk_after
    assert not (ctx_dir / "epoch_prefetch").exists()
    assert not (ctx_dir / "epoch_prefetch.sqlite").exists()


@pytest.mark.parametrize("session_source", ["compact", "clear"])
def test_codex_context_hook_two_lock_race_suppresses_retired_recovery_and_preserves_independent_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, session_source: str,
) -> None:
    """If same session+cwd retires recovery between locks, never leak stale read-capture-1 to caller."""
    from contextlib import contextmanager
    from loopx.control_plane.turn_driver import epoch_prefetch as ep_mod
    from loopx.control_plane.turn_driver import semantic_unit_hook as su_mod

    ctx_dir = tmp_path / "codex-ctx"
    ctx_dir.mkdir(mode=0o700)
    raw_history = [{"turn": idx, "log": f"verbose exploratory tool output row {idx} " * 4} for idx in range(60)]
    capture_file_1 = tmp_path / "capture-1.json"
    capture_sha_1 = write_decision_capture(
        capture_file_1,
        {"ok": True, "summary": {"next_probe": "STALE CAPTURE 1 SUMMARY"}, "exploratory_history": raw_history},
    )

    def _seed_session() -> None:
        codex_context._save(
            ctx_dir,
            {
                "session_id": "s1",
                "cwd": str(tmp_path),
                "context_epoch": "epoch-1",
                "goal_id": "goal-a",
                "agent_id": "agent-a",
                "candidate": {"capture_bytes_verified": True},
                "recovery": {
                    "path": str(capture_file_1),
                    "sha256": capture_sha_1,
                    "command": f"read-capture-1 {capture_file_1}",
                },
            },
        )

    orig_locked = codex_context._locked
    executed_commands: list[list[str]] = []

    def spy_prefetch(argv, **kwargs):
        executed_commands.append(list(argv))
        raise AssertionError("stale prefetch_command must not execute after recovery retirement")

    monkeypatch.setattr(ep_mod, "run_bounded_prefetch_subprocess", spy_prefetch)

    base_event = {
        "session_id": "s1",
        "cwd": str(tmp_path),
        "hook_event_name": "SessionStart",
        "source": session_source,
        "epoch_prefetch": {
            "enabled": True,
            "initiator": "turn_driver",
            "timeout_ms": 10000,
            "max_output_bytes": 4096,
            "prefetch_command": [
                sys.executable,
                "-m",
                "loopx.cli",
                "--format",
                "json",
                "quota",
                "context-read",
                "--capture-file",
                str(capture_file_1),
                "--capture-sha256",
                capture_sha_1,
                "--select",
                "/summary",
            ],
            "reclaimed_turns": 25,
            "dropped_failures": 1,
            "failure_facts": ["fact-1"],
            "open_obligations": ["ob-1"],
        },
    }

    # Subcase A: Same session+cwd advances epoch and deletes recovery between Lock 1 and Lock 2
    # with no independent semantic_unit_output -> caller receives {} (no stale read-capture-1).
    _seed_session()
    lock_entries = 0

    @contextmanager
    def retire_recovery_on_lock_2(directory: str):
        nonlocal lock_entries
        lock_entries += 1
        if lock_entries == 2:
            with orig_locked(directory) as root:
                current = codex_context._state(root)
                current["context_epoch"] = "epoch-retired-2"
                current.pop("recovery", None)
                codex_context._save(root, current)
        with orig_locked(directory) as root:
            yield root

    monkeypatch.setattr(codex_context, "_locked", retire_recovery_on_lock_2)
    res_plain = codex_context.codex_context_hook(str(ctx_dir), dict(base_event))
    assert lock_entries == 2
    assert executed_commands == []
    assert res_plain == {}
    disk_after_plain = codex_context._state(ctx_dir)
    assert disk_after_plain["context_epoch"] == "epoch-retired-2"
    assert "recovery" not in disk_after_plain
    assert "epoch_prefetch" not in disk_after_plain
    assert not (ctx_dir / "epoch_prefetch").exists()
    assert not (ctx_dir / "epoch_prefetch.sqlite").exists()

    # Subcase B: Same retirement race when Lock 1 produced still-valid independent semantic_unit_output
    # -> preserve independent output while suppressing stale read-capture-1 and epochPrefetch.
    _seed_session()
    lock_entries = 0
    independent_out = {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": "INDEPENDENT COMPACTION HANDOFF SUMMARY",
            "semanticUnitCompactionHandoff": {"fold_count": 1},
        }
    }
    orig_semantic_hook = su_mod.run_locked_semantic_unit_hook
    monkeypatch.setattr(su_mod, "run_locked_semantic_unit_hook", lambda **kwargs: independent_out)
    res_with_independent = codex_context.codex_context_hook(str(ctx_dir), dict(base_event))
    assert lock_entries == 2
    assert executed_commands == []
    hook_out = res_with_independent["hookSpecificOutput"]
    assert hook_out["additionalContext"] == "INDEPENDENT COMPACTION HANDOFF SUMMARY"
    assert hook_out["semanticUnitCompactionHandoff"] == {"fold_count": 1}
    assert f"read-capture-1 {capture_file_1}" not in hook_out["additionalContext"]
    assert "epochPrefetch" not in hook_out
    assert "epoch_prefetch" not in codex_context._state(ctx_dir)
    monkeypatch.setattr(su_mod, "run_locked_semantic_unit_hook", orig_semantic_hook)

    # Subcase C: Concurrent session s2 replaces session.json between Lock 1 and Lock 2
    # -> suppress stale s1 read-capture-1 and leave s2 journal untouched.
    _seed_session()
    lock_entries = 0

    @contextmanager
    def replace_session_on_lock_2(directory: str):
        nonlocal lock_entries
        lock_entries += 1
        if lock_entries == 2:
            with orig_locked(directory) as root:
                codex_context._save(
                    root,
                    {
                        "session_id": "s2",
                        "cwd": str(tmp_path),
                        "context_epoch": "epoch-s2",
                        "goal_id": "goal-b",
                        "agent_id": "agent-b",
                    },
                )
        with orig_locked(directory) as root:
            yield root

    monkeypatch.setattr(codex_context, "_locked", replace_session_on_lock_2)
    res_replaced = codex_context.codex_context_hook(str(ctx_dir), dict(base_event))
    assert lock_entries == 2
    assert executed_commands == []
    assert res_replaced == {}
    s2_after = codex_context._state(ctx_dir)
    assert s2_after["session_id"] == "s2"
    assert "epoch_prefetch" not in s2_after
    assert not (ctx_dir / "epoch_prefetch").exists()
    assert not (ctx_dir / "epoch_prefetch.sqlite").exists()


def test_quiet_turn_dual_store_serialization_and_unique_atomic_temp_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Quiet-Turn File+SQLite reads/writes must acquire exclusive_file_lock and stay conflict-free under concurrency."""
    from contextlib import contextmanager
    import threading
    from loopx.control_plane.turn_driver import epoch_prefetch as ep_mod
    from loopx.control_plane.turn_driver import quiet_turn_store as qts

    goal_root = tmp_path / "goals" / "goal-a"
    journal_path = goal_root / "turns" / "turn-1.json"
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    plan = {
        "goal_id": "goal-a",
        "transaction": {"agent_id": "agent-a", "turn_key": "sha256:" + "a" * 64},
        "route": {"kind": "wait", "would_invoke_host": False},
        "work_contract": {"must_attempt": False, "quiet_noop_allowed": True},
    }
    settled = {"ok": True, "status": "committed"}

    locked_paths: list[Path] = []
    orig_lock = qts.exclusive_file_lock

    @contextmanager
    def spy_lock(path: Path, *args, **kwargs):
        locked_paths.append(Path(path))
        with orig_lock(path, *args, **kwargs):
            yield

    monkeypatch.setattr(qts, "exclusive_file_lock", spy_lock)
    monkeypatch.setattr(ep_mod, "exclusive_file_lock", spy_lock)

    qts.commit_turn_quiet_state_after_success(
        settled=settled,
        epoch_metadata={"quiet_turn": {"enabled": True, "skipped": False}},
        plan=plan,
        journal_path=journal_path,
        goal_id="goal-a",
        settlement_lineage={"agent_id": "agent-a"},
        options={"quiet_turn": {"enabled": True, "current_state_digest": "digest-init"}},
    )
    assert any(p.parent == goal_root / "quiet_turn" for p in locked_paths)

    locked_paths.clear()
    _ep, quiet_meta, _req = ep_mod.prepare_turn_epoch_context(
        plan=plan,
        request={"turn_key": "sha256:" + "a" * 64},
        journal_path=journal_path,
        goal_id="goal-a",
        agent_id="agent-a",
        turn_key="sha256:" + "a" * 64,
        project=tmp_path,
        quiet_turn={"enabled": True, "current_state_digest": "digest-init"},
    )
    assert quiet_meta is not None and quiet_meta.get("state_conflict") is not True
    assert any(p.parent == goal_root / "quiet_turn" for p in locked_paths)

    # Restore real lock before multi-threaded stress check.
    monkeypatch.setattr(qts, "exclusive_file_lock", orig_lock)
    hook_dir = tmp_path / "hook-dir"
    hook_dir.mkdir(mode=0o700)
    errors: list[BaseException] = []

    def worker(idx: int) -> None:
        try:
            for step in range(8):
                qts.resolve_codex_context_quiet_turn_hook(
                    hook_name="Stop",
                    state={"goal_id": "goal-a", "agent_id": "agent-a"},
                    event={
                        "quiet_turn": {
                            "enabled": True,
                            "quiet_noop_allowed": True,
                            "must_attempt": False,
                            "current_state_digest": f"digest-{idx}-{step}",
                        }
                    },
                    recovery=None,
                    root_dir=hook_dir,
                )
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    final_meta = qts.resolve_quiet_turn_metadata(
        scope_key="codex_context:goal-a:agent-a",
        file_path=hook_dir / "quiet_turn_state.json",
        sqlite_path=hook_dir / "epoch_prefetch.sqlite",
        enabled=True,
        current_state_digest="digest-final",
        record_if_changed=False,
    )
    assert final_meta.get("state_conflict") is not True
    assert final_meta.get("state_corrupt") is not True


def test_codex_context_hook_session_switch_passes_post_transition_state_to_quiet_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Switching to a new session on SessionStart must not leak prior session metadata to quiet_turn."""
    from loopx.control_plane.turn_driver import epoch_prefetch as ep_mod

    ctx_dir = tmp_path / "codex-ctx"
    ctx_dir.mkdir(mode=0o700)
    codex_context._save(
        ctx_dir,
        {
            "session_id": "s-old",
            "cwd": str(tmp_path),
            "context_epoch": "epoch-old",
            "goal_id": "goal-old",
            "agent_id": "agent-old",
        },
    )
    seen_states: list[dict] = []

    def spy_quiet_turn(*, state, **kwargs):
        seen_states.append(dict(state))
        return None

    monkeypatch.setattr(ep_mod, "resolve_codex_context_quiet_turn_hook", spy_quiet_turn)
    res = codex_context.codex_context_hook(
        str(ctx_dir),
        {
            "session_id": "s-new",
            "cwd": str(tmp_path),
            "hook_event_name": "SessionStart",
            "source": "startup",
            "quiet_turn": True,
        },
    )
    assert res == {}
    assert len(seen_states) == 1
    assert seen_states[0]["session_id"] == "s-new"
    assert "goal_id" not in seen_states[0]
    assert "agent_id" not in seen_states[0]
    assert seen_states[0]["context_epoch"] != "epoch-old"
