from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping
import json
import math
from pathlib import Path
import time
from typing import Any

from ..control_plane.runtime.runtime_projection_route import resolve_goal_command_source
from ..control_plane.runtime.status_projection_cache import (
    resolve_status_projection_cache_runtime_root,
)
from ..turn_identity import normalize_turn_instance_id
from .turn_rendering import render_loopx_turn_journal_inspection_markdown
from .turn_validation import (
    public_safe_turn_error,
    require_turn_identifier,
    validate_turn_directory_path,
    validate_turn_file_path,
    validate_turn_goal_id,
    validate_turn_runtime_root_arg,
)

PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]
FormatSelector = Callable[..., str]
TURN_PROGRESS_EVENT_SCHEMA_VERSION = "loopx_turn_progress_event_v0"
_TERMINAL_TURN_STATUSES = {"committed", "stopped", "failed"}


def handle_turn_journal_inspection(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    output_format: FormatSelector,
    print_payload: PrintPayload,
) -> int | None:
    if args.turn_command != "inspect-journal":
        return None
    from ..control_plane.turn_driver import (
        LOOPX_TURN_JOURNAL_INSPECTION_SCHEMA_VERSION,
        codex_cli_session_binding,
        inspect_loopx_turn_journal,
        load_loopx_turn_plan_from_journal,
    )

    try:
        validated_registry = validate_turn_file_path(registry_path, flag="--registry")
        validated_runtime_root_arg = validate_turn_runtime_root_arg(runtime_root_arg)
        instance = normalize_turn_instance_id(args.turn_instance_id)
        identity = (args.goal_id, args.agent_id, instance if instance is not None else args.turn_key)
        session_id = args.match_codex_controller_session
        discover = all(value is None for value in identity)
        if discover:
            from ..control_plane.turn_driver.journal_store import find_controller_turn

            if not session_id or not session_id.strip() or args.retry_failed_turn or args.watch:
                raise ValueError("Specify the original Turn, or read it by exact Controller session")
            session_id = require_turn_identifier(
                session_id, flag="--match-codex-controller-session"
            )
            original = find_controller_turn(session_id)
            if original is None:
                print_payload(
                    {"ok": True, "schema_version": LOOPX_TURN_JOURNAL_INSPECTION_SCHEMA_VERSION, "controller_turn": None,
                     "effects": []},
                    output_format(args), lambda _payload: "No managed Controller Turn was found.",
                )
                return 0
            args.goal_id, args.agent_id, args.turn_key = (original[key] for key in ("goal_id", "agent_id", "turn_key"))
        elif not all(identity):
            address = "Turn instance ID" if instance is not None else "Turn key"
            raise ValueError(f"Goal, Agent and {address} must be specified together")
        else:
            args.goal_id = validate_turn_goal_id(args.goal_id)
            args.agent_id = require_turn_identifier(args.agent_id, flag="--agent-id")
            if instance is None:
                args.turn_key = require_turn_identifier(args.turn_key, flag="--turn-key")
        registry_path, runtime_root_arg = resolve_goal_command_source(
            validated_registry, validated_runtime_root_arg, args.goal_id,
        )
        runtime_root = validate_turn_directory_path(
            resolve_status_projection_cache_runtime_root(
                registry_path=registry_path,
                runtime_root_override=runtime_root_arg,
            ),
            flag="--runtime-root",
        )
        if instance is not None:
            from ..control_plane.turn_driver.journal_store import find_loopx_turn_key_by_instance

            args.turn_key = find_loopx_turn_key_by_instance(
                runtime_root, goal_id=args.goal_id, agent_id=args.agent_id, turn_instance_id=instance,
            )
            if args.turn_key is None:
                raise ValueError("No confirmed journal for the original Turn instance")
        attachment = {}
        if session_id is not None:
            if not session_id.strip() or args.retry_failed_turn:
                raise ValueError("Controller attachment requires an exact session and ordinary readback")
            session_id = require_turn_identifier(
                session_id, flag="--match-codex-controller-session"
            )
            attachment["controller_attachment"] = (registry_path, session_id)
        contract_fields = {}
        scope = "todo"
        session_host = "codex-cli"
        session_file = None
        if args.retry_failed_turn:
            plan = load_loopx_turn_plan_from_journal(
                runtime_root, goal_id=args.goal_id, turn_key=args.turn_key,
            )
            contract_fields = {"work_contract": plan["work_contract"]} if "work_contract" in plan else {}
            scope = str(((plan.get("session") or {}).get("context_policy") or {}).get("binding_scope") or "todo")
            # The retained plan, not the operator's current default host, owns
            # the failed Turn's session namespace. Legacy plans remain Codex.
            session_host = str((plan.get("host") or {}).get("kind", "codex-cli"))
            executor = plan.get("managed_executor")
            if session_host == "dsh" and isinstance(executor, Mapping):
                from ..hosts.capabilities import builtin_native_session_file

                session_file = builtin_native_session_file(
                    session_host, managed_operation="operation_transport" in executor,
                )

        def resolve_session(turn_envelope: Mapping[str, Any]) -> dict[str, Any] | None:
            return codex_cli_session_binding(
                runtime_root, session_scope=scope, host=session_host,
                session_file=session_file, include_native_session_digest=True, read_only=True,
                **(contract_fields or {"turn_envelope": turn_envelope}),
            )

        fmt = output_format(args)
        if args.watch:
            interval = args.watch_interval
            if not math.isfinite(interval) or interval <= 0:
                payload = {
                    "ok": False,
                    "schema_version": LOOPX_TURN_JOURNAL_INSPECTION_SCHEMA_VERSION,
                    "error": "watch interval must be a finite positive number",
                    "effects": [],
                }
                print_payload(
                    payload,
                    fmt,
                    render_loopx_turn_journal_inspection_markdown,
                )
                return 1

            previous: dict[str, object] | None = None
            try:
                while True:
                    payload = inspect_loopx_turn_journal(
                        runtime_root,
                        goal_id=args.goal_id,
                        agent_id=args.agent_id,
                        turn_key=args.turn_key,
                        **attachment,
                        retry_failed=bool(args.retry_failed_turn),
                        require_decision_capture=True,
                        session_binding_resolver=resolve_session,
                    )
                    if payload.get("ok") is not True:
                        print_payload(
                            payload,
                            fmt,
                            render_loopx_turn_journal_inspection_markdown,
                        )
                        return 1

                    if payload.get("journal_consistent") is not True:
                        print_payload(
                            payload,
                            fmt,
                            render_loopx_turn_journal_inspection_markdown,
                        )
                        return 1

                    status = str(payload.get("journal_status") or "")
                    phases = payload.get("completed_phases")
                    completed_phases = (
                        [str(phase) for phase in phases]
                        if isinstance(phases, list)
                        else []
                    )
                    event: dict[str, object] = {
                        "schema_version": TURN_PROGRESS_EVENT_SCHEMA_VERSION,
                        "goal_id": args.goal_id,
                        "agent_id": args.agent_id,
                        "turn_key": args.turn_key,
                        "journal_status": status,
                        "completed_phases": completed_phases,
                        "effects": [],
                    }
                    role_preview = payload.get("codex_role_preview")
                    if isinstance(role_preview, dict):
                        event["codex_role_preview"] = role_preview
                    if event != previous:
                        if fmt == "json":
                            print(
                                json.dumps(
                                    event,
                                    ensure_ascii=False,
                                    separators=(",", ":"),
                                ),
                                flush=True,
                            )
                        else:
                            from .turn_rendering import (
                                render_loopx_turn_journal_progress_markdown,
                            )

                            print(
                                render_loopx_turn_journal_progress_markdown(event),
                                flush=True,
                            )
                        previous = event
                    if status in _TERMINAL_TURN_STATUSES:
                        return 0
                    time.sleep(interval)
            except KeyboardInterrupt:
                return 130

        payload = inspect_loopx_turn_journal(
            runtime_root,
            goal_id=args.goal_id,
            agent_id=args.agent_id,
            turn_key=args.turn_key,
            **attachment,
            retry_failed=bool(args.retry_failed_turn),
            require_decision_capture=True,
            session_binding_resolver=resolve_session,
        )
        if discover:
            payload["controller_turn"] = original
        if instance is not None and payload.get("journal_consistent") is True:
            payload["turn_address"] = {
                "goal_id": args.goal_id, "agent_id": args.agent_id,
                "turn_instance_id": instance, "turn_key": args.turn_key,
            }
    except Exception as exc:  # noqa: BLE001 - typed CLI failure boundary
        payload = {
            "ok": False,
            "schema_version": LOOPX_TURN_JOURNAL_INSPECTION_SCHEMA_VERSION,
            "error": public_safe_turn_error(
                exc, default_os_message="turn journal inspection filesystem operation failed"
            ),
            "effects": [],
        }
    print_payload(
        payload,
        output_format(args),
        render_loopx_turn_journal_inspection_markdown,
    )
    return 0 if payload.get("ok") else 1
