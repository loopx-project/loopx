from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
from threading import Thread
from typing import Iterator
import urllib.request
import urllib.error

import pytest

from loopx.status_server import (
    DEFAULT_CONFIGURE_GOAL_APPLY_PATH,
    DEFAULT_CONFIGURE_GOAL_DRY_RUN_PATH,
    DEFAULT_REWARD_APPEND_PATH,
    DEFAULT_REWARD_DRY_RUN_PATH,
    DEFAULT_STATUS_PATH,
    StatusHTTPServer,
    StatusRequestHandler,
)


@contextmanager
def _status_server(tmp_path: Path, *, reward_write_enabled: bool = False) -> Iterator[str]:
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"goals": []}) + "\n", encoding="utf-8")
    server = StatusHTTPServer(("127.0.0.1", 0), StatusRequestHandler)
    server.registry_path = registry
    server.runtime_root_override = str(tmp_path / "runtime")
    server.scan_roots = [tmp_path]
    server.limit = 80
    server.status_path = DEFAULT_STATUS_PATH
    server.reward_dry_run_path = DEFAULT_REWARD_DRY_RUN_PATH
    server.reward_append_path = DEFAULT_REWARD_APPEND_PATH
    server.reward_write_enabled = reward_write_enabled
    server.configure_goal_dry_run_path = DEFAULT_CONFIGURE_GOAL_DRY_RUN_PATH
    server.configure_goal_apply_path = DEFAULT_CONFIGURE_GOAL_APPLY_PATH
    server.control_plane_write_enabled = False
    server.goal_subagent_configuration_enabled = False
    server.verbose = False
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def test_status_endpoint_defers_repository_boundary_scan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected_scan(*args, **kwargs):
        pytest.fail("operational status opened public scan inputs")

    monkeypatch.setattr("loopx.contract.scan_public_boundary", unexpected_scan)

    with _status_server(tmp_path) as base_url:
        with urllib.request.urlopen(f"{base_url}{DEFAULT_STATUS_PATH}", timeout=5) as response:
            payload = json.loads(response.read().decode("utf-8"))

    assert payload["ok"] is True
    assert any("public boundary scan deferred" in check for check in payload["contract"]["checks"])


def test_status_keeps_its_startup_identity_after_package_replacement(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    current = {"schema_version": "loopx_runtime_identity_v1", "package_fingerprint": "sha256:original"}
    monkeypatch.setattr("loopx.status_server.release_runtime_identity", lambda: dict(current))
    with _status_server(tmp_path) as base_url:
        current["package_fingerprint"] = "sha256:replacement"
        with urllib.request.urlopen(f"{base_url}/?readiness=1", timeout=5) as response:
            payload = json.load(response)
        assert payload["runtime_identity"]["package_fingerprint"] == "sha256:original"


def test_status_endpoint_forwards_goal_activation_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []

    def fake_collect_status(**kwargs: object) -> dict[str, object]:
        calls.append(kwargs)
        return {"ok": True, "contract": {"ok": True}}

    monkeypatch.setattr("loopx.status_server.collect_status", fake_collect_status)

    with _status_server(tmp_path) as base_url:
        with urllib.request.urlopen(
            f"{base_url}{DEFAULT_STATUS_PATH}?goal_activation=active",
            timeout=5,
        ) as response:
            payload = json.loads(response.read().decode("utf-8"))

    assert payload["ok"] is True
    assert calls[0]["activation_state_filter"] == "active"


def test_status_endpoint_rejects_unknown_goal_activation_scope(tmp_path: Path) -> None:
    with _status_server(tmp_path) as base_url:
        with pytest.raises(urllib.error.HTTPError) as raised:
            urllib.request.urlopen(
                f"{base_url}{DEFAULT_STATUS_PATH}?goal_activation=archived",
                timeout=5,
            )

    assert raised.value.code == 400
    payload = json.loads(raised.value.read().decode("utf-8"))
    assert payload["error"] == "goal_activation must be active or stopped"


def test_status_service_identity_is_public_and_versioned(tmp_path: Path) -> None:
    with _status_server(tmp_path) as base_url:
        with urllib.request.urlopen(base_url, timeout=5) as response:
            payload = json.loads(response.read().decode("utf-8"))

    assert payload["source"] == "serve-status"
    assert payload["runtime_identity"]["schema_version"] == (
        "loopx_runtime_identity_v1"
    )
    assert set(payload["runtime_identity"]) == {
        "schema_version",
        "package_version",
        "release_id",
        "source_revision",
    }


def test_readiness_checks_registry_without_projecting_goals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden_projection(**kwargs: object) -> dict[str, object]:
        raise AssertionError("readiness must not project goals")

    monkeypatch.setattr("loopx.status_server.collect_status", forbidden_projection)
    with _status_server(tmp_path) as base_url:
        with urllib.request.urlopen(f"{base_url}/?readiness=1", timeout=5) as response:
            payload = json.load(response)
        assert payload["readiness"] == {
            "schema_version": "loopx_status_readiness_v0",
            "state": "ready",
            "reason": "registry_readable",
        }
        assert payload["runtime_identity"]["schema_version"] == "loopx_runtime_identity_v1"
        (tmp_path / "registry.json").write_text("{", encoding="utf-8")
        with urllib.request.urlopen(f"{base_url}/?readiness=1", timeout=5) as response:
            failed = json.load(response)
        assert failed["readiness"]["state"] == "failed"
        assert failed["readiness"]["reason"] == "registry_invalid"
        assert str(tmp_path) not in json.dumps(failed)
        with urllib.request.urlopen(f"{base_url}/healthz", timeout=5) as response:
            assert json.load(response) == {"ok": True}
        with urllib.request.urlopen(base_url, timeout=5) as response:
            assert "readiness" not in json.load(response)
        (tmp_path / "registry.json").unlink()
        with urllib.request.urlopen(f"{base_url}/?readiness=1", timeout=5) as response:
            assert json.load(response)["readiness"]["state"] == "ready"


@pytest.mark.parametrize("content", ["[]", "null", "42", '"text"'])
def test_readiness_rejects_non_object_registry(tmp_path: Path, content: str) -> None:
    with _status_server(tmp_path) as base_url:
        (tmp_path / "registry.json").write_text(content, encoding="utf-8")
        with urllib.request.urlopen(f"{base_url}/?readiness=1", timeout=5) as response:
            assert json.load(response)["readiness"]["reason"] == "registry_invalid"


def test_readiness_reports_io_failure_without_exception_text(tmp_path: Path) -> None:
    with _status_server(tmp_path) as base_url:
        registry = tmp_path / "registry.json"
        registry.unlink()
        registry.mkdir()
        with urllib.request.urlopen(f"{base_url}/?readiness=1", timeout=5) as response:
            payload = json.load(response)
        assert payload["readiness"]["reason"] == "registry_unavailable"
        assert str(tmp_path) not in json.dumps(payload)


@pytest.mark.parametrize("query", ["readiness=", "readiness=0", "readiness=1&readiness=1"])
def test_readiness_rejects_ambiguous_query(tmp_path: Path, query: str) -> None:
    with _status_server(tmp_path) as base_url:
        with pytest.raises(urllib.error.HTTPError) as raised:
            urllib.request.urlopen(f"{base_url}/?{query}", timeout=5)
        assert raised.value.code == 400


def test_readiness_rejects_public_browser_origin(tmp_path: Path) -> None:
    with _status_server(tmp_path) as base_url:
        request = urllib.request.Request(
            f"{base_url}/?readiness=1", headers={"Origin": "https://example.com"},
        )
        with pytest.raises(urllib.error.HTTPError) as raised:
            urllib.request.urlopen(request, timeout=5)
        assert raised.value.code == 403


@pytest.mark.parametrize("query", ["goal_activation=", "goal_activation=active&goal_activation="])
def test_status_endpoint_rejects_blank_goal_activation_scope(tmp_path: Path, query: str) -> None:
    with _status_server(tmp_path) as base_url:
        with pytest.raises(urllib.error.HTTPError) as raised:
            urllib.request.urlopen(
                f"{base_url}{DEFAULT_STATUS_PATH}?{query}",
                timeout=5,
            )

    assert raised.value.code == 400
    payload = json.loads(raised.value.read().decode("utf-8"))
    assert payload["error"] == "goal_activation must be active or stopped"


@pytest.mark.parametrize(
    "field",
    [
        "clear_allowed_domains",
        "clear_registered_agents",
        "clear_peer_task_coordinator",
        "self_repair_enabled",
        "self_repair_health",
        "self_repair_waiting_projection",
        "spawn_allowed",
        "clear_supervisor",
        "replace_write_scope",
        "clear_write_scope",
        "clear_boundary_authority",
    ],
)
def test_configure_goal_rejects_string_boolean_flags(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    field: str,
) -> None:
    calls: list[dict[str, object]] = []

    def fake_configure_goal(**kwargs: object) -> dict[str, object]:
        calls.append(kwargs)
        return {
            "dry_run": True,
            "execute": False,
            "written": False,
            "changed": False,
            "goal_id": "goal-a",
            "changed_fields": [],
            "before": {},
            "after": {},
        }

    monkeypatch.setattr(
        "loopx.status_server.configure_goal_with_global_sync",
        fake_configure_goal,
    )
    with _status_server(tmp_path) as base_url:
        request = urllib.request.Request(
            f"{base_url}{DEFAULT_CONFIGURE_GOAL_DRY_RUN_PATH}",
            data=json.dumps({"goal_id": "goal-a", field: "false"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as raised:
            urllib.request.urlopen(request, timeout=5)

    assert raised.value.code == 400
    payload = json.loads(raised.value.read().decode("utf-8"))
    assert payload["error"] == f"{field} must be a JSON boolean"
    assert calls == []


def test_reward_append_rejects_string_boolean_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        "loopx.status_server.append_human_reward",
        lambda **kwargs: calls.append(kwargs) or {"goal_id": "goal-a"},
    )

    with _status_server(tmp_path, reward_write_enabled=True) as base_url:
        request = urllib.request.Request(
            f"{base_url}{DEFAULT_REWARD_APPEND_PATH}",
            data=json.dumps(
                {
                    "goal_id": "goal-a",
                    "run_generated_at": "2026-09-07T00:00:00Z",
                    "decision": "ship",
                    "reward": "positive",
                    "reason_summary": "verified",
                    "preview_id": "preview",
                    "write_active_state_summary": "false",
                }
            ).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Origin": "http://127.0.0.1",
            },
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as raised:
            urllib.request.urlopen(request, timeout=5)

    assert raised.value.code == 400
    payload = json.loads(raised.value.read().decode("utf-8"))
    assert payload["error"] == "write_active_state_summary must be a JSON boolean"
    assert calls == []


def test_status_endpoint_reuses_digest_verified_run_index_and_detects_in_place_updates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import loopx.history as history_module

    project_root = tmp_path / "project"
    project_root.mkdir()
    state_path = project_root / "goal-a.md"
    state_path.write_text("# goal-a\n", encoding="utf-8")
    runtime_root = tmp_path / "runtime"
    runs_dir = runtime_root / "goals" / "goal-a" / "runs"
    runs_dir.mkdir(parents=True)
    index_path = runs_dir / "index.jsonl"
    row1 = {"goal_id": "goal-a", "generated_at": "2026-09-17T00:00:00Z", "classification": "probe_1"}
    row2 = {"goal_id": "goal-a", "generated_at": "2026-09-17T00:01:00Z", "classification": "probe_2"}
    index_path.write_text(json.dumps(row1) + "\n", encoding="utf-8")

    reads: list[Path] = []
    original_load = history_module.load_index_snapshot

    def count_reads(path: Path, **kwargs: object):
        reads.append(path)
        return original_load(path, **kwargs)

    monkeypatch.setattr(history_module, "load_index_snapshot", count_reads)

    with _status_server(tmp_path) as base_url:
        registry = tmp_path / "registry.json"
        registry.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "common_runtime_root": str(runtime_root),
                    "goals": [
                        {
                            "id": "goal-a",
                            "domain": "test",
                            "status": "active",
                            "repo": str(project_root),
                            "state_file": state_path.name,
                            "adapter": {"kind": "test_v0", "status": "connected-read-only"},
                            "authority_sources": [],
                        }
                    ],
                }
            )
            + "\n",
            encoding="utf-8",
        )
        with urllib.request.urlopen(f"{base_url}{DEFAULT_STATUS_PATH}", timeout=10) as resp:
            first = json.loads(resp.read().decode("utf-8"))
        with urllib.request.urlopen(f"{base_url}{DEFAULT_STATUS_PATH}", timeout=10) as resp:
            second = json.loads(resp.read().decode("utf-8"))

        assert reads == [index_path]
        assert first["run_history"]["goals"][0]["unique_runs"] == 1
        assert second["run_history"]["goals"][0]["unique_runs"] == 1
        assert second["run_history"]["goals"][0]["index_digest"] == first["run_history"]["goals"][0]["index_digest"]

        with index_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row2) + "\n")

        with urllib.request.urlopen(f"{base_url}{DEFAULT_STATUS_PATH}", timeout=10) as resp:
            third = json.loads(resp.read().decode("utf-8"))

        assert reads == [index_path, index_path]
        assert third["run_history"]["goals"][0]["unique_runs"] == 2
        assert third["run_history"]["goals"][0]["index_digest"] != first["run_history"]["goals"][0]["index_digest"]
