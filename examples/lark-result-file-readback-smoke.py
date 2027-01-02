#!/usr/bin/env python3
"""Verify Lark reply files and ordered App images without a live provider."""

from __future__ import annotations

import base64
import hashlib
import json
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import TypedDict

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from loopx.extensions.lark.return_files import verify_chat_images, verify_result_files


Read = str | tuple[str, str, str]


def transport(
    message: Mapping[str, object], resources: Mapping[str, bytes], reads: list[Read], *, available: bool = True,
) -> SimpleNamespace:
    def run(args: list[str], cwd: Path, timeout: float) -> dict[str, object]:
        def option(flag: str) -> str:
            return args[args.index(flag) + 1]

        if option("--profile") != "fixture" or option("--as") != "bot":
            raise AssertionError("readback changed the bot identity")
        if "+messages-mget" in args:
            reads.append(option("--message-ids"))
            return {"returncode": 0, "stdout": json.dumps({"ok": available, "data": {"items": [message]}})}
        if "+messages-resources-download" in args:
            reads.append((option("--message-id"), option("--file-key"), option("--type")))
            target = (Path(cwd) / option("--output")).resolve()
            if target.parent != Path(cwd).resolve():
                raise AssertionError("download escaped its temporary directory")
            target.write_bytes(resources[option("--file-key")])
            return {"returncode": 0}
        raise AssertionError("readback must not send or upload")

    return SimpleNamespace(cli_bin="fixture", runner=run)


class Options(TypedDict, total=False):
    parent: str
    payload: bytes
    available: bool


def observe(*, parent: str = "om_source", payload: bytes = b"abc", available: bool = True) -> tuple[object, ...]:
    post = {
        "zh_cn": {"content": [[{"tag": "md", "text": "Result"}]]},
        "files": [{"key": "file_observed", "name": "result.bin"}],
    }
    message = {
        "message_id": "om_reply",
        "chat_id": "oc_fixture",
        "parent_id": parent,
        "msg_type": "post",
        "body": {"content": json.dumps(post)},
    }
    reads: list[Read] = []
    verify: Callable[..., dict[str, object]] = verify_result_files
    result = verify(
        project=None, config_path=None, profile="fixture", chat_id="oc_fixture",
        source_message_id="om_source", attempt={"message_ref": "om_reply"}, text="Result",
        attachments=[{"name": "result.bin", "size": 3, "sha256": hashlib.sha256(b"abc").hexdigest()}],
        keys=["file_uploaded"], private_transport=transport(message, {"file_observed": payload, "file_uploaded": payload}, reads, available=available),
    )
    return (result["reply_verified"], result["verification_performed"], result.get("blocker"), reads)


def check_images() -> None:
    # Two one-pixel GIFs of identical length with different palette entries.
    first = bytes.fromhex("47494638396101000100800000000000ffffff2c00000000010001000002024401003b")
    second = first[:13] + b"\xff" + first[14:]
    keys = ("img_first", "img_second")
    attachments = [
        {"data_url": "data:image/gif;base64," + base64.b64encode(raw).decode("ascii")}
        for raw in (first, second)
    ]
    reads: list[Read] = []
    downloaded: list[Read] = ["om_images", *(("om_images", key, "image") for key in keys)]
    verify: Callable[..., dict[str, object]] = verify_chat_images

    def check(label: str, order: tuple[str, ...], payload: bytes, limit: int,
              expected: tuple[bool, bool, str | None], expected_reads: list[Read]) -> None:
        reads.clear()
        rows = [[{"tag": "md", "text": "Result"}], *[[{"tag": "img", "image_key": key}] for key in order]]
        message = {
            "message_id": "om_images", "chat_id": "oc_fixture", "msg_type": "post",
            "sender": {"sender_type": "app", "id": "fixture"},
            "body": {"content": json.dumps({"zh_cn": {"content": rows}})},
        }
        result = verify(
            profile="fixture", chat_id="oc_fixture", message_id="om_images", text="Result",
            attachments=attachments, keys=keys, before_read=lambda: len(reads) < limit,
            private_transport=transport(message, {"img_first": first, "img_second": payload}, reads),
        )
        actual = result["reply_verified"], result["verification_performed"], result.get("blocker")
        if actual != expected or reads != expected_reads:
            raise AssertionError(f"unexpected image verification or provider reads for {label}")

    mismatch = (False, True, "provider_delivery_mismatch")
    check("reordered images", keys[::-1], second, 3, mismatch, downloaded[:1])
    check("wrong second image", keys, first, 3, mismatch, downloaded)
    check("revoked after first image", keys, second, 2,
          (False, False, "provider_verification_unavailable"), downloaded[:2])
    check("restored read", keys, second, 3, (True, True, None), downloaded)


def main() -> None:
    # The message key can differ from the upload key. Only the former proves delivery.
    downloaded = ["om_reply", ("om_reply", "file_observed", "file")]
    cases: list[tuple[Options, tuple[object, ...]]] = [
        ({}, (True, True, None, downloaded)),
        ({"payload": b"abd"}, (False, True, "provider_delivery_mismatch", downloaded)),
        ({"parent": "om_other"}, (False, True, "provider_delivery_mismatch", ["om_reply"])),
        ({"available": False}, (False, False, "provider_verification_unavailable", ["om_reply"])),
    ]
    for options, expected in cases:
        if observe(**options) != expected:
            raise AssertionError(f"unexpected result or provider reads for {options}")
    check_images()
    print("Lark file and image readback passed")


if __name__ == "__main__":
    main()
