"""Local interaction oracle. Only synthetic records enter the capability providers."""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, Never

from loopx.capabilities import reliability_diagnostics as diagnostics
from loopx.capabilities.context_providers.base import ContextProviderItem, ContextProviderRetrieval
from loopx.capabilities.decision_context import (
    build_decision_evidence_packet,
    build_decision_outcome_receipt,
    build_decision_proposal,
)
from loopx.capabilities.reward_memory.application import (
    REWARD_MEMORY_ACTIVE_RECORD_SCHEMA_VERSION,
    build_reward_memory_recall_request,
    execute_reward_memory_recall,
)

BUILTINS = ("decision-context", "reward-memory", "reliability-diagnostics", "benchmark-toolkit")
GOAL = "goal:sample"
OBSERVED = "2026-09-01T12:00:10Z"
REVIEW = "2026-09-01T12:06:00Z"
SCOPE = {"workspace_ref": "workspace:sample", "project_ref": "project:sample"}
SURFACE = "sample.interaction"
LOCATION = "memory://resources/sample/feedback"
CORPUS = "interaction_feedback"
RULE = "Require fresh approval after a revision."


class LocalFeedback:
    """Return a superseded revision first to exercise filtering before the result bound."""

    provider_id = "fixture_provider"

    def retrieve(self, **request: Any) -> ContextProviderRetrieval:
        hits = []
        for revision in (1, 2):
            summary = RULE if revision == 2 else "Reuse earlier approvals."
            record = {
                "schema_version": REWARD_MEMORY_ACTIVE_RECORD_SCHEMA_VERSION,
                "candidate_ref": f"feedback:{revision}",
                "target_class": "hard_policy",
                "corpus_id": CORPUS,
                "scope": {**SCOPE, "surface_ids": [SURFACE], "revision_ref": f"revision:{revision}"},
                "lifecycle": {"state": "active"},
                "content_summary": summary,
            }
            hits.append(
                ContextProviderItem(
                    resource_ref=f"{LOCATION}/{revision}",
                    summary=summary,
                    content=json.dumps(record),
                    score=1.0,
                )
            )
        return ContextProviderRetrieval(
            provider=self.provider_id,
            namespace=request["namespace"],
            status="completed",
            query_summary=request["query_summary"],
            observed_at=request["observed_at"],
            search_performed=True,
            read_performed=True,
            items=tuple(hits[: request["max_results"]]),
            requested_limit=request["max_results"],
        )

    def sync(self, **kwargs: Any) -> Never:
        raise AssertionError("local replay cannot write feedback")


def recall(revision: str) -> dict[str, Any]:
    provider = LocalFeedback()
    binding = {"corpus_id": CORPUS, "provider_id": provider.provider_id}
    context = {**SCOPE, "surface_id": SURFACE}
    request = build_reward_memory_recall_request(
        {
            **binding,
            "class_id": "hard_policy",
            "owner_ref": "provider_scope_owner",
            "source_of_truth": "reviewed_owner_feedback",
            "read_authority": "module_scoped",
            "write_authority": "provider_managed",
            "scope": {**SCOPE, "surface_ids": [SURFACE]},
            "freshness": {"mode": "revision_bound", "source_revision": revision},
            "lifecycle": {"state": "active", "supersedes": []},
            "retrieval": {
                "index_required": True,
                "readback_required": True,
                "application_receipt_required": True,
            },
            "maintenance": {
                "writeback_triggers": ["reviewed_candidate"],
                "closure_policy": "provider_write_then_revision_verified_read",
                "retirement_authority": "provider_scope_owner",
            },
            "privacy": {"visibility": "private", "raw_content_in_registry": False},
            "provider_scope_ref_digest": hashlib.sha256(LOCATION.encode()).hexdigest()[:16],
        },
        {
            **context,
            "revision_ref": revision,
            "mode": "function_boundary",
            "queries": [{"query": "What requires reapproval?", "query_summary": "Approval policy"}],
            "limit": 1,
            "observed_at": OBSERVED,
            "conflict_state": "clear",
            "freshness_context": {"source_truth_current": True, "source_revision": revision},
            "raw_content_captured": False,
        },
        read_authority_checkpoint={
            **context,
            "verified": True,
            "corpus_id": CORPUS,
            "read_authority": "module_scoped",
            "source_ref": "sample:scope",
        },
    )
    session = execute_reward_memory_recall(
        request,
        provider=provider,
        provider_binding={
            **binding,
            "namespace": "reward_memory",
            "scope_ref": LOCATION,
            "timeout_seconds": 5,
            "setup_hints": {},
        },
    )
    packet = session.public_packet
    assert packet["result_readback_verified"] and not packet["external_writes_performed"]
    assert packet["filtered_reason_counts"] == {"scope_filtered": 1}
    (item,) = session.items
    assert item.content_summary == RULE and item.candidate_ref == "feedback:2"
    assert all(value not in json.dumps(packet) for value in (LOCATION, RULE, "Reuse earlier approvals."))
    return {
        "claim_id": item.candidate_ref,
        "summary": "One current policy was recalled.",
        "provider_ref": packet["results"][0]["memory_ref"],
        "source_ref": "sample:policy",
        "source_revision": revision,
        "observed_at": OBSERVED,
        "exact_read_verified": True,
    }


def observe(events: list[list[Any]]) -> dict[str, bool]:
    observer = diagnostics.ShadowObserverIntake(
        provider_id=diagnostics.DSH_PROVIDER_ID,
        observer_id="sample",
        goal_id=GOAL,
        clock_source=diagnostics.ClockSource.FIXTURE,
        run_identity=diagnostics.ObserverRunIdentity(
            worker_id="sample",
            model_id="local",
            task_id="interaction",
            environment_id="local",
            tools_id="sample",
            budget_id="bounded",
            adapter_revision="v1",
            observer_revision="v1",
        ),
        event_sources=("sample",),
        source_fields_consumed=("action",),
    )
    for index, (action, _) in enumerate(events):
        accepted = observer.observe(
            {
                "schema_version": diagnostics.OBSERVER_ENVELOPE_SCHEMA_VERSION,
                "capability_id": diagnostics.CAPABILITY_ID,
                "provider_id": observer.provider_id,
                "observer_id": observer.observer_id,
                "goal_id": GOAL,
                "session_id": "sample",
                "agent_id": "operator",
                "sequence": index,
                "observed_at": f"2026-09-01T12:00:{index:02d}Z",
                "clock": {"source": observer.clock_source.value, "uncertainty_ms": 0},
                "event_kind": diagnostics.ObserverEventKind.TOOL_CALLED.value,
                "summary": {"tool_name": action},
                "source_refs": {"event_seq": str(index)},
            }
        )
        assert accepted
    records: list[dict[str, Any]] = []
    observer.flush(records.extend, emitted_at=OBSERVED)
    reading = diagnostics.read_ledger(records, goal_id=GOAL)
    current = diagnostics.build_diagnostic_projection(reading, as_of=OBSERVED)
    delayed = diagnostics.build_diagnostic_projection(reading, as_of=REVIEW)
    assert delayed["authority"] == delayed["worker_influence"] == "none"
    assert not current["stall"]["detected"] and delayed["stall"]["detected"]
    return {
        "stall_after_silence": delayed["stall"]["detected"],
        "repetition": current["repetition"]["detected"],
    }


def evaluate_replay(
    ledger: dict[str, Any],
    events: list[list[Any]],
    expected: list[int],
    observed: list[int],
    defective: list[int],
) -> dict[str, Any]:
    """The fixed oracle trace alone scores the operator. Diagnostics never steer it."""
    revision = f"revision:{ledger['revision']}"
    claim = recall(revision)
    decision_id = f"decision:{ledger['digest'][:16]}"
    evidence = build_decision_evidence_packet(
        goal_id=GOAL,
        decision_id=decision_id,
        observed_at=OBSERVED,
        recalled_claims=[claim],
        changed_facts=[
            {
                "fact_id": "fact:revision",
                "summary": "The previous revision was superseded.",
                "source_ref": ledger["event"],
                "source_revision": revision,
                "observed_at": OBSERVED,
            }
        ],
    )
    option = {"option_id": "option:replay", "summary": "Check approval freshness."}
    proposal = build_decision_proposal(
        goal_id=GOAL,
        decision_id=decision_id,
        evidence_packet_ref=evidence["packet_ref"],
        observed_at=OBSERVED,
        review_at=REVIEW,
        objective_scores=[{"objective_id": "integrity", "score": 1, "rationale": "Avoid stale writes."}],
        recommended_decision={**option, "rationale": "Revision changed.", "confidence": 1},
    )
    assert proposal["authority_confirmation_required"]
    assert proposal["evidence_packet_ref"] == evidence["packet_ref"]
    results = []
    for run, trace in enumerate((observed, defective)):
        status = "verified" if trace == expected else "refuted"
        outcome = build_decision_outcome_receipt(
            goal_id=GOAL,
            decision_id=decision_id,
            proposal_packet_ref=proposal["packet_ref"],
            recorded_at=REVIEW,
            review_at=REVIEW,
            verification_status=status,
            accepted_decision={**option, "accepted_by": "sample:fixture", "accepted_at": OBSERVED},
            observed_outcomes=[
                {
                    "outcome_id": f"outcome:trace:{run}",
                    "summary": "Compared every commit count.",
                    "evidence_ref": "trace:" + hashlib.sha256(json.dumps(trace).encode()).hexdigest(),
                    "status": status,
                    "observed_at": REVIEW,
                }
            ],
        )
        assert outcome["proposal_packet_ref"] == proposal["packet_ref"]
        assert outcome["reward_memory_candidate_eligible"] == (trace == expected)
        assert not any(p["capability"]["creates_authority"] for p in (evidence, proposal, outcome))
        results.append(outcome["verification_status"])
    assert results == ["verified", "refuted"]
    return {
        "revision": revision,
        "feedback": claim["claim_id"],
        "outcomes": results,
        "diagnostics": observe(events),
    }


def score_retries(run_json: Callable[[list[str], Any], Any]) -> dict[str, Any]:
    """Use the same acceptance owner as the pipeline. Observer signals stay read-only."""
    from domain_pack_compute import paired_receipt

    judge = Path(__file__).with_name("domain-pack-interaction.mts")
    result = run_json(["node", "--no-warnings", str(judge), sys.executable], None)
    trials = result["trials"]
    strict, stale, retry = trials
    assert result["tampering_rejected"] and result["requested"] == 3
    assert len({trial["acceptance_basis_ref"] for trial in trials}) == 1
    assert len({trial["candidate_ref"] for trial in trials}) == 3
    assert strict["value"] == stale["value"] == 0 and retry["value"] == 1

    def receipt(trial: dict[str, Any], *, expired: bool = False) -> dict[str, Any]:
        return paired_receipt(
            trial,
            metric_node_id="interaction.rework",
            metric="extra_retries",
            unit="per_requested_apply",
            stale=expired,
        )

    statuses = {}
    for trial in trials:
        assert trial["baseline_value"] == 1
        assert trial["checks"] == {"baseline": True, "candidate": trial is not stale}
        scored = receipt(trial)
        point = scored["metric_trajectory_point"]
        assert point["failing_gate_ids"] == (["candidate"] if trial is stale else [])
        assert scored["ratchet_eligible"] is (trial is strict)
        statuses[trial["mode"]] = point["status"]
    assert statuses == {
        "strict": "promoted",
        "stale": "diagnostic_only",
        "retry": "regressed",
    }
    expired = receipt(strict, expired=True)
    assert expired["mismatched_gate_ids"] == ["baseline", "candidate"]
    assert not expired["ratchet_eligible"]
    assert expired["metric_trajectory_point"]["status"] == "diagnostic_only"
    return {
        "requested_applies": result["requested"],
        "baseline_retry_rate": strict["baseline_value"],
        "retry_rate": strict["value"],
        "status": statuses,
        "stale_basis": expired["metric_trajectory_point"]["status"],
        "tampering_rejected": result["tampering_rejected"],
    }
