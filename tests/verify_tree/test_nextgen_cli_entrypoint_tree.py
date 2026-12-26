"""Next-generation rewrite-portable black-box VerifyTree suite for CLI Entrypoint & Routing (Wave 5).

Exercises external caller-visible CLI entrypoint contracts ONLY via subprocess
invocations of `LOOPX_VERIFY_BIN` (defaulting to `[sys.executable, "-m", "loopx.entrypoint"]`),
inspecting public stdout/stderr envelopes, exit codes, and durable filesystem effects.

Covers the core CLI entrypoint invariants:
- VT-CLI-ENTRY-01: CLI version, help discovery, subcommand routing, and strict
  JSON/markdown output envelope invariants.
- VT-CLI-ENTRY-02: `--registry` / `--runtime-root` / dual-default registry conflict
  fail-closed routing and explicit single-runtime resolution.
- VT-CLI-ENTRY-03: `doctor`, Python install owner & shim diagnostics, and
  environment boundary reporting (including BYOC zero-egress fail-closed mode).
- VT-CLI-ENTRY-04: `check` public-boundary fail-closed scanning (clean vs
  credential / local-private-path / private-state / missing-root rejection) and
  exact registry tracking and safe non-mutating error paths.
- VT-CLI-ENTRY-05: Malformed CLI flags, missing/invalid config/registry fail-closed
  exit codes, UTF-8 round-trip preservation, and outer-controller write fencing.
- VT-CLI-ENTRY-06: Quiescent File/SQLite authority migration (`authority-archive
  plan-migration` / `migrate`), `authority-shadow status`, digest mismatch
  fail-closed rejection, and `checkpoint-context` missing-writeback fencing.

Zero internal `loopx.*` imports, zero monkeypatches, and zero internal helper
assertions so the exact suite can run unchanged against a next-gen rewrite
(TypeScript, Rust, or Go).
"""
from __future__ import annotations

import json
import os
import shlex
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
    env.pop("LOOPX_REGISTRY", None)
    env.pop("LOOPX_RUNTIME_ROOT", None)
    env.pop("LOOPX_BYOC_ZERO_EGRESS", None)
    env.pop("LOOPX_KUNLUNCODE_OUTER_CONTROLLER", None)
    env.pop("LOOPX_KUNLUNCODE_OUTER_GOAL_ID", None)
    env.pop("CODEX_THREAD_ID", None)
    env.pop("TRAECLI_THREAD_ID", None)
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"):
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


def _snapshot_tree(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _write_minimal_registry(
    project_dir: Path,
    runtime_root: Path,
    *,
    goal_id: str = "vt-cli-goal",
) -> Path:
    state_file = project_dir / ".loopx" / "goals" / goal_id / "ACTIVE_GOAL_STATE.md"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(
        "---\n"
        "status: active-read-only\n"
        "owner_mode: goal\n"
        'objective: "VerifyTree CLI entrypoint fixture."\n'
        "updated_at: 2026-12-06T00:00:00+00:00\n"
        "---\n\n"
        "# VerifyTree CLI Fixture\n\n"
        "## Agent Todo\n\n"
        "- [ ] [P0] Verify CLI entrypoint routing.\n"
        "  <!-- loopx:todo todo_id=todo_vt_cli status=open task_class=advancement_task "
        "action_kind=read_projection claimed_by=vt-agent -->\n\n"
        "## User Todo\n",
        encoding="utf-8",
    )
    registry_path = project_dir / ".loopx" / "registry.json"
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "updated_at": "2026-12-06T00:00:00+00:00",
                "common_runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": goal_id,
                        "domain": "verify-tree-cli",
                        "status": "active-read-only",
                        "repo": str(project_dir),
                        "state_file": f".loopx/goals/{goal_id}/ACTIVE_GOAL_STATE.md",
                        "adapter": {
                            "kind": "read_only_project_map_v0",
                            "status": "connected-read-only",
                        },
                        "coordination": {
                            "registered_agents": ["vt-agent"],
                            "agent_model": "peer_v1",
                        },
                        "authority_sources": [],
                    }
                ],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return registry_path


def _parse_single_line_json(stdout: str) -> dict[str, Any]:
    assert stdout.endswith("\n"), f"expected trailing newline in JSON stdout: {stdout!r}"
    assert stdout.count("\n") == 1, f"machine JSON must be single-line: {stdout!r}"
    payload = json.loads(stdout)
    assert isinstance(payload, dict)
    return payload


def test_vt_cli_entry_01_version_help_routing_and_output_envelope(tmp_path: Path) -> None:
    """VT-CLI-ENTRY-01: Version, help discovery, subcommand routing, and JSON/markdown envelopes."""
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    runtime_root = tmp_path / "runtime"
    registry_path = _write_minimal_registry(project_dir, runtime_root)
    before = _snapshot_tree(tmp_path)

    # 1. Fast --version flag reports `loopx <version>` cleanly with zero stderr.
    proc_flag = _run_cli("--version", cwd=project_dir, home_dir=home_dir)
    assert proc_flag.returncode == 0, proc_flag.stderr
    assert proc_flag.stderr == ""
    assert proc_flag.stdout.startswith("loopx ")
    declared_version = proc_flag.stdout.strip().split(" ", 1)[1]
    assert declared_version

    # 2. `version` supports global & subcommand --format precedence with strict single-line JSON.
    proc_json = _run_cli("--format=markdown", "version", "--format=json", cwd=project_dir, home_dir=home_dir)
    assert proc_json.returncode == 0, proc_json.stderr
    assert proc_json.stderr == ""
    ver_payload = _parse_single_line_json(proc_json.stdout)
    assert ver_payload == {
        "ok": True,
        "schema_version": "loopx_version_v0",
        "name": "loopx",
        "version": declared_version,
    }

    proc_md = _run_cli("--format=json", "version", "--format=markdown", cwd=project_dir, home_dir=home_dir)
    assert proc_md.returncode == 0, proc_md.stderr
    assert proc_md.stderr == ""
    assert proc_md.stdout.strip() == f"loopx {declared_version}"

    # 3. Empty invocation prints top-level help; `commands --format json` discovers groups,
    # omits retired demo launchers, and succeeds even if dual default runtime roots exist.
    proc_help = _run_cli(cwd=project_dir, home_dir=home_dir)
    assert proc_help.returncode == 0, proc_help.stderr
    assert "LoopX" in proc_help.stdout

    dual_home = tmp_path / "dual_home"
    (dual_home / ".loopx" / "owned-state").mkdir(parents=True)
    (dual_home / ".codex" / "loopx" / "owned-state").mkdir(parents=True)
    proc_cmds = _run_cli("commands", "--format", "json", cwd=project_dir, home_dir=dual_home)
    assert proc_cmds.returncode == 0, proc_cmds.stderr
    cmds_payload = _parse_single_line_json(proc_cmds.stdout)
    assert cmds_payload["schema_version"] == "loopx_command_reference_v0"
    assert cmds_payload["groups"]
    assert "loopx auto-research" not in proc_cmds.stdout
    assert "loopx multi-agent" not in proc_cmds.stdout

    # 4. Read-only subcommand routing (`registry`, `registry-boundary`, `host-mode-plan`, `capability list`)
    # returns strict JSON envelopes without mutating the workspace or creating the runtime root.
    for argv, expected_check in (
        (
            ["--registry", str(registry_path), "--runtime-root", str(runtime_root), "--format", "json", "registry"],
            lambda p: p["ok"] is True and p["goal_count"] == 1 and p["goals"][0]["id"] == "vt-cli-goal",
        ),
        (
            [
                "--registry",
                str(registry_path),
                "--runtime-root",
                str(runtime_root),
                "--format",
                "json",
                "registry-boundary",
            ],
            lambda p: p["ok"] is True and p["schema_version"] == "loopx_registry_boundary_v0",
        ),
        (
            [
                "--registry",
                str(tmp_path / "absent.json"),
                "--runtime-root",
                str(runtime_root),
                "--format",
                "json",
                "host-mode-plan",
                "--goal-id",
                "vt-cli-goal",
                "--intent",
                "watch_each_turn",
                "--host-capability",
                "visible_session",
                "--host-identity",
                "codex-cli",
                "--registered-agent",
                "vt-agent",
            ],
            lambda p: p["schema_version"] == "host_mode_plan_v0" and p["selected_connector_id"] == "codex_cli_tui",
        ),
        (
            [
                "--registry",
                str(registry_path),
                "--runtime-root",
                str(runtime_root),
                "--format",
                "json",
                "capability",
                "list",
            ],
            lambda p: p["schema_version"] == "loopx_capability_catalog_v0" and bool(p["capabilities"]),
        ),
    ):
        proc = _run_cli(*argv, cwd=project_dir, home_dir=home_dir)
        assert proc.returncode == 0, (argv, proc.stderr)
        assert proc.stderr == ""
        parsed = _parse_single_line_json(proc.stdout)
        assert expected_check(parsed), (argv, parsed)

    assert not runtime_root.exists()
    assert _snapshot_tree(project_dir) == {
        k.removeprefix("project/"): v for k, v in before.items() if k.startswith("project/")
    }


def test_vt_cli_entry_02_registry_runtime_root_and_dual_default_conflict(tmp_path: Path) -> None:
    """VT-CLI-ENTRY-02: Dual-default conflict fails closed; explicit --registry / --runtime-root resolves."""
    dual_home = tmp_path / "home"
    (dual_home / ".loopx" / "owned-state").mkdir(parents=True)
    (dual_home / ".codex" / "loopx" / "owned-state").mkdir(parents=True)
    empty_cwd = tmp_path / "empty_cwd"
    empty_cwd.mkdir()

    # 1. Ambiguous dual default roots fail closed on registry-backed commands without writing state.
    proc_conflict = _run_cli("--format", "json", "status", cwd=empty_cwd, home_dir=dual_home)
    assert proc_conflict.returncode != 0
    assert proc_conflict.stdout == ""
    assert "Both default LoopX runtime roots contain state" in proc_conflict.stderr

    # 2. `@host-global` without `--runtime-root` also fails closed under dual default roots.
    proc_host_global_conflict = _run_cli(
        "--registry", "@host-global", "--format", "json", "registry", cwd=empty_cwd, home_dir=dual_home
    )
    assert proc_host_global_conflict.returncode != 0
    assert "Both default LoopX runtime roots contain state" in proc_host_global_conflict.stderr

    # 3. `doctor --format json` stays readable under dual default roots and reports route conflict.
    proc_doc_conflict = _run_cli("--format", "json", "doctor", cwd=empty_cwd, home_dir=dual_home)
    assert proc_doc_conflict.returncode == 1
    doc_payload = _parse_single_line_json(proc_doc_conflict.stdout)
    assert doc_payload["ok"] is False
    assert doc_payload["local_state_route"]["status"] == "conflict"
    route_check = next(c for c in doc_payload["checks"] if c["id"] == "local_state_route_unambiguous")
    assert route_check["ok"] is False

    # 4. Explicit `--registry` pointing to a concrete registry declaring its runtime resolves cleanly.
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    explicit_runtime = tmp_path / "explicit_runtime"
    registry_path = _write_minimal_registry(project_dir, explicit_runtime)
    home_before = _snapshot_tree(dual_home)

    proc_explicit_reg = _run_cli(
        "--registry", str(registry_path), "--format", "json", "registry", cwd=empty_cwd, home_dir=dual_home
    )
    assert proc_explicit_reg.returncode == 0, proc_explicit_reg.stderr
    reg_payload = _parse_single_line_json(proc_explicit_reg.stdout)
    assert reg_payload["ok"] is True
    assert reg_payload["goal_count"] == 1
    assert reg_payload["goals"][0]["id"] == "vt-cli-goal"

    # 5. `@host-global` with explicit `--runtime-root` resolves deterministically to that single root.
    single_runtime = tmp_path / "single_runtime"
    single_runtime.mkdir()
    global_reg = single_runtime / "registry.global.json"
    global_reg.write_text(
        json.dumps({"schema_version": "0.1", "common_runtime_root": str(single_runtime), "goals": []}) + "\n",
        encoding="utf-8",
    )
    proc_single_global = _run_cli(
        "--registry",
        "@host-global",
        "--runtime-root",
        str(single_runtime),
        "--format",
        "json",
        "registry",
        cwd=empty_cwd,
        home_dir=dual_home,
    )
    assert proc_single_global.returncode == 0, proc_single_global.stderr
    single_payload = _parse_single_line_json(proc_single_global.stdout)
    assert single_payload["ok"] is True
    assert single_payload["goal_count"] == 0

    # 6. Explicit missing `--registry` fails closed without creating the file.
    missing_reg = tmp_path / "does-not-exist.json"
    proc_missing = _run_cli(
        "--registry",
        str(missing_reg),
        "--runtime-root",
        str(explicit_runtime),
        "--format",
        "json",
        "registry",
        cwd=empty_cwd,
        home_dir=dual_home,
    )
    assert proc_missing.returncode == 1
    missing_payload = _parse_single_line_json(proc_missing.stdout)
    assert missing_payload["ok"] is False
    assert not missing_reg.exists()
    assert _snapshot_tree(dual_home) == home_before


def test_vt_cli_entry_02_repository_integration_needs_no_default_registry(tmp_path: Path) -> None:
    home = tmp_path / "home"
    for runtime in (home / ".loopx", home / ".codex" / "loopx"):
        runtime.mkdir(parents=True)
        (runtime / "registry.global.json").write_text('{"goals": []}\n', encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=repo, env=_isolated_env(home), check=True)

    git("init", "--quiet", "-b", "main")
    (repo / ".gitignore").write_text(".loopx/\n", encoding="utf-8")
    git("add", "--", ".gitignore")
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "commit", "--quiet", "--no-gpg-sign", "-m", "base")
    git("branch", "feature")
    before = _snapshot_tree(home)
    common = ["--format", "json", "integration-branch"]
    target = ["--repo-path", str(repo)]
    configured = _run_cli(
        *common, "configure", *target, "--base-ref", "main", "--source-branch", "feature",
        "--integration-branch", "codex/local", "--execute", cwd=tmp_path, home_dir=home,
    )
    assert configured.returncode == 0, configured.stderr
    assert _parse_single_line_json(configured.stdout)["status"] == "configured"
    for verb in ("status", "sync"):
        result = _run_cli(*common, verb, *target, cwd=tmp_path, home_dir=home)
        assert result.returncode == 0, result.stderr
        assert _parse_single_line_json(result.stdout)["ok"] is True
    explicit = _run_cli(
        "--registry", "@host-global", *common, "status", *target, cwd=tmp_path, home_dir=home,
    )
    assert explicit.returncode != 0 and "Both default LoopX registries exist" in explicit.stderr
    assert _snapshot_tree(home) == before


def test_vt_cli_entry_03_doctor_python_owner_shim_and_env_boundary(tmp_path: Path) -> None:
    """VT-CLI-ENTRY-03: `doctor` installation/environment diagnostics and BYOC fail-closed gate."""
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    runtime_root = tmp_path / "runtime"
    registry_path = _write_minimal_registry(project_dir, runtime_root)
    before = _snapshot_tree(project_dir)

    # 1. `doctor --installation-only --format json` reports runtime identity, Python owner,
    # shim path metadata, and TypeScript control-plane readiness without mutating workspace.
    proc_inst = _run_cli(
        "--format", "json", "doctor", "--installation-only", cwd=project_dir, home_dir=home_dir
    )
    assert proc_inst.returncode == 0, proc_inst.stderr
    assert proc_inst.stderr == ""
    inst_payload = _parse_single_line_json(proc_inst.stdout)
    assert inst_payload["ok"] is True
    assert inst_payload["scope"] == "installation_only"
    assert inst_payload["service_runtime_identity"]["package_version"]
    assert inst_payload["python"]["executable"]
    assert isinstance(inst_payload["path"], dict)
    assert isinstance(inst_payload["checks"], list) and any(
        c["id"] == "command_available" and c["ok"] is True for c in inst_payload["checks"]
    )
    assert inst_payload["typescript_control_plane"]["schema_version"] == "loopx_effect_runtime_readiness_v0"

    # 2. Markdown rendering works cleanly for `doctor --installation-only`.
    proc_md = _run_cli(
        "doctor", "--installation-only", "--format", "markdown", cwd=project_dir, home_dir=home_dir
    )
    assert proc_md.returncode == 0, proc_md.stderr
    assert proc_md.stdout.strip()

    # 3. Standard `doctor --format json` reports explicit registry/runtime boundary diagnostics.
    proc_std = _run_cli(
        "--registry",
        str(registry_path),
        "--runtime-root",
        str(runtime_root),
        "--format",
        "json",
        "doctor",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert proc_std.returncode in (0, 1), proc_std.stderr
    std_payload = _parse_single_line_json(proc_std.stdout)
    assert std_payload["mode"] == "standard"
    assert std_payload["python"]["executable"]
    assert "local_state_route" in std_payload
    assert isinstance(std_payload["checks"], list) and std_payload["checks"]

    # 4. Invalid LOOPX_BYOC_ZERO_EGRESS blocks ordinary commands (exit 2) while keeping
    # `doctor --format json` readable with explicit failure reason & telemetry suppression.
    byoc_bad_env = {"LOOPX_BYOC_ZERO_EGRESS": "unrecognized", "LOOPX_USAGE_PING": "1"}
    proc_refused = _run_cli("--format", "json", "version", cwd=project_dir, home_dir=home_dir, extra_env=byoc_bad_env)
    assert proc_refused.returncode == 2
    assert proc_refused.stdout == ""
    assert "invalid_mode" in proc_refused.stderr

    proc_byoc_doc = _run_cli("--format", "json", "doctor", cwd=project_dir, home_dir=home_dir, extra_env=byoc_bad_env)
    assert proc_byoc_doc.returncode == 1, proc_byoc_doc.stderr
    assert _parse_single_line_json(proc_byoc_doc.stdout) == {
        "ok": False,
        "byoc_zero_egress": {
            "ready": False,
            "reason": "invalid_mode",
            "telemetry_suppressed": True,
        },
    }

    # Explicit LOOPX_BYOC_ZERO_EGRESS=0 restores normal CLI execution.
    proc_ok = _run_cli(
        "--format",
        "json",
        "version",
        cwd=project_dir,
        home_dir=home_dir,
        extra_env={"LOOPX_BYOC_ZERO_EGRESS": "0"},
    )
    assert proc_ok.returncode == 0, proc_ok.stderr
    assert _parse_single_line_json(proc_ok.stdout)["ok"] is True
    assert _snapshot_tree(project_dir) == before


def test_vt_cli_entry_04_check_public_boundary_fail_closed_and_non_mutating(tmp_path: Path) -> None:
    """VT-CLI-ENTRY-04: `check` public-boundary fail-closed scanning and non-mutating error paths."""
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    scan_dir = tmp_path / "scan_fixtures"
    scan_dir.mkdir()
    runtime_root = tmp_path / "runtime"
    registry_path = tmp_path / "empty_registry.json"
    registry_path.write_text(
        json.dumps({"schema_version": "0.1", "common_runtime_root": str(runtime_root), "goals": []}) + "\n",
        encoding="utf-8",
    )

    clean_file = scan_dir / "clean.md"
    clean_file.write_text("# Public Safe Note\n\nNo private paths or tokens here.\n", encoding="utf-8")

    # Construct synthetic violation fixtures dynamically so this test source remains public-safe.
    cred_file = scan_dir / "cred_leak.txt"
    cred_file.write_text("fixture token: " + "ghp_" + ("a" * 36) + "\n", encoding="utf-8")

    path_file = scan_dir / "path_leak.txt"
    path_file.write_text("fixture path: " + "/" + "Users" + "/fixture/Documents/private.md\n", encoding="utf-8")

    local_private_file = scan_dir / ".local" / "private_note.md"
    local_private_file.parent.mkdir(parents=True)
    local_private_file.write_text("untracked private note\n", encoding="utf-8")

    before = _snapshot_tree(tmp_path)
    base_args = ("--registry", str(registry_path), "--runtime-root", str(runtime_root), "--format", "json", "check")

    # 1. Clean public file passes.
    proc_clean = _run_cli(*base_args, "--scan-path", str(clean_file), cwd=scan_dir, home_dir=home_dir)
    assert proc_clean.returncode == 0, proc_clean.stderr
    clean_payload = _parse_single_line_json(proc_clean.stdout)
    assert clean_payload["ok"] is True
    assert clean_payload["public_boundary_scan"]["ok"] is True
    assert clean_payload["public_boundary_scan"]["scanned_files"] == 1
    assert clean_payload["error_diagnostics"] == []

    # 2. Credential leak fails closed with public_boundary_violation.
    proc_cred = _run_cli(*base_args, "--scan-path", str(cred_file), cwd=scan_dir, home_dir=home_dir)
    assert proc_cred.returncode == 1
    cred_payload = _parse_single_line_json(proc_cred.stdout)
    assert cred_payload["ok"] is False
    assert cred_payload["public_boundary_scan"]["ok"] is False
    assert any(d["code"] == "public_boundary_violation" for d in cred_payload["error_diagnostics"])

    # 3. Local private path leak fails closed with public_boundary_violation.
    proc_path = _run_cli(*base_args, "--scan-path", str(path_file), cwd=scan_dir, home_dir=home_dir)
    assert proc_path.returncode == 1
    path_payload = _parse_single_line_json(proc_path.stdout)
    assert path_payload["ok"] is False
    assert path_payload["public_boundary_scan"]["ok"] is False
    assert any(d["code"] == "public_boundary_violation" for d in path_payload["error_diagnostics"])

    # 4. Explicit `.local/` private state path fails closed instead of reporting a clean empty scan.
    proc_local = _run_cli(*base_args, "--scan-path", str(local_private_file), cwd=scan_dir, home_dir=home_dir)
    assert proc_local.returncode == 1
    local_payload = _parse_single_line_json(proc_local.stdout)
    assert local_payload["ok"] is False
    assert any("local_private_state" in err for err in local_payload["errors"])

    # 5. Missing `--scan-path` fails closed (never treats a typo as a clean empty boundary).
    missing_scan = scan_dir / "missing_file.md"
    proc_missing = _run_cli(*base_args, "--scan-path", str(missing_scan), cwd=scan_dir, home_dir=home_dir)
    assert proc_missing.returncode == 1
    missing_payload = _parse_single_line_json(proc_missing.stdout)
    assert missing_payload["ok"] is False
    assert missing_payload["public_boundary_scan"]["ok"] is False
    assert missing_payload["public_boundary_scan"]["missing_scan_roots"]

    # Every clean and failing check must be strictly non-mutating.
    assert not runtime_root.exists()
    assert _snapshot_tree(tmp_path) == before


def test_vt_cli_entry_04_registry_boundary_follows_exact_index_entry(tmp_path: Path) -> None:
    """VT-CLI-ENTRY-04: Recheck the exact private registry after each index change."""
    home = tmp_path / "home"
    home.mkdir()
    runtime = tmp_path / "runtime"
    project = tmp_path / "project"
    registry = project / ".loopx" / "regi[s]try.json"
    registry.parent.mkdir(parents=True)
    registry.write_text('{"goals":[]}\n', encoding="utf-8")
    sibling = registry.with_name("registry.json")
    sibling.write_text('{"goals":[]}\n', encoding="utf-8")

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=project, env=_isolated_env(home), check=True)

    def check(*, ignored: bool, tracked: bool) -> None:
        before = _snapshot_tree(project)
        result = _run_cli(
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "registry-boundary", "--require-not-tracked", "--require-gitignored",
            cwd=project, home_dir=home,
        )
        payload = _parse_single_line_json(result.stdout)
        assert payload["git"]["tracked"] is tracked
        assert payload["git"]["ignored"] is ignored
        assert payload["ok"] is (ignored and not tracked)
        assert result.returncode == (0 if payload["ok"] else 1)
        assert json.dumps(str(project))[1:-1] not in result.stdout
        assert _snapshot_tree(project) == before

    git("init", "--quiet")
    git("add", "--force", "--", ".loopx/registry.json")
    check(ignored=False, tracked=False)
    (project / ".gitignore").write_text(".loopx/\n", encoding="utf-8")
    check(ignored=True, tracked=False)
    git("--literal-pathspecs", "add", "--force", "--", ".loopx/regi[s]try.json")
    check(ignored=False, tracked=True)
    assert not runtime.exists()


def test_vt_cli_entry_05_malformed_flags_invalid_config_and_utf8_safety(tmp_path: Path) -> None:
    """VT-CLI-ENTRY-05: Malformed flags, corrupt registry, UTF-8 round-trip, and outer-controller write fence."""
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    runtime_root = tmp_path / "runtime"
    registry_path = _write_minimal_registry(project_dir, runtime_root)
    before = _snapshot_tree(tmp_path)

    # 1. Malformed flags, abbreviated options (allow_abbrev=False), invalid format, empty --cli-bin,
    # and retired demo launchers all exit 2 with empty stdout and zero filesystem writes.
    bad_invocations = [
        ["--format", "yaml", "version"],
        ["--for", "json", "version"],
        ["--reg", str(registry_path), "registry"],
        ["--cli-bin", "", "version"],
        ["--registry", str(registry_path), "--runtime-root", str(runtime_root), "auto-research", "start", "--execute"],
        ["--registry", str(registry_path), "--runtime-root", str(runtime_root), "multi-agent", "launch", "--execute"],
    ]
    for argv in bad_invocations:
        proc = _run_cli(*argv, cwd=project_dir, home_dir=home_dir)
        assert proc.returncode == 2, (argv, proc.returncode, proc.stderr)
        assert proc.stdout == "", (argv, proc.stdout)
        assert proc.stderr.strip(), argv

    assert _snapshot_tree(tmp_path) == before

    # 2. Corrupt/malformed registry JSON fails closed without modifying the file.
    corrupt_registry = tmp_path / "corrupt_registry.json"
    corrupt_bytes = b"{not valid json"
    corrupt_registry.write_bytes(corrupt_bytes)
    proc_corrupt = _run_cli(
        "--registry",
        str(corrupt_registry),
        "--runtime-root",
        str(runtime_root),
        "--format",
        "json",
        "registry",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert proc_corrupt.returncode != 0
    assert corrupt_registry.read_bytes() == corrupt_bytes

    # 3. Non-ASCII UTF-8 text round-trips cleanly in single-line JSON and handoff restore without writes.
    utf8_goal_text = 'Produce a verified report; preserve 总计 & "quotes".'
    guided_project = tmp_path / "guided_project"
    guided_project.mkdir()
    proc_guided = _run_cli(
        "--runtime-root",
        str(tmp_path / "guided_runtime"),
        "--format",
        "json",
        "start-goal",
        "--guided",
        "--project",
        str(guided_project),
        "--host-surface",
        "shell",
        "--goal-text",
        utf8_goal_text,
        cwd=guided_project,
        home_dir=home_dir,
    )
    assert proc_guided.returncode == 0, proc_guided.stderr
    guided_payload = _parse_single_line_json(proc_guided.stdout)
    assert guided_payload["goal_text"] == utf8_goal_text
    assert guided_payload["guided_transaction"]["writes_now"] is False
    assert not list(guided_project.iterdir())
    assert not (tmp_path / "guided_runtime").exists()

    handoff_text = "保持完整要求。\n\nValidate the original Todo.\n"
    handoff_src = tmp_path / "handoff.json"
    handoff_src.write_text(json.dumps({"ok": True, "handoff_text": handoff_text}), encoding="utf-8")
    proc_restore = _run_cli(
        "--registry",
        str(tmp_path / "absent-reg.json"),
        "--runtime-root",
        str(tmp_path / "absent-rt"),
        "handoff",
        "restore",
        "--input",
        str(handoff_src),
        "--input-format",
        "json",
        "--format",
        "json",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert proc_restore.returncode == 0, proc_restore.stderr
    assert _parse_single_line_json(proc_restore.stdout)["handoff_text"] == handoff_text

    # 4. Outer-controller write fence: read-only preview succeeds, mutating --execute exits 2 without writing.
    outer_env = {
        "LOOPX_KUNLUNCODE_OUTER_CONTROLLER": "1",
        "LOOPX_KUNLUNCODE_OUTER_GOAL_ID": "vt-cli-goal",
    }
    reg_bytes_before = registry_path.read_bytes()
    lifecycle_prefix = [
        "--registry",
        str(registry_path),
        "--runtime-root",
        str(runtime_root),
        "--format",
        "json",
        "goal-lifecycle",
        "--goal-id",
        "vt-cli-goal",
        "--operation",
        "stop",
        "--actor-kind",
        "owner",
    ]
    proc_preview = _run_cli(*lifecycle_prefix, cwd=project_dir, home_dir=home_dir, extra_env=outer_env)
    assert proc_preview.returncode == 0, proc_preview.stderr
    assert _parse_single_line_json(proc_preview.stdout)["written"] is False
    assert registry_path.read_bytes() == reg_bytes_before

    proc_blocked = _run_cli(*lifecycle_prefix, "--execute", cwd=project_dir, home_dir=home_dir, extra_env=outer_env)
    assert proc_blocked.returncode == 2
    assert proc_blocked.stdout == ""
    block_payload = json.loads(proc_blocked.stderr)
    assert block_payload["error_code"] == "kunluncode_outer_controller_write_owned"
    assert block_payload["goal_id"] == "vt-cli-goal"
    assert block_payload["operation"] == "goal-lifecycle stop"
    assert registry_path.read_bytes() == reg_bytes_before


def test_vt_cli_entry_06_authority_migration_and_checkpoint_fail_closed(tmp_path: Path) -> None:
    """VT-CLI-ENTRY-06: Authority shadow status, quiescent SQLite->File migration, and checkpoint fencing."""
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    runtime_root = tmp_path / "runtime"
    registry_path = project_dir / ".loopx" / "registry.json"
    goal_id = "vt-auth-entry-goal"
    agent_id = "vt-agent"

    # 1. Bootstrap a default SQLite Goal, configure agent, and add a canonical Todo.
    proc_boot = _run_cli(
        "--runtime-root",
        str(runtime_root),
        "--format",
        "json",
        "bootstrap",
        "--project",
        str(project_dir),
        "--goal-id",
        goal_id,
        "--objective",
        "Verify authority migration and checkpoint CLI entrypoints.",
        "--no-global-sync",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert proc_boot.returncode == 0, proc_boot.stderr
    boot_payload = _parse_single_line_json(proc_boot.stdout)
    assert boot_payload["storage_selection"]["provider"] == "sqlite"

    base_args = ("--registry", str(registry_path), "--runtime-root", str(runtime_root), "--format", "json")
    proc_cfg = _run_cli(
        *base_args,
        "configure-goal",
        "--goal-id",
        goal_id,
        "--registered-agent",
        agent_id,
        "--quota-compute",
        "1",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert proc_cfg.returncode == 0, proc_cfg.stderr

    proc_add = _run_cli(
        *base_args,
        "todo",
        "add",
        "--goal-id",
        goal_id,
        "--role",
        "agent",
        "--claimed-by",
        agent_id,
        "--text",
        "Migrate canonical SQLite authority cleanly 完整 🧭",
        "--priority",
        "P1",
        "--task-class",
        "advancement_task",
        "--action-kind",
        "validate",
        "--operation-id",
        "vt-auth-entry-add",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert proc_add.returncode == 0, proc_add.stderr
    todo_id = _parse_single_line_json(proc_add.stdout)["todo_id"]

    # 2. `authority-shadow status` reports clean structured JSON state.
    proc_shadow = _run_cli(
        *base_args,
        "authority-shadow",
        "status",
        "--goal-id",
        goal_id,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert proc_shadow.returncode == 0, proc_shadow.stderr
    assert _parse_single_line_json(proc_shadow.stdout)["ok"] is True

    # 3. `checkpoint-context` before an original committed refresh-state fails closed without creating runs.
    proc_ckpt = _run_cli(
        *base_args,
        "checkpoint-context",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--turn-instance-id",
        "vt-turn-missing-writeback",
        "--todo-id",
        todo_id,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert proc_ckpt.returncode == 1
    ckpt_payload = _parse_single_line_json(proc_ckpt.stdout)
    assert ckpt_payload["ok"] is False
    assert "original committed Turn writeback" in ckpt_payload["error"]
    assert not (runtime_root / "goals" / goal_id / "runs" / "index.jsonl").exists()

    # 4. Plan SQLite -> File authority migration, verify wrong SHA-256 + dry-run stay non-mutating, then execute & replay.
    plan_file = tmp_path / "vt-migration-plan.json"
    proc_plan = _run_cli(
        *base_args,
        "authority-archive",
        "plan-migration",
        "--goal-id",
        goal_id,
        "--provider",
        "file",
        "--plan",
        str(plan_file),
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert proc_plan.returncode == 0, proc_plan.stderr
    plan_payload = _parse_single_line_json(proc_plan.stdout)
    plan_sha = plan_payload["plan_sha256"]

    proc_bad_sha = _run_cli(
        *base_args,
        "authority-archive",
        "migrate",
        "--goal-id",
        goal_id,
        "--plan",
        str(plan_file),
        "--plan-sha256",
        "0" * 64,
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert proc_bad_sha.returncode != 0
    list_before = _parse_single_line_json(
        _run_cli(*base_args, "todo", "list", "--goal-id", goal_id, cwd=project_dir, home_dir=home_dir).stdout
    )
    assert list_before["authority_read"]["source_authority"] == "sqlite_v0"

    proc_dry = _run_cli(
        *base_args,
        "authority-archive",
        "migrate",
        "--goal-id",
        goal_id,
        "--plan",
        str(plan_file),
        "--plan-sha256",
        plan_sha,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert proc_dry.returncode == 0, proc_dry.stderr
    list_after_dry = _parse_single_line_json(
        _run_cli(*base_args, "todo", "list", "--goal-id", goal_id, cwd=project_dir, home_dir=home_dir).stdout
    )
    assert list_after_dry["authority_read"]["source_authority"] == "sqlite_v0"

    proc_exec = _run_cli(
        *base_args,
        "authority-archive",
        "migrate",
        "--goal-id",
        goal_id,
        "--plan",
        str(plan_file),
        "--plan-sha256",
        plan_sha,
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert proc_exec.returncode == 0, proc_exec.stderr
    proc_replay = _run_cli(
        *base_args,
        "authority-archive",
        "migrate",
        "--goal-id",
        goal_id,
        "--plan",
        str(plan_file),
        "--plan-sha256",
        plan_sha,
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert proc_replay.returncode == 0, proc_replay.stderr
    assert _parse_single_line_json(proc_replay.stdout)["status"] == "already_applied"

    list_after = _parse_single_line_json(
        _run_cli(*base_args, "todo", "list", "--goal-id", goal_id, cwd=project_dir, home_dir=home_dir).stdout
    )
    assert list_after["authority_read"]["source_authority"] == "file_v0"
    assert list_after["authority_read"]["legacy_fallback_used"] is False
    assert len(list_after["todos"]) == 1
    assert list_after["todos"][0]["todo_id"] == todo_id
    assert "Migrate canonical SQLite authority cleanly 完整 🧭" in list_after["todos"][0]["text"]
