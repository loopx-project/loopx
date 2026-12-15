"""Goal titles through the typed action owner and Chat HTTP read surfaces."""

from io import BytesIO
import json
from types import SimpleNamespace

import pytest
from canonical_authority_fixture import initialize_canonical_authority
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection

from loopx.chat.manager_context import manager_turn_context
from loopx.control_plane.collaboration.action_store import ChatActionStore
from loopx.chat.actions import ChatActionService, ProtectedActionGate
from loopx.chat.server import ChatRequestHandler
from loopx.control_plane.testing.canary_harness import write_fixture_registry
from loopx.global_registry import sync_project_registry_to_global
from loopx.history import load_registry
from loopx.paths import global_registry_path


@pytest.fixture
def service(tmp_path):
    runtime = tmp_path / "runtime"
    (tmp_path / "state.md").write_text("# Original heading\n\n## Objective\nCheck the export\n")
    source = tmp_path / "registry.json"
    write_fixture_registry(
        project=tmp_path, runtime_root=runtime, registry_path=source, goal_id="export",
        domain="reports", adapter_kind="generic_project_goal_v0", state_file="state.md",
        extra_goal_fields={"display_name": "First draft"},
    )
    return ChatActionService(store=ChatActionStore(runtime / "chat/actions"),
                             registry_path=source, runtime_root_override=runtime)


def request(**changes):
    return {"action_kind": "goal.update", "summary": "Edit export",
            "normalized_parameters": {"goal_id": "export", **changes},
            "context": {"kind": "goal", "goal_id": "export"}, "idempotency_key": "edit-export"}


def http(server, path, body=None):
    data = b"" if body is None else json.dumps(body).encode()
    method = "GET" if body is None else "POST"
    headers = (f"{method} {path} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n"
               f"Content-Type: application/json\r\nContent-Length: {len(data)}\r\n\r\n")
    response = BytesIO()
    stream = SimpleNamespace(makefile=lambda *_: BytesIO(headers.encode() + data), sendall=response.write)
    ChatRequestHandler(stream, ("127.0.0.1", 0), server)
    head, payload = response.getvalue().split(b"\r\n\r\n", 1)
    assert head.split()[1] in (b"200", b"201"), payload[:500]
    return json.loads(payload)


def test_rename_through_global_and_immediate_readback(service, tmp_path):
    source = service.registry_path
    projection = build_todo_runtime_shadow_projection(goal_id="export", todos=[], handoff_mode="soft_claim")
    initialize_canonical_authority(tmp_path / "runtime", "export", projection, state_path=tmp_path / "state.md")
    runtime = tmp_path / "shared"
    sync_project_registry_to_global(registry_path=source, runtime_root_override=str(runtime))
    target = global_registry_path(runtime)
    owner = ChatActionService(store=service.store, registry_path=target)
    server = SimpleNamespace(action_store=owner.store, action_service=owner, registry_path=target,
                             runtime_root=runtime, runtime_root_override=str(runtime), verbose=False,
                             selected_goal_id=None, scan_roots=[], limit=10)

    def verify(title):
        assert load_registry(source)["goals"][0]["display_name"] == title
        assert load_registry(target)["goals"][0]["display_name"] == title
        assert http(server, "/status.json")["run_history"]["goals"][0]["display_name"] == title
        item = http(server, "/status.json?goal_id=export")["attention_queue"]["items"][0]
        assert item["goal_channel_projection"]["display_name"] == title
        assert http(server, "/api/chat/status")["goals"][0]["title"] == title
        assert http(server, "/status.json?view=workspace-directory")["goals"][0]["display_name"] == title
        manager = manager_turn_context(target, {"channel_id": "manager"}, runtime, include_details=False)
        assert manager["goals"][0]["description"] == title

    verify("First draft")
    title = "Report " + "a" * 193
    proposal = http(server, "/api/actions/preview", request(title=f"  {title}  "))["proposal"]
    assert proposal["permission_classification"] == "durable_write"
    assert proposal["available_transitions"] == ["apply", "cancel"]
    assert proposal["canonical_update_basis"]["current_title"] == "First draft"
    assert proposal["canonical_update_basis"]["next_title"] == title
    assert load_registry(source)["goals"][0]["display_name"] == "First draft"
    path = f"/api/actions/{proposal['proposal_id']}/apply"
    applied = http(server, path, {})["proposal"]
    assert applied["status"] == "applied"
    receipt = applied["receipt"]
    assert receipt["outcome"] == "goal_renamed" and receipt["projection_verified"] is True
    assert receipt["resource_ids"] == {
        "goal_id": "export", "title": title, "previous_title": "First draft",
    }
    verify(title)
    times = [p.stat().st_mtime_ns for p in (source, target)]
    assert http(server, path, {})["proposal"] == applied
    assert [p.stat().st_mtime_ns for p in (source, target)] == times
    assert (tmp_path / "state.md").read_text().startswith("# Original heading")


@pytest.mark.parametrize("change", [{"display_name": "Concurrent edit"}, {"domain": "review"}])
def test_source_drift_never_overwrites(service, change):
    proposal = service.preview(request(title="Final report"))
    source = service.registry_path
    registry = load_registry(source)
    registry["goals"][0].update(change)
    source.write_text(json.dumps(registry))
    before = source.read_bytes()
    assert service.apply(proposal["proposal_id"])["proposal"]["status"] == "stale"
    assert source.read_bytes() == before


def test_unchanged_title(service):
    before = service.registry_path.read_bytes()
    proposal = service.preview(request(title="First draft"))
    receipt = service.apply(proposal["proposal_id"])["proposal"]["receipt"]
    assert receipt["outcome"] == "goal_title_unchanged"
    assert service.registry_path.read_bytes() == before


@pytest.mark.parametrize("title", ["", " \t ", "\x00\x01", "a" * 201])
def test_invalid_title(service, title):
    with pytest.raises(ValueError, match="title"):
        service.preview(request(title=title))


def test_mismatched_context(service):
    with pytest.raises(ValueError, match="context"):
        service.preview({**request(title="Final report"), "context": {"kind": "goal", "goal_id": "other"}})


@pytest.mark.parametrize("changes", [
    {"status": "active"}, {"write_scope": []}, {"objective": "Publish"},
    {"title": "Report", "status": "active"}, {"title": "Report", "objective": "Publish"},
    {"title": "Report", "status": ""}, {"title": "Report", "write_scope": None},
])
def test_other_updates_remain_protected(service, changes):
    proposal = service.preview(request(**changes))
    with pytest.raises(ProtectedActionGate) as caught:
        service.apply(proposal["proposal_id"])
    assert caught.value.gate["kind"] == "canonical_authority_required"


def test_repointed_projection_rejects_the_same_title_and_bytes(service, tmp_path):
    source = service.registry_path
    shared = tmp_path / "shared"
    sync_project_registry_to_global(registry_path=source, runtime_root_override=str(shared))
    target = global_registry_path(shared)
    owner = ChatActionService(store=service.store, registry_path=target)
    proposal = owner.preview(request(title="Final report"))
    replacement = tmp_path / "replacement.json"
    replacement.write_bytes(source.read_bytes())
    registry = load_registry(target)
    registry["goals"][0]["source_registry"] = str(replacement)
    target.write_text(json.dumps(registry))
    before = [p.read_bytes() for p in (source, target, replacement)]
    assert owner.apply(proposal["proposal_id"])["proposal"]["status"] == "stale"
    assert [p.read_bytes() for p in (source, target, replacement)] == before


def test_blank_name_falls_back_to_heading_then_id(service, tmp_path):
    from loopx.chat.server import _goal_public_context

    registry = load_registry(service.registry_path)
    goal = registry["goals"][0]
    goal["display_name"] = "   "
    assert _goal_public_context(registry, goal)["title"] == "Original heading"
    (tmp_path / "state.md").write_text("# Active Goal State\n")
    assert _goal_public_context(registry, goal)["title"] == "export"
