from __future__ import annotations

import json
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from loopx.capabilities.reward_memory.memory_utility import (
    build_reward_memory_utility_observation,
)
from loopx.capabilities.reward_memory.utility_reducer import (
    MEMORY_UTILITY_PROJECTION_SCHEMA_VERSION,
    MEMORY_UTILITY_REDUCER_VERSION,
    build_reward_memory_utility_projection,
    reduce_reward_memory_utility_observations,
    validate_reward_memory_utility_projection,
)


CREATED_AT = "2026-08-15T00:00:00Z"
MEMORY_A = "0123456789abcdef"
MEMORY_B = "fedcba9876543210"


def _application(memories: list[str] | None = None) -> dict[str, Any]:
    return {
        "schema_version": "reward_memory_application_receipt_v0",
        "application_id": "application:stage2",
        "artifact_ref": "artifact:stage2",
        "corpus_id": "reward-memory-corpus",
        "surface_id": "loopx.issue_fix",
        "mode": "function_boundary",
        "query_kind": "business_recall",
        "query_evidence": [
            {
                "query_digest": "aabbccddeeff0011",
                "query_summary": "bounded utility fixture",
                "exact_query_exposed": False,
            }
        ],
        "outcome": "applied",
        "memory_ref_digests": memories or [MEMORY_A],
        "reasoning_summary": "Applied the recalled guidance to the fixture.",
        "current_artifact_verified": True,
        "result_readback_verified": True,
        "provider_call_count": 1,
        "model_reasoning_preserved": True,
        "grants_new_action_authority": False,
        "external_writes_performed": False,
        "raw_content_captured": False,
    }


def _outcome(outcome_status: str = "succeeded") -> dict[str, Any]:
    return {
        "verified": True,
        "outcome_ref": "effect:stage2",
        "artifact_ref": "artifact:stage2",
        "outcome_status": outcome_status,
    }


def _context() -> dict[str, Any]:
    return {
        "scope": {
            "agent_id": "agent:stage2",
            "project_id": "project:loopx",
            "corpus_id": "reward-memory-corpus",
            "surface_id": "loopx.issue_fix",
        },
        "retrieval_snapshot_ref": "retrieval:stage2",
        "policy_snapshot_ref": "policy:stage2",
    }


def _proposal(
    *,
    memories: list[str] | None = None,
    label: str = "unknown",
    level: str = "item",
    basis: str = "insufficient",
    confidence: float = 0.0,
    evidence_refs: list[str] | None = None,
    evaluator_ref: str = "evaluator:stage2",
    evaluation_version: str = "evaluation:stage2",
) -> dict[str, Any]:
    context = _context()
    outcome = _outcome()
    return {
        "scope": deepcopy(context["scope"]),
        "application_id": "application:stage2",
        "artifact_ref": outcome["artifact_ref"],
        "outcome_ref": outcome["outcome_ref"],
        "outcome_status": outcome["outcome_status"],
        "retrieval_snapshot_ref": context["retrieval_snapshot_ref"],
        "policy_snapshot_ref": context["policy_snapshot_ref"],
        "memory_ref_digests": memories or [MEMORY_A],
        "utility_label": label,
        "attribution_level": level,
        "evidence_basis": basis,
        "confidence": confidence,
        "reason_codes": ["stage2_fixture"],
        "evidence_refs": evidence_refs or [],
        "evaluator_ref": evaluator_ref,
        "evaluation_version": evaluation_version,
    }


def _observation(
    *,
    application: dict[str, Any] | None = None,
    proposal: dict[str, Any] | None = None,
    outcome: dict[str, Any] | None = None,
    created_at: str = CREATED_AT,
) -> dict[str, Any]:
    context = _context()
    return build_reward_memory_utility_observation(
        application or _application(),
        outcome or _outcome(),
        context,
        proposal or _proposal(),
        created_at=created_at,
    )


def _reduce(observations: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
    context = _context()
    options = {
        "scope": context["scope"],
        "retrieval_snapshot_ref": context["retrieval_snapshot_ref"],
        "policy_snapshot_ref": context["policy_snapshot_ref"],
    }
    options.update(kwargs)
    return reduce_reward_memory_utility_observations(
        observations,
        **options,
    )


def test_labels_have_bounded_read_only_subjects() -> None:
    observations = [
        _observation(
            proposal=_proposal(
                label="helpful",
                basis="deterministic_effect",
                confidence=0.9,
                evidence_refs=["test:helpful"],
                evaluation_version="evaluation:helpful",
            )
        ),
        _observation(
            proposal=_proposal(
                label="harmful",
                basis="deterministic_effect",
                confidence=0.8,
                evidence_refs=["test:harmful"],
                evaluation_version="evaluation:harmful",
            )
        ),
        _observation(
            proposal=_proposal(
                label="neutral",
                basis="deterministic_effect",
                confidence=0.7,
                evidence_refs=["test:neutral"],
                evaluation_version="evaluation:neutral",
            )
        ),
        _observation(),
    ]
    projection = _reduce(observations)

    assert projection["schema_version"] == MEMORY_UTILITY_PROJECTION_SCHEMA_VERSION
    assert projection["accepted_observation_count"] == 4
    assert all(
        -1.0 <= subject["utility_estimate"] <= 1.0
        and 0.0 <= subject["confidence"] <= 1.0
        and 0.0 <= subject["uncertainty"] <= 1.0
        for subject in projection["subjects"]
    )
    assert projection["read_only"] is True
    assert projection["grants_new_action_authority"] is False
    assert projection["provider_write_performed"] is False
    assert projection["raw_content_captured"] is False


@pytest.mark.parametrize("outcome_status", ["succeeded", "failed"])
def test_task_outcome_alone_never_credits_memory(outcome_status: str) -> None:
    outcome = _outcome(outcome_status)
    application = _application([MEMORY_A, MEMORY_B])
    proposal = _proposal(memories=[MEMORY_A, MEMORY_B], level="set")
    proposal["outcome_status"] = outcome_status

    with pytest.raises(ValueError):
        build_reward_memory_utility_observation(
            {}, outcome, _context(), proposal, created_at=CREATED_AT
        )

    observation = _observation(
        application=application,
        proposal=proposal,
        outcome=outcome,
    )
    projection = _reduce([observation])

    assert projection["item_subject_count"] == 0
    assert projection["set_subject_count"] == 1
    subject = projection["subjects"][0]
    assert subject["attribution_level"] == "set"
    assert subject["memory_ref_digests"] == [MEMORY_A, MEMORY_B]
    assert subject["effective_utility_label"] == "unknown"
    assert subject["utility_estimate"] == 0.0


def test_exact_replay_is_a_noop_even_when_retry_timestamp_changes() -> None:
    first = _observation(created_at=CREATED_AT)
    retry = _observation(created_at="2026-08-15T00:05:00Z")
    assert first["observation_id"] == retry["observation_id"]

    projection = _reduce([first, retry])
    reversed_projection = _reduce([retry, first])

    assert projection["accepted_observation_count"] == 1
    assert projection["duplicate_observation_count"] == 1
    assert projection["conflicting_observation_count"] == 0
    assert len(projection["observation_history"]) == 1
    assert projection == reversed_projection


def test_conflict_counters_do_not_misclassify_replays() -> None:
    original = _observation(
        proposal=_proposal(
            label="helpful",
            basis="evaluator_inference",
            confidence=0.5,
            evidence_refs=["inference:counter"],
        )
    )
    retry = _observation(
        proposal=_proposal(
            label="helpful",
            basis="evaluator_inference",
            confidence=0.5,
            evidence_refs=["inference:counter"],
        ),
        created_at="2026-08-15T00:05:00Z",
    )
    conflicting = deepcopy(original)
    conflicting["utility_label"] = "harmful"

    projection = _reduce([original, retry, conflicting])

    assert projection["duplicate_observation_count"] == 1
    assert projection["conflicting_observation_count"] == 1
    assert projection["rejected_observation_count"] == 3


def test_equivalent_timezone_retry_is_order_independent() -> None:
    first = _observation(created_at="2026-08-15T00:00:00Z")
    equivalent = _observation(created_at="2026-08-15T01:00:00+01:00")
    assert first["observation_id"] == equivalent["observation_id"]

    forward = _reduce([first, equivalent])
    reverse = _reduce([equivalent, first])

    assert forward == reverse
    assert forward["observation_history"][0]["created_at"] == ("2026-08-15T00:00:00Z")


def test_same_identity_with_changed_judgment_is_quarantined() -> None:
    original = _observation(
        proposal=_proposal(
            label="helpful",
            basis="evaluator_inference",
            confidence=0.5,
            evidence_refs=["inference:one"],
        )
    )
    conflicting = deepcopy(original)
    conflicting["utility_label"] = "harmful"

    projection = _reduce([original, conflicting])

    assert projection["status"] == "review_required"
    assert projection["projection_ready"] is False
    assert projection["accepted_observation_count"] == 0
    assert projection["conflicting_observation_count"] == 1
    assert projection["rejected_observation_count"] == 2
    assert projection["rejections"][0]["reason_codes"] == [
        "conflicting_observation_delivery"
    ]
    assert projection["rejections"][0]["quarantine_proposed"] is True
    assert projection["rejections"][0]["automatic_deletion"] is False
    assert projection["rejections"][0]["action_authority_granted"] is False

    tampered = deepcopy(projection)
    tampered["rejections"][0]["quarantine_proposed"] = False
    with pytest.raises(ValueError, match="propose quarantine"):
        validate_reward_memory_utility_projection(tampered)


def test_strongest_unknown_blocks_weaker_directional_inference() -> None:
    weak = _observation(
        proposal=_proposal(
            label="helpful",
            basis="evaluator_inference",
            confidence=1.0,
            evidence_refs=["inference:weak"],
            evaluation_version="evaluation:weak-direction",
        )
    )
    explicit_unknown = _observation(
        proposal=_proposal(
            label="unknown",
            basis="owner_correction",
            confidence=1.0,
            evidence_refs=["owner:unknown"],
            evaluation_version="evaluation:owner-unknown",
        )
    )

    projection = _reduce([weak, explicit_unknown])
    subject = projection["subjects"][0]

    assert subject["effective_utility_label"] == "unknown"
    assert subject["effective_evidence_basis"] == "owner_correction"
    assert subject["utility_estimate"] == 0.0
    assert subject["review"]["state"] == "conflict"
    assert subject["review"]["reason_codes"] == ["strongest_evidence_unknown"]


def test_stronger_evidence_overrides_weaker_inference_without_erasing_history() -> None:
    weak = _observation(
        proposal=_proposal(
            label="helpful",
            basis="evaluator_inference",
            confidence=1.0,
            evidence_refs=["inference:helpful"],
            evaluation_version="evaluation:weak",
        )
    )
    strong = _observation(
        proposal=_proposal(
            label="harmful",
            basis="owner_correction",
            confidence=0.6,
            evidence_refs=["owner:correction"],
            evaluation_version="evaluation:strong",
        )
    )

    projection = _reduce([weak, strong])
    subject = projection["subjects"][0]

    assert subject["effective_utility_label"] == "harmful"
    assert subject["effective_evidence_basis"] == "owner_correction"
    assert subject["utility_estimate"] < 0
    assert subject["support"] == {
        "helpful": 1,
        "harmful": 1,
        "neutral": 0,
        "unknown": 0,
    }
    assert len(projection["observation_history"]) == 2


def test_same_tier_conflict_requires_review_and_is_order_independent() -> None:
    helpful = _observation(
        proposal=_proposal(
            label="helpful",
            basis="controlled_replay",
            confidence=0.8,
            evidence_refs=["replay:helpful"],
            evaluation_version="evaluation:helpful",
        )
    )
    harmful = _observation(
        proposal=_proposal(
            label="harmful",
            basis="controlled_replay",
            confidence=0.8,
            evidence_refs=["replay:harmful"],
            evaluation_version="evaluation:harmful",
        )
    )

    forward = _reduce([helpful, harmful])
    reverse = _reduce([harmful, helpful])

    assert forward == reverse
    assert forward["status"] == "review_required"
    assert forward["projection_ready"] is False
    assert forward["subjects"][0]["review"]["state"] == "conflict"
    assert forward["subjects"][0]["effective_utility_label"] == "unknown"


def test_set_attribution_never_creates_item_subjects() -> None:
    observation = _observation(
        application=_application([MEMORY_A, MEMORY_B]),
        proposal=_proposal(
            memories=[MEMORY_A, MEMORY_B],
            label="helpful",
            level="set",
            basis="deterministic_effect",
            confidence=0.9,
            evidence_refs=["effect:set"],
        ),
    )

    projection = _reduce([observation])

    assert projection["item_subject_count"] == 0
    assert projection["set_subject_count"] == 1
    assert projection["subjects"][0]["attribution_level"] == "set"
    assert projection["subjects"][0]["memory_ref_digests"] == [MEMORY_A, MEMORY_B]


def test_none_attribution_is_lineage_only() -> None:
    projection = _reduce([_observation()])
    subject = projection["subjects"][0]

    assert subject["attribution_level"] == "item"

    none_observation = _observation(
        proposal=_proposal(
            label="unknown",
            level="none",
            basis="insufficient",
            confidence=0.9,
        )
    )
    none_projection = _reduce([none_observation])
    none_subject = none_projection["subjects"][0]
    assert none_subject["attribution_level"] == "none"
    assert none_subject["utility_estimate"] == 0.0
    assert none_subject["review"]["state"] == "unresolved_attribution"


def test_scope_and_snapshot_mismatch_fail_closed() -> None:
    observation = _observation()
    wrong_scope = _reduce(
        [observation],
        scope={
            "agent_id": "agent:other",
            "project_id": "project:loopx",
            "corpus_id": "reward-memory-corpus",
            "surface_id": "loopx.issue_fix",
        },
    )
    wrong_snapshot = _reduce([observation], retrieval_snapshot_ref="retrieval:other")

    for rejected in (wrong_scope, wrong_snapshot):
        assert rejected["ok"] is False
        assert rejected["status"] == "rejected"
        assert rejected["projection_ready"] is False
        assert rejected["subjects"] == []
        assert rejected["read_only"] is True
    assert "scope_mismatch" in wrong_scope["rejections"][0]["reason_codes"]
    assert (
        "retrieval_snapshot_mismatch" in wrong_snapshot["rejections"][0]["reason_codes"]
    )


def test_previous_projection_identity_and_reducer_version_are_checked() -> None:
    observation = _observation()
    baseline = _reduce([observation])
    mismatch = _reduce(
        [observation],
        reducer_version="memory_utility_reducer_v1",
        previous_projection=baseline,
    )

    assert mismatch["ok"] is False
    assert mismatch["status"] == "rejected"
    assert mismatch["rejections"][0]["reason_codes"] == ["reducer_identity_mismatch"]
    assert baseline["reducer_version"] == MEMORY_UTILITY_REDUCER_VERSION


def test_malformed_observation_is_rejected_without_projection_state() -> None:
    malformed = _observation()
    malformed["schema_version"] = "memory_utility_observation_v99"

    projection = _reduce([malformed])

    assert projection["ok"] is False
    assert projection["status"] == "rejected"
    assert projection["accepted_observation_count"] == 0
    assert projection["subjects"] == []
    assert "observation_schema_mismatch" in projection["rejections"][0]["reason_codes"]


def test_overflowing_observation_number_is_rejected_fail_closed() -> None:
    malformed = _observation()
    malformed["confidence"] = 10**1000

    projection = _reduce([malformed])

    assert projection["ok"] is False
    assert projection["status"] == "rejected"
    assert projection["subjects"] == []
    assert projection["rejected_observation_count"] == 1
    assert projection["rejections"][0]["reason_codes"] == ["observation_malformed"]


def test_overflowing_projection_numbers_are_rejected_by_readback_validator() -> None:
    projection = _reduce([_observation()])

    for field in ("utility_estimate", "confidence", "uncertainty"):
        tampered = deepcopy(projection)
        tampered["subjects"][0][field] = 10**1000
        with pytest.raises(ValueError, match="numeric fields are invalid"):
            validate_reward_memory_utility_projection(tampered)

    history_tampered = deepcopy(projection)
    history_tampered["observation_history"][0]["confidence"] = 10**1000
    with pytest.raises(ValueError, match="history confidence is invalid"):
        validate_reward_memory_utility_projection(history_tampered)


def test_private_or_unknown_observation_fields_fail_closed() -> None:
    unsafe = _observation()
    unsafe["raw_prompt"] = "private prompt must never enter the projection"

    projection = _reduce([unsafe])

    assert projection["ok"] is False
    assert projection["status"] == "rejected"
    assert projection["subjects"] == []
    assert projection["rejections"][0]["reason_codes"] == ["observation_malformed"]


def test_reason_codes_use_typed_observation_failures_not_field_name_substrings() -> (
    None
):
    unknown_field = _observation()
    unknown_field["scope_hint"] = "not-a-scope-error"

    unknown_projection = _reduce([unknown_field])

    assert unknown_projection["status"] == "rejected"
    assert unknown_projection["rejections"][0]["reason_codes"] == [
        "observation_malformed"
    ]

    write_boundary = _observation()
    write_boundary["provider_write_performed"] = True

    boundary_projection = _reduce([write_boundary])

    assert boundary_projection["status"] == "rejected"
    assert boundary_projection["rejections"][0]["reason_codes"] == [
        "observation_write_boundary_violation"
    ]


def test_harmful_utility_only_proposes_attenuation_not_deletion_or_authority() -> None:
    harmful = _observation(
        proposal=_proposal(
            label="harmful",
            basis="deterministic_effect",
            confidence=0.95,
            evidence_refs=["test:regression"],
        )
    )
    projection = _reduce([harmful])
    review = projection["subjects"][0]["review"]

    assert review["state"] == "attenuation_proposed"
    assert review["proposed_action"] == "attenuate_or_review"
    assert review["automatic_deletion"] is False
    assert review["action_authority_granted"] is False
    assert projection["review_proposals"][0]["automatic_deletion"] is False


def test_projection_is_deterministic_and_validator_rejects_tampering() -> None:
    first = _observation(
        proposal=_proposal(
            label="helpful",
            basis="deterministic_effect",
            confidence=0.7,
            evidence_refs=["effect:one"],
            evaluation_version="evaluation:one",
        )
    )
    second = _observation(
        proposal=_proposal(
            label="neutral",
            basis="evaluator_inference",
            confidence=0.4,
            evidence_refs=["inference:two"],
            evaluation_version="evaluation:two",
        ),
        created_at="2026-08-16T00:00:00Z",
    )
    left = _reduce([first, second])
    right = _reduce([second, first])
    assert json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)

    tampered = deepcopy(left)
    tampered["subjects"][0]["utility_estimate"] = 2.0
    with pytest.raises(ValueError, match="out of bounds"):
        validate_reward_memory_utility_projection(tampered)


def test_builder_alias_returns_valid_projection() -> None:
    observation = _observation()
    context = _context()
    projection = build_reward_memory_utility_projection(
        [observation],
        scope=context["scope"],
        retrieval_snapshot_ref=context["retrieval_snapshot_ref"],
        policy_snapshot_ref=context["policy_snapshot_ref"],
    )
    assert validate_reward_memory_utility_projection(projection) == projection


def test_projection_validator_cross_binds_subject_latest_and_memory_digests() -> None:
    projection = _reduce([_observation()])

    latest_tampered = deepcopy(projection)
    latest_tampered["subjects"][0]["last_observation_id"] = "muo_" + "0" * 64
    with pytest.raises(ValueError, match="latest observation fields"):
        validate_reward_memory_utility_projection(latest_tampered)

    digest_tampered = deepcopy(projection)
    digest_tampered["subjects"][0]["memory_ref_digests"] = [MEMORY_B]
    with pytest.raises(ValueError, match="memory digests"):
        validate_reward_memory_utility_projection(digest_tampered)


def test_projection_validator_cross_binds_review_proposals_to_subjects() -> None:
    projection = _reduce(
        [
            _observation(
                proposal=_proposal(
                    label="harmful",
                    basis="deterministic_effect",
                    confidence=0.8,
                    evidence_refs=["effect:harmful"],
                )
            )
        ]
    )
    assert projection["review_proposals"]

    orphan = deepcopy(projection)
    orphan["review_proposals"][0]["subject_id"] = "mui_orphan"
    with pytest.raises(ValueError, match="unknown subject"):
        validate_reward_memory_utility_projection(orphan)

    stale = deepcopy(projection)
    stale["review_proposals"][0]["memory_ref_digests"] = [MEMORY_B]
    with pytest.raises(ValueError, match="memory digests"):
        validate_reward_memory_utility_projection(stale)


def test_projection_validator_rejects_inconsistent_delivery_and_state_counters() -> (
    None
):
    projection = _reduce([_observation()])
    duplicate_tampered = deepcopy(projection)
    duplicate_tampered["duplicate_observation_count"] = 1024
    with pytest.raises(ValueError, match="duplicate_observation_count"):
        validate_reward_memory_utility_projection(duplicate_tampered)

    empty = _reduce([])
    assert empty["status"] == "empty"
    assert validate_reward_memory_utility_projection(empty) == empty

    malformed = _observation()
    malformed["schema_version"] = "memory_utility_observation_v99"
    rejected = _reduce([malformed])
    assert rejected["status"] == "rejected"
    assert validate_reward_memory_utility_projection(rejected) == rejected


def test_projection_validator_rejects_private_or_unhashable_tampering() -> None:
    projection = _reduce([_observation()])

    private_ref = deepcopy(projection)
    private_ref["observation_history"][0]["outcome_ref"] = "viking://private/outcome"
    with pytest.raises(ValueError, match="canonical|opaque|fingerprint"):
        validate_reward_memory_utility_projection(private_ref)

    unhashable = deepcopy(projection)
    unhashable["subjects"][0]["effective_utility_label"] = ["helpful"]
    with pytest.raises(ValueError):
        validate_reward_memory_utility_projection(unhashable)


def test_history_budget_retains_each_subject_latest_observation() -> None:
    observations = [
        _observation(
            proposal=_proposal(
                label="helpful",
                basis=("deterministic_effect" if index == 0 else "evaluator_inference"),
                confidence=0.1,
                evidence_refs=[
                    f"effect:{index}" if index == 0 else f"inference:{index}"
                ],
                evaluation_version=f"evaluation:{index}",
            ),
            created_at=f"2026-08-15T00:{index // 60:02d}:{index % 60:02d}Z",
        )
        for index in range(257)
    ]
    projection = _reduce(observations)
    assert projection["accepted_observation_count"] == 257
    assert projection["observation_history_truncated"] is True
    assert len(projection["observation_history"]) == 256
    assert projection["subjects"][0]["last_observation_id"] in {
        entry["observation_id"] for entry in projection["observation_history"]
    }
    assert validate_reward_memory_utility_projection(projection) == projection

    weaker_basis = deepcopy(projection)
    weaker_basis["subjects"][0]["effective_evidence_basis"] = "evaluator_inference"
    with pytest.raises(ValueError, match="effective_evidence_basis is inconsistent"):
        validate_reward_memory_utility_projection(weaker_basis)

    unsupported_label = deepcopy(projection)
    unsupported_label["subjects"][0]["effective_utility_label"] = "neutral"
    unsupported_label["subjects"][0]["utility_estimate"] = 0.0
    with pytest.raises(ValueError, match="has no supporting observation"):
        validate_reward_memory_utility_projection(unsupported_label)


def test_truncated_history_preserves_joint_label_evidence_semantics() -> None:
    observations = [
        _observation(
            proposal=_proposal(
                label="harmful",
                basis="owner_correction",
                confidence=0.8,
                evidence_refs=["owner:correction"],
                evaluation_version="evaluation:owner-correction",
            ),
            created_at="2026-08-15T00:00:00Z",
        )
    ]
    observations.extend(
        _observation(
            proposal=_proposal(
                label="helpful",
                basis="evaluator_inference",
                confidence=0.1,
                evidence_refs=[f"inference:{index}"],
                evaluation_version=f"evaluation:weak-{index}",
            ),
            created_at=f"2026-08-15T00:{index // 60:02d}:{index % 60:02d}Z",
        )
        for index in range(1, 257)
    )

    projection = _reduce(observations)
    subject = projection["subjects"][0]

    assert projection["observation_history_truncated"] is True
    assert subject["effective_utility_label"] == "harmful"
    assert subject["effective_evidence_basis"] == "owner_correction"
    assert all(
        entry["observation_id"] != observations[0]["observation_id"]
        for entry in projection["observation_history"]
    )

    tampered = deepcopy(projection)
    tampered_subject = tampered["subjects"][0]
    tampered_subject["effective_utility_label"] = "helpful"
    tampered_subject["utility_estimate"] = tampered_subject["confidence"]
    tampered_subject["review"] = {
        "state": "none",
        "proposed_action": "none",
        "reason_codes": [],
        "quarantine_proposed": False,
        "automatic_deletion": False,
        "action_authority_granted": False,
    }
    tampered["review_proposals"] = []

    with pytest.raises(ValueError, match="joint evidence summary"):
        validate_reward_memory_utility_projection(tampered)


def test_projection_validator_rejects_noncanonical_timestamp_whitespace() -> None:
    projection = _reduce([_observation()])
    tampered = deepcopy(projection)
    tampered["observation_history"][0]["created_at"] = (
        f" {tampered['observation_history'][0]['created_at']} "
    )
    with pytest.raises(ValueError, match="ISO timestamp"):
        validate_reward_memory_utility_projection(tampered)


def test_cli_rejects_explicit_empty_or_null_reducer_version(tmp_path: Path) -> None:
    context = _context()
    for value in (None, ""):
        input_path = tmp_path / ("null.json" if value is None else "empty.json")
        input_path.write_text(
            json.dumps(
                {
                    "observations": [],
                    "scope": context["scope"],
                    "retrieval_snapshot_ref": context["retrieval_snapshot_ref"],
                    "policy_snapshot_ref": context["policy_snapshot_ref"],
                    "reducer_version": value,
                }
            ),
            encoding="utf-8",
        )
        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "loopx.cli",
                "--format",
                "json",
                "reward-memory",
                "utility-project",
                "--input",
                str(input_path),
            ],
            cwd=Path(__file__).resolve().parents[2],
            capture_output=True,
            text=True,
            check=False,
        )
        assert completed.returncode == 2
        payload = json.loads(completed.stdout)
        assert payload["status"] == "invalid_request"
        assert "reducer_version" in payload["error"]


def test_reexport_identity_parity_between_reducer_and_validation() -> None:
    import loopx.capabilities.reward_memory as reward_memory_pkg
    from loopx.capabilities.reward_memory import (
        memory_utility,
        utility_projection_validation,
        utility_reducer,
    )

    moved_symbols = (
        "MEMORY_UTILITY_PROJECTION_SCHEMA_VERSION",
        "MEMORY_UTILITY_REDUCER_VERSION",
        "UTILITY_MIN",
        "UTILITY_MAX",
        "MAX_PROJECTION_SUBJECTS",
        "MAX_PROJECTION_HISTORY",
        "MAX_PROJECTION_REJECTIONS",
        "MAX_PROJECTION_OBSERVATIONS",
        "MAX_CONFLICT_FINGERPRINTS",
        "MAX_REVIEW_REASON_CODES",
        "MAX_HISTORY_EVIDENCE_REFS",
        "_REF_RE",
        "_MEMORY_DIGEST_RE",
        "_OBSERVATION_ID_RE",
        "_CONFLICT_FINGERPRINT_RE",
        "_EVIDENCE_ORDER",
        "_EVIDENCE_RANK",
        "_LABEL_DIRECTIONS",
        "_UTILITY_LABEL_ORDER",
        "_PROJECTION_STATUSES",
        "_REVIEW_STATES",
        "_REVIEW_ACTIONS",
        "_PROJECTION_BOOL_FIELDS",
        "_PROJECTION_FALSE_FIELDS",
        "_PROJECTION_COUNT_FIELDS",
        "_REJECTED_ZERO_COUNT_FIELDS",
        "_PROJECTION_FIELDS",
        "_SUBJECT_PARITY_FIELDS",
        "_CONFLICT_REJECTION_FIELDS",
        "_REVIEW_PROPOSAL_FIELDS",
        "_ReducerContext",
        "_object",
        "_enum",
        "_exact_fields",
        "_non_negative_int",
        "_str_list",
        "_assert_canonical_list",
        "_ref",
        "_observation_ref",
        "_memory_digests",
        "_opaque_refs",
        "_scope",
        "_timestamp",
        "_bounded",
        "_finite_float",
        "_observation_from_history",
        "_validate_projection_header",
        "_validate_projection_status",
        "_validate_projection_history",
        "_validate_projection_rejections",
        "_validate_projection_review_proposals",
        "validate_reward_memory_utility_projection",
    )
    for name in moved_symbols:
        assert getattr(utility_reducer, name) is getattr(
            utility_projection_validation, name
        ), name

    assert utility_reducer._SCOPE_FIELDS is memory_utility._SCOPE_FIELDS
    assert utility_reducer.ATTRIBUTION_LEVELS is memory_utility.ATTRIBUTION_LEVELS
    for pkg_name in (
        "MEMORY_UTILITY_PROJECTION_SCHEMA_VERSION",
        "MEMORY_UTILITY_REDUCER_VERSION",
        "UTILITY_MIN",
        "UTILITY_MAX",
        "validate_reward_memory_utility_projection",
    ):
        assert getattr(reward_memory_pkg, pkg_name) is getattr(
            utility_projection_validation, pkg_name
        ), pkg_name


def test_moved_primitive_validators_characterization() -> None:
    from loopx.capabilities.reward_memory import utility_projection_validation as upv

    assert upv._object({"a": 1}, "obj") == {"a": 1}
    with pytest.raises(ValueError, match="must be an object"):
        upv._object(["a"], "obj")

    assert upv._enum("ready", upv._PROJECTION_STATUSES, "status") == "ready"
    with pytest.raises(ValueError, match="status is invalid"):
        upv._enum("bogus", upv._PROJECTION_STATUSES, "status")

    upv._exact_fields({"a": 1, "b": 2}, frozenset({"a", "b"}), "rec")
    with pytest.raises(ValueError, match="missing=\\['b'\\], unknown=\\['c'\\]"):
        upv._exact_fields({"a": 1, "c": 3}, frozenset({"a", "b"}), "rec")

    assert upv._non_negative_int(0, "n") == 0
    for bad_int in (True, -1, "0"):
        with pytest.raises(ValueError, match="non-negative integer"):
            upv._non_negative_int(bad_int, "n")

    assert upv._str_list(["a", "b"], "items") == ["a", "b"]
    for bad_list in ("ab", [1]):
        with pytest.raises(ValueError, match="list of strings"):
            upv._str_list(bad_list, "items")

    assert upv._assert_canonical_list(["a", "b"], ["a", "b"], "items") == ["a", "b"]
    with pytest.raises(ValueError, match="sorted, unique, and canonical"):
        upv._assert_canonical_list(["b", "a"], ["b", "a"], "items")

    assert upv._ref("agent:stage2", "ref") == "agent:stage2"
    for bad_ref in (" agent:stage2", "https://example.com", "/abs/path", "C:\\abs"):
        with pytest.raises(ValueError, match="opaque public-safe reference"):
            upv._ref(bad_ref, "ref")

    obs_id = "muo_" + "a" * 64
    assert upv._observation_ref(obs_id, "obs") == obs_id
    with pytest.raises(ValueError, match="canonical observation id"):
        upv._observation_ref("bad_" + "a" * 64, "obs")

    assert upv._memory_digests([MEMORY_A, MEMORY_B], "digests") == [MEMORY_A, MEMORY_B]
    with pytest.raises(ValueError, match="between 1 and 16"):
        upv._memory_digests([], "digests")
    with pytest.raises(ValueError, match="canonical memory digests"):
        upv._memory_digests(["not-a-digest"], "digests")

    assert upv._opaque_refs(["r1", "r2"], "refs", maximum=2, minimum=1) == ["r1", "r2"]
    with pytest.raises(ValueError, match="between 1 and 2"):
        upv._opaque_refs([], "refs", maximum=2, minimum=1)

    scope = _context()["scope"]
    assert upv._scope(scope, "scope") == scope
    with pytest.raises(ValueError, match="invalid fields"):
        upv._scope({"agent_id": "a"}, "scope")

    assert upv._timestamp("2026-08-15T00:00:00+02:00", "ts") == "2026-08-15T00:00:00+02:00"
    with pytest.raises(ValueError, match="include a timezone"):
        upv._timestamp("2026-08-15T00:00:00", "ts")

    assert upv._bounded(1.25, -1.0, 1.0) == 1.0
    assert upv._finite_float(0.25, "x") == 0.25
    for bad_float in (True, float("nan"), float("inf"), 10**1000):
        with pytest.raises(ValueError, match="finite number"):
            upv._finite_float(bad_float, "x")


def test_moved_projection_validation_helpers_characterization() -> None:
    from loopx.capabilities.reward_memory import utility_projection_validation as upv

    obs = _observation(
        proposal=_proposal(
            label="harmful",
            basis="deterministic_effect",
            confidence=0.8,
            evidence_refs=["effect:harmful"],
        )
    )
    projection = _reduce([obs])
    status, context, counts = upv._validate_projection_header(projection)
    assert status == "ready"
    assert counts["accepted_observation_count"] == 1

    rebuilt = upv._observation_from_history(projection["observation_history"][0], context)
    assert rebuilt == obs
    bad_entry = deepcopy(projection["observation_history"][0])
    bad_entry["observation_id"] = "muo_" + "f" * 64
    with pytest.raises(ValueError, match="observation_id"):
        upv._observation_from_history(bad_entry, context)

    bad_header = deepcopy(projection)
    bad_header["read_only"] = False
    with pytest.raises(ValueError, match="read_only must be true"):
        upv._validate_projection_header(bad_header)

    subjects = projection["subjects"]
    subject_by_id = {s["subject_id"]: s for s in subjects}
    upv._validate_projection_status(projection, counts, subjects, status)
    bad_status_counts = dict(counts)
    bad_status_counts["accepted_observation_count"] = 0
    with pytest.raises(ValueError, match="ready projection"):
        upv._validate_projection_status(
            {**projection, "projection_ready": True}, bad_status_counts, subjects, "ready"
        )

    upv._validate_projection_history(projection, counts, context, status, subject_by_id)
    bad_history = deepcopy(projection)
    bad_history["observation_history"][0]["observation_fingerprint"] = "muof_" + "0" * 64
    with pytest.raises(ValueError, match="observation_fingerprint is invalid"):
        upv._validate_projection_history(bad_history, counts, context, status, subject_by_id)

    upv._validate_projection_rejections(projection, counts, status)
    rejected = _reduce([{**obs, "schema_version": "memory_utility_observation_v99"}])
    _, _, rejected_counts = upv._validate_projection_header(rejected)
    upv._validate_projection_rejections(rejected, rejected_counts, "rejected")
    bad_rejected = deepcopy(rejected)
    bad_rejected["rejections"] = [{"reason_codes": ["x"], "observation_id": obs["observation_id"]}]
    with pytest.raises(ValueError, match="delivery details"):
        upv._validate_projection_rejections(bad_rejected, rejected_counts, "rejected")

    upv._validate_projection_review_proposals(projection, status, subjects, subject_by_id)
    missing_proposal = deepcopy(projection)
    missing_proposal["review_proposals"] = []
    with pytest.raises(ValueError, match="do not match subject review state"):
        upv._validate_projection_review_proposals(
            missing_proposal, status, subjects, subject_by_id
        )


def test_cold_direct_validation_module_validates_without_prior_reducer_import() -> None:
    projection = _reduce([_observation()])
    script = (
        "import json, sys; "
        "from loopx.capabilities.reward_memory.utility_projection_validation import ("
        "validate_reward_memory_utility_projection); "
        "data = json.loads(sys.stdin.read()); "
        "out = validate_reward_memory_utility_projection(data); "
        "assert out == data"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        input=json.dumps(projection),
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
