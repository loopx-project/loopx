"""Exercise the actual pytest writer and the release reader in both directions."""
import os
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest

from scripts.qualify_release_commit import _junit_report


@pytest.mark.parametrize("mode", ["success", "nested_failure", "extra_count", "failure", "interrupted"])
def test_junit_preserves_parent_cases_and_rejects_other_drift(tmp_path, mode):
    (tmp_path / "test_nested.py").write_text("""
import unittest
import pytest
from _pytest.junitxml import xml_key

class Matrix(unittest.TestCase):
    def test_parent(self):
        for i in range(3):
            with self.subTest(i=i):
                assert i >= 0

def test_native(subtests, request):
    for i in range(2):
        with subtests.test(i=i):
            assert not (MODE == "nested_failure" and i == 1)
    if MODE == "extra_count":
        request.config.stash[xml_key].stats["passed"] += 1

def test_skip():
    pytest.skip("control")

if MODE in ("failure", "interrupted"):
    def test_unrelated_failure():
        pytest.fail("failure outside the subtests")

if MODE == "interrupted":
    @pytest.fixture
    def low_space(request):
        request.session.shouldstop = "stop after setup error"
        pytest.fail("insufficient temporary storage")

    def test_setup_error(low_space):
        pass
""".replace("MODE", repr(mode)), encoding="utf-8")
    report = tmp_path / "report.xml"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST", "COVERAGE", "COV_CORE"))}
    env["PYTHONPATH"] = str(Path(__file__).resolve().parent)
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "conftest", "--junitxml", str(report)],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60,
    )
    expected_exit = {"nested_failure": 1, "failure": 1, "interrupted": 2}.get(mode, 0)
    assert run.returncode == expected_exit, run.stdout + run.stderr
    result = _junit_report(report)
    if mode == "success":
        assert result and result[1] == {"passed_count": 2, "skipped_count": 1, "failed_count": 0}
    elif mode in ("failure", "interrupted"):
        errors = int(mode == "interrupted")
        suite = ET.parse(report).find("testsuite")
        assert int(suite.get("tests")) == len(suite.findall("testcase")) == 4 + errors
        assert len(suite.findall("testcase/failure")) == 1
        assert len(suite.findall("testcase/error")) == errors
        assert result and result[1] == {"passed_count": 2, "skipped_count": 1, "failed_count": 1 + errors}
    elif mode == "nested_failure":
        assert ET.parse(report).find(".//testcase/failure") is not None
        assert result is None or result[1]["failed_count"]
    else:
        assert result is None
