"""The release risk check must run even for a standalone result-file test change."""

from loopx.canary.planner import build_catalog_canary_plan, flatten_catalog_canary_checks
from loopx.canary.premerge import build_premerge_validation_gate


READBACK = "python3 examples/lark-result-file-readback-smoke.py"


def planned(paths: list[str]) -> list[object]:
    plan = build_catalog_canary_plan(changed_files=paths)
    return [check["command"] for check in flatten_catalog_canary_checks(plan)]


def test_file_readback_fits_bounded_selection_once() -> None:
    paths = [
        "tests/extensions/test_lark_private_result_files.py",
        "tests/test_lark_app_image_projection.py",
        "tests/extensions/test_lark_private_manager_returns.py",
        "packages/loopx-lark/src/markdown-post.ts",
        "loopx/extensions/lark/return_files.py",
        "loopx/extensions/lark/manager_returns.py",
        "examples/lark-result-file-readback-smoke.py",
        "tests/canary/test_lark_result_file_selection.py",
    ]
    for path in paths:
        assert READBACK in planned([path]), path
    assert READBACK not in planned(["loopx/extensions/lark/goal_channel_runtime.py"])

    for tier in ("quick", "standard"):
        gate = build_premerge_validation_gate(changed_files=paths, tier=tier, execute=False)
        commands = [check["command"] for check in gate["catalog_run"]["selected_checks"]]
        assert commands.count(READBACK) == 1, tier


def test_standard_selection_keeps_shared_parser_and_private_reply_checks() -> None:
    paths = ["packages/loopx-lark/src/markdown-post.ts", "tests/test_lark_private_conversations.py"]
    for order in (paths, paths[::-1]):
        gate = build_premerge_validation_gate(changed_files=order, tier="standard", execute=False)
        commands = [check["command"] for check in gate["catalog_run"]["selected_checks"]]
        for command in (
            READBACK,
            "python3 examples/lark-markdown-recovery-smoke.py",
            "python3 examples/lark-private-reply-smoke.py",
        ):
            assert commands.count(command) == 1, (order, command)
