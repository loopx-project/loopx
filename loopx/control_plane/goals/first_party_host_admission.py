from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, ExitStack, contextmanager, nullcontext
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, TypeVar
from weakref import WeakValueDictionary

from ...agent_registry import agent_profile_for_goal, registered_agent_ids_for_goal
from ...configuration_transaction import configuration_payload_revision
from ...file_lock import (
    cross_runtime_lock_witness,
    exclusive_cross_runtime_file_lock,
)
from .. import compact_control_plane_policy
from ..agents.runtime_model import agent_runtime_model_for_goal
from ..agents.work_mode import agent_work_mode_for_goal
from ..coordination.shadow_management import runtime_artifact_lock_target
from ..effect_runtime import (
    CANONICAL_AUTHORITY_READ_TIMEOUT_SECONDS,
    EffectRuntimeRemoteError,
    EffectRuntimeStartupError,
    effect_runtime_request_scope,
    effect_runtime_result,
)
from ..projects.registry_codec import (
    SOURCE_SESSION_PROFILE_ID,
    load_project_registry,
    project_registry_transaction,
)
from ..effect_program import TurnProviderStepKind
from ..todos.contract import normalize_todo_claimed_by
from .activation import goal_activation_state, goal_authority_generation, goal_lifetime
from .source_session_registry_state import (
    exact_goal_ref,
    guard_path,
    require_goal_id,
)
from .source_session_turn_effects import (
    JournalPersist,
    SourceTurnEffect,
    SourceTurnEffectRejected,
    prepare_source_turn_effect,
    release_source_turn_effect,
    source_turn_effect_allows_absent_reexecute,
)


T = TypeVar("T")


class FirstPartyHostRuntimeRejected(RuntimeError):
    """Refusal to reuse Host state or accept a stale Host result."""

    def __init__(self, code: str) -> None:
        super().__init__(f"first-party Host runtime rejected: {code}")
        self.code = code


_HOST_LOCKS: WeakValueDictionary[tuple[int, Path], threading.Lock] = WeakValueDictionary()
_HOST_LOCKS_GUARD = threading.Lock()


@contextmanager
def _local_host_access(*registries: Path) -> Iterator[None]:
    """Queue sibling Host threads before competing for the registry writer lock.

    All local waits precede all file locks. They grant no authority and share
    no snapshots. Keep one bounded wait even for a source and its mirror.
    """
    deadline = time.monotonic() + CANONICAL_AUTHORITY_READ_TIMEOUT_SECONDS
    with ExitStack() as scope:
        for path in sorted(set(registries)):
            with _HOST_LOCKS_GUARD:
                lock = _HOST_LOCKS.setdefault((os.getpid(), path), threading.Lock())
            if not lock.acquire(timeout=max(0.0, deadline - time.monotonic())):
                raise FirstPartyHostRuntimeRejected("goal_authority_unavailable")
            scope.callback(lock.release)
        yield


@dataclass(frozen=True, slots=True)
class FirstPartyHostTurnEffectAdmission:
    goal_admission: FirstPartyHostGoalAdmission
    turn_key: str
    journal_path: Path

    def _effect(
        self,
        step_kind: TurnProviderStepKind,
        effect_ref: str,
    ) -> SourceTurnEffect:
        goal_ref = self.goal_admission.planned_goal_ref
        if not isinstance(goal_ref, Mapping):
            raise FirstPartyHostRuntimeRejected("goal_instance_id_missing")
        goal_id = goal_ref.get("goal_id")
        goal_instance_id = goal_ref.get("goal_instance_id")
        if not isinstance(goal_id, str) or not isinstance(goal_instance_id, str):
            raise FirstPartyHostRuntimeRejected("goal_instance_id_missing")
        return SourceTurnEffect(
            goal_ref=exact_goal_ref(goal_id, goal_instance_id),
            turn_key=self.turn_key,
            step_kind=step_kind,
            effect_ref=effect_ref,
            journal_path=self.journal_path,
        )

    @contextmanager
    def _runtime_artifact_lifetime(self, *, operation: str) -> Iterator[None]:
        path = self.journal_path.expanduser().resolve()
        turns_dir = path.parent
        goal_dir = turns_dir.parent
        goals_dir = goal_dir.parent
        if (
            turns_dir.name != "turns"
            or goal_dir.name != self.goal_admission.goal_id
            or goals_dir.name != "goals"
        ):
            raise FirstPartyHostRuntimeRejected("journal_path_mismatch")
        with exclusive_cross_runtime_file_lock(
            runtime_artifact_lock_target(
                goals_dir.parent,
                self.goal_admission.goal_id,
            ),
            operation=operation,
        ):
            yield

    def prepare(
        self,
        step_kind: TurnProviderStepKind,
        effect_ref: str,
        persist_journal: JournalPersist,
    ) -> None:
        try:
            with effect_runtime_request_scope():
                with self._runtime_artifact_lifetime(
                    operation="source_turn_effect_runtime_artifact_admit",
                ):
                    prepare_source_turn_effect(
                        registry_path=self.goal_admission.registry_path,
                        goal_id=self.goal_admission.goal_id,
                        effect=self._effect(step_kind, effect_ref),
                        source_admission=self.goal_admission.source_journal_admission_locked,
                        persist_journal=persist_journal,
                    )
        except SourceTurnEffectRejected as exc:
            raise FirstPartyHostRuntimeRejected(exc.code) from exc

    def hold(
        self,
        step_kind: TurnProviderStepKind,
        effect_ref: str,
        persist_journal: JournalPersist,
    ) -> None:
        self.prepare(step_kind, effect_ref, persist_journal)

    def release(
        self,
        step_kind: TurnProviderStepKind,
        effect_ref: str,
        persist_journal: JournalPersist,
    ) -> None:
        try:
            with effect_runtime_request_scope():
                with self._runtime_artifact_lifetime(
                    operation="source_turn_effect_runtime_artifact_release",
                ):
                    release_source_turn_effect(
                        registry_path=self.goal_admission.registry_path,
                        goal_id=self.goal_admission.goal_id,
                        effect=self._effect(step_kind, effect_ref),
                        source_admission=self.goal_admission.source_journal_admission_locked,
                        persist_journal=persist_journal,
                    )
        except SourceTurnEffectRejected as exc:
            raise FirstPartyHostRuntimeRejected(exc.code) from exc

    def allows_absent_reexecute(
        self,
        step_kind: TurnProviderStepKind,
        effect_ref: str,
    ) -> bool:
        try:
            return source_turn_effect_allows_absent_reexecute(
                registry_path=self.goal_admission.registry_path,
                goal_id=self.goal_admission.goal_id,
                effect=self._effect(step_kind, effect_ref),
            )
        except SourceTurnEffectRejected as exc:
            raise FirstPartyHostRuntimeRejected(exc.code) from exc


def source_goal_authority(registry_path: Path, goal_id: str) -> dict[str, Any]:
    if not registry_path.is_file():
        return {"kind": "unavailable", "reason": "registry_missing"}
    try:
        registry = load_project_registry(registry_path)
    except (OSError, TypeError, ValueError):
        return {"kind": "unavailable", "reason": "registry_unreadable"}
    if registry.get("profile_id") != SOURCE_SESSION_PROFILE_ID:
        return {"kind": "unavailable", "reason": "registry_unreadable"}
    goals = registry.get("goals")
    if not isinstance(goals, list) or any(
        not isinstance(item, Mapping) for item in goals
    ):
        return {"kind": "unavailable", "reason": "registry_unreadable"}
    matches = [
        item
        for item in goals
        if item.get("id") == goal_id and item.get("status") == "active"
    ]
    if len(matches) != 1:
        return {"kind": "absent"}
    goal = matches[0]
    try:
        activation_state = goal_activation_state(goal).value
    except ValueError:
        return {"kind": "unavailable", "reason": "goal_activation_unreadable"}
    goal_ref = {"goal_id": goal.get("id")}
    if "goal_instance_id" in goal:
        goal_ref["goal_instance_id"] = goal.get("goal_instance_id")
    return {
        "kind": "present",
        "goal_ref": goal_ref,
        "activation_state": activation_state,
    }


def capture_first_party_host_goal_ref(
    *,
    registry_path: Path,
    goal_id: str,
) -> dict[str, str] | None:
    """Capture the current exact GoalRef, or preserve a legacy registry."""

    requested_registry = registry_path.expanduser().resolve()
    require_goal_id(goal_id)
    if not requested_registry.is_file():
        return None
    registry = load_project_registry(requested_registry)
    if registry.get("profile_id") != SOURCE_SESSION_PROFILE_ID:
        return None
    with exclusive_cross_runtime_file_lock(
        guard_path(requested_registry, goal_id),
        operation="first_party_host_goal_capture",
    ):
        authority = source_goal_authority(requested_registry, goal_id)
        if authority.get("kind") != "present":
            raise FirstPartyHostRuntimeRejected(
                "goal_not_registered"
                if authority.get("kind") == "absent"
                else "goal_authority_unavailable"
            )
        goal_ref = authority.get("goal_ref")
        if (
            not isinstance(goal_ref, Mapping)
            or not isinstance(goal_ref.get("goal_id"), str)
            or not isinstance(goal_ref.get("goal_instance_id"), str)
        ):
            raise FirstPartyHostRuntimeRejected("goal_instance_id_missing")
        return exact_goal_ref(
            goal_ref["goal_id"],
            goal_ref["goal_instance_id"],
        )


def _legacy_running_authority(goal: dict[str, Any], agent_id: str | None) -> dict[str, Any]:
    # Display labels and mirror freshness carry no authority to run a tool.
    # Keep other legacy fields conservative until their runtime owners are typed.
    authority = {key: value for key, value in goal.items() if key not in {"title", "display_name", "synced_at"}}
    control_plane = authority.get("control_plane")
    if isinstance(control_plane, dict):
        core_policy = compact_control_plane_policy(control_plane)
        if core_policy:
            authority["control_plane"] = core_policy
        else:
            del authority["control_plane"]
    if agent_id is None:
        return authority

    # Project the admitted peer's membership and grants. Keep the canonical
    # coordination membership explicit so a legacy alias cannot mask revocation.
    authority.pop("registered_agents", None)
    authority.pop("agent_model", None)
    for section, agent_fields in (
        ("coordination", {"registered_agents", "agent_model", "agent_profiles",
                          "agent_work_modes", "todo_lifecycle_authority"}),
        ("spawn_policy", {"registered_agents"}),
    ):
        settings = authority.get(section)
        if isinstance(settings, Mapping):
            shared = {key: value for key, value in settings.items() if key not in agent_fields}
            if shared:
                authority[section] = shared
            else:
                authority.pop(section)

    coordination = goal.get("coordination")
    grants = coordination.get("todo_lifecycle_authority") if isinstance(coordination, Mapping) else None
    if isinstance(grants, list):
        grants = [grant for grant in grants if isinstance(grant, Mapping)
                  and normalize_todo_claimed_by(grant.get("agent_id")) == agent_id]
    return {
        "goal": authority,
        "agent_id": agent_id,
        "agent_model": agent_runtime_model_for_goal(goal).value,
        "coordination_registered": agent_id in registered_agent_ids_for_goal({"coordination": coordination}),
        "registered": agent_id in registered_agent_ids_for_goal(goal),
        "agent_profile": agent_profile_for_goal(goal, agent_id),
        "work_mode": agent_work_mode_for_goal(goal, agent_id),
        "todo_lifecycle_authority": grants or [],
    }


def _legacy_goal_authority(registry: Mapping[str, Any], goal_id: str, agent_id: str | None) -> dict[str, Any]:
    goals = registry.get("goals")
    if (registry.get("profile_id") == SOURCE_SESSION_PROFILE_ID or not isinstance(goals, list)
            or any(not isinstance(goal, Mapping) for goal in goals)):
        return {"kind": "unavailable"}
    matches = [goal for goal in goals if goal.get("id") == goal_id]
    if len(matches) != 1:
        return {"kind": "absent"}
    goal = matches[0]
    try:
        activation = goal_activation_state(goal).value
        # Routing and defaults apply to every Goal. A sibling's registration
        # and the timestamp of the last registry write do not.
        running_authority = {
            "registry": {k: v for k, v in registry.items() if k not in {
                "goals", "updated_at", "goal_authority_generations", "goal_lifetimes",
            }},
            "generation": goal_authority_generation(registry, goal_id),
            "work": _legacy_running_authority(dict(goal), agent_id),
        }
    except (TypeError, ValueError):
        return {"kind": "unavailable"}
    return {
        "kind": "present",
        "goal_id": goal_id,
        "activation_state": activation,
        "registration_status": goal.get("status", "active"),
        "running_authority_sha256": configuration_payload_revision(running_authority).removeprefix("sha256:"),
    }


def _legacy_source_registry(
    registry: Mapping[str, Any], goal_id: str, requested_registry: Path,
) -> Path | None:
    goals = registry.get("goals")
    if not isinstance(goals, list):
        return None
    matches = [goal for goal in goals if isinstance(goal, Mapping) and goal.get("id") == goal_id]
    if len(matches) != 1:
        return None
    source = matches[0].get("source_registry")
    if source is None or source == "":
        return None
    if not isinstance(source, str) or not source.strip():
        raise FirstPartyHostRuntimeRejected("goal_authority_unavailable")
    resolved = Path(source.strip()).expanduser().resolve()
    if resolved == requested_registry:
        raise FirstPartyHostRuntimeRejected("goal_authority_unavailable")
    return resolved


def legacy_lifetime_fields(registry_path: Path | None, goal_id: str) -> dict[str, str]:
    """Identify a legacy projection by the durable source, never a mirror path."""
    if registry_path is None or not registry_path.is_file():
        return {}
    path = registry_path.expanduser().resolve()
    payload = load_project_registry(path)
    source = _legacy_source_registry(payload, goal_id, path)
    if source is not None:
        path = source
        payload = load_project_registry(path)
    lifetime = goal_lifetime(payload, goal_id)
    if not lifetime:
        return {}
    return {"goal_lifetime_id": configuration_payload_revision({
        "source": str(path), "goal_id": goal_id, "lifetime": lifetime,
    })}


@dataclass(frozen=True, slots=True)
class FirstPartyHostGoalAdmission:
    """Keep exact Host-state I/O inside one source Goal lifetime guard."""

    registry_path: Path
    goal_id: str
    planned_goal_ref: object | None
    source_profile: bool
    legacy_registry_witness: Mapping[str, str] | None = None
    legacy_source_admission: FirstPartyHostGoalAdmission | None = None
    launch_decision_reader: Callable[[Path], Mapping[str, Any]] | None = None
    legacy_running_authority_sha256: str | None = None
    agent_id: str | None = None
    legacy_generation: int = 0

    @property
    def turn_generation(self) -> str:
        # A mirror and a direct request for the same source share a fence.
        owner = self.legacy_source_admission or self
        return configuration_payload_revision({
            "source": str(owner.registry_path), "goal_id": owner.goal_id,
            "generation": owner.legacy_generation,
        })

    def require_turn_recovery(self, journal: Mapping[str, Any]) -> None:
        """Revalidate under the source lock before any recovery mutation."""
        with self.launch_lifetime(operation="turn_recovery_lifetime"):
            recorded = journal.get("goal_authority_generation")
            if recorded is None and journal.get("status") == "committed":
                # Historical terminal readback has no new provider attempt.
                return
            expected = None if self.source_profile else self.turn_generation
            if recorded != expected:
                raise FirstPartyHostRuntimeRejected("stale_goal_authority")

    @classmethod
    def for_plan(
        cls,
        *,
        registry_path: Path,
        goal_id: str,
        planned_goal_ref: object | None,
        agent_id: str | None = None,
        capture_launch_authority: bool = True,
    ) -> FirstPartyHostGoalAdmission:
        requested_registry = registry_path.expanduser().resolve()
        require_goal_id(goal_id)
        agent_id = normalize_todo_claimed_by(agent_id)
        source_profile = planned_goal_ref is not None
        legacy_registry_witness = None
        legacy_source_admission = None
        legacy_running_authority_sha256 = None
        legacy_generation = 0
        if not source_profile and requested_registry.is_file():
            source_profile = (
                load_project_registry(requested_registry).get("profile_id")
                == SOURCE_SESSION_PROFILE_ID
            )
            if not source_profile and capture_launch_authority:
                with _local_host_access(requested_registry), project_registry_transaction(
                    requested_registry, operation="first_party_host_launch_capture",
                ) as transaction:
                    registry = transaction.payload_copy()
                    legacy_generation = goal_authority_generation(registry, goal_id)
                    legacy_registry_witness = transaction.source_read_witness()
                    legacy_running_authority_sha256 = _legacy_goal_authority(
                        registry, goal_id, agent_id,
                    ).get("running_authority_sha256")
                    source_registry = _legacy_source_registry(
                        registry, goal_id, requested_registry,
                    )
                if source_registry is not None:
                    try:
                        with _local_host_access(source_registry), project_registry_transaction(
                            source_registry, operation="first_party_host_launch_source_capture",
                        ) as transaction:
                            registry = transaction.payload_copy()
                            # The existing source route names its owning project,
                            # not another mirror. Reject cycles/chains before any
                            # nested lifetime lock, including a self reference.
                            if _legacy_source_registry(registry, goal_id, source_registry) is not None:
                                raise FirstPartyHostRuntimeRejected("goal_authority_unavailable")
                            legacy_source_admission = cls(
                                registry_path=source_registry, goal_id=goal_id,
                                planned_goal_ref=None, source_profile=False,
                                agent_id=agent_id,
                                legacy_registry_witness=transaction.source_read_witness(),
                                legacy_generation=goal_authority_generation(registry, goal_id),
                                legacy_running_authority_sha256=_legacy_goal_authority(
                                    registry, goal_id, agent_id,
                                ).get("running_authority_sha256"),
                            )
                    except (OSError, TypeError, ValueError) as exc:
                        raise FirstPartyHostRuntimeRejected("goal_authority_unavailable") from exc
        return cls(
            registry_path=requested_registry,
            goal_id=goal_id,
            planned_goal_ref=planned_goal_ref,
            source_profile=source_profile,
            agent_id=agent_id,
            legacy_generation=legacy_generation,
            legacy_registry_witness=legacy_registry_witness,
            legacy_source_admission=legacy_source_admission,
            legacy_running_authority_sha256=legacy_running_authority_sha256,
        )

    @classmethod
    def launch_scope_for_plan(
        cls, *, admission: FirstPartyHostGoalAdmission | None,
        registry_path: Path | None, goal_id: str, planned_goal_ref: object | None,
    ) -> Callable[[str], AbstractContextManager[None]]:
        """Capture once, then reuse the same admission at each native boundary.

        A provided Turn admission keeps its quota/health reader. Legacy callers
        capture their original registry witness here; callers without a registry
        retain their existing unmanaged transport without inventing authority.
        """
        if admission is None and registry_path is not None:
            admission = cls.for_plan(registry_path=registry_path, goal_id=goal_id,
                                     planned_goal_ref=planned_goal_ref)

        def scope(operation: str) -> AbstractContextManager[None]:
            return admission.launch_lifetime(operation=operation) if admission is not None else nullcontext()

        return scope

    @property
    def enabled(self) -> bool:
        return self.source_profile

    def with_launch_decision(
        self, reader: Callable[[Path], Mapping[str, Any]],
    ) -> FirstPartyHostGoalAdmission:
        """Bind a legacy Turn's existing read-only quota owner to launch.

        Source and mirror must each read their own current authority. The
        reader retains the original Turn/Todo/settlement identity; it cannot
        replace the plan or issue a receipt while checking it.
        """
        if self.source_profile:
            # The lifecycle-only profile has its existing exact lifetime seam;
            # runtime admission rejects it before business/Host execution.
            # Its quota reader takes index -> source locks and cannot be
            # nested inside that lifetime's source guard.
            return self
        return replace(
            self, launch_decision_reader=reader,
            legacy_source_admission=(self.legacy_source_admission.with_launch_decision(reader)
                if self.legacy_source_admission is not None else None),
        )

    def _decision(
        self,
        operation: str,
        *,
        host_state: Mapping[str, Any] | None = None,
        legacy_authority: Mapping[str, Any] | None = None,
        registry_witness: Mapping[str, str] | None = None,
        launch_decision: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        decision = effect_runtime_result(
            "goal.first_party_host_runtime.decide",
            {
                "profile_id": (
                    SOURCE_SESSION_PROFILE_ID if self.source_profile else None
                ),
                "operation": operation,
                "planned_goal_ref": self.planned_goal_ref,
                "authority": dict(legacy_authority) if legacy_authority is not None else source_goal_authority(
                    self.registry_path,
                    self.goal_id,
                ),
                **({"goal_id": self.goal_id,
                    "planned_running_authority_sha256": self.legacy_running_authority_sha256}
                   if legacy_authority is not None else {}),
                **({"host_state": host_state} if host_state is not None else {}),
                **({"launch_decision": dict(launch_decision)} if launch_decision is not None else {}),
                **({"registry_path": str(self.registry_path),
                    "planned_registry_witness": self.legacy_registry_witness,
                    "registry_witness": dict(registry_witness)} if registry_witness is not None else {}),
            },
        )
        if not isinstance(decision, dict):
            raise RuntimeError("first-party Host runtime decision must be an object")
        if decision.get("kind") == "reject":
            raise FirstPartyHostRuntimeRejected(str(decision.get("code") or "invalid"))
        return decision

    def select_state(
        self,
        *,
        read_state: Callable[[], T | None],
        goal_ref_of: Callable[[T], object],
        initialize_state: Callable[[dict[str, str]], T] | None = None,
        read_only: bool = False,
    ) -> T | None:
        """Inspect a current snapshot or select under the launch lifetime lock."""
        if read_only and initialize_state is not None:
            raise ValueError("read-only session inspection cannot initialize state")
        if not self.source_profile:
            state = read_state()
            return state
        lifetime = nullcontext() if read_only else exclusive_cross_runtime_file_lock(
            guard_path(self.registry_path, self.goal_id),
            operation="first_party_host_state_select",
        )
        with lifetime:
            state = read_state()
            host_state = (
                {"kind": "absent"}
                if state is None
                else {"kind": "present", "goal_ref": goal_ref_of(state)}
            )
            decision = self._decision("select_state", host_state=host_state)
            if decision.get("kind") == "start_new" and initialize_state is not None:
                goal_ref = decision.get("goal_ref")
                if not isinstance(goal_ref, dict):
                    raise RuntimeError(
                        "first-party Host start decision omitted goal_ref"
                    )
                return initialize_state(goal_ref)
            return state

    def require_current(self) -> None:
        if not self.source_profile:
            return
        with exclusive_cross_runtime_file_lock(
            guard_path(self.registry_path, self.goal_id),
            operation="first_party_host_current_check",
        ):
            self._decision("require_current")

    @contextmanager
    def current_lifetime(self, *, operation: str) -> Iterator[None]:
        """Keep a source-session side effect inside its planned Goal lifetime."""

        if not self.source_profile:
            yield
            return
        with exclusive_cross_runtime_file_lock(
            guard_path(self.registry_path, self.goal_id),
            operation=operation,
        ):
            self._decision("require_current")
            yield

    @contextmanager
    def launch_lifetime(self, *, operation: str) -> Iterator[None]:
        """Recheck the original launch authority under its existing writer lock.

        A Turn with a fresh Quota decision can validate its scoped authority
        across unrelated registry edits. Other legacy launches still require
        the original bytes. Hold only through dispatch.
        """
        if self.source_profile:
            with self.current_lifetime(operation=operation):
                yield
            return
        with self._legacy_lifetime(operation=operation, launch=True):
            yield

    @contextmanager
    def running_lifetime(self, *, operation: str) -> Iterator[None]:
        """Fence an already-dispatched Turn, including read-only result collection."""
        with ExitStack() as scope:
            try:
                scope.enter_context(
                    self.current_lifetime(operation=operation) if self.source_profile
                    else self._legacy_lifetime(operation=operation, launch=False)
                )
            except (EffectRuntimeRemoteError, EffectRuntimeStartupError, OSError) as exc:
                raise FirstPartyHostRuntimeRejected("goal_authority_unavailable") from exc
            yield

    def require_running(self, *, operation: str) -> None:
        with self.running_lifetime(operation=operation):
            pass

    @contextmanager
    def _legacy_lifetime(self, *, operation: str, launch: bool) -> Iterator[None]:
        source = self.legacy_source_admission
        owners = (source, self) if source is not None else (self,)
        with _local_host_access(*(owner.registry_path for owner in owners)), ExitStack() as scope:
            # Activation writes source then global projection. Check both in
            # that same order, retaining the source lock through dispatch.
            for owner in owners:
                owner._check_legacy_registry(scope, operation=operation, launch=launch)
            yield

    def _check_legacy_registry(self, scope: ExitStack, *, operation: str, launch: bool) -> None:
        try:
            transaction = scope.enter_context(project_registry_transaction(
                self.registry_path, operation=operation,
            ))
        except (OSError, TypeError, ValueError) as exc:
            raise FirstPartyHostRuntimeRejected("goal_authority_unavailable") from exc
        authority = _legacy_goal_authority(transaction.payload_copy(), self.goal_id, self.agent_id)
        if launch:
            self._decision(
                "launch", legacy_authority=authority,
                registry_witness=transaction.source_read_witness(),
                launch_decision=(self.launch_decision_reader(self.registry_path)
                    if self.launch_decision_reader is not None else None),
            )
        else:
            self._decision("require_current", legacy_authority=authority)

    @contextmanager
    def source_journal_admission(
        self,
        *,
        runtime_root: Path,
    ) -> Iterator[dict[str, Any] | None]:
        """Hand one journal mutation to the TS owner under the source guard."""

        if not self.source_profile:
            yield None
            return
        target = guard_path(self.registry_path, self.goal_id)
        with exclusive_cross_runtime_file_lock(
            runtime_artifact_lock_target(
                runtime_root.expanduser().resolve(),
                self.goal_id,
            ),
            operation="first_party_host_journal_runtime_artifact_guard",
        ):
            with exclusive_cross_runtime_file_lock(
                target,
                operation="first_party_host_journal_commit",
            ):
                yield self.source_journal_admission_locked()

    def source_journal_admission_locked(self) -> dict[str, Any]:
        """Build a TS handoff while the caller holds this Goal's source guard."""

        target = guard_path(self.registry_path, self.goal_id)
        return {
            "schema_version": "loopx_turn_journal_source_admission_v0",
            "profile_id": SOURCE_SESSION_PROFILE_ID,
            "registry_path": str(self.registry_path),
            "planned_goal_ref": self.planned_goal_ref,
            "authority": source_goal_authority(
                self.registry_path,
                self.goal_id,
            ),
            "lock": cross_runtime_lock_witness(target),
        }

    def turn_effect_admission(
        self,
        *,
        turn_key: str,
        journal_path: Path,
    ) -> FirstPartyHostTurnEffectAdmission | None:
        if not self.source_profile:
            return None
        return FirstPartyHostTurnEffectAdmission(self, turn_key, journal_path)

    def accept_result(self, commit_result: Callable[[], T]) -> T:
        if not self.source_profile:
            return commit_result()
        with exclusive_cross_runtime_file_lock(
            guard_path(self.registry_path, self.goal_id),
            operation="first_party_host_result_accept",
        ):
            decision = self._decision("accept_result")
            if decision.get("kind") != "accept_result":
                raise RuntimeError(
                    "first-party Host result decision did not accept a result"
                )
            return commit_result()
