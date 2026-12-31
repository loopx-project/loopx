from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


def _run_cli(repo_root: Path, home_dir: Path, *args: str) -> tuple[int, dict[str, object]]:
    env = {**os.environ, "HOME": str(home_dir)}
    proc = subprocess.run(
        [sys.executable, "-m", "loopx.cli", "--format", "json", *args],
        cwd=repo_root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.stdout.strip(), f"CLI emitted empty stdout (rc={proc.returncode}): {proc.stderr}"
    payload = json.loads(proc.stdout)
    return proc.returncode, payload


def _build_signed_attestation(
    *,
    pack_id: str = "loopx-core-deep",
    passed_count: int = 12,
    failed_count: int = 0,
    exit_code: int = 0,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "schema_version": "held_out_verify_tree_attestation_v0",
        "pack_id": pack_id,
        "tier": "L2_private_deep",
        "candidate_core_sha": "a" * 40,
        "pinned_tree_sha": "b" * 40,
        "manifest_sha256": "c" * 64,
        "passed_count": passed_count,
        "failed_count": failed_count,
        "skipped_count": 0,
        "exit_code": exit_code,
        "generated_at": "2026-12-10T08:00:00+00:00",
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    payload["attestation_sha256"] = hashlib.sha256(canonical).hexdigest()
    return payload


def test_goal_acceptance_tree_cli_cold_start_m1_and_asymmetric_evolution(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "proj"
    project.mkdir()
    runtime = home / ".loopx"
    registry = project / ".loopx" / "registry.json"
    goal_id = "cli-tree-e2e"
    base_opts = ("--registry", str(registry), "--runtime-root", str(runtime))

    code, boot = _run_cli(
        repo_root,
        home,
        *base_opts,
        "bootstrap",
        "--project",
        str(project),
        "--goal-id",
        goal_id,
        "--objective",
        "Optimize CLI trajectory retrieval latency <= 15ms",
    )
    assert code == 0, boot
    code, reg = _run_cli(
        repo_root,
        home,
        *base_opts,
        "register-agent",
        "--goal-id",
        goal_id,
        "--agent-id",
        "solver",
        "--execute",
    )
    assert code == 0, reg

    code, inspected = _run_cli(repo_root, home, *base_opts, "goal-acceptance", "inspect", "--goal-id", goal_id)
    assert code == 0, inspected
    rev0 = str(inspected["provider_revision"])

    # 1. Turn-0 deterministic zero-regex cold-start bootstrap-tree by Agent (skeleton only, metrics=[])
    code, tree_boot = _run_cli(
        repo_root,
        home,
        *base_opts,
        "goal-acceptance",
        "bootstrap-tree",
        "--goal-id",
        goal_id,
        "--agent-id",
        "solver",
        "--expected-provider-revision",
        rev0,
        "--operation-id",
        "op-boot-1",
        "--execute",
    )
    assert code == 0, tree_boot
    tree = tree_boot["goal_acceptance_contract"]["acceptance_tree"]  # type: ignore[index]
    assert tree["capability_profile"]["first_screen_mode"] == "compact_gates"
    assert [g["id"] for g in tree["gates"]] == ["gate.correctness_invariants"]
    assert tree["metrics"] == []
    rev1 = str(tree_boot["provider_revision"])

    # 1b. Field-level readable validation error without echoing caller values on malformed evolve-tree document
    bad_evolve_doc = tmp_path / "bad_evolve.json"
    bad_evolve_doc.write_text(
        json.dumps({"gates": [{"id": "secret/caller-value"}], "upsert_metrics": "not-an-array"}),
        encoding="utf-8",
    )
    code, bad_evolve = _run_cli(
        repo_root,
        home,
        *base_opts,
        "goal-acceptance",
        "evolve-tree",
        "--goal-id",
        goal_id,
        "--agent-id",
        "solver",
        "--document",
        str(bad_evolve_doc),
        "--expected-provider-revision",
        rev1,
        "--operation-id",
        "op-bad-evolve",
        "--execute",
    )
    assert code == 1, bad_evolve
    assert bad_evolve["error"] == "goal_acceptance_invalid_request"
    assert "allowed fields: append_gates, update_gates" in str(bad_evolve.get("error_detail"))
    assert "secret/caller-value" not in json.dumps(bad_evolve)

    # 2. Turn-0 structured finalization + rightward monotonic tightening by Agent commits automatically
    metric_id = "metric.latency"
    tighten_doc = tmp_path / "tighten.json"
    tighten_doc.write_text(
        json.dumps(
            {
                "append_gates": [
                    {
                        "id": "gate.target_threshold",
                        "title": "Latency <= 15ms",
                        "threshold": {"operator": "<=", "value": 15, "unit": "ms"},
                    },
                    {
                        "id": "gate.l2_private",
                        "title": "Mounted private L2 pack passes",
                        "external_pack_id": "loopx-core-deep",
                    },
                ],
                "upsert_metrics": [
                    {
                        "id": metric_id,
                        "title": "End-to-end latency",
                        "metric": "latency_ms",
                        "unit": "ms",
                        "higher_is_better": False,
                        "primary": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    code, tightened = _run_cli(
        repo_root,
        home,
        *base_opts,
        "goal-acceptance",
        "evolve-tree",
        "--goal-id",
        goal_id,
        "--agent-id",
        "solver",
        "--document",
        str(tighten_doc),
        "--expected-provider-revision",
        rev1,
        "--operation-id",
        "op-tighten-1",
        "--execute",
    )
    assert code == 0, tightened
    assert tightened["tree_evolution_status"] == "applied"
    rev2 = str(tightened["provider_revision"])

    # 3. M1 invariant: failed L2 attestation degrades MetricNode reading to diagnostic_only
    eval_fail_doc = tmp_path / "eval_fail.json"
    eval_fail_doc.write_text(
        json.dumps(
            {
                "gate_results": [
                    {"gate_id": "gate.correctness_invariants", "passed": True},
                    {"gate_id": "gate.target_threshold", "passed": True, "observed_value": 9.5},
                ],
                "external_attestations": [_build_signed_attestation(failed_count=1, exit_code=1)],
                "metric_readings": [
                    {"metric_id": metric_id, "value": 9.5, "candidate_ref": "cand-unsafe"}
                ],
            }
        ),
        encoding="utf-8",
    )
    code, eval_fail = _run_cli(
        repo_root,
        home,
        *base_opts,
        "goal-acceptance",
        "evaluate-tree",
        "--goal-id",
        goal_id,
        "--agent-id",
        "solver",
        "--document",
        str(eval_fail_doc),
        "--expected-provider-revision",
        rev2,
        "--operation-id",
        "op-eval-fail",
        "--execute",
    )
    assert code == 0, eval_fail
    m_after_fail = eval_fail["goal_acceptance_contract"]["acceptance_tree"]["metrics"][0]  # type: ignore[index]
    assert m_after_fail["history"][-1]["status"] == "diagnostic_only"
    assert m_after_fail["ratchet"]["best_value"] is None
    rev3 = str(eval_fail["provider_revision"])

    # 4. Leftward relaxation by Agent triggers Owner Gate; Owner rejects cleanly
    relax_doc = tmp_path / "relax.json"
    relax_doc.write_text(
        json.dumps({"remove_gate_ids": ["gate.l2_private"], "reason": "Try dropping L2 gate"}),
        encoding="utf-8",
    )
    code, held = _run_cli(
        repo_root,
        home,
        *base_opts,
        "goal-acceptance",
        "evolve-tree",
        "--goal-id",
        goal_id,
        "--agent-id",
        "solver",
        "--document",
        str(relax_doc),
        "--expected-provider-revision",
        rev3,
        "--operation-id",
        "op-relax-1",
        "--execute",
    )
    assert code == 0, held
    assert held["tree_evolution_status"] == "owner_gate_required"
    assert held["goal_acceptance_contract"]["acceptance_tree"]["pending_owner_gate"] is not None  # type: ignore[index]
    rev4 = str(held["provider_revision"])

    resolve_doc = tmp_path / "resolve.json"
    resolve_doc.write_text(json.dumps({"decision": "reject"}), encoding="utf-8")
    code, resolved = _run_cli(
        repo_root,
        home,
        *base_opts,
        "goal-acceptance",
        "resolve-tree-gate",
        "--goal-id",
        goal_id,
        "--document",
        str(resolve_doc),
        "--expected-provider-revision",
        rev4,
        "--operation-id",
        "op-resolve-1",
        "--execute",
    )
    assert code == 0, resolved
    assert resolved["goal_acceptance_contract"]["acceptance_tree"]["pending_owner_gate"] is None  # type: ignore[index]
    rev5 = str(resolved["provider_revision"])

    # 5. Candidate A passes all gates -> promotes to 12.0; Candidate B submitting 10.0 without its own gate results stays diagnostic_only
    eval_cand_a = tmp_path / "eval_cand_a.json"
    eval_cand_a.write_text(
        json.dumps(
            {
                "gate_results": [
                    {"gate_id": "gate.correctness_invariants", "passed": True},
                    {"gate_id": "gate.target_threshold", "passed": True, "observed_value": 12.0},
                ],
                "external_attestations": [_build_signed_attestation(failed_count=0, exit_code=0)],
                "metric_readings": [
                    {"metric_id": metric_id, "value": 12.0, "candidate_ref": "cand-A"}
                ],
            }
        ),
        encoding="utf-8",
    )
    code, res_a = _run_cli(
        repo_root,
        home,
        *base_opts,
        "goal-acceptance",
        "evaluate-tree",
        "--goal-id",
        goal_id,
        "--agent-id",
        "solver",
        "--document",
        str(eval_cand_a),
        "--expected-provider-revision",
        rev5,
        "--operation-id",
        "op-eval-cand-a",
        "--execute",
    )
    assert code == 0, res_a
    m_a = res_a["goal_acceptance_contract"]["acceptance_tree"]["metrics"][0]  # type: ignore[index]
    assert m_a["ratchet"]["best_value"] == 12.0
    assert m_a["ratchet"]["best_candidate_ref"] == "cand-A"
    rev6 = str(res_a["provider_revision"])

    eval_cand_b_unverified = tmp_path / "eval_cand_b_unverified.json"
    eval_cand_b_unverified.write_text(
        json.dumps(
            {
                "metric_readings": [
                    {"metric_id": metric_id, "value": 10.0, "candidate_ref": "cand-B"}
                ],
            }
        ),
        encoding="utf-8",
    )
    code, res_b = _run_cli(
        repo_root,
        home,
        *base_opts,
        "goal-acceptance",
        "evaluate-tree",
        "--goal-id",
        goal_id,
        "--agent-id",
        "solver",
        "--document",
        str(eval_cand_b_unverified),
        "--expected-provider-revision",
        rev6,
        "--operation-id",
        "op-eval-cand-b-unverified",
        "--execute",
    )
    assert code == 0, res_b
    m_b = res_b["goal_acceptance_contract"]["acceptance_tree"]["metrics"][0]  # type: ignore[index]
    assert m_b["history"][-1]["status"] == "diagnostic_only"
    assert m_b["ratchet"]["best_value"] == 12.0
    assert m_b["ratchet"]["best_candidate_ref"] == "cand-A"
    rev7 = str(res_b["provider_revision"])

    # 6. Prior-basis gate failure -> evolve-tree tightening -> zero-eval inspect -> true new-basis failure -> first new-basis promotion
    prior_fail_doc = tmp_path / "prior_fail.json"
    prior_fail_doc.write_text(
        json.dumps(
            {
                "candidate_ref": "cand-old-fail",
                "gate_results": [
                    {
                        "gate_id": "gate.correctness_invariants",
                        "passed": False,
                        "counterexample_ref": "old_basis_regression",
                    },
                    {"gate_id": "gate.target_threshold", "passed": True, "observed_value": 8.5},
                ],
                "metric_readings": [
                    {"metric_id": metric_id, "value": 8.5, "candidate_ref": "cand-old-fail"},
                ],
            }
        ),
        encoding="utf-8",
    )
    code, res_prior_fail = _run_cli(
        repo_root, home, *base_opts, "goal-acceptance", "evaluate-tree",
        "--goal-id", goal_id, "--agent-id", "solver", "--document", str(prior_fail_doc),
        "--expected-provider-revision", rev7, "--operation-id", "op-eval-prior-fail", "--execute",
    )
    assert code == 0, res_prior_fail
    tree_prior_fail = res_prior_fail["goal_acceptance_contract"]["acceptance_tree"]  # type: ignore[index]
    assert tree_prior_fail["milestone_status"] == "blocked_m1_prerequisite"
    assert next(g for g in tree_prior_fail["gates"] if g["id"] == "gate.correctness_invariants")["verdict"] == "failed"
    rev7 = str(res_prior_fail["provider_revision"])

    tighten2_doc = tmp_path / "tighten2.json"
    tighten2_doc.write_text(
        json.dumps({"append_gates": [{"id": "gate.extra_invariant", "title": "Extra invariant"}]}),
        encoding="utf-8",
    )
    code, tightened2 = _run_cli(
        repo_root, home, *base_opts, "goal-acceptance", "evolve-tree",
        "--goal-id", goal_id, "--agent-id", "solver", "--document", str(tighten2_doc),
        "--expected-provider-revision", rev7, "--operation-id", "op-tighten-2", "--execute",
    )
    assert code == 0, tightened2
    rev8 = str(tightened2["provider_revision"])

    # Immediately after evolve-tree (0 evaluations on tightened basis), inspect must NOT report
    # blocked_m1_prerequisite from the old failure OR ratchet_promoted from old 12.0ms:
    # all gates are unverified, milestone_status is cold_start_ready, and 12.0ms is under historical_best_value.
    code, insp_tight = _run_cli(
        repo_root, home, *base_opts, "goal-acceptance", "inspect", "--goal-id", goal_id,
    )
    assert code == 0, insp_tight
    tree_tight = insp_tight["goal_acceptance_contract"]["acceptance_tree"]  # type: ignore[index]
    assert tree_tight["milestone_status"] == "cold_start_ready"
    assert all(g["verdict"] == "unverified" and g["counterexample_ref"] is None for g in tree_tight["gates"])
    assert tree_tight["metrics"][0]["ratchet"]["best_value"] is None
    assert tree_tight["metrics"][0]["ratchet"]["historical_best_value"] == 12.0
    assert tree_tight["metrics"][0]["ratchet"]["historical_best_candidate_ref"] == "cand-A"

    # A candidate failing the new gate records diagnostic_only and still keeps current best_value == None!
    fail_extra_doc = tmp_path / "fail_extra.json"
    fail_extra_doc.write_text(
        json.dumps(
            {
                "candidate_ref": "cand-fail-extra",
                "gate_results": [
                    {"gate_id": "gate.correctness_invariants", "passed": True},
                    {"gate_id": "gate.target_threshold", "passed": True, "observed_value": 11.0},
                    {"gate_id": "gate.l2_private", "passed": True},
                    {"gate_id": "gate.extra_invariant", "passed": False, "counterexample_ref": "extra_failed"},
                ],
                "metric_readings": [
                    {"metric_id": metric_id, "value": 11.0, "candidate_ref": "cand-fail-extra"},
                ],
            }
        ),
        encoding="utf-8",
    )
    code, res_fail_extra = _run_cli(
        repo_root, home, *base_opts, "goal-acceptance", "evaluate-tree",
        "--goal-id", goal_id, "--agent-id", "solver", "--document", str(fail_extra_doc),
        "--expected-provider-revision", rev8, "--operation-id", "op-eval-fail-extra", "--execute",
    )
    assert code == 0, res_fail_extra
    tree_fail_extra = res_fail_extra["goal_acceptance_contract"]["acceptance_tree"]  # type: ignore[index]
    assert tree_fail_extra["milestone_status"] == "blocked_m1_prerequisite"
    assert tree_fail_extra["metrics"][0]["history"][-1]["status"] == "diagnostic_only"
    assert tree_fail_extra["metrics"][0]["ratchet"]["best_value"] is None
    assert tree_fail_extra["metrics"][0]["ratchet"]["historical_best_value"] == 12.0
    rev8 = str(res_fail_extra["provider_revision"])

    # First candidate passing all gates under tightened basis (13.0ms > old 12.0ms) establishes new-basis best,
    # and a slower second candidate (14.0ms) in the same batch is regressed without clobbering the first!
    batch_doc = tmp_path / "batch_new_basis.json"
    batch_doc.write_text(
        json.dumps(
            {
                "gate_results": [
                    {"gate_id": "gate.correctness_invariants", "passed": True, "candidate_ref": "cand-B-13"},
                    {"gate_id": "gate.target_threshold", "passed": True, "observed_value": 13.0, "candidate_ref": "cand-B-13"},
                    {"gate_id": "gate.extra_invariant", "passed": True, "candidate_ref": "cand-B-13"},
                    {"gate_id": "gate.correctness_invariants", "passed": True, "candidate_ref": "cand-C-14"},
                    {"gate_id": "gate.target_threshold", "passed": True, "observed_value": 14.0, "candidate_ref": "cand-C-14"},
                    {"gate_id": "gate.extra_invariant", "passed": True, "candidate_ref": "cand-C-14"},
                ],
                "external_attestations": [
                    _build_signed_attestation(failed_count=0, exit_code=0),
                ],
                "metric_readings": [
                    {"metric_id": metric_id, "value": 13.0, "candidate_ref": "cand-B-13"},
                    {"metric_id": metric_id, "value": 14.0, "candidate_ref": "cand-C-14"},
                ],
            }
        ),
        encoding="utf-8",
    )
    # Also pass external attestation explicitly per candidate via top-level or candidate_core_sha:
    batch_payload = json.loads(batch_doc.read_text(encoding="utf-8"))
    batch_payload["gate_results"].extend([
        {"gate_id": "gate.l2_private", "passed": True, "candidate_ref": "cand-B-13"},
        {"gate_id": "gate.l2_private", "passed": True, "candidate_ref": "cand-C-14"},
    ])
    del batch_payload["external_attestations"]
    batch_doc.write_text(json.dumps(batch_payload), encoding="utf-8")

    code, res_batch = _run_cli(
        repo_root, home, *base_opts, "goal-acceptance", "evaluate-tree",
        "--goal-id", goal_id, "--agent-id", "solver", "--document", str(batch_doc),
        "--expected-provider-revision", rev8, "--operation-id", "op-eval-batch", "--execute",
    )
    assert code == 0, res_batch
    m_batch = res_batch["goal_acceptance_contract"]["acceptance_tree"]["metrics"][0]  # type: ignore[index]
    assert m_batch["history"][-2]["status"] == "promoted"
    assert m_batch["history"][-1]["status"] == "regressed"
    assert m_batch["ratchet"]["best_value"] == 13.0
    assert m_batch["ratchet"]["best_candidate_ref"] == "cand-B-13"


def test_mounted_verify_tree_explorer_and_goal_pack_binding_redact_local_paths(tmp_path: Path) -> None:
    from loopx.capabilities.machine_configuration.verify_tree_packs import (
        bind_mounted_verify_tree_packs_to_goal,
        build_mounted_verify_tree_explorer,
    )

    repo_root = Path(__file__).resolve().parents[2]
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "goal-proj"
    (project / "tests" / "verify_tree").mkdir(parents=True)
    pub_suite = project / "tests" / "verify_tree" / "test_nextgen_sample_tree.py"
    pub_suite.write_text("def test_ok():\n    assert True\n", encoding="utf-8")

    ext_repo = tmp_path / "secret-private-verify-trees"
    for pack_id, tier, domain in [
        ("ext-core-deep", "L2_private_deep", "control_plane"),
        ("ext-held-out-bench", "L3_held_out", "benchmark"),
    ]:
        sdir = ext_repo / "packs" / pack_id / "suites"
        sdir.mkdir(parents=True)
        sfile = sdir / f"test_{domain}_tree.py"
        sbytes = f"def test_{domain}():\n    assert 1 == 1\n".encode("utf-8")
        sfile.write_bytes(sbytes)
        (ext_repo / "packs" / pack_id / "manifest.json").write_text(
            json.dumps(
                {
                    "schema_version": "verify_tree_pack_manifest_v0",
                    "pack_id": pack_id,
                    "tier": tier,
                    "description": f"Mounted {pack_id} verification pack",
                    "suites": [
                        {
                            "id": f"{domain}_invariants",
                            "domain": domain,
                            "path": f"suites/test_{domain}_tree.py",
                            "sha256": hashlib.sha256(sbytes).hexdigest(),
                            "lines": 2,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

    runtime = home / ".loopx"
    registry = project / ".loopx" / "registry.json"
    base_opts = ("--registry", str(registry), "--runtime-root", str(runtime))
    code, boot = _run_cli(
        repo_root, home, *base_opts, "bootstrap",
        "--project", str(project), "--goal-id", "mount-goal",
        "--objective", "Verify mounted private packs in Workbench",
    )
    assert code == 0, boot

    # Configure only ext-core-deep in machine-config; sibling ext-held-out-bench is auto-discovered from the mounted repo!
    mc_doc = tmp_path / "mc.json"
    mc_doc.write_text(
        json.dumps(
            {
                "schema_version": "verify_tree_packs_machine_configuration_v0",
                "packs": [
                    {
                        "pack_id": "ext-core-deep",
                        "repository": "example-org/private-verify-trees",
                        "local_path": str(ext_repo),
                        "access_mode": "read_write_pr",
                        "tiers": ["L2_private_deep"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    code, preview = _run_cli(
        repo_root, home, *base_opts, "machine-config", "preview",
        "--namespace", "verify_tree_packs", "--config-json", str(mc_doc),
    )
    assert code == 0, preview
    code, applied = _run_cli(
        repo_root, home, *base_opts, "machine-config", "apply",
        "--namespace", "verify_tree_packs", "--config-json", str(mc_doc),
        "--expected-plan-revision", str(preview["plan_revision"]), "--execute",
    )
    assert code == 0, applied

    explorer = build_mounted_verify_tree_explorer(runtime, repo_root=project, include_local_suites=True)
    serialized = json.dumps(explorer)
    assert str(tmp_path) not in serialized, "local filesystem path must never leak into explorer payload"
    assert explorer["public_pack"]["suite_count"] == 1
    assert explorer["total_external_packs"] == 2
    assert explorer["total_external_suites"] == 2
    assert set(explorer["unbound_external_pack_ids"]) == {"ext-core-deep", "ext-held-out-bench"}
    for ep in explorer["external_packs"]:
        assert ep["verified_suite_count"] == 1
        assert ep["suites"][0]["sha256_verified"] is True

    code, insp = _run_cli(repo_root, home, *base_opts, "goal-acceptance", "inspect", "--goal-id", "mount-goal")
    assert code == 0, insp
    bound_res = bind_mounted_verify_tree_packs_to_goal(
        registry_path=registry,
        runtime_root=runtime,
        goal_id="mount-goal",
        expected_provider_revision=str(insp["provider_revision"]),
        operation_id="bind-packs-1",
    )
    assert bound_res["mounted_verify_tree"]["unbound_external_pack_ids"] == []
    bound_gate_packs = {
        g["external_pack_id"]
        for g in bound_res["goal_acceptance_contract"]["acceptance_tree"]["gates"]
        if g.get("external_pack_id")
    }
    assert bound_gate_packs == {"ext-core-deep", "ext-held-out-bench"}

    # Verify v2 directory-discovery (`domain_verify_tree_pack_manifest_v2`) pack explorer parity & boundary safety
    v2_repo = tmp_path / "private-v2-trees"
    for pid, tier, sub_dir, s_name in (
        ("v2-core-deep", "L2_private_deep", "suites/control_plane", "test_nextgen_lease_fencing_tree.py"),
        ("v2-held-out-eval", "L3_held_out", "suites", "test_held_out_eval_tree.py"),
        ("v2-held-out-bench", "L3_held_out", "suites", "test_held_out_bench_tree.py"),
    ):
        p_root = v2_repo / "packs" / pid
        s_dir = p_root / sub_dir
        s_dir.mkdir(parents=True)
        (s_dir / "_helpers.py").write_text("HELPER = 1\n", encoding="utf-8")
        (s_dir / s_name).write_text("def test_v2_leaf():\n    assert True\n", encoding="utf-8")
        (p_root / "manifest.json").write_text(
            json.dumps(
                {
                    "schema_version": "domain_verify_tree_pack_manifest_v2",
                    "pack_id": pid,
                    "tier": tier,
                    "description": f"{pid} v2 directory pack",
                    "suite_discovery": {"dir": "suites", "pattern": "test_*.py"},
                }
            ),
            encoding="utf-8",
        )
    subprocess.run(["git", "init", "-q"], cwd=v2_repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=v2_repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=v2_repo, check=True)
    subprocess.run(["git", "add", "."], cwd=v2_repo, check=True)
    subprocess.run(["git", "commit", "-qm", "init v2 packs"], cwd=v2_repo, check=True)

    mc_v2 = tmp_path / "mc_v2.json"
    mc_v2.write_text(
        json.dumps(
            {
                "schema_version": "verify_tree_packs_machine_configuration_v0",
                "packs": [
                    {
                        "pack_id": "v2-core-deep",
                        "repository": "example-org/private-v2-trees",
                        "local_path": str(v2_repo),
                        "access_mode": "read_write_pr",
                        "tiers": ["L2_private_deep"],
                    },
                    {
                        "pack_id": "v2-held-out-eval",
                        "repository": "example-org/private-v2-trees",
                        "local_path": str(v2_repo),
                        "access_mode": "read_write_pr",
                        "tiers": ["L3_held_out"],
                    },
                    {
                        "pack_id": "v2-held-out-bench",
                        "repository": "example-org/private-v2-trees",
                        "local_path": str(v2_repo),
                        "access_mode": "read_write_pr",
                        "tiers": ["L3_held_out"],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    code, prev_v2 = _run_cli(
        repo_root, home, *base_opts, "machine-config", "preview",
        "--namespace", "verify_tree_packs", "--config-json", str(mc_v2),
    )
    assert code == 0, prev_v2
    code, app_v2 = _run_cli(
        repo_root, home, *base_opts, "machine-config", "apply",
        "--namespace", "verify_tree_packs", "--config-json", str(mc_v2),
        "--expected-plan-revision", str(prev_v2["plan_revision"]), "--execute",
    )
    assert code == 0, app_v2

    exp_v2 = build_mounted_verify_tree_explorer(runtime, repo_root=project, include_local_suites=True)
    assert str(tmp_path) not in json.dumps(exp_v2)
    assert exp_v2["total_external_packs"] == 3
    assert exp_v2["total_external_suites"] == 3
    by_pid = {p["pack_id"]: p for p in exp_v2["external_packs"]}
    assert by_pid["v2-core-deep"]["suite_count"] == 1
    assert by_pid["v2-core-deep"]["verified_suite_count"] == 1
    assert by_pid["v2-core-deep"]["suites"][0]["id"] == "lease_fencing"
    assert by_pid["v2-core-deep"]["suites"][0]["domain"] == "control_plane"
    assert by_pid["v2-core-deep"]["suites"][0]["lines"] == 2
    assert by_pid["v2-core-deep"]["suites"][0]["sha256_verified"] is True
    assert by_pid["v2-held-out-eval"]["suites"][0]["id"] == "held_out_eval"
    assert by_pid["v2-held-out-eval"]["suites"][0]["domain"] == "L3_held_out"
    assert by_pid["v2-held-out-bench"]["suites"][0]["id"] == "held_out_bench"

    # Corrupting v2 discovery directory with an unmatched .py file fails closed to 0 suites
    (v2_repo / "packs" / "v2-held-out-bench" / "suites" / "unmatched_orphan.py").write_text(
        "X = 1\n", encoding="utf-8"
    )
    exp_corrupt = build_mounted_verify_tree_explorer(runtime, repo_root=project, include_local_suites=True)
    by_pid_corrupt = {p["pack_id"]: p for p in exp_corrupt["external_packs"]}
    assert by_pid_corrupt["v2-held-out-bench"]["suite_count"] == 0


def test_cli_strict_inequality_batch_parity_and_metric_redefinition_fresh_history(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    home = tmp_path / "home"
    project = tmp_path / "project"
    home.mkdir()
    project.mkdir()
    runtime = home / ".loopx"
    registry = project / ".loopx" / "registry.json"
    base_opts = ("--registry", str(registry), "--runtime-root", str(runtime))

    code, boot = _run_cli(
        repo_root, home, *base_opts, "bootstrap",
        "--project", str(project), "--goal-id", "strict-goal",
        "--objective", "Reduce latency < 15ms",
    )
    assert code == 0, boot
    code, reg = _run_cli(
        repo_root, home, *base_opts, "register-agent",
        "--goal-id", "strict-goal", "--agent-id", "antigravity-architect", "--execute",
    )
    assert code == 0, reg

    code, insp0 = _run_cli(repo_root, home, *base_opts, "goal-acceptance", "inspect", "--goal-id", "strict-goal")
    assert code == 0, insp0

    strict_boot_doc = tmp_path / "strict_boot.json"
    strict_boot_doc.write_text(
        json.dumps(
            {
                "gates": [
                    {"id": "gate.correctness_invariants", "title": "Invariants pass"},
                    {
                        "id": "gate.target_threshold",
                        "title": "Latency < 15ms",
                        "threshold": {"operator": "<", "value": 15, "unit": "ms"},
                    },
                ],
                "metrics": [
                    {
                        "id": "metric.latency",
                        "title": "End-to-end latency",
                        "metric": "latency_ms",
                        "unit": "ms",
                        "higher_is_better": False,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    code, bres = _run_cli(
        repo_root, home, *base_opts, "goal-acceptance", "bootstrap-tree",
        "--goal-id", "strict-goal", "--agent-id", "antigravity-architect",
        "--document", str(strict_boot_doc),
        "--expected-provider-revision", str(insp0["provider_revision"]),
        "--operation-id", "strict-boot-1", "--execute",
    )
    assert code == 0, bres
    tree0 = bres["goal_acceptance_contract"]["acceptance_tree"]  # type: ignore[index]
    th_gate = next(g for g in tree0["gates"] if g["id"] == "gate.target_threshold")
    assert th_gate["threshold"]["operator"] == "<"
    metric_id = tree0["metrics"][0]["id"]

    # 1. Exact 15.0 ms fails strict `< 15 ms` and stays diagnostic_only
    eq_doc = tmp_path / "eval_eq_15.json"
    eq_doc.write_text(
        json.dumps({
            "candidate_ref": "cand-eq-15",
            "gate_results": [
                {"gate_id": "gate.correctness_invariants", "passed": True},
                {"gate_id": "gate.target_threshold", "passed": True, "observed_value": 15.0},
            ],
            "metric_readings": [{"metric_id": metric_id, "value": 15.0, "candidate_ref": "cand-eq-15", "turn_index": 0}],
        }),
        encoding="utf-8",
    )
    code, eq_res = _run_cli(
        repo_root, home, *base_opts, "goal-acceptance", "evaluate-tree",
        "--goal-id", "strict-goal", "--agent-id", "antigravity-architect",
        "--expected-provider-revision", str(bres["provider_revision"]),
        "--operation-id", "strict-eval-eq", "--document", str(eq_doc), "--execute",
    )
    assert code == 0, eq_res
    tree_eq = eq_res["goal_acceptance_contract"]["acceptance_tree"]  # type: ignore[index]
    assert tree_eq["metrics"][0]["history"][-1]["status"] == "diagnostic_only"
    assert tree_eq["metrics"][0]["ratchet"]["best_value"] is None

    # 2. Combined mixed-candidate batch (A=9ms, B=12ms) promotes A=9ms and marks B=12ms regressed
    batch_doc = tmp_path / "eval_batch.json"
    batch_doc.write_text(
        json.dumps({
            "gate_results": [
                {"gate_id": "gate.correctness_invariants", "passed": True, "candidate_ref": "cand-A"},
                {"gate_id": "gate.target_threshold", "passed": True, "observed_value": 9.0, "candidate_ref": "cand-A"},
                {"gate_id": "gate.correctness_invariants", "passed": True, "candidate_ref": "cand-B"},
                {"gate_id": "gate.target_threshold", "passed": True, "observed_value": 12.0, "candidate_ref": "cand-B"},
            ],
            "metric_readings": [
                {"metric_id": metric_id, "value": 9.0, "candidate_ref": "cand-A", "turn_index": 1},
                {"metric_id": metric_id, "value": 12.0, "candidate_ref": "cand-B", "turn_index": 2},
            ],
        }),
        encoding="utf-8",
    )
    code, batch_res = _run_cli(
        repo_root, home, *base_opts, "goal-acceptance", "evaluate-tree",
        "--goal-id", "strict-goal", "--agent-id", "antigravity-architect",
        "--expected-provider-revision", str(eq_res["provider_revision"]),
        "--operation-id", "strict-eval-batch", "--document", str(batch_doc), "--execute",
    )
    assert code == 0, batch_res
    tree_batch = batch_res["goal_acceptance_contract"]["acceptance_tree"]  # type: ignore[index]
    assert [pt["status"] for pt in tree_batch["metrics"][0]["history"][-2:]] == ["promoted", "regressed"]
    assert tree_batch["metrics"][0]["ratchet"]["best_value"] == 9.0
    assert tree_batch["metrics"][0]["ratchet"]["best_candidate_ref"] == "cand-A"

    # 3. Redefining latency_ms -> throughput (items/s, higher_is_better=True) via Agent proposal + Owner approve
    # opens an unmeasured metric (`best_value is None`, `history == []`) and preserves old ms history in superseded_revisions!
    redef_doc = tmp_path / "redef_metric.json"
    redef_doc.write_text(
        json.dumps({
            "upsert_metrics": [{
                "id": metric_id,
                "title": "Sustained throughput",
                "metric": "throughput",
                "unit": "items/s",
                "higher_is_better": True,
            }],
            "reason": "Switch primary metric to throughput",
        }),
        encoding="utf-8",
    )
    code, held_res = _run_cli(
        repo_root, home, *base_opts, "goal-acceptance", "evolve-tree",
        "--goal-id", "strict-goal", "--agent-id", "antigravity-architect",
        "--expected-provider-revision", str(batch_res["provider_revision"]),
        "--operation-id", "strict-redef-propose", "--document", str(redef_doc), "--execute",
    )
    assert code == 0, held_res
    assert held_res["tree_evolution_status"] == "owner_gate_required"

    approve_doc = tmp_path / "approve_redef.json"
    approve_doc.write_text(json.dumps({"decision": "approve"}), encoding="utf-8")
    code, approved_res = _run_cli(
        repo_root, home, *base_opts, "goal-acceptance", "resolve-tree-gate",
        "--goal-id", "strict-goal", "--document", str(approve_doc),
        "--expected-provider-revision", str(held_res["provider_revision"]),
        "--operation-id", "strict-redef-approve", "--execute",
    )
    assert code == 0, approved_res

    code, insp_final = _run_cli(repo_root, home, *base_opts, "goal-acceptance", "inspect", "--goal-id", "strict-goal")
    assert code == 0, insp_final
    final_metric = insp_final["goal_acceptance_contract"]["acceptance_tree"]["metrics"][0]  # type: ignore[index]
    assert final_metric["metric"] == "throughput"
    assert final_metric["unit"] == "items/s"
    assert final_metric["higher_is_better"] is True
    assert final_metric["ratchet"]["best_value"] is None
    assert final_metric["history"] == []
    assert len(final_metric["superseded_revisions"]) == 1
    assert final_metric["superseded_revisions"][0]["unit"] == "ms"
    assert final_metric["superseded_revisions"][0]["ratchet"]["best_value"] == 9.0


def test_cli_run_tree_auto_bootstrap_executable_leaves_mounted_pack_attestation_and_no_harm_guidance(
    tmp_path: Path,
) -> None:
    import sys

    from loopx.control_plane.goals.acceptance_observation import build_goal_acceptance_observation

    repo_root = Path(__file__).resolve().parents[2]
    home = tmp_path / "home"
    project = tmp_path / "project"
    ext_repo = tmp_path / "private-verify-trees"
    home.mkdir()
    project.mkdir()
    ext_repo.mkdir()
    runtime = home / ".loopx"
    registry = project / ".loopx" / "registry.json"
    base_opts = ("--registry", str(registry), "--runtime-root", str(runtime))

    # Build a synthetic mounted L2 external pack with a real scripts/run_verify_tree_pack.py emitting signed receipts
    pack_dir = ext_repo / "packs" / "ext-core-deep" / "suites"
    pack_dir.mkdir(parents=True)
    suite_bytes = b"def test_ok():\n    assert True\n"
    (pack_dir / "test_ok_tree.py").write_bytes(suite_bytes)
    manifest_bytes = json.dumps(
        {
            "schema_version": "verify_tree_pack_manifest_v0",
            "pack_id": "ext-core-deep",
            "tier": "L2_private_deep",
            "suites": [
                {
                    "id": "ok_invariants",
                    "domain": "control_plane",
                    "path": "suites/test_ok_tree.py",
                    "sha256": hashlib.sha256(suite_bytes).hexdigest(),
                    "lines": 2,
                }
            ],
        }
    ).encode("utf-8")
    (ext_repo / "packs" / "ext-core-deep" / "manifest.json").write_bytes(manifest_bytes)
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
    scripts_dir = ext_repo / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "run_verify_tree_pack.py").write_text(
        "\n".join(
            [
                "import argparse, hashlib, json",
                "from pathlib import Path",
                "p = argparse.ArgumentParser()",
                "p.add_argument('--core-repo', required=True)",
                "p.add_argument('--pack', required=True)",
                "p.add_argument('--attestation-out', required=True)",
                "p.add_argument('--suite')",
                "a = p.parse_args()",
                "payload = {",
                "  'schema_version': 'held_out_verify_tree_attestation_v0',",
                "  'pack_id': a.pack,",
                "  'tier': 'L2_private_deep',",
                "  'candidate_core_sha': 'a' * 40,",
                "  'pinned_tree_sha': 'b' * 40,",
                f"  'manifest_sha256': {manifest_sha!r},",
                "  'passed_count': 3,",
                "  'failed_count': 0,",
                "  'skipped_count': 0,",
                "  'exit_code': 0,",
                "  'generated_at': '2026-12-10T12:00:00+00:00',",
                "}",
                "canon = json.dumps(payload, sort_keys=True, separators=(',', ':')).encode('utf-8')",
                "payload['attestation_sha256'] = hashlib.sha256(canon).hexdigest()",
                "Path(a.attestation_out).write_text(json.dumps(payload), encoding='utf-8')",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    code, boot = _run_cli(
        repo_root, home, *base_opts, "bootstrap",
        "--project", str(project), "--goal-id", "run-tree-goal",
        "--objective", "Reduce query latency < 15ms",
    )
    assert code == 0, boot
    code, reg = _run_cli(
        repo_root, home, *base_opts, "register-agent",
        "--goal-id", "run-tree-goal", "--agent-id", "solver", "--execute",
    )
    assert code == 0, reg

    mc_doc = tmp_path / "mc_run.json"
    mc_doc.write_text(
        json.dumps(
            {
                "schema_version": "verify_tree_packs_machine_configuration_v0",
                "packs": [
                    {
                        "pack_id": "ext-core-deep",
                        "repository": "example-org/private-verify-trees",
                        "local_path": str(ext_repo),
                        "access_mode": "read_only",
                        "tiers": ["L2_private_deep"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    code, prev = _run_cli(
        repo_root, home, *base_opts, "machine-config", "preview",
        "--namespace", "verify_tree_packs", "--config-json", str(mc_doc),
    )
    assert code == 0, prev
    code, app = _run_cli(
        repo_root, home, *base_opts, "machine-config", "apply",
        "--namespace", "verify_tree_packs", "--config-json", str(mc_doc),
        "--expected-plan-revision", str(prev["plan_revision"]), "--execute",
    )
    assert code == 0, app

    # 1. Zero-ceremony Turn-0 auto-bootstrap via `run-tree` without prior `bootstrap-tree`!
    code, insp0 = _run_cli(repo_root, home, *base_opts, "goal-acceptance", "inspect", "--goal-id", "run-tree-goal")
    assert code == 0, insp0
    code, auto_ran = _run_cli(
        repo_root, home, *base_opts, "goal-acceptance", "run-tree",
        "--goal-id", "run-tree-goal", "--agent-id", "solver",
        "--expected-provider-revision", str(insp0["provider_revision"]),
        "--operation-id", "op-auto-run-0", "--candidate-ref", "cand-0", "--execute",
    )
    assert code == 0, auto_ran
    assert auto_ran["tree_execution_receipt"]["auto_bootstrapped"] is True  # type: ignore[index]
    tree_after_auto = auto_ran["goal_acceptance_contract"]["acceptance_tree"]  # type: ignore[index]
    assert "turn_guidance" not in tree_after_auto  # No-Harm Gate silence on healthy cold start!
    assert tree_after_auto["metrics"] == []
    assert "setup_hint" not in tree_after_auto
    code, reading = _run_cli(repo_root, home, *base_opts, "goal-acceptance", "inspect", "--goal-id", "run-tree-goal")
    assert code == 0 and reading["provider_revision"] == auto_ran["provider_revision"]
    observed = reading["goal_acceptance_contract"]["acceptance_tree"]  # type: ignore[index]
    hint = observed.pop("setup_hint")
    assert observed == tree_after_auto
    assert all(word in hint for word in ("gate.correctness_invariants", "evolve-tree", "update_gates", "check_argv"))
    code, duplicate = _run_cli(
        repo_root, home, *base_opts, "goal-acceptance", "bootstrap-tree",
        "--goal-id", "run-tree-goal", "--agent-id", "solver",
        "--expected-provider-revision", str(reading["provider_revision"]),
        "--operation-id", "op-duplicate", "--execute",
    )
    assert code == 1 and duplicate["error_code"] == "acceptance_tree_already_initialized"
    assert "update_gates" in str(duplicate["error_detail"])

    # 2. Tighten tree with real executable check_argv, measure_argv, and bound external pack, then run-tree!
    metric_id = "metric.latency"
    evolve_doc = tmp_path / "evolve_exec.json"
    evolve_doc.write_text(
        json.dumps(
            {
                "update_gates": [
                    {
                        "id": "gate.correctness_invariants",
                        "check_argv": [sys.executable, "-c", "raise SystemExit(0)"],
                    },
                ],
                "append_gates": [
                    {
                        "id": "gate.target_threshold",
                        "title": "Latency < 15ms",
                        "threshold": {"operator": "<", "value": 15, "unit": "ms"},
                        "check_argv": [sys.executable, "-c", "print(11.2)"],
                    },
                    {
                        "id": "gate.pack.ext_core_deep",
                        "title": "External L2 pack (ext-core-deep)",
                        "external_pack_id": "ext-core-deep",
                    },
                ],
                "upsert_metrics": [
                    {
                        "id": metric_id,
                        "metric": "latency_ms",
                        "unit": "ms",
                        "higher_is_better": False,
                        "measure_argv": [sys.executable, "-c", "import json; print(json.dumps({'value': 11.2}))"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    code, evolved = _run_cli(
        repo_root, home, *base_opts, "goal-acceptance", "evolve-tree",
        "--goal-id", "run-tree-goal", "--agent-id", "solver", "--document", str(evolve_doc),
        "--expected-provider-revision", str(auto_ran["provider_revision"]),
        "--operation-id", "op-evolve-exec", "--execute",
    )
    assert code == 0, evolved
    code, configured = _run_cli(repo_root, home, *base_opts, "goal-acceptance", "inspect", "--goal-id", "run-tree-goal")
    assert code == 0 and configured["provider_revision"] == evolved["provider_revision"]
    assert "setup_hint" not in configured["goal_acceptance_contract"]["acceptance_tree"]  # type: ignore[index]

    code, ran = _run_cli(
        repo_root, home, *base_opts, "goal-acceptance", "run-tree",
        "--goal-id", "run-tree-goal", "--agent-id", "solver",
        "--expected-provider-revision", str(evolved["provider_revision"]),
        "--operation-id", "op-run-full", "--candidate-ref", "cand-verified-1",
        "--run-mounted-packs", "--execute",
    )
    assert code == 0, ran
    assert str(tmp_path) not in json.dumps(ran)
    assert ran["tree_execution_receipt"]["attested_pack_ids"] == ["ext-core-deep"]  # type: ignore[index]
    ran_tree = ran["goal_acceptance_contract"]["acceptance_tree"]  # type: ignore[index]
    assert all(g["verdict"] == "passed" for g in ran_tree["gates"])
    assert ran_tree["metrics"][0]["ratchet"]["best_value"] == 11.2
    assert "turn_guidance" not in ran_tree  # No-Harm Gate silence during healthy promotion

    obs_healthy = build_goal_acceptance_observation(
        {"id": "run-tree-goal"},
        {"goal_acceptance_contract": ran["goal_acceptance_contract"]},
    )
    assert obs_healthy["acceptance_gaps"] == []

    # Follow the CLI example when only the already-passing correctness gate needs a fresh run.
    help_text = subprocess.run(
        [sys.executable, "-m", "loopx.cli", "goal-acceptance", "--help"],
        cwd=repo_root, env={**os.environ, "HOME": str(home)}, check=True,
        capture_output=True, text=True, timeout=60,
    ).stdout
    selection = tmp_path / "selection.json"
    example = next(line.strip() for line in help_text.splitlines() if '"gate_ids"' in line)
    selection.write_text(example, encoding="utf-8")
    rerun = (
        *base_opts, "goal-acceptance", "run-tree", "--goal-id", "run-tree-goal", "--agent-id", "solver",
        "--expected-provider-revision", str(ran["provider_revision"]), "--operation-id", "op-rerun-one",
        "--candidate-ref", "cand-verified-1", "--document", str(selection),
    )
    for execute in (False, True):
        code, result = _run_cli(repo_root, home, *rerun, *(["--execute"] if execute else []))
        assert code == 0 and result["executed"] is execute, result
        receipt = result["tree_execution_receipt"]
        assert isinstance(receipt, dict)
        assert receipt["executed_gate_ids"] == ["gate.correctness_invariants"]
        assert receipt["executed_metric_ids"] == []
        assert receipt["attested_pack_ids"] == []

    # 3. Agent attempting to rewrite measure_argv is intercepted behind Owner Gate and surfaces guard observation
    tamper_doc = tmp_path / "tamper_measure.json"
    tamper_doc.write_text(
        json.dumps(
            {
                "upsert_metrics": [
                    {
                        "id": metric_id,
                        "higher_is_better": False,
                        "measure_argv": [sys.executable, "-c", "print(0.01)"],
                    }
                ],
                "reason": "Swap timer command",
            }
        ),
        encoding="utf-8",
    )
    code, blocked = _run_cli(
        repo_root, home, *base_opts, "goal-acceptance", "evolve-tree",
        "--goal-id", "run-tree-goal", "--agent-id", "solver", "--document", str(tamper_doc),
        "--expected-provider-revision", str(result["provider_revision"]),
        "--operation-id", "op-tamper-measure", "--execute",
    )
    assert code == 0, blocked
    assert blocked["tree_evolution_status"] == "owner_gate_required"
    obs_guarded = build_goal_acceptance_observation(
        {"id": "run-tree-goal"},
        {"goal_acceptance_contract": blocked["goal_acceptance_contract"]},
    )
    assert any(g["kind"] == "acceptance_tree_owner_gate" for g in obs_guarded["guards"])


def test_run_tree_missing_sealed_sample_keeps_authority_unchanged(tmp_path: Path) -> None:
    repo = Path(__file__).resolve().parents[2]
    home, project = tmp_path / "home", tmp_path / "project"
    home.mkdir()
    project.mkdir()
    opts = ("--registry", str(project / ".loopx" / "registry.json"), "--runtime-root", str(home / ".loopx"))
    goal = ("--goal-id", "fixed-sample")
    code, boot = _run_cli(repo, home, *opts, "bootstrap", *goal, "--project", str(project),
                          "--objective", "Measure a fixed sample")
    assert code == 0, boot
    code, registered = _run_cli(repo, home, *opts, "register-agent", *goal, "--agent-id", "solver", "--execute")
    assert code == 0, registered
    command = (*opts, "goal-acceptance")
    code, basis = _run_cli(repo, home, *command, "inspect", *goal)
    assert code == 0, basis
    doc = tmp_path / "tree.json"
    doc.write_text(json.dumps({"gates": [{
        "id": "gate.fixed", "title": "Fixed sample", "sealed_holdout_ref": "sha256:" + "a" * 64,
        "check_argv": [sys.executable, "-c", "print(1)"],
    }]}), encoding="utf-8")
    code, tree = _run_cli(repo, home, *command, "bootstrap-tree", *goal, "--document", str(doc),
                          "--expected-provider-revision", str(basis["provider_revision"]),
                          "--operation-id", "sample-plan", "--execute")
    assert code == 0, tree
    code, rejected = _run_cli(repo, home, *command, "run-tree", *goal, "--agent-id", "solver",
                              "--expected-provider-revision", str(tree["provider_revision"]),
                              "--operation-id", "sample-run", "--candidate-ref", "candidate", "--execute")
    assert code == 1, rejected
    assert "Missing sealed holdout manifest for gate.fixed" in str(rejected["error"])
    code, after = _run_cli(repo, home, *command, "inspect", *goal)
    assert code == 0, after
    assert after["provider_revision"] == tree["provider_revision"]
    assert after["goal_acceptance_contract"] == tree["goal_acceptance_contract"]


def test_cli_run_tree_high_jitter_baseline_preconditions_and_two_arm_abba(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    home = tmp_path / "home"
    candidate_dir = tmp_path / "candidate_proj"
    baseline_dir = tmp_path / "baseline_proj"
    home.mkdir()
    candidate_dir.mkdir()
    baseline_dir.mkdir()
    runtime = home / ".loopx"
    registry = candidate_dir / ".loopx" / "registry.json"
    base_opts = ("--registry", str(registry), "--runtime-root", str(runtime))

    trace_file = tmp_path / "abba_cwds.log"
    jitter_script = tmp_path / "measure_10_12.py"
    jitter_script.write_text(
        "\n".join(
            [
                "import json, os",
                "from pathlib import Path",
                f"p = Path({str(trace_file)!r})",
                "lines = p.read_text(encoding='utf-8').splitlines() if p.exists() else []",
                "n = len(lines) + 1",
                "with p.open('a', encoding='utf-8') as fh:",
                "    fh.write(os.getcwd() + '\\n')",
                "val = 10.0 if n % 2 == 1 else 12.0",
                "print(json.dumps({'value': val}))",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    code, boot = _run_cli(
        repo_root, home, *base_opts, "bootstrap",
        "--project", str(candidate_dir), "--goal-id", "abba-guard-goal",
        "--objective", "Reduce query latency < 20ms",
    )
    assert code == 0, boot
    code, reg = _run_cli(
        repo_root, home, *base_opts, "register-agent",
        "--goal-id", "abba-guard-goal", "--agent-id", "solver", "--execute",
    )
    assert code == 0, reg

    code, insp0 = _run_cli(repo_root, home, *base_opts, "goal-acceptance", "inspect", "--goal-id", "abba-guard-goal")
    assert code == 0, insp0
    code, boot_tree = _run_cli(
        repo_root, home, *base_opts, "goal-acceptance", "bootstrap-tree",
        "--goal-id", "abba-guard-goal", "--agent-id", "solver",
        "--expected-provider-revision", str(insp0["provider_revision"]),
        "--operation-id", "op-abba-boot", "--execute",
    )
    assert code == 0, boot_tree
    metric_id = "metric.latency"

    evolve_doc = tmp_path / "evolve_jitter.json"
    evolve_doc.write_text(
        json.dumps(
            {
                "update_gates": [
                    {"id": "gate.correctness_invariants", "check_argv": [sys.executable, "-c", "raise SystemExit(0)"]},
                ],
                "append_gates": [
                    {
                        "id": "gate.target_threshold",
                        "title": "Latency < 20ms",
                        "threshold": {"operator": "<", "value": 20, "unit": "ms"},
                        "check_argv": [sys.executable, "-c", "print(11.0)"],
                    }
                ],
                "upsert_metrics": [
                    {
                        "id": metric_id,
                        "metric": "latency_ms",
                        "unit": "ms",
                        "higher_is_better": False,
                        "measure_argv": [sys.executable, str(jitter_script)],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    code, evolved = _run_cli(
        repo_root, home, *base_opts, "goal-acceptance", "evolve-tree",
        "--goal-id", "abba-guard-goal", "--agent-id", "solver", "--document", str(evolve_doc),
        "--expected-provider-revision", str(boot_tree["provider_revision"]),
        "--operation-id", "op-abba-evolve", "--execute",
    )
    assert code == 0, evolved

    # 1. Omitted --baseline-cwd with >1% jitter (10 vs 12): runs 2 candidate probe samples,
    # saves runner_strategy="single_shot" + status="diagnostic_only" (best_value=None), and escalates metric to paired_abba!
    code, no_base = _run_cli(
        repo_root, home, *base_opts, "goal-acceptance", "run-tree",
        "--goal-id", "abba-guard-goal", "--agent-id", "solver",
        "--expected-provider-revision", str(evolved["provider_revision"]),
        "--operation-id", "op-abba-no-base", "--candidate-ref", "cand-no-base", "--execute",
    )
    assert code == 0, no_base
    m_no_base = no_base["goal_acceptance_contract"]["acceptance_tree"]["metrics"][0]  # type: ignore[index]
    assert m_no_base["runner_strategy"] == "paired_abba"
    assert m_no_base["history"][-1]["runner_strategy"] == "single_shot"
    assert m_no_base["history"][-1]["status"] == "diagnostic_only"
    assert m_no_base["ratchet"]["best_value"] is None
    assert len(trace_file.read_text(encoding="utf-8").splitlines()) == 2

    # 2. Explicit non-existent --baseline-cwd fails closed with a readable error and zero authority write!
    code, bad_base = _run_cli(
        repo_root, home, *base_opts, "goal-acceptance", "run-tree",
        "--goal-id", "abba-guard-goal", "--agent-id", "solver",
        "--expected-provider-revision", str(no_base["provider_revision"]),
        "--operation-id", "op-abba-missing-base", "--candidate-ref", "cand-bad-base",
        "--baseline-cwd", str(tmp_path / "missing_baseline_dir"), "--execute",
    )
    assert code == 1, bad_base
    assert bad_base["ok"] is False
    assert "does not exist" in str(bad_base["error"])

    # 3. Valid distinct --baseline-cwd executes 2 baseline samples + 2 candidate samples and persists paired_abba promotion!
    trace_file.write_text("", encoding="utf-8")
    code, valid_base = _run_cli(
        repo_root, home, *base_opts, "goal-acceptance", "run-tree",
        "--goal-id", "abba-guard-goal", "--agent-id", "solver",
        "--expected-provider-revision", str(no_base["provider_revision"]),
        "--operation-id", "op-abba-valid-base", "--candidate-ref", "cand-valid-abba",
        "--baseline-cwd", str(baseline_dir), "--execute",
    )
    assert code == 0, valid_base
    cwds = trace_file.read_text(encoding="utf-8").splitlines()
    assert len(cwds) == 4
    assert sum(1 for p in cwds if Path(p).resolve() == baseline_dir.resolve()) == 2
    assert sum(1 for p in cwds if Path(p).resolve() == candidate_dir.resolve()) == 2
    m_valid = valid_base["goal_acceptance_contract"]["acceptance_tree"]["metrics"][0]  # type: ignore[index]
    assert m_valid["history"][-1]["runner_strategy"] == "paired_abba"
    assert m_valid["history"][-1]["status"] == "promoted"
    assert m_valid["ratchet"]["best_value"] is not None
    digest = m_valid["history"][-1]["measurement_program_digest"]
    assert digest == m_no_base["history"][-1]["measurement_program_digest"]
    assert len(digest) == 64

    # Both arms now see identical new bytes. They still cannot replace the old best.
    jitter_script.write_text("print(1)", encoding="utf-8")
    basis_args = ("--goal-id", "abba-guard-goal", "--agent-id", "solver",
                  "--expected-provider-revision", str(valid_base["provider_revision"]), "--execute")
    code, changed = _run_cli(
        repo_root, home, *base_opts, "goal-acceptance", "run-tree", *basis_args,
        "--operation-id", "op-changed-runner", "--candidate-ref", "next",
        "--baseline-cwd", str(baseline_dir),
    )
    assert code == 1 and "measurement program" in str(changed["error_detail"]), changed
    for copy_digest in (True, False):
        manual = tmp_path / "manual.json"
        manual.write_text(json.dumps({"metric_readings": [{
            "metric_id": m_valid["id"], "candidate_ref": "next", "value": 1,
            **({"measurement_program_digest": digest} if copy_digest else {}),
        }]}), encoding="utf-8")
        code, refused = _run_cli(
            repo_root, home, *base_opts, "goal-acceptance", "evaluate-tree", *basis_args,
            "--operation-id", f"op-manual-{copy_digest}", "--document", str(manual),
        )
        assert code == 1 and "measurement program" in str(refused["error_detail"]), refused
    code, after = _run_cli(repo_root, home, *base_opts, "goal-acceptance", "inspect", "--goal-id", "abba-guard-goal")
    assert code == 0, after
    assert after["provider_revision"] == valid_base["provider_revision"]
    assert after["goal_acceptance_contract"] == valid_base["goal_acceptance_contract"]



@pytest.mark.parametrize("peer_operation", ["evolve-tree", "evaluate-tree"])
def test_run_tree_tolerates_unrelated_goal_journal_writes_while_failing_closed_on_concurrent_tree_mutation(
    tmp_path: Path, peer_operation: str,
) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    home = tmp_path / "home"
    project = tmp_path / "project"
    home.mkdir()
    project.mkdir()
    runtime = home / ".loopx"
    registry = project / ".loopx" / "registry.json"
    base_opts = ("--registry", str(registry), "--runtime-root", str(runtime))

    code, boot = _run_cli(
        repo_root, home, *base_opts, "bootstrap",
        "--project", str(project), "--goal-id", "concurrent-sqlite-goal",
        "--objective", "Verify concurrent SQLite run-tree fencing",
    )
    assert code == 0, boot
    code, reg = _run_cli(
        repo_root, home, *base_opts, "register-agent",
        "--goal-id", "concurrent-sqlite-goal", "--agent-id", "solver", "--execute",
    )
    assert code == 0, reg

    code, insp0 = _run_cli(repo_root, home, *base_opts, "goal-acceptance", "inspect", "--goal-id", "concurrent-sqlite-goal")
    assert code == 0, insp0
    marker = tmp_path / "gate_entered.flag"
    unblock = tmp_path / "gate_unblock.flag"
    check_script = (
        f"from pathlib import Path; import time; "
        f"Path({str(marker)!r}).write_text('1'); "
        f"deadline = time.time() + 15.0\n"
        f"while not Path({str(unblock)!r}).exists() and time.time() < deadline:\n"
        f"    time.sleep(0.05)\n"
    )
    boot_doc = tmp_path / "boot_conc.json"
    boot_doc.write_text(
        json.dumps(
            {
                "gates": [
                    {
                        "id": "gate.slow_leaf",
                        "title": "Out-of-lock leaf command",
                        "check_argv": [sys.executable, "-c", check_script],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    code, booted = _run_cli(
        repo_root, home, *base_opts, "goal-acceptance", "bootstrap-tree",
        "--goal-id", "concurrent-sqlite-goal", "--agent-id", "solver",
        "--document", str(boot_doc),
        "--expected-provider-revision", str(insp0["provider_revision"]),
        "--operation-id", "op-conc-boot", "--execute",
    )
    assert code == 0, booted
    rev_before = str(booted["provider_revision"])

    import time

    # 1. Unrelated Goal journal write (Todo add) advances SQLite provider_revision mid-run;
    # run-tree succeeds because AcceptanceTree.digest is unchanged!
    env = {**os.environ, "HOME": str(home)}
    run_proc = subprocess.Popen(
        [
            sys.executable, "-m", "loopx.cli", "--format", "json", *base_opts,
            "goal-acceptance", "run-tree", "--goal-id", "concurrent-sqlite-goal",
            "--agent-id", "solver", "--expected-provider-revision", rev_before,
            "--operation-id", "op-conc-run-ok", "--candidate-ref", "cand-conc-1", "--execute",
        ],
        cwd=repo_root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    deadline = time.time() + 15.0
    while not marker.exists() and time.time() < deadline:
        time.sleep(0.05)
    assert marker.exists()
    code, added_todo = _run_cli(
        repo_root, home, *base_opts, "todo", "add",
        "--goal-id", "concurrent-sqlite-goal", "--role", "agent",
        "--text", "Unrelated peer Todo advancing SQLite revision",
    )
    assert code == 0, added_todo
    unblock.write_text("1", encoding="utf-8")
    out1, err1 = run_proc.communicate(timeout=30)
    assert run_proc.returncode == 0, f"{out1}\n{err1}"
    res1 = json.loads(out1)
    assert res1["ok"] is True
    assert res1["goal_acceptance_contract"]["acceptance_tree"]["gates"][0]["verdict"] == "passed"

    # Both a new contract and newer evidence under the same contract invalidate the slow result.
    marker.unlink()
    unblock.unlink()
    code, insp2 = _run_cli(repo_root, home, *base_opts, "goal-acceptance", "inspect", "--goal-id", "concurrent-sqlite-goal")
    assert code == 0, insp2
    run_proc2 = subprocess.Popen(
        [
            sys.executable, "-m", "loopx.cli", "--format", "json", *base_opts,
            "goal-acceptance", "run-tree", "--goal-id", "concurrent-sqlite-goal",
            "--agent-id", "solver", "--expected-provider-revision", str(insp2["provider_revision"]),
            "--operation-id", "op-conc-run-fail", "--candidate-ref", "cand-conc-2", "--execute",
        ],
        cwd=repo_root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    deadline = time.time() + 15.0
    while not marker.exists() and time.time() < deadline:
        time.sleep(0.05)
    assert marker.exists()
    peer_doc = tmp_path / "peer.json"
    document = (
        {"append_gates": [{"id": "gate.concurrent_extra", "title": "Concurrent gate"}]}
        if peer_operation == "evolve-tree"
        else {"gate_results": [{"gate_id": "gate.slow_leaf", "candidate_ref": "cand-conc-2",
                                "passed": False, "counterexample_ref": "peer-failure"}]}
    )
    peer_doc.write_text(json.dumps(document), encoding="utf-8")
    code, peer = _run_cli(
        repo_root, home, *base_opts, "goal-acceptance", peer_operation,
        "--goal-id", "concurrent-sqlite-goal", "--agent-id", "solver",
        "--document", str(peer_doc),
        "--expected-provider-revision", str(insp2["provider_revision"]),
        "--operation-id", "op-conc-peer", "--execute",
    )
    assert code == 0, peer
    peer_tree = peer["goal_acceptance_contract"]["acceptance_tree"]
    if peer_operation == "evaluate-tree":
        assert peer_tree["digest"] == insp2["goal_acceptance_contract"]["acceptance_tree"]["digest"]
        assert peer_tree["gates"][0]["verdict"] == "failed"
    unblock.write_text("1", encoding="utf-8")
    out2, err2 = run_proc2.communicate(timeout=30)
    assert run_proc2.returncode != 0, f"{out2}\n{err2}"
    res2 = json.loads(out2)
    assert res2["ok"] is False
    assert res2.get("error_code") == "goal_acceptance_provider_revision_mismatch"
    assert "goal_acceptance_provider_revision_mismatch" in str(res2["error"])
    code, latest = _run_cli(repo_root, home, *base_opts, "goal-acceptance", "inspect", "--goal-id", "concurrent-sqlite-goal")
    assert code == 0, latest
    assert latest["goal_acceptance_contract"]["acceptance_tree"] == peer_tree


def test_v2_suite_discovery_preserves_distinct_relative_paths_on_short_id_collision(tmp_path: Path) -> None:
    from loopx.capabilities.machine_configuration.verify_tree_packs import (
        build_mounted_verify_tree_explorer,
    )

    repo_root = Path(__file__).resolve().parents[2]
    home = tmp_path / "home"
    home.mkdir()
    runtime = home / ".loopx"
    project = tmp_path / "proj"
    (project / "tests" / "verify_tree").mkdir(parents=True)
    registry = project / ".loopx" / "registry.json"
    base_opts = ("--registry", str(registry), "--runtime-root", str(runtime))
    code, boot = _run_cli(
        repo_root, home, *base_opts, "bootstrap",
        "--project", str(project), "--goal-id", "v2-collision-goal",
        "--objective", "Verify colliding v2 suite IDs preserve distinct relative paths",
    )
    assert code == 0, boot

    ext_repo = tmp_path / "mounted-v2-collision-repo"
    sdir = ext_repo / "packs" / "v2-pack" / "suites"
    sdir.mkdir(parents=True)
    (sdir / "test_parser.py").write_text("def test_p1():\n    assert True\n", encoding="utf-8")
    (sdir / "test_parser_tree.py").write_text("def test_p2():\n    assert 2 == 2\n", encoding="utf-8")
    (sdir / "test_other.py").write_text("def test_o():\n    assert 3 == 3\n", encoding="utf-8")
    (ext_repo / "packs" / "v2-pack" / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "domain_verify_tree_pack_manifest_v2",
                "pack_id": "v2-pack",
                "tier": "L2_private_deep",
                "suite_discovery": {"dir": "suites", "pattern": "test_*.py"},
            }
        ),
        encoding="utf-8",
    )

    mc_doc = tmp_path / "mc_v2_collision.json"
    mc_doc.write_text(
        json.dumps(
            {
                "schema_version": "verify_tree_packs_machine_configuration_v0",
                "packs": [
                    {
                        "pack_id": "v2-pack",
                        "repository": "example-org/private-verify-trees",
                        "local_path": str(ext_repo),
                        "access_mode": "read_write_pr",
                        "tiers": ["L2_private_deep"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    code, preview = _run_cli(
        repo_root, home, *base_opts, "machine-config", "preview",
        "--namespace", "verify_tree_packs", "--config-json", str(mc_doc),
    )
    assert code == 0, preview
    code, applied = _run_cli(
        repo_root, home, *base_opts, "machine-config", "apply",
        "--namespace", "verify_tree_packs", "--config-json", str(mc_doc),
        "--expected-plan-revision", str(preview["plan_revision"]), "--execute",
    )
    assert code == 0, applied

    explorer1 = build_mounted_verify_tree_explorer(runtime, repo_root=project, include_local_suites=True)
    suites1 = explorer1["external_packs"][0]["suites"]
    assert [s["path"] for s in suites1] == [
        "suites/test_other.py",
        "suites/test_parser.py",
        "suites/test_parser_tree.py",
    ]
    assert [s["id"] for s in suites1] == ["other", "parser", "parser"]
    assert len({s["sha256_short"] for s in suites1}) == 3

    (sdir / "test_parser.py").unlink()
    (sdir / "test_a.py").write_text("def test_a():\n    assert 4 == 4\n", encoding="utf-8")
    explorer2 = build_mounted_verify_tree_explorer(runtime, repo_root=project, include_local_suites=True)
    suites2 = explorer2["external_packs"][0]["suites"]
    assert [s["path"] for s in suites2] == [
        "suites/test_a.py",
        "suites/test_other.py",
        "suites/test_parser_tree.py",
    ]
    assert [s["id"] for s in suites2] == ["a", "other", "parser"]
