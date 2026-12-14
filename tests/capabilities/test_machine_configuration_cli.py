from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest


def _run_machine_config_cli(
    *args: str, cwd: Path
) -> tuple[int, dict[str, Any], str]:
    completed = subprocess.run(
        [sys.executable, "-m", "loopx.cli", "--format", "json", *args],
        cwd=cwd,
        text=True,
        capture_output=True,
        check=False,
    )
    assert "Traceback" not in completed.stderr, completed.stderr
    payload = json.loads(completed.stdout)
    return completed.returncode, payload, completed.stderr


def test_describe_succeeds_even_when_registry_is_malformed_or_unreadable(
    tmp_path: Path,
) -> None:
    malformed = tmp_path / "bad_registry.json"
    malformed.write_text("{not valid json", encoding="utf-8")
    unreadable_dir = tmp_path / "registry_dir"
    unreadable_dir.mkdir()

    for registry_path in (malformed, unreadable_dir):
        code, payload, _ = _run_machine_config_cli(
            "--registry", str(registry_path), "machine-config", "describe",
            cwd=tmp_path,
        )
        assert code == 0
        assert payload["ok"] is True
        assert isinstance(payload["namespaces"], list)
        assert any(
            item["namespace"] == "context_delivery"
            for item in payload["namespaces"]
        )


def test_explicit_runtime_root_skips_corrupt_registry_and_anchors_relative_override(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    registry = project / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_text("{corrupt", encoding="utf-8")
    outside_cwd = tmp_path / "outside"
    outside_cwd.mkdir()

    explicit_runtime = tmp_path / "explicit-runtime"
    code, payload, _ = _run_machine_config_cli(
        "--registry", str(registry),
        "--runtime-root", str(explicit_runtime),
        "machine-config", "inspect",
        cwd=outside_cwd,
    )
    assert code == 0
    assert payload["ok"] is True
    assert payload["status"] == "absent"

    # Relative --runtime-root anchors to the registry's project root without
    # parsing the corrupt registry file or touching outside_cwd.
    anchored_store = project / "custom-rt" / "machine" / "configuration.json"
    anchored_store.parent.mkdir(parents=True)
    anchored_store.write_text(
        json.dumps(
            {
                "schema_version": "loopx_machine_configuration_v0",
                "namespaces": {
                    "context_delivery": {
                        "schema_version": "context_delivery_machine_defaults_v0",
                        "mode": "on",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    code, payload, _ = _run_machine_config_cli(
        "--registry", str(registry),
        "--runtime-root", "custom-rt",
        "machine-config", "inspect",
        cwd=outside_cwd,
    )
    assert code == 0
    assert payload["ok"] is True
    assert payload["status"] == "configured"
    assert (
        payload["machine_configuration"]["namespaces"]["context_delivery"]["mode"]
        == "on"
    )
    assert not (outside_cwd / "custom-rt").exists()


@pytest.mark.parametrize(
    "subcommand_args",
    [
        ("inspect",),
        ("credential", "status"),
    ],
)
def test_corrupt_or_unreadable_registry_returns_structured_error_without_traceback(
    tmp_path: Path, subcommand_args: tuple[str, ...]
) -> None:
    malformed = tmp_path / "bad_registry.json"
    malformed.write_text("{not valid json", encoding="utf-8")
    unreadable_dir = tmp_path / "registry_dir"
    unreadable_dir.mkdir()

    for registry_path in (malformed, unreadable_dir):
        code, payload, _ = _run_machine_config_cli(
            "--registry", str(registry_path), "machine-config", *subcommand_args,
            cwd=tmp_path,
        )
        assert code == 2
        assert payload["ok"] is False
        assert payload["schema_version"] == "machine_configuration_error_v0"
        assert payload["status"] == "invalid_request"
        assert payload["error"]


def test_blank_runtime_root_fails_closed_without_creating_whitespace_dir(
    tmp_path: Path,
) -> None:
    registry = tmp_path / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_text(json.dumps({"goals": []}), encoding="utf-8")

    code, payload, _ = _run_machine_config_cli(
        "--registry", str(registry),
        "--runtime-root", "   ",
        "machine-config", "inspect",
        cwd=tmp_path,
    )
    assert code == 2
    assert payload["ok"] is False
    assert payload["schema_version"] == "machine_configuration_error_v0"
    assert payload["status"] == "invalid_request"
    assert "--runtime-root must not be blank" in payload["error"]
    assert not (tmp_path / "   ").exists()


@pytest.mark.parametrize("blank_value", ["", "   "])
def test_blank_config_json_fails_closed_for_preview_and_credential_set(
    tmp_path: Path, blank_value: str
) -> None:
    runtime_root = tmp_path / "runtime"
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"goals": []}), encoding="utf-8")

    for subcommand_args in (
        ("preview", "--config-json", blank_value),
        ("credential", "set", "--config-json", blank_value),
    ):
        code, payload, _ = _run_machine_config_cli(
            "--registry", str(registry),
            "--runtime-root", str(runtime_root),
            "machine-config", *subcommand_args,
            cwd=tmp_path,
        )
        assert code == 2
        assert payload["ok"] is False
        assert payload["schema_version"] == "machine_configuration_error_v0"
        assert payload["status"] == "invalid_request"
        assert "--config-json must not be blank" in payload["error"]


def test_empty_namespace_fails_closed_in_preview_instead_of_falling_through(
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "runtime"
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"goals": []}), encoding="utf-8")
    config_file = tmp_path / "config.json"
    config_file.write_text(
        json.dumps(
            {
                "schema_version": "loopx_machine_configuration_v0",
                "namespaces": {
                    "context_delivery": {
                        "schema_version": "context_delivery_machine_defaults_v0",
                        "mode": "on",
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    code, payload, _ = _run_machine_config_cli(
        "--registry", str(registry),
        "--runtime-root", str(runtime_root),
        "machine-config", "preview",
        "--namespace", "",
        "--config-json", str(config_file),
        cwd=tmp_path,
    )
    assert code == 2
    assert payload["ok"] is False
    assert payload["schema_version"] == "machine_configuration_error_v0"
    assert payload["status"] == "invalid_request"
    assert "namespace" in payload["error"]


def test_relative_common_runtime_root_anchors_to_registry_project_root_from_outside_cwd(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    registry = project / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_text(
        json.dumps({"common_runtime_root": ".loopx/runtime", "goals": []}),
        encoding="utf-8",
    )
    store = project / ".loopx" / "runtime" / "machine" / "configuration.json"
    store.parent.mkdir(parents=True)
    store.write_text(
        json.dumps(
            {
                "schema_version": "loopx_machine_configuration_v0",
                "namespaces": {
                    "context_delivery": {
                        "schema_version": "context_delivery_machine_defaults_v0",
                        "mode": "off",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    outside_cwd = tmp_path / "outside"
    outside_cwd.mkdir()

    code, payload, _ = _run_machine_config_cli(
        "--registry", str(registry),
        "machine-config", "inspect",
        cwd=outside_cwd,
    )
    assert code == 0
    assert payload["ok"] is True
    assert payload["status"] == "configured"
    assert (
        payload["machine_configuration"]["namespaces"]["context_delivery"]["mode"]
        == "off"
    )
    assert not (outside_cwd / ".loopx").exists()
