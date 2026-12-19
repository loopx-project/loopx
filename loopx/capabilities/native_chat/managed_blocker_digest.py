"""Zero-LLM deterministic blocker digest delivery for managed Sessions.

Reuses the native periodic-report cadence journal to admit due weekday/daily
windows, applies consecutive-unchanged anti-fatigue folding (>=3 runs by
default), suppresses empty blocker digests without external writes, and
dispatches verified Goal Channel delivery without ever starting an LLM turn.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from importlib import import_module
import inspect
from pathlib import Path
from typing import Protocol

from ...control_plane.digest_envelope import ENVELOPED_SHA256_PATTERN
from ...control_plane.projects.registry_codec import load_registry
from ...registry import registry_goals
from ..periodic_report.blocker_digest import (
    DEFAULT_COLLAPSE_AFTER_RUNS,
    apply_blocker_digest_anti_fatigue,
    build_goal_blocker_digest,
)
from ..periodic_report.cadence_journal import (
    admit_cadence_window,
    read_cadence_blocker_digest_intent,
    read_cadence_journal,
    read_previous_blocker_digest_receipt,
    record_cadence_blocker_digest_delivery,
    record_cadence_blocker_digest_intent,
)
from ..periodic_report.goal_configuration import managed_session_report_destination
from ..periodic_report.machine_defaults import resolve_active_goal_periodic_report_subscription
from ..periodic_report.machine_store import read_periodic_report_machine_defaults
from .managed_worktree import admit_idle_request
from .steward_commands import native_goal_source
from .steward_managed_mode import ManagedSessionTurn
from .steward_monitor_turns import StewardControllerProtocol


class BlockerDigestDeliverer(Protocol):
    """Provider-owned Goal Channel delivery callback invoked only when non-empty."""

    def __call__(
        self,
        *,
        registry_path: Path,
        runtime_root: Path,
        goal_id: str,
        window_id: str,
        digest: Mapping[str, object],
        history_start_at: str | None = None,
        expected_target_digest: str | None = None,
        finalize_digest: Callable[[str], Mapping[str, object]] | None = None,
        before_send: Callable[[str | None], None] | None = None,
    ) -> Mapping[str, object]: ...


def _default_goal_channel_deliverer() -> BlockerDigestDeliverer:
    module = import_module("loopx.extensions.lark.blocker_digest_delivery")
    deliverer = getattr(module, "deliver_blocker_digest_to_goal_channel")
    return deliverer


class ManagedSessionBlockerDigest:
    """Deterministic zero-LLM scheduled blocker digest runner on one managed Session."""

    def __init__(
        self,
        controller: StewardControllerProtocol,
        *,
        deliver_fn: BlockerDigestDeliverer | None = None,
    ) -> None:
        self._controller = controller
        self._deliver_fn = deliver_fn

    def subscription(
        self, session_id: str
    ) -> tuple[dict[str, object], dict[str, object], Path, Path] | None:
        """Resolve an active Goal blocker-digest subscription owned by this Session."""
        session = self._controller.store.load_session(session_id)
        if not session or not session.get("managed_agent_id"):
            return None
        request = admit_idle_request(
            ManagedSessionTurn(self._controller),
            session_id,
            str(session["managed_agent_id"]),
        )
        actor = dict(request["actor"])
        goal_id = str(actor["goal_id"])
        registry_path, runtime_root = native_goal_source(self._controller, goal_id)
        goal = next(
            (
                item
                for item in registry_goals(load_registry(registry_path))
                if item.get("id") == goal_id
            ),
            None,
        )
        if not goal or goal.get("status") != "active":
            return None
        subscription = resolve_active_goal_periodic_report_subscription(
            goal,
            read_periodic_report_machine_defaults(runtime_root),
        )
        if (
            not subscription
            or subscription.get("source") != "goal_override"
            or subscription.get("profile_preset") != "blocker-digest"
            or subscription.get("schedule") is None
            or managed_session_report_destination(subscription) != session_id
        ):
            return None
        return actor, dict(subscription), registry_path, runtime_root

    def deliver_due(
        self,
        session_id: str,
        *,
        now: datetime | None = None,
    ) -> tuple[dict[str, object], bool]:
        """Admit and deterministically settle one due blocker-digest window without an LLM turn."""
        resolved = self.subscription(session_id)
        if resolved is None:
            return {}, False
        actor, subscription, registry_path, runtime_root = resolved
        goal_id = str(actor["goal_id"])
        agent_id = str(actor["agent_id"])
        evaluated_at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)

        def _live_subscription() -> dict[str, object] | None:
            latest = self.subscription(session_id)
            return latest[1] if latest is not None else None

        admission = admit_cadence_window(
            runtime_root=runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
            subscription=subscription,
            now=evaluated_at,
            subscription_resolver=_live_subscription,
        )
        if admission.get("status") != "pending" or not isinstance(admission.get("window"), Mapping):
            return {}, False
        window = dict(admission["window"])
        window_id = str(window["window_id"])

        completed_at = evaluated_at.isoformat().replace("+00:00", "Z")
        frozen_intent = read_cadence_blocker_digest_intent(
            runtime_root=runtime_root,
            goal_id=goal_id,
            expected_window_id=window_id,
        )
        deliverer = self._deliver_fn or _default_goal_channel_deliverer()
        accepts_before_send = False
        accepts_expected_target_digest = False
        accepts_finalize_digest = False
        try:
            params = inspect.signature(deliverer).parameters
            has_var_kw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            )
            accepts_before_send = "before_send" in params or has_var_kw
            accepts_expected_target_digest = (
                "expected_target_digest" in params or has_var_kw
            )
            accepts_finalize_digest = "finalize_digest" in params or has_var_kw
        except (TypeError, ValueError):
            accepts_before_send = True
            accepts_expected_target_digest = True
            accepts_finalize_digest = True

        expected_target_digest: str | None = None
        finalized_state: dict[str, object] = {
            "candidate_intent": None,
            "target_digest": None,
        }
        finalize_callback: Callable[[str], Mapping[str, object]] | None = None
        digest: dict[str, object]

        if frozen_intent is None:
            raw_options = subscription.get("blocker_digest")
            options = dict(raw_options) if isinstance(raw_options, Mapping) else {}
            locale = str(options.get("locale") or "en")
            suppress_empty = bool(options.get("suppress_empty", True))
            max_items = int(options.get("max_items_per_section", 10))
            collapse_after = (
                options["collapse_after_runs"]
                if "collapse_after_runs" in options
                else DEFAULT_COLLAPSE_AFTER_RUNS
            )
            group_by_owner = bool(options.get("group_by_owner", False))
            raw_fallback = options.get("default_fallback_owner")
            default_fallback_owner = str(raw_fallback) if isinstance(raw_fallback, str) else None
            raw_routing = options.get("owner_routing")
            owner_routing = (
                {str(k): str(v) for k, v in raw_routing.items()}
                if isinstance(raw_routing, Mapping)
                else None
            )

            previous = read_previous_blocker_digest_receipt(
                runtime_root=runtime_root,
                goal_id=goal_id,
                exclude_window_id=window_id,
            )
            previous_digest = (
                str(previous.get("digest_sha256") or "") or None
                if isinstance(previous, Mapping)
                else None
            )
            previous_streak = (
                int(previous.get("unchanged_streak") or 0)
                if isinstance(previous, Mapping)
                else 0
            )
            raw_previous_target = (
                previous.get("target_digest") if isinstance(previous, Mapping) else None
            )
            previous_target_digest = (
                raw_previous_target
                if isinstance(raw_previous_target, str)
                and ENVELOPED_SHA256_PATTERN.fullmatch(raw_previous_target)
                else None
            )

            raw_digest = build_goal_blocker_digest(
                registry_path=registry_path,
                goal_id=goal_id,
                runtime_root=runtime_root,
                now=evaluated_at,
                max_items_per_section=max_items,
                suppress_empty=suppress_empty,
                locale=locale,
                group_by_owner=group_by_owner,
                default_fallback_owner=default_fallback_owner,
                owner_routing=owner_routing,
            )
            if raw_digest.get("should_deliver") is not True:
                receipt = {
                    "digest_sha256": str(raw_digest["digest_sha256"]),
                    "outcome": "suppressed_empty",
                    "unchanged_streak": 0,
                    "message_id": None,
                    "completed_at": completed_at,
                }
                record_cadence_blocker_digest_delivery(
                    runtime_root=runtime_root,
                    goal_id=goal_id,
                    expected_window_id=window_id,
                    receipt=receipt,
                )
                return {
                    "kind": "blocker_digest_delivery",
                    "session_id": session_id,
                    "goal_id": goal_id,
                    "window_id": window_id,
                    "llm_turn_created": False,
                    **receipt,
                }, True

            def _finalize_for_target(current_target_digest: str | None) -> dict[str, object]:
                finalized = apply_blocker_digest_anti_fatigue(
                    raw_digest,
                    previous_digest_sha256=previous_digest,
                    previous_unchanged_streak=previous_streak,
                    previous_target_digest=previous_target_digest,
                    current_target_digest=current_target_digest,
                    require_matching_target=True,
                    collapse_after_runs=collapse_after,
                    locale=locale,
                )
                anti_fatigue = finalized.get("anti_fatigue")
                streak_val = (
                    int(anti_fatigue.get("unchanged_streak") or 0)
                    if isinstance(anti_fatigue, Mapping)
                    else 0
                )
                collapsed_val = (
                    isinstance(anti_fatigue, Mapping)
                    and anti_fatigue.get("collapsed") is True
                )
                candidate: dict[str, object] = {
                    "digest_sha256": str(finalized["digest_sha256"]),
                    "markdown": str(finalized["markdown"]),
                    "locale": str(finalized.get("locale") or locale),
                    "collapsed": bool(collapsed_val),
                    "unchanged_streak": int(streak_val),
                    "generated_at": str(finalized.get("generated_at") or completed_at),
                    "created_at": completed_at,
                }
                if (
                    isinstance(current_target_digest, str)
                    and ENVELOPED_SHA256_PATTERN.fullmatch(current_target_digest)
                ):
                    candidate["target_digest"] = current_target_digest
                    finalized_state["target_digest"] = current_target_digest
                else:
                    finalized_state["target_digest"] = None
                finalized_state["candidate_intent"] = candidate
                return finalized

            if accepts_finalize_digest:
                digest = dict(raw_digest)
                finalize_callback = _finalize_for_target
            else:
                # Target identity cannot be confirmed before rendering; start at full card / streak 1.
                digest = _finalize_for_target(None)
        else:
            raw_target_digest = frozen_intent.get("target_digest")
            if (
                not isinstance(raw_target_digest, str)
                or not ENVELOPED_SHA256_PATTERN.fullmatch(raw_target_digest)
            ):
                raise RuntimeError(
                    "blocker digest frozen intent lacks verified target identity digest; "
                    "retaining pending cadence window"
                )
            expected_target_digest = raw_target_digest
            candidate_frozen = dict(frozen_intent)
            finalized_state["candidate_intent"] = candidate_frozen
            finalized_state["target_digest"] = expected_target_digest
            digest = {
                "should_deliver": True,
                "goal_id": goal_id,
                "generated_at": str(candidate_frozen["generated_at"]),
                "locale": str(candidate_frozen["locale"]),
                "digest_sha256": str(candidate_frozen["digest_sha256"]),
                "markdown": str(candidate_frozen["markdown"]),
                "anti_fatigue": {
                    "collapsed": bool(candidate_frozen["collapsed"]),
                    "unchanged_streak": int(candidate_frozen["unchanged_streak"]),
                },
            }

        expected_revision = str(window["subscription_revision"])

        def _verify_before_send(target_digest: str | None = None) -> None:
            latest = self.subscription(session_id)
            if latest is None:
                raise RuntimeError(
                    "blocker digest subscription or original session is no longer active"
                )
            latest_actor, latest_subscription, latest_registry, latest_runtime = latest
            if (
                str(latest_actor.get("goal_id") or "") != goal_id
                or str(latest_actor.get("agent_id") or "") != agent_id
                or latest_registry != registry_path
                or latest_runtime != runtime_root
                or str(latest_subscription.get("effective_revision") or "") != expected_revision
            ):
                raise RuntimeError(
                    "blocker digest subscription revision or target changed before send"
                )
            latest_journal = read_cadence_journal(
                runtime_root=runtime_root,
                goal_id=goal_id,
            )
            if (
                latest_journal is None
                or latest_journal["window"] != window
                or latest_journal["publication"] is not None
                or latest_journal.get("retirement") is not None
                or latest_journal.get("task_completion") is not None
                or latest_journal.get("blocker_digest_delivery") is not None
            ):
                raise RuntimeError(
                    "blocker digest cadence window is no longer pending before send"
                )
            current_candidate = finalized_state.get("candidate_intent")
            if not isinstance(current_candidate, Mapping):
                raise RuntimeError(
                    "blocker digest payload was not finalized for verified target before send"
                )
            intent_to_record = dict(current_candidate)
            if expected_target_digest is not None:
                if target_digest != expected_target_digest:
                    raise RuntimeError(
                        "blocker digest verified target identity changed before send"
                    )
                intent_to_record["target_digest"] = expected_target_digest
            elif accepts_before_send:
                if (
                    not isinstance(target_digest, str)
                    or not ENVELOPED_SHA256_PATTERN.fullmatch(target_digest)
                ):
                    raise RuntimeError(
                        "blocker digest verified target identity digest is required before send"
                    )
                finalized_target = finalized_state.get("target_digest")
                if finalized_target is not None and target_digest != finalized_target:
                    raise RuntimeError(
                        "blocker digest verified target identity changed after anti-fatigue finalization"
                    )
                intent_to_record["target_digest"] = target_digest
                finalized_state["target_digest"] = target_digest
                finalized_state["candidate_intent"] = intent_to_record
            record_cadence_blocker_digest_intent(
                runtime_root=runtime_root,
                goal_id=goal_id,
                expected_window_id=window_id,
                intent=intent_to_record,
            )

        history_start_at = str(window.get("due_at") or "").strip() or None
        deliver_kwargs: dict[str, object] = {
            "registry_path": registry_path,
            "runtime_root": runtime_root,
            "goal_id": goal_id,
            "window_id": window_id,
            "digest": digest,
            "history_start_at": history_start_at,
        }
        if expected_target_digest is not None:
            if not accepts_expected_target_digest:
                raise RuntimeError(
                    "blocker digest deliverer cannot verify frozen target identity digest before retry"
                )
            deliver_kwargs["expected_target_digest"] = expected_target_digest
        if finalize_callback is not None:
            deliver_kwargs["finalize_digest"] = finalize_callback
        if accepts_before_send:
            deliver_kwargs["before_send"] = _verify_before_send
        else:
            _verify_before_send()
        delivery_result = deliverer(**deliver_kwargs)  # type: ignore[arg-type]
        current_candidate = finalized_state.get("candidate_intent")
        pinned_target_digest = expected_target_digest or finalized_state.get("target_digest")
        message_id = str(delivery_result.get("message_id") or "").strip()
        if (
            not isinstance(current_candidate, Mapping)
            or delivery_result.get("status") != "sent"
            or delivery_result.get("readback_verified") is not True
            or delivery_result.get("goal_channel_verified") is not True
            or delivery_result.get("sender_identity_verified") is not True
            or not message_id
            or (
                pinned_target_digest is not None
                and delivery_result.get("target_digest") != pinned_target_digest
            )
        ):
            raise RuntimeError(
                "blocker digest delivery failed verification; retaining pending cadence window"
            )

        streak = int(current_candidate["unchanged_streak"])
        collapsed = bool(current_candidate["collapsed"])
        digest_sha256 = str(current_candidate["digest_sha256"])
        outcome = "collapsed_unchanged" if collapsed else "delivered"
        receipt = {
            "digest_sha256": digest_sha256,
            "outcome": outcome,
            "unchanged_streak": streak,
            "message_id": message_id,
            "completed_at": completed_at,
        }
        record_cadence_blocker_digest_delivery(
            runtime_root=runtime_root,
            goal_id=goal_id,
            expected_window_id=window_id,
            receipt=receipt,
        )
        return {
            "kind": "blocker_digest_delivery",
            "session_id": session_id,
            "goal_id": goal_id,
            "window_id": window_id,
            "llm_turn_created": False,
            **receipt,
        }, True
