#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from loopx.capabilities.periodic_report import (  # noqa: E402
    build_periodic_report_run,
    build_periodic_report_trigger_decision,
)
from loopx.capabilities.periodic_report.incremental import (  # noqa: E402
    build_periodic_report_publication_candidate,
    commit_periodic_report_publication_cursor,
    read_periodic_report_publication_cursor,
)


def check_publication(root: Path, report: dict[str, Any]) -> None:
    owner = {"goal_id": "sample-goal", "agent_id": "sample-agent"}
    candidate = build_periodic_report_publication_candidate(
        **owner, generation_id=report["run_id"], trigger_receipt=report["trigger_receipt"],
        facts=[], baseline=None,
    )
    assert read_periodic_report_publication_cursor(runtime_root=root, **owner) is None

    def publish(publication_id: str, at: str) -> dict[str, Any]:
        return commit_periodic_report_publication_cursor(
            runtime_root=root, candidate=candidate, publication_id=publication_id,
            delivered_at=at, covered_until=report["period_window"]["end_at"],
        )

    # Simulate confirmation, a delayed retry and a conflicting delivery for this window.
    first = publish("delivery:first", "2026-07-20T01:01:00Z")
    assert read_periodic_report_publication_cursor(runtime_root=root, **owner) == first
    assert first["publication_id"] == "delivery:first" and first["generation_id"] == report["run_id"]
    assert first["covered_until"] == "2026-07-20T00:00:00Z"
    assert first["covered_trigger_ids"] == report["trigger_receipt"]["coalesced_trigger_ids"]
    assert publish("delivery:first", "2026-07-20T01:02:00Z") == first
    try:
        publish("delivery:other", "2026-07-20T01:02:00Z")
    except ValueError:
        pass
    else:
        raise AssertionError("a different delivery reused an already published report")
    assert read_periodic_report_publication_cursor(runtime_root=root, **owner) == first


def main() -> None:
    trigger = build_periodic_report_trigger_decision(
        {
            "schema_version": "periodic_report_trigger_request_v0",
            "evaluated_at": "2026-07-20T01:00:00Z",
            "profile": {
                "profile_id": "sample_weekly",
                "profile_version": "v1",
            },
            "trigger_policy": {
                "enabled_kinds": ["cadence_due", "vision_closed"],
                "minimum_interval_seconds": 21600,
            },
            "candidates": [
                {
                    "trigger_kind": "vision_closed",
                    "observed_at": "2026-07-20T00:45:00Z",
                    "source_ref": "vision:sample-stage",
                    "evidence_digest": "sha256:sample-stage-closed",
                    "facts": {
                        "transition": "vision_closed",
                        "acceptance": "validated",
                        "continuation": "successor_established",
                    },
                }
            ],
        }
    )
    assert trigger["eligible"] is True
    assert trigger["report_kind"] == "milestone_update"
    payload = build_periodic_report_run(
        {
            "schema_version": "periodic_report_run_request_v0",
            "generated_at": "2026-07-20T01:00:00Z",
            "period_window": {
                "start_at": "2026-07-13T00:00:00Z",
                "end_at": "2026-07-20T00:00:00Z",
            },
            "profile": {
                "profile_id": "sample_weekly",
                "profile_version": "v1",
            },
            "trigger_receipt": trigger,
            "source_snapshots": [
                {
                    "source_id": "activity",
                    "source_kind": "project_activity",
                    "status": "complete",
                    "observed_at": "2026-07-20T00:30:00Z",
                    "snapshot_digest": "sha256:sample",
                    "item_count": 4,
                }
            ],
            "artifact_receipt": {
                "artifact_id": "sample_digest",
                "renderer_id": "sample_markdown",
                "renderer_kind": "markdown",
                "status": "pending",
            },
            "sink_receipts": [
                {
                    "sink_id": "sample_archive",
                    "sink_kind": "resource_store",
                    "sink_role": "archive",
                    "status": "pending",
                },
                {
                    "sink_id": "sample_delivery",
                    "sink_kind": "message_channel",
                    "sink_role": "delivery",
                    "status": "pending",
                },
            ],
            "retry_policy": {"attempt": 1, "max_attempts": 3},
        }
    )
    assert payload["schema_version"] == "periodic_report_v0"
    assert payload["run_state"]["status"] == "pending"
    assert payload["trigger_receipt"]["report_kind"] == "milestone_update"
    assert payload["boundary"]["provider_neutral"] is True
    with TemporaryDirectory() as temporary:
        check_publication(Path(temporary), payload)
    print(payload["run_id"])


if __name__ == "__main__":
    main()
