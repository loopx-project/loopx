"""The default gate must exercise the Lark report path even for TS-only changes."""

from loopx.canary.premerge import build_premerge_validation_gate


def test_lark_report_changes_select_one_recovery_check_under_default_limits() -> None:
    command = "python3 examples/lark-markdown-recovery-smoke.py"
    source = "packages/loopx-lark/src/markdown-post.ts"
    contract = "tests/control_plane_ts/loopx_lark_package.test.ts"
    writer = "loopx/extensions/lark/post_delivery.py"
    unrelated = "packages/loopx-lark/src/event-bus-lease.ts"
    for tier, paths, expected in (
        ("quick", [source], 1),
        ("quick", [contract], 1),
        ("quick", [writer], 1),
        ("standard", [source, contract], 1),
        ("standard", [unrelated], 0),
    ):
        gate = build_premerge_validation_gate(changed_files=paths, tier=tier, execute=False)
        commands = [check["command"] for check in gate["catalog_run"]["selected_checks"]]
        assert commands.count(command) == expected, (tier, paths, commands)
