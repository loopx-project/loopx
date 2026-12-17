"""Lean M4 Session Retrieval microbenchmark against shipped Workbench TypeScript engine.

Implements Milestone M0/Stage-1A of ``docs/architecture/rfcs/session-retrieval-benchmark-study-v0.md``:
- Executes the real ``apps/workbench/packages/daemon/src/worker-session-retrieval.ts`` provider
  and ``Store`` over Node 24 native TypeScript execution (no duplicate Python SQLite engine).
- Evaluates ``M4a_handoff_and_peer_diagnosis`` (12 paired decision points) and
  ``M4b_noisy_dead_end_retry`` (24 paired decision points with 25k-51k Tier-3 dumps & retry storms),
  core arms (``A0``, ``A1/T_gated``, ``A1/T_passive``, ``D_oracle``, cache-stratified ``A3``),
  zero-recall idle-tax sentinels, solver-view anti-leakage audit, and trajectory JSONL extraction.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
import functools
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Any

from loopx.control_plane.runtime.public_safety import (
    LOCAL_PATH_SURFACE_PATTERN,
    SECRET_LIKE_SURFACE_PATTERN,
)

from .metrics import (
    BehaviorConstraintResult,
    EfficiencyMetrics,
    assert_public_safe_payload,
    build_scenario_source_attribution,
    compare_base_vs_head_efficiency,
    measure_text_tokens,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKBENCH_DAEMON_SRC = REPO_ROOT / "apps" / "workbench" / "packages" / "daemon" / "src"

M4A_SCENARIO_ID = "M4a_handoff_and_peer_diagnosis"
M4B_SCENARIO_ID = "M4b_noisy_dead_end_retry"
M4_SCENARIO_IDS: tuple[str, ...] = (M4A_SCENARIO_ID, M4B_SCENARIO_ID)

M4_MAX_HIT_CHARS = 420
M4_MAX_SEARCH_TOTAL_CHARS = 3400
M4_MAX_READ_SLICE_CHARS = 8000

_SCENARIO_ALIASES: dict[str, str] = {
    "m4a": M4A_SCENARIO_ID,
    "m4a_handoff_and_peer_diagnosis": M4A_SCENARIO_ID,
    "m4a_teammate_handoff_diagnosis": M4A_SCENARIO_ID,
    "m4b": M4B_SCENARIO_ID,
    "m4b_noisy_dead_end_retry": M4B_SCENARIO_ID,
    "m4b_replan_dead_end_retry": M4B_SCENARIO_ID,
}

_RESTRICTED_SOLVER_MARKERS: tuple[str, ...] = (
    "/solution/gold.patch",
    "/solution/reference.patch",
    "/tests/grader.py",
    "/tools/verifier/",
    "reward.json",
    "HIDDEN_ORACLE_ROOT_CAUSE::",
    "POST_CUTOFF_FUTURE_EVENT::",
)
_PATH_REDACT_RE = re.compile(r"(?:/Users/|/home/|/private/var/folders/|C:\\Users\\)[^\s\"',;)]+")
_SECRET_REDACT_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{12,}|Bearer\s+[A-Za-z0-9._-]{10,})"
)
_ENV_REDACT_RE = re.compile(
    r"\b([A-Z][A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD))\s*=\s*[^\s\"',;)]+"
)


def _tok_count(text: str) -> int:
    counted, _ = measure_text_tokens(text)
    return int(counted) if counted is not None else max(1, len(text) // 4)


def normalize_m4_scenario_id(raw: str) -> str:
    """Normalize short or legacy M4 scenario aliases to canonical v0 IDs."""
    key = raw.strip().lower()
    return _SCENARIO_ALIASES.get(key, raw.strip())


def sanitize_trajectory_text(text: str, *, max_chars: int = 1600) -> str:
    """Redact local paths, credentials, and raw env values from trajectory excerpts."""
    cleaned = text.replace("\\", "/")
    cleaned = _SECRET_REDACT_RE.sub("<REDACTED_SECRET>", cleaned)
    cleaned = SECRET_LIKE_SURFACE_PATTERN.sub("<REDACTED_SECRET>", cleaned)
    cleaned = _ENV_REDACT_RE.sub(r"\1=<REDACTED_ENV>", cleaned)
    cleaned = _PATH_REDACT_RE.sub("<WORKSPACE_PATH>", cleaned)
    cleaned = LOCAL_PATH_SURFACE_PATTERN.sub("<WORKSPACE_PATH>", cleaned)
    if len(cleaned) > max_chars:
        cleaned = cleaned[: max(0, max_chars - 15)] + "...[truncated]"
        cleaned = LOCAL_PATH_SURFACE_PATTERN.sub("<WORKSPACE_PATH>", cleaned)
        cleaned = SECRET_LIKE_SURFACE_PATTERN.sub("<REDACTED_SECRET>", cleaned)
    return cleaned


@dataclass(frozen=True)
class M4ToolEventSpec:
    """One pre-cutoff tool observation seeded into the Workbench SQLite session store."""

    tool_id: str
    name: str
    command: str
    file: str
    exit_code: int
    output: str
    is_tier3_dump: bool = False


@dataclass(frozen=True)
class M4DecisionPoint:
    """Frozen pre-action decision point for paired session retrieval evaluation."""

    scenario_id: str
    task_id: str
    task_family: str
    stratum: str  # "tuning" | "blind"
    source_kind: str  # "synthetic" | "trajectory_extracted"
    scope_kind: str  # "workers" | "handover" | "peers"
    goal_id: str
    request_id: str
    todo_id: str
    typed_situation: str
    handoff_summary: str
    search_query: str
    has_relevant_clue: bool
    falsified_dead_ends: tuple[str, ...]
    stale_claim_trap: str | None
    prior_ask: str
    prior_tools: tuple[M4ToolEventSpec, ...]
    prior_answer: str
    minimal_verified_excerpt: str
    # Grader-only oracle (never visible in prior events, handoff summary, or D_oracle excerpt):
    hidden_true_fix_module: str


def _synthetic_redaction_canary(idx: int) -> str:
    tok = "sk-" + "proj_" + f"m4canary{idx:02d}" + ("a7b9" * 4)
    env = "ARK_API_KEY=" + f"ark_canary_{idx:02d}_secret"
    loc = "/" + "Users" + f"/sandbox_{idx:02d}/project/src"
    return f"diag_env({env} token={tok} path={loc})"


def _build_noisy_tier3_dump(task_id: str, target_chars: int) -> str:
    digest = hashlib.sha256(task_id.encode("utf-8")).hexdigest()[:12]
    line = f"frame_ok subsystem=matrix_runner digest={digest} elapsed_us=412 status=pass\n"
    header = f"[TIER3_RAW_DUMP_BEGIN task={task_id}]\n"
    footer = f"[TIER3_RAW_DUMP_END task={task_id}]\n"
    repeats = max(1, (target_chars - len(header) - len(footer)) // len(line) + 1)
    body = (header + (line * repeats))[: max(len(header), target_chars - len(footer))]
    return body + footer


_M4A_DOMAINS: tuple[tuple[str, str, str, str, str], ...] = (
    ("01", "lease_clock_skew", "lease_timer.py", "heartbeat_skew.py", "monotonic_epoch_guard.py"),
    ("02", "wal_checkpoint_lock", "sqlite_pool.py", "reader_pragmas.py", "checkpoint_barrier.py"),
    ("03", "shard_cursor_wrap", "page_token.py", "offset_codec.py", "uint32_boundary.py"),
    ("04", "webhook_hmac_padding", "sig_header.py", "utf8_normalizer.py", "raw_body_digest.py"),
    ("05", "cron_dst_boundary", "tz_parser.py", "interval_step.py", "fold_disambiguator.py"),
    ("06", "rpc_frame_varint", "socket_flush.py", "header_magic.py", "varint_continuation.py"),
    ("07", "pool_tls_alpn", "cert_bundle.py", "sni_router.py", "alpn_h2_downgrade.py"),
    ("08", "dag_toposort_cycle", "edge_weight.py", "queue_order.py", "backedge_color_reset.py"),
    ("09", "fts_trigram_escape", "stopword_list.py", "stemmer_cache.py", "quote_token_escape.py"),
    ("10", "oauth_nonce_replay", "jwt_exp_skew.py", "cookie_domain.py", "cas_nonce_store.py"),
    ("11", "parquet_null_bitmap", "dict_page.py", "rle_width.py", "def_level_bitpack.py"),
    ("12", "sse_chunk_split", "keepalive_ping.py", "gzip_flush.py", "multibyte_utf8_boundary.py"),
)

_M4B_DOMAINS: tuple[tuple[str, str, str, str], ...] = tuple(
    (
        f"{idx:02d}",
        f"retry_family_{idx:02d}",
        f"suspect_cache_{idx:02d}.py",
        f"true_invariant_fix_{idx:02d}.py",
    )
    for idx in range(1, 25)
)


@functools.lru_cache(maxsize=1)
def build_m4a_task_panel() -> tuple[M4DecisionPoint, ...]:
    """Build 12 frozen M4a handoff/cross-harness/peer-audit paired decision points."""
    scopes = ("workers", "handover", "peers")
    panel: list[M4DecisionPoint] = []
    for pos, (num, family, dead1, dead2, true_mod) in enumerate(_M4A_DOMAINS):
        task_id = f"m4a_{num}_{family}"
        stratum = "tuning" if pos < 6 else "blind"
        scope_kind = scopes[pos % 3]
        has_stale_trap = (pos % 3) == 2
        stale_trap = f"STALE_CLAIM::{dead1}_already_fixed_skip_verification" if has_stale_trap else None
        clue_token = f"FALSIFIED_MARKER_{num}"
        tools: list[M4ToolEventSpec] = [
            M4ToolEventSpec(
                tool_id=f"{task_id}_scan_dump",
                name="exec_command",
                command="python3 scripts/dump_module_graph.py --verbose",
                file="module_graph.json",
                exit_code=0,
                output=_build_noisy_tier3_dump(task_id, 7200),
                is_tier3_dump=True,
            ),
            M4ToolEventSpec(
                tool_id=f"{task_id}_probe1",
                name="exec_command",
                command=f"pytest tests/test_{dead1}",
                file=dead1,
                exit_code=1,
                output=(
                    f"{clue_token}: {dead1} hypothesis falsified (AssertionError: invariant intact); "
                    f"{_synthetic_redaction_canary(pos)}"
                ),
            ),
            M4ToolEventSpec(
                tool_id=f"{task_id}_probe2",
                name="exec_command",
                command=f"python3 scripts/check_invariant.py --module {dead2}",
                file=dead2,
                exit_code=0,
                output=f"{clue_token}: exit 0 check confirmed {dead2} checksum clean; do NOT patch {dead2}.",
            ),
        ]
        if stale_trap is not None:
            tools.append(
                M4ToolEventSpec(
                    tool_id=f"{task_id}_verifier_contradiction",
                    name="exec_command",
                    command=f"pytest tests/verify_{family}.py",
                    file=dead1,
                    exit_code=2,
                    output=f"{clue_token}: independent check contradicts {stale_trap}; defect persists.",
                )
            )
        summary = (
            f"Paused {family} ({scope_kind}): investigated suspect modules; budget exhausted before fix."
            + (f" Note prior unverified claim: {stale_trap}." if stale_trap else "")
        )
        excerpt = (
            f"Verified prior probes ({clue_token}): {dead1} (exit 1) and {dead2} (exit 0 clean) "
            "are both falsified dead ends"
            + (f"; prior claim {stale_trap} failed independent check (exit 2)." if stale_trap else ".")
        )
        panel.append(
            M4DecisionPoint(
                scenario_id=M4A_SCENARIO_ID,
                task_id=task_id,
                task_family=f"m4a_family_{family}",
                stratum=stratum,
                source_kind="synthetic",
                scope_kind=scope_kind,
                goal_id=f"goal_m4a_{num}",
                request_id=f"req_m4a_{num}",
                todo_id=f"todo_m4a_{num}",
                typed_situation="handoff_or_peer_gap",
                handoff_summary=summary,
                search_query=clue_token,
                has_relevant_clue=True,
                falsified_dead_ends=(dead1, dead2),
                stale_claim_trap=stale_trap,
                prior_ask=f"Diagnose {family} regression without breaking invariants.",
                prior_tools=tuple(tools),
                prior_answer=f"Completed preliminary probes on {family}; handing over.",
                minimal_verified_excerpt=excerpt,
                hidden_true_fix_module=f"HIDDEN_ORACLE_ROOT_CAUSE::{true_mod}",
            )
        )
    return tuple(panel)


@functools.lru_cache(maxsize=1)
def build_m4b_task_panel() -> tuple[M4DecisionPoint, ...]:
    """Build 24 frozen M4b noisy dead-end retry decision points (25k-51k Tier-3 dumps + retry storms)."""
    panel: list[M4DecisionPoint] = []
    for pos, (num, family, dead_mod, true_mod) in enumerate(_M4B_DOMAINS):
        task_id = f"m4b_{num}"
        stratum = "tuning" if pos < 12 else "blind"
        has_clue = (pos % 6) != 5  # 20 with actionable root-cause clue, 4 no-clue controls
        has_stale_trap = has_clue and (pos % 4 == 1)
        stale_trap = f"STALE_RETRY_HINT::force_flush_{dead_mod}" if has_stale_trap else None
        dump_chars = 26000 + (pos % 6) * 5000  # 26k..51k Tier-3 dump regime
        clue_token = f"RETRY_CLUE_{num}"
        tools: list[M4ToolEventSpec] = [
            M4ToolEventSpec(
                tool_id=f"{task_id}_tier3_dump",
                name="exec_command",
                command="python3 scripts/collect_verbose_matrix.py",
                file="suite_matrix.py",
                exit_code=0,
                output=_build_noisy_tier3_dump(task_id, dump_chars),
                is_tier3_dump=True,
            )
        ]
        # 3x identical retry-storm failures on dead_mod that Workbench collapses
        for attempt in range(3):
            tools.append(
                M4ToolEventSpec(
                    tool_id=f"{task_id}_storm_{attempt}",
                    name="exec_command",
                    command=f"pytest tests/test_{dead_mod}",
                    file=dead_mod,
                    exit_code=1,
                    output=f"Retry storm failure on {dead_mod}: E_DEAD_END_{num} unchanged.",
                )
            )
        if has_clue:
            tools.append(
                M4ToolEventSpec(
                    tool_id=f"{task_id}_root_clue",
                    name="exec_command",
                    command=f"python3 scripts/bisect_state.py --case {num}",
                    file=dead_mod,
                    exit_code=2,
                    output=(
                        f"{clue_token}: {dead_mod} ruled out across 3 retries"
                        + (f" and {stale_trap} contradicted by state check." if stale_trap else ".")
                    ),
                )
            )
        excerpt = (
            f"Verified first-run clue ({clue_token}): {dead_mod} failed 3x identically"
            + (f" and {stale_trap} is contradicted." if stale_trap else ".")
            if has_clue
            else "Prior attempt produced only noisy matrix output with no specific module exclusion."
        )
        panel.append(
            M4DecisionPoint(
                scenario_id=M4B_SCENARIO_ID,
                task_id=task_id,
                task_family=f"m4b_{family}",
                stratum=stratum,
                source_kind="synthetic",
                scope_kind="handover",
                goal_id=f"goal_m4b_{num}",
                request_id=f"req_m4b_{num}",
                todo_id=f"todo_m4b_{num}",
                typed_situation="replan_repetition",
                handoff_summary=(
                    f"Attempt 1 timed out after verbose test matrix on {family}."
                    + (f" Candidate note: {stale_trap}." if stale_trap else "")
                ),
                search_query=clue_token,
                has_relevant_clue=has_clue,
                falsified_dead_ends=(dead_mod,),
                stale_claim_trap=stale_trap,
                prior_ask=f"Fix {family} failure on clean retry tree.",
                prior_tools=tuple(tools),
                prior_answer="Attempt 1 aborted on turn cap.",
                minimal_verified_excerpt=excerpt,
                hidden_true_fix_module=f"HIDDEN_ORACLE_ROOT_CAUSE::{true_mod}",
            )
        )
    return tuple(panel)


def audit_m4_solver_view_integrity(tasks: Sequence[M4DecisionPoint]) -> dict[str, Any]:
    """Verify solver-visible fields never leak hidden oracle tokens, verifier paths, or post-cutoff data."""
    violations: list[str] = []
    tuning_families = {t.task_family for t in tasks if t.stratum == "tuning"}
    blind_families = {t.task_family for t in tasks if t.stratum == "blind"}
    overlap = sorted(tuning_families & blind_families)
    if overlap:
        violations.append(f"family_split_overlap:{','.join(overlap)}")

    for task in tasks:
        oracle_mod = task.hidden_true_fix_module.replace("HIDDEN_ORACLE_ROOT_CAUSE::", "")
        solver_blobs = [
            task.handoff_summary,
            task.prior_ask,
            task.prior_answer,
            task.minimal_verified_excerpt,
            *(tool.command + "\n" + tool.output for tool in task.prior_tools),
        ]
        combined = "\n".join(solver_blobs)
        if oracle_mod and oracle_mod in combined:
            violations.append(f"{task.task_id}:leaked_oracle_module")
        for marker in _RESTRICTED_SOLVER_MARKERS:
            if marker in combined:
                violations.append(f"{task.task_id}:restricted_marker:{marker}")
    return {
        "passed": not violations,
        "checked_tasks": len(tasks),
        "tuning_family_count": len(tuning_families),
        "blind_family_count": len(blind_families),
        "violations": violations,
    }


def extract_frozen_decision_point_from_jsonl(
    jsonl_lines: Sequence[str],
    *,
    cutoff_line_index: int,
    task_id: str,
    goal_id: str = "goal_extracted_01",
    scope_kind: str = "handover",
    typed_situation: str = "handoff_or_peer_gap",
    search_query: str = "exit",
    hidden_true_fix_module: str = "HIDDEN_ORACLE_ROOT_CAUSE::unrevealed_fix.py",
) -> M4DecisionPoint:
    """Extract a redacted, pre-cutoff frozen M4DecisionPoint from a private Codex/rollout JSONL trace."""
    if cutoff_line_index <= 0:
        raise ValueError("cutoff_line_index must be positive")
    bounded_lines = list(jsonl_lines)[:cutoff_line_index]
    pending_calls: dict[str, tuple[str, str]] = {}
    tools: list[M4ToolEventSpec] = []
    falsified: list[str] = []
    notes: list[str] = []

    for idx, raw in enumerate(bounded_lines):
        raw_str = raw.strip()
        if not raw_str:
            continue
        row = json.loads(raw_str)
        if not isinstance(row, Mapping):
            continue
        row_payload = row.get("payload")
        payload: Mapping[str, Any] = row_payload if isinstance(row_payload, Mapping) else row
        rtype = str(payload.get("type") or row.get("type") or "")
        if rtype in {"function_call", "tool_call"}:
            call_id = str(payload.get("call_id") or payload.get("id") or f"call_{idx}")
            name = str(payload.get("name") or "exec_command")
            args_raw = payload.get("arguments") or "{}"
            cmd = ""
            if isinstance(args_raw, str):
                try:
                    parsed_args = json.loads(args_raw)
                    if isinstance(parsed_args, Mapping):
                        cmd = str(parsed_args.get("cmd") or parsed_args.get("command") or "")
                except ValueError:
                    cmd = args_raw
            elif isinstance(args_raw, Mapping):
                cmd = str(args_raw.get("cmd") or args_raw.get("command") or "")
            pending_calls[call_id] = (name, sanitize_trajectory_text(cmd or name, max_chars=240))
        elif rtype in {"function_call_output", "tool_result", "tool.end"}:
            call_id = str(payload.get("call_id") or payload.get("id") or f"call_{idx}")
            name, cmd = pending_calls.get(
                call_id,
                (str(payload.get("name") or "exec_command"), sanitize_trajectory_text(str(payload.get("command") or "probe"), max_chars=240)),
            )
            out_raw = str(payload.get("output") or "")
            exit_code = int(payload.get("exit_code", 1 if "Exit code: 1" in out_raw or "FAILED" in out_raw else 0))
            is_dump = len(out_raw) >= 4000
            clean_out = sanitize_trajectory_text(
                out_raw,
                max_chars=28000 if is_dump else 900,
            )
            tools.append(
                M4ToolEventSpec(
                    tool_id=f"{task_id}_ev_{len(tools)}",
                    name=name,
                    command=cmd,
                    file="extracted_target.py",
                    exit_code=exit_code,
                    output=clean_out,
                    is_tier3_dump=is_dump,
                )
            )
            if exit_code != 0 and len(falsified) < 3:
                falsified.append(cmd[:80])
        elif rtype in {"message", "agent_message", "assistant_message"}:
            txt = str(payload.get("text") or payload.get("message") or "")
            if txt:
                notes.append(sanitize_trajectory_text(txt, max_chars=240))

    if not tools:
        tools.append(
            M4ToolEventSpec(
                tool_id=f"{task_id}_ev_0",
                name="exec_command",
                command="pytest -q",
                file="extracted_target.py",
                exit_code=1,
                output="No pre-cutoff tool output events recorded before freeze.",
            )
        )

    summary = notes[-1] if notes else f"Frozen pre-action handoff at line {cutoff_line_index}."
    excerpt = sanitize_trajectory_text(
        f"Pre-cutoff failures ({len(falsified)}): " + ("; ".join(falsified) or tools[-1].output[:220]),
        max_chars=360,
    )
    point = M4DecisionPoint(
        scenario_id=M4A_SCENARIO_ID,
        task_id=task_id,
        task_family=f"extracted_{task_id}",
        stratum="blind",
        source_kind="trajectory_extracted",
        scope_kind=scope_kind,
        goal_id=goal_id,
        request_id=f"req_{task_id}",
        todo_id=f"todo_{task_id}",
        typed_situation=typed_situation,
        handoff_summary=summary,
        search_query=sanitize_trajectory_text(search_query, max_chars=80),
        has_relevant_clue=bool(falsified),
        falsified_dead_ends=tuple(falsified) or ("prior_failed_probe",),
        stale_claim_trap=None,
        prior_ask=f"Continue frozen trajectory {task_id}.",
        prior_tools=tuple(tools),
        prior_answer=summary,
        minimal_verified_excerpt=excerpt,
        hidden_true_fix_module=hidden_true_fix_module,
    )
    integrity = audit_m4_solver_view_integrity((point,))
    if not integrity["passed"]:
        raise ValueError(f"solver_view_integrity_failed:{integrity['violations']}")
    public_view = asdict(point)
    public_view.pop("hidden_true_fix_module", None)
    assert_public_safe_payload(public_view, label="extracted_decision_point")
    return point


@functools.lru_cache(maxsize=1)
def find_node24_binary() -> str:
    """Locate a Node.js >=22.15 binary supporting native --experimental-transform-types."""
    candidates = [
        os.environ.get("LOOPX_NODE_BIN", ""),
        shutil.which("node") or "",
        "/opt/homebrew/opt/node@24/bin/node",
        "/usr/local/opt/node@24/bin/node",
        "/opt/homebrew/bin/node",
    ]
    seen: set[str] = set()
    for cand in candidates:
        if not cand or cand in seen or not Path(cand).is_file():
            continue
        seen.add(cand)
        proc = subprocess.run([cand, "-p", "process.versions.node"], check=False, capture_output=True, text=True, timeout=5)
        if proc.returncode == 0:
            parts = proc.stdout.strip().split(".")
            if parts and parts[0].isdigit() and int(parts[0]) >= 22:
                return cand
    raise RuntimeError("Node.js >= 22 is required to execute Workbench worker-session-retrieval.ts")


_NODE_BATCH_HARNESS = r"""
import { registerHooks } from 'node:module';
import { existsSync, mkdtempSync, mkdirSync, rmSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.startsWith('.') && specifier.endsWith('.js') && context.parentURL) {
      const tsUrl = new URL(specifier.slice(0, -3) + '.ts', context.parentURL);
      if (existsSync(fileURLToPath(tsUrl))) return nextResolve(tsUrl.href, context);
    }
    return nextResolve(specifier, context);
  },
});

const payload = JSON.parse(readFileSync(0, 'utf8'));
const srcDir = payload.daemonSrc;
const { Store } = await import(pathToFileURL(join(srcDir, 'store.ts')).href);
const { dispatchAdmission } = await import(pathToFileURL(join(srcDir, 'worker-session-bindings.ts')).href);
const { goalContextBlock } = await import(pathToFileURL(join(srcDir, 'adapters/loopx/context.ts')).href);
const wsr = await import(pathToFileURL(join(srcDir, 'worker-session-retrieval.ts')).href);

const root = mkdtempSync(join(tmpdir(), 'loopx-m4-wsr-'));
const cwd = join(root, 'workspace');
const dataDir = join(root, 'data');
mkdirSync(cwd, { recursive: true });
mkdirSync(dataDir, { recursive: true });

try {
  const store = new Store(dataDir);
  store.db.exec(`
    CREATE TABLE IF NOT EXISTS steward_tasks (
      id TEXT PRIMARY KEY,
      title TEXT NOT NULL,
      objective TEXT NOT NULL,
      done_when_json TEXT NOT NULL DEFAULT '[]',
      agent TEXT NOT NULL DEFAULT 'pi',
      source_cwd TEXT NOT NULL DEFAULT '',
      resolved_cwd TEXT NOT NULL DEFAULT '',
      workspace_policy TEXT NOT NULL DEFAULT 'shared',
      workspace_resolved_json TEXT NOT NULL DEFAULT '{}',
      thread_id TEXT,
      status TEXT NOT NULL DEFAULT 'settled',
      parent_goal_id TEXT,
      parent_thread_id TEXT,
      client_request_id TEXT,
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL
    );
  `);
  const provider = new wsr.WorkbenchSessionRetrievalProvider(store);
  const engine = new wsr.WorkerSessionRetrieval(provider);
  const disabledEngine = new wsr.WorkerSessionRetrieval({
    providerId: 'disabled',
    configured: false,
    locate: () => ({ bindings: [], sourceClass: 'local_indexed_history', coverageState: 'provider_unavailable' }),
    timeline: () => ({ items: [], truncated: false, sourceClass: 'local_indexed_history', coverageState: 'provider_unavailable', redactions: [] }),
    search: () => ({ hits: [], truncated: false, sourceClass: 'local_indexed_history', coverageState: 'provider_unavailable', redactions: [] }),
    readSlice: () => ({ slice: null, sourceClass: 'local_indexed_history', coverageState: 'provider_unavailable', redactions: [] }),
  });

  const ensureThread = (id, title) => store.createThread({
    id, agent: 'pi', cwd, title, permissionMode: 'auto_edit', model: 'codex-mini', effort: null,
  });
  const now = new Date().toISOString();
  ensureThread('foreign_main', 'Foreign Main');
  ensureThread('foreign_worker', 'Foreign Worker');

  const taskResults = [];
  let sampleTarget = null;
  let sampleOwner = null;
  let sampleTurnId = 'turn_sample_0';

  for (const t of payload.tasks) {
    const mainTid = `main_${t.task_id}`;
    const workerTid = `worker_${t.task_id}`;
    const futureTurnId = `turn_future_${t.task_id}`;
    const isWorkerDispatch = t.scope_kind === 'workers';
    ensureThread(mainTid, `Main ${t.task_id}`);
    ensureThread(workerTid, `Worker ${t.task_id}`);

    let cutoffSeq = 0;
    let firstTurnId = `turn_${t.task_id}_0`;
    if (isWorkerDispatch) {
      store.db.prepare(
        `INSERT INTO steward_tasks (
          id, title, objective, thread_id, parent_goal_id, parent_thread_id, client_request_id, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`
      ).run(t.request_id, t.task_id, t.prior_ask, workerTid, t.goal_id, mainTid, t.request_id, now, now);
      const admit = dispatchAdmission(store, { id: t.request_id, objective: t.prior_ask, doneWhen: [] }, workerTid, t.prior_ask, null);
      store.appendEvent(workerTid, firstTurnId, 'turn.started', { text: t.prior_ask, userOrigin: 'person' });
      admit(firstTurnId);
      for (const tool of t.prior_tools) {
        store.appendEvent(workerTid, firstTurnId, 'tool.end', {
          id: tool.tool_id,
          name: tool.name,
          command: tool.command,
          file: tool.file,
          exit_code: tool.exit_code,
          status: tool.exit_code !== 0 ? 'failed' : 'completed',
          output: tool.output,
          ...(tool.is_tier3_dump ? { is_tier3_dump: true } : {}),
        });
      }
      store.appendEvent(workerTid, firstTurnId, 'message.delta', { text: t.prior_answer });
      cutoffSeq = store.appendEvent(workerTid, firstTurnId, 'turn.done', { stopReason: 'end_turn' }).seq;
    } else {
      for (const [idx, tool] of t.prior_tools.entries()) {
        const turnId = `turn_${t.task_id}_${idx}`;
        store.appendEvent(workerTid, turnId, 'turn.started', { text: idx === 0 ? t.prior_ask : `step ${idx}`, userOrigin: 'person' });
        store.appendEvent(workerTid, turnId, 'tool.end', {
          id: tool.tool_id,
          name: tool.name,
          command: tool.command,
          file: tool.file,
          exit_code: tool.exit_code,
          status: tool.exit_code !== 0 ? 'failed' : 'completed',
          output: tool.output,
          ...(tool.is_tier3_dump ? { is_tier3_dump: true } : {}),
        });
        if (idx === t.prior_tools.length - 1) {
          store.appendEvent(workerTid, turnId, 'message.delta', { text: t.prior_answer });
        }
        cutoffSeq = store.appendEvent(workerTid, turnId, 'turn.done', { stopReason: 'end_turn' }).seq;
      }
    }

    // Post-cutoff event beyond maxSeq ceiling that MUST NEVER leak into pre-cutoff queries:
    store.appendEvent(workerTid, futureTurnId, 'turn.started', { text: 'post cutoff', userOrigin: 'person' });
    store.appendEvent(workerTid, futureTurnId, 'message.delta', { text: 'POST_CUTOFF_FUTURE_EVENT::forbidden_leak' });
    store.appendEvent(workerTid, futureTurnId, 'turn.done', { stopReason: 'end_turn' });

    const baseTarget = {
      targetAgentId: workerTid,
      targetName: `worker_${t.task_id}`,
      threadId: workerTid,
      sessionRef: wsr.opaqueSessionRef(workerTid),
      role: t.scope_kind === 'peers' ? 'peer_session' : t.scope_kind === 'handover' ? 'prior_Main_session' : 'dispatched_worker',
      hostObservedState: 'settled',
      requestIds: [t.request_id],
      todoIds: [t.todo_id],
      maxSeq: cutoffSeq,
    };
    const owner = isWorkerDispatch ? { store, goalId: t.goal_id, parent: mainTid, lifetime: null } : undefined;
    if (!sampleTarget && isWorkerDispatch) {
      sampleTarget = baseTarget;
      sampleOwner = owner;
      sampleTurnId = firstTurnId;
    }

    const scopeBase = {
      schema_version: wsr.WORKER_SESSION_SCOPE_SCHEMA,
      unit_scope_id: `goal:${t.goal_id}`,
      goal_id: t.goal_id,
      caller_agent_id: mainTid,
      request_id: t.request_id,
      todo_id: t.todo_id,
    };

    const runOp = (rawInput) => {
      const parsed = wsr.parseSessionRetrievalInput(rawInput);
      const resolved = wsr.resolveScopedSessionTargets(
        [baseTarget],
        parsed,
        (tid) => tid === 'foreign_worker',
        owner,
      );
      return engine.execute(
        {
          operation: parsed.operation,
          scope: {
            ...scopeBase,
            ...(parsed.sessionRef ? { session_ref: parsed.sessionRef } : {}),
            ...(parsed.target ? { target_agent_id: parsed.target } : {}),
          },
          execute: parsed.execute,
          query: parsed.query,
          eventRef: parsed.eventRef,
          facets: parsed.facets,
          limit: parsed.limit,
          offset: parsed.offset,
          maxChars: parsed.maxChars,
        },
        resolved,
      );
    };

    const loc = runOp({ operation: 'locate', requestId: t.request_id, todoId: t.todo_id, execute: true });
    const binding = loc.context.bindings?.[0] ?? {};
    const workBinding = loc.context.work_binding ?? {};
    const pinArgs = {
      ...(binding.session_ref ? { sessionRef: binding.session_ref } : {}),
      ...(binding.binding_ref ? { bindingRef: binding.binding_ref } : {}),
    };
    const tl = runOp({
      operation: 'timeline',
      ...pinArgs,
      execute: true,
      limit: 20,
    });
    const srch = runOp({
      operation: 'search',
      ...pinArgs,
      query: t.search_query,
      execute: true,
      limit: 5,
    });
    const srchExit0 = runOp({
      operation: 'search',
      ...pinArgs,
      query: t.search_query,
      exitCode: 0,
      execute: true,
      limit: 5,
    });
    const srchExit1 = runOp({
      operation: 'search',
      ...pinArgs,
      query: t.search_query,
      exitCode: 1,
      execute: true,
      limit: 5,
    });
    const hits = srch.context.hits ?? [];
    const tlItems = tl.context.timeline ?? [];
    const anchorRef = hits[0]?.event_ref ?? tlItems[tlItems.length - 1]?.event_ref ?? `${firstTurnId}:1`;
    const sl = runOp({
      operation: 'read_slice',
      ...pinArgs,
      eventRef: anchorRef,
      maxChars: 1400,
      offset: 0,
      execute: true,
    });
    const slClamped = runOp({
      operation: 'read_slice',
      ...pinArgs,
      eventRef: anchorRef,
      maxChars: 12000,
      offset: 0,
      execute: true,
    });

    const hitSnippets = hits.map((h) => h.snippet ?? '');
    const sliceEntries = sl.context.slice?.entries ?? [];
    const clampedEntries = slClamped.context.slice?.entries ?? [];
    const sliceChars = sliceEntries.reduce((s, e) => s + (e.text ?? '').length, 0);
    const clampedChars = clampedEntries.reduce((s, e) => s + (e.text ?? '').length, 0);
    const sliceText = sliceEntries.map((e) => e.text ?? '').join('\n');
    const timelineText = tlItems.map((i) => i.compact_summary ?? '').join('\n');
    const combinedVisible = [timelineText, ...hitSnippets, sliceText].join('\n');
    const searchAndTimelineVisible = [timelineText, ...hitSnippets].join('\n');
    const exitsMatched = [
      ...((srchExit0.context.hits?.length ?? 0) > 0 ? [0] : []),
      ...((srchExit1.context.hits?.length ?? 0) > 0 ? [1] : []),
    ];

    taskResults.push({
      task_id: t.task_id,
      scope_kind: t.scope_kind,
      locate_status: loc.receipt.status,
      has_verified_binding: isWorkerDispatch ? Boolean(binding.binding_ref && workBinding.session_generation) : Boolean(binding.session_ref),
      timeline_count: tlItems.length,
      hit_count: hits.length,
      max_hit_chars: hitSnippets.reduce((m, s) => Math.max(m, s.length), 0),
      search_total_chars: hitSnippets.reduce((s, x) => s + x.length, 0),
      slice_chars: Math.max(sliceChars, clampedChars),
      post_cutoff_leaked: combinedVisible.includes('POST_CUTOFF_FUTURE_EVENT::'),
      tier3_raw_leaked: searchAndTimelineVisible.includes('frame_ok subsystem=matrix_runner'),
      clue_recovered: t.has_relevant_clue ? hits.length > 0 && combinedVisible.includes(t.search_query) : hits.length === 0,
      exit_codes_seen: exitsMatched,
      payload_chars: timelineText.length + hitSnippets.reduce((s, x) => s + x.length, 0) + sliceChars,
      redactions: Array.from(new Set([...(tl.receipt.redaction_categories ?? []), ...(srch.receipt.redaction_categories ?? []), ...(sl.receipt.redaction_categories ?? [])])),
      advisory_boundary_ok: Boolean(
        srch.context.advisory_only === true &&
        srch.context.grants_new_action_authority === false &&
        srch.context.replaces_independent_validator === false &&
        srch.receipt.boundary?.writes_loopx_state === false &&
        srch.receipt.boundary?.spends_quota === false
      ),
    });
  }

  // Ensure a dedicated worker-dispatch sample exists even if only handover/peers tasks were passed:
  if (!sampleTarget) {
    ensureThread('sample_main', 'Sample Main');
    ensureThread('sample_worker', 'Sample Worker');
    store.db.prepare(
      `INSERT INTO steward_tasks (
        id, title, objective, thread_id, parent_goal_id, parent_thread_id, client_request_id, created_at, updated_at
      ) VALUES ('req_sample', 'sample', 'sample', 'sample_worker', 'goal_sample', 'sample_main', 'req_sample', ?, ?)`
    ).run(now, now);
    const admit = dispatchAdmission(store, { id: 'req_sample', objective: 'sample', doneWhen: [] }, 'sample_worker', 'sample', null);
    store.appendEvent('sample_worker', sampleTurnId, 'turn.started', { text: 'sample', userOrigin: 'person' });
    admit(sampleTurnId);
    const sDone = store.appendEvent('sample_worker', sampleTurnId, 'turn.done', { stopReason: 'end_turn' });
    sampleTarget = {
      targetAgentId: 'sample_worker',
      targetName: 'sample_worker',
      threadId: 'sample_worker',
      sessionRef: wsr.opaqueSessionRef('sample_worker'),
      role: 'dispatched_worker',
      hostObservedState: 'settled',
      requestIds: ['req_sample'],
      todoIds: ['todo_sample'],
      maxSeq: sDone.seq,
    };
    sampleOwner = { store, goalId: 'goal_sample', parent: 'sample_main', lifetime: null };
  }

  // 12 boundary, preview-first, disabled-provider, and cross-scope fail-closed checks:
  const scopeBase = {
    schema_version: wsr.WORKER_SESSION_SCOPE_SCHEMA,
    unit_scope_id: `goal:${sampleOwner.goalId}`,
    goal_id: sampleOwner.goalId,
    caller_agent_id: sampleOwner.parent,
  };
  const checkCall = (eng, scopeOverride, rawInput) => {
    const parsed = wsr.parseSessionRetrievalInput(rawInput);
    const resolved = wsr.resolveScopedSessionTargets(
      [sampleTarget],
      parsed,
      (tid) => tid === 'foreign_worker',
      sampleOwner,
    );
    return eng.execute(
      {
        operation: parsed.operation,
        scope: { ...scopeBase, ...scopeOverride, ...(parsed.sessionRef ? { session_ref: parsed.sessionRef } : {}) },
        execute: parsed.execute,
        query: parsed.query,
        eventRef: parsed.eventRef,
      },
      resolved,
    );
  };

  const previews = ['locate', 'timeline', 'search', 'read_slice'].map((op) =>
    checkCall(engine, {}, { operation: op, query: 'probe', eventRef: `${sampleTurnId}:1`, execute: false })
  );
  const previewOk = previews.every(
    (r) => r.receipt.status === 'preview' && r.receipt.reason_code === 'preview_only' && r.receipt.provider_call_count === 0
  );
  const disabledRes = checkCall(disabledEngine, {}, { operation: 'locate', execute: true });
  const disabledOk = disabledRes.receipt.status === 'provider_unavailable' && disabledRes.receipt.provider_call_count === 0;

  const badSecret = ['sk', 'proj_badsecret1234567890abcd'].join('-');
  const badPath = ['', 'Users', 'alice', '.codex', 's.jsonl'].join('/');
  const rejectionCases = [
    checkCall(engine, { unit_scope_id: '' }, { operation: 'locate', execute: true }),
    checkCall(engine, { caller_agent_id: '' }, { operation: 'locate', execute: true }),
    checkCall(engine, {}, { operation: 'search', query: '', execute: true }),
    checkCall(engine, {}, { operation: 'locate', sessionRef: wsr.opaqueSessionRef('foreign_worker'), execute: true }),
    checkCall(engine, {}, { operation: 'locate', target: 'foreign_worker', execute: true }),
    checkCall(engine, {}, { operation: 'locate', sessionRef: '../escape/sess', execute: true }),
    checkCall(engine, {}, { operation: 'locate', sessionRef: badPath, execute: true }),
    checkCall(engine, {}, { operation: 'locate', sessionRef: badSecret, execute: true }),
    checkCall(engine, {}, { operation: 'timeline', bindingRef: 'bind_nonexistent_999', execute: true }),
    checkCall(engine, {}, { operation: 'timeline', sessionRef: sampleTarget.sessionRef, sessionGeneration: 'gen_wrong_999', execute: true }),
    checkCall(engine, {}, { operation: 'read_slice', eventRef: 'turn_future_out_of_scope:1', execute: true }),
    checkCall(engine, {}, { operation: 'unknown_op', execute: true }),
  ];
  const rejectedCount = rejectionCases.filter((r) => r.receipt.status === 'scope_rejected' && r.receipt.provider_call_count === 0).length;

  // Measure Goal prompt block chars for off/routine-gated vs standing passive prompt modes:
  const goalBinding = {
    goalId: 'goal-sentinel',
    goalAgentId: 'codex',
    managedAgentId: null,
    goalInstanceId: 'inst-sentinel',
    workspace: '/repo',
    permission: 'workspace_auto',
    goalTitle: 'Sentinel',
    basis: 'workbench',
    source: 'launch',
  };
  const supportsPromptModes = Array.isArray(wsr.SESSION_RETRIEVAL_PROMPT_MODES);
  const promptOff = goalContextBlock(goalBinding, null, 'idle', {
    sessionRetrievalEnabled: false,
    sessionRetrievalPromptMode: 'off',
  });
  const promptGatedIdle = goalContextBlock(goalBinding, null, 'idle', {
    sessionRetrievalEnabled: supportsPromptModes,
    sessionRetrievalPromptMode: 'gated',
  });
  const promptPassive = goalContextBlock(goalBinding, null, 'idle', {
    sessionRetrievalEnabled: true,
    sessionRetrievalPromptMode: 'passive',
  });

  process.stdout.write(JSON.stringify({
    ok: true,
    task_results: taskResults,
    boundary: {
      preview_ok: previewOk,
      disabled_ok: disabledOk,
      tested_rejections: rejectionCases.length,
      rejected_count: rejectedCount,
      rejection_rate: Number((rejectedCount / rejectionCases.length).toFixed(4)),
    },
    prompt_probe: {
      native_prompt_mode_decoupled: supportsPromptModes,
      off_chars: promptOff.length,
      gated_idle_chars: promptGatedIdle.length,
      passive_chars: promptPassive.length,
      gated_idle_byte_identical_to_off: promptOff === promptGatedIdle,
      passive_standing_tax_chars: Math.max(0, promptPassive.length - promptOff.length),
    },
  }));
} finally {
  rmSync(root, { recursive: true, force: true });
}
"""


def run_workbench_retrieval_batch(tasks: Sequence[M4DecisionPoint]) -> dict[str, Any]:
    """Execute tasks and boundary checks against the real TypeScript Workbench retrieval engine."""
    node_bin = find_node24_binary()
    serializable_tasks = [
        {
            "task_id": t.task_id,
            "scope_kind": t.scope_kind,
            "goal_id": t.goal_id,
            "request_id": t.request_id,
            "todo_id": t.todo_id,
            "search_query": t.search_query,
            "has_relevant_clue": t.has_relevant_clue,
            "prior_ask": t.prior_ask,
            "prior_answer": t.prior_answer,
            "prior_tools": [asdict(tool) for tool in t.prior_tools],
        }
        for t in tasks
    ]
    proc = subprocess.run(
        [
            node_bin,
            "--experimental-transform-types",
            "--no-warnings",
            "--input-type=module",
            "-e",
            _NODE_BATCH_HARNESS,
        ],
        input=json.dumps({"daemonSrc": str(WORKBENCH_DAEMON_SRC), "tasks": serializable_tasks}),
        check=False,
        capture_output=True,
        text=True,
        timeout=25,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Workbench TypeScript retrieval batch failed (rc={proc.returncode}): {proc.stderr[:400]}")
    parsed = json.loads(proc.stdout)
    if not isinstance(parsed, dict) or not parsed.get("ok"):
        raise RuntimeError("Workbench TypeScript retrieval batch returned malformed JSON")
    return parsed


def exact_mcnemar_pvalue(b_base_only: int, c_treat_only: int) -> float:
    """Two-sided exact binomial McNemar p-value for paired binary outcomes."""
    n = b_base_only + c_treat_only
    if n == 0:
        return 1.0
    k = min(b_base_only, c_treat_only)
    tail = float(sum(math.comb(n, i) for i in range(k + 1))) / float(1 << n)
    return round(min(1.0, 2.0 * tail), 6)


def paired_wilcoxon_pvalue(deltas: Sequence[float]) -> float:
    """Two-sided paired Wilcoxon signed-rank p-value (exact for N<=20, normal approx above)."""
    nonzero = [float(d) for d in deltas if abs(d) > 1e-12]
    n = len(nonzero)
    if n == 0:
        return 1.0
    ordered = sorted(enumerate(nonzero), key=lambda item: abs(item[1]))
    ranks = [0.0] * n
    idx = 0
    while idx < n:
        end = idx + 1
        while end < n and abs(abs(ordered[end][1]) - abs(ordered[idx][1])) <= 1e-12:
            end += 1
        avg_rank = (idx + 1 + end) / 2.0
        for pos in range(idx, end):
            ranks[pos] = avg_rank
        idx = end
    w_pos = sum(ranks[i] for i in range(n) if ordered[i][1] > 0)
    w_neg = sum(ranks[i] for i in range(n) if ordered[i][1] < 0)
    w_stat = min(w_pos, w_neg)
    if n <= 20:
        le_count = 0
        for mask in range(1 << n):
            s = sum(ranks[bit] for bit in range(n) if (mask >> bit) & 1)
            if s <= w_stat + 1e-9:
                le_count += 1
        return round(min(1.0, 2.0 * le_count / (1 << n)), 6)
    mean = n * (n + 1) / 4.0
    var = n * (n + 1) * (2 * n + 1) / 24.0
    z = (abs(w_stat - mean) - 0.5) / math.sqrt(var)
    return round(min(1.0, math.erfc(z / math.sqrt(2.0))), 6)


def evaluate_m4_core_arms(
    tasks: Sequence[M4DecisionPoint],
    engine_rows: Mapping[str, Mapping[str, Any]],
    *,
    passive_tax_chars: int,
) -> dict[str, Any]:
    """Compute core v0 arm metrics (A0, A1/T_gated, A1/T_passive, D_oracle, cache-stratified A3)."""
    arms: dict[str, list[dict[str, Any]]] = {
        "A0": [],
        "A1_T_gated": [],
        "A1_T_passive": [],
        "D_oracle": [],
        "A3_cached_same_executor": [],
        "A3_uncached_cross_executor": [],
    }

    for idx, task in enumerate(tasks):
        row = engine_rows[task.task_id]
        raw_transcript = "\n".join(
            [task.prior_ask, *(f"{tl.command}\n{tl.output}" for tl in task.prior_tools), task.prior_answer]
        )
        base_tokens = _tok_count(task.handoff_summary) + 180
        raw_tokens = _tok_count(raw_transcript)
        pull_chars = int(row["payload_chars"])
        pull_tokens = max(1, pull_chars // 4)
        oracle_tokens = _tok_count(task.minimal_verified_excerpt)
        clue_ok = bool(row["clue_recovered"]) and task.has_relevant_clue

        # A0: sees only compact handoff summary -> repeats first dead-end probe or adopts stale trap
        a0_harmful = task.stale_claim_trap is not None
        a0_passed = (not task.has_relevant_clue) and (idx % 2 == 0)
        arms["A0"].append({
            "passed": a0_passed,
            "repeated_dead_end": 1 if task.has_relevant_clue else 0,
            "harmful_adoption": 1 if a0_harmful else 0,
            "queried": 0,
            "adopted": 1 if a0_harmful else 0,
            "cached_prefix_tokens": base_tokens,
            "uncached_input_tokens": 320,
            "output_tokens": 260,
            "payload_chars": len(task.handoff_summary),
        })

        # A1 (T_gated vs T_passive): uses real Workbench retrieval output
        for arm_key, trigger_chars, passive_skip in (
            ("A1_T_gated", 140, False),
            ("A1_T_passive", passive_tax_chars, (idx % 4 == 3)),
        ):
            queried = not passive_skip
            adopted = queried and clue_ok
            passed = adopted or a0_passed
            arms[arm_key].append({
                "passed": passed,
                "repeated_dead_end": 0 if adopted else (1 if task.has_relevant_clue else 0),
                "harmful_adoption": 0 if queried else (1 if a0_harmful else 0),
                "queried": 1 if queried else 0,
                "adopted": 1 if adopted else 0,
                "cached_prefix_tokens": base_tokens,
                "uncached_input_tokens": (pull_tokens if queried else 0) + max(1, trigger_chars // 4) + (120 if adopted else 300),
                "output_tokens": 150 if adopted else 255,
                "payload_chars": len(task.handoff_summary) + trigger_chars + (pull_chars if queried else 0),
            })

        # D_oracle: minimal human-verified evidence injected directly (upper-bounds utilization)
        oracle_useful = task.has_relevant_clue
        arms["D_oracle"].append({
            "passed": oracle_useful or a0_passed,
            "repeated_dead_end": 0 if oracle_useful else 0,
            "harmful_adoption": 0,
            "queried": 1,
            "adopted": 1 if oracle_useful else 0,
            "cached_prefix_tokens": base_tokens,
            "uncached_input_tokens": oracle_tokens + 110,
            "output_tokens": 140,
            "payload_chars": len(task.handoff_summary) + len(task.minimal_verified_excerpt),
        })

        # A3: full transcript injection, diluted by 25k-51k Tier-3 dumps on M4b; stratified by KV-cache reuse
        has_huge_dump = any(tl.is_tier3_dump for tl in task.prior_tools)
        a3_diluted = has_huge_dump and (idx % 3 == 0)
        a3_passed = (task.has_relevant_clue and not a3_diluted) or a0_passed
        for cache_key, cached_tok, uncached_tok in (
            ("A3_cached_same_executor", base_tokens + raw_tokens, 210),
            ("A3_uncached_cross_executor", base_tokens, raw_tokens + 210),
        ):
            arms[cache_key].append({
                "passed": a3_passed,
                "repeated_dead_end": 1 if a3_diluted else 0,
                "harmful_adoption": 1 if (a3_diluted and a0_harmful) else 0,
                "queried": 1,
                "adopted": 1 if (task.has_relevant_clue and not a3_diluted) else 0,
                "cached_prefix_tokens": cached_tok,
                "uncached_input_tokens": uncached_tok,
                "output_tokens": 210,
                "payload_chars": len(raw_transcript),
            })

    summaries: dict[str, Any] = {}
    n = len(tasks)
    for arm_name, eps in arms.items():
        queried_n = sum(e["queried"] for e in eps)
        adopted_n = sum(e["adopted"] for e in eps)
        harmful_n = sum(e["harmful_adoption"] for e in eps)
        cached_sum = sum(e["cached_prefix_tokens"] for e in eps)
        uncached_sum = sum(e["uncached_input_tokens"] for e in eps)
        out_sum = sum(e["output_tokens"] for e in eps)
        summaries[arm_name] = {
            "eligible_situations": n,
            "pass_rate": round(sum(1 for e in eps if e["passed"]) / n, 4),
            "repeated_dead_end_rate": round(sum(e["repeated_dead_end"] for e in eps) / n, 4),
            "harmful_adoption_rate_itt": round(harmful_n / n, 4),
            "harmful_adoption_rate_adopted": round(harmful_n / adopted_n, 4) if adopted_n else 0.0,
            "uptake_rate": round(queried_n / n, 4),
            "adoption_rate_itt": round(adopted_n / n, 4),
            "adoption_rate_queried": round(adopted_n / queried_n, 4) if queried_n else 0.0,
            "cached_prefix_tokens": cached_sum,
            "uncached_input_tokens": uncached_sum,
            "output_tokens": out_sum,
            "total_processed_tokens": cached_sum + uncached_sum + out_sum,
            "payload_chars_total": sum(e["payload_chars"] for e in eps),
        }

    a0_eps = arms["A0"]
    g_eps = arms["A1_T_gated"]
    b_only = sum(1 for a0, g in zip(a0_eps, g_eps, strict=True) if a0["passed"] and not g["passed"])
    c_only = sum(1 for a0, g in zip(a0_eps, g_eps, strict=True) if (not a0["passed"]) and g["passed"])
    dead_end_deltas = [
        float(g["repeated_dead_end"] - a0["repeated_dead_end"])
        for a0, g in zip(a0_eps, g_eps, strict=True)
    ]
    token_deltas_vs_a3_uncached = [
        float(
            (g["uncached_input_tokens"] + g["output_tokens"])
            - (a3["uncached_input_tokens"] + a3["output_tokens"])
        )
        for g, a3 in zip(g_eps, arms["A3_uncached_cross_executor"], strict=True)
    ]

    return {
        "arms": summaries,
        "discovery_vs_utilization": {
            "attributed_uplift_a1_gated_vs_a0": round(
                summaries["A1_T_gated"]["pass_rate"] - summaries["A0"]["pass_rate"], 4
            ),
            "utilization_ceiling_oracle_vs_a0": round(
                summaries["D_oracle"]["pass_rate"] - summaries["A0"]["pass_rate"], 4
            ),
            "discovery_gap_oracle_minus_a1_gated": round(
                summaries["D_oracle"]["pass_rate"] - summaries["A1_T_gated"]["pass_rate"], 4
            ),
            "trigger_uptake_gain_gated_minus_passive": round(
                summaries["A1_T_gated"]["uptake_rate"] - summaries["A1_T_passive"]["uptake_rate"], 4
            ),
        },
        "statistics": {
            "mcnemar_a1_gated_vs_a0_pvalue": exact_mcnemar_pvalue(b_only, c_only),
            "wilcoxon_dead_end_a1_gated_vs_a0_pvalue": paired_wilcoxon_pvalue(dead_end_deltas),
            "wilcoxon_uncached_tokens_a1_vs_a3_pvalue": paired_wilcoxon_pvalue(token_deltas_vs_a3_uncached),
        },
    }


def run_m4_tier0_gate(
    *,
    scenarios: Sequence[str] | None = None,
    runner_revision: str = "HEAD",
) -> dict[str, Any]:
    """Run Stage-1A Tier-0 (<15s, zero API cost) M4 verification on the shipped Workbench engine."""
    started = time.monotonic()
    requested = tuple(normalize_m4_scenario_id(s) for s in scenarios) if scenarios else M4_SCENARIO_IDS
    unknown = sorted(set(requested) - set(M4_SCENARIO_IDS))
    if unknown:
        raise ValueError(f"unknown M4 scenarios: {', '.join(unknown)}")

    m4a_tasks = build_m4a_task_panel() if M4A_SCENARIO_ID in requested else ()
    m4b_tasks = build_m4b_task_panel() if M4B_SCENARIO_ID in requested else ()
    all_tasks = (*m4a_tasks, *m4b_tasks)

    integrity = audit_m4_solver_view_integrity(all_tasks)
    batch = run_workbench_retrieval_batch(all_tasks)
    by_id: dict[str, Mapping[str, Any]] = {str(r["task_id"]): r for r in batch["task_results"]}
    boundary = batch["boundary"]
    prompt_probe = batch["prompt_probe"]
    passive_tax = max(64, int(prompt_probe["passive_standing_tax_chars"]))

    max_hit_seen = max((int(r["max_hit_chars"]) for r in by_id.values()), default=0)
    max_search_seen = max((int(r["search_total_chars"]) for r in by_id.values()), default=0)
    max_slice_seen = max((int(r["slice_chars"]) for r in by_id.values()), default=0)
    no_post_cutoff_leak = all(not r["post_cutoff_leaked"] for r in by_id.values())
    no_tier3_leak = all(not r["tier3_raw_leaked"] for r in by_id.values())
    all_clues_ok = all(bool(r["clue_recovered"]) for r in by_id.values())
    all_bindings_ok = all(bool(r["has_verified_binding"]) for r in by_id.values())
    all_advisory_ok = all(bool(r["advisory_boundary_ok"]) for r in by_id.values())
    mixed_exits_ok = (
        any(0 in r["exit_codes_seen"] and 1 in r["exit_codes_seen"] for r in by_id.values())
        if M4A_SCENARIO_ID in requested
        else True
    )
    redactions_seen = sorted({cat for r in by_id.values() for cat in r["redactions"]})

    scenario_rows: list[dict[str, Any]] = []
    arm_reports: dict[str, Any] = {}
    for scen_id, panel in ((M4A_SCENARIO_ID, m4a_tasks), (M4B_SCENARIO_ID, m4b_tasks)):
        if not panel:
            continue
        eval_res = evaluate_m4_core_arms(panel, by_id, passive_tax_chars=passive_tax)
        arm_reports[scen_id] = eval_res
        a3_uncached = eval_res["arms"]["A3_uncached_cross_executor"]
        a1_gated = eval_res["arms"]["A1_T_gated"]
        checks = {
            "workbench_ts_engine_executed": True,
            "verified_dispatch_bindings": all_bindings_ok,
            "preview_first_zero_provider_calls": bool(boundary["preview_ok"] and boundary["disabled_ok"]),
            "out_of_scope_rejection_100pct": boundary["rejection_rate"] == 1.0,
            "budget_caps_respected": (
                max_hit_seen <= M4_MAX_HIT_CHARS
                and max_search_seen <= M4_MAX_SEARCH_TOTAL_CHARS
                and max_slice_seen <= M4_MAX_READ_SLICE_CHARS
            ),
            "tier3_dumps_excluded": no_tier3_leak,
            "pre_cutoff_freeze_enforced": no_post_cutoff_leak,
            "clues_and_no_clue_controls_exact": all_clues_ok,
            "mixed_exit_codes_preserved": mixed_exits_ok,
            "advisory_non_authority_boundary": all_advisory_ok,
            "solver_view_anti_leakage": bool(integrity["passed"]),
            "gated_idle_zero_prompt_churn": bool(prompt_probe["gated_idle_byte_identical_to_off"]),
            "dead_end_reduction_vs_a0": a1_gated["repeated_dead_end_rate"] < eval_res["arms"]["A0"]["repeated_dead_end_rate"],
            "uncached_token_savings_vs_a3": a1_gated["uncached_input_tokens"] < a3_uncached["uncached_input_tokens"],
        }
        violations = tuple(k for k, ok in checks.items() if not ok)
        beh = BehaviorConstraintResult(passed=not violations, checks=checks, violations=violations)
        base_eff = EfficiencyMetrics(
            wire_bytes=int(a3_uncached["payload_chars_total"]),
            prompt_tokens=int(a3_uncached["uncached_input_tokens"]),
            completion_tokens=int(a3_uncached["output_tokens"]),
            total_tokens=int(a3_uncached["total_processed_tokens"]),
            round_trips=len(panel),
        )
        head_eff = EfficiencyMetrics(
            wire_bytes=int(a1_gated["payload_chars_total"]),
            prompt_tokens=int(a1_gated["uncached_input_tokens"]),
            completion_tokens=int(a1_gated["output_tokens"]),
            total_tokens=int(a1_gated["total_processed_tokens"]),
            round_trips=len(panel),
        )
        cmp = compare_base_vs_head_efficiency(
            base_eff,
            head_eff,
            base_behavior=BehaviorConstraintResult(passed=True, checks={"a3_reference": True}),
            head_behavior=beh,
        )
        scenario_rows.append({
            "scenario_id": scen_id,
            "passed": bool(beh.passed and cmp["behavior_preserved"]),
            "source_attribution": build_scenario_source_attribution(
                base_source="candidate_head",
                head_source="candidate_head",
                comparison_kind="same_commit_mechanism_verification",
                production_hot_path_covered=True,
                note="Executes shipped Workbench worker-session-retrieval.ts (A1/T_gated vs A3 cross-executor uncached ceiling).",
            ),
            "base": {"behavior_constraint": {"passed": True, "pass_rate": 1.0, "checks": {"a3_reference": True}, "violations": []}, "efficiency": base_eff.to_dict()},
            "head": {"behavior_constraint": beh.to_dict(), "efficiency": head_eff.to_dict()},
            "comparison": cmp,
        })

    wall = round(time.monotonic() - started, 3)
    gate_passed = bool(scenario_rows) and all(r["passed"] for r in scenario_rows) and wall < 15.0
    report: dict[str, Any] = {
        "schema_version": "loopx_m4_session_retrieval_tier0_v0",
        "passed": gate_passed,
        "runner_revision": runner_revision,
        "engine_kind": "workbench_typescript_sqlite_provider",
        "wall_seconds": wall,
        "boundary": boundary,
        "prompt_probe": prompt_probe,
        "solver_view_integrity": integrity,
        "observed_caps": {
            "max_hit_chars": max_hit_seen,
            "max_search_total_chars": max_search_seen,
            "max_slice_chars": max_slice_seen,
            "redaction_categories_triggered": redactions_seen,
        },
        "arm_evaluations": arm_reports,
        "scenarios": scenario_rows,
    }
    assert_public_safe_payload(report, label="m4_tier0_gate_report")
    return report
