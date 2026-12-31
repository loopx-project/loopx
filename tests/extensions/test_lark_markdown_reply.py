import json

import pytest

from loopx.extensions.lark.outbound import (
    normalize_lark_outbound_text,
    safe_lark_plain_text_fallback,
    lark_markdown_post_content, lark_markdown_preview_matches,
    lark_markdown_readback_matches, normalize_lark_markdown_emphasis,
)

from loopx.extensions.lark.inbox_reply import (
    reply_lark_event_inbox,
    verify_lark_inbox_reply,
)
from test_lark_inbox_reactions import ReplyRunner, _fixture

TEXT = "进展\n\n- **结果**\n  - 证据\n\n```python\nif ok:\n    done()\n```"


def test_historical_raw_markdown_text_receipt_still_recovers_without_resending(tmp_path):
    config, _, project = _fixture(tmp_path, lifecycle=False)
    text = "| Case | Score |\n| --- | --- |\n| original | **0** |"
    attempts = []
    first = reply_lark_event_inbox(project=project, config_path=config,
        message_id="om_reaction_fixture", text=text, content_format="text",
        execute=True, runner=ReplyRunner(readback_text="unavailable"),
        delivery_attempt_recorder=attempts.append)
    assert first["status"] == "sent_unverified"
    recovery = ReplyRunner(readback_text=text)
    verified = verify_lark_inbox_reply(project=project, config_path=config,
        message_id="om_reaction_fixture", text=text, attempt=attempts[0], runner=recovery)
    assert verified["reply_verified"] is True
    assert not any("+messages-send" in call or "+messages-reply" in call for call in recovery.calls)


def test_recalled_reply_with_matching_text_cannot_confirm_send_or_recovery(tmp_path):
    config, _, project = _fixture(tmp_path, lifecycle=False)
    provider = ReplyRunner(readback_text="Matching reply")
    attempts = []

    def recalled(args):
        result = provider(args)
        if "+messages-mget" in args:
            payload = json.loads(result["stdout"])
            payload["items"][0]["deleted"] = True
            result["stdout"] = json.dumps(payload)
        return result

    request = dict(project=project, config_path=config, message_id="om_reaction_fixture", text="Matching reply")
    first = reply_lark_event_inbox(**request, execute=True, runner=recalled, delivery_attempt_recorder=attempts.append)
    assert first["status"] == "sent_unverified"
    retry = verify_lark_inbox_reply(**request, attempt=attempts[0], runner=recalled)
    assert not retry["reply_verified"] and retry["blocker"] == "provider_delivery_mismatch"
    assert verify_lark_inbox_reply(**request, attempt=attempts[0], runner=provider)["reply_verified"]
    assert sum(("+messages-reply" in a or "+messages-send" in a) and "--dry-run" not in a for a in provider.calls) == 1


def test_rich_parts_recheck_native_source_authority_instead_of_using_legacy_membership(tmp_path):
    config, _, project = _fixture(tmp_path, lifecycle=False)
    text = "**完整内容**\n" * 2000
    provider = ReplyRunner()
    checks = []

    def source(profile, chat, message):
        checks.append((profile, chat, message))
        return "Project Review Bot", len(checks) == 1

    def runner(args):
        if "--content" in args:
            return {"returncode": 0, "stdout": json.dumps({"api": [{"body": {
                "msg_type": "post", "content": args[args.index("--content") + 1],
            }}]})}
        return provider(args)

    result = reply_lark_event_inbox(project=project, config_path=config,
        message_id="om_reaction_fixture", text=text, content_format="markdown",
        execute=True, runner=runner, source_authority_verifier=source)
    assert len(checks) == 2 and checks[0] == checks[1]
    assert not result["ok"]
    assert not any(("+messages-send" in a or "+messages-reply" in a) and "--dry-run" not in a for a in provider.calls)


def test_result_attachment_zone_matches_raw_post_and_flattened_cli_readback():
    keys = ("file_first", "file_second")
    content = json.loads(lark_markdown_post_content(TEXT))
    content["files"] = [{"key": key} for key in keys]
    assert lark_markdown_preview_matches(text=TEXT, payload={"api": [{"body": {
        "msg_type": "post", "content": content,
    }}]}, attachment_keys=keys)
    for actual in [{"body": {"content": content}}, {"content": TEXT + '\n\n<file key="file_first" name="first.pdf"/>\n<file key="file_second" name="second.csv"/>'}]:
        assert lark_markdown_readback_matches(text=TEXT, message={"msg_type": "post", **actual}, attachment_keys=keys)
    for tags in ['', '<file key="file_first"/>', '<file key="file_second"/>\n<file key="file_first"/>', '<image key="file_first"/>\n<file key="file_second"/>', '<file key="file_first"/>\n<file key="other"/>']:
        assert not lark_markdown_readback_matches(text=TEXT, message={"msg_type": "post", "content": TEXT + '\n' + tags}, attachment_keys=keys)
    assert not lark_markdown_readback_matches(text=TEXT, message={"msg_type": "post", "body": {"content": content}})


@pytest.mark.parametrize("flattened", [False, True])
def test_result_readback_allows_provider_resource_keys_only_for_exact_file_names(flattened):
    from loopx.extensions.ts_runtime import invoke_ts_module_export

    uploaded = ("file_upload_first", "file_upload_second")
    names = ("first.pdf", "second.csv")
    resources = ("file_message_first", "file_message_second")
    content = json.loads(lark_markdown_post_content(TEXT))
    content["files"] = [{"key": key, "name": name} for key, name in zip(resources, names)]
    message = {"msg_type": "post", **({"content": TEXT + '\n\n' + '\n'.join(
        f'<file key="{key}" name="{name}"/>' for key, name in zip(resources, names))}
        if flattened else {"body": {"content": content}})}
    assert invoke_ts_module_export("packages/loopx-lark/src/markdown-post.ts", "postResourceKeys", {
        "kind": "file", "chatId": "oc_here", "sourceId": "om_source", "parents": [], "text": TEXT,
        "message": dict(message, chat_id="oc_here"), "keys": uploaded, "names": names,
    }) == list(resources)
    assert lark_markdown_readback_matches(text=TEXT, message=message,
        attachment_keys=uploaded, attachment_names=names)
    assert not lark_markdown_readback_matches(text=TEXT, message=message, attachment_keys=uploaded)
    for wrong_names in [("second.csv", "first.pdf"), ("first.pdf", "other.csv"), ("first.pdf",)]:
        assert not lark_markdown_readback_matches(text=TEXT, message=message,
            attachment_keys=uploaded, attachment_names=wrong_names)
    for replacement in ['<image key="file_message_first" name="first.pdf"/>',
                        '<file key="../outside" name="first.pdf"/>',
                        '<file key="file_message_first"/>',
                        '<file key="file_message_first" name="first.pdf"><text>extra</text></file>']:
        changed = {"msg_type": "post", "content": TEXT + '\n' + replacement +
                   '\n<file key="file_message_second" name="second.csv"/>'}
        assert not lark_markdown_readback_matches(text=TEXT, message=changed,
            attachment_keys=uploaded, attachment_names=names)


def test_safe_plain_text_fallback_repairs_presentation_without_forging_mentions():
    text = (
        r"结论：通过\n下一步：@LoopX 管家查看"
        "\n```text\nkeep \\n and @fixture\n```"
    )

    fallback = safe_lark_plain_text_fallback(text)

    assert fallback.startswith("结论：通过\n下一步：＠LoopX 管家查看")
    assert "keep \\n and @fixture" in fallback
    assert normalize_lark_outbound_text(fallback, limit=None, preserve_format=True) == fallback


def test_post_preview_preserves_structure_without_fetching_or_rewriting():
    text = normalize_lark_outbound_text(TEXT, preserve_format=True)
    assert text == TEXT
    content = lark_markdown_post_content(text)
    payload = {"api": [{"body": {"msg_type": "post", "content": content}}]}
    assert lark_markdown_preview_matches(text=text, payload=payload)
    payload["api"][0]["body"]["msg_type"] = "text"
    assert not lark_markdown_preview_matches(text=text, payload=payload)


@pytest.mark.parametrize("change", ["type", "indent", "missing", "mention", "extra_node"])
def test_readback_rejects_delivery_or_content_changes(change):
    content = json.loads(lark_markdown_post_content(TEXT))
    message = {"msg_type": "post", "body": {"content": content}}
    assert lark_markdown_readback_matches(text=TEXT, message=message)
    if change == "type":
        message["msg_type"] = "text"
    elif change == "indent":
        content["zh_cn"]["content"][0][0]["text"] = TEXT.replace("    done", "done")
    elif change == "missing":
        content["zh_cn"]["content"][0][0]["text"] = "进展"
    elif change == "mention":
        message["mentions"] = [{"id": "unexpected"}]
    else:
        content["zh_cn"]["content"][0].append({"tag": "text", "text": "extra"})
    assert not lark_markdown_readback_matches(text=TEXT, message=message)


@pytest.mark.parametrize("placement", ["source_context", "source_thread"])
def test_reply_transport_verifies_post_and_reuses_exact_idempotent_request(tmp_path, placement):
    config, _, project = _fixture(tmp_path, lifecycle=False)
    value = json.loads(config.read_text())
    value["reply"]["placement_policy"] = placement
    config.write_text(json.dumps(value))
    fallback = ReplyRunner()
    calls = []
    def runner(args):
        calls.append(args)
        if "+messages-send" in args or "+messages-reply" in args:
            assert "--markdown" not in args and "--text" not in args
            assert args[args.index("--msg-type") + 1] == "post"
            content = args[args.index("--content") + 1]
            assert json.loads(content)["zh_cn"]["content"][0][0]["text"] == TEXT
            result = {"api": [{"body": {"msg_type": "post", "content": content}}]} if "--dry-run" in args else {"message_id": "om_reply_fixture"}
            return {"returncode": 0, "stdout": json.dumps(result)}
        if "+messages-mget" in args:
            return {"returncode": 0, "stdout": json.dumps({"items": [{
                "message_id": "om_reply_fixture",
                "chat_id": "oc_project_review",
                "msg_type": "post",
                "content": TEXT,
            }]})}
        return fallback(args)
    receipts = [reply_lark_event_inbox(project=project, config_path=config,
        message_id="om_reaction_fixture", text=TEXT, content_format="markdown",
        execute=True, runner=runner) for _ in range(2)]
    assert all(result["reply_verified"] for result in receipts)
    assert receipts[0]["idempotency_key"] == receipts[1]["idempotency_key"]
    sent = [args for args in calls if "--content" in args and "--dry-run" not in args]
    assert sent[0] == sent[1]
    assert ("--reply-in-thread" in sent[0]) == (placement == "source_thread")


def test_markdown_request_with_mentions_keeps_verified_text_transport(tmp_path):
    config, _, project = _fixture(tmp_path, lifecycle=False)
    text = '<at open_id="ou_public_reviewer">Reviewer</at> please review'
    runner = ReplyRunner(readback_text="@_user_1 please review", readback_mentions=[{
        "key": "@_user_1", "id": "ou_public_reviewer", "name": "Reviewer",
    }])
    result = reply_lark_event_inbox(project=project, config_path=config,
        message_id="om_reaction_fixture", text=text, content_format="markdown",
        execute=True, runner=runner)
    assert result["reply_verified"]
    assert result["content_format"] == "text"
    assert all("--content" not in args for args in runner.calls)


@pytest.mark.parametrize(("source", "expected"), [
    ("**委派已完成。**回执可查", "**委派已完成**。回执可查"),
    ("**交给了 `research-agent`。**回执 `example-01` 确认", "**交给了 `research-agent`**。回执 `example-01` 确认"),
    ("**Done.**Next", "**Done**.Next"),
    ("- **设计回顾（草稿）**｜状态：待审", "- **设计回顾（草稿**）｜状态：待审"),
    ("**Release notes (draft)**｜Ready", "**Release notes (draft**)｜Ready"),
    ("**检查完成！**✅", "**检查完成**！✅"),
    ("**一。**后面 **二！**还有", "**一**。后面 **二**！还有"),
])
def test_provider_strong_boundary_preserves_visible_text(source, expected):
    assert normalize_lark_markdown_emphasis(source) == expected
    assert expected.replace("**", "") == source.replace("**", "")
    assert normalize_lark_markdown_emphasis(expected) == expected
    post = json.loads(lark_markdown_post_content(source))
    assert post["zh_cn"]["content"][0][0]["text"] == expected
    assert lark_markdown_preview_matches(text=source, payload={"api": [{"body": {
        "msg_type": "post", "content": post,
    }}]})
    assert lark_markdown_readback_matches(text=source, message={
        "msg_type": "post", "content": expected,
    })
    assert not lark_markdown_readback_matches(text=source, message={
        "msg_type": "post", "content": source,
    })


@pytest.mark.parametrize("source", [
    "**已完成。** 回执确认", "**已完成**。回执确认",
    "**已完成。**！确认", "**Ready.**|Next", "**Price $**$10",
    "**标题**｜下一项", "`**标题（草稿）**｜下一项`",
    "[link](https://example.org/**draft）**｜next)",
    "`**literal。**Next`", "``**literal。**Next``",
    "**带 `**literal。**Next` 的代码。** 已确认",
    r"\*\*literal。\*\*Next", "**unmatched。Next",
    "***nested。***Next", "[link](https://example.org/**path。**Next)",
    "[link](https://example.org/(nested)/**path。**Next)",
    "**[link](https://example.org)**Next", "**`code`**Next",
    "```python\n**literal。**Next\n```", "````md\n**literal。**Next\n````",
    "~~~md\n**literal。**Next\n~~~", "```md\n**literal。**Next",
])
def test_provider_repair_keeps_valid_or_opaque_markdown(source):
    assert normalize_lark_markdown_emphasis(source) == source


@pytest.mark.parametrize(("source", "expected"), [
    ("**交给了 `research-agent`。**回执已确认", "**交给了 `research-agent`**。回执已确认"),
    ("**设计回顾（草稿）**｜待审", "**设计回顾（草稿**）｜待审"),
])
def test_reply_transport_uses_the_provider_repair_and_checks_normalized_readback(tmp_path, source, expected):
    config, _, project = _fixture(tmp_path, lifecycle=False)
    fallback = ReplyRunner()
    def runner(args):
        if "+messages-send" in args or "+messages-reply" in args:
            content = args[args.index("--content") + 1]
            assert json.loads(content)["zh_cn"]["content"][0][0]["text"] == expected
            result = {"api": [{"body": {"msg_type": "post", "content": content}}]} if "--dry-run" in args else {"message_id": "om_reply_fixture"}
            return {"returncode": 0, "stdout": json.dumps(result)}
        if "+messages-mget" in args:
            return {"returncode": 0, "stdout": json.dumps({"items": [{
                "message_id": "om_reply_fixture",
                "chat_id": "oc_project_review",
                "msg_type": "post",
                "content": expected,
            }]})}
        return fallback(args)
    result = reply_lark_event_inbox(project=project, config_path=config,
        message_id="om_reaction_fixture", text=source, content_format="markdown",
        execute=True, runner=runner)
    assert result["reply_verified"] is True
    assert result["content_format"] == "markdown"


def test_send_lark_inbox_message_supports_markdown_and_cli_preserves_upgrade_retry_idempotency(
    tmp_path, monkeypatch
):
    from loopx.cli_commands import lark_inbox as cli_lark_inbox
    from loopx.extensions.lark.inbox_reply import reply_lark_event_inbox, send_lark_inbox_message
    import argparse

    config, _, project = _fixture(tmp_path, lifecycle=False)
    source_id = "om_reaction_fixture"
    fallback = ReplyRunner()
    sent_calls: list[list[str]] = []

    def runner(args):
        if "+messages-send" in args:
            sent_calls.append(list(args))
            content = args[args.index("--content") + 1]
            result = {"api": [{"body": {"msg_type": "post", "content": content}}]} if "--dry-run" in args else {"message_id": "om_send_md"}
            return {"returncode": 0, "stdout": json.dumps(result)}
        if "+messages-mget" in args:
            return {"returncode": 0, "stdout": json.dumps({"items": [{
                "message_id": "om_send_md",
                "chat_id": "oc_project_review",
                "msg_type": "post",
                "content": TEXT,
            }]})}
        return fallback(args)

    sent = send_lark_inbox_message(
        project=project,
        config_path=config,
        text=TEXT,
        content_format="markdown",
        execute=True,
        runner=runner,
    )
    assert sent["reply_verified"] is True
    assert sent["content_format"] == "markdown"
    assert any("--msg-type" in call and "post" in call for call in sent_calls)

    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    cli_lark_inbox.register_lark_inbox_commands(sub, lambda _p: None)
    parsed_reply_default = parser.parse_args(["lark-inbox", "reply", "--message-id", "om_1", "--text", "hi"])
    parsed_reply_md = parser.parse_args(
        ["lark-inbox", "reply", "--message-id", "om_1", "--text", "**hi**", "--content-format", "markdown"]
    )
    parsed_send_default = parser.parse_args(["lark-inbox", "send", "--text", "hi"])
    parsed_send_md = parser.parse_args(
        ["lark-inbox", "send", "--text", "**hi**", "--content-format", "markdown"]
    )
    assert parsed_reply_default.content_format is None
    assert parsed_reply_md.content_format == "markdown"
    assert parsed_send_default.content_format is None
    assert parsed_send_md.content_format == "markdown"

    # Cross-upgrade retry check: omitting --content-format keeps the exact legacy text
    # provider idempotency key so a lost-response retry persists only 1 message.
    for is_reply in (False, True):
        persisted_by_key: dict[str, dict[str, str]] = {}
        attempt_count = 0

        def dedup_runner(args):
            nonlocal attempt_count
            if "+messages-send" in args or "+messages-reply" in args:
                if "--dry-run" in args:
                    text_val = args[args.index("--text") + 1]
                    return {
                        "returncode": 0,
                        "stdout": json.dumps({"api": [{"body": {"msg_type": "text", "content": json.dumps({"text": text_val})}}]}),
                    }
                key = args[args.index("--idempotency-key") + 1]
                attempt_count += 1
                if key not in persisted_by_key:
                    persisted_by_key[key] = {
                        "message_id": f"om_dedup_{len(persisted_by_key) + 1}",
                        "msg_type": "text",
                        "text": args[args.index("--text") + 1],
                    }
                if attempt_count == 1:
                    # Simulate lost response after provider persisted the pre-upgrade text send.
                    return {"returncode": 1, "stdout": "", "stderr": "connection reset by peer"}
                return {"returncode": 0, "stdout": json.dumps({"message_id": persisted_by_key[key]["message_id"]})}
            if "+messages-mget" in args:
                mid = args[args.index("--message-ids") + 1]
                stored = next(item for item in persisted_by_key.values() if item["message_id"] == mid)
                item_payload = {
                    "message_id": mid,
                    "chat_id": "oc_project_review",
                    "msg_type": "text",
                    "content": stored["text"],
                }
                if is_reply:
                    item_payload["parent_id"] = source_id
                    item_payload["root_id"] = source_id
                return {"returncode": 0, "stdout": json.dumps({"items": [item_payload]})}
            return fallback(args)

        if is_reply:
            first = reply_lark_event_inbox(
                project=project, config_path=config, message_id=source_id, text="Retry-safe reply",
                content_format="text", execute=True, runner=dedup_runner,
            )
            second = reply_lark_event_inbox(
                project=project, config_path=config, message_id=source_id, text="Retry-safe reply",
                content_format=parsed_reply_default.content_format, execute=True, runner=dedup_runner,
            )
        else:
            first = send_lark_inbox_message(
                project=project, config_path=config, text="Retry-safe send",
                content_format="text", execute=True, runner=dedup_runner,
            )
            second = send_lark_inbox_message(
                project=project, config_path=config, text="Retry-safe send",
                content_format=parsed_send_default.content_format, execute=True, runner=dedup_runner,
            )
        assert first["ok"] is False
        assert second["status"] == "sent_verified"
        assert len(persisted_by_key) == 1

    seen_formats: list[tuple[str, str]] = []
    monkeypatch.setattr(cli_lark_inbox, "_inbox_context", lambda *_a: (project, config))
    monkeypatch.setattr(cli_lark_inbox, "_resolve_lark_activation", lambda *_a, **_kw: {"ok": True})
    monkeypatch.setattr(cli_lark_inbox, "resolve_routed_lark_inbox_config", lambda **_kw: config)
    monkeypatch.setattr(cli_lark_inbox, "resolve_routed_lark_inbox_route", lambda **_kw: config)
    monkeypatch.setattr(
        cli_lark_inbox,
        "reply_lark_event_inbox",
        lambda **kw: seen_formats.append(("reply_lark_event_inbox", str(kw.get("content_format"))))
        or {"ok": True, "content_format": kw.get("content_format")},
    )
    monkeypatch.setattr(
        cli_lark_inbox,
        "send_lark_inbox_message",
        lambda **kw: seen_formats.append(("send_lark_inbox_message", str(kw.get("content_format"))))
        or {"ok": True, "content_format": kw.get("content_format")},
    )
    for parsed in (parsed_reply_default, parsed_reply_md, parsed_send_default, parsed_send_md):
        assert (
            cli_lark_inbox.handle_lark_inbox_command(
                parsed,
                registry_path=tmp_path / "registry.json",
                runtime_root_arg=None,
                output_format=lambda *_a: "json",
                print_payload=lambda *_a: None,
            )
            == 0
        )
    assert seen_formats == [
        ("reply_lark_event_inbox", "None"),
        ("reply_lark_event_inbox", "markdown"),
        ("send_lark_inbox_message", "None"),
        ("send_lark_inbox_message", "markdown"),
    ]


def test_inbox_reply_default_content_format_config_controls_omitted_format_and_allows_override(tmp_path):
    from loopx.extensions.lark.event_inbox import (
        inspect_lark_event_inbox,
        load_lark_event_inbox_config,
    )
    from loopx.extensions.lark.inbox_reply import send_lark_inbox_message
    from loopx.extensions.lark.joined_chat_speak_policy import parse_joined_chats_policy

    config, _, project = _fixture(tmp_path, lifecycle=False)
    payload = json.loads(config.read_text(encoding="utf-8"))
    payload["reply"]["default_content_format"] = "markdown"
    config.write_text(json.dumps(payload), encoding="utf-8")

    loaded = load_lark_event_inbox_config(project=project, config_path=config)
    assert loaded["reply"]["default_content_format"] == "markdown"
    drained = inspect_lark_event_inbox(project=project, config_path=config)
    assert drained["reply_guidance"]["default_content_format"] == "markdown"

    markdown_calls: list[list[str]] = []
    fallback = ReplyRunner()

    def markdown_runner(args):
        markdown_calls.append(list(args))
        if "+messages-reply" in args or "+messages-send" in args:
            if "--dry-run" in args:
                raw_content = args[args.index("--content") + 1]
                return {
                    "returncode": 0,
                    "stdout": json.dumps({"api": [{"body": {"msg_type": "post", "content": raw_content}}]}),
                }
            return {"returncode": 0, "stdout": json.dumps({"message_id": "om_md_default_1"})}
        if "+messages-mget" in args:
            send_call = next(
                call for call in reversed(markdown_calls)
                if ("+messages-reply" in call or "+messages-send" in call) and "--dry-run" not in call
            )
            is_reply_call = "+messages-reply" in send_call
            item_payload = {
                "message_id": "om_md_default_1",
                "chat_id": "oc_project_review",
                "msg_type": "post",
                "content": TEXT,
            }
            if is_reply_call:
                item_payload["parent_id"] = "om_reaction_fixture"
                item_payload["root_id"] = "om_reaction_fixture"
            return {"returncode": 0, "stdout": json.dumps({"items": [item_payload]})}
        return fallback(args)

    replied = reply_lark_event_inbox(
        project=project,
        config_path=config,
        message_id="om_reaction_fixture",
        text=TEXT,
        execute=True,
        runner=markdown_runner,
    )
    assert replied["reply_verified"] is True
    assert replied["content_format"] == "markdown"
    assert any("+messages-reply" in call and "--msg-type" in call and "post" in call for call in markdown_calls)

    sent = send_lark_inbox_message(
        project=project,
        config_path=config,
        text=TEXT,
        execute=True,
        runner=markdown_runner,
    )
    assert sent["reply_verified"] is True
    assert sent["content_format"] == "markdown"
    assert any("+messages-send" in call and "--msg-type" in call and "post" in call for call in markdown_calls)

    override_runner = ReplyRunner(readback_text="Plain override")
    override_reply = reply_lark_event_inbox(
        project=project,
        config_path=config,
        message_id="om_reaction_fixture",
        text="Plain override",
        content_format="text",
        execute=True,
        runner=override_runner,
    )
    assert override_reply["reply_verified"] is True
    assert override_reply["content_format"] == "text"

    payload["reply"]["default_content_format"] = "html"
    config.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="default_content_format"):
        load_lark_event_inbox_config(project=project, config_path=config)

    parsed_joined = parse_joined_chats_policy(
        {
            "enabled": True,
            "reply_template": {
                "sender_profile": "bot-profile",
                "bot_display_name": "Helper Bot",
                "default_content_format": "markdown",
            },
        },
        root=project,
        collector_profile="bot-profile",
        schema_version="lark_event_collector_config_v1",
    )
    assert parsed_joined["reply_template"]["default_content_format"] == "markdown"

    with pytest.raises(ValueError, match="default_content_format"):
        parse_joined_chats_policy(
            {
                "enabled": True,
                "reply_template": {
                    "sender_profile": "bot-profile",
                    "bot_display_name": "Helper Bot",
                    "default_content_format": "html",
                },
            },
            root=project,
            collector_profile="bot-profile",
            schema_version="lark_event_collector_config_v1",
        )
