"""Native counter receipts for a descriptive Workbench comparison; no model runs."""
import copy
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from tests.capabilities.test_trajectory_assessment_store import _request_usage_fixture  # noqa: E402

subprocess.run([sys.executable, str(Path(__file__).with_name("research-turn-costs-fixture.py")), *sys.argv[1:]], check=True)
path = Path(sys.argv[1])
data = json.loads(path.read_text())
original = data["analyses"][0]
data["analyses"] = []
for title, response in [("Current", "one"), ("Reference", "two"), ("Zero commands", None), ("Unknown commands", "unmatched"), ("Unreconciled", "one"), ("Other revision", "one"), ("Partial attribution", "one")]:
    session = title.lower().replace(" ", "-")
    rows = [json.loads(line) for line in _request_usage_fixture().replace("solver-session", session).splitlines()]
    if response:
        index = next(i for i, row in enumerate(rows) if row["type"] == "token_usage_record" and row["payload"]["response_id"] == ("one" if response == "unmatched" else response))
        rows.insert(index, dict(type="response_item", payload=dict(type="function_call", name="exec_command", call_id="command", arguments=json.dumps(dict(cmd="loopx todo list")))))
        if response != "unmatched":
            rows.insert(index + 2, dict(type="response_item", payload=dict(type="function_call_output", call_id="command", output="No tasks")))
    if title == "Unreconciled":
        index = next(i for i, row in enumerate(rows) if row["payload"].get("type") == "token_count")
        rows.insert(index + 1, copy.deepcopy(rows[index]))
    if title == "Partial attribution":
        rows.append(dict(type="loopx_input_token_attribution", payload=dict(
            method="provider_input_token_attribution_v1", response_id="one",
            session_id=session, thread_id=session, turn_id="a", root_turn_id="a",
            input_tokens=100, loopx_input_tokens=0, loopx_cached_input_tokens=0)))
    for i, row in enumerate(rows):
        row["timestamp"] = f"2026-01-01T00:00:{i:02d}Z"
    analysis = copy.deepcopy(original)
    analysis.update(title=title, usage_session_id=session, include_tool_context=True)
    analysis["artifacts"]["usage.jsonl"] = "\n".join(map(json.dumps, rows)) + "\n"
    if title == "Other revision":
        analysis["input"]["scope"]["revision"] = "other-revision"
    data["analyses"].append(analysis)
path.write_text(json.dumps(data))
