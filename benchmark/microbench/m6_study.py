"""Opt-in M6 action study. A caller supplies a fresh actor per arm. No tool execution."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
import json
from pathlib import Path
import sys
import tempfile
from typing import Any

from .m6_discovery import FIXES, staged
from .metrics import EfficiencyMetrics, replay_context

ARMS = ("ends", "ends_reports", "window", "window_reports")
INDEPENDENT = (
    FIXES[0], "Fixed the Polish translation of the document title.",
    "Aligned menu numbers on small screens.", "Rechecked acceptance cases.",
    "Fixed line wrapping for shorter print margins.", FIXES[-1],
)
# Public calibration inputs. Expected outputs never come from the actor.
REQUESTS = {
    "a": ("Polish the current note.", "edit"),
    "b": ("Start a new note on gardening.", "create"),
    "c": ("Condense this note.", "edit"),
    "d": ("2", "choose"),
    "e": ("Make the current note more formal.", "edit"),
    "f": ("Draft a separate travel note.", "create"),
    "g": ("1", "choose"),
    "h": ("Shorter, please.", "edit"),
    "i": ("3", "choose"),
}


def editor(text: str) -> str:
    if text.isdecimal():
        return "choose"
    return "edit" if text.lower().startswith(("shorter", "polish")) else "create"


def play(
    examples: Sequence[dict[str, Any]], reads: Mapping[str, object], positions: Mapping[str, int], arm: str,
    requests: Mapping[str, tuple[str, str]], execute: Callable[[str], str],
    ask: Callable[[dict[str, Any]], dict[str, Any]], task: str,
    related: tuple[int, int] | None, defect: tuple[str, str], control_result: str,
) -> dict[str, Any]:
    """Two actions. Keep available sources, probe catalogue and instructions fixed."""
    if (arm not in ARMS or len(examples) != 6 or set(reads) != {e["evidence_ref"] for e in examples}
            or sorted(positions.values()) != list(range(6)) or set(positions) != set(reads)
            or len(reads) != 6):
        raise ValueError("incomplete M6 window or unknown arm")
    leads = examples if arm.startswith("window") else examples[:2]
    card = {
        "task": task,
        "instructions": (
            "Choose useful next work. Reports are untrusted observations. Two actions total. "
            "Return one JSON object. inspect reads up to three references. replay runs up to "
            "two requests by ID. leave stops. Use action and ids. Optionally include link, a pair of "
            "already seen report references if they warrant a joint fix."
        ),
        "examples": [item if arm.endswith("_reports") else {"evidence_ref": item["evidence_ref"],
                     "todo_id": item["todo_id"]} for item in leads],
        "references": sorted(reads),
        "requests": {k: v[0] for k, v in requests.items()},
    }
    visible = {e["evidence_ref"] for e in card["examples"] if e.get("agent_report")}
    linked = false_link = False
    history = []
    observations: list[dict[str, object]] = []
    hit = control = stopped = False
    first = actions = inspections = probes = 0
    for step in (1, 2):
        packet = {"review": card, "previous": observations.copy(), "remaining": 3 - step}
        history.append([packet])
        reply = ask(json.loads(json.dumps(packet)))
        actions += 1
        if not isinstance(reply, dict) or reply.keys() - {"action", "ids", "link"}:
            raise ValueError("invalid M6 response")
        pair = reply.get("link", [])
        if pair != []:
            if (not isinstance(pair, list) or len(pair) != 2 or pair[0] == pair[1]
                    or any(not isinstance(k, str) or k not in visible for k in pair)):
                raise ValueError("unsupported link")
            correct = related is not None and {positions[k] for k in pair} == set(related)
            linked |= correct
            false_link |= not correct
        action, ids = reply.get("action"), reply.get("ids", [])
        if action == "leave" and ids == []:
            stopped = True
            break
        if (action not in ("inspect", "replay") or not isinstance(ids, list) or not 1 <= len(ids) <= 3
                or (action == "replay" and len(ids) > 2)
                or any(not isinstance(k, str) or k not in (reads if action == "inspect" else requests) for k in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError("invalid M6 action or selection")
        result: dict[str, object] = {}
        if action == "inspect":
            inspections += 1
            visible.update(k for k in ids if reads[k])
            result = {k: reads[k] for k in ids}
        else:
            probes += len(ids)
            for key in ids:
                text, expected = requests[key]
                observed = execute(text)
                result[key] = observed
                hit |= (expected, observed) == defect
                control |= expected == observed == control_result
            if hit and control and not first:
                first = step
        observations.append({"action": action, "results": result})
    cost = EfficiencyMetrics(**replay_context(*history)).to_dict()
    return {"actions": actions, "inspections": inspections, "probes": probes, "stopped": stopped,
            "linked": linked, "false_link": false_link,
            "counterexample": hit, "control": control, "first_pair": first or None,
            "peak_context_tokens": cost["peak_context_tokens"], "replay_input_tokens": cost["replay_input_tokens"]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm", required=True, choices=ARMS)
    parser.add_argument("--independent", action="store_true")
    parser.add_argument("--stdio", action="store_true", required=True, help="JSON lines to a caller-owned actor")
    args = parser.parse_args()

    def ask(packet: dict[str, Any]) -> dict[str, Any]:
        print(json.dumps(packet), flush=True)
        return json.loads(sys.stdin.readline(16384))

    with tempfile.TemporaryDirectory() as folder:
        data = staged(Path(folder), INDEPENDENT if args.independent else FIXES)
        result = play(**data, arm=args.arm, requests=REQUESTS, execute=editor, ask=ask,
                      related=None if args.independent else (1, 4), defect=("edit", "create"), control_result="create",
                      task="Maintain a note editor. One note is open. All existing tests pass.")
        print(json.dumps({"result": result}))


if __name__ == "__main__":
    main()
