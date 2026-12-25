"""M6 delivery and action oracles, including false credit and silent omissions."""

import copy
import json

import pytest

from benchmark.microbench import m6_discovery as discovery
from benchmark.microbench.m6_study import ARMS, REQUESTS, editor, play
from benchmark.microbench.run import main
from benchmark.microbench.staged_comparison import compare_stages


def test_m6_receipt(tmp_path):
    output = tmp_path / "receipt.json"
    assert main(["--tier", "0", "--suite", "m6", "--output-json", str(output)]) == 0
    result = json.loads(output.read_text())
    assert compare_stages({"A": result, "B": result})["verdict"] == "unchanged"
    for drop in ("scenario", "check", "sample"):
        broken = copy.deepcopy(result)
        rows = broken["tier0"]["scenarios"]
        if drop == "scenario":
            rows.pop()
        elif drop == "check":
            rows[0]["head"]["behavior_constraint"]["checks"].pop("whole_reports")
        else:
            rows[0]["head"]["efficiency"]["per_turn_context_tokens"].pop()
        assert compare_stages({"A": broken, "B": broken})["verdict"] == "incomparable"
    assert main(["--tier", "1", "--suite", "m6"]) == 1


def test_misbound_pair_fails_even_when_preview_and_read_agree(tmp_path, monkeypatch):
    window = discovery.staged(tmp_path, discovery.FIXES)
    a, b = window["examples"][2:4]
    a["agent_report"], b["agent_report"] = b["agent_report"], a["agent_report"]
    reads = window["reads"]
    x, y = a["evidence_ref"], b["evidence_ref"]
    reads[x], reads[y] = reads[y], reads[x]
    monkeypatch.setattr(discovery, "staged", lambda *args: window)
    assert not discovery.run_m6_case(tmp_path, discovery.M6_IDS[0])["passed"]


def test_study_keeps_probing_and_attribution_separate(tmp_path):
    data = discovery.staged(tmp_path, discovery.FIXES)
    pair = [ref for ref, i in data["positions"].items() if i in (1, 4)]
    replay = {"action": "replay", "ids": ["b", "e"], "link": pair}

    def trial(arm, *answers, related=(1, 4)):
        replies = iter(answers)
        return play(**data, arm=arm, requests=REQUESTS, execute=editor, task="test",
                    ask=lambda packet: next(replies), related=related,
                    defect=("edit", "create"), control_result="create")

    for arm in ARMS:
        score = trial(arm, {"action": "inspect", "ids": pair}, replay)
        assert score["first_pair"] == 2 and score["linked"] and not score["false_link"]
        assert score["replay_input_tokens"] > score["peak_context_tokens"] > 0
    assert trial("window_reports", replay, {"action": "leave"}, related=None)["false_link"]
    assert trial("ends", {"action": "leave"})["first_pair"] is None
    for malformed in (replay, dict(replay, expected="edit"), {"action": "inspect", "ids": ["unknown"]}):
        with pytest.raises(ValueError):
            trial("ends", malformed)
