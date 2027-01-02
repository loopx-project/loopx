"""Cross-language parity tests for repository-relative write-scope normalization."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest

from loopx.control_plane.todos.text import (
    TODO_WRITE_SCOPE_MAX_CHARS,
    _normalize_single_write_scope,
    normalize_required_write_scopes,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
TS_CODEC = REPO_ROOT / "loopx" / "control_plane" / "work_items" / "write_scope_codec.ts"

VALID_SCOPES = [
    "src/main.ts",
    "  src/sub/main.ts  ",
    "./src/main.ts",
    "src/",
    "./",
    "././",
    "**",
    "loopx/**",
    "src/[]/./]x",
    "src/[!]/./]x",
    "src/[a/..]/file.ts",
    "src/generated/[!\u0000-\U0010ffff].ts",
    "src/generated/[!\u0000-@B-\U0010ffff].ts",
    "src/[!\u0000-\u001f\u007f].ts",
    "src/foo:bar.ts",
    "src/~backup.ts",
    "a" * TODO_WRITE_SCOPE_MAX_CHARS,
]

REJECTED_SCOPES = [
    "",
    "   ",
    "a" * (TODO_WRITE_SCOPE_MAX_CHARS + 1),
    "/etc/passwd",
    "~/secret",
    "./~",
    "./~/secret",
    ".//~user/file.ts",
    "././~secret",
    "C:/Windows/System32",
    "c:/repo/file.ts",
    "D:secret.txt",
    "z:foo/bar",
    "./C:/Windows/System32",
    ".//C:/Windows/System32",
    "././c:/repo/file.ts",
    "./D:secret.txt",
    ".//D:secret.txt",
    "./z:foo/bar",
    "./C:",
    "src\\file.ts",
    "..\\..\\etc\\passwd",
    "src\\..\\..\\secret.txt",
    "..",
    "../secret.txt",
    "src/../secret.txt",
    "src/..",
    "src/[!\u0000-\u001f]/../secret.ts",
    ".",
    "./.",
    "././.",
    "src/foo bar.ts",
    "src/foo\tbar.ts",
    "src/foo\nbar.ts",
    "src/[a b].ts",
    "src/[a\tb].ts",
    "src/[a\nb].ts",
    "src/foo<bar>.ts",
    "src/[a<b].ts",
    "src/foo\x00bar.ts",
    "src/foo\x07bar.ts",
    "src/foo\x1bbar.ts",
    "src/foo\x1fbar.ts",
    "src/foo\x7fbar.ts",
    "\x1csrc/main.ts",
    "src/[\x00bar.ts",
    "src/[]\x00.ts",
    "src/[!]\x00.ts",
    "src/[!\u0000-\u001f]/\x00.ts",
    "\x00",
]


@pytest.mark.parametrize("raw", VALID_SCOPES)
def test_python_write_scope_accepts_valid_repository_relative_scopes(raw: str) -> None:
    assert _normalize_single_write_scope(raw) == raw.strip()


@pytest.mark.parametrize("raw", REJECTED_SCOPES)
def test_python_write_scope_rejects_boundary_escapes_and_control_chars(raw: str) -> None:
    assert _normalize_single_write_scope(raw) is None


def test_python_and_typescript_write_scope_codecs_match_on_full_corpus() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node executable not available")
    corpus = [*VALID_SCOPES, *REJECTED_SCOPES]
    script = (
        "const { canonicalWriteScope, normalizeWriteScopes } = await import(process.argv[1]);\n"
        "const corpus = JSON.parse(process.argv[2]);\n"
        "const canonical = corpus.map((item) => canonicalWriteScope(item));\n"
        "const perItem = canonical.map((item) => item !== null);\n"
        "const idempotent = canonical.every((item) => item === null || canonicalWriteScope(item) === item);\n"
        "const normalized = normalizeWriteScopes(corpus);\n"
        "process.stdout.write(JSON.stringify({ perItem, idempotent, normalized }));\n"
    )
    proc = subprocess.run(
        [node, "--input-type=module", "-e", script, TS_CODEC.as_uri(), json.dumps(corpus)],
        check=True,
        capture_output=True,
        text=True,
    )
    ts_result = json.loads(proc.stdout)
    py_per_item = [_normalize_single_write_scope(item) is not None for item in corpus]
    py_normalized = normalize_required_write_scopes(corpus)

    assert ts_result["idempotent"] is True
    assert py_per_item == ts_result["perItem"]
    assert py_normalized == ts_result["normalized"]
