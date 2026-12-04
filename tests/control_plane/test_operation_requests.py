"""Frozen request IO changes preparation, never native identity or approval."""

from datetime import datetime, timedelta, timezone
import hashlib
import json

import pytest

from urllib import error as urlerror
from urllib import request as urlrequest

from examples import operation_action_fixtures as fixtures
from loopx.control_plane.turn_driver.managed_operation_host import operation_tool_handler
from loopx.control_plane.turn_driver.codex_sessions import _store_codex_cli_session
from loopx.control_plane.turn_driver.oar_operation_host import _LoopbackOperationCallbackServer
from loopx.control_plane.turn_driver.operation_requests import (
    OperationRequestSource, operation_request_source,
)


def intent():
    value = fixtures.request(payload={"schema_version": "qualification_v0", "marker": "frozen-input"})
    terms = value["normalized_parameters"]
    terms.pop("executor")
    terms.update(domain="qualification", operation_kind="qualification.observe",
                 operation_schema="qualification_v0")
    terms["projection"]["simulated"] = False
    return value


def write_source(tmp_path, value):
    path = tmp_path / "request.json"
    path.write_text(json.dumps(value, ensure_ascii=False))
    return operation_request_source(path, hashlib.sha256(path.read_bytes()).hexdigest())


def setup(tmp_path, *, host="dsh", value=None, configured=True, transport=None):
    service, store = fixtures.service(tmp_path)
    lineage = {"goal_id": fixtures.GOAL_ID, "agent_id": "finance-fixture-agent", "todo_id": "todo-managed"}
    _store_codex_cli_session(store.root.parent.parent, lineage=lineage, host=host,
        session_id="owned-dsh", operation_transport=transport, operation_profile_digest="d" * 64,
        operation_model="fixture-model", operation_reasoning_effort="high")
    source = write_source(tmp_path, intent() if value is None else value)
    turn = {"turn_key": "sha256:" + "a" * 64, "goal_ref": {"instance": "one"}}
    bound = source.bind(turn, lineage=lineage, session_id="owned-dsh", profile_digest="d" * 64)
    handler = operation_tool_handler(runtime_root=store.root.parent.parent,
        registry_path=service.registry_path, lineage=lineage, session_id="owned-dsh",
        profile_digest="d" * 64, model="fixture-model", reasoning_effort="high",
        host=host, frozen_request=bound if configured else None)
    native = {"thread_id": "owned-dsh", "host_turn_id": "native-turn"}
    return store, source, bound, handler, native, turn, lineage


@pytest.mark.parametrize("host", ["codex-cli", "dsh"])
def test_ref_prepares_exact_terms_once_without_approval_and_survives_lost_ack(tmp_path, host):
    store, source, bound, handler, native, *_ = setup(tmp_path, host=host)
    before = source.path.read_bytes()
    context = handler("loopx_operation", {"action": "context"}, native)
    assert context["prepared_request"] == {"ref": bound.ref}
    assert str(source.path) not in json.dumps(context)
    assert "frozen-input" not in json.dumps(context)
    args = {"action": "prepare", "request": context["prepared_request"]}
    first = handler("loopx_operation", args, native)
    assert first["ok"] and first["execution_allowed"] is False
    # Simulate a committed preview whose caller lost the response.
    second = handler("loopx_operation", args, {**native, "host_turn_id": "next-native-turn"})
    assert second["ok"] and second["proposal"]["proposal_id"] == first["proposal"]["proposal_id"]
    assert len(store.list(goal_id=fixtures.GOAL_ID)) == 1
    proposal = store.load(first["proposal"]["proposal_id"])
    assert proposal["operation"]["lifecycle_state"] == "awaiting_confirmation"
    assert proposal["operation"].get("confirmation") is None
    assert proposal["operation"].get("agent_handoff") is None
    assert proposal["normalized_parameters"]["payload"] == intent()["normalized_parameters"]["payload"]
    assert proposal["normalized_parameters"]["executor"]["session_id"] == "owned-dsh"
    refused = handler("loopx_operation", {"action": "consume",
        "proposal_id": proposal["proposal_id"], "consumption_id": "not-confirmed"}, native)
    assert refused.get("execution_allowed") is False
    assert source.path.read_bytes() == before


@pytest.mark.parametrize("shape", ["wrong_ref", "path", "extra", "inline"])
def test_model_cannot_replace_frozen_terms_or_select_a_file(tmp_path, shape):
    store, source, bound, handler, native, *_ = setup(tmp_path)
    values = {"wrong_ref": {"ref": "request-unknown"}, "path": {"ref": str(source.path)},
              "extra": {"ref": bound.ref, "path": str(source.path)}, "inline": intent()}
    result = handler("loopx_operation", {"action": "prepare", "request": values[shape]}, native)
    assert result == {"ok": False, "error": "operation_admission_rejected", "execution_allowed": False}
    assert store.list() == []


def test_content_tamper_after_context_is_refused_without_proposal(tmp_path):
    store, source, bound, handler, native, *_ = setup(tmp_path)
    handler("loopx_operation", {"action": "context"}, native)
    source.path.write_bytes(source.path.read_bytes() + b" ")
    result = handler("loopx_operation", {"action": "prepare", "request": {"ref": bound.ref}}, native)
    assert result.get("execution_allowed") is False and result["ok"] is False
    assert store.list() == []


@pytest.mark.parametrize("drift", ["goal", "agent", "todo", "session", "profile", "turn", "instance"])
def test_locator_from_another_native_scope_is_not_authority(tmp_path, drift):
    store, source, bound, handler, native, turn, lineage = setup(tmp_path)
    kwargs = {"lineage": dict(lineage), "session_id": "owned-dsh", "profile_digest": "d" * 64}
    turn = dict(turn)
    if drift in {"goal", "agent", "todo"}:
        kwargs["lineage"][drift + "_id"] = "other"
    elif drift in {"session", "profile"}:
        kwargs["session_id" if drift == "session" else "profile_digest"] = "other"
    else:
        turn["turn_key" if drift == "turn" else "goal_ref"] = "other"
    foreign = source.bind(turn, **kwargs)
    assert foreign.ref != bound.ref
    result = handler("loopx_operation", {"action": "prepare", "request": {"ref": foreign.ref}}, native)
    assert result["ok"] is False and store.list() == []


@pytest.mark.parametrize("drift", ["goal", "agent", "executor", "audience", "expired"])
def test_ref_reuses_canonical_prepare_subject_audience_and_expiry_gates(tmp_path, drift):
    value = intent()
    terms = value["normalized_parameters"]
    if drift in {"goal", "agent"}:
        terms[drift + "_id"] = "other"
    elif drift == "executor":
        terms["executor"] = {"session_id": "other"}
    elif drift == "audience":
        terms["source_route"] = {"host_surface": "codex-app", "thread_id": "other"}
    else:
        terms["expires_at"] = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    store, _, bound, handler, native, *_ = setup(tmp_path, value=value)
    result = handler("loopx_operation", {"action": "prepare", "request": {"ref": bound.ref}}, native)
    assert result["ok"] is False and store.list() == []


@pytest.mark.parametrize("host", ["codex-cli", "dsh"])
def test_unqualified_session_transport_cannot_prepare_an_operation(tmp_path, host):
    store, _, bound, handler, native, *_ = setup(
        tmp_path, host=host, transport="fixture-unqualified-transport",
    )
    context = handler("loopx_operation", {"action": "context"}, native)
    assert context["ok"] and context["prepared_request"] == {"ref": bound.ref}

    result = handler("loopx_operation", {"action": "prepare", "request": {"ref": bound.ref}}, native)
    assert result["ok"] is False and result["execution_allowed"] is False
    assert store.list() == []


def test_unconfigured_handler_preserves_inline_context_and_prepare(tmp_path):
    store, _, bound, handler, native, *_ = setup(tmp_path, configured=False)
    assert "prepared_request" not in handler("loopx_operation", {"action": "context"}, native)
    assert handler("loopx_operation", {"action": "prepare", "request": {"ref": bound.ref}}, native)["ok"] is False
    assert handler("loopx_operation", {"action": "prepare", "request": intent()}, native)["ok"] is True
    assert len(store.list()) == 1


def test_oar_loopback_callback_enforces_token_and_short_ref_resolution(tmp_path, monkeypatch):
    store, _, bound, handler, _, *_ = setup(tmp_path)
    resolved = []
    original = type(bound).resolve

    def observe(self, value):
        resolved.append(value)
        return original(self, value)

    monkeypatch.setattr(type(bound), "resolve", observe)
    args = {"action": "prepare", "request": {"ref": bound.ref}}

    def post(url: str, body: dict, header_value: str) -> dict:
        req = urlrequest.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"content-type": "application/json", "x-loopx-callback-token": header_value},
            method="POST",
        )
        with urlrequest.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))

    with _LoopbackOperationCallbackServer(handler) as callback:
        callback.set_native_context(thread_id="owned-dsh", host_turn_id="oar-turn-1")
        with pytest.raises(urlerror.HTTPError) as forbidden:
            post(callback.url, {"tool": "loopx_operation", "arguments": args}, "wrong-nonce")
        assert forbidden.value.code == 403
        assert resolved == [] and store.list() == []

        wrong = post(
            callback.url,
            {"tool": "loopx_operation", "arguments": {"action": "prepare", "request": {"ref": "changed"}}},
            callback.callback_auth,
        )
        assert wrong["ok"] is False and store.list() == []

        first = post(callback.url, {"tool": "loopx_operation", "arguments": args}, callback.callback_auth)
        assert first["ok"] and len(resolved) == 2  # wrong + valid attempt
        # Replay after a lost reply reuses canonical idempotency without duplicating proposals.
        second = post(callback.url, {"tool": "loopx_operation", "arguments": args}, callback.callback_auth)
        assert second["proposal"]["proposal_id"] == first["proposal"]["proposal_id"]
        assert len(store.list()) == 1


@pytest.mark.parametrize("raw", [b'[]', b'{"action_kind":"operation.execute"} }',
    b'{"action_kind":"operation.execute","x":NaN}',
    b'{"action_kind":"operation.execute","x":1e309}',
    b'{"action_kind":"operation.execute","x":1,"x":2}', b'x' * 262145])
def test_operator_file_requires_strict_bounded_json(tmp_path, raw):
    path = tmp_path / "request.json"
    path.write_bytes(raw)
    with pytest.raises(ValueError):
        operation_request_source(path, hashlib.sha256(raw).hexdigest())


@pytest.mark.parametrize("digest", [
    "", "a" * 63, "a" * 65, "A" * 64, "g" * 64,
    "sha256:" + "a" * 64, "a" * 64 + "\n", "\n" + "a" * 64,
    "a" * 64 + " ", " " + "a" * 64, b"a" * 64, 64,
])
def test_invalid_digest_shape_is_refused_before_frozen_file_io(tmp_path, monkeypatch, digest):
    monkeypatch.setattr(OperationRequestSource, "read",
        lambda *_: pytest.fail("invalid digest must not read the frozen file"))
    with pytest.raises(ValueError, match="requires an absolute file and SHA-256"):
        operation_request_source(tmp_path / "request.json", digest)


@pytest.mark.parametrize("path,digest", [(None, "a" * 64), ("relative.json", "a" * 64),
    ("/absent.json", None), ("/absent.json", "bad")])
def test_source_configuration_cannot_be_partial_or_model_selected(path, digest):
    from pathlib import Path
    with pytest.raises(ValueError):
        operation_request_source(Path(path) if path else None, digest)


def test_default_off_source_adds_no_context_or_profile():
    assert operation_request_source(None, None) is None


@pytest.mark.parametrize("drift", ["stopped", "recreated"])
def test_current_goal_lifetime_is_checked_before_frozen_request_io(tmp_path, drift, monkeypatch):
    from loopx.control_plane.goals.first_party_host_admission import FirstPartyHostGoalAdmission
    from loopx.control_plane.projects.registry_codec import source_session_registry_transaction
    from tests.control_plane.test_first_party_host_runtime import _source_registry, INSTANCE_A, INSTANCE_B

    store, _, bound, _, native, _, lineage = setup(tmp_path)
    registry = tmp_path / "source" / "registry.json"
    payload = _source_registry(INSTANCE_A)
    payload["common_runtime_root"] = str(tmp_path / "runtime")
    payload["goals"][0]["id"] = fixtures.GOAL_ID
    with source_session_registry_transaction(registry, operation="fixture_create", create=lambda: payload) as txn:
        txn.commit(payload)
    admission = FirstPartyHostGoalAdmission.for_plan(registry_path=registry,
        goal_id=fixtures.GOAL_ID, planned_goal_ref={"goal_id": fixtures.GOAL_ID, "goal_instance_id": INSTANCE_A})
    handler = operation_tool_handler(runtime_root=store.root.parent.parent,
        registry_path=tmp_path / "project/.loopx/registry.json", lineage=lineage,
        session_id="owned-dsh", profile_digest="d" * 64, model="fixture-model",
        reasoning_effort="high", host="dsh", frozen_request=bound, goal_admission=admission)
    assert handler("loopx_operation", {"action": "context"}, native)["ok"]
    from loopx.control_plane.goals.activation import build_goal_activation
    with source_session_registry_transaction(registry, operation="fixture_revoke") as txn:
        value = txn.payload_copy()
        if drift == "stopped":
            value["goals"][0]["activation"] = build_goal_activation(
                state="stopped", updated_at="2026-01-01T00:00:01Z", reason="fixture stopped",
            )
        else:
            value["goals"][0]["goal_instance_id"] = INSTANCE_B
        txn.commit(value)
    monkeypatch.setattr(type(bound), "resolve", lambda *_: pytest.fail("revoked Goal must not read frozen file"))
    assert handler("loopx_operation", {"action": "prepare", "request": {"ref": bound.ref}}, native)["ok"] is False
    assert store.list() == []


@pytest.mark.parametrize("transport,file_option,digest", [
    (False, "absolute", "a" * 64), (True, "absolute", None),
    (True, None, "a" * 64), (True, "relative", "a" * 64),
])
def test_cli_rejects_unbound_file_options_before_host_launch(tmp_path, capsys, transport, file_option, digest):
    from loopx.cli import main
    service, _ = fixtures.service(tmp_path)
    args = ["--registry", str(service.registry_path), "--runtime-root", str(tmp_path / "runtime"),
        "--format", "json", "turn", "run-once", "--goal-id", fixtures.GOAL_ID,
        "--agent-id", "finance-fixture-agent", "--host", "codex-cli", "--project", str(tmp_path / "project")]
    if transport:
        args += ["--codex-operation-tools"]
    if file_option:
        args += ["--operation-request-file", str(tmp_path / "missing.json") if file_option == "absolute" else "relative.json"]
    if digest:
        args += ["--operation-request-sha256", digest]
    assert main(args) != 0
    output = capsys.readouterr().out
    assert ("requires an owned operation transport" if not transport
            else "requires an absolute file and SHA-256") in output


def _managed_operation_turn_request() -> dict:
    from loopx.control_plane.quota.turn_envelope import turn_envelope_action_signature_document
    from loopx.control_plane.turn_driver.host_candidate import _canonical_hash

    envelope = {
        "schema_version": "loopx_turn_envelope_v0",
        "goal_id": fixtures.GOAL_ID,
        "agent_id": "finance-fixture-agent",
        "action": {
            "primary_action": "Synthetic no-effect operation qualification",
            "selected_todo": {
                "todo_id": "todo-managed",
                "text": "Qualify owned operation transport",
            },
        },
        "boundary": {"write_scope": [], "workspace_guard": {}},
        "required_reads": [],
    }
    digest = _canonical_hash(turn_envelope_action_signature_document(envelope))
    envelope["action_signature"] = {
        "source_hash": digest,
        "envelope_hash": digest,
        "matches": True,
    }
    return {
        "schema_version": "loopx_turn_host_request_v0",
        "turn_key": "sha256:" + "a" * 64,
        "turn_envelope": envelope,
        "session": {"action": "start_new"},
        "result_contract": {"completed_phases": ["host_execute", "typed_result"]},
    }


def test_codex_app_server_resolves_ref_and_freezes_profile_while_inline_remains_compatible(tmp_path):
    from test_codex_operation_host import FAKE_SERVER
    from loopx.control_plane.turn_driver.codex_operation_host import run_codex_operation_host

    request = _managed_operation_turn_request

    service, store = fixtures.service(tmp_path)
    source = write_source(tmp_path, intent())
    executable = tmp_path / "codex-fixture"
    server = FAKE_SERVER.replace(
        '        answer = {name: "" for name, schema in properties.items()',
        '        emit({"id": 52, "method": "item/tool/call", "params": {"threadId": thread, "turnId": turn, "tool": "loopx_operation", "arguments": {"action": "prepare", "request": result["prepared_request"]}}})\n'
        '    elif row.get("id") == 52:\n'
        '        prepared = json.loads(row["result"]["contentItems"][0]["text"])\n'
        '        assert prepared["ok"] and prepared["execution_allowed"] is False\n'
        '        answer = {name: "" for name, schema in properties.items()',
    )
    assert server != FAKE_SERVER
    executable.write_text(server)
    executable.chmod(0o700)
    options = dict(runtime_root=store.root.parent.parent, registry_path=service.registry_path,
        project=tmp_path / "project", codex_bin=str(executable), model="test-model", reasoning_effort="xhigh",
        timeout_seconds=5, operation_request_file=source.path, operation_request_sha256=source.sha256)
    first = run_codex_operation_host(request(), **options)
    assert first["result_kind"] == "wait" and len(store.list()) == 1
    assert store.list()[0]["operation"].get("confirmation") is None
    resumed = request()
    resumed["session"]["action"] = "resume"
    resumed["turn_key"] = "sha256:" + "b" * 64
    assert run_codex_operation_host(resumed, **options)["result_kind"] == "wait"
    assert len(store.list()) == 1
    for changed in [{"source_route": {"host_surface": "codex-app", "thread_id": "elsewhere"}},
                    {"operation_request_file": None, "operation_request_sha256": None}]:
        with pytest.raises(ValueError, match="profile changed"):
            run_codex_operation_host(resumed, **{**options, **changed})
    source.path.write_bytes(source.path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="content changed"):
        run_codex_operation_host(resumed, **options)


@pytest.mark.parametrize(("host", "transport", "other"), [
    ("dsh", "oar-dsh-operation-mcp-v0", "dsh-native-operation-tools-v0"),
    ("codex-cli", "oar-codex-operation-mcp-v0", "app-server-operation-tools-v0"),
])
def test_oar_session_resumes_only_its_recorded_operation_transport(tmp_path, host, transport, other):
    from loopx.control_plane.turn_driver.codex_sessions import _lineage, select_managed_operation_session

    request = _managed_operation_turn_request()
    options = dict(request=request, lineage=_lineage(request), host=host,
                   profile_digest="a" * 64, model="fixture-model", reasoning_effort="high")
    select_managed_operation_session(tmp_path, transport=transport, **options).store("owned-session")
    request["session"]["action"] = "resume"
    selected = select_managed_operation_session(tmp_path, transport=transport, **options)
    assert selected.binding["session_id"] == "owned-session"
    with pytest.raises(ValueError, match="profile changed"):
        select_managed_operation_session(tmp_path, transport=other, **options)


@pytest.mark.parametrize("returned_id", ["replacement-session", None])
def test_oar_refuses_missing_or_replaced_native_session_before_prompt(tmp_path, returned_id):
    from loopx.control_plane.turn_driver.oar_operation_host import run_oar_operation_host

    class Client:
        native_id = "original-session"

        def __init__(self):
            self.prompts = []
            self.closed = []

        def open_session(self, params):
            if self.prompts:
                assert params["resume"] == "original-session"
            return {"session_key": "fixture-key", "native_session_id": self.native_id}

        def prompt(self, params, *, timeout):
            assert params["grant"]["allowWrite"] is False
            self.prompts.append(params["sessionKey"])
            return {"kind": "ended", "outcome": {"kind": "completed"}, "text": "{}"}

        def close_session(self, key):
            self.closed.append(key)

    service, store = fixtures.service(tmp_path)
    client = Client()
    request = _managed_operation_turn_request()
    options = dict(host="dsh", runtime_id="scripted", runtime_root=store.root.parent.parent,
                   registry_path=service.registry_path, project=tmp_path / "project",
                   dsh_home=tmp_path / "dsh", max_tokens=64, provider="deepseek-official",
                   model="fixture-model", reasoning_effort="high", oar_client=client, sandbox="workspace-write")
    run_oar_operation_host(request, **options)
    request["session"]["action"] = "resume"
    client.native_id = returned_id
    with pytest.raises(ValueError, match="selected native operation session"):
        run_oar_operation_host(request, **options)
    assert client.prompts == ["fixture-key"]
    assert client.closed == ["fixture-key", "fixture-key"]


@pytest.mark.parametrize("host", ["dsh", "codex-cli"])
def test_oar_closes_opened_session_when_another_writer_wins_initialization(tmp_path, host):
    from unittest.mock import Mock

    from loopx.control_plane.turn_driver.codex_sessions import _lineage, load_codex_cli_session
    from loopx.control_plane.turn_driver.oar_operation_host import run_oar_operation_host
    from loopx.hosts.oar_client import OarSessionClient

    service, store = fixtures.service(tmp_path)
    runtime = store.root.parent.parent
    request = _managed_operation_turn_request()
    lineage = _lineage(request)
    client = Mock(spec=OarSessionClient)

    def open_then_replace(params):
        _store_codex_cli_session(runtime, lineage=lineage, host=host, session_id="winner")
        return {"session_key": "owned-handle", "native_session_id": "new-session"}

    client.open_session.side_effect = open_then_replace
    with pytest.raises(ValueError, match="binding changed during"):
        run_oar_operation_host(
            request, host=host, runtime_id="scripted" if host == "dsh" else "codex",
            runtime_root=runtime, registry_path=service.registry_path, project=tmp_path,
            dsh_home=tmp_path / "dsh", max_tokens=256, provider="fixture-provider",
            model="fixture-model", reasoning_effort="high", oar_client=client,
        )

    client.close_session.assert_called_once_with("owned-handle")
    client.prompt.assert_not_called()
    assert load_codex_cli_session(runtime, lineage=lineage, host=host)["session_id"] == "winner"
