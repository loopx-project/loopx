from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from loopx.cli import build_parser, main
from loopx.cli_commands import support_control
from loopx.release_manifest import release_runtime_identity


class _CapabilitiesHandler(BaseHTTPRequestHandler):
    capabilities: dict[str, object] = {
        "ok": True,
        "schema_version": "loopx_chat_capabilities_v1",
        "runtime_identity": release_runtime_identity(),
    }

    def do_GET(self) -> None:
        body = json.dumps(self.capabilities).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None:
        pass


def _serve_capabilities(handler_cls: type[_CapabilitiesHandler] = _CapabilitiesHandler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _prepare_dashboard_runtime_fixture(tmp_path: Path) -> tuple[Path, Path, Path]:
    release_root = tmp_path / "release"
    scripts_dir = release_root / "scripts"
    dashboard_dir = release_root / "apps" / "presentation" / "dashboard"
    fake_bin = tmp_path / "bin"
    scripts_dir.mkdir(parents=True)
    (dashboard_dir / "node_modules" / ".bin").mkdir(parents=True)
    (dashboard_dir / "node_modules" / ".bin" / "vite").touch()
    fake_bin.mkdir()
    _copy_dashboard_launcher(scripts_dir)
    # This fixture isolates service error propagation; bundle integrity has its own suite.
    (scripts_dir / "chat_bundle.py").write_text("# frontend already qualified in fixture\n")
    for executable in (fake_bin / "node", fake_bin / "npm"):
        executable.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
        executable.chmod(0o755)
    return release_root, scripts_dir / "dashboard-dev.sh", fake_bin


def _write_logging_python_stub(path: Path, *, label: str) -> None:
    path.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "{label}:%s\\n" "$*" >> "$LOOPX_COMMAND_LOG"\n'
        "exit 0\n",
        encoding="utf-8",
    )
    path.chmod(0o755)


def _link_dashboard_shell_tools(bin_dir: Path) -> None:
    """Provide the launcher's shell utilities inside an isolated PATH."""
    for utility in ("bash", "dirname", "sort", "uname", "uniq"):
        executable = shutil.which(utility)
        assert executable is not None
        (bin_dir / utility).symlink_to(executable)


def _copy_dashboard_launcher(scripts_dir: Path) -> None:
    source_scripts = Path(__file__).resolve().parents[1] / "scripts"
    for name in ("dashboard-dev.sh", "loopx-python.sh"):
        shutil.copy2(source_scripts / name, scripts_dir / name)
    contract = Path("loopx/control_plane/runtime/node_version.ts")
    target = scripts_dir.parent / contract
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source_scripts.parent / contract, target)


def test_release_runtime_identity_uses_immutable_manifest_fields(tmp_path: Path) -> None:
    release_root = tmp_path / "release"
    release_root.mkdir()
    (release_root / "release.json").write_text(
        json.dumps(
            {
                "release_id": "20260821T164921Z",
                "package": {"version": "0.5.1"},
                "source": {"git_commit": "62647e2e299d"},
            }
        ),
        encoding="utf-8",
    )

    assert release_runtime_identity(release_root) == {
        "schema_version": "loopx_runtime_identity_v1",
        "package_version": "0.5.1",
        "release_id": "20260821T164921Z",
        "source_revision": "62647e2e299d",
    }


def test_dashboard_command_is_registered() -> None:
    try:
        args = build_parser().parse_args(["dashboard"])
    except SystemExit:
        pytest.fail("`loopx dashboard` must be a registered top-level command")

    assert args.command == "dashboard"


def test_chat_command_accepts_explicit_lark_cli_binary() -> None:
    args = build_parser().parse_args(["chat", "--lark-cli-bin", "custom-lark-cli"])

    assert args.lark_cli_bin == "custom-lark-cli"


def test_chat_command_can_request_managed_existing_service_replacement() -> None:
    args = build_parser().parse_args(["chat", "--replace-existing-loopx-chat"])

    assert args.replace_existing_loopx_chat is True


def test_chat_command_passes_explicit_lark_cli_binary_to_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(support_control, "serve_chat", lambda **kwargs: calls.append(kwargs))

    assert main(["chat", "--lark-cli-bin", "custom-lark-cli", "--no-open"]) == 0
    assert calls[0]["lark_cli_bin"] == "custom-lark-cli"


def test_chat_goal_subagent_configuration_is_default_off_and_explicitly_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(support_control, "serve_chat", lambda **kwargs: calls.append(kwargs))

    assert main(["chat", "--no-open"]) == 0
    assert calls[-1]["enable_goal_subagent_configuration"] is False

    assert main(["chat", "--enable-goal-subagent-configuration", "--no-open"]) == 0
    assert calls[-1]["enable_goal_subagent_configuration"] is True


def test_chat_command_replaces_existing_service_before_binding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[object] = []
    monkeypatch.setattr(
        support_control,
        "replace_existing_loopx_chat",
        lambda host, port: calls.append((host, port)),
    )
    monkeypatch.setattr(
        support_control,
        "serve_chat",
        lambda **_kwargs: calls.append("serve"),
    )

    assert main(["chat", "--replace-existing-loopx-chat", "--no-open"]) == 0
    assert calls == [("127.0.0.1", 8767), "serve"]


def test_macos_launchagent_passes_discovered_lark_cli_without_login_shell() -> None:
    script = (
        Path(__file__).resolve().parents[1] / "scripts" / "macos-dashboard-launchagent.sh"
    ).read_text(encoding="utf-8")

    assert "--lark-cli-bin" in script
    assert "resolve_lark_cli_command" in script
    assert "<string>-lc</string>" not in script
    assert script.count("<string>-c</string>") == 2
    assert 'codex_home_export=" export CODEX_HOME=' in script


def test_dashboard_command_defaults_to_deprecation_guidance_and_legacy_flag_runs_launcher(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    calls: list[dict[str, object]] = []

    def fake_launch_dashboard(**kwargs: object) -> int:
        calls.append(kwargs)
        return 23

    monkeypatch.setattr(
        support_control,
        "launch_dashboard",
        fake_launch_dashboard,
        raising=False,
    )
    monkeypatch.setattr(support_control, "_standalone_core", lambda: False)
    monkeypatch.setattr(support_control, "_workbench_bundle_installed", lambda: True)

    monkeypatch.delenv("LOOPX_REGISTRY", raising=False)
    assert main(["dashboard"]) == 1
    assert calls == []
    markdown_out = capsys.readouterr().out
    assert "# LoopX dashboard is deprecated" in markdown_out
    assert "loopx workbench start --with-core" in markdown_out
    assert "loopx dashboard --legacy" in markdown_out

    proj_dir = tmp_path / "demo-proj"
    proj_dir.mkdir()
    assert (
        main(
            [
                "dashboard",
                "--format",
                "json",
                "--goal-id",
                "demo-goal",
                "--scan-path",
                str(proj_dir),
                "--no-open",
            ]
        )
        == 1
    )
    assert calls == []
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["deprecated"] is True
    assert payload["started"] is False
    assert payload["error_code"] == "dashboard_deprecated"
    assert payload["workbench_cli_available"] is True
    assert payload["workbench_installed"] is True
    assert payload["workbench_workdir_compatible"] is True
    assert payload["focus_goal_hash"] == "#/goals/demo-goal/overview"
    assert f"loopx workbench start --with-core --workdir {proj_dir}" in str(
        payload["recommended_command"]
    )
    assert "--legacy" in str(payload["legacy_fallback_command"])
    assert "--goal-id demo-goal" in str(payload["legacy_fallback_command"])

    # Missing Workbench bundle still refuses legacy auto-launch and guides installation / --workbench-dir.
    monkeypatch.setattr(support_control, "_workbench_bundle_installed", lambda: False)
    assert main(["--format", "json", "dashboard"]) == 1
    missing_wb = json.loads(capsys.readouterr().out)
    assert missing_wb["workbench_cli_available"] is True
    assert missing_wb["workbench_installed"] is False
    assert "--workbench-dir" in str(missing_wb["next_action"])

    # Split standalone loopx-core + loopx-workspace guides to `loopx chat`.
    monkeypatch.setattr(support_control, "_standalone_core", lambda: True)
    monkeypatch.setattr(
        "loopx.python_install_owner.split_cli_compatibility_ready", lambda: False
    )
    assert main(["dashboard", "--format", "json", "--goal-id", "split-goal"]) == 1
    split_payload = json.loads(capsys.readouterr().out)
    assert split_payload["workbench_cli_available"] is False
    assert split_payload["recommended_command"] == "loopx chat --goal-id split-goal"
    assert calls == []

    # Explicit `--legacy` runs the legacy launcher emergency fallback.
    assert main(["dashboard", "--legacy"]) == 23
    assert len(calls) == 1


def test_dashboard_single_file_and_directory_migration_commands_execute_with_exact_scope(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    import shlex
    from loopx.control_plane.runtime.node_probe import node_typescript_flags, probe_node

    monkeypatch.delenv("LOOPX_REGISTRY", raising=False)
    monkeypatch.setattr(support_control, "_standalone_core", lambda: False)
    monkeypatch.setattr(support_control, "_workbench_bundle_installed", lambda: True)

    chat_calls: list[dict[str, object]] = []
    dash_calls: list[dict[str, object]] = []
    monkeypatch.setattr(support_control, "serve_chat", lambda **kwargs: chat_calls.append(kwargs))
    monkeypatch.setattr(
        support_control,
        "launch_dashboard",
        lambda **kwargs: dash_calls.append(kwargs) or 23,
        raising=False,
    )

    registry = tmp_path / "explicit-registry.json"
    registry.write_text('{"schema_version": "0.1", "goals": []}\n', encoding="utf-8")
    runtime_root = tmp_path / "explicit-runtime"
    runtime_root.mkdir()

    scan_container = tmp_path / "scan-container"
    scan_container.mkdir()
    notes_file = scan_container / "notes.txt"
    notes_file.write_text("public single-file scan target\n", encoding="utf-8")
    proj_dir = tmp_path / "valid-project-dir"
    proj_dir.mkdir()

    empty_cwd = tmp_path / "isolated-cwd"
    empty_cwd.mkdir()
    monkeypatch.chdir(empty_cwd)

    # 1. Single-file --scan-path must NOT be forwarded as `workbench start --workdir` or widened to parent.
    assert (
        main(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime_root),
                "dashboard",
                "--format",
                "json",
                "--goal-id",
                "file-goal",
                "--scan-path",
                str(notes_file),
                "--no-open",
            ]
        )
        == 1
    )
    file_payload = json.loads(capsys.readouterr().out)
    assert file_payload["workbench_workdir_compatible"] is False
    assert "--workdir" not in str(file_payload["recommended_command"])
    assert "workbench start" not in str(file_payload["recommended_command"])
    assert str(notes_file) in str(file_payload["file_check_command"])

    # Execute the suggested single-file recommended_command verbatim and verify exact file scope & sources.
    rec_file_tokens = shlex.split(str(file_payload["recommended_command"]))
    assert rec_file_tokens[0] == "loopx"
    assert main(rec_file_tokens[1:]) == 0
    assert len(chat_calls) == 1
    assert chat_calls[-1]["registry_path"] == registry
    assert chat_calls[-1]["runtime_root_override"] == str(runtime_root)
    assert chat_calls[-1]["goal_id"] == "file-goal"
    assert chat_calls[-1]["scan_roots"] == [notes_file]
    assert scan_container not in chat_calls[-1]["scan_roots"]

    # Execute the suggested legacy_fallback_command verbatim as well.
    legacy_file_tokens = shlex.split(str(file_payload["legacy_fallback_command"]))
    assert legacy_file_tokens[0] == "loopx"
    assert main(legacy_file_tokens[1:]) == 23
    assert len(dash_calls) == 1
    assert dash_calls[-1]["registry_path"] == registry
    assert dash_calls[-1]["runtime_root_override"] == str(runtime_root)
    assert dash_calls[-1]["scan_roots"] == [notes_file]

    # 2. Valid project directory --scan-path maps to `workbench start --with-core --workdir` with explicit sources.
    assert (
        main(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime_root),
                "dashboard",
                "--format",
                "json",
                "--scan-path",
                str(proj_dir),
            ]
        )
        == 1
    )
    dir_payload = json.loads(capsys.readouterr().out)
    assert dir_payload["workbench_workdir_compatible"] is True
    rec_dir_tokens = shlex.split(str(dir_payload["recommended_command"]))
    assert rec_dir_tokens[0] == "loopx"
    parsed_wb = build_parser().parse_args(rec_dir_tokens[1:])
    assert parsed_wb.command == "workbench"
    assert parsed_wb.workbench_action == "start"
    assert parsed_wb.with_core is True
    assert Path(parsed_wb.registry) == registry
    assert Path(parsed_wb.runtime_root) == runtime_root
    assert parsed_wb.workdir == [str(proj_dir.resolve())]

    # Validate against the real TypeScript `prepareLaunch` path validator using a minimal Workbench bundle stub.
    probe = probe_node()
    if probe.ready and probe.executable:
        import tempfile

        stub_app = tmp_path / "stub-workbench"
        (stub_app / "packages" / "daemon" / "dist").mkdir(parents=True)
        (stub_app / "packages" / "web" / "dist").mkdir(parents=True)
        (stub_app / "node_modules").mkdir(parents=True)
        (stub_app / "packages" / "daemon" / "package.json").write_text(
            '{"name": "stub-workbench-daemon", "type": "module"}\n',
            encoding="utf-8",
        )
        (stub_app / "packages" / "daemon" / "dist" / "index.js").write_text("export {};\n", encoding="utf-8")
        (stub_app / "packages" / "daemon" / "dist" / "workbench-lifecycle.js").write_text(
            "export const configuredOarSessionOwner = () => 'core';\n",
            encoding="utf-8",
        )
        (stub_app / "packages" / "daemon" / "dist" / "config.js").write_text(
            "export const adoptLegacyEnv = () => {};\n",
            encoding="utf-8",
        )
        (stub_app / "packages" / "web" / "dist" / "index.html").write_text("<!doctype html>\n", encoding="utf-8")
        repo_root = Path(__file__).resolve().parents[1]
        workbench_ts = repo_root / "loopx" / "control_plane" / "runtime" / "workbench.ts"
        script = (
            "import { pathToFileURL } from 'node:url';\n"
            "const mod = await import(pathToFileURL(process.env.WB_TS).href);\n"
            "const ok = await mod.prepareLaunch(process.env.WB_STATE, {\n"
            "  action: 'start',\n"
            "  appDir: process.env.WB_APP,\n"
            "  registry: process.env.WB_REG,\n"
            "  workdirs: [process.env.WB_DIR],\n"
            "  withCore: true,\n"
            "  sourceRoot: process.env.WB_ROOT,\n"
            "}, true);\n"
            "let fileRejected = false;\n"
            "try {\n"
            "  await mod.prepareLaunch(process.env.WB_STATE, {\n"
            "    action: 'start',\n"
            "    appDir: process.env.WB_APP,\n"
            "    workdirs: [process.env.WB_FILE],\n"
            "    sourceRoot: process.env.WB_ROOT,\n"
            "  }, false);\n"
            "} catch (err) {\n"
            "  fileRejected = String(err?.message || err).includes('project directory');\n"
            "}\n"
            "console.log(JSON.stringify({ coreScanRoots: ok.coreScanRoots, registry: ok.env.LOOPX_WORKBENCH_LOOPX_REGISTRY, fileRejected }));\n"
        )
        short_tmp_root = "/tmp" if Path("/tmp").is_dir() else None
        with tempfile.TemporaryDirectory(dir=short_tmp_root, prefix="lxwb-") as short_state:
            proc = subprocess.run(
                [
                    probe.executable,
                    "--no-warnings",
                    "--experimental-strip-types",
                    *node_typescript_flags(),
                    "--input-type=module",
                    "-e",
                    script,
                ],
                env={
                    **os.environ,
                    "WB_TS": str(workbench_ts),
                    "WB_STATE": short_state,
                    "WB_APP": str(stub_app),
                    "WB_REG": str(Path(parsed_wb.registry).resolve()),
                    "WB_DIR": parsed_wb.workdir[0],
                    "WB_FILE": str(notes_file),
                    "WB_ROOT": str(repo_root),
                },
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
        assert proc.returncode == 0, proc.stderr
        ts_result = json.loads(proc.stdout)
        assert ts_result["coreScanRoots"] == [str(proj_dir.resolve())]
        assert ts_result["registry"] == str(registry.resolve())
        assert ts_result["fileRejected"] is True


def test_dashboard_global_registry_explicit_scan_root_and_relative_file_parity(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    import shlex
    import tempfile
    from loopx.control_plane.runtime.node_probe import node_typescript_flags, probe_node

    monkeypatch.setattr(support_control, "_standalone_core", lambda: False)
    monkeypatch.setattr(support_control, "_workbench_bundle_installed", lambda: True)

    chat_calls: list[dict[str, object]] = []
    dash_calls: list[dict[str, object]] = []
    monkeypatch.setattr(support_control, "serve_chat", lambda **kwargs: chat_calls.append(kwargs))
    monkeypatch.setattr(
        support_control,
        "launch_dashboard",
        lambda **kwargs: dash_calls.append(kwargs) or 23,
        raising=False,
    )

    project_dir = tmp_path / "project-a"
    project_dir.mkdir()
    local_registry = project_dir / "local.json"
    local_registry.write_text('{"schema_version": "0.1", "goals": []}\n', encoding="utf-8")
    runtime_root = project_dir / "run"
    runtime_root.mkdir()
    global_registry = runtime_root / "registry.global.json"
    global_registry.write_text('{"schema_version": "0.1", "goals": []}\n', encoding="utf-8")

    # 1. LOOPX_REGISTRY + --global-registry AND explicit --registry + --global-registry both select registry.global.json,
    #    matching `--legacy` launch_dashboard and Node 24 workbench.ts prepareLaunch.
    monkeypatch.chdir(project_dir)
    monkeypatch.setenv("LOOPX_REGISTRY", str(local_registry))

    for extra_global in (
        ["--runtime-root", str(runtime_root)],
        ["--registry", str(local_registry), "--runtime-root", str(runtime_root)],
    ):
        assert (
            main(
                [
                    *extra_global,
                    "dashboard",
                    "--global-registry",
                    "--scan-path",
                    ".",
                    "--format",
                    "json",
                ]
            )
            == 1
        )
        global_payload = json.loads(capsys.readouterr().out)
        rec_tokens = shlex.split(str(global_payload["recommended_command"]))
        assert rec_tokens[0] == "loopx"
        parsed = build_parser().parse_args(rec_tokens[1:])
        assert Path(parsed.registry) == global_registry
        assert parsed.workdir == [str(project_dir.resolve())]

        assert (
            main(
                [
                    *extra_global,
                    "dashboard",
                    "--global-registry",
                    "--scan-path",
                    ".",
                    "--legacy",
                ]
            )
            == 23
        )
        assert dash_calls[-1]["registry_path"] == global_registry
        assert dash_calls[-1]["scan_roots"] == [project_dir]

    # Removing --global-registry selects the project registry (`local.json`) on both paths.
    assert (
        main(
            [
                "--runtime-root",
                str(runtime_root),
                "dashboard",
                "--scan-path",
                ".",
                "--format",
                "json",
            ]
        )
        == 1
    )
    local_payload = json.loads(capsys.readouterr().out)
    parsed_local = build_parser().parse_args(shlex.split(str(local_payload["recommended_command"]))[1:])
    assert Path(parsed_local.registry) == local_registry
    assert main(["--runtime-root", str(runtime_root), "dashboard", "--scan-path", ".", "--legacy"]) == 23
    assert dash_calls[-1]["registry_path"] == local_registry

    # 2. Explicit --scan-root (without --scan-path) is preserved as a Workbench --workdir, whereas
    #    omitting both --scan-path and --scan-root does NOT turn the default scan_root into a --workdir grant.
    monkeypatch.delenv("LOOPX_REGISTRY", raising=False)
    sub_scan_root = project_dir / "explicit-root"
    sub_scan_root.mkdir()
    assert (
        main(
            [
                "--registry",
                str(local_registry),
                "--runtime-root",
                str(runtime_root),
                "dashboard",
                "--scan-root",
                "./explicit-root",
                "--format",
                "json",
            ]
        )
        == 1
    )
    scan_root_payload = json.loads(capsys.readouterr().out)
    parsed_root_wb = build_parser().parse_args(shlex.split(str(scan_root_payload["recommended_command"]))[1:])
    assert parsed_root_wb.workdir == [str(sub_scan_root.resolve())]
    assert (
        main(
            [
                "--registry",
                str(local_registry),
                "--runtime-root",
                str(runtime_root),
                "dashboard",
                "--scan-root",
                "./explicit-root",
                "--legacy",
            ]
        )
        == 23
    )
    assert dash_calls[-1]["scan_roots"] == [sub_scan_root]

    assert main(["dashboard", "--format", "json"]) == 1
    default_root_payload = json.loads(capsys.readouterr().out)
    assert default_root_payload["recommended_command"] == "loopx workbench start --with-core"

    # 3. Relative single-file --scan-path in dir A stays pinned to A/notes.txt even when executed in dir B (which also has B/notes.txt).
    dir_a = tmp_path / "dir-a"
    dir_b = tmp_path / "dir-b"
    dir_a.mkdir()
    dir_b.mkdir()
    note_a = dir_a / "notes.txt"
    note_b = dir_b / "notes.txt"
    note_a.write_text("public note A\n", encoding="utf-8")
    note_b.write_text("other note B\n", encoding="utf-8")

    monkeypatch.chdir(dir_a)
    assert (
        main(
            [
                "--registry",
                str(local_registry),
                "--runtime-root",
                str(runtime_root),
                "dashboard",
                "--scan-path",
                "notes.txt",
                "--no-open",
                "--format",
                "json",
            ]
        )
        == 1
    )
    rel_file_payload = json.loads(capsys.readouterr().out)
    assert rel_file_payload["workbench_workdir_compatible"] is False

    # Move to dir_b (which has its own notes.txt) and execute the suggested commands verbatim.
    monkeypatch.chdir(dir_b)
    assert main(shlex.split(str(rel_file_payload["recommended_command"]))[1:]) == 0
    assert chat_calls[-1]["scan_roots"] == [note_a]
    assert note_b not in chat_calls[-1]["scan_roots"]
    assert dir_a not in chat_calls[-1]["scan_roots"]

    assert main(shlex.split(str(rel_file_payload["legacy_fallback_command"]))[1:]) == 23
    assert dash_calls[-1]["scan_roots"] == [note_a]

    # 4. Verify Node 24 TypeScript `prepareLaunch` selects registry.global.json even when LOOPX_REGISTRY=local.json is in env.
    probe = probe_node()
    if probe.ready and probe.executable:
        stub_app = tmp_path / "stub-wb-global"
        (stub_app / "packages" / "daemon" / "dist").mkdir(parents=True)
        (stub_app / "packages" / "web" / "dist").mkdir(parents=True)
        (stub_app / "node_modules").mkdir(parents=True)
        (stub_app / "packages" / "daemon" / "package.json").write_text(
            '{"name": "stub-workbench-daemon", "type": "module"}\n',
            encoding="utf-8",
        )
        (stub_app / "packages" / "daemon" / "dist" / "index.js").write_text("export {};\n", encoding="utf-8")
        (stub_app / "packages" / "daemon" / "dist" / "workbench-lifecycle.js").write_text(
            "export const configuredOarSessionOwner = () => 'core';\n",
            encoding="utf-8",
        )
        (stub_app / "packages" / "daemon" / "dist" / "config.js").write_text(
            "export const adoptLegacyEnv = () => {};\n",
            encoding="utf-8",
        )
        (stub_app / "packages" / "web" / "dist" / "index.html").write_text("<!doctype html>\n", encoding="utf-8")
        repo_root = Path(__file__).resolve().parents[1]
        workbench_ts = repo_root / "loopx" / "control_plane" / "runtime" / "workbench.ts"
        script = (
            "import { pathToFileURL } from 'node:url';\n"
            "const mod = await import(pathToFileURL(process.env.WB_TS).href);\n"
            "const globalLaunch = await mod.prepareLaunch(process.env.WB_STATE, {\n"
            "  action: 'start',\n"
            "  appDir: process.env.WB_APP,\n"
            "  registry: process.env.WB_GLOBAL_REG,\n"
            "  workdirs: [process.env.WB_SCAN_ROOT_DIR],\n"
            "  withCore: true,\n"
            "  sourceRoot: process.env.WB_ROOT,\n"
            "}, true);\n"
            "console.log(JSON.stringify({\n"
            "  registry: globalLaunch.env.LOOPX_WORKBENCH_LOOPX_REGISTRY,\n"
            "  coreScanRoots: globalLaunch.coreScanRoots,\n"
            "}));\n"
        )
        short_tmp_root = "/tmp" if Path("/tmp").is_dir() else None
        with tempfile.TemporaryDirectory(dir=short_tmp_root, prefix="lxwb-") as short_state:
            proc = subprocess.run(
                [
                    probe.executable,
                    "--no-warnings",
                    "--experimental-strip-types",
                    *node_typescript_flags(),
                    "--input-type=module",
                    "-e",
                    script,
                ],
                env={
                    **os.environ,
                    "LOOPX_REGISTRY": str(local_registry),
                    "WB_TS": str(workbench_ts),
                    "WB_STATE": short_state,
                    "WB_APP": str(stub_app),
                    "WB_GLOBAL_REG": str(Path(parsed.registry).resolve()),
                    "WB_SCAN_ROOT_DIR": parsed_root_wb.workdir[0],
                    "WB_ROOT": str(repo_root),
                },
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
        assert proc.returncode == 0, proc.stderr
        ts_global = json.loads(proc.stdout)
        assert ts_global["registry"] == str(global_registry.resolve())
        assert ts_global["coreScanRoots"] == [str(sub_scan_root.resolve())]


def test_dashboard_symlink_parent_traversal_preserves_target_for_scan_path_and_scan_root(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    import shlex
    import tempfile
    from loopx.control_plane.runtime.node_probe import node_typescript_flags, probe_node

    monkeypatch.delenv("LOOPX_REGISTRY", raising=False)
    monkeypatch.setattr(support_control, "_standalone_core", lambda: False)
    monkeypatch.setattr(support_control, "_workbench_bundle_installed", lambda: True)

    chat_calls: list[dict[str, object]] = []
    dash_calls: list[dict[str, object]] = []
    monkeypatch.setattr(support_control, "serve_chat", lambda **kwargs: chat_calls.append(kwargs))
    monkeypatch.setattr(
        support_control,
        "launch_dashboard",
        lambda **kwargs: dash_calls.append(kwargs) or 23,
        raising=False,
    )

    ws = tmp_path / "ws"
    (ws / "actual" / "child").mkdir(parents=True)
    actual_notes = ws / "actual" / "notes"
    actual_notes.write_text("public target file behind symlink parent\n", encoding="utf-8")
    colliding_notes_dir = ws / "notes"
    (colliding_notes_dir / ".local").mkdir(parents=True)
    (colliding_notes_dir / "decoy.txt").write_text(
        "ghp_" + ("A" * 36) + "\n",
        encoding="utf-8",
    )

    actual_proj = ws / "actual" / "proj"
    actual_proj.mkdir()
    colliding_proj_dir = ws / "proj"
    colliding_proj_dir.mkdir()

    view = ws / "view"
    try:
        view.symlink_to(ws / "actual" / "child", target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks are unavailable in this environment")

    registry = tmp_path / "reg.json"
    registry.write_text('{"schema_version": "0.1", "goals": []}\n', encoding="utf-8")
    runtime_root = tmp_path / "rt"
    runtime_root.mkdir()
    other_cwd = tmp_path / "other-cwd"
    (other_cwd / "notes").mkdir(parents=True)
    (other_cwd / "proj").mkdir(parents=True)

    # Positive control: scanning the colliding decoy `ws/notes` directory fails `loopx check`.
    assert (
        main(
            [
                "--format",
                "json",
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime_root),
                "check",
                "--scan-path",
                str(colliding_notes_dir),
            ]
        )
        == 1
    )
    capsys.readouterr()

    # 1. File target `view/../notes` via BOTH `--scan-path` and `--scan-root` must keep file identity (`actual/notes`)
    #    and never collapse lexically to the sibling `ws/notes` directory.
    for scan_flag in ("--scan-path", "--scan-root"):
        monkeypatch.chdir(ws)
        assert (
            main(
                [
                    "--registry",
                    str(registry),
                    "--runtime-root",
                    str(runtime_root),
                    "dashboard",
                    scan_flag,
                    "view/../notes",
                    "--no-open",
                    "--format",
                    "json",
                ]
            )
            == 1
        )
        file_payload = json.loads(capsys.readouterr().out)
        assert file_payload["workbench_workdir_compatible"] is False
        assert "--workdir" not in str(file_payload["recommended_command"])
        assert "workbench start" not in str(file_payload["recommended_command"])

        # Direct `--legacy` in `ws` preserves `actual/notes` file identity.
        assert (
            main(
                [
                    "--registry",
                    str(registry),
                    "--runtime-root",
                    str(runtime_root),
                    "dashboard",
                    scan_flag,
                    "view/../notes",
                    "--legacy",
                ]
            )
            == 23
        )
        assert len(dash_calls[-1]["scan_roots"]) == 1
        assert os.path.samefile(dash_calls[-1]["scan_roots"][0], actual_notes)
        assert not os.path.samefile(dash_calls[-1]["scan_roots"][0], colliding_notes_dir)

        # Execute recommended Chat, boundary check, and legacy fallback commands from `other_cwd`.
        monkeypatch.chdir(other_cwd)
        assert main(shlex.split(str(file_payload["recommended_command"]))[1:]) == 0
        assert len(chat_calls[-1]["scan_roots"]) == 1
        assert os.path.samefile(chat_calls[-1]["scan_roots"][0], actual_notes)
        assert not os.path.samefile(chat_calls[-1]["scan_roots"][0], colliding_notes_dir)

        check_tokens = shlex.split(str(file_payload["file_check_command"]))
        assert check_tokens[0] == "loopx"
        assert main(["--format", "json", *check_tokens[1:]]) == 0
        check_out = json.loads(capsys.readouterr().out)
        assert check_out["ok"] is True

        assert main(shlex.split(str(file_payload["legacy_fallback_command"]))[1:]) == 23
        assert len(dash_calls[-1]["scan_roots"]) == 1
        assert os.path.samefile(dash_calls[-1]["scan_roots"][0], actual_notes)
        assert not os.path.samefile(dash_calls[-1]["scan_roots"][0], colliding_notes_dir)

    # 2. Directory target `view/../proj` via BOTH `--scan-path` and `--scan-root` resolves to `actual/proj`
    #    (never `ws/proj`) in migration `--workdir`, real TypeScript `prepareLaunch`, and `--legacy`.
    raw_workdir_arg: str | None = None
    for scan_flag in ("--scan-path", "--scan-root"):
        monkeypatch.chdir(ws)
        assert (
            main(
                [
                    "--registry",
                    str(registry),
                    "--runtime-root",
                    str(runtime_root),
                    "dashboard",
                    scan_flag,
                    "view/../proj",
                    "--format",
                    "json",
                ]
            )
            == 1
        )
        dir_payload = json.loads(capsys.readouterr().out)
        assert dir_payload["workbench_workdir_compatible"] is True

        assert (
            main(
                [
                    "--registry",
                    str(registry),
                    "--runtime-root",
                    str(runtime_root),
                    "dashboard",
                    scan_flag,
                    "view/../proj",
                    "--legacy",
                ]
            )
            == 23
        )
        assert len(dash_calls[-1]["scan_roots"]) == 1
        assert os.path.samefile(dash_calls[-1]["scan_roots"][0], actual_proj)
        assert not os.path.samefile(dash_calls[-1]["scan_roots"][0], colliding_proj_dir)

        monkeypatch.chdir(other_cwd)
        rec_tokens = shlex.split(str(dir_payload["recommended_command"]))
        raw_workdir_arg = rec_tokens[rec_tokens.index("--workdir") + 1]
        parsed_wb = build_parser().parse_args(rec_tokens[1:])
        assert len(parsed_wb.workdir) == 1
        assert os.path.samefile(parsed_wb.workdir[0], actual_proj)
        assert not os.path.samefile(parsed_wb.workdir[0], colliding_proj_dir)

    probe = probe_node()
    if probe.ready and probe.executable and raw_workdir_arg is not None:
        stub_app = tmp_path / "stub-wb-symlink"
        (stub_app / "packages" / "daemon" / "dist").mkdir(parents=True)
        (stub_app / "packages" / "web" / "dist").mkdir(parents=True)
        (stub_app / "node_modules").mkdir(parents=True)
        (stub_app / "packages" / "daemon" / "package.json").write_text(
            '{"name": "stub-workbench-daemon", "type": "module"}\n',
            encoding="utf-8",
        )
        (stub_app / "packages" / "daemon" / "dist" / "index.js").write_text("export {};\n", encoding="utf-8")
        (stub_app / "packages" / "daemon" / "dist" / "workbench-lifecycle.js").write_text(
            "export const configuredOarSessionOwner = () => 'core';\n",
            encoding="utf-8",
        )
        (stub_app / "packages" / "daemon" / "dist" / "config.js").write_text(
            "export const adoptLegacyEnv = () => {};\n",
            encoding="utf-8",
        )
        (stub_app / "packages" / "web" / "dist" / "index.html").write_text("<!doctype html>\n", encoding="utf-8")
        repo_root = Path(__file__).resolve().parents[1]
        workbench_ts = repo_root / "loopx" / "control_plane" / "runtime" / "workbench.ts"
        script = (
            "import { pathToFileURL } from 'node:url';\n"
            "const mod = await import(pathToFileURL(process.env.WB_TS).href);\n"
            "const launch = await mod.prepareLaunch(process.env.WB_STATE, {\n"
            "  action: 'start',\n"
            "  appDir: process.env.WB_APP,\n"
            "  registry: process.env.WB_REG,\n"
            "  workdirs: [process.env.WB_RAW_WORKDIR],\n"
            "  withCore: true,\n"
            "  sourceRoot: process.env.WB_ROOT,\n"
            "}, true);\n"
            "console.log(JSON.stringify({ coreScanRoots: launch.coreScanRoots }));\n"
        )
        short_tmp_root = "/tmp" if Path("/tmp").is_dir() else None
        with tempfile.TemporaryDirectory(dir=short_tmp_root, prefix="lxwb-") as short_state:
            proc = subprocess.run(
                [
                    probe.executable,
                    "--no-warnings",
                    "--experimental-strip-types",
                    *node_typescript_flags(),
                    "--input-type=module",
                    "-e",
                    script,
                ],
                cwd=other_cwd,
                env={
                    **os.environ,
                    "WB_TS": str(workbench_ts),
                    "WB_STATE": short_state,
                    "WB_APP": str(stub_app),
                    "WB_REG": str(registry.resolve()),
                    "WB_RAW_WORKDIR": raw_workdir_arg,
                    "WB_ROOT": str(repo_root),
                },
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
        assert proc.returncode == 0, proc.stderr
        ts_launch = json.loads(proc.stdout)
        assert ts_launch["coreScanRoots"] == [str(actual_proj.resolve())]


def test_dashboard_goal_subagent_configuration_is_default_off_and_explicitly_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        support_control,
        "launch_dashboard",
        lambda **kwargs: calls.append(kwargs) or 0,
    )

    assert main(["dashboard", "--legacy", "--no-open"]) == 0
    assert calls[-1]["enable_goal_subagent_configuration"] is False

    assert (
        main(
            [
                "dashboard",
                "--legacy",
                "--enable-goal-subagent-configuration",
                "--no-open",
            ]
        )
        == 0
    )
    assert calls[-1]["enable_goal_subagent_configuration"] is True


def test_launch_dashboard_in_installed_mode_serves_packaged_chat(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from loopx.dashboard_launcher import launch_dashboard

    # Point release root to an empty directory without scripts/dashboard-dev.sh (simulating installed wheel site-packages)
    monkeypatch.setenv("LOOPX_RELEASE_ROOT", str(tmp_path))
    monkeypatch.setattr(
        "loopx.dashboard_launcher._probe_existing_chat",
        lambda _host, _port, **_kwargs: "unavailable",
    )

    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        "loopx.chat.server.serve_chat",
        lambda **kwargs: calls.append(kwargs),
    )

    # Launch dashboard should invoke serve_chat using packaged web bundle
    result = launch_dashboard(open_browser=False, port=49_123)
    assert result == 0
    assert len(calls) == 1
    assert calls[0]["open_browser"] is False
    assert calls[0]["port"] == 49_123
    assert (Path(str(calls[0]["assets_dir"])) / "index.html").is_file()


def test_probe_existing_chat_accepts_exact_loopx_fingerprint() -> None:
    from loopx.dashboard_launcher import _probe_existing_chat

    server, thread = _serve_capabilities()
    try:
        assert _probe_existing_chat("127.0.0.1", server.server_address[1]) == "matching"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_probe_legacy_chat_falls_back_once_and_keeps_capability_checks():
    from loopx.dashboard_launcher import _probe_existing_chat
    paths = []
    class Legacy(_CapabilitiesHandler):
        def do_GET(self):
            paths.append(self.path)
            if self.path == "/api/chat/readiness":
                self.send_response(404)
                self.end_headers()
            else:
                super().do_GET()
    server, thread = _serve_capabilities(Legacy)
    try:
        assert _probe_existing_chat("127.0.0.1", server.server_port) == "matching"
        assert paths == ["/api/chat/readiness", "/api/chat/capabilities"]
        paths.clear()
        assert _probe_existing_chat("127.0.0.1", server.server_port,
            goal_subagent_configuration_enabled=False) == "matching"
        assert paths == ["/api/chat/capabilities"]
    finally:
        server.shutdown()
        thread.join(5)
        server.server_close()


@pytest.mark.parametrize(
    ("capability", "requested"),
    [(None, True), ("preview_locked", False)],
)
def test_probe_existing_chat_rejects_goal_subagent_gate_mismatch(
    capability: str | None,
    requested: bool,
) -> None:
    from loopx.dashboard_launcher import _probe_existing_chat

    class _GateCapabilitiesHandler(_CapabilitiesHandler):
        capabilities = {
            **_CapabilitiesHandler.capabilities,
            **(
                {"goal_subagent_configuration": capability}
                if capability is not None
                else {}
            ),
        }

    server, thread = _serve_capabilities(_GateCapabilitiesHandler)
    try:
        assert (
            _probe_existing_chat(
                "127.0.0.1",
                server.server_address[1],
                goal_subagent_configuration_enabled=requested,
            )
            == "configuration_mismatch"
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_probe_existing_chat_rejects_unknown_capability_schema() -> None:
    from loopx.dashboard_launcher import _probe_existing_chat

    class _UnknownCapabilitiesHandler(_CapabilitiesHandler):
        capabilities = {"ok": True, "schema_version": "loopx_chat_capabilities_v0"}

    server, thread = _serve_capabilities(_UnknownCapabilitiesHandler)
    try:
        assert _probe_existing_chat("127.0.0.1", server.server_address[1]) == "foreign"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_probe_existing_chat_rejects_stale_runtime_identity() -> None:
    from loopx.dashboard_launcher import _probe_existing_chat

    class _StaleCapabilitiesHandler(_CapabilitiesHandler):
        capabilities = {
            "ok": True,
            "schema_version": "loopx_chat_capabilities_v1",
            "runtime_identity": {
                "schema_version": "loopx_runtime_identity_v1",
                "package_version": "0.5.0",
                "release_id": "old-release",
                "source_revision": "old-revision",
            },
        }

    server, thread = _serve_capabilities(_StaleCapabilitiesHandler)
    try:
        assert _probe_existing_chat("127.0.0.1", server.server_address[1]) == "stale"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_probe_existing_chat_fences_two_wheels_with_the_same_version(monkeypatch: pytest.MonkeyPatch) -> None:
    from loopx import dashboard_launcher

    expected = {"schema_version": "loopx_runtime_identity_v1", "package_version": "1.2.4",
                "release_id": None, "source_revision": None, "package_fingerprint": "sha256:new"}
    monkeypatch.setattr(dashboard_launcher, "release_runtime_identity", lambda _root: expected)
    class Handler(_CapabilitiesHandler):
        capabilities = {"ok": True, "schema_version": "loopx_chat_capabilities_v1",
                        "runtime_identity": {**expected, "package_fingerprint": "sha256:old"}}
    server, thread = _serve_capabilities(Handler)
    try:
        assert dashboard_launcher._probe_existing_chat("127.0.0.1", server.server_address[1]) == "stale"
        Handler.capabilities["runtime_identity"] = expected
        assert dashboard_launcher._probe_existing_chat("127.0.0.1", server.server_address[1]) == "matching"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_probe_existing_chat_defers_timeout_to_server_bind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx import dashboard_launcher

    class _TimingOutConnection:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def request(self, *_args: object, **_kwargs: object) -> None:
            raise TimeoutError("timed out")

        def close(self) -> None:
            pass

    monkeypatch.setattr(
        dashboard_launcher.http.client,
        "HTTPConnection",
        _TimingOutConnection,
    )

    assert dashboard_launcher._probe_existing_chat("127.0.0.1", 8767) == "unavailable"


def test_replace_existing_loopx_chat_stops_one_verified_listener(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx import dashboard_launcher

    listener_reads = iter([[4321], []])
    killed: list[tuple[int, signal.Signals]] = []
    monkeypatch.setattr(dashboard_launcher, "_probe_existing_chat", lambda _host, _port, **_kwargs: "stale")
    monkeypatch.setattr(dashboard_launcher, "_listener_pids", lambda _port: next(listener_reads))
    monkeypatch.setattr(dashboard_launcher, "_is_same_user_loopx_chat_process", lambda pid: pid == 4321)
    monkeypatch.setattr(dashboard_launcher.os, "kill", lambda pid, sig: killed.append((pid, sig)))

    assert dashboard_launcher.replace_existing_loopx_chat("127.0.0.1", 8767) == "stale"
    assert killed == [(4321, signal.SIGTERM)]


def test_replace_existing_loopx_chat_leaves_foreign_listener_untouched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx import dashboard_launcher

    killed: list[tuple[int, signal.Signals]] = []
    monkeypatch.setattr(dashboard_launcher, "_probe_existing_chat", lambda _host, _port, **_kwargs: "foreign")
    monkeypatch.setattr(dashboard_launcher.os, "kill", lambda pid, sig: killed.append((pid, sig)))

    with pytest.raises(RuntimeError, match="unverified service"):
        dashboard_launcher.replace_existing_loopx_chat("127.0.0.1", 8767)

    assert killed == []


def test_replace_existing_loopx_chat_rejects_non_loopback_before_process_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx import dashboard_launcher

    probed: list[tuple[str, int]] = []
    monkeypatch.setattr(
        dashboard_launcher,
        "_probe_existing_chat",
        lambda host, port, **_kwargs: probed.append((host, port)) or "stale",
    )

    with pytest.raises(ValueError, match="explicit loopback"):
        dashboard_launcher.replace_existing_loopx_chat("example.com", 8767)

    assert probed == []


def test_replace_existing_loopx_chat_rejects_unverified_same_port_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx import dashboard_launcher

    killed: list[tuple[int, signal.Signals]] = []
    monkeypatch.setattr(dashboard_launcher, "_probe_existing_chat", lambda _host, _port, **_kwargs: "stale")
    monkeypatch.setattr(dashboard_launcher, "_listener_pids", lambda _port: [4321])
    monkeypatch.setattr(dashboard_launcher, "_is_same_user_loopx_chat_process", lambda _pid: False)
    monkeypatch.setattr(dashboard_launcher.os, "kill", lambda pid, sig: killed.append((pid, sig)))

    with pytest.raises(RuntimeError, match="same-user LoopX Chat"):
        dashboard_launcher.replace_existing_loopx_chat("127.0.0.1", 8767)

    assert killed == []


def test_launch_dashboard_reuses_existing_matching_chat_service(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from loopx.dashboard_launcher import launch_dashboard

    monkeypatch.setenv("LOOPX_RELEASE_ROOT", str(tmp_path))
    monkeypatch.setattr(
        "loopx.dashboard_launcher._probe_existing_chat",
        lambda _host, _port, **_kwargs: "matching",
    )
    opened: list[str] = []
    monkeypatch.setattr("loopx.dashboard_launcher.webbrowser.open", opened.append)
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        "loopx.chat.server.serve_chat",
        lambda **kwargs: calls.append(kwargs),
    )

    result = launch_dashboard(open_browser=True, goal_id="demo-goal")

    assert result == 0
    assert calls == []
    assert opened == ["http://127.0.0.1:8767/chat/?goalId=demo-goal"]


@pytest.mark.parametrize(
    ("service", "error"),
    [("foreign", "not LoopX Chat"), ("stale", "different installed runtime")],
)
def test_launch_dashboard_rejects_incompatible_chat_service(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    service: str,
    error: str,
) -> None:
    from loopx.dashboard_launcher import launch_dashboard

    monkeypatch.setenv("LOOPX_RELEASE_ROOT", str(tmp_path))
    monkeypatch.setattr(
        "loopx.dashboard_launcher._probe_existing_chat",
        lambda _host, _port, **_kwargs: service,
    )

    with pytest.raises(RuntimeError, match=error):
        launch_dashboard(open_browser=False)


def test_serve_status_still_returns_success_when_server_stops_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        support_control,
        "serve_status",
        lambda **kwargs: calls.append(kwargs),
    )

    assert main(["serve-status"]) == 0
    assert calls[-1]["enable_goal_subagent_configuration"] is False

    assert main(["serve-status", "--enable-goal-subagent-configuration"]) == 0
    assert calls[-1]["enable_goal_subagent_configuration"] is True


def test_dashboard_launcher_installs_missing_frontend_dependencies(
    tmp_path: Path,
) -> None:
    release_root = tmp_path / "release"
    scripts_dir = release_root / "scripts"
    dashboard_dir = release_root / "apps" / "presentation" / "dashboard"
    fake_bin = tmp_path / "bin"
    scripts_dir.mkdir(parents=True)
    dashboard_dir.mkdir(parents=True)
    fake_bin.mkdir()
    _copy_dashboard_launcher(scripts_dir)

    npm_log = tmp_path / "npm.log"
    python_stub = fake_bin / "python3.13"
    python_stub.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    node_stub = fake_bin / "node"
    node_stub.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    npm_stub = fake_bin / "npm"
    npm_stub.write_text(
        "#!/usr/bin/env bash\n"
        'printf "%s\\n" "$*" >> "$LOOPX_NPM_LOG"\n'
        'if [[ "$1" == "ci" ]]; then\n'
        "  mkdir -p node_modules/.bin\n"
        "  touch node_modules/.bin/vite\n"
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    for executable in (python_stub, node_stub, npm_stub):
        executable.chmod(0o755)

    completed = subprocess.run(
        ["bash", str(scripts_dir / "dashboard-dev.sh")],
        cwd=release_root,
        env={
            **os.environ,
            "PATH": f"{fake_bin}:/usr/bin:/bin",
            "LOOPX_NPM_LOG": str(npm_log),
            "LOOPX_PYTHON": str(python_stub),
        },
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert npm_log.read_text(encoding="utf-8").splitlines() == [
        "ci",
        "run dev:web",
    ]


@pytest.mark.parametrize(
    "configured_via",
    ["environment", "installer_record", "repository_venv"],
)
def test_dashboard_launcher_honors_configured_python_runtime(
    tmp_path: Path,
    configured_via: str,
) -> None:
    release_root = tmp_path / "release"
    scripts_dir = release_root / "scripts"
    dashboard_dir = release_root / "apps" / "presentation" / "dashboard"
    fake_bin = tmp_path / "bin"
    scripts_dir.mkdir(parents=True)
    (dashboard_dir / "node_modules" / ".bin").mkdir(parents=True)
    (dashboard_dir / "node_modules" / ".bin" / "vite").touch()
    fake_bin.mkdir()
    _copy_dashboard_launcher(scripts_dir)

    python_log = tmp_path / "python.log"
    configured_python = (
        release_root / ".venv/bin/python"
        if configured_via == "repository_venv"
        else tmp_path / "configured-python"
    )
    configured_python.parent.mkdir(parents=True, exist_ok=True)
    configured_python.write_text(
        "#!/usr/bin/env bash\n"
        'printf "%s\\n" "$*" >> "$LOOPX_PYTHON_LOG"\n'
        "exit 0\n",
        encoding="utf-8",
    )
    configured_python.chmod(0o755)
    (fake_bin / "node").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    (fake_bin / "npm").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    for executable in (fake_bin / "node", fake_bin / "npm"):
        executable.chmod(0o755)

    env = {
        **os.environ,
        "PATH": f"{fake_bin}:/usr/bin:/bin",
        "LOOPX_PYTHON_LOG": str(python_log),
    }
    # Exercise each selection route without an ambient explicit override.
    env.pop("LOOPX_PYTHON", None)
    if configured_via == "environment":
        env["LOOPX_PYTHON"] = str(configured_python)
    elif configured_via == "installer_record":
        (release_root / ".loopx-python").write_text(
            f"{configured_python}\n",
            encoding="utf-8",
        )

    completed = subprocess.run(
        ["bash", str(scripts_dir / "dashboard-dev.sh")],
        cwd=release_root,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert f"Using LoopX Python: {configured_python}" in completed.stdout
    commands = python_log.read_text(encoding="utf-8")
    assert "serve-status" not in commands
    assert "-m loopx.cli chat" in commands


def test_dashboard_launcher_preserves_early_service_error_context(
    tmp_path: Path,
) -> None:
    release_root, dashboard_script, fake_bin = _prepare_dashboard_runtime_fixture(
        tmp_path
    )
    python_wrapper = tmp_path / "python-wrapper"
    python_wrapper.write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "$1" == "-m" && "$*" == *" chat "* ]]; then\n'
        '  echo "distinct chat startup failure" >&2\n'
        "  exit 42\n"
        "fi\n"
        f'exec "{sys.executable}" "$@"\n',
        encoding="utf-8",
    )
    python_wrapper.chmod(0o755)

    started_at = time.monotonic()
    completed = subprocess.run(
        ["bash", str(dashboard_script)],
        cwd=release_root,
        env={
            **os.environ,
            "PATH": f"{fake_bin}:/usr/bin:/bin",
            "LOOPX_PYTHON": str(python_wrapper),
        },
        text=True,
        capture_output=True,
        check=False,
        timeout=5,
    )
    elapsed = time.monotonic() - started_at

    assert completed.returncode == 1
    assert elapsed < 5
    assert "distinct chat startup failure" in completed.stderr
    assert (
        "LoopX Chat service exited before it became ready (exit status 42)."
        in completed.stderr
    )
    assert "The original service error output is shown above." in completed.stderr


def test_dashboard_launcher_selects_a_compatible_nvm_node(
    tmp_path: Path,
) -> None:
    release_root = tmp_path / "release"
    scripts_dir = release_root / "scripts"
    dashboard_dir = release_root / "apps" / "presentation" / "dashboard"
    fake_bin = tmp_path / "bin"
    nvm_bin = tmp_path / "nvm" / "versions" / "node" / "v22.22.2" / "bin"
    scripts_dir.mkdir(parents=True)
    dashboard_dir.mkdir(parents=True)
    fake_bin.mkdir()
    nvm_bin.mkdir(parents=True)
    _copy_dashboard_launcher(scripts_dir)

    npm_log = tmp_path / "npm.log"
    (fake_bin / "python3.13").write_text(
        "#!/usr/bin/env bash\nexit 0\n",
        encoding="utf-8",
    )
    (fake_bin / "node").write_text(
        "#!/usr/bin/env bash\nexit 1\n",
        encoding="utf-8",
    )
    (fake_bin / "npm").write_text(
        "#!/usr/bin/env bash\nexit 1\n",
        encoding="utf-8",
    )
    (nvm_bin / "node").write_text(
        "#!/usr/bin/env bash\nexit 0\n",
        encoding="utf-8",
    )
    (nvm_bin / "npm").write_text(
        "#!/usr/bin/env bash\n"
        'printf "%s\\n" "$*" >> "$LOOPX_NPM_LOG"\n'
        'if [[ "$1" == "ci" ]]; then\n'
        "  mkdir -p node_modules/.bin\n"
        "  touch node_modules/.bin/vite\n"
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    for executable in (*fake_bin.iterdir(), *nvm_bin.iterdir()):
        executable.chmod(0o755)

    completed = subprocess.run(
        ["bash", str(scripts_dir / "dashboard-dev.sh")],
        cwd=release_root,
        env={
            **os.environ,
            "PATH": f"{fake_bin}:/usr/bin:/bin",
            "NVM_DIR": str(tmp_path / "nvm"),
            "LOOPX_PYTHON": str(fake_bin / "python3.13"),
            "LOOPX_NPM_LOG": str(npm_log),
        },
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert "Using compatible Node.js from" in completed.stdout
    assert npm_log.read_text(encoding="utf-8").splitlines() == [
        "ci",
        "run dev:web",
    ]


def test_dashboard_launcher_prefers_explicit_loopx_python(
    tmp_path: Path,
) -> None:
    release_root, dashboard_script, fake_bin = _prepare_dashboard_runtime_fixture(
        tmp_path
    )
    configured_python = tmp_path / "configured-python"
    recorded_python = tmp_path / "recorded-python"

    command_log = tmp_path / "commands.log"
    for executable, label in (
        (configured_python, "configured"),
        (recorded_python, "recorded"),
    ):
        _write_logging_python_stub(executable, label=label)
    (release_root / ".loopx-python").write_text(
        f"{recorded_python}\n",
        encoding="utf-8",
    )

    completed = subprocess.run(
        ["bash", str(dashboard_script)],
        cwd=release_root,
        env={
            **os.environ,
            "PATH": f"{fake_bin}:/usr/bin:/bin",
            "LOOPX_COMMAND_LOG": str(command_log),
            "LOOPX_PYTHON": str(configured_python),
        },
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert f"Using LoopX Python: {configured_python}" in completed.stdout
    commands = command_log.read_text(encoding="utf-8")
    assert "serve-status" not in commands
    assert "configured:-m loopx.cli chat" in commands
    assert "recorded:" not in commands


def test_dashboard_launcher_uses_installer_recorded_python(
    tmp_path: Path,
) -> None:
    release_root, dashboard_script, fake_bin = _prepare_dashboard_runtime_fixture(
        tmp_path
    )
    recorded_python = tmp_path / "recorded-python"

    command_log = tmp_path / "commands.log"
    _write_logging_python_stub(recorded_python, label="recorded")
    (release_root / ".loopx-python").write_text(
        f"{recorded_python}\n",
        encoding="utf-8",
    )

    env = {
        **os.environ,
        "PATH": f"{fake_bin}:/usr/bin:/bin",
        "LOOPX_COMMAND_LOG": str(command_log),
    }
    env.pop("LOOPX_PYTHON", None)
    completed = subprocess.run(
        ["bash", str(dashboard_script)],
        cwd=release_root,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert f"Using LoopX Python: {recorded_python}" in completed.stdout
    commands = command_log.read_text(encoding="utf-8")
    assert "serve-status" not in commands
    assert "recorded:-m loopx.cli chat" in commands


def test_dashboard_launcher_ignores_stale_recorded_python(
    tmp_path: Path,
) -> None:
    release_root, dashboard_script, fake_bin = _prepare_dashboard_runtime_fixture(
        tmp_path
    )
    _link_dashboard_shell_tools(fake_bin)
    discovered_python = fake_bin / "python3.13"

    command_log = tmp_path / "commands.log"
    _write_logging_python_stub(discovered_python, label="discovered")
    (release_root / ".loopx-python").write_text(
        f"{tmp_path / 'missing-python'}\n",
        encoding="utf-8",
    )

    env = {
        **os.environ,
        "PATH": str(fake_bin),
        "LOOPX_COMMAND_LOG": str(command_log),
    }
    env.pop("LOOPX_PYTHON", None)
    completed = subprocess.run(
        ["bash", str(dashboard_script)],
        cwd=release_root,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert "Ignoring non-functional Python recorded in .loopx-python" in (
        completed.stderr
    )
    commands = command_log.read_text(encoding="utf-8")
    assert "serve-status" not in commands
    assert "discovered:-m loopx.cli chat" in commands


def test_dashboard_launcher_discovers_agent_bins_outside_restricted_path(
    tmp_path: Path,
) -> None:
    release_root = tmp_path / "release"
    scripts_dir = release_root / "scripts"
    dashboard_dir = release_root / "apps" / "presentation" / "dashboard"
    fake_bin = tmp_path / "bin"
    home = tmp_path / "home"
    npm_global = home / ".npm-global" / "bin"
    nvm_bin = home / ".nvm" / "versions" / "node" / "v22.22.2" / "bin"
    scripts_dir.mkdir(parents=True)
    dashboard_dir.mkdir(parents=True)
    fake_bin.mkdir()
    npm_global.mkdir(parents=True)
    nvm_bin.mkdir(parents=True)
    _link_dashboard_shell_tools(fake_bin)
    _copy_dashboard_launcher(scripts_dir)
    (dashboard_dir / "node_modules" / ".bin").mkdir(parents=True)
    (dashboard_dir / "node_modules" / ".bin" / "vite").touch()

    command_log = tmp_path / "commands.log"
    (fake_bin / "python3.13").write_text(
        "#!/usr/bin/env bash\n"
        'printf "%s\\n" "$*" >> "$LOOPX_COMMAND_LOG"\n'
        "exit 0\n",
        encoding="utf-8",
    )
    (fake_bin / "node").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    (fake_bin / "npm").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    (npm_global / "codex").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    (nvm_bin / "claude").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    (nvm_bin / "lark-cli").write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "$1" == "--version" ]]; then printf "%s\\n" "lark-cli 1.2.3"; fi\n'
        "exit 0\n",
        encoding="utf-8",
    )
    for executable in (
        fake_bin / "python3.13",
        fake_bin / "node",
        fake_bin / "npm",
        npm_global / "codex",
        nvm_bin / "claude",
        nvm_bin / "lark-cli",
    ):
        executable.chmod(0o755)

    completed = subprocess.run(
        ["bash", str(scripts_dir / "dashboard-dev.sh")],
        cwd=release_root,
        env={
            **os.environ,
            "HOME": str(home),
            "PATH": str(fake_bin),
            "NVM_DIR": str(home / ".nvm"),
            "NVM_BIN": str(nvm_bin),
            "LOOPX_PYTHON": str(fake_bin / "python3.13"),
            "LOOPX_COMMAND_LOG": str(command_log),
        },
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert f"Codex={npm_global / 'codex'}" in completed.stdout
    assert f"Claude Code={nvm_bin / 'claude'}" in completed.stdout
    commands = command_log.read_text(encoding="utf-8")
    assert f"--codex-bin {npm_global / 'codex'}" in commands
    assert f"--claude-bin {nvm_bin / 'claude'}" in commands
    assert f"--lark-cli-bin {nvm_bin / 'lark-cli'}" in commands


def test_dashboard_launcher_selects_highest_semantic_nvm_lark_cli(
    tmp_path: Path,
) -> None:
    release_root = tmp_path / "release"
    scripts_dir = release_root / "scripts"
    dashboard_dir = release_root / "apps" / "presentation" / "dashboard"
    fake_bin = tmp_path / "bin"
    home = tmp_path / "home"
    low_bin = home / ".nvm" / "versions" / "node" / "v22.9.99" / "bin"
    high_bin = home / ".nvm" / "versions" / "node" / "v22.12.10" / "bin"
    scripts_dir.mkdir(parents=True)
    dashboard_dir.mkdir(parents=True)
    fake_bin.mkdir()
    low_bin.mkdir(parents=True)
    high_bin.mkdir(parents=True)
    _copy_dashboard_launcher(scripts_dir)
    (dashboard_dir / "node_modules" / ".bin").mkdir(parents=True)
    (dashboard_dir / "node_modules" / ".bin" / "vite").touch()

    command_log = tmp_path / "commands.log"
    (fake_bin / "python3.13").write_text(
        "#!/usr/bin/env bash\n"
        'printf "%s\\n" "$*" >> "$LOOPX_COMMAND_LOG"\n'
        "exit 0\n",
        encoding="utf-8",
    )
    (fake_bin / "node").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    (fake_bin / "npm").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    for lark_cli in (low_bin / "lark-cli", high_bin / "lark-cli"):
        lark_cli.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    for executable in (
        fake_bin / "python3.13",
        fake_bin / "node",
        fake_bin / "npm",
        low_bin / "lark-cli",
        high_bin / "lark-cli",
    ):
        executable.chmod(0o755)

    completed = subprocess.run(
        ["bash", str(scripts_dir / "dashboard-dev.sh")],
        cwd=release_root,
        env={
            **os.environ,
            "HOME": str(home),
            "PATH": f"{fake_bin}:/usr/bin:/bin",
            "NVM_DIR": str(home / ".nvm"),
            "NVM_BIN": "",
            "LOOPX_PYTHON": str(fake_bin / "python3.13"),
            "LOOPX_COMMAND_LOG": str(command_log),
        },
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    commands = command_log.read_text(encoding="utf-8")
    assert f"--lark-cli-bin {high_bin / 'lark-cli'}" in commands
    assert f"--lark-cli-bin {low_bin / 'lark-cli'}" not in commands


def test_dashboard_command_in_installed_mode_resolves_packaged_web_bundle(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("LOOPX_RELEASE_ROOT", str(tmp_path))
    monkeypatch.setattr(
        "loopx.dashboard_launcher._probe_existing_chat",
        lambda *args, **kwargs: "unavailable",
    )
    served: list[dict[str, object]] = []

    monkeypatch.setattr(
        "loopx.chat.server.serve_chat",
        lambda **kwargs: served.append(kwargs),
    )

    exit_code = main(["dashboard", "--legacy", "--host", "127.0.0.1", "--port", "8791", "--no-open"])
    assert exit_code == 0
    assert len(served) == 1
    assert served[0]["host"] == "127.0.0.1"
    assert served[0]["port"] == 8791
    assert served[0]["open_browser"] is False
    assert (Path(str(served[0]["assets_dir"])) / "index.html").is_file()


@pytest.mark.parametrize(
    ("command", "target", "argv"),
    [
        ("chat", "serve_chat", ["chat", "--no-open"]),
        ("dashboard", "launch_dashboard", ["dashboard", "--legacy"]),
        ("serve-status", "serve_status", ["serve-status"]),
    ],
)
def test_local_service_start_failure_keeps_its_error_in_markdown(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: str,
    target: str,
    argv: list[str],
) -> None:
    def fail(**_kwargs: object) -> None:
        raise RuntimeError("Chat bundle is missing; run npm run build:chat")

    monkeypatch.setattr(support_control, target, fail, raising=False)

    assert main(argv) == 1
    output = capsys.readouterr().out
    assert output.startswith(f"# LoopX {command} could not start")
    assert "- error: Chat bundle is missing; run npm run build:chat" in output
    # A failed start has no status projection to render.
    assert "- goals: `None`" not in output


def test_chat_start_failure_markdown_names_the_next_action(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail(**_kwargs: object) -> None:
        raise RuntimeError("Codex app-server is unavailable")

    monkeypatch.setattr(support_control, "serve_chat", fail)

    assert main(["chat", "--no-open"]) == 1
    assert "- next action: Resolve the reported local host capability, then retry loopx chat." in capsys.readouterr().out

    assert main(["--format", "json", "chat", "--no-open"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_version"] == "loopx_chat_start_v0"
    assert payload["error"] == "Codex app-server is unavailable"


def test_dashboard_migration_command_preserves_runtime_root_override_into_managed_core_chat(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    import shlex
    import socket
    import tempfile
    from types import SimpleNamespace
    from loopx.cli import build_parser
    from loopx.cli_commands import workbench as wb_cmd
    from loopx.cli_commands.support_control_chat import chat_server_options
    from loopx.cli_runtime import parse_cli_args, resolve_cli_registry
    from loopx.control_plane.runtime.node_probe import node_typescript_flags, probe_node
    from loopx.paths import effective_runtime_root

    probe = probe_node()
    if not (probe.ready and probe.executable):
        pytest.skip("Node.js 24.21.0+ is required to exercise workbench.ts managed Core spawn")

    monkeypatch.delenv("LOOPX_REGISTRY", raising=False)
    monkeypatch.setattr(support_control, "_standalone_core", lambda: False)
    monkeypatch.setattr(support_control, "_workbench_bundle_installed", lambda: True)

    dir_a = tmp_path / "dir-a"
    project_dir = dir_a / "project"
    project_dir.mkdir(parents=True)
    runtime_a = tmp_path / "runtime-a"
    runtime_b = tmp_path / "runtime-b"
    runtime_a.mkdir()
    runtime_b.mkdir()
    registry = tmp_path / "reg.json"
    registry.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "common_runtime_root": str(runtime_b),
                "goals": [],
            }
        )
        + "\n",
        encoding="utf-8",
    )

    monkeypatch.chdir(dir_a)
    assert (
        main(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime_a),
                "dashboard",
                "--scan-path",
                "./project",
                "--format",
                "json",
            ]
        )
        == 1
    )
    deprecation = json.loads(capsys.readouterr().out)
    assert deprecation["workbench_workdir_compatible"] is True

    other_cwd = tmp_path / "empty-cwd"
    other_cwd.mkdir()
    monkeypatch.chdir(other_cwd)

    captured_requests: list[dict[str, object]] = []

    real_run = subprocess.run

    def capture_wb_request(cmd, **kwargs):
        if "input" not in kwargs:
            return real_run(cmd, **kwargs)
        captured_requests.append(json.loads(kwargs["input"]))
        return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "state": "running"}))

    monkeypatch.setattr(wb_cmd.subprocess, "run", capture_wb_request)
    rec_tokens = shlex.split(str(deprecation["recommended_command"]))
    assert rec_tokens[0] == "loopx"
    assert main(rec_tokens[1:]) == 0
    monkeypatch.setattr(wb_cmd.subprocess, "run", real_run)
    capsys.readouterr()
    assert len(captured_requests) == 1
    wb_request = dict(captured_requests[0])
    assert wb_request["registry"] == str(registry.resolve())
    assert wb_request["runtimeRoot"] == str(runtime_a.resolve())

    stub_app = tmp_path / "stub-wb-app"
    (stub_app / "packages" / "daemon" / "dist").mkdir(parents=True)
    (stub_app / "packages" / "web" / "dist").mkdir(parents=True)
    (stub_app / "node_modules").mkdir(parents=True)
    (stub_app / "packages" / "daemon" / "package.json").write_text(
        '{"name": "stub-workbench-daemon", "type": "module"}\n',
        encoding="utf-8",
    )
    (stub_app / "packages" / "daemon" / "dist" / "index.js").write_text("export {};\n", encoding="utf-8")
    (stub_app / "packages" / "daemon" / "dist" / "workbench-lifecycle.js").write_text(
        "export const configuredOarSessionOwner = () => 'core';\n",
        encoding="utf-8",
    )
    (stub_app / "packages" / "daemon" / "dist" / "config.js").write_text(
        "export const adoptLegacyEnv = () => {};\n",
        encoding="utf-8",
    )
    (stub_app / "packages" / "web" / "dist" / "index.html").write_text("<!doctype html>\n", encoding="utf-8")

    captured_spawn = tmp_path / "captured-core-spawn.json"
    fake_python = tmp_path / "fake-python"
    fake_python.write_text(
        f"#!{probe.executable}\n"
        "const { writeFileSync } = require('node:fs');\n"
        f"writeFileSync({json.dumps(str(captured_spawn))}, JSON.stringify({{\n"
        "  argv: process.argv.slice(2),\n"
        "  loopx_registry: process.env.LOOPX_REGISTRY ?? null,\n"
        "}));\n"
        "process.exit(1);\n",
        encoding="utf-8",
    )
    fake_python.chmod(0o700)

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        unused_core_port = sock.getsockname()[1]

    repo_root = Path(__file__).resolve().parents[1]
    workbench_entry = repo_root / "loopx" / "control_plane" / "runtime" / "workbench.ts"
    short_tmp_root = "/tmp" if Path("/tmp").is_dir() else None
    with tempfile.TemporaryDirectory(dir=short_tmp_root, prefix="lxwb-") as short_state:
        wb_request.update(
            {
                "stateDir": short_state,
                "appDir": str(stub_app),
                "pythonExecutable": str(fake_python),
                "corePort": unused_core_port,
            }
        )
        proc = subprocess.run(
            [
                probe.executable,
                "--no-warnings",
                "--experimental-strip-types",
                *node_typescript_flags(),
                str(workbench_entry),
            ],
            input=json.dumps(wb_request),
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    assert proc.returncode == 1
    assert captured_spawn.is_file(), proc.stdout + proc.stderr
    spawn_data = json.loads(captured_spawn.read_text(encoding="utf-8"))
    spawn_argv = list(spawn_data["argv"])
    assert spawn_argv[:2] == ["-m", "loopx.entrypoint"]
    cli_argv = spawn_argv[2:]

    if spawn_data["loopx_registry"] is not None:
        monkeypatch.setenv("LOOPX_REGISTRY", str(spawn_data["loopx_registry"]))
    else:
        monkeypatch.delenv("LOOPX_REGISTRY", raising=False)
    parsed_args = parse_cli_args(build_parser(), cli_argv)
    resolved_reg, _ = resolve_cli_registry(parsed_args, cli_argv)
    chat_opts = chat_server_options(parsed_args, registry_path=resolved_reg)
    assert Path(chat_opts["registry_path"]).resolve() == registry.resolve()
    assert chat_opts["runtime_root_override"] == str(runtime_a.resolve())
    assert (
        effective_runtime_root(chat_opts["registry_path"], chat_opts["runtime_root_override"]).resolve()
        == runtime_a.resolve()
    )
    assert effective_runtime_root(chat_opts["registry_path"], None).resolve() == runtime_b.resolve()
    assert [p.resolve() for p in chat_opts["scan_roots"]] == [project_dir.resolve()]


@pytest.mark.parametrize("spaced_name", [" notes.txt", "notes.txt "])
@pytest.mark.parametrize("scan_flag", ["--scan-path", "--scan-root"])
def test_dashboard_whitespace_filenames_stay_pinned_to_original_file_across_cwds(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    spaced_name: str,
    scan_flag: str,
) -> None:
    import shlex

    monkeypatch.delenv("LOOPX_REGISTRY", raising=False)
    monkeypatch.setattr(support_control, "_standalone_core", lambda: False)
    monkeypatch.setattr(support_control, "_workbench_bundle_installed", lambda: True)

    chat_calls: list[dict[str, object]] = []
    dash_calls: list[dict[str, object]] = []
    monkeypatch.setattr(support_control, "serve_chat", lambda **kwargs: chat_calls.append(kwargs))
    monkeypatch.setattr(
        support_control,
        "launch_dashboard",
        lambda **kwargs: dash_calls.append(kwargs) or 23,
        raising=False,
    )

    dir_a = tmp_path / "dir-a"
    dir_b = tmp_path / "dir-b"
    dir_a.mkdir()
    dir_b.mkdir()
    clean_file_a = dir_a / spaced_name
    clean_file_a.write_text("public single-file note in dir A\n", encoding="utf-8")

    colliding_dir_b = dir_b / spaced_name
    colliding_dir_b.mkdir()
    (colliding_dir_b / "secret.txt").write_text("ghp_" + ("A" * 36) + "\n", encoding="utf-8")

    registry = tmp_path / "reg.json"
    registry.write_text('{"schema_version": "0.1", "goals": []}\n', encoding="utf-8")
    runtime_root = tmp_path / "rt"
    runtime_root.mkdir()

    # Positive control: scanning the colliding directory in dir_b fails `loopx check`.
    assert (
        main(
            [
                "--format",
                "json",
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime_root),
                "check",
                "--scan-path",
                str(colliding_dir_b),
            ]
        )
        == 1
    )
    capsys.readouterr()

    monkeypatch.chdir(dir_a)
    assert (
        main(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime_root),
                "dashboard",
                scan_flag,
                spaced_name,
                "--no-open",
                "--format",
                "json",
            ]
        )
        == 1
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["workbench_workdir_compatible"] is False
    assert "file_check_command" in payload

    # Switch to dir_b (where `spaced_name` is a secret-containing directory!) and execute all 3 commands.
    monkeypatch.chdir(dir_b)

    assert main(shlex.split(str(payload["recommended_command"]))[1:]) == 0
    assert chat_calls[-1]["scan_roots"] == [clean_file_a]
    assert clean_file_a.is_file()
    assert colliding_dir_b not in chat_calls[-1]["scan_roots"]

    assert main(["--format", "json", *shlex.split(str(payload["file_check_command"]))[1:]]) == 0
    check_payload = json.loads(capsys.readouterr().out)
    assert check_payload["ok"] is True

    assert main(shlex.split(str(payload["legacy_fallback_command"]))[1:]) == 23
    assert dash_calls[-1]["scan_roots"] == [clean_file_a]

    # Leading/trailing-space directories also stay rejected for Workbench `--workdir` while anchored to dir_a.
    spaced_dir_name = " proj" if spaced_name.startswith(" ") else "proj "
    spaced_dir_a = dir_a / spaced_dir_name
    spaced_dir_a.mkdir()
    (dir_b / spaced_dir_name).mkdir()
    monkeypatch.chdir(dir_a)
    assert (
        main(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime_root),
                "dashboard",
                scan_flag,
                spaced_dir_name,
                "--no-open",
                "--format",
                "json",
            ]
        )
        == 1
    )
    dir_payload = json.loads(capsys.readouterr().out)
    assert dir_payload["workbench_workdir_compatible"] is False
    monkeypatch.chdir(dir_b)
    assert main(shlex.split(str(dir_payload["recommended_command"]))[1:]) == 0
    assert chat_calls[-1]["scan_roots"] == [spaced_dir_a]
