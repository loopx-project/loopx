from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from loopx.extensions.lark import inbox_reactions as inbox_reactions_module
from loopx.extensions.lark.event_inbox import load_lark_event_inbox_config
from loopx.extensions.lark.inbox_reactions import (
    _reconcile_outbound_input_reactions,
    complete_lark_event_inbox_reactions,
    ensure_lark_event_inbox_received_reaction,
    lark_inbox_reaction_receipts,
    mark_lark_event_inbox_processing,
    record_lark_inbox_reaction,
)
from loopx.extensions.lark.inbox_reply import (
    reply_lark_event_inbox,
    send_lark_inbox_message,
    verify_lark_inbox_reply,
)


def _fixture(
    tmp_path: Path,
    *,
    lifecycle: bool = True,
    received_reaction_policy: str | None = None,
) -> tuple[Path, Path, Path]:
    inbox = tmp_path / ".loopx" / "inbox" / "feedback"
    inbox.mkdir(parents=True)
    config = tmp_path / ".loopx" / "config" / "lark-inbox.json"
    config.parent.mkdir(parents=True)
    reply = {
        "enabled": True,
        "sender_profile": "project-review-bot",
        "sender_identity": "bot",
        "bot_display_name": "Project Review Bot",
        "chat_id": "oc_project_review",
    }
    if lifecycle:
        reply.update(
            {
                "received_reaction_emoji": "Get",
                "processing_reaction_emoji": "OnIt",
            }
        )
        if received_reaction_policy is not None:
            reply["received_reaction_policy"] = received_reaction_policy
    else:
        reply["received_reaction_emoji"] = ""
    config.write_text(
        json.dumps(
            {
                "schema_version": "lark_event_inbox_config_v0",
                "enabled": True,
                "inbox_dir": ".loopx/inbox/feedback",
                "capture_scope": "configured_chat_all",
                "reply": reply,
            }
        ),
        encoding="utf-8",
    )
    message_id = "om_reaction_fixture"
    (inbox / f"{message_id}.json").write_text(
        json.dumps(
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt-reaction-fixture",
                "message_id": message_id,
                "create_time": "2026-08-11T00:00:00Z",
                "content": "@Project Review Bot please handle this",
            }
        ),
        encoding="utf-8",
    )
    return config, inbox, tmp_path


class ReactionRunner:
    def __init__(
        self,
        *,
        fail_delete: bool = False,
        reaction_still_present: bool = True,
    ) -> None:
        self.calls: list[list[str]] = []
        self.fail_delete = fail_delete
        self.reaction_still_present = reaction_still_present

    def __call__(self, args: Sequence[str]) -> dict[str, Any]:
        call = list(args)
        self.calls.append(call)
        if "create" in call:
            emoji_payload = json.loads(call[call.index("--data") + 1])
            emoji_type = emoji_payload["reaction_type"]["emoji_type"]
            return {
                "returncode": 0,
                "stdout": json.dumps(
                    {
                        "ok": True,
                        "data": {"reaction_id": f"reaction_{emoji_type}"},
                    }
                ),
                "stderr": "",
            }
        if "delete" in call:
            return {
                "returncode": int(self.fail_delete),
                "stdout": json.dumps({"ok": not self.fail_delete}),
                "stderr": "",
            }
        if "list" in call:
            return {
                "returncode": 0,
                "stdout": json.dumps(
                    {
                        "ok": True,
                        "data": {
                            "items": (
                                [{"reaction_id": "reaction_Get"}]
                                if self.reaction_still_present
                                else []
                            )
                        },
                    }
                ),
                "stderr": "",
            }
        raise AssertionError(call)


def test_outbound_feedback_reuses_journals_without_capturing_or_settling_input(tmp_path):
    config, inbox, project = _fixture(tmp_path)
    settings = json.loads(config.read_text())
    settings["reply"]["received_reaction_policy"] = "retain"
    config.write_text(json.dumps(settings))
    original = (inbox / "om_reaction_fixture.json").read_bytes()
    runner = ReactionRunner()
    target = "om_verified_app_input"
    from concurrent.futures import ThreadPoolExecutor

    def receive(_):
        return _reconcile_outbound_input_reactions(project=project, config_path=config,
            message_id=target, processing=False, complete=False, before_write=lambda: True, runner=runner)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(receive, range(4)))
    assert all(result["ok"] for result in results)
    assert sum(result["created_count"] for result in results) == 1
    assert sum(result["external_writes_performed"] for result in results) == 1
    for processing, complete, created, deleted in ((True, False, 1, 0), (False, True, 0, 1), (False, True, 0, 0)):
        result = _reconcile_outbound_input_reactions(project=project, config_path=config,
            message_id=target, processing=processing, complete=complete,
            before_write=lambda: True, runner=runner)
        assert result["ok"]
        assert (result["created_count"], result["deleted_count"]) == (created, deleted)
        assert result["external_writes_performed"] == bool(created + deleted)
    assert [json.loads(call[call.index("--data") + 1])["reaction_type"]["emoji_type"]
            for call in runner.calls if "create" in call] == ["Get", "OnIt"]
    assert sum("delete" in call for call in runner.calls) == 1
    assert set(lark_inbox_reaction_receipts(inbox=inbox, message_id=target)) == {"received"}
    assert not (inbox / f"{target}.json").exists()
    assert not (inbox / "processed.json").exists()
    assert (inbox / "om_reaction_fixture.json").read_bytes() == original
    assert not lark_inbox_reaction_receipts(inbox=inbox, message_id="om_reaction_fixture")


def test_outbound_feedback_retains_known_write_counts_when_processing_fails(tmp_path):
    config, inbox, project = _fixture(tmp_path)
    settings = json.loads(config.read_text())
    settings["reply"]["received_reaction_policy"] = "retain"
    config.write_text(json.dumps(settings))
    runner = ReactionRunner()

    def fail_processing(args):
        if "create" in args and json.loads(args[args.index("--data") + 1])["reaction_type"]["emoji_type"] == "OnIt":
            return {"returncode": 1}
        return runner(args)

    result = _reconcile_outbound_input_reactions(project=project, config_path=config,
        message_id="om_app_partial_feedback", processing=True, complete=False,
        before_write=lambda: True, runner=fail_processing)
    assert not result["ok"]
    assert result["created_count"] == 1 and result["external_writes_performed"]
    assert set(lark_inbox_reaction_receipts(inbox=inbox, message_id="om_app_partial_feedback")) == {"received"}


def test_outbound_feedback_rechecks_authority_before_creation_and_cleanup(tmp_path):
    config, inbox, project = _fixture(tmp_path)
    settings = json.loads(config.read_text())
    settings["reply"]["received_reaction_policy"] = "retain"
    config.write_text(json.dumps(settings))
    runner = ReactionRunner()
    checks = iter((True, False))
    result = _reconcile_outbound_input_reactions(project=project, config_path=config,
        message_id="om_app_authority", processing=False, complete=False,
        before_write=lambda: next(checks), runner=runner)
    assert not result["ok"] and runner.calls == []
    assert list((inbox / "reactions" / "received-operations").glob("*.json")) == []
    for processing in (False, True):
        assert _reconcile_outbound_input_reactions(project=project, config_path=config,
            message_id="om_app_authority", processing=processing, complete=False,
            before_write=lambda: True, runner=runner)["ok"]
    before = list(runner.calls)
    # Revocation before a terminal effect cannot erase the processing receipt.
    with pytest.raises(ValueError, match="authority"):
        _reconcile_outbound_input_reactions(project=project, config_path=config,
            message_id="om_app_authority", processing=False, complete=True,
            before_write=lambda: False, runner=runner)
    assert runner.calls == before
    assert "processing" in lark_inbox_reaction_receipts(inbox=inbox, message_id="om_app_authority")


@pytest.mark.parametrize("processing", [False, True])
def test_outbound_feedback_retains_an_unknown_provider_write_without_retry(tmp_path, processing):
    config, inbox, project = _fixture(tmp_path)
    settings = json.loads(config.read_text())
    settings["reply"]["received_reaction_policy"] = "retain"
    config.write_text(json.dumps(settings))
    runner = ReactionRunner()
    target = "om_app_lost_receipt"
    if processing:
        assert _reconcile_outbound_input_reactions(project=project, config_path=config,
            message_id=target, processing=False, complete=False,
            before_write=lambda: True, runner=runner)["ok"]
    calls = len(runner.calls)

    def lost_reply(args):
        result = runner(args)
        if "create" in args:
            raise OSError("synthetic response lost after the provider write")
        return result

    for _ in range(2):
        result = _reconcile_outbound_input_reactions(project=project, config_path=config,
            message_id=target, processing=processing, complete=False,
            before_write=lambda: True, runner=lost_reply)
        assert not result["ok"]
    assert len(runner.calls) == calls + 1
    assert not (inbox / f"{target}.json").exists()


def _message_reactions(inbox):
    return lark_inbox_reaction_receipts(
        inbox=inbox,
        message_id="om_reaction_fixture",
    )


def test_received_reaction_boundary_acknowledges_pending_message_once(
    tmp_path: Path,
) -> None:
    config, inbox, project = _fixture(tmp_path)
    created: list[tuple[str, str]] = []

    def create(message_id: str, emoji_type: str) -> str:
        created.append((message_id, emoji_type))
        return "reaction_Get"

    def delete(_message_id: str, _reaction_id: str) -> bool:
        return True

    event = {"message_id": "om_reaction_fixture"}
    first = ensure_lark_event_inbox_received_reaction(
        project=project,
        config_path=config,
        event=event,
        create_reaction=create,
        delete_reaction=delete,
    )
    duplicate = ensure_lark_event_inbox_received_reaction(
        project=project,
        config_path=config,
        event=event,
        create_reaction=create,
        delete_reaction=delete,
    )

    assert first["status"] == "received"
    assert duplicate["status"] == "already_received"
    assert created == [("om_reaction_fixture", "Get")]
    assert (
        _message_reactions(inbox)["received"]["reaction_id"]
        == "reaction_Get"
    )


def test_received_reaction_boundary_is_independent_of_attention_kind(
    tmp_path: Path,
) -> None:
    config, _inbox, project = _fixture(tmp_path)
    created: list[tuple[str, str]] = []

    result = ensure_lark_event_inbox_received_reaction(
        project=project,
        config_path=config,
        event={
            "message_id": "om_reaction_fixture",
            "mentions": [{"name": "Another Bot"}],
        },
        create_reaction=lambda message_id, emoji_type: (
            created.append((message_id, emoji_type)) or "reaction_Get"
        ),
        delete_reaction=lambda _message_id, _reaction_id: True,
    )

    assert result["status"] == "received"
    assert result["captured_pending"] is True
    assert created == [("om_reaction_fixture", "Get")]


def test_received_reaction_boundary_does_not_react_after_settlement(
    tmp_path: Path,
) -> None:
    config, inbox, project = _fixture(tmp_path)
    (inbox / "processed.json").write_text(
        json.dumps(
            {
                "schema_version": "lark_event_inbox_processed_v0",
                "message_ids": ["om_reaction_fixture"],
            }
        ),
        encoding="utf-8",
    )
    created: list[tuple[str, str]] = []

    result = ensure_lark_event_inbox_received_reaction(
        project=project,
        config_path=config,
        event={
            "message_id": "om_reaction_fixture",
            "mentions": [{"name": "Project Review Bot"}],
        },
        create_reaction=lambda message_id, emoji_type: (
            created.append((message_id, emoji_type)) or "reaction_Get"
        ),
        delete_reaction=lambda _message_id, _reaction_id: True,
    )

    assert result["status"] == "already_settled"
    assert result["external_writes_performed"] is False
    assert created == []


def test_received_reaction_receipt_failure_reports_provider_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, _inbox, project = _fixture(tmp_path)
    real_record = inbox_reactions_module.record_lark_inbox_reaction
    monkeypatch.setattr(
        "loopx.extensions.lark.inbox_reactions.record_lark_inbox_reaction",
        lambda **_kwargs: (_ for _ in ()).throw(OSError("fixture receipt failure")),
    )

    result = ensure_lark_event_inbox_received_reaction(
        project=project,
        config_path=config,
        event={
            "message_id": "om_reaction_fixture",
            "mentions": [{"name": "Project Review Bot"}],
        },
        create_reaction=lambda _message_id, _emoji_type: "reaction_Get",
        delete_reaction=lambda _message_id, _reaction_id: True,
    )

    assert result["status"] == "receipt_failed"
    assert result["blocker"] == "lark_inbox_received_reaction_receipt_failed"
    assert result["created_count"] == 1
    assert result["external_writes_performed"] is True
    monkeypatch.setattr(
        "loopx.extensions.lark.inbox_reactions.record_lark_inbox_reaction",
        real_record,
    )
    created: list[tuple[str, str]] = []
    recovered = ensure_lark_event_inbox_received_reaction(
        project=project,
        config_path=config,
        event={"message_id": "om_reaction_fixture"},
        create_reaction=lambda message_id, emoji_type: (
            created.append((message_id, emoji_type)) or "reaction_duplicate"
        ),
        delete_reaction=lambda _message_id, _reaction_id: True,
    )

    assert recovered["status"] == "receipt_recovered"
    assert recovered["external_writes_performed"] is False
    assert created == []


def test_received_reaction_uncertain_operation_never_repeats_provider_create(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, _inbox, project = _fixture(tmp_path)
    real_write = inbox_reactions_module._write_reaction_creation_operation
    write_count = 0

    def fail_created_receipt(**kwargs: object) -> None:
        nonlocal write_count
        write_count += 1
        if write_count == 2:
            raise OSError("fixture operation receipt failure")
        real_write(**kwargs)

    monkeypatch.setattr(
        inbox_reactions_module,
        "_write_reaction_creation_operation",
        fail_created_receipt,
    )
    created: list[tuple[str, str]] = []
    first = ensure_lark_event_inbox_received_reaction(
        project=project,
        config_path=config,
        event={"message_id": "om_reaction_fixture"},
        create_reaction=lambda message_id, emoji_type: (
            created.append((message_id, emoji_type)) or "reaction_Get"
        ),
        delete_reaction=lambda _message_id, _reaction_id: False,
    )
    second = ensure_lark_event_inbox_received_reaction(
        project=project,
        config_path=config,
        event={"message_id": "om_reaction_fixture"},
        create_reaction=lambda message_id, emoji_type: (
            created.append((message_id, emoji_type)) or "reaction_duplicate"
        ),
        delete_reaction=lambda _message_id, _reaction_id: False,
    )

    assert first["status"] == "operation_receipt_failed"
    assert first["blocker"] == "lark_inbox_received_reaction_provider_outcome_uncertain"
    assert second["status"] == "provider_outcome_uncertain"
    assert second["external_writes_performed"] is False
    assert created == [("om_reaction_fixture", "Get")]


class ReplyRunner:
    def __init__(
        self,
        *,
        matching_readback: bool = True,
        fail_reaction_delete: bool = False,
        readback_text: str | None = None,
        readback_mentions: list[dict[str, Any]] | None = None,
        include_mentioned_member: bool = True,
        member_bucket: str = "users",
        member_read_denied: bool = False,
        auth_failures: int = 0,
        send_message_id: str | None = "om_reply_fixture",
    ) -> None:
        self.calls: list[list[str]] = []
        self.matching_readback = matching_readback
        self.fail_reaction_delete = fail_reaction_delete
        self.readback_text = readback_text
        self.readback_mentions = readback_mentions
        self.include_mentioned_member = include_mentioned_member
        self.member_bucket = member_bucket
        self.member_read_denied = member_read_denied
        self.auth_failures = auth_failures
        self.send_message_id = send_message_id

    def __call__(self, args: Sequence[str]) -> dict[str, Any]:
        call = list(args)
        self.calls.append(call)
        if call[3:6] == ["auth", "status", "--verify"]:
            if self.auth_failures:
                self.auth_failures -= 1
                return {
                    "returncode": 0,
                    "stdout": json.dumps(
                        {
                            "identities": {
                                "bot": {
                                    "available": False,
                                    "verified": False,
                                    "status": "verify_failed",
                                }
                            }
                        }
                    ),
                    "stderr": "",
                }
            return {
                "returncode": 0,
                "stdout": json.dumps(
                    {
                        "identities": {
                            "bot": {
                                "available": True,
                                "verified": True,
                                "appName": "Project Review Bot",
                            }
                        }
                    }
                ),
                "stderr": "",
            }
        if call[3:6] == ["im", "chats", "get"]:
            return {"returncode": 0, "stdout": "{}", "stderr": ""}
        if "+chat-members-list" in call:
            if self.member_read_denied:
                return {"returncode": 1, "stdout": "", "stderr": "missing_scope"}
            return {
                "returncode": 0,
                "stdout": json.dumps(
                    {
                        "ok": True,
                        "data": {
                            self.member_bucket: [
                                {
                                    "app_id": "cli_public_reviewer",
                                    "member_id": (
                                        "ou_public_reviewer"
                                        if self.include_mentioned_member
                                        else "ou_someone_else"
                                    ),
                                }
                            ]
                        },
                    }
                ),
                "stderr": "",
            }
        if "+messages-reply" in call or "+messages-send" in call:
            if "--dry-run" in call:
                reply_text = call[call.index("--text") + 1]
                return {
                    "returncode": 0,
                    "stdout": json.dumps(
                        {
                            "data": {
                                "api": [
                                    {
                                        "body": {
                                            "content": json.dumps(
                                                {"text": reply_text},
                                                ensure_ascii=False,
                                            )
                                        }
                                    }
                                ]
                            }
                        },
                        ensure_ascii=False,
                    ),
                    "stderr": "",
                }
            return {
                "returncode": 0,
                "stdout": json.dumps(
                    {"message_id": self.send_message_id}
                    if self.send_message_id is not None
                    else {}
                ),
                "stderr": "",
            }
        if "+messages-mget" in call:
            message: dict[str, Any] = {
                "message_id": "om_reply_fixture",
                "chat_id": "oc_project_review",
                "content": (
                    self.readback_text
                    if self.readback_text is not None
                    else "处理完成"
                    if self.matching_readback
                    else "provider returned different text"
                ),
            }
            if self.readback_mentions is not None:
                message["mentions"] = self.readback_mentions
            return {
                "returncode": 0,
                "stdout": json.dumps(
                    {"items": [message]},
                    ensure_ascii=False,
                ),
                "stderr": "",
            }
        if "reactions" in call and "delete" in call:
            return {
                "returncode": int(self.fail_reaction_delete),
                "stdout": json.dumps({"ok": not self.fail_reaction_delete}),
                "stderr": "",
            }
        if "reactions" in call and "list" in call:
            return {
                "returncode": 0,
                "stdout": json.dumps(
                    {
                        "ok": True,
                        "data": {
                            "items": (
                                [{"reaction_id": "reaction_OnIt"}]
                                if self.fail_reaction_delete
                                else []
                            )
                        },
                    }
                ),
                "stderr": "",
            }
        raise AssertionError(call)


def _record_received_reaction(inbox, *, phase, reaction_id, emoji_type):
    return record_lark_inbox_reaction(
        inbox=inbox,
        message_id="om_reaction_fixture",
        phase=phase,
        reaction_id=reaction_id,
        emoji_type=emoji_type,
    )


def _mark_message_processing(project, config, *, runner):
    return mark_lark_event_inbox_processing(
        project=project,
        config_path=config,
        message_id="om_reaction_fixture",
        execute=True,
        runner=runner,
    )


def test_default_policy_retains_received_reaction_through_processing_and_completion(
    tmp_path: Path,
) -> None:
    config, inbox, project = _fixture(tmp_path)
    _record_received_reaction(inbox, phase="received", reaction_id="reaction_Get", emoji_type="Get")
    proc_runner = ReactionRunner()
    proc = _mark_message_processing(project, config, runner=proc_runner)
    assert proc["ok"] is True
    assert proc["created_count"] == 1
    assert proc["deleted_count"] == 0
    assert set(_message_reactions(inbox)) == {"received", "processing"}

    done_runner = ReactionRunner()
    done = complete_lark_event_inbox_reactions(
        project=project,
        config_path=config,
        message_id="om_reaction_fixture",
        execute=True,
        runner=done_runner,
    )
    assert done["ok"] is True
    assert done["deleted_count"] == 1
    assert set(_message_reactions(inbox)) == {"received"}


def test_processing_replaces_received_reaction(tmp_path: Path) -> None:
    config, inbox, project = _fixture(tmp_path, received_reaction_policy="transient")
    _record_received_reaction(inbox, phase="received", reaction_id="reaction_Get", emoji_type="Get")
    runner = ReactionRunner()

    result = _mark_message_processing(project, config, runner=runner)

    assert result["ok"] is True
    assert result["status"] == "processing"
    assert result["created_count"] == 1
    assert result["deleted_count"] == 1
    assert ["create" in call for call in runner.calls] == [True, False]
    assert runner.calls[1][runner.calls[1].index("--reaction-id") + 1] == (
        "reaction_Get"
    )
    assert _message_reactions(inbox) == {
        "processing": {
            "reaction_id": "reaction_OnIt",
            "emoji_type": "OnIt",
        }
    }


def test_processing_delete_failure_is_retryable(tmp_path: Path) -> None:
    config, inbox, project = _fixture(tmp_path, received_reaction_policy="transient")
    _record_received_reaction(inbox, phase="received", reaction_id="reaction_Get", emoji_type="Get")
    failed_runner = ReactionRunner(fail_delete=True)

    failed = _mark_message_processing(project, config, runner=failed_runner)

    assert failed["ok"] is False
    assert failed["status"] == "cleanup_pending"
    assert failed["blocker"] == "lark_inbox_received_reaction_delete_failed"
    assert set(
        _message_reactions(inbox)
    ) == {"received", "processing"}

    retry_runner = ReactionRunner()
    retried = _mark_message_processing(project, config, runner=retry_runner)

    assert retried["ok"] is True
    assert retried["created_count"] == 0
    assert len(retry_runner.calls) == 1
    assert "delete" in retry_runner.calls[0]


def test_delete_retry_accepts_already_absent_reaction(tmp_path: Path) -> None:
    config, inbox, project = _fixture(tmp_path, received_reaction_policy="transient")
    _record_received_reaction(inbox, phase="received", reaction_id="reaction_Get", emoji_type="Get")
    runner = ReactionRunner(
        fail_delete=True,
        reaction_still_present=False,
    )

    result = _mark_message_processing(project, config, runner=runner)

    assert result["ok"] is True
    assert result["status"] == "processing"
    assert any("list" in call for call in runner.calls)
    assert set(
        _message_reactions(inbox)
    ) == {"processing"}


def test_completion_removes_only_recorded_bot_reactions(tmp_path: Path) -> None:
    config, inbox, project = _fixture(tmp_path, received_reaction_policy="transient")
    for phase, reaction_id, emoji_type in (
        ("received", "reaction_Get", "Get"),
        ("processing", "reaction_OnIt", "OnIt"),
    ):
        _record_received_reaction(inbox, phase=phase, reaction_id=reaction_id, emoji_type=emoji_type)
    runner = ReactionRunner()

    result = complete_lark_event_inbox_reactions(
        project=project,
        config_path=config,
        message_id="om_reaction_fixture",
        execute=True,
        runner=runner,
    )

    assert result["ok"] is True
    assert result["status"] == "completed"
    assert result["deleted_count"] == 2
    assert all("delete" in call for call in runner.calls)
    assert {call[call.index("--reaction-id") + 1] for call in runner.calls} == {
        "reaction_Get",
        "reaction_OnIt",
    }
    assert (
        _message_reactions(inbox)
        == {}
    )


def test_lifecycle_is_quiet_when_not_configured(tmp_path: Path) -> None:
    config, _, project = _fixture(tmp_path, lifecycle=False)
    runner = ReactionRunner()

    result = _mark_message_processing(project, config, runner=runner)

    assert result["ok"] is True
    assert result["status"] == "not_configured"
    assert result["external_writes_performed"] is False
    assert runner.calls == []


def _reply_to_received_message(project, config, *, text, execute, runner):
    return reply_lark_event_inbox(
        project=project,
        config_path=config,
        message_id="om_reaction_fixture",
        text=text,
        execute=execute,
        runner=runner,
    )


def _reply_to_fixture_message(project, config, runner):
    return _reply_to_received_message(project, config, text="处理完成", execute=True, runner=runner)


def test_verified_reply_removes_processing_reaction(tmp_path: Path) -> None:
    config, inbox, project = _fixture(tmp_path)
    _record_received_reaction(inbox, phase="processing", reaction_id="reaction_OnIt", emoji_type="OnIt")
    runner = ReplyRunner()

    result = _reply_to_fixture_message(project, config, runner)

    assert result["ok"] is True
    assert result["status"] == "sent_verified"
    assert result["reply_verified"] is True
    assert result["reaction_cleanup_verified"] is True
    assert result["placement"] == "source_thread"
    delete_call = next(call for call in runner.calls if "delete" in call)
    assert delete_call[delete_call.index("--reaction-id") + 1] == ("reaction_OnIt")
    assert (
        _message_reactions(inbox)
        == {}
    )


def test_reply_preview_uses_the_canonical_topic_in_one_outbound_call(tmp_path, monkeypatch):
    from loopx.extensions.lark import outbound

    config, inbox, project = _fixture(tmp_path, lifecycle=False)
    settings = json.loads(config.read_text())
    settings["reply"]["placement_policy"] = "source_context"
    config.write_text(json.dumps(settings))
    canonical = inbox / "om_reaction_fixture.json"
    legacy = inbox / "old.json"
    legacy.write_bytes(canonical.read_bytes())
    event = json.loads(canonical.read_text())
    canonical.write_text(json.dumps({**event, "chat_type": "group", "thread_id": "omt_topic"}))
    # An ACK affects pending reactions, not the source needed for reply readback.
    (inbox / "processed.json").write_text(json.dumps({"message_ids": [event["message_id"]]}))
    calls = []
    invoke = outbound._call_ts_outbound

    def record(payload):
        calls.append(payload)
        return invoke(payload)

    monkeypatch.setattr(outbound, "_call_ts_outbound", record)
    runner = ReplyRunner()
    result = _reply_to_received_message(project, config, text="已处理 🚀", execute=False, runner=runner)
    assert result["status"] == "preview_ready"
    assert result["placement"] == "source_thread"
    assert not runner.calls
    assert len(calls) == 1
    assert event["content"] not in json.dumps(calls, ensure_ascii=False)

    canonical.unlink()
    fallback = _reply_to_received_message(project, config, text="已处理 🚀", execute=False, runner=runner)
    assert fallback["placement"] == "chat_root"


def test_source_context_reply_uses_chat_root_for_top_level_message(
    tmp_path: Path,
) -> None:
    config, _, project = _fixture(tmp_path, lifecycle=False)
    payload = json.loads(config.read_text(encoding="utf-8"))
    payload["reply"].update(
        {
            "placement_policy": "source_context",
            "editorial_style": "bullet_points_preferred",
        }
    )
    config.write_text(json.dumps(payload), encoding="utf-8")
    runner = ReplyRunner(readback_text="进展：\n- 第一项\n- 第二项")

    result = _reply_to_received_message(project, config, text="进展：\n- 第一项\n- 第二项", execute=True, runner=runner)

    assert result["ok"] is True
    assert result["format_preflight_passed"] is True
    assert result["provider_preview_verified"] is True
    assert result["placement"] == "chat_root"
    preview_call = next(call for call in runner.calls if "--dry-run" in call)
    assert preview_call[preview_call.index("--text") + 1] == (
        "进展：\n- 第一项\n- 第二项"
    )
    send_call = next(
        call
        for call in runner.calls
        if "+messages-send" in call and "--dry-run" not in call
    )
    assert "--reply-in-thread" not in send_call
    assert send_call[send_call.index("--chat-id") + 1] == "oc_project_review"
    assert send_call[send_call.index("--text") + 1] == "进展：\n- 第一项\n- 第二项"


def test_source_context_reply_stays_in_existing_topic(tmp_path: Path) -> None:
    config, inbox, project = _fixture(tmp_path, lifecycle=False)
    payload = json.loads(config.read_text(encoding="utf-8"))
    payload["reply"]["placement_policy"] = "source_context"
    config.write_text(json.dumps(payload), encoding="utf-8")
    event_path = inbox / "om_reaction_fixture.json"
    event = json.loads(event_path.read_text(encoding="utf-8"))
    event["parent_id"] = "om_topic_root_fixture"
    event["root_id"] = "om_topic_root_fixture"
    event_path.write_text(json.dumps(event), encoding="utf-8")
    runner = ReplyRunner()

    result = _reply_to_fixture_message(project, config, runner)

    assert result["ok"] is True
    assert result["placement"] == "source_thread"
    send_call = next(call for call in runner.calls if "+messages-reply" in call)
    assert "--reply-in-thread" in send_call
    assert not any("+messages-send" in call for call in runner.calls)


def test_reply_preview_verifies_provider_without_writing(tmp_path: Path) -> None:
    config, _, project = _fixture(tmp_path, lifecycle=False)
    runner = ReplyRunner(readback_text="line one\nline two")

    result = reply_lark_event_inbox(
        project=project,
        config_path=config,
        message_id="om_reaction_fixture",
        text="line one\nline two",
        execute=False,
        provider_preflight=True,
        runner=runner,
    )

    assert result["ok"] is True
    assert result["status"] == "preview_ready"
    assert result["external_write_performed"] is False
    assert result["sender_identity_verified"] is True
    assert result["sender_chat_membership_verified"] is True
    assert result["provider_preview_performed"] is True
    assert result["provider_preview_verified"] is True
    provider_calls = [
        call
        for call in runner.calls
        if "+messages-reply" in call or "+messages-send" in call
    ]
    assert len(provider_calls) == 1
    assert "--dry-run" in provider_calls[0]


def test_reply_retries_transient_bot_identity_verification(tmp_path: Path) -> None:
    config, _, project = _fixture(tmp_path, lifecycle=False)
    runner = ReplyRunner(auth_failures=1)

    result = _reply_to_fixture_message(project, config, runner)

    assert result["ok"] is True
    assert result["status"] == "sent_verified"
    auth_calls = [
        call for call in runner.calls if call[3:6] == ["auth", "status", "--verify"]
    ]
    assert len(auth_calls) == 2


def test_reply_fails_closed_after_bounded_bot_identity_retries(
    tmp_path: Path,
) -> None:
    config, _, project = _fixture(tmp_path, lifecycle=False)
    runner = ReplyRunner(auth_failures=3)

    result = _reply_to_fixture_message(project, config, runner)

    assert result["ok"] is False
    assert result["status"] == "gate_required"
    assert result["blocker"] == "lark_inbox_reply_sender_identity_mismatch"
    auth_calls = [
        call for call in runner.calls if call[3:6] == ["auth", "status", "--verify"]
    ]
    assert len(auth_calls) == 3
    assert not any(
        "+messages-send" in call or "+messages-reply" in call for call in runner.calls
    )


def test_reply_does_not_retry_permanent_bot_identity_mismatch(
    tmp_path: Path,
) -> None:
    config, _, project = _fixture(tmp_path, lifecycle=False)
    runner = ReplyRunner()

    def mismatched_name(args: Sequence[str]) -> dict[str, Any]:
        result = runner(args)
        if list(args)[3:6] == ["auth", "status", "--verify"]:
            payload = json.loads(result["stdout"])
            payload["identities"]["bot"]["appName"] = "Another Bot"
            result["stdout"] = json.dumps(payload)
        return result

    result = _reply_to_received_message(project, config, text="处理完成", execute=True, runner=mismatched_name)

    assert result["ok"] is False
    assert result["blocker"] == "lark_inbox_reply_sender_identity_mismatch"
    auth_calls = [
        call for call in runner.calls if call[3:6] == ["auth", "status", "--verify"]
    ]
    assert len(auth_calls) == 1


def test_reply_rejects_literal_backslash_n_before_provider(tmp_path: Path) -> None:
    config, _, project = _fixture(tmp_path, lifecycle=False)
    runner = ReplyRunner()

    try:
        _reply_to_received_message(project, config, text=r"status:\n- first\n- second", execute=False, runner=runner)
    except ValueError as exc:
        assert "literal backslash-n" in str(exc)
    else:
        raise AssertionError("literal backslash-n must fail before provider calls")
    assert runner.calls == []


def test_reply_rejects_literal_notification_mention_before_provider(
    tmp_path: Path,
) -> None:
    config, _, project = _fixture(tmp_path, lifecycle=False)
    runner = ReplyRunner()

    try:
        _reply_to_received_message(project, config, text="@PublicReviewer please review", execute=False, runner=runner)
    except ValueError as exc:
        assert "structured <at ...> node" in str(exc)
    else:
        raise AssertionError(
            "literal notification mention must fail before provider calls"
        )
    assert runner.calls == []


def test_multiline_readback_must_preserve_line_structure(tmp_path: Path) -> None:
    config, _, project = _fixture(tmp_path, lifecycle=False)
    runner = ReplyRunner(readback_text="line one line two")

    result = _reply_to_received_message(project, config, text="line one\nline two", execute=True, runner=runner)

    assert result["ok"] is False
    assert result["status"] == "sent_unverified"
    assert result["provider_preview_verified"] is True
    assert result["reply_verified"] is False


def test_unverified_reply_records_private_locator_and_read_only_recovery(
    tmp_path: Path,
) -> None:
    config, _, project = _fixture(tmp_path, lifecycle=False)
    attempts: list[dict[str, str]] = []
    first_runner = ReplyRunner(matching_readback=False)

    sent = reply_lark_event_inbox(
        project=project,
        config_path=config,
        message_id="om_reaction_fixture",
        text="处理完成",
        execute=True,
        runner=first_runner,
        delivery_attempt_recorder=attempts.append,
    )

    assert sent["status"] == "sent_unverified"
    assert attempts == [
        {
            "schema_version": "manager_return_delivery_attempt_v0",
            "provider": "lark",
            "message_ref": "om_reply_fixture",
            "intent_digest": attempts[0]["intent_digest"],
            "provider_receipt": sent["idempotency_key"],
        }
    ]
    assert attempts[0]["intent_digest"].startswith("sha256:")
    assert "message_ref" not in sent

    recovery_runner = ReplyRunner()
    recovered = verify_lark_inbox_reply(
        project=project,
        config_path=config,
        message_id="om_reaction_fixture",
        text="处理完成",
        attempt=attempts[0],
        runner=recovery_runner,
    )

    assert recovered["reply_verified"] is True
    assert recovered["verification_performed"] is True
    assert not any(
        "+messages-send" in call or "+messages-reply" in call
        for call in recovery_runner.calls
    )


def test_a_send_that_reports_no_message_id_records_its_intent(
    tmp_path: Path,
) -> None:
    """A provider write without a message id must still leave a record.

    Nothing can read back a send that reported no message id, so without the
    record a retry has no evidence a write happened and posts the same text
    again. The recorded intent is what stops that, and no readback is attempted
    because there is no message id to key it on.
    """

    config, _, project = _fixture(tmp_path, lifecycle=False)
    attempts: list[dict[str, str]] = []
    runner = ReplyRunner(send_message_id=None)

    sent = reply_lark_event_inbox(
        project=project,
        config_path=config,
        message_id="om_reaction_fixture",
        text="处理完成",
        execute=True,
        runner=runner,
        delivery_attempt_recorder=attempts.append,
    )

    assert sent["status"] == "sent_unverified"
    assert sent["external_write_performed"] is True
    assert sent["reply_verified"] is False
    assert sent["blocker"] == "lark_inbox_reply_not_verified"
    assert attempts == [
        {
            "schema_version": "manager_return_delivery_attempt_v0",
            "provider": "lark",
            # The provider supplied no message id, so the locator is absent
            # rather than an invalid empty string the canonical contract would
            # reject: the attempt records the write, not a readback target.
            "message_ref": None,
            "intent_digest": attempts[0]["intent_digest"],
            "provider_receipt": sent["idempotency_key"],
        }
    ]
    assert attempts[0]["intent_digest"].startswith("sha256:")
    assert not any("+messages-mget" in call for call in runner.calls)


def test_read_only_recovery_rejects_changed_intent_without_provider_call(
    tmp_path: Path,
) -> None:
    config, _, project = _fixture(tmp_path, lifecycle=False)
    runner = ReplyRunner()
    result = verify_lark_inbox_reply(
        project=project,
        config_path=config,
        message_id="om_reaction_fixture",
        text="different result",
        attempt={
            "schema_version": "manager_return_delivery_attempt_v0",
            "provider": "lark",
            "message_ref": "om_reply_fixture",
            "intent_digest": "sha256:" + "a" * 64,
            "provider_receipt": "sha256:" + "b" * 64,
        },
        runner=runner,
    )

    assert result["reply_verified"] is False
    assert result["verification_performed"] is True
    assert result["blocker"] == "provider_delivery_intent_conflict"
    assert runner.calls == []


def test_reply_fails_closed_after_send_when_locator_persistence_fails(
    tmp_path: Path,
) -> None:
    config, _, project = _fixture(tmp_path, lifecycle=False)
    runner = ReplyRunner()

    result = reply_lark_event_inbox(
        project=project,
        config_path=config,
        message_id="om_reaction_fixture",
        text="处理完成",
        execute=True,
        runner=runner,
        delivery_attempt_recorder=lambda _attempt: (_ for _ in ()).throw(
            OSError("synthetic private persistence failure")
        ),
    )

    assert result["external_write_performed"] is True
    assert result["reply_verified"] is False
    assert result["blocker"] == "lark_inbox_reply_delivery_attempt_not_persisted"
    assert sum("+messages-reply" in call and "--dry-run" not in call for call in runner.calls) == 1
    assert not any("+messages-mget" in call for call in runner.calls)


def test_verified_reply_accepts_provider_token_or_rendered_mention_name(
    tmp_path: Path,
) -> None:
    config, _, project = _fixture(tmp_path, lifecycle=False)
    for readback_text in (
        "@_user_1 please review",
        "@Public Reviewer please review",
    ):
        runner = ReplyRunner(
            readback_text=readback_text,
            readback_mentions=[
                {
                    "key": "@_user_1",
                    "name": "Public Reviewer",
                    "id": {"open_id": "ou_public_reviewer"},
                }
            ],
        )

        result = _reply_to_received_message(
            project,
            config,
            text='<at open_id="ou_public_reviewer">Public Reviewer</at> please review',
            execute=True,
            runner=runner,
        )

        assert result["ok"] is True
        assert result["status"] == "sent_verified"
        assert result["reply_verified"] is True


def test_rendered_mention_name_does_not_override_identity_mismatch(
    tmp_path: Path,
) -> None:
    config, _, project = _fixture(tmp_path, lifecycle=False)
    runner = ReplyRunner(
        readback_text="@Public Reviewer please review",
        readback_mentions=[
            {
                "key": "@_user_1",
                "name": "Public Reviewer",
                "id": {"open_id": "ou_different_reviewer"},
            }
        ],
    )

    result = _reply_to_received_message(
        project,
        config,
        text='<at open_id="ou_public_reviewer">Public Reviewer</at> please review',
        execute=True,
        runner=runner,
    )

    assert result["ok"] is False
    assert result["status"] == "sent_unverified"
    assert result["reply_verified"] is False


def test_structured_mention_requires_exact_chat_member_before_send(
    tmp_path: Path,
) -> None:
    config, _, project = _fixture(tmp_path, lifecycle=False)
    runner = ReplyRunner(include_mentioned_member=False)

    result = _reply_to_received_message(
        project,
        config,
        text='<at open_id="ou_public_reviewer">Public Reviewer</at> please review',
        execute=True,
        runner=runner,
    )

    assert result["ok"] is False
    assert result["status"] == "gate_required"
    assert result["blocker"] == "lark_inbox_reply_mention_identity_unresolved"
    assert not any(
        "+messages-send" in call or "+messages-reply" in call for call in runner.calls
    )


@pytest.mark.parametrize("reply", [
    {"ok": False, "data": {"users": [{"member_id": "ou_public_reviewer"}]}},
    {"data": {"users": [{"member_id": "ou_other", "inviter": {"open_id": "ou_public_reviewer"}}]}},
    {"data": {"users": [{"union_id": "ou_public_reviewer"}]}},
])
def test_unproven_mention_stops_before_preview_or_write(tmp_path, reply):
    config, _, project = _fixture(tmp_path, lifecycle=False)
    runner = ReplyRunner()

    def transport(args):
        if "+chat-members-list" in args:
            return {"returncode": 0, "stdout": json.dumps(reply)}
        return runner(args)

    result = send_lark_inbox_message(project=project, config_path=config,
        text='<at user_id="ou_public_reviewer">Reviewer</at> please review',
        content_format="markdown", execute=True, runner=transport)
    assert result["blocker"] == "lark_outbound_message_mention_identity_unresolved"
    assert result["content_format"] == "text"
    assert not any("+messages-send" in call for call in runner.calls)


@pytest.mark.parametrize("revoked", [True, False])
def test_mentioned_retry_and_recovery_require_current_membership(tmp_path, revoked, monkeypatch):
    from loopx.extensions import ts_runtime

    config, _, project = _fixture(tmp_path, lifecycle=False)
    runner = ReplyRunner(readback_text="@_user_1 please review", readback_mentions=[
        {"key": "@_user_1", "id": "ou_public_reviewer", "name": "Reviewer"},
    ])
    calls, attempts, writes = [], [], []
    invoke = ts_runtime.call_ts_extension_host

    def record(method, params, **kwargs):
        if params["exportName"] == "outboundRpcDispatch":
            calls.append(params["payload"]["op"])
        return invoke(method, params, **kwargs)

    def transport(args):
        response = runner(args)
        if "+messages-reply" in args and "--dry-run" not in args:
            writes.append(args)
            if len(writes) == 1:
                runner.include_mentioned_member = not revoked
                return {"returncode": 1, "timed_out": True}
        return response

    monkeypatch.setattr(ts_runtime, "call_ts_extension_host", record)
    request = dict(project=project, config_path=config, message_id="om_reaction_fixture",
                   text='<at user_id="ou_public_reviewer">Reviewer</at>  please review', runner=transport)
    preview = reply_lark_event_inbox(**request, content_format="markdown")
    assert preview["content_format"] == "text" and calls == ["prepare_reply"]
    calls.clear()
    result = reply_lark_event_inbox(**request, content_format="markdown", execute=True,
        before_send=lambda _: {"continue_delivery": True}, recover_ambiguous_send=True,
        delivery_attempt_recorder=attempts.append)
    assert calls == ["prepare_reply", "verify_mentions", "verify_mentions"]
    assert result["idempotency_key"] == preview["idempotency_key"]
    assert writes[0][writes[0].index("--idempotency-key") + 1] == "loopx-" + preview["idempotency_key"][7:39]
    if revoked:
        assert len(writes) == 1 and not attempts
        assert result["external_write_performed"] is None and not result["reply_verified"]
        return
    assert len(writes) == 2 and writes[0] == writes[1] and result["reply_verified"]
    for available in (True, False):
        runner.include_mentioned_member = available
        calls.clear()
        recovered = verify_lark_inbox_reply(**request, attempt=attempts[0])
        assert recovered["reply_verified"] is available
        assert calls == ["prepare_reply", "verify_mentions"]
        assert len(writes) == 2


def test_structured_mention_queries_the_declared_member_identity_kind(
    tmp_path: Path,
) -> None:
    config, _, project = _fixture(tmp_path, lifecycle=False)
    runner = ReplyRunner(
        readback_text="@_user_1 please review",
        readback_mentions=[
            {
                "key": "@_user_1",
                "name": "Public Reviewer",
                "id": {"open_id": "ou_public_reviewer"},
            }
        ],
    )

    result = send_lark_inbox_message(
        project=project,
        config_path=config,
        text='<at open_id="ou_public_reviewer">Public Reviewer</at> please review',
        execute=True,
        runner=runner,
    )

    assert result["ok"] is True
    member_call = next(call for call in runner.calls if "+chat-members-list" in call)
    assert member_call[member_call.index("--member-id-type") + 1] == "open_id"


@pytest.mark.parametrize("placement", ["reply", "chat_root"])
@pytest.mark.parametrize("member_read_denied", [False, True])
@pytest.mark.parametrize("member_bucket", ["users", "bots"])
@pytest.mark.parametrize(
    "readback_id", ["ou_public_reviewer", "cli_public_reviewer", "cli_unrelated"]
)
def test_bot_mention_uses_bot_member_bucket_without_bypassing_scope(
    tmp_path: Path,
    placement: str,
    member_read_denied: bool,
    readback_id: str,
    member_bucket: str,
) -> None:
    config, _, project = _fixture(tmp_path, lifecycle=False)
    runner = ReplyRunner(
        member_bucket=member_bucket,
        member_read_denied=member_read_denied,
        readback_text="@_user_1 please review",
        readback_mentions=[
            {
                "key": "@_user_1",
                "name": "Public Reviewer",
                "id": readback_id,
            }
        ],
    )
    kwargs = dict(
        project=project,
        config_path=config,
        text='<at open_id="ou_public_reviewer">Public Reviewer</at> please review',
        execute=True,
        runner=runner,
    )
    result = (
        reply_lark_event_inbox(message_id="om_reaction_fixture", **kwargs)
        if placement == "reply"
        else send_lark_inbox_message(**kwargs)
    )

    member_call = next(call for call in runner.calls if "+chat-members-list" in call)
    assert member_call[member_call.index("--member-types") + 1] == "user,bot"
    assert member_call[member_call.index("--member-id-type") + 1] == "open_id"
    assert member_call[member_call.index("--as") + 1] == "bot"
    assert "--page-all" in member_call
    assert not any("chat.members" in call for call in runner.calls)
    if member_read_denied:
        assert result["status"] == "gate_required"
        assert not any(
            "+messages-send" in call or "+messages-reply" in call
            for call in runner.calls
        )
    elif readback_id == "cli_unrelated" or (
        member_bucket == "users" and readback_id == "cli_public_reviewer"
    ):
        assert result["status"] == "sent_unverified"
        assert result["reply_verified"] is False
    else:
        assert result["ok"] is True
        assert result["reply_verified"] is True


def test_bot_mention_rejects_ambiguous_app_id_mapping(tmp_path: Path) -> None:
    config, _, project = _fixture(tmp_path, lifecycle=False)
    runner = ReplyRunner(
        member_bucket="bots",
        readback_text="@_user_1 and @_user_2 please review",
        readback_mentions=[
            {
                "key": "@_user_1",
                "name": "Public Reviewer",
                "id": "cli_public_reviewer",
            },
            {
                "key": "@_user_2",
                "name": "Other Reviewer",
                "id": "cli_public_reviewer",
            },
        ],
    )

    def ambiguous_runner(args: Sequence[str]) -> dict[str, Any]:
        result = runner(args)
        if "+chat-members-list" in args:
            payload = json.loads(result["stdout"])
            payload["data"]["bots"].append(
                {
                    "app_id": "cli_public_reviewer",
                    "member_id": "ou_other_reviewer",
                }
            )
            result["stdout"] = json.dumps(payload)
        return result

    result = send_lark_inbox_message(
        project=project,
        config_path=config,
        text=(
            '<at open_id="ou_public_reviewer">Public Reviewer</at> and '
            '<at open_id="ou_other_reviewer">Other Reviewer</at> please review'
        ),
        execute=True,
        runner=ambiguous_runner,
    )
    assert result["status"] == "sent_unverified"
    assert result["reply_verified"] is False


def test_bot_alias_is_scoped_to_its_declared_identity_kind(tmp_path: Path) -> None:
    config, _, project = _fixture(tmp_path, lifecycle=False)
    runner = ReplyRunner(
        readback_text="@_user_1 please review with @_user_2",
        readback_mentions=[
            {
                "key": "@_user_1",
                "name": "Review Bot",
                "id": "cli_review_bot",
            },
            {
                "key": "@_user_2",
                "name": "Human Reviewer",
                "id": {"user_id": "u_human_reviewer"},
            },
        ],
    )

    def mixed_identity_runner(args: Sequence[str]) -> dict[str, Any]:
        if "+chat-members-list" not in args:
            return runner(args)
        runner.calls.append(list(args))
        identity_kind = args[args.index("--member-id-type") + 1]
        member_data = {
            "open_id": {
                "users": [],
                "bots": [
                    {"app_id": "cli_review_bot", "member_id": "ou_review_bot"}
                ],
            },
            "user_id": {
                "users": [{"member_id": "u_human_reviewer"}],
                "bots": [
                    {"app_id": "cli_review_bot", "member_id": "u_review_bot"}
                ],
            },
        }
        return {
            "returncode": 0,
            "stdout": json.dumps({"ok": True, "data": member_data[identity_kind]}),
            "stderr": "",
        }

    result = send_lark_inbox_message(
        project=project,
        config_path=config,
        text=(
            '<at open_id="ou_review_bot">Review Bot</at> please review with '
            '<at user_id="u_human_reviewer">Human Reviewer</at>'
        ),
        execute=True,
        runner=mixed_identity_runner,
    )

    assert result["status"] == "sent_verified"
    assert result["reply_verified"] is True
    assert {
        call[call.index("--member-id-type") + 1]
        for call in runner.calls
        if "+chat-members-list" in call
    } == {"open_id", "user_id"}


def test_plain_reply_rejects_unexpected_provider_mention(tmp_path: Path) -> None:
    config, _, project = _fixture(tmp_path, lifecycle=False)
    runner = ReplyRunner(
        readback_text="please review",
        readback_mentions=[
            {
                "key": "@_user_1",
                "name": "Unexpected Reviewer",
                "id": {"open_id": "ou_unexpected_reviewer"},
            }
        ],
    )

    result = _reply_to_received_message(project, config, text="please review", execute=True, runner=runner)

    assert result["ok"] is False
    assert result["status"] == "sent_unverified"
    assert result["reply_verified"] is False


def test_top_level_send_uses_same_mention_safe_delivery_contract(
    tmp_path: Path,
) -> None:
    config, _, project = _fixture(tmp_path, lifecycle=False)
    runner = ReplyRunner(
        readback_text="@_user_1 please review",
        readback_mentions=[
            {
                "key": "@_user_1",
                "name": "Public Reviewer",
                "id": {"open_id": "ou_public_reviewer"},
            }
        ],
    )

    result = send_lark_inbox_message(
        project=project,
        config_path=config,
        text='<at open_id="ou_public_reviewer">Public Reviewer</at> please review',
        execute=True,
        runner=runner,
    )

    assert result["ok"] is True
    assert result["schema_version"] == "lark_outbound_message_v0"
    assert result["status"] == "sent_verified"
    assert result["placement"] == "chat_root"
    assert any(
        "+messages-send" in call and "--dry-run" not in call for call in runner.calls
    )
    assert not any("+messages-reply" in call for call in runner.calls)


def test_top_level_send_rejects_literal_mention_before_provider(
    tmp_path: Path,
) -> None:
    config, _, project = _fixture(tmp_path, lifecycle=False)
    runner = ReplyRunner()

    with pytest.raises(ValueError, match="structured <at"):
        send_lark_inbox_message(
            project=project,
            config_path=config,
            text="@PublicReviewer please review",
            execute=True,
            runner=runner,
        )

    assert runner.calls == []


@pytest.mark.parametrize(
    "text",
    [
        '<at email="reviewer@example.com">Public Reviewer</at> please review',
        '<at open_id="ou_public_reviewer">Public Reviewer',
        "Public Reviewer</at> please review",
    ],
)
def test_top_level_send_rejects_malformed_or_unsupported_mention_nodes(
    tmp_path: Path,
    text: str,
) -> None:
    config, _, project = _fixture(tmp_path, lifecycle=False)
    runner = ReplyRunner()

    with pytest.raises(ValueError, match="malformed or unsupported <at> node"):
        send_lark_inbox_message(
            project=project,
            config_path=config,
            text=text,
            execute=True,
            runner=runner,
        )

    assert runner.calls == []


def test_top_level_send_rejects_overlong_text_instead_of_truncating_mention(
    tmp_path: Path,
) -> None:
    config, _, project = _fixture(tmp_path, lifecycle=False)
    runner = ReplyRunner()
    text = (
        "x" * 1160
        + '<at open_id="ou_public_reviewer">Public Reviewer</at> please review'
    )

    with pytest.raises(ValueError, match="exceeds the 1200-character"):
        send_lark_inbox_message(
            project=project,
            config_path=config,
            text=text,
            execute=True,
            runner=runner,
        )

    assert runner.calls == []


def test_an_answer_delivery_is_bounded_by_the_provider_not_by_the_notice_length(
    tmp_path: Path,
) -> None:
    """The compact notification length must not cut an answer delivery.

    The same over-limit body the chat-root notification rejects is accepted on
    the answer path, because the 1200 characters are a notification shape and
    not a provider bound: the provider request limit is what actually bounds it.
    """

    config, _, project = _fixture(tmp_path, lifecycle=False)
    runner = ReplyRunner()
    text = "x" * 1160 + '<at open_id="ou_public_reviewer">Public Reviewer</at> please review'

    with pytest.raises(ValueError, match="exceeds the 1200-character"):
        send_lark_inbox_message(
            project=project,
            config_path=config,
            text=text,
            execute=True,
            runner=runner,
        )

    accepted = reply_lark_event_inbox(
        project=project,
        config_path=config,
        message_id=None,
        text=text,
        execute=False,
        short_message_limit=None,
    )

    assert accepted["ok"] is True
    assert accepted["status"] == "preview_ready"


def test_unverified_reply_preserves_processing_reaction(tmp_path: Path) -> None:
    config, inbox, project = _fixture(tmp_path)
    _record_received_reaction(inbox, phase="processing", reaction_id="reaction_OnIt", emoji_type="OnIt")
    runner = ReplyRunner(matching_readback=False)

    result = _reply_to_fixture_message(project, config, runner)

    assert result["ok"] is False
    assert result["status"] == "sent_unverified"
    assert result["reply_verified"] is False
    assert result["reaction_cleanup_verified"] is False
    assert not any("delete" in call for call in runner.calls)
    assert "processing" in _message_reactions(inbox)


def test_verified_reply_reports_retryable_cleanup_failure(
    tmp_path: Path,
) -> None:
    config, inbox, project = _fixture(tmp_path)
    _record_received_reaction(inbox, phase="processing", reaction_id="reaction_OnIt", emoji_type="OnIt")
    runner = ReplyRunner(fail_reaction_delete=True)

    result = _reply_to_fixture_message(project, config, runner)

    assert result["ok"] is False
    assert result["status"] == "sent_verified_cleanup_pending"
    assert result["reply_verified"] is True
    assert result["reaction_cleanup_verified"] is False
    assert result["blocker"] == "lark_inbox_reply_reaction_cleanup_pending"
    assert "processing" in _message_reactions(inbox)


def test_processing_config_requires_distinct_received_reaction(
    tmp_path: Path,
) -> None:
    config, _, project = _fixture(tmp_path)
    payload = json.loads(config.read_text(encoding="utf-8"))
    payload["reply"]["processing_reaction_emoji"] = "Get"
    config.write_text(json.dumps(payload), encoding="utf-8")

    try:
        load_lark_event_inbox_config(project=project, config_path=config)
    except ValueError as exc:
        assert "must differ" in str(exc)
    else:
        raise AssertionError("equal lifecycle reactions must fail closed")

    payload["reply"]["received_reaction_emoji"] = ""
    payload["reply"]["processing_reaction_emoji"] = "OnIt"
    config.write_text(json.dumps(payload), encoding="utf-8")
    try:
        load_lark_event_inbox_config(project=project, config_path=config)
    except ValueError as exc:
        assert "requires received_reaction_emoji" in str(exc)
    else:
        raise AssertionError("processing without received must fail closed")


def test_received_reaction_defaults_to_get_and_can_be_explicitly_disabled(
    tmp_path: Path,
) -> None:
    config, _, project = _fixture(tmp_path)
    payload = json.loads(config.read_text(encoding="utf-8"))
    payload["reply"].pop("received_reaction_emoji")
    payload["reply"].pop("processing_reaction_emoji")
    config.write_text(json.dumps(payload), encoding="utf-8")

    defaulted = load_lark_event_inbox_config(project=project, config_path=config)
    assert defaulted["reply"]["received_reaction_emoji"] == "Get"

    payload["reply"]["received_reaction_emoji"] = ""
    config.write_text(json.dumps(payload), encoding="utf-8")
    disabled = load_lark_event_inbox_config(project=project, config_path=config)
    assert disabled["reply"]["received_reaction_emoji"] == ""


def test_malformed_receipt_ledger_fails_closed(tmp_path: Path) -> None:
    config, inbox, project = _fixture(tmp_path)
    receipt_path = inbox / "reactions" / "receipts.json"
    receipt_path.parent.mkdir(parents=True)
    receipt_path.write_text("{not-json", encoding="utf-8")
    runner = ReactionRunner()

    try:
        complete_lark_event_inbox_reactions(
            project=project,
            config_path=config,
            message_id="om_reaction_fixture",
            execute=True,
            runner=runner,
        )
    except ValueError as exc:
        assert "unreadable" in str(exc)
    else:
        raise AssertionError("malformed reaction receipts must fail closed")
    assert runner.calls == []


def test_reaction_module_uses_cross_platform_lock_fallback(
    tmp_path: Path,
) -> None:
    script = """
import builtins
import tempfile
from pathlib import Path

original_import = builtins.__import__

def without_fcntl(name, *args, **kwargs):
    if name == "fcntl":
        raise ImportError("simulated non-POSIX platform")
    return original_import(name, *args, **kwargs)

builtins.__import__ = without_fcntl
from loopx.extensions.lark.inbox_reactions import lark_inbox_reaction_lock

with tempfile.TemporaryDirectory() as raw:
    inbox = Path(raw) / ".loopx" / "inbox" / "feedback"
    with lark_inbox_reaction_lock(
        inbox=inbox,
        message_id="om_cross_platform_fixture",
    ):
        pass
print("cross-platform reaction lock: ok")
"""
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env={
            **os.environ,
            "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "cross-platform reaction lock: ok"


@pytest.mark.parametrize(
    ("event_patch", "expected_placement"),
    [
        ({"chat_type": "group"}, "chat_root"),
        (
            {
                "chat_type": "group",
                "chat_mode": "group",
                "parent_id": "om_topic_root_fixture",
                "root_id": "om_topic_root_fixture",
            },
            "chat_root",
        ),
        (
            {
                "chat_type": "group",
                "chat_mode": "group",
                "parent_id": "om_topic_root_fixture",
                "root_id": "om_topic_root_fixture",
                "thread_id": "omt_fixture_thread",
            },
            "source_thread",
        ),
        ({"chat_type": "group", "chat_mode": "topic"}, "source_thread"),
    ],
)
def test_source_context_ordinary_group_flat_vs_thread_and_topic_mode(
    tmp_path: Path,
    event_patch: dict[str, str],
    expected_placement: str,
) -> None:
    config, inbox, project = _fixture(tmp_path, lifecycle=False)
    payload = json.loads(config.read_text(encoding="utf-8"))
    payload["reply"]["placement_policy"] = "source_context"
    config.write_text(json.dumps(payload), encoding="utf-8")
    event_path = inbox / "om_reaction_fixture.json"
    event = json.loads(event_path.read_text(encoding="utf-8"))
    event.update(event_patch)
    event_path.write_text(json.dumps(event), encoding="utf-8")
    runner = ReplyRunner()

    result = _reply_to_fixture_message(project, config, runner)

    assert result["ok"] is True
    assert result["placement"] == expected_placement
    send_calls = [
        call
        for call in runner.calls
        if ("+messages-send" in call or "+messages-reply" in call) and "--dry-run" not in call
    ]
    assert len(send_calls) == 1
    assert ("--reply-in-thread" in send_calls[0]) == (expected_placement == "source_thread")


def test_lark_user_id_at_tag_with_open_id_or_union_id_resolves_canonical_member_id_type(
    tmp_path: Path,
) -> None:
    from loopx.extensions.lark.outbound import expected_lark_mention_identities

    assert expected_lark_mention_identities(
        '<at user_id="ou_public_reviewer">Reviewer</at> '
        '<at user_id="on_union_reviewer">Union Reviewer</at> '
        '<at user_id="u_tenant_reviewer">Tenant Reviewer</at>'
    ) == {
        "ou_public_reviewer": "open_id",
        "on_union_reviewer": "union_id",
        "u_tenant_reviewer": "user_id",
    }

    config, _, project = _fixture(tmp_path, lifecycle=False)
    runner = ReplyRunner(
        readback_text="@_user_1 please review",
        readback_mentions=[
            {
                "key": "@_user_1",
                "name": "Public Reviewer",
                "id": {"open_id": "ou_public_reviewer"},
            }
        ],
    )

    def strict_id_type_runner(argv: list[str]) -> dict[str, Any]:
        if "+chat-members-list" in argv:
            id_type = argv[argv.index("--member-id-type") + 1]
            runner.calls.append(list(argv))
            if id_type != "open_id":
                return {"returncode": 0, "stdout": json.dumps({"ok": True, "data": {"users": [], "bots": []}}), "stderr": ""}
            return {
                "returncode": 0,
                "stdout": json.dumps({
                    "ok": True,
                    "data": {"users": [{"member_id": "ou_public_reviewer", "name": "Public Reviewer"}], "bots": []},
                }),
                "stderr": "",
            }
        return runner(argv)

    result = send_lark_inbox_message(
        project=project,
        config_path=config,
        text='<at user_id="ou_public_reviewer">Public Reviewer</at> please review',
        execute=True,
        runner=strict_id_type_runner,
    )

    assert result["ok"] is True
    assert result["status"] == "sent_verified"
    assert result["reply_verified"] is True
    assert {
        call[call.index("--member-id-type") + 1]
        for call in runner.calls
        if "+chat-members-list" in call
    } == {"open_id"}
