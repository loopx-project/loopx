"""CLI commands for LoopX native independent async subagent sessions."""
from __future__ import annotations

import argparse
import json
import os
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

DEFAULT_LOOPBACK_CHAT_URL = "http://127.0.0.1:8767"
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


class _NoRedirectHandler(HTTPRedirectHandler):
    """Fail closed on 30x redirects so X-LoopX-Subagent-Token never leaves loopback."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        raise ValueError(f"Refusing HTTP redirect ({code}) from LoopX Core.")


def _validated_loopback_base_url(raw_url: str | None) -> str:
    candidate = (raw_url or os.environ.get("LOOPX_CHAT_URL") or DEFAULT_LOOPBACK_CHAT_URL).strip().rstrip("/")
    parsed = urlparse(candidate)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "http" or host not in _LOOPBACK_HOSTS:
        raise ValueError(
            "loopx subagent only sends local-owner requests to loopback http:// URLs (127.0.0.1, localhost, [::1])."
        )
    if parsed.username or parsed.password or "@" in parsed.netloc:
        raise ValueError("loopx subagent URL must not embed credentials.")
    if parsed.path not in ("", "/") or parsed.params or parsed.query or parsed.fragment:
        raise ValueError("loopx subagent URL must be a bare loopback origin without path, query, or fragment.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("loopx subagent URL has an invalid port.") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("loopx subagent URL port must be between 1 and 65535.")
    return f"http://{f'[{host}]' if ':' in host else host}" + (f":{port}" if port is not None else "")


def _resolve_parent_session(raw_parent: str | None) -> str:
    parent = (raw_parent or os.environ.get("LOOPX_PARENT_SESSION_ID") or "").strip()
    if not parent:
        raise ValueError("Provide --parent-session or set LOOPX_PARENT_SESSION_ID.")
    return parent


def _resolve_subagent_token(*, required: bool) -> str | None:
    token = (os.environ.get("LOOPX_SUBAGENT_TOKEN") or "").strip()
    if required and not token:
        raise ValueError("Set LOOPX_SUBAGENT_TOKEN (issued to this parent session by LoopX Core).")
    return token or None


def _request_json(
    base_url: str,
    method: str,
    path: str,
    *,
    body: dict[str, Any] | None = None,
    capability_token: str | None = None,
    timeout: float = 30.0,
) -> tuple[int, dict[str, Any]]:
    headers = {"Accept": "application/json"}
    data: bytes | None = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if capability_token:
        headers["X-LoopX-Subagent-Token"] = capability_token
    req = Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    opener = build_opener(_NoRedirectHandler())
    try:
        with opener.open(req, timeout=timeout) as resp:  # noqa: S310 - validated loopback origin, redirects disabled
            payload = json.loads(resp.read().decode("utf-8"))
            return int(resp.status), payload if isinstance(payload, dict) else {"ok": True, "data": payload}
    except ValueError as exc:
        return 400, {"ok": False, "error": str(exc)}
    except HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = {"ok": False, "error": raw or str(exc)}
        return int(exc.code), payload if isinstance(payload, dict) else {"ok": False, "error": str(payload)}
    except URLError as exc:
        return 502, {"ok": False, "error": f"Failed to reach LoopX Core at {base_url}: {exc.reason}"}


def _format_markdown(action: str, payload: dict[str, Any]) -> str:
    if not payload.get("ok"):
        return f"Error: {payload.get('error') or 'unknown error'}"
    if action == "spawn":
        model_part = f" ({payload['model']})" if payload.get("model") else ""
        return (
            f"Spawned subagent `{payload.get('child_session_id')}`\n"
            f"- Role: {payload.get('role')}\n"
            f"- Agent: {payload.get('agent_id')}{model_part}\n"
            f"- Turn: {payload.get('child_turn_id')}\n"
            f"- Status: {payload.get('status')}\n"
            f"- Callback: {payload.get('callback_mode')}"
        )
    if action == "list":
        rows = payload.get("subagents") or []
        if not rows:
            return "No async subagents for this session."
        lines = [f"Async subagents ({len(rows)}/{payload.get('total_count', len(rows))}):"]
        for row in rows:
            model_part = f" ({row['model']})" if row.get("model") else ""
            lines.append(
                f"- `{row.get('child_session_id')}` [{row.get('status')}] "
                f"**{row.get('role')}** — {row.get('agent_id')}{model_part} "
                f"(callback: {row.get('callback_state')})"
            )
        return "\n".join(lines)
    sub = payload.get("subagent") or {}
    lines = [
        f"Subagent `{sub.get('child_session_id')}` [{sub.get('status')}] — {sub.get('role')}",
        f"- Agent: {sub.get('agent_id')}" + (f" ({sub['model']})" if sub.get("model") else ""),
        f"- Callback: {sub.get('callback_state')}",
    ]
    messages = payload.get("messages") or []
    if messages:
        lines.append("\nMessages:")
        for msg in messages:
            lines.append(f"- **{msg.get('role')}**: {msg.get('text')}")
    return "\n".join(lines)


def _add_common_args(parser: argparse.ArgumentParser, add_subcommand_format: Callable[..., None]) -> None:
    parser.add_argument("--chat-url", default=None, help="Loopback LoopX Core URL (or LOOPX_CHAT_URL)")
    parser.add_argument("--parent-session", default=None, help="Parent session ID (or LOOPX_PARENT_SESSION_ID)")
    add_subcommand_format(parser)


def register_subagent_command(sub: argparse._SubParsersAction, add_subcommand_format: Callable[..., None]) -> None:
    parser = sub.add_parser(
        "subagent",
        help="Spawn and manage independent async LoopX Core subagent sessions",
    )
    actions = parser.add_subparsers(dest="subagent_action", required=True)

    spawn = actions.add_parser("spawn", help="Spawn an independent background subagent session")
    _add_common_args(spawn, add_subcommand_format)
    spawn.add_argument("--role", required=True, help="Short subagent role label")
    spawn.add_argument("--prompt", required=True, help="Task prompt for the child session")
    spawn.add_argument("--agent", default=None, help="Target agent runtime (e.g. agy-cli, codex, claude)")
    spawn.add_argument("--model", default=None, help="Optional model identifier override")
    spawn.add_argument("--effort", default=None, help="Optional reasoning effort override")
    spawn.add_argument("--cwd", default=None, help="Optional workspace directory override")
    spawn.add_argument("--passive", action="store_true", help="Do not auto-wake the parent session on completion")

    listing = actions.add_parser("list", help="List async subagents for a parent session")
    _add_common_args(listing, add_subcommand_format)

    read = actions.add_parser("read", help="Read one async subagent status and bounded messages")
    _add_common_args(read, add_subcommand_format)
    read.add_argument("child_session_id", help="Child subagent session ID")

    cancel = actions.add_parser("cancel", help="Cancel a running async subagent session")
    _add_common_args(cancel, add_subcommand_format)
    cancel.add_argument("child_session_id", help="Child subagent session ID")


def handle_subagent_command(
    args: argparse.Namespace,
    *,
    output_format: str,
    print_payload: Callable[[Any, str], None],
) -> int | None:
    if getattr(args, "command", None) != "subagent":
        return None
    action = str(getattr(args, "subagent_action", ""))
    try:
        base_url = _validated_loopback_base_url(getattr(args, "chat_url", None))
        parent_session_id = _resolve_parent_session(getattr(args, "parent_session", None))
        capability_token = _resolve_subagent_token(required=action in {"spawn", "cancel"})
    except ValueError as exc:
        err = {"ok": False, "error": str(exc)}
        if output_format == "json":
            print_payload(err, output_format)
        else:
            print(_format_markdown(action, err))
        return 2

    parent_q = quote(parent_session_id, safe="")
    if action == "spawn":
        body: dict[str, Any] = {
            "role": args.role,
            "prompt": args.prompt,
            "callback_mode": "passive" if args.passive else "auto_wake",
        }
        if args.agent:
            body["agent_id"] = args.agent
        if args.model:
            body["model"] = args.model
        if args.effort:
            body["reasoning_effort"] = args.effort
        if args.cwd:
            body["workspace_path"] = args.cwd
        status, payload = _request_json(
            base_url,
            "POST",
            f"/api/chat/sessions/{parent_q}/subagents",
            body=body,
            capability_token=capability_token,
        )
    elif action == "list":
        status, payload = _request_json(
            base_url,
            "GET",
            f"/api/chat/sessions/{parent_q}/subagents",
            capability_token=capability_token,
        )
    elif action == "read":
        child_q = quote(str(args.child_session_id), safe="")
        status, payload = _request_json(base_url, "GET", f"/api/chat/sessions/{parent_q}/subagents/{child_q}")
    elif action == "cancel":
        child_q = quote(str(args.child_session_id), safe="")
        status, payload = _request_json(
            base_url,
            "POST",
            f"/api/chat/sessions/{parent_q}/subagents/{child_q}/cancel",
            body={},
            capability_token=capability_token,
        )
    else:
        return 2

    if output_format == "json":
        print_payload(payload, output_format)
    else:
        print(_format_markdown(action, payload))
    return 0 if 200 <= status < 300 else 1
