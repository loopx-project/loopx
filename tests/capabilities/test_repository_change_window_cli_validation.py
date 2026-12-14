from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from loopx.capabilities.repository_change_window import (
    list_pending_changes,
    record_pending_change,
    verify_pending_change,
)
from loopx.capabilities.repository_change_window import cli as change_window_cli
from loopx.capabilities.repository_change_window import ledger as change_window_ledger
from loopx.capabilities.repository_change_window.repository import (
    RepositoryChangeWindowError,
)
from loopx.cli import main as cli_main
from loopx.entrypoint import main as entrypoint_main


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _init_repo(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    global_config = tmp_path / "empty-gitconfig"
    if not global_config.exists():
        global_config.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(global_config))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", str(tmp_path / "missing-system-gitconfig"))
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "LoopX Test")
    _git(repo, "config", "user.email", "loopx@example.invalid")
    _git(repo, "remote", "add", "origin", "git@github.com:example/change-window-cli.git")
    (repo / "tracked.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "tracked.txt")
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-m", "base")
    return repo


def _run_cli(
    argv: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
    module: str = "loopx.entrypoint",
    stdin_bytes: bytes | None = None,
) -> subprocess.CompletedProcess[bytes]:
    run_env = os.environ.copy()
    if env:
        run_env.update(env)
    return subprocess.run(
        [sys.executable, "-m", module, *argv],
        cwd=cwd,
        env=run_env,
        input=stdin_bytes,
        capture_output=True,
        check=False,
        timeout=15,
    )


def _assert_structured_error(
    result: subprocess.CompletedProcess[bytes],
    *,
    forbidden_substrings: tuple[str, ...] = (),
) -> dict[str, object]:
    stdout = result.stdout.decode("utf-8", errors="replace")
    stderr = result.stderr.decode("utf-8", errors="replace")
    assert result.returncode == 1, f"expected rc=1, got {result.returncode}; stdout={stdout!r} stderr={stderr!r}"
    assert "Traceback" not in stderr
    assert "Traceback" not in stdout
    payload = json.loads(stdout)
    assert isinstance(payload, dict)
    assert payload["ok"] is False
    assert payload["schema_version"] == "repository_change_window_error_v0"
    assert payload["status"] == "error"
    assert isinstance(payload["error"], str) and payload["error"].strip()
    for secret in forbidden_substrings:
        assert secret not in stdout
        assert secret not in stderr
    return payload


@pytest.mark.parametrize("module", ["loopx.cli", "loopx.entrypoint"])
def test_corrupt_and_invalid_registry_fail_closed_without_traceback(
    tmp_path: Path,
    module: str,
) -> None:
    bad_registry = tmp_path / "corrupt-registry.json"
    bad_registry.write_text("{not valid json", encoding="utf-8")

    corrupt = _run_cli(
        ["--registry", str(bad_registry), "--format", "json", "change-window", "list"],
        cwd=tmp_path,
        module=module,
    )
    payload = _assert_structured_error(corrupt, forbidden_substrings=(str(tmp_path),))
    assert "registry" in str(payload["error"]).lower()

    not_a_dir = tmp_path / "not-a-dir-file"
    not_a_dir.write_text("file\n", encoding="utf-8")
    bad_parent = _run_cli(
        [
            "--registry",
            str(not_a_dir / "registry.json"),
            "--format",
            "json",
            "change-window",
            "list",
        ],
        cwd=tmp_path,
        module=module,
    )
    _assert_structured_error(bad_parent, forbidden_substrings=(str(tmp_path),))

    blank = _run_cli(
        ["--registry", "   ", "--format", "json", "change-window", "list"],
        cwd=tmp_path,
        module=module,
    )
    _assert_structured_error(blank)

    reg_dir = tmp_path / "registry-dir"
    reg_dir.mkdir()
    as_dir = _run_cli(
        ["--registry", str(reg_dir), "--format", "json", "change-window", "list"],
        cwd=tmp_path,
        module=module,
    )
    _assert_structured_error(as_dir, forbidden_substrings=(str(tmp_path),))

    dangling = tmp_path / "dangling-registry.json"
    dangling.symlink_to(tmp_path / "does-not-exist.json")
    as_dangling = _run_cli(
        ["--registry", str(dangling), "--format", "json", "change-window", "list"],
        cwd=tmp_path,
        module=module,
    )
    payload = _assert_structured_error(as_dangling, forbidden_substrings=(str(tmp_path),))
    assert "dangling symlink" in str(payload["error"]).lower()


@pytest.mark.skipif(os.name != "posix", reason="POSIX FIFO and ~user semantics")
def test_posix_fifo_and_unknown_tilde_user_fail_closed_without_blocking(
    tmp_path: Path,
) -> None:
    fifo_registry = tmp_path / "registry.fifo"
    os.mkfifo(fifo_registry)
    fifo_res = _run_cli(
        ["--registry", str(fifo_registry), "--format", "json", "change-window", "list"],
        cwd=tmp_path,
    )
    payload = _assert_structured_error(fifo_res, forbidden_substrings=(str(tmp_path),))
    assert "regular file" in str(payload["error"]).lower()

    bad_common_root_reg = tmp_path / "bad-common-root-registry.json"
    bad_common_root_reg.write_text(
        json.dumps(
            {
                "schema_version": "loopx_registry_v0",
                "common_runtime_root": "~loopx-missing-user-xyz/rt",
                "goals": [],
            }
        ),
        encoding="utf-8",
    )
    for argv in (
        ["--registry", str(tmp_path / "missing-reg.json"), "--runtime-root", "~loopx-missing-user-xyz/rt", "--format", "json", "change-window", "list"],
        ["--runtime-root", str(tmp_path / "rt"), "--format", "json", "change-window", "status", "--repo-path", "~loopx-missing-user-xyz/repo"],
    ):
        res = _run_cli(argv, cwd=tmp_path)
        payload = _assert_structured_error(res)
        assert "home directory" in str(payload["error"]).lower()

    reg_res = _run_cli(
        ["--registry", str(bad_common_root_reg), "--format", "json", "change-window", "list"],
        cwd=tmp_path,
    )
    reg_payload = _assert_structured_error(reg_res, forbidden_substrings=(str(tmp_path),))
    assert "runtime root" in str(reg_payload["error"]).lower()


def test_runtime_root_validation_rejects_blank_file_dangling_and_file_parent(
    tmp_path: Path,
) -> None:
    regular_file = tmp_path / "not-a-dir"
    regular_file.write_text("file\n", encoding="utf-8")
    dangling = tmp_path / "dangling-rt"
    dangling.symlink_to(tmp_path / "missing-rt-target")

    for bad_root in ("", "   ", str(regular_file), str(dangling), str(regular_file / "child")):
        res = _run_cli(
            ["--runtime-root", bad_root, "--format", "json", "change-window", "list"],
            cwd=tmp_path,
        )
        _assert_structured_error(res, forbidden_substrings=(str(tmp_path),))


def test_blank_and_invalid_repo_path_never_fall_back_to_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _init_repo(tmp_path / "repo", tmp_path, monkeypatch)
    runtime_root = tmp_path / "runtime"
    regular_file = tmp_path / "plain.txt"
    regular_file.write_text("hello\n", encoding="utf-8")
    dangling = tmp_path / "dangling-repo"
    dangling.symlink_to(tmp_path / "missing-repo-target")

    for subcommand in ("status", "verify", "install", "uninstall", "record", "reconcile"):
        for bad_repo in ("", "   ", str(tmp_path / "missing-repo"), str(regular_file), str(dangling)):
            res = _run_cli(
                [
                    "--runtime-root",
                    str(runtime_root),
                    "--format",
                    "json",
                    "change-window",
                    subcommand,
                    "--repo-path",
                    bad_repo,
                ],
                cwd=repo,
            )
            _assert_structured_error(res, forbidden_substrings=(str(tmp_path),))


def test_explicit_blank_optional_flags_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _init_repo(tmp_path / "repo", tmp_path, monkeypatch)
    runtime_root = tmp_path / "runtime"
    base = ["--runtime-root", str(runtime_root), "--format", "json", "change-window"]

    cases = [
        [*base, "verify", "--change-id", ""],
        [*base, "verify", "--change-id", "   "],
        [*base, "verify", "--change-id", "change_valid_123456", "--repo-path", ""],
        [*base, "list", "--repository-id", ""],
        [*base, "list", "--repository-id", "   "],
        [*base, "record", "--repo-path", str(repo), "--change-id", ""],
        [*base, "record", "--repo-path", str(repo), "--goal-id", "   "],
        [*base, "record", "--repo-path", str(repo), "--todo-id", ""],
        [*base, "record", "--repo-path", str(repo), "--pr-ref", "   "],
        [*base, "record", "--repo-path", str(repo), "--supersedes", ""],
        [*base, "record", "--repo-path", str(repo), "--write-scope", "   "],
        [*base, "record", "--repo-path", str(repo), "--validation-ref", ""],
        [*base, "resolve", "--change-id", "   ", "--resolution", "merged", "--evidence", "pr/1"],
        [*base, "resolve", "--change-id", "change_valid_123456", "--resolution", "merged", "--evidence", "   "],
        [*base, "resolve", "--change-id", "change_valid_123456", "--resolution", "merged", "--evidence", "pr/1", "--superseded-by", ""],
        [*base, "install", "--repo-path", str(repo), "--timezone", ""],
        [*base, "install", "--repo-path", str(repo), "--blocked-start", "   "],
        [*base, "install", "--repo-path", str(repo), "--blocked-end", ""],
        [*base, "install", "--repo-path", str(repo), "--blocked-weekday", "   "],
    ]
    for argv in cases:
        res = _run_cli(argv, cwd=repo)
        _assert_structured_error(res, forbidden_substrings=(str(tmp_path),))


def test_markdown_error_output_is_structured_and_public_safe(tmp_path: Path) -> None:
    bad_registry = tmp_path / "bad.json"
    bad_registry.write_text("{broken", encoding="utf-8")

    res = _run_cli(
        ["--registry", str(bad_registry), "--format", "markdown", "change-window", "list"],
        cwd=tmp_path,
    )
    stdout = res.stdout.decode("utf-8", errors="replace")
    stderr = res.stderr.decode("utf-8", errors="replace")
    assert res.returncode == 1
    assert "Traceback" not in stderr
    assert "- ok: `false`" in stdout
    assert "- status: `error`" in stdout
    assert "- error:" in stdout
    assert str(tmp_path) not in stdout
    assert str(tmp_path) not in stderr


def test_positive_controls_tilde_symlink_and_trailing_space_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_home = tmp_path / "fake-home"
    fake_home.mkdir()
    repo = _init_repo(fake_home / "my-repo ", tmp_path, monkeypatch)
    linked_repo = fake_home / "repo-link"
    linked_repo.symlink_to(repo)

    env = {"HOME": str(fake_home), "USERPROFILE": str(fake_home)}
    for repo_arg in ("~/my-repo ", "~/repo-link"):
        res = _run_cli(
            [
                "--runtime-root",
                "~/custom-rt",
                "--format",
                "json",
                "change-window",
                "status",
                "--repo-path",
                repo_arg,
            ],
            cwd=tmp_path,
            env=env,
        )
        assert res.returncode == 0, res.stderr.decode("utf-8", errors="replace")
        payload = json.loads(res.stdout.decode("utf-8"))
        assert payload["ok"] is True
        assert payload["status"] == "provider_not_installed"


def test_hook_stdin_exceeding_bound_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = _init_repo(tmp_path / "repo", tmp_path, monkeypatch)
    monkeypatch.setattr(change_window_cli, "MAX_HOOK_STDIN_BYTES", 32)

    class _FakeStdin:
        def __init__(self, data: bytes) -> None:
            self.buffer = self
            self._data = data

        def read(self, size: int = -1) -> bytes:
            if size < 0:
                return self._data
            return self._data[:size]

    monkeypatch.setattr(sys, "stdin", _FakeStdin(b"x" * 64))
    rc = cli_main(
        [
            "--runtime-root",
            str(tmp_path / "runtime"),
            "--format",
            "json",
            "change-window",
            "hook",
            "--repo-path",
            str(repo),
            "--event",
            "reference-transaction",
            "prepared",
        ]
    )
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert "exceeds maximum size" in payload["error"]


def test_ledger_and_locator_boundary_checks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _init_repo(tmp_path / "repo", tmp_path, monkeypatch)
    runtime_root = tmp_path / "runtime"
    ledger_dir = runtime_root / "repository-change-window"
    ledger_dir.mkdir(parents=True)
    events_path = ledger_dir / "pending-change-events.jsonl"
    locators_path = ledger_dir / "pending-change-locators.json"

    # Dangling symlink ledger must fail closed rather than look empty.
    events_path.symlink_to(tmp_path / "missing-events.jsonl")
    with pytest.raises(RepositoryChangeWindowError, match="dangling symlink"):
        list_pending_changes(runtime_root=runtime_root)
    events_path.unlink()

    # Non-UTF-8 ledger fails cleanly.
    events_path.write_bytes(b"\xff\xfe\x00bad")
    with pytest.raises(RepositoryChangeWindowError, match="not valid UTF-8"):
        list_pending_changes(runtime_root=runtime_root)
    events_path.unlink()

    # Oversized ledger fails closed.
    events_path.write_text("{" + " " * 64 + "}\n", encoding="utf-8")
    monkeypatch.setattr(change_window_ledger, "MAX_LEDGER_FILE_BYTES", 16)
    with pytest.raises(RepositoryChangeWindowError, match="exceeds maximum size"):
        list_pending_changes(runtime_root=runtime_root)
    monkeypatch.setattr(change_window_ledger, "MAX_LEDGER_FILE_BYTES", 16 * 1024 * 1024)
    events_path.unlink()

    # Record one valid pending change, then check UTF-8 BOM + dangling/corrupt locator.
    decision = {
        "schema_version": "repository_change_window_decision_v0",
        "allowed": False,
        "reason": "inside_blocked_window",
        "observed_at": "2026-08-18T04:00:00Z",
        "next_eligible_at": "2026-08-18T13:00:00Z",
    }
    recorded = record_pending_change(
        runtime_root=runtime_root,
        repo_path=repo,
        decision=decision,
        source="boundary_test",
        change_id="change_boundary_01",
        execute=True,
    )
    assert recorded["ok"] is True

    # UTF-8 BOM in ledger & locator remains readable (positive control).
    events_path.write_bytes(b"\xef\xbb\xbf" + events_path.read_bytes())
    locators_path.write_bytes(b"\xef\xbb\xbf" + locators_path.read_bytes())
    assert list_pending_changes(runtime_root=runtime_root)["count"] == 1
    assert verify_pending_change(runtime_root=runtime_root, change_id="change_boundary_01")["ok"] is True

    # Dangling symlink locator fails closed on verify.
    locators_path.unlink()
    locators_path.symlink_to(tmp_path / "missing-locators.json")
    with pytest.raises(RepositoryChangeWindowError, match="dangling symlink"):
        verify_pending_change(runtime_root=runtime_root, change_id="change_boundary_01")
    locators_path.unlink()

    # Non-UTF-8 locator fails cleanly.
    locators_path.write_bytes(b"\xff\xfe")
    with pytest.raises(RepositoryChangeWindowError, match="not valid UTF-8"):
        verify_pending_change(runtime_root=runtime_root, change_id="change_boundary_01")
    locators_path.unlink()

    # POSIX FIFO ledger/locator fails closed without blocking.
    if os.name == "posix":
        os.mkfifo(locators_path)
        with pytest.raises(RepositoryChangeWindowError, match="regular file"):
            verify_pending_change(runtime_root=runtime_root, change_id="change_boundary_01")
        locators_path.unlink()

        events_path.unlink()
        os.mkfifo(events_path)
        with pytest.raises(RepositoryChangeWindowError, match="regular file"):
            list_pending_changes(runtime_root=runtime_root)
        events_path.unlink()

        with pytest.raises(RepositoryChangeWindowError, match="home directory"):
            list_pending_changes(runtime_root=Path("~loopx-missing-user-xyz/rt"))


def test_entrypoint_nul_byte_flag_fails_closed(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = entrypoint_main(
        [
            "--runtime-root",
            str(tmp_path / "rt"),
            "--format",
            "json",
            "change-window",
            "verify",
            "--change-id",
            "change_bad\x00id",
        ]
    )
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert "NUL" in payload["error"]
