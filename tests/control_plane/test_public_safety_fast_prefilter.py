"""Exact-parity tests for public_safe_text fast prefilters."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

from loopx.control_plane.runtime.public_safety import public_safe_compact_text
from loopx.public_safe_text import (
    PUBLIC_SAFE_LOCAL_PATH_PATTERNS,
    SECRET_LIKE_SURFACE_PATTERN,
    find_public_safe_local_path,
    has_secret_like_surface,
    mask_http_url_paths,
)
from tests.control_plane.test_public_safe_text_owner_parity import (
    CORPUS_GROUPS,
    _samples,
)


def _assert_secret_like_surface_parity(samples: list[tuple[str, str]]) -> None:
    for sample_id, sample in samples:
        expected = SECRET_LIKE_SURFACE_PATTERN.search(sample) is not None
        actual = has_secret_like_surface(sample)
        assert actual is expected, f"secret mismatch on {sample_id}: {sample!r}"


def _local_path_without_prefilter(value: str) -> re.Pattern[str] | None:
    if not value:
        return None
    masked = mask_http_url_paths(value)
    for pattern in PUBLIC_SAFE_LOCAL_PATH_PATTERNS:
        if pattern.search(masked):
            return pattern
    return None


def _assert_local_path_parity(samples: list[tuple[str, str]]) -> None:
    for sample_id, sample in samples:
        expected = _local_path_without_prefilter(sample)
        actual = find_public_safe_local_path(sample)
        assert actual is expected, f"local-path mismatch on {sample_id}: {sample!r}"


def test_has_secret_like_surface_matches_regex_across_shared_corpus_and_unicode_folding() -> None:
    samples = [
        (f"{group}:{sample_id}", text)
        for group in CORPUS_GROUPS
        for sample_id, text in _samples(group)
    ]
    assert {group: len(_samples(group)) for group in CORPUS_GROUPS} == {
        "public_safe": 10,
        "private_looking": 41,
        "internal_state_prose": 10,
    }
    edge_cases = [
        "",
        "ok",
        "ak=1",
        "sk:x",
        '"ak" = 1',
        "'sk' : secretval",
        "AK-1234567890",
        "sk_1234567890",
        "advancement_task",
        "task_class",
        "Bearer 1234567890abcdef",
        "https://user:pass@example.com/path",
        "---BEGIN PRIVATE KEY---",
        "".join(("-----BEGIN ", "RSA PRIVATE KEY-----\nabc\n-----END ", "RSA PRIVATE KEY-----")),
        "".join(("ghp", "_1234567890123456")),
        "".join(("github_pat", "_12345678901234567890")),
        "".join(("AKIA", "IOSFODNN7EXAMPLE")),
        "".join(("ASIA", "1234567890123456")),
        "".join(("AIza", "SyA12345678901234567890")),
        "".join(("sk_live", "_abcdefghijkl")),
        "".join(("rk_test", "_abcdefghijkl")),
        "".join(("sk-proj", "-12345678901234567890")),
        "".join(("sk-ant", "-12345678901234567890")),
        "".join(("npm", "_12345678901234567890")),
        "".join(("pypi", "-12345678901234567890")),
        "".join(("eyJ", "hbGciOiJI.eyJzdWIiOiIx.SflKxwRJSMeK")),
        "".join(("xoxb", "-1234567890")),
        "".join(("token", "=123456789012")),
        "".join(("password", ": 123456789012")),
        "api_key=abc",
        # Non-ASCII Unicode characters that fold to ASCII under re.IGNORECASE:
        "\u017fk=1",
        "a\u212a=1",
        "ap\u0130_key=1",
        "ap\u0131_key=1",
        "\u017fecret=123456789012",
    ]
    _assert_secret_like_surface_parity(
        [*samples, *[(f"edge:{index}", sample) for index, sample in enumerate(edge_cases)]]
    )


def test_local_path_fast_prefilter_matches_full_patterns_across_shared_corpus() -> None:
    corpus_path = (
        Path(__file__).resolve().parents[1] / "fixtures" / "public_safe_text_corpus.json"
    )
    corpus = json.loads(corpus_path.read_text(encoding="utf-8"))
    samples = [
        (f"{group}:{sample_id}", text)
        for group in CORPUS_GROUPS
        for sample_id, text in _samples(group)
    ]
    samples.extend(
        (f"local_path_shape:{row['id']}", str(row["value"]))
        for row in corpus["local_path_shapes"]
    )
    _assert_local_path_parity(samples)


def test_shared_corpus_assertions_execute_the_first_sample(monkeypatch) -> None:
    first_id, first_text = _samples("public_safe")[0]
    original = has_secret_like_surface

    def corrupt_first_sample(value: str) -> bool:
        result = original(value)
        return not result if value == first_text else result

    monkeypatch.setattr(sys.modules[__name__], "has_secret_like_surface", corrupt_first_sample)
    with pytest.raises(AssertionError, match=first_id):
        _assert_secret_like_surface_parity(_samples("public_safe"))


def test_public_safe_compact_text_preserves_custom_pattern_overrides_and_fast_paths() -> None:
    assert mask_http_url_paths("plain token without scheme") == "plain token without scheme"
    assert find_public_safe_local_path("plain token without slash") is None
    assert find_public_safe_local_path("/Users/example/file.txt") is not None
    assert find_public_safe_local_path("https://example.com/Users/doc") is None

    custom_local = re.compile(r"CUSTOM_PATH")
    custom_secret = re.compile(r"CUSTOM_SECRET")
    assert public_safe_compact_text("contains CUSTOM_PATH", local_path_surface_pattern=custom_local) is None
    assert public_safe_compact_text("contains CUSTOM_SECRET", secret_like_surface_pattern=custom_secret) is None
    assert public_safe_compact_text("ordinary public status") == "ordinary public status"
