"""Bind an Agent-selected Lark inbox item to the periodic-report action via TypeScript `@loopx/lark`."""

from __future__ import annotations

from collections.abc import Mapping
from importlib import import_module
from pathlib import Path
from typing import Any, cast

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "registered_agent_ids_for_goal": ("loopx.agent_registry", "registered_agent_ids_for_goal"),
    "REQUEST_BIND_PORT": ("loopx.capabilities.periodic_report.request_action", "REQUEST_BIND_PORT"),
    "REQUEST_SETTLE_PORT": ("loopx.capabilities.periodic_report.request_action", "REQUEST_SETTLE_PORT"),
    "SOURCE_SETTLEMENT_RECEIPT_SCHEMA": (
        "loopx.capabilities.periodic_report.request_action",
        "SOURCE_SETTLEMENT_RECEIPT_SCHEMA",
    ),
    "SOURCE_SETTLEMENT_TERMINAL_STATUS": (
        "loopx.capabilities.periodic_report.request_action",
        "SOURCE_SETTLEMENT_TERMINAL_STATUS",
    ),
    "resolve_goal_project_route": ("loopx.control_plane.runtime.goal_project_route", "resolve_goal_project_route"),
    "TsExtensionInvocationError": ("loopx.extensions.ts_runtime", "TsExtensionInvocationError"),
    "invoke_ts_module_export": ("loopx.extensions.ts_runtime", "invoke_ts_module_export"),
    "load_lark_event_collector_config": ("loopx.extensions.lark.event_collector", "load_lark_event_collector_config"),
    "MESSAGE_ID_PATTERN": ("loopx.extensions.lark.event_inbox", "MESSAGE_ID_PATTERN"),
    "_event_from_file": ("loopx.extensions.lark.event_inbox", "_event_from_file"),
    "_load_processed": ("loopx.extensions.lark.event_inbox", "_load_processed"),
    "acknowledge_lark_event_inbox": ("loopx.extensions.lark.event_inbox", "acknowledge_lark_event_inbox"),
    "load_lark_event_inbox_config": ("loopx.extensions.lark.event_inbox", "load_lark_event_inbox_config"),
    "binding_for_goal": ("loopx.extensions.lark.goal_channel_contracts", "binding_for_goal"),
    "bindings_for_goal": ("loopx.extensions.lark.goal_channel_contracts", "bindings_for_goal"),
    "default_goal_channel_binding_path": (
        "loopx.extensions.lark.goal_channel_contracts",
        "default_goal_channel_binding_path",
    ),
    "read_goal_channel_binding": ("loopx.extensions.lark.goal_channel_contracts", "read_goal_channel_binding"),
    "default_goal_channel_target_path": (
        "loopx.extensions.lark.goal_channel_targets",
        "default_goal_channel_target_path",
    ),
    "goal_channel_target_for_name": ("loopx.extensions.lark.goal_channel_targets", "goal_channel_target_for_name"),
    "read_goal_channel_targets": ("loopx.extensions.lark.goal_channel_targets", "read_goal_channel_targets"),
    "lark_inbox_config_kind": ("loopx.extensions.lark.routed_inbox", "lark_inbox_config_kind"),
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

_TS_PERIODIC_REPORT_MODULE = "packages/loopx-lark/src/periodic-report-source.ts"
LARK_REQUEST_ADAPTER_ID = "lark-periodic-report-source"


def _call_ts_periodic_report(payload: Mapping[str, Any]) -> Any:
    ts_err = _resolve("TsExtensionInvocationError")
    try:
        return _resolve("invoke_ts_module_export")(
            _TS_PERIODIC_REPORT_MODULE, "periodicReportSourceRpcDispatch", dict(payload)
        )
    except ts_err as exc:
        if exc.error_type in {"ValueError", "TypeError"}:
            raise ValueError(exc.error_message) from None
        raise


def _terminal_settlement_failure(failure_code: str) -> dict[str, Any]:
    return {
        "ok": False,
        "schema_version": _resolve("SOURCE_SETTLEMENT_RECEIPT_SCHEMA"),
        "status": _resolve("SOURCE_SETTLEMENT_TERMINAL_STATUS"),
        "failure_code": failure_code,
        "write_performed": False,
        "raw_content_returned": False,
        "external_writes_performed": False,
    }


def _observed_at(value: object) -> str:
    return cast(str, _call_ts_periodic_report({"op": "observed_at", "value": value}))


def _sanitize_event_for_ts(event: Mapping[str, Any]) -> dict[str, Any]:
    # Only the fields that participate in source binding cross the host boundary.
    return {key: event.get(key) for key in (
        "message_id", "create_time", "sender_type", "addressed_to_bot",
        "addressing_source", "provider_mention_count", "target_mention_count", "reply_to_bot",
    )}


def _goal_agent_inbox_config(goal: Mapping[str, Any], agent_id: str) -> str:
    control_plane = goal.get("control_plane") if isinstance(goal.get("control_plane"), Mapping) else {}
    inboxes = control_plane.get("lark_event_inboxes") if isinstance(control_plane.get("lark_event_inboxes"), Mapping) else {}
    inbox = inboxes.get(agent_id)
    if not isinstance(inbox, Mapping) or inbox.get("enabled") is not True:
        raise ValueError("Agent-scoped Lark inbox is not enabled")
    config_ref = str(inbox.get("config_path") or "").strip()
    if not config_ref:
        raise ValueError("Agent-scoped Lark inbox config is missing")
    return config_ref


def _resolved_request_context(
    *, registry_path: Path, runtime_root: Path, goal_id: str, agent_id: str
) -> dict[str, Any]:
    goal, project, route = _resolve("resolve_goal_project_route")(registry_path=registry_path, goal_id=goal_id)
    if agent_id not in _resolve("registered_agent_ids_for_goal")(goal):
        raise ValueError("periodic-report request Agent is not registered")
    config_ref = _goal_agent_inbox_config(goal, agent_id)
    source_registry = Path(str(route["source_registry"])).expanduser().resolve()
    binding_payload = _resolve("read_goal_channel_binding")(_resolve("default_goal_channel_binding_path")(source_registry))
    matches = [
        b for b in _resolve("bindings_for_goal")(binding_payload, goal_id)
        if b.get("enabled") is True and str(b.get("agent_id") or "") == agent_id
    ]
    if len(matches) != 1:
        raise ValueError("periodic-report request requires one Agent Goal Channel binding")
    raw_binding = matches[0]
    routing = raw_binding.get("routing") if isinstance(raw_binding.get("routing"), Mapping) else {}
    if (
        raw_binding.get("provider") != "lark"
        or routing.get("ingress_mode") != "async_inbox"
        or str(routing.get("inbox_config_ref") or "") != config_ref
    ):
        raise ValueError("Agent Goal Channel inbox binding is inconsistent")

    target_ref = str(raw_binding.get("target_ref") or "").strip()
    target = _resolve("goal_channel_target_for_name")(
        _resolve("read_goal_channel_targets")(_resolve("default_goal_channel_target_path")(runtime_root)), target_ref
    )
    if target is None or target.get("enabled") is not True or target.get("provider") != "lark":
        raise ValueError("Agent Goal Channel Lark target is unavailable")
    binding = _resolve("binding_for_goal")(
        binding_payload, goal_id, provider_target=target, connection_id=str(raw_binding.get("connection_id") or "")
    )
    if binding is None:
        raise ValueError("Agent Goal Channel binding is incomplete")

    channel = binding.get("channel") if isinstance(binding.get("channel"), Mapping) else {}
    identity = binding.get("identity") if isinstance(binding.get("identity"), Mapping) else {}
    config_kind = _resolve("lark_inbox_config_kind")(project=project, config_path=config_ref)
    selected_route_key, selected_config_ref = "default", config_ref
    if config_kind == "collector":
        collector = _resolve("load_lark_event_collector_config")(project=project, config_path=config_ref)
        routes = [r for r in collector["routes"] if str(r.get("chat_id") or "") == str(channel.get("chat_id") or "")]
        if (
            collector.get("enabled") is not True
            or collector.get("identity") != "bot"
            or str(collector.get("profile") or "") != str(identity.get("sender_profile") or "")
            or len(routes) != 1
        ):
            raise ValueError("Agent inbox collector does not match its Goal Channel")
        selected_route_key = str(routes[0].get("route_key") or "")
        selected_config_ref = str(routes[0].get("event_inbox_config_ref") or "")
        config = dict(routes[0]["inbox"])
    else:
        config = _resolve("load_lark_event_inbox_config")(project=project, config_path=config_ref)
    reply = config.get("reply") if isinstance(config.get("reply"), Mapping) else {}
    if (
        config.get("enabled") is not True
        or identity.get("mode") != "project_bot"
        or identity.get("sender_identity") != "bot"
        or (
            config_kind == "inbox"
            and (
                reply.get("enabled") is not True
                or reply.get("sender_identity") != "bot"
                or str(reply.get("sender_profile") or "") != str(identity.get("sender_profile") or "")
                or str(reply.get("bot_display_name") or "") != str(identity.get("bot_display_name") or "")
                or str(reply.get("bot_app_id") or "") != str(identity.get("bot_app_id") or "")
                or str(reply.get("bot_open_id") or "") != str(identity.get("bot_open_id") or "")
                or str(reply.get("chat_id") or "") != str(channel.get("chat_id") or "")
            )
        )
    ):
        raise ValueError("Agent inbox identity does not match its Goal Channel")

    binding_revision = cast(
        str,
        _call_ts_periodic_report({
            "op": "digest",
            "value": {
                "goal_id": goal_id,
                "agent_id": agent_id,
                "connection_id": binding.get("connection_id"),
                "target_ref": target_ref,
                "config_ref": config_ref,
                "selected_route_key": selected_route_key,
                "selected_config_ref": selected_config_ref,
                "capture_scope": routing.get("capture_scope"),
                "chat_id": channel.get("chat_id"),
                "sender_profile": identity.get("sender_profile"),
                "bot_display_name": identity.get("bot_display_name"),
                "bot_app_id": identity.get("bot_app_id"),
                "bot_open_id": identity.get("bot_open_id"),
            },
        }),
    )
    return {
        "project": project,
        "selected_config_ref": selected_config_ref,
        "config": config,
        "binding_revision": binding_revision,
    }


def bind_lark_periodic_report_source(
    *, registry_path: Path, runtime_root: Path, goal_id: str, agent_id: str, source_ref: str
) -> dict[str, Any]:
    if not _resolve("MESSAGE_ID_PATTERN").fullmatch(source_ref):
        raise ValueError("Lark periodic-report source reference is invalid")
    context = _resolved_request_context(
        registry_path=registry_path, runtime_root=runtime_root, goal_id=goal_id, agent_id=agent_id
    )
    inbox = context["config"]["inbox_path"]
    if source_ref in _resolve("_load_processed")(inbox / "processed.json"):
        raise ValueError("Lark periodic-report source is already settled")
    event = _resolve("_event_from_file")(inbox / f"{source_ref}.json")
    if not isinstance(event, Mapping) or event.get("message_id") != source_ref:
        raise ValueError("Lark periodic-report source is unavailable")
    return dict(
        _call_ts_periodic_report({
            "op": "source_receipt",
            "event": _sanitize_event_for_ts(event),
            "goalId": goal_id,
            "agentId": agent_id,
            "bindingRevision": str(context["binding_revision"]),
        })
    )


def settle_lark_periodic_report_source(
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str,
    agent_id: str,
    source_receipt: Mapping[str, Any],
    execute: bool,
) -> dict[str, Any]:
    try:
        context = _resolved_request_context(
            registry_path=registry_path, runtime_root=runtime_root, goal_id=goal_id, agent_id=agent_id
        )
    except ValueError:
        return _terminal_settlement_failure("source_binding_drift")
    source_ref = str(source_receipt.get("source_ref") or "")
    inbox = context["config"]["inbox_path"]
    raw_event = (
        _resolve("_event_from_file")(inbox / f"{source_ref}.json")
        if _resolve("MESSAGE_ID_PATTERN").fullmatch(source_ref)
        else None
    )
    precheck = _call_ts_periodic_report({
        "op": "settlement_precheck",
        "goalId": goal_id,
        "agentId": agent_id,
        "bindingRevision": str(context["binding_revision"]),
        "sourceReceipt": dict(source_receipt),
        "event": _sanitize_event_for_ts(raw_event) if isinstance(raw_event, Mapping) else None,
    })
    if not precheck.get("ok"):
        return dict(precheck["failure"])
    receipt = _resolve("acknowledge_lark_event_inbox")(
        project=context["project"],
        config_path=context["selected_config_ref"],
        message_ids=[source_ref],
        execute=execute,
    )
    settled = execute and (int(receipt.get("new_count") or 0) == 1 or int(receipt.get("already_acknowledged_count") or 0) == 1)
    return {
        "ok": receipt.get("ok") is True,
        "schema_version": _resolve("SOURCE_SETTLEMENT_RECEIPT_SCHEMA"),
        "status": "settled" if settled else "preview" if not execute else "failed",
        "write_performed": receipt.get("write_performed") is True,
        "raw_content_returned": False,
        "external_writes_performed": False,
    }


def build_lark_periodic_report_hook_adapter(context: Mapping[str, Any]) -> dict[str, Any]:
    _call_ts_periodic_report({
        "op": "validate_hook_context",
        "context": {
            str(k): (
                {
                    str(ak): list(av) if isinstance(av, (set, frozenset, tuple)) else str(av) if isinstance(av, Path) else av
                    for ak, av in v.items()
                }
                if isinstance(v, Mapping)
                else str(v)
                if isinstance(v, Path)
                else v
            )
            for k, v in context.items()
        },
    })
    return {
        _resolve("REQUEST_BIND_PORT"): bind_lark_periodic_report_source,
        _resolve("REQUEST_SETTLE_PORT"): settle_lark_periodic_report_source,
    }


__all__ = [
    "LARK_REQUEST_ADAPTER_ID",
    "bind_lark_periodic_report_source",
    "build_lark_periodic_report_hook_adapter",
    "settle_lark_periodic_report_source",
]
