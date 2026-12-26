"""Python-to-TypeScript parity regressions for Chat action normalization and freshness."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import re
from types import SimpleNamespace

import pytest

from loopx.chat import action_api, action_normalization, proposal_freshness
from loopx.chat.actions import ChatActionService, _digest
from loopx.control_plane.collaboration.action_store import ACTION_KINDS, ChatActionStore
from loopx.control_plane.coordination.local_authority import (
    LocalCoordinationAuthorityUnavailable,
)
from loopx.control_plane.effect_runtime import (
    EffectRuntimeHostPermissionError,
    EffectRuntimeNodeProbeError,
    EffectRuntimeRejected,
    EffectRuntimeResponseAmbiguous,
    EffectRuntimeStartupError,
)
from loopx.control_plane.runtime.time import utc_isoformat

_REF_MONITOR_SEMANTIC_CONFIG_FIELDS = (
    "text",
    "status",
    "done",
    "archive_state",
    "target_key",
    "cadence",
    "watch_only",
    "expires_at",
    "resume_when",
    "task_repository",
    "claimed_by",
    "priority",
    "material_change_generation",
)


def _python_monitor_digest(todo: dict[str, object]) -> str:
    payload: dict[str, object] = {}
    for field in _REF_MONITOR_SEMANTIC_CONFIG_FIELDS:
        value = todo.get(field)
        if field == "material_change_generation":
            if value is None or value == "":
                payload[field] = 0
            elif isinstance(value, bool):
                payload[field] = int(value)
            elif isinstance(value, int):
                payload[field] = value
            elif isinstance(value, str):
                stripped = value.strip()
                if not stripped:
                    payload[field] = 0
                else:
                    try:
                        payload[field] = int(stripped)
                    except ValueError:
                        payload[field] = stripped
            else:
                payload[field] = str(value)
        elif field == "done":
            payload[field] = bool(value)
        elif field == "archive_state":
            payload[field] = str(value or "active").strip().lower()
        elif field == "watch_only":
            if isinstance(value, bool):
                payload[field] = value
            elif isinstance(value, str) and value.strip().lower() in {"true", "false"}:
                payload[field] = value.strip().lower() == "true"
            else:
                payload[field] = None
        elif field == "target_key":
            payload[field] = value.strip() or None if isinstance(value, str) else value
        else:
            payload[field] = value
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _make_service(tmp_path: Path) -> ChatActionService:
    project = tmp_path / "project"
    project.mkdir(parents=True)
    registry = project / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "goals": [
                    {
                        "id": "g1",
                        "repo": str(project),
                        "state_file": "ACTIVE_GOAL_STATE.md",
                        "coordination": {"registered_agents": ["a1"]},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    return ChatActionService(
        store=ChatActionStore(tmp_path / "actions"),
        registry_path=registry,
    )


def _op_request(payload: dict[str, object], *, simulated: bool = True, executor: dict[str, object] | None = None) -> dict[str, object]:
    digest = _digest(payload)
    expires = utc_isoformat(datetime.now(timezone.utc) + timedelta(hours=2))
    return {
        "schema_version": "loopx_operation_request_v0",
        "goal_id": "g1",
        "agent_id": "a1",
        "domain": "demo",
        "operation_kind": "simulate" if simulated else "exec",
        "operation_schema": "demo_v0",
        "payload_ref": "ref-1",
        "payload": payload,
        "payload_digest": digest,
        "projection": {
            "schema_version": "loopx_operation_projection_v0",
            "title": "Demo",
            "subtitle": "Sub",
            "focus": "Focus",
            "warning": "Warn",
            "simulated": simulated,
            "fields": [{"label": "K", "value": "V"}],
        },
        "destination_account_ref": "acct-1",
        "expires_at": expires,
        "authorized_principals": ["owner:alice"],
        "executor": executor or {
            "extension_id": "ext",
            "protocol": "p0",
            "permission": "perm",
            "revision": "r1",
        },
    }


def test_p1_1_operation_payload_digest_matches_python_sort_keys_and_numbers(
    tmp_path: Path,
) -> None:
    service = _make_service(tmp_path)
    payload = {
        "10": "a",
        "2": "b",
        "0": "c",
        "-1": "d",
        "!": "e",
        "num": 1.0,
        "neg": -0.0,
        "sci": 1e-5,
        "big": 9007199254740993,
        "cjk": "中文",
    }
    req = _op_request(payload)
    normalized = service._normalize("operation.execute", req)
    assert normalized["payload_digest"] == req["payload_digest"]
    assert type(normalized["payload"]["num"]) is float
    assert normalized["payload"]["num"] == 1.0
    assert math.copysign(1.0, normalized["payload"]["neg"]) == -1.0
    assert type(normalized["payload"]["big"]) is int
    assert normalized["payload"]["big"] == 9007199254740993
    assert _digest(normalized["payload"]) == normalized["payload_digest"]


def test_p1_preview_and_freshness_preserve_exact_numeric_types(tmp_path: Path) -> None:
    service = _make_service(tmp_path)
    payload = {"amount": 10.0, "neg": -0.0, "big": 9007199254740993}
    req = _op_request(payload)
    proposal = service.preview(
        {
            "action_kind": "operation.execute",
            "summary": "Numeric fidelity check",
            "idempotency_key": "num-fidelity-1",
            "context": {"kind": "goal", "goal_id": "g1"},
            "normalized_parameters": req,
        }
    )
    stored_payload = proposal["normalized_parameters"]["payload"]
    assert type(stored_payload["amount"]) is float
    assert stored_payload["amount"] == 10.0
    assert math.copysign(1.0, stored_payload["neg"]) == -1.0
    assert type(stored_payload["big"]) is int
    assert stored_payload["big"] == 9007199254740993
    assert _digest(stored_payload) == proposal["normalized_parameters"]["payload_digest"]

    loaded = service.load(str(proposal["proposal_id"]))
    assert loaded is not None
    lp = loaded["normalized_parameters"]["payload"]
    assert type(lp["amount"]) is float and lp["amount"] == 10.0
    assert math.copysign(1.0, lp["neg"]) == -1.0
    assert type(lp["big"]) is int and lp["big"] == 9007199254740993

    listed = proposal_freshness.list_proposals_with_freshness(
        service,
        goal_id=None,
        context_kind=None,
        status=None,
        project_recovery=lambda p: p,
    )
    assert len(listed) == 1
    lip = listed[0]["normalized_parameters"]["payload"]
    assert type(lip["amount"]) is float and lip["amount"] == 10.0
    assert math.copysign(1.0, lip["neg"]) == -1.0
    assert type(lip["big"]) is int and lip["big"] == 9007199254740993


def test_p2_1_large_proposal_list_over_8mib_succeeds() -> None:
    big_blob = "x" * (100 * 1024)
    proposals = [
        {
            "proposal_id": f"p-{i}",
            "status": "preview_ready",
            "action_kind": "todo.create",
            "created_at": "2026-12-26T00:00:00Z",
            "context": {
                "goal_id": "g-1",
                "expires_at": "2020-01-01T00:00:00Z" if i == 0 else "2099-01-01T00:00:00Z",
            },
            "normalized_parameters": {"goal_id": "g-1", "text": big_blob},
        }
        for i in range(90)
    ]
    host = SimpleNamespace(store=SimpleNamespace(list=lambda **kwargs: proposals))
    projected = proposal_freshness.list_proposals_with_freshness(
        host,
        goal_id=None,
        context_kind=None,
        status=None,
        project_recovery=lambda p: p,
    )
    assert len(projected) == 90
    assert projected[0]["status"] == "stale"
    assert projected[1]["status"] == "preview_ready"
    assert projected[89]["normalized_parameters"]["text"] == big_blob


def test_p1_2_malformed_inputs_never_run_host_locks_or_resolve_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _make_service(tmp_path)
    called = False

    def _boom(*args: object, **kwargs: object) -> str:
        nonlocal called
        called = True
        raise AssertionError("should not be called on malformed input")

    monkeypatch.setattr(service, "_resolve_goal_agent", _boom)
    with pytest.raises(ValueError, match="text must be bounded visible text"):
        service._normalize(
            "todo.create",
            {"goal_id": "g1", "text": "", "endpoint_id": "codex"},
        )
    assert not called

    from loopx.control_plane.collaboration import goal_instance_scope
    from loopx import thread_agent_binding

    monkeypatch.setattr(
        thread_agent_binding, "resolve_registry_thread_agent_binding", _boom
    )
    monkeypatch.setattr(goal_instance_scope, "collaboration_goal_scope", _boom)
    with pytest.raises(ValueError, match="masquerade as simulation"):
        service._normalize(
            "operation.execute",
            _op_request(
                {"ok": True},
                simulated=True,
                executor={
                    "kind": "agent_session",
                    "host_surface": "web",
                    "thread_id": "t-1",
                    "revision": "agent-session-handoff-v0",
                },
            ),
        )
    assert not called

    def _unavailable(*args: object, **kwargs: object) -> dict[str, object]:
        raise LocalCoordinationAuthorityUnavailable(
            "store unavailable", code="store_unavailable", payload={"ok": False}
        )

    monkeypatch.setattr(service, "_goal", _unavailable)
    with pytest.raises(LocalCoordinationAuthorityUnavailable, match="store unavailable"):
        service._normalize("agent.bind", {"goal_id": "g1", "agent_id": "a1"})


def test_p1_3_freshness_empty_goal_id_falls_back_to_context_goal_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed_todo = {
        "text": "Monitor",
        "status": "done",
        "done": True,
        "archive_state": "active",
        "updated_at": "2026-12-26T01:00:00Z",
    }
    monkeypatch.setattr(
        proposal_freshness,
        "lookup_monitor_todo",
        lambda host, gid, tid, cache=None: closed_todo if (gid, tid) == ("g-1", "todo-1") else None,
    )
    host = SimpleNamespace(
        store=SimpleNamespace(
            list=lambda **kwargs: [
                {
                    "proposal_id": "p-empty",
                    "status": "preview_ready",
                    "action_kind": "monitor.update",
                    "created_at": "2026-12-25T23:00:00Z",
                    "context": {"goal_id": "g-1"},
                    "normalized_parameters": {"goal_id": "", "todo_id": "todo-1"},
                }
            ]
        )
    )
    projected = proposal_freshness.list_proposals_with_freshness(
        host,
        goal_id=None,
        context_kind=None,
        status=None,
        project_recovery=lambda p: p,
    )
    assert projected[0]["status"] == "stale"
    assert projected[0]["stale"]["superseded_by"] == "target_todo_closed"


def test_p1_4_and_p2_4_integral_floats_and_monitor_digest_edge_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _make_service(tmp_path)
    with pytest.raises(ValueError, match="non-negative integer"):
        service._normalize(
            "todo.update",
            {
                "goal_id": "g1",
                "todo_id": "todo_1",
                "operation": "complete",
                "agent_id": "a1",
                "task_lease_idempotency_key": "k1",
                "task_lease_expected_version": 1.0,
            },
        )
    with pytest.raises(ValueError, match="positive token allowance"):
        service._normalize(
            "goal.create",
            {
                "goal_id": "new-goal",
                "title": "New",
                "agent_id": "codex",
                "native_token_budget": 100.0,
            },
        )
    with pytest.raises(ValueError, match="positive integer"):
        service._normalize(
            "pr.merge",
            {"repository": "org/repo", "pr_number": 42.0},
        )

    class _CustomObj:
        def __str__(self) -> str:
            return "custom-repr-value"

    todos = [
        {"material_change_generation": 2.0, "text": "中文\x7fDEL", "expires_at": _CustomObj()},
        {"material_change_generation": -0.0, "priority": 1e-5},
        {"material_change_generation": float("nan"), "priority": float("inf"), "target_key": float("-inf")},
        {"material_change_generation": {"__loopx_non_finite__": "NaN"}},
        {"material_change_generation": 9007199254740993},
        {"material_change_generation": "99999999999999999999"},
        {"material_change_generation": "1_000"},
        {"material_change_generation": "٢"},
        {"material_change_generation": "9" * 4301},
    ]
    for todo in todos:
        assert proposal_freshness.monitor_semantic_config_digest(todo) == _python_monitor_digest(todo)

    # Confirm _chunk_freshness_batches counts source_number_tokens & non_finite_floats bytes
    todos_by_key = {"g\0t0": {"text": "a"}, "g\0t1": {"text": "b"}}
    tokens_by_key = {
        "g\0t0": [[["monitor_todos_by_key", "g\0t0", "a"], "1.0"]] * 50_000,
        "g\0t1": [[["monitor_todos_by_key", "g\0t1", "b"], "1.0"]] * 50_000,
    }
    batches = proposal_freshness._chunk_freshness_batches(
        [
            (0, {"proposal_id": "p0"}, ("g", "t0")),
            (1, {"proposal_id": "p1"}, ("g", "t1")),
        ],
        todos_by_key,
        tokens_by_key,
        {},
        "2026-12-26T00:00:00Z",
    )
    assert len(batches) == 2
    assert [idx for idx, _ in batches] == [[0], [1]]

    rpc_calls = 0

    def _no_rpc(*args: object, **kwargs: object) -> object:
        nonlocal rpc_calls
        rpc_calls += 1
        raise AssertionError("empty list must short-circuit before RPC")

    monkeypatch.setattr(proposal_freshness, "effect_runtime_result", _no_rpc)
    empty_host = SimpleNamespace(store=SimpleNamespace(list=lambda **kwargs: []))
    assert (
        proposal_freshness.list_proposals_with_freshness(
            empty_host,
            goal_id=None,
            context_kind=None,
            status=None,
            project_recovery=lambda p: p,
        )
        == []
    )
    assert rpc_calls == 0


def test_p2_3_origin_main_behavior_parity_and_node_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _make_service(tmp_path)

    # 1. Trailing dot before Z in monitor stop_condition
    mon = service._normalize(
        "monitor.create",
        {
            "goal_id": "g1",
            "agent_id": "a1",
            "target": "Watch",
            "target_key": "k1",
            "cadence": "1h",
            "timezone": "UTC",
            "stop_condition": "2026-12-26T12:00:00.Z",
        },
    )
    assert mon["stop_condition"] == "2026-12-26T12:00:00Z"

    # 2. Exact origin/main resume_when error message
    with pytest.raises(ValueError, match=r"^resume_when must use a supported condition:"):
        service._normalize(
            "todo.update",
            {"goal_id": "g1", "todo_id": "todo_1", "operation": "defer", "resume_when": "bad"},
        )

    # 3. Delegated goal.create / monitor.create rejections preserve EffectRuntimeRejected
    with pytest.raises(EffectRuntimeRejected) as exc_goal:
        service._normalize(
            "goal.create",
            {"goal_id": "new-g2", "title": "Bad perm", "permission": "nope"},
        )
    assert exc_goal.value.diagnostic_code == "invalid_request"

    with pytest.raises(EffectRuntimeRejected) as exc_mon:
        service._normalize(
            "monitor.create",
            {
                "goal_id": "g1",
                "agent_id": "a1",
                "target": "Watch",
                "target_key": "k2",
                "cadence": "1h",
                "timezone": "UTC",
                "signal_scope": {"schema_version": "bad"},
            },
        )
    assert exc_mon.value.diagnostic_code == "invalid_request"

    # 4. Non-string dict text matches Python str({'a': 1})
    todo = service._normalize("todo.create", {"goal_id": "g1", "text": {"a": 1}})
    assert todo["text"] == "{'a': 1}"

    # 5. EffectRuntimeNodeProbeError fails closed with 503 effect_runtime_unavailable
    def _node_missing(*args: object, **kwargs: object) -> object:
        raise EffectRuntimeNodeProbeError("Node runtime missing", diagnostic_code="node_missing")

    monkeypatch.setattr(action_normalization, "effect_runtime_result", _node_missing)
    with pytest.raises(EffectRuntimeNodeProbeError, match="Node runtime missing"):
        service.preview(
            {
                "action_kind": "agent.bind",
                "summary": "Bind",
                "idempotency_key": "node-miss-1",
                "context": {"kind": "goal", "goal_id": "g1"},
                "normalized_parameters": {"goal_id": "g1", "agent_id": "a1"},
            }
        )

    captured: dict[str, object] = {}

    class _FakeHandler(action_api.ChatActionRequestMixin):
        server = SimpleNamespace(action_service=service)

        def _read_json(self) -> dict[str, object]:
            return {
                "action_kind": "agent.bind",
                "summary": "Bind",
                "idempotency_key": "node-miss-2",
                "context": {"kind": "goal", "goal_id": "g1"},
                "normalized_parameters": {"goal_id": "g1", "agent_id": "a1"},
            }

        def _send_error(self, message: str, *, status: int, error_code: str) -> None:
            captured.update({"message": message, "status": status, "error_code": error_code})

    _FakeHandler()._action_preview()
    assert captured["status"] == 503
    assert captured["error_code"] == "effect_runtime_unavailable"


def test_p2_5_ts_action_kinds_match_python_action_store_owner() -> None:
    ts_path = (
        Path(__file__).resolve().parents[1]
        / "loopx/control_plane/collaboration/chat_action_normalization.ts"
    )
    source = ts_path.read_text(encoding="utf-8")
    match = re.search(
        r"export const BUILT_IN_CHAT_ACTION_KINDS = \[(.*?)\] as const;",
        source,
        re.S,
    )
    assert match is not None
    ts_kinds = set(re.findall(r'"([^"]+)"', match.group(1)))
    assert ts_kinds == set(ACTION_KINDS)


def test_r2_p1_operation_omits_origin_goal_ref_when_scope_ref_is_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from loopx.control_plane.collaboration import goal_instance_scope
    from loopx import thread_agent_binding

    service = _make_service(tmp_path)

    @contextmanager
    def _fake_scope(*args: object, **kwargs: object):
        yield SimpleNamespace(goal={"id": "g1", "status": "active"}, current_goal_ref=None)

    monkeypatch.setattr(
        thread_agent_binding,
        "resolve_registry_thread_agent_binding",
        lambda **kwargs: {"status": "bound", "goal_id": "g1", "agent_id": "a1"},
    )
    monkeypatch.setattr(goal_instance_scope, "collaboration_goal_scope", _fake_scope)

    normalized = service._normalize(
        "operation.execute",
        _op_request(
            {"ok": True},
            simulated=False,
            executor={
                "kind": "agent_session",
                "host_surface": "web",
                "thread_id": "t-1",
                "revision": "agent-session-handoff-v0",
            },
        ),
    )
    assert "origin_goal_ref" not in normalized


# =========================================================================
# Claude Opus review P1 / P2 regression tests
# =========================================================================


@pytest.mark.parametrize(
    "exc_factory",
    [
        lambda: EffectRuntimeNodeProbeError("node missing", diagnostic_code="node_missing"),
        lambda: EffectRuntimeStartupError("startup failed", diagnostic_code="startup_failed"),
        lambda: EffectRuntimeHostPermissionError(),
    ],
)
def test_opus_p1_effect_runtime_errors_return_503_and_preserve_preview_ready(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exc_factory: object,
) -> None:
    service = _make_service(tmp_path)
    proposal = service.store.create_preview(
        action_kind="todo.create",
        summary="Keep preview_ready on runtime failure",
        normalized_parameters={"goal_id": "g1", "text": "Keep me ready"},
        context={"kind": "goal", "goal_id": "g1"},
        expected_state_fingerprint="a" * 64,
        permission_classification="workspace_write",
        validation_evidence=["synthetic test"],
        available_transitions=["apply", "cancel"],
        idempotency_key=f"rt-err-{id(exc_factory)}",
    )
    proposal_id = str(proposal["proposal_id"])

    def _fail(*args: object, **kwargs: object) -> object:
        raise exc_factory()  # type: ignore[operator]

    monkeypatch.setattr(proposal_freshness, "effect_runtime_result", _fail)

    captured: dict[str, object] = {}

    class _FakeHandler(action_api.ChatActionRequestMixin):
        path = "/api/actions"
        server = SimpleNamespace(action_service=service, action_store=service.store)

        def _read_json(self) -> dict[str, object]:
            return {}

        def _send_error(self, message: str, *, status: int, error_code: str) -> None:
            captured.update({"message": message, "status": status, "error_code": error_code})

        def _send_json(self, payload: dict[str, object], *, status: int = 200) -> None:
            captured.update({"payload": payload, "status": status})

    handler = _FakeHandler()

    # apply must return 503 and NOT call _mark_action_failed
    captured.clear()
    handler._action_apply(proposal_id)
    assert captured["status"] == 503
    assert captured["error_code"] == "effect_runtime_unavailable"
    assert service.store.load(proposal_id)["status"] == "preview_ready"

    # snapshot must return 503
    captured.clear()
    handler._action_snapshot(proposal_id)
    assert captured["status"] == 503
    assert captured["error_code"] == "effect_runtime_unavailable"

    # list must return 503
    captured.clear()
    handler._action_list()
    assert captured["status"] == 503
    assert captured["error_code"] == "effect_runtime_unavailable"

    # transition (regenerate) must return 503
    captured.clear()
    handler._action_transition(proposal_id, "regenerate")
    assert captured["status"] == 503
    assert captured["error_code"] == "effect_runtime_unavailable"

    # cancel mutation path also maps runtime errors to 503
    monkeypatch.setattr(service, "cancel", _fail)
    captured.clear()
    handler._action_cancel(proposal_id)
    assert captured["status"] == 503
    assert captured["error_code"] == "effect_runtime_unavailable"


def test_ambiguous_response_is_never_mapped_to_503_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _make_service(tmp_path)
    proposal = service.store.create_preview(
        action_kind="todo.create",
        summary="Ambiguous response check",
        normalized_parameters={"goal_id": "g1", "text": "Check ambiguous"},
        context={"kind": "goal", "goal_id": "g1"},
        expected_state_fingerprint="b" * 64,
        permission_classification="workspace_write",
        validation_evidence=["synthetic test"],
        available_transitions=["apply", "cancel"],
        idempotency_key="ambiguous-rt-1",
    )
    proposal_id = str(proposal["proposal_id"])

    def _ambiguous(*args: object, **kwargs: object) -> object:
        raise EffectRuntimeResponseAmbiguous("chat.proposal.project_freshness", timeout=10.0)

    monkeypatch.setattr(proposal_freshness, "effect_runtime_result", _ambiguous)
    captured: dict[str, object] = {}

    class _FakeHandler(action_api.ChatActionRequestMixin):
        path = "/api/actions"
        server = SimpleNamespace(action_service=service, action_store=service.store)

        def _read_json(self) -> dict[str, object]:
            return {}

        def _send_error(self, message: str, *, status: int, error_code: str) -> None:
            captured.update({"message": message, "status": status, "error_code": error_code})

        def _send_json(self, payload: dict[str, object], *, status: int = 200) -> None:
            captured.update({"payload": payload, "status": status})

    handler = _FakeHandler()

    # snapshot / list / cancel must propagate EffectRuntimeResponseAmbiguous, NOT 503
    with pytest.raises(EffectRuntimeResponseAmbiguous):
        handler._action_snapshot(proposal_id)
    with pytest.raises(EffectRuntimeResponseAmbiguous):
        handler._action_list()
    orig_cancel = service.cancel
    monkeypatch.setattr(service, "cancel", _ambiguous)
    with pytest.raises(EffectRuntimeResponseAmbiguous):
        handler._action_cancel(proposal_id)
    monkeypatch.setattr(service, "cancel", orig_cancel)

    # apply must hit the durable 424 failure path and mark failed, NEVER 503
    handler._action_apply(proposal_id)
    assert captured["status"] == 424
    assert captured["payload"]["error_code"] == "canonical_action_failed"
    assert service.store.load(proposal_id)["status"] == "failed"

    # preview must NOT return 503 (keeps origin/main 400 action_preview_failed)
    monkeypatch.setattr(action_normalization, "effect_runtime_result", _ambiguous)
    captured.clear()

    class _PreviewHandler(_FakeHandler):
        def _read_json(self) -> dict[str, object]:
            return {
                "action_kind": "agent.bind",
                "summary": "Bind",
                "idempotency_key": "ambiguous-preview-1",
                "context": {"kind": "goal", "goal_id": "g1"},
                "normalized_parameters": {"goal_id": "g1", "agent_id": "a1"},
            }

    _PreviewHandler()._action_preview()
    assert captured["status"] == 400
    assert captured["error_code"] == "action_preview_failed"


def test_opus_p2_1_text_and_repr_preserve_exact_python_numbers(tmp_path: Path) -> None:
    service = _make_service(tmp_path)

    todo_float = service._normalize("todo.create", {"goal_id": "g1", "text": 10.0})
    assert todo_float["text"] == "10.0"

    todo_big = service._normalize("todo.create", {"goal_id": "g1", "text": 9007199254740993})
    assert todo_big["text"] == "9007199254740993"

    nested = {"amount": 10.0, "neg": -0.0, "big": 9007199254740993, "items": [2.0, 9007199254740995]}
    msg = service._normalize(
        "run.correct",
        {"goal_id": "g1", "session_id": "s1", "message": nested},
    )
    assert msg["message"] == str(nested)

    updated = service._normalize(
        "todo.update",
        {"goal_id": "g1", "todo_id": "todo_1", "operation": "edit", "note": [10.0, -0.0, 9007199254740993]},
    )
    assert updated["note"] == str([10.0, -0.0, 9007199254740993])

    goal_upd = service._normalize(
        "goal.update",
        {"goal_id": "g1", "objective": {"v": 10.0, "big": 9007199254740993}},
    )
    assert goal_upd["objective"] == str({"v": 10.0, "big": 9007199254740993})

    mon = service._normalize(
        "monitor.create",
        {
            "goal_id": "g1",
            "agent_id": "a1",
            "target": 10.0,
            "target_key": "k1",
            "cadence": "1h",
            "timezone": "UTC",
        },
    )
    assert mon["target"] == "10.0"

    gate = service._normalize(
        "gate.resolve",
        {"goal_id": "g1", "todo_id": "todo_1", "decision": "approve", "note": 9007199254740993},
    )
    assert gate["note"] == "9007199254740993"


def test_opus_p2_2_single_proposal_with_over_5mib_payload_stays_compact(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    huge_payload = {"blob": "y" * (5 * 1024 * 1024 + 1024)}
    proposal = {
        "proposal_id": "p-huge-single",
        "status": "preview_ready",
        "action_kind": "operation.execute",
        "created_at": "2026-12-26T00:00:00Z",
        "context": {"goal_id": "g-1", "expires_at": "2099-01-01T00:00:00Z"},
        "normalized_parameters": {"goal_id": "g-1", "payload": huge_payload},
    }
    observed_sizes: list[int] = []
    real_effect = proposal_freshness.effect_runtime_result

    def _spy(method: str, payload: dict[str, object]) -> object:
        observed_sizes.append(len(json.dumps(payload, separators=(",", ":")).encode("utf-8")))
        return real_effect(method, payload)

    monkeypatch.setattr(proposal_freshness, "effect_runtime_result", _spy)
    host = SimpleNamespace(store=SimpleNamespace(list=lambda **kwargs: [proposal]))
    projected = proposal_freshness.list_proposals_with_freshness(
        host,
        goal_id=None,
        context_kind=None,
        status=None,
        project_recovery=lambda p: p,
    )
    assert len(observed_sizes) == 1
    assert observed_sizes[0] < 4096
    assert len(projected) == 1
    assert projected[0]["status"] == "preview_ready"
    assert projected[0]["normalized_parameters"]["payload"]["blob"] == huge_payload["blob"]


def test_opus_p2_3_remaining_ts_as_const_sets_match_python_definitions() -> None:
    from loopx.control_plane.todos.contract import (
        TODO_DECISION_OUTCOME_VALUES,
        TODO_STATUS_DONE,
        TODO_STATUS_VALUES,
    )

    ts_path = (
        Path(__file__).resolve().parents[1]
        / "loopx/control_plane/collaboration/chat_action_normalization.ts"
    )
    source = ts_path.read_text(encoding="utf-8")

    def _extract(name: str) -> set[str]:
        match = re.search(rf"export const {name} = \[(.*?)\] as const;", source, re.S)
        assert match is not None, f"missing {name}"
        return set(re.findall(r'"([^"]+)"', match.group(1)))

    assert _extract("TODO_UPDATE_STATUS_VALUES") == set(TODO_STATUS_VALUES) - {TODO_STATUS_DONE}
    assert _extract("GATE_DECISION_VALUES") == set(TODO_DECISION_OUTCOME_VALUES) | {"defer"}
    assert _extract("GOAL_LIFECYCLE_OPERATION_VALUES") == {"stop", "resume", "delete"}
    assert _extract("PR_MERGE_METHOD_VALUES") == {"squash", "merge", "rebase"}
    assert _extract("TODO_UPDATE_ROLE_VALUES") == {"agent", "user"}
    assert _extract("HEARTBEAT_OPERATION_VALUES") == {"bind", "edit", "pause", "resume", "stop"}
    assert _extract("MONITOR_UPDATE_OPERATION_VALUES") == {"pause", "resume", "stop", "run_now", "edit"}
    assert _extract("TODO_UPDATE_OPERATION_VALUES") == {
        "edit", "reassign", "block", "defer", "complete", "supersede", "successor", "archive",
    }
