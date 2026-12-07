"""Selection planning may omit scalar prose; captured values and navigation stay exact."""
import argparse
import hashlib
import json
import os
import shlex
import tempfile

import pytest

from loopx import cli
from loopx.cli_commands.quota_capture import read_context_capture
from loopx.control_plane.quota import turn_envelope
from loopx.control_plane.turn_driver.decision_capture import (
    context_capture_read_command,
    context_selection_binding,
    write_context_read_reference,
    write_decision_capture,
)


def captured_reader(tmp_path, value, **options):
    raw = json.dumps(value, ensure_ascii=False).encode()
    path = tmp_path / "capture.json"
    path.write_bytes(raw)
    args = argparse.Namespace(capture_file=str(path), capture_sha256=hashlib.sha256(raw).hexdigest(),
        offset=0, page_bytes=64000, max_page_output_bytes=64000, format="json",
        select=options.pop("select", None), **options)
    return path, raw, args


@pytest.fixture
def transported_contexts(monkeypatch):
    observed = []
    original = turn_envelope._turn_envelope_result

    def record(operation, **request):
        if operation == "context_select":
            observed.append(request["context"])
        return original(operation, **request)

    monkeypatch.setattr(turn_envelope, "_turn_envelope_result", record)
    return observed


def test_explicit_reader_transports_less_prose_and_returns_original_values(tmp_path, transported_contexts):
    text = "Keep the complete final stop. 保留末尾约束🙂 " * 90
    value = {"rows": [{"text": text, "small": "ab", "empty": {}, "array": []}],
        "a/b": {"~": None}, "numbers": [0, False, None, -0.0, 9007199254740993],
        "optional": "Unselected historical supporting material. " * 200}
    path, raw, args = captured_reader(tmp_path, value, select=["/rows/0", "/a~1b/~0", "/numbers"])
    page = read_context_capture(args)
    assert page["ok"] and page["eof"], page
    selected = {row["pointer"]: row["value"] for row in json.loads(page["content"])["selections"]}
    assert selected == {"/rows/0": value["rows"][0], "/a~1b/~0": None, "/numbers": value["numbers"]}
    assert "-0.0" in page["content"] and "9007199254740993" in page["content"]
    assert path.read_bytes() == raw
    assert len(transported_contexts) == 1
    transported = transported_contexts[0]
    assert len(json.dumps(transported, ensure_ascii=False).encode()) < len(raw) // 2
    # The planning transport carries addresses; exact scalar values above come
    # from the independently verified original, including non-JS-safe numbers.
    assert text not in json.dumps(transported, ensure_ascii=False)


@pytest.mark.parametrize("mode", ["initial", "root_index", "nested_index"])
def test_navigation_preserves_original_values_and_index_metadata(tmp_path, transported_contexts, mode):
    instruction = "Preserve all current requirements and stop before publication. " * 10
    value = {"ok": True, "goal_id": "synthetic",
        "interaction_contract": {"schema_version": "loopx_interaction_contract_v0",
            "agent_channel": {"work_context": {"instruction": instruction, "sources": []}}}}
    options = {"initial_read": True} if mode == "initial" else {
        "list_fields": True, "select": [""] if mode == "root_index" else ["/interaction_contract"]}
    path, raw, args = captured_reader(tmp_path, value, **options)
    page = read_context_capture(args)
    assert page["ok"] and page["eof"], page
    assert path.read_bytes() == raw
    if mode == "initial":
        assert transported_contexts == [value]
        assert instruction in page["content"]
    else:
        parent = value if mode == "root_index" else value["interaction_contract"]
        prefix = "" if mode == "root_index" else "/interaction_contract"
        fields = json.loads(page["content"])["selections"][0]["fields"]
        expected = {}
        for key, item in parent.items():
            pointer = prefix + "/" + key
            field = {"pointer": pointer,
                     "type": "object" if isinstance(item, dict) else "boolean" if isinstance(item, bool) else "string",
                     "bytes": len(json.dumps(item, ensure_ascii=False, separators=(",", ":")).encode())}
            if isinstance(item, dict):
                field["count"] = len(item)
            expected[pointer] = field
        assert {field["pointer"]: field for field in fields} == expected
        if mode == "root_index":
            assert transported_contexts == [value]
        else:
            assert instruction not in json.dumps(transported_contexts, ensure_ascii=False)


def test_short_scalar_arrays_do_not_grow_the_planning_payload(tmp_path, transported_contexts):
    value = {"values": [0, 1, False, True, None, "", "a", "ab"] * 60}
    _, raw, args = captured_reader(tmp_path, value, select=["/values"])
    page = read_context_capture(args)
    assert page["ok"] and page["eof"], page
    assert len(transported_contexts) == 1
    assert len(json.dumps(transported_contexts[0], ensure_ascii=False).encode()) <= len(raw)
    assert json.loads(page["content"])["selections"][0]["value"] == value["values"]


def test_deep_selection_keeps_the_existing_json_reader_depth(tmp_path, transported_contexts):
    text = "Preserve the original deep tail constraint. " * 20
    value = text
    for _ in range(650):
        value = {"v": value}
    _, _, args = captured_reader(tmp_path, value, select=["/v" * 650])
    page = read_context_capture(args)
    assert page["ok"] and page["eof"], page
    assert json.loads(page["content"])["selections"][0]["value"] == text
    assert len(transported_contexts) == 1


def test_full_reader_stays_independent_of_selection_runtime(tmp_path, transported_contexts):
    value = {"stop": "Keep the complete original document.", "unknown": {"enabled": False}}
    _, raw, args = captured_reader(tmp_path, value)
    page = read_context_capture(args)
    assert page["ok"] and page["eof"] and page["content"].encode() == raw
    assert transported_contexts == []


@pytest.mark.skipif(os.name != "posix", reason="execute the emitted POSIX reader command")
@pytest.mark.parametrize("mode", ["explicit_cursor", "legacy_pinned_cursor", "session_lookup"])
def test_selection_runtime_outage_retries_the_original_capture(tmp_path, monkeypatch, capsys, mode):
    value = {"stop": "Keep the original requirement. 保留原约束🙂 " * 24, "other": 42}
    path, raw, capture = captured_reader(tmp_path, value)
    digest = capture.capture_sha256
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", "tcp")

    def read_args(command):
        words = shlex.split(command)
        return words[words.index("--format"):]

    def run(command):
        code = cli.main(read_args(command))
        return code, json.loads(capsys.readouterr().out)

    page_size, output_limit = 256, 12000
    first = context_capture_read_command(
        path, digest, select=["/stop"], page_bytes=page_size,
        max_page_output_bytes=output_limit,
    )
    pieces = []
    if mode == "session_lookup":
        context = tmp_path / "context"
        context.mkdir(mode=0o700)
        session_state = context / "session.json"
        session = {"session_id": "fixture-session", "cwd": str(tmp_path), "recovery": {
            "path": str(path), "sha256": digest, "goal_id": "fixture-goal", "agent_id": "fixture-agent",
        }}
        write_decision_capture(session_state, session)
        session_before = session_state.read_bytes()
        monkeypatch.setenv("CODEX_THREAD_ID", session["session_id"])
        selected = shlex.join(["loopx", "--format", "json", "quota", "context-read",
            "--codex-context-dir", str(context), "--goal-id", "fixture-goal", "--agent-id", "fixture-agent",
            "--select", "/stop", "--page-bytes", str(page_size), "--max-page-output-bytes", str(output_limit)])
    else:
        code, page = run(first)
        assert code == 0 and page["offset"] == 0 and not page["eof"]
        pieces.append(page["content"])
        selected = page["next_command"]
        if mode == "legacy_pinned_cursor":
            # Historical descriptors pin the digest without materialized paths.
            # Current descriptors can read their verified paths without the RPC.
            selection = context_selection_binding(["/stop"], list_fields=False, list_depth=None,
                sha256=page["selection_sha256"])
            reference = write_context_read_reference(path, digest, selection=selection)
            selected = context_capture_read_command(
                path, digest, offset=page["next_offset"], page_bytes=page_size,
                max_page_output_bytes=output_limit, reference_file=reference,
            )

    def unavailable_tempdir():
        raise FileNotFoundError("private-directory-name")

    with monkeypatch.context() as fault:
        fault.setattr(tempfile, "gettempdir", unavailable_tempdir)
        code, failure = run(selected)
    assert code == 1 and failure["ok"] is False
    assert failure["diagnostic_code"] == "runtime_request_failed"
    assert "temporary directory" in failure["reason"]
    assert "private-directory-name" not in json.dumps(failure)
    assert "content" not in failure
    retry = failure["recovery_command"]

    if mode == "session_lookup":
        assert session_state.read_bytes() == session_before
        other = tmp_path / "other.json"
        other_digest = write_decision_capture(other, {"stop": "Current session has advanced."})
        session["recovery"].update(path=str(other), sha256=other_digest)
        write_decision_capture(session_state, session, publish=os.replace)
        assert read_args(retry) == read_args(first)
    else:
        assert read_args(retry) == read_args(selected)

    while retry:
        code, page = run(retry)
        assert code == 0 and page["content"]
        assert page["offset"] == sum(len(piece.encode()) for piece in pieces)
        pieces.append(page["content"])
        retry = page.get("next_command")
    assert page["eof"]
    assert json.loads("".join(pieces))["selections"] == [{"pointer": "/stop", "value": value["stop"]}]
    assert path.read_bytes() == raw
