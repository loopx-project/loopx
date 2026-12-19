"""OpenViking HTTP contracts and crash boundaries. Only synthetic, local data."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import threading
import time
from urllib.parse import parse_qs, urlsplit

import pytest

from loopx.capabilities.turn_memory.contract import Binding
from loopx.capabilities.turn_memory.hooks import capture, observe
from loopx.extensions.runtime_lifecycle import install_extension
from loopx.extensions.runtime_state import default_extension_state_file
from tests.capabilities.test_turn_memory_capability import _consent


EXTENSION = "openviking-turn-memory"
PACKAGE = Path(__file__).resolve().parents[2] / "packages" / "loopx-openviking-turn-memory"


def _allow(binding):
    _consent(binding.root, binding.goal_id, binding.agent_id, goal_instance_id=binding.goal_instance_id,
             extension_id=binding.extension_id, capture=["managed_turn", "direct_chat"])


@pytest.fixture(autouse=True)
def _standalone_package(tmp_path, monkeypatch):
    source = str(PACKAGE / "src")
    monkeypatch.syspath_prepend(source)
    launcher = tmp_path / "loopx-openviking-turn-memory"
    launcher.write_text(
        f"#!{sys.executable}\nimport sys\nsys.path.insert(0, {source!r})\n"
        "from loopx_openviking_turn_memory.provider import main\nraise SystemExit(main())\n"
    )
    launcher.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])


@pytest.fixture
def provider(tmp_path):
    requests = []
    faults = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, value, status=200):
            raw = json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            user = self.headers["X-OpenViking-User"]
            requests.append((self.path, user, {}))
            if self.path == "/health":
                self.respond({"status": "ok", "healthy": True, "user_id": faults.get("user", user),
                              "account_id": "default"})
                return
            self.respond({"status": "ok", "result": "Hydrated observation"})

        def do_POST(self):
            user = self.headers["X-OpenViking-User"]
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, user, body))
            if self.path.endswith("/find"):
                root = f"viking://user/{user}/memories/"
                result = {"memories": [
                    {"uri": "viking://user/someone/memories/other.md", "text": "wrong user"},
                    {"uri": "viking://user/someone/memories/private.md"},
                    {"uri": root + "preferences/old.md", "text": "retired advice"},
                    {"uri": "viking://resources/shared", "text": "outside"},
                    {"uri": root + "events/%2e%2e/other"},
                    {"uri": root + "../other"},
                    {"uri": root + "events/.overview.md"},
                    {"uri": root + "events/date", "detail": "overview", "text": "directory"},
                    {"uri": root + "events/a.md", "text": "Issued a receipt."},
                    {"uri": root + "events/b.md", "abstract": "Validation result."},
                    {"uri": root + "events/c.md"},
                    {"text": "no owner"},
                ]}
            elif self.path == "/api/v1/sessions":
                result = {"session_id": body["session_id"], "user": {"account_id": "default", "user_id": user}}
            else:
                sid = self.path.split("/")[4]
                if self.path.endswith("/messages/batch"):
                    if status := faults.pop("reject", None):
                        self.respond({"status": "error"}, status)
                        return
                    result = {"session_id": sid, "added": faults.get("added", 2)}
                elif self.path.endswith("/commit"):
                    result = {"session_id": sid, "archived": faults.get("archived", True)}
                else:
                    self.respond({}, 404)
                    return
            self.respond({"status": "ok", "result": result})

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            directory = tmp_path / "extensions" / "data" / EXTENSION
            directory.mkdir(parents=True)
            config = directory / "configuration.json"
            config.write_text(json.dumps({"space": "test", "service_url": f"http://127.0.0.1:{server.server_port}"}))
            config.chmod(0o600)
            install = install_extension(PACKAGE / "extension.toml",
                                        state_file=default_extension_state_file(tmp_path), execute=True)
            assert install["doctor"]["verified"] is True and not requests
            binding = Binding(tmp_path, "sample", None, "worker", EXTENSION, "managed_turn")
            _allow(binding)
            yield binding, requests, faults
        finally:
            server.shutdown()
            thread.join()


def _record(binding, turn, *, compacted=False, inbound="Validate this sample."):
    return capture(binding, turn=turn, session="session", inbound=inbound, outbound="Verified.", compacted=compacted)


def test_scoped_search_filters_before_hydration_and_rejects_identity_changes(provider):
    binding, requests, faults = provider
    recall = replace(binding, source="recall")

    def query(active):
        return observe(active, turn_id="selected", session_id="iteration", content={"selected_todo": {"text": "verification"}})

    first = query(recall)
    assert [item["text"] for item in first["items"]] == [
        "Issued a receipt.", "Validation result.", "Hydrated observation",
    ]
    assert "viking://" not in str(first)
    health, find, hydrate = requests
    prefix = f"viking://user/{health[1]}/memories/"
    assert find[0] == "/api/v1/search/find" and find[2]["target_uri"] == prefix
    assert parse_qs(urlsplit(hydrate[0]).query) == {"uri": [prefix + "events/c.md"]}
    for other in (replace(recall, agent_id="another"), replace(recall, goal_id="another"),
                  replace(recall, goal_instance_id="ginst_" + "a" * 32)):
        assert query(other)["status"] == "skipped"
        _allow(other)
        assert query(other)["status"] == "recalled"
    _allow(binding)
    assert len({user for path, user, _ in requests if path == "/health"}) == 4
    faults["user"] = "elsewhere"
    requests.clear()
    assert query(recall)["status"] == "provider_unavailable"
    assert _record(binding, "wrong-user")["status"] == "provider_unavailable"
    assert [row[0] for row in requests] == ["/health", "/health"]


def test_batch_periodic_and_final_archives_and_duplicate_during_retry(provider):
    binding, requests, faults = provider
    faults["reject"] = 429
    assert _record(binding, "one") == {
        "schema_version": "turn_memory_sync_v1", "provider_id": EXTENSION,
        "status": "provider_unavailable", "external_writes_performed": True,
    }
    assert _record(binding, "one")["status"] == "captured"
    assert _record(binding, "two")["status"] == "captured"
    assert _record(binding, "three")["status"] == "captured"
    assert _record(binding, "four", compacted=True)["status"] == "captured"
    before = len(requests)
    assert _record(binding, "three")["status"] == "already_captured"
    assert _record(binding, "three", inbound="changed")["status"] == "uncertain"
    assert len(requests) == before
    session, = [body for path, _, body in requests if path == "/api/v1/sessions"]
    assert session["memory_policy"] == {"memory_types": ["events", "entities"]}
    assert [body["keep_recent_count"] for path, _, body in requests if path.endswith("/commit")] == [2, 0]
    batches = [body["messages"] for path, _, body in requests if path.endswith("/messages/batch")]
    assert len(batches) == 5 and batches[0] == batches[1]
    assert [item["role"] for item in batches[0]] == ["user", "assistant"]
    assert batches[0][0]["turn_id"] == batches[0][1]["turn_id"]


def test_ambiguous_batch_or_commit_is_never_repeated(provider):
    binding, requests, faults = provider
    binding = replace(binding, source="direct_chat")
    faults["reject"] = 503  # A gateway may lose an upstream acknowledgement.
    assert _record(binding, "unknown")["status"] == "uncertain"
    faults["added"] = 1
    assert _record(binding, "one")["status"] == "uncertain"
    assert not any(row[0].endswith("/commit") for row in requests)
    faults.clear()
    faults["archived"] = False
    assert _record(binding, "two")["status"] == "uncertain"
    before = len(requests)
    for turn in ("unknown", "one", "two"):
        assert _record(binding, turn)["status"] == "uncertain"
    assert len(requests) == before
    sessions = [body["session_id"] for path, _, body in requests if path == "/api/v1/sessions"]
    assert len(set(sessions)) == 3


def test_concurrent_attempts_have_one_writer_and_keep_corrupt_receipts(provider):
    binding, requests, _ = provider
    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(lambda _: _record(binding, "shared"), range(2)))
    assert sorted(row["status"] for row in outcomes) == ["already_captured", "captured"]
    assert len([row for row in requests if row[0].endswith("/messages/batch")]) == 1
    directory = binding.root / "extensions" / "data" / EXTENSION
    db, = (directory / "captures").glob("*.sqlite")
    assert b"Validate this sample" not in db.read_bytes()
    db.write_bytes(b"broken receipt")
    requests.clear()
    assert _record(binding, "shared")["status"] == "provider_unavailable"
    assert not requests and db.read_bytes() == b"broken receipt"


def test_explicit_rejection_and_lost_response_survive_two_hundred_later_turns(tmp_path, monkeypatch):
    from loopx_openviking_turn_memory import runtime
    from loopx_openviking_turn_memory.config import Profile
    from loopx_openviking_turn_memory.transport import Client, Rejected

    # Same durable adapter, with an in-process fault injected only at the transport boundary.
    client = Client(Profile("http://localhost", "default", "worker", ""), deadline=time.monotonic() + 60)
    commits = []
    appended = []
    failures = iter([Rejected("unavailable"), TimeoutError(), None])

    def commit(session, *, keep):
        commits.append(session)
        failure = next(failures, None)
        if failure:
            raise failure

    monkeypatch.setattr(client, "check_scope", lambda: None)
    monkeypatch.setattr(client, "create", lambda session: None)
    monkeypatch.setattr(client, "commit", commit)
    monkeypatch.setattr(client, "append", lambda session, *args: appended.append(session))

    def run(i):
        key = sha256(str(i).encode()).hexdigest()
        return runtime.capture(tmp_path, client, {
            "event_id": key, "request_id": key, "session_key": "shared",
            "content": {"source": "managed_turn", "compacted": i < 2, "inbound": "Work", "outbound": "Done"},
        })

    assert run(0)["status"] == "provider_unavailable"
    assert run(1)["status"] == "uncertain"
    for i in range(2, 203):
        assert run(i)["status"] == "captured"
    count = len(commits)
    assert run(0)["status"] == "captured" and commits[-1] == commits[0]
    assert run(1)["status"] == "uncertain" and run(202)["status"] == "already_captured"
    assert len(commits) == count + 1 and len(appended) == 203


def test_private_profile_disallows_foreign_credentials_and_unscoped_destinations(tmp_path):
    from loopx_openviking_turn_memory.config import load_profile

    config = tmp_path / "configuration.json"
    for url in ("http://example.invalid", "https://example.invalid?param=x",
                "https://other@example.invalid", "https://example.invalid/path"):
        config.write_text(json.dumps({"space": "first", "service_url": url}))
        config.chmod(0o600)
        with pytest.raises(ValueError):
            load_profile(tmp_path, "g", "a", None)
    profiles = []
    for space, key in (("first", "stub-one"), ("first", "stub-two"), ("second", "stub-two")):
        config.write_text(json.dumps({"space": space, "service_url": "http://127.0.0.1", "api_key": key}))
        profiles.append(load_profile(tmp_path, "g", "a", None))
    assert profiles[0].namespace == profiles[1].namespace != profiles[2].namespace
    assert all("stub-" not in repr(p) for p in profiles)


def test_provider_recall_deadline_allows_realistic_semantic_search_within_host_budget(
    tmp_path, monkeypatch
):
    """Provider recall deadline stays under the 5s host cap while tolerating >1.5s semantic search."""
    from loopx_openviking_turn_memory import provider

    cfg = tmp_path / "configuration.json"
    cfg.write_text(json.dumps({"space": "demo", "service_url": "http://127.0.0.1:1933"}))
    cfg.chmod(0o600)

    captured_deadlines: list[float] = []
    base_now = 1000.0
    monkeypatch.setattr(provider.time, "monotonic", lambda: base_now)

    class _StubClient:
        def __init__(self, profile, *, deadline):
            captured_deadlines.append(deadline - base_now)

        def check_scope(self):
            return None

        def recall(self, query):
            return [{"source_ref": "sha256:" + "a" * 64, "text": f"hit:{query}"}]

    monkeypatch.setattr(provider, "Client", _StubClient)
    hex64 = "1" * 64
    result = provider.run(
        {
            "schema_version": "turn_memory_provider_v1",
            "operation": "recall",
            "scope": {"goal_id": "g", "agent_id": "a", "goal_instance_id": None},
            "session_key": hex64,
            "event_id": hex64,
            "request_id": hex64,
            "content": {"query": "semantic lookup"},
        },
        directory=tmp_path,
    )
    assert result["ok"] is True
    assert result["items"] == [{"source_ref": "sha256:" + "a" * 64, "text": "hit:semantic lookup"}]
    assert len(captured_deadlines) == 1
    assert 4.0 <= captured_deadlines[0] < 5.0
    assert captured_deadlines[0] == pytest.approx(provider.RECALL_DEADLINE_SECONDS)
