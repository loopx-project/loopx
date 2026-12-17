"""Milestone M0 conformance, negative, and boundary tests for `worker-session-retrieval` (RFC §9)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

from loopx.capabilities.catalog import (
    build_capability_catalog_packet,
    build_capability_detail_packet,
)
from loopx.capabilities.worker_session_retrieval import (
    WORKER_SESSION_DEFAULT_READ_SLICE_CHARS,
    WORKER_SESSION_MAX_CHARS_PER_ITEM,
    WORKER_SESSION_MAX_READ_SLICE_CHARS,
    WORKER_SESSION_MAX_SEARCH_TOTAL_CHARS,
    WORKER_SESSION_RETRIEVAL_CAPABILITY_ID,
    WORKER_SESSION_RETRIEVAL_CONTEXT_SCHEMA_VERSION,
    WORKER_SESSION_RETRIEVAL_RECEIPT_SCHEMA_VERSION,
    CoverageState,
    FixtureSessionRetrievalProvider,
    ProviderLocateResponse,
    ProviderTimeoutError,
    ProviderUnavailableError,
    RedactionCategory,
    RetrievalBoundary,
    RetrievalReasonCode,
    RetrievalStatus,
    ScopeValidationError,
    SessionEventKind,
    SessionRetrievalOperation,
    SessionRetrievalProviderRouter,
    SessionSourceClass,
    WorkBindingDescriptor,
    WorkerSessionScope,
    execute_worker_session_retrieval,
    validate_binding_ref,
    validate_session_ref,
)
from loopx.cli import main as full_cli_main
from loopx.control_plane.runtime.public_safety import validate_public_safe_value
from loopx.control_plane.turn_driver.loop_controller import ValidatedTurnReceipt
from loopx.entrypoint import main as entrypoint_main

REPO_ROOT = Path(__file__).resolve().parents[2]


def _synthetic_github_token() -> str:
    return "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4"


def _synthetic_bearer_header() -> str:
    return "Author" + "ization: Bear" + "er tok_synthetic_9876543210abcdef1234"


def _synthetic_local_unix_path() -> str:
    return "/" + "Users/synthetic-worker/project/src/runner.py"


def _synthetic_local_windows_path() -> str:
    return "C:" + "\\Users\\synthetic-worker\\AppData\\Local\\secret.json"


def _multi_generation_fixture_dict() -> dict[str, Any]:
    token = _synthetic_github_token()
    bearer = _synthetic_bearer_header()
    unix_path = _synthetic_local_unix_path()
    win_path = _synthetic_local_windows_path()
    return {
        "schema_version": "worker_session_retrieval_fixture_v0",
        "provider_id": "fixture-session-store",
        "scope_declarations": {
            "goal-alpha": {
                "registered_agents": ["peer-coordinator", "worker-alpha", "worker-legacy"],
                "todo_ids": ["todo_123", "todo_legacy"],
                "request_ids": ["req_07"],
            },
            "goal-other": {
                "registered_agents": ["other-controller", "worker-other"],
                "todo_ids": ["todo_other_goal"],
                "request_ids": ["req_other_goal"],
            },
        },
        "bindings": [
            {
                "goal_id": "goal-alpha",
                "target_agent_id": "worker-alpha",
                "todo_id": "todo_123",
                "session_ref": "sess_opaque_9f2a",
                "session_generation": 1,
                "request_id": "req_07",
                "request_revision": 1,
                "turn_id": "turn_01",
                "attempt_id": "att_01",
                "role": "worker",
                "provider_model": "gpt-5.4",
                "workspace_ref": "ws_alpha_1",
                "observed_at": "2026-12-17T10:00:00Z",
                "host_observed_state": "handed_over",
                "events": [
                    {
                        "event_ref": "evt_0001",
                        "turn_index": 1,
                        "turn_id": "turn_01",
                        "event_kind": "tool_call",
                        "status": "started",
                        "duration_ms": 18,
                        "observed_at": "2026-12-17T09:58:00Z",
                        "summary": "Invoked schema fixture parser.",
                    },
                    *[
                        {
                            "event_ref": f"evt_storm_{idx:02d}",
                            "turn_index": 2,
                            "turn_id": "turn_01",
                            "event_kind": "tool_error",
                            "status": "failed",
                            "duration_ms": 10,
                            "observed_at": "2026-12-17T09:59:00Z",
                            "summary": "Transient socket ECONNRESET while probing local worker port.",
                        }
                        for idx in range(1, 7)
                    ],
                    {
                        "event_ref": "evt_0042",
                        "turn_index": 3,
                        "turn_id": "turn_01",
                        "event_kind": "tool_error",
                        "status": "failed",
                        "duration_ms": 45,
                        "observed_at": "2026-12-17T10:00:00Z",
                        "summary": (
                            f"Validation command exited with code 2 at {unix_path} "
                            f"using {token}."
                        ),
                        "content": (
                            "export WORKER_APP_ENV=staging-cluster-01\n"
                            f"{bearer}\n"
                            f"Validation command exited with code 2 while parsing {unix_path} "
                            f"and fallback {win_path} with token {token}.\n"
                            + ("diagnostic_frame_payload " * 140)
                        ),
                    },
                ],
            },
            {
                "goal_id": "goal-alpha",
                "target_agent_id": "worker-alpha",
                "todo_id": "todo_123",
                "session_ref": "sess_opaque_9f2a",
                "session_generation": 2,
                "request_id": "req_07",
                "request_revision": 2,
                "turn_id": "turn_02",
                "attempt_id": "att_02",
                "role": "worker",
                "provider_model": "gpt-5.4",
                "workspace_ref": "ws_alpha_2",
                "observed_at": "2026-12-17T10:15:00Z",
                "host_observed_state": "running",
                "events": [
                    {
                        "event_ref": "evt_gen2_01",
                        "turn_index": 1,
                        "turn_id": "turn_02",
                        "event_kind": "assistant_summary",
                        "status": "ok",
                        "duration_ms": 12,
                        "observed_at": "2026-12-17T10:15:00Z",
                        "summary": "Generation 2 resumed with repaired fixture header; exit code 0.",
                    }
                ],
            },
            {
                "goal_id": "goal-alpha",
                "target_agent_id": "worker-legacy",
                "todo_id": "todo_legacy",
                "session_ref": "sess_legacy_hist_01",
                "source_class": "local_indexed_history",
                "request_id": "req_legacy",
                "turn_id": "turn_legacy",
                "events": [
                    {
                        "event_ref": "evt_legacy_01",
                        "turn_index": 1,
                        "event_kind": "status_note",
                        "summary": "Historical checkpoint before attempt lineage tracking.",
                    }
                ],
            },
            {
                "goal_id": "goal-other",
                "target_agent_id": "worker-other",
                "todo_id": "todo_other_goal",
                "session_ref": "sess_other_goal_01",
                "session_generation": 1,
                "request_id": "req_other_goal",
                "request_revision": 1,
                "turn_id": "turn_other_01",
                "attempt_id": "att_other_01",
                "events": [
                    {
                        "event_ref": "evt_other_01",
                        "turn_index": 1,
                        "event_kind": "assistant_summary",
                        "summary": "Other goal confidential summary.",
                    }
                ],
            },
        ],
    }


def _run_cli_json(
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    *,
    use_entrypoint: bool = True,
) -> tuple[int, dict[str, Any]]:
    runner = entrypoint_main if use_entrypoint else full_cli_main
    code = runner(["--format", "json", *argv])
    captured = capsys.readouterr()
    return code, json.loads(captured.out)


def test_closed_enums_match_rfc_v0_vocabulary() -> None:
    assert [e.value for e in SessionRetrievalOperation] == [
        "locate",
        "timeline",
        "search",
        "read_slice",
    ]
    assert [e.value for e in SessionEventKind] == [
        "assistant_summary",
        "tool_call",
        "tool_error",
        "state_handoff",
        "status_note",
    ]
    assert [e.value for e in SessionSourceClass] == [
        "live_host_observation",
        "local_indexed_history",
        "external_historical_recall",
    ]
    assert [e.value for e in CoverageState] == [
        "complete",
        "partial",
        "stale_index",
        "provider_unavailable",
        "unauthorized_source",
    ]
    assert [e.value for e in RetrievalStatus] == [
        "preview",
        "completed",
        "empty",
        "degraded",
        "scope_rejected",
        "provider_unavailable",
    ]
    assert [e.value for e in RetrievalReasonCode] == [
        "ok",
        "preview_only",
        "missing_scope",
        "cross_scope_mismatch",
        "invalid_session_ref",
        "multiple_bindings",
        "target_not_found",
        "target_unreadable",
        "provider_not_configured",
        "provider_timeout",
        "provider_error",
        "budget_truncated",
        "no_matches",
    ]
    assert [e.value for e in RedactionCategory] == [
        "credential_secret",
        "absolute_path",
        "raw_env_value",
        "oversized_payload",
    ]


def test_preview_first_guard_never_invokes_provider(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """RFC §9 Row 1: invoking without `--execute` returns preview with zero provider calls."""

    # Even if the provider would time out on execution, preview makes 0 provider calls.
    snapshot = _multi_generation_fixture_dict() | {"simulate_error": "timeout"}
    fixture_file = tmp_path / "fixture.json"
    fixture_file.write_text(json.dumps(snapshot), encoding="utf-8")

    for use_entrypoint in (True, False):
        code, packet = _run_cli_json(
            capsys,
            [
                "worker-session-retrieval",
                "search",
                "--goal-id",
                "goal-alpha",
                "--caller-agent-id",
                "peer-coordinator",
                "--session-ref",
                "sess_opaque_9f2a",
                "--session-generation",
                "1",
                "--query",
                "exit code",
                "--fixture-json",
                str(fixture_file),
            ],
            use_entrypoint=use_entrypoint,
        )
        assert code == 0
        assert packet["ok"] is True
        assert packet["status"] == "preview"
        assert packet["reason_code"] == "preview_only"
        assert packet["provider_call_count"] == 0
        assert packet["receipt"]["status"] == "preview"
        assert packet["receipt"]["reason_code"] == "preview_only"
        assert packet["receipt"]["provider_call_count"] == 0
        assert packet["context"]["hits"] == []

    provider = FixtureSessionRetrievalProvider(snapshot)
    unit_res = execute_worker_session_retrieval(
        operation=SessionRetrievalOperation.SEARCH,
        scope=WorkerSessionScope(
            goal_id="goal-alpha",
            caller_agent_id="peer-coordinator",
            session_ref="sess_opaque_9f2a",
            session_generation=1,
        ),
        execute=False,
        provider=provider,
    )
    assert unit_res.status is RetrievalStatus.PREVIEW
    assert unit_res.reason_code is RetrievalReasonCode.PREVIEW_ONLY
    assert unit_res.provider_call_count == 0
    assert provider.call_count == 0


@pytest.mark.parametrize(
    ("bad_handle", "description"),
    [
        (_synthetic_local_unix_path(), "unix absolute path"),
        (_synthetic_local_windows_path(), "windows drive path"),
        ("../parent/sess_1", "parent traversal"),
        ("sess..traversal", "double-dot traversal"),
        ("~/sessions/worker.jsonl", "home-relative path"),
        ("file:" + "//localhost/tmp/session.log", "file URL"),
        ("https://example.com/sessions/123", "https URL"),
        ("https://user:secretpass@example.com/s", "credential URL"),
        (_synthetic_github_token(), "provider token shape"),
        ("api_key=superSecretTokenValue12345", "inline secret assignment"),
        ("sess with space", "whitespace"),
        ("sess\nnewline", "control newline"),
        ("sess\x00nul", "NUL byte"),
        ("", "empty string"),
    ],
)
def test_standardized_opaque_handle_validator_rejects_unsafe_shapes_fail_closed(
    bad_handle: str,
    description: str,
) -> None:
    """RFC §9 Row 2 & §12 (3a): standardized handle helper rejects paths, URLs, traversal, and secrets."""

    with pytest.raises(ScopeValidationError) as exc_info:
        validate_session_ref(bad_handle)
    assert exc_info.value.reason_code is RetrievalReasonCode.INVALID_SESSION_REF, description

    with pytest.raises(ScopeValidationError) as bind_exc:
        validate_binding_ref(bad_handle)
    assert bind_exc.value.reason_code is RetrievalReasonCode.INVALID_SESSION_REF, description

    provider = FixtureSessionRetrievalProvider(_multi_generation_fixture_dict())
    res = execute_worker_session_retrieval(
        operation=SessionRetrievalOperation.LOCATE,
        scope={
            "goal_id": "goal-alpha",
            "caller_agent_id": "peer-coordinator",
            "session_ref": bad_handle or "   ",
        },
        execute=True,
        provider=provider,
    )
    assert res.ok is False
    assert res.status is RetrievalStatus.SCOPE_REJECTED
    assert res.reason_code is RetrievalReasonCode.INVALID_SESSION_REF
    assert res.provider_call_count == 0
    assert provider.call_count == 0
    # Public receipt must remain 100% clean even when input handle carried a secret or path.
    receipt = res.receipt_dict()
    if bad_handle.strip():
        assert bad_handle not in json.dumps(receipt)


def test_fail_closed_scope_and_cross_goal_checks_make_zero_provider_calls(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """RFC §9 Row 2: missing scope, unpinned reads, and cross-goal selectors fail closed with 0 provider calls."""

    provider = FixtureSessionRetrievalProvider(_multi_generation_fixture_dict())

    # 1. Missing scope root.
    missing_goal = execute_worker_session_retrieval(
        operation="locate",
        scope={"caller_agent_id": "peer-coordinator", "target_agent_id": "worker-alpha"},
        execute=True,
        provider=provider,
    )
    assert missing_goal.status is RetrievalStatus.SCOPE_REJECTED
    assert missing_goal.reason_code is RetrievalReasonCode.MISSING_SCOPE
    assert provider.call_count == 0

    # 2. Missing caller_agent_id.
    missing_caller = execute_worker_session_retrieval(
        operation="locate",
        scope={"goal_id": "goal-alpha", "target_agent_id": "worker-alpha"},
        execute=True,
        provider=provider,
    )
    assert missing_caller.status is RetrievalStatus.SCOPE_REJECTED
    assert missing_caller.reason_code is RetrievalReasonCode.MISSING_SCOPE
    assert provider.call_count == 0

    # 3. Missing target selector on locate, and unpinned target on search/timeline/read_slice.
    for op, extra_scope in (
        ("locate", {}),
        ("timeline", {"target_agent_id": "worker-alpha"}),
        ("search", {"target_agent_id": "worker-alpha"}),
        ("read_slice", {"target_agent_id": "worker-alpha"}),
    ):
        unpinned = execute_worker_session_retrieval(
            operation=op,
            scope={"goal_id": "goal-alpha", "caller_agent_id": "peer-coordinator", **extra_scope},
            query="exit code",
            execute=True,
            provider=provider,
        )
        assert unpinned.status is RetrievalStatus.SCOPE_REJECTED
        assert unpinned.reason_code is RetrievalReasonCode.MISSING_SCOPE
        assert provider.call_count == 0

    # 4. Cross-goal todo_id, request_id, session_ref, and unauthorized caller_agent_id.
    for cross_scope in (
        {"todo_id": "todo_other_goal"},
        {"request_id": "req_other_goal"},
        {"session_ref": "sess_other_goal_01"},
        {"caller_agent_id": "other-controller", "target_agent_id": "worker-alpha"},
    ):
        rejected = execute_worker_session_retrieval(
            operation="locate",
            scope={
                "goal_id": "goal-alpha",
                "caller_agent_id": "peer-coordinator",
                **cross_scope,
            },
            execute=True,
            provider=provider,
        )
        assert rejected.ok is False
        assert rejected.status is RetrievalStatus.SCOPE_REJECTED
        assert rejected.reason_code is RetrievalReasonCode.CROSS_SCOPE_MISMATCH
        assert rejected.provider_call_count == 0
        assert provider.call_count == 0

    # 5. CLI check with explicit --registry rejecting unregistered Goal / agent before provider call.
    registry_file = tmp_path / "registry.json"
    registry_file.write_text(
        json.dumps(
            {
                "goals": [
                    {
                        "id": "goal-alpha",
                        "registered_agents": ["peer-coordinator", "worker-alpha"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    fixture_file = tmp_path / "fixture.json"
    fixture_file.write_text(json.dumps(_multi_generation_fixture_dict()), encoding="utf-8")
    code, cli_rejected = _run_cli_json(
        capsys,
        [
            "--registry",
            str(registry_file),
            "worker-session-retrieval",
            "locate",
            "--goal-id",
            "goal-alpha",
            "--caller-agent-id",
            "intruder-agent",
            "--target-agent-id",
            "worker-alpha",
            "--fixture-json",
            str(fixture_file),
            "--execute",
        ],
    )
    assert code == 1
    assert cli_rejected["status"] == "scope_rejected"
    assert cli_rejected["reason_code"] == "cross_scope_mismatch"
    assert cli_rejected["provider_call_count"] == 0


def test_explicit_locate_uncertainty_without_timestamp_guessing() -> None:
    """RFC §9 Row 3: `multiple_bindings`, `target_not_found`, and `target_unreadable` reported explicitly."""

    snapshot = _multi_generation_fixture_dict()
    # Add two attempts within the same session_generation=3 and one unreadable binding.
    snapshot["bindings"].extend(
        [
            {
                "goal_id": "goal-alpha",
                "target_agent_id": "worker-alpha",
                "session_ref": "sess_ambiguous",
                "session_generation": 3,
                "attempt_id": "att_3a",
                "observed_at": "2026-12-17T11:00:00Z",
                "events": [],
            },
            {
                "goal_id": "goal-alpha",
                "target_agent_id": "worker-alpha",
                "session_ref": "sess_ambiguous",
                "session_generation": 3,
                "attempt_id": "att_3b",
                "observed_at": "2026-12-17T11:05:00Z",
                "events": [],
            },
            {
                "goal_id": "goal-alpha",
                "target_agent_id": "worker-alpha",
                "session_ref": "sess_unreadable",
                "session_generation": 1,
                "readable": False,
                "coverage_state": "unauthorized_source",
                "events": [],
            },
        ]
    )
    provider = FixtureSessionRetrievalProvider(snapshot)

    # 1. multiple_bindings on locate (returns all candidates, no timestamp guessing).
    multi_loc = execute_worker_session_retrieval(
        operation="locate",
        scope={
            "goal_id": "goal-alpha",
            "caller_agent_id": "peer-coordinator",
            "session_ref": "sess_ambiguous",
        },
        execute=True,
        provider=provider,
    )
    assert multi_loc.reason_code is RetrievalReasonCode.MULTIPLE_BINDINGS
    assert len(multi_loc.bindings) == 2
    assert all(
        b.uncertainty_reason is RetrievalReasonCode.MULTIPLE_BINDINGS for b in multi_loc.bindings
    )

    # Ambiguous timeline read without disambiguating binding_ref/attempt_id fails with multiple_bindings.
    ambiguous_read = execute_worker_session_retrieval(
        operation="timeline",
        scope={
            "goal_id": "goal-alpha",
            "caller_agent_id": "peer-coordinator",
            "session_ref": "sess_ambiguous",
            "session_generation": 3,
        },
        execute=True,
        provider=provider,
    )
    assert ambiguous_read.ok is False
    assert ambiguous_read.status is RetrievalStatus.DEGRADED
    assert ambiguous_read.reason_code is RetrievalReasonCode.MULTIPLE_BINDINGS

    # 2. target_not_found when querying a non-existent session_ref under the authorized goal.
    not_found = execute_worker_session_retrieval(
        operation="locate",
        scope={
            "goal_id": "goal-alpha",
            "caller_agent_id": "peer-coordinator",
            "session_ref": "sess_nonexistent_999",
        },
        execute=True,
        provider=provider,
    )
    assert not_found.status is RetrievalStatus.EMPTY
    assert not_found.reason_code is RetrievalReasonCode.TARGET_NOT_FOUND
    assert not_found.bindings == ()

    # 3. target_unreadable on unreadable / unauthorized source binding.
    unreadable_loc = execute_worker_session_retrieval(
        operation="locate",
        scope={
            "goal_id": "goal-alpha",
            "caller_agent_id": "peer-coordinator",
            "session_ref": "sess_unreadable",
        },
        execute=True,
        provider=provider,
    )
    assert unreadable_loc.status is RetrievalStatus.DEGRADED
    assert unreadable_loc.reason_code is RetrievalReasonCode.TARGET_UNREADABLE
    assert unreadable_loc.coverage_state is CoverageState.UNAUTHORIZED_SOURCE


def test_cross_generation_binding_continuity_cli_chain_and_legacy_degradation(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """RFC §9 Row 4: full CLI chain stays pinned to generation 1 across worker restart to generation 2."""

    fixture_file = tmp_path / "fixture.json"
    fixture_file.write_text(json.dumps(_multi_generation_fixture_dict()), encoding="utf-8")

    # Step 1: locate --execute discovers distinct binding_refs for generation 1 and generation 2.
    code, located = _run_cli_json(
        capsys,
        [
            "worker-session-retrieval",
            "locate",
            "--goal-id",
            "goal-alpha",
            "--caller-agent-id",
            "peer-coordinator",
            "--target-agent-id",
            "worker-alpha",
            "--fixture-json",
            str(fixture_file),
            "--execute",
        ],
    )
    assert code == 0
    assert located["reason_code"] == "multiple_bindings"
    bindings = located["context"]["bindings"]
    assert len(bindings) == 2
    gen1 = next(item for item in bindings if item["session_generation"] == 1)
    gen2 = next(item for item in bindings if item["session_generation"] == 2)
    assert gen1["binding_ref"] != gen2["binding_ref"]
    assert gen1["request_revision"] == 1 and gen1["turn_id"] == "turn_01" and gen1["attempt_id"] == "att_01"
    assert gen2["request_revision"] == 2 and gen2["turn_id"] == "turn_02" and gen2["attempt_id"] == "att_02"

    # Step 2: timeline --binding-ref <gen1> stays pinned to generation 1 and collapses the 6-event retry storm.
    code, timeline = _run_cli_json(
        capsys,
        [
            "worker-session-retrieval",
            "timeline",
            "--goal-id",
            "goal-alpha",
            "--caller-agent-id",
            "peer-coordinator",
            "--binding-ref",
            gen1["binding_ref"],
            "--limit",
            "2",
            "--fixture-json",
            str(fixture_file),
            "--execute",
        ],
    )
    assert code == 0
    assert timeline["receipt"]["target_refs"]["binding_ref"] == gen1["binding_ref"]
    assert timeline["receipt"]["target_refs"]["session_generation"] == 1
    assert timeline["receipt"]["target_refs"]["request_revision"] == 1
    assert timeline["receipt"]["target_refs"]["turn_id"] == "turn_01"
    assert timeline["receipt"]["target_refs"]["attempt_id"] == "att_01"
    # 6 identical tool_error retry storm events collapsed into 1 item with collapsed_count == 6.
    items = timeline["context"]["items"]
    assert len(items) == 2
    assert items[1]["collapsed_count"] == 6
    assert "[repeated x6]" in items[1]["compact_summary"]
    timeline_cursor = timeline["context"]["next_cursor"]
    assert isinstance(timeline_cursor, str) and timeline_cursor.startswith("wsr_cur_v0_")

    # Mixing generation-1 cursor with generation-2 binding_ref or session_generation=2 fails closed!
    for mismatch_args in (
        ["--binding-ref", gen2["binding_ref"]],
        ["--binding-ref", gen1["binding_ref"], "--session-generation", "2"],
    ):
        bad_code, bad_cursor = _run_cli_json(
            capsys,
            [
                "worker-session-retrieval",
                "timeline",
                "--goal-id",
                "goal-alpha",
                "--caller-agent-id",
                "peer-coordinator",
                *mismatch_args,
                "--cursor",
                timeline_cursor,
                "--fixture-json",
                str(fixture_file),
                "--execute",
            ],
        )
        assert bad_code == 1
        assert bad_cursor["status"] == "scope_rejected"
        assert bad_cursor["reason_code"] == "cross_scope_mismatch"
        assert bad_cursor["provider_call_count"] == 0

    # Step 3: search --binding-ref <gen1> finds only generation-1 hits (never generation-2).
    code, searched = _run_cli_json(
        capsys,
        [
            "worker-session-retrieval",
            "search",
            "--goal-id",
            "goal-alpha",
            "--caller-agent-id",
            "peer-coordinator",
            "--binding-ref",
            gen1["binding_ref"],
            "--query",
            "exited with code 2",
            "--fixture-json",
            str(fixture_file),
            "--execute",
        ],
    )
    assert code == 0
    assert searched["receipt"]["target_refs"]["session_generation"] == 1
    hits = searched["context"]["hits"]
    assert len(hits) == 1
    assert hits[0]["event_ref"] == "evt_0042"

    # Step 4: paginated read-slice --binding-ref <gen1> walks pages deterministically via next_cursor.
    reconstructed: list[str] = []
    next_cursor: str | None = None
    page_count = 0
    while True:
        page_args = [
            "worker-session-retrieval",
            "read-slice",
            "--goal-id",
            "goal-alpha",
            "--caller-agent-id",
            "peer-coordinator",
            "--binding-ref",
            gen1["binding_ref"],
            "--event-ref",
            "evt_0042",
            "--max-chars",
            "1000",
            "--fixture-json",
            str(fixture_file),
            "--execute",
        ]
        if next_cursor is not None:
            page_args.extend(["--cursor", next_cursor])
        code, page = _run_cli_json(capsys, page_args)
        assert code == 0
        assert page["receipt"]["target_refs"]["session_generation"] == 1
        assert page["receipt"]["target_refs"]["attempt_id"] == "att_01"
        slice_obj = page["context"]["slice"]
        assert len(slice_obj["content"]) <= 1000
        reconstructed.append(slice_obj["content"])
        page_count += 1
        next_cursor = slice_obj["next_cursor"]
        if next_cursor is None:
            assert len("".join(reconstructed)) == slice_obj["total_chars"]
            break
    assert page_count >= 2

    # Step 5: legacy historical record missing request_revision / attempt_id degrades to coverage_state=partial.
    code, legacy_loc = _run_cli_json(
        capsys,
        [
            "worker-session-retrieval",
            "locate",
            "--goal-id",
            "goal-alpha",
            "--caller-agent-id",
            "peer-coordinator",
            "--target-agent-id",
            "worker-legacy",
            "--fixture-json",
            str(fixture_file),
            "--execute",
        ],
    )
    assert code == 0
    assert legacy_loc["receipt"]["coverage_state"] == "partial"
    legacy_binding = legacy_loc["context"]["bindings"][0]
    assert legacy_binding["coverage_state"] == "partial"
    assert legacy_binding["request_revision"] is None
    assert legacy_binding["attempt_id"] is None
    assert legacy_binding["session_generation"] is None


@pytest.mark.parametrize(
    ("simulate_error", "expected_status", "expected_reason"),
    [
        (None, RetrievalStatus.PROVIDER_UNAVAILABLE, RetrievalReasonCode.PROVIDER_NOT_CONFIGURED),
        ("timeout", RetrievalStatus.DEGRADED, RetrievalReasonCode.PROVIDER_TIMEOUT),
        ("unavailable", RetrievalStatus.PROVIDER_UNAVAILABLE, RetrievalReasonCode.PROVIDER_ERROR),
        ("error", RetrievalStatus.DEGRADED, RetrievalReasonCode.PROVIDER_ERROR),
    ],
)
def test_fail_open_provider_outage_and_default_off_unconfigured(
    simulate_error: str | None,
    expected_status: RetrievalStatus,
    expected_reason: RetrievalReasonCode,
) -> None:
    """RFC §9 Row 5: unconfigured/timeout/unavailable providers fail open with spends_quota=false and no user gate."""

    provider = (
        None
        if simulate_error is None
        else FixtureSessionRetrievalProvider(
            _multi_generation_fixture_dict() | {"simulate_error": simulate_error}
        )
    )
    result = execute_worker_session_retrieval(
        operation="locate",
        scope={
            "goal_id": "goal-alpha",
            "caller_agent_id": "peer-coordinator",
            "target_agent_id": "worker-alpha",
        },
        execute=True,
        provider=provider,
    )
    assert result.ok is True
    assert result.fail_open is True
    assert result.status is expected_status
    assert result.reason_code is expected_reason
    assert result.coverage_state is CoverageState.PROVIDER_UNAVAILABLE
    packet = result.to_packet()
    assert packet["user_gate_required"] is False
    assert packet["receipt"]["boundary"]["spends_quota"] is False
    assert packet["receipt"]["boundary"]["writes_loopx_state"] is False


def test_budget_caps_and_structured_redaction_protect_context_and_receipt() -> None:
    """RFC §9 Row 6: per-item (<=420), search total (<=3400), read_slice (2000/8000), and redaction."""

    token = _synthetic_github_token()
    bearer = _synthetic_bearer_header()
    unix_path = _synthetic_local_unix_path()
    win_path = _synthetic_local_windows_path()

    # Create 12 large matching events (~600 chars each) + 1 12,000-char oversized event with a boundary-straddling secret.
    boundary_prefix = "A" * 48
    boundary_event_body = (
        f"{boundary_prefix} {token} and {bearer} at {unix_path} and {win_path}\n"
        "export SECRET_WORKER_CONFIG=internal-prod-dsn\n"
        + ("payload_chunk_" * 900)
    )
    snapshot = {
        "schema_version": "worker_session_retrieval_fixture_v0",
        "bindings": [
            {
                "goal_id": "goal-budget",
                "target_agent_id": "worker-budget",
                "binding_ref": "bind_budget_01",
                "session_ref": "sess_budget_01",
                "session_generation": 1,
                "request_id": "req_b1",
                "request_revision": 1,
                "turn_id": "turn_b1",
                "attempt_id": "att_b1",
                "events": [
                    {
                        "event_ref": "evt_big",
                        "turn_index": 1,
                        "event_kind": "tool_error",
                        "summary": boundary_event_body,
                        "content": boundary_event_body,
                    },
                    *[
                        {
                            "event_ref": f"evt_hit_{idx:02d}",
                            "turn_index": idx + 1,
                            "event_kind": "tool_error",
                            "content": f"match_marker failure {idx}: " + ("x" * 600),
                        }
                        for idx in range(1, 13)
                    ],
                ],
            }
        ],
    }
    provider = FixtureSessionRetrievalProvider(snapshot)
    scope = WorkerSessionScope(
        goal_id="goal-budget",
        caller_agent_id="peer-coordinator",
        binding_ref="bind_budget_01",
    )

    # 1. Search with 12 matching oversized hits enforces <=420 chars/hit and <=3400 total chars.
    search_res = execute_worker_session_retrieval(
        operation="search",
        scope=scope,
        query="match_marker",
        limit=25,
        max_chars_per_hit=9999,
        execute=True,
        provider=provider,
    )
    assert search_res.status is RetrievalStatus.COMPLETED
    assert search_res.reason_code is RetrievalReasonCode.BUDGET_TRUNCATED
    assert search_res.truncated is True
    assert all(len(hit.snippet) <= WORKER_SESSION_MAX_CHARS_PER_ITEM for hit in search_res.search_hits)
    assert (
        sum(len(hit.snippet) for hit in search_res.search_hits)
        <= WORKER_SESSION_MAX_SEARCH_TOTAL_CHARS
    )
    assert RedactionCategory.OVERSIZED_PAYLOAD in search_res.redaction_categories

    # 2. read_slice default (2000) and hard ceiling (8000 even when 25000 requested), plus boundary-straddling secret check.
    default_slice = execute_worker_session_retrieval(
        operation="read_slice",
        scope=scope,
        event_ref="evt_big",
        execute=True,
        provider=provider,
    )
    assert default_slice.slice_window is not None
    assert len(default_slice.slice_window.content) == WORKER_SESSION_DEFAULT_READ_SLICE_CHARS

    capped_slice = execute_worker_session_retrieval(
        operation="read_slice",
        scope=scope,
        event_ref="evt_big",
        max_chars=25000,
        execute=True,
        provider=provider,
    )
    assert capped_slice.slice_window is not None
    assert len(capped_slice.slice_window.content) == WORKER_SESSION_MAX_READ_SLICE_CHARS
    assert set(capped_slice.redaction_categories) == {
        RedactionCategory.CREDENTIAL_SECRET,
        RedactionCategory.ABSOLUTE_PATH,
        RedactionCategory.RAW_ENV_VALUE,
        RedactionCategory.OVERSIZED_PAYLOAD,
    }

    # Even when slicing right at offset 0..55 (where the raw token started at char 49), no partial secret leaks!
    split_page_1 = execute_worker_session_retrieval(
        operation="read_slice",
        scope=scope,
        event_ref="evt_big",
        offset=0,
        max_chars=55,
        execute=True,
        provider=provider,
    )
    split_page_2 = execute_worker_session_retrieval(
        operation="read_slice",
        scope=scope,
        event_ref="evt_big",
        offset=55,
        max_chars=120,
        execute=True,
        provider=provider,
    )
    combined = (split_page_1.slice_window.content if split_page_1.slice_window else "") + (
        split_page_2.slice_window.content if split_page_2.slice_window else ""
    )
    for forbidden in (token, token[:10], token[-10:], unix_path, win_path, "internal-prod-dsn"):
        assert forbidden not in combined

    receipt = capped_slice.receipt_dict()
    validate_public_safe_value(
        {k: v for k, v in receipt.items() if k != "boundary"},
        path="receipt_check",
    )
    assert "payload_chunk" not in json.dumps(receipt)


def test_non_authoritative_advisory_guard_and_m7_settlement_rejection(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """RFC §9 Row 7: retrieval never mutates state, grants authority, or satisfies M7 Turn settlement."""

    # Boundary dataclass fails closed if anyone tries to widen authority or validation flags.
    with pytest.raises(ValueError, match="cannot widen"):
        RetrievalBoundary(replaces_independent_validator=True).to_dict()
    with pytest.raises(ValueError, match="cannot widen"):
        RetrievalBoundary(grants_new_action_authority=True).to_dict()
    with pytest.raises(ValueError, match="cannot widen"):
        RetrievalBoundary(writes_loopx_state=True).to_dict()
    with pytest.raises(ValueError, match="cannot widen"):
        RetrievalBoundary(spends_quota=True).to_dict()

    fixture_file = tmp_path / "fixture.json"
    fixture_file.write_text(json.dumps(_multi_generation_fixture_dict()), encoding="utf-8")
    runtime_root = tmp_path / "runtime"
    before_files = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}

    code, receipt_only = _run_cli_json(
        capsys,
        [
            "--runtime-root",
            str(runtime_root),
            "worker-session-retrieval",
            "locate",
            "--goal-id",
            "goal-alpha",
            "--caller-agent-id",
            "peer-coordinator",
            "--target-agent-id",
            "worker-alpha",
            "--fixture-json",
            str(fixture_file),
            "--receipt-only",
            "--execute",
        ],
    )
    assert code == 0
    assert receipt_only["schema_version"] == WORKER_SESSION_RETRIEVAL_RECEIPT_SCHEMA_VERSION
    assert "context" not in receipt_only
    assert receipt_only["boundary"] == {
        "advisory_only": True,
        "grants_new_action_authority": False,
        "replaces_independent_validator": False,
        "raw_transcript_persisted": False,
        "raw_tool_outputs_persisted": False,
        "credentials_captured": False,
        "local_paths_captured": False,
        "writes_loopx_state": False,
        "spends_quota": False,
    }
    # Zero filesystem mutation under runtime_root or tmp_path.
    assert not runtime_root.exists()
    assert before_files == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}

    # M7 Turn settlement controller rejects retrieval receipts and context packets as Turn execution proof.
    provider = FixtureSessionRetrievalProvider(_multi_generation_fixture_dict())
    located = execute_worker_session_retrieval(
        operation="locate",
        scope={
            "goal_id": "goal-alpha",
            "caller_agent_id": "peer-coordinator",
            "target_agent_id": "worker-alpha",
            "session_generation": 2,
        },
        execute=True,
        provider=provider,
    )
    assert located.context_dict()["schema_version"] == WORKER_SESSION_RETRIEVAL_CONTEXT_SCHEMA_VERSION
    assert located.context_dict()["replaces_independent_validator"] is False
    for non_authoritative_payload in (
        located.to_packet(),
        located.receipt_dict(),
        located.context_dict(),
    ):
        with pytest.raises((TypeError, ValueError)):
            ValidatedTurnReceipt.from_execution(non_authoritative_payload)


def test_catalog_router_and_core_distribution_ownership(tmp_path: Path) -> None:
    """Verify catalog registration, single-provider-per-source-class routing, and `loopx-core` staging."""

    catalog = build_capability_catalog_packet()
    ids = [item["id"] for item in catalog["capabilities"]]
    assert WORKER_SESSION_RETRIEVAL_CAPABILITY_ID in ids

    detail = build_capability_detail_packet(WORKER_SESSION_RETRIEVAL_CAPABILITY_ID)["capability"]
    assert detail["provider_id"] == "loopx-core"
    assert detail["default_enabled"] is False
    assert detail["status"] == "experimental"

    # Single-provider-per-source-class router rejects competing providers on the same route (RFC §5.6).
    router = SessionRetrievalProviderRouter()
    p1 = FixtureSessionRetrievalProvider({"provider_id": "p1", "bindings": []})
    p2 = FixtureSessionRetrievalProvider({"provider_id": "p2", "bindings": []})
    router.register(SessionSourceClass.LOCAL_INDEXED_HISTORY, p1)
    assert router.resolve(SessionSourceClass.LOCAL_INDEXED_HISTORY) is p1
    with pytest.raises(ValueError, match="duplicate SessionRetrievalProvider"):
        router.register(SessionSourceClass.LOCAL_INDEXED_HISTORY, p2)

    # Verify `packages/loopx-core/prepare.py` includes `worker_session_retrieval` when tracked.
    spec = importlib.util.spec_from_file_location(
        "core_distribution_prepare",
        REPO_ROOT / "packages/loopx-core/prepare.py",
    )
    assert spec is not None and spec.loader is not None
    prepare_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(prepare_mod)
    synthetic_sources = [
        Path("loopx/capabilities/worker_session_retrieval/__init__.py"),
        Path("loopx/capabilities/worker_session_retrieval/contract.py"),
        Path("loopx/capabilities/worker_session_retrieval/cli.py"),
    ]
    optional = set().union(*prepare_mod._optional_capability_sources(synthetic_sources).values())
    for path in synthetic_sources:
        assert path not in optional
        assert not prepare_mod._cli_compat_source(path)
        assert not prepare_mod._workspace_source(path)


def test_custom_provider_spi_exceptions_and_post_provider_scope_fence() -> None:
    """Verify custom `SessionRetrievalProvider` exceptions fail open while rogue cross-scope responses fail closed."""

    class _CustomProvider:
        provider_id = "custom-spi-probe"

        def __init__(self, mode: str) -> None:
            self.mode = mode

        def locate(self, scope: WorkerSessionScope, *, limit: int, timeout_seconds: float) -> ProviderLocateResponse:
            if self.mode == "timeout":
                raise ProviderTimeoutError("deadline exceeded")
            if self.mode == "unavailable":
                raise ProviderUnavailableError("daemon offline")
            # Rogue provider returning a mismatched session_generation!
            return ProviderLocateResponse(
                bindings=(
                    WorkBindingDescriptor(
                        binding_ref="bind_rogue_1",
                        session_ref="sess_1",
                        session_generation=99,
                        target_agent_id=scope.target_agent_id,
                    ),
                )
            )

        def timeline(self, *args: Any, **kwargs: Any) -> Any:  # pragma: no cover
            raise NotImplementedError

        def search(self, *args: Any, **kwargs: Any) -> Any:  # pragma: no cover
            raise NotImplementedError

        def read_slice(self, *args: Any, **kwargs: Any) -> Any:  # pragma: no cover
            raise NotImplementedError

    base_scope = WorkerSessionScope(
        goal_id="goal-alpha",
        caller_agent_id="peer-coordinator",
        target_agent_id="worker-alpha",
        session_generation=1,
    )

    timed_out = execute_worker_session_retrieval(
        operation="locate",
        scope=base_scope,
        execute=True,
        provider=_CustomProvider("timeout"),
    )
    assert timed_out.ok is True
    assert timed_out.status is RetrievalStatus.DEGRADED
    assert timed_out.reason_code is RetrievalReasonCode.PROVIDER_TIMEOUT

    unavailable = execute_worker_session_retrieval(
        operation="locate",
        scope=base_scope,
        execute=True,
        provider=_CustomProvider("unavailable"),
    )
    assert unavailable.ok is True
    assert unavailable.status is RetrievalStatus.PROVIDER_UNAVAILABLE
    assert unavailable.reason_code is RetrievalReasonCode.PROVIDER_ERROR

    rogue = execute_worker_session_retrieval(
        operation="locate",
        scope=base_scope,
        execute=True,
        provider=_CustomProvider("rogue_generation"),
    )
    assert rogue.ok is False
    assert rogue.status is RetrievalStatus.SCOPE_REJECTED
    assert rogue.reason_code is RetrievalReasonCode.CROSS_SCOPE_MISMATCH
    assert rogue.bindings == ()
