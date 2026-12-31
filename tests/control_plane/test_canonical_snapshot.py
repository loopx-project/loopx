"""Cross-language transport admission, independent of Todo domain validation."""

from copy import deepcopy

import pytest

from loopx.control_plane.coordination.canonical_snapshot import (
    METHOD,
    RESULT_SCHEMA,
    read_canonical_snapshot,
)


def pages():
    snapshot = {
        "goal_id": "goal-a",
        "store_identity": "store-a",
        "provider_revision": "r1",
        "cursor": "1",
        "query_sha256": "query-a",
        "todo_count": 3,
        "lease_count": 1,
    }
    metadata = {
        "todo_read_model": {"todo_count": 3},
        "handoff_mode": "native",
        "goal_acceptance_contract": {"criteria": []},
    }
    base = {
        "schema_version": RESULT_SCHEMA,
        "status": "page",
        "snapshot": snapshot,
        "metadata": metadata,
        "source_authority": "sqlite_v0",
        "decision_read_from_provider": True,
        "legacy_fallback_used": False,
    }
    return deepcopy(
        [
            {
                **base,
                "todos": [
                    {"todo_id": "a", "text": "保留🙂"},
                    {"todo_id": "b", "archive_state": "archived"},
                ],
                "leases": [],
                "goal_acceptance_work_guards": {"a": {"allowed": False}},
                "next": {"snapshot": snapshot, "todo_offset": 2, "lease_offset": 0},
            },
            {
                **base,
                "todos": [{"todo_id": "c", "depends_on": ["b"]}],
                "leases": [{"todo_id": "a", "version": 4}],
                "goal_acceptance_work_guards": {"c": {"allowed": True}},
                "next": None,
            },
        ]
    )


def read(responses, *, include_leases=True, lease_todo_ids=None):
    calls = []

    def rpc(method, request, *, timeout, large_local_snapshot):
        assert method == METHOD
        assert request["include_leases"] is include_leases
        if lease_todo_ids is None:
            assert "lease_todo_ids" not in request
        else:
            assert request["lease_todo_ids"] == sorted(lease_todo_ids)
        assert timeout == 15
        assert large_local_snapshot is True
        assert request["after"] == (None if not calls else calls[-1]["next"])
        response = responses[len(calls)]
        calls.append(deepcopy(response))
        return response

    result = read_canonical_snapshot(
        rpc=rpc,
        runtime_root="/disposable",
        goal_id="goal-a",
        include_leases=include_leases,
        projection_readback=None,
        timeout=15,
        lease_todo_ids=lease_todo_ids,
    )
    return result, calls


def test_complete_snapshot_preserves_archives_guards_and_leases():
    source = pages()
    result, calls = read(source)
    assert len(calls) == 2
    assert result["status"] == "loaded"
    assert result["todos"] == source[0]["todos"] + source[1]["todos"]
    assert result["todo_ids"] == ["a", "b", "c"]
    assert result["leases"] == source[1]["leases"]
    assert result["goal_acceptance_work_guards"] == {
        "a": {"allowed": False},
        "c": {"allowed": True},
    }
    assert result["provider_revision"] == "r1"


def test_pinned_oracle_refs_remain_bound_to_one_complete_snapshot():
    source = [deepcopy(page) for page in pages()]
    basis = {"revision": 2, "digest": "acceptance-a", "criteria": [{
        "id": "opening", "validation_files": [{"path": "check.py", "sha256": "a" * 64}],
        "oracle": {"kind": "owner_pinned_oracle", "source_id": "tour-checker",
            "input_refs": [], "output_refs": ["tour.txt"]},
    }]}
    for page in source:
        page["metadata"]["goal_acceptance_oracle_observation_basis"] = deepcopy(basis)
    result, calls = read(source)
    assert len(calls) == 2
    assert result["goal_acceptance_oracle_observation_basis"] == basis
    assert "goal_acceptance_oracle_observation_basis" not in result["goal_acceptance_contract"]
    source[1]["metadata"]["goal_acceptance_oracle_observation_basis"]["digest"] = "acceptance-b"
    mixed, _ = read(source)
    assert mixed["status"] == "failed"
    assert mixed["reason_code"] == "canonical_snapshot_result_invalid"
    assert "todos" not in mixed


@pytest.mark.parametrize("status", ["failed", "unavailable", "missing"])
def test_later_page_failure_discards_all_earlier_records(status):
    source = pages()
    source[1] = {
        "status": status,
        "reason_code": "canonical_snapshot_changed",
        "reason": "restart",
        "todos": [{"todo_id": "untrusted-partial"}],
    }
    result, calls = read(source)
    assert len(calls) == 2
    assert result == {
        "schema_version": "loopx_local_coordination_todo_list_result_v0",
        "status": status,
        "reason_code": "canonical_snapshot_changed",
        "reason": "restart",
    }


@pytest.mark.parametrize(
    "mutation",
    [
        "revision",
        "identity",
        "query",
        "metadata",
        "source",
        "duplicate",
        "out_of_order",
        "premature_end",
        "over_count",
        "non_integer_count",
        "skipped_offset",
        "boolean_offset",
        "no_progress",
        "leases_first",
        "foreign_guard",
        "missing_next",
        "fallback",
        "unpaged",
        "metadata_injection",
        "non_object",
        "missing_rows",
        "foreign_goal",
        "missing_snapshot",
    ],
)
def test_malformed_or_mixed_pages_never_escape_as_partial_success(mutation):
    source = pages()
    # Break aliasing deliberately: changing a later page must not mutate the first snapshot.
    source = [deepcopy(page) for page in source]
    first, last = source
    if mutation in {"revision", "identity", "query"}:
        last["snapshot"][
            {
                "revision": "provider_revision",
                "identity": "store_identity",
                "query": "query_sha256",
            }[mutation]
        ] = "other"
    elif mutation == "metadata":
        last["metadata"]["handoff_mode"] = "legacy"
    elif mutation == "source":
        last["source_authority"] = "file_v0"
    elif mutation == "duplicate":
        last["todos"][0]["todo_id"] = "b"
    elif mutation == "out_of_order":
        first["todos"].reverse()
    elif mutation == "premature_end":
        first["next"] = None
    elif mutation == "over_count":
        last["todos"].append({"todo_id": "d"})
    elif mutation == "non_integer_count":
        first["snapshot"]["todo_count"] = True
    elif mutation == "skipped_offset":
        first["next"]["todo_offset"] = 3
    elif mutation == "boolean_offset":
        first["next"]["lease_offset"] = False
    elif mutation == "no_progress":
        first["todos"] = []
        first["goal_acceptance_work_guards"] = {}
        first["next"]["todo_offset"] = 0
    elif mutation == "leases_first":
        first["leases"] = [{"todo_id": "a"}]
    elif mutation == "foreign_guard":
        last["goal_acceptance_work_guards"]["a"] = {"allowed": True}
    elif mutation == "missing_next":
        del last["next"]
    elif mutation == "fallback":
        last["legacy_fallback_used"] = True
    elif mutation == "unpaged":
        last["status"] = "loaded"
    elif mutation == "metadata_injection":
        last["metadata"]["todos"] = []
    elif mutation == "non_object":
        source[1] = []
    elif mutation == "missing_rows":
        del last["todos"]
    elif mutation == "foreign_goal":
        last["snapshot"]["goal_id"] = "goal-b"
    elif mutation == "missing_snapshot":
        del last["snapshot"]
    result, _ = read(source)
    assert result["status"] == "failed"
    assert result["reason_code"] == "canonical_snapshot_result_invalid"
    assert "todos" not in result and "leases" not in result


def test_empty_snapshot_is_complete_without_legacy_fallback():
    page = pages()[0]
    page["snapshot"].update(todo_count=0, lease_count=0)
    page.update(todos=[], leases=[], goal_acceptance_work_guards={}, next=None)
    page["metadata"]["todo_read_model"]["todo_count"] = 0
    result, calls = read([page])
    assert len(calls) == 1
    assert result["status"] == "loaded" and result["todos"] == []
    assert result["legacy_fallback_used"] is False


def test_todo_only_read_rejects_unrequested_lease_population():
    result, _ = read(pages(), include_leases=False)
    assert result["reason_code"] == "canonical_snapshot_result_invalid"


def test_lease_selection_verifies_the_entire_paged_population():
    first, last = pages()
    first["snapshot"].update(todo_count=0, lease_count=2)
    for page, todo_id in ((first, "a"), (last, "b")):
        page.update(todos=[], leases=[{"todo_id": todo_id}], goal_acceptance_work_guards={})
    first["next"].update(todo_offset=0, lease_offset=1)

    result, calls = read([first, last], lease_todo_ids={"b", "a"})
    assert len(calls) == 2
    assert result["todos"] == [] and result["leases"] == [{"todo_id": "a"}, {"todo_id": "b"}]

    last["leases"][0]["todo_id"] = "unselected"
    result, _ = read([first, last], lease_todo_ids={"a", "b"})
    assert result["reason_code"] == "canonical_snapshot_result_invalid"
    assert "escaped the lease selection" in result["reason"]
    assert "leases" not in result


def test_unicode_order_is_code_point_order_across_runtimes():
    source = pages()
    source[0]["todos"][0]["todo_id"] = "z"
    source[0]["todos"][1]["todo_id"] = "\ue000"
    source[1]["todos"][0]["todo_id"] = "🙂"
    for page in source:
        page["goal_acceptance_work_guards"] = {}
    result, _ = read(source)
    assert result["todo_ids"] == ["z", "\ue000", "🙂"]


@pytest.mark.parametrize("status", ["current", "delivered"])
def test_confirmed_row_omission_requires_matching_explicit_proof(status):
    from loopx.control_plane.coordination.local_authority import (
        LocalCoordinationAuthorityUnavailable,
        validate_canonical_todo_read,
    )

    witness = {"provider_revision": "r1", "changed": status == "delivered",
               "attempt": 1, "target": "latest"}
    payload = {
        "status": "loaded", "source_authority": "sqlite_v0",
        "decision_read_from_provider": True, "legacy_fallback_used": False,
        "provider_revision": "r1", "todos": [],
        "todo_read_model": {"schema_version": "loopx_todo_domain_read_record_v0", "todo_count": 3},
        "projection_readback": {"provider_revision": "r1", "observed_provider_revision": "r1",
                                "status": status, "next_action": "finish"},
    }
    kwargs = {"goal_id": "goal-a", "projection_readback": witness, "omit_confirmed_todos": True}
    assert validate_canonical_todo_read(payload, **kwargs) == payload
    for change in [{"omit_confirmed_todos": False}, {"projection_readback": None}]:
        with pytest.raises(LocalCoordinationAuthorityUnavailable):
            validate_canonical_todo_read(payload, **{**kwargs, **change})
    for mutation in ["missing_proof", "wrong_revision", "wrong_observed", "retry", "pending",
                     "unexpected_rows", "missing_count", "negative_count", "boolean_count"]:
        corrupt = deepcopy(payload)
        if mutation == "missing_proof":
            del corrupt["projection_readback"]
        elif mutation == "wrong_revision":
            corrupt["projection_readback"]["provider_revision"] = "r0"
        elif mutation == "wrong_observed":
            corrupt["provider_revision"] = "r2"
            corrupt["projection_readback"]["observed_provider_revision"] = "r2"
        elif mutation == "retry":
            corrupt["projection_readback"]["next_action"] = "retry"
        elif mutation == "pending":
            corrupt["projection_readback"]["status"] = "pending"
        elif mutation == "unexpected_rows":
            corrupt["todos"] = [{"todo_id": "a"}]
        elif mutation == "missing_count":
            del corrupt["todo_read_model"]["todo_count"]
        else:
            corrupt["todo_read_model"]["todo_count"] = -1 if mutation == "negative_count" else True
        with pytest.raises(LocalCoordinationAuthorityUnavailable):
            validate_canonical_todo_read(corrupt, **kwargs)
    # Pending delivery retains the complete retry source, even with the opt-in.
    pending = deepcopy(payload)
    pending["todos"] = [{"todo_id": key} for key in "abc"]
    pending["projection_readback"].update(status="pending", next_action="retry")
    assert validate_canonical_todo_read(pending, **kwargs) == pending
