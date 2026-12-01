"""Merge per-shard pytest-split duration subsets into one baseline.

`test-shard` runs with `--ci-durations-out`, so each of the six jobs writes a
`.test_durations.shard` map covering only the cases it executed. pytest-split's
`least_duration` split needs one map covering the whole collection, or it
degrades to equal-weight rotation. This merges the shard subsets back together
so the next run can split by measured cost.

The baseline those shards split from is passed as `--previous`. A fresh
measurement replaces the estimate for that case outright, even when it is
smaller; only cases this run never reached keep the previous estimate.

Duplicate ids within one run are resolved with the larger duration: an
optimistic (too small) weight would let a slow case pile into a shard that
already runs long, which is the failure this baseline exists to prevent.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import sys
import tempfile
from collections.abc import Iterable, Sequence


def _validated_entries(payload: object, source: Path) -> dict[str, float]:
    """Return only finite, non-negative durations, skipping malformed entries."""
    if not isinstance(payload, dict):
        raise ValueError(f"{source}: expected a JSON object of test id -> seconds")
    entries: dict[str, float] = {}
    for key, value in payload.items():
        if not isinstance(key, str) or not key:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        seconds = float(value)
        if not math.isfinite(seconds) or seconds < 0:
            continue
        entries[key] = seconds
    return entries


def load_durations(path: Path) -> dict[str, float]:
    """Read one pytest-split `.test_durations` file."""
    return _validated_entries(json.loads(path.read_text(encoding="utf-8")), path)


def merge_durations(maps: Iterable[dict[str, float]]) -> dict[str, float]:
    """Union duration maps, keeping the larger measured value per test id."""
    merged: dict[str, float] = {}
    for mapping in maps:
        for key, seconds in mapping.items():
            previous = merged.get(key)
            if previous is None or seconds > previous:
                merged[key] = seconds
    return merged


def discover_durations(inputs_dir: Path) -> list[Path]:
    """Find every shard measurement written under a download-artifact tree.

    The shards publish `.test_durations.shard`, not `.test_durations`: the
    baseline is now a separate `--previous` input, and a name that matched the
    baseline would let one be mistaken for the other. Matching only the old
    name found nothing and reported a clean skip, so the feedback never
    reached the next run. Both names are accepted so a tree produced by an
    older workflow still merges.
    """
    if not inputs_dir.is_dir():
        return []
    names = (".test_durations.shard", ".test_durations")
    return sorted(p for p in inputs_dir.rglob("*") if p.is_file() and p.name in names)


def atomic_write_text(path: Path, content: str) -> None:
    """Replace the baseline without ever exposing a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=f"{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.replace(tmp_path, path)
    except BaseException:
        Path(tmp_path).unlink(missing_ok=True)
        raise


def write_durations(path: Path, durations: dict[str, float]) -> None:
    """Write a stable, reviewable JSON map."""
    serialized = json.dumps(dict(sorted(durations.items())), ensure_ascii=True, indent=0)
    atomic_write_text(path, serialized + "\n")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs-dir", type=Path, required=True)
    parser.add_argument("--previous", type=Path, default=None,
                        help="The estimate this run split from; measured values replace it entry by entry.")
    parser.add_argument("--output", type=Path, default=Path(".test_durations"))
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    options = _build_parser().parse_args(list(sys.argv[1:] if argv is None else argv))
    previous = load_durations(options.previous) if options.previous and options.previous.is_file() else {}
    inputs = discover_durations(options.inputs_dir)
    if not inputs:
        # Optional collection: a run with no Python shards publishes nothing,
        # which is a skip, not a failure. Malformed input still raises below,
        # so the distinction survives.
        print("[merge-test-durations] skipped: no shard subsets were produced", file=sys.stderr)
        return 0
    measured = merge_durations(load_durations(path) for path in inputs)
    if not measured:
        print("[merge-test-durations] skipped: every shard subset was empty", file=sys.stderr)
        return 0
    # A fresh measurement replaces the estimate for that case outright, even when
    # it is smaller: carrying the old value forward would let a stale weight
    # outlive the run that measured it. Cases this run did not reach keep the
    # previous estimate rather than dropping out of the split entirely.
    merged = {**previous, **measured}
    write_durations(options.output, merged)
    print(
        f"[merge-test-durations] merged {len(inputs)} shard subsets into "
        f"{len(merged)} cases -> {options.output}",
        file=sys.stderr,
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
