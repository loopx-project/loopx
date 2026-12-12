"""Thin Python transport adapter for ``loopx/control_plane/todos/backlog_hygiene.ts``.

All per-turn and replan triage rules for stalled ``blocked`` and ``deferred``
Todos live exclusively in the TypeScript owner. This adapter bridges Python
callers over JSON stdin/stdout with zero duplicated decision logic.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

_TS_HYGIENE_MODULE = Path(__file__).resolve().with_name("backlog_hygiene.ts")


class TodoBacklogHygieneTransportError(RuntimeError):
    """Raised when the TypeScript Todo backlog hygiene bridge fails."""


def triage_todo_backlog_hygiene(
    todos: Sequence[Mapping[str, Any]],
    *,
    observed_at: str,
    agent_id: str | None = None,
    stale_blocked_threshold_hours: int | None = None,
    orphaned_ready_threshold_hours: int | None = None,
    max_findings: int | None = None,
) -> dict[str, Any]:
    """Run the TypeScript blocked/deferred Todo backlog hygiene triage owner."""
    node_bin = shutil.which("node")
    if not node_bin:
        raise TodoBacklogHygieneTransportError(
            "node executable is required to invoke loopx/control_plane/todos/backlog_hygiene.ts"
        )

    options: dict[str, Any] = {"observed_at": observed_at}
    if agent_id is not None:
        options["agent_id"] = agent_id
    if stale_blocked_threshold_hours is not None:
        options["stale_blocked_threshold_hours"] = stale_blocked_threshold_hours
    if orphaned_ready_threshold_hours is not None:
        options["orphaned_ready_threshold_hours"] = orphaned_ready_threshold_hours
    if max_findings is not None:
        options["max_findings"] = max_findings

    payload = {"todos": list(todos), "options": options}
    proc = subprocess.run(
        [
            node_bin,
            "--no-warnings",
            "--experimental-strip-types",
            str(_TS_HYGIENE_MODULE),
        ],
        input=json.dumps(payload, separators=(",", ":")),
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit={proc.returncode}"
        raise TodoBacklogHygieneTransportError(
            f"Todo backlog hygiene TS bridge failed: {detail}"
        )
    try:
        parsed = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise TodoBacklogHygieneTransportError(
            f"Todo backlog hygiene TS bridge returned invalid JSON: {exc}"
        ) from exc
    if not isinstance(parsed, dict):
        raise TodoBacklogHygieneTransportError(
            "Todo backlog hygiene TS bridge returned non-object JSON"
        )
    return parsed
