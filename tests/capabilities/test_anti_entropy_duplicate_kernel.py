from __future__ import annotations

import json
import textwrap
from dataclasses import replace

from loopx.capabilities.anti_entropy.duplicate_kernel import (
    DEFAULT_SIMILARITY_THRESHOLD, DUPLICATE_KERNEL_RULE_ID, detect_duplicate_kernels,
    evaluate_duplicate_kernels_shadow, extract_added_helper_fingerprints,
)
from loopx.capabilities.anti_entropy.loopx_duplicate_kernel_config import (
    LOOPX_CANONICAL_KERNELS,
)


def _new_file_diff(path: str, body: str) -> str:
    lines = textwrap.dedent(body).splitlines()
    added = "\n".join(f"+{line}" for line in lines)
    return f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n{added}\n"


def _modified_file_diff(path: str, header: str, lines: list[str]) -> str:
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n{header}\n" + "\n".join(lines) + "\n"


_REPARSE_HELPER = """\
def _is_reparse_point(path: Path) -> bool:
    info = path.lstat()
    if getattr(info, "st_file_attributes", 0) & 0x400:
        return True
    if path.is_symlink():
        return False
    if not path.exists():
        return True
    return False
"""

_REPARSE_HELPER_RENAMED = """\
def _looks_like_reparse(target: Path) -> bool:
    entry = target.lstat()
    if getattr(entry, "st_file_attributes", 0) & 0x400:
        return True
    if target.is_symlink():
        return False
    if not target.exists():
        return True
    return False
"""

_TINY_REPARSE_HELPER = """\
def _tiny(path):
    info = path.lstat()
    return bool(getattr(info, "st_file_attributes", 0) & 0x400)
"""

_UNRELATED_HELPER = """\
def summarize_orders(orders: list[int]) -> int:
    if not orders:
        return 0
    total = 0
    for order in orders:
        if order < 0:
            continue
        total += order
    return total
"""

_BOUNDED_POSIX_HELPER = """\
def _open_bounded(path: Path) -> bytes:
    entry = os.lstat(path)
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > LIMIT:
        raise ValueError("invalid")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    if entry.st_dev != info.st_dev:
        raise ValueError("changed")
    with os.fdopen(fd, "rb") as handle:
        return handle.read(LIMIT + 1)
"""

_ATOMIC_JSON_HELPER = """\
def _save_json_atomic(destination: Path, payload: dict[str, object]) -> None:
    fd, temporary = tempfile.mkstemp(dir=destination.parent)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(payload, handle)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, destination)
    Path(temporary).unlink(missing_ok=True)
"""

def test_canonical_kernel_match_is_shadow_advisory() -> None:
    diff = _new_file_diff("loopx/control_plane/turn_driver/epoch_prefetch_io.py", _REPARSE_HELPER)
    findings = detect_duplicate_kernels(diff, canonical_kernels=LOOPX_CANONICAL_KERNELS)
    canonical = [f for f in findings if f.kind == "canonical_kernel"]
    assert len(canonical) == 1
    finding = canonical[0]
    assert (finding.rule_id, finding.severity, finding.shadow, finding.blocking) == (DUPLICATE_KERNEL_RULE_ID, "advisory", True, False)
    assert (finding.path, finding.symbol, finding.line) == ("loopx/control_plane/turn_driver/epoch_prefetch_io.py", "_is_reparse_point", 1)
    assert (finding.similarity, finding.canonical_kernel) == (1.0, "windows-reparse-0x400")
    assert finding.canonical_owner == "loopx/control_plane/runtime/private_permissions.py"
    report = evaluate_duplicate_kernels_shadow(diff, canonical_kernels=LOOPX_CANONICAL_KERNELS)
    assert (report["rule_id"], report["shadow"], report["blocking"]) == (DUPLICATE_KERNEL_RULE_ID, True, False)
    assert report["finding_count"] == len(findings)
    assert "/Users/" not in json.dumps(report, ensure_ascii=False)
    assert report["findings"][0]["path"].startswith("loopx/")

def test_other_canonical_kernels_are_matched() -> None:
    diff = _new_file_diff("loopx/mod_a.py", _BOUNDED_POSIX_HELPER) + _new_file_diff("loopx/mod_b.py", _ATOMIC_JSON_HELPER)
    matched = {(f.path, f.canonical_kernel) for f in detect_duplicate_kernels(diff, canonical_kernels=LOOPX_CANONICAL_KERNELS) if f.kind == "canonical_kernel"}
    assert ("loopx/mod_a.py", "bounded-regular-read") in matched
    assert ("loopx/mod_a.py", "posix-open-flags") in matched
    assert ("loopx/mod_a.py", "private-regular-file") in matched
    assert ("loopx/mod_b.py", "atomic-json-write") in matched

def test_small_functions_and_docs_config_are_exempt() -> None:
    diff = (
        _new_file_diff("loopx/control_plane/tiny.py", _TINY_REPARSE_HELPER)
        + _new_file_diff("docs/notes.md", f"```python\n{_REPARSE_HELPER}```\n")
        + _new_file_diff("config/settings.json", '{"kernel": "getattr(info, \'st_file_attributes\', 0) & 0x400"}')
    )
    assert extract_added_helper_fingerprints(diff) == ()
    assert detect_duplicate_kernels(diff) == ()

def test_unrelated_helpers_do_not_false_positive() -> None:
    peers = extract_added_helper_fingerprints(_new_file_diff("loopx/turn.py", _REPARSE_HELPER))
    diff = _new_file_diff("loopx/reports.py", _UNRELATED_HELPER)
    assert len(peers) == 1
    assert detect_duplicate_kernels(diff) == ()
    assert detect_duplicate_kernels(diff, peer_fingerprints=peers) == ()

def test_cross_pr_renamed_clone_is_detected() -> None:
    first = _new_file_diff("loopx/control_plane/turn_driver/epoch_prefetch_io.py", _REPARSE_HELPER)
    second = _new_file_diff("loopx/control_plane/heartbeat/quiet_turn_store.py", _REPARSE_HELPER_RENAMED)
    clones = [
        f for f in detect_duplicate_kernels(second, peer_fingerprints=extract_added_helper_fingerprints(first))
        if f.kind == "cross_pr_clone"
    ]
    assert len(clones) == 1
    clone = clones[0]
    assert (clone.rule_id, clone.shadow, clone.blocking) == (DUPLICATE_KERNEL_RULE_ID, True, False)
    assert (clone.path, clone.symbol) == ("loopx/control_plane/heartbeat/quiet_turn_store.py", "_looks_like_reparse")
    assert (clone.peer_path, clone.peer_symbol) == (
        "loopx/control_plane/turn_driver/epoch_prefetch_io.py", "_is_reparse_point",
    )
    assert clone.similarity >= DEFAULT_SIMILARITY_THRESHOLD
    assert "Jaccard" in clone.evidence and clone.canonical_kernel is None
    same_location = _new_file_diff("loopx/control_plane/turn_driver/epoch_prefetch_io.py", _REPARSE_HELPER_RENAMED)
    assert any(f.kind == "cross_pr_clone" for f in detect_duplicate_kernels(same_location, peer_fingerprints=extract_added_helper_fingerprints(first)))

def test_canonical_owner_is_not_flagged_as_clone() -> None:
    findings = detect_duplicate_kernels(
        _new_file_diff("loopx/control_plane/runtime/private_permissions.py", _REPARSE_HELPER),
        canonical_kernels=LOOPX_CANONICAL_KERNELS,
    )
    assert not [f for f in findings if f.kind == "canonical_kernel" and f.canonical_kernel == "windows-reparse-0x400"]

def test_paths_cannot_escape_repository_or_leak_absolute_paths() -> None:
    assert extract_added_helper_fingerprints(_new_file_diff("../../private/leak.py", _REPARSE_HELPER)) == ()
    assert extract_added_helper_fingerprints(_new_file_diff("file:///Users/private/leak.py", _REPARSE_HELPER)) == ()
    peers = extract_added_helper_fingerprints(_new_file_diff("loopx/a.py", _REPARSE_HELPER))
    leaked = replace(peers[0], path="/Users/private/leak.py")
    found = detect_duplicate_kernels(_new_file_diff("loopx/b.py", _REPARSE_HELPER_RENAMED), peer_fingerprints=(leaked,))
    payload = json.dumps([f.to_dict() for f in found])
    assert "/Users/" not in payload and "private/leak" not in payload


def test_engine_requires_injected_canonical_kernels() -> None:
    diff = _new_file_diff("loopx/mod.py", _REPARSE_HELPER)
    assert detect_duplicate_kernels(diff) == ()
    custom = (("custom-kernel", "project/owner.py", (("lstat", "st_file_attributes", "0x400"),)),)
    findings = detect_duplicate_kernels(diff, canonical_kernels=custom)
    assert [(f.kind, f.canonical_kernel, f.canonical_owner) for f in findings] == [
        ("canonical_kernel", "custom-kernel", "project/owner.py")
    ]
    report = evaluate_duplicate_kernels_shadow(diff, canonical_kernels=custom)
    assert report["finding_count"] == 1 and report["blocking"] is False


_REPARSE_ADDED = [f"+{line}" for line in _REPARSE_HELPER.splitlines()]
_WRAPPED_REPARSE_HELPER = _REPARSE_HELPER.replace("def _is_reparse_point(path: Path) -> bool:\n", "def _is_reparse_point(\n    path: Path,\n) -> bool:\n")
_TRIPLE_STRING_HELPER = '''\
def _quote_query(path: Path) -> str:
    query = """
SELECT 1
FROM t
"""
    if path:
        return query.strip()
    return ""
'''

def test_mixed_indentation_block_keeps_added_helper() -> None:
    path = "loopx/control_plane/turn_driver/mixed.py"
    diff = _modified_file_diff(path, "@@ -10,2 +10,11 @@", ["     existing = 1", "-    old_value = 2", "+    new_value = 3", *_REPARSE_ADDED])
    source = "\n".join(["def existing():", *(f"    step = {i}" for i in range(1, 9)), "    existing = 1", "    new_value = 3", *_REPARSE_HELPER.splitlines()]) + "\n"
    assert extract_added_helper_fingerprints(diff) == ()
    assert [(fp.symbol, fp.line) for fp in extract_added_helper_fingerprints(diff, source_files={path: source})] == [("_is_reparse_point", 12)]

def test_blank_context_line_preserves_new_line_numbers() -> None:
    path = "loopx/control_plane/turn_driver/spaced.py"
    diff = _modified_file_diff(path, "@@ -6,2 +6,11 @@", ["     first = 1", " ", *_REPARSE_ADDED])
    source = "\n".join(["def existing():", *(f"    step = {i}" for i in range(1, 5)), "    first = 1", "", *_REPARSE_HELPER.splitlines()]) + "\n"
    assert [(fp.symbol, fp.line) for fp in extract_added_helper_fingerprints(diff, source_files={path: source})] == [("_is_reparse_point", 8)]

def test_deleted_line_starting_with_dashes_does_not_split_file() -> None:
    path = "loopx/control_plane/turn_driver/note.py"
    diff = _modified_file_diff(path, "@@ -3,1 +3,9 @@", ["--- old note", *_REPARSE_ADDED])
    source = "\n".join(["# existing note", "", *_REPARSE_HELPER.splitlines()]) + "\n"
    assert [(fp.symbol, fp.line) for fp in extract_added_helper_fingerprints(diff, source_files={path: source})] == [("_is_reparse_point", 3)]

def test_wrapped_signature_and_nested_method_keep_complete_helpers() -> None:
    diff = _new_file_diff("loopx/control_plane/turn_driver/wrapped.py", _WRAPPED_REPARSE_HELPER)
    assert [(fp.symbol, fp.line) for fp in extract_added_helper_fingerprints(diff)] == [("_is_reparse_point", 1)]
    assert [f.canonical_kernel for f in detect_duplicate_kernels(diff, canonical_kernels=LOOPX_CANONICAL_KERNELS)] == ["windows-reparse-0x400"]
    nested = _new_file_diff("loopx/control_plane/turn_driver/nested.py", "class Store:\n" + textwrap.indent(_WRAPPED_REPARSE_HELPER, "    "))
    assert [(fp.symbol, fp.line) for fp in extract_added_helper_fingerprints(nested)] == [("_is_reparse_point", 2)]

def test_triple_quoted_column_zero_content_keeps_complete_helper() -> None:
    diff = _new_file_diff("loopx/control_plane/turn_driver/query.py", _TRIPLE_STRING_HELPER)
    assert [(fp.symbol, fp.line) for fp in extract_added_helper_fingerprints(diff)] == [("_quote_query", 1)]

def test_def_like_text_inside_string_fixture_is_not_extracted() -> None:
    body = f'HELPER = """\n{_REPARSE_HELPER}"""\nNOTE = """\ndef helper():\n    pass\n"""\n'
    diff = _new_file_diff("loopx/fixtures.py", body)
    assert extract_added_helper_fingerprints(diff) == ()
    assert detect_duplicate_kernels(diff) == ()

def test_modified_hunk_after_docstring_close_extracts_helper_from_source() -> None:
    path = "loopx/control_plane/turn_driver/checkpoint.py"
    diff = _modified_file_diff(path, "@@ -2,3 +2,12 @@", ['     """', "     doc", '     """', *_REPARSE_ADDED])
    source = "\n".join(["def existing():", '    """', "    doc", '    """', *_REPARSE_HELPER.splitlines()]) + "\n"
    assert extract_added_helper_fingerprints(diff) == ()
    assert [(fp.symbol, fp.line) for fp in extract_added_helper_fingerprints(diff, source_files={path: source})] == [("_is_reparse_point", 5)]
    assert [f.canonical_kernel for f in detect_duplicate_kernels(diff, source_files={path: source}, canonical_kernels=LOOPX_CANONICAL_KERNELS)] == ["windows-reparse-0x400"]

def test_modified_file_string_fixture_does_not_yield_fake_helper() -> None:
    path = "loopx/control_plane/turn_driver/fixture.py"
    diff = _modified_file_diff(path, "@@ -5,0 +6,9 @@", [f"+{line}" for line in _REPARSE_HELPER.splitlines()])
    source = "\n".join(['FIXTURE = """', *(f"line {i}" for i in range(1, 5)), *_REPARSE_HELPER.splitlines(), '"""']) + "\n"
    assert extract_added_helper_fingerprints(diff) == ()
    assert extract_added_helper_fingerprints(diff, source_files={path: source}) == ()
    assert detect_duplicate_kernels(diff, source_files={path: source}, canonical_kernels=LOOPX_CANONICAL_KERNELS) == ()
