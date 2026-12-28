"""Exercise the provider-bound source of a resumed native Turn's counters."""

from contextlib import closing
import json
from queue import Queue
import sqlite3

import pytest

from loopx.control_plane.turn_driver.codex_resume_usage import (
    CodexAttemptUsage, CodexResumeUsageCapture, codex_app_thread_usage,
)


SESSION = "fixture-thread"
TURN = "fixture-native-turn"
PROMPT = "The original work packet.\nPreserve its validated result."


@pytest.mark.parametrize("gap", ["none", "cache", "first", "middle", "last", "model", "invalid", "overflow"])
def test_attempt_usage_requires_every_reply_from_one_model(gap):
    attempt = CodexAttemptUsage()
    assert attempt.measurement() is None
    for index, name in enumerate(("first", "middle", "third", "last")):
        observe = attempt.begin_reply()
        if name == gap:
            continue
        sample = {"model": "fixture", "input_tokens": 10 + index, "output_tokens": 1, "cache_tokens": 4}
        if index == 2:
            if gap == "cache":
                del sample["cache_tokens"]
            elif gap == "model":
                sample["model"] = "other"
            elif gap == "invalid":
                sample["cache_tokens"] = 13
            elif gap == "overflow":
                sample["input_tokens"] = 2**53 - 1
        observe(sample)
    expected = {"model": "fixture", "input_tokens": 46, "output_tokens": 4}
    if gap == "none":
        expected["cache_tokens"] = 16
    assert attempt.measurement() == (expected if gap in ("none", "cache") else None)


def _row(kind, payload):
    return {"type": kind, "payload": payload}


def _event(kind, **payload):
    return _row("event_msg", {"type": kind, **payload})


def _encoded(rows):
    return b"".join((json.dumps(row) + "\n").encode() for row in rows)


def _tokens(input_tokens, cached_input_tokens, output_tokens):
    return dict(input_tokens=input_tokens, cached_input_tokens=cached_input_tokens, output_tokens=output_tokens)


def _request(response, usage, turn, thread, *, turn_id=TURN):
    return _row("token_usage_record", {
        "session_id": SESSION, "thread_id": SESSION, "turn_id": turn_id, "root_turn_id": turn_id,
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
    "completed_alias", "early_completion", "foreign_completion", "failed_completion", "aborted",
])
def test_only_the_bound_appended_attempt_supplies_resumed_usage(tmp_path, indexed_rollout, changed):
    capture = CodexResumeUsageCapture.before_launch(tmp_path, SESSION)
    assert capture is not None
    rows = _attempt()
    terminal = {"input_tokens": 1650, "cache_tokens": 540, "output_tokens": 112}
    expected_prompt = PROMPT
    if changed == "completed_alias":
        rows[-1]["payload"]["type"] = "task_completed"
    elif changed == "early_completion":
        rows.insert(4, _event("task_completed", turn_id=TURN, root_turn_id=TURN))
    elif changed == "foreign_completion":
        rows[-1] = _event("task_completed", turn_id=TURN, root_turn_id="other")
    elif changed == "failed_completion":
        rows[-1] = _event("task_completed", turn_id=TURN, root_turn_id=TURN, error="failed")
    elif changed == "aborted":
        rows[-1]["payload"]["type"] = "turn_aborted"
    elif changed == "other_prompt":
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
                        if changed in (None, "completed_alias") else None)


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


@pytest.mark.parametrize("repeat", ["none", "between", "pending", "trailing", "missing_request"])
def test_app_thread_total_only_qualifies_the_acknowledged_turn(tmp_path, indexed_rollout, repeat):
    capture = CodexResumeUsageCapture.before_launch(tmp_path, SESSION, home=tmp_path)
    assert capture is not None
    rows = _attempt()
    first = _checkpoint((1560, 492, 106), (360, 192, 26))
    second = _checkpoint((1650, 540, 112), (90, 48, 6))
    rows.insert(4, first)
    rows.insert(-1, second)
    if repeat == "between":
        rows.insert(5, first)
    elif repeat == "pending":
        rows.insert(-2, first)
    elif repeat == "trailing":
        rows.insert(-1, second)
    elif repeat == "missing_request":
        rows[5:-2] = [first]
    with indexed_rollout.open("ab") as stream:
        stream.write(_encoded(rows))
    terminal = codex_app_thread_usage({"tokenUsage": {
        "last": {"inputTokens": 90, "cachedInputTokens": 48, "outputTokens": 6},
        "total": {"inputTokens": 1650, "cachedInputTokens": 540, "outputTokens": 112},
    }})
    assert terminal is not None
    assert capture.read_attempt(PROMPT, terminal, expected_turn_id="another-acknowledged-turn") is None
    expected = {"input_tokens": 450, "cache_tokens": 240, "output_tokens": 32, "model": "fixture-model"}
    observed = capture.read_attempt(PROMPT, terminal, expected_turn_id=TURN)
    assert observed == (expected if repeat in ("none", "between") else None)


@pytest.mark.parametrize("condition", ["first", "guard_rejected", "other_index_path", "history", "other_turn", "resume"])
def test_app_send_reconciles_lazily_created_first_rollout(
    tmp_path, indexed_rollout, monkeypatch, condition,
):
    from contextlib import contextmanager, nullcontext

    from loopx.chat import agent as chat_agent
    from loopx.extensions import process_runtime
    from tests.test_chat_agent import _FakeAppServerProcess, _stub_app_server_process

    indexed_rollout.unlink()
    with closing(sqlite3.connect(tmp_path / "state_7.sqlite")) as connection:
        connection.execute("DELETE FROM threads")
        connection.commit()
    process = _FakeAppServerProcess(thread_response={
        "thread": {"id": SESSION, "path": str(indexed_rollout)},
        "model": "fixture-model",
    })
    _stub_app_server_process(monkeypatch, process)
    session = chat_agent.CodexChatAgentSession.start(
        codex_bin="codex", work_dir=tmp_path, codex_home=tmp_path, goal_id="fixture",
        objective="Observe the first native Turn.", model="fixture-model",
        resume_thread_id=SESSION if condition == "resume" else None,
    )
    session.messages = Queue()
    native_frames = []

    def write_native_turn(_process, frame, **_kwargs):
        packet = json.loads(frame)
        native_frames.append(packet)
        assert packet["method"] == "turn/start" and not indexed_rollout.exists()
        [user_input] = packet["params"]["input"]
        assert user_input["type"] == "text" and PROMPT in user_input["text"]
        path = indexed_rollout.with_suffix(".other.jsonl") if condition == "other_index_path" else indexed_rollout
        opening = (1200, 300, 80) if condition == "history" else (0, 0, 0)
        counts = tuple(base + extra for base, extra in zip(opening, (450, 240, 32), strict=True))
        prefix = _attempt()[:3]
        prefix[-1]["payload"]["content"][0]["text"] = user_input["text"]
        rows = [
            _row("session_meta", {"id": SESSION}),
            *prefix,
            _request("first", (450, 240, 32), (450, 240, 32), counts),
            _checkpoint(counts, (450, 240, 32)),
            _event("task_complete", turn_id=TURN, root_turn_id=TURN),
        ]
        path.write_bytes(_encoded(rows))
        with closing(sqlite3.connect(tmp_path / "state_7.sqlite")) as connection:
            connection.execute("INSERT INTO threads VALUES (?, ?, 0)", (SESSION, str(path)))
            connection.commit()
        session.messages.put({"id": packet["id"], "result": {"turn": {"id": TURN}}})
        session.messages.put({"method": "thread/tokenUsage/updated", "params": {
            "threadId": SESSION, "turnId": "other-turn" if condition == "other_turn" else TURN,
            "tokenUsage": {"total": dict(zip(("inputTokens", "cachedInputTokens", "outputTokens"), counts, strict=True))},
        }})
        session.messages.put({"method": "item/completed", "params": {
            "threadId": SESSION, "turnId": TURN,
            "item": {"type": "agentMessage", "phase": "final_answer", "text": '{"answer":"done"}'},
        }})
        session.messages.put({"method": "turn/completed", "params": {
            "threadId": SESSION, "turn": {"id": TURN, "status": "completed"},
        }})

    @contextmanager
    def reject_before_write():
        raise ValueError("fixture launch rejected")
        yield

    observed = []
    monkeypatch.setattr(process_runtime, "write_process_stdin_before_deadline", write_native_turn)
    with closing(session):
        if condition == "guard_rejected":
            with pytest.raises(ValueError, match="fixture launch rejected"):
                session.send(PROMPT, on_usage_observed=observed.append, turn_start_guard=reject_before_write)
            assert not native_frames and not observed and not indexed_rollout.exists()
        session.send(PROMPT, on_usage_observed=observed.append, turn_start_guard=nullcontext)
    assert len(native_frames) == 1
    expected = {"input_tokens": 450, "cache_tokens": 240, "output_tokens": 32, "model": "fixture-model"}
    assert observed == ([expected] if condition in {"first", "guard_rejected"} else [])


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


@pytest.mark.parametrize("native_model", ["fixture-model", "other-model"])
def test_continued_role_usage_is_bound_to_the_selected_model(tmp_path, indexed_rollout, native_model):
    from loopx.control_plane.turn_driver.codex_roles import _continued_role_tokens

    capture = CodexResumeUsageCapture.before_launch(tmp_path, SESSION)
    assert capture is not None
    rows = _attempt()
    rows[1]["payload"]["model"] = native_model
    with indexed_rollout.open("ab") as stream:
        stream.write(_encoded(rows))

    actual = _continued_role_tokens(
        _tokens(1650, 540, 112),
        _tokens(1200, 300, 80),
        capture,
        model="fixture-model",
        message=PROMPT,
    )
    assert actual == (_tokens(1650, 540, 112) if native_model == "fixture-model" else None)


def test_wrong_header_and_archived_source_cannot_supply_an_opening(tmp_path, indexed_rollout):
    source = indexed_rollout.read_bytes()
    indexed_rollout.write_bytes(source.replace(SESSION.encode(), b"other-session"))
    assert CodexResumeUsageCapture.before_launch(tmp_path, SESSION) is None
    indexed_rollout.write_bytes(source)
    with closing(sqlite3.connect(tmp_path / "state_7.sqlite")) as connection:
        connection.execute("UPDATE threads SET archived=1 WHERE id=?", (SESSION,))
        connection.commit()
    assert CodexResumeUsageCapture.before_launch(tmp_path, SESSION) is None


def _token_count_event(total, last):
    return _event("token_count", info={
        "total_token_usage": _tokens(*total),
        "last_token_usage": _tokens(*last),
    })


def test_compaction_turn_and_subsequent_resumed_turns_preserve_billed_usage_and_reject_tampering(
    tmp_path, indexed_rollout,
):
    """Codex excludes compaction requests from event_msg token_count totals while including them in token_usage_record."""
    # Turn 1: triggers mid-turn compaction (compact_req = 250 in / 0 cache / 5 out excluded from token_count total).
    capture_compacting = CodexResumeUsageCapture.before_launch(tmp_path, SESSION)
    assert capture_compacting is not None

    turn1_rows = [
        _event("task_started", turn_id=TURN, root_turn_id=TURN),
        _row("turn_context", {"turn_id": TURN, "model": "fixture-model"}),
        _row("response_item", {"type": "message", "role": "user",
                               "content": [{"type": "input_text", "text": PROMPT}]}),
        _request("c1", (400, 300, 20), (400, 300, 20), (1600, 600, 100)),
        _token_count_event((1600, 600, 100), (400, 300, 20)),
        # Internal compaction LLM call advances token_usage_record, followed by compacted + zero-delta token_count.
        _request("c_compact", (250, 0, 5), (650, 300, 25), (1850, 600, 105)),
        _row("compacted", {"message": "", "replacement_history": []}),
        _row("turn_context", {"turn_id": TURN, "model": "fixture-model"}),
        _token_count_event((1600, 600, 100), (0, 0, 0)),
        # Post-compaction normal response advances both streams by (120, 80, 10).
        _request("c2", (120, 80, 10), (770, 380, 35), (1970, 680, 115)),
        _token_count_event((1720, 680, 110), (120, 80, 10)),
        _token_count_event((1720, 680, 110), (120, 80, 10)),  # duplicate notification tolerated
        _event("task_complete", turn_id=TURN, root_turn_id=TURN),
    ]
    with indexed_rollout.open("ab") as stream:
        stream.write(_encoded(turn1_rows))

    terminal_turn1 = {"input_tokens": 1720, "cache_tokens": 680, "output_tokens": 110, "model": "fixture-model"}
    observed_turn1 = capture_compacting.read_attempt(PROMPT, terminal_turn1)
    assert observed_turn1 == {
        "input_tokens": 770,
        "cache_tokens": 380,
        "output_tokens": 35,
        "model": "fixture-model",
    }
    # Spoofed terminal still fails closed even when compaction occurred.
    assert capture_compacting.read_attempt(PROMPT, {**terminal_turn1, "input_tokens": 1721}) is None

    # Turn 2: subsequent normal resumed turn in the same thread inherits the (250, 0, 5) compaction offset.
    capture_next = CodexResumeUsageCapture.before_launch(tmp_path, SESSION)
    assert capture_next is not None
    next_turn_id = "fixture-post-compaction-turn"
    next_prompt = "Continue optimization after compaction."
    turn2_rows = [
        _event("task_started", turn_id=next_turn_id, root_turn_id=next_turn_id),
        _row("turn_context", {"turn_id": next_turn_id, "model": "fixture-model"}),
        _row("response_item", {"type": "message", "role": "user",
                               "content": [{"type": "input_text", "text": next_prompt}]}),
        _request("n1", (300, 260, 15), (300, 260, 15), (2270, 940, 130), turn_id=next_turn_id),
        _token_count_event((2020, 940, 125), (300, 260, 15)),
        _request("n2", (200, 180, 12), (500, 440, 27), (2470, 1120, 142), turn_id=next_turn_id),
        _token_count_event((2220, 1120, 137), (200, 180, 12)),
        _event("task_complete", turn_id=next_turn_id, root_turn_id=next_turn_id),
    ]
    with indexed_rollout.open("ab") as stream:
        stream.write(_encoded(turn2_rows))

    terminal_turn2 = {"input_tokens": 2220, "cache_tokens": 1120, "output_tokens": 137, "model": "fixture-model"}
    observed_turn2 = capture_next.read_attempt(next_prompt, terminal_turn2)
    assert observed_turn2 == {
        "input_tokens": 500,
        "cache_tokens": 440,
        "output_tokens": 27,
        "model": "fixture-model",
    }

    # Turn 3 (negative): an unexplained gap growth without a compacted record must still be rejected.
    capture_unexplained = CodexResumeUsageCapture.before_launch(tmp_path, SESSION)
    assert capture_unexplained is not None
    bad_turn_id = "fixture-unexplained-gap-turn"
    bad_rows = [
        _event("task_started", turn_id=bad_turn_id, root_turn_id=bad_turn_id),
        _row("turn_context", {"turn_id": bad_turn_id, "model": "fixture-model"}),
        _row("response_item", {"type": "message", "role": "user",
                               "content": [{"type": "input_text", "text": next_prompt}]}),
        _request("b1", (100, 50, 8), (100, 50, 8), (2570, 1170, 150), turn_id=bad_turn_id),
        _request("b_unexplained", (50, 0, 2), (150, 50, 10), (2620, 1170, 152), turn_id=bad_turn_id),
        _token_count_event((2320, 1170, 145), (100, 50, 8)),
        _event("task_complete", turn_id=bad_turn_id, root_turn_id=bad_turn_id),
    ]
    with indexed_rollout.open("ab") as stream:
        stream.write(_encoded(bad_rows))
    assert capture_unexplained.read_attempt(
        next_prompt, {"input_tokens": 2320, "cache_tokens": 1170, "output_tokens": 145, "model": "fixture-model"}
    ) is None


@pytest.mark.parametrize("tamper", [
    None,
    "embedded_full_record_consistent",
    "missing_last_ordinary_request",
    "missing_first_ordinary_request",
    "missing_compaction_request",
    "mismatched_compaction_response_id",
    "embedded_latest_record_wrong_response_id",
    "embedded_latest_record_wrong_session_id",
    "embedded_latest_record_wrong_turn_id",
    "embedded_latest_record_wrong_root_turn_id",
    "embedded_latest_record_wrong_turn_usage",
    "embedded_latest_record_wrong_thread_usage",
])
def test_compaction_surplus_cannot_mask_missing_ordinary_or_compaction_request(
    tmp_path, indexed_rollout, tamper,
):
    """A large compaction request must never mask a missing request or conflicting embedded compaction snapshot."""
    capture = CodexResumeUsageCapture.before_launch(tmp_path, SESSION)
    assert capture is not None

    r1 = _request("m1", (600, 300, 35), (600, 300, 35), (1800, 600, 115))
    tc1 = _token_count_event((1800, 600, 115), (600, 300, 35))
    # Compaction request (500, 200, 30) is strictly larger than last ordinary request (120, 80, 10).
    r_comp = _request("m_compact", (500, 200, 30), (1100, 500, 65), (2300, 800, 145))
    comp_payload = {
        "compaction_response_id": "m_wrong" if tamper == "mismatched_compaction_response_id" else "m_compact",
        "message": "",
        "replacement_history": [],
    }
    if tamper and tamper.startswith("embedded_"):
        embedded = dict(r_comp["payload"])
        if tamper == "embedded_latest_record_wrong_response_id":
            embedded["response_id"] = "m_other"
        elif tamper == "embedded_latest_record_wrong_session_id":
            embedded["session_id"] = "other-session"
        elif tamper == "embedded_latest_record_wrong_turn_id":
            embedded["turn_id"] = "other-turn"
        elif tamper == "embedded_latest_record_wrong_root_turn_id":
            embedded["root_turn_id"] = "other-root-turn"
        elif tamper == "embedded_latest_record_wrong_turn_usage":
            embedded["turn_token_usage"] = _tokens(1101, 500, 65)
        elif tamper == "embedded_latest_record_wrong_thread_usage":
            embedded["thread_token_usage"] = _tokens(2301, 800, 145)
        comp_payload["latest_token_usage_record"] = embedded
    comp = _row("compacted", comp_payload)
    tc_comp = _token_count_event((1800, 600, 115), (0, 0, 0))
    r2 = _request("m2", (120, 80, 10), (1220, 580, 75), (2420, 880, 155))
    tc2 = _token_count_event((1920, 680, 125), (120, 80, 10))

    body_rows = [r1, tc1, r_comp, comp, tc_comp, r2, tc2]
    if tamper == "missing_last_ordinary_request":
        # Remove only r2 while keeping tc2, terminal (1920, 680, 125), compacted, and task_complete.
        body_rows = [r1, tc1, r_comp, comp, tc_comp, tc2]
    elif tamper == "missing_first_ordinary_request":
        r_comp_shifted = _request("m_compact", (500, 200, 30), (500, 200, 30), (2300, 800, 145))
        r2_shifted = _request("m2", (120, 80, 10), (620, 280, 40), (2420, 880, 155))
        body_rows = [tc1, r_comp_shifted, comp, tc_comp, r2_shifted, tc2]
    elif tamper == "missing_compaction_request":
        r2_no_comp = _request("m2", (120, 80, 10), (720, 380, 45), (1920, 680, 125))
        body_rows = [r1, tc1, comp, tc_comp, r2_no_comp, tc2]

    rows = [
        _event("task_started", turn_id=TURN, root_turn_id=TURN),
        _row("turn_context", {"turn_id": TURN, "model": "fixture-model"}),
        _row("response_item", {"type": "message", "role": "user",
                               "content": [{"type": "input_text", "text": PROMPT}]}),
        *body_rows,
        _event("task_complete", turn_id=TURN, root_turn_id=TURN),
    ]
    with indexed_rollout.open("ab") as stream:
        stream.write(_encoded(rows))

    terminal = {"input_tokens": 1920, "cache_tokens": 680, "output_tokens": 125, "model": "fixture-model"}
    observed = capture.read_attempt(PROMPT, terminal)
    assert capture.read_attempt(PROMPT, terminal, expected_turn_id=TURN) == observed
    if tamper in (None, "embedded_full_record_consistent"):
        assert observed == {
            "input_tokens": 1220,
            "cache_tokens": 580,
            "output_tokens": 75,
            "model": "fixture-model",
        }
    else:
        assert observed is None
