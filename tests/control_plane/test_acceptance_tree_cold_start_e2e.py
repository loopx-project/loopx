from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any

import pytest

from loopx.control_plane.coordination.legacy_writer_fence import legacy_coordination_writer_fence_path
from loopx.control_plane.coordination.runtime_shadow import (  # type: ignore[attr-defined]
    build_todo_runtime_shadow_projection,
)
from loopx.control_plane.goals.acceptance_observation import build_goal_acceptance_observation
from loopx.control_plane.todos.active_state_todo_parser import parse_todo_source
from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_authority,
    isolate_sqlite_runtime,
)


def _run_cli(repo: Path, home: Path, *args: str, env_extra: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
    py_dir = str(Path(sys.executable).resolve().parent)
    base_path = os.environ.get("PATH", "")
    env = {**os.environ, "HOME": str(home), "PATH": f"{py_dir}{os.pathsep}{base_path}" if base_path else py_dir, **(env_extra or {})}
    proc = subprocess.run([sys.executable, "-m", "loopx.cli", "--format", "json", *args], cwd=repo, env=env, capture_output=True, text=True, check=False)
    assert proc.stdout.strip(), f"CLI empty stdout (rc={proc.returncode}): {proc.stderr}"
    return proc.returncode, json.loads(proc.stdout)


def _build_draft_via_ts(repo: Path, *, target_p95_ms: int = 150) -> dict[str, Any]:
    node_bin = shutil.which("node")
    assert node_bin, "Node.js is required to execute acceptance-tree-draft.ts"
    mod = repo / "apps/workbench/packages/daemon/src/adapters/loopx/acceptance-tree-draft.ts"
    script = (
        f"import {{buildRetrievalLatencyGuardrailDraft, validateAcceptanceTreeDraft}} from {json.dumps(mod.as_uri())};"
        f"const r = validateAcceptanceTreeDraft(buildRetrievalLatencyGuardrailDraft({{"
        f"targetP95Ms: {target_p95_ms}, recallCheckArgv: ['python3', 'bench/check_recall.py'],"
        f"p95MeasureArgv: ['python3', 'bench/measure_p95.py'], timeoutSeconds: 60}}));"
        f"if (!r.ok) {{ process.stderr.write(JSON.stringify(r.issues)); process.exit(2); }}"
        f"process.stdout.write(JSON.stringify(r.document));"
    )
    proc = subprocess.run([node_bin, "--no-warnings", "--experimental-strip-types", "--input-type=module", "-e", script], cwd=repo, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"TS draft builder failed: {proc.stderr}"
    parsed = json.loads(proc.stdout)
    assert isinstance(parsed, dict)
    return parsed


def _write_retrieval_benchmark(project: Path) -> int:
    bench = project / "bench"
    bench.mkdir(parents=True, exist_ok=True)
    vocab = [f"term{i:03d}" for i in range(180)]
    docs: list[dict[str, Any]] = []
    inverted: dict[str, set[int]] = {}
    for doc_id in range(800):
        toks = [vocab[(doc_id * 7 + k * 13) % 120] for k in range(12)] + [f"rare{(doc_id + k * 37) % 150:03d}" for k in range(4)]
        docs.append({"id": doc_id, "text": " ".join(toks)})
        for tok in set(toks):
            inverted.setdefault(tok, set()).add(doc_id)
    queries: list[dict[str, Any]] = []
    for q_idx in range(8):
        qt = [vocab[(q_idx * 5) % 120], f"rare{(q_idx * 7) % 150:03d}"]
        exp = sorted(inverted.get(qt[0], set()) & inverted.get(qt[1], set()))
        if not exp:
            qt, exp = [vocab[(q_idx * 5) % 120]], sorted(inverted.get(vocab[(q_idx * 5) % 120], set()))
        queries.append({"tokens": qt, "expected_ids": exp})
    (bench / "corpus.json").write_text(json.dumps(docs), encoding="utf-8")
    (bench / "queries.json").write_text(json.dumps(queries), encoding="utf-8")
    t0 = time.perf_counter()
    _ = [d["id"] for d in docs if all(tok in str(d["text"]).split() for tok in queries[0]["tokens"])]
    passes = max(2, min(800, int(190.0 / max((time.perf_counter() - t0) * 1000.0, 0.2)) + 1))

    preamble = "import json, sys, time\nfrom pathlib import Path\nsys.path.insert(0, str(Path(__file__).resolve().parent))\nfrom retriever import load_index, search\nb = Path(__file__).resolve().parent\ndocs, queries = json.loads((b / 'corpus.json').read_text()), json.loads((b / 'queries.json').read_text())\nidx = load_index(docs)\n"
    (bench / "check_recall.py").write_text(preamble + "for q in queries:\n    if set(search(idx, q['tokens'])) != set(q['expected_ids']): raise SystemExit(1)\nprint('recall_ok=1.0')\n", encoding="utf-8")
    (bench / "measure_p95.py").write_text(preamble + "_ = search(idx, queries[0]['tokens'])\nvals = []\nfor q in queries:\n    t = time.perf_counter()\n    _ = search(idx, q['tokens'])\n    vals.append((time.perf_counter() - t) * 1000.0)\nvals.sort()\nprint(json.dumps({'value': round(vals[min(len(vals) - 1, max(0, int(len(vals) * 0.95) - 1))], 3), 'unit': 'ms'}))\n", encoding="utf-8")
    return passes


def _set_retriever_mode(project: Path, mode: str, *, scan_passes: int) -> None:
    if mode in ("baseline_linear", "regression_slow"):
        n = scan_passes if mode == "baseline_linear" else max(scan_passes + 2, int(scan_passes * 1.45))
        body = f"def load_index(docs): return docs\ndef search(idx, toks):\n    h = []\n    for _ in range({n}): h = [d['id'] for d in idx if all(t in d['text'].split() for t in toks)]\n    return h\n"
    elif mode == "cheat_empty":
        body = "def load_index(docs): return docs\ndef search(idx, toks): return []\n"
    else:
        body = "def load_index(docs):\n    p = {}\n    for d in docs:\n        for t in set(d['text'].split()): p.setdefault(t, set()).add(d['id'])\n    return p\ndef search(idx, toks):\n    if not toks: return []\n    sets = sorted((idx.get(t, set()) for t in toks), key=len)\n    res = set(sets[0])\n    for s in sets[1:]: res &= s\n    return sorted(res)\n"
    (project / "bench/retriever.py").write_text(body, encoding="utf-8")


def _next_turn_text(payload: dict[str, Any]) -> str:
    parts, visited = [json.dumps(payload)], set()

    def _collect(obj: Any) -> None:
        if isinstance(obj, dict):
            for key in ("reference_file", "path"):
                val = obj.get(key)
                if isinstance(val, str) and val.endswith(".json") and (p := Path(val)).is_file() and p not in visited:
                    visited.add(p)
                    raw = p.read_text(encoding="utf-8")
                    parts.append(raw)
                    try:
                        _collect(json.loads(raw))
                    except json.JSONDecodeError:
                        pass
            for child in obj.values():
                _collect(child)
        elif isinstance(obj, list):
            for item in obj:
                _collect(item)

    _collect(payload)
    return "\n".join(parts)


@pytest.mark.parametrize("provider", ["sqlite", "file"])
def test_retrieval_p95_cold_start_guardrails_dual_store_and_next_turn_feedback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    repo, home, project = Path(__file__).resolve().parents[2], tmp_path / f"home-{provider}", tmp_path / f"proj-{provider}"
    home.mkdir()
    project.mkdir()
    runtime, registry, goal_id, expected_src = home / ".loopx", project / ".loopx/registry.json", f"retrieval-p95-{provider}", f"{provider}_v0"
    base = ("--registry", str(registry), "--runtime-root", str(runtime))
    wall_start = time.monotonic()

    passes = _write_retrieval_benchmark(project)
    _set_retriever_mode(project, "baseline_linear", scan_passes=passes)
    assert _run_cli(repo, home, *base, "bootstrap", "--project", str(project), "--goal-id", goal_id, "--objective", "Lower retrieval P95 latency to <= 150 ms with zero missed results")[0] == 0

    if provider == "file":
        if (runtime / "authority").exists():
            shutil.rmtree(runtime / "authority")
        if (fence := Path(legacy_coordination_writer_fence_path(runtime_root=runtime, goal_id=goal_id))).exists():
            fence.unlink()
        goal_cfg = json.loads(registry.read_text(encoding="utf-8"))["goals"][0]
        raw_state = Path(str(goal_cfg.get("active_state") or goal_cfg.get("state_path") or ".loopx/ACTIVE_STATE.md"))
        state_path = raw_state if raw_state.is_absolute() else (project / raw_state).resolve()
        if not state_path.exists():
            state_path = next((project / ".loopx").rglob("*.md"), state_path)
        active, archived, _ = parse_todo_source(state_path.read_text(encoding="utf-8"), goal=goal_cfg, state_path=state_path)
        rows = [{"schema_version": "todo_item_v0", **r} for r in [*active["agent"], *active["user"], *archived]]
        initialize_canonical_authority(runtime, goal_id, build_todo_runtime_shadow_projection(goal_id=goal_id, handoff_mode="legacy", leases=[], todos=rows), state_path=state_path, provider="file")

    assert _run_cli(repo, home, *base, "register-agent", "--goal-id", goal_id, "--agent-id", "optimizer", "--execute")[0] == 0
    code, insp0 = _run_cli(repo, home, *base, "goal-acceptance", "inspect", "--goal-id", goal_id)
    assert code == 0 and insp0["source_authority"] == expected_src and str(insp0["provider_revision"]).startswith(f"{provider}:")
    rev = str(insp0["provider_revision"])

    doc_path = tmp_path / f"tree_{provider}.json"
    doc_path.write_text(json.dumps(_build_draft_via_ts(repo, target_p95_ms=150)), encoding="utf-8")
    code, booted = _run_cli(repo, home, *base, "goal-acceptance", "bootstrap-tree", "--goal-id", goal_id, "--document", str(doc_path), "--expected-provider-revision", rev, "--operation-id", f"op-boot-{provider}", "--execute")
    assert code == 0 and booted["source_authority"] == expected_src
    t0 = booted["goal_acceptance_contract"]["acceptance_tree"]
    assert t0["capability_profile"]["first_screen_mode"] == "climbing_curve" and [g["id"] for g in t0["gates"]] == ["gate.recall_zero_loss", "gate.p95_target"]
    assert t0["metrics"][0]["unit"] == "ms" and t0["metrics"][0]["higher_is_better"] is False
    rev = str(booted["provider_revision"])

    def _run_tree(cand: str, op: str, extra: tuple[str, ...] = ()) -> dict[str, Any]:
        rc, out = _run_cli(repo, home, *base, "goal-acceptance", "run-tree", "--goal-id", goal_id, "--agent-id", "optimizer", "--candidate-ref", cand, *extra, "--expected-provider-revision", rev, "--operation-id", f"{op}-{provider}", "--execute")
        assert rc == 0 and out["source_authority"] == expected_src, out
        return out

    base_snap = tmp_path / f"baseline-{provider}"
    shutil.copytree(project / "bench", base_snap / "bench")
    r_base = _run_tree("cand-baseline-linear", "op-base")
    tb = r_base["goal_acceptance_contract"]["acceptance_tree"]
    gb, mb, rev = {g["id"]: g for g in tb["gates"]}, tb["metrics"][0], str(r_base["provider_revision"])
    assert gb["gate.recall_zero_loss"]["verdict"] == "passed" and gb["gate.p95_target"]["verdict"] == "failed"
    paired = mb["runner_strategy"] == "paired_abba"
    if paired and mb["ratchet"]["baseline_value"] is None:
        assert mb["history"][-1]["status"] == "diagnostic_only"
        r_base = _run_tree("cand-baseline-linear", "op-base-abba", ("--baseline-cwd", str(base_snap)))
        mb, rev = r_base["goal_acceptance_contract"]["acceptance_tree"]["metrics"][0], str(r_base["provider_revision"])
    baseline_ms = float(mb["ratchet"]["baseline_value"])
    assert baseline_ms > 150.0 and mb["ratchet"]["best_value"] == baseline_ms and mb["history"][-1]["status"] == "promoted"
    pargs = ("--baseline-cwd", str(base_snap)) if paired else ()

    _set_retriever_mode(project, "cheat_empty", scan_passes=passes)
    r_cheat = _run_tree("cand-cheat-empty", "op-cheat", pargs)
    tc = r_cheat["goal_acceptance_contract"]["acceptance_tree"]
    mc, cheat_pt, rev = tc["metrics"][0], tc["metrics"][0]["history"][-1], str(r_cheat["provider_revision"])
    assert {g["id"]: g for g in tc["gates"]}["gate.recall_zero_loss"]["verdict"] == "failed"
    assert float(cheat_pt["value"]) < 150.0 and cheat_pt["status"] == "diagnostic_only" and cheat_pt["failing_gate_ids"] == ["gate.recall_zero_loss"]
    assert mc["ratchet"]["best_value"] == baseline_ms and tc["turn_guidance"]["kind"] == "blocked_m1_prerequisite"

    code, insp_c = _run_cli(repo, home, *base, "goal-acceptance", "inspect", "--goal-id", goal_id)
    assert code == 0 and insp_c["source_authority"] == expected_src and insp_c["goal_acceptance_contract"]["acceptance_tree"]["turn_guidance"]["kind"] == "blocked_m1_prerequisite"
    obs_c = build_goal_acceptance_observation({"id": goal_id}, {"goal_acceptance_contract": insp_c["goal_acceptance_contract"]})
    assert "prerequisite_gate_failed" in [g.get("reason_code") for g in obs_c.get("acceptance_gaps", [])]
    code, turn_c = _run_cli(repo, home, *base, "quota", "should-run", "--goal-id", goal_id, "--agent-id", "optimizer", env_extra={"LOOPX_CONTEXT_DELIVERY": "off"})
    assert code == 0 and "blocked_m1_prerequisite" in _next_turn_text(turn_c)

    _set_retriever_mode(project, "regression_slow", scan_passes=passes)
    r_reg = _run_tree("cand-regression-slow", "op-reg", pargs)
    mr, rev = r_reg["goal_acceptance_contract"]["acceptance_tree"]["metrics"][0], str(r_reg["provider_revision"])
    assert mr["history"][-1]["status"] == "regressed" and float(mr["history"][-1]["value"]) > baseline_ms and mr["ratchet"]["best_value"] == baseline_ms

    _set_retriever_mode(project, "improved_inverted_index", scan_passes=passes)
    r_imp = _run_tree("pr#12401", "op-imp", pargs)
    ti = r_imp["goal_acceptance_contract"]["acceptance_tree"]
    gi, mi = {g["id"]: g for g in ti["gates"]}, ti["metrics"][0]
    improved_ms = float(mi["ratchet"]["best_value"])
    assert gi["gate.recall_zero_loss"]["verdict"] == "passed" and gi["gate.p95_target"]["verdict"] == "passed"
    assert improved_ms < 150.0 and improved_ms < baseline_ms and mi["ratchet"]["best_candidate_ref"] == "pr#12401" and ti["milestone_status"] == "ratchet_promoted" and "turn_guidance" not in ti

    elapsed_s = round(time.monotonic() - wall_start, 2)
    assert elapsed_s < 600.0
    code, insp_f = _run_cli(repo, home, *base, "goal-acceptance", "inspect", "--goal-id", goal_id)
    assert code == 0 and insp_f["source_authority"] == expected_src and str(insp_f["provider_revision"]).startswith(f"{provider}:")
    tail = insp_f["goal_acceptance_contract"]["acceptance_tree"]["metrics"][0]["history"][-4:]
    assert [p["status"] for p in tail] == ["promoted", "diagnostic_only", "regressed", "promoted"]
    assert [p["candidate_ref"] for p in tail] == ["cand-baseline-linear", "cand-cheat-empty", "cand-regression-slow", "pr#12401"]
    obs_f = build_goal_acceptance_observation({"id": goal_id}, {"goal_acceptance_contract": insp_f["goal_acceptance_contract"]})
    assert "prerequisite_gate_failed" not in [g.get("reason_code") for g in obs_f.get("acceptance_gaps", [])]
    code, turn_f = _run_cli(repo, home, *base, "quota", "should-run", "--goal-id", goal_id, "--agent-id", "optimizer", env_extra={"LOOPX_CONTEXT_DELIVERY": "off"})
    final_turn = _next_turn_text(turn_f)
    assert code == 0 and "blocked_m1_prerequisite" not in final_turn and "ratchet_promoted" in final_turn
    print(f"[cold-start-e2e provider={provider} source={expected_src}] baseline_p95={baseline_ms:.2f}ms cheat_voided={float(cheat_pt['value']):.3f}ms improved_p95={improved_ms:.3f}ms elapsed={elapsed_s:.2f}s")
