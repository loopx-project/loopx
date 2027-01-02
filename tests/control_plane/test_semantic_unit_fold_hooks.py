"""Tests for S1-A Todo semantic-unit anchor, FoldToReceipt, KeepRaw rollback, and real Turn wiring."""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess

import pytest

from loopx.cli import main as cli_main
from loopx.control_plane.quota.turn_envelope import (
    build_semantic_unit_fold_swap,
    record_semantic_unit_anchor,
)
from loopx.control_plane.turn_driver import codex_context
from loopx.control_plane.turn_driver.codex_cli import _prompt as codex_cli_prompt
from loopx.control_plane.turn_driver.epoch_prefetch import (
    _HOST_WIRE_EXCLUDED_PREFETCH_FIELDS,
)
from loopx.control_plane.turn_driver.executor import (
    run_loopx_turn_once,
)
from loopx.control_plane.turn_driver.host_candidate import render_dsh_host_prompt
from loopx.control_plane.turn_driver.todo_unit_settlement import (
    _HOST_WIRE_EXCLUDED_FOLD_TEXT_FIELDS,
)
from loopx.todos import add_goal_todo, complete_goal_todo
from tests.test_loopx_turn_driver import _write_live_fixture

pytestmark = pytest.mark.usefixtures("shared_module_sqlite_runtime")


def _write_source_file(path: Path, text: str) -> dict[str, str]:
    import hashlib

    path.write_text(text, encoding="utf-8")
    return {
        "path": str(path),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


def test_turn_envelope_semantic_unit_anchor_and_fold_contract(tmp_path: Path) -> None:
    prefix_digest = "a" * 64
    source_ref = _write_source_file(tmp_path / "todo-capture.json", '{"todo":"ok"}\n')
    anchor = record_semantic_unit_anchor(
        todo_id="todo_alpha",
        turn_instance_id="turn_alpha",
        anchor_step_index=3,
        anchor_surface_seq=8,
        prefix_digest=prefix_digest,
        context_epoch="epoch-alpha",
    )
    assert anchor["schema_version"] == "loopx_semantic_unit_anchor_v0"
    assert anchor["todo_id"] == "todo_alpha"

    receipt = {
        "todo_id": "todo_alpha",
        "completion_receipt_id": "cqr_alpha",
        "exit_code": 0,
        "sha256": "b" * 64,
        "failure_facts": ["earlier lint failure fixed"],
        "open_obligations": ["confirm caller parity"],
        "source_ref": source_ref,
    }
    committed = build_semantic_unit_fold_swap(
        enabled=True,
        anchor=anchor,
        todo_id="todo_alpha",
        turn_instance_id="turn_alpha",
        context_epoch="epoch-alpha",
        prefix_digest=prefix_digest,
        now_step_index=10,
        now_surface_seq=22,
        completion_receipt=receipt,
        baseline_tokens=1600,
        replacement_tokens=140,
        tokenizer={"name": "tiktoken", "encoding": "o200k_base"},
        obs_next_cmd={"command": ["cat", str(tmp_path / "todo-capture.json")], "exit_code": 0, "output": '{"todo":"ok"}'},
    )
    assert committed["operator"] == "FoldToReceipt"
    assert committed["reclaim_range"] == [3, 10]
    assert committed["preserves_prefix_kv"] is True
    assert committed["amortized_net_savings_tokens"] == 1453

    rolled_back = build_semantic_unit_fold_swap(
        enabled=True,
        anchor=anchor,
        todo_id="todo_alpha",
        turn_instance_id="turn_alpha",
        context_epoch="epoch-alpha",
        prefix_digest=prefix_digest,
        now_step_index=10,
        now_surface_seq=22,
        completion_receipt=None,
        baseline_tokens=1600,
        replacement_tokens=140,
        tokenizer={"name": "tiktoken", "encoding": "o200k_base"},
        failure_facts=["keep raw fact"],
        open_obligations=["keep raw obligation"],
    )
    assert rolled_back["operator"] == "KeepRaw"
    assert rolled_back["fallback_reason"] == "missing_completion_receipt"
    assert rolled_back["preserves_raw_state"] is True
    assert rolled_back["preserved_failure_facts"] == ["keep raw fact"]


@pytest.mark.parametrize("hook_name", ["PreCompact", "PostCompact"])
@pytest.mark.parametrize("already_observed", [False, True])
def test_codex_context_hook_semantic_unit_fold_emits_consumes_and_replays_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hook_name: str, already_observed: bool,
) -> None:
    ctx_dir = tmp_path / f"codex-{hook_name}"
    ctx_dir.mkdir(mode=0o700)
    # Ordinary PostToolUse without semantic-unit payloads stays a zero-overhead no-op.
    assert codex_context.codex_context_hook(
        str(ctx_dir),
        {"session_id": "s1", "cwd": str(tmp_path), "hook_event_name": "PostToolUse", "tool_name": "bash"},
    ) == {}

    codex_context._save(
        ctx_dir,
        {
            "session_id": "s1",
            "cwd": str(tmp_path),
            "context_epoch": "epoch-hook-unit",
        },
    )
    prefix_digest = "e" * 64
    source_ref = _write_source_file(tmp_path / "unit-result.json", '{"status":"done"}\n')
    obs_target = tmp_path / "next-cmd.txt"
    obs_target.write_text("NEXT_OBS=ready\n", encoding="utf-8")

    # Anchor on PostToolUse boundary.
    anchor_res = codex_context.codex_context_hook(
        str(ctx_dir),
        {
            "session_id": "s1",
            "cwd": str(tmp_path),
            "hook_event_name": "PostToolUse",
            "semantic_unit_anchor": {
                "todo_id": "todo_hook_1",
                "turn_instance_id": "turn_hook_1",
                "anchor_step_index": 2,
                "anchor_surface_seq": 5,
                "prefix_digest": prefix_digest,
            },
        },
    )
    assert anchor_res["hookSpecificOutput"]["semanticUnitAnchor"]["todo_id"] == "todo_hook_1"

    from loopx.control_plane.turn_driver import semantic_unit_hook as hook_mod

    exec_calls: list[list[str]] = []
    orig_exec = hook_mod.run_bounded_prefetch_subprocess

    def spy_exec(argv: list[str], *, timeout_ms: int, max_output_bytes: int, cwd: str | None = None) -> Mapping[str, object]:
        exec_calls.append(list(argv))
        return orig_exec(argv, timeout_ms=timeout_ms, max_output_bytes=max_output_bytes, cwd=cwd)

    monkeypatch.setattr(hook_mod, "run_bounded_prefetch_subprocess", spy_exec)

    observation: dict[str, object] = {
        "command": ["cat", str(obs_target)],
        "max_output_bytes": 4096,
    }
    if already_observed:
        observation.update(output=obs_target.read_text(), exit_code=0)

    fold_event = {
        "session_id": "s1",
        "cwd": str(tmp_path),
        "hook_event_name": hook_name,
        **({"source": "compact"} if hook_name == "SessionStart" else {}),
        "semantic_unit_fold": {
            "enabled": True,
            "todo_id": "todo_hook_1",
            "turn_instance_id": "turn_hook_1",
            "prefix_digest": prefix_digest,
            "now_step_index": 9,
            "now_surface_seq": 19,
            "baseline_text": "exploratory turn step data " * 600,
            "completion_receipt": {
                "todo_id": "todo_hook_1",
                "completion_receipt_id": "cqr_hook_1",
                "exit_code": 0,
                "sha256": "f" * 64,
                "failure_facts": ["no silent fallback"],
                "open_obligations": ["run final canary"],
                "source_ref": source_ref,
            },
            "obs_next_cmd": observation,
        },
    }
    res1 = codex_context.codex_context_hook(str(ctx_dir), fold_event)
    fold_out1 = res1["hookSpecificOutput"]["semanticUnitFold"]
    assert fold_out1["operator"] == "FoldToReceipt"
    assert fold_out1["status"] == "committed"
    assert fold_out1["preserves_prefix_kv"] is True
    assert fold_out1["reclaim_range"] == [2, 9]
    assert fold_out1["executed"] is not already_observed
    assert fold_out1["replayed"] is False
    assert "NEXT_OBS=ready" in res1["hookSpecificOutput"]["additionalContext"]
    assert len(exec_calls) == (0 if already_observed else 1)

    # Duplicate hook delivery MUST replay committed receipt without re-spawning obs_next_cmd.
    res2 = codex_context.codex_context_hook(str(ctx_dir), fold_event)
    fold_out2 = res2["hookSpecificOutput"]["semanticUnitFold"]
    assert fold_out2["operator"] == "FoldToReceipt"
    assert fold_out2["replayed"] is True
    assert fold_out2["executed"] is False
    assert len(exec_calls) == (0 if already_observed else 1)

    # A delayed old event cannot select its own epoch, even with a full
    # anchor or a retained receipt after the host switched contexts.
    old = codex_context._state(ctx_dir)
    old_anchor = anchor_res["hookSpecificOutput"]["semanticUnitAnchor"]
    checks = []

    def observe(live, event_pin, anchor_pin, cached, receipt):
        values = [bool(receipt), receipt.get("replayed", False), receipt.get("executed", False)]
        outcome = ", ".join(str(v).lower() for v in values)
        checks.append(f"example : hook {live} {event_pin} {anchor_pin} {str(cached).lower()} "
                      f"{str(already_observed).lower()} = ({outcome}) := by decide")

    observe(0, "none", "none", False, fold_out1)
    observe(0, "none", "none", True, fold_out2)
    for retained in (True, False):
        cache = old["semantic_unit_folds"] if retained else {}
        codex_context._save(ctx_dir, {**old, "context_epoch": "next-epoch",
                                      "semantic_unit_anchors": {}, "semantic_unit_folds": cache})
        for pins, event_pin, anchor_pin in (
            ({"context_epoch": old["context_epoch"]}, "(some 0)", "none"),
            ({"anchor": old_anchor}, "none", "(some 0)"),
            ({"context_epoch": old["context_epoch"], "anchor": old_anchor}, "(some 0)", "(some 0)"),
        ):
            stale = {**fold_event["semantic_unit_fold"], **pins}
            delayed = codex_context.codex_context_hook(str(ctx_dir), {**fold_event, "semantic_unit_fold": stale})
            output = delayed.get("hookSpecificOutput", {})
            assert "semanticUnitFold" not in output
            assert "NEXT_OBS=ready" not in str(delayed)
            assert codex_context._state(ctx_dir).get("semantic_unit_folds", {}) == cache
            assert len(exec_calls) == (0 if already_observed else 1)
            observe(1, event_pin, anchor_pin, retained, output.get("semanticUnitFold", {}))

    fresh_anchor = record_semantic_unit_anchor(
        todo_id="todo_hook_1", turn_instance_id="turn_hook_1", anchor_step_index=2,
        anchor_surface_seq=5, prefix_digest=prefix_digest, context_epoch="next-epoch",
    )
    fresh = {**fold_event["semantic_unit_fold"], "context_epoch": "next-epoch", "anchor": fresh_anchor}
    for replay in (False, True):
        result = codex_context.codex_context_hook(str(ctx_dir), {**fold_event, "semantic_unit_fold": fresh})
        receipt = result["hookSpecificOutput"]["semanticUnitFold"]
        assert receipt["context_epoch"] == "next-epoch" and receipt["replayed"] is replay
        assert receipt["operator"] == "FoldToReceipt"
        assert len(exec_calls) == (0 if already_observed else 2)
        observe(1, "(some 1)", "(some 1)", replay, receipt)

    if os.environ.get("LOOPX_TEST_NATIVE_LEAN") == "1":
        model = (Path(__file__).resolve().parents[2] / "regression" / "FoldParity.lean").read_text()
        subprocess.run(["lean", "-DwarningAsError=true", "--stdin"], check=True, text=True, timeout=60,
                       input="\n".join([model, "open FoldParity", *checks]))


@pytest.mark.parametrize(
    "case_name",
    [
        "command_error",
        "missing_executable",
        "negative_savings",
        "zero_savings",
        "unavailable_baseline",
        "empty_tokenizer",
        "mismatched_tokenizer",
    ],
)
def test_codex_context_hook_semantic_unit_fails_closed_keep_raw(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case_name: str,
) -> None:
    ctx_dir = tmp_path / f"codex-fail-{case_name}"
    ctx_dir.mkdir(mode=0o700)
    codex_context._save(
        ctx_dir,
        {
            "session_id": "s1",
            "cwd": str(tmp_path),
            "context_epoch": "epoch-fail",
        },
    )
    prefix_digest = "1" * 64
    source_ref = _write_source_file(tmp_path / "fail-source.json", '{"status":"err"}\n')
    codex_context.codex_context_hook(
        str(ctx_dir),
        {
            "session_id": "s1",
            "cwd": str(tmp_path),
            "hook_event_name": "PostToolUse",
            "semantic_unit_anchor": {
                "todo_id": "todo_fail_1",
                "turn_instance_id": "turn_fail_1",
                "anchor_step_index": 1,
                "anchor_surface_seq": 3,
                "prefix_digest": prefix_digest,
            },
        },
    )

    from loopx.control_plane.turn_driver import semantic_unit_hook as hook_mod

    obs_spawns: list[list[str]] = []
    orig_exec = hook_mod.run_bounded_prefetch_subprocess

    def spy_exec(argv: list[str], *, timeout_ms: int, max_output_bytes: int, cwd: str | None = None) -> Mapping[str, object]:
        obs_spawns.append(list(argv))
        if case_name == "missing_executable":
            argv = [str(tmp_path / "absent-observer"), *argv[1:]]
        return orig_exec(argv, timeout_ms=timeout_ms, max_output_bytes=max_output_bytes, cwd=cwd)

    monkeypatch.setattr(hook_mod, "run_bounded_prefetch_subprocess", spy_exec)

    receipt: dict[str, object] = {
        "todo_id": "todo_fail_1",
        "completion_receipt_id": "cqr_fail_1",
        "exit_code": 0,
        "sha256": "2" * 64,
        "failure_facts": ["retained failure fact"],
        "open_obligations": ["retained obligation"],
        "source_ref": source_ref,
    }
    baseline_text = "exploratory token bloat " * 600
    obs_cmd: dict[str, object] = {"command": ["cat", str(tmp_path / "fail-source.json")]}
    fold_spec: dict[str, object] = {
        "enabled": True,
        "todo_id": "todo_fail_1",
        "turn_instance_id": "turn_fail_1",
        "prefix_digest": prefix_digest,
        "now_step_index": 5,
        "now_surface_seq": 9,
        "baseline_text": baseline_text,
        "completion_receipt": receipt,
        "obs_next_cmd": obs_cmd,
        "failure_facts": ["retained failure fact"],
        "open_obligations": ["retained obligation"],
    }
    event: dict[str, object] = {
        "session_id": "s1",
        "cwd": str(tmp_path),
        "hook_event_name": "PreCompact",
        "semantic_unit_fold": fold_spec,
    }
    if case_name == "missing_receipt":
        fold_spec["completion_receipt"] = None
    elif case_name == "non_quiescent":
        event["unpaired_tool_calls"] = True
    elif case_name == "command_error":
        obs_cmd["command"] = ["cat", str(tmp_path / "missing-obs-file.txt")]
    elif case_name == "negative_savings":
        fold_spec["baseline_text"] = "short"
    elif case_name == "zero_savings":
        fold_spec.update(
            baseline_tokens=100,
            replacement_tokens=100,
            tokenizer={"name": "fixture", "encoding": "o200k_base"},
        )
    elif case_name == "unavailable_baseline":
        monkeypatch.setattr(hook_mod, "count_verifiable_tokens", lambda *args, **kwargs: None)
    elif case_name in {"empty_tokenizer", "mismatched_tokenizer"}:
        fold_spec.update(
            baseline_tokens=1000,
            replacement_tokens=100,
            tokenizer={} if case_name == "empty_tokenizer" else {"name": "fixture", "encoding": "cl100k_base"},
        )
    elif case_name == "prefix_mismatch":
        fold_spec["prefix_digest"] = "9" * 64

    res = codex_context.codex_context_hook(str(ctx_dir), event)
    fold_out = res["hookSpecificOutput"]["semanticUnitFold"]
    assert fold_out["operator"] == "KeepRaw"
    assert fold_out["status"] == "fallback_keep_raw"
    assert fold_out["preserves_raw_state"] is True
    assert fold_out["preserves_prefix_kv"] is True
    assert fold_out["reclaim_range"] is None
    assert "retained failure fact" in res["hookSpecificOutput"]["additionalContext"]
    assert "retained obligation" in res["hookSpecificOutput"]["additionalContext"]
    if case_name in {"missing_receipt", "non_quiescent", "prefix_mismatch"}:
        assert obs_spawns == [], f"pre-check must prevent obs_next_cmd execution for {case_name}"
    if case_name == "missing_executable":
        assert len(obs_spawns) == 1
        assert fold_out["executed"] is False
        assert fold_out["fallback_reason"] == "command_error"
    if case_name == "zero_savings":
        assert fold_out["fallback_reason"] == "negative_net_savings"
        assert fold_out["baseline_tokens"] == fold_out["replacement_tokens"] == 100
        assert fold_out["net_savings_tokens"] == 0
    if case_name in {"unavailable_baseline", "empty_tokenizer", "mismatched_tokenizer"}:
        assert fold_out["fallback_reason"] == "token_estimation_unavailable"
        assert fold_out["net_savings_tokens"] is None
        assert fold_out["bytes_saved"] == 0
        assert obs_spawns == []
        assert fold_out["executed"] is False
    saved_state = codex_context._state(ctx_dir)
    assert "todo_fail_1" in saved_state["semantic_unit_anchors"]
    assert not saved_state.get("semantic_unit_folds")


def _invoke_cli_json(route: list[str], args: list[str]) -> tuple[int, dict]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = cli_main([*route, "--format", "json", *args])
    return code, json.loads(buf.getvalue())


def _plan_turn(
    route: list[str], turn_instance_id: str, *, host: str = "codex-cli", todo_id: str | None = None,
) -> dict:
    code, payload = _invoke_cli_json(
        route,
        [
            "turn",
            "plan",
            "--goal-id",
            "loopx-turn-fixture",
            "--agent-id",
            "codex-fixture",
            "--turn-instance-id",
            turn_instance_id,
            "--host",
            host,
            "--execution-mode",
            "isolated-headless",
            "--scheduler-owner",
            "outer_controller",
            *(["--todo-id", todo_id] if todo_id else []),
            "--include-transaction-detail",
        ],
    )
    assert code == 0, payload
    return payload


def _completion_callbacks(todo_id: str, observed_requests: list[dict], *, result_kind: str = "validated_completion"):
    def host_runner(req: dict) -> dict:
        observed_requests.append(dict(req))
        is_complete = result_kind == "validated_completion"
        return {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": req["turn_key"],
            "result_kind": result_kind,
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "todo_fold_fixture",
            "recommended_action": "continue next todo" if is_complete else "keep working",
            "next_action": "continue next todo" if is_complete else "keep working",
            "delivery_batch_scale": "single_surface",
            "delivery_outcome": "primary_goal_outcome" if is_complete else "outcome_progress",
            "vision_unchanged_reason": "Goal acceptance remains unchanged.",
            "summary": f"Turn executed for {todo_id} with {result_kind}.",
            "work_evidence": [f"artifact:{todo_id}"],
            "validation_evidence": [f"check:{todo_id}"],
        }

    def completion_writeback(result: dict, *, effect_ref: str) -> dict:
        return {
            "ok": True,
            "appended": True,
            "effect_ref": effect_ref,
            "completion": {
                "event_id": f"ev-{result['turn_key']}",
                "todo_id": todo_id,
                "continuation": "active_goal",
            },
        }

    def completion_intent(*_a, **_k) -> dict:
        return {"todo_id": todo_id, "continuation": "active_goal"}

    def writeback(result: dict, *, effect_ref: str) -> dict:
        return {"ok": True, "appended": True, "effect_ref": effect_ref, "turn_key": result["turn_key"]}

    def spend(*_a, **_k) -> dict:
        return {"ok": True, "appended": True, "receipt": {"status": "committed"}}

    def scheduler(*_a, **_k) -> dict:
        return {"ok": True, "completed": True, "acknowledged": True}

    def noop(*_a, **_k) -> dict:
        return {"ok": True, "appended": True}

    return {
        "host_runner": host_runner,
        "task_validator": lambda _p, _r: {"status": "passed", "validator_kind": "callback", "summary": "ok"},
        "writeback": writeback,
        "completion_writeback": completion_writeback,
        "completion_intent": completion_intent,
        "terminal_closeout": noop,
        "spend": spend,
        "scheduler": scheduler,
    }


@pytest.mark.parametrize(
    "failure_case",
    ["recovery_conflict", "failure_facts_overflow", "obligations_overflow"],
)
def test_run_loopx_turn_once_todo_fold_fails_closed_keep_raw(
    tmp_path: Path, failure_case: str,
) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path, provider="file")
    route = ["--registry", str(registry), "--runtime-root", str(runtime)]
    obs_ok = tmp_path / "obs-ok.txt"
    obs_ok.write_text("OBS_OK=1\n", encoding="utf-8")

    parent_prefix = {"goal_policy": "stable Q"}
    raw_bloat = "raw exploratory step record to keep intact " * 220
    turn1_exp = [{"todo_id": "todo_fixture0001", "step": 1, "output": raw_bloat}]

    plan1 = _plan_turn(route, "turn-fail-1")
    seen1: list[dict] = []
    cb1 = _completion_callbacks("todo_fixture0001", seen1)
    failure_facts = ["keep raw failure fact"]
    obligations = ["keep raw open obligation"]
    if failure_case == "failure_facts_overflow":
        failure_facts.append("f" * 512 + " exact failure suffix")
    if failure_case == "obligations_overflow":
        obligations.extend(f"active obligation {index}" for index in range(1, 65))
    receipt_only = failure_case != "recovery_conflict"
    fold_cfg_1: dict[str, object] = {
        "enabled": True,
        "todo_id": "todo_fixture0001",
        "context_epoch": "epoch-fail-turn",
        "parent_prefix": parent_prefix,
        "exploratory_context": turn1_exp,
        "baseline_text": raw_bloat,
        "obs_next_cmd": {"command": ["cat", str(obs_ok)]},
        "failure_facts": failure_facts,
        "open_obligations": obligations,
    }
    res1 = run_loopx_turn_once(
        plan1,
        project=project,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        timeout_seconds=10.0,
        execute=True,
        semantic_unit_fold=fold_cfg_1,
        **cb1,
    )
    assert res1["ok"] is True

    if receipt_only:
        assert res1["semantic_unit_fold"]["operator"] == "KeepRaw"
        assert res1["semantic_unit_fold"]["preserves_raw_state"] is True

    added = add_goal_todo(
        registry_path=registry,
        runtime_root_arg=str(runtime),
        goal_id="loopx-turn-fixture",
        role="agent",
        text="Next todo after fail-closed check.",
        priority="P1",
    )
    todo2_id = str(added["todo"]["todo_id"])
    complete_goal_todo(
        registry_path=registry,
        runtime_root_arg=str(runtime),
        goal_id="loopx-turn-fixture",
        todo_id="todo_fixture0001",
        agent_id="codex-fixture",
        evidence="Todo 1 closed before Turn 2.",
    )

    plan2 = _plan_turn(route, "turn-fail-2", todo_id=todo2_id)
    if receipt_only:
        assert plan2["session"]["action"] == "start_new"
    else:
        plan2["unsettled_host_turn_recovery"] = {"state": "attention_required"}
    seen2: list[dict] = []
    cb2 = _completion_callbacks(todo2_id, seen2, result_kind="validated_progress")
    res2 = run_loopx_turn_once(
        plan2,
        project=project,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        timeout_seconds=10.0,
        execute=True,
        semantic_unit_fold={
            "enabled": True,
            "todo_id": todo2_id,
            "context_epoch": "epoch-fail-turn",
            "parent_prefix": parent_prefix,
            **({} if receipt_only else {"exploratory_context": turn1_exp}),
        },
        **cb2,
    )
    assert res2["ok"] is True
    assert len(seen2) == 1
    delivered2 = seen2[0]
    fold2 = delivered2["semantic_unit_fold"]
    assert fold2["operator"] == "KeepRaw"
    assert fold2["preserves_raw_state"] is True
    assert fold2["preserved_failure_facts"] == failure_facts
    assert set(obligations) <= set(fold2["preserved_open_obligations"])
    prompt = codex_cli_prompt(delivered2)
    assert "KeepRaw" in prompt
    if receipt_only:
        assert not delivered2.get("exploratory_context")
        assert failure_facts[-1] in prompt
        assert obligations[-1] in prompt
        assert raw_bloat not in prompt
    else:
        assert delivered2["exploratory_context"] == turn1_exp


def test_run_loopx_turn_once_todo_fold_default_off_zero_drift(tmp_path: Path) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path, provider="file")
    route = ["--registry", str(registry), "--runtime-root", str(runtime)]
    plan = _plan_turn(route, "turn-off-1")
    seen: list[dict] = []
    cb = _completion_callbacks("todo_fixture0001", seen, result_kind="validated_completion")
    res = run_loopx_turn_once(
        plan,
        project=project,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        timeout_seconds=10.0,
        execute=True,
        **cb,
    )
    assert res["ok"] is True
    assert "semantic_unit_fold" not in res
    assert "semantic_unit_fold" not in seen[0]
    assert not (runtime / "goals" / "loopx-turn-fixture" / "semantic_unit_fold").exists()


@pytest.mark.parametrize("provider", ["file"])
def test_run_loopx_turn_once_next_turn_enforces_effective_min_net_savings_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    route = ["--registry", str(registry), "--runtime-root", str(runtime)]
    next_obs = tmp_path / "obs-savings.txt"
    next_obs.write_text("NEXT_OBS_THRESHOLD_OK=true\n", encoding="utf-8")

    from loopx.control_plane.turn_driver import semantic_unit_hook as hook_mod

    obs_calls: list[list[str]] = []
    orig_exec = hook_mod.run_bounded_prefetch_subprocess

    def spy_exec(
        argv: list[str], *, timeout_ms: int, max_output_bytes: int, cwd: str | None = None,
    ) -> Mapping[str, object]:
        obs_calls.append(list(argv))
        return orig_exec(argv, timeout_ms=timeout_ms, max_output_bytes=max_output_bytes, cwd=cwd)

    monkeypatch.setattr(hook_mod, "run_bounded_prefetch_subprocess", spy_exec)

    shared_parent_prefix = {"goal_policy": "preserve Q across min_net_savings threshold checks", "repo": "loopx"}
    bloat_suffix = "verbose exploratory grep output for todo_fixture0001 " * 260
    turn1_exp = [{"todo_id": "todo_fixture0001", "step": 1, "output": bloat_suffix}]

    plan1 = _plan_turn(route, "turn-thresh-1")
    seen1: list[dict] = []
    cb1 = _completion_callbacks("todo_fixture0001", seen1, result_kind="validated_completion")
    res1 = run_loopx_turn_once(
        plan1,
        project=project,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        timeout_seconds=10.0,
        execute=True,
        semantic_unit_fold={
            "enabled": True,
            "todo_id": "todo_fixture0001",
            "context_epoch": "epoch-thresh-1",
            "parent_prefix": shared_parent_prefix,
            "exploratory_context": turn1_exp,
            "baseline_text": bloat_suffix,
            "obs_next_cmd": {"command": ["cat", str(next_obs)], "max_output_bytes": 4096},
            "min_net_savings_tokens": 1600,
        },
        **cb1,
    )
    assert res1["ok"] is True
    assert res1["semantic_unit_fold"]["operator"] == "FoldToReceipt"
    assert len(obs_calls) == 1

    added = add_goal_todo(
        registry_path=registry,
        runtime_root_arg=str(runtime),
        goal_id="loopx-turn-fixture",
        role="agent",
        text="Execute downstream verification under explicit threshold.",
        priority="P1",
    )
    todo2_id = str(added["todo"]["todo_id"])
    complete_goal_todo(
        registry_path=registry,
        runtime_root_arg=str(runtime),
        goal_id="loopx-turn-fixture",
        todo_id="todo_fixture0001",
        agent_id="codex-fixture",
        evidence="Todo 1 verified before Turn 2 savings gate checks.",
    )

    turn2_exp = [
        {"todo_id": "todo_fixture0001", "step": 1, "output": bloat_suffix},
        {"todo_id": todo2_id, "step": 0, "output": "fresh todo2 kickoff note"},
    ]

    def _run_turn2(turn_id: str, **extra_fold: object) -> tuple[dict, dict]:
        seen: list[dict] = []
        cb = _completion_callbacks(todo2_id, seen, result_kind="validated_progress")
        plan = _plan_turn(route, turn_id, todo_id=todo2_id)
        fold_opt: dict[str, object] = {
            "enabled": True,
            "todo_id": todo2_id,
            "context_epoch": "epoch-thresh-1",
            "parent_prefix": shared_parent_prefix,
            "exploratory_context": turn2_exp,
            **extra_fold,
        }
        res = run_loopx_turn_once(
            plan,
            project=project,
            runtime_root=runtime,
            goal_id="loopx-turn-fixture",
            timeout_seconds=10.0,
            execute=True,
            semantic_unit_fold=fold_opt,
            **cb,
        )
        assert res["ok"] is True
        assert len(seen) == 1
        assert len(obs_calls) == 1
        return res, seen[0]

    # 1. Explicit min_net_savings_tokens=64 commits FoldToReceipt and replaces Todo 1 bloat.
    _, req_64 = _run_turn2("turn-thresh-01", min_net_savings_tokens=64)
    fold_64 = req_64["semantic_unit_fold"]
    assert fold_64["operator"] == "FoldToReceipt"
    assert req_64["exploratory_context"] != turn2_exp
    assert "verbose exploratory grep output for todo_fixture0001" not in codex_cli_prompt(req_64)
    measured_amort = int(fold_64["cold_prefill_amortization_tokens"])
    measured_amortized = int(fold_64["amortized_net_savings_tokens"])
    assert 64 < measured_amortized < 10000

    # 2. Exact 1-token amortized equality boundary (pinned amortization avoids multi-turn quota float drift).
    _, req_eq = _run_turn2(
        "turn-thresh-03",
        min_net_savings_tokens=measured_amortized,
        cold_prefill_amortization_tokens=measured_amort,
    )
    assert req_eq["semantic_unit_fold"]["operator"] == "FoldToReceipt"
    assert int(req_eq["semantic_unit_fold"]["amortized_net_savings_tokens"]) == measured_amortized
    assert "verbose exploratory grep output for todo_fixture0001" not in codex_cli_prompt(req_eq)

    _, req_above = _run_turn2(
        "turn-thresh-04",
        min_net_savings_tokens=measured_amortized + 1,
        cold_prefill_amortization_tokens=measured_amort,
    )
    assert req_above["semantic_unit_fold"]["operator"] == "KeepRaw"
    assert req_above["semantic_unit_fold"]["fallback_reason"] == "negative_net_savings"
    assert req_above["exploratory_context"] == turn2_exp
    assert "verbose exploratory grep output for todo_fixture0001" in codex_cli_prompt(req_above)

    # 3. Omitting min_net_savings_tokens in Turn 2 inherits Turn 1's effective 1600-token threshold -> KeepRaw.
    _, req_inherited = _run_turn2("turn-thresh-05")
    assert req_inherited["semantic_unit_fold"]["operator"] == "KeepRaw"
    assert req_inherited["semantic_unit_fold"]["min_net_savings_tokens"] == 1600
    assert req_inherited["exploratory_context"] == turn2_exp


def _extract_dsh_turn_request_payload(prompt: str) -> dict[str, object]:
    marker = "Turn request:\n"
    idx = prompt.index(marker) + len(marker)
    json_line = prompt[idx:].splitlines()[0]
    payload = json.loads(json_line)
    assert isinstance(payload, dict)
    return payload


@pytest.mark.parametrize("provider", ["sqlite"])
def test_run_loopx_turn_once_dsh_host_strips_internal_fold_telemetry_and_preserves_threshold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    from loopx.control_plane.turn_driver import host_binding

    monkeypatch.setattr(host_binding, "dsh_runtime_importable", lambda *_a, **_kw: True)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-placeholder-not-a-secret")
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    route = ["--registry", str(registry), "--runtime-root", str(runtime)]
    next_obs = tmp_path / "obs-dsh.txt"
    next_obs.write_text("DSH_OBS_OK=true\n", encoding="utf-8")

    shared_parent_prefix = {"goal_policy": "preserve DSH host prefix stability", "repo": "loopx"}
    bloat_suffix = "verbose exploratory grep output for todo_fixture0001 " * 260
    turn1_exp = [{"todo_id": "todo_fixture0001", "step": 1, "output": bloat_suffix}]

    seen1: list[dict] = []
    cb1 = _completion_callbacks("todo_fixture0001", seen1, result_kind="validated_completion")
    res1 = run_loopx_turn_once(
        _plan_turn(route, "turn-dsh-1", host="dsh"),
        project=project,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        timeout_seconds=10.0,
        execute=True,
        semantic_unit_fold={
            "enabled": True,
            "todo_id": "todo_fixture0001",
            "context_epoch": "epoch-dsh-1",
            "parent_prefix": shared_parent_prefix,
            "exploratory_context": turn1_exp,
            "baseline_text": bloat_suffix,
            "obs_next_cmd": {"command": ["cat", str(next_obs)], "max_output_bytes": 4096},
            "min_net_savings_tokens": 64,
        },
        **cb1,
    )
    assert res1["ok"] is True
    assert res1["semantic_unit_fold"]["operator"] == "FoldToReceipt"

    added = add_goal_todo(
        registry_path=registry,
        runtime_root_arg=str(runtime),
        goal_id="loopx-turn-fixture",
        role="agent",
        text="Execute DSH Turn 2 exact-threshold verification.",
        priority="P1",
    )
    todo2_id = str(added["todo"]["todo_id"])
    complete_goal_todo(
        registry_path=registry,
        runtime_root_arg=str(runtime),
        goal_id="loopx-turn-fixture",
        todo_id="todo_fixture0001",
        agent_id="codex-fixture",
        evidence="Todo 1 verified for DSH exact-threshold test.",
    )

    turn2_exp = [
        {"todo_id": "todo_fixture0001", "step": 1, "output": bloat_suffix},
        {"todo_id": todo2_id, "step": 0, "output": "fresh todo2 kickoff note"},
    ]

    def _run_dsh_turn2(turn_id: str, **extra_fold: object) -> tuple[dict, str]:
        seen: list[dict] = []
        cb = _completion_callbacks(todo2_id, seen, result_kind="validated_progress")
        res = run_loopx_turn_once(
            _plan_turn(route, turn_id, host="dsh", todo_id=todo2_id),
            project=project,
            runtime_root=runtime,
            goal_id="loopx-turn-fixture",
            timeout_seconds=10.0,
            execute=True,
            semantic_unit_fold={
                "enabled": True,
                "todo_id": todo2_id,
                "context_epoch": "epoch-dsh-1",
                "parent_prefix": shared_parent_prefix,
                "exploratory_context": turn2_exp,
                **extra_fold,
            },
            **cb,
        )
        assert res["ok"] is True
        assert len(seen) == 1
        dsh_prompt = render_dsh_host_prompt(seen[0])
        assert dsh_prompt is not None
        rendered_payload = _extract_dsh_turn_request_payload(dsh_prompt)
        rendered_fold = rendered_payload.get("semantic_unit_fold")
        assert isinstance(rendered_fold, dict)
        forbidden = (
            set(_HOST_WIRE_EXCLUDED_PREFETCH_FIELDS)
            | set(_HOST_WIRE_EXCLUDED_FOLD_TEXT_FIELDS)
            | {"persistence", "anchor_recorded"}
        )
        assert forbidden.isdisjoint(rendered_fold.keys())
        return seen[0], dsh_prompt

    req_64, prompt_64 = _run_dsh_turn2("turn-dsh-01", min_net_savings_tokens=64)
    fold_64 = req_64["semantic_unit_fold"]
    assert fold_64["operator"] == "FoldToReceipt"
    assert "verbose exploratory grep output for todo_fixture0001" not in prompt_64
    assert "Todo Semantic-Unit Fold Receipt:" in prompt_64
    for leaked_key in (
        "net_savings_tokens",
        "rendered_prompt_baseline_tokens",
        "rendered_prompt_candidate_tokens",
        "rendered_prompt_savings_tokens",
        "rendered_prompt_amortized_savings_tokens",
        "tokenizer",
    ):
        assert f'"{leaked_key}"' not in prompt_64

    measured_amort = int(fold_64["cold_prefill_amortization_tokens"])
    measured_amortized = int(fold_64["amortized_net_savings_tokens"])
    assert 64 < measured_amortized < 10000

    req_eq, prompt_eq = _run_dsh_turn2(
        "turn-dsh-02",
        min_net_savings_tokens=measured_amortized,
        cold_prefill_amortization_tokens=measured_amort,
    )
    assert req_eq["semantic_unit_fold"]["operator"] == "FoldToReceipt"
    assert int(req_eq["semantic_unit_fold"]["amortized_net_savings_tokens"]) == measured_amortized
    assert "verbose exploratory grep output for todo_fixture0001" not in prompt_eq

    req_above, prompt_above = _run_dsh_turn2(
        "turn-dsh-03",
        min_net_savings_tokens=measured_amortized + 1,
        cold_prefill_amortization_tokens=measured_amort,
    )
    assert req_above["semantic_unit_fold"]["operator"] == "KeepRaw"
    assert req_above["semantic_unit_fold"]["fallback_reason"] == "negative_net_savings"
    assert req_above["exploratory_context"] == turn2_exp
    assert "verbose exploratory grep output for todo_fixture0001" in prompt_above

    req_10k, prompt_10k = _run_dsh_turn2("turn-dsh-04", min_net_savings_tokens=10000)
    assert req_10k["semantic_unit_fold"]["operator"] == "KeepRaw"
    assert req_10k["semantic_unit_fold"]["fallback_reason"] == "negative_net_savings"
    assert "verbose exploratory grep output for todo_fixture0001" in prompt_10k


@pytest.mark.parametrize("provider", ["file"])
def test_run_loopx_turn_once_preserves_unbound_exploratory_items_across_todo_fold(
    tmp_path: Path, provider: str,
) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    route = ["--registry", str(registry), "--runtime-root", str(runtime)]
    next_obs = tmp_path / "obs-unbound.txt"
    next_obs.write_text("UNBOUND_OBS_OK=true\n", encoding="utf-8")

    shared_parent_prefix = {"goal_policy": "preserve unbound Turn 2 records", "repo": "loopx"}
    bloat_suffix = "verbose exploratory grep output for todo_fixture0001 " * 260
    turn1_exp = [{"todo_id": "todo_fixture0001", "step": 1, "output": bloat_suffix}]

    seen1: list[dict] = []
    cb1 = _completion_callbacks("todo_fixture0001", seen1, result_kind="validated_completion")
    res1 = run_loopx_turn_once(
        _plan_turn(route, "turn-unbound-1"),
        project=project,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        timeout_seconds=10.0,
        execute=True,
        semantic_unit_fold={
            "enabled": True,
            "todo_id": "todo_fixture0001",
            "context_epoch": "epoch-unbound-1",
            "parent_prefix": shared_parent_prefix,
            "exploratory_context": turn1_exp,
            "baseline_text": bloat_suffix,
            "obs_next_cmd": {"command": ["cat", str(next_obs)], "max_output_bytes": 4096},
            "min_net_savings_tokens": 64,
        },
        **cb1,
    )
    assert res1["ok"] is True
    assert res1["semantic_unit_fold"]["operator"] == "FoldToReceipt"

    added = add_goal_todo(
        registry_path=registry,
        runtime_root_arg=str(runtime),
        goal_id="loopx-turn-fixture",
        role="agent",
        text="Verify Todo 2 while retaining newly introduced unbound exploratory records.",
        priority="P1",
    )
    todo2_id = str(added["todo"]["todo_id"])
    complete_goal_todo(
        registry_path=registry,
        runtime_root_arg=str(runtime),
        goal_id="loopx-turn-fixture",
        todo_id="todo_fixture0001",
        agent_id="codex-fixture",
        evidence="Todo 1 verified before mixed unbound Turn 2 check.",
    )

    unbound_dict = {"step": 2, "output": "NEW_UNBOUND_EVIDENCE_KEEP_INTACT"}
    blank_todo_dict = {"todo_id": "   ", "step": 3, "output": "BLANK_TODO_ID_KEEP_INTACT"}
    unbound_str = "PLAIN_TEXT_UNBOUND_ENTRY_KEEP_INTACT"
    todo2_item = {"todo_id": todo2_id, "step": 0, "output": "TODO2_BOUND_EVIDENCE_KEEP_INTACT"}
    mixed_exp = [
        {"todo_id": "todo_fixture0001", "step": 1, "output": bloat_suffix},
        unbound_dict,
        blank_todo_dict,
        unbound_str,
        todo2_item,
    ]

    seen2: list[dict] = []
    cb2 = _completion_callbacks(todo2_id, seen2, result_kind="validated_progress")
    res2 = run_loopx_turn_once(
        _plan_turn(route, "turn-unbound-2", todo_id=todo2_id),
        project=project,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        timeout_seconds=10.0,
        execute=True,
        semantic_unit_fold={
            "enabled": True,
            "todo_id": todo2_id,
            "context_epoch": "epoch-unbound-1",
            "parent_prefix": shared_parent_prefix,
            "exploratory_context": mixed_exp,
            "min_net_savings_tokens": 64,
        },
        **cb2,
    )
    assert res2["ok"] is True
    assert len(seen2) == 1
    req2 = seen2[0]
    assert req2["semantic_unit_fold"]["operator"] == "FoldToReceipt"
    delivered_exp = req2["exploratory_context"]
    assert unbound_dict in delivered_exp
    assert blank_todo_dict in delivered_exp
    assert unbound_str in delivered_exp
    assert todo2_item in delivered_exp
    assert all(
        not (isinstance(row, Mapping) and row.get("output") == bloat_suffix)
        for row in delivered_exp
    )
    rendered2 = codex_cli_prompt(req2)
    assert "NEW_UNBOUND_EVIDENCE_KEEP_INTACT" in rendered2
    assert "BLANK_TODO_ID_KEEP_INTACT" in rendered2
    assert "PLAIN_TEXT_UNBOUND_ENTRY_KEEP_INTACT" in rendered2
    assert "TODO2_BOUND_EVIDENCE_KEEP_INTACT" in rendered2
    assert "verbose exploratory grep output for todo_fixture0001" not in rendered2

    # Unbound entry preceding Todo A shifts parent prefix -> KeepRaw preserves all records verbatim.
    seen3: list[dict] = []
    cb3 = _completion_callbacks(todo2_id, seen3, result_kind="validated_progress")
    preceding_exp = [unbound_dict, {"todo_id": "todo_fixture0001", "step": 1, "output": bloat_suffix}, todo2_item]
    res3 = run_loopx_turn_once(
        _plan_turn(route, "turn-unbound-3", todo_id=todo2_id),
        project=project,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        timeout_seconds=10.0,
        execute=True,
        semantic_unit_fold={
            "enabled": True,
            "todo_id": todo2_id,
            "context_epoch": "epoch-unbound-1",
            "parent_prefix": shared_parent_prefix,
            "exploratory_context": preceding_exp,
            "min_net_savings_tokens": 64,
        },
        **cb3,
    )
    assert res3["ok"] is True
    assert seen3[0]["semantic_unit_fold"]["operator"] == "KeepRaw"
    assert seen3[0]["semantic_unit_fold"]["fallback_reason"] == "prefix_digest_mismatch"
    assert seen3[0]["exploratory_context"] == preceding_exp

    # Single untagged mapping or raw string without todo_id cannot be dropped as Todo A evidence.
    seen4: list[dict] = []
    cb4 = _completion_callbacks(todo2_id, seen4, result_kind="validated_progress")
    res4 = run_loopx_turn_once(
        _plan_turn(route, "turn-unbound-4", todo_id=todo2_id),
        project=project,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        timeout_seconds=10.0,
        execute=True,
        semantic_unit_fold={
            "enabled": True,
            "todo_id": todo2_id,
            "context_epoch": "epoch-unbound-1",
            "parent_prefix": shared_parent_prefix,
            "exploratory_context": unbound_dict,
            "min_net_savings_tokens": 64,
        },
        **cb4,
    )
    assert res4["ok"] is True
    assert seen4[0]["exploratory_context"] == unbound_dict


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_run_loopx_turn_once_constrains_fold_to_covered_turn1_records_across_providers(
    tmp_path: Path, provider: str,
) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    route = ["--registry", str(registry), "--runtime-root", str(runtime)]
    next_obs = tmp_path / "obs-covered.txt"
    next_obs.write_text("COVERED_SPAN_OBS_OK=true\n", encoding="utf-8")

    shared_parent_prefix = {"goal_policy": "constrain replacement to covered span", "repo": "loopx"}
    bloat_suffix = "verbose exploratory grep output for todo_fixture0001 " * 260
    covered_a1 = {"todo_id": "todo_fixture0001", "step": 1, "output": bloat_suffix}
    prior = {"todo_id": "todo_fixture0001", "replaced_by_semantic_unit_fold": True,
             "completion_receipt_id": "earlier"}
    ancestor = {"output": "Acceptance evidence v1"}
    turn1_exp = [prior, ancestor, covered_a1]

    seen1: list[dict] = []
    cb1 = _completion_callbacks("todo_fixture0001", seen1, result_kind="validated_completion")
    res1 = run_loopx_turn_once(
        _plan_turn(route, "turn-covered-1"),
        project=project,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        timeout_seconds=10.0,
        execute=True,
        semantic_unit_fold={
            "enabled": True,
            "todo_id": "todo_fixture0001",
            "context_epoch": "epoch-covered-1",
            "parent_prefix": shared_parent_prefix,
            "exploratory_context": turn1_exp,
            "baseline_text": bloat_suffix,
            "obs_next_cmd": {"command": ["cat", str(next_obs)], "max_output_bytes": 4096},
            "min_net_savings_tokens": 64,
        },
        **cb1,
    )
    assert res1["ok"] is True
    assert res1["semantic_unit_fold"]["operator"] == "FoldToReceipt"
    assert len(res1["semantic_unit_fold"]["covered_exploratory_digests"]) == 1

    added = add_goal_todo(
        registry_path=registry,
        runtime_root_arg=str(runtime),
        goal_id="loopx-turn-fixture",
        role="agent",
        text="Verify Todo 2 retains late/rewritten/unverified Todo A observations.",
        priority="P1",
    )
    todo2_id = str(added["todo"]["todo_id"])
    complete_goal_todo(
        registry_path=registry,
        runtime_root_arg=str(runtime),
        goal_id="loopx-turn-fixture",
        todo_id="todo_fixture0001",
        agent_id="codex-fixture",
        evidence="Todo 1 verified before covered-span Turn 2 checks.",
    )

    todo2_item = {"todo_id": todo2_id, "step": 0, "output": "TODO2_BOUND_EVIDENCE_KEEP"}
    unbound_item = {"step": 2, "output": "UNBOUND_RECORD_KEEP"}
    late_a_item = {"todo_id": "todo_fixture0001", "step": 2, "output": "POST_SETTLEMENT_A_OBSERVATION " * 140}
    rewritten_a_item = {"todo_id": "todo_fixture0001", "step": 1, "output": "REWRITTEN_A_OBSERVATION " * 140}

    def _run_case(turn_id: str, exploratory: object) -> dict:
        seen: list[dict] = []
        cb = _completion_callbacks(todo2_id, seen, result_kind="validated_progress")
        res = run_loopx_turn_once(
            _plan_turn(route, turn_id, todo_id=todo2_id),
            project=project,
            runtime_root=runtime,
            goal_id="loopx-turn-fixture",
            timeout_seconds=10.0,
            execute=True,
            semantic_unit_fold={
                "enabled": True,
                "todo_id": todo2_id,
                "context_epoch": "epoch-covered-1",
                "parent_prefix": shared_parent_prefix,
                "exploratory_context": exploratory,
                "min_net_savings_tokens": 64,
            },
            **cb,
        )
        assert res["ok"] is True
        assert len(seen) == 1
        assert "covered_exploratory_digests" not in codex_cli_prompt(seen[0])
        return seen[0]

    # An earlier receipt for A must not hide later evidence before the raw A span.
    drifted = [prior, {"output": "Acceptance evidence v2"}, covered_a1, todo2_item]
    kept = _run_case("turn-covered-2a", drifted)
    assert kept["semantic_unit_fold"]["fallback_reason"] == "prefix_digest_mismatch"
    assert kept["exploratory_context"] == drifted

    # 1. Rewritten A item: digest mismatches Turn 1 snapshot -> KeepRaw preserves rewritten A, B, unbound verbatim.
    req_rewritten = _run_case("turn-covered-2b", [prior, ancestor, rewritten_a_item, todo2_item, unbound_item])
    assert req_rewritten["semantic_unit_fold"]["operator"] == "KeepRaw"
    assert req_rewritten["semantic_unit_fold"]["fallback_reason"] == "source_digest_mismatch"
    assert req_rewritten["exploratory_context"] == [prior, ancestor, rewritten_a_item, todo2_item, unbound_item]

    # 2. Covered A1 intact + post-settlement late A2 + B + unbound -> replaces ONLY covered A1; preserves late_a_item, B, unbound!
    req_covered_plus_late = _run_case("turn-covered-2c", [*turn1_exp, late_a_item, todo2_item, unbound_item])
    assert req_covered_plus_late["semantic_unit_fold"]["operator"] == "FoldToReceipt"
    delivered_plus_late = req_covered_plus_late["exploratory_context"]
    assert delivered_plus_late[:2] == [prior, ancestor]
    assert late_a_item in delivered_plus_late
    assert todo2_item in delivered_plus_late
    assert unbound_item in delivered_plus_late
    assert covered_a1 not in delivered_plus_late
    prompt_plus_late = codex_cli_prompt(req_covered_plus_late)
    assert "POST_SETTLEMENT_A_OBSERVATION" in prompt_plus_late
    assert "TODO2_BOUND_EVIDENCE_KEEP" in prompt_plus_late
    assert "UNBOUND_RECORD_KEEP" in prompt_plus_late
    assert "verbose exploratory grep output for todo_fixture0001" not in prompt_plus_late


def test_canonical_option_decoder_ignores_legacy_nested_paths_and_enforces_host_erasure_safety(
    tmp_path: Path,
) -> None:
    """Verify legacy 6-path fallbacks are ignored and native Codex resume fails closed without claiming savings."""
    from loopx.control_plane.turn_driver.executor import run_loopx_turn_once
    from loopx.control_plane.turn_driver.todo_unit_settlement import extract_semantic_unit_fold_option

    assert extract_semantic_unit_fold_option({
        "epoch_prefetch": {"semantic_unit_fold": {"enabled": True}},
        "decision_capture_payload": {
            "semantic_unit_fold": {"enabled": True},
            "epoch_prefetch": {"semantic_unit_fold": {"enabled": True}},
        },
    }) is None
    assert extract_semantic_unit_fold_option({"semantic_unit_fold": {"enabled": True, "min_net_savings_tokens": 96}}) == {
        "enabled": True,
        "min_net_savings_tokens": 96,
        "quiescent_boundary": True,
        "replace_exploratory_context": True,
        "tokenizer_encoding": "o200k_base",
    }

    project, runtime, registry = _write_live_fixture(tmp_path, provider="sqlite")
    route = ["--registry", str(registry), "--runtime-root", str(runtime)]
    plan_resume = _plan_turn(route, "turn-native-resume-1")
    plan_resume["session"] = {
        **dict(plan_resume.get("session") or {}),
        "action": "resume",
        "context_policy": {
            **dict((plan_resume.get("session") or {}).get("context_policy") or {}),
            "mode": "resume",
        },
    }
    seen_resume: list[dict] = []
    cb_resume = _completion_callbacks("todo_fixture0001", seen_resume, result_kind="validated_completion")
    bloat = "verbose exploratory native resume payload " * 220
    res = run_loopx_turn_once(
        plan_resume,
        project=project,
        runtime_root=runtime,
        goal_id="loopx-turn-fixture",
        timeout_seconds=10.0,
        execute=True,
        semantic_unit_fold={
            "enabled": True,
            "todo_id": "todo_fixture0001",
            "context_epoch": "epoch-native-resume-1",
            "parent_prefix": {"goal_policy": "preserve"},
            "exploratory_context": [{"todo_id": "todo_fixture0001", "step": 1, "output": bloat}],
            "baseline_text": bloat,
            "forced_session_mode": "resume_locked",
        },
        **cb_resume,
    )
    assert res["ok"] is True
    fold_out = res.get("semantic_unit_fold") or {}
    assert fold_out.get("operator") == "KeepRaw"
    assert fold_out.get("fallback_reason") == "native_resume_retains_history"
    assert fold_out.get("net_savings_tokens") is None
    assert fold_out.get("amortized_net_savings_tokens") is None


@pytest.mark.parametrize("provider", ["file"])
def test_legacy_python_float_receipt_digest_parity_across_file_and_sqlite(
    tmp_path: Path, provider: str,
) -> None:
    """Legacy receipts written with Python float JSON (1.0 / 1e-05) fold cleanly on upgrade while tamper still fails."""
    import hashlib

    from loopx.control_plane.turn_driver.todo_unit_settlement import (
        SEMANTIC_UNIT_STORE_SCHEMA,
        _save_store_state,
        _store_paths,
    )

    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    route = ["--registry", str(registry), "--runtime-root", str(runtime)]
    goal_id = "loopx-turn-fixture"
    agent_id = "codex-fixture"
    context_epoch = f"epoch-legacy-float-{provider}"

    bloat_suffix = "legacy python float exploratory trace output for todo_fixture0001 " * 240
    parent_prefix: dict[str, object] = {
        "goal_policy": "preserve legacy float Q verbatim",
        "weight": 1.0,
        "eps": 1e-5,
    }
    covered_a1: dict[str, object] = {
        "todo_id": "todo_fixture0001",
        "step": 1.0,
        "score": 1.0,
        "output": bloat_suffix,
    }

    def legacy_stable_json(value: object) -> str:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    def legacy_sha256(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    legacy_prefix_digest = legacy_sha256(
        legacy_stable_json(
            {
                "goal_id": goal_id,
                "agent_id": agent_id,
                "context_epoch": context_epoch,
                "parent_prefix": parent_prefix,
                "retained_items": [],
            }
        )
    )
    legacy_covered_digests = [legacy_sha256(legacy_stable_json(covered_a1))]
    source_ref = _write_source_file(tmp_path / "legacy-src-combined.json", '{"ok":true}\n')
    legacy_receipt = {
        "schema_version": "loopx_semantic_unit_fold_swap_v0",
        "enabled": True,
        "operator": "FoldToReceipt",
        "status": "committed",
        "fallback_reason": None,
        "trust_level": "tool",
        "preserves_raw_state": False,
        "preserves_prefix_kv": True,
        "todo_id": "todo_fixture0001",
        "turn_instance_id": "turn-legacy-1",
        "context_epoch": context_epoch,
        "prefix_digest": legacy_prefix_digest,
        "reclaim_range": [1, 2],
        "receipt_mu": {
            "trust_level": "tool",
            "todo_id": "todo_fixture0001",
            "completion_receipt_id": "ev-legacy-1",
            "sha256": "c" * 64,
            "turn_instance_id": "turn-legacy-1",
            "context_epoch": context_epoch,
            "prefix_digest": legacy_prefix_digest,
            "reclaim_range": [1, 2],
            "exit_code": 0,
            "failure_facts": ["legacy failure fact"],
            "open_obligations": ["legacy obligation"],
            "source_ref": source_ref,
        },
        "obs_next_cmd": None,
        "replacement_text": (
            "[Semantic-Unit Fold Receipt mu | trust=tool]\n"
            f"todo_id: todo_fixture0001\ncontext_epoch: {context_epoch}\n"
            f"prefix_digest: {legacy_prefix_digest}"
        ),
        "preserved_failure_facts": ["legacy failure fact"],
        "preserved_open_obligations": ["legacy obligation"],
        "receipt_sha256": "d" * 64,
        "min_net_savings_tokens": 64,
        "covered_exploratory_digests": legacy_covered_digests,
    }

    # Persist the legacy-encoded committed fold directly into File & SQLite stores.
    scope_key = f"turn_driver:{goal_id}:{agent_id}:{context_epoch}"
    goal_state_root = runtime / "goals" / goal_id
    file_path, sqlite_path = _store_paths(goal_state_root, scope_key)
    _save_store_state(
        file_path,
        sqlite_path,
        scope_key,
        {
            "schema_version": SEMANTIC_UNIT_STORE_SCHEMA,
            "scope_key": scope_key,
            "anchors": {},
            "folds": {f"todo_fixture0001:turn-legacy-1:ev-legacy-1:{context_epoch}": legacy_receipt},
            "latest_committed_fold": legacy_receipt,
        },
    )

    added = add_goal_todo(
        registry_path=registry,
        runtime_root_arg=str(runtime),
        goal_id=goal_id,
        role="agent",
        text="Verify Turn 2 folds legacy float receipt cleanly.",
        priority="P1",
    )
    todo2_id = str(added["todo"]["todo_id"])
    complete_goal_todo(
        registry_path=registry,
        runtime_root_arg=str(runtime),
        goal_id=goal_id,
        todo_id="todo_fixture0001",
        agent_id=agent_id,
        evidence="Legacy Turn 1 completed.",
    )

    todo2_item = {"todo_id": todo2_id, "step": 0, "ratio": 1.0, "output": "keep todo2 float"}
    seen_ok: list[dict] = []
    res_ok = run_loopx_turn_once(
        _plan_turn(route, "turn-legacy-upgrade-ok", todo_id=todo2_id),
        project=project,
        runtime_root=runtime,
        goal_id=goal_id,
        timeout_seconds=10.0,
        execute=True,
        semantic_unit_fold={
            "enabled": True,
            "todo_id": todo2_id,
            "context_epoch": context_epoch,
            "parent_prefix": parent_prefix,
            "exploratory_context": [covered_a1, todo2_item],
            "min_net_savings_tokens": 64,
        },
        **_completion_callbacks(todo2_id, seen_ok, result_kind="validated_progress"),
    )
    assert res_ok["ok"] is True
    assert len(seen_ok) == 1
    delivered_ok = seen_ok[0]
    assert delivered_ok["semantic_unit_fold"]["operator"] == "FoldToReceipt"
    assert delivered_ok["semantic_unit_fold"]["prefix_digest"] == legacy_prefix_digest
    delivered_exp = delivered_ok["exploratory_context"]
    assert all(not (isinstance(row, Mapping) and row.get("output") == bloat_suffix) for row in delivered_exp)
    retained_todo2 = [row for row in delivered_exp if isinstance(row, Mapping) and row.get("todo_id") == todo2_id]
    assert len(retained_todo2) == 1
    assert type(retained_todo2[0]["ratio"]) is float

    # Genuine tamper (int 1 vs float 1.0 in prefix, and value drift 1.0 -> 2.0 in covered_exploratory) MUST still fail closed!
    for label, tampered_prefix, tampered_a1, expected_reason in (
        ("prefix-int", {**parent_prefix, "weight": 1}, covered_a1, "prefix_digest_mismatch"),
        ("covered-val", parent_prefix, {**covered_a1, "score": 2.0}, "source_digest_mismatch"),
    ):
        seen_tamper: list[dict] = []
        res_tamper = run_loopx_turn_once(
            _plan_turn(route, f"turn-legacy-tamper-{label}", todo_id=todo2_id),
            project=project,
            runtime_root=runtime,
            goal_id=goal_id,
            timeout_seconds=10.0,
            execute=True,
            semantic_unit_fold={
                "enabled": True,
                "todo_id": todo2_id,
                "context_epoch": context_epoch,
                "parent_prefix": tampered_prefix,
                "exploratory_context": [tampered_a1, todo2_item],
                "min_net_savings_tokens": 64,
            },
            **_completion_callbacks(todo2_id, seen_tamper, result_kind="validated_progress"),
        )
        assert res_tamper["ok"] is True
        fold_tamper = seen_tamper[0]["semantic_unit_fold"]
        assert fold_tamper["operator"] == "KeepRaw"
        assert fold_tamper["fallback_reason"] == expected_reason
        assert seen_tamper[0]["exploratory_context"] == [tampered_a1, todo2_item]


@pytest.mark.parametrize("provider", ["file"])
def test_bound_codex_cli_resume_cannot_spoof_surface_replace_or_phantom_savings(
    tmp_path: Path, provider: str,
) -> None:
    """Bound codex-cli resume dispatch must stay KeepRaw with 0 savings even if surface_op=replace is configured."""
    from loopx.control_plane.turn_driver.codex_cli import build_oar_codex_session_params

    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    route = ["--registry", str(registry), "--runtime-root", str(runtime)]
    goal_id = "loopx-turn-fixture"
    # Give the positive case room for variable Turn metadata and cold prefill.
    # The same span must still fail the 10,000-token gate below.
    bloat = "verbose exploratory native resume payload " * 360
    turn1_exp = [{"todo_id": "todo_fixture0001", "step": 1, "output": bloat}]

    # 1. Settlement probe under bound codex-cli resume with surface_op=replace (and spoofed config overrides):
    #    MUST remain KeepRaw with zero phantom savings and NEVER emit in_session_surface_replace.
    plan_resume_1 = _plan_turn(route, "turn-bound-resume-settle")
    plan_resume_1["session"] = {
        **dict(plan_resume_1.get("session") or {}),
        "action": "resume",
        "binding_status": "compatible",
        "context_policy": {
            **dict((plan_resume_1.get("session") or {}).get("context_policy") or {}),
            "mode": "resume",
        },
    }
    seen_resume_1: list[dict] = []
    res_resume_1 = run_loopx_turn_once(
        plan_resume_1,
        project=project,
        runtime_root=runtime,
        goal_id=goal_id,
        timeout_seconds=10.0,
        execute=True,
        semantic_unit_fold={
            "enabled": True,
            "todo_id": "todo_fixture0001",
            "context_epoch": "epoch-bound-resume-1",
            "parent_prefix": {"goal_policy": "preserve"},
            "exploratory_context": turn1_exp,
            "baseline_text": bloat,
            "surface_op": "replace",
            "iteration_context": "fresh",
            "host_id": "dsh",
            "supported_capabilities": ["in_tree_span_fold"],
        },
        **_completion_callbacks("todo_fixture0001", seen_resume_1, result_kind="validated_completion"),
    )
    assert res_resume_1["ok"] is True
    fold_resume_1 = res_resume_1["semantic_unit_fold"]
    assert fold_resume_1["operator"] == "KeepRaw"
    assert fold_resume_1["fallback_reason"] == "native_resume_retains_history"
    assert fold_resume_1["history_erasure_mode"] == "retain_native_keep_raw"
    assert fold_resume_1["net_savings_tokens"] is None
    assert fold_resume_1["amortized_net_savings_tokens"] is None
    assert fold_resume_1["bytes_saved"] == 0

    # 2. Fresh start_new session on codex-cli commits FoldToReceipt as fresh_session_boundary
    #    (never claiming in_session_surface_replace even if surface_op=replace is configured).
    plan_fresh_1 = _plan_turn(route, "turn-fresh-commit-1")
    assert plan_fresh_1["session"]["action"] == "start_new"
    seen_fresh_1: list[dict] = []
    res_fresh_1 = run_loopx_turn_once(
        plan_fresh_1,
        project=project,
        runtime_root=runtime,
        goal_id=goal_id,
        timeout_seconds=10.0,
        execute=True,
        semantic_unit_fold={
            "enabled": True,
            "todo_id": "todo_fixture0001",
            "context_epoch": "epoch-bound-resume-2",
            "parent_prefix": {"goal_policy": "preserve"},
            "exploratory_context": turn1_exp,
            "baseline_text": bloat,
            "surface_op": "replace",
            "min_net_savings_tokens": 64,
        },
        **_completion_callbacks("todo_fixture0001", seen_fresh_1, result_kind="validated_completion"),
    )
    assert res_fresh_1["ok"] is True
    fold_fresh_1 = res_fresh_1["semantic_unit_fold"]
    assert fold_fresh_1["operator"] == "FoldToReceipt"
    assert fold_fresh_1["history_erasure_mode"] == "fresh_session_boundary"

    added = add_goal_todo(
        registry_path=registry,
        runtime_root_arg=str(runtime),
        goal_id=goal_id,
        role="agent",
        text="Verify Turn 2 bound resume rejects surface_op=replace.",
        priority="P1",
    )
    todo2_id = str(added["todo"]["todo_id"])
    complete_goal_todo(
        registry_path=registry,
        runtime_root_arg=str(runtime),
        goal_id=goal_id,
        todo_id="todo_fixture0001",
        agent_id="codex-fixture",
        evidence="Todo 1 committed via fresh session boundary.",
    )

    # 3. Turn 2 with a bound codex-cli resume plan + surface_op=replace separates:
    #    - external-observation-only (no inline covered copy): stays KeepRaw (native_resume_retains_history, 0 savings)
    #    - digest-verified inline covered copy: enters render-cost gate, folds inline copy on positive net savings,
    #      and stays honest (`history_erasure_mode == "retain_native_keep_raw"`, never `in_session_surface_replace`).
    params = build_oar_codex_session_params(
        project=project, sandbox="read-only", model=None, reasoning_effort=None,
        session_id="sess-bound-resume-1", result_schema={}, mcp_server=None,
        mcp_turn_environment={}, write_directory=None, executable_path="codex",
    )
    assert params["resume"] == "sess-bound-resume-1" and params["permissionMode"] == "read_only"

    def _run_bound_resume_turn2(
        label: str,
        exp_payload: list[dict[str, object]] | None,
        *,
        min_net_savings_tokens: int = 64,
    ) -> dict[str, object]:
        plan_resume_2 = _plan_turn(route, f"turn-bound-resume-2-{label}", todo_id=todo2_id)
        plan_resume_2["session"] = {
            **dict(plan_resume_2.get("session") or {}),
            "action": "resume",
            "binding_status": "compatible",
            "context_policy": {
                **dict((plan_resume_2.get("session") or {}).get("context_policy") or {}),
                "mode": "resume",
            },
        }
        seen_resume_2: list[dict] = []
        fold_opt_2: dict[str, object] = {
            "enabled": True,
            "todo_id": todo2_id,
            "context_epoch": "epoch-bound-resume-2",
            "parent_prefix": {"goal_policy": "preserve"},
            "surface_op": "replace",
            "iteration_context": "fresh",
            "host_id": "dsh",
            "min_net_savings_tokens": min_net_savings_tokens,
        }
        if exp_payload is not None:
            fold_opt_2["exploratory_context"] = exp_payload
        res_resume_2 = run_loopx_turn_once(
            plan_resume_2,
            project=project,
            runtime_root=runtime,
            goal_id=goal_id,
            timeout_seconds=10.0,
            execute=True,
            semantic_unit_fold=fold_opt_2,
            **_completion_callbacks(todo2_id, seen_resume_2, result_kind="validated_progress"),
        )
        assert res_resume_2["ok"] is True
        return seen_resume_2[0]

    # 3a. External-observation-only (no inline covered copy) MUST stay KeepRaw with 0 savings.
    delivered_ext = _run_bound_resume_turn2("no-inline", None)
    fold_ext = delivered_ext["semantic_unit_fold"]
    assert fold_ext["operator"] == "KeepRaw"
    assert fold_ext["fallback_reason"] == "native_resume_retains_history"
    assert fold_ext["history_erasure_mode"] == "retain_native_keep_raw"
    assert fold_ext["bytes_saved"] == 0
    assert fold_ext["net_savings_tokens"] is None

    # 3b. Verified inline covered exploration enters the render-cost gate and folds cleanly on positive net savings.
    inline_exp = [*turn1_exp, {"todo_id": todo2_id, "step": 0, "output": "todo2 note"}]
    delivered_inline = _run_bound_resume_turn2("with-inline", inline_exp)
    fold_inline = delivered_inline["semantic_unit_fold"]
    assert isinstance(fold_inline, Mapping)
    assert fold_inline["operator"] == "FoldToReceipt"
    assert fold_inline["history_erasure_mode"] == "retain_native_keep_raw"
    assert int(fold_inline["rendered_prompt_delivered_bytes"]) < int(fold_inline["rendered_prompt_baseline_bytes"])
    assert int(fold_inline["rendered_prompt_delta_bytes"]) < 0
    assert int(fold_inline["net_savings_tokens"]) > 0
    assert 64 <= int(fold_inline["amortized_net_savings_tokens"]) < 10_000
    delivered_inline_exp = delivered_inline["exploratory_context"]
    assert isinstance(delivered_inline_exp, list)
    assert all(not (isinstance(row, Mapping) and row.get("output") == bloat) for row in delivered_inline_exp)
    assert any(isinstance(row, Mapping) and row.get("todo_id") == todo2_id for row in delivered_inline_exp)
    assert any(
        isinstance(row, Mapping) and row.get("replaced_by_semantic_unit_fold") is True
        for row in delivered_inline_exp
    )

    # 3c. Verified inline copy that fails the render-cost gate still rolls back atomically to KeepRaw.
    delivered_inline_gate_reject = _run_bound_resume_turn2(
        "with-inline-gate-reject",
        inline_exp,
        min_net_savings_tokens=10_000,
    )
    fold_inline_reject = delivered_inline_gate_reject["semantic_unit_fold"]
    assert isinstance(fold_inline_reject, Mapping)
    assert fold_inline_reject["operator"] == "KeepRaw"
    assert fold_inline_reject["fallback_reason"] == "negative_net_savings"
    assert fold_inline_reject["bytes_saved"] == 0
    assert delivered_inline_gate_reject["exploratory_context"] == inline_exp


def test_todo_unit_settlement_prompt_gate_converges_across_digit_width_crossings(
    tmp_path: Path,
) -> None:
    """Crossing numeric telemetry digit widths (e.g. amort 96->103 or delivered bytes 9999->10005) must still converge."""
    from loopx.control_plane.turn_driver.todo_unit_settlement import (
        commit_turn_semantic_unit_fold_after_settlement,
        prepare_turn_semantic_unit_context,
    )

    root = tmp_path / "a"
    root.mkdir()
    jp = root / "turn1.json"
    plan = {
        "host": {"kind": "dsh", "supported_capabilities": ["in_tree_span_fold"]},
        "session": {"action": "start_new", "context_epoch": "ep1", "cwd": str(root)},
    }
    bloat = " ".join(f"verified-trace-{i}-module-boundary-diagnostic-check" for i in range(260))
    prefix = {"goal_policy": "preserve Q while proving fixed point convergence"}
    item1 = {"todo_id": "t1", "step": 1, "output": bloat}
    opts1 = {
        "host": "dsh",
        "semantic_unit_fold": {
            "enabled": True,
            "todo_id": "t1",
            "turn_instance_id": "turn1",
            "context_epoch": "ep1",
            "parent_prefix": prefix,
            "baseline_text": bloat,
            "surface_op": "replace",
        },
    }
    _, req1 = prepare_turn_semantic_unit_context(
        plan=plan,
        request={"parent_prefix": prefix, "exploratory_context": [item1]},
        journal_path=jp,
        goal_id="g1",
        agent_id="a1",
        turn_key="tk1",
        settlement_lineage={"todo_id": "t1", "turn_instance_id": "turn1"},
        options=opts1,
        existing_journal=None,
        needs_host=True,
    )
    commit_turn_semantic_unit_fold_after_settlement(
        settled={"ok": True, "status": "committed", "effects": {"quota_spent": True}},
        result={"result_kind": "validated_completion", "summary": "ok"},
        journal={"request": req1, "writeback": {"ok": True, "completion": {"event_id": "evt1"}}},
        plan=plan,
        journal_path=jp,
        goal_id="g1",
        agent_id="a1",
        turn_key="tk1",
        settlement_lineage={"todo_id": "t1", "turn_instance_id": "turn1"},
        options=opts1,
    )

    def _renderer(payload: dict[str, object]) -> str:
        return json.dumps(payload, sort_keys=True)

    for pad_tokens in (300, 900, 950):
        pad = " ".join(f"tok-{k}" for k in range(pad_tokens))
        t2_req_in = {
            "parent_prefix": {**prefix, "pad": pad},
            "exploratory_context": [item1, {"todo_id": "t2", "step": 0, "output": "fresh"}],
        }
        meta2, req2 = prepare_turn_semantic_unit_context(
            plan=plan,
            request=t2_req_in,
            journal_path=jp,
            goal_id="g1",
            agent_id="a1",
            turn_key=f"tk2-{pad_tokens}",
            settlement_lineage={"todo_id": "t2", "turn_instance_id": f"turn2-{pad_tokens}"},
            options={
                "host": "dsh",
                "host_input_renderer": _renderer,
                "semantic_unit_fold": {
                    "enabled": True,
                    "todo_id": "t2",
                    "context_epoch": "ep1",
                    "parent_prefix": prefix,
                    "surface_op": "replace",
                },
            },
            existing_journal=None,
            needs_host=True,
        )
        fold2 = (meta2 or {}).get("semantic_unit_fold") or {}
        assert fold2.get("operator") == "FoldToReceipt", f"pad_tokens={pad_tokens} fell back: {fold2}"
        assert fold2.get("net_savings_tokens", 0) > 0
        assert fold2.get("rendered_prompt_delivered_bytes") == len(_renderer(req2).encode("utf-8"))


def test_epoch_prefetch_prompt_gate_converges_across_digit_width_crossing() -> None:
    """EpochReset prompt-gate must measure after injecting delivered audit fields and converge cleanly."""
    from loopx.control_plane.turn_driver.epoch_prefetch import (
        DEFAULT_TOKENIZER_ENCODING,
        apply_turn_epoch_prefetch_to_request,
        count_verifiable_tokens,
    )

    receipt = {
        "schema_version": "loopx_epoch_prefetch_receipt_v0",
        "operator": "EpochReset",
        "status": "hydrated",
        "trust_level": "tool",
        "context_epoch": "ep1",
        "hydrated_text": "compact-summary",
        "bytes_saved": 0,
        "command_exit_code": 0,
        "reclaim_range": [0, 1],
    }

    def _renderer(payload: dict[str, object]) -> str:
        return json.dumps(payload, sort_keys=True)

    # 1. Counterexample from 950B full-JSON renderer: once delivered audit fields are serialized,
    #    the candidate costs MORE tokens than raw input -> must fail closed to KeepRaw (zero phantom savings).
    txt_950 = ("tok " * (950 // 4)) + ("a" * (950 % 4))
    req_950 = {"parent_prefix": {"goal": "fixed-point"}, "exploratory_context": [txt_950]}
    out_950 = apply_turn_epoch_prefetch_to_request(
        req_950,
        receipt,
        replace_exploratory_context=True,
        epoch_prefetch={"min_net_savings_tokens": 1, "amortize_cold_prefill_ratio": 0.0},
        host="dsh",
        host_input_renderer=_renderer,
    )
    ep_950 = out_950["epoch_prefetch"]
    assert ep_950["operator"] == "KeepRaw"
    assert ep_950["fallback_reason"] == "negative_net_savings"

    # 2. Positive payloads where net savings remain positive after injecting all delivered audit fields:
    #    must converge cleanly to EpochReset and match independently recounted delivered bytes & tokens.
    for pad in (1400, 2400):
        txt = ("tok " * (pad // 4)) + ("a" * (pad % 4))
        req = {"parent_prefix": {"goal": "fixed-point"}, "exploratory_context": [txt]}
        out = apply_turn_epoch_prefetch_to_request(
            req,
            receipt,
            replace_exploratory_context=True,
            epoch_prefetch={"min_net_savings_tokens": 1, "amortize_cold_prefill_ratio": 0.0},
            host="dsh",
            host_input_renderer=_renderer,
        )
        ep = out["epoch_prefetch"]
        assert ep["operator"] == "EpochReset", f"pad={pad} falsely fell back: {ep}"
        raw_rendered = _renderer(req)
        delivered_rendered = _renderer(out)
        raw_counted = count_verifiable_tokens(raw_rendered, encoding_name=DEFAULT_TOKENIZER_ENCODING)
        delivered_counted = count_verifiable_tokens(delivered_rendered, encoding_name=DEFAULT_TOKENIZER_ENCODING)
        assert raw_counted is not None and delivered_counted is not None
        raw_tokens, _ = raw_counted
        delivered_tokens, _ = delivered_counted
        assert ep["rendered_prompt_baseline_bytes"] == len(raw_rendered.encode("utf-8"))
        assert ep["rendered_prompt_delivered_bytes"] == len(delivered_rendered.encode("utf-8"))
        assert ep["rendered_prompt_delivered_tokens"] == delivered_tokens
        assert int(ep["bytes_saved"]) == len(raw_rendered.encode("utf-8")) - len(delivered_rendered.encode("utf-8"))
        assert int(ep["net_savings_tokens"]) == raw_tokens - delivered_tokens
        assert int(ep["net_savings_tokens"]) > 0


def test_prompt_gate_non_converging_renderer_still_fails_closed(tmp_path: Path) -> None:
    """A renderer that never stabilizes must still fail closed to KeepRaw(host_input_unmeasurable)."""
    from loopx.control_plane.turn_driver.epoch_prefetch import (
        _PROMPT_GATE_STABILIZATION_MAX_ITERATIONS,
        apply_turn_epoch_prefetch_to_request,
    )
    from loopx.control_plane.turn_driver.todo_unit_settlement import (
        commit_turn_semantic_unit_fold_after_settlement,
        prepare_turn_semantic_unit_context,
    )

    root = tmp_path / "diverge"
    root.mkdir()
    jp = root / "turn1.json"
    plan = {
        "host": {"kind": "dsh", "supported_capabilities": ["in_tree_span_fold"]},
        "session": {"action": "start_new", "context_epoch": "ep1", "cwd": str(root)},
    }
    bloat = " ".join(f"verified-trace-{i}-module-boundary-diagnostic-check" for i in range(260))
    prefix = {"goal_policy": "fail closed on non-converging renderer"}
    item1 = {"todo_id": "t1", "step": 1, "output": bloat}
    opts1 = {
        "host": "dsh",
        "semantic_unit_fold": {
            "enabled": True,
            "todo_id": "t1",
            "turn_instance_id": "turn1",
            "context_epoch": "ep1",
            "parent_prefix": prefix,
            "baseline_text": bloat,
            "surface_op": "replace",
        },
    }
    _, req1 = prepare_turn_semantic_unit_context(
        plan=plan,
        request={"parent_prefix": prefix, "exploratory_context": [item1]},
        journal_path=jp,
        goal_id="g1",
        agent_id="a1",
        turn_key="tk1",
        settlement_lineage={"todo_id": "t1", "turn_instance_id": "turn1"},
        options=opts1,
        existing_journal=None,
        needs_host=True,
    )
    commit_turn_semantic_unit_fold_after_settlement(
        settled={"ok": True, "status": "committed", "effects": {"quota_spent": True}},
        result={"result_kind": "validated_completion", "summary": "ok"},
        journal={"request": req1, "writeback": {"ok": True, "completion": {"event_id": "evt1"}}},
        plan=plan,
        journal_path=jp,
        goal_id="g1",
        agent_id="a1",
        turn_key="tk1",
        settlement_lineage={"todo_id": "t1", "turn_instance_id": "turn1"},
        options=opts1,
    )

    render_calls = 0

    def _diverging_renderer(payload: dict[str, object]) -> str:
        nonlocal render_calls
        render_calls += 1
        return f"call-{render_calls}:" + json.dumps(payload, sort_keys=True)

    meta2, _ = prepare_turn_semantic_unit_context(
        plan=plan,
        request={"parent_prefix": prefix, "exploratory_context": [item1, {"todo_id": "t2", "step": 0, "output": "fresh"}]},
        journal_path=jp,
        goal_id="g1",
        agent_id="a1",
        turn_key="tk2-diverge",
        settlement_lineage={"todo_id": "t2", "turn_instance_id": "turn2-diverge"},
        options={
            "host": "dsh",
            "host_input_renderer": _diverging_renderer,
            "semantic_unit_fold": {
                "enabled": True,
                "todo_id": "t2",
                "context_epoch": "ep1",
                "parent_prefix": prefix,
                "surface_op": "replace",
            },
        },
        existing_journal=None,
        needs_host=True,
    )
    fold2 = (meta2 or {}).get("semantic_unit_fold") or {}
    assert fold2.get("operator") == "KeepRaw"
    assert fold2.get("fallback_reason") == "host_input_unmeasurable"
    assert render_calls <= _PROMPT_GATE_STABILIZATION_MAX_ITERATIONS + 3

    ep_calls = 0

    def _diverging_ep_renderer(payload: dict[str, object]) -> str:
        nonlocal ep_calls
        ep_calls += 1
        return f"ep-{ep_calls}:" + json.dumps(payload, sort_keys=True)

    ep_out = apply_turn_epoch_prefetch_to_request(
        {"parent_prefix": prefix, "exploratory_context": [bloat]},
        {
            "schema_version": "loopx_epoch_prefetch_receipt_v0",
            "operator": "EpochReset",
            "status": "hydrated",
            "trust_level": "tool",
            "context_epoch": "ep1",
            "hydrated_text": "compact-summary",
            "bytes_saved": 0,
            "command_exit_code": 0,
            "reclaim_range": [0, 1],
        },
        replace_exploratory_context=True,
        epoch_prefetch={"min_net_savings_tokens": 1, "amortize_cold_prefill_ratio": 0.0},
        host="dsh",
        host_input_renderer=_diverging_ep_renderer,
    )
    assert ep_out["epoch_prefetch"]["operator"] == "KeepRaw"
    assert ep_out["epoch_prefetch"]["fallback_reason"] == "host_input_unmeasurable"
    assert ep_calls <= (_PROMPT_GATE_STABILIZATION_MAX_ITERATIONS * 2) + 4


def _run_byoc_operator_subprocess(domain_state: dict[str, object], *, configured_store: str) -> dict[str, object]:
    import os
    import subprocess
    import sys

    operator_path = Path(__file__).resolve().parents[2] / "examples" / "byoc-domain-operator-template" / "loopx-byoc-operator"
    env = {**os.environ, "LOOPX_BYOC_EXAMPLE_STORE_ID": configured_store}
    req_json = json.dumps({"schema_version": "byoc_domain_operator_example_v0", "domain_state": domain_state})
    completed = subprocess.run(
        [sys.executable, str(operator_path)],
        input=req_json,
        text=True,
        capture_output=True,
        env=env,
        check=True,
    )
    return json.loads(completed.stdout)


@pytest.mark.parametrize("provider", ["sqlite"])
def test_verifier_gate_blocks_ordinary_receipt_and_accepts_real_byoc_domain_operator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """Verify S1 counterexample closure and real BYOC Domain Operator -> VerifiedScopeIdentity fold path."""
    from loopx.control_plane.quota.turn_envelope import normalize_external_verifier_scope_receipt
    from loopx.control_plane.turn_driver import semantic_unit_hook as hook_mod

    configured_store = "postgresql:0123456789abcdef0123456789abcdef"
    private_order = "order-private-vt-88"
    passed_provider = _run_byoc_operator_subprocess(
        {"order": private_order, "requested": 4, "reserved": 10, "store_identity": configured_store},
        configured_store=configured_store,
    )
    assert passed_provider["ok"] is True
    assert passed_provider["accepted"] is True
    candidate_sha = str(passed_provider["candidate_sha"])

    failed_provider = _run_byoc_operator_subprocess(
        {"order": private_order, "requested": 15, "reserved": 10, "store_identity": configured_store},
        configured_store=configured_store,
    )
    assert failed_provider["ok"] is True
    assert failed_provider["accepted"] is False
    failed_sha = str(failed_provider["candidate_sha"])

    acceptance_digest = "d" * 64
    base_refs = {
        "receipt_ref": "verifier:byoc:receipt:real1",
        "oracle_evidence_ref": "verifier:byoc:oracle:real1",
        "source_ref": "capture:byoc:raw:real1",
        "summary_ref": "capture:byoc:summary:real1",
        "counterexample_ref": "verifier:byoc:counterexample:real1",
    }
    passed_identity = {
        "goal_id": "loopx-turn-fixture",
        "todo_id": "todo_fixture0001",
        "parent_epoch_ref": "epoch-vt-real-1",
        "child_scope_ref": "scope:byoc:1",
        "candidate_sha": candidate_sha,
        "acceptance_digest": acceptance_digest,
        "verifier_version": "loopx-byoc-operator-example:0.1.0",
    }

    # 1. Direct TS bridge normalization check (zero private DomainState leak).
    norm_ok = normalize_external_verifier_scope_receipt(
        identity=passed_identity,
        provider_result=passed_provider,
        evidence_refs=base_refs,
    )
    assert norm_ok["ok"] is True
    assert norm_ok["verdict"] == "passed"
    assert private_order not in json.dumps(norm_ok)
    assert configured_store not in json.dumps(norm_ok)

    # 2. S1 counterexample on real run_loopx_turn_once: ordinary completion_receipt (exit_code=0)
    #    with verifier_gate={"enabled": True} and NO VerifierScopeReceipt must fail closed to KeepRaw
    #    and must NOT spawn obs_next_cmd.
    obs_spawns: list[list[str]] = []
    orig_exec = hook_mod.run_bounded_prefetch_subprocess

    def spy_exec(argv: list[str], *, timeout_ms: int, max_output_bytes: int, cwd: str | None = None) -> Mapping[str, object]:
        obs_spawns.append(list(argv))
        return orig_exec(argv, timeout_ms=timeout_ms, max_output_bytes=max_output_bytes, cwd=cwd)

    monkeypatch.setattr(hook_mod, "run_bounded_prefetch_subprocess", spy_exec)

    next_obs = tmp_path / f"vt-obs-{provider}.txt"
    next_obs.write_text("VT_NEXT_OBS=verified\n", encoding="utf-8")
    bloat_suffix = "verbose exploratory reasoning trace for verifier gate test " * 260
    shared_prefix = {"goal_policy": "preserve Q across verified folds"}

    proj_s1, rt_s1, reg_s1 = _write_live_fixture(tmp_path / f"s1-{provider}", provider=provider)
    route_s1 = ["--registry", str(reg_s1), "--runtime-root", str(rt_s1)]
    seen_s1: list[dict] = []
    res_s1 = run_loopx_turn_once(
        _plan_turn(route_s1, "turn-vt-s1-1"),
        project=proj_s1,
        runtime_root=rt_s1,
        goal_id="loopx-turn-fixture",
        timeout_seconds=10.0,
        execute=True,
        semantic_unit_fold={
            "enabled": True,
            "todo_id": "todo_fixture0001",
            "context_epoch": "epoch-vt-real-1",
            "parent_prefix": shared_prefix,
            "exploratory_context": [{"todo_id": "todo_fixture0001", "step": 1, "output": bloat_suffix}],
            "baseline_text": bloat_suffix,
            "obs_next_cmd": {"command": ["cat", str(next_obs)], "max_output_bytes": 4096},
            "verifier_gate": {"enabled": True},
        },
        **_completion_callbacks("todo_fixture0001", seen_s1, result_kind="validated_completion"),
    )
    assert res_s1["ok"] is True
    assert res_s1["semantic_unit_fold"]["operator"] == "KeepRaw"
    assert res_s1["semantic_unit_fold"]["fallback_reason"] == "missing_verifier_receipt"
    assert obs_spawns == [], "S1 counterexample must not spawn obs_next_cmd when verifier receipt is absent"

    # 3. Real failed BYOC allocation verdict rolls back to KeepRaw with counterexample_ref preserved.
    proj_fail, rt_fail, reg_fail = _write_live_fixture(tmp_path / f"fail-{provider}", provider=provider)
    route_fail = ["--registry", str(reg_fail), "--runtime-root", str(rt_fail)]
    seen_fail: list[dict] = []
    res_fail = run_loopx_turn_once(
        _plan_turn(route_fail, "turn-vt-fail-1"),
        project=proj_fail,
        runtime_root=rt_fail,
        goal_id="loopx-turn-fixture",
        timeout_seconds=10.0,
        execute=True,
        semantic_unit_fold={
            "enabled": True,
            "todo_id": "todo_fixture0001",
            "context_epoch": "epoch-vt-real-1",
            "parent_prefix": shared_prefix,
            "exploratory_context": [{"todo_id": "todo_fixture0001", "step": 1, "output": bloat_suffix}],
            "baseline_text": bloat_suffix,
            "verifier_gate": {
                "enabled": True,
                "identity": {**passed_identity, "candidate_sha": failed_sha},
                "overlap": "low",
                "open_obligations": False,
                "evidence_refs": base_refs,
                "external_provider_result": failed_provider,
            },
        },
        **_completion_callbacks("todo_fixture0001", seen_fail, result_kind="validated_completion"),
    )
    assert res_fail["ok"] is True
    assert res_fail["semantic_unit_fold"]["operator"] == "KeepRaw"
    assert res_fail["semantic_unit_fold"]["fallback_reason"] == "verifier_verdict_failed"
    assert res_fail["semantic_unit_fold"]["verifier_gate"]["counterexample_ref"] == base_refs["counterexample_ref"]
    assert res_fail["semantic_unit_fold"]["verifier_gate"]["falsification_refs"] == ["check:allocation"]

    # 4. Real passed BYOC allocation verdict commits FoldToReceipt and swaps Turn 2 cleanly with 0 private leak.
    proj_ok, rt_ok, reg_ok = _write_live_fixture(tmp_path / f"ok-{provider}", provider=provider)
    route_ok = ["--registry", str(reg_ok), "--runtime-root", str(rt_ok)]
    seen_ok1: list[dict] = []
    res_ok1 = run_loopx_turn_once(
        _plan_turn(route_ok, "turn-vt-ok-1"),
        project=proj_ok,
        runtime_root=rt_ok,
        goal_id="loopx-turn-fixture",
        timeout_seconds=10.0,
        execute=True,
        semantic_unit_fold={
            "enabled": True,
            "todo_id": "todo_fixture0001",
            "context_epoch": "epoch-vt-real-1",
            "parent_prefix": shared_prefix,
            "exploratory_context": [{"todo_id": "todo_fixture0001", "step": 1, "output": bloat_suffix}],
            "baseline_text": bloat_suffix,
            "obs_next_cmd": {"command": ["cat", str(next_obs)], "max_output_bytes": 4096},
            "verifier_gate": {
                "enabled": True,
                "identity": passed_identity,
                "overlap": "low",
                "open_obligations": False,
                "evidence_refs": base_refs,
                "external_provider_result": passed_provider,
            },
        },
        **_completion_callbacks("todo_fixture0001", seen_ok1, result_kind="validated_completion"),
    )
    assert res_ok1["ok"] is True
    assert res_ok1["semantic_unit_fold"]["operator"] == "FoldToReceipt"
    assert res_ok1["semantic_unit_fold"]["verifier_gate"]["action"] == "FoldToReceipt"
    assert res_ok1["semantic_unit_fold"]["verifier_gate"]["receipt_ref"] == base_refs["receipt_ref"]
    assert len(obs_spawns) == 1

    added_ok = add_goal_todo(
        registry_path=reg_ok,
        runtime_root_arg=str(rt_ok),
        goal_id="loopx-turn-fixture",
        role="agent",
        text="Downstream todo after BYOC verified fold.",
        priority="P1",
    )
    todo2_ok = str(added_ok["todo"]["todo_id"])
    complete_goal_todo(
        registry_path=reg_ok,
        runtime_root_arg=str(rt_ok),
        goal_id="loopx-turn-fixture",
        todo_id="todo_fixture0001",
        agent_id="codex-fixture",
        evidence="BYOC verified.",
    )
    seen_ok2: list[dict] = []
    res_ok2 = run_loopx_turn_once(
        _plan_turn(route_ok, "turn-vt-ok-2", todo_id=todo2_ok),
        project=proj_ok,
        runtime_root=rt_ok,
        goal_id="loopx-turn-fixture",
        timeout_seconds=10.0,
        execute=True,
        semantic_unit_fold={
            "enabled": True,
            "todo_id": todo2_ok,
            "context_epoch": "epoch-vt-real-1",
            "parent_prefix": shared_prefix,
            "exploratory_context": [
                {"todo_id": "todo_fixture0001", "step": 1, "output": bloat_suffix},
                {"todo_id": todo2_ok, "step": 0, "output": "fresh todo2 note"},
            ],
            "min_net_savings_tokens": 64,
            "verifier_gate": {"enabled": True},
        },
        **_completion_callbacks(todo2_ok, seen_ok2, result_kind="validated_progress"),
    )
    assert res_ok2["ok"] is True
    delivered2 = seen_ok2[0]
    assert delivered2["semantic_unit_fold"]["operator"] == "FoldToReceipt"
    assert delivered2["semantic_unit_fold"]["verifier_gate"]["action"] == "FoldToReceipt"
    prompt2 = codex_cli_prompt(delivered2)
    assert "verifier_receipt_ref: verifier:byoc:receipt:real1" in prompt2
    assert "VT_NEXT_OBS=verified" in prompt2
    assert bloat_suffix not in prompt2
    assert private_order not in prompt2
    assert configured_store not in prompt2
    assert private_order not in json.dumps(delivered2["semantic_unit_fold"])
    assert configured_store not in json.dumps(delivered2["semantic_unit_fold"])


@pytest.mark.parametrize("provider", ["file"])
def test_verifier_gate_blocks_cached_replay_bypass_and_prevents_obs_spawn_on_gate_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """Ensure cached unverified replays cannot bypass verifier_gate and rejected gates skip obs_next_cmd."""
    from loopx.control_plane.turn_driver import semantic_unit_hook as hook_mod

    configured_store = "postgresql:0123456789abcdef0123456789abcdef"
    failed_provider = _run_byoc_operator_subprocess(
        {"order": "order-obs-reject", "requested": 20, "reserved": 10, "store_identity": configured_store},
        configured_store=configured_store,
    )
    passed_provider = _run_byoc_operator_subprocess(
        {"order": "order-obs-pass", "requested": 4, "reserved": 10, "store_identity": configured_store},
        configured_store=configured_store,
    )
    acceptance_digest = "d" * 64
    base_refs = {
        "receipt_ref": "verifier:byoc:receipt:obs1",
        "oracle_evidence_ref": "verifier:byoc:oracle:obs1",
        "source_ref": "capture:byoc:raw:obs1",
        "summary_ref": "capture:byoc:summary:obs1",
        "counterexample_ref": "verifier:byoc:counterexample:obs1",
    }

    obs_spawns: list[list[str]] = []
    orig_exec = hook_mod.run_bounded_prefetch_subprocess

    def spy_exec(argv: list[str], *, timeout_ms: int, max_output_bytes: int, cwd: str | None = None) -> Mapping[str, object]:
        obs_spawns.append(list(argv))
        return orig_exec(argv, timeout_ms=timeout_ms, max_output_bytes=max_output_bytes, cwd=cwd)

    monkeypatch.setattr(hook_mod, "run_bounded_prefetch_subprocess", spy_exec)

    next_obs = tmp_path / f"vt-reject-obs-{provider}.txt"
    next_obs.write_text("SHOULD_NOT_SPAWN=1\n", encoding="utf-8")
    bloat_suffix = "verbose exploratory reasoning trace for obs precheck " * 260
    shared_prefix = {"goal_policy": "preserve Q across obs precheck"}

    # 1. Failed BYOC allocation AND overlap="high" MUST NOT spawn obs_next_cmd.
    for variant_name, candidate_sha, overlap_val, ext_res, expected_reason in (
        ("failed_byoc", str(failed_provider["candidate_sha"]), "low", failed_provider, "verifier_verdict_failed"),
        ("high_overlap", str(passed_provider["candidate_sha"]), "high", passed_provider, "verifier_overlap_not_low"),
    ):
        proj, rt, reg = _write_live_fixture(tmp_path / f"{variant_name}-{provider}", provider=provider)
        route = ["--registry", str(reg), "--runtime-root", str(rt)]
        seen: list[dict] = []
        res = run_loopx_turn_once(
            _plan_turn(route, f"turn-obs-{variant_name}"),
            project=proj,
            runtime_root=rt,
            goal_id="loopx-turn-fixture",
            timeout_seconds=10.0,
            execute=True,
            semantic_unit_fold={
                "enabled": True,
                "todo_id": "todo_fixture0001",
                "context_epoch": "epoch-vt-obs-1",
                "parent_prefix": shared_prefix,
                "exploratory_context": [{"todo_id": "todo_fixture0001", "step": 1, "output": bloat_suffix}],
                "baseline_text": bloat_suffix,
                "obs_next_cmd": {"command": ["cat", str(next_obs)], "max_output_bytes": 4096},
                "verifier_gate": {
                    "enabled": True,
                    "identity": {
                        "goal_id": "loopx-turn-fixture",
                        "todo_id": "todo_fixture0001",
                        "parent_epoch_ref": "epoch-vt-obs-1",
                        "child_scope_ref": f"scope:{variant_name}",
                        "candidate_sha": candidate_sha,
                        "acceptance_digest": acceptance_digest,
                        "verifier_version": "loopx-byoc-operator-example:0.1.0",
                    },
                    "overlap": overlap_val,
                    "open_obligations": False,
                    "evidence_refs": base_refs,
                    "external_provider_result": ext_res,
                },
            },
            **_completion_callbacks("todo_fixture0001", seen, result_kind="validated_completion"),
        )
        assert res["ok"] is True
        assert res["semantic_unit_fold"]["operator"] == "KeepRaw"
        assert res["semantic_unit_fold"]["fallback_reason"] == expected_reason
        assert obs_spawns == [], f"{variant_name} must not spawn obs_next_cmd"

    # 2. Cached unverified FoldToReceipt in codex_context must NOT be replayed when verifier_gate is enabled.
    ctx_dir = tmp_path / f"codex-replay-guard-{provider}"
    ctx_dir.mkdir(mode=0o700)
    prefix_digest = "7" * 64
    source_ref = _write_source_file(tmp_path / f"replay-guard-{provider}.json", '{"status":"ok"}\n')
    codex_context._save(
        ctx_dir,
        {"session_id": "s-rg", "cwd": str(tmp_path), "context_epoch": "epoch-rg-1"},
    )
    codex_context.codex_context_hook(
        str(ctx_dir),
        {
            "session_id": "s-rg",
            "cwd": str(tmp_path),
            "hook_event_name": "PostToolUse",
            "semantic_unit_anchor": {
                "todo_id": "todo_rg_1",
                "turn_instance_id": "turn_rg_1",
                "anchor_step_index": 2,
                "anchor_surface_seq": 5,
                "prefix_digest": prefix_digest,
            },
        },
    )
    base_fold = {
        "enabled": True,
        "todo_id": "todo_rg_1",
        "turn_instance_id": "turn_rg_1",
        "prefix_digest": prefix_digest,
        "now_step_index": 8,
        "now_surface_seq": 16,
        "baseline_text": bloat_suffix,
        "completion_receipt": {
            "todo_id": "todo_rg_1",
            "completion_receipt_id": "cqr_rg_1",
            "exit_code": 0,
            "sha256": "8" * 64,
            "failure_facts": [],
            "open_obligations": [],
            "source_ref": source_ref,
        },
    }
    first_out = codex_context.codex_context_hook(
        str(ctx_dir),
        {
            "session_id": "s-rg",
            "cwd": str(tmp_path),
            "hook_event_name": "PostToolUse",
            "semantic_unit_fold": base_fold,
        },
    )
    assert first_out["hookSpecificOutput"]["semanticUnitFold"]["operator"] == "FoldToReceipt"

    gated_replay = codex_context.codex_context_hook(
        str(ctx_dir),
        {
            "session_id": "s-rg",
            "cwd": str(tmp_path),
            "hook_event_name": "PreCompact",
            "semantic_unit_fold": {**base_fold, "verifier_gate": {"enabled": True}},
        },
    )
    gated_fold = gated_replay["hookSpecificOutput"]["semanticUnitFold"]
    assert gated_fold["operator"] == "KeepRaw"
    assert gated_fold["fallback_reason"] == "missing_verifier_receipt"
    assert gated_fold["replayed"] is False


@pytest.mark.parametrize("provider", ["sqlite"])
def test_verifier_gate_same_ref_r1_to_r2_replay_and_projection_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """R1->R2 acceptance digest drift + failed verdict under identical receipt_ref must never replay R1 across Hook, settlement cache, or Turn 2 projection."""
    from loopx.control_plane.quota.turn_envelope import build_semantic_unit_fold_swap, record_semantic_unit_anchor
    from loopx.control_plane.turn_driver import semantic_unit_hook as hook_mod
    from loopx.control_plane.turn_driver.todo_unit_settlement import (
        commit_turn_semantic_unit_fold_after_settlement,
        prepare_turn_semantic_unit_context,
    )

    r1_digest = "1" * 64
    r2_digest = "2" * 64
    candidate_sha = "sha256:" + ("c" * 64)
    shared_receipt_ref = "verifier:shared:receipt:r1r2"
    shared_oracle_ref = "verifier:shared:oracle:r1r2"
    shared_source_ref = "capture:shared:raw:r1r2"
    r1_summary_ref = "capture:shared:summary:r1"
    r2_summary_ref = "capture:shared:summary:r2"
    r2_counterexample_ref = "verifier:shared:counterexample:r2"

    def make_identity(*, goal_id: str, todo_id: str, epoch: str, acceptance_digest: str) -> dict[str, str]:
        return {
            "goal_id": goal_id,
            "todo_id": todo_id,
            "parent_epoch_ref": epoch,
            "child_scope_ref": "scope:shared:1",
            "candidate_sha": candidate_sha,
            "acceptance_digest": acceptance_digest,
            "verifier_version": "verifier:r1r2:v1",
        }

    def make_passed_gate(identity: dict[str, str], *, summary_ref: str) -> dict[str, object]:
        return {
            "enabled": True,
            "identity": identity,
            "receipt_ref": shared_receipt_ref,
            "overlap": "low",
            "open_obligations": False,
            "receipt": {
                "identity": identity,
                "oracle_evidence_ref": shared_oracle_ref,
                "source_ref": shared_source_ref,
                "falsification_refs": [],
                "verdict": "passed",
                "summary_ref": summary_ref,
            },
            "evidence_records": [
                {"ref": shared_oracle_ref, "role": "oracle_evidence", "identity": identity},
                {"ref": shared_source_ref, "role": "source", "identity": identity},
                {"ref": summary_ref, "role": "summary", "identity": identity},
            ],
        }

    def make_failed_gate(identity: dict[str, str]) -> dict[str, object]:
        return {
            "enabled": True,
            "identity": identity,
            "receipt_ref": shared_receipt_ref,
            "overlap": "low",
            "open_obligations": False,
            "receipt": {
                "identity": identity,
                "oracle_evidence_ref": shared_oracle_ref,
                "source_ref": shared_source_ref,
                "falsification_refs": ["check:r2_regression"],
                "verdict": "failed",
                "counterexample_ref": r2_counterexample_ref,
            },
            "evidence_records": [
                {"ref": shared_oracle_ref, "role": "oracle_evidence", "identity": identity},
                {"ref": shared_source_ref, "role": "source", "identity": identity},
                {"ref": r2_counterexample_ref, "role": "counterexample", "identity": identity},
            ],
        }

    # --- 1. Hook replay guard (codex_context_hook): identical R1 replays; same-ref R2 failed returns KeepRaw & evicts R1 ---
    obs_spawns: list[list[str]] = []
    orig_exec = hook_mod.run_bounded_prefetch_subprocess

    def spy_exec(argv: list[str], *, timeout_ms: int, max_output_bytes: int, cwd: str | None = None) -> Mapping[str, object]:
        obs_spawns.append(list(argv))
        return orig_exec(argv, timeout_ms=timeout_ms, max_output_bytes=max_output_bytes, cwd=cwd)

    monkeypatch.setattr(hook_mod, "run_bounded_prefetch_subprocess", spy_exec)

    obs_file = tmp_path / f"hook-r1r2-obs-{provider}.txt"
    obs_file.write_text("HOOK_OBS=ok\n", encoding="utf-8")
    bloat_suffix = "verbose exploratory context trace for R1 R2 same-ref replay test " * 260
    hook_ctx_dir = tmp_path / f"codex-r1r2-{provider}"
    hook_ctx_dir.mkdir(mode=0o700)
    prefix_digest = "7" * 64
    source_ref = _write_source_file(tmp_path / f"hook-r1r2-src-{provider}.json", '{"ok":true}\n')
    codex_context._save(
        hook_ctx_dir,
        {"session_id": "s-r1r2", "cwd": str(tmp_path), "context_epoch": "epoch-r1r2-hook"},
    )
    codex_context.codex_context_hook(
        str(hook_ctx_dir),
        {
            "session_id": "s-r1r2",
            "cwd": str(tmp_path),
            "hook_event_name": "PostToolUse",
            "semantic_unit_anchor": {
                "goal_id": "goal-r1r2",
                "todo_id": "todo_r1r2",
                "turn_instance_id": "turn_r1r2",
                "anchor_step_index": 2,
                "anchor_surface_seq": 5,
                "prefix_digest": prefix_digest,
            },
        },
    )
    hook_id_r1 = make_identity(goal_id="goal-r1r2", todo_id="todo_r1r2", epoch="epoch-r1r2-hook", acceptance_digest=r1_digest)
    hook_id_r2 = make_identity(goal_id="goal-r1r2", todo_id="todo_r1r2", epoch="epoch-r1r2-hook", acceptance_digest=r2_digest)
    hook_base_fold = {
        "enabled": True,
        "goal_id": "goal-r1r2",
        "todo_id": "todo_r1r2",
        "turn_instance_id": "turn_r1r2",
        "prefix_digest": prefix_digest,
        "now_step_index": 8,
        "now_surface_seq": 16,
        "baseline_text": bloat_suffix,
        "obs_next_cmd": {"command": ["cat", str(obs_file)], "max_output_bytes": 4096},
        "completion_receipt": {
            "todo_id": "todo_r1r2",
            "completion_receipt_id": "cqr_r1r2",
            "exit_code": 0,
            "sha256": "8" * 64,
            "failure_facts": [],
            "open_obligations": [],
            "source_ref": source_ref,
        },
    }
    r1_gate = make_passed_gate(hook_id_r1, summary_ref=r1_summary_ref)
    out_r1 = codex_context.codex_context_hook(
        str(hook_ctx_dir),
        {
            "session_id": "s-r1r2",
            "cwd": str(tmp_path),
            "hook_event_name": "PostToolUse",
            "semantic_unit_fold": {**hook_base_fold, "verifier_gate": r1_gate},
        },
    )["hookSpecificOutput"]["semanticUnitFold"]
    assert out_r1["operator"] == "FoldToReceipt"
    assert out_r1["replayed"] is False
    assert out_r1["verifier_gate"]["summary_ref"] == r1_summary_ref
    assert len(obs_spawns) == 1

    # Exact same R1 input replays cached receipt without re-running obs_next_cmd.
    out_r1_replay = codex_context.codex_context_hook(
        str(hook_ctx_dir),
        {
            "session_id": "s-r1r2",
            "cwd": str(tmp_path),
            "hook_event_name": "PreCompact",
            "semantic_unit_fold": {**hook_base_fold, "verifier_gate": r1_gate},
        },
    )["hookSpecificOutput"]["semanticUnitFold"]
    assert out_r1_replay["operator"] == "FoldToReceipt"
    assert out_r1_replay["replayed"] is True
    assert out_r1_replay["executed"] is False
    assert out_r1_replay["verifier_gate"]["identity"]["acceptance_digest"] == r1_digest
    assert len(obs_spawns) == 1

    # Same Goal/Todo/Turn/epoch/completion_receipt/verifier_receipt_ref, acceptance_digest R1 -> R2 + failed verdict:
    # MUST return KeepRaw(verifier_verdict_failed), never replay R1, never spawn obs_next_cmd, and evict R1 from cache.
    r2_failed_gate = make_failed_gate(hook_id_r2)
    out_r2_fail = codex_context.codex_context_hook(
        str(hook_ctx_dir),
        {
            "session_id": "s-r1r2",
            "cwd": str(tmp_path),
            "hook_event_name": "PreCompact",
            "semantic_unit_fold": {**hook_base_fold, "verifier_gate": r2_failed_gate},
        },
    )["hookSpecificOutput"]["semanticUnitFold"]
    assert out_r2_fail["operator"] == "KeepRaw"
    assert out_r2_fail["fallback_reason"] == "verifier_verdict_failed"
    assert out_r2_fail["replayed"] is False
    assert out_r2_fail["verifier_gate"]["identity"]["acceptance_digest"] == r2_digest
    assert out_r2_fail["verifier_gate"]["counterexample_ref"] == r2_counterexample_ref
    assert len(obs_spawns) == 1
    persisted_hook_state = codex_context._state(hook_ctx_dir)
    assert "todo_r1r2:turn_r1r2:cqr_r1r2:epoch-r1r2-hook" not in (persisted_hook_state.get("semantic_unit_folds") or {})

    # Re-commit R1 then submit same-ref R2 passed with new summary_ref: must NOT return stale R1 summary/identity.
    codex_context.codex_context_hook(
        str(hook_ctx_dir),
        {
            "session_id": "s-r1r2",
            "cwd": str(tmp_path),
            "hook_event_name": "PostToolUse",
            "semantic_unit_fold": {**hook_base_fold, "verifier_gate": r1_gate},
        },
    )
    out_r2_pass = codex_context.codex_context_hook(
        str(hook_ctx_dir),
        {
            "session_id": "s-r1r2",
            "cwd": str(tmp_path),
            "hook_event_name": "PreCompact",
            "semantic_unit_fold": {
                **hook_base_fold,
                "verifier_gate": make_passed_gate(hook_id_r2, summary_ref=r2_summary_ref),
            },
        },
    )["hookSpecificOutput"]["semanticUnitFold"]
    assert out_r2_pass["operator"] == "FoldToReceipt"
    assert out_r2_pass["replayed"] is False
    assert out_r2_pass["verifier_gate"]["identity"]["acceptance_digest"] == r2_digest
    assert out_r2_pass["verifier_gate"]["summary_ref"] == r2_summary_ref
    assert r2_summary_ref in str(out_r2_pass["replacement_text"])

    # --- 2. Settlement cache + Next-request projection (File & SQLite) ---
    goal_id = "loopx-turn-fixture"
    agent_id = "codex-fixture"
    todo1 = "todo_fixture0001"
    todo2 = "todo_fixture0002"
    epoch_settle = f"epoch-r1r2-settle-{provider}"
    goal_state_root = tmp_path / f"settle-state-{provider}"
    journal_path = goal_state_root / "turns" / "turn-r1r2.json"
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    shared_prefix = {"goal_policy": "preserve Q across R1->R2 settlement replay"}
    settle_id_r1 = make_identity(goal_id=goal_id, todo_id=todo1, epoch=epoch_settle, acceptance_digest=r1_digest)
    settle_id_r2 = make_identity(goal_id=goal_id, todo_id=todo1, epoch=epoch_settle, acceptance_digest=r2_digest)
    settle_r1_gate = make_passed_gate(settle_id_r1, summary_ref=r1_summary_ref)
    settle_r2_fail_gate = make_failed_gate(settle_id_r2)

    plan_t1: dict[str, object] = {
        "host": {"kind": "dsh", "supported_capabilities": ["in_tree_span_fold"]},
        "session": {"action": "start_new", "context_epoch": epoch_settle, "cwd": str(tmp_path)},
    }
    req_t1: dict[str, object] = {
        "parent_prefix": shared_prefix,
        "exploratory_context": [{"todo_id": todo1, "step": 1, "output": bloat_suffix}],
    }
    opts_r1: dict[str, object] = {
        "host": "dsh",
        "semantic_unit_fold": {
            "enabled": True,
            "todo_id": todo1,
            "turn_instance_id": "turn-settle-r1r2",
            "context_epoch": epoch_settle,
            "parent_prefix": shared_prefix,
            "baseline_text": bloat_suffix,
            "surface_op": "replace",
            "verifier_gate": settle_r1_gate,
        },
    }
    prep1_meta, prep1_req = prepare_turn_semantic_unit_context(
        request=req_t1,
        plan=plan_t1,
        journal_path=journal_path,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_key="tk-r1r2-1",
        settlement_lineage={"todo_id": todo1, "turn_instance_id": "turn-settle-r1r2"},
        options=opts_r1,
        existing_journal=None,
        needs_host=True,
    )
    assert prep1_meta is not None and isinstance(prep1_meta.get("semantic_unit_anchor"), Mapping)

    settled_ok = {"ok": True, "status": "committed", "effects": {"quota_spent": True}}
    result_ok = {"result_kind": "validated_completion", "summary": "done", "work_evidence": [], "validation_evidence": []}
    journal_ok = {
        "request": prep1_req,
        "writeback": {"ok": True, "completion": {"event_id": "evt_r1r2_1"}},
    }
    settle_r1 = commit_turn_semantic_unit_fold_after_settlement(
        settled=settled_ok,
        result=result_ok,
        journal=journal_ok,
        plan=plan_t1,
        journal_path=journal_path,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_key="tk-r1r2-1",
        settlement_lineage={"todo_id": todo1, "turn_instance_id": "turn-settle-r1r2"},
        options=opts_r1,
    )
    assert settle_r1 is not None
    assert settle_r1["operator"] == "FoldToReceipt"
    assert settle_r1["replayed"] is False
    assert settle_r1["verifier_gate"]["identity"]["acceptance_digest"] == r1_digest

    # Identical R1 settlement replay reuses cached R1 FoldToReceipt cleanly.
    settle_r1_replay = commit_turn_semantic_unit_fold_after_settlement(
        settled=settled_ok,
        result=result_ok,
        journal=journal_ok,
        plan=plan_t1,
        journal_path=journal_path,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_key="tk-r1r2-1",
        settlement_lineage={"todo_id": todo1, "turn_instance_id": "turn-settle-r1r2"},
        options=opts_r1,
    )
    assert settle_r1_replay is not None
    assert settle_r1_replay["operator"] == "FoldToReceipt"
    assert settle_r1_replay["replayed"] is True

    # Next-request projection while store still holds R1:
    # - R2 failed (same ref) -> KeepRaw (verifier_verdict_failed)
    # - Unscoped target acceptance_digest drift R1 -> R2 -> KeepRaw (verifier_scope_mismatch)
    # - Distinct successor Todo (todo2) with its own acceptance_digest -> FoldToReceipt preserves valid todo1 fold!
    req_t2_raw = {
        "parent_prefix": shared_prefix,
        "exploratory_context": [
            {"todo_id": todo1, "step": 1, "output": bloat_suffix},
            {"todo_id": todo2, "step": 0, "output": "fresh todo2 note"},
        ],
    }
    proj_meta_fail, proj_req_fail = prepare_turn_semantic_unit_context(
        request=req_t2_raw,
        plan=plan_t1,
        journal_path=journal_path,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_key="tk-r1r2-2a",
        settlement_lineage={"todo_id": todo2, "turn_instance_id": "turn-settle-r1r2-2a"},
        options={
            "host": "dsh",
            "semantic_unit_fold": {
                "enabled": True,
                "todo_id": todo2,
                "context_epoch": epoch_settle,
                "parent_prefix": shared_prefix,
                "surface_op": "replace",
                "verifier_gate": settle_r2_fail_gate,
            },
        },
        existing_journal=None,
        needs_host=True,
    )
    assert proj_meta_fail is not None
    assert proj_meta_fail["semantic_unit_fold"]["operator"] == "KeepRaw"
    assert proj_meta_fail["semantic_unit_fold"]["fallback_reason"] == "verifier_verdict_failed"
    assert proj_req_fail["exploratory_context"] == req_t2_raw["exploratory_context"]

    proj_meta_drift, proj_req_drift = prepare_turn_semantic_unit_context(
        request=req_t2_raw,
        plan=plan_t1,
        journal_path=journal_path,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_key="tk-r1r2-2b",
        settlement_lineage={"todo_id": todo2, "turn_instance_id": "turn-settle-r1r2-2b"},
        options={
            "host": "dsh",
            "semantic_unit_fold": {
                "enabled": True,
                "todo_id": todo2,
                "context_epoch": epoch_settle,
                "parent_prefix": shared_prefix,
                "surface_op": "replace",
                "verifier_gate": {
                    "enabled": True,
                    "acceptance_digest": r2_digest,
                },
            },
        },
        existing_journal=None,
        needs_host=True,
    )
    assert proj_meta_drift is not None
    assert proj_meta_drift["semantic_unit_fold"]["operator"] == "KeepRaw"
    assert proj_meta_drift["semantic_unit_fold"]["fallback_reason"] == "verifier_scope_mismatch"
    assert proj_req_drift["exploratory_context"] == req_t2_raw["exploratory_context"]

    from loopx.control_plane.turn_driver.todo_unit_settlement import strip_internal_semantic_unit_fold_audit_fields

    def _r1r2_wire_renderer(payload: Mapping[str, object]) -> str:
        wire_payload = dict(payload)
        raw_fold = wire_payload.get("semantic_unit_fold")
        if isinstance(raw_fold, Mapping):
            wire_payload["semantic_unit_fold"] = strip_internal_semantic_unit_fold_audit_fields(raw_fold)
        return json.dumps(wire_payload, sort_keys=True)

    proj_meta_successor, proj_req_successor = prepare_turn_semantic_unit_context(
        request=req_t2_raw,
        plan=plan_t1,
        journal_path=journal_path,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_key="tk-r1r2-2c",
        settlement_lineage={"todo_id": todo2, "turn_instance_id": "turn-settle-r1r2-2c"},
        options={
            "host": "dsh",
            "host_input_renderer": _r1r2_wire_renderer,
            "semantic_unit_fold": {
                "enabled": True,
                "todo_id": todo2,
                "context_epoch": epoch_settle,
                "parent_prefix": shared_prefix,
                "surface_op": "replace",
                "verifier_gate": {
                    "enabled": True,
                    "identity": make_identity(goal_id=goal_id, todo_id=todo2, epoch=epoch_settle, acceptance_digest=r2_digest),
                },
            },
        },
        existing_journal=None,
        needs_host=True,
    )
    assert proj_meta_successor is not None
    assert proj_meta_successor["semantic_unit_fold"]["operator"] == "FoldToReceipt"
    assert proj_meta_successor["semantic_unit_fold"]["verifier_gate"]["identity"]["todo_id"] == todo1
    assert {"todo_id": todo1, "step": 1, "output": bloat_suffix} not in proj_req_successor["exploratory_context"]  # type: ignore[operator]

    # Settlement cache re-invocation with SAME replay key & SAME receipt_ref, now R2 failed:
    # MUST return KeepRaw(verifier_verdict_failed), never cached R1 FoldToReceipt, and evict R1 from store.
    opts_r2_fail = {
        "host": "dsh",
        "semantic_unit_fold": {
            **dict(opts_r1["semantic_unit_fold"]),  # type: ignore[arg-type]
            "verifier_gate": settle_r2_fail_gate,
        },
    }
    settle_r2 = commit_turn_semantic_unit_fold_after_settlement(
        settled=settled_ok,
        result=result_ok,
        journal=journal_ok,
        plan=plan_t1,
        journal_path=journal_path,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_key="tk-r1r2-1",
        settlement_lineage={"todo_id": todo1, "turn_instance_id": "turn-settle-r1r2"},
        options=opts_r2_fail,
    )
    assert settle_r2 is not None
    assert settle_r2["operator"] == "KeepRaw"
    assert settle_r2["fallback_reason"] == "verifier_verdict_failed"
    assert settle_r2["replayed"] is False
    assert settle_r2["verifier_gate"]["identity"]["acceptance_digest"] == r2_digest
    assert settle_r2["verifier_gate"]["counterexample_ref"] == r2_counterexample_ref

    # Subsequent Turn 2 projection (even with bare {"enabled": True}) observes evicted/failed state -> KeepRaw.
    proj_after_fail, proj_after_req = prepare_turn_semantic_unit_context(
        request=req_t2_raw,
        plan=plan_t1,
        journal_path=journal_path,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_key="tk-r1r2-3",
        settlement_lineage={"todo_id": todo2, "turn_instance_id": "turn-settle-r1r2-3"},
        options={
            "host": "dsh",
            "semantic_unit_fold": {
                "enabled": True,
                "todo_id": todo2,
                "context_epoch": epoch_settle,
                "parent_prefix": shared_prefix,
                "surface_op": "replace",
                "verifier_gate": {"enabled": True},
            },
        },
        existing_journal=None,
        needs_host=True,
    )
    assert proj_after_fail is not None
    assert proj_after_fail["semantic_unit_fold"]["operator"] == "KeepRaw"
    assert proj_after_fail["semantic_unit_fold"]["fallback_reason"] == "verifier_verdict_failed"
    assert proj_after_req["exploratory_context"] == req_t2_raw["exploratory_context"]

    # --- 3. Negative verifier evidence cases via Python -> TS bridge ---
    neg_anchor = record_semantic_unit_anchor(
        goal_id=goal_id,
        todo_id=todo1,
        turn_instance_id="turn-neg-ev",
        anchor_step_index=1,
        anchor_surface_seq=2,
        prefix_digest=prefix_digest,
        context_epoch=epoch_settle,
    )
    neg_receipt = {
        "todo_id": todo1,
        "completion_receipt_id": "cqr_neg_ev",
        "exit_code": 0,
        "sha256": "8" * 64,
        "failure_facts": [],
        "open_obligations": [],
        "source_ref": source_ref,
    }
    for label, ev_records, expected_reason in (
        (
            "missing_evidence",
            [
                {"ref": shared_oracle_ref, "role": "oracle_evidence", "identity": settle_id_r1},
                {"ref": shared_source_ref, "role": "source", "identity": settle_id_r1},
            ],
            "missing_verifier_evidence",
        ),
        (
            "unreadable_evidence",
            [
                {"ref": shared_oracle_ref, "role": "oracle_evidence", "identity": settle_id_r1},
                {"ref": shared_source_ref, "role": "source", "identity": settle_id_r1},
                {"ref": r1_summary_ref, "role": "summary", "identity": None},
            ],
            "missing_verifier_evidence",
        ),
        (
            "mismatched_scope_evidence",
            [
                {"ref": shared_oracle_ref, "role": "oracle_evidence", "identity": settle_id_r1},
                {"ref": shared_source_ref, "role": "source", "identity": settle_id_r1},
                {"ref": r1_summary_ref, "role": "summary", "identity": settle_id_r2},
            ],
            "verifier_scope_mismatch",
        ),
    ):
        res_neg = build_semantic_unit_fold_swap(
            enabled=True,
            anchor=neg_anchor,
            todo_id=todo1,
            turn_instance_id="turn-neg-ev",
            context_epoch=epoch_settle,
            prefix_digest=prefix_digest,
            now_step_index=4,
            now_surface_seq=8,
            completion_receipt=neg_receipt,
            baseline_tokens=2000,
            replacement_tokens=200,
            baseline_bytes=8000,
            min_net_savings_tokens=64,
            tokenizer_encoding="o200k_base",
            tokenizer={"name": "tiktoken", "encoding": "o200k_base"},
            goal_id=goal_id,
            verifier_gate={**settle_r1_gate, "evidence_records": ev_records},
        )
        assert res_neg["operator"] == "KeepRaw", label
        assert res_neg["fallback_reason"] == expected_reason, label


@pytest.mark.parametrize("provider", ["file"])
def test_verifier_gate_keeps_raw_when_summary_disappears_before_turn2_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """Turn 1 FoldToReceipt must fall back to KeepRaw in Turn 2 if summary file vanishes before delivery."""
    from loopx.control_plane.turn_driver.todo_unit_settlement import (
        commit_turn_semantic_unit_fold_after_settlement,
        prepare_turn_semantic_unit_context,
    )

    goal_id = "loopx-turn-fixture"
    agent_id = "codex-fixture"
    todo1 = "todo_fixture0001"
    todo2 = "todo_fixture0002"
    epoch_val = f"epoch-summary-readback-{provider}"
    goal_state_root = tmp_path / f"summary-readback-{provider}"
    journal_path = goal_state_root / "turns" / "turn-sr-1.json"
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    shared_prefix = {"goal_policy": "preserve Q while validating summary readability"}
    bloat_suffix = " ".join(
        f"verified-trace-{idx}-module-boundary-diagnostic-check" for idx in range(520)
    )

    ev_dir = tmp_path / f"ev-{provider}"
    ev_dir.mkdir(parents=True)
    receipt_file = ev_dir / "verifier-receipt.json"
    oracle_file = ev_dir / "oracle-evidence.json"
    summary_file = ev_dir / "summary.md"
    for target, text in (
        (receipt_file, '{"verdict":"passed"}\n'),
        (oracle_file, '{"oracle":"passed"}\n'),
        (summary_file, '# Compact Verified Summary\n- status: passed\n'),
    ):
        target.write_text(text, encoding="utf-8")
    raw_source_file = ev_dir / "raw-exploration.json"
    source_ref = _write_source_file(raw_source_file, '{"raw":"exploration"}\n')

    identity = {
        "goal_id": goal_id,
        "todo_id": todo1,
        "parent_epoch_ref": epoch_val,
        "child_scope_ref": f"scope:sr:{provider}",
        "candidate_sha": "sha256:" + "d" * 64,
        "acceptance_digest": "a" * 64,
        "verifier_version": "loopx-byoc-operator:0.1.0",
    }
    verifier_gate = {
        "enabled": True,
        "identity": identity,
        "receipt_ref": receipt_file.as_uri(),
        "overlap": "low",
        "open_obligations": False,
        "receipt": {
            "identity": identity,
            "oracle_evidence_ref": str(oracle_file),
            "source_ref": str(raw_source_file),
            "falsification_refs": [],
            "verdict": "passed",
            "summary_ref": str(summary_file),
        },
        "evidence_records": [
            {"ref": str(oracle_file), "role": "oracle_evidence", "identity": identity},
            {"ref": str(raw_source_file), "role": "source", "identity": identity},
            {"ref": str(summary_file), "role": "summary", "identity": identity},
        ],
    }

    plan_t1: dict[str, object] = {
        "host": {"kind": "dsh", "supported_capabilities": ["in_tree_span_fold"]},
        "session": {"action": "start_new", "context_epoch": epoch_val, "cwd": str(tmp_path)},
    }
    req_t1: dict[str, object] = {
        "parent_prefix": shared_prefix,
        "exploratory_context": [{"todo_id": todo1, "step": 1, "output": bloat_suffix}],
    }
    opts_t1: dict[str, object] = {
        "host": "dsh",
        "semantic_unit_fold": {
            "enabled": True,
            "todo_id": todo1,
            "turn_instance_id": "turn-sr-1",
            "context_epoch": epoch_val,
            "parent_prefix": shared_prefix,
            "baseline_text": bloat_suffix,
            "surface_op": "replace",
            "verifier_gate": verifier_gate,
        },
    }
    prep1_meta, prep1_req = prepare_turn_semantic_unit_context(
        request=req_t1,
        plan=plan_t1,
        journal_path=journal_path,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_key="tk-sr-1",
        settlement_lineage={"todo_id": todo1, "turn_instance_id": "turn-sr-1"},
        options=opts_t1,
        existing_journal=None,
        needs_host=True,
    )
    assert prep1_meta is not None

    settled = commit_turn_semantic_unit_fold_after_settlement(
        settled={"ok": True, "status": "committed", "effects": {"quota_spent": True}},
        result={"result_kind": "validated_completion", "summary": "done", "work_evidence": [], "validation_evidence": []},
        journal={"request": prep1_req, "writeback": {"ok": True, "completion": {"event_id": "evt_sr_1"}}},
        plan=plan_t1,
        journal_path=journal_path,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_key="tk-sr-1",
        settlement_lineage={"todo_id": todo1, "turn_instance_id": "turn-sr-1"},
        options=opts_t1,
    )
    assert settled is not None
    assert settled["operator"] == "FoldToReceipt"
    assert settled["verifier_gate"]["summary_ref"] == str(summary_file)
    assert settled["receipt_mu"]["source_ref"] == source_ref or settled["verifier_gate"]["source_ref"] == str(raw_source_file)

    raw_todo1_item = {"todo_id": todo1, "step": 1, "output": bloat_suffix}
    req_t2_raw: dict[str, object] = {
        "parent_prefix": shared_prefix,
        "exploratory_context": [
            raw_todo1_item,
            {"todo_id": todo2, "step": 0, "output": "fresh todo2 note"},
        ],
    }
    def _host_wire_renderer(payload: Mapping[str, object]) -> str:
        from loopx.control_plane.turn_driver.todo_unit_settlement import strip_internal_semantic_unit_fold_audit_fields

        wire_payload = dict(payload)
        raw_fold = wire_payload.get("semantic_unit_fold")
        if isinstance(raw_fold, Mapping):
            stripped = strip_internal_semantic_unit_fold_audit_fields(raw_fold)
            wire_payload["semantic_unit_fold"] = {
                k: v for k, v in stripped.items() if k not in _HOST_WIRE_EXCLUDED_PREFETCH_FIELDS
            }
        return json.dumps(wire_payload, sort_keys=True)

    t2_options: dict[str, object] = {
        "host": "dsh",
        "host_input_renderer": _host_wire_renderer,
        "semantic_unit_fold": {
            "enabled": True,
            "todo_id": todo2,
            "context_epoch": epoch_val,
            "parent_prefix": shared_prefix,
            "surface_op": "replace",
            "verifier_gate": {"enabled": True},
        },
    }

    # Control: when summary file is readable, Turn 2 projects FoldToReceipt and folds todo1 raw context.
    meta_ok, req_ok = prepare_turn_semantic_unit_context(
        request=req_t2_raw,
        plan=plan_t1,
        journal_path=journal_path,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_key="tk-sr-2a",
        settlement_lineage={"todo_id": todo2, "turn_instance_id": "turn-sr-2a"},
        options=t2_options,
        existing_journal=None,
        needs_host=True,
    )
    assert meta_ok is not None
    assert meta_ok["semantic_unit_fold"]["operator"] == "FoldToReceipt"
    assert meta_ok["semantic_unit_fold"]["verifier_gate"]["summary_ref"] == str(summary_file)
    assert raw_todo1_item not in req_ok["exploratory_context"]  # type: ignore[operator]

    # Paired regression: remove ONLY summary_file while receipt, oracle, and raw exploration remain valid.
    summary_file.unlink()
    meta_missing, req_missing = prepare_turn_semantic_unit_context(
        request=req_t2_raw,
        plan=plan_t1,
        journal_path=journal_path,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_key="tk-sr-2b",
        settlement_lineage={"todo_id": todo2, "turn_instance_id": "turn-sr-2b"},
        options=t2_options,
        existing_journal=None,
        needs_host=True,
    )
    assert meta_missing is not None
    assert meta_missing["semantic_unit_fold"]["operator"] == "KeepRaw"
    assert meta_missing["semantic_unit_fold"]["fallback_reason"] == "missing_verifier_evidence"
    assert meta_missing["semantic_unit_fold"]["verifier_gate"]["summary_ref"] is None
    assert req_missing["exploratory_context"] == req_t2_raw["exploratory_context"]

@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_verifier_gate_disabled_path_storage_parity_across_file_and_sqlite(
    tmp_path: Path, provider: str,
) -> None:
    """When verifier_gate is omitted or enabled=False, File & SQLite v0 stores must NOT write fold_anchors."""
    from contextlib import closing
    import sqlite3

    from loopx.control_plane.quota.turn_envelope import resolve_semantic_unit_turn_scope
    from loopx.control_plane.turn_driver.todo_unit_settlement import (
        SEMANTIC_UNIT_STORE_SCHEMA,
        _store_paths,
        extract_semantic_unit_fold_option,
    )

    bloat_suffix = "verbose exploratory reasoning trace for disabled storage parity " * 260
    shared_prefix = {"goal_policy": "preserve exact disabled-path storage shape"}

    for variant_name, extra_vg in (
        ("omitted", {}),
        ("explicit_false", {"verifier_gate": {"enabled": False}}),
    ):
        proj, rt, reg = _write_live_fixture(tmp_path / f"disabled-{variant_name}-{provider}", provider=provider)
        route = ["--registry", str(reg), "--runtime-root", str(rt)]
        seen: list[dict] = []
        fold_opts = {
            "enabled": True,
            "todo_id": "todo_fixture0001",
            "context_epoch": f"epoch-disabled-{variant_name}",
            "parent_prefix": shared_prefix,
            "exploratory_context": [{"todo_id": "todo_fixture0001", "step": 1, "output": bloat_suffix}],
            "baseline_text": bloat_suffix,
            **extra_vg,
        }
        res = run_loopx_turn_once(
            _plan_turn(route, f"turn-disabled-{variant_name}-1"),
            project=proj,
            runtime_root=rt,
            goal_id="loopx-turn-fixture",
            timeout_seconds=10.0,
            execute=True,
            semantic_unit_fold=fold_opts,
            **_completion_callbacks("todo_fixture0001", seen, result_kind="validated_completion"),
        )
        assert res["ok"] is True, variant_name
        assert res["semantic_unit_fold"]["operator"] == "FoldToReceipt", variant_name
        assert "verifier_gate" not in res["semantic_unit_fold"], variant_name

        # Read back BOTH File JSON and SQLite records directly and verify zero fold_anchors drift.
        turn_plan = _plan_turn(route, f"turn-disabled-{variant_name}-1")
        decoded_cfg = extract_semantic_unit_fold_option({"semantic_unit_fold": fold_opts})
        assert decoded_cfg is not None
        scope = resolve_semantic_unit_turn_scope(
            plan=turn_plan,
            request={"parent_prefix": shared_prefix},
            settlement_lineage={"todo_id": "todo_fixture0001"},
            goal_id="loopx-turn-fixture",
            agent_id="codex-fixture",
            turn_key=f"turn-disabled-{variant_name}-1",
            fold_cfg=decoded_cfg,
            journal={},
            result={},
        )
        goal_state_root = rt / "goals" / "loopx-turn-fixture"
        file_path, sqlite_path = _store_paths(goal_state_root, str(scope["scope_key"]))
        file_state = json.loads(file_path.read_text(encoding="utf-8"))
        assert "fold_anchors" not in file_state, f"{variant_name} leaked fold_anchors into file store"
        assert file_state["schema_version"] == SEMANTIC_UNIT_STORE_SCHEMA
        assert file_state["anchors"] == {}
        assert file_state["anchor_baselines"] == {}
        assert len(file_state["folds"]) == 1

        with closing(sqlite3.connect(sqlite_path)) as conn:
            row = conn.execute(
                "SELECT state_json FROM semantic_unit_fold_records WHERE scope_key = ?",
                (str(scope["scope_key"]),),
            ).fetchone()
        assert row is not None
        sqlite_state = json.loads(row[0])
        assert "fold_anchors" not in sqlite_state, f"{variant_name} leaked fold_anchors into sqlite store"
        assert sqlite_state == file_state


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_verifier_gate_implicit_relative_refs_via_evidence_base_dir_turn2_file_and_sqlite(
    tmp_path: Path, provider: str,
) -> None:
    """Turn 1 relative refs resolved via evidence_base_dir must persist into evidence_paths for Turn 2 bare {enabled: True}."""
    from loopx.control_plane.turn_driver.todo_unit_settlement import (
        commit_turn_semantic_unit_fold_after_settlement,
        prepare_turn_semantic_unit_context,
        strip_internal_semantic_unit_fold_audit_fields,
    )

    goal_id = "loopx-turn-fixture"
    agent_id = "codex-fixture"
    todo1 = "todo_fixture0001"
    todo2 = "todo_fixture0002"
    epoch_val = f"epoch-rel-basedir-{provider}"
    goal_state_root = tmp_path / f"rel-basedir-{provider}"
    journal_path = goal_state_root / "turns" / "turn-rel-1.json"
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    shared_prefix = {"goal_policy": "preserve Q while resolving relative evidence_base_dir"}
    bloat_suffix = " ".join(
        f"verified-trace-{idx}-relative-evidence-base-dir" for idx in range(520)
    )

    ev_dir = tmp_path / f"rel-ev-{provider}"
    ev_dir.mkdir(parents=True)
    receipt_file = ev_dir / "verifier-receipt.json"
    oracle_file = ev_dir / "oracle-evidence.json"
    summary_file = ev_dir / "summary.md"
    for target, text in (
        (receipt_file, '{"verdict":"passed"}\n'),
        (oracle_file, '{"oracle":"passed"}\n'),
        (summary_file, '# Compact Verified Summary\n- status: passed\n'),
    ):
        target.write_text(text, encoding="utf-8")
    raw_source_file = ev_dir / "raw-exploration.json"
    _write_source_file(raw_source_file, '{"raw":"exploration"}\n')

    identity = {
        "goal_id": goal_id,
        "todo_id": todo1,
        "parent_epoch_ref": epoch_val,
        "child_scope_ref": f"scope:rel:{provider}",
        "candidate_sha": "sha256:" + "d" * 64,
        "acceptance_digest": "a" * 64,
        "verifier_version": "loopx-byoc-operator:0.1.0",
    }
    verifier_gate = {
        "enabled": True,
        "evidence_base_dir": str(ev_dir),
        "identity": identity,
        "receipt_ref": "./verifier-receipt.json",
        "overlap": "low",
        "open_obligations": False,
        "receipt": {
            "identity": identity,
            "oracle_evidence_ref": "./oracle-evidence.json",
            "source_ref": "./raw-exploration.json",
            "falsification_refs": [],
            "verdict": "passed",
            "summary_ref": "./summary.md",
        },
        "evidence_records": [
            {"ref": "./oracle-evidence.json", "role": "oracle_evidence", "identity": identity},
            {"ref": "./raw-exploration.json", "role": "source", "identity": identity},
            {"ref": "./summary.md", "role": "summary", "identity": identity},
        ],
    }

    plan_t1: dict[str, object] = {
        "host": {"kind": "dsh", "supported_capabilities": ["in_tree_span_fold"]},
        "session": {"action": "start_new", "context_epoch": epoch_val, "cwd": str(tmp_path)},
    }
    req_t1: dict[str, object] = {
        "parent_prefix": shared_prefix,
        "exploratory_context": [{"todo_id": todo1, "step": 1, "output": bloat_suffix}],
    }
    opts_t1: dict[str, object] = {
        "host": "dsh",
        "semantic_unit_fold": {
            "enabled": True,
            "todo_id": todo1,
            "turn_instance_id": "turn-rel-1",
            "context_epoch": epoch_val,
            "parent_prefix": shared_prefix,
            "baseline_text": bloat_suffix,
            "surface_op": "replace",
            "verifier_gate": verifier_gate,
        },
    }
    prep1_meta, prep1_req = prepare_turn_semantic_unit_context(
        request=req_t1,
        plan=plan_t1,
        journal_path=journal_path,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_key="tk-rel-1",
        settlement_lineage={"todo_id": todo1, "turn_instance_id": "turn-rel-1"},
        options=opts_t1,
        existing_journal=None,
        needs_host=True,
    )
    assert prep1_meta is not None

    settled = commit_turn_semantic_unit_fold_after_settlement(
        settled={"ok": True, "status": "committed", "effects": {"quota_spent": True}},
        result={"result_kind": "validated_completion", "summary": "done", "work_evidence": [], "validation_evidence": []},
        journal={"request": prep1_req, "writeback": {"ok": True, "completion": {"event_id": "evt_rel_1"}}},
        plan=plan_t1,
        journal_path=journal_path,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_key="tk-rel-1",
        settlement_lineage={"todo_id": todo1, "turn_instance_id": "turn-rel-1"},
        options=opts_t1,
    )
    assert settled is not None
    assert settled["operator"] == "FoldToReceipt"
    assert settled["verifier_gate"]["evidence_paths"]["./summary.md"] == str(summary_file)

    raw_todo1_item = {"todo_id": todo1, "step": 1, "output": bloat_suffix}
    req_t2_raw: dict[str, object] = {
        "parent_prefix": shared_prefix,
        "exploratory_context": [
            raw_todo1_item,
            {"todo_id": todo2, "step": 0, "output": "fresh todo2 note"},
        ],
    }

    def _host_wire_renderer(payload: Mapping[str, object]) -> str:
        wire_payload = dict(payload)
        raw_fold = wire_payload.get("semantic_unit_fold")
        if isinstance(raw_fold, Mapping):
            wire_payload["semantic_unit_fold"] = strip_internal_semantic_unit_fold_audit_fields(raw_fold)
        return json.dumps(wire_payload, sort_keys=True)

    # Turn 2 omits evidence_base_dir completely and passes bare verifier_gate={"enabled": True}.
    t2_options: dict[str, object] = {
        "host": "dsh",
        "host_input_renderer": _host_wire_renderer,
        "semantic_unit_fold": {
            "enabled": True,
            "todo_id": todo2,
            "context_epoch": epoch_val,
            "parent_prefix": shared_prefix,
            "surface_op": "replace",
            "verifier_gate": {"enabled": True},
        },
    }

    meta_ok, req_ok = prepare_turn_semantic_unit_context(
        request=req_t2_raw,
        plan=plan_t1,
        journal_path=journal_path,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_key="tk-rel-2a",
        settlement_lineage={"todo_id": todo2, "turn_instance_id": "turn-rel-2a"},
        options=t2_options,
        existing_journal=None,
        needs_host=True,
    )
    assert meta_ok is not None
    assert meta_ok["semantic_unit_fold"]["operator"] == "FoldToReceipt"
    assert meta_ok["semantic_unit_fold"]["verifier_gate"]["summary_ref"] == "./summary.md"
    assert raw_todo1_item not in req_ok["exploratory_context"]  # type: ignore[operator]

    summary_file.unlink()
    meta_missing, req_missing = prepare_turn_semantic_unit_context(
        request=req_t2_raw,
        plan=plan_t1,
        journal_path=journal_path,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_key="tk-rel-2b",
        settlement_lineage={"todo_id": todo2, "turn_instance_id": "turn-rel-2b"},
        options=t2_options,
        existing_journal=None,
        needs_host=True,
    )
    assert meta_missing is not None
    assert meta_missing["semantic_unit_fold"]["operator"] == "KeepRaw"
    assert meta_missing["semantic_unit_fold"]["fallback_reason"] == "missing_verifier_evidence"
    assert meta_missing["semantic_unit_fold"]["verifier_gate"]["summary_ref"] is None
    assert req_missing["exploratory_context"] == req_t2_raw["exploratory_context"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_verifier_gate_successor_todo_acceptance_digest_folds_cleanly_file_and_sqlite(
    tmp_path: Path, provider: str,
) -> None:
    """Real run_loopx_turn_once across File & SQLite: Turn 2 successor Todo with its own acceptance_digest preserves Turn 1 FoldToReceipt while target-Todo drift fails closed."""
    proj, rt, reg = _write_live_fixture(tmp_path / f"succ-digest-{provider}", provider=provider)
    route = ["--registry", str(reg), "--runtime-root", str(rt)]
    goal_id = "loopx-turn-fixture"
    todo1_id = "todo_fixture0001"
    epoch_val = f"epoch-succ-digest-{provider}"
    shared_prefix = {"goal_policy": "preserve Q across distinct successor Todo acceptance_digests"}
    bloat_suffix = " ".join(
        f"verified-trace-{idx}-successor-acceptance-digest-isolation" for idx in range(520)
    )

    ev1_dir = tmp_path / f"ev1-{provider}"
    ev2_dir = tmp_path / f"ev2-{provider}"
    ev1_dir.mkdir(parents=True)
    ev2_dir.mkdir(parents=True)
    receipt1 = ev1_dir / "receipt.json"
    oracle1 = ev1_dir / "oracle.json"
    summary1 = ev1_dir / "summary.md"
    raw_source1 = ev1_dir / "raw-source.json"
    receipt2 = ev2_dir / "receipt.json"
    oracle2 = ev2_dir / "oracle.json"
    summary2 = ev2_dir / "summary.md"
    raw_source2 = ev2_dir / "raw-source.json"
    for target, text in (
        (receipt1, '{"verdict":"passed","todo":1}\n'),
        (oracle1, '{"oracle":"passed","todo":1}\n'),
        (summary1, "# Verified Summary Todo 1\n- status: passed\n"),
        (receipt2, '{"verdict":"passed","todo":2}\n'),
        (oracle2, '{"oracle":"passed","todo":2}\n'),
        (summary2, "# Verified Summary Todo 2\n- status: passed\n"),
    ):
        target.write_text(text, encoding="utf-8")
    _write_source_file(raw_source1, '{"raw":"todo1"}\n')
    _write_source_file(raw_source2, '{"raw":"todo2"}\n')

    digest_todo1 = "1" * 64
    digest_todo2 = "2" * 64
    identity_todo1 = {
        "goal_id": goal_id,
        "todo_id": todo1_id,
        "parent_epoch_ref": epoch_val,
        "child_scope_ref": f"scope:succ:1:{provider}",
        "candidate_sha": "sha256:" + "a" * 64,
        "acceptance_digest": digest_todo1,
        "verifier_version": "loopx-byoc-operator:0.1.0",
    }
    verifier_gate_todo1 = {
        "enabled": True,
        "identity": identity_todo1,
        "receipt_ref": str(receipt1),
        "overlap": "low",
        "open_obligations": False,
        "receipt": {
            "identity": identity_todo1,
            "oracle_evidence_ref": str(oracle1),
            "source_ref": str(raw_source1),
            "falsification_refs": [],
            "verdict": "passed",
            "summary_ref": str(summary1),
        },
        "evidence_records": [
            {"ref": str(oracle1), "role": "oracle_evidence", "identity": identity_todo1},
            {"ref": str(raw_source1), "role": "source", "identity": identity_todo1},
            {"ref": str(summary1), "role": "summary", "identity": identity_todo1},
        ],
    }

    # Turn 1: complete todo1 with verified FoldToReceipt under digest_todo1.
    raw_todo1_item = {"todo_id": todo1_id, "step": 1, "output": bloat_suffix}
    seen_t1: list[dict] = []
    res_t1 = run_loopx_turn_once(
        _plan_turn(route, "turn-succ-1"),
        project=proj,
        runtime_root=rt,
        goal_id=goal_id,
        timeout_seconds=10.0,
        execute=True,
        semantic_unit_fold={
            "enabled": True,
            "todo_id": todo1_id,
            "context_epoch": epoch_val,
            "parent_prefix": shared_prefix,
            "exploratory_context": [raw_todo1_item],
            "baseline_text": bloat_suffix,
            "verifier_gate": verifier_gate_todo1,
        },
        **_completion_callbacks(todo1_id, seen_t1, result_kind="validated_completion"),
    )
    assert res_t1["ok"] is True
    assert res_t1["semantic_unit_fold"]["operator"] == "FoldToReceipt"
    assert res_t1["semantic_unit_fold"]["verifier_gate"]["identity"]["acceptance_digest"] == digest_todo1

    added = add_goal_todo(
        registry_path=reg,
        runtime_root_arg=str(rt),
        goal_id=goal_id,
        role="agent",
        text="Successor todo with its own acceptance_digest.",
        priority="P1",
    )
    todo2_id = str(added["todo"]["todo_id"])
    complete_goal_todo(
        registry_path=reg,
        runtime_root_arg=str(rt),
        goal_id=goal_id,
        todo_id=todo1_id,
        agent_id="codex-fixture",
        evidence="Todo 1 verified before successor turn.",
    )

    identity_todo2 = {
        "goal_id": goal_id,
        "todo_id": todo2_id,
        "parent_epoch_ref": epoch_val,
        "child_scope_ref": f"scope:succ:2:{provider}",
        "candidate_sha": "sha256:" + "b" * 64,
        "acceptance_digest": digest_todo2,
        "verifier_version": "loopx-byoc-operator:0.1.0",
    }
    todo2_note = {"todo_id": todo2_id, "step": 0, "output": "TODO2_FRESH_CONTEXT_KEEP"}
    turn2_exp = [raw_todo1_item, todo2_note]

    # Turn 2a: successor Todo supplies its own identity (distinct acceptance_digest) -> FoldToReceipt cleanly folds todo1!
    seen_t2_id: list[dict] = []
    res_t2_id = run_loopx_turn_once(
        _plan_turn(route, "turn-succ-2a", todo_id=todo2_id),
        project=proj,
        runtime_root=rt,
        goal_id=goal_id,
        timeout_seconds=10.0,
        execute=True,
        semantic_unit_fold={
            "enabled": True,
            "todo_id": todo2_id,
            "context_epoch": epoch_val,
            "parent_prefix": shared_prefix,
            "exploratory_context": turn2_exp,
            "verifier_gate": {
                "enabled": True,
                "identity": identity_todo2,
            },
        },
        **_completion_callbacks(todo2_id, seen_t2_id, result_kind="validated_progress"),
    )
    assert res_t2_id["ok"] is True
    assert len(seen_t2_id) == 1
    assert seen_t2_id[0]["semantic_unit_fold"]["operator"] == "FoldToReceipt"
    assert seen_t2_id[0]["semantic_unit_fold"]["verifier_gate"]["identity"]["todo_id"] == todo1_id
    assert seen_t2_id[0]["semantic_unit_fold"]["verifier_gate"]["summary_ref"] == str(summary1)
    assert raw_todo1_item not in seen_t2_id[0]["exploratory_context"]
    assert todo2_note in seen_t2_id[0]["exploratory_context"]
    prompt_t2_id = codex_cli_prompt(seen_t2_id[0])
    assert "verified-trace-0-successor-acceptance-digest-isolation" not in prompt_t2_id
    assert "TODO2_FRESH_CONTEXT_KEEP" in prompt_t2_id

    # Turn 2b: successor Todo supplies a full verifier_gate payload for todo2 with its own acceptance_digest -> still FoldToReceipt!
    seen_t2_full: list[dict] = []
    res_t2_full = run_loopx_turn_once(
        _plan_turn(route, "turn-succ-2b", todo_id=todo2_id),
        project=proj,
        runtime_root=rt,
        goal_id=goal_id,
        timeout_seconds=10.0,
        execute=True,
        semantic_unit_fold={
            "enabled": True,
            "todo_id": todo2_id,
            "context_epoch": epoch_val,
            "parent_prefix": shared_prefix,
            "exploratory_context": turn2_exp,
            "verifier_gate": {
                "enabled": True,
                "identity": identity_todo2,
                "receipt_ref": str(receipt2),
                "overlap": "low",
                "open_obligations": False,
                "receipt": {
                    "identity": identity_todo2,
                    "oracle_evidence_ref": str(oracle2),
                    "source_ref": str(raw_source2),
                    "falsification_refs": [],
                    "verdict": "passed",
                    "summary_ref": str(summary2),
                },
                "evidence_records": [
                    {"ref": str(oracle2), "role": "oracle_evidence", "identity": identity_todo2},
                    {"ref": str(raw_source2), "role": "source", "identity": identity_todo2},
                    {"ref": str(summary2), "role": "summary", "identity": identity_todo2},
                ],
            },
        },
        **_completion_callbacks(todo2_id, seen_t2_full, result_kind="validated_progress"),
    )
    assert res_t2_full["ok"] is True
    assert len(seen_t2_full) == 1
    assert seen_t2_full[0]["semantic_unit_fold"]["operator"] == "FoldToReceipt"
    assert raw_todo1_item not in seen_t2_full[0]["exploratory_context"]
    assert todo2_note in seen_t2_full[0]["exploratory_context"]

    # Turn 2c: unscoped acceptance_digest change (reqTodoId is None) STILL fails closed with KeepRaw / verifier_scope_mismatch.
    seen_t2_unscoped: list[dict] = []
    res_t2_unscoped = run_loopx_turn_once(
        _plan_turn(route, "turn-succ-2c", todo_id=todo2_id),
        project=proj,
        runtime_root=rt,
        goal_id=goal_id,
        timeout_seconds=10.0,
        execute=True,
        semantic_unit_fold={
            "enabled": True,
            "todo_id": todo2_id,
            "context_epoch": epoch_val,
            "parent_prefix": shared_prefix,
            "exploratory_context": turn2_exp,
            "verifier_gate": {
                "enabled": True,
                "acceptance_digest": digest_todo2,
            },
        },
        **_completion_callbacks(todo2_id, seen_t2_unscoped, result_kind="validated_progress"),
    )
    assert res_t2_unscoped["ok"] is True
    assert len(seen_t2_unscoped) == 1
    assert seen_t2_unscoped[0]["semantic_unit_fold"]["operator"] == "KeepRaw"
    assert seen_t2_unscoped[0]["semantic_unit_fold"]["fallback_reason"] == "verifier_scope_mismatch"
    assert seen_t2_unscoped[0]["exploratory_context"] == turn2_exp

    # Turn 2d: same-Todo (todo1_id) changed acceptance_digest STILL fails closed with KeepRaw / verifier_scope_mismatch.
    identity_todo1_drifted = {**identity_todo1, "acceptance_digest": digest_todo2}
    seen_t2_same_drift: list[dict] = []
    res_t2_same_drift = run_loopx_turn_once(
        _plan_turn(route, "turn-succ-2d", todo_id=todo2_id),
        project=proj,
        runtime_root=rt,
        goal_id=goal_id,
        timeout_seconds=10.0,
        execute=True,
        semantic_unit_fold={
            "enabled": True,
            "todo_id": todo2_id,
            "context_epoch": epoch_val,
            "parent_prefix": shared_prefix,
            "exploratory_context": turn2_exp,
            "verifier_gate": {
                "enabled": True,
                "identity": identity_todo1_drifted,
                "receipt_ref": str(receipt1),
                "overlap": "low",
                "open_obligations": False,
                "receipt": {
                    "identity": identity_todo1_drifted,
                    "oracle_evidence_ref": str(oracle1),
                    "source_ref": str(raw_source1),
                    "falsification_refs": [],
                    "verdict": "passed",
                    "summary_ref": str(summary1),
                },
                "evidence_records": [
                    {"ref": str(oracle1), "role": "oracle_evidence", "identity": identity_todo1_drifted},
                    {"ref": str(raw_source1), "role": "source", "identity": identity_todo1_drifted},
                    {"ref": str(summary1), "role": "summary", "identity": identity_todo1_drifted},
                ],
            },
        },
        **_completion_callbacks(todo2_id, seen_t2_same_drift, result_kind="validated_progress"),
    )
    assert res_t2_same_drift["ok"] is True
    assert len(seen_t2_same_drift) == 1
    assert seen_t2_same_drift[0]["semantic_unit_fold"]["operator"] == "KeepRaw"
    assert seen_t2_same_drift[0]["semantic_unit_fold"]["fallback_reason"] == "verifier_scope_mismatch"
    assert seen_t2_same_drift[0]["exploratory_context"] == turn2_exp

    # Turn 2e: deleting todo1's summary file while successor todo2 passes its own identity STILL fails closed.
    summary1.unlink()
    seen_t2_missing: list[dict] = []
    res_t2_missing = run_loopx_turn_once(
        _plan_turn(route, "turn-succ-2e", todo_id=todo2_id),
        project=proj,
        runtime_root=rt,
        goal_id=goal_id,
        timeout_seconds=10.0,
        execute=True,
        semantic_unit_fold={
            "enabled": True,
            "todo_id": todo2_id,
            "context_epoch": epoch_val,
            "parent_prefix": shared_prefix,
            "exploratory_context": turn2_exp,
            "verifier_gate": {
                "enabled": True,
                "identity": identity_todo2,
            },
        },
        **_completion_callbacks(todo2_id, seen_t2_missing, result_kind="validated_progress"),
    )
    assert res_t2_missing["ok"] is True
    assert len(seen_t2_missing) == 1
    assert seen_t2_missing[0]["semantic_unit_fold"]["operator"] == "KeepRaw"
    assert seen_t2_missing[0]["semantic_unit_fold"]["fallback_reason"] == "missing_verifier_evidence"
    assert seen_t2_missing[0]["exploratory_context"] == turn2_exp


def test_turn_journal_persists_host_capabilities_erasure_mode_and_fallback_reason(
    tmp_path: Path,
) -> None:
    """Turn journal records effective history_erasure_mode, host_capabilities, and fallback_reason per host tier."""
    from loopx.control_plane.turn_driver.journal_store import turn_journal_path

    project, runtime, registry = _write_live_fixture(tmp_path, provider="file")
    route = ["--registry", str(registry), "--runtime-root", str(runtime)]
    goal_id = "loopx-turn-fixture"
    bloat = "verbose exploratory payload for host capability tier routing " * 240
    turn_exp = [{"todo_id": "todo_fixture0001", "step": 1, "output": bloat}]

    cases = [
        ("dsh", "resume", "FoldToReceipt", "in_session_surface_replace", None, "in_tree_span_fold"),
        # A plain callback cannot attest a native app-server launch.
        ("codex-app-server", "resume", "KeepRaw", "retain_native_keep_raw", "missing_revert_anchor", "in_tree_span_fold"),
        ("codex-cli-hooks", "resume", "FoldToReceipt", "hook_span_fold", None, "fold_and_prefetch"),
        ("codex-cli", "resume", "KeepRaw", "retain_native_keep_raw", "native_resume_retains_history", None),
        ("codex-cli", "start_new", "FoldToReceipt", "fresh_session_boundary", None, None),
    ]
    for idx, (host_kind, session_action, expected_op, expected_mode, expected_fallback, required_flag) in enumerate(cases):
        plan = _plan_turn(route, f"turn-cap-tier-{idx}-{host_kind}")
        host_entry = {**dict(plan.get("host") or {}), "kind": host_kind}
        host_entry.pop("supported_capabilities", None)
        plan["host"] = host_entry
        plan["session"] = {
            **dict(plan.get("session") or {}),
            "action": session_action,
            "context_policy": {
                **dict((plan.get("session") or {}).get("context_policy") or {}),
                "mode": "resume" if session_action == "resume" else "fresh",
            },
        }
        seen: list[dict] = []
        res = run_loopx_turn_once(
            plan,
            project=project,
            runtime_root=runtime,
            goal_id=goal_id,
            timeout_seconds=10.0,
            execute=True,
            semantic_unit_fold={
                "enabled": True,
                "todo_id": "todo_fixture0001",
                "context_epoch": f"epoch-tier-{idx}",
                "parent_prefix": {"policy": "preserve"},
                "exploratory_context": turn_exp,
                "baseline_text": bloat,
                "min_net_savings_tokens": 64,
            },
            **_completion_callbacks("todo_fixture0001", seen, result_kind="validated_completion"),
        )
        assert res["ok"] is True
        settled_fold = res.get("semantic_unit_fold")
        assert isinstance(settled_fold, dict), f"missing settlement fold receipt for {host_kind}"
        assert settled_fold["operator"] == expected_op
        assert settled_fold["history_erasure_mode"] == expected_mode
        assert settled_fold["fallback_reason"] == expected_fallback
        assert isinstance(settled_fold["host_capabilities"], list)
        if required_flag is not None:
            assert required_flag in settled_fold["host_capabilities"]
        if host_kind == "codex-cli":
            assert "in_tree_span_fold" not in settled_fold["host_capabilities"]
            assert "fold_and_prefetch" not in settled_fold["host_capabilities"]

        # Turn 2 projects the prior fold decision into its persisted immutable Turn journal.
        plan2 = _plan_turn(route, f"turn-cap-tier-{idx}-{host_kind}-t2")
        host_entry2 = {**dict(plan2.get("host") or {}), "kind": host_kind}
        host_entry2.pop("supported_capabilities", None)
        plan2["host"] = host_entry2
        plan2["session"] = {
            **dict(plan2.get("session") or {}),
            "action": session_action,
            "context_policy": {
                **dict((plan2.get("session") or {}).get("context_policy") or {}),
                "mode": "resume" if session_action == "resume" else "fresh",
            },
        }
        seen2: list[dict] = []
        res2 = run_loopx_turn_once(
            plan2,
            project=project,
            runtime_root=runtime,
            goal_id=goal_id,
            timeout_seconds=10.0,
            execute=True,
            semantic_unit_fold={
                "enabled": True,
                "todo_id": "todo_fixture0002",
                "context_epoch": f"epoch-tier-{idx}",
                "parent_prefix": {"policy": "preserve"},
            },
            **_completion_callbacks("todo_fixture0002", seen2, result_kind="validated_progress"),
        )
        assert res2["ok"] is True
        turn2_key = str((plan2.get("transaction") or {})["turn_key"])
        journal2_file = turn_journal_path(runtime, goal_id=goal_id, turn_key=turn2_key)
        journal2 = json.loads(journal2_file.read_text(encoding="utf-8"))
        recorded = journal2.get("semantic_unit_fold")
        assert isinstance(recorded, dict), f"missing persisted Turn 2 journal fold for {host_kind}"
        assert recorded["operator"] == expected_op
        assert recorded["history_erasure_mode"] == expected_mode
        assert isinstance(recorded["host_capabilities"], list)
        if required_flag is not None:
            assert required_flag in recorded["host_capabilities"]
        if expected_op == "KeepRaw":
            assert recorded["fallback_reason"] == expected_fallback
            if host_kind == "codex-cli":
                assert "in_tree_span_fold" not in recorded["host_capabilities"]


@pytest.mark.parametrize("effect", [
    "ack", "lost_ack", "stale", "steered", "other_thread", "rpc_rejected", "below", "unknown",
    "missing_receipt", "substituted_receipt", "receipt_link", "foreign_source", "stale_proof", "stale_epoch",
])
def test_native_fold_from_validated_task_through_resume(tmp_path: Path, effect: str) -> None:
    """The ordinary journal and projection must deliver an attested, single-turn native suffix."""
    from contextlib import contextmanager
    from loopx.capabilities.native_chat.codex_task_fold import prepare_codex_task_fold
    from loopx.control_plane.turn_driver.decision_capture import LocalChatHostRunner
    from loopx.control_plane.turn_driver.journal_store import turn_journal_path

    project, runtime, registry = _write_live_fixture(tmp_path, provider="file")
    route = ["--registry", str(registry), "--runtime-root", str(runtime)]
    goal_id = "loopx-turn-fixture"
    tip = "native-task-A"
    marker = "Keep the confirmed defect and the next test."
    reverts: list[dict] = []
    prompts: list[str] = []

    class Native:
        thread_id = "native-bound-thread"
        response_timeout_sec = 2
        current_turn_id = ""
        history = [tip, "retained"]
        guarded = False

        @contextmanager
        def _launch_guard(self):
            self.guarded = True
            try:
                yield
            finally:
                self.guarded = False

        def _background_terminals(self, _deadline):
            return []

        def _control_items(self, method, params, _deadline):
            assert method == "thread/items/list" and params == {"turnId": tip}
            messages = [prompts[0]] + (["user steering"] if effect == "steered" else [])
            for text in messages:
                yield {"turnId": tip, "item": {"type": "userMessage", "content": [{"type": "text", "text": text}]}}

        def _request(self, method, params, *, deadline=None, write_guard=None):
            assert params["threadId"] == self.thread_id
            if method == "thread/turns/list":
                assert params["sortDirection"] == "desc" and params["limit"] == 2
                return {"data": [{"id": uid, "status": "completed"} for uid in self.history[:2]]}
            assert method == "thread/revert"
            with write_guard():
                assert self.guarded
                reverts.append(params)
            if effect == "rpc_rejected":
                raise OSError("rejected")
            self.history = self.history[1:]
            if effect == "lost_ack":
                raise OSError("acknowledgement lost")
            return {"thread": {"id": self.thread_id}}

    native = Native()

    def run(index: int) -> dict:
        todo = f"todo_fixture000{index}"
        plan = _plan_turn(route, f"loopx-task-{index}")
        plan["host"] = {"kind": "codex-app-server"}
        plan["session"] = {**plan["session"], "action": "resume", "context_policy": {"mode": "resume"}}
        callbacks = _completion_callbacks(todo, [], result_kind="validated_completion" if index == 1 else "validated_progress")
        result = callbacks["host_runner"]

        def managed(request):
            prompt, observe = prepare_codex_task_fold(native, request, f"input {index}")
            prompts.append(prompt)
            native.current_turn_id = tip if index == 1 else "native-task-B"
            observe(native.current_turn_id, None if effect == "unknown" else {
                "last": {"totalTokens": 750}, "total": {"totalTokens": 20000}, "modelContextWindow": 1000,
            })
            native.current_turn_id = ""
            return result(request)

        callbacks["host_runner"] = LocalChatHostRunner(managed)
        completed = run_loopx_turn_once(
            plan, project=project, runtime_root=runtime, goal_id=goal_id, timeout_seconds=10.0,
            execute=True, semantic_unit_fold={
                "enabled": True, "todo_id": todo, "context_epoch": "stable",
                "parent_prefix": {"policy": "preserve"}, "baseline_text": "exploration " * 1400,
                "failure_facts": ["test failed"], "open_obligations": [marker],
                "before_turn_id": "invented", "reclaim_bounds": {"before_turn_id": "invented"},
                **({"source_ref": {"path": "other.json", "sha256": "d" * 64}} if effect == "foreign_source" else {}),
                "high_watermark_ratio": 0.8 if effect == "below" else 0.75, "high_watermark_tokens": 750,
            }, **callbacks,
        )
        assert completed["ok"] is True, completed
        key = plan["transaction"]["turn_key"]
        journal = json.loads(turn_journal_path(runtime, goal_id=goal_id, turn_key=key).read_text())
        if index == 1:
            assert journal["native_revert_anchor"]["before_turn_id"] == tip
            return completed["semantic_unit_fold"]
        return journal["semantic_unit_fold"]

    source = run(1)
    if effect == "foreign_source":
        assert source["operator"] == "KeepRaw"
        assert not reverts
        return
    assert source["operator"] == "FoldToReceipt", source
    assert source["reclaim_bounds"]["before_turn_id"] == tip
    path = Path(source["receipt_mu"]["source_ref"]["path"])
    if effect == "missing_receipt":
        path.unlink()
    if effect == "substituted_receipt":
        path.write_text("{}")
    if effect == "receipt_link":
        path.symlink_to(path.rename(tmp_path / "indirect.json"))
    if effect in {"stale_proof", "stale_epoch"}:
        old_key = json.loads(path.read_text())["turn_key"]
        old = turn_journal_path(runtime, goal_id=goal_id, turn_key=old_key)
        old_journal = json.loads(old.read_text())
        if effect == "stale_epoch":
            old_journal["semantic_unit_anchor"]["context_epoch"] = "replaced"
        else:
            old_journal.pop("native_revert_anchor")
        old.write_text(json.dumps(old_journal))
    if effect == "stale":
        native.history.insert(0, "later-user-work")
    if effect == "other_thread":
        native.thread_id = "another"
    applied = run(2)
    assert applied["preserved_failure_facts"] == ["test failed"]
    assert applied["preserved_open_obligations"] == [marker]
    if effect in {"ack", "lost_ack", "rpc_rejected"}:
        assert reverts == [{"threadId": "native-bound-thread", "beforeTurnId": tip}]
    else:
        assert not reverts
    if effect in {"ack", "lost_ack"}:
        assert native.history == ["retained"]
        assert applied["reverted_before_turn_id"] == tip
        assert marker in prompts[-1] and "test failed" in prompts[-1]
    else:
        assert tip in native.history
        assert applied["operator"] == "KeepRaw"
        assert applied["history_erasure_mode"] == "retain_native_keep_raw"
        assert prompts[-1] == "input 2"
        if effect in {"below", "unknown"}:
            assert applied["fallback_reason"] == "context_below_high_watermark"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_next_fold_carries_pending_obligations_from_delivered_receipt(tmp_path: Path, provider: str) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    route = ["--registry", str(registry), "--runtime-root", str(runtime)]
    goal_id = "loopx-turn-fixture"
    todo = "todo_fixture0001"
    trace = []
    for index in range(3):
        if index:
            previous = todo
            todo = str(add_goal_todo(
                registry_path=registry, runtime_root_arg=str(runtime), goal_id=goal_id,
                role="agent", text=f"Verify continuation {index}", priority="P1",
            )["todo"]["todo_id"])
            complete_goal_todo(
                registry_path=registry, runtime_root_arg=str(runtime), goal_id=goal_id,
                todo_id=previous, agent_id="codex-fixture", evidence=f"Finished stage {index}",
            )
        seen: list[dict] = []
        trace.append({"todo_id": todo, "output": "verbose evidence " * 1000})
        result = run_loopx_turn_once(
            _plan_turn(route, f"carry-{index}", todo_id=todo),
            project=project, runtime_root=runtime, goal_id=goal_id, timeout_seconds=10.0, execute=True,
            semantic_unit_fold={
                "enabled": True, "todo_id": todo, "context_epoch": "carry",
                "parent_prefix": "unchanged", "exploratory_context": trace,
                "baseline_text": "verbose evidence " * 1000,
                "open_obligations": [f"pending-check-{index}"],
                "failure_facts": [f"failure-{index}"],
            },
            **_completion_callbacks(todo, seen, result_kind="validated_completion" if index < 2 else "validated_progress"),
        )
        assert result["ok"] is True
        if index:
            assert seen[0]["semantic_unit_fold"]["operator"] == "FoldToReceipt"
            prompt = codex_cli_prompt(seen[0])
            for prior in range(index):
                assert f"pending-check-{prior}" in prompt
                assert f"failure-{prior}" in prompt
        if index < 2:
            assert result["semantic_unit_fold"]["operator"] == "FoldToReceipt"
            fold = result["semantic_unit_fold"]
            assert fold["preserved_open_obligations"] == [f"pending-check-{n}" for n in range(index + 1)]
            assert fold["preserved_failure_facts"] == [f"failure-{n}" for n in range(index + 1)]
        trace = [trace[-1]]


def _perturb_fold_stores(file: Path, db: Path, file_case: str, sql_case: str) -> None:
    from contextlib import closing
    import hashlib
    import sqlite3

    if file_case == "absent":
        file.unlink()
    elif file_case == "corrupt":
        file.write_bytes(b"[]")
    elif file_case == "invalid":
        file.write_bytes(b"{")
    elif file_case == "different":
        file.write_text(json.dumps({**json.loads(file.read_bytes()), "anchors": {"extra": {}}}))
    if sql_case == "database":
        db.write_bytes(b"not a database")
    elif sql_case != "valid":
        with closing(sqlite3.connect(db, isolation_level=None)) as conn:
            if sql_case == "absent":
                conn.execute("DELETE FROM semantic_unit_fold_records")
            elif sql_case == "digest":
                conn.execute("UPDATE semantic_unit_fold_records SET state_sha256 = 'wrong'")
            else:
                value = "{" if sql_case == "corrupt" else "null"
                conn.execute("UPDATE semantic_unit_fold_records SET state_json=?, state_sha256=?",
                             (value, hashlib.sha256(value.encode()).hexdigest()))


def _observe_fold_stores(root: Path, file_case: str, sql_case: str, basis: str = "intact") -> tuple[str, bool]:
    """Settle one real turn, perturb the observations, then reopen both mirrors and the source."""
    from contextlib import closing
    import hashlib
    import sqlite3
    from loopx.control_plane.turn_driver import todo_unit_settlement as folds

    text = "long exploratory output " * 1000
    request = {"parent_prefix": "policy", "exploratory_context": [{"todo_id": "first", "output": text}]}
    session = {"action": "start_new", "context_epoch": "epoch-1"}
    args = dict(
        plan={"session": session, "host": {"kind": "dsh", "supported_capabilities": ["in_tree_span_fold"]}},
        goal_id="goal", agent_id="worker", journal_path=root / "turns" / "one.json",
        turn_key="one", settlement_lineage={"todo_id": "first"},
        options={"host": "dsh", "host_input_renderer": json.dumps, "semantic_unit_fold": {
            "enabled": True, "baseline_text": text, "surface_op": "replace",
        }},
    )
    meta, prepared = folds.prepare_turn_semantic_unit_context(
        **args, request=request, existing_journal=None, needs_host=True,
    )
    journal = {**meta, "request": prepared, "writeback": {"ok": True, "completion": {"event_id": "done"}}}

    def commit():
        return folds.commit_turn_semantic_unit_fold_after_settlement(
            **args, settled={"ok": True, "status": "committed", "effects": {"quota_spent": True}},
            result={"result_kind": "validated_completion", "summary": "verified"}, journal=journal,
        )

    fold = commit()
    assert fold["operator"] == "FoldToReceipt" and fold["replayed"] is False
    scope = "turn_driver:goal:worker:epoch-1"
    file, db = folds._store_paths(root, scope)
    receipt = root / "semantic_unit_fold" / "receipts" / (hashlib.sha256(b"one").hexdigest() + ".json")

    def reopen():
        state = json.loads(file.read_bytes())
        assert state["scope_key"] == scope and state["latest_committed_fold"] == fold
        assert state["folds"] == {"first:one:done:epoch-1": fold}
        encoded = json.dumps(state, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        with closing(sqlite3.connect(db)) as conn:
            assert conn.execute("SELECT scope_key,state_json,state_sha256 FROM semantic_unit_fold_records").fetchall() == [
                (scope, encoded, hashlib.sha256(encoded.encode()).hexdigest()),
            ]
        assert list(receipt.parent.glob("*.json")) == [receipt]
        raw = receipt.read_bytes()
        assert fold["receipt_mu"]["source_ref"] == {"path": str(receipt), "sha256": hashlib.sha256(raw).hexdigest()}
        assert json.loads(raw) == {
            "goal_id": "goal", "agent_id": "worker", "todo_id": "first", "turn_instance_id": "one",
            "turn_key": "one", "completion_receipt_id": "done", "summary": "verified",
            "work_evidence": None, "validation_evidence": None,
        }

    reopen()
    _perturb_fold_stores(file, db, file_case, sql_case)
    if basis == "epoch":
        session["context_epoch"] = "epoch-2"
    elif basis == "missing":
        receipt.unlink()
    elif basis == "tampered":
        receipt.write_bytes(b"{}")

    def snapshot():
        return {p: p.read_bytes() for p in [db, *file.parent.rglob("*.json")] if p.exists()}

    before = snapshot()
    empty = file_case == sql_case == "absent"
    conflict = file_case not in ("valid", "absent") or sql_case not in ("valid", "absent")
    next_args = {**args, "turn_key": "two", "settlement_lineage": {"todo_id": "second"}}
    meta, delivered = folds.prepare_turn_semantic_unit_context(
        **next_args, request={**request, "semantic_unit_fold": fold} if empty else request,
        existing_journal={"semantic_unit_fold": fold} if basis == "epoch" else None,
        needs_host=conflict or basis != "intact",
    )
    projected = delivered.get("semantic_unit_fold", {})
    admitted = projected.get("operator") == "FoldToReceipt"
    if empty:
        assert meta is None and delivered == request and snapshot() == before
        _, retry = folds.prepare_turn_semantic_unit_context(
            **next_args, request=request, existing_journal={"semantic_unit_fold": fold}, needs_host=True,
        )
        assert retry["semantic_unit_fold"]["operator"] == "KeepRaw"
        assert commit() is None and snapshot() == before
        return "empty", admitted
    if conflict or basis != "intact":
        reason = "store_digest_conflict" if conflict else (
            "context_epoch_mismatch" if basis == "epoch" else "source_digest_mismatch"
        )
        assert meta == {"semantic_unit_fold": projected}
        assert projected["operator"] == "KeepRaw" and projected["fallback_reason"] == reason
        assert projected.get("reclaim_bounds") is None
        assert delivered["exploratory_context"] == request["exploratory_context"]
        if conflict:
            assert folds._read_store_state(file, db, scope) == ({}, True)
        assert snapshot() == before
        assert commit() is None and snapshot() == before
        return "conflict" if conflict else "agree", admitted
    assert admitted and projected["receipt_mu"] == fold["receipt_mu"]
    assert delivered["exploratory_context"][0]["replaced_by_semantic_unit_fold"] is True
    reopen()
    assert commit() == {**fold, "replayed": True, "executed": False}
    reopen()
    if file_case == "absent":
        assert db.read_bytes() == before[db]
        return "healFile", admitted
    if sql_case == "absent":
        assert file.read_bytes() == before[file]
        return "healSqlite", admitted
    assert snapshot() == before
    return "agree", admitted


def test_fold_store_observations_match_lean(tmp_path: Path) -> None:
    import itertools
    import shutil

    labels = {"absent": ".absent", "corrupt": ".corrupt", "valid": "(.valid 1)", "different": "(.valid 2)"}
    checks = []
    for file, sql in [*itertools.product(("absent", "corrupt", "valid"), repeat=2), ("different", "valid")]:
        effect, admitted = _observe_fold_stores(tmp_path / f"{file}-{sql}", file, sql)
        pair = f"{labels[file]} {labels[sql]}"
        checks.extend([
            f"example : reconcile {pair} = .{effect} := by decide",
            f"example : admitFoldStore {pair} true true = {str(admitted).lower()} := by decide",
        ])
    if shutil.which("lean"):
        model = (Path(__file__).resolve().parents[2] / "regression" / "FoldParity.lean").read_text()
        cmd = ["lean", "-DwarningAsError=true", "--stdin"]
        source = "\n".join([model, "open FoldParity", *checks])
        subprocess.run(cmd, input=source, check=True, text=True, timeout=60)
        wrong = "example : admitFoldStore .corrupt (.valid 1) true true = true := by decide"
        rejected = subprocess.run(cmd, input=source + "\n" + wrong, text=True, capture_output=True, timeout=60)
        assert rejected.returncode == 1 and "is false" in rejected.stdout


@pytest.mark.parametrize("file,sql,basis", [
    ("invalid", "valid", "intact"), ("valid", "null", "intact"),
    ("valid", "digest", "intact"), ("valid", "database", "intact"),
    ("valid", "valid", "epoch"), ("valid", "valid", "tampered"), ("valid", "valid", "missing"),
])
def test_fold_store_rejects_invalid_basis(tmp_path: Path, file: str, sql: str, basis: str) -> None:
    assert not _observe_fold_stores(tmp_path, file, sql, basis)[1]
