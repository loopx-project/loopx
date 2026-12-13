"""Managed entrypoint for the two fixed public Domain Pack references."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import runpy
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

PACKAGE = Path(__file__).resolve().parent
CASES = PACKAGE / "cases.json"
SAMPLE_PATH = Path("examples/control_plane/domain-pack-local-worktree-smoke.py")
SAMPLE = PACKAGE / SAMPLE_PATH
SOURCE_INFO = PACKAGE / "sample-source.json"
REQUEST_SCHEMA = "loopx_domain_pack_reference_request_v0"
RESPONSE_SCHEMA = "loopx_domain_pack_reference_response_v0"


class ReferenceError(RuntimeError):
    """A refusal with a public reason suitable for a managed response."""


def _environment() -> dict[str, str]:
    env = dict(os.environ)
    for name in ("NODE_OPTIONS", "NODE_PATH", "PYTHONHOME", "PYTHONPATH"):
        env.pop(name, None)
    for name in tuple(env):
        if name.startswith("GIT_"):
            env.pop(name)
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_TERMINAL_PROMPT="0",
        GIT_AUTHOR_DATE="2000-01-01T00:00:00Z",
        GIT_COMMITTER_DATE="2000-01-01T00:00:00Z",
        PYTHONDONTWRITEBYTECODE="1",
    )
    return env


def _operator_runtime():
    try:
        import loopx.domain_packs.operator_runtime as runtime
    except ModuleNotFoundError as exc:
        if exc.name not in {"loopx.domain_packs", "loopx.domain_packs.operator_runtime"}:
            raise
        raise ReferenceError("reference_core_runner_missing") from exc
    return runtime


def _prerequisites() -> tuple[tuple[str, ...], str]:
    if not SAMPLE.is_file() or not SOURCE_INFO.is_file():
        raise ReferenceError("reference_source_missing")
    runtime = _operator_runtime()
    module_uri = runtime.operator_module_uri()
    if module_uri is None:
        raise ReferenceError("reference_core_runner_missing")
    if shutil.which("git") is None:
        raise ReferenceError("reference_git_unavailable")
    node = runtime.operator_node_command(timeout=3)
    if not node:
        raise ReferenceError("reference_node_unavailable")
    return node, module_uri


def _sample_request() -> str:
    try:
        request = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise ReferenceError("invalid_reference_request") from exc
    if (
        not isinstance(request, dict)
        or request.keys() != {"schema_version", "sample"}
        or request["schema_version"] != REQUEST_SCHEMA
        or request["sample"] not in ("pipeline", "interaction")
    ):
        raise ReferenceError("invalid_reference_request")
    return request["sample"]


def _pin_sample(repository: Path, env: dict[str, str]) -> str:
    target = repository / SAMPLE_PATH
    target.parent.mkdir(parents=True)
    shutil.copyfile(SAMPLE, target)
    git = ["git", "-C", str(repository), "-c", "core.hooksPath=/dev/null"]
    for args in (
        ["init", "--quiet", "--template="],
        ["add", "--", str(SAMPLE_PATH)],
        ["-c", "user.name=LoopX Reference", "-c", "user.email=reference@example.invalid",
         "commit", "--quiet", "-m", "Pin the public reference operator"],
    ):
        subprocess.run([*git, *args], env=env, capture_output=True, check=True, timeout=4)
    return subprocess.check_output([*git, "rev-parse", "HEAD"], env=env, text=True, timeout=4).strip()


def _run(sample: str) -> dict[str, Any]:
    guard = _operator_runtime().inspect_byoc_zero_egress()
    if guard is None:
        raise ReferenceError("byoc_zero_egress_env_required")
    if not guard["ready"]:
        raise ReferenceError(guard["reason"])
    if any(not os.statvfs(path).f_flag & os.ST_RDONLY for path in (PACKAGE, CASES)):
        raise ReferenceError("reference_oracle_mount_writable")

    node, module_uri = _prerequisites()
    source = json.loads(SOURCE_INFO.read_text(encoding="utf-8"))
    if hashlib.sha256(SAMPLE.read_bytes()).hexdigest() != source["sha256"]:
        raise ReferenceError("reference_sample_digest_mismatch")
    case = json.loads(CASES.read_text(encoding="utf-8"))[sample]
    pack = runpy.run_path(str(SAMPLE))["Pack"]
    manifest = pack(sample, case["invariant"], case["counterexample"], ()).manifest()
    env = _environment()
    with TemporaryDirectory(prefix="loopx-domain-pack-reference-") as folder:
        repository = Path(folder)
        commit = _pin_sample(repository, env)
        result = subprocess.run(
            [*node, str(PACKAGE / "run.mjs")],
            input=json.dumps({
                "operatorModule": module_uri,
                "python": sys.executable,
                "repository": str(repository),
                "commit": commit,
                "manifest": manifest,
                "guard": guard,
                "sample": sample,
                "input": case["input"],
            }),
            env=env,
            text=True,
            encoding="utf-8",
            capture_output=True,
            check=True,
            timeout=20,
        )
    outcome = json.loads(result.stdout)
    if not outcome["ok"]:
        raise ReferenceError(outcome["code"])
    if outcome["commit"] != commit:
        raise ReferenceError("reference_checkout_mismatch")
    if outcome["output"] != case["expected"]:
        raise ReferenceError("sample_trace_mismatch")
    return {
        "sample": sample, "output": outcome["output"], "sample_source": source,
        "commit": outcome["commit"],
    }


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--doctor", action="store_true")
    try:
        if parser.parse_args().doctor:
            _prerequisites()
            return 0
        result = _run(_sample_request())
    except (ReferenceError, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        code = str(exc) if isinstance(exc, ReferenceError) else "reference_execution_failed"
        print(json.dumps({"ok": False, "schema_version": RESPONSE_SCHEMA, "code": code}))
        return 1
    print(json.dumps({"ok": True, "schema_version": RESPONSE_SCHEMA, "result": result}))
    return 0
