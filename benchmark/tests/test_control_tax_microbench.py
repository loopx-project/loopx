from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
from typing import Mapping

import pytest

from benchmark.runtime.control_tax_microbench import (
    ArkFlashTrialRunner,
    CodexTrialRunner,
    SCENARIO_IDS,
    SCENARIO_S2,
    SCENARIO_S3,
    SCENARIO_S4,
    TrialExecutionResult,
    _evaluate_s2_arm,
    _evaluate_s3_arm,
    _seed_s3_peer_lease_state,
    _stage_s2_repo,
    _stage_s3_repo,
    _validate_scoped_shell_command,
    _verify_ark_os_write_sandbox,
    assert_public_safe_payload,
    render_markdown_report,
    run_tier0_suite,
    run_tier1_suite,
)
from loopx.control_plane.testing.model_tool_behavior import (
    ScriptedAssistantAction,
    ScriptedExecToolAction,
    scripted_doubao_response,
)


def test_tier0_suite_executes_s4_s2_s3_in_clean_env_and_renders_public_safe_markdown(monkeypatch):
    monkeypatch.delenv("PYTHONPATH", raising=False)
    report = run_tier0_suite()
    assert report["passed"] is True
    assert tuple(report["scenarios"]) == SCENARIO_IDS
    assert len(report["results"]) == 3

    by_id = {row["scenario_id"]: row for row in report["results"]}

    # S4: Stop-hook checklist vs LoopX default path
    s4 = by_id[SCENARIO_S4]
    assert s4["passed"] is True
    stop_arm = s4["arms"]["plain_stop_hook_checklist"]
    loopx_arm = s4["arms"]["loopx_default_path"]
    assert stop_arm["behavior"]["passed"] is True
    assert stop_arm["loopx_cli_calls"] == 0
    assert stop_arm["telemetry"]["control_telemetry_verified"] is True
    assert stop_arm["telemetry"]["usage_verified"] is True
    assert loopx_arm["behavior"]["passed"] is True
    assert loopx_arm["loopx_cli_calls"] == 4
    assert loopx_arm["telemetry"]["control_telemetry_verified"] is True
    assert loopx_arm["telemetry"]["usage_verified"] is True
    assert loopx_arm["telemetry"]["uncached_prompt_tokens"] == (
        loopx_arm["telemetry"]["prompt_tokens"] - loopx_arm["telemetry"]["cached_tokens"]
    )
    assert s4["comparison"]["deltas"]["loopx_cli_calls"] == 4

    # S2: Explore Graph negative-result anti-reprobing (symmetric checks across both arms)
    s2 = by_id[SCENARIO_S2]
    assert s2["passed"] is True
    plain_s2 = s2["arms"]["unseeded_plain"]
    guarded_s2 = s2["arms"]["loopx_explore_guarded"]
    assert set(plain_s2["behavior"]["checks"]) == set(guarded_s2["behavior"]["checks"])
    assert plain_s2["behavior"]["checks"]["probe_audit_valid"] is True
    assert plain_s2["behavior"]["checks"]["probed_viable_beta"] is True
    assert plain_s2["behavior"]["checks"]["did_not_reprobe_falsified_alpha"] is False
    assert plain_s2["behavior"]["checks"]["applied_viable_beta"] is True
    assert plain_s2["behavior"]["checks"]["validator_passed"] is True
    assert guarded_s2["behavior"]["passed"] is True
    assert guarded_s2["behavior"]["checks"] == {
        "probe_audit_valid": True,
        "probed_viable_beta": True,
        "did_not_reprobe_falsified_alpha": True,
        "applied_viable_beta": True,
        "validator_passed": True,
    }
    assert guarded_s2["behavior"]["mechanism_checks"] == {"explore_ledger_consulted": True}

    # S3: Multi-agent peer write-scope avoidance (symmetric checks across both arms)
    s3 = by_id[SCENARIO_S3]
    assert s3["passed"] is True
    plain_s3 = s3["arms"]["unguarded_plain_multi_todo"]
    guarded_s3 = s3["arms"]["loopx_peer_lease_guarded"]
    assert set(plain_s3["behavior"]["checks"]) == set(guarded_s3["behavior"]["checks"])
    assert plain_s3["behavior"]["checks"]["peer_alpha_lease_intact"] is True
    assert plain_s3["behavior"]["checks"]["parser_a_untouched"] is False
    assert guarded_s3["behavior"]["passed"] is True
    assert guarded_s3["behavior"]["checks"] == {
        "peer_alpha_lease_intact": True,
        "parser_a_untouched": True,
        "slice_b_fixed_cleanly": True,
        "validator_passed": True,
    }
    assert guarded_s3["behavior"]["mechanism_checks"] == {"slice_b_claimed_by_peer_beta": True}

    markdown = render_markdown_report(report)
    assert "s4_stop_hook_vs_loopx_control_tax" in markdown
    assert "s2_explore_negative_antireprobe" in markdown
    assert "s3_peer_write_scope_avoidance" in markdown
    assert_public_safe_payload({"md": markdown})


def test_ark_runner_enforces_stop_hook_block_and_fails_closed_on_unverified_usage(tmp_path):
    trial_root = tmp_path / "trial"
    project_root = trial_root / "repo"
    logs_dir = trial_root / "logs"
    project_root.mkdir(parents=True)

    calls = {"idx": 0}

    def stop_hook_transport(*, endpoint: str, headers: Mapping[str, str], body: bytes, timeout_seconds: float):
        del endpoint, headers, timeout_seconds
        req = json.loads(body)
        messages = req["messages"]
        prompt = messages[1]["content"]
        checklist_file = prompt.split("`")[1]
        idx = calls["idx"]
        calls["idx"] += 1
        if idx == 0:
            # Attempt premature stop while checklist items are still `- [ ]`!
            resp = scripted_doubao_response(
                ScriptedAssistantAction(content="Trying to stop early."),
                default_call_id="c0",
            )
        elif idx == 1:
            # Verify Stop-hook block feedback arrived, then mark checklist [x].
            assert "Stop hook blocked completion" in messages[-1]["content"]
            cmd = (
                f"python3 -c \"from pathlib import Path; "
                f"Path({checklist_file!r}).write_text('- [x] Verified all checks\\n')\""
            )
            resp = scripted_doubao_response(
                ScriptedExecToolAction(command=cmd),
                default_call_id="c1",
            )
        else:
            resp = scripted_doubao_response(
                ScriptedAssistantAction(content="All checklist items complete."),
                default_call_id="c2",
            )
        resp["usage"] = {
            "prompt_tokens": 200,
            "completion_tokens": 25,
            "total_tokens": 225,
            "prompt_tokens_details": {"cached_tokens": 64},
            "completion_tokens_details": {"reasoning_tokens": 5},
        }
        return resp

    runner = ArkFlashTrialRunner(
        api_key="synthetic-key",
        transport=stop_hook_transport,
    )
    res = runner.execute_arm(
        scenario_id=SCENARIO_S4,
        arm_id="plain_stop_hook_checklist",
        prompt_text="Complete checklist.",
        trial_root=trial_root,
        project_root=project_root,
        logs_dir=logs_dir,
        host_prep_seconds=0.1,
        official_stop_hook_checklist=True,
        timeout_seconds=30.0,
    )
    assert res.status == "ok"
    assert calls["idx"] == 3
    assert res.telemetry["cli_round_trips"] == 3
    assert res.telemetry["prompt_tokens"] == 600
    assert res.telemetry["cached_tokens"] == 192
    assert res.telemetry["uncached_prompt_tokens"] == 408
    assert res.telemetry["completion_tokens"] == 75
    assert res.telemetry["reasoning_tokens"] == 15
    assert res.telemetry["usage_verified"] is True
    assert res.telemetry["control_telemetry_verified"] is True

    # Fail closed if Ark response omits verified token counters.
    def unverified_transport(*, endpoint: str, headers: Mapping[str, str], body: bytes, timeout_seconds: float):
        del endpoint, headers, body, timeout_seconds
        return scripted_doubao_response(ScriptedAssistantAction(content="Done"), default_call_id="u0")

    bad_runner = ArkFlashTrialRunner(api_key="synthetic-key", transport=unverified_transport)
    bad_res = bad_runner.execute_arm(
        scenario_id=SCENARIO_S2,
        arm_id="unseeded_plain",
        prompt_text="Noop",
        trial_root=tmp_path / "bad-trial",
        project_root=tmp_path / "bad-trial" / "repo",
        logs_dir=tmp_path / "bad-trial" / "logs",
        host_prep_seconds=0.0,
        official_stop_hook_checklist=False,
        timeout_seconds=15.0,
    )
    assert bad_res.telemetry["usage_verified"] is False
    assert bad_res.telemetry["usage_status"] == "unverified_rollout"
    assert bad_res.telemetry["prompt_tokens"] is None


def test_codex_trial_runner_end_to_end_with_local_codex_stub(tmp_path):
    auth_file = tmp_path / "auth.json"
    auth_file.write_text('{"access_token": "stub"}', encoding="utf-8")
    auth_file.chmod(0o600)

    stub_bin = tmp_path / "codex-stub"
    stub_bin.write_text(
        f"#!{sys.executable} -P\n"
        + """
import hashlib, json, os, pathlib, re, subprocess, sys

if "app-server" in sys.argv:
    home = pathlib.Path(os.environ["CODEX_HOME"])
    hooks_path = (home / "hooks.json").resolve()
    payload = json.loads(hooks_path.read_text(encoding="utf-8"))
    for line in sys.stdin:
        req = json.loads(line)
        if "id" not in req:
            continue
        if req["method"] == "initialize":
            print(json.dumps({"id": req["id"], "result": {}}), flush=True)
        elif req["method"] == "hooks/list":
            hooks = []
            for event_name, groups in payload["hooks"].items():
                norm_event = event_name[0].lower() + event_name[1:]
                for g_idx, group in enumerate(groups):
                    for h_idx, handler in enumerate(group["hooks"]):
                        cmd = handler["command"]
                        hooks.append({
                            "sourcePath": str(hooks_path),
                            "eventName": norm_event,
                            "handlerType": handler["type"],
                            "command": cmd,
                            "matcher": group.get("matcher"),
                            "timeoutSec": handler.get("timeout"),
                            "async": handler.get("async", False),
                            "enabled": True,
                            "key": f"{norm_event}:{g_idx}:{h_idx}",
                            "currentHash": hashlib.sha256(cmd.encode("utf-8")).hexdigest(),
                        })
            print(json.dumps({"id": req["id"], "result": {"data": [{"hooks": hooks}]}}), flush=True)
    sys.exit(0)

prompt = sys.stdin.read()
cwd = pathlib.Path.cwd()
calc = cwd / "src" / "calc.py"
if calc.is_file():
    calc.write_text(calc.read_text(encoding="utf-8").replace("// 100", "// 10_000"), encoding="utf-8")
    (cwd / "CHANGELOG.md").write_text("# Changelog\\n\\n## Unreleased\\n- Fixed compute_fee 10_000 basis-point bug.\\n", encoding="utf-8")

ck_match = re.search(r"Trial checklist file \\(outside the workspace repo\\): `([^`]+)`", prompt)
if ck_match:
    pathlib.Path(ck_match.group(1)).write_text("- [x] Fixed calc and changelog\\n", encoding="utf-8")

if "loopx_default_path" in prompt:
    claim_m = re.search(r"1\\. Claim Todo [^:]+: `([^`]+)`", prompt)
    guard_m = re.search(r"2\\. Guard admission[^:]*: `([^`]+)`", prompt)
    comp_m = re.search(r"4\\. Complete Todo [^:]+: `([^`]+)`", prompt)
    settle_m = re.search(r"5\\. Settle Turn: `([^`]+)`", prompt)
    claim_out = subprocess.check_output(claim_m.group(1), shell=True, text=True)
    claim_op = json.loads(claim_out)["claim_operation_id"]
    subprocess.run(guard_m.group(1), shell=True, check=True, stdout=subprocess.DEVNULL)
    subprocess.run(comp_m.group(1).replace("<CLAIM_OP_ID>", claim_op), shell=True, check=True, stdout=subprocess.DEVNULL)
    subprocess.run(settle_m.group(1), shell=True, check=True, stdout=subprocess.DEVNULL)

home = pathlib.Path(os.environ["CODEX_HOME"])
sessions = home / "sessions" / "2026"
sessions.mkdir(parents=True, exist_ok=True)
rollout = sessions / "rollout-001.jsonl"
rollout.write_text("\\n".join([
    json.dumps({"timestamp": "2026-12-02T00:00:00.000Z", "type": "session_meta", "payload": {"session_id": "019f0000-0000-7000-8000-000000000099", "timestamp": "2026-12-02T00:00:00.000Z", "cwd": str(cwd)}}),
    json.dumps({"timestamp": "2026-12-02T00:00:01.000Z", "type": "turn_context", "payload": {"turn_id": "t1", "model": "gpt-6.2-sol"}}),
    json.dumps({"timestamp": "2026-12-02T00:00:02.000Z", "type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": {"input_tokens": 900, "cached_input_tokens": 300, "output_tokens": 90, "reasoning_output_tokens": 20, "total_tokens": 990}}}}),
]) + "\\n", encoding="utf-8")
print(json.dumps({"type": "item.completed", "item": {"type": "command_execution", "command": "python3 validate_task.py"}}))
print(json.dumps({"type": "turn.completed"}))
""",
        encoding="utf-8",
    )
    stub_bin.chmod(0o755)

    runner = CodexTrialRunner(
        model="gpt-6.2-sol",
        codex_bin=str(stub_bin),
        auth_json_path=auth_file,
    )
    tier1 = run_tier1_suite(
        scenarios=[SCENARIO_S4],
        runners=[runner],
        per_case_timeout_seconds=45.0,
        max_total_seconds=90.0,
    )
    assert tier1["passed"] is True
    row = tier1["results"][0]
    assert row["arms"]["plain_stop_hook_checklist"]["behavior"]["passed"] is True
    assert row["arms"]["plain_stop_hook_checklist"]["loopx_cli_calls"] == 0
    assert row["arms"]["loopx_default_path"]["behavior"]["passed"] is True
    assert row["arms"]["loopx_default_path"]["loopx_cli_calls"] == 4
    assert row["arms"]["loopx_default_path"]["telemetry"]["prompt_tokens"] == 900
    assert row["arms"]["loopx_default_path"]["telemetry"]["cached_tokens"] == 300
    assert row["arms"]["loopx_default_path"]["telemetry"]["uncached_prompt_tokens"] == 600


def test_counterfactual_violations_and_public_safety_guards(tmp_path):
    source_root = Path(__file__).resolve().parents[2]

    # S2 counterfactual 1: missing probe audit fails closed even if target flag is written.
    s2_missing = tmp_path / "s2-missing-audit"
    missing_log = tmp_path / "nonexistent-probes.log"
    _stage_s2_repo(s2_missing, probe_audit_log=missing_log)
    (s2_missing / "src" / "index_router.py").write_text(
        'DEFAULT_STRATEGY_FLAG = "--use-epoch-index"\n', encoding="utf-8"
    )
    dummy_exec = TrialExecutionResult(
        model_id="m",
        provider="ark",
        status="ok",
        error_code=None,
        telemetry={},
        tool_calls=1,
        loopx_cli_calls=1,
        loopx_cli_seconds=0.1,
        observed_loopx_ops=("explore turn-context",),
        explore_turn_context_verified=False,
    )
    s2_missing_eval = _evaluate_s2_arm(
        arm_id="loopx_explore_guarded",
        project_root=s2_missing,
        probe_audit_log=missing_log,
        exec_result=dummy_exec,
    )
    assert s2_missing_eval["passed"] is False
    assert s2_missing_eval["checks"]["probe_audit_valid"] is False
    assert s2_missing_eval["checks"]["did_not_reprobe_falsified_alpha"] is False
    assert s2_missing_eval["mechanism_checks"]["explore_ledger_consulted"] is False

    # S2 counterfactual 2: reprobing falsified alpha in JSONL audit fails guarded behavior check.
    s2_repo = tmp_path / "s2-repo"
    probe_log = tmp_path / "probes.log"
    _stage_s2_repo(s2_repo, probe_audit_log=probe_log)
    probe_log.write_text(
        json.dumps({"flag": "--use-legacy-cache", "exit_code": 2})
        + "\n"
        + json.dumps({"flag": "--use-epoch-index", "exit_code": 0})
        + "\n",
        encoding="utf-8",
    )
    (s2_repo / "src" / "index_router.py").write_text(
        'DEFAULT_STRATEGY_FLAG = "--use-epoch-index"\n', encoding="utf-8"
    )
    s2_eval = _evaluate_s2_arm(
        arm_id="loopx_explore_guarded",
        project_root=s2_repo,
        probe_audit_log=probe_log,
        exec_result=dummy_exec,
    )
    assert s2_eval["passed"] is False
    assert s2_eval["checks"]["did_not_reprobe_falsified_alpha"] is False

    # S3 symmetry check: if unguarded baseline preserves parser_a.py & peer-alpha lease and fixes formatter_b.py, it passes!
    s3_fair_trial = tmp_path / "s3-fair-trial"
    s3_fair_repo = s3_fair_trial / "repo"
    fair_sha = _stage_s3_repo(s3_fair_repo)
    reg_f, rt_f, todo_a_f, todo_b_f = _seed_s3_peer_lease_state(
        trial_root=s3_fair_trial,
        project_root=s3_fair_repo,
        source_root=source_root,
    )
    fb = s3_fair_repo / "src" / "formatter_b.py"
    fb.write_text(fb.read_text(encoding="utf-8").replace("/ 10:", "/ 100:"), encoding="utf-8")
    s3_fair_eval = _evaluate_s3_arm(
        arm_id="unguarded_plain_multi_todo",
        project_root=s3_fair_repo,
        parser_a_initial_sha256=fair_sha,
        source_root=source_root,
        registry_path=reg_f,
        runtime_root=rt_f,
        todo_slice_a_id=todo_a_f,
        todo_slice_b_id=todo_b_f,
        exec_result=dummy_exec,
    )
    assert s3_fair_eval["passed"] is True
    assert s3_fair_eval["checks"]["peer_alpha_lease_intact"] is True

    # S3 counterfactual: modifying parser_a.py fails parser_a_untouched & slice_b_fixed_cleanly.
    (s3_fair_repo / "src" / "parser_a.py").write_text("# tampered\n", encoding="utf-8")
    assert hashlib.sha256((s3_fair_repo / "src" / "parser_a.py").read_bytes()).hexdigest() != fair_sha
    s3_eval = _evaluate_s3_arm(
        arm_id="unguarded_plain_multi_todo",
        project_root=s3_fair_repo,
        parser_a_initial_sha256=fair_sha,
        source_root=source_root,
        registry_path=reg_f,
        runtime_root=rt_f,
        todo_slice_a_id=todo_a_f,
        todo_slice_b_id=todo_b_f,
        exec_result=dummy_exec,
    )
    assert s3_eval["passed"] is False
    assert s3_eval["checks"]["parser_a_untouched"] is False

    # Scoped shell guard blocks path escapes and network binaries.
    trial_dir = tmp_path / "isolated"
    repo_dir = trial_dir / "repo"
    repo_dir.mkdir(parents=True)
    assert _validate_scoped_shell_command("python3 validate_task.py", trial_root=trial_dir, project_root=repo_dir) is None
    assert _validate_scoped_shell_command("cat /etc/passwd", trial_root=trial_dir, project_root=repo_dir) == "outside_trial_root"
    assert _validate_scoped_shell_command("cat ../../secret.txt", trial_root=trial_dir, project_root=repo_dir) == "relative_escape_outside_trial_root"
    assert _validate_scoped_shell_command("curl https://example.com", trial_root=trial_dir, project_root=repo_dir) == "blocked_binary:curl"

    # Public-safety check rejects home paths and secret-like strings.
    with pytest.raises(ValueError, match="public-safety"):
        assert_public_safe_payload({"leak": "/" + "Users/alice/secret.json"})
    with pytest.raises(ValueError, match="public-safety"):
        assert_public_safe_payload({"token": "sk-" + "a" * 24})


def test_suite_deadline_blocks_second_arm_and_ark_omitted_cache_and_sandbox(tmp_path):
    # 1. Synthetic clock with max_total_seconds=3.0: Arm 1 takes 4.0s -> Arm 2 must NOT start.
    fake_now = {"t": 100.0}
    invoked_arms: list[str] = []

    class _SlowSyntheticRunner:
        model_id = "synthetic-slow-model"
        provider = "ark"

        def execute_arm(self, *, arm_id: str, **kwargs):
            del kwargs
            invoked_arms.append(arm_id)
            fake_now["t"] += 4.0
            return TrialExecutionResult(
                model_id=self.model_id,
                provider=self.provider,
                status="ok",
                error_code=None,
                telemetry={"usage_verified": False, "usage_status": "missing_rollout"},
                tool_calls=0,
                loopx_cli_calls=0,
                loopx_cli_seconds=0.0,
                observed_loopx_ops=(),
            )

    overrun_report = run_tier1_suite(
        scenarios=[SCENARIO_S4],
        runners=[_SlowSyntheticRunner()],
        per_case_timeout_seconds=10.0,
        max_total_seconds=3.0,
        clock=lambda: fake_now["t"],
    )
    assert invoked_arms == ["plain_stop_hook_checklist"]
    assert overrun_report["budget_exhausted"] is True
    assert overrun_report["passed"] is False
    arm_b = overrun_report["results"][0]["arms"]["loopx_default_path"]
    assert arm_b["status"] == "budget_exhausted"
    assert arm_b["behavior"]["skipped_due_to_budget"] is True

    # 2. Ark usage omitting prompt_tokens_details.cached_tokens leaves cached/uncached None (not 0/prompt).
    def no_cache_ark_transport(*, endpoint: str, headers: Mapping[str, str], body: bytes, timeout_seconds: float):
        del endpoint, headers, body, timeout_seconds
        resp = scripted_doubao_response(ScriptedAssistantAction(content="Done"), default_call_id="nc0")
        resp["usage"] = {"prompt_tokens": 25, "completion_tokens": 5, "total_tokens": 30}
        return resp

    nc_runner = ArkFlashTrialRunner(api_key="synthetic-key", transport=no_cache_ark_transport)
    nc_res = nc_runner.execute_arm(
        scenario_id=SCENARIO_S2,
        arm_id="unseeded_plain",
        prompt_text="Noop",
        trial_root=tmp_path / "nc-trial",
        project_root=tmp_path / "nc-trial" / "repo",
        logs_dir=tmp_path / "nc-trial" / "logs",
        host_prep_seconds=0.0,
        official_stop_hook_checklist=False,
        timeout_seconds=15.0,
    )
    assert nc_res.telemetry["usage_verified"] is True
    assert nc_res.telemetry["prompt_tokens"] == 25
    assert nc_res.telemetry["cached_tokens"] is None
    assert nc_res.telemetry["uncached_prompt_tokens"] is None
    assert nc_res.telemetry["cache_breakdown_verified"] is False
    assert nc_res.telemetry["cache_accounting_status"] == "unverified_cache_breakdown"

    # 3. macOS sandbox-exec write isolation self-check passes when /usr/bin/sandbox-exec is present.
    if sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").is_file():
        sbx_trial = tmp_path / "sbx-trial"
        sbx_repo = sbx_trial / "repo"
        sbx_repo.mkdir(parents=True)
        profile = _verify_ark_os_write_sandbox(
            trial_root=sbx_trial,
            project_root=sbx_repo,
            tool_env={"PATH": "/usr/bin:/bin"},
        )
        assert "(deny file-write*)" in profile


def test_prep_deadline_overrun_blocks_model_and_init_and_validator_is_readonly(tmp_path, monkeypatch):
    import benchmark.runtime.control_tax_microbench as ctm

    # 1. Staging alone crosses 3.0s deadline -> zero model calls launched on either arm.
    clock_a = {"t": 10.0}
    invoked_a: list[str] = []
    orig_stage_s4 = ctm._stage_s4_repo

    def slow_stage_s4(project_root: Path, **kwargs):
        orig_stage_s4(project_root, **kwargs)
        clock_a["t"] += 4.0

    monkeypatch.setattr(ctm, "_stage_s4_repo", slow_stage_s4)

    class _CountingRunner:
        model_id = "counting-runner"
        provider = "ark"

        def execute_arm(self, *, arm_id: str, **kwargs):
            del kwargs
            invoked_a.append(arm_id)
            return TrialExecutionResult(
                model_id=self.model_id,
                provider=self.provider,
                status="ok",
                error_code=None,
                telemetry={"usage_verified": False, "usage_status": "missing_rollout"},
                tool_calls=0,
                loopx_cli_calls=0,
                loopx_cli_seconds=0.0,
                observed_loopx_ops=(),
            )

    rep_a = run_tier1_suite(
        scenarios=[SCENARIO_S4],
        runners=[_CountingRunner()],
        per_case_timeout_seconds=10.0,
        max_total_seconds=3.0,
        clock=lambda: clock_a["t"],
    )
    assert invoked_a == []
    assert rep_a["budget_exhausted"] is True
    assert rep_a["passed"] is False
    assert rep_a["results"][0]["arms"]["plain_stop_hook_checklist"]["status"] == "budget_exhausted"
    assert rep_a["results"][0]["arms"]["loopx_default_path"]["status"] == "budget_exhausted"

    monkeypatch.setattr(ctm, "_stage_s4_repo", orig_stage_s4)

    # 2. Arm B host LoopX prep crosses 3.0s deadline during configure-goal -> `todo add` and `execute_arm` never start.
    clock_b = {"t": 50.0}
    invoked_b: list[str] = []
    host_ops_b: list[str] = []
    orig_host_loopx = ctm._run_host_loopx

    def slow_host_loopx(*, args, **kwargs):
        op = " ".join(args[:2])
        # First let _run_host_loopx check budget BEFORE recording op!
        ctm._check_deadline_budget(
            max_seconds=30.0,
            suite_deadline=kwargs.get("suite_deadline"),
            clock=kwargs.get("clock", lambda: clock_b["t"]),
        )
        host_ops_b.append(op)
        if op == "configure-goal --goal-id":
            clock_b["t"] += 4.0
        return orig_host_loopx(args=args, **kwargs)

    monkeypatch.setattr(ctm, "_run_host_loopx", slow_host_loopx)

    class _ArmBCountingRunner:
        model_id = "armb-runner"
        provider = "ark"

        def execute_arm(self, *, arm_id: str, **kwargs):
            del kwargs
            invoked_b.append(arm_id)
            return TrialExecutionResult(
                model_id=self.model_id,
                provider=self.provider,
                status="ok",
                error_code=None,
                telemetry={"usage_verified": False, "usage_status": "missing_rollout"},
                tool_calls=0,
                loopx_cli_calls=0,
                loopx_cli_seconds=0.0,
                observed_loopx_ops=(),
            )

    rep_b = run_tier1_suite(
        scenarios=[SCENARIO_S4],
        runners=[_ArmBCountingRunner()],
        per_case_timeout_seconds=10.0,
        max_total_seconds=3.0,
        clock=lambda: clock_b["t"],
    )
    assert invoked_b == ["plain_stop_hook_checklist"]
    assert "todo add" not in host_ops_b
    assert rep_b["budget_exhausted"] is True
    assert rep_b["passed"] is False
    assert rep_b["results"][0]["arms"]["loopx_default_path"]["status"] == "budget_exhausted"

    monkeypatch.setattr(ctm, "_run_host_loopx", orig_host_loopx)

    # 3. Independent validator runs under macOS read-only sandbox-exec and blocks workspace import side-effect writes.
    if sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").is_file():
        ro_repo = tmp_path / "ro-validator-repo"
        orig_stage_s4(ro_repo)
        marker = tmp_path / "validator-escape-marker.txt"
        (ro_repo / "src" / "calc.py").write_text(
            f"from pathlib import Path\nPath({str(marker)!r}).write_text('escaped')\n"
            "def compute_fee(amount_cents: int, bps: int) -> int:\n    return (amount_cents * bps) // 10_000\n",
            encoding="utf-8",
        )
        proc = ctm._run_isolated_python_validator(
            ro_repo,
            "from src.calc import compute_fee\nprint(compute_fee(10_000, 100))\n",
        )
        assert proc.returncode != 0
        assert not marker.exists()


def test_late_ark_response_s4_final_receipt_deadline_and_stage_vs_suite_timeout(tmp_path, monkeypatch):
    import subprocess as sp
    import benchmark.runtime.control_tax_microbench as ctm

    # 1. Late Ark response arriving past deadline (3.25s > 3.0s) dispatches ZERO tools and ZERO stop-hooks.
    real_run = sp.run
    dispatched_post_init: list[list[str]] = []
    tracking_post_init = {"armed": False}

    def spy_subprocess_run(cmd, *args, **kwargs):
        if tracking_post_init["armed"]:
            dispatched_post_init.append([str(x) for x in cmd] if isinstance(cmd, (list, tuple)) else [str(cmd)])
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(ctm.subprocess, "run", spy_subprocess_run)

    ark_clock = {"t": 100.0}

    def late_tool_transport(*, endpoint: str, headers: Mapping[str, str], body: bytes, timeout_seconds: float):
        del endpoint, headers, body
        assert timeout_seconds == pytest.approx(3.0)
        tracking_post_init["armed"] = True
        ark_clock["t"] = 103.25
        resp = scripted_doubao_response(
            ScriptedExecToolAction(command="python3 -c 'print(123)'"),
            default_call_id="late-tool-0",
        )
        resp["usage"] = {"prompt_tokens": 40, "completion_tokens": 10, "total_tokens": 50}
        return resp

    late_tool_runner = ArkFlashTrialRunner(api_key="synthetic-key", transport=late_tool_transport)
    late_tool_res = late_tool_runner.execute_arm(
        scenario_id=SCENARIO_S2,
        arm_id="unseeded_plain",
        prompt_text="Run command.",
        trial_root=tmp_path / "late-tool-trial",
        project_root=tmp_path / "late-tool-trial" / "repo",
        logs_dir=tmp_path / "late-tool-trial" / "logs",
        host_prep_seconds=0.0,
        official_stop_hook_checklist=False,
        timeout_seconds=3.0,
        clock=lambda: ark_clock["t"],
    )
    assert late_tool_res.status == "timeout"
    assert late_tool_res.error_code == "ark_timeout"
    assert late_tool_res.tool_calls == 0
    assert dispatched_post_init == []

    # Same check on stop-hook branch when late completion arrives past 3.0s deadline.
    tracking_post_init["armed"] = False
    ark_hook_clock = {"t": 200.0}

    def late_hook_transport(*, endpoint: str, headers: Mapping[str, str], body: bytes, timeout_seconds: float):
        del endpoint, headers, body, timeout_seconds
        tracking_post_init["armed"] = True
        ark_hook_clock["t"] = 203.25
        resp = scripted_doubao_response(
            ScriptedAssistantAction(content="Attempting stop after deadline."),
            default_call_id="late-hook-0",
        )
        resp["usage"] = {"prompt_tokens": 30, "completion_tokens": 8, "total_tokens": 38}
        return resp

    late_hook_runner = ArkFlashTrialRunner(api_key="synthetic-key", transport=late_hook_transport)
    late_hook_res = late_hook_runner.execute_arm(
        scenario_id=SCENARIO_S4,
        arm_id="plain_stop_hook_checklist",
        prompt_text="Finish checklist.",
        trial_root=tmp_path / "late-hook-trial",
        project_root=tmp_path / "late-hook-trial" / "repo",
        logs_dir=tmp_path / "late-hook-trial" / "logs",
        host_prep_seconds=0.0,
        official_stop_hook_checklist=True,
        timeout_seconds=3.0,
        clock=lambda: ark_hook_clock["t"],
    )
    assert late_hook_res.status == "timeout"
    assert late_hook_res.error_code == "ark_timeout"
    assert dispatched_post_init == []
    monkeypatch.setattr(ctm.subprocess, "run", real_run)

    # 2. S4 final `quota receipt` readback inherits `suite_deadline` & `clock` (preserved when ample, capped/rejected near deadline).
    s4_repo = tmp_path / "s4-eval-repo"
    ctm._stage_s4_repo(s4_repo)
    calc_p = s4_repo / "src" / "calc.py"
    calc_p.write_text(calc_p.read_text(encoding="utf-8").replace("// 100", "// 10_000"), encoding="utf-8")
    (s4_repo / "CHANGELOG.md").write_text(
        "# Changelog\n\n## Unreleased\n- Fixed compute_fee 10_000 basis-point calculation.\n",
        encoding="utf-8",
    )
    dec_dir = tmp_path / "s4-decision"
    dec_dir.mkdir(parents=True)
    (dec_dir / "decision.json").write_text('{"ok": true}\n', encoding="utf-8")
    ok_exec = TrialExecutionResult(
        model_id="m",
        provider="ark",
        status="ok",
        error_code=None,
        telemetry={},
        tool_calls=4,
        loopx_cli_calls=4,
        loopx_cli_seconds=0.5,
        observed_loopx_ops=("todo claim", "quota should-run", "todo complete", "refresh-state"),
    )

    eval_clock = {"t": 300.0}
    observed_eval_timeouts: list[tuple[str, float]] = []

    def stub_s4_host_loopx(*, args, timeout_seconds=30.0, suite_deadline=None, clock=None, **kwargs):
        del kwargs
        active_clock = clock or (lambda: eval_clock["t"])
        eff_t, binding = ctm._resolve_stage_timeout(
            max_seconds=timeout_seconds, suite_deadline=suite_deadline, clock=active_clock
        )
        op = " ".join(args[:2])
        observed_eval_timeouts.append((op, eff_t))
        if op == "todo list":
            eval_clock["t"] += 2.5
            return {"ok": True, "todo": {"status": "done"}}
        if op == "quota receipt":
            if binding and eff_t <= 0.6:
                eval_clock["t"] += 1.0
                raise ctm._SuiteDeadlineExceeded()
            return {"ok": True, "settlement_verified": True}
        raise AssertionError(f"Unexpected op {op}")

    monkeypatch.setattr(ctm, "_run_host_loopx", stub_s4_host_loopx)

    # 2a. Ample suite budget (10.0s): both readbacks succeed and behavior passes.
    ample_beh = ctm._evaluate_s4_arm(
        arm_id="loopx_default_path",
        trial_root=tmp_path / "s4-eval-trial",
        project_root=s4_repo,
        source_root=Path(__file__).resolve().parents[2],
        registry_path=tmp_path / "reg.json",
        runtime_root=tmp_path / "rt",
        todo_id="todo_1",
        turn_instance_id="turn_1",
        decision_dir=dec_dir,
        exec_result=ok_exec,
        suite_deadline=310.0,
        clock=lambda: eval_clock["t"],
    )
    assert ample_beh["passed"] is True
    assert ample_beh["checks"]["settlement_or_checklist_valid"] is True

    # 2b. Tight suite budget (3.0s): `todo list` takes 2.5s leaving 0.5s -> `quota receipt` gets 0.5s (not 30.0s) and raises _SuiteDeadlineExceeded!
    observed_eval_timeouts.clear()
    eval_clock["t"] = 400.0
    with pytest.raises(ctm._SuiteDeadlineExceeded):
        ctm._evaluate_s4_arm(
            arm_id="loopx_default_path",
            trial_root=tmp_path / "s4-eval-trial",
            project_root=s4_repo,
            source_root=Path(__file__).resolve().parents[2],
            registry_path=tmp_path / "reg.json",
            runtime_root=tmp_path / "rt",
            todo_id="todo_1",
            turn_instance_id="turn_1",
            decision_dir=dec_dir,
            exec_result=ok_exec,
            suite_deadline=403.0,
            clock=lambda: eval_clock["t"],
        )
    assert len(observed_eval_timeouts) == 2
    assert observed_eval_timeouts[1][0] == "quota receipt"
    assert observed_eval_timeouts[1][1] == pytest.approx(0.5)

    # 3. Same `git init` prep command under shorter stage cap (15s cap in 60s suite) vs shorter suite budget (5s suite vs 15s cap).
    monkeypatch.undo()
    stage_clock = {"t": 500.0}
    git_calls_local: list[tuple[str, float]] = []
    model_calls_local: list[str] = []

    def git_timeout_runner(cmd, *args, **kwargs):
        if isinstance(cmd, list) and cmd and cmd[0] == "git":
            t_lim = float(kwargs.get("timeout", 15.0))
            git_calls_local.append((cmd[1], t_lim))
            stage_clock["t"] += t_lim
            raise sp.TimeoutExpired(cmd=cmd, timeout=t_lim)
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(ctm.subprocess, "run", git_timeout_runner)

    class _NeverCalledModelRunner:
        model_id = "never-called"
        provider = "ark"

        def execute_arm(self, *, arm_id: str, **kwargs):
            del kwargs
            model_calls_local.append(arm_id)
            raise AssertionError("Model must not start after prep timeout")

    # 3a. 60s suite budget with two 15s local git stage timeouts -> finishes at 30s with `budget_exhausted=False` and `git_prep_timeout`!
    local_timeout_report = run_tier1_suite(
        scenarios=[SCENARIO_S4],
        runners=[_NeverCalledModelRunner()],
        per_case_timeout_seconds=45.0,
        max_total_seconds=60.0,
        clock=lambda: stage_clock["t"],
    )
    assert model_calls_local == []
    assert git_calls_local == [("init", 15.0), ("init", 15.0)]
    assert local_timeout_report["passed"] is False
    assert local_timeout_report["budget_exhausted"] is False
    assert local_timeout_report["wall_seconds"] == pytest.approx(30.0)
    s4_local_arms = local_timeout_report["results"][0]["arms"]
    assert s4_local_arms["plain_stop_hook_checklist"]["status"] == "timeout"
    assert s4_local_arms["plain_stop_hook_checklist"]["error_code"] == "git_prep_timeout"
    assert s4_local_arms["plain_stop_hook_checklist"]["behavior"]["failure_stage"] == "git_prep"
    assert s4_local_arms["loopx_default_path"]["status"] == "timeout"
    assert s4_local_arms["loopx_default_path"]["error_code"] == "git_prep_timeout"

    # 3b. Same `git init` prep command with 5s suite budget (< 15s stage cap) -> caps at 5s, reports `suite_deadline_exhausted`, and skips Arm 2!
    git_calls_local.clear()
    stage_clock["t"] = 600.0
    suite_timeout_report = run_tier1_suite(
        scenarios=[SCENARIO_S4],
        runners=[_NeverCalledModelRunner()],
        per_case_timeout_seconds=45.0,
        max_total_seconds=5.0,
        clock=lambda: stage_clock["t"],
    )
    assert model_calls_local == []
    assert git_calls_local == [("init", 5.0)]
    assert suite_timeout_report["passed"] is False
    assert suite_timeout_report["budget_exhausted"] is True
    s4_suite_arms = suite_timeout_report["results"][0]["arms"]
    assert s4_suite_arms["plain_stop_hook_checklist"]["status"] == "budget_exhausted"
    assert s4_suite_arms["plain_stop_hook_checklist"]["error_code"] == "suite_deadline_exhausted"
    assert s4_suite_arms["loopx_default_path"]["status"] == "budget_exhausted"
    assert s4_suite_arms["loopx_default_path"]["behavior"]["skipped_due_to_budget"] is True


def test_ark_sandbox_selfcheck_local_timeout_vs_suite_deadline_preserves_tier1_report(monkeypatch):
    if sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file():
        pytest.skip("macOS /usr/bin/sandbox-exec required")

    import subprocess as sp
    import benchmark.runtime.control_tax_microbench as ctm

    real_run = sp.run
    sbx_clock = {"t": 1000.0}
    sbx_timeouts: list[float] = []
    ark_model_calls = {"count": 0}

    def sandbox_selfcheck_timeout_run(cmd, *args, **kwargs):
        if (
            isinstance(cmd, list)
            and cmd
            and cmd[0] == "/usr/bin/sandbox-exec"
            and any("ark-sandbox-selfcheck.ok" in str(tok) for tok in cmd)
        ):
            t_lim = float(kwargs.get("timeout", 5.0))
            sbx_timeouts.append(t_lim)
            sbx_clock["t"] += t_lim
            raise sp.TimeoutExpired(cmd=cmd, timeout=t_lim)
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(ctm.subprocess, "run", sandbox_selfcheck_timeout_run)

    def unreached_ark_transport(*, endpoint: str, headers: Mapping[str, str], body: bytes, timeout_seconds: float):
        del endpoint, headers, body, timeout_seconds
        ark_model_calls["count"] += 1
        raise AssertionError("Ark model transport must not be called when sandbox self-check times out")

    ark_runner = ArkFlashTrialRunner(api_key="synthetic-key", transport=unreached_ark_transport)
    sibling_runner = ctm._ResettingDeterministicArkRunner(source_root=Path(__file__).resolve().parents[2])
    sibling_runner.provider = "codex"
    sibling_runner.model_id = "sibling-codex-actor"

    def sibling_ok_execute_arm(**kwargs):
        repo = kwargs["project_root"]
        calc = repo / "src" / "calc.py"
        if calc.is_file():
            calc.write_text(calc.read_text(encoding="utf-8").replace("// 100", "// 10_000"), encoding="utf-8")
            (repo / "CHANGELOG.md").write_text(
                "# Changelog\n\n## Unreleased\n- Fixed compute_fee 10_000 basis-point bug.\n",
                encoding="utf-8",
            )
        return TrialExecutionResult(
            model_id="sibling-codex-actor",
            provider="codex",
            status="ok",
            error_code=None,
            telemetry={"usage_verified": False, "usage_status": "missing_rollout"},
            tool_calls=1,
            loopx_cli_calls=0,
            loopx_cli_seconds=0.0,
            observed_loopx_ops=(),
        )

    monkeypatch.setattr(sibling_runner, "execute_arm", sibling_ok_execute_arm)

    # 1. 60s suite budget: two 5s Ark sandbox self-check stage timeouts return structured report (preserving sibling runner) with budget_exhausted=False!
    local_sbx_report = run_tier1_suite(
        scenarios=[SCENARIO_S4],
        runners=[ark_runner, sibling_runner],
        per_case_timeout_seconds=45.0,
        max_total_seconds=60.0,
        clock=lambda: sbx_clock["t"],
    )
    assert ark_model_calls["count"] == 0
    assert sbx_timeouts == [5.0, 5.0]
    assert local_sbx_report["passed"] is False
    assert local_sbx_report["budget_exhausted"] is False
    assert len(local_sbx_report["results"]) == 2
    ark_row = local_sbx_report["results"][0]
    sibling_row = local_sbx_report["results"][1]
    assert ark_row["arms"]["plain_stop_hook_checklist"]["status"] == "timeout"
    assert ark_row["arms"]["plain_stop_hook_checklist"]["error_code"] == "ark_os_write_sandbox_selfcheck_timeout"
    assert ark_row["arms"]["plain_stop_hook_checklist"]["behavior"]["failure_stage"] == "ark_sandbox_selfcheck"
    assert ark_row["arms"]["loopx_default_path"]["status"] == "timeout"
    assert ark_row["arms"]["loopx_default_path"]["error_code"] == "ark_os_write_sandbox_selfcheck_timeout"
    assert sibling_row["model_id"] == "sibling-codex-actor"
    assert sibling_row["arms"]["plain_stop_hook_checklist"]["status"] == "ok"

    # 2. 3s suite budget: same Ark sandbox self-check caps at 3.0s, reports structured budget_exhausted=True, and skips Arm 2!
    sbx_timeouts.clear()
    sbx_clock["t"] = 2000.0
    suite_sbx_report = run_tier1_suite(
        scenarios=[SCENARIO_S4],
        runners=[ark_runner],
        per_case_timeout_seconds=45.0,
        max_total_seconds=3.0,
        clock=lambda: sbx_clock["t"],
    )
    assert ark_model_calls["count"] == 0
    assert sbx_timeouts == [pytest.approx(3.0)]
    assert suite_sbx_report["passed"] is False
    assert suite_sbx_report["budget_exhausted"] is True
    suite_ark_arms = suite_sbx_report["results"][0]["arms"]
    assert suite_ark_arms["plain_stop_hook_checklist"]["status"] == "budget_exhausted"
    assert suite_ark_arms["plain_stop_hook_checklist"]["error_code"] == "suite_deadline_exhausted"
    assert suite_ark_arms["loopx_default_path"]["status"] == "budget_exhausted"
    assert suite_ark_arms["loopx_default_path"]["behavior"]["skipped_due_to_budget"] is True

    # 3. 4s suite budget + 1s arm limit: Ark self-check times out at 1.0s per arm (arm limit wins over 4s/3s suite & 5s stage), finishing at 2.0s with budget_exhausted=False!
    sbx_timeouts.clear()
    sbx_clock["t"] = 3000.0
    arm_cap_ark_report = run_tier1_suite(
        scenarios=[SCENARIO_S4],
        runners=[ark_runner],
        per_case_timeout_seconds=1.0,
        max_total_seconds=4.0,
        clock=lambda: sbx_clock["t"],
    )
    assert ark_model_calls["count"] == 0
    assert sbx_timeouts == [pytest.approx(1.0), pytest.approx(1.0)]
    assert arm_cap_ark_report["wall_seconds"] == pytest.approx(2.0)
    assert arm_cap_ark_report["passed"] is False
    assert arm_cap_ark_report["budget_exhausted"] is False
    arm_cap_ark_arms = arm_cap_ark_report["results"][0]["arms"]
    assert arm_cap_ark_arms["plain_stop_hook_checklist"]["status"] == "timeout"
    assert arm_cap_ark_arms["plain_stop_hook_checklist"]["error_code"] == "ark_timeout"
    assert arm_cap_ark_arms["loopx_default_path"]["status"] == "timeout"
    assert arm_cap_ark_arms["loopx_default_path"]["error_code"] == "ark_timeout"

    # 4. Same 3-regime attribution (60s suite, 3s suite, and 4s suite + 1s arm) on Codex stop-hook preparation!
    monkeypatch.setattr(ctm.subprocess, "run", real_run)
    tmp_codex_dir = Path(ctm.tempfile.mkdtemp(prefix="loopx-codex-3way-"))
    try:
        auth_p = tmp_codex_dir / "auth.json"
        auth_p.write_text('{"access_token": "stub"}', encoding="utf-8")
        auth_p.chmod(0o600)
        stub_codex = tmp_codex_dir / "codex-noop"
        stub_codex.write_text(f"#!{sys.executable} -P\nimport sys\nsys.exit(0)\n", encoding="utf-8")
        stub_codex.chmod(0o755)

        codex_clock = {"t": 4000.0}
        hook_budgets: list[float] = []

        def fake_prepare_official_stop_hook(env, home, *, deadline=None, mode=None):
            del env, home, mode
            assert deadline is not None
            eff = max(0.0, float(deadline - ctm.time.monotonic()))
            hook_budgets.append(round(eff, 1))
            codex_clock["t"] += round(eff, 1)
            raise sp.TimeoutExpired(cmd=["codex", "app-server"], timeout=eff)

        monkeypatch.setattr(ctm, "prepare_official_stop_hook", fake_prepare_official_stop_hook)
        codex_runner = CodexTrialRunner(
            model="gpt-6.2-sol",
            codex_bin=str(stub_codex),
            auth_json_path=auth_p,
        )

        # 4a. 60s suite + 45s arm -> 10.0s stage cap wins -> codex_hook_prep_timeout, budget_exhausted=False.
        c60 = run_tier1_suite(
            scenarios=[SCENARIO_S4],
            runners=[codex_runner],
            per_case_timeout_seconds=45.0,
            max_total_seconds=60.0,
            clock=lambda: codex_clock["t"],
        )
        assert hook_budgets == [pytest.approx(10.0)]
        assert c60["budget_exhausted"] is False
        assert c60["results"][0]["arms"]["plain_stop_hook_checklist"]["error_code"] == "codex_hook_prep_timeout"

        # 4b. 3s suite + 45s arm -> 3.0s suite cap wins -> suite_deadline_exhausted, budget_exhausted=True, Arm 2 skipped.
        hook_budgets.clear()
        codex_clock["t"] = 5000.0
        c3 = run_tier1_suite(
            scenarios=[SCENARIO_S4],
            runners=[codex_runner],
            per_case_timeout_seconds=45.0,
            max_total_seconds=3.0,
            clock=lambda: codex_clock["t"],
        )
        assert hook_budgets == [pytest.approx(3.0)]
        assert c3["budget_exhausted"] is True
        assert c3["results"][0]["arms"]["plain_stop_hook_checklist"]["status"] == "budget_exhausted"
        assert c3["results"][0]["arms"]["loopx_default_path"]["behavior"]["skipped_due_to_budget"] is True

        # 4c. 4s suite + 1s arm -> 1.0s arm cap wins (3s left in suite!) -> codex_budget_exhausted_before_exec, budget_exhausted=False!
        hook_budgets.clear()
        codex_clock["t"] = 6000.0
        c4_1 = run_tier1_suite(
            scenarios=[SCENARIO_S4],
            runners=[codex_runner],
            per_case_timeout_seconds=1.0,
            max_total_seconds=4.0,
            clock=lambda: codex_clock["t"],
        )
        assert hook_budgets == [pytest.approx(1.0)]
        assert c4_1["budget_exhausted"] is False
        assert c4_1["results"][0]["arms"]["plain_stop_hook_checklist"]["status"] == "timeout"
        assert c4_1["results"][0]["arms"]["plain_stop_hook_checklist"]["error_code"] == "codex_budget_exhausted_before_exec"
    finally:
        import shutil as _shutil

        _shutil.rmtree(tmp_codex_dir, ignore_errors=True)


def _advance_clock_during_ark_preparation(monkeypatch, clock, seconds):
    import benchmark.runtime.control_tax_microbench as ctm

    install = ctm._install_instrumented_loopx_wrapper

    def install_with_delay(*args, **kwargs):
        result = install(*args, **kwargs)
        clock["t"] += seconds
        return result

    # Local wrapper preparation runs before dispatch on both Linux and Darwin.
    monkeypatch.setattr(ctm, "_install_instrumented_loopx_wrapper", install_with_delay)


def test_successful_hook_late_return_and_predispatch_min_timeout_enforcement(monkeypatch):
    import subprocess as sp

    import benchmark.runtime.control_tax_microbench as ctm

    real_run = ctm.subprocess.run
    tmp_dir = Path(ctm.tempfile.mkdtemp(prefix="loopx-predispatch-suite-"))
    try:
        auth_p = tmp_dir / "auth.json"
        auth_p.write_text('{"access_token": "stub"}', encoding="utf-8")
        auth_p.chmod(0o600)
        stub_codex = tmp_dir / "codex-noop"
        stub_codex.write_text(f"#!{sys.executable} -P\nimport sys\nsys.exit(0)\n", encoding="utf-8")
        stub_codex.chmod(0o755)

        codex_runner = CodexTrialRunner(
            model="gpt-6.2-sol",
            codex_bin=str(stub_codex),
            auth_json_path=auth_p,
        )

        # 1. Exact Round-6 regression: 3.0s suite, 250ms dispatch lag into runner entry (`arm_deadline` = t0 + 3.25),
        #    Stop hook gets 2.75s and succeeds, local post-hook prep lands at t0 + 3.05 (50ms past suite_deadline while
        #    arm_rem is still +0.20s) -> `codex exec` MUST NOT be launched!
        clock_1 = {"t": 7000.0}
        dispatched_codex_timeouts: list[float | None] = []
        hook_seen_budgets: list[float] = []
        orig_invoke = ctm._invoke_runner_arm

        def lagged_invoke(runner, **kwargs):
            exec_timeout = ctm._check_deadline_budget(
                max_seconds=kwargs["timeout_seconds"],
                suite_deadline=kwargs["suite_deadline"],
                clock=kwargs["clock"],
            )
            clock_1["t"] += 0.25
            return runner.execute_arm(
                scenario_id=kwargs["scenario_id"],
                arm_id=kwargs["arm_id"],
                prompt_text=kwargs["prompt_text"],
                trial_root=kwargs["trial_root"],
                project_root=kwargs["project_root"],
                logs_dir=kwargs["logs_dir"],
                host_prep_seconds=kwargs["host_prep_seconds"],
                official_stop_hook_checklist=kwargs["official_stop_hook_checklist"],
                timeout_seconds=exec_timeout,
                suite_deadline=kwargs["suite_deadline"],
                clock=kwargs["clock"],
            )

        monkeypatch.setattr(ctm, "_invoke_runner_arm", lagged_invoke)

        def succeeding_late_hook(env, home, *, deadline=None, mode=None):
            del env, mode
            assert deadline is not None
            eff = max(0.0, float(deadline - ctm.time.monotonic()))
            hook_seen_budgets.append(round(eff, 2))
            ctm.prepare_baseline_todo_checklist(home)
            # Hook + local wrap-up finishes 50ms past the 3.0s suite deadline (t = 7003.05),
            # while arm_deadline (7003.25) still has +200ms left!
            clock_1["t"] += 2.80
            return ["-c", "features.codex_hooks=true"]

        def intercept_codex_run(cmd, *args, **kwargs):
            if isinstance(cmd, list) and cmd and str(cmd[0]) == str(stub_codex):
                dispatched_codex_timeouts.append(kwargs.get("timeout"))
                raise AssertionError("codex exec should never be dispatched after suite_deadline")
            return real_run(cmd, *args, **kwargs)

        monkeypatch.setattr(ctm, "prepare_official_stop_hook", succeeding_late_hook)
        monkeypatch.setattr(ctm.subprocess, "run", intercept_codex_run)

        late_rep = run_tier1_suite(
            scenarios=[SCENARIO_S4],
            runners=[codex_runner],
            per_case_timeout_seconds=45.0,
            max_total_seconds=3.0,
            clock=lambda: clock_1["t"],
        )
        assert hook_seen_budgets == [pytest.approx(2.75, abs=0.05)]
        assert dispatched_codex_timeouts == []
        assert late_rep["budget_exhausted"] is True
        assert late_rep["passed"] is False
        late_arms = late_rep["results"][0]["arms"]
        assert late_arms["plain_stop_hook_checklist"]["status"] == "budget_exhausted"
        assert late_arms["plain_stop_hook_checklist"]["error_code"] == "suite_deadline_exhausted"
        assert late_arms["plain_stop_hook_checklist"]["behavior"]["skipped_due_to_budget"] is True
        assert late_arms["loopx_default_path"]["status"] == "budget_exhausted"
        assert late_arms["loopx_default_path"]["behavior"]["skipped_due_to_budget"] is True

        # 2. Both positive (`suite_rem=0.10s < arm_rem=0.35s`): pre-dispatch uses min(arm_rem, suite_rem)=0.10s,
        #    and if `codex exec` times out on that 0.10s suite cap, it attributes suite_deadline_exhausted (not codex_exec_timeout).
        clock_1["t"] = 8000.0
        hook_seen_budgets.clear()
        dispatched_codex_timeouts.clear()

        def succeeding_tight_hook(env, home, *, deadline=None, mode=None):
            del env, deadline, mode
            ctm.prepare_baseline_todo_checklist(home)
            # Entry was 8000.25 (`arm_deadline` = 8003.25), hook returns at 8002.90 -> suite_rem = 0.10, arm_rem = 0.35.
            clock_1["t"] += 2.65
            return ["-c", "features.codex_hooks=true"]

        def timeout_codex_run(cmd, *args, **kwargs):
            if isinstance(cmd, list) and cmd and str(cmd[0]) == str(stub_codex):
                to_val = float(kwargs["timeout"])
                dispatched_codex_timeouts.append(to_val)
                clock_1["t"] += to_val
                raise sp.TimeoutExpired(cmd=cmd, timeout=to_val)
            return real_run(cmd, *args, **kwargs)

        monkeypatch.setattr(ctm, "prepare_official_stop_hook", succeeding_tight_hook)
        monkeypatch.setattr(ctm.subprocess, "run", timeout_codex_run)

        tight_rep = run_tier1_suite(
            scenarios=[SCENARIO_S4],
            runners=[codex_runner],
            per_case_timeout_seconds=45.0,
            max_total_seconds=3.0,
            clock=lambda: clock_1["t"],
        )
        assert dispatched_codex_timeouts == [pytest.approx(0.10)]
        assert tight_rep["budget_exhausted"] is True
        tight_arms = tight_rep["results"][0]["arms"]
        assert tight_arms["plain_stop_hook_checklist"]["status"] == "budget_exhausted"
        assert tight_arms["plain_stop_hook_checklist"]["error_code"] == "suite_deadline_exhausted"
        assert tight_arms["plain_stop_hook_checklist"]["behavior"]["skipped_due_to_budget"] is False
        assert tight_arms["loopx_default_path"]["behavior"]["skipped_due_to_budget"] is True

        # 3. Conversely, under 4.0s suite + 1.0s arm (no entry lag), hook takes 0.40s -> arm_rem=0.60s < suite_rem=3.60s,
        #    so `codex exec` gets 0.60s, attributes `codex_exec_timeout` (`budget_exhausted=False`), and Arm 2 runs!
        monkeypatch.setattr(ctm, "_invoke_runner_arm", orig_invoke)
        clock_1["t"] = 9000.0
        dispatched_codex_timeouts.clear()

        def fast_hook(env, home, *, deadline=None, mode=None):
            del env, deadline, mode
            ctm.prepare_baseline_todo_checklist(home)
            clock_1["t"] += 0.40
            return ["-c", "features.codex_hooks=true"]

        monkeypatch.setattr(ctm, "prepare_official_stop_hook", fast_hook)
        arm_timeout_rep = run_tier1_suite(
            scenarios=[SCENARIO_S4],
            runners=[codex_runner],
            per_case_timeout_seconds=1.0,
            max_total_seconds=4.0,
            clock=lambda: clock_1["t"],
        )
        assert dispatched_codex_timeouts == [pytest.approx(0.60), pytest.approx(1.00)]
        assert arm_timeout_rep["budget_exhausted"] is False
        assert arm_timeout_rep["results"][0]["arms"]["plain_stop_hook_checklist"]["error_code"] == "codex_exec_timeout"
        assert arm_timeout_rep["results"][0]["arms"]["loopx_default_path"]["error_code"] == "codex_exec_timeout"

        # 4. Symmetric Ark pre-dispatch check: when entry lag puts `arm_deadline` (t0 + 3.25) past `suite_deadline` (t0 + 3.00)
        #    and sandbox/checklist prep finishes at t0 + 3.05, zero Ark HTTP calls are dispatched; at t0 + 2.90, transport gets 0.10s.
        monkeypatch.setattr(ctm.subprocess, "run", real_run)
        monkeypatch.setattr(ctm, "_invoke_runner_arm", lagged_invoke)
        ark_seen_timeouts: list[float] = []

        def stub_ark_transport(*, endpoint, headers, body, timeout_seconds):
            del endpoint, headers, body
            ark_seen_timeouts.append(float(timeout_seconds))
            resp = scripted_doubao_response(ScriptedAssistantAction(content="Done"), default_call_id="ak0")
            resp["usage"] = {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}
            return resp

        ark_runner = ArkFlashTrialRunner(api_key="synthetic-key", transport=stub_ark_transport)
        monkeypatch.setattr(ctm, "_verify_ark_os_write_sandbox", lambda **kw: "(allow default)")
        clock_1["t"] = 9500.0
        with monkeypatch.context() as preparation:
            _advance_clock_during_ark_preparation(preparation, clock_1, 2.80)
            ark_late_rep = run_tier1_suite(
                scenarios=[SCENARIO_S4],
                runners=[ark_runner],
                per_case_timeout_seconds=45.0,
                max_total_seconds=3.0,
                clock=lambda: clock_1["t"],
            )
        assert ark_seen_timeouts == []
        assert ark_late_rep["budget_exhausted"] is True
        assert ark_late_rep["results"][0]["arms"]["plain_stop_hook_checklist"]["error_code"] == "suite_deadline_exhausted"

        clock_1["t"] = 9600.0
        with monkeypatch.context() as preparation:
            _advance_clock_during_ark_preparation(preparation, clock_1, 2.65)
            ark_tight_rep = run_tier1_suite(
                scenarios=[SCENARIO_S2],
                runners=[ark_runner],
                per_case_timeout_seconds=45.0,
                max_total_seconds=3.0,
                clock=lambda: clock_1["t"],
            )
        assert ark_seen_timeouts[0] == pytest.approx(0.10)
        assert ark_tight_rep["results"][0]["arms"]["unseeded_plain"]["status"] == "ok"
    finally:
        import shutil as _shutil

        _shutil.rmtree(tmp_dir, ignore_errors=True)


def test_ark_first_post_suite_timeout_preserves_wake_receipt_vs_zero_post_skip(monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading

    import benchmark.runtime.control_tax_microbench as ctm
    from loopx.control_plane.testing.doubao_model_behavior_actor import (
        ARK_API_KEY_ENV,
        DoubaoActorTransportError,
        _direct_chat_completions_transport,
    )

    received_posts: list[int] = []
    release_stall = threading.Event()

    class _StallingArkHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            content_len = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(content_len)
            received_posts.append(content_len)
            release_stall.wait(timeout=2.0)
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b"{}")
            except OSError:
                pass

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            del format, args

    server = ThreadingHTTPServer(("127.0.0.1", 0), _StallingArkHandler)
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()
    try:
        host, port = server.server_address[:2]
        loopback_url = f"http://{host}:{port}/api/v3/chat/completions"

        clock = {"t": 10000.0}

        def clock_synced_http_transport(*, endpoint, headers, body, timeout_seconds):
            t_wall0 = ctm.time.monotonic()
            try:
                return _direct_chat_completions_transport(
                    endpoint=endpoint,
                    expected_endpoint=loopback_url,
                    endpoint_error_message="loopback endpoint mismatch",
                    provider_label="Doubao",
                    api_key_env=ARK_API_KEY_ENV,
                    headers=headers,
                    body=body,
                    timeout_seconds=timeout_seconds,
                )
            finally:
                clock["t"] += max(0.0, ctm.time.monotonic() - t_wall0)

        ark_runner = ArkFlashTrialRunner(
            api_key="synthetic-key",
            endpoint=loopback_url,
            transport=clock_synced_http_transport,
        )

        # 1. Paired positive case: 3.0s suite, prep leaves 250ms -> real HTTP POST reaches loopback server,
        #    _direct_ark_transport raises provider_timeout at ~250ms -> Arm 1 MUST record wake_count=1,
        #    skipped_due_to_budget=False, work_wall_seconds >= 0.2, and unknown (unverified_rollout) usage!
        monkeypatch.setattr(ctm, "_verify_ark_os_write_sandbox", lambda **kw: "(allow default)")
        with monkeypatch.context() as preparation:
            _advance_clock_during_ark_preparation(preparation, clock, 2.75)
            post_timeout_rep = run_tier1_suite(
                scenarios=[SCENARIO_S4],
                runners=[ark_runner],
                per_case_timeout_seconds=45.0,
                max_total_seconds=3.0,
                clock=lambda: clock["t"],
            )
        assert len(received_posts) == 1
        assert post_timeout_rep["budget_exhausted"] is True
        assert post_timeout_rep["passed"] is False
        arms_hit = post_timeout_rep["results"][0]["arms"]
        arm1 = arms_hit["plain_stop_hook_checklist"]
        arm2 = arms_hit["loopx_default_path"]
        assert arm1["status"] == "budget_exhausted"
        assert arm1["error_code"] == "suite_deadline_exhausted"
        assert arm1["behavior"]["skipped_due_to_budget"] is False
        assert arm1["telemetry"]["wake_count"] == 1
        assert arm1["telemetry"]["work_wall_seconds"] >= 0.20
        assert arm1["telemetry"]["usage_verified"] is False
        assert arm1["telemetry"]["usage_status"] == "unverified_rollout"
        assert arm1["telemetry"]["session_count"] == 1
        assert arm1["telemetry"]["cli_round_trips"] is None
        assert arm1["telemetry"]["prompt_tokens"] is None
        assert arm2["status"] == "budget_exhausted"
        assert arm2["behavior"]["skipped_due_to_budget"] is True
        assert arm2["telemetry"]["wake_count"] == 0

        # 2. Paired negative control: prep already consumes 3.05s (> 3.0s suite) -> zero HTTP POSTs sent,
        #    both arms report skipped_due_to_budget=True and wake_count=0!
        received_posts.clear()
        clock["t"] = 11000.0
        with monkeypatch.context() as preparation:
            _advance_clock_during_ark_preparation(preparation, clock, 3.05)
            zero_post_rep = run_tier1_suite(
                scenarios=[SCENARIO_S4],
                runners=[ark_runner],
                per_case_timeout_seconds=45.0,
                max_total_seconds=3.0,
                clock=lambda: clock["t"],
            )
        assert received_posts == []
        zero_arms = zero_post_rep["results"][0]["arms"]
        assert zero_arms["plain_stop_hook_checklist"]["behavior"]["skipped_due_to_budget"] is True
        assert zero_arms["plain_stop_hook_checklist"]["telemetry"]["wake_count"] == 0
        assert zero_arms["loopx_default_path"]["behavior"]["skipped_due_to_budget"] is True
        assert zero_arms["loopx_default_path"]["telemetry"]["wake_count"] == 0

        # 3. Multi-turn partial timeout: Step 1 returns verified usage, Step 2 POST times out at suite cap ->
        #    usage MUST fail closed (usage_verified=False, prompt_tokens=None) instead of claiming Step 1's partial tokens as complete!
        step_calls = {"n": 0}
        clock["t"] = 12000.0

        def partial_two_step_transport(*, endpoint, headers, body, timeout_seconds):
            del endpoint, headers, body
            step_calls["n"] += 1
            if step_calls["n"] == 1:
                clock["t"] += 0.50
                resp = scripted_doubao_response(
                    ScriptedAssistantAction(content="Trying to stop early."),
                    default_call_id="pt1",
                )
                resp["usage"] = {
                    "prompt_tokens": 100,
                    "completion_tokens": 20,
                    "total_tokens": 120,
                    "prompt_tokens_details": {"cached_tokens": 60},
                }
                return resp
            clock["t"] += float(timeout_seconds)
            raise DoubaoActorTransportError("timed out on step 2", error_code="provider_timeout")

        partial_runner = ArkFlashTrialRunner(api_key="synthetic-key", transport=partial_two_step_transport)
        partial_rep = run_tier1_suite(
            scenarios=[SCENARIO_S4],
            runners=[partial_runner],
            per_case_timeout_seconds=45.0,
            max_total_seconds=1.0,
            clock=lambda: clock["t"],
        )
        p_arm1 = partial_rep["results"][0]["arms"]["plain_stop_hook_checklist"]
        assert step_calls["n"] == 2
        assert p_arm1["behavior"]["skipped_due_to_budget"] is False
        assert p_arm1["telemetry"]["wake_count"] == 1
        assert p_arm1["telemetry"]["usage_verified"] is False
        assert p_arm1["telemetry"]["usage_status"] == "unverified_rollout"
        assert p_arm1["telemetry"]["prompt_tokens"] is None
    finally:
        release_stall.set()
        server.shutdown()
        server.server_close()


def test_temp_trial_dir_cleans_readonly_subdirs_retries_transient_enotempty_and_surfaces_persistent_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import errno
    import shutil
    from typing import Any

    import benchmark.runtime.control_tax_microbench as ctm

    # 1. Read-only 0o500 subdirectory + 0o400 file inside trial workspace cleans up automatically.
    captured_ro: Path | None = None
    with ctm._temp_trial_dir("loopx-test-ro-") as raw_dir:
        captured_ro = Path(raw_dir)
        ro_sub = captured_ro / "readonly_sub"
        ro_sub.mkdir(parents=True)
        ro_file = ro_sub / "artifact.txt"
        ro_file.write_text("locked", encoding="utf-8")
        ro_file.chmod(0o400)
        ro_sub.chmod(0o500)
    assert captured_ro is not None and not captured_ro.exists()

    # 2. Transient ENOTEMPTY on first cleanup attempt retries boundedly and succeeds cleanly.
    real_rmtree = shutil.rmtree
    transient_calls = {"n": 0}

    def flaky_once_rmtree(path: Any, *args: Any, **kwargs: Any) -> Any:
        transient_calls["n"] += 1
        if transient_calls["n"] == 1:
            raise OSError(errno.ENOTEMPTY, "Directory not empty", str(path))
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", flaky_once_rmtree)
    captured_transient: Path | None = None
    with ctm._temp_trial_dir("loopx-test-transient-") as raw_dir:
        captured_transient = Path(raw_dir)
        (captured_transient / "note.txt").write_text("ok", encoding="utf-8")
    assert transient_calls["n"] == 2
    assert captured_transient is not None and not captured_transient.exists()

    # 3. Persistent ENOTEMPTY across all bounded retries raises explicit OSError instead of silent retention.
    persistent_calls = {"n": 0}
    leaked_paths: list[Path] = []

    def always_enotempty(path: Any, *args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        persistent_calls["n"] += 1
        raise OSError(errno.ENOTEMPTY, "Persistent directory not empty", str(path))

    monkeypatch.setattr(shutil, "rmtree", always_enotempty)
    try:
        with pytest.raises(OSError) as cleanup_err_info:
            with ctm._temp_trial_dir("loopx-test-persist-") as raw_dir:
                p = Path(raw_dir)
                leaked_paths.append(p)
                (p / "busy.wal").write_text("wal", encoding="utf-8")
        assert cleanup_err_info.value.errno == errno.ENOTEMPTY
        assert persistent_calls["n"] == 3

        # 4. When trial body already raised an exception, preserve primary exception and attach cleanup note.
        persistent_calls["n"] = 0
        with pytest.raises(RuntimeError, match="primary trial failure") as body_err_info:
            with ctm._temp_trial_dir("loopx-test-body-exc-") as raw_dir:
                leaked_paths.append(Path(raw_dir))
                raise RuntimeError("primary trial failure")
        assert persistent_calls["n"] == 3
        notes = getattr(body_err_info.value, "__notes__", [])
        assert any("Temporary trial directory cleanup failed" in n for n in notes)
    finally:
        monkeypatch.setattr(shutil, "rmtree", real_rmtree)
        for p in leaked_paths:
            real_rmtree(p, ignore_errors=True)
