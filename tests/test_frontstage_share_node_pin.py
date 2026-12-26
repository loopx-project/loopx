"""The frontstage share bundle must default, not clobber, the LoopX node probe.

Both ``run()`` helpers prepend Homebrew directories for macOS tooling. On
ubuntu-24.04 the same prepend puts the image-default Node first, so the
goal-channel fixture's Effect runtime probe must not rely on PATH order
(#10951). The helpers therefore default ``LOOPX_NODE_BIN`` to the script's
own Node only when the inherited value is unset or blank; an explicit
non-blank value is the caller's authoritative, fail-closed choice and must
pass through untouched (see ``node_probe.resolve_node_executable``).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

RUN_HELPERS = (
    "examples/export-frontstage-share-bundle.mjs",
    "examples/frontstage-share-bundle-smoke.mjs",
)

RUN_ENV_BLOCK = re.compile(
    r"env:\s*\{[^}]*?"
    r'PATH:\s*\["/opt/homebrew/bin",\s*"/usr/local/bin",\s*process\.env\.PATH\]'
    r'\.filter\(Boolean\)\.join\(":"\),[^}]*?'
    r"LOOPX_NODE_BIN:\s*process\.env\.LOOPX_NODE_BIN\?\.trim\(\)\s*\?\s*"
    r"process\.env\.LOOPX_NODE_BIN\s*:\s*process\.execPath,",
)

UNCONDITIONAL_CLOBBER = re.compile(r"LOOPX_NODE_BIN:\s*process\.execPath\s*,")


@pytest.mark.parametrize("relpath", RUN_HELPERS)
def test_frontstage_share_run_helpers_default_job_selected_node(relpath: str) -> None:
    source = (REPO_ROOT / relpath).read_text(encoding="utf-8")
    assert '"/opt/homebrew/bin"' in source, f"{relpath} lost the macOS tooling PATH prepend"
    assert RUN_ENV_BLOCK.search(source), (
        f"{relpath} run() must default LOOPX_NODE_BIN to process.execPath only when"
        " the inherited value is unset or blank, so the fixture's Effect runtime"
        " probe uses the job-selected Node instead of a shadowing PATH entry"
    )
    assert not UNCONDITIONAL_CLOBBER.search(source), (
        f"{relpath} must not unconditionally overwrite an operator's explicit"
        " LOOPX_NODE_BIN; the Python probe treats a non-blank value as authoritative"
    )


# --- Real child-process contrasts at the real exporter entry -----------------
#
# The behavioral test below copies the real exporter and its transitive
# relative helper modules (plus enclosing package.json manifests for ESM
# resolution) into a minimal repository skeleton, so the actual
# `node examples/export-frontstage-share-bundle.mjs` entry runs its own
# run() wrapper and spawns real children. The skeleton's first two spawn
# targets (dashboard tsc and vite) record the LOOPX_NODE_BIN they received
# and, like the Python probe, execute that binary with `--version`. The
# pipeline intentionally stops at the homepage node_modules check; the
# recorded evidence is the assertion surface, not the build result.

EXPORTER = "examples/export-frontstage-share-bundle.mjs"

RELATIVE_MODULE_IMPORT = re.compile(
    r"""^[ \t]*(?:(?:import|export)\b(?:\{[^}]*\}|[^;\n])*?\bfrom\s*|import\s+)["'](\.{1,2}/[^"']+)["']""",
    re.MULTILINE,
)

TSC_STUB = r"""
const fs = require("node:fs");
const { spawnSync } = require("node:child_process");
const observed = Object.prototype.hasOwnProperty.call(process.env, "LOOPX_NODE_BIN")
  ? process.env.LOOPX_NODE_BIN
  : null;
const record = { child: "tsc", observed, self_exec: process.execPath };
if (observed) {
  const probe = spawnSync(observed, ["--version"], { encoding: "utf8" });
  record.probe_status = probe.status;
  record.probe_stdout = (probe.stdout ?? "").trim();
}
fs.appendFileSync(process.env.RECORD_LOG, JSON.stringify(record) + "\n");
"""

VITE_STUB = r"""
const fs = require("node:fs");
const path = require("node:path");
const observed = Object.prototype.hasOwnProperty.call(process.env, "LOOPX_NODE_BIN")
  ? process.env.LOOPX_NODE_BIN
  : null;
fs.appendFileSync(process.env.RECORD_LOG, JSON.stringify({ child: "vite", observed }) + "\n");
const outDir = process.argv[process.argv.indexOf("--outDir") + 1];
fs.mkdirSync(outDir, { recursive: true });
fs.writeFileSync(
  path.join(outDir, "index.html"),
  "<!doctype html><html><body>stub</body></html>",
);
"""


def _copy_relative_file(skeleton: Path, relpath: Path) -> None:
    dst = skeleton / relpath
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO_ROOT / relpath, dst)


def _exporter_relative_module_graph(entry: str = EXPORTER) -> list[Path]:
    repo_root = REPO_ROOT.resolve()
    pending = [(repo_root / entry).resolve()]
    visited: set[Path] = set()
    relpaths: list[Path] = []
    while pending:
        current = pending.pop()
        if current in visited:
            continue
        rel = current.relative_to(repo_root)
        assert current.is_file(), f"missing exporter module dependency: {rel}"
        visited.add(current)
        relpaths.append(rel)
        source = current.read_text(encoding="utf-8")
        for match in RELATIVE_MODULE_IMPORT.finditer(source):
            specifier = match.group(1)
            target = (current.parent / specifier).resolve()
            target.relative_to(repo_root)
            pending.append(target)
    return sorted(relpaths)


def _build_exporter_skeleton(skeleton: Path) -> None:
    repo_root = REPO_ROOT.resolve()
    copied_manifests: set[Path] = set()
    for relpath in _exporter_relative_module_graph():
        _copy_relative_file(skeleton, relpath)
        directory = (repo_root / relpath).parent
        while True:
            manifest = directory / "package.json"
            if manifest.is_file() and manifest not in copied_manifests:
                copied_manifests.add(manifest)
                _copy_relative_file(skeleton, manifest.relative_to(repo_root))
            if directory == repo_root:
                break
            directory = directory.parent
    dashboard = skeleton / "deprecated/dashboard/node_modules"
    (dashboard / "typescript/bin").mkdir(parents=True)
    (dashboard / "vite/bin").mkdir(parents=True)
    (skeleton / "deprecated/dashboard/package.json").write_text("{}\n", encoding="utf-8")
    (dashboard / "typescript/bin/tsc").write_text(TSC_STUB, encoding="utf-8")
    (dashboard / "vite/bin/vite.js").write_text(VITE_STUB, encoding="utf-8")


def _run_real_exporter(
    skeleton: Path, node: str, record_log: Path, loopx_node_bin: str | None
) -> subprocess.CompletedProcess[str]:
    out_dir = skeleton / "export-out"
    env = {k: v for k, v in os.environ.items() if k != "LOOPX_NODE_BIN"}
    env.update(
        RECORD_LOG=str(record_log),
        PATH=os.environ.get("PATH", ""),
    )
    if loopx_node_bin is not None:
        env["LOOPX_NODE_BIN"] = loopx_node_bin
    return subprocess.run(
        # realpath keeps argv[1] identical to the module URL node reports
        # (e.g. macOS exposes /tmp as a symlink to /private/tmp, which would
        # silently skip the exporter's own main() guard).
        [node, os.path.realpath(skeleton / EXPORTER), "--out-dir", str(out_dir)],
        cwd=skeleton, capture_output=True, text=True, timeout=120, env=env,
        check=False,
    )


def _read_records(record_log: Path) -> list[dict[str, object]]:
    # The explicit-value contrast's recording launcher also logs plain
    # "invoked ..." lines into the same file; JSON records start with "{".
    return [
        json.loads(line)
        for line in record_log.read_text(encoding="utf-8").splitlines()
        if line.startswith("{")
    ]


def _assert_real_children_ran(completed: subprocess.CompletedProcess[str]) -> None:
    # The exporter must have failed for the one expected skeleton reason
    # (no homepage dependencies) AFTER spawning the recorded children.
    assert "apps/presentation/site/node_modules" in completed.stderr, completed.stderr


def _write_node_recording_wrapper(skeleton: Path, real_node: str) -> Path:
    wrapper = skeleton / "recording-node.sh"
    wrapper.write_text(
        "#!/bin/sh\n"
        'printf \'%s\\n\' "invoked $*" >> "$RECORD_LOG"\n'
        f'exec "{real_node}" "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    return wrapper


def test_exporter_defaults_blank_or_missing_loopx_node_bin_to_its_own_node(
    tmp_path: Path,
) -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is required to run the real exporter entry")
    for label, inherited in (("missing", None), ("empty", ""), ("blank", "   ")):
        skeleton = tmp_path / f"skel-{label}"
        record_log = skeleton / "record.log"
        _build_exporter_skeleton(skeleton)
        completed = _run_real_exporter(skeleton, node, record_log, inherited)
        _assert_real_children_ran(completed)
        records = _read_records(record_log)
        assert [record["child"] for record in records] == ["tsc", "vite"], records
        # The tsc child's own exec path is the exporter's process.execPath
        # because the exporter spawns it with process.execPath directly.
        tsc = records[0]
        assert tsc["observed"] == tsc["self_exec"], tsc
        assert tsc["observed"] not in (None, ""), tsc
        for record in records:
            assert record["observed"] == tsc["observed"], record


def test_exporter_preserves_explicit_loopx_node_bin_recording_launcher(
    tmp_path: Path,
) -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is required to run the real exporter entry")
    skeleton = tmp_path / "skel-explicit"
    record_log = skeleton / "record.log"
    _build_exporter_skeleton(skeleton)
    recorder = _write_node_recording_wrapper(skeleton, node)
    completed = _run_real_exporter(skeleton, node, record_log, str(recorder))
    _assert_real_children_ran(completed)

    records = _read_records(record_log)
    assert [record["child"] for record in records] == ["tsc", "vite"], records
    for record in records:
        # The explicit value reached the child untouched, not replaced by
        # the exporter's own process.execPath.
        assert record["observed"] == str(recorder), record
    # Like node_probe, the tsc child executed the explicit binary with
    # --version; the recording launcher forwarded it to the real Node.
    tsc = records[0]
    assert tsc["probe_status"] == 0, tsc
    assert str(tsc["probe_stdout"]).startswith("v"), tsc
    wrapper_invocations = [
        line for line in record_log.read_text(encoding="utf-8").splitlines()
        if line.startswith("invoked ")
    ]
    # Only the tsc child replicates the probe's spawn; the recording
    # launcher must have been actually invoked as the node stand-in.
    assert wrapper_invocations == ["invoked --version"], wrapper_invocations
