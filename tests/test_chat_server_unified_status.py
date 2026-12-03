"""Unified status-surface routes mounted on LoopX ChatHTTPServer."""
from __future__ import annotations

import http.client
import json
from pathlib import Path
import threading

from loopx.capabilities.periodic_report.incremental import (
    build_periodic_report_publication_candidate,
    commit_periodic_report_publication_cursor,
)
from loopx.capabilities.periodic_report.workspace import (
    build_periodic_report_workspace_projection,
    write_periodic_report_workspace_projection,
)
from loopx.chat_server import ChatHTTPServer, ChatRequestHandler


def _start_chat_server(tmp_path: Path, *, reward_write: bool = False, control_plane_write: bool = False):
    runtime = tmp_path / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    project = tmp_path / "project"
    project.mkdir(parents=True, exist_ok=True)
    (project / "notes.md").write_text("# Review material\n", encoding="utf-8")
    state_file = project / "state.md"
    state_file.write_text("# Synthetic Goal\n\n## Agent Todo\n", encoding="utf-8")
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "common_runtime_root": str(runtime),
                "goals": [
                    {
                        "id": "synthetic-goal",
                        "repo": str(project),
                        "state_file": "state.md",
                        "domain": "project-goal-control-plane",
                        "coordination": {"registered_agents": ["codex"]},
                    }
                ],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.registry_path = registry
    server.runtime_root = runtime
    server.runtime_root_override = str(runtime)
    server.scan_roots = [project]
    server.limit = 20
    server.selected_goal_id = None
    server.verbose = False
    server.ssh_config_path = None
    server.goal_subagent_configuration_enabled = False
    server.reward_write_enabled = reward_write
    server.control_plane_write_enabled = control_plane_write
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, runtime, project


def _call(port: int, method: str, path: str, body: dict | None = None, *, headers: dict[str, str] | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        req_headers = dict(headers or {})
        raw = None
        if body is not None:
            raw = json.dumps(body).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=raw, headers=req_headers)
        res = conn.getresponse()
        return res.status, json.loads(res.read().decode("utf-8"))
    finally:
        conn.close()


def test_chat_server_serves_unified_status_routes_and_preserves_write_gates(tmp_path):
    server, thread, runtime, _project = _start_chat_server(tmp_path)
    port = server.server_address[1]
    try:
        # 1. Periodic report workspace index & projection
        document = {
            "title": "Synthetic milestone",
            "generated_at": "2026-01-02T00:00:00Z",
            "period_window": {"start_at": "2026-01-01T00:00:00Z", "end_at": "2026-01-02T00:00:00Z"},
            "editorial": {"summary": "A synthetic milestone."},
            "sections": [{"items": [{"item_id": "outcome_1", "source_ref": "todo:one", "title": "Validated", "summary": "Passed", "content_kind": "outcome"}]}],
        }
        facts = [{"fact_id": "fact_one", "title": "Validated", "summary": "Passed", "source_ref": "todo:one", "status": "done", "content_kind": "outcome", "change_kind": "added"}]
        projection = build_periodic_report_workspace_projection(
            goal_id="synthetic-goal", agent_id="codex", generation_id="gen_one", document=document, facts=facts,
        )
        write_periodic_report_workspace_projection(
            path=runtime / "goals/synthetic-goal/periodic_reports/run/workspace-projection.json",
            projection=projection,
        )
        candidate = build_periodic_report_publication_candidate(
            goal_id="synthetic-goal", agent_id="codex", generation_id="gen_one",
            trigger_receipt={"coalesced_trigger_ids": ["t1"]},
            facts=[{**facts[0], "fact_fingerprint": "sha256:" + "1" * 64}],
            baseline=None, workspace_projection_sha256=str(projection["content_sha256"]),
        )
        commit_periodic_report_publication_cursor(
            runtime_root=runtime, candidate=candidate, publication_id="pub_one",
            delivered_at="2026-01-02T00:05:00Z", covered_until="2026-01-02T00:00:00Z",
        )
        code, index_res = _call(port, "GET", "/periodic-report-workspace?goal_id=synthetic-goal")
        assert code == 200 and index_res["ok"] is True and index_res["periodic_reports"]["count"] == 1
        sha = projection["content_sha256"]
        code, proj_res = _call(
            port, "GET",
            f"/periodic-report-workspace-projection?goal_id=synthetic-goal&agent_id=codex&generation_id=gen_one&content_sha256={sha}",
        )
        assert code == 200 and proj_res["ok"] is True

        # 2. Review material
        code, mat_res = _call(port, "GET", "/review-material?goal_id=synthetic-goal&path=notes.md")
        assert code == 200 and mat_res["ok"] is True and "Review material" in mat_res["content"]

        # 3. Extension presentation surfaces & projection
        code, ext_res = _call(port, "GET", "/extension-presentation-surfaces")
        assert code == 200 and ext_res["ok"] is True and isinstance(ext_res["presentation_surfaces"], dict)
        assert ext_res["presentation_surfaces"]["schema_version"] == "extension_presentation_surfaces_v0"
        code, ext_missing = _call(port, "GET", "/extension-projection")
        assert code == 400 and ext_missing["ok"] is False

        # 4. Reward & configure-goal dry-run + write-gate refusal (default disabled)
        code, cfg_dry = _call(
            port, "POST", "/control-plane/configure-goal/dry-run",
            {"goal_id": "synthetic-goal", "quota_compute": 5},
        )
        assert code == 200 and cfg_dry["ok"] is True and cfg_dry["dry_run"] is True and cfg_dry["preview_id"]

        code, cfg_apply = _call(
            port, "POST", "/control-plane/configure-goal/apply",
            {"goal_id": "synthetic-goal", "quota_compute": 5, "preview_id": cfg_dry["preview_id"]},
        )
        assert code == 403 and cfg_apply["ok"] is False

        code, rew_append = _call(
            port, "POST", "/reward/append",
            {"goal_id": "synthetic-goal", "decision": "approve", "reward": "positive", "reason_summary": "good", "preview_id": "x"},
        )
        assert code == 403 and rew_append["ok"] is False

        # 5. Non-loopback Origin is rejected by Chat's request gate
        code, denied = _call(
            port, "GET", "/periodic-report-workspace",
            headers={"Origin": "https://evil.example"},
        )
        assert code == 403 and denied["ok"] is False
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def test_chat_server_configure_goal_apply_succeeds_when_write_gate_enabled(tmp_path):
    server, thread, _runtime, _project = _start_chat_server(tmp_path, control_plane_write=True)
    port = server.server_address[1]
    try:
        code, dry = _call(
            port, "POST", "/control-plane/configure-goal/dry-run",
            {"goal_id": "synthetic-goal", "quota_compute": 7},
        )
        assert code == 200 and dry["ok"] is True
        code, applied = _call(
            port, "POST", "/control-plane/configure-goal/apply",
            {"goal_id": "synthetic-goal", "quota_compute": 7, "preview_id": dry["preview_id"]},
        )
        assert code == 200 and applied["ok"] is True and applied["written"] is True
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
