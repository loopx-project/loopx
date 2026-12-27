"""Synthetic canonical report catalog served by the packaged App's real API."""
import json
from pathlib import Path
import sys
import tempfile
import threading
from urllib.parse import parse_qs, urlparse

import pytest

from loopx.chat.server import ChatHTTPServer, ChatRequestHandler, default_chat_assets_dir
from loopx.chat.store import ChatSessionStore
from loopx.control_plane.collaboration.action_store import ChatActionStore
from loopx.chat.runtime import ChatRuntimeController
import os
from loopx.capabilities.periodic_report.review import report_review_inventory
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from tests.control_plane.canonical_authority_fixture import initialize_canonical_authority, isolate_sqlite_runtime
from tests.capabilities.test_periodic_report_review import seed_search_catalog, review_bundle
from loopx.capabilities.periodic_report.review import request_report_review


def main():
    with tempfile.TemporaryDirectory(prefix="loopx-material-search-") as directory, pytest.MonkeyPatch.context() as patch:
        root = Path(directory)
        isolate_sqlite_runtime(root, patch)
        runtime, registry = root / "runtime", root / "registry.json"
        goals = []
        for goal, title in (("research", "Research archive"), ("other", "Other archive")):
            state = root / f"{goal}.md"
            state.write_text(f"# {title}\n\n## User Todo\n\n## Agent Todo\n")
            goals.append({"id": goal, "title": title, "status": "active", "goal_instance_id": f"{goal}-fixture",
                "domain": "research", "adapter": {"kind": "generic"}, "repo": str(root), "state_file": state.name,
                "coordination": {"registered_agents": ["researcher", "peer"]}})
            initialize_canonical_authority(runtime, goal, build_todo_runtime_shadow_projection(
                goal_id=goal, handoff_mode="soft_claim", todos=[]), state_path=state, provider="sqlite")
        registry.write_text(json.dumps({"common_runtime_root": str(runtime), "goals": goals}))
        scope = {"registry_path": registry, "runtime_root": runtime, "goal_id": "research"}
        first = seed_search_catalog(scope)
        newer = None
        if "--report-links" in sys.argv:
            newer = request_report_review(**scope, agent_id="researcher",
                bundle=review_bundle("Newer report — keep the linked edition distinct"), execute=True)
        before = report_review_inventory(**scope)
        released = threading.Event()
        released.set()

        class Handler(ChatRequestHandler):
            def do_GET(self):
                parsed = urlparse(self.path)
                if parsed.path == "/api/chat/report-reviews":
                    query = parse_qs(parsed.query).get("query", [""])[0]
                    self.server.catalog_reads += 1
                    if self.server.hold_first:
                        self.server.hold_first = False
                        print(json.dumps({"event": "first-held"}), flush=True)
                        released.wait(30)
                    if self.server.migration_required:
                        self._send_json({"ok": True, "available": False, "reason_code": "canonical_authority_required", "items": [], "total": 0, "next_cursor": None})
                        return
                    if self.server.fail_reads:
                        self._send_error("Synthetic report source unavailable", status=503)
                        return
                    if query == "Weekly" and not released.is_set():
                        print(json.dumps({"event": "held"}), flush=True)
                        released.wait(30)
                super().do_GET()

            def do_POST(self):
                self.server.posts.append(self.path)
                self._send_error("Read-only fixture", status=405)

        server = ChatHTTPServer(("127.0.0.1", 0), Handler)
        server.registry_path = registry
        server.assets_dir = Path(os.environ["LOOPX_MATERIAL_ASSETS"]) if os.environ.get("LOOPX_MATERIAL_ASSETS") else default_chat_assets_dir()
        server.runtime_root = runtime
        # The temporary catalog has no chat history to compact or recover.
        server.chat_store = ChatSessionStore(runtime, startup_maintenance=False)
        server.action_store = ChatActionStore(runtime / "chat/actions")
        server.runtime_controller = ChatRuntimeController(store=server.chat_store, registry_path=registry, codex_bin="unused-synthetic-host")
        server.runtime_root_override = str(runtime)
        server.selected_goal_id, server.scan_roots, server.limit, server.verbose = None, [], 10, False
        server.fail_reads, server.posts, server.migration_required = False, [], False
        server.hold_first, server.catalog_reads = False, 0
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        print(json.dumps({"event": "ready", "origin": f"http://127.0.0.1:{server.server_port}",
            "todo_id": first["todo_id"], "newer_todo_id": newer["todo_id"] if newer else None}), flush=True)
        try:
            for line in sys.stdin:
                command = line.strip()
                if command == "stop":
                    break
                if command == "hold-first":
                    server.hold_first = True
                    released.clear()
                elif command == "hold":
                    released.clear()
                elif command == "release":
                    released.set()
                elif command == "migration":
                    server.migration_required = True
                elif command in ("fail", "recover"):
                    server.fail_reads = command == "fail"
                    server.migration_required = False
                elif command != "inspect":
                    raise ValueError("Unknown fixture command")
                print(json.dumps({"event": command, "posts": server.posts,
                    "catalog_reads": server.catalog_reads, "unchanged": report_review_inventory(**scope) == before}), flush=True)
        finally:
            released.set()
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    main()
