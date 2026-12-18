"""Local owner readback of completed, explicitly templated steward starts.

The panel reads historical receipts. It never replays a validator, resumes a
session or writes an acceptance decision. Missing measurements stay unknown.
"""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
from typing import Any
import os

from .codex_goal import parse_native_goal_command
from ..codex_app_thread_activity import indexed_active_codex_rollout
from ..control_plane.collaboration.delegation_results import operation_brief
from ..control_plane.collaboration.inbox import _read_file
from ..control_plane.quota.codex_session_usage import read_captured_codex_session_usage
from ..control_plane.turn_driver.codex_sessions import load_codex_cli_session
from ..control_plane.turn_driver.decision_capture import open_regular_capture
from ..control_plane.turn_driver.journal_store import load_turn_journal, turn_journal_path

_LIMIT = 12
_UNAVAILABLE = (OSError, ValueError, TypeError, AttributeError, KeyError, RuntimeError, RecursionError)


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _time(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def _single_task_capture(capture, start, end, expected_turn):
    """Fence every cumulative sample in file order, including equal timestamps."""
    native = None
    closed = False
    previous = start
    for line in capture.splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        payload = event.get("payload") or {}
        if event.get("type") == "turn_context":
            if payload.get("turn_id", native) != native:
                return False
            continue
        if event.get("type") != "event_msg":
            continue
        kind = payload.get("type")
        if kind == "turn_aborted":
            return False
        if kind == "token_count":
            info = payload.get("info")
            if not isinstance(info, dict) or not isinstance(info.get("total_token_usage"), dict):
                continue  # Rate-limit notifications carry no cumulative observation.
            if info.get("turn_id", native) != native:
                return False
        elif kind not in {"task_started", "task_complete", "task_completed"}:
            continue

        if closed:
            return False
        if kind == "task_started":
            if native is not None:
                return False
            native = payload.get("turn_id")
            if not isinstance(native, str) or not native.strip() or (expected_turn and native != expected_turn):
                return False
        elif kind in {"task_complete", "task_completed"}:
            if payload.get("turn_id") != native:
                return False
            closed = True

        if native is None or any(record.get("turn_id", native) != native for record in (event, payload)):
            return False
        stamp = datetime.fromisoformat(event["timestamp"].replace("Z", "+00:00"))
        if stamp.tzinfo is None or not previous <= stamp.timestamp() <= end:
            return False
        previous = stamp.timestamp()
    return closed


def _usage(home, thread, start, end, *, expected_turn=None):
    """An absolute counter is attributable only for a single, fenced native task."""
    if not home or not thread or not isinstance(thread, str):
        return None
    try:
        path = indexed_active_codex_rollout(Path(home), thread)
        if not path or path.is_symlink() or path.stat().st_size > 8_000_000:
            return None
        with os.fdopen(open_regular_capture(path), "rb") as stream:
            capture = stream.read(8_000_001)
        if len(capture) > 8_000_000 or not _single_task_capture(capture, start, end, expected_turn):
            return None
        row = read_captured_codex_session_usage(path, capture, expected_session_id=thread)
        if not row or row.get("cache_tokens") is None:
            return None
        total = row["input_tokens"] + row["output_tokens"]
        return {"total": total, "uncached": total - row["cache_tokens"]}
    except _UNAVAILABLE:
        return None


def _coverage(artifacts):
    """Optional, domain-neutral checklist from one hash-bound accepted report."""
    reports = []
    for item in artifacts:
        text = item.get("text")
        if not isinstance(text, str) or not item["ref"].endswith(".json"):
            continue
        if hashlib.sha256(text.encode()).hexdigest() != item["sha256"]:
            return None
        try:
            report = json.loads(text)
        except ValueError:
            continue
        if isinstance(report, dict) and "evaluation" in report:
            reports.append(report["evaluation"])
    if len(reports) != 1 or not isinstance(reports[0], dict):
        return None
    suite, checks = reports[0].get("suite"), reports[0].get("checks")
    if (not isinstance(suite, str) or not suite.strip() or len(suite) > 160
            or not isinstance(checks, dict) or not 1 <= len(checks) <= 256
            or any(not k.strip() or len(k) > 160 or type(v) is not bool for k, v in checks.items())):
        return None
    return {"basis": _digest([suite, sorted(checks)]), "covered": sum(checks.values()), "possible": len(checks)}


def _member(service, event, chat, turn, lesson, start, end):
    op = event["operation_id"]
    row = _read_file(service.path(op))
    ident = row["identity"]
    if (row["conversation"] != {"session_id": chat["session_id"], "turn_id": turn["turn_id"]}
            or ident["operation_id"] != op):
        raise ValueError("unrelated delivery")
    binding = service._bound(row)
    agent = binding["agent_id"]
    if agent != event["agent_id"] or binding["todo_id"] != event["todo_id"]:
        raise ValueError("member changed")
    accepted = event["status"] == "accepted" and row["status"] == "accepted"
    data = {"agent": agent, "accepted": accepted, "forwarded": None, "usage": None, "coverage": None}
    if lesson:
        try:
            data["forwarded"] = lesson in operation_brief(service, row)["context"]
        except _UNAVAILABLE:
            pass
    if not accepted or not row.get("turn_key"):
        return data
    key = row["turn_key"]
    journal = load_turn_journal(turn_journal_path(service.root, goal_id=service.goal_id, turn_key=key))
    lineage = {"goal_id": service.goal_id, "agent_id": agent, "todo_id": binding["todo_id"]}
    if (not journal or journal.get("turn_key") != key or journal.get("status") != "committed"
            or journal["receipt"]["lineage"] != lineage
            or journal["plan"]["transaction"]["turn_instance_id"] != row.get("turn_instance_id")
            or journal["plan"]["delegation_operation_locator"]["operation_id"] != op):
        return data
    data["coverage"] = _coverage(row.get("artifacts", []))
    if journal.get("host_attempt_count") == 1 and journal["plan"]["session"].get("action") == "start_new":
        doc = load_codex_cli_session(service.root, lineage=lineage)
        if doc and doc.get("operation_transport") == "app-server-operation-tools-v0":
            data["usage"] = _usage(chat.get("codex_home"), doc["session_id"], max(start, row["created_at"]), end)
    return data


def _run(mode, session, turn, squad):
    req = turn["loopx_request"]
    settings = req["settings"]
    service, directory, _, _ = mode._execution(session, settings)
    lessons = {m["agent_id"]: m["lesson"] for m in squad["members"]}
    if {b["agent_id"] for b in directory["bindings"]} != set(lessons):
        raise ValueError("roster changed")
    start, end = _time(turn["started_at"]), _time(turn["completed_at"])
    if end < start:
        raise ValueError("invalid interval")
    operations = {}
    native = {}
    lead_settings = set()
    for event in mode.store.events_after(session["session_id"], turn["turn_id"], None):
        data = event["payload"]
        if event["kind"] == "collaboration.execution":
            operations[data["operation_id"]] = data
        elif event["kind"] == "turn.started":
            model, effort = data.get("lead_model_id"), data.get("lead_reasoning_effort")
            known = all(isinstance(v, str) and v.strip() for v in (model, effort))
            lead_settings.add((model, effort) if known else None)
        elif event["kind"] == "native_goal.status":
            native = data
    if (native.get("status") != "complete" or len(operations) > 32
            or any(e["agent_id"] not in lessons for e in operations.values())):
        raise ValueError("incomplete run")
    members = []
    for m in squad["members"]:
        agent = m["agent_id"]
        rows = [e for e in operations.values() if e["agent_id"] == agent]
        info = {"agent": agent, "accepted": False, "usage": None, "coverage": None, "forwarded": None}
        if len(rows) == 1:
            info = _member(service, rows[0], session, turn, lessons[agent], start, end)
        info["role"] = m["role"]
        info["lesson"] = _digest(lessons[agent]) if lessons[agent] else None
        info["operations"] = len(rows)
        members.append(info)
    usage = None
    if turn.get("upstream_turn_id"):
        usage = _usage(session.get("codex_home"), session.get("upstream_thread_id"), start, end,
                       expected_turn=turn["upstream_turn_id"])
    command = parse_native_goal_command(turn["message"])
    if not command or command.operation != "start" or not command.objective:
        raise ValueError("missing squad objective")
    # Native goals may span several turns. Legacy, incomplete and mixed
    # observations are useful history but cannot support a comparison.
    lead = next(iter(lead_settings)) if len(lead_settings) == 1 else None
    roster = sorted((m["agent_id"], m["role"]) for m in squad["members"])
    return {
        "task": _digest(command.objective),
        "id": _digest([session["session_id"],turn["turn_id"]]),
        "goal": session["goal_id"], "started": turn["started_at"], "seconds": round(end - start, 2),
        "version": squad["id"], "lead": usage, "budget_used": native.get("tokensUsed"),
        "basis": _digest([turn["message"], settings["agent_id"], *lead, roster]) if lead else None,
        "members": members,
    }


def performance(mode, current):
    """Only a local owner explicitly opening this named squad requests history."""
    name = (current.get("loopx_mode") or {}).get("squad_name")
    if not isinstance(name, str) or not name:
        raise ValueError("no squad selected for this session")
    from .codex_goal import validate_goal_chat

    candidates = []
    skipped = 0
    for metadata, session in mode.store.iter_session_metadata(agent_id="codex"):
        directory = metadata.parent
        try:
            if (session.get("loopx_mode") or {}).get("squad_name") != name or session.get("status") == "closed":
                continue
            validate_goal_chat(session, [])
            sid = session["session_id"]
            if directory.name != sid:
                continue
            for file in (directory / "turns").glob("*.json"):
                turn = mode.store.load_turn(sid, file.stem) or {}
                request = turn.get("loopx_request") or {}
                squad = request.get("squad") or {}
                if (turn.get("loopx_execution") and request.get("operation") == "start"
                        and squad.get("name") == name and turn.get("status") == "completed"
                        and turn.get("turn_id") == file.stem and turn.get("session_id") == sid):
                    candidates.append((session, turn, squad))
                    if len(candidates) > _LIMIT + 1:
                        candidates.sort(key=lambda r: str(r[1].get("started_at") or ""), reverse=True)
                        del candidates[_LIMIT + 1:]
        except _UNAVAILABLE:
            skipped += 1
    runs = []
    for session, turn, squad in sorted(candidates, key=lambda row: str(row[1].get("started_at") or ""), reverse=True)[:_LIMIT]:
        try:
            runs.append(_run(mode, session, turn, squad))
        except _UNAVAILABLE:
            skipped += 1
    return {"ok": True, "session_id": current["session_id"], "name": name,
            "runs": runs, "skipped": skipped, "truncated": len(candidates) > _LIMIT}
