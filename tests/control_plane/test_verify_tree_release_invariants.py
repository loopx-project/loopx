"""VerifyTree cross-machine release invariant suite across File and SQLite backends.

Exercises shipped production owners without fake stores or persistence mocks:
1. Boundary Todo text validation (`normalize_new_todo` and `update_goal_todo`) on File + SQLite.
2. Stale `task-lease` generation isolation (`acquire` -> `renew`/`transfer` CAS) with clean historical readback.
3. Basis-consistency context folding guard (`Stage-then-Swap` TS/Python owner + `VerifiedClose` basis digests -> `KeepRaw`).
4. Turn settlement, failed receipt repair and idempotent replay with File + SQLite Todo authority.
5. Multi-agent deferred-resume presentation-budget independence (no peer starvation) on File + SQLite.
6. Multi-agent peer-lane isolation against cross-peer unclaimed blocked successors on File + SQLite.
7. Executable TypeScript VerifyTree spine and anti-drift guard.
8. Canonical-checkout workspace_guard replan precedence and consecutive agent_workspace_repair bounce escalation on File + SQLite.
9. Bounded review of an unbound Vision without breaking causal waits or original Turn replay.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from math import ceil
from pathlib import Path
from typing import Any

import pytest

from loopx.control_plane.collaboration.action_store import ChatActionStore
from loopx.chat.actions import ChatActionService
from loopx.control_plane.coordination.local_authority import (
    LocalCoordinationAuthorityRejection,
    read_canonical_todos_if_promoted,
)
from loopx.control_plane.coordination.runtime_shadow import (
    build_todo_runtime_shadow_projection,
)
from loopx.control_plane.effect_runtime import restart_effect_runtime
from loopx.control_plane.goals.acceptance import inspect_goal_acceptance
from loopx.control_plane.quota.turn_envelope import (
    build_semantic_unit_fold_swap,
    plan_next_turn_semantic_unit_fold_projection,
    record_semantic_unit_anchor,
)
from loopx.control_plane.testing.canary_harness import run_json_cli_result
from loopx.control_plane.todos.contract import format_todo_metadata_line
from loopx.control_plane.todos.text import normalize_new_todo
from loopx.control_plane.turn_driver import load_turn_journal, turn_journal_path
from loopx.control_plane.turn_driver.todo_unit_settlement import (
    _covered_exploratory_digests,
    compute_turn_parent_prefix_digest,
)
from loopx.control_plane.work_items.task_lease import (
    TaskLeaseError,
    acquire_task_lease,
    inspect_task_lease,
    renew_task_lease,
    transfer_task_lease,
)
from loopx.quota import spend_quota_slot
from loopx.rollout_event_log import load_rollout_events, rollout_event_log_path
from loopx.todos import complete_goal_todo, list_goal_todos, update_goal_todo
from tests.capabilities.test_pr_wait_observation import _invoke_turn
from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_authority,
    initialize_canonical_source_fixture,
    managed_module_sqlite_runtime,
    read_fixture_todos,
    run_json_cli_inprocess,
)
from tests.test_loopx_turn_codex_cli import _fake_codex
from tests.test_loopx_turn_driver import _write_live_fixture

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory: pytest.TempPathFactory):
    """Share the worker's Effect process, never a case's registry or authority."""
    with managed_module_sqlite_runtime(tmp_path_factory, "verify-tree-release"):
        # A stdio process can predate this module's SQLite settings.
        restart_effect_runtime(wait_for_exit=True)
        try:
            yield
        finally:
            restart_effect_runtime(wait_for_exit=True)


def _setup_canonical_todo_workspace(
    tmp_path: Path,
    *,
    provider: str,
    handoff_mode: str = "soft_claim",
) -> tuple[Path, Path, Path]:
    project = tmp_path / "project"
    runtime = tmp_path / "runtime"
    state = project / ".codex/goals/goal-verify/ACTIVE_GOAL_STATE.md"
    state.parent.mkdir(parents=True)
    rows = "\n".join(
        "- [ ] "
        + text
        + "\n"
        + format_todo_metadata_line(
            todo_id=todo_id,
            status="open",
            task_class="advancement_task",
            claimed_by=owner,
            note="Preserved baseline note",
        )
        for todo_id, text, owner in (
            ("todo_target", "Baseline verification task", "agent-a"),
            ("todo_other", "Unrelated peer task", "agent-b"),
        )
    )
    state.write_text(
        "# Goal\n\n## User Todo / Owner Review Reading Queue\n\n"
        "## Agent Todo\n\n"
        + rows
        + "\n\n## Completed Work Archive\n",
        encoding="utf-8",
    )
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "common_runtime_root": str(runtime),
                "goals": [
                    {
                        "id": "goal-verify",
                        "status": "active",
                        "repo": str(project),
                        "state_file": ".codex/goals/goal-verify/ACTIVE_GOAL_STATE.md",
                        "coordination": {
                            "handoff_mode": handoff_mode,
                            "registered_agents": ["agent-a", "agent-b"],
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    todos = read_fixture_todos(state)
    projection = build_todo_runtime_shadow_projection(
        goal_id="goal-verify",
        todos=todos,
        handoff_mode=handoff_mode,
    )
    initialize_canonical_authority(
        runtime,
        "goal-verify",
        projection,
        state_path=state,
        provider=provider,
    )
    state.unlink()
    return registry, runtime, state


def _canonical_records(registry: Path) -> dict[str, dict[str, Any]]:
    return {
        item["todo_id"]: item
        for item in list_goal_todos(registry_path=registry, goal_id="goal-verify")["todos"]
    }


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_verify_tree_metric_evidence_requires_the_current_owner_threshold(
    tmp_path: Path,
    provider: str,
) -> None:
    registry, runtime, _ = _setup_canonical_todo_workspace(tmp_path, provider=provider)
    project = tmp_path / "project"
    report = project / "metric.json"
    report.write_text(json.dumps({"control_plane_tax_ratio": "0.04"}), encoding="utf-8")
    declaration = tmp_path / "acceptance.json"

    def cli(*args: str) -> tuple[int, dict[str, Any]]:
        return run_json_cli_result(
            "goal-acceptance", *args, "--goal-id", "goal-verify",
            registry_path=registry, runtime_root=runtime,
        )

    def propose_limit(limit_percent: int) -> None:
        checker = project / f"check_tax_{limit_percent}_percent.py"
        checker.write_text(
            "import json\n"
            "from decimal import Decimal\n"
            "from pathlib import Path\n"
            "report = json.loads(Path('metric.json').read_text())\n"
            "observed = Decimal(report['control_plane_tax_ratio'])\n"
            f"maximum = Decimal({limit_percent}) / 100\n"
            "raise SystemExit(0 if observed.is_finite() and 0 <= observed <= maximum else 1)\n",
            encoding="utf-8",
        )
        declaration.write_text(json.dumps({
            "scope": {"kind": "selected_work", "todo_ids": ["todo_target"]},
            "objective": "Keep the control-plane tax within the accepted limit",
            "non_goals": [],
            "bindings": [{"todo_id": "todo_target", "criterion_ids": ["tax"]}],
            "criteria": [{
                "id": "tax", "description": "Check the measured control-plane tax",
                "validation_argv": ["loopx:python", checker.name],
                "validation_timeout_seconds": 5,
                "validation_files": [{"path": checker.name, "sha256": hashlib.sha256(checker.read_bytes()).hexdigest()}],
                "oracle": {"kind": "owner_pinned_oracle", "source_id": "verify-tree-tax",
                           "input_refs": [], "output_refs": [report.name]},
            }],
        }), encoding="utf-8")

    code, initial = cli("inspect")
    assert code == 0, initial
    propose_limit(5)
    code, configured = cli("configure", "--document", str(declaration),
                           "--expected-provider-revision", initial["provider_revision"], "--execute")
    assert code == 0, configured
    code, accepted = cli("verify", "--execute")
    assert code == 0 and accepted["checks_passed"], accepted
    first = accepted["goal_acceptance_contract"]
    assert first["criteria"][0]["oracle"]["state"] == "current"
    first_evidence = first["verification"]["results"][0]["oracle_evidence"]
    assert first_evidence["output_versions"] == [{
        "ref": report.name, "sha256": hashlib.sha256(report.read_bytes()).hexdigest(),
    }]

    propose_limit(3)
    code, prepared = cli("prepare", "--document", str(declaration), "--agent-id", "agent-a",
                         "--operation-id", "tighten-tax-limit", "--execute")
    assert code == 0 and prepared["prepared"] and not prepared["executed"], prepared
    assert cli("inspect")[1]["goal_acceptance_contract"] == first
    service = ChatActionService(store=ChatActionStore(runtime / "chat" / "actions"), registry_path=registry)
    applied = service.apply(prepared["proposal"]["proposal_id"])["proposal"]
    assert applied["status"] == "applied" and applied["receipt"]["checks_passed"] is False
    code, current = cli("inspect")
    assert code == 0, current
    contract = current["goal_acceptance_contract"]
    assert contract["revision"] == first["revision"] + 1 and contract["digest"] != first["digest"]
    assert contract["criteria"][0]["oracle"]["state"] == "failed"
    assert contract["verification"]["contract_revision"] == contract["revision"]
    assert contract["verification"]["results"][0]["passed"] is False

    propose_limit(10)
    code, denied = cli("configure", "--document", str(declaration), "--agent-id", "agent-a",
                       "--expected-provider-revision", current["provider_revision"], "--execute")
    assert code != 0, denied
    assert cli("inspect")[1]["goal_acceptance_contract"] == contract

    report.write_text(json.dumps({"control_plane_tax_ratio": "0.03"}), encoding="utf-8")
    code, qualified = cli("verify", "--execute")
    assert code == 0 and qualified["checks_passed"], qualified
    latest = qualified["goal_acceptance_contract"]
    evidence = latest["verification"]["results"][0]["oracle_evidence"]
    assert latest["revision"] == latest["verification"]["contract_revision"] == contract["revision"]
    assert latest["criteria"][0]["oracle"]["state"] == "current"
    assert evidence["source_digest"] != first_evidence["source_digest"]
    assert evidence["output_versions"] == [{
        "ref": report.name, "sha256": hashlib.sha256(report.read_bytes()).hexdigest(),
    }]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_verify_tree_boundary_text_validation_preserves_canonical_state(
    tmp_path: Path,
    provider: str,
) -> None:
    registry, runtime, state = _setup_canonical_todo_workspace(
        tmp_path, provider=provider
    )
    assert normalize_new_todo("  Verify\u2003tree   task  ") == "Verify tree task"
    with pytest.raises(ValueError, match="todo text must not be empty"):
        normalize_new_todo("  \t\u2003\n ")

    before_list = list_goal_todos(registry_path=registry, goal_id="goal-verify")
    before_canonical = read_canonical_todos_if_promoted(
        runtime_root=runtime, goal_id="goal-verify"
    )
    assert before_canonical is not None

    for invalid_text in (123, ["Verify tree"], {"text": "Verify tree"}, b"bytes", True, "   \t\n"):
        with pytest.raises((TypeError, ValueError, AttributeError)):
            normalize_new_todo(invalid_text)  # type: ignore[arg-type]
        with pytest.raises((TypeError, ValueError, AttributeError)):
            update_goal_todo(
                registry_path=registry,
                goal_id="goal-verify",
                todo_id="todo_target",
                agent_id="agent-a",
                text=invalid_text,  # type: ignore[arg-type]
                update_operation_id="reject-invalid-text",
            )
        assert (
            list_goal_todos(registry_path=registry, goal_id="goal-verify")["todos"]
            == before_list["todos"]
        )
        assert (
            read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-verify")
            == before_canonical
        )
        assert not state.exists()

    applied = update_goal_todo(
        registry_path=registry,
        goal_id="goal-verify",
        todo_id="todo_target",
        agent_id="agent-a",
        text="  Verify\u2003tree   task  ",
        update_operation_id="accept-normalized-text",
    )
    assert applied["ok"] is True
    records = _canonical_records(registry)
    assert records["todo_target"]["text"] == "Verify tree task"
    assert records["todo_other"] == next(
        row for row in before_list["todos"] if row["todo_id"] == "todo_other"
    )


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_verify_tree_stale_lease_generation_isolation(
    tmp_path: Path,
    provider: str,
) -> None:
    registry, runtime, state = _setup_canonical_todo_workspace(
        tmp_path, provider=provider, handoff_mode="hard_lease"
    )
    acquired = acquire_task_lease(
        registry_path=registry,
        runtime_root=runtime,
        goal_id="goal-verify",
        todo_id="todo_target",
        owner="agent-a",
        idempotency_key="lease-gen-1",
        ttl_seconds=600,
    )
    assert acquired["lease"]["version"] == 1
    assert acquired["lease"]["lease_epoch"] == 1

    renewed = renew_task_lease(
        registry_path=registry,
        runtime_root=runtime,
        goal_id="goal-verify",
        todo_id="todo_target",
        owner="agent-a",
        idempotency_key="lease-gen-1",
        expected_version=1,
        ttl_seconds=600,
    )
    assert renewed["lease"]["version"] == 2
    assert renewed["lease"]["lease_epoch"] == 1

    transferred = transfer_task_lease(
        registry_path=registry,
        runtime_root=runtime,
        goal_id="goal-verify",
        todo_id="todo_target",
        owner="agent-a",
        idempotency_key="lease-gen-1",
        new_owner="agent-b",
        new_idempotency_key="lease-gen-2",
        expected_version=2,
        ttl_seconds=600,
        transfer_claim=True,
    )
    assert transferred["lease"]["version"] == 3
    assert transferred["lease"]["lease_epoch"] == 2
    assert transferred["lease"]["owner"] == "agent-b"

    before_todos = _canonical_records(registry)
    before_state_bytes = state.read_bytes() if state.exists() else None
    before_lease = inspect_task_lease(
        registry_path=registry,
        runtime_root=runtime,
        goal_id="goal-verify",
        todo_id="todo_target",
    )
    assert before_lease["active"] is True
    assert before_lease["lease"]["version"] == 3

    with pytest.raises(TaskLeaseError) as stale_renew:
        renew_task_lease(
            registry_path=registry,
            runtime_root=runtime,
            goal_id="goal-verify",
            todo_id="todo_target",
            owner="agent-b",
            idempotency_key="lease-gen-2",
            expected_version=1,
            ttl_seconds=600,
        )
    assert stale_renew.value.code == "version_mismatch"

    with pytest.raises(TaskLeaseError) as stale_prev_owner_renew:
        renew_task_lease(
            registry_path=registry,
            runtime_root=runtime,
            goal_id="goal-verify",
            todo_id="todo_target",
            owner="agent-a",
            idempotency_key="lease-gen-1",
            expected_version=2,
            ttl_seconds=600,
        )
    assert stale_prev_owner_renew.value.code == "owner_conflicts_with_claim"

    # Historical idempotent replay of the earlier v1->v2 renew remains readable
    # without rolling back or advancing the current v3 generation.
    historical_replay = renew_task_lease(
        registry_path=registry,
        runtime_root=runtime,
        goal_id="goal-verify",
        todo_id="todo_target",
        owner="agent-a",
        idempotency_key="lease-gen-1",
        expected_version=1,
        ttl_seconds=600,
    )
    assert historical_replay["status"] == "replayed"
    assert historical_replay["idempotent"] is True
    assert historical_replay["lease"]["version"] == 2

    for actor, key, version, expected_update_code, expected_complete_code in (
        ("agent-a", "lease-gen-1", 1, "update_owner_mismatch", "claim_owner_mismatch"),
        ("agent-b", "lease-gen-1", 1, "lease_cas_mismatch", "lease_cas_mismatch"),
        ("agent-b", "lease-gen-2", 2, "version_mismatch", "version_mismatch"),
    ):
        with pytest.raises(LocalCoordinationAuthorityRejection) as stale_update:
            update_goal_todo(
                registry_path=registry,
                goal_id="goal-verify",
                todo_id="todo_target",
                agent_id=actor,
                note="Stale generation mutation must fail closed",
                task_lease_idempotency_key=key,
                task_lease_expected_version=version,
                update_operation_id=f"stale-update-{actor}-{key}-v{version}",
            )
        assert stale_update.value.code == expected_update_code

        with pytest.raises(LocalCoordinationAuthorityRejection) as stale_complete:
            complete_goal_todo(
                registry_path=registry,
                goal_id="goal-verify",
                todo_id="todo_target",
                agent_id=actor,
                task_lease_idempotency_key=key,
                task_lease_expected_version=version,
                completion_turn_key=f"stale-complete-{actor}-{key}-v{version}",
                evidence="Stale generation completion must fail closed",
                no_followup=True,
            )
        assert stale_complete.value.code == expected_complete_code

    assert _canonical_records(registry) == before_todos
    readback = inspect_task_lease(
        registry_path=registry,
        runtime_root=runtime,
        goal_id="goal-verify",
        todo_id="todo_target",
    )
    assert readback["lease"] == before_lease["lease"]
    assert (state.read_bytes() if state.exists() else None) == before_state_bytes

    completed = complete_goal_todo(
        registry_path=registry,
        goal_id="goal-verify",
        todo_id="todo_target",
        agent_id="agent-b",
        task_lease_idempotency_key="lease-gen-2",
        task_lease_expected_version=3,
        completion_turn_key="current-gen-complete",
        evidence="Completed under current lease generation.",
        no_followup=True,
    )
    assert completed["ok"] is True
    assert _canonical_records(registry)["todo_target"]["status"] == "done"
    released = inspect_task_lease(
        registry_path=registry,
        runtime_root=runtime,
        goal_id="goal-verify",
        todo_id="todo_target",
    )
    assert released["active"] is False
    assert released["lease"]["status"] == "released"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_verify_tree_basis_consistency_fold_guard_keeps_raw_on_mismatch(
    tmp_path: Path, provider: str,
) -> None:
    todo_id = "todo_fold"
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider, todo_id=todo_id)
    goal_id, agent_id = "loopx-turn-fixture", "codex-fixture"
    source_path = tmp_path / "unit-source.json"
    source_path.write_text('{"status":"done"}\n', encoding="utf-8")
    source_ref = {
        "path": str(source_path),
        "sha256": hashlib.sha256(source_path.read_bytes()).hexdigest(),
    }

    host_request = {
        "turn_envelope": {"schema_version": "loopx_turn_envelope_v0"},
        "parent_prefix": "Retain acceptance criteria and failure facts.",
        "exploratory_context": [
            {"todo_id": todo_id, "text": "exploratory trace " * 512}
        ],
    }
    prefix_digest = compute_turn_parent_prefix_digest(
        host_request,
        goal_id=goal_id,
        agent_id=agent_id,
        context_epoch="epoch-1",
        ignore_exploratory_todo_id=todo_id,
    )
    covered_digests = _covered_exploratory_digests(
        recorded_baseline=None, request=host_request, todo_id=todo_id
    )
    anchor = record_semantic_unit_anchor(
        todo_id=todo_id,
        turn_instance_id="turn-fold-1",
        anchor_step_index=2,
        anchor_surface_seq=4,
        prefix_digest=prefix_digest,
        context_epoch="epoch-1",
    )
    completion_receipt = {
        "todo_id": todo_id,
        "completion_receipt_id": "cqr_fold_1",
        "exit_code": 0,
        "sha256": "c" * 64,
        "failure_facts": [],
        "open_obligations": [],
        "source_ref": source_ref,
    }
    base_swap_kwargs = dict(
        enabled=True,
        anchor=anchor,
        todo_id=todo_id,
        turn_instance_id="turn-fold-1",
        context_epoch="epoch-1",
        prefix_digest=prefix_digest,
        now_step_index=8,
        now_surface_seq=16,
        completion_receipt=completion_receipt,
        baseline_tokens=1800,
        replacement_tokens=120,
        tokenizer={"name": "tiktoken", "encoding": "o200k_base"},
    )

    matched_fold = build_semantic_unit_fold_swap(**base_swap_kwargs)
    assert matched_fold["operator"] == "FoldToReceipt"
    assert matched_fold["preserves_prefix_kv"] is True
    assert matched_fold["preserves_raw_state"] is False

    latest_fold = {**matched_fold, "covered_exploratory_digests": covered_digests}
    matched_projection = plan_next_turn_semantic_unit_fold_projection(
        request=host_request,
        latest_fold=latest_fold,
        fold_cfg={"replace_exploratory_context": True},
        goal_id=goal_id,
        agent_id=agent_id,
        context_epoch="epoch-1",
    )
    assert matched_projection["decision"] != "keep_raw"
    assert matched_projection["projected_fold"]["operator"] == "FoldToReceipt"

    mismatch_cases = [
        ({"prefix_digest": "d" * 64}, "prefix_digest_mismatch"),
        ({"context_epoch": "epoch-2"}, "context_epoch_mismatch"),
        ({"todo_id": "todo_other"}, "todo_id_mismatch"),
        ({"anchor": {**anchor, "anchor_sha256": "e" * 64}}, "anchor_digest_mismatch"),
    ]
    for overrides, expected_reason in mismatch_cases:
        rejected = build_semantic_unit_fold_swap(**{**base_swap_kwargs, **overrides})
        assert rejected["operator"] == "KeepRaw"
        assert rejected["fallback_reason"] == expected_reason
        assert rejected["preserves_raw_state"] is True
        assert rejected["preserves_prefix_kv"] is True

    drifted_prefix_projection = plan_next_turn_semantic_unit_fold_projection(
        request={**host_request, "parent_prefix": "Acceptance basis changed."},
        latest_fold=latest_fold,
        fold_cfg={"replace_exploratory_context": True},
        goal_id=goal_id,
        agent_id=agent_id,
        context_epoch="epoch-1",
    )
    assert drifted_prefix_projection["decision"] == "keep_raw"
    assert drifted_prefix_projection["fold_payload"]["operator"] == "KeepRaw"
    assert drifted_prefix_projection["fold_payload"]["fallback_reason"] == "prefix_digest_mismatch"

    drifted_source_projection = plan_next_turn_semantic_unit_fold_projection(
        request={
            **host_request,
            "exploratory_context": [{"todo_id": todo_id, "text": "tampered trace"}],
        },
        latest_fold=latest_fold,
        fold_cfg={"replace_exploratory_context": True},
        goal_id=goal_id,
        agent_id=agent_id,
        context_epoch="epoch-1",
    )
    assert drifted_source_projection["decision"] == "keep_raw"
    assert drifted_source_projection["fold_payload"]["operator"] == "KeepRaw"
    assert drifted_source_projection["fold_payload"]["fallback_reason"] == "source_digest_mismatch"

    def cli(*args: str) -> dict[str, Any]:
        code, result = run_json_cli_result(
            "goal-acceptance", *args, "--goal-id", goal_id,
            registry_path=registry, runtime_root=runtime, cwd=project,
        )
        assert code == 0 and result["ok"], result
        return result

    def acceptance_basis(requirement_id: str, description: str) -> dict[str, Any]:
        document = tmp_path / "acceptance.json"
        document.write_text(json.dumps({
            "outcome_id": "verified-export",
            "owner_agent_id": agent_id,
            "objective": "Produce a verified export",
            "todo_ids": [todo_id],
            "requirements": [{"id": requirement_id, "description": description}],
            "source": {"ref": f"fixture:{requirement_id}", "summary": description},
        }), encoding="utf-8")
        revision = cli("inspect")["provider_revision"]
        refined = cli(
            "refine", "--agent-id", agent_id, "--document", str(document),
            "--operation-id", requirement_id, "--expected-provider-revision", revision, "--execute",
        )
        assert refined["status"] == "applied"
        acceptance = inspect_goal_acceptance(
            registry_path=registry, runtime_root=str(runtime), goal_id=goal_id, todo_id=todo_id,
            context_agent_id=agent_id, include_work_details=False,
        )
        return acceptance["outcome_context"]

    initial_basis = acceptance_basis("content", "Verify the complete export")
    identity = {
        "goal_id": goal_id,
        "todo_id": todo_id,
        "parent_epoch_ref": "epoch-1",
        "child_scope_ref": "scope-1",
        "candidate_sha": f"sha256:{source_ref['sha256']}",
        "acceptance_digest": initial_basis["acceptance_digest"],
        "verifier_version": "v0",
    }
    receipt = {
        "identity": identity,
        "oracle_evidence_ref": "oracle:1",
        "source_ref": "source:1",
        "falsification_refs": [],
        "verdict": "passed",
        "summary_ref": "summary:1",
    }
    evidence = {
        "oracle:1": {"ref": "oracle:1", "role": "oracle_evidence", "identity": identity},
        "source:1": {"ref": "source:1", "role": "source", "identity": identity},
        "summary:1": {"ref": "summary:1", "role": "summary", "identity": identity},
    }
    verifier_gate = {
        "enabled": True,
        "identity": identity,
        "receipt": receipt,
        "receipt_ref": "receipt:1",
        "overlap": "low",
        "open_obligations": False,
        "evidence": evidence,
    }
    verified_fold = build_semantic_unit_fold_swap(
        **base_swap_kwargs, goal_id=goal_id, verifier_gate=verifier_gate,
    )
    assert verified_fold["operator"] == "FoldToReceipt", verified_fold
    assert verified_fold["verifier_gate"]["identity"] == identity
    wrong_candidate = build_semantic_unit_fold_swap(
        **base_swap_kwargs, goal_id=goal_id, verifier_gate={
            **verifier_gate, "identity": {**identity, "candidate_sha": "sha256:" + "f" * 64},
        },
    )
    assert wrong_candidate["operator"] == "KeepRaw"

    def replay_fold(basis: dict[str, Any]) -> dict[str, Any]:
        return plan_next_turn_semantic_unit_fold_projection(
            request=host_request,
            latest_fold={**verified_fold, "covered_exploratory_digests": covered_digests},
            fold_cfg={
                "replace_exploratory_context": True,
                "verifier_gate": {"enabled": True, "acceptance_digest": basis["acceptance_digest"]},
            },
            goal_id=goal_id, agent_id=agent_id, context_epoch="epoch-1",
        )

    current_replay = replay_fold(initial_basis)
    assert current_replay["projected_fold"]["operator"] == "FoldToReceipt", current_replay
    revised_basis = acceptance_basis("ordering", "Verify that the export preserves ordering")
    assert revised_basis["outcome_revision"] > initial_basis["outcome_revision"]
    assert revised_basis["acceptance_digest"] != initial_basis["acceptance_digest"]
    stale_replay = replay_fold(revised_basis)
    assert stale_replay["decision"] == "keep_raw"
    assert stale_replay["fold_payload"]["fallback_reason"] == "verifier_scope_mismatch"
    assert stale_replay["fold_payload"]["preserves_raw_state"] is True


def _settlement_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> tuple[list[str], Path, Path, Path]:
    """Use the same Codex adapter and independent artifact check for normal and interrupted settlement."""
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    executable, invocations = _fake_codex(tmp_path)
    output_stmt = 'result.update(json.loads(os.environ.get("FAKE_CODEX_RESULT_FIELDS", "{}")))'
    executable.write_text(
        executable.read_text().replace(
            output_stmt,
            "pathlib.Path('validated-artifact').write_text('verified-marker')\n" + output_stmt,
        )
    )
    monkeypatch.setenv("FAKE_CODEX_LOG", str(invocations))
    monkeypatch.setenv(
        "FAKE_CODEX_TURN_EVENTS",
        json.dumps(
            [
                {"type": "turn.started"},
                {
                    "type": "turn.completed",
                    "usage": {"input_tokens": 120, "cached_input_tokens": 10, "output_tokens": 8},
                },
            ]
        ),
    )

    run_base = [
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime),
        "--format",
        "json",
        "turn",
        "run-once",
        "--goal-id",
        "loopx-turn-fixture",
        "--agent-id",
        "codex-fixture",
        "--host",
        "codex-cli",
        "--codex-bin",
        str(executable),
        "--project",
        str(project),
        "--codex-model",
        "fixture-model",
        "--validation-command-json",
        json.dumps(
            [
                sys.executable,
                "-c",
                "from pathlib import Path; assert Path('validated-artifact').read_text() == 'verified-marker'",
            ]
        ),
        "--no-global-sync",
        "--execute",
    ]
    return run_base, runtime, registry, invocations


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_verify_tree_turn_settlement_and_quota_spend_idempotent_replay(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
) -> None:
    run_base, runtime, registry, invocations = _settlement_turn(tmp_path, monkeypatch, provider)
    code, committed = _invoke_turn(
        [*run_base, "--todo-id", "todo_fixture0001", "--turn-instance-id", "verifytree-settlement-replay"]
    )
    assert code == 0 and committed["status"] == "committed", committed
    turn_key = str(committed.get("turn_key") or committed["resume_turn_key"])
    saved = load_turn_journal(turn_journal_path(runtime, goal_id="loopx-turn-fixture", turn_key=turn_key))
    settlement_effect_id = saved["receipt"]["settlement_effect_id"]
    original_receipts = saved["settlement_result"]["receipts"]
    assert [row["step_kind"] for row in original_receipts] == [
        "validation",
        "durable_writeback",
        "quota_spend",
    ]
    assert all(row["effect_id"] == settlement_effect_id for row in original_receipts)

    events_path = rollout_event_log_path(runtime, "loopx-turn-fixture")
    assert sum(e["event_kind"] == "quota_spend" for e in load_rollout_events(events_path)) == 1
    assert len(invocations.read_text().splitlines()) == 1

    # Replay the exact same Turn identity: zero duplicate host or quota debit, original receipts intact.
    replay_code, replayed = _invoke_turn([*run_base, "--resume-turn-key", turn_key])
    assert replay_code == 0 and replayed["replayed"] is True, replayed
    assert replayed["effects"]["host_invoked"] is False
    assert replayed["effects"]["state_written"] is False
    assert replayed["effects"]["quota_spent"] is False
    assert len(invocations.read_text().splitlines()) == 1
    assert sum(e["event_kind"] == "quota_spend" for e in load_rollout_events(events_path)) == 1
    reloaded = load_turn_journal(turn_journal_path(runtime, goal_id="loopx-turn-fixture", turn_key=turn_key))
    assert reloaded["settlement_result"]["receipts"] == original_receipts

    # Direct quota spend replay under the identical effect_ref preserves receipt with zero duplicate debit.
    spend_effect_ref = f"{settlement_effect_id}#quota_spend"
    status_payload = {"runtime_root": str(runtime), "goal_id": "loopx-turn-fixture"}
    spend_replay = spend_quota_slot(
        status_payload,
        goal_id="loopx-turn-fixture",
        execute=True,
        agent_id="codex-fixture",
        effect_ref=spend_effect_ref,
        registry_path=registry,
    )
    assert spend_replay["ok"] is True
    assert spend_replay["idempotent_replay"] is True
    assert spend_replay["effect_ref"] == spend_effect_ref
    assert sum(e["event_kind"] == "quota_spend" for e in load_rollout_events(events_path)) == 1

    index = runtime / "goals" / "loopx-turn-fixture" / "runs" / "index.jsonl"
    original = index.read_bytes()
    [debit] = [row for row in map(json.loads, original.splitlines()) if row.get("quota_spend_commit")]
    artifact = Path(debit["json_path"])
    raw = artifact.read_bytes()
    event = json.loads(raw)["quota_event"]
    assert (event["slots"], event["source"]) == (1, "adapter")

    def retry(**changes):
        return spend_quota_slot(
            status_payload, goal_id="loopx-turn-fixture", execute=True,
            agent_id="codex-fixture", effect_ref=spend_effect_ref,
            registry_path=registry, **changes,
        )

    assert retry(slots=1, source="adapter")["idempotent_replay"] is True
    for changes in ({"slots": 2}, {"source": "visible-goal"}, {"todo_id": "todo_other"},
                    {"replan_obligation_id": "other"}):
        denied = retry(**changes)
        assert not denied["ok"] and not denied["appended"]
        assert not denied.get("idempotent_replay")
    artifact.unlink()
    try:
        assert not retry(slots=1, source="adapter")["ok"]
    finally:
        artifact.write_bytes(raw)
    assert retry(slots=1, source="adapter")["idempotent_replay"]
    assert index.read_bytes() == original
    assert len(invocations.read_text().splitlines()) == 1

    # Mismatched actor identity on the same effect_ref fails closed without spending.
    mismatch_replay = spend_quota_slot(
        status_payload,
        goal_id="loopx-turn-fixture",
        execute=True,
        agent_id="other-agent",
        effect_ref=spend_effect_ref,
        registry_path=registry,
    )
    assert mismatch_replay["ok"] is False
    assert sum(e["event_kind"] == "quota_spend" for e in load_rollout_events(events_path)) == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_verify_tree_spend_commit_survives_failed_receipt_repair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """A failed read or receipt write after a debit must never run the host or spend again."""
    from unittest.mock import Mock

    from loopx.cli_commands import turn_run_once, turn_settlement_probes
    from tests.control_plane.turn_interruption_oracle import assert_run_rows, jsonl_rows

    args, runtime, _, invocations = _settlement_turn(tmp_path, monkeypatch, provider)
    goal = "loopx-turn-fixture"
    instance = "verifytree-receipt-repair"
    index = runtime / "goals" / goal / "runs" / "index.jsonl"
    events = rollout_event_log_path(runtime, goal)
    append = turn_run_once.append_cli_rollout_event
    attempts: list[str] = []
    spend = Mock(wraps=turn_run_once.spend_quota_slot)
    monkeypatch.setattr(turn_run_once, "spend_quota_slot", spend)

    def unavailable(payload, **kwargs):
        if kwargs["event_kind"] == "quota_spend":
            attempts.append(kwargs["details"]["settlement_effect_id"])
            raise OSError("fixture receipt store unavailable")
        return append(payload, **kwargs)

    def receipts() -> list[dict]:
        return [r for r in load_rollout_events(events) if r["event_kind"] == "quota_spend"]

    with monkeypatch.context() as fault:
        fault.setattr(turn_run_once, "append_cli_rollout_event", unavailable)
        code, lost = _invoke_turn([*args, "--todo-id", "todo_fixture0001", "--turn-instance-id", instance])
        assert code == 1, lost
        key = lost.get("turn_key") or lost["resume_turn_key"]
        (first_launch,) = jsonl_rows(invocations)
        journal = turn_journal_path(runtime, goal_id=goal, turn_key=key)
        rows = jsonl_rows(index)
        interrupted = load_turn_journal(journal)
        plan = interrupted["plan"]
        identity = plan["transaction"]["settlement_plan"]["identity"]
        assert identity["turn_instance_id"] == instance and identity["todo_id"] == "todo_fixture0001"
        effect = identity["effect_id"]
        assert_run_rows(rows, identity, plan.get("goal_ref"), writebacks=1, debits=1)
        prepared = {"status": "prepared", "effect_ref": effect + "#quota_spend"}
        assert interrupted["effect_attempts"]["quota_spend"] == prepared
        assert attempts == [effect] and not receipts()

        resume = [*args, "--resume-turn-key", key, "--retry-failed-turn"]

        def assert_once() -> None:
            assert spend.call_count == 1
            assert jsonl_rows(index) == rows
            assert jsonl_rows(invocations) == [first_launch]

        def assert_held() -> None:
            code, held = _invoke_turn(resume)
            assert_once()
            assert code == 1 and held.get("settlement_result"), held
            assert held["settlement_result"]["failure"]["kind"] == "effect_outcome_unknown"
            assert load_turn_journal(journal)["effect_attempts"]["quota_spend"] == prepared
            assert not receipts()

        # Restoring read access alone still leaves publication blocked.
        with monkeypatch.context() as outage:
            read = Mock(side_effect=OSError("fixture read unavailable"))
            outage.setattr(turn_settlement_probes, "read_original_settlement", read)
            assert_held()
            assert read.called and attempts == [effect]
        assert_held()
        assert attempts == [effect, effect]

    # Only the missing receipt can be repaired. Replaying it must be read-only.
    code, recovered = _invoke_turn(resume)
    assert code == 0 and recovered["status"] == "committed", recovered
    assert_once()
    (receipt,) = receipts()
    assert receipt["status"] == "receipt_repaired"
    assert receipt["run_id"] == instance
    assert all(receipt[k] == identity[k] for k in ("agent_id", "goal_id", "todo_id"))
    assert receipt["details"]["settlement_effect_id"] == effect
    saved = load_turn_journal(journal)
    assert "effect_attempts" not in saved
    final = saved["settlement_result"]["receipts"][-1]
    assert final["step_kind"] == "quota_spend" and final["status"] == "committed"
    assert final["effect_id"] == effect and final["source_ref"] == "turn_journal:" + prepared["effect_ref"]
    code, replay = _invoke_turn([*args, "--resume-turn-key", key])
    assert code == 0 and replay["replayed"] is True, replay
    assert_once()
    assert receipts() == [receipt]
    assert load_turn_journal(journal)["settlement_result"] == saved["settlement_result"]


@pytest.mark.parametrize("provider", ["file", "sqlite"], ids=["file", "sqlite"])
def test_verify_tree_multi_agent_deferred_resume_not_starved_by_display_limit(
    tmp_path: Path,
    provider: str,
) -> None:
    """Invariant 5: presentation caps must never drop a peer's ready deferred todo."""
    from tests.control_plane.test_dated_vision_wait_cli import AGENT, GOAL, cli, fixture

    registry, runtime, state = fixture(tmp_path)
    prefix = state.read_text(encoding="utf-8").split("## Agent Todo")[0]

    # Ten overdue peer tasks fill the display budget before the target at slot 11.
    tasks = [
        (f"todo_ops_ready_{idx}", "operations", f"Operations deferred task {idx}") for idx in range(5)
    ] + [
        (f"todo_scout_ready_{idx}", "value-scout", f"Value-scout deferred task {idx}") for idx in range(5)
    ]
    tasks.append(("todo_target_peer_ready", AGENT, "Target peer overdue deferred task"))
    deferred_rows = [
        f"- [ ] [P1] {title}.\n" + format_todo_metadata_line(
            todo_id=todo_id, status="deferred", task_class="advancement_task",
            claimed_by=claimant, resume_when="resume_at:2026-01-01T00:00:00Z",
        )
        for todo_id, claimant, title in tasks
    ]
    state.write_text(
        prefix + "## Agent Todo\n\n" + "\n".join(deferred_rows) + "\n\n## Completed Work Archive\n",
        encoding="utf-8",
    )
    initialize_canonical_source_fixture(runtime, GOAL, state_path=state, provider=provider)

    rc, guard = cli(
        registry,
        runtime,
        "quota",
        "should-run",
        "--codex-app",
        "--goal-id",
        GOAL,
        "--agent-id",
        AGENT,
        "--turn-instance-id",
        f"verifytree-deferred-fairness-{provider}",
    )
    assert rc == 0, guard
    assert guard["should_run"] is True, guard
    assert guard["effective_action"] == "successor_replan_required", guard
    summary = guard["agent_todo_summary"]
    assert summary["deferred_work_counts"]["ready_by_agent"][AGENT] == 1
    assert summary["current_agent_deferred_resume_count"] == 1
    assert any(
        row["todo_id"] == "todo_target_peer_ready"
        for row in guard["agent_scope_frontier"]["deferred_resume_candidates"]
    )


@pytest.mark.parametrize("provider", ["file", "sqlite"], ids=["file", "sqlite"])
def test_verify_tree_unclaimed_cross_peer_blocked_successor_does_not_park_other_agents(
    tmp_path: Path,
    provider: str,
) -> None:
    """Invariant 6: unclaimed deferred work waiting on peer B must not park peer A."""
    from tests.control_plane.test_dated_vision_wait_cli import AGENT, GOAL, cli, fixture

    registry, runtime, state = fixture(tmp_path)
    prefix = state.read_text(encoding="utf-8").split("## Agent Todo")[0]
    state.write_text(
        prefix
        + "## Agent Todo\n\n"
        + "- [ ] [P1] Peer-owned prerequisite C1.\n"
        + format_todo_metadata_line(
            todo_id="todo_peer_c1",
            status="open",
            task_class="advancement_task",
            claimed_by="value-scout",
        )
        + "\n- [ ] [P1] Unclaimed historical C4 waiting on peer C1.\n"
        + format_todo_metadata_line(
            todo_id="todo_unclaimed_c4",
            status="deferred",
            task_class="advancement_task",
            resume_when="todo_done:todo_peer_c1",
        )
        + "\n",
        encoding="utf-8",
    )
    initialize_canonical_source_fixture(runtime, GOAL, state_path=state, provider=provider)

    rc, guard = cli(
        registry,
        runtime,
        "quota",
        "should-run",
        "--codex-app",
        "--goal-id",
        GOAL,
        "--agent-id",
        AGENT,
        "--turn-instance-id",
        f"verifytree-cross-peer-unclaimed-{provider}",
    )
    assert rc == 0, guard
    assert guard["should_run"] is True, guard
    assert guard["effective_action"] == "autonomous_replan_required", guard
    assert guard.get("agent_scope_frontier", {}).get("blocked_successor_wait_candidates", []) == []
    assert guard["autonomous_replan_obligation"]["triggers"][0]["kind"] == "vision_acceptance_gap"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("policy", ["as_needed", None], ids=["explicit", "omitted"])
@pytest.mark.parametrize("scenario", ["cooldown", "elapsed", "independent_monitor", "typed_wait", "newer_evidence"])
def test_verify_tree_unbound_vision_ack_does_not_permanently_cover_the_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, scenario: str, policy: str | None,
) -> None:
    from test_replan_successor_guard_reentry import AGENT, GOAL, _fixture, _guard

    linked_todo_id = "todo_scheduled_validation"
    waiting = {
        "schema_version": "todo_item_v0", "todo_id": linked_todo_id,
        "status": "deferred", "role": "agent", "done": False, "archive_state": "active",
        "source_section": "Agent Todo", "task_class": "advancement_task", "claimed_by": AGENT,
        "text": "Validate the evidence when it becomes available.",
        "resume_when": "resume_at:2099-01-01T00:00:00Z",
    }
    fresh_cli, runtime, index = _fixture(
        tmp_path, monkeypatch, provider, later_vision=True,
        future_monitor=scenario in {"independent_monitor", "newer_evidence"},
        initial_todos=[waiting] if scenario == "typed_wait" else None,
    )
    age = timedelta(minutes=5) if scenario in {"cooldown", "newer_evidence"} else timedelta(hours=2)
    acknowledgement_at = datetime.now(timezone.utc).replace(microsecond=0) - age
    rows = [json.loads(line) for line in index.read_text().splitlines()]
    ack, = (row["autonomous_replan_ack"] for row in rows if "autonomous_replan_ack" in row)
    acknowledged_id = ack["semantic_delta"]["obligation_id"]
    for row in rows:
        row["generated_at"] = acknowledgement_at.isoformat()
        if vision := row.get("agent_vision"):
            if policy is None:
                del vision["vision_patch"]["advancement_policy"]
            else:
                vision["vision_patch"]["advancement_policy"] = policy
            if scenario == "newer_evidence":
                row["generated_at"] = (acknowledgement_at + timedelta(seconds=1)).isoformat()
            vision["todo_delta"] = [f"retain:{linked_todo_id}"] if scenario == "typed_wait" else []
    index.write_text("".join(json.dumps(row) + "\n" for row in rows))
    turn = f"verifytree-unbound-vision-{provider}-{scenario}-{policy or 'omitted'}"

    # Keep replay in a fresh interpreter. The original CLI must see state
    # written by another process, including settlement of its own Turn.
    def local_cli(*args: str, expected_code: int = 0) -> dict[str, Any]:
        code, payload = run_json_cli_inprocess(
            *args, registry_path=tmp_path / "registry.json", runtime_root=runtime,
            env_overrides={"LOOPX_CONTEXT_DELIVERY": "off"},
        )
        assert code == expected_code, payload.get("error")
        return payload

    first = local_cli(
        "quota", "should-run", "--codex-app", "--goal-id", GOAL,
        "--agent-id", AGENT, "--turn-instance-id", turn, "--include-detail", "scheduler",
    )
    replay = _guard(fresh_cli, turn)
    if scenario == "cooldown":
        for decision in (first, replay):
            assert decision["should_run"] is False
            assert decision["interaction_contract"]["agent_channel"]["must_attempt"] is False
            assert "settlement_identity" not in decision["heartbeat_receipt"]
            deadline = decision["goal_frontier_projection"]["vision_recheck_deadline"]
            assert deadline["identity"] == acknowledged_id
            assert datetime.fromisoformat(deadline["next_due_at"]) == acknowledgement_at + timedelta(hours=1)
        hint = first["scheduler_hint"]
        recheck = hint["cold_path_detail"]["frontier_recheck"]
        assert recheck["frontier_recheck_source"] == "vision_acceptance_gap"
        assert hint["app_automation"]["recommended_interval_minutes"] == ceil(recheck["frontier_recheck_after_seconds"] / 60)
        from tests.control_plane.codex_checkpoint_fixture import read_cli_policy_payload

        for directory in ("native", "captures"):
            (tmp_path / directory).mkdir(mode=0o700)
        presented = fresh_cli(
            "quota", "should-run", "--codex-app", "--goal-id", GOAL, "--agent-id", AGENT,
            "--turn-instance-id", turn + "-next", "--context-delivery", "on",
            "--codex-context-dir", str(tmp_path / "native"),
            "--decision-output-root", str(tmp_path / "captures"),
        )
        assert presented["schema_version"] == "context_capture_navigation_v1"
        next_policy = read_cli_policy_payload(json.dumps(presented), returncode=0)
        assert next_policy["should_run"] is False
        assert next_policy["scheduler_hint"]["app_automation"]["recommended_interval_minutes"] == hint["app_automation"]["recommended_interval_minutes"]
    elif scenario == "typed_wait":
        for decision in (first, replay):
            assert decision["should_run"] is False
            assert decision["vision_wait_state"]["resume_when"] == waiting["resume_when"]
            assert "vision_recheck_deadline" not in decision["goal_frontier_projection"]
    else:
        assert first["heartbeat_receipt"]["settlement_identity"] == replay["heartbeat_receipt"]["settlement_identity"]
        for decision in (first, replay):
            assert decision["should_run"] is True
            assert decision["effective_action"] == "autonomous_replan_required"
            obligation = decision["autonomous_replan_obligation"]
            assert obligation["triggers"][0]["kind"] == "vision_acceptance_gap"
            assert obligation["obligation_id"] != acknowledged_id
            assert obligation["obligation_id"] == decision["heartbeat_receipt"]["settlement_identity"]["replan_obligation_id"]
            assert "vision_recheck_deadline" not in decision["goal_frontier_projection"]
    assert not any(
        event["event_kind"] == "quota_spend"
        for event in load_rollout_events(rollout_event_log_path(runtime, GOAL))
    )
    if scenario != "elapsed":
        return

    identity = first["heartbeat_receipt"]["settlement_identity"]
    added = local_cli(
        "todo", "add", "--goal-id", GOAL, "--claimed-by", AGENT, "--role", "agent",
        "--task-class", "advancement_task", "--action-kind", "validate",
        "--target-key", "verify-unresolved-evidence", "--text", "Verify the uncovered evidence.",
        "--replan-obligation-id", identity["replan_obligation_id"], "--turn-instance-id", turn,
    )
    assert added["replan_transition"]["outcome"] == "new_runnable_successor"
    packet = next(row["agent_vision"] for row in rows if "agent_vision" in row)
    packet["todo_delta"] = [f"create:{added['todo_id']}"]
    packet["path_delta"] = {
        "schema_version": "goal_path_delta_v0", "outcome": "replan",
        "prior_assumption": "The previously acknowledged evidence might cover the gap.",
        "observed_reality": "The open acceptance has an independently verifiable next step.",
        "changed": ["Validate the uncovered evidence."], "evidence_refs": ["evidence:uncovered-fixture"],
    }
    packet["stride_decision"] = first["replan_action_packet"]["stride_control"]["minimal_example"]
    vision_path = tmp_path / "accepted-recheck-vision.json"
    vision_path.write_text(json.dumps(packet), encoding="utf-8")
    settled = fresh_cli(
        "refresh-state", "--goal-id", GOAL, "--agent-id", AGENT,
        "--turn-instance-id", turn, "--replan-obligation-id", identity["replan_obligation_id"],
        "--classification", "Read the outstanding acceptance evidence",
        "--progress-scope", "agent_lane", "--delivery-boundary", "semantic_closeout",
        "--delivery-batch-scale", "single_surface", "--delivery-outcome", "outcome_progress",
        "--agent-vision-json", str(vision_path), "--settle-turn", "--settlement-receipt",
        "--progress-result-class", "advanced", "--progress-work-item-id", identity["replan_obligation_id"],
        "--progress-evidence-id", "evidence:uncovered-fixture", "--no-global-sync", "--suppress-external-sinks",
    )
    assert settled["settlement_identity"] == identity
    assert settled["settlement_progress"]["state"] == "settled"
    assert _guard(local_cli, turn)["should_run"] is False
    assert sum(
        event["event_kind"] == "quota_spend"
        for event in load_rollout_events(rollout_event_log_path(runtime, GOAL))
    ) == 1
    assert _guard(local_cli, turn + "-next")["selected_todo"]["todo_id"] == added["todo_id"]


def test_invariant_7_verify_tree_typescript_spine_and_anti_drift_guard() -> None:
    """Invariant 7: executable TypeScript VerifyTree spine has zero orphan suites, ledgers, or RFC drift."""
    smoke = REPO_ROOT / "examples" / "control_plane" / "verify-tree-drift-smoke.py"
    env = dict(os.environ)
    env["LOOPX_PRIVATE_VERIFY_TREES_DIR"] = ""
    completed = subprocess.run(
        [sys.executable, str(smoke), "--offline", "--format", "json"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    report = json.loads(completed.stdout)
    assert report["ok"] is True, report
    assert report["packId"] == "loopx-self-host"
    assert report["findings"] == []
    bindings = {b["pack_id"]: b for b in report["externalPackBindings"]}
    assert bindings["loopx-core-deep"]["status"] == "skipped_unmounted_public_contributor"


def test_verify_tree_frontier_blocks_metrics_when_a_transitive_behavior_gate_regresses() -> None:
    script = """
import assert from "node:assert/strict";
import { LOOPX_VERIFY_TREE_PACK, projectVerifyTreeFrontier } from "./loopx/control_plane/verify_tree/index.ts";

const pack = LOOPX_VERIFY_TREE_PACK;
const projectBenchmark = (candidate) => projectVerifyTreeFrontier({ pack: candidate, maxItems: 32 })
  .gap_frontier.find((item) => item.node_id === "B02");
assert.equal(pack.benchmarks.find((node) => node.id === "B01").maturity, "qualified_on_main");
assert.equal(projectBenchmark(pack).m1_unblocked, true);

// B02 reaches SYS-2 only through B01 and reaches SYS-4 through both paths.
for (const prerequisite of ["SYS-2", "SYS-4"]) {
  const regressed = {
    ...pack,
    systemInvariants: pack.systemInvariants.map((node) =>
      node.id === prerequisite ? { ...node, maturity: "candidate_in_review" } : node),
  };
  const metric = projectBenchmark(regressed);
  assert.equal(metric.m1_unblocked, false);
  assert.equal(metric.m1_priority_rank, 5);
  assert.deepEqual(metric.blocking_prerequisite_ids, [prerequisite]);
}
"""
    completed = subprocess.run(
        ["node", "--no-warnings", "--input-type=module", "-e", script],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=30, check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


@pytest.mark.parametrize("failure", [None, "execution", "checkout"])
def test_local_verify_tree_workspace_cleans_up_without_touching_the_source(
    tmp_path: Path, failure: str | None
) -> None:
    repository = tmp_path / "source"
    repository.mkdir()
    scratch = tmp_path / "scratch"
    scratch.mkdir()

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-c", "core.hooksPath=/dev/null", *args],
            cwd=repository,
            text=True,
            timeout=15,
        ).strip()

    git("init", "--quiet", "--initial-branch=main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    tracked = repository / "probe.txt"
    tracked.write_text("committed", encoding="utf-8")
    (repository / ".gitattributes").write_text("probe.txt filter=probe\n", encoding="utf-8")
    git("add", "probe.txt", ".gitattributes")
    git("commit", "--quiet", "-m", "Add verification input")
    commit = git("rev-parse", "HEAD")
    tracked.write_text("staged", encoding="utf-8")
    git("add", "probe.txt")
    tracked.write_text("working", encoding="utf-8")
    if failure == "checkout":
        git("config", "filter.probe.smudge", "false")
        git("config", "filter.probe.required", "true")

    before = git("worktree", "list", "--porcelain"), git("status", "--porcelain")
    script = """
import assert from "node:assert/strict";
import { readFile, writeFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { withLocalVerifyTreeWorkspace } from "./loopx/control_plane/verify_tree/index.ts";

const [repository, commit, failure] = process.argv.slice(1);
const error = new Error("verification failure");
let entered = false;
const verify = () => withLocalVerifyTreeWorkspace({ repository, commit }, async (workspace) => {
    entered = true;
    assert.equal(workspace.commit, commit);
    assert.equal(await readFile(join(workspace.cwd, "probe.txt"), "utf8"), "committed");
    await writeFile(join(workspace.cwd, "result.json"), "result");
    if (failure === "execution") throw error;
    return dirname(workspace.cwd);
});

if (failure === "checkout") {
    await assert.rejects(verify, /smudge filter probe failed/u);
    assert.equal(entered, false);
} else if (failure === "execution") {
    await assert.rejects(verify, (rejection) => rejection === error);
    assert.equal(entered, true);
} else {
    const scratch = await verify();
    await assert.rejects(readFile(join(scratch, "checkout", "result.json")), { code: "ENOENT" });
}
"""
    completed = subprocess.run(
        [
            "node", "--no-warnings", "--input-type=module", "-e", script,
            str(repository), commit, failure or "",
        ],
        cwd=REPO_ROOT,
        env={**os.environ, "LC_ALL": "C", "TMPDIR": str(scratch), "TEMP": str(scratch), "TMP": str(scratch),
             "GIT_INDEX_FILE": str(tmp_path / "other-index")},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert list(scratch.iterdir()) == []
    assert (git("worktree", "list", "--porcelain"), git("status", "--porcelain")) == before
    assert git("show", ":probe.txt") == "staged"
    assert tracked.read_text(encoding="utf-8") == "working"


@pytest.mark.parametrize("provider", ["file", "sqlite"], ids=["file", "sqlite"])
def test_verify_tree_workspace_guard_replan_precedence_and_bounce_escalation(
    tmp_path: Path,
    provider: str,
) -> None:
    """Invariant 8: workspace_guard never silences replanning, and consecutive bounces trip workspace_guard_stall."""
    from loopx.control_plane.quota.decision_summary import resolve_quota_run_decision
    from tests.control_plane.test_dated_vision_wait_cli import AGENT, GOAL, fixture

    # Direct precedence check: workspace_guard never suppresses autonomous_replan_required
    # while keeping normal_delivery_allowed, recovery_delivery_allowed, and workspace_repair_allowed False.
    direct = resolve_quota_run_decision(
        normal_delivery_allowed=True,
        recovery_delivery_allowed=True,
        self_repair_allowed=False,
        stall_self_repair=None,
        state="eligible",
        quota={"state": "eligible"},
        reason="eligible",
        capability_gate=None,
        capability_monitor_fallback=None,
        workspace_guard={"reason": "canonical checkout blocks repository edits"},
        automation_prompt_upgrade=None,
        automation_prompt_upgrade_required=False,
        replan_obligation={"required": True, "agent_id": AGENT},
        goal_health_ok=True,
        inbox_reply_due=False,
        inbox_material_review_due=False,
        agent_frontier_id=AGENT,
        registered_agent_ids=[AGENT, "peer-b"],
        goal_frontier_projection=None,
        task_orchestration_contract=None,
    )
    assert direct.should_run is True
    assert direct.replan_decision_allowed is True
    assert direct.effective_action == "autonomous_replan_required"
    assert direct.normal_delivery_allowed is False
    assert direct.recovery_delivery_allowed is False
    assert direct.workspace_repair_allowed is False

    # End-to-end production CLI multi-wake bounce test in a canonical git checkout.
    registry, runtime, state = fixture(tmp_path, with_vision=False)
    project = state.parents[3]
    config = json.loads(registry.read_text(encoding="utf-8"))
    config["goals"][0]["coordination"]["registered_agents"] = [AGENT, "peer-b"]
    registry.write_text(json.dumps(config), encoding="utf-8")

    prefix = state.read_text(encoding="utf-8").split("## Agent Todo")[0]
    state.write_text(
        prefix
        + "## Agent Todo\n\n"
        + "- [ ] [P1] Implement scoped feature in independent worktree.\n"
        + format_todo_metadata_line(
            todo_id="todo_ws_bounce",
            status="open",
            task_class="advancement_task",
            action_kind="implement",
            claimed_by=AGENT,
        )
        + "\n\n## Completed Work Archive\n",
        encoding="utf-8",
    )
    (project / ".gitignore").write_text(".loopx/\n.codex/\n", encoding="utf-8")
    (project / "README.md").write_text("# Fixture Repo\n", encoding="utf-8")
    subprocess.run(["git", "init"], cwd=project, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "verifytree@example.com"], cwd=project, check=True)
    subprocess.run(["git", "config", "user.name", "VerifyTree"], cwd=project, check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "https://github.com/example/verifytree-fixture.git"],
        cwd=project,
        check=True,
    )
    subprocess.run(["git", "add", ".gitignore", "README.md"], cwd=project, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init fixture"], cwd=project, check=True, capture_output=True)
    initialize_canonical_source_fixture(runtime, GOAL, state_path=state, provider=provider)

    def run_guard(turn_id: str) -> dict[str, Any]:
        from tests.control_plane.test_dated_vision_wait_cli import read_cli_policy_payload

        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "loopx.entrypoint",
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime),
                "--format",
                "json",
                "quota",
                "should-run",
                "--codex-app",
                "--goal-id",
                GOAL,
                "--agent-id",
                AGENT,
                "--turn-instance-id",
                turn_id,
            ],
            cwd=project,
            env={**os.environ, "PYTHONPATH": str(REPO_ROOT), "LOOPX_USAGE_PING": "0"},
            capture_output=True,
            text=True,
            check=False,
            timeout=90,
        )
        payload = read_cli_policy_payload(proc.stdout, returncode=proc.returncode)
        assert proc.returncode == 0, (payload, proc.stderr)
        return payload

    # Wake 1: first-time workspace_guard behaves cleanly as a workspace relocation prompt.
    wake1 = run_guard(f"ws-bounce-1-{provider}")
    assert wake1["effective_action"] == "agent_workspace_repair", wake1
    assert wake1["workspace_repair_allowed"] is True
    assert wake1["normal_delivery_allowed"] is False
    assert wake1["workspace_guard"]["current_workspace"] == "canonical_checkout"
    assert wake1["heartbeat_receipt"]["stall_observation"] == "not_applicable"
    assert "workspace_guard_stall" not in wake1

    # Wake 2: second bounce records observable bounce state without tripping threshold=2 yet.
    wake2 = run_guard(f"ws-bounce-2-{provider}")
    assert wake2["effective_action"] == "agent_workspace_repair", wake2
    assert wake2["workspace_repair_allowed"] is True
    assert wake2["workspace_guard_stall"]["detected"] is False
    assert wake2["workspace_guard_stall"]["consecutive_bounces"] == 1
    assert wake2["heartbeat_receipt"]["stall_observation"] == "workspace_guard_bounce_observed"

    # Wake 3: >= 2 consecutive bounces trip workspace_guard_stall and escalate to autonomous replan
    # while keeping workspace_guard intact and all delivery/repo-edit lanes closed.
    wake3 = run_guard(f"ws-bounce-3-{provider}")
    assert wake3["effective_action"] == "autonomous_replan_required", wake3
    assert wake3["should_run"] is True
    assert wake3["normal_delivery_allowed"] is False
    assert wake3["recovery_delivery_allowed"] is False
    assert wake3["workspace_repair_allowed"] is False
    assert wake3["workspace_guard"]["current_workspace"] == "canonical_checkout"
    assert wake3["workspace_guard_stall"]["detected"] is True
    assert wake3["workspace_guard_stall"]["consecutive_bounces"] == 2
    assert wake3["heartbeat_receipt"]["stall_observation"] == "workspace_guard_stall_escalated"
    assert wake3["autonomous_replan_obligation"]["triggers"][0]["kind"] == "workspace_guard_stall"


def test_verify_tree_shared_ledger_preserves_each_active_mirror(tmp_path: Path) -> None:
    script = """
      import assert from "node:assert/strict";
      import { mkdirSync, rmdirSync, unlinkSync, writeFileSync } from "node:fs";
      import { join } from "node:path";
      import { evaluateVerifyTreeDrift, LOOPX_VERIFY_TREE_PACK } from "./loopx/control_plane/verify_tree/index.ts";

      const root = process.argv[1];
      const active = { englishPath: "checkpoint.md", chinesePath: "checkpoint.zh.md", lifecycle: "active" };
      const pending = {
        englishPath: "././checkpoint.md", chinesePath: "docs/../checkpoint.zh.md",
        lifecycle: "pending_pr_reservation",
      };
      const base = LOOPX_VERIFY_TREE_PACK;
      const rfcPair = ["spec.md", "spec.zh.md"];
      for (const file of rfcPair) writeFileSync(join(root, file), "A B C");
      writeFileSync(join(root, "suite.py"), "");
      const leaf = {
        runner: "pytest_release_invariant", path: "suite.py", lifecycle: "active",
        writeBoundaryIsolated: true, summary: "Shared suite",
      };
      const evaluate = (bindings, leaves = []) => evaluateVerifyTreeDrift({
        repoRoot: root, checkRepoFilesystem: true,
        pack: {
          ...base, rootOutcome: { ...base.rootOutcome, domainIds: [] }, rfcPair,
          domains: [], journeys: [], benchmarks: [], subsystemBranches: [], externalPackBindings: [],
          systemInvariants: bindings.map((ledger, i) => ({
            ...base.systemInvariants[0], id: "ABC"[i], ledgerRefs: [ledger],
            leafBindings: [{ ...leaf, ...leaves[i], id: `suite-${i}` }],
          })),
        },
      });
      const check = (...bindings) => evaluate(bindings);
      const codes = (report) => report.findings.map(f => f.code).sort();
      for (const order of [[active, pending], [pending, active], [pending, active, pending]]) {
        assert.deepEqual(codes(check(...order)), ["LEDGER_MIRROR_MISMATCH", "MISSING_ACTIVE_FILE"]);
      }
      assert.ok(check(pending, pending).ok);
      for (const file of [active.englishPath, active.chinesePath]) writeFileSync(join(root, file), "checkpoint");
      assert.ok(check(active, active).ok);
      assert.deepEqual(check(pending, pending).autoPromotedReservationPaths, [active.englishPath, active.chinesePath]);
      for (const order of [[active, pending], [pending, active]]) {
        const report = check(...order);
        assert.deepEqual(codes(report), ["LEDGER_MIRROR_MISMATCH"]);
        assert.deepEqual(report.autoPromotedReservationPaths, []);
      }
      const reserved = { path: "././suite.py", lifecycle: "pending_pr_reservation" };
      for (const order of [[leaf, reserved], [reserved, leaf]]) {
        const report = evaluate([active, active], order);
        assert.deepEqual(codes(report), ["CONFLICTING_LEAF_LIFECYCLE"]);
        assert.deepEqual(report.autoPromotedReservationPaths, []);
      }
      const missing = { ...active, chinesePath: "missing.zh.md" };
      for (const order of [[missing, active], [active, missing]]) {
        assert.deepEqual(codes(check(...order)), ["LEDGER_MIRROR_MISMATCH", "MISSING_ACTIVE_FILE"]);
      }

      // Replace real files between passes. A directory cannot satisfy a file
      // obligation, trigger promotion or make the RFC reader throw.
      const replaceWithDirectory = (name) => {
        const file = join(root, name);
        unlinkSync(file);
        mkdirSync(file);
        return () => { rmdirSync(file); writeFileSync(file, "A B C"); };
      };
      const restoreMirror = replaceWithDirectory(active.chinesePath);
      assert.deepEqual(codes(check(active)), ["LEDGER_MIRROR_MISMATCH", "MISSING_ACTIVE_FILE"]);
      assert.deepEqual(check(pending).autoPromotedReservationPaths, []);
      restoreMirror();
      assert.ok(check(active).ok);

      const restoreLeaf = replaceWithDirectory(leaf.path);
      const missingLeaves = check(active, active);
      assert.equal(missingLeaves.activeLeafCount, 2);
      assert.deepEqual(codes(missingLeaves), ["MISSING_ACTIVE_FILE", "MISSING_ACTIVE_FILE"]);
      leaf.lifecycle = "pending_pr_reservation";
      assert.deepEqual(check(active).autoPromotedReservationPaths, []);
      restoreLeaf();
      assert.deepEqual(check(active).autoPromotedReservationPaths, [leaf.path]);

      const restoreSpec = replaceWithDirectory(rfcPair[0]);
      assert.deepEqual(codes(check(active)), ["MISSING_ACTIVE_FILE"]);
      restoreSpec();
      assert.ok(check(active).ok);
    """
    subprocess.run(
        ["node", "--no-warnings", "--input-type=module", "-e", script, str(tmp_path)],
        cwd=REPO_ROOT, check=True, timeout=15,
    )


def test_verify_tree_rejects_one_sided_subsystem_links() -> None:
    script = """
      import assert from "node:assert/strict";
      import { evaluateVerifyTreeDrift } from "./loopx/control_plane/verify_tree/drift_guard.ts";
      import { LOOPX_VERIFY_TREE_PACK } from "./loopx/control_plane/verify_tree/pack_loopx.ts";

      const validate = (pack) => evaluateVerifyTreeDrift({ pack, checkRepoFilesystem: false });
      assert.ok(validate(LOOPX_VERIFY_TREE_PACK).ok);

      for (const [collection, parentId, parentField] of [
        ["journeys", "J08", "parentJourneyIds"],
        ["benchmarks", "B01", "parentBenchmarkIds"],
      ]) {
        for (const missingParentDeclaration of [false, true]) {
          const pack = structuredClone(LOOPX_VERIFY_TREE_PACK);
          const branch = pack.subsystemBranches.find(({ id }) => id === "S3");
          const parent = pack[collection].find(({ id }) => id === parentId);
          assert.ok(branch[parentField].includes(parentId));
          assert.ok(parent.subsystemBranchIds.includes(branch.id));

          if (missingParentDeclaration) {
            parent.subsystemBranchIds = parent.subsystemBranchIds.filter((id) => id !== branch.id);
          } else {
            branch[parentField] = branch[parentField].filter((id) => id !== parentId);
          }

          const report = validate(pack);
          const subject = missingParentDeclaration ? branch.id : parentId;
          assert.equal(report.ok, false);
          assert.ok(report.findings.some((finding) =>
            finding.code === "BROKEN_NODE_REF" && finding.subject === subject));
        }
      }

      const cyclic = structuredClone(LOOPX_VERIFY_TREE_PACK);
      const branch = cyclic.subsystemBranches.find(({ id }) => id === "S3");
      branch.efficiencyGate = {
        metricSummary: "Branch impact",
        hardPrerequisiteIds: ["J08"],
        onPrerequisiteFailure: "diagnostic_only",
      };
      assert.ok(validate(cyclic).findings.some((finding) => finding.code === "DAG_CYCLE"));
    """
    result = subprocess.run(
        ["node", "--no-warnings", "--experimental-strip-types", "--input-type=module", "-e", script],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("pack_id", "invariant"),
    [
        ("sample.pipeline", "Completion order matches dispatch order"),
        ("sample.interaction", "Approval binds the current revision"),
    ],
)
def test_domain_pack_tree_checks_manifest_binding_without_running_leaves(
    pack_id: str, invariant: str, tmp_path: Path,
) -> None:
    module = (REPO_ROOT / "loopx/control_plane/verify_tree/index.ts").as_uri()
    script = f"""
      import assert from "node:assert/strict";
      import {{ execFileSync }} from "node:child_process";
      import {{ createHash }} from "node:crypto";
      import {{ existsSync, mkdirSync, writeFileSync }} from "node:fs";
      import {{ join }} from "node:path";
      import {{ runDomainPackOperator, validateDomainPackTree }} from {json.dumps(module)};
      import {{ qualifyDomainPackExecution, validateDomainPackManifest }} from "./loopx/control_plane/domain_pack/manifest.ts";
      import {{ validateDomainPackInput }} from "./loopx/control_plane/verify_tree/domain_pack_validate_cli.ts";
      const [id, invariant, scratch] = process.argv.slice(1);
      const tree = {{
        packId: id, packVersion: "1.0.0", zeroEgressRequired: true,
        rfcPair: ["example.en.md", "example.zh.md"],
        rootOutcome: {{ kind: "root_outcome", id: "root", statement: invariant,
          metaInvariants: [], domainIds: ["domain", "other"] }},
        domains: [{{ kind: "domain", id: "domain", title: invariant,
          journeyIds: ["journey"], benchmarkIds: ["bench"] }},
          {{ kind: "domain", id: "other", title: "Other domain", journeyIds: [], benchmarkIds: [] }}],
        systemInvariants: [], subsystemBranches: [],
        benchmarks: [{{ kind: "benchmark", id: "bench", domainId: "domain",
          title: "Sample throughput", tier: "tier0_tier1_microbench", maturity: "planned_gap",
          failureModesCovered: ["Throughput falls"], requiresSystemInvariants: [],
          counterexample: "The throughput falls while behavior holds",
          leafBindings: [{{ id: "benchmark-oracle", runner: "out_of_tree_oracle",
            lifecycle: "active", path: "intentionally-absent/bench.json",
            writeBoundaryIsolated: true, summary: "Out-of-tree benchmark oracle" }}],
          efficiencyGate: {{ metricSummary: "Sample throughput", hardPrerequisiteIds: ["journey"],
            onPrerequisiteFailure: "diagnostic_only" }} }}],
        journeys: [{{ kind: "journey", id: "journey", domainId: "domain",
          title: invariant, maturity: "planned_gap", productInvariants: [invariant],
          requiresSystemInvariants: [], counterexample: "The invariant fails",
          leafBindings: [{{ id: "oracle", runner: "out_of_tree_oracle",
            lifecycle: "active", path: "intentionally-absent/oracle.json",
            writeBoundaryIsolated: true, summary: "Out-of-tree oracle" }}] }}],
      }};
      const manifest = {{
        schema_version: "loopx_domain_pack_manifest_v0", pack_id: id,
        pack_version: "1.0.0", title: invariant,
        capabilities: [{{ capability_id: "sample.operator", kind: "operator",
          entrypoint: "operator.ts", side_effect: "read_only", requires_network: false }}],
        verify_tree_pack: {{ pack_id: id, tiers: ["L0_core", "L1_public"],
          optional_for_public_contributors: false }},
        external_event_ledger: {{ enabled: true, schema_version: "loopx_external_event_ledger_v0",
          editable_by_owner: true, zero_egress_required: true }},
        byoc_policy: {{ zero_egress_required: true, network_policy: "zero_egress",
          allowed_hosts: [], require_telemetry_suppressed: true }},
        authority_policy: {{ grants_goal_authority: false, grants_merge_authority: false,
          require_explicit_owner_gate_for_external_writes: true }},
      }};
      assert.deepEqual(validateDomainPackTree(manifest, tree),
        {{ ok: true, violations: [], findings: [] }});
      // Exercise the CLI decoder for every declaration in this process. The
      // subprocess checks below cover stdin, stdout and all three exit codes.
      const validate = (candidate) => validateDomainPackInput({{ manifest, tree: candidate }});
      for (const runner of ["paired_abba", "out_of_tree_seal"]) {{
        const benchmarks = tree.benchmarks.map(bench => ({{
          ...bench, leafBindings: bench.leafBindings.map(leaf => ({{ ...leaf, runner }})),
        }}));
        const response = validate({{ ...tree, benchmarks }});
        assert.equal(response.exitCode, 0);
        assert.equal(response.result.ok, true);
      }}
      const [primary, other] = tree.domains;
      const brokenMembership = [
        ["domain", {{ ...tree, rootOutcome: {{ ...tree.rootOutcome, domainIds: ["other"] }} }}],
      ];
      for (const [field, node] of [["journeyIds", "journey"], ["benchmarkIds", "bench"]]) {{
        brokenMembership.push(
          [node, {{ ...tree, domains: [{{ ...primary, [field]: [] }}, other] }}],
          ["other", {{ ...tree, domains: [primary, {{ ...other, [field]: [node] }}] }}],
        );
      }}
      for (const [subject, candidate] of brokenMembership) {{
        const {{ exitCode, result }} = validate(candidate);
        assert.equal(exitCode, 1);
        assert.equal(result.ok, false);
        assert.ok(result.findings.some(f => f.code === "BROKEN_NODE_REF" && f.subject === subject));
      }}
      const wrongTree = validate({{ ...tree, packId: "other.pack" }});
      assert.equal(wrongTree.exitCode, 1);
      assert.equal(wrongTree.result.ok, false);
      assert.equal(wrongTree.result.violations[0].field, "verify_tree_pack.pack_id");
      assert.equal(wrongTree.result.violations[0].code, "domain_verify_tree_pack_id_mismatch");
      const weaker = validateDomainPackTree(manifest, {{ ...tree, zeroEgressRequired: false }});
      assert.equal(weaker.ok, false);
      assert.equal(weaker.violations[0].field, "zeroEgressRequired");
      for (const [byocRequired, ledgerEnabled, ledgerRequired, expectedRequired] of [
        [false, true, true, true],
        [true, true, false, true],
        [false, true, false, false],
        [false, false, true, false],
      ]) {{
        const policy = {{
          ...manifest,
          byoc_policy: {{ ...manifest.byoc_policy, zero_egress_required: byocRequired }},
          external_event_ledger: {{
            ...manifest.external_event_ledger,
            enabled: ledgerEnabled, zero_egress_required: ledgerRequired,
          }},
        }};
        const {{ exitCode, result: declaration }} = validateDomainPackInput({{
          manifest: policy, tree: {{ ...tree, zeroEgressRequired: false }},
        }});
        assert.equal(exitCode, expectedRequired ? 1 : 0);
        const qualification = qualifyDomainPackExecution({{ manifest: policy, env: {{}} }});
        assert.equal(declaration.ok, !expectedRequired);
        assert.equal(qualification.zero_egress_enforced, expectedRequired);
        assert.equal(qualification.qualified, !expectedRequired);
        if (expectedRequired) {{
          assert.equal(declaration.violations[0].code, "domain_verify_tree_zero_egress_required");
          assert.ok(qualification.violations.some((finding) => finding.code === "byoc_zero_egress_env_required"));
        }}
      }}
      const broken = validateDomainPackTree(manifest, {{
        ...tree, rootOutcome: {{ ...tree.rootOutcome, domainIds: ["missing-domain"] }},
      }});
      assert.equal(broken.ok, false);
      assert.ok(broken.findings.some((finding) => finding.code === "BROKEN_NODE_REF"));

      const input = {{ manifest, tree, capabilityId: "sample.operator", input: [] }};
      const host = {{
        workspace: {{ repository: "", commit: "" }},
        qualification: {{ env: {{}} }},
        operator: {{
          manifestDigest: validateDomainPackManifest(manifest).manifest_digest,
          capabilityId: input.capabilityId,
          run: async () => assert.fail("A rejected declaration reached the operator"),
        }},
      }};
      const badManifest = await runDomainPackOperator({{ ...input, manifest: null }}, host);
      assert.equal(badManifest.ok, false);
      const ledger = {{ englishPath: "proof.md", chinesePath: "proof.zh.md", lifecycle: "active" }};
      const mixed = [ledger, {{ ...ledger, englishPath: "././proof.md", lifecycle: "pending_pr_reservation" }}];
      const mixedTree = {{ ...tree, journeys: [{{ ...tree.journeys[0], ledgerRefs: mixed }}] }};
      const conflict = await runDomainPackOperator({{ ...input, tree: mixedTree }}, host);
      assert.equal(conflict.ok, false);
      assert.deepEqual(conflict.findings.map(f => f.code), ["LEDGER_MIRROR_MISMATCH"]);
      const group = {{ kind: "domain", id: "other-domain", title: "Other domain",
                      journeyIds: [], benchmarkIds: [] }};
      const structuralGate = {{
        ...tree,
        rootOutcome: {{ ...tree.rootOutcome, domainIds: [...tree.rootOutcome.domainIds, group.id] }},
        domains: [...tree.domains, group],
        journeys: [{{ ...tree.journeys[0], efficiencyGate: {{ metricSummary: "Cost",
          hardPrerequisiteIds: [group.id], onPrerequisiteFailure: "diagnostic_only" }} }}],
      }};
      const invalidGate = validateDomainPackTree(manifest, structuralGate);
      assert.equal(invalidGate.ok, false, "A structural Domain cannot qualify an efficiency gate");
      assert.deepEqual(invalidGate.findings.map((finding) => [finding.code, finding.subject]),
        [["BROKEN_NODE_REF", "journey"]]);
      const wrongBinding = await runDomainPackOperator({{
        ...input, tree: {{ ...tree, packId: "other.tree" }},
      }}, host);
      assert.equal(wrongBinding.violations[0].code, "domain_verify_tree_pack_id_mismatch");
      const unregistered = await runDomainPackOperator({{ ...input, capabilityId: "other.operator" }}, host);
      assert.equal(unregistered.violations[0].code, "domain_pack_operator_not_registered");
      const unguarded = await runDomainPackOperator(input, host);
      assert.ok(unguarded.violations.some((finding) => finding.code === "byoc_zero_egress_guard_unavailable"));

      const verifier = join(scratch, "external");
      const repository = join(scratch, "candidate");
      const git = (cwd, ...args) => execFileSync("git", ["-C", cwd, ...args],
        {{ encoding: "utf8" }}).trim();
      const commit = (cwd) => {{
        git(cwd, "add", "--", ".");
        git(cwd, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "Pin fixture");
        return git(cwd, "rev-parse", "HEAD");
      }};
      for (const cwd of [verifier, repository]) {{
        mkdirSync(cwd);
        git(cwd, "init", "-q", "--template=");
      }}
      const tier = "L2_private_deep";
      const sha = (value) => createHash("sha256").update(value).digest("hex");
      mkdirSync(join(verifier, "suites"));
      writeFileSync(join(verifier, "suites/test_oracle.py"), "def test_ok(): pass\\n");
      const externalBytes = JSON.stringify({{
        schema_version: "domain_verify_tree_pack_manifest_v2",
        pack_id: id, tier,
        suite_discovery: {{ dir: "suites", pattern: "test_*.py" }},
      }});
      writeFileSync(join(verifier, "manifest.json"), externalBytes);
      const v2CanonicalSha = sha([
        "domain_verify_tree_pack_manifest_v2",
        `manifest\\t${{sha(externalBytes)}}`,
        `suite\\tsuites/test_oracle.py\\t${{sha("def test_ok(): pass\\n")}}`,
      ].join("\\n") + "\\n");
      const externalHead = commit(verifier);
      writeFileSync(join(repository, "operator.ts"), "fixture");
      const candidate = commit(repository);
      const pin = {{
        pack_id: id, repository: "public/reference", tier, manifest_path: "manifest.json",
        mount_env_var: "REFERENCE_VERIFY_TREE_MOUNT",
        pinned_revision: externalHead, manifest_sha256: v2CanonicalSha,
      }};
      const privateManifest = {{
        ...manifest, verify_tree_pack: {{
          ...manifest.verify_tree_pack, tiers: ["L0_core", "L1_public", tier],
          pinned_revision: externalHead, manifest_sha256: pin.manifest_sha256,
        }},
      }};
      const privateInput = {{ ...input, manifest: privateManifest }};
      assert.ok(validateDomainPackTree(privateManifest, {{ ...tree, externalPackBindings: [pin] }}).ok);

      const behaviorGate = {{
        kind: "system_invariant", id: "behavior", title: invariant,
        ownerContract: "sample contract", maturity: "qualified_on_main",
        predicateSummary: invariant, counterexample: "The invariant fails",
        leafBindings: tree.journeys[0].leafBindings,
      }};
      const withTaxLimit = (maxControlPlaneTaxRatio) => ({{
        ...tree, systemInvariants: [behaviorGate],
        journeys: [{{ ...tree.journeys[0], efficiencyGate: {{
          metricSummary: "Control-plane tax", hardPrerequisiteIds: [behaviorGate.id],
          maxControlPlaneTaxRatio, onPrerequisiteFailure: "diagnostic_only",
        }} }}],
      }});

      let calls = 0;
      let workspacePath;
      const externalHost = {{
        workspace: {{ repository, commit: candidate }},
        qualification: {{
          env: {{ LOOPX_BYOC_ZERO_EGRESS: "1", [pin.mount_env_var]: verifier }},
          byoc_guard: {{ ready: true, reason: "test_observation", telemetry_suppressed: true }},
        }},
        externalVerifyTree: pin,
        operator: {{
          ...host.operator,
          manifestDigest: validateDomainPackManifest(privateManifest).manifest_digest,
          run: async (_, workspace) => {{
            calls++;
            workspacePath = workspace.cwd;
            return git(workspace.cwd, "rev-parse", "HEAD");
          }},
        }},
      }};
      for (const invalidLimit of [NaN, Infinity, -Infinity, -0.01, 0, 0.2501]) {{
        const thresholdInput = {{ ...privateInput, tree: withTaxLimit(invalidLimit) }};
        const invalid = await runDomainPackOperator(thresholdInput, externalHost);
        assert.equal(invalid.ok, false, `Accepted tax limit ${{invalidLimit}}`);
        assert.deepEqual(invalid.findings.map((item) => [item.code, item.subject]),
          [["INVALID_EFFICIENCY_GATE", "journey"]]);
        assert.equal(calls, 0);
      }}
      assert.ok(validateDomainPackTree(manifest, withTaxLimit(0.25)).ok);
      const verified = await runDomainPackOperator({{ ...privateInput, tree: withTaxLimit(0.05) }}, externalHost);
      assert.ok(verified.ok, JSON.stringify(verified));
      assert.equal(verified.output, candidate);
      assert.deepEqual(verified.observedExternalVerifyTree, {{
        pack_id: id, status: "mounted_verified", pinned_revision: externalHead,
        manifest_sha256: pin.manifest_sha256, tiers: [tier],
      }});
      assert.equal(calls, 1);
      assert.ok(!existsSync(workspacePath));
      // Use real disposable checkouts for both acquisition routes. The
      // fixture checks selection and ownership, not snapshot fidelity.
      const events = [];
      const acquire = (method) => async (source) => {{
        events.push(method);
        const cwd = join(scratch, "host-checkout");
        git(source.repository, "worktree", "add", "--detach", cwd, source.commit);
        return {{
          cwd, commit: git(cwd, "rev-parse", "HEAD"),
          teardown: async () => {{
            events.push("teardown");
            git(source.repository, "worktree", "remove", "--force", cwd);
          }},
        }};
      }};
      const prepare = acquire("prepare");
      const snapshotOrFork = acquire("fork");
      const runHosted = (workspaceProvider, preferSnapshotOrFork, qualification = externalHost.qualification) =>
        runDomainPackOperator({{ ...privateInput, preferSnapshotOrFork: true }}, {{
          ...externalHost, qualification, workspaceProvider,
          workspace: {{ ...externalHost.workspace, preferSnapshotOrFork }},
          operator: {{ ...externalHost.operator, run: async (_, workspace) => {{
            events.push("exec");
            assert.deepEqual(Object.keys(workspace).sort(), ["commit", "cwd"]);
            return git(workspace.cwd, "rev-parse", "HEAD");
          }} }},
        }});
      const refused = await runHosted({{ prepare, snapshotOrFork }}, true, {{
        ...externalHost.qualification, byoc_guard: null,
      }});
      assert.equal(refused.ok, false);
      assert.deepEqual(events, []);
      for (const [provider, prefer, method] of [
        [{{ prepare }}, true, "prepare"],
        [{{ prepare, snapshotOrFork }}, undefined, "prepare"],
        [{{ prepare, snapshotOrFork }}, true, "fork"],
      ]) {{
        const result = await runHosted(provider, prefer);
        assert.deepEqual(events.splice(0), [method, "exec", "teardown"]);
        assert.equal(result.output, candidate);
        assert.equal(result.commit, candidate);
        assert.deepEqual(result.qualification, verified.qualification);
        assert.ok(!existsSync(join(scratch, "host-checkout")));
      }}
      const unavailableFork = new Error("fork unavailable");
      await assert.rejects(runHosted({{ prepare, snapshotOrFork: async () => {{
        events.push("failed fork");
        throw unavailableFork;
      }} }}, true), error => error === unavailableFork);
      assert.deepEqual(events, ["failed fork"]);
      const detachedDomain = await runDomainPackOperator({{
        ...privateInput, tree: {{ ...tree, rootOutcome: {{ ...tree.rootOutcome, domainIds: ["other"] }} }},
      }}, externalHost);
      assert.equal(detachedDomain.ok, false);
      assert.ok(detachedDomain.findings.some((finding) =>
        finding.code === "BROKEN_NODE_REF" && finding.subject === "domain"));
      assert.equal(calls, 1);
      const unavailable = await runDomainPackOperator(privateInput, {{
        ...externalHost,
        qualification: {{
          ...externalHost.qualification,
          env: {{ LOOPX_BYOC_ZERO_EGRESS: "1" }},
          mounted_verify_tree_packs: [verified.observedExternalVerifyTree],
        }},
      }});
      assert.equal(unavailable.violations[0].code, "verify_tree_pack_not_mounted");
      for (const [binding, finding] of [
        [{{ ...pin, pinned_revision: "0".repeat(40) }}, "EXTERNAL_PACK_REVISION_MISMATCH"],
        [{{ ...pin, manifest_sha256: "0".repeat(64) }}, "EXTERNAL_PACK_MANIFEST_MISMATCH"],
      ]) {{
        const mismatch = await runDomainPackOperator(privateInput, {{ ...externalHost, externalVerifyTree: binding }});
        assert.equal(mismatch.violations[0].code, "verify_tree_pack_unverified");
        assert.ok(mismatch.findings.some((item) => item.code === finding));
      }}
      const wrongTier = await runDomainPackOperator(privateInput, {{
        ...externalHost, externalVerifyTree: {{ ...pin, tier: "L3_private_eval" }},
      }});
      assert.equal(wrongTier.violations[0].code, "domain_verify_tree_external_binding_mismatch");
      assert.equal(calls, 1);
      assert.equal(git(repository, "worktree", "list", "--porcelain").split("worktree ").length, 2);
      console.log(JSON.stringify({{ manifest, tree, mixedTree }}));
    """
    proc = subprocess.run(
        ["node", "--no-warnings", "--experimental-strip-types", "--input-type=module",
         "-e", script, pack_id, invariant, str(tmp_path)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr

    cli = REPO_ROOT / "loopx/control_plane/verify_tree/domain_pack_validate_cli.ts"
    request = json.loads(proc.stdout)
    mixed_tree = request.pop("mixedTree")
    bad_tree = {**request, "tree": {**request["tree"], "relatedOpenPrWatches": [None]}}

    def validate(value: dict[str, Any], exit_code: int) -> dict[str, Any]:
        result = subprocess.run(
            ["node", "--no-warnings", "--experimental-strip-types", str(cli)],
            input=json.dumps(value),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert result.returncode == exit_code, result.stderr
        response = json.loads(result.stdout)
        assert response["ok"] is (exit_code == 0)
        return response

    validate(request, 0)
    response = validate(request | {"tree": mixed_tree}, 1)
    assert [item["code"] for item in response["findings"]] == ["LEDGER_MIRROR_MISMATCH"]
    invalid = validate(bad_tree, 2)
    assert invalid["violations"][0]["code"] == "invalid_domain_pack_validation_input"
