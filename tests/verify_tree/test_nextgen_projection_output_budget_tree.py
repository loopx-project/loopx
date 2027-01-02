"""Next-generation rewrite-portable black-box VerifyTree suite for Start-Goal Compact Projection & CLI Output Budget (Wave 16).

Exercises external caller-visible CLI contracts ONLY via subprocess invocations of
`LOOPX_VERIFY_BIN` (defaulting to `[sys.executable, "-m", "loopx.entrypoint"]`),
inspecting public JSON/Markdown stdout envelopes, exit codes, and durable filesystem state.

Covers six high-signal black-box contract nodes:
- VT-PROJ-BUDGET-01: `start-goal` compact projection lifecycle (fresh & connected Goal,
  compact vs `--include-command-pack-detail` cold path, explicit `--capability-route`
  without text-guessed routing, JSON & Markdown envelopes, and zero side effects on
  read-only `start-goal --guided`, `status`, and `todo list` queries).
- VT-PROJ-BUDGET-02: CLI output budget enforcement across JSON and Markdown commands
  (hard ceilings on crowded Goal state, deterministic `--limit` / `--thin` / `--summary`
  omission and truncation metadata, and lossless pointer/readback recovery via
  `quota context-read` matching `--context-delivery off`).
- VT-PROJ-BUDGET-03: Fail-closed negative & boundary cases (invalid/ambiguous slash
  arguments, unknown `--goal-id`, tampered `--capture-sha256` / missing capture file,
  oversized multibyte UTF-8 titles/goal text without crashing, and zero ambient secret
  or credential leakage into stdout/stderr).
- VT-PROJ-BUDGET-04: File vs SQLite storage-authority parity across `start-goal`
  compact projection, `status` / `todo list` budget truncation, and `quota should-run`
  + `quota context-read` lossless readback.
- VT-PROJ-BUDGET-05: File vs SQLite storage-authority parity across next-action basis
  lifecycle (matching `status`/`quota` basis, explicit/recommended retirement after later
  observations, stale basis fail-closed conflict without mutating `runs/index.jsonl`, and
  refreshed basis acceptance) plus read-only `quota status`/`quota plan` projections.
- VT-PROJ-BUDGET-06: Large historical run-log scaling ceiling across File and SQLite:
  multi-megabyte run history keeps black-box `status` and `quota should-run` responses
  strictly bounded, read-only, free of bulk historical echoes, and parity-identical.

Zero internal `loopx.*` imports, zero `tests.*` imports, and zero monkeypatches so the
exact suite can run unchanged against a next-gen rewrite (TypeScript, Rust, or Go).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
import os
import shlex
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any


def _cli_executable() -> list[str]:
    override = os.environ.get("LOOPX_VERIFY_BIN", "").strip()
    if override:
        parts = shlex.split(override)
        if parts:
            return parts
    return [sys.executable, "-m", "loopx.entrypoint"]


def _isolated_env(
    home_dir: Path,
    *,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    env = dict(os.environ)
    env["HOME"] = str(home_dir)
    env["USERPROFILE"] = str(home_dir)
    env["LOOPX_USAGE_PING"] = "0"
    for key in (
        "LOOPX_REGISTRY",
        "LOOPX_RUNTIME_ROOT",
        "CODEX_THREAD_ID",
        "CODEX_ROLLOUT_TRACE_ROOT",
        "ANTIGRAVITY_CONVERSATION_ID",
        "TRAECLI_THREAD_ID",
        "SSH_CONNECTION",
        "SSH_CLIENT",
        "SSH_TTY",
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "GH_ENTERPRISE_TOKEN",
        "GITHUB_ENTERPRISE_TOKEN",
    ):
        env.pop(key, None)
    if extra:
        env.update(extra)
    return env


def _run_cli(
    *args: str,
    cwd: Path,
    home_dir: Path,
    extra_env: dict[str, str] | None = None,
    timeout: int = 30,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*_cli_executable(), *args],
        cwd=cwd,
        env=_isolated_env(home_dir, extra=extra_env),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
    )


def _run_json(
    *args: str,
    cwd: Path,
    home_dir: Path,
    extra_env: dict[str, str] | None = None,
    timeout: int = 30,
) -> tuple[int, dict[str, Any], subprocess.CompletedProcess[str]]:
    proc = _run_cli(
        "--format",
        "json",
        *args,
        cwd=cwd,
        home_dir=home_dir,
        extra_env=extra_env,
        timeout=timeout,
    )
    raw = proc.stdout.strip()
    assert raw, f"expected JSON stdout (rc={proc.returncode}), stderr={proc.stderr!r}"
    payload = json.loads(raw)
    assert isinstance(payload, dict), f"expected JSON object, got {type(payload).__name__}"
    return proc.returncode, payload, proc


def _configure_storage_provider(
    root: Path,
    *,
    project_dir: Path,
    home_dir: Path,
    runtime_root: Path,
    provider: str,
) -> None:
    cfg_file = root / f"goal-storage-{provider}.json"
    cfg_file.write_text(
        json.dumps(
            {
                "schema_version": "loopx_goal_storage_defaults_v1",
                "new_goal_provider": provider,
                "canonical_creation": True,
                "new_goal_handoff_mode": "hard_lease",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    rc_prev, prev, proc_prev = _run_json(
        "--runtime-root",
        str(runtime_root),
        "machine-config",
        "preview",
        "--namespace",
        "goal_storage",
        "--config-json",
        str(cfg_file),
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_prev == 0 and prev.get("ok") is True, (prev, proc_prev.stderr)
    rc_apply, applied, proc_apply = _run_json(
        "--runtime-root",
        str(runtime_root),
        "machine-config",
        "apply",
        "--namespace",
        "goal_storage",
        "--config-json",
        str(cfg_file),
        "--expected-plan-revision",
        str(prev["plan_revision"]),
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_apply == 0 and applied.get("ok") is True, (applied, proc_apply.stderr)


def _bootstrap_goal(
    root: Path,
    *,
    goal_id: str,
    agents: tuple[str, ...] = ("worker-a",),
    provider: str | None = None,
    objective: str = "Verify compact projection and CLI output budget invariants.",
) -> tuple[Path, Path, Path, Path, tuple[str, ...]]:
    home_dir = root / "home"
    home_dir.mkdir(parents=True, exist_ok=True)
    project_dir = root / "project"
    project_dir.mkdir(parents=True, exist_ok=True)
    runtime_root = home_dir / ".loopx"
    registry_path = project_dir / ".loopx" / "registry.json"

    if provider is not None and provider != "sqlite":
        _configure_storage_provider(
            root,
            project_dir=project_dir,
            home_dir=home_dir,
            runtime_root=runtime_root,
            provider=provider,
        )

    rc_boot, boot, proc_boot = _run_json(
        "--runtime-root",
        str(runtime_root),
        "bootstrap",
        "--project",
        str(project_dir),
        "--goal-id",
        goal_id,
        "--objective",
        objective,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_boot == 0, (boot, proc_boot.stderr)
    if provider is not None:
        assert boot["storage_selection"]["provider"] == provider

    base_args = ("--registry", str(registry_path), "--runtime-root", str(runtime_root))
    for agent_id in agents:
        rc_reg, reg, proc_reg = _run_json(
            *base_args,
            "register-agent",
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            "--execute",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_reg == 0 and reg.get("ok") is True, (reg, proc_reg.stderr)

    return project_dir, home_dir, registry_path, runtime_root, base_args


def _add_todo(
    *,
    base_args: tuple[str, ...],
    goal_id: str,
    role: str,
    text: str,
    priority: str = "P1",
    extra_args: tuple[str, ...] = (),
    cwd: Path,
    home_dir: Path,
) -> dict[str, Any]:
    rc, payload, proc = _run_json(
        *base_args,
        "todo",
        "add",
        "--goal-id",
        goal_id,
        "--role",
        role,
        "--text",
        text,
        "--priority",
        priority,
        *extra_args,
        "--execute",
        cwd=cwd,
        home_dir=home_dir,
    )
    assert rc == 0 and payload.get("ok") is True, (payload, proc.stderr)
    return payload


def _snapshot_tree(root: Path) -> dict[str, str]:
    if not root.exists():
        return {}
    snap: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            rel = path.relative_to(root).as_posix()
            snap[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return snap


def _decode_selected_values(content: str) -> dict[str, Any]:
    doc = json.loads(content)
    assert isinstance(doc, dict) and isinstance(doc.get("selections"), list), doc
    return {item["pointer"]: item["value"] for item in doc["selections"]}


def _extract_recovery_capture(navigation: dict[str, Any]) -> tuple[Path, str]:
    recovery = navigation.get("recovery")
    assert isinstance(recovery, dict), navigation
    ref_file = recovery.get("reference_file")
    if isinstance(ref_file, str) and ref_file and Path(ref_file).is_file():
        ref_doc = json.loads(Path(ref_file).read_text(encoding="utf-8"))
        ref = ref_doc.get("source_recovery") if isinstance(ref_doc.get("source_recovery"), dict) else ref_doc
        capture_path = Path(ref["path"])
        capture_sha = str(ref["sha256"])
        return capture_path, capture_sha
    capture_path = Path(recovery["capture_file"])
    capture_sha = str(recovery["capture_sha256"])
    return capture_path, capture_sha


def test_vt_proj_budget_01_start_goal_compact_projection_lifecycle_and_read_only_invariants(
    tmp_path: Path,
) -> None:
    """VT-PROJ-BUDGET-01: start-goal compact projection lifecycle, JSON/Markdown envelopes, and read-only invariants."""
    # 1. Unconnected fresh project returns a read-only guided projection without creating .loopx state.
    fresh_root = tmp_path / "fresh"
    fresh_home = fresh_root / "home"
    fresh_proj = fresh_root / "project"
    fresh_home.mkdir(parents=True)
    fresh_proj.mkdir(parents=True)
    fresh_rt = fresh_home / ".loopx"

    rc_fresh, fresh_payload, proc_fresh = _run_json(
        "--runtime-root",
        str(fresh_rt),
        "start-goal",
        "--guided",
        "--project",
        str(fresh_proj),
        "--host-surface",
        "codex-app",
        "--goal-text",
        "Fix the regression in projection routing without auto-guessing a capability route.",
        cwd=fresh_proj,
        home_dir=fresh_home,
    )
    assert rc_fresh == 0, (fresh_payload, proc_fresh.stderr)
    assert fresh_payload["ok"] is True
    assert fresh_payload["guided"] is True
    assert fresh_payload["read_only"] is True
    assert fresh_payload["command_pack_detail_included"] is False
    assert isinstance(fresh_payload.get("schema_version"), str) and fresh_payload["schema_version"]
    assert isinstance(fresh_payload.get("message"), str) and fresh_payload["message"].strip()
    assert not (fresh_proj / ".loopx").exists(), "read-only fresh start-goal must not create .loopx state"

    # 2. Connected Goal: compact vs --include-command-pack-detail cold path, route switch discipline, and Markdown parity.
    goal_id = "vt-proj-01-goal"
    project_dir, home_dir, registry_path, runtime_root, base_args = _bootstrap_goal(
        tmp_path / "connected",
        goal_id=goal_id,
        agents=("worker-a",),
    )
    _add_todo(
        base_args=base_args,
        goal_id=goal_id,
        role="agent",
        text="Deliver compact projection contract verification.",
        priority="P0",
        cwd=project_dir,
        home_dir=home_dir,
    )

    # The first SQLite reader after a write can rebuild the shared WAL index.
    # Prime it without running a LoopX query, then hash every file, including
    # the database, WAL and shared memory, across the entire read-only sequence.
    for wal in runtime_root.rglob("*.sqlite-wal"):
        database = wal.with_suffix(".sqlite")
        with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as reader:
            reader.execute("SELECT count(*) FROM sqlite_schema").fetchone()

    before_project = _snapshot_tree(project_dir / ".loopx")
    before_runtime = _snapshot_tree(runtime_root)

    common_start = (
        *base_args,
        "start-goal",
        "--guided",
        "--project",
        str(project_dir),
        "--goal-id",
        goal_id,
        "--agent-id",
        "worker-a",
        "--host-surface",
        "codex-app",
        "--goal-text",
        "Fix bug #42 in compact projection output",
    )
    rc_compact, compact_payload, proc_compact = _run_json(
        *common_start,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_compact == 0, (compact_payload, proc_compact.stderr)
    assert compact_payload["ok"] is True
    assert compact_payload["read_only"] is True
    assert compact_payload["goal_id"] == goal_id
    assert compact_payload["agent_id"] == "worker-a"
    assert compact_payload["command_pack_detail_included"] is False
    # Goal text containing "Fix bug #42" must NEVER implicitly select capability_route="issue-fix".
    compact_text = proc_compact.stdout
    assert '"capability_route": "issue-fix"' not in compact_text

    # Explicit cold path (--include-command-pack-detail) expands command pack deterministically.
    rc_detail, detail_payload, proc_detail = _run_json(
        *common_start,
        "--include-command-pack-detail",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_detail == 0, (detail_payload, proc_detail.stderr)
    assert detail_payload["command_pack_detail_included"] is True
    assert len(proc_detail.stdout) > len(proc_compact.stdout)

    # Explicit --capability-route issue-fix surfaces the typed route in compact projection.
    rc_routed, routed_payload, proc_routed = _run_json(
        *common_start,
        "--capability-route",
        "issue-fix",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_routed == 0, (routed_payload, proc_routed.stderr)
    assert "issue-fix" in proc_routed.stdout

    # Markdown surface reuses the rendered guided message cleanly with zero traceback.
    proc_md = _run_cli(
        "--format",
        "markdown",
        *common_start,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert proc_md.returncode == 0, proc_md.stderr
    assert proc_md.stdout.strip()
    assert goal_id in proc_md.stdout
    assert "Traceback" not in proc_md.stdout and "Traceback" not in proc_md.stderr

    # Read-only status and todo list also leave durable project & runtime state untouched.
    rc_status, status_payload, proc_status = _run_json(
        *base_args,
        "status",
        "--goal-id",
        goal_id,
        "--agent-id",
        "worker-a",
        "--limit",
        "5",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_status == 0 and status_payload["ok"] is True, (status_payload, proc_status.stderr)
    assert "projection_envelope" in status_payload

    rc_todos, todos_payload, proc_todos = _run_json(
        *base_args,
        "todo",
        "list",
        "--goal-id",
        goal_id,
        "--limit",
        "5",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_todos == 0 and todos_payload["ok"] is True, (todos_payload, proc_todos.stderr)
    assert todos_payload["read_only"] is True

    assert _snapshot_tree(project_dir / ".loopx") == before_project
    assert _snapshot_tree(runtime_root) == before_runtime


def test_vt_proj_budget_02_cli_output_budget_enforcement_and_lossless_context_read_recovery(
    tmp_path: Path,
) -> None:
    """VT-PROJ-BUDGET-02: CLI output budget ceilings, deterministic omission metadata, and lossless context-read recovery."""
    goal_id = "vt-proj-02-crowded"
    project_dir, home_dir, registry_path, runtime_root, base_args = _bootstrap_goal(
        tmp_path / "crowded",
        goal_id=goal_id,
        agents=("worker-a",),
        objective="Verify CLI output budgets across crowded JSON and Markdown surfaces with lossless context-read recovery.",
    )

    # Populate a crowded Goal with 4 agent todos + 1 user todo carrying substantial descriptions.
    long_detail = "Detailed operational context verifying bounded projection without losing authority anchors. " * 6
    for idx in range(4):
        priority = "P0" if idx == 0 else ("P1" if idx < 2 else "P2")
        _add_todo(
            base_args=base_args,
            goal_id=goal_id,
            role="agent",
            text=f"Agent task {idx:02d}: validate budget projection slice ({priority}).",
            priority=priority,
            extra_args=("--note", f"Note {idx:02d}: {long_detail}"),
            cwd=project_dir,
            home_dir=home_dir,
        )
    _add_todo(
        base_args=base_args,
        goal_id=goal_id,
        role="user",
        text="User follow-up 00: review milestone budget report.",
        priority="P1",
        extra_args=("--task-class", "user_action"),
        cwd=project_dir,
        home_dir=home_dir,
    )

    # 1. todo list: full vs --thin vs --limit vs --summary (JSON + Markdown).
    rc_full, full_todos, proc_full = _run_json(
        *base_args,
        "todo",
        "list",
        "--goal-id",
        goal_id,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_full == 0 and full_todos["ok"] is True, (full_todos, proc_full.stderr)
    assert full_todos["todo_count"] >= 5

    rc_thin, thin_todos, proc_thin = _run_json(
        *base_args,
        "todo",
        "list",
        "--goal-id",
        goal_id,
        "--thin",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_thin == 0 and thin_todos["ok"] is True, (thin_todos, proc_thin.stderr)
    assert thin_todos["thin"] is True
    assert len(proc_thin.stdout) < len(proc_full.stdout), (
        f"expected --thin ({len(proc_thin.stdout)}) < full ({len(proc_full.stdout)}) on crowded goal"
    )

    rc_lim, lim_todos, proc_lim = _run_json(
        *base_args,
        "todo",
        "list",
        "--goal-id",
        goal_id,
        "--limit",
        "2",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_lim == 0 and lim_todos["ok"] is True, (lim_todos, proc_lim.stderr)
    assert lim_todos["explicit_limit"] == 2
    agent_items = [t for t in lim_todos["todos"] if t.get("role") == "agent"]
    user_items = [t for t in lim_todos["todos"] if t.get("role") == "user"]
    assert len(agent_items) <= 2
    assert len(user_items) <= 2
    assert lim_todos["returned_todo_count"] == len(lim_todos["todos"]) < lim_todos["unfiltered_todo_count"]
    assert lim_todos["unfiltered_todo_count"] >= 5
    assert len(proc_lim.stdout) < len(proc_full.stdout)

    proc_summary_md = _run_cli(
        "--format",
        "markdown",
        *base_args,
        "todo",
        "list",
        "--goal-id",
        goal_id,
        "--summary",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert proc_summary_md.returncode == 0, proc_summary_md.stderr
    assert proc_summary_md.stdout.strip()
    assert len(proc_summary_md.stdout) < 12_000

    # 2. status --limit 5 stays bounded in JSON.
    rc_st, st_payload, proc_st = _run_json(
        *base_args,
        "status",
        "--goal-id",
        goal_id,
        "--agent-id",
        "worker-a",
        "--limit",
        "5",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_st == 0 and st_payload["ok"] is True, (st_payload, proc_st.stderr)
    assert len(proc_st.stdout) < 40_000

    # 3. quota should-run: --context-delivery off vs --context-delivery on + lossless context-read recovery.
    rc_q_off, q_off, proc_q_off = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--goal-id",
        goal_id,
        "--agent-id",
        "worker-a",
        "--context-delivery",
        "off",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_q_off == 0 and q_off["should_run"] is True, (q_off, proc_q_off.stderr)

    captures_dir = tmp_path / "captures"
    captures_dir.mkdir(mode=0o700)
    rc_q_on, q_on, proc_q_on = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--goal-id",
        goal_id,
        "--agent-id",
        "worker-a",
        "--codex-app",
        "--context-delivery",
        "on",
        "--turn-instance-id",
        "vt-proj-budget-02-turn",
        "--decision-output-root",
        str(captures_dir),
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_q_on == 0, (q_on, proc_q_on.stderr)
    assert len(proc_q_on.stdout) < len(proc_q_off.stdout), (
        f"expected context-delivery on navigation ({len(proc_q_on.stdout)}) < off ({len(proc_q_off.stdout)})"
    )
    assert isinstance(q_on.get("first_read_command"), str) and q_on["first_read_command"].strip()

    capture_path, capture_sha = _extract_recovery_capture(q_on)
    assert capture_path.is_file()
    original_bytes = capture_path.read_bytes()
    assert hashlib.sha256(original_bytes).hexdigest() == capture_sha

    # Targeted pointer readback + tree listing via quota context-read matches the full payload losslessly.
    rc_sel, sel_page, proc_sel = _run_json(
        *base_args,
        "quota",
        "context-read",
        "--capture-file",
        str(capture_path),
        "--capture-sha256",
        capture_sha,
        "--select",
        "/goal_id",
        "--select",
        "/should_run",
        "--select",
        "/agent_identity/agent_id",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_sel == 0, (sel_page, proc_sel.stderr)
    selected = _decode_selected_values(sel_page["content"])
    assert selected["/goal_id"] == goal_id
    assert selected["/should_run"] is True
    assert selected["/agent_identity/agent_id"] == "worker-a"

    rc_list, list_page, proc_list = _run_json(
        *base_args,
        "quota",
        "context-read",
        "--capture-file",
        str(capture_path),
        "--capture-sha256",
        capture_sha,
        "--select",
        "",
        "--list",
        "--list-depth",
        "1",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_list == 0, (list_page, proc_list.stderr)
    listed = json.loads(list_page["content"])["selections"][0]["fields"]
    listed_pointers = {field["pointer"] for field in listed}
    assert {"/goal_id", "/should_run"} <= listed_pointers
    assert capture_path.read_bytes() == original_bytes, "context-read must never mutate the capture file"


def test_vt_proj_budget_03_fail_closed_negative_boundaries_multibyte_and_secret_hygiene(
    tmp_path: Path,
) -> None:
    """VT-PROJ-BUDGET-03: Fail-closed invalid inputs, digest mismatch, multibyte UTF-8 safety, and zero secret leaks."""
    goal_id = "vt-proj-03-neg"
    project_dir, home_dir, registry_path, runtime_root, base_args = _bootstrap_goal(
        tmp_path / "neg",
        goal_id=goal_id,
        agents=("worker-a",),
    )

    secret_token = "ghp_VERIFYTREE_FAKE_SECRET_9876543210"
    secret_env = {
        "GH_TOKEN": secret_token,
        "GITHUB_TOKEN": secret_token,
        "GH_ENTERPRISE_TOKEN": secret_token,
    }

    # 1. Invalid / ambiguous slash-command arguments fail closed without traceback.
    for bad_slash in ("--new-peer", "--capability-route issue-fix"):
        proc_bad = _run_cli(
            "--format",
            "json",
            *base_args,
            "start-goal",
            "--guided",
            "--project",
            str(project_dir),
            "--goal-id",
            goal_id,
            "--host-surface",
            "codex-app",
            "--slash-command-arguments",
            bad_slash,
            cwd=project_dir,
            home_dir=home_dir,
            extra_env=secret_env,
        )
        assert proc_bad.returncode != 0, f"expected fail-closed for {bad_slash!r}"
        combined = proc_bad.stdout + proc_bad.stderr
        assert "Traceback" not in combined
        assert secret_token not in combined

    # 2. Unknown --goal-id on quota should-run fails closed with structured JSON and zero traceback.
    rc_unk, unk_payload, proc_unk = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--goal-id",
        "nonexistent-goal-id-404",
        "--agent-id",
        "worker-a",
        cwd=project_dir,
        home_dir=home_dir,
        extra_env=secret_env,
    )
    assert rc_unk != 0
    assert unk_payload.get("ok") is False or unk_payload.get("should_run") is False
    assert "Traceback" not in proc_unk.stderr
    assert secret_token not in (proc_unk.stdout + proc_unk.stderr)

    # 3. Tampered capture sha256 and nonexistent capture file fail closed on quota context-read.
    fake_capture = tmp_path / "capture.json"
    fake_capture.write_text('{"goal_id": "vt-proj-03-neg"}\n', encoding="utf-8")
    proc_tamper = _run_cli(
        "--format",
        "json",
        *base_args,
        "quota",
        "context-read",
        "--capture-file",
        str(fake_capture),
        "--capture-sha256",
        "0" * 64,
        "--select",
        "/goal_id",
        cwd=project_dir,
        home_dir=home_dir,
        extra_env=secret_env,
    )
    assert proc_tamper.returncode != 0
    assert "Traceback" not in (proc_tamper.stdout + proc_tamper.stderr)

    proc_missing = _run_cli(
        "--format",
        "json",
        *base_args,
        "quota",
        "context-read",
        "--capture-file",
        str(tmp_path / "does-not-exist.json"),
        "--capture-sha256",
        "f" * 64,
        "--select",
        "/goal_id",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert proc_missing.returncode != 0
    assert "Traceback" not in (proc_missing.stdout + proc_missing.stderr)

    # 4. Oversized multibyte UTF-8 (CJK + emoji) stays valid UTF-8 JSON & Markdown and never leaks ambient tokens.
    multibyte_text = ("中文边界测试🚀紧凑投影与预算截断安全检查—" * 12).strip()
    _add_todo(
        base_args=base_args,
        goal_id=goal_id,
        role="agent",
        text=multibyte_text,
        priority="P0",
        cwd=project_dir,
        home_dir=home_dir,
    )
    rc_mb, mb_payload, proc_mb = _run_json(
        *base_args,
        "start-goal",
        "--guided",
        "--project",
        str(project_dir),
        "--goal-id",
        goal_id,
        "--agent-id",
        "worker-a",
        "--host-surface",
        "codex-app",
        "--goal-text",
        multibyte_text,
        cwd=project_dir,
        home_dir=home_dir,
        extra_env=secret_env,
    )
    assert rc_mb == 0 and mb_payload["ok"] is True, (mb_payload, proc_mb.stderr)
    assert secret_token not in (proc_mb.stdout + proc_mb.stderr)
    # Valid UTF-8 round-trip in both JSON and Markdown.
    proc_mb.stdout.encode("utf-8").decode("utf-8")

    proc_mb_md = _run_cli(
        "--format",
        "markdown",
        *base_args,
        "todo",
        "list",
        "--goal-id",
        goal_id,
        "--limit",
        "1",
        cwd=project_dir,
        home_dir=home_dir,
        extra_env=secret_env,
    )
    assert proc_mb_md.returncode == 0, proc_mb_md.stderr
    proc_mb_md.stdout.encode("utf-8").decode("utf-8")
    assert secret_token not in (proc_mb_md.stdout + proc_mb_md.stderr)


def test_vt_proj_budget_04_file_vs_sqlite_storage_authority_parity_across_projection_and_budgets(
    tmp_path: Path,
) -> None:
    """VT-PROJ-BUDGET-04: File vs SQLite parity across start-goal projection, bounded status/todo lists, and context-read."""
    goal_id = "vt-proj-04-parity"
    observed: dict[str, dict[str, Any]] = {}

    def _run_provider_parity(provider: str) -> dict[str, Any]:
        root = tmp_path / f"provider-{provider}"
        project_dir, home_dir, registry_path, runtime_root, base_args = _bootstrap_goal(
            root,
            goal_id=goal_id,
            agents=("worker-a",),
            provider=provider,
            objective="Verify File and SQLite parity across compact projection and CLI output budgets.",
        )

        # Add identical runnable and multibyte todos for limit/thin parity.
        for idx, (prio, title) in enumerate(
            [
                ("P0", "Primary runnable slice — 校验一致性"),
                ("P2", "Backlog slice for limit truncation"),
            ]
        ):
            _add_todo(
                base_args=base_args,
                goal_id=goal_id,
                role="agent",
                text=f"[{idx}] {title}",
                priority=prio,
                cwd=project_dir,
                home_dir=home_dir,
            )

        rc_sg, sg, proc_sg = _run_json(
            *base_args,
            "start-goal",
            "--guided",
            "--project",
            str(project_dir),
            "--goal-id",
            goal_id,
            "--agent-id",
            "worker-a",
            "--host-surface",
            "codex-app",
            "--goal-text",
            "Advance parity verification cleanly",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_sg == 0 and sg["ok"] is True, (sg, proc_sg.stderr)

        rc_st, st, proc_st = _run_json(
            *base_args,
            "status",
            "--goal-id",
            goal_id,
            "--agent-id",
            "worker-a",
            "--limit",
            "5",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_st == 0 and st["ok"] is True, (st, proc_st.stderr)

        rc_lim, lim, proc_lim = _run_json(
            *base_args,
            "todo",
            "list",
            "--goal-id",
            goal_id,
            "--limit",
            "1",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_lim == 0 and lim["ok"] is True, (lim, proc_lim.stderr)

        rc_thin, thin, proc_thin = _run_json(
            *base_args,
            "todo",
            "list",
            "--goal-id",
            goal_id,
            "--thin",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_thin == 0 and thin["ok"] is True, (thin, proc_thin.stderr)

        captures_dir = root / "captures"
        captures_dir.mkdir(mode=0o700)
        rc_q, q_nav, proc_q = _run_json(
            *base_args,
            "quota",
            "should-run",
            "--goal-id",
            goal_id,
            "--agent-id",
            "worker-a",
            "--codex-app",
            "--context-delivery",
            "on",
            "--turn-instance-id",
            "vt-proj-04-parity-turn",
            "--decision-output-root",
            str(captures_dir),
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_q == 0, (q_nav, proc_q.stderr)
        capture_path, capture_sha = _extract_recovery_capture(q_nav)
        rc_cr, cr, proc_cr = _run_json(
            *base_args,
            "quota",
            "context-read",
            "--capture-file",
            str(capture_path),
            "--capture-sha256",
            capture_sha,
            "--select",
            "/goal_id",
            "--select",
            "/should_run",
            "--select",
            "/agent_identity/agent_id",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_cr == 0, (cr, proc_cr.stderr)
        selected = _decode_selected_values(cr["content"])

        return {
            "start_goal": {
                "schema_version": sg["schema_version"],
                "guided": sg["guided"],
                "read_only": sg["read_only"],
                "command_pack_detail_included": sg["command_pack_detail_included"],
                "goal_id": sg["goal_id"],
                "agent_id": sg["agent_id"],
                "host_surface": sg["host_surface"],
            },
            "status": {
                "ok": st["ok"],
                "goal_count": st["goal_count"],
                "run_count": st["run_count"],
                "contract_errors_truncated": st["contract_errors_truncated"],
                "contract_warnings_truncated": st["contract_warnings_truncated"],
            },
            "todo_limit": {
                "explicit_limit": lim["explicit_limit"],
                "returned_todo_count": lim["returned_todo_count"],
                "unfiltered_todo_count": lim["unfiltered_todo_count"],
                "titles": [item["text"] for item in lim["todos"]],
            },
            "todo_thin": {
                "thin": thin["thin"],
                "returned_todo_count": thin["returned_todo_count"],
                "matched_todo_count": thin["matched_todo_count"],
                "omitted_todo_count": thin["omitted_todo_count"],
                "titles": [item["text"] for item in thin["todos"]],
            },
            "context_read": selected,
        }

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_file = pool.submit(_run_provider_parity, "file")
        f_sqlite = pool.submit(_run_provider_parity, "sqlite")
        observed["file"] = f_file.result()
        observed["sqlite"] = f_sqlite.result()

    assert observed["file"] == observed["sqlite"], observed


def test_vt_proj_budget_05_quota_next_action_basis_and_vision_budget_parity(
    tmp_path: Path,
) -> None:
    """VT-PROJ-BUDGET-05: File vs SQLite parity across next-action basis lifecycle and read-only quota projections."""
    goal_id = "vt-proj-05-goal"
    agent_id = "worker-a"

    def _run_provider_basis_parity(provider: str) -> dict[str, Any]:
        root = tmp_path / provider
        project_dir, home_dir, _registry_path, runtime_root, base_args = _bootstrap_goal(
            root,
            goal_id=goal_id,
            agents=(agent_id,),
            provider=provider,
        )
        added = _add_todo(
            base_args=base_args,
            goal_id=goal_id,
            role="agent",
            text="Verify basis-bound next action parity across providers.",
            priority="P1",
            extra_args=("--claimed-by", agent_id),
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert added["ok"] is True, added

        def _call(*args: str, expected_code: int = 0) -> dict[str, Any]:
            rc, payload, proc = _run_json(
                *base_args,
                *args,
                cwd=project_dir,
                home_dir=home_dir,
            )
            assert rc == expected_code, (args, rc, payload, proc.stderr)
            return payload

        def _current_routes() -> tuple[dict[str, Any], dict[str, Any]]:
            status_payload = _call("status", "--include-task-graph", "--limit", "1")
            item = next(
                row for row in status_payload["attention_queue"]["items"]
                if row["goal_id"] == goal_id
            )
            status_action = next(
                row for row in item["agent_next_actions"]
                if row["agent_id"] == agent_id
            )
            quota_payload = _call(
                "quota",
                "should-run",
                "--goal-id",
                goal_id,
                "--agent-id",
                agent_id,
                "--codex-app",
                "--context-delivery",
                "off",
                "--limit",
                "1",
            )
            assert quota_payload["effective_action"] == "normal_run", quota_payload
            return status_action, quota_payload["agent_lane_next_action"]

        readonly_summary: dict[str, Any] = {}
        for mode in ("status", "plan"):
            compact_q = {
                row["goal_id"]: row
                for rows in _call("quota", mode)["groups"].values()
                for row in rows
            }[goal_id]
            detailed_q = {
                row["goal_id"]: row
                for rows in _call(
                    "quota",
                    mode,
                    "--include-detail",
                    "agent-todos",
                    "--include-detail",
                    "user-todos",
                )["groups"].values()
                for row in rows
            }[goal_id]
            for role in ("agent", "user"):
                short = compact_q[f"{role}_todos"]
                full = detailed_q[f"{role}_todos"]
                lane = "first_executable_items" if role == "agent" else "first_open_items"
                assert short["open_count"] == full["open_count"]
                assert short["work_counts"] == full["work_counts"]
                assert short["payload_compaction"]["full_detail_cold_path"] == (
                    f"quota {mode} --include-detail {role}-todos"
                )
                assert short[lane] == full[lane]
            readonly_summary[mode] = {
                "agent_open_count": compact_q["agent_todos"]["open_count"],
                "user_open_count": compact_q["user_todos"]["open_count"],
                "agent_cold_path": compact_q["agent_todos"]["payload_compaction"]["full_detail_cold_path"],
                "user_cold_path": compact_q["user_todos"]["payload_compaction"]["full_detail_cold_path"],
            }

        refresh_base = (
            "refresh-state",
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            "--no-global-sync",
            "--suppress-external-sinks",
        )
        initial_status, initial_quota = _current_routes()
        old_basis = initial_status["next_action_basis"]
        assert initial_quota["next_action_basis"] == old_basis

        _call(
            *refresh_base,
            "--next-action",
            "Continue initial synthetic route.",
            "--next-action-basis",
            old_basis,
        )
        _call(
            *refresh_base,
            "--recommended-action",
            "Switch method after newly observed evidence.",
        )
        for _ in range(2):
            _call(*refresh_base)

        retired_status, retired_quota = _current_routes()
        assert "next_step" not in retired_status
        assert "next_step" not in retired_quota
        assert retired_status["next_action_basis"] == retired_quota["next_action_basis"] != old_basis

        index_path = runtime_root / "goals" / goal_id / "runs" / "index.jsonl"
        before_bytes = index_path.read_bytes()
        rejected = _call(
            *refresh_base,
            "--next-action",
            "Continue initial synthetic route.",
            "--next-action-basis",
            old_basis,
            expected_code=1,
        )
        assert rejected["error_code"] == "next_action_basis_conflict", rejected
        assert index_path.read_bytes() == before_bytes
        index_rows = [
            json.loads(line)
            for line in index_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert not any(row.get("classification") == "quota_slot_spent" for row in index_rows)

        _call(
            *refresh_base,
            "--next-action",
            "Execute refreshed basis route.",
            "--next-action-basis",
            retired_quota["next_action_basis"],
        )
        _call(*refresh_base)
        current_status, current_quota = _current_routes()
        assert current_status["next_step"] == current_quota["next_step"] == "Execute refreshed basis route."
        assert current_status["next_action_basis"] == current_quota["next_action_basis"]

        return {
            "readonly": readonly_summary,
            "initial_basis_matched": initial_quota["next_action_basis"] == old_basis,
            "retired_basis_matched": retired_status["next_action_basis"] == retired_quota["next_action_basis"],
            "retired_changed": retired_status["next_action_basis"] != old_basis,
            "conflict_error_code": rejected["error_code"],
            "index_unchanged_on_conflict": True,
            "refreshed_next_step": current_quota["next_step"],
            "refreshed_basis_matched": current_status["next_action_basis"] == current_quota["next_action_basis"],
            "zero_spend": True,
        }

    observed: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_file = pool.submit(_run_provider_basis_parity, "file")
        f_sqlite = pool.submit(_run_provider_basis_parity, "sqlite")
        observed["file"] = f_file.result()
        observed["sqlite"] = f_sqlite.result()

    assert observed["file"] == observed["sqlite"], observed


def test_vt_proj_budget_06_large_run_history_keeps_status_and_quota_bounded(
    tmp_path: Path,
) -> None:
    """VT-PROJ-BUDGET-06: Multi-megabyte run history keeps black-box status and quota projections bounded on File and SQLite."""
    goal_id = "vt-proj-06-goal"
    agent_id = "worker-a"
    bulk_marker = "hist-bulk-padding-"
    history_entries = 1200
    padding = "x" * 4096

    def _run_large_history_contract(provider: str) -> dict[str, Any]:
        root = tmp_path / provider
        project_dir, home_dir, _registry_path, runtime_root, base_args = _bootstrap_goal(
            root,
            goal_id=goal_id,
            agents=(agent_id,),
            provider=provider,
        )
        added = _add_todo(
            base_args=base_args,
            goal_id=goal_id,
            role="agent",
            text="Verify bounded status and quota projection under large run history.",
            priority="P1",
            extra_args=("--claimed-by", agent_id),
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert added["ok"] is True, added

        rc_seed, seed_payload, proc_seed = _run_json(
            *base_args,
            "refresh-state",
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            "--no-global-sync",
            "--suppress-external-sinks",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_seed == 0, (rc_seed, seed_payload, proc_seed.stderr)

        index_path = runtime_root / "goals" / goal_id / "runs" / "index.jsonl"
        existing_lines = [
            line for line in index_path.read_text(encoding="utf-8").splitlines() if line.strip()
        ]
        assert existing_lines, "expected refresh-state to emit canonical run index entry"
        template_entry = json.loads(existing_lines[-1])
        synthetic_lines = [
            json.dumps(
                {
                    **template_entry,
                    "run_id": f"hist-run-{idx:05d}",
                    "generated_at": (
                        f"2026-01-{(idx // 60) + 1:02d}T"
                        f"{(idx // 3) % 24:02d}:{(idx % 60):02d}:00Z"
                    ),
                    "summary": f"{bulk_marker}{idx:05d}:{padding}",
                    "work_evidence": [f"{bulk_marker}work-{idx:05d}:{padding[:512]}"],
                    "validation_evidence": [f"{bulk_marker}val-{idx:05d}:{padding[:512]}"],
                },
                separators=(",", ":"),
            )
            for idx in range(history_entries)
        ]
        index_path.write_text(
            "\n".join([*synthetic_lines, *existing_lines]) + "\n",
            encoding="utf-8",
        )
        before_bytes = index_path.read_bytes()
        assert len(before_bytes) > 5 * 1024 * 1024, len(before_bytes)

        rc_status, status_payload, proc_status = _run_json(
            *base_args,
            "status",
            "--include-task-graph",
            "--limit",
            "1",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_status == 0, (rc_status, status_payload, proc_status.stderr)
        status_bytes = len(proc_status.stdout.encode("utf-8"))
        assert status_bytes < 256 * 1024, status_bytes
        assert bulk_marker not in proc_status.stdout

        rc_quota, quota_payload, proc_quota = _run_json(
            *base_args,
            "quota",
            "should-run",
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            "--codex-app",
            "--context-delivery",
            "off",
            "--limit",
            "1",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_quota == 0, (rc_quota, quota_payload, proc_quota.stderr)
        quota_bytes = len(proc_quota.stdout.encode("utf-8"))
        assert quota_bytes < 256 * 1024, quota_bytes
        assert bulk_marker not in proc_quota.stdout
        assert quota_payload["effective_action"] == "normal_run", quota_payload
        assert quota_payload["selected_todo"]["todo_id"] == added["todo_id"]
        assert index_path.read_bytes() == before_bytes

        item = next(
            row for row in status_payload["attention_queue"]["items"]
            if row["goal_id"] == goal_id
        )
        return {
            "status_bounded": status_bytes < 256 * 1024,
            "quota_bounded": quota_bytes < 256 * 1024,
            "effective_action": quota_payload["effective_action"],
            "selected_todo_matched": quota_payload["selected_todo"]["todo_id"] == added["todo_id"],
            "attention_goal_id": item["goal_id"],
            "index_unchanged": True,
        }

    observed: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_file = pool.submit(_run_large_history_contract, "file")
        f_sqlite = pool.submit(_run_large_history_contract, "sqlite")
        observed["file"] = f_file.result()
        observed["sqlite"] = f_sqlite.result()

    assert observed["file"] == observed["sqlite"], observed
