"""Delivered handoff receipts expose the subject they delivered, only when paired exactly."""
from __future__ import annotations

from loopx.capabilities.native_chat.steward_turn_context import _receipt_subjects


def _request(agent_id: str, purpose: str, context: str) -> dict[str, object]:
    return {
        "goal_id": "maintenance",
        "agent_id": agent_id,
        "brief": {
            "schema_version": "collaboration_brief_v0",
            "purpose": purpose,
            "context": context,
            "constraints": [],
            "inputs": [],
            "acceptance": ["return the exact head"],
            "return_requirement": "reply in the original conversation",
        },
    }


def _receipt(agent_id: str) -> dict[str, object]:
    return {"goal_id": "maintenance", "agent_id": agent_id, "request_id": f"req-{agent_id}", "status": "delivered"}


def test_every_delivered_receipt_carries_its_own_pull_requests() -> None:
    requests = [
        _request("review-a", "Rebase the stalled docs fix.",
                 "https://github.com/example/repo/pull/12 at head abc; see also https://github.com/example/repo/pull/12"),
        _request("review-b", "Close the superseded change.", "https://github.com/example/repo/pull/34 is covered by main."),
    ]
    subjects = _receipt_subjects(requests, [_receipt("review-a"), _receipt("review-b")])
    assert subjects == [
        {"purpose": "Rebase the stalled docs fix.", "pull_requests": ["https://github.com/example/repo/pull/12"]},
        {"purpose": "Close the superseded change.", "pull_requests": ["https://github.com/example/repo/pull/34"]},
    ]


def test_single_request_response_pairs_with_single_receipt() -> None:
    subjects = _receipt_subjects(
        _request("review-a", "Plain-text private item.", "private repository item 7, no link"),
        [_receipt("review-a")],
    )
    assert subjects == [{"purpose": "Plain-text private item."}]


def test_partial_delivery_never_lends_a_failed_request_subject() -> None:
    # review-a failed and only review-b was delivered: counts differ, so no subject is inferred.
    requests = [
        _request("review-a", "Undelivered work.", "https://github.com/example/repo/pull/1"),
        _request("review-b", "Delivered work.", "https://github.com/example/repo/pull/2"),
    ]
    assert _receipt_subjects(requests, [_receipt("review-b")]) == [None]


def test_recipient_mismatch_drops_all_subjects() -> None:
    requests = [_request("review-a", "Work A.", ""), _request("review-b", "Work B.", "")]
    assert _receipt_subjects(requests, [_receipt("review-b"), _receipt("review-a")]) == [None, None]


def test_missing_requests_keep_receipts_without_subjects() -> None:
    assert _receipt_subjects(None, [_receipt("review-a")]) == [None]
