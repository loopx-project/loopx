"""Synthetic registered captures for the Workbench counter browser regression."""

import hashlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from loopx.capabilities.explore.result_log import (
    build_explore_node_event,
    build_explore_finding_event,
)

goal = sys.argv[2] if len(sys.argv) > 2 else "synthetic-cost-study"
text = "Compare observed costs; no causal benefit is established."
pack = dict(
    schema_version="trajectory_assessment_input_v1",
    scope=dict(
        goal_id=goal,
        case_id="synthetic",
        run_id="fixed",
        revision="fixture",
        window="one captured session",
    ),
    objective=text,
    selection=dict(rule="synthetic fixture", population_episodes=1, exhaustive=True),
    sources=[
        dict(
            id="facts",
            artifact="facts.txt",
            artifact_sha256=hashlib.sha256(text.encode()).hexdigest(),
            first_line=1,
            text=text,
        )
    ],
    episodes=[
        dict(
            id="episode",
            question=text,
            source_ids=["facts"],
            eligible_metrics=["evidence_adoption"],
        )
    ],
)
rows = []
seconds = 0
totals = dict(input_tokens=0, cached_input_tokens=0, output_tokens=0)


def append(kind, payload):
    rows.append(
        dict(
            type=kind,
            timestamp=(
                datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=seconds)
            ).isoformat(),
            payload=payload,
        )
    )


append("session_meta", dict(id="session"))
for i in range(10):
    seconds += 1
    append("event_msg", dict(type="task_started", turn_id=f"turn-{i + 1}"))
    seconds += 1
    append(
        "response_item",
        dict(type="message", role="user", content="SENSITIVE_TEXT_NOT_FOR_BROWSER"),
    )
    counts = dict(
        input_tokens=5000 if i == 2 else 0 if i == 0 else 100,
        cached_input_tokens=3000 if i == 2 else 0 if i == 0 else 60,
        output_tokens=0 if i == 0 else 10,
    )
    totals = {key: totals[key] + counts[key] for key in totals}
    seconds += 120 if i == 6 else 1
    append(
        "event_msg",
        dict(
            type="token_count",
            info=dict(total_token_usage=totals.copy(), last_token_usage=counts),
        ),
    )
    seconds += 1
    append(
        "event_msg",
        dict(
            type="turn_aborted" if i == 6 else "task_complete", turn_id=f"turn-{i + 1}"
        ),
    )
seconds += 1
append("event_msg", dict(type="task_started", turn_id="unfinished"))
analysis = dict(
    title="Observed session"
    if goal == "synthetic-cost-study"
    else "Other goal capture",
    input=pack,
    artifacts={"facts.txt": text, "usage.jsonl": "\n".join(map(json.dumps, rows))},
    outputs={},
    usage_jsonl="usage.jsonl",
    usage_session_id="session",
    include_incomplete_usage=True,
)
events = [
    build_explore_node_event(
        goal_id=goal,
        node_id="question",
        title="Compare quality and latency",
        status="blocked",
        blocked_reason="Awaiting controlled follow-up",
        recorded_at="2026-01-01T00:00:00Z",
    )
]
for candidate, quality, latency in [("baseline", 8, 12), ("variant", 7, 10)]:
    evidence = f"result:synthetic-{candidate}"
    metrics = [
        dict(
            metric=metric,
            unit=unit,
            higher_is_better=direction,
            value=value,
            comparison_scope="synthetic:fixed-window",
            input_revision="input:fixed",
            evaluation_ref="method:fixed",
            candidate_ref=f"candidate:{candidate}",
            evidence_ref=evidence,
        )
        for metric, unit, direction, value in [
            ("Quality", "points", True, quality),
            ("Latency", "seconds", False, latency),
        ]
    ]
    events.append(
        build_explore_finding_event(
            goal_id=goal,
            node_id="question",
            finding_id=f"finding-{candidate}",
            title=f"Measured {candidate}",
            status="confirmed",
            summary="Quality and latency have different leaders.",
            measurements=metrics,
            evidence_refs=[evidence],
            recorded_at="2026-01-01T01:00:00Z",
        )
    )
Path(sys.argv[1]).write_text(
    json.dumps(
        dict(
            goal_id=goal,
            display_name="Synthetic cost study",
            events=events,
            analyses=[
                analysis,
                {
                    **analysis,
                    "title": "Second capture"
                    if goal == "synthetic-cost-study"
                    else "Other second capture",
                },
            ],
        )
    )
)
