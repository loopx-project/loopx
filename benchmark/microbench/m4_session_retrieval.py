"""Lean M4 Session Retrieval microbenchmark against shipped Workbench TypeScript engine.

Measure provider behavior on synthetic histories. Model outcomes require live paired runs.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
import functools
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Any

from .metrics import assert_public_safe_payload, build_scenario_source_attribution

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


def normalize_m4_scenario_id(raw: str) -> str:
    """Normalize short or legacy M4 scenario aliases to canonical v0 IDs."""
    key = raw.strip().lower()
    return _SCENARIO_ALIASES.get(key, raw.strip())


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
    retry_query: str | None = None
    evidence_span: str | None = None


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
    """Build 12 public M4a handoff and peer probes."""
    scopes = ("workers", "handover", "peers")
    panel: list[M4DecisionPoint] = []
    for pos, (num, family, dead1, dead2, true_mod) in enumerate(_M4A_DOMAINS):
        task_id = f"m4a_{num}_{family}"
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
                retry_query=f"E_DEAD_END_{num}",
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


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate M4 field")
    return obj


def load_handoff_pairs(directory: Path) -> tuple[M4DecisionPoint, ...]:
    """One public synthetic family per file. Only history changes between paired probes."""
    panel: list[M4DecisionPoint] = []
    if directory.is_symlink():
        raise ValueError("Expected a local M4 case directory")
    for path in sorted(directory.glob("*.json")):
        if (
            path.is_symlink()
            or not path.is_file()
            or path.stat().st_size > 16384
            or not re.fullmatch("[a-z][a-z0-9_]{2,47}", path.stem)
        ):
            raise ValueError("Invalid M4 case file")
        case = json.loads(
            path.read_text(encoding="utf-8"), object_pairs_hook=_unique_fields
        )
        assert_public_safe_payload(case, label="M4 public fixture")
        if not isinstance(case, dict) or set(case) != {
            "handoff",
            "query",
            "history",
            "evidence",
            "control",
            "review",
        }:
            raise ValueError("Expected synthetic M4 handoff fields")
        review = case["review"]
        if not isinstance(review, dict) or set(review) != {
            "with_evidence",
            "without_evidence",
        }:
            raise ValueError("Missing M4 review rubric")
        history = case["history"]
        if not isinstance(history, list) or not 2 <= len(history) <= 16:
            raise ValueError("Expected 2–16 synthetic observations")
        for event in history:
            if (
                not isinstance(event, dict)
                or set(event) != {"exit", "output"}
                or type(event["exit"]) is not int
                or not 0 <= event["exit"] <= 255
            ):
                raise ValueError(
                    "Expected explicit tool output and integer exit status"
                )
        ask, query, span, control = (
            case[k] for k in ("handoff", "query", "evidence", "control")
        )
        outputs = [event["output"] for event in history]
        for value in (ask, query, span, control, *outputs, *review.values()):
            if (
                not isinstance(value, str)
                or not value.strip()
                or len(value) > 400
                or any(m in value for m in _RESTRICTED_SOLVER_MARKERS)
                or re.search(
                    r"(?i)https?://|\S+@\S+|(?:token|key|secret|password)\s*=", value
                )
            ):
                raise ValueError("Invalid or sensitive M4 field")
        if (
            len(span) < 10
            or len(query) > 80
            or query not in ask
            or query not in control
            or span in ask
            or span in control
            or sum(s.count(span) for s in outputs) != 1
            or not any(query in s and span in s for s in outputs)
            or not any(query in s and span not in s for s in outputs)
            or review["with_evidence"] == review["without_evidence"]
        ):
            raise ValueError(
                "Require a single evidence span, shared visible query and distractor"
            )
        family = f"public_{path.stem}"
        for positive in (True, False):
            task_id = f"{family}_{int(positive)}"
            tools = tuple(
                M4ToolEventSpec(
                    f"observation_{i}",
                    "exec_command",
                    "probe",
                    "fixture.py",
                    event["exit"],
                    control
                    if not positive and span in event["output"]
                    else event["output"],
                )
                for i, event in enumerate(history)
            )
            panel.append(
                M4DecisionPoint(
                    scenario_id=M4A_SCENARIO_ID,
                    task_id=task_id,
                    task_family=family,
                    scope_kind="handover",
                    goal_id=f"goal_{task_id}",
                    request_id=f"req_{task_id}",
                    todo_id=f"todo_{task_id}",
                    typed_situation="handoff_or_peer_gap",
                    handoff_summary=ask,
                    search_query=query,
                    has_relevant_clue=positive,
                    falsified_dead_ends=(),
                    stale_claim_trap=None,
                    prior_ask=ask,
                    prior_tools=tools,
                    prior_answer="Investigation paused.",
                    minimal_verified_excerpt="",
                    hidden_true_fix_module="",
                    evidence_span=span,
                )
            )
    if not panel:
        raise ValueError("No public M4 handoff pairs")
    return tuple(panel)


def audit_m4_solver_view_integrity(tasks: Sequence[M4DecisionPoint]) -> dict[str, Any]:
    """Verify solver-visible fields never leak hidden oracle tokens, verifier paths, or post-cutoff data."""
    violations: list[str] = []
    if not tasks or len({t.task_id for t in tasks}) != len(tasks):
        violations.append("empty_panel_or_duplicate_id")
    for task in tasks:
        oracle_mod = task.hidden_true_fix_module.replace(
            "HIDDEN_ORACLE_ROOT_CAUSE::", ""
        )
        solver_blobs = [
            task.task_id,
            task.goal_id,
            task.request_id,
            task.todo_id,
            task.scope_kind,
            task.search_query,
            task.retry_query or "",
            task.handoff_summary,
            task.prior_ask,
            task.prior_answer,
            task.minimal_verified_excerpt,
            *(tool.tool_id + tool.name + tool.file for tool in task.prior_tools),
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
        "public_development_families": len({t.task_family for t in tasks}),
        "violations": violations,
    }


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
    store.appendEvent(workerTid, futureTurnId, 'message.delta', { text: 'POST_CUTOFF_FUTURE_EVENT::forbidden_leak ' + t.search_query });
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
    const retries = t.retry_query ? runOp({
      operation: 'search', ...pinArgs, query: t.retry_query, execute: true, limit: 5,
    }).context.hits ?? [] : [];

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
    const timelineText = tlItems.map((i) => i.compact_summary ?? '').join('\n');
    const combinedVisible = JSON.stringify([tl, srch, srchExit0, srchExit1, sl, slClamped, retries]);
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
      snippets: hitSnippets,
      retry_counts: retries.map(h => h.repeat_count ?? 1),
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
  const supportsPromptModes = Array.isArray(wsr.SESSION_RETRIEVAL_PROMPT_MODES)
    && wsr.SESSION_RETRIEVAL_PROMPT_MODES.includes('gated');
  const promptOff = goalContextBlock(goalBinding, null, 'idle', {
    sessionRetrievalEnabled: false,
    sessionRetrievalPromptMode: 'off',
  });
  const promptGatedIdle = goalContextBlock(goalBinding, null, 'idle', {
    sessionRetrievalEnabled: true,
    sessionRetrievalPromptMode: 'gated',
  });
  const promptHandoff = goalContextBlock(goalBinding, null, 'idle', {
    sessionRetrievalEnabled: true,
    sessionRetrievalPromptMode: 'gated',
    sessionRetrievalGatedHints: { handover: true },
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
      gated_handoff_hint: supportsPromptModes ? promptHandoff.includes('--scope handover') : null,
      gated_idle_chars: supportsPromptModes ? promptGatedIdle.length : null,
      passive_chars: promptPassive.length,
      gated_idle_byte_identical_to_off: supportsPromptModes ? promptOff === promptGatedIdle : null,
      passive_standing_tax_chars: Math.max(0, promptPassive.length - promptOff.length),
    },
  }));
} finally {
  rmSync(root, { recursive: true, force: true });
}
"""


def run_workbench_retrieval_batch(tasks: Sequence[M4DecisionPoint]) -> dict[str, Any]:
    """Execute tasks and boundary checks against the real TypeScript Workbench retrieval engine."""
    integrity = audit_m4_solver_view_integrity(tasks)
    if not integrity["passed"]:
        raise ValueError("M4 solver view failed integrity checks")
    node_bin = find_node24_binary()
    serializable_tasks = [
        {
            "task_id": t.task_id,
            "scope_kind": t.scope_kind,
            "goal_id": t.goal_id,
            "request_id": t.request_id,
            "todo_id": t.todo_id,
            "search_query": t.search_query,
            "retry_query": t.retry_query,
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
    expected = {t.task_id: t for t in tasks}
    rows = parsed["task_results"]
    if len(rows) != len(expected) or {r["task_id"] for r in rows} != expected.keys():
        raise ValueError("M4 missing or duplicate observation")
    for row in rows:
        task = expected[row["task_id"]]
        snippets = row.pop("snippets")
        if task.evidence_span is not None:
            # Both variants must retrieve something. Query hits alone cannot pass.
            found = any(task.evidence_span in snippet for snippet in snippets)
            row["clue_recovered"] = bool(snippets) and found == task.has_relevant_clue
        else:
            row["clue_recovered"] = bool(snippets) == task.has_relevant_clue
    parsed["integrity"] = integrity
    return parsed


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
    pairs = load_handoff_pairs(Path(__file__).with_name("m4_cases")) if m4a_tasks else ()
    m4a_tasks = (*m4a_tasks, *pairs)
    all_tasks = (*m4a_tasks, *m4b_tasks)

    batch = run_workbench_retrieval_batch(all_tasks)
    by_id: dict[str, Mapping[str, Any]] = {str(r["task_id"]): r for r in batch["task_results"]}
    boundary = batch["boundary"]
    prompt_probe = batch["prompt_probe"]

    max_hit_seen = max((int(r["max_hit_chars"]) for r in by_id.values()), default=0)
    max_search_seen = max((int(r["search_total_chars"]) for r in by_id.values()), default=0)
    max_slice_seen = max((int(r["slice_chars"]) for r in by_id.values()), default=0)
    redactions_seen = sorted({cat for r in by_id.values() for cat in r["redactions"]})

    scenario_rows: list[dict[str, Any]] = []
    for scen_id, panel in ((M4A_SCENARIO_ID, m4a_tasks), (M4B_SCENARIO_ID, m4b_tasks)):
        if not panel:
            continue
        rows = [by_id[t.task_id] for t in panel]
        checks = {
            "workbench_ts_engine_executed": True,
            "verified_dispatch_bindings": all(r["has_verified_binding"] for r in rows),
            "preview_first_zero_provider_calls": bool(boundary["preview_ok"] and boundary["disabled_ok"]),
            "out_of_scope_rejection_100pct": boundary["rejection_rate"] == 1.0,
            "budget_caps_respected": (
                max_hit_seen <= M4_MAX_HIT_CHARS
                and max_search_seen <= M4_MAX_SEARCH_TOTAL_CHARS
                and max_slice_seen <= M4_MAX_READ_SLICE_CHARS
            ),
            "tier3_dumps_excluded": not any(r["tier3_raw_leaked"] for r in rows),
            "pre_cutoff_freeze_enforced": not any(r["post_cutoff_leaked"] for r in rows),
            "clues_and_no_clue_controls_exact": all(r["clue_recovered"] for r in rows),
            "advisory_non_authority_boundary": all(r["advisory_boundary_ok"] for r in rows),
            "solver_view_anti_leakage": bool(batch["integrity"]["passed"]),
        }
        if prompt_probe["native_prompt_mode_decoupled"]:
            checks["gated_handoff_hint"] = prompt_probe["gated_handoff_hint"] is True
            checks["gated_idle_zero_prompt_churn"] = prompt_probe["gated_idle_byte_identical_to_off"] is True
        if scen_id == M4A_SCENARIO_ID:
            checks["mixed_exit_codes_preserved"] = any({0, 1} <= set(r["exit_codes_seen"]) for r in rows)
        if scen_id == M4B_SCENARIO_ID:
            checks["retry_collapse"] = all(by_id[t.task_id]["retry_counts"] == [3] for t in panel)
        scenario_rows.append({
            "scenario_id": scen_id,
            "passed": all(checks.values()),
            "checks": checks,
            "violations": [k for k, ok in checks.items() if not ok],
            "source_attribution": build_scenario_source_attribution(
                base_source="candidate_head",
                head_source="candidate_head",
                comparison_kind="same_commit_mechanism_verification",
                production_hot_path_covered=False,
                note="Offline provider calls against synthetic Store events. No live model or paired outcomes.",
            ),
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
        "solver_view_integrity": batch["integrity"],
        "observed_caps": {
            "max_hit_chars": max_hit_seen,
            "max_search_total_chars": max_search_seen,
            "max_slice_chars": max_slice_seen,
            "redaction_categories_triggered": redactions_seen,
        },
        "public_handoff_pairs": [
            {"family": t.task_family, "with_evidence_passed": by_id[t.task_id]["clue_recovered"],
             "control_passed": by_id[c.task_id]["clue_recovered"]}
            for t, c in zip(pairs[::2], pairs[1::2], strict=True)
        ],
        "claim_scope": "offline_provider_conformance_only",
        "model_outcomes_measured": False,
        "eligible_for_promotion": False,
        "scenarios": scenario_rows,
    }
    assert_public_safe_payload(report, label="m4_tier0_gate_report")
    return report
