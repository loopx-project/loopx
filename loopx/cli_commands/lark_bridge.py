"""CLI for reading and updating native Chat connection settings."""
from __future__ import annotations

import argparse
import json

from ..extensions.lark.native_chat_transport import BridgeRequestError, NativeChatClient
from ..extensions.lark.private_conversation_api import PRIVATE_CONVERSATIONS_PATH


def register_lark_bridge_command(subparsers, add_format) -> None:
    parser = subparsers.add_parser(
        "lark-bridge", help="Connect Feishu to the running native LoopX Chat service."
    )
    add_format(parser)
    parser.add_argument("action", choices=("list", "status", "connect", "disconnect"))
    parser.add_argument("--endpoint", default="http://127.0.0.1:8767")
    parser.add_argument("--app-ref", help="Explicit Lark App/profile from list; no default identity.")
    parser.add_argument("--project-ref", help="Authorized workspace reference from list.")
    parser.add_argument("--executor", default="codex")
    parser.add_argument("--executor-model", help="Optional model id for project Chat bindings.")
    parser.add_argument(
        "--executor-reasoning-effort",
        help="Optional reasoning effort for project Chat bindings.",
    )
    parser.add_argument("--project-grant", choices=("workspace_read", "workspace_write"), default="workspace_read")
    parser.add_argument("--binding-id", help="Exact connection from status.")
    parser.add_argument("--revision", type=int, help="Current settings revision required for disconnect.")
    parser.add_argument("--execute", action="store_true", help="Apply connect/disconnect; otherwise preview only.")


def _require_non_blank(value: object, flag: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{flag} must not be empty")
    return value


def _validate_args(args: argparse.Namespace) -> None:
    action = args.action
    connect_only_supplied = any(
        getattr(args, field, None) is not None
        for field in ("app_ref", "project_ref", "executor_model", "executor_reasoning_effort")
    )
    disconnect_only_supplied = any(
        getattr(args, field, None) is not None
        for field in ("binding_id", "revision")
    )
    if action in {"list", "status"}:
        if args.execute:
            raise ValueError("--execute is only valid for connect and disconnect")
        if connect_only_supplied or disconnect_only_supplied:
            raise ValueError(f"{action} does not accept connect or disconnect flags")
        return
    if action == "connect":
        if disconnect_only_supplied:
            raise ValueError("connect does not accept --binding-id or --revision")
        if (
            not isinstance(args.app_ref, str)
            or not args.app_ref.strip()
            or not isinstance(args.project_ref, str)
            or not args.project_ref.strip()
        ):
            raise ValueError("connect requires --app-ref and --project-ref from lark-bridge list")
        _require_non_blank(args.executor, "--executor")
        if args.executor_model is not None:
            _require_non_blank(args.executor_model, "--executor-model")
        if args.executor_reasoning_effort is not None:
            _require_non_blank(args.executor_reasoning_effort, "--executor-reasoning-effort")
        return
    if connect_only_supplied:
        raise ValueError("disconnect does not accept connect flags")
    if (
        not isinstance(args.binding_id, str)
        or not args.binding_id.strip()
        or args.revision is None
    ):
        raise ValueError("disconnect requires --binding-id and --revision from status")
    if args.revision < 0:
        raise ValueError("--revision must be a non-negative integer")


def run(args: argparse.Namespace) -> dict:
    """Read back the same native owner as Settings; never retry a mutation."""
    try:
        _validate_args(args)
        client = NativeChatClient(args.endpoint)
        if args.action == "list":
            from ..chat_server import CHAT_CAPABILITIES_PATH

            return {"ok": True,
                    "projects": client.request("GET", "/api/chat/projects"),
                    "apps": client.request("GET", "/api/chat/lark/apps?verify=false"),
                    "executors": client.request("GET", CHAT_CAPABILITIES_PATH),
                    "settings": client.settings()}
        settings = client.settings()
        if args.action == "status":
            try:
                diagnostics = client.request("GET", PRIVATE_CONVERSATIONS_PATH
                                             + f"?view=diagnostics&revision={settings['revision']}")
            except BridgeRequestError as exc:
                return {"ok": False, "settings": settings, "error": str(exc),
                        "next_action": "Run status again for a coherent settings/diagnostics revision."}
            return {"ok": True, "settings": settings, "diagnostics": diagnostics}
        if args.action == "connect":
            body = {"app_ref": args.app_ref, "project_ref": args.project_ref,
                    "executor_endpoint_id": args.executor, "context_kind": "project",
                    "project_grant": args.project_grant,
                    **({"executor_model": args.executor_model} if args.executor_model is not None else {}),
                    **({"executor_reasoning_effort": args.executor_reasoning_effort}
                       if args.executor_reasoning_effort is not None else {})}
            method = "POST"
        else:
            if settings["revision"] != args.revision or not any(
                row.get("binding_id") == args.binding_id for row in settings["connections"]
            ):
                raise ValueError("Connection or revision changed; run status before disconnecting")
            body = {"binding_id": args.binding_id, "revision": args.revision}
            method = "DELETE"
        if not args.execute:
            return {"ok": True, "execute": False, "request": body, "settings": settings,
                    "next_action": "Repeat with --execute to apply. Identity and grants are verified by the server on apply."}
        try:
            client.request(method, PRIVATE_CONVERSATIONS_PATH + "?response=minimal", body)
            after = client.settings()
            if args.action == "connect":
                confirmed = any(
                    row.get("app_ref") == args.app_ref and row.get("project_ref") == args.project_ref
                    and row.get("executor_endpoint_id") == args.executor
                    and row.get("context_kind") == "project" and row.get("audience") == "owner"
                    and row.get("grant") == args.project_grant
                    and row.get("executor_model") == (args.executor_model or None)
                    and row.get("executor_reasoning_effort") == (args.executor_reasoning_effort or None)
                    for row in after["connections"]
                )
            else:
                confirmed = not any(row.get("binding_id") == args.binding_id for row in after["connections"])
            if not confirmed:
                raise BridgeRequestError("The requested connection change could not be confirmed in settings.")
        except BridgeRequestError as exc:
            return {"ok": False, "execute": True, "error": str(exc),
                    "next_action": "The change may have applied. Run status and inspect Settings before retrying; no automatic retry was made."}
        return {"ok": True, "execute": True, "settings": after,
                "next_action": "Run status to inspect listener and delivery health; connection settings do not prove listener liveness."}
    except (ValueError, BridgeRequestError) as exc:
        return {"ok": False, "error": str(exc)}


def handle_lark_bridge_command(args, *, print_payload, output_format) -> int:
    payload = run(args)
    print_payload(payload, output_format(args), lambda value: json.dumps(value, ensure_ascii=False, indent=2))
    return 0 if payload.get("ok") else 1
