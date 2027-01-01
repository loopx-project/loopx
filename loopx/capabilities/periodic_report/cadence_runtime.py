"""Calendar admission through the existing turn-start and intent surfaces."""
from __future__ import annotations

from datetime import datetime, timezone
from importlib import import_module
from pathlib import Path
import shlex
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ...control_plane.capability_hooks import TurnStartHookRegistration

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "registered_agent_ids_for_goal": ("loopx.agent_registry", "registered_agent_ids_for_goal"),
    "TURN_START_HOOK_RESULT_SCHEMA_VERSION": (
        "loopx.control_plane.capability_hooks",
        "TURN_START_HOOK_RESULT_SCHEMA_VERSION",
    ),
    "TurnStartHookRegistration": ("loopx.control_plane.capability_hooks", "TurnStartHookRegistration"),
    "load_registry": ("loopx.history", "load_registry"),
    "find_registry_goal": ("loopx.registry", "find_registry_goal"),
    "admit_cadence_window": ("loopx.capabilities.periodic_report.cadence_journal", "admit_cadence_window"),
    "read_cadence_journal": ("loopx.capabilities.periodic_report.cadence_journal", "read_cadence_journal"),
    "resolve_active_goal_periodic_report_subscription": (
        "loopx.capabilities.periodic_report.machine_defaults",
        "resolve_active_goal_periodic_report_subscription",
    ),
    "select_goal_periodic_report_executor": (
        "loopx.capabilities.periodic_report.machine_defaults",
        "select_goal_periodic_report_executor",
    ),
    "read_periodic_report_machine_defaults": (
        "loopx.capabilities.periodic_report.machine_store",
        "read_periodic_report_machine_defaults",
    ),
    "extend_cadence_turn_start_dispatch": (
        "loopx.capabilities.periodic_report.runtime_hooks",
        "extend_cadence_turn_start_dispatch",
    ),
    "periodic_report_cadence_hooks": (
        "loopx.capabilities.periodic_report.runtime_hooks",
        "periodic_report_cadence_hooks",
    ),
}


def _resolve(name: str) -> Any:
    if name in globals():
        return globals()[name]
    target = _LAZY_IMPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    return getattr(import_module(module_name), attr_name)


def __getattr__(name: str) -> Any:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))


def build_periodic_report_cadence_hooks(
    *, registry_path: Path, runtime_root: Path, goal_id: str, agent_id: str,
    goal: dict[str, Any] | None, subscription: dict[str, Any],
    now: datetime | None = None,
) -> tuple[TurnStartHookRegistration, ...]:
    # Prefer the frozen reporter for unfinished work. Registration reordering
    # must not make its recovery hook disappear or elect a second reporter.
    reporters = _resolve("registered_agent_ids_for_goal")(goal)
    if not reporters:
        return ()
    journal = _resolve("read_cadence_journal")(runtime_root=runtime_root, goal_id=goal_id)
    pending_reporter = (journal["window"]["agent_id"]
        if journal and journal["publication"] is None else reporters[0])
    election = _resolve("select_goal_periodic_report_executor")(
        reporting_agent_id=pending_reporter, eligible_agent_ids=reporters)
    if agent_id != election["selected_agent_id"]:
        return ()

    def produce():
        current_reporters = []

        def resolve_current_subscription():
            nonlocal current_reporters
            current_goal = _resolve("find_registry_goal")(_resolve("load_registry")(registry_path), goal_id)
            current_subscription = _resolve("resolve_active_goal_periodic_report_subscription")(
                current_goal, _resolve("read_periodic_report_machine_defaults")(runtime_root))
            if current_subscription is None:
                return None
            current_reporters = _resolve("registered_agent_ids_for_goal")(current_goal)
            if not current_reporters or agent_id not in current_reporters:
                return None
            current_journal = _resolve("read_cadence_journal")(runtime_root=runtime_root, goal_id=goal_id)
            reporter = (current_journal["window"]["agent_id"]
                if current_journal and current_journal["publication"] is None else current_reporters[0])
            selected = _resolve("select_goal_periodic_report_executor")(
                reporting_agent_id=reporter, eligible_agent_ids=current_reporters)
            if selected["selected_agent_id"] != agent_id:
                return None
            return current_subscription

        admission = _resolve("admit_cadence_window")(runtime_root=runtime_root, goal_id=goal_id,
            agent_id=agent_id, subscription=subscription, now=now or datetime.now(timezone.utc),
            subscription_resolver=resolve_current_subscription)
        window = admission["window"]
        error_code = (
            "cadence_pending_reporter_unavailable" if window and window["agent_id"] not in current_reporters
            else "cadence_pending_configuration_changed"
            if admission["status"] == "configuration_changed" else None
        )
        conflict = error_code is not None
        from .pending_intent import pending_periodic_report_intents
        actionable = bool(window) and not conflict and any(
            intent["source_receipt_id"] == window["window_id"]
            for intent in pending_periodic_report_intents(registry_path=registry_path,
                runtime_root=runtime_root, goal_id=goal_id, agent_id=agent_id)
        )
        return {
            "schema_version": _resolve("TURN_START_HOOK_RESULT_SCHEMA_VERSION"),
            "hook_id": "periodic_report.cadence", "capability_id": "periodic-report",
            "phase": "turn_start", "status": "unavailable" if conflict else "observed" if actionable else "empty",
            "observation_count": int(actionable),
            "agent_read_required": actionable,
            "external_reads_performed": False, "external_writes_performed": False,
            "local_private_state_mutated": admission["mutated"],
            "private_content_returned": False, "provider_payload_returned": False,
            "error_code": error_code,
        }

    return (_resolve("TurnStartHookRegistration")(
        hook_id="periodic_report.cadence", capability_id="periodic-report",
        requested_read_scope=("periodic_report_subscription", "periodic_report_publication_cursor"),
        requested_write_scope=("owner_private_inbox",), producer=produce,
        required_read={
            "kind": "capability_intent",
            "command": shlex.join(["loopx", "--registry", str(registry_path),
                "--runtime-root", str(runtime_root), "periodic-report", "consume-pending",
                "--goal-id", goal_id, "--agent-id", agent_id]),
            "reason": "Read the due report window and its editorial contract before generating the report.",
            "ordering": "before_work",
        },
    ),)
