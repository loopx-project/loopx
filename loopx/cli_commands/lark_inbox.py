from __future__ import annotations

import argparse
import json
import shlex
import sys
from collections.abc import Callable, Sequence
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..capabilities.issue_fix.provider_hooks import IssueFixReviewerProviderHooks

from ..control_plane.capability_hooks import (
    TURN_START_HOOK_RESULT_SCHEMA_VERSION,
    TurnStartHookRegistration,
    dispatch_turn_start_hooks,
)
from ..control_plane.runtime.goal_project_route import resolve_goal_project_route
from ..control_plane.runtime.startup_timing import turn_stage
from ..extensions.lark import (
    LARK_COLLECTOR_PERMISSION,
    LARK_EXTENSION_ID,
    LARK_INBOX_READ_PERMISSION,
    LARK_INBOX_WRITE_PERMISSION,
    LARK_REPLY_PERMISSION,
    LARK_REVIEWER_NOTIFICATION_PERMISSION,
    goal_inbox_config as _goal_inbox_config,
)
from ..file_lock import lock_timeout_error_fields
from .lark_inbox_registration import register_lark_inbox_commands as register_lark_inbox_commands


# Quota/Turn compose urgency from this module without selecting provider sync,
# outbound messages or collector execution. Even the urgency projector is
# inert until an enabled Goal inbox selects it. Preserve imported names and
# patch seams, resolving original owners only when their route is selected.
_LAZY_HOST_EXPORTS = {
    "inspect_lark_event_collector": "loopx.extensions.lark.event_collector",
    "install_lark_event_collector": "loopx.extensions.lark.event_collector",
    "plan_lark_event_collector": "loopx.extensions.lark.event_collector",
    "reconcile_lark_event_collector_route": "loopx.extensions.lark.event_collector_routes",
    "run_lark_event_collector": "loopx.extensions.lark.event_collector_runtime",
    "cli_inspect_joined_chat_speak_status": "loopx.extensions.lark.joined_chat_speak_policy",
    "cli_request_joined_chat_speak_grant": "loopx.extensions.lark.joined_chat_speak_policy",
    "cli_decide_joined_chat_speak_grant": "loopx.extensions.lark.joined_chat_speak_policy",
    "cli_register_agent_created_joined_chat": "loopx.extensions.lark.joined_chat_speak_policy",
    "cli_render_speak_grant_cards": "loopx.extensions.lark.joined_chat_speak_policy",
    "catch_up_lark_group_history": "loopx.extensions.lark.group_history",
    "complete_lark_event_inbox_reactions": "loopx.extensions.lark.inbox_reactions",
    "mark_lark_event_inbox_processing": "loopx.extensions.lark.inbox_reactions",
    "reply_lark_event_inbox": "loopx.extensions.lark.inbox_reply",
    "send_lark_inbox_message": "loopx.extensions.lark.inbox_reply",
    "sync_lark_turn_start_inbox": "loopx.extensions.lark.turn_start_sync",
    "acknowledge_lark_event_inbox": "loopx.extensions.lark.event_inbox",
    "inspect_lark_event_inbox": "loopx.extensions.lark.event_inbox",
    "lark_event_inbox_contains_text": "loopx.extensions.lark.event_inbox",
    "load_lark_event_inbox_config": "loopx.extensions.lark.event_inbox",
    "acknowledge_routed_lark_event_inbox": "loopx.extensions.lark.routed_inbox",
    "ingest_routed_lark_event_inbox": "loopx.extensions.lark.routed_inbox",
    "lark_inbox_config_kind": "loopx.extensions.lark.routed_inbox",
    "read_routed_material_review": "loopx.extensions.lark.routed_inbox",
    "verify_material_review_page": "loopx.extensions.lark.routed_inbox",
    "material_review_page": "loopx.extensions.lark.routed_inbox",
    "material_review_page_existing_receipts": "loopx.extensions.lark.routed_inbox",
    "inspect_routed_lark_event_inbox": "loopx.extensions.lark.routed_inbox",
    "project_routed_lark_event_inbox_urgency": "loopx.extensions.lark.routed_inbox",
    "resolve_routed_lark_inbox_config": "loopx.extensions.lark.routed_inbox",
    "resolve_routed_lark_inbox_route": "loopx.extensions.lark.routed_inbox",
    "settle_routed_lark_event_inbox_material_review": "loopx.extensions.lark.routed_inbox",
    "default_extension_state_file": "loopx.extensions.runtime",
    "resolve_extension_activation": "loopx.extensions.runtime",
}


def __getattr__(name: str) -> Any:
    module = _LAZY_HOST_EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_HOST_EXPORTS))


def _host_export(name: str) -> Callable[..., Any]:
    return getattr(sys.modules[__name__], name)


def _inbox_context_and_runtime(
    args: argparse.Namespace, registry_path: Path
) -> tuple[Path, str | None, str | None]:
    if getattr(args, "config", None):
        return (
            Path(getattr(args, "project", None) or ".").expanduser(),
            str(args.config),
            None,
        )
    if getattr(args, "goal_id", None):
        goal, project, route = resolve_goal_project_route(
            registry_path=registry_path,
            goal_id=str(args.goal_id),
            project_override=getattr(args, "project", None),
        )
        runtime_root = str(route.get("source_runtime_root") or "").strip() or None
        return (
            project,
            _goal_inbox_config(
                goal,
                agent_id=str(getattr(args, "agent_id", None) or "").strip() or None,
            ),
            runtime_root,
        )
    raise ValueError("lark inbox requires --config or --goal-id")


def _inbox_context(
    args: argparse.Namespace, registry_path: Path
) -> tuple[Path, str | None]:
    project, config_path, _ = _inbox_context_and_runtime(args, registry_path)
    return project, config_path


def resolve_goal_lark_inbox_scope(
    *,
    registry_path: Path,
    goal_id: str,
    agent_id: str | None = None,
) -> tuple[Path, str | None]:
    """Resolve the local-private Lark inbox config path for a registered Goal/Agent."""
    goal, project, _ = resolve_goal_project_route(
        registry_path=registry_path,
        goal_id=goal_id,
    )
    return project, _goal_inbox_config(goal, agent_id=agent_id)


def capture_material_review_work_lane(
    *, registry_path: Path, goal_id: str, agent_id: str, page_ref: str, limit: int = 20,
) -> dict[str, Any]:
    """Shared capture for `OPERATOR_INBOX_MATERIAL_REVIEW_DUE` across `loopx turn` and managed sessions."""
    if not page_ref:
        return {"error": "operator inbox material review turn is missing material_review_page_ref"}
    try:
        inbox_project, inbox_config = resolve_goal_lark_inbox_scope(
            registry_path=registry_path, goal_id=goal_id, agent_id=agent_id,
        )
        if not inbox_config:
            return {"error": "goal does not configure a Lark event inbox for material review verification"}
        limit = max(1, min(int(limit), 100))
        page = _host_export("material_review_page")(
            project=inbox_project, config_path=inbox_config, limit=limit, expected=page_ref,
        )
        if (not isinstance(page, dict) or page.get("material_review_page_ref") != page_ref
                or not isinstance(page.get("items"), list) or not 1 <= len(page["items"]) <= limit):
            return {"error": "the original inbox page is unavailable or changed"}
        existing = _host_export("material_review_page_existing_receipts")(
            project=inbox_project, config_path=inbox_config, page=page,
        )
    except (OSError, ValueError) as exc:
        return {"error": f"could not capture original material review page: {exc}"}
    unacked = [row for row in existing if isinstance(row, dict) and not row.get("acknowledged")]
    summary = ", ".join(f"{row['message_id']} ({row.get('receipt_kind') or 'verified'})" for row in unacked if row.get("message_id"))
    recovery_note = (
        f"\nRecovery check: prior verified event receipts already exist without ACK for [{summary}]. "
        "Verify and run `loopx lark-inbox ack` for those message_ids without re-sending duplicate replies."
        if summary else ""
    )
    return {
        "project": inbox_project, "config_path": inbox_config, "expected": page_ref,
        "page": page, "unacked": unacked, "recovery_note": recovery_note,
    }


def verify_material_review_work_lane(
    captured_page_state: object, expected_page_ref: str,
) -> dict[str, Any]:
    def fail(msg: str) -> dict[str, Any]:
        return {"status": "failed", "validator_kind": "work_lane", "recovery_kind": "repair_required", "summary": msg}

    if not isinstance(expected_page_ref, str) or not expected_page_ref:
        return fail("operator inbox material review plan is missing material_review_page_ref")
    if not isinstance(captured_page_state, dict):
        return fail("original material review page capture is missing")
    if captured_page_state.get("error"):
        return fail(str(captured_page_state["error"]))
    page = captured_page_state.get("page")
    items = page.get("items") if isinstance(page, dict) else None
    if (captured_page_state.get("expected") != expected_page_ref or not isinstance(items, list)
            or not 1 <= len(items) <= 100 or page.get("material_review_page_ref") != expected_page_ref
            or not captured_page_state.get("project") or not captured_page_state.get("config_path")):
        return fail("original material review page capture is missing or does not match the planned page")
    try:
        verification = _host_export("verify_material_review_page")(
            project=captured_page_state["project"], config_path=captured_page_state["config_path"],
            page=page, expected=expected_page_ref,
        )
    except (OSError, ValueError) as exc:
        return fail(f"operator inbox material review page verification failed: {exc}")
    if (not isinstance(verification, dict) or verification.get("material_review_page_ref") != expected_page_ref
            or verification.get("schema_version") != "lark_material_review_page_verification_v0"
            or verification.get("write_performed") is not False):
        return fail("the verifier did not confirm the original inbox page")
    settled, total = verification.get("settled_count"), verification.get("item_count")
    # Validate the extension response without coercing booleans or fractional counts into integers.
    if (type(settled) is not int or type(total) is not int or total != len(items) or not 0 <= settled <= total
            or verification.get("ok") is not (settled == total)):
        return fail("the inbox verification counts are inconsistent")
    if verification.get("ok") is True:
        return {"status": "passed", "validator_kind": "work_lane", "summary": f"operator inbox material review page verified ({settled}/{total} settled)"}
    return fail(f"operator inbox material review page unsettled ({settled}/{total} items have verified disposition/reply receipts and ACK)")


_DEFAULT_INBOX_CONTEXT = _inbox_context


def _read_stdin_events() -> list[object]:
    raw = sys.stdin.read()
    if not raw.strip():
        raise ValueError("lark inbox ingest requires JSON or NDJSON on stdin")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        payload = [json.loads(line) for line in raw.split("\n") if line.strip()]
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        return [payload]
    raise ValueError("lark inbox ingest input must be an event object or event array")


def _required_extension_permissions(command: str) -> tuple[str, ...]:
    if command in {"drain", "material-read", "material-verify"}:
        return (LARK_INBOX_READ_PERMISSION,)
    if command in {"ack", "material-review", "ingest"}:
        return (LARK_INBOX_WRITE_PERMISSION,)
    if command == "history-catch-up":
        return (LARK_COLLECTOR_PERMISSION, LARK_INBOX_WRITE_PERMISSION)
    if command in {"reply", "send", "processing", "reaction-complete"}:
        return (LARK_REPLY_PERMISSION,)
    return (LARK_COLLECTOR_PERMISSION,)


def _resolve_lark_activation(
    command: str,
    *,
    runtime_root_arg: str | None,
) -> dict[str, object]:
    return _host_export("resolve_extension_activation")(
        LARK_EXTENSION_ID,
        state_file=_host_export("default_extension_state_file")(runtime_root_arg),
        required_permissions=_required_extension_permissions(command),
    )


def build_lark_operator_inbox_urgency_projector(
    *,
    runtime_root_arg: str | Path | None,
    allowed_reply_routes: Sequence[str] | None = None,
    defer_material_review_preemption: bool = False,
) -> Callable[..., dict[str, object]]:
    """Compose activation proof with the extension-owned private config read."""

    scoped_kwargs: dict[str, object] = {}
    if allowed_reply_routes is not None:
        scoped_kwargs["allowed_reply_routes"] = tuple(allowed_reply_routes)
    if defer_material_review_preemption:
        scoped_kwargs["defer_material_review_preemption"] = True

    def project(*, project: str | Path, config_path: str | Path) -> dict[str, object]:
        _resolve_lark_activation(
            "drain",
            runtime_root_arg=(
                str(runtime_root_arg) if runtime_root_arg is not None else None
            ),
        )
        return _host_export("project_routed_lark_event_inbox_urgency")(
            project=project,
            config_path=config_path,
            **scoped_kwargs,
        )

    return project


def build_lark_turn_start_inbox_hook(
    *,
    project: str | Path,
    config_path: str | Path,
    runtime_root_arg: str | Path | None,
    required_read_command: str,
) -> TurnStartHookRegistration:
    """Compose the opt-in provider sync and local pending observation behind turn_start."""

    def produce() -> dict[str, object]:
        runtime_arg = str(runtime_root_arg) if runtime_root_arg is not None else None
        skip_remote_sync = False
        try:
            if (
                _host_export("lark_inbox_config_kind")(
                    project=project,
                    config_path=config_path,
                )
                == "inbox"
            ):
                inbox_config = _host_export("load_lark_event_inbox_config")(
                    project=project,
                    config_path=config_path,
                )
                if not inbox_config.get("topic_root_message_id"):
                    skip_remote_sync = True
        except (OSError, ValueError):
            skip_remote_sync = False
        if skip_remote_sync:
            result: dict[str, object] = {
                "status": "not_applicable",
                "observation_count": 0,
                "agent_read_required": False,
                "external_reads_performed": False,
                "external_writes_performed": False,
                "local_private_state_mutated": False,
                "error_code": None,
            }
        else:
            _resolve_lark_activation(
                "history-catch-up",
                runtime_root_arg=runtime_arg,
            )
            result = _host_export("sync_lark_turn_start_inbox")(
                project=project,
                config_path=config_path,
            )
        status = str(result.get("status") or "failed")
        error_code = result.get("error_code")
        observation_count = int(result.get("observation_count") or 0)
        agent_read_required = result.get("agent_read_required") is True
        if error_code in {
            "provider_contract_error",
            "inbox_readback_failed",
            "cursor_readback_failed",
        }:
            status = "failed"
        if status not in {
            "not_applicable",
            "observed",
            "empty",
            "partial",
            "unavailable",
            "failed",
        }:
            status = "failed"
            error_code = "provider_result_unmapped"
        # When provider turn-start sync is disabled, observed no newly fetched
        # rows, or was unavailable while local pending messages already exist
        # on disk (e.g. from a realtime collector or local ingest), observe
        # local pending inbox counts read-only so native Turns still receive
        # the Inbox drain read hook without hiding any sync error_code.
        if status in {"not_applicable", "empty", "unavailable"} and observation_count == 0:
            try:
                _resolve_lark_activation("drain", runtime_root_arg=runtime_arg)
                urgency = _host_export("project_routed_lark_event_inbox_urgency")(
                    project=project,
                    config_path=config_path,
                )
            except (OSError, ValueError):
                urgency = None
            if (
                isinstance(urgency, dict)
                and urgency.get("enabled") is True
                and int(urgency.get("pending_count") or 0) > 0
            ):
                status = "partial" if status == "unavailable" else "observed"
                observation_count = int(urgency["pending_count"])
                agent_read_required = True
                if status == "observed":
                    error_code = None
        elif status in {"observed", "partial"} and observation_count > 0:
            try:
                _resolve_lark_activation("drain", runtime_root_arg=runtime_arg)
                urgency = _host_export("project_routed_lark_event_inbox_urgency")(
                    project=project,
                    config_path=config_path,
                )
            except (OSError, ValueError):
                urgency = None
            if isinstance(urgency, dict) and urgency.get("enabled") is True:
                joined_pending = int(urgency.get("joined_pending_count") or 0)
                if joined_pending > 0:
                    observation_count += joined_pending
        observation_count = max(0, min(observation_count, 10_000))
        payload: dict[str, object] = {
            "schema_version": TURN_START_HOOK_RESULT_SCHEMA_VERSION,
            "hook_id": "lark.turn_start_inbox_sync",
            "capability_id": "lark-event-inbox",
            "phase": "turn_start",
            "status": status,
            "observation_count": observation_count,
            "agent_read_required": bool(
                agent_read_required and status in {"observed", "partial"}
            ),
            "external_reads_performed": (
                result.get("external_reads_performed") is True
            ),
            "external_writes_performed": result.get("external_writes_performed") is True,
            "local_private_state_mutated": result.get("local_private_state_mutated") is True,
            "private_content_returned": False,
            "provider_payload_returned": False,
            "error_code": error_code,
        }
        # Local pending rows can change the displayed status. Certify only
        # the original sync, including cursor advances without new messages.
        if (
            result.get("ok") is True
            and result.get("error_code") is None
            and result.get("local_private_state_mutated") is True
            and result.get("external_writes_performed") is False
            and (
                result.get("status") == "observed"
                or (
                    result.get("status") == "empty"
                    and result.get("observation_count") == 0
                    and result.get("agent_read_required") is False
                )
            )
        ):
            payload["readback"] = {
                "ok": True,
                "state_written": True,
                "todo_write_performed": False,
            }
        return payload

    return TurnStartHookRegistration(
        hook_id="lark.turn_start_inbox_sync",
        capability_id="lark-event-inbox",
        requested_read_scope=(
            "provider_group_history",
            "owner_private_inbox_binding",
        ),
        requested_write_scope=(
            "owner_private_inbox",
            "owner_private_cursor",
            "provider_message_reaction",
        ),
        producer=produce,
        required_read={
            "kind": "operator_inbox",
            "command": required_read_command,
            "reason": "turn-start hook synchronized new operator inbox evidence",
            "ordering": "before_work",
        },
    )


@turn_stage("inbox")
def dispatch_goal_lark_turn_start_hooks(
    *,
    registry_path: Path,
    runtime_root_arg: str | Path | None,
    goal_id: str,
    agent_id: str | None,
) -> dict[str, object]:
    """Resolve one Goal-owned inbox and run its pre-decision sync hook."""

    goal, project, _ = resolve_goal_project_route(
        registry_path=registry_path,
        goal_id=goal_id,
        undeclared_runtime_root=Path(runtime_root_arg) if runtime_root_arg is not None else None,
    )
    config_path = _goal_inbox_config(goal, agent_id=agent_id)
    control_plane = (
        goal.get("control_plane") if isinstance(goal.get("control_plane"), dict) else {}
    )
    agent_inboxes = (
        control_plane.get("lark_event_inboxes")
        if isinstance(control_plane.get("lark_event_inboxes"), dict)
        else {}
    )
    agent_scoped = bool(agent_id and isinstance(agent_inboxes.get(agent_id), dict))
    drain_parts = ["loopx", "--registry", str(registry_path.expanduser())]
    drain_parts.extend(["lark-inbox", "drain", "--goal-id", goal_id])
    if agent_scoped and agent_id:
        drain_parts.extend(["--agent-id", agent_id])
    required_read_command = shlex.join(drain_parts)
    registrations = (
        (
            build_lark_turn_start_inbox_hook(
                project=project,
                config_path=config_path,
                runtime_root_arg=runtime_root_arg,
                required_read_command=required_read_command,
            ),
        )
        if config_path
        else ()
    )
    return dispatch_turn_start_hooks(registrations)


def build_lark_issue_fix_reviewer_provider_hooks(
    *, runtime_root_arg: str | None
) -> IssueFixReviewerProviderHooks:
    # The optional reviewer workflow is not part of Turn admission. Import its
    # provider only when this Lark route is actually selected; every read-only
    # Turn preview also constructs the inbox urgency projector from this module.
    from ..capabilities.issue_fix.provider_hooks import IssueFixReviewerProviderHooks
    from ..extensions.lark.reviewer_notification import lark_reviewer_notification_sink

    activation = _host_export("resolve_extension_activation")(
        LARK_EXTENSION_ID,
        state_file=_host_export("default_extension_state_file")(runtime_root_arg),
        required_permissions=(
            LARK_INBOX_READ_PERMISSION,
            LARK_INBOX_WRITE_PERMISSION,
            LARK_REPLY_PERMISSION,
            LARK_REVIEWER_NOTIFICATION_PERMISSION,
        ),
    )
    return IssueFixReviewerProviderHooks(
        inspect=_host_export("inspect_lark_event_inbox"),
        acknowledge=_host_export("acknowledge_lark_event_inbox"),
        contains_text=_host_export("lark_event_inbox_contains_text"),
        notification_adapter=lark_reviewer_notification_sink,
        activation=activation,
    )


def _disabled_inbox_projection() -> dict[str, object]:
    return {
        "ok": True,
        "schema_version": "lark_event_inbox_projection_v0",
        "enabled": False,
        "configured": False,
        "pending_count": 0,
        "items": [],
        "local_private_content_returned": False,
        "external_reads_performed": False,
    }


def _safe_error_text(value: object) -> str:
    cleaned = "".join(ch if ch.isprintable() else " " for ch in str(value or ""))
    return " ".join(cleaned.split()) or "unknown error"


def _render(payload: dict[str, object]) -> str:
    if payload.get("schema_version") == "lark_group_history_catch_up_v0" and not payload["ok"]:
        lines = ["# Lark Group History", "", f"- status: {payload['status']}"]
        if action := payload.get("recommended_action"):
            lines.append(f"- {action}")
        return "\n".join(lines) + "\n"
    if payload.get("schema_version") == "lark_event_inbox_error_v0":
        lines = [
            "# LoopX Lark Event Inbox Error",
            "",
            f"- ok: `{payload.get('ok')}`",
        ]
        for key in ("status", "error_code"):
            value = payload.get(key)
            if isinstance(value, str) and value:
                lines.append(f"- {key}: `{value}`")
        lines.append(f"- error: {_safe_error_text(payload.get('error'))}")
        return "\n".join(lines) + "\n"
    if payload.get("schema_version") == "lark_material_review_page_verification_v0":
        return f"Material events with a receipt and ACK: {payload['settled_count']}/{payload['item_count']}\n"
    if payload.get("schema_version") == "lark_material_review_readback_v0":
        lines = ["# Lark material review", "", str(payload["status"])]
        receipt = payload.get("receipt")
        if isinstance(receipt, dict):
            lines.extend(f"- {key}: {value}" for key, value in receipt.items())
        return "\n".join(lines) + "\n"
    if payload.get("schema_version") == "loopx_lark_card_template_v0":
        action = payload.get("action")
        if action == "list":
            lines = ["# LoopX Built-in Lark Card Templates", ""]
            for spec in payload.get("templates") or []:
                if isinstance(spec, dict):
                    lines.append(
                        f"- `{spec.get('template_id')}` ({spec.get('header_template')}): {spec.get('title')} — {spec.get('summary')}"
                    )
            return "\n".join(lines) + "\n"
        if action == "describe":
            spec = payload.get("template") or {}
            lines = [
                f"# {spec.get('title')} (`{spec.get('template_id')}`)",
                "",
                str(spec.get("summary") or ""),
                "",
                "## Fields",
            ]
            for field in spec.get("fields") or []:
                if isinstance(field, dict):
                    req = "required" if field.get("required") else "optional"
                    lines.append(f"- `{field.get('name')}` ({req}): {field.get('summary')}")
            return "\n".join(lines) + "\n"
        if action == "render":
            lines = [
                f"# Rendered Lark Card (`{payload.get('template_id')}`)",
                "",
                f"- ok: {payload.get('ok')}",
            ]
            if payload.get("output_path"):
                lines.append(f"- output_path: `{payload.get('output_path')}`")
            lines.extend(["", "```json", json.dumps(payload.get("card") or {}, ensure_ascii=False, indent=2), "```"])
            return "\n".join(lines) + "\n"
    lines = [
        "# Lark Event Inbox",
        "",
        f"- ok: {payload.get('ok')}",
        f"- enabled: {payload.get('enabled')}",
        f"- pending_count: {payload.get('pending_count')}",
        f"- write_performed: {payload.get('write_performed')}",
    ]
    for item in payload.get("items") or []:
        if isinstance(item, dict):
            lines.append(f"- {item.get('message_id')}: {item.get('content')}")
    guidance = payload.get("outbound_guidance")
    if isinstance(guidance, dict):
        lines.append(
            f"- agent_review_required: {guidance.get('agent_review_required')}"
        )
        for item in guidance.get("guidance") or []:
            lines.append(f"- guidance: {item.get('content_summary')}")
        if guidance.get("agent_review_required"):
            review_digest = guidance.get("review_digest")
            if isinstance(review_digest, str) and review_digest:
                lines.append(
                    "Agent: assess this guidance against current evidence and safe alternatives; "
                    "only if sending is still appropriate, rerun with --reviewed-guidance-digest "
                    + review_digest
                    + ". This is not a request for user approval."
                )
            else:
                # configuration_error blocks carry no digest (review cannot
                # waive them); surface the repair hint instead of a None
                # placeholder that would send the agent into a retry loop.
                action = guidance.get("recommended_action")
                lines.append(
                    "Agent: guidance review is required but no digest was produced"
                    + (f"; {action}" if isinstance(action, str) and action else ".")
                )
    feedback = payload.get("reward_memory_feedback_review")
    if isinstance(feedback, dict):
        lines.append(f"- Reward Memory (advisory): {feedback['instruction']}")
        lines.append(f"- preview: {feedback['preview_command']}")
        lines.append("- configured routes: " + json.dumps(feedback["routes"]))
    return "\n".join(lines).rstrip() + "\n"


def handle_lark_inbox_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    output_format: Callable[..., str],
    print_payload: Callable,
) -> int | None:
    if args.command != "lark-inbox":
        return None
    activation: dict[str, object] | None = None
    try:
        inbox_commands = {
            "drain",
            "ack",
            "material-review",
            "material-read",
            "material-verify",
            "reply",
            "send",
            "processing",
            "reaction-complete",
            "ingest",
            "history-catch-up",
        }
        expected = getattr(args, "expect_material_page", None)
        goal_runtime_root: str | None = None
        project: Path | None = None
        config_path: str | None = None
        if args.lark_inbox_command == "card-templates":
            from ..extensions.lark.ts_bridge import (
                PRESET_CARD_TEMPLATE_SCHEMA_VERSION,
                get_preset_card_template,
                list_preset_card_templates,
                render_preset_card_template,
            )

            action = str(args.card_template_action)
            if action == "list":
                payload = {
                    "ok": True,
                    "schema_version": PRESET_CARD_TEMPLATE_SCHEMA_VERSION,
                    "action": "list",
                    "templates": list_preset_card_templates(
                        include_examples=bool(args.include_examples)
                    ),
                }
            elif action == "describe":
                if not args.template:
                    raise ValueError("card-templates describe requires --template")
                spec = get_preset_card_template(str(args.template))
                payload = {
                    "ok": True,
                    "schema_version": PRESET_CARD_TEMPLATE_SCHEMA_VERSION,
                    "action": "describe",
                    "template": spec.to_dict(include_example=True),
                }
            else:
                if not args.template:
                    raise ValueError("card-templates render requires --template")
                if args.payload_file and args.payload_json:
                    raise ValueError("pass only one of --payload-file or --payload-json")
                if args.payload_file:
                    if str(args.payload_file) == "-":
                        raw_payload = sys.stdin.read()
                    else:
                        raw_payload = Path(str(args.payload_file)).expanduser().read_text(encoding="utf-8")
                elif args.payload_json:
                    raw_payload = str(args.payload_json)
                else:
                    raise ValueError("card-templates render requires --payload-file or --payload-json")
                parsed_payload = json.loads(raw_payload)
                card = render_preset_card_template(str(args.template), parsed_payload)
                output_path: str | None = None
                if args.out:
                    target = Path(str(args.out)).expanduser()
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(json.dumps(card, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    output_path = str(target)
                payload = {
                    "ok": True,
                    "schema_version": PRESET_CARD_TEMPLATE_SCHEMA_VERSION,
                    "action": "render",
                    "template_id": str(args.template),
                    "card": card,
                    "output_path": output_path,
                }
            print_payload(payload, output_format(args), _render)
            return 0
        if args.lark_inbox_command in inbox_commands:
            if _inbox_context is _DEFAULT_INBOX_CONTEXT:
                project, config_path, goal_runtime_root = _inbox_context_and_runtime(
                    args, registry_path
                )
            else:
                project, config_path = _inbox_context(args, registry_path)
            if config_path is None:
                if args.lark_inbox_command != "drain":
                    raise ValueError("goal does not configure a Lark event inbox")
                if expected is not None:
                    raise ValueError("material review page changed; read a fresh quota decision")
                payload = _disabled_inbox_projection()
                print_payload(payload, output_format(args), _render)
                return 0

        activation = _resolve_lark_activation(
            args.lark_inbox_command,
            runtime_root_arg=(
                runtime_root_arg if runtime_root_arg is not None else goal_runtime_root
            ),
        )
        if args.lark_inbox_command == "drain":
            if expected is None:
                payload = _host_export("inspect_routed_lark_event_inbox")(
                    project=project, config_path=config_path, limit=args.limit,
                )
            else:
                payload = _host_export("material_review_page")(
                    project=project, config_path=config_path, limit=args.limit, expected=expected,
                )
            if (
                payload.get("enabled") is True
                and payload.get("items")
                and not getattr(args, "config", None)
                and not getattr(args, "project", None)
            ):
                from ..capabilities.reward_memory.feedback_hint import build_feedback_review_hint

                hint = build_feedback_review_hint(
                    registry_path=registry_path,
                    goal_id=getattr(args, "goal_id", None),
                    agent_id=getattr(args, "agent_id", None),
                )
                if hint is not None:
                    payload["reward_memory_feedback_review"] = hint
        elif args.lark_inbox_command == "material-verify":
            payload = _host_export("verify_material_review_page")(
                project=project, config_path=config_path, page=json.load(sys.stdin), expected=args.expect_material_page,
            )
        elif args.lark_inbox_command == "material-read":
            payload = _host_export("read_routed_material_review")(
                project=project, config_path=config_path, message_id=args.message_id, route_key=args.route_key,
            )
        elif args.lark_inbox_command == "ack":
            payload = _host_export("acknowledge_routed_lark_event_inbox")(
                project=project,
                config_path=config_path,
                message_ids=args.message_id,
                execute=args.execute,
            )
        elif args.lark_inbox_command == "material-review":
            effect_receipt = (
                json.loads(args.effect_receipt_json)
                if args.effect_receipt_json
                else None
            )
            if effect_receipt is not None and not isinstance(effect_receipt, dict):
                raise ValueError("effect receipt JSON must be an object")
            payload = _host_export("settle_routed_lark_event_inbox_material_review")(
                project=project,
                config_path=config_path,
                message_id=args.message_id,
                effect_receipt=effect_receipt,
                no_follow_up_reason=args.no_follow_up,
                execute=args.execute,
            )
        elif args.lark_inbox_command == "reply":
            from ..capabilities.reward_memory.outbound import outbound_guidance_hook

            routed_config = _host_export("resolve_routed_lark_inbox_config")(
                project=project,
                config_path=config_path,
                message_id=args.message_id,
            )
            payload = _host_export("reply_lark_event_inbox")(
                project=project,
                config_path=routed_config,
                message_id=args.message_id,
                text=args.text,
                **(
                    {"content_format": args.content_format}
                    if getattr(args, "content_format", None) is not None
                    else {}
                ),
                execute=args.execute,
                provider_preflight=args.provider_preflight,
                before_send=outbound_guidance_hook(
                    registry_path=registry_path,
                    goal_id=args.goal_id,
                    agent_id=args.agent_id,
                    purpose=getattr(args, "message_purpose", "unspecified"),
                    reviewed_digest=getattr(args, "reviewed_guidance_digest", None),
                ),
            )
        elif args.lark_inbox_command == "send":
            from ..capabilities.reward_memory.outbound import outbound_guidance_hook

            routed_config = _host_export("resolve_routed_lark_inbox_route")(
                project=project,
                config_path=config_path,
                route_key=args.route_key,
            )
            payload = _host_export("send_lark_inbox_message")(
                project=project,
                config_path=routed_config,
                text=args.text,
                **(
                    {"content_format": args.content_format}
                    if getattr(args, "content_format", None) is not None
                    else {}
                ),
                execute=args.execute,
                provider_preflight=args.provider_preflight,
                before_send=outbound_guidance_hook(
                    registry_path=registry_path,
                    goal_id=args.goal_id,
                    agent_id=args.agent_id,
                    purpose=getattr(args, "message_purpose", "unspecified"),
                    reviewed_digest=getattr(args, "reviewed_guidance_digest", None),
                ),
            )
        elif args.lark_inbox_command == "processing":
            routed_config = _host_export("resolve_routed_lark_inbox_config")(
                project=project,
                config_path=config_path,
                message_id=args.message_id,
            )
            payload = _host_export("mark_lark_event_inbox_processing")(
                project=project,
                config_path=routed_config,
                message_id=args.message_id,
                execute=args.execute,
            )
        elif args.lark_inbox_command == "reaction-complete":
            routed_config = _host_export("resolve_routed_lark_inbox_config")(
                project=project,
                config_path=config_path,
                message_id=args.message_id,
            )
            payload = _host_export("complete_lark_event_inbox_reactions")(
                project=project,
                config_path=routed_config,
                message_id=args.message_id,
                execute=args.execute,
            )
        elif args.lark_inbox_command == "ingest":
            payload = _host_export("ingest_routed_lark_event_inbox")(
                project=project,
                config_path=config_path,
                events=_read_stdin_events(),
                execute=args.execute,
            )
        elif args.lark_inbox_command == "history-catch-up":
            payload = _host_export("catch_up_lark_group_history")(
                project=project,
                config_path=config_path,
                route_key=args.route_key,
                start=args.start,
                **({"root_message_id": args.root_message_id} if getattr(args, "root_message_id", None) else {}),
                page_size=args.page_size,
                execute=args.execute,
                lark_cli_executable=args.lark_cli_executable,
                node_executable=args.node_executable,
            )
        elif args.lark_inbox_command == "collector-plan":
            payload = _host_export("plan_lark_event_collector")(
                project=args.project,
                config_path=args.config,
                runtime_root=runtime_root_arg,
            )
        elif args.lark_inbox_command == "collector-install":
            payload = _host_export("install_lark_event_collector")(
                project=args.project,
                config_path=args.config,
                runtime_root=runtime_root_arg,
                execute=args.execute,
            )
        elif args.lark_inbox_command == "collector-route-reconcile":
            sync_binding = bool(getattr(args, "sync_registry_binding", False))
            reconcile_kwargs: dict[str, object] = {
                "project": args.project,
                "config_path": args.config,
                "route_key": args.route_key,
                "chat_id": args.chat_id,
                "event_inbox_config": args.event_inbox_config,
                "execute": args.execute,
            }
            if sync_binding:
                reconcile_kwargs["registry_path"] = registry_path
                reconcile_kwargs["sync_registry_binding"] = True
                reconcile_kwargs["goal_id"] = getattr(args, "goal_id", None)
            payload = _host_export("reconcile_lark_event_collector_route")(
                **reconcile_kwargs
            )
        elif args.lark_inbox_command == "collector-run":
            payload = _host_export("run_lark_event_collector")(
                project=args.project,
                config_path=args.config,
                lark_cli_executable=args.lark_cli_executable,
                runtime_root=runtime_root_arg,
                node_executable=args.node_executable,
            )
        elif args.lark_inbox_command == "speak-status":
            payload = _host_export("cli_inspect_joined_chat_speak_status")(
                project=args.project,
                config_path=args.config,
            )
        elif args.lark_inbox_command == "speak-request":
            payload = _host_export("cli_request_joined_chat_speak_grant")(
                project=args.project,
                config_path=args.config,
                chat_id=args.chat_id,
                trigger_kind=args.trigger_kind,
                message_id=args.message_id,
                sender_id=args.sender_id,
                proposed_intent=args.intent,
                message_preview=args.preview,
                reopen=args.reopen,
                execute=args.execute,
            )
        elif args.lark_inbox_command == "speak-decide":
            payload = _host_export("cli_decide_joined_chat_speak_grant")(
                project=args.project,
                config_path=args.config,
                decision=args.decision,
                request_id=args.request_id,
                chat_id=args.chat_id,
                actor_id=args.actor_id,
                execute=args.execute,
            )
        elif args.lark_inbox_command == "speak-register-created":
            payload = _host_export("cli_register_agent_created_joined_chat")(
                project=args.project,
                config_path=args.config,
                chat_id=args.chat_id,
                agent_id=args.agent_id,
                reason=args.reason,
                execute=args.execute,
            )
        elif args.lark_inbox_command == "speak-cards":
            payload = _host_export("cli_render_speak_grant_cards")(
                project=args.project,
                config_path=args.config,
                only_unnotified=args.only_unnotified,
                execute=args.execute,
            )
        else:
            payload = _host_export("inspect_lark_event_collector")(
                project=args.project,
                config_path=args.config,
                runtime_root=runtime_root_arg,
                probe_event_bus=args.probe_event_bus,
            )
    except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
        payload = {
            "ok": False,
            "schema_version": "lark_event_inbox_error_v0",
            "error": str(exc),
            **lock_timeout_error_fields(exc),
        }
    if activation is not None and payload.get("ok"):
        payload["extension_activation"] = activation
    print_payload(payload, output_format(args), _render)
    return 0 if payload.get("ok") else 1
