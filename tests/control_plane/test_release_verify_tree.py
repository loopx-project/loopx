"""Named-release VerifyTree evidence must be complete and attributable."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest

from loopx.control_plane.testing.release_commit_qualification import (
    build_exact_release_commit_qualification,
    collect_release_source_identity,
)
from tests.control_plane.release_verify_tree_fixture import digest, verify_tree_fields


ROOT = Path(__file__).resolve().parents[2]


def _manifest() -> dict[str, Any]:
    source = {"git_commit": "1" * 40, "git_tree": "2" * 40, "git_dirty": False,
              "package_version": "1.0.0", "version_tag": "v1.0.0"}
    evidence = {
        "schema_version": "exact_release_check_receipt_v0", "source": source,
        "status": "passed", "result_schema_version": "release_verify_tree_summary_v0",
        "completed_at": datetime.now(timezone.utc).isoformat(), **verify_tree_fields("1" * 40),
    }
    return {"schema_version": "exact_release_commit_qualification_manifest_v0", "candidate": source,
            "claims": {}, "qualifications": {"verify_tree": evidence}}


@pytest.mark.parametrize("change", [
    "partial", "duplicate", "wrong_tier", "empty", "extra", "preview", "tamper", "digest", "noninteger",
    "invalid_day", "missing_timezone", "padded_timestamp",
])
def test_invalid_pack_is_not_evidence(change: str) -> None:
    manifest = _manifest()
    check = manifest["qualifications"]["verify_tree"]
    packs = check["summary"]["packs"]
    receipt = packs[0]["attestation"]
    if change == "partial":
        packs.pop()
    elif change == "duplicate":
        packs[1] = packs[0]
    elif change == "wrong_tier":
        receipt["tier"] = "L3_held_out"
    elif change == "empty":
        packs[0]["executed_suite_count"] = 0
    elif change == "extra":
        packs[0]["log"] = "never-echo-this"
    elif change == "preview":
        receipt["verified_only"] = True
    elif change == "invalid_day":
        receipt["generated_at"] = "2026-02-29T00:00:00+00:00"
    elif change == "missing_timezone":
        receipt["generated_at"] = "2026-11-22T05:30:00"
    elif change == "padded_timestamp":
        receipt["generated_at"] += " "
    elif change == "tamper":
        receipt["passed_count"] += 1
    elif change == "digest":
        check["result_digest"] = "sha256:" + "7" * 64
    else:
        packs[0]["executed_suite_count"] = True
    if change != "tamper":
        receipt.pop("attestation_sha256")
        receipt["attestation_sha256"] = digest(receipt)
    if change != "digest":
        check["result_digest"] = "sha256:" + digest(check["summary"])
    with pytest.raises(ValueError, match="verify_tree") as error:
        build_exact_release_commit_qualification(manifest)
    assert "never-echo-this" not in str(error.value)


@pytest.mark.parametrize(("field", "value", "failure"), [
    ("candidate_core_sha", "3" * 40, "verify_tree_core_mismatch"),
    ("pinned_tree_sha", "4" * 40, "verify_tree_revision_mismatch"),
    ("passed_count", 0, "verify_tree_incomplete"),
    ("skipped_count", 1, "verify_tree_incomplete"),
    ("executed_suite_count", 1, "verify_tree_incomplete"),
    ("failed_count", 1, "verify_tree_failed"),
    ("exit_code", 1, "verify_tree_failed"),
])
def test_even_intact_attestations_need_full_success_on_both_revisions(
    field: str, value: object, failure: str,
) -> None:
    manifest = _manifest()
    check = manifest["qualifications"]["verify_tree"]
    pack = check["summary"]["packs"][2]
    receipt = pack["attestation"]
    if field == "executed_suite_count":
        pack[field] = value
    else:
        receipt[field] = value
    receipt.pop("attestation_sha256")
    receipt["attestation_sha256"] = digest(receipt)
    check["result_digest"] = "sha256:" + digest(check["summary"])
    result = build_exact_release_commit_qualification(manifest)
    assert result["ready_for_release"] is False
    assert result["qualification_failures"] == [failure]


def test_runner_binds_both_clean_sources_and_invalidates_old_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    core, pack, output = (tmp_path / name for name in ("candidate", "external", "results"))
    for root in (core, pack):
        root.mkdir()
    (core / "loopx").mkdir()
    (core / "loopx/__init__.py").write_text('__version__ = "1.0.0"\n', encoding="utf-8")
    (core / "pyproject.toml").write_text('[project]\nname = "loopx"\nversion = "1.0.0"\n', encoding="utf-8")
    (pack / "scripts").mkdir()
    # This stand-in exposes only aggregate synthetic evidence. It never imports a private checkout.
    fixture = (Path(__file__).parent / "release_verify_tree_fixture.py").read_text(encoding="utf-8")
    runner = pack / "scripts/run_verify_tree_pack.py"
    runner.write_text(fixture + '''
import argparse, os, subprocess, sys
from pathlib import Path
p = argparse.ArgumentParser()
p.add_argument("--core-repo")
p.add_argument("--pack")
p.add_argument("--release-evidence-out")
args = p.parse_args()
assert "PYTEST_ADDOPTS" not in os.environ and "LOOPX_VERIFY_BIN" not in os.environ
root = Path(__file__).resolve().parents[1]
with (root.parent / "invocations").open("a", encoding="utf-8") as log:
    print(args.pack, file=log)
def head(path):
    return subprocess.check_output(["git", "-C", str(path), "rev-parse", "HEAD"], text=True).strip()
fault = (root / "fault").read_text() if (root / "fault").exists() else ""
requested = args.pack
if fault == "swap":
    requested = {"loopx-held-out-eval": "loopx-held-out-bench",
                 "loopx-held-out-bench": "loopx-held-out-eval"}.get(requested, requested)
raw = json.dumps(pack_evidence(requested, head(args.core_repo), head(root)))
if fault == "conflict":
    raw = raw.replace('"failed_count": 0', '"failed_count": 1, "failed_count": 0')
Path(args.release_evidence_out).write_text(raw)
print("private-output", file=sys.stderr)
if fault == "interrupt" or (root.parent / ("fail-" + args.pack)).exists():
    print("private-output" * 6000)
    raise SystemExit(1)
if fault == "move":
    (root / "changed").touch()
''', encoding="utf-8")

    def seal(repo: Path) -> str:
        def git(*args: str) -> str:
            return subprocess.check_output(["git", "-C", str(repo), "-c", "user.name=Fixture",
                                            "-c", "user.email=fixture.invalid", "-c", "commit.gpgsign=false",
                                            *args], text=True, stderr=subprocess.PIPE).strip()
        git("init", "--quiet")
        git("add", "--", *(p.name for p in repo.iterdir() if p.name != ".git"))
        git("commit", "--quiet", "-m", "synthetic release source")
        return git("rev-parse", "HEAD")

    (core / "tests").mkdir()
    case = core / "tests/test_example.py"
    case.write_text("def test_example(): pass")
    seal(core)
    pin = seal(pack)

    invocations = tmp_path / "invocations"
    packs = ["loopx-core-deep", "loopx-held-out-eval", "loopx-held-out-bench"]

    def run(
        revision: str | None, success: bool, *, attempts: int = 0, logs: Path | None = None,
        resume: bool | None = None, expected: list[str] | None = None, retained: bytes | None = None,
    ) -> None:
        invocations.unlink(missing_ok=True)
        outcome = subprocess.run([
            sys.executable, str(ROOT / "scripts/qualify_release_commit.py"),
            "--repo-root", str(core), "--output-dir", str(output),
            "--only-verify-tree", "--verify-tree-repo", str(pack),
            *([] if resume is None else ["--resume" if resume else "--no-resume"]),
            *(["--verify-tree-diagnostics-dir", str(logs)] if logs else []),
            *(["--verify-tree-revision", revision] if revision is not None else []),
        ], capture_output=True, text=True,
           env={**os.environ, "LOOPX_VERIFY_BIN": "other", "PYTEST_ADDOPTS": "-k nothing"})
        assert "private-output" not in outcome.stdout + outcome.stderr
        if not revision:
            assert "--verify-tree-revision" in outcome.stderr
        assert (outcome.returncode == 0) is success, outcome.stderr
        launched = invocations.read_text(encoding="utf-8").splitlines() if invocations.exists() else []
        assert launched == (expected if expected is not None else packs if success else packs[:attempts])
        receipt = output / "receipt-verify-tree.json"
        assert receipt.is_file() is success
        if success:
            value = json.loads(receipt.read_text(encoding="utf-8"))
            if retained is not None:
                assert receipt.read_bytes() == retained
            else:
                assert value["source"] == collect_release_source_identity(core)
            assert value["summary"]["pinned_tree_sha"] == revision
            assert str(tmp_path) not in json.dumps(value)
            assert len(value["summary"]["packs"]) == 3
            manifest = _manifest()
            manifest["candidate"] = value["source"]
            manifest["qualifications"]["verify_tree"] = value
            checked = build_exact_release_commit_qualification(manifest)
            assert checked["qualification_failures"] == []
            assert "verify_tree" in checked["completed_qualification_ids"]
            assert not checked["ready_for_release"]  # Other release evidence is still required.

    cache = tmp_path / "tokenizer"
    cache.mkdir()
    data = cache / "vocab"
    data.write_bytes(b"first")
    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(cache))

    def checkpoint(index: int) -> Path:
        return output / f"verify-tree-{packs[index]}.checkpoint.json"

    # Interrupt the second pack after it emitted an otherwise valid report.
    failure = tmp_path / ("fail-" + packs[1])
    failure.touch()
    run(pin, False, attempts=2)
    assert checkpoint(0).is_file() and not checkpoint(1).exists()
    previous = checkpoint(0).read_bytes()
    failure.unlink()
    run(pin, True, expected=packs[1:])
    assert checkpoint(0).read_bytes() == previous
    run(pin, True, resume=True, expected=[])

    # A tooling venv must not certify dependencies of a different candidate venv.
    (core / ".git/info/exclude").write_text("/.venv/\n", encoding="utf-8")
    other = core / ".venv/bin/python"
    other.parent.mkdir(parents=True)
    other.touch()
    run(pin, True, resume=True)
    assert not any(checkpoint(i).exists() for i in range(len(packs)))
    other.unlink()
    other.parent.rmdir()
    other.parent.parent.rmdir()
    run(pin, True, resume=True)
    run(pin, True, resume=True, expected=[])
    # Same length and timestamp are insufficient when input bytes changed.
    before = data.stat()
    data.write_bytes(b"other")
    os.utime(data, ns=(before.st_atime_ns, before.st_mtime_ns))
    run(pin, True, resume=True)
    # Copying a prior result under a new input key does not bind the two.
    mixed = json.loads(previous)
    mixed["inputs"] = json.loads(checkpoint(0).read_bytes())["inputs"]
    checkpoint(0).write_text(json.dumps(mixed), encoding="utf-8")
    run(pin, True, resume=True, expected=packs[:1])
    # Both L3 receipts pass the same tier check. Their identities still matter.
    checkpoint(1).write_bytes(checkpoint(2).read_bytes())
    run(pin, True, resume=True, expected=packs[1:2])
    entry = json.loads(checkpoint(0).read_bytes())
    entry["report"]["executed_suite_count"] += 1
    checkpoint(0).write_text(json.dumps(entry), encoding="utf-8")
    checkpoint(2).write_text("{", encoding="utf-8")
    run(pin, True, resume=True, expected=packs[::2])
    retained = (output / "receipt-verify-tree.json").read_bytes()

    # Keep the injected faults and their checkpoints in one interpreter.
    # pytest's import paths can expose a different distribution inventory than the CLI.
    from loopx.control_plane.testing.release_metadata import read_release_json
    from scripts import qualify_release_verify_tree as vt

    scratch = tmp_path / "replay"
    scratch.mkdir()

    def replay(prior: object = None) -> dict[str, Any] | None:
        return vt.run_release_verify_tree(
            core=core, source=collect_release_source_identity(core), pack_repo=pack,
            expected_revision=pin, output_dir=scratch, resume=True, previous=prior,
        )[1]

    def saved(index: int) -> Path:
        return scratch / checkpoint(index).name

    invocations.unlink()
    assert replay() is None
    assert invocations.read_text().splitlines() == packs
    invocations.unlink()
    last = saved(2).read_bytes()
    for complete in (True, False):
        if not complete:
            saved(2).unlink()

        def change_cache(path: Path) -> Any:
            value = read_release_json(path)
            if path == saved(2 if complete else 1):
                data.write_bytes(b"first")
            return value

        with monkeypatch.context() as patch:
            patch.setattr(vt, "read_release_json", change_cache)
            with pytest.raises(ValueError, match="inputs changed"):
                replay()
        assert not invocations.exists()
        data.write_bytes(b"other")
    saved(2).write_bytes(last)

    case.write_text("def test_example(): assert True")
    seal(core)
    run(pin, True, expected=[], retained=retained)
    prior = json.loads(retained)
    assert replay(prior) == prior
    assert not invocations.exists()

    # Only the interval between ancestry validation and checkpoint reads
    # sees the old vocabulary. It must not qualify the new invocation.
    data.write_bytes(b"first")

    def restore_old_cache(*args: Any, **kwargs: Any) -> Any:
        result = build_exact_release_commit_qualification(*args, **kwargs)
        data.write_bytes(b"other")
        return result

    def restore_current_cache(path: Path) -> Any:
        data.write_bytes(b"first")
        return read_release_json(path)

    with monkeypatch.context() as patch:
        patch.setattr(vt, "build_exact_release_commit_qualification", restore_old_cache)
        patch.setattr(vt, "read_release_json", restore_current_cache)
        assert replay(prior) is None
    assert invocations.read_text().splitlines() == packs
    data.write_bytes(b"other")

    # A missing checkpoint cannot be replaced by a pack from another commit.
    checkpoint(1).unlink()
    run(pin, True)
    (core / "new-source").touch()
    seal(core)
    run(pin, True, resume=True)
    (pack / "new-pin").touch()
    new_pin = seal(pack)
    run(pin, False, resume=True)
    pin = new_pin
    run(pin, True, resume=True)
    # A fresh retry may never expose a previous success after failing.
    failure.touch()
    run(pin, False, resume=False, attempts=2)
    failure.unlink()
    run(pin, True, resume=True, expected=packs[:2])

    private = tmp_path / "private"
    run(pin, True, logs=private, expected=[])
    assert not list(private.iterdir())
    for unsafe in (private, output / "logs", core / "logs", pack / "logs"):
        run(pin, False, logs=unsafe)
    for protected in (output, core, pack):
        alias = protected.with_name(protected.name.upper())
        if alias.exists() and alias.samefile(protected):
            run(pin, False, logs=alias / "logs")
            assert not (protected / "logs").exists()
    # Never turn whatever is checked out into the reviewed release pin.
    run(None, False)
    run("", False)
    run(pin, True, expected=[])
    run("0" * 40, False)
    # A swapped pair of L3 replies still forms a valid set. Bind each one to its invocation.
    for fault, attempts in (("conflict", 1), ("swap", 2), ("interrupt", 1), ("move", 1)):
        (pack / "fault").write_text(fault, encoding="utf-8")
        if fault == "conflict":
            run(pin, False, attempts=0)  # Dirty pack checkout.
        revision = seal(pack)
        run(revision, False, attempts=attempts)
        if fault == "interrupt":
            logs = tmp_path / "failure"
            run(revision, False, attempts=1, logs=logs)
            log, = logs.iterdir()
            assert log.name == "loopx-core-deep.log"
            assert log.stat().st_size == 65536 and b"private-output" in log.read_bytes()
            if os.name == "posix":
                assert (logs.stat().st_mode | log.stat().st_mode) & 0o077 == 0


def test_verify_tree_pack_command_restores_sigint_only_under_sig_ign(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import signal
    from scripts import qualify_release_verify_tree as vt_runner

    core = tmp_path / "core"
    runner = tmp_path / "run_verify_tree_pack.py"
    output = tmp_path / "evidence.json"

    monkeypatch.setattr(vt_runner.signal, "getsignal", lambda _sig: signal.SIG_DFL)
    plain = vt_runner._pack_command(core, runner, "loopx-core-deep", output)
    assert plain == [
        sys.executable, str(runner), "--core-repo", str(core), "--pack", "loopx-core-deep",
        "--release-evidence-out", str(output),
    ]

    if os.name == "posix":
        monkeypatch.setattr(vt_runner.signal, "getsignal", lambda _sig: signal.SIG_IGN)
        wrapped = vt_runner._pack_command(core, runner, "loopx-core-deep", output)
        assert wrapped[:2] == [sys.executable, "-c"]
        assert "SIG_DFL" in wrapped[2]
        assert wrapped[3:] == plain[1:]
