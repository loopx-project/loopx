"""Fast continuity JSON cross-reference extraction for context-delivery retention."""
from __future__ import annotations

from collections.abc import Callable, Mapping
import os
from pathlib import Path
import re
import shlex

from .context_delivery_retention_scan import (
    _cwd_prefixes,
    _expand_user_safe,
    _is_bare_sha256,
    _matching_ephemeral_prefix,
    _resolved_variants,
    _root_prefixes,
)

SESSION_EPHEMERAL_PREFIXES: tuple[str, ...] = ("context-", "prepared-", "readiness-")
AUXILIARY_TOP_LEVEL_PREFIXES: tuple[str, ...] = ("manager-context-",)
_SESSION_HEX64_TOKEN_RE = re.compile(r"(?:^|[:=])([0-9a-fA-F]{64})$")


def _default_session_child_prefix(name: str) -> str | None:
    for prefix in SESSION_EPHEMERAL_PREFIXES:
        if name.startswith(prefix) and len(name) > len(prefix):
            return prefix
    return None


def _cwd_symlink_names(cwd_prefixes: tuple[str, str] | None) -> frozenset[str] | None:
    if cwd_prefixes is None:
        return None
    cwd_dir = cwd_prefixes[1].rstrip(os.sep) or os.sep
    try:
        with os.scandir(cwd_dir) as iterator:
            return frozenset(entry.name for entry in iterator if entry.is_symlink())
    except OSError:
        return None


def _split_first_two_parts(rest: str) -> tuple[str, str]:
    if os.altsep is not None:
        rest = rest.replace(os.altsep, os.sep)
    parts = rest.split(os.sep, 2)
    first = parts[0] if parts else ""
    second = parts[1] if len(parts) >= 2 else ""
    return first, second


def extract_continuity_cross_refs(
    value: object,
    *,
    abs_root: Path,
    resolved_root: Path,
    own_session: Path | None,
    token_cache: dict[str, tuple[tuple[str, ...], tuple[tuple[str, str], ...]]] | None = None,
    session_child_prefix_matcher: Callable[[str], str | None] = _default_session_child_prefix,
    auxiliary_top_level_prefixes: tuple[str, ...] = AUXILIARY_TOP_LEVEL_PREFIXES,
    hex64_token_re: re.Pattern[str] = _SESSION_HEX64_TOKEN_RE,
) -> tuple[set[str], set[str], dict[str, set[str]]]:
    """Extract top-level/manager names, global digests, and cross-session child names from continuity JSON."""
    top_names: set[str] = set()
    digests: set[str] = set()
    by_session: dict[str, set[str]] = {}
    own_bases = _resolved_variants(own_session) if own_session is not None else ()
    own_name = own_session.name if own_session is not None else ""
    own_prefixes = tuple(
        dict.fromkeys(str(base).rstrip(os.sep) + os.sep for base in own_bases)
    )
    root_prefixes = _root_prefixes(abs_root, resolved_root)
    cwd_prefixes = _cwd_prefixes()
    cwd_symlinks = _cwd_symlink_names(cwd_prefixes)
    all_prefixes = root_prefixes + own_prefixes
    cwd_under_any = (
        cwd_prefixes is not None
        and any(cp.startswith(pfx) for cp in cwd_prefixes for pfx in all_prefixes)
    )
    active_cache = token_cache if token_cache is not None else {}

    def _match_path_text(
        path_text: str,
        hit_top: list[str],
        hit_sess: list[tuple[str, str]],
    ) -> None:
        if own_name:
            for pfx in own_prefixes:
                if path_text.startswith(pfx):
                    first, _ = _split_first_two_parts(path_text[len(pfx) :])
                    if first and session_child_prefix_matcher(first) is not None:
                        hit_sess.append((own_name, first))
        for pfx in root_prefixes:
            if path_text.startswith(pfx):
                head, second = _split_first_two_parts(path_text[len(pfx) :])
                if not head:
                    continue
                if _matching_ephemeral_prefix(head) is not None or any(
                    head.startswith(p) for p in auxiliary_top_level_prefixes
                ):
                    hit_top.append(head)
                elif (
                    second
                    and _is_bare_sha256(head)
                    and session_child_prefix_matcher(second) is not None
                ):
                    hit_sess.append((head, second))

    def _resolve_token_refs(
        tok: str,
    ) -> tuple[tuple[str, ...], tuple[tuple[str, str], ...]]:
        cache_key = f"{own_name}\x00{tok}" if own_name else tok
        if cache_key in active_cache:
            return active_cache[cache_key]
        if not tok or "\x00" in tok:
            res: tuple[tuple[str, ...], tuple[tuple[str, str], ...]] = ((), ())
            active_cache[cache_key] = res
            return res
        no_altsep = os.altsep is None or os.altsep not in tok
        is_plain_word = (
            tok[0] != "~"
            and not os.path.isabs(tok)
            and no_altsep
            and os.sep not in tok
            and tok not in {".", ".."}
        )
        if is_plain_word and not cwd_under_any and (
            cwd_symlinks is not None and tok not in cwd_symlinks
        ):
            res = ((), ())
            active_cache[cache_key] = res
            return res
        hit_top: list[str] = []
        hit_sess: list[tuple[str, str]] = []
        if (
            tok[0] != "~"
            and os.path.isabs(tok)
            and no_altsep
            and "//" not in tok
            and "/./" not in tok
            and "/../" not in tok
            and not tok.endswith("/.")
            and not tok.endswith("/..")
        ):
            base_text = tok.rstrip(os.sep) or os.sep
            _match_path_text(base_text, hit_top, hit_sess)
            try:
                real_text = os.path.realpath(base_text)
            except (OSError, RuntimeError, ValueError):
                real_text = base_text
            if real_text != base_text:
                _match_path_text(real_text, hit_top, hit_sess)
        elif is_plain_word and cwd_prefixes is not None:
            base_text = cwd_prefixes[0] + tok
            _match_path_text(base_text, hit_top, hit_sess)
            real_candidate = cwd_prefixes[1] + tok
            if cwd_symlinks is None or tok in cwd_symlinks:
                try:
                    real_text = os.path.realpath(real_candidate)
                except (OSError, RuntimeError, ValueError):
                    real_text = real_candidate
                if real_text != base_text:
                    _match_path_text(real_text, hit_top, hit_sess)
            elif real_candidate != base_text:
                _match_path_text(real_candidate, hit_top, hit_sess)
        else:
            expanded = _expand_user_safe(tok)
            if expanded is not None:
                candidates = [expanded]
                try:
                    candidates.append(expanded.resolve(strict=False))
                except (OSError, RuntimeError, ValueError):
                    pass
                for cand in candidates:
                    if own_session is not None:
                        for base in own_bases:
                            try:
                                rel_own = cand.relative_to(base)
                            except ValueError:
                                continue
                            if (
                                rel_own.parts
                                and session_child_prefix_matcher(rel_own.parts[0]) is not None
                            ):
                                hit_sess.append((own_name, rel_own.parts[0]))
                    for root_base in (resolved_root, abs_root):
                        try:
                            rel_root = cand.relative_to(root_base)
                        except ValueError:
                            continue
                        if not rel_root.parts:
                            continue
                        head = rel_root.parts[0]
                        if _matching_ephemeral_prefix(head) is not None or any(
                            head.startswith(p) for p in auxiliary_top_level_prefixes
                        ):
                            hit_top.append(head)
                        elif (
                            len(rel_root.parts) >= 2
                            and _is_bare_sha256(head)
                            and session_child_prefix_matcher(rel_root.parts[1]) is not None
                        ):
                            hit_sess.append((head, rel_root.parts[1]))
        res = (tuple(dict.fromkeys(hit_top)), tuple(dict.fromkeys(hit_sess)))
        active_cache[cache_key] = res
        return res

    stack: list[object] = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, Mapping):
            stack.extend(current.values())
        elif isinstance(current, (list, tuple)):
            stack.extend(current)
        elif isinstance(current, str):
            text = current.strip()
            if not text:
                continue
            if (m_direct := hex64_token_re.search(text)) is not None:
                digests.add(m_direct.group(1).lower())
                continue
            plain_no_path_text = (
                not cwd_under_any
                and cwd_symlinks == frozenset()
                and "/" not in text
                and "\\" not in text
                and "~" not in text
            )
            if plain_no_path_text and len(text) < 64:
                continue
            tokens = [text]
            if any(sep in text for sep in (" ", "\t", "\n")):
                try:
                    tokens = shlex.split(text)
                except ValueError:
                    tokens = text.split()
            for tok in tokens:
                if (m_tok := hex64_token_re.search(tok)) is not None:
                    digests.add(m_tok.group(1).lower())
                    continue
                if plain_no_path_text:
                    continue
                hit_top, hit_sess = _resolve_token_refs(tok)
                if hit_top:
                    top_names.update(hit_top)
                for s_name, child_name in hit_sess:
                    by_session.setdefault(s_name, set()).add(child_name)
    return top_names, digests, by_session
