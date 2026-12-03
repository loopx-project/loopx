"""CLI transport for the native Chat connection settings, without a second runner.

This Python module owns argparse and local HTTP IO only. Connection authority,
identity verification, sessions and execution remain with the native backend.
"""
from __future__ import annotations

import argparse
import http.client
import ipaddress
import json
from urllib.parse import urlsplit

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
    parser.add_argument("--project-grant", choices=("workspace_read", "workspace_write"), default="workspace_read")
    parser.add_argument("--binding-id", help="Exact connection from status.")
    parser.add_argument("--revision", type=int, help="Current settings revision required for disconnect.")
    parser.add_argument("--execute", action="store_true", help="Apply connect/disconnect; otherwise preview only.")


class BridgeRequestError(Exception):
    """Sanitized local HTTP failure; provider errors may contain credentials."""


class NativeChatClient:
    def __init__(self, endpoint: str):
        try:
            if any(ord(char) <= 32 or ord(char) == 127 for char in endpoint):
                raise ValueError
            url = urlsplit(endpoint)
            host = url.hostname
            if (url.scheme != "http" or not host or url.username is not None
                    or url.password is not None or url.path not in ("", "/")
                    or url.query or url.fragment):
                raise ValueError
            # Resolve localhost to a literal here, so DNS cannot redirect a mutation.
            self.host = "127.0.0.1" if host == "localhost" else str(ipaddress.ip_address(host))
            if not ipaddress.ip_address(self.host).is_loopback:
                raise ValueError
            self.port = url.port if url.port is not None else 80
            if not 1 <= self.port <= 65535:
                raise ValueError
        except ValueError:
            raise ValueError("--endpoint must be a loopback HTTP origin without credentials, path or query") from None

    def request(self, method: str, path: str, body=None) -> dict:
        connection = http.client.HTTPConnection(self.host, self.port, timeout=30)
        try:
            connection.request(method, path, body=None if body is None else json.dumps(body),
                               headers={"Content-Type": "application/json", "Accept": "application/json"})
            response = connection.getresponse()
            if response.status != 200:
                raise BridgeRequestError(f"Native Chat returned HTTP {response.status}; inspect its Connections settings.")
            raw = response.read(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                raise BridgeRequestError("Native Chat response exceeded the read limit.")
            payload = json.loads(raw)
            if not isinstance(payload, dict) or payload.get("ok") is not True:
                raise BridgeRequestError("Native Chat did not return a successful object.")
            return payload
        except (OSError, http.client.HTTPException):
            raise BridgeRequestError("Native Chat is unavailable; start loopx chat or check its endpoint.") from None
        except (ValueError, UnicodeError):
            raise BridgeRequestError("Native Chat returned invalid JSON.") from None
        finally:
            connection.close()

    def settings(self) -> dict:
        settings = self.request("GET", PRIVATE_CONVERSATIONS_PATH + "?view=settings")
        if (type(settings.get("revision")) is not int or not isinstance(settings.get("connections"), list)
                or any(not isinstance(row, dict) for row in settings["connections"])):
            raise BridgeRequestError("Native Chat returned invalid connection settings.")
        return settings


def run(args: argparse.Namespace) -> dict:
    """Read back the same native owner as Settings; never retry a mutation."""
    try:
        client = NativeChatClient(args.endpoint)
        if args.action == "list":
            return {"ok": True,
                    "projects": client.request("GET", "/api/chat/projects"),
                    "apps": client.request("GET", "/api/chat/lark/apps?verify=false"),
                    "executors": client.request("GET", "/api/chat/capabilities"),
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
            if not args.app_ref or not args.project_ref:
                raise ValueError("connect requires --app-ref and --project-ref from lark-bridge list")
            body = {"app_ref": args.app_ref, "project_ref": args.project_ref,
                    "executor_endpoint_id": args.executor, "context_kind": "project",
                    "project_grant": args.project_grant}
            method = "POST"
        else:
            if not args.binding_id or args.revision is None:
                raise ValueError("disconnect requires --binding-id and --revision from status")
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
                    and row.get("grant") == args.project_grant for row in after["connections"]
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
