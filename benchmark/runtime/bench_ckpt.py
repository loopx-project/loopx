"""Single-command self-contained benchmark checkpoint packaging, clean restore,
and double-restore dual-mode qualification.

Delegates byte probing, sealing, SHA-256 verification, and materialization to
the existing TypeScript ``runtime.checkpoint_artifacts`` owner. Rejects
summary-only archives lacking real workspace files or native rollout prefixes.
"""
from __future__ import annotations

import argparse
from collections.abc import Iterator
from contextlib import contextmanager
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from typing import Any

from loopx.control_plane.effect_runtime import effect_runtime_result


BENCH_CKPT_SCHEMA = "bench_ckpt_manifest_v0"
BENCH_CKPT_QUALIFICATION_SCHEMA = "bench_ckpt_qualification_v0"
BENCH_CKPT_RESTORE_MODES = ("managed_runtime", "attached_worktree")
_SCORE_POLARITIES = frozenset({"higher_is_better", "lower_is_better"})
_SUMMARY_ONLY_EXTENSIONS = {".json", ".md", ".txt", ".csv"}
_SUMMARY_ONLY_NAMES = {"evidence.json", "summary.json", "metrics.json", "receipt.json", "readme.md"}
_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


def _physical(path: Path, *, must_exist: bool = True) -> Path:
    resolved = Path(path)
    if not resolved.is_absolute():
        raise ValueError(f"Path must be absolute: {path}")
    if must_exist:
        if not resolved.exists():
            raise ValueError(f"Required physical path does not exist: {path}")
        if resolved.resolve(strict=True) != resolved:
            raise ValueError(f"Path must be normalized and contain no symlinks: {path}")
    else:
        parent = resolved.parent
        if not parent.exists() or parent.resolve(strict=True) != parent:
            raise ValueError(f"Destination parent must be an existing physical directory: {parent}")
        if resolved.exists() or resolved.is_symlink():
            raise ValueError(f"Destination must be a fresh absent path: {path}")
        if resolved.resolve() != resolved:
            raise ValueError(f"Destination must be normalized and contain no symlinks: {path}")
    return resolved


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def _canonical_sha256(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _normalize_tool_schema_entries(raw: Any) -> list[dict[str, Any]] | None:
    """Normalize tool schema declarations into a deterministic sorted list of dicts."""
    if raw is None:
        return None
    entries: list[dict[str, Any]] = []
    if isinstance(raw, list):
        if not raw:
            return []
        for idx, item in enumerate(raw):
            if isinstance(item, dict):
                name = (
                    item.get("name")
                    or (item.get("function", {}) if isinstance(item.get("function"), dict) else {}).get("name")
                    or f"tool_{idx}"
                )
                entries.append({"name": str(name), "spec": item})
            elif isinstance(item, str) and item.strip():
                entries.append({"name": item.strip(), "spec": {"name": item.strip()}})
            else:
                raise ValueError(f"Unsupported tool schema list item at index {idx}")
    elif isinstance(raw, dict):
        if "tools" in raw and isinstance(raw["tools"], list):
            return _normalize_tool_schema_entries(raw["tools"])
        for name, spec in raw.items():
            entries.append({"name": str(name), "spec": spec})
    else:
        raise ValueError("tool_schema must be a list or dict when provided")
    entries.sort(key=lambda item: (item["name"], json.dumps(item["spec"], sort_keys=True, ensure_ascii=True)))
    return entries


def extract_tool_schema_fingerprint(
    prefix_events: list[dict[str, Any]],
    *,
    explicit_tool_schema: Any = None,
) -> dict[str, Any]:
    """Extract canonical tool-schema SHA-256 from explicit input or rollout prefix."""
    source = "absent"
    normalized = _normalize_tool_schema_entries(explicit_tool_schema)
    if normalized is not None:
        source = "explicit"
    else:
        for ev in reversed(prefix_events):
            if not isinstance(ev, dict):
                continue
            candidates: list[Any] = [ev.get("tools"), ev.get("tool_schemas")]
            for nested_key in ("payload", "session_meta", "turn_context"):
                nested = ev.get(nested_key)
                if isinstance(nested, dict):
                    candidates.extend([nested.get("tools"), nested.get("tool_schemas")])
            found = next((c for c in candidates if isinstance(c, (list, dict))), None)
            if found is not None:
                normalized = _normalize_tool_schema_entries(found)
                source = "rollout_prefix"
                break

    if normalized is None:
        return {
            "present": False,
            "source": "absent",
            "tool_names": [],
            "tool_count": 0,
            "tool_schema_sha256": None,
        }
    tool_names = [entry["name"] for entry in normalized]
    return {
        "present": True,
        "source": source,
        "tool_names": tool_names,
        "tool_count": len(normalized),
        "tool_schema_sha256": _canonical_sha256(normalized),
    }


def assert_resume_tool_schema_match(
    expected_sha256: str | None,
    resume_tool_schema: Any,
) -> dict[str, Any]:
    """Fail closed if a resume session's tool schema drifts from the sealed checkpoint."""
    if expected_sha256 is None:
        return {
            "checked": False,
            "matched": None,
            "expected_tool_schema_sha256": None,
            "observed_tool_schema_sha256": None,
            "reason": "checkpoint_has_no_tool_schema_fingerprint",
        }
    observed = extract_tool_schema_fingerprint([], explicit_tool_schema=resume_tool_schema)
    obs_sha = observed["tool_schema_sha256"]
    if obs_sha != expected_sha256:
        raise ValueError(
            "tool_schema_drift_detected: "
            f"expected={expected_sha256} observed={obs_sha!r} "
            f"(observed_tools={observed['tool_names']})"
        )
    return {
        "checked": True,
        "matched": True,
        "expected_tool_schema_sha256": expected_sha256,
        "observed_tool_schema_sha256": obs_sha,
        "tool_count": observed["tool_count"],
    }


def compute_frozen_judge_digest(
    *,
    scorer_template_argv: list[str],
    scorer_argv: list[str],
    workspace: Path,
    external_state: Path,
) -> str:
    """Compute a path-relocation-invariant SHA-256 over scorer template and local judge files."""
    if len(scorer_template_argv) != len(scorer_argv):
        raise ValueError("scorer_template_argv and scorer_argv must have equal length")
    ws_root = workspace.resolve(strict=True)
    ext_root = external_state.resolve(strict=True)
    file_hashes: list[dict[str, Any]] = []
    for idx, (tpl_tok, raw_tok) in enumerate(zip(scorer_template_argv, scorer_argv, strict=True)):
        candidate_raws = [raw_tok]
        if idx > 0 and "=" in raw_tok and not raw_tok.startswith(("/", "=")):
            _, value_part = raw_tok.split("=", 1)
            if value_part:
                candidate_raws.append(value_part)
        resolved_file: Path | None = None
        for raw_candidate in candidate_raws:
            cand = Path(raw_candidate)
            if not cand.is_absolute():
                ws_cand = ws_root / cand
                ext_cand = ext_root / cand
                if ws_cand.is_file() and not ws_cand.is_symlink():
                    cand = ws_cand
                elif ext_cand.is_file() and not ext_cand.is_symlink():
                    cand = ext_cand
                else:
                    # Relative scorer tokens not found under either archive root must not fall back
                    # to the caller's process CWD, or verification from another directory will drift.
                    continue
            if cand.is_file() and not cand.is_symlink():
                if idx == 0:
                    # System executables (e.g. @PYTHON or /usr/bin/env) outside both archive roots are
                    # already represented via scorer_template_argv; executable judge scripts inside
                    # workspace or external_state MUST be content-hashed.
                    resolved_cand = cand.resolve()
                    if not (
                        resolved_cand.is_relative_to(ws_root)
                        or resolved_cand.is_relative_to(ext_root)
                    ):
                        continue
                resolved_file = cand
                break
        if resolved_file is not None:
            file_hashes.append(
                {
                    "index": idx,
                    "template_token": tpl_tok,
                    "file_sha256": _sha256_file(resolved_file),
                }
            )
    return _canonical_sha256(
        {
            "schema_version": "bench_ckpt_frozen_judge_v0",
            "scorer_template_argv": scorer_template_argv,
            "referenced_files": file_hashes,
        }
    )


def _evaluate_paired_eligibility(
    score: float,
    *,
    max_possible_score: float | None,
    score_polarity: str,
) -> dict[str, Any]:
    if score_polarity not in _SCORE_POLARITIES:
        raise ValueError(f"score_polarity must be one of {sorted(_SCORE_POLARITIES)}")
    if max_possible_score is None:
        return {
            "paired_eligible": True,
            "paired_ineligible_reason": None,
            "max_possible_score": None,
            "score_polarity": score_polarity,
        }
    if isinstance(max_possible_score, bool) or not isinstance(max_possible_score, (int, float)) or not math.isfinite(float(max_possible_score)):
        raise ValueError("max_possible_score must be a finite number when provided")
    bound = float(max_possible_score)
    saturated = (
        score >= bound - 1e-12
        if score_polarity == "higher_is_better"
        else score <= bound + 1e-12
    )
    return {
        "paired_eligible": not saturated,
        "paired_ineligible_reason": "score_already_saturated" if saturated else None,
        "max_possible_score": bound,
        "score_polarity": score_polarity,
    }


def _validate_non_summary_workspace(workspace: Path) -> dict[str, Any]:
    """Reject empty or summary-only directories that lack real code/artifacts."""
    workspace = _physical(workspace, must_exist=True)
    if not workspace.is_dir():
        raise ValueError("Workspace source must be a directory")
    file_count = 0
    substantive_files: list[str] = []
    for root, dirs, files in os.walk(workspace):
        dirs.sort()
        files.sort()
        for name in files:
            full = Path(root) / name
            if full.is_symlink():
                raise ValueError(f"Workspace contains unsupported symlink: {full.name}")
            rel = full.relative_to(workspace).as_posix()
            file_count += 1
            lower = name.lower()
            suffix = full.suffix.lower()
            if lower not in _SUMMARY_ONLY_NAMES and (suffix not in _SUMMARY_ONLY_EXTENSIONS or full.stat().st_size > 0 and suffix not in {".json"}):
                substantive_files.append(rel)
    if file_count == 0 or not substantive_files:
        raise ValueError(
            "summary_only_archive_rejected: workspace must contain real source/build files, not only summary JSONs"
        )
    return {
        "file_count": file_count,
        "substantive_file_count": len(substantive_files),
        "sample_files": substantive_files[:8],
    }


def _extract_event_seq_and_turn_id(event: dict[str, Any]) -> tuple[int | None, str | None]:
    """Extract monotonic sequence index and optional turn_id from LoopX or native Codex JSONL."""
    ev_seq = event.get("seq")
    if type(ev_seq) is not int or ev_seq < 0:
        ev_ordinal = event.get("ordinal")
        ev_seq = ev_ordinal if type(ev_ordinal) is int and ev_ordinal >= 0 else None
    ev_turn = event.get("turn_id")
    if not isinstance(ev_turn, str) or not ev_turn:
        payload = event.get("payload")
        if isinstance(payload, dict):
            cand = payload.get("turn_id") or payload.get("root_turn_id")
            ev_turn = cand if isinstance(cand, str) and cand else None
        else:
            ev_turn = None
    return ev_seq, ev_turn


def extract_visible_history_prefix(
    rollout_path: Path,
    *,
    turn_id: str,
    seq: int,
) -> tuple[list[dict[str, Any]], str]:
    """Read a native rollout JSONL and slice exact visible prefix up to (turn_id, seq).

    Supports both normalized LoopX event logs (top-level ``seq`` + ``turn_id``)
    and native Codex rollout JSONL (top-level ``ordinal`` + ``payload.turn_id``).
    Rejects missing/empty/summary-only files that lack real event sequence numbers
    or do not reach the requested ``(turn_id, seq)`` boundary.
    """
    rollout_path = _physical(rollout_path, must_exist=True)
    if not rollout_path.is_file():
        raise ValueError("Native rollout source must be a regular file")
    if not isinstance(turn_id, str) or not _SAFE_TOKEN_RE.fullmatch(turn_id):
        raise ValueError("turn_id must be a valid non-empty identifier")
    if type(seq) is not int or seq < 0:
        raise ValueError("seq must be a non-negative integer")

    prefix_events: list[dict[str, Any]] = []
    boundary_found = False
    has_native_codex_schema = None
    raw_lines = rollout_path.read_text(encoding="utf-8").splitlines()
    for line_no, raw_line in enumerate(raw_lines, start=1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            event = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Malformed JSONL at rollout line {line_no}") from exc
        if not isinstance(event, dict):
            raise ValueError(f"Rollout line {line_no} must be a JSON object")
        native = "ordinal" in event
        if has_native_codex_schema is None:
            has_native_codex_schema = native
        if native != has_native_codex_schema or (native and "seq" in event):
            raise ValueError("Mixed sequence formats in rollout prefix")
        if native and event["ordinal"] != len(prefix_events):
            raise ValueError("Native rollout must have contiguous ordinals starting at zero")
        ev_seq, ev_turn = _extract_event_seq_and_turn_id(event)
        if ev_seq is None:
            raise ValueError(
                f"summary_only_archive_rejected: rollout line {line_no} lacks required integer seq/ordinal"
            )
        if not has_native_codex_schema and ev_turn is None:
            raise ValueError(
                f"summary_only_archive_rejected: rollout line {line_no} lacks required string turn_id"
            )
        if ev_seq > seq:
            break
        prefix_events.append(event)
        if ev_turn == turn_id and ev_seq == seq:
            if native:
                payload = event.get("payload")
                if (
                    event.get("type") != "event_msg"
                    or not isinstance(payload, dict)
                    or payload.get("type") != "task_complete"
                    or payload.get("turn_id") != turn_id
                ):
                    raise ValueError("Native boundary requires task_complete for the exact turn")
            boundary_found = True
            break

    if not prefix_events or not boundary_found:
        raise ValueError(
            f"summary_only_archive_rejected: rollout does not contain exact boundary (turn_id={turn_id}, seq={seq})"
        )

    visible_sha256 = _canonical_sha256(prefix_events)
    return prefix_events, visible_sha256


def _check_session_copies(external_state: Path, visible_sha256: str) -> None:
    """The bundle has only one witnessed cursor, including for raw worker copies."""
    for path in (external_state / "terminal_sessions").rglob("*.jsonl"):
        with path.open(encoding="utf-8") as stream:
            events = [json.loads(line) for line in stream if line.strip()]
        if _canonical_sha256(events) != visible_sha256:
            raise ValueError("Unverified terminal session outside the visible history prefix")


def _check_embedded_settlements(authority: Path, settled: set[str]) -> None:
    """Cross-check captured worker journals without modifying any authority state."""
    if not authority.exists():
        return
    if (authority / "benchmark-pending-turn.json").exists():
        raise ValueError("Checkpoint contains a pending benchmark turn")
    seen = set()
    for path in authority.glob("goals/*/turns/*.json"):
        entry = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(entry, dict) or entry.get("status") != "committed":
            raise ValueError("Checkpoint contains an uncommitted turn")
        try:
            if entry["quota_spend"]["appended"] is False:
                continue
            receipt = entry["receipt"]
            effect = receipt["settlement_effect_id"]
            identity = entry["plan"]["transaction"]["settlement_plan"]["identity"]
            if (
                entry["quota_spend"]["appended"] is not True
                or receipt["ok"] is not True
                or not entry["turn_key"]
                or receipt["turn_key"] != entry["turn_key"]
                or not isinstance(effect, str)
                or not effect
                or effect != identity["effect_id"]
            ):
                raise ValueError("Checkpoint settlement receipt mismatch")
        except (KeyError, TypeError) as exc:
            raise ValueError("Incomplete checkpoint settlement receipt") from exc
        seen.add(effect)
    if not seen or not seen.issubset(settled):
        raise ValueError("Checkpoint replay barrier lacks verified settlement coverage")


def _validate_loopx_state_dir(loopx_state_dir: Path) -> dict[str, Any]:
    """Validate that LoopX Todo/Quota/Cooldown ledger state is present."""
    loopx_state_dir = _physical(loopx_state_dir, must_exist=True)
    if not loopx_state_dir.is_dir():
        raise ValueError("loopx_state must be a directory containing ledger snapshots")
    required = ("todos.json", "quota.json", "cooldown.json")
    missing = [name for name in required if not (loopx_state_dir / name).is_file()]
    if missing:
        raise ValueError(f"loopx_state missing required ledger files: {', '.join(missing)}")
    todos = json.loads((loopx_state_dir / "todos.json").read_text(encoding="utf-8"))
    quota = json.loads((loopx_state_dir / "quota.json").read_text(encoding="utf-8"))
    cooldown = json.loads((loopx_state_dir / "cooldown.json").read_text(encoding="utf-8"))
    if not isinstance(todos, (dict, list)) or not isinstance(quota, dict) or not isinstance(cooldown, dict):
        raise ValueError("loopx_state ledger files must be valid JSON structures")
    settled_effects = quota.get("settled_effect_ids", [])
    if not isinstance(settled_effects, list) or any(not isinstance(item, str) or not item for item in settled_effects):
        raise ValueError("loopx_state quota.json settled_effect_ids must be a list of non-empty strings")
    _check_embedded_settlements(loopx_state_dir / "terminal_authority", set(settled_effects))
    return {
        "ledger_files": list(required),
        "settled_effect_ids": sorted(set(settled_effects)),
    }


def _run_independent_scorer(
    scorer_argv: list[str],
    *,
    workspace: Path,
    external_state: Path,
    timeout_seconds: float = 120.0,
) -> dict[str, Any]:
    """Execute independent deterministic scorer and parse JSON score output."""
    if not isinstance(scorer_argv, list) or not scorer_argv or any(not isinstance(a, str) or not a for a in scorer_argv):
        raise ValueError("scorer_argv must be a non-empty argv list of strings")
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("scorer timeout must be finite and positive")

    env = {
        **os.environ,
        "BENCH_CKPT_WORKSPACE": str(workspace),
        "BENCH_CKPT_EXTERNAL_STATE": str(external_state),
        "PYTHONHASHSEED": "0",
    }
    started = time.monotonic()
    completed = subprocess.run(
        scorer_argv,
        cwd=str(workspace),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout_seconds,
        check=False,
    )
    elapsed = time.monotonic() - started
    if completed.returncode != 0:
        raise RuntimeError(
            f"Independent scorer failed (exit={completed.returncode}): {completed.stderr.strip()[:400]}"
        )
    stdout = completed.stdout.strip()
    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    if not lines:
        raise ValueError("Independent scorer produced empty stdout")
    try:
        parsed = json.loads(lines[-1])
    except json.JSONDecodeError as exc:
        raise ValueError(f"Independent scorer must emit a JSON object on stdout: {lines[-1][:200]}") from exc
    if not isinstance(parsed, dict) or "score" not in parsed:
        raise ValueError("Independent scorer JSON output must contain numeric 'score'")
    score = parsed["score"]
    if type(score) not in (int, float) or not math.isfinite(float(score)):
        raise ValueError(f"Independent scorer returned non-finite score: {score!r}")
    return {
        "score": float(score),
        "metrics": parsed.get("metrics") if isinstance(parsed.get("metrics"), dict) else {},
        "passed": bool(parsed.get("passed", True)),
        "elapsed_seconds": round(elapsed, 6),
        "raw_output_sha256": hashlib.sha256(lines[-1].encode("utf-8")).hexdigest(),
    }


_SYSTEM_EXE_DIRS = (Path("/bin"), Path("/usr/bin"), Path("/usr/local/bin"))


def _is_allowed_system_executable(path: Path) -> bool:
    if not path.is_absolute():
        return False
    return any(path.is_relative_to(root) for root in _SYSTEM_EXE_DIRS)


def _relocate_path_value(
    raw_value: str,
    *,
    workspace_resolved: Path,
    external_resolved: Path,
    allow_system_exe: bool,
    full_token: str,
) -> str:
    if not raw_value:
        return raw_value
    if raw_value == sys.executable:
        return "{PYTHON}"
    if raw_value.startswith(("~/", "file://")) or any(
        marker in raw_value for marker in ("=/", ",/")
    ) or ("://" not in raw_value and f"{os.pathsep}/" in raw_value):
        raise ValueError(
            f"unrelocatable_scorer_arg: scorer argument {full_token!r} uses an unsupported non-relocatable path form"
        )
    candidate = Path(raw_value)
    if candidate.is_absolute():
        if candidate.exists() and candidate.resolve() == Path(sys.executable).resolve():
            return "{PYTHON}"
        resolved = candidate.resolve()
        try:
            rel = resolved.relative_to(workspace_resolved)
            return "{WORKSPACE}" if rel == Path(".") else "{WORKSPACE}/" + rel.as_posix()
        except ValueError:
            pass
        try:
            rel = resolved.relative_to(external_resolved)
            return "{EXTERNAL_STATE}" if rel == Path(".") else "{EXTERNAL_STATE}/" + rel.as_posix()
        except ValueError:
            pass
        if allow_system_exe and _is_allowed_system_executable(candidate) and candidate.is_file() and os.access(candidate, os.X_OK):
            return raw_value
        raise ValueError(
            f"unrelocatable_scorer_arg: scorer argument {full_token!r} references external path outside workspace and external_state"
        )
    if ".." in candidate.parts:
        resolved = (workspace_resolved / candidate).resolve()
        try:
            rel = resolved.relative_to(workspace_resolved)
            return "{WORKSPACE}" if rel == Path(".") else "{WORKSPACE}/" + rel.as_posix()
        except ValueError:
            pass
        try:
            rel = resolved.relative_to(external_resolved)
            return "{EXTERNAL_STATE}" if rel == Path(".") else "{EXTERNAL_STATE}/" + rel.as_posix()
        except ValueError:
            pass
        raise ValueError(
            f"unrelocatable_scorer_arg: relative scorer argument {full_token!r} escapes workspace and external_state"
        )
    return raw_value


def _relative_scorer_argv(scorer_argv: list[str], *, workspace: Path, external_state: Path) -> list[str]:
    """Normalize scorer argv so restored clones run against their own materialized trees.

    Rewrites both standalone path arguments and ``key=value`` option arguments
    targeting ``workspace`` or ``external_state``, and fails closed before
    packing if any argument points to an un-relocatable external path.
    """
    if not isinstance(scorer_argv, list) or not scorer_argv or any(not isinstance(a, str) or not a for a in scorer_argv):
        raise ValueError("scorer_argv must be a non-empty argv list of strings")
    workspace_resolved = workspace.resolve()
    external_resolved = external_state.resolve()
    rewritten: list[str] = []
    for idx, token in enumerate(scorer_argv):
        if "=" in token and not token.startswith(("/", "=")):
            prefix, value = token.split("=", 1)
            relocated = _relocate_path_value(
                value,
                workspace_resolved=workspace_resolved,
                external_resolved=external_resolved,
                allow_system_exe=False,
                full_token=token,
            )
            rewritten.append(f"{prefix}={relocated}")
            continue
        rewritten.append(
            _relocate_path_value(
                token,
                workspace_resolved=workspace_resolved,
                external_resolved=external_resolved,
                allow_system_exe=(idx == 0),
                full_token=token,
            )
        )
    return rewritten


def _expand_template_value(
    value: str,
    *,
    workspace: Path,
    external_state: Path,
    allow_system_exe: bool,
    full_token: str,
) -> str:
    if value == "{PYTHON}":
        return sys.executable
    if value == "{WORKSPACE}":
        return str(workspace)
    if value.startswith("{WORKSPACE}/"):
        rel = Path(value[len("{WORKSPACE}/"):])
        if rel.is_absolute() or ".." in rel.parts:
            raise ValueError(f"unrelocatable_scorer_arg: invalid workspace template {full_token!r}")
        return str(workspace / rel)
    if value == "{EXTERNAL_STATE}":
        return str(external_state)
    if value.startswith("{EXTERNAL_STATE}/"):
        rel = Path(value[len("{EXTERNAL_STATE}/"):])
        if rel.is_absolute() or ".." in rel.parts:
            raise ValueError(f"unrelocatable_scorer_arg: invalid external_state template {full_token!r}")
        return str(external_state / rel)
    if value.startswith(("~/", "file://")) or any(
        marker in value for marker in ("=/", ",/")
    ) or ("://" not in value and f"{os.pathsep}/" in value):
        raise ValueError(f"unrelocatable_scorer_arg: non-relocatable template token {full_token!r}")
    candidate = Path(value)
    if candidate.is_absolute():
        if allow_system_exe and _is_allowed_system_executable(candidate):
            return value
        raise ValueError(
            f"unrelocatable_scorer_arg: scorer template {full_token!r} retains an external absolute path"
        )
    if ".." in candidate.parts:
        raise ValueError(
            f"unrelocatable_scorer_arg: scorer template {full_token!r} contains parent directory traversal"
        )
    return value


def _materialize_scorer_argv(template_argv: list[str], *, workspace: Path, external_state: Path) -> list[str]:
    if not isinstance(template_argv, list) or not template_argv or any(not isinstance(a, str) or not a for a in template_argv):
        raise ValueError("scorer_template_argv must be a non-empty list of strings")
    resolved: list[str] = []
    for idx, token in enumerate(template_argv):
        if "=" in token and not token.startswith(("/", "=", "{")):
            prefix, value = token.split("=", 1)
            expanded = _expand_template_value(
                value,
                workspace=workspace,
                external_state=external_state,
                allow_system_exe=False,
                full_token=token,
            )
            resolved.append(f"{prefix}={expanded}")
            continue
        resolved.append(
            _expand_template_value(
                token,
                workspace=workspace,
                external_state=external_state,
                allow_system_exe=(idx == 0),
                full_token=token,
            )
        )
    return resolved


def pack_bench_ckpt(
    *,
    destination: Path,
    task_id: str,
    stage: str,
    workspace: Path,
    external_state: Path,
    rollout_path: Path,
    turn_id: str,
    seq: int,
    loopx_state: Path,
    scorer_argv: list[str],
    dead_end_fingerprints: list[str] | None = None,
    elapsed_wall_seconds: float = 0.0,
    active_compute_seconds: float | None = None,
    effective_turns: int = 0,
    scorer_timeout_seconds: float = 120.0,
    tool_schema: Any = None,
    max_possible_score: float | None = None,
    score_polarity: str = "higher_is_better",
    extra_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Pack and seal a self-contained entity benchmark checkpoint in one command."""
    if not isinstance(task_id, str) or not _SAFE_TOKEN_RE.fullmatch(task_id):
        raise ValueError("task_id must be a valid non-empty identifier")
    if not isinstance(stage, str) or not _SAFE_TOKEN_RE.fullmatch(stage):
        raise ValueError("stage must be a valid non-empty identifier")
    if (
        isinstance(elapsed_wall_seconds, bool)
        or not isinstance(elapsed_wall_seconds, (int, float))
        or not math.isfinite(float(elapsed_wall_seconds))
        or float(elapsed_wall_seconds) < 0.0
    ):
        raise ValueError("elapsed_wall_seconds must be a finite non-negative number")
    if isinstance(effective_turns, bool) or not isinstance(effective_turns, int) or effective_turns < 0:
        raise ValueError("effective_turns must be a non-negative integer")
    if active_compute_seconds is not None:
        if (
            isinstance(active_compute_seconds, bool)
            or not isinstance(active_compute_seconds, (int, float))
            or not math.isfinite(float(active_compute_seconds))
            or float(active_compute_seconds) < 0.0
        ):
            raise ValueError("active_compute_seconds must be a finite non-negative number")
        if float(elapsed_wall_seconds) > 0.0 and float(active_compute_seconds) > float(elapsed_wall_seconds) + 1e-6:
            raise ValueError("active_compute_seconds cannot exceed elapsed_wall_seconds")
    destination = _physical(destination, must_exist=False)
    workspace = _physical(workspace, must_exist=True)
    external_state = _physical(external_state, must_exist=True)
    if not external_state.is_dir():
        raise ValueError("external_state must be a directory")
    workspace_summary = _validate_non_summary_workspace(workspace)
    loopx_summary = _validate_loopx_state_dir(loopx_state)
    prefix_events, visible_history_sha256 = extract_visible_history_prefix(
        rollout_path, turn_id=turn_id, seq=seq
    )
    tool_schema_fp = extract_tool_schema_fingerprint(
        prefix_events, explicit_tool_schema=tool_schema
    )
    _check_session_copies(external_state, visible_history_sha256)
    scorer_template = _relative_scorer_argv(
        scorer_argv, workspace=workspace, external_state=external_state
    )
    frozen_judge_digest = compute_frozen_judge_digest(
        scorer_template_argv=scorer_template,
        scorer_argv=scorer_argv,
        workspace=workspace,
        external_state=external_state,
    )
    score_receipt = _run_independent_scorer(
        scorer_argv,
        workspace=workspace,
        external_state=external_state,
        timeout_seconds=scorer_timeout_seconds,
    )
    paired_eligibility = _evaluate_paired_eligibility(
        float(score_receipt["score"]),
        max_possible_score=max_possible_score,
        score_polarity=score_polarity,
    )
    normalized_dead_ends = sorted(
        {str(fp).strip() for fp in (dead_end_fingerprints or []) if str(fp).strip()}
    )

    with tempfile.TemporaryDirectory(prefix="bench-ckpt-stage-", dir=str(destination.parent)) as tmp_dir:
        stage_root = Path(tmp_dir).resolve(strict=True)
        session_dir = stage_root / "native_session"
        session_dir.mkdir(mode=0o700)
        frozen_rollout = session_dir / "rollout-prefix.jsonl"
        frozen_rollout.write_text(
            "".join(json.dumps(ev, sort_keys=True, ensure_ascii=True) + "\n" for ev in prefix_events),
            encoding="utf-8",
        )
        frozen_rollout.chmod(0o600)
        session_meta = {
            "turn_id": turn_id,
            "seq": seq,
            "event_count": len(prefix_events),
            "rollout_filename": "rollout-prefix.jsonl",
            "rollout_sha256": _sha256_file(frozen_rollout),
            "visible_history_sha256": visible_history_sha256,
            "tool_schema_sha256": tool_schema_fp["tool_schema_sha256"],
            "tool_schema_source": tool_schema_fp["source"],
            "tool_names": tool_schema_fp["tool_names"],
            "tool_count": tool_schema_fp["tool_count"],
        }
        (session_dir / "session-prefix-meta.json").write_text(
            json.dumps(session_meta, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )

        receipt_dir = stage_root / "score_receipt"
        receipt_dir.mkdir(mode=0o700)
        receipt_payload = {
            "schema_version": "bench_ckpt_score_receipt_v0",
            "task_id": task_id,
            "stage": stage,
            "scorer_template_argv": scorer_template,
            "frozen_judge_digest": frozen_judge_digest,
            "score": score_receipt["score"],
            "metrics": score_receipt["metrics"],
            "passed": score_receipt["passed"],
            "raw_output_sha256": score_receipt["raw_output_sha256"],
            "elapsed_seconds": score_receipt["elapsed_seconds"],
            "captured_at_epoch": round(time.time(), 3),
        }
        receipt_file = receipt_dir / "score-receipt.json"
        receipt_file.write_text(
            json.dumps(receipt_payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )

        components = [
            {"id": "workspace", "source_path": str(workspace)},
            {"id": "external_state", "source_path": str(external_state)},
            {"id": "native_session", "source_path": str(session_dir)},
            {"id": "loopx_state", "source_path": str(loopx_state)},
            {"id": "score_receipt", "source_path": str(receipt_dir)},
        ]
        probe = effect_runtime_result(
            "runtime.checkpoint_artifacts",
            {"action": "probe", "components": components},
            timeout=120,
            retry_safe=False,
            large_local_snapshot=True,
        )
        point_metadata = {
            "schema_version": BENCH_CKPT_SCHEMA,
            "task_id": task_id,
            "stage": stage,
            "entity_archive_verified": True,
            "workspace_summary": workspace_summary,
            "native_session": session_meta,
            "loopx_state": loopx_summary,
            "score_receipt": receipt_payload,
            "paired_eligibility": paired_eligibility,
            "dead_end_fingerprints": normalized_dead_ends,
            "elapsed_wall_seconds": float(elapsed_wall_seconds),
            "active_compute_seconds": (
                float(active_compute_seconds) if active_compute_seconds is not None else None
            ),
            "effective_turns": int(effective_turns),
            **({"extra_metadata": extra_metadata} if extra_metadata else {}),
        }
        captured = effect_runtime_result(
            "runtime.checkpoint_artifacts",
            {
                "action": "capture",
                "destination": str(destination),
                "components": components,
                "point_metadata": point_metadata,
                "expected_source_sha256": probe["source_sha256"],
            },
            timeout=120,
            retry_safe=False,
            large_local_snapshot=True,
        )

    return {
        "schema_version": BENCH_CKPT_SCHEMA,
        "destination": str(destination),
        "checkpoint_sha256": captured["sha256"],
        "task_id": task_id,
        "stage": stage,
        "turn_id": turn_id,
        "seq": seq,
        "visible_history_sha256": visible_history_sha256,
        "tool_schema_sha256": tool_schema_fp["tool_schema_sha256"],
        "tool_names": tool_schema_fp["tool_names"],
        "frozen_judge_digest": frozen_judge_digest,
        "score": score_receipt["score"],
        "score_polarity": paired_eligibility["score_polarity"],
        "paired_eligible": paired_eligibility["paired_eligible"],
        "paired_ineligible_reason": paired_eligibility["paired_ineligible_reason"],
        "active_compute_seconds": (
            float(active_compute_seconds) if active_compute_seconds is not None else None
        ),
        "dead_end_count": len(normalized_dead_ends),
        "settled_effect_count": len(loopx_summary["settled_effect_ids"]),
    }


def verify_bench_ckpt(root: Path, *, expected_sha256: str | None = None) -> dict[str, Any]:
    """Verify TS artifact SHA-256 integrity plus entity completeness (reject summary-only)."""
    root = _physical(root, must_exist=True)
    manifest_path = root / "checkpoint.json"
    if not manifest_path.is_file():
        raise ValueError("Checkpoint root missing checkpoint.json")
    manifest = json.loads(manifest_path.read_bytes())
    sha256 = expected_sha256 or manifest.get("sha256")
    if not isinstance(sha256, str) or not _HEX64_RE.fullmatch(sha256):
        raise ValueError("Checkpoint manifest lacks valid 64-hex sha256")
    verified = effect_runtime_result(
        "runtime.checkpoint_artifacts",
        {"action": "verify", "root": str(root), "expected_sha256": sha256},
        timeout=120,
        large_local_snapshot=True,
    )
    if not verified.get("integrity_verified"):
        raise ValueError("TS runtime.checkpoint_artifacts integrity verification failed")

    metadata = manifest.get("point_metadata")
    if not isinstance(metadata, dict) or metadata.get("schema_version") != BENCH_CKPT_SCHEMA:
        raise ValueError("Checkpoint point_metadata does not match bench_ckpt_manifest_v0")

    component_ids = {entry["id"] for entry in manifest.get("components", []) if isinstance(entry, dict)}
    required_components = {"workspace", "external_state", "native_session", "loopx_state", "score_receipt"}
    missing = sorted(required_components - component_ids)
    if missing:
        raise ValueError(f"summary_only_archive_rejected: missing required components {missing}")

    ws_summary = _validate_non_summary_workspace(root / "components" / "workspace")
    loopx_summary = _validate_loopx_state_dir(root / "components" / "loopx_state")

    session_meta = metadata.get("native_session")
    if not isinstance(session_meta, dict):
        raise ValueError("summary_only_archive_rejected: missing native_session metadata")
    rollout_file = root / "components" / "native_session" / str(session_meta.get("rollout_filename", ""))
    prefix, observed_history_sha = extract_visible_history_prefix(
        rollout_file,
        turn_id=str(session_meta.get("turn_id", "")),
        seq=int(session_meta.get("seq", -1)),
    )
    with rollout_file.open(encoding="utf-8") as stream:
        event_count = sum(bool(line.strip()) for line in stream)
    if len(prefix) != session_meta.get("event_count") or len(prefix) != event_count:
        raise ValueError("Frozen rollout must contain exactly the visible history prefix")
    if observed_history_sha != session_meta.get("visible_history_sha256"):
        raise ValueError("visible_history_sha256 mismatch against materialized rollout prefix")

    _check_session_copies(root / "components" / "external_state", observed_history_sha)
    receipt_file = root / "components" / "score_receipt" / "score-receipt.json"
    if not receipt_file.is_file():
        raise ValueError("Checkpoint missing score-receipt.json")
    score_receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
    if score_receipt != metadata.get("score_receipt"):
        raise ValueError("Materialized score-receipt.json differs from point_metadata.score_receipt")
    scorer_template = list(score_receipt.get("scorer_template_argv", []))
    materialized_scorer = _materialize_scorer_argv(
        scorer_template,
        workspace=root / "components" / "workspace",
        external_state=root / "components" / "external_state",
    )
    sealed_judge_digest = score_receipt.get("frozen_judge_digest")
    if isinstance(sealed_judge_digest, str) and sealed_judge_digest:
        observed_judge_digest = compute_frozen_judge_digest(
            scorer_template_argv=scorer_template,
            scorer_argv=materialized_scorer,
            workspace=root / "components" / "workspace",
            external_state=root / "components" / "external_state",
        )
        if observed_judge_digest != sealed_judge_digest:
            raise ValueError(
                f"frozen_judge_drift_detected: expected={sealed_judge_digest} observed={observed_judge_digest}"
            )
    else:
        sealed_judge_digest = None

    sealed_tool_sha = session_meta.get("tool_schema_sha256")
    if session_meta.get("tool_schema_source") == "rollout_prefix":
        observed_tool_fp = extract_tool_schema_fingerprint(prefix)
        if observed_tool_fp["tool_schema_sha256"] != sealed_tool_sha:
            raise ValueError(
                f"tool_schema_drift_detected: sealed={sealed_tool_sha!r} "
                f"observed={observed_tool_fp['tool_schema_sha256']!r}"
            )

    paired_elig = metadata.get("paired_eligibility")
    if paired_elig is not None and not isinstance(paired_elig, dict):
        raise ValueError("paired_eligibility in manifest must be a JSON object when present")
    raw_paired_eligible = paired_elig.get("paired_eligible", True) if isinstance(paired_elig, dict) else True
    if not isinstance(raw_paired_eligible, bool):
        raise ValueError(
            f"Invalid paired_eligibility.paired_eligible in manifest (expected bool): {raw_paired_eligible!r}"
        )
    paired_eligible = raw_paired_eligible
    raw_ineligible_reason = (
        paired_elig.get("paired_ineligible_reason") if isinstance(paired_elig, dict) else None
    )
    if raw_ineligible_reason is not None and (
        not isinstance(raw_ineligible_reason, str) or not raw_ineligible_reason.strip()
    ):
        raise ValueError(
            f"Invalid paired_eligibility.paired_ineligible_reason in manifest: {raw_ineligible_reason!r}"
        )
    paired_ineligible_reason = raw_ineligible_reason.strip() if isinstance(raw_ineligible_reason, str) else None
    if paired_ineligible_reason is not None and paired_eligible:
        raise ValueError(
            "Contradictory paired_eligibility in manifest: paired_eligible=true with paired_ineligible_reason set"
        )
    raw_polarity = paired_elig.get("score_polarity") if isinstance(paired_elig, dict) else None
    if raw_polarity is not None and raw_polarity not in _SCORE_POLARITIES:
        raise ValueError(f"Invalid paired_eligibility.score_polarity in manifest: {raw_polarity!r}")
    score_polarity = str(raw_polarity) if raw_polarity is not None else None

    return {
        "ok": True,
        "integrity_verified": True,
        "entity_archive_verified": True,
        "checkpoint_sha256": sha256,
        "task_id": metadata["task_id"],
        "stage": metadata["stage"],
        "turn_id": session_meta["turn_id"],
        "seq": session_meta["seq"],
        "visible_history_sha256": observed_history_sha,
        "tool_schema_sha256": sealed_tool_sha if isinstance(sealed_tool_sha, str) else None,
        "tool_names": list(session_meta.get("tool_names", []))
        if isinstance(session_meta.get("tool_names"), list)
        else [],
        "frozen_judge_digest": sealed_judge_digest,
        "score": float(score_receipt["score"]),
        "score_polarity": score_polarity,
        "paired_eligible": bool(paired_eligible),
        "paired_ineligible_reason": paired_ineligible_reason,
        "active_compute_seconds": metadata.get("active_compute_seconds"),
        "workspace_file_count": ws_summary["file_count"],
        "settled_effect_ids": loopx_summary["settled_effect_ids"],
        "dead_end_fingerprints": list(metadata.get("dead_end_fingerprints", [])),
        "manifest": manifest,
    }


@contextmanager
def clone_exclusive_lock(clone_root: Path) -> Iterator[Path]:
    """Acquire a clone-private non-blocking exclusive lock; never share across clones."""
    lock_path = _physical(clone_root, must_exist=True) / "clone.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise ValueError("Clone lock must be an owner-only regular file")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(f"Clone lock contention detected on {lock_path}") from exc
        yield lock_path
    finally:
        os.close(fd)


def assert_not_historical_effect_replay(clone_root: Path, effect_id: str) -> None:
    """Fail closed if a restored clone attempts to replay a settled historical effect."""
    if not isinstance(effect_id, str) or not effect_id.strip():
        raise ValueError("effect_id must be a non-empty string")
    barrier_path = _physical(clone_root, must_exist=True) / "historical-effect-barrier.json"
    barrier = json.loads(barrier_path.read_text(encoding="utf-8"))
    historical = set(barrier.get("settled_effect_ids", []))
    if effect_id in historical:
        raise ValueError(
            f"historical_side_effect_replay_blocked: effect_id={effect_id} was already settled before checkpoint"
        )


def restore_bench_ckpt(
    *,
    checkpoint_root: Path,
    expected_sha256: str,
    destination: Path,
    mode: str = "managed_runtime",
    clone_id: str | None = None,
    scorer_timeout_seconds: float = 120.0,
    resume_tool_schema: Any = None,
) -> dict[str, Any]:
    """Materialize an isolated clean restore clone and verify exact score parity."""
    if mode not in BENCH_CKPT_RESTORE_MODES:
        raise ValueError(f"mode must be one of {BENCH_CKPT_RESTORE_MODES}")
    checkpoint_root = _physical(checkpoint_root, must_exist=True)
    destination = _physical(destination, must_exist=False)
    verified = verify_bench_ckpt(checkpoint_root, expected_sha256=expected_sha256)
    tool_schema_check = (
        assert_resume_tool_schema_match(verified["tool_schema_sha256"], resume_tool_schema)
        if resume_tool_schema is not None
        else {
            "checked": False,
            "matched": None,
            "expected_tool_schema_sha256": verified["tool_schema_sha256"],
            "observed_tool_schema_sha256": None,
            "reason": "resume_tool_schema_not_supplied",
        }
    )

    destination.mkdir(mode=0o700)
    materialized = destination / "materialized"
    effect_runtime_result(
        "runtime.checkpoint_artifacts",
        {
            "action": "materialize",
            "root": str(checkpoint_root),
            "expected_sha256": expected_sha256,
            "destination": str(materialized),
        },
        timeout=120,
        retry_safe=False,
        large_local_snapshot=True,
    )

    workspace_dst = destination / "workspace"
    external_dst = destination / "external_state"
    session_dst = destination / "native_session"
    loopx_dst = destination / "loopx_state"
    shutil.copytree(materialized / "components" / "workspace", workspace_dst, symlinks=False)
    shutil.copytree(materialized / "components" / "external_state", external_dst, symlinks=False)
    shutil.copytree(materialized / "components" / "native_session", session_dst, symlinks=False)
    shutil.copytree(materialized / "components" / "loopx_state", loopx_dst, symlinks=False)

    effective_clone_id = clone_id or f"{mode}-{hashlib.sha256(str(destination).encode()).hexdigest()[:12]}"
    if not _SAFE_TOKEN_RE.fullmatch(effective_clone_id):
        raise ValueError("clone_id must be a valid identifier")

    barrier_payload = {
        "schema_version": "bench_ckpt_effect_barrier_v0",
        "clone_id": effective_clone_id,
        "mode": mode,
        "source_checkpoint_sha256": expected_sha256,
        "visible_history_sha256": verified["visible_history_sha256"],
        "settled_effect_ids": verified["settled_effect_ids"],
    }
    barrier_path = destination / "historical-effect-barrier.json"
    barrier_path.write_text(json.dumps(barrier_payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    barrier_path.chmod(0o600)

    binding_payload = {
        "schema_version": "bench_ckpt_clone_binding_v0",
        "clone_id": effective_clone_id,
        "mode": mode,
        "clone_session_id": f"sess-{effective_clone_id}",
        "source_checkpoint_sha256": expected_sha256,
        "source_turn_id": verified["turn_id"],
        "source_seq": verified["seq"],
        "visible_history_sha256": verified["visible_history_sha256"],
        "tool_schema_sha256": verified["tool_schema_sha256"],
        "frozen_judge_digest": verified["frozen_judge_digest"],
        "isolated_lock_file": "clone.lock",
        "isolated_runtime_dir": "loopx_state",
        "isolated_workspace_dir": "workspace",
        "dead_end_fingerprints": verified["dead_end_fingerprints"],
    }
    binding_path = destination / "clone-binding.json"
    binding_path.write_text(json.dumps(binding_payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    binding_path.chmod(0o600)

    score_receipt = verified["manifest"]["point_metadata"]["score_receipt"]
    scorer_template = list(score_receipt["scorer_template_argv"])
    scorer_argv = _materialize_scorer_argv(
        scorer_template,
        workspace=workspace_dst,
        external_state=external_dst,
    )
    restored_judge_digest: str | None = None
    if verified["frozen_judge_digest"] is not None:
        restored_judge_digest = compute_frozen_judge_digest(
            scorer_template_argv=scorer_template,
            scorer_argv=scorer_argv,
            workspace=workspace_dst,
            external_state=external_dst,
        )
        if restored_judge_digest != verified["frozen_judge_digest"]:
            raise ValueError(
                f"frozen_judge_drift_detected: expected={verified['frozen_judge_digest']} "
                f"observed={restored_judge_digest}"
            )
    with clone_exclusive_lock(destination):
        restored_score = _run_independent_scorer(
            scorer_argv,
            workspace=workspace_dst,
            external_state=external_dst,
            timeout_seconds=scorer_timeout_seconds,
        )

    expected_score = float(verified["score"])
    exact_match = restored_score["score"] == expected_score
    if not exact_match:
        raise ValueError(
            f"clean_restore_score_mismatch: expected={expected_score!r} observed={restored_score['score']!r}"
        )

    return {
        "ok": True,
        "clone_id": effective_clone_id,
        "mode": mode,
        "destination": str(destination),
        "workspace": str(workspace_dst),
        "external_state": str(external_dst),
        "loopx_state": str(loopx_dst),
        "native_session": str(session_dst),
        "checkpoint_sha256": expected_sha256,
        "visible_history_sha256": verified["visible_history_sha256"],
        "tool_schema_sha256": verified["tool_schema_sha256"],
        "tool_schema_check": tool_schema_check,
        "frozen_judge_digest": restored_judge_digest,
        "score_polarity": verified["score_polarity"],
        "paired_eligible": verified["paired_eligible"],
        "paired_ineligible_reason": verified["paired_ineligible_reason"],
        "expected_score": expected_score,
        "restored_score": restored_score["score"],
        "score_exact_match": True,
        "scorer_elapsed_seconds": restored_score["elapsed_seconds"],
    }


def qualify_local_bench_ckpt(
    *,
    checkpoint_root: Path,
    expected_sha256: str,
    output_dir: Path,
    scorer_timeout_seconds: float = 120.0,
    resume_tool_schema: Any = None,
) -> dict[str, Any]:
    """Double independent clean restore + dual-mode Managed/Attached isolation proof."""
    checkpoint_root = _physical(checkpoint_root, must_exist=True)
    output_dir = _physical(output_dir, must_exist=False)
    verified = verify_bench_ckpt(checkpoint_root, expected_sha256=expected_sha256)
    if not verified["settled_effect_ids"]:
        raise ValueError("No historical effect available for replay qualification")
    output_dir.mkdir(mode=0o700)

    managed_dir = output_dir / "restore-a-managed"
    attached_dir = output_dir / "restore-b-attached"

    restore_a = restore_bench_ckpt(
        checkpoint_root=checkpoint_root,
        expected_sha256=expected_sha256,
        destination=managed_dir,
        mode="managed_runtime",
        clone_id="qualify-managed-a",
        scorer_timeout_seconds=scorer_timeout_seconds,
        resume_tool_schema=resume_tool_schema,
    )
    restore_b = restore_bench_ckpt(
        checkpoint_root=checkpoint_root,
        expected_sha256=expected_sha256,
        destination=attached_dir,
        mode="attached_worktree",
        clone_id="qualify-attached-b",
        scorer_timeout_seconds=scorer_timeout_seconds,
        resume_tool_schema=resume_tool_schema,
    )

    # Prove simultaneous dual-mode lock isolation + mutation isolation.
    with clone_exclusive_lock(managed_dir) as lock_a, clone_exclusive_lock(attached_dir) as lock_b:
        if lock_a.resolve() == lock_b.resolve():
            raise RuntimeError("Dual-mode clones unexpectedly shared a lock path")
        probe_file = managed_dir / "workspace" / ".isolation-probe.tmp"
        probe_file.write_text("managed-only-mutation\n", encoding="utf-8")
        if (attached_dir / "workspace" / ".isolation-probe.tmp").exists():
            raise RuntimeError("Workspace mutation leaked from managed clone into attached clone")
        if (checkpoint_root / "components" / "workspace" / ".isolation-probe.tmp").exists():
            raise RuntimeError("Workspace mutation leaked into sealed checkpoint")
        probe_file.unlink()

    # Prove historical side-effect replay barrier rejects historical settled effect IDs.
    settled_ids = verified["settled_effect_ids"]
    fresh_id = "fresh-post-ckpt-effect-001"
    while fresh_id in settled_ids:
        fresh_id += "-new"
    for clone_dir in (managed_dir, attached_dir):
        for effect_id in settled_ids:
            try:
                assert_not_historical_effect_replay(clone_dir, effect_id)
            except ValueError as err:
                if "historical_side_effect_replay_blocked" not in str(err):
                    raise
            else:
                raise RuntimeError("Historical side-effect replay was not rejected")
        assert_not_historical_effect_replay(clone_dir, fresh_id)

    # Re-verify sealed checkpoint integrity after dual restores.
    reverified = verify_bench_ckpt(checkpoint_root, expected_sha256=expected_sha256)
    score_match = (
        restore_a["restored_score"] == restore_b["restored_score"] == float(verified["score"])
    )
    if not score_match:
        raise RuntimeError("Double clean restore failed 100% score match")

    receipt = {
        "schema_version": BENCH_CKPT_QUALIFICATION_SCHEMA,
        "passed": True,
        "checkpoint_sha256": expected_sha256,
        "task_id": verified["task_id"],
        "stage": verified["stage"],
        "turn_id": verified["turn_id"],
        "seq": verified["seq"],
        "visible_history_sha256": verified["visible_history_sha256"],
        "tool_schema_sha256": verified["tool_schema_sha256"],
        "tool_schema_verified": bool(
            restore_a["tool_schema_check"]["matched"] is True
            and restore_b["tool_schema_check"]["matched"] is True
        )
        if resume_tool_schema is not None and verified["tool_schema_sha256"] is not None
        else None,
        "frozen_judge_digest": verified["frozen_judge_digest"],
        "frozen_judge_verified": (
            verified["frozen_judge_digest"] is not None
            and restore_a["frozen_judge_digest"] == restore_b["frozen_judge_digest"] == verified["frozen_judge_digest"]
        ),
        "score_polarity": verified["score_polarity"],
        "paired_eligible": verified["paired_eligible"],
        "paired_ineligible_reason": verified["paired_ineligible_reason"],
        "active_compute_seconds": verified["active_compute_seconds"],
        "captured_score": float(verified["score"]),
        "restore_a_score": restore_a["restored_score"],
        "restore_b_score": restore_b["restored_score"],
        "double_restore_score_match": True,
        "dual_mode_isolated": True,
        "modes_verified": list(BENCH_CKPT_RESTORE_MODES),
        "historical_replay_blocked": True,
        "settled_effect_count_guarded": len(settled_ids),
        "entity_rollout_verified": True,
        "sealed_checkpoint_unchanged": reverified["integrity_verified"],
    }
    (output_dir / "qualification-receipt.json").write_text(
        json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_pack = sub.add_parser("pack", help="Pack and seal a self-contained entity bench checkpoint")
    p_pack.add_argument("--destination", type=Path, required=True)
    p_pack.add_argument("--task-id", required=True)
    p_pack.add_argument("--stage", required=True)
    p_pack.add_argument("--workspace", type=Path, required=True)
    p_pack.add_argument("--external-state", type=Path, required=True)
    p_pack.add_argument("--rollout-path", type=Path, required=True)
    p_pack.add_argument("--turn-id", required=True)
    p_pack.add_argument("--seq", type=int, required=True)
    p_pack.add_argument("--loopx-state", type=Path, required=True)
    p_pack.add_argument("--scorer-argv-json", type=json.loads, required=True)
    p_pack.add_argument("--dead-end-fingerprint", action="append", default=[])
    p_pack.add_argument("--elapsed-wall-seconds", type=float, default=0.0)
    p_pack.add_argument("--active-compute-seconds", type=float, default=None)
    p_pack.add_argument("--effective-turns", type=int, default=0)
    p_pack.add_argument("--tool-schema-json", type=json.loads, default=None)
    p_pack.add_argument("--max-possible-score", type=float, default=None)
    p_pack.add_argument("--score-polarity", choices=sorted(_SCORE_POLARITIES), default="higher_is_better")

    p_verify = sub.add_parser("verify", help="Verify entity completeness and SHA-256 manifest")
    p_verify.add_argument("--root", type=Path, required=True)
    p_verify.add_argument("--expected-sha256", default=None)

    p_restore = sub.add_parser("restore", help="Perform an isolated clean restore and score check")
    p_restore.add_argument("--root", type=Path, required=True)
    p_restore.add_argument("--expected-sha256", required=True)
    p_restore.add_argument("--destination", type=Path, required=True)
    p_restore.add_argument("--mode", choices=BENCH_CKPT_RESTORE_MODES, default="managed_runtime")
    p_restore.add_argument("--clone-id", default=None)
    p_restore.add_argument("--resume-tool-schema-json", type=json.loads, default=None)

    p_qual = sub.add_parser("qualify", help="Double clean restore + dual-mode isolation qualification")
    p_qual.add_argument("--root", type=Path, required=True)
    p_qual.add_argument("--expected-sha256", required=True)
    p_qual.add_argument("--output", type=Path, required=True)
    p_qual.add_argument("--resume-tool-schema-json", type=json.loads, default=None)

    args = parser.parse_args(argv)
    if args.command == "pack":
        out = pack_bench_ckpt(
            destination=args.destination.resolve(),
            task_id=args.task_id,
            stage=args.stage,
            workspace=args.workspace.resolve(),
            external_state=args.external_state.resolve(),
            rollout_path=args.rollout_path.resolve(),
            turn_id=args.turn_id,
            seq=args.seq,
            loopx_state=args.loopx_state.resolve(),
            scorer_argv=args.scorer_argv_json,
            dead_end_fingerprints=args.dead_end_fingerprint,
            elapsed_wall_seconds=args.elapsed_wall_seconds,
            active_compute_seconds=args.active_compute_seconds,
            effective_turns=args.effective_turns,
            tool_schema=args.tool_schema_json,
            max_possible_score=args.max_possible_score,
            score_polarity=args.score_polarity,
        )
    elif args.command == "verify":
        out = verify_bench_ckpt(args.root.resolve(), expected_sha256=args.expected_sha256)
        out = {k: v for k, v in out.items() if k != "manifest"}
    elif args.command == "restore":
        out = restore_bench_ckpt(
            checkpoint_root=args.root.resolve(),
            expected_sha256=args.expected_sha256,
            destination=args.destination.resolve(),
            mode=args.mode,
            clone_id=args.clone_id,
            resume_tool_schema=args.resume_tool_schema_json,
        )
    else:
        out = qualify_local_bench_ckpt(
            checkpoint_root=args.root.resolve(),
            expected_sha256=args.expected_sha256,
            output_dir=args.output.resolve(),
            resume_tool_schema=args.resume_tool_schema_json,
        )
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
