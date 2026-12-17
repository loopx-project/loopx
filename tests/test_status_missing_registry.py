"""A missing registry is an empty workspace only where the caller says so."""

from __future__ import annotations

import argparse
import http.client
import json
from pathlib import Path
import threading
from unittest import mock

from loopx.cli_commands.support_control import handle_support_control_command
from loopx.status import collect_status
from loopx.status_server import (
    DEFAULT_CONFIGURE_GOAL_APPLY_PATH,
    DEFAULT_CONFIGURE_GOAL_DRY_RUN_PATH,
    DEFAULT_REWARD_APPEND_PATH,
    DEFAULT_REWARD_DRY_RUN_PATH,
    DEFAULT_STATUS_PATH,
    StatusHTTPServer,
    StatusRequestHandler,
)


def _collect(tmp_path: Path, **overrides):
    return collect_status(
        registry_path=tmp_path / ".loopx" / "registry.json",
        runtime_root_override=str(tmp_path / "runtime"),
        limit=5,
        **overrides,
    )


def _start_status_server(
    registry_path: Path,
    runtime_root: Path,
    *,
    allow_missing_registry: bool,
) -> tuple[StatusHTTPServer, threading.Thread]:
    server = StatusHTTPServer(("127.0.0.1", 0), StatusRequestHandler)
    server.registry_path = registry_path
    server.runtime_root_override = str(runtime_root)
    server.scan_roots = []
    server.limit = 5
    server.status_path = DEFAULT_STATUS_PATH
    server.reward_dry_run_path = DEFAULT_REWARD_DRY_RUN_PATH
    server.reward_append_path = DEFAULT_REWARD_APPEND_PATH
    server.reward_write_enabled = False
    server.configure_goal_dry_run_path = DEFAULT_CONFIGURE_GOAL_DRY_RUN_PATH
    server.configure_goal_apply_path = DEFAULT_CONFIGURE_GOAL_APPLY_PATH
    server.control_plane_write_enabled = False
    server.goal_subagent_configuration_enabled = False
    server.allow_missing_registry = allow_missing_registry
    server.ssh_config_path = None
    server.verbose = False
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _get_status(port: int) -> tuple[int, dict[str, object]]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    connection.request("GET", DEFAULT_STATUS_PATH)
    response = connection.getresponse()
    payload = json.loads(response.read().decode("utf-8"))
    connection.close()
    return response.status, payload


def test_missing_registry_is_a_contract_error_by_default(tmp_path: Path) -> None:
    payload = _collect(tmp_path)
    assert payload["ok"] is False
    assert payload["goal_count"] == 0
    assert "registry file does not exist" in payload["contract"]["errors"]


def test_missing_registry_is_a_warning_when_the_caller_allows_it(tmp_path: Path) -> None:
    payload = _collect(tmp_path, allow_missing_registry=True)
    assert payload["ok"] is True, payload["contract"]
    assert payload["contract"]["ok"] is True
    assert payload["contract"]["errors"] == []
    assert any(line.startswith("registry file does not exist") for line in payload["contract"]["warnings"])
    assert payload["goal_count"] == 0
    assert payload["run_history"]["goals"] == []


def test_status_server_allows_missing_registry_when_enabled(tmp_path: Path) -> None:
    missing_registry = tmp_path / ".loopx" / "registry.global.json"
    server, thread = _start_status_server(
        missing_registry, tmp_path / ".loopx", allow_missing_registry=True
    )
    try:
        status, payload = _get_status(server.server_address[1])
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()

    assert status == 200
    assert payload["ok"] is True
    assert payload["goal_count"] == 0
    contract = payload["contract"]
    assert isinstance(contract, dict)
    assert contract["ok"] is True
    assert contract["errors"] == []
    assert any(
        line.startswith("registry file does not exist") for line in contract["warnings"]
    )


def test_status_server_still_fails_closed_for_corrupt_or_disallowed_missing_registry(
    tmp_path: Path,
) -> None:
    missing_registry = tmp_path / "explicit" / "registry.json"
    server, thread = _start_status_server(
        missing_registry, tmp_path / "runtime", allow_missing_registry=False
    )
    try:
        status, payload = _get_status(server.server_address[1])
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()

    assert status == 200
    assert payload["ok"] is False
    assert "registry file does not exist" in payload["contract"]["errors"]

    corrupt_registry = tmp_path / ".loopx" / "registry.global.json"
    corrupt_registry.parent.mkdir(parents=True, exist_ok=True)
    corrupt_registry.write_text("{not valid json", encoding="utf-8")
    corrupt_server, corrupt_thread = _start_status_server(
        corrupt_registry, tmp_path / ".loopx", allow_missing_registry=True
    )
    try:
        corrupt_status, corrupt_payload = _get_status(corrupt_server.server_address[1])
    finally:
        corrupt_server.shutdown()
        corrupt_thread.join(timeout=5)
        corrupt_server.server_close()

    assert corrupt_status in {200, 500}
    assert corrupt_payload["ok"] is False


def test_serve_status_cli_passes_allow_missing_registry_for_global_and_default_only(
    tmp_path: Path,
) -> None:
    def run_cli(*, global_registry: bool, registry_was_supplied: bool) -> bool:
        args = argparse.Namespace(
            command="serve-status",
            global_registry=global_registry,
            runtime_root=str(tmp_path / ".loopx"),
            scan_path=[],
            scan_root=str(tmp_path),
            limit=20,
            host="127.0.0.1",
            port=8766,
            path="/status.json",
            enable_reward_write_api=False,
            enable_control_plane_write_api=False,
            verbose=False,
            enable_goal_subagent_configuration=False,
            format="json",
        )
        with mock.patch("loopx.cli_commands.support_control.serve_status") as mocked:
            rc = handle_support_control_command(
                args,
                registry_path=tmp_path / ".loopx" / "registry.json",
                registry_was_supplied=registry_was_supplied,
                print_payload=lambda *_a, **_kw: None,
                output_format=lambda _args: "json",
            )
        assert rc == 0
        return bool(mocked.call_args.kwargs["allow_missing_registry"])

    assert run_cli(global_registry=True, registry_was_supplied=False) is True
    assert run_cli(global_registry=True, registry_was_supplied=True) is True
    assert run_cli(global_registry=False, registry_was_supplied=False) is True
    assert run_cli(global_registry=False, registry_was_supplied=True) is False
