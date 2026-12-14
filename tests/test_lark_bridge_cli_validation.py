from __future__ import annotations

from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import subprocess
import sys
import threading
from typing import Any

import pytest


def _run_cli(*args: str, cwd: Path) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
    proc = subprocess.run(
        [sys.executable, "-m", "loopx.cli", "--format", "json", "lark-bridge", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert "Traceback" not in proc.stdout
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert isinstance(payload, dict)
    return proc, payload


@pytest.fixture
def spy_endpoint() -> Iterator[tuple[str, list[tuple[str, str]]]]:
    requests_seen: list[tuple[str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def _record(self) -> None:
            requests_seen.append((self.command, self.path))
            body = json.dumps({"ok": True, "revision": 0, "connections": []}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            self._record()

        def do_POST(self) -> None:  # noqa: N802
            self._record()

        def do_DELETE(self) -> None:  # noqa: N802
            self._record()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", requests_seen
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.parametrize(
    ("cli_args", "expected_fragment"),
    [
        (["list", "--execute"], "--execute"),
        (["status", "--execute"], "--execute"),
        (["list", "--app-ref", ""], "does not accept"),
        (["list", "--project-ref", "proj-1"], "does not accept"),
        (["list", "--binding-id", ""], "does not accept"),
        (["list", "--revision", "0"], "does not accept"),
        (["status", "--executor-model", ""], "does not accept"),
        (["status", "--executor-reasoning-effort", "high"], "does not accept"),
        (["status", "--binding-id", "b-1"], "does not accept"),
        (["connect", "--app-ref", "a1", "--project-ref", "p1", "--binding-id", ""], "--binding-id"),
        (["connect", "--app-ref", "a1", "--project-ref", "p1", "--revision", "0"], "--revision"),
        (["connect", "--app-ref", "", "--project-ref", "p1"], "--app-ref"),
        (["connect", "--app-ref", "   ", "--project-ref", "p1"], "--app-ref"),
        (["connect", "--app-ref", "a1", "--project-ref", ""], "--project-ref"),
        (["connect", "--app-ref", "a1", "--project-ref", "   "], "--project-ref"),
        (["connect", "--app-ref", "a1", "--project-ref", "p1", "--executor", ""], "--executor"),
        (["connect", "--app-ref", "a1", "--project-ref", "p1", "--executor", "   "], "--executor"),
        (["connect", "--app-ref", "a1", "--project-ref", "p1", "--executor-model", ""], "--executor-model"),
        (["connect", "--app-ref", "a1", "--project-ref", "p1", "--executor-model", "   "], "--executor-model"),
        (
            ["connect", "--app-ref", "a1", "--project-ref", "p1", "--executor-reasoning-effort", ""],
            "--executor-reasoning-effort",
        ),
        (
            ["connect", "--app-ref", "a1", "--project-ref", "p1", "--executor-reasoning-effort", "   "],
            "--executor-reasoning-effort",
        ),
        (["disconnect", "--binding-id", "b1", "--revision", "0", "--app-ref", ""], "does not accept"),
        (["disconnect", "--binding-id", "b1", "--revision", "0", "--project-ref", "p1"], "does not accept"),
        (["disconnect", "--binding-id", "b1", "--revision", "0", "--executor-model", "m1"], "does not accept"),
        (
            ["disconnect", "--binding-id", "b1", "--revision", "0", "--executor-reasoning-effort", ""],
            "does not accept",
        ),
        (["disconnect", "--binding-id", "", "--revision", "0"], "--binding-id"),
        (["disconnect", "--binding-id", "   ", "--revision", "0"], "--binding-id"),
        (["disconnect", "--binding-id", "b1"], "--revision"),
        (["disconnect", "--binding-id", "b1", "--revision", "-1"], "non-negative"),
    ],
)
def test_lark_bridge_rejects_invalid_and_mismatched_flags_without_http_requests(
    tmp_path: Path,
    spy_endpoint: tuple[str, list[tuple[str, str]]],
    cli_args: list[str],
    expected_fragment: str,
) -> None:
    endpoint, requests_seen = spy_endpoint
    outside = tmp_path / "outside"
    outside.mkdir()

    proc, payload = _run_cli(*cli_args, "--endpoint", endpoint, cwd=outside)

    assert proc.returncode == 1
    assert payload["ok"] is False
    assert expected_fragment in payload["error"]
    assert requests_seen == []
    assert list(outside.iterdir()) == []


def test_lark_bridge_connect_preview_preserves_valid_values_and_reads_settings(
    tmp_path: Path,
    spy_endpoint: tuple[str, list[tuple[str, str]]],
) -> None:
    endpoint, requests_seen = spy_endpoint
    outside = tmp_path / "outside"
    outside.mkdir()

    proc, payload = _run_cli(
        "connect",
        "--endpoint",
        endpoint,
        "--app-ref",
        "notes-app",
        "--project-ref",
        "proj-ref",
        "--executor",
        "codex",
        "--executor-model",
        "gpt-5.4",
        "--executor-reasoning-effort",
        "medium",
        cwd=outside,
    )

    assert proc.returncode == 0
    assert payload["ok"] is True
    assert payload["execute"] is False
    assert payload["request"] == {
        "app_ref": "notes-app",
        "project_ref": "proj-ref",
        "executor_endpoint_id": "codex",
        "context_kind": "project",
        "project_grant": "workspace_read",
        "executor_model": "gpt-5.4",
        "executor_reasoning_effort": "medium",
    }
    assert len(requests_seen) == 1
    assert requests_seen[0][0] == "GET"
    assert list(outside.iterdir()) == []
