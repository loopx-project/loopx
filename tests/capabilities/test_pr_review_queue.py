from __future__ import annotations

from copy import deepcopy

import pytest

from loopx.capabilities.pr_review_queue import (
    DEFAULT_REVIEW_PRIORITY,
    PullRequestReviewPriority,
    build_pull_request_review_queue_observation,
    build_scheduling_policy,
    materialize_review_execution,
    scheduling_tier,
)
from loopx.capabilities.pr_review_queue.readiness_observation import (
    MERGE_READINESS_OBSERVATION_SCHEMA_VERSION,
    observation_key,
    readiness_material_fingerprint,
    readiness_material_state,
)


def _concluded_item(
    *,
    number: int = 1,
    state: str = "OPEN",
    conclusion: dict[str, object] | None = None,
    draft: bool = False,
    decision: str = "REVIEW_REQUIRED",
) -> dict[str, object]:
    return {
        "number": number,
        "state": state,
        "head_oid": f"{number:040d}",
        "is_draft": draft,
        "review_decision": decision,
        "review_conclusion": conclusion
        if conclusion is not None
        else {"valid": True, "state": "COMMENTED", "verdict": "APPROVE"},
    }


def _action_kind(item: dict[str, object]) -> str | None:
    return materialize_review_execution(
        item, fresh_audit_exact_heads=set()
    )["review_action_kind"]


def test_merge_candidate_evidence_uses_the_pull_requests_repository() -> None:
    item = _concluded_item(conclusion={"valid": False})
    item.update({
        "repository": "owner/secondary",
        "merge_comparison": {
            "base_oid": "a" * 40,
            "head_oid": item["head_oid"],
            "merge_oid": "b" * 40,
        },
    })
    execution = materialize_review_execution(
        item, fresh_audit_exact_heads=set(), repository="owner/primary",
    )

    commands = execution["evidence_commands"]
    assert "gh pr diff 1 --repo owner/secondary --patch" in commands
    [candidate_fetch] = [command for command in commands if "refs/pull/1/merge" in command]
    assert "https://github.com/owner/secondary.git refs/pull/1/merge" in candidate_fetch


@pytest.mark.parametrize("signal", [{"mergeability": "CONFLICTING"}, {"merge_state": "DIRTY"}])
@pytest.mark.parametrize(("decision", "kind"), [
    ("REVIEW_REQUIRED", "review_pull_request_exact_head"),
    ("CHANGES_REQUESTED", "rereview_pull_request_exact_head"),
])
def test_conflict_keeps_review_action_and_blocks_merge(signal, decision, kind):
    from loopx.capabilities.pr_review_queue.merge_readiness import build_merge_readiness

    item = _concluded_item(conclusion={"valid": False}, decision=decision) | signal
    result = materialize_review_execution(item, fresh_audit_exact_heads=set())
    assert result["review_action_kind"] == kind
    assert result["review_plan"] and "gh pr diff 1 --patch" in result["evidence_commands"]
    assert _action_kind(item | {"is_draft": True}) is None
    readiness = build_merge_readiness(repository="owner/repo", expected_exact_head=f"1@{item['head_oid']}",
                                     item=item, review_threads={}, source="fixture")
    assert readiness["ready"] is False
    assert "merge_state_requires_update" in readiness["blocking_reasons"]


@pytest.mark.parametrize(("file_rows", "overrides", "effort"), [
    ([{"path": "docs/guide.md"}], {}, "medium"),
    ([{"path": "docs/guide.md", "changeType": "MODIFIED"}], {}, "medium"),
    ([{"path": "docs/new.md", "changeType": "RENAMED", "previousPath": "docs/old.md"}], {}, "medium"),
    ([{"path": "docs/guide.md", "changeType": "RENAMED", "previousPath": "loopx/pr_review.py"}], {}, None),
    ([{"path": "docs/guide.md", "status": "renamed", "previous_filename": "src/helper.py"}], {}, None),
    ([{"path": "docs/guide.md", "changeType": "RENAMED"}], {}, None),
    ([{"path": "docs/guide.md", "status": "renamed"}], {}, None),
    ([{"path": "docs/guide.md"}], {"changedFiles": 2}, None),
    ([{"path": "docs/guide.md"}], {"additions": None}, None),
    ([{"path": "docs/guide.md"}], {"additions": 900}, "xhigh"),
    ([{"path": "docs/guide.md"}, {"path": "src/api.ts"}], {}, None),
    ([{"path": "docs/helper.py"}], {}, None),
    ([{"path": "docs/SKILL.md"}], {}, None),
    ([{"path": "CONTRIBUTING.md"}], {}, None),
])
def test_review_effort_advice_preserves_exact_head_review(file_rows, overrides, effort):
    from loopx.pr_review import build_pr_review_packet, render_pr_review_markdown

    row = {
        "number": 1, "state": "OPEN", "headRefOid": "a" * 40,
        "changedFiles": len(file_rows), "files": file_rows,
        "additions": 5, "deletions": 1, **overrides,
    }
    packet = build_pr_review_packet(pull_requests=[row], limit=1, source="fixture",
                                    repository="example/sample", wait_for_ci=False)
    item = packet["pull_requests"][0]
    plan = item["review_plan"]
    assert plan["suggested_reasoning_effort"] == effort
    assert plan["target"]["head_oid"] == row["headRefOid"]
    assert item["review_action_kind"] == "review_pull_request_exact_head"
    assert "validation_matrix" in plan["required_evidence_ids"]
    assert item["evidence_commands"] and item["review_template"]
    markdown = render_pr_review_markdown(packet)
    assert ("suggested starting reasoning effort" in markdown) == bool(effort)


@pytest.mark.parametrize("state,draft,reason", [
    ("OPEN", True, "Draft"),
    ("CLOSED", False, "closed"),
    ("UNKNOWN", False, "lifecycle"),
])
def test_inventory_instruction_does_not_invent_a_review_conclusion(state, draft, reason):
    from loopx.pr_review import render_pr_review_markdown

    item = _concluded_item(state=state, draft=draft, conclusion={"valid": False})
    execution = materialize_review_execution(item, fresh_audit_exact_heads=set())
    assert execution["review_action_kind"] is None
    assert execution["review_plan"] is None and execution["evidence_commands"] == []
    assert reason in execution["review_goal"]
    assert "existing exact-head conclusion" not in execution["review_goal"]
    rendered = render_pr_review_markdown({"ok": True, "pull_requests": [item | execution]})
    assert execution["review_goal"] in rendered
    assert "read back the existing conclusion" not in rendered


def _pr(
    number: int,
    *,
    head: str | None = None,
    decision: str = "REVIEW_REQUIRED",
    draft: bool = False,
    merge_state: str = "CLEAN",
    failures: list[str] | None = None,
    author_owned: bool = False,
) -> dict[str, object]:
    return {
        "number": number,
        "title": f"PR {number}",
        "url": f"https://github.com/owner/repo/pull/{number}",
        "state": "OPEN",
        "head_oid": head or f"{number:040d}",
        "review_decision": decision,
        "is_draft": draft,
        "merge_state": merge_state,
        "author_owned": author_owned,
        "checks": {
            "counts": {
                "success": 1,
                "failure": len(failures or []),
                "pending": 0,
                "unknown": 0,
            },
            "failures": failures or [],
            "pending": [],
        },
    }


def _observe(
    items: list[dict[str, object]],
    *,
    complete: bool = True,
    previous: dict[str, object] | None = None,
    handled: list[str] | None = None,
    projected: list[str] | None = None,
    review_priority: object = DEFAULT_REVIEW_PRIORITY,
) -> dict[str, object]:
    return build_pull_request_review_queue_observation(
        repository="owner/repo",
        pull_requests=items,
        result_completeness={"complete": complete},
        previous_observation=previous,
        handled_exact_heads=handled or [],
        projected_exact_heads=projected or [],
        review_priority=review_priority,
    )


def test_incomplete_queue_is_not_observed_and_preserves_baseline() -> None:
    baseline = _observe([_pr(1)])
    result = _observe([_pr(1), _pr(2)], complete=False, previous=baseline)

    assert result["observation_state"] == "not_observed"
    assert result["queue_fingerprint"] is None
    assert result["previous_queue_fingerprint"] == baseline["queue_fingerprint"]
    assert result["baseline_preserved"] is True
    assert [item["number"] for item in result["items"]] == [1]
    assert result["queue_size"] is None
    assert result["candidate_count"] == 0
    assert result["candidate"] is None
    assert result["pending_candidate_exact_head"] == f"1@{1:040d}"

    recovered = _observe([_pr(1)], previous=result)
    assert recovered["observation_state"] == "observed_unchanged"
    assert recovered["candidate"]["number"] == 1

    advanced = _observe(
        [_pr(1), _pr(2)],
        previous=result,
        handled=[f"1@{1:040d}"],
    )
    assert advanced["candidate"]["number"] == 2


def test_initial_complete_observation_selects_one_exact_head_candidate() -> None:
    result = _observe([_pr(1), _pr(2)])

    assert result["observation_state"] == "material_transition"
    assert result["changed_pr_numbers"] == [1, 2]
    assert result["candidate_count"] == 1
    assert result["repository"] == "owner/repo"
    assert result["queue_size"] == 2
    assert all(
        set(item)
        == {"number", "fingerprint", "head_oid", "review_decision"}
        | {"review_action_kind"}
        for item in result["items"]
    )
    candidate = result["candidate"]
    assert candidate["number"] == 1
    assert candidate["head_oid"] == f"{1:040d}"
    todo = candidate["todo_preview"]
    assert todo["action_kind"] == "review_pull_request_exact_head"
    assert todo["task_repository"] == "git:github.com/owner/repo"
    assert todo["required_capabilities"] == ["network", "external_evidence_poll"]
    assert result["write_authority_granted"] is False
    assert result["external_write_performed"] is False


def test_other_developer_owned_candidate_precedes_owner_by_default() -> None:
    result = _observe([_pr(1), _pr(2, author_owned=True)])

    assert result["candidate"]["number"] == 1
    assert result["candidate_selection_reason"] == "other_developer_owned_first"
    assert result["scheduling_policy"]["review_priority"] == (
        PullRequestReviewPriority.OTHER_DEVELOPERS_FIRST.value
    )
    assert result["scheduling_policy"]["owner_first_active"] is False


def test_authenticated_developer_owned_candidate_precedes_other_developer_in_owner_mode() -> None:
    result = _observe(
        [_pr(1), _pr(2, author_owned=True)],
        review_priority=PullRequestReviewPriority.OWNER_FIRST,
    )

    assert result["candidate"]["number"] == 2
    assert result["candidate_selection_reason"] == "authenticated_developer_owned_first"
    assert result["scheduling_policy"]["owner_first_active"] is True


def test_scheduling_policy_tiers_match_machine_lane_values() -> None:
    policy = build_scheduling_policy(
        authenticated_developer_login="maintainer",
        review_priority=PullRequestReviewPriority.OWNER_FIRST,
    )

    for declared_tier in policy["ordered_tiers"]:
        for lane in declared_tier["lanes"]:
            assert scheduling_tier(
                {"scheduling_lane": lane}, review_priority="owner-first"
            ) == declared_tier["tier"]


def test_community_fast_feedback_does_not_preempt_unprojected_owner() -> None:
    first = _observe(
        [_pr(1, decision="CHANGES_REQUESTED"), _pr(2, author_owned=True)],
        review_priority="owner-first",
    )

    changed = _observe(
        [
            _pr(1, head="f" * 40, decision="CHANGES_REQUESTED"),
            _pr(2, author_owned=True),
        ],
        previous=first,
        review_priority="owner-first",
    )

    assert changed["changed_pr_numbers"] == [1]
    assert changed["candidate"]["number"] == 2
    assert changed["candidate_selection_reason"] == "authenticated_developer_owned_first"


def test_unacknowledged_candidate_replays_on_unchanged_observation() -> None:
    first = _observe([_pr(1), _pr(2)])
    repeated = _observe([_pr(1), _pr(2)], previous=first)

    assert repeated["observation_state"] == "observed_unchanged"
    assert repeated["changed_pr_numbers"] == []
    assert repeated["candidate"]["number"] == 1
    assert repeated["pending_candidate_exact_head"] == f"1@{1:040d}"
    assert repeated["projected_candidate_exact_heads"] == []


def test_round_robin_rotates_only_after_explicit_projection_ack() -> None:
    first = _observe([_pr(1), _pr(2), _pr(3)])
    assert first["candidate"]["number"] == 1
    assert first["projected_candidate_exact_heads"] == []

    second = _observe(
        [_pr(1), _pr(2), _pr(3)],
        previous=first,
        projected=[f"1@{1:040d}"],
    )
    assert second["candidate"]["number"] == 2
    assert second["projected_candidate_exact_heads"] == [f"1@{1:040d}"]

    third = _observe(
        [_pr(1), _pr(2), _pr(3)],
        previous=second,
        projected=[f"2@{2:040d}"],
    )
    assert third["candidate"]["number"] == 3
    assert third["projected_candidate_exact_heads"] == [
        f"1@{1:040d}",
        f"2@{2:040d}",
    ]

    exhausted = _observe(
        [_pr(1), _pr(2), _pr(3)],
        previous=third,
        projected=[f"3@{3:040d}"],
    )
    assert exhausted["candidate"] is None
    assert exhausted["pending_candidate_exact_head"] == f"3@{3:040d}"
    assert exhausted["projected_candidate_count"] == 3


def test_round_robin_accepts_handled_rotated_candidate() -> None:
    first = _observe([_pr(1), _pr(2)])
    second = _observe([_pr(1), _pr(2)], previous=first, projected=[f"1@{1:040d}"])

    assert second["candidate"]["number"] == 2
    handled_second = _observe(
        [_pr(1), _pr(2)],
        previous=second,
        handled=[f"2@{2:040d}"],
    )
    assert handled_second["handled_exact_heads"] == [f"2@{2:040d}"]
    assert handled_second["candidate"] is None
    assert handled_second["projected_candidate_exact_heads"] == [f"1@{1:040d}"]


def test_handled_exact_head_advances_unchanged_backlog() -> None:
    first = _observe([_pr(1), _pr(2)], review_priority="owner-first")
    handled = [f"1@{1:040d}"]
    repeated = _observe(
        [_pr(1), _pr(2)],
        previous=first,
        handled=handled,
        review_priority="owner-first",
    )

    assert repeated["observation_state"] == "observed_unchanged"
    assert repeated["changed_pr_numbers"] == []
    assert repeated["handled_exact_heads"] == handled
    assert repeated["candidate"]["number"] == 2
    assert repeated["candidate_selection_reason"] == "age_fair_backlog_progression"

    still_pending = _observe(
        [_pr(1), _pr(2)], previous=repeated, review_priority="owner-first"
    )
    assert still_pending["observation_state"] == "observed_unchanged"
    assert still_pending["candidate"]["number"] == 2
    assert still_pending["pending_candidate_exact_head"] == f"2@{2:040d}"


def test_handled_changed_pr_does_not_strand_unchanged_backlog() -> None:
    first = _observe([_pr(1), _pr(2)], review_priority="owner-first")
    result = _observe(
        [_pr(1, decision="CHANGES_REQUESTED"), _pr(2)],
        previous=first,
        handled=[f"1@{1:040d}"],
        review_priority="owner-first",
    )

    assert result["observation_state"] == "material_transition"
    assert result["changed_pr_numbers"] == [1]
    assert result["candidate"]["number"] == 2
    assert result["candidate_selection_reason"] == "age_fair_backlog_progression"


def test_new_head_reopens_a_previously_handled_pr() -> None:
    first = _observe([_pr(1), _pr(2)], review_priority="owner-first")
    result = _observe(
        [_pr(1, head="f" * 40), _pr(2)],
        previous=first,
        handled=[f"1@{1:040d}"],
        review_priority="owner-first",
    )

    assert result["candidate"]["number"] == 1
    assert result["candidate"]["head_oid"] == "f" * 40
    assert result["candidate_selection_reason"] == "age_fair_backlog_progression"
    assert result["handled_exact_heads"] == []


def test_closed_handled_pr_advances_and_prunes_cursor() -> None:
    first = _observe([_pr(1), _pr(2)], review_priority="owner-first")
    result = _observe(
        [_pr(2)],
        previous=first,
        handled=[f"1@{1:040d}"],
        review_priority="owner-first",
    )

    assert result["removed_pr_numbers"] == ["1"]
    assert result["candidate"]["number"] == 2
    assert result["candidate_selection_reason"] == "age_fair_backlog_progression"
    assert result["handled_exact_heads"] == []


def test_handled_exact_head_must_be_number_and_full_oid() -> None:
    try:
        _observe([_pr(1)], handled=["1@short"])
    except ValueError as exc:
        assert "NUMBER@HEAD_OID" in str(exc)
    else:
        raise AssertionError("invalid handled exact head was accepted")


def test_handled_exact_head_must_match_prior_candidate() -> None:
    first = _observe([_pr(1), _pr(2)])
    try:
        _observe([_pr(1), _pr(2)], previous=first, handled=[f"2@{2:040d}"])
    except ValueError as exc:
        assert "prior candidate" in str(exc)
    else:
        raise AssertionError("an unselected exact head was marked handled")


def test_exact_review_fingerprint_change_selects_changed_pr_only() -> None:
    first = _observe([_pr(1), _pr(2)])
    first_acknowledged = _observe(
        [_pr(1), _pr(2)], previous=first, projected=[f"1@{1:040d}"]
    )
    changed = [_pr(1), _pr(2, decision="CHANGES_REQUESTED", head="f" * 40)]
    result = _observe(changed, previous={"autonomous_review": first_acknowledged})

    assert result["observation_state"] == "material_transition"
    assert result["changed_pr_numbers"] == [2]
    assert result["candidate"]["number"] == 2
    assert (
        result["candidate"]["todo_preview"]["action_kind"]
        == "rereview_pull_request_exact_head"
    )


def test_check_only_change_does_not_preempt_older_backlog() -> None:
    first = _observe([_pr(1), _pr(2), _pr(3)], review_priority="owner-first")
    first_acknowledged = _observe(
        [_pr(1), _pr(2), _pr(3)],
        previous=first,
        projected=[f"1@{1:040d}"],
        review_priority="owner-first",
    )
    changed = [_pr(1), _pr(2), _pr(3, failures=["pytest"])]

    result = _observe(
        changed, previous=first_acknowledged, review_priority="owner-first"
    )

    assert result["observation_state"] == "material_transition"
    assert result["changed_pr_numbers"] == [3]
    assert result["candidate"]["number"] == 2
    assert result["candidate_selection_reason"] == "age_fair_backlog_progression"


def test_new_head_after_changes_requested_gets_one_fast_feedback_slot() -> None:
    first = _observe(
        [_pr(1, decision="CHANGES_REQUESTED"), _pr(2)],
        review_priority="owner-first",
    )

    result = _observe(
        [_pr(1, head="f" * 40, decision="CHANGES_REQUESTED"), _pr(2)],
        previous=first,
        review_priority="owner-first",
    )

    assert result["candidate"]["number"] == 1
    assert result["candidate"]["head_oid"] == "f" * 40
    assert result["candidate_selection_reason"] == "author_response_fast_feedback"


def test_check_draft_and_mergeability_changes_are_material() -> None:
    first = _observe([_pr(1), _pr(2)])
    first_acknowledged = _observe(
        [_pr(1), _pr(2)], previous=first, projected=[f"1@{1:040d}"]
    )
    changed = [_pr(1), _pr(2, merge_state="BLOCKED", failures=["pytest"])]
    result = _observe(changed, previous=first_acknowledged)
    assert result["changed_pr_numbers"] == [2]
    assert result["candidate"]["number"] == 2

    draft = deepcopy(changed)
    draft[1]["is_draft"] = True
    draft_result = _observe(draft, previous=result)
    assert draft_result["observation_state"] == "material_transition"
    assert draft_result["changed_pr_numbers"] == [2]
    assert draft_result["candidate"] is None


def test_queue_fingerprint_is_repository_scoped() -> None:
    first = build_pull_request_review_queue_observation(
        repository="owner/one",
        pull_requests=[_pr(1)],
        result_completeness={"complete": True},
    )
    second = build_pull_request_review_queue_observation(
        repository="owner/two",
        pull_requests=[_pr(1)],
        result_completeness={"complete": True},
        previous_observation=first,
    )

    assert second["observation_state"] == "material_transition"
    assert second["queue_fingerprint"] != first["queue_fingerprint"]
    assert second["candidate"]["repository"] == "owner/two"


def test_approved_transition_routes_to_merge_policy_without_granting_it() -> None:
    first = _observe([_pr(1)])
    approved = _observe([_pr(1, decision="APPROVED")], previous=first)

    todo = approved["candidate"]["todo_preview"]
    assert todo["action_kind"] == "qualify_pull_request_merge_readiness"
    assert "route any merge through repository policy" in todo["text"]
    assert approved["write_authority_granted"] is False


def test_open_head_without_observation_routes_to_typed_merge_readiness() -> None:
    """An approval owes the pre-merge gate until its material state is observed.

    GitHub blocks self-approval, so an author-owned approval is stored as a
    COMMENTED review. Keying the queue on the formal review state counted such a
    head as concluded and hid approved heads that had gone behind, conflicted,
    lost checks, or become blocked.
    """

    assert (
        _action_kind(_concluded_item())
        == "qualify_pull_request_merge_readiness"
    )
    assert (
        _action_kind(
            _concluded_item(
                conclusion={"valid": True, "state": "APPROVED", "verdict": "APPROVE"}
            )
        )
        == "qualify_pull_request_merge_readiness"
    )

    author_owned_request_changes = _concluded_item(
        conclusion={
            "valid": True,
            "state": "COMMENTED",
            "verdict": "REQUEST_CHANGES",
        }
    )
    assert _action_kind(author_owned_request_changes) is None
    assert _action_kind(_concluded_item(state="MERGED")) is None
    assert _action_kind(_concluded_item(draft=True)) is None

    invalid = _concluded_item(
        conclusion={"valid": False, "state": None, "verdict": None}
    )
    assert _action_kind(invalid) == "review_pull_request_exact_head"
    changes_requested = _concluded_item(
        conclusion={"valid": False, "state": None, "verdict": None},
        decision="CHANGES_REQUESTED",
    )
    assert _action_kind(changes_requested) == "rereview_pull_request_exact_head"


def test_readiness_observation_suppresses_only_an_exact_material_match() -> None:
    repository = "owner/repo"
    threads = {
        "complete": True,
        "total_count": 1,
        "unresolved_count": 0,
    }
    item = _concluded_item(
        conclusion={
            "valid": True,
            "status": "valid",
            "state": "APPROVED",
            "verdict": "APPROVE",
            "review_commit": "1" * 40,
            "invalid_reasons": [],
        },
        decision="APPROVED",
    ) | {
        "base_oid": "a" * 40,
        "merge_state": "CLEAN",
        "checks": {
            "total": 1,
            "counts": {"success": 1, "failure": 0, "pending": 0, "unknown": 0},
            "failures": [],
            "pending": [],
        },
        "wait_for_ci": True,
    }
    material = readiness_material_state(
        repository=repository,
        item=item,
        review_threads=threads,
        wait_for_ci=True,
    )
    exact_head = f"1@{item['head_oid']}"
    observations = {
        observation_key(repository, exact_head): {
            "schema_version": MERGE_READINESS_OBSERVATION_SCHEMA_VERSION,
            "material_fingerprint": readiness_material_fingerprint(material),
        }
    }

    unchanged = materialize_review_execution(
        item,
        fresh_audit_exact_heads=set(),
        readiness_observations=observations,
        repository=repository,
        review_threads=threads,
    )
    assert unchanged["review_action_kind"] is None
    assert (
        unchanged["merge_readiness_observation"]["observation_state"]
        == "observed_unchanged"
    )

    mutations = []
    changed_head = deepcopy(item)
    changed_head["head_oid"] = "2" * 40
    mutations.append((changed_head, threads))
    changed_base = deepcopy(item)
    changed_base["base_oid"] = "b" * 40
    mutations.append((changed_base, threads))
    changed_review = deepcopy(item)
    changed_review["review_conclusion"]["review_commit"] = "2" * 40
    mutations.append((changed_review, threads))
    changed_checks = deepcopy(item)
    changed_checks["checks"]["counts"]["success"] = 0
    changed_checks["checks"]["counts"]["failure"] = 1
    changed_checks["checks"]["failures"] = ["merge-gate"]
    mutations.append((changed_checks, threads))
    changed_threads = dict(threads, unresolved_count=1)
    mutations.append((deepcopy(item), changed_threads))
    changed_merge_state = deepcopy(item)
    changed_merge_state["merge_state"] = "BEHIND"
    mutations.append((changed_merge_state, threads))
    changed_mergeability = deepcopy(item)
    changed_mergeability["mergeability"] = "CONFLICTING"
    mutations.append((changed_mergeability, threads))

    for changed_item, changed_thread_state in mutations:
        execution = materialize_review_execution(
            changed_item,
            fresh_audit_exact_heads=set(),
            readiness_observations=observations,
            repository=repository,
            review_threads=changed_thread_state,
        )
        assert execution["review_action_kind"] == "qualify_pull_request_merge_readiness"
        if changed_item["head_oid"] == item["head_oid"]:
            assert (
                execution["merge_readiness_observation"]["observation_state"]
                == "material_transition"
            )


def test_review_backlog_keeps_active_cadence_until_all_handled() -> None:
    first = _observe([_pr(1), _pr(2), _pr(3)])

    assert first["review_backlog"]["actionable_unhandled_count"] == 3
    assert first["review_backlog"]["recommended_poll_interval_minutes"] == 3
    assert first["review_backlog"]["recommended_cadence"] == "active_review"

    after_one = _observe(
        [_pr(1), _pr(2), _pr(3)],
        previous=first,
        handled=[f"1@{1:040d}"],
    )
    assert after_one["candidate"]["number"] == 2
    assert after_one["review_backlog"]["actionable_unhandled_count"] == 2
    assert after_one["review_backlog"]["recommended_poll_interval_minutes"] == 3

    after_two = _observe(
        [_pr(1), _pr(2), _pr(3)],
        previous=after_one,
        handled=[f"2@{2:040d}"],
    )
    assert after_two["candidate"]["number"] == 3
    assert after_two["review_backlog"]["actionable_unhandled_count"] == 1
    assert after_two["review_backlog"]["recommended_poll_interval_minutes"] == 3

    after_three = _observe(
        [_pr(1), _pr(2), _pr(3)],
        previous=after_two,
        handled=[f"3@{3:040d}"],
    )
    assert after_three["candidate"] is None
    assert after_three["review_backlog"]["actionable_unhandled_count"] == 0
    assert after_three["review_backlog"]["recommended_poll_interval_minutes"] == 15
    assert after_three["review_backlog"]["recommended_cadence"] == "quiet_wait"


def test_review_backlog_ignores_draft_prs_for_active_cadence() -> None:
    mixed = _observe([_pr(1, draft=True), _pr(2)])

    assert mixed["review_backlog"]["actionable_unhandled_count"] == 1
    assert mixed["review_backlog"]["recommended_poll_interval_minutes"] == 3

    only_draft = _observe([_pr(1, draft=True)])

    assert only_draft["review_backlog"]["actionable_unhandled_count"] == 0
    assert only_draft["review_backlog"]["recommended_poll_interval_minutes"] == 15
    assert only_draft["review_backlog"]["recommended_cadence"] == "quiet_wait"


def test_incomplete_observation_preserves_active_backlog_when_pending() -> None:
    baseline = _observe([_pr(1), _pr(2)])
    incomplete = _observe([_pr(1), _pr(2)], complete=False, previous=baseline)

    assert incomplete["review_backlog"]["actionable_unhandled_count"] == 2
    assert incomplete["review_backlog"]["recommended_poll_interval_minutes"] == 3


def test_legacy_emission_cursors_are_replayed_instead_of_stranded() -> None:
    legacy = _observe([_pr(1), _pr(2)])
    legacy["schema_version"] = "pull_request_review_queue_observation_v0"
    legacy.pop("candidate_projection_ack_semantics")
    legacy["candidate"] = None
    legacy["pending_candidate_exact_head"] = f"2@{2:040d}"
    legacy["projected_candidate_exact_heads"] = [f"1@{1:040d}", f"2@{2:040d}"]
    legacy["projected_candidate_count"] = 2

    recovered = _observe([_pr(1), _pr(2)], previous=legacy)

    assert recovered["candidate"]["number"] == 1
    assert recovered["projected_candidate_exact_heads"] == []
    assert recovered["candidate_projection_ack_semantics"] == "explicit_v1"


def test_projection_ack_must_match_prior_candidate() -> None:
    first = _observe([_pr(1), _pr(2)])
    try:
        _observe(
            [_pr(1), _pr(2)],
            previous=first,
            projected=[f"2@{2:040d}"],
        )
    except ValueError as exc:
        assert "prior candidate" in str(exc)
    else:
        raise AssertionError("an unselected exact head was acknowledged as projected")


def _github_model_review(
    number: int, *, login: str, family: str, state: str = "COMMENTED",
    sha: str = "1" * 40, source: str = "self_reported",
) -> dict[str, object]:
    providers = {"Gemini": "Google DeepMind", "gpt-6.2-sol": "OpenAI", "unknown": "unknown"}
    model = f"Reviewer: {family} | {providers[family]} ({source})"
    verdict = "REQUEST_CHANGES" if state == "CHANGES_REQUESTED" else "APPROVE"
    explanation = (
        "The reviewed change preserves its existing boundaries under the tested caller. "
        "The attached observations map the expected behavior and remaining risk. "
    ) * 3
    body = (
        f"{model}\n\n"
        "Approval conclusion (author-owned PR; GitHub blocks formal self-approval)\n\n"
        f"Current reviewed head is {sha}.\n\n"
        + "\n\n".join(f"## {section}\n{explanation}" for section in (
            "动机", "改动思路", "具体改动", "对主干的风险", "我的整体评价",
        ))
        + f"\n\nEnglish verdict: {verdict}"
    )
    return {
        "id": number, "body": body, "state": state,
        "author": {"login": login, "is_bot": False}, "authorAssociation": "MEMBER",
        "commit": {"oid": sha}, "submittedAt": f"2026-10-01T00:00:{number:02}Z",
        "url": f"https://github.com/example/project/pull/1#pullrequestreview-{number}",
    }


def _github_model_pr(reviews: list[dict[str, object]], **metadata: object) -> dict[str, object]:
    return {
        "number": 1, "title": "Keep a verified caller working",
        "headRefOid": "1" * 40, "baseRefOid": "a" * 40,
        "state": "OPEN", "author": {"login": "shared-review-account"},
        "reviews_complete": True, "reviews": reviews, **metadata,
    }


def _model_queue_row(
    pr: dict[str, object], *, family: str | None = "gpt",
    readiness_observations: dict[str, dict] | None = None,
) -> dict[str, object]:
    from loopx.pr_review import build_pr_review_packet

    packet = build_pr_review_packet(
        pull_requests=[pr], repository="example/project", limit=10, source="fixture",
        state_filter="all", reviewer_login="shared-review-account", wait_for_ci=False,
        reviewer_model_family=family,
        readiness_observations=readiness_observations,
    )
    return packet["pull_requests"][0]


@pytest.mark.parametrize("author_only", [True, False])
def test_model_queue_reviews_another_familys_current_head(author_only):
    login = "shared-review-account" if author_only else "independent"
    pr = _github_model_pr([_github_model_review(10, login=login, family="Gemini")])
    before = _model_queue_row(pr, family=None)
    after = _model_queue_row(pr)
    assert before["review_action_kind"] == (
        "qualify_pull_request_merge_readiness" if author_only else None
    )
    assert after["review_action_kind"] == "rereview_pull_request_exact_head"
    assert after["review_plan"] and after["evidence_commands"]
    assert after["review_conclusion"] == before["review_conclusion"]
    assert after.get("independent_review") == before.get("independent_review")
    assert after["wait_for_ci"] is False
    assert all("statusCheckRollup" not in command for command in after["evidence_commands"])


@pytest.mark.parametrize("author_only", [True, False])
@pytest.mark.parametrize("declaration", [
    "",
    "Reviewer: model_agent · antigravity (automation)\n\n",
    "Reviewer: model_agent · GPT-6 · Anthropic · runtime_reported · max\n\n",
])
def test_model_queue_does_not_treat_unknown_approval_as_matching(author_only, declaration):
    login = "shared-review-account" if author_only else "independent"
    state = "COMMENTED" if author_only else "APPROVED"
    review = _github_model_review(10, login=login, family="unknown", state=state)
    review["body"] = declaration + str(review["body"]).split("\n\n", 1)[1]
    pr = _github_model_pr([review])

    ordinary = _model_queue_row(pr, family=None)
    gpt = _model_queue_row(pr)
    assert ordinary["review_action_kind"] == "qualify_pull_request_merge_readiness"
    assert gpt["review_action_kind"] == "rereview_pull_request_exact_head"
    assert gpt["review_plan"] and gpt["evidence_commands"]
    assert gpt["review_conclusion"] == ordinary["review_conclusion"]
    assert gpt.get("independent_review") == ordinary.get("independent_review")


@pytest.mark.parametrize("author_owned", [False, True])
def test_matching_model_request_changes_stays_blocking_without_repeating_work(author_owned):
    from loopx.pr_review import build_pr_review_packet

    def objection(number, family):
        review = _github_model_review(
            number, login="shared-review-account" if author_owned else "independent",
            family=family, state="CHANGES_REQUESTED", source="runtime_reported",
        )
        if author_owned:
            review["state"] = "COMMENTED"
            review["body"] = review["body"].replace(
                "Approval conclusion (author-owned PR; GitHub blocks formal self-approval)",
                "Request changes conclusion (author-owned PR; GitHub blocks formal self-review)",
            )
        return review

    dissent = objection(10, "gpt-6.2-sol")
    pr = _github_model_pr([dissent], reviewDecision="CHANGES_REQUESTED")
    row = _model_queue_row(pr)
    assert row["review_conclusion"] == _model_queue_row(pr, family=None)["review_conclusion"]
    assert row["review_conclusion"]["valid"] and row["review_conclusion"]["verdict"] == "REQUEST_CHANGES"
    assert row["review_action_kind"] is None and row["review_plan"] is None
    assert row["evidence_commands"] == []
    assert _model_queue_row(pr, family="gemini")["review_action_kind"] == "rereview_pull_request_exact_head"
    audit = build_pr_review_packet(
        pull_requests=[pr], repository="example/project", reviewer_login="shared-review-account",
        reviewer_model_family="gpt", source="fixture", limit=1,
        fresh_audit_exact_heads=["1@" + "1" * 40],
    )
    assert audit["pull_requests"][0]["review_action_kind"] == "audit_pull_request_exact_head"

    concern = _github_model_review(11, login="other", family="Gemini", state="CHANGES_REQUESTED")
    reopened = _model_queue_row(_github_model_pr([dissent, concern]))
    assert reopened["review_action_kind"] == "rereview_pull_request_exact_head"
    assert reopened["review_conclusion"]["reviewer"] == "other"

    # Two models using the same account can agree on an objection. The
    # second publication must not send the unchanged head back to the first.
    peer = objection(11, "Gemini")
    both = _github_model_pr([dissent, peer], reviewDecision="CHANGES_REQUESTED")
    blocking = _model_queue_row(both, family=None)["review_conclusion"]
    assert blocking["valid"] and blocking["verdict"] == "REQUEST_CHANGES"
    for family in ("gpt", "gemini"):
        covered = _model_queue_row(both, family=family)
        assert covered["review_action_kind"] is None and covered["review_plan"] is None
        assert covered["review_conclusion"] == blocking

    for invalid in (
        dict(dissent, state="DISMISSED"),
        dict(dissent, body=dissent["body"].replace("runtime_reported", "self_reported")),
    ):
        retired = _github_model_pr([invalid, peer])
        assert _model_queue_row(retired)["review_action_kind"] == "rereview_pull_request_exact_head"


@pytest.mark.parametrize("boundary", ["bot", "association", "unknown", "dismissed", "old", "predates"])
def test_unqualified_dissent_does_not_suppress_review(boundary):
    review = _github_model_review(
        10, login="peer", family="gpt-6.2-sol", state="CHANGES_REQUESTED", source="runtime_reported",
    )
    pr = _github_model_pr([review], reviewDecision="CHANGES_REQUESTED")
    if boundary == "bot":
        review["author"]["is_bot"] = True
    elif boundary == "association":
        review["authorAssociation"] = "NONE"
    elif boundary == "unknown":
        review["body"] = review["body"].split("\n\n", 1)[1]
    elif boundary == "dismissed":
        review["state"] = "DISMISSED"
    elif boundary == "old":
        pr["headRefOid"] = "2" * 40
    else:
        pr["commits"] = [{"oid": pr["headRefOid"], "committedDate": "2026-10-02T00:00:00Z"}]
    assert _model_queue_row(pr)["review_action_kind"] == "rereview_pull_request_exact_head"


@pytest.mark.parametrize("direction,expected", [("forward", [3, 4]), ("reverse", [4, 3])])
@pytest.mark.parametrize("multi_repo", [False, True])
def test_review_slots_skip_dissent_and_keep_readiness_as_fallback(direction, expected, multi_repo):
    from loopx.pr_review import build_pr_review_packet

    repos = ["example/first", "example/second"]
    prs = []
    for number, state in enumerate(["CHANGES_REQUESTED", "APPROVED", None, None], 1):
        head = f"{number:040x}"
        reviews = [_github_model_review(
            10, login="peer", family="gpt-6.2-sol", state=state, sha=head, source="runtime_reported",
        )] if state else []
        prs.append(_github_model_pr(reviews, number=number, headRefOid=head,
                                    repository=repos[int(multi_repo and number > 2)], createdAt=f"2026-09-0{number}T00:00:00Z"))
    options = dict(repository=repos[0], repositories=repos if multi_repo else [], review_order=direction)

    def packet(limit):
        return build_pr_review_packet(
            **options, pull_requests=prs, reviewer_login="shared-review-account",
            reviewer_model_family="gpt", source="fixture", limit=limit, state_filter="open",
        )

    assert [item["number"] for item in packet(2)["review_sequence"]] == expected
    full = packet(4)
    assert [item["number"] for item in full["review_sequence"]] == [*expected, 2]
    previous = None
    for index, number in enumerate([*expected, 2]):
        previous = build_pull_request_review_queue_observation(
            **options, pull_requests=full["pull_requests"], result_completeness=full["result_completeness"],
            previous_observation=previous, handled_exact_heads=[f"{n}@{n:040x}" for n in expected[:index]],
        )
        assert previous["candidate"]["number"] == number
        assert previous["review_backlog"]["actionable_unhandled_count"] == 3 - index
        assert not previous["write_authority_granted"]


@pytest.mark.parametrize("shared_login", [True, False])
@pytest.mark.parametrize(
    "declaration",
    [
        "Reviewer: model_agent | model=gpt-6.2-sol | provider=OpenAI "
        "| reasoning_effort=max | source=runtime_reported",
        "Reviewer: model_agent · gpt-6.2-sol · OpenAI · runtime_reported · reasoning_effort=max",
        "Reviewer: model_agent · gpt-6.2-sol · OpenAI · runtime_reported · max",
        "Reviewer: model_agent · gpt-6.2-sol · OpenAI · runtime_reported · xhigh",
        "Reviewer: model_agent · `gpt-6.2-sol` · OpenAI · runtime_reported · max",
        "Reviewer: model_agent | source=runtime_reported | provider=OpenAI "
        "| model=gpt-6.2-sol | reasoning_effort=max",
        "Reviewer: model_agent; reasoning_effort=max; provider=OpenAI; "
        "model=`gpt-6.2-sol`; declaration_source=runtime_reported.",
        "Reviewer: model_agent | gpt-6.2-sol | OpenAI | runtime_reported | max",
    ],
    ids=[
        "keyed-pipe", "middle-dot", "bare-max", "bare-xhigh", "inline-code",
        "reordered-pipe", "reordered-semicolon", "positional-pipe",
    ],
)
def test_later_other_family_does_not_repeat_a_current_matching_review(shared_login, declaration):
    from loopx.capabilities.pr_review_queue.result_check import _reviewer_errors

    matching = "shared-review-account" if shared_login else "independent"
    report = _github_model_review(10, login=matching, family="gpt-6.2-sol", source="runtime_reported")
    _, separator, rest = report["body"].partition("\n")
    report["body"] = f"{declaration}{separator}{rest}"
    assert not _reviewer_errors({
        "actor_kind": "model_agent",
        "declaration_source": "runtime_reported",
        "declared_model": "gpt-6.2-sol",
        "declared_provider": "OpenAI",
        "declared_reasoning_effort": "xhigh" if declaration.endswith("· xhigh") else "max",
    }, report["body"], execution_present=True, runtime_reported=True)
    pr = _github_model_pr([report, _github_model_review(11, login="second-peer", family="Gemini")])
    before = _model_queue_row(pr, family=None)
    after = _model_queue_row(pr)
    assert before == after
    if shared_login:
        assert after["independent_review"]["reviewer"] == "second-peer"


@pytest.mark.parametrize(
    "first_family,second_family",
    [("Gemini", "gpt-6.2-sol"), ("gpt-6.2-sol", "Gemini")],
)
@pytest.mark.parametrize("state", ["APPROVED", "COMMENTED"])
def test_shared_independent_login_keeps_both_model_families(
    first_family: str, second_family: str, state: str,
) -> None:
    login = "shared-peer"
    prior_reviews = []
    if state == "COMMENTED":
        prior_reviews.append(
            _github_model_review(9, login=login, family=first_family, state="APPROVED")
        )
    first = _github_model_review(10, login=login, family=first_family, state=state)
    second = _github_model_review(11, login=login, family=second_family, state=state)
    repeat = _github_model_review(12, login=login, family=first_family, state=state)
    comment = _github_model_review(13, login=login, family=first_family)
    comment["body"] = str(comment["body"]).splitlines()[0] + "\n\nOne follow-up question."
    unattributed = _github_model_review(14, login=login, family="unknown")
    unattributed["body"] = str(unattributed["body"]).split("\n\n", 1)[1]

    missing = "gemini" if second_family == "Gemini" else "gpt"
    one_family = _github_model_pr([*prior_reviews, first], reviewDecision="APPROVED")
    assert _model_queue_row(one_family, family=missing)["review_action_kind"] == (
        "rereview_pull_request_exact_head"
    )
    for later in ([], [repeat], [repeat, comment], [repeat, comment, unattributed]):
        pr = _github_model_pr([*prior_reviews, first, second, *later], reviewDecision="APPROVED")
        ordinary = _model_queue_row(pr, family=None)
        assert ordinary["review_conclusion"]["state"] == "APPROVED"
        for family in ("gpt", "gemini"):
            assert _model_queue_row(pr, family=family) == ordinary


@pytest.mark.parametrize("intervening", ["dismissal", "opposite_opinion", "different_head"])
def test_shared_independent_login_retires_earlier_formal_evidence(intervening: str) -> None:
    login = "shared-peer"
    prior = _github_model_review(10, login=login, family="gpt-6.2-sol", state="APPROVED")
    if intervening == "dismissal":
        boundary = _github_model_review(11, login=login, family="Gemini", state="DISMISSED")
    elif intervening == "opposite_opinion":
        boundary = _github_model_review(11, login=login, family="Gemini", state="CHANGES_REQUESTED")
    else:
        boundary = _github_model_review(
            11, login=login, family="Gemini", state="APPROVED", sha="2" * 40,
        )
    current = _github_model_review(12, login=login, family="Gemini", state="APPROVED")
    pr = _github_model_pr([prior, boundary, current], reviewDecision="APPROVED")
    row = _model_queue_row(pr)
    ordinary = _model_queue_row(pr, family=None)
    assert row["review_action_kind"] == "rereview_pull_request_exact_head"
    assert row["review_conclusion"] == ordinary["review_conclusion"]
    assert row["independent_review"] == ordinary["independent_review"]


@pytest.mark.parametrize(
    "with_formal_opinion", [True, False],
    ids=["keep-gpt-coverage", "keep-gemini-review-trigger"],
)
@pytest.mark.parametrize("complete_comment", [False, True], ids=["brief", "complete-unattributed"])
def test_follow_up_preserves_qualified_commented_review(
    with_formal_opinion: bool, complete_comment: bool,
) -> None:
    login = "shared-peer"
    if with_formal_opinion:
        reviews = [
            _github_model_review(10, login=login, family="Gemini", state="APPROVED"),
            _github_model_review(11, login=login, family="gpt-6.2-sol"),
        ]
        decision = "APPROVED"
        action = "qualify_pull_request_merge_readiness"
    else:
        reviews = [_github_model_review(11, login=login, family="Gemini")]
        decision = "REVIEW_REQUIRED"
        action = "rereview_pull_request_exact_head"

    before = _github_model_pr(reviews, reviewDecision=decision)
    assert _model_queue_row(before)["review_action_kind"] == action
    follow_up = _github_model_review(12, login=login, family="gpt-6.2-sol")
    if complete_comment:
        follow_up["body"] = str(follow_up["body"]).split("\n\n", 1)[1]
    else:
        follow_up["body"] = "Thanks for the update. I will check the next revision."
    after = _github_model_pr([*reviews, follow_up], reviewDecision=decision)
    row = _model_queue_row(after)
    ordinary = _model_queue_row(after, family=None)
    assert row["review_conclusion"] == ordinary["review_conclusion"]
    assert row["independent_review"] == ordinary["independent_review"]
    assert row["independent_review"]["review_id"] == 12
    assert row["review_action_kind"] == action


@pytest.mark.parametrize(
    "intervening", ["dismissal", "changed-formal-opinion", "different-head"],
)
def test_commented_review_coverage_retires_at_account_boundary(intervening: str) -> None:
    login = "shared-peer"
    approval = _github_model_review(9, login=login, family="Gemini", state="APPROVED")
    prior = _github_model_review(10, login=login, family="gpt-6.2-sol")
    if intervening == "changed-formal-opinion":
        replacement = _github_model_review(11, login=login, family="Gemini", state="CHANGES_REQUESTED")
        reviews = [approval, prior, replacement]
        decision = "CHANGES_REQUESTED"
    else:
        boundary = (
            _github_model_review(11, login=login, family="Gemini", state="DISMISSED")
            if intervening == "dismissal"
            else _github_model_review(11, login=login, family="Gemini", sha="2" * 40)
        )
        replacement = _github_model_review(12, login=login, family="Gemini", state="APPROVED")
        reviews = [approval, prior, boundary, replacement]
        decision = "APPROVED"
    follow_up = _github_model_review(13, login=login, family="Gemini")
    follow_up["body"] = "I have added a reference to the discussion."
    pr = _github_model_pr([*reviews, follow_up], reviewDecision=decision)
    row = _model_queue_row(pr)
    ordinary = _model_queue_row(pr, family=None)
    assert row["review_action_kind"] == "rereview_pull_request_exact_head"
    assert row["review_conclusion"] == ordinary["review_conclusion"]
    assert row["independent_review"] == ordinary["independent_review"]


@pytest.mark.parametrize(
    "invalid_evidence",
    ["association", "bot", "body"],
)
def test_shared_login_history_needs_valid_evidence_for_each_formal_review(
    invalid_evidence: str,
) -> None:
    login = "shared-peer"
    prior = _github_model_review(10, login=login, family="gpt-6.2-sol", state="APPROVED")
    if invalid_evidence == "association":
        prior["authorAssociation"] = "NONE"
    elif invalid_evidence == "bot":
        prior["author"] = {"login": login, "is_bot": True}
    else:
        prior["body"] = str(prior["body"]).splitlines()[0] + "\n\nLooks good."
    current = _github_model_review(11, login=login, family="Gemini", state="APPROVED")
    pr = _github_model_pr([prior, current], reviewDecision="APPROVED")
    assert _model_queue_row(pr)["review_action_kind"] == "rereview_pull_request_exact_head"


@pytest.mark.parametrize("state", ["COMMENTED", "APPROVED"])
def test_latest_review_with_unqualified_body_does_not_cover_its_model(state: str) -> None:
    login = "shared-peer"
    prior = _github_model_review(10, login=login, family="Gemini", state="APPROVED")
    latest = _github_model_review(11, login=login, family="gpt-6.2-sol", state=state)
    latest["body"] = str(latest["body"]).splitlines()[0] + "\n\nLooks good."
    pr = _github_model_pr([prior, latest], reviewDecision="APPROVED")

    ordinary = _model_queue_row(pr, family=None)
    gpt = _model_queue_row(pr)
    assert gpt["review_action_kind"] == "rereview_pull_request_exact_head"
    assert gpt["review_plan"] and gpt["evidence_commands"]
    assert gpt["review_conclusion"] == ordinary["review_conclusion"]
    assert gpt["independent_review"] == ordinary["independent_review"]
    assert gpt["independent_review"]["review_id"] == 11
    assert gpt["independent_review"]["state"] == state
    assert _model_queue_row(pr, family="gemini") == ordinary


@pytest.mark.parametrize("line,reason", [
    (
        "model_agent | model=gpt-6.2-sol | provider=OpenAI | source=runtime_reported "
        "| declaration_source=self_reported | reasoning_effort=max",
        "body_line_disagrees_with_declaration",
    ),
    ("model_agent · gpt-6.2-sol · OpenAI · self_reported · max", "runtime_basis_not_published"),
    ("model_agent · gpt-6.2-sol · OpenAI · runtime_reported · xhigh", "runtime_basis_not_published"),
    ("model_agent · gpt-6.2-sol · OpenAI (runtime_reported)", "runtime_basis_not_published"),
])
def test_runtime_publication_compares_provenance_and_effort_fields(line, reason):
    from loopx.capabilities.pr_review_queue.result_check import _reviewer_errors

    errors = _reviewer_errors({
        "actor_kind": "model_agent",
        "declaration_source": "runtime_reported",
        "declared_model": "gpt-6.2-sol",
        "declared_provider": "OpenAI",
        "declared_reasoning_effort": "max",
    }, f"Reviewer: {line}", execution_present=True, runtime_reported=True)
    assert f"reviewer:{reason}" in errors


@pytest.mark.parametrize("pretend_matching", ["old_head", "dismissed", "unknown", "retired", "authored"])
def test_non_covering_review_leaves_full_cross_family_review_due(pretend_matching):
    matching = _github_model_review(10, login="first-peer", family="gpt-6.2-sol")
    if pretend_matching == "old_head":
        matching["commit"] = {"oid": "2" * 40}
    elif pretend_matching == "dismissed":
        matching["state"] = "DISMISSED"
    elif pretend_matching == "unknown":
        matching = _github_model_review(10, login="first-peer", family="unknown")
    elif pretend_matching == "authored":
        matching["author"] = {"login": "shared-review-account", "is_bot": False}
    reviews = [matching, _github_model_review(11, login="second-peer", family="Gemini")]
    if pretend_matching == "retired":
        reviews.append(_github_model_review(12, login="first-peer", family="gpt-6.2-sol", sha="2" * 40))
    assert _model_queue_row(_github_model_pr(reviews))["review_action_kind"] == (
        "rereview_pull_request_exact_head"
    )


def test_cross_family_coverage_preserves_dissent_and_lifecycle_boundaries():
    prior = _github_model_review(10, login="peer", family="Gemini", state="CHANGES_REQUESTED")
    pr = _github_model_pr([prior], reviewDecision="CHANGES_REQUESTED")
    row = _model_queue_row(pr)
    assert row["review_conclusion"] == _model_queue_row(pr, family=None)["review_conclusion"]
    assert row["review_conclusion"]["verdict"] == "REQUEST_CHANGES"
    assert row["review_action_kind"] == "rereview_pull_request_exact_head"
    for changes in ({"isDraft": True}, {"state": "MERGED"}, {"state": "CLOSED"}):
        updated = pr | changes
        assert _model_queue_row(updated) == _model_queue_row(updated, family=None)


def test_model_queue_reads_complete_history_for_author_only_review_events():
    from loopx.capabilities.pr_review_queue.github_source import _attach_review_provenance

    review = _github_model_review(1, login="shared-review-account", family="Gemini")
    pr = _github_model_pr([review])
    pr.pop("reviews_complete")
    details = {"reviews": [review]}
    calls = []

    def run(arguments, **kwargs):
        calls.append(arguments)
        if arguments[0] == "api":
            return [[{
                "id": 1, "user": {"login": "shared-review-account", "type": "User"},
                "author_association": "MEMBER", "state": "COMMENTED",
                "commit_id": "1" * 40, "html_url": review["url"],
                "submitted_at": review["submittedAt"], "body": review["body"],
            }]]
        return {"headRefOid": pr["headRefOid"], "baseRefOid": pr["baseRefOid"]}

    options = {"repository": "example/project", "number": "1", "cwd": None, "run_gh_json": run}
    assert _attach_review_provenance(pr, details, **options)
    assert not calls and "reviews_complete" not in pr
    assert _attach_review_provenance(pr, details, **options, model_review_coverage=True)
    assert pr["reviews_complete"] is True
    assert [arguments[0] for arguments in calls] == ["api", "pr"]


@pytest.mark.parametrize(
    "body, expected",
    [
        ("Reviewer: Gemini | Google DeepMind (self_reported)", ("gemini", "self_reported")),
        ("Reviewer: model_agent | self_reported | Gemini | Google DeepMind", ("gemini", "self_reported")),
        ("Reviewer: model_agent · gpt-6.2-sol · OpenAI (runtime_reported, max)", ("gpt", "runtime_reported")),
        (
            "Reviewer: model_agent · GPT-6 · OpenAI · runtime_reported · effort_unavailable",
            ("gpt", "runtime_reported"),
        ),
        ("Reviewer: model_agent · Gemini · Google · self_reported", ("gemini", "self_reported")),
        ("Reviewer: model_agent · GPT-6 · OpenAI · runtime_reported · self_reported", None),
        ("Reviewer: model_agent; model=GPT-5; provider=OpenAI; declaration_source=self_reported.", ("gpt", "self_reported")),
        ("Reviewer: model_agent | model=Gemini | provider=Google DeepMind | source=self_reported", ("gemini", "self_reported")),
        ("Reviewer: model_agent | Gemini | Google | self_reported", ("gemini", "self_reported")),
        ("Reviewer: model_agent | model=Gemini | provider=Google | provider=OpenAI | source=self_reported", None),
        ("Reviewer: model_agent | source=self_reported | model=Gemini | provider=Google | declaration_source=runtime_reported", None),
        ("Reviewer: model_agent | Gemini | Google | self_reported | runtime_reported", None),
        ("Reviewer: model_agent · Gemini · Google", None),
        ("Reviewer: model_agent · Gemini · Google (self-reported family)", None),
        ("Reviewer: Gemini | OpenAI (runtime_reported)", None),
        ("Reviewer: not-gpt | OpenAI (runtime_reported)", None),
        ("Reviewer: GPT-6 | OpenAI (unverified)", None),
        ("<!-- Reviewer: GPT-6 | OpenAI (runtime_reported) -->", None),
        ("Reviewer: GPT-5 | OpenAI (self_reported)\nReviewer: GPT-6 | OpenAI (runtime_reported)", None),
    ],
)
def test_model_family_requires_an_unambiguous_published_provider_and_grade(body, expected):
    from loopx.capabilities.pr_review_queue.model_coverage import published_review_model

    assert published_review_model(body) == expected


def test_model_review_is_due_even_when_approval_readiness_was_observed():
    repository = "example/project"
    threads = {"complete": True, "total_count": 0, "unresolved_count": 0}
    review = _github_model_review(10, login="shared-review-account", family="Gemini")
    _, separator, rest = review["body"].partition("\n")
    review["body"] = f"Reviewer: model_agent | self_reported | Gemini | Google DeepMind{separator}{rest}"
    pr = _github_model_pr([review], review_thread_summary=threads)
    before = _model_queue_row(pr, family=None)
    material = readiness_material_state(
        repository=repository, item=before, review_threads=threads, wait_for_ci=False,
    )
    observations = {observation_key(repository, "1@" + "1" * 40): {
        "schema_version": MERGE_READINESS_OBSERVATION_SCHEMA_VERSION,
        "material_fingerprint": readiness_material_fingerprint(material),
    }}
    assert _model_queue_row(pr, family=None, readiness_observations=observations)["review_action_kind"] is None
    item = _model_queue_row(pr, readiness_observations=observations)
    assert item["review_action_kind"] == "rereview_pull_request_exact_head"
    assert item["review_conclusion"] == before["review_conclusion"]


def test_transient_unknown_merge_state_defers_without_declaring_merge_ready() -> None:
    from copy import deepcopy
    from loopx.capabilities.pr_review_queue.readiness_observation import (
        transient_unknown_merge_fields,
    )

    repository = "example/project"
    threads = {"complete": True, "total_count": 1, "unresolved_count": 0}
    stable = _concluded_item(
        conclusion={
            "valid": True,
            "status": "valid",
            "state": "APPROVED",
            "verdict": "APPROVE",
            "review_commit": "1" * 40,
            "invalid_reasons": [],
        },
        decision="APPROVED",
    ) | {
        "repository": repository,
        "base_oid": "a" * 40,
        "merge_state": "CLEAN",
        "mergeability": "MERGEABLE",
        "checks": {
            "total": 1,
            "counts": {"success": 1, "failure": 0, "pending": 0, "unknown": 0},
            "failures": [],
            "pending": [],
        },
        "wait_for_ci": True,
    }
    material = readiness_material_state(
        repository=repository,
        item=stable,
        review_threads=threads,
        wait_for_ci=True,
    )
    exact_head = f"1@{stable['head_oid']}"
    observed_record = {
        "schema_version": MERGE_READINESS_OBSERVATION_SCHEMA_VERSION,
        "material_fingerprint": readiness_material_fingerprint(material),
        "material_state": material,
        "ready": True,
    }
    observations = {observation_key(repository, exact_head): observed_record}

    # 1. Baseline stable state -> observed_unchanged
    stable_exec = materialize_review_execution(
        stable,
        fresh_audit_exact_heads=set(),
        readiness_observations=observations,
        repository=repository,
        review_threads=threads,
    )
    assert stable_exec["review_action_kind"] is None
    assert stable_exec["merge_readiness_observation"]["observation_state"] == "observed_unchanged"
    baseline_queue = build_pull_request_review_queue_observation(
        repository=repository,
        pull_requests=[stable | stable_exec],
        result_completeness={"complete": True},
    )

    # 2. Transient UNKNOWN on merge_state, mergeability, or both -> deferred & queue stays quiet
    for patch, expected_fields in [
        ({"merge_state": "UNKNOWN"}, ["merge_state"]),
        ({"mergeability": "UNKNOWN"}, ["mergeability"]),
        ({"merge_state": "UNKNOWN", "mergeability": "UNKNOWN"}, ["merge_state", "mergeability"]),
    ]:
        transient = deepcopy(stable) | patch
        transient_exec = materialize_review_execution(
            transient,
            fresh_audit_exact_heads=set(),
            readiness_observations=observations,
            repository=repository,
            review_threads=threads,
        )
        assert transient_exec["review_action_kind"] is None
        obs = transient_exec["merge_readiness_observation"]
        assert obs["observation_state"] == "transient_unknown_deferred"
        assert obs["transient_unknown_fields"] == expected_fields
        assert obs["merge_readiness_confirmed"] is False
        assert "--check-merge-readiness" in transient_exec["review_goal"]
        queue_obs = build_pull_request_review_queue_observation(
            repository=repository,
            pull_requests=[transient | transient_exec],
            result_completeness={"complete": True},
            previous_observation=baseline_queue,
        )
        assert queue_obs["observation_state"] == "observed_unchanged"
        assert queue_obs["candidate"] is None
        assert queue_obs["items"][0]["review_action_kind"] is None

    # 3. Recovery back to known state -> observed_unchanged again
    recovered = materialize_review_execution(
        stable,
        fresh_audit_exact_heads=set(),
        readiness_observations=observations,
        repository=repository,
        review_threads=threads,
    )
    assert recovered["review_action_kind"] is None
    assert recovered["merge_readiness_observation"]["observation_state"] == "observed_unchanged"

    # 4. Real transitions alongside UNKNOWN MUST NOT defer
    real_changes = [
        (deepcopy(stable) | {"merge_state": "UNKNOWN", "mergeability": "CONFLICTING"}, threads),
        (deepcopy(stable) | {"merge_state": "DIRTY", "mergeability": "UNKNOWN"}, threads),
        (deepcopy(stable) | {"merge_state": "UNKNOWN", "base_oid": "b" * 40}, threads),
        (deepcopy(stable) | {"merge_state": "UNKNOWN"}, dict(threads, unresolved_count=1)),
        (
            deepcopy(stable) | {
                "merge_state": "UNKNOWN",
                "checks": {
                    "total": 1,
                    "counts": {"success": 0, "failure": 1, "pending": 0, "unknown": 0},
                    "failures": ["ci"],
                    "pending": [],
                },
            },
            threads,
        ),
    ]
    for mutated, mutated_threads in real_changes:
        mat = readiness_material_state(
            repository=repository,
            item=mutated,
            review_threads=mutated_threads,
            wait_for_ci=True,
        )
        assert transient_unknown_merge_fields(observed_record, mat) == ()
        res = materialize_review_execution(
            mutated,
            fresh_audit_exact_heads=set(),
            readiness_observations=observations,
            repository=repository,
            review_threads=mutated_threads,
        )
        assert res["review_action_kind"] == "qualify_pull_request_merge_readiness"
        assert res["merge_readiness_observation"]["observation_state"] == "material_transition"

    # 5. Missing material_state in observation or unobserved PR MUST NOT defer
    legacy_obs = {
        observation_key(repository, exact_head): {
            "schema_version": MERGE_READINESS_OBSERVATION_SCHEMA_VERSION,
            "material_fingerprint": observed_record["material_fingerprint"],
        }
    }
    legacy_res = materialize_review_execution(
        deepcopy(stable) | {"merge_state": "UNKNOWN", "mergeability": "UNKNOWN"},
        fresh_audit_exact_heads=set(),
        readiness_observations=legacy_obs,
        repository=repository,
        review_threads=threads,
    )
    assert legacy_res["review_action_kind"] == "qualify_pull_request_merge_readiness"
    assert legacy_res["merge_readiness_observation"]["observation_state"] == "material_transition"

    unobserved_res = materialize_review_execution(
        deepcopy(stable) | {"merge_state": "UNKNOWN", "mergeability": "UNKNOWN"},
        fresh_audit_exact_heads=set(),
        readiness_observations={},
        repository=repository,
        review_threads=threads,
    )
    assert unobserved_res["review_action_kind"] == "qualify_pull_request_merge_readiness"
