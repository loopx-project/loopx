"""Complete rich replies use provider bytes and survive partial delivery."""

import json
from contextlib import contextmanager
from pathlib import Path

import pytest

from loopx.extensions.lark.inbox_reply import (
    reply_lark_event_inbox,
    verify_lark_inbox_reply,
)
from loopx.extensions.lark.outbound import (
    LarkOutboundTextError,
    split_lark_markdown_posts,
    post_request_bytes,
)
from loopx.extensions.lark.post_delivery import attachment_reply
from test_lark_inbox_reactions import ReplyRunner, _fixture


class RichProvider(ReplyRunner):
    def __init__(self):
        super().__init__()
        self.messages = {}
        self.sent = []
        self.unreadable = set()
        self.no_locator = False
        self.fail_after_write = False
        self.ascii_wire = False

    def __call__(self, args):
        if "+messages-send" in args or "+messages-reply" in args:
            self.calls.append(list(args))
            assert "--text" not in args
            content = json.loads(args[args.index("--content") + 1])
            keys = [args[i + 1] for i, arg in enumerate(args) if arg == "--attachment"]
            if keys:
                content["files"] = [{"key": key} for key in keys]
            body = {
                "msg_type": "post",
                "content": json.dumps(
                    content, ensure_ascii=self.ascii_wire, separators=(",", ":")
                ),
                "uuid": args[args.index("--idempotency-key") + 1],
                "receive_id": "oc_project_review",
            }
            if "--dry-run" in args:
                return {
                    "returncode": 0,
                    "stdout": json.dumps({"api": [{"body": body}]}),
                }
            assert (
                len(
                    json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
                )
                <= 30_000
            )
            mid = f"om_part_{len(self.sent)}"
            self.sent.append(content)
            self.messages[mid] = {
                "message_id": mid,
                "chat_id": "oc_project_review",
                "msg_type": "post",
                "body": {"content": content},
            }
            return {
                "returncode": int(self.fail_after_write),
                "stdout": json.dumps({} if self.no_locator else {"message_id": mid}),
            }
        if "+messages-mget" in args:
            self.calls.append(list(args))
            mid = args[args.index("--message-ids") + 1]
            return {
                "returncode": int(mid in self.unreadable),
                "stdout": json.dumps({"items": [self.messages[mid]]}),
            }
        return super().__call__(args)


def send(tmp_path, provider, text, **options):
    config, _, project = _fixture(tmp_path, lifecycle=False)
    args = dict(
        project=project,
        config_path=config,
        message_id="om_reaction_fixture",
        text=text,
        content_format="markdown",
        execute=True,
        runner=provider,
    )
    return args, reply_lark_event_inbox(**args, **options)


def resume(args, attempt, **options):
    return verify_lark_inbox_reply(
        **{
            key: val
            for key, val in args.items()
            if key not in {"content_format", "execute"}
        },
        attempt=attempt,
        **options,
    )


@pytest.mark.parametrize("markdown", [False, True])
@pytest.mark.parametrize("fault", ["failed", "bad_status", "error_code", "extra_call", "ambiguous"])
def test_preview_rejects_failed_or_multiple_requests_before_dispatch(tmp_path, markdown, fault):
    config, _, project = _fixture(tmp_path, lifecycle=False)
    provider = RichProvider() if markdown else ReplyRunner(readback_text="Ready")
    attempts = []

    def runner(args):
        result = provider(args)
        if "--dry-run" not in args:
            return result
        data = json.loads(result["stdout"])
        calls = data.get("data", data)["api"]
        if fault == "error_code":
            data["code"] = 1
        elif fault == "extra_call":
            calls.append({"body": {"content": "unexpected"}})
        elif fault == "ambiguous":
            data = {"api": calls, "data": {"api": calls}}
        else:
            data["ok"] = False if fault == "failed" else "true"
        return {**result, "stdout": json.dumps(data)}

    result = reply_lark_event_inbox(project=project, config_path=config, message_id="om_reaction_fixture",
        text="Ready", content_format="markdown" if markdown else "text", execute=True, runner=runner,
        delivery_attempt_recorder=attempts.append)
    assert result["blocker"] == "lark_inbox_reply_provider_preview_mismatch"
    assert not attempts and not result["provider_preview_verified"]
    assert not any(("+messages-reply" in call or "+messages-send" in call) and "--dry-run" not in call
                   for call in provider.calls)


@pytest.mark.parametrize("fault", ["missing", "changed", "rewound"])
def test_resume_cannot_replace_the_verified_plan_at_lock_acquisition(tmp_path, monkeypatch, fault):
    from loopx.extensions.lark import post_delivery

    provider = RichProvider()
    provider.unreadable.add("om_part_0")
    attempts = []
    args, _ = send(tmp_path, provider, "测" * 20000, delivery_attempt_recorder=attempts.append)
    provider.unreadable.clear()
    journal = next(Path(args["project"]).glob("**/manager-delivery/parts/*.json"))
    lock = post_delivery.exclusive_file_lock

    @contextmanager
    def concurrent_write(*params, **options):
        with lock(*params, **options):
            if fault == "missing":
                journal.unlink()
            else:
                state = json.loads(journal.read_text())
                if fault == "rewound":
                    # A different writer lost the locator after prefix readback.
                    for key in ("delivery_part_started", "delivery_part_attempts", "delivery_part_attempt"):
                        state.pop(key, None)
                else:
                    state["request_template"]["uuid"] = "other"
                journal.write_text(json.dumps(state))
            yield

    monkeypatch.setattr(post_delivery, "exclusive_file_lock", concurrent_write)
    result = resume(args, attempts[0], resume_parts=True)
    assert result["blocker"] == ("provider_verification_unavailable" if fault == "missing"
                                 else "provider_delivery_intent_conflict")
    assert len(provider.sent) == 1 and journal.exists() == (fault != "missing")


@pytest.mark.parametrize(
    "body",
    ["测😀" * 9000, '"\\' * 12000, "x" * 310000],
    ids=["unicode", "escaping", "over-eight"],
)
def test_byte_packing_keeps_every_character_without_a_part_cap(body):
    template = {"msg_type": "post", "uuid": "a" * 50, "receive_id": "oc_fixture"}
    parts = split_lark_markdown_posts(body, template)
    assert "".join(part.split("\n\n", 1)[1] for part in parts) == body
    assert all(post_request_bytes(part, template) <= 30000 for part in parts)
    assert post_request_bytes(parts[0], template) >= 29990
    if len(body) > 300000:
        assert len(parts) > 8


def test_split_keeps_code_fences_tables_links_and_complete_data():
    code = "```python\n" + "    print('测')\n" * 5000 + "```"
    parts = split_lark_markdown_posts(code, {"msg_type": "post"})
    assert len(parts) > 1
    assert all(part.count("```") == 2 for part in parts)
    assert sum(part.count("print('测')") for part in parts) == 5000
    table = "| Case | Score |\n| --- | --- |\n" + "".join(
        f"| item-{i} | **0 / unknown** |\n" for i in range(4000)
    )
    parts = split_lark_markdown_posts(table, {"msg_type": "post"})
    assert all("| Case | Score |\n| --- | --- |" in part for part in parts)
    assert sum(part.count("| item-") for part in parts) == 4000
    link = "[source](https://example.org/" + "x" * 5000 + ")"
    parts = split_lark_markdown_posts(
        "a" * 29000 + link + "b" * 2000, {"msg_type": "post"}
    )
    assert sum(link in part for part in parts) == 1


def test_table_split_preserves_the_persisted_part_plan():
    template = {
        "msg_type": "post",
        "content": json.dumps({
            "zh_cn": {"content": [[{"tag": "md", "text": "示例"}]]},
            "files": [{"key": "asset_fixture"}],
        }, ensure_ascii=True, separators=(",", ":")),
    }
    header = "| Case | Score |\n| --- | --- |\n"
    rows = [f"| r{i} | 测😀 |" + ("\n" if i < 5 else "") for i in range(6)]
    introduction = "Existing introduction. " * 2 + "\n\n"
    limit = post_request_bytes("（4/4）\n\n" + header + rows[0] + rows[1], template)

    expected = [
        f"（1/4）\n\n{introduction}",
        f"（2/4）\n\n{header}{rows[0]}{rows[1]}",
        f"（3/4）\n\n{header}{rows[2]}{rows[3]}",
        f"（4/4）\n\n{header}{rows[4]}{rows[5]}",
    ]
    parts = split_lark_markdown_posts(introduction + header + "".join(rows), template, max_bytes=limit)
    assert parts == expected
    assert all(post_request_bytes(part, template) <= limit for part in parts)

@pytest.mark.parametrize("element", [
    "[source](https://example.org/" + "x" * 5000 + ")",
    "`" + "x" * 5000 + "`",
], ids=["link", "inline-code"])
def test_real_entry_moves_protected_element_to_a_fresh_post(tmp_path, element):
    text = "P" * 28000 + "\n\n" + element + "z" * 35000
    provider = RichProvider()
    _, result = send(tmp_path, provider, text)
    assert result["ok"] and result["reply_verified"]
    bodies = [m["zh_cn"]["content"][0][0]["text"] for m in provider.sent]
    # The paragraph break becomes a message boundary; no authored data may go.
    assert bodies[0].split("\n\n", 1)[1] == "P" * 28000
    assert "".join(body.split("\n\n", 1)[1] for body in bodies[1:]) == element + "z" * 35000
    assert sum(element in body for body in bodies) == 1


@pytest.mark.parametrize("block", [
    "[source](https://example.org/" + "x" * 31000 + ")",
    "| Case | Value |\n| --- | --- |\n| row | " + "x" * 31000 + " |\n",
], ids=["link", "table-row"])
def test_unrepresentable_atomic_block_stays_pending_without_any_send(tmp_path, block):
    provider = RichProvider()
    with pytest.raises(LarkOutboundTextError, match="exceeds the provider"):
        send(tmp_path, provider, "P" * 28000 + "\n\n" + block)
    assert provider.sent == []


@pytest.mark.parametrize("escaped_unicode", [False, True])
def test_real_entry_splits_rich_posts_and_recovers_only_unsent_parts(
    tmp_path, escaped_unicode
):
    provider = RichProvider()
    provider.ascii_wire = escaped_unicode
    provider.unreadable.add("om_part_0")
    text = "## Findings\n\n" + "完整字段与来源。" * 6000
    attempts = []
    args, first = send(
        tmp_path, provider, text, delivery_attempt_recorder=attempts.append
    )
    assert first["reply_verified"] is False and len(provider.sent) == 1
    assert attempts and attempts[0]["message_ref"].startswith("lark-parts:")
    assert len({json.dumps(item, sort_keys=True) for item in attempts}) == 1
    # Verify-only recovery cannot send a tail, including after a restart.
    assert resume(args, attempts[0])["reply_verified"] is False
    assert len(provider.sent) == 1
    provider.unreadable.clear()
    complete = resume(args, attempts[0], resume_parts=True)
    assert complete["reply_verified"] and complete["ok"]
    assert complete["content_format"] == "markdown"
    sent = len(provider.sent)
    assert sent > 1
    assert resume(args, attempts[0], resume_parts=True)["reply_verified"]
    assert len(provider.sent) == sent
    assert all("--text" not in call for call in provider.calls)
    content = "".join(
        m["zh_cn"]["content"][0][0]["text"].split("\n\n", 1)[1] for m in provider.sent
    )
    assert content == text


@pytest.mark.parametrize("loss", ["locator", "response"])
def test_ambiguous_part_never_resends_or_reports_completion(tmp_path, loss):
    provider = RichProvider()
    provider.no_locator = loss == "locator"
    provider.fail_after_write = loss == "response"
    attempts = []
    args, result = send(
        tmp_path, provider, "测" * 20000, delivery_attempt_recorder=attempts.append
    )
    assert not result["reply_verified"] and len(provider.sent) == 1 and attempts
    assert not resume(args, attempts[0], resume_parts=True)["reply_verified"]
    assert len(provider.sent) == 1


def test_each_part_rechecks_source_and_keeps_the_original_review_hook(tmp_path):
    provider = RichProvider()
    observations = []
    reviews = []

    def authority(profile, chat, message):
        observations.append((profile, chat, message))
        return "Project Review Bot", len(observations) < 3

    _, result = send(
        tmp_path,
        provider,
        "测" * 24000,
        source_authority_verifier=authority,
        before_send=lambda intent: (
            reviews.append(intent) or {"continue_delivery": True}
        ),
    )
    assert not result["reply_verified"] and len(provider.sent) == 1
    assert len(set(observations)) == 1 and len(reviews) == 1


@pytest.mark.parametrize("fault", ["hole", "lost_cursor", "advanced_count", "invalid_attempts", "missing_count"])
def test_resume_requires_an_intact_prefix(tmp_path, fault):
    provider = RichProvider()
    provider.unreadable.add("om_part_0")
    attempts = []
    args, _ = send(tmp_path, provider, "测" * 20000, delivery_attempt_recorder=attempts.append)
    provider.unreadable.clear()
    journal = next(Path(args["project"]).glob("**/manager-delivery/parts/*.json"))
    state = json.loads(journal.read_text())
    if fault == "hole":
        state["delivery_part_attempts"]["2"] = state["delivery_part_attempts"]["0"]
    elif fault == "lost_cursor":
        state.pop("delivery_part_attempt")
        state.pop("delivery_part_started")
    elif fault == "missing_count":
        state.pop("delivery_part_count")
    elif fault == "invalid_attempts":
        state["delivery_part_attempts"] = None
    else:
        state["delivery_parts_sent"] = 2
    journal.write_text(json.dumps(state))
    result = resume(args, attempts[0], resume_parts=True)
    assert not result["reply_verified"] and len(provider.sent) == 1


def test_changed_intent_or_part_plan_is_rejected_without_a_write(tmp_path):
    provider = RichProvider()
    provider.unreadable.add("om_part_0")
    attempts = []
    args, _ = send(
        tmp_path, provider, "测" * 20000, delivery_attempt_recorder=attempts.append
    )
    changed = {**args, "text": args["text"] + "changed"}
    assert (
        resume(changed, attempts[0], resume_parts=True)["blocker"]
        == "provider_delivery_intent_conflict"
    )
    journal = next(
        Path(args["project"]).glob(
            ".loopx/inbox/feedback/manager-delivery/parts/*.json"
        )
    )
    state = json.loads(journal.read_text())
    state["delivery_parts"][1] = "other content"
    journal.write_text(json.dumps(state))
    assert (
        resume(args, attempts[0], resume_parts=True)["blocker"]
        == "provider_delivery_intent_conflict"
    )
    assert len(provider.sent) == 1


def test_attachments_stay_on_last_concrete_post(tmp_path):
    provider = RichProvider()
    attempts = []
    args, result = send(
        tmp_path,
        provider,
        "测" * 20000,
        delivery_attempt_recorder=attempts.append,
        attachment_keys=("file_fixture",),
    )
    assert result["reply_verified"]
    assert all("files" not in content for content in provider.sent[:-1])
    assert provider.sent[-1]["files"] == [{"key": "file_fixture"}]
    part, last = attachment_reply(
        project=args["project"],
        config_path=args["config_path"],
        attempt=attempts[-1],
        text=args["text"],
    )
    assert last["message_ref"] == f"om_part_{len(provider.sent) - 1}"
    assert part.endswith("测")


@pytest.mark.parametrize(
    "mutation",
    [
        lambda state: state.update(delivery_parts=[]),
        lambda state: state.pop("delivery_parts", None),
        lambda state: state.pop("delivery_part_attempts", None),
        lambda state: state["delivery_part_attempts"].pop(
            str(len(state["delivery_parts"]) - 1), None
        ),
    ],
    ids=["empty-parts", "missing-parts", "missing-attempts", "missing-last-attempt"],
)
def test_attachment_reply_rejects_empty_or_missing_part_attempts(tmp_path, mutation):
    provider = RichProvider()
    attempts = []
    args, result = send(
        tmp_path,
        provider,
        "测" * 20000,
        delivery_attempt_recorder=attempts.append,
    )
    assert result["reply_verified"]
    journal = next(
        Path(args["project"]).glob(
            ".loopx/inbox/feedback/manager-delivery/parts/*.json"
        )
    )
    state = json.loads(journal.read_text())
    mutation(state)
    journal.write_text(json.dumps(state))
    with pytest.raises(ValueError, match="unavailable"):
        attachment_reply(
            project=args["project"],
            config_path=args["config_path"],
            attempt=attempts[-1],
            text=args["text"],
        )


def test_preview_and_denied_review_do_not_write_or_record_an_attempt(tmp_path):
    provider = RichProvider()
    config, _, project = _fixture(tmp_path, lifecycle=False)
    args = dict(
        project=project,
        config_path=config,
        message_id="om_reaction_fixture",
        text="测" * 20000,
        content_format="markdown",
        runner=provider,
    )
    preview = reply_lark_event_inbox(**args, provider_preflight=True)
    assert (
        preview["content_format"] == "markdown" and preview["delivery_part_count"] > 1
    )
    assert not provider.sent
    assert not list(Path(project).glob("**/manager-delivery/parts/*.json"))
    attempts, reviewed = [], []

    class Review:
        def __call__(self, intent):
            pytest.fail("review must bind the actual destination")

        def for_destination(self, chat):
            reviewed.append(chat)
            return lambda intent: {"continue_delivery": False}

    result = reply_lark_event_inbox(
        **args,
        execute=True,
        before_send=Review(),
        delivery_attempt_recorder=attempts.append,
    )
    assert not result["reply_verified"] and not provider.sent and not attempts
    assert reviewed == ["oc_project_review"]


@pytest.mark.parametrize("fault", ["source", "destination", "missing-journal"])
def test_recovery_fences_unavailable_source_destination_or_journal(tmp_path, fault):
    provider = RichProvider()
    provider.unreadable.add("om_part_0")
    attempts = []
    args, _ = send(
        tmp_path, provider, "测" * 20000, delivery_attempt_recorder=attempts.append
    )
    provider.unreadable.clear()
    options = {}
    if fault == "source":
        options["source_authority_verifier"] = lambda *_: ("Project Review Bot", False)
    elif fault == "destination":
        config = json.loads(Path(args["config_path"]).read_text())
        config["reply"]["chat_id"] = "oc_other"
        Path(args["config_path"]).write_text(json.dumps(config))
    else:
        next(Path(args["project"]).glob("**/manager-delivery/parts/*.json")).unlink()
    assert not resume(args, attempts[0], resume_parts=True, **options)["reply_verified"]
    assert len(provider.sent) == 1


def test_unexpected_preview_encoding_fails_without_recursing_or_text_fallback(tmp_path):
    provider = RichProvider()

    def html_escaped_preview(args):
        result = provider(args)
        if "--dry-run" in args:
            value = json.loads(result["stdout"])
            body = value["api"][0]["body"]
            body["content"] = body["content"].replace("<", "\\u003c")
            return {**result, "stdout": json.dumps(value)}
        return result

    with pytest.raises(LarkOutboundTextError, match="serialization"):
        send(tmp_path, html_escaped_preview, "<" * 6000)
    assert provider.sent == []


def test_once_grant_revoked_during_tail_preview_stops_before_write(tmp_path):
    from loopx.extensions.lark.joined_chat_speak_policy import joined_chat_route_key

    provider = RichProvider()
    config, inbox, project = _fixture(tmp_path, lifecycle=False)
    chat = "oc_project_review"
    mid = "om_reaction_fixture"
    target = inbox.with_name(joined_chat_route_key(chat))
    inbox.rename(target)
    config.write_text(json.dumps({**json.loads(config.read_text()), "inbox_dir": str(target.relative_to(project))}))
    policy = target.parent / "joined-chat-speak-policy.json"
    grant = json.dumps({"schema_version": "lark_joined_chat_speak_policy_v0",
                        "chats": {chat: {"approved_message_ids": [mid]}}})
    policy.write_text(grant)
    attempts = []

    def revoke(args):
        result = provider(args)
        if "--dry-run" in args and len(provider.sent) == 1 and policy.exists():
            policy.unlink()
        return result

    args = dict(project=project, config_path=config, message_id=mid, text="测" * 24000, runner=revoke)
    first = reply_lark_event_inbox(**args, content_format="markdown", execute=True,
                                   delivery_attempt_recorder=attempts.append)
    assert not first["reply_verified"] and len(provider.sent) == 1
    assert not resume(args, attempts[0], resume_parts=True)["reply_verified"]
    assert len(provider.sent) == 1
    policy.write_text(grant)
    args["runner"] = provider
    complete = resume(args, attempts[0], resume_parts=True)
    assert complete["reply_verified"]
    assert len(provider.sent) == complete["delivery_part_count"]
    assert mid not in json.loads(policy.read_text())["chats"][chat]["approved_message_ids"]


@pytest.mark.parametrize("retry", ["direct", "locator"])
def test_a_broken_prefix_never_authorizes_a_fresh_post(tmp_path, retry):
    provider = RichProvider()
    provider.unreadable.add("om_part_0")
    attempts = []
    args, _ = send(tmp_path, provider, "测" * 20000, delivery_attempt_recorder=attempts.append)
    provider.unreadable.clear()
    journal = next(tmp_path.glob("**/manager-delivery/parts/*.json"))
    state = json.loads(journal.read_text())
    state.pop("delivery_part_started")
    state.pop("delivery_part_attempt")
    journal.write_text(json.dumps(state))
    reads = len(provider.calls)
    result = reply_lark_event_inbox(**args) if retry == "direct" else resume(args, attempts[0], resume_parts=True)
    assert len(provider.sent) == 1
    assert result["blocker"] == "provider_delivery_intent_conflict"
    assert not any("+messages-mget" in call for call in provider.calls[reads:])



def test_rechecking_an_unconfirmed_locator_does_not_send_a_stall_notice(tmp_path):
    provider = RichProvider()
    provider.unreadable.add("om_part_0")
    attempts = []
    args, _ = send(tmp_path, provider, "测" * 20000, delivery_attempt_recorder=attempts.append)
    for _ in range(3):
        assert not resume(args, attempts[0], resume_parts=True)["reply_verified"]
    assert len(provider.sent) == 1
    provider.unreadable.clear()
    reads = len(provider.calls)
    assert resume(args, attempts[0], resume_parts=True)["reply_verified"]
    assert sum("+messages-mget" in call for call in provider.calls[reads:]) == len(provider.sent)
