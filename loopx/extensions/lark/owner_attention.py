"""Automatic owner notices on an existing Core-authorized private steward.

Native Todo readers and the typed planner own discovery. This provider adapter
stores only settings, frozen intents and independently verified delivery facts.
It starts no listener, model Turn, delegated task or heartbeat.
"""
from __future__ import annotations

import hashlib
from importlib import import_module
import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "_read_json": ("loopx.chat.store", "_read_json"),
    "CanonicalAuthorityRequired": ("loopx.control_plane.coordination.local_authority", "CanonicalAuthorityRequired"),
    "effect_runtime_result": ("loopx.control_plane.effect_runtime", "effect_runtime_result"),
    "list_goal_todos": ("loopx.control_plane.todos.list_readback", "list_goal_todos"),
    "exclusive_file_lock": ("loopx.file_lock", "exclusive_file_lock"),
    "try_exclusive_file_lock": ("loopx.file_lock", "try_exclusive_file_lock"),
    "write_json_atomic": ("loopx.file_lock", "write_json_atomic"),
    "call": ("loopx.extensions.lark.goal_channel_transport", "call"),
    "json_payload": ("loopx.extensions.lark.goal_channel_transport", "json_payload"),
    "lark_args": ("loopx.extensions.lark.goal_channel_transport", "lark_args"),
    "_message": ("loopx.extensions.lark.inbox_reply", "_message"),
    "lark_readback_matches_outbound": ("loopx.extensions.lark.outbound", "lark_readback_matches_outbound"),
    "present_lark_conversation_text": ("loopx.extensions.lark.outbound", "present_lark_conversation_text"),
}


def _resolve(name: str) -> Any:
    if name in globals():
        return globals()[name]
    target = _LAZY_IMPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    return getattr(import_module(module_name), attr_name)


def __getattr__(name: str) -> Any:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))


class LarkOwnerAttention:
    def __init__(self, transport: Any) -> None:
        self.transport = transport
        self.root = transport.core.controller.store.root / "lark-owner-attention"

    def _path(self, binding_id: str) -> Path:
        if not re.fullmatch(r"[a-f0-9]{24}", binding_id):
            raise ValueError("select an existing private steward")
        return self.root / f"{binding_id}.json"

    @staticmethod
    def _empty() -> dict[str, Any]:
        return {"schema_version": "lark_owner_attention_v0", "revision": 0, "enabled": False,
                "initialized": False, "subjects": [], "outbox": [], "last_checked_at": None,
                "error_code": None}

    def _read(self, path: Path) -> dict[str, Any]:
        state = _resolve("_read_json")(path) if path.exists() else self._empty()
        if state.get("schema_version") != "lark_owner_attention_v0":
            raise ValueError("owner notification state is unavailable")
        return state

    @staticmethod
    def _write(path: Path, state: dict[str, Any]) -> None:
        # Cold receipts retain full intent/proof without feeding a growing
        # history back through every planning RPC. Subject generations remain
        # in the hot journal, so compaction cannot re-notify an unchanged task.
        read_json = _resolve("_read_json")
        write_atomic = _resolve("write_json_atomic")
        for row in state["outbox"]:
            if row["status"] not in {"delivered", "superseded"}:
                continue
            receipt = path.parent / "receipts" / path.stem / f"{row['id']}.json"
            if receipt.exists():
                saved = read_json(receipt)
                if any(saved.get(key) != row.get(key) for key in ("id", "key", "digest", "intent", "message_id", "status")):
                    raise ValueError("notification receipt identity changed")
            else:
                write_atomic(receipt, row, mode=0o600, directory_mode=0o700, fsync_directory=True)
        state["outbox"] = [row for row in state["outbox"] if row["status"] not in {"delivered", "superseded"}]
        write_atomic(path, state, mode=0o600, directory_mode=0o700, fsync_directory=True)

    def health(self, binding_id: str) -> dict[str, Any]:
        try:
            state = self._read(self._path(binding_id))
            return dict(_resolve("effect_runtime_result")("presentation.owner_attention.health", {"state": state}))
        except (ValueError, OSError, KeyError, TypeError, RuntimeError):
            return {"available": False, "error_code": "notification_state_unavailable"}

    def has_enabled(self) -> bool:
        """A local setting alone activates work; installation never reserves IO."""
        for path in self.root.glob("*.json"):
            if not re.fullmatch(r"[a-f0-9]{24}", path.stem):
                continue
            try:
                if self._read(path).get("enabled") is True:
                    return True
            except (ValueError, OSError, KeyError, TypeError):
                continue
        return False

    def _binding(self, binding_id: str, expected_revision: int | None = None) -> dict[str, Any]:
        current = self.transport.bindings.read()
        if expected_revision is not None and current["revision"] != expected_revision:
            raise ValueError("the connection changed; refresh before changing notifications")
        row = next((row for row in current["bindings"] if row["binding_id"] == binding_id), None)
        if (not row or row.get("enabled") is not True or row.get("context_kind") != "steward"
                or row.get("audience", "owner") != "owner" or row.get("grant") != "portfolio_read"):
            raise ValueError("notifications require an authorized owner private steward")
        return row

    def _route(self, binding: dict[str, Any], saved: dict[str, Any] | None = None, *,
               session_id: str | None = None, source_ref: str | None = None) -> dict[str, Any]:
        read_json = _resolve("_read_json")
        candidates = [saved] if saved is not None else (
            read_json(path) for path in sorted(self.transport.root.glob("*.json"), reverse=True)
            if re.fullmatch(r"[a-f0-9]{24}", path.stem))
        for record in candidates:
            if not isinstance(record, dict):
                continue
            event = record.get("event") or {}
            if (record.get("binding_id") != binding["binding_id"]
                    or record.get("profile") != binding["transport_ref"]
                    or event.get("chat_type") != "p2p" or event.get("sender_type") != "user"
                    or not re.fullmatch(r"[a-f0-9]{24}", str(record.get("request_ref") or ""))):
                continue
            if not (self.transport.core.root / f"{record['request_ref']}.json").exists():
                continue
            native = self.transport.core.read_request(record["request_ref"])
            if (native.get("binding_id") != binding["binding_id"] or native.get("source") != record.get("source")
                    or native.get("origin", "lark") != "lark"
                    or native.get("status") in {"prepared", "rejected"}):
                continue
            # A report belongs to one prepared actor, even when this private
            # chat has older Sessions. Core owns the Session correlation; a
            # transport receipt's filename or copied session_id cannot select it.
            if ((session_id is not None and native.get("session_id") != session_id)
                    or (source_ref is not None and (native.get("source") or {}).get("source_ref") != source_ref)):
                continue
            selected = self.transport.bindings.resolve(binding_id=binding["binding_id"],
                **record["source"], include_observation=True)
            if not self.transport._source_message(record, selected=selected, render_content=False):
                continue
            # Retain the exact canonical original source; never accept a chat
            # ID or App supplied by the settings request or a Todo body.
            return {**{key: record[key] for key in ("request_ref", "binding_id", "profile", "source")},
                    "bot_app_id": selected["observation"]["bot_app_id"],
                    "event": {key: event[key] for key in ("message_id", "chat_id", "chat_type", "sender_type", "sender_id")}}
        raise ValueError("send a message to this private steward before enabling notifications")

    def _snapshot(self, binding: dict[str, Any]) -> dict[str, Any]:
        controller = self.transport.core.controller
        if controller.registry_path is None:
            raise ValueError("the steward registry is unavailable")
        # Scope enumeration remains all-or-nothing. A failed authority read
        # inside that grant is a missing Goal, never an empty Todo list.
        scope = self.transport.bindings.goal_scope_ids(binding)
        goals, unavailable, failures = [], [], []
        for goal_id in scope:
            try:
                goals.append({"goal_id": goal_id, "todos": self._goal_todos(goal_id),
                              "failures": self._goal_failures(goal_id)})
            except (ValueError, OSError, KeyError, TypeError, RuntimeError) as exc:
                unavailable.append(goal_id)
                # Only native error codes reach health; exception messages may
                # contain private paths, credentials or untrusted source text.
                failures.append({"goal_id": goal_id, "error_code": "canonical_authority_required"
                                 if isinstance(exc, _resolve("CanonicalAuthorityRequired")) else "source_unavailable"})
        return {"goals": goals, "scope_goal_ids": scope, "unavailable_goal_ids": unavailable,
                "source_complete": not unavailable, "source_failures": failures}

    def _goal_todos(self, goal_id: str) -> list[dict[str, Any]]:
        list_todos = _resolve("list_goal_todos")
        controller = self.transport.core.controller
        args = dict(registry_path=controller.registry_path, goal_id=goal_id,
                    runtime_root_arg=str(controller.coordination_runtime_root), role="user")
        listing = list_todos(**args)
        if listing.get("ok") is not True or listing.get("todo_count") != len(listing.get("todos", [])):
            raise ValueError("the native Todo source is incomplete")
        todos = []
        refs = _resolve("effect_runtime_result")("presentation.owner_attention.references", {"goal_id": goal_id, "todos": listing["todos"]})
        for todo_id in refs["todo_ids"]:
            detail = list_todos(**args, todo_id=todo_id)
            if detail.get("ok") is not True or not detail.get("matched") or not isinstance(detail.get("todo"), dict):
                raise ValueError("a native Todo changed while reading")
            todos.append(detail["todo"])
        return todos

    def _goal_failures(self, goal_id: str) -> list[dict[str, Any]]:
        list_todos = _resolve("list_goal_todos")
        controller = self.transport.core.controller
        args = dict(registry_path=controller.registry_path, goal_id=goal_id,
                    runtime_root_arg=str(controller.coordination_runtime_root), status="blocked")
        listing = list_todos(**args)
        if listing.get("ok") is not True or listing.get("todo_count") != len(listing.get("todos", [])):
            raise ValueError("the native terminal Todo source is incomplete")
        failures = []
        for reference in listing["todos"]:
            # List rows may be compact. Exact reads own complete outcome terms.
            detail = list_todos(**args, todo_id=reference["todo_id"])
            if detail.get("ok") is not True or not detail.get("matched") or not isinstance(detail.get("todo"), dict):
                raise ValueError("a native terminal Todo changed while reading")
            todo = detail["todo"]
            if todo.get("status") != "blocked" or todo.get("done") or todo.get("superseded_by"):
                continue
            outcomes = [row for row in todo.get("decision_scope_outcomes", [])
                        if row.get("outcome") in {"reject", "cancel"}]
            if not outcomes:
                continue
            # Without complete timestamps the authoritative list order wins.
            latest = outcomes[-1]
            if all(row.get("recorded_at") for row in outcomes):
                latest = max(enumerate(outcomes), key=lambda pair: (
                    datetime.fromisoformat(pair[1]["recorded_at"].replace("Z", "+00:00")).timestamp(), pair[0]))[1]
            failure = {"todo_id": todo["todo_id"], "text": todo["text"], "outcome": latest["outcome"],
                       "reason": latest.get("reason", todo.get("reason", "")),
                       "terminal_outcome_count": len(outcomes),
                       # Only typed identity fields participate; never copy private outcome prose.
                       "terminal_outcome_identities": sorted(
                           [{key: row[key] for key in ("decision_scope", "outcome", "source_todo_id")
                             if key in row} for row in outcomes],
                           key=lambda row: json.dumps(row, sort_keys=True))}
            evidence = latest.get("evidence", todo.get("evidence"))
            if evidence is not None:
                failure["evidence"] = evidence
            failures.append(failure)
        return failures

    @staticmethod
    def _plan(state: dict[str, Any], snapshot: dict[str, Any]) -> dict[str, Any]:
        return dict(_resolve("effect_runtime_result")("presentation.owner_attention.plan",
                    {"state": state, **snapshot}))

    @staticmethod
    def _observe(state: dict[str, Any], row: dict[str, Any], event: str, **facts: Any) -> dict[str, Any]:
        return dict(_resolve("effect_runtime_result")("presentation.owner_attention.observe",
                    {"state": state, "id": row["id"], "event": event, "now": time.time(), **facts}))

    def configure(self, *, binding_id: str, binding_revision: int, revision: int, enabled: bool) -> None:
        if (type(enabled) is not bool or type(revision) is not int or type(binding_revision) is not int):
            raise ValueError("select the current notification settings")
        path = self._path(binding_id)
        with _resolve("exclusive_file_lock")(path, operation="configure_owner_notifications"):
            binding = self._binding(binding_id, binding_revision)
            state = self._read(path)
            if state["revision"] != revision:
                raise ValueError("notification settings changed; refresh first")
            if enabled and not state["enabled"]:
                # First enable baselines existing tasks, avoiding an unsolicited
                # historical burst. Re-enable retains pending/unknown receipts.
                state["route"] = self._route(binding, state.get("route"))
                state = self._plan(state, self._snapshot(binding))
            state.update(enabled=enabled, revision=revision + 1)
            self._write(path, state)

    def _verify(self, row: dict[str, Any], route: dict[str, Any], binding: dict[str, Any]) -> dict[str, Any] | None:
        observed = self.transport.bindings.observe(route["profile"])
        if observed["provider_ref"] != binding["provider_ref"] or observed["operator_ref"] != binding["operator_ref"]:
            return None
        result = _resolve("call")(self.transport.runner, _resolve("lark_args")(cli_bin=self.transport.cli_bin, profile=route["profile"],
            tail=["im", "+messages-mget", "--message-ids", row["message_id"], "--as", "bot", "--no-reactions", "--format", "json"]))
        message = _resolve("_message")(_resolve("json_payload")(result), row["message_id"])
        sender = message.get("sender", {}) if message else {}
        matches = bool(result.get("returncode") == 0 and message and not message.get("deleted")
                    and message.get("chat_id") == route["event"]["chat_id"] and sender.get("sender_type") == "app"
                    and sender.get("id") == observed["bot_app_id"]
                    and _resolve("lark_readback_matches_outbound")(outbound_text=row["intent"]["text"], message=message))
        return {"message_id": row["message_id"], "chat_id": message["chat_id"], "app_id": sender["id"],
                "message_sha256": hashlib.sha256(json.dumps(message, sort_keys=True, ensure_ascii=False).encode()).hexdigest()} if matches else None

    def reconcile(self) -> int:
        try_lock = _resolve("try_exclusive_file_lock")
        verified = 0
        # Each binding has one fenced outbox across processes. The caller uses
        # the existing bounded outbound pool, never a new message consumer.
        for path in sorted(self.root.glob("*.json")):
            if not re.fullmatch(r"[a-f0-9]{24}", path.stem):
                continue
            with try_lock(path, operation="deliver_owner_notifications") as acquired:
                if not acquired:
                    continue
                try:
                    state = self._read(path)
                except (ValueError, OSError, KeyError, TypeError):
                    continue  # one unreadable binding cannot starve other outboxes
                if not state["enabled"]:
                    continue
                try:
                    binding = self._binding(path.stem)
                    state = self._plan(state, self._snapshot(binding))
                    state["last_checked_at"] = time.time()
                    self._write(path, state)
                    ready = [row["id"] for row in state["outbox"] if row["status"] in {"pending", "unconfirmed"}
                             and (row["status"] != "pending" or row.get("source_current") is True)
                             and float(row.get("next_attempt_at", 0)) <= time.time()
                             and (row["status"] == "pending" or row.get("message_id"))][:2]
                    for notice_id in ready:
                        # Withdrawals and scope revocations are checked again
                        # before each write, including after slow provider IO.
                        binding = self._binding(path.stem)
                        state = self._plan(state, self._snapshot(binding))
                        self._write(path, state)
                        row = next((row for row in state["outbox"] if row["id"] == notice_id), None)
                        if (row is None or row["status"] not in {"pending", "unconfirmed"}
                                or (row["status"] == "pending" and row.get("source_current") is not True)):
                            continue
                        # New writes need current Todo terms. Readback only
                        # verifies the already-frozen effect on its original
                        # authorized route, even if that Todo was withdrawn.
                        route = self._route(binding, state["route"])
                        if row["status"] == "pending":
                            text = _resolve("present_lark_conversation_text")(row["body"])
                            intent = {"route": route, "text": text, "idempotency_key": "owner-attn-" + row["id"][:32]}
                            state = self._observe(state, row, "write_started", intent=intent)
                            self._write(path, state)  # frozen before provider effect
                            result = _resolve("call")(self.transport.runner, _resolve("lark_args")(cli_bin=self.transport.cli_bin, profile=route["profile"],
                                tail=["im", "+messages-send", "--as", "bot", "--chat-id", route["event"]["chat_id"],
                                      "--text", text, "--idempotency-key", intent["idempotency_key"], "--json"]))
                            payload = _resolve("json_payload")(result)
                            message_id = (payload.get("data") or {}).get("message_id")
                            state = self._observe(state, row, "spawn_failed" if result.get("spawn_failed") else "write_observed",
                                                  message_id=message_id)
                            self._write(path, state)  # locator survives failed readback/restart
                            row = next(row for row in state["outbox"] if row["id"] == notice_id)
                        if row["status"] == "unconfirmed" and row.get("message_id"):
                            if row["intent"]["route"] != route:
                                raise ValueError("the original notification destination changed")
                            readback = self._verify(row, route, binding)
                            state = self._observe(state, row, "readback_verified" if readback else "readback_pending", readback=readback)
                            self._write(path, state)
                            verified += int(readback is not None)
                except (ValueError, OSError, KeyError, TypeError, RuntimeError):
                    # Keep prior journals and unknown outcomes; no retry of an
                    # ambiguous create. Expose a safe actionable health state.
                    state["error_code"] = "source_or_delivery_unavailable"
                    self._write(path, state)
        return verified
