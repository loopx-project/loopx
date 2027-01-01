"""Verify private reply coverage for isolated changes and bounded combined plans."""
from loopx.canary.planner import build_catalog_canary_plan, flatten_catalog_canary_checks
from loopx.canary.premerge import build_premerge_validation_gate


def test_private_reply_selection():
    smoke = "python3 examples/lark-private-reply-smoke.py"
    paths = [
        "loopx/control_plane/collaboration/conversation_reply_context.ts",
        "loopx/extensions/lark/event_collector_runtime.py",
        "loopx/extensions/lark/private_source_verification.py",
        "loopx/extensions/lark/private_conversations.py",
        "loopx/extensions/lark/private_ingress.py",
        "tests/control_plane_ts/conversation_reply_context.test.ts",
        "tests/test_lark_private_conversations.py",
        "tests/test_lark_native_reply_context.py",
        "tests/canary/test_lark_private_reply_selection.py",
        "examples/lark-private-reply-smoke.py",
    ]

    def selected(path):
        plan = build_catalog_canary_plan(changed_files=[path])
        return [row["command"] for row in flatten_catalog_canary_checks(plan)]

    for path in paths:
        assert smoke in selected(path), path
    assert smoke not in selected("loopx/extensions/lark/goal_channel_runtime.py")
    for tier in ("quick", "standard"):
        gate = build_premerge_validation_gate(changed_files=paths, tier=tier, execute=False)
        commands = [row["command"] for row in gate["catalog_run"]["selected_checks"]]
        assert commands.count(smoke) == 1, tier
