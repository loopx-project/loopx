"""Private Feishu voice IO for the explicitly configured Steward profile.

The host opts one already-bound profile into Doubao with
LOOPX_LARK_STEWARD_VOICE_PROVIDER=doubao and LOOPX_LARK_STEWARD_VOICE_PROFILE.
Inject its independently authorized Volcengine Speech credential via
LOOPX_LARK_STEWARD_DOUBAO_ASR_KEY (unified v3 X-Api-Key) or
LOOPX_LARK_STEWARD_DOUBAO_APP_KEY + LOOPX_LARK_STEWARD_DOUBAO_ACCESS_KEY.
No provider or profile is selected by default.
"""

from __future__ import annotations

import base64
from collections.abc import Mapping
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from .cli_transport import CommandRunner
from .doubao_voice_transport import open_doubao_voice_response
from .goal_channel_transport import call, json_payload, lark_args

_MAX_AUDIO_BYTES = 8 * 1024 * 1024
_MAX_OPUS_SAMPLES = 120 * 48000
_MAX_RESPONSE_BYTES = 256 * 1024
_FILE_KEY = re.compile(r"file_[A-Za-z0-9_-]{1,240}")
_AUDIO_RENDERING = re.compile(r'<audio key="([^"]+)"(?: duration="[^"]*")?\s*/>')


class VoiceInputError(ValueError):
    """A fixed user-facing error, without raw provider diagnostics."""


def _resolve_doubao_voice_credentials() -> tuple[str, str, str] | None:
    api_key = os.environ.get("LOOPX_LARK_STEWARD_DOUBAO_ASR_KEY", "").strip()
    app_key = os.environ.get("LOOPX_LARK_STEWARD_DOUBAO_APP_KEY", "").strip()
    access_key = os.environ.get("LOOPX_LARK_STEWARD_DOUBAO_ACCESS_KEY", "").strip()
    if api_key:
        if bool(app_key) != bool(access_key):
            return None
        return api_key, "", ""
    if app_key and access_key:
        return "", app_key, access_key
    return None


def doubao_voice_enabled(profile: str) -> bool:
    return (
        bool(profile)
        and os.environ.get("LOOPX_LARK_STEWARD_VOICE_PROVIDER") == "doubao"
        and os.environ.get("LOOPX_LARK_STEWARD_VOICE_PROFILE") == profile
    )


def steward_voice_health(profile: str) -> dict[str, object]:
    """Project secret-free Steward voice readiness for diagnostics and CLI status."""
    provider_supported = os.environ.get("LOOPX_LARK_STEWARD_VOICE_PROVIDER") == "doubao"
    profile_matched = bool(profile) and os.environ.get("LOOPX_LARK_STEWARD_VOICE_PROFILE") == profile
    enabled = provider_supported and profile_matched
    credential_configured = _resolve_doubao_voice_credentials() is not None
    return {
        "enabled": enabled,
        "provider": "doubao" if provider_supported else None,
        "profile_matched": profile_matched,
        "credential_configured": credential_configured,
        "ready": enabled and credential_configured,
    }


def voice_file_key(message: Mapping[str, Any]) -> str:
    # Use the raw envelope for the resource, and reject a conflicting display
    # rendering. The envelope was fetched under the receiving App.
    try:
        body = json.loads(message["body"]["content"])
        key = body["file_key"]
    except (KeyError, TypeError, ValueError) as exc:
        raise VoiceInputError("语音资源不可读取，尚未提交执行。请重新发送语音。") from exc
    if not isinstance(key, str) or not _FILE_KEY.fullmatch(key):
        raise VoiceInputError("语音资源不可读取，尚未提交执行。请重新发送语音。")
    display = message.get("content")
    rendered = _AUDIO_RENDERING.fullmatch(display.strip()) if isinstance(display, str) else None
    if rendered is not None and rendered[1] != key:
        raise VoiceInputError("语音资源与原消息不一致，尚未提交执行。请重新发送语音。")
    return key


def voice_resource_sha256(message: Mapping[str, Any]) -> str:
    return hashlib.sha256(voice_file_key(message).encode()).hexdigest()


def _validate_ogg_opus(audio: bytes) -> None:
    invalid = "语音格式无效，尚未提交执行。请用飞书重新录制语音。"
    if len(audio) < 47 or audio[:5] != b"OggS\0" or audio[5] != 2:
        raise VoiceInputError(invalid)
    offset = 0
    sequence = 0
    serial = audio[14:18]
    preskip = 0
    while offset < len(audio):
        header = audio[offset:offset + 27]
        if (len(header) != 27 or header[:5] != b"OggS\0" or header[14:18] != serial
                or int.from_bytes(header[18:22], "little") != sequence):
            raise VoiceInputError(invalid)
        body = offset + 27 + header[26]
        end = body + sum(audio[offset + 27:body])
        if body > len(audio) or end > len(audio):
            raise VoiceInputError(invalid)
        if sequence == 0:
            if audio[body:body + 8] != b"OpusHead" or end - body < 19:
                raise VoiceInputError(invalid)
            preskip = int.from_bytes(audio[body + 10:body + 12], "little")
        if header[5] & 4:
            samples = int.from_bytes(header[6:14], "little", signed=True) - preskip
            if end != len(audio) or sequence == 0 or samples <= 0:
                raise VoiceInputError(invalid)
            if samples > _MAX_OPUS_SAMPLES:
                raise VoiceInputError("语音最长支持 2 分钟，尚未提交执行。请分段发送。")
            return
        offset, sequence = end, sequence + 1
    raise VoiceInputError(invalid)


def download_steward_voice(*, key: str, message_id: str, profile: str, cli_bin: str, runner: CommandRunner) -> bytes:
    with TemporaryDirectory(prefix="loopx-lark-voice-") as temporary:
        root = Path(temporary).resolve()
        result = call(lambda args, _cwd, timeout: runner(args, root, timeout),
                      lark_args(cli_bin=cli_bin, profile=profile, tail=[
                          "im", "+messages-resources-download", "--message-id", message_id, "--file-key", key,
                          "--type", "file", "--as", "bot", "--output", "./voice", "--format", "json",
                      ]))
        payload = json_payload(result)
        data = payload.get("data")
        error = "语音无法从原消息下载，尚未提交执行。请重发或检查管家 App 的消息资源权限。"
        if result.get("returncode") != 0 or payload.get("ok") is not True or not isinstance(data, dict):
            raise VoiceInputError(error)
        target = root / str(data.get("saved_path") or "")
        if target.is_symlink() or not target.resolve().is_relative_to(root) or not target.is_file():
            raise VoiceInputError(error)
        try:
            with target.open("rb") as stream:
                audio = stream.read(_MAX_AUDIO_BYTES + 1)
        except OSError as exc:
            raise VoiceInputError(error) from exc
    if len(audio) > _MAX_AUDIO_BYTES:
        raise VoiceInputError("单条语音最多支持 8 MB，尚未提交执行。请分段发送。")
    _validate_ogg_opus(audio)
    return audio


def recognize_doubao_voice(audio: bytes, *, request_ref: str) -> str:
    credentials = _resolve_doubao_voice_credentials()
    if credentials is None:
        raise VoiceInputError("管家尚未配置豆包语音凭据，尚未提交执行。请改用文字。")
    api_key, app_key, access_key = credentials
    request_id = str(uuid5(NAMESPACE_URL, f"loopx:lark-steward-voice:{request_ref}"))
    body = json.dumps({
        "user": {"uid": request_id},
        "audio": {
            "format": "ogg",
            "codec": "opus",
            "data": base64.b64encode(audio).decode("ascii"),
        },
        "request": {"model_name": "bigmodel"},
    }).encode()
    try:
        with open_doubao_voice_response(
            body,
            api_key=api_key,
            app_key=app_key,
            access_key=access_key,
            request_id=request_id,
        ) as response:
            code = response.getheader("X-Api-Status-Code")
            if code in {"20000003", "45000002"}:
                raise VoiceInputError("未识别到有效语音，尚未提交执行。请重新录制或改用文字。")
            if code == "45000151":
                raise VoiceInputError("语音格式无效，尚未提交执行。请用飞书重新录制语音。")
            if response.status in {401, 403} or code in {"45000010", "45000030"}:
                raise VoiceInputError("豆包语音资源授权不可用，尚未提交执行。请改用文字。")
            if response.status == 429 or code == "55000031":
                raise VoiceInputError("豆包语音当前限流或繁忙，尚未提交执行。请稍后重新发送。")
            if response.status != 200 or code != "20000000":
                raise VoiceInputError("语音转写失败，尚未提交执行。请重新发送或改用文字。")
            raw = response.read(_MAX_RESPONSE_BYTES + 1)
        if len(raw) > _MAX_RESPONSE_BYTES:
            raise VoiceInputError("语音转写结果过长，尚未提交执行。请分段发送。")
        result = json.loads(raw)["result"]["text"]
        if not isinstance(result, str) or not result.strip():
            raise VoiceInputError("未识别到可用文字，尚未提交执行。请重新录制或改用文字。")
        return result
    except TimeoutError as exc:
        raise VoiceInputError("语音转写超时，尚未提交执行。请核对后重新发送或改用文字。") from exc
    except (OSError, HTTPException, KeyError, TypeError, json.JSONDecodeError, UnicodeError) as exc:
        raise VoiceInputError("语音服务未返回可用结果，尚未提交执行。请改用文字。") from exc
