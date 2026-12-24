"""Isolated frozen-judge re-verification and double clean-restore score-parity gate.

Verifies long-horizon benchmark candidate workspaces (or restored checkpoints)
against a cryptographically sealed frozen judge without trusting any judge
files inside the candidate workspace:

1. Computes a relocation-invariant SHA-256 digest over the frozen judge tree
   (or explicit relative judge paths) and fails closed if it does not match
   ``expected_judge_digest`` or changes during execution.
2. Detects whether the candidate workspace tampered with any overlapping frozen
   judge file (fail-closed by default), then overlays a fresh copy of the
   verified frozen judge inside an isolated temporary workspace for every pass.
3. Executes ``repeats`` independent clean-restore passes (default: 2) and
   verifies exact score parity (``score_spread <= max_score_delta``, default
   ``0.0`` for deterministic 100% score parity) plus optional parity with a
   sealed ``expected_score`` and ``verifier_reward_contract_v0`` validation via
   ``loopx.capabilities.benchmark_toolkit.reward_contract``.
4. Emits a strictly public-safe ``benchmark_frozen_judge_reverify_v0`` JSON or
   Markdown receipt containing zero host paths, raw stdout/stderr transcripts,
   or candidate file contents.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from loopx.capabilities.benchmark_toolkit.reward_contract import verify_verifier_reward_json

SCHEMA_VERSION = "benchmark_frozen_judge_reverify_v0"
DEFAULT_REPEATS = 2
DEFAULT_MAX_SCORE_DELTA = 0.0
DEFAULT_TIMEOUT_SECONDS = 120.0
DEFAULT_PASS_KEY = "passed"
_JUDGE_LAYOUTS = frozenset({"overlay", "external"})
_BENCH_CKPT_ARTIFACT_SET_SCHEMA = "loopx_checkpoint_artifact_set_v0"

_IGNORED_DIR_NAMES = frozenset({".git", "__pycache__", ".pytest_cache", ".venv", ".mypy_cache", ".ruff_cache"})
_IGNORED_FILE_SUFFIXES = (".pyc", ".pyo")
_IGNORED_FILE_NAMES = frozenset({".DS_Store"})


def _as_map(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _sanitize_label(label: str | None, fallback: str) -> str:
    candidate = (label or "").strip() or fallback
    candidate = candidate.replace("\\", "/").rsplit("/", 1)[-1].strip()
    return candidate or fallback


def _is_finite_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return not (math.isnan(float(value)) or math.isinf(float(value)))


def _normalize_relpath(raw: str) -> Path:
    cleaned = raw.strip().replace("\\", "/")
    if not cleaned or cleaned.startswith("/"):
        raise ValueError(f"Judge relative path must be relative and non-empty: {raw!r}")
    rel = Path(cleaned)
    if any(part in ("..", "") for part in rel.parts):
        raise ValueError(f"Judge relative path must not traverse parents: {raw!r}")
    return rel


def _should_ignore_relpath(rel: Path) -> bool:
    for part in rel.parts[:-1]:
        if part in _IGNORED_DIR_NAMES:
            return True
    name = rel.name
    if name in _IGNORED_DIR_NAMES or name in _IGNORED_FILE_NAMES:
        return True
    return name.endswith(_IGNORED_FILE_SUFFIXES)


def _collect_relative_files(
    root: Path,
    *,
    include_paths: Sequence[str] | None = None,
) -> list[Path]:
    """Return sorted relative file paths under root, rejecting symlinks and escapes."""
    resolved_root = root.resolve()
    if not resolved_root.is_dir():
        raise FileNotFoundError(f"Directory not found: {root.name}")

    collected: set[Path] = set()
    if include_paths:
        targets = [_normalize_relpath(item) for item in include_paths]
        for rel_target in targets:
            full = resolved_root / rel_target
            if full.is_symlink():
                raise ValueError(f"Symlinks are forbidden in frozen judge paths: {rel_target.as_posix()}")
            resolved_full = full.resolve()
            try:
                resolved_full.relative_to(resolved_root)
            except ValueError as exc:
                raise ValueError(f"Path escapes root: {rel_target.as_posix()}") from exc
            if resolved_full.is_file():
                if not _should_ignore_relpath(rel_target):
                    collected.add(rel_target)
            elif resolved_full.is_dir():
                for dirpath, dirnames, filenames in os.walk(resolved_full, followlinks=False):
                    dirnames[:] = sorted(d for d in dirnames if d not in _IGNORED_DIR_NAMES)
                    for fname in sorted(filenames):
                        fpath = Path(dirpath) / fname
                        if fpath.is_symlink():
                            raise ValueError(f"Symlinks are forbidden in frozen judge paths: {fname}")
                        rel = fpath.relative_to(resolved_root)
                        if not _should_ignore_relpath(rel):
                            collected.add(rel)
            else:
                raise FileNotFoundError(f"Frozen judge path missing: {rel_target.as_posix()}")
    else:
        for dirpath, dirnames, filenames in os.walk(resolved_root, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if d not in _IGNORED_DIR_NAMES)
            for fname in sorted(filenames):
                fpath = Path(dirpath) / fname
                if fpath.is_symlink():
                    raise ValueError(f"Symlinks are forbidden under {root.name}: {fname}")
                rel = fpath.relative_to(resolved_root)
                if not _should_ignore_relpath(rel):
                    collected.add(rel)
    return sorted(collected, key=lambda p: p.as_posix())


def _hash_file_list(root: Path, rel_files: Sequence[Path]) -> str:
    hasher = hashlib.sha256()
    for rel in rel_files:
        fpath = root / rel
        data = fpath.read_bytes()
        hasher.update(rel.as_posix().encode("utf-8"))
        hasher.update(b"\x00")
        hasher.update(str(len(data)).encode("ascii"))
        hasher.update(b"\x00")
        hasher.update(data)
        hasher.update(b"\n")
    return hasher.hexdigest()


def compute_frozen_judge_digest(
    judge_root: Path,
    *,
    judge_relpaths: Sequence[str] | None = None,
) -> tuple[str, int]:
    """Compute a relocation-invariant SHA-256 digest and file count for a frozen judge."""
    rel_files = _collect_relative_files(judge_root, include_paths=judge_relpaths)
    if not rel_files:
        raise ValueError("Frozen judge contains zero files.")
    return _hash_file_list(judge_root.resolve(), rel_files), len(rel_files)


def _detect_candidate_judge_tampering(
    candidate_workspace: Path,
    judge_root: Path,
    judge_rel_files: Sequence[Path],
) -> list[str]:
    """Return sorted relative POSIX paths where candidate differs from frozen judge."""
    tampered: list[str] = []
    cand_root = candidate_workspace.resolve()
    j_root = judge_root.resolve()
    for rel in judge_rel_files:
        cand_file = cand_root / rel
        if not cand_file.exists() and not cand_file.is_symlink():
            # Candidate simply omits the judge file; overlay will supply it cleanly.
            continue
        if cand_file.is_symlink() or not cand_file.is_file():
            tampered.append(rel.as_posix())
            continue
        if cand_file.read_bytes() != (j_root / rel).read_bytes():
            tampered.append(rel.as_posix())
    return sorted(tampered)


def _copy_workspace_clean(src: Path, dst: Path) -> None:
    def _ignore(_dirpath: str, names: list[str]) -> set[str]:
        ignored: set[str] = set()
        for name in names:
            if name in _IGNORED_DIR_NAMES or name in _IGNORED_FILE_NAMES:
                ignored.add(name)
            elif name.endswith(_IGNORED_FILE_SUFFIXES):
                ignored.add(name)
        return ignored

    shutil.copytree(src, dst, ignore=_ignore, symlinks=False, dirs_exist_ok=True)


def _overlay_frozen_judge(judge_root: Path, judge_rel_files: Sequence[Path], sandbox: Path) -> None:
    resolved_judge = judge_root.resolve()
    for rel in judge_rel_files:
        target = sandbox / rel
        if target.is_symlink() or target.is_file():
            target.unlink()
        elif target.is_dir():
            shutil.rmtree(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(resolved_judge / rel, target)


def _render_judge_command(
    judge_command: Sequence[str],
    *,
    workspace_dir: Path,
    judge_dir: Path,
) -> list[str]:
    """Expand standard bench_ckpt command placeholders for one isolated pass."""
    ws = str(workspace_dir)
    jd = str(judge_dir)
    rendered: list[str] = []
    for tok in judge_command:
        rendered.append(
            tok.replace("{PYTHON}", sys.executable)
            .replace("{WORKSPACE}", ws)
            .replace("{EXTERNAL_STATE}", jd)
            .replace("{JUDGE_ROOT}", jd)
        )
    return rendered


def _sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            hasher.update(chunk)
    return hasher.hexdigest()


def _verify_component_witness(
    component_dir: Path,
    witness_entries: object,
) -> tuple[bool, str | None]:
    """Verify a sealed bench_ckpt component directory against its checkpoint.json witness."""
    if not isinstance(witness_entries, list) or not witness_entries:
        return False, "witness_missing"
    if component_dir.is_symlink() or not component_dir.is_dir():
        return False, "component_dir_missing"
    resolved_dir = component_dir.resolve()
    expected_files: dict[str, tuple[int | None, str]] = {}
    for entry in witness_entries:
        if not isinstance(entry, Mapping):
            return False, "witness_malformed"
        if entry.get("kind") != "file":
            continue
        raw_rel = entry.get("path")
        raw_sha = entry.get("sha256")
        if not isinstance(raw_rel, str) or not raw_rel.strip() or not isinstance(raw_sha, str) or not raw_sha.strip():
            return False, "witness_entry_invalid"
        rel_posix = _normalize_relpath(raw_rel).as_posix()
        raw_size = entry.get("size")
        expected_size = int(raw_size) if isinstance(raw_size, int) and not isinstance(raw_size, bool) else None
        expected_files[rel_posix] = (expected_size, raw_sha.strip().lower())
    if not expected_files:
        return False, "witness_has_no_files"

    actual_files: dict[str, Path] = {}
    for dirpath, dirnames, filenames in os.walk(resolved_dir, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in _IGNORED_DIR_NAMES)
        for fname in sorted(filenames):
            fpath = Path(dirpath) / fname
            if fpath.is_symlink():
                return False, "component_contains_symlink"
            rel = fpath.relative_to(resolved_dir)
            if _should_ignore_relpath(rel):
                continue
            actual_files[rel.as_posix()] = fpath

    if set(actual_files.keys()) != set(expected_files.keys()):
        return False, "component_file_set_mismatch"
    for rel_posix, fpath in actual_files.items():
        expected_size, expected_sha = expected_files[rel_posix]
        if expected_size is not None and fpath.stat().st_size != expected_size:
            return False, "component_file_size_mismatch"
        if _sha256_file(fpath) != expected_sha:
            return False, "component_file_sha256_mismatch"
    return True, None


def _parse_score_from_mapping(
    payload: Mapping[str, Any],
    *,
    score_key: str | None,
) -> tuple[float | None, str | None]:
    if score_key:
        if score_key not in payload:
            return None, f"score_key_missing:{score_key}"
        val = payload[score_key]
        if not _is_finite_number(val):
            return None, f"score_key_non_numeric:{score_key}"
        return float(val), None
    if "score" in payload:
        if not _is_finite_number(payload["score"]):
            return None, "score_key_non_numeric:score"
        return float(payload["score"]), None
    numeric_keys = [k for k, v in payload.items() if _is_finite_number(v)]
    if len(numeric_keys) == 1:
        return float(payload[numeric_keys[0]]), None
    return None, "score_key_ambiguous"


def _extract_pass_score(
    *,
    sandbox: Path,
    stdout_text: str,
    score_mode: str,
    reward_file: str | None,
    score_key: str | None,
    score_regex: str | None,
    pass_key: str | None = DEFAULT_PASS_KEY,
    require_pass_key: bool = False,
) -> tuple[float | None, bool | None, bool | None, str | None]:
    """Return (parsed_score, reward_contract_ok, judge_passed, error_code)."""
    if score_mode == "reward_file":
        if not reward_file:
            return None, False, None, "reward_file_not_configured"
        rel = _normalize_relpath(reward_file)
        rf_path = (sandbox / rel).resolve()
        try:
            rf_path.relative_to(sandbox.resolve())
        except ValueError:
            return None, False, None, "reward_file_escapes_sandbox"
        if not rf_path.is_file():
            return None, False, None, "reward_file_missing"
        try:
            raw_obj = json.loads(rf_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None, False, None, "reward_file_invalid_json"
        if not isinstance(raw_obj, Mapping):
            return None, False, None, "reward_not_object"
        contract_receipt = verify_verifier_reward_json(raw_obj)
        if not contract_receipt.get("valid"):
            return None, False, None, str(contract_receipt.get("reason_code") or "reward_contract_failed")
        score, err = _parse_score_from_mapping(raw_obj, score_key=score_key)
        return score, True, None, err

    if score_mode == "stdout_json":
        parsed_obj: Mapping[str, Any] | None = None
        stripped = stdout_text.strip()
        if stripped:
            try:
                candidate = json.loads(stripped)
                if isinstance(candidate, Mapping):
                    parsed_obj = candidate
            except json.JSONDecodeError:
                for line in reversed(stripped.splitlines()):
                    line_s = line.strip()
                    if not line_s.startswith("{"):
                        continue
                    try:
                        candidate = json.loads(line_s)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(candidate, Mapping):
                        parsed_obj = candidate
                        break
        if parsed_obj is None:
            return None, None, None, "stdout_json_not_found"
        score, err = _parse_score_from_mapping(parsed_obj, score_key=score_key)
        judge_passed: bool | None = None
        clean_pass_key = (pass_key or "").strip() or None
        if clean_pass_key is not None:
            if clean_pass_key in parsed_obj:
                raw_pass = parsed_obj[clean_pass_key]
                if not isinstance(raw_pass, bool):
                    judge_passed = False
                    if err is None:
                        err = f"pass_key_not_boolean:{clean_pass_key}"
                else:
                    judge_passed = raw_pass
                    if raw_pass is False and err is None:
                        err = f"judge_reported_failed:{clean_pass_key}"
            elif require_pass_key and err is None:
                err = f"pass_key_missing:{clean_pass_key}"
        return score, None, judge_passed, err

    if score_mode == "stdout_regex":
        if not score_regex:
            return None, None, None, "score_regex_not_configured"
        match = re.search(score_regex, stdout_text, re.MULTILINE)
        if not match or not match.groups():
            return None, None, None, "score_regex_no_match"
        matched_group = next((grp for grp in match.groups() if grp is not None), None)
        if matched_group is None:
            return None, None, None, "score_regex_no_match"
        try:
            val = float(matched_group)
        except ValueError:
            return None, None, None, "score_regex_non_numeric"
        if not _is_finite_number(val):
            return None, None, None, "score_regex_non_finite"
        return val, None, None, None

    return None, None, None, f"unsupported_score_mode:{score_mode}"


def _validate_reverify_params(
    *,
    repeats: object,
    max_score_delta: object,
    timeout_seconds: object,
    expected_score: object = None,
) -> tuple[int, float, float, float | None]:
    if isinstance(repeats, bool) or not isinstance(repeats, int) or repeats < 1:
        raise ValueError("repeats must be an integer >= 1")
    if not _is_finite_number(max_score_delta) or float(max_score_delta) < 0:
        raise ValueError("max_score_delta must be finite and >= 0")
    if not _is_finite_number(timeout_seconds) or float(timeout_seconds) <= 0:
        raise ValueError("timeout_seconds must be finite and > 0")
    parsed_expected: float | None = None
    if expected_score is not None:
        if not _is_finite_number(expected_score):
            raise ValueError("expected_score must be finite")
        parsed_expected = float(expected_score)
    return repeats, float(max_score_delta), float(timeout_seconds), parsed_expected


def reverify_with_frozen_judge(
    *,
    candidate_workspace: Path,
    judge_root: Path,
    judge_command: Sequence[str],
    judge_relpaths: Sequence[str] | None = None,
    judge_layout: str = "overlay",
    expected_judge_digest: str | None = None,
    expected_score: float | None = None,
    repeats: int = DEFAULT_REPEATS,
    max_score_delta: float = DEFAULT_MAX_SCORE_DELTA,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    score_mode: str = "stdout_json",
    reward_file: str | None = None,
    score_key: str | None = None,
    score_regex: str | None = None,
    pass_key: str | None = DEFAULT_PASS_KEY,
    require_pass_key: bool = False,
    fail_on_candidate_judge_tampering: bool = True,
    sandbox_parent: Path | None = None,
    candidate_label: str | None = None,
    judge_label: str | None = None,
) -> dict[str, Any]:
    """Run isolated clean-restore frozen-judge re-verification and return a public-safe receipt."""
    repeats, max_score_delta, timeout_seconds, expected_score = _validate_reverify_params(
        repeats=repeats,
        max_score_delta=max_score_delta,
        timeout_seconds=timeout_seconds,
        expected_score=expected_score,
    )
    if not judge_command or any(not isinstance(tok, str) or not tok for tok in judge_command):
        raise ValueError("judge_command must be a non-empty sequence of non-empty strings")
    if score_mode not in ("reward_file", "stdout_json", "stdout_regex"):
        raise ValueError(f"Unsupported score_mode: {score_mode!r}")
    if judge_layout not in _JUDGE_LAYOUTS:
        raise ValueError(f"Unsupported judge_layout: {judge_layout!r}")

    cand_dir = candidate_workspace.resolve()
    j_dir = judge_root.resolve()
    if not cand_dir.is_dir():
        raise FileNotFoundError(f"Candidate workspace not found: {candidate_workspace.name}")
    if not j_dir.is_dir():
        raise FileNotFoundError(f"Frozen judge root not found: {judge_root.name}")
    resolved_sandbox_parent: Path | None = None
    if sandbox_parent is not None:
        resolved_sandbox_parent = sandbox_parent.resolve()
        if not resolved_sandbox_parent.is_dir():
            raise FileNotFoundError(f"Sandbox parent directory not found: {sandbox_parent.name}")

    safe_cand_label = _sanitize_label(candidate_label, candidate_workspace.name)
    safe_judge_label = _sanitize_label(judge_label, judge_root.name)

    judge_rel_files = _collect_relative_files(j_dir, include_paths=judge_relpaths)
    if not judge_rel_files:
        raise ValueError("Frozen judge contains zero files.")
    judge_digest_before = _hash_file_list(j_dir, judge_rel_files)

    reward_relpath: Path | None = None
    if score_mode == "reward_file" and reward_file:
        reward_relpath = _normalize_relpath(reward_file)
        if judge_layout == "overlay" and reward_relpath.as_posix() in {p.as_posix() for p in judge_rel_files}:
            raise ValueError(f"reward_file_collides_with_judge_input: {reward_relpath.as_posix()}")

    cand_rel_files = _collect_relative_files(cand_dir, include_paths=None)
    candidate_digest = _hash_file_list(cand_dir, cand_rel_files) if cand_rel_files else hashlib.sha256(b"").hexdigest()

    expected_norm = expected_judge_digest.strip().lower() if expected_judge_digest else None
    if expected_norm and expected_norm.startswith("sha256:"):
        expected_norm = expected_norm.split(":", 1)[1]
    judge_digest_ok = expected_norm is None or judge_digest_before == expected_norm

    if judge_layout == "overlay":
        tampered_files = _detect_candidate_judge_tampering(cand_dir, j_dir, judge_rel_files)
    else:
        tampered_files = []
    candidate_judge_tampered = len(tampered_files) > 0

    failure_reasons: list[str] = []
    if not judge_digest_ok:
        failure_reasons.append("judge_digest_mismatch")
    if candidate_judge_tampered and fail_on_candidate_judge_tampering:
        failure_reasons.append("candidate_judge_tampered")

    pass_results: list[dict[str, Any]] = []
    scores: list[float] = []
    reward_contract_checks: list[bool] = []
    judge_pass_checks: list[bool] = []

    # Fail closed before execution if the frozen judge itself does not match its sealed digest.
    if judge_digest_ok:
        for pass_index in range(1, repeats + 1):
            t0 = time.perf_counter()
            exit_code: int | None = None
            timed_out = False
            score: float | None = None
            reward_ok: bool | None = None
            judge_passed: bool | None = None
            error_code: str | None = None

            with tempfile.TemporaryDirectory(
                prefix=f"loopx-frozen-judge-p{pass_index}-",
                dir=str(resolved_sandbox_parent) if resolved_sandbox_parent is not None else None,
            ) as tmp_dir:
                tmp_root = Path(tmp_dir)
                if judge_layout == "external":
                    sandbox_workspace = tmp_root / "workspace"
                    sandbox_judge = tmp_root / "external_state"
                    sandbox_workspace.mkdir()
                    sandbox_judge.mkdir()
                    _copy_workspace_clean(cand_dir, sandbox_workspace)
                    _overlay_frozen_judge(j_dir, judge_rel_files, sandbox_judge)
                else:
                    sandbox_workspace = tmp_root
                    sandbox_judge = tmp_root
                    _copy_workspace_clean(cand_dir, sandbox_workspace)
                    _overlay_frozen_judge(j_dir, judge_rel_files, sandbox_workspace)
                stale_reward_error: str | None = None
                if score_mode == "reward_file" and reward_relpath is not None:
                    sandbox_rf = sandbox_workspace / reward_relpath
                    try:
                        sandbox_rf.parent.resolve().relative_to(sandbox_workspace.resolve())
                    except ValueError:
                        stale_reward_error = "reward_file_escapes_sandbox"
                    if stale_reward_error is None and (sandbox_rf.exists() or sandbox_rf.is_symlink()):
                        if sandbox_rf.is_dir() and not sandbox_rf.is_symlink():
                            stale_reward_error = "reward_file_is_directory"
                        else:
                            sandbox_rf.unlink()
                rendered_cmd = _render_judge_command(
                    judge_command,
                    workspace_dir=sandbox_workspace,
                    judge_dir=sandbox_judge,
                )
                if stale_reward_error is not None:
                    reward_ok = False
                    error_code = stale_reward_error
                else:
                    try:
                        proc = subprocess.run(
                            rendered_cmd,
                            cwd=str(sandbox_workspace),
                            capture_output=True,
                            text=True,
                            timeout=timeout_seconds,
                            check=False,
                        )
                        exit_code = proc.returncode
                        if exit_code != 0:
                            error_code = f"judge_nonzero_exit:{exit_code}"
                        else:
                            score, reward_ok, judge_passed, error_code = _extract_pass_score(
                                sandbox=sandbox_workspace,
                                stdout_text=proc.stdout,
                                score_mode=score_mode,
                                reward_file=reward_file,
                                score_key=score_key,
                                score_regex=score_regex,
                                pass_key=pass_key,
                                require_pass_key=require_pass_key,
                            )
                    except subprocess.TimeoutExpired:
                        timed_out = True
                        error_code = "judge_timeout"
                    except OSError:
                        error_code = "judge_exec_error"

            wall_s = round(time.perf_counter() - t0, 3)
            pass_ok = (
                (not timed_out)
                and exit_code == 0
                and score is not None
                and judge_passed is not False
                and error_code is None
            )
            if score is not None:
                scores.append(score)
            if reward_ok is not None:
                reward_contract_checks.append(reward_ok)
            if judge_passed is not None:
                judge_pass_checks.append(judge_passed)
            if not pass_ok and error_code:
                tag = f"pass_{pass_index}:{error_code}"
                failure_reasons.append(tag)

            pass_results.append(
                {
                    "pass_index": pass_index,
                    "ok": pass_ok,
                    "exit_code": exit_code,
                    "timed_out": timed_out,
                    "wall_seconds": wall_s,
                    "score": score,
                    "judge_passed": judge_passed,
                    "reward_contract_ok": reward_ok,
                    "error_code": error_code,
                }
            )

    judge_digest_after = _hash_file_list(j_dir, judge_rel_files)
    judge_immutable_ok = judge_digest_after == judge_digest_before
    if not judge_immutable_ok:
        failure_reasons.append("judge_mutated_during_run")

    all_passes_ok = len(pass_results) == repeats and all(p["ok"] for p in pass_results)
    successful_scores = [p["score"] for p in pass_results if p["ok"] and p["score"] is not None]
    score_spread: float | None = (
        (max(scores) - min(scores)) if len(scores) >= 2 else None
    )
    score_parity_ok: bool | None
    if not judge_digest_ok:
        score_parity_ok = None
    elif len(successful_scores) < 2:
        score_parity_ok = None
        if all_passes_ok:
            failure_reasons.append("insufficient_samples_for_score_parity")
    elif not all_passes_ok or score_spread is None:
        score_parity_ok = False
    else:
        score_parity_ok = score_spread <= max_score_delta
        if not score_parity_ok:
            failure_reasons.append("score_parity_failed")

    expected_score_match_ok: bool | None = None
    if expected_score is not None:
        if not _is_finite_number(expected_score):
            raise ValueError("expected_score must be finite")
        if all_passes_ok and scores:
            expected_score_match_ok = all(
                abs(s - float(expected_score)) <= max_score_delta for s in scores
            )
            if not expected_score_match_ok:
                failure_reasons.append("expected_score_mismatch")
        else:
            expected_score_match_ok = False

    reward_contract_ok: bool | None = (
        all(reward_contract_checks) if reward_contract_checks else None
    )
    if reward_contract_ok is False and "reward_contract_failed" not in failure_reasons:
        failure_reasons.append("reward_contract_failed")

    all_judge_passed: bool | None = (
        all(judge_pass_checks) if judge_pass_checks else None
    )
    if all_judge_passed is False and "judge_reported_failed" not in failure_reasons:
        failure_reasons.append("judge_reported_failed")

    passed = (
        judge_digest_ok
        and judge_immutable_ok
        and (not candidate_judge_tampered or not fail_on_candidate_judge_tampering)
        and all_passes_ok
        and (score_parity_ok is True)
        and (expected_score_match_ok is not False)
        and (reward_contract_ok is not False)
        and (all_judge_passed is not False)
    )

    return {
        "schema_version": SCHEMA_VERSION,
        "candidate_label": safe_cand_label,
        "judge_label": safe_judge_label,
        "score_mode": score_mode,
        "judge_integrity": {
            "judge_layout": judge_layout,
            "frozen_judge_file_count": len(judge_rel_files),
            "frozen_judge_digest": judge_digest_before,
            "expected_judge_digest": expected_norm,
            "judge_digest_ok": judge_digest_ok,
            "judge_immutable_ok": judge_immutable_ok,
            "candidate_digest": candidate_digest,
            "candidate_file_count": len(cand_rel_files),
            "candidate_judge_tampered": candidate_judge_tampered,
            "candidate_judge_tampered_count": len(tampered_files),
            "candidate_judge_tampered_relpaths": tampered_files,
            "fail_on_candidate_judge_tampering": fail_on_candidate_judge_tampering,
        },
        "reverification": {
            "repeats_requested": repeats,
            "repeats_executed": len(pass_results),
            "all_passes_ok": all_passes_ok,
            "all_judge_passed": all_judge_passed,
            "scores": scores,
            "score_spread": score_spread,
            "max_score_delta": max_score_delta,
            "score_parity_ok": score_parity_ok,
            "expected_score": float(expected_score) if expected_score is not None else None,
            "expected_score_match_ok": expected_score_match_ok,
            "reward_contract_ok": reward_contract_ok,
            "passes": pass_results,
        },
        "passed": passed,
        "failure_reasons": failure_reasons,
    }


def reverify_bench_ckpt_bundle(
    *,
    bundle_dir: Path,
    candidate_workspace: Path | None = None,
    expected_judge_digest: str | None = None,
    expected_score: float | None = None,
    repeats: int = DEFAULT_REPEATS,
    max_score_delta: float = DEFAULT_MAX_SCORE_DELTA,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    score_key: str | None = None,
    pass_key: str | None = DEFAULT_PASS_KEY,
    require_pass_key: bool = True,
    sandbox_parent: Path | None = None,
    candidate_label: str | None = None,
    judge_label: str | None = None,
) -> dict[str, Any]:
    """Re-verify a sealed bench_ckpt bundle (or post-continuation workspace) against its sealed frozen judge."""
    repeats, max_score_delta, timeout_seconds, expected_score = _validate_reverify_params(
        repeats=repeats,
        max_score_delta=max_score_delta,
        timeout_seconds=timeout_seconds,
        expected_score=expected_score,
    )
    resolved_bundle = bundle_dir.resolve()
    checkpoint_path = resolved_bundle / "checkpoint.json"
    if not checkpoint_path.is_file():
        raise FileNotFoundError(f"Sealed checkpoint manifest missing: {bundle_dir.name}/checkpoint.json")
    checkpoint_payload = json.loads(checkpoint_path.read_text(encoding="utf-8"))
    if not isinstance(checkpoint_payload, Mapping):
        raise ValueError("checkpoint.json must be a JSON object")
    if checkpoint_payload.get("schema_version") != _BENCH_CKPT_ARTIFACT_SET_SCHEMA:
        raise ValueError(
            f"Unsupported checkpoint schema_version: {checkpoint_payload.get('schema_version')!r}"
        )

    components_dir = resolved_bundle / "components"
    ext_dir = components_dir / "external_state"
    receipt_dir = components_dir / "score_receipt"
    cand_dir = candidate_workspace if candidate_workspace is not None else (components_dir / "workspace")

    point_meta = _as_map(checkpoint_payload.get("point_metadata"))
    artifact_witness = _as_map(checkpoint_payload.get("artifact_witness"))
    score_receipt_path = receipt_dir / "score-receipt.json"
    if score_receipt_path.is_file():
        score_receipt = _as_map(json.loads(score_receipt_path.read_text(encoding="utf-8")))
    else:
        score_receipt = _as_map(point_meta.get("score_receipt"))

    task_id = _sanitize_label(str(point_meta.get("task_id") or score_receipt.get("task_id") or ""), "bench_ckpt")
    stage = _sanitize_label(str(point_meta.get("stage") or score_receipt.get("stage") or ""), "checkpoint")
    safe_cand = _sanitize_label(
        candidate_label,
        f"{task_id}:{stage}" if candidate_workspace is None else candidate_workspace.name,
    )
    safe_judge = _sanitize_label(judge_label, f"{task_id}:frozen_judge")

    ext_witness_ok, ext_witness_err = _verify_component_witness(
        ext_dir, artifact_witness.get("external_state")
    )
    receipt_witness_ok, receipt_witness_err = _verify_component_witness(
        receipt_dir, artifact_witness.get("score_receipt")
    )
    ws_witness_ok = True
    ws_witness_err: str | None = None
    if candidate_workspace is None and "workspace" in artifact_witness:
        ws_witness_ok, ws_witness_err = _verify_component_witness(
            cand_dir, artifact_witness.get("workspace")
        )
    bundle_witness_ok = ext_witness_ok and receipt_witness_ok and ws_witness_ok

    if not bundle_witness_ok:
        failure_reasons: list[str] = []
        if not ext_witness_ok:
            failure_reasons.append(f"bundle_external_state_witness_mismatch:{ext_witness_err}")
        if not receipt_witness_ok:
            failure_reasons.append(f"bundle_score_receipt_witness_mismatch:{receipt_witness_err}")
        if not ws_witness_ok:
            failure_reasons.append(f"bundle_workspace_witness_mismatch:{ws_witness_err}")
        norm_expected = expected_judge_digest.strip().lower() if expected_judge_digest else None
        if norm_expected and norm_expected.startswith("sha256:"):
            norm_expected = norm_expected.split(":", 1)[1]
        return {
            "schema_version": SCHEMA_VERSION,
            "candidate_label": safe_cand,
            "judge_label": safe_judge,
            "score_mode": "stdout_json",
            "judge_integrity": {
                "judge_layout": "external",
                "bundle_task_id": task_id,
                "bundle_stage": stage,
                "bundle_witness_ok": False,
                "frozen_judge_file_count": 0,
                "frozen_judge_digest": None,
                "expected_judge_digest": norm_expected,
                "judge_digest_ok": False,
                "judge_immutable_ok": False,
                "candidate_digest": None,
                "candidate_file_count": 0,
                "candidate_judge_tampered": False,
                "candidate_judge_tampered_count": 0,
                "candidate_judge_tampered_relpaths": [],
                "fail_on_candidate_judge_tampering": True,
            },
            "reverification": {
                "repeats_requested": repeats,
                "repeats_executed": 0,
                "all_passes_ok": False,
                "all_judge_passed": None,
                "scores": [],
                "score_spread": None,
                "max_score_delta": max_score_delta,
                "score_parity_ok": None,
                "expected_score": float(expected_score) if expected_score is not None else None,
                "expected_score_match_ok": None,
                "reward_contract_ok": None,
                "passes": [],
            },
            "passed": False,
            "failure_reasons": failure_reasons,
        }

    scorer_argv = score_receipt.get("scorer_template_argv")
    if not isinstance(scorer_argv, list) or not scorer_argv or not all(isinstance(tok, str) and tok for tok in scorer_argv):
        raise ValueError("Sealed bench_ckpt score_receipt lacks a valid scorer_template_argv")

    effective_expected_score = expected_score
    if effective_expected_score is None and candidate_workspace is None:
        raw_score = score_receipt.get("score")
        if _is_finite_number(raw_score):
            effective_expected_score = float(raw_score)

    report = reverify_with_frozen_judge(
        candidate_workspace=cand_dir,
        judge_root=ext_dir,
        judge_command=scorer_argv,
        judge_layout="external",
        expected_judge_digest=expected_judge_digest,
        expected_score=effective_expected_score,
        repeats=repeats,
        max_score_delta=max_score_delta,
        timeout_seconds=timeout_seconds,
        score_mode="stdout_json",
        score_key=score_key,
        pass_key=pass_key,
        require_pass_key=require_pass_key,
        sandbox_parent=sandbox_parent,
        candidate_label=safe_cand,
        judge_label=safe_judge,
    )
    report["judge_integrity"]["bundle_task_id"] = task_id
    report["judge_integrity"]["bundle_stage"] = stage
    report["judge_integrity"]["bundle_witness_ok"] = True
    return report


def render_frozen_judge_reverify_markdown(report: Mapping[str, Any]) -> str:
    """Render a compact public-safe Markdown receipt for frozen-judge re-verification."""
    ji = _as_map(report.get("judge_integrity"))
    rv = _as_map(report.get("reverification"))
    verdict = "PASS" if report.get("passed") is True else "FAIL"
    reasons = ", ".join(str(r) for r in (report.get("failure_reasons") or [])) or "none"

    lines = [
        f"# Frozen-Judge Re-Verification: `{report.get('candidate_label')}`",
        "",
        f"- **Schema**: `{report.get('schema_version')}` | **Verdict**: `{verdict}` | **Failure Reasons**: `{reasons}`",
        f"- **Judge**: `{report.get('judge_label')}` (`{ji.get('frozen_judge_file_count')}` files, layout `{ji.get('judge_layout', 'overlay')}`, digest `{str(ji.get('frozen_judge_digest') or '')[:16]}`)",
        f"- **Judge Digest OK**: `{ji.get('judge_digest_ok')}` | **Judge Immutable**: `{ji.get('judge_immutable_ok')}` | **Candidate Judge Tampered**: `{ji.get('candidate_judge_tampered')}`",
        "",
        "## Clean-Restore Score Parity",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| Repeats (executed / requested) | {rv.get('repeats_executed')} / {rv.get('repeats_requested')} |",
        f"| Scores | `{rv.get('scores')}` |",
        f"| Judge passed | `{rv.get('all_judge_passed')}` |",
        f"| Score spread (max delta `{rv.get('max_score_delta')}`) | `{rv.get('score_spread')}` |",
        f"| Score parity OK | `{rv.get('score_parity_ok')}` |",
        f"| Expected score match OK | `{rv.get('expected_score_match_ok')}` |",
        f"| Reward contract OK | `{rv.get('reward_contract_ok')}` |",
        "",
    ]
    return "\n".join(lines)


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run isolated clean-restore frozen-judge re-verification and score-parity checks "
            "without trusting judge files inside the candidate workspace."
        )
    )
    parser.add_argument(
        "--bench-ckpt-bundle",
        default=None,
        type=Path,
        help="Optional sealed bench_ckpt bundle directory (extracts external_state judge, witness, and scorer_template_argv).",
    )
    parser.add_argument("--candidate-workspace", default=None, type=Path, help="Candidate workspace directory.")
    parser.add_argument("--judge-root", default=None, type=Path, help="Sealed frozen judge directory.")
    parser.add_argument(
        "--judge-layout",
        choices=("overlay", "external"),
        default="overlay",
        help="Whether to overlay judge files into the candidate sandbox or isolate them in a sibling directory.",
    )
    parser.add_argument(
        "--judge-relpath",
        action="append",
        default=None,
        help="Optional relative file or directory inside --judge-root (repeatable).",
    )
    parser.add_argument("--expected-judge-digest", default=None, help="Expected SHA-256 of the frozen judge.")
    parser.add_argument("--expected-score", type=float, default=None, help="Optional expected baseline score.")
    parser.add_argument("--repeats", type=int, default=DEFAULT_REPEATS, help="Isolated clean-restore passes (default: 2).")
    parser.add_argument(
        "--max-score-delta",
        type=float,
        default=DEFAULT_MAX_SCORE_DELTA,
        help="Maximum allowed score spread across clean restores (default: 0.0).",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="Per-pass execution timeout in seconds (default: 120).",
    )
    parser.add_argument(
        "--score-mode",
        choices=("stdout_json", "reward_file", "stdout_regex"),
        default="stdout_json",
        help="How to extract the numeric score from each isolated pass.",
    )
    parser.add_argument("--reward-file", default=None, help="Relative path to reward JSON (for --score-mode reward_file).")
    parser.add_argument("--score-key", default=None, help="JSON key to read as the numeric score.")
    parser.add_argument(
        "--pass-key",
        default=DEFAULT_PASS_KEY,
        help="Optional boolean JSON key checked in stdout_json mode (default: 'passed'; pass '' to disable).",
    )
    parser.add_argument(
        "--require-pass-key",
        action="store_true",
        help="Fail closed in stdout_json mode if --pass-key is absent from the judge output.",
    )
    parser.add_argument("--score-regex", default=None, help="Regex with 1 numeric capture group (for --score-mode stdout_regex).")
    parser.add_argument(
        "--allow-candidate-judge-override",
        action="store_true",
        help="Overlay the frozen judge even if candidate modified overlapping judge files instead of failing closed.",
    )
    parser.add_argument(
        "--sandbox-parent",
        default=None,
        type=Path,
        help="Optional parent directory for per-pass isolated sandboxes (useful for container bind-mount roots).",
    )
    parser.add_argument("--candidate-label", default=None, help="Public-safe label for candidate.")
    parser.add_argument("--judge-label", default=None, help="Public-safe label for frozen judge.")
    parser.add_argument("--format", choices=("json", "markdown"), default="json", help="Output format.")
    parser.add_argument(
        "judge_cmd",
        nargs=argparse.REMAINDER,
        help="Judge command tokens to execute inside each isolated sandbox (separate with --).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)
    cmd = list(args.judge_cmd)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    pass_key = (args.pass_key or "").strip() or None

    if args.bench_ckpt_bundle is not None:
        if args.judge_root is not None or cmd:
            parser.error("--bench-ckpt-bundle cannot be combined with --judge-root or explicit judge_cmd")
        report = reverify_bench_ckpt_bundle(
            bundle_dir=args.bench_ckpt_bundle,
            candidate_workspace=args.candidate_workspace,
            expected_judge_digest=args.expected_judge_digest,
            expected_score=args.expected_score,
            repeats=args.repeats,
            max_score_delta=args.max_score_delta,
            timeout_seconds=args.timeout_seconds,
            score_key=args.score_key,
            pass_key=pass_key,
            require_pass_key=args.require_pass_key or pass_key is not None,
            sandbox_parent=args.sandbox_parent,
            candidate_label=args.candidate_label,
            judge_label=args.judge_label,
        )
    else:
        if args.candidate_workspace is None or args.judge_root is None:
            parser.error("--candidate-workspace and --judge-root are required unless --bench-ckpt-bundle is set")
        if not cmd:
            parser.error("judge_cmd requires at least one command token (pass after --)")
        report = reverify_with_frozen_judge(
            candidate_workspace=args.candidate_workspace,
            judge_root=args.judge_root,
            judge_command=cmd,
            judge_relpaths=args.judge_relpath,
            judge_layout=args.judge_layout,
            expected_judge_digest=args.expected_judge_digest,
            expected_score=args.expected_score,
            repeats=args.repeats,
            max_score_delta=args.max_score_delta,
            timeout_seconds=args.timeout_seconds,
            score_mode=args.score_mode,
            reward_file=args.reward_file,
            score_key=args.score_key,
            score_regex=args.score_regex,
            pass_key=pass_key,
            require_pass_key=args.require_pass_key,
            fail_on_candidate_judge_tampering=not args.allow_candidate_judge_override,
            sandbox_parent=args.sandbox_parent,
            candidate_label=args.candidate_label,
            judge_label=args.judge_label,
        )
    if args.format == "markdown":
        sys.stdout.write(render_frozen_judge_reverify_markdown(report))
    else:
        sys.stdout.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return 0 if report["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
