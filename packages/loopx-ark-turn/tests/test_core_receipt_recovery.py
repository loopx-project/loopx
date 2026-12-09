"""Real Core and Ark CLI processes with a local provider protocol fixture."""

from __future__ import annotations

from contextlib import suppress
from hashlib import sha256
import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys

import pytest

from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.todos.active_state_todo_parser import parse_active_state_todos
from loopx.control_plane.turn_driver import host_recovery
from tests.control_plane.canonical_authority_fixture import initialize_canonical_authority, isolate_sqlite_runtime
from tests.control_plane.test_turn_host_decision_capture import _fixture_module
from tests.control_plane.test_turn_interruption_recovery import wait_for
from tests.control_plane.turn_interruption_oracle import assert_host_stopped, assert_run_rows, jsonl_rows


ROOT = Path(__file__).resolve().parents[3]
ADAPTER_TESTS = Path(__file__).resolve().parent

# Inject a protocol transport, then run the real CLI, SDK, and receipt writer.
# At FINISHED, stop or kill the adapter before it can write CLI output.
ARK_PROCESS = """
import json, os, signal, sys, time
from pathlib import Path
import httpx
from test_host import Provider
from loopx_ark_turn import cli
from loopx_ark_turn.receipt import Receipt, Stage

mode, state = sys.argv[1:3]
state = Path(state)
fault = os.environ["FIXTURE_FAULT"]
provider = Provider()
provider.after[0]["content"][0]["text"] = json.dumps({
    "result_kind": "validated_progress",
    "classification": "fixture_observation",
    "summary": "Recorded one observation.",
    "next_action": "Continue the fixture.",
    "work_evidence": ["artifact:observation.json"],
    "validation_evidence": ["fixture:observation-validator"],
})
original_read = cli._read_request_text
original_save = Receipt.save
volc = cli.AsyncArk.volc

def read():
    text = original_read()
    (state / (mode + "-stdin.capture")).write_bytes(text.encode("utf-8"))
    if mode == "lookup" and fault == "revoked":
        deadline = time.monotonic() + 10
        while not (state / "resume-lookup").exists():
            assert time.monotonic() < deadline
            time.sleep(0.01)
    return text

def protocol(request):
    with (state / "provider.jsonl").open("a") as stream:
        stream.write(json.dumps([request.method, request.url.path,
                                 json.loads(request.content) if request.content else {}]) + "\\n")
    return provider(request)

def connect(**kwargs):
    assert mode == "execute", "lookup must not create an SDK client"
    return volc(**kwargs, http_client=httpx.AsyncClient(transport=httpx.MockTransport(protocol)))

def save(receipt):
    assert mode == "execute", "lookup must not modify the receipt"
    original_save(receipt)
    if receipt.data["stage"] == Stage.FINISHED:
        marker = state / "host.pid.pending"
        marker.write_text(str(os.getpid()))
        marker.replace(state / "host.pid")
        if fault == "no-spawn":
            return
        if fault == "outer-crash":
            os.kill(os.getpid(), signal.SIGSTOP)
        os.kill(os.getpid(), signal.SIGKILL)

cli._read_request_text = read
cli.AsyncArk.volc = connect
Receipt.save = save
if mode == "lookup":
    assert "ARK_API_KEY" not in os.environ
raise SystemExit(cli.main(sys.argv[3:]))
"""


@pytest.mark.skipif(os.name != "posix", reason="POSIX process-loss test")
@pytest.mark.parametrize(("fault", "provider", "enable_lookup"), [
    ("host-crash", "sqlite", True),
    ("outer-crash", "sqlite", True),
    ("revoked", "sqlite", True),
    ("no-spawn", "file", True),
    ("no-spawn", "sqlite", True),
    ("no-spawn", "file", False),
    ("no-spawn", "sqlite", False),
])
def test_ark_original_core_turn_recovery(tmp_path, monkeypatch, fault, provider, enable_lookup):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    fixture = _fixture_module()
    project, runtime, workspace, registry = fixture._write_fixture(tmp_path, turn_count=2)
    state = project / ".codex/goals" / fixture.GOAL_ID / "ACTIVE_GOAL_STATE.md"
    todos = parse_active_state_todos(state.read_text(), state_path=state, item_limit=None)
    initialize_canonical_authority(
        runtime, fixture.GOAL_ID, build_todo_runtime_shadow_projection(
            goal_id=fixture.GOAL_ID, handoff_mode="soft_claim", todos=todos["agent_todos"]["items"],
        ), state_path=state, provider=provider,
    )
    driver = tmp_path / "ark_process.py"
    driver.write_text(ARK_PROCESS, encoding="utf-8")
    receipt_dir = tmp_path / "receipts"
    ark_args = [
        "--model", "public-model", "--environment-id", "env-fixture",
        "--state-dir", str(receipt_dir), "--workspace", str(workspace),
        "--mcp-command-json", json.dumps([sys.executable, str(ADAPTER_TESTS / "fixture_server.py")]),
        "--tool", "write_observation",
    ]
    executable = tmp_path / "unavailable-python" if fault == "no-spawn" else Path(sys.executable)
    delivery = [str(executable), str(driver), "execute", str(tmp_path), *ark_args]
    lookup = [sys.executable, str(driver), "lookup", str(tmp_path), *ark_args, "--read-result-turn-key"]
    validator = [sys.executable, "-c", (
        "import json, sys; from pathlib import Path; "
        "assert json.load(sys.stdin)['result_kind'] == 'validated_progress'; "
        "assert json.loads(Path('observation.json').read_text())['calls'] == 1; "
        "with_open = Path('validation-count.txt'); "
        "with_open.write_text(with_open.read_text() + '1' if with_open.exists() else '1')"
    )]
    base = [
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--goal-id", fixture.GOAL_ID, "--agent-id", fixture.AGENT_ID,
        "--host", "generic-cli", "--iteration-context", "fresh", "--execution-mode", "isolated-headless", "--project", str(workspace),
        "--host-adapter-request-schema", "loopx_turn_host_request_v1",
        "--validation-command-json", json.dumps(validator), "--validation-failure-kind", "repair_required",
        "--no-global-sync", "--timeout-seconds", "20", "--execute",
    ]
    env = {
        **os.environ, "LOOPX_USAGE_PING": "0", "FIXTURE_FAULT": fault,
        "PYTHONPATH": os.pathsep.join(map(str, [ROOT, ADAPTER_TESTS, ADAPTER_TESTS.parent / "src"])),
    }
    env.pop("ARK_API_KEY", None)
    env.pop("ARK_BASE_URL", None)

    def start(args, *, original=False):
        return subprocess.Popen(
            [sys.executable, "-m", "loopx.entrypoint", *base, *args], cwd=ROOT,
            env={**env, **({"ARK_API_KEY": "fixture"} if original else {})},
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )

    def result(process):
        stdout, stderr = process.communicate(timeout=65)
        assert stdout, stderr
        return process.returncode, json.loads(stdout)

    def invoke(args, *, original=False):
        with start(args, original=original) as process:
            return result(process)

    host_args = ["--host-adapter-command-json", json.dumps(delivery)]
    if enable_lookup:
        host_args += ["--host-recovery-command-json", json.dumps(lookup)]
    launch = ["--turn-instance-id", "ark-original-receipt", *host_args]
    turns = runtime / "goals" / fixture.GOAL_ID / "turns"
    marker = tmp_path / "host.pid"
    if fault == "no-spawn":
        first_code, first = invoke(launch, original=True)
        assert first_code == 1 and first["status"] == "failed", first
        assert first["effects"]["host_invoked"] is False
        assert not marker.exists()
        assert not (tmp_path / "execute-stdin.capture").exists()
        assert fixture._quota_spend_count(runtime) == 0
        key = first["resume_turn_key"]
        journal = turns / (key.split(":")[1] + ".json")
        initial = json.loads(journal.read_bytes())
        assert initial["host_attempt_count"] == 1
        executable.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n')
        executable.chmod(0o700)
        code, recovered = invoke(["--resume-turn-key", key, "--retry-failed-turn", *host_args], original=True)
        assert code == 0 and recovered["status"] == "committed", json.dumps(recovered, indent=2)
        assert recovered["resume_turn_key"] == key
        assert recovered["effects"]["host_invoked"] is True
        assert json.loads(journal.read_bytes())["host_attempt_count"] == 2
        assert not (tmp_path / "lookup-stdin.capture").exists()
        code, replay = invoke(["--resume-turn-key", key])
        assert code == 0 and replay["replayed"], replay
        assert (workspace / "validation-count.txt").read_text() == "1"
        assert fixture._quota_spend_count(runtime) == 1
        plan = initial["plan"]
        assert_run_rows(
            jsonl_rows(turns.parent / "runs/index.jsonl"),
            plan["transaction"]["settlement_plan"]["identity"], plan.get("goal_ref"),
            writebacks=1, debits=1,
        )
        return

    if fault == "outer-crash":
        with start(launch, original=True) as core:
            try:
                wait_for(marker, core)
                journal, = [path for path in turns.glob("*.json") if not path.name.endswith(".lock.holder.json")]
                core.kill()
                stdout, _ = core.communicate(timeout=10)
                assert core.returncode == -signal.SIGKILL
                assert stdout == ""
            finally:
                if core.poll() is None:
                    core.kill()
                if marker.exists():
                    with suppress(ProcessLookupError):
                        os.kill(int(marker.read_text()), signal.SIGKILL)
        assert_host_stopped(tmp_path)
        key = json.loads(journal.read_bytes())["turn_key"]
    else:
        first_code, first = invoke(launch, original=True)
        assert first_code == 1 and first["status"] == "in_progress", first
        assert marker.is_file(), first
        key = first["resume_turn_key"]
        journal = turns / (key.split(":")[1] + ".json")
    dispatch = journal.with_suffix(".host-dispatch-1.capture")
    original_journal = journal.read_bytes()
    original_input = (tmp_path / "execute-stdin.capture").read_bytes()
    dispatch_bytes = dispatch.read_bytes()
    capture = json.loads(dispatch_bytes)
    assert capture["stdin"].encode("utf-8") == original_input
    assert json.loads(original_input)["schema_version"] == "loopx_turn_host_request_v1"
    assert dispatch.stat().st_mode & 0o777 == 0o600
    original = json.loads(original_journal)
    assert original["host_dispatch_capture"] == {"attempt": 1, "sha256": sha256(dispatch_bytes).hexdigest()}
    assert "stdin" not in original
    receipt, = receipt_dir.glob("*.json")
    original_receipt = receipt.read_bytes(), receipt.stat().st_mtime_ns
    assert json.loads(original_receipt[0])["stage"] == "finished"
    provider_log = (tmp_path / "provider.jsonl").read_bytes()
    posts = [row[2]["events"][0]["type"] for line in provider_log.splitlines()
             if (row := json.loads(line))[0] == "POST" and row[1].endswith("/events")]
    assert posts == ["user.message", "user.custom_tool_result"]
    assert fixture._quota_spend_count(runtime) == 0
    assert not (workspace / "validation-count.txt").exists()

    resume = ["--resume-turn-key", key, "--retry-failed-turn"]
    qualified_resume = [*resume, "--host-recovery-command-json", json.dumps(lookup)]
    if fault == "revoked":
        with start(qualified_resume) as core:
            try:
                wait_for(tmp_path / "lookup-stdin.capture", core)
                retired = json.loads(registry.read_bytes())
                retired["goals"][0]["status"] = "retired"
                registry.write_text(json.dumps(retired), encoding="utf-8")
            finally:
                (tmp_path / "resume-lookup").touch()
            code, refused = result(core)
        assert code == 1 and "goal_not_registered" in json.dumps(refused), refused
        assert journal.read_bytes() == original_journal
        assert not (workspace / "validation-count.txt").exists()
        assert jsonl_rows(turns.parent / "runs/index.jsonl") == []
        assert (tmp_path / "provider.jsonl").read_bytes() == provider_log
        assert (receipt.read_bytes(), receipt.stat().st_mtime_ns) == original_receipt
        return

    if fault == "host-crash":
        code, refused = invoke([*resume, "--host-recovery-command-json", json.dumps([*lookup, "different"])])
        assert code == 1 and refused["recovery_decision"]["reason"] == "host_outcome_unknown", refused
        assert not (tmp_path / "lookup-stdin.capture").exists()
        assert journal.read_bytes() == original_journal

        # Change only JSON whitespace, preserving even the request's inner hash.
        dispatch.write_bytes(dispatch_bytes[:-1] + b" ")
        try:
            code, tampered = invoke(qualified_resume)
            assert code == 1 and tampered["recovery_decision"]["reason"] == "host_outcome_unknown", tampered
            assert not (tmp_path / "lookup-stdin.capture").exists()
            assert journal.read_bytes() == original_journal
        finally:
            dispatch.write_bytes(dispatch_bytes)

        unavailable = receipt.with_suffix(".held")
        receipt.rename(unavailable)
        try:
            code, missing = invoke(qualified_resume)
            assert code == 1 and missing["recovery_decision"]["reason"] == "host_outcome_unknown", missing
            assert journal.read_bytes() == original_journal
            assert fixture._quota_spend_count(runtime) == 0
        finally:
            unavailable.rename(receipt)

    code, recovered = invoke(qualified_resume)
    assert code == 0 and recovered["status"] == "committed", recovered
    assert recovered["resume_turn_key"] == key
    assert recovered["effects"]["host_invoked"] is False
    assert recovered["validation"]["status"] == "passed"
    assert recovered["effects"]["state_written"] is True
    assert (tmp_path / "lookup-stdin.capture").read_bytes() == original_input
    assert json.loads(journal.read_bytes())["host_attempt_count"] == 1
    assert (workspace / "validation-count.txt").read_text() == "1"
    assert fixture._quota_spend_count(runtime) == 1

    code, replay = invoke(resume)
    assert code == 0 and replay["replayed"] and replay["resume_turn_key"] == key, replay
    assert (workspace / "validation-count.txt").read_text() == "1"
    assert fixture._quota_spend_count(runtime) == 1
    original_plan = json.loads(original_journal)["plan"]
    assert_run_rows(
        jsonl_rows(turns.parent / "runs/index.jsonl"),
        original_plan["transaction"]["settlement_plan"]["identity"],
        original_plan.get("goal_ref"), writebacks=1, debits=1,
    )
    assert (tmp_path / "provider.jsonl").read_bytes() == provider_log
    assert (receipt.read_bytes(), receipt.stat().st_mtime_ns) == original_receipt
    assert json.loads((workspace / "observation.json").read_text())["calls"] == 1


@pytest.mark.skipif(os.name != "posix", reason="private owner-checked receipt capture")
@pytest.mark.parametrize("source", ["capture", "response"])
@pytest.mark.parametrize("invalid", ['{"k":1,"k":2}', "NaN", "Infinity", "1e400"])
def test_recovery_rejects_ambiguous_or_nonfinite_json(tmp_path, monkeypatch, source, invalid):
    descriptor = host_recovery.GenericHostRecoveryDescriptor(("lookup-fixture",))
    journal = tmp_path / "turn.json"
    turn_key = "sha256:" + "1" * 64
    digest = host_recovery.capture_host_dispatch(
        journal, turn_key=turn_key, attempt=1, request="{}", argv=["fixture"],
        descriptor=descriptor, project=tmp_path,
    )
    if source == "capture":
        path = journal.with_suffix(".host-dispatch-1.capture")
        raw = path.read_bytes()[:-2] + b',"extra":' + invalid.encode() + b"}\n"
        path.write_bytes(raw)
        # Even a digest valid for these bytes cannot make the envelope well formed.
        digest = sha256(raw).hexdigest()

    calls = []

    def lookup(*args, on_stdout, **kwargs):
        calls.append(True)
        on_stdout('{"ok":true,"candidate":{"extra":' + invalid + "}}")
        return {"outcome": "exited", "returncode": 0, "output_complete": True}

    monkeypatch.setattr(host_recovery, "run_host_process", lookup)
    assert host_recovery.recover_host_candidate(
        journal, turn_key=turn_key, attempt=1, binding={"attempt": 1, "sha256": digest},
        argv=None, descriptor=descriptor, project=tmp_path, timeout_seconds=10,
    ) is None
    assert len(calls) == (1 if source == "response" else 0)
