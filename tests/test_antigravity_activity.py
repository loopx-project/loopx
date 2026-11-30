"""Native observations become bounded owner activity, never a transcript."""
import json

import pytest

from loopx.capabilities.native_chat.antigravity_activity import AntigravityActivity


def test_repeated_native_observations_do_not_invent_tool_completion_or_publish_reasoning(tmp_path):
    activity = AntigravityActivity(tmp_path)
    planner = {"type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE", "status": "CORTEX_STEP_STATUS_GENERATING",
               "plannerResponse": {
                   "thinking": f"I'm thinking through how to approach this.\n\n\nChecking {tmp_path}/source.txt",
                   "rawThinking": "hidden thought content",
                   "toolCalls": [{"name": "read_file", "arguments": {"secret": "private arguments"}}],
               }}
    events = activity.observe(1, planner)
    assert [(row["method"], row["step"]["kind"]) for row in events] == [
        ("item/started", "reasoning"), ("item/started", "tool")]
    assert events[0]["step"]["reasoning_summary"] is True
    assert events[0]["step"]["detail"] == "Checking source.txt"
    assert activity.observe(1, planner) == []
    planner["plannerResponse"]["thinking"] = (
        f"I'm thinking through how to approach this.\n\n\nChecking {tmp_path}/source.txt and verifying state."
    )
    delta_events = activity.observe(1, planner)
    assert [(row["method"], row["step"]["detail"]) for row in delta_events] == [
        ("item/reasoning/summaryTextDelta", "Checking source.txt and verifying state.")
    ]
    planner["status"] = "CORTEX_STEP_STATUS_DONE"
    done_events = activity.observe(1, planner)
    assert [(row["method"], row["step"]["kind"]) for row in done_events] == [("item/completed", "reasoning")]
    assert activity.observe(1, planner) == []
    assert events[-1]["step"]["title"] == "read_file"
    serialized = json.dumps(events + delta_events + done_events)
    assert "hidden thought" not in serialized and "private arguments" not in serialized
    assert str(tmp_path) not in serialized
    assert not any(row["step"]["kind"] == "tool" and row["method"] == "item/completed" for row in events + done_events)


def test_thinking_summary_drops_a_boilerplate_only_preamble(tmp_path):
    activity = AntigravityActivity(tmp_path)
    planner = {
        "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
        "status": "CORTEX_STEP_STATUS_GENERATING",
        "plannerResponse": {"thinking": "I'm thinking through how to approach this."},
    }
    events = activity.observe(4, planner)
    assert [(row["method"], row["step"]["kind"]) for row in events] == [("item/started", "reasoning")]
    assert events[0]["step"].get("reasoning_summary") is None
    assert events[0]["step"]["title"] == ""


@pytest.mark.parametrize(
    ("status", "terminal_body"),
    [
        pytest.param("CANCELED", None, id="canceled-omitted"),
        pytest.param("CANCELED", {}, id="canceled-empty"),
        pytest.param("CANCELED", "malformed", id="canceled-malformed"),
        pytest.param("CANCELED", {"thinking": "Late canceled summary."}, id="canceled-with-summary"),
        pytest.param("DONE", None, id="done-omitted"),
        pytest.param("DONE", {"thinking": ""}, id="done-empty-summary"),
        pytest.param("DONE", {"response": "Synthetic answer."}, id="done-answer-only"),
        pytest.param("DONE", {"thinking": "I'm thinking through how to approach this."}, id="done-boilerplate"),
        pytest.param("DONE", {"thinking": []}, id="done-malformed-summary"),
        pytest.param("ERROR", None, id="error-omitted"),
        pytest.param("ERROR", {}, id="error-empty"),
        pytest.param("ERROR", {"thinking": "Late failed summary."}, id="error-with-summary"),
    ],
)
def test_terminal_planner_preserves_last_observed_reasoning(tmp_path, status, terminal_body):
    activity = AntigravityActivity(tmp_path)
    observed = {
        "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
        "status": "CORTEX_STEP_STATUS_GENERATING",
        "plannerResponse": {"thinking": f"Reading {tmp_path}/source.txt"},
    }
    observed_update = {**observed, "plannerResponse": {"thinking": f"Checking {tmp_path}/source.txt"}}
    ended = {**observed, "status": f"CORTEX_STEP_STATUS_{status}", "plannerResponse": terminal_body}

    assert activity.observe(9, ended) == []
    assert activity.observe(9, observed) == []

    started, = activity.observe(1, observed)
    updated, = activity.observe(1, observed_update)
    terminal, = activity.observe(1, ended)
    assert started["method"] == "item/started"
    assert updated["method"] == "item/reasoning/summaryTextDelta"
    assert terminal["method"] == "item/completed"
    assert terminal["step"]["id"] == started["step"]["id"]
    assert terminal["step"]["state"] == ("failed" if status == "ERROR" else "completed")
    assert terminal["step"]["reasoning_summary"] is True
    assert terminal["step"]["detail"] == "Checking source.txt"
    assert str(tmp_path) not in json.dumps(terminal)
    assert activity.observe(1, ended) == []
    assert activity.observe(1, observed) == []


def test_command_redaction_failure_and_output_observation_use_shared_contract(tmp_path):
    activity = AntigravityActivity(tmp_path)
    native = {"type": "CORTEX_STEP_TYPE_RUN_COMMAND", "status": "CORTEX_STEP_STATUS_GENERATING",
              "runCommand": {"commandLine": f"cat {tmp_path}/source.txt --token secret-value /private/other.txt",
                             "combinedOutput": "private command output"}}
    rows = activity.observe(2, native)
    assert len(rows) == 1
    assert "source.txt" in rows[0]["step"]["title"]
    assert "secret-value" not in json.dumps(rows) and "private command output" not in json.dumps(rows)
    assert str(tmp_path) not in json.dumps(rows) and "/private/other.txt" not in json.dumps(rows)
    assert activity.observe(2, native) == []
    native["status"] = "CORTEX_STEP_STATUS_DONE"
    native["runCommand"]["exitCode"] = 3
    final = activity.observe(2, native)
    assert len(final) == 1 and final[0]["step"]["state"] == "failed"
    assert final[0]["step"]["exit_code"] == 3
    assert activity.observe(2, native) == []


@pytest.mark.parametrize("terminal_status", ["CANCELED", "ERROR", "CLEARED"])
@pytest.mark.parametrize("already_observed", [False, True])
def test_terminal_planner_does_not_start_or_reassign_tool_activity(tmp_path, terminal_status, already_observed):
    activity = AntigravityActivity(tmp_path)
    call = {"id": "synthetic-id", "name": "synthetic_tool"}
    planner = {
        "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
        "status": "CORTEX_STEP_STATUS_GENERATING",
        "plannerResponse": {"toolCalls": [call]},
    }
    if already_observed:
        started, = activity.observe(1, planner)

    terminal = {
        **planner,
        "status": f"CORTEX_STEP_STATUS_{terminal_status}",
        "plannerResponse": {"toolCalls": [{**call, "name": "late_synthetic_name"}]},
    }
    assert activity.observe(1, terminal) == []
    if not already_observed:
        started, = activity.observe(2, planner)

    completed, = activity.observe(3, {
        "type": "CORTEX_STEP_TYPE_CODE_ACTION",
        "status": "CORTEX_STEP_STATUS_DONE",
        "metadata": {"toolCall": {"id": call["id"]}},
        "codeAction": {},
    })
    assert started["method"] == "item/started"
    assert completed["method"] == "item/completed"
    assert completed["step"]["id"] == started["step"]["id"]
    assert completed["step"]["title"] == "synthetic_tool"
    assert completed["step"]["state"] == "completed"


@pytest.mark.parametrize("mode", ["reorder", "prefix", "anonymous-prefix", "renamed", "duplicate"])
def test_active_tool_declarations_keep_first_observed_rows(tmp_path, mode):
    activity = AntigravityActivity(tmp_path)
    first = {"id": "synthetic-first", "name": "synthetic_first"}
    second = {"id": "synthetic-second", "name": "synthetic_second"}
    planner = {"type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE", "status": "CORTEX_STEP_STATUS_GENERATING",
               "plannerResponse": {"toolCalls": [first, second]}}
    initial = activity.observe(1, planner)
    initial_ids = [event["step"]["id"] for event in initial]
    assert len(initial_ids) == 2

    new_tool = {"id": "synthetic-new", "name": "synthetic_new"}
    renamed = {**first, "name": "synthetic_renamed"}
    changed = {
        "reorder": [second, first],
        "prefix": [new_tool, first, second],
        "anonymous-prefix": [{"name": "legacy_tool"}, first, second],
        "renamed": [renamed, second],
        "duplicate": [first, first, second],
    }[mode]
    planner["plannerResponse"]["toolCalls"] = changed
    delta = activity.observe(1, planner)
    expected_titles = {"prefix": ["synthetic_new"], "anonymous-prefix": ["legacy_tool"],
                       "renamed": ["synthetic_renamed"]}
    assert [row["step"]["title"] for row in delta] == expected_titles.get(mode, [])
    assert all(row["step"]["id"] not in initial_ids for row in delta)
    assert activity.observe(1, planner) == []

    for index, call in enumerate([first, second], start=2):
        result = activity.observe(index, {
            "type": "CORTEX_STEP_TYPE_CODE_ACTION",
            "status": "CORTEX_STEP_STATUS_DONE",
            "metadata": {"toolCall": {"id": call["id"]}},
            "codeAction": {},
        })
        if index == 2 and mode in {"renamed", "duplicate"}:
            assert [row["method"] for row in result] == ["item/started", "item/completed"]
            assert result[-1]["step"]["id"] not in initial_ids
        else:
            assert [row["method"] for row in result] == ["item/completed"]
            assert result[0]["step"]["id"] == initial_ids[index - 2]
        assert result[-1]["step"]["state"] == "completed"


@pytest.mark.parametrize("mode", ["running", "completed", "two-actions", "conflicting-declarations", "changed-id"])
def test_late_tool_declaration_preserves_observed_action_row(tmp_path, mode):
    activity = AntigravityActivity(tmp_path)
    call = {"id": "synthetic-id", "name": "synthetic_tool"}
    action = {
        "type": "CORTEX_STEP_TYPE_CODE_ACTION",
        "status": "CORTEX_STEP_STATUS_DONE" if mode == "completed" else "CORTEX_STEP_STATUS_RUNNING",
        "metadata": {"toolCall": {"id": call["id"]}},
        "codeAction": {},
    }
    first = activity.observe(2, action)
    row_id = first[0]["step"]["id"]
    assert first[0]["method"] == "item/started"
    if mode == "two-actions":
        other, = activity.observe(3, action)
        assert other["step"]["id"] != row_id
    if mode == "changed-id":
        conflicting_action = {**action, "metadata": {"toolCall": {"id": "different-synthetic-id"}}}
        assert activity.observe(2, conflicting_action) == []

    calls = [call]
    if mode == "conflicting-declarations":
        calls.append({**call, "name": "other_synthetic_name"})
    planner = {
        "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
        "status": "CORTEX_STEP_STATUS_DONE",
        "plannerResponse": {"toolCalls": calls},
    }
    declared = activity.observe(1, planner)
    expected_titles = {"two-actions": ["synthetic_tool"], "changed-id": ["synthetic_tool"],
                       "conflicting-declarations": ["synthetic_tool", "other_synthetic_name"]}
    assert [row["step"]["title"] for row in declared] == expected_titles.get(mode, [])

    done = {**action, "status": "CORTEX_STEP_STATUS_DONE"}
    if mode == "completed":
        assert activity.observe(2, done) == []
    else:
        completed, = activity.observe(2, done)
        assert completed["method"] == "item/completed"
        assert completed["step"]["id"] == row_id
    if mode == "two-actions":
        other_done, = activity.observe(3, done)
        assert other_done["method"] == "item/completed"
        assert other_done["step"]["id"] == other["step"]["id"]


@pytest.mark.parametrize(
    "case",
    ["linked", "omitted-body", "unseen", "pending-linked", "competing-index", "already-completed"],
)
def test_canceled_code_action_finishes_only_its_observed_row(tmp_path, case):
    activity = AntigravityActivity(tmp_path)
    call_id = "synthetic-id"
    linked = case in {"linked", "pending-linked", "competing-index", "already-completed"}
    metadata = {"toolCall": {"id": call_id}} if linked else {}
    if linked:
        planned, = activity.observe(1, {
            "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
            "status": "CORTEX_STEP_STATUS_DONE",
            "plannerResponse": {"toolCalls": [{"id": call_id, "name": "synthetic_tool"}]},
        })
        existing_id = planned["step"]["id"]

    active = {
        "type": "CORTEX_STEP_TYPE_CODE_ACTION",
        "status": "CORTEX_STEP_STATUS_RUNNING",
        "metadata": metadata,
        "codeAction": {},
    }
    if case == "already-completed":
        activity.observe(2, {**active, "status": "CORTEX_STEP_STATUS_DONE"})
    elif case not in {"unseen", "pending-linked"}:
        for event in activity.observe(2, active):
            existing_id = event["step"]["id"]

    canceled = {**active, "status": "CORTEX_STEP_STATUS_CANCELED"}
    if case == "omitted-body":
        canceled.pop("codeAction")
    action_index = 3 if case == "competing-index" else 2
    result = activity.observe(action_index, canceled)

    if case in {"unseen", "competing-index", "already-completed"}:
        assert result == []
    else:
        ended, = result
        assert ended["method"] == "item/completed"
        assert ended["step"]["id"] == existing_id
        assert ended["step"]["state"] == "completed"
    assert activity.observe(action_index, canceled) == []
    assert activity.observe(action_index, active) == []
    if case == "competing-index":
        ended, = activity.observe(2, {**active, "status": "CORTEX_STEP_STATUS_DONE"})
        assert ended["step"]["id"] == existing_id


@pytest.mark.parametrize("kind", ["RUN_COMMAND", "VIEW_FILE"])
@pytest.mark.parametrize("case", ["old-row-missing-body", "old-row-changed-body", "unseen-canceled"])
def test_canceled_native_io_preserves_only_the_observed_redacted_row(tmp_path, kind, case):
    activity = AntigravityActivity(tmp_path)
    if kind == "RUN_COMMAND":
        body = {"runCommand": {"commandLine": f"synthetic-tool {tmp_path}/report.txt --token private-token"}}
        changed = {"runCommand": {"commandLine": "synthetic-disallowed-title", "combinedOutput": "late-private-output"}}
        verb = "run"
    else:
        body = {"viewFile": {"absolutePathUri": (tmp_path / "report.txt").as_uri()}}
        changed = {"viewFile": {"absolutePathUri": (tmp_path / "late-private-path.txt").as_uri(),
                                "content": "late-private-output"}}
        verb = "read"

    base = {"type": f"CORTEX_STEP_TYPE_{kind}"}
    active = {**base, "status": "CORTEX_STEP_STATUS_RUNNING", **body}
    if case != "unseen-canceled":
        started, = activity.observe(1, active)
        assert started["method"] == "item/started"

    terminal_body = {} if case == "old-row-missing-body" else changed
    canceled = {**base, "status": "CORTEX_STEP_STATUS_CANCELED", **terminal_body}
    events = activity.observe(1, canceled)
    if case == "unseen-canceled":
        assert events == []
    else:
        ended, = events
        assert ended["method"] == "item/completed"
        step = ended["step"]
        assert step["state"] == "completed"
        assert step["id"] == started["step"]["id"]
        assert step["title"] == started["step"]["title"]
        assert step["verb"] == verb
        assert step["duration_ms"] >= 0
        assert "report.txt" in step["title"]
        serialized = json.dumps(ended)
        assert str(tmp_path) not in serialized and "private-token" not in serialized
        assert "late-private" not in serialized and "synthetic-disallowed-title" not in serialized

    assert activity.observe(1, canceled) == []
    assert activity.observe(1, active) == []
    assert activity.observe(1, {**active, "status": "CORTEX_STEP_STATUS_DONE"}) == []


def test_observed_native_file_view_redacts_uri_and_never_emits_contents(tmp_path):
    activity = AntigravityActivity(tmp_path)
    native = {"type": "CORTEX_STEP_TYPE_VIEW_FILE", "status": "CORTEX_STEP_STATUS_DONE",
              "viewFile": {"absolutePathUri": (tmp_path / "file name.txt").as_uri(), "content": "private file body"}}
    rows = activity.observe(3, native)
    assert [row["step"]["state"] for row in rows] == ["running", "completed"]
    assert all(row["step"]["verb"] == "read" and row["step"]["title"] == "file name.txt" for row in rows)
    assert str(tmp_path) not in json.dumps(rows) and "private file body" not in json.dumps(rows)
    assert activity.observe(3, native) == []
