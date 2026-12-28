from __future__ import annotations

import json
from pathlib import Path
import subprocess
import time

import pytest

from loopx.extensions.lark import event_collector, event_collector_runtime
from loopx.extensions.lark.event_collector import (
    inspect_lark_event_collector,
    plan_lark_event_collector,
)
from loopx.extensions.lark.event_collector_runtime import (
    _callback_event_shape,
    _operation_transport_runner,
    _run_json_with_status,
    enrich_lark_event_reply_context,
    lark_event_requires_reply_context_lookup,
    _reply_source_content,
    run_lark_event_collector,
)


def test_operation_transport_runner_preserves_explicit_node_prefix() -> None:
    calls: list[list[str]] = []

    def runner(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(
            args=argv,
            returncode=0,
            stdout=json.dumps({"ok": True}),
            stderr="",
        )

    transport = _operation_transport_runner(
        runner,
        command_prefix=["/opt/node", "/opt/lark-cli"],
    )

    result = transport(
        ["/opt/lark-cli", "im", "chats", "get"],
        None,
        30,
    )

    assert result["returncode"] == 0
    assert calls == [["/opt/node", "/opt/lark-cli", "im", "chats", "get"]]


def test_operation_callback_failure_shape_retains_timestamp_width_without_value() -> (
    None
):
    shape = _callback_event_shape(
        {
            "type": "card.action.trigger",
            "timestamp": "1776409469273",
            "action_tag": "button",
            "action_value": "{}",
        }
    )

    assert shape["timestamp_is_digits"] is True
    assert shape["timestamp_digit_count"] == 13
    assert "1776409469273" not in json.dumps(shape)


def test_reply_context_lookup_does_not_trust_unrelated_text_mentions() -> None:
    bot_name = "Context Bot"

    assert lark_event_requires_reply_context_lookup(
        {"content": "@Alice can LoopX handle this?"},
        bot_display_name=bot_name,
    )
    assert lark_event_requires_reply_context_lookup(
        {
            "content": "@Alice can LoopX handle this?",
            "mentions": [{"name": "Alice"}],
            "mentioned": False,
        },
        bot_display_name=bot_name,
    )
    assert not lark_event_requires_reply_context_lookup(
        {
            "mentions": [{"name": bot_name}],
            "mentioned": True,
        },
        bot_display_name=bot_name,
    )
    assert lark_event_requires_reply_context_lookup(
        {"mentions": [{"name": bot_name}], "mentioned": True, "parent_id": "om_parent"},
        bot_display_name=bot_name,
    )
    assert lark_event_requires_reply_context_lookup(
        {
            "message_id": "om_reply",
            "mentions": [{"name": bot_name}],
            "mentioned": True,
            "root_id": "om_root",
        },
        bot_display_name=bot_name,
    )
    assert not lark_event_requires_reply_context_lookup(
        {
            "message_id": "om_root",
            "mentions": [{"name": bot_name}],
            "mentioned": True,
            "root_id": "om_root",
        },
        bot_display_name=bot_name,
    )


@pytest.mark.parametrize("raw,expected", [
    ("A visible answer", "A visible answer"),
    (json.dumps({"text": "A visible answer"}), "A visible answer"),
    (json.dumps({"zh_cn": {"title": "", "content": [[{"tag": "text", "text": "A visible answer"}]]}}), "A visible answer"),
    (json.dumps({"content": [[{"tag": "img", "image_key": "private_fixture_key"}]]}), ""),
    (json.dumps({"operation": {"callback_token": "private_fixture_token"}}), ""),
    (json.dumps({"schema": "2.0", "header": {"title": {"content": "Review"}},
                 "body": {"elements": [{"tag": "button", "text": {"content": "Open"},
                                           "value": {"callback_token": "private_fixture_token"}}]}}),
     '<card title="Review">\n[Open]\n</card>'),
])
def test_reply_source_reads_visible_text_without_callback_payload(raw: str, expected: str) -> None:
    content = _reply_source_content({"body": {"content": raw}})
    assert content == expected
    assert "private_fixture_" not in content


def test_json_status_reads_nested_provider_code_from_stderr() -> None:
    def runner(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=["lark-cli"],
            returncode=1,
            stdout="",
            stderr=json.dumps(
                {
                    "ok": False,
                    "identity": "bot",
                    "error": {"code": 230027, "message": "permission denied"},
                }
            ),
        )

    payload, status = _run_json_with_status(runner, ["lark-cli", "im", "messages"])

    assert payload == {}
    assert status == "message_context_permission_required"


def test_json_status_preserves_success_payload_from_stdout() -> None:
    expected = {"ok": True, "data": {"items": []}}

    def runner(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=["lark-cli"],
            returncode=0,
            stdout=json.dumps(expected),
            stderr="",
        )

    payload, status = _run_json_with_status(runner, ["lark-cli", "im", "messages"])

    assert payload == expected
    assert status == "message_context_available"


def test_reply_context_hydration_preserves_provider_sender_type() -> None:
    def runner(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        message = {
            "message_id": "om_self_fixture",
            "chat_id": "oc_fixture",
            "content": "Bot delivery status",
            "sender": {
                "sender_type": "app",
                "id": "cli_fixture_bot",
            },
        }
        return subprocess.CompletedProcess(
            args=["lark-cli"],
            returncode=0,
            stdout=json.dumps({"ok": True, "data": {"messages": [message]}}),
            stderr="",
        )

    enriched = enrich_lark_event_reply_context(
        {
            "message_id": "om_self_fixture",
            "chat_id": "oc_fixture",
        },
        runner=runner,
        command_prefix=["lark-cli"],
        profile="fixture-bot",
        profile_app_id="cli_fixture_bot",
        configured_chat_id="oc_fixture",
        sleeper=lambda _seconds: None,
    )

    assert enriched["sender_type"] == "app"
    assert enriched["sender_id"] == "cli_fixture_bot"


def test_reply_context_keeps_the_exact_parent_as_context_only() -> None:
    messages = {
        "om_question": {
            "message_id": "om_question",
            "chat_id": "oc_fixture",
            "content": "Where is that card?",
            "parent_id": "om_parent",
            "sender": {"sender_type": "user", "id": "ou_fixture"},
        },
        "om_parent": {
            "message_id": "om_parent",
            "chat_id": "oc_fixture",
            "content": "Dependency review is ready; the request is not approved.",
            "sender": {"sender_type": "app", "id": "cli_fixture_bot"},
        },
    }

    def runner(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        mid = argv[argv.index("--message-ids") + 1]
        return subprocess.CompletedProcess(
            argv,
            0,
            json.dumps(
                {
                    "ok": True,
                    "data": {"messages": [messages[mid]]},
                }
            ),
            "",
        )

    enriched = enrich_lark_event_reply_context(
        {"message_id": "om_question", "chat_id": "oc_fixture"},
        runner=runner,
        command_prefix=["lark-cli"],
        profile="fixture-bot",
        profile_app_id="cli_fixture_bot",
        configured_chat_id="oc_fixture",
        sleeper=lambda _seconds: None,
    )
    assert enriched["reply_to_bot"] is True
    assert enriched["reply_context"] == {
        "message_id": "om_parent",
        "conversation_id": "oc_fixture",
        "content": messages["om_parent"]["content"],
    }


def test_formatted_lookup_preserves_event_ancestry_and_thread_context() -> None:
    root = {"message_id": "om_root", "chat_id": "oc_fixture", "thread_id": "omt_fixture",
            "thread_message_position": "-1", "content": "Review the draft.",
            "sender": {"sender_type": "user", "id": "ou_fixture"}}
    current = {**root, "message_id": "om_current", "thread_message_position": "2",
               "content": "Use the new version."}
    revised = {**root, "message_id": "om_revised", "thread_message_position": "1",
               "content": "Version 3 is ready.", "create_time": "2026-01-01 12:02",
               "sender": {"sender_type": "app", "id": "cli_fixture_bot"}}
    messages = {"om_current": current, "om_root": {**root, "thread_replies": [revised, current]}}
    calls = []

    def runner(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        mid = argv[argv.index("--message-ids") + 1]
        calls.append(mid)
        return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "data": {"messages": [messages[mid]]}}), "")

    options = dict(runner=runner, command_prefix=["lark-cli"], profile="fixture-bot",
                   profile_app_id="cli_fixture_bot", configured_chat_id="oc_fixture", sleeper=lambda _: None)
    enriched = enrich_lark_event_reply_context({"message_id": "om_current", "root_id": "om_root"}, **options)
    assert calls == ["om_current", "om_root"]
    assert "parent_id" not in enriched and "reply_context" not in enriched
    assert enriched["reply_to_bot"] is False  # A thread is not a verified direct bot reply.
    assert enriched["thread_context"]["messages"][1] == {
        "message_id": "om_revised", "conversation_id": "oc_fixture", "thread_id": "omt_fixture",
        "position": 1, "content": "Version 3 is ready.", "content_truncated": False,
        "sender": {"id": "cli_fixture_bot", "kind": "app"}, "created_at": "2026-01-01 12:02",
    }
    direct = enrich_lark_event_reply_context({"message_id": "om_current", "parent_id": "om_root"}, **options)
    assert direct["reply_context"]["content"] == "Review the draft."
    assert direct["parent_id"] == "om_root"

    formatted = {**current, "reply_to": "om_root"}
    alias = enrich_lark_event_reply_context({"message_id": "om_current"}, **{**options, "current_message": formatted})
    assert alias["parent_id"] == "om_root"
    assert alias["reply_context"] == direct["reply_context"]
    assert not alias["reply_to_bot"]
    unconfirmed = enrich_lark_event_reply_context({"message_id": "om_current", "reply_to": "om_root"}, **options)
    assert not unconfirmed.get("parent_id")
    assert "reply_context" not in unconfirmed
    conflict = enrich_lark_event_reply_context({"message_id": "om_current", "parent_id": "om_other"},
                                               **{**options, "current_message": formatted})
    assert not conflict["reply_context_verified"]
    assert conflict["message_context_status"] == "message_context_unavailable"
    assert "reply_context" not in conflict


def test_thread_reply_to_bot_authored_root_without_parent_id_sets_reply_to_bot() -> None:
    bot_root = {
        "message_id": "om_bot_root",
        "chat_id": "oc_fixture",
        "thread_id": "omt_bot_topic",
        "thread_message_position": "-1",
        "content": "Status update from bot.",
        "sender": {"sender_type": "app", "id": "cli_fixture_bot"},
    }
    other_bot_root = {
        **bot_root,
        "message_id": "om_other_bot_root",
        "thread_id": "omt_other_bot_topic",
        "sender": {"sender_type": "app", "id": "cli_other_bot"},
    }
    human_reply = {
        "message_id": "om_topic_reply",
        "chat_id": "oc_fixture",
        "root_id": "om_bot_root",
        "thread_id": "omt_bot_topic",
        "thread_message_position": "1",
        "content": "Please continue with option B.",
        "sender": {"sender_type": "user", "id": "ou_fixture"},
    }
    human_quote_of_human = {
        "message_id": "om_human_quote",
        "chat_id": "oc_fixture",
        "root_id": "om_bot_root",
        "parent_id": "om_topic_reply",
        "thread_id": "omt_bot_topic",
        "thread_message_position": "2",
        "content": "Agreed with the previous note.",
        "sender": {"sender_type": "user", "id": "ou_fixture_two"},
    }
    other_bot_reply = {
        **human_reply,
        "message_id": "om_other_bot_reply",
        "sender": {"sender_type": "app", "id": "cli_other_bot"},
    }
    human_reply_to_other_bot = {
        **human_reply,
        "message_id": "om_reply_other_bot",
        "root_id": "om_other_bot_root",
        "thread_id": "omt_other_bot_topic",
    }
    messages = {
        "om_bot_root": {**bot_root, "thread_replies": [human_reply, human_quote_of_human]},
        "om_other_bot_root": {**other_bot_root, "thread_replies": [human_reply_to_other_bot]},
        "om_topic_reply": human_reply,
        "om_human_quote": human_quote_of_human,
        "om_other_bot_reply": other_bot_reply,
        "om_reply_other_bot": human_reply_to_other_bot,
    }

    def runner(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        mid = argv[argv.index("--message-ids") + 1]
        return subprocess.CompletedProcess(
            argv,
            0,
            json.dumps({"ok": True, "data": {"messages": [messages[mid]]}}),
            "",
        )

    options = dict(
        runner=runner,
        command_prefix=["lark-cli"],
        profile="fixture-bot",
        profile_app_id="cli_fixture_bot",
        configured_chat_id="oc_fixture",
        sleeper=lambda _: None,
    )

    # Feishu topic reply under a bot-authored root sets root_id + thread_id with empty parent_id.
    enriched = enrich_lark_event_reply_context(
        {"message_id": "om_topic_reply", "chat_id": "oc_fixture", "root_id": "om_bot_root"},
        **options,
    )
    assert enriched["reply_context_verified"] is True
    assert enriched["reply_to_bot"] is True
    assert "parent_id" not in enriched
    assert "reply_context" not in enriched
    assert enriched["thread_context"]["root_message_id"] == "om_bot_root"

    # Explicit parent_id pointing to another human inside the bot's topic stays reply_to_bot=False.
    quoted_human = enrich_lark_event_reply_context(
        {
            "message_id": "om_human_quote",
            "chat_id": "oc_fixture",
            "root_id": "om_bot_root",
            "parent_id": "om_topic_reply",
        },
        **options,
    )
    assert quoted_human["reply_context_verified"] is True
    assert quoted_human["reply_to_bot"] is False

    # Topic root authored by a different bot stays reply_to_bot=False.
    other_root = enrich_lark_event_reply_context(
        {"message_id": "om_reply_other_bot", "chat_id": "oc_fixture", "root_id": "om_other_bot_root"},
        **options,
    )
    assert other_root["reply_context_verified"] is True
    assert other_root["reply_to_bot"] is False

    # Another app replying in this bot's topic stays reply_to_bot=False.
    app_reply = enrich_lark_event_reply_context(
        {"message_id": "om_other_bot_reply", "chat_id": "oc_fixture", "root_id": "om_bot_root"},
        **options,
    )
    assert app_reply["reply_context_verified"] is True
    assert app_reply["reply_to_bot"] is False

    # A root message referencing itself cannot be a reply to itself.
    self_root = enrich_lark_event_reply_context(
        {"message_id": "om_bot_root", "chat_id": "oc_fixture", "root_id": "om_bot_root"},
        **options,
    )
    assert self_root["reply_to_bot"] is False


def test_thread_reply_to_bot_root_persists_and_projects_reply_due(tmp_path: Path) -> None:
    from loopx.extensions.lark.event_inbox import (
        ingest_lark_event_inbox,
        project_lark_event_inbox_urgency,
    )

    project, _collector = _operation_callback_project(tmp_path)
    inbox_config = project / ".loopx" / "config" / "lark" / "inbox.json"
    ingest = ingest_lark_event_inbox(
        project=project,
        config_path=inbox_config,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "message_id": "om_topic_reply",
                "root_id": "om_bot_root",
                "thread_id": "omt_bot_topic",
                "create_time": "2026-08-26T09:59:00Z",
                "content": "Proceed with option B.",
                "sender_type": "user",
                "reply_context_verified": True,
                "reply_to_bot": True,
            },
            {
                "schema_version": "lark_event_inbox_event_v0",
                "message_id": "om_unanchored_claim",
                "create_time": "2026-08-26T09:59:01Z",
                "content": "No parent or root id.",
                "sender_type": "user",
                "reply_context_verified": True,
                "reply_to_bot": True,
            },
            {
                "schema_version": "lark_event_inbox_event_v0",
                "message_id": "om_self_root",
                "root_id": "om_self_root",
                "create_time": "2026-08-26T09:59:02Z",
                "content": "Self root claim.",
                "sender_type": "user",
                "reply_context_verified": True,
                "reply_to_bot": True,
            },
        ],
        execute=True,
    )
    assert ingest["accepted_count"] == 3

    saved_reply = json.loads(
        (project / ".loopx/inbox/operation/om_topic_reply.json").read_text(encoding="utf-8")
    )
    assert "parent_id" not in saved_reply
    assert saved_reply["root_id"] == "om_bot_root"
    assert saved_reply["reply_to_bot"] is True
    assert saved_reply["addressed_to_bot"] is True
    assert saved_reply["addressing_source"] == "verified_reply"

    saved_unanchored = json.loads(
        (project / ".loopx/inbox/operation/om_unanchored_claim.json").read_text(encoding="utf-8")
    )
    assert saved_unanchored["reply_to_bot"] is False
    saved_self_root = json.loads(
        (project / ".loopx/inbox/operation/om_self_root.json").read_text(encoding="utf-8")
    )
    assert saved_self_root["reply_to_bot"] is False

    urgency = project_lark_event_inbox_urgency(project=project, config_path=inbox_config)
    assert urgency["reply_to_bot_count"] == 1
    assert urgency["attention_required_count"] == 1
    assert urgency["reply_due"] is True



def _operation_callback_project(tmp_path: Path) -> tuple[Path, Path]:
    project = tmp_path / "project"
    project.mkdir()
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    (project / ".gitignore").write_text(".loopx/\n", encoding="utf-8")
    config_root = project / ".loopx" / "config" / "lark"
    config_root.mkdir(parents=True)
    (config_root / "inbox.json").write_text(
        json.dumps(
            {
                "schema_version": "lark_event_inbox_config_v0",
                "enabled": True,
                "inbox_dir": ".loopx/inbox/operation",
                "capture_scope": "configured_chat_all",
                "reply": {
                    "enabled": True,
                    "sender_profile": "operation-bot",
                    "sender_identity": "bot",
                    "bot_display_name": "Operation Bot",
                    "chat_id": "oc_operation_fixture",
                    "placement_policy": "source_context",
                    "editorial_style": "bullet_points_preferred",
                },
            }
        ),
        encoding="utf-8",
    )
    collector = config_root / "collector.json"
    collector.write_text(
        json.dumps(
            {
                "schema_version": "lark_event_collector_config_v1",
                "enabled": True,
                "service_name": "loopx-operation-fixture",
                "event_key": "im.message.receive_v1",
                "identity": "bot",
                "supervisor": "systemd",
                "consume_timeout": "30m",
                "lark_cli_bin": "lark-cli",
                "operation_callbacks": {"enabled": True},
                "routes": [
                    {
                        "route_key": "operation",
                        "chat_id": "oc_operation_fixture",
                        "event_inbox_config": ".loopx/config/lark/inbox.json",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return project, collector


def test_operation_callback_plan_requires_pinned_runtime(tmp_path: Path) -> None:
    project, collector = _operation_callback_project(tmp_path)

    plan = plan_lark_event_collector(project=project, config_path=collector)

    assert plan["ok"] is False
    assert plan["status"] == "pinned_runtime_required"
    assert plan["operation_callbacks_enabled"] is True
    assert plan["operation_callback_console_configuration_preflighted"] is False


def test_callback_managed_wake_configuration_is_explicit_and_read_back(tmp_path: Path) -> None:
    project, collector = _operation_callback_project(tmp_path)
    data = json.loads(collector.read_text())
    config = {"registry_path": str(tmp_path / "registry.json"), "goal_id": "goal-fixture",
              "requester_agent_id": "requester", "execution_config": ".loopx/config/delegations.json",
              "binding_id": "operation-worker"}
    data["operation_callbacks"]["managed_turn_wake"] = config
    collector.write_text(json.dumps(data))
    loaded = event_collector.load_lark_event_collector_config(project=project, config_path=collector)
    assert loaded["operation_callbacks"]["managed_turn_wake"] == {**config, "project": str(project)}
    plan = plan_lark_event_collector(project=project, config_path=collector, runtime_root=tmp_path / "runtime")
    assert plan["operation_callback_managed_wake_configured"] is True
    assert "registry_path" not in json.dumps(plan)
    for patch in [{"registry_path": "relative.json"}, {"execution_config": "../outside.json"},
                  {"binding_id": "bad\nvalue"}, {"requester_agent_id": None}, {"unexpected": True}]:
        data["operation_callbacks"]["managed_turn_wake"] = {**config, **patch}
        collector.write_text(json.dumps(data))
        with pytest.raises(ValueError):
            event_collector.load_lark_event_collector_config(project=project, config_path=collector)
    data["operation_callbacks"] = {"enabled": False, "managed_turn_wake": config}
    collector.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="enabled"):
        event_collector.load_lark_event_collector_config(project=project, config_path=collector)


def test_operation_callback_status_separates_readiness_from_qualification(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, collector = _operation_callback_project(tmp_path)
    service = tmp_path / "loopx-operation-fixture.service"
    service.write_text("installed", encoding="utf-8")
    monkeypatch.setattr(event_collector, "_service_file", lambda _config: service)
    monkeypatch.setattr(event_collector.shutil, "which", lambda _name: "/usr/bin/true")
    callback_status = (
        project / ".loopx/runtime/lark-collector/operation-callback-status.json"
    )
    callback_status.parent.mkdir(parents=True)
    callback_status.write_text(
        json.dumps(
            {
                "schema_version": "lark_operation_callback_listener_status_v1",
                "listener_active": True,
                "listener_ready": True,
                "callback_delivery_verified": False,
                "last_failure_code": "callback_timestamp_invalid",
                "last_failure_stage": "validate_timestamp",
                "last_failure_event_shape": {
                    "timestamp_is_digits": True,
                    "timestamp_digit_count": 13,
                },
            }
        ),
        encoding="utf-8",
    )

    def runner(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=["systemctl"], returncode=0, stdout="active\n", stderr=""
        )

    status = inspect_lark_event_collector(
        project=project,
        config_path=collector,
        runtime_root=tmp_path / "runtime",
        runner=runner,
    )

    assert status["healthy"] is True
    assert status["operation_callback_listener_active"] is True
    assert status["operation_callback_listener_ready"] is True
    assert (
        status["operation_callback_qualification_state"] == "listener_ready_unqualified"
    )
    assert status["operation_callback_last_failure_code"] == (
        "callback_timestamp_invalid"
    )
    assert status["operation_callback_last_failure_stage"] == "validate_timestamp"
    assert status["operation_callback_last_failure_event_shape"] == {
        "timestamp_is_digits": True,
        "timestamp_digit_count": 13,
    }

    payload = json.loads(callback_status.read_text(encoding="utf-8"))
    payload["callback_delivery_verified"] = True
    callback_status.write_text(json.dumps(payload), encoding="utf-8")

    qualified = inspect_lark_event_collector(
        project=project,
        config_path=collector,
        runtime_root=tmp_path / "runtime",
        runner=runner,
    )

    assert qualified["operation_callback_qualification_state"] == "callback_qualified"


@pytest.mark.parametrize("wake_revocation", [False, True])
@pytest.mark.parametrize("collect_messages", [True, False])
@pytest.mark.parametrize("callback_exit", [0, 7])
def test_collector_runs_independent_operation_callback_consumer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    wake_revocation: bool,
    collect_messages: bool,
    callback_exit: int,
) -> None:
    project, collector = _operation_callback_project(tmp_path)
    config = json.loads(collector.read_text())
    config["operation_callbacks"]["callbacks_only"] = not collect_messages
    collector.write_text(json.dumps(config))
    if not collect_messages:
        inbox = collector.parent / "inbox.json"
        data = json.loads(inbox.read_text())
        data["enabled"] = False
        inbox.write_text(json.dumps(data))
    stream_log = tmp_path / "streams.jsonl"
    if wake_revocation:
        config = json.loads(collector.read_text())
        config["operation_callbacks"]["managed_turn_wake"] = {
            "registry_path": str(tmp_path / "registry.json"), "goal_id": "fixture-goal",
            "requester_agent_id": "coordinator", "execution_config": "delegations.json",
            "binding_id": "confirmed-operation",
        }
        collector.write_text(json.dumps(config))
    runtime_root = tmp_path / "runtime"
    cli = tmp_path / "lark-cli-fixture"
    cli.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "import sys\n"
        "import time\n"
        "event_key = sys.argv[sys.argv.index('consume') + 1]\n"
        f"with open({str(stream_log)!r}, 'a') as f: f.write(event_key + '\\n')\n"
        "if event_key == 'card.action.trigger':\n"
        "    assert '--quiet' not in sys.argv\n"
        "    print('[event] ready event_key=card.action.trigger', flush=True)\n"
        "    print(json.dumps({'type': event_key, 'chat_id': 'oc_operation_fixture'}), flush=True)\n"
        "    print(json.dumps({'type': event_key, 'chat_id': 'oc_operation_fixture'}), flush=True)\n"
        f"    sys.exit({callback_exit})\n"
        "else:\n"
        "    time.sleep(0.2)\n",
        encoding="utf-8",
    )
    cli.chmod(0o755)
    captured: list[dict[str, object]] = []

    def handle(payload: dict[str, object], **kwargs: object) -> dict[str, object]:
        captured.append({"payload": payload, **kwargs})
        if wake_revocation and len(captured) == 1:
            config = json.loads(collector.read_text())
            del config["operation_callbacks"]["managed_turn_wake"]
            collector.write_text(json.dumps(config))
        return {
            "ok": len(captured) > 1,
            "schema_version": "lark_operation_callback_receipt_v0",
        }

    monkeypatch.setattr(
        event_collector_runtime,
        "handle_goal_channel_operation_callback",
        handle,
    )

    def runner(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        assert "whoami" in argv
        return subprocess.CompletedProcess(
            args=argv,
            returncode=0,
            stdout=json.dumps({"appId": "cli_operation_fixture"}),
            stderr="",
        )

    result = run_lark_event_collector(
        project=project,
        config_path=collector,
        lark_cli_executable=str(cli),
        runtime_root=runtime_root,
        runner=runner,
    )

    deadline = time.monotonic() + 1
    while not captured and time.monotonic() < deadline:
        time.sleep(0.01)
    assert result["operation_callback_listener_started"] is True
    assert result["ok"] is (callback_exit == 0)
    assert result["operation_callback_consumer_succeeded"] is (callback_exit == 0)
    assert result.get("collect_messages", True) is collect_messages
    assert sorted(stream_log.read_text().splitlines()) == sorted(
        ["card.action.trigger", "im.message.receive_v1"] if collect_messages else ["card.action.trigger"]
    )
    assert result["captured_count"] == 0
    assert result["operation_callback_listener_ready"] is True
    assert result["operation_callback_received_count"] == 2
    assert result["operation_callback_verified_count"] == 1
    assert captured[0]["runtime_root"] == runtime_root.resolve()
    assert captured[0]["action_store_root"] == runtime_root / "chat" / "actions"
    assert (captured[0]["managed_turn_wake"] is not None) is wake_revocation
    assert captured[1]["managed_turn_wake"] is None
    status = json.loads(
        (
            project / ".loopx/runtime/lark-collector/operation-callback-status.json"
        ).read_text(encoding="utf-8")
    )
    assert status["callback_delivery_verified"] is True
    assert status["listener_ready"] is False
    assert status["failed_callback_count"] == 1
    assert status["last_failure_code"] == "result_delivery_unverified"
    assert status["last_failure_stage"] == "handle_callback"
    assert status["listener_active"] is False
    assert status["consumer_returncode"] == callback_exit


@pytest.mark.parametrize("invalid", [None, 0, 1, "false", {}, []])
def test_collector_callback_only_toggle_rejects_non_boolean(tmp_path, invalid):
    project, collector = _operation_callback_project(tmp_path)
    data = json.loads(collector.read_text())
    data["operation_callbacks"]["callbacks_only"] = invalid
    collector.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="callbacks_only must be a boolean"):
        event_collector.load_lark_event_collector_config(project=project, config_path=collector)


def test_callback_only_requires_callback_input_and_refuses_message_sync(tmp_path):
    project, collector = _operation_callback_project(tmp_path)
    data = json.loads(collector.read_text())
    data["operation_callbacks"]["callbacks_only"] = True
    data["operation_callbacks"]["enabled"] = False
    collector.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="requires message collection or operation callbacks"):
        event_collector.load_lark_event_collector_config(project=project, config_path=collector)
    data["operation_callbacks"]["enabled"] = True
    data["turn_start_sync"] = {"enabled": True}
    collector.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="cannot enable message turn-start sync"):
        event_collector.load_lark_event_collector_config(project=project, config_path=collector)
    data["turn_start_sync"]["enabled"] = False
    collector.write_text(json.dumps(data))
    plan = plan_lark_event_collector(project=project, config_path=collector, runtime_root=tmp_path / "runtime")
    assert plan["collect_messages"] is False
    assert plan["capture_scope"] == "operation_callbacks_only"
    assert plan["thread_complete"] is False
    data["operation_callbacks"].pop("callbacks_only")
    collector.write_text(json.dumps(data))
    plan = plan_lark_event_collector(project=project, config_path=collector, runtime_root=tmp_path / "runtime")
    assert plan["collect_messages"] is True
    assert plan["capture_scope"] == "configured_chat_all"


def test_operation_callback_json_diagnostic_does_not_mark_listener_ready(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, collector = _operation_callback_project(tmp_path)
    runtime_root = tmp_path / "runtime"
    cli = tmp_path / "lark-cli-fixture"
    cli.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "import sys\n"
        "import time\n"
        "event_key = sys.argv[sys.argv.index('consume') + 1]\n"
        "if event_key == 'card.action.trigger':\n"
        "    print(json.dumps({'error': {'code': 'startup_warning'}}), flush=True)\n"
        "else:\n"
        "    time.sleep(0.2)\n",
        encoding="utf-8",
    )
    cli.chmod(0o755)
    captured: list[dict[str, object]] = []
    monkeypatch.setattr(
        event_collector_runtime,
        "handle_goal_channel_operation_callback",
        lambda payload, **kwargs: captured.append({"payload": payload, **kwargs}),
    )

    def runner(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        assert "whoami" in argv
        return subprocess.CompletedProcess(
            args=argv,
            returncode=0,
            stdout=json.dumps({"appId": "cli_operation_fixture"}),
            stderr="",
        )

    result = run_lark_event_collector(
        project=project,
        config_path=collector,
        lark_cli_executable=str(cli),
        runtime_root=runtime_root,
        runner=runner,
    )

    assert result["operation_callback_listener_ready"] is False
    assert result["operation_callback_received_count"] == 0
    assert result["operation_callback_failure_count"] == 0
    assert captured == []


def test_observe_all_joined_omits_thread_context_for_unaddressed_ambient_events_only(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    cfg_dir = project / ".loopx" / "config"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "primary.json").write_text(
        json.dumps(
            {
                "schema_version": "lark_event_inbox_config_v0",
                "enabled": True,
                "inbox_dir": ".loopx/inbox/primary",
                "capture_scope": "configured_chat_all",
                "reply": {
                    "enabled": True,
                    "bot_app_id": "cli_bot_fixture",
                    "bot_open_id": "ou_bot_fixture",
                    "bot_display_name": "FixtureBot",
                    "sender_profile": "fixture-bot",
                    "sender_identity": "bot",
                    "chat_id": "oc_primary_chat",
                    "placement_policy": "source_thread",
                },
            }
        ),
        encoding="utf-8",
    )
    collector = cfg_dir / "collector.json"
    collector.write_text(
        json.dumps(
            {
                "schema_version": "lark_event_collector_config_v1",
                "enabled": True,
                "identity": "bot",
                "profile": "fixture-bot",
                "service_name": "loopx-fixture-joined-thread-ctx",
                "supervisor": "systemd",
                "routes": [
                    {
                        "route_key": "primary",
                        "chat_id": "oc_primary_chat",
                        "event_inbox_config": ".loopx/config/primary.json",
                    }
                ],
                "joined_chats_policy": {
                    "enabled": True,
                    "mode": "observe_all_joined",
                    "inbox_root": ".loopx/inbox/joined-chats",
                    "owner_open_ids": ["ou_owner_fixture"],
                    "reply_template": {
                        "enabled": True,
                        "bot_app_id": "cli_bot_fixture",
                        "bot_open_id": "ou_bot_fixture",
                        "bot_display_name": "FixtureBot",
                        "sender_profile": "fixture-bot",
                        "sender_identity": "bot",
                        "placement_policy": "source_thread",
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    stream_events = [
        {
            "event_id": "evt_joined_ambient",
            "message_id": "om_joined_ambient",
            "chat_id": "oc_joined_busy_chat",
            "root_id": "om_joined_root",
            "thread_id": "omt_joined_thread",
            "create_time": "1734030001000",
            "sender_type": "user",
            "sender_id": "ou_member_a",
            "content": json.dumps({"text": "Ambient thread reply not addressing bot"}),
        },
        {
            "event_id": "evt_joined_mention",
            "message_id": "om_joined_mention",
            "chat_id": "oc_joined_busy_chat",
            "root_id": "om_joined_root",
            "thread_id": "omt_joined_thread",
            "create_time": "1734030002000",
            "sender_type": "user",
            "sender_id": "ou_member_b",
            "content": json.dumps({"text": "@_user_1 please inspect this thread"}),
        },
        {
            "event_id": "evt_primary_ambient",
            "message_id": "om_primary_ambient",
            "chat_id": "oc_primary_chat",
            "root_id": "om_primary_root",
            "thread_id": "omt_primary_thread",
            "create_time": "1734030003000",
            "sender_type": "user",
            "sender_id": "ou_member_c",
            "content": json.dumps({"text": "Primary configured route thread reply"}),
        },
    ]
    cli = tmp_path / "lark-cli-joined-fixture"
    cli.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        f"for row in {stream_events!r}:\n"
        "    print(json.dumps(row), flush=True)\n",
        encoding="utf-8",
    )
    cli.chmod(0o755)

    lookup_by_id: dict[str, dict[str, object]] = {
        "om_joined_ambient": {
            "message_id": "om_joined_ambient",
            "chat_id": "oc_joined_busy_chat",
            "root_id": "om_joined_root",
            "thread_id": "omt_joined_thread",
            "content": "Ambient thread reply not addressing bot",
            "sender": {"id": "ou_member_a", "sender_type": "user"},
            "mentions": [],
        },
        "om_joined_mention": {
            "message_id": "om_joined_mention",
            "chat_id": "oc_joined_busy_chat",
            "root_id": "om_joined_root",
            "thread_id": "omt_joined_thread",
            "content": "@FixtureBot please inspect this thread",
            "sender": {"id": "ou_member_b", "sender_type": "user"},
            "mentions": [{"key": "@_user_1", "name": "FixtureBot", "id": {"open_id": "ou_bot_fixture"}}],
        },
        "om_joined_root": {
            "message_id": "om_joined_root",
            "chat_id": "oc_joined_busy_chat",
            "thread_id": "omt_joined_thread",
            "thread_message_position": "0",
            "content": "Root thread card",
            "sender": {"id": "ou_other_app", "sender_type": "app"},
            "thread_replies": [
                {
                    "message_id": f"om_hist_{idx}",
                    "chat_id": "oc_joined_busy_chat",
                    "thread_id": "omt_joined_thread",
                    "thread_message_position": str(idx + 1),
                    "content": "Historical thread payload " * 80,
                    "sender": {"id": "ou_member_a", "sender_type": "user"},
                }
                for idx in range(10)
            ],
        },
        "om_primary_ambient": {
            "message_id": "om_primary_ambient",
            "chat_id": "oc_primary_chat",
            "root_id": "om_primary_root",
            "thread_id": "omt_primary_thread",
            "content": "Primary configured route thread reply",
            "sender": {"id": "ou_member_c", "sender_type": "user"},
            "mentions": [],
        },
        "om_primary_root": {
            "message_id": "om_primary_root",
            "chat_id": "oc_primary_chat",
            "thread_id": "omt_primary_thread",
            "thread_message_position": "0",
            "content": "Primary thread root",
            "sender": {"id": "ou_member_c", "sender_type": "user"},
            "thread_replies": [
                {
                    "message_id": "om_primary_hist_1",
                    "chat_id": "oc_primary_chat",
                    "thread_id": "omt_primary_thread",
                    "thread_message_position": "1",
                    "content": "Primary prior reply",
                    "sender": {"id": "ou_member_c", "sender_type": "user"},
                }
            ],
        },
    }

    def runner(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        if "whoami" in argv:
            return subprocess.CompletedProcess(
                args=argv, returncode=0, stdout=json.dumps({"appId": "cli_bot_fixture"}), stderr=""
            )
        if "--message-ids" in argv:
            mid = argv[argv.index("--message-ids") + 1]
            msg = lookup_by_id[mid]
            return subprocess.CompletedProcess(
                args=argv, returncode=0, stdout=json.dumps({"ok": True, "data": {"messages": [msg]}}), stderr=""
            )
        raise AssertionError(f"unexpected runner argv: {argv}")

    result = run_lark_event_collector(
        project=project,
        config_path=collector,
        lark_cli_executable=str(cli),
        runtime_root=tmp_path / "runtime",
        runner=runner,
    )
    assert result["ok"] is True
    assert result["captured_count"] == 3

    joined_dirs = [p for p in (project / ".loopx/inbox/joined-chats").iterdir() if p.is_dir()]
    assert len(joined_dirs) == 1
    ambient_saved = json.loads((joined_dirs[0] / "om_joined_ambient.json").read_text(encoding="utf-8"))
    mention_saved = json.loads((joined_dirs[0] / "om_joined_mention.json").read_text(encoding="utf-8"))
    primary_saved = json.loads((project / ".loopx/inbox/primary/om_primary_ambient.json").read_text(encoding="utf-8"))

    assert "thread_context" not in ambient_saved
    assert ambient_saved["root_id"] == "om_joined_root"
    assert ambient_saved["thread_id"] == "omt_joined_thread"
    assert ambient_saved["reply_context_verified"] is True

    assert isinstance(mention_saved.get("thread_context"), dict)
    assert len(mention_saved["thread_context"]["messages"]) == 11

    assert isinstance(primary_saved.get("thread_context"), dict)
    assert len(primary_saved["thread_context"]["messages"]) == 2
