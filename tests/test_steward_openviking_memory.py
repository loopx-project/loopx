from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from loopx.capabilities.machine_configuration.store import machine_configuration_store_path
from loopx.capabilities.native_chat.codex_context import process_environment
from loopx.capabilities.native_chat.external_conversations import ChatExternalConversations
from loopx.capabilities.steward_memory.runtime import (
    clear_steward_memory_cache,
    commit_steward_memory_after_turn,
    recall_steward_memory_for_turn,
)
from loopx.chat import CHAT_REVIEW_CLOSE_TAG, CHAT_REVIEW_OPEN_TAG, parse_agent_response


STEWARD_CTX = {
    "kind": "bound_steward",
    "binding_id": "111111111111111111111111",
    "project_ref": "222222222222222222222222",
    "workspace_path": "/tmp/steward-workspace",
    "source_ref": "333333333333333333333333",
    "provider_ref": "444444444444444444444444",
    "operator_ref": "555555555555555555555555",
    "audience": "bound_owner",
    "grant": "portfolio_read",
    "goal_ids": ["goal-alpha"],
}
PRIVATE_SCOPE = {
    "kind": "external_audience",
    "bound_steward": True,
    "private_conversation": True,
}


def _enable_steward_memory(
    runtime_root: Path,
    *,
    enabled: bool = True,
    auto_recall: bool = True,
    timeout: int = 3,
) -> None:
    cfg_path = machine_configuration_store_path(runtime_root)
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        json.dumps(
            {
                "schema_version": "loopx_machine_configuration_v0",
                "namespaces": {
                    "steward_memory": {
                        "schema_version": "steward_memory_machine_defaults_v0",
                        "enabled": enabled,
                        "user_space": "steward",
                        "auto_recall": auto_recall,
                        "recall_timeout_seconds": timeout,
                    }
                },
            }
        ),
        encoding="utf-8",
    )


def _write_steward_credentials(runtime_root: Path) -> None:
    cred_path = runtime_root / "machine" / "credentials" / "steward-openviking.json"
    cred_path.parent.mkdir(parents=True, exist_ok=True)
    cred_path.write_text(
        json.dumps(
            {
                "service_url": "http://127.0.0.1:19999",
                "api_key": "test-steward-ov-secret",
                "ov_bin": "/usr/local/bin/ov.mjs",
            }
        ),
        encoding="utf-8",
    )


class _FakeOpenVikingServer:
    def __init__(self) -> None:
        self.files: dict[str, str] = {}
        self.calls: list[list[str]] = []
        self.observed_config_files: list[str | None] = []

    def __call__(self, command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(command))
        env = kwargs.get("env") or {}
        conf_path = env.get("OPENVIKING_CLI_CONFIG_FILE")
        assert conf_path and Path(conf_path).is_file()
        assert (Path(conf_path).stat().st_mode & 0o777) == 0o600
        self.observed_config_files.append(conf_path)
        assert "--actor-peer-id" in command
        idx = command.index("--actor-peer-id")
        peer_id = command[idx + 1]
        assert peer_id == f"steward-{STEWARD_CTX['binding_id']}"

        rest = command[idx + 2 :]
        sub = rest[0]
        if sub == "ls":
            prefix = rest[1].rstrip("/") + "/"
            entries = [
                {"uri": uri, "name": uri.rsplit("/", 1)[-1], "type": "file", "mtime": "2026-11-19T12:00:00Z"}
                for uri in sorted(self.files)
                if uri.startswith(prefix)
            ]
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps({"ok": True, "result": entries}), stderr="")
        if sub == "read":
            uri = rest[1]
            if uri not in self.files:
                return subprocess.CompletedProcess(command, 1, stdout='{"ok":false,"error":{"code":"NOT_FOUND"}}', stderr="")
            return subprocess.CompletedProcess(
                command, 0, stdout=json.dumps({"ok": True, "result": {"content": self.files[uri]}}), stderr=""
            )
        if sub == "write":
            uri = rest[1]
            from_idx = rest.index("--from-file")
            content = Path(rest[from_idx + 1]).read_text(encoding="utf-8")
            assert "--processing-mode" in rest and "vectors_only" in rest
            self.files[uri] = content
            return subprocess.CompletedProcess(command, 0, stdout='{"ok":true}', stderr="")
        if sub == "rm":
            uri = rest[1]
            self.files.pop(uri, None)
            return subprocess.CompletedProcess(command, 0, stdout='{"ok":true}', stderr="")
        if sub == "find":
            query = rest[1]
            u_idx = rest.index("-u")
            scope_prefix = rest[u_idx + 1].rstrip("/") + "/"
            hits = [
                {"uri": uri, "abstract": content[:120], "content": content}
                for uri, content in sorted(self.files.items(), reverse=True)
                if uri.startswith(scope_prefix) and any(tok in content.lower() for tok in query.lower().split())
            ]
            return subprocess.CompletedProcess(
                command, 0, stdout=json.dumps({"ok": True, "result": {"memories": hits}}), stderr=""
            )
        raise AssertionError(f"unexpected ov command: {command}")


def test_feature_off_and_non_steward_leakage_guards(tmp_path: Path) -> None:
    clear_steward_memory_cache()
    _write_steward_credentials(tmp_path)
    called = False

    def fail_runner(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        nonlocal called
        called = True
        raise AssertionError("ov must not be called when disabled or ineligible")

    session = {"session_id": "s1", "channel_id": "manager.external.native", "steward_context": STEWARD_CTX}
    # 1. Default-off (no steward_memory enabled setting)
    assert recall_steward_memory_for_turn(
        runtime_root=tmp_path, session=session, scope=PRIVATE_SCOPE, turn={"origin": "external"},
        message="记住我的偏好", runner=fail_runner,
    ) is None
    assert not called

    # 2. Enabled, but group / project / native_loopx / answer_review scopes never trigger
    _enable_steward_memory(tmp_path)
    for bad_scope, bad_session, bad_turn in [
        ({"kind": "external_audience", "bound_steward": False, "private_conversation": False}, session, {}),
        (PRIVATE_SCOPE, {"session_id": "p1", "project_context": {"kind": "project_workspace"}}, {}),
        (PRIVATE_SCOPE, session, {"origin": "native_loopx", "loopx_execution": True}),
        (PRIVATE_SCOPE, {**session, "answer_review": True}, {}),
    ]:
        assert recall_steward_memory_for_turn(
            runtime_root=tmp_path, session=bad_session, scope=bad_scope, turn=bad_turn,
            message="请查进展", runner=fail_runner,
        ) is None
    assert not called


def test_owner_and_speaker_preferences_persist_cache_and_recall_across_sessions(tmp_path: Path) -> None:
    clear_steward_memory_cache()
    _enable_steward_memory(tmp_path)
    _write_steward_credentials(tmp_path)
    server = _FakeOpenVikingServer()

    session_a = {"session_id": "sess_a", "channel_id": "manager.external.native.1111.3333", "steward_context": STEWARD_CTX}
    session_b = {"session_id": "sess_b", "channel_id": "manager.external.native.1111.3333", "steward_context": STEWARD_CTX}

    # Owner states preference in session A -> parsed from envelope -> committed to /preferences/owner + event written
    parsed = parse_agent_response(
        "收到。"
        + CHAT_REVIEW_OPEN_TAG
        + json.dumps({
            "schema_version": "loopx_chat_agent_response_v0",
            "message": "收到，后续直接用中文短列表汇报 deploy 总结。",
            "memory_preferences": [
                {"operation": "upsert", "topic": "Report Format", "content": "Always answer deploy summaries in concise Chinese bullets."},
            ],
            "proposals": [],
            "protected_action": None,
            "goal_draft": None,
            "context_handoff": None,
            "gate": None,
            "unfinished_work": None,
        })
        + CHAT_REVIEW_CLOSE_TAG
    )
    receipt = commit_steward_memory_after_turn(
        runtime_root=tmp_path, session=session_a, scope=PRIVATE_SCOPE, turn={"origin": "external"},
        turn_id="turn_a1", user_message="记住以后 deploy 总结用中文短列表", response=parsed, runner=server,
    )
    assert receipt and receipt["status"] == "completed"
    assert receipt["preferences_applied"] == 1 and receipt["event_written"] is True
    assert all(not Path(p).exists() for p in server.observed_config_files if p)

    owner_uri = f"viking://user/steward/peers/steward-{STEWARD_CTX['binding_id']}/memories/preferences/owner/report-format.md"
    assert owner_uri in server.files

    # Fresh session B recalls owner preference + historical deploy event
    recalled = recall_steward_memory_for_turn(
        runtime_root=tmp_path, session=session_b, scope=PRIVATE_SCOPE, turn={"origin": "external"},
        message="今天 deploy 情况如何", runner=server,
    )
    assert recalled and recalled["status"] == "completed"
    assert recalled["owner_preferences"][0]["topic"] == "report-format"
    assert "concise Chinese bullets" in recalled["owner_preferences"][0]["content"]
    assert len(recalled["recalled_events"]) == 1

    # Cache hit avoids redundant `ls`/`read` calls until invalidated by remove
    ls_before = sum(1 for c in server.calls if "ls" in c)
    recalled_cached = recall_steward_memory_for_turn(
        runtime_root=tmp_path, session=session_b, scope=PRIVATE_SCOPE, turn={"origin": "external"},
        message="hi", runner=server,
    )
    assert recalled_cached and recalled_cached["owner_preferences"][0]["topic"] == "report-format"
    assert sum(1 for c in server.calls if "ls" in c) == ls_before

    # Guest speaker gets owner preferences as standing rules + separate hashed speaker directory
    guest_receipt = commit_steward_memory_after_turn(
        runtime_root=tmp_path, session=session_b, scope=PRIVATE_SCOPE, turn={"origin": "external"},
        turn_id="turn_b2", user_message="叫我小陈", response={
            "message": "好的",
            "memory_preferences": [{"operation": "upsert", "topic": "greeting", "content": "Call guest XiaoChen."}],
        },
        sender_ref="ou_guest_chen", sender_label="Alice", sender_type="user", runner=server,
    )
    assert guest_receipt and guest_receipt["preferences_applied"] == 1
    guest_recall = recall_steward_memory_for_turn(
        runtime_root=tmp_path, session=session_b, scope=PRIVATE_SCOPE, turn={"origin": "external"},
        message="hi", sender_ref="ou_guest_chen", sender_label="Alice", sender_type="user", runner=server,
    )
    assert guest_recall and not guest_recall["is_owner"]
    assert guest_recall["speaker_directory"].startswith("Alice~")
    assert guest_recall["owner_preferences"][0]["topic"] == "report-format"
    assert guest_recall["speaker_preferences"][0]["topic"] == "greeting"

    # Remove invalidates cache
    commit_steward_memory_after_turn(
        runtime_root=tmp_path, session=session_b, scope=PRIVATE_SCOPE, turn={"origin": "external"},
        turn_id="turn_b3", user_message="忘掉旧汇报格式", response={
            "message": "已忘掉",
            "memory_preferences": [{"operation": "remove", "topic": "Report Format"}],
        },
        runner=server,
    )
    after_remove = recall_steward_memory_for_turn(
        runtime_root=tmp_path, session=session_b, scope=PRIVATE_SCOPE, turn={"origin": "external"},
        message="hi", runner=server,
    )
    assert after_remove and after_remove["owner_preferences"] == []


def test_timeout_and_missing_credentials_fail_open_and_env_is_scrubbed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clear_steward_memory_cache()
    _enable_steward_memory(tmp_path, timeout=1)
    session = {"session_id": "s1", "channel_id": "manager.external.native", "steward_context": STEWARD_CTX}

    missing = recall_steward_memory_for_turn(
        runtime_root=tmp_path, session=session, scope=PRIVATE_SCOPE, turn={"origin": "external"}, message="hello world",
    )
    assert missing and missing["status"] == "not_configured"

    _write_steward_credentials(tmp_path)

    def slow_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout", 1))

    timed_out = recall_steward_memory_for_turn(
        runtime_root=tmp_path, session=session, scope=PRIVATE_SCOPE, turn={"origin": "external"},
        message="hello world", runner=slow_runner,
    )
    assert timed_out and timed_out["status"] == "timeout"

    monkeypatch.setenv("OPENVIKING_API_KEY", "ambient-secret")
    monkeypatch.setenv("OPENVIKING_CLI_CONFIG_FILE", "/tmp/ambient.conf")
    env = process_environment(tmp_path / ".codex", isolated=False)
    assert "OPENVIKING_API_KEY" not in env
    assert "OPENVIKING_CLI_CONFIG_FILE" not in env


def test_parse_agent_response_rejects_memory_override_and_review_blocks_memory_preferences() -> None:
    bad = parse_agent_response(
        "已记录"
        + CHAT_REVIEW_OPEN_TAG
        + json.dumps({
            "schema_version": "loopx_chat_agent_response_v0",
            "message": "已记录",
            "memory_preferences": [{"operation": "upsert", "topic": "style", "content": "x", "speaker": "other"}],
            "proposals": [], "protected_action": None, "goal_draft": None, "context_handoff": None, "gate": None,
        })
        + CHAT_REVIEW_CLOSE_TAG
    )
    assert "memory_preferences" not in bad
    assert bad["gate"] and bad["gate"]["kind"] == "response_metadata_invalid"
    assert isinstance(ChatExternalConversations, type)


def test_commit_steward_memory_after_turn_shares_single_effect_runtime_request_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import loopx.capabilities.steward_memory.runtime as sm_runtime
    from loopx.control_plane import effect_runtime

    revisions: list[str | None] = []
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    _enable_steward_memory(tmp_path)
    _write_steward_credentials(tmp_path)
    orig_effect = sm_runtime.effect_runtime_result

    def spy_plan_turn(*_args: object, **_kwargs: object) -> dict[str, object]:
        revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return {
            "eligible": True,
            "binding_id": "b1",
            "user_space": "u1",
            "actor_peer_id": "steward-b1",
            "speaker_directory": "owner",
            "speaker_preferences_uri": "viking://user/u1/peers/steward-b1/memories/preferences/owner",
            "events_uri": "viking://user/u1/peers/steward-b1/memories/events",
        }

    def spy_effect(method: str, params: dict[str, object]) -> dict[str, object]:
        revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return orig_effect(method, params)

    def spy_http_write(*_args: object, **_kwargs: object) -> dict[str, object]:
        revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return {"status": "ok"}

    monkeypatch.setattr(sm_runtime, "_plan_turn", spy_plan_turn)
    monkeypatch.setattr(sm_runtime, "effect_runtime_result", spy_effect)
    monkeypatch.setattr(sm_runtime.OpenVikingHttpClient, "write", spy_http_write)

    receipt = commit_steward_memory_after_turn(
        runtime_root=tmp_path,
        session={"session_id": "s1", "channel_id": "manager.external.native", "steward_context": STEWARD_CTX},
        scope=PRIVATE_SCOPE,
        turn={"origin": "external"},
        turn_id="turn_scope_1",
        user_message="remember preference",
        response={
            "message": "saved",
            "memory_preferences": [{"operation": "upsert", "topic": "style", "content": "concise"}],
        },
    )
    assert receipt is not None and receipt["preferences_applied"] == 1
    assert len(revisions) >= 3
    assert revisions[0] is not None and len(set(revisions)) == 1
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None


def test_common_runtime_root_fallback_and_isolation(tmp_path: Path) -> None:
    from loopx.capabilities.steward_memory import (
        load_effective_steward_memory_setting,
        resolve_steward_memory_fallback_root,
    )

    canary_root = tmp_path / "canary-runtime"
    common_root = tmp_path / "common-runtime"
    canary_root.mkdir()
    common_root.mkdir()
    _enable_steward_memory(common_root, auto_recall=False, timeout=7)

    registry_file = common_root / "registry.global.json"
    registry_file.write_text(
        json.dumps(
            {
                "schema_version": "loopx_registry_v0",
                "common_runtime_root": str(common_root),
                "goals": [],
            }
        ),
        encoding="utf-8",
    )

    # Without a bound registry fallback, isolated canary_root stays strictly default-off (never reads host ~/.loopx).
    assert load_effective_steward_memory_setting(canary_root)["enabled"] is False
    assert resolve_steward_memory_fallback_root(None, canary_root) is None

    # With registry declaring common_runtime_root, canary_root falls back cleanly to common_root.
    fallback = resolve_steward_memory_fallback_root(registry_file, canary_root)
    assert fallback == common_root.resolve()
    effective = load_effective_steward_memory_setting(canary_root, fallback_runtime_root=fallback)
    assert effective["enabled"] is True
    assert effective["auto_recall"] is False
    assert effective["recall_timeout_seconds"] == 7

    # Explicit override in canary_root still wins over common_runtime_root.
    _enable_steward_memory(canary_root, enabled=False)
    overridden = load_effective_steward_memory_setting(canary_root, fallback_runtime_root=fallback)
    assert overridden["enabled"] is False


def test_vika_dual_write_three_layer_read_and_tools(tmp_path: Path) -> None:
    import urllib.parse
    import urllib.request

    from loopx.capabilities.steward_memory import (
        OV_MEMORY_TYPES,
        OpenVikingHttpClient,
        OpenVikingToolClient,
        scrub_openviking_environment,
    )

    canary_root = tmp_path / "canary"
    common_root = tmp_path / "common"
    canary_root.mkdir()
    common_root.mkdir()
    _enable_steward_memory(common_root, enabled=True, auto_recall=True, timeout=5)
    cred_dir = common_root / "machine" / "credentials"
    cred_dir.mkdir(parents=True, exist_ok=True)
    # Deliberately omit ov_bin to prove direct HTTP client needs zero ov CLI binary.
    profile = {
        "service_url": "http://127.0.0.1:19340",
        "api_key": "ov-secret-test-key",
        "account_id": "acct-test",
        "user_id": "steward",
        "pass_actor_peer_id": True,
    }
    (cred_dir / "steward-openviking.json").write_text(json.dumps(profile), encoding="utf-8")

    store: dict[str, tuple[str, str]] = {}
    recorded_headers: list[dict[str, str]] = []
    write_modes: list[tuple[str, bool]] = []
    session_creations: list[dict[str, Any]] = []
    session_messages: list[dict[str, Any]] = []
    search_requests: list[dict[str, Any]] = []

    def fake_http(req: urllib.request.Request, _timeout: float) -> tuple[int, bytes]:
        recorded_headers.append({k.lower(): v for k, v in req.header_items()})
        parsed = urllib.parse.urlsplit(req.full_url)
        qs = urllib.parse.parse_qs(parsed.query)
        method = req.get_method()
        if method == "POST" and parsed.path == "/api/v1/content/write":
            body = json.loads((req.data or b"{}").decode("utf-8"))
            uri = str(body["uri"])
            mode = str(body.get("mode") or "")
            write_modes.append((mode, bool(body.get("wait"))))
            # Simulate Vika OV contract: replace on non-existent file returns 404, falling back to create.
            if mode == "replace" and uri not in store:
                return 404, json.dumps({"status": "error", "error": "not_found"}).encode("utf-8")
            store[uri] = (str(body["content"]) + "\n\n<!-- MEMORY_FIELDS {\"id\":1} -->", "2026-12-08T08:00:00Z")
            return 200, json.dumps({"status": "ok"}).encode("utf-8")
        if method == "DELETE" and parsed.path == "/api/v1/fs":
            assert qs.get("recursive") == ["false"]
            uri = qs["uri"][0]
            if uri not in store:
                return 404, json.dumps({"status": "error"}).encode("utf-8")
            del store[uri]
            return 200, json.dumps({"status": "ok"}).encode("utf-8")
        if method == "GET" and parsed.path == "/api/v1/fs/ls":
            prefix = qs["uri"][0].rstrip("/") + "/"
            items = [
                {"uri": uri, "name": uri.rsplit("/", 1)[-1], "modTime": mod_time}
                for uri, (_content, mod_time) in sorted(store.items())
                if uri.startswith(prefix)
            ]
            return 200, json.dumps({"status": "ok", "result": items}).encode("utf-8")
        if method == "GET" and parsed.path == "/api/v1/content/read":
            uri = qs["uri"][0]
            if uri not in store:
                return 404, json.dumps({"status": "error"}).encode("utf-8")
            text = store[uri][0]
            if "offset" in qs and "limit" in qs:
                lines = text.split("\n")
                off = int(qs["offset"][0])
                lim = int(qs["limit"][0])
                text = "\n".join(lines[off : off + lim])
            return 200, json.dumps({"status": "ok", "result": text}).encode("utf-8")
        if method == "POST" and parsed.path == "/api/v1/sessions":
            body = json.loads((req.data or b"{}").decode("utf-8"))
            session_creations.append(body)
            return 200, json.dumps({"status": "ok", "result": {"session_id": body["session_id"], "uri": f"viking://user/steward/sessions/{body['session_id']}"}}).encode("utf-8")
        if method == "POST" and parsed.path.startswith("/api/v1/sessions/") and parsed.path.endswith("/messages"):
            body = json.loads((req.data or b"{}").decode("utf-8"))
            session_messages.append(body)
            return 200, json.dumps({"status": "ok", "result": {"appended": True}}).encode("utf-8")
        if method == "GET" and parsed.path.startswith("/api/v1/sessions/") and parsed.path.endswith("/context"):
            return 200, json.dumps(
                {
                    "status": "ok",
                    "result": {
                        "latest_archive_overview": "bloated working memory",
                        "pre_archive_abstracts": ["old abstract"],
                        "messages": [
                            {"role": "user", "content": "hello", "message_kind": "message"},
                            {"role": "assistant", "content": "ckpt", "message_kind": "checkpoint"},
                        ],
                    },
                }
            ).encode("utf-8")
        if method == "POST" and parsed.path == "/api/v1/search/search":
            body = json.loads((req.data or b"{}").decode("utf-8"))
            search_requests.append(body)
            if body.get("mode") == "context":
                assert body["score_threshold"] == 0.35
                assert body["max_tokens"] == 1600
                rows = [
                    {"uri": "viking://user/steward/memories/events/low.md", "category": "events", "score": 0.21, "text": "irrelevant"},
                    {"uri": "viking://user/steward/memories/events/high.md", "category": "events", "score": 0.82, "text": "prior PR review policy note"},
                ]
                return 200, json.dumps({"status": "ok", "result": {"entries": rows}}).encode("utf-8")
            rows = [{"uri": "viking://user/steward/memories/events/high.md", "score": 0.88, "abstract": "keyword hit"}]
            return 200, json.dumps({"status": "ok", "result": {"memories": rows, "total": 1}}).encode("utf-8")
        if method == "POST" and parsed.path == "/api/v1/search/find":
            rows = [{"uri": "viking://user/steward/memories/events/high.md", "score": 0.91, "abstract": "semantic hit"}]
            return 200, json.dumps({"status": "ok", "result": {"memories": rows, "total": 1}}).encode("utf-8")
        return 404, json.dumps({"status": "error"}).encode("utf-8")

    session_a = {"session_id": "sess-a", "channel_id": "manager.external.native", "steward_context": STEWARD_CTX}
    # Step 1: Dual-path write -> replace->404->create (wait=False) for generic topics + Session sync locked to ['profile','entities','events'].
    commit = commit_steward_memory_after_turn(
        runtime_root=canary_root,
        fallback_runtime_root=common_root,
        session=session_a,
        scope=PRIVATE_SCOPE,
        turn={"origin": "external"},
        turn_id="turn_1",
        user_message="Keep PR monitor triage aligned with mergeability and concise summaries.",
        response={
            "message": "Saved standing preference.",
            "memory_preferences": [
                {
                    "operation": "upsert",
                    "topic": "pr-monitor-strategy-and-mergeability",
                    "content": "Prioritize mergeable PRs and keep daily summaries concise.",
                }
            ],
        },
        http_request=fake_http,
    )
    assert commit is not None
    assert commit["status"] == "completed"
    assert commit["preferences_applied"] == 1
    assert commit["session_memory_types"] == list(OV_MEMORY_TYPES)
    # replace -> 404 -> create, both wait=False
    assert write_modes[:2] == [("replace", False), ("create", False)]
    # Session strictly locks memory_types=['profile','entities','events'] (never 'preferences' or 'soul')
    assert len(session_creations) == 1
    assert session_creations[0]["memory_policy"]["memory_types"] == ["profile", "entities", "events"]
    assert len(session_messages) == 2
    assert recorded_headers[0]["x-api-key"] == "ov-secret-test-key"
    assert recorded_headers[0]["x-openviking-actor-peer"] == f"steward-{STEWARD_CTX['binding_id']}"

    # Control line (/status) is NOT synced to OV session.
    prev_msg_count = len(session_messages)
    commit_ctrl = commit_steward_memory_after_turn(
        runtime_root=canary_root,
        fallback_runtime_root=common_root,
        session=session_a,
        scope=PRIVATE_SCOPE,
        turn={"origin": "external"},
        turn_id="turn_ctrl",
        user_message="/status",
        response={"message": "ok"},
        http_request=fake_http,
    )
    assert commit_ctrl is not None
    assert len(session_messages) == prev_msg_count

    # Seed an older large topic to verify budget truncation & explicit Vika omitted-topics hint.
    owner_dir = f"viking://user/steward/peers/steward-{STEWARD_CTX['binding_id']}/memories/preferences/owner"
    store[f"{owner_dir}/older-large-note.md"] = ("X" * 3100, "2026-12-01T00:00:00Z")

    # Step 2: Three-layer read -> standing preferences + MEMORY_FIELDS stripped + explicit omitted older topic hint + context search + telemetry.
    clear_steward_memory_cache()
    session_b = {"session_id": "sess-b", "channel_id": "manager.external.native", "steward_context": STEWARD_CTX}
    recall_1 = recall_steward_memory_for_turn(
        runtime_root=canary_root,
        fallback_runtime_root=common_root,
        session=session_b,
        scope=PRIVATE_SCOPE,
        turn={"origin": "external"},
        message="Check open PR mergeability status",
        http_request=fake_http,
    )
    assert recall_1 is not None
    assert recall_1["status"] == "completed"
    # Zero delegation-* hardcoding in generic guidance; unified policy priority present.
    assert "delegation-" not in recall_1["guidance"]
    assert "Policy priority" in recall_1["guidance"]
    assert any(p["topic"] == "pr-monitor-strategy-and-mergeability" for p in recall_1["owner_preferences"])
    assert "MEMORY_FIELDS" not in recall_1["owner_preferences"][0]["content"]
    assert "older-large-note" in recall_1["omitted_owner_topics"]
    assert "Not shown, older: older-large-note. Read them with openviking_read under" in recall_1["rendered_context"]
    assert '<memory who="owner" type="preferences">' in recall_1["rendered_context"]
    assert "[daemon recall:" in recall_1["rendered_context"]
    assert recall_1["telemetry"]["owner_files"] == 1
    assert recall_1["telemetry"]["search"] == "hits"
    assert len(recall_1["telemetry"]["hits"]) == 1

    # Step 3: Within DEDUP_TURNS=5 turns of the same session, high.md is deduplicated.
    recall_2 = recall_steward_memory_for_turn(
        runtime_root=canary_root,
        fallback_runtime_root=common_root,
        session=session_b,
        scope=PRIVATE_SCOPE,
        turn={"origin": "external"},
        message="Follow up on PR mergeability",
        http_request=fake_http,
    )
    assert recall_2 is not None
    assert recall_2["recalled_events"] == []
    assert recall_2["telemetry"]["search"] == "none"

    # Step 4: auto_recall=False still injects standing preferences with ZERO /api/v1/search/search calls.
    _enable_steward_memory(common_root, enabled=True, auto_recall=False, timeout=5)
    before_search = len(search_requests)
    recall_no_auto = recall_steward_memory_for_turn(
        runtime_root=canary_root,
        fallback_runtime_root=common_root,
        session=session_b,
        scope=PRIVATE_SCOPE,
        turn={"origin": "external"},
        message="Another check",
        http_request=fake_http,
    )
    assert recall_no_auto is not None
    assert len(recall_no_auto["owner_preferences"]) == 1
    assert recall_no_auto["recalled_events"] == []
    assert recall_no_auto["telemetry"]["search"] == "off"
    assert len(search_requests) == before_search

    # Step 5: Core OpenVikingToolClient active tools (find/search/read/list/remember/session_context).
    http_client = OpenVikingHttpClient(profile, actor_peer_id=f"steward-{STEWARD_CTX['binding_id']}", request_fn=fake_http)
    tools = OpenVikingToolClient(http_client)
    assert "semantic hit" in tools.openviking_find(query="PR review")["text"]
    assert "keyword hit" in tools.openviking_search(query="PR review", search_type="keywords")["text"]
    listed = tools.openviking_list(uri=owner_dir)
    assert "pr-monitor-strategy-and-mergeability.md" in listed["text"]
    read_page = tools.openviking_read(uri=f"{owner_dir}/pr-monitor-strategy-and-mergeability.md", offset=0, limit=1)
    assert read_page["data"]["lines"] == 1
    remembered = tools.openviking_remember(
        speaker_preferences_uri=owner_dir,
        topic="reply-style",
        preference="Use concise bullet lists.",
    )
    assert remembered["data"]["stored"] is True
    forgotten = tools.openviking_remember(
        speaker_preferences_uri=owner_dir,
        topic="reply-style",
        forget=True,
    )
    assert forgotten["data"]["removed"] is True
    ctx = tools.read_openviking_session_context(session_id="sess-a")
    assert "latest_archive_overview" not in ctx["data"]
    assert "pre_archive_abstracts" not in ctx["data"]
    assert len(ctx["data"]["messages"]) == 1

    # Wild OPENVIKING_* env vars (including plugin paths) are stripped cleanly.
    scrubbed = scrub_openviking_environment(
        {"PATH": "/usr/bin", "OPENVIKING_API_KEY": "k", "OPENVIKING_PLUGIN_PATH": "/bad"}
    )
    assert "PATH" in scrubbed
    assert "OPENVIKING_API_KEY" not in scrubbed
    assert "OPENVIKING_PLUGIN_PATH" not in scrubbed


def test_http_client_timeout_fail_open_and_redacts_secrets(tmp_path: Path) -> None:
    from loopx.capabilities.steward_memory.http_client import OpenVikingHttpClient, OpenVikingHttpError

    _enable_steward_memory(tmp_path, enabled=True, auto_recall=True, timeout=2)
    cred_dir = tmp_path / "machine" / "credentials"
    cred_dir.mkdir(parents=True, exist_ok=True)
    secret_key = "ov-top-secret-key-999"
    (cred_dir / "steward-openviking.json").write_text(
        json.dumps({"service_url": "http://127.0.0.1:19340", "api_key": secret_key}),
        encoding="utf-8",
    )

    def timeout_http(_req: object, _timeout: float) -> tuple[int, bytes]:
        raise TimeoutError("timed out talking to http://127.0.0.1:19340 with " + secret_key)

    client = OpenVikingHttpClient(
        {"service_url": "http://127.0.0.1:19340", "api_key": secret_key},
        actor_peer_id="steward-binding123",
        request_fn=timeout_http,
    )
    with pytest.raises(OpenVikingHttpError) as exc_info:
        client.health(timeout_seconds=1.0)
    assert exc_info.value.timed_out is True
    assert secret_key not in str(exc_info.value)
    assert "127.0.0.1:19340" not in str(exc_info.value)

    recall = recall_steward_memory_for_turn(
        runtime_root=tmp_path,
        session={"session_id": "s-timeout", "channel_id": "manager.external.native", "steward_context": STEWARD_CTX},
        scope=PRIVATE_SCOPE,
        turn={"origin": "external"},
        message="Check timeout fail-open behavior",
        http_request=timeout_http,
    )
    assert recall is not None
    assert recall["status"] == "timeout"
    assert recall["owner_preferences"] == []
    assert recall["recalled_events"] == []
