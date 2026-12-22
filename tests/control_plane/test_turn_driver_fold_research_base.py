"""Tests for unified LoopX Turn execution config, high-watermark fold, and H2 research mode."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from loopx.capabilities.explore.turn_research_hooks import (
    prepare_planned_iteration_context_for_research_mode,
    read_research_mode_state,
    research_mode_settlement_registration,
    research_mode_turn_registration,
)
from loopx.capabilities.turn_context import attach_turn_context, configured_post_settlement
from loopx.capabilities.turn_execution_config import resolve_turn_execution_config_for_goal
from loopx.cli import build_parser
from loopx.cli_commands.turn_host_request import resolve_turn_plan_configs
from loopx.control_plane.capability_hooks import project_turn_context
from loopx.control_plane.quota.turn_envelope import decode_semantic_unit_fold_option


_VALID_PROFILE = {
    "metric": "score",
    "unit": "points",
    "higher_is_better": True,
    "comparison_scope": "scope:demo_val",
    "input_revision": "rev:v1",
    "evaluation_ref": "eval:probe_v1",
}


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_git_workspace(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.name", "LoopX Test")
    _git(repo, "config", "user.email", "test@loopx.local")
    (repo / ".gitignore").write_text("ignored_cache/\n*.tmp\n", encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "solver.py").write_text("SCORE = 10.0\n", encoding="utf-8")
    (repo / "src" / "helper.py").write_text("MULTIPLIER = 1\n", encoding="utf-8")
    _git(repo, "add", ".gitignore", "src/solver.py", "src/helper.py")
    _git(repo, "commit", "-m", "initial baseline")


def _write_probe_script(script_path: Path, counter_path: Path) -> list[str]:
    script_path.write_text(
        "\n".join(
            [
                "import json, pathlib, sys",
                f"counter = pathlib.Path({str(counter_path)!r})",
                "count = int(counter.read_text()) if counter.exists() else 0",
                "counter.write_text(str(count + 1))",
                "ns = {}",
                "exec(pathlib.Path('src/solver.py').read_text(encoding='utf-8'), ns)",
                "exec(pathlib.Path('src/helper.py').read_text(encoding='utf-8'), ns)",
                "if ns.get('BROKEN'):",
                "    print(json.dumps({'verification_passed': False, 'summary': 'unit test failed'}))",
                "    sys.exit(0)",
                "val = float(ns['SCORE']) * float(ns['MULTIPLIER'])",
                "print(json.dumps({'verification_passed': True, 'authoritative_value': val, 'mechanism_family': f'score_{int(val)}'}))",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return [sys.executable, str(script_path)]


def _write_registry(registry_path: Path, repo: Path, *, policy: dict[str, object] | None = None) -> None:
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    registry_path.write_text(
        json.dumps(
            {
                "version": 1,
                "goals": [
                    {
                        "id": "demo-goal",
                        "repo": str(repo),
                        "policy": policy or {},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )


def test_cli_parser_exposes_fold_mode_and_research_mode_on_plan_and_run_once() -> None:
    parser = build_parser()
    plan_args = parser.parse_args(
        [
            "turn",
            "plan",
            "--goal-id",
            "demo-goal",
            "--agent-id",
            "antigravity",
            "--fold-mode",
            "high_watermark",
            "--research-mode-json",
            json.dumps(
                {
                    "enabled": True,
                    "authoritative": _VALID_PROFILE,
                }
            ),
        ]
    )
    assert plan_args.fold_mode == "high_watermark"
    assert plan_args.research_mode_json["enabled"] is True

    run_args = parser.parse_args(
        [
            "turn",
            "run-once",
            "--goal-id",
            "demo-goal",
            "--agent-id",
            "antigravity",
            "--project",
            ".",
            "--fold-mode",
            "off",
            "--no-research-mode",
        ]
    )
    assert run_args.fold_mode == "off"
    assert run_args.research_mode is False


def test_turn_plan_keeps_strategy_and_fold_on_one_revision(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    registry = tmp_path / ".loopx" / "registry.json"
    args = build_parser().parse_args(["turn", "plan", "--goal-id", "demo-goal", "--agent-id", "worker"])
    _write_registry(registry, tmp_path, policy={
        "context_strategy": {"mode": "auto"}, "turn_execution": {"fold_mode": "high_watermark"},
    })
    read_bytes = Path.read_bytes

    def replace_after_read(path: Path) -> bytes:
        data = read_bytes(path)
        if path == registry:
            _write_registry(registry, tmp_path, policy={
                "context_strategy": {"mode": "off"}, "turn_execution": {"fold_mode": "off"},
            })
        return data

    monkeypatch.setattr(Path, "read_bytes", replace_after_read)
    first = resolve_turn_plan_configs(args, registry, None)
    second = resolve_turn_plan_configs(args, registry, None)
    assert (first[0]["mode"], first[1]["fold_mode"]) == ("auto", "high_watermark")
    assert (second[0]["mode"], second[1]["fold_mode"]) == ("off", "off")


def test_turn_hooks_refresh_research_policy_between_calls_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    registry = tmp_path / ".loopx" / "registry.json"
    _write_registry(registry, tmp_path, policy={"context_strategy": {"mode": "off"}})
    read_bytes = Path.read_bytes

    def enable_after_read(path: Path) -> bytes:
        data = read_bytes(path)
        if path == registry:
            _write_registry(registry, tmp_path, policy={"turn_execution": {"research_mode": {
                "enabled": True, "node_id": "node:shared_base", "authoritative": _VALID_PROFILE,
                "eval_cmd": ["python3", "eval.py"],
            }}})
        return data

    monkeypatch.setattr(Path, "read_bytes", enable_after_read)

    def context(turn_id: str, **overrides):
        payload = {}
        attach_turn_context(
            payload, registry_path=registry, goal_id="demo-goal", agent_id="worker", decision={},
            turn_instance_id=turn_id, runtime_root=tmp_path / "runtime", **overrides,
        )
        assert "turn_context_hook_failures" not in payload
        return payload

    assert "research_mode_state" not in context("first")
    assert context("second")["research_mode_state"]["enabled"] is True
    assert "research_mode_state" not in context("override", research_mode_config={"enabled": False})


def test_unified_config_resolves_goal_policy_and_activates_canonical_semantic_unit_fold(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    registry_path = repo / ".loopx" / "registry.json"
    _write_registry(
        registry_path,
        repo,
        policy={
            "turn_execution": {
                "fold_mode": "high_watermark",
                "semantic_unit_fold": {"high_watermark_ratio": 0.65, "min_net_savings_tokens": 128},
                "research_mode": {
                    "enabled": True,
                    "node_id": "node:shared_base",
                    "authoritative": _VALID_PROFILE,
                    "eval_cmd": ["python3", "eval.py"],
                },
            }
        },
    )

    cfg = resolve_turn_execution_config_for_goal(registry_path=registry_path, goal_id="demo-goal")
    assert cfg["active"] is True
    assert cfg["fold_mode"] == "high_watermark"
    assert cfg["fold_source"] == "goal_policy"
    assert cfg["research_mode_enabled"] is True
    assert cfg["research_mode_source"] == "goal_policy"

    # Normalized fold option must be accepted directly by the single TS semantic_unit_fold decoder.
    decoded = decode_semantic_unit_fold_option({"semantic_unit_fold": cfg["semantic_unit_fold"]})
    assert decoded["active"] is True
    assert decoded["config"]["enabled"] is True
    assert decoded["config"]["min_net_savings_tokens"] == 128

    # Explicit CLI off overrides Goal policy cleanly.
    off_cfg = resolve_turn_execution_config_for_goal(
        cli_fold_mode="off",
        cli_research_mode=False,
        registry_path=registry_path,
        goal_id="demo-goal",
    )
    assert off_cfg["active"] is False
    assert off_cfg["semantic_unit_fold"] is None
    assert off_cfg["research_mode"] is None


def test_research_mode_end_to_end_ratchet_restore_fork_context_and_replay(tmp_path: Path) -> None:
    repo = tmp_path / "workspace"
    _init_git_workspace(repo)
    runtime_root = tmp_path / "runtime"
    registry_path = repo / ".loopx" / "registry.json"
    probe_counter = tmp_path / "probe_count.txt"
    eval_cmd = _write_probe_script(tmp_path / "probe.py", probe_counter)

    research_cfg_policy = {
        "turn_execution": {
            "research_mode": {
                "enabled": True,
                "node_id": "node:e2e_ratchet",
                "authoritative": _VALID_PROFILE,
                "eval_cmd": eval_cmd,
                "eval_timeout_seconds": 30,
                "fork_on_verification_failure": True,
            }
        }
    }
    _write_registry(registry_path, repo, policy=research_cfg_policy)
    (repo / ".local").mkdir(parents=True, exist_ok=True)
    (repo / ".local" / "private_note.txt").write_text("keep-me\n", encoding="utf-8")
    (repo / "ignored_cache").mkdir(parents=True, exist_ok=True)
    (repo / "ignored_cache" / "artifact.bin").write_text("cached-bytes\n", encoding="utf-8")

    resolved = resolve_turn_execution_config_for_goal(registry_path=registry_path, goal_id="demo-goal")
    rm_cfg = resolved["research_mode"]
    assert rm_cfg["enabled"] is True

    def _plan(turn_key: str, todo_id: str, open_count: int) -> dict[str, object]:
        return {
            "transaction": {"turn_key": turn_key, "turn_instance_id": turn_key},
            "route": {"selected_todo": {"todo_id": todo_id}},
            "session": {"cwd": str(repo)},
            "work_contract": {"agent_todo_summary": {"open_count": open_count}},
        }

    evidence_ok = {"writeback": {"ok": True}, "quota_spend": {"ok": True}}

    # Step 1: Turn 1 settles a valid multi-file improvement (score = 20.0) -> incumbent captured.
    (repo / "src" / "solver.py").write_text("SCORE = 20.0\n", encoding="utf-8")
    (repo / "src" / "helper.py").write_text("MULTIPLIER = 1\n", encoding="utf-8")
    post_hook = configured_post_settlement(
        _plan("turn_0001_aaaa", "todo_1", 3),
        registry_path=registry_path,
        goal_id="demo-goal",
        agent_id="antigravity",
        runtime_root=runtime_root,
        project=repo,
        research_mode_config=rm_cfg,
    )
    assert post_hook is not None
    out1 = post_hook(
        _plan("turn_0001_aaaa", "todo_1", 3),
        {"result_kind": "validated_completion", "summary": "improved solver to 20.0", "usage": {"total_tokens": 1200}},
        evidence_ok,
    )
    r1 = out1["results"]["explore.research_mode"]
    assert r1["ok"] is True
    assert r1["ratchet_disposition"] == "capture_new_incumbent"
    assert r1["workspace_restored"] is False
    assert r1["staged_clean_session_fork"] is False
    assert r1["incumbent_authoritative_value"] == 20.0
    assert int(probe_counter.read_text()) == 1

    # Next Turn stays `resume` since no fork was staged.
    next_ctx, pending = prepare_planned_iteration_context_for_research_mode(
        runtime_root=runtime_root,
        goal_id="demo-goal",
        agent_id="antigravity",
        requested_iteration_context="resume",
        research_mode_config=rm_cfg,
    )
    assert next_ctx == "resume"
    assert pending is None

    # Step 2: Turn 2 breaks multi-file verification -> H2 restores incumbent, preserves ignored/.local/.loopx, stages fork!
    (repo / "src" / "solver.py").write_text("BROKEN = True\nSCORE = 0.0\n", encoding="utf-8")
    (repo / "src" / "helper.py").write_text("MULTIPLIER = 999\n", encoding="utf-8")
    out2 = post_hook(
        _plan("turn_0002_bbbb", "todo_2", 2),
        {"result_kind": "validated_completion", "summary": "risky rewrite"},
        evidence_ok,
    )
    r2 = out2["results"]["explore.research_mode"]
    assert r2["ok"] is True
    assert r2["ratchet_trigger"] == "verification_gate_failed"
    assert r2["workspace_restored"] is True
    assert r2["staged_clean_session_fork"] is True
    assert r2["dead_end_count"] == 1
    assert int(probe_counter.read_text()) == 2

    # Multi-file workspace restored cleanly while preserving .local, .loopx, and gitignored files.
    assert "SCORE = 20.0" in (repo / "src" / "solver.py").read_text(encoding="utf-8")
    assert "MULTIPLIER = 1" in (repo / "src" / "helper.py").read_text(encoding="utf-8")
    assert (repo / ".local" / "private_note.txt").read_text(encoding="utf-8") == "keep-me\n"
    assert (repo / "ignored_cache" / "artifact.bin").read_text(encoding="utf-8") == "cached-bytes\n"
    assert (repo / ".loopx" / "h2_dead_end_ledger.json").is_file()

    # Step 2b: Idempotent replay of Turn 2 must NOT re-execute eval_cmd or mutate Git again.
    reg_direct = research_mode_settlement_registration(
        _plan("turn_0002_bbbb", "todo_2", 2),
        runtime_root=runtime_root,
        goal_id="demo-goal",
        agent_id="antigravity",
        project=repo,
        research_mode_config=rm_cfg,
    )
    assert reg_direct is not None
    replay2 = reg_direct.callback(
        _plan("turn_0002_bbbb", "todo_2", 2),
        {"result_kind": "validated_completion", "summary": "risky rewrite"},
        evidence_ok,
    )
    assert replay2["replayed"] is True
    assert replay2["external_writes_performed"] is False
    assert int(probe_counter.read_text()) == 2

    # Step 3: Next Turn planning flips `resume` -> `fresh`, and attach_turn_context injects bounded fork brief + dead_end_ledger!
    fork_ctx, staged = prepare_planned_iteration_context_for_research_mode(
        runtime_root=runtime_root,
        goal_id="demo-goal",
        agent_id="antigravity",
        requested_iteration_context="resume",
        research_mode_config=rm_cfg,
    )
    assert fork_ctx == "fresh"
    assert staged is not None
    assert staged["ratchet_trigger"] == "verification_gate_failed"

    turn3_payload: dict[str, object] = {
        "host": {"kind": "codex-cli"},
        "session": {"cwd": str(repo), "context_policy": {"mode": "fresh", "binding_scope": "agent"}},
        "transaction": {"turn_key": "sha256:" + "3" * 64, "turn_instance_id": "turn_0003_cccc"},
        "route": {"selected_todo": {"todo_id": "todo_3"}},
        "goal_id": "demo-goal",
        "agent_id": "antigravity",
    }
    attach_turn_context(
        turn3_payload,
        registry_path=registry_path,
        goal_id="demo-goal",
        agent_id="antigravity",
        decision={"goal_id": "demo-goal"},
        turn_instance_id="turn_0003_cccc",
        runtime_root=runtime_root,
        research_mode_config=rm_cfg,
    )
    assert "turn_context_hook_failures" not in turn3_payload
    rm_state = turn3_payload["research_mode_state"]
    assert isinstance(rm_state, dict)
    assert rm_state["fork_delivered"] is True
    assert rm_state["workspace_restored"] is True
    assert rm_state["dead_end_count"] == 1
    projected_ctx = project_turn_context(turn3_payload)
    assert "research_mode_counterfactual_fork" in projected_ctx["capability_context_fields"]
    fork_slot = projected_ctx["research_mode_counterfactual_fork"]
    assert fork_slot["schema_version"] == "loopx_research_mode_fork_context_v0"
    assert len(fork_slot["dead_end_ledger"]) == 1
    assert len(fork_slot["prompt_markdown"]) <= 3200
    assert any("research_mode_counterfactual_fork" in line for line in projected_ctx["capability_instructions"])

    # Step 4: Turn 3 settles a new valid improvement (score = 35.0) -> consumes staged fork and returns to `resume`.
    (repo / "src" / "solver.py").write_text("SCORE = 35.0\n", encoding="utf-8")
    out3 = post_hook(
        _plan("turn_0003_cccc", "todo_3", 1),
        {"result_kind": "validated_completion", "summary": "clean counterfactual win"},
        evidence_ok,
    )
    r3 = out3["results"]["explore.research_mode"]
    assert r3["ok"] is True
    assert r3["ratchet_disposition"] == "capture_new_incumbent"
    assert r3["incumbent_authoritative_value"] == 35.0
    assert r3["staged_clean_session_fork"] is False

    after_ctx, after_pending = prepare_planned_iteration_context_for_research_mode(
        runtime_root=runtime_root,
        goal_id="demo-goal",
        agent_id="antigravity",
        requested_iteration_context="resume",
        research_mode_config=rm_cfg,
    )
    assert after_ctx == "resume"
    assert after_pending is None


def test_research_mode_fails_closed_on_file_sqlite_state_divergence(tmp_path: Path) -> None:
    repo = tmp_path / "workspace"
    _init_git_workspace(repo)
    runtime_root = tmp_path / "runtime"
    registry_path = repo / ".loopx" / "registry.json"
    _write_registry(registry_path, repo)
    probe_counter = tmp_path / "probe_count.txt"
    eval_cmd = _write_probe_script(tmp_path / "probe.py", probe_counter)

    rm_cfg = resolve_turn_execution_config_for_goal(
        cli_research_mode_json={
            "enabled": True,
            "node_id": "node:conflict",
            "authoritative": _VALID_PROFILE,
            "eval_cmd": eval_cmd,
        },
        registry_path=registry_path,
        goal_id="demo-goal",
    )["research_mode"]

    reg = research_mode_settlement_registration(
        {},
        runtime_root=runtime_root,
        goal_id="demo-goal",
        agent_id="antigravity",
        project=repo,
        research_mode_config=rm_cfg,
    )
    assert reg is not None
    reg.callback(
        {
            "transaction": {"turn_key": "turn_init_1111"},
            "route": {"selected_todo": {"todo_id": "todo_1"}},
            "session": {"cwd": str(repo)},
        },
        {"result_kind": "validated_completion", "summary": "baseline"},
        {"writeback": {"ok": True}, "quota_spend": {"ok": True}},
    )

    # Corrupt SQLite payload while leaving JSON file intact -> must fail closed on divergence!
    sqlite_path = runtime_root / "goals" / "demo-goal" / "turn_prefetch_state.sqlite"
    with sqlite3.connect(str(sqlite_path)) as conn:
        conn.execute(
            "UPDATE research_mode_state SET payload_json = ?, state_sha256 = ?",
            (json.dumps({"tampered": True}), "deadbeef"),
        )
        conn.commit()

    state = read_research_mode_state(
        runtime_root,
        goal_id="demo-goal",
        agent_id="antigravity",
        node_id="node:conflict",
    )
    assert state.get("state_conflict") is True

    out = reg.callback(
        {
            "transaction": {"turn_key": "turn_next_2222"},
            "route": {"selected_todo": {"todo_id": "todo_2"}},
            "session": {"cwd": str(repo)},
        },
        {"result_kind": "validated_completion", "summary": "next"},
        {"writeback": {"ok": True}, "quota_spend": {"ok": True}},
    )
    assert out["status"] == "state_conflict"
    assert out["workspace_restored"] is False
    assert out["external_writes_performed"] is False
    assert int(probe_counter.read_text()) == 1

    # Turn context hook also reports state_conflict safely without crashing.
    hook = research_mode_turn_registration(
        {},
        runtime_root=runtime_root,
        goal_id="demo-goal",
        agent_id="antigravity",
        research_mode_config=rm_cfg,
    )
    produced = hook.producer()
    assert produced["readback"]["research_mode_state"]["state_conflict"] is True
    assert produced["context_fields"] == {}


def test_research_mode_skips_non_matching_result_kind_and_handles_restore_conflict(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "workspace"
    _init_git_workspace(repo)
    runtime_root = tmp_path / "runtime"
    registry_path = repo / ".loopx" / "registry.json"
    _write_registry(registry_path, repo)
    probe_counter = tmp_path / "probe_count.txt"
    eval_cmd = _write_probe_script(tmp_path / "probe.py", probe_counter)

    rm_cfg = resolve_turn_execution_config_for_goal(
        cli_research_mode_json={
            "enabled": True,
            "node_id": "node:edge",
            "authoritative": _VALID_PROFILE,
            "eval_cmd": eval_cmd,
        },
        registry_path=registry_path,
        goal_id="demo-goal",
    )["research_mode"]

    reg = research_mode_settlement_registration(
        {},
        runtime_root=runtime_root,
        goal_id="demo-goal",
        agent_id="antigravity",
        project=repo,
        research_mode_config=rm_cfg,
    )
    assert reg is not None

    # Default settle_trigger is validated_completion -> validated_progress is skipped cleanly.
    skipped = reg.callback(
        {
            "transaction": {"turn_key": "turn_prog_0001"},
            "route": {"selected_todo": {"todo_id": "todo_1"}},
            "session": {"cwd": str(repo)},
        },
        {"result_kind": "validated_progress", "summary": "mid-way"},
        {"writeback": {"ok": True}, "quota_spend": {"ok": True}},
    )
    assert skipped["status"] == "skipped"
    assert skipped["reason"] == "result_kind_not_eligible"
    assert not probe_counter.exists()

    # Capture valid incumbent, then add gitignore pattern colliding with incumbent file to trigger WorkspaceRestoreConflictError.
    (repo / "src" / "extra.py").write_text("X = 1\n", encoding="utf-8")
    r1 = reg.callback(
        {
            "transaction": {"turn_key": "turn_comp_0001"},
            "route": {"selected_todo": {"todo_id": "todo_1"}},
            "session": {"cwd": str(repo)},
        },
        {"result_kind": "validated_completion", "summary": "incumbent"},
        {"writeback": {"ok": True}, "quota_spend": {"ok": True}},
    )
    assert r1["ok"] is True

    # Now ignore src/extra.py and break verification -> restore must refuse to overwrite the now-ignored file.
    (repo / ".gitignore").write_text("ignored_cache/\n*.tmp\nsrc/extra.py\n", encoding="utf-8")
    (repo / "src" / "extra.py").write_text("LOCAL_IGNORED_SECRET = 42\n", encoding="utf-8")
    (repo / "src" / "solver.py").write_text("BROKEN = True\n", encoding="utf-8")
    r2 = reg.callback(
        {
            "transaction": {"turn_key": "turn_comp_0002"},
            "route": {"selected_todo": {"todo_id": "todo_2"}},
            "session": {"cwd": str(repo)},
        },
        {"result_kind": "validated_completion", "summary": "broken"},
        {"writeback": {"ok": True}, "quota_spend": {"ok": True}},
    )
    assert r2["status"] == "workspace_restore_conflict"
    assert r2["ok"] is False
    assert r2["workspace_restored"] is False
    assert "src/extra.py" in r2["restore_conflict"]["conflicting_paths"]
    assert (repo / "src" / "extra.py").read_text(encoding="utf-8") == "LOCAL_IGNORED_SECRET = 42\n"


@pytest.mark.parametrize("bad_mode", ["invalid", "auto"])
def test_resolve_turn_execution_config_rejects_invalid_fold_mode(bad_mode: str) -> None:
    with pytest.raises(ValueError, match="fold_mode"):
        resolve_turn_execution_config_for_goal(cli_fold_mode=bad_mode)


def test_research_mode_checkpoint_id_preserves_full_turn_digest_to_git_ref_boundary(
    tmp_path: Path,
) -> None:
    """Distinct sha256 turns sharing a long prefix must not alias checkpoints or replace the incumbent."""
    from loopx.capabilities.explore.checkpoint_ratchet import (
        _load_ratchet_store,
        _sanitize_ref_segment,
    )

    repo = tmp_path / "workspace"
    _init_git_workspace(repo)
    runtime_root = tmp_path / "runtime"
    registry_path = repo / ".loopx" / "registry.json"
    _write_registry(registry_path, repo)

    probe_counter = tmp_path / "probe_count.txt"
    eval_cmd = _write_probe_script(tmp_path / "probe.py", probe_counter)
    # Turn 1 scores 20, Turn 2 scores 10 (both pass verification).
    turn_key_1 = "sha256:" + "abcde" + ("0" * 58) + "1"
    turn_key_2 = "sha256:" + "abcde" + ("0" * 58) + "2"

    rm_cfg = resolve_turn_execution_config_for_goal(
        cli_research_mode_json={
            "enabled": True,
            "node_id": "node:prefix-collision",
            "authoritative": _VALID_PROFILE,
            "eval_cmd": eval_cmd,
            "fork_on_incumbent_regression": False,
        },
        registry_path=registry_path,
        goal_id="demo-goal",
    )["research_mode"]

    reg = research_mode_settlement_registration(
        {},
        runtime_root=runtime_root,
        goal_id="demo-goal",
        agent_id="antigravity",
        project=repo,
        research_mode_config=rm_cfg,
    )
    assert reg is not None

    (repo / "src" / "solver.py").write_text("SCORE = 20.0\n", encoding="utf-8")
    r1 = reg.callback(
        {
            "transaction": {"turn_key": turn_key_1},
            "route": {"selected_todo": {"todo_id": "todo_2513283b01b9043f32e8eba0"}},
            "session": {"cwd": str(repo)},
        },
        {"result_kind": "validated_completion", "summary": "score 20 candidate"},
        {"writeback": {"ok": True}, "quota_spend": {"ok": True}},
    )
    assert r1["ok"] is True
    assert r1["incumbent_checkpoint_id"] == r1["checkpoint_id"]

    # Second distinct turn for the exact same Todo whose sha256 shares the first 63 hex digits.
    (repo / "src" / "solver.py").write_text("SCORE = 10.0\n", encoding="utf-8")
    r2 = reg.callback(
        {
            "transaction": {"turn_key": turn_key_2},
            "route": {"selected_todo": {"todo_id": "todo_2513283b01b9043f32e8eba0"}},
            "session": {"cwd": str(repo)},
        },
        {"result_kind": "validated_completion", "summary": "score 10 candidate"},
        {"writeback": {"ok": True}, "quota_spend": {"ok": True}},
    )
    assert r2["ok"] is True

    cp1 = str(r1["checkpoint_id"])
    cp2 = str(r2["checkpoint_id"])
    assert cp1 != cp2
    assert len(cp1) <= 80 and _sanitize_ref_segment(cp1) == cp1
    assert len(cp2) <= 80 and _sanitize_ref_segment(cp2) == cp2
    # Higher-scoring Turn 1 remains the incumbent (score 20), not replaced by Turn 2 (score 10).
    assert r2["incumbent_checkpoint_id"] == cp1

    store = _load_ratchet_store(runtime_root, "demo-goal")
    node_state = store["nodes"]["node:prefix-collision"]
    cp_by_id = {row["checkpoint_id"]: row for row in node_state["checkpoints"]}
    assert {cp1, cp2}.issubset(cp_by_id)
    assert node_state["latest_decision"]["incumbent_checkpoint_id"] == cp1
    assert cp_by_id[cp1]["authoritative_value"] == 20.0
    assert cp_by_id[cp2]["authoritative_value"] == 10.0

    # Both distinct Git refs exist and are pinned without aliasing.
    ref1 = subprocess.run(
        ["git", "rev-parse", "--verify", f"refs/loopx/checkpoints/demo-goal/{cp1}"],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    ref2 = subprocess.run(
        ["git", "rev-parse", "--verify", f"refs/loopx/checkpoints/demo-goal/{cp2}"],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert ref1 != ref2

    # Replaying Turn 1 is idempotent and returns the identical checkpoint_id without rerunning the probe.
    calls_before = int(probe_counter.read_text(encoding="utf-8").strip())
    r1_replay = reg.callback(
        {
            "transaction": {"turn_key": turn_key_1},
            "route": {"selected_todo": {"todo_id": "todo_2513283b01b9043f32e8eba0"}},
            "session": {"cwd": str(repo)},
        },
        {"result_kind": "validated_completion", "summary": "score 20 candidate"},
        {"writeback": {"ok": True}, "quota_spend": {"ok": True}},
    )
    assert r1_replay["replayed"] is True
    assert r1_replay["checkpoint_id"] == cp1
    assert int(probe_counter.read_text(encoding="utf-8").strip()) == calls_before


def test_research_mode_recovers_original_receipt_after_transient_sqlite_write_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A transient SQLite write fault during H2 settlement must recover the original receipt once without state_conflict."""
    import loopx.capabilities.explore.turn_research_hooks as hooks_mod

    repo = tmp_path / "repo"
    _init_git_workspace(repo)
    runtime_root = tmp_path / "runtime"
    registry_path = repo / ".loopx" / "registry.json"
    _write_registry(registry_path, repo)
    probe_counter = tmp_path / "eval_calls.txt"
    eval_cmd = _write_probe_script(tmp_path / "probe.py", probe_counter)
    cfg = resolve_turn_execution_config_for_goal(
        cli_research_mode_json={
            "enabled": True,
            "node_id": "node:transient-sqlite-fault",
            "authoritative": _VALID_PROFILE,
            "eval_cmd": eval_cmd,
            "fork_on_incumbent_regression": False,
        },
        registry_path=registry_path,
        goal_id="demo-goal",
    )["research_mode"]

    def make_hook():
        reg = hooks_mod.research_mode_settlement_registration(
            {},
            runtime_root=runtime_root,
            goal_id="demo-goal",
            agent_id="worker-a",
            project=repo,
            research_mode_config=cfg,
        )
        assert reg is not None
        return reg

    # Turn 1 settles cleanly (eval_count == 1).
    (repo / "src" / "solver.py").write_text("SCORE = 10.0\n", encoding="utf-8")
    r1 = make_hook().callback(
        {
            "transaction": {"turn_key": "sha256:" + "1" * 64},
            "route": {"selected_todo": {"todo_id": "todo_fault_01"}},
            "session": {"cwd": str(repo)},
        },
        {"result_kind": "validated_completion", "summary": "turn 1"},
        {"writeback": {"ok": True}, "quota_spend": {"ok": True}},
    )
    assert r1["ok"] is True
    assert int(probe_counter.read_text().strip()) == 1

    # Turn 2 evaluates (eval_count == 2), then suffers a transient SQLite write error.
    (repo / "src" / "solver.py").write_text("SCORE = 15.0\n", encoding="utf-8")
    real_write_sqlite = hooks_mod._write_sqlite_state

    def fail_once(*args, **kwargs):
        raise OSError("transient sqlite busy")

    monkeypatch.setattr(hooks_mod, "_write_sqlite_state", fail_once)
    with pytest.raises(OSError, match="transient sqlite busy"):
        make_hook().callback(
            {
                "transaction": {"turn_key": "sha256:" + "2" * 64},
                "route": {"selected_todo": {"todo_id": "todo_fault_02"}},
                "session": {"cwd": str(repo)},
            },
            {"result_kind": "validated_completion", "summary": "turn 2"},
            {"writeback": {"ok": True}, "quota_spend": {"ok": True}},
        )
    assert int(probe_counter.read_text().strip()) == 2

    # Clear transient fault, rebuild hook, and retry Turn 2 -> recovers original receipt WITHOUT re-evaluating.
    monkeypatch.setattr(hooks_mod, "_write_sqlite_state", real_write_sqlite)
    r2_retry = make_hook().callback(
        {
            "transaction": {"turn_key": "sha256:" + "2" * 64},
            "route": {"selected_todo": {"todo_id": "todo_fault_02"}},
            "session": {"cwd": str(repo)},
        },
        {"result_kind": "validated_completion", "summary": "turn 2"},
        {"writeback": {"ok": True}, "quota_spend": {"ok": True}},
    )
    assert r2_retry.get("status") != "state_conflict"
    assert r2_retry["ok"] is True
    assert r2_retry["replayed"] is True
    assert int(probe_counter.read_text().strip()) == 2

    # Subsequent Turn 3 advances cleanly with zero state_conflict.
    (repo / "src" / "solver.py").write_text("SCORE = 20.0\n", encoding="utf-8")
    r3 = make_hook().callback(
        {
            "transaction": {"turn_key": "sha256:" + "3" * 64},
            "route": {"selected_todo": {"todo_id": "todo_fault_03"}},
            "session": {"cwd": str(repo)},
        },
        {"result_kind": "validated_completion", "summary": "turn 3"},
        {"writeback": {"ok": True}, "quota_spend": {"ok": True}},
    )
    assert r3.get("status") != "state_conflict"
    assert r3["ok"] is True
    assert int(probe_counter.read_text().strip()) == 3
