#!/usr/bin/env python3
"""Verify the recorded Lark reply and its attachment without a live provider."""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import TypedDict

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from loopx.extensions.lark.return_files import verify_result_files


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
    reads: list[str | tuple[str, str, str]] = []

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
            target.write_bytes(payload)
            return {"returncode": 0}
        raise AssertionError("readback must not send or upload")

    verify: Callable[..., dict[str, object]] = verify_result_files
    result = verify(
        project=None, config_path=None, profile="fixture", chat_id="oc_fixture",
        source_message_id="om_source", attempt={"message_ref": "om_reply"}, text="Result",
        attachments=[{"name": "result.bin", "size": 3, "sha256": hashlib.sha256(b"abc").hexdigest()}],
        keys=["file_uploaded"], private_transport=SimpleNamespace(cli_bin="fixture", runner=run),
    )
    return (result["reply_verified"], result["verification_performed"], result.get("blocker"), reads)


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
    print("Lark result file readback passed")


if __name__ == "__main__":
    main()
