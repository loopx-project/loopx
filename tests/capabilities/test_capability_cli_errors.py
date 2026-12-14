from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


def _run_cli(
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "loopx.cli", "--format", "json", *args],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _write_external_capability_fixture(base: Path) -> tuple[Path, Path]:
    script = base / "provider.py"
    script.write_text(
        "\n".join(
            [
                "import json, sys",
                "if '--doctor' in sys.argv:",
                "    print(json.dumps({'ok': True, 'schema_version': 'demo_ext_v0', 'status': 'ready'}))",
                "    raise SystemExit(0)",
                "print(json.dumps({'ok': True, 'schema_version': 'demo_ext_v0'}))",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    manifest = base / "loopx-extension.toml"
    manifest.write_text(
        "\n".join(
            [
                'schema_version = "loopx_extension_manifest_v0"',
                'id = "demo-project-cap-ext"',
                'version = "0.1.0"',
                'requires_loopx_api = ">=1,<2"',
                "permissions = []",
                "",
                "[runtime]",
                'protocol = "demo_ext_v0"',
                f'entrypoint = "{sys.executable}"',
                f'args = ["{script}"]',
                'doctor_args = ["--doctor"]',
                "required_permissions = []",
                "timeout_seconds = 10",
                "",
                "[[provides]]",
                'id = "demo-project-cap"',
                'kind = "requirement_delivery"',
                'title = "Demo project capability"',
                'status = "active-preview"',
                'user_value = "Observe a project-anchored external capability."',
                'next_real_step = "List and inspect the capability through LoopX."',
                'real_world_anchor = "A synthetic project extension service."',
                'entry_command = "loopx capability invoke"',
                'visibility = "public"',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return script, manifest


def test_capability_list_and_show_anchor_project_common_runtime_root_from_external_cwd(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    registry = project / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_text(
        json.dumps({"common_runtime_root": ".proj-runtime", "goals": []}),
        encoding="utf-8",
    )
    external_cwd = tmp_path / "elsewhere"
    external_cwd.mkdir()
    _, manifest = _write_external_capability_fixture(tmp_path)

    installed = _run_cli(
        [
            "--registry",
            str(registry),
            "extension",
            "install",
            "--manifest",
            str(manifest),
            "--execute",
        ],
        cwd=external_cwd,
    )
    assert installed.returncode == 0, installed.stderr
    enabled = _run_cli(
        [
            "--registry",
            str(registry),
            "extension",
            "enable",
            "demo-project-cap-ext",
            "--execute",
        ],
        cwd=external_cwd,
    )
    assert enabled.returncode == 0, enabled.stderr

    listed = _run_cli(
        ["--registry", str(registry), "capability", "list"],
        cwd=external_cwd,
    )
    assert listed.returncode == 0, listed.stderr
    catalog = json.loads(listed.stdout)
    ids = [item["id"] for item in catalog["capabilities"]]
    assert "demo-project-cap" in ids
    assert not (external_cwd / ".proj-runtime").exists()

    shown = _run_cli(
        ["--registry", str(registry), "capability", "show", "demo-project-cap"],
        cwd=external_cwd,
    )
    assert shown.returncode == 0, shown.stderr
    detail = json.loads(shown.stdout)
    assert detail["capability"]["id"] == "demo-project-cap"
    assert not (external_cwd / ".proj-runtime").exists()


def test_capability_list_relative_runtime_root_skips_broken_registry_and_anchors(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    registry = project / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_text("{not json", encoding="utf-8")
    external_cwd = tmp_path / "elsewhere"
    external_cwd.mkdir()
    _, manifest = _write_external_capability_fixture(tmp_path)

    installed = _run_cli(
        [
            "--runtime-root",
            str(project / ".explicit-runtime"),
            "extension",
            "install",
            "--manifest",
            str(manifest),
            "--execute",
        ],
        cwd=external_cwd,
    )
    assert installed.returncode == 0, installed.stderr
    enabled = _run_cli(
        [
            "--runtime-root",
            str(project / ".explicit-runtime"),
            "extension",
            "enable",
            "demo-project-cap-ext",
            "--execute",
        ],
        cwd=external_cwd,
    )
    assert enabled.returncode == 0, enabled.stderr

    listed = _run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            ".explicit-runtime",
            "capability",
            "list",
        ],
        cwd=external_cwd,
    )
    assert listed.returncode == 0, listed.stderr
    catalog = json.loads(listed.stdout)
    ids = [item["id"] for item in catalog["capabilities"]]
    assert "demo-project-cap" in ids
    assert not (external_cwd / ".explicit-runtime").exists()


@pytest.mark.parametrize(
    "cli_args",
    [
        ["--runtime-root", "", "capability", "list"],
        ["--runtime-root", "   ", "capability", "list"],
        ["--runtime-root", "", "capability", "show", "benchmark-toolkit"],
        ["--runtime-root", "   ", "capability", "show", "benchmark-toolkit"],
    ],
)
def test_capability_list_and_show_reject_blank_runtime_root_fail_closed(
    tmp_path: Path,
    cli_args: list[str],
) -> None:
    completed = _run_cli(cli_args, cwd=tmp_path)
    assert completed.returncode == 2, completed.stderr
    assert "Traceback" not in completed.stderr
    assert "--runtime-root" in completed.stderr


def test_capability_inspect_rejects_blank_runtime_root_fail_closed(
    tmp_path: Path,
) -> None:
    for blank in ("", "   "):
        completed = _run_cli(
            [
                "--runtime-root",
                blank,
                "capability",
                "inspect",
                "--goal-id",
                "g1",
            ],
            cwd=tmp_path,
        )
        assert completed.returncode == 2, completed.stderr
        assert "Traceback" not in completed.stderr
        payload = json.loads(completed.stdout)
        assert payload["ok"] is False
        assert payload["read_only"] is True
        assert "--runtime-root" in payload["error"]


@pytest.mark.parametrize(
    ("cli_args", "expected_substring"),
    [
        (
            [
                "capability",
                "bind",
                "demo-cap",
                "--goal-id",
                "g1",
                "--operation",
                "ping",
                "--state-file",
                "",
            ],
            "--state-file",
        ),
        (
            [
                "capability",
                "bind",
                "demo-cap",
                "--goal-id",
                "g1",
                "--operation",
                "ping",
                "--state-file",
                "   ",
            ],
            "--state-file",
        ),
        (
            [
                "--runtime-root",
                "   ",
                "capability",
                "bind",
                "demo-cap",
                "--goal-id",
                "g1",
                "--operation",
                "ping",
            ],
            "--runtime-root",
        ),
        (
            [
                "capability",
                "invoke",
                "demo-cap",
                "--operation",
                "ping",
                "--goal-binding-json",
                "",
                "--input-json",
                "input.json",
            ],
            "external capability Goal binding",
        ),
        (
            [
                "capability",
                "invoke",
                "demo-cap",
                "--operation",
                "ping",
                "--goal-id",
                "g1",
                "--input-json",
                "   ",
            ],
            "external capability provider input",
        ),
    ],
)
def test_capability_bind_and_invoke_reject_blank_paths_fail_closed(
    tmp_path: Path,
    cli_args: list[str],
    expected_substring: str,
) -> None:
    (tmp_path / "input.json").write_text("{}", encoding="utf-8")
    runtime_root = tmp_path / "runtime"
    prefix = [] if "--runtime-root" in cli_args else ["--runtime-root", str(runtime_root)]
    completed = _run_cli([*prefix, *cli_args], cwd=tmp_path)
    assert completed.returncode == 2, completed.stderr
    assert "Traceback" not in completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["ok"] is False
    assert payload["schema_version"] == "loopx_external_domain_capability_error_v0"
    assert payload["status"] == "invalid_request"
    assert expected_substring in payload["error"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX ~user home lookup raises RuntimeError")
def test_capability_cli_handles_home_expansion_and_missing_user_fail_closed(
    tmp_path: Path,
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"goals": []}), encoding="utf-8")
    registry_bytes_before = registry.read_bytes()
    env = {**os.environ, "HOME": str(fake_home)}

    listed_ok = _run_cli(
        ["--registry", str(registry), "--runtime-root", "~/runtime", "capability", "list"],
        cwd=tmp_path,
        env=env,
    )
    assert listed_ok.returncode == 0, listed_ok.stderr
    assert "capabilities" in json.loads(listed_ok.stdout)

    bad_list = _run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            "~loopx-missing-account/rt",
            "capability",
            "list",
        ],
        cwd=tmp_path,
        env=env,
    )
    assert bad_list.returncode == 2, bad_list.stderr
    assert "Traceback" not in bad_list.stderr
    assert "--runtime-root" in bad_list.stderr

    bad_inspect = _run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            "~loopx-missing-account/rt",
            "capability",
            "inspect",
            "--goal-id",
            "g1",
        ],
        cwd=tmp_path,
        env=env,
    )
    assert bad_inspect.returncode == 2, bad_inspect.stderr
    assert "Traceback" not in bad_inspect.stderr
    inspect_payload = json.loads(bad_inspect.stdout)
    assert inspect_payload["ok"] is False
    assert "--runtime-root" in inspect_payload["error"]

    for cli_args, expected in (
        (
            [
                "--registry",
                str(registry),
                "--runtime-root",
                "~/runtime",
                "capability",
                "bind",
                "demo-cap",
                "--goal-id",
                "g1",
                "--operation",
                "ping",
                "--state-file",
                "~loopx-missing-account/state.json",
            ],
            "--state-file",
        ),
        (
            [
                "--registry",
                str(registry),
                "--runtime-root",
                "~/runtime",
                "capability",
                "invoke",
                "demo-cap",
                "--operation",
                "ping",
                "--goal-id",
                "g1",
                "--input-json",
                "~loopx-missing-account/in.json",
            ],
            "external capability provider input",
        ),
        (
            [
                "--registry",
                str(registry),
                "--runtime-root",
                "~/runtime",
                "capability",
                "invoke",
                "demo-cap",
                "--operation",
                "ping",
                "--goal-binding-json",
                "~loopx-missing-account/bind.json",
                "--input-json",
                "input.json",
            ],
            "external capability Goal binding",
        ),
    ):
        completed = _run_cli(cli_args, cwd=tmp_path, env=env)
        assert completed.returncode == 2, completed.stderr
        assert "Traceback" not in completed.stderr
        payload = json.loads(completed.stdout)
        assert payload["ok"] is False
        assert payload["schema_version"] == "loopx_external_domain_capability_error_v0"
        assert expected in payload["error"]

    assert registry.read_bytes() == registry_bytes_before

    bad_registry = tmp_path / "bad_common_root_registry.json"
    bad_registry.write_text(
        json.dumps({"common_runtime_root": "~loopx-missing-account/rt", "goals": []}),
        encoding="utf-8",
    )
    bad_common = _run_cli(
        ["--registry", str(bad_registry), "capability", "show", "benchmark-toolkit"],
        cwd=tmp_path,
        env=env,
    )
    assert bad_common.returncode == 2, bad_common.stderr
    assert "Traceback" not in bad_common.stderr
    assert "common_runtime_root" in bad_common.stderr
