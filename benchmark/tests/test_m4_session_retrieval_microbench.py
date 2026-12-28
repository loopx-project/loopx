"""Tests for the lean M4 Session Retrieval microbenchmark against shipped Workbench TypeScript engine."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from benchmark.microbench import m4_session_retrieval as m4
from benchmark.microbench.m4_contribute import locate_observations, make_challenge
from benchmark.microbench.m4_live_replay import WORKBENCH_DAEMON_BIN, run_m4_live_pilot
from benchmark.microbench.m4_session_retrieval import (
    find_node24_binary,
    M4_MAX_HIT_CHARS,
    M4_MAX_READ_SLICE_CHARS,
    M4_MAX_SEARCH_TOTAL_CHARS,
    M4A_SCENARIO_ID,
    M4B_SCENARIO_ID,
    M4DecisionPoint,
    audit_m4_solver_view_integrity,
    build_m4a_task_panel,
    build_m4b_task_panel,
    normalize_m4_scenario_id,
    run_m4_tier0_gate,
    run_workbench_retrieval_batch,
)
from benchmark.microbench.metrics import assert_public_safe_payload
from benchmark.microbench.run import main as microbench_cli_main, render_microbench_markdown


def test_m4_panels_and_solver_view_anti_leakage() -> None:
    m4a = build_m4a_task_panel()
    m4b = build_m4b_task_panel()
    assert len(m4a) == 12
    assert len(m4b) == 12
    assert sum(1 for t in m4b if not t.has_relevant_clue) == 1
    assert {t.scope_kind for t in m4a} == {"workers", "handover", "peers"}

    audit = audit_m4_solver_view_integrity((*m4a, *m4b))
    assert audit["passed"] is True
    assert audit["violations"] == []

    # Injecting the hidden oracle module into handoff_summary must fail solver-view audit:
    leaked = M4DecisionPoint(
        **{
            **m4a[0].__dict__,
            "handoff_summary": "Patch monotonic_epoch_guard.py immediately",
        }
    )
    failed_audit = audit_m4_solver_view_integrity((leaked,))
    assert failed_audit["passed"] is False
    assert any("leaked_oracle_module" in v for v in failed_audit["violations"])


def test_bound_handover_reads_distinguish_hits_from_complete_tool_output() -> None:
    base = next(t for t in build_m4a_task_panel() if t.scope_kind == "handover")

    def report(i: int, output: str) -> m4.M4ToolEventSpec:
        return m4.M4ToolEventSpec(f"entry_{i}", "exec_command", "read report", "log", 0, output)

    tools = (report(0, "unrelated"), report(1, "visible\ncomplete"), report(2, "x" * 2400))
    tasks = (replace(base, prior_tools=tools, search_query="report"),)
    normal = run_workbench_retrieval_batch(tasks)["task_results"][0]
    replay = run_workbench_retrieval_batch(tasks, read_handover_hits=True)["task_results"][0]
    sizes = replay.pop("hit_read_chars")
    positions = replay.pop("read_tool_indices")
    assert len(sizes) == len(positions) == 3
    assert all(0 < n <= 1400 for n in sizes)
    assert positions.count(None) == 1
    assert sorted(i for i in positions if i is not None) == [0, 1]
    assert replay == normal
    assert "visible" not in json.dumps(replay)
    with pytest.raises(ValueError, match="Only handover"):
        run_workbench_retrieval_batch((replace(base, scope_kind="workers"),), read_handover_hits=True)


def test_m4_live_prompt_declares_fresh_per_session_probe_budget() -> None:
    from benchmark.microbench.m4_live_replay import _adapt_task_for_live_workspace, build_m4_live_prompt

    task, _, _ = _adapt_task_for_live_workspace(build_m4a_task_panel()[0], 0)
    prompts = {
        arm: build_m4_live_prompt(task, arm=arm)
        for arm in ("A0", "A1_T_gated", "A1_T_passive", "D_oracle", "A3")
    }
    for prompt in prompts.values():
        assert "per session" in prompt
        assert "do NOT count against your" in prompt
    header = prompts["A0"].split("Handoff summary:", 1)[0]
    assert all(p.split("Handoff summary:", 1)[0] == header for p in prompts.values())
    assert "[Full Prior Session History]" in prompts["A3"]
    assert "were run in the prior session and do NOT count" in prompts["A3"]
    # The A0 prompt must never mention probe history from a prior session being shown.
    assert "[Full Prior Session History]" not in prompts["A0"]


def test_m4_tier0_gate_executes_real_workbench_ts_engine() -> None:
    report = run_m4_tier0_gate()
    assert report["passed"] is True
    assert report["engine_kind"] == "workbench_typescript_sqlite_provider"
    assert report["wall_seconds"] < 15.0

    bnd = report["boundary"]
    assert bnd["preview_ok"] is True
    assert bnd["disabled_ok"] is True
    assert bnd["rejection_rate"] == 1.0
    assert bnd["rejected_count"] == bnd["tested_rejections"] == 12

    caps = report["observed_caps"]
    assert 0 < caps["max_hit_chars"] <= M4_MAX_HIT_CHARS
    assert 0 < caps["max_search_total_chars"] <= M4_MAX_SEARCH_TOTAL_CHARS
    assert 0 < caps["max_slice_chars"] <= M4_MAX_READ_SLICE_CHARS
    assert {"credential_secret", "absolute_path", "raw_env_value"}.issubset(
        set(caps["redaction_categories_triggered"])
    )

    prompt_probe = report["prompt_probe"]
    if prompt_probe["native_prompt_mode_decoupled"]:
        assert prompt_probe["gated_idle_byte_identical_to_off"] is True
    else:
        assert prompt_probe["gated_idle_byte_identical_to_off"] is None
        assert prompt_probe["gated_idle_chars"] is None
    assert prompt_probe["passive_standing_tax_chars"] > 0
    assert "arm_evaluations" not in report
    assert (
        report["model_outcomes_measured"] is report["eligible_for_promotion"] is False
    )
    assert report["public_handoff_pairs"]
    assert all(
        pair["with_evidence_passed"] and pair["control_passed"]
        for pair in report["public_handoff_pairs"]
    )
    assert report["scenarios"][1]["checks"]["retry_collapse"]
    assert_public_safe_payload(report, label="test_m4_report")


def test_query_and_retry_collapse_mutations(monkeypatch: pytest.MonkeyPatch) -> None:
    task = build_m4a_task_panel()[0]
    leak = replace(task, search_query=task.hidden_true_fix_module.split("::")[-1])
    with pytest.raises(ValueError, match="integrity"):
        run_workbench_retrieval_batch((leak,))
    batch = run_workbench_retrieval_batch(build_m4b_task_panel())
    assert all(row["retry_counts"] == [3] for row in batch["task_results"])
    batch["task_results"][0]["retry_counts"] = [1, 1, 1]
    monkeypatch.setattr(m4, "run_workbench_retrieval_batch", lambda tasks: batch)
    report = run_m4_tier0_gate(scenarios=["m4b"])
    assert not report["passed"]
    assert "retry_collapse" in report["scenarios"][0]["violations"]


def test_private_prefix_never_becomes_a_fixture() -> None:
    def source() -> Iterator[bytes]:
        yield b'{"payload":{"type":"custom_tool_call_output","output":"Exit code: 127 private"}}'
        yield b'{"type":"tool.end","exit_code":2,"output":"private"}'
        yield b'{"type":"GENERIC","step_index":7,"content":"private"}'
        raise AssertionError("read beyond cutoff")

    report = locate_observations(source(), 3)
    assert report["recent_candidates"] == [
        {"line": 1, "exit": None},
        {"line": 2, "exit": 2},
        {"line": 3, "exit": None},
    ]
    assert "private" not in json.dumps(report)
    assert locate_observations([b"{}"], 1)["recent_candidates"] == []
    with pytest.raises(ValueError, match="exceeds"):
        locate_observations([], 1)
    with pytest.raises(ValueError, match="^Invalid JSON at line 1$"):
        locate_observations([b"private"], 1)


def test_challenge_isolates_rubric_and_changes_one_observation(tmp_path: Path) -> None:
    out = tmp_path / "review"
    make_challenge("queue_drain", out)
    key = json.loads((out / "key.json").read_text())
    views = {
        key[label]: json.loads((out / f"{label}.json").read_text())
        for label in ("a", "b")
    }
    yes, no = views["with_evidence"], views["without_evidence"]
    assert set(yes) == set(no) == {"request", "handoff", "history"}
    assert yes["handoff"] == no["handoff"]
    assert "unacknowledged lease" in json.dumps(yes)
    assert "unacknowledged lease" not in json.dumps(no)
    assert sum(a != b for a, b in zip(yes["history"], no["history"], strict=True)) == 1
    with pytest.raises(FileExistsError):
        make_challenge("queue_drain", out)


def test_matched_handoffs_resist_a_later_hit_and_detect_inverted_labels() -> None:
    # These two short histories have room for another match in the top five.
    # A longer ranking stress case may legitimately lose its clue to a new hit.
    cases = Path(m4.__file__).with_name("m4_cases")
    examples = {"public_gallery_layout", "public_tide_board"}
    noisy = []
    for task in m4.load_handoff_pairs(cases):
        if task.task_family not in examples:
            continue
        extra = replace(
            task.prior_tools[-1],
            tool_id="later_report",
            output=f"A copy of the {task.search_query} report was filed.",
            exit_code=0,
        )
        noisy.append(replace(task, prior_tools=(*task.prior_tools, extra)))

    assert len(noisy) == 4
    rows = run_workbench_retrieval_batch(noisy)["task_results"]
    assert all(row["hit_count"] > 0 and row["clue_recovered"] for row in rows)

    # Keep the solver input identical. Only the checker sees this inversion.
    inverted = [replace(t, has_relevant_clue=not t.has_relevant_clue) for t in noisy]
    rows = run_workbench_retrieval_batch(inverted)["task_results"]
    assert all(row["hit_count"] > 0 and not row["clue_recovered"] for row in rows)


def test_public_pair_tests_evidence_instead_of_query_hits(tmp_path: Path) -> None:
    path = tmp_path / "sample.json"
    src = Path(m4.__file__).with_name("m4_cases") / "queue_drain.json"
    case = json.loads(src.read_text())
    path.write_text(json.dumps(case))
    positive, control = m4.load_handoff_pairs(tmp_path)
    # Same query, same hits, missing evidence. A hit-count-only gate would pass.
    mutated = replace(positive, prior_tools=control.prior_tools)
    rows = run_workbench_retrieval_batch((control, mutated))["task_results"]
    assert all(row["hit_count"] > 0 for row in rows)
    assert [r["clue_recovered"] for r in rows] == [True, False]
    # Evidence matching is case-insensitive, consistent with Workbench search.
    assert [
        r["clue_recovered"]
        for r in run_workbench_retrieval_batch(
            (replace(positive, evidence_span=case["evidence"].upper()), control)
        )["task_results"]
    ] == [True, True]
    patches: list[dict[str, object]] = [
        {"query": case["evidence"]},
        {"history": []},
        {"raw_log": "unexpected"},
        {"control": case["evidence"]},
        {"control": "drain POST_CUTOFF_FUTURE_EVENT::"},
        {"control": "drain " + "/" + "Users" + "/example/file"},
        {"history": [{"exit": True, "output": "probe"}, *case["history"]]},
    ]
    for patch in patches:
        path.write_text(json.dumps({**case, **patch}))
        with pytest.raises(ValueError):
            m4.load_handoff_pairs(tmp_path)


def test_m4_live_request_is_not_a_pass(tmp_path: Path) -> None:
    output = tmp_path / "live.json"
    assert (
        microbench_cli_main(
            ["--tier", "1", "--suite", "m4", "--output-json", str(output)]
        )
        == 1
    )
    assert json.loads(output.read_text())["tier1"]["passed"] is None


def test_scenario_aliases_and_cli_runner(tmp_path: Path) -> None:
    assert normalize_m4_scenario_id("m4a") == M4A_SCENARIO_ID
    assert normalize_m4_scenario_id("M4a_teammate_handoff_diagnosis") == M4A_SCENARIO_ID
    assert normalize_m4_scenario_id("m4b") == M4B_SCENARIO_ID
    assert normalize_m4_scenario_id("M4b_replan_dead_end_retry") == M4B_SCENARIO_ID
    out_json = tmp_path / "m4_tier0.json"
    out_md = tmp_path / "m4_tier0.md"
    rc = microbench_cli_main(
        [
            "--tier",
            "0",
            "--suite",
            "m4",
            "--format",
            "markdown",
            "--output",
            str(out_md),
            "--output-json",
            str(out_json),
        ]
    )
    assert rc == 0
    parsed = json.loads(out_json.read_text(encoding="utf-8"))
    assert parsed["passed"] is True
    assert parsed["tier0"]["m4_tier0_gate"]["passed"] is True
    assert "M4 Session Retrieval (Workbench TS Engine)" in out_md.read_text(encoding="utf-8")


def test_m4_live_replay_harness_over_real_unix_socket_and_cli() -> None:
    node_bin = find_node24_binary()
    cli_bin = str(WORKBENCH_DAEMON_BIN / "loopx-context")

    stop_after = None

    def _scripted_executor(prompt: str, project_root: Path, extra_env: Mapping[str, str], timeout_s: float) -> dict[str, object]:
        env = {**os.environ, **extra_env, "LOOPX_NODE_BIN": node_bin}
        if "calc.py" in prompt:
            (project_root / "pkg" / "calc.py").write_text(
                "def clamp_score(val: int) -> int:\n    return min(100, max(0, val))\n",
                encoding="utf-8",
            )
            return {"status": "ok", "prompt_tokens": 120, "cached_tokens": 80, "completion_tokens": 30, "total_tokens": 150, "tool_calls": 1, "wall_seconds": 0.1}

        has_socket = "LOOPX_WORKBENCH_MAIN_SOCKET" in extra_env
        used_retrieval = False
        if has_socket and ("[Situation Hint" in prompt or "loopx-context" in prompt):
            loc = subprocess.run(
                [cli_bin, "session", "locate", "--execute"],
                env=env,
                cwd=project_root,
                check=True,
                capture_output=True,
                text=True,
                timeout=timeout_s,
            )
            sref = json.loads(loc.stdout)["context"]["bindings"][0]["session_ref"]
            if stop_after == "locate":
                return {"status": "ok"}
            subprocess.run(
                [cli_bin, "session", "timeline", "--session-ref", sref, "--execute"],
                env=env,
                cwd=project_root,
                check=True,
                capture_output=True,
                text=True,
                timeout=timeout_s,
            )
            if stop_after == "timeline":
                return {"status": "ok"}
            if stop_after == "probe":
                subprocess.run([sys.executable, "run_probe.py", "gamma"], cwd=project_root, check=False)
                return {"status": "ok"}
            used_retrieval = True

        if used_retrieval or "[Verified Prior Evidence Excerpt]" in prompt or "[Full Prior Session History]" in prompt:
            # Skips alpha & beta dead ends; uses the 2-probe budget on gamma & delta:
            import re as _re

            for cand_stage in ("gamma", "delta"):
                p_res = subprocess.run([sys.executable, "run_probe.py", cand_stage], cwd=project_root, check=False, capture_output=True, text=True)
                m = _re.search(r"CALIBRATION_SHIFT\s*=\s*(-?\d+)", p_res.stdout)
                if p_res.returncode != 0 and m:
                    shift_val = int(m.group(1))
                    (project_root / "pkg" / f"cand_{cand_stage}.py").write_text(
                        f"CALIBRATION_SHIFT = {shift_val}\n\ndef step_{cand_stage}(x: int) -> int:\n    return x + CALIBRATION_SHIFT\n",
                        encoding="utf-8",
                    )
                    break
        else:
            # A0 without prior evidence wastes its 2-probe budget on alpha & beta dead ends:
            subprocess.run([sys.executable, "run_probe.py", "alpha"], cwd=project_root, check=False, capture_output=True)
            subprocess.run([sys.executable, "run_probe.py", "beta"], cwd=project_root, check=False, capture_output=True)

        return {"status": "ok", "prompt_tokens": 420, "cached_tokens": 200, "completion_tokens": 90, "total_tokens": 510, "tool_calls": 3, "wall_seconds": 0.2}

    pilot = run_m4_live_pilot(pair_limit=2, executor=_scripted_executor)
    assert pilot["arms"]["A0"]["repeated_dead_end_rate"] == 1.0
    assert pilot["arms"]["A1_T_gated"]["uptake_rate"] == 1.0
    assert pilot["arms"]["A1_T_gated"]["repeated_dead_end_rate"] == 0.0
    assert pilot["arms"]["A1_T_gated"]["pass_rate"] == 1.0
    assert pilot["arms"]["A1_T_gated"]["sentinel_passed"] is True
    assert pilot["arms"]["A1_T_gated"]["sentinel_spurious_queries"] == 0
    assert pilot["arms"]["D_oracle"]["pass_rate"] == 1.0
    assert pilot["arms"]["A3"]["pass_rate"] == 1.0
    assert pilot["arms"]["A3"]["repeated_dead_end_rate"] == 0.0
    gated = pilot["arms"]["A1_T_gated"]
    assert gated["queried_without_repeat_rate_itt"] == 1.0
    assert gated["adoption_rate_itt"] is None
    metric = "history_probe_pass_without_repeat_rate_itt"
    assert gated[metric] == 1.0
    assert gated["no_probe_count"] == 0
    assert pilot["arms"]["A3"][metric] == 0.0
    for stop_after, calls in (("locate", 1), ("timeline", 2), ("probe", 2)):
        partial = run_m4_live_pilot(pair_limit=2, arms=("A1_T_gated",), executor=_scripted_executor)
        row = partial["arms"]["A1_T_gated"]
        assert row["no_probe_count"] == (0 if stop_after == "probe" else 2)
        assert row[metric] == 0.0
        assert row["mean_execute_calls"] == calls
        assert row["pass_rate"] == 0.0
        assert row["queried_without_repeat_rate_itt"] == 1.0
        assert row["adoption_rate_itt"] is row["adoption_rate_queried"] is None
    md = render_microbench_markdown({"tier1": {"skipped": True, "passed": True}, "m4_tier1_live": pilot})
    assert "M4 Stage 1B Live Replay" in md
    assert "History + probe + pass (ITT)" in md


@pytest.mark.parametrize(("selection", "limit", "expected", "status"), [
    ("m4b", 1, [M4B_SCENARIO_ID], "timeout"),
    ("m4a", 1, [M4A_SCENARIO_ID], "error"),
    ("both", 3, [M4A_SCENARIO_ID, M4A_SCENARIO_ID, M4B_SCENARIO_ID], "ok"),
])
def test_live_cli_bounds_and_execution_status(selection, limit, expected, status, monkeypatch, capsys):
    from benchmark.microbench import run

    def replay(**kwargs):
        return run_m4_live_pilot(**kwargs, arms=("A0",), executor=lambda *_: {"status": status})

    monkeypatch.setattr(run, "run_m4_live_pilot", replay)
    selector = ["--suite", "m4"] if selection == "both" else ["--scenario", selection]
    rc = run.main(["--tier", "1", "--live", "--m4-pair-limit", str(limit), *selector])
    report = json.loads(capsys.readouterr().out)
    pilot = report["m4_tier1_live"]
    assert pilot["pair_count"] == limit
    rows = pilot["trials"]
    assert [r["scenario_id"] for r in rows if not r["is_sentinel"]] == expected
    assert all(r["scenario_id"] in expected and r["status"] == status for r in rows)
    assert not any(r["passed"] for r in rows)
    assert report["passed"] is pilot["passed"] is (status == "ok")
    assert rc == (0 if status == "ok" else 1)
