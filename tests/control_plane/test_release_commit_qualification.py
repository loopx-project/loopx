from __future__ import annotations

import copy
import errno
import hashlib
import json
import os
import runpy
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from loopx import __version__
from loopx.control_plane.testing.actual_default_model_behavior_portfolio import (
    ACTUAL_DEFAULT_MODEL_BEHAVIOR_CONTRAST_COUNT,
    ACTUAL_DEFAULT_MODEL_BEHAVIOR_REPEAT_ATTEMPTS,
    ACTUAL_DEFAULT_MODEL_BEHAVIOR_SCENARIO_COUNT,
)
from loopx.control_plane.testing.release_commit_qualification import (
    EXPECTED_RESULT_SCHEMA_BY_QUALIFICATION,
    REQUIRED_QUALIFICATION_IDS,
    build_exact_release_commit_qualification,
    collect_release_source_identity,
)
from tests.control_plane.release_verify_tree_fixture import digest, verify_tree_fields


REPO_ROOT = Path(__file__).resolve().parents[2]
COMMIT = "1" * 40
TREE = "2" * 40
DIGEST = "sha256:" + "3" * 64


def _source(*, commit: str = COMMIT, tree: str = TREE, dirty: bool = False) -> dict[str, object]:
    return {
        "git_commit": commit,
        "git_tree": tree,
        "git_dirty": dirty,
        "package_version": __version__,
        "version_tag": f"v{__version__}",
    }


def _summary(qualification_id: str, *, commit: str = COMMIT) -> dict[str, object]:
    summaries: dict[str, dict[str, object]] = {
        "pytest": {"passed_count": 634, "failed_count": 0, "skipped_count": 2},
        "ruff": {"violation_count": 0},
        "mypy": {"error_count": 0},
        "risk_canary": {
            "selected_check_count": 13,
            "failure_count": 0,
            "manual_hold_count": 0,
        },
        "full_public": {
            "ready": True,
            "shard_count": 6,
            "failure_count": 0,
            "timeout_count": 0,
        },
        "install_upgrade_host": {
            "install_passed": True,
            "upgrade_passed": True,
            "host_passed": True,
            "packaged_frontend_passed": True,
        },
        "public_boundary": {"scanned_path_count": 8, "violation_count": 0},
        "doubao_actual_default": {
            "model_id": "doubao-seed-1.6",
            "topology": "actual_default_one_arm",
            "scenario_count": ACTUAL_DEFAULT_MODEL_BEHAVIOR_SCENARIO_COUNT,
            "contrast_count": ACTUAL_DEFAULT_MODEL_BEHAVIOR_CONTRAST_COUNT,
            "contrast_failure_count": 0,
            "repeats_per_scenario": ACTUAL_DEFAULT_MODEL_BEHAVIOR_REPEAT_ATTEMPTS,
            "actor_call_count": (
                ACTUAL_DEFAULT_MODEL_BEHAVIOR_SCENARIO_COUNT
                * ACTUAL_DEFAULT_MODEL_BEHAVIOR_REPEAT_ATTEMPTS
            ),
            "failure_count": 0,
            "skip_count": 0,
            "qualification_passed": True,
        },
    }
    return summaries[qualification_id]


def _check(
    qualification_id: str,
    *,
    source: dict[str, object] | None = None,
    commit: str = COMMIT,
) -> dict[str, object]:
    return {
        "schema_version": "exact_release_check_receipt_v0",
        "source": copy.deepcopy(source or _source(commit=commit)),
        "status": "passed",
        "result_schema_version": EXPECTED_RESULT_SCHEMA_BY_QUALIFICATION[
            qualification_id
        ],
        "completed_at": datetime.now(timezone.utc).isoformat(),
        **(verify_tree_fields(str((source or {}).get("git_commit", commit))) if qualification_id == "verify_tree"
           else {"result_digest": DIGEST, "summary": _summary(qualification_id, commit=commit)}),
    }


def _manifest(
    *,
    source: dict[str, object] | None = None,
) -> dict[str, object]:
    candidate = source or _source()
    checks = {
        qualification_id: _check(qualification_id, source=candidate)
        for qualification_id in REQUIRED_QUALIFICATION_IDS
    }
    return {
        "schema_version": "exact_release_commit_qualification_manifest_v0",
        "candidate": candidate,
        "claims": {},
        "qualifications": checks,
    }


def test_exact_release_manifest_qualifies_required_release_checks() -> None:
    receipt = build_exact_release_commit_qualification(
        _manifest(),
        observed_source=_source(),
    )

    assert receipt["ready_for_release"] is True
    assert receipt["decision"] == "ready_for_owner_release"
    assert receipt["automatic_release_promotion_allowed"] is False
    assert receipt["claims"] == {}
    assert receipt["required_qualification_ids"] == list(REQUIRED_QUALIFICATION_IDS)
    assert receipt["qualification_failures"] == []
    assert receipt["source_mismatches"] == []
    assert receipt["read_boundary"]["model_api_invoked"] is False
    assert receipt["read_boundary"]["release_mutation_invoked"] is False


def test_source_identity_drift_and_dirty_checkout_fail_closed() -> None:
    manifest = _manifest()
    manifest["qualifications"]["full_public"]["source"]["git_tree"] = "4" * 40
    receipt = build_exact_release_commit_qualification(
        manifest,
        observed_source=_source(commit="5" * 40, dirty=True),
    )

    assert receipt["ready_for_release"] is False
    assert receipt["decision"] == "hold_source_mismatch"
    assert set(receipt["source_mismatches"]) >= {
        "full_public:git_tree",
        "observed_source:git_commit",
        "observed_source:git_dirty",
    }

    dirty_candidate = _manifest(source=_source(dirty=True))
    receipt = build_exact_release_commit_qualification(dirty_candidate)
    assert "candidate:git_dirty" in receipt["source_mismatches"]


def test_installation_success_cannot_qualify_a_failed_packaged_frontend() -> None:
    manifest = _manifest()
    manifest["qualifications"]["install_upgrade_host"]["summary"][
        "packaged_frontend_passed"
    ] = False
    receipt = build_exact_release_commit_qualification(manifest, observed_source=_source())

    assert receipt["ready_for_release"] is False
    assert "install_upgrade_host_failed" in receipt["qualification_failures"]

    del manifest["qualifications"]["install_upgrade_host"]["summary"][
        "packaged_frontend_passed"
    ]
    with pytest.raises(ValueError, match="packaged_frontend_passed"):
        build_exact_release_commit_qualification(manifest, observed_source=_source())


def test_older_installation_summary_does_not_qualify_the_packaged_frontend() -> None:
    manifest = _manifest()
    check = manifest["qualifications"]["install_upgrade_host"]
    check["result_schema_version"] = "release_install_upgrade_host_summary_v0"
    del check["summary"]["packaged_frontend_passed"]

    with pytest.raises(ValueError, match="release_install_upgrade_host_summary_v1"):
        build_exact_release_commit_qualification(manifest, observed_source=_source())


def test_failed_skipped_and_semantically_invalid_checks_do_not_qualify() -> None:
    manifest = _manifest()
    manifest["qualifications"]["ruff"]["status"] = "skipped"
    manifest["qualifications"]["doubao_actual_default"]["summary"][
        "contrast_failure_count"
    ] = 1
    receipt = build_exact_release_commit_qualification(manifest, observed_source=_source())

    assert receipt["ready_for_release"] is False
    assert receipt["decision"] == "hold_failed_qualification"
    assert set(receipt["qualification_failures"]) == {
        "doubao_actual_default_failed",
        "ruff_skipped",
    }


def test_manifest_rejects_unknown_or_noncompact_evidence() -> None:
    unknown = _manifest()
    unknown["qualifications"]["ad_hoc_smoke"] = _check("pytest")
    with pytest.raises(ValueError, match="unknown ids"):
        build_exact_release_commit_qualification(unknown)

    raw = _manifest()
    raw["qualifications"]["pytest"]["raw_log"] = "must not enter the manifest"
    with pytest.raises(ValueError, match="unknown fields"):
        build_exact_release_commit_qualification(raw)

    stale_claim = _manifest()
    stale_claim["claims"] = {"unsupported_claim": True}
    with pytest.raises(ValueError, match="unknown fields"):
        build_exact_release_commit_qualification(stale_claim)


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


@pytest.fixture
def release_source_repo(tmp_path: Path) -> Path:
    source_repo = tmp_path / "source"
    (source_repo / "loopx").mkdir(parents=True)
    _git(source_repo, "init")
    _git(source_repo, "config", "user.email", "loopx@example.invalid")
    _git(source_repo, "config", "user.name", "LoopX Test")
    (source_repo / "source.txt").write_text("release source\n", encoding="utf-8")
    (source_repo / "pyproject.toml").write_text(
        '[project]\nname = "loopx"\nversion = "9.8.7"\n',
        encoding="utf-8",
    )
    (source_repo / "loopx" / "__init__.py").write_text(
        '__version__ = "9.8.7"\n',
        encoding="utf-8",
    )
    _git(source_repo, "add", "source.txt", "pyproject.toml", "loopx/__init__.py")
    _git(source_repo, "commit", "-m", "release source")
    return source_repo


@pytest.mark.parametrize("boundary", ["time", "receipt", "source", "id", "conflict"])
def test_release_cli_never_echoes_verification_metadata(
    tmp_path: Path, release_source_repo: Path, boundary: str,
) -> None:
    marker = "case-do-not-publish"
    manifest = _manifest(source=collect_release_source_identity(release_source_repo))
    checks = manifest["qualifications"]
    verify = checks["verify_tree"]
    if boundary == "time":
        item = verify["summary"]["packs"][0]["attestation"]
        item["generated_at"] = f"Wed, 09 Aug 2023 00:00:00 GMT ({marker})"
        item.pop("attestation_sha256")
        item["attestation_sha256"] = digest(item)
        verify["result_digest"] = "sha256:" + digest(verify["summary"])
    elif boundary == "id":
        checks[marker] = {}
    elif boundary == "source":
        verify["source"] = {**verify["source"], marker: True}
    elif boundary == "receipt":
        verify[marker] = {}
    path = tmp_path / "manifest.json"
    raw = json.dumps(manifest)
    if boundary == "conflict":
        # A later success must never obscure a failure in the same object.
        raw = raw.replace('"status": "passed"', '"status": "failed", "status": "passed"', 1)
    path.write_text(raw, encoding="utf-8")
    result = subprocess.run([
        sys.executable, "-m", "loopx.cli", "--format", "json", "canary", "release-qualification",
        "--manifest-json", str(path), "--repo-root", str(release_source_repo),
    ], cwd=REPO_ROOT, capture_output=True, text=True)
    assert marker not in result.stdout + result.stderr
    assert result.returncode == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    if boundary == "conflict":
        assert payload["error"] == "manifest_invalid_json"
        assert payload["ready_for_release"] is False


@pytest.mark.parametrize("module", [
    '__version__ = "9.8.7"\n',
    '__version__: str = "9.8.7"\n',
    '__version__ = "9.8.7"\nraise RuntimeError("candidate must not execute")\n',
])
def test_release_qualification_cli_matches_clean_git_source_and_is_read_only(
    tmp_path: Path, release_source_repo: Path, module: str,
) -> None:
    source_repo = release_source_repo
    (source_repo / "loopx/__init__.py").write_text(module, encoding="utf-8")
    _git(source_repo, "add", "loopx/__init__.py")
    _git(source_repo, "commit", "--allow-empty", "-m", "literal source identity")
    source = collect_release_source_identity(source_repo)
    manifest = _manifest(source=source)
    manifest_path = tmp_path / "qualification.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--format",
            "json",
            "canary",
            "release-qualification",
            "--manifest-json",
            str(manifest_path),
            "--repo-root",
            str(source_repo),
        ],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["ready_for_release"] is True
    assert payload["observed_source"] == source
    assert payload["candidate"]["package_version"] == "9.8.7"
    assert str(tmp_path) not in result.stdout

    (source_repo / "source.txt").write_text("dirty release source\n", encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--format",
            "json",
            "canary",
            "release-qualification",
            "--manifest-json",
            str(manifest_path),
            "--repo-root",
            str(source_repo),
        ],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    payload = json.loads(result.stdout)
    assert payload["decision"] == "hold_source_mismatch"
    assert payload["source_mismatches"] == ["observed_source:git_dirty"]


@pytest.mark.parametrize("metadata", [
    '[project]\nname = "loopx"\nversion = "9.8.6"\n',
    '[project]\nname = "loopx"\n',
    '[project]\nname = "loopx"\nversion = true\n',
    '[project\n',
])
def test_release_qualification_refuses_invalid_build_version(
    tmp_path: Path, release_source_repo: Path, metadata: str,
) -> None:
    """A clean commit and matching receipts cannot excuse invalid wheel metadata."""
    repo = release_source_repo
    (repo / "pyproject.toml").write_text(metadata, encoding="utf-8")
    _git(repo, "add", "pyproject.toml")
    _git(repo, "commit", "-m", "inconsistent build metadata")
    source = {
        **_source(commit=_git(repo, "rev-parse", "HEAD"), tree=_git(repo, "rev-parse", "HEAD^{tree}")),
        "package_version": "9.8.7", "version_tag": "v9.8.7",
    }
    manifest = tmp_path / "qualification.json"
    manifest.write_text(json.dumps(_manifest(source=source)), encoding="utf-8")
    before = {path.name: path.read_bytes() for path in (repo / "pyproject.toml", manifest)}
    result = subprocess.run([
        sys.executable, "-m", "loopx.cli", "--format", "json", "canary",
        "release-qualification", "--manifest-json", str(manifest), "--repo-root", str(repo),
    ], cwd=REPO_ROOT, capture_output=True, text=True, check=False)

    assert result.returncode == 1, result.stdout
    payload = json.loads(result.stdout)
    assert payload["ready_for_release"] is False
    assert payload["decision"] == "invalid_input"
    assert payload["error"] == "release package version is unavailable from the checkout"
    assert str(tmp_path) not in result.stdout
    assert payload["read_boundary"]["model_api_invoked"] is False
    assert payload["read_boundary"]["release_mutation_invoked"] is False
    assert _git(repo, "status", "--porcelain") == ""
    assert before == {path.name: path.read_bytes() for path in (repo / "pyproject.toml", manifest)}


def test_release_qualification_cli_redacts_manifest_path_errors(tmp_path: Path) -> None:
    missing = tmp_path / "private-release-name.json"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--format",
            "json",
            "canary",
            "release-qualification",
            "--manifest-json",
            str(missing),
        ],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    payload = json.loads(result.stdout)
    assert payload["error"] == "manifest_unreadable"
    assert str(tmp_path) not in result.stdout


def test_live_doubao_script_prefers_candidate_checkout_over_pythonpath(
    tmp_path: Path,
) -> None:
    shadow = tmp_path / "shadow"
    shadow_loopx = shadow / "loopx"
    shadow_loopx.mkdir(parents=True)
    (shadow_loopx / "__init__.py").write_text(
        'raise RuntimeError("loaded shadow loopx")\n',
        encoding="utf-8",
    )

    result = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "qualify-doubao-model-behavior-live.py"),
            "--help",
        ],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(shadow)},
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert "Run the actual-default behavior portfolio" in result.stdout
    assert "loaded shadow loopx" not in result.stderr


@pytest.mark.parametrize(
    ("extra_args", "ordinary_timeout", "vision_timeout"),
    [([], 90.0, 180.0), (["--timeout-seconds", "12", "--required-vision-timeout-seconds", "34"], 12.0, 34.0)],
)
def test_live_doubao_timeout_extension_is_scoped_to_required_vision(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    extra_args: list[str],
    ordinary_timeout: float,
    vision_timeout: float,
) -> None:
    script = runpy.run_path(str(REPO_ROOT / "scripts" / "qualify-doubao-model-behavior-live.py"))
    main = script["main"]
    globals_ = main.__globals__
    observed: dict[str, float] = {}
    actor_names = (
        "DoubaoModelBehaviorActor",
        "DoubaoOnboardingModelBehaviorActor",
        "DoubaoSelectedTodoToolBehaviorActor",
        "DoubaoReplanSemanticActionBehaviorActor",
        "DoubaoScopedGateSuccessorToolBehaviorActor",
        "DoubaoCapabilityMonitorRepairToolBehaviorActor",
        "DoubaoTerminalSettlementToolBehaviorActor",
    )
    for name in actor_names:
        def make_actor(actor_name: str) -> SimpleNamespace:
            def from_environment(**kwargs: object) -> object:
                observed[actor_name] = float(kwargs["timeout_seconds"])
                return object()
            return SimpleNamespace(from_environment=from_environment)
        monkeypatch.setitem(globals_, name, make_actor(name))
    monkeypatch.setitem(globals_, "collect_release_source_identity", lambda _root: {"git_dirty": False})
    monkeypatch.setitem(globals_, "build_actual_default_model_behavior_scenario_inputs", lambda _root: ({}, {}))
    monkeypatch.setitem(globals_, "run_actual_default_model_behavior_portfolio", lambda *args, **kwargs: {"qualification_passed": True})
    monkeypatch.setattr(sys, "argv", ["qualify-doubao-model-behavior-live.py", "--qualification-id", "timeout-scope", *extra_args])

    assert main() == 0
    assert json.loads(capsys.readouterr().out)["qualification_passed"] is True
    assert observed["DoubaoReplanSemanticActionBehaviorActor"] == vision_timeout
    assert all(observed[name] == ordinary_timeout for name in actor_names if name != "DoubaoReplanSemanticActionBehaviorActor")


def test_pyproject_pytest_norecursedirs_prunes_dotfiles_and_node_modules() -> None:
    import tomllib

    config = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    norecursedirs = config["tool"]["pytest"]["ini_options"]["norecursedirs"]
    assert ".*" in norecursedirs
    assert "node_modules" in norecursedirs
    assert "packages/loopx-memt-turn" in norecursedirs


def test_live_doubao_script_defaults_max_workers_to_six_and_allows_serial(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    script = runpy.run_path(str(REPO_ROOT / "scripts" / "qualify-doubao-model-behavior-live.py"))
    main = script["main"]
    globals_ = main.__globals__
    observed_workers: list[int] = []
    actor_names = (
        "DoubaoModelBehaviorActor",
        "DoubaoOnboardingModelBehaviorActor",
        "DoubaoSelectedTodoToolBehaviorActor",
        "DoubaoReplanSemanticActionBehaviorActor",
        "DoubaoScopedGateSuccessorToolBehaviorActor",
        "DoubaoCapabilityMonitorRepairToolBehaviorActor",
        "DoubaoTerminalSettlementToolBehaviorActor",
    )
    for name in actor_names:
        monkeypatch.setitem(
            globals_,
            name,
            SimpleNamespace(from_environment=lambda **_: SimpleNamespace(qualify=lambda **__: {})),
        )
    monkeypatch.setitem(globals_, "collect_release_source_identity", lambda _root: {"git_dirty": False})
    monkeypatch.setitem(globals_, "build_actual_default_model_behavior_scenario_inputs", lambda _root: ({}, {}))

    def fake_portfolio(*_args: object, **kwargs: object) -> dict[str, object]:
        observed_workers.append(int(kwargs["max_workers"]))
        return {"qualification_passed": True}

    monkeypatch.setitem(globals_, "run_actual_default_model_behavior_portfolio", fake_portfolio)

    monkeypatch.setattr(sys, "argv", ["qualify-doubao-model-behavior-live.py", "--qualification-id", "default-workers"])
    assert main() == 0
    capsys.readouterr()

    monkeypatch.setattr(
        sys,
        "argv",
        ["qualify-doubao-model-behavior-live.py", "--qualification-id", "serial-workers", "--max-workers", "1"],
    )
    assert main() == 0
    capsys.readouterr()
    assert observed_workers == [6, 1]


def test_qualify_release_commit_parallelism_and_preflight_selection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = runpy.run_path(str(REPO_ROOT / "scripts" / "qualify_release_commit.py"))
    parallelism = runner["default_pytest_parallelism"]
    assert parallelism(1, platform_name="linux") == 1
    assert parallelism(4, platform_name="linux") == 3
    assert parallelism(12, platform_name="linux") == 8
    assert parallelism(18, platform_name="linux") == 12
    assert parallelism(32, platform_name="linux") == 12

    assert parallelism(1, platform_name="darwin") == 1
    assert parallelism(4, platform_name="darwin") == 2
    assert parallelism(12, platform_name="darwin") == 6
    assert parallelism(16, platform_name="darwin") == 8
    assert parallelism(18, platform_name="darwin") == 8
    assert parallelism(32, platform_name="darwin") == 8

    monkeypatch.setattr(sys, "platform", "darwin")
    assert parallelism(18) == 8
    monkeypatch.setattr(os, "cpu_count", lambda: 18)
    layout = runner["_pytest_layout"]
    with monkeypatch.context() as probe:
        def read_topology(argv, **kwargs):
            assert argv == ["/usr/sbin/sysctl", "-n", "hw.perflevel0.physicalcpu"]
            assert 0 < kwargs["timeout"] <= 1
            if isinstance(reply, Exception):
                raise reply
            return reply

        probe.setattr(subprocess, "check_output", read_topology)
        reply = b"6\n"
        assert layout(None, None) == (6, 6)
        assert layout(None, 2) == (2, 2)
        assert layout(None, 16) == (6, 6)
        assert layout(10, None) == (10, 6)
        reply = b"4"
        assert layout(None, None) == (4, 4)
        for reply in (b"12", b"0", b"-1", b"6 2", b"", FileNotFoundError(),
                      subprocess.CalledProcessError(1, "sysctl"), subprocess.TimeoutExpired("sysctl", 1)):
            assert layout(None, None) == (8, 8)
        assert layout(None, 16) == (8, 8)
        assert layout(10, None) == (10, 8)
        reply = AssertionError("explicit layout and other platforms must not probe macOS")
        assert layout(10, 2) == (10, 2)
        assert layout(10, 12) == (10, 10)
        probe.setattr(sys, "platform", "linux")
        assert layout(16, None) == (16, 12)
        assert parallelism(18) == 12

    parser = runner["_parser"]()
    assert parser.parse_args(["--output-dir", str(tmp_path / "out"), "--shards", "5"]).shards == 5
    assert parser.parse_args(["--output-dir", str(tmp_path / "out")]).ensure_chat_bundle is False

    repo = tmp_path / "repo"
    for rel in (
        "tests/capabilities/test_reliability_diagnostics_dsh_provider.py",
        "tests/control_plane/test_public_safe_local_path_owner.py",
        "tests/test_chat_path_redaction.py",
        "tests/test_custom.py",
    ):
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("def test_ok(): pass\n", encoding="utf-8")

    selected = runner["select_preflight_tests"](
        [
            "packages/dsh-loopx-plugin/src/observer.ts",
            "tests/test_custom.py",
            "tests/test_missing.py",
        ],
        repo_root=repo,
    )
    assert selected == [
        "tests/capabilities/test_reliability_diagnostics_dsh_provider.py",
        "tests/control_plane/test_public_safe_local_path_owner.py",
        "tests/test_chat_path_redaction.py",
        "tests/test_custom.py",
    ]

    assert "tests/control_plane/test_release_commit_qualification.py" in runner["select_preflight_tests"](
        ["scripts/ci/release_pytest.py"], repo_root=REPO_ROOT,
    )
    release_repo = tmp_path / "release-repo"
    for rel in (
        "tests/test_dsh_plugin_publish_workflow.py",
        "tests/desktop/test_desktop_signing_workflow.py",
        "tests/desktop/test_update_feed.py",
        "tests/control_plane/test_release_multi_surface_preflight.py",
    ):
        target = release_repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("def test_ok(): pass\n", encoding="utf-8")

    selected_release = runner["select_preflight_tests"](
        [
            ".github/workflows/dsh-plugin-publish.yml",
            ".github/workflows/desktop-release-artifacts.yml",
            "docs/product/release-readiness.md",
        ],
        repo_root=release_repo,
    )
    assert selected_release == [
        "tests/test_dsh_plugin_publish_workflow.py",
        "tests/desktop/test_desktop_signing_workflow.py",
        "tests/desktop/test_update_feed.py",
        "tests/control_plane/test_release_multi_surface_preflight.py",
    ]


def test_qualify_release_commit_resume_requires_exact_source_and_reduces_junit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import qualify_release_commit as runner

    summary_path = tmp_path / "pytest-shard-1-process-summary.json"
    xml_path = tmp_path / "pytest-shard-1.xml"
    xml_path.write_text(
        '<?xml version="1.0" encoding="utf-8"?><testsuites>'
        '<testsuite name="pytest" tests="10" errors="0" failures="0" skipped="2" time="1.0">'
        + '<testcase classname="sample" name="a"/>' * 8
        + '<testcase classname="sample" name="b"><skipped/></testcase>' * 2
        + "</testsuite></testsuites>\n",
        encoding="utf-8",
    )
    expected = _source()
    monkeypatch.delenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", raising=False)
    selection_fp = runner.shard_selection_fingerprint(
        shards=12, split_algorithm="duration_based_chunks", seed=None, extra_pytest_args=[],
        python_bin=Path(sys.executable), tool_path=os.environ["PATH"],
        tools=runner.verify_tree.release_tool_paths(os.environ["PATH"]),
    )
    receipt = {
        "source": expected, "current_source": expected, "selection_fingerprint": selection_fp,
        "exit_code": 0, "group": 1, "groups": 12, "operator_state_used": False,
        "junit_sha256": hashlib.sha256(xml_path.read_bytes()).hexdigest(),
    }

    def with_partition(
        row: dict[str, object], indices: Iterable[int], collection: str = "a" * 64, **changes: object,
    ) -> dict[str, object]:
        passed, skipped = (8, 2) if row["group"] == 1 else (4, 1)
        cases = [("sample", "a", False)] * passed + [("sample", "b", True)] * skipped
        part = {
            "cases_sha256": hashlib.sha256(json.dumps(cases).encode()).hexdigest(),
            "size": 15, "collection_sha256": collection, "completed": list(indices),
            "collection_skips": 0, "item_skips": skipped, **changes,
        }
        return {**row, "partition": part,
                "partition_digest": "sha256:" + digest([row["junit_sha256"], part])}

    receipt = with_partition(receipt, range(10))
    summary_path.write_text(json.dumps(receipt), encoding="utf-8")

    def reuse(
        source: dict[str, object] = expected,
        *,
        group: int = 1,
        groups: int = 12,
        fingerprint: str = selection_fp,
    ) -> dict[str, object] | None:
        return runner._reusable_shard(
            summary_path, xml_path, expected_source=source, group=group, groups=groups,
            selection_fingerprint=fingerprint,
        )

    first = reuse()
    assert first is not None
    # Same inputs on the former runner, which inherited untracked pytest filters.
    legacy = "sha256:d20055c1a5d3cc234fe0c59c20667b2e5fee83c47687d2f7b69ca3f3f756e8e8"
    assert reuse(fingerprint=legacy) is None
    # The next runner stripped pytest filters but still inherited PYTHONOPTIMIZE.
    assert reuse(fingerprint="sha256:3da1a6e5549b3e46bcaa95d9406393e8f9a72068694906a0fa60337a80dfc503") is None
    assert reuse(groups=6) is None
    assert reuse(group=2) is None
    assert reuse(_source(commit="9" * 40)) is None
    assert reuse(_source(tree="9" * 40)) is None
    assert reuse(_source(dirty=True)) is None
    for change in (
        {"exit_code": 1}, {"group": True}, {"current_source": _source(dirty=True)},
        {"source": {**expected, "git_dirty": 0}}, {"current_source": {**expected, "git_dirty": 0}},
        {"operator_state_used": True}, {"operator_state_used": 0},
        {"partition": None}, {"partition_digest": "wrong"},
        with_partition(receipt, [False, *range(1, 10)]),
        with_partition(receipt, range(10), collection_skips=False),
        with_partition(receipt, range(10), item_skips=1),
        with_partition(receipt, range(11)),
        with_partition(receipt, range(10), cases_sha256="0" * 64),
    ):
        summary_path.write_text(json.dumps({**receipt, **change}), encoding="utf-8")
        assert reuse() is None
    del receipt["junit_sha256"]
    summary_path.write_text(json.dumps(receipt), encoding="utf-8")
    assert reuse() is None
    summary_path.write_bytes(b"\xff")
    assert reuse() is None

    xml_two = tmp_path / "pytest-shard-2.xml"
    xml_two.write_text(
        '<testsuite name="pytest" tests="5" errors="0" failures="0" skipped="1" time="0.5">'
        + '<testcase classname="sample" name="a"/>' * 4
        + '<testcase classname="sample" name="b"><skipped/></testcase></testsuite>\n',
        encoding="utf-8",
    )
    second = {**receipt, "group": 2, "junit_sha256": hashlib.sha256(xml_two.read_bytes()).hexdigest()}
    second = with_partition(second, range(10, 15))
    summary_path.write_text(json.dumps(second), encoding="utf-8")
    other = runner._reusable_shard(
        summary_path, xml_two, expected_source=expected, group=2, groups=12,
        selection_fingerprint=selection_fp,
    )
    assert other is not None
    assert runner._complete_partition([first, other])
    assert not runner._complete_partition([first, with_partition(other, range(10, 15), "b" * 64)])
    assert not runner._complete_partition([first, with_partition(other, range(11, 15))])
    counts, ok = runner._reduce_shards(tmp_path, [first, other])
    assert ok
    assert counts == {"passed_count": 12, "failed_count": 0, "skipped_count": 3}
    # A nested failure must survive removal of the optional testsuites wrapper.
    # Keep the parent's totals and partition intact and bind the digests to the changed XML.
    parent = ET.parse(xml_two).getroot()
    child = ET.SubElement(parent, "testsuite", tests="1", failures="1", errors="0", skipped="0")
    ET.SubElement(ET.SubElement(child, "testcase", name="nested"), "failure")
    wrapper = ET.Element("testsuites")
    wrapper.append(parent)
    for root in (wrapper, parent):
        ET.ElementTree(root).write(xml_two)
        changed = {**second, "junit_sha256": hashlib.sha256(xml_two.read_bytes()).hexdigest()}
        summary_path.write_text(json.dumps(with_partition(changed, range(10, 15))))
        assert runner._reusable_shard(
            summary_path, xml_two, expected_source=expected, group=2, groups=12,
            selection_fingerprint=selection_fp,
        ) is None
        report = runner._junit_report(xml_two)
        assert report and report.counts == {"passed_count": 4, "failed_count": 1, "skipped_count": 1}

    del child.attrib["failures"]
    ET.ElementTree(parent).write(xml_two)
    assert runner._junit_report(xml_two) is None

    xml_two.write_bytes(xml_path.read_bytes())
    assert not runner._reduce_shards(tmp_path, [first, other])[1]
    xml_two.unlink()
    assert not runner._reduce_shards(tmp_path, [first, other])[1]
    for invalid in (b"partial", b"<testsuites/>", b'<testsuite tests="1" failures="0" errors="0" skipped="2"/>'):
        xml_two.write_bytes(invalid)
        assert runner._junit_report(xml_two) is None

    for detail in ("", "<testcase><error/></testcase>", "<testcase><skipped/></testcase>"):
        xml_two.write_text(
            f'<testsuite tests="1" failures="0" errors="0" skipped="0">{detail}</testsuite>'
        )
        assert runner._junit_report(xml_two) is None

    receipt_check = {
        "schema_version": "exact_release_check_receipt_v0",
        "source": expected,
        "status": "passed",
        "result_schema_version": "pytest_summary_v0",
        "result_digest": runner._canonical_sha256(counts),
        "completed_at": datetime.now(timezone.utc).isoformat(),
        "summary": counts,
    }
    manifest = _manifest(source=expected)
    manifest["qualifications"]["pytest"] = receipt_check  # type: ignore[index]
    evaluated = build_exact_release_commit_qualification(manifest, observed_source=expected)
    assert evaluated["ready_for_release"] is True
    assert evaluated["qualifications"]["pytest"]["summary"] == counts


def _clean_release_repo(tmp_path: Path, tests: dict[str, str]) -> Path:
    repo = tmp_path / "clean-repo"
    (repo / "loopx").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / ".gitignore").write_text("__pycache__/\n*.pyc\n.test_durations\n", encoding="utf-8")
    # Anchor pytest node IDs to the candidate even when TMPDIR is inside a checkout.
    (repo / "pyproject.toml").write_text(
        f'[project]\nname = "loopx"\nversion = "{__version__}"\n\n[tool.pytest.ini_options]\n',
        encoding="utf-8",
    )
    (repo / "loopx" / "__init__.py").write_text(f'__version__ = "{__version__}"\n', encoding="utf-8")
    for name, source in tests.items():
        (repo / "tests" / name).write_text(source, encoding="utf-8")
    _git(repo, "init")
    _git(repo, "config", "user.email", "loopx@example.invalid")
    _git(repo, "config", "user.name", "LoopX Test")
    _git(repo, "add", ".gitignore", "pyproject.toml", "loopx/__init__.py", "tests")
    _git(repo, "commit", "-m", "init")
    return repo


def test_release_reuses_only_verified_unchanged_inputs(tmp_path: Path) -> None:
    repo = _clean_release_repo(tmp_path, {"test_change.py": "def test_value(): pass\n"})
    old = collect_release_source_identity(repo)
    checks = _manifest(source=old)["qualifications"]
    _git(repo, "commit", "--allow-empty", "-m", "same tree")
    def evaluate():
        candidate = collect_release_source_identity(repo)
        return build_exact_release_commit_qualification(
            {**_manifest(source=candidate), "qualifications": checks},
            observed_source=candidate, repo_root=repo,
        )

    assert evaluate()["ready_for_release"]
    (repo / "tests/test_change.py").write_text("def test_value(): assert True\n", encoding="utf-8")
    _git(repo, "commit", "-am", "test correction")
    result = evaluate()
    reusable = ["doubao_actual_default", "full_public", "install_upgrade_host", "verify_tree"]
    assert result["reused_qualification_ids"] == reusable
    assert result["decision"] == "hold_source_mismatch"
    candidate = collect_release_source_identity(repo)
    checks.update({k: v for k, v in _manifest(source=candidate)["qualifications"].items() if k not in reusable})
    result = evaluate()
    assert result["ready_for_release"]
    assert result["qualifications"]["verify_tree"]["source"] == old
    assert not build_exact_release_commit_qualification(
        {**_manifest(source=candidate), "qualifications": checks}, observed_source=candidate,
    )["ready_for_release"]
    key = "install_upgrade_host"
    checks[key] = {**checks[key], "status": "failed"}
    assert not evaluate()["ready_for_release"]
    checks[key] = {**checks[key], "status": "passed", "source": {**old, "git_tree": candidate["git_tree"]}}
    assert not evaluate()["ready_for_release"]
    checks[key]["source"] = old
    (repo / "tests/conftest.py").write_text("# shared fixture\n", encoding="utf-8")
    _git(repo, "add", "tests/conftest.py")
    _git(repo, "commit", "-m", "shared inputs")
    assert not evaluate()["ready_for_release"]


def test_release_rechecks_only_affected_partitions(tmp_path: Path) -> None:
    from scripts.qualify_release_commit import main

    cases = {f"test_{i}.py": f"def test_{i}(): pass\n" for i in range(8)}
    # The producer still passes when its helper breaks a different shard.
    cases["test_1.py"] += "def value(): return 1\n"
    cases["test_4.py"] += "from test_1 import value as shared\n"
    cases["test_7.py"] = "def test_7():\n    from test_4 import shared\n    assert shared() == 1\n"
    cases["conftest.py"] = "def shared_input():\n    import test_3\n    return test_3\n"
    repo = _clean_release_repo(tmp_path, cases)
    out = tmp_path / "results"
    args = ["--repo-root", str(repo), "--output-dir", str(out)]
    summary = out / "pytest-shards-process-summary.json"

    def run(expected_exit=0, layout=("--shards", "4")):
        assert main([*args, *layout]) == expected_exit
        return json.loads(summary.read_bytes())["shards"]

    before = run()
    old = collect_release_source_identity(repo)
    (repo / "tests/test_0.py").write_text("def test_0(): assert 1\n", encoding="utf-8")
    _git(repo, "commit", "-am", "single test fix")
    after = run()
    assert len(before) == 4 and sum(row["resumed"] for row in after) == 3
    assert all(row["source"] == old for row in after if row["resumed"])
    assert all(row["resumed"] for row in run())
    (repo / "tests/test_0.py").write_text("def test_0(): assert False\n", encoding="utf-8")
    _git(repo, "commit", "-am", "regression")
    run(expected_exit=1)
    (repo / "tests/test_0.py").write_text(cases["test_0.py"], encoding="utf-8")
    (repo / "tests/test_1.py").write_text(cases["test_1.py"].replace("return 1", "return 2"))
    _git(repo, "commit", "-am", "fix local failure but break a shared helper")
    prior = {p: p.read_bytes() for p in (out / "pytest-shard-4-process-summary.json", out / "pytest-shard-4.xml")}
    failed = run(expected_exit=1)
    assert {n for row in failed if row["resumed"] for n in row["partition"]["completed"]} == {2, 3}
    assert json.loads((out / "receipt-pytest.json").read_bytes())["summary"]["failed_count"] == 1
    # Model an interrupted wave. A stale first selection and a current third
    # shard must not make the old fourth shard's indirect import safe to reuse.
    for path, data in prior.items():
        path.write_bytes(data)
    first = out / "pytest-shard-1-process-summary.json"
    stale = json.loads(first.read_bytes())
    stale["selection_fingerprint"] = "sha256:" + "0" * 64
    first.write_text(json.dumps(stale))
    summary.unlink()
    retry = run(expected_exit=1, layout=("--max-workers", "1"))
    assert [row["resumed"] for row in retry] == [False, True, True, False]
    assert retry[-1]["counts"]["failed_count"] == 1
    (repo / "tests/test_1.py").write_text(cases["test_1.py"], encoding="utf-8")
    (repo / "tests/test_3.py").write_text("def test_3(): assert True\n", encoding="utf-8")
    _git(repo, "commit", "-am", "change a conftest input")
    assert not any(row["resumed"] for row in run())
    (repo / "tests/test_0.py").write_text("def test_renamed(): pass\n", encoding="utf-8")
    _git(repo, "commit", "-am", "changed collection")
    assert not any(row["resumed"] for row in run())


def test_full_release_checks_candidate_oar_before_starting_workers(tmp_path: Path) -> None:
    from scripts.qualify_release_commit import main

    repo = _clean_release_repo(tmp_path, {"test_ok.py": "def test_ok(): pass\n"})
    (repo / "package.json").write_text('{"dependencies":{"@botiverse/oar":"1.2.3"}}')
    with (repo / ".gitignore").open("a") as ignore:
        ignore.write("node_modules/\n")
    host = repo / "loopx/control_plane/oar/session_host_server.ts"
    host.parent.mkdir(parents=True)
    host.touch()
    _git(repo, "add", "package.json", ".gitignore", str(host))
    _git(repo, "commit", "-m", "Pin adapter")
    out = tmp_path / "qualification"
    args = ["--repo-root", str(repo), "--output-dir", str(out), "--shards", "1"]
    assert main([*args, "--preflight-since", "HEAD"]) == 0
    installed = repo / "node_modules/@botiverse/oar/package.json"
    installed.parent.mkdir(parents=True)
    for options in ([], ["--preflight-since", "HEAD", "--finalize"]):
        with pytest.raises(RuntimeError, match="@botiverse/oar"):
            main([*args, *options])
        assert not list(out.glob("pytest-shard-*"))
        installed.write_text('{"version":"1.2.2"}')
    installed.write_text('{"version":"1.2.3"}')
    assert main(args) == 0
    installed.unlink()
    with pytest.raises(RuntimeError, match="@botiverse/oar"):
        main(args)
    assert not (out / "receipt-pytest.json").exists()


def test_release_repairs_run_changed_tests_until_freeze_then_resume_exact_work(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.qualify_release_commit import main

    repo = _clean_release_repo(tmp_path, {"test_unchanged.py": "def test_base(): pass\n"})
    out = tmp_path / "diagnostics"
    args = ["--repo-root", str(repo), "--output-dir", str(out), "--shards", "1", "--no-pytest-split"]
    for i in range(2):
        changed = f"tests/test_fix_{i}.py"
        (repo / changed).write_text("def test_fix(): pass\n", encoding="utf-8")
        _git(repo, "add", changed)
        _git(repo, "commit", "-m", "fix")
        assert main([*args, "--preflight-since", "HEAD^"]) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["diagnostic_only"] is True
        assert result["preflight"]["selected_tests"] == [changed]
        assert not list(out.glob("pytest-shard-*"))
        assert not list(out.glob("receipt-*"))

    # Even a green empty selection cannot qualify the candidate.
    assert main([*args, "--preflight-since", "HEAD"]) == 0
    assert not list(out.glob("receipt-*"))
    assert main([*args, "--preflight-since", "HEAD", "--finalize"]) == 0
    assert json.loads((out / "receipt-pytest.json").read_bytes())["summary"]["passed_count"] == 3
    shards = out / "pytest-shards-process-summary.json"
    for options, reused in (([], True), (["--no-resume"], False)):
        assert main([*args, *options]) == 0
        assert json.loads(shards.read_bytes())["shards"][0]["resumed"] is reused
    _git(repo, "commit", "--allow-empty", "-m", "new candidate")
    assert main(args) == 0
    assert json.loads(shards.read_bytes())["shards"][0]["resumed"]


def test_failed_change_blocks_private_packs_and_pytest_before_launch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.qualify_release_commit import main

    repo = _clean_release_repo(tmp_path, {"test_sample.py": "def test_old(): pass\n"})
    (repo / "tests/test_sample.py").write_text("def test_bad(): assert False\n", encoding="utf-8")
    _git(repo, "commit", "-am", "regression")
    out = tmp_path / "out"
    args = ["--repo-root", str(repo), "--output-dir", str(out), "--preflight-since", "HEAD^",
            "--verify-tree-repo", str(tmp_path / "absent"), "--verify-tree-revision", "1" * 40]
    with pytest.raises(SystemExit):
        main(args)
    assert "--finalize" in capsys.readouterr().err
    assert main([*args, "--finalize", "--no-keep-failed-namespaces"]) == 1
    assert json.loads(capsys.readouterr().out)["preflight"]["exit_code"] == 1
    assert not list(out.glob("receipt-*"))
    assert not list(out.glob("pytest-shard-*"))


def test_qualify_release_commit_runs_end_to_end_on_clean_repo(tmp_path: Path) -> None:
    repo = _clean_release_repo(tmp_path, {
        "test_sample.py": (
            "from pathlib import Path\n"
            "import loopx\n"
            "import pytest\n"
            "def test_candidate_import():\n"
            "    if not __debug__: pytest.fail('assertions disabled')\n"
            "    assert Path(loopx.__file__).resolve().parent.parent == Path.cwd()\n"
            "@pytest.mark.parametrize('value', [1], ids=['nested::[a&b]'])\n"
            "def test_skip_b(value): pytest.skip('ok')\n"
        ),
    })

    stale = tmp_path / "stale" / "loopx"
    stale.mkdir(parents=True)
    (stale / "__init__.py").write_text('raise RuntimeError("stale package imported")\n', encoding="utf-8")
    out_dir = tmp_path / "out"
    completed = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "qualify_release_commit.py"),
            "--repo-root",
            str(repo),
            "--output-dir",
            str(out_dir),
            "--shards",
            "1",
            "--no-pytest-split",
        ],
        cwd=REPO_ROOT,
        env={
            **os.environ, "PYTHONPATH": str(stale.parent), "PYTHONSAFEPATH": "1",
            "PYTEST_ADDOPTS": "-k candidate_import", "PYTHONOPTIMIZE": "2",
        },
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    receipt = json.loads((out_dir / "receipt-pytest.json").read_text(encoding="utf-8"))
    assert receipt["status"] == "passed"
    assert receipt["summary"] == {"passed_count": 1, "failed_count": 0, "skipped_count": 1}
    assert str(tmp_path) not in json.dumps(receipt)


def test_release_cannot_drop_a_collected_failure_before_splitting(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.qualify_release_commit import main

    repo = _clean_release_repo(tmp_path, {"test_sample.py": "def test_ok(): pass\n"})
    (repo / "tests/test_sample.py").write_text(
        "def test_ok(): pass\ndef test_regression(): assert False\n", encoding="utf-8"
    )
    (repo / "tests/conftest.py").write_text(
        "import pytest\n"
        "@pytest.hookimpl(tryfirst=True)\n"
        "def pytest_collection_modifyitems(config, items):\n"
        "    config.hook.pytest_deselected(items=[items.pop()])\n", encoding="utf-8"
    )
    _git(repo, "add", "tests")
    _git(repo, "commit", "-m", "Filter a collected regression")
    out = tmp_path / "out"
    args = ["--repo-root", str(repo), "--output-dir", str(out), "--no-keep-failed-namespaces"]
    assert main([*args, "--shards", "1", "--preflight-since", "HEAD^"]) == 1
    assert "partition" in capsys.readouterr().err
    assert not (out / "pytest-shard-1.log").exists()
    assert not (out / "receipt-pytest.json").exists()

    for retry in ([], ["--resume"]):
        assert main([*args, "--shards", "1", "--no-pytest-split", *retry]) == 1
        assert "partition" in capsys.readouterr().err
        receipt = json.loads((out / "receipt-pytest.json").read_text())
        assert receipt["status"] == "failed" and receipt["summary"]["passed_count"] == 1


@pytest.mark.parametrize("fault", ["test_failure", "masked_failure", "missing_report"])
def test_failed_release_preflight_cannot_leave_a_passing_wave(tmp_path: Path, fault: str) -> None:
    repo = _clean_release_repo(tmp_path, {
        "test_base.py": "def test_base(): pass\n",
        # Imported helpers are outside pytest's assertion rewriting.
        "release_check.py": "def verify(ok): assert ok\n",
    })
    changed = "tests/test_changed.py"
    (repo / changed).write_text(
        "from pathlib import Path\n"
        "from release_check import verify\n"
        "def test_visible(): pass\n"
        "def test_regression():\n"
        "    Path('../namespace').write_text(str(Path.home().parent))\n"
        f"    verify({fault == 'missing_report'})\n", encoding="utf-8"
    )
    if fault != "test_failure":
        hook = (
            "def pytest_sessionfinish(session): session.exitstatus = 0"
            if fault == "masked_failure"
            else "from pathlib import Path\ndef pytest_unconfigure(config): Path(config.option.xmlpath).unlink()"
        )
        (repo / "tests/conftest.py").write_text(hook + "\n", encoding="utf-8")
        _git(repo, "add", "tests/conftest.py")
    _git(repo, "add", changed)
    _git(repo, "commit", "-m", "change")
    out = tmp_path / "out"
    out.mkdir()
    receipt = out / "receipt-pytest.json"
    receipt.write_text('{"status":"passed"}', encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable, str(REPO_ROOT / "scripts" / "qualify_release_commit.py"),
            "--repo-root", str(repo), "--output-dir", str(out), "--preflight-since", "HEAD^",
            "--shards", "1", "--no-pytest-split", "--resume", "--no-keep-failed-namespaces",
        ],
        cwd=REPO_ROOT, env={**os.environ, "PYTEST_ADDOPTS": "-k visible", "PYTHONOPTIMIZE": "1"},
        capture_output=True, text=True,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert not (out / "pytest-shard-1.log").exists()
    preflight = json.loads(result.stdout)["preflight"]
    assert preflight["selected_tests"] == [changed]
    assert preflight["exit_code"] == 1
    assert json.loads((out / "preflight-summary.json").read_text()) == preflight
    assert (out / "preflight.xml").is_file() == (fault != "missing_report")
    if fault == "missing_report":
        assert "JUnit report is missing or invalid" in result.stderr
    elif fault == "masked_failure":
        assert "JUnit report contains failures or errors" in result.stderr
    assert not receipt.exists()
    assert not (out / "pytest-shard-1.xml").exists()
    assert not Path((tmp_path / "namespace").read_text()).exists()


@pytest.mark.parametrize("target", ["preflight.xml", "pytest-shard-1.xml", "pytest-shard-1-durations.json"])
@pytest.mark.parametrize("cleanup", [False, True], ids=["default", "explicit-cleanup"])
def test_release_publish_failure_respects_retention(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str, cleanup: bool,
) -> None:
    qualify = runpy.run_path(str(REPO_ROOT / "scripts" / "qualify_release_commit.py"))["main"]
    repo = _clean_release_repo(tmp_path, {"test_sample.py": "def test_sample(): pass\n"})
    out = tmp_path / "out"
    stopped: list[Path] = []
    error = OSError(errno.ENOSPC, "no space for release evidence")
    publish = qualify.__globals__["write_bytes_atomic"]
    original = "durations.json" if target.endswith(".json") else "report.xml"
    attempted: list[bytes] = []

    def fail_publish(path: Path, payload: bytes) -> None:
        if path != out.resolve() / target:
            publish(path, payload)
            return
        assert len(stopped) == 1
        attempted.append(payload)
        raise error

    monkeypatch.setitem(qualify.__globals__, "_shard_temp_base_dir", lambda: str(tmp_path))
    monkeypatch.setitem(qualify.__globals__, "_load_runtime_stopper", lambda _: stopped.append)
    monkeypatch.setitem(qualify.__globals__, "write_bytes_atomic", fail_publish)
    args = ["--repo-root", str(repo), "--output-dir", str(out), "--shards", "1"]
    if target == "preflight.xml":
        (repo / "tests/test_sample.py").write_text("def test_changed(): pass\n", encoding="utf-8")
        _git(repo, "commit", "-am", "change")
        args.extend(["--preflight-since", "HEAD^", "--no-pytest-split"])
    else:
        args.extend(["--durations-out", str(tmp_path / "merged.json")])
    if cleanup:
        args.append("--no-keep-failed-namespaces")
    with pytest.raises(OSError) as exc:
        qualify(args)
    assert exc.value is error
    (root,) = stopped
    (payload,) = attempted
    if cleanup:
        assert not root.exists()
    else:
        assert (root / original).read_bytes() == payload
    assert not (out / target).exists()
    assert not (out / "preflight-summary.json").exists()
    assert not (out / "pytest-shard-1-process-summary.json").exists()
    assert not (out / "receipt-pytest.json").exists()
    if target == "preflight.xml":
        assert not (out / "pytest-shard-1.log").exists()


def test_release_failed_attempt_cleanup_respects_shutdown_and_retention(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    qualify = runpy.run_path(str(REPO_ROOT / "scripts" / "qualify_release_commit.py"))["main"]
    repo = _clean_release_repo(tmp_path, {"test_sample.py": "def test_sample(): pass\n"})
    out = tmp_path / "out"
    stopped: list[Path] = []

    def stop(root: Path) -> None:
        assert (root / "home").is_dir()
        stopped.append(root)

    monkeypatch.setitem(qualify.__globals__, "_shard_temp_base_dir", lambda: str(tmp_path))
    monkeypatch.setitem(qualify.__globals__, "_load_runtime_stopper", lambda _: stop)
    args = [
        "--repo-root", str(repo), "--output-dir", str(out), "--shards", "1",
        "--no-pytest-split", "--python", str(tmp_path / "missing-python"),
    ]
    with pytest.raises(FileNotFoundError):
        qualify(args)
    (retained,) = stopped
    assert retained.is_dir()

    with pytest.raises(FileNotFoundError):
        qualify([*args, "--no-keep-failed-namespaces"])
    assert len(stopped) == 2
    assert retained.is_dir() and not stopped[1].exists()
    assert not (out / "receipt-pytest.json").exists()

    def failed_stop(root: Path) -> None:
        stop(root)
        raise RuntimeError("shutdown failed")

    monkeypatch.setitem(qualify.__globals__, "_load_runtime_stopper", lambda _: failed_stop)
    with pytest.raises(RuntimeError, match="shutdown failed"):
        qualify([*args, "--no-keep-failed-namespaces"])
    assert len(stopped) == 3 and stopped[2].is_dir()

    # A startup error must not leave the previous preflight looking successful.
    (repo / "tests/test_sample.py").write_text("def test_changed(): pass\n")
    _git(repo, "add", "tests/test_sample.py")
    _git(repo, "commit", "-m", "change")
    summary = out / "preflight-summary.json"
    summary.write_text('{"exit_code": 0}')
    monkeypatch.setitem(qualify.__globals__, "_load_runtime_stopper", lambda _: stop)
    with pytest.raises(FileNotFoundError):
        qualify([*args, "--preflight-since", "HEAD^", "--no-keep-failed-namespaces"])
    assert not summary.exists()
    assert len(stopped) == 4 and not stopped[3].exists()


def test_select_preflight_tests_honors_pyproject_norecursedirs(tmp_path: Path) -> None:
    runner = runpy.run_path(str(REPO_ROOT / "scripts" / "qualify_release_commit.py"))
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\n'
        'norecursedirs = [".*", "*.egg", ".local", "build", "dist", "deprecate", '
        '"node_modules", "venv", "packages/loopx-sample-turn", "packages/loopx-memt-turn"]\n',
        encoding="utf-8",
    )
    candidates = [
        "packages/loopx-sample-turn/tests/test_host.py",
        "packages/loopx-memt-turn/tests/test_memt.py",
        "packages/loopx-sample-turn-other/tests/test_other.py",
        ".venv/lib/test_hidden.py",
        "tests/.local/test_private.py",
        "tests/pkg.egg/test_egg.py",
        "build/test_build.py",
        "node_modules/pkg/test_node.py",
        "tests/test_core.py",
    ]
    for rel in candidates:
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("def test_ok(): pass\n", encoding="utf-8")

    selected = runner["select_preflight_tests"](candidates, repo_root=repo)
    assert selected == [
        "packages/loopx-sample-turn-other/tests/test_other.py",
        "tests/test_core.py",
    ]


@pytest.mark.parametrize("option", [
    "@selection.txt", "-c", "-cpytest.ini", "--config-file=external.ini", "--group=1", "--junitxml=other.xml",
    "-k", "--deselect=test.py", "--last-failed", "-p", "--override-ini=addopts=-k sample",
])
def test_release_rejects_unfrozen_selection_before_reuse(
    tmp_path: Path, option: str, capsys: pytest.CaptureFixture[str],
) -> None:
    runner = runpy.run_path(str(REPO_ROOT / "scripts" / "qualify_release_commit.py"))
    receipt = tmp_path / "receipt-pytest.json"
    receipt.write_text("previous success", encoding="utf-8")
    mask = os.umask(0o022)
    try:
        with pytest.raises(SystemExit) as error:
            runner["main"](["--output-dir", str(tmp_path), "--resume", f"--pytest-arg={option}"])
    finally:
        os.umask(mask)
    assert error.value.code == 2 and "reporting options only" in capsys.readouterr().err
    assert not receipt.exists()


def test_release_resume_requires_the_same_python_and_tool_order(tmp_path: Path) -> None:
    import shutil

    from scripts.qualify_release_commit import main

    repo = _clean_release_repo(tmp_path, {
        "test_tools.py": """import os
from pathlib import Path

def test_tool():
    tools = (Path(folder) / 'release-test-tool' for folder in os.get_exec_path())
    assert next(tool for tool in tools if tool.is_file()).read_text() == 'ok'
    folder = Path(__file__).parents[2] / 'good'
    if (folder / 'temporary').exists():
        tool = folder / ('uv.exe' if os.name == 'nt' else 'uv')
        (folder / 'temporary').replace(tool)
        assert tool.read_bytes() == b'first'
        (folder / 'restored').replace(tool)
""",
    })
    good, bad = tmp_path / "good", tmp_path / "bad"
    for folder, value in ((good, "ok"), (bad, "wrong")):
        folder.mkdir()
        (folder / "release-test-tool").write_text(value)
    out = tmp_path / "out"

    def run(output: Path, first: Path, second: Path, *options: str) -> int:
        return main([
            "--repo-root", str(repo), "--output-dir", str(output), "--resume",
            "--shards", "1", "--no-pytest-split", "--no-keep-failed-namespaces",
            "--extra-bin-dir", str(first), "--extra-bin-dir", str(second), *options,
        ])

    # The search order can stay fixed while a tool at the same path changes.
    tool = good / ("uv.exe" if os.name == "nt" else "uv")
    tool.write_bytes(b"first")
    tool.chmod(0o755)
    assert run(out, good, bad) == 0
    tool.write_bytes(b"other")
    assert run(out, good, bad) == 0
    assert not json.loads((out / "pytest-shards-process-summary.json").read_bytes())["shards"][0]["resumed"]
    # The same tool bytes can return before the coordinator checks the wave.
    # Preserve the original modification time, too.
    for name, value in (("temporary", b"first"), ("restored", b"other")):
        replacement = good / name
        replacement.write_bytes(value)
        replacement.chmod(0o755)
        os.utime(replacement, ns=(tool.stat().st_atime_ns, tool.stat().st_mtime_ns))
    with pytest.raises(RuntimeError, match="changed during qualification"):
        run(out, good, bad, "--no-resume")
    assert tool.read_bytes() == b"other" and not (out / "receipt-pytest.json").exists()
    assert run(out, good, bad) == 0
    assert not json.loads((out / "pytest-shards-process-summary.json").read_bytes())["shards"][0]["resumed"]
    retry = shutil.copytree(out, tmp_path / "retry")
    # A different executable in the same directory leaves PATH unchanged.
    with pytest.raises(FileNotFoundError):
        run(retry, good, bad, "--python", str(Path(sys.executable).with_name("missing-release-python")))
    assert not (retry / "receipt-pytest.json").exists()
    assert run(out, bad, good) == 1
    assert json.loads((out / "receipt-pytest.json").read_text())["status"] == "failed"


def test_release_retry_looks_up_relative_tools_from_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.qualify_release_commit import main

    repo = _clean_release_repo(tmp_path, {
        "test_tool.py": """import shutil
from pathlib import Path

def test_tool():
    with Path("../visits").open("ab") as visits:
        visits.write(Path(shutil.which("uv")).read_bytes())
""",
    })
    caller = tmp_path / "caller"
    caller.mkdir()
    name = "uv.exe" if os.name == "nt" else "uv"
    for owner in (tmp_path, caller):
        (owner / "tools").mkdir()
        tool = owner / "tools" / name
        tool.write_bytes(b"a")
        tool.chmod(0o755)
    (caller / "nested").mkdir()
    monkeypatch.chdir(caller / "nested")
    monkeypatch.setenv("PATH", "../tools" + os.pathsep + os.environ["PATH"])
    args = [
        "--repo-root", str(repo), "--output-dir", str(tmp_path / "out"),
        "--shards", "1", "--no-pytest-split", "--no-keep-failed-namespaces",
    ]
    assert main(args) == 0
    (tmp_path / "tools" / name).write_bytes(b"b")
    assert main(args) == 0
    assert (tmp_path / "visits").read_bytes() == b"ab"
    (caller / "tools" / name).write_bytes(b"c")
    assert main(args) == 0
    assert (tmp_path / "visits").read_bytes() == b"ab"


def test_release_retry_excludes_shard_that_saw_a_new_tool(tmp_path: Path) -> None:
    from scripts.qualify_release_commit import main

    repo = _clean_release_repo(tmp_path, {
        "test_lookup.py": """from pathlib import Path
import os, shutil

def test_lookup():
    root = Path(__file__).parents[2]
    if (root / "pending").exists():
        (root / "pending").replace(root / "early" / ("uv.exe" if os.name == "nt" else "uv"))
    (root / "observed").write_bytes(Path(shutil.which("uv")).read_bytes())
""",
    })
    early, late, out = tmp_path / "early", tmp_path / "late", tmp_path / "out"
    early.mkdir()
    late.mkdir()
    name = "uv.exe" if os.name == "nt" else "uv"
    for tool, value in ((late / name, b"normal"), (tmp_path / "pending", b"temporary")):
        tool.write_bytes(value)
        tool.chmod(0o755)
    args = [
        "--repo-root", str(repo), "--output-dir", str(out), "--shards", "1",
        "--extra-bin-dir", str(early), "--extra-bin-dir", str(late),
        "--no-pytest-split", "--no-keep-failed-namespaces",
    ]
    with pytest.raises(RuntimeError, match="changed during qualification"):
        main(args)
    assert (tmp_path / "observed").read_bytes() == b"temporary"
    assert not (out / "receipt-pytest.json").exists()
    (early / name).unlink()
    assert main(args) == 0
    assert (tmp_path / "observed").read_bytes() == b"normal"
    (early / "unrelated").touch()
    (tmp_path / "observed").unlink()
    assert main(args) == 0
    assert not (tmp_path / "observed").exists()


@pytest.mark.skipif(os.name == "nt", reason="requires POSIX launcher links")
def test_release_retry_tracks_intermediate_tool_links(tmp_path: Path) -> None:
    from scripts.qualify_release_commit import main

    repo = _clean_release_repo(tmp_path, {
        "test_link.py": """from pathlib import Path
import shutil

def test_link():
    root = Path(__file__).parents[2]
    launcher = root / "bin/uv"
    assert Path(shutil.which("uv")) == launcher
    if (root / "next").exists():
        (root / "next").replace(root / "current")
        assert launcher.read_bytes() == b"temporary"
        (root / "previous").replace(root / "current")
    else:
        assert launcher.read_bytes() == b"stable"
""",
    })
    for name in ("stable", "temporary"):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "uv").write_bytes(name.encode())
        (folder / "uv").chmod(0o755)
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "uv").symlink_to("../current/uv")
    (tmp_path / "current").symlink_to("stable")
    (tmp_path / "next").symlink_to("temporary")
    (tmp_path / "previous").symlink_to("stable")
    out = tmp_path / "out"
    args = [
        "--repo-root", str(repo), "--output-dir", str(out), "--extra-bin-dir", str(tools),
        "--shards", "1", "--no-pytest-split", "--no-keep-failed-namespaces",
    ]
    # The launcher and the original executable are untouched throughout.
    with pytest.raises(RuntimeError, match="changed during qualification"):
        main(args)
    assert not (out / "receipt-pytest.json").exists()
    for resumed in (False, True):
        (tools / f"unrelated-{resumed}").touch()
        assert main(args) == 0
        shard, = json.loads((out / "pytest-shards-process-summary.json").read_bytes())["shards"]
        assert shard["resumed"] is resumed


def test_concurrent_release_waves_cannot_sign_another_partition(tmp_path: Path) -> None:
    import time

    repo = _clean_release_repo(tmp_path, {
        "test_pair.py": "def test_a(): pass\ndef test_b(): pass\n",
        "conftest.py": """
import os, time
from pathlib import Path

def pytest_unconfigure(config):
    if marker := os.environ.get("RELEASE_WAVE_MARKER"):
        barrier = Path(marker)
        barrier.write_text(str(config.option.xmlpath), encoding="utf-8")
        deadline = time.monotonic() + 60
        while not barrier.with_suffix(".go").exists():
            assert time.monotonic() < deadline
            time.sleep(0.05)
""",
    })
    out = tmp_path / "qualification"
    marker = tmp_path / "first"
    command = [
        sys.executable, str(REPO_ROOT / "scripts" / "qualify_release_commit.py"),
        "--repo-root", str(repo), "--output-dir", str(out), "--shards",
    ]
    with subprocess.Popen(
        [*command, "1"], env={**os.environ, "RELEASE_WAVE_MARKER": str(marker)},
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ) as first:
        try:
            deadline = time.monotonic() + 60
            while not marker.exists() and first.poll() is None and time.monotonic() < deadline:
                time.sleep(0.05)
            assert marker.is_file()
            # A waiter must fail before deleting or replacing the first wave's evidence.
            second = subprocess.run([*command, "2"], capture_output=True, text=True, timeout=45)
        finally:
            marker.with_suffix(".go").touch()
            stdout, stderr = first.communicate(timeout=45)
        assert first.returncode == 0, stdout + stderr

    resumed = subprocess.run([*command, "1", "--resume"], capture_output=True, text=True, timeout=45)
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    assert json.loads(resumed.stdout)["summary"]["passed_count"] == 2
    assert second.returncode != 0 and "output directory is busy" in second.stderr
    # The child cannot publish late into a new wave even if its parent is interrupted.
    child_xml = Path(marker.read_text(encoding="utf-8"))
    assert child_xml.parent != out and not child_xml.exists()
    first_shard, = json.loads((out / "pytest-shards-process-summary.json").read_text())["shards"]
    assert first_shard["resumed"] is True and not (out / "pytest-shard-2.xml").exists()


def test_release_shards_freeze_implicit_timings_and_resume_the_same_partition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import xml.etree.ElementTree as ET

    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    # A slow final test used to leave the second shard empty. Clear the cache
    # in the first worker to check that both workers use the original partition.
    repo = _clean_release_repo(tmp_path, {
        "test_cases.py": (
            "from pathlib import Path\n"
            "def test_a(): pass\n"
            "def test_b(): pass\n"
            "def test_c(): pass\n"
            "def test_d(): Path('.test_durations').write_text('{}')\n"
        ),
    })
    (repo / ".test_durations").write_text(json.dumps({
        f"tests/test_cases.py::test_{key}": seconds
        for key, seconds in zip("abcd", (1, 1, 1, 10), strict=True)
    }))
    out = tmp_path / "out"

    def run() -> list[list[str]]:
        completed = subprocess.run(
            [
                sys.executable, str(REPO_ROOT / "scripts" / "qualify_release_commit.py"),
                "--repo-root", str(repo), "--output-dir", str(out),
                "--shards", "2", "--max-workers", "1", "--resume",
                "--pytest-arg=--tb=short",
            ],
            cwd=REPO_ROOT, capture_output=True, text=True,
        )
        assert completed.returncode == 0, completed.stdout + completed.stderr
        return [
            [case.attrib["name"] for case in ET.parse(out / f"pytest-shard-{group}.xml").iter("testcase")]
            for group in (1, 2)
        ]

    assert run() == [["test_d"], ["test_a", "test_b", "test_c"]]
    # The cache changed outside Git. Reusing the old first group would duplicate test_d and lose test_a.
    (out / "pytest-shard-2.xml").unlink()
    assert run() == [["test_a", "test_c"], ["test_b", "test_d"]]


def test_qualify_release_commit_clean_durations_and_resume_seed_merge(tmp_path: Path) -> None:
    # Reproduce an enclosing pytest project even with a system temporary directory.
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    repo = _clean_release_repo(tmp_path, {
        "test_alpha.py": "def test_alpha(): assert 1 + 1 == 2\n",
        "test_beta.py": "def test_beta(): assert 2 + 2 == 4\n",
    })

    seed_path = tmp_path / "seed-durations.json"
    seed_path.write_text(
        json.dumps(
            {
                "tests/test_alpha.py::test_alpha": 99.0,
                "tests/test_beta.py::test_beta": 88.0,
                "tests/test_removed.py::test_removed": 77.0,
            }
        ),
        encoding="utf-8",
    )
    out_dir = tmp_path / "out"
    merged_path = tmp_path / "merged-durations.json"

    def qualify(durations: Path, *options: str) -> list[bool]:
        completed = subprocess.run(
            [
                sys.executable, str(REPO_ROOT / "scripts" / "qualify_release_commit.py"),
                "--repo-root", str(repo), "--output-dir", str(out_dir), "--shards", "2",
                "--durations-path", str(seed_path), "--durations-out", str(durations), *options,
            ],
            cwd=REPO_ROOT, capture_output=True, text=True,
        )
        assert completed.returncode == 0, completed.stdout + completed.stderr
        rows = json.loads((out_dir / "pytest-shards-process-summary.json").read_text())["shards"]
        assert [row["group"] for row in rows] == [1, 2]
        return [row["resumed"] for row in rows]

    assert qualify(merged_path) == [False, False]
    merged = json.loads(merged_path.read_text(encoding="utf-8"))
    assert set(merged) == {
        "tests/test_alpha.py::test_alpha",
        "tests/test_beta.py::test_beta",
    }
    assert 0.0 <= merged["tests/test_alpha.py::test_alpha"] < 10.0
    assert 0.0 <= merged["tests/test_beta.py::test_beta"] < 10.0
    assert not (out_dir / ".shard-1-durations.json").exists()
    assert not (out_dir / ".shard-2-durations.json").exists()

    # Now simulate resuming shard 1 while re-running shard 2 fresh: shard 1 keeps seed,
    # shard 2 writes fresh timing without overwriting shard 1's timing back to seed.
    shard1_xml = (out_dir / "pytest-shard-1.xml").read_text(encoding="utf-8")
    shard1_key = (
        "tests/test_alpha.py::test_alpha"
        if "test_alpha" in shard1_xml
        else "tests/test_beta.py::test_beta"
    )
    shard2_key = (
        "tests/test_beta.py::test_beta"
        if shard1_key == "tests/test_alpha.py::test_alpha"
        else "tests/test_alpha.py::test_alpha"
    )
    resumed_out = tmp_path / "resumed-durations.json"
    assert qualify(resumed_out, "--resume") == [True, True]
    # An ambiguous status should invalidate only its own shard.
    first = out_dir / "pytest-shard-1-process-summary.json"
    first.write_text('{"exit_code": 1,' + first.read_text(encoding="utf-8").lstrip()[1:], encoding="utf-8")
    assert qualify(resumed_out, "--resume") == [False, True]
    # An otherwise successful XML report from another group cannot prove coverage.
    second_xml = out_dir / "pytest-shard-2.xml"
    second_xml.write_text(shard1_xml, encoding="utf-8")
    assert qualify(resumed_out, "--resume") == [True, False]
    assert shard2_key.split("::")[1] in second_xml.read_text(encoding="utf-8")
    resumed_merged = json.loads(resumed_out.read_text(encoding="utf-8"))
    expected_shard1_seed = 99.0 if shard1_key == "tests/test_alpha.py::test_alpha" else 88.0
    assert resumed_merged.keys() == merged.keys()
    assert resumed_merged[shard1_key] == expected_shard1_seed
    assert 0.0 <= resumed_merged[shard2_key] < 10.0
    second_xml.unlink()
    (out_dir / "pytest-shard-2-process-summary.json").unlink()
    assert qualify(resumed_out, "--resume") == [True, False]


def test_release_resume_preserves_partition_when_throttling_workers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import qualify_release_commit as runner

    monkeypatch.setattr(runner, "default_pytest_parallelism", lambda: 4)
    repo = _clean_release_repo(tmp_path, {
        "test_cases.py": "import pytest\n@pytest.mark.parametrize('n', range(8))\ndef test_case(n): assert n >= 0\n",
    })
    out = tmp_path / "out"
    summary = out / "pytest-shards-process-summary.json"

    def run(*flags: str) -> list[bool]:
        assert runner.main(["--repo-root", str(repo), "--output-dir", str(out), *flags]) == 0
        result = json.loads(summary.read_bytes())
        assert result["passed"] and result["summary"]["passed_count"] == 8
        return [row["resumed"] for row in result["shards"]]

    assert run("--max-workers", "2") == [False, False]
    summary.unlink()
    first = out / "pytest-shard-1-process-summary.json"
    stale = json.loads(first.read_bytes())
    stale["selection_fingerprint"] = "sha256:" + "0" * 64
    first.write_text(json.dumps(stale))
    # The second shard still identifies the layout. Only the stale shard reruns.
    assert run("--max-workers", "1") == [False, True]
    first.write_text("{")
    assert run("--max-workers", "1") == [False, True]
    assert run() == [True, True]
    assert run("--shards", "1") == [False]
    assert run("--max-workers", "2", "--no-resume") == [False, False]
    _git(repo, "commit", "--allow-empty", "-m", "freeze again")
    assert run("--max-workers", "1") == [False]


def test_release_resume_preserves_unseeded_measurements_and_repairs_only_damaged_shards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("RELEASE_CASE_FAULT", raising=False)
    monkeypatch.delenv("REVERSE_CASES", raising=False)
    monkeypatch.setattr(os, "cpu_count", lambda: 6)
    qualify = runpy.run_path(str(REPO_ROOT / "scripts" / "qualify_release_commit.py"))["main"]
    repo = _clean_release_repo(tmp_path, {
        "test_unavailable.py": "import pytest\npytest.skip('unavailable', allow_module_level=True)\n",
        "test_cases.py": (
            "from pathlib import Path\n"
            "def test_a(): pass\n"
            "def test_b(): assert not Path('.test_durations').exists()\n"
        ),
        "conftest.py": """
import os
from xml.etree import ElementTree as ET
import pytest

@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    if config.option.group == 2 and os.environ.get("REVERSE_CASES"):
        items.reverse()

def pytest_unconfigure(config):
    if config.option.group == 2 and os.environ.get("RELEASE_CASE_FAULT"):
        report = ET.parse(config.option.xmlpath)
        suite = report.find("testsuite")
        case = next(case for case in suite.findall("testcase") if case.find("skipped") is None)
        if os.environ["RELEASE_CASE_FAULT"] == "drop":
            suite.remove(case)
            suite.set("tests", str(int(suite.get("tests")) - 1))
        else:
            case.set("name", "test_a")
        report.write(config.option.xmlpath)
""",
    })
    out = tmp_path / "out"
    merged = tmp_path / "merged.json"

    def run(*, expected: int = 0, automatic: bool = False) -> list[bool]:
        # Retry the same partition on a smaller worker pool.
        options = ["--max-workers", "2"] if automatic else ["--shards", "2", "--max-workers", "1"]
        assert qualify([
            "--repo-root", str(repo), "--output-dir", str(out), *options,
            "--resume", "--durations-out", str(merged), "--no-keep-failed-namespaces",
        ]) == expected
        rows = json.loads((out / "pytest-shards-process-summary.json").read_text())["shards"]
        return [row["resumed"] for row in rows]

    assert run(automatic=True) == [False, False]
    original = json.loads(merged.read_text())
    assert set(original) == {"tests/test_cases.py::test_a", "tests/test_cases.py::test_b"}
    merged.unlink()  # No previous aggregate or input seed is available.
    assert run() == [True, True]
    assert json.loads(merged.read_text()) == original

    second = out / "pytest-shard-2-durations.json"
    second.write_text('{"unrelated": 999}')
    # A skipped module leaves a nonempty, internally consistent report even
    # when the writer drops the only executed case and updates its total.
    # Substituting the other shard's test even preserves all the counts.
    for fault in ("drop", "substitute"):
        monkeypatch.setenv("RELEASE_CASE_FAULT", fault)
        assert run(expected=1) == [True, False]
        assert "partition" in capsys.readouterr().err
        assert json.loads((out / "receipt-pytest.json").read_text())["status"] == "failed"
        assert json.loads(merged.read_text()) == original
    monkeypatch.delenv("RELEASE_CASE_FAULT")
    assert run() == [True, False]
    wave = json.loads((out / "pytest-shards-process-summary.json").read_text())
    assert wave["summary"] == {"passed_count": 2, "skipped_count": 2, "failed_count": 0}
    repaired = json.loads(merged.read_text())
    assert repaired.keys() == original.keys()
    assert repaired["tests/test_cases.py::test_a"] == original["tests/test_cases.py::test_a"]

    # The digest binds the bytes but cannot certify a contradictory passing total.
    xml = out / "pytest-shard-2.xml"
    report = ET.parse(xml)
    case = report.find(".//testcase[@name='test_b']")
    assert case is not None
    ET.SubElement(case, "failure")
    report.write(xml, encoding="utf-8")
    summary = out / "pytest-shard-2-process-summary.json"
    data = json.loads(summary.read_text())
    data["junit_sha256"] = hashlib.sha256(xml.read_bytes()).hexdigest()
    summary.write_text(json.dumps(data))
    assert run() == [True, False]
    assert ET.parse(xml).find(".//failure") is None
    repaired = json.loads(merged.read_text())

    # Both workers pass test_a when the second sees the reverse collection
    # order. Keep the last good timings even though the total still equals two.
    second.unlink()
    monkeypatch.setenv("REVERSE_CASES", "1")
    assert run(expected=1) == [True, False]
    assert "partition" in capsys.readouterr().err
    assert json.loads((out / "receipt-pytest.json").read_text())["status"] == "failed"
    wave = json.loads((out / "pytest-shards-process-summary.json").read_text())
    assert wave["summary"]["passed_count"] == 2 and not wave["passed"]
    assert json.loads(merged.read_text()) == repaired
    monkeypatch.delenv("REVERSE_CASES")

    # Missing timing evidence requires remeasurement. A failed wave must not
    # replace the last complete scheduling input with a partial one.
    second.unlink()
    (repo / ".test_durations").write_text("{}")
    assert run(expected=1) == [True, False]
    assert json.loads(merged.read_text()) == repaired
    assert json.loads((out / "receipt-pytest.json").read_text())["status"] == "failed"


def test_remove_tree_tolerant_reclaims_readonly_and_skips_links(tmp_path: Path) -> None:
    runner = runpy.run_path(str(REPO_ROOT / "scripts" / "qualify_release_commit.py"))
    remove_tree = runner["_remove_tree_tolerant"]

    outside_dir = tmp_path / "outside-dir"
    outside_dir.mkdir()
    outside_file = outside_dir / "keep.txt"
    outside_file.write_text("keep\n", encoding="utf-8")
    hard_source = tmp_path / "hard-source.txt"
    hard_source.write_text("hard\n", encoding="utf-8")

    tree = tmp_path / "tree"
    readonly_sub = tree / "ro-sub"
    readonly_sub.mkdir(parents=True)
    readonly_file = readonly_sub / "ro.txt"
    readonly_file.write_text("ro\n", encoding="utf-8")
    (tree / "dir-link").symlink_to(outside_dir)
    (tree / "file-link").symlink_to(outside_file)
    os.link(hard_source, tree / "hard-link.txt")

    os.chmod(outside_file, 0o444)
    os.chmod(outside_dir, 0o555)
    os.chmod(hard_source, 0o444)
    os.chmod(readonly_file, 0o444)
    os.chmod(readonly_sub, 0o555)
    try:
        remove_tree(tree)
        assert not tree.exists()
        assert (outside_dir.stat().st_mode & 0o777) == 0o555
        assert (outside_file.stat().st_mode & 0o777) == 0o444
        assert (hard_source.stat().st_mode & 0o777) == 0o444

        top_link = tmp_path / "top-link"
        top_link.symlink_to(outside_dir)
        remove_tree(top_link)
        assert not top_link.is_symlink()
        assert outside_dir.exists()
    finally:
        os.chmod(outside_dir, 0o755)
        os.chmod(outside_file, 0o644)
        os.chmod(hard_source, 0o644)


def test_isolated_shards_seed_only_verified_vocabulary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from loopx.control_plane.turn_driver import tiktoken_bundled_cache as tokenizer
    from scripts.qualify_release_commit import _isolated_env

    monkeypatch.delenv("TIKTOKEN_CACHE_DIR", raising=False)
    monkeypatch.delenv("DATA_GYM_CACHE_DIR", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    data = b"synthetic vocabulary"
    name = tokenizer.DEFAULT_TOKENIZER_ENCODING
    monkeypatch.setitem(tokenizer._TIKTOKEN_ENCODING_CACHE_SPECS, name, ("fixture", hashlib.sha256(data).hexdigest()))
    source = tmp_path / ".cache" / "tiktoken"
    source.mkdir(parents=True)
    vocab = source / tokenizer.tiktoken_cache_filename(name)
    (source / "unrelated").write_bytes(b"private")

    def shard(label: str) -> Path:
        env = _isolated_env(tmp_path / label, repo_root=REPO_ROOT, tool_path=os.environ["PATH"])
        return Path(env["TMPDIR"]) / "data-gym-cache"

    vocab.write_bytes(b"wrong")
    assert not shard("corrupt").exists()
    vocab.write_bytes(data)
    cache = shard("valid")
    vocab.unlink()
    assert list(cache.iterdir()) == [cache / vocab.name]
    assert (cache / vocab.name).read_bytes() == data
    vocab.write_bytes(data)
    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", "")
    assert not shard("disabled").exists()


def test_only_preflight_requires_preflight_since_and_isolated_node_compile_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runner = runpy.run_path(str(REPO_ROOT / "scripts" / "qualify_release_commit.py"))
    main = runner["main"]
    isolated_env = runner["_isolated_env"]

    with pytest.raises(SystemExit) as exc:
        main(["--output-dir", str(tmp_path / "out"), "--only-preflight"])
    assert exc.value.code == 2
    assert "--only-preflight requires --preflight-since" in capsys.readouterr().err

    monkeypatch.setenv("PYTEST_PLUGINS", "local_selection_plugin")
    monkeypatch.delenv("NODE_DISABLE_COMPILE_CACHE", raising=False)
    monkeypatch.delenv("NODE_V8_COVERAGE", raising=False)
    monkeypatch.delenv("NODE_COMPILE_CACHE", raising=False)
    enabled_root = tmp_path / "env-enabled"
    enabled_env = isolated_env(enabled_root, repo_root=REPO_ROOT, tool_path=os.environ["PATH"])
    assert enabled_env.get("PYTEST_PLUGINS") is None
    cache_dir = enabled_root / "node-compile-cache"
    assert enabled_env["NODE_COMPILE_CACHE"] == str(cache_dir)
    assert cache_dir.is_dir()
    if hasattr(os, "getuid"):
        assert (cache_dir.stat().st_mode & 0o777) == 0o700

    monkeypatch.setenv("NODE_DISABLE_COMPILE_CACHE", "1")
    disabled_root = tmp_path / "env-disabled"
    disabled_env = isolated_env(disabled_root, repo_root=REPO_ROOT, tool_path=os.environ["PATH"])
    assert "NODE_COMPILE_CACHE" not in disabled_env
    assert not (disabled_root / "node-compile-cache").exists()

    monkeypatch.delenv("NODE_DISABLE_COMPILE_CACHE", raising=False)
    monkeypatch.setenv("NODE_V8_COVERAGE", str(tmp_path / "cov"))
    cov_root = tmp_path / "env-cov"
    cov_env = isolated_env(cov_root, repo_root=REPO_ROOT, tool_path=os.environ["PATH"])
    assert "NODE_COMPILE_CACHE" not in cov_env
    assert not (cov_root / "node-compile-cache").exists()


def test_qualify_release_commit_ensure_chat_bundle_flag(tmp_path: Path) -> None:
    repo = _clean_release_repo(tmp_path, {"test_ok.py": "def test_ok(): pass\n"})
    (repo / "scripts").mkdir()
    with (repo / ".gitignore").open("a", encoding="utf-8") as ignore:
        ignore.write("/loopx/web/chat/\n")
    log_path = tmp_path / "chat-bundle-calls.log"
    script = repo / "scripts/chat_bundle.py"
    script.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        f"log_path = Path({str(log_path)!r})\n"
        "with log_path.open('a', encoding='utf-8') as fh:\n"
        "    fh.write(' '.join(sys.argv[1:]) + '\\n')\n"
        "marker = Path('loopx/web/chat/manifest.json')\n"
        "if sys.argv[1:] == ['verify', '--source']:\n"
        "    raise SystemExit(0 if marker.is_file() and marker.read_text() == '{}' else 1)\n"
        "if sys.argv[1:] == ['build', '--install']:\n"
        "    marker.parent.mkdir(parents=True, exist_ok=True)\n"
        "    if not marker.exists(): marker.write_text('{}', encoding='utf-8')\n"
        "    raise SystemExit(0)\n"
        "raise SystemExit(2)\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".gitignore", "scripts/chat_bundle.py")
    _git(repo, "commit", "-m", "Provide the optional builder")
    out = tmp_path / "out"
    receipt = out / "receipt-pytest.json"

    main = runpy.run_path(str(REPO_ROOT / "scripts/qualify_release_commit.py"))["main"]
    args = [
        "--repo-root", str(repo), "--output-dir", str(out),
        "--shards", "1", "--no-pytest-split", "--resume",
    ]

    def qualify(*options: str, calls: list[str], error: str = "") -> None:
        log_path.unlink(missing_ok=True)
        mask = os.umask(0o022)
        try:
            if error:
                with pytest.raises(RuntimeError, match=error):
                    main([*args, *options])
                assert not receipt.exists()
            else:
                assert main([*args, *options]) == 0
        finally:
            os.umask(mask)
        observed = log_path.read_text(encoding="utf-8").splitlines() if log_path.exists() else []
        assert observed == calls

    # A builder alone does not make Chat part of the distribution.
    qualify(calls=[])
    with (repo / "pyproject.toml").open("a", encoding="utf-8") as config:
        config.write('\n[tool.setuptools.package-data]\n"loopx" = ["web/chat/*.json"]\n')
    _git(repo, "commit", "-am", "Ship Chat assets")

    verify = "verify --source"
    qualify("--only-preflight", "--preflight-since", "HEAD", calls=[])
    qualify(calls=[verify], error="--ensure-chat-bundle")
    qualify("--ensure-chat-bundle", calls=[verify, "build --install", verify])
    assert _git(repo, "status", "--porcelain") == ""
    qualify("--ensure-chat-bundle", calls=[verify])
    qualify(calls=[verify])
    assert json.loads(receipt.read_text(encoding="utf-8"))["status"] == "passed"
    summary = json.loads((out / "pytest-shards-process-summary.json").read_text(encoding="utf-8"))
    assert [shard["resumed"] for shard in summary["shards"]] == [True]

    # Ignored assets can change independently of the exact same passing shard.
    (repo / "loopx/web/chat/manifest.json").write_text("stale", encoding="utf-8")
    qualify(calls=[verify], error="--ensure-chat-bundle")
    # A successful build exit cannot substitute for a valid artifact.
    qualify("--ensure-chat-bundle", calls=[verify, "build --install", verify], error="failed after build")
    _git(repo, "rm", "scripts/chat_bundle.py")
    _git(repo, "commit", "-m", "Remove verifier without removing packaged assets")
    qualify(calls=[], error="chat bundle script not found")


def test_qualify_release_commit_prefers_short_posix_tmp_base_over_long_default(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = runpy.run_path(str(REPO_ROOT / "scripts" / "qualify_release_commit.py"))
    shard_temp_base = runner["_shard_temp_base_dir"]
    globals_ = shard_temp_base.__globals__

    short_dir = tmp_path / "short-tmp"
    short_dir.mkdir()
    long_macos_tmpdir = "/var/folders/aa/synthetic_macos_temp_root_example/T"

    # Default macOS /var/folders TMPDIR (>32 chars) shortens to short_base when writable.
    assert (
        shard_temp_base(
            os_name="posix",
            env={"TMPDIR": long_macos_tmpdir},
            default_tempdir=long_macos_tmpdir,
            short_base=short_dir,
        )
        == str(short_dir)
    )

    # Unset TMPDIR with long gettempdir() also shortens to short_base.
    assert (
        shard_temp_base(
            os_name="posix",
            env={},
            default_tempdir=long_macos_tmpdir,
            short_base=short_dir,
        )
        == str(short_dir)
    )

    # Explicit short TMPDIR is preserved (returns None so tempfile.mkdtemp uses it).
    assert (
        shard_temp_base(
            os_name="posix",
            env={"TMPDIR": "/tmp"},
            default_tempdir=long_macos_tmpdir,
            short_base=short_dir,
        )
        is None
    )

    # Short default temp dir needs no override.
    assert (
        shard_temp_base(
            os_name="posix",
            env={},
            default_tempdir="/tmp",
            short_base=short_dir,
        )
        is None
    )

    # Missing short_base falls back to default (returns None).
    assert (
        shard_temp_base(
            os_name="posix",
            env={},
            default_tempdir=long_macos_tmpdir,
            short_base=tmp_path / "missing-tmp",
        )
        is None
    )

    # Unwritable short_base falls back to default (returns None).
    monkeypatch.setattr(globals_["os"], "access", lambda _path, _mode: False)
    assert (
        shard_temp_base(
            os_name="posix",
            env={},
            default_tempdir=long_macos_tmpdir,
            short_base=short_dir,
        )
        is None
    )
    monkeypatch.undo()

    # Non-POSIX returns None.
    assert (
        shard_temp_base(
            os_name="nt",
            env={},
            default_tempdir=long_macos_tmpdir,
            short_base=short_dir,
        )
        is None
    )

    # On real POSIX hosts with writable /tmp, the default short_base resolves to "/tmp".
    if os.name == "posix" and Path("/tmp").is_dir() and os.access("/tmp", os.W_OK | os.X_OK):
        assert (
            shard_temp_base(
                os_name="posix",
                env={"TMPDIR": long_macos_tmpdir},
                default_tempdir=long_macos_tmpdir,
            )
            == "/tmp"
        )


def test_command_with_default_sigint_restores_child_signal_only_under_posix_sig_ign(
    tmp_path: Path,
) -> None:
    import signal
    from scripts import qualify_release_commit as runner

    base_cmd = [sys.executable, "-m", "pytest", "-q"]
    assert runner._command_with_default_sigint(
        base_cmd, sigint_handler=signal.SIG_DFL, os_name="posix"
    ) == base_cmd
    assert runner._command_with_default_sigint(
        base_cmd, sigint_handler=signal.SIG_IGN, os_name="nt"
    ) == base_cmd
    wrapped = runner._command_with_default_sigint(
        base_cmd, sigint_handler=signal.SIG_IGN, os_name="posix"
    )
    assert wrapped[:2] == [sys.executable, "-c"]
    assert "SIG_DFL" in wrapped[2]
    assert wrapped[3:] == ["-m", "pytest", "-q"]

    if os.name != "posix":
        return

    # Real POSIX proof: a parent process running with SIGINT=SIG_IGN (as in a
    # non-interactive background shell) still delivers SIGINT cleanly to nested
    # children launched through _command_with_default_sigint.
    child_probe = tmp_path / "sigint_child_probe.py"
    child_probe.write_text(
        "import os, signal, sys\n"
        "assert signal.getsignal(signal.SIGINT) is not signal.SIG_IGN, 'inherited SIG_IGN'\n"
        "os.kill(os.getpid(), signal.SIGINT)\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    parent_script = (
        "import json, signal, subprocess, sys\n"
        "from scripts import qualify_release_commit as runner\n"
        "signal.signal(signal.SIGINT, signal.SIG_IGN)\n"
        f"raw = subprocess.run([sys.executable, {str(child_probe)!r}], capture_output=True, text=True)\n"
        f"fixed = subprocess.run(runner._command_with_default_sigint([sys.executable, {str(child_probe)!r}]), capture_output=True, text=True)\n"
        "print(json.dumps({'raw_rc': raw.returncode, 'fixed_rc': fixed.returncode}))\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", parent_script],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=True,
    )
    observed = json.loads(completed.stdout.strip().splitlines()[-1])
    assert observed["raw_rc"] != -signal.SIGINT
    assert observed["fixed_rc"] == -signal.SIGINT
