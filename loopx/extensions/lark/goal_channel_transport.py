from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
from collections.abc import Mapping
from enum import Enum
from pathlib import Path
from typing import Any

# Re-exported for the existing callers of this module; the shapes themselves are
# decided once, in ``identity_shapes``.
from .identity_shapes import (  # noqa: F401
    LARK_APP_ID_PATTERN as APP_ID_PATTERN,
    LARK_CHAT_ID_SEARCH as CHAT_ID_PATTERN,
    LARK_MESSAGE_ID_SEARCH as MESSAGE_ID_PATTERN,
    LARK_OPEN_ID_SEARCH as OPEN_ID_PATTERN,
)
from .cli_transport import CommandRunner

SAFE_PROFILE_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
REQUIRED_GOAL_TOPIC_SCOPES = ("im:message", "im:message:readonly")
REQUIRED_BOT_GROUP_HISTORY_SCOPES = (
    "im:message.group_msg",
    "im:message.group_msg.include_bot:read",
)
BOT_GROUP_HISTORY_API_PATH = "/document/server-docs/im-v1/message/list"


def record_event_timing(profile: str, message_id: str, stage: str) -> None:
    """Opt-in local stage observation; never an admission or delivery receipt.

    Callers pass literal stage names only. Correlation excludes source content,
    identity fields and provider output; diagnostics must not break transport.
    """
    if os.environ.get("LOOPX_LARK_EVENT_TIMING") != "1" or not message_id:
        return
    try:
        event_ref = hashlib.sha256(json.dumps([profile, message_id]).encode()).hexdigest()
        print(json.dumps({"schema_version": "loopx_lark_event_timing_v0",
            "event_ref": event_ref, "stage": stage, "wall_time": time.time(),
            "monotonic_ns": time.monotonic_ns(), "pid": os.getpid()}, separators=(",", ":")), flush=True)
    except (OSError, ValueError):
        pass


class BotChatMembershipResult(str, Enum):
    ALREADY_VERIFIED = "already_verified"
    ALREADY_UNVERIFIED = "already_unverified"
    ADDED_VERIFIED = "added_verified"
    ADD_FAILED = "add_failed"
    ADD_UNKNOWN = "add_unknown"
    ADDED_UNVERIFIED = "added_unverified"

    @property
    def external_write_performed(self) -> bool:
        return self in {
            BotChatMembershipResult.ADD_UNKNOWN,
            BotChatMembershipResult.ADDED_VERIFIED,
            BotChatMembershipResult.ADDED_UNVERIFIED,
        }


def bot_group_history_permission_guidance(app_id: str) -> dict[str, Any] | None:
    """Return an app-bound, credential-free repair contract for Bot history reads."""

    if not APP_ID_PATTERN.fullmatch(str(app_id or "")):
        return None
    query = f"?appId={app_id}"
    return {
        "schema_version": "lark_bot_group_history_permission_guidance_v0",
        "identity": "bot",
        "capability": "group_history_pagination",
        "action": "enable_application_scopes_and_publish",
        "required_scopes": list(REQUIRED_BOT_GROUP_HISTORY_SCOPES),
        "api_document_url": (
            f"https://open.feishu.cn{BOT_GROUP_HISTORY_API_PATH}{query}"
        ),
    }


def json_payload(result: Mapping[str, Any]) -> Mapping[str, Any]:
    raw = result.get("stdout")
    try:
        payload = json.loads(str(raw or ""))
    except json.JSONDecodeError:
        return {}
    return payload if isinstance(payload, Mapping) else {}


def find_first_string(
    payload: Any,
    keys: set[str],
    pattern: re.Pattern[str],
) -> str | None:
    if isinstance(payload, Mapping):
        for key, value in payload.items():
            if key in keys and isinstance(value, str) and pattern.fullmatch(value):
                return value
        for value in payload.values():
            found = find_first_string(value, keys, pattern)
            if found:
                return found
    elif isinstance(payload, list):
        for value in payload:
            found = find_first_string(value, keys, pattern)
            if found:
                return found
    return None


def lark_provider_mention_identities(mention: Mapping[str, Any]) -> set[str]:
    """Return provider-stable identities carried by one structured mention."""

    identity_keys = ("user_id", "open_id", "union_id", "app_id", "bot_id")
    identities = {
        str(mention.get(key) or "").strip()
        for key in identity_keys
        if str(mention.get(key) or "").strip()
    }
    raw_id = mention.get("id")
    if isinstance(raw_id, Mapping):
        identities.update(
            str(value).strip() for value in raw_id.values() if str(value).strip()
        )
    elif str(raw_id or "").strip():
        identities.add(str(raw_id).strip())
    return identities


def contains_exact_field(
    payload: Any,
    key: str,
    expected: str,
) -> bool:
    if isinstance(payload, Mapping):
        if str(payload.get(key) or "") == expected:
            return True
        return any(
            contains_exact_field(value, key, expected) for value in payload.values()
        )
    if isinstance(payload, list):
        return any(contains_exact_field(value, key, expected) for value in payload)
    return False


def payload_contains_exact(payload: Any, expected: str) -> bool:
    if isinstance(payload, Mapping):
        return any(
            payload_contains_exact(value, expected) for value in payload.values()
        )
    if isinstance(payload, list):
        return any(payload_contains_exact(value, expected) for value in payload)
    return isinstance(payload, str) and payload == expected


def call(
    runner: CommandRunner,
    args: list[str],
) -> Mapping[str, Any]:
    try:
        return runner(args, None, 30)
    except subprocess.TimeoutExpired:
        # The command ran and was killed, so a provider write it had already
        # started is neither proven nor excluded. Carry the fact instead of
        # folding it into a bare failure the callers would read as a verdict.
        return {"returncode": 1, "stdout": "", "stderr": "", "timed_out": True}
    except (OSError, subprocess.SubprocessError):
        # A wrapper can fail after dispatch. Only the launcher can attest that nothing started.
        return {"returncode": 1, "stdout": "", "stderr": ""}


def app_profile_ref(value: object) -> str:
    profile = str(value or "").strip()
    if not SAFE_PROFILE_PATTERN.fullmatch(profile):
        raise ValueError("Lark App reference must be a safe lark-cli profile name")
    return profile


def profile_args(profile: str | None) -> list[str]:
    if not profile:
        return []
    if not SAFE_PROFILE_PATTERN.fullmatch(profile):
        raise ValueError("Lark profile must be a local safe-name token")
    return ["--profile", profile]


def lark_args(
    *,
    cli_bin: str,
    profile: str | None,
    tail: list[str],
) -> list[str]:
    return [cli_bin, *profile_args(profile), *tail]


def auth_verified(
    *,
    runner: CommandRunner,
    cli_bin: str,
    profile: str | None,
    identity: str,
    expected_bot_name: str | None,
) -> bool:
    auth = call(
        runner,
        lark_args(
            cli_bin=cli_bin,
            profile=profile,
            tail=["auth", "status", "--verify", "--json"],
        ),
    )
    identities = json_payload(auth).get("identities")
    current = identities.get(identity) if isinstance(identities, Mapping) else None
    if auth.get("returncode") != 0 or not isinstance(current, Mapping):
        return False
    verified = current.get("available") is True and current.get("verified") is True
    if identity == "bot" and expected_bot_name:
        return verified and str(current.get("appName") or "") == expected_bot_name
    return verified


def verified_app_id(
    *,
    runner: CommandRunner,
    cli_bin: str,
    profile: str | None,
) -> str | None:
    auth = call(
        runner,
        lark_args(
            cli_bin=cli_bin,
            profile=profile,
            tail=["auth", "status", "--verify", "--json"],
        ),
    )
    app_id = str(json_payload(auth).get("appId") or "")
    if auth.get("returncode") != 0 or not APP_ID_PATTERN.fullmatch(app_id):
        return None
    return app_id


def command_not_started(result: Mapping[str, Any]) -> bool:
    """Only trust launcher evidence when no provider response contradicts it."""
    return (
        result.get("spawn_failed") is True and not result.get("timed_out")
        and not result.get("stdout") and not json_payload({"stdout": result.get("stderr")})
    )


def command_failed(result: Mapping[str, Any], response: Mapping[str, Any]) -> bool:
    """Check the command and API envelope before consuming provider output."""
    return (
        result.get("returncode") != 0 or result.get("timed_out") is True
        or result.get("spawn_failed") is True or response.get("ok", True) is not True
        or response.get("code", 0) != 0 or bool(response.get("error"))
    )


def chat_response_ids(response: Mapping[str, Any]) -> list[Any]:
    """Read chat identifiers only from the result, never diagnostics or nested records."""
    data = response.get("data")
    sources = (response, data) if isinstance(data, Mapping) else (response,)
    return [source[key] for source in sources for key in ("chat_id", "open_chat_id") if key in source]


def chat_verified(
    *,
    runner: CommandRunner,
    cli_bin: str,
    profile: str | None,
    identity: str,
    chat_id: str,
) -> bool:
    result = call(
        runner,
        lark_args(
            cli_bin=cli_bin,
            profile=profile,
            tail=[
                "im",
                "chats",
                "get",
                "--chat-id",
                chat_id,
                "--as",
                identity,
                "--format",
                "json",
            ],
        ),
    )
    response = json_payload(result)
    data = response.get("data", response)
    # A successful get by ID need not echo the ID. Reject explicit disagreement.
    return (
        isinstance(data, Mapping) and bool(data)
        and response.get("identity", identity) == identity
        and not any(command_failed(result, record) for record in (response, data))
        and all(value == chat_id for value in chat_response_ids(response))
    )


def _listed_bot(
    *, runner: CommandRunner, cli_bin: str, profile: str | None, chat_id: str,
    app_id: str, before_invite: bool = False, require_access: bool = False,
) -> bool | None:
    """Only a complete bot list can establish absence for an invitation."""
    def query(identity: str) -> Mapping[str, Any]:
        return call(runner, lark_args(
            cli_bin=cli_bin, profile=profile if identity == "bot" else None,
            tail=[
                "im", "+chat-members-list", "--chat-id", chat_id, "--member-types", "bot",
                "--as", identity, "--page-all", "--format", "json",
            ],
        ))

    def can_access() -> bool:
        return chat_verified(runner=runner, cli_bin=cli_bin, profile=profile, identity="bot", chat_id=chat_id)

    identity = "bot"
    result = query(identity)
    if result.get("returncode") != 0:
        # Some tenants deny enumeration even to a member. Check the selected bot.
        if can_access():
            return True
        if not before_invite:
            return None
        # A bot outside the group cannot enumerate it. Check as the local
        # inviting user with existing grants, only on invitation-capable paths.
        identity = "user"
        result = query(identity)
    response = json_payload(result)
    data = response.get("data", response)
    if not isinstance(data, Mapping) or any(value != chat_id for value in chat_response_ids(response)):
        return None
    if response.get("identity", identity) != identity or any(
        command_failed(result, record) for record in (response, data)
    ):
        return None
    rows = data.get("bots", data.get("items"))
    if not isinstance(rows, list):
        return None
    ids: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping) or command_failed(result, row):
            return None
        member = row.get("app_id")
        if not isinstance(member, str) or not APP_ID_PATTERN.fullmatch(member):
            return None
        ids.add(member)
    if app_id in ids:
        # A failed access check is inconclusive, never consent to invite.
        if require_access and not can_access():
            return None
        return True
    # The raw items shape can establish presence, but only the shortcut's
    # bot bucket includes its own completeness information.
    if "bots" not in data or "items" in data:
        return None
    total = data.get("bot_total", len(rows))
    if type(total) is not int or total != len(ids) or len(ids) != len(rows):
        return None
    if any(
        source.get("has_more", False) is not False or source.get("page_token")
        or source.get("truncations", []) not in ([], None)
        for source in (response, data)
    ):
        return None
    return False


def bot_membership_verified(
    *, runner: CommandRunner, cli_bin: str, profile: str | None, chat_id: str, app_id: str,
) -> bool:
    return _listed_bot(
        runner=runner, cli_bin=cli_bin, profile=profile, chat_id=chat_id, app_id=app_id,
    ) is True


def _invite_bot(
    *,
    runner: CommandRunner,
    cli_bin: str,
    chat_id: str,
    app_id: str,
) -> Mapping[str, Any]:
    """Ask the local user identity to add one exact App to one exact chat."""

    return call(
        runner,
        lark_args(
            cli_bin=cli_bin,
            profile=None,
            tail=[
                "im",
                "chat.members",
                "create",
                "--chat-id",
                chat_id,
                "--member-id-type",
                "app_id",
                "--succeed-type",
                "2",
                "--data",
                json.dumps({"id_list": [app_id]}),
                "--as",
                "user",
                "--format",
                "json",
            ],
        ),
    )


def ensure_bot_chat_membership(
    *,
    binding_path: Path,
    target_path: Path | None,
    runner: CommandRunner,
    cli_bin: str,
    bot_profile: str | None,
    chat_id: str,
    app_id: str,
) -> BotChatMembershipResult:
    """Add one App when needed and verify the exact bot-to-chat relationship."""

    from ...file_lock import exclusive_file_lock
    from .goal_channel_gate_contracts import semantic_key

    # Callers hold the project binding lock. Different projects can share a
    # target store, so serialize their membership reads and writes per chat/App.
    # Keep the binding reservation for direct callers and changes of store.
    def reservation(path: Path) -> Path:
        key = semantic_key(path.name, chat_id, app_id).removeprefix("sha256:")
        return path.expanduser().with_name(f".lark-invite-{key}.pending")

    local = reservation(binding_path)
    shared = reservation(target_path) if target_path else local
    with exclusive_file_lock(shared, operation="lark_goal_invitation"):
        return _ensure_membership_locked(
            reservations=(shared, local) if shared != local else (local,),
            runner=runner, cli_bin=cli_bin, bot_profile=bot_profile, chat_id=chat_id, app_id=app_id,
        )


def _ensure_membership_locked(
    *, reservations: tuple[Path, ...], runner: CommandRunner, cli_bin: str,
    bot_profile: str | None, chat_id: str, app_id: str,
) -> BotChatMembershipResult:
    def release() -> None:
        for path in reservations:
            path.unlink(missing_ok=True)

    present = _listed_bot(
        runner=runner, cli_bin=cli_bin, profile=bot_profile,
        chat_id=chat_id, app_id=app_id, before_invite=True, require_access=True,
    )
    if present is None:
        return BotChatMembershipResult.ALREADY_UNVERIFIED
    if not present:
        # Even a complete list can lag dispatch. Never use another project's
        # pending invitation as proof of access or a reason to send again.
        if any(path.exists() for path in reservations):
            return BotChatMembershipResult.ALREADY_UNVERIFIED
        for path in reservations:
            path.touch(mode=0o600, exist_ok=False)
        invitation = _invite_bot(runner=runner, cli_bin=cli_bin, chat_id=chat_id, app_id=app_id)
        response = json_payload(invitation)
        if command_not_started(invitation):
            release()
            return BotChatMembershipResult.ADD_FAILED
        data = response.get("data", response)
        if (
            not response or not isinstance(data, Mapping)
            or response.get("identity", "user") != "user"
            or any(command_failed(invitation, record) for record in (response, data))
            or any(value != chat_id for value in chat_response_ids(response))
            or data.get("invalid_id_list") or data.get("not_existed_id_list") or data.get("pending_approval_id_list")
        ):
            return BotChatMembershipResult.ADD_UNKNOWN
        if _listed_bot(
            runner=runner, cli_bin=cli_bin, profile=bot_profile, chat_id=chat_id,
            app_id=app_id, require_access=True,
        ) is not True:
            return BotChatMembershipResult.ADDED_UNVERIFIED
    release()
    return BotChatMembershipResult.ALREADY_VERIFIED if present else BotChatMembershipResult.ADDED_VERIFIED


def message_readback_verified(
    *,
    runner: CommandRunner,
    cli_bin: str,
    profile: str | None,
    identity: str,
    message_id: str,
    expected_text: str,
    expected_chat_id: str | None = None,
    expected_goal_id: str | None = None,
    allow_missing_chat_id: bool = False,
) -> bool:
    result = call(
        runner,
        lark_args(
            cli_bin=cli_bin,
            profile=profile,
            tail=[
                "im",
                "+messages-mget",
                "--message-ids",
                message_id,
                "--as",
                identity,
                "--no-reactions",
                "--format",
                "json",
            ],
        ),
    )
    if result.get("returncode") != 0:
        return False
    try:
        from .outbound import lark_goal_channel_readback_matches

        return lark_goal_channel_readback_matches(
            payload=json_payload(result),
            message_id=message_id,
            expected_text=expected_text,
            expected_chat_id=expected_chat_id,
            expected_goal_id=expected_goal_id,
            allow_missing_chat_id=allow_missing_chat_id,
        )
    except (ImportError, OSError, RuntimeError, ValueError):
        # A local verifier failure must still let the caller persist the send.
        return False


def pin_readback_verified(
    *,
    runner: CommandRunner,
    cli_bin: str,
    profile: str | None,
    identity: str,
    chat_id: str,
    message_id: str,
) -> bool | None:
    """Return False only for confirmed absence. Unknown must not trigger a pin."""
    seen: set[str] = set()
    token = ""
    # Bound CLI calls on long or unstable lists. A partial miss is inconclusive.
    for _ in range(4):
        tail = [
            "im", "pins", "list", "--chat-id", chat_id, "--as", identity,
            "--format", "json", "--page-size", "50",
        ]
        if token:
            tail.extend(["--page-token", token])
        result = call(runner, lark_args(cli_bin=cli_bin, profile=profile, tail=tail))
        if result.get("returncode") != 0:
            return None
        payload = json_payload(result)
        data = payload.get("data", payload)
        if not isinstance(data, Mapping):
            return None
        rows = data.get("items")
        if not isinstance(rows, list):
            return None
        for record in (payload, data, *rows):
            if not isinstance(record, Mapping) or record.get("ok", True) is not True:
                return None
            if record.get("code", 0) != 0 or record.get("chat_id", chat_id) != chat_id:
                return None
        found = False
        for row in rows:
            pin_id = row.get("message_id")
            if not isinstance(pin_id, str) or not MESSAGE_ID_PATTERN.fullmatch(pin_id):
                return None
            if pin_id == message_id:
                found = True
        if found:
            return True
        more = data.get("has_more", False)
        cursor = data.get("page_token")
        if more is False:
            return None if cursor else False
        if more is not True or not isinstance(cursor, str) or not cursor.strip() or cursor in seen:
            return None
        seen.add(cursor)
        token = cursor
    return None
