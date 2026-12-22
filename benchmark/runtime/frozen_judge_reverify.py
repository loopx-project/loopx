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
    if "score" in payload and _is_finite_number(payload["score"]):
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
) -> tuple[float | None, bool | None, str | None]:
    """Return (parsed_score, reward_contract_ok, error_code)."""
    if score_mode == "reward_file":
        if not reward_file:
            return None, False, "reward_file_not_configured"
        rel = _normalize_relpath(reward_file)
        rf_path = (sandbox / rel).resolve()
        try:
            rf_path.relative_to(sandbox.resolve())
        except ValueError:
            return None, False, "reward_file_escapes_sandbox"
        if not rf_path.is_file():
            return None, False, "reward_file_missing"
        try:
            raw_obj = json.loads(rf_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None, False, "reward_file_invalid_json"
        if not isinstance(raw_obj, Mapping):
            return None, False, "reward_not_object"
        contract_receipt = verify_verifier_reward_json(raw_obj)
        if not contract_receipt.get("valid"):
            return None, False, str(contract_receipt.get("reason_code") or "reward_contract_failed")
        score, err = _parse_score_from_mapping(raw_obj, score_key=score_key)
        return score, True, err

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
            return None, None, "stdout_json_not_found"
        score, err = _parse_score_from_mapping(parsed_obj, score_key=score_key)
        return score, None, err

    if score_mode == "stdout_regex":
        if not score_regex:
            return None, None, "score_regex_not_configured"
        match = re.search(score_regex, stdout_text, re.MULTILINE)
        if not match or not match.groups():
            return None, None, "score_regex_no_match"
        matched_group = next((grp for grp in match.groups() if grp is not None), None)
        if matched_group is None:
            return None, None, "score_regex_no_match"
        try:
            val = float(matched_group)
        except ValueError:
            return None, None, "score_regex_non_numeric"
        if not _is_finite_number(val):
            return None, None, "score_regex_non_finite"
        return val, None, None

    return None, None, f"unsupported_score_mode:{score_mode}"


def reverify_with_frozen_judge(
    *,
    candidate_workspace: Path,
    judge_root: Path,
    judge_command: Sequence[str],
    judge_relpaths: Sequence[str] | None = None,
    expected_judge_digest: str | None = None,
    expected_score: float | None = None,
    repeats: int = DEFAULT_REPEATS,
    max_score_delta: float = DEFAULT_MAX_SCORE_DELTA,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    score_mode: str = "stdout_json",
    reward_file: str | None = None,
    score_key: str | None = None,
    score_regex: str | None = None,
    fail_on_candidate_judge_tampering: bool = True,
    candidate_label: str | None = None,
    judge_label: str | None = None,
) -> dict[str, Any]:
    """Run isolated clean-restore frozen-judge re-verification and return a public-safe receipt."""
    if repeats < 1:
        raise ValueError("repeats must be >= 1")
    if max_score_delta < 0 or not _is_finite_number(max_score_delta):
        raise ValueError("max_score_delta must be finite and >= 0")
    if timeout_seconds <= 0 or not _is_finite_number(timeout_seconds):
        raise ValueError("timeout_seconds must be finite and > 0")
    if not judge_command or any(not isinstance(tok, str) or not tok for tok in judge_command):
        raise ValueError("judge_command must be a non-empty sequence of non-empty strings")
    if score_mode not in ("reward_file", "stdout_json", "stdout_regex"):
        raise ValueError(f"Unsupported score_mode: {score_mode!r}")

    cand_dir = candidate_workspace.resolve()
    j_dir = judge_root.resolve()
    if not cand_dir.is_dir():
        raise FileNotFoundError(f"Candidate workspace not found: {candidate_workspace.name}")
    if not j_dir.is_dir():
        raise FileNotFoundError(f"Frozen judge root not found: {judge_root.name}")

    safe_cand_label = _sanitize_label(candidate_label, candidate_workspace.name)
    safe_judge_label = _sanitize_label(judge_label, judge_root.name)

    judge_rel_files = _collect_relative_files(j_dir, include_paths=judge_relpaths)
    if not judge_rel_files:
        raise ValueError("Frozen judge contains zero files.")
    judge_digest_before = _hash_file_list(j_dir, judge_rel_files)

    cand_rel_files = _collect_relative_files(cand_dir, include_paths=None)
    candidate_digest = _hash_file_list(cand_dir, cand_rel_files) if cand_rel_files else hashlib.sha256(b"").hexdigest()

    expected_norm = expected_judge_digest.strip().lower() if expected_judge_digest else None
    judge_digest_ok = expected_norm is None or judge_digest_before == expected_norm

    tampered_files = _detect_candidate_judge_tampering(cand_dir, j_dir, judge_rel_files)
    candidate_judge_tampered = len(tampered_files) > 0

    failure_reasons: list[str] = []
    if not judge_digest_ok:
        failure_reasons.append("judge_digest_mismatch")
    if candidate_judge_tampered and fail_on_candidate_judge_tampering:
        failure_reasons.append("candidate_judge_tampered")

    pass_results: list[dict[str, Any]] = []
    scores: list[float] = []
    reward_contract_checks: list[bool] = []

    # Fail closed before execution if the frozen judge itself does not match its sealed digest.
    if judge_digest_ok:
        for pass_index in range(1, repeats + 1):
            t0 = time.perf_counter()
            exit_code: int | None = None
            timed_out = False
            score: float | None = None
            reward_ok: bool | None = None
            error_code: str | None = None

            with tempfile.TemporaryDirectory(prefix=f"loopx-frozen-judge-p{pass_index}-") as tmp_dir:
                sandbox = Path(tmp_dir)
                _copy_workspace_clean(cand_dir, sandbox)
                _overlay_frozen_judge(j_dir, judge_rel_files, sandbox)
                try:
                    proc = subprocess.run(
                        list(judge_command),
                        cwd=str(sandbox),
                        capture_output=True,
                        text=True,
                        timeout=timeout_seconds,
                        check=False,
                    )
                    exit_code = proc.returncode
                    if exit_code != 0:
                        error_code = f"judge_nonzero_exit:{exit_code}"
                    else:
                        score, reward_ok, error_code = _extract_pass_score(
                            sandbox=sandbox,
                            stdout_text=proc.stdout,
                            score_mode=score_mode,
                            reward_file=reward_file,
                            score_key=score_key,
                            score_regex=score_regex,
                        )
                except subprocess.TimeoutExpired:
                    timed_out = True
                    error_code = "judge_timeout"
                except OSError:
                    error_code = "judge_exec_error"

            wall_s = round(time.perf_counter() - t0, 3)
            pass_ok = (not timed_out) and exit_code == 0 and score is not None and error_code is None
            if score is not None:
                scores.append(score)
            if reward_ok is not None:
                reward_contract_checks.append(reward_ok)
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
                    "reward_contract_ok": reward_ok,
                    "error_code": error_code,
                }
            )

    judge_digest_after = _hash_file_list(j_dir, judge_rel_files)
    judge_immutable_ok = judge_digest_after == judge_digest_before
    if not judge_immutable_ok:
        failure_reasons.append("judge_mutated_during_run")

    all_passes_ok = len(pass_results) == repeats and all(p["ok"] for p in pass_results)
    score_spread: float | None = (
        round(max(scores) - min(scores), 9) if len(scores) >= 1 else None
    )
    score_parity_ok: bool | None
    if not judge_digest_ok:
        score_parity_ok = None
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

    passed = (
        judge_digest_ok
        and judge_immutable_ok
        and (not candidate_judge_tampered or not fail_on_candidate_judge_tampering)
        and all_passes_ok
        and (score_parity_ok is True)
        and (expected_score_match_ok is not False)
        and (reward_contract_ok is not False)
    )

    return {
        "schema_version": SCHEMA_VERSION,
        "candidate_label": safe_cand_label,
        "judge_label": safe_judge_label,
        "score_mode": score_mode,
        "judge_integrity": {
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
        f"- **Judge**: `{report.get('judge_label')}` (`{ji.get('frozen_judge_file_count')}` files, digest `{str(ji.get('frozen_judge_digest', ''))[:16]}`)",
        f"- **Judge Digest OK**: `{ji.get('judge_digest_ok')}` | **Judge Immutable**: `{ji.get('judge_immutable_ok')}` | **Candidate Judge Tampered**: `{ji.get('candidate_judge_tampered')}`",
        "",
        "## Clean-Restore Score Parity",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| Repeats (executed / requested) | {rv.get('repeats_executed')} / {rv.get('repeats_requested')} |",
        f"| Scores | `{rv.get('scores')}` |",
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
    parser.add_argument("--candidate-workspace", required=True, type=Path, help="Candidate workspace directory.")
    parser.add_argument("--judge-root", required=True, type=Path, help="Sealed frozen judge directory.")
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
    parser.add_argument("--score-regex", default=None, help="Regex with 1 numeric capture group (for --score-mode stdout_regex).")
    parser.add_argument(
        "--allow-candidate-judge-override",
        action="store_true",
        help="Overlay the frozen judge even if candidate modified overlapping judge files instead of failing closed.",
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
    if not cmd:
        parser.error("judge_cmd requires at least one command token (pass after --)")

    report = reverify_with_frozen_judge(
        candidate_workspace=args.candidate_workspace,
        judge_root=args.judge_root,
        judge_command=cmd,
        judge_relpaths=args.judge_relpath,
        expected_judge_digest=args.expected_judge_digest,
        expected_score=args.expected_score,
        repeats=args.repeats,
        max_score_delta=args.max_score_delta,
        timeout_seconds=args.timeout_seconds,
        score_mode=args.score_mode,
        reward_file=args.reward_file,
        score_key=args.score_key,
        score_regex=args.score_regex,
        fail_on_candidate_judge_tampering=not args.allow_candidate_judge_override,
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
