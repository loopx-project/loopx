"""A report-only repair still needs an executable publication check."""

from loopx.canary.premerge import build_premerge_validation_gate


def test_report_repairs_select_one_publication_check_without_broadening_unrelated_diffs() -> None:
    def commands(*paths: str) -> list[str]:
        gate = build_premerge_validation_gate(changed_files=list(paths), tier="quick", execute=False)
        return [check["command"] for check in gate["catalog_run"]["selected_checks"]]

    report = "python3 examples/periodic-report-smoke.py"
    native = "tests/test_native_steward_reports.py"
    lark = "tests/test_lark_steward_reports.py"
    for path in (native, lark, "loopx/capabilities/periodic_report/incremental.py"):
        assert report in commands(path)
    assert commands(native, lark).count(report) == 1
    assert report not in commands("tests/test_native_steward_monitor.py")
