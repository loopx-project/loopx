import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

import loopx.chat.store as chat_store
from loopx.chat.store import CHAT_SESSION_SCHEMA_VERSION, ChatSessionStore
from loopx.capabilities.manager_context.chat_history import page_chat_messages


def test_agent_model_value_keeps_provider_protocol_characters() -> None:
    assert chat_store.normalize_agent_model_id("vendor/model-fast") == "vendor/model-fast"
    assert chat_store.normalize_agent_model_id("vendor/model  fast") == "vendor/model  fast"


@pytest.mark.parametrize("value", ["", "model\nnext", "x" * 161])
def test_agent_model_value_rejects_empty_controls_and_unbounded_values(value: str) -> None:
    with pytest.raises(ValueError, match="agent_model_id"):
        chat_store.normalize_agent_model_id(value)


def test_session_id_cannot_escape_sessions_directory(tmp_path: Path) -> None:
    store = ChatSessionStore(tmp_path)
    (store.root / "session.json").write_text(
        json.dumps(
            {
                "schema_version": CHAT_SESSION_SCHEMA_VERSION,
                "session_id": "outside-sessions",
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="session_id"):
        store.load_session("..")


def _dedup_store(tmp_path: Path) -> tuple[ChatSessionStore, str]:
    store = ChatSessionStore(tmp_path)
    session_id = str(
        store.create_session(
            goal_id="goal-one",
            agent_id="codex",
            executor_endpoint_id="codex",
            adapter_kind="codex_app_server",
            upstream_thread_id="thread-one",
            upstream_mode="chat",
        )["session_id"]
    )
    return store, session_id


def test_queue_admission_reuses_terminal_observation_but_reads_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.capabilities.native_chat.file_discovery import file_change_fingerprint

    store, sid = _dedup_store(tmp_path)
    request = {"client_turn_id": "original-input", "message": "Original request"}
    turn, _ = store.create_queued_turn(sid, **request)
    tid = turn["turn_id"]
    store.update_turn(sid, tid, status="completed", response={"message": "Original answer"})
    path = store._turn_path(sid, tid)
    assert store.queued_turns(sid, strict=True) == []

    read_json = chat_store._read_json
    reads = []

    def observe_read(candidate: Path) -> dict:
        if candidate == path:
            reads.append(candidate)
        return read_json(candidate)

    monkeypatch.setattr(chat_store, "_read_json", observe_read)
    _, created = store.create_queued_turn(sid, client_turn_id="new-input", message="New request")
    assert created
    if file_change_fingerprint(path) is not None:
        assert not reads

    reads.clear()
    replay, created = store.create_queued_turn(sid, **request)
    assert not created
    assert replay["turn_id"] == tid
    assert replay["response"]["message"] == "Original answer"

    store.update_turn(sid, tid, response={"message": "Updated answer"})
    assert store.turn_for_client(sid, request["client_turn_id"])["response"]["message"] == "Updated answer"


def test_managed_admission_uses_terminal_observations_and_full_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:

    store, sid = _dedup_store(tmp_path)
    request = {"client_turn_id": "original-managed", "message": "Original App request"}
    original, _ = store.create_turn(sid, **request)
    tid = original["turn_id"]
    store.update_turn(sid, tid, status="completed", response={"message": "Original App answer"})
    assert store.release_active_turn(sid, tid)
    assert store.queued_turns(sid, strict=True) == []
    _, created = store.create_turn(sid, client_turn_id="new-managed", message="New App request")
    assert created
    store.update_turn(sid, tid, response={"message": "Updated App answer"})
    replay, created = store.create_turn(sid, **request)
    assert not created
    assert replay["turn_id"] == tid and replay["response"]["message"] == "Updated App answer"
    with pytest.raises(ValueError, match="different request"):
        store.create_turn(sid, **{**request, "message": "Conflicting App request"})


def test_settled_managed_replay_skips_later_unverified_history(tmp_path):
    from loopx.chat.ingress_common import ChatTurnAcceptanceReadError

    store, sid = _dedup_store(tmp_path)
    request = {"client_turn_id": "original-managed", "message": "Original App request"}
    original, _ = store.create_turn(sid, **request)
    tid = original["turn_id"]
    store.update_turn(sid, tid, status="completed", response={"message": "Original answer"})
    assert store.release_active_turn(sid, tid)
    original_path = store._turn_path(sid, tid)
    damaged_path = store._turn_path(sid, "unrelated-history")
    damaged_path.write_text("{")
    messages = store.messages(sid)

    # With the verified hint, settled replay skips later unverified history.
    replay = store.accept_managed_turn(sid, **request)
    assert replay.turn["turn_id"] == tid
    assert replay.turn["response"]["message"] == "Original answer"
    assert not replay.created
    assert not replay.dispatch_required
    with pytest.raises(ValueError, match="different request"):
        store.accept_managed_turn(sid, **{**request, "message": "Different request"})
    with pytest.raises(ChatTurnAcceptanceReadError):
        store.accept_managed_turn(sid, client_turn_id="new-managed", message="New request")

    # Without the hint and with only the damaged file present, fail closed.
    store._forget_client_turn_hint(sid, "original-managed")
    original_path.unlink()
    with pytest.raises(ChatTurnAcceptanceReadError):
        store.accept_managed_turn(sid, **request)
    assert store.messages(sid) == messages
    assert set(damaged_path.parent.glob("*.json")) == {damaged_path}


def test_subscription_observation_is_private_and_bound_to_the_started_invocation(tmp_path: Path) -> None:
    store, sid = _dedup_store(tmp_path)
    tid = store.accept_managed_turn(
        sid, client_turn_id="observation", message="Start", origin="native_loopx",
        loopx_execution=True, automatic_continuation=True, loopx_request={"operation": "native_turn"},
    ).turn["turn_id"]
    start = {"upstream_turn_id": "invocation", "_managed_subscription_slot": "alternative"}
    store.update_turn(sid, tid, status="starting")
    for invalid in ({"_managed_subscription_slot": "a"}, {**start, "_managed_subscription_slot": "openai-api"},
                    {**start, "_managed_subscription_slot": "invalid/label"}, {**start, "upstream_turn_id": " "}):
        with pytest.raises(ValueError, match="subscription start"):
            store.update_turn(sid, tid, **invalid)
    store.update_turn(sid, tid, **start)
    store.update_turn(sid, tid, **start)
    store.checkpoint_turn_progress(sid, tid, {
        "upstream_turn_id": "invocation", "last_activity_at": chat_store.utc_now(), "delta_count": 0,
    }, force=True)
    with pytest.raises(ValueError, match="subscription start"):
        store.update_turn(sid, tid, upstream_turn_id="invocation", _managed_subscription_slot="different")
    private = store.load_turn(sid, tid)
    assert private["_managed_subscription_slot"] == "alternative"
    snapshot = store.session_snapshot(sid)
    assert snapshot["active_turn"]["upstream_turn_id"] == "invocation"
    assert private["_managed_source_thread_id"] == "thread-one"
    for public in (snapshot["active_turn"], chat_store.public_chat_turn(private)):
        assert public["upstream_turn_id"] == "invocation"
        assert "_managed_source_thread_id" not in public
        assert "_managed_subscription_slot" not in public
        assert "alternative" not in json.dumps(public)
    assert "alternative" not in json.dumps(snapshot)
    store.update_turn(sid, tid, upstream_turn_id="next")
    assert "_managed_subscription_slot" not in store.load_turn(sid, tid)
    store.update_turn(sid, tid, status="completed")
    with pytest.raises(ValueError, match="subscription start"):
        store.update_turn(sid, tid, **start)


def test_web_turn_cannot_record_a_managed_subscription(tmp_path: Path) -> None:
    store, sid = _dedup_store(tmp_path)
    turn, _ = store.create_turn(sid, client_turn_id="web-input", message="hello")
    store.update_turn(sid, turn["turn_id"], status="running")
    with pytest.raises(ValueError, match="subscription start"):
        store.update_turn(sid, turn["turn_id"], upstream_turn_id="web", _managed_subscription_slot="alternative")


def test_public_chat_turn_redacts_only_reserved_scheduled_task_response() -> None:
    normal = {
        "turn_id": "t-normal",
        "status": "completed",
        "response": {"message": "visible reply"},
        "_acceptance": {"phase": "prepared"},
        "_automatic_continuation": True,
        "_managed_wake_id": "wake-1",
    }
    projected = chat_store.public_chat_turn(normal)
    assert projected is not None
    assert projected["response"] == {"message": "visible reply"}
    assert "_acceptance" not in projected
    assert "_automatic_continuation" not in projected
    assert "_managed_wake_id" not in projected

    reserved = {
        "turn_id": "t-reserved",
        "status": "completing",
        "loopx_request": {"work_kind": "scheduled_task"},
        "response": {"native_loopx": {"status": "committed"}, "message": "secret"},
    }
    projected_reserved = chat_store.public_chat_turn(reserved)
    assert projected_reserved is not None
    assert "response" not in projected_reserved


def test_read_session_fenced_respects_ts_effect_mutation_lock(tmp_path: Path) -> None:
    from loopx.file_lock import exclusive_mutation_file_lock

    store, sid = _dedup_store(tmp_path)
    s_path = store._session_path(sid)
    with exclusive_mutation_file_lock(s_path, agent_id="ts-writer", operation="test"):
        with pytest.raises(chat_store.ChatSessionBusyError):
            with store.read_session_fenced(sid):
                pass
    with store.read_session_fenced(sid) as loaded:
        assert loaded is not None and loaded["session_id"] == sid


def test_reserve_outcome_request_source_ref_matches_python_json_dumps(tmp_path: Path) -> None:
    import hashlib
    import json

    store, sid = _dedup_store(tmp_path)
    turn, _ = store.create_turn(sid, client_turn_id="res-client", message="run")
    for op_id in ("op-parity-1", "op-\x7f你好😀"):
        expected_scope = hashlib.sha256(json.dumps([sid, op_id]).encode()).hexdigest()[:16]
        reserved = store.reserve_loopx_outcome_request(
            sid, turn_id=turn["turn_id"], operation_id=op_id, request={"k": 1},
        )
        assert reserved["source_ref"] == f"turn:{turn['turn_id']}:{expected_scope}"


def test_claim_next_queued_turn_with_admission_validator_guards_and_quarantine(tmp_path: Path) -> None:
    store, sid = _dedup_store(tmp_path)
    store.update_session(sid, status="ready")
    bad, _ = store.create_queued_turn(sid, client_turn_id="bad-head", message="bad")
    good, _ = store.create_queued_turn(sid, client_turn_id="good-next", message="good")
    # Drop the queued event and corrupt the head before its deferred message is written.
    bad_path = store._turn_path(sid, bad["turn_id"])
    bad_doc = json.loads(bad_path.read_text(encoding="utf-8"))
    bad_doc["attachments"] = "not-a-list"
    bad_path.write_text(json.dumps(bad_doc), encoding="utf-8")
    store._event_path(sid, bad["turn_id"]).unlink(missing_ok=True)
    assert store.messages(sid) == []

    # (b) Quarantined head must not stop claiming the valid second queued turn.
    validated: list[str] = []
    claimed = store.claim_next_queued_turn(
        sid, host_claim_id="claim-1", admission_validator=lambda t: validated.append(t["turn_id"]),
    )
    assert claimed is not None and claimed["turn_id"] == good["turn_id"]
    assert store.load_turn(sid, bad["turn_id"])["status"] == "failed"

    # (a) Active turn running: validator must NOT run on newly queued turns, and matching claim replays.
    queued_while_busy, _ = store.create_queued_turn(sid, client_turn_id="busy-q", message="later")
    seen_while_busy: list[str] = []
    replayed = store.claim_next_queued_turn(
        sid, host_claim_id="claim-1", admission_validator=lambda t: seen_while_busy.append(t["turn_id"]),
    )
    assert replayed is not None and replayed["turn_id"] == good["turn_id"]
    assert seen_while_busy == []
    assert store.load_turn(sid, queued_while_busy["turn_id"])["status"] == "queued"
    other = store.claim_next_queued_turn(
        sid, host_claim_id="other-claim", admission_validator=lambda t: seen_while_busy.append(t["turn_id"]),
    )
    assert other is None
    assert seen_while_busy == []


def test_create_session_duplicate_without_initial_input_raises_file_exists(tmp_path: Path) -> None:
    store = ChatSessionStore(tmp_path)
    kwargs = {
        "session_id": "dup-session-plain",
        "goal_id": "g-dup",
        "agent_id": "codex",
        "adapter_kind": "codex_app_server",
        "upstream_thread_id": "t-dup",
        "upstream_mode": "chat",
    }
    store.create_session(**kwargs)
    with pytest.raises(FileExistsError):
        store.create_session(**kwargs)


def test_decimal_float_canonical_digest_matches_python_json_dumps(tmp_path: Path) -> None:
    import hashlib
    import json

    store, sid = _dedup_store(tmp_path)
    payload = {"x": 1e-5, "y": 1.5e-5, "z": 10.0, "w": 1e16, "a": 1e-4, "d": 1e-7, "e": -0.0}
    expected_sha = hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    ).hexdigest()
    accepted = store.accept_managed_turn(
        sid,
        client_turn_id="float-digest-turn",
        message="run floats",
        loopx_execution=True,
        loopx_request=payload,
    )
    reserved = store.reserve_loopx_outcome_request(
        sid,
        turn_id=accepted.turn["turn_id"],
        operation_id="op-float-parity",
        request=payload,
    )
    assert reserved["request_sha256"] == expected_sha
    # Replaying the exact same float payload must succeed; changing 1e-5 -> 1.1e-5 must conflict.
    replay = store.accept_managed_turn(
        sid,
        client_turn_id="float-digest-turn",
        message="run floats",
        loopx_execution=True,
        loopx_request=dict(payload),
    )
    assert replay.turn["turn_id"] == accepted.turn["turn_id"]
    with pytest.raises(ValueError, match="different request"):
        store.accept_managed_turn(
            sid,
            client_turn_id="float-digest-turn",
            message="run floats",
            loopx_execution=True,
            loopx_request={**payload, "x": 1.1e-5},
        )


def test_load_unconsumed_initial_input_treats_omitted_consumed_turn_id_as_unconsumed(tmp_path: Path) -> None:
    store, sid = _dedup_store(tmp_path)
    path = store._session_dir(sid) / "initial_input.json"
    chat_store._atomic_write_json(
        path,
        {"schema_version": "loopx_managed_initial_input_v0", "text": "omitted field", "attachments": []},
    )
    assert store.load_unconsumed_initial_input(sid) == {"text": "omitted field", "attachments": []}
    store.mark_initial_input_consumed(sid, "turn-after-omitted")
    assert store.load_unconsumed_initial_input(sid) is None


@pytest.mark.parametrize("managed", [False, True])
@pytest.mark.parametrize("state", ["queued", "completed"])
@pytest.mark.parametrize("warm", [False, True])
def test_matched_request_read_failure_never_admits_a_duplicate(tmp_path, monkeypatch, managed, state, warm):
    import errno

    store, sid = _dedup_store(tmp_path)
    create = store.create_turn if managed else store.create_queued_turn
    request = {"client_turn_id": "original-request", "message": "Same original request"}
    first, _ = create(sid, **request)
    path = store._turn_path(sid, first["turn_id"])
    if state == "completed":
        store.update_turn(sid, first["turn_id"], status=state, response={"message": "Original answer"})
        store.release_active_turn(sid, first["turn_id"])
    if warm:
        store.queued_turns(sid, strict=True)
    before_messages = store.messages(sid)
    read_text = Path.read_text
    reads = 0

    def faulty_read(candidate, *args, **kwargs):
        nonlocal reads
        if candidate == path:
            reads += 1
            if reads == (1 if warm and state == "completed" else 2):
                raise OSError(errno.EIO, "synthetic transient read failure")
        return read_text(candidate, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", faulty_read)
        try:
            replay, created = create(sid, **request)
            assert not created
            assert replay["turn_id"] == first["turn_id"]
        except ValueError:
            pass  # A known match may fail closed; its identity must survive.
    assert store.messages(sid) == before_messages
    turns = [json.loads(p.read_text()) for p in path.parent.glob("*.json") if not p.name.endswith(".events.json")]
    assert [t["turn_id"] for t in turns if t.get("client_turn_id") == request["client_turn_id"]] == [first["turn_id"]]
    healthy, created = create(sid, **request)
    assert not created and healthy["turn_id"] == first["turn_id"]


@pytest.mark.parametrize("fault", [None, "changed-turn", "failed", "wrong-invocation", "immutable"])
def test_completed_native_retention_is_fenced_and_private(tmp_path: Path, fault: str | None) -> None:
    store, sid = _dedup_store(tmp_path)
    turn, _ = store.create_turn(sid, client_turn_id="original-input", message="Original visible request")
    tid = turn["turn_id"]
    store.update_turn(sid, tid, status="completed", upstream_turn_id="invocation-one",
        response={"message": "Original visible answer"})
    original = store.load_turn(sid, tid)
    result = {"thread_id": "thread-one", "upstream_turn_id": "invocation-one",
        "steps": [{"text": "PRIVATE_NATIVE_COMPLETION_SENTINEL"}]}
    if fault == "changed-turn":
        store.update_turn(sid, tid, response={"message": "A changed result"})
    elif fault == "failed":
        store.update_turn(sid, tid, status="failed")
        original = store.load_turn(sid, tid)
    elif fault == "wrong-invocation":
        result["upstream_turn_id"] = "foreign-invocation"
    before = store._turn_path(sid, tid).read_bytes()
    if fault in {"changed-turn", "failed", "wrong-invocation"}:
        with pytest.raises(ValueError):
            store.retain_native_result(sid, tid, result, completed_turn=original)
        assert not store.native_result(sid, tid)
    else:
        store.retain_native_result(sid, tid, result, completed_turn=original)
        path = store._session_dir(sid) / "native-results" / f"{tid}.json"
        stamp = path.stat().st_mtime_ns
        assert path.stat().st_mode & 0o777 == 0o600
        assert path.parent.stat().st_mode & 0o777 == 0o700
        store.retain_native_result(sid, tid, result, completed_turn=original)
        assert path.stat().st_mtime_ns == stamp
        if fault == "immutable":
            with pytest.raises(ValueError, match="immutable"):
                store.retain_native_result(sid, tid, {**result, "steps": []}, completed_turn=original)
        assert store.native_result(sid, tid) == result
    assert store._turn_path(sid, tid).read_bytes() == before
    assert "PRIVATE_NATIVE_COMPLETION_SENTINEL" not in json.dumps(store.messages(sid))


def test_history_cursor_rejects_other_session_and_rewritten_prefix(tmp_path: Path) -> None:
    store, sid = _dedup_store(tmp_path)
    for i in range(5):
        store.append_message(sid, role="user", text=f"row {i}")
    page = page_chat_messages(sid, store.messages(sid, strict=True), limit=2)
    cursor = page["message_page"]["next_cursor"]
    other = store.create_session(goal_id="goal-one", agent_id="codex",
        adapter_kind="codex_app_server", upstream_thread_id="other", upstream_mode="chat")["session_id"]
    with pytest.raises(ValueError, match="cursor"):
        page_chat_messages(other, store.messages(other, strict=True), limit=2, cursor=cursor)
    path = store._session_dir(sid) / "messages.jsonl"
    original = path.read_bytes()
    rows = store.messages(sid)
    rows[0]["text"] = "Rewritten source"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    with pytest.raises(ValueError, match="cursor"):
        page_chat_messages(sid, store.messages(sid, strict=True), limit=2, cursor=cursor)
    path.write_bytes(original + b"{broken record}\n")
    with pytest.raises(ValueError, match="journal record"):
        page_chat_messages(sid, store.messages(sid, strict=True), limit=2)
    path.write_bytes(original)
    assert page_chat_messages(sid, store.messages(sid, strict=True), limit=2, cursor=cursor)["messages"] == store.messages(sid)[2:4]
    path.write_text("\n".join(path.read_text().splitlines()[:3]) + "\n")
    with pytest.raises(ValueError, match="cursor"):
        page_chat_messages(sid, store.messages(sid, strict=True), limit=2, cursor=cursor)


def test_same_message_id_same_payload_returns_existing_row(tmp_path: Path) -> None:
    store, session_id = _dedup_store(tmp_path)
    first = store.append_message(
        session_id,
        role="agent",
        text="durable completion",
        turn_id="turn-one",
        message_id="replay-same",
    )
    replayed = store.append_message(
        session_id,
        role="agent",
        text="durable completion",
        turn_id="turn-one",
        message_id="replay-same",
    )
    assert replayed == first
    assert store.messages(session_id) == [first]


@pytest.mark.parametrize(
    ("field", "changed"),
    [
        ("role", {"role": "user"}),
        ("text", {"text": "rewritten text"}),
        ("turn_id", {"turn_id": "turn-two"}),
        ("origin", {"origin": "another-runtime"}),
        ("attachments", {"attachments": [{"name": "changed.txt"}]}),
        ("goal_draft", {"goal_draft": {"objective": "Changed objective"}}),
    ],
)
def test_same_message_id_different_payload_raises_conflict(
    tmp_path: Path,
    field: str,
    changed: dict[str, object],
) -> None:
    store, session_id = _dedup_store(tmp_path)
    original = {
        "role": "agent",
        "text": "original text",
        "turn_id": "turn-one",
        "origin": "runtime",
        "attachments": [{"name": "original.txt"}],
        "goal_draft": {"objective": "Original objective"},
    }
    first = store.append_message(
        session_id,
        **original,
        message_id="replay-text",
    )
    replay = {**original, **changed}

    with pytest.raises(ValueError, match=rf"message_id.*{field}"):
        store.append_message(
            session_id,
            **replay,
            message_id="replay-text",
        )

    assert store.messages(session_id) == [first]


def test_only_created_at_difference_is_not_a_conflict(
    tmp_path: Path,
) -> None:
    store, session_id = _dedup_store(tmp_path)
    first = {
        "schema_version": chat_store.CHAT_MESSAGE_SCHEMA_VERSION,
        "message_id": "replay-time",
        "turn_id": None,
        "role": "user",
        "text": "identical body",
        "created_at": "2026-01-01T00:00:00+00:00",
    }
    with (store._session_dir(session_id) / "messages.jsonl").open("a", encoding="utf-8") as journal:
        journal.write(json.dumps(first) + "\n")
    replayed = store.append_message(
        session_id,
        role="user",
        text="identical body",
        message_id="replay-time",
    )
    assert replayed == first
    assert replayed["created_at"] == "2026-01-01T00:00:00+00:00"
    assert store.messages(session_id) == [first]


def test_concurrent_message_id_conflict_appends_only_one_payload(
    tmp_path: Path,
) -> None:
    first_store, session_id = _dedup_store(tmp_path)
    second_store = ChatSessionStore(tmp_path)
    barrier = Barrier(2)

    def append(store: ChatSessionStore, text: str) -> tuple[str, str]:
        barrier.wait()
        try:
            store.append_message(
                session_id,
                role="agent",
                text=text,
                message_id="concurrent-replay",
            )
        except ValueError as exc:
            return "conflict", str(exc)
        return "appended", text

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = [
            future.result()
            for future in (
                pool.submit(append, first_store, "first candidate"),
                pool.submit(append, second_store, "second candidate"),
            )
        ]

    assert sorted(outcome[0] for outcome in outcomes) == ["appended", "conflict"]
    [stored] = first_store.messages(session_id)
    assert stored["text"] in {"first candidate", "second candidate"}
    assert ("appended", stored["text"]) in outcomes
    conflict = next(detail for status, detail in outcomes if status == "conflict")
    assert "message_id" in conflict and "text" in conflict


def test_public_session_projects_continuation_reply_routes_only_when_present(tmp_path: Path) -> None:
    store, sid = _dedup_store(tmp_path)
    base = store.load_session(sid)
    assert base is not None
    plain = store.public_session(base)
    assert "continuation_reply_route" not in plain
    assert "continuation_reply_routes" not in plain

    with_routes = store.public_session({
        **base,
        "continuation_reply_route": "team-collab",
        "continuation_reply_routes": ["team-requirements", "team-collab", "", None],
    })
    assert with_routes["continuation_reply_route"] == "team-collab"
    assert with_routes["continuation_reply_routes"] == ["team-requirements", "team-collab"]


def test_python_ts_roundtrip_preserves_bigint_and_mtime_ns_precision(tmp_path: Path) -> None:
    store, sid = _dedup_store(tmp_path)
    turn, _ = store.create_turn(sid, client_turn_id="big-roundtrip", message="exact ints")
    tid = str(turn["turn_id"])
    big_int = 9007199254740993123456
    exact_mtime_ns = 1798253350492175092
    store.update_turn(
        sid,
        tid,
        status="completed",
        upstream_turn_id="up-big",
        response={"message": "ok", "native_loopx": {"bigint_id": big_int}},
    )
    t_path = store._turn_path(sid, tid)
    raw = json.loads(t_path.read_text(encoding="utf-8"))
    raw["event_compaction_revision"] = [12345, 54, exact_mtime_ns]
    t_path.write_text(json.dumps(raw, separators=(",", ":")) + "\n", encoding="utf-8")

    loaded = store.load_turn(sid, tid)
    assert loaded is not None
    assert loaded["response"]["native_loopx"]["bigint_id"] == big_int
    assert loaded["event_compaction_revision"][2] == exact_mtime_ns
    assert type(loaded["response"]["native_loopx"]["bigint_id"]) is int
    assert type(loaded["event_compaction_revision"][2]) is int

    # retain_native_result compares exact loaded completed_turn against disk
    store.retain_native_result(
        sid,
        tid,
        {"upstream_turn_id": "up-big", "big": big_int},
        completed_turn=loaded,
    )
    retained = store.native_result(sid, tid)
    assert retained["big"] == big_int


def test_read_session_fenced_respects_ts_effect_lock(tmp_path: Path) -> None:
    from loopx.chat.store import ChatSessionBusyError
    from loopx.file_lock import exclusive_mutation_file_lock

    store, sid = _dedup_store(tmp_path)
    s_path = store._session_path(sid)
    with exclusive_mutation_file_lock(s_path, agent_id="ts-test", operation="hold"):
        with pytest.raises(ChatSessionBusyError):
            with store.read_session_fenced(sid):
                pytest.fail("read_session_fenced must not read while .ts-effect.lock is held")
    with store.read_session_fenced(sid) as session:
        assert session is not None and session["session_id"] == sid


def test_create_queued_turn_replay_skips_validate_session(tmp_path: Path) -> None:
    store, sid = _dedup_store(tmp_path)
    calls: list[str] = []

    def validate(_session: object) -> None:
        calls.append("called")

    created, is_new = store.create_queued_turn(
        sid,
        client_turn_id="replay-before-validate",
        message="hello",
        validate_session=validate,
    )
    assert is_new is True
    assert calls == ["called"]

    replay, is_replay_new = store.create_queued_turn(
        sid,
        client_turn_id="replay-before-validate",
        message="hello",
        validate_session=validate,
    )
    assert is_replay_new is False
    assert replay["turn_id"] == created["turn_id"]
    assert calls == ["called"]


def test_append_completed_response_events_rejects_bigint_ulp_conflict(tmp_path: Path) -> None:
    store, sid = _dedup_store(tmp_path)
    turn, _ = store.create_turn(sid, client_turn_id="ev-big-ulp", message="check")
    tid = str(turn["turn_id"])
    big_a = 9007199254740993123456
    big_b = 9007199254740993123400

    store.append_completed_response_events(
        sid, tid, response={"message": "ok", "count": 1, "big_id": big_a}, idempotent=True,
    )
    store.append_completed_response_events(
        sid, tid, response={"message": "ok", "count": 1.0, "big_id": big_a}, idempotent=True,
    )
    with pytest.raises(ValueError, match="conflicts with response"):
        store.append_completed_response_events(
            sid, tid, response={"message": "ok", "count": 1, "big_id": big_b}, idempotent=True,
        )


def test_history_reads_use_inline_transport_and_recover_large_records(tmp_path: Path, monkeypatch) -> None:
    from loopx.control_plane import effect_runtime

    store, sid = _dedup_store(tmp_path)
    calls = []
    exchange = effect_runtime.effect_runtime_result

    def observe(method, params, **options):
        if method == "chat.store.transact":
            calls.append((params["op"], options["large_local_snapshot"]))
        return exchange(method, params, **options)

    monkeypatch.setattr(effect_runtime, "effect_runtime_result", observe)
    session = store.load_session(sid)
    assert session and store.public_session(session)["session_id"] == sid
    assert store.session_snapshot(sid)["messages"] == []
    assert store.load_turn(sid, "absent") is None
    assert calls == [(op, False) for op in ("session.load", "session.public", "session.snapshot", "turn.load")]

    # Exercise an actual oversized reply and then a large input on the same channel.
    session["extra"] = "x" * (8 * 1024 * 1024)
    store._session_path(sid).write_text(json.dumps(session), encoding="utf-8")
    assert store.load_session(sid) == session
    assert store.public_session(session)["session_id"] == sid
    assert calls[-4:] == [("session.load", False), ("session.load", True),
                         ("session.public", False), ("session.public", True)]


def test_chat_store_never_replays_writes_or_semantic_rejections(tmp_path: Path, monkeypatch) -> None:
    from loopx.chat.ingress_common import chat_store_transact
    from loopx.control_plane import effect_runtime
    from loopx.control_plane.runtime.effect_client_errors import EffectRuntimeRejected, EffectRuntimeResponseAmbiguous

    calls = []

    def fail(method, params, **options):
        calls.append((params["op"], options["large_local_snapshot"]))
        if params["op"] == "session.load":
            raise EffectRuntimeRejected("invalid session", diagnostic_code="invalid_request")
        raise EffectRuntimeResponseAmbiguous(method, timeout=1)

    monkeypatch.setattr(effect_runtime, "effect_runtime_result", fail)
    with pytest.raises(EffectRuntimeResponseAmbiguous):
        chat_store_transact(tmp_path, "session.update")
    with pytest.raises(EffectRuntimeRejected):
        chat_store_transact(tmp_path, "session.load")
    assert calls == [("session.update", True), ("session.load", False)]


@pytest.mark.parametrize("committed", [False, True])
def test_managed_queue_lost_reply_only_recovers_an_exact_receipt(tmp_path, monkeypatch, committed):
    from loopx.chat import ingress_queue
    from loopx.control_plane.runtime.effect_client_errors import EffectRuntimeResponseAmbiguous

    store, sid = _dedup_store(tmp_path)
    original = ingress_queue.chat_store_transact
    witnesses = []

    def lose_reply(root, op, payload, **options):
        if op == "queue.create":
            witnesses.append(payload["validated_session"] is not None)
            if witnesses[-1]:
                if committed:
                    original(root, op, payload, **options)
                raise EffectRuntimeResponseAmbiguous("chat.store.transact", timeout=1)
        return original(root, op, payload, **options)

    monkeypatch.setattr(ingress_queue, "chat_store_transact", lose_reply)
    request = dict(client_turn_id="managed.input.one", message="Hello", origin="web",
                   managed_instruction={"work_kind": "owner_instruction"}, validate_session=lambda session: None,
                   session_snapshot=store.load_session(sid))
    if committed:
        turn, created = store.create_queued_turn(sid, **request)
        assert not created and turn["client_turn_id"] == request["client_turn_id"]
        assert [row["turn_id"] for row in store.queued_turns(sid)] == [turn["turn_id"]]
    else:
        with pytest.raises(EffectRuntimeResponseAmbiguous):
            store.create_queued_turn(sid, **request)
        assert store.turn_for_client(sid, request["client_turn_id"]) is None
    assert witnesses == [True, False]


@pytest.mark.parametrize("stopping", [False, True])
def test_subscription_checkpoint_cannot_relabel_or_revive_a_start(tmp_path: Path, stopping: bool) -> None:
    store, sid = _dedup_store(tmp_path)
    tid = store.accept_managed_turn(
        sid, client_turn_id="checkpoint", message="Start", origin="native_loopx",
        loopx_execution=True, automatic_continuation=True, loopx_request={"operation": "native_turn"},
    ).turn["turn_id"]
    store.update_turn(sid, tid, status="starting")
    if stopping:
        store.update_turn(sid, tid, status="interrupting")
    progress = {"last_activity_at": chat_store.utc_now(), "delta_count": 0, "_managed_subscription_slot": "standby"}
    with pytest.raises(ValueError, match="subscription start"):
        store.checkpoint_turn_progress(sid, tid, progress, force=True)
    start = dict(progress, initial_start=True, upstream_turn_id="first")
    store.checkpoint_turn_progress(sid, tid, start, force=True)
    bound = store.load_turn(sid, tid)
    assert bound["status"] == ("interrupting" if stopping else "running")
    assert bound["upstream_turn_id"] == "first" and bound["_managed_subscription_slot"] == "standby"
    store.checkpoint_turn_progress(sid, tid, start, force=True)
    with pytest.raises(ValueError, match="subscription start"):
        store.checkpoint_turn_progress(sid, tid, dict(start, _managed_subscription_slot="other"), force=True)
    with pytest.raises(ValueError, match="binding changed"):
        store.checkpoint_turn_progress(sid, tid, dict(start, upstream_turn_id="late"), force=True)
    assert store.load_turn(sid, tid) == bound
    assert "standby" not in json.dumps(store.session_snapshot(sid))
