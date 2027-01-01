"""Standalone private conversation changes must exercise the quota backlog contract."""

from loopx.canary.planner import build_catalog_canary_plan, flatten_catalog_canary_checks
from loopx.canary.premerge import build_premerge_validation_gate


BACKLOG = "python3 examples/lark-private-backlog-smoke.py"


def test_private_backlog_selection():
    paths = [
        "loopx/control_plane/collaboration/conversation_binding.ts",
        "loopx/capabilities/native_chat/external_conversations.py",
        "loopx/capabilities/native_chat/file_discovery_backlog.py",
        "loopx/extensions/lark/private_conversations.py",
        "tests/control_plane_ts/conversation_binding.test.ts",
        "tests/test_lark_private_conversations.py",
        "tests/test_chat_conversation_bindings.py",
        "tests/test_private_chat_backlog_projection.py",
        "examples/lark-private-backlog-smoke.py",
        "tests/canary/test_lark_private_backlog_selection.py",
    ]
    def planned(path):
        plan = build_catalog_canary_plan(changed_files=[path])
        return [check["command"] for check in flatten_catalog_canary_checks(plan)]

    for path in paths:
        assert BACKLOG in planned(path), path
    assert BACKLOG not in planned("tests/extensions/test_lark_private_result_files.py")

    for tier in ("quick", "standard"):
        gate = build_premerge_validation_gate(changed_files=paths, tier=tier, execute=False)
        selected = [check["command"] for check in gate["catalog_run"]["selected_checks"]]
        assert selected.count(BACKLOG) == 1, tier


def test_shared_conversation_selection_preserves_reply_priority():
    shared = "tests/test_lark_private_conversations.py"
    owner = "loopx/extensions/lark/private_conversations.py"
    reply = "python3 examples/lark-private-reply-smoke.py"
    for paths in ([shared], [shared, owner], [owner, shared]):
        for tier in ("quick", "standard"):
            gate = build_premerge_validation_gate(changed_files=paths, tier=tier, execute=False)
            commands = [check["command"] for check in gate["catalog_run"]["selected_checks"]]
            assert commands.count(reply) == 1, (tier, paths, commands)
            if tier == "standard" or paths == [shared]:
                assert commands.count(BACKLOG) == 1, (tier, paths, commands)
