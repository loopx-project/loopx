"""Read verified card decisions without opening a writable Chat store."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from ..control_plane.collaboration.action_store_common import (
    AUTHENTICATED_LARK_CARD_CALLBACK,
    HUMAN_ACTOR_CLASS,
    is_str_dict,
    parse_utc_timestamp,
)


@dataclass(frozen=True)
class CardDecision:
    identity_digest: str
    proposal_id: str
    action_kind: str
    actor_class: str
    verification_kind: str
    decision: str
    delivered_at: datetime
    confirmed_at: datetime


_LEGACY_LARK_CALLBACK = "legacy_lark_authenticated_card_callback_v0"
_LEGACY_OPERATION_CONFIRMATION_FIELDS = frozenset(
    {
        "provider",
        "event_id",
        "principal",
        "message_id",
        "chat_id",
        "app_id",
        "surface_kind",
        "interaction_kind",
        "confirmation_digest",
        "card_digest",
        "confirmed_at",
        "decision",
    }
)
_LEGACY_REVIEW_CONFIRMATION_FIELDS = frozenset(
    {
        "provider",
        "event_id",
        "principal",
        "message_id",
        "chat_id",
        "app_id",
        "audience_id",
        "state_fingerprint",
        "card_digest",
        "confirmed_at",
        "decision",
    }
)


def _object(value: object) -> Mapping[str, object] | None:
    return value if is_str_dict(value) else None


def _matches_delivery(
    confirmation: Mapping[str, object],
    delivery: Mapping[str, object],
    fields: tuple[str, ...],
) -> bool:
    for field in fields:
        value = confirmation.get(field)
        if not isinstance(value, str) or not value.strip() or value != delivery.get(field):
            return False
    return True


def _proposal_goal_id(proposal: Mapping[str, object]) -> str | None:
    """Return one unambiguous Goal binding, never a precedence guess."""

    parameters = _object(proposal.get("normalized_parameters")) or {}
    context = _object(proposal.get("context")) or {}
    goal_ids = {
        token
        for value in (parameters.get("goal_id"), context.get("goal_id"))
        if (token := str(value or "").strip())
    }
    return next(iter(goal_ids)) if len(goal_ids) == 1 else None


def _verified_confirmation(
    value: object, *, legacy_fields: frozenset[str]
) -> tuple[Mapping[str, object], str] | None:
    confirmation = _object(value)
    if (
        confirmation is None
        or confirmation.get("provider") != "lark"
        or confirmation.get("decision") not in ("confirm", "reject")
        or not all(isinstance(value, str) and value.strip()
                   for value in (confirmation.get("event_id"), confirmation.get("principal")))
    ):
        return None
    if (
        confirmation.get("actor_class") == HUMAN_ACTOR_CLASS
        and confirmation.get("verification_kind") == AUTHENTICATED_LARK_CARD_CALLBACK
    ):
        return confirmation, AUTHENTICATED_LARK_CARD_CALLBACK
    if (
        set(confirmation) == legacy_fields
        and "actor_class" not in confirmation
        and "verification_kind" not in confirmation
    ):
        return confirmation, _LEGACY_LARK_CALLBACK
    return None


def _operation_decision(
    proposal: Mapping[str, object],
) -> tuple[CardDecision, str] | None:
    operation = _object(proposal.get("operation"))
    parameters = _object(proposal.get("normalized_parameters"))
    if operation is None or parameters is None:
        return None
    verified = _verified_confirmation(
        operation.get("confirmation"),
        legacy_fields=_LEGACY_OPERATION_CONFIRMATION_FIELDS,
    )
    delivery = _object(operation.get("delivery"))
    if verified is None or delivery is None:
        return None
    confirmation, verification_kind = verified
    if (
        confirmation.get("surface_kind") != "group_message_card"
        or confirmation.get("interaction_kind") != "button_callback"
    ):
        return None
    if not _matches_delivery(
        confirmation,
        delivery,
        ("provider", "message_id", "chat_id", "app_id", "card_digest"),
    ):
        return None
    principals = parameters.get("authorized_principals")
    if (
        not _matches_delivery(confirmation, operation, ("confirmation_digest",))
        or not isinstance(principals, list)
        or confirmation["principal"] not in principals
    ):
        return None
    return _decision(
        proposal,
        confirmation,
        delivery,
        verification_kind=verification_kind,
    )


def _review_decision(
    proposal: Mapping[str, object],
) -> tuple[CardDecision, str] | None:
    review = _object(proposal.get("review_card"))
    if review is None:
        return None
    verified = _verified_confirmation(
        review.get("confirmation"), legacy_fields=_LEGACY_REVIEW_CONFIRMATION_FIELDS
    )
    deliveries = _object(review.get("deliveries"))
    if verified is None or deliveries is None:
        return None
    confirmation, verification_kind = verified
    audience = confirmation.get("audience_id")
    if not isinstance(audience, str) or not audience.strip():
        return None
    delivery = _object(deliveries.get(audience))
    if delivery is None or not _matches_delivery(
        confirmation,
        delivery,
        ("provider", "message_id", "chat_id", "app_id", "card_digest"),
    ):
        return None
    if confirmation.get("principal") != review.get(
        "authorized_principal"
    ) or not _matches_delivery(confirmation, review, ("state_fingerprint",)):
        return None
    return _decision(
        proposal,
        confirmation,
        delivery,
        verification_kind=verification_kind,
    )


def _decision(
    proposal: Mapping[str, object],
    confirmation: Mapping[str, object],
    delivery: Mapping[str, object],
    *,
    verification_kind: str,
) -> tuple[CardDecision, str]:
    identity = json.dumps(
        [proposal["proposal_id"], confirmation["event_id"]],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return CardDecision(
        identity_digest=hashlib.sha256(identity).hexdigest(),
        proposal_id=str(proposal["proposal_id"]),
        action_kind=str(proposal["action_kind"]),
        actor_class=HUMAN_ACTOR_CLASS,
        verification_kind=verification_kind,
        decision=str(confirmation["decision"]),
        delivered_at=parse_utc_timestamp(
            delivery.get("delivered_at"), error="delivery.delivered_at must include a timezone"
        ).astimezone(timezone.utc),
        confirmed_at=parse_utc_timestamp(
            confirmation.get("confirmed_at"), error="confirmation.confirmed_at must include a timezone"
        ).astimezone(timezone.utc),
    ), str(confirmation["principal"])


def read_card_decisions(
    runtime_root: Path, *, goal_id: str, start: datetime, end: datetime,
) -> list[CardDecision]:
    """Scope one physical snapshot to one Goal, time window and human."""
    from ..control_plane.collaboration.action_store import read_action_proposals

    if not goal_id.strip() or start.tzinfo is None or end.tzinfo is None or end < start:
        raise ValueError("Card decisions require a Goal and an ordered timezone-aware interval")
    decisions: list[CardDecision] = []
    principal: str | None = None
    for proposal in read_action_proposals(runtime_root, goal_id=goal_id):
        proposal_id = proposal.get("proposal_id")
        if not isinstance(proposal_id, str) or not proposal_id.strip() or _proposal_goal_id(proposal) != goal_id:
            continue
        result = (
            _operation_decision(proposal) if proposal.get("action_kind") == "operation.execute"
            else _review_decision(proposal) if proposal.get("action_kind") == "team.plan"
            else None
        )
        if result is None:
            continue
        decision, actor = result
        if not start <= decision.confirmed_at <= end:
            continue
        if principal is not None and actor != principal:
            raise ValueError("LoopX attention capture requires one human principal")
        principal = actor
        decisions.append(decision)
    return decisions
