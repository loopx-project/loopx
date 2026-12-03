"""Runtime Turn & post-settlement hooks for Agent-proposed context strategy selection.

Unifies three layers without extra LLM calls:
1. Agent Proposal (`context_strategy_proposal_json` piggybacked on continuation/settlement Turn)
2. Host Execution (`HostCapabilities` physical carrier routing across codex-cli / hooks / dsh / generic-cli)
3. Core Verified Adoption (`quota/context_strategy_decision.ts` deterministic safety & token break-even gates)
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from typing import Any

from ...control_plane.capability_hooks import TurnContextHookRegistration
from ...control_plane.projects.registry_codec import ProjectRegistryProtocolError, load_registry
from ...control_plane.quota.turn_envelope import (
    adjudicate_context_strategy_adoption,
    parse_context_strategy_proposal,
    resolve_host_context_strategy_execution,
)
from ...control_plane.runtime.document_io import atomic_write_private_json
from ...paths import validate_goal_id_path_segment
from ...control_plane.runtime.local_state_write_correctness import stable_write_digest
from ...control_plane.turn_driver.codex_sessions import (
    _read_codex_cli_session_document,
    _session_path,
    restore_codex_cli_session_if_current,
)
from ...control_plane.turn_driver.driver import selected_turn_todo
from ...control_plane.turn_driver.epoch_prefetch import (
    DEFAULT_TOKENIZER_ENCODING,
    count_verifiable_tokens,
    run_bounded_prefetch_subprocess,
)
from ...control_plane.turn_driver.post_settlement import PostSettlementHookRegistration
from ...control_plane.turn_driver.quiet_turn_store import init_turn_prefetch_sqlite_db
from ...file_lock import exclusive_file_lock
from ...hosts.capabilities import DEFAULT_HOST_CAPABILITIES_REGISTRY, builtin_native_session_file

CONTEXT_STRATEGY_MODES = ("off", "auto")
CONTEXT_STRATEGY_CAPABILITY_ID = "context-strategy"
CONTEXT_STRATEGY_STATE_SCHEMA = "loopx_context_strategy_state_v0"
CONTEXT_STRATEGY_CONTRACT_SCHEMA = "loopx_context_strategy_contract_v0"
CONTEXT_STRATEGY_MAX_RESULT_BYTES = 48 * 1024
HOST_CONTEXT_STRATEGY_PROPOSAL_JSON_MAX_CHARS = 2_400
_DEFAULT_PREFETCH_TIMEOUT_MS = 5_000
_DEFAULT_PREFETCH_MAX_OUTPUT_BYTES = 16_384
_MAX_ROLLOUT_INSPECT_BYTES = 8 * 1024 * 1024


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _stable_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _as_dict(value: Any) -> dict[str, Any]:
    return {str(k): v for k, v in value.items()} if isinstance(value, Mapping) else {}


def _ensure_builtin_host_descriptors_loaded(host_id: str) -> None:
    normalized = host_id.strip()
    if normalized.startswith("codex"):
        from ...hosts import codex_capabilities as _codex_caps  # noqa: F401
    elif normalized == "dsh":
        try:
            from ...hosts import dsh_capabilities as _dsh_caps  # noqa: F401
        except ImportError:
            pass


def resolve_host_supported_capabilities(
    host_id: str,
    *,
    override: object = None,
    host_options: Mapping[str, Any] | None = None,
) -> tuple[str, ...]:
    """Return physical HostCapabilities flags registered for ``host_id``."""
    normalized = (host_id or "").strip() or "generic-cli"
    _ensure_builtin_host_descriptors_loaded(normalized)
    descriptor = DEFAULT_HOST_CAPABILITIES_REGISTRY.get(normalized)
    if isinstance(override, (list, tuple)):
        flags = tuple(str(flag).strip() for flag in override if str(flag).strip())
        if host_options is None or "epoch_reset" not in flags:
            return flags
    elif descriptor is not None:
        flags = tuple(descriptor.supported_capabilities)
    else:
        return ("epoch_reset",) if normalized == "generic-cli" else ()
    if descriptor is None or descriptor.epoch_reset_probe is None:
        return flags
    if descriptor.epoch_reset_probe(host_options or {}):
        return flags if "epoch_reset" in flags else (*flags, "epoch_reset")
    return tuple(flag for flag in flags if flag != "epoch_reset")


def resolve_context_strategy_config(
    *,
    host_id: str | None = None,
    host_options: Mapping[str, Any] | None = None,
    cli_mode: str | None = None,
    cli_json: Mapping[str, Any] | None = None,
    registry_path: Path | None = None,
    goal_id: str | None = None,
    decision: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve effective context-strategy mode, honoring explicit ``off`` overrides."""
    if cli_mode is not None and cli_mode not in CONTEXT_STRATEGY_MODES:
        raise ValueError(f"context_strategy_mode must be one of {CONTEXT_STRATEGY_MODES}")

    def auto(settings: Mapping[str, Any]) -> dict[str, Any]:
        config = {**settings, "mode": "auto", "enabled": True}
        if host_id is not None:
            flags = resolve_host_supported_capabilities(
                host_id, override=settings.get("supported_capabilities_override"), host_options=host_options,
            )
            config["supported_capabilities_override"] = list(flags)
        return config

    cfg_json = _as_dict(cli_json)
    if cfg_json:
        json_mode = cfg_json.get("mode")
        if json_mode is not None and json_mode not in CONTEXT_STRATEGY_MODES:
            raise ValueError(f"context_strategy.mode must be one of {CONTEXT_STRATEGY_MODES}")
        if cli_mode == "off" or json_mode == "off" or cfg_json.get("enabled") is False:
            return {"mode": "off", "enabled": False}
        if cli_mode == "auto" or json_mode == "auto" or cfg_json.get("enabled") is True:
            return auto(cfg_json)

    if cli_mode == "off":
        return {"mode": "off", "enabled": False}
    if cli_mode == "auto":
        return auto({})

    # Check Goal policy in registry when CLI flags are omitted.
    if registry_path is not None and goal_id and registry_path.is_file():
        try:
            registry = load_registry(registry_path)
            goal = next(
                (g for g in registry.get("goals", []) if isinstance(g, Mapping) and g.get("id") == goal_id),
                None,
            )
            policy = _as_dict(_as_dict(goal).get("policy"))
            goal_cs = _as_dict(policy.get("context_strategy"))
            if goal_cs.get("mode") == "off" or goal_cs.get("enabled") is False:
                return {"mode": "off", "enabled": False}
            if goal_cs.get("mode") == "auto" or goal_cs.get("enabled") is True:
                return auto(goal_cs)
        except ProjectRegistryProtocolError:
            return {"mode": "off", "enabled": False}
        except (OSError, TypeError, ValueError):
            # Preserve the decision fallback when optional Goal policy cannot be read.
            pass

    if isinstance(decision, Mapping):
        dec_cs = _as_dict(decision.get("context_strategy"))
        if dec_cs.get("mode") == "auto":
            return auto(dec_cs)

    return {"mode": "off", "enabled": False}


def _scope_key(goal_id: str, agent_id: str, session_scope: str, todo_id: str) -> str:
    scope = f"context_strategy:{goal_id}:{agent_id}:{session_scope}"
    return f"{scope}:{todo_id}" if session_scope == "todo" else scope


def _planned_todo_id(plan: Mapping[str, Any]) -> str:
    route = _as_dict(plan.get("route"))
    selection = _as_dict(route.get("selected_todo"))
    legacy_envelope = plan.get("turn_envelope")
    if "selected_todo" not in route and isinstance(legacy_envelope, Mapping):
        selection = selected_turn_todo(legacy_envelope)
    return str(selection.get("todo_id") or "")


def _state_paths(runtime_root: Path, goal_id: str, scope_key: str) -> tuple[Path, Path, Path]:
    safe_goal = validate_goal_id_path_segment(goal_id)
    goal_root = runtime_root / "goals" / safe_goal
    cs_dir = goal_root / "context-strategy"
    file_path = cs_dir / f"{_sha256_text(scope_key)}.json"
    sqlite_path = goal_root / "turn_prefetch_state.sqlite"
    return cs_dir, file_path, sqlite_path


def _init_cs_sqlite_table(conn: sqlite3.Connection) -> None:
    init_turn_prefetch_sqlite_db(conn)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS context_strategy_state (
            scope_key TEXT PRIMARY KEY,
            state_sha256 TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )


def _read_sqlite_state(sqlite_path: Path, scope_key: str) -> dict[str, Any] | None:
    if not sqlite_path.is_file():
        return None
    try:
        uri = f"{sqlite_path.resolve().as_uri()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=5.0)) as conn:
            row = conn.execute(
                "SELECT payload_json FROM context_strategy_state WHERE scope_key = ?",
                (scope_key,),
            ).fetchone()
            if not row or not isinstance(row[0], str):
                return None
            parsed = json.loads(row[0])
            return parsed if isinstance(parsed, dict) else None
    except (OSError, sqlite3.Error, ValueError):
        return None


def _write_sqlite_state(sqlite_path: Path, scope_key: str, state: Mapping[str, Any]) -> None:
    sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    encoded = _stable_json(state)
    digest = _sha256_text(encoded)
    with closing(sqlite3.connect(str(sqlite_path), timeout=5.0)) as conn:
        _init_cs_sqlite_table(conn)
        conn.execute(
            """
            INSERT INTO context_strategy_state (scope_key, state_sha256, payload_json, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(scope_key) DO UPDATE SET
                state_sha256 = excluded.state_sha256,
                payload_json = excluded.payload_json,
                updated_at = excluded.updated_at
            """,
            (scope_key, digest, encoded, _now_iso()),
        )
        conn.commit()
    try:
        os.chmod(sqlite_path, 0o600)
    except OSError:
        pass


def read_context_strategy_state(
    runtime_root: Path,
    *,
    goal_id: str,
    agent_id: str,
    session_scope: str = "agent",
    todo_id: str = "",
) -> dict[str, Any]:
    """Read context-strategy state for the admitted native session binding."""
    scope_key = _scope_key(goal_id, agent_id, session_scope, todo_id)
    _cs_dir, file_path, sqlite_path = _state_paths(runtime_root, goal_id, scope_key)
    file_state: dict[str, Any] | None = None
    if file_path.is_file():
        try:
            loaded = json.loads(file_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and loaded.get("schema_version") == CONTEXT_STRATEGY_STATE_SCHEMA:
                file_state = loaded
        except (OSError, ValueError):
            file_state = None
    sql_state = _read_sqlite_state(sqlite_path, scope_key)
    if file_state is not None and sql_state is not None:
        if _stable_json(file_state) != _stable_json(sql_state):
            # Fail closed on split-brain conflict by retaining KeepRaw without pending reset.
            return {
                "schema_version": CONTEXT_STRATEGY_STATE_SCHEMA,
                "scope_key": scope_key,
                "active_epoch": f"epoch:{goal_id}:0",
                "epoch_index": 0,
                "pending_handoff": None,
                "state_conflict": True,
                "history": [],
            }
        return file_state
    chosen = file_state or sql_state
    if chosen is not None:
        return chosen
    return {
        "schema_version": CONTEXT_STRATEGY_STATE_SCHEMA,
        "scope_key": scope_key,
        "active_epoch": f"epoch:{goal_id}:0",
        "epoch_index": 0,
        "pending_handoff": None,
        "history": [],
    }


def _save_context_strategy_state(
    runtime_root: Path,
    *,
    goal_id: str,
    scope_key: str,
    state: Mapping[str, Any],
) -> None:
    _cs_dir, file_path, sqlite_path = _state_paths(runtime_root, goal_id, scope_key)
    payload = {**dict(state), "schema_version": CONTEXT_STRATEGY_STATE_SCHEMA, "scope_key": scope_key}
    atomic_write_private_json(file_path, payload)
    _write_sqlite_state(sqlite_path, scope_key, payload)


def _find_codex_rollout_metrics(session_id: str | None) -> dict[str, Any] | None:
    """Inspect native Codex rollout JSONL for actual UTF-8 size, tokens, and cache counters."""
    if not session_id:
        return None
    codex_home = Path(os.environ.get("CODEX_HOME", "~/.codex")).expanduser()
    sessions_dir = codex_home / "sessions"
    if not sessions_dir.is_dir():
        return None
    matches = sorted(sessions_dir.rglob(f"*{session_id}*.jsonl"))
    if not matches:
        return None
    rollout_path = matches[-1]
    try:
        if rollout_path.stat().st_size > _MAX_ROLLOUT_INSPECT_BYTES:
            return None
        raw_bytes = rollout_path.read_bytes()
    except OSError:
        return None
    text = raw_bytes.decode("utf-8", errors="replace")
    counted = count_verifiable_tokens(text, encoding_name=DEFAULT_TOKENIZER_ENCODING)
    input_tokens_total = 0
    cached_tokens_total = 0
    saw_usage = False
    for line in text.splitlines():
        if "token_count" not in line and "usage" not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        payload = _as_dict(row.get("payload"))
        info = _as_dict(payload.get("info"))
        last_usage = _as_dict(info.get("last_token_usage") or payload.get("usage") or row.get("usage"))
        if isinstance(last_usage.get("input_tokens"), int):
            input_tokens_total += int(last_usage["input_tokens"])
            cached_tokens_total += int(last_usage.get("cached_input_tokens") or 0)
            saw_usage = True
    return {
        "rollout_path": str(rollout_path),
        "rollout_sha256": hashlib.sha256(raw_bytes).hexdigest(),
        "rollout_bytes": len(raw_bytes),
        "rollout_tokens": counted[0] if counted is not None else None,
        "provider_input_tokens": input_tokens_total if saw_usage else None,
        "provider_cached_input_tokens": cached_tokens_total if saw_usage else None,
    }


def _session_lineage_for_backup(
    *,
    goal_id: str,
    agent_id: str,
    todo_id: str,
) -> dict[str, str]:
    return {"goal_id": goal_id, "agent_id": agent_id, "todo_id": todo_id}


def _verify_source_file_digest(ref: Mapping[str, Any] | None) -> bool:
    """Verify a staged `{path, sha256}` file reference exists and matches its exact digest."""
    if not isinstance(ref, Mapping):
        return False
    raw_path = ref.get("path")
    expected_sha = ref.get("sha256")
    if (
        not isinstance(raw_path, str)
        or not raw_path
        or not isinstance(expected_sha, str)
        or len(expected_sha) != 64
    ):
        return False
    path = Path(raw_path)
    try:
        if not path.is_file():
            return False
        if path.stat().st_size > _MAX_ROLLOUT_INSPECT_BYTES:
            return False
        raw_bytes = path.read_bytes()
    except OSError:
        return False
    return hashlib.sha256(raw_bytes).hexdigest() == expected_sha


def verify_staged_handoff_provenance(
    pending: Mapping[str, Any] | None,
    *,
    runtime_root: Path,
    goal_id: str,
    agent_id: str,
    todo_id: str = "",
    session_scope: str = "agent",
    host_id: str = "codex-cli",
    check_live_native_binding: bool = True,
) -> tuple[bool, str | None]:
    """Revalidate staged handoff scope, source digest, and native session/rollout provenance."""
    if not isinstance(pending, Mapping) or not pending:
        return False, "missing_pending_handoff"
    operator = pending.get("adopted_operator")
    status = pending.get("status")
    if (operator, status) not in {
        ("EpochReset", "staged_for_next_turn"),
        ("FoldToReceipt", "adopted_span_fold"),
    }:
        return False, "unsupported_pending_status"

    expected_scope = _scope_key(goal_id, agent_id, session_scope, todo_id)
    prov = _as_dict(pending.get("staged_provenance"))
    if session_scope == "todo" and (not todo_id or prov.get("todo_id") != todo_id):
        return False, "todo_id_mismatch"
    if prov.get("scope_key") not in (None, expected_scope):
        return False, "scope_key_mismatch"
    if prov.get("goal_id") not in (None, goal_id):
        return False, "goal_id_mismatch"
    if prov.get("agent_id") not in (None, agent_id):
        return False, "agent_id_mismatch"
    if prov.get("session_scope") not in (None, session_scope):
        return False, "session_scope_mismatch"
    if prov.get("host_id") not in (None, host_id):
        return False, "host_id_mismatch"

    epoch_prefix = f"epoch:{goal_id}:"
    active_epoch = str(pending.get("active_epoch") or "")
    prior_epoch = str(pending.get("prior_epoch") or "")
    if not active_epoch.startswith(epoch_prefix) or (
        prior_epoch and not prior_epoch.startswith(epoch_prefix)
    ):
        return False, "epoch_goal_mismatch"

    source_ref = _as_dict(pending.get("source_ref")) or _as_dict(prov.get("source_ref"))
    if not _verify_source_file_digest(source_ref):
        return False, "source_ref_digest_mismatch"

    rollout_ref = _as_dict(prov.get("native_rollout_ref")) or None
    if rollout_ref is not None and not _verify_source_file_digest(rollout_ref):
        return False, "native_rollout_digest_mismatch"

    if check_live_native_binding and host_id in {"codex-cli", "dsh"} and (
        session_scope != "todo" or bool(todo_id)
    ):
        try:
            current_doc = _read_codex_cli_session_document(
                runtime_root,
                lineage=_session_lineage_for_backup(
                    goal_id=goal_id, agent_id=agent_id, todo_id=todo_id,
                ),
                session_scope=session_scope,
                session_file=builtin_native_session_file(host_id),
            )
        except Exception:  # noqa: BLE001
            return False, "native_session_read_failed"
        if isinstance(current_doc, Mapping) and current_doc.get("malformed"):
            return False, "native_session_malformed"
        current_session_id = (
            current_doc.get("session_id")
            if isinstance(current_doc, Mapping) and isinstance(current_doc.get("session_id"), str)
            else None
        )
        if "had_native_session" in prov:
            if current_session_id != prov.get("native_session_id"):
                return False, "native_session_binding_changed"
        if host_id == "codex-cli" and current_session_id is not None:
            live_rollout = _find_codex_rollout_metrics(current_session_id)
            if prov.get("native_rollout_present") is False and live_rollout is not None:
                return False, "unexpected_native_rollout_appeared"
            if prov.get("native_rollout_present") is True:
                if (
                    live_rollout is None
                    or rollout_ref is None
                    or live_rollout.get("rollout_sha256") != rollout_ref.get("sha256")
                    or live_rollout.get("rollout_path") != rollout_ref.get("path")
                ):
                    return False, "native_rollout_changed"
            elif (
                live_rollout is not None
                and source_ref.get("path") == live_rollout.get("rollout_path")
                and source_ref.get("sha256") != live_rollout.get("rollout_sha256")
            ):
                return False, "native_rollout_changed"

    return True, None


def prepare_planned_iteration_context_for_strategy(
    *,
    runtime_root: Path,
    goal_id: str,
    agent_id: str,
    todo_id: str = "",
    host: str,
    requested_iteration_context: str,
    session_scope: str,
    strategy_config: Mapping[str, Any],
    resume_requested: bool = False,
    resume_turn_key: str | None = None,
    persist_backup: bool = True,
    candidate_turn_key: str | None = None,
) -> tuple[str, dict[str, Any] | None]:
    """Adjust `iteration_context` before Turn planning when a verified EpochReset is staged.

    Snapshots the existing host session document before switching to ``fresh`` when
    ``persist_backup`` is True so an unsettled candidate Turn can conditionally restore
    the prior conversation, while keeping preview-only planning free of disk/lock writes.
    """
    if (
        strategy_config.get("mode") != "auto"
        or resume_requested
        or bool(resume_turn_key)
        or requested_iteration_context != "resume"
    ):
        return requested_iteration_context, None

    if "epoch_reset" not in resolve_host_supported_capabilities(
        host, override=strategy_config.get("supported_capabilities_override"),
    ):
        return requested_iteration_context, None

    if not persist_backup:
        state = read_context_strategy_state(
            runtime_root, goal_id=goal_id, agent_id=agent_id, session_scope=session_scope, todo_id=todo_id,
        )
        if state.get("state_conflict") is True:
            return requested_iteration_context, None
        pending = _as_dict(state.get("pending_handoff"))
        if (
            not pending
            or pending.get("adopted_operator") != "EpochReset"
            or pending.get("status") != "staged_for_next_turn"
        ):
            return requested_iteration_context, None
        valid, _reason = verify_staged_handoff_provenance(
            pending,
            runtime_root=runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
            todo_id=todo_id,
            session_scope=session_scope,
            host_id=host,
        )
        if not valid:
            return requested_iteration_context, None
        return "fresh", pending

    scope_key = _scope_key(goal_id, agent_id, session_scope, todo_id)
    _cs_dir, file_path, _sqlite_path = _state_paths(runtime_root, goal_id, scope_key)
    with exclusive_file_lock(file_path, operation="context_strategy_prepare"):
        state = read_context_strategy_state(
            runtime_root, goal_id=goal_id, agent_id=agent_id, session_scope=session_scope, todo_id=todo_id,
        )
        if state.get("state_conflict") is True:
            return requested_iteration_context, None
        pending = _as_dict(state.get("pending_handoff"))
        if (
            not pending
            or pending.get("adopted_operator") != "EpochReset"
            or pending.get("status") != "staged_for_next_turn"
        ):
            return requested_iteration_context, None

        valid, reason = verify_staged_handoff_provenance(
            pending,
            runtime_root=runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
            todo_id=todo_id,
            session_scope=session_scope,
            host_id=host,
        )
        if not valid:
            state.pop("rolled_back_session_binding", None)
            state["last_invalidated_epoch_reset"] = {
                **pending,
                "status": "discarded_stale_source",
                "discard_reason": reason,
                "discarded_at": _now_iso(),
            }
            state["pending_handoff"] = None
            state.pop("prior_session_binding_backup", None)
            _save_context_strategy_state(
                runtime_root, goal_id=goal_id, scope_key=scope_key, state=state,
            )
            return requested_iteration_context, None

        # Snapshot existing native session binding under the native session lock before
        # launching a fresh candidate (#9717 safety + conditional CAS rollback).
        if host in {"codex-cli", "dsh"}:
            try:
                lineage = _session_lineage_for_backup(
                    goal_id=goal_id, agent_id=agent_id, todo_id=todo_id,
                )
                ordinary_dsh = host == "dsh"
                session_file = builtin_native_session_file(host)
                sess_file = _session_path(
                    runtime_root, lineage, session_scope, session_file=session_file,
                )
                with exclusive_file_lock(sess_file):
                    existing_doc = _read_codex_cli_session_document(
                        runtime_root,
                        lineage=lineage,
                        session_scope=session_scope,
                        session_file=session_file,
                    )
                    prior_absent = existing_doc is None and not sess_file.is_symlink()
                state.pop("rolled_back_session_binding", None)
                if (isinstance(existing_doc, dict) and not existing_doc.get("malformed")) or (
                    prior_absent and candidate_turn_key
                    and _as_dict(pending.get("staged_provenance")).get("had_native_session") is False
                ):
                    state["prior_session_binding_backup"] = {
                        "session_file_path": str(sess_file),
                        "host": host,
                        "ordinary_dsh": ordinary_dsh,
                        "session_scope": session_scope,
                        "lineage": dict(lineage),
                        "document": existing_doc,
                        "candidate_turn_key": candidate_turn_key,
                        "candidate_document": None,
                    }
                else:
                    state.pop("prior_session_binding_backup", None)
                _save_context_strategy_state(
                    runtime_root, goal_id=goal_id, scope_key=scope_key, state=state,
                )
            except Exception:  # noqa: BLE001 - non-fatal if no prior session exists
                pass

        return "fresh", pending


def _backup_matches_candidate(backup: Mapping[str, Any], turn_key: str | None) -> bool:
    recorded_key = backup.get("candidate_turn_key")
    if isinstance(backup.get("document"), Mapping):
        # Older backups of an existing session may lack a Turn key.
        return recorded_key is None or turn_key is None or recorded_key == turn_key
    return ("document" in backup and backup["document"] is None
            and bool(turn_key) and turn_key == recorded_key)


def record_candidate_session_binding_for_epoch_reset(
    *,
    runtime_root: Path,
    goal_id: str,
    agent_id: str,
    session_scope: str,
    candidate_document: Mapping[str, Any],
    candidate_turn_key: str | None = None,
) -> bool:
    """Bind the newly created candidate native session document to the active backup."""
    todo_id = str(candidate_document.get("todo_id") or "")
    scope_key = _scope_key(goal_id, agent_id, session_scope, todo_id)
    _cs_dir, file_path, _sqlite_path = _state_paths(runtime_root, goal_id, scope_key)
    with exclusive_file_lock(file_path, operation="context_strategy_record_candidate"):
        state = read_context_strategy_state(
            runtime_root, goal_id=goal_id, agent_id=agent_id, session_scope=session_scope, todo_id=todo_id,
        )
        backup = _as_dict(state.get("prior_session_binding_backup"))
        if not _backup_matches_candidate(backup, candidate_turn_key):
            return False
        backup["candidate_document"] = dict(candidate_document)
        if candidate_turn_key is not None:
            backup["candidate_turn_key"] = candidate_turn_key
        state["prior_session_binding_backup"] = backup
        _save_context_strategy_state(
            runtime_root, goal_id=goal_id, scope_key=scope_key, state=state,
        )
        return True


def restore_session_binding_on_unsettled_epoch_reset(
    *,
    runtime_root: Path,
    goal_id: str,
    agent_id: str,
    session_scope: str,
    strategy_config: Mapping[str, Any],
    turn_result: Mapping[str, Any],
    todo_id: str = "",
    candidate_turn_key: str | None = None,
) -> bool:
    """Conditionally restore the backed-up native session iff current binding is still this candidate."""
    if strategy_config.get("mode") != "auto":
        return False
    if turn_result.get("ok") is True and turn_result.get("status") in {
        "committed",
        "scheduler_action_required",
    }:
        return False

    scope_key = _scope_key(goal_id, agent_id, session_scope, todo_id)
    _cs_dir, file_path, _sqlite_path = _state_paths(runtime_root, goal_id, scope_key)
    with exclusive_file_lock(file_path, operation="context_strategy_restore"):
        state = read_context_strategy_state(
            runtime_root, goal_id=goal_id, agent_id=agent_id, session_scope=session_scope, todo_id=todo_id,
        )
        backup = _as_dict(state.get("prior_session_binding_backup"))
        if not _backup_matches_candidate(backup, candidate_turn_key):
            return False
        doc = backup["document"]
        expected_candidate = backup.get("candidate_document")
        if not isinstance(expected_candidate, Mapping):
            return False
        original = _as_dict(doc)
        host = str(backup.get("host") or original.get("host") or "codex-cli")
        b_scope = str(backup.get("session_scope") or original.get("session_scope") or session_scope)
        lineage = _as_dict(backup.get("lineage")) or {
            key: str(original.get(key) or "") for key in ("goal_id", "agent_id", "todo_id")
        }
        session_file = builtin_native_session_file(host)
        reentry = None
        if candidate_turn_key and backup.get("candidate_turn_key") == candidate_turn_key:
            reentry = {"turn_key": candidate_turn_key, "host": host, "prior": doc,
                       "candidate": dict(expected_candidate)}
        rollback_started = reentry is not None and state.get("rolled_back_session_binding") == reentry
        if reentry is not None and not rollback_started:
            # The binding and strategy state have distinct durable owners. Record how to
            # reattach the journal result before rolling back its native binding.
            state["rolled_back_session_binding"] = reentry
            _save_context_strategy_state(runtime_root, goal_id=goal_id, scope_key=scope_key, state=state)
        restored_ok = restore_codex_cli_session_if_current(
            runtime_root, lineage=lineage, session_scope=b_scope, host=host, session_file=session_file,
            restored_document=doc, expected_current_document=expected_candidate,
        )
        if not restored_ok and rollback_started:
            path = _session_path(runtime_root, lineage, b_scope, session_file=session_file)
            with exclusive_file_lock(path):
                restored_ok = not path.is_symlink() and _read_codex_cli_session_document(
                    runtime_root, lineage=lineage, session_scope=b_scope, session_file=session_file,
                ) == doc
        if restored_ok:
            state.pop("prior_session_binding_backup", None)
            _save_context_strategy_state(
                runtime_root, goal_id=goal_id, scope_key=scope_key, state=state,
            )
            return True

        state.pop("rolled_back_session_binding", None)
        # A newer valid binding superseded `expected_candidate` under the native session lock;
        # preserve the newer binding and retire the stale backup + pending handoff.
        state.pop("prior_session_binding_backup", None)
        pending = _as_dict(state.get("pending_handoff"))
        if pending.get("status") == "staged_for_next_turn":
            state["last_invalidated_epoch_reset"] = {
                **pending,
                "status": "superseded_by_newer_session_binding",
                "discarded_at": _now_iso(),
            }
            state["pending_handoff"] = None
        _save_context_strategy_state(
            runtime_root, goal_id=goal_id, scope_key=scope_key, state=state,
        )
        return False


def _restore_revalidated_candidate(
    runtime_root: Path, rolled_back: Mapping[str, Any], *, turn_key: str, host: str,
    session_scope: str, lineage: dict[str, str],
) -> bool:
    """Reattach a journal's accepted candidate only while the rollback still owns the binding."""
    candidate = rolled_back.get("candidate")
    prior = rolled_back.get("prior")
    if (not turn_key or rolled_back.get("turn_key") != turn_key or rolled_back.get("host") != host
            or not isinstance(candidate, Mapping) or "prior" not in rolled_back
            or (prior is not None and not isinstance(prior, Mapping))):
        return False
    session_file = builtin_native_session_file(host)
    if restore_codex_cli_session_if_current(
        runtime_root, lineage=lineage, session_scope=session_scope, host=host, session_file=session_file,
        restored_document=candidate, expected_current_document=prior,
    ):
        return True
    # A previous settlement attempt may have installed the candidate before its receipt was saved.
    return _read_codex_cli_session_document(
        runtime_root, lineage=lineage, session_scope=session_scope, session_file=session_file,
    ) == candidate


def _public_safe_handoff_view(handoff: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(handoff, Mapping) or not handoff:
        return None
    source_ref = _as_dict(handoff.get("source_ref"))
    return {
        "schema_version": handoff.get("schema_version"),
        "adopted_operator": handoff.get("adopted_operator"),
        "prior_epoch": handoff.get("prior_epoch"),
        "active_epoch": handoff.get("active_epoch"),
        "settled_result_kind": handoff.get("settled_result_kind"),
        "summary": handoff.get("summary"),
        "source_sha256": source_ref.get("sha256"),
        "preserved_failure_facts": list(handoff.get("preserved_failure_facts") or ()),
        "preserved_open_obligations": list(handoff.get("preserved_open_obligations") or ()),
        "prefetched_output": handoff.get("prefetched_output") or "",
        "handoff_sha256": handoff.get("handoff_sha256"),
    }


def _context_strategy_instruction() -> str:
    return (
        "Autonomous context-strategy selection is enabled on this continuation/settlement Turn "
        "(zero extra model calls). Leave context_strategy_proposal_json empty (\"\") to keep the "
        "current live prefix (KeepRaw, preserving KV-cache reuse) when active hypotheses, unverified "
        "failures, or raw counterexample traces are still needed next. Otherwise emit compact JSON "
        '{"schema_version":"turn_context_strategy_proposal_v0",'
        '"proposed_operator":"KeepRaw|FoldToReceipt|EpochReset",'
        '"boundary_kind":"active_hypothesis|todo_settled|replan_checkpoint|exploration_exhausted",'
        '"rationale":"...","retain_raw_dependency":"",'
        '"failure_facts":["..."],"open_obligations":["..."],"next_command":["git","status"]} '
        "(next_command optional, strictly read-only, no local absolute paths in text fields). "
        "LoopX Core verifies HostCapabilities, obligation retention, and tokenized cold-prefix "
        "break-even before adopting FoldToReceipt or EpochReset, falling back to KeepRaw otherwise."
    )


def context_strategy_turn_registration(
    payload: Mapping[str, Any],
    *,
    runtime_root: Path,
    goal_id: str,
    agent_id: str,
    strategy_config: Mapping[str, Any],
) -> TurnContextHookRegistration:
    """Build TurnContextHookRegistration for autonomous context-strategy selection."""
    enabled = strategy_config.get("mode") == "auto"
    session = _as_dict(payload.get("session"))
    context_policy = _as_dict(session.get("context_policy"))
    session_scope = str(context_policy.get("binding_scope") or "todo")
    host_info = _as_dict(payload.get("host"))
    host_id = str(host_info.get("kind") or strategy_config.get("host") or "codex-cli")

    def produce() -> Mapping[str, Any]:
        if not enabled:
            return {
                "readback": {},
                "context_fields": {},
                "instructions": [],
                "result_fields": {},
            }
        supported_caps = resolve_host_supported_capabilities(
            host_id, override=strategy_config.get("supported_capabilities_override"),
        )
        todo_id = _planned_todo_id(payload)
        planned_mode = context_policy.get("mode")
        planned_tx = _as_dict(payload.get("transaction"))
        planned_turn_key = str(planned_tx.get("turn_key") or "") or None

        pending: dict[str, Any] | None = None
        if strategy_config.get("finalize_auto_epoch_reset") is True:
            final_ctx, verified_pending = prepare_planned_iteration_context_for_strategy(
                runtime_root=runtime_root,
                goal_id=goal_id,
                agent_id=agent_id,
                todo_id=todo_id,
                host=host_id,
                requested_iteration_context="resume",
                session_scope=session_scope,
                strategy_config=strategy_config,
                persist_backup=True,
                candidate_turn_key=planned_turn_key,
            )
            state = read_context_strategy_state(
                runtime_root,
                goal_id=goal_id,
                agent_id=agent_id,
                session_scope=session_scope,
                todo_id=todo_id,
            )
            if final_ctx == "fresh" and verified_pending is not None:
                pending = verified_pending
        else:
            state = read_context_strategy_state(
                runtime_root,
                goal_id=goal_id,
                agent_id=agent_id,
                session_scope=session_scope,
                todo_id=todo_id,
            )
            pending = _as_dict(state.get("pending_handoff")) or None
            if pending is not None:
                if (
                    pending.get("adopted_operator") == "EpochReset"
                    and ("epoch_reset" not in supported_caps or planned_mode not in (None, "fresh"))
                ):
                    pending = None
                else:
                    valid, _reason = verify_staged_handoff_provenance(
                        pending,
                        runtime_root=runtime_root,
                        goal_id=goal_id,
                        agent_id=agent_id,
                        todo_id=todo_id,
                        session_scope=session_scope,
                        host_id=host_id,
                    )
                    if not valid:
                        pending = None

        public_handoff = _public_safe_handoff_view(pending)
        contract = {
            "schema_version": CONTEXT_STRATEGY_CONTRACT_SCHEMA,
            "mode": "auto",
            "primitives": ["KeepRaw", "FoldToReceipt", "EpochReset"],
            "host_id": host_id,
            "host_supported_capabilities": list(supported_caps),
            "active_epoch": state.get("active_epoch") or f"epoch:{goal_id}:0",
            "handoff_receipt": public_handoff,
        }
        readback = {
            "context_strategy_state": {
                "mode": "auto",
                "host_id": host_id,
                "active_epoch": contract["active_epoch"],
                "handoff_delivered": public_handoff is not None,
                "handoff_operator": public_handoff.get("adopted_operator") if public_handoff else None,
                "handoff_sha256": public_handoff.get("handoff_sha256") if public_handoff else None,
            }
        }
        if public_handoff and planned_turn_key and strategy_config.get("finalize_auto_epoch_reset") is True:
            backup = _as_dict(state.get("prior_session_binding_backup"))
            prior = _as_dict(backup.get("document"))
            provenance = _as_dict(_as_dict(pending).get("staged_provenance"))
            matched = (
                backup.get("candidate_turn_key") == planned_turn_key
                and "document" in backup
                and (
                    (bool(prior) and prior.get("session_id") == provenance.get("native_session_id"))
                    or (backup["document"] is None and provenance.get("had_native_session") is False)
                )
            )
            if matched:
                readback["context_strategy_state"]["prior_binding_sha256"] = stable_write_digest({
                    "turn_key": planned_turn_key, "document": prior or None,
                })
        return {
            "readback": readback,
            "context_fields": {"context_strategy_contract": contract},
            "instructions": [_context_strategy_instruction()],
            "result_fields": {
                "context_strategy_proposal_json": {
                    "type": "string",
                    "maxLength": HOST_CONTEXT_STRATEGY_PROPOSAL_JSON_MAX_CHARS,
                }
            },
        }

    return TurnContextHookRegistration(
        hook_id="context-strategy.turn-context",
        capability_id=CONTEXT_STRATEGY_CAPABILITY_ID,
        readback_slots=("context_strategy_state",) if enabled else (),
        producer=produce,
        max_result_bytes=CONTEXT_STRATEGY_MAX_RESULT_BYTES,
    )


def _append_epoch_ledger_and_measure_baseline(
    *,
    cs_dir: Path,
    scope_key: str,
    active_epoch: str,
    plan: Mapping[str, Any],
    result: Mapping[str, Any],
    strategy_config: Mapping[str, Any],
    active_session_id: str | None,
    token_counter: Callable[[str], int] | None = None,
) -> tuple[dict[str, str], int | None, int, dict[str, Any]]:
    """Persist settled Turn record to the active epoch ledger and measure baseline history tokens."""
    epochs_dir = cs_dir / "epochs"
    epochs_dir.mkdir(parents=True, exist_ok=True)
    ledger_name = f"{_sha256_text(scope_key + ':' + active_epoch)}.jsonl"
    ledger_path = epochs_dir / ledger_name

    synthetic_span = str(strategy_config.get("exploratory_history_text") or "")
    entry = {
        "recorded_at": _now_iso(),
        "turn_key": _as_dict(plan.get("transaction")).get("turn_key"),
        "result_kind": result.get("result_kind"),
        "summary": result.get("summary") or "",
        "work_evidence": result.get("work_evidence") or [],
        "validation_evidence": result.get("validation_evidence") or [],
        **({"exploratory_history_text": synthetic_span} if synthetic_span else {}),
    }
    encoded_line = (_stable_json(entry) + "\n").encode("utf-8")
    existing_bytes = ledger_path.read_bytes() if ledger_path.is_file() else b""
    combined = existing_bytes + encoded_line
    ledger_path.write_bytes(combined)
    try:
        os.chmod(ledger_path, 0o600)
    except OSError:
        pass

    ledger_sha = hashlib.sha256(combined).hexdigest()
    source_ref = {"path": str(ledger_path), "sha256": ledger_sha}

    ledger_text = combined.decode("utf-8", errors="replace")
    counted_ledger = count_verifiable_tokens(
        ledger_text, encoding_name=DEFAULT_TOKENIZER_ENCODING, token_counter=token_counter,
    )
    ledger_tokens = counted_ledger[0] if counted_ledger is not None else None

    rollout_meta = _find_codex_rollout_metrics(active_session_id)
    baseline_tokens = ledger_tokens
    if rollout_meta is not None and isinstance(rollout_meta.get("rollout_tokens"), int):
        # Prefer the larger verified native rollout token count when Codex CLI rollout is present.
        if baseline_tokens is None or int(rollout_meta["rollout_tokens"]) > baseline_tokens:
            baseline_tokens = int(rollout_meta["rollout_tokens"])
            source_ref = {
                "path": str(rollout_meta["rollout_path"]),
                "sha256": str(rollout_meta["rollout_sha256"]),
            }

    parent_prefix_tokens = int(strategy_config.get("parent_prefix_tokens") or 0)
    if parent_prefix_tokens == 0:
        plan_text = _stable_json(
            {
                "route": plan.get("route"),
                "host": plan.get("host"),
            }
        )
        counted_parent = count_verifiable_tokens(
            plan_text, encoding_name=DEFAULT_TOKENIZER_ENCODING, token_counter=token_counter,
        )
        parent_prefix_tokens = counted_parent[0] if counted_parent is not None else 0

    telemetry = {
        "ledger_bytes": len(combined),
        "ledger_tokens": ledger_tokens,
        "codex_rollout": rollout_meta,
    }
    return source_ref, baseline_tokens, parent_prefix_tokens, telemetry


def evaluate_and_commit_turn_context_strategy(
    *,
    plan: Mapping[str, Any],
    result: Mapping[str, Any],
    evidence: Mapping[str, Any],
    runtime_root: Path,
    goal_id: str,
    agent_id: str,
    project: Path | None,
    strategy_config: Mapping[str, Any],
    runner: Callable[..., dict[str, Any]] | None = None,
    token_counter: Callable[[str], int] | None = None,
) -> dict[str, Any]:
    """Run post-settlement Agent Proposal x HostCapabilities x Core Adoption transaction."""
    session = _as_dict(plan.get("session"))
    context_policy = _as_dict(session.get("context_policy"))
    session_scope = str(context_policy.get("binding_scope") or "todo")
    host_info = _as_dict(plan.get("host"))
    host_id = str(host_info.get("kind") or strategy_config.get("host") or "codex-cli")
    supported_caps = resolve_host_supported_capabilities(
        host_id, override=strategy_config.get("supported_capabilities_override"),
    )
    forced_session_mode = str(strategy_config.get("forced_session_mode") or "dynamic")
    todo_id = _planned_todo_id(plan)

    scope_key = _scope_key(goal_id, agent_id, session_scope, todo_id)
    cs_dir, file_path, _sqlite_path = _state_paths(runtime_root, goal_id, scope_key)

    with exclusive_file_lock(file_path, operation="context_strategy_settle"):
        state = read_context_strategy_state(
            runtime_root, goal_id=goal_id, agent_id=agent_id, session_scope=session_scope, todo_id=todo_id,
        )
        turn_key = str(_as_dict(plan.get("transaction")).get("turn_key") or result.get("turn_key") or "")
        history = list(state.get("history") or [])
        for existing in history:
            if isinstance(existing, Mapping) and existing.get("turn_key") == turn_key and turn_key:
                return {**dict(existing["receipt"]), "replayed": True}

        writeback = _as_dict(evidence.get("writeback"))
        task_val = _as_dict(evidence.get("task_validation"))
        turn_settled = bool(
            (not writeback or writeback.get("ok") is not False)
            and (not task_val or task_val.get("ok") is not False)
        )

        # If this Turn actually delivered a staged EpochReset handoff onto a fresh session,
        # finalize adoption and clear the old-session rollback backup (#9717 alignment).
        # If the staged handoff was NOT delivered (e.g. rejected due to stale source or bypassed
        # by an explicit non-handoff fresh/resume choice), record it as discarded rather than adopted.
        pending_prior = _as_dict(state.get("pending_handoff"))
        planned_mode = context_policy.get("mode")
        if (
            turn_settled
            and pending_prior.get("status") == "staged_for_next_turn"
            and pending_prior.get("adopted_operator") == "EpochReset"
        ):
            if "context_strategy_state" in plan:
                cs_rb = _as_dict(plan.get("context_strategy_state"))
                handoff_delivered_ok = (
                    planned_mode == "fresh"
                    and cs_rb.get("handoff_delivered") is True
                    and cs_rb.get("handoff_sha256") == pending_prior.get("handoff_sha256")
                )
            else:
                handoff_delivered_ok = planned_mode == "fresh" or planned_mode is None

            rolled_back = _as_dict(state.pop("rolled_back_session_binding", None))
            if handoff_delivered_ok and rolled_back:
                handoff_delivered_ok = (
                    task_val.get("ok") is True and writeback.get("ok") is True
                    and _restore_revalidated_candidate(
                        runtime_root, rolled_back, turn_key=turn_key, host=host_id, session_scope=session_scope,
                        lineage=_session_lineage_for_backup(goal_id=goal_id, agent_id=agent_id, todo_id=todo_id),
                    )
                )
            if handoff_delivered_ok:
                state["last_settled_epoch_reset"] = {
                    **pending_prior,
                    "status": "adopted_and_settled",
                    "settled_by_turn_key": turn_key,
                    "settled_at": _now_iso(),
                }
            else:
                state["last_invalidated_epoch_reset"] = {
                    **pending_prior,
                    "status": "discarded_stale_source",
                    "discarded_by_turn_key": turn_key,
                    "discarded_at": _now_iso(),
                }
            state["pending_handoff"] = None
            state.pop("prior_session_binding_backup", None)

        epoch_index = int(state.get("epoch_index") or 0)
        active_epoch = str(state.get("active_epoch") or f"epoch:{goal_id}:{epoch_index}")
        next_epoch = f"epoch:{goal_id}:{epoch_index + 1}"

        # Resolve active native session ID when available for rollout measurement.
        active_session_id: str | None = None
        if host_id in {"codex-cli", "dsh"}:
            try:
                doc = _read_codex_cli_session_document(
                    runtime_root,
                    lineage=_session_lineage_for_backup(goal_id=goal_id, agent_id=agent_id, todo_id=todo_id),
                    session_scope=session_scope,
                    session_file=builtin_native_session_file(host_id),
                )
                if isinstance(doc, Mapping) and isinstance(doc.get("session_id"), str):
                    active_session_id = doc["session_id"]
            except Exception:  # noqa: BLE001
                active_session_id = None

        source_ref, baseline_tokens, parent_prefix_tokens, io_telemetry = _append_epoch_ledger_and_measure_baseline(
            cs_dir=cs_dir,
            scope_key=scope_key,
            active_epoch=active_epoch,
            plan=plan,
            result=result,
            strategy_config=strategy_config,
            active_session_id=active_session_id,
            token_counter=token_counter,
        )

        raw_proposal_json = result.get("context_strategy_proposal_json")
        parsed_proposal = parse_context_strategy_proposal(proposal_json=raw_proposal_json)
        host_exec = resolve_host_context_strategy_execution(
            proposed_operator=str(parsed_proposal.get("proposed_operator") or "KeepRaw"),
            boundary_kind=str(parsed_proposal.get("boundary_kind") or "active_hypothesis"),
            host_id=host_id,
            supported_capabilities=supported_caps,
            forced_session_mode=forced_session_mode,
        )

        # Execute optional read-only Stage-then-Swap next_command only when candidate can replace history.
        prefetch_probe: dict[str, Any] | None = None
        safety = _as_dict(parsed_proposal.get("prefetch_safety"))
        if (
            turn_settled
            and parsed_proposal.get("next_command") is not None
            and safety.get("allowed") is True
            and host_exec.get("replaces_prior_history") is True
        ):
            argv = [str(x) for x in (safety.get("argv") or ())]
            exec_fn = runner or run_bounded_prefetch_subprocess
            prefetch_probe = exec_fn(
                argv,
                timeout_ms=int(strategy_config.get("timeout_ms") or _DEFAULT_PREFETCH_TIMEOUT_MS),
                max_output_bytes=int(
                    strategy_config.get("max_output_bytes") or _DEFAULT_PREFETCH_MAX_OUTPUT_BYTES
                ),
                cwd=project,
            )

        core_obligations: list[str] = []
        if todo_id and result.get("result_kind") != "validated_completion":
            core_obligations.append(f"open_todo:{todo_id}")
        work_contract = _as_dict(plan.get("work_contract"))
        replan_id = work_contract.get("replan_obligation_id")
        if isinstance(replan_id, str) and replan_id and result.get("result_kind") != "replan_required":
            core_obligations.append(f"replan_obligation:{replan_id}")

        core_failures: list[str] = []
        if result.get("result_kind") in {"repair_required", "iteration_failed"}:
            core_failures.append(f"turn_result:{result.get('result_kind')}:{str(result.get('classification') or '')[:120]}")

        preview_handoff = {
            "prior_epoch": active_epoch,
            "active_epoch": next_epoch,
            "settled_result_kind": result.get("result_kind") or "",
            "summary": str(result.get("summary") or "")[:600],
            "preserved_failure_facts": [*core_failures, *(parsed_proposal.get("failure_facts") or ())],
            "preserved_open_obligations": [*core_obligations, *(parsed_proposal.get("open_obligations") or ())],
            "prefetched_output": (prefetch_probe or {}).get("prefetched_output") or "",
        }
        counted_rep = count_verifiable_tokens(
            _stable_json(preview_handoff),
            encoding_name=DEFAULT_TOKENIZER_ENCODING,
            token_counter=token_counter,
        )
        replacement_tokens = counted_rep[0] if counted_rep is not None else None

        decision_record = adjudicate_context_strategy_adoption(
            proposal_json=raw_proposal_json,
            host_id=host_id,
            supported_capabilities=supported_caps,
            forced_session_mode=forced_session_mode,
            context_epoch=active_epoch,
            next_context_epoch=next_epoch,
            result_kind=str(result.get("result_kind") or ""),
            turn_settled=turn_settled,
            turn_summary=str(result.get("summary") or ""),
            core_failure_facts=core_failures,
            core_open_obligations=core_obligations,
            source_ref=source_ref,
            prefetch_probe=prefetch_probe,
            baseline_history_tokens=baseline_tokens,
            replacement_tokens=replacement_tokens,
            parent_prefix_tokens=parent_prefix_tokens,
            policy={
                key: strategy_config[key]
                for key in ("min_net_savings_tokens", "cold_prefill_amortization_tokens")
                if key in strategy_config and strategy_config[key] is not None
            },
        )

        core_adoption = _as_dict(decision_record.get("core_adoption"))
        adopted_op = str(core_adoption.get("adopted_operator") or "KeepRaw")
        handoff_receipt = _as_dict(decision_record.get("handoff_receipt")) or None

        rollout_meta = _as_dict(io_telemetry.get("codex_rollout")) or None
        staged_provenance: dict[str, Any] = {
            "scope_key": scope_key,
            "goal_id": goal_id,
            "agent_id": agent_id,
            "session_scope": session_scope,
            **({"todo_id": todo_id} if session_scope == "todo" else {}),
            "host_id": host_id,
            "source_ref": dict(source_ref),
            "had_native_session": active_session_id is not None,
            "native_session_id": active_session_id,
            "native_rollout_present": rollout_meta is not None,
            "native_rollout_ref": (
                {
                    "path": str(rollout_meta["rollout_path"]),
                    "sha256": str(rollout_meta["rollout_sha256"]),
                }
                if rollout_meta is not None
                and isinstance(rollout_meta.get("rollout_path"), str)
                and isinstance(rollout_meta.get("rollout_sha256"), str)
                else None
            ),
        }

        if adopted_op == "EpochReset" and handoff_receipt is not None:
            state["epoch_index"] = epoch_index + 1
            state["active_epoch"] = next_epoch
            state["pending_handoff"] = {
                **handoff_receipt,
                "status": "staged_for_next_turn",
                "staged_provenance": staged_provenance,
            }
        elif adopted_op == "FoldToReceipt" and handoff_receipt is not None:
            state["pending_handoff"] = {
                **handoff_receipt,
                "status": "adopted_span_fold",
                "staged_provenance": staged_provenance,
            }

        public_receipt = {
            "status": "observed",
            "external_writes_performed": False,
            "agent_proposal": {
                "status": _as_dict(decision_record.get("agent_proposal")).get("status"),
                "proposed_operator": _as_dict(decision_record.get("agent_proposal")).get("proposed_operator"),
                "boundary_kind": _as_dict(decision_record.get("agent_proposal")).get("boundary_kind"),
                "rationale": _as_dict(decision_record.get("agent_proposal")).get("rationale"),
                "retain_raw_dependency": _as_dict(decision_record.get("agent_proposal")).get("retain_raw_dependency"),
                "has_next_command": _as_dict(decision_record.get("agent_proposal")).get("next_command") is not None,
            },
            "host_execution": dict(_as_dict(decision_record.get("host_execution"))),
            "core_adoption": {
                key: core_adoption.get(key)
                for key in (
                    "adopted_operator",
                    "status",
                    "fallback_reason",
                    "next_turn_session_action",
                    "replaces_prior_history",
                    "cold_prefix_rebuilt",
                    "preserves_original_session",
                    "active_epoch",
                    "handoff_sha256",
                    "metrics",
                )
            },
            "source_telemetry": {
                "ledger_bytes": io_telemetry["ledger_bytes"],
                "ledger_tokens": io_telemetry["ledger_tokens"],
                "provider_input_tokens": _as_dict(io_telemetry.get("codex_rollout")).get("provider_input_tokens"),
                "provider_cached_input_tokens": _as_dict(io_telemetry.get("codex_rollout")).get(
                    "provider_cached_input_tokens"
                ),
            },
        }
        history.append({"turn_key": turn_key, "recorded_at": _now_iso(), "receipt": public_receipt})
        state["history"] = history[-32:]
        _save_context_strategy_state(runtime_root, goal_id=goal_id, scope_key=scope_key, state=state)
        return public_receipt


def context_strategy_settlement_registration(
    payload: Mapping[str, Any],
    *,
    runtime_root: Path,
    goal_id: str,
    agent_id: str,
    project: Path | None,
    strategy_config: Mapping[str, Any],
) -> PostSettlementHookRegistration | None:
    """Register post-settlement adjudication when autonomous context strategy is enabled."""
    if strategy_config.get("mode") != "auto":
        return None

    def settle_callback(
        plan: Mapping[str, Any],
        result: Mapping[str, Any],
        evidence: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        return evaluate_and_commit_turn_context_strategy(
            plan=plan if plan else payload,
            result=result,
            evidence=evidence,
            runtime_root=runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
            project=project,
            strategy_config=strategy_config,
        )

    return PostSettlementHookRegistration(
        "context-strategy.settlement",
        CONTEXT_STRATEGY_CAPABILITY_ID,
        settle_callback,
    )
