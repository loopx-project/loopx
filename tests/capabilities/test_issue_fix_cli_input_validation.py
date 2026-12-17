from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from loopx.capabilities.issue_fix import cli as issue_fix_cli
from loopx.capabilities.issue_fix import cli_input
from loopx.capabilities.issue_fix import pr_gate_reconcile_cli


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


def _write_minimal_registry(path: Path, runtime_root: Path) -> Path:
    path.write_text(
        json.dumps(
            {
                "schema_version": "loopx_registry_v0",
                "common_runtime_root": str(runtime_root),
                "goals": [],
            }
        ),
        encoding="utf-8",
    )
    return path


def _assert_public_error(
    result: subprocess.CompletedProcess[bytes],
    *,
    forbidden: tuple[str, ...] = (),
) -> dict[str, object]:
    stdout = result.stdout.decode("utf-8", errors="replace")
    stderr = result.stderr.decode("utf-8", errors="replace")
    assert result.returncode == 1, f"rc={result.returncode} stdout={stdout!r} stderr={stderr!r}"
    assert "Traceback" not in stderr
    assert "Traceback" not in stdout
    payload = json.loads(stdout)
    assert isinstance(payload, dict)
    assert payload["ok"] is False
    assert payload["mode"] == "issue-fix"
    assert isinstance(payload["error"], str) and payload["error"].strip()
    for secret in forbidden:
        assert secret not in stdout
        assert secret not in stderr
    return payload


def test_cli_input_load_json_object_bounds_and_boundaries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ValueError, match="must not be empty"):
        cli_input.load_json_object("")
    with pytest.raises(ValueError, match="must not be empty"):
        cli_input.load_json_object("   ")
    with pytest.raises(ValueError, match="NUL"):
        cli_input.load_json_object("bad\x00path.json")

    # Bounded stdin read.
    monkeypatch.setattr(cli_input, "MAX_JSON_INPUT_BYTES", 32)
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"data": "' + "a" * 64 + '"}'))
    with pytest.raises(ValueError, match="exceeds the 32-byte limit"):
        cli_input.load_json_object("-")

    # Bounded regular file read.
    big_file = tmp_path / "big.json"
    big_file.write_text('{"data": "' + "a" * 64 + '"}', encoding="utf-8")
    with pytest.raises(ValueError, match="exceeds the 32-byte limit"):
        cli_input.load_json_object(str(big_file))

    monkeypatch.setattr(cli_input, "MAX_JSON_INPUT_BYTES", 1_048_576)

    # UTF-8 BOM positive control.
    bom_file = tmp_path / "bom.json"
    bom_file.write_bytes(b'\xef\xbb\xbf{"ok": true}')
    assert cli_input.load_json_object(str(bom_file)) == {"ok": True}

    # Invalid UTF-8 bytes.
    bad_utf8 = tmp_path / "bad-utf8.json"
    bad_utf8.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(ValueError, match="not valid UTF-8"):
        cli_input.load_json_object(str(bad_utf8))

    # Directory & dangling symlink.
    a_dir = tmp_path / "subdir"
    a_dir.mkdir()
    with pytest.raises(ValueError, match="regular file"):
        cli_input.load_json_object(str(a_dir))

    dangling = tmp_path / "dangling.json"
    dangling.symlink_to(tmp_path / "missing-target.json")
    with pytest.raises(ValueError, match="dangling symlink"):
        cli_input.load_json_object(str(dangling))

    # Isolated HOME ~/ and trailing-space directory positive control.
    fake_home = tmp_path / "home"
    spaced_dir = fake_home / "spaced dir "
    spaced_dir.mkdir(parents=True)
    spaced_json = spaced_dir / "payload.json"
    spaced_json.write_text('{"k": 1}', encoding="utf-8")
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))
    assert cli_input.load_json_object("~/spaced dir /payload.json") == {"k": 1}

    if os.name == "posix":
        fifo = tmp_path / "input.fifo"
        os.mkfifo(fifo)
        with pytest.raises(ValueError, match="regular file"):
            cli_input.load_json_object(str(fifo))
        with pytest.raises(ValueError, match="home directory"):
            cli_input.load_json_object("~loopx-missing-user-xyz/input.json")


def test_cli_input_jsonl_boundary_checks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing = tmp_path / "missing.jsonl"
    with pytest.raises(ValueError, match="is missing: missing.jsonl"):
        cli_input.load_jsonl_rows(missing)

    dangling = tmp_path / "dangling.jsonl"
    dangling.symlink_to(tmp_path / "nowhere.jsonl")
    with pytest.raises(ValueError, match="dangling symlink"):
        cli_input.load_jsonl_rows(dangling)

    bad_utf8 = tmp_path / "bad.jsonl"
    bad_utf8.write_bytes(b"\xff\xfe")
    with pytest.raises(ValueError, match="not valid UTF-8"):
        cli_input.load_jsonl_rows(bad_utf8)

    bom_jsonl = tmp_path / "bom.jsonl"
    bom_jsonl.write_bytes(
        b'\xef\xbb\xbf{"observation": {"repo": "o/r", "pr_ref": "pull_1"}}\n'
    )
    rows = cli_input.load_jsonl_rows(bom_jsonl)
    assert len(rows) == 1
    row = cli_input.load_jsonl_row(bom_jsonl, repo="o/r", ref_field="pr_ref", ref_value="pull_1")
    assert row["observation"]["repo"] == "o/r"

    monkeypatch.setattr(cli_input, "MAX_JSONL_INPUT_BYTES", 16)
    with pytest.raises(ValueError, match="exceeds the 16-byte limit"):
        cli_input.load_jsonl_rows(bom_jsonl)
    monkeypatch.setattr(cli_input, "MAX_JSONL_INPUT_BYTES", 16 * 1024 * 1024)

    if os.name == "posix":
        fifo = tmp_path / "rows.fifo"
        os.mkfifo(fifo)
        with pytest.raises(ValueError, match="regular file"):
            cli_input.load_jsonl_rows(fifo)


@pytest.mark.parametrize("module", ["loopx.cli", "loopx.entrypoint"])
def test_pr_gate_and_review_reconcile_cli_fail_closed_without_path_leaks(
    tmp_path: Path,
    module: str,
) -> None:
    runtime_root = tmp_path / "runtime"
    registry_path = _write_minimal_registry(tmp_path / "registry.json", runtime_root)
    plain_file = tmp_path / "plain.txt"
    plain_file.write_text("x\n", encoding="utf-8")
    dangling = tmp_path / "dangling"
    dangling.symlink_to(tmp_path / "missing-target")

    base = [
        "--registry",
        str(registry_path),
        "--runtime-root",
        str(runtime_root),
        "--format",
        "json",
        "issue-fix",
    ]
    gate_req = [
        *base,
        "pr-gate-reconcile",
        "--url",
        "https://github.com/example/repo/pull/1",
        "--goal-id",
        "goal-1",
        "--todo-id",
        "todo-1",
    ]

    # Mutual exclusion must fire even when --metadata-json is blank (never invoke gh!).
    res = _run_cli(
        [*gate_req, "--fetch-metadata", "--metadata-json", ""],
        cwd=tmp_path,
        module=module,
    )
    payload = _assert_public_error(res, forbidden=(str(tmp_path),))
    assert "cannot be combined" in str(payload["error"]).lower()

    cases = [
        [*gate_req, "--metadata-json", ""],
        [*gate_req, "--metadata-json", "   "],
        [*gate_req, "--metadata-json", str(tmp_path / "missing-meta.json")],
        [*gate_req, "--metadata-json", str(dangling)],
        [*gate_req, "--project", ""],
        [*gate_req, "--project", "   "],
        [*gate_req, "--project", str(tmp_path / "missing-project")],
        [*gate_req, "--project", str(plain_file)],
        [*gate_req, "--project", str(dangling)],
        [*gate_req, "--agent-id", "   "],
        [*gate_req, "--fetch-timeout-seconds", "0"],
        [*gate_req, "--fetch-timeout-seconds", "-5"],
        [*gate_req, "--generated-at", ""],
        [*gate_req, "--generated-at", "   "],
        [
            *base,
            "pr-review-reconcile",
            "--url",
            "https://github.com/example/repo/pull/1",
            "--goal-id",
            "goal-1",
            "--todo-id",
            "todo-1",
            "--agent-id",
            "agent-1",
            "--fetch-metadata",
            "--metadata-json",
            "",
        ],
        [
            *base,
            "pr-review-reconcile-acked",
            "--goal-id",
            "goal-1",
            "--agent-id",
            "agent-1",
            "--project",
            "",
        ],
        [
            *base,
            "pr-review-reconcile-acked",
            "--goal-id",
            "goal-1",
            "--agent-id",
            "agent-1",
            "--fetch-timeout-seconds",
            "0",
        ],
        [
            *base,
            "pr-review-ack",
            "--url",
            "https://github.com/example/repo/pull/1",
            "--goal-id",
            "goal-1",
            "--todo-id",
            "todo-1",
            "--agent-id",
            "agent-1",
            "--project",
            "   ",
        ],
    ]
    for argv in cases:
        out = _run_cli(argv, cwd=tmp_path, module=module)
        _assert_public_error(out, forbidden=(str(tmp_path),))


@pytest.mark.skipif(os.name != "posix", reason="POSIX FIFO and ~user semantics")
def test_pr_gate_reconcile_posix_fifo_and_unknown_tilde_user(tmp_path: Path) -> None:
    runtime_root = tmp_path / "runtime"
    registry_path = _write_minimal_registry(tmp_path / "registry.json", runtime_root)
    fifo = tmp_path / "meta.fifo"
    os.mkfifo(fifo)

    base = [
        "--registry",
        str(registry_path),
        "--runtime-root",
        str(runtime_root),
        "--format",
        "json",
        "issue-fix",
        "pr-gate-reconcile",
        "--url",
        "https://github.com/example/repo/pull/1",
        "--goal-id",
        "goal-1",
        "--todo-id",
        "todo-1",
    ]
    fifo_res = _run_cli([*base, "--metadata-json", str(fifo)], cwd=tmp_path)
    payload = _assert_public_error(fifo_res, forbidden=(str(tmp_path),))
    assert "regular file" in str(payload["error"]).lower()

    for extra in (
        ["--project", "~loopx-missing-user-xyz/proj"],
        ["--metadata-json", "~loopx-missing-user-xyz/meta.json"],
    ):
        res = _run_cli([*base, *extra], cwd=tmp_path)
        payload = _assert_public_error(res)
        assert "home directory" in str(payload["error"]).lower()


def test_markdown_error_and_oserror_sanitization(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime_root = tmp_path / "runtime"
    registry_path = _write_minimal_registry(tmp_path / "registry.json", runtime_root)

    md_res = _run_cli(
        [
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime_root),
            "--format",
            "markdown",
            "issue-fix",
            "pr-gate-reconcile",
            "--url",
            "https://github.com/example/repo/pull/1",
            "--goal-id",
            "goal-1",
            "--todo-id",
            "todo-1",
            "--metadata-json",
            str(tmp_path / "missing.json"),
        ],
        cwd=tmp_path,
    )
    stdout = md_res.stdout.decode("utf-8", errors="replace")
    stderr = md_res.stderr.decode("utf-8", errors="replace")
    assert md_res.returncode == 1
    assert "Traceback" not in stderr
    assert "PR metadata JSON does not exist" in stdout
    assert str(tmp_path) not in stdout

    # Direct OSError sanitization check in handle_issue_fix_command.
    def _boom(*_args: object, **_kwargs: object) -> dict[str, object]:
        raise PermissionError(13, "Permission denied", str(tmp_path / "secret-local-path"))

    monkeypatch.setitem(
        issue_fix_cli._PR_GATE_RECONCILE_COMMANDS,
        "pr-gate-reconcile",
        (_boom, pr_gate_reconcile_cli.render_issue_fix_pr_gate_reconciliation_markdown),
    )
    captured: list[dict[str, object]] = []
    args = type(
        "Args",
        (),
        {
            "issue_fix_command": "pr-gate-reconcile",
            "generated_at": None,
        },
    )()
    rc = issue_fix_cli.handle_issue_fix_command(
        args,
        registry_path=registry_path,
        runtime_root_arg=str(runtime_root),
        output_format=lambda _a: "json",
        print_payload=lambda p, _fmt, _r: captured.append(p),
    )
    assert rc == 1
    assert captured and captured[0]["ok"] is False
    assert str(tmp_path) not in str(captured[0]["error"])
    assert "Permission denied" in str(captured[0]["error"])
