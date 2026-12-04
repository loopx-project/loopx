"""Exercise the provider-bound source of a resumed native Turn's counters."""

from contextlib import closing
import json
import sqlite3

import pytest

from loopx.control_plane.turn_driver.codex_resume_usage import (
    CodexResumeUsageCapture, codex_app_thread_usage, read_fresh_codex_usage,
)


SESSION = "fixture-thread"
TURN = "fixture-native-turn"
PROMPT = "The original work packet.\nPreserve its validated result."


def _row(kind, payload):
    return {"type": kind, "payload": payload}


def _event(kind, **payload):
    return _row("event_msg", {"type": kind, **payload})


def _encoded(rows):
    return b"".join((json.dumps(row) + "\n").encode() for row in rows)


def _tokens(input_tokens, cached_input_tokens, output_tokens):
    return dict(input_tokens=input_tokens, cached_input_tokens=cached_input_tokens, output_tokens=output_tokens)


def _request(response, usage, turn, thread):
    return _row("token_usage_record", {
        "session_id": SESSION, "thread_id": SESSION, "turn_id": TURN, "root_turn_id": TURN,
        "response_id": response, "usage": _tokens(*usage), "turn_token_usage": _tokens(*turn),
        "thread_token_usage": _tokens(*thread),
    })


def _checkpoint(total, last):
    return _event("token_count", info={
        "total_token_usage": _tokens(*total), "last_token_usage": _tokens(*last),
    })


def _attempt():
    second = _request("r2", (90, 48, 6), (450, 240, 32), (1650, 540, 112))
    return [
        _event("task_started", turn_id=TURN, root_turn_id=TURN),
        _row("turn_context", {"turn_id": TURN, "model": "fixture-model"}),
        _row("response_item", {"type": "message", "role": "user",
                              "content": [{"type": "input_text", "text": PROMPT}]}),
        _request("r1", (360, 192, 26), (360, 192, 26), (1560, 492, 106)),
        second,
        second,
        _event("task_complete", turn_id=TURN, root_turn_id=TURN),
    ]


@pytest.fixture
def indexed_rollout(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    path = sessions / "recorded-history.jsonl"
    path.write_bytes(_encoded([
        _row("session_meta", {"id": SESSION}),
        _event("task_complete", turn_id="prior", root_turn_id="prior"),
    ]))
    with closing(sqlite3.connect(tmp_path / "state_7.sqlite")) as connection:
        connection.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, archived INTEGER)")
        connection.execute("INSERT INTO threads VALUES (?, ?, 0)", (SESSION, str(path)))
        connection.commit()
    return path


@pytest.mark.parametrize("changed", [
    None, "other_prompt", "extra_turn", "missing_response", "foreign_request",
    "conflicting_duplicate", "wrong_model", "partial_record", "replaced_file", "rewritten_prefix",
    "different_terminal", "old_turn_counter",
])
def test_only_the_bound_appended_attempt_supplies_resumed_usage(tmp_path, indexed_rollout, changed):
    capture = CodexResumeUsageCapture.before_launch(tmp_path, SESSION)
    assert capture is not None
    rows = _attempt()
    terminal = {"input_tokens": 1650, "cache_tokens": 540, "output_tokens": 112}
    expected_prompt = PROMPT
    if changed == "other_prompt":
        expected_prompt = "A different admitted work packet."
    elif changed == "extra_turn":
        rows.extend([_event("task_started", turn_id="later", root_turn_id="later"),
                     _event("turn_aborted", turn_id="later", root_turn_id="later")])
    elif changed == "missing_response":
        del rows[3]
    elif changed == "foreign_request":
        rows[3]["payload"]["thread_id"] = "different-thread"
    elif changed == "conflicting_duplicate":
        rows[5] = _request("r2", (80, 48, 6), (450, 240, 32), (1650, 540, 112))
    elif changed == "wrong_model":
        rows[1]["payload"]["model"] = "another-model"
    elif changed == "replaced_file":
        replacement = indexed_rollout.with_suffix(".next")
        replacement.write_bytes(indexed_rollout.read_bytes())
        replacement.replace(indexed_rollout)
    elif changed == "rewritten_prefix":
        indexed_rollout.write_bytes(indexed_rollout.read_bytes().replace(b"prior", b"other"))
    elif changed == "different_terminal":
        terminal["input_tokens"] += 7
    elif changed == "old_turn_counter":
        rows[3]["payload"]["turn_token_usage"] = rows[3]["payload"]["thread_token_usage"]
    records = _encoded(rows)
    with indexed_rollout.open("ab") as stream:
        stream.write(records[:-1] if changed == "partial_record" else records)
    observed = capture.read_attempt(expected_prompt, terminal, model="fixture-model")
    assert observed == ({"input_tokens": 450, "cache_tokens": 240, "output_tokens": 32, "model": "fixture-model"}
                        if changed is None else None)


@pytest.mark.parametrize("ambiguous", [False, True])
def test_default_model_on_resume_requires_one_consistent_turn_context(tmp_path, indexed_rollout, ambiguous):
    capture = CodexResumeUsageCapture.before_launch(tmp_path, SESSION)
    assert capture is not None
    rows = _attempt()
    if ambiguous:
        rows.insert(2, _row("turn_context", {"turn_id": TURN, "model": "unrelated-model"}))
    with indexed_rollout.open("ab") as stream:
        stream.write(_encoded(rows))
    usage = capture.read_attempt(PROMPT, {"input_tokens": 1650, "cache_tokens": 540, "output_tokens": 112})
    expected = {"input_tokens": 450, "cache_tokens": 240, "output_tokens": 32, "model": "fixture-model"}
    assert usage == (None if ambiguous else expected)


def test_app_thread_total_only_qualifies_the_acknowledged_turn(tmp_path, indexed_rollout):
    capture = CodexResumeUsageCapture.before_launch(tmp_path, SESSION, home=tmp_path)
    assert capture is not None
    rows = _attempt()
    rows.insert(4, _checkpoint((1560, 492, 106), (360, 192, 26)))
    rows.insert(-1, _checkpoint((1650, 540, 112), (90, 48, 6)))
    with indexed_rollout.open("ab") as stream:
        stream.write(_encoded(rows))
    terminal = codex_app_thread_usage({"tokenUsage": {
        "last": {"inputTokens": 90, "cachedInputTokens": 48, "outputTokens": 6},
        "total": {"inputTokens": 1650, "cachedInputTokens": 540, "outputTokens": 112},
    }})
    assert terminal is not None
    assert capture.read_attempt(PROMPT, terminal, expected_turn_id="another-acknowledged-turn") is None
    assert capture.read_attempt(PROMPT, terminal, expected_turn_id=TURN) == {
        "input_tokens": 450, "cache_tokens": 240, "output_tokens": 32, "model": "fixture-model",
    }


@pytest.mark.parametrize("missing_first", [True, False], ids=["missing-first", "missing-last"])
def test_app_rejects_usage_when_a_completed_request_has_no_counter_record(tmp_path, indexed_rollout, missing_first):
    capture = CodexResumeUsageCapture.before_launch(tmp_path, SESSION, home=tmp_path)
    assert capture is not None
    original = _attempt()
    if missing_first:
        rows = [
            _checkpoint((1200, 300, 80), (10, 2, 1)),
            _request("r2", (90, 48, 6), (90, 48, 6), (1290, 348, 86)),
            _checkpoint((1290, 348, 86), (90, 48, 6)),
        ]
        terminal = {"input_tokens": 1290, "cache_tokens": 348, "output_tokens": 86}
    else:
        checkpoint = _checkpoint((1560, 492, 106), (360, 192, 26))
        rows = [original[3], checkpoint, checkpoint]
        terminal = {"input_tokens": 1560, "cache_tokens": 492, "output_tokens": 106}
    with indexed_rollout.open("ab") as stream:
        stream.write(_encoded([*original[:3], *rows, original[-1]]))
    assert capture.read_attempt(PROMPT, terminal, expected_turn_id=TURN) is None


@pytest.mark.parametrize("changed", [None, "foreign_workspace", "foreign_source", "other_prompt", "old_thread_total"])
def test_default_model_on_fresh_turn_requires_the_exact_indexed_exec(tmp_path, indexed_rollout, changed):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    cwd = tmp_path if changed == "foreign_workspace" else workspace
    source = "app_server" if changed == "foreign_source" else "exec"
    rows = _attempt()
    if changed != "old_thread_total":
        for row in rows:
            if row["type"] == "token_usage_record":
                request = row["payload"]
                request["thread_token_usage"] = request["turn_token_usage"]
    indexed_rollout.write_bytes(_encoded([_row("session_meta", {"id": SESSION, "cwd": str(cwd), "source": source}), *rows]))
    prompt = "An unrelated prompt" if changed == "other_prompt" else PROMPT
    terminal = ({"input_tokens": 1650, "cache_tokens": 540, "output_tokens": 112} if changed == "old_thread_total"
                else {"input_tokens": 450, "cache_tokens": 240, "output_tokens": 32})
    usage = read_fresh_codex_usage(workspace, SESSION, prompt, terminal)
    expected = {"input_tokens": 450, "cache_tokens": 240, "output_tokens": 32, "model": "fixture-model"}
    assert usage == (expected if changed is None else None)


def test_wrong_header_and_archived_source_cannot_supply_an_opening(tmp_path, indexed_rollout):
    source = indexed_rollout.read_bytes()
    indexed_rollout.write_bytes(source.replace(SESSION.encode(), b"other-session"))
    assert CodexResumeUsageCapture.before_launch(tmp_path, SESSION) is None
    indexed_rollout.write_bytes(source)
    with closing(sqlite3.connect(tmp_path / "state_7.sqlite")) as connection:
        connection.execute("UPDATE threads SET archived=1 WHERE id=?", (SESSION,))
        connection.commit()
    assert CodexResumeUsageCapture.before_launch(tmp_path, SESSION) is None
