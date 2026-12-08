from __future__ import annotations

import hashlib
import json
import os
import shlex
import sys
from pathlib import Path


def _resolve_json_pointer(document, pointer: str):
    assert pointer.startswith("/"), pointer
    current = document
    for raw in pointer[1:].split("/"):
        segment = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(current, list):
            current = current[int(segment)]
        else:
            current = current[segment]
    return current


def assert_host_task_context(model_input, source):
    """Check source parity outside the executor-owned presentation boundary.

    Every task field and unknown addition must survive inline when no capture
    reader is attached, or remain faithfully represented in the thin frame plus
    verified offloaded pointers/digests when `detail_ref.captured_decision` is
    readable via `quota context-read`.
    """
    assert model_input["schema_version"] == "loopx_turn_model_context_v0"
    assert model_input["source_schema_version"] == "loopx_turn_host_request_v1"
    assert not {"work_contract", "turn_envelope", "turn_authority"}.intersection(model_input)
    context = model_input["task_context"]
    detail_ref = model_input.get("detail_ref")
    offloaded_pointers = (
        detail_ref.get("offloaded_pointers")
        if isinstance(detail_ref, dict)
        else None
    )
    if isinstance(offloaded_pointers, list) and offloaded_pointers:
        assert "cli_channel" not in context.get("interaction_contract", {})
        for field in (
            "goal_id", "status", "state", "effective_action", "should_run",
            "normal_delivery_allowed", "recovery_delivery_allowed",
            "workspace_repair_allowed", "safe_bypass_allowed", "reason",
            "agent_identity", "execution_obligation", "work_lane_contract",
            "selected_todo", "execution_profile",
        ):
            if field in source:
                expected_val = source[field]
                if (
                    field == "selected_todo"
                    and isinstance(expected_val, dict)
                    and isinstance(expected_val.get("text"), str)
                    and expected_val.get("title") == expected_val.get("text")
                    and "title" not in context[field]
                ):
                    expected_val = {k: v for k, v in expected_val.items() if k != "title"}
                assert json.dumps(context[field], sort_keys=True, ensure_ascii=False) == json.dumps(
                    expected_val, sort_keys=True, ensure_ascii=False,
                ), field
        src_agent = source["interaction_contract"]["agent_channel"]
        ctx_agent = context["interaction_contract"]["agent_channel"]
        for field in ("primary_action", "must_attempt", "delivery_allowed", "quiet_noop_allowed", "required_reads"):
            if field in src_agent:
                assert ctx_agent[field] == src_agent[field], field
        src_wc = src_agent.get("work_context")
        ctx_wc = ctx_agent.get("work_context")
        is_replan = (
            source.get("replan_action_packet") is not None
            or source.get("autonomous_replan_obligation") is not None
        )
        if isinstance(src_wc, dict) and src_wc.get("sources"):
            assert isinstance(ctx_wc, dict)
            if is_replan:
                assert isinstance(ctx_wc.get("sources"), list) and len(ctx_wc["sources"]) == len(src_wc["sources"])
            else:
                assert "sources" not in ctx_wc
                assert ctx_wc.get("sources_offloaded") is True
                assert ctx_wc.get("source_count") == len(src_wc["sources"])
                assert "/interaction_contract/agent_channel/work_context/sources" in offloaded_pointers
        digests = detail_ref.get("section_digests")
        assert isinstance(digests, dict) and set(digests) == set(offloaded_pointers)
        for pointer in offloaded_pointers:
            _resolve_json_pointer(source, pointer)
            digest = digests[pointer]
            assert isinstance(digest, str) and len(digest) == 16 and all(c in "0123456789abcdef" for c in digest)
        if "source_decision_hash" in model_input:
            assert model_input["source_decision_hash"] == source["contract_binding"]["content_hash"]
        return context
    if source.get("effective_action") == "normal_run" and source.get("normal_delivery_allowed") is True:
        source = dict(source)
        for key in ("agent_todo_summary", "user_todo_summary"):
            complete_summary, model_summary = source.get(key), context.get(key)
            if not isinstance(complete_summary, dict) or not isinstance(model_summary, dict):
                continue
            omitted = complete_summary.keys() - model_summary.keys()
            assert all(complete_summary[lane] == [] for lane in omitted), omitted
            source[key] = {field: value for field, value in complete_summary.items() if field not in omitted}
    outer_fields = {"schema_version", "contract_binding", "projection_envelope", "scheduler_hint",
                    "automation_cadence_readback", "automation_liveness", "scheduler_execution_context",
                    "promotion_readiness_warning", "completed_todo_archive_warning"}
    expected = {field: value for field, value in source.items() if field not in outer_fields}
    hints = expected.get("todo_write_hint")
    if isinstance(hints, dict):
        from loopx.control_plane.todos.write_hint import STANDARD_TODO_WRITE_HINT_RULE

        commands = {"section", "agent_todo_command_template", "user_action_command_template",
                    "user_gate_command_template"}
        if (source.get("normal_delivery_allowed") is True
                and source.get("effective_action") == "normal_run"
                and hints.get("rule") == STANDARD_TODO_WRITE_HINT_RULE):
            commands.add("rule")
        retained = {k: v for k, v in hints.items() if k not in commands or not isinstance(v, str)}
        if retained:
            expected["todo_write_hint"] = retained
        elif hints:
            del expected["todo_write_hint"]
    heartbeat = expected.get("heartbeat_recommendation")
    if (source.get("normal_delivery_allowed") is True and isinstance(heartbeat, dict)
            and heartbeat.get("recommended_mode") == "steering_audit_then_one_step"
            and heartbeat.get("spend_policy") == (
                "append exactly one heartbeat spend only after scope-bounded work "
                "is validated and written back; one_step: mode, not an operation limit"
            )):
        expected["heartbeat_recommendation"] = {k: v for k, v in heartbeat.items() if k != "spend_policy"}
    observations = expected.get("turn_start_capability_hook_dispatch")
    rendered_observations = context.get("turn_start_capability_hook_dispatch")
    if isinstance(observations, dict) and isinstance(rendered_observations, dict) and set(rendered_observations) == {"results"}:
        assert observations["failures"] == observations["required_reads"] == []
        assert all(row["status"] in {"empty", "not_applicable"} and row["observation_count"] == 0
                   for row in observations["results"])
        expected["turn_start_capability_hook_dispatch"] = {"results": [
            {key: row[key] for key in ("hook_id", "capability_id", "status")} for row in observations["results"]
        ]}
    recall = expected.get("reward_memory_recall")
    rendered_recall = context.get("reward_memory_recall")
    if isinstance(recall, dict) and isinstance(rendered_recall, dict) and set(rendered_recall) == {"status", "goal_id", "agent_id"}:
        assert recall["status"] == "disabled" and recall["context"] is None
        assert recall["experiment"]["automatic_recall"] is recall["experiment"]["automatic_ingest"] is False
        expected["reward_memory_recall"] = {key: recall[key] for key in ("status", "goal_id", "agent_id")}
    interaction = {key: value for key, value in source["interaction_contract"].items() if key != "cli_channel"}
    preparation = expected.get("execution_preparation")
    if isinstance(preparation, dict) and "execution_preparation" not in context:
        agent = interaction["agent_channel"]
        assert preparation["state"] == "ready" and agent["delivery_allowed"] is True
        assert preparation == agent["execution_preparation"]
        assert preparation == source["interaction_contract"]["cli_channel"]["execution_preparation"]
        assert preparation["todo_id"] == source["selected_todo"]["todo_id"]
        del expected["execution_preparation"]
        interaction["agent_channel"] = {key: value for key, value in agent.items() if key != "execution_preparation"}
    assert set(context) == set(expected), {
        "unexpected": sorted(context.keys() - expected.keys()),
        "missing": sorted(expected.keys() - context.keys()),
    }
    for field in set(expected) - {"interaction_contract"}:
        assert json.dumps(context[field], sort_keys=True, ensure_ascii=False) == json.dumps(
            expected[field], sort_keys=True, ensure_ascii=False), field
    assert context["interaction_contract"] == interaction
    if "source_decision_hash" in model_input:
        assert model_input["source_decision_hash"] == source["contract_binding"]["content_hash"]
    return context


def assert_host_capture_readback(model_detail, saved_detail):
    """The model can read the same original capture referenced by the wire."""
    expected = dict(saved_detail)
    if os.name == "nt":
        path = saved_detail["captured_decision"]["path"]
        literal = "'" + path.replace("'", "''") + "'"
        expected["full_decision"] = f"Get-Content -LiteralPath {literal} -Raw -Encoding utf8 -ErrorAction Stop"
    if os.name != "posix" or not hasattr(os, "getuid"):
        assert model_detail == expected
        return None

    capture = saved_detail["captured_decision"]
    digest = hashlib.sha256(Path(capture["path"]).read_bytes()).hexdigest()
    assert capture["sha256"] == digest
    command = model_detail["context_read"]
    reader = shlex.split(command)
    action = reader.index("--format")
    assert reader[action:action + 4] == ["--format", "json", "quota", "context-read"]
    assert reader[reader.index("--capture-file") + 1] == capture["path"]
    assert reader[reader.index("--capture-sha256") + 1] == digest
    expected["context_read"] = command
    if "offloaded_pointers" in model_detail:
        pointers = model_detail["offloaded_pointers"]
        assert isinstance(pointers, list) and pointers and pointers == sorted(pointers)
        assert all(isinstance(ptr, str) and ptr.startswith("/") for ptr in pointers)
        assert model_detail.get("context_read_command") == f"{command} --select <pointer>"
        digests = model_detail.get("section_digests")
        assert isinstance(digests, dict) and set(digests) == set(pointers)
        assert all(
            isinstance(v, str) and len(v) == 16 and all(c in "0123456789abcdef" for c in v)
            for v in digests.values()
        )
        expected["context_read_command"] = model_detail["context_read_command"]
        expected["offloaded_pointers"] = pointers
        expected["section_digests"] = digests
    assert model_detail == expected
    return reader


def write_python_host_fixture(path: Path, source: str) -> Path:
    """Launch the same fixture through the real Host supervisor on each OS."""
    if os.name != "nt":
        path.write_text(source, encoding="utf-8")
        path.chmod(0o755)
        return path

    # Windows cannot execute a POSIX shebang. Use a native console launcher,
    # keeping argv, pipes, exit codes and supervision on the real process path.
    from distlib.scripts import ScriptMaker

    script = path.with_suffix(".py")
    script.write_text(source, encoding="utf-8")
    maker = ScriptMaker(str(path.parent), str(path.parent))
    maker.executable = sys.executable
    maker.force = True
    maker.variants = {""}
    maker.make(script.name)
    return path.with_suffix(".exe")


COUNTER_PROCESS_SOURCE = """
import os
import signal
import sys
import time
from pathlib import Path

marker = Path(sys.argv[1])
pid_path = Path(sys.argv[2])
interval_seconds = float(sys.argv[3])
pause_path = Path(sys.argv[4]) if len(sys.argv) == 5 else None

signal.signal(signal.SIGTERM, signal.SIG_IGN)
pid_path.write_text(str(os.getpid()), encoding="utf-8")
staged = marker.with_name(f".{marker.name}.{os.getpid()}.tmp")
counter = 0
while True:
    staged.write_text(str(counter), encoding="utf-8")
    if pause_path is not None:
        pause_path.touch()
        signal.pause()
    os.replace(staged, marker)
    counter += 1
    time.sleep(interval_seconds)
"""
