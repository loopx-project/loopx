from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from loopx.control_plane.work_items import task_lease, task_lease_acquire_adapter
from loopx.control_plane.work_items.local_lease_record import read_lease
from loopx.control_plane.work_items.task_lease import (
    MAX_TASK_LEASE_TTL_SECONDS,
    TaskLeaseError,
    normalize_idempotency_key,
    normalize_ttl_seconds,
    release_task_lease,
    renew_task_lease,
    write_scopes_overlap,
)


@pytest.mark.parametrize("raw", [None, b'{"status":"active"}', b"{broken", b"\xff"],
                         ids=["missing", "valid", "invalid-json", "invalid-utf8"])
def test_local_lease_reader_preserves_bytes_and_types_corruption(tmp_path: Path, raw: bytes | None) -> None:
    path = tmp_path / "lease.json"
    if raw is not None:
        path.write_bytes(raw)
        before_mtime = path.stat().st_mtime_ns

    if raw in (b"{broken", b"\xff"):
        with pytest.raises(TaskLeaseError) as error:
            read_lease(path)
        assert error.value.code == "corrupt_lease"
    else:
        assert read_lease(path) == ({"status": "active"} if raw is not None else None)

    if raw is None:
        assert not path.exists()
    else:
        assert path.read_bytes() == raw
        assert path.stat().st_mtime_ns == before_mtime


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        (["docs/**"], ["docs/a.md"], True),
        (["docs/sub/**"], ["docs/sub/a.md"], True),
        (["docs/a*.md"], ["docs/ab.md"], True),
        (["docs/**"], ["docs/sub/**"], True),
        (["**"], ["loopx/cli.py"], True),
        (["src/**/*.py"], ["src/a.py"], True),
        (["**/*.py"], ["setup.py"], True),
        (["src/**/*.py"], ["docs/a.py"], False),
        (["docs/a.md"], ["docs/b.md"], False),
        ([], ["docs/a.md"], False),
        (["src//main.ts"], ["src/./main.ts"], True),
    ],
)
def test_write_scopes_overlap(
    left: list[str],
    right: list[str],
    expected: bool,
) -> None:
    assert write_scopes_overlap(left, right) is expected


@pytest.mark.parametrize("ttl", [0, -1, MAX_TASK_LEASE_TTL_SECONDS + 1])
def test_normalize_ttl_seconds_rejects_out_of_range(ttl: int) -> None:
    with pytest.raises(TaskLeaseError, match="ttl seconds") as error:
        normalize_ttl_seconds(ttl)

    assert error.value.code == "invalid_ttl"


def test_task_lease_default_is_three_hours_with_explicit_override() -> None:
    assert normalize_ttl_seconds(None) == 10800
    assert normalize_ttl_seconds(2700) == 2700


@pytest.mark.parametrize("key", ["", "contains space", "bad$key"])
def test_normalize_idempotency_key_rejects_non_token(key: str) -> None:
    with pytest.raises(TaskLeaseError) as error:
        normalize_idempotency_key(key)

    assert error.value.code == "invalid_idempotency_key"


@pytest.fixture
def retained_lease(tmp_path: Path):
    # Fixed original 1.x bytes; the current runtime must read/release these
    # without relying on a surviving Python lease producer.
    original = json.loads((Path(__file__).parent / "fixtures" / "retained_lease_receipts_1x.json").read_text())["scenarios"]["original"]
    relative, lease = next(iter(original["files"].items()))
    runtime = tmp_path / "runtime"
    path = runtime / relative
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(lease))
    request = {key: original["request"][key] for key in ("goal_id", "todo_id", "owner", "idempotency_key")}
    return path, lease, {**request, "runtime_root": runtime, "expected_version": lease["version"]}


def test_retained_release_enforces_cas_without_rewriting_history(retained_lease) -> None:
    path, lease, request = retained_lease
    before = path.read_bytes()
    with pytest.raises(TaskLeaseError) as error:
        release_task_lease(**{**request, "expected_version": lease["version"] + 1})
    assert error.value.code == "version_mismatch"
    assert path.read_bytes() == before


@pytest.mark.parametrize(("field", "raw"), [
    ("lease_epoch", value) for value in [0, -1, "not-an-epoch", True, False]
] + [("version", value) for value in [-1, "not-a-version", True, False]])
def test_retained_release_rejects_corrupt_generation_without_writes(retained_lease, field, raw) -> None:
    path, lease, request = retained_lease
    path.write_text(json.dumps({**lease, field: raw}))
    before = path.read_bytes()
    with pytest.raises(TaskLeaseError) as error:
        release_task_lease(**request)
    assert error.value.code == "corrupt_lease"
    assert path.read_bytes() == before


def test_lifecycle_mutation_fails_closed_without_registry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 7, 13, tzinfo=timezone.utc)
    monkeypatch.setattr(task_lease, "now_utc", lambda: now)
    runtime_root = tmp_path / "runtime"
    lease_path = task_lease.task_lease_path(
        runtime_root=runtime_root,
        goal_id="goal-a",
        todo_id="todo_missing_registry",
    )
    lease_path.parent.mkdir(parents=True)
    lease_path.write_text(json.dumps({
        "schema_version": "task_lease_v0",
        "status": "active",
        "goal_id": "goal-a",
        "todo_id": "todo_missing_registry",
        "owner": "agent-a",
        "idempotency_key": "turn-1",
        "write_scopes": [],
        "acquire_ttl_seconds": 120,
        "version": 1,
        "lease_epoch": 1,
        "acquired_at": now.isoformat().replace("+00:00", "Z"),
        "updated_at": now.isoformat().replace("+00:00", "Z"),
        "expires_at": (now + timedelta(seconds=120))
            .isoformat()
            .replace("+00:00", "Z"),
    }))
    before = task_lease.read_lease(lease_path)

    with pytest.raises(TaskLeaseError) as error:
        renew_task_lease(
            registry_path=tmp_path / "missing-registry.json",
            runtime_root=runtime_root,
            goal_id="goal-a",
            todo_id="todo_missing_registry",
            owner="agent-a",
            idempotency_key="turn-1",
            expected_version=1,
        )

    assert error.value.code == "goal_not_found"
    assert task_lease.read_lease(lease_path) == before


def test_legacy_generation_and_unrelated_ttl_do_not_block_release(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 7, 13, tzinfo=timezone.utc)
    monkeypatch.setattr(task_lease, "now_utc", lambda: now)
    runtime_root = tmp_path / "runtime"
    lease_path = task_lease.task_lease_path(
        runtime_root=runtime_root,
        goal_id="goal-a",
        todo_id="todo_legacy",
    )
    lease_path.parent.mkdir(parents=True)
    lease_path.write_text(json.dumps({
            "schema_version": "task_lease_v0",
            "goal_id": "goal-a",
            "todo_id": "todo_legacy",
            "owner": "agent-a",
            "idempotency_key": "legacy-key",
            "write_scopes": [],
            "acquire_ttl_seconds": "unrelated-corrupt-legacy-field",
            "version": 7,
            "status": "active",
            "acquired_at": now.isoformat().replace("+00:00", "Z"),
            "updated_at": now.isoformat().replace("+00:00", "Z"),
            "expires_at": (now + timedelta(seconds=120))
            .isoformat()
            .replace("+00:00", "Z"),
        }))

    released = release_task_lease(
        runtime_root=runtime_root,
        goal_id="goal-a",
        todo_id="todo_legacy",
        owner="agent-a",
        idempotency_key="legacy-key",
        expected_version=7,
    )
    assert released["lease"]["lease_epoch"] == 1


@pytest.mark.parametrize(
    ("expected_version", "expected_forwarded"),
    [("2", 2), (2.5, 2)],
)
def test_native_lifecycle_expected_version_keeps_legacy_numeric_coercion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    expected_version: Any,
    expected_forwarded: int,
) -> None:
    import loopx.control_plane.effect_runtime as effect_runtime
    forwarded: list[Any] = []

    def rejecting_effect_runtime_result(
        _method: str,
        params: dict[str, Any],
        *,
        timeout: float,
    ) -> dict[str, Any]:
        assert timeout == 15.0
        forwarded.append(params["expected_version"])
        return {
            "ok": False,
            "schema_version": "task_lease_v0",
            "action": params["operation"],
            "error": "expected_version must be a safe integer or null",
            "error_code": "invalid_request",
        }

    monkeypatch.setattr(
        effect_runtime,
        "effect_runtime_result",
        rejecting_effect_runtime_result,
    )

    with pytest.raises(TaskLeaseError) as error:
        task_lease_acquire_adapter.execute_native_task_lease_lifecycle(
            runtime_root=tmp_path / "runtime",
            goal_id="goal-a",
            todo_id="todo_target",
            operation="release",
            owner="agent-a",
            idempotency_key="lease-a",
            expected_version=expected_version,
        )

    assert error.value.code == "invalid_request"
    assert "expected_version" in str(error.value)
    assert forwarded == [expected_forwarded]


def test_native_lifecycle_expected_version_bool_is_rejected_before_transport(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import loopx.control_plane.effect_runtime as effect_runtime

    def unexpected_effect_runtime_result(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("bool expected_version must be rejected at the adapter edge")

    monkeypatch.setattr(
        effect_runtime,
        "effect_runtime_result",
        unexpected_effect_runtime_result,
    )

    with pytest.raises(TaskLeaseError) as error:
        task_lease_acquire_adapter.execute_native_task_lease_lifecycle(
            runtime_root=tmp_path / "runtime",
            goal_id="goal-a",
            todo_id="todo_target",
            operation="release",
            owner="agent-a",
            idempotency_key="lease-a",
            expected_version=True,
        )

    assert error.value.code == "version_required"


def test_native_task_lease_entry_points_share_effect_runtime_request_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import loopx.control_plane.coordination.local_authority as local_authority
    import loopx.control_plane.effect_runtime as effect_runtime
    import loopx.control_plane.todos.provider_projection as provider_projection

    registry_path = tmp_path / "registry.json"
    registry_path.write_text(
        json.dumps({"goals": [{"id": "goal-a", "registered_agents": ["agent-a"]}]}),
        encoding="utf-8",
    )
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()

    fingerprint_calls = 0

    def counting_fingerprint() -> str:
        nonlocal fingerprint_calls
        fingerprint_calls += 1
        return "fp-scoped-1"

    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint", counting_fingerprint)

    acquire_attempts = 0
    inspect_attempts = 0

    def fake_effect_runtime_result(
        method: str,
        _params: dict[str, Any],
        *,
        timeout: float,
    ) -> dict[str, Any]:
        nonlocal acquire_attempts, inspect_attempts
        assert timeout > 0
        assert effect_runtime._runtime_fingerprint_for_request() == "fp-scoped-1"
        if method == "task_lease.acquire.native":
            acquire_attempts += 1
            if acquire_attempts == 1:
                return {
                    "ok": False,
                    "schema_version": "task_lease_v0",
                    "action": "acquire",
                    "error": "retry snapshot",
                    "error_code": "authority_source_changed",
                }
            return {
                "ok": True,
                "schema_version": "task_lease_v0",
                "action": "acquire",
                "acquired": True,
                "idempotent": False,
                "lease": {"todo_id": "todo_target", "owner": "agent-a"},
                "source_authority": "sqlite_v0",
                "decision_read_from_provider": True,
                "legacy_fallback_used": False,
            }
        if method == "task_lease.lifecycle.native":
            return {
                "ok": True,
                "schema_version": "task_lease_v0",
                "action": "transfer",
                "source_authority": "sqlite_v0",
                "decision_read_from_provider": True,
                "legacy_fallback_used": False,
                "transfer_claim": True,
                "claimed_by": "agent-b",
                "lease": {"todo_id": "todo_target", "owner": "agent-b"},
            }
        if method == "task_lease.inspect.native":
            inspect_attempts += 1
            if inspect_attempts == 1:
                return {
                    "ok": False,
                    "schema_version": "task_lease_v0",
                    "action": "inspect",
                    "error": "retry snapshot",
                    "error_code": "authority_source_changed",
                }
            return {
                "ok": True,
                "schema_version": "task_lease_v0",
                "action": "inspect",
                "active": True,
                "source_authority": "sqlite_v0",
                "provider_revision": "rev-1",
                "legacy_fallback_used": False,
            }
        raise AssertionError(f"unexpected method: {method}")

    def fake_local_authority_is_promoted(*, runtime_root: Path, goal_id: str) -> bool:
        assert effect_runtime._runtime_fingerprint_for_request() == "fp-scoped-1"
        return True

    def fake_settle_projection(
        result: dict[str, Any],
        *,
        registry_path: Path,
        runtime_root: Path,
        goal_id: str,
    ) -> dict[str, Any]:
        assert effect_runtime._runtime_fingerprint_for_request() == "fp-scoped-1"
        return {**result, "projection_settled": True}

    monkeypatch.setattr(effect_runtime, "effect_runtime_result", fake_effect_runtime_result)
    monkeypatch.setattr(local_authority, "local_authority_is_promoted", fake_local_authority_is_promoted)
    monkeypatch.setattr(provider_projection, "settle_canonical_todo_projection", fake_settle_projection)

    acquire_res = task_lease_acquire_adapter.execute_native_task_lease_acquire(
        registry_path=registry_path,
        runtime_root=runtime_root,
        goal_id="goal-a",
        todo_id="todo_target",
        owner="agent-a",
        idempotency_key="lease-a",
        ttl_seconds=300,
    )
    assert acquire_res["ok"] is True
    assert acquire_attempts == 2
    assert fingerprint_calls == 1

    lifecycle_res = task_lease_acquire_adapter.execute_native_task_lease_lifecycle(
        registry_path=registry_path,
        runtime_root=runtime_root,
        goal_id="goal-a",
        todo_id="todo_target",
        operation="transfer",
        owner="agent-a",
        idempotency_key="lease-a",
        new_owner="agent-b",
        new_idempotency_key="lease-b",
        transfer_claim=True,
        expected_version=1,
        ttl_seconds=300,
    )
    assert lifecycle_res["projection_settled"] is True
    assert fingerprint_calls == 2

    inspect_res = task_lease_acquire_adapter.inspect_native_task_lease(
        registry_path=registry_path,
        runtime_root=runtime_root,
        goal_id="goal-a",
        todo_id="todo_target",
    )
    assert inspect_res["active"] is True
    assert inspect_attempts == 2
    assert fingerprint_calls == 3
