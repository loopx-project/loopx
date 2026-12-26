"""Bundled tiktoken BPE cache validation and offline Encoding loader."""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path
import threading
from typing import TYPE_CHECKING, NotRequired, TypedDict

from ..work_items.work_item_regular_file_io import read_regular_file_bytes

_MAX_TIKTOKEN_CACHE_BYTES = 16 * 1024 * 1024

if TYPE_CHECKING:
    import tiktoken


class _BundledEncodingParams(TypedDict):
    pat_str: str
    special_tokens: dict[str, int]
    explicit_n_vocab: NotRequired[int]

DEFAULT_TOKENIZER_ENCODING = "o200k_base"
_TIKTOKEN_ENCODING_CACHE_SPECS: dict[str, tuple[str, str]] = {
    "o200k_base": (
        "https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken",
        "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d",
    ),
    "o200k_harmony": (
        "https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken",
        "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d",
    ),
    "cl100k_base": (
        "https://openaipublic.blob.core.windows.net/encodings/cl100k_base.tiktoken",
        "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7",
    ),
    "p50k_base": (
        "https://openaipublic.blob.core.windows.net/encodings/p50k_base.tiktoken",
        "94b5ca7dff4d00767bc256fdd1b27e5b17361d7b8a5f968547f9f23eb70d2069",
    ),
    "p50k_edit": (
        "https://openaipublic.blob.core.windows.net/encodings/p50k_base.tiktoken",
        "94b5ca7dff4d00767bc256fdd1b27e5b17361d7b8a5f968547f9f23eb70d2069",
    ),
    "r50k_base": (
        "https://openaipublic.blob.core.windows.net/encodings/r50k_base.tiktoken",
        "306cd27f03c1a714eca7108e03d66b7dc042abe8c258b44c199a7ed9838dd930",
    ),
}

_BUNDLED_ENCODING_LOCK = threading.Lock()
_BUNDLED_ENCODING_CACHE: dict[tuple[str, str, str], tiktoken.Encoding] = {}


def tiktoken_cache_filename(encoding_name: str) -> str:
    """Return tiktoken's deterministic SHA-1 cache filename for `encoding_name`."""
    spec = _TIKTOKEN_ENCODING_CACHE_SPECS.get(encoding_name)
    if spec is None:
        raise ValueError(f"Unsupported tiktoken encoding: {encoding_name}")
    return hashlib.sha1(spec[0].encode("utf-8")).hexdigest()


def read_verified_tiktoken_cache(cache_dir: Path, *, encoding_name: str = DEFAULT_TOKENIZER_ENCODING) -> bytes | None:
    """Return only the exact BPE bytes checked against the encoding pin."""
    spec = _TIKTOKEN_ENCODING_CACHE_SPECS.get(encoding_name)
    if spec is None:
        return None
    target = cache_dir / tiktoken_cache_filename(encoding_name)
    try:
        data = read_regular_file_bytes(
            target,
            max_bytes=_MAX_TIKTOKEN_CACHE_BYTES,
            label="tiktoken cache file",
            allow_hard_links=True,
        )
    except OSError:
        return None
    return data if hashlib.sha256(data).hexdigest() == spec[1] else None


def is_valid_tiktoken_cache_dir(cache_dir: Path, *, encoding_name: str = DEFAULT_TOKENIZER_ENCODING) -> bool:
    return read_verified_tiktoken_cache(cache_dir, encoding_name=encoding_name) is not None


def _bundled_encoding_params(encoding_name: str) -> _BundledEncodingParams | None:
    """Return constructor regex/special-token metadata matching `tiktoken_ext.openai_public`."""
    r50k_pat = (
        r"""'(?:[sdmt]|ll|ve|re)| ?\p{L}++| ?\p{N}++| ?[^\s\p{L}\p{N}]++|\s++$|\s+(?!\S)|\s"""
    )
    o200k_pat = "|".join(
        [
            r"""[^\r\n\p{L}\p{N}]?[\p{Lu}\p{Lt}\p{Lm}\p{Lo}\p{M}]*[\p{Ll}\p{Lm}\p{Lo}\p{M}]+(?i:'s|'t|'re|'ve|'m|'ll|'d)?""",
            r"""[^\r\n\p{L}\p{N}]?[\p{Lu}\p{Lt}\p{Lm}\p{Lo}\p{M}]+[\p{Ll}\p{Lm}\p{Lo}\p{M}]*(?i:'s|'t|'re|'ve|'m|'ll|'d)?""",
            r"""\p{N}{1,3}""",
            r""" ?[^\s\p{L}\p{N}]+[\r\n/]*""",
            r"""\s*[\r\n]+""",
            r"""\s+(?!\S)""",
            r"""\s+""",
        ]
    )
    if encoding_name == "o200k_base":
        return {
            "pat_str": o200k_pat,
            "special_tokens": {"<|endoftext|>": 199999, "<|endofprompt|>": 200018},
        }
    if encoding_name == "o200k_harmony":
        special = {
            "<|startoftext|>": 199998,
            "<|endoftext|>": 199999,
            "<|reserved_200000|>": 200000,
            "<|reserved_200001|>": 200001,
            "<|return|>": 200002,
            "<|constrain|>": 200003,
            "<|reserved_200004|>": 200004,
            "<|channel|>": 200005,
            "<|start|>": 200006,
            "<|end|>": 200007,
            "<|message|>": 200008,
            "<|reserved_200009|>": 200009,
            "<|reserved_200010|>": 200010,
            "<|reserved_200011|>": 200011,
            "<|call|>": 200012,
            "<|endofprompt|>": 200018,
        } | {f"<|reserved_{i}|>": i for i in range(200013, 201088) if i != 200018}
        return {"pat_str": o200k_pat, "special_tokens": special}
    if encoding_name == "cl100k_base":
        return {
            "pat_str": r"""'(?i:[sdmt]|ll|ve|re)|[^\r\n\p{L}\p{N}]?+\p{L}++|\p{N}{1,3}+| ?[^\s\p{L}\p{N}]++[\r\n]*+|\s++$|\s*[\r\n]|\s+(?!\S)|\s""",
            "special_tokens": {
                "<|endoftext|>": 100257,
                "<|fim_prefix|>": 100258,
                "<|fim_middle|>": 100259,
                "<|fim_suffix|>": 100260,
                "<|endofprompt|>": 100276,
            },
        }
    if encoding_name == "p50k_base":
        return {
            "pat_str": r50k_pat,
            "explicit_n_vocab": 50281,
            "special_tokens": {"<|endoftext|>": 50256},
        }
    if encoding_name == "p50k_edit":
        return {
            "pat_str": r50k_pat,
            "special_tokens": {
                "<|endoftext|>": 50256,
                "<|fim_prefix|>": 50281,
                "<|fim_middle|>": 50282,
                "<|fim_suffix|>": 50283,
            },
        }
    if encoding_name == "r50k_base":
        return {
            "pat_str": r50k_pat,
            "explicit_n_vocab": 50257,
            "special_tokens": {"<|endoftext|>": 50256},
        }
    return None


def _load_bundled_tiktoken_encoding(encoding_name: str, cache_dir: Path) -> tiktoken.Encoding | None:
    """Construct `tiktoken.Encoding` directly from a hash-verified bundled BPE without mutating `os.environ`."""
    import tiktoken

    spec = _TIKTOKEN_ENCODING_CACHE_SPECS.get(encoding_name)
    params = _bundled_encoding_params(encoding_name)
    if spec is None or params is None:
        return None
    bpe_path = cache_dir / tiktoken_cache_filename(encoding_name)
    cache_key = (encoding_name, str(bpe_path), spec[1])
    with _BUNDLED_ENCODING_LOCK:
        cached = _BUNDLED_ENCODING_CACHE.get(cache_key)
    if cached is not None:
        return cached
    raw_bytes = read_verified_tiktoken_cache(cache_dir, encoding_name=encoding_name)
    if raw_bytes is None:
        return None
    mergeable_ranks: dict[bytes, int] = {}
    for line in raw_bytes.splitlines():
        if not line:
            continue
        token_b64, rank_str = line.split()
        mergeable_ranks[base64.b64decode(token_b64)] = int(rank_str)
    encoding = tiktoken.Encoding(
        name=encoding_name,
        mergeable_ranks=mergeable_ranks,
        **params,
    )
    with _BUNDLED_ENCODING_LOCK:
        _BUNDLED_ENCODING_CACHE[cache_key] = encoding
    return encoding
