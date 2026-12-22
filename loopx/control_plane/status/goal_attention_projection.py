"""Goal attention routing projections inside the `status` bounded context."""

from __future__ import annotations

from importlib import import_module
from typing import Any, Literal, get_args

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "DEFAULT_OPERATOR_GATE": ("loopx.operator_gate", "DEFAULT_OPERATOR_GATE"),
    "default_operator_question": ("loopx.operator_gate", "default_operator_question"),
    "normalize_operator_question": ("loopx.operator_gate", "normalize_operator_question"),
    "_run_has_external_evidence_watch_signal": (
        "loopx.control_plane.handoff.handoff_runs",
        "run_has_external_evidence_watch_signal",
    ),
    "public_safe_compact_text": ("loopx.control_plane.runtime.public_safety", "public_safe_compact_text"),
    "compact_session_runtime_projection_from_run": (
        "loopx.control_plane.runtime.session_runtime",
        "compact_session_runtime_projection_from_run",
    ),
    "_legacy_runtime_goal_attention": (
        "loopx.control_plane.runtime.session_runtime",
        "legacy_runtime_goal_attention",
    ),
    "BLOCKING_CLASSIFICATIONS": (
        "loopx.control_plane.runtime.status_classifications",
        "BLOCKING_CLASSIFICATIONS",
    ),
    "CODEX_READY_CLASSIFICATIONS": (
        "loopx.control_plane.runtime.status_classifications",
        "CODEX_READY_CLASSIFICATIONS",
    ),
    "USER_OR_CONTROLLER_CLASSIFICATIONS": (
        "loopx.control_plane.runtime.status_classifications",
        "USER_OR_CONTROLLER_CLASSIFICATIONS",
    ),
    "_attention_item": ("loopx.control_plane.work_items.attention_item", "attention_item"),
    "_goal_attention": ("loopx.control_plane.work_items.attention_routing", "goal_attention"),
    "CONNECTED_ADAPTER_STATUSES": (
        "loopx.control_plane.status.adapter_status_vocabulary",
        "CONNECTED_ADAPTER_STATUSES",
    ),
    "CONNECTED_DELIVERY_ADAPTER_STATUSES": (
        "loopx.control_plane.status.adapter_status_vocabulary",
        "CONNECTED_DELIVERY_ADAPTER_STATUSES",
    ),
    "compact_dreaming_lane_badge": (
        "loopx.control_plane.status.dreaming_projection",
        "compact_dreaming_lane_badge",
    ),
    "dreaming_attention_fields": (
        "loopx.control_plane.status.dreaming_projection",
        "dreaming_attention_fields",
    ),
    "goal_lifecycle_fields": (
        "loopx.control_plane.status.lifecycle_projection",
        "goal_lifecycle_fields",
    ),
    "operator_gate_attention_fields": (
        "loopx.control_plane.status.lifecycle_projection",
        "operator_gate_attention_fields",
    ),
    "readiness_attention_fields": (
        "loopx.control_plane.status.lifecycle_projection",
        "readiness_attention_fields",
    ),
    "MONITOR_SIGNAL_WAITING_ON": (
        "loopx.control_plane.status.monitor_display_projection",
        "MONITOR_SIGNAL_WAITING_ON",
    ),
    "build_project_asset": (
        "loopx.control_plane.status.monitor_display_projection",
        "build_project_asset",
    ),
    "latest_run": ("loopx.control_plane.status.run_projection", "latest_run"),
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


PLANNED_CONTROLLER_OPT_IN_RECOMMENDED_ACTION = (
    "先在 LoopX 完成 operator 判断；同意后项目 Agent 只执行 read-only map dry-run"
)
RegistryWaitingOnOverride = Literal[
    "user_or_controller",
    "controller",
    "codex",
    "external_evidence",
]
REGISTRY_WAITING_ON_OVERRIDES = set(get_args(RegistryWaitingOnOverride))
LEGACY_EXTERNAL_EVIDENCE_CLASSIFICATION_PREFIXES = (
    "await_",
    "external_evidence_observation_",
)


def attention_item(
    *,
    goal_id: str,
    status: str,
    waiting_on: str,
    severity: str,
    recommended_action: str,
    source: str,
    operator_question: str | None = None,
    agent_command: str | None = None,
    controller_stage: str | None = None,
    missing_gates: list[str] | None = None,
    next_handoff_condition: str | None = None,
    lifecycle_phase: str | None = None,
    lifecycle_flags: list[str] | None = None,
    user_todos: dict[str, Any] | None = None,
    agent_todos: dict[str, Any] | None = None,
    todo_state_file: str | None = None,
    dreaming_proposal: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return _resolve("_attention_item")(
        goal_id=goal_id,
        status=status,
        waiting_on=waiting_on,
        severity=severity,
        recommended_action=recommended_action,
        source=source,
        build_project_asset=_resolve("build_project_asset"),
        compact_dreaming_lane_badge=_resolve("compact_dreaming_lane_badge"),
        operator_question=operator_question,
        agent_command=agent_command,
        controller_stage=controller_stage,
        missing_gates=missing_gates,
        next_handoff_condition=next_handoff_condition,
        lifecycle_phase=lifecycle_phase,
        lifecycle_flags=lifecycle_flags,
        user_todos=user_todos,
        agent_todos=agent_todos,
        todo_state_file=todo_state_file,
        dreaming_proposal=dreaming_proposal,
    )


def run_has_external_evidence_watch_signal(run: dict[str, Any]) -> bool:
    return _resolve("_run_has_external_evidence_watch_signal")(
        run,
        legacy_external_evidence_classification_prefixes=(
            LEGACY_EXTERNAL_EVIDENCE_CLASSIFICATION_PREFIXES
        ),
    )


def legacy_runtime_goal_attention(
    goal: dict[str, Any],
    current_run: dict[str, Any] | None,
    readiness_fields: dict[str, Any],
) -> dict[str, Any] | None:
    return _resolve("_legacy_runtime_goal_attention")(
        goal,
        current_run,
        readiness_fields,
        attention_item=attention_item,
        goal_lifecycle_fields=_resolve("goal_lifecycle_fields"),
        blocking_classifications=_resolve("BLOCKING_CLASSIFICATIONS"),
        user_or_controller_classifications=_resolve("USER_OR_CONTROLLER_CLASSIFICATIONS"),
        codex_ready_classifications=_resolve("CODEX_READY_CLASSIFICATIONS"),
    )


def goal_attention(goal: dict[str, Any]) -> dict[str, Any] | None:
    return _resolve("_goal_attention")(
        goal,
        latest_run=_resolve("latest_run"),
        readiness_attention_fields=_resolve("readiness_attention_fields"),
        operator_gate_attention_fields=_resolve("operator_gate_attention_fields"),
        dreaming_attention_fields=_resolve("dreaming_attention_fields"),
        goal_lifecycle_fields=_resolve("goal_lifecycle_fields"),
        legacy_runtime_goal_attention=legacy_runtime_goal_attention,
        compact_session_runtime_projection_from_run=_resolve("compact_session_runtime_projection_from_run"),
        public_safe_compact_text=_resolve("public_safe_compact_text"),
        attention_item=attention_item,
        run_has_external_evidence_watch_signal=run_has_external_evidence_watch_signal,
        default_operator_question=_resolve("default_operator_question"),
        normalize_operator_question=_resolve("normalize_operator_question"),
        monitor_signal_waiting_on=_resolve("MONITOR_SIGNAL_WAITING_ON"),
        default_operator_gate=_resolve("DEFAULT_OPERATOR_GATE"),
        planned_controller_opt_in_recommended_action=PLANNED_CONTROLLER_OPT_IN_RECOMMENDED_ACTION,
        connected_adapter_statuses=_resolve("CONNECTED_ADAPTER_STATUSES"),
        connected_delivery_adapter_statuses=_resolve("CONNECTED_DELIVERY_ADAPTER_STATUSES"),
        registry_waiting_on_overrides=REGISTRY_WAITING_ON_OVERRIDES,
        blocking_classifications=_resolve("BLOCKING_CLASSIFICATIONS"),
        user_or_controller_classifications=_resolve("USER_OR_CONTROLLER_CLASSIFICATIONS"),
        codex_ready_classifications=_resolve("CODEX_READY_CLASSIFICATIONS"),
    )
