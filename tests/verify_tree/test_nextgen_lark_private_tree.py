"""Next-generation VerifyTree contract suite for Lark Private Conversations (Wave 9).

Exercises caller-visible Lark Private Conversations contracts strictly across the
public `LarkPrivateConversations`, `ChatConversationBindings`,
`ChatProjectContexts`, `ChatSessionStore`, `ChatRuntimeController`,
`ChatExternalConversations`, `observe_lark_conversation_identity`, and
`poll_lark_goal_topic_profile_once` API boundaries with zero private helper
imports and zero monkeypatching:

- VT-LARK-PRIV-01: Private chat owner verification, allowlist/unverified-sender
  fail-closed refusal, and zero private memory/context leakage to unverified
  senders.
- VT-LARK-PRIV-02: Inbound message deduplication (`message_id` / replay
  idempotency), thread/topic isolation, and concurrent mention / active-turn
  queuing & `/stop` preemption.
- VT-LARK-PRIV-03: Outbound delivery receipt verification, retry/backoff vs
  terminal failure notice boundaries, and restart recovery without duplicate
  replies.
- VT-LARK-PRIV-04: Media/image/file attachment handling, oversized/malformed
  event fail-closed handling, and bot-loop guard invariants.
- VT-LARK-PRIV-05: Goal/Steward binding routing, changed portfolio scope
  rebinding, and disconnected/revoked binding non-delivery invariants.
"""

from __future__ import annotations

import base64
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import runpy
import time
from typing import Any

import pytest

from loopx.capabilities.native_chat.conversation_bindings import ChatConversationBindings
from loopx.capabilities.native_chat.external_conversations import ChatExternalConversations
from loopx.capabilities.native_chat.project_context import ChatProjectContexts
from loopx.chat_runtime import ChatRuntimeController
from loopx.chat_store import ChatSessionStore
from loopx.extensions.lark.conversation_identity import (
    LarkOwnerIdentityUnavailable,
    identity_ref,
    observe_lark_conversation_identity,
)
from loopx.extensions.lark.goal_topic_runtime import poll_lark_goal_topic_profile_once
from loopx.extensions.lark.private_conversations import LarkPrivateConversations

_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aN1sAAAAASUVORK5CYII="
)
_PNG_BYTES = base64.b64decode(_PNG_B64)
_PNG_DATA_URL = f"data:image/png;base64,{_PNG_B64}"
_CACHED_FAKE_CODEX: str | None = None


def _fake_codex_template() -> str:
    global _CACHED_FAKE_CODEX
    if _CACHED_FAKE_CODEX is None:
        smoke_path = Path(__file__).parents[2] / "examples" / "loopx-chat-runtime-smoke.py"
        _CACHED_FAKE_CODEX = str(runpy.run_path(str(smoke_path))["FAKE_CODEX"])
    return _CACHED_FAKE_CODEX


def _build_fake_codex(
    tmp_path: Path,
    *,
    capture_path: Path,
    answer_text: str | None = None,
    codex_error_info: Any = None,
    retry_disconnects: int = 0,
) -> Path:
    source = _fake_codex_template()
    source = source.replace(
        '    method = request.get("method")',
        f'    with open({str(capture_path)!r}, "a", encoding="utf-8") as output:\n'
        '        output.write(json.dumps(request) + "\\n")\n'
        '    method = request.get("method")',
    )
    source = source.replace(
        '    elif method in {"thread/start", "thread/resume"}:',
        '    elif method == "config/read":\n'
        '        import pathlib\n'
        '        config = pathlib.Path(request["params"]["cwd"]) / "effective-config.json"\n'
        '        result = {"config": json.loads(config.read_text()) if config.exists() else {}}\n'
        '    elif method in {"thread/start", "thread/resume"}:',
    )
    source = source.replace(
        '        result = {"thread": {"id": "durable-thread"}}',
        '        result = {"thread": {"id": "durable-thread"},\n'
        '                  "activePermissionProfile": {"id": request["params"].get("permissions")},\n'
        '                  "runtimeWorkspaceRoots": [request["params"]["cwd"]],\n'
        '                  "model": request["params"].get("model", "old-model"),\n'
        '                  "reasoningEffort": request["params"].get("config", {}).get("model_reasoning_effort", "xhigh")}',
    )
    source = source.replace(
        '        if "wait for interrupt" in json.dumps(request.get("params") or {}) or "wait for steer" in json.dumps(request.get("params") or {}):',
        '        current = json.dumps(request.get("params") or {}).rsplit("Current user message:", 1)[-1]\n'
        '        if "wait for interrupt" in current or "wait for steer" in current:',
    )
    if answer_text is not None:
        source = source.replace('"Runtime response."', json.dumps(answer_text))
    if codex_error_info is not None:
        source = source.replace('"codexErrorInfo": "cyberPolicy"', f'"codexErrorInfo": {codex_error_info!r}')
        source = source.replace(
            "private-fixture-upstream-detail",
            "private-fixture Selected model is at capacity serverOverloaded",
        )
    if retry_disconnects > 0:
        marker = '            turn_status[active_turn] = "failed"'
        source = source.replace(
            marker,
            marker
            + "\n"
            + f"            for _ in range({retry_disconnects}):\n"
            + '                print(json.dumps({"method": "error", "params": {"threadId": "durable-thread", '
            + '"turnId": active_turn, "willRetry": True, "error": {"codexErrorInfo": '
            + '{"responseStreamDisconnected": {"httpStatusCode": None}}, "message": "private retry detail"}}}), flush=True)',
        )
    fake = tmp_path / "fake-codex"
    fake.write_text(source, encoding="utf-8")
    fake.chmod(0o700)
    return fake


class _FakeLarkProvider:
    """Self-contained synthetic Lark CLI provider for VerifyTree black-box contract checks."""

    def __init__(self, *, profiles: tuple[str, ...] = ("notes-app", "steward-app")) -> None:
        self.messages: dict[str, dict[str, Any]] = {}
        self.calls: list[list[str]] = []
        self.writes: list[tuple[str, str]] = []
        self.topic_writes: list[tuple[str, str, str]] = []
        self.delivery_ids: dict[tuple[str, str], str] = {}
        self.lose_next_reply = False
        self.verify_replies = True
        self.reactions: dict[str, tuple[str, str, str]] = {}
        self.reaction_creates: list[tuple[str, str, str]] = []
        self.owner_ready = True
        self.bot_ready = True
        self.download_bytes: bytes = _PNG_BYTES
        self.fail_download = False
        self.profile_apps = {profile: f"cli_{profile.replace('-', '_')}" for profile in profiles}

    def event(self, profile: str, name: str, text: str, kind: str = "text") -> dict[str, Any]:
        ev = {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": f"event_{name}",
            "message_id": f"om_{name}",
            "chat_id": f"oc_{profile.replace('-', '_')}",
            "chat_type": "p2p",
            "sender_type": "user",
            "sender_id": f"ou_{profile.replace('-', '_')}",
            "message_type": kind,
            "content": text,
        }
        self.messages[ev["message_id"]] = {
            "message_id": ev["message_id"],
            "chat_id": ev["chat_id"],
            "sender": {"id": ev["sender_id"], "sender_type": "user"},
            "msg_type": kind,
            "content": text,
            "create_time": str(int(time.time() * 1000)),
        }
        return ev

    def mention_event(self, profile: str, name: str, text: str) -> dict[str, Any]:
        ev = self.event(profile, name, text)
        self.messages[ev["message_id"]]["mentions"] = [
            {
                "key": "@_user_1",
                "name": profile,
                "id": {"open_id": f"ou_{profile.replace('-', '_')}_bot"},
            }
        ]
        return ev

    def topic(
        self,
        name: str,
        text: str,
        *,
        profile: str = "notes-app",
        root: str | None = None,
        chat: str = "oc_community",
        sender: str = "ou_member",
        addressed: bool = True,
    ) -> dict[str, Any]:
        ev = self.event(profile, name, text)
        ev.update(chat_id=chat, chat_type="group", sender_id=sender)
        if root:
            ev.update(root_id=root, parent_id=root, thread_id=f"omt_{root}")
        self.messages[ev["message_id"]].update(
            chat_id=chat,
            sender={"id": sender, "sender_type": "user"},
            **{k: ev[k] for k in ("root_id", "parent_id", "thread_id") if k in ev},
        )
        if not root and addressed:
            self.messages[ev["message_id"]]["mentions"] = [
                {"name": profile, "id": {"open_id": f"ou_{profile.replace('-', '_')}_bot"}}
            ]
        return ev

    def __call__(self, args: list[str], cwd: str | Path | None = None, timeout: float | None = None) -> dict[str, Any]:
        self.calls.append(list(args))
        if args[1:] == ["profile", "list"]:
            return {
                "returncode": 0,
                "stdout": json.dumps([{"name": p, "appId": a} for p, a in self.profile_apps.items()]),
                "stderr": "",
            }
        profile = args[args.index("--profile") + 1]
        if "auth" in args:
            data: dict[str, Any] = {
                "ok": True,
                "appId": self.profile_apps[profile],
                "identities": {
                    "bot": {
                        "available": self.bot_ready,
                        "verified": self.bot_ready,
                        "appName": profile,
                        "openId": f"ou_{profile.replace('-', '_')}_bot",
                    },
                    "user": {
                        "available": self.owner_ready,
                        "verified": self.owner_ready,
                        "openId": f"ou_{profile.replace('-', '_')}",
                    },
                },
            }
        elif "+chat-list" in args:
            data = {
                "ok": True,
                "data": {
                    "chats": [
                        {"chat_id": "oc_community", "name": "Community trial"},
                        {"chat_id": "oc_second", "name": "Second trial"},
                    ]
                },
            }
        elif "+chat-messages-list" in args:
            chat = args[args.index("--chat-id") + 1]
            start = args[args.index("--start") + 1] if "--start" in args else None
            end = args[args.index("--end") + 1]
            order = args[args.index("--order") + 1]
            lower = datetime.fromisoformat(start).timestamp() * 1000 if start else float("-inf")
            upper = datetime.fromisoformat(end).timestamp() * 1000
            rows = [
                dict(row)
                for row in tuple(self.messages.values())
                if row["chat_id"] == chat and lower <= int(row["create_time"]) <= upper
            ]
            rows.sort(key=lambda r: (int(r["create_time"]), r["message_id"]), reverse=order == "desc")
            data = {"ok": True, "identity": "bot", "data": {"messages": rows[:50], "has_more": False, "page_token": None}}
        elif "api" in args and "GET" in args:
            path = args[args.index("GET") + 1]
            ids = (
                json.loads(args[args.index("--params") + 1])["message_ids"]
                if path.endswith("/mget")
                else [path.rsplit("/", 1)[-1]]
            )
            messages = [dict(self.messages[ref]) for ref in ids]
            for msg in messages:
                if msg.get("msg_type") == "text" and "content" in msg and "body" not in msg:
                    msg["body"] = {"content": json.dumps({"text": msg.pop("content")})}
            data = {"code": 0, "data": {"items": messages}}
        elif "+messages-mget" in args:
            refs = args[args.index("--message-ids") + 1].split(",")
            messages = [
                self.messages[ref]
                if self.verify_replies or not ref.startswith("om_out_")
                else {**self.messages[ref], "body": {"content": json.dumps({"text": "not yet visible"})}}
                for ref in refs
            ]
            data = {"ok": True, "data": {"items": messages}}
        elif "+messages-resources-download" in args:
            if self.fail_download:
                return {"returncode": 1, "stdout": '{"ok":false}', "stderr": ""}
            assert cwd is not None
            out_path = Path(cwd) / args[args.index("--output") + 1]
            out_path.write_bytes(self.download_bytes)
            data = {"ok": True, "data": {"saved_path": str(out_path), "size_bytes": len(self.download_bytes)}}
        elif "+messages-edit" in args:
            ref = args[args.index("--message-id") + 1]
            content = args[args.index("--content") + 1]
            if "--dry-run" in args:
                data = {"ok": True, "api": [{"body": {"content": content, "msg_type": "post"}}]}
            else:
                self.messages[ref]["body"] = {"content": content}
                data = {"ok": True}
        elif "+messages-send" in args or "+messages-reply" in args:
            kind = "post" if "--content" in args else "text"
            content = (
                args[args.index("--content") + 1]
                if kind == "post"
                else json.dumps({"text": args[args.index("--text") + 1]})
            )
            text = (
                json.loads(content)["zh_cn"]["content"][0][0]["text"]
                if kind == "post"
                else json.loads(content)["text"]
            )
            if "--dry-run" in args:
                data = {"ok": True, "api": [{"body": {"content": content, "msg_type": kind}}]}
            else:
                delivery_id = (profile, args[args.index("--idempotency-key") + 1])
                if delivery_id in self.delivery_ids:
                    return {
                        "returncode": 0,
                        "stdout": json.dumps({"ok": True, "data": {"message_id": self.delivery_ids[delivery_id]}}),
                        "stderr": "",
                    }
                ref = f"om_out_{len(self.writes)}"
                self.delivery_ids[delivery_id] = ref
                self.writes.append((profile, text))
                target = self.messages[args[args.index("--message-id") + 1]] if "+messages-reply" in args else None
                self.messages[ref] = {
                    "message_id": ref,
                    "msg_type": kind,
                    "body": {"content": content},
                    "chat_id": target["chat_id"] if target else args[args.index("--chat-id") + 1],
                    "sender": {"id": self.profile_apps[profile], "sender_type": "app"},
                    "create_time": str(int(time.time() * 1000)),
                }
                if target:
                    root = target.get("root_id") or target["message_id"]
                    self.messages[ref].update(root_id=root, parent_id=target["message_id"], thread_id=f"omt_{root}")
                    self.topic_writes.append((target["chat_id"], root, text))
                if self.lose_next_reply:
                    self.lose_next_reply = False
                    raise OSError("synthetic lost provider response after write")
                data = {"ok": True, "data": {"message_id": ref}}
        elif "reactions" in args:
            ref = args[args.index("--message-id") + 1]
            if "create" in args:
                emoji = json.loads(args[args.index("--data") + 1])["reaction_type"]["emoji_type"]
                reaction = f"reaction_{len(self.reaction_creates)}"
                self.reaction_creates.append((profile, ref, emoji))
                self.reactions[reaction] = (profile, ref, emoji)
                data = {"ok": True, "data": {"reaction_id": reaction}}
            elif "delete" in args:
                reaction = args[args.index("--reaction-id") + 1]
                self.reactions.pop(reaction, None)
                data = {"ok": True}
            else:
                data = {
                    "ok": True,
                    "data": {
                        "items": [{"reaction_id": k} for k, v in self.reactions.items() if v[:2] == (profile, ref)],
                        "has_more": False,
                    },
                }
        else:
            pytest.fail(f"unexpected provider call: {args}")
        return {"returncode": 0, "stdout": json.dumps(data), "stderr": ""}


def _setup_private_harness(
    tmp_path: Path,
    *,
    workspaces: tuple[str, ...] = ("notes",),
    registry_goals: list[dict[str, Any]] | None = None,
    answer_text: str | None = None,
    codex_error_info: Any = None,
    retry_disconnects: int = 0,
    configure_profiles: tuple[str, ...] = ("notes-app", "steward-app"),
) -> tuple[ChatSessionStore, ChatRuntimeController, _FakeLarkProvider, LarkPrivateConversations, Path, list[Path]]:
    ws_paths: list[Path] = []
    for name in workspaces:
        ws = tmp_path / name
        ws.mkdir(parents=True, exist_ok=True)
        ws_paths.append(ws)
    capture = tmp_path / "requests.jsonl"
    fake = _build_fake_codex(
        tmp_path,
        capture_path=capture,
        answer_text=answer_text,
        codex_error_info=codex_error_info,
        retry_disconnects=retry_disconnects,
    )
    runtime_root = tmp_path / "runtime"
    registry_path = tmp_path / "registry.json"
    if registry_goals is not None:
        registry_path.write_text(
            json.dumps({"schema_version": "0.1", "runtime_root": str(runtime_root), "goals": registry_goals}),
            encoding="utf-8",
        )
    else:
        registry_path = tmp_path / "no-registry.json"
    contexts = ChatProjectContexts(ws_paths, workspace_grant="workspace_read")
    store = ChatSessionStore(runtime_root)
    runtime = ChatRuntimeController(
        store=store,
        codex_bin=str(fake),
        project_contexts=contexts,
        registry_path=registry_path,
    )
    provider = _FakeLarkProvider()
    bindings = ChatConversationBindings(
        root=store.root,
        project_contexts=contexts,
        observe=lambda profile: observe_lark_conversation_identity(profile=profile, runner=provider, cli_bin="lark-cli"),
        observe_group=lambda profile: observe_lark_conversation_identity(
            profile=profile, runner=provider, cli_bin="lark-cli", audience="group"
        ),
    )
    bindings.controller = runtime
    contexts.conversation_bindings = bindings
    first_project_ref = contexts.available()[0]["project_ref"]
    for profile in configure_profiles:
        bindings.configure(
            transport_ref=profile,
            project_ref=first_project_ref,
            executor_endpoint_id="codex",
        )
    transport = LarkPrivateConversations(
        controller=runtime,
        runtime_root=store.root.parent,
        runner=provider,
        cli_bin="lark-cli",
    )
    return store, runtime, provider, transport, capture, ws_paths


def _wait_for_condition(predicate: Any, *, timeout_sec: float = 8.0) -> None:
    deadline = time.monotonic() + timeout_sec
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_vt_lark_priv_01_owner_verification_allowlist_and_zero_leakage(tmp_path: Path) -> None:
    """VT-LARK-PRIV-01: Owner verification, allowlist/unverified-sender fail-closed refusal, and zero leakage."""
    store, runtime, provider, transport, _capture, ws_paths = _setup_private_harness(tmp_path)
    with closing(runtime):
        # 1. Identity verification enforces non-default profile, verified user for private, verified bot for group.
        with pytest.raises(ValueError, match="non-default"):
            observe_lark_conversation_identity(profile="default", runner=provider, cli_bin="lark-cli")

        provider.owner_ready = False
        group_id = observe_lark_conversation_identity(
            profile="notes-app", runner=provider, cli_bin="lark-cli", audience="group"
        )
        assert group_id["operator_ref"] != identity_ref(group_id["provider_ref"], "ou_notes_app")
        with pytest.raises(LarkOwnerIdentityUnavailable):
            observe_lark_conversation_identity(profile="notes-app", runner=provider, cli_bin="lark-cli")

        provider.bot_ready = False
        with pytest.raises(ValueError, match="App identity"):
            observe_lark_conversation_identity(
                profile="notes-app", runner=provider, cli_bin="lark-cli", audience="group"
            )
        provider.bot_ready = True
        provider.owner_ready = True

        # 2. Owner establishes a private session containing sensitive context.
        owner_ev = provider.event("notes-app", "owner-secret", "Private owner secret note")
        assert transport.admit("notes-app", owner_ev)["status"] == "durably_accepted"
        row = transport.core.pending()[0]
        assert runtime.wait_for_turn(session_id=row["session_id"], turn_id=row["turn_id"], timeout_sec=10)["status"] == "completed"
        assert transport.reconcile() == 1
        writes_after_owner = list(provider.writes)
        sessions_after_owner = len(store.list_sessions())
        assert sessions_after_owner == 1

        # 3. Unverified sender, cross-profile sender, and rotated app fail closed with zero leakage.
        stranger_ev = provider.event("notes-app", "stranger-msg", "Leak private secret")
        stranger_ev["sender_id"] = "ou_stranger"
        provider.messages[stranger_ev["message_id"]]["sender"]["id"] = "ou_stranger"
        assert transport.admit("notes-app", stranger_ev)["status"] == "audience_rejected"

        stranger_status = provider.event("notes-app", "stranger-status", "/status")
        stranger_status["sender_id"] = "ou_stranger"
        provider.messages[stranger_status["message_id"]]["sender"]["id"] = "ou_stranger"
        assert transport.admit("notes-app", stranger_status)["status"] == "audience_rejected"

        # Cross-profile event routed to steward-app fails closed.
        assert transport.admit("steward-app", owner_ev)["status"] == "audience_rejected"

        # Rotated app under existing profile name fails closed and drops out of active listener profiles.
        provider.profile_apps["notes-app"] = "cli_rotated_app"
        assert "notes-app" not in transport.profiles()
        rotated_ev = provider.event("notes-app", "after-rotation", "Should not run")
        assert transport.admit("notes-app", rotated_ev)["status"] == "audience_rejected"
        assert transport.reconcile() == 0
        assert provider.writes == writes_after_owner
        assert len(store.list_sessions()) == sessions_after_owner
        provider.profile_apps["notes-app"] = "cli_notes_app"

        # 4. Group audience allowlist: rejects unselected groups, unaddressed roots, private messages, and
        #    cannot expose private sessions or local workspace paths via group commands.
        runtime.codex_home = tmp_path / "isolated-group-home"
        runtime.codex_home.mkdir()
        binding = next(b for b in transport.bindings.read()["bindings"] if b["transport_ref"] == "notes-app")
        allowed_groups = [identity_ref(binding["provider_ref"], "oc_community")]
        transport.bindings.configure(
            transport_ref="notes-app",
            project_ref=binding["project_ref"],
            executor_endpoint_id="codex",
            audience="group",
            group_refs=allowed_groups,
            available_group_refs=allowed_groups,
        )
        for bad in (
            provider.event("notes-app", "private-to-group", "private query"),
            provider.topic("unselected-group", "hello", chat="oc_not_selected"),
            provider.topic("unaddressed-root", "ordinary chatter", addressed=False),
        ):
            assert transport.admit("notes-app", bad)["status"] in {"audience_rejected", "source_verification_failed"}

        # Bot-only group works even when owner user OAuth is logged out.
        provider.owner_ready = False
        root = provider.topic("grp-status-root", "/status")
        assert transport.admit("notes-app", root)["status"] == "command_recorded"
        for name, cmd in (("grp-agents", "/agents"), ("grp-agent", "/agent secret"), ("grp-proj", "/project")):
            assert transport.admit("notes-app", provider.topic(name, cmd, root=root["message_id"]))["status"] == "command_recorded"
        transport.reconcile()
        group_replies = "\n".join(text for _, text in provider.writes[len(writes_after_owner) :])
        assert str(ws_paths[0]) not in group_replies
        assert "Private owner secret note" not in group_replies
        assert "不能选择个人 Agent" in group_replies


def test_vt_lark_priv_02_dedup_topic_isolation_and_concurrent_queue_stop(tmp_path: Path) -> None:
    """VT-LARK-PRIV-02: Inbound deduplication, topic/app isolation, concurrent mention queuing, and `/stop` preemption."""
    store, runtime, provider, transport, capture, ws_paths = _setup_private_harness(tmp_path)
    with closing(runtime):
        # 1. Active slow turn + queued follow-up + `/status` + redelivered message_id deduplication.
        slow = provider.event("notes-app", "slow-turn", "wait for interrupt")
        assert transport.admit("notes-app", slow)["status"] == "durably_accepted"
        first = ChatExternalConversations(runtime).pending()[0]
        sid = first["session_id"]
        _wait_for_condition(lambda: (store.load_session(sid) or {}).get("active_turn_id") == first["turn_id"])

        queued = provider.event("notes-app", "queued-followup", "follow-up after stop")
        assert transport.admit("notes-app", queued)["status"] == "durably_accepted"
        assert len(store.queued_turns(sid)) == 1

        # Replaying the exact same message_id under a fresh event_id is idempotent (zero duplicate turns).
        assert transport.admit("notes-app", {**queued, "event_id": "redelivery_dup"})["status"] == "durably_accepted"
        assert len(store.queued_turns(sid)) == 1

        # `/status` executes immediately without starting a model turn and redacts local paths.
        status_ev = provider.event("notes-app", "mid-status", "/status")
        assert transport.admit("notes-app", status_ev)["status"] == "command_recorded"
        transport.reconcile()
        status_reply = next(text for prof, text in provider.writes if prof == "notes-app" and "排队消息：1 条" in text)
        assert str(ws_paths[0]) not in status_reply

        # 2. Second app (`steward-app`) runs independently without waiting on `notes-app` or sharing transcript.
        other = provider.event("steward-app", "other-app-msg", "different audience work")
        assert transport.admit("steward-app", other)["status"] == "durably_accepted"
        other_row = next(r for r in transport.core.pending() if r["message"] == "different audience work")
        assert runtime.wait_for_turn(session_id=other_row["session_id"], turn_id=other_row["turn_id"], timeout_sec=10)["status"] == "completed"
        transport.reconcile()
        assert any(prof == "steward-app" and text == "Runtime response." for prof, text in provider.writes)
        assert "different audience work" not in str(store.messages(sid))

        # 3. `/stop` preempts active turn, promotes queued follow-up to completion, and delivers once.
        stop_ev = provider.event("notes-app", "stop-cmd", "/stop")
        assert transport.admit("notes-app", stop_ev)["status"] == "command_recorded"
        queued_row = next(r for r in transport.core.pending() if r["message"] == "follow-up after stop")
        assert runtime.wait_for_turn(session_id=sid, turn_id=queued_row["turn_id"], timeout_sec=10)["status"] == "completed"
        transport.reconcile()
        writes_before_replay = list(provider.writes)
        # Replaying already-delivered event produces zero extra writes or turns.
        assert transport.admit("notes-app", {**queued, "event_id": "late_replay"})["status"] == "durably_accepted"
        transport.reconcile()
        assert provider.writes == writes_before_replay

        # 4. Native `@bot` mention while busy steers active turn; prose `@mention` stays queued.
        steerable = provider.event("notes-app", "steerable", "wait for steer")
        assert transport.admit("notes-app", steerable)["status"] == "durably_accepted"
        busy = next(r for r in transport.core.pending() if r["message"] == "wait for steer")
        _wait_for_condition(lambda: bool((store.load_turn(busy["session_id"], busy["turn_id"]) or {}).get("upstream_turn_id")))

        prose_ev = provider.event("notes-app", "prose-at", "@someone keep queued")
        assert transport.admit("notes-app", prose_ev)["status"] == "durably_accepted"
        assert len(store.queued_turns(busy["session_id"])) == 1

        steer_ev = provider.mention_event("notes-app", "live-steer", "@_user_1 pivot now")
        assert transport.admit("notes-app", steer_ev)["status"] == "command_recorded"
        ended_busy = runtime.wait_for_turn(session_id=busy["session_id"], turn_id=busy["turn_id"], timeout_sec=10)
        assert ended_busy["status"] == "completed"
        steer_row = next(r for r in transport.core.pending() if r.get("mention_delivery"))
        assert steer_row["session_id"] == busy["session_id"] and steer_row["turn_id"] == busy["turn_id"]
        assert steer_row["mention_delivery"]["action"] == "delivered"
        steer_packets = [json.loads(line) for line in capture.read_text().splitlines() if '"turn/steer"' in line]
        assert len(steer_packets) == 1 and steer_packets[0]["params"]["expectedTurnId"] == ended_busy["upstream_turn_id"]
        prose_row = next(r for r in transport.core.pending() if r["message"] == "@someone keep queued")
        assert runtime.wait_for_turn(session_id=busy["session_id"], turn_id=prose_row["turn_id"], timeout_sec=10)["status"] == "completed"
        transport.reconcile()

        # 5. `/new` replay cannot close a later session.
        new_ev = provider.event("notes-app", "cmd-new", "/new")
        transport.admit("notes-app", new_ev)
        after_new = provider.event("notes-app", "fresh-session-msg", "fresh start")
        transport.admit("notes-app", after_new)
        fresh_row = next(r for r in transport.core.pending() if r["message"] == "fresh start")
        assert fresh_row["session_id"] != sid
        transport.admit("notes-app", new_ev)
        assert store.load_session(fresh_row["session_id"])["status"] != "closed"
        assert runtime.wait_for_turn(session_id=fresh_row["session_id"], turn_id=fresh_row["turn_id"], timeout_sec=10)["status"] == "completed"

        # 6. Group topic isolation: two topics under the same group bind to isolated sessions & thread replies.
        runtime.codex_home = tmp_path / "group-codex-home"
        runtime.codex_home.mkdir()
        binding = next(b for b in transport.bindings.read()["bindings"] if b["transport_ref"] == "notes-app")
        refs = [identity_ref(binding["provider_ref"], "oc_community")]
        transport.bindings.configure(
            transport_ref="notes-app",
            project_ref=binding["project_ref"],
            executor_endpoint_id="codex",
            audience="group",
            group_refs=refs,
            available_group_refs=refs,
        )
        root_a = provider.topic("topic-a", "topic alpha question")
        root_b = provider.topic("topic-b", "topic beta question")
        assert transport.admit("notes-app", root_a)["status"] == "durably_accepted"
        assert transport.admit("notes-app", root_b)["status"] == "durably_accepted"
        row_a = next(r for r in transport.core.pending() if r["message"].endswith("topic alpha question"))
        row_b = next(r for r in transport.core.pending() if r["message"].endswith("topic beta question"))
        assert row_a["session_id"] != row_b["session_id"]
        assert runtime.wait_for_turn(session_id=row_a["session_id"], turn_id=row_a["turn_id"], timeout_sec=10)["status"] == "completed"
        assert runtime.wait_for_turn(session_id=row_b["session_id"], turn_id=row_b["turn_id"], timeout_sec=10)["status"] == "completed"
        transport.reconcile()
        # Follow-ups in each topic reuse their respective topic session and reply strictly into that topic thread.
        follow_a = provider.topic("topic-a-follow", "alpha follow-up", root=root_a["message_id"])
        follow_b = provider.topic("topic-b-follow", "beta follow-up", root=root_b["message_id"])
        assert transport.admit("notes-app", follow_a)["status"] == "durably_accepted"
        assert transport.admit("notes-app", follow_b)["status"] == "durably_accepted"
        frow_a = next(r for r in transport.core.pending() if r["message"].endswith("alpha follow-up"))
        frow_b = next(r for r in transport.core.pending() if r["message"].endswith("beta follow-up"))
        assert frow_a["session_id"] == row_a["session_id"]
        assert frow_b["session_id"] == row_b["session_id"]
        assert runtime.wait_for_turn(session_id=frow_a["session_id"], turn_id=frow_a["turn_id"], timeout_sec=10)["status"] == "completed"
        assert runtime.wait_for_turn(session_id=frow_b["session_id"], turn_id=frow_b["turn_id"], timeout_sec=10)["status"] == "completed"
        transport.reconcile()
        reply_roots = {r_id for _chat, r_id, _txt in provider.topic_writes}
        assert {root_a["message_id"], root_b["message_id"]}.issubset(reply_roots)
        assert capture.is_file()


def test_vt_lark_priv_03_outbound_receipt_retry_terminal_notice_and_restart(tmp_path: Path) -> None:
    """VT-LARK-PRIV-03: Outbound receipt verification, retry/terminal failure boundaries, and restart recovery."""
    # Phase A: Outbound readback verification + lost provider response + restart recovery without duplicate sends.
    store, runtime, provider, transport, capture, _ws = _setup_private_harness(tmp_path / "phase-a")
    with closing(runtime):
        ev = provider.event("notes-app", "verify-receipt", "Explain architecture")
        assert transport.admit("notes-app", ev)["status"] == "durably_accepted"
        row = transport.core.pending()[0]
        assert runtime.wait_for_turn(session_id=row["session_id"], turn_id=row["turn_id"], timeout_sec=10)["status"] == "completed"

        # Readback temporarily cannot see the outbound message -> reconcile returns 0 and never double-sends.
        provider.verify_replies = False
        assert transport.reconcile() == 0
        assert len(provider.writes) == 1
        assert transport.reconcile() == 0
        assert len(provider.writes) == 1

        # Restart transport facade once readback recovers -> verifies existing receipt with zero extra sends/turns.
        provider.verify_replies = True
        restarted = LarkPrivateConversations(
            controller=runtime, runtime_root=store.root.parent, runner=provider, cli_bin="lark-cli"
        )
        assert restarted.reconcile() == 1
        assert restarted.reconcile() == 0
        assert len(provider.writes) == 1

        # Lost provider response after write converges via idempotency key without duplicate replies.
        ev2 = provider.event("notes-app", "lost-reply", "Second question")
        assert restarted.admit("notes-app", ev2)["status"] == "durably_accepted"
        row2 = next(r for r in restarted.core.pending() if r["message"] == "Second question")
        assert runtime.wait_for_turn(session_id=row2["session_id"], turn_id=row2["turn_id"], timeout_sec=10)["status"] == "completed"
        provider.lose_next_reply = True
        restarted.reconcile()
        assert len(provider.writes) == 2
        restarted.reconcile()
        assert len(provider.writes) == 2

        # Owner-login outage captures message with single cooldown notice and recovers once after restart.
        provider.owner_ready = False
        outage_ev = provider.event("notes-app", "during-outage", "Queued while logged out")
        assert restarted.admit("notes-app", outage_ev)["status"] == "owner_login_unavailable"
        writes_during_outage = len(provider.writes)
        assert writes_during_outage == 3
        restarted_again = LarkPrivateConversations(
            controller=runtime, runtime_root=store.root.parent, runner=provider, cli_bin="lark-cli"
        )
        assert restarted_again.reconcile() == 0
        assert len(provider.writes) == writes_during_outage
        provider.owner_ready = True
        restarted_again.reconcile()
        outage_row = next(r for r in restarted_again.core.pending() if r["message"] == "Queued while logged out")
        assert runtime.wait_for_turn(session_id=outage_row["session_id"], turn_id=outage_row["turn_id"], timeout_sec=10)["status"] == "completed"
        assert restarted_again.reconcile() == 1
        assert restarted_again.reconcile() == 0
        starts = [json.loads(line) for line in capture.read_text().splitlines() if '"turn/start"' in line]
        assert len(starts) == 3

    # Phase B: Terminal capacity & disconnect failures preserve session, redact internals, and never auto-replay.
    store_b, runtime_b, provider_b, transport_b, capture_b, _ws_b = _setup_private_harness(
        tmp_path / "phase-b",
        codex_error_info={"responseStreamDisconnected": {"httpStatusCode": None}},
        retry_disconnects=3,
    )
    with closing(runtime_b):
        fail_ev = provider_b.event("notes-app", "disconnect-fail", "typed terminal failure")
        assert transport_b.admit("notes-app", fail_ev)["status"] == "durably_accepted"
        fail_row = transport_b.core.pending()[0]
        sid_b, tid_b = fail_row["session_id"], fail_row["turn_id"]
        turn = runtime_b.wait_for_turn(session_id=sid_b, turn_id=tid_b, timeout_sec=10)
        assert turn["status"] == "failed" and turn["error_code"] == "upstream_transport_failure"
        events = store_b.events_after(sid_b, tid_b, None)
        assert sum(bool(r.get("payload", {}).get("retry")) for r in events) == 3
        thread_b = store_b.load_session(sid_b)["upstream_thread_id"]

        provider_b.verify_replies = False
        assert transport_b.reconcile() == 0
        terminal_notice = provider_b.writes[-1][1]
        assert "响应连接失败" in terminal_notice and "原会话已保留" in terminal_notice
        assert "private" not in terminal_notice and "Partial answer" not in terminal_notice

        provider_b.verify_replies = True
        restarted_b = LarkPrivateConversations(
            controller=runtime_b, runtime_root=store_b.root.parent, runner=provider_b, cli_bin="lark-cli"
        )
        assert restarted_b.reconcile() == 1
        assert restarted_b.reconcile() == 0
        assert len(provider_b.writes) == 1
        # Zero model replay across restart; next human message continues the exact same session/thread.
        starts_b = [json.loads(line) for line in capture_b.read_text().splitlines() if '"turn/start"' in line]
        assert len(starts_b) == 1
        follow_ev = provider_b.event("notes-app", "after-fail", "continue in preserved session")
        assert restarted_b.admit("notes-app", follow_ev)["status"] == "durably_accepted"
        follow_row = next(r for r in restarted_b.core.pending() if r["turn_id"] != tid_b)
        assert follow_row["session_id"] == sid_b
        assert runtime_b.wait_for_turn(session_id=sid_b, turn_id=follow_row["turn_id"], timeout_sec=10)["status"] == "completed"
        assert store_b.load_session(sid_b)["upstream_thread_id"] == thread_b


def test_vt_lark_priv_04_media_attachments_malformed_events_and_bot_loop_guard(tmp_path: Path) -> None:
    """VT-LARK-PRIV-04: Media/image/file handling, malformed event fail-closed checks, and bot-loop guard invariants."""
    sanitized_source = 'Author @source_account; Untrusted <at id="unknown">label</at>\\nNext'
    expected_display = 'Author ＠source_account; Untrusted ‹at id="unknown">label‹/at>\nNext'
    store, runtime, provider, transport, capture, _ws = _setup_private_harness(
        tmp_path,
        answer_text=sanitized_source,
    )
    with closing(runtime):
        # 1. Bot-loop guard: inbound message with sender_type="app" fails closed before capture/execution.
        bot_echo = provider.event("notes-app", "bot-echo", "hello from bot")
        assert transport.admit("notes-app", {**bot_echo, "sender_type": "app"})["status"] == "audience_rejected"
        assert transport.core.pending() == [] and store.list_sessions() == [] and provider.writes == []

        # 2. Unsupported media (`file`, `audio`) records fail-closed notice without starting a model turn.
        file_ev = provider.event("notes-app", "unsupported-file", "", kind="file")
        assert transport.admit("notes-app", file_ev)["status"] == "command_recorded"
        assert transport.reconcile() == 1
        assert len(provider.writes) == 1 and "未提交执行" in provider.writes[0][1]
        assert store.list_sessions() == []
        # Replay of unsupported media produces zero duplicate notices.
        assert transport.admit("notes-app", {**file_ev, "event_id": "dup-file"})["status"] == "command_recorded"
        transport.reconcile()
        assert len(provider.writes) == 1

        # 3. Supported image/post attachment downloads image bytes once and forwards `data_url` to the model.
        img_ev = provider.event("notes-app", "diagram-post", "Inspect diagram\n![Image](img_example)", kind="post")
        assert transport.admit("notes-app", img_ev)["status"] == "durably_accepted"
        img_row = next(r for r in transport.core.pending() if r.get("attachments"))
        result = runtime.wait_for_turn(session_id=img_row["session_id"], turn_id=img_row["turn_id"], timeout_sec=10)
        assert result["status"] == "completed"
        assert result["attachments"][0]["data_url"] == _PNG_DATA_URL
        assert transport.reconcile() == 1

        # Outbound presentation sanitization neutralizes `@handle` and `<at>` tags while keeping canonical text in Core.
        assert provider.writes[-1] == ("notes-app", expected_display)
        assert store.load_turn(img_row["session_id"], img_row["turn_id"])["response"]["message"] == sanitized_source

        # 4. Malformed / conflicting / literal-JSON events and path-traversal guards fail closed.
        literal = '{"text":"this is literal user text"}'
        lit_ev = provider.event("notes-app", "literal-json", literal)
        assert transport.admit("notes-app", lit_ev)["status"] == "durably_accepted"
        lit_row = next(r for r in transport.core.pending() if r["message"] == literal)
        assert runtime.wait_for_turn(session_id=lit_row["session_id"], turn_id=lit_row["turn_id"], timeout_sec=10)["status"] == "completed"

        mismatched = provider.event("notes-app", "type-mismatch", "claimed text")
        provider.messages[mismatched["message_id"]]["msg_type"] = "image"
        assert transport.admit("notes-app", mismatched)["status"] == "source_conflict"

        # Invalid/path-traversal binding_id rejected fail-closed before touching core admission storage.
        binding = next(b for b in transport.bindings.read()["bindings"] if b["transport_ref"] == "notes-app")
        src = {"source_ref": "a" * 24, "sender_ref": binding["operator_ref"], "private_human_message": True}
        for bad_bid in ("../../outside", ""):
            with pytest.raises(ValueError, match="invalid external conversation source reference"):
                transport.core.admit(binding_id=bad_bid, source=src, request_ref="b" * 24, message="must not execute")

        # Unreadable local profile inventory raises OSError (unknown, never silently dropped).
        original_runner = transport.runner
        for bad_inv in (
            {"returncode": 1, "stdout": "", "timed_out": True},
            {"returncode": 0, "stdout": "not JSON"},
            {"returncode": 0, "stdout": "{}"},
        ):
            transport.runner = lambda *_a, _r=bad_inv: _r
            with pytest.raises(OSError, match="configuration could not be read"):
                transport.profiles()
        transport.runner = original_runner

        # 5. Goal-topic consumer dispatches p2p private events to `private_admitter`, never calling Goal `answer`.
        p2p_ev = {"chat_type": "p2p", "message_type": "text", "message_id": "om_p2p_dispatch"}
        admitted: list[tuple[str, dict[str, Any]]] = []
        poll_res = poll_lark_goal_topic_profile_once(
            profile="notes-app",
            snapshot={"private_profiles": {"notes-app": {"cli_bin": "lark-cli", "provider_ref": "a" * 24}}},
            runtime_root=".",
            answer=lambda *_: pytest.fail("ordinary private chat must not invoke Goal answer"),
            consume_runner=lambda _args: {"returncode": 0, "stdout": json.dumps(p2p_ev)},
            private_admitter=lambda prof, ev: admitted.append((prof, ev)) or {"status": "durably_accepted"},
        )
        assert poll_res["event_statuses"] == ["durably_accepted"]
        assert admitted == [("notes-app", p2p_ev)]
        assert capture.is_file()


def test_vt_lark_priv_05_goal_steward_routing_scope_rebinding_and_revocation(tmp_path: Path) -> None:
    """VT-LARK-PRIV-05: Goal/Steward binding routing, changed portfolio scope rebinding, and revocation non-delivery."""
    ws_alpha = tmp_path / "alpha"
    ws_beta = tmp_path / "beta"
    ws_alpha.mkdir()
    ws_beta.mkdir()
    goals = [
        {"id": "goal-alpha", "repo": str(ws_alpha)},
        {"id": "goal-beta", "repo": str(ws_beta)},
    ]
    store, runtime, provider, transport, _capture, _ws = _setup_private_harness(
        tmp_path,
        workspaces=("alpha", "beta"),
        registry_goals=goals,
        configure_profiles=(),
    )
    with closing(runtime):
        refs = {Path(row["workspace_path"]).name: row["project_ref"] for row in runtime.project_contexts.available()}
        ref_alpha, ref_beta = refs["alpha"], refs["beta"]

        # 1. Configure ordinary project binding on `notes-app` and steward binding (`all_registered`) on `steward-app`.
        proj_binding = transport.bindings.configure(
            transport_ref="notes-app",
            project_ref=ref_alpha,
            executor_endpoint_id="codex",
            context_kind="project",
        )
        steward_binding = transport.bindings.configure(
            transport_ref="steward-app",
            project_ref=ref_alpha,
            executor_endpoint_id="codex",
            context_kind="steward",
            goal_scope="all_registered",
        )
        assert set(transport.profiles()) == {"notes-app", "steward-app"}

        # Steward binding resolves portfolio goals dynamically while ordinary project stays `goal_id is None`.
        steward_src = {
            "source_ref": "c" * 24,
            "sender_ref": steward_binding["operator_ref"],
            "private_human_message": True,
        }
        resolved_all = transport.bindings.resolve(binding_id=steward_binding["binding_id"], **steward_src)
        assert resolved_all["context"]["kind"] == "bound_steward"
        assert sorted(resolved_all["context"]["goal_ids"]) == ["goal-alpha", "goal-beta"]

        proj_ev = provider.event("notes-app", "alpha-q", "Check alpha project")
        assert transport.admit("notes-app", proj_ev)["status"] == "durably_accepted"
        proj_row = transport.core.pending()[0]
        assert runtime.wait_for_turn(session_id=proj_row["session_id"], turn_id=proj_row["turn_id"], timeout_sec=10)["status"] == "completed"
        assert store.load_session(proj_row["session_id"])["goal_id"] is None
        assert store.load_session(proj_row["session_id"])["project_context"]["workspace_path"] == str(ws_alpha)

        # 2. Rebind steward portfolio scope (`all_registered` -> `selected`) and rebind project (`alpha` -> `beta`).
        rebound_steward = transport.bindings.configure(
            transport_ref="steward-app",
            project_ref=ref_alpha,
            executor_endpoint_id="codex",
            context_kind="steward",
            goal_scope="selected",
        )
        assert rebound_steward["goal_scope"] == "selected"
        resolved_sel = transport.bindings.resolve(binding_id=rebound_steward["binding_id"], **steward_src)
        assert resolved_sel["context"]["goal_ids"] == []

        rebound_proj = transport.bindings.configure(
            transport_ref="notes-app",
            project_ref=ref_beta,
            executor_endpoint_id="codex",
            context_kind="project",
        )
        assert rebound_proj["binding_id"] != proj_binding["binding_id"]
        beta_ev = provider.event("notes-app", "beta-q", "Check beta project")
        assert transport.admit("notes-app", beta_ev)["status"] == "durably_accepted"
        beta_row = next(r for r in transport.core.pending() if r["message"] == "Check beta project")
        assert beta_row["session_id"] != proj_row["session_id"]
        assert runtime.wait_for_turn(session_id=beta_row["session_id"], turn_id=beta_row["turn_id"], timeout_sec=10)["status"] == "completed"
        assert store.load_session(beta_row["session_id"])["project_context"]["workspace_path"] == str(ws_beta)

        # 3. Disconnecting a binding immediately blocks outbound delivery even for an ALREADY-COMPLETED turn!
        writes_before_disconnect = list(provider.writes)
        transport.bindings.disconnect(rebound_proj["binding_id"], expected_revision=transport.bindings.read()["revision"])
        assert set(transport.profiles()) == {"steward-app"}
        assert transport.reconcile() == 0
        assert provider.writes == writes_before_disconnect
        assert transport.admit("notes-app", provider.event("notes-app", "after-dc", "blocked"))["status"] == "audience_rejected"

        # 4. Revocation mid-source-read (between `+messages-mget` and Core admission) prevents native admission.
        steward_ev = provider.event("steward-app", "revoked-mid-read", "must not execute")

        def revoke_after_read(args: list[str], cwd: str | Path | None = None, timeout: float | None = None) -> dict[str, Any]:
            res = provider(args, cwd, timeout)
            if "+messages-mget" in args:
                transport.bindings.disconnect(
                    rebound_steward["binding_id"],
                    expected_revision=transport.bindings.read()["revision"],
                )
            return res

        transport.runner = revoke_after_read
        assert transport.admit("steward-app", steward_ev)["status"] == "command_rejected"
        assert not any(r.get("message") == "must not execute" for r in transport.core.pending())
        assert provider.writes == writes_before_disconnect
