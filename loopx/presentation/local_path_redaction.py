"""Display-only path redaction shared by Core inbox receipts and Workspace Chat."""

from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
import re
from collections.abc import Callable, Iterable
from urllib.parse import unquote


# Display redaction only hides paths that carry a descendant segment, so inline
# code examples such as ``C:\`` or ``/Users/`` stay readable while the public-safe
# validator keeps using ``public_safe_text.LOCAL_PATH_SURFACE_PATTERN``.
_CHAT_LOCAL_PATH_SURFACE_PATTERN = re.compile(
    r"(?<![:/A-Za-z0-9])(?:"
    r"/(?:Users|home|Volumes|private|tmp|var|etc|opt|srv|mnt|root|data|workspace|workspaces)/"
    r"[^\s`'\"<>]+|"
    r"[A-Za-z]:[\\/][^\s`'\"<>]+|"
    r"\\\\[A-Za-z0-9_.-]+\\[^\s`'\"<>]+"
    r")",
    re.IGNORECASE,
)


def _protected_path_replacements(
    protected_paths: Iterable[Path | str],
) -> list[tuple[str, str]]:
    replacements = []
    for index, value in enumerate(protected_paths):
        raw = str(value).rstrip("/\\")
        if raw:
            label = "[project]" if index == 0 else "[local-path]"
            # Status redacts serialized JSON as well as ordinary response text.
            for spelling in {raw, json.dumps(raw, ensure_ascii=False)[1:-1]}:
                replacements.append((spelling, label))
    return sorted(replacements, key=lambda item: len(item[0]), reverse=True)


def _root_character_atoms(
    char: str, *, is_windows: bool
) -> tuple[tuple[tuple[str, bool], ...], str]:
    if char in "/\\":
        options = (("/", False), ("\\", False), ("%2F", True), ("%5C", True))
        pattern = r"(?:[/\\]|%2[fF]|%5[cC])"
        return options, pattern

    if is_windows and char.lower() != char.upper():
        variants = {char, char.lower(), char.upper()}
        encoded_variants = {
            "".join(f"%{byte:02X}" for byte in variant.encode("utf-8"))
            for variant in variants
            if variant
        }
        options = tuple((variant, True) for variant in variants) + tuple(
            (variant, True) for variant in encoded_variants
        )
        # IGNORECASE already covers the one-character case variants. Keeping
        # both as alternatives multiplies backtracking at each near-miss letter.
        # Multi-character Unicode mappings still need their explicit spelling;
        # encoded UTF-8 variants remain distinct byte sequences.
        literal_variants = {char} | {variant for variant in variants if len(variant) > 1}
        pattern = (
            "(?i:"
            + "|".join(
                re.escape(variant) for variant in sorted(literal_variants | encoded_variants)
            )
            + ")"
        )
        return options, pattern

    encoded = "".join(
        f"%{byte:02X}" for byte in char.encode("utf-8", errors="surrogateescape")
    )
    options = ((char, False), (encoded, True))
    pattern = f"(?:{re.escape(char)}|(?i:{encoded}))"
    return options, pattern


@lru_cache(maxsize=64)
def _compile_local_path_pattern(
    replacements: tuple[tuple[str, str], ...],
) -> re.Pattern[str]:
    if not replacements:
        return _CHAT_LOCAL_PATH_SURFACE_PATTERN
    separator = r"(?:[/\\]|%2[fF]|%5[cC])"

    def component_pattern(component: str, *, is_windows: bool) -> str:
        if not component:
            return ""
        return "".join(
            _root_character_atoms(char, is_windows=is_windows)[1] for char in component
        )

    roots = "|".join(
        separator.join(
            component_pattern(part, is_windows=bool(re.match(r"^[A-Za-z]:[/\\]", raw)))
            for part in re.split(r"[/\\]", raw)
        )
        for raw, _ in replacements
    )
    return re.compile(
        r"(?<![:/A-Za-z0-9_.\\])(?:"
        + roots
        + r")"
        + r"(?=$|"
        + separator
        + r"|[\s`'\"<>.,;:!?)}\]])"
        + r"(?:"
        + separator
        + r"[^\s`'\"<>()\[\]{}，。！？]*)?"
        + r"|(?<![:/A-Za-z0-9_.\\])/(?:[^\s`'\"<>()\[\]{}，。！？]+)"
        + "|(?i:"
        + _CHAT_LOCAL_PATH_SURFACE_PATTERN.pattern
        + ")"
    )


def _local_path_pattern(replacements: list[tuple[str, str]]) -> re.Pattern[str]:
    return _compile_local_path_pattern(tuple(replacements))


def redact_local_paths(
    text: str,
    *,
    protected_paths: Iterable[Path | str] = (),
    project_relative: bool = False,
) -> str:
    """Hide local roots; visible answers may retain a project-relative filename.

    Structured status, proposals and gates keep the default full redaction.
    Additional protected roots always hide their descendants, even when nested
    inside the project. This is text presentation, not filesystem admission.
    """
    return local_path_redactor(protected_paths, project_relative=project_relative)(text)


def local_path_redactor(
    protected_paths: Iterable[Path | str], *, project_relative: bool = False
) -> Callable[[str], str]:
    """Prepare one redactor for strings sharing the same protection scope."""
    replacements = _protected_path_replacements(protected_paths)

    def _normalize_path_parts(
        value: str, *, fold_case: bool = False
    ) -> tuple[str, ...]:
        decoded = unquote(value, errors="surrogateescape").replace("\\", "/")
        if fold_case and re.match(r"^[A-Za-z]:/", decoded):
            decoded = decoded.casefold()
        parts: list[str] = []
        drive_pattern = r"^[a-z]:$" if fold_case else r"^[A-Za-z]:$"
        absolute = decoded.startswith("/") or bool(re.match(r"^[A-Za-z]:/", decoded))
        for part in decoded.split("/"):
            if part in {"", "."}:
                continue
            if part == "..":
                if (
                    parts
                    and parts[-1] != ".."
                    and not (len(parts) == 1 and re.match(drive_pattern, parts[0]))
                ):
                    parts.pop()
                elif not absolute:
                    parts.append(part)
                continue
            parts.append(part)
        return tuple(parts)

    def path_parts(value: str) -> tuple[str, ...]:
        return _normalize_path_parts(value, fold_case=True)

    def display_path_parts(value: str) -> tuple[str, ...]:
        return _normalize_path_parts(value, fold_case=False)

    def has_parent_segment(value: str) -> bool:
        decoded = unquote(value, errors="surrogateescape").replace("\\", "/")
        return ".." in decoded.split("/")

    private_roots = [
        path_parts(raw) for raw, label in replacements if label == "[local-path]"
    ]

    def replace_absolute_path(match: re.Match[str]) -> str:
        matched = match.group(0)
        candidate = matched.rstrip(".,;:!?)]}")
        suffix = matched[len(candidate) :]
        candidate_forms = (
            re.sub(r"(?i)%(?:2f|5c)", "/", candidate).replace("\\", "/"),
            unquote(candidate, errors="surrogateescape").replace("\\", "/"),
        )
        if has_parent_segment(candidate):
            for raw, label in replacements:
                normalized_root = unquote(raw, errors="surrogateescape").replace(
                    "\\", "/"
                )
                if any(
                    value == normalized_root or value.startswith(f"{normalized_root}/")
                    for value in candidate_forms
                ):
                    return f"{label}{suffix}"
        candidate_parts = {path_parts(value) for value in candidate_forms}
        for raw, label in replacements:
            root_parts = path_parts(raw)
            if any(parts[: len(root_parts)] == root_parts for parts in candidate_parts):
                if any(
                    parts[: len(root)] == root
                    for parts in candidate_parts
                    for root in private_roots
                ):
                    return f"[local-path]{suffix}"
                if project_relative and label == "[project]":
                    if has_parent_segment(candidate):
                        return f"[project]{suffix}"
                    relative_parts = display_path_parts(candidate)[len(root_parts) :]
                    if relative_parts and ".." not in relative_parts:
                        return f"./{'/'.join(relative_parts)}{suffix}"
                return f"{label}{suffix}"

        # The broad absolute-path candidate lets a protected root be recognized
        # after harmless dot-segment aliases. Preserve unrelated custom paths;
        # the shared classifier still redacts its canonical machine-local set.
        if _CHAT_LOCAL_PATH_SURFACE_PATTERN.fullmatch(candidate):
            return f"[local-path]{suffix}"
        return matched

    pattern = _local_path_pattern(replacements)
    return lambda text: pattern.sub(replace_absolute_path, str(text or ""))
