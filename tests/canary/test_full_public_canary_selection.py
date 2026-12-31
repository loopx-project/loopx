"""Changes to full-public execution and receipt tests need a runnable risk check."""

from loopx.canary.premerge import build_premerge_validation_gate


def test_full_public_test_changes_select_one_runner_smoke() -> None:
    def commands(*paths: str) -> list[str]:
        gate = build_premerge_validation_gate(changed_files=list(paths), tier="quick", execute=False)
        return [row["command"] for row in gate["catalog_run"]["selected_checks"]]

    runner = "python3 examples/canary/smoke-suite-runner-smoke.py"
    scheduling = "tests/canary/test_premerge_parallel_and_dedup.py"
    health = "tests/canary/test_smoke_fleet_health.py"
    for path in (scheduling, health, "tests/canary/test_full_public_canary_selection.py"):
        assert commands(path).count(runner) == 1
    assert commands(scheduling, health).count(runner) == 1
    assert runner not in commands("tests/canary/test_smoke_fixture_cleanup.py")
