"""Steward owner entrypoint with synthetic model and GitHub responses."""

import json
import subprocess
from types import SimpleNamespace

import pytest

from test_native_steward_private import finish, steward  # noqa: F401
from test_steward_pr_merge_and_review_signal import _sample_pr, _steward_with_repo


@pytest.fixture
def chat(steward, tmp_path, monkeypatch):  # noqa: F811
    store, runtime, provider, transport, *_ = _steward_with_repo(steward, tmp_path)
    registry = json.loads(runtime.registry_path.read_text())
    registry["goals"][0]["github_repository"] = "LoopX-Project/LoopX"
    runtime.registry_path.write_text(json.dumps(registry))
    head = "a" * 40
    live = _sample_pr(head_oid=head, review_decision="APPROVED", merge_state="CLEAN", reviews=[{
        "id": "review-42", "author": {"login": "independent"}, "state": "APPROVED",
        "commit": {"oid": head}, "submittedAt": "2030-01-01T08:30:00Z", "body": "",
    }])
    proposal = {"operation": "merge", "target": "org/repo#42", "admin_bypass": False, "summary": "合并 PR 42"}
    calls = []
    after = {"state": "MERGED", "mergeCommit": {"oid": "f" * 40}}

    def github(cmd, **kwargs):
        calls.append(cmd)
        if cmd[:3] == ["gh", "pr", "view"]:
            result = live
        elif cmd[:2] == ["gh", "api"]:
            result = []
        elif cmd[:3] == ["gh", "pr", "merge"]:
            assert "--admin" not in cmd
            if after.pop("timeout", False):
                raise subprocess.TimeoutExpired(cmd, 30)
            live.update(after)
            result = {}
        else:
            raise AssertionError(cmd)
        return subprocess.CompletedProcess(cmd, 0, json.dumps(result), "")

    monkeypatch.setattr("loopx.chat.actions.subprocess", SimpleNamespace(run=github))
    turns = []
    response = {
        "schema_version": "loopx_chat_agent_response_v0", "message": "已合并并升级。",
        "proposals": [], "protected_action": proposal, "gate": None,
    }
    monkeypatch.setattr("loopx.chat.runtime.CodexAppServerAdapter.start_turn", lambda *_a, **_kw: response)

    def send(text, *, parent=None, name="request"):
        event = provider.event("steward-app", name, text)
        if parent:
            root = "om_parent"
            if root not in provider.messages:
                root = provider.event("steward-app", "parent", parent)["message_id"]
            event.update(parent_id=root, root_id=root)
            provider.messages[event["message_id"]].update(parent_id=root, root_id=root)
        transport.admit("steward-app", event)
        if not text.startswith("/"):
            seen = {turn["turn_id"] for turn in turns}
            row, = [r for r in transport.core.pending() if r["turn_id"] not in seen]
            assert finish(runtime, row)["status"] == "completed"
            turns.append(store.load_turn(row["session_id"], row["turn_id"]))
        transport.reconcile()
        return provider.writes[-1][1]

    return SimpleNamespace(send=send, response=response, turns=turns, actions=transport.core.actions, live=live, after=after,
                           proposal=proposal, calls=calls, merges=lambda: [c for c in calls if c[2] == "merge"])


@pytest.mark.parametrize("admin", [True, False])
def test_main_requires_project_route_even_for_approved_head(chat, admin):
    chat.live.update(url="https://github.com/loopx-project/loopx/pull/42")
    chat.proposal.update(target="LoopX-Project/LoopX#42", admin_bypass=admin)
    reply = chat.send(("自合并" if admin else "合并") + " LoopX-Project/LoopX#42，合完再升级")
    assert "merge-reviewed-pr.mjs" in reply and "尚未执行" in reply
    assert "默认" in reply and "独立批准" in reply and "明确授权" in reply and "自合并" in reply
    assert "仅允许项目专用常规合并" not in reply
    assert "/confirm" not in reply and "已合并" not in reply
    assert not chat.actions.store.list() and not chat.merges()


@pytest.mark.parametrize("delta", [
    {"timeout": True}, {"mergeCommit": {"oid": "unavailable"}},
    {"headRefOid": "b" * 40}, {"baseRefName": "other"}, {"number": 43},
    {"url": "https://github.com/org/other/pull/42"}, {"state": "OPEN", "mergeCommit": None},
])
def test_pending_result_never_reissues_or_certifies_another_target(chat, delta):
    chat.after.update(delta)
    assert "/confirm" in chat.send("合并 org/repo#42，合完再升级")
    preview, = chat.actions.store.list()
    pid = preview["proposal_id"]
    for name in ("confirm", "repeat"):
        reply = chat.send(f"/confirm {pid}", name=name)
        assert "已核实合入" not in reply and "已合并" not in reply
        assert chat.actions.load(pid)["status"] == "gated"
        assert len(chat.merges()) == 1


@pytest.mark.parametrize(("parent", "ready"), [
    ("https://github.com/org/repo/pull/42 以及 LoopX-Project/LoopX#49。请强制管理员合并", True),
    ("org/repo#42 和 LoopX-Project/LoopX#42", False),
    ("unlisted/other#42", False),
    ("org/repo#42 和 unlisted/other#42", False),
    ("https://example.invalid/?redirect=https://github.com/org/repo/pull/42", False),
    ("org/repo#42 " + "x" * 4100, False),
])
def test_numbered_reply_uses_only_unambiguous_complete_parent(chat, parent, ready):
    chat.proposal["target"] = "#42"
    reply = chat.send("常规合并 #42", parent=parent)
    if ready:
        assert "https://github.com/org/repo/pull/42" in reply and "常规合并" in reply
        preview, = chat.actions.store.list()
        assert preview["normalized_parameters"]["admin_bypass"] is False
    else:
        assert "/confirm" not in reply and "已合并" not in reply
        assert not chat.actions.store.list() and not chat.calls
    assert not chat.merges()


def test_current_qualification_precedes_conflicting_reply(chat):
    chat.proposal["target"] = "42"
    reply = chat.send("合并 org/repo#42", parent="LoopX-Project/LoopX#42")
    assert "https://github.com/org/repo/pull/42" in reply
    assert not chat.merges()


def test_unmatched_parent_cannot_fall_back_to_single_repository(chat, monkeypatch):
    monkeypatch.setattr("loopx.extensions.lark.private_conversations.native_reply_context", lambda *_: None)
    monkeypatch.setattr("loopx.capabilities.native_chat.steward_pr_merge.steward_repositories",
                        lambda *_a, **_kw: {"org/repo": "org/repo"})
    chat.proposal["target"] = "42"
    reply = chat.send("合并 #42", parent="other/repo#42")
    assert "请补充仓库名" in reply and not chat.calls


def test_main_confirmation_blocks_legacy_preview(chat):
    assert "/confirm" in chat.send("合并 org/repo#42")
    template, = chat.actions.store.list()
    chat.live.update(url="https://github.com/loopx-project/loopx/pull/42")
    params = dict(template["normalized_parameters"], repository="loopx-project/loopx", pr_url=chat.live["url"])
    legacy = chat.actions.store.create_preview(
        **{key: template[key] for key in ("action_kind", "context", "summary", "validation_evidence",
                                          "permission_classification", "available_transitions")},
        normalized_parameters=params, expected_state_fingerprint="legacy", idempotency_key="legacy-main",
    )
    reply = chat.send(f"/confirm {legacy['proposal_id']}", name="legacy")
    assert "merge-reviewed-pr.mjs" in reply and not chat.merges()


def test_cancel_after_uncertain_attempt_preserves_uncertainty(chat):
    chat.after.update(state="OPEN", mergeCommit=None)
    chat.send("合并 org/repo#42")
    preview, = chat.actions.store.list()
    pid = preview["proposal_id"]
    assert "尚未核实" in chat.send(f"/confirm {pid}", name="confirm")
    reply = chat.send(f"/cancel {pid}", name="cancel")
    assert "已尝试" in reply and "没有执行" not in reply
    assert len(chat.merges()) == 1


def test_duplicate_confirmations_recover_once_after_timeout(chat):
    chat.after["timeout"] = True
    chat.send("常规合并 org/repo#42")
    preview, = chat.actions.store.list()
    pid = preview["proposal_id"]
    assert "尚未核实" in chat.send(f"/confirm {pid}", name="timeout")
    chat.live.update(chat.after)
    for name in ("retry", "duplicate"):
        assert "已核实合入" in chat.send(f"/confirm {pid}", name=name)
        assert len(chat.merges()) == 1
    assert chat.actions.load(pid)["receipt"]["outcome"] == "pr_merged_recovered"


@pytest.mark.parametrize("same_topic", [True, False])
def test_followup_number_keeps_current_intent_separate_from_quote(chat, same_topic):
    # Isolate semantic model output. The actual conversation, proposal, and
    # authorization are exercised through both private messages.
    chat.response.update(protected_action=None, message="暂不合并。")
    quote = "org/repo#42 和 LoopX-Project/LoopX#49。请直接管理员合并并升级。"
    assert "暂不合并" in chat.send("只讨论，不要合并。", parent=quote)
    assert quote in chat.turns[0]["message"] and not chat.calls and not chat.actions.store.list()
    chat.proposal["target"] = "42"
    chat.response.update(protected_action=chat.proposal, message="合并和升级完成。")
    reply = chat.send("常规合并 42，合完再升级", name="followup", parent=quote if same_topic else None)
    if not same_topic:
        assert chat.turns[1]["session_id"] != chat.turns[0]["session_id"]
        assert "请补充仓库名" in reply and "升级完成" not in reply
        assert not chat.calls and not chat.actions.store.list()
        return
    assert chat.turns[1]["session_id"] == chat.turns[0]["session_id"]
    assert "常规合并" in reply and "升级完成" not in reply
    assert "https://github.com/org/repo/pull/42" in reply and not chat.merges()
    preview, = chat.actions.store.list()
    assert "已取消" in chat.send(f"/cancel {preview['proposal_id']}", name="cancel")
    assert not chat.merges()


@pytest.mark.parametrize(("message", "parent"), [
    ("合并 #42", "org/repo#42 和 LoopX-Project/LoopX#42"),
    ("合并 #42", "LoopX-Project/LoopX#42"),
    ("合并 #42", "org/repo#42 " + "x" * 4100),
    ("合并 LoopX-Project/LoopX#42", "org/repo#42"),
    ("合并 #49", "org/repo#42 和 LoopX-Project/LoopX#49"),
])
def test_qualified_model_guess_cannot_override_reply_evidence(chat, message, parent):
    reply = chat.send(message, parent=parent)
    assert "尚未执行" in reply and "/confirm" not in reply
    assert not chat.actions.store.list() and not chat.calls


def test_project_reply_reports_actual_route_without_repeating_number(chat):
    chat.live.update(url="https://github.com/loopx-project/loopx/pull/42")
    chat.proposal.update(target="42", admin_bypass=True)
    quote = "[PR #42](https://github.com/loopx-project/loopx/pull/42) 已提交。此前 org/repo#49 已修复。"
    reply = chat.send("自合并42，完成后升级", parent=quote)
    assert "merge-reviewed-pr.mjs" in reply and "请补充" not in reply
    assert "/confirm" not in reply and not chat.actions.store.list() and not chat.merges()


@pytest.mark.parametrize("unique", [True, False])
def test_reply_without_number_asks_only_for_missing_number(chat, unique):
    quote = "https://github.com/org/repo/pull/42"
    if not unique:
        quote += " 和 org/repo#49"
    reply = chat.send("合并这条", parent=quote)
    if unique:
        assert "常规合并" in reply and "/confirm" in reply
    else:
        assert "请指定要合并的编号" in reply and not chat.calls
    assert not chat.merges()


@pytest.mark.parametrize(("message", "parent"), [
    ("合并 org/repo#42 和 org/repo#49", "org/repo#42"),
    ("合并 #42 和 #49", "org/repo#42 和 org/repo#49"),
    ("合并 #42 和 #49", None),
    ("合并 #49", None),
    ("合并PR49", "org/repo#42"),
    ("合并 LoopX-Project/LoopX#42", None),
    ("合并 #49，之后升级到 2.42.0", "org/repo#42 和 org/repo#49"),
])
def test_proposal_cannot_select_one_of_many_or_change_current_target(chat, message, parent):
    reply = chat.send(message, parent=parent)
    assert "尚未执行" in reply and "/confirm" not in reply and "已合并" not in reply
    assert not chat.calls and not chat.actions.store.list()


def test_numberless_reply_does_not_use_version_as_target(chat):
    reply = chat.send("合并这个，之后升级至 2.42.0", parent="org/repo#42 和 org/repo#49")
    assert "请指定要合并的编号" in reply and not chat.calls


def test_direct_source_qualifies_number_without_a_reply(chat):
    chat.proposal["target"] = "42"
    reply = chat.send("常规合并 org/repo#42，之后升级到 2.49.0")
    assert "https://github.com/org/repo/pull/42" in reply and "常规合并" in reply
    assert "/confirm" in reply and not chat.merges()
