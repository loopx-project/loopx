"""Worker lifecycle for the Lark Goal Topic runtime."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack, nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import partial
import hashlib
import logging
import os
from pathlib import Path
import shutil
from subprocess import Popen
import threading
import time
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from ...chat.manager import MANAGER_AGENT_OBJECTIVE
from ...file_lock import try_exclusive_file_lock
from ..background_runtime import HostedWorker
from ..ts_runtime import invoke_ts_module_export
from .cli_resolution import LarkCliUnavailableError
from .goal_channel_contracts import bindings_for_goal
from .goal_channel_operation import OPERATION_CARD_ACTION_SCHEMA_VERSION, handle_goal_channel_operation_callback
from .manager_context import session_turn_effect
from .private_steward_triage import TRIAGE_CARD_ACTION, capture_callback, profile_supports_cards
from .team_plan_confirmation import (
    TeamPlanReviewCallbackStream,
    active_profile_chat_ids,
    deliver_team_plan_review_cards_from_runtime,
    handle_lark_review_callback_for_profile,
)

if TYPE_CHECKING:
    from ...chat.actions import ChatActionService
    from ...chat.runtime import ChatRuntimeController
    from .private_conversations import LarkPrivateConversations


Payload = dict[str, object]
PayloadView = Mapping[str, object]
SnapshotProvider = Callable[[], PayloadView]
ProfilePoller = Callable[[str, threading.Event], None]
ManagerRouteReconciler = Callable[[PayloadView], PayloadView]


class _DeliveryWorker(Protocol):
    thread: threading.Thread
    def start(self) -> object: ...
    def repeat(
        self, step: Callable[[], float | None], *, interval_seconds: float,
        on_error: Callable[[], None] | None = None, wait: Callable[[float], object] | None = None,
    ) -> None: ...
    def close(self, *, timeout: float = 2) -> None: ...


@runtime_checkable
class _DeliveryTaskProvider(Protocol):
    def pending(self) -> bool: ...
    def reconcile(self) -> int: ...


@runtime_checkable
class _AttentionProvider(Protocol):
    def has_enabled(self) -> bool: ...
    def reconcile(self) -> int: ...


@runtime_checkable
class _IngressObserver(Protocol):
    def observe(self, *, cancelled: Callable[[], bool]) -> list[str]: ...


def _as_int(value: object) -> int:
    if isinstance(value, (int, float)):
        return int(value)
    return int(value) if isinstance(value, str) and value else 0


def _default_health(updated_at: str | None = None) -> Payload:
    health: Payload = {
        "status": "starting", "event_count": 0, "replied_count": 0,
        "last_event_status": None, "error_code": None, "restart_count": 0,
    }
    if updated_at is not None:
        health["updated_at"] = updated_at
    return health


@dataclass(frozen=True)
class ProfileTransport:
    cli_bin: str
    app_id: str
    consumer_lease_key: str
    callback_chats: tuple[str, ...]
    other_binding_id: str


@dataclass(frozen=True)
class ProfileWorkerFingerprint:
    transport: ProfileTransport
    owner_binding_id: str = ""


ProfileWorker = tuple[threading.Event, threading.Thread, ProfileWorkerFingerprint]
MessageConsumer = tuple[threading.Event, Popen[str], threading.Event]


class LarkGoalTopicRuntimeService:
    """Own one event-consumer worker per reusable Lark App profile."""

    _LISTENER_SNAPSHOT_TTL_SECONDS = 5.0
    _REPORT_POLL_SECONDS = 30

    def __init__(
        self,
        *,
        snapshot_provider: SnapshotProvider,
        runtime_root: str | Path,
        runtime_controller: ChatRuntimeController,
        action_service: ChatActionService | None = None,
        private_conversations: LarkPrivateConversations | None = None,
        profile_poller: ProfilePoller | None = None,
        manager_route_reconciler: ManagerRouteReconciler | None = None,
    ) -> None:
        self.snapshot_provider = snapshot_provider
        self.runtime_root = Path(runtime_root).expanduser().resolve()
        self.runtime_controller = runtime_controller
        self.action_service = action_service
        self.private_conversations = private_conversations
        self._profile_poller = profile_poller or self._poll_profile
        self.manager_route_reconciler = manager_route_reconciler
        self._lock = threading.Lock()
        self._listener_snapshot_cond = threading.Condition(threading.Lock())
        self._listener_snapshot_in_flight = False
        self._listener_snapshot_value: PayloadView | None = None
        self._listener_snapshot_at = 0.0
        self._listener_snapshot_generation = 0
        self._workers: dict[str, ProfileWorker] = {}
        self._retiring_workers: set[threading.Thread] = set()
        self._message_consumers: dict[str, MessageConsumer] = {}
        self._default_home = Path.home()
        self._lease_dir = os.environ.get("LOOPX_LARK_EVENT_BUS_LEASE_DIR", "").strip()
        self._health: dict[str, Payload] = {}
        self._closed = threading.Event()
        self._delivery_wakeup = threading.Event()
        self._startup_thread: threading.Thread | None = None
        self._refresh_retry: threading.Timer | None = None
        self._refresh_retry_requested = False
        self._profile_refresh_sequence = 0
        self._observed_profile_refresh_sequence = 0
        self._delivery_thread: threading.Thread | None = None
        self._delivery_worker: _DeliveryWorker = HostedWorker(
            target=self._reconcile_private,
            stop=self._closed,
            name="loopx-lark-private-delivery",
            retry_seconds=5,
        )

    def start(self) -> None:
        """Discover existing bindings without blocking the HTTP readiness path."""

        with self._lock:
            if self._closed.is_set():
                return
            if self._startup_thread is None:
                self._startup_thread = threading.Thread(
                    target=self._refresh_on_start, name="loopx-lark-startup", daemon=True
                )
                self._startup_thread.start()
            if self.private_conversations is not None:
                self._delivery_worker.start()
                self._delivery_thread = self._delivery_worker.thread

    def _reconcile_private(self) -> None:
        # Keep slow provider writes/readbacks off the scan loop. At most four
        # persisted requests run, with no executor backlog or extra listener.
        # The per-request journal lock retains ambiguous-write/no-resend safety.
        transport = self.private_conversations
        if transport is None:
            return
        pending: dict[Path, Future[int]] = {}
        attempted: dict[Path, int] = {}
        ready: dict[Path, None] = {}
        attention: Future[int] | None = None
        reports: Future[int] | None = None
        feedback: Future[int] | None = None
        discovery: Future[list[Path]] | None = None
        ingress: Future[list[str]] | None = None
        attention_due = reports_due = feedback_due = discovery_due = 0.0
        discovery_yielded = False
        ingress_due = time.monotonic() + 60
        wakeup_scope = getattr(self.runtime_controller, "turn_release_wakeup", None)
        # Older/custom controllers retain polling. One local hint wakes the
        # existing scanner.
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="loopx-lark-private-reply") as pool, \
                (wakeup_scope(self._delivery_wakeup) if callable(wakeup_scope) else nullcontext()):
            def finish_job(
                job: Future[int] | None, due: float, cooldown: float, warning: str
            ) -> tuple[Future[int] | None, float]:
                if job is None or not job.done():
                    return job, due
                try:
                    job.result()
                except Exception:
                    logging.getLogger(__name__).warning(warning)
                return None, time.monotonic() + cooldown

            def step() -> None:
                nonlocal attempted, ready, attention, attention_due, reports, reports_due
                nonlocal ingress, ingress_due, feedback, feedback_due, discovery, discovery_due, discovery_yielded
                # Clear BEFORE scanning: an arrival during the scan must also
                # wake the following wait, rather than disappear in that gap.
                self._delivery_wakeup.clear()
                feedback, feedback_due = finish_job(feedback, feedback_due, 5, "App input reaction reconciliation is pending")
                reports, reports_due = finish_job(
                    reports, reports_due, self._REPORT_POLL_SECONDS, "Original private report delivery is pending"
                )
                if ingress is not None and ingress.done():
                    try:
                        for profile in ingress.result():
                            with self._lock:
                                worker = self._workers.get(profile)
                                current = self._message_consumers.get(profile)
                                if (worker is not None and worker[2].owner_binding_id
                                        and current is not None and current[0] is worker[0]):
                                    self._disconnect_message_consumer(current)
                    except Exception:
                        logging.getLogger(__name__).warning("Private Chat source observation is unavailable")
                    ingress = None
                    ingress_due = time.monotonic() + 60
                attention, attention_due = finish_job(attention, attention_due, 30, "Owner notification reconciliation is pending")
                for path, future in list(pending.items()):
                    if not future.done():
                        continue
                    pending.pop(path)
                    try:
                        future.result()
                    except Exception:
                        logging.getLogger(__name__).warning("Private Chat delivery reconciliation is pending")
                if discovery is not None and discovery.done():
                    try:
                        # Keep new hints even if the separate body scan fails.
                        # A previous attempt only affects their order.
                        for path in discovery.result():
                            if path not in pending:
                                ready.setdefault(path, None)
                    except Exception:
                        logging.getLogger(__name__).warning("Private Chat historical discovery is pending")
                    discovery = None
                    discovery_due = time.monotonic() + 5
                try:
                    body_paths = getattr(transport, "pending_body_paths", None)
                    paths = body_paths() if callable(body_paths) else transport.pending_delivery_paths()
                    # Discovery can temporarily hide a durable request during
                    # backoff. Retain its fairness count until the source is
                    # actually removed, so earlier hints cannot starve later work.
                    attempted = {path: count for path, count in attempted.items() if path.exists()}
                    # Keep scheduling hints apart from lifetime attempt counts.
                    # A delivered body or an earlier held recovery can become
                    # eligible again. Retain the new hint until a slot opens.
                    ready = {path: None for path in ready if path.exists()}
                    for path in paths:
                        if path not in pending:
                            ready.setdefault(path, None)
                    active_background = sum(job is not None for job in (feedback, reports, attention, ingress, discovery))
                    discovery_ready = (callable(body_paths) and discovery is None
                        and time.monotonic() >= discovery_due)
                    raw_owner_attention = getattr(transport, "owner_attention", None)
                    owner_attention = raw_owner_attention if isinstance(raw_owner_attention, _AttentionProvider) else None
                    attention_ready = (owner_attention is not None and attention is None
                        and time.monotonic() >= attention_due and owner_attention.has_enabled())
                    raw_observer = getattr(transport, "ingress", None)
                    observer = raw_observer if isinstance(raw_observer, _IngressObserver) else None
                    ingress_ready = (observer is not None and ingress is None
                        and time.monotonic() >= ingress_due)
                    raw_report_provider = getattr(transport, "steward_reports", None)
                    report_provider = raw_report_provider if isinstance(raw_report_provider, _DeliveryTaskProvider) else None
                    reports_ready = (report_provider is not None and reports is None
                        and time.monotonic() >= reports_due and report_provider.pending())
                    if report_provider is not None and reports is None and time.monotonic() >= reports_due:
                        reports_due = time.monotonic() + self._REPORT_POLL_SECONDS
                    recovery_path = getattr(transport, "is_recovery_path", lambda path: False)
                    # Fresh bodies take the next released slot ahead of old
                    # recovery probes, including discoveries retained while
                    # full. Attempts retain fairness within each class. This
                    # local hint never admits/replays a request or skips its
                    # original grant and provider-attempt checks.
                    recovering: dict[Path, bool] = {}
                    for path in ready:
                        try:
                            recovering[path] = recovery_path(path)
                        except (OSError, ValueError, KeyError, TypeError, AttributeError):
                            # Keep an already discovered request eligible for the next
                            # scan. Its historical discovery may be backed off.
                            continue
                    due_background = sum((reports_ready, attention_ready, ingress_ready, discovery_ready))
                    scheduled_body = False
                    for path in sorted(recovering, key=lambda path: (recovering[path], attempted.get(path, 0))):
                        occupied = len(pending) + active_background
                        if occupied >= 4 or self._closed.is_set():
                            break
                        # Give an unsent body the next available slot when due
                        # checks would otherwise reserve every free slot.
                        if occupied + due_background >= 4 and (recovering[path] or scheduled_body
                                or (discovery_ready and discovery_yielded)):
                            break
                        pending[path] = pool.submit(transport.reconcile_request, path)
                        scheduled_body = scheduled_body or not recovering[path]
                        del ready[path]
                        attempted[path] = attempted.get(path, 0) + 1
                    # Let an unsent original reply use the only free slot first.
                    # Once that body yields it, the due scan wins over recurring
                    # attempts, so newly committed App replies remain discoverable.
                    discovery_yielded = discovery_yielded or (discovery_ready and scheduled_body)
                    if (discovery_ready and len(pending) + active_background < 4
                            and not self._closed.is_set()):
                        discovery = pool.submit(transport.pending_delivery_paths)
                        discovery.add_done_callback(lambda _: self._delivery_wakeup.set())
                        discovery_yielded = False
                    if (reports_ready and report_provider is not None and not self._closed.is_set()
                            and len(pending) + int(feedback is not None) + int(attention is not None or attention_ready) + int(ingress is not None or ingress_ready) + int(discovery is not None) < 4):
                        reports = pool.submit(report_provider.reconcile)
                    if (attention_ready and owner_attention is not None and not self._closed.is_set()
                            and len(pending) + int(feedback is not None) + int(reports is not None) + int(ingress is not None or ingress_ready) + int(discovery is not None) < 4):
                        attention = pool.submit(owner_attention.reconcile)
                    if (ingress_ready and observer is not None and not self._closed.is_set()
                            and len(pending) + int(feedback is not None) + int(reports is not None) + int(attention is not None) + int(discovery is not None) < 4):
                        raw_observe = getattr(transport, "observe_ingress", observer.observe)
                        observe_fn: Callable[..., list[str]] = raw_observe if callable(raw_observe) else observer.observe
                        ingress = pool.submit(observe_fn, cancelled=self._closed.is_set)
                    app_feedback = getattr(transport, "reconcile_app_feedback", None)
                    # Optional feedback uses one slot in this same bounded
                    # pool and leaves capacity for canonical body deliveries.
                    if (callable(app_feedback) and feedback is None and time.monotonic() >= feedback_due
                            and len(pending) + int(reports is not None) + int(attention is not None)
                            + int(ingress is not None) + int(discovery is not None) < 3 and not self._closed.is_set()):
                        feedback = pool.submit(app_feedback)
                except Exception:
                    logging.getLogger(__name__).warning("Private Chat delivery discovery is pending")

            self._delivery_worker.repeat(step, interval_seconds=1, wait=self._delivery_wakeup.wait,
                on_error=lambda: logging.getLogger(__name__).warning(
                    "Private Chat delivery discovery is pending"))

    def _admit_private(self, profile: str, event: Payload, *,
                       expected_binding_id: str | None = None) -> Payload:
        conversations = self.private_conversations
        if conversations is None or self._closed.is_set():
            raise RuntimeError("Lark conversation service is closed")
        if expected_binding_id is not None:
            result = conversations.admit(
                profile, event, defer_background_stop=True, expected_binding_id=expected_binding_id
            )
        else:
            result = conversations.admit(profile, event, defer_background_stop=True)
        # Admission owns persistence and authorization. Only after it returns
        # may the existing reply worker look for its durable work; duplicates
        # and denied inputs still cannot manufacture a pending journal entry.
        self._delivery_wakeup.set()
        return dict(result)

    def _handle_private_steward_callback(
        self, profile: str, event: PayloadView, action: PayloadView,
    ) -> PayloadView:
        if self.private_conversations is None or self._closed.is_set():
            raise ValueError("private Steward callback route is unavailable")
        result = capture_callback(self.private_conversations, profile, event, action)
        self._delivery_wakeup.set()
        return result

    def _invalidate_listener_snapshot(self) -> int:
        with self._listener_snapshot_cond:
            self._listener_snapshot_generation += 1
            self._listener_snapshot_value = None
            self._listener_snapshot_at = 0.0
            self._listener_snapshot_cond.notify_all()
            return self._listener_snapshot_generation

    def _seed_listener_snapshot(self, generation: int, snapshot: PayloadView) -> None:
        with self._listener_snapshot_cond:
            if self._listener_snapshot_generation == generation and not self._closed.is_set():
                self._listener_snapshot_value = snapshot
                self._listener_snapshot_at = time.monotonic()

    def _read_listener_snapshot(self) -> PayloadView:
        with self._listener_snapshot_cond:
            while self._listener_snapshot_in_flight:
                self._listener_snapshot_cond.wait()
            if (
                not self._closed.is_set()
                and self._listener_snapshot_value is not None
                and time.monotonic() - self._listener_snapshot_at < self._LISTENER_SNAPSHOT_TTL_SECONDS
            ):
                return self._listener_snapshot_value
            generation = self._listener_snapshot_generation
            self._listener_snapshot_in_flight = True
        try:
            fresh = self.snapshot_provider()
        finally:
            with self._listener_snapshot_cond:
                self._listener_snapshot_in_flight = False
                self._listener_snapshot_cond.notify_all()
        with self._listener_snapshot_cond:
            if self._listener_snapshot_generation == generation and not self._closed.is_set():
                self._listener_snapshot_value = fresh
                self._listener_snapshot_at = time.monotonic()
        return fresh

    def _refresh_on_start(self) -> None:
        while not self._closed.is_set():
            try:
                self.refresh()
                return
            except Exception:
                logging.getLogger(__name__).warning(
                    "Lark binding discovery failed; retrying in the background"
                )
            self._closed.wait(5)

    def _retry_profile_refresh(self) -> None:
        with self._lock:
            self._refresh_retry_requested = False
        try:
            retry_needed = self._refresh_profile_workers(resume_queues=False)
        except (OSError, LarkCliUnavailableError):
            retry_needed = True
        except Exception:
            logging.getLogger(__name__).warning("Lark profile refresh failed")
            retry_needed = False
        with self._lock:
            self._refresh_retry = None
            if retry_needed or self._refresh_retry_requested:
                self._schedule_profile_refresh()

    def _schedule_profile_refresh(self) -> None:
        # Called under the service lock. Only the configuration read is retried.
        if self._closed.is_set():
            return
        if self._refresh_retry is not None:
            # A foreground failure can arrive while the timer is finishing.
            self._refresh_retry_requested = True
            return
        self._refresh_retry = threading.Timer(5, self._retry_profile_refresh)
        self._refresh_retry.daemon = True
        self._refresh_retry.start()

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def _update_health(self, profile: str, **updates: object) -> None:
        with self._lock:
            current = dict(self._health.get(profile) or _default_health())
            current["event_count"] = _as_int(current.get("event_count")) + _as_int(
                updates.pop("event_count", 0)
            )
            current["replied_count"] = _as_int(current.get("replied_count")) + _as_int(
                updates.pop("replied_count", 0)
            )
            current.update(updates)
            current["updated_at"] = self._now()
            self._health[profile] = current

    def health_snapshot(self) -> dict[str, Payload]:
        """Return content-free listener health keyed by safe profile reference."""

        with self._lock:
            snapshot = {profile: dict(health) for profile, health in self._health.items()}
            workers = [
                (profile, fingerprint.transport.app_id)
                for profile, (stop, _thread, fingerprint) in self._workers.items()
                if not stop.is_set() and profile in snapshot
            ]
        if self.private_conversations is not None:
            streams = self.private_conversations.steward_callback_streams
            for profile, app_id in workers:
                stream = streams.get((profile, app_id))
                if stream is not None and (error := stream.readiness_error()):
                    snapshot[profile]["callback_error_code"] = error
        return snapshot

    @staticmethod
    def _disconnect_message_consumer(consumer: MessageConsumer) -> bool:
        """End the current pipe under the service lock and let the worker drain."""

        stop, process, requested = consumer
        if stop.is_set():
            return False
        if not requested.is_set() and process.poll() is None:
            requested.set()
            try:
                process.terminate()
            except OSError:
                requested.clear()
                logging.getLogger(__name__).warning("Lark message consumer could not reconnect")
                return False
        return True

    @staticmethod
    def _consumer_lease_key(profile: str, config: Mapping[str, object]) -> str:
        identity = str(config.get("bot_app_id") or profile)
        return str(config.get("consumer_ref") or hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32])

    def _consumer_lease_dir(self) -> Path:
        """Keep unpatched consumer lease paths scoped to construction HOME."""
        if self._lease_dir:
            return Path(self._lease_dir)
        home_func = getattr(Path.home, "__func__", None)
        unpatched = (
            home_func is not None
            and home_func.__module__.startswith("pathlib")
            and home_func.__name__ == "home"
        )
        home = self._default_home if unpatched else Path.home()
        return home / ".loopx" / "lark-consumers"

    @staticmethod
    def _stop_consumer_process(consumer: MessageConsumer | None) -> None:
        if consumer is None:
            return
        consumer_stop, process, _requested = consumer
        consumer_stop.set()
        if process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass

    def _listener_configs(self, snapshot: PayloadView) -> tuple[dict[str, dict[str, object]], set[str]]:
        from . import goal_topic_runtime as runtime

        profiles = runtime._active_profile_configs(snapshot)
        legacy = {
            profile for profile, config in runtime._active_group_profile_configs(snapshot).items()
            if not config.get("bot_app_id") and not profiles[profile].get("bot_app_id")
        }
        inventory = getattr(self.private_conversations, "configured_profile_apps", None)
        unavailable: set[str] = set()
        if not callable(inventory):
            return profiles, unavailable
        apps_by_cli: dict[str, dict[str, str] | None] = {}
        for profile in sorted(legacy):
            config = profiles[profile]
            cli_bin = str(config["cli_bin"])
            if cli_bin not in apps_by_cli:
                try:
                    raw_apps = inventory(cli_bin=cli_bin)
                    apps_by_cli[cli_bin] = {str(k): str(v) for k, v in raw_apps.items()} if isinstance(raw_apps, Mapping) else None
                except (OSError, LarkCliUnavailableError):
                    apps_by_cli[cli_bin] = None
            apps = apps_by_cli[cli_bin]
            if apps is None:
                unavailable.add(profile)
                continue
            app_id = apps.get(profile)
            if app_id:
                # Fence the original profile and the resolved App on both
                # sides of a private binding change.
                profiles[profile] = {**config, "bot_app_id": app_id, "consumer_ref": self._consumer_lease_key(profile, config)}
        return profiles, unavailable

    @staticmethod
    def _listener_snapshot(
        snapshot: PayloadView,
        profile_configs: Mapping[str, Mapping[str, object]],
    ) -> PayloadView:
        payload = snapshot.get("target_payload")
        if not isinstance(payload, Mapping):
            return snapshot
        targets = payload.get("targets")
        if not isinstance(targets, Mapping):
            return snapshot
        resolved = dict(targets)
        for ref, target in targets.items():
            if not isinstance(target, Mapping):
                continue
            identity = target.get("identity")
            if not isinstance(identity, Mapping) or identity.get("bot_app_id"):
                continue
            profile = str(identity.get("sender_profile") or "").strip()
            app_id = profile_configs.get(profile, {}).get("bot_app_id")
            if app_id:
                resolved[ref] = {**target, "identity": {**identity, "bot_app_id": app_id}}
        # Only the listener's view gets the observed App identity. Topic
        # bindings, sender profiles and reply destinations still come from the
        # current configuration.
        return {**snapshot, "target_payload": {**payload, "targets": resolved}}

    def _profile_worker_fingerprint(
        self, snapshot: PayloadView, profile: str, profile_config: Mapping[str, object]
    ) -> ProfileWorkerFingerprint:
        callback_chats = tuple(active_profile_chat_ids(snapshot, profile)) if self.action_service is not None else ()
        app_id = str(profile_config.get("bot_app_id") or "")
        binding_id = str(profile_config.get("binding_id") or "")
        owner_binding_id = binding_id if app_id and profile_config.get("audience") == "owner" else ""
        cli_bin = str(profile_config.get("cli_bin") or "lark-cli")
        executable = shutil.which(cli_bin)
        return ProfileWorkerFingerprint(
            transport=ProfileTransport(
                # Legacy settings can name the same CLI that Chat resolved
                # to a full path when configuring the private binding.
                cli_bin=str(Path(executable).absolute()) if executable else cli_bin,
                app_id=app_id,
                consumer_lease_key=self._consumer_lease_key(profile, profile_config),
                callback_chats=callback_chats,
                other_binding_id="" if owner_binding_id else binding_id,
            ),
            owner_binding_id=owner_binding_id,
        )

    def _poll_profile(self, profile: str, stop: threading.Event) -> None:
        # Resolve through the compatibility module at call time so existing
        # integrations that patch its entrypoints keep working during the move.
        from . import goal_topic_runtime as runtime

        with self._lock:
            worker = self._workers.get(profile)
            managed_worker = worker is not None and worker[0] is stop
        restart_count = 0
        try:
            while not stop.is_set():
                self._update_health(
                    profile,
                    status="starting" if restart_count == 0 else "retrying",
                    error_code=None,
                    restart_count=restart_count,
                )
                try:

                    def answer(route: PayloadView, text: str) -> PayloadView:
                        effective_route = route
                        if (route.get("conversation_kind") == "manager"
                                and route.get("native_mention") is not True
                                and self.manager_route_reconciler is not None):
                            try:
                                effective_route = self.manager_route_reconciler(route)
                            except Exception as exc:
                                raise runtime.LarkGoalTopicTurnFailed(
                                    "manager_channel_route_reconcile_failed", session_turn_effect(route)
                                ) from exc
                        snapshot = self.snapshot_provider()
                        contexts = snapshot.get("goal_contexts")
                        contexts = contexts if isinstance(contexts, Mapping) else {}
                        context = contexts.get(str(effective_route.get("goal_id") or ""))
                        context = context if isinstance(context, Mapping) else {}
                        answer_result = runtime.answer_lark_goal_topic(
                            route=effective_route, text=text,
                            work_dir=str(context.get("work_dir") or self.runtime_root),
                            objective=str(context.get("objective") or effective_route.get("goal_id") or ""),
                            runtime_controller=self.runtime_controller,
                        )
                        if isinstance(answer_result, Mapping):
                            response_text = str(answer_result.get("response_text") or "")
                            raw_proposals = answer_result.get("proposal_ids")
                            proposal_ids = (
                                [str(item) for item in raw_proposals]
                                if isinstance(raw_proposals, Iterable)
                                and not isinstance(raw_proposals, (str, bytes, Mapping))
                                else []
                            )
                        else:
                            response_text = str(answer_result)
                            proposal_ids = []
                        effect_receipt = answer_result.get("effect_receipt") if isinstance(answer_result, Mapping) else None
                        return {
                            "response_text": response_text,
                            "effect_receipt": effect_receipt or session_turn_effect(effective_route),
                            "proposal_ids": proposal_ids,
                        }

                    def deliver_proposals(route: PayloadView, proposal_ids: list[str]) -> PayloadView:
                        return deliver_team_plan_review_cards_from_runtime(
                            proposal_ids=proposal_ids, manager_route=route,
                            runtime_controller=self.runtime_controller, runtime_root=self.runtime_root,
                        )

                    def handle_review_callback(event: PayloadView) -> PayloadView:
                        action = event.get("action_value")
                        if isinstance(action, Mapping) and action.get("schema_version") == TRIAGE_CARD_ACTION:
                            return self._handle_private_steward_callback(profile, event, action)
                        profile_config = runtime._active_profile_configs(self.snapshot_provider()).get(profile)
                        if isinstance(action, Mapping) and action.get("schema_version") == OPERATION_CARD_ACTION_SCHEMA_VERSION:
                            if not profile_config or profile_config.get("bot_app_id") != expected_app:
                                raise ValueError("Lark operation callback App changed")
                            # Operation proposals belong to the coordination
                            # owner, independently of the private Chat root.
                            owner_root = getattr(self.runtime_controller, "coordination_runtime_root", None)
                            if not isinstance(owner_root, Path):
                                raise ValueError("Lark operation callback coordination owner is unavailable")
                            op_callback = (
                                partial(handle_goal_channel_operation_callback, runner=self.private_conversations.runner)
                                if self.private_conversations is not None
                                else handle_goal_channel_operation_callback
                            )
                            return op_callback(
                                event, runtime_root=owner_root, action_store_root=owner_root / "chat" / "actions",
                                profile_app_id=expected_app, profile=profile,
                                cli_bin=str(profile_config.get("cli_bin") or "lark-cli"),
                            )
                        if self.action_service is None:
                            raise ValueError("Lark manager review callbacks require Chat actions")
                        return handle_lark_review_callback_for_profile(
                            event, action_service=self.action_service,
                            action_store_root=self.runtime_root / "chat" / "actions",
                            profile_config=profile_config,
                        )

                    snapshot = self.snapshot_provider()
                    profile_configs, unavailable = self._listener_configs(snapshot)
                    if profile in unavailable:
                        # A new subprocess must acquire locks for a fresh App
                        # observation. Only an already running pipe may stay.
                        self._update_health(profile, status="retrying", error_code="lark_profile_inventory_unavailable")
                        stop.wait(5)
                        continue
                    profile_config = profile_configs.get(profile)
                    if profile_config is None:
                        break
                    # A retry can read a different App before the configuration
                    # refresh replaces this worker. Match the leases and routing
                    # to the same committed discovery.
                    with self._lock:
                        worker = self._workers.get(profile)
                        if managed_worker:
                            if worker is None or worker[0] is not stop:
                                break
                            expected_app = worker[2].transport.app_id
                        elif worker is not None and worker[0] is not stop:
                            break
                        else:
                            expected_app = str(profile_config.get("bot_app_id") or "")
                    if str(profile_config.get("bot_app_id") or "") != expected_app:
                        self.refresh()
                        continue
                    private_profiles = snapshot.get("private_profiles")
                    private_binding = private_profiles.get(profile) if isinstance(private_profiles, Mapping) else None
                    binding_id = private_binding.get("binding_id") if isinstance(private_binding, Mapping) else None
                    reconnect_requested = threading.Event()
                    # A group-only connection must not pick up private work
                    # read before a newly added owner binding. A provider with
                    # no separate group route still owns its private admission.
                    private_admitter: Callable[[str, Payload], PayloadView] | None = (
                        self._admit_private if self.private_conversations is not None and (
                            isinstance(private_binding, Mapping)
                            or profile not in runtime._active_group_profile_configs(snapshot)
                        ) else None
                    )
                    bound_owner = (
                        private_admitter is not None
                        and isinstance(binding_id, str) and bool(binding_id)
                        and isinstance(private_binding, Mapping)
                        and private_binding.get("audience") == "owner"
                    )
                    private_steward_callbacks = (
                        self.private_conversations is not None and profile_supports_cards(profile_config)
                    )
                    if bound_owner:
                        assert isinstance(binding_id, str)

                        def admit_bound_private(profile_name: str, event: Payload) -> Payload:
                            # An event read by the old stream cannot follow a
                            # same-App rebind while it waits for admission.
                            return self._admit_private(profile_name, event, expected_binding_id=binding_id)

                        private_admitter = admit_bound_private

                    def start_consumer(args: list[str]) -> Popen[str]:
                        process: Popen[str] = runtime._default_process_factory(args)
                        if args[3:6] == ["event", "consume", "im.message.receive_v1"]:
                            with self._lock:
                                worker = self._workers.get(profile)
                                if worker is not None and worker[0] is stop:
                                    self._message_consumers[profile] = (stop, process, reconnect_requested)
                        return process

                    # A bot App can have several local profile aliases and Chat
                    # servers can use different runtime roots or ports. The
                    # consumer lease must therefore be machine/App scoped.
                    app_id = str(profile_config.get("bot_app_id") or "").strip()
                    # Legacy group listeners retain their original profile
                    # lease alongside the resolved App lease.
                    digests = {self._consumer_lease_key(profile, profile_config)}
                    if app_id:
                        digests.add(hashlib.sha256(app_id.encode("utf-8")).hexdigest()[:32])
                    # A legacy/shared consumer holds both identities: wait for
                    # the old process and fence new aliases on other servers.
                    with ExitStack() as leases:
                        lease_dir = self._consumer_lease_dir()
                        acquired = [leases.enter_context(try_exclusive_file_lock(
                            lease_dir / key,
                            operation="lark_event_consumer")) for key in sorted(digests)]
                        if any(lease is None for lease in acquired) or (
                            app_id and invoke_ts_module_export(
                                "packages/loopx-lark/src/event-bus-lease.ts", "coreCanStartBotConsumer",
                                {"leaseDir": str(lease_dir), "botAppId": app_id},
                            ) is not True
                        ):
                            leases.close()
                            self._update_health(profile, status="standby", error_code="lark_event_consumer_owned_elsewhere")
                            stop.wait(5)
                            continue

                        def listener_snapshot() -> PayloadView:
                            current = self._read_listener_snapshot()
                            with self._lock:
                                # Reuse the same observations used to admit
                                # each worker. A successful refresh adds new
                                # aliases without replacing this message pipe.
                                apps = {name: {"bot_app_id": worker[2].transport.app_id} for name, worker in self._workers.items()}
                            # The pipe's identity is fixed for its lifetime.
                            # Fresh target/Topic bindings still gate dispatch.
                            apps[profile] = {"bot_app_id": expected_app}
                            return self._listener_snapshot(current, apps)

                        def capture(route: Mapping[str, object]) -> dict[str, object]:
                            return runtime.capture_topic_mention(route, self.runtime_controller)

                        def register_callback_stream(stream: TeamPlanReviewCallbackStream) -> None:
                            conversations = self.private_conversations
                            if conversations is None:
                                return
                            streams = conversations.steward_callback_streams
                            key = (profile, app_id)
                            streams[key] = stream
                            leases.callback(streams.pop, key, None)

                        stream_call = (
                            partial(runtime.stream_lark_goal_topic_profile, process_factory=start_consumer)
                            if self.private_conversations is not None
                            else runtime.stream_lark_goal_topic_profile
                        )
                        try:
                            result = stream_call(
                                profile=profile, snapshot_provider=listener_snapshot, stop=stop,
                                runtime_root=self.runtime_root, answer=answer,
                                # Recheck binding eligibility per event, including
                                # events drained from an old provider connection.
                                capture_mention=capture, private_admitter=private_admitter,
                                proposal_deliverer=deliver_proposals,
                                callback_availability_sink=register_callback_stream if private_steward_callbacks else None,
                                review_callback_handler=(
                                    handle_review_callback
                                    if private_steward_callbacks or (
                                        self.action_service is not None and profile in runtime._active_group_profile_configs(snapshot)
                                    )
                                    else None
                                ),
                                health_sink=lambda update: self._update_health(profile, **dict(update)),
                            )
                        finally:
                            with self._lock:
                                current = self._message_consumers.get(profile)
                                if current is not None and current[0] is stop:
                                    del self._message_consumers[profile]
                    if result.get("status") == "configuration_removed":
                        self._update_health(
                            profile, status="inactive", error_code="lark_route_configuration_removed", restart_count=restart_count
                        )
                        break
                    if stop.is_set():
                        break
                    restart_count += 1
                    error_code = result.get("error_code")
                    requested_disconnect = reconnect_requested.is_set() and error_code == "lark_event_source_disconnected"
                    self._update_health(
                        profile, status="retrying", restart_count=restart_count,
                        error_code=None if result.get("ok") is True or requested_disconnect else str(error_code or "lark_event_listener_failed"),
                    )
                except Exception:
                    restart_count += 1
                    self._update_health(profile, status="retrying", error_code="lark_event_listener_failed", restart_count=restart_count)
                stop.wait(min(5.0, 0.25 * (2 ** min(restart_count, 4))))
            current_thread = threading.current_thread()
            with self._lock:
                current_worker = self._workers.get(profile)
                replaced_by_new_worker = (
                    current_worker is not None
                    and current_worker[1] is not current_thread
                )
            if (
                not self._closed.is_set()
                and not replaced_by_new_worker
                and self._health.get(profile, {}).get("status") != "inactive"
            ):
                self._update_health(profile, status="stopped", error_code=None)
        finally:
            current_thread = threading.current_thread()
            with self._lock:
                worker = self._workers.get(profile)
                if worker is not None and worker[1] is current_thread:
                    self._workers.pop(profile, None)
                self._retiring_workers.discard(current_thread)
            if managed_worker and not self._closed.is_set():
                try:
                    reconfigured = profile in runtime._active_profile_configs(
                        self.snapshot_provider()
                    )
                except Exception:
                    reconfigured = False
                if reconfigured:
                    self.refresh()

    def refresh(self) -> None:
        if self._refresh_profile_workers():
            with self._lock:
                self._schedule_profile_refresh()

    def _refresh_profile_workers(self, *, resume_queues: bool = True) -> bool:
        """Apply known listener changes and report whether discovery must retry."""
        with self._lock:
            if self._closed.is_set():
                return False
            self._profile_refresh_sequence += 1
            sequence = self._profile_refresh_sequence
        snapshot_generation = self._invalidate_listener_snapshot()
        snapshot = self.snapshot_provider()
        self._seed_listener_snapshot(snapshot_generation, snapshot)
        profile_configs, unavailable = self._listener_configs(snapshot)
        with self._lock:
            if self._closed.is_set():
                return False
            # Record discovery before queue recovery can block, so an older
            # inventory retry cannot stop a worker that still has queued events.
            self._observed_profile_refresh_sequence = max(
                self._observed_profile_refresh_sequence, sequence
            )
        desired = {
            profile: self._profile_worker_fingerprint(
                snapshot,
                profile,
                profile_config,
            )
            for profile, profile_config in profile_configs.items()
        }
        if self._closed.is_set():
            return False
        if resume_queues:
            self._resume_session_queues(snapshot)
        # A filesystem read may outlive server shutdown (for example, while
        # waiting for OS directory consent). Never start effects after close.
        with self._lock:
            if self._closed.is_set():
                return False
            if sequence < self._observed_profile_refresh_sequence:
                # Discovery can advance while this refresh is resuming queues.
                return True
            for profile in unavailable:
                replacement = desired.pop(profile)
                worker = self._workers.get(profile)
                if worker is None:
                    continue
                previous = worker[2]
                # Keep the original pipe and locks while the same group's
                # local App inventory is unavailable. Routing still checks
                # current grants; an observed removal uses the stop path.
                if (
                    previous.transport.cli_bin == replacement.transport.cli_bin
                    and previous.transport.callback_chats == replacement.transport.callback_chats
                    and not previous.transport.other_binding_id
                ):
                    desired[profile] = previous
            stale = (set(self._workers) - set(desired)) | {
                profile for profile in set(self._workers) & set(desired) if self._workers[profile][2] != desired[profile]
            }
            for profile in stale:
                stop, thread, previous = self._workers[profile]
                next_fingerprint = desired.get(profile)
                consumer = self._message_consumers.get(profile)
                if (next_fingerprint is not None and previous.transport == next_fingerprint.transport
                        and consumer is not None and consumer[0] is stop):
                    # Group routes still own their queued messages. The old
                    # private admission closure fences its revoked binding
                    # while the same worker drains under the existing App lease.
                    if self._disconnect_message_consumer(consumer):
                        self._workers[profile] = (stop, thread, next_fingerprint)
                    continue
                self._workers.pop(profile)
                if thread.is_alive():
                    self._retiring_workers.add(thread)
                stop.set()
                if consumer is not None and consumer[0] is stop:
                    self._stop_consumer_process(consumer)
            missing = set(desired) - set(self._workers)
            for profile in sorted(missing):
                stop = threading.Event()
                self._health[profile] = _default_health(updated_at=self._now())
                thread = threading.Thread(
                    target=self._profile_poller, args=(profile, stop), name=f"loopx-lark-{profile}", daemon=True
                )
                self._workers[profile] = (stop, thread, desired[profile])
                thread.start()
        return bool(unavailable)

    def _resume_session_queues(self, snapshot: PayloadView) -> None:
        binding_payloads, contexts = snapshot.get("binding_payloads"), snapshot.get("goal_contexts")
        if isinstance(binding_payloads, Mapping) and isinstance(contexts, Mapping):
            for goal_id, payload in binding_payloads.items():
                if not isinstance(payload, Mapping):
                    continue
                for binding in bindings_for_goal(payload, str(goal_id)):
                    if self._closed.is_set():
                        return
                    raw_routing = binding.get("routing")
                    routing: PayloadView = raw_routing if isinstance(raw_routing, Mapping) else {}
                    if routing.get("ingress_mode") != "session_queue":
                        continue
                    context = contexts.get(str(goal_id))
                    context = context if isinstance(context, Mapping) else {}
                    session_id = str(binding.get("session_id") or "")
                    work_dir = str(context.get("work_dir") or "")
                    try:
                        has_queued_turns = bool(session_id and self.runtime_controller.store.queued_turns(session_id))
                    except KeyError:
                        has_queued_turns = False
                    if has_queued_turns and work_dir:
                        resolved_work_dir = Path(work_dir).expanduser().resolve()
                        # Discovery is slow I/O; only cancellation and the
                        # controller's I/O-free worker admission belong here.
                        with self._lock:
                            if self._closed.is_set():
                                return
                            self.runtime_controller.resume_session_queue(
                                session_id=session_id, work_dir=resolved_work_dir,
                                objective=MANAGER_AGENT_OBJECTIVE
                                if routing.get("conversation_kind") == "manager"
                                else str(context.get("objective") or goal_id),
                            )

    def active_profiles(self) -> list[str]:
        with self._lock:
            return sorted(self._workers)

    def close(self) -> None:
        self._closed.set()
        self._invalidate_listener_snapshot()
        self._delivery_wakeup.set()
        current_thread = threading.current_thread()
        with self._lock:
            if self._refresh_retry is not None:
                self._refresh_retry.cancel()
                self._refresh_retry = None
            workers = list(self._workers.values())
            self._workers.clear()
            retiring = list(self._retiring_workers)
            self._retiring_workers.clear()
            consumers = list(self._message_consumers.values())
            for stop, _thread, _fingerprint in workers:
                stop.set()
            for consumer in consumers:
                self._stop_consumer_process(consumer)
        threads = [
            thread
            for thread in (
                *(thread for _stop, thread, _fingerprint in workers),
                *retiring,
            )
            if thread is not None and thread is not current_thread
        ]
        for thread in threads:
            thread.join(timeout=3)
        self._delivery_worker.close(timeout=3)


__all__ = ["LarkGoalTopicRuntimeService"]
