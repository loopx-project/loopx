from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import time
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from loopx.control_plane.goals.first_party_host_admission import (
    FirstPartyHostGoalAdmission,
    FirstPartyHostRuntimeRejected,
)
from loopx.control_plane.projects.registry_codec import (
    source_session_registry_transaction,
)
from loopx.control_plane.turn_driver.codex_cli import (
    CODEX_CLI_SESSION_SCHEMA_VERSION,
    CODEX_STDIO_MCP_SERVER_SCHEMA_VERSION,
    _prompt,
    codex_cli_result_schema,
    codex_cli_session_binding,
    load_codex_cli_session,
    run_codex_cli_host,
)
from loopx.control_plane.turn_driver.executor import BuiltInHostError
from loopx.control_plane.turn_driver.subagent_execution_topology import (
    OPAQUE_REF_PATTERN,
)
from tests.control_plane.host_process_fixture import (
    COUNTER_PROCESS_SOURCE,
    write_python_host_fixture,
)


FAILURE_ENVELOPE_FIXTURES = (
    Path(__file__).parent / "fixtures" / "codex_failure_envelopes.json"
)
SOURCE_GOAL_REF = {
    "goal_id": "fixture-goal",
    "goal_instance_id": "ginst_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
}


def _source_admission(tmp_path: Path) -> FirstPartyHostGoalAdmission:
    registry = tmp_path / "source" / ".loopx" / "registry.json"
    payload = {
        "schema_version": "0.2",
        "registry_role": "project-local",
        "profile_id": "source_session_v1",
        "common_runtime_root": str(tmp_path / "runtime"),
        "projects": [],
        "goals": [
            {
                "id": "fixture-goal",
                "goal_instance_id": SOURCE_GOAL_REF["goal_instance_id"],
                "status": "active",
                "execution_authority": False,
            }
        ],
        "session_bindings": [],
        "session_receipts": [],
        "lifetime_receipts": [],
        "retired_goal_instances": [],
    }
    with source_session_registry_transaction(
        registry,
        operation="codex_host_goal_instance_test",
        create=lambda: payload,
    ) as transaction:
        transaction.commit(payload)
    return FirstPartyHostGoalAdmission.for_plan(
        registry_path=registry,
        goal_id="fixture-goal",
        planned_goal_ref=SOURCE_GOAL_REF,
    )


def _request(
    *,
    turn_key: str = "sha256:" + "a" * 64,
    session_action: str = "start_new",
) -> dict[str, object]:
    return {
        "schema_version": "loopx_turn_host_request_v0",
        "turn_key": turn_key,
        "route": "ready_for_host",
        "session": {
            "schema_version": "loopx_turn_session_binding_v0",
            "action": session_action,
        },
        "turn_envelope": {
            "schema_version": "loopx_turn_envelope_v0",
            "goal_id": "fixture-goal",
            "agent_id": "codex-fixture",
            "action": {
                "selected_todo": {
                    "todo_id": "todo_fixture0001",
                    "text": "Advance one public fixture",
                }
            },
        },
        "result_contract": {
            "schema_version": "loopx_turn_result_v0",
            "completed_phases": ["host_execute", "typed_result"],
        },
    }


@pytest.mark.skipif(os.name != "posix", reason="private dispatch requires POSIX ownership")
def test_codex_dispatch_requires_bound_effect_free_witness(tmp_path):
    from loopx.control_plane.turn_driver.host_recovery import (
        GenericHostRecoveryDescriptor, capture_host_dispatch, recover_host_candidate,
    )

    path = tmp_path / "turn.json"
    probe = """
import hashlib, json, sys
from pathlib import Path
data = sys.stdin.buffer.read()
assert json.loads(data)['turn_key'] == sys.argv[-1]
receipt = dict(dispatch_sha256=hashlib.sha256(data).hexdigest(), host_stopped=True, effects_absent=True)
receipt.update(json.loads(Path('override').read_text()))
print(json.dumps(receipt))
"""
    argv = (sys.executable, "-I", "-c", probe)
    descriptor = GenericHostRecoveryDescriptor(argv, "validator")
    witness = dict(turn_key="key", attempt=1, native_session_sha256="a" * 64, nonce="b" * 32)
    params = dict(path=path, turn_key="key", attempt=1, project=tmp_path, argv=["codex-cli"])
    digest = capture_host_dispatch(**params, request=json.dumps(witness), descriptor=descriptor)

    def lookup(override, validator="validator"):
        (tmp_path / "override").write_text(json.dumps(override))
        return recover_host_candidate(
            **params, binding={"attempt": 1, "sha256": digest}, timeout_seconds=10,
            descriptor=GenericHostRecoveryDescriptor(argv, validator), codex=True,
        )

    assert lookup({}, validator="changed") is None
    for invalid in ({"host_stopped": False}, {"effects_absent": 1}, {"dispatch_sha256": "0" * 64},
                    {"candidate": {}}, {"effects_absent": False}):
        assert lookup(invalid) is None
    assert lookup({}) == witness
    completion = {"turn_key": "key", "result_kind": "validated_completion"}
    assert lookup({"effects_absent": False, "candidate": completion}) == {**witness, "candidate": completion}
    assert lookup({"effects_absent": False, "candidate": completion, "host_stopped": False}) is None
    assert lookup({"effects_absent": False, "candidate": completion, "dispatch_sha256": "0" * 64}) is None


def test_unsettled_codex_dispatch_follows_todo_across_turn_keys(tmp_path):
    from loopx.control_plane.turn_driver.host_recovery import check_pending_codex_dispatch
    from loopx.control_plane.turn_driver.journal_store import LOOPX_TURN_JOURNAL_SCHEMA_VERSION

    first = tmp_path / ("a" * 64 + ".json")
    other = tmp_path / ("b" * 64 + ".json")
    plan = {"work_contract": {"selected_todo": {"todo_id": "original"}}}
    journal = {"schema_version": LOOPX_TURN_JOURNAL_SCHEMA_VERSION,
               "turn_key": f"sha256:{first.stem}", "status": "in_progress", "plan": plan}
    first.write_text(json.dumps(journal))
    check_pending_codex_dispatch(first, plan, publish=True)
    check_pending_codex_dispatch(first, plan)
    check_pending_codex_dispatch(other, {"work_contract": {"selected_todo": {"todo_id": "different"}}})
    for publish in (False, True):
        with pytest.raises(ValueError, match=first.stem):
            check_pending_codex_dispatch(other, plan, publish=publish)
    first.unlink()
    with pytest.raises(ValueError, match=first.stem):
        check_pending_codex_dispatch(other, plan)
    for status in ("failed", "stopped", "committed"):
        first.write_text(json.dumps({**journal, "status": status}))
        check_pending_codex_dispatch(other, plan)
    first.write_text(json.dumps({**journal, "status": "failed", "host_dispatch_capture": {}}))
    for publish in (False, True):
        with pytest.raises(ValueError, match=first.stem):
            check_pending_codex_dispatch(other, plan)


def _session_files(runtime_root: Path) -> list[Path]:
    # Session authority is a SHA-256 filename; lock diagnostics are not sessions.
    return [
        path for path in runtime_root.glob("goals/*/turn-sessions/*.json")
        if re.fullmatch(r"[0-9a-f]{64}\.json", path.name)
    ]


def _fake_codex(tmp_path: Path) -> tuple[Path, Path]:
    executable = tmp_path / "fake-codex"
    log_path = tmp_path / "codex-argv.jsonl"
    source = """#!/usr/bin/env python3
import json
import os
import pathlib
import re
import subprocess
import sys
import threading
import time

args = sys.argv[1:]
if "--version" in args:
    print("codex-cli 0.169.1", flush=True)
    raise SystemExit(0)
if "app-server" in args and "--help" in args:
    print("Usage: codex app-server [OPTIONS]", flush=True)
    raise SystemExit(0)


def _send(payload):
    sys.stdout.write(json.dumps(payload) + "\\n")
    sys.stdout.flush()


def _log_invocation(open_method, open_params, effort):
    log_env = os.environ.get("FAKE_CODEX_LOG")
    if not log_env:
        return
    row = list(args)
    cwd_val = open_params.get("cwd")
    if isinstance(cwd_val, str) and cwd_val:
        row.extend(["-C", cwd_val])
    if open_method == "thread/resume":
        row.append("resume")
        tid = open_params.get("threadId")
        if isinstance(tid, str) and tid:
            row.append(tid)
    model_val = open_params.get("model")
    if isinstance(model_val, str) and model_val:
        row.extend(["--model", model_val])
    if isinstance(effort, str) and effort:
        row.extend(["-c", f"model_reasoning_effort={json.dumps(effort)}"])
    cfg = open_params.get("config")
    if isinstance(cfg, dict) and isinstance(cfg.get("mcp_servers"), dict):
        for sname, sspec in cfg["mcp_servers"].items():
            if not isinstance(sspec, dict):
                continue
            if "command" in sspec:
                row.extend(["-c", f"mcp_servers.{sname}.command={json.dumps(sspec['command'])}"])
            if "args" in sspec:
                row.extend(["-c", f"mcp_servers.{sname}.args={json.dumps(sspec['args'])}"])
            if "enabled" in sspec:
                row.extend(["-c", f"mcp_servers.{sname}.enabled={json.dumps(sspec['enabled'])}"])
            if isinstance(sspec.get("env"), dict):
                for ek, ev in sspec["env"].items():
                    row.extend(["-c", f"mcp_servers.{sname}.env.{ek}={json.dumps(ev, ensure_ascii=False)}"])
    log = pathlib.Path(log_env)
    with log.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row) + "\\n")


def _sandbox_readback(cwd_val):
    for entry in args:
        if 'sandbox_mode="read-only"' in entry:
            return {"type": "readOnly"}
        if 'sandbox_mode="workspace-write"' in entry:
            return {"type": "workspaceWrite", "writableRoots": [cwd_val]}
        if "permissions.loopx_" in entry:
            return {"type": "readOnly"}
    return {"type": "dangerFullAccess"}


def _map_failure_info():
    category = os.environ.get("FAKE_CODEX_FAILURE_CATEGORY")
    raw_event = os.environ.get("FAKE_CODEX_FAILURE_EVENT")
    if category == "model":
        return {"message": "This model requires a newer version of Codex.", "codexErrorInfo": "modelNotFound"}
    if category in ("capacity-stderr", "capacity-event"):
        return {"message": "Server overloaded.", "codexErrorInfo": "serverOverloaded"}
    if raw_event:
        ev = json.loads(raw_event)
        err = ev.get("error") or (ev.get("response") or {}).get("error") or {}
        if isinstance(err, dict):
            if "codexErrorInfo" in err:
                return {"message": str(err.get("message") or "failed"), "codexErrorInfo": err["codexErrorInfo"]}
            code = str(err.get("code") or ev.get("code") or "").lower()
            code_map = {
                "insufficient_quota": "usageLimitExceeded",
                "quota_exceeded": "usageLimitExceeded",
                "rate_limit_exceeded": "rateLimitExceeded",
                "rate_limited": "rateLimitExceeded",
                "server_overloaded": "serverOverloaded",
                "unauthorized": "unauthorized",
            }
            if code in code_map:
                return {"message": str(err.get("message") or code), "codexErrorInfo": code_map[code]}
            status = err.get("httpStatusCode") or err.get("status_code")
            if status is not None and not code:
                return {"message": str(err.get("message") or "http error"), "codexErrorInfo": {"httpConnectionFailed": {"httpStatusCode": int(status)}}}
            return {"message": str(err.get("message") or "unknown error"), "codexErrorInfo": "unknown_provider_failure"}
    return {"message": "fixture failure", "codexErrorInfo": "unknown_provider_failure"}


open_method = ""
open_params = {}
thread_id = "session-fixture-0001"
effort = None
prompt = ""
turn_started = False

for raw_line in sys.stdin:
    line = raw_line.strip()
    if not line:
        continue
    msg = json.loads(line)
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {}
    if method == "initialize":
        _send({"id": req_id, "result": {"userAgent": "codex-cli/0.169.1"}})
    elif method == "initialized":
        continue
    elif method in ("thread/start", "thread/resume"):
        open_method = method
        open_params = params
        cwd_val = params.get("cwd") or os.getcwd()
        cfg = params.get("config") or {}
        effort = cfg.get("model_reasoning_effort")
        thread_id = params.get("threadId") or "session-fixture-0001"
        sleep_before = float(os.environ.get("FAKE_CODEX_BEFORE_SESSION_SLEEP", "0"))
        if sleep_before > 0:
            time.sleep(sleep_before)
        if os.environ.get("FAKE_CODEX_FAIL") == "1" and os.environ.get("FAKE_CODEX_FAILURE_CATEGORY") == "session":
            _log_invocation(open_method, open_params, effort)
            _send({"id": req_id, "error": {"code": -32600, "message": f"no rollout found for thread id {thread_id}"}})
            for _ in sys.stdin:
                pass
            raise SystemExit(0)
        if replacement := os.environ.get("FAKE_CODEX_OPEN_CONFIG"):
            config_path = pathlib.Path(os.environ["CODEX_HOME"]) / "config.toml"
            config_path.write_text(replacement, encoding="utf-8")
        reply = {
            "thread": {"id": thread_id, "cwd": cwd_val, "turns": []},
            "model": params.get("model") or "fixture-model",
            "approvalPolicy": "never",
            "sandbox": _sandbox_readback(cwd_val),
        }
        if effort:
            reply["reasoningEffort"] = effort
        _send({"id": req_id, "result": reply})
    elif method == "thread/settings/update":
        effort = params.get("reasoningEffort") or params.get("effort") or effort
        _send({"id": req_id, "result": {}})
        _send({
            "method": "thread/settings/updated",
            "params": {"threadId": thread_id, "threadSettings": {"reasoningEffort": effort}},
        })
    elif method == "thread/name/set":
        _send({"id": req_id, "result": {}})
    elif method == "turn/start":
        supplement = os.environ.get("FAKE_CODEX_SUPPLEMENT") if open_method == "thread/resume" else None
        if open_method == "thread/resume" and os.environ.get("FAKE_CODEX_SUPPLEMENT_BASELINE"):
            _send({"method": "thread/tokenUsage/updated", "params": {
                "threadId": thread_id, "turnId": "previous", "tokenUsage": {
                    "total": {"inputTokens": 90, "outputTokens": 7, "cachedInputTokens": 41},
                },
            }})
        prompt = "".join(
            part.get("text", "")
            for part in (params.get("input") or [])
            if isinstance(part, dict)
        )
        _send({"id": req_id, "result": {"turn": {"id": "turn-1", "status": "inProgress", "items": [], "error": None}}})
        _send({"method": "turn/started", "params": {"threadId": thread_id, "turn": {"id": "turn-1", "status": "inProgress", "items": [], "error": None}}})
        if os.environ.get("FAKE_CODEX_KILL_ON_START") == "1":
            import signal
            os.kill(os.getpid(), signal.SIGKILL)
        turn_started = True
        break
    elif req_id is not None:
        _send({"id": req_id, "result": {}})

if not turn_started:
    raise SystemExit(0)

interrupted = threading.Event()


def _control_reader():
    try:
        for raw in sys.stdin:
            text = raw.strip()
            if not text:
                continue
            try:
                ctrl = json.loads(text)
            except Exception:
                continue
            if ctrl.get("method") == "turn/interrupt":
                if ctrl.get("id") is not None:
                    _send({"id": ctrl["id"], "result": {}})
                interrupted.set()
                return
    finally:
        interrupted.set()


threading.Thread(target=_control_reader, daemon=True).start()

if os.environ.get("FAKE_CODEX_PROMPT_CAPTURE"):
    pathlib.Path(os.environ["FAKE_CODEX_PROMPT_CAPTURE"]).write_text(prompt, encoding="utf-8")
_log_invocation(open_method, open_params, effort)
selecting = (params.get("outputSchema") or {}).get("required") == ["todo_id"]
if selecting:
    scope = json.loads(prompt.splitlines()[-1])
    pathlib.Path(os.environ["FAKE_CODEX_SELECTION_LOG"]).write_text(json.dumps({
        "scope": scope, "method": open_method, "thread": thread_id, "sandbox": _sandbox_readback(cwd_val)["type"],
    }))
turn_key = "selection" if selecting else re.search(r'"turn_key":"([^"]+)"', prompt).group(1)
for event in json.loads(os.environ.get("FAKE_CODEX_TURN_EVENTS", "[]")):
    if isinstance(event, dict) and event.get("type") == "turn.completed" and isinstance(event.get("usage"), dict):
        u = event["usage"]
        if open_method == "thread/resume" and os.environ.get("FAKE_CODEX_SUPPLEMENT_BASELINE"):
            u = {"input_tokens": 211, "output_tokens": 12, "cached_input_tokens": 134}
        _send({
            "method": "thread/tokenUsage/updated",
            "params": {
                "threadId": thread_id,
                "turnId": "turn-1",
                "tokenUsage": {
                    "total": {
                        "inputTokens": u.get("input_tokens", 0),
                        "outputTokens": u.get("output_tokens", 0),
                        **({"cachedInputTokens": u["cached_input_tokens"]} if "cached_input_tokens" in u else {}),
                    }
                },
            },
        })
    elif isinstance(event, dict) and event.get("type") == "item.completed" and isinstance(event.get("item"), dict):
        _send({"method": "item/completed", "params": {"threadId": thread_id, "turnId": "turn-1", "item": event["item"]}})
if os.environ.get("FAKE_CODEX_FAIL") == "1":
    failure_stderr = os.environ.get("FAKE_CODEX_FAILURE_STDERR")
    if failure_stderr:
        print(failure_stderr, file=sys.stderr, flush=True)
    _send({
        "method": "turn/completed",
        "params": {
            "threadId": thread_id,
            "turn": {"id": "turn-1", "status": "failed", "items": [], "error": _map_failure_info()},
        },
    })
    time.sleep(0.05)
    raise SystemExit(0)
if os.environ.get("FAKE_CODEX_CHILD_MARKER"):
    marker = os.environ["FAKE_CODEX_CHILD_MARKER"]
    child = subprocess.Popen([
        sys.executable,
        "-c",
        __COUNTER_PROCESS_SOURCE__,
        marker,
        marker + ".pid",
        ".01",
    ])
    while not pathlib.Path(marker).exists():
        time.sleep(.01)
if os.environ.get("FAKE_CODEX_EFFECT_LOG"):
    with open(os.environ["FAKE_CODEX_EFFECT_LOG"], "a") as stream:
        stream.write("X")
if os.environ.get("FAKE_CODEX_SLEEP"):
    if interrupted.wait(float(os.environ["FAKE_CODEX_SLEEP"])):
        _send({
            "method": "turn/completed",
            "params": {
                "threadId": thread_id,
                "turn": {"id": "turn-1", "status": "interrupted", "items": [], "error": None},
            },
        })
        time.sleep(0.05)
        raise SystemExit(0)
result = {
    "schema_version": "loopx_turn_result_v0",
    "turn_key": turn_key,
    "result_kind": "validated_progress",
    "completed_phases": ["host_execute", "typed_result"],
    "classification": "fixture_progress",
    "recommended_action": "Continue the public fixture",
    "next_action": "Run the next public fixture check",
    "delivery_batch_scale": "implementation",
    "delivery_outcome": "outcome_progress",
    "vision_unchanged_reason": "The fixture objective remains unchanged.",
    "summary": "One public fixture advanced.",
    "work_evidence": ["artifact:fixture-change"],
    "validation_evidence": ["check:fixture-validation"]
}
result.update(json.loads(os.environ.get("FAKE_CODEX_RESULT_FIELDS", "{}")))
if selecting:
    # Preserve the exact host message, including ambiguous or invalid JSON.
    supplement = os.environ["FAKE_CODEX_SELECTION"]
final_text = supplement or os.environ.get("FAKE_CODEX_RAW_FINAL", json.dumps(result))

_send({
    "method": "item/completed",
    "params": {
        "threadId": thread_id,
        "turnId": "turn-1",
        "item": {
            "id": "msg-1", "type": "agentMessage", "text": final_text,
            "phase": os.environ.get("FAKE_CODEX_ANSWER_PHASE", "final_answer"),
        },
    },
})
_send({
    "method": "turn/completed",
    "params": {
        "threadId": thread_id,
        "turn": {"id": "turn-1", "status": "completed", "items": [], "error": None},
    },
})
interrupted.wait(5)
"""
    executable = write_python_host_fixture(
        executable,
        source.replace(
            "__COUNTER_PROCESS_SOURCE__",
            repr(COUNTER_PROCESS_SOURCE),
        ),
    )
    return executable, log_path


def _run_fixture_codex(request, runtime_root, project, executable):
    return run_codex_cli_host(
        request,
        runtime_root=runtime_root,
        project=project,
        codex_bin=str(executable),
        timeout_seconds=5,
    )


def _capture_fake_codex_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    failure_category: str | None = None,
    failure_event: dict[str, object] | None = None,
    failure_stderr: str | None = None,
    stderr_first: bool = False,
) -> tuple[BuiltInHostError, Path]:
    executable, log_path = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log_path))
    monkeypatch.setenv("FAKE_CODEX_FAIL", "1")
    if failure_category is not None:
        monkeypatch.setenv("FAKE_CODEX_FAILURE_CATEGORY", failure_category)
    if failure_event is not None:
        monkeypatch.setenv("FAKE_CODEX_FAILURE_EVENT", json.dumps(failure_event))
    if failure_stderr is not None:
        monkeypatch.setenv("FAKE_CODEX_FAILURE_STDERR", failure_stderr)
    if stderr_first:
        monkeypatch.setenv("FAKE_CODEX_FAILURE_STDERR_FIRST", "1")
    runtime_root = tmp_path / "runtime"
    project = tmp_path / "project"
    project.mkdir()
    request = _request()

    with pytest.raises(BuiltInHostError) as exc_info:
        _run_fixture_codex(request, runtime_root, project, executable)
    return exc_info.value, runtime_root


def test_codex_cli_reads_final_turn_result_after_structured_commentary(tmp_path, monkeypatch):
    executable, host_log = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(host_log))
    monkeypatch.setenv("FAKE_CODEX_TURN_EVENTS", json.dumps([{
        "type": "item.completed",
        "item": {"id": "commentary-1", "type": "agentMessage", "phase": "commentary",
                 "text": json.dumps({"summary": "This draft is not the Turn result."})},
    }]))
    project = tmp_path / "project"
    project.mkdir()

    result = _run_fixture_codex(_request(), tmp_path / "runtime", project, executable)

    assert result["result_kind"] == "validated_progress"
    assert result["summary"] == "One public fixture advanced."


def test_codex_cli_rejects_valid_turn_result_delivered_only_as_commentary(tmp_path, monkeypatch):
    executable, host_log = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(host_log))
    # Keep the same valid progress payload and Turn key as the successful final answer.
    monkeypatch.setenv("FAKE_CODEX_ANSWER_PHASE", "commentary")
    project = tmp_path / "project"
    project.mkdir()

    with pytest.raises(BuiltInHostError, match="codex_cli_final_result_missing"):
        _run_fixture_codex(_request(), tmp_path / "runtime", project, executable)


@pytest.mark.parametrize("kind", ["wait", "user_action_required", "iteration_failed"])
@pytest.mark.parametrize("with_profile", [False, True])
def test_codex_cli_stop_null_evidence_reaches_executor(tmp_path, monkeypatch, kind, with_profile):
    from loopx.control_plane.turn_driver.executor import validate_loopx_turn_host_result

    executable, log_path = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log_path))
    monkeypatch.setenv("FAKE_CODEX_RESULT_FIELDS", json.dumps({
        "result_kind": kind, "work_evidence": None, "validation_evidence": None,
        "delivery_batch_scale": "", "delivery_outcome": "", "vision_unchanged_reason": "",
        "path_delta_mode": "", "agent_vision_json": "", "progress_observation_json": "",
    }))
    request = _request()
    if with_profile:
        request["turn_envelope"]["contract_capsule"] = {
            "execution_profile": {"work_kind": "engineering_change"}
        }
    result = run_codex_cli_host(request, runtime_root=tmp_path / "runtime",
        project=tmp_path, codex_bin=str(executable), timeout_seconds=5)
    assert "work_evidence" not in result and "validation_evidence" not in result
    verdict = validate_loopx_turn_host_result({"transaction": {"turn_key": request["turn_key"]}}, result)
    assert verdict["ok"], verdict["errors"]


@pytest.mark.parametrize("with_profile", [False, True])
def test_codex_cli_result_schema_requires_only_bounded_contract_fields(with_profile) -> None:
    request = _request()
    if with_profile:
        request["turn_envelope"]["contract_capsule"] = {
            "execution_profile": {"work_kind": "engineering_change"}
        }
    schema = codex_cli_result_schema(request)

    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"])
    assert not {"allOf", "if", "then"}.intersection(schema)
    for field in ("work_evidence", "validation_evidence"):
        assert schema["properties"][field]["type"] == ["array", "null"]
    assert schema["properties"]["work_evidence"]["minItems"] == 1
    assert "minItems" not in schema["properties"]["validation_evidence"]
    assert "raw_trajectory" not in schema["properties"]
    assert "stdout" not in schema["properties"]
    assert "child_execution_receipts" not in schema["properties"]
    request = _request()
    request["subagent_execution_topology"] = {
        "schema_version": "subagent_execution_topology_v0"
    }
    enabled_schema = codex_cli_result_schema(request)
    receipt_properties = enabled_schema["properties"]["child_execution_receipts"][
        "items"
    ]["properties"]
    assert "task_packet_digest" in receipt_properties
    assert receipt_properties["context_mode"]["enum"] == [
        "forked_snapshot",
        "fresh",
        "resume",
    ]
    assert receipt_properties["runtime_id"] == {
        "type": "string",
        "enum": ["codex-cli"],
    }
    assert (
        receipt_properties["evidence_refs"]["items"]["pattern"]
        == OPAQUE_REF_PATTERN
    )
    assert receipt_properties["evidence_refs"]["minItems"] == 1
    assert {
        field: schema["properties"][field]["maxLength"]
        for field in (
            "classification",
            "recommended_action",
            "next_action",
            "vision_unchanged_reason",
            "summary",
        )
    } == {
        "classification": 120,
        "recommended_action": 1_200,
        "next_action": 1_200,
        "vision_unchanged_reason": 240,
        "summary": 400,
    }


def test_codex_cli_prompt_isolates_subagent_instructions_to_enabled_request() -> None:
    request = _request()

    disabled_prompt = _prompt(request)
    assert "spawn_agent" not in disabled_prompt
    assert "subagent_execution_topology" not in disabled_prompt

    request["subagent_execution_topology"] = {
        "schema_version": "subagent_execution_topology_v0"
    }
    prompt = _prompt(request)
    assert "execute the separate host_adapter projection" in prompt
    assert 'fresh maps to fork_turns="none"' in prompt
    assert 'forked_snapshot maps to fork_turns="all"' in prompt
    assert "never infer native arguments inside the generic LoopX task packet" in prompt
    assert "set runtime_id to the stable host id codex-cli" in prompt
    assert "Never use an executable, workspace, session-file" in prompt
    assert "opaque evidence_refs such as artifact:child-result" in prompt


def test_codex_cli_observes_failed_usage_with_the_native_default_model(tmp_path, monkeypatch):
    executable, _ = _fake_codex(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("FAKE_CODEX_FAIL", "1")
    monkeypatch.setenv("FAKE_CODEX_TURN_EVENTS", json.dumps([{
        "type": "turn.completed",
        "usage": {"input_tokens": 91, "cached_input_tokens": 44, "output_tokens": 7},
    }]))
    measurements = []

    with pytest.raises(BuiltInHostError):
        run_codex_cli_host(
            _request(), runtime_root=tmp_path / "runtime", project=project,
            codex_bin=str(executable), on_usage_observed=measurements.append,
        )

    assert measurements == [{
        "input_tokens": 91, "cache_tokens": 44, "output_tokens": 7, "model": "fixture-model",
    }]


@pytest.mark.parametrize("case", ["supplied", "missing", "again", "drift", "extra", "no_baseline", "completed", "wrong_key"])
def test_codex_gap_supplement_is_read_only_bound_and_not_repeated(tmp_path, monkeypatch, case):
    executable, log_path = _fake_codex(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    observed = []
    capture = tmp_path / "prompt"
    req = _request()
    observation = json.dumps({
        "schema_version": "typed_progress_observation_v0", "result_class": "blocked",
        "work_item_id": "todo_fixture0001", "blocker_id": "queue-ready", "evidence_ids": ["check:fixture-validation"],
    })
    original = {"delivery_outcome": "outcome_gap", "progress_observation_json": observation if case == "supplied" else ""}
    if case == "completed":
        original["result_kind"] = "validated_completion"
    if case == "wrong_key":
        original["turn_key"] = "other"
    supplement = {"turn_key": req["turn_key"], "progress_observation_json": observation}
    if case == "again":
        supplement["progress_observation_json"] = ""
    elif case == "drift":
        supplement["turn_key"] = "different"
    elif case == "extra":
        supplement["delivery_outcome"] = "outcome_progress"
    for name, value in {
        "LOG": str(log_path), "PROMPT_CAPTURE": str(capture), "RESULT_FIELDS": json.dumps(original),
        "SUPPLEMENT": json.dumps(supplement), "TURN_EVENTS": json.dumps([{
            "type": "turn.completed", "usage": {"input_tokens": 90, "cached_input_tokens": 41, "output_tokens": 7},
        }]),
    }.items():
        monkeypatch.setenv("FAKE_CODEX_" + name, value)
    if case != "no_baseline":
        monkeypatch.setenv("FAKE_CODEX_SUPPLEMENT_BASELINE", "1")
    result = run_codex_cli_host(
        req, runtime_root=tmp_path / "runtime", project=project, codex_bin=str(executable),
        sandbox="workspace-write", model="fixture-model", timeout_seconds=30, on_usage_observed=observed.append,
    )
    commands = [json.loads(row) for row in log_path.read_text().splitlines()]
    count = 2 if case in {"missing", "again", "drift", "extra", "no_baseline"} else 1
    assert len(commands) == count
    assert result["delivery_outcome"] == "outcome_gap"
    assert result["progress_observation_json"] == (observation if case in {"supplied", "missing", "no_baseline"} else "")
    assert result["classification"] == "fixture_progress"
    counts = (211, 134, 12) if count == 2 else (90, 41, 7)
    expected = {"model": "fixture-model", "input_tokens": counts[0], "cache_tokens": counts[1], "output_tokens": counts[2]}
    assert observed == ([] if case == "no_baseline" else [expected])
    if count == 2:
        assert "resume" in commands[-1] and "session-fixture-0001" in commands[-1]
        assert "read-only" in " ".join(commands[-1])
        prompt = capture.read_text()
        assert "blocked" in prompt and "todo_fixture0001" in prompt and req["turn_key"] in prompt
        assert "Turn request:" not in prompt


@pytest.mark.parametrize("change", ["stop", "new_authority", "new_session"])
def test_codex_gap_supplement_rechecks_original_authority(tmp_path, monkeypatch, change):
    from loopx.control_plane.projects.registry_codec import project_registry_transaction

    executable, log = _fake_codex(tmp_path)
    registry_path = tmp_path / "registry.json"
    runtime = tmp_path / "runtime"
    _write_resume_registry(registry_path, tmp_path, scopes=["**"])
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    monkeypatch.setenv("FAKE_CODEX_RESULT_FIELDS", json.dumps({
        "delivery_outcome": "outcome_gap", "progress_observation_json": "",
    }))

    def after_work(stored):
        if change == "new_session":
            _session_files(runtime)[0].write_text(json.dumps({**stored, "session_id": "replacement"}))
            return
        with project_registry_transaction(registry_path, operation="fixture_update") as tx:
            registry = tx.payload_copy()
            goal = registry["goals"][0]
            if change == "stop":
                goal["activation"] = {
                    "schema_version": "loopx_goal_activation_v1", "state": "stopped",
                    "updated_at": "2026-10-10T12:00:00Z", "reason": "Owner stopped the Goal",
                }
            else:
                goal["project_root"] = str(tmp_path / "replacement")
            tx.commit(registry)

    expected = {
        "stop": "goal_stopped", "new_authority": "stale_goal_authority", "new_session": "session_binding_changed",
    }
    with pytest.raises((FirstPartyHostRuntimeRejected, BuiltInHostError), match=expected[change]):
        run_codex_cli_host(
            _request(), runtime_root=runtime, project=tmp_path, registry_path=registry_path,
            codex_bin=str(executable), on_session_stored=after_work, sandbox="workspace-write",
        )
    assert len(log.read_text().splitlines()) == 1
    if change == "new_session":
        assert json.loads(_session_files(runtime)[0].read_text())["session_id"] == "replacement"


@pytest.mark.parametrize("sandbox", ["read-only", "workspace-write", "danger-full-access"])
def test_codex_cli_host_starts_then_resumes_opaque_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sandbox: str,
) -> None:
    executable, log_path = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log_path))
    runtime_root = tmp_path / "runtime"
    project = tmp_path / "project"
    project.mkdir()
    first_request = _request()

    first = run_codex_cli_host(
        first_request,
        runtime_root=runtime_root,
        project=project,
        codex_bin=str(executable),
        sandbox=sandbox,
        model="gpt-5.6-sol",
        reasoning_effort="xhigh",
        timeout_seconds=5,
    )
    with pytest.raises(RuntimeError, match="binding changed after planning"):
        run_codex_cli_host(
            _request(turn_key="sha256:" + "c" * 64),
            runtime_root=runtime_root,
            project=project,
            codex_bin=str(executable),
            timeout_seconds=5,
        )
    second_request = _request(
        turn_key="sha256:" + "b" * 64,
        session_action="resume",
    )
    second = run_codex_cli_host(
        second_request,
        runtime_root=runtime_root,
        project=project,
        codex_bin=str(executable),
        sandbox=sandbox,
        model="gpt-5.6-sol",
        reasoning_effort="xhigh",
        timeout_seconds=5,
    )

    assert first["turn_key"] == first_request["turn_key"]
    assert second["turn_key"] == second_request["turn_key"]
    argv_rows = [
        json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()
    ]
    assert "resume" not in argv_rows[0]
    assert "resume" in argv_rows[1]
    assert "session-fixture-0001" in argv_rows[1]
    for argv in argv_rows:
        assert argv[argv.index("--model") + 1] == "gpt-5.6-sol"
        config_values = [
            argv[index + 1]
            for index, value in enumerate(argv)
            if value == "-c"
        ]
        assert 'model_reasoning_effort="xhigh"' in config_values
    resume_argv = argv_rows[1]
    assert resume_argv[resume_argv.index("-c") + 1] == (
        f'sandbox_mode="{sandbox}"'
    )
    assert resume_argv[resume_argv.index("-C") + 1] == str(project)
    assert resume_argv.index("-C") < resume_argv.index("resume")

    envelope = first_request["turn_envelope"]
    assert isinstance(envelope, dict)
    binding = codex_cli_session_binding(runtime_root, envelope)
    assert binding == {
        "schema_version": "loopx_turn_session_binding_v0",
        "goal_id": "fixture-goal",
        "agent_id": "codex-fixture",
        "todo_id": "todo_fixture0001",
    }
    lineage = {key: binding[key] for key in ("goal_id", "agent_id", "todo_id")}
    session = load_codex_cli_session(runtime_root, lineage=lineage)
    assert session is not None
    assert session["schema_version"] == CODEX_CLI_SESSION_SCHEMA_VERSION
    assert set(session) == {
        "schema_version",
        "goal_id",
        "agent_id",
        "todo_id",
        "host",
        "session_id",
    }
    session_paths = _session_files(runtime_root)
    assert len(session_paths) == 1
    if os.name != "nt":  # POSIX mode bits do not express Windows ACLs.
        assert stat.S_IMODE(session_paths[0].stat().st_mode) == 0o600
    persisted = session_paths[0].read_text(encoding="utf-8")
    assert "raw_trajectory" not in persisted
    assert "private_material" not in persisted


@pytest.mark.parametrize("scope", ["todo", "agent"])
def test_codex_session_scope_across_todos(tmp_path, monkeypatch, scope):
    executable, log_path = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log_path))
    project = tmp_path / "project"
    project.mkdir()
    runtime_root = tmp_path / "runtime"
    first = _request()
    first["session"]["context_policy"] = {"mode": "resume", "binding_scope": scope}
    run_codex_cli_host(first, runtime_root=runtime_root, project=project,
                       codex_bin=str(executable), timeout_seconds=5)
    second = _request(turn_key="sha256:" + "b" * 64,
                      session_action="resume" if scope == "agent" else "start_new")
    second["turn_envelope"]["action"]["selected_todo"]["todo_id"] = "todo_successor"
    second["session"]["context_policy"] = {"mode": "resume", "binding_scope": scope}
    run_codex_cli_host(second, runtime_root=runtime_root, project=project,
                       codex_bin=str(executable), timeout_seconds=5)
    calls = [json.loads(line) for line in log_path.read_text().splitlines()]
    assert ("resume" in calls[1]) is (scope == "agent")
    if scope == "agent":
        assert "session-fixture-0001" in calls[1]
    assert len(_session_files(runtime_root)) == (1 if scope == "agent" else 2)


def test_agent_resume_rejects_changed_profile_before_launch(tmp_path, monkeypatch):
    executable, log = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    request = _request()
    request["session"]["context_policy"] = {"mode": "resume", "binding_scope": "agent"}
    options = dict(runtime_root=tmp_path / "runtime", project=tmp_path, codex_bin=str(executable))
    run_codex_cli_host(request, model="fixture-model", **options)
    request["session"]["action"] = "resume"
    with pytest.raises(ValueError, match="profile changed"):
        run_codex_cli_host(request, model="another-model", **options)
    assert len(log.read_text().splitlines()) == 1


@pytest.mark.parametrize("case", ["new", "empty-table", "nested", "foreign", "changed-setting", "explicit-trust", "read-only", "resume"])
def test_agent_turn_checks_the_codex_profile_loaded_at_native_open(tmp_path, monkeypatch, case):
    from loopx.workflow_skill_install import ensure_turn_codex_workflow_skills

    executable, log = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    home = tmp_path / "codex"
    home.mkdir()
    # Measure the native open against a prepared home. Installation has
    # separate coverage and should not consume the session's launch deadline.
    assert ensure_turn_codex_workflow_skills(home)["ok"]
    config = home / "config.toml"
    monkeypatch.setenv("CODEX_HOME", str(home))
    repo = tmp_path / "project"
    project = repo / "nested" if case == "nested" else repo
    project.mkdir(parents=True)
    (repo / ".git").mkdir()
    target = tmp_path / "other" if case == "foreign" else repo
    trust = "[projects." + json.dumps(str(target)) + "]\n"
    original = "disable_response_storage = true\n"
    initial_project = (
        trust + 'trust_level = "untrusted"\n' if case == "explicit-trust"
        else trust if case == "empty-table"
        else ""
    )
    config.write_text(original + initial_project)
    opened = ("disable_response_storage = 1\n" if case == "changed-setting" else original)
    opened += trust + 'trust_level = "trusted"\n'
    runtime = tmp_path / "runtime"
    options = dict(runtime_root=runtime, project=project, codex_bin=str(executable),
                   sandbox="read-only" if case == "read-only" else "workspace-write", timeout_seconds=5)
    first = _request()
    first["session"]["context_policy"] = {"mode": "fresh", "binding_scope": "agent"}
    second = _request(turn_key="sha256:" + "b" * 64, session_action="resume")
    second["turn_envelope"]["action"]["selected_todo"]["todo_id"] = "todo_successor"
    second["session"]["context_policy"] = {"mode": "resume", "binding_scope": "agent"}

    if case == "resume":
        run_codex_cli_host(first, **options)
        before = _session_files(runtime)[0].read_bytes()
        monkeypatch.setenv("FAKE_CODEX_OPEN_CONFIG", opened)
        with pytest.raises(BuiltInHostError, match="codex_cli_profile_changed_at_open"):
            run_codex_cli_host(second, **options)
        assert len(log.read_text().splitlines()) == 1
        assert _session_files(runtime)[0].read_bytes() == before
        return

    monkeypatch.setenv("FAKE_CODEX_OPEN_CONFIG", opened)
    if case in {"new", "empty-table", "nested"}:
        run_codex_cli_host(first, **options)
        assert config.read_text() == opened
        run_codex_cli_host(second, **options)
        calls = [json.loads(line) for line in log.read_text().splitlines()]
        assert len(calls) == 2 and "session-fixture-0001" in calls[1]
    else:
        with pytest.raises(BuiltInHostError, match="codex_cli_profile_changed_at_open"):
            run_codex_cli_host(first, **options)
        assert not log.exists()
        assert not _session_files(runtime)


def _write_resume_registry(path, project, *, scopes, expired=False, active=True):
    entry = {"write_scope": scopes, "source": "operator-test", "decision": "approve",
             "status": "active", "recorded_at": "2025-01-01T00:00:00Z"}
    if expired:
        entry["expires_at"] = "2025-01-02T00:00:00Z"
    path.write_text(json.dumps({"schema_version": "0.2", "projects": [], "goals": [{
        "id": "fixture-goal", "status": "active" if active else "retired", "repo": str(project),
        "coordination": {"registered_agents": ["codex-fixture"],
                         "checkpointed_boundary_authority": [entry]},
    }]}))


def test_approved_agent_write_resume_preserves_native_session(tmp_path, monkeypatch):
    executable, log = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    project = tmp_path / "project"
    project.mkdir()
    registry = tmp_path / "registry.json"
    _write_resume_registry(registry, project, scopes=["**"])
    request = _request()
    request["session"]["context_policy"] = {"mode": "resume", "binding_scope": "agent"}
    options = dict(runtime_root=tmp_path / "runtime", project=project, codex_bin=str(executable),
                   registry_path=registry)
    run_codex_cli_host(request, sandbox="read-only", **options)
    request["session"]["action"] = "resume"
    # Omitting a policy on a later wake preserves an existing restriction,
    # even when the registry would allow an explicit workspace upgrade.
    run_codex_cli_host(request, **options)
    run_codex_cli_host(request, sandbox="workspace-write", **options)
    run_codex_cli_host(request, sandbox="workspace-write", **options)
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert len(calls) == 4
    assert all("resume" in call and "session-fixture-0001" in call for call in calls[1:])
    assert all('sandbox_mode="read-only"' in call for call in calls[:2])
    assert all('sandbox_mode="workspace-write"' in call for call in calls[2:])
    assert len(_session_files(tmp_path / "runtime")) == 1


def test_source_session_storage_observation_does_not_authorize_write_resume(tmp_path, monkeypatch):
    from loopx.capabilities.native_chat.project_context import coordination_runtime_root

    executable, log = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    project = tmp_path / "project"
    project.mkdir()
    admission = _source_admission(tmp_path)
    with source_session_registry_transaction(
        admission.registry_path, operation="fixture_lifecycle_workspace_approval"
    ) as transaction:
        payload = transaction.payload_copy()
        goal = payload["goals"][0]
        goal["repo"] = str(project)
        goal["coordination"] = {
            "registered_agents": ["codex-fixture"],
            "checkpointed_boundary_authority": [{
                "write_scope": ["**"], "source": "operator-test", "decision": "approve",
                "status": "active", "recorded_at": "2025-01-01T00:00:00Z",
            }],
        }
        transaction.commit(payload)
    assert coordination_runtime_root(admission.registry_path, tmp_path / "chat") == tmp_path / "runtime"
    request = _request()
    request["goal_ref"] = SOURCE_GOAL_REF
    request["session"]["context_policy"] = {"mode": "resume", "binding_scope": "agent"}
    options = dict(runtime_root=tmp_path / "runtime", project=project,
                   codex_bin=str(executable), registry_path=admission.registry_path,
                   goal_admission=admission)
    run_codex_cli_host(request, sandbox="read-only", **options)
    binding = _session_files(tmp_path / "runtime")[0]
    original_binding = binding.read_bytes()
    original_registry = admission.registry_path.read_bytes()
    request["session"]["action"] = "resume"
    with pytest.raises(ValueError, match="profile changed"):
        run_codex_cli_host(request, sandbox="workspace-write", **options)
    assert len(log.read_text().splitlines()) == 1
    assert binding.read_bytes() == original_binding
    assert admission.registry_path.read_bytes() == original_registry


@pytest.mark.parametrize("field", ["expires_at", "fresh_until"])
@pytest.mark.parametrize("value", [
    "not-an-iso-timestamp", "2026-02-30T00:00:00Z", 0, 20990101, False, [], {},
    "0001-01-01T00:00:00+01:00",
])
def test_malformed_expiry_refuses_write_resume_without_binding_or_host_effects(
    tmp_path, monkeypatch, field, value,
):
    executable, log = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    project = tmp_path / "project"
    project.mkdir()
    registry = tmp_path / "registry.json"
    _write_resume_registry(registry, project, scopes=["**"])
    request = _request()
    request["session"]["context_policy"] = {"mode": "resume", "binding_scope": "agent"}
    options = dict(runtime_root=tmp_path / "runtime", project=project,
                   codex_bin=str(executable), registry_path=registry)
    run_codex_cli_host(request, sandbox="read-only", **options)
    binding = _session_files(tmp_path / "runtime")[0]
    original_binding = binding.read_bytes()
    payload = json.loads(registry.read_text())
    entry = payload["goals"][0]["coordination"]["checkpointed_boundary_authority"][0]
    entry[field] = value
    registry.write_text(json.dumps(payload))
    invalid_registry = registry.read_bytes()
    request["session"]["action"] = "resume"
    with pytest.raises(ValueError, match="profile changed"):
        run_codex_cli_host(request, sandbox="workspace-write", **options)
    assert len(log.read_text().splitlines()) == 1
    assert binding.read_bytes() == original_binding
    assert registry.read_bytes() == invalid_registry

    # Correcting current source approval permits the same native Session.
    entry[field] = "2099-01-01T00:00:00Z"
    registry.write_text(json.dumps(payload))
    run_codex_cli_host(request, sandbox="workspace-write", **options)
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert len(calls) == 2
    assert "resume" in calls[1] and "session-fixture-0001" in calls[1]
    assert json.loads(binding.read_text())["session_id"] == "session-fixture-0001"
    assert len(_session_files(tmp_path / "runtime")) == 1


@pytest.mark.parametrize("case", ["missing", "expired", "inactive", "file", "sibling", "parent",
                                  "model", "home", "mcp", "unregistered", "projection"])
def test_write_resume_rejects_unapproved_or_other_profile_changes(tmp_path, monkeypatch, case):
    executable, log = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    project = tmp_path / "project"
    project.mkdir()
    worker = project / "worker"
    worker.mkdir()
    registry = tmp_path / "registry.json"
    scopes = {"file": ["worker/result.json"], "sibling": ["other/**"],
              "parent": ["worker/../**"]}.get(case, ["worker/**"])
    _write_resume_registry(registry, project, scopes=scopes, expired=case == "expired")
    if case in {"unregistered", "projection"}:
        payload = json.loads(registry.read_text())
        coordination = payload["goals"][0]["coordination"]
        if case == "unregistered":
            coordination["registered_agents"] = ["another-agent"]
        else:
            coordination["checkpointed_boundary_authority"] = {
                "active_count": 1, "active_write_scope": ["worker/**"]}
        registry.write_text(json.dumps(payload))
    request = _request()
    request["session"]["context_policy"] = {"mode": "resume", "binding_scope": "agent"}
    options = dict(runtime_root=tmp_path / "runtime", project=worker, codex_bin=str(executable),
                   registry_path=None if case == "missing" else registry, model="fixture-model")
    run_codex_cli_host(request, sandbox="read-only", **options)
    if case == "inactive":
        _write_resume_registry(registry, project, scopes=scopes, active=False)
    request["session"]["action"] = "resume"
    if case == "model":
        options["model"] = "another-model"
    if case == "home":
        monkeypatch.setenv("CODEX_HOME", str(tmp_path / "different-home"))
    if case == "mcp":
        options["mcp_server"] = {"schema_version": CODEX_STDIO_MCP_SERVER_SCHEMA_VERSION,
                                  "name": "changed", "command": [sys.executable, "server.py"]}
    with pytest.raises(ValueError, match="profile changed"):
        run_codex_cli_host(request, sandbox="workspace-write", **options)
    assert len(log.read_text().splitlines()) == 1


def test_agent_binding_still_requires_exact_goal_lifetime(tmp_path, monkeypatch):
    from loopx.control_plane.goals import first_party_host_admission

    executable, log = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    admission = _source_admission(tmp_path)
    request = _request()
    request["goal_ref"] = SOURCE_GOAL_REF
    request["session"]["context_policy"] = {"mode": "resume", "binding_scope": "agent"}
    run_codex_cli_host(request, runtime_root=tmp_path / "runtime", project=tmp_path,
                       codex_bin=str(executable), goal_admission=admission)

    def unexpected_writer_lock(*args, **kwargs):
        pytest.fail("read-only session inspection took the writer lock")

    with monkeypatch.context() as inspection:
        inspection.setattr(first_party_host_admission, "exclusive_cross_runtime_file_lock", unexpected_writer_lock)
        assert codex_cli_session_binding(
            tmp_path / "runtime", request["turn_envelope"],
            session_scope="agent", goal_admission=admission, read_only=True,
        )["agent_id"] == "codex-fixture"

    with source_session_registry_transaction(admission.registry_path, operation="fixture_new_lifetime") as transaction:
        registry = transaction.payload_copy()
        registry["goals"][0]["goal_instance_id"] = "ginst_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
        transaction.commit(registry)
    with pytest.raises(RuntimeError, match="first-party Host runtime rejected"):
        codex_cli_session_binding(tmp_path / "runtime", request["turn_envelope"],
                                  session_scope="agent", goal_admission=admission)
    with pytest.raises(RuntimeError, match="first-party Host runtime rejected"):
        codex_cli_session_binding(tmp_path / "runtime", request["turn_envelope"],
                                  session_scope="agent", goal_admission=admission, read_only=True)
    request["session"]["context_policy"]["mode"] = "fresh"
    with pytest.raises(RuntimeError, match="first-party Host runtime rejected"):
        run_codex_cli_host(request, runtime_root=tmp_path / "runtime", project=tmp_path,
                           codex_bin=str(executable), goal_admission=admission)
    assert len(log.read_text().splitlines()) == 1


def test_stopped_source_goal_rejects_resume_before_provider_launch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executable, log = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    admission = _source_admission(tmp_path)
    request = _request()
    request["goal_ref"] = SOURCE_GOAL_REF
    request["session"]["context_policy"] = {
        "mode": "resume",
        "binding_scope": "agent",
    }
    options = {
        "runtime_root": tmp_path / "runtime",
        "project": tmp_path,
        "codex_bin": str(executable),
        "goal_admission": admission,
    }
    run_codex_cli_host(request, **options)
    binding, = _session_files(tmp_path / "runtime")
    original_binding = binding.read_bytes()

    with source_session_registry_transaction(
        admission.registry_path,
        operation="fixture_stop_goal",
    ) as transaction:
        registry = transaction.payload_copy()
        registry["goals"][0]["activation"] = {
            "schema_version": "loopx_goal_activation_v1",
            "state": "stopped",
            "updated_at": "2026-10-10T12:00:00Z",
            "reason": "Owner paused the Goal",
        }
        transaction.commit(registry)

    request["session"]["action"] = "resume"
    with pytest.raises(FirstPartyHostRuntimeRejected) as error:
        run_codex_cli_host(request, **options)

    assert error.value.code == "goal_stopped"
    assert len(log.read_text().splitlines()) == 1
    assert binding.read_bytes() == original_binding


@pytest.mark.parametrize("context", ["fresh", "resume"])
def test_executable_legacy_goal_stop_after_selection_prevents_host_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, context: str,
) -> None:
    from loopx.control_plane.projects.registry_codec import project_registry_transaction
    from loopx.control_plane.turn_driver import codex_cli

    executable, log = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    registry_path = tmp_path / "registry.json"
    _write_resume_registry(registry_path, tmp_path, scopes=["**"])
    request = _request()
    request["session"]["context_policy"] = {"mode": "resume", "binding_scope": "agent"}
    options = {"runtime_root": tmp_path / "runtime", "project": tmp_path,
               "codex_bin": str(executable), "registry_path": registry_path}
    run_codex_cli_host(request, **options)
    binding = _session_files(tmp_path / "runtime")[0]
    original_binding = binding.read_bytes()
    original_input = codex_cli.prepare_codex_cli_input

    def stop_before_dispatch(current):
        with project_registry_transaction(registry_path, operation="fixture_stop_before_launch") as transaction:
            registry = transaction.payload_copy()
            registry["goals"][0]["activation"] = {
                "schema_version": "loopx_goal_activation_v1", "state": "stopped",
                "updated_at": "2026-10-10T12:00:00Z", "reason": "Owner stopped this Goal",
            }
            transaction.commit(registry)
        return original_input(current)

    monkeypatch.setattr(codex_cli, "prepare_codex_cli_input", stop_before_dispatch)
    request["session"]["context_policy"]["mode"] = context
    request["session"]["action"] = "resume" if context == "resume" else "start_new"
    with pytest.raises(FirstPartyHostRuntimeRejected, match="goal_stopped"):
        run_codex_cli_host(request, **options)
    assert len(log.read_text().splitlines()) == 1
    assert binding.read_bytes() == original_binding


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_default_turn_cli_blocks_native_launch_after_canonical_goal_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    import contextlib
    import io

    from loopx.cli import main as cli_main
    from loopx.control_plane.projects.registry_codec import project_registry_transaction
    from loopx.control_plane.turn_driver import codex_cli
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
    from tests.test_loopx_turn_driver import _write_live_fixture

    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry_path = _write_live_fixture(tmp_path, provider=provider)
    executable, log = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    original_input = codex_cli.prepare_codex_cli_input
    reached_host = []

    def stop_before_dispatch(current):
        reached_host.append(current["turn_key"])
        with project_registry_transaction(registry_path, operation="fixture_stop_before_launch") as transaction:
            registry = transaction.payload_copy()
            registry["goals"][0]["activation"] = {
                "schema_version": "loopx_goal_activation_v1", "state": "stopped",
                "updated_at": "2026-10-10T12:00:00Z", "reason": "Owner stopped this Goal",
            }
            transaction.commit(registry)
        return original_input(current)

    monkeypatch.setattr(codex_cli, "prepare_codex_cli_input", stop_before_dispatch)
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = cli_main([
            "--registry", str(registry_path), "--runtime-root", str(runtime), "--format", "json",
            "turn", "run-once", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
            "--host", "codex-cli", "--project", str(project),
            "--codex-bin", str(executable), "--codex-sandbox", "read-only", "--no-global-sync",
            "--iteration-context", "fresh", "--turn-instance-id", "cancel-before-native-launch",
            "--validation-command-json", json.dumps([sys.executable, "-c", "pass"]), "--execute",
        ])
    payload = json.loads(output.getvalue())
    assert reached_host and code == 1, payload
    assert "goal_stopped" in json.dumps(payload)
    assert not log.exists() and not _session_files(runtime)
    index = runtime / "goals/loopx-turn-fixture/runs/index.jsonl"
    rows = [json.loads(line) for line in index.read_text().splitlines()] if index.exists() else []
    assert not any(row.get("classification") == "quota_slot_spent" for row in rows)


@pytest.mark.skipif(os.name != "posix", reason="ordinary Codex exec interrupt on POSIX")
@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_default_turn_cli_interrupts_running_native_exec_after_goal_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    import io
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import redirect_stdout

    from loopx.cli import main as cli_main
    from loopx.control_plane.goals.activation_service import set_goal_activation_state
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
    from tests.test_loopx_turn_driver import _write_live_fixture

    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    started, interrupted = project / "host-started", project / "host-interrupted"
    executable = write_python_host_fixture(tmp_path / "codex-fixture", f'''#!{sys.executable}
import json, os, signal, sys
from pathlib import Path

args = sys.argv[1:]
if "--version" in args:
    print("codex-cli 0.169.1", flush=True)
    raise SystemExit(0)
if "app-server" in args and "--help" in args:
    print("Usage: codex app-server [OPTIONS]", flush=True)
    raise SystemExit(0)

def _send(payload):
    sys.stdout.write(json.dumps(payload) + "\\n")
    sys.stdout.flush()

def on_signal(_signum, _frame):
    Path({str(interrupted)!r}).touch()
    raise SystemExit(1)

signal.signal(signal.SIGINT, on_signal)
signal.signal(signal.SIGTERM, on_signal)
thread_id = "session-interrupt-0001"
for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    msg = json.loads(line)
    method, req_id, params = msg.get("method"), msg.get("id"), msg.get("params") or {{}}
    if method == "initialize":
        _send({{"id": req_id, "result": {{"userAgent": "codex-cli/0.169.1"}}}})
    elif method in ("thread/start", "thread/resume"):
        _send({{"id": req_id, "result": {{"thread": {{"id": thread_id, "cwd": params.get("cwd") or os.getcwd(), "turns": []}}, "model": params.get("model") or "fixture-model", "approvalPolicy": "never", "sandbox": {{"type": "readOnly"}}}}}})
    elif method == "turn/start":
        _send({{"id": req_id, "result": {{"turn": {{"id": "turn-1", "status": "inProgress", "items": [], "error": None}}}}}})
        _send({{"method": "turn/started", "params": {{"threadId": thread_id, "turn": {{"id": "turn-1", "status": "inProgress", "items": [], "error": None}}}}}})
        Path({str(started)!r}).touch()
    elif method == "turn/interrupt":
        if req_id is not None:
            _send({{"id": req_id, "result": {{}}}})
        Path({str(interrupted)!r}).touch()
        _send({{"method": "turn/completed", "params": {{"threadId": thread_id, "turn": {{"id": "turn-1", "status": "interrupted", "items": [], "error": None}}}}}})
    elif req_id is not None:
        _send({{"id": req_id, "result": {{}}}})
''')

    def stop_running_goal():
        deadline = time.monotonic() + 12
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert started.exists(), "ordinary native Host never launched"
        return set_goal_activation_state(
            registry_path=registry, goal_id="loopx-turn-fixture", state="stopped",
            reason="Owner stopped the running fixture", actor_kind="owner", execute=True,
        )

    output = io.StringIO()
    with ThreadPoolExecutor(max_workers=1) as executor:
        stopped = executor.submit(stop_running_goal)
        with redirect_stdout(output):
            code = cli_main([
                "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                "turn", "run-once", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
                "--host", "codex-cli", "--project", str(project), "--codex-bin", str(executable),
                "--codex-sandbox", "read-only", "--no-global-sync", "--iteration-context", "fresh",
                "--turn-instance-id", "cancel-running-native-exec", "--timeout-seconds", "20",
                "--validation-command-json", json.dumps([sys.executable, "-c", "pass"]), "--execute",
            ])
        assert stopped.result()["readback"]["verified"]
    payload = json.loads(output.getvalue())
    assert code == 1 and payload["error_code"] == "goal_stopped", payload
    assert interrupted.exists()
    assert not _session_files(runtime)
    index = runtime / "goals/loopx-turn-fixture/runs/index.jsonl"
    rows = [json.loads(line) for line in index.read_text().splitlines()] if index.exists() else []
    assert not any(row.get("classification") == "quota_slot_spent" for row in rows)


@pytest.mark.parametrize("context", ["fresh", "resume"])
@pytest.mark.parametrize("change", ["stop", "replace"])
def test_source_goal_change_after_session_selection_prevents_host_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, context: str, change: str,
) -> None:
    from loopx.control_plane.turn_driver import codex_cli

    executable, log = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    admission = _source_admission(tmp_path)
    request = _request()
    request["goal_ref"] = SOURCE_GOAL_REF
    request["session"]["context_policy"] = {"mode": "resume", "binding_scope": "agent"}
    options = {"runtime_root": tmp_path / "runtime", "project": tmp_path,
               "codex_bin": str(executable), "goal_admission": admission}
    run_codex_cli_host(request, **options)
    binding = _session_files(tmp_path / "runtime")[0]
    original_binding = binding.read_bytes()
    original_input = codex_cli.prepare_codex_cli_input

    def change_before_dispatch(current):
        # Session selection has succeeded, but no new Host request exists yet.
        with source_session_registry_transaction(
            admission.registry_path, operation="fixture_change_before_dispatch",
        ) as transaction:
            registry = transaction.payload_copy()
            if change == "replace":
                registry["goals"][0]["goal_instance_id"] = "ginst_" + "b" * 32
            else:
                registry["goals"][0]["activation"] = {
                    "schema_version": "loopx_goal_activation_v1", "state": "stopped",
                    "updated_at": "2026-10-10T12:00:00Z", "reason": "Owner stopped this Goal",
                }
            transaction.commit(registry)
        return original_input(current)

    monkeypatch.setattr(codex_cli, "prepare_codex_cli_input", change_before_dispatch)
    request["session"]["context_policy"]["mode"] = context
    request["session"]["action"] = "resume" if context == "resume" else "start_new"
    with pytest.raises(FirstPartyHostRuntimeRejected) as error:
        run_codex_cli_host(request, **options)
    assert error.value.code == ("goal_stopped" if change == "stop" else "stale_goal_instance")
    assert len(log.read_text().splitlines()) == 1
    assert binding.read_bytes() == original_binding


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("outcome", ["accepted", "rejected", "binding_moved", "writeback_failed"])
def test_epoch_candidate_adopts_only_after_validation_and_preserves_newer_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, outcome: str,
) -> None:
    import io
    from contextlib import redirect_stdout

    from loopx.cli import main as cli_main
    from loopx.control_plane.turn_driver.codex_sessions import _store_codex_cli_session
    from loopx.control_plane.turn_driver.decision_capture import write_decision_capture
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
    from tests.test_loopx_turn_driver import _write_live_fixture

    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    executable, host_log = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(host_log))
    lineage = {"goal_id": "loopx-turn-fixture", "agent_id": "codex-fixture"}
    _store_codex_cli_session(
        runtime, lineage=lineage, session_scope="agent", session_id="original-native-session",
    )
    binding = _session_files(runtime)[0]
    previous = binding.read_bytes()
    source = tmp_path / "history.json"
    digest = write_decision_capture(source, {
        "continuation": "Verified prior fixture observation",
        "history": ["Previous validated historical observation for this isolated fixture."] * 1600,
    })
    config = {
        "enabled": True, "initiator": "turn_driver", "context_epoch": "candidate-fixture",
        "prefetch_command": [
            sys.executable, "-m", "loopx.cli", "--format", "json", "quota", "context-read",
            "--capture-file", str(source), "--capture-sha256", digest, "--select", "/continuation",
        ],
        "reclaimed_turns": 1,
        "source_ref": {"path": str(source), "sha256": digest},
    }
    checked = tmp_path / "validator-ran"
    validator = tmp_path / "validate.py"
    validator.write_text(
        "import json, sys\nfrom pathlib import Path\n"
        f"binding = Path({str(binding)!r})\n"
        f"assert binding.read_bytes() == {previous!r}\n"
        f"Path({str(checked)!r}).touch()\n"
        f"case = {outcome!r}\n"
        "if case == 'binding_moved':\n"
        "    newer = json.loads(binding.read_bytes())\n"
        "    newer['session_id'] = 'newer-native-session'\n"
        "    binding.write_text(json.dumps(newer))\n"
        "sys.exit(9 if case == 'rejected' else 0)\n",
        encoding="utf-8",
    )
    args = [
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--goal-id", lineage["goal_id"], "--agent-id", lineage["agent_id"],
        "--host", "codex-cli", "--project", str(project), "--codex-bin", str(executable),
        "--codex-sandbox", "read-only", "--no-global-sync", "--iteration-context", "fresh",
        "--epoch-prefetch-json", json.dumps(config),
        "--validation-command-json", json.dumps([sys.executable, str(validator)]), "--execute",
    ]
    if outcome == "writeback_failed":
        monkeypatch.setattr(
            "loopx.cli_commands.turn_run_once.refresh_state_run",
            lambda *args, **kwargs: {"ok": False, "appended": False, "reason": "fixture writeback refused"},
        )
    output = io.StringIO()
    with redirect_stdout(output):
        code = cli_main([*args, "--turn-instance-id", "stage-session-candidate"])
    result = json.loads(output.getvalue())
    assert checked.exists(), (result.get("reason"), result.get("epoch_prefetch"))
    assert result["epoch_prefetch"]["operator"] == "EpochReset"
    current = load_codex_cli_session(runtime, lineage=lineage, session_scope="agent")
    assert current is not None
    if outcome in {"rejected", "writeback_failed"}:
        assert code == 1
        assert result["validation"]["status"] == ("failed" if outcome == "rejected" else "passed")
        assert binding.read_bytes() == previous
        assert not result["effects"]["state_written"] and not result["effects"]["quota_spent"]
    else:
        assert code == 0 and result["status"] == "committed"
        expected_id = "newer-native-session" if outcome == "binding_moved" else "session-fixture-0001"
        assert current["session_id"] == expected_id
        assert result["session_binding_updated"] is (outcome == "accepted")
        accepted_binding = binding.read_bytes()
        output = io.StringIO()
        with redirect_stdout(output):
            assert cli_main([*args, "--resume-turn-key", result["resume_turn_key"]]) == 0
        replay = json.loads(output.getvalue())
        assert replay["replayed"] and not any(replay["effects"].values())
        assert binding.read_bytes() == accepted_binding
    assert len(host_log.read_text().splitlines()) == 1


def test_codex_source_session_descriptor_persists_exact_goal_ref(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executable, log_path = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log_path))
    runtime_root = tmp_path / "runtime"
    project = tmp_path / "project"
    project.mkdir()
    admission = _source_admission(tmp_path)
    request = _request()
    request["goal_ref"] = SOURCE_GOAL_REF

    run_codex_cli_host(
        request,
        runtime_root=runtime_root,
        project=project,
        codex_bin=str(executable),
        timeout_seconds=5,
        goal_admission=admission,
    )

    envelope = request["turn_envelope"]
    assert isinstance(envelope, dict)
    binding = codex_cli_session_binding(
        runtime_root,
        envelope,
        goal_admission=admission,
    )
    assert binding is not None
    stored = load_codex_cli_session(
        runtime_root,
        lineage={
            "goal_id": "fixture-goal",
            "agent_id": "codex-fixture",
            "todo_id": "todo_fixture0001",
        },
    )
    assert stored is not None
    assert stored["goal_ref"] == SOURCE_GOAL_REF


def test_codex_source_session_rejects_alias_only_descriptor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executable, log_path = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log_path))
    runtime_root = tmp_path / "runtime"
    project = tmp_path / "project"
    project.mkdir()
    request = _request()
    _run_fixture_codex(request, runtime_root, project, executable)
    descriptor_path, = _session_files(runtime_root)
    assert descriptor_path.parent == runtime_root / "goals" / "fixture-goal" / "turn-sessions"
    descriptor_before = descriptor_path.read_bytes()
    admission = _source_admission(tmp_path)

    with pytest.raises(
        RuntimeError,
        match="first-party Host runtime rejected: legacy_host_state",
    ):
        codex_cli_session_binding(
            runtime_root,
            request["turn_envelope"],
            goal_admission=admission,
        )

    assert descriptor_path.read_bytes() == descriptor_before


@pytest.mark.parametrize("server_name", ["loopx_delegation", "fixture_tools"])
def test_codex_cli_host_materializes_bound_mcp_tools_for_fresh_and_resume(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    server_name: str,
) -> None:
    executable, log_path = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log_path))
    monkeypatch.setenv("LOOPX_TURN_KEY", "stale-turn")
    runtime_root = tmp_path / "runtime"
    project = tmp_path / "project"
    project.mkdir()
    server = {
        "schema_version": CODEX_STDIO_MCP_SERVER_SCHEMA_VERSION,
        "name": server_name,
        "command": [
            sys.executable,
            "-m",
            "loopx.collaboration_mcp",
            "--agent-id",
            "reviewer",
        ],
    }

    run_codex_cli_host(
        _request(),
        runtime_root=runtime_root,
        project=project,
        codex_bin=str(executable),
        mcp_server=server,
        timeout_seconds=5,
    )
    run_codex_cli_host(
        _request(
            turn_key="sha256:" + "b" * 64,
            session_action="resume",
        ),
        runtime_root=runtime_root,
        project=project,
        codex_bin=str(executable),
        mcp_server=server,
        timeout_seconds=5,
    )

    invocations = log_path.read_text(encoding="utf-8").splitlines()
    assert len(invocations) == 2
    for turn_character, argv_json in zip("ab", invocations, strict=True):
        argv = json.loads(argv_json)
        config_values = [
            argv[index + 1]
            for index, value in enumerate(argv)
            if value == "-c"
        ]
        assert (
            f'mcp_servers.{server_name}.command={json.dumps(sys.executable)}'
            in config_values
        )
        assert (
            f"mcp_servers.{server_name}.args="
            + json.dumps(server["command"][1:])
            in config_values
        )
        assert f"mcp_servers.{server_name}.enabled=true" in config_values

        turn_environment = {
            key.rsplit(".", 1)[-1]: json.loads(value)
            for entry in config_values
            for key, value in [entry.split("=", 1)]
            if key.startswith(f"mcp_servers.{server_name}.env.")
        }
        if server_name == "loopx_delegation":
            assert turn_environment == {
                "LOOPX_TURN_KEY_ID": "sha256:" + turn_character * 64,
                "LOOPX_TURN_GOAL_ID": "fixture-goal",
                "LOOPX_TURN_AGENT_ID": "codex-fixture",
                "LOOPX_TURN_WORKSPACE": str(project.resolve()),
            }
        else:
            assert turn_environment == {}


def test_codex_cli_host_rejects_invalid_mcp_binding_before_launch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executable, log_path = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log_path))
    project = tmp_path / "project"
    project.mkdir()

    with pytest.raises(ValueError, match="server name is invalid"):
        run_codex_cli_host(
            _request(),
            runtime_root=tmp_path / "runtime",
            project=project,
            codex_bin=str(executable),
            mcp_server={
                "schema_version": CODEX_STDIO_MCP_SERVER_SCHEMA_VERSION,
                "name": "not.a.safe.table",
                "command": [sys.executable, "-m", "fixture"],
            },
            timeout_seconds=5,
        )

    assert not log_path.exists()


def test_codex_cli_host_rejects_unknown_reasoning_effort_before_launch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executable, log_path = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log_path))
    project = tmp_path / "project"
    project.mkdir()

    with pytest.raises(ValueError, match="unsupported reasoning effort"):
        run_codex_cli_host(
            _request(),
            runtime_root=tmp_path / "runtime",
            project=project,
            codex_bin=str(executable),
            reasoning_effort="turbo",
            timeout_seconds=5,
        )

    assert not log_path.exists()


def test_codex_cli_host_fresh_iteration_ignores_stored_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executable, log_path = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log_path))
    runtime_root = tmp_path / "runtime"
    project = tmp_path / "project"
    project.mkdir()
    run_codex_cli_host(
        _request(),
        runtime_root=runtime_root,
        project=project,
        codex_bin=str(executable),
        timeout_seconds=5,
    )

    fresh_request = _request(turn_key="sha256:" + "e" * 64)
    fresh_request["session"]["context_policy"] = {
        "schema_version": "loopx_iteration_context_policy_v0",
        "mode": "fresh",
        "scope": "iteration",
    }
    second = run_codex_cli_host(
        fresh_request,
        runtime_root=runtime_root,
        project=project,
        codex_bin=str(executable),
        timeout_seconds=5,
    )

    assert second["turn_key"] == fresh_request["turn_key"]
    argv_rows = [
        json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()
    ]
    assert len(argv_rows) == 2
    assert all("resume" not in argv for argv in argv_rows)


def test_codex_cli_host_ignores_legacy_session_eligibility(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executable, log_path = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log_path))
    runtime_root = tmp_path / "runtime"
    project = tmp_path / "project"
    project.mkdir()
    request = _request()
    _run_fixture_codex(request, runtime_root, project, executable)
    session_path = _session_files(runtime_root)[0]
    legacy = json.loads(session_path.read_text(encoding="utf-8"))
    legacy["schema_version"] = "loopx_codex_cli_session_v0"
    session_path.write_text(json.dumps(legacy), encoding="utf-8")

    envelope = request["turn_envelope"]
    assert isinstance(envelope, dict)
    assert codex_cli_session_binding(runtime_root, envelope) is None


def test_codex_cli_host_preserves_session_after_failed_turn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executable, log_path = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log_path))
    monkeypatch.setenv("FAKE_CODEX_FAIL", "1")
    runtime_root = tmp_path / "runtime"
    project = tmp_path / "project"
    project.mkdir()
    request = _request()

    with pytest.raises(RuntimeError, match="codex_cli_unknown"):
        _run_fixture_codex(request, runtime_root, project, executable)

    envelope = request["turn_envelope"]
    assert isinstance(envelope, dict)
    assert codex_cli_session_binding(runtime_root, envelope) is not None


def test_codex_cli_host_preserves_observed_session_after_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executable, log_path = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log_path))
    monkeypatch.setenv("FAKE_CODEX_SLEEP", "15")
    runtime_root = tmp_path / "runtime"
    project = tmp_path / "project"
    project.mkdir()
    request = _request()
    stored_docs: list[dict[str, object]] = []

    with pytest.raises(BuiltInHostError, match="codex_cli_timeout") as failed:
        run_codex_cli_host(
            request,
            runtime_root=runtime_root,
            project=project,
            codex_bin=str(executable),
            timeout_seconds=4.0,
            on_session_stored=stored_docs.append,
        )

    assert failed.value.failure_kind == "executor_timeout"
    assert failed.value.native_session_sha256 is not None
    assert stored_docs and stored_docs[-1]["session_id"] == "session-fixture-0001"
    envelope = request["turn_envelope"]
    assert isinstance(envelope, dict)
    assert codex_cli_session_binding(runtime_root, envelope) is not None


def test_codex_cli_host_timeout_before_session_does_not_invent_binding(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executable, log_path = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log_path))
    # The real transport's minimum is one second; this event cannot arrive
    # before that deadline. No timer or timeout policy is replaced in this arm.
    monkeypatch.setenv("FAKE_CODEX_BEFORE_SESSION_SLEEP", "2")
    runtime_root = tmp_path / "runtime"
    project = tmp_path / "project"
    project.mkdir()
    request = _request()

    with pytest.raises(BuiltInHostError, match="codex_cli_timeout") as failure:
        run_codex_cli_host(request, runtime_root=runtime_root, project=project,
                           codex_bin=str(executable), timeout_seconds=0.1)

    assert failure.value.recovery_kind is None
    envelope = request["turn_envelope"]
    assert isinstance(envelope, dict)
    assert codex_cli_session_binding(runtime_root, envelope) is None
    assert _session_files(runtime_root) == []


def test_codex_cli_host_classifies_failure_without_persisting_stderr(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executable, log_path = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log_path))
    monkeypatch.setenv("FAKE_CODEX_FAIL", "1")
    monkeypatch.setenv("FAKE_CODEX_FAILURE_CATEGORY", "model")
    runtime_root = tmp_path / "runtime"
    project = tmp_path / "project"
    project.mkdir()

    with pytest.raises(
        RuntimeError,
        match="codex_cli_contract_rejected",
    ):
        run_codex_cli_host(
            _request(),
            runtime_root=runtime_root,
            project=project,
            codex_bin=str(executable),
            timeout_seconds=5,
        )

    persisted = "\n".join(
        path.read_text(encoding="utf-8") for path in runtime_root.rglob("*.json")
    )
    assert "requires a newer version" not in persisted
    envelope = _request()["turn_envelope"]
    assert isinstance(envelope, dict)
    assert codex_cli_session_binding(runtime_root, envelope) is None

    monkeypatch.delenv("FAKE_CODEX_FAIL")
    monkeypatch.delenv("FAKE_CODEX_FAILURE_CATEGORY")
    recovered = run_codex_cli_host(
        _request(turn_key="sha256:" + "d" * 64),
        runtime_root=runtime_root,
        project=project,
        codex_bin=str(executable),
        timeout_seconds=5,
    )
    assert recovered["result_kind"] == "validated_progress"
    argv_rows = [
        json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()
    ]
    assert "resume" not in argv_rows[1]


@pytest.mark.parametrize("source", ["capacity-stderr", "capacity-event"])
def test_codex_cli_host_classifies_provider_capacity_as_retryable_without_prose(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
) -> None:
    error, runtime_root = _capture_fake_codex_failure(
        tmp_path,
        monkeypatch,
        failure_category=source,
    )

    assert error.reason == "codex_cli_provider_overloaded"
    assert error.failure_kind == "provider_overloaded"
    assert error.recovery_kind == "resume_session"
    persisted = "\n".join(
        path.read_text(encoding="utf-8") for path in runtime_root.rglob("*.json")
    )
    assert "at capacity" not in persisted
    assert "private_material" not in persisted


@pytest.mark.parametrize(
    ("event", "expected_reason", "expected_kind", "expected_recovery"),
    [
        (
            {
                "type": "turn.failed",
                "error": {"codexErrorInfo": "serverOverloaded"},
            },
            "codex_cli_provider_overloaded",
            "provider_overloaded",
            "resume_session",
        ),
        (
            {
                "type": "response.failed",
                "response": {
                    "error": {
                        "code": "rate_limit_exceeded",
                        "message": "Quota exceeded.",
                    }
                },
            },
            "codex_cli_rate_limited",
            "rate_limited",
            "resume_session",
        ),
        (
            {
                "type": "response.failed",
                "response": {
                    "error": {
                        "code": "insufficient_quota",
                        "message": "Rate limit reached.",
                    }
                },
            },
            "codex_cli_quota_exhausted",
            "quota_exhausted",
            None,
        ),
        (
            {
                "type": "error",
                "error": {"httpStatusCode": 429, "message": "opaque"},
            },
            "codex_cli_rate_limited",
            "rate_limited",
            "resume_session",
        ),
        (
            {
                "type": "turn.failed",
                "error": {
                    "code": "future_provider_failure",
                    "message": "Selected model is at capacity.",
                },
            },
            "codex_cli_unknown",
            "unknown",
            None,
        ),
    ],
)
def test_codex_cli_host_preserves_structured_failure_precedence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    event: dict[str, object],
    expected_reason: str,
    expected_kind: str,
    expected_recovery: str | None,
) -> None:
    error, _runtime_root = _capture_fake_codex_failure(
        tmp_path,
        monkeypatch,
        failure_event=event,
    )

    assert error.reason == expected_reason
    assert error.failure_kind == expected_kind
    assert error.recovery_kind == expected_recovery


def test_codex_cli_host_prefers_structured_code_across_output_streams(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    event = {
        "type": "response.failed",
        "response": {
            "error": {
                "code": "insufficient_quota",
                "message": "opaque structured failure",
            }
        },
    }
    error, _runtime_root = _capture_fake_codex_failure(
        tmp_path,
        monkeypatch,
        failure_event=event,
        failure_stderr="Too many requests; retry later.",
        stderr_first=True,
    )

    assert error.reason == "codex_cli_quota_exhausted"
    assert error.failure_kind == "quota_exhausted"
    assert error.recovery_kind is None


def test_codex_cli_host_discards_missing_resume_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executable, log_path = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log_path))
    runtime_root = tmp_path / "runtime"
    project = tmp_path / "project"
    project.mkdir()
    first_request = _request()
    run_codex_cli_host(
        first_request,
        runtime_root=runtime_root,
        project=project,
        codex_bin=str(executable),
        timeout_seconds=5,
    )

    monkeypatch.setenv("FAKE_CODEX_FAIL", "1")
    monkeypatch.setenv("FAKE_CODEX_FAILURE_CATEGORY", "session")
    with pytest.raises(RuntimeError, match="codex_cli_session_missing"):
        run_codex_cli_host(
            _request(
                turn_key="sha256:" + "f" * 64,
                session_action="resume",
            ),
            runtime_root=runtime_root,
            project=project,
            codex_bin=str(executable),
            timeout_seconds=5,
        )

    envelope = first_request["turn_envelope"]
    assert isinstance(envelope, dict)
    assert codex_cli_session_binding(runtime_root, envelope) is None


@pytest.mark.parametrize(("fresh", "session_missing"), [(False, False), (True, False), (False, True)])
def test_codex_return_cannot_replace_or_discard_a_newer_binding(tmp_path, monkeypatch, fresh, session_missing):
    from loopx.control_plane.turn_driver import codex_cli

    executable, log = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    runtime = tmp_path / "runtime"
    options = dict(runtime_root=runtime, project=tmp_path, codex_bin=str(executable), timeout_seconds=5)
    run_codex_cli_host(_request(), **options)
    [path] = _session_files(runtime)
    replacement = {**json.loads(path.read_bytes()), "session_id": "session-fixture-0002"}

    def replace_after_selection(request):
        path.write_text(json.dumps(replacement), encoding="utf-8")
        return request

    if session_missing:
        monkeypatch.setenv("FAKE_CODEX_FAIL", "1")
        monkeypatch.setenv("FAKE_CODEX_FAILURE_CATEGORY", "session")
        original_select = codex_cli._select_codex_cli_session_snapshot

        def select_then_replace(*args, **kwargs):
            selected = original_select(*args, **kwargs)
            path.write_text(json.dumps(replacement), encoding="utf-8")
            return selected

        monkeypatch.setattr(codex_cli, "_select_codex_cli_session_snapshot", select_then_replace)
    error, reason = ((BuiltInHostError, "codex_cli_session_missing") if session_missing
                     else (ValueError, "session binding changed"))
    request = _request(session_action="start_new" if fresh else "resume")
    if fresh:
        request["session"]["context_policy"] = {"mode": "fresh"}
    with pytest.raises(error, match=reason):
        run_codex_cli_host(request, finalize_request=None if session_missing else replace_after_selection, **options)
    assert json.loads(path.read_bytes()) == replacement


def test_native_input_observation_is_opt_in_and_does_not_change_host_result(tmp_path, monkeypatch):
    from loopx.control_plane.turn_driver import codex_input_trace as trajectory_input_capture

    executable, log_path = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log_path))
    monkeypatch.delenv("CODEX_ROLLOUT_TRACE_ROOT", raising=False)
    project = tmp_path / "project"
    project.mkdir()
    request = _request()
    observed = []

    def record(root, **fields):
        observed.append((root, fields))
        raise OSError("Synthetic diagnostic failure must not fail the Host")

    monkeypatch.setattr(trajectory_input_capture, "record_codex_input_source", record)
    baseline = run_codex_cli_host(request, runtime_root=tmp_path / "off", project=project,
                                 codex_bin=str(executable), timeout_seconds=5)
    assert observed == []
    trace = tmp_path / "traces"
    (trace / "trace-old").mkdir(parents=True)
    monkeypatch.setenv("CODEX_ROLLOUT_TRACE_ROOT", str(trace))
    result = run_codex_cli_host(request, runtime_root=tmp_path / "on", project=project,
                               codex_bin=str(executable), timeout_seconds=5)
    assert result == baseline
    assert len(observed) == 1 and observed[0][0] == trace
    fields = observed[0][1]
    assert fields["text"] == _prompt(request) and fields["goal_id"] == "fixture-goal"
    assert fields["prior_bundles"] == {"trace-old"}


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_codex_cli_restores_raw_context_when_prefetch_source_disappears_at_launch(
    tmp_path, monkeypatch, capsys, provider,
):
    from contextlib import contextmanager, nullcontext

    from loopx.cli import main as cli_main
    from loopx.control_plane.turn_driver import codex_cli, codex_input_trace, executor
    from loopx.control_plane.turn_driver.decision_capture import write_decision_capture
    from loopx.control_plane.turn_driver.journal_store import turn_journal_path
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
    from tests.test_loopx_turn_driver import _write_live_fixture

    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    executable, host_calls = _fake_codex(tmp_path)
    prompt_path = tmp_path / "prompt.txt"
    monkeypatch.setenv("FAKE_CODEX_LOG", str(host_calls))
    monkeypatch.setenv("FAKE_CODEX_PROMPT_CAPTURE", str(prompt_path))
    monkeypatch.setenv("CODEX_ROLLOUT_TRACE_ROOT", str(tmp_path / "trace"))
    trace_inputs: list[str] = []
    monkeypatch.setattr(codex_input_trace, "record_codex_input_source",
                        lambda _root, **fields: trace_inputs.append(fields["text"]))

    raw_history = [{"log": f"original exploration event and result {i} " * 6} for i in range(90)]
    staged_marker = "staged content from the removed capture"
    capture = tmp_path / "prefetch-source.json"
    digest = write_decision_capture(capture, {"summary": staged_marker, "history": raw_history})
    build_request = executor._build_staged_dispatch_request

    def request_with_raw_context(plan):
        return {**build_request(plan), "exploratory_context": raw_history}

    original_guarded_turn = codex_cli.run_guarded_oar_turn

    def remove_source_at_launch(client, *args, launch_guard=None, **kwargs):
        @contextmanager
        def remove_before_delivery():
            with (launch_guard() if launch_guard is not None else nullcontext()):
                if capture.exists():
                    capture.unlink()
                yield

        return original_guarded_turn(client, *args, launch_guard=remove_before_delivery, **kwargs)

    monkeypatch.setattr(executor, "_build_staged_dispatch_request", request_with_raw_context)
    monkeypatch.setattr(codex_cli, "run_guarded_oar_turn", remove_source_at_launch)
    prefetch = {
        "enabled": True, "initiator": "turn_driver", "context_epoch": "fixture-native-launch",
        "prefetch_command": [sys.executable, "-m", "loopx.cli", "--format", "json",
            "quota", "context-read", "--capture-file", str(capture),
            "--capture-sha256", digest, "--select", "/summary"],
        "timeout_ms": 10000, "max_output_bytes": 4096,
        "reclaimed_turns": 18, "dropped_failures": 1,
        "failure_facts": ["previous fixture failed"], "open_obligations": ["check the original work"],
        "source_ref": {"path": str(capture), "sha256": digest},
        "baseline_bytes": capture.stat().st_size, "replace_exploratory_context": True,
    }
    route = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--host", "codex-cli", "--execution-mode", "isolated-headless", "--project", str(project),
        "--codex-bin", str(executable), "--no-global-sync", "--execute"]
    code = cli_main([
        *route, "--turn-instance-id", "native-epoch-launch", "--epoch-prefetch-json", json.dumps(prefetch),
        "--validation-command-json", json.dumps([sys.executable, "-c", "import sys; sys.stdin.read()"]),
    ])
    result = json.loads(capsys.readouterr().out)
    assert code == 0 and result["status"] == "committed", result
    assert not capture.exists()
    prompt = prompt_path.read_text(encoding="utf-8")
    delivered = json.loads(prompt.split("Turn request:\n", 1)[1])
    assert delivered["exploratory_context"] == raw_history
    assert delivered["epoch_prefetch"]["operator"] == "KeepRaw"
    assert staged_marker not in prompt
    assert trace_inputs == [prompt]
    receipt = result["epoch_prefetch"]
    assert receipt["fallback_reason"] == "source_digest_mismatch"
    assert receipt["net_savings_bytes"] == receipt["round_trips_saved"] == 0
    journal = turn_journal_path(runtime, goal_id="loopx-turn-fixture", turn_key=result["resume_turn_key"])
    original_journal = journal.read_bytes()
    assert json.loads(original_journal)["epoch_prefetch"] == receipt

    code = cli_main([*route, "--resume-turn-instance-id", "native-epoch-launch"])
    replay = json.loads(capsys.readouterr().out)
    assert code == 0 and replay["replayed"], replay
    assert replay["epoch_prefetch"]["operator"] == "KeepRaw"
    assert len(host_calls.read_text(encoding="utf-8").splitlines()) == 1
    assert trace_inputs == [prompt] and journal.read_bytes() == original_journal


def test_public_e2e_smoke_runs_n_transactions_on_one_session() -> None:
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [
            sys.executable,
            str(root / "examples" / "loopx-turn-codex-cli-e2e-smoke.py"),
            "--turn-count",
            "3",
        ],
        cwd=root,
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode == 0, result.stderr or result.stdout
    payload = json.loads(result.stdout)
    assert payload["requested_turn_count"] == 3
    assert payload["observed_turn_count"] == 3
    assert payload["committed_turn_count"] == 3
    assert [turn["turn_number"] for turn in payload["turns"]] == [1, 2, 3]
    assert payload["session_actions"] == ["start_new", "resume", "resume"]
    assert payload["session_resumed"] is True
    assert all(turn["marker_valid"] for turn in payload["turns"])
    assert payload["marker_valid"] is True
    assert payload["quota_slot_spend_count"] == 3
    assert payload["replay_effects"] == {
        "host_invoked": False,
        "quota_spent": False,
        "scheduler_acknowledged": False,
        "state_written": False,
    }


def test_checkpointed_paths_never_change_the_host_permission_rule():
    request = _request()
    assert _prompt(request).count("write scopes for coordination and conflict checks") == 1
    request["turn_envelope"]["boundary"] = {
        "requires_parent_approval": ["write", "publish", "production-action"],
        "checkpointed_boundary_authority": {
            "schema_version": "checkpointed_boundary_authority_v0",
            "active_count": 1,
            "active_write_scope": ["src/**"],
        },
    }
    prompt = _prompt(request)
    assert prompt.count("write scopes for coordination and conflict checks") == 1
    assert "Proceed within the admitted task by default." in prompt
    assert "branch push" not in prompt and "production actions retain their gates" not in prompt


@pytest.mark.skipif(os.name == "nt", reason="POSIX process-group cleanup contract")
@pytest.mark.parametrize("timeout", [False, True])
def test_codex_cli_reaps_descendants_after_result_or_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, timeout: bool,
) -> None:
    executable, log_path = _fake_codex(tmp_path)
    marker = tmp_path / "child-work"
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log_path))
    monkeypatch.setenv("FAKE_CODEX_CHILD_MARKER", str(marker))
    if timeout:
        monkeypatch.setenv("FAKE_CODEX_SLEEP", "30")
    try:
        kwargs = dict(runtime_root=tmp_path / "runtime", project=tmp_path,
                      codex_bin=str(executable), timeout_seconds=1 if timeout else 5)
        if timeout:
            with pytest.raises(BuiltInHostError, match="codex_cli_timeout"):
                run_codex_cli_host(_request(), **kwargs)
        else:
            result = run_codex_cli_host(_request(), **kwargs)
            assert result["result_kind"] == "validated_progress"
        before = marker.read_text()
        time.sleep(.15)
        assert marker.read_text() == before, "Codex child kept working after adapter returned"
    finally:
        pid_path = Path(str(marker) + ".pid")
        if pid_path.exists():
            try:
                os.kill(int(pid_path.read_text()), signal.SIGKILL)
            except ProcessLookupError:
                pass


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_default_turn_cli_rejects_stopped_source_behind_stale_global_mirror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    import contextlib
    import io

    from loopx.cli import main as cli_main
    from loopx.control_plane.goals import activation_service
    from loopx.control_plane.turn_driver import codex_cli
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
    from tests.test_loopx_turn_driver import _write_live_fixture

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, source_registry = _write_live_fixture(tmp_path, provider=provider)
    mirror = runtime / "registry.global.json"
    mirrored = json.loads(source_registry.read_text())
    mirrored["registry_role"] = "global-local"
    mirrored["goals"][0]["source_registry"] = str(source_registry)
    mirror.write_text(json.dumps(mirrored))
    original_mirror = mirror.read_bytes()
    executable, native_log = _fake_codex(tmp_path)
    native_launch = tmp_path / "native-launch.txt"
    native_source = executable.read_text()
    assert "args = sys.argv[1:]" in native_source
    executable.write_text(native_source.replace(
        "args = sys.argv[1:]",
        f"pathlib.Path({str(native_launch)!r}).write_text('started\\n')\nargs = sys.argv[1:]",
        1,
    ))
    monkeypatch.setenv("FAKE_CODEX_LOG", str(native_log))
    original_input = codex_cli.prepare_codex_cli_input
    stopped = []

    def stop_source_before_dispatch(request):
        with monkeypatch.context() as fault:
            fault.setattr(activation_service, "sync_project_registry_to_global", lambda **_kwargs: {
                "ok": False, "error": "fixture lost global mirror update",
            })
            result = activation_service.set_goal_activation_state(
                registry_path=mirror, goal_id="loopx-turn-fixture", state="stopped",
                reason="Owner stopped the source while mirror synchronization failed.",
                actor_kind="owner", execute=True,
            )
        assert result["written"] is True and result["partial_write"] is True
        assert json.loads(source_registry.read_text())["goals"][0]["activation"]["state"] == "stopped"
        assert mirror.read_bytes() == original_mirror
        stopped.append(result)
        return original_input(request)

    monkeypatch.setattr(codex_cli, "prepare_codex_cli_input", stop_source_before_dispatch)
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = cli_main([
            "--registry", str(mirror), "--runtime-root", str(runtime), "--format", "json",
            "turn", "run-once", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
            "--host", "codex-cli", "--project", str(project),
            "--codex-bin", str(executable), "--codex-sandbox", "read-only", "--no-global-sync",
            "--iteration-context", "fresh", "--turn-instance-id", "stale-mirror-stop-before-native",
            "--validation-command-json", json.dumps([sys.executable, "-c", "pass"]), "--execute",
        ])
    payload = json.loads(output.getvalue())
    # Independent process and model-boundary markers prove this rejection did
    # not dispatch. The public error remains conservative because the same
    # rejection type can also arise after a Host result has already arrived.
    assert stopped and not native_launch.exists() and not native_log.exists(), payload
    assert code == 1 and "goal_stopped" in json.dumps(payload), payload
    assert payload["effects"]["host_invoked"] is not True
    assert not _session_files(runtime)
    index = runtime / "goals/loopx-turn-fixture/runs/index.jsonl"
    assert not index.exists() or "quota_slot_spent" not in index.read_text()


@pytest.mark.parametrize("declaration", ["envelope", "signature", "coverage"])
def test_codex_host_rejects_unknown_contract_version_before_process(tmp_path, monkeypatch, declaration):
    from loopx.control_plane.effect_runtime import EffectRuntimeRejected

    executable, log = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    request = _request()
    envelope = request["turn_envelope"]
    if declaration == "envelope":
        envelope["schema_version"] = "unsupported_work_contract"
    else:
        envelope["action_signature"] = {
            "schema_version" if declaration == "signature" else "coverage": "unsupported_required_semantics",
        }
    with pytest.raises(EffectRuntimeRejected, match="unsupported TurnEnvelope"):
        run_codex_cli_host(request, runtime_root=tmp_path / "runtime", project=tmp_path,
                           codex_bin=str(executable), timeout_seconds=5)
    assert not log.exists()
    assert not _session_files(tmp_path / "runtime")


def test_turn_prompt_prohibits_absolute_local_paths_and_renders_retry_remediation() -> None:
    from loopx.control_plane.quota.turn_envelope import turn_envelope_action_signature_document
    from loopx.control_plane.turn_driver.host_candidate import (
        _canonical_hash,
        extract_turn_authority,
        render_prompt,
    )

    request = _request()
    request["retry_remediation"] = "Retry remediation: use workspace-relative paths for artifacts."
    prompt = _prompt(request)
    assert "private network addresses" in prompt
    assert "raw SSH targets" in prompt
    assert "file:// URLs" in prompt
    assert "Verified ordinary public URLs required by the task" in prompt
    assert "work_evidence" in prompt
    assert "validation_evidence" in prompt
    assert "workspace-relative paths" in prompt
    assert request["retry_remediation"] in prompt

    envelope = dict(request["turn_envelope"])
    envelope["action"]["primary_action"] = "Advance one public fixture"
    sig_hash = _canonical_hash(turn_envelope_action_signature_document(envelope))
    envelope["action_signature"] = {
        "matches": True,
        "source_hash": sig_hash,
        "envelope_hash": sig_hash,
    }
    generic_prompt = render_prompt(
        extract_turn_authority({**request, "turn_envelope": envelope})
    )
    assert "Verified ordinary public URLs required by the task" in generic_prompt
    assert request["retry_remediation"] in generic_prompt
    for material_prompt in (prompt, generic_prompt):
        assert "nonempty prior_assumption and observed_reality" in material_prompt
        assert "at least one nonempty item in retained, changed or stopped" in material_prompt
        assert "such as vision_patch.last_patch_summary" in material_prompt
        assert "When path_delta_mode is unchanged, path_delta.outcome must be continue or no_change" in material_prompt


def test_parse_codex_turn_result_payload_recovers_unique_trailing_schema_tagged_json_only() -> None:
    from loopx.control_plane.turn_driver.codex_cli import _parse_codex_turn_result_payload

    payload = {
        "schema_version": "loopx_turn_result_v0",
        "turn_key": "sha256:fixture",
        "result_kind": "validated_completion",
        "completed_phases": ["host_execute", "typed_result"],
        "summary": "Delivered fixture with nested {braces}.",
    }
    encoded = json.dumps(payload)
    assert _parse_codex_turn_result_payload(encoded) == payload
    assert _parse_codex_turn_result_payload(
        f"All work delivered and validated for this bounded Turn. Final result:\n\n{encoded}"
    ) == payload
    assert _parse_codex_turn_result_payload(f"Summary:\n```json\n{encoded}\n```") == payload

    for rejected in (
        f"Preamble\n{encoded}\ntrailing prose",
        'Preamble\n{"schema_version": "other_v0", "ok": true}',
        "{",
    ):
        with pytest.raises(ValueError):
            _parse_codex_turn_result_payload(rejected)


@pytest.mark.skipif(os.name == "nt", reason="injects POSIX SIGKILL in the disposable host")
def test_codex_runtime_exit_pins_retry_to_opened_session(tmp_path, monkeypatch):
    executable, log = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    monkeypatch.setenv("FAKE_CODEX_KILL_ON_START", "1")
    project = tmp_path / "project"
    project.mkdir()
    runtime = tmp_path / "runtime"

    def invoke(request):
        return run_codex_cli_host(request, runtime_root=runtime, project=project,
                                  codex_bin=str(executable), sandbox="read-only", timeout_seconds=10)

    with pytest.raises(BuiltInHostError) as caught:
        invoke(_request())
    failure = caught.value
    assert failure.failure_kind == "transport_lost"
    assert failure.recovery_kind == "resume_session"
    assert failure.native_session_sha256 == hashlib.sha256(b"session-fixture-0001").hexdigest()
    monkeypatch.delenv("FAKE_CODEX_KILL_ON_START")
    retry = _request(session_action="resume")
    retry["session"] = {**retry["session"], "native_session_sha256": failure.native_session_sha256}
    assert invoke(retry)["turn_key"] == retry["turn_key"]
    argv = json.loads(log.read_text().splitlines()[-1])
    assert "resume" in argv and "session-fixture-0001" in argv


@pytest.mark.skipif(os.name != "posix", reason="private dispatch requires POSIX ownership")
@pytest.mark.parametrize("effects_absent", [False, True])
@pytest.mark.parametrize("failure", ["timeout", "contract"])
def test_direct_retry_requires_effect_free_probe(tmp_path, monkeypatch, effects_absent, failure):
    import io
    from contextlib import redirect_stdout

    from loopx.cli import main as cli_main
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
    from tests.test_loopx_turn_driver import _turn_journal, _write_live_fixture

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider="sqlite")
    executable, log = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    effect = tmp_path / "effect"
    if failure == "contract":
        monkeypatch.setenv("FAKE_CODEX_RESULT_FIELDS", json.dumps({
            "result_kind": "validated_completion", "work_evidence": [],
        }))
        if not effects_absent:
            monkeypatch.setenv("FAKE_CODEX_EFFECT_LOG", str(effect))
    else:
        monkeypatch.setenv("FAKE_CODEX_SLEEP", "30")
    checked = tmp_path / "checked"
    probe = f"""
import hashlib, json, sys
from pathlib import Path
data = sys.stdin.buffer.read()
assert json.loads(data)['turn_key'] == sys.argv[-1]
Path({str(checked)!r}).touch()
print(json.dumps(dict(dispatch_sha256=hashlib.sha256(data).hexdigest(),
                      host_stopped=True, effects_absent={effects_absent!r})))
"""
    args = [
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--host", "codex-cli", "--codex-bin", str(executable), "--project", str(project),
        "--host-recovery-command-json", json.dumps([sys.executable, "-I", "-c", probe]),
        "--validation-command-json", json.dumps([sys.executable, "-c", "exit(0)"]),
        "--timeout-seconds", "18", "--no-global-sync", "--execute",
    ]

    def invoke(*extra, with_probe=True):
        command = [*args, *extra]
        if not with_probe:
            index = command.index("--host-recovery-command-json")
            del command[index:index + 2]
        output = io.StringIO()
        with redirect_stdout(output):
            code = cli_main(command)
        return code, json.loads(output.getvalue())

    code, first = invoke()
    assert code != 0, first
    original = _turn_journal(runtime)
    assert original.get("host_dispatch_capture"), first.get("reason")
    assert len(log.read_text().splitlines()) == 1
    if failure == "contract":
        assert original["status"] == "failed"
        monkeypatch.delenv("FAKE_CODEX_RESULT_FIELDS")
    else:
        monkeypatch.delenv("FAKE_CODEX_SLEEP")
    code, retry = invoke("--resume-turn-key", original["turn_key"], "--retry-failed-turn")
    assert checked.exists(), retry
    if effects_absent:
        assert code == 0 and retry["status"] == "committed", retry.get("reason")
        prompts = log.read_text().splitlines()
        assert len(prompts) == 2
        resumed = json.loads(prompts[-1])
        assert "resume" in resumed and "session-fixture-0001" in resumed
        assert retry["quota_slot_spend_count"] == 1
        return
    assert code != 0 and not retry["effects"]["quota_spent"] and not retry["effects"]["state_written"]
    assert _turn_journal(runtime) == original
    if failure == "contract":
        assert effect.read_text() == "X"
    else:
        assert original["status"] == "in_progress"
    assert len(log.read_text().splitlines()) == 1

    if failure == "contract":
        # A fresh scheduler pass must not bypass the refused retry, even
        # when it no longer supplies a recovery command.
        checked.unlink()
        turns = runtime / "goals" / "loopx-turn-fixture" / "turns"
        locator, = turns.glob("*.codex-dispatch")
        for with_probe in (True, False):
            code, fresh = invoke(with_probe=with_probe)
            assert effect.read_text() == "X"
            assert code != 0 and original["turn_key"] in fresh["error"], fresh
            assert not checked.exists()
            assert len(log.read_text().splitlines()) == 1
            assert len(list(turns.glob("*.json"))) == 1
            assert _turn_journal(runtime) == original
            assert locator.read_text() == original["turn_key"].removeprefix("sha256:")
            index = turns.parent / "runs" / "index.jsonl"
            rows = [json.loads(line) for line in index.read_text().splitlines()] if index.exists() else []
            assert not any(row.get("classification") == "quota_slot_spent" for row in rows)
