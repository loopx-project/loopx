"""CLI transport tests for `loopx workbench`."""
from __future__ import annotations

import json
from types import SimpleNamespace


def test_workbench_cli_uses_node_probe_and_typescript_flags(monkeypatch):
    from loopx.cli_commands import workbench as workbench_cli
    from loopx.control_plane.runtime.node_probe import (
        NodeProbe,
        NodeProbeOutcome,
    )

    monkeypatch.setenv("LOOPX_NODE_BIN", "./project-tools/node")
    captured_cmd: list[str] = []
    printed: list[dict] = []

    monkeypatch.setattr(
        workbench_cli,
        "probe_node",
        lambda: NodeProbe(
            NodeProbeOutcome.READY,
            "/opt/node24/bin/node",
            "24.21.0",
        ),
    )
    monkeypatch.setattr(
        workbench_cli,
        "node_typescript_flags",
        lambda: ("--liftoff-only", "--no-wasm-tier-up", "--no-wasm-dynamic-tiering"),
    )

    def fake_run(cmd, **kwargs):
        captured_cmd[:] = cmd
        assert kwargs["env"]["LOOPX_NODE_BIN"] == cmd[0]
        return SimpleNamespace(
            stdout=json.dumps({"ok": True, "state": "stopped"}), returncode=0
        )

    monkeypatch.setattr(workbench_cli.subprocess, "run", fake_run)
    args = SimpleNamespace(workbench_action="status", state_dir="/tmp/wb")
    code = workbench_cli.handle_workbench_command(
        args,
        print_payload=lambda payload, fmt, renderer: printed.append(payload),
        output_format=lambda _args: "json",
    )
    assert code == 0
    assert printed == [{"ok": True, "state": "stopped"}]
    assert captured_cmd[:6] == [
        "/opt/node24/bin/node",
        "--no-warnings",
        "--experimental-strip-types",
        "--liftoff-only",
        "--no-wasm-tier-up",
        "--no-wasm-dynamic-tiering",
    ]
    assert captured_cmd[6].endswith("loopx/control_plane/runtime/workbench.ts")

    # Below 24.21.0 fails closed via probe_node without launching Node.
    printed.clear()
    captured_cmd.clear()
    monkeypatch.setattr(
        workbench_cli,
        "probe_node",
        lambda: NodeProbe(
            NodeProbeOutcome.UNSUPPORTED,
            "/opt/node22/bin/node",
            "22.22.3",
        ),
    )
    code = workbench_cli.handle_workbench_command(
        args,
        print_payload=lambda payload, fmt, renderer: printed.append(payload),
        output_format=lambda _args: "json",
    )
    assert code == 1
    assert captured_cmd == []
    assert "24.21.0" in printed[0]["error"]
