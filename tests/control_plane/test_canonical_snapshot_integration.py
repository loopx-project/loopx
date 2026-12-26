"""Production RPC and CLI over real File/SQLite, including failed mixed reads."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from canonical_authority_fixture import (
    advance_canonical_fixture_authority,
    initialize_canonical_authority,
    managed_module_sqlite_runtime,
)

from loopx.control_plane.coordination import local_authority
from loopx.control_plane import effect_runtime
from loopx.control_plane.coordination.local_authority import (
    LocalCoordinationAuthorityUnavailable,
)
from loopx.control_plane.coordination.runtime_shadow import (
    build_todo_runtime_shadow_projection,
)
from loopx.control_plane.effect_runtime import (
    MAX_RESPONSE_BYTES,
    EffectRuntimeResponseAmbiguous,
    effect_runtime_result,
)
from loopx.control_plane.todos import provider_projection

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, "canon-snap-int-rt-"):
        yield


@pytest.fixture(params=["file", "sqlite"])
def wide_goal(tmp_path, request):
    runtime, state, registry = (
        tmp_path / "runtime",
        tmp_path / "state.md",
        tmp_path / "registry.json",
    )
    state.write_text(
        "# Snapshot recovery\n\nHuman narrative survives.\n\n## Agent Todo\n"
    )
    registry.write_text(
        json.dumps(
            {
                "common_runtime_root": str(runtime),
                "goals": [
                    {
                        "id": "goal-a",
                        "repo": str(tmp_path),
                        "state_file": state.name,
                        "status": "active",
                    },
                ],
            }
        )
    )
    records = [
        {
            "schema_version": "todo_item_v0",
            "todo_id": f"todo_{index:03}",
            "role": "agent",
            "status": "open",
            "done": False,
            "text": f"Retained work {index}",
            "note": "完整🙂" * 6000,
            "archive_state": "active",
            "source_section": "Agent Todo",
            "index": index + 1,
            "task_class": "advancement_task",
        }
        for index in range(160)
    ]
    projection = build_todo_runtime_shadow_projection(
        goal_id="goal-a", todos=records, leases=[], handoff_mode="soft_claim"
    )
    assert len(json.dumps(projection, ensure_ascii=False).encode()) > MAX_RESPONSE_BYTES
    initialize_canonical_authority(
        runtime, "goal-a", projection, state_path=state, provider=request.param
    )
    return runtime, state, registry, projection


def native_read(runtime):
    return local_authority.read_canonical_todos_if_promoted(
        runtime_root=runtime, goal_id="goal-a", include_leases=True
    )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"include_leases": False},
        {"include_leases": True, "include_summary": True},
        {"include_leases": True, "projection_readback": {"operation": "confirmation"}},
    ],
)
def test_lease_selection_rejects_todo_summary_and_projection_readback(tmp_path, kwargs):
    with pytest.raises(ValueError, match="lease selection requires"):
        local_authority.read_canonical_todos_if_promoted(
            runtime_root=tmp_path,
            goal_id="goal-a",
            lease_todo_ids={"todo_000"},
            **kwargs,
        )


def test_cli_preserves_projection_failure_and_original_reason(wide_goal):
    runtime, _state, registry, projection = wide_goal
    projection["todo_read_model"]["contract_fields"].append("future_field")
    advance_canonical_fixture_authority(
        runtime, "goal-a", projection, operation_id="unsupported-manifest"
    )
    for selection in (None, {"todo_000"}):
        with pytest.raises(LocalCoordinationAuthorityUnavailable) as failure:
            local_authority.read_canonical_todos_if_promoted(
                runtime_root=runtime, goal_id="goal-a", include_leases=True, lease_todo_ids=selection
            )
        assert failure.value.code == "canonical_snapshot_projection_invalid"
        assert "field contract mismatch" in str(failure.value)
    process = subprocess.run(
        [sys.executable, "-m", "loopx.entrypoint", "--registry", str(registry),
         "--format", "json", "todo", "list", "--goal-id", "goal-a"],
        cwd=REPO, text=True, capture_output=True, timeout=60, check=False,
    )
    assert process.returncode != 0
    result = json.loads(process.stdout)
    assert result["ok"] is False
    assert result["error_code"] == "canonical_snapshot_projection_invalid"
    assert "field contract mismatch" in result["error"]
    assert "todos" not in result


def test_historical_source_uses_private_snapshot_above_inline_budget(wide_goal):
    runtime, _state, _registry, projection = wide_goal
    original = native_read(runtime)
    request = {
        "schema_version": "loopx_local_coordination_todo_source_request_v0",
        "runtime_root": str(runtime),
        "goal_id": "goal-a",
        "source": {
            key: original[key]
            for key in (
                "source_authority", "store_identity", "provider_revision", "cursor"
            )
        },
    }
    with pytest.raises(EffectRuntimeResponseAmbiguous):
        effect_runtime_result("coordination.local_authority.todo_source", request)
    historical = effect_runtime_result(
        "coordination.local_authority.todo_source", request,
        timeout=15, large_local_snapshot=True,
    )
    assert historical["status"] == "loaded"
    assert historical["todos"] == projection["todos"]
    assert historical["source"] == request["source"]
    assert len(json.dumps(historical, ensure_ascii=False).encode()) > MAX_RESPONSE_BYTES


def cli(registry, *args):
    process = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--registry",
            str(registry),
            "--format",
            "json",
            *args,
        ],
        cwd=REPO,
        text=True,
        capture_output=True,
        timeout=60,
        check=True,
    )
    return json.loads(process.stdout)


def test_real_rpc_keeps_budget_and_cli_recovers_complete_display(
    wide_goal, monkeypatch
):
    runtime, state, registry, projection = wide_goal
    runtime_pid = effect_runtime_result("runtime.ping", {})["pid"]
    # Same stored workload: old one-shot endpoint really crosses the fixed budget.
    with pytest.raises(EffectRuntimeResponseAmbiguous) as oversized:
        effect_runtime_result(
            "coordination.local_authority.todo_list",
            {
                "schema_version": "loopx_local_coordination_todo_list_request_v0",
                "runtime_root": str(runtime),
                "goal_id": "goal-a",
                "include_leases": True,
            },
            timeout=15,
        )
    # The server caps a post-dispatch response by closing the connection. The
    # caller cannot classify that lost response as a safe rejection or retry.
    assert oversized.value.diagnostic_code == "runtime_response_ambiguous"
    if os.environ.get("LOOPX_EFFECT_RUNTIME_TRANSPORT") == "stdio":
        # An ambiguous pipe is discarded. The replacement must handle every
        # subsequent read without restarting, just like the shared TCP runtime.
        replacement = effect_runtime_result("runtime.ping", {})["pid"]
        assert replacement != runtime_pid
        runtime_pid = replacement
    measured = []
    private_sizes = []
    read_private = effect_runtime._read_local_snapshot_response

    def capture_private(envelope, *args, **kwargs):
        private_sizes.append(envelope["result_ref"]["byte_count"])
        return read_private(envelope, *args, **kwargs)

    def capture(method, payload, **kwargs):
        assert method == "coordination.local_authority.todo_snapshot"
        assert kwargs["large_local_snapshot"] is True
        result = effect_runtime_result(method, payload, **kwargs)
        measured.append(
            len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode())
        )
        return result

    with monkeypatch.context() as patch:
        patch.setattr(local_authority, "effect_runtime_result", capture)
        patch.setattr(effect_runtime, "_read_local_snapshot_response", capture_private)
        result = native_read(runtime)
    assert len(measured) == 1 and measured[0] > MAX_RESPONSE_BYTES
    assert len(private_sizes) == 1
    assert MAX_RESPONSE_BYTES < private_sizes[0] <= effect_runtime.MAX_LOCAL_SNAPSHOT_BYTES
    assert result["todos"] == projection["todos"]

    # A short reference can expand beyond the RPC limit. The summary read
    # must preserve the same rows without provisioning a response file.
    frames = []
    dispatch = effect_runtime.effect_runtime_request

    def record_read(method, params, **kwargs):
        reply = dispatch(method, params, **kwargs)
        if method == "todo.read":
            assert not kwargs.get("large_local_snapshot")
            frames.append(reply["result"]["result_piece"])
        return reply

    with monkeypatch.context() as patch:
        patch.setattr(effect_runtime, "effect_runtime_request", record_read)
        summary = local_authority.read_canonical_todos_if_promoted(
            runtime_root=runtime, goal_id="goal-a", include_leases=True, include_summary=True
        )
    assert summary["todos"] == projection["todos"]
    assert summary["provider_revision"] == result["provider_revision"]
    assert len(frames) == 1 and frames[0]["next"] is None
    assert frames[0]["decoded_byte_count"] > MAX_RESPONSE_BYTES
    assert len(json.dumps(frames[0])) < MAX_RESPONSE_BYTES

    # The original wire-only endpoint keeps its exact bounds and complete
    # assembly contract. Both paths return the same immutable canonical facts.
    measured.clear()

    def paged(_method, payload, **kwargs):
        page = effect_runtime_result(
            "coordination.local_authority.todo_snapshot_page", payload,
            timeout=kwargs["timeout"],
        )
        measured.append(len(json.dumps(page, ensure_ascii=False, separators=(",", ":")).encode()))
        return page

    with monkeypatch.context() as patch:
        patch.setattr(local_authority, "effect_runtime_result", paged)
        assert native_read(runtime) == result
    assert len(measured) > 1 and max(measured) <= 1792 * 1024
    # A rejected oversized read may close a socket with buffered response bytes.
    # It must not take down the shared runtime used by the paged successor.
    assert effect_runtime_result("runtime.ping", {})["pid"] == runtime_pid
    before_revision = result["provider_revision"]
    listed = cli(registry, "todo", "list", "--goal-id", "goal-a", "--role", "agent")
    assert len(listed["todos"]) == 160
    assert {row["todo_id"] for row in listed["todos"]} == {
        row["todo_id"] for row in projection["todos"]
    }
    delivered = provider_projection.project_current_canonical_todos(
        registry_path=registry, runtime_root=runtime, goal_id="goal-a"
    )
    assert delivered["status"] in {"delivered", "current"}
    rendered = state.read_text()
    assert "Human narrative survives." in rendered
    for record in projection["todos"]:
        assert f"todo_id={record['todo_id']} " in rendered
    assert native_read(runtime)["provider_revision"] == before_revision
    # Missing Markdown must not prevent the canonical CLI read.
    state.unlink()
    assert (
        len(
            cli(registry, "todo", "list", "--goal-id", "goal-a", "--role", "agent")[
                "todos"
            ]
        )
        == 160
    )


def test_real_overlapping_commit_has_no_partial_or_legacy_success(
    wide_goal, monkeypatch
):
    runtime, state, _, _ = wide_goal
    original_display = state.read_bytes()
    calls = []

    def overlap(method, payload, **kwargs):
        assert method == "coordination.local_authority.todo_snapshot"
        # Force the real bounded owner to exercise its continuation recovery,
        # rather than a complete result which needs no second provider read.
        result = effect_runtime_result(
            "coordination.local_authority.todo_snapshot_page", payload,
            timeout=kwargs["timeout"],
        )
        calls.append(result)
        if len(calls) == 1:
            # A real writer wins between pages, with unchanged Todo data. Revision still matters.
            script = """import {openLocalAuthorityStore} from './loopx/control_plane/coordination/local_authority_provider.ts';
const store=await openLocalAuthorityStore(process.argv[1],'goal-a');const h=await store.loadAuthority();
const r=await store.commitAuthority({expected_provider_revision:h.provider_revision,operation_id:'between-pages',
next_projection:h.head,events:[],receipts:[]});if(r.status!=='applied')throw new Error(JSON.stringify(r));"""
            subprocess.run(
                [
                    "node",
                    "--no-warnings",
                    "--experimental-strip-types",
                    "--input-type=module",
                    "-e",
                    script,
                    str(runtime),
                ],
                cwd=REPO,
                check=True,
                capture_output=True,
                timeout=45,
            )
        return result

    with monkeypatch.context() as patch:
        patch.setattr(local_authority, "effect_runtime_result", overlap)
        with pytest.raises(LocalCoordinationAuthorityUnavailable) as error:
            native_read(runtime)
    assert error.value.code == "canonical_snapshot_changed"
    assert "todos" not in error.value.payload
    assert len(calls) == 2
    assert state.read_bytes() == original_display
    fresh = native_read(runtime)
    assert len(fresh["todos"]) == 160
    assert fresh["provider_revision"] != calls[0]["snapshot"]["provider_revision"]


def test_projection_confirmation_omits_only_durably_confirmed_rows(wide_goal, monkeypatch):
    runtime, state, registry, projection = wide_goal
    original = local_authority.effect_runtime_result
    observed = []
    advance_on_confirmation = False

    def measure(method, params, **kwargs):
        nonlocal advance_on_confirmation
        if advance_on_confirmation and params.get("projection_readback"):
            advance_on_confirmation = False
            advance_canonical_fixture_authority(
                runtime, "goal-a", projection, operation_id="concurrent-confirmation")
        result = original(method, params, **kwargs)
        if method == "coordination.local_authority.todo_snapshot":
            observed.append((params, result))
        return result

    monkeypatch.setattr(local_authority, "effect_runtime_result", measure)
    delivered = provider_projection.project_current_canonical_todos(
        registry_path=registry, runtime_root=runtime, goal_id="goal-a")
    assert delivered["status"] in {"delivered", "current"}
    confirmations = [(p, r) for p, r in observed if p.get("projection_readback")]
    assert len(confirmations) == 1
    request, confirmation = confirmations[0]
    assert request.get("omit_confirmed_todos") is True
    assert confirmation["todos"] == []
    assert confirmation["metadata"]["todo_read_model"]["todo_count"] == len(projection["todos"])
    assert confirmation["snapshot"]["todo_count"] == 0
    assert len(json.dumps(confirmation).encode()) < 32 * 1024
    rendered = state.read_text()
    for record in projection["todos"]:
        assert f"todo_id={record['todo_id']} " in rendered
    replay = cli(registry, "todo", "project-markdown", "--goal-id", "goal-a",
                 "--provider-revision", request["projection_readback"]["provider_revision"], "--execute")
    assert replay["status"] == "current"
    assert state.read_text() == rendered
    # A writer wins after Markdown readback. Reuse its full pending snapshot
    # for retry, then confirm without another full-source transport.
    observed.clear()
    advance_on_confirmation = True
    recovered = provider_projection.project_current_canonical_todos(
        registry_path=registry, runtime_root=runtime, goal_id="goal-a")
    assert recovered["status"] == "delivered"
    assert len(observed) == 3
    pending = observed[1][1]
    assert pending["metadata"]["projection_readback"]["status"] == "pending"
    assert pending["todos"] == projection["todos"]
    assert observed[2][1]["todos"] == []
    assert state.read_text() == rendered.replace(
        request["projection_readback"]["provider_revision"], recovered["provider_revision"])
    # Even a matching witness cannot mask a malformed complete provider source.
    projection["todo_read_model"]["contract_fields"].append("future_field")
    advance_canonical_fixture_authority(runtime, "goal-a", projection, operation_id="invalid-confirmation-source")
    with pytest.raises(LocalCoordinationAuthorityUnavailable) as failure:
        local_authority.read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-a",
            projection_readback=request["projection_readback"], omit_confirmed_todos=True)
    assert failure.value.code == "canonical_snapshot_projection_invalid"
