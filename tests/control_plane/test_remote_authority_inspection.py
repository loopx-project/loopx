"""Installed CLI inspection is explicit, read-only, and safe to share."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from examples.control_plane.quota_plan_fixtures import SCOPED_AGENT_ID, write_cli_fixture
from tests.control_plane.remote_authority_inspection_fixture import (
    CREDENTIAL, bind_remote_authority, remote_authority_service, write_global_registry_mirror,
)


def test_inspect_disabled_binding_does_not_change_registry_or_runtime(tmp_path):
    registry, runtime, _ = write_cli_fixture(tmp_path, scoped_agents=True)
    before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    result = subprocess.run(
        [sys.executable, "-m", "loopx.entrypoint", "--registry", str(registry),
         "--runtime-root", str(runtime), "remote-authority", "inspect",
         "--goal-id", "full-speed", "--agent-id", SCOPED_AGENT_ID, "--format", "json"],
        env={**os.environ, "LOOPX_USAGE_PING": "0", "LOOPX_CONTEXT_DELIVERY": "off"},
        capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 1, (result.stdout, result.stderr)
    packet = json.loads(result.stdout)
    assert packet["reason_code"] == "remote_authority_disabled"
    assert packet["execution_admitted"] is False
    assert before == {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}


def _inspect(registry, runtime, *extra, goal="full-speed", actor=SCOPED_AGENT_ID):
    return subprocess.run(
        [sys.executable, "-m", "loopx.entrypoint", "--registry", str(registry),
         "--runtime-root", str(runtime), "remote-authority", "inspect",
         "--goal-id", goal, "--agent-id", actor, *extra],
        env={**os.environ, "LOOPX_USAGE_PING": "0", "LOOPX_CONTEXT_DELIVERY": "off"},
        capture_output=True, text=True, timeout=15,
    )


def test_inspect_real_https_preserves_local_state_and_hides_private_fields(tmp_path, monkeypatch):
    registry, runtime, _ = write_cli_fixture(tmp_path, scoped_agents=True)
    monkeypatch.setenv("LOOPX_AUTHORITY_CREDENTIAL", CREDENTIAL)
    with remote_authority_service(tmp_path, SCOPED_AGENT_ID) as (cfg, control):
        bind_remote_authority(registry, "full-speed", cfg)
        before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
        for mode, reason in (("found", "read_verified"), ("denied", "scope_denied"),
                             ("http", "http"), ("invalid", "response_invalid")):
            control["mode"] = mode
            previous = len(control["requests"])
            result = _inspect(registry, runtime, "--format", "json")
            assert result.returncode == (0 if mode == "found" else 1), result.stderr
            packet = json.loads(result.stdout)
            assert packet["reason_code"] == f"remote_authority_{reason}"
            assert packet["execution_admitted"] is False
            assert len(control["requests"]) == previous + 1
            for private in (CREDENTIAL, *[cfg[key] for key in (
                "endpoint", "tenant_id", "store_identity", "probe_todo_id", "ca_file",
            )]):
                assert private not in result.stdout + result.stderr
            assert before == {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
        control["mode"] = "found"
        monkeypatch.delenv("LOOPX_AUTHORITY_CREDENTIAL")
        monkeypatch.setenv("LOOPX_REMOTE_AUTHORITY_CREDENTIAL", CREDENTIAL)
        markdown = _inspect(registry, runtime)
        assert markdown.returncode == 0, markdown.stderr
        assert "Execution admitted: no." in markdown.stdout
        assert CREDENTIAL not in markdown.stdout + markdown.stderr


@pytest.mark.parametrize(("mutation", "reason"), [
    ("unknown-goal", "goal_unregistered"), ("unknown-actor", "actor_unregistered"),
    ("other-goal", "disabled"), ("disabled", "disabled"), ("missing-binding", "binding_incomplete"),
    ("actor-mismatch", "actor_mismatch"), ("no-credential", "credential_required"),
    ("short-credential", "credential_invalid"), ("endpoint", "endpoint_invalid"),
    ("ca", "ca_invalid"), ("registry", "registry_unreadable"),
])
def test_inspect_configuration_errors_never_contact_remote(tmp_path, monkeypatch, mutation, reason):
    registry, runtime, _ = write_cli_fixture(tmp_path, scoped_agents=True)
    monkeypatch.setenv("LOOPX_AUTHORITY_CREDENTIAL", CREDENTIAL)
    monkeypatch.delenv("LOOPX_REMOTE_AUTHORITY_CREDENTIAL", raising=False)
    with remote_authority_service(tmp_path, SCOPED_AGENT_ID) as (cfg, control):
        if mutation == "disabled":
            cfg["enabled"] = False
        if mutation == "missing-binding":
            del cfg["tenant_id"]
        if mutation == "actor-mismatch":
            cfg["actor_id"] = "other-registered-actor"
        if mutation == "no-credential":
            monkeypatch.delenv("LOOPX_AUTHORITY_CREDENTIAL")
        if mutation == "short-credential":
            monkeypatch.setenv("LOOPX_AUTHORITY_CREDENTIAL", "short-secret")
        if mutation == "endpoint":
            cfg["endpoint"] += "/private-path?secret=value"
        if mutation == "ca":
            cfg["ca_file"] = "private-relative-path.pem"
        bind_remote_authority(registry, "half-speed" if mutation == "other-goal" else "full-speed", cfg)
        if mutation == "registry":
            registry.write_text("invalid-registry-private-content", encoding="utf-8")
        result = _inspect(
            registry, runtime, "--format", "json",
            goal="absent-goal" if mutation == "unknown-goal" else "full-speed",
            actor="unregistered-actor" if mutation == "unknown-actor" else SCOPED_AGENT_ID,
        )
        assert result.returncode == 1, result.stderr
        assert json.loads(result.stdout)["reason_code"] == f"remote_authority_{reason}"
        assert control["requests"] == []
        for private in (CREDENTIAL, "short-secret", "private-path", "private-content", str(registry)):
            assert private not in result.stdout + result.stderr


def test_inspect_runtime_error_does_not_emit_exception_details(tmp_path, monkeypatch):
    from loopx.control_plane.coordination.remote_authority_gateway import inspect_remote_authority
    from loopx.control_plane.effect_runtime import EffectRuntimeStartupError

    registry, _, _ = write_cli_fixture(tmp_path, scoped_agents=True)

    def missing_node():
        raise EffectRuntimeStartupError("private-host-detail", diagnostic_code="node_unavailable")

    monkeypatch.setattr("loopx.control_plane.effect_runtime._node_executable", missing_node)
    packet = inspect_remote_authority(registry, "full-speed", SCOPED_AGENT_ID)
    assert packet["reason_code"] == "remote_authority_node_unavailable"
    assert packet["execution_admitted"] is False
    assert "private-host-detail" not in json.dumps(packet)


@pytest.mark.parametrize("entrypoint", ["cli", "app"])
@pytest.mark.parametrize(("mutation", "reason", "request_count"), [
    ("disabled", "disabled", 0),
    ("enabled", "read_verified", 1),
    ("changed-actor", "read_verified", 1),
    ("revoked-actor", "actor_unregistered", 0),
    ("relative-source", "read_verified", 1),
    ("missing-source", "registry_unreadable", 0),
    ("invalid-source", "registry_unreadable", 0),
    ("missing-source-goal", "registry_unreadable", 0),
])
def test_inspect_uses_source_configuration_instead_of_stale_mirror(
    tmp_path, monkeypatch, entrypoint, mutation, reason, request_count,
):
    from tests.test_chat_remote_authority_inspection import inspect, inspection_api

    source, _, _ = write_cli_fixture(tmp_path, scoped_agents=True)
    runtime = tmp_path / "global-runtime"
    monkeypatch.setenv("LOOPX_AUTHORITY_CREDENTIAL", CREDENTIAL)
    with remote_authority_service(tmp_path, SCOPED_AGENT_ID) as (cfg, control):
        bind_remote_authority(source, "full-speed", cfg)
        mirror = write_global_registry_mirror(source, runtime)
        document = json.loads(source.read_text())
        goal = next(item for item in document["goals"] if item["id"] == "full-speed")
        actor = SCOPED_AGENT_ID
        if mutation == "disabled":
            goal["remote_authority"]["enabled"] = False
        elif mutation in {"enabled", "relative-source"}:
            bind_remote_authority(mirror, "full-speed", {**cfg, "enabled": False})
            if mutation == "relative-source":
                mirrored = json.loads(mirror.read_text())
                for item in mirrored["goals"]:
                    item["source_registry"] = os.path.relpath(source, mirror.parent)
                mirror.write_text(json.dumps(mirrored), encoding="utf-8")
        elif mutation == "changed-actor":
            actor = "source-registered-actor"
            goal["coordination"]["registered_agents"] = [actor]
            goal["remote_authority"].update(
                actor_id=actor, tenant_id="source-tenant", store_identity="postgresql:" + "c" * 32,
                probe_todo_id="todo_source_probe",
            )
        elif mutation == "revoked-actor":
            goal["coordination"]["registered_agents"] = []
        elif mutation == "missing-source-goal":
            document["goals"] = [item for item in document["goals"] if item["id"] != "full-speed"]
        source.write_text(json.dumps(document), encoding="utf-8")
        if mutation == "missing-source":
            source.unlink()
        elif mutation == "invalid-source":
            source.write_text("invalid-source-private-content", encoding="utf-8")

        before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
        if entrypoint == "cli":
            # A CLI runtime override must not make a global mirror authoritative.
            result = _inspect(mirror, runtime, "--format", "json", actor=actor)
            assert result.returncode == (0 if request_count else 1), (result.stdout, result.stderr)
            packet, output = json.loads(result.stdout), result.stdout + result.stderr
        else:
            with inspection_api(mirror, runtime) as origin:
                status, payload = inspect(origin, {"goal_id": "full-speed"})
            assert status == 200
            packet, output = payload["inspection"], json.dumps(payload)
        assert packet["reason_code"] == f"remote_authority_{reason}"
        assert packet["execution_admitted"] is False
        assert len(control["requests"]) == request_count
        if request_count:
            request = control["requests"][0][1]
            for request_key, config_key in (("actor_id", "actor_id"), ("tenant_id", "tenant_id"),
                                            ("store_identity", "store_identity"), ("todo_id", "probe_todo_id")):
                assert request[request_key] == goal["remote_authority"][config_key]
        for private in (CREDENTIAL, cfg["endpoint"], str(source), str(mirror), "invalid-source-private-content"):
            assert private not in output
        assert before == {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}


@pytest.mark.parametrize("entrypoint", ["cli", "app"])
def test_inspect_contacts_only_current_source_endpoint(tmp_path, monkeypatch, entrypoint):
    from tests.test_chat_remote_authority_inspection import inspect, inspection_api

    source, _, _ = write_cli_fixture(tmp_path, scoped_agents=True)
    runtime = tmp_path / "global-runtime"
    old_peer, new_peer = tmp_path / "old-peer", tmp_path / "new-peer"
    old_peer.mkdir()
    new_peer.mkdir()
    monkeypatch.setenv("LOOPX_AUTHORITY_CREDENTIAL", CREDENTIAL)
    with remote_authority_service(old_peer, SCOPED_AGENT_ID) as (old_cfg, old_control), \
            remote_authority_service(new_peer, SCOPED_AGENT_ID) as (new_cfg, new_control):
        bind_remote_authority(source, "full-speed", old_cfg)
        mirror = write_global_registry_mirror(source, runtime)
        bind_remote_authority(source, "full-speed", new_cfg)
        before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
        if entrypoint == "cli":
            result = _inspect(mirror, runtime, "--format", "json")
            assert result.returncode == 0, (result.stdout, result.stderr)
            packet = json.loads(result.stdout)
        else:
            with inspection_api(mirror, runtime) as origin:
                status, payload = inspect(origin, {"goal_id": "full-speed"})
            assert status == 200
            packet = payload["inspection"]
        assert packet["reason_code"] == "remote_authority_read_verified"
        assert old_control["requests"] == []
        assert len(new_control["requests"]) == 1
        assert before == {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}


def test_inspect_full_parser_and_format_positions_are_discoverable():
    from loopx.cli import build_parser
    from loopx.cli_runtime import output_format
    from loopx.help_surface import COMMAND_GROUPS

    for prefix, middle, suffix in ((["--format", "json"], [], []),
                                   ([], ["--format", "json"], []), ([], [], ["--format", "json"])):
        args = build_parser().parse_args([
            *prefix, "remote-authority", *middle, "inspect", "--goal-id", "goal", "--agent-id", "actor", *suffix,
        ])
        assert output_format(args, "inspection_format") == "json"
    assert "remote-authority inspect" in json.dumps(COMMAND_GROUPS)
