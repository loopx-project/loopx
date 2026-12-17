#!/usr/bin/env python3
"""Public smoke for `worker-session-retrieval` Milestone M0 (RFC §9)."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def run_cli(*args: str, expected_code: int = 0) -> dict[str, Any]:
    completed = subprocess.run(
        [sys.executable, "-m", "loopx.entrypoint", "--format", "json", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == expected_code, (
        completed.returncode,
        completed.stdout,
        completed.stderr,
    )
    parsed = json.loads(completed.stdout)
    assert isinstance(parsed, dict)
    return parsed


def main() -> int:
    # Assemble synthetic secrets and local paths dynamically so no token/path shape sits in source.
    synthetic_token = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2"
    synthetic_path = "/" + "Users/synthetic-worker/workspace/runner.py"

    with tempfile.TemporaryDirectory(prefix="loopx-wsr-smoke-") as raw_tmp:
        fixture_path = Path(raw_tmp) / "snapshot.json"
        fixture_path.write_text(
            json.dumps(
                {
                    "schema_version": "worker_session_retrieval_fixture_v0",
                    "provider_id": "fixture-session-store",
                    "scope_declarations": {
                        "goal-alpha": {"todo_ids": ["todo_alpha"]},
                        "goal-beta": {"todo_ids": ["todo_beta"]},
                    },
                    "bindings": [
                        {
                            "goal_id": "goal-alpha",
                            "target_agent_id": "worker-alpha",
                            "todo_id": "todo_alpha",
                            "session_ref": "sess_opaque_alpha",
                            "session_generation": 1,
                            "request_id": "req_01",
                            "request_revision": 1,
                            "turn_id": "turn_01",
                            "attempt_id": "att_01",
                            "events": [
                                {
                                    "event_ref": "evt_gen1_err",
                                    "turn_index": 1,
                                    "turn_id": "turn_01",
                                    "event_kind": "tool_error",
                                    "summary": f"Exit code 2 at {synthetic_path} with {synthetic_token}",
                                    "content": (
                                        f"Validation exit code 2 while reading {synthetic_path} "
                                        f"using {synthetic_token}. " + ("detail " * 40)
                                    ),
                                }
                            ],
                        },
                        {
                            "goal_id": "goal-alpha",
                            "target_agent_id": "worker-alpha",
                            "todo_id": "todo_alpha",
                            "session_ref": "sess_opaque_alpha",
                            "session_generation": 2,
                            "request_id": "req_01",
                            "request_revision": 2,
                            "turn_id": "turn_02",
                            "attempt_id": "att_02",
                            "events": [
                                {
                                    "event_ref": "evt_gen2_ok",
                                    "turn_index": 1,
                                    "turn_id": "turn_02",
                                    "event_kind": "assistant_summary",
                                    "summary": "Generation 2 restarted cleanly.",
                                }
                            ],
                        },
                    ],
                }
            ),
            encoding="utf-8",
        )

        # 1. Preview-first guard: zero provider calls without --execute.
        preview = run_cli(
            "worker-session-retrieval",
            "locate",
            "--goal-id",
            "goal-alpha",
            "--caller-agent-id",
            "peer-coordinator",
            "--target-agent-id",
            "worker-alpha",
            "--fixture-json",
            str(fixture_path),
        )
        assert preview["status"] == "preview"
        assert preview["reason_code"] == "preview_only"
        assert preview["provider_call_count"] == 0

        # 2. Fail-closed cross-goal rejection before provider access.
        rejected = run_cli(
            "worker-session-retrieval",
            "locate",
            "--goal-id",
            "goal-alpha",
            "--caller-agent-id",
            "peer-coordinator",
            "--todo-id",
            "todo_beta",
            "--fixture-json",
            str(fixture_path),
            "--execute",
            expected_code=1,
        )
        assert rejected["status"] == "scope_rejected"
        assert rejected["reason_code"] == "cross_scope_mismatch"
        assert rejected["provider_call_count"] == 0

        # 3. Locate -> search -> paginated read-slice pinned to generation 1.
        located = run_cli(
            "worker-session-retrieval",
            "locate",
            "--goal-id",
            "goal-alpha",
            "--caller-agent-id",
            "peer-coordinator",
            "--target-agent-id",
            "worker-alpha",
            "--fixture-json",
            str(fixture_path),
            "--execute",
        )
        assert located["reason_code"] == "multiple_bindings"
        bindings = located["context"]["bindings"]
        assert len(bindings) == 2
        gen1_binding = next(b["binding_ref"] for b in bindings if b["session_generation"] == 1)

        searched = run_cli(
            "worker-session-retrieval",
            "search",
            "--goal-id",
            "goal-alpha",
            "--caller-agent-id",
            "peer-coordinator",
            "--binding-ref",
            gen1_binding,
            "--query",
            "exit code",
            "--fixture-json",
            str(fixture_path),
            "--execute",
        )
        assert searched["status"] == "completed"
        assert searched["receipt"]["target_refs"]["session_generation"] == 1
        assert searched["receipt"]["target_refs"]["attempt_id"] == "att_01"
        assert set(searched["receipt"]["redaction_categories"]) >= {
            "credential_secret",
            "absolute_path",
        }
        snippet = searched["context"]["hits"][0]["snippet"]
        assert synthetic_token not in snippet and synthetic_path not in snippet
        assert synthetic_token not in json.dumps(searched["receipt"])

        page1 = run_cli(
            "worker-session-retrieval",
            "read-slice",
            "--goal-id",
            "goal-alpha",
            "--caller-agent-id",
            "peer-coordinator",
            "--binding-ref",
            gen1_binding,
            "--event-ref",
            "evt_gen1_err",
            "--max-chars",
            "80",
            "--fixture-json",
            str(fixture_path),
            "--execute",
        )
        assert len(page1["context"]["slice"]["content"]) <= 80
        assert page1["receipt"]["boundary"]["advisory_only"] is True
        assert page1["receipt"]["boundary"]["writes_loopx_state"] is False
        assert page1["receipt"]["boundary"]["spends_quota"] is False

    print("worker-session-retrieval-smoke: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
