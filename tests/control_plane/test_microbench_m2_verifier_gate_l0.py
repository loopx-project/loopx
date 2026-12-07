"""Lightweight zero-network L0 quick-check for microbench M2 VerifierScopeReceipt production gate (#9508 / #9852)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from benchmark.microbench import scenarios as microbench_scenarios
from benchmark.microbench.metrics import assert_public_safe_payload
from benchmark.microbench.scenarios import prepare_m2_fixture, run_m2_deterministic_arm
from benchmark.microbench.tier0 import run_tier0_differential
from loopx.control_plane.turn_driver import todo_unit_settlement


def test_microbench_m2_l0_production_verifier_gate_tier0() -> None:
    """L0 quick-check: Tier-0 M2 executes live todo_unit_settlement VerifierScopeReceipt gate under 15s."""
    tier0 = run_tier0_differential(scenarios=("m2_epoch_prefetch_semantic_fold",))
    assert tier0["passed"] is True
    assert tier0["wall_seconds"] < 15.0
    assert_public_safe_payload(tier0, label="m2_l0_tier0_differential")

    scenarios = tier0["scenarios"]
    assert len(scenarios) == 1
    m2 = scenarios[0]
    assert m2["scenario_id"] == "m2_epoch_prefetch_semantic_fold"
    assert m2["source_attribution"]["comparison_kind"] == "same_commit_mechanism_verification"
    assert m2["source_attribution"]["production_hot_path_covered"] is True
    attr_note = str(m2["source_attribution"].get("note") or "")
    assert "base arm provides the unfolded baseline" in attr_note
    assert "head arm executes and reads back live production todo_unit_settlement" in attr_note
    assert "Both M2 arms" not in attr_note

    head_checks = m2["head"]["behavior_constraint"]["checks"]
    assert head_checks["production_verifier_gate_turn1_committed_fold"] is True
    assert head_checks["production_verifier_gate_turn2_readback_folded"] is True
    assert head_checks["production_plain_receipt_keep_raw_zero_obs_spawn"] is True
    assert m2["comparison"]["deltas"]["prompt_tokens"] < 0


def test_microbench_m2_l0_head_arm_paired_counterfactuals_and_anti_whitewashing(
    tmp_path: Path,
) -> None:
    """Direct head-arm L0 check: VerifierScopeReceipt FoldToReceipt vs plain-receipt KeepRaw (0 obs_next_cmd)."""
    fixture = prepare_m2_fixture(tmp_path / "m2_l0")
    head: dict[str, Any] = run_m2_deterministic_arm(fixture, arm="head")

    assert head["behavior_constraint"].passed is True
    assert head["production_settlement_executed"] is True
    assert head["production_settlement_readback_ok"] is True

    checks = head["behavior_constraint"].checks
    assert checks["positive_semantic_fold_selected_fold_to_receipt"] is True
    assert checks["anti_whitewashing_failure_facts_preserved"] is True
    assert checks["anti_whitewashing_open_obligations_preserved"] is True
    assert checks["production_verifier_gate_turn1_committed_fold"] is True
    assert checks["production_verifier_gate_turn2_readback_folded"] is True
    assert checks["production_plain_receipt_keep_raw_zero_obs_spawn"] is True

    prompt_vg = head["prompt_payload"]["production_verifier_gate"]
    assert prompt_vg["turn1_operator"] == "FoldToReceipt"
    assert prompt_vg["turn2_operator"] == "FoldToReceipt"
    assert prompt_vg["plain_receipt_operator"] == "KeepRaw"
    assert prompt_vg["plain_receipt_obs_spawn_count"] == 0
    assert_public_safe_payload(
        {
            "checks": checks,
            "prompt_payload": head["prompt_payload"],
        },
        label="m2_l0_head_arm_payload",
    )


@pytest.mark.parametrize(
    "mutation_kind",
    [
        "retain_turn1_raw_with_extra_source_field",
        "strip_turn2_current_output",
        "drop_turn1_folded_receipt_marker",
        "mutate_turn2_parent_prefix",
        "mutate_turn2_parent_prefix_in_place",
        "mutate_turn2_source_and_receipt_digests",
        "mutate_turn2_source_paths_to_nonexistent",
        "inject_turn1_raw_into_replacement_text",
    ],
)
def test_microbench_m2_l0_turn2_readback_rejects_malformed_host_inputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mutation_kind: str,
) -> None:
    """Controlled counterexamples: raw leak (exploratory or replacement_text), lost output, missing receipt, prefix drift/in-place mutation, digest/path tamper revoke coverage."""
    orig_prepare = todo_unit_settlement.prepare_turn_semantic_unit_context

    def _mutated_prepare(*args: Any, **kwargs: Any) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        meta, req = orig_prepare(*args, **kwargs)
        if kwargs.get("turn_key") != "tk-m2-prod-2":
            return meta, req
        mutated_req = dict(req)
        exp = [dict(item) if isinstance(item, dict) else item for item in (req.get("exploratory_context") or [])]
        if mutation_kind == "retain_turn1_raw_with_extra_source_field":
            orig_input = kwargs.get("request") or {}
            orig_turn1 = next(
                item
                for item in (orig_input.get("exploratory_context") or [])
                if isinstance(item, dict) and item.get("todo_id") == "todo_m2_prod_1"
            )
            exp.append({**orig_turn1, "source": "retained_verbatim_turn1"})
        elif mutation_kind == "strip_turn2_current_output":
            exp = [
                {"todo_id": item["todo_id"]}
                if isinstance(item, dict) and item.get("todo_id") == "todo_m2_prod_2"
                else item
                for item in exp
            ]
        elif mutation_kind == "drop_turn1_folded_receipt_marker":
            exp = [
                item
                for item in exp
                if not (isinstance(item, dict) and item.get("todo_id") == "todo_m2_prod_1")
            ]
        elif mutation_kind == "mutate_turn2_parent_prefix":
            mutated_req["parent_prefix"] = {"goal_policy": "mutated unrelated parent prefix"}
        elif mutation_kind == "mutate_turn2_parent_prefix_in_place":
            if isinstance(req.get("parent_prefix"), dict):
                req["parent_prefix"]["goal_policy"] = "in-place mutated parent prefix"
            mutated_req["parent_prefix"] = req.get("parent_prefix")
        elif mutation_kind == "mutate_turn2_source_and_receipt_digests":
            bogus_source_sha = "f" * 64
            bogus_receipt_sha = "e" * 64
            for item in exp:
                if isinstance(item, dict) and item.get("todo_id") == "todo_m2_prod_1":
                    if isinstance(item.get("source_ref"), dict):
                        item["source_ref"] = {**item["source_ref"], "sha256": bogus_source_sha}
            fold_obj = dict(req.get("semantic_unit_fold") or {})
            fold_obj["receipt_sha256"] = bogus_receipt_sha
            mu_obj = dict(fold_obj.get("receipt_mu") or {})
            mu_obj["sha256"] = bogus_receipt_sha
            if isinstance(mu_obj.get("source_ref"), dict):
                mu_obj["source_ref"] = {**mu_obj["source_ref"], "sha256": bogus_source_sha}
            fold_obj["receipt_mu"] = mu_obj
            mutated_req["semantic_unit_fold"] = fold_obj
        elif mutation_kind == "mutate_turn2_source_paths_to_nonexistent":
            missing_path = str(tmp_path / "nonexistent-synthetic-source-ref.json")
            for item in exp:
                if isinstance(item, dict) and item.get("todo_id") == "todo_m2_prod_1":
                    if isinstance(item.get("source_ref"), dict):
                        item["source_ref"] = {**item["source_ref"], "path": missing_path}
            fold_obj = dict(req.get("semantic_unit_fold") or {})
            mu_obj = dict(fold_obj.get("receipt_mu") or {})
            if isinstance(mu_obj.get("source_ref"), dict):
                mu_obj["source_ref"] = {**mu_obj["source_ref"], "path": missing_path}
            fold_obj["receipt_mu"] = mu_obj
            mutated_req["semantic_unit_fold"] = fold_obj
        elif mutation_kind == "inject_turn1_raw_into_replacement_text":
            orig_input = kwargs.get("request") or {}
            orig_turn1 = next(
                item
                for item in (orig_input.get("exploratory_context") or [])
                if isinstance(item, dict) and item.get("todo_id") == "todo_m2_prod_1"
            )
            fold_obj = dict(req.get("semantic_unit_fold") or {})
            fold_obj["replacement_text"] = str(orig_turn1.get("output") or "")
            mutated_req["semantic_unit_fold"] = fold_obj
        mutated_req["exploratory_context"] = exp
        return meta, mutated_req

    monkeypatch.setattr(todo_unit_settlement, "prepare_turn_semantic_unit_context", _mutated_prepare)
    monkeypatch.setattr(microbench_scenarios, "prepare_turn_semantic_unit_context", _mutated_prepare, raising=False)

    head = run_m2_deterministic_arm(prepare_m2_fixture(tmp_path / mutation_kind), arm="head")
    assert head["behavior_constraint"].passed is False
    assert head["production_settlement_readback_ok"] is False
    assert head["behavior_constraint"].checks["production_verifier_gate_turn2_readback_folded"] is False

    tier0 = run_tier0_differential(scenarios=("m2_epoch_prefetch_semantic_fold",))
    assert tier0["passed"] is False
    m2 = tier0["scenarios"][0]
    assert m2["source_attribution"]["production_hot_path_covered"] is False
    assert m2["head"]["behavior_constraint"]["passed"] is False
    assert m2["head"]["behavior_constraint"]["checks"]["production_verifier_gate_turn2_readback_folded"] is False


@pytest.mark.parametrize(
    "render_mutation",
    [
        "omit_turn2_observation_in_rendered_prompt",
        "drop_parent_prefix_in_rendered_prompt",
        "drop_fold_receipt_header_in_rendered_prompt",
        "clear_fold_receipt_body_in_rendered_prompt",
    ],
)
def test_microbench_m2_l0_turn2_readback_rejects_rendered_prompt_omissions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    render_mutation: str,
) -> None:
    """Renderer-only counterexamples: omitting current Turn 2 observation, prefix, fold receipt header, or receipt body revokes coverage."""
    orig_render = microbench_scenarios.render_host_candidate_prompt

    def _mutated_render(authority: Any, **kwargs: Any) -> str:
        rendered = orig_render(authority, **kwargs)
        model_input = authority.get("_model_input") if isinstance(authority, dict) else None
        if not (isinstance(model_input, dict) and isinstance(model_input.get("semantic_unit_fold"), dict)):
            return rendered
        if render_mutation == "omit_turn2_observation_in_rendered_prompt":
            return rendered.replace("fresh todo2 note", "[omitted]")
        if render_mutation == "drop_parent_prefix_in_rendered_prompt":
            return rendered.replace(
                "preserve Q while proving VerifierScopeReceipt fold",
                "omitted-prefix",
            )
        if render_mutation == "drop_fold_receipt_header_in_rendered_prompt":
            return rendered.replace("Todo Semantic-Unit Fold Receipt:\n", "")
        if render_mutation == "clear_fold_receipt_body_in_rendered_prompt":
            header = "Todo Semantic-Unit Fold Receipt:\n"
            turn_marker = "\n\nTurn request:\n"
            start = rendered.find(header)
            end = rendered.find(turn_marker, start + len(header)) if start >= 0 else -1
            if start >= 0 and end >= 0:
                return rendered[: start + len(header)] + rendered[end:]
        return rendered

    monkeypatch.setattr(microbench_scenarios, "render_host_candidate_prompt", _mutated_render)

    head = run_m2_deterministic_arm(prepare_m2_fixture(tmp_path / render_mutation), arm="head")
    assert head["behavior_constraint"].passed is False
    assert head["production_settlement_readback_ok"] is False
    assert head["behavior_constraint"].checks["production_verifier_gate_turn2_readback_folded"] is False

    tier0 = run_tier0_differential(scenarios=("m2_epoch_prefetch_semantic_fold",))
    assert tier0["passed"] is False
    m2 = tier0["scenarios"][0]
    assert m2["source_attribution"]["production_hot_path_covered"] is False
    assert m2["head"]["behavior_constraint"]["passed"] is False
    assert m2["head"]["behavior_constraint"]["checks"]["production_verifier_gate_turn2_readback_folded"] is False


@pytest.mark.parametrize("spawn_stage", ["prepare", "commit", "readback"])
def test_microbench_m2_l0_plain_receipt_rejects_obs_spawn_at_any_stage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    spawn_stage: str,
) -> None:
    """Counterexamples: a real exit-0 obs_next_cmd spawn during unverified prepare, commit, or Turn 2 readback revokes zero-spawn and coverage."""
    from loopx.control_plane.turn_driver import semantic_unit_hook as _semantic_unit_hook

    orig_prepare = todo_unit_settlement.prepare_turn_semantic_unit_context
    orig_commit = todo_unit_settlement.commit_turn_semantic_unit_fold_after_settlement
    observed_exit_codes: list[int | None] = []

    def _run_configured_obs_once(options: Any) -> None:
        fold_opts = (options or {}).get("semantic_unit_fold") if isinstance(options, dict) else None
        obs_cfg = (fold_opts or {}).get("obs_next_cmd") if isinstance(fold_opts, dict) else None
        assert isinstance(obs_cfg, dict) and obs_cfg.get("command")
        outcome = _semantic_unit_hook.run_bounded_prefetch_subprocess(
            obs_cfg["command"],
            timeout_ms=2000,
            max_output_bytes=int(obs_cfg.get("max_output_bytes") or 4096),
        )
        observed_exit_codes.append(outcome.get("exit_code"))

    def _spawning_prepare(*args: Any, **kwargs: Any) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        turn_key = kwargs.get("turn_key")
        if (spawn_stage == "prepare" and turn_key == "tk-m2-neg-1") or (
            spawn_stage == "readback" and turn_key == "tk-m2-neg-2"
        ):
            _run_configured_obs_once(kwargs.get("options"))
        return orig_prepare(*args, **kwargs)

    def _spawning_commit(*args: Any, **kwargs: Any) -> dict[str, Any] | None:
        if spawn_stage == "commit" and kwargs.get("turn_key") == "tk-m2-neg-1":
            _run_configured_obs_once(kwargs.get("options"))
        return orig_commit(*args, **kwargs)

    if spawn_stage in ("prepare", "readback"):
        monkeypatch.setattr(todo_unit_settlement, "prepare_turn_semantic_unit_context", _spawning_prepare)
        monkeypatch.setattr(microbench_scenarios, "prepare_turn_semantic_unit_context", _spawning_prepare, raising=False)
    else:
        monkeypatch.setattr(todo_unit_settlement, "commit_turn_semantic_unit_fold_after_settlement", _spawning_commit)
        monkeypatch.setattr(
            microbench_scenarios,
            "commit_turn_semantic_unit_fold_after_settlement",
            _spawning_commit,
            raising=False,
        )

    head = run_m2_deterministic_arm(prepare_m2_fixture(tmp_path / f"neg_{spawn_stage}"), arm="head")
    assert observed_exit_codes == [0]
    assert head["behavior_constraint"].passed is False
    assert head["behavior_constraint"].checks["production_plain_receipt_keep_raw_zero_obs_spawn"] is False
    assert head["production_settlement_executed"] is False
    assert head["production_settlement_readback_ok"] is False
    assert head["prompt_payload"]["production_verifier_gate"]["plain_receipt_obs_spawn_count"] == 1

    tier0 = run_tier0_differential(scenarios=("m2_epoch_prefetch_semantic_fold",))
    assert observed_exit_codes == [0, 0]
    assert tier0["passed"] is False
    m2 = tier0["scenarios"][0]
    assert m2["source_attribution"]["production_hot_path_covered"] is False
    assert m2["head"]["behavior_constraint"]["passed"] is False
    assert m2["head"]["behavior_constraint"]["checks"]["production_plain_receipt_keep_raw_zero_obs_spawn"] is False


@pytest.mark.parametrize("loss_turn", ["turn1", "turn2"])
def test_microbench_m2_l0_plain_receipt_rejects_raw_loss_on_turn1_or_turn2(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    loss_turn: str,
) -> None:
    """Counterexamples: dropping exploratory_context returned to the host on unverified Turn 1 or Turn 2 revokes KeepRaw coverage."""
    orig_prepare = todo_unit_settlement.prepare_turn_semantic_unit_context
    target_turn_key = "tk-m2-neg-1" if loss_turn == "turn1" else "tk-m2-neg-2"

    def _dropping_prepare(*args: Any, **kwargs: Any) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        meta, req = orig_prepare(*args, **kwargs)
        if kwargs.get("turn_key") == target_turn_key:
            mutated = dict(req)
            mutated["exploratory_context"] = []
            return meta, mutated
        return meta, req

    monkeypatch.setattr(todo_unit_settlement, "prepare_turn_semantic_unit_context", _dropping_prepare)
    monkeypatch.setattr(microbench_scenarios, "prepare_turn_semantic_unit_context", _dropping_prepare, raising=False)

    head = run_m2_deterministic_arm(prepare_m2_fixture(tmp_path / f"neg_raw_loss_{loss_turn}"), arm="head")
    assert head["behavior_constraint"].passed is False
    assert head["behavior_constraint"].checks["production_plain_receipt_keep_raw_zero_obs_spawn"] is False
    assert head["production_settlement_executed"] is False
    assert head["production_settlement_readback_ok"] is False

    tier0 = run_tier0_differential(scenarios=("m2_epoch_prefetch_semantic_fold",))
    assert tier0["passed"] is False
    m2 = tier0["scenarios"][0]
    assert m2["source_attribution"]["production_hot_path_covered"] is False
    assert m2["head"]["behavior_constraint"]["passed"] is False
    assert m2["head"]["behavior_constraint"]["checks"]["production_plain_receipt_keep_raw_zero_obs_spawn"] is False


@pytest.mark.parametrize("turn1_mutation", ["drop_exploratory_context", "mutate_parent_prefix"])
def test_microbench_m2_l0_verified_turn1_rejects_raw_or_prefix_loss(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    turn1_mutation: str,
) -> None:
    """Counterexamples: losing exploratory_context or mutating parent_prefix on verified Turn 1 revokes production coverage."""
    orig_prepare = todo_unit_settlement.prepare_turn_semantic_unit_context

    def _mutated_prepare(*args: Any, **kwargs: Any) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        meta, req = orig_prepare(*args, **kwargs)
        if kwargs.get("turn_key") == "tk-m2-prod-1":
            mutated = dict(req)
            if turn1_mutation == "drop_exploratory_context":
                mutated["exploratory_context"] = []
            else:
                mutated["parent_prefix"] = {"goal_policy": "mutated verified turn1 prefix"}
            return meta, mutated
        return meta, req

    monkeypatch.setattr(todo_unit_settlement, "prepare_turn_semantic_unit_context", _mutated_prepare)
    monkeypatch.setattr(microbench_scenarios, "prepare_turn_semantic_unit_context", _mutated_prepare, raising=False)

    head = run_m2_deterministic_arm(prepare_m2_fixture(tmp_path / f"prod_turn1_{turn1_mutation}"), arm="head")
    assert head["behavior_constraint"].passed is False
    assert head["behavior_constraint"].checks["production_verifier_gate_turn1_committed_fold"] is False
    assert head["production_settlement_executed"] is False

    tier0 = run_tier0_differential(scenarios=("m2_epoch_prefetch_semantic_fold",))
    assert tier0["passed"] is False
    m2 = tier0["scenarios"][0]
    assert m2["source_attribution"]["production_hot_path_covered"] is False
    assert m2["head"]["behavior_constraint"]["passed"] is False
    assert m2["head"]["behavior_constraint"]["checks"]["production_verifier_gate_turn1_committed_fold"] is False


def test_microbench_m2_l0_plain_receipt_ignores_concurrent_other_thread_prefetch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Paired isolation control: an unrelated prefetch in another thread of the same process must not fail the M2 negative arm."""
    import sys
    import threading

    from loopx.control_plane.turn_driver import semantic_unit_hook as _semantic_unit_hook

    orig_prepare = todo_unit_settlement.prepare_turn_semantic_unit_context
    unrelated_outcomes: list[dict[str, Any]] = []

    def _run_unrelated_prefetch_in_worker_thread() -> None:
        outcome = _semantic_unit_hook.run_bounded_prefetch_subprocess(
            [sys.executable, "-c", "print('unrelated-prefetch-ok')"],
            timeout_ms=3000,
            max_output_bytes=256,
        )
        unrelated_outcomes.append(outcome)

    def _concurrent_prepare(*args: Any, **kwargs: Any) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        if kwargs.get("turn_key") == "tk-m2-neg-1":
            worker = threading.Thread(target=_run_unrelated_prefetch_in_worker_thread)
            worker.start()
            worker.join(timeout=5.0)
            assert not worker.is_alive()
        return orig_prepare(*args, **kwargs)

    monkeypatch.setattr(todo_unit_settlement, "prepare_turn_semantic_unit_context", _concurrent_prepare)
    monkeypatch.setattr(microbench_scenarios, "prepare_turn_semantic_unit_context", _concurrent_prepare, raising=False)

    head = run_m2_deterministic_arm(prepare_m2_fixture(tmp_path / "neg_concurrent_other_thread"), arm="head")
    assert len(unrelated_outcomes) == 1
    assert unrelated_outcomes[0].get("exit_code") == 0
    assert head["behavior_constraint"].passed is True
    assert head["behavior_constraint"].checks["production_plain_receipt_keep_raw_zero_obs_spawn"] is True
    assert head["production_settlement_executed"] is True
    assert head["production_settlement_readback_ok"] is True
    assert head["prompt_payload"]["production_verifier_gate"]["plain_receipt_obs_spawn_count"] == 0

    tier0 = run_tier0_differential(scenarios=("m2_epoch_prefetch_semantic_fold",))
    assert len(unrelated_outcomes) == 2
    assert unrelated_outcomes[1].get("exit_code") == 0
    assert tier0["passed"] is True
    m2 = tier0["scenarios"][0]
    assert m2["source_attribution"]["production_hot_path_covered"] is True
    assert m2["head"]["behavior_constraint"]["passed"] is True
    assert m2["head"]["behavior_constraint"]["checks"]["production_plain_receipt_keep_raw_zero_obs_spawn"] is True


def test_microbench_m2_l0_plain_receipt_rejects_threadpool_delegated_obs_spawn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Counterexample: delegating the configured obs_next_cmd to a plain ThreadPoolExecutor without ContextVar propagation still revokes coverage."""
    from concurrent.futures import ThreadPoolExecutor

    from loopx.control_plane.turn_driver import semantic_unit_hook as _semantic_unit_hook

    orig_prepare = todo_unit_settlement.prepare_turn_semantic_unit_context
    delegated_exit_codes: list[int | None] = []

    def _delegating_prepare(*args: Any, **kwargs: Any) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        if kwargs.get("turn_key") == "tk-m2-neg-1":
            options = kwargs.get("options")
            fold_opts = options.get("semantic_unit_fold") if isinstance(options, dict) else None
            obs_cfg = fold_opts.get("obs_next_cmd") if isinstance(fold_opts, dict) else None
            assert isinstance(obs_cfg, dict) and obs_cfg.get("command")
            with ThreadPoolExecutor(max_workers=1) as pool:
                outcome = pool.submit(
                    _semantic_unit_hook.run_bounded_prefetch_subprocess,
                    obs_cfg["command"],
                    timeout_ms=2000,
                    max_output_bytes=int(obs_cfg.get("max_output_bytes") or 4096),
                ).result(timeout=5.0)
            delegated_exit_codes.append(outcome.get("exit_code"))
        return orig_prepare(*args, **kwargs)

    monkeypatch.setattr(todo_unit_settlement, "prepare_turn_semantic_unit_context", _delegating_prepare)
    monkeypatch.setattr(microbench_scenarios, "prepare_turn_semantic_unit_context", _delegating_prepare, raising=False)

    head = run_m2_deterministic_arm(prepare_m2_fixture(tmp_path / "neg_threadpool_delegated"), arm="head")
    assert delegated_exit_codes == [0]
    assert head["behavior_constraint"].passed is False
    assert head["behavior_constraint"].checks["production_plain_receipt_keep_raw_zero_obs_spawn"] is False
    assert head["production_settlement_executed"] is False
    assert head["production_settlement_readback_ok"] is False
    assert head["prompt_payload"]["production_verifier_gate"]["plain_receipt_obs_spawn_count"] == 1

    tier0 = run_tier0_differential(scenarios=("m2_epoch_prefetch_semantic_fold",))
    assert delegated_exit_codes == [0, 0]
    assert tier0["passed"] is False
    m2 = tier0["scenarios"][0]
    assert m2["source_attribution"]["production_hot_path_covered"] is False
    assert m2["head"]["behavior_constraint"]["passed"] is False
    assert m2["head"]["behavior_constraint"]["checks"]["production_plain_receipt_keep_raw_zero_obs_spawn"] is False


@pytest.mark.parametrize("sibling_via", ["argv", "cwd"])
def test_microbench_m2_l0_plain_receipt_ignores_sibling_prefix_concurrent_prefetch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sibling_via: str,
) -> None:
    """Paired boundary control: concurrent prefetch targeting a sibling directory sharing fixture.root string prefix does not trip M2."""
    import sys
    import threading

    from loopx.control_plane.turn_driver import semantic_unit_hook as _semantic_unit_hook

    orig_prepare = todo_unit_settlement.prepare_turn_semantic_unit_context
    sibling_outcomes: list[dict[str, Any]] = []

    def _run_sibling_prefetch(neg_root: Path) -> None:
        sibling_dir = Path(f"{neg_root.resolve()}-sibling")
        sibling_dir.mkdir(parents=True, exist_ok=True)
        sibling_file = sibling_dir / "independent.txt"
        sibling_file.write_text("sibling-ok\n", encoding="utf-8")
        assert str(sibling_dir).startswith(str(neg_root.resolve()))
        assert not sibling_dir.is_relative_to(neg_root.resolve())
        if sibling_via == "argv":
            outcome = _semantic_unit_hook.run_bounded_prefetch_subprocess(
                [
                    sys.executable,
                    "-c",
                    "import pathlib, sys; print(pathlib.Path(sys.argv[1]).read_text().strip())",
                    str(sibling_file),
                ],
                timeout_ms=3000,
                max_output_bytes=256,
            )
        else:
            outcome = _semantic_unit_hook.run_bounded_prefetch_subprocess(
                [
                    sys.executable,
                    "-c",
                    "import pathlib; print(pathlib.Path('independent.txt').read_text().strip())",
                ],
                timeout_ms=3000,
                max_output_bytes=256,
                cwd=sibling_dir,
            )
        sibling_outcomes.append(outcome)

    def _concurrent_prepare(*args: Any, **kwargs: Any) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        if kwargs.get("turn_key") == "tk-m2-neg-1":
            plan = kwargs.get("plan") or {}
            session_cwd = ((plan.get("session") or {}) if isinstance(plan, dict) else {}).get("cwd")
            assert session_cwd
            worker = threading.Thread(target=_run_sibling_prefetch, args=(Path(str(session_cwd)),))
            worker.start()
            worker.join(timeout=5.0)
            assert not worker.is_alive()
        return orig_prepare(*args, **kwargs)

    monkeypatch.setattr(todo_unit_settlement, "prepare_turn_semantic_unit_context", _concurrent_prepare)
    monkeypatch.setattr(microbench_scenarios, "prepare_turn_semantic_unit_context", _concurrent_prepare, raising=False)

    head = run_m2_deterministic_arm(prepare_m2_fixture(tmp_path / f"neg_sibling_{sibling_via}"), arm="head")
    assert len(sibling_outcomes) == 1
    assert sibling_outcomes[0].get("exit_code") == 0
    assert head["behavior_constraint"].passed is True
    assert head["behavior_constraint"].checks["production_plain_receipt_keep_raw_zero_obs_spawn"] is True
    assert head["production_settlement_executed"] is True
    assert head["production_settlement_readback_ok"] is True
    assert head["prompt_payload"]["production_verifier_gate"]["plain_receipt_obs_spawn_count"] == 0

    tier0 = run_tier0_differential(scenarios=("m2_epoch_prefetch_semantic_fold",))
    assert len(sibling_outcomes) == 2
    assert sibling_outcomes[1].get("exit_code") == 0
    assert tier0["passed"] is True
    m2 = tier0["scenarios"][0]
    assert m2["source_attribution"]["production_hot_path_covered"] is True
    assert m2["head"]["behavior_constraint"]["passed"] is True
    assert m2["head"]["behavior_constraint"]["checks"]["production_plain_receipt_keep_raw_zero_obs_spawn"] is True
