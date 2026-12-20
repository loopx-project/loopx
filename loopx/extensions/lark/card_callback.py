"""Shared authenticated Lark card callback transport helpers delegating verification to `@loopx/lark`."""

from __future__ import annotations

from collections.abc import Mapping
import json
from typing import Any, cast

from ..ts_runtime import TsExtensionInvocationError, invoke_ts_module_export
from .cli_transport import CommandRunner
from .goal_channel_transport import call, json_payload, lark_args

_TS_CARD_CALLBACK_MODULE = "packages/loopx-lark/src/card-callback.ts"


def _call_ts_card_callback(payload: Mapping[str, Any]) -> Any:
    try:
        return invoke_ts_module_export(
            _TS_CARD_CALLBACK_MODULE, "cardCallbackRpcDispatch", dict(payload)
        )
    except TsExtensionInvocationError as exc:
        if exc.error_type in {"ValueError", "TypeError"}:
            raise ValueError(exc.error_message) from None
        raise


def callback_timestamp(value: object, *, subject: str) -> str:
    return cast(str, _call_ts_card_callback({"op": "callback_timestamp", "value": value, "subject": subject}))


def callback_card_content_matches(
    value: object, expected: Mapping[str, object]
) -> bool:
    """Verify either provider JSON or the documented userDSL callback shape."""
    return bool(
        _call_ts_card_callback(
            {"op": "callback_card_content_matches", "value": value, "expected": dict(expected)}
        )
    )


def verify_callback_card(
    *,
    runner: CommandRunner,
    cli_bin: str,
    profile: str,
    message_id: str,
    chat_id: str,
    app_id: str,
    expected: Mapping[str, Any],
    card_content: object = None,
    steward: bool = False,
) -> bool | None:
    """None means unavailable, False means drift. Steward always reads the live card."""
    if not steward and card_content is not None and card_content != "":
        return callback_card_content_matches(card_content, expected)
    result = call(
        runner,
        lark_args(
            cli_bin=cli_bin,
            profile=profile,
            tail=[
                "api",
                "GET",
                f"/open-apis/im/v1/messages/{message_id}",
                "--params",
                json.dumps({"card_msg_content_type": "user_card_content"}),
                "--as",
                "bot",
            ],
        ),
    )
    if result.get("returncode") != 0:
        return None
    return cast(bool | None, _call_ts_card_callback({
        "op": "verify_callback_card", "expected": dict(expected), "steward": steward,
        "payload": json_payload(result),
        "messageId": message_id,
        "chatId": chat_id,
        "appId": app_id,
    }))


def operator_membership_verified(
    *,
    runner: CommandRunner,
    cli_bin: str,
    profile: str,
    chat_id: str,
    operator_id: str,
) -> bool:
    chat_result = call(
        runner,
        lark_args(
            cli_bin=cli_bin,
            profile=profile,
            tail=["im", "chats", "get", "--chat-id", chat_id, "--as", "bot", "--format", "json"],
        ),
    )
    member_result = call(
        runner,
        lark_args(
            cli_bin=cli_bin,
            profile=profile,
            tail=[
                "im",
                "+chat-members-list",
                "--chat-id",
                chat_id,
                "--member-types",
                "user",
                "--member-id-type",
                "open_id",
                "--page-all",
                "--as",
                "bot",
                "--format",
                "json",
            ],
        ),
    )
    if chat_result.get("returncode") != 0 or member_result.get("returncode") != 0:
        return False
    return bool(
        _call_ts_card_callback({
            "op": "verify_operator_membership",
            "chatPayload": json_payload(chat_result),
            "memberPayload": json_payload(member_result),
            "operatorId": operator_id,
        })
    )


def _read_result_card(
    *, runner: CommandRunner, cli_bin: str, profile: str, message_id: str
) -> tuple[Mapping[str, object], bool]:
    readback = call(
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
                "bot",
                "--no-reactions",
                "--format",
                "json",
            ],
        ),
    )
    return json_payload(readback), readback.get("returncode") == 0


def _verify_result_card_readback(
    payload: Mapping[str, object],
    *,
    message_id: str,
    chat_id: str,
    app_id: str,
    card: Mapping[str, object],
) -> bool:
    return bool(
        _call_ts_card_callback({
            "op": "verify_result_card_readback",
            "payload": dict(payload),
            "messageId": message_id,
            "chatId": chat_id,
            "appId": app_id,
            "card": dict(card),
        })
    )


def update_callback_card(
    *,
    runner: CommandRunner,
    cli_bin: str,
    profile: str,
    token: str,
    card: Mapping[str, object],
    message_id: str,
    chat_id: str,
    app_id: str,
) -> dict[str, bool]:
    result = call(
        runner,
        lark_args(
            cli_bin=cli_bin,
            profile=profile,
            tail=[
                "api",
                "POST",
                "/open-apis/interactive/v1/card/update",
                "--as",
                "bot",
                "--data",
                json.dumps({"token": token, "card": dict(card)}, ensure_ascii=False, separators=(",", ":")),
            ],
        ),
    )
    payload = json_payload(result)
    if not (result.get("returncode") == 0 and payload.get("ok") is True):
        return {"external_write_performed": False, "readback_verified": False}
    readback_payload, readback_ok = _read_result_card(
        runner=runner, cli_bin=cli_bin, profile=profile, message_id=message_id
    )
    return {
        "external_write_performed": True,
        "readback_verified": bool(
            readback_ok
            and _verify_result_card_readback(
                readback_payload, message_id=message_id, chat_id=chat_id, app_id=app_id, card=card
            )
        ),
    }


def patch_result_card(
    *,
    runner: CommandRunner,
    cli_bin: str,
    profile: str,
    card: Mapping[str, object],
    message_id: str,
    chat_id: str,
    app_id: str,
) -> dict[str, bool]:
    result = call(
        runner,
        lark_args(
            cli_bin=cli_bin,
            profile=profile,
            tail=[
                "im",
                "messages",
                "patch",
                "--message-id",
                message_id,
                "--data",
                json.dumps(
                    {"content": json.dumps(dict(card), ensure_ascii=False, separators=(",", ":"))},
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
                "--as",
                "bot",
                "--format",
                "json",
            ],
        ),
    )
    payload = json_payload(result)
    if not (result.get("returncode") == 0 and payload.get("ok") is True):
        return {"external_write_performed": False, "readback_verified": False}
    readback_payload, readback_ok = _read_result_card(
        runner=runner, cli_bin=cli_bin, profile=profile, message_id=message_id
    )
    return {
        "external_write_performed": True,
        "readback_verified": bool(
            readback_ok
            and _verify_result_card_readback(
                readback_payload, message_id=message_id, chat_id=chat_id, app_id=app_id, card=card
            )
        ),
    }


__all__ = [
    "callback_card_content_matches",
    "callback_timestamp",
    "operator_membership_verified",
    "patch_result_card",
    "verify_callback_card",
    "update_callback_card",
]
