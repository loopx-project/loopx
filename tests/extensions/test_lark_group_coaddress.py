"""Two App listeners share a Goal and chat, with isolated Inbox and provider doubles."""

from copy import deepcopy
import json
import subprocess

import pytest

from loopx.extensions.lark import goal_topic_runtime as runtime
from loopx.extensions.lark.goal_channel_contracts import read_goal_channel_binding
from loopx.extensions.lark.goal_topic_connections import connect_lark_goal_topic
from test_lark_direct_group_dispatch import _direct_connection, _event
from test_lark_goal_topic_connections import APP_ID, _upgrade_fixture
from test_lark_goal_topic_runtime import _reply_runner


@pytest.fixture
def listeners(tmp_path, monkeypatch):
    manager_dir = tmp_path / "manager"
    worker_dir = tmp_path / "worker"
    manager_dir.mkdir()
    worker_dir.mkdir()
    options = _direct_connection(manager_dir)
    kwargs, _ = _upgrade_fixture(worker_dir, agent_id="agent-beta", peers=True)
    connect_lark_goal_topic(
        **kwargs,
        agent_id="agent-beta",
        session_id="worker-session",
        ingress_mode="session_queue",
    )
    worker_connections = read_goal_channel_binding(kwargs["binding_path"])["bindings"]["goal-alpha"]["connections"]
    worker = next(iter(worker_connections.values()))
    worker["target_ref"] = "worker-target"
    worker["topic"]["root_message_id"] = worker["channel"]["pinned_message_id"] = "om_worker_root"
    goal = options["binding_payloads"]["goal-alpha"]["bindings"]["goal-alpha"]
    assert worker["connection_id"] not in goal["connections"]
    goal["connections"].update(worker_connections)
    targets = options["target_payload"]["targets"]
    target = deepcopy(targets["mew-product"])
    target["name"] = "worker-target"
    target["identity"].update(sender_profile="worker", bot_app_id="cli_worker")
    targets["worker-target"] = target

    monkeypatch.setattr(runtime, "ensure_lark_event_inbox_received_reaction", lambda **_: {"ok": True})
    answers, sends, providers = [], [], {}

    def default_answer(route, text):
        answers.append((route["session_id"], text))
        return {"response_text": "Checked.", "effect_receipt": runtime._session_turn_effect(route)}

    def reply(args):
        profile = args[args.index("--profile") + 1]
        if "--dry-run" not in args and ("+messages-send" in args or "+messages-reply" in args):
            sends.append((profile, args[4]))
        result = _reply_runner(providers.setdefault(profile, {}))(args)
        result["stdout"] = result["stdout"].replace("linkmacbot", "LoopX Mew")
        return result

    def poll(profile, mentions, *, custom_answer=None, **patch):
        event = {**_event("om_source", "Check the draft."), "chat_type": "group", "mentions": mentions, **patch}
        result = runtime.poll_lark_goal_topic_profile_once(
            profile=profile,
            snapshot=options,
            runtime_root=tmp_path / "runtime",
            answer=custom_answer or default_answer,
            consume_runner=lambda _: {"returncode": 0, "stdout": json.dumps(event), "stderr": ""},
            provider_runner=lambda *_args, **_kwargs: subprocess.CompletedProcess([], 1, "", ""),
            reply_runner=reply,
        )
        return result["event_statuses"][0], result["event_reasons"][0]

    return poll, answers, sends, worker


@pytest.mark.parametrize("profiles", [("worker", "mew"), ("mew", "worker")])
def test_two_mentions_yield_one_worker_answer_and_one_group_return(listeners, profiles):
    poll, answers, sends, worker = listeners
    mentions = [{"id": {"app_id": APP_ID}}, {"id": {"app_id": "cli_worker"}}]
    first = {profile: poll(profile, mentions) for profile in profiles}
    assert first == {
        "mew": ("context_only_captured", "worker_co_addressed"),
        "worker": ("replied_and_acknowledged", None),
    }
    assert poll("worker", mentions)[0] == "already_acknowledged"
    assert poll("mew", mentions) == ("context_only_already_captured", "worker_co_addressed")
    assert answers == [("worker-session", "Check the draft.")]
    assert sends == [("worker", "+messages-send")]
    worker["enabled"] = False
    assert poll("mew", mentions) == ("context_only_already_captured", "worker_co_addressed")
    assert len(answers) == len(sends) == 1
    assert poll("mew", mentions, message_id="om_new", event_id="evt_new")[0] == "replied_and_acknowledged"
    assert answers[-1][0] == "manager-session"


def test_worker_ack_then_disable_before_manager_first_delivery_converges_once(listeners):
    """P2 sequential toggle 1: Worker finishes first, disables before Manager's first poll."""
    poll, answers, sends, worker = listeners
    mentions = [{"id": {"app_id": APP_ID}}, {"id": {"app_id": "cli_worker"}}]

    assert poll("worker", mentions) == ("replied_and_acknowledged", None)
    worker["enabled"] = False
    assert poll("mew", mentions) == ("context_only_captured", "worker_co_addressed")
    assert poll("mew", mentions) == ("context_only_already_captured", "worker_co_addressed")
    assert answers == [("worker-session", "Check the draft.")]
    assert sends == [("worker", "+messages-send")]

    # A fresh source message after the disable reselects the active manager route.
    assert poll("mew", mentions, message_id="om_fresh_after_disable", event_id="evt_fresh_1") == (
        "replied_and_acknowledged",
        None,
    )
    assert answers == [
        ("worker-session", "Check the draft."),
        ("manager-session", "Check the draft."),
    ]
    assert sends == [("worker", "+messages-send"), ("mew", "+messages-send")]


def test_manager_reply_while_worker_disabled_then_enable_worker_converges_once(listeners):
    """P2 sequential toggle 2: Manager replies while Worker is disabled, then Worker enables."""
    poll, answers, sends, worker = listeners
    mentions = [{"id": {"app_id": APP_ID}}, {"id": {"app_id": "cli_worker"}}]

    worker["enabled"] = False
    assert poll("mew", mentions) == ("replied_and_acknowledged", None)
    worker["enabled"] = True
    assert poll("worker", mentions) == ("already_acknowledged", None)
    assert poll("worker", mentions) == ("already_acknowledged", None)
    assert answers == [("manager-session", "Check the draft.")]
    assert sends == [("mew", "+messages-send")]

    # A fresh source message after Worker is enabled reselects the Worker route.
    assert poll("worker", mentions, message_id="om_fresh_after_enable", event_id="evt_fresh_2") == (
        "replied_and_acknowledged",
        None,
    )
    assert poll("mew", mentions, message_id="om_fresh_after_enable", event_id="evt_fresh_2") == (
        "context_only_captured",
        "worker_co_addressed",
    )
    assert answers == [
        ("manager-session", "Check the draft."),
        ("worker-session", "Check the draft."),
    ]
    assert sends == [("mew", "+messages-send"), ("worker", "+messages-send")]


def test_uncompleted_source_recovers_when_initial_handler_becomes_unavailable(listeners):
    """When neither listener has a verified reply receipt, redelivery recovers cleanly."""
    poll, answers, sends, worker = listeners
    mentions = [{"id": {"app_id": APP_ID}}, {"id": {"app_id": "cli_worker"}}]

    # 1. Manager sees enabled Worker first and defers; Worker fails before sending any reply.
    assert poll("mew", mentions) == ("context_only_captured", "worker_co_addressed")
    assert poll("worker", mentions, custom_answer=lambda *_a: "") == ("answer_empty", None)
    assert answers == []
    assert sends == []

    # 2. Worker is disabled; Manager redelivery recovers because no completion receipt exists.
    worker["enabled"] = False
    assert poll("mew", mentions) == ("replied_and_acknowledged", None)
    assert answers == [("manager-session", "Check the draft.")]
    assert sends == [("mew", "+messages-send")]

    # 3. Re-enabling Worker afterwards converges onto the Manager's completed receipt.
    worker["enabled"] = True
    assert poll("worker", mentions) == ("already_acknowledged", None)
    assert len(answers) == len(sends) == 1


@pytest.mark.parametrize(
    ("second", "worker_enabled", "lineage", "expected_cmd"),
    [
        ({"name": "worker"}, True, {}, "+messages-send"),
        ({"id": "cli_unrelated"}, True, {}, "+messages-send"),
        ({"id": "cli_worker"}, False, {}, "+messages-send"),
        ({"id": "cli_worker"}, True, {"parent_id": "om_parent"}, "+messages-send"),
        ({"id": "cli_worker"}, True, {"parent_id": "om_parent", "thread_id": "omt_parent"}, "+messages-reply"),
    ],
)
def test_without_a_matching_group_root_worker_the_manager_keeps_its_turn(
    listeners, second, worker_enabled, lineage, expected_cmd
):
    poll, answers, sends, worker = listeners
    worker["enabled"] = worker_enabled
    assert poll("mew", [{"id": APP_ID}, second], **lineage)[0] == "replied_and_acknowledged"
    assert answers == [("manager-session", "Check the draft.")]
    assert sends == [("mew", expected_cmd)]
