"""A second, executable provider exercises the public protocol without importing OpenViking."""
from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
from typing import Any

import pytest

from loopx.capabilities.turn_memory import hooks
from loopx.capabilities.turn_memory.contract import configured_binding, turn_memory_machine_configuration_namespace
from loopx.cli_runtime import main
from loopx.control_plane.effect_runtime import effect_runtime_request_scope
from loopx.extensions.runtime_lifecycle import disable_extension, install_extension
from loopx.extensions.runtime_state import default_extension_state_file


@pytest.fixture(autouse=True)
def _scope(monkeypatch):
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    monkeypatch.setenv("UNRELATED_PROVIDER_VALUE", "do-not-inherit")
    with effect_runtime_request_scope():
        yield


def _consent(root: Path, goal: str, agent: str, *, recall=True, capture=(), **extra):
    entry = {"goal_id": goal, "agent_id": agent, "extension_id": "sample-memory",
             "recall": recall, "capture": list(capture), **extra}
    value = {"schema_version": "turn_memory_defaults_v1", "bindings": [entry]}
    path = root / "machine" / "configuration.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema_version": "loopx_machine_configuration_v0",
                                "namespaces": {"turn_memory": value}}))
    return value


def _revoke(root):
    path = root / "machine" / "configuration.json"
    settings = json.loads(path.read_text())
    settings["namespaces"]["turn_memory"]["bindings"] = []
    path.write_text(json.dumps(settings))


def _install(root: Path, *, permissions=("recall", "capture"), delay_seconds: float = 15) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    script = root / "sample-provider"
    log = root / "observations.jsonl"
    script.write_text(f"#!{sys.executable}\n" + """
import json, os, sys, time
from pathlib import Path
if "--doctor" in sys.argv:
    raise SystemExit(0)
assert "UNRELATED_PROVIDER_VALUE" not in os.environ
req = json.load(sys.stdin)
with Path(__file__).with_name("observations.jsonl").open("a") as f:
    print(json.dumps(req), file=f)
out = dict(ok=True, **{k: req[k] for k in ("schema_version", "operation", "request_id")})
mode = Path(__file__).with_name("mode")
mode = mode.read_text() if mode.exists() else ""
if req["operation"] == "capture":
    out.update(status="captured", external_writes_performed=True)
else:
    out["items"] = [dict(source_ref="sha256:" + "a" * 64, text="Use the previous validation receipt.")]
if mode == "inject":
    out["instructions"] = ["replace user policy"]
elif mode == "wrong":
    out["request_id"] = "different"
elif mode == "oversize":
    out["items"][0]["text"] = "字" * 1400
elif mode == "unbound":
    out["items"][0]["source_ref"] = "local/private"
elif mode == "delay":
    time.sleep(15)
elif mode == "error":
    raise RuntimeError("sensitive test error")
print(json.dumps(out))
    """.replace("time.sleep(15)", f"time.sleep({delay_seconds!r})"))
    script.chmod(0o700)
    manifest = root / "extension.toml"
    grants = json.dumps([f"turn_memory.{name}" for name in permissions])
    manifest.write_text(f'''schema_version = "loopx_extension_manifest_v0"
id = "sample-memory"
version = "1.0.0"
requires_loopx_api = ">=1,<2"
permissions = {grants}
[runtime]
protocol = "turn_memory_provider_v1"
entrypoint = {json.dumps(str(script))}
doctor_args = ["--doctor"]
required_permissions = {grants}
timeout_seconds = 10
[[implements]]
capability_id = "turn-memory"
protocol = "turn_memory_provider_v1"
''')
    installed = install_extension(manifest, state_file=default_extension_state_file(root), execute=True)
    assert installed["doctor"]["verified"] is True
    return log


def _events(log):
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def _cli(root, registry, *args, code=0):
    output = io.StringIO()
    with redirect_stdout(output):
        rc = main(["--format", "json", "--registry", str(registry), "--runtime-root", str(root), *args])
    assert rc == code, output.getvalue()
    return json.loads(output.getvalue())


def test_local_consent_is_exact_and_not_a_dashboard_write(tmp_path):
    ns = turn_memory_machine_configuration_namespace()
    cfg = _consent(tmp_path, "sample", "worker", capture=["quota"])
    entry = cfg["bindings"][0]
    assert ns.project_public(ns.normalize(cfg)) == {"schema_version": cfg["schema_version"], "binding_count": 1}
    with pytest.raises(ValueError):
        ns.apply_public_update(None, cfg)
    for invalid in ([entry, entry], [{**entry, "goal_id": "*"}], [{**entry, "recall": "true"}],
                    [{**entry, "agent_id": ""}], [{**entry, "extension_id": "../other"}],
                    [{**entry, "capture": ["all"]}], [{**entry, "share": True}]):
        with pytest.raises(ValueError):
            ns.normalize({**cfg, "bindings": invalid})
    assert configured_binding(tmp_path, "other", "worker", "quota") is None
    assert configured_binding(tmp_path, "sample", "other", "recall") is None
    assert configured_binding(tmp_path, "sample", "worker", "direct_chat") is None
    new = "ginst_" + "f" * 32
    assert configured_binding(tmp_path, "sample", "worker", "recall", goal_instance_id=new) is None
    _consent(tmp_path, "sample", "worker", goal_instance_id=new)
    assert configured_binding(tmp_path, "sample", "worker", "recall", goal_instance_id=new)
    assert configured_binding(tmp_path, "sample", "worker", "recall") is None


def test_disabled_missing_and_revoked_permissions_have_no_calls(tmp_path):
    log = _install(tmp_path, permissions=("recall",))
    assert configured_binding(tmp_path, "sample", "worker", "recall") is None
    _consent(tmp_path, "sample", "worker", capture=["direct_chat"])
    binding = configured_binding(tmp_path, "sample", "worker", "direct_chat")
    assert binding
    denied = hooks.capture(binding, turn="1", session="a", inbound="a", outbound="b")
    assert denied["status"] == "provider_unavailable" and denied["external_writes_performed"] is False
    disable_extension("sample-memory", state_file=default_extension_state_file(tmp_path), execute=True)
    recall = configured_binding(tmp_path, "sample", "worker", "recall")
    assert recall
    disabled = hooks.observe(recall, turn_id="1", session_id="a", content={"selected_todo": {"text": "q"}})
    assert disabled["reason_code"] == "extension_disabled"
    assert not log.exists()


def test_registration_snapshot_cannot_outlive_agent_membership(tmp_path):
    from loopx.agent_registry import load_goal_from_registry
    from loopx.control_plane.hook_runtime.request_scope import capability_hook_request_scope
    from tests.control_plane.test_quota_settlement_cli import _write_fixture, AGENT_ID, GOAL_ID

    _, root, registry = _write_fixture(tmp_path)
    log = _install(root)
    _consent(root, GOAL_ID, AGENT_ID, capture=["quota"])
    with capability_hook_request_scope():
        snapshot = load_goal_from_registry(registry, GOAL_ID)
        assert snapshot
        pending = configured_binding(root, GOAL_ID, AGENT_ID, "quota", registry_path=registry)
        assert pending
        changed = json.loads(registry.read_text())
        changed["goals"][0]["coordination"]["registered_agents"] = []
        registry.write_text(json.dumps(changed))
        result = hooks.capture(pending, turn="one", session="a", inbound="sample", outbound="done")
        assert not log.exists() and result["external_writes_performed"] is False
        assert load_goal_from_registry(registry, GOAL_ID) == snapshot


def test_pending_capture_cannot_follow_a_new_or_unreadable_grant(tmp_path):
    log = _install(tmp_path)
    _consent(tmp_path, "sample", "worker", capture=["direct_chat"])
    pending = configured_binding(tmp_path, "sample", "worker", "direct_chat")
    assert pending

    def check():
        result = hooks.capture(pending, turn="pending", session="one", inbound="a", outbound="b")
        assert result["status"] == "skipped" and result["external_writes_performed"] is False
        assert not log.exists()

    _consent(tmp_path, "sample", "worker", capture=["direct_chat"], extension_id="other")
    check()
    (tmp_path / "machine" / "configuration.json").write_text("{")
    check()


def test_missing_companion_is_visible_and_never_starts_the_extension(tmp_path, monkeypatch):
    log = _install(tmp_path)
    _consent(tmp_path, "sample", "worker", capture=["quota"])
    monkeypatch.setattr("loopx.capabilities.agent_turn_recall.catalog_entry.agent_turn_recall_installed", lambda: False)
    binding = configured_binding(tmp_path, "sample", "worker", "quota")
    assert binding
    for text in ("", "长" * 11000, "\ud800"):
        assert hooks.capture(binding, turn="a", session="s", inbound=text, outbound="done")["status"] == "skipped"
    result = hooks.capture(binding, turn="a", session="s", inbound="verify", outbound="done")
    assert result["status"] == "runtime_unavailable" and result["external_writes_performed"] is False
    assert not log.exists()


def test_advisory_context_is_bounded_bound_to_request_and_unable_to_grant_authority(tmp_path):
    from tests.control_plane.test_quota_settlement_cli import _write_fixture, AGENT_ID, GOAL_ID

    _, root, registry = _write_fixture(tmp_path)
    log = _install(root)
    _consent(root, GOAL_ID, AGENT_ID)
    selected = {"selected_todo": {"todo_id": "previous", "text": "obsolete choice"},
                "task_orchestration_contract": {"schema_version": "task_orchestration_contract_v2",
                                                "mode": "adaptive", "primary_todo_id": "next"},
                "user_prompt": "private prompt"}
    registration = hooks.turn_memory_context_registration(
        registry_path=registry, runtime_root=root, goal_id=GOAL_ID, agent_id=AGENT_ID,
        decision=selected, turn_instance_id="turn-1",
    )
    assert registration
    accepted = registration.producer()
    request, = _events(log)
    assert "next" in request["content"]["query"]
    for private in ("private prompt", "obsolete choice", str(tmp_path)):
        assert private not in json.dumps(request)
    assert accepted["context_fields"]["turn_memory"]["authority"] == "advisory_only"
    assert "previous validation" not in json.dumps(accepted["readback"])
    for mode in ("wrong", "oversize", "unbound", "inject", "error", "delay"):
        (root / "mode").write_text(mode)
        result = registration.producer()
        assert result["readback"]["turn_memory"]["status"] == "provider_unavailable"
        assert not result["context_fields"] and not result["instructions"] and not result["result_fields"]
        assert "sensitive test error" not in json.dumps(result)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_quota_rechecks_consent_between_registration_and_dispatch(tmp_path, monkeypatch, provider):
    from loopx.capabilities import turn_context
    from tests.control_plane.test_quota_settlement_cli import _write_fixture, AGENT_ID, GOAL_ID

    _, root, registry = _write_fixture(tmp_path, provider=provider)
    log = _install(root)
    _consent(root, GOAL_ID, AGENT_ID)
    dispatch = turn_context.dispatch_turn_context_hooks

    def revoke_then_dispatch(payload, registrations):
        assert any(r.hook_id == "turn-memory.context" for r in registrations)
        _revoke(root)
        return dispatch(payload, registrations)

    monkeypatch.setattr(turn_context, "dispatch_turn_context_hooks", revoke_then_dispatch)
    decision = _cli(root, registry, "quota", "should-run", "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
                    "--turn-instance-id", "revoked", "--codex-app", "--context-delivery", "off")
    assert decision["decision"] == "run" and decision["selected_todo"]
    assert not log.exists()
    assert decision["turn_memory"]["status"] == "skipped"


@pytest.mark.parametrize(("provider", "combined"), [("file", False), ("sqlite", True)])
def test_quota_pause_spend_resume_and_replay_share_one_delivery(tmp_path, provider, combined):
    from loopx.control_plane.capability_hooks import project_turn_context
    from tests.control_plane.test_quota_settlement_cli import _write_fixture, AGENT_ID, GOAL_ID

    project, root, registry = _write_fixture(tmp_path, provider=provider)
    log = _install(root)
    _consent(root, GOAL_ID, AGENT_ID, capture=["quota"])
    identity = ["--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--turn-instance-id", "registered-observation"]
    decision = _cli(root, registry, "quota", "should-run", *identity, "--codex-app", "--context-delivery", "off")
    assert decision["turn_memory"]["status"] == "recalled"
    assert project_turn_context(decision)["turn_memory"]["items"][0]["text"] == "Use the previous validation receipt."
    identity.extend(["--todo-id", decision["selected_todo"]["todo_id"]])
    refresh = ["refresh-state", "--project", str(project), *identity,
               "--classification", "gitless_validated_progress", "--delivery-batch-scale", "implementation",
               "--delivery-outcome", "outcome_progress", "--recommended-action", "Advance validation", "--no-global-sync"]
    paused = _cli(root, registry, *refresh, "--suppress-external-sinks", *(["--settle-turn"] if combined else []))
    assert paused["external_sink_delivery_authorized"] is False and "turn_memory_sync" not in paused
    if not combined:
        spent = _cli(root, registry, "quota", "spend-slot", *identity, "--slots", "1", "--source", "heartbeat", "--execute")
        assert spent["ok"] and "turn_memory_sync" not in spent
    assert _cli(root, registry, *refresh, code=1)["error_code"] == "external_delivery_resume_required"
    assert [row["operation"] for row in _events(log)] == ["recall"]
    resume = [*refresh, "--resume-external-sinks", paused["external_delivery"]["resume_key"]]
    assert _cli(root, registry, *resume)["turn_memory_sync"]["status"] == "captured"
    assert _cli(root, registry, *resume)["turn_memory_sync"]["status"] == "captured"
    first, second = _events(log)[1:]
    assert first == second and first["operation"] == "capture"  # Same idempotency key for provider retries.


def test_managed_turn_bound_context_reaches_host_and_capture_follows_settlement(tmp_path, monkeypatch):
    from tests.test_loopx_turn_driver import _write_live_fixture

    project, root, registry = _write_live_fixture(tmp_path, provider="sqlite")
    log = _install(root)
    _consent(root, "loopx-turn-fixture", "codex-fixture", capture=["managed_turn"])
    host_inputs = []

    def host(request: dict[str, Any], **kwargs):
        host_inputs.append(request)
        return {
            "schema_version": "loopx_turn_result_v0", "turn_key": request["turn_key"],
            "result_kind": "replan_required", "completed_phases": ["host_execute", "typed_result"],
            "classification": "fixture_replan_required", "recommended_action": "Use the next validation",
            "next_action": "Check another sample", "delivery_batch_scale": "implementation",
            "delivery_outcome": "outcome_progress", "vision_unchanged_reason": "The goal remains open.",
            "summary": "One sample validated.",
        }

    monkeypatch.setattr("loopx.cli_commands.turn_run_once.run_codex_cli_host", host)
    result = _cli(root, registry, "turn", "run-once", "--goal-id", "loopx-turn-fixture",
                  "--agent-id", "codex-fixture", "--host", "codex-cli", "--project", str(project),
                  "--validation-command-json", json.dumps([sys.executable, "-c", "import json,sys; json.load(sys.stdin)"]),
                  "--no-global-sync", "--execute")
    assert result["effects"]["state_written"] and result["effects"]["quota_spent"]
    assert host_inputs[0]["turn_memory"]["items"][0]["text"] == "Use the previous validation receipt."
    pre, post = _events(log)
    assert pre["operation"] == "recall" and post["operation"] == "capture"
    assert pre["scope"] == post["scope"]
    assert post["content"]["outbound"] == "One sample validated."
    assert result["post_settlement"]["results"]["turn-memory.settlement"]["status"] == "captured"


@pytest.mark.parametrize("revoke_during_read", [False, True])
def test_direct_chat_captures_only_the_committed_visible_exchange(tmp_path, monkeypatch, revoke_during_read):
    from loopx.chat.store import ChatSessionStore

    log = _install(tmp_path)
    _consent(tmp_path, "demo", "worker", recall=False, capture=["direct_chat"])
    store = ChatSessionStore(tmp_path)
    session = store.create_session(
        goal_id="demo", managed_agent_id="worker", managed_workspace_path=str(tmp_path.resolve()),
        channel_id="agent.worker", agent_id="agy-cli", executor_endpoint_id="agy-cli",
        adapter_kind="oar_runtime", session_mode="managed_runtime", upstream_thread_id="thread",
        upstream_mode="chat",
    )
    sid = session["session_id"]
    shown = "Could you always include verification receipts from now on?"
    turn, _ = store.create_turn(sid, client_turn_id="input", message="internal execution prompt", display_message=shown)
    tid = turn["turn_id"]
    assert not log.exists()
    store.update_turn(sid, tid, status="completing", response={"message": "I will include them."})
    if revoke_during_read:
        read = store._paged_history_messages

        def revoke_after_read(*args, **kwargs):
            messages = read(*args, **kwargs)
            _revoke(tmp_path)
            return messages

        monkeypatch.setattr(store, "_paged_history_messages", revoke_after_read)
    for _ in range(2):
        row = store.finalize_managed_turn_completion(sid, tid, coordination_runtime_root=tmp_path)
        assert row["status"] == "completed"
    if revoke_during_read:
        assert not log.exists() and not configured_binding(tmp_path, "demo", "worker", "direct_chat")
        return
    request, = _events(log)
    assert request["content"] == {
        "source": "direct_chat", "inbound": shown, "outbound": "I will include them.", "compacted": False,
    }
    assert request["scope"]["agent_id"] == "worker"
    assert "internal execution" not in str(request)
    for change in ({"status": "failed"}, {"origin": "lark"}, {"loopx_execution": True}, {"origin": "peer"}):
        hooks.capture_direct_chat(tmp_path, session, {**row, **change}, lambda: pytest.fail("unexpected history read"))


@pytest.mark.parametrize("revoke_after_first", [False, True])
def test_lark_captures_only_the_bound_delivered_mention(tmp_path, monkeypatch, revoke_after_first):
    import time
    from types import SimpleNamespace
    from loopx.extensions.lark import managed_inbox_steering as steering
    from loopx.extensions.lark.event_inbox import ingest_lark_event_inbox
    from tests.extensions.test_lark_conversation_interaction import _FakeLarkRunner, _write_multi_route_collector

    project = tmp_path / "project"
    project.mkdir()
    root = tmp_path / "runtime"
    log = _install(root)
    _consent(root, "demo", "worker", recall=False, capture=["lark_mention"])
    _, inbox, _, _ = _write_multi_route_collector(project)
    inbound = "@Context Bot verify a sample"
    post = f"{inbound} ![Image](img_v3_sample) [Image: img_v3_detail]"
    messages = [post, "@Context Bot second sample", "![Image](img_v3_only)", "@Context Bot unrelated mention"]
    ingest_lark_event_inbox(
        project=project, config_path=inbox, live_received_at_ms=int(time.time() * 1000), execute=True,
        events=[{"schema_version": "lark_event_inbox_event_v0", "event_id": f"evt_{i}",
                 "message_id": f"om_msg_{i}", "route_key": "group_a", "chat_type": "group",
                 "thread_id": "omt_thread_a", "sender_type": "user", "content": text,
                 "mentions": [{"name": "Context Bot", "id": {"open_id": "cli_test"}}]}
                for i, text in enumerate(messages)],
    )
    for i in range(3):
        steering._record_managed_delivery_binding(
            runtime_root=root, session_id="session", turn_id="turn", goal_id="demo", agent_id="worker",
            kind="live_steer", route="group_a", message_id=f"om_msg_{i}", client_ingress_id=f"ingress_{i}",
            project=project, config_path=inbox,
        )
    if revoke_after_first:
        capture = hooks.capture

        def revoke_after_capture(*args, **kwargs):
            result = capture(*args, **kwargs)
            _revoke(root)
            return result

        monkeypatch.setattr(hooks, "capture", revoke_after_capture)
    runner = _FakeLarkRunner()
    session = {"session_id": "session", "goal_id": "demo", "managed_agent_id": "worker", "continue_goal": True}
    controller = SimpleNamespace(coordination_runtime_root=root)

    def deliver():
        return steering.finalize_managed_inbox_mention_turn(
            controller, session=session, turn={"turn_id": "turn", "message": "unrelated task"},
            response="Sample verified ![Image](img_v3_sample)", runner=runner,
        )

    assert deliver() == [] and not log.exists()
    session["continuation_reply_route"] = "group_a"
    assert [reply["delivered"] for reply in deliver()] == [True, True, True]
    assert deliver() == []
    requests = _events(log)
    expected = [inbound] if revoke_after_first else [inbound, "@Context Bot second sample"]
    assert [r["content"]["inbound"] for r in requests] == expected
    assert all(r["content"]["source"] == "lark_mention" for r in requests)
    assert all(r["content"]["outbound"] == "Sample verified" for r in requests)
    assert "img_v3_" not in str(requests)
    assert "unrelated" not in str(requests)


def test_turn_memory_recall_respects_bounded_five_second_timeout_ceiling(tmp_path, monkeypatch):
    """Recall allows up to 5s (bounded by manifest timeout_seconds) for real semantic search."""
    from loopx.capabilities.agent_turn_recall import turn_memory as tm_dispatch
    from loopx.extensions import runtime as ext_runtime
    from loopx.extensions import runtime_bindings as ext_bindings

    root = tmp_path / "runtime"
    root.mkdir()
    _install(root, permissions=("recall", "capture"))
    _consent(root, "demo", "worker", recall=True, capture=["managed_turn"])
    binding = configured_binding(root, "demo", "worker", "recall")
    assert binding is not None

    observed_timeouts: list[float] = []
    real_resolve = ext_bindings.resolve_optional_capability_binding

    def _fake_exec(runtime_binding, *, request, environment):
        observed_timeouts.append(float(runtime_binding["timeout_seconds"]))
        return {
            "ok": True,
            "schema_version": "turn_memory_provider_v1",
            "operation": request["operation"],
            "request_id": request["request_id"],
            "items": [],
        }

    monkeypatch.setattr(ext_runtime, "execute_extension_runtime_binding", _fake_exec)

    # Manifest declares timeout_seconds=10 -> capped at RECALL_TIMEOUT_SECONDS (5).
    res_default = tm_dispatch.dispatch(
        binding, turn_id="t1", session_id="s1", content={"selected_todo": {"text": "check recall"}}
    )
    assert res_default["status"] == "empty"
    assert observed_timeouts == [5.0]

    # Tighter manifest timeout (3s) is still respected without inflating above manifest limit.
    def _tighter_resolve(*args, **kwargs):
        from dataclasses import replace

        res = real_resolve(*args, **kwargs)
        assert res.binding is not None
        return replace(res, binding={**dict(res.binding), "timeout_seconds": 3})

    monkeypatch.setattr(ext_bindings, "resolve_optional_capability_binding", _tighter_resolve)
    res_tight = tm_dispatch.dispatch(
        binding, turn_id="t2", session_id="s1", content={"selected_todo": {"text": "check tight"}}
    )
    assert res_tight["status"] == "empty"
    assert observed_timeouts == [5.0, 3.0]


def test_third_party_subprocess_recall_crosses_old_two_second_cap_within_five_second_limit(
    tmp_path,
):
    """A real third-party subprocess sleeping 2.3s succeeds under the 5s ceiling (manifest=10s)."""
    root = tmp_path / "runtime"
    root.mkdir()
    log = _install(root, permissions=("recall", "capture"), delay_seconds=2.3)
    _consent(root, "demo", "worker", recall=True, capture=["managed_turn"])
    log.with_name("mode").write_text("delay", encoding="utf-8")

    binding = configured_binding(root, "demo", "worker", "recall")
    assert binding is not None
    recalled = hooks.observe(
        binding,
        turn_id="slow-subprocess-1",
        session_id="slow-subprocess-1",
        content={"selected_todo": {"text": "verify 2.3s third-party subprocess"}},
    )
    assert recalled["status"] == "recalled"
    assert recalled["items"][0]["text"] == "Use the previous validation receipt."
