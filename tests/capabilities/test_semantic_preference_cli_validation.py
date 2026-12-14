from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from loopx.capabilities.semantic_preference import contract as sp_contract

REPO_ROOT = Path(__file__).resolve().parents[2]


def _isolated_env(home: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env.pop("HOMEDRIVE", None)
    env.pop("HOMEPATH", None)
    env["PYTHONPATH"] = str(REPO_ROOT)
    return env


def _run_module(
    module: str,
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
    timeout: float = 15.0,
) -> subprocess.CompletedProcess[str]:
    run_env = dict(os.environ) if env is None else dict(env)
    run_env.setdefault("PYTHONPATH", str(REPO_ROOT))
    return subprocess.run(
        [sys.executable, "-m", module, *args],
        cwd=str(cwd),
        env=run_env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _write_disabled_config(path: Path) -> Path:
    path.write_text(
        json.dumps(
            {
                "schema_version": sp_contract.CONFIG_SCHEMA,
                "enabled": False,
            }
        ),
        encoding="utf-8",
    )
    return path


def _write_agent_registry(
    tmp_path: Path,
    *,
    goal_repo: str | None = None,
    state_file: str = "ACTIVE_GOAL_STATE.md",
) -> tuple[Path, Path, Path]:
    project = tmp_path / "project"
    project.mkdir(parents=True, exist_ok=True)
    (project / "ACTIVE_GOAL_STATE.md").write_text("# Active Goal State\n", encoding="utf-8")
    runtime = tmp_path / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "schema_version": "loopx_registry_v0",
                "common_runtime_root": str(runtime),
                "goals": [
                    {
                        "id": "goal-sp-1",
                        "repo": str(project) if goal_repo is None else goal_repo,
                        "state_file": state_file,
                        "coordination": {"registered_agents": ["agent-sp-1"]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return project, runtime, registry


@pytest.mark.parametrize("module", ["loopx.cli", "loopx.entrypoint"])
def test_doctor_and_recall_reject_blank_config_project_and_runtime_root(
    tmp_path: Path, module: str
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    config = _write_disabled_config(tmp_path / "disabled.json")

    cases = [
        (["--format", "json", "semantic-preference", "doctor", "--project", str(project), "--config", ""], "config must be a non-empty path"),
        (["--format", "json", "semantic-preference", "doctor", "--project", "   ", "--config", str(config)], "project must be a non-empty path"),
        (["--format", "json", "--runtime-root", "   ", "semantic-preference", "doctor", "--project", str(project), "--config", str(config)], "runtime_root must be a non-empty path"),
        (["--format", "json", "--runtime-root", "", "semantic-preference", "recall", "--project", str(project), "--config", str(config), "--surface", "pr_review.reply"], "runtime_root must be a non-empty path"),
    ]
    for argv, expected in cases:
        completed = _run_module(module, argv, cwd=tmp_path)
        assert completed.returncode == 2, completed.stderr or completed.stdout
        assert "Traceback" not in completed.stderr
        payload = json.loads(completed.stdout)
        assert payload["ok"] is False
        assert payload["schema_version"] == "semantic_preference_error_v0"
        assert payload["status"] == "invalid_request"
        assert expected in payload["error"]


def test_config_rejects_non_regular_files_bad_utf8_oversized_and_preserves_spaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "project dir "
    project.mkdir()
    spaced_config = tmp_path / "config file .json"
    _write_disabled_config(spaced_config)

    # Meaningful trailing spaces in project and config paths are preserved.
    ok_payload = sp_contract.provider_doctor(spaced_config, project=project)
    assert ok_payload["ok"] is True
    assert ok_payload["status"] == "disabled"

    # UTF-8 BOM config decodes cleanly.
    bom_config = tmp_path / "bom.json"
    bom_config.write_bytes(
        b"\xef\xbb\xbf"
        + json.dumps({"schema_version": sp_contract.CONFIG_SCHEMA, "enabled": False}).encode("utf-8")
    )
    assert sp_contract.provider_doctor(bom_config, project=project)["status"] == "disabled"

    # Non-directory project fails closed.
    regular_file = tmp_path / "not_a_dir"
    regular_file.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="project directory does not exist"):
        sp_contract.provider_doctor(spaced_config, project=regular_file)

    # Directory config fails closed without reading.
    with pytest.raises(ValueError, match="config must be a readable regular file"):
        sp_contract.provider_doctor(tmp_path, project=project)

    # Invalid UTF-8 does not leak raw codec errors.
    bad_utf8 = tmp_path / "bad-utf8.json"
    bad_utf8.write_bytes(b"\xff\xfe{}")
    with pytest.raises(ValueError, match="config must be a readable JSON object"):
        sp_contract.provider_doctor(bad_utf8, project=project)

    # Oversized config fails closed.
    monkeypatch.setattr(sp_contract, "MAX_CONFIG_BYTES", 32)
    with pytest.raises(ValueError, match="config exceeds maximum size"):
        sp_contract.provider_doctor(spaced_config, project=project)


@pytest.mark.skipif(os.name == "nt", reason="POSIX FIFO and symlink checks")
def test_config_rejects_posix_fifo_and_broken_symlink_without_hanging(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    fifo = tmp_path / "config.fifo"
    os.mkfifo(fifo)
    broken = tmp_path / "broken.json"
    broken.symlink_to(tmp_path / "missing.json")

    fifo_res = _run_module(
        "loopx.cli",
        ["--format", "json", "semantic-preference", "doctor", "--project", str(project), "--config", str(fifo)],
        cwd=tmp_path,
        timeout=5.0,
    )
    assert fifo_res.returncode == 2, fifo_res.stderr or fifo_res.stdout
    assert "regular file" in json.loads(fifo_res.stdout)["error"]

    broken_res = _run_module(
        "loopx.cli",
        ["--format", "json", "semantic-preference", "doctor", "--project", str(project), "--config", str(broken)],
        cwd=tmp_path,
    )
    assert broken_res.returncode == 2, broken_res.stderr or broken_res.stdout
    assert "readable JSON object" in json.loads(broken_res.stdout)["error"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink inside git repository")
def test_tracked_symlink_inside_git_project_is_rejected(tmp_path: Path) -> None:
    project = tmp_path / "repo"
    project.mkdir()
    subprocess.run(["git", "-C", str(project), "init", "-q"], check=True)
    external = _write_disabled_config(tmp_path / "external.json")
    link = project / "hook.json"
    link.symlink_to(external)
    subprocess.run(["git", "-C", str(project), "add", "hook.json"], check=True)

    with pytest.raises(ValueError, match="config inside the project must be ignored and untracked"):
        sp_contract.provider_doctor(link, project=project)


def test_tilde_home_expansion_uses_isolated_home(tmp_path: Path) -> None:
    home = tmp_path / "isolated-home"
    project = home / "proj"
    project.mkdir(parents=True)
    _write_disabled_config(home / "hook.json")

    completed = _run_module(
        "loopx.cli",
        [
            "--format",
            "json",
            "semantic-preference",
            "doctor",
            "--project",
            "~/proj",
            "--config",
            "~/hook.json",
        ],
        cwd=tmp_path,
        env=_isolated_env(home),
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
    payload = json.loads(completed.stdout)
    assert payload["ok"] is True
    assert payload["status"] == "disabled"


@pytest.mark.skipif(os.name == "nt", reason="POSIX ~user expansion")
def test_unresolvable_tilde_user_fails_closed_without_traceback(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    disabled = _write_disabled_config(tmp_path / "disabled.json")
    tilde_argv = tmp_path / "tilde-argv.json"
    tilde_argv.write_text(
        json.dumps(
            {
                "schema_version": sp_contract.CONFIG_SCHEMA,
                "enabled": True,
                "provider": {"id": "custom_bin", "argv": ["~unknown_loopx_user_xyz/bin/p"]},
            }
        ),
        encoding="utf-8",
    )
    tilde_ext = tmp_path / "tilde-ext.json"
    tilde_ext.write_text(
        json.dumps(
            {
                "schema_version": sp_contract.CONFIG_SCHEMA,
                "enabled": True,
                "provider": {
                    "id": "custom_ext",
                    "extension_id": "ext-demo",
                    "extension_state_file": "~unknown_loopx_user_xyz/ext.json",
                },
            }
        ),
        encoding="utf-8",
    )
    _, _, bad_repo_registry = _write_agent_registry(
        tmp_path / "agent-case",
        goal_repo="~unknown_loopx_user_xyz/repo",
    )

    cases = [
        ["--format", "json", "semantic-preference", "doctor", "--project", str(project), "--config", "~unknown_loopx_user_xyz/hook.json"],
        ["--format", "json", "semantic-preference", "doctor", "--project", "~unknown_loopx_user_xyz/proj", "--config", str(disabled)],
        ["--registry", str(bad_repo_registry), "--runtime-root", "~unknown_loopx_user_xyz/rt", "--format", "json", "semantic-preference", "doctor", "--project", str(project), "--config", str(disabled)],
        ["--format", "json", "semantic-preference", "doctor", "--project", str(project), "--config", str(tilde_argv)],
        ["--format", "json", "semantic-preference", "doctor", "--project", str(project), "--config", str(tilde_ext)],
        ["--registry", str(bad_repo_registry), "--format", "json", "semantic-preference", "agent", "read", "--goal-id", "goal-sp-1", "--agent-id", "agent-sp-1"],
    ]
    for argv in cases:
        completed = _run_module("loopx.cli", argv, cwd=tmp_path)
        assert completed.returncode == 2, f"{argv} -> {completed.stderr or completed.stdout}"
        assert "Traceback" not in completed.stderr
        payload = json.loads(completed.stdout)
        assert payload["ok"] is False
        assert payload["schema_version"] == "semantic_preference_error_v0"
        assert "home directory could not be expanded" in payload["error"]

    with pytest.raises(ValueError, match="home directory could not be expanded"):
        sp_contract.provider_doctor(
            tilde_ext,
            project=project,
            runtime_root="~unknown_loopx_user_xyz/rt",
        )


def test_recall_and_doctor_reject_invalid_context_bool_numbers_and_bad_argv(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    disabled = _write_disabled_config(tmp_path / "disabled.json")

    # Invalid --context must fail closed even when hook config is disabled.
    with pytest.raises(ValueError, match="lower-snake key=value"):
        sp_contract.recall(
            disabled,
            project=project,
            surface="pr_review.reply",
            context=["BAD_NO_EQUALS"],
        )
    with pytest.raises(ValueError, match="invalid NUL byte"):
        sp_contract.recall(
            disabled,
            project=project,
            surface="pr_review.reply",
            context=["repo=a\x00b"],
        )

    # Booleans and floats must not be coerced to int for limit / timeout_seconds.
    for bad_limit in (True, False, 3.5):
        cfg = tmp_path / f"limit-{type(bad_limit).__name__}-{bad_limit}.json"
        cfg.write_text(
            json.dumps(
                {
                    "schema_version": sp_contract.CONFIG_SCHEMA,
                    "enabled": True,
                    "provider": {"argv": [sys.executable, "-c", "pass"]},
                    "surfaces": {"pr_review.reply": {"query": "q", "limit": bad_limit}},
                }
            ),
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="surface limit must be an integer"):
            sp_contract.recall(cfg, project=project, surface="pr_review.reply")

    for bad_timeout in (True, False, 10.5):
        cfg = tmp_path / f"timeout-{type(bad_timeout).__name__}-{bad_timeout}.json"
        cfg.write_text(
            json.dumps(
                {
                    "schema_version": sp_contract.CONFIG_SCHEMA,
                    "enabled": True,
                    "provider": {"argv": [sys.executable, "-c", "pass"], "timeout_seconds": bad_timeout},
                    "surfaces": {"pr_review.reply": {"query": "q"}},
                }
            ),
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="provider timeout_seconds must be an integer"):
            sp_contract.recall(cfg, project=project, surface="pr_review.reply")

    # Blank executable or oversized probe_argv fails closed.
    bad_probe = tmp_path / "bad-probe.json"
    bad_probe.write_text(
        json.dumps(
            {
                "schema_version": sp_contract.CONFIG_SCHEMA,
                "enabled": True,
                "provider": {"argv": [sys.executable], "probe_argv": ["   "]},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="provider probe_argv executable must be non-empty"):
        sp_contract.provider_doctor(bad_probe, project=project)


def test_receipt_and_maintenance_receipt_fail_closed_on_empty_and_blank_refs(
    tmp_path: Path,
) -> None:
    # Omitted optional refs remain None.
    assert (
        sp_contract.application_receipt(
            surface="pr_review.reply", application_id="app-1", outcome="applied"
        )["artifact_ref"]
        is None
    )
    assert (
        sp_contract.maintenance_receipt(
            trigger="explicit_feedback", outcome="verified", corpus_ids=["corpus_one"]
        )["evidence_ref"]
        is None
    )

    # Explicit empty or blank optional refs fail closed.
    for empty_val in ("", "   "):
        with pytest.raises(ValueError, match="artifact_ref"):
            sp_contract.application_receipt(
                surface="pr_review.reply",
                application_id="app-1",
                outcome="applied",
                artifact_ref=empty_val,
            )
        with pytest.raises(ValueError, match="preference_refs must contain non-empty items"):
            sp_contract.application_receipt(
                surface="pr_review.reply",
                application_id="app-1",
                outcome="applied",
                preference_refs=[empty_val],
            )
        with pytest.raises(ValueError, match="evidence_ref"):
            sp_contract.maintenance_receipt(
                trigger="explicit_feedback",
                outcome="verified",
                corpus_ids=["corpus_one"],
                evidence_ref=empty_val,
            )
        with pytest.raises(ValueError, match="scope_refs must contain compact public-safe tokens"):
            sp_contract.maintenance_receipt(
                trigger="explicit_feedback",
                outcome="verified",
                corpus_ids=["corpus_one"],
                scope_refs=[empty_val],
            )

    # CLI parity for explicit empty --artifact-ref and --evidence-ref.
    for argv in (
        ["--format", "json", "semantic-preference", "receipt", "--surface", "pr_review.reply", "--application-id", "app-1", "--outcome", "applied", "--artifact-ref", ""],
        ["--format", "json", "semantic-preference", "maintenance-receipt", "--trigger", "explicit_feedback", "--outcome", "verified", "--corpus-id", "corpus_one", "--evidence-ref", ""],
    ):
        completed = _run_module("loopx.entrypoint", argv, cwd=tmp_path)
        assert completed.returncode == 2, completed.stderr or completed.stdout
        assert json.loads(completed.stdout)["ok"] is False


def test_agent_cli_rejects_blank_identifiers_and_mismatched_action_flags(
    tmp_path: Path,
) -> None:
    _, runtime, registry = _write_agent_registry(tmp_path)
    base = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json", "semantic-preference", "agent"]

    cases = [
        (["read", "--goal-id", "   ", "--agent-id", "agent-sp-1"], "goal_id must be a non-empty string"),
        (["read", "--goal-id", "goal-sp-1", "--agent-id", "   "], "agent_id must be a non-empty string"),
        (["read", "--goal-id", "goal-sp-1", "--agent-id", "agent-sp-1", "--execute"], "--execute is not valid for agent read"),
        (["read", "--goal-id", "goal-sp-1", "--agent-id", "agent-sp-1", "--key", "k1"], "--key is not valid for agent read"),
        (["read", "--goal-id", "goal-sp-1", "--agent-id", "agent-sp-1", "--after-cursor", "c1"], "--after-cursor is not valid for agent read"),
        (["history", "--goal-id", "goal-sp-1", "--agent-id", "agent-sp-1", "--execute"], "--execute is not valid for agent history"),
        (["history", "--goal-id", "goal-sp-1", "--agent-id", "agent-sp-1", "--key", "k1"], "--key is not valid for agent history"),
        (["history", "--goal-id", "goal-sp-1", "--agent-id", "agent-sp-1", "--after-cursor", "   "], "--after-cursor must be a non-empty string"),
        (["remember", "--goal-id", "goal-sp-1", "--agent-id", "agent-sp-1", "--after-cursor", "c1", "--expected-revision", "none"], "--after-cursor is not valid for agent remember"),
        (["remember", "--goal-id", "goal-sp-1", "--agent-id", "agent-sp-1", "--expected-revision", "   "], "--expected-revision must be a non-empty string"),
        (["retire", "--goal-id", "goal-sp-1", "--agent-id", "agent-sp-1", "--statement", "x", "--expected-revision", "none"], "--statement is not valid for agent retire"),
        (["retire", "--goal-id", "goal-sp-1", "--agent-id", "agent-sp-1", "--expires-at", "2027-01-01T00:00:00Z", "--expected-revision", "none"], "--expires-at is not valid for agent retire"),
        (["retire", "--goal-id", "goal-sp-1", "--agent-id", "agent-sp-1", "--after-cursor", "c1", "--expected-revision", "none"], "--after-cursor is not valid for agent retire"),
    ]
    for extra, expected in cases:
        completed = _run_module("loopx.entrypoint", [*base, *extra], cwd=tmp_path)
        assert completed.returncode == 2, f"{extra} -> {completed.stderr or completed.stdout}"
        assert "Traceback" not in completed.stderr
        payload = json.loads(completed.stdout)
        assert payload["ok"] is False
        assert payload["schema_version"] == "semantic_preference_error_v0"
        assert expected in payload["error"]

    # Valid read still succeeds cleanly via entrypoint.
    ok_read = _run_module(
        "loopx.entrypoint",
        [*base, "read", "--goal-id", "goal-sp-1", "--agent-id", "agent-sp-1"],
        cwd=tmp_path,
    )
    assert ok_read.returncode == 0, ok_read.stderr or ok_read.stdout
    assert json.loads(ok_read.stdout)["ok"] is True
