"""Local aids for human and agent authors. No model calls, uploads or transcript export."""

from __future__ import annotations

import argparse
from collections import Counter, deque
from collections.abc import Iterable, Sequence
from itertools import islice
import json
from pathlib import Path
import secrets
import sys
from typing import Any

from .m4_session_retrieval import load_handoff_pairs


def locate_observations(lines: Iterable[bytes], through: int) -> dict[str, Any]:
    """Return line locators only. Never infer an exit status or a dead end from prose."""
    if through < 1:
        raise ValueError("Expected a positive inclusive line number")
    counts: Counter[str] = Counter()
    recent: deque[dict[str, int | None]] = deque(maxlen=12)
    number = 0
    for number, raw in enumerate(islice(lines, through), 1):
        try:
            row = json.loads(raw)
        except (ValueError, RecursionError):
            raise ValueError(f"Invalid JSON at line {number}") from None
        if not isinstance(row, dict):
            raise ValueError(f"Expected an object at line {number}")
        event = row.get("payload", row)
        if not isinstance(event, dict):
            counts["other"] += 1
            continue
        kind = event.get("type")
        if kind in (
            "function_call_output",
            "custom_tool_call_output",
            "tool_result",
            "tool.end",
        ):
            counts["tool_result"] += 1
            code = event.get("exit_code")
            recent.append(
                {
                    "line": number,
                    "exit": code if type(code) is int and 0 <= code <= 255 else None,
                }
            )
        elif kind == "GENERIC" and "step_index" in row:
            # Antigravity also uses this envelope for plain text. Require local review.
            counts["generic"] += 1
            recent.append({"line": number, "exit": None})
        else:
            counts["other"] += 1
    if number != through:
        raise ValueError("Cutoff exceeds available input")
    return {
        "through": through,
        "counts": dict(counts),
        "recent_candidates": list(recent),
    }


def make_challenge(family: str, out: Path) -> None:
    """Prepare isolated synthetic review views and a separate local answer key."""
    directory = Path(__file__).with_name("m4_cases")
    pair = [
        t for t in load_handoff_pairs(directory) if t.task_family == f"public_{family}"
    ]
    if len(pair) != 2:
        raise ValueError("Expected a public family stem")
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    secrets.SystemRandom().shuffle(pair)
    key: dict[str, str] = {}
    for label, task in zip(("a", "b"), pair, strict=True):
        view = {
            "request": "Choose the next check. Cite an observation and explain what would change your mind.",
            "handoff": task.handoff_summary,
            "history": [
                {"exit": e.exit_code, "output": e.output} for e in task.prior_tools
            ],
        }
        (out / f"{label}.json").write_text(
            json.dumps(view, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        key[label] = "with_evidence" if task.has_relevant_clue else "without_evidence"
    (out / "key.json").write_text(json.dumps(key) + "\n", encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    inspect = actions.add_parser(
        "inspect", help="Read an authorized JSONL prefix from stdin locally"
    )
    inspect.add_argument(
        "--through",
        type=int,
        required=True,
        help="Last authorized line, inclusive (1-based)",
    )
    challenge = actions.add_parser(
        "challenge", help="Prepare two synthetic review views in a new directory"
    )
    challenge.add_argument("family")
    challenge.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == "inspect":
            print(json.dumps(locate_observations(sys.stdin.buffer, args.through)))
        else:
            make_challenge(args.family, args.out)
    except (ValueError, OSError) as exc:
        parser.error(
            str(exc)
            if args.action == "inspect" and isinstance(exc, ValueError)
            else "Check family, fixture and output directory"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
