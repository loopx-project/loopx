#!/usr/bin/env python3
"""Formal verification gate (L0.5 static guard + Lean 4 L1/L2/L3 + TLA+/TLC dual-config).

Provides honest three-state reporting (`passed`, `failed`, `skipped_toolchain_absent`)
so open-source contributors without Lean/Java toolchains get fast L0.5 static checks
without falsely reporting formal proofs as verified (`formal_proofs_unverified: true`),
while CI and managed environments run full pinned Lean v4.36.0 and TLC checks.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any

EXPECTED_LEAN_TOOLCHAIN = "leanprover/lean4:v4.36.0"
EXPECTED_LEAN_VERSION_SUBSTR = "4.36.0"
PINNED_TLA2TOOLS_SHA256 = (
    "28db9aefb82351b746c3d87cfab58a9c82ae704ebcc9ee7544b79e68462d6f1b"
)
ALLOWED_LEAN_AXIOMS = frozenset({"propext", "Classical.choice", "Quot.sound"})

_THEOREM_RE = re.compile(r"^\s*theorem\s+([A-Za-z0-9_'.]+)\b", re.MULTILINE)
_PRINT_AXIOMS_RE = re.compile(r"^\s*#print\s+axioms\s+([A-Za-z0-9_'.]+)\b", re.MULTILINE)
_FORBIDDEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("forbidden_sorry", re.compile(r"\bsorry\b")),
    ("forbidden_custom_axiom", re.compile(r"^\s*(?:private\s+|protected\s+)?axiom\s+", re.MULTILINE)),
    ("forbidden_native_decide", re.compile(r"\bnative_decide\b")),
    ("forbidden_decide_plus_native", re.compile(r"\bdecide\s+\+native\b")),
)
_AXIOM_LIST_RE = re.compile(
    r"'([^']+)'\s+depends on axioms:\s*\[([^\]]*)\]", re.MULTILINE
)
_AXIOM_NONE_RE = re.compile(
    r"^'([^']+)'\s+does not depend on any axioms\s*$", re.MULTILINE
)
_PACK_FORMAL_LEAF_RE = re.compile(
    r'runner:\s*"(lean4|tla)"\s*,\s*path:\s*"([^"]+)"', re.MULTILINE
)


def strip_lean_comments(source: str) -> str:
    """Strip Lean line (`--`) and nested block (`/- ... -/`) comments while preserving newlines."""
    out: list[str] = []
    i = 0
    n = len(source)
    depth = 0
    in_string = False
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if depth > 0:
            if ch == "/" and nxt == "-":
                depth += 1
                out.append("  ")
                i += 2
            elif ch == "-" and nxt == "/":
                depth -= 1
                out.append("  ")
                i += 2
            elif ch == "\n":
                out.append("\n")
                i += 1
            else:
                out.append(" ")
                i += 1
            continue
        if in_string:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
        elif ch == "/" and nxt == "-":
            depth = 1
            out.append("  ")
            i += 2
        elif ch == "-" and nxt == "-":
            while i < n and source[i] != "\n":
                out.append(" ")
                i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def discover_lean_files(repo_root: Path) -> list[Path]:
    regression = sorted((repo_root / "regression").glob("*.lean"))
    deadline = repo_root / "tests" / "models" / "host_lease" / "Deadline.lean"
    files = list(regression)
    if deadline.is_file():
        files.append(deadline)
    return files


def check_static_lean_hygiene(repo_root: Path) -> dict[str, Any]:
    """Run zero-dependency L0.5 static guard across Lean toolchains, files, and VerifyTree bindings."""
    violations: list[dict[str, str]] = []
    toolchain_files = [
        repo_root / "tests" / "models" / "host_lease" / "lean-toolchain",
        repo_root / "regression" / "lean-toolchain",
    ]
    for tc in toolchain_files:
        rel = str(tc.relative_to(repo_root))
        if not tc.is_file():
            violations.append({"code": "missing_lean_toolchain", "path": rel, "detail": "file missing"})
            continue
        pinned = tc.read_text(encoding="utf-8").strip()
        if pinned != EXPECTED_LEAN_TOOLCHAIN:
            violations.append(
                {
                    "code": "lean_toolchain_mismatch",
                    "path": rel,
                    "detail": f"expected {EXPECTED_LEAN_TOOLCHAIN}, found {pinned}",
                }
            )

    lean_files = discover_lean_files(repo_root)
    if not lean_files:
        violations.append({"code": "no_lean_files_found", "path": "regression", "detail": "0 .lean files"})

    for path in lean_files:
        rel = str(path.relative_to(repo_root))
        stripped = strip_lean_comments(path.read_text(encoding="utf-8"))
        for code, pattern in _FORBIDDEN_PATTERNS:
            if pattern.search(stripped):
                violations.append({"code": code, "path": rel, "detail": f"matched {pattern.pattern}"})
        theorems = _THEOREM_RE.findall(stripped)
        prints = set(_PRINT_AXIOMS_RE.findall(stripped))
        if not prints:
            violations.append(
                {
                    "code": "missing_print_axioms",
                    "path": rel,
                    "detail": "no #print axioms declarations found",
                }
            )
        else:
            missing_thms = [
                t for t in theorems if t not in prints and not any(p.endswith(f".{t}") for p in prints)
            ]
            if missing_thms:
                violations.append(
                    {
                        "code": "uncovered_theorems_in_print_axioms",
                        "path": rel,
                        "detail": f"theorems missing #print axioms: {', '.join(missing_thms)}",
                    }
                )

    pack_path = repo_root / "loopx" / "control_plane" / "verify_tree" / "pack_loopx.ts"
    bound_leaves: list[dict[str, str]] = []
    if pack_path.is_file():
        pack_src = pack_path.read_text(encoding="utf-8")
        for runner, leaf_rel in _PACK_FORMAL_LEAF_RE.findall(pack_src):
            bound_leaves.append({"runner": runner, "path": leaf_rel})
            if not (repo_root / leaf_rel).is_file():
                violations.append(
                    {
                        "code": "missing_pack_formal_leaf",
                        "path": leaf_rel,
                        "detail": f"declared in pack_loopx.ts ({runner}) but missing on disk",
                    }
                )

    return {
        "ok": not violations,
        "status": "passed" if not violations else "failed",
        "expected_toolchain": EXPECTED_LEAN_TOOLCHAIN,
        "lean_file_count": len(lean_files),
        "pack_formal_leaf_count": len(bound_leaves),
        "violations": violations,
    }


def parse_print_axioms_output(stdout: str) -> tuple[dict[str, list[str]], list[dict[str, str]]]:
    """Parse Lean `#print axioms` output (single- and multi-line) and enforce standard axioms."""
    observed: dict[str, list[str]] = {}
    violations: list[dict[str, str]] = []
    for m_none in _AXIOM_NONE_RE.finditer(stdout):
        observed[m_none.group(1)] = []
    for m_list in _AXIOM_LIST_RE.finditer(stdout):
        decl = m_list.group(1)
        axioms = [item.strip() for item in m_list.group(2).split(",") if item.strip()]
        observed[decl] = axioms
        disallowed = [ax for ax in axioms if ax not in ALLOWED_LEAN_AXIOMS]
        if disallowed:
            violations.append(
                {
                    "code": "disallowed_lean_axiom",
                    "declaration": decl,
                    "detail": f"disallowed axioms: {', '.join(disallowed)}",
                }
            )
    return observed, violations


def _resolve_lean_binary(explicit: str | None) -> str | None:
    candidates = [
        explicit,
        os.environ.get("LOOPX_LEAN_BIN"),
        shutil.which("lean"),
        str(Path.home() / ".elan" / "bin" / "lean"),
    ]
    for cand in candidates:
        if cand and Path(cand).is_file() and os.access(cand, os.X_OK):
            return cand
    return None


def _resolve_lean4checker_binary() -> str | None:
    for cand in (shutil.which("lean4checker"), str(Path.home() / ".elan" / "bin" / "lean4checker")):
        if cand and Path(cand).is_file() and os.access(cand, os.X_OK):
            return cand
    return None


def _resolve_java_binary(explicit: str | None) -> tuple[str | None, str | None]:
    java_home = os.environ.get("JAVA_HOME")
    candidates = [
        explicit,
        os.environ.get("LOOPX_JAVA_BIN"),
        str(Path(java_home) / "bin" / "java") if java_home else None,
        "/opt/homebrew/opt/openjdk@17/bin/java",
        "/usr/local/opt/openjdk@17/bin/java",
        str(Path.home() / ".cache" / "loopx-formal" / "jdk17" / "Contents" / "Home" / "bin" / "java"),
        shutil.which("java"),
    ]
    seen: set[str] = set()
    for cand in candidates:
        if not cand or cand in seen:
            continue
        seen.add(cand)
        if not (Path(cand).is_file() and os.access(cand, os.X_OK)):
            continue
        try:
            proc = subprocess.run(
                [cand, "-version"],
                capture_output=True,
                text=True,
                timeout=_timeout_seconds("LOOPX_FORMAL_PROBE_TIMEOUT_SECONDS", 10.0),
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        version_text = (proc.stderr or proc.stdout or "").strip()
        if proc.returncode == 0 and "Unable to locate a Java Runtime" not in version_text:
            first_line = version_text.splitlines()[0] if version_text else ""
            return cand, first_line
    return None, None


def _resolve_tla_jar(explicit: str | None) -> Path | None:
    candidates = [
        explicit,
        os.environ.get("LOOPX_TLA2TOOLS_JAR"),
        str(Path.home() / ".cache" / "loopx-formal" / "tla2tools.jar"),
    ]
    for cand in candidates:
        if cand and Path(cand).is_file():
            return Path(cand)
    return None


def _timeout_seconds(env_var: str, default: float) -> float:
    raw = os.environ.get(env_var)
    if raw:
        try:
            val = float(raw)
        except ValueError:
            return default
        if val > 0:
            return val
    return default


def _timeout_failure(
    code: str,
    stage: str,
    exc: subprocess.TimeoutExpired,
    **extra: Any,
) -> dict[str, Any]:
    cmd = (
        [str(part) for part in exc.cmd]
        if isinstance(exc.cmd, (list, tuple))
        else str(exc.cmd)
    )
    return {
        "code": code,
        "stage": stage,
        "command": cmd,
        "timeout_seconds": exc.timeout,
        "detail": f"command timed out after {exc.timeout}s",
        **extra,
    }


def _file_sha256(path: Path) -> str:
    h = sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def run_lean_verification(
    repo_root: Path,
    *,
    lean_bin: str | None = None,
    max_workers: int = 4,
) -> dict[str, Any]:
    """Run Lean L1 compilation (`-DwarningAsError=true`), L2 axiom whitelist, and conditional L3."""
    resolved = _resolve_lean_binary(lean_bin)
    if resolved is None:
        return {
            "status": "skipped_toolchain_absent",
            "ok": False,
            "verified": False,
            "reason": "lean binary not found (install elan with leanprover/lean4:v4.36.0)",
            "files_checked": 0,
            "theorems_verified": 0,
            "l3_replay": {"status": "skipped_toolchain_absent"},
            "failures": [],
        }

    probe_timeout = _timeout_seconds("LOOPX_FORMAL_PROBE_TIMEOUT_SECONDS", 30.0)
    try:
        version_proc = subprocess.run(
            [resolved, "--version"],
            cwd=repo_root / "regression",
            capture_output=True,
            text=True,
            timeout=probe_timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        return {
            "status": "failed",
            "ok": False,
            "verified": False,
            "lean_bin": resolved,
            "lean_version": None,
            "stage": "lean_version_probe",
            "reason": f"lean --version timed out after {exc.timeout}s",
            "files_checked": 0,
            "theorems_verified": 0,
            "l3_replay": {"status": "skipped_tool_absent"},
            "failures": [_timeout_failure("lean_version_timeout", "lean_version_probe", exc)],
        }
    version_str = (version_proc.stdout or version_proc.stderr or "").strip()
    if version_proc.returncode != 0:
        return {
            "status": "failed",
            "ok": False,
            "verified": False,
            "lean_bin": resolved,
            "lean_version": version_str,
            "reason": "lean --version failed",
            "files_checked": 0,
            "theorems_verified": 0,
            "l3_replay": {"status": "skipped_tool_absent"},
            "failures": [{"code": "lean_version_error", "detail": version_str}],
        }
    if EXPECTED_LEAN_VERSION_SUBSTR not in version_str:
        return {
            "status": "failed",
            "ok": False,
            "verified": False,
            "lean_bin": resolved,
            "lean_version": version_str,
            "reason": f"expected Lean {EXPECTED_LEAN_VERSION_SUBSTR}, observed {version_str}",
            "files_checked": 0,
            "theorems_verified": 0,
            "l3_replay": {"status": "skipped_tool_absent"},
            "failures": [{"code": "lean_version_mismatch", "detail": version_str}],
        }

    lean_files = discover_lean_files(repo_root)
    failures: list[dict[str, Any]] = []
    total_theorems = 0

    check_timeout = _timeout_seconds("LOOPX_FORMAL_CHECK_TIMEOUT_SECONDS", 120.0)

    def _compile_one(path: Path) -> tuple[str, int, dict[str, list[str]], list[dict[str, Any]]]:
        rel = str(path.relative_to(repo_root))
        try:
            proc = subprocess.run(
                [resolved, "-t", "0", "-DwarningAsError=true", str(path)],
                cwd=path.parent,
                capture_output=True,
                text=True,
                timeout=check_timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            return rel, -1, {}, [_timeout_failure("lean_compile_timeout", "lean_compile", exc, path=rel)]
        file_failures: list[dict[str, Any]] = []
        if proc.returncode != 0:
            file_failures.append(
                {
                    "code": "lean_compile_failed",
                    "path": rel,
                    "returncode": proc.returncode,
                    "detail": (proc.stderr or proc.stdout or "").strip()[:1200],
                }
            )
            return rel, proc.returncode, {}, file_failures
        observed, axiom_violations = parse_print_axioms_output(proc.stdout)
        if not observed:
            file_failures.append(
                {
                    "code": "lean_missing_axiom_output",
                    "path": rel,
                    "detail": "Lean exited 0 but emitted zero #print axioms lines",
                }
            )
        for v in axiom_violations:
            file_failures.append({**v, "path": rel})
        return rel, proc.returncode, observed, file_failures

    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(lean_files)))) as pool:
        for _rel, _rc, observed, file_failures in pool.map(_compile_one, lean_files):
            total_theorems += len(observed)
            failures.extend(file_failures)

    checker_bin = _resolve_lean4checker_binary()
    l3_replay: dict[str, Any] = {
        "status": "available_not_wired_without_lakefile" if checker_bin else "skipped_tool_absent",
        "binary": checker_bin,
    }
    passed = not failures
    return {
        "status": "passed" if passed else "failed",
        "ok": passed,
        "verified": passed,
        "lean_bin": resolved,
        "lean_version": version_str,
        "files_checked": len(lean_files),
        "theorems_verified": total_theorems,
        "allowed_axioms": sorted(ALLOWED_LEAN_AXIOMS),
        "l3_replay": l3_replay,
        "failures": failures,
    }


def run_tla_verification(
    repo_root: Path,
    *,
    java_bin: str | None = None,
    tla_jar: str | None = None,
    expected_sha256: str = PINNED_TLA2TOOLS_SHA256,
) -> dict[str, Any]:
    """Run TLC safe (`TurnRecovery.cfg`) and unsafe (`Unsafe.cfg`) dual-config checks."""
    resolved_java, java_version = _resolve_java_binary(java_bin)
    resolved_jar = _resolve_tla_jar(tla_jar)
    if resolved_java is None or resolved_jar is None:
        missing = []
        if resolved_java is None:
            missing.append("java17+")
        if resolved_jar is None:
            missing.append("tla2tools.jar")
        return {
            "status": "skipped_toolchain_absent",
            "ok": False,
            "verified": False,
            "reason": f"missing TLA+ toolchain components: {', '.join(missing)}",
            "failures": [],
        }

    actual_sha = _file_sha256(resolved_jar)
    if expected_sha256 and actual_sha != expected_sha256:
        return {
            "status": "failed",
            "ok": False,
            "verified": False,
            "java_bin": resolved_java,
            "java_version": java_version,
            "tla_jar_sha256": actual_sha,
            "failures": [
                {
                    "code": "tla_jar_sha256_mismatch",
                    "detail": f"expected {expected_sha256}, observed {actual_sha}",
                }
            ],
        }

    model_dir = repo_root / "tests" / "models" / "turn_recovery"
    failures: list[dict[str, Any]] = []
    runs: dict[str, dict[str, Any]] = {}
    with tempfile.TemporaryDirectory(prefix="loopx-tlc-") as tmp:
        work = Path(tmp)
        for name in ("TurnRecovery.tla", "TurnRecovery.cfg", "Unsafe.cfg"):
            shutil.copy2(model_dir / name, work / name)
        safe_meta = work / "safe"
        unsafe_meta = work / "unsafe"
        for label, cfg, meta, expect_rc, required_text in (
            ("safe", "TurnRecovery.cfg", safe_meta, 0, "No error has been found"),
            ("unsafe", "Unsafe.cfg", unsafe_meta, 12, "Invariant NoReplacement is violated"),
        ):
            tla_timeout = _timeout_seconds("LOOPX_FORMAL_CHECK_TIMEOUT_SECONDS", 120.0)
            try:
                proc = subprocess.run(
                    [
                        resolved_java,
                        "-Xmx256m",
                        "-XX:+UseParallelGC",
                        "-cp",
                        str(resolved_jar),
                        "tlc2.TLC",
                        "-cleanup",
                        "-seed",
                        "7416",
                        "-fp",
                        "0",
                        "-workers",
                        "1",
                        "-metadir",
                        str(meta),
                        "-config",
                        cfg,
                        "TurnRecovery.tla",
                    ],
                    cwd=work,
                    capture_output=True,
                    text=True,
                    timeout=tla_timeout,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                runs[label] = {
                    "config": cfg,
                    "returncode": None,
                    "expected_returncode": expect_rc,
                    "matched_oracle": False,
                    "timed_out": True,
                    "timeout_seconds": exc.timeout,
                }
                failures.append(
                    _timeout_failure(f"tlc_{label}_timeout", f"tlc_{label}", exc, config=cfg)
                )
                continue
            combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
            matched = proc.returncode == expect_rc and required_text in combined
            runs[label] = {
                "config": cfg,
                "returncode": proc.returncode,
                "expected_returncode": expect_rc,
                "matched_oracle": matched,
            }
            if not matched:
                failures.append(
                    {
                        "code": f"tlc_{label}_check_failed",
                        "config": cfg,
                        "returncode": proc.returncode,
                        "detail": combined.strip()[-1000:],
                    }
                )

    passed = not failures
    return {
        "status": "passed" if passed else "failed",
        "ok": passed,
        "verified": passed,
        "java_bin": resolved_java,
        "java_version": java_version,
        "tla_jar_sha256": actual_sha,
        "runs": runs,
        "failures": failures,
    }


def evaluate_formal_gate(
    repo_root: Path,
    *,
    static_only: bool = False,
    require_toolchains: bool = False,
    lean_bin: str | None = None,
    java_bin: str | None = None,
    tla_jar: str | None = None,
    expected_tla_sha256: str = PINNED_TLA2TOOLS_SHA256,
    max_workers: int = 4,
) -> tuple[dict[str, Any], int]:
    static_res = check_static_lean_hygiene(repo_root)
    if static_only:
        payload = {
            "schema_version": "loopx_formal_verification_gate_v0",
            "status": "passed" if static_res["ok"] else "failed",
            "ok": static_res["ok"],
            "formal_proofs_unverified": True,
            "static_guard": static_res,
            "lean": {"status": "skipped_static_only", "verified": False},
            "tla": {"status": "skipped_static_only", "verified": False},
        }
        return payload, 0 if static_res["ok"] else 1

    lean_res = run_lean_verification(repo_root, lean_bin=lean_bin, max_workers=max_workers)
    tla_res = run_tla_verification(
        repo_root,
        java_bin=java_bin,
        tla_jar=tla_jar,
        expected_sha256=expected_tla_sha256,
    )

    any_failed = (
        not static_res["ok"]
        or lean_res["status"] == "failed"
        or tla_res["status"] == "failed"
    )
    any_skipped = (
        lean_res["status"] == "skipped_toolchain_absent"
        or tla_res["status"] == "skipped_toolchain_absent"
    )
    if any_failed or (require_toolchains and any_skipped):
        overall_status = "failed"
        exit_code = 1
    elif any_skipped:
        overall_status = "skipped_toolchain_absent"
        exit_code = 0
    else:
        overall_status = "passed"
        exit_code = 0

    payload = {
        "schema_version": "loopx_formal_verification_gate_v0",
        "status": overall_status,
        "ok": exit_code == 0,
        "formal_proofs_unverified": any_skipped or overall_status == "failed",
        "require_toolchains": require_toolchains,
        "static_guard": static_res,
        "lean": lean_res,
        "tla": tla_res,
    }
    return payload, exit_code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LoopX formal verification gate (L0.5/L1/L2/L3 + TLA+).")
    parser.add_argument("--repo-root", default=str(Path(__file__).resolve().parent.parent))
    parser.add_argument("--static-only", action="store_true", help="Run only zero-dependency L0.5 static guard.")
    parser.add_argument(
        "--require-toolchains",
        action="store_true",
        help="Fail closed if Lean v4.36.0 or Java+tla2tools.jar is absent (CI / managed mode).",
    )
    parser.add_argument("--lean-bin", default=None)
    parser.add_argument("--java-bin", default=None)
    parser.add_argument("--tla-jar", default=None)
    parser.add_argument("--tla-sha256", default=PINNED_TLA2TOOLS_SHA256)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--format", choices=("json", "markdown"), default="markdown")
    args = parser.parse_args(argv)

    payload, exit_code = evaluate_formal_gate(
        Path(args.repo_root).resolve(),
        static_only=args.static_only,
        require_toolchains=args.require_toolchains,
        lean_bin=args.lean_bin,
        java_bin=args.java_bin,
        tla_jar=args.tla_jar,
        expected_tla_sha256=args.tla_sha256,
        max_workers=args.workers,
    )
    if args.format == "json":
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(
            f"LoopX Formal Verification Gate: status={payload['status']} "
            f"formal_proofs_unverified={payload['formal_proofs_unverified']} "
            f"static={payload['static_guard']['status']} "
            f"lean={payload['lean']['status']} tla={payload['tla']['status']}"
        )
        if not payload["ok"]:
            print(json.dumps(payload, indent=2, ensure_ascii=False), file=sys.stderr)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
