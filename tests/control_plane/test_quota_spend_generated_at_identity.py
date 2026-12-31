"""Quota spend identity must stay unique when two debits share a wall-clock second.

``quota spend-slot`` stamps ``generated_at`` at second resolution, and the
rolling ledger keys each spend by that stamp. A second spend in the same
second currently reuses the first stamp, so ``quota void-slot`` cannot name
one debit and a void subtracts from the merged bucket.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from loopx.control_plane.quota.slot_accounting import (
    build_quota_slot_void_preview_for_decision,
    commit_quota_slot_void,
)
from loopx.control_plane.quota.spend_commit import (
    quota_spend_index_digest,
    record_quota_slot_spend_from_preview,
)
from loopx.quota import goal_quota_with_spend_ledger


GOAL_ID = "quota-spend-generated-at-identity"
AGENT_A = "agent-a"
AGENT_B = "agent-b"


def _decision(agent_id: str, spent_slots: int) -> dict[str, Any]:
    return {
        "should_run": True,
        "normal_delivery_allowed": True,
        "recovery_delivery_allowed": False,
        "effective_action": "advance",
        "self_repair_allowed": False,
        "capability_repair_allowed": False,
        "workspace_repair_allowed": False,
        "state": "eligible",
        "safe_bypass_allowed": False,
        "safe_bypass_kind": None,
        "blocked_action_scope": None,
        "agent_identity": {"agent_id": agent_id},
        "quota": {
            "compute": 1.0,
            "window_hours": 24,
            "slot_minutes": 1,
            "spent_slots": spent_slots,
            "allowed_slots": 1440,
        },
    }


def _preview(
    agent_id: str,
    slots: int,
    spent_before: int,
    digest: str | None,
) -> dict[str, Any]:
    return {
        "ok": True,
        "mode": "spend-slot",
        "dry_run": True,
        "goal_id": GOAL_ID,
        "slots": slots,
        "agent_id": agent_id,
        "appended": False,
        "registry_mutated": False,
        "expected_index_digest": digest,
        "before": _decision(agent_id, spent_before),
        "after": _decision(agent_id, spent_before + slots),
        "delivery_completion_spend": False,
        "safe_bypass_spend": False,
        "delivery_workspace_validated": False,
    }


def _spend(
    runtime_root: Path,
    *,
    agent_id: str,
    slots: int,
    spent_before: int,
) -> dict[str, Any]:
    index_path = runtime_root / "goals" / GOAL_ID / "runs" / "index.jsonl"
    digest = quota_spend_index_digest(index_path) if index_path.exists() else None
    return record_quota_slot_spend_from_preview(
        _preview(agent_id, slots, spent_before, digest),
        {"runtime_root": str(runtime_root)},
        goal_id=GOAL_ID,
        execute=True,
        source="heartbeat",
    )


def _load_runs(runtime_root: Path) -> list[dict[str, Any]]:
    runs_dir = runtime_root / "goals" / GOAL_ID / "runs"
    rows: list[dict[str, Any]] = []
    for line in (runs_dir / "index.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        artifact = json.loads(Path(row["json_path"]).read_text(encoding="utf-8"))
        rows.append({**artifact, **row, "quota_event": artifact.get("quota_event")})
    return rows


def _ledger(runtime_root: Path) -> dict[str, Any]:
    return goal_quota_with_spend_ledger(
        {
            "id": GOAL_ID,
            "quota": {
                "compute": 1.0,
                "window_hours": 24,
                "slot_minutes": 1,
                "allowed_slots": 1440,
            },
        },
        _load_runs(runtime_root),
        now=datetime.now(timezone.utc) + timedelta(seconds=2),
        runs_dir=runtime_root / "goals" / GOAL_ID / "runs",
    )


def test_same_second_spends_keep_distinct_generated_at_and_void_one_debit(
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()

    first = _spend(runtime_root, agent_id=AGENT_A, slots=2, spent_before=0)
    second = _spend(runtime_root, agent_id=AGENT_B, slots=1, spent_before=2)

    assert first["ok"] is True
    assert second["ok"] is True
    assert first["generated_at"] != second["generated_at"]
    assert _ledger(runtime_root)["spent_slots"] == 3

    preview = build_quota_slot_void_preview_for_decision(
        {"runtime_root": str(runtime_root)},
        goal_id=GOAL_ID,
        voided_run_generated_at=str(first["generated_at"]),
        before=_decision(AGENT_A, 3),
    )
    assert preview["ok"] is True, preview
    assert preview["slots"] == 2
    assert preview["voided_run_json_path"] == first["json_path"]

    voided = commit_quota_slot_void(
        {"runtime_root": str(runtime_root)},
        goal_id=GOAL_ID,
        voided_run_generated_at=str(first["generated_at"]),
        before=_decision(AGENT_A, 3),
        execute=True,
        source="heartbeat",
        reason_summary="void the first same-second spend",
    )
    assert voided["ok"] is True, voided
    assert voided["slots"] == 2
    assert _ledger(runtime_root)["spent_slots"] == 1


def test_distinct_void_receipts_report_the_rolling_ledger_balance(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    target = _spend(runtime, agent_id=AGENT_A, slots=2, spent_before=0)
    _spend(runtime, agent_id=AGENT_B, slots=1, spent_before=2)
    for effect in ("correction-a", "correction-b"):
        before = _ledger(runtime)["spent_slots"]
        args = dict(
            goal_id=GOAL_ID, voided_run_generated_at=target["generated_at"],
            before=_decision(AGENT_A, before),
        )
        status = {"runtime_root": str(runtime)}
        preview = build_quota_slot_void_preview_for_decision(status, **args)
        result = commit_quota_slot_void(status, execute=True, effect_id=effect, source="heartbeat", **args)
        assert result["ok"] and result["appended"]
        assert preview["after"]["quota"]["spent_slots"] == result["after"]["spent_slots"] == 1
        assert _ledger(runtime)["spent_slots"] == 1


def test_void_fails_closed_when_historical_spends_share_generated_at(
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "runtime"
    runs_dir = runtime_root / "goals" / GOAL_ID / "runs"
    runs_dir.mkdir(parents=True)
    stamp = "2026-08-31T09:00:00+00:00"
    rows = []
    for agent_id, slots, name in (
        (AGENT_A, 2, "spend-a"),
        (AGENT_B, 1, "spend-b"),
    ):
        artifact = runs_dir / f"{name}.json"
        record = {
            "generated_at": stamp,
            "goal_id": GOAL_ID,
            "classification": "quota_slot_spent",
            "agent_id": agent_id,
            "quota_event": {
                "event_type": "quota_slot_spent",
                "source": "heartbeat",
                "slots": slots,
                "agent_id": agent_id,
            },
        }
        artifact.write_text(json.dumps(record) + "\n", encoding="utf-8")
        rows.append(
            {
                "generated_at": stamp,
                "goal_id": GOAL_ID,
                "classification": "quota_slot_spent",
                "agent_id": agent_id,
                "json_path": str(artifact),
                "markdown_path": str(artifact.with_suffix(".md")),
                "quota_event": record["quota_event"],
            }
        )
    (runs_dir / "index.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in rows),
        encoding="utf-8",
    )

    preview = build_quota_slot_void_preview_for_decision(
        {"runtime_root": str(runtime_root)},
        goal_id=GOAL_ID,
        voided_run_generated_at=stamp,
        before=_decision(AGENT_A, 3),
    )
    assert preview["ok"] is False, preview
    assert preview.get("appended") is False
    classifications = [
        json.loads(line)["classification"]
        for line in (runs_dir / "index.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert classifications == ["quota_slot_spent", "quota_slot_spent"]


def _inline_spend_row(agent_id: str, slots: int, stamp: str) -> dict[str, Any]:
    return {
        "generated_at": stamp,
        "goal_id": GOAL_ID,
        "classification": "quota_slot_spent",
        "agent_id": agent_id,
        "quota_event": {
            "event_type": "quota_slot_spent",
            "source": "heartbeat",
            "slots": slots,
            "agent_id": agent_id,
        },
    }


def _write_spend_history(runs: Path, rows: list[dict[str, Any]]) -> None:
    with (runs / "index.jsonl").open("w") as index:
        for i, row in enumerate(rows):
            artifact = runs / f"historical-{i}.json"
            artifact.write_text(json.dumps(row))
            # Only the artifact carries the quantity.
            entry = {k: v for k, v in row.items() if k != "quota_event"}
            index.write(json.dumps({**entry, "json_path": str(artifact)}) + "\n")


@pytest.mark.parametrize(
    ("sibling_slots", "exact", "before", "after"),
    [(0, False, 3, 3), (1, False, 6, 4), (0, True, 3, 3), (1, True, 4, 4)],
)
def test_repeat_void_matches_only_contributing_spends_at_the_same_instant(
    tmp_path: Path, sibling_slots: int, exact: bool, before: int, after: int,
) -> None:
    runs = tmp_path / "goals" / GOAL_ID / "runs"
    runs.mkdir(parents=True)
    at = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=5)
    stamp = at.isoformat()
    sibling = at.astimezone(timezone(timedelta(hours=8))).isoformat()
    prior = stamp if exact else stamp.replace("+00:00", "Z")
    rows = [
        _inline_spend_row(AGENT_A, 2, stamp),
        _inline_spend_row(AGENT_B, 3, (at + timedelta(seconds=1)).isoformat()),
        _inline_spend_row(AGENT_B, sibling_slots, sibling),
        {
            "goal_id": GOAL_ID, "generated_at": (at + timedelta(seconds=2)).isoformat(),
            "classification": "quota_slot_voided",
            "quota_event": {"event_type": "quota_slot_voided", "voided_run_generated_at": prior, "slots": 2},
        },
    ]
    _write_spend_history(runs, rows)

    balance = _ledger(tmp_path)["spent_slots"]
    assert balance == before
    status = {"runtime_root": str(tmp_path)}
    args = dict(goal_id=GOAL_ID, voided_run_generated_at=stamp, before=_decision(AGENT_A, balance))
    preview = build_quota_slot_void_preview_for_decision(status, **args)
    written = commit_quota_slot_void(status, execute=True, effect_id="correction", source="heartbeat", **args)
    assert preview["ok"] and written["ok"] and written["appended"]
    assert (preview["after"]["quota"]["spent_slots"], written["after"]["spent_slots"],
            _ledger(tmp_path)["spent_slots"]) == (after, after, after)


@pytest.mark.parametrize("peer_slots", [0, 1])
def test_void_zero_target_never_offsets_another_spend(tmp_path: Path, peer_slots: int) -> None:
    runs = tmp_path / "goals" / GOAL_ID / "runs"
    runs.mkdir(parents=True)
    at = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=5)
    stamp = at.isoformat()
    peer = at.astimezone(timezone(timedelta(hours=8))).isoformat()
    index = runs / "index.jsonl"
    rows = [
        _inline_spend_row(AGENT_A, 0, stamp),
        _inline_spend_row(AGENT_B, peer_slots, peer),
        _inline_spend_row(AGENT_B, 3, (at + timedelta(seconds=1)).isoformat()),
    ]
    _write_spend_history(runs, rows)
    before = _ledger(tmp_path)["spent_slots"]
    assert before == 3 + peer_slots
    status = {"runtime_root": str(tmp_path)}
    args = dict(goal_id=GOAL_ID, voided_run_generated_at=stamp, before=_decision(AGENT_A, before))
    preview = build_quota_slot_void_preview_for_decision(status, **args)
    command = dict(execute=True, effect_id="zero-target", source="heartbeat", **args)
    written = commit_quota_slot_void(status, **command)
    saved = index.read_bytes()
    replay = commit_quota_slot_void(status, **command)
    assert written["appended"] and replay["idempotent_replay"] and not replay["appended"]
    assert index.read_bytes() == saved
    assert _ledger(tmp_path)["spent_slots"] == before
    assert preview["after"]["quota"]["spent_slots"] == written["after"]["spent_slots"] == before
    assert preview["slots"] == written["quota_event"]["slots"] == replay["slots"] == 0


def test_void_fails_closed_for_pathless_inline_spends_sharing_generated_at(
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "runtime"
    runs_dir = runtime_root / "goals" / GOAL_ID / "runs"
    runs_dir.mkdir(parents=True)
    stamp = "2026-08-31T09:00:00+00:00"
    index_path = runs_dir / "index.jsonl"
    index_path.write_text(
        json.dumps(_inline_spend_row(AGENT_A, 2, stamp))
        + "\n"
        + json.dumps(_inline_spend_row(AGENT_B, 1, stamp))
        + "\n",
        encoding="utf-8",
    )
    before = index_path.read_bytes()

    preview = build_quota_slot_void_preview_for_decision(
        {"runtime_root": str(runtime_root)},
        goal_id=GOAL_ID,
        voided_run_generated_at=stamp,
        before=_decision(AGENT_A, 3),
    )
    executed = commit_quota_slot_void(
        {"runtime_root": str(runtime_root)},
        goal_id=GOAL_ID,
        voided_run_generated_at=stamp,
        before=_decision(AGENT_A, 3),
        execute=True,
        source="heartbeat",
        reason_summary="void pathless inline spends",
    )

    assert preview["ok"] is False, preview
    assert executed["ok"] is False, executed
    assert preview.get("appended") is False
    assert executed.get("appended") is False
    assert index_path.read_bytes() == before


def test_void_still_accepts_one_pathless_inline_spend(tmp_path: Path) -> None:
    runtime_root = tmp_path / "runtime"
    runs_dir = runtime_root / "goals" / GOAL_ID / "runs"
    runs_dir.mkdir(parents=True)
    stamp = "2026-08-31T09:00:00+00:00"
    (runs_dir / "index.jsonl").write_text(
        json.dumps(_inline_spend_row(AGENT_A, 2, stamp)) + "\n",
        encoding="utf-8",
    )

    preview = build_quota_slot_void_preview_for_decision(
        {"runtime_root": str(runtime_root)},
        goal_id=GOAL_ID,
        voided_run_generated_at=stamp,
        before=_decision(AGENT_A, 2),
    )
    assert preview["ok"] is True, preview
    assert preview["slots"] == 2


def _path_inline_spend_row(
    agent_id: str,
    slots: int,
    stamp: str,
    json_path: str,
) -> dict[str, Any]:
    row = _inline_spend_row(agent_id, slots, stamp)
    row["json_path"] = json_path
    return row


def test_void_fails_closed_when_shared_path_inline_spends_conflict(
    tmp_path: Path,
) -> None:
    stamp = "2026-08-31T09:00:00+00:00"
    orders = (
        ((AGENT_A, 2), (AGENT_B, 1)),
        ((AGENT_B, 1), (AGENT_A, 2)),
    )
    for index, order in enumerate(orders):
        runtime_root = tmp_path / f"conflict-{index}"
        runs_dir = runtime_root / "goals" / GOAL_ID / "runs"
        runs_dir.mkdir(parents=True)
        artifact = runs_dir / "shared-spend.json"
        artifact.write_text(
            json.dumps(
                {
                    "generated_at": stamp,
                    "goal_id": GOAL_ID,
                    "classification": "quota_slot_spent",
                    "agent_id": AGENT_A,
                    "quota_event": _inline_spend_row(AGENT_A, 2, stamp)["quota_event"],
                }
            )
            + "\n",
            encoding="utf-8",
        )
        index_path = runs_dir / "index.jsonl"
        index_path.write_text(
            "".join(
                json.dumps(
                    _path_inline_spend_row(agent_id, slots, stamp, str(artifact))
                )
                + "\n"
                for agent_id, slots in order
            ),
            encoding="utf-8",
        )
        before = index_path.read_bytes()

        preview = build_quota_slot_void_preview_for_decision(
            {"runtime_root": str(runtime_root)},
            goal_id=GOAL_ID,
            voided_run_generated_at=stamp,
            before=_decision(AGENT_A, 3),
        )
        executed = commit_quota_slot_void(
            {"runtime_root": str(runtime_root)},
            goal_id=GOAL_ID,
            voided_run_generated_at=stamp,
            before=_decision(AGENT_A, 3),
            execute=True,
            source="heartbeat",
            reason_summary="void shared-path conflicting inline spends",
        )

        assert preview["ok"] is False, preview
        assert executed["ok"] is False, executed
        assert preview.get("appended") is False
        assert executed.get("appended") is False
        assert index_path.read_bytes() == before


def test_void_still_accepts_identical_shared_path_inline_duplicates(
    tmp_path: Path,
) -> None:
    stamp = "2026-08-31T09:00:00+00:00"
    for index, reverse in enumerate((False, True)):
        runtime_root = tmp_path / f"duplicate-{index}"
        runs_dir = runtime_root / "goals" / GOAL_ID / "runs"
        runs_dir.mkdir(parents=True)
        artifact = runs_dir / "shared-spend.json"
        row = _path_inline_spend_row(AGENT_A, 2, stamp, str(artifact))
        artifact.write_text(
            json.dumps(
                {
                    "generated_at": stamp,
                    "goal_id": GOAL_ID,
                    "classification": "quota_slot_spent",
                    "agent_id": AGENT_A,
                    "quota_event": row["quota_event"],
                }
            )
            + "\n",
            encoding="utf-8",
        )
        rows = [row, row]
        if reverse:
            rows.reverse()
        (runs_dir / "index.jsonl").write_text(
            "".join(json.dumps(item) + "\n" for item in rows),
            encoding="utf-8",
        )

        preview = build_quota_slot_void_preview_for_decision(
            {"runtime_root": str(runtime_root)},
            goal_id=GOAL_ID,
            voided_run_generated_at=stamp,
            before=_decision(AGENT_A, 2),
        )
        assert preview["ok"] is True, preview
        assert preview["slots"] == 2
