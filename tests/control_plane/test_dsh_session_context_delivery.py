"""File continuity travels through the ordinary DSH Turn and its OAR open."""

import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess

import pytest

from loopx.cli import main
from loopx.cli_commands import turn_dsh_host
from loopx.control_plane.quota.turn_envelope import restore_context_delivery
from loopx.control_plane.turn_driver.decision_capture import read_context_read_reference
from loopx.hosts.dsh import turn_host_adapter
from loopx.hosts.dsh_capabilities import DSH_CONTEXT_READ_OUTPUT_BYTES
from loopx.hosts.oar_client import OarSessionClient
from tests.test_loopx_turn_driver import _write_live_fixture


@pytest.mark.skipif(os.name != "posix", reason="private captured-file delivery requires POSIX")
@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_dsh_resumes_with_file_delta_only_after_native_session_readback(tmp_path, monkeypatch, capsys, request, provider):
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    monkeypatch.chdir(project)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-only")
    monkeypatch.setattr(turn_dsh_host, "dsh_session_profile_digest", lambda _: "a" * 64)
    state = project / ".codex/goals/loopx-turn-fixture/ACTIVE_GOAL_STATE.md"
    state.write_text(state.read_text() + "\n## Goal Notes\n" + "Preserve the original return path. " * 600 + "\n")
    prompts = []
    resumes = []

    answer = json.dumps({
        "result_kind": "iteration_failed", "classification": "fixture_stop",
        "summary": "Context inspection is complete.", "next_action": "Await a fresh Turn.",
    })
    client = OarSessionClient(runtime_dir=tmp_path / "oar", idle_ms=30_000, allow_scripted_runtime=True)

    def close():
        try:
            client.shutdown()
        finally:
            client.close_transport()

    request.addfinalizer(close)
    original_params = turn_host_adapter.build_oar_dsh_session_params
    original_open = client.open_session
    original_stream = client.prompt_stream
    sessions = []
    wrong_identity = False

    def scripted_params(**kwargs):
        result = original_params(**kwargs)
        result.update(runtimeId="scripted", scriptedTurns=[{"text": answer}])
        result.pop("sessionLogUpload", None)
        result.pop("maxTokens", None)
        return result

    def open_session(params):
        resumes.append(params.get("resume"))
        opened = original_open(params)
        sessions.append(opened["native_session_id"])
        return {**opened, "native_session_id": "different"} if wrong_identity else opened

    def prompt_stream(payload, **kwargs):
        prompt, _ = json.JSONDecoder().raw_decode(payload["input"].split("\nTurn request:\n", 1)[1])
        prompts.append(prompt)
        return original_stream(payload, **kwargs)

    monkeypatch.setattr(turn_host_adapter, "default_oar_client", lambda: client)
    monkeypatch.setattr(turn_host_adapter, "build_oar_dsh_session_params", scripted_params)
    monkeypatch.setattr(client, "open_session", open_session)
    monkeypatch.setattr(client, "prompt_stream", prompt_stream)

    def run(turn, *options):
        code = main([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "turn", "run-once", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
            "--host", "dsh", "--project", str(project), "--no-global-sync",
            "--turn-instance-id", turn, "--execute", *options,
        ])
        return code, json.loads(capsys.readouterr().out)

    code, first = run("dsh-file-first", "--dsh-context-pages")
    assert code == 0 and first["status"] == "stopped", first
    assert "dsh_file_delta" not in prompts[-1]["detail_ref"]
    code, second = run("dsh-file-second", "--dsh-context-pages")
    assert code == 0 and second["status"] == "stopped", second
    assert resumes == [None, sessions[0]]
    assert sessions[0] == sessions[1]
    detail = prompts[-1]["detail_ref"]
    refs = detail["dsh_file_delta"]
    assert refs["continuity_basis"] == "captured_file"

    def pointer(command):
        argv = shlex.split(command)
        if "--reference-file" in argv:
            _, ref = read_context_read_reference(argv[argv.index("--reference-file") + 1])
            path, digest = ref["path"], ref["sha256"]
        else:
            path = argv[argv.index("--capture-file") + 1]
            digest = argv[argv.index("--capture-sha256") + 1]
        return path, digest

    def read_all_pages(command):
        _, digest = pointer(command)
        content = bytearray()
        while command:
            argv = shlex.split(command)
            page_output = subprocess.run(argv, check=True, capture_output=True, timeout=30).stdout
            assert len(page_output) <= DSH_CONTEXT_READ_OUTPUT_BYTES
            page = json.loads(page_output)
            assert page["ok"] and page["sha256"] == digest
            assert page["offset"] == len(content)
            content.extend(page["content"].encode())
            if page["eof"]:
                assert len(content) == page["total_bytes"]
                assert hashlib.sha256(content).hexdigest() == digest
                return json.loads(content)
            assert page["offset"] < page["next_offset"] == len(content)
            command = page["next_command"]
        pytest.fail("context reader ended before EOF")

    delivery = read_all_pages(refs["command"])
    baseline = read_all_pages(refs["baseline_reference"]["command"])
    current = read_all_pages(refs["recovery"]["command"])
    assert delivery["target"]["session_id"] == sessions[0]
    for index, key in enumerate(("base", "target")):
        original = prompts[index]["detail_ref"]["captured_decision"]
        assert delivery[key]["capture_id"] == original["turn_key"].removeprefix("sha256:")
    assert baseline["goal_id"] == current["goal_id"] == "loopx-turn-fixture"

    def full(target, context):
        return dict(schema_version="context_delivery_v1", mode="full", target=target, ancestry=0, context=context)

    assert restore_context_delivery(
        delivery, baseline=full(delivery["base"], baseline), current=full(delivery["target"], current),
    )["context"] == current
    assert "full_decision" in detail and "dsh_read" in detail

    Path(pointer(refs["recovery"]["command"])[0]).unlink()
    code, expired = run("dsh-file-expired", "--dsh-context-pages")
    assert code == 0 and expired["status"] == "stopped", expired
    expired_detail = prompts[-1]["detail_ref"]
    assert "dsh_file_delta" not in expired_detail and "dsh_read" in expired_detail

    code, off = run("dsh-file-off")
    assert code == 0 and off["status"] == "stopped", off
    assert "dsh_file_delta" not in prompts[-1]["detail_ref"]

    wrong_identity = True
    code, rejected = run("dsh-file-mismatch", "--dsh-context-pages")
    assert code != 0 and rejected["reason"] == "dsh_session_restore_failed", rejected
    assert len(prompts) == 4
    assert not any(result["effects"]["quota_spent"] for result in (first, second, expired, off, rejected))
