"""Shadow duplicate-kernel detector for cross-PR anti-entropy analysis.

Pure shadow signal: never changes default-off anti-entropy Turn injection and
never blocks. Findings carry only repository-relative paths, a similarity
score, and a short evidence summary -- no raw code, logs, or absolute paths.
"""

from __future__ import annotations

import ast
import hashlib
import io
import keyword
import re
import textwrap
import tokenize
from collections.abc import Iterator, Sequence
from dataclasses import asdict, dataclass
from typing import Any

from .oracles import _is_doc_file, decode_git_diff_path, parse_diff_git_header

DUPLICATE_KERNEL_RULE_ID = "DUPLICATE_KERNEL_CANDIDATE"

_PYTHON_EXTENSIONS = (".py", ".pyi")
_MIN_FUNCTION_LINES = 8
_SHINGLE_SIZE = 5
DEFAULT_SIMILARITY_THRESHOLD = 0.35
_IDENTIFIER_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_DEF_LINE_RE = re.compile(r"^\s*(?:async\s+)?def\s+[A-Za-z_][A-Za-z0-9_]*\s*\(")

KernelSpec = tuple[str, str, tuple[tuple[str, ...], ...]]  # id, canonical owner, signatures
CANONICAL_KERNELS: tuple[KernelSpec, ...] = (
    ("private-regular-file", "loopx/control_plane/runtime/private_permissions.py",
     (("S_ISREG", "lstat", "O_NOFOLLOW"), ("S_ISREG", "O_NOFOLLOW", "st_nlink"), ("S_ISREG", "st_uid", "st_mode"))),
    ("windows-reparse-0x400", "loopx/control_plane/runtime/private_permissions.py",
     (("0x400", "st_file_attributes"), ("0x400", "reparse"), ("FILE_ATTRIBUTE_REPARSE_POINT",))),
    ("atomic-json-write", "loopx/file_lock.py",
     (("os", "replace", "fsync"), ("mkstemp", "os", "replace"), ("json", "dump", "os", "replace"))),
    ("bounded-regular-read", "loopx/capabilities/decision_context/profile.py",
     (("S_ISREG", "st_size", "read"), ("S_ISREG", "O_NONBLOCK", "read"), ("fstat", "S_ISREG", "read"))),
    ("posix-open-flags", "loopx/control_plane/runtime/file_paths.py",
     (("getattr", "os", "O_NOFOLLOW"), ("O_RDONLY", "O_NOFOLLOW"), ("os", "open", "O_DIRECTORY"))),
)

@dataclass(frozen=True, slots=True)
class HelperFingerprint:
    """Normalized structural fingerprint of one added Python helper function."""

    path: str
    symbol: str
    line: int
    shingles: frozenset[str]
    tokens: frozenset[str]


@dataclass(frozen=True, slots=True)
class DuplicateKernelFinding:
    """One shadow finding; ``severity`` is advisory and ``blocking`` is false."""

    kind: str  # "canonical_kernel" | "cross_pr_clone"
    path: str
    symbol: str
    line: int
    similarity: float
    evidence: str
    canonical_kernel: str | None = None
    canonical_owner: str | None = None
    peer_path: str | None = None
    peer_symbol: str | None = None
    rule_id: str = DUPLICATE_KERNEL_RULE_ID
    severity: str = "advisory"
    shadow: bool = True
    blocking: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _sanitize_repo_path(raw: str) -> str:
    cleaned = raw.replace("\\", "/").strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if not cleaned or cleaned.startswith("/") or _DRIVE_RE.match(cleaned):
        return ""
    parts = [part for part in cleaned.split("/") if part and part != "."]
    return "" if not parts or ".." in parts else "/".join(parts)


def _helper_sources_from_hunk(
    file_path: str, reconstructed: list[tuple[int, str, bool]]
) -> Iterator[tuple[str, int, str]]:
    for position, (lineno, text, is_added) in enumerate(reconstructed):
        if not is_added or not _DEF_LINE_RE.match(text):
            continue
        indent = len(text) - len(text.lstrip())
        end = position + 1
        while end < len(reconstructed):
            next_text = reconstructed[end][1]
            if next_text.strip() and len(next_text) - len(next_text.lstrip()) <= indent:
                break
            end += 1
        source = textwrap.dedent("\n".join(item[1] for item in reconstructed[position:end]))
        yield file_path, lineno, source


def _iter_added_helper_sources(diff_text: str) -> Iterator[tuple[str, int, str]]:
    """Yield (relative_path, def_line, source) for added Python helper definitions."""
    lines = diff_text.splitlines()
    file_path = ""
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.startswith("diff --git "):
            paths = parse_diff_git_header(line)
            file_path = _sanitize_repo_path(decode_git_diff_path(paths[1], is_source=False)) if paths else ""
            index += 1
            continue
        if line.startswith("--- ") and index + 1 < len(lines) and lines[index + 1].startswith("+++ "):
            file_path = _sanitize_repo_path(decode_git_diff_path(lines[index + 1][4:].strip(), is_source=False))
            index += 2
            continue
        header = _HUNK_HEADER_RE.match(line)
        if not header or not file_path:
            index += 1
            continue
        old_rem = int(header.group(2)) if header.group(2) is not None else 1
        new_rem = int(header.group(4)) if header.group(4) is not None else 1
        new_lineno = int(header.group(3))
        reconstructed: list[tuple[int, str, bool]] = []
        index += 1
        while index < len(lines) and (old_rem > 0 or new_rem > 0):
            hline = lines[index]
            if hline.startswith("\\"):
                index += 1
                continue
            tag = hline[:1]
            if tag == "+":
                reconstructed.append((new_lineno, hline[1:], True))
                new_lineno += 1
                new_rem -= 1
            elif tag == "-":
                old_rem -= 1
            elif tag == " " or hline == "":
                reconstructed.append((new_lineno, hline[1:] if tag == " " else "", False))
                new_lineno += 1
                old_rem -= 1
                new_rem -= 1
            else:
                break
            index += 1
        if not _is_doc_file(file_path) and file_path.lower().endswith(_PYTHON_EXTENSIONS):
            yield from _helper_sources_from_hunk(file_path, reconstructed)


def _bound_local_names(node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    args = node.args
    names = {node.name, *(a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs))}
    names.update(o.arg for o in (args.vararg, args.kwarg) if o)
    for child in ast.walk(node):
        if isinstance(child, ast.Name) and isinstance(child.ctx, (ast.Store, ast.Del)):
            names.add(child.id)
        elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and child is not node:
            names.add(child.name)
        elif isinstance(child, ast.ExceptHandler) and child.name:
            names.add(child.name)
    return names


def _normalize_tokens(segment: str, node: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[str, ...]:
    bound = _bound_local_names(node)
    tokens: list[str] = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(segment).readline):
            if tok.type == tokenize.NAME:
                tokens.append("ID" if tok.string in bound and not keyword.iskeyword(tok.string) else tok.string)
            elif tok.type == tokenize.NUMBER:
                tokens.append(tok.string.lower())
            elif tok.type == tokenize.STRING:
                try:
                    value = ast.literal_eval(tok.string)
                except (ValueError, SyntaxError):
                    value = None
                tokens.append(value if isinstance(value, str) and _IDENTIFIER_RE.fullmatch(value) else "STR")
            elif tok.type == tokenize.OP:
                tokens.append(tok.string)
    except (tokenize.TokenError, IndentationError):
        return ()
    return tuple(tokens)


def _shingles(tokens: tuple[str, ...]) -> frozenset[str]:
    if not tokens:
        return frozenset()
    grams = [tokens] if len(tokens) < _SHINGLE_SIZE else [
        tokens[i : i + _SHINGLE_SIZE] for i in range(len(tokens) - _SHINGLE_SIZE + 1)
    ]
    return frozenset(
        hashlib.blake2b("\x1f".join(gram).encode("utf-8"), digest_size=8).hexdigest() for gram in grams
    )


def extract_added_helper_fingerprints(diff_text: str) -> tuple[HelperFingerprint, ...]:
    """Extract fingerprints of added Python helpers; short functions and docs are exempt."""
    fingerprints: list[HelperFingerprint] = []
    for file_path, line, source in _iter_added_helper_sources(diff_text):
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue
        node = next((child for child in tree.body if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))), None)
        if node is None or node.end_lineno is None:
            continue
        line_count = node.end_lineno - node.lineno + 1
        if line_count < _MIN_FUNCTION_LINES:
            continue
        tokens = _normalize_tokens(source, node)
        if tokens:
            fingerprints.append(HelperFingerprint(
                file_path, node.name, line + node.lineno - 1, _shingles(tokens), frozenset(tokens)
            ))
    return tuple(fingerprints)


def detect_duplicate_kernels(
    diff_text: str,
    *,
    peer_fingerprints: Sequence[HelperFingerprint] = (),
    similarity_threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
) -> tuple[DuplicateKernelFinding, ...]:
    """Return shadow findings for canonical-kernel clones and cross-PR helper clones."""
    findings: list[DuplicateKernelFinding] = []
    for fingerprint in extract_added_helper_fingerprints(diff_text):
        for kernel_id, owner, signatures in CANONICAL_KERNELS:
            if fingerprint.path == owner:
                continue
            signature = next((s for s in signatures if all(t in fingerprint.tokens for t in s)), ())
            if not signature:
                continue
            findings.append(
                DuplicateKernelFinding(
                    kind="canonical_kernel",
                    path=fingerprint.path,
                    symbol=fingerprint.symbol,
                    line=fingerprint.line,
                    similarity=1.0,
                    canonical_kernel=kernel_id,
                    canonical_owner=owner,
                    evidence=(
                        f"added helper re-implements canonical kernel '{kernel_id}' owned by {owner}; "
                        f"matched signature: {'+'.join(signature)}"
                    ),
                )
            )
        for peer in peer_fingerprints:
            peer_path = _sanitize_repo_path(peer.path)
            if not peer_path:
                continue
            union = fingerprint.shingles | peer.shingles
            if not union:
                continue
            shared = len(fingerprint.shingles & peer.shingles)
            raw_similarity = shared / len(union)
            if not (raw_similarity >= similarity_threshold):
                continue
            similarity = round(raw_similarity, 3)
            findings.append(
                DuplicateKernelFinding(
                    kind="cross_pr_clone",
                    path=fingerprint.path,
                    symbol=fingerprint.symbol,
                    line=fingerprint.line,
                    similarity=similarity,
                    peer_path=peer_path,
                    peer_symbol=peer.symbol,
                    evidence=(
                        "added helper matches peer helper with token-shingle Jaccard "
                        f"{similarity} (shared {shared} of {len(union)} shingles)"
                    ),
                )
            )
    findings.sort(key=lambda f: (f.path, f.line, f.symbol, f.kind, f.peer_path or "", f.peer_symbol or ""))
    return tuple(findings)


def evaluate_duplicate_kernels_shadow(
    diff_text: str,
    *,
    peer_fingerprints: Sequence[HelperFingerprint] = (),
    similarity_threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
) -> dict[str, Any]:
    """Return a JSON-serializable, non-blocking shadow report."""
    findings = detect_duplicate_kernels(diff_text, peer_fingerprints=peer_fingerprints, similarity_threshold=similarity_threshold)
    return {
        "schema_version": "loopx_anti_entropy_duplicate_kernel_shadow_v0", "rule_id": DUPLICATE_KERNEL_RULE_ID,
        "shadow": True, "blocking": False, "similarity_threshold": similarity_threshold,
        "finding_count": len(findings), "findings": [finding.to_dict() for finding in findings],
    }
