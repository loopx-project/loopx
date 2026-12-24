"""Tests for bench_ckpt tool-schema fingerprint, frozen-judge digest, and saturation guards."""

from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any

import pytest

from benchmark.runtime.bench_ckpt import (
    assert_resume_tool_schema_match,
    compute_frozen_judge_digest,
    extract_tool_schema_fingerprint,
    pack_bench_ckpt,
    qualify_local_bench_ckpt,
    restore_bench_ckpt,
    verify_bench_ckpt,
)


def _build_fixture(
    tmp_path: Path,
    *,
    score_value: float = 1108.0,
    include_rollout_tools: bool = True,
) -> dict[str, Any]:
    root = tmp_path.resolve()
    ws = root / "src-workspace"
    ext = root / "src-external"
    loopx_dir = root / "src-loopx"
    ws.mkdir()
    ext.mkdir()
    loopx_dir.mkdir()

    # Non-summary code workspace + independent local judge script inside external_state
    (ws / "kernel.py").write_text(
        f"SCORE = {score_value}\n", encoding="utf-8"
    )
    judge_script = ext / "judge.py"
    judge_script.write_text(
        "import json, pathlib, sys\n"
        "ws = pathlib.Path(sys.argv[1])\n"
        "ns = {}\n"
        "exec((ws / 'kernel.py').read_text(encoding='utf-8'), ns)\n"
        "print(json.dumps({'score': float(ns['SCORE']), 'passed': True, 'metrics': {'cycles': float(ns['SCORE'])}}))\n",
        encoding="utf-8",
    )

    tools_decl = [
        {"name": "exec_command", "parameters": {"type": "object", "properties": {"cmd": {"type": "string"}}}},
        {"name": "apply_patch", "parameters": {"type": "object", "properties": {"input": {"type": "string"}}}},
    ]
    rollout = root / "rollout.jsonl"
    events: list[dict[str, Any]] = [
        {
            "seq": 1,
            "turn_id": "turn-1",
            "type": "session_meta",
            "payload": {"tools": tools_decl} if include_rollout_tools else {},
        },
        {"seq": 2, "turn_id": "turn-2", "type": "assistant", "text": "kernel step"},
        {"seq": 3, "turn_id": "turn-3", "type": "assistant", "text": "future leak"},
    ]
    rollout.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")

    # Minimal valid loopx_state ledger files (todos.json, quota.json, cooldown.json)
    (loopx_dir / "todos.json").write_text(
        json.dumps({"items": [{"id": "todo-1", "status": "open"}]}), encoding="utf-8"
    )
    (loopx_dir / "quota.json").write_text(
        json.dumps({"settled_effect_ids": ["eff-pre-ckpt-001"]}), encoding="utf-8"
    )
    (loopx_dir / "cooldown.json").write_text(
        json.dumps({"next_eligible_at_ms": 0}), encoding="utf-8"
    )

    return {
        "workspace": ws,
        "external_state": ext,
        "loopx_state": loopx_dir,
        "rollout": rollout,
        "scorer_argv": [sys.executable, str(judge_script), str(ws)],
        "tools_decl": tools_decl,
        "judge_script": judge_script,
    }


def test_pack_verify_qualify_seals_tool_schema_frozen_judge_and_paired_eligibility(tmp_path: Path) -> None:
    fx = _build_fixture(tmp_path, score_value=1108.0, include_rollout_tools=True)
    ckpt_dir = tmp_path.resolve() / "sealed-vliw-1108"
    packed = pack_bench_ckpt(
        destination=ckpt_dir,
        task_id="vliw_kernel_optimization",
        stage="mid",
        workspace=fx["workspace"],
        external_state=fx["external_state"],
        rollout_path=fx["rollout"],
        turn_id="turn-2",
        seq=2,
        loopx_state=fx["loopx_state"],
        scorer_argv=fx["scorer_argv"],
        elapsed_wall_seconds=12_000.0,
        active_compute_seconds=9_500.0,
        effective_turns=25,
        max_possible_score=1000.0,
        score_polarity="lower_is_better",
    )
    assert packed["tool_schema_sha256"] is not None
    assert packed["tool_names"] == ["apply_patch", "exec_command"]
    assert packed["frozen_judge_digest"] is not None
    assert len(packed["frozen_judge_digest"]) == 64
    assert packed["paired_eligible"] is True
    assert packed["paired_ineligible_reason"] is None
    assert packed["active_compute_seconds"] == pytest.approx(9_500.0)

    verified = verify_bench_ckpt(ckpt_dir, expected_sha256=packed["checkpoint_sha256"])
    assert verified["tool_schema_sha256"] == packed["tool_schema_sha256"]
    assert verified["frozen_judge_digest"] == packed["frozen_judge_digest"]
    assert verified["paired_eligible"] is True

    # Double clean restore + dual-mode qualification with matching resume tool schema (even reordered!)
    reordered_tools = list(reversed(fx["tools_decl"]))
    qual = qualify_local_bench_ckpt(
        checkpoint_root=ckpt_dir,
        expected_sha256=packed["checkpoint_sha256"],
        output_dir=tmp_path.resolve() / "qual-out",
        resume_tool_schema=reordered_tools,
    )
    assert qual["passed"] is True
    assert qual["tool_schema_verified"] is True
    assert qual["frozen_judge_verified"] is True
    assert qual["frozen_judge_digest"] == packed["frozen_judge_digest"]
    assert qual["paired_eligible"] is True


def test_restore_fails_closed_on_tool_schema_pruning_drift(tmp_path: Path) -> None:
    fx = _build_fixture(tmp_path, score_value=1098.0, include_rollout_tools=True)
    ckpt_dir = tmp_path.resolve() / "sealed-vliw-1098"
    packed = pack_bench_ckpt(
        destination=ckpt_dir,
        task_id="vliw_kernel_optimization",
        stage="deep",
        workspace=fx["workspace"],
        external_state=fx["external_state"],
        rollout_path=fx["rollout"],
        turn_id="turn-2",
        seq=2,
        loopx_state=fx["loopx_state"],
        scorer_argv=fx["scorer_argv"],
    )

    # Simulate VLIW turn-55 tool-schema pruning (apply_patch dropped on resume)
    pruned_tools = [fx["tools_decl"][0]]
    with pytest.raises(ValueError, match="tool_schema_drift_detected"):
        restore_bench_ckpt(
            checkpoint_root=ckpt_dir,
            expected_sha256=packed["checkpoint_sha256"],
            destination=tmp_path.resolve() / "restore-pruned",
            resume_tool_schema=pruned_tools,
        )

    # Direct helper check when checkpoint lacks tool schema stays non-fatal/unverified
    no_fp = assert_resume_tool_schema_match(None, pruned_tools)
    assert no_fp["checked"] is False
    assert no_fp["matched"] is None


def test_saturated_checkpoint_marks_paired_ineligible_and_rejects_active_gt_wall(tmp_path: Path) -> None:
    fx = _build_fixture(tmp_path, score_value=2154.0, include_rollout_tools=False)
    ckpt_dir = tmp_path.resolve() / "sealed-grid-saturated"
    packed = pack_bench_ckpt(
        destination=ckpt_dir,
        task_id="grid_saturated_50_50",
        stage="deep",
        workspace=fx["workspace"],
        external_state=fx["external_state"],
        rollout_path=fx["rollout"],
        turn_id="turn-2",
        seq=2,
        loopx_state=fx["loopx_state"],
        scorer_argv=fx["scorer_argv"],
        max_possible_score=2154.0,
        score_polarity="higher_is_better",
    )
    assert packed["paired_eligible"] is False
    assert packed["paired_ineligible_reason"] == "score_already_saturated"
    assert packed["active_compute_seconds"] is None
    assert packed["tool_schema_sha256"] is None

    # Active compute > elapsed wall seconds must fail closed
    with pytest.raises(ValueError, match="active_compute_seconds cannot exceed elapsed_wall_seconds"):
        pack_bench_ckpt(
            destination=tmp_path.resolve() / "bad-clock",
            task_id="bad_clock",
            stage="early",
            workspace=fx["workspace"],
            external_state=fx["external_state"],
            rollout_path=fx["rollout"],
            turn_id="turn-2",
            seq=2,
            loopx_state=fx["loopx_state"],
            scorer_argv=fx["scorer_argv"],
            elapsed_wall_seconds=100.0,
            active_compute_seconds=200.0,
        )


def test_frozen_judge_digest_is_relocation_invariant_and_detects_one_byte_mutation(tmp_path: Path) -> None:
    fx = _build_fixture(tmp_path, score_value=1141.0)
    ws_a = fx["workspace"]
    ext_a = fx["external_state"]
    tpl = ["@PYTHON", "@EXTERNAL_STATE/judge.py", "@WORKSPACE"]
    d1 = compute_frozen_judge_digest(
        scorer_template_argv=tpl,
        scorer_argv=[sys.executable, str(ext_a / "judge.py"), str(ws_a)],
        workspace=ws_a,
        external_state=ext_a,
    )

    # Relocate to a completely different directory -> digest MUST be identical
    ws_b = tmp_path.resolve() / "relocated-ws"
    ext_b = tmp_path.resolve() / "relocated-ext"
    ws_b.mkdir()
    ext_b.mkdir()
    (ws_b / "kernel.py").write_text((ws_a / "kernel.py").read_text(encoding="utf-8"), encoding="utf-8")
    (ext_b / "judge.py").write_text((ext_a / "judge.py").read_text(encoding="utf-8"), encoding="utf-8")
    d2 = compute_frozen_judge_digest(
        scorer_template_argv=tpl,
        scorer_argv=[sys.executable, str(ext_b / "judge.py"), str(ws_b)],
        workspace=ws_b,
        external_state=ext_b,
    )
    assert d1 == d2

    # Mutate judge.py by 1 comment -> digest MUST change
    (ext_b / "judge.py").write_text(
        (ext_b / "judge.py").read_text(encoding="utf-8") + "# drift\n", encoding="utf-8"
    )
    d3 = compute_frozen_judge_digest(
        scorer_template_argv=tpl,
        scorer_argv=[sys.executable, str(ext_b / "judge.py"), str(ws_b)],
        workspace=ws_b,
        external_state=ext_b,
    )
    assert d3 != d1


def test_extract_tool_schema_fingerprint_prefers_latest_event_and_explicit_override() -> None:
    events = [
        {"seq": 1, "turn_id": "t1", "payload": {"tools": [{"name": "a"}]}},
        {"seq": 2, "turn_id": "t2", "payload": {"tools": [{"name": "a"}, {"name": "b"}]}},
    ]
    fp_prefix = extract_tool_schema_fingerprint(events)
    assert fp_prefix["source"] == "rollout_prefix"
    assert fp_prefix["tool_names"] == ["a", "b"]
    assert fp_prefix["tool_count"] == 2

    fp_explicit = extract_tool_schema_fingerprint(events, explicit_tool_schema=[{"name": "c"}])
    assert fp_explicit["source"] == "explicit"
    assert fp_explicit["tool_names"] == ["c"]
    assert fp_explicit["tool_schema_sha256"] != fp_prefix["tool_schema_sha256"]

    # Latest event omitting `tools` continues falling back to the earlier declaration.
    events_omitted = [
        {"seq": 1, "turn_id": "t1", "payload": {"tools": [{"name": "a"}, {"name": "b"}]}},
        {"seq": 2, "turn_id": "t2", "type": "turn_context", "payload": {"effort": "high"}},
    ]
    fp_omitted = extract_tool_schema_fingerprint(events_omitted)
    assert fp_omitted["present"] is True
    assert fp_omitted["tool_names"] == ["a", "b"]
    assert fp_omitted["tool_schema_sha256"] == fp_prefix["tool_schema_sha256"]

    # Latest turn_context explicitly clearing tools to [] MUST stop search and seal empty set.
    events_cleared = [
        {"seq": 1, "turn_id": "t1", "payload": {"tools": [{"name": "a"}, {"name": "b"}]}},
        {"seq": 2, "turn_id": "t2", "type": "turn_context", "payload": {"tools": []}},
    ]
    fp_cleared = extract_tool_schema_fingerprint(events_cleared)
    fp_explicit_empty = extract_tool_schema_fingerprint(events, explicit_tool_schema=[])
    fp_empty_dict = extract_tool_schema_fingerprint(
        [
            {"seq": 1, "turn_id": "t1", "payload": {"tools": [{"name": "a"}]}},
            {"seq": 2, "turn_id": "t2", "type": "turn_context", "payload": {"tools": {}}},
        ]
    )
    assert fp_cleared["present"] is True
    assert fp_cleared["source"] == "rollout_prefix"
    assert fp_cleared["tool_names"] == []
    assert fp_cleared["tool_count"] == 0
    assert fp_cleared["tool_schema_sha256"] == fp_explicit_empty["tool_schema_sha256"]
    assert fp_empty_dict["tool_schema_sha256"] == fp_explicit_empty["tool_schema_sha256"]
    assert fp_cleared["tool_schema_sha256"] != fp_prefix["tool_schema_sha256"]


def test_pack_verify_qualify_honors_explicit_empty_tool_list_in_latest_turn_context(
    tmp_path: Path,
) -> None:
    fx = _build_fixture(tmp_path, score_value=1112.0, include_rollout_tools=True)
    # Overwrite second rollout event with a turn_context explicitly clearing payload.tools = [].
    cleared_events = [
        {
            "seq": 1,
            "turn_id": "turn-1",
            "type": "session_meta",
            "payload": {"tools": fx["tools_decl"]},
        },
        {
            "seq": 2,
            "turn_id": "turn-2",
            "type": "turn_context",
            "payload": {"tools": []},
        },
    ]
    fx["rollout"].write_text(
        "\n".join(json.dumps(ev) for ev in cleared_events) + "\n",
        encoding="utf-8",
    )
    ckpt_dir = tmp_path.resolve() / "cleared-tools-ckpt"
    packed = pack_bench_ckpt(
        destination=ckpt_dir,
        task_id="vliw_cleared_tools",
        stage="mid",
        workspace=fx["workspace"],
        external_state=fx["external_state"],
        rollout_path=fx["rollout"],
        turn_id="turn-2",
        seq=2,
        loopx_state=fx["loopx_state"],
        scorer_argv=fx["scorer_argv"],
    )
    assert packed["tool_names"] == []
    assert packed["tool_schema_sha256"] is not None

    verified = verify_bench_ckpt(ckpt_dir, expected_sha256=packed["checkpoint_sha256"])
    assert verified["tool_names"] == []
    assert verified["tool_schema_sha256"] == packed["tool_schema_sha256"]

    # Empty resume tool set MUST qualify; stale 2-tool set MUST fail with tool_schema_drift_detected.
    qual_empty = qualify_local_bench_ckpt(
        checkpoint_root=ckpt_dir,
        expected_sha256=packed["checkpoint_sha256"],
        output_dir=tmp_path.resolve() / "qual-empty",
        resume_tool_schema=[],
    )
    assert qual_empty["passed"] is True
    assert qual_empty["tool_schema_verified"] is True

    with pytest.raises(ValueError, match="tool_schema_drift_detected"):
        qualify_local_bench_ckpt(
            checkpoint_root=ckpt_dir,
            expected_sha256=packed["checkpoint_sha256"],
            output_dir=tmp_path.resolve() / "qual-stale",
            resume_tool_schema=fx["tools_decl"],
        )


def test_cli_pack_verify_qualify_roundtrip_with_new_flags(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from benchmark.runtime.bench_ckpt import main

    fx = _build_fixture(tmp_path, score_value=1108.0, include_rollout_tools=False)
    ckpt_dir = tmp_path.resolve() / "cli-sealed"
    rc = main(
        [
            "pack",
            "--destination",
            str(ckpt_dir),
            "--task-id",
            "vliw_cli_test",
            "--stage",
            "mid",
            "--workspace",
            str(fx["workspace"]),
            "--external-state",
            str(fx["external_state"]),
            "--rollout-path",
            str(fx["rollout"]),
            "--turn-id",
            "turn-2",
            "--seq",
            "2",
            "--loopx-state",
            str(fx["loopx_state"]),
            "--scorer-argv-json",
            json.dumps(fx["scorer_argv"]),
            "--elapsed-wall-seconds",
            "10000",
            "--active-compute-seconds",
            "8500",
            "--max-possible-score",
            "950",
            "--score-polarity",
            "lower_is_better",
            "--tool-schema-json",
            json.dumps(fx["tools_decl"]),
        ]
    )
    assert rc == 0
    packed = json.loads(capsys.readouterr().out)
    assert packed["paired_eligible"] is True
    assert packed["score_polarity"] == "lower_is_better"
    assert packed["active_compute_seconds"] == pytest.approx(8500.0)
    assert packed["tool_schema_sha256"] is not None
    assert packed["frozen_judge_digest"] is not None

    verified_cli = verify_bench_ckpt(ckpt_dir, expected_sha256=packed["checkpoint_sha256"])
    assert verified_cli["score_polarity"] == "lower_is_better"

    rc_q = main(
        [
            "qualify",
            "--root",
            str(ckpt_dir),
            "--expected-sha256",
            packed["checkpoint_sha256"],
            "--output",
            str(tmp_path.resolve() / "cli-qual"),
            "--resume-tool-schema-json",
            json.dumps(fx["tools_decl"]),
        ]
    )
    assert rc_q == 0
    qual = json.loads(capsys.readouterr().out)
    assert qual["passed"] is True
    assert qual["score_polarity"] == "lower_is_better"
    assert qual["tool_schema_verified"] is True
    assert qual["frozen_judge_verified"] is True

    # Invalid score_polarity must fail closed at pack time (and verify_bench_ckpt guards it too).
    with pytest.raises(ValueError, match="score_polarity must be one of"):
        pack_bench_ckpt(
            destination=tmp_path.resolve() / "bad-polarity",
            task_id="vliw_cli_test",
            stage="mid",
            workspace=fx["workspace"],
            external_state=fx["external_state"],
            rollout_path=fx["rollout"],
            turn_id="turn-2",
            seq=2,
            loopx_state=fx["loopx_state"],
            scorer_argv=fx["scorer_argv"],
            score_polarity="sideways",
        )


def test_frozen_judge_digest_hashes_key_value_config_file_arguments(tmp_path: Path) -> None:
    fx = _build_fixture(tmp_path, score_value=1.0)
    ws = fx["workspace"]
    ext = fx["external_state"]
    points_file = ext / "points.txt"
    points_file.write_text("1\n", encoding="utf-8")

    cfg_scorer = ext / "score_with_points.py"
    cfg_scorer.write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "p_path = next((a.split('=', 1)[1] for a in args if a.startswith('--points=')), args[0])\n"
        "val = float(Path(p_path).read_text(encoding='utf-8').strip())\n"
        "print(json.dumps({'score': val, 'passed': True}))\n",
        encoding="utf-8",
    )

    kv_argv = [sys.executable, str(cfg_scorer), f"--points={points_file}"]
    pos_argv = [sys.executable, str(cfg_scorer), str(points_file)]

    # 1. Pack with points=1 under both `--points=<path>` and standalone `<path>`.
    pack_kv_1 = pack_bench_ckpt(
        destination=tmp_path.resolve() / "kv-1",
        task_id="kv_judge_test",
        stage="mid",
        workspace=ws,
        external_state=ext,
        rollout_path=fx["rollout"],
        turn_id="turn-2",
        seq=2,
        loopx_state=fx["loopx_state"],
        scorer_argv=kv_argv,
    )
    pack_pos_1 = pack_bench_ckpt(
        destination=tmp_path.resolve() / "pos-1",
        task_id="kv_judge_test",
        stage="mid",
        workspace=ws,
        external_state=ext,
        rollout_path=fx["rollout"],
        turn_id="turn-2",
        seq=2,
        loopx_state=fx["loopx_state"],
        scorer_argv=pos_argv,
    )

    # Relocating the exact same files to another directory MUST preserve the key=value digest.
    ext_reloc = tmp_path.resolve() / "reloc-ext"
    ws_reloc = tmp_path.resolve() / "reloc-ws"
    ext_reloc.mkdir()
    ws_reloc.mkdir()
    (ws_reloc / "kernel.py").write_text((ws / "kernel.py").read_text(encoding="utf-8"), encoding="utf-8")
    (ext_reloc / "score_with_points.py").write_text(cfg_scorer.read_text(encoding="utf-8"), encoding="utf-8")
    (ext_reloc / "points.txt").write_text("1\n", encoding="utf-8")
    pack_kv_reloc = pack_bench_ckpt(
        destination=tmp_path.resolve() / "kv-reloc",
        task_id="kv_judge_test",
        stage="mid",
        workspace=ws_reloc,
        external_state=ext_reloc,
        rollout_path=fx["rollout"],
        turn_id="turn-2",
        seq=2,
        loopx_state=fx["loopx_state"],
        scorer_argv=[sys.executable, str(ext_reloc / "score_with_points.py"), f"--points={ext_reloc / 'points.txt'}"],
    )
    assert pack_kv_reloc["frozen_judge_digest"] == pack_kv_1["frozen_judge_digest"]

    # 2. Mutating 1 byte in points.txt (1 -> 2) MUST change frozen_judge_digest under BOTH argument forms.
    points_file.write_text("2\n", encoding="utf-8")
    pack_kv_2 = pack_bench_ckpt(
        destination=tmp_path.resolve() / "kv-2",
        task_id="kv_judge_test",
        stage="mid",
        workspace=ws,
        external_state=ext,
        rollout_path=fx["rollout"],
        turn_id="turn-2",
        seq=2,
        loopx_state=fx["loopx_state"],
        scorer_argv=kv_argv,
    )
    pack_pos_2 = pack_bench_ckpt(
        destination=tmp_path.resolve() / "pos-2",
        task_id="kv_judge_test",
        stage="mid",
        workspace=ws,
        external_state=ext,
        rollout_path=fx["rollout"],
        turn_id="turn-2",
        seq=2,
        loopx_state=fx["loopx_state"],
        scorer_argv=pos_argv,
    )
    assert pack_kv_1["score"] == pytest.approx(1.0)
    assert pack_kv_2["score"] == pytest.approx(2.0)
    assert pack_kv_2["frozen_judge_digest"] != pack_kv_1["frozen_judge_digest"]
    assert pack_pos_2["frozen_judge_digest"] != pack_pos_1["frozen_judge_digest"]


def test_frozen_judge_digest_hashes_direct_executable_script_in_argv0(tmp_path: Path) -> None:
    fx = _build_fixture(tmp_path, score_value=1.0)
    ws = fx["workspace"]
    ext = fx["external_state"]
    direct_judge = ext / "direct_judge.py"
    script_v1 = (
        f"#!{sys.executable}\n"
        "import json\n"
        "print(json.dumps({'score': 1.0, 'passed': True}))\n"
    )
    direct_judge.write_text(script_v1, encoding="utf-8")
    direct_judge.chmod(0o755)

    pack_1 = pack_bench_ckpt(
        destination=tmp_path.resolve() / "argv0-1",
        task_id="argv0_judge_test",
        stage="mid",
        workspace=ws,
        external_state=ext,
        rollout_path=fx["rollout"],
        turn_id="turn-2",
        seq=2,
        loopx_state=fx["loopx_state"],
        scorer_argv=[str(direct_judge)],
    )
    assert pack_1["score"] == pytest.approx(1.0)

    # Relocating the identical executable judge script to another directory MUST keep the digest invariant.
    ws_reloc = tmp_path.resolve() / "argv0-reloc-ws"
    ext_reloc = tmp_path.resolve() / "argv0-reloc-ext"
    ws_reloc.mkdir()
    ext_reloc.mkdir()
    (ws_reloc / "kernel.py").write_text((ws / "kernel.py").read_text(encoding="utf-8"), encoding="utf-8")
    reloc_judge = ext_reloc / "direct_judge.py"
    reloc_judge.write_text(script_v1, encoding="utf-8")
    reloc_judge.chmod(0o755)
    pack_reloc = pack_bench_ckpt(
        destination=tmp_path.resolve() / "argv0-reloc",
        task_id="argv0_judge_test",
        stage="mid",
        workspace=ws_reloc,
        external_state=ext_reloc,
        rollout_path=fx["rollout"],
        turn_id="turn-2",
        seq=2,
        loopx_state=fx["loopx_state"],
        scorer_argv=[str(reloc_judge)],
    )
    assert pack_reloc["frozen_judge_digest"] == pack_1["frozen_judge_digest"]

    # Mutating the executable judge script at scorer_argv[0] (1.0 -> 2.0) MUST change frozen_judge_digest.
    script_v2 = (
        f"#!{sys.executable}\n"
        "import json\n"
        "print(json.dumps({'score': 2.0, 'passed': True}))\n"
    )
    direct_judge.write_text(script_v2, encoding="utf-8")
    direct_judge.chmod(0o755)
    pack_2 = pack_bench_ckpt(
        destination=tmp_path.resolve() / "argv0-2",
        task_id="argv0_judge_test",
        stage="mid",
        workspace=ws,
        external_state=ext,
        rollout_path=fx["rollout"],
        turn_id="turn-2",
        seq=2,
        loopx_state=fx["loopx_state"],
        scorer_argv=[str(direct_judge)],
    )
    assert pack_2["score"] == pytest.approx(2.0)
    assert pack_2["frozen_judge_digest"] != pack_1["frozen_judge_digest"]


def test_frozen_judge_digest_ignores_cwd_shadow_file_for_relative_scorer_argument(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fx = _build_fixture(tmp_path, score_value=1.0)
    pack_cwd = tmp_path.resolve() / "pack_cwd"
    verify_cwd = tmp_path.resolve() / "verify_cwd"
    pack_cwd.mkdir()
    verify_cwd.mkdir()
    # Ordinary non-path scorer arg "default" does not exist in workspace or external_state,
    # while a colliding regular file named "default" exists only in the caller's pack CWD.
    (pack_cwd / "default").write_text("unrelated caller cwd file\n", encoding="utf-8")

    scorer_argv = [*fx["scorer_argv"], "default"]
    checkpoint = tmp_path.resolve() / "bundle_cwd_invariant"

    monkeypatch.chdir(pack_cwd)
    sealed = pack_bench_ckpt(
        destination=checkpoint,
        task_id="cwd_invariant_judge_test",
        stage="mid",
        workspace=fx["workspace"],
        external_state=fx["external_state"],
        rollout_path=fx["rollout"],
        turn_id="turn-2",
        seq=2,
        loopx_state=fx["loopx_state"],
        scorer_argv=scorer_argv,
    )

    # Verifying from a completely empty working directory MUST NOT hit frozen_judge_drift_detected.
    monkeypatch.chdir(verify_cwd)
    verified = verify_bench_ckpt(checkpoint)
    assert verified["ok"] is True
    assert verified["frozen_judge_digest"] == sealed["frozen_judge_digest"]
    qual = qualify_local_bench_ckpt(
        checkpoint_root=checkpoint,
        expected_sha256=sealed["checkpoint_sha256"],
        output_dir=tmp_path.resolve() / "qual_cwd",
    )
    assert qual["passed"] is True
    assert qual["frozen_judge_verified"] is True
    assert qual["frozen_judge_digest"] == sealed["frozen_judge_digest"]


def test_pack_rejects_invalid_wall_time_and_effective_turns(tmp_path: Path) -> None:
    fx = _build_fixture(tmp_path, score_value=1.0)
    for bad_wall in (float("nan"), float("inf"), -1.0, True):
        with pytest.raises(ValueError, match="elapsed_wall_seconds must be a finite non-negative number"):
            pack_bench_ckpt(
                destination=tmp_path.resolve() / f"bad_wall_{type(bad_wall).__name__}",
                task_id="bad_wall_test",
                stage="mid",
                workspace=fx["workspace"],
                external_state=fx["external_state"],
                rollout_path=fx["rollout"],
                turn_id="turn-2",
                seq=2,
                loopx_state=fx["loopx_state"],
                scorer_argv=fx["scorer_argv"],
                elapsed_wall_seconds=bad_wall,  # type: ignore[arg-type]
                active_compute_seconds=5.0,
            )

    for bad_turns in (-1, True, 1.5):
        with pytest.raises(ValueError, match="effective_turns must be a non-negative integer"):
            pack_bench_ckpt(
                destination=tmp_path.resolve() / f"bad_turns_{type(bad_turns).__name__}",
                task_id="bad_turns_test",
                stage="mid",
                workspace=fx["workspace"],
                external_state=fx["external_state"],
                rollout_path=fx["rollout"],
                turn_id="turn-2",
                seq=2,
                loopx_state=fx["loopx_state"],
                scorer_argv=fx["scorer_argv"],
                effective_turns=bad_turns,  # type: ignore[arg-type]
            )


def test_verify_fails_closed_on_non_bool_or_contradictory_paired_eligibility(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import benchmark.runtime.bench_ckpt as bench_ckpt_mod

    fx = _build_fixture(tmp_path, score_value=1.0)
    checkpoint = tmp_path.resolve() / "elig_tamper_ckpt"
    sealed = pack_bench_ckpt(
        destination=checkpoint,
        task_id="elig_tamper_test",
        stage="mid",
        workspace=fx["workspace"],
        external_state=fx["external_state"],
        rollout_path=fx["rollout"],
        turn_id="turn-2",
        seq=2,
        loopx_state=fx["loopx_state"],
        scorer_argv=fx["scorer_argv"],
    )
    manifest_path = checkpoint / "checkpoint.json"
    orig_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    # Bypass TS sha256 check to exercise verify_bench_ckpt's semantic paired_eligibility guard directly.
    monkeypatch.setattr(
        bench_ckpt_mod,
        "effect_runtime_result",
        lambda *_args, **_kwargs: {"integrity_verified": True},
    )

    # 1. String "false" MUST NOT coerce via bool("false") -> True.
    bad_str = json.loads(json.dumps(orig_manifest))
    bad_str["point_metadata"]["paired_eligibility"]["paired_eligible"] = "false"
    manifest_path.write_text(json.dumps(bad_str), encoding="utf-8")
    with pytest.raises(ValueError, match="paired_eligibility.paired_eligible"):
        verify_bench_ckpt(checkpoint, expected_sha256=sealed["checkpoint_sha256"])

    # 2. Contradictory paired_eligible=True with paired_ineligible_reason set MUST fail closed.
    bad_contra = json.loads(json.dumps(orig_manifest))
    bad_contra["point_metadata"]["paired_eligibility"]["paired_eligible"] = True
    bad_contra["point_metadata"]["paired_eligibility"]["paired_ineligible_reason"] = "score_already_saturated"
    manifest_path.write_text(json.dumps(bad_contra), encoding="utf-8")
    with pytest.raises(ValueError, match="Contradictory paired_eligibility"):
        verify_bench_ckpt(checkpoint, expected_sha256=sealed["checkpoint_sha256"])
