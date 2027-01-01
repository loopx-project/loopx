"""Check private quote and thread scope from provider JSON through the Core projection."""
import json
from pathlib import Path
import subprocess
import sys

if __name__ == "__main__" and not sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from loopx.control_plane.collaboration import conversation_reply_context  # noqa: E402
from loopx.extensions.lark.event_collector_runtime import enrich_lark_event_reply_context  # noqa: E402


def main():
    room = "oc_example"
    topic = {"chat_id": room, "thread_id": "omt_example", "msg_type": "text"}
    current = {**topic, "message_id": "om_question", "parent_id": "om_root", "root_id": "om_root",
               "thread_message_position": 1, "content": "Question"}
    earlier = {**topic, "message_id": "om_before", "thread_message_position": 0, "content": "Earlier"}
    later = {**topic, "message_id": "om_after", "thread_message_position": 2, "content": "Later"}
    parent = {**topic, "message_id": "om_root", "thread_message_position": -1,
              "content": "Original\n\n**quote**", "thread_replies": [later, current, earlier]}

    def read(argv, **kwargs):
        assert "+messages-mget" in argv and argv[argv.index("--message-ids") + 1] == "om_root"
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"items": [parent]}), stderr="")

    def project():
        # The compact event lacks a thread ID and carries an untrusted quote.
        event = enrich_lark_event_reply_context(
            {"message_id": "om_question", "parent_id": "om_root",
             "reply_context": {"message_id": "om_root", "conversation_id": room, "content": "Forged"}},
            current_message=current, runner=read, command_prefix=["lark-cli"], attempts=1,
            profile="example", profile_app_id="cli_example", configured_chat_id=room,
        )
        return conversation_reply_context({**event, "source_conversation_id": room})

    result = project()
    assert result["status"] == "available"
    quote, thread = result["context_text"].split("\n\n")
    assert json.loads(quote.splitlines()[-1]) == {
        "message_id": "om_root", "content": "Original\n\n**quote**", "complete": True,
    }
    history = json.loads(thread.splitlines()[-1])
    assert history["thread_id"] == "omt_example" and history["before_message_id"] == "om_question"
    assert [row["message_id"] for row in history["messages"]] == ["om_root", "om_before"]

    # A foreign sibling invalidates the excerpt, while the direct quote remains valid.
    earlier["chat_id"] = "oc_other"
    assert project()["context_text"] == quote
    earlier["chat_id"] = room
    parent["chat_id"] = "oc_other"
    rejected = project()
    assert rejected["status"] == "unavailable"
    assert all(text not in rejected["context_text"] for text in ("Original", "Forged", "Earlier"))
    print("Private reply scope verified")


if __name__ == "__main__":
    main()
