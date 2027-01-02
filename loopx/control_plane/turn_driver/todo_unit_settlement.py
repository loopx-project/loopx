"""Runtime Turn persistence & host-renderer adapter delegating semantic-unit fold decisions to TS."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat

from ...file_lock import exclusive_file_lock
from ..quota.turn_envelope import (
    build_settlement_fold_eval_request,
    compute_covered_exploratory_digests,
    compute_semantic_unit_prefix_digest,
    decode_semantic_unit_fold_option,
    partition_semantic_unit_exploratory,
    plan_next_turn_semantic_unit_fold_projection,
    record_semantic_unit_anchor,
    resolve_semantic_unit_turn_scope,
    strip_semantic_unit_fold_wire,
)
from .epoch_prefetch import (
    DEFAULT_TOKENIZER_ENCODING,
    _PROMPT_GATE_STABILIZATION_MAX_ITERATIONS,
    _adjudicate_candidate_prompt_gate,
    _apply_prompt_gate_audit_fields,
    read_verified_prefetch_source,
)
from .host_input import (
    HostInputRenderer,
    UNSET_HOST_INPUT_RENDERER,
    _safe_rendered_prompt,
    resolve_active_host_renderer,
)
from .quiet_turn_store import init_turn_prefetch_sqlite_db
from .semantic_unit_hook import (
    _evaluate_semantic_unit_fold,
    replayed_fold_satisfies_verifier_gate,
)


SEMANTIC_UNIT_STORE_SCHEMA = "loopx_semantic_unit_settlement_store_v0"

_HOST_WIRE_EXCLUDED_FOLD_TEXT_FIELDS = frozenset({
    "replacement_text",
    "receipt_mu",
    "obs_next_cmd",
    "preserved_failure_facts",
    "preserved_open_obligations",
    "error_observation",
})


def _covered_exploratory_digests(
    *,
    recorded_baseline: object,
    request: Mapping[str, object],
    todo_id: str,
) -> list[str]:
    res = compute_covered_exploratory_digests(
        recorded_baseline=recorded_baseline,
        request=dict(request),
        todo_id=todo_id,
    )
    raw = res.get("covered_exploratory_digests")
    return [str(x) for x in raw] if isinstance(raw, list) else []


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _stable_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _as_dict(value: object) -> dict[str, object]:
    return {str(k): v for k, v in value.items()} if isinstance(value, Mapping) else {}


_NORMALIZED_FOLD_OPTION_KEYS = frozenset({
    "enabled",
    "tokenizer_encoding",
    "replace_exploratory_context",
    "quiescent_boundary",
    "min_net_savings_tokens",
    "cold_prefill_amortization_tokens",
    "min_net_savings_bytes",
    "anchor_step_index",
    "now_step_index",
    "host_id",
    "iteration_context",
    "forced_session_mode",
    "surface_op",
})


def extract_semantic_unit_fold_option(
    options: Mapping[str, object] | None,
) -> dict[str, object] | None:
    """Decode canonical top-level `options['semantic_unit_fold']` via TS when enabled."""
    if not isinstance(options, Mapping):
        return None
    raw_fold = options.get("semantic_unit_fold")
    if not (isinstance(raw_fold, Mapping) and raw_fold.get("enabled") is True):
        return None
    decoded = decode_semantic_unit_fold_option({"semantic_unit_fold": dict(raw_fold)})
    if decoded.get("active") is not True:
        return None
    cfg = decoded.get("config")
    if not isinstance(cfg, Mapping):
        return None
    # Preserve raw Python caller-owned payloads (e.g. parent_prefix, exploratory_context)
    # without JS JSON float rounding (1.0 -> 1), while applying TS-normalized option fields.
    normalized_overlay = {
        str(k): v for k, v in cfg.items() if str(k) in _NORMALIZED_FOLD_OPTION_KEYS
    }
    return {**_as_dict(raw_fold), **normalized_overlay}


def compute_turn_parent_prefix_digest(
    request: Mapping[str, object],
    *,
    goal_id: str,
    agent_id: str,
    context_epoch: str,
    fold_cfg: Mapping[str, object] | None = None,
    ignore_exploratory_todo_id: str | None = None,
) -> str:
    """Delegate parent KV prefix digest Q computation to single TS owner."""
    res = compute_semantic_unit_prefix_digest(
        request=dict(request),
        goal_id=goal_id,
        agent_id=agent_id,
        context_epoch=context_epoch,
        fold_cfg=dict(fold_cfg) if isinstance(fold_cfg, Mapping) else None,
        ignore_exploratory_todo_id=ignore_exploratory_todo_id,
    )
    return str(res["prefix_digest"])


def strip_internal_semantic_unit_fold_audit_fields(
    fold_receipt: Mapping[str, object],
) -> dict[str, object]:
    """Strip internal persistence audit telemetry via single TS owner."""
    res = strip_semantic_unit_fold_wire(fold_receipt=dict(fold_receipt), compact=False)
    return _as_dict(res.get("fold_receipt"))


def compact_semantic_unit_fold_wire_fields(
    fold_receipt: Mapping[str, object],
) -> dict[str, object]:
    """Strip internal audit telemetry and large text blobs via single TS owner."""
    res = strip_semantic_unit_fold_wire(fold_receipt=dict(fold_receipt), compact=True)
    return _as_dict(res.get("fold_receipt"))


def _store_paths(goal_state_root: Path, scope_key: str) -> tuple[Path, Path]:
    store_dir = goal_state_root / "semantic_unit_fold"
    return store_dir / f"{_sha256_text(scope_key)}.json", goal_state_root / "turn_prefetch_state.sqlite"


def _ensure_sqlite_table(connection: sqlite3.Connection) -> None:
    init_turn_prefetch_sqlite_db(connection)
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS semantic_unit_fold_records (
            scope_key TEXT PRIMARY KEY,
            state_json TEXT NOT NULL,
            state_sha256 TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )


def _write_file_state(file_path: Path, state: Mapping[str, object]) -> None:
    file_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = file_path.with_name(f".{file_path.name}.tmp.{os.getpid()}")
    tmp_path.write_text(json.dumps(dict(state), ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, file_path)


def _write_sqlite_state(sqlite_path: Path, scope_key: str, state: Mapping[str, object]) -> None:
    sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    encoded = _stable_json(dict(state))
    digest = _sha256_text(encoded)
    with closing(sqlite3.connect(sqlite_path, timeout=5.0, isolation_level=None)) as conn:
        _ensure_sqlite_table(conn)
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                """
                INSERT INTO semantic_unit_fold_records (scope_key, state_json, state_sha256, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(scope_key) DO UPDATE SET
                    state_json = excluded.state_json,
                    state_sha256 = excluded.state_sha256,
                    updated_at = excluded.updated_at
                """,
                (scope_key, encoded, digest, _now_iso()),
            )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise


def _store_present(path: Path) -> bool:
    try:
        entry = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(entry.st_mode) or not entry.st_size:
        raise ValueError("invalid fold store")
    return True


def _read_sqlite_fold_row(path: Path, scope_key: str) -> tuple[str, str] | None:
    if not _store_present(path):
        return None
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=5.0)) as conn:
        # The shared prefetch database can predate the first fold.
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='semantic_unit_fold_records'").fetchone():
            return None
        row = conn.execute(
            "SELECT state_json, state_sha256 FROM semantic_unit_fold_records WHERE scope_key = ?",
            (scope_key,),
        ).fetchone()
        return (row[0], row[1]) if row is not None else None


def _read_store_state(file_path: Path, sqlite_path: Path, scope_key: str) -> tuple[dict[str, object], bool]:
    """Observe both mirrors without initializing or repairing an unreadable store."""
    file_state = sqlite_state = None
    try:
        if _store_present(file_path):
            file_state = json.loads(file_path.read_text(encoding="utf-8"))
            if not isinstance(file_state, dict):
                return {}, True
            file_digest = _sha256_text(_stable_json(file_state))
        row = _read_sqlite_fold_row(sqlite_path, scope_key)
        if row is not None:
            sqlite_state = json.loads(row[0])
            if not isinstance(sqlite_state, dict) or _sha256_text(_stable_json(sqlite_state)) != row[1]:
                return {}, True
            if file_state is not None and file_digest != row[1]:
                return {}, True
    except (OSError, sqlite3.Error, ValueError, TypeError, RecursionError):
        return {}, True

    if file_state is not None and sqlite_state is not None:
        return file_state, False
    if file_state is not None:
        _write_sqlite_state(sqlite_path, scope_key, file_state)
        return file_state, False
    if sqlite_state is not None:
        _write_file_state(file_path, sqlite_state)
        return sqlite_state, False
    return {
        "schema_version": SEMANTIC_UNIT_STORE_SCHEMA,
        "scope_key": scope_key,
        "anchors": {},
        "folds": {},
        "latest_committed_fold": None,
    }, False


def _save_store_state(
    file_path: Path, sqlite_path: Path, scope_key: str, state: Mapping[str, object],
) -> None:
    _write_file_state(file_path, state)
    _write_sqlite_state(sqlite_path, scope_key, state)


def _sync_codex_context_if_configured(
    *,
    plan: Mapping[str, object],
    fold_cfg: Mapping[str, object],
    event_fields: Mapping[str, object],
) -> None:
    codex_dir = fold_cfg.get("codex_context_dir") or plan.get("codex_context_dir")
    session = _as_dict(plan.get("session"))
    session_id = fold_cfg.get("session_id") or session.get("session_id")
    cwd = fold_cfg.get("cwd") or session.get("cwd")
    if not (isinstance(codex_dir, str) and codex_dir and isinstance(session_id, str) and session_id):
        return
    if not (isinstance(cwd, str) and cwd):
        return
    from .codex_context import codex_context_hook

    codex_context_hook(
        codex_dir,
        {
            "session_id": session_id,
            "cwd": cwd,
            "hook_event_name": "PostToolUse",
            **dict(event_fields),
        },
    )


class NativeFoldRequest(dict[str, object]):
    """Host-only observations. Neither the wire request nor the model can set these callbacks."""

    def __init__(
        self, request: Mapping[str, object], *, fold: Mapping[str, object],
        record_anchor: Callable[[dict[str, object]], None],
        record_projection: Callable[[dict[str, object]], None],
    ) -> None:
        super().__init__(request)
        self.fold = fold
        self.record_anchor = record_anchor
        self.record_projection = record_projection


def _fold_basis_conflict(fold: Mapping[str, object], context_epoch: str) -> str | None:
    receipt = _as_dict(fold.get("receipt_mu"))
    if fold.get("context_epoch") != context_epoch or receipt.get("context_epoch") != context_epoch:
        return "context_epoch_mismatch"
    if read_verified_prefetch_source(receipt.get("source_ref")) is None:
        return "source_digest_mismatch"
    return None


def _native_source_matches(
    fold: Mapping[str, object], goal_state_root: Path, goal_id: str, agent_id: str,
) -> bool:
    """Only the settled task's immutable receipt and original host proof can retire history."""
    from .journal_store import load_turn_journal, turn_journal_path

    receipt = _as_dict(fold.get("receipt_mu"))
    source = _as_dict(receipt.get("source_ref"))
    directory = goal_state_root / "semantic_unit_fold" / "receipts"
    path = Path(str(source.get("path") or ""))
    if path.parent != directory or len(path.stem) != 64 or path.suffix != ".json":
        return False
    try:
        if directory.parent.is_symlink() or directory.is_symlink() or path.is_symlink() or not path.is_file():
            return False
        raw = read_verified_prefetch_source(source)
        if raw is None:
            return False
        record = _as_dict(json.loads(raw))
        key = str(record.get("turn_key") or "")
        if path.stem != _sha256_text(key):
            return False
        prior = turn_journal_path(goal_state_root.parent.parent, goal_id=goal_id, turn_key=key)
        if prior.parent.is_symlink() or prior.is_symlink():
            return False
        settled = load_turn_journal(prior) or {}
    except (OSError, ValueError, RecursionError):
        return False
    completion = _as_dict(_as_dict(settled.get("writeback")).get("completion"))
    proof = _as_dict(settled.get("native_revert_anchor"))
    epoch = _as_dict(settled.get("semantic_unit_anchor")).get("context_epoch")
    bounds = _as_dict(fold.get("reclaim_bounds"))
    return (
        record.get("goal_id") == goal_id == settled.get("goal_id") and record.get("agent_id") == agent_id
        and record.get("todo_id") == fold.get("todo_id") == completion.get("todo_id") == receipt.get("todo_id")
        and record.get("turn_instance_id") == fold.get("turn_instance_id") == receipt.get("turn_instance_id")
        and record.get("completion_receipt_id") == receipt.get("completion_receipt_id")
        and epoch is not None and epoch == fold.get("context_epoch") == receipt.get("context_epoch")
        and settled.get("turn_key") == key and settled.get("status") in {"committed", "scheduler_action_required"}
        and settled.get("result_kind") == "validated_completion"
        and _as_dict(settled.get("writeback")).get("ok") is True
        and _as_dict(settled.get("quota_spend")).get("ok") is True
        and all(proof.get(k) and proof[k] == bounds.get(k) for k in (
            "before_turn_id", "native_input_sha256", "native_session_sha256",
        ))
    )


def native_fold_finalizer(
    journal: dict[str, object], persist: Callable[[Mapping[str, object]], None],
    finalize: Callable[[Mapping[str, object]], Mapping[str, object]] | None,
    *, metadata: Mapping[str, object], goal_state_root: Path, goal_id: str, agent_id: str,
) -> Callable[[Mapping[str, object]], NativeFoldRequest]:
    """Bind the current private journal after any epoch input finalization."""
    def record_projection(fold: dict[str, object]) -> None:
        journal["semantic_unit_fold"] = fold
        persist(journal)

    def bind(request: Mapping[str, object]) -> NativeFoldRequest:
        dispatched = finalize(request) if finalize else request
        # A previous attempt may have left an older projection in the journal.
        # Only the current opt-in, rechecked metadata belongs to this launch.
        fold = _as_dict(metadata.get("semantic_unit_fold"))
        if (fold.get("operator") == "FoldToReceipt"
                and not _native_source_matches(fold, goal_state_root, goal_id, agent_id)):
            fold["reclaim_bounds"] = None
        return NativeFoldRequest(
            dispatched, fold=fold,
            record_anchor=lambda proof: journal.update(native_revert_anchor=proof),
            record_projection=record_projection,
        )

    return bind


def _apply_fold_to_next_request(
    *,
    request: Mapping[str, object],
    latest_fold: Mapping[str, object],
    fold_cfg: Mapping[str, object],
    goal_id: str,
    agent_id: str,
    context_epoch: str,
    conflict_reason: str | None,
    renderer: HostInputRenderer | None,
    plan: Mapping[str, object] | None = None,
    options_host: str = "",
    token_counter: Callable[[str], int] | None = None,
) -> tuple[dict[str, object], dict[str, object]]:
    """Project verified FoldToReceipt into Turn 2's request via TS owner + host prompt gate."""
    plan_map = plan if isinstance(plan, Mapping) else {}
    planned_host = _as_dict(plan_map.get("host"))
    session = _as_dict(plan_map.get("session"))
    context_policy = _as_dict(session.get("context_policy"))
    # Authoritative dispatch host & session context from the plan take precedence over fold_cfg requests.
    host_id = str(planned_host.get("kind") or options_host or fold_cfg.get("host_id") or "")
    projection = plan_next_turn_semantic_unit_fold_projection(
        request=dict(request),
        latest_fold=dict(latest_fold),
        fold_cfg=dict(fold_cfg),
        goal_id=goal_id,
        agent_id=agent_id,
        context_epoch=context_epoch,
        conflict_reason=conflict_reason,
        host_id=host_id or None,
        supported_capabilities=planned_host.get("supported_capabilities"),
        iteration_context=context_policy.get("mode") or fold_cfg.get("iteration_context"),
        session_action=session.get("action"),
        forced_session_mode=fold_cfg.get("forced_session_mode"),
        surface_op=fold_cfg.get("surface_op"),
    )
    decision = projection.get("decision")
    if decision == "keep_raw":
        fold_payload = _as_dict(projection.get("fold_payload"))
        if conflict_reason and host_id == "codex-app-server":
            fold_payload["history_erasure_mode"] = "retain_native_keep_raw"
        return fold_payload, {**dict(request), "semantic_unit_fold": fold_payload}

    projected_fold = _as_dict(projection.get("projected_fold"))
    candidate = dict(request)
    if projection.get("has_inline") is True:
        removed_span = projection.get("removed_span")
        fold_marker = projection.get("fold_marker")
        orig_exp = request.get("exploratory_context")
        if (
            isinstance(removed_span, list)
            and len(removed_span) == 2
            and isinstance(removed_span[0], int)
            and isinstance(removed_span[1], int)
            and isinstance(orig_exp, list)
            and isinstance(fold_marker, Mapping)
        ):
            start, end = removed_span[0], removed_span[1]
            candidate["exploratory_context"] = [*orig_exp[:start], *orig_exp[end:], dict(fold_marker)]
        elif removed_span == "single" and isinstance(fold_marker, Mapping):
            candidate["exploratory_context"] = dict(fold_marker)
        else:
            candidate["exploratory_context"] = projection.get("next_exploratory_context")
    candidate["semantic_unit_fold"] = projected_fold
    if decision != "evaluate_prompt_gate":
        return projected_fold, candidate
    gate_policy = _as_dict(projection.get("gate_policy"))
    keep_raw_template = _as_dict(projection.get("keep_raw_template"))
    encoding_name = str(gate_policy.get("tokenizer_encoding") or DEFAULT_TOKENIZER_ENCODING)
    replace_inline = gate_policy.get("replace_exploratory_context", True) is not False

    def keep_raw_with_audit(reason: str, gate_audit: Mapping[str, object] | None) -> tuple[dict[str, object], dict[str, object]]:
        payload = {**keep_raw_template, "fallback_reason": reason}
        if isinstance(gate_audit, Mapping):
            obs = gate_audit.get("error_observation")
            payload["error_observation"] = (
                str(obs) if isinstance(obs, str) and obs else f"Todo semantic-unit fold kept raw context ({reason})."
            )
            _apply_prompt_gate_audit_fields(payload, gate_audit, include_delivered_metrics=False)
        else:
            payload["error_observation"] = f"Todo semantic-unit fold kept raw context ({reason})."
        return payload, {**dict(request), "semantic_unit_fold": payload}

    raw_prompt = _safe_rendered_prompt(request, renderer=renderer)
    folded_prompt = _safe_rendered_prompt(candidate, renderer=renderer)
    adjudicated: dict[str, object] | None = None
    stabilized = False
    for _ in range(_PROMPT_GATE_STABILIZATION_MAX_ITERATIONS):
        adjudicated_raw, _, _ = _adjudicate_candidate_prompt_gate(
            policy_cfg=gate_policy,
            allow_fold_fallback=True,
            encoding_name=encoding_name,
            token_counter=token_counter,
            raw_prompt=raw_prompt,
            epoch_prompt=folded_prompt,
            has_inline_exploratory=True,
            replace_exploratory_context=replace_inline,
            ext_bytes=None,
            ext_tokens=None,
            potential_saved=0,
            host_input_measurable=raw_prompt is not None and folded_prompt is not None,
        )
        adjudicated = _as_dict(adjudicated_raw)
        if adjudicated.get("operator") != "EpochReset":
            return keep_raw_with_audit(
                str(adjudicated.get("fallback_reason") or "negative_net_savings"),
                adjudicated,
            )
        _apply_prompt_gate_audit_fields(projected_fold, adjudicated)
        candidate["semantic_unit_fold"] = projected_fold
        final_prompt = _safe_rendered_prompt(candidate, renderer=renderer)
        if final_prompt is None:
            folded_prompt = None
            continue
        if final_prompt == folded_prompt:
            stabilized = True
            break
        folded_prompt = final_prompt
    if not stabilized:
        return keep_raw_with_audit("host_input_unmeasurable", adjudicated)
    return projected_fold, candidate


def prepare_turn_semantic_unit_context(
    *,
    plan: Mapping[str, object],
    request: Mapping[str, object],
    journal_path: Path,
    goal_id: str,
    agent_id: str,
    turn_key: str,
    settlement_lineage: Mapping[str, object] | None,
    options: Mapping[str, object],
    existing_journal: Mapping[str, object] | None,
    needs_host: bool,
) -> tuple[dict[str, object] | None, dict[str, object]]:
    """Opt-in Turn-launch seam: apply prior committed Todo fold & anchor current Todo."""
    fold_cfg = extract_semantic_unit_fold_option(options)
    if fold_cfg is None:
        return None, dict(request)

    scope = resolve_semantic_unit_turn_scope(
        plan=dict(plan),
        request=dict(request),
        settlement_lineage=dict(settlement_lineage) if isinstance(settlement_lineage, Mapping) else {},
        goal_id=goal_id,
        agent_id=agent_id,
        turn_key=turn_key,
        fold_cfg=fold_cfg,
        journal={},
        result={},
    )
    todo_id = str(scope["todo_id"])
    turn_instance_id = str(scope["turn_instance_id"])
    context_epoch = str(scope["context_epoch"])
    scope_key = str(scope["scope_key"])
    file_path, sqlite_path = _store_paths(journal_path.parent.parent, scope_key)

    conflict_reason: str | None = None
    if isinstance(existing_journal, Mapping) and existing_journal.get("status") in {"failed", "scheduler_action_required"}:
        conflict_reason = "recovery_conflict"
    elif isinstance(plan.get("unsettled_host_turn_recovery"), Mapping):
        conflict_reason = "recovery_conflict"
    elif fold_cfg.get("quiescent_boundary") is False or fold_cfg.get("tool_in_flight") or fold_cfg.get("unpaired_tool_calls"):
        conflict_reason = "non_quiescent_boundary"

    host = str(options.get("host") or _as_dict(plan.get("host")).get("kind") or "")
    host_renderer_opt = options.get("host_input_renderer", UNSET_HOST_INPUT_RENDERER)
    renderer = resolve_active_host_renderer(
        host=host,
        host_input_renderer=host_renderer_opt,
    )
    updated_request = dict(request)
    # Only a projection verified for this launch can supply a fold on the wire.
    updated_request.pop("semantic_unit_fold", None)
    for field in ("parent_prefix", "exploratory_context"):
        if field not in updated_request:
            if field in fold_cfg:
                updated_request[field] = fold_cfg[field]
            elif field in plan:
                updated_request[field] = plan[field]
    metadata: dict[str, object] = {}

    with exclusive_file_lock(file_path, operation="semantic_unit_prepare"):
        state, store_conflict = _read_store_state(file_path, sqlite_path, scope_key)
        stored = _as_dict(state.get("latest_committed_fold"))
        prior = _as_dict(_as_dict(existing_journal).get("semantic_unit_fold"))
        latest_fold = prior or stored
        if store_conflict:
            conflict_reason = "store_digest_conflict"
        elif latest_fold.get("operator") == "FoldToReceipt":
            conflict_reason = conflict_reason or _fold_basis_conflict(latest_fold, context_epoch)
            # A retry journal alone cannot establish the current accepted summary.
            if prior and not conflict_reason and (
                prior.get("receipt_mu") != stored.get("receipt_mu")
                or prior.get("receipt_sha256") != stored.get("receipt_sha256")
            ):
                conflict_reason = "store_digest_conflict"
        if store_conflict or (latest_fold and (conflict_reason or latest_fold.get("todo_id") != todo_id)):
            projected_fold, updated_request = _apply_fold_to_next_request(
                plan=plan,
                request=updated_request,
                latest_fold=latest_fold,
                fold_cfg=fold_cfg,
                goal_id=goal_id,
                agent_id=agent_id,
                context_epoch=context_epoch,
                conflict_reason=conflict_reason,
                options_host=host,
                renderer=renderer,
            )
            metadata["semantic_unit_fold"] = projected_fold

        if needs_host and todo_id and conflict_reason is None:
            anchor_step_raw = fold_cfg.get("anchor_step_index")
            anchors_map = _as_dict(state.get("anchors"))
            baselines_map = _as_dict(state.get("anchor_baselines"))
            next_step_guess = (
                int(anchor_step_raw)
                if isinstance(anchor_step_raw, int) and not isinstance(anchor_step_raw, bool) and anchor_step_raw >= 0
                else len(anchors_map) + 1
            )
            anchor_digest = compute_turn_parent_prefix_digest(
                updated_request,
                goal_id=goal_id,
                agent_id=agent_id,
                context_epoch=context_epoch,
                fold_cfg=fold_cfg,
                ignore_exploratory_todo_id=todo_id,
            )
            anchor = record_semantic_unit_anchor(
                todo_id=todo_id,
                turn_instance_id=turn_instance_id,
                anchor_step_index=next_step_guess,
                prefix_digest=anchor_digest,
                context_epoch=context_epoch,
                goal_id=goal_id,
                agent_id=agent_id,
            )
            inline_part = partition_semantic_unit_exploratory(request=updated_request, todo_id=todo_id)
            inline_exp_text = inline_part.get("baseline_inline_text")
            if isinstance(inline_exp_text, str) and inline_exp_text:
                baselines_map[todo_id] = inline_exp_text
                state["anchor_baselines"] = baselines_map
            anchors_map[todo_id] = anchor
            state["anchors"] = anchors_map
            _save_store_state(file_path, sqlite_path, scope_key, state)
            metadata["semantic_unit_anchor"] = anchor
            _sync_codex_context_if_configured(
                plan=plan,
                fold_cfg=fold_cfg,
                event_fields={"semantic_unit_anchor": anchor},
            )
    return metadata or None, updated_request


def _write_immutable_completion_source_file(
    goal_state_root: Path,
    *,
    turn_key: str,
    completion_record: Mapping[str, object],
) -> dict[str, str]:
    receipts_dir = goal_state_root / "semantic_unit_fold" / "receipts"
    receipts_dir.mkdir(parents=True, exist_ok=True)
    receipt_path = receipts_dir / f"{_sha256_text(turn_key)}.json"
    if not receipt_path.exists():
        tmp = receipt_path.with_name(f".{receipt_path.name}.tmp.{os.getpid()}")
        tmp.write_text(json.dumps(dict(completion_record), ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, receipt_path)
    return {"path": str(receipt_path), "sha256": hashlib.sha256(receipt_path.read_bytes()).hexdigest()}


def commit_turn_semantic_unit_fold_after_settlement(
    *,
    settled: Mapping[str, object],
    result: Mapping[str, object] | None,
    journal: dict[str, object] | None,
    plan: Mapping[str, object],
    journal_path: Path,
    goal_id: str,
    agent_id: str,
    turn_key: str,
    settlement_lineage: Mapping[str, object] | None,
    options: Mapping[str, object],
) -> dict[str, object] | None:
    """Commit Todo FoldToReceipt only after real Todo completion settlement succeeds cleanly."""
    fold_cfg = extract_semantic_unit_fold_option(options)
    if fold_cfg is None:
        return None
    if not (
        settled.get("ok") is True
        and settled.get("status") in {"committed", "scheduler_action_required"}
        and isinstance(result, Mapping)
        and result.get("result_kind") == "validated_completion"
        and isinstance(journal, dict)
        and isinstance(journal.get("writeback"), Mapping)
        and _as_dict(journal.get("writeback")).get("ok") is True
        and _as_dict(settled.get("effects")).get("quota_spent") is True
        and not journal.get("host_recovery")
        and not journal.get("host_failure")
    ):
        return None

    scope = resolve_semantic_unit_turn_scope(
        plan=dict(plan),
        request=_as_dict(journal.get("request")),
        settlement_lineage=dict(settlement_lineage) if isinstance(settlement_lineage, Mapping) else {},
        goal_id=goal_id,
        agent_id=agent_id,
        turn_key=turn_key,
        fold_cfg=fold_cfg,
        journal=dict(journal),
        result=dict(result),
    )
    todo_id = str(scope["todo_id"])
    if not todo_id:
        return None
    turn_instance_id = str(scope["turn_instance_id"])
    context_epoch = str(scope["context_epoch"])
    scope_key = str(scope["scope_key"])
    replay_key = str(scope["replay_key"])
    goal_state_root = journal_path.parent.parent
    file_path, sqlite_path = _store_paths(goal_state_root, scope_key)

    journal_anchor = _as_dict(journal.get("semantic_unit_anchor"))
    if journal_anchor and journal_anchor.get("context_epoch") != context_epoch:
        return None
    with exclusive_file_lock(file_path, operation="semantic_unit_settle"):
        state, store_conflict = _read_store_state(file_path, sqlite_path, scope_key)
        if store_conflict:
            return None
        folds_map = _as_dict(state.get("folds"))
        fold_anchors_map = _as_dict(state.get("fold_anchors"))
        anchors_map = _as_dict(state.get("anchors"))
        baselines_map = _as_dict(state.get("anchor_baselines"))
        raw_vg = fold_cfg.get("verifier_gate")
        verifier_gate_enabled = raw_vg is True or (
            isinstance(raw_vg, Mapping) and raw_vg.get("enabled") is True
        )
        cached_fold = folds_map.get(replay_key)
        had_cached_replay = isinstance(cached_fold, Mapping)
        if isinstance(cached_fold, Mapping) and _fold_basis_conflict(cached_fold, context_epoch):
            return None
        anchor = (
            _as_dict(anchors_map.get(todo_id))
            if isinstance(anchors_map.get(todo_id), Mapping)
            else (
                _as_dict(fold_anchors_map.get(replay_key))
                if verifier_gate_enabled and had_cached_replay and isinstance(fold_anchors_map.get(replay_key), Mapping)
                else (
                    _as_dict(fold_cfg.get("anchor"))
                    if verifier_gate_enabled and isinstance(fold_cfg.get("anchor"), Mapping)
                    else None
                )
            )
        )
        if (
            had_cached_replay
            and isinstance(cached_fold, Mapping)
            and replayed_fold_satisfies_verifier_gate(
                cached_fold,
                fold_cfg,
                anchor=anchor,
                todo_id=todo_id,
                context_epoch=context_epoch,
                goal_id=goal_id,
            )
        ):
            return {**_as_dict(cached_fold), "replayed": True, "executed": False}

        if anchor is None and not had_cached_replay:
            return None
        explicit_source = fold_cfg.get("source_ref")
        source_ref = (
            {str(k): str(v) for k, v in explicit_source.items()}
            if isinstance(explicit_source, Mapping)
            and isinstance(explicit_source.get("path"), str)
            and isinstance(explicit_source.get("sha256"), str)
            else _write_immutable_completion_source_file(
                goal_state_root,
                turn_key=turn_key,
                completion_record=_as_dict(scope.get("completion_record")),
            )
        )
        recorded_baseline = baselines_map.get(todo_id)
        settlement_prep = build_settlement_fold_eval_request(
            fold_cfg=fold_cfg,
            plan=dict(plan),
            result=dict(result),
            journal=dict(journal),
            anchor=anchor,
            source_ref=source_ref,
            goal_id=goal_id,
            agent_id=agent_id,
            todo_id=todo_id,
            turn_instance_id=turn_instance_id,
            context_epoch=context_epoch,
            receipt_id=str(scope["receipt_id"]),
            completion_record=_as_dict(scope.get("completion_record")),
            recorded_baseline=recorded_baseline,
            host_id=options.get("host"),
        )
        fold_eval_req = _as_dict(settlement_prep["fold_eval_req"])
        quiescent = settlement_prep.get("quiescent") is True
        covered_digests = settlement_prep.get("covered_exploratory_digests")

        # Native provenance belongs to the successful host attempt. A configured
        # verifier anchor (or a host result field) is never a thread/revert grant.
        if anchor is not None:
            anchor.pop("native_revert", None)
            proof = journal.get("native_revert_anchor")
            completion = _as_dict(_as_dict(journal.get("writeback")).get("completion"))
            if ("source_ref" not in fold_cfg and "completion_receipt" not in fold_cfg
                    and isinstance(proof, Mapping) and anchor == journal.get("semantic_unit_anchor")
                    and anchor == anchors_map.get(todo_id) and completion.get("todo_id") == todo_id):
                anchor["native_revert"] = dict(proof)
        outcome = _evaluate_semantic_unit_fold(
            fold_req=fold_eval_req,
            anchor=anchor,
            todo_id=todo_id,
            turn_instance_id=turn_instance_id,
            context_epoch=context_epoch,
            quiescent=quiescent,
            cwd=fold_cfg.get("cwd") or _as_dict(plan.get("session")).get("cwd"),
            token_counter=None,
        )
        if outcome.get("operator") == "FoldToReceipt":
            outcome = {**outcome, "covered_exploratory_digests": covered_digests}
        state["latest_committed_fold"] = outcome
        if outcome.get("operator") == "FoldToReceipt":
            folds_map[replay_key] = outcome
            state["folds"] = folds_map
            outcome_vg = outcome.get("verifier_gate")
            if (
                verifier_gate_enabled
                and anchor is not None
                and isinstance(outcome_vg, Mapping)
                and outcome_vg.get("action") == "FoldToReceipt"
            ):
                fold_anchors_map[replay_key] = anchor
                state["fold_anchors"] = fold_anchors_map
            elif replay_key in fold_anchors_map:
                fold_anchors_map.pop(replay_key, None)
                if fold_anchors_map:
                    state["fold_anchors"] = fold_anchors_map
                else:
                    state.pop("fold_anchors", None)
            anchors_map.pop(todo_id, None)
            baselines_map.pop(todo_id, None)
            state["anchors"] = anchors_map
            state["anchor_baselines"] = baselines_map
            _sync_codex_context_if_configured(
                plan=plan,
                fold_cfg=fold_cfg,
                event_fields={
                    "semantic_unit_fold": {
                        **fold_eval_req,
                        "anchor": anchor,
                        "obs_next_cmd": outcome.get("obs_next_cmd"),
                    }
                },
            )
        elif had_cached_replay:
            folds_map.pop(replay_key, None)
            state["folds"] = folds_map
            if replay_key in fold_anchors_map:
                fold_anchors_map.pop(replay_key, None)
                if fold_anchors_map:
                    state["fold_anchors"] = fold_anchors_map
                else:
                    state.pop("fold_anchors", None)
            _sync_codex_context_if_configured(
                plan=plan,
                fold_cfg=fold_cfg,
                event_fields={
                    "semantic_unit_fold": {
                        **fold_eval_req,
                        "anchor": anchor,
                        "obs_next_cmd": outcome.get("obs_next_cmd"),
                    }
                },
            )
        _save_store_state(file_path, sqlite_path, scope_key, state)
        return outcome
