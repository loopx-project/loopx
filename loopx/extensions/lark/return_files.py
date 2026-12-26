"""Lark resource IO for snapshotted result files and canonical App images."""

from __future__ import annotations

import base64
import errno
import hashlib
import json
import re
import subprocess
import time
from collections.abc import Mapping
from contextlib import ExitStack, contextmanager
from functools import partial
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "run_lark_command_with_dispatch_guard": (
        "loopx.extensions.lark.cli_resolution",
        "run_lark_command_with_dispatch_guard",
    ),
    "reply_parent_observations": ("loopx.extensions.lark.identity_shapes", "reply_parent_observations"),
    "_default_runner": ("loopx.extensions.lark.inbox_reply", "_default_runner"),
    "_json_object": ("loopx.extensions.lark.inbox_reply", "_json_object"),
    "_message": ("loopx.extensions.lark.inbox_reply", "_message"),
    "attachment_reply": ("loopx.extensions.lark.post_delivery", "attachment_reply"),
    "invoke_ts_module_export": ("loopx.extensions.ts_runtime", "invoke_ts_module_export"),
    "read_reply_image": ("loopx.capabilities.native_chat.file_discovery", "read_reply_image"),
    "reply_image_attachment": ("loopx.capabilities.native_chat.file_discovery", "reply_image_attachment"),
    "normalize_chat_image_attachments": ("loopx.chat.attachments", "normalize_chat_image_attachments"),
    "_hash": ("loopx.control_plane.collaboration.inbox", "_hash"),
    "_read": ("loopx.control_plane.collaboration.inbox", "_read"),
    "_root": ("loopx.control_plane.collaboration.inbox", "_root"),
    "_write": ("loopx.control_plane.collaboration.inbox", "_write"),
    "read_result_file": ("loopx.control_plane.collaboration.result_files", "read_result_file"),
    "exclusive_file_lock": ("loopx.file_lock", "exclusive_file_lock"),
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


# An upload acknowledgement is the resource prefix plus 1-240 token characters.
# The prefix is a property of the resource kind, not of the caller, so both
# shapes are stated once here instead of being rebuilt at each use site.
RESULT_FILE_KEY_PATTERN = re.compile(r"file_[A-Za-z0-9_-]{1,240}")
CHAT_IMAGE_KEY_PATTERN = re.compile(r"img_[A-Za-z0-9_-]{1,240}")
LARK_APP_SCOPE_NOT_APPLIED = 99991672


def _private_answer_image(url: str, *, allowed_urls: set[str], deadline: float, index: int) -> dict[str, Any]:
    # Reuse anonymous HTTPS address pinning, redirect checks and byte limits.
    # No local file, signed-in browser or model tool authority is involved.
    from urllib.parse import urlsplit

    from ..public_source_reader import fetch

    host = urlsplit(url).hostname
    same_host_urls = {candidate for candidate in allowed_urls if urlsplit(candidate).hostname == host}
    _, mime, data = fetch(url, deadline=deadline, allowed_urls=same_host_urls)
    return _resolve("reply_image_attachment")(data, mime, index)


def read_answer_images(source: str, targets: list[str | dict[str, Any] | None], cached: list | None,
                        delivery: Mapping[str, Any], *, local_scope: tuple[Path, str] | None = None
                        ) -> list[dict[str, Any]]:
    if (delivery.get("started") and not delivery.get("attempt")) or (delivery.get("attempt") and cached is None):
        raise ValueError("image delivery acknowledgement or frozen bytes are unavailable")
    from .private_delivery_discovery import allowed_answer_image_urls

    deadline = time.monotonic() + 15
    remote_targets = [target for target in targets if isinstance(target, str)]
    allowed_urls = allowed_answer_image_urls(source, remote_targets, deadline=deadline) if remote_targets else set()
    if remote_targets and not allowed_urls:
        raise ValueError("image was not referenced by the original source")

    images = []
    for index, target in enumerate(targets, 1):
        if isinstance(target, str):
            images.append(_private_answer_image(target, allowed_urls=allowed_urls, deadline=deadline, index=index))
            continue
        if local_scope is None or not isinstance(target, dict) or set(target) != {"name", "sha256"}:
            raise ValueError("reply image was not captured in the original Turn")
        mime, data = _resolve("read_reply_image")(*local_scope, target["name"])
        if hashlib.sha256(data).hexdigest() != target["sha256"]:
            raise ValueError("original reply image bytes changed")
        images.append(_resolve("reply_image_attachment")(data, mime, index))
    images = _resolve("normalize_chat_image_attachments")(images)
    # Older queued bytes were fetched before redirect authorization. Keep
    # any recorded provider intent tied to the same bytes.
    if cached is not None and cached != images:
        raise ValueError("unverified cached image bytes changed")
    return images

def _image_upload_scope_rejected(result):
    """Recognize the CLI's explicit App rejection before resource creation."""
    if result.get("returncode") != 3 or str(result.get("stdout") or "").strip():
        return False
    rejected = _resolve("_json_object")(result.get("stderr"))
    error = rejected.get("error")
    return (
        rejected.get("ok") is False and rejected.get("identity") == "bot"
        and isinstance(error, dict) and error.get("identity") == "bot"
        and error.get("type") == "authorization"
        and error.get("subtype") == "app_scope_not_applied"
        and error.get("code") == LARK_APP_SCOPE_NOT_APPLIED
    )


def _call(args, cwd, *, runner, private_transport, dispatch_guard=None):
    try:
        if private_transport is not None:
            command = [private_transport.cli_bin, *args[1:]]
            if dispatch_guard is not None:
                return _resolve("run_lark_command_with_dispatch_guard")(
                    private_transport.runner, command, cwd, 30, dispatch_guard,
                )
            return private_transport.runner(command, cwd, 30)
        return runner(args) if runner is not None else _resolve("_default_runner")(args, cwd=cwd)
    except (OSError, subprocess.SubprocessError):
        return {"returncode": 1}


def uploaded_result_files(*, root, profile, provider_ref, attachments, runner=None,
                          private_transport=None, before_upload=lambda: True, verify_only=False):
    """Uploads are provider resources; the original message still has one attempt.

    Cached keys are bound to App identity, content and display name. Recovery
    never uploads replacement resources to reconstruct a sent-message intent.
    """
    return _uploaded_resources(root=root, profile=profile, provider_ref=provider_ref, attachments=attachments,
        cache_dir="lark-result-files", resource="files", key_field="file_key",
        key_pattern=RESULT_FILE_KEY_PATTERN,
        read_bytes=lambda attachment: _resolve("read_result_file")(root, attachment),
        upload_data=lambda attachment: {"file_type": "stream", "file_name": attachment["name"]},
        runner=runner, private_transport=private_transport, before_upload=before_upload, verify_only=verify_only)


def _chat_images(attachments):
    images = _resolve("normalize_chat_image_attachments")(attachments)
    for image in images:
        image["raw"] = base64.b64decode(image.pop("data_url").split(",", 1)[1], validate=True)
        image["sha256"] = hashlib.sha256(image["raw"]).hexdigest()
    return images


def uploaded_chat_images(*, root, profile, provider_ref, attachments, private_transport,
                         before_upload, verify_only=False, dispatch_guard=None, dispatch_source_check=None):
    """Reuse resource IO; never regenerate an unknown upload or sent intent."""
    if dispatch_guard is not None and dispatch_source_check is None:
        raise ValueError("guarded image upload requires current source verification")
    return _uploaded_resources(root=root, profile=profile, provider_ref=provider_ref,
        attachments=_chat_images(attachments), cache_dir="lark-chat-images", resource="images",
        key_field="image_key", key_pattern=CHAT_IMAGE_KEY_PATTERN,
        read_bytes=lambda image: image["raw"],
        upload_data=lambda _image: {"image_type": "message"}, runner=None,
        private_transport=private_transport, before_upload=before_upload, verify_only=verify_only,
        fence_upload=True, dispatch_guard=dispatch_guard, dispatch_source_check=dispatch_source_check)


def _restore_unstarted_upload(cache, saved):
    if saved is None:
        cache.unlink()
    else:
        _resolve("_write")(cache, saved)


@contextmanager
def _authorize_upload_dispatch(guard, source_check, cache, saved, *, guards_spawn):
    unstarted = False
    try:
        with ExitStack() as authority:
            try:
                authority.enter_context(guard(source_check))
            except (KeyError, OSError, ValueError) as exc:
                unstarted = True
                raise ValueError("original upload authority unavailable") from exc
            try:
                yield
            except OSError as exc:
                # The native guard surrounds Popen only. EMFILE during pipe
                # setup or exec leaves no CLI running. A synchronous runner
                # can instead raise the same error after a provider write.
                unstarted = guards_spawn and exc.errno in (
                    errno.ENOENT, errno.ENOTDIR, errno.EACCES, errno.EPERM, errno.ENOEXEC, errno.EMFILE,
                )
                raise
    finally:
        # The resource lock is still held. Release the authority handles
        # first so restoring a previous rejection can open its temp file.
        if unstarted:
            _restore_unstarted_upload(cache, saved)


def _uploaded_resources(*, root, profile, provider_ref, attachments, cache_dir, resource,
                        key_field, key_pattern, read_bytes, upload_data, runner, private_transport,
                        before_upload, verify_only, fence_upload=False, dispatch_guard=None, dispatch_source_check=None):
    root_fn = _resolve("_root")
    hash_fn = _resolve("_hash")
    read_fn = _resolve("_read")
    write_fn = _resolve("_write")
    lock_file = _resolve("exclusive_file_lock")
    json_object_fn = _resolve("_json_object")
    keys = []
    for attachment in attachments:
        identity = {"profile": profile, "provider_ref": provider_ref,
                    "sha256": attachment["sha256"], "name": attachment["name"], "size": attachment["size"]}
        cache = root_fn(root) / cache_dir / (hash_fn(identity) + ".json")
        with lock_file(cache):
            saved = read_fn(cache) if cache.exists() else None
            if saved is not None:
                if saved.get("identity") != identity:
                    raise ValueError("resource upload identity conflict or acknowledgement unavailable")
                if key_pattern.fullmatch(str(saved.get(key_field, ""))):
                    keys.append(saved[key_field])
                    continue
                # Prior timeouts and missing acknowledgements remain fenced.
                if not (fence_upload and saved == {"identity": identity, "upload_rejected_scope": LARK_APP_SCOPE_NOT_APPLIED}):
                    raise ValueError("resource upload identity conflict or acknowledgement unavailable")
            if verify_only:
                raise ValueError("sent result file resource record unavailable")
            raw = read_bytes(attachment)
            if not before_upload():
                raise ValueError("result file return authority revoked")
            with TemporaryDirectory(prefix="loopx-lark-result-") as temporary:
                cwd = Path(temporary)
                (cwd / "resource").write_bytes(raw)
                args = ["lark-cli", "--profile", profile, "im", resource, "create",
                        "--data", json.dumps(upload_data(attachment)),
                        "--file", "./resource", "--as", "bot", "--format", "json"]
                preview = _call([*args, "--dry-run"], cwd, runner=runner, private_transport=private_transport)
                if preview.get("returncode") != 0:
                    raise ValueError("result file upload preflight unavailable")
                if not before_upload():
                    raise ValueError("result file return authority revoked")
                if fence_upload:
                    write_fn(cache, {"identity": identity, "upload_started": True})
                guard = None
                if dispatch_guard is not None:
                    guard = partial(
                        _authorize_upload_dispatch, dispatch_guard, dispatch_source_check, cache, saved,
                        guards_spawn=getattr(private_transport.runner, "dispatch_guard", False) is True,
                    )
                uploaded = _call(args, cwd, runner=runner, private_transport=private_transport,
                                 dispatch_guard=guard)
                if fence_upload and _image_upload_scope_rejected(uploaded):
                    write_fn(cache, {"identity": identity, "upload_rejected_scope": LARK_APP_SCOPE_NOT_APPLIED})
                    raise ValueError("result file upload unavailable")
                payload = json_object_fn(uploaded.get("stdout"))
                data = payload.get("data")
                key = data.get(key_field) if isinstance(data, dict) else None
                if uploaded.get("returncode") != 0 or payload.get("ok") is False or not key_pattern.fullmatch(str(key or "")):
                    raise ValueError("result file upload unavailable")
            write_fn(cache, {"identity": identity, key_field: key})
            keys.append(key)
    return tuple(keys)


def verify_result_files(*, project, config_path, profile, chat_id, source_message_id, attempt, text,
                        attachments, keys, runner=None, private_transport=None):
    """Verify resources on the recorded attachment post, including split replies."""
    text, file_attempt = _resolve("attachment_reply")(project=project, config_path=config_path, attempt=attempt, text=text)
    return _verify_post_resources(profile=profile, chat_id=chat_id, message_id=file_attempt["message_ref"],
        text=text, attachments=attachments, keys=keys, resource_type="file", source_message_id=source_message_id,
        runner=runner, private_transport=private_transport)


def image_post_matches(
    message: Mapping | None, chat_id: str, text: str, keys: tuple[str, ...], *, bot_ids: tuple[str, str] | None = None,
) -> bool:
    return message is not None and _resolve("invoke_ts_module_export")(
        "packages/loopx-lark/src/markdown-post.ts", "imagePostMatches",
        {"message": message, "chatId": chat_id, "text": text, "imageKeys": keys, "botIds": bot_ids},
    ) is True


def verify_chat_images(*, profile, chat_id, message_id, text, attachments, keys, private_transport, before_read):
    return _verify_post_resources(profile=profile, chat_id=chat_id, message_id=message_id, text=text,
        attachments=attachments, keys=keys, resource_type="image", private_transport=private_transport,
        before_read=before_read)


def _verify_post_resources(*, profile, chat_id, message_id, text, attachments, keys, resource_type,
                           private_transport, source_message_id=None, runner=None, before_read=lambda: True):
    """Resolve keys against one live observation before downloading any bytes."""
    with TemporaryDirectory(prefix="loopx-lark-resource-readback-") as temporary:
        cwd = Path(temporary).resolve()
        if not before_read():
            return {"reply_verified": False, "verification_performed": False, "blocker": "provider_verification_unavailable"}
        result = _call(["lark-cli", "--profile", profile, "im", "+messages-mget",
                        "--message-ids", message_id, "--as", "bot", "--no-reactions", "--format", "json"],
                       cwd, runner=runner, private_transport=private_transport)
        payload = _resolve("_json_object")(result.get("stdout"))
        if result.get("returncode") != 0 or not payload or payload.get("ok", True) is not True:
            return {"reply_verified": False, "verification_performed": False, "blocker": "provider_verification_unavailable"}
        message = _resolve("_message")(payload, message_id) or {}
        params = {"kind": resource_type, "message": message, "chatId": chat_id, "text": text, "keys": keys}
        if resource_type == "file":
            params.update(sourceId=source_message_id, parents=_resolve("reply_parent_observations")(message),
                          names=[attachment["name"] for attachment in attachments])
        resources = _resolve("invoke_ts_module_export")("packages/loopx-lark/src/markdown-post.ts", "postResourceKeys", params)
        if not isinstance(resources, list) or len(resources) != len(attachments):
            return {"reply_verified": False, "verification_performed": True, "blocker": "provider_delivery_mismatch"}
        return _verify_resource_bytes(cwd=cwd, profile=profile, message_id=message_id,
            attachments=_chat_images(attachments) if resource_type == "image" else attachments,
            keys=resources, resource_type=resource_type, runner=runner,
            private_transport=private_transport, before_read=before_read)


def _verify_resource_bytes(*, cwd, profile, message_id, attachments, keys, resource_type, runner,
                           private_transport, before_read=lambda: True):
    for index, (attachment, key) in enumerate(zip(attachments, keys, strict=True)):
        # A suffix keeps lark-cli from inferring one from remote metadata.
        # The fixed local name still belongs to this temporary directory.
        output = f"./resource-{index}.bin"
        if not before_read():
            return {"reply_verified": False, "verification_performed": False, "blocker": "provider_verification_unavailable"}
        result = _call(["lark-cli", "--profile", profile, "im", "+messages-resources-download",
                       "--message-id", message_id, "--file-key", key, "--type", resource_type, "--output", output,
                       "--as", "bot", "--format", "json"], cwd, runner=runner, private_transport=private_transport)
        if result.get("returncode") != 0:
            return {"reply_verified": False, "verification_performed": False, "blocker": "provider_verification_unavailable"}
        path = cwd / output
        if path.is_symlink() or not path.is_file() or path.stat().st_size != attachment["size"]:
            return {"reply_verified": False, "verification_performed": True, "blocker": "provider_delivery_mismatch"}
        # Reuse the host's bounded, regular-file reader. No remote filename
        # or provider-returned destination can choose a filesystem address.
        from ...control_plane.collaboration.result_files import _read_regular

        if hashlib.sha256(_read_regular(path)).hexdigest() != attachment["sha256"]:
            return {"reply_verified": False, "verification_performed": True, "blocker": "provider_delivery_mismatch"}
    return {"reply_verified": True, "verification_performed": True}
