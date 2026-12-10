"""Verify Codex schema/prompt determinism and real v1 bound-replan prefix stability."""

from __future__ import annotations

import json
import re
import shlex
import subprocess
from pathlib import Path

import pytest

from loopx.control_plane.effect_runtime import restart_effect_runtime
from loopx.control_plane.turn_driver.codex_cli import (
    codex_cli_result_schema,
    codex_cli_session_binding,
    prepare_codex_cli_input,
    run_codex_cli_host,
)
from loopx.control_plane.turn_driver.codex_roles import _object_schema
from loopx.control_plane.turn_driver.decision_capture import (
    prepare_turn_decision_capture,
)
from loopx.control_plane.turn_driver.driver import build_loopx_turn_plan
from loopx.control_plane.turn_driver.executor import build_loopx_turn_host_request
from loopx.control_plane.turn_driver.host_candidate import (
    render_prompt as render_generic_prompt,
)
from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
from tests.control_plane.host_process_fixture import write_python_host_fixture
from tests.control_plane.test_quota_settlement_cli import (
    AGENT_ID,
    GOAL_ID,
    SELECTED_REPLAN_TODO_ID,
    _bind_selected_replan_guard,
    _configure_selected_todo_replan_fixture,
    _initialize_fixture_authority,
    _initialize_git_checkout,
    _write_fixture,
)
from tests.control_plane.test_turn_host_context_delivery import _run_guard_cli


@pytest.fixture(autouse=True)
def _cleanup_effect_runtime_after_test():
    yield
    restart_effect_runtime(wait_for_exit=True)


def _capturing_fake_codex(tmp_path: Path) -> Path:
    """Create a disposable Codex app-server fixture capturing exact argv, prompt, and outputSchema bytes."""
    executable = tmp_path / "fake-codex-capture"
    source = """#!/usr/bin/env python3
import base64
import json
import os
import pathlib
import re
import sys
import threading

args = sys.argv[1:]
if "--version" in args:
    print("codex-cli 0.169.1", flush=True)
    raise SystemExit(0)
if "app-server" in args and "--help" in args:
    print("Usage: codex app-server [OPTIONS]", flush=True)
    raise SystemExit(0)


def _send(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\\n")
    sys.stdout.flush()


def _sandbox_readback(cwd_val):
    for entry in args:
        if 'sandbox_mode="read-only"' in entry:
            return {"type": "readOnly"}
        if 'sandbox_mode="workspace-write"' in entry:
            return {"type": "workspaceWrite", "writableRoots": [cwd_val]}
        if "permissions.loopx_" in entry:
            return {"type": "readOnly"}
    return {"type": "dangerFullAccess"}


thread_id = "session-prefix-0001"
prompt = ""
schema = {}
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
        cwd_val = params.get("cwd") or os.getcwd()
        thread_id = params.get("threadId") or "session-prefix-0001"
        _send({
            "id": req_id,
            "result": {
                "thread": {"id": thread_id, "cwd": cwd_val, "turns": []},
                "model": params.get("model") or "fixture-model",
                "approvalPolicy": "never",
                "sandbox": _sandbox_readback(cwd_val),
            },
        })
    elif method == "thread/settings/update":
        effort = params.get("reasoningEffort") or params.get("effort")
        _send({"id": req_id, "result": {}})
        _send({
            "method": "thread/settings/updated",
            "params": {"threadId": thread_id, "threadSettings": {"reasoningEffort": effort}},
        })
    elif method == "thread/name/set":
        _send({"id": req_id, "result": {}})
    elif method == "turn/start":
        prompt = "".join(
            part.get("text", "")
            for part in (params.get("input") or [])
            if isinstance(part, dict)
        )
        schema = params.get("outputSchema") or {}
        _send({"id": req_id, "result": {"turn": {"id": "turn-1", "status": "inProgress", "items": [], "error": None}}})
        _send({"method": "turn/started", "params": {"threadId": thread_id, "turn": {"id": "turn-1", "status": "inProgress", "items": [], "error": None}}})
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

schema_bytes = json.dumps(schema, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
capture_path = pathlib.Path(os.environ["FAKE_CODEX_CAPTURE_JSON"])
capture_path.write_text(
    json.dumps(
        {
            "argv": args,
            "prompt": prompt,
            "schema_b64": base64.b64encode(schema_bytes).decode("ascii"),
        },
        ensure_ascii=False,
    ),
    encoding="utf-8",
)

turn_key_match = re.search(r'"turn_key":"([^"]+)"', prompt)
turn_key = turn_key_match.group(1) if turn_key_match else "sha256:" + "0" * 64

result = {
    "schema_version": "loopx_turn_result_v0",
    "turn_key": turn_key,
    "result_kind": "validated_progress",
    "completed_phases": ["host_execute", "typed_result"],
    "classification": "fixture_progress",
    "recommended_action": "Continue fixture",
    "next_action": "Verify output",
    "delivery_batch_scale": "implementation",
    "delivery_outcome": "outcome_progress",
    "vision_unchanged_reason": "Objective unchanged.",
    "path_delta_mode": "",
    "agent_vision_json": "",
    "progress_observation_json": "",
    "replan_successor_json": "",
    "summary": "Fixture completed.",
    "work_evidence": ["artifact:fixture-work"],
    "validation_evidence": ["check:fixture-check"],
}
extra = json.loads(os.environ.get("FAKE_CODEX_EXTRA_FIELDS", "{}"))
for field in schema.get("required", []):
    if field not in result:
        result[field] = extra.get(field, "")

_send({
    "method": "item/completed",
    "params": {
        "threadId": thread_id,
        "turnId": "turn-1",
        "item": {"id": "msg-1", "type": "agentMessage", "phase": "final_answer", "text": json.dumps(result, ensure_ascii=False)},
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
    return write_python_host_fixture(executable, source)


def _v0_codex_request(
    *,
    turn_key: str,
    capability_result_fields: dict[str, object] | None = None,
) -> dict[str, object]:
    request: dict[str, object] = {
        "schema_version": "loopx_turn_host_request_v0",
        "turn_key": turn_key,
        "route": "ready_for_host",
        "session": {
            "schema_version": "loopx_turn_session_binding_v0",
            "action": "start_new",
        },
        "turn_envelope": {
            "schema_version": "loopx_turn_envelope_v0",
            "goal_id": "fixture-goal",
            "agent_id": "codex-fixture",
            "action": {
                "selected_todo": {
                    "todo_id": "todo_fixture0001",
                    "text": "Advance fixture",
                }
            },
        },
        "result_contract": {
            "schema_version": "loopx_turn_result_v0",
            "completed_phases": ["host_execute", "typed_result"],
        },
    }
    if capability_result_fields is not None:
        request["capability_result_fields"] = capability_result_fields
    return request


def test_codex_cli_launch_emits_byte_identical_output_schema_for_reversed_capability_fields(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real run_codex_cli_host launches preserve built-in order and stabilize capability fields + required."""
    import base64

    project = tmp_path / "project"
    project.mkdir()
    executable = _capturing_fake_codex(tmp_path)

    # 1. Baseline launch with no capability extensions preserves exact built-in key order.
    baseline_capture = tmp_path / "capture-baseline.json"
    monkeypatch.setenv("FAKE_CODEX_CAPTURE_JSON", str(baseline_capture))
    monkeypatch.setenv("FAKE_CODEX_EXTRA_FIELDS", "{}")
    baseline_result = run_codex_cli_host(
        _v0_codex_request(turn_key="sha256:" + "1" * 64),
        runtime_root=tmp_path / "runtime-baseline",
        project=project,
        codex_bin=str(executable),
        timeout_seconds=10,
    )
    assert baseline_result["result_kind"] == "validated_progress"
    baseline_schema_bytes = base64.b64decode(json.loads(baseline_capture.read_text())["schema_b64"])
    baseline_schema = json.loads(baseline_schema_bytes.decode("utf-8"))
    # Built-in Structured Outputs property ordering must stay intact (not alphabetically reordered).
    assert list(baseline_schema["properties"])[:4] == [
        "schema_version",
        "turn_key",
        "result_kind",
        "completed_phases",
    ]
    assert baseline_schema["required"] == list(baseline_schema["properties"])

    # 2. Two real capability contributions supplied in opposite order (with reversed nested schema keys).
    cap_fields_order_a: dict[str, object] = {
        "reward_memory_reflection_json": {"maxLength": 2400, "type": "string"},
        "context_strategy_proposal_json": {"type": "string", "maxLength": 1600},
    }
    cap_fields_order_b: dict[str, object] = {
        "context_strategy_proposal_json": {"maxLength": 1600, "type": "string"},
        "reward_memory_reflection_json": {"type": "string", "maxLength": 2400},
    }
    extra_fields = {
        "context_strategy_proposal_json": '{"operator":"KeepRaw"}',
        "reward_memory_reflection_json": '{"lessons":[]}',
    }
    monkeypatch.setenv("FAKE_CODEX_EXTRA_FIELDS", json.dumps(extra_fields))

    capture_a = tmp_path / "capture-a.json"
    monkeypatch.setenv("FAKE_CODEX_CAPTURE_JSON", str(capture_a))
    result_a = run_codex_cli_host(
        _v0_codex_request(
            turn_key="sha256:" + "2" * 64,
            capability_result_fields=cap_fields_order_a,
        ),
        runtime_root=tmp_path / "runtime-a",
        project=project,
        codex_bin=str(executable),
        timeout_seconds=10,
    )

    capture_b = tmp_path / "capture-b.json"
    monkeypatch.setenv("FAKE_CODEX_CAPTURE_JSON", str(capture_b))
    result_b = run_codex_cli_host(
        _v0_codex_request(
            turn_key="sha256:" + "3" * 64,
            capability_result_fields=cap_fields_order_b,
        ),
        runtime_root=tmp_path / "runtime-b",
        project=project,
        codex_bin=str(executable),
        timeout_seconds=10,
    )

    schema_bytes_a = base64.b64decode(json.loads(capture_a.read_text())["schema_b64"])
    schema_bytes_b = base64.b64decode(json.loads(capture_b.read_text())["schema_b64"])
    assert schema_bytes_a == schema_bytes_b

    parsed_a = json.loads(schema_bytes_a.decode("utf-8"))
    parsed_b = json.loads(schema_bytes_b.decode("utf-8"))
    assert parsed_a["required"] == parsed_b["required"]
    assert list(parsed_a["properties"]) == parsed_a["required"]
    assert parsed_a["required"][: len(baseline_schema["required"])] == baseline_schema["required"]
    assert parsed_a["required"][len(baseline_schema["required"]) :] == [
        "context_strategy_proposal_json",
        "reward_memory_reflection_json",
    ]
    assert result_a["context_strategy_proposal_json"] == extra_fields["context_strategy_proposal_json"]
    assert result_b["reward_memory_reflection_json"] == extra_fields["reward_memory_reflection_json"]


def test_codex_shared_schema_determinism_across_roles_and_operation_host() -> None:
    """Shared schema generation yields byte-identical schemas for codex_roles and codex_operation_host."""
    req_a = _v0_codex_request(
        turn_key="sha256:" + "4" * 64,
        capability_result_fields={
            "reward_memory_reflection_json": {"maxLength": 2400, "type": "string"},
            "context_strategy_proposal_json": {"type": "string", "maxLength": 1600},
        },
    )
    req_b = _v0_codex_request(
        turn_key="sha256:" + "4" * 64,
        capability_result_fields={
            "context_strategy_proposal_json": {"maxLength": 1600, "type": "string"},
            "reward_memory_reflection_json": {"type": "string", "maxLength": 2400},
        },
    )

    _, schema_a = prepare_codex_cli_input(req_a)
    _, schema_b = prepare_codex_cli_input(req_b)
    assert schema_a == codex_cli_result_schema(req_a)
    assert json.dumps(schema_a, ensure_ascii=False, separators=(",", ":")) == json.dumps(
        schema_b, ensure_ascii=False, separators=(",", ":")
    )
    assert schema_a["required"] == schema_b["required"]

    # codex_roles.py wraps result_schema in decision_schema and writes json.dumps(schema).
    role_schema_a = _object_schema(
        {
            "instruction": {"type": ["string", "null"]},
            "result": {"anyOf": [schema_a, {"type": "null"}]},
        }
    )
    role_schema_b = _object_schema(
        {
            "instruction": {"type": ["string", "null"]},
            "result": {"anyOf": [schema_b, {"type": "null"}]},
        }
    )
    assert json.dumps(role_schema_a) == json.dumps(role_schema_b)

    # codex_operation_host.py passes result_schema directly as JSON-RPC outputSchema.
    assert json.dumps({"outputSchema": schema_a}) == json.dumps({"outputSchema": schema_b})


def test_real_bound_v1_replan_turns_keep_identical_static_prefix_and_schema(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two real File-backed v1 replan turns launch Codex with identical static prefix and schema bytes."""
    import base64

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_fixture(tmp_path)
    _configure_selected_todo_replan_fixture(project, registry)
    _initialize_git_checkout(project)
    _initialize_fixture_authority(project, runtime, provider="file")
    executable = _capturing_fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_EXTRA_FIELDS", "{}")

    captures: list[dict[str, object]] = []
    review_commands: list[str] = []
    expected_context_ids: list[str] = []
    for index, turn_id in enumerate(("turn_prefix_replan_0001", "turn_prefix_replan_0002"), start=1):
        code, initial = _run_guard_cli(
            registry,
            runtime,
            "quota",
            "should-run",
            "--goal-id",
            GOAL_ID,
            "--agent-id",
            AGENT_ID,
            "--turn-instance-id",
            turn_id,
            "--codex-app",
            cwd=project,
        )
        assert code == 0 and initial["decision"] == "autonomous_replan_required", initial
        _bind_selected_replan_guard(registry, runtime, project, turn_id)
        capture_dir = tmp_path / f"capture-{index}"
        code, emitted = _run_guard_cli(
            registry,
            runtime,
            "quota",
            "should-run",
            "--goal-id",
            GOAL_ID,
            "--agent-id",
            AGENT_ID,
            "--todo-id",
            SELECTED_REPLAN_TODO_ID,
            "--turn-instance-id",
            turn_id,
            "--codex-app",
            "--decision-output-dir",
            str(capture_dir),
            cwd=project,
        )
        assert code == 0, emitted
        source = json.loads((capture_dir / "decision.json").read_bytes())
        assert emitted == source and source["schema_version"] == "loopx_turn_envelope_v1"

        existing_session = codex_cli_session_binding(
            runtime,
            work_contract=source,
            session_scope="agent",
        )
        plan = build_loopx_turn_plan(
            source,
            host="codex-cli",
            execution_mode="isolated-headless",
            session_binding=existing_session,
            turn_instance_id=turn_id,
        )
        assert plan["session"]["action"] == ("start_new" if index == 1 else "resume")
        plan = prepare_turn_decision_capture(
            plan,
            journal_path=tmp_path / f"turn-{index}" / "journal.json",
            decision=plan["work_contract"],
            existing_journal=False,
        )
        assert plan["route"]["kind"] == "replan_required"
        request = build_loopx_turn_host_request(plan)

        capture_file = tmp_path / f"codex-launch-{index}.json"
        monkeypatch.setenv("FAKE_CODEX_CAPTURE_JSON", str(capture_file))
        result = run_codex_cli_host(
            request,
            runtime_root=runtime,
            project=project,
            codex_bin=str(executable),
            registry_path=registry,
            timeout_seconds=10,
        )
        assert result["result_kind"] == "validated_progress"
        captured = json.loads(capture_file.read_text(encoding="utf-8"))
        captures.append(captured)

        prompt_text = str(captured["prompt"])
        model_payload, _ = json.JSONDecoder().raw_decode(prompt_text.split("Turn request:\n", 1)[1])
        review_commands.append(str(model_payload["detail_ref"]["replan_action_packet"]["review"]))
        expected_context_ids.append(str(source["autonomous_replan_obligation"]["replan_context"]["context_id"]))

    prefix_1 = str(captures[0]["prompt"]).split("\nTurn request:\n", 1)[0]
    prefix_2 = str(captures[1]["prompt"]).split("\nTurn request:\n", 1)[0]
    assert prefix_1 == prefix_2
    assert "Read detail_ref.replan_action_packet.review" in prefix_1
    assert "before reading detail_ref.replan_action_packet.writeback" in prefix_1
    assert re.search(r"loopx_[0-9a-f]{12,}", prefix_1) is None
    assert base64.b64decode(str(captures[0]["schema_b64"])) == base64.b64decode(
        str(captures[1]["schema_b64"])
    )

    # Execute the delivered staged replan review reader without mutating runtime state.
    before_runtime = {path: path.read_bytes() for path in runtime.rglob("*") if path.is_file()}
    review_proc = subprocess.run(
        shlex.split(review_commands[0]),
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(review_proc.stdout)["context_id"] == expected_context_ids[0]
    assert {path: path.read_bytes() for path in runtime.rglob("*") if path.is_file()} == before_runtime

    # Tampering the expected source hash on the reader command must fail closed.
    tampered_args = shlex.split(review_commands[0])
    hash_flag_index = tampered_args.index("--source-hash")
    tampered_args[hash_flag_index + 1] = "sha256:" + "0" * 64
    tampered_proc = subprocess.run(tampered_args, capture_output=True, text=True, check=False)
    assert tampered_proc.returncode != 0


def test_keep_raw_prompt_determinism_for_epoch_prefetch_and_semantic_unit_fold() -> None:
    """Both epoch_prefetch.KeepRaw and semantic_unit_fold.KeepRaw render deterministically and keep all facts."""
    base_request = _v0_codex_request(turn_key="sha256:" + "5" * 64)
    failure_a = {"z_detail": "exit 1", "a_failure_id": "fail-001"}
    failure_b = {"a_failure_id": "fail-001", "z_detail": "exit 1"}
    obligation_a = {"z_owner": "worker-1", "a_obligation_id": "obl-001"}
    obligation_b = {"a_obligation_id": "obl-001", "z_owner": "worker-1"}

    # 1. epoch_prefetch.KeepRaw in codex_cli._render_prompt
    epoch_req_a = {
        **base_request,
        "epoch_prefetch": {
            "operator": "KeepRaw",
            "fallback_reason": "hydration_digest_mismatch",
            "preserved_failure_facts": [failure_a],
            "preserved_open_obligations": [obligation_a],
        },
    }
    epoch_req_b = {
        **base_request,
        "epoch_prefetch": {
            "operator": "KeepRaw",
            "fallback_reason": "hydration_digest_mismatch",
            "preserved_failure_facts": [failure_b],
            "preserved_open_obligations": [obligation_b],
        },
    }
    epoch_prompt_a, _ = prepare_codex_cli_input(epoch_req_a)
    epoch_prompt_b, _ = prepare_codex_cli_input(epoch_req_b)
    assert epoch_prompt_a == epoch_prompt_b
    assert '"a_failure_id": "fail-001", "z_detail": "exit 1"' in epoch_prompt_a
    assert '"a_obligation_id": "obl-001", "z_owner": "worker-1"' in epoch_prompt_a

    # 2. semantic_unit_fold.KeepRaw in both prepare_codex_cli_input and host_candidate.render_prompt
    fold_req_a = {
        **base_request,
        "semantic_unit_fold": {
            "operator": "KeepRaw",
            "fallback_reason": "boundary_mismatch",
            "preserved_failure_facts": [failure_a],
            "preserved_open_obligations": [obligation_a],
        },
    }
    fold_req_b = {
        **base_request,
        "semantic_unit_fold": {
            "operator": "KeepRaw",
            "fallback_reason": "boundary_mismatch",
            "preserved_failure_facts": [failure_b],
            "preserved_open_obligations": [obligation_b],
        },
    }
    codex_fold_a, _ = prepare_codex_cli_input(fold_req_a)
    codex_fold_b, _ = prepare_codex_cli_input(fold_req_b)
    assert codex_fold_a == codex_fold_b
    assert '"a_failure_id": "fail-001", "z_detail": "exit 1"' in codex_fold_a
    assert '"a_obligation_id": "obl-001", "z_owner": "worker-1"' in codex_fold_a

    generic_fold_a = render_generic_prompt(
        {
            **base_request,
            "_model_input": {
                "schema_version": "loopx_turn_model_context_v0",
                "turn_key": base_request["turn_key"],
                "semantic_unit_fold": fold_req_a["semantic_unit_fold"],
            },
        }
    )
    generic_fold_b = render_generic_prompt(
        {
            **base_request,
            "_model_input": {
                "schema_version": "loopx_turn_model_context_v0",
                "turn_key": base_request["turn_key"],
                "semantic_unit_fold": fold_req_b["semantic_unit_fold"],
            },
        }
    )
    assert generic_fold_a == generic_fold_b
    assert '"a_failure_id": "fail-001", "z_detail": "exit 1"' in generic_fold_a
    assert '"a_obligation_id": "obl-001", "z_owner": "worker-1"' in generic_fold_a


def test_result_schema_preserves_literal_arrays_named_like_keywords() -> None:
    literal = {"required": ["z", "a"], "type": ["z", "a"]}
    descriptor = {
        "properties": {"const": {"type": ["string", "null"]}},
        "const": literal, "enum": [literal], "default": literal,
        "examples": [literal], "x-annotation": literal,
    }
    schema = codex_cli_result_schema({"capability_result_fields": {"custom": descriptor}})
    projected = schema["properties"]["custom"]
    assert projected["properties"]["const"]["type"] == ["null", "string"]
    for keyword in ("const", "enum", "default", "examples", "x-annotation"):
        assert projected[keyword] == descriptor[keyword]


def test_property_nested_schema_permutations_and_tuples_are_byte_identical() -> None:
    """Property test: 120 random nested schema permutations yield byte-identical output schemas."""
    import random

    rng = random.Random(20261206)

    def _random_nested_schema(depth: int) -> dict[str, object]:
        if depth <= 0:
            return {"type": "string", "maxLength": rng.randint(16, 4096)}
        prop_names = [f"field_{i}" for i in range(rng.randint(2, 5))]
        rng.shuffle(prop_names)
        props = {name: _random_nested_schema(depth - 1) for name in prop_names}
        required = list(prop_names)
        rng.shuffle(required)
        type_spec: object = ["null", "object"] if rng.random() < 0.5 else "object"
        schema: dict[str, object] = {
            "additionalProperties": False,
            "properties": props,
            "required": required,
            "type": type_spec,
        }
        if rng.random() < 0.4:
            schema["anyOf"] = (
                {"maxLength": 64, "type": "string"},
                {"type": "null"},
            )
        return schema

    def _permute(value: object, key_name: str | None = None) -> object:
        if isinstance(value, dict):
            items = list(value.items())
            rng.shuffle(items)
            return {k: _permute(v, key_name=str(k)) for k, v in items}
        if isinstance(value, (list, tuple)):
            items = [_permute(v) for v in value]
            if key_name in {"required", "type"} and all(isinstance(v, str) for v in items):
                rng.shuffle(items)
            return tuple(items) if isinstance(value, tuple) and rng.random() < 0.5 else items
        return value

    base = _v0_codex_request(turn_key="sha256:" + "8" * 64)
    for trial in range(120):
        cap_count = rng.randint(2, 5)
        cap_names = [f"cap_{trial}_{i}" for i in range(cap_count)]
        caps_a = {name: _random_nested_schema(rng.randint(0, 3)) for name in cap_names}
        caps_b = _permute(caps_a)
        assert isinstance(caps_b, dict)
        schema_a = json.dumps(codex_cli_result_schema({**base, "capability_result_fields": caps_a}))
        schema_b = json.dumps(codex_cli_result_schema({**base, "capability_result_fields": caps_b}))
        assert schema_a == schema_b
        role_a = json.dumps(_object_schema(codex_cli_result_schema({**base, "capability_result_fields": caps_a})["properties"]))
        role_b = json.dumps(_object_schema(codex_cli_result_schema({**base, "capability_result_fields": caps_b})["properties"]))
        assert role_a == role_b


def test_property_all_four_keep_raw_renderers_are_key_order_invariant() -> None:
    """Property test: all 4 KeepRaw renderers emit identical bytes under randomized dict key orders."""
    import random

    from loopx.control_plane.turn_driver.epoch_prefetch import _format_epoch_prefetch_hook_output
    from loopx.control_plane.turn_driver.semantic_unit_hook import _format_semantic_unit_hook_output

    rng = random.Random(20261207)
    base = _v0_codex_request(turn_key="sha256:" + "9" * 64)

    def _shuffle_dict(d: dict[str, object]) -> dict[str, object]:
        items = list(d.items())
        rng.shuffle(items)
        return {k: (_shuffle_dict(v) if isinstance(v, dict) else v) for k, v in items}

    for trial in range(40):
        facts_src = [
            {f"k_{i}": f"v_{trial}_{i}", "nested": {"z": i, "a": i + 1, "m": i + 2}}
            for i in range(rng.randint(1, 4))
        ]
        obls_src = [
            {"z_owner": f"w-{i}", "a_id": f"obl-{trial}-{i}", "meta": {"p": 1, "b": 2}}
            for i in range(rng.randint(1, 3))
        ]
        facts_a = [_shuffle_dict(item) for item in facts_src]
        facts_b = [_shuffle_dict(item) for item in facts_src]
        obls_a = [_shuffle_dict(item) for item in obls_src]
        obls_b = [_shuffle_dict(item) for item in obls_src]

        # 1. codex_cli._render_prompt (epoch_prefetch + semantic_unit_fold)
        ep_a = {
            **base,
            "epoch_prefetch": {
                "operator": "KeepRaw",
                "fallback_reason": "digest_mismatch",
                "preserved_failure_facts": facts_a,
                "preserved_open_obligations": obls_a,
            },
        }
        ep_b = {
            **base,
            "epoch_prefetch": {
                "operator": "KeepRaw",
                "fallback_reason": "digest_mismatch",
                "preserved_failure_facts": facts_b,
                "preserved_open_obligations": obls_b,
            },
        }
        assert prepare_codex_cli_input(ep_a)[0] == prepare_codex_cli_input(ep_b)[0]

        # 2. host_candidate.render_prompt
        sf_a = {
            "operator": "KeepRaw",
            "fallback_reason": "boundary_mismatch",
            "preserved_failure_facts": facts_a,
            "preserved_open_obligations": obls_a,
        }
        sf_b = {
            "operator": "KeepRaw",
            "fallback_reason": "boundary_mismatch",
            "preserved_failure_facts": facts_b,
            "preserved_open_obligations": obls_b,
        }
        assert render_generic_prompt({**base, "_model_input": {"schema_version": "loopx_turn_model_context_v0", "turn_key": base["turn_key"], "semantic_unit_fold": sf_a}}) == render_generic_prompt({**base, "_model_input": {"schema_version": "loopx_turn_model_context_v0", "turn_key": base["turn_key"], "semantic_unit_fold": sf_b}})

        # 3. epoch_prefetch hook formatter
        ep_hook_meta = {
            "schema_version": "epoch_prefetch_v0",
            "operator": "KeepRaw",
            "status": "fallback",
            "fallback_reason": "digest_mismatch",
            "trust_level": "tool",
            "context_epoch": "epoch-1",
            "replayed": False,
            "executed": False,
            "round_trips_saved": 0,
            "bytes_saved": 0,
            "receipt_sha256": "sha256:" + "a" * 64,
            "error_observation": "fallback",
        }
        ep_out_a = _format_epoch_prefetch_hook_output(
            "PreToolUse",
            {**ep_hook_meta, "preserved_failure_facts": facts_a, "preserved_open_obligations": obls_a},
            continuation_text="continuation.md",
            raw_recovery_text="Use the original capture reader.",
        )
        ep_out_b = _format_epoch_prefetch_hook_output(
            "PreToolUse",
            {**ep_hook_meta, "preserved_failure_facts": facts_b, "preserved_open_obligations": obls_b},
            continuation_text="continuation.md",
            raw_recovery_text="Use the original capture reader.",
        )
        additional_context = ep_out_a["hookSpecificOutput"]["additionalContext"]
        assert additional_context == ep_out_b["hookSpecificOutput"]["additionalContext"]
        assert additional_context.startswith("Use the original capture reader.\nPreserved failure facts: ")

        # 4. semantic_unit_hook formatter
        su_out_a = _format_semantic_unit_hook_output("PostToolUse", sf_a)
        su_out_b = _format_semantic_unit_hook_output("PostToolUse", sf_b)
        assert su_out_a["hookSpecificOutput"]["additionalContext"] == su_out_b["hookSpecificOutput"]["additionalContext"]


def test_property_hook_registration_permutations_and_pythonhashseed_stability() -> None:
    """Property test: hook registration order and PYTHONHASHSEED never alter prompt prefix or schema."""
    import itertools
    import os
    import sys

    from loopx.control_plane.capability_hooks import (
        TurnContextHookRegistration,
        dispatch_turn_context_hooks,
        project_turn_context,
    )

    base = _v0_codex_request(turn_key="sha256:" + "7" * 64)
    hook_specs = [
        ("hook.zeta", "cap-z", "zeta_slot", {"zeta_field": {"z": 1, "a": 2}}, ["Zeta guidance."], {"zeta_out": {"maxLength": 120, "type": "string"}}),
        ("hook.alpha", "cap-a", "alpha_slot", {"alpha_field": {"b": 1, "a": 2}}, ["Alpha guidance."], {"alpha_out": {"type": "string", "maxLength": 64}}),
        ("hook.mid", "cap-m", "mid_slot", {"mid_field": "ok"}, ["Mid guidance."], {"mid_out": {"maxLength": 96, "type": "string"}}),
    ]
    baseline_prompt: str | None = None
    baseline_schema: str | None = None
    for perm in itertools.permutations(hook_specs):
        payload: dict[str, object] = {
            "turn_envelope": {
                "goal_id": "fixture-goal",
                "agent_id": "fixture-agent",
                "boundary": {"write_scope": []},
            }
        }
        regs = [
            TurnContextHookRegistration(
                hook_id,
                cap_id,
                (slot,),
                lambda s=slot, cf=ctx, ins=inst, rf=res: {
                    "readback": {s: {"ok": True}},
                    "context_fields": cf,
                    "instructions": ins,
                    "result_fields": rf,
                },
            )
            for hook_id, cap_id, slot, ctx, inst, res in perm
        ]
        dispatch_turn_context_hooks(payload, tuple(regs))
        projected = project_turn_context(payload)
        req = {**base, **projected}
        prompt, schema = prepare_codex_cli_input(req)
        schema_json = json.dumps(schema)
        if baseline_prompt is None:
            baseline_prompt = prompt
            baseline_schema = schema_json
        else:
            assert prompt == baseline_prompt
            assert schema_json == baseline_schema

    # Verify cross-PYTHONHASHSEED determinism even when set inputs reach host_context_projection.
    script = (
        "import json, hashlib; "
        "from loopx.control_plane.hook_runtime.turn_context import host_context_projection; "
        "req = {'a_ctx': 1, 'b_ctx': 2, 'c_ctx': 3, "
        "'capability_context_fields': {'c_ctx', 'a_ctx', 'b_ctx'}, "
        "'capability_instructions': {'ins_z', 'ins_a'}, "
        "'capability_result_fields': {'z_f': {'required': ['b', 'a'], 'type': ('null', 'object')}, 'a_f': {'type': 'string', 'maxLength': 10}}}; "
        "proj = host_context_projection(req); "
        "print(hashlib.sha256(json.dumps(proj).encode('utf-8')).hexdigest())"
    )
    digests = set()
    for seed in ("1", "42", "99991"):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True, env=env)
        digests.add(proc.stdout.strip())
    assert len(digests) == 1


def test_finalize_request_renders_prompt_only_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """run_codex_cli_host with finalize_request must not build and discard initial_prompt before open_session."""
    from loopx.control_plane.turn_driver import codex_cli as codex_cli_mod

    render_calls = 0
    original_render = codex_cli_mod._render_prompt

    def _counting_render(request, *, checked):
        nonlocal render_calls
        render_calls += 1
        return original_render(request, checked=checked)

    monkeypatch.setattr(codex_cli_mod, "_render_prompt", _counting_render)
    base = _v0_codex_request(turn_key="sha256:" + "6" * 64)
    project = tmp_path / "proj"
    project.mkdir()
    runtime = tmp_path / "rt"
    runtime.mkdir()
    fake_bin = tmp_path / "codex"
    fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_bin.chmod(0o755)

    class _FakeOarClient:
        def open_session(self, params, *, timeout=None):
            return {"session_key": "sk-1", "native_session_id": "thread-1"}

        def prompt_stream(self, params, *, on_event=None, timeout=None, launch_guard=None, **kwargs):
            if callable(launch_guard):
                with launch_guard():
                    payload = params() if callable(params) else params
            else:
                payload = params() if callable(params) else params
            assert isinstance(payload, dict) and isinstance(payload.get("input"), str)
            return {
                "kind": "completed",
                "outcome": {"kind": "completed"},
                "native_session_id": "thread-1",
                "text": json.dumps({
                    "turn_key": base["turn_key"],
                    "result_kind": "wait",
                    "completed_phases": ["host_execute", "typed_result"],
                    "classification": "ready",
                    "next_action": "stop",
                    "recommended_action": "wait",
                    "summary": "done",
                    "path_delta_mode": "unchanged",
                    "agent_vision_json": "",
                    "vision_unchanged_reason": "unchanged",
                    "progress_observation_json": "",
                    "replan_successor_json": "",
                    "work_evidence": None,
                    "validation_evidence": None,
                }),
            }

        def close_session(self, session_key, *, timeout=None):
            return {"closed": True}

    result = run_codex_cli_host(
        base,
        runtime_root=runtime,
        project=project,
        codex_bin=str(fake_bin),
        oar_client=_FakeOarClient(),  # type: ignore[arg-type]
        finalize_request=lambda req: dict(req),
        timeout_seconds=10,
    )
    assert result["result_kind"] == "wait"
    assert render_calls == 1
