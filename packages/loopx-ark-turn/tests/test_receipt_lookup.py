"""Read-only lookup tests for the private Ark receipt boundary."""

from __future__ import annotations

import asyncio
import io
from dataclasses import asdict, replace
from hashlib import sha256
import json
import stat
import subprocess
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest

from loopx.control_plane.turn_driver.host_candidate import complete_host_input
from loopx.control_plane.quota.turn_envelope import turn_envelope_action_signature_document
from loopx.extensions.turn_host import build_result, parse_model_json
from loopx_ark_turn import cli
from loopx_ark_turn.config import AdapterError, Config, config_digest, digest
from loopx_ark_turn.receipt import Receipt
from loopx_ark_turn.receipt_lookup import lookup_result

from test_cli import argv
from test_host import Provider, complete_host_request as complete_host_request, config, execute, request


def snapshot(directory: Path) -> tuple:
    paths = [directory, *sorted(directory.rglob("*"))] if directory.exists() else []
    result = []
    for path in paths:
        status = path.lstat()
        contents = (
            str(path.readlink()) if stat.S_ISLNK(status.st_mode)
            else path.read_bytes() if stat.S_ISREG(status.st_mode)
            else None
        )
        result.append((path.relative_to(directory), status.st_mode, status.st_mtime_ns, contents))
    return tuple(result)


@pytest.fixture
def saved(tmp_path, monkeypatch):
    monkeypatch.delenv("ARK_API_KEY", raising=False)
    monkeypatch.delenv("ARK_BASE_URL", raising=False)
    req = request()
    (tmp_path / "work").mkdir()
    cfg = Config("public-model", "env-fixture", tmp_path / "work", tmp_path / "receipts")
    receipt = Receipt(cfg.state_dir, req["turn_key"])
    cfg_hash = config_digest(cfg)
    receipt.load(digest([req, cfg_hash]))
    terminal_text = '{"result_kind":"wait","next_action":"Review the evidence."}'
    receipt.data.update(
        provider_config_digest=cfg_hash,
        stage="finished",
        agent_id="public-agent",
        session_id="public-session",
        input_cursor="public-cursor",
        cleanup={"session": "absent", "agent": "absent"},
        candidate=build_result(req, json.loads(terminal_text), host_name="Ark Managed Agent"),
        terminal_text=terminal_text,
        tools={},
    )
    receipt.save()
    return cfg, req, receipt


def profile_argv(tmp_path, cfg):
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps(asdict(cfg), default=str))
    return [*argv(tmp_path)[:3], "--config", str(profile)]


def cli_lookup(command, key, req):
    return subprocess.run(
        [*command, "--read-result-turn-key", key],
        input=json.dumps(req), capture_output=True, text=True, timeout=15,
    )


@pytest.mark.parametrize("via_cli", [False, True], ids=["python", "cli"])
@pytest.mark.parametrize(
    "case,reason",
    [
        ("success", None),
        ("missing", "host_receipt_missing"),
        ("foreign", "host_receipt_binding_mismatch"),
        ("config", "host_receipt_binding_mismatch"),
        ("key", "host_receipt_binding_mismatch"),
        ("traversal", "host_receipt_invalid_request"),
        ("prepared", "host_receipt_not_finished"),
        ("unfinished", "host_receipt_not_finished"),
        ("failed", "host_receipt_not_finished"),
        ("executing", "host_receipt_tool_effect_unknown"),
        ("sending", "host_receipt_tool_effect_unknown"),
        ("pending_cleanup", "host_receipt_cleanup_unconfirmed"),
        ("unconfirmed_creation", "host_receipt_cleanup_unconfirmed"),
        ("partial_cleanup", "host_receipt_cleanup_unconfirmed"),
        ("corrupt", "host_receipt_invalid"),
        ("duplicate_key", "host_receipt_invalid"),
        ("bad_tool", "host_receipt_invalid"),
        ("unconfigured_tools", "host_receipt_invalid"),
        ("directory", "host_receipt_invalid"),
        ("illegal_cleanup", "host_receipt_invalid"),
        ("foreign_candidate", "host_receipt_invalid"),
        ("invalid_candidate", "host_receipt_invalid"),
        ("semantic_field", None),
        ("oversize", "host_receipt_invalid"),
        ("symlink", "host_receipt_invalid"),
    ],
)
def test_lookup_requires_exact_eligible_unchanged_receipt(saved, tmp_path, case, reason, via_cli):
    cfg, req, receipt = saved
    key = req["turn_key"]
    expected = receipt.data["candidate"]
    command = argv(tmp_path)
    if case == "missing":
        receipt.path.unlink()
        cfg.state_dir.rmdir()
    elif case == "foreign":
        envelope = req["turn_envelope"]
        envelope["action"]["primary_action"] = "Observe another result."
        authorized = turn_envelope_action_signature_document(envelope)
        signature = "sha256:" + sha256(
            json.dumps(authorized, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        envelope["action_signature"].update(source_hash=signature, envelope_hash=signature)
    elif case == "config":
        receipt.update(provider_config_digest=digest("different profile"))
    elif case == "key":
        key = "sha256:" + "2" * 64
    elif case == "traversal":
        key = "../outside"
    elif case == "prepared":
        receipt.path.unlink()
        receipt.load(digest([req, config_digest(cfg)]))
    elif case == "unfinished":
        receipt.data["stage"] = "terminal"
        receipt.save()
    elif case == "failed":
        receipt.update(error="provider_execution_failed")
    elif case in {"executing", "sending", "bad_tool"}:
        cfg = replace(cfg, mcp_command=("fixture",), tool_names=("observe",))
        config_hash = config_digest(cfg)
        receipt.update(
            binding=digest([req, config_hash]),
            provider_config_digest=config_hash,
            tools={"call-1": {"stage": case, "input_digest": digest("call-1")}},
        )
        if via_cli:
            command = profile_argv(tmp_path, cfg)
    elif case == "unconfigured_tools":
        receipt.update(tools={"call-1": {"stage": "sent", "input_digest": digest("call-1")}})
    elif case == "directory":
        receipt.path.unlink()
        receipt.path.mkdir()
    elif case == "pending_cleanup":
        receipt.update(cleanup={"session": "pending", "agent": "absent"})
    elif case == "unconfirmed_creation":
        receipt.update(cleanup={"session": "absent", "agent": "absent", "unknown_creation": "reconcile_required"})
    elif case == "partial_cleanup":
        receipt.update(cleanup={"session": "absent"})
    elif case == "illegal_cleanup":
        receipt.update(cleanup={"session": "absent", "agent": "absent", "other": "absent"})
    elif case == "corrupt":
        receipt.path.write_bytes(b'{"stage":')
    elif case == "duplicate_key":
        receipt.path.write_text('{"stage":"terminal",' + receipt.path.read_text()[1:])
    elif case == "foreign_candidate":
        receipt.update(candidate={**expected, "turn_key": "sha256:" + "2" * 64})
    elif case == "invalid_candidate":
        receipt.update(candidate={**expected, "completed_phases": ["host_execute"]})
    elif case == "semantic_field":
        # Host lookup preserves the candidate emitted by the normal producer;
        # the Turn executor still owns rejecting invalid semantic fields.
        text = '{"result_kind":"wait","next_action":42}'
        expected = build_result(req, parse_model_json(text), host_name="Ark Managed Agent")
        receipt.update(terminal_text=text, candidate=expected)
    elif case == "oversize":
        receipt.path.write_bytes(b" " * 1_048_577)
    elif case == "symlink":
        outside = tmp_path / "outside"
        receipt.path.rename(outside)
        try:
            receipt.path.symlink_to(outside)
        except OSError:
            pytest.skip("file symlinks unavailable")
    before = snapshot(cfg.state_dir)
    outside_before = snapshot(tmp_path)
    if via_cli:
        completed = cli_lookup(command, key, req)
        assert completed.returncode == int(reason is not None), completed.stderr
        assert completed.stderr == ""
        result = json.loads(completed.stdout)
    else:
        result = lookup_result(cfg, key, req)
    assert result == ({"ok": True, "candidate": expected} if reason is None else {"ok": False, "reason": reason})
    assert snapshot(cfg.state_dir) == before
    assert snapshot(tmp_path) == outside_before


def test_cli_lookup_skips_execution_client_tools_and_lock(saved, tmp_path, monkeypatch):
    cfg, req, receipt = saved
    forbidden = Mock(side_effect=AssertionError("lookup entered a side-effect path"))
    for name in ("AsyncArk", "run", "cleanup", "exclusive_file_lock"):
        monkeypatch.setattr(cli, name, forbidden)
    monkeypatch.setattr("socket.socket.connect", forbidden)
    monkeypatch.setattr("subprocess.Popen", forbidden)
    monkeypatch.setattr(Receipt, "save", forbidden)
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(json.dumps(req).encode("utf-8"))))
    args = cli.parser().parse_args([*argv(tmp_path)[3:], "--read-result-turn-key", req["turn_key"]])
    before = snapshot(cfg.state_dir)
    assert asyncio.run(cli.execute(args)) == {"ok": True, "candidate": receipt.data["candidate"]}
    forbidden.assert_not_called()
    assert snapshot(cfg.state_dir) == before


def test_lookup_returns_receipt_written_by_real_adapter(tmp_path, monkeypatch):
    monkeypatch.delenv("ARK_API_KEY", raising=False)
    workspace = tmp_path / "work"
    workspace.mkdir()
    cfg = Config("public-model", "env-fixture", workspace, tmp_path / "receipts")
    req = request()
    provider = Provider([])
    original = asyncio.run(execute(provider, cfg, req))
    calls = list(provider.calls)
    before = snapshot(cfg.state_dir)

    assert lookup_result(cfg, req["turn_key"], req) == {"ok": True, "candidate": original}
    completed = cli_lookup(argv(tmp_path), req["turn_key"], req)
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == {"ok": True, "candidate": original}
    assert provider.calls == calls
    assert snapshot(cfg.state_dir) == before


@pytest.mark.parametrize("character", ["x", "界"], ids=["ascii", "multibyte"])
def test_cli_execution_and_lookup_share_request_budget(tmp_path, monkeypatch, character):
    monkeypatch.setenv("ARK_API_KEY", "public-fixture")
    cfg = config(tmp_path, tools=False)
    req = request()
    req["extra"] = character * 90_000
    payload = json.dumps(req, ensure_ascii=False)
    assert len(payload) < 256_000
    assert (len(payload.encode("utf-8")) > 256_000) == (character != "x")
    command = profile_argv(tmp_path, cfg)
    provider = Provider([])
    volc = cli.AsyncArk.volc

    def connect(**options):
        return volc(**options, http_client=httpx.AsyncClient(transport=httpx.MockTransport(provider)))

    monkeypatch.setattr(cli.AsyncArk, "volc", connect)
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(payload.encode("utf-8")), encoding="utf-8"))
    candidate = asyncio.run(cli.execute(cli.parser().parse_args(command[3:])))
    receipt = Receipt(cfg.state_dir, req["turn_key"])
    receipt.read()
    assert receipt.data["stage"] == "finished"
    before = snapshot(cfg.state_dir)
    monkeypatch.delenv("ARK_API_KEY")

    completed = subprocess.run(
        [*command, "--read-result-turn-key", req["turn_key"]],
        input=payload.encode("utf-8"), capture_output=True, timeout=15,
    )
    assert completed.returncode == 0, completed.stdout
    assert json.loads(completed.stdout) == {"ok": True, "candidate": candidate}
    assert snapshot(cfg.state_dir) == before


@pytest.mark.parametrize("malformed", ["", None, 42])
def test_python_lookup_rejects_malformed_key(saved, malformed):
    cfg, req, _ = saved
    assert lookup_result(cfg, malformed, req) == {"ok": False, "reason": "host_receipt_invalid_request"}


@pytest.mark.parametrize("number", [float("nan"), float("inf"), float("-inf")])
def test_python_lookup_rejects_nonfinite_request(saved, number):
    cfg, req, _ = saved
    req["extra"] = {"number": number}
    assert lookup_result(cfg, req["turn_key"], req) == {"ok": False, "reason": "host_receipt_invalid_request"}


@pytest.mark.parametrize("case", ["empty", "malformed", "duplicate", "nan", "infinity", "overflow", "oversize"])
def test_cli_lookup_rejects_invalid_stdin(saved, tmp_path, case):
    cfg, req, _ = saved
    valid = json.dumps(req, ensure_ascii=False)
    payload = {
        "empty": "",
        "malformed": '{"a":',
        "duplicate": '{"extra":0,"extra":1,' + valid[1:],
        "nan": '{"extra":NaN,' + valid[1:],
        "infinity": '{"extra":Infinity,' + valid[1:],
        "overflow": '{"extra":1e400,' + valid[1:],
        "oversize": '{"extra":"' + "é" * 256_000 + '",' + valid[1:],
    }[case]
    before = snapshot(cfg.state_dir)
    completed = subprocess.run(
        [*argv(tmp_path), "--read-result-turn-key", req["turn_key"]],
        input=payload.encode("utf-8"), capture_output=True, timeout=15,
    )
    assert completed.returncode == 1
    assert completed.stderr == b""
    assert json.loads(completed.stdout) == {"ok": False, "reason": "host_receipt_invalid_request"}
    assert snapshot(cfg.state_dir) == before


@pytest.mark.parametrize("pending_cleanup", [False, True], ids=["finished", "cleanup-pending"])
def test_lookup_real_adapter_tool_receipt(tmp_path, monkeypatch, pending_cleanup):
    monkeypatch.delenv("ARK_API_KEY", raising=False)
    cfg = config(tmp_path)
    req = request()
    provider = Provider()
    provider.fail_delete = pending_cleanup
    receipt = Receipt(cfg.state_dir, req["turn_key"])
    if pending_cleanup:
        with pytest.raises(AdapterError, match="resource_cleanup_requires_reconciliation"):
            asyncio.run(execute(provider, cfg, req))
        receipt.read()
        assert receipt.data["cleanup"]["session"] == "pending"
        expected = {"ok": False, "reason": "host_receipt_not_finished"}
    else:
        candidate = asyncio.run(execute(provider, cfg, req))
        receipt.read()
        expected = {"ok": True, "candidate": candidate}
    assert receipt.data["tools"]["e1"]["stage"] == "sent"
    assert json.loads((cfg.workspace / "observation.json").read_text())["calls"] == 1
    command = profile_argv(tmp_path, cfg)
    before = snapshot(tmp_path)
    calls = list(provider.calls)

    assert lookup_result(cfg, req["turn_key"], req) == expected
    completed = cli_lookup(command, req["turn_key"], req)
    assert completed.returncode == int(pending_cleanup), completed.stderr
    assert json.loads(completed.stdout) == expected
    assert provider.calls == calls
    assert snapshot(tmp_path) == before


def test_file_profile_lookup_accepts_complete_source_request(tmp_path, monkeypatch, complete_host_request):
    monkeypatch.delenv("ARK_API_KEY", raising=False)
    cfg = config(tmp_path, tools=False)
    req = complete_host_input(complete_host_request[0])
    assert req is not None and req["schema_version"] == "loopx_turn_host_request_v1"
    provider = Provider([])
    candidate = asyncio.run(execute(provider, cfg, req))
    command = profile_argv(tmp_path, cfg)
    before = snapshot(cfg.state_dir)
    expected = {"ok": True, "candidate": candidate}

    assert lookup_result(cfg, req["turn_key"], req) == expected
    completed = cli_lookup(command, req["turn_key"], req)
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == expected
    assert snapshot(cfg.state_dir) == before
