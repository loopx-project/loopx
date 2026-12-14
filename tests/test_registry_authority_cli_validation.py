"""CLI validation and sync-failure accounting tests for registry authority commands."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


def _run_cli(
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    run_env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"LOOPX_REGISTRY", "LOOPX_RUNTIME_ROOT"}
    }
    run_env["LOOPX_USAGE_PING"] = "0"
    if env:
        run_env.update(env)
    return subprocess.run(
        [sys.executable, "-m", "loopx.cli", *args],
        cwd=str(cwd),
        env=run_env,
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )


def _make_project_registry(tmp_path: Path) -> tuple[Path, Path]:
    project = tmp_path / "project"
    (project / ".loopx").mkdir(parents=True)
    registry = project / ".loopx" / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "goals": [
                    {
                        "id": "demo",
                        "repo": str(project),
                        "authority_registry": {},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return project, registry


def _make_doc_registry_yaml(path: Path) -> Path:
    path.write_text(
        "version: 1\n"
        "defaults:\n"
        "  - id: core-spec\n"
        "    path: docs/spec.md\n"
        "    role: architecture\n"
        "topics:\n"
        "  setup:\n"
        "    - core-spec\n",
        encoding="utf-8",
    )
    return path


@pytest.mark.parametrize("blank_value", ["", "   "])
def test_blank_registry_fails_closed_across_all_authority_commands(
    tmp_path: Path, blank_value: str
) -> None:
    doc_yaml = _make_doc_registry_yaml(tmp_path / "DOC_REGISTRY.yaml")
    commands = [
        ["authority-sources", "--goal-id", "demo"],
        [
            "register-authority-source",
            "--goal-id",
            "demo",
            "--source-id",
            "s1",
            "--source-kind",
            "doc",
            "--role",
            "spec",
            "--freshness",
            "current",
            "--dry-run",
        ],
        [
            "update-authority-source",
            "--goal-id",
            "demo",
            "--source-id",
            "s1",
            "--freshness",
            "stale",
            "--dry-run",
        ],
        [
            "import-doc-registry-authority",
            "--goal-id",
            "demo",
            "--source-id",
            "s1",
            "--doc-registry-path",
            str(doc_yaml),
            "--dry-run",
        ],
    ]
    for tail in commands:
        proc = _run_cli(
            ["--format", "json", "--registry", blank_value, *tail],
            cwd=tmp_path,
        )
        assert proc.returncode == 1
        assert "Traceback" not in proc.stderr
        payload = json.loads(proc.stdout)
        assert payload["ok"] is False
        assert "--registry" in payload["error"]


@pytest.mark.parametrize(
    "bad_runtime",
    ["", "   ", "~loopx-missing-account/rt"],
)
def test_blank_or_unknown_tilde_runtime_root_fails_closed_before_write(
    tmp_path: Path, bad_runtime: str
) -> None:
    _, registry = _make_project_registry(tmp_path)
    doc_yaml = _make_doc_registry_yaml(tmp_path / "DOC_REGISTRY.yaml")
    before = registry.read_bytes()

    commands = [
        [
            "register-authority-source",
            "--goal-id",
            "demo",
            "--source-id",
            "s1",
            "--source-kind",
            "doc",
            "--role",
            "spec",
            "--freshness",
            "current",
            "--dry-run",
        ],
        [
            "update-authority-source",
            "--goal-id",
            "demo",
            "--source-id",
            "s1",
            "--freshness",
            "stale",
            "--dry-run",
        ],
        [
            "import-doc-registry-authority",
            "--goal-id",
            "demo",
            "--source-id",
            "s1",
            "--doc-registry-path",
            str(doc_yaml),
            "--dry-run",
        ],
    ]
    for tail in commands:
        proc = _run_cli(
            [
                "--format",
                "json",
                "--registry",
                str(registry),
                "--runtime-root",
                bad_runtime,
                *tail,
            ],
            cwd=tmp_path,
        )
        assert proc.returncode == 1
        assert "Traceback" not in proc.stderr
        payload = json.loads(proc.stdout)
        assert payload["ok"] is False
        assert payload["written"] is False
        assert "--runtime-root" in payload["error"]
        assert registry.read_bytes() == before


def test_broken_symlink_runtime_root_and_dangling_parent_fail_closed(
    tmp_path: Path,
) -> None:
    _, registry = _make_project_registry(tmp_path)
    broken = tmp_path / "broken_rt"
    broken.symlink_to(tmp_path / "missing_rt")
    for bad in (str(broken), str(broken / "nested")):
        proc = _run_cli(
            [
                "--format",
                "json",
                "--registry",
                str(registry),
                "--runtime-root",
                bad,
                "register-authority-source",
                "--goal-id",
                "demo",
                "--source-id",
                "s1",
                "--source-kind",
                "doc",
                "--role",
                "spec",
                "--freshness",
                "current",
                "--dry-run",
            ],
            cwd=tmp_path,
        )
        assert proc.returncode == 1
        payload = json.loads(proc.stdout)
        assert payload["ok"] is False
        assert payload["written"] is False


@pytest.mark.parametrize("bad_goal_id", ["", "   ", "..", "../evil", "nested/goal"])
def test_blank_or_traversal_goal_id_fails_closed(
    tmp_path: Path, bad_goal_id: str
) -> None:
    _, registry = _make_project_registry(tmp_path)
    doc_yaml = _make_doc_registry_yaml(tmp_path / "DOC_REGISTRY.yaml")

    for tail in (
        ["authority-sources", "--goal-id", bad_goal_id],
        [
            "register-authority-source",
            "--goal-id",
            bad_goal_id,
            "--source-id",
            "s1",
            "--source-kind",
            "doc",
            "--role",
            "spec",
            "--freshness",
            "current",
            "--dry-run",
        ],
        [
            "import-doc-registry-authority",
            "--goal-id",
            bad_goal_id,
            "--source-id",
            "s1",
            "--doc-registry-path",
            str(doc_yaml),
            "--dry-run",
        ],
    ):
        proc = _run_cli(
            ["--format", "json", "--registry", str(registry), *tail],
            cwd=tmp_path,
        )
        assert proc.returncode == 1
        assert json.loads(proc.stdout)["ok"] is False


def test_authority_sources_blank_topic_and_import_invalid_options_fail_closed(
    tmp_path: Path,
) -> None:
    _, registry = _make_project_registry(tmp_path)
    doc_yaml = _make_doc_registry_yaml(tmp_path / "DOC_REGISTRY.yaml")
    a_dir = tmp_path / "a_dir"
    a_dir.mkdir()
    broken = tmp_path / "broken.yaml"
    broken.symlink_to(tmp_path / "missing.yaml")

    topic_proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "authority-sources",
            "--goal-id",
            "demo",
            "--topic",
            "   ",
        ],
        cwd=tmp_path,
    )
    assert topic_proc.returncode == 1
    assert "--topic" in json.loads(topic_proc.stdout)["error"]

    for bad_path in ("", "   ", str(a_dir), str(broken), "~loopx-missing-account/d.yaml"):
        imp = _run_cli(
            [
                "--format",
                "json",
                "--registry",
                str(registry),
                "import-doc-registry-authority",
                "--goal-id",
                "demo",
                "--source-id",
                "s1",
                "--doc-registry-path",
                bad_path,
                "--dry-run",
                "--no-global-sync",
            ],
            cwd=tmp_path,
        )
        assert imp.returncode == 1
        payload = json.loads(imp.stdout)
        assert payload["ok"] is False
        assert "--doc-registry-path" in payload["error"]

    neg_topics = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "import-doc-registry-authority",
            "--goal-id",
            "demo",
            "--source-id",
            "s1",
            "--doc-registry-path",
            str(doc_yaml),
            "--max-imported-topics",
            "-1",
            "--dry-run",
            "--no-global-sync",
        ],
        cwd=tmp_path,
    )
    assert neg_topics.returncode == 1
    assert "--max-imported-topics" in json.loads(neg_topics.stdout)["error"]

    blank_opt = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "register-authority-source",
            "--goal-id",
            "demo",
            "--source-id",
            "s1",
            "--source-kind",
            "doc",
            "--role",
            "spec",
            "--freshness",
            "current",
            "--owner-status",
            "   ",
            "--dry-run",
        ],
        cwd=tmp_path,
    )
    assert blank_opt.returncode == 1
    assert "--owner-status" in json.loads(blank_opt.stdout)["error"]


def test_import_sync_exception_reports_written_true_after_local_commit(
    tmp_path: Path,
) -> None:
    _, registry = _make_project_registry(tmp_path)
    doc_yaml = _make_doc_registry_yaml(tmp_path / "DOC_REGISTRY.yaml")
    blocked_runtime = tmp_path / "blocked-runtime"
    blocked_runtime.write_text("not a dir\n", encoding="utf-8")

    proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "--runtime-root",
            str(blocked_runtime),
            "import-doc-registry-authority",
            "--goal-id",
            "demo",
            "--source-id",
            "doc-reg",
            "--doc-registry-path",
            str(doc_yaml),
        ],
        cwd=tmp_path,
    )
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["written"] is True
    saved = json.loads(registry.read_text(encoding="utf-8"))
    assert "doc-reg" in saved["goals"][0]["authority_registry"]["project_materials"]


@pytest.mark.skipif(
    os.name != "posix" or getattr(os, "geteuid", lambda: 0)() == 0,
    reason="requires POSIX directory permissions enforced for a non-root user",
)
def test_register_and_import_surface_structured_global_sync_rejection(
    tmp_path: Path,
) -> None:
    _, registry = _make_project_registry(tmp_path)
    doc_yaml = _make_doc_registry_yaml(tmp_path / "DOC_REGISTRY.yaml")
    runtime = tmp_path / "readonly-rt"
    init = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime),
            "sync-global",
            "--goal-id",
            "demo",
        ],
        cwd=tmp_path,
    )
    assert init.returncode == 0, init.stdout + init.stderr
    runtime.chmod(0o500)
    try:
        reg_proc = _run_cli(
            [
                "--format",
                "json",
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime),
                "register-authority-source",
                "--goal-id",
                "demo",
                "--source-id",
                "guide",
                "--source-kind",
                "doc",
                "--role",
                "spec",
                "--freshness",
                "current",
            ],
            cwd=tmp_path,
        )
        assert reg_proc.returncode == 1
        reg_payload = json.loads(reg_proc.stdout)
        assert reg_payload["ok"] is False
        assert reg_payload["written"] is True
        assert reg_payload["global_sync"]["ok"] is False

        imp_proc = _run_cli(
            [
                "--format",
                "json",
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime),
                "import-doc-registry-authority",
                "--goal-id",
                "demo",
                "--source-id",
                "doc-reg",
                "--doc-registry-path",
                str(doc_yaml),
            ],
            cwd=tmp_path,
        )
        assert imp_proc.returncode == 1
        imp_payload = json.loads(imp_proc.stdout)
        assert imp_payload["ok"] is False
        assert imp_payload["written"] is True
        assert imp_payload["global_sync"]["ok"] is False
    finally:
        runtime.chmod(0o700)


def test_cross_cwd_relative_runtime_root_anchors_to_project_and_tilde_doc_registry_expands(
    tmp_path: Path,
) -> None:
    project, registry = _make_project_registry(tmp_path)
    other_cwd = tmp_path / "other-cwd"
    other_cwd.mkdir()
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    _make_doc_registry_yaml(fake_home / "DOC_REGISTRY.yaml")

    proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "--runtime-root",
            ".loopx-rt",
            "import-doc-registry-authority",
            "--goal-id",
            "demo",
            "--source-id",
            "doc-reg",
            "--doc-registry-path",
            "~/DOC_REGISTRY.yaml",
        ],
        cwd=other_cwd,
        env={"HOME": str(fake_home)},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["written"] is True
    assert (project / ".loopx-rt" / "registry.global.json").is_file()
    assert not (other_cwd / ".loopx-rt").exists()
