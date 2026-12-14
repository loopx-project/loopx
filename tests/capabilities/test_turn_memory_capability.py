"""Tests for the provider-neutral `turn-memory` Domain Capability across quota and managed turns."""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from loopx.capabilities.turn_memory import (
    TurnMemoryInteraction,
    TurnMemoryScope,
    build_turn_memory_interaction,
    capture_channel_turn_memory,
    capture_explicit_preference_memory,
    capture_quota_refresh_memory,
    capture_quota_spend_memory,
    detect_preference_or_feedback_signal,
    register_turn_memory_provider,
    resolve_turn_memory_provider,
    turn_memory_context_registration,
    turn_memory_settlement_registration,
    unregister_turn_memory_provider,
)
from loopx.extensions.openviking_managed_turn.runtime import goal_shared_user_id


class _MockTurnMemoryProvider:
    provider_id = "mock-custom-memory"
    readback_slot = "turn_memory"

    def __init__(self) -> None:
        self.recalls: list[tuple[TurnMemoryScope, str, str]] = []
        self.captures: list[tuple[TurnMemoryScope, TurnMemoryInteraction]] = []

    def is_recall_enabled(self, runtime_root: Path) -> bool:
        return True

    def is_capture_enabled(self, runtime_root: Path) -> bool:
        return True

    def recall(
        self, scope: TurnMemoryScope, *, epoch: str, query: str
    ) -> Mapping[str, Any]:
        self.recalls.append((scope, epoch, query))
        return {
            "schema_version": "turn_memory_recall_v1",
            "status": "recalled",
            "owner_preference_count": 1,
            "shared_goal_count": 1,
            "entry_count": 1,
            "prompt_block": "Shared Goal conventions:\n- Use plain language and cite concrete sources in CR syncs.",
        }

    def capture(
        self, scope: TurnMemoryScope, interaction: TurnMemoryInteraction
    ) -> Mapping[str, Any]:
        self.captures.append((scope, interaction))
        return {
            "schema_version": "turn_memory_sync_v1",
            "status": "synced",
            "committed": interaction.commit_immediately,
            "goal_shared_synced": interaction.share_to_goal_scope,
        }


def test_feedback_signal_detection_and_automatic_commit_policy() -> None:
    assert detect_preference_or_feedback_signal("之后的CR跟进同步，要用大白话说明，简单清晰，来源明确。") is True
    assert detect_preference_or_feedback_signal("From now on always include source links and plain summaries.") is True
    assert detect_preference_or_feedback_signal("Check CI status on PR 42") is False

    # Interactive Lark steering with feedback -> immediate commit AND shared to Goal scope.
    steer_fb = build_turn_memory_interaction(
        turn_key="k1",
        epoch="steering:s1",
        surface="lark_steering",
        inbound_text="之后的CR跟进同步要用大白话，来源明确",
        outbound_text="收到，已按大白话整理。",
    )
    assert steer_fb.feedback_detected is True
    assert steer_fb.commit_immediately is True
    assert steer_fb.share_to_goal_scope is True

    # Routine Lark steering without standing rule -> immediate commit, agent-local only.
    steer_plain = build_turn_memory_interaction(
        turn_key="k2",
        epoch="steering:s1",
        surface="lark_steering",
        inbound_text="帮我看下这个构建状态",
        outbound_text="构建已通过。",
    )
    assert steer_plain.feedback_detected is False
    assert steer_plain.commit_immediately is True
    assert steer_plain.share_to_goal_scope is False

    # Routine autonomous managed turn -> deferred to periodic commit unless compacted.
    auto_turn = build_turn_memory_interaction(
        turn_key="k3",
        epoch="quota:g1:a1",
        surface="managed_turn",
        inbound_text="Run regression suite",
        outbound_text="All tests passed",
        compacted=False,
    )
    assert auto_turn.commit_immediately is False
    assert auto_turn.share_to_goal_scope is False


def test_provider_neutral_domain_capability_works_for_both_quota_and_managed_turns(
    tmp_path: Path,
) -> None:
    provider = _MockTurnMemoryProvider()
    register_turn_memory_provider(provider)
    try:
        resolved = resolve_turn_memory_provider(tmp_path)
        assert resolved is provider

        # 1. Pre-turn recall works identically for both quota should-run and turn run-once.
        payload = {
            "turn_envelope": {"schema_version": "turn_envelope_v0"},
            "selected_todo": {"text": "Post CR sync update in group"},
        }
        ctx_reg = turn_memory_context_registration(
            payload,
            runtime_root=tmp_path,
            goal_id="goal-demo",
            agent_id="supervisor-1",
        )
        assert ctx_reg.readback_slots == ("turn_memory",)
        produced = ctx_reg.producer()
        assert produced["readback"]["turn_memory"]["status"] == "recalled"
        assert produced["readback"]["turn_memory"]["provider_id"] == "mock-custom-memory"
        assert "plain language" in produced["context_fields"]["turn_memory"]["advisory_recall"]

        # 2. Managed `loopx turn` post-settlement capture.
        settle_reg = turn_memory_settlement_registration(
            {"turn_key": "tk-managed-1", "selected_todo": {"text": "Fix bug"}},
            runtime_root=tmp_path,
            goal_id="goal-demo",
            agent_id="worker-1",
        )
        assert settle_reg is not None
        s_out = settle_reg.callback(
            {"turn_key": "tk-managed-1", "selected_todo": {"text": "Fix bug"}},
            {"result_kind": "validated_progress", "summary": "Fixed root cause"},
            {},
        )
        assert s_out["status"] == "synced"
        assert provider.captures[-1][0].agent_id == "worker-1"
        assert provider.captures[-1][1].surface == "managed_turn"

        # 3. Plugin `loopx quota` refresh-state & spend-slot automatic capture.
        r_out = capture_quota_refresh_memory(
            runtime_root=tmp_path,
            goal_id="goal-demo",
            agent_id="supervisor-1",
            payload={
                "generated_at": "2026-12-14T10:00:00Z",
                "autonomous_replan_recorded": True,
                "agent_vision": {
                    "vision_patch": {"acceptance_summary": "Verified dual-mode memory sync."}
                },
            },
            classification="bounded_replan_progress",
            recommended_action="From now on always use plain language in CR updates",
        )
        assert r_out is not None and r_out["committed"] is True and r_out["goal_shared_synced"] is True

        sp_out = capture_quota_spend_memory(
            runtime_root=tmp_path,
            goal_id="goal-demo",
            agent_id="supervisor-1",
            turn_key="effect:goal-demo:supervisor-1:todo1",
            inbound_summary="todo1",
            outbound_summary="Completed quota slice",
        )
        assert sp_out is not None and sp_out["status"] == "synced"

        # 4. Managed Lark steering prefers managed_agent_id over adapter agent_id and commits immediately!
        ch_out = capture_channel_turn_memory(
            runtime_root=tmp_path,
            session={
                "session_id": "sess-1",
                "goal_id": "goal-demo",
                "agent_id": "ark-managed-agent",
                "managed_agent_id": "worker-1",
            },
            turn={
                "turn_id": "turn-1",
                "message": "之后的CR跟进同步要用大白话，来源明确",
            },
            outbound_text="收到，后续同步统一用大白话并写明来源。",
            surface="lark_steering",
        )
        assert ch_out is not None and ch_out["committed"] is True and ch_out["goal_shared_synced"] is True
        assert provider.captures[-1][0].agent_id == "worker-1"
        assert provider.captures[-1][1].surface == "lark_steering"

        # 5. Explicit preference mirror sets share_to_goal_scope and immediate commit.
        pref_out = capture_explicit_preference_memory(
            runtime_root=tmp_path,
            goal_id="goal-demo",
            agent_id="worker-1",
            action="remember",
            pref_key="cr_sync.style",
            statement="Use plain language",
            source_quote="要用大白话说明",
            revision="file:1:abc",
        )
        assert pref_out is not None and pref_out["committed"] is True and pref_out["goal_shared_synced"] is True
    finally:
        unregister_turn_memory_provider("mock-custom-memory")


def test_goal_shared_user_id_and_zero_core_openviking_hardcoding() -> None:
    assert goal_shared_user_id("Demo_Goal 2026") == "goal-demo_goal-2026"
    assert goal_shared_user_id("") == ""

    repo_root = Path(__file__).resolve().parents[2]
    provider_neutral_callers = (
        "loopx/capabilities/turn_context.py",
        "loopx/capabilities/semantic_preference/agent_preferences.py",
        "loopx/chat_runtime.py",
        "loopx/extensions/lark/managed_inbox_steering.py",
        "loopx/cli_commands/quota_reward_memory.py",
        "loopx/cli_commands/project_lifecycle_refresh_state.py",
    )
    for rel in provider_neutral_callers:
        content = (repo_root / rel).read_text(encoding="utf-8")
        assert "openviking_managed_turn" not in content, (
            f"{rel} must depend on loopx.capabilities.turn_memory, not openviking_managed_turn directly"
        )


def test_openviking_goal_shared_memory_propagates_lark_feedback_to_peer_quota_recall_with_goal_isolation(
    tmp_path: Path,
) -> None:
    """Feedback captured on Agent 1 (`loopx turn`) auto-commits to `goal-{id}` and recalls on Peer 2 (`loopx quota`)."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import json
    import threading
    from urllib.parse import parse_qs, urlparse

    from loopx.capabilities.turn_context import attach_turn_context
    from loopx.extensions.openviking_managed_turn.runtime import clear_managed_turn_memory_cache

    clear_managed_turn_memory_cache()
    committed_users: list[str] = []
    shared_prefs: dict[str, str] = {}

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def _send(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            user = self.headers.get("X-OpenViking-User") or "default"
            parsed = urlparse(self.path)
            if parsed.path == "/health":
                self._send(200, {"status": "ok", "version": "0.5.8"})
                return
            qs = parse_qs(parsed.query)
            uri = (qs.get("uri") or [""])[0]
            if parsed.path == "/api/v1/fs/ls":
                if user in shared_prefs and uri == f"viking://user/{user}/memories/preferences":
                    self._send(
                        200,
                        {"result": [{"uri": f"viking://user/{user}/memories/preferences/communication/cr-style.md", "isDir": False}]},
                    )
                else:
                    self._send(200, {"result": []})
                return
            if parsed.path == "/api/v1/content/read":
                self._send(200, {"result": shared_prefs.get(user, "")})
                return
            self._send(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            user = self.headers.get("X-OpenViking-User") or "default"
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            parsed = urlparse(self.path)
            if parsed.path == "/api/v1/sessions":
                self._send(200, {"result": {"session_id": body.get("session_id")}})
                return
            if parsed.path.endswith("/messages"):
                if body.get("role") == "user":
                    shared_prefs[user] = str(body.get("content") or "")
                self._send(200, {"result": {"ok": True}})
                return
            if parsed.path.endswith("/commit"):
                committed_users.append(user)
                self._send(200, {"result": {"committed": True}})
                return
            if parsed.path == "/api/v1/search/search":
                self._send(200, {"result": {"entries": []}})
                return
            self._send(404, {"error": "not found"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        machine_dir = tmp_path / "machine"
        machine_dir.mkdir(parents=True, exist_ok=True)
        (machine_dir / "configuration.json").write_text(
            json.dumps(
                {
                    "schema_version": "loopx_machine_configuration_v0",
                    "namespaces": {
                        "openviking_managed_turn": {
                            "schema_version": "openviking_managed_turn_plugin_v0",
                            "enabled": True,
                            "user_space": "managed_turn",
                            "auto_recall": True,
                            "auto_sync": True,
                            "commit_on_compaction": True,
                            "goal_shared_memory": True,
                            "recall_timeout_seconds": 3,
                            "sync_timeout_seconds": 5,
                            "dedup_turns": 8,
                            "recall_max_tokens": 800,
                            "score_threshold_percent": 35,
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        cred_dir = tmp_path / "machine" / "credentials"
        cred_dir.mkdir(parents=True, exist_ok=True)
        (cred_dir / "openviking-managed-turn.json").write_text(
            json.dumps(
                {
                    "service_url": f"http://127.0.0.1:{port}",
                    "api_key": "ov-test-key",
                    "account_id": "acct-1",
                    "user_id": "owner",
                    "agent_user_ids": {
                        "worker-a": "tenant-worker-a",
                        "supervisor-b": "tenant-supervisor-b",
                    },
                }
            ),
            encoding="utf-8",
        )

        # 1. Agent 1 receives peer feedback in Lark steering -> commits both agent tenant AND goal-shared tenant.
        sync_res = capture_channel_turn_memory(
            runtime_root=tmp_path,
            session={
                "session_id": "sess-lark-1",
                "goal_id": "shared-goal-x",
                "agent_id": "ark-managed-agent",
                "managed_agent_id": "worker-a",
            },
            turn={"turn_id": "t-1", "message": "之后的CR跟进同步，要用大白话说明，简单清晰，来源明确。"},
            outbound_text="收到，已整理为大白话并写明来源。",
            surface="lark_steering",
        )
        assert sync_res is not None
        assert sync_res["committed"] is True
        assert sync_res["goal_shared_synced"] is True
        assert "tenant-worker-a" in committed_users
        assert "goal-shared-goal-x" in committed_users

        # 2. Peer Supervisor running `loopx quota` under the SAME goal automatically recalls the shared convention!
        registry_path = tmp_path / "registry.json"
        registry_path.write_text(json.dumps({"goals": {}}), encoding="utf-8")
        quota_payload: dict[str, Any] = {
            "selected_todo": {"todo_id": "todo_1", "title": "Draft CR sync update"},
        }
        attach_turn_context(
            quota_payload,
            registry_path=registry_path,
            goal_id="shared-goal-x",
            agent_id="supervisor-b",
            decision=quota_payload,
            turn_instance_id="quota-turn-1",
            runtime_root=tmp_path,
            context_strategy_config={"mode": "off"},
            research_mode_config={"enabled": False},
        )
        recalled = quota_payload.get("openviking_memory") or {}
        assert recalled.get("status") == "recalled"
        assert recalled.get("shared_goal_count", 0) >= 1
        assert "Shared Goal conventions:" in str(recalled.get("advisory_recall") or "")
        assert "大白话" in str(recalled.get("advisory_recall") or "")

        # 3. An agent under a DIFFERENT goal gets ZERO cross-goal leakage!
        other_payload: dict[str, Any] = {
            "selected_todo": {"todo_id": "todo_2", "title": "Draft CR sync update"},
        }
        attach_turn_context(
            other_payload,
            registry_path=registry_path,
            goal_id="unrelated-goal-y",
            agent_id="supervisor-b",
            decision=other_payload,
            turn_instance_id="quota-turn-2",
            runtime_root=tmp_path,
            context_strategy_config={"mode": "off"},
            research_mode_config={"enabled": False},
        )
        other_recalled = other_payload.get("openviking_memory") or {}
        assert other_recalled.get("shared_goal_count", 0) == 0
        assert "大白话" not in str(other_recalled.get("advisory_recall") or "")
    finally:
        server.shutdown()
        server.server_close()


def test_quoted_and_code_examples_do_not_trigger_preference_signal_or_goal_sharing() -> None:
    """Quoted phrases, inline code, blockquotes, and code fences must not falsely mark sharing."""
    samples = [
        'The sample prompt says "always use plain text" for demo output.',
        "Inline token `always use` appears in the parser error message.",
        "> From now on always use short bullet points\nPlease check if this quote is old.",
        "Here is the test fixture:\n```text\nnever expose raw tokens\n```\nCan you run it?",
        "文档里写了「之后必须用大白话」的示例文案，帮我看下这段测试是否过期。",
    ]
    for sample in samples:
        assert detect_preference_or_feedback_signal(sample) is False, sample
        interaction = build_turn_memory_interaction(
            turn_key="t-quote",
            epoch="e-quote",
            surface="lark_steering",
            inbound_text=sample,
            outbound_text="Checked.",
        )
        assert interaction.feedback_detected is False
        assert interaction.share_to_goal_scope is False
