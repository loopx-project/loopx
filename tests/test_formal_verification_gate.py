"""Tests for LoopX formal verification gate (L0.5 static guard, L2 axiom whitelist, honest 3-state)."""
from __future__ import annotations

from pathlib import Path
import sys

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_formal_verification as formal  # noqa: E402


REPO_ROOT = Path(__file__).resolve().parent.parent


def test_repo_l05_static_guard_passes_with_v436_pin_and_full_print_axioms() -> None:
    res = formal.check_static_lean_hygiene(REPO_ROOT)
    assert res["ok"] is True, res["violations"]
    assert res["expected_toolchain"] == "leanprover/lean4:v4.36.0"
    assert res["lean_file_count"] == 34
    assert res["pack_formal_leaf_count"] >= 11


def test_static_guard_rejects_sorry_custom_axiom_native_decide_and_missing_print(
    tmp_path: Path,
) -> None:
    (tmp_path / "tests" / "models" / "host_lease").mkdir(parents=True)
    (tmp_path / "regression").mkdir(parents=True)
    (tmp_path / "tests" / "models" / "host_lease" / "lean-toolchain").write_text(
        "leanprover/lean4:v4.36.0\n", encoding="utf-8"
    )
    (tmp_path / "regression" / "lean-toolchain").write_text(
        "leanprover/lean4:v4.22.0\n", encoding="utf-8"
    )
    (tmp_path / "regression" / "Bad.lean").write_text(
        "-- sorry inside comment is ignored\n"
        "/- axiom inside nested /- block -/ comment is ignored -/\n"
        "axiom bogus : False\n"
        "theorem sneaky : True := by sorry\n"
        "theorem dec : 1 = 1 := by native_decide\n",
        encoding="utf-8",
    )
    res = formal.check_static_lean_hygiene(tmp_path)
    assert res["ok"] is False
    codes = {v["code"] for v in res["violations"]}
    assert "lean_toolchain_mismatch" in codes
    assert "forbidden_sorry" in codes
    assert "forbidden_custom_axiom" in codes
    assert "forbidden_native_decide" in codes
    assert "missing_print_axioms" in codes


def test_l2_axiom_parser_enforces_standard_three_axioms_whitelist() -> None:
    clean_out = (
        "'Foo.ok1' does not depend on any axioms\n"
        "'Foo.ok2' depends on axioms: [propext,\n Classical.choice,\n Quot.sound]\n"
    )
    observed, violations = formal.parse_print_axioms_output(clean_out)
    assert observed == {
        "Foo.ok1": [],
        "Foo.ok2": ["propext", "Classical.choice", "Quot.sound"],
    }
    assert violations == []

    bad_out = (
        "'Foo.bad1' depends on axioms: [propext, sorryAx]\n"
        "'Foo.bad2' depends on axioms: [Lean.ofReduceBool, propext]\n"
        "'Foo.bad3' depends on axioms: [MyCustomAxiom]\n"
    )
    _, bad_violations = formal.parse_print_axioms_output(bad_out)
    assert len(bad_violations) == 3
    assert all(v["code"] == "disallowed_lean_axiom" for v in bad_violations)


def test_missing_toolchains_report_honest_skipped_toolchain_absent(
    monkeypatch,
) -> None:
    monkeypatch.setattr(formal, "_resolve_lean_binary", lambda explicit=None: None)
    monkeypatch.setattr(formal, "_resolve_java_binary", lambda explicit=None: (None, None))
    monkeypatch.setattr(formal, "_resolve_tla_jar", lambda explicit=None: None)

    payload, rc = formal.evaluate_formal_gate(REPO_ROOT, require_toolchains=False)
    assert rc == 0
    assert payload["status"] == "skipped_toolchain_absent"
    assert payload["formal_proofs_unverified"] is True
    assert payload["static_guard"]["ok"] is True

    strict_payload, strict_rc = formal.evaluate_formal_gate(REPO_ROOT, require_toolchains=True)
    assert strict_rc == 1
    assert strict_payload["status"] == "failed"
    assert strict_payload["formal_proofs_unverified"] is True


def test_lean_probe_and_compile_timeouts_emit_structured_json(tmp_path: Path) -> None:
    import json
    import os
    import subprocess

    script = REPO_ROOT / "scripts" / "check_formal_verification.py"

    probe_stall = tmp_path / "lean-probe-stall"
    probe_stall.write_text("#!/bin/sh\nsleep 2\n", encoding="utf-8")
    probe_stall.chmod(0o755)
    probe_proc = subprocess.run(
        [
            sys.executable,
            str(script),
            "--require-toolchains",
            "--format",
            "json",
            "--lean-bin",
            str(probe_stall),
        ],
        env={**os.environ, "LOOPX_FORMAL_PROBE_TIMEOUT_SECONDS": "0.15"},
        text=True,
        capture_output=True,
        check=False,
    )
    assert probe_proc.returncode == 1
    probe_payload = json.loads(probe_proc.stdout)
    assert probe_payload["status"] == "failed"
    assert probe_payload["static_guard"]["ok"] is True
    assert probe_payload["lean"]["status"] == "failed"
    assert probe_payload["lean"]["stage"] == "lean_version_probe"
    assert probe_payload["lean"]["failures"][0]["code"] == "lean_version_timeout"

    compile_stall = tmp_path / "lean-compile-stall"
    compile_stall.write_text(
        '#!/bin/sh\nif [ "$1" = "--version" ]; then echo "Lean (version 4.36.0, arm64-apple-darwin)"; exit 0; fi\nsleep 2\n',
        encoding="utf-8",
    )
    compile_stall.chmod(0o755)
    compile_proc = subprocess.run(
        [
            sys.executable,
            str(script),
            "--require-toolchains",
            "--format",
            "json",
            "--lean-bin",
            str(compile_stall),
            "--workers",
            "2",
        ],
        env={**os.environ, "LOOPX_FORMAL_CHECK_TIMEOUT_SECONDS": "0.15"},
        text=True,
        capture_output=True,
        check=False,
    )
    assert compile_proc.returncode == 1
    compile_payload = json.loads(compile_proc.stdout)
    assert compile_payload["status"] == "failed"
    assert compile_payload["static_guard"]["ok"] is True
    assert compile_payload["lean"]["status"] == "failed"
    assert any(f["code"] == "lean_compile_timeout" for f in compile_payload["lean"]["failures"])
