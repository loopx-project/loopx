"""Unified Turn execution config loader and H2 research-mode Turn hooks.

All configuration normalization, H2 self-calibrating checkpoint-ratchet math,
and counterfactual fork context bounding stay owned by TypeScript
(`turn_driver/turn_execution_config.ts` and `capabilities/checkpoint_ratchet.ts`).
This adapter provides:
1. Single-authority config resolution across CLI flags and Goal policy
   (`resolve_turn_execution_config_for_goal`).
2. Durable File + SQLite research-mode fork state (`turn_prefetch_state.sqlite`
   table `research_mode_state` + `goals/<goal_id>/research-mode/<sha>.json`).
3. Pre-plan automatic clean-session switching (`iteration_context="fresh"`) when
   an H2 counterfactual fork is staged (`prepare_planned_iteration_context_for_research_mode`).
4. Bounded Turn context injection (`research_mode_turn_registration`) and
   idempotent post-settlement H2 checkpoint-ratchet execution
   (`research_mode_settlement_registration`).
"""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from typing import Any

from ...control_plane.capability_hooks import TurnContextHookRegistration
from ...control_plane.effect_runtime import EffectRuntimeRejected, effect_runtime_result
from ...control_plane.turn_driver.post_settlement import PostSettlementHookRegistration
from ...control_plane.turn_driver.quiet_turn_store import init_turn_prefetch_sqlite_db
from ...file_lock import exclusive_file_lock
from ...control_plane.projects.registry_codec import ProjectRegistryProtocolError, load_registry
from ...paths import validate_goal_id_path_segment
from .checkpoint_ratchet import run_goal_checkpoint_ratchet

RESEARCH_MODE_CAPABILITY_ID = "explore-research-mode"
RESEARCH_MODE_HOOK_ID = "explore.research_mode"
RESEARCH_MODE_STATE_SCHEMA = "loopx_research_mode_turn_state_v0"
RESEARCH_MODE_MAX_CONTEXT_BYTES = 16384
_MAX_SETTLED_TURN_CACHE = 64


def _as_dict(value: object) -> dict[str, Any]:
    return {str(k): v for k, v in value.items()} if isinstance(value, Mapping) else {}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _stable_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _read_goal_policy(registry_path: Path | None, goal_id: str | None) -> dict[str, Any] | None:
    if registry_path is None or not goal_id or not registry_path.is_file():
        return None
    try:
        registry = load_registry(registry_path)
    except (ProjectRegistryProtocolError, OSError, TypeError, ValueError):
        return None
    goal = next(
        (g for g in registry.get("goals", []) if isinstance(g, Mapping) and g.get("id") == goal_id),
        None,
    )
    policy = _as_dict(_as_dict(goal).get("policy"))
    return policy or None


def resolve_turn_execution_config_for_goal(
    *,
    cli_fold_mode: str | None = None,
    cli_semantic_unit_fold: Mapping[str, Any] | None = None,
    cli_research_mode: bool | None = None,
    cli_research_mode_json: Mapping[str, Any] | None = None,
    registry_path: Path | None = None,
    goal_id: str | None = None,
    goal_policy: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve unified Turn fold + H2 research-mode config via TS single authority."""
    effective_policy = (
        _as_dict(goal_policy)
        if isinstance(goal_policy, Mapping)
        else _read_goal_policy(registry_path, goal_id)
    )
    has_policy_config = bool(
        effective_policy
        and any(
            key in effective_policy
            for key in ("turn_execution", "fold_mode", "semantic_unit_fold", "research_mode")
        )
    )
    if (
        cli_fold_mode is None
        and cli_semantic_unit_fold is None
        and cli_research_mode is None
        and cli_research_mode_json is None
        and not has_policy_config
    ):
        return {
            "schema_version": "loopx_turn_execution_config_v0",
            "active": False,
            "fold_mode": "off",
            "fold_source": "default",
            "semantic_unit_fold": None,
            "research_mode_enabled": False,
            "research_mode_source": "default",
            "research_mode": None,
            "projection": {
                "schema_version": "loopx_turn_execution_config_v0",
                "active": False,
                "fold": {
                    "enabled": False,
                    "mode": "off",
                    "source": "default",
                    "high_watermark_ratio": None,
                    "high_watermark_tokens": None,
                },
                "research_mode": {
                    "enabled": False,
                    "source": "default",
                    "node_id": None,
                    "settle_trigger": None,
                    "has_profiles_path": False,
                    "has_inline_authoritative": False,
                    "has_eval_cmd": False,
                    "eval_cmd_argc": 0,
                    "eval_timeout_seconds": None,
                    "fork_on_verification_failure": None,
                    "fork_on_incumbent_regression": None,
                },
            },
        }
    params: dict[str, Any] = {}
    if cli_fold_mode is not None:
        params["cli_fold_mode"] = cli_fold_mode
    if cli_semantic_unit_fold is not None:
        params["cli_semantic_unit_fold"] = dict(cli_semantic_unit_fold)
    if cli_research_mode is not None:
        params["cli_research_mode"] = bool(cli_research_mode)
    if cli_research_mode_json is not None:
        params["cli_research_mode_json"] = dict(cli_research_mode_json)
    if effective_policy:
        params["goal_policy"] = effective_policy
    try:
        result = effect_runtime_result("turn_driver.execution_config.resolve", params)
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from exc
    return _as_dict(result)


def _scope_key(goal_id: str, agent_id: str, node_id: str) -> str:
    return f"research_mode:{goal_id}:{agent_id}:{node_id}"


def _state_paths(runtime_root: Path, goal_id: str, scope_key: str) -> tuple[Path, Path, Path]:
    safe_goal = validate_goal_id_path_segment(goal_id)
    goal_root = runtime_root / "goals" / safe_goal
    rm_dir = goal_root / "research-mode"
    file_path = rm_dir / f"{_sha256_text(scope_key)}.json"
    sqlite_path = goal_root / "turn_prefetch_state.sqlite"
    return rm_dir, file_path, sqlite_path


def _init_sqlite_table(conn: sqlite3.Connection) -> None:
    init_turn_prefetch_sqlite_db(conn)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS research_mode_state (
            scope_key TEXT PRIMARY KEY,
            state_sha256 TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )


def _read_sqlite_state(sqlite_path: Path, scope_key: str) -> tuple[dict[str, Any] | None, str | None, bool]:
    if not sqlite_path.is_file():
        return None, None, False
    try:
        with closing(sqlite3.connect(str(sqlite_path), timeout=5.0)) as conn:
            _init_sqlite_table(conn)
            row = conn.execute(
                "SELECT payload_json, state_sha256 FROM research_mode_state WHERE scope_key = ?",
                (scope_key,),
            ).fetchone()
            if row is None:
                return None, None, False
            payload = json.loads(row[0])
            if not isinstance(payload, dict):
                return None, None, True
            stored_sha = str(row[1])
            if _sha256_text(_stable_json(payload)) != stored_sha:
                return None, None, True
            return payload, stored_sha, False
    except (OSError, sqlite3.Error, ValueError, TypeError):
        return None, None, True


def _write_sqlite_state(sqlite_path: Path, scope_key: str, state: Mapping[str, Any], state_sha: str) -> None:
    sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(sqlite_path), timeout=5.0)) as conn:
        _init_sqlite_table(conn)
        conn.execute(
            """
            INSERT INTO research_mode_state (scope_key, state_sha256, payload_json, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(scope_key) DO UPDATE SET
                state_sha256 = excluded.state_sha256,
                payload_json = excluded.payload_json,
                updated_at = excluded.updated_at
            """,
            (scope_key, state_sha, _stable_json(dict(state)), _now_iso()),
        )
        conn.commit()


def _empty_state(scope_key: str, goal_id: str, agent_id: str, node_id: str) -> dict[str, Any]:
    return {
        "schema_version": RESEARCH_MODE_STATE_SCHEMA,
        "scope_key": scope_key,
        "goal_id": goal_id,
        "agent_id": agent_id,
        "node_id": node_id,
        "pending_fork": None,
        "settled_turns": {},
    }


def read_research_mode_state(
    runtime_root: Path,
    *,
    goal_id: str,
    agent_id: str,
    node_id: str,
) -> dict[str, Any]:
    """Read durable File + SQLite research-mode state, failing closed on divergence."""
    scope_key = _scope_key(goal_id, agent_id, node_id)
    _rm_dir, file_path, sqlite_path = _state_paths(runtime_root, goal_id, scope_key)

    file_state: dict[str, Any] | None = None
    file_sha: str | None = None
    file_corrupt = False
    if file_path.is_file():
        try:
            loaded = json.loads(file_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                file_state = loaded
                file_sha = _sha256_text(_stable_json(loaded))
            else:
                file_corrupt = True
        except (OSError, ValueError, TypeError):
            file_corrupt = True

    sqlite_state, sqlite_sha, sqlite_corrupt = _read_sqlite_state(sqlite_path, scope_key)
    if file_corrupt or sqlite_corrupt:
        return {
            **_empty_state(scope_key, goal_id, agent_id, node_id),
            "state_conflict": True,
        }
    if file_state is not None and sqlite_state is not None and file_sha != sqlite_sha:
        return {
            **_empty_state(scope_key, goal_id, agent_id, node_id),
            "state_conflict": True,
        }
    chosen = file_state if file_state is not None else sqlite_state
    if chosen is None:
        return _empty_state(scope_key, goal_id, agent_id, node_id)
    return dict(chosen)


def _pending_state_path(file_path: Path) -> Path:
    return file_path.with_name(f"{file_path.name}.pending.json")


def _write_json_file_atomic(target_path: Path, serialized: str) -> None:
    tmp_path = target_path.with_name(f".{target_path.name}.tmp.{os.getpid()}")
    tmp_path.write_text(serialized + "\n", encoding="utf-8")
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, target_path)


def _reconcile_pending_research_mode_state(
    runtime_root: Path,
    *,
    goal_id: str,
    scope_key: str,
) -> None:
    """Finish a previously staged two-phase state commit after a transient write fault."""
    _rm_dir, file_path, sqlite_path = _state_paths(runtime_root, goal_id, scope_key)
    pending_path = _pending_state_path(file_path)
    if not pending_path.is_file():
        return
    try:
        loaded = json.loads(pending_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return
    if not isinstance(loaded, dict):
        return
    clean_state = {k: v for k, v in loaded.items() if k != "state_conflict"}
    serialized = _stable_json(clean_state)
    state_sha = _sha256_text(serialized)
    _write_sqlite_state(sqlite_path, scope_key, clean_state, state_sha)
    _write_json_file_atomic(file_path, serialized)
    try:
        pending_path.unlink()
    except FileNotFoundError:
        pass


def _save_research_mode_state(
    runtime_root: Path,
    *,
    goal_id: str,
    scope_key: str,
    state: Mapping[str, Any],
) -> None:
    rm_dir, file_path, sqlite_path = _state_paths(runtime_root, goal_id, scope_key)
    rm_dir.mkdir(parents=True, exist_ok=True)
    clean_state = {k: v for k, v in state.items() if k != "state_conflict"}
    serialized = _stable_json(clean_state)
    state_sha = _sha256_text(serialized)
    pending_path = _pending_state_path(file_path)
    _write_json_file_atomic(pending_path, serialized)
    _write_sqlite_state(sqlite_path, scope_key, clean_state, state_sha)
    _write_json_file_atomic(file_path, serialized)
    try:
        pending_path.unlink()
    except FileNotFoundError:
        pass


def prepare_planned_iteration_context_for_research_mode(
    *,
    runtime_root: Path,
    goal_id: str,
    agent_id: str,
    requested_iteration_context: str,
    research_mode_config: Mapping[str, Any] | None,
    resume_requested: bool = False,
    resume_turn_key: str | None = None,
) -> tuple[str, dict[str, Any] | None]:
    """Read-only check: switch `resume` -> `fresh` when an H2 counterfactual fork is staged."""
    if (
        not isinstance(research_mode_config, Mapping)
        or research_mode_config.get("enabled") is not True
        or resume_requested
        or bool(resume_turn_key)
        or requested_iteration_context != "resume"
    ):
        return requested_iteration_context, None
    node_id = str(research_mode_config.get("node_id") or "node:checkpoint_ratchet")
    state = read_research_mode_state(
        runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        node_id=node_id,
    )
    if state.get("state_conflict") is True:
        return requested_iteration_context, None
    pending = _as_dict(state.get("pending_fork"))
    if not pending or pending.get("status") != "staged_for_next_turn":
        return requested_iteration_context, None
    return "fresh", pending


def research_mode_turn_registration(
    payload: Mapping[str, Any],
    *,
    runtime_root: Path,
    goal_id: str,
    agent_id: str,
    research_mode_config: Mapping[str, Any] | None,
) -> TurnContextHookRegistration:
    """Build TurnContextHookRegistration projecting bounded H2 fork brief & dead-end ledger."""
    enabled = isinstance(research_mode_config, Mapping) and research_mode_config.get("enabled") is True
    node_id = (
        str(research_mode_config.get("node_id") or "node:checkpoint_ratchet")
        if isinstance(research_mode_config, Mapping)
        else "node:checkpoint_ratchet"
    )

    def produce() -> Mapping[str, Any]:
        if not enabled:
            return {"readback": {}, "context_fields": {}, "instructions": [], "result_fields": {}}
        state = read_research_mode_state(
            runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
            node_id=node_id,
        )
        if state.get("state_conflict") is True:
            return {
                "readback": {
                    "research_mode_state": {
                        "enabled": True,
                        "node_id": node_id,
                        "state_conflict": True,
                        "fork_delivered": False,
                    }
                },
                "context_fields": {},
                "instructions": [],
                "result_fields": {},
            }
        pending = _as_dict(state.get("pending_fork"))
        projected = _as_dict(
            effect_runtime_result(
                "turn_driver.research_mode.project_context",
                {"pending_fork": pending if pending else None},
            )
        )
        slot = _as_dict(projected.get("slot")) if projected.get("active") is True else None
        readback = {
            "research_mode_state": {
                "enabled": True,
                "node_id": node_id,
                "fork_delivered": slot is not None,
                "checkpoint_id": slot.get("checkpoint_id") if slot else None,
                "ratchet_trigger": slot.get("ratchet_trigger") if slot else None,
                "workspace_restored": bool(slot.get("workspace_restored")) if slot else False,
                "dead_end_count": int(slot.get("dead_end_count") or 0) if slot else 0,
            }
        }
        if slot is None:
            return {
                "readback": readback,
                "context_fields": {},
                "instructions": [],
                "result_fields": {},
            }
        return {
            "readback": readback,
            "context_fields": {"research_mode_counterfactual_fork": slot},
            "instructions": [
                "A clean-session H2 counterfactual fork is active (`research_mode_counterfactual_fork`): "
                "follow its `prompt_markdown` mandate, build from the restored incumbent checkpoint, and "
                "never repeat any mechanism recorded in `dead_end_ledger`."
            ],
            "result_fields": {},
        }

    return TurnContextHookRegistration(
        hook_id=RESEARCH_MODE_HOOK_ID,
        capability_id=RESEARCH_MODE_CAPABILITY_ID,
        readback_slots=("research_mode_state",) if enabled else (),
        producer=produce,
        max_result_bytes=RESEARCH_MODE_MAX_CONTEXT_BYTES,
    )


def _load_research_profiles(
    research_mode_config: Mapping[str, Any],
    *,
    workspace_dir: Path,
) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any]]:
    file_extras: dict[str, Any] = {}
    auth = _as_dict(research_mode_config.get("authoritative")) or None
    proxy = _as_dict(research_mode_config.get("proxy")) or None
    raw_profiles_path = research_mode_config.get("profiles_path")
    if isinstance(raw_profiles_path, str) and raw_profiles_path.strip():
        candidate = Path(raw_profiles_path).expanduser()
        if not candidate.is_absolute():
            candidate = (workspace_dir / candidate).resolve()
        else:
            candidate = candidate.resolve()
        loaded = json.loads(candidate.read_text(encoding="utf-8"))
        if not isinstance(loaded, Mapping):
            raise ValueError("research_mode profiles_path must decode to a JSON object")
        file_extras = dict(loaded)
        if auth is None and isinstance(loaded.get("authoritative"), Mapping):
            auth = dict(loaded["authoritative"])
        if proxy is None and isinstance(loaded.get("proxy"), Mapping):
            proxy = dict(loaded["proxy"])
    if auth is None:
        raise ValueError("research_mode requires an authoritative metric profile")
    return auth, proxy, file_extras


def _extract_result_token_cost(result: Mapping[str, Any]) -> float | None:
    usage = _as_dict(result.get("usage"))
    for key in ("total_tokens", "totalTokens", "total"):
        val = usage.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
            return float(val)
    parts = [
        usage.get(k)
        for k in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
    ]
    numeric = [float(v) for v in parts if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0]
    return sum(numeric) if numeric else None


def _estimate_open_todos_remaining(
    plan: Mapping[str, Any],
    *,
    settled_todo_id: str,
    completed: bool,
) -> int:
    work_contract = _as_dict(plan.get("work_contract"))
    agent_summary = _as_dict(work_contract.get("agent_todo_summary"))
    raw_open = agent_summary.get("open_count")
    if isinstance(raw_open, int) and not isinstance(raw_open, bool):
        return max(0, raw_open - (1 if completed and settled_todo_id else 0))
    return 0


def _sanitize_token(raw: str) -> str:
    cleaned = "".join(ch if (ch.isalnum() or ch in "._:-") else "_" for ch in raw.strip())
    return (cleaned[:48] or "unit")


def _checkpoint_id_for_turn(*, todo_id: str | None, turn_key: str) -> str:
    """Derive a collision-resistant, Git-ref-safe checkpoint ID from full turn_key.

    Preserves all 64 hex digits (256 bits) of the turn digest within
    checkpoint_ratchet's 80-char Git ref segment cap (`_sanitize_ref_segment`)
    so distinct turns on the same Todo never alias in the ledger or overwrite
    each other's pinned Git ref, while replaying the same Turn yields the exact
    same checkpoint ID.
    """
    normalized_turn = turn_key.strip()
    raw_todo = (todo_id or "turn").strip()
    if (
        normalized_turn.startswith("sha256:")
        and len(normalized_turn) == 71
        and all(ch in "0123456789abcdefABCDEF" for ch in normalized_turn[7:])
    ):
        digest = normalized_turn[7:].lower()
    else:
        digest = _sha256_text(f"{raw_todo}\x00{normalized_turn}")
    ascii_todo = (
        "".join(
            ch if (ch.isascii() and (ch.isalnum() or ch in "_-")) else "_"
            for ch in raw_todo
        ).strip("_-")[:12]
        or "turn"
    )
    return f"cp-{ascii_todo}-{digest}"


def research_mode_settlement_registration(
    payload: Mapping[str, Any],
    *,
    runtime_root: Path,
    goal_id: str,
    agent_id: str,
    project: Path | None,
    research_mode_config: Mapping[str, Any] | None,
) -> PostSettlementHookRegistration | None:
    """Build PostSettlementHookRegistration running H2 checkpoint-ratchet after settlement."""
    if not isinstance(research_mode_config, Mapping) or research_mode_config.get("enabled") is not True:
        return None
    cfg = dict(research_mode_config)
    node_id = str(cfg.get("node_id") or "node:checkpoint_ratchet")
    settle_trigger = str(cfg.get("settle_trigger") or "validated_completion")
    eligible_kinds = (
        {"validated_completion", "validated_progress"}
        if settle_trigger == "validated_progress_or_completion"
        else {"validated_completion"}
    )

    def callback(
        plan: Mapping[str, Any],
        result: Mapping[str, Any],
        evidence: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        writeback = _as_dict(evidence.get("writeback"))
        quota_spend = _as_dict(evidence.get("quota_spend"))
        result_kind = str(result.get("result_kind") or "")
        if writeback.get("ok") is not True or quota_spend.get("ok") is not True:
            return {
                "status": "skipped",
                "reason": "turn_not_cleanly_settled",
                "external_writes_performed": False,
            }
        if result_kind not in eligible_kinds:
            return {
                "status": "skipped",
                "reason": "result_kind_not_eligible",
                "result_kind": result_kind,
                "settle_trigger": settle_trigger,
                "external_writes_performed": False,
            }

        tx = _as_dict(plan.get("transaction"))
        turn_key = str(tx.get("turn_key") or tx.get("turn_instance_id") or "")
        if not turn_key:
            return {
                "status": "skipped",
                "reason": "missing_turn_key",
                "external_writes_performed": False,
            }
        route = _as_dict(plan.get("route"))
        selected = _as_dict(route.get("selected_todo"))
        todo_id = str(selected.get("todo_id") or "")
        workspace_dir = (
            project
            if project is not None
            else Path(str(_as_dict(plan.get("session")).get("cwd") or ".")).expanduser()
        ).resolve()

        scope_key = _scope_key(goal_id, agent_id, node_id)
        _rm_dir, file_path, _sqlite_path = _state_paths(runtime_root, goal_id, scope_key)

        with exclusive_file_lock(file_path, operation="research_mode_settle"):
            _reconcile_pending_research_mode_state(
                runtime_root,
                goal_id=goal_id,
                scope_key=scope_key,
            )
            state = read_research_mode_state(
                runtime_root,
                goal_id=goal_id,
                agent_id=agent_id,
                node_id=node_id,
            )
            if state.get("state_conflict") is True:
                return {
                    "status": "state_conflict",
                    "fail_open": True,
                    "workspace_restored": False,
                    "staged_clean_session_fork": False,
                    "external_writes_performed": False,
                }

            settled_turns = _as_dict(state.get("settled_turns"))
            cached = settled_turns.get(turn_key)
            if isinstance(cached, Mapping):
                return {
                    **dict(cached),
                    "replayed": True,
                    "external_writes_performed": False,
                }

            # Mark any previously delivered counterfactual fork as consumed by this settled Turn.
            existing_pending = _as_dict(state.get("pending_fork"))
            if (
                existing_pending
                and existing_pending.get("status") == "staged_for_next_turn"
                and existing_pending.get("source_turn_key") != turn_key
            ):
                state["last_consumed_fork"] = {
                    "checkpoint_id": existing_pending.get("checkpoint_id"),
                    "source_turn_key": existing_pending.get("source_turn_key"),
                    "consumed_by_turn_key": turn_key,
                    "consumed_at": _now_iso(),
                }
                state["pending_fork"] = None

            auth_profile, proxy_profile, file_extras = _load_research_profiles(
                cfg, workspace_dir=workspace_dir
            )
            effective_node_id = str(
                cfg.get("node_id") or file_extras.get("node_id") or "node:checkpoint_ratchet"
            )
            checkpoint_id = _checkpoint_id_for_turn(todo_id=todo_id, turn_key=turn_key)
            eval_cmd = cfg.get("eval_cmd")
            eval_cmd_list = [str(x) for x in eval_cmd] if isinstance(eval_cmd, list) and eval_cmd else None
            open_remaining = _estimate_open_todos_remaining(
                plan,
                settled_todo_id=todo_id,
                completed=(result_kind == "validated_completion"),
            )
            theoretical_bound = cfg.get("theoretical_bound")
            if theoretical_bound is None and file_extras.get("theoretical_bound") is not None:
                theoretical_bound = file_extras.get("theoretical_bound")
            calibration_repeats = cfg.get("calibration_repeats")
            if calibration_repeats is None and isinstance(file_extras.get("calibration_repeats"), list):
                calibration_repeats = file_extras.get("calibration_repeats")

            report = run_goal_checkpoint_ratchet(
                runtime_root=runtime_root,
                workspace_dir=workspace_dir,
                goal_id=goal_id,
                node_id=effective_node_id,
                authoritative=auth_profile,
                proxy=proxy_profile,
                checkpoint_id=checkpoint_id,
                candidate_ref=checkpoint_id,
                todo_id=todo_id or None,
                verification_passed=None if eval_cmd_list is not None else True,
                token_cost=_extract_result_token_cost(result),
                summary=str(result.get("summary") or "")[:240] or None,
                eval_cmd=eval_cmd_list,
                eval_timeout_seconds=float(cfg.get("eval_timeout_seconds") or 60.0),
                open_todos_remaining=open_remaining,
                min_stall_steps=cfg.get("min_stall_steps"),
                theoretical_bound=float(theoretical_bound) if theoretical_bound is not None else None,
                calibration_repeats=(
                    [float(x) for x in calibration_repeats]
                    if isinstance(calibration_repeats, list)
                    else None
                ),
                fork_on_verification_failure=cfg.get("fork_on_verification_failure"),
                fork_on_incumbent_regression=cfg.get("fork_on_incumbent_regression"),
                execute=True,
            )

            decision = _as_dict(report.get("decision"))
            if report.get("ok") is not True:
                conflict_receipt: dict[str, Any] = {
                    "status": "workspace_restore_conflict",
                    "ok": False,
                    "fail_open": True,
                    "node_id": effective_node_id,
                    "checkpoint_id": checkpoint_id,
                    "captured_tree_oid": report.get("captured_tree_oid"),
                    "workspace_restored": False,
                    "restored_tree_oid": None,
                    "should_fork_session": False,
                    "staged_clean_session_fork": False,
                    "restore_conflict": _as_dict(report.get("restore_conflict")),
                    "ratchet_trigger": decision.get("ratchet_trigger"),
                    "ratchet_disposition": decision.get("ratchet_disposition"),
                    "replayed": False,
                    "external_writes_performed": False,
                }
                settled_turns[turn_key] = conflict_receipt
                state["settled_turns"] = dict(list(settled_turns.items())[-_MAX_SETTLED_TURN_CACHE:])
                _save_research_mode_state(runtime_root, goal_id=goal_id, scope_key=scope_key, state=state)
                return conflict_receipt

            should_fork = decision.get("should_fork_session") is True
            fork_brief = _as_dict(decision.get("counterfactual_fork_brief")) or None
            dead_end_ledger = _as_dict(decision.get("dead_end_ledger"))
            dead_end_entries = list(dead_end_ledger.get("entries") or [])
            staged_fork = False
            if should_fork and fork_brief is not None:
                state["pending_fork"] = {
                    "status": "staged_for_next_turn",
                    "staged_at": _now_iso(),
                    "source_turn_key": turn_key,
                    "todo_id": todo_id or None,
                    "node_id": effective_node_id,
                    "checkpoint_id": checkpoint_id,
                    "ratchet_trigger": decision.get("ratchet_trigger"),
                    "ratchet_disposition": decision.get("ratchet_disposition"),
                    "workspace_restored": report.get("workspace_restored") is True,
                    "restored_tree_oid": report.get("restored_tree_oid"),
                    "counterfactual_fork_brief": fork_brief,
                    "dead_end_ledger_entries": dead_end_entries[-12:],
                }
                staged_fork = True

            inc_cp = _as_dict(decision.get("incumbent_checkpoint"))
            receipt: dict[str, Any] = {
                "status": "evaluated",
                "ok": True,
                "node_id": effective_node_id,
                "checkpoint_id": checkpoint_id,
                "todo_id": todo_id or None,
                "captured_tree_oid": report.get("captured_tree_oid"),
                "incumbent_ref_pinned": report.get("incumbent_ref_pinned") is True,
                "ratchet_trigger": decision.get("ratchet_trigger"),
                "ratchet_disposition": decision.get("ratchet_disposition"),
                "workspace_restored": report.get("workspace_restored") is True,
                "restored_tree_oid": report.get("restored_tree_oid"),
                "should_fork_session": should_fork,
                "staged_clean_session_fork": staged_fork,
                "dead_end_count": len(dead_end_entries),
                "incumbent_checkpoint_id": inc_cp.get("checkpoint_id"),
                "incumbent_authoritative_value": inc_cp.get("authoritative_value"),
                "replayed": False,
                "external_writes_performed": bool(
                    report.get("workspace_restored") is True
                    or report.get("incumbent_ref_pinned") is True
                    or staged_fork
                ),
            }
            settled_turns[turn_key] = receipt
            state["settled_turns"] = dict(list(settled_turns.items())[-_MAX_SETTLED_TURN_CACHE:])
            _save_research_mode_state(runtime_root, goal_id=goal_id, scope_key=scope_key, state=state)
            return receipt

    return PostSettlementHookRegistration(
        hook_id=RESEARCH_MODE_HOOK_ID,
        capability_id=RESEARCH_MODE_CAPABILITY_ID,
        callback=callback,
    )
