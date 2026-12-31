from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, ExitStack, contextmanager, nullcontext
from dataclasses import dataclass, field, replace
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
    CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS,
    EffectRuntimeRemoteError,
    EffectRuntimeStartupError,
    effect_runtime_request_scope,
    effect_runtime_result,
)
from ..projects.registry_codec import (
    SOURCE_SESSION_PROFILE_ID,
    load_project_registry,
    host_registry_snapshot,
)
from ..effect_program import TurnProviderStepKind
from ..runtime.startup_timing import observe_turn_event, slow_startup
from ..todos.contract import normalize_todo_claimed_by
from .activation import goal_activation_state, goal_authority_generation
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

    # The global mirror contains only derived catalog statistics. Its source
    # is independently pinned and checked first, including all actual entries.
    if goal.get("source_registry") and "authority_source_count" in goal and "authority_sources" not in goal:
        summary = goal.get("authority_registry")
        if isinstance(summary, dict):
            authority.pop("authority_source_count")
            authority["authority_registry"] = {k: v for k, v in summary.items() if k not in {
                "declared", "read_status", "project_material_count", "topic_authority_count",
            }}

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


def _appended_materials(
    before: Mapping[str, Any], after: Mapping[str, Any],
) -> list[dict[str, Any]] | None:
    """Recognize only a lossless append via the registry's own writer.

    No raw references leave this adapter. A replacement, changed topic or
    declared direction dependency cannot be proved independent here.
    """
    from ...authority import (
        AUTHORITY_SOURCE_BOUNDARIES, AUTHORITY_SOURCE_ID_RE, AUTHORITY_SOURCE_REGISTRATION_VERSION,
        _apply_authority_entry, authority_registry_project_material_stats, normalize_project_materials,
    )

    prior, current = before.get("authority_sources", []), after.get("authority_sources")
    old = before.get("authority_registry", {})
    new = after.get("authority_registry")
    if not (isinstance(prior, list) and isinstance(current, list) and len(current) > len(prior)
            and isinstance(old, dict) and isinstance(new, dict)
            and "goal_direction_requirements" not in new and "goal_direction_requirements" not in old):
        return None
    topics = new.get("topic_authority", {})
    existing = old.get("topic_authority", {})
    materials = old.get("project_materials", {})
    if not isinstance(existing, dict) or not isinstance(topics, dict) or not isinstance(materials, dict):
        return None
    if normalize_project_materials(materials) != materials or current[:len(prior)] != prior:
        return None
    expected = {k: v for k, v in after.items() if k not in {"authority_sources", "authority_registry"}}
    expected.update(before)
    additions = current[len(prior):]
    for entry in additions:
        if not isinstance(entry, dict) or entry.get("schema_version") != AUTHORITY_SOURCE_REGISTRATION_VERSION:
            return None
        key = entry.get("id")
        if (not isinstance(key, str) or not AUTHORITY_SOURCE_ID_RE.fullmatch(key) or key in materials
                or not isinstance(entry.get("role"), str) or not entry["role"].strip()
                or not isinstance(entry.get("boundary"), str) or entry["boundary"] not in AUTHORITY_SOURCE_BOUNDARIES):
            return None
        _apply_authority_entry(
            {"goals": [expected]}, goal_id=str(after["id"]), entry=entry,
            registered_at=str(entry.get("registered_at")),
            imported_topics={k: key for k, v in topics.items() if v == key and k not in existing},
        )

    if configuration_payload_revision(expected) != configuration_payload_revision(after):
        return None
    return [{
        **{k: row.get(k) for k in ("source_kind", "owner_status", "gate_status", "freshness")},
        "current_authority": bool(authority_registry_project_material_stats([row])["project_material_current_authority_count"]),
    } for row in additions]


def _legacy_goal_authority(
    registry: Mapping[str, Any], goal_id: str, agent_id: str | None,
    *, planned: Mapping[str, Any] | None = None, continuation: bool = False,
) -> dict[str, Any]:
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
        work = dict(goal)
        if continuation:
            from .activation import goal_owner_resume_id

            # Generation, lifetime provenance, and the one allowed stop are
            # checked at publication. Preserve the owner resume marker across that stop.
            work.pop("activation", None)
            work.pop("activation_state", None)
            work.pop("provenance", None)
        work = _legacy_running_authority(work, agent_id)
        epoch = registry.get("goal_agent_generations", {}).get(goal_id, {}).get(agent_id, 0)
        if epoch:
            work["agent_generation"] = epoch
        running_authority = {
            "registry": {k: v for k, v in registry.items() if k not in {
                "goals", "updated_at", "goal_authority_generations", "goal_agent_generations",
            }},
            "generation": None if continuation else goal_authority_generation(registry, goal_id),
            **({"owner_resume_id": goal_owner_resume_id(goal)} if continuation else {}),
            "work": work,
        }
    except (TypeError, ValueError):
        return {"kind": "unavailable"}
    facts = {
        "kind": "present", "goal_id": goal_id, "activation_state": activation,
        "registration_status": goal.get("status", "active"),
        "running_authority_sha256": configuration_payload_revision(running_authority).removeprefix("sha256:"),
    }
    if not agent_id:
        return facts
    # Retain the planned catalog locally. Neither its contents nor its paths
    # belong in the runtime RPC, logs or the durable journal.
    if planned is None:
        facts["member_generation"] = epoch
        facts["catalog"] = {k: goal[k] for k in ("authority_registry", "authority_sources") if k in goal}
    elif facts["running_authority_sha256"] != planned.get("running_authority_sha256") and "catalog" in planned:
        prior = planned["catalog"]
        additions = _appended_materials(prior, goal)
        if additions:
            # Recompute only on drift. Every other fact, including concurrent
            # grant, workspace or generation changes, must still compare equal.
            for key in ("authority_registry", "authority_sources"):
                work["goal"].pop(key, None)
            work["goal"].update(prior)
            facts["before_append_sha256"] = configuration_payload_revision(running_authority).removeprefix("sha256:")
            facts["added_materials"] = additions
    return facts


def _continuation_revision(registry: Mapping[str, Any], goal_id: str, agent_id: str | None) -> str | None:
    authority = _legacy_goal_authority(registry, goal_id, agent_id, continuation=True)
    return authority.get("running_authority_sha256")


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
    legacy_authority: Mapping[str, Any] = field(default_factory=dict, repr=False)
    agent_id: str | None = None
    legacy_generation: int = 0
    continuation_revision: str | None = None

    def _admitted_generations(self) -> tuple[int, int]:
        # Missing capture and a captured zero must never be interchangeable.
        if self.legacy_authority.get("kind") != "present":
            raise FirstPartyHostRuntimeRejected("goal_authority_unavailable")
        member = self.legacy_authority.get("member_generation") if self.agent_id else 0
        if type(member) is not int or member < 0:
            raise FirstPartyHostRuntimeRejected("goal_authority_unavailable")
        return self.legacy_generation, member

    def require_publication_generation(
        self, registry: Mapping[str, Any], generation: int, *, stopped: bool,
    ) -> None:
        admitted, member = self._admitted_generations()
        current = registry.get("goal_agent_generations", {}).get(self.goal_id, {}).get(self.agent_id, 0)
        # A single stop preserves this admitted step but never a removed member.
        if (generation, current) != (admitted + int(stopped), member):
            raise FirstPartyHostRuntimeRejected("stale_goal_authority")

    @property
    def turn_generation(self) -> str:
        # A mirror and a direct request for the same source share a fence.
        owner = self.legacy_source_admission or self
        generation, member = owner._admitted_generations()
        return configuration_payload_revision({
            "source": str(owner.registry_path), "goal_id": owner.goal_id,
            "generation": generation,
            # Preserve existing journal keys until the first removal.
            **({"member": owner.agent_id, "member_generation": member} if member else {}),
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
                observe_turn_event("stale_goal_authority")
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
        standalone_spend: bool = False,
    ) -> FirstPartyHostGoalAdmission:
        requested_registry = registry_path.expanduser().resolve()
        require_goal_id(goal_id)
        agent_id = normalize_todo_claimed_by(agent_id)
        admission = cls(requested_registry, goal_id, planned_goal_ref, planned_goal_ref is not None, agent_id=agent_id)
        if admission.source_profile or not requested_registry.is_file():
            return admission
        if not capture_launch_authority:
            profile = load_project_registry(requested_registry).get("profile_id")
            return replace(admission, source_profile=profile == SOURCE_SESSION_PROFILE_ID)

        def capture(path: Path, operation: str) -> tuple[FirstPartyHostGoalAdmission, Path | None]:
            with _local_host_access(path), host_registry_snapshot(path, operation=operation) as (registry, witness):
                if registry.get("profile_id") == SOURCE_SESSION_PROFILE_ID:
                    return replace(admission, registry_path=path, source_profile=True), None
                return replace(
                    admission, registry_path=path, legacy_registry_witness=witness,
                    legacy_generation=goal_authority_generation(registry, goal_id),
                    legacy_authority=_legacy_goal_authority(registry, goal_id, agent_id),
                    continuation_revision=(
                        _continuation_revision(registry, goal_id, agent_id) if standalone_spend else None
                    ),
                ), _legacy_source_registry(registry, goal_id, path)

        primary, source = capture(requested_registry, "first_party_host_launch_capture")
        # The spend route already resolved the ledger's policy. A distinct
        # recovery ledger must not silently switch back to the source.
        if source is None or standalone_spend:
            return primary
        # Release the mirror before reading its source. Chains, cycles and
        # cross-profile routes must never enter nested lifetime locks.
        try:
            owner, nested = capture(source, "first_party_host_launch_source_capture")
        except (OSError, TypeError, ValueError) as exc:
            raise FirstPartyHostRuntimeRejected("goal_authority_unavailable") from exc
        if nested is not None or owner.source_profile:
            raise FirstPartyHostRuntimeRejected("goal_authority_unavailable")
        return replace(primary, legacy_source_admission=owner)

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
                    "planned_running_authority_sha256": self.legacy_authority.get("running_authority_sha256")}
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
            observe_turn_event(decision.get("code"))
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

    def require_continuation_snapshot(self, registry: Mapping[str, Any]) -> None:
        if not self.continuation_revision or self.continuation_revision != _continuation_revision(
            registry, self.goal_id, self.agent_id,
        ):
            raise FirstPartyHostRuntimeRejected("stale_goal_authority")

    def require_running_snapshot(self, registry: Mapping[str, Any]) -> None:
        """Use the registry snapshot read inside a legacy publication barrier."""
        authority = _legacy_goal_authority(registry, self.goal_id, self.agent_id, planned=self.legacy_authority)
        self._decision("require_current", legacy_authority=authority)

    def require_running(self, *, operation: str) -> None:
        with self.running_lifetime(operation=operation):
            pass

    @contextmanager
    def _legacy_lifetime(self, *, operation: str, launch: bool) -> Iterator[None]:
        source = self.legacy_source_admission
        owners = (source, self) if source is not None else (self,)
        with ExitStack() as scope:
            with slow_startup("host_queue"):
                scope.enter_context(_local_host_access(*(owner.registry_path for owner in owners)))
            # Activation writes source then global projection. Check both in
            # that same order, retaining the source lock through dispatch.
            for owner in owners:
                owner._check_legacy_registry(scope, operation=operation, launch=launch)
            with slow_startup("host_dispatch") if launch else nullcontext():
                yield

    def _check_legacy_registry(self, scope: ExitStack, *, operation: str, launch: bool) -> None:
        try:
            with slow_startup("registry_open"):
                registry, witness = scope.enter_context(host_registry_snapshot(self.registry_path, operation=operation))
        except (OSError, TypeError, ValueError) as exc:
            raise FirstPartyHostRuntimeRejected("goal_authority_unavailable") from exc
        if launch:
            authority = _legacy_goal_authority(registry, self.goal_id, self.agent_id, planned=self.legacy_authority)
            with slow_startup("launch_recheck"):
                self._decision(
                    "launch", legacy_authority=authority,
                    registry_witness=witness,
                    launch_decision=(self.launch_decision_reader(self.registry_path)
                        if self.launch_decision_reader is not None else None),
                )
        else:
            self.require_running_snapshot(registry)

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
            timeout_seconds=CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS,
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
