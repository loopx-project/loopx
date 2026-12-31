"""A delivered quota notice leaves the original request pending until its source stops."""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from loopx.chat.store import CHAT_TURN_SCHEMA_VERSION, ChatSessionStore, _atomic_write_json
from loopx.extensions.lark.private_conversations import LarkPrivateConversations


def forbid_provider(*args, **kwargs):
    raise AssertionError("health attempted provider IO")


def snapshot(root):
    return {p: p.read_bytes() for p in root.rglob("*") if p.suffix in {".json", ".jsonl"}}


def check(root):
    store = ChatSessionStore(root)
    session = store.create_session(goal_id="demo", agent_id="codex", adapter_kind="codex_app_server",
                                   upstream_thread_id="native", session_id="a" * 32)

    def open_transport():
        controller = SimpleNamespace(store=store, coordination_runtime_root=root, project_contexts=SimpleNamespace(
            conversation_bindings=SimpleNamespace()))
        return LarkPrivateConversations(controller=controller, runtime_root=root,
                                        runner=forbid_provider, cli_bin="unused")

    transport = open_transport()
    binding, source, ref = "b" * 24, {"source_ref": "c" * 24}, "d" * 24
    sid, tid = session["session_id"], "e" * 32
    row = dict(request_ref=ref, binding_id=binding, source=source, session_id=sid, turn_id=tid,
               command=None, status="accepted", delivery_verified=True, message="Original question",
               created_at="2026-01-02T00:00:00+00:00")
    _atomic_write_json(store._turn_path(sid, tid), dict(
        schema_version=CHAT_TURN_SCHEMA_VERSION, session_id=sid, turn_id=tid,
        client_turn_id=f"external-{ref}", status="failed", error_code="usage_limit_exceeded", response=None))
    _atomic_write_json(transport.core.root / f"{ref}.json", row)
    _atomic_write_json(transport.root / f"{ref}.json", dict(
        row, status="delivered", deliveries={"terminal": {"started": True, "verified": True}}))

    def observe(label, pending):
        before = snapshot(store.root)
        for reader in (transport, open_transport()):
            counts = reader.health().get(binding)
            if counts != {"pending_count": pending, "recovery_count": 0}:
                raise AssertionError(f"{label}: unexpected backlog {counts}")
            if snapshot(store.root) != before:
                raise AssertionError(f"{label}: health changed durable state")

    observe("notice", 1)
    for index, (label, target, origin, day, pending) in enumerate((
        ("earlier stop", binding, source, 1, 1),
        ("other binding", "f" * 24, source, 3, 1),
        ("other source", binding, {"source_ref": "a" * 24}, 3, 1),
        ("matching stop", binding, source, 3, 0),
    )):
        control = f"{index:024x}"
        _atomic_write_json(transport.core.root / f"{control}.json", dict(
            row, request_ref=control, command="stop", binding_id=target, source=origin,
            created_at=f"2026-01-0{day}T00:00:00+00:00"))
        observe(label, pending)


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        check(Path(directory))
