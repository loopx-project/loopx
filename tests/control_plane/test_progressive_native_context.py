"""Necessary native context and immutable supporting detail have distinct coverage."""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import shlex

import pytest

from loopx.cli_commands.quota_capture import read_context_capture
from loopx.control_plane.testing.canary_harness import run_json_cli_result
from loopx.control_plane.turn_driver import codex_context as context
from tests.control_plane.codex_checkpoint_fixture import reference_metadata_oracle
from test_codex_context_lifecycle import setup, project, deliver, read_pages
from test_goal_acceptance_cli import acceptance_goal as acceptance_goal
from test_quota_settlement_cli import _run_cli


def payload():
    return {"ok": True, "goal_id": "fixture", "stop": "Stop before publication.",
        "planning_horizon": {"core_goal": {"acceptance_contract": {"outcome_requirements": {
            "schema_version": "loopx_goal_outcomes_v0", "current_lifetime": True, "revision": 1,
            "outcomes": [{"id": "outcome", "owner_agent_id": "agent", "revision": 1,
                "objective": "Deliver the complete requested result.", "todo_ids": ["todo_work"],
                "sources": [{"ref": "original", "summary": "Historical supporting evidence. " * 100}],
                "requirements": [{"id": "last", "description": "Preserve this final requirement.",
                    "status": "unverified", "planning_satisfied": False,
                    "agent_review": {"id": "last", "conclusion": "unmet", "basis_current": False,
                        "independently_verified": False, "note": "Previous failure and its reasons. " * 100,
                        "evidence_refs": ["negative:original"]}}]}]}}}}}


def outcome(document):
    return document["planning_horizon"]["core_goal"]["acceptance_contract"]["outcome_requirements"]["outcomes"][0]


def test_full_native_reference_reuses_the_committed_recovery(tmp_path, monkeypatch):
    from loopx.cli_commands.quota_capture import native_context_capture_view
    from loopx.control_plane.turn_driver import decision_capture

    setup(tmp_path, monkeypatch)
    original, full = project(tmp_path, payload=payload())
    recovery = full["recovery"]
    saved = Path(recovery["path"]).read_bytes()

    def unexpected_publication(*args, **kwargs):
        pytest.fail("Full presentation must reuse its already committed recovery")

    monkeypatch.setattr(decision_capture, "write_decision_capture", unexpected_publication)
    view = native_context_capture_view(full, Path(recovery["path"]).parent,
        context_directory=str(tmp_path))
    assert (view["path"], view["sha256"]) == (recovery["path"], recovery["sha256"])
    assert Path(view["path"]).read_bytes() == saved
    pages = read_pages(tmp_path, full)
    assert json.loads("".join(page["content"] for page in pages)) == full["context"]
    details = full["context"]["context_details"]
    assert json.loads(Path(details["path"]).read_bytes()) == original


def test_cold_warm_and_repeated_compaction_keep_requirements_without_replaying_material(tmp_path, monkeypatch):
    event = setup(tmp_path, monkeypatch)
    original = payload()
    candidate_text = "Preserve this candidate's complete final constraint. " * 120
    original["capability_gate"] = {"schema_version": "capability_gate_v0", "action": "run",
        "runnable_candidates": [{"schema_version": "todo_item_v0", "todo_id": "todo_work",
            "text": candidate_text, "status": "open", "claimed_by": "agent"}], "blocked_candidates": []}
    _, first = project(tmp_path, payload=original)
    view = first["context"]
    assert first["mode"] == "full" and view["stop"] == original["stop"]
    assert outcome(view)["requirements"][0]["description"] == outcome(original)["requirements"][0]["description"]
    review = outcome(view)["requirements"][0]["agent_review"]
    assert review == {"id": "last", "conclusion": "unmet", "basis_current": False, "independently_verified": False}
    assert "sources" not in outcome(view)
    archive = view["context_details"]
    assert json.loads(Path(archive["path"]).read_bytes()) == original
    assert Path(first["recovery"]["path"]).name == "required-context.json"
    assert json.loads(Path(first["recovery"]["path"]).read_bytes()) == view

    # Reading complete selected details cannot acknowledge the required view.
    request = argparse.Namespace(capture_file=archive["path"], capture_sha256=archive["sha256"],
        select=[outcome(view)["supporting_material_pointer"]], offset=0,
        page_bytes=16000, max_page_output_bytes=20000, format="json")
    page = read_context_capture(request)
    assert page["ok"] and page["eof"]
    assert json.loads(page["content"])["selections"][0]["value"] == outcome(original)
    deliver(tmp_path, event, [page])
    assert "candidate" not in context._state(tmp_path)
    deliver(tmp_path, event, read_pages(tmp_path, first))
    assert context._state(tmp_path)["candidate"]["capture_file"] == first["recovery"]["path"]

    _, warm = project(tmp_path, "warm", payload=original)
    assert warm["mode"] == "delta" and candidate_text not in json.dumps(warm["changes"])
    assert warm["target"]["context_epoch"] == first["target"]["context_epoch"]
    deliver(tmp_path, event, read_pages(tmp_path, warm))
    before = context._state(tmp_path)
    for _ in range(2):
        result = context.codex_context_hook(str(tmp_path), {**event, "source": "compact"})
        after = context._state(tmp_path)
        assert after["recovery"] == before["recovery"] and "candidate" not in after
        assert "Do not replay read context or rerun admission solely" in result["hookSpecificOutput"]["additionalContext"]
        assert "Previous failure" not in json.dumps(result)
    _, fresh = project(tmp_path, "fresh", payload={**original, "stop": "Stop all delivery."})
    assert fresh["mode"] == "full"
    current = json.loads(Path(fresh["recovery"]["path"]).read_bytes())
    assert current["stop"] == "Stop all delivery."
    assert current["capability_gate"] == original["capability_gate"]
    assert json.loads(Path(archive["path"]).read_bytes()) == original


@pytest.mark.parametrize("failure", [None, "wire", "inline_read"])
@pytest.mark.parametrize("output_limit", [None, 4000])
def test_saved_native_projection_recovers_the_required_view(tmp_path, monkeypatch, failure, output_limit):
    from loopx.cli_commands import quota_capture
    from loopx.control_plane.turn_driver import decision_capture

    event = setup(tmp_path, monkeypatch)
    original = {**payload(), "agent_identity": {"agent_id": "agent"},
        "heartbeat_receipt": {"turn_instance_id": "original-turn"}}
    source = tmp_path / "original.json"
    raw = json.dumps(original).encode()
    source.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    registry, runtime = tmp_path / "absent-registry.json", tmp_path / "absent-runtime"
    command = ["quota", "context-project", "--capture-file", str(source), "--capture-sha256", digest,
        "--goal-id", "fixture", "--agent-id", "agent", "--turn-instance-id", "original-turn",
        "--context-delivery", "on", "--codex-app", "--codex-context-dir", str(tmp_path)]
    if output_limit is not None:
        command += ["--max-page-output-bytes", str(output_limit)]
    write_capture = decision_capture.write_decision_capture

    def fail_wire(path, value, **kwargs):
        if path.name == "delivery.json":
            raise OSError("optional wire unavailable")
        return write_capture(path, value, **kwargs)

    with monkeypatch.context() as patch:
        if failure == "wire":
            patch.setattr(decision_capture, "write_decision_capture", fail_wire)
        elif failure == "inline_read":
            patch.setattr(quota_capture, "read_context_capture", lambda *args, **kwargs: {"ok": False})
        code, view = _run_cli(registry, runtime, *command, cwd=tmp_path)
    assert code == 0 and view["ok"] and view["mode"] == "full", view

    def check_recovery(view):
        wire, view = view, reference_metadata_oracle(view)
        journal = context._state(tmp_path)["recovery"]
        assert view["capture_sha256"] == digest
        assert {key: view["recovery"][key] for key in ("path", "sha256")} == {
            key: journal[key] for key in ("path", "sha256")}
        argv = shlex.split(wire["recovery"]["command"])
        if output_limit is not None:
            assert len((json.dumps(wire, ensure_ascii=False, separators=(",", ":")) + "\n").encode()) <= output_limit
            assert int(argv[argv.index("--max-page-output-bytes") + 1]) <= output_limit
            # Discovery and selection remain usable from the complete current
            # recovery, independently of optional shortcut command fields.
            code, index = _run_cli(registry, runtime, *argv[argv.index("quota"):], "--list", cwd=tmp_path)
            assert code == 0 and index["ok"], index
            fields = json.loads(index["content"])["selections"][0]["fields"]
            assert {"/stop", "/heartbeat_receipt"} <= {field["pointer"] for field in fields}
            code, selected = _run_cli(registry, runtime, *argv[argv.index("quota"):], "--select", "/stop", cwd=tmp_path)
            assert code == 0 and selected["ok"], selected
            assert json.loads(selected["content"])["selections"][0]["value"] == original["stop"]
        pages, combined = [], b""
        while True:
            code, recovered = _run_cli(registry, runtime, *argv[argv.index("quota"):], cwd=tmp_path)
            assert code == 0 and recovered["offset"] == len(combined)
            if output_limit is not None:
                assert len((json.dumps(recovered, ensure_ascii=False, separators=(",", ":")) + "\n").encode()) <= output_limit
            pages.append(recovered)
            combined += recovered["content"].encode()
            if recovered["eof"]:
                break
            argv = shlex.split(recovered["next_command"])
        assert combined == Path(view["recovery"]["path"]).read_bytes()
        required = json.loads(combined)
        assert Path(view["recovery"]["path"]).name == "required-context.json"
        assert required["stop"] == original["stop"]
        assert outcome(required)["requirements"][0]["description"] == outcome(original)["requirements"][0]["description"]
        assert "sources" not in outcome(required)
        assert json.loads(Path(required["context_details"]["path"]).read_bytes()) == original
        return pages

    recovered = check_recovery(view)
    if failure is None:
        deliver(tmp_path, event, recovered)
        assert context._state(tmp_path)["candidate"]["capture_file"] == reference_metadata_oracle(view)["recovery"]["path"]
        code, warm = _run_cli(registry, runtime, *command, cwd=tmp_path)
        assert code == 0 and warm["ok"], warm
        warm_metadata = reference_metadata_oracle(warm)
        if "target" in warm_metadata:
            assert warm_metadata["target"]["context_epoch"] == reference_metadata_oracle(view)["target"]["context_epoch"]
        check_recovery(warm)
        context.codex_context_hook(str(tmp_path), {**event, "source": "compact"})
        code, compacted = _run_cli(registry, runtime, *command, cwd=tmp_path)
        assert code == 0 and compacted["ok"], compacted
        assert compacted["mode"] == "full"
        check_recovery(compacted)
    assert source.read_bytes() == raw and not registry.exists() and not runtime.exists()


@pytest.mark.parametrize("change", ["unknown_outcome", "unknown_requirement", "unknown_review", "unknown_schema", "signed"])
def test_unknown_semantics_are_never_hidden(tmp_path, monkeypatch, change):
    setup(tmp_path, monkeypatch)
    original = payload()
    if change == "unknown_outcome":
        outcome(original)["new_obligation"] = "Read this."
    elif change == "unknown_requirement":
        outcome(original)["requirements"][0]["new_obligation"] = "Read this."
    elif change == "unknown_review":
        outcome(original)["requirements"][0]["agent_review"]["new_obligation"] = "Read this."
    elif change == "unknown_schema":
        original["planning_horizon"]["core_goal"]["acceptance_contract"]["outcome_requirements"]["schema_version"] = "future"
    else:
        original["contract_binding"] = {"signature": "original"}
    _, result = project(tmp_path, payload=original)
    assert result.get("context", result) == original
    assert "context_details" not in result.get("context", result)


def test_off_and_unsupported_surface_remain_exact(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    original, unchanged = payload(), payload()
    assert context.prepare_codex_context(original, directory=None, capture_directory=tmp_path,
        goal_id="fixture", agent_id="agent", surface="quota_packet", capture_id="one").delivery is original
    wire = context.prepare_codex_context(original, directory=str(tmp_path), capture_directory=tmp_path,
        goal_id="fixture", agent_id="agent", surface="turn_envelope", capture_id="one").delivery
    assert wire["context"] == original == unchanged
    assert not (tmp_path / "required-context.json").exists()


def test_projection_preserves_numbers_and_original_values(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    original = payload()
    original["opaque_counter"] = 9007199254740993
    before = copy.deepcopy(original)
    _, wire = project(tmp_path, payload=original)
    assert original == before and wire["context"]["opaque_counter"] == before["opaque_counter"]
    assert json.loads(Path(wire["recovery"]["path"]).read_bytes()) == wire["context"]


def test_saved_cli_references_keep_tail_constraints_and_recover_without_detail_reads(tmp_path, monkeypatch):
    event = setup(tmp_path, monkeypatch)
    row = {"schema_version": "todo_item_v0", "todo_id": "task", "text": "Identical title",
        "note": "Complete work and verify evidence. " * 150 + "Stop before publication.",
        "content_revision": "revision:one", "claimed_by": "peer",
        "resume_condition": {"schema_version": "todo_resume_condition_v0", "satisfied": False}}
    revised = {**row, "content_revision": "revision:two", "note": "New contrary evidence; reconsider."}
    original = {"ok": True, "goal_id": "fixture", "agent_identity": {"agent_id": "agent"},
        "heartbeat_receipt": {"turn_instance_id": "original-turn"},
        "agent_todo_summary": {"schema_version": "todo_summary_v0", "first_open_items": [row, revised],
            "backlog_items": [copy.deepcopy(row), copy.deepcopy(revised)],
            "claimed_open_items": [copy.deepcopy(row)]}}
    path = tmp_path / "original.json"
    raw = json.dumps(original).encode()
    path.write_bytes(raw)
    assert context.prepare_codex_context(original, directory=None, capture_directory=tmp_path,
        goal_id="fixture", agent_id="agent", surface="quota_packet", capture_id="off").delivery is original
    digest = hashlib.sha256(raw).hexdigest()
    registry, runtime = tmp_path / "no-registry.json", tmp_path / "no-runtime"
    command = ["quota", "context-project", "--capture-file", str(path), "--capture-sha256", digest,
        "--goal-id", "fixture", "--agent-id", "agent", "--turn-instance-id", "original-turn",
        "--context-delivery", "on", "--codex-app", "--codex-context-dir", str(tmp_path),
        "--max-page-output-bytes", "4000"]
    for cycle in range(3):
        if cycle == 2:
            context.codex_context_hook(str(tmp_path), {**event, "source": "compact"})
        code, view = _run_cli(registry, runtime, *command, cwd=tmp_path)
        assert code == 0 and view["ok"], view
        # The real adapter compares complete reader framing, including this
        # checkout's argv/path lengths. A warm view may legitimately prefer full;
        # it must not fake a delta when that would cost more than the same capture.
        assert view["mode"] in ({"delta", "full"} if cycle == 1 else {"full"})
        argv = shlex.split(view["recovery"]["command"])
        pages, contents = [], b""
        while True:
            code, page = _run_cli(registry, runtime, *argv[argv.index("quota"):], cwd=tmp_path)
            assert code == 0 and page["offset"] == len(contents), page
            assert len((json.dumps(page, ensure_ascii=False, separators=(",", ":")) + "\n").encode()) <= 4000
            contents += page["content"].encode()
            pages.append(page)
            if page["eof"]:
                break
            argv = shlex.split(page["next_command"])
        required = json.loads(contents)
        assert "context_details" not in required, "in-view reuse must not create extra evidence reads"
        shown = required["agent_todo_summary"]
        for lane in ("first_open_items", "backlog_items", "claimed_open_items"):
            resolved = []
            for item in shown[lane]:
                if "context_ref" in item:
                    value = required
                    for part in item["context_ref"].split("/")[1:]:
                        value = value[int(part)] if isinstance(value, list) else value[part]
                    assert "context_ref" not in value
                    resolved.append(value)
                else:
                    resolved.append(item)
            assert resolved == original["agent_todo_summary"][lane]
        assert shown["first_open_items"][0]["note"].endswith("Stop before publication.")
        assert shown["first_open_items"][1]["note"] == revised["note"]
        if cycle == 0:
            assert len(pages) > 1
            deliver(tmp_path, event, pages[:1])
            assert "candidate" not in context._state(tmp_path)
        deliver(tmp_path, event, pages)
    assert path.read_bytes() == raw and not registry.exists() and not runtime.exists()


def test_unavailable_typed_plan_keeps_original_capture(tmp_path, monkeypatch):
    from loopx.control_plane.quota import turn_envelope
    from loopx.control_plane.effect_runtime import EffectRuntimeStartupError

    def unavailable(*args, **kwargs):
        raise EffectRuntimeStartupError("Synthetic unavailable runtime", diagnostic_code="fixture_unavailable")

    setup(tmp_path, monkeypatch)
    monkeypatch.setattr(turn_envelope, "effect_runtime_projection_result", unavailable)
    original = payload()
    _, required = project(tmp_path, payload=original)
    recovery = context._state(tmp_path)["recovery"]
    assert required is original
    assert Path(recovery["path"]).name == "projection.json"
    assert json.loads(Path(recovery["path"]).read_bytes()) == original
    assert not Path(recovery["path"]).with_name("required-context.json").exists()


def test_small_material_keeps_full_capture_when_the_detail_index_costs_more(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    original = payload()
    outcome(original)["sources"][0]["summary"] = "Short supporting source."
    review = outcome(original)["requirements"][0]["agent_review"]
    review["note"], review["evidence_refs"] = "Failed.", ["negative:original"]
    _, wire = project(tmp_path, payload=original)
    recovery = wire["recovery"]
    assert wire["context"] == original
    assert Path(recovery["path"]).name == "projection.json"
    assert not Path(recovery["path"]).with_name("required-context.json").exists()


def test_delta_only_retains_original_material_and_recovers_changes(tmp_path, monkeypatch):
    from loopx.control_plane.quota.turn_envelope import restore_context_delivery

    event = setup(tmp_path, monkeypatch)
    previous = None
    for turn, stop in enumerate(("Preserve scope.", "Stop now.")):
        source = {**payload(), "stop": stop, "evidence": ["stable material " * 1000]}
        capture = tmp_path / str(turn)
        capture.mkdir(mode=0o700)
        wire = context.prepare_codex_context(source, directory=str(tmp_path), capture_directory=capture,
            goal_id="fixture", agent_id="agent", surface="quota_packet", capture_id=str(turn),
            progressive_enabled=False).delivery
        assert json.loads(Path(wire["recovery"]["path"]).read_bytes()) == source
        from loopx.cli_commands.quota_capture import native_context_capture_view
        view = native_context_capture_view(wire, capture, context_directory=str(tmp_path), progressive_enabled=False)
        assert "first_read_command" not in view and "Follow next_command through eof" in view["instruction"]
        if previous is None:
            assert wire["mode"] == "full" and wire["context"] == source
            previous = wire
            deliver(tmp_path, event, read_pages(tmp_path, wire))
        else:
            assert wire["mode"] == "delta"
            restored = restore_context_delivery(wire, baseline=previous, current={
                "schema_version": wire["schema_version"], "mode": "full", "target": wire["target"], "context": source})
            assert restored["mode"] == "delta" and restored["context"] == source


def test_small_duplicate_rows_do_not_gain_reference_overhead(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    row = {"schema_version": "todo_item_v0", "todo_id": "task", "text": "Keep this constraint.", "claimed_by": "peer"}
    original = {"ok": True, "agent_todo_summary": {"schema_version": "todo_summary_v0",
        "first_open_items": [row], "backlog_items": [dict(row)]}}
    _, wire = project(tmp_path, payload=original)
    recovery = wire["recovery"]
    assert wire["context"] == original
    assert Path(recovery["path"]).name == "projection.json"


def test_native_required_view_and_encoding_use_one_runtime_request(tmp_path, monkeypatch):
    from loopx.control_plane.quota import turn_envelope

    setup(tmp_path, monkeypatch)
    invoke = turn_envelope.effect_runtime_projection_result
    requests = []
    responses = []

    def observe(method, params, **kwargs):
        requests.append((method, params["operation"]))
        response = invoke(method, params, **kwargs)
        responses.append(response)
        return response

    monkeypatch.setattr(turn_envelope, "effect_runtime_projection_result", observe)
    original = payload()
    before = json.dumps(original, sort_keys=True)
    for capture in ("cold", "warm"):
        requests.clear()
        responses.clear()
        _, wire = project(tmp_path, capture, payload=original)
        assert requests == [("quota.turn_envelope.evaluate", "context_delivery")]
        required = json.loads(Path(wire["recovery"]["path"]).read_bytes())
        if capture == "cold":
            assert wire["mode"] == "full" and wire["context"] == required
            assert not any(edit["path"][:2] == ["delivery", "context"] for edit in responses[0]["changes"])
        assert outcome(required)["requirements"][0]["description"] == "Preserve this final requirement."
        assert json.loads(Path(required["context_details"]["path"]).read_bytes()) == original
    assert wire["mode"] == "delta"
    assert json.dumps(original, sort_keys=True) == before


@pytest.mark.parametrize(("before", "after", "full"), [
    (1.0, 1, True), (0.0, -0.0, True),
    (9007199254740993, 9007199254740995, True),
    (1e20, 1e20, False), (1e-7, 2e-7, False),
])
def test_native_numeric_sources_survive_required_view_delta_and_recovery(tmp_path, monkeypatch, before, after, full):
    from loopx.control_plane.quota.turn_envelope import restore_context_delivery

    setup(tmp_path, monkeypatch)
    source = payload()
    source["measurement"] = before
    _, first = project(tmp_path, "before", payload=source)
    prior = json.loads(Path(first["recovery"]["path"]).read_bytes())
    changed = copy.deepcopy(source)
    changed["measurement"] = after
    _, second = project(tmp_path, "after", payload=changed)
    current = json.loads(Path(second["recovery"]["path"]).read_bytes())
    assert json.dumps(current["measurement"]) == json.dumps(after)
    assert second["mode"] == ("full" if full else "delta")
    baseline = {**first, "context": prior}
    decoded = restore_context_delivery(second, baseline=baseline,
        current={"schema_version": "context_delivery_v1", "mode": "full", "target": second["target"],
            "ancestry": 0, "context": current})
    assert json.dumps(decoded["context"], sort_keys=True) == json.dumps(current, sort_keys=True)
    assert json.dumps(json.loads(Path(current["context_details"]["path"]).read_bytes()), sort_keys=True) == json.dumps(changed, sort_keys=True)


def test_numeric_type_difference_cannot_hide_a_duplicate_rows_original_value(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    row = {"schema_version": "todo_item_v0", "todo_id": "task", "text": "Final original constraint. " * 100,
        "resume_monitor_generation": 1.0}
    original = {"ok": True, "agent_todo_summary": {"schema_version": "todo_summary_v0",
        "first_open_items": [row], "backlog_items": [{**row, "resume_monitor_generation": 1}]}}
    _, wire = project(tmp_path, payload=original)
    required = json.loads(Path(wire["recovery"]["path"]).read_bytes())
    assert json.dumps(required, sort_keys=True) == json.dumps(original, sort_keys=True)
    assert "context_reference_instruction" not in required


def test_public_quota_cli_delivers_required_view_and_original_evidence(acceptance_goal, tmp_path, monkeypatch):
    workspace, document, cli, run = acceptance_goal
    original = {"outcome_id": "export", "owner_agent_id": "agent-a", "todo_ids": ["todo_export"],
        "objective": "Deliver the complete export.", "requirements": [
            {"id": "first", "description": "Retain the original content."},
            {"id": "duration", "description": "Continue useful work for at least 120 seconds while feasible; respect Stop and genuine blockers."},
            {"id": "last", "description": "Stop before publication."}],
        "source": {"ref": "message:original", "summary": "原始支持材料。" * 70}}
    sources = []
    # Enough valid history to outweigh the complete digest-bound read command;
    # the small-material counterexample above deliberately keeps full delivery.
    for i in range(8):
        source = {**original["source"], "ref": f"message:original-{i}"}
        sources.append(source)
        document.write_text(json.dumps({**original, "source": source}))
        code, refined = cli("refine", "--agent-id", "agent-a", "--document", str(document),
            "--expected-provider-revision", cli("inspect")[1]["provider_revision"],
            "--operation-id", f"original-outcome-{i}", "--execute")
        assert code == 0, refined
    unrelated_source = {"ref": "message:archive", "summary": ("Historical material. " * 16).strip()}
    unrelated = {**original, "outcome_id": "archive", "todo_ids": [],
        "source": unrelated_source}
    document.write_text(json.dumps(unrelated))
    code, refined = cli("refine", "--agent-id", "agent-a", "--document", str(document),
        "--expected-provider-revision", cli("inspect")[1]["provider_revision"],
        "--operation-id", "unrelated-outcome", "--execute")
    assert code == 0, refined
    # More than six outcomes exercise scoping. These current constraints
    # share the original work reference and have no individual Todo binding.
    constraints = [f"Stop before publishing item {i} without consent." for i in range(6)]
    for index, text in enumerate(constraints):
        key = f"current-{index}"
        document.write_text(json.dumps({**unrelated, "outcome_id": key, "source": sources[index],
            "requirements": [{"id": "consent", "description": text}]}))
        code, result = cli("refine", "--agent-id", "agent-a", "--document", str(document),
            "--expected-provider-revision", cli("inspect")[1]["provider_revision"],
            "--operation-id", key, "--execute")
        assert code == 0, result
    before = cli("inspect")[1]
    # Prepare a read-only Turn plan before Quota issues its own live admission.
    code, plan = run("turn", "plan", "--goal-id", "goal-acceptance", "--agent-id", "agent-a",
        "--todo-id", "todo_export", "--turn-instance-id", "same-input", "--host", "generic-cli",
        "--iteration-context", "fresh", "--execution-mode", "isolated-headless", "--include-transaction-detail")
    assert code == 0, json.dumps(plan)[:1000]
    lifecycle = tmp_path / "native"
    lifecycle.mkdir(mode=0o700)
    (tmp_path / "captures").mkdir(mode=0o700)
    setup(lifecycle, monkeypatch)
    # Use the raw CLI response here. The acceptance fixture's policy reader
    # unwraps the navigation before returning the authoritative document.
    code, packet = run_json_cli_result("quota", "should-run",
        "--goal-id", "goal-acceptance", "--agent-id", "agent-a",
        "--todo-id", "todo_export", "--context-delivery", "on", "--codex-app",
        "--codex-context-dir", str(lifecycle), "--decision-output-root", str(tmp_path / "captures"),
        "--turn-instance-id", "original-turn", registry_path=workspace.parent / "registry.json",
        runtime_root=workspace.parent / "runtime")
    assert code == 0, {key: packet.get(key) for key in ("error", "error_code", "error_detail", "reason", "reason_code")}
    first_read = shlex.split(packet["first_read_command"])
    assert int(first_read[first_read.index("--max-page-output-bytes") + 1]) == 10000
    bulk_read = shlex.split(packet["recovery"]["command"])
    assert int(bulk_read[bulk_read.index("--max-page-output-bytes") + 1]) == 64000
    recovery = context._state(lifecycle)["recovery"]
    assert Path(recovery["path"]).name == "required-context.json"
    required = json.loads(Path(recovery["path"]).read_bytes())
    source = next(row for row in required["interaction_contract"]["agent_channel"]["work_context"]["sources"]
        if row["source"] == "goal_acceptance")
    outcomes = source["content"]["goal_acceptance_contract"]["outcome_requirements"]["outcomes"]
    shown = next(outcome for outcome in outcomes if outcome["id"] == "export")
    assert [row["description"] for row in shown["requirements"]] == [row["description"] for row in original["requirements"]]
    assert "sources" not in shown and "on demand" in source["reason"]
    details = required["context_details"]
    code, page = run("quota", "context-read", "--capture-file", details["path"],
        "--capture-sha256", details["sha256"], "--select", shown["supporting_material_pointer"] + "/sources",
        "--page-bytes", "16000", "--max-page-output-bytes", "20000")
    assert code == 0 and page["eof"], page
    recovered = json.loads(page["content"])["selections"][0]["value"]
    assert recovered == sources
    code, initial = run("quota", "context-read", "--capture-file", recovery["path"],
        "--capture-sha256", recovery["sha256"], "--initial-read",
        "--page-bytes", "64000", "--max-page-output-bytes", "64000")
    assert code == 0 and initial["eof"], initial.get("reason")
    selections = {row["pointer"]: row["value"] for row in json.loads(initial["content"])["selections"]}
    shown_address = shown["supporting_material_pointer"]
    assert selections.get(shown_address) == shown or selections.get(shown_address + "/id") == "export"
    id_address, = (address for address, value in selections.items() if address.endswith("/id") and value == "archive")
    original_address = id_address.removesuffix("/id")
    alias_address = original_address + "/supporting_material_pointer"
    assert alias_address not in selections
    assert "remove /id" in selections["/context_details/instruction"]
    archived = next(outcome for outcome in outcomes if outcome["id"] == "archive")
    assert original_address == archived["supporting_material_pointer"]
    code, evidence = run("quota", "context-read", "--capture-file", details["path"],
        "--capture-sha256", details["sha256"], "--select", original_address + "/sources",
        "--page-bytes", "16000", "--max-page-output-bytes", "20000")
    assert code == 0 and evidence["eof"], evidence
    assert json.loads(evidence["content"])["selections"][0]["value"] == [unrelated_source]
    assert "candidate" not in context._state(lifecycle)
    navigation = source["content"]["outcome_context"]
    assert navigation["coverage_complete"] is False
    assert "outcome_work_unavailable" in navigation["limitations"]
    _check_captured_turn_sources(run, tmp_path, outcomes, unrelated, plan, navigation, constraints)
    assert cli("inspect")[1] == before, "presentation must not rewrite canonical acceptance"


def _check_captured_turn_sources(run, tmp_path, expected, archived, plan, navigation, constraints):
    from loopx.control_plane.turn_driver.decision_capture import prepare_turn_decision_capture
    from loopx.control_plane.turn_driver.executor import build_loopx_turn_host_request
    from loopx.control_plane.turn_driver.host_candidate import extract_turn_authority, render_prompt
    from loopx.control_plane.turn_driver.session_context import managed_session_model_delivery

    captured = prepare_turn_decision_capture(copy.deepcopy(plan), journal_path=tmp_path / "turn" / "journal.json",
        decision=plan["work_contract"], existing_journal=False)
    request = build_loopx_turn_host_request(captured)
    authority = extract_turn_authority(request)
    model = authority["_model_input"]
    view = model["task_context"]
    work = view["interaction_contract"]["agent_channel"]["work_context"]
    assert "sources" in work, work.keys()
    selected = next(row for row in work["sources"] if row["source"] == "goal_acceptance")
    rows = selected["content"]["goal_acceptance_contract"]["outcome_requirements"]["outcomes"]
    assert rows == expected
    assert selected["content"]["outcome_context"] == navigation
    old = next(row for row in rows if row["id"] == "archive")
    assert "sources" not in old
    pointer = old["supporting_material_pointer"] + "/sources/0/summary"
    recipe = shlex.split(view["context_details"]["command_template"].replace("<pointer>", pointer))
    code, page = run(*recipe[recipe.index("quota"):])
    assert code == 0 and page["eof"] and page["sha256"] == model["detail_ref"]["captured_decision"]["sha256"]
    assert json.loads(page["content"])["selections"][0]["value"] == archived["source"]["summary"]

    def render(capture_id, epoch):
        return render_prompt(authority, deliver_model_input=managed_session_model_delivery(
            root=tmp_path / "continuity", host="codex", native_session="thread", session_id="managed",
            identity=authority["_work_identity"], policy={"type": "readOnly"}, capture_id=capture_id, epoch=epoch))

    def check_opening(shown):
        # The opening can reference its pointer list. Restore it from this
        # invocation's public reader before comparing every field.
        header, packet = shown.split("Turn request:\n", 1)
        original_header, original = render_prompt(authority).split("Turn request:\n", 1)
        assert header == original_header
        received = json.loads(packet)
        index = received["task_context"]["context_details"]["unread_context_index"]
        if "pointers_command" in index:
            args = shlex.split(index.pop("pointers_command"))
            pin = args[args.index("--capture-sha256") + 1]
            data = bytearray()
            while True:
                code, page = run(*args[args.index("quota"):])
                assert code == 0 and page["sha256"] == pin and page["offset"] == len(data)
                data.extend(page["content"].encode())
                if page["eof"]:
                    break
                args = shlex.split(page["next_command"])
            assert hashlib.sha256(data).hexdigest() == page["selection_sha256"]
            selection, = json.loads(data)["selections"]
            assert selection["pointer"] == "/request/task_context/context_details/unread_context_index/pointers"
            index["pointers"] = selection["value"]
        assert received == json.loads(original)

    cold = render("first", "before")
    check_opening(cold)
    for text in constraints:
        assert text in cold
    warm = render("second", "before")
    assert len(warm.encode()) < len(cold.encode()) / 2
    assert json.loads(warm.split("\n", 1)[1])["mode"] == "delta"
    check_opening(render("third", "after-compaction"))


def _choice_fixture(count=10):
    decision = payload()
    rows = decision["planning_horizon"]["core_goal"]["acceptance_contract"]["outcome_requirements"]["outcomes"]
    for index in range(1, count):
        row = copy.deepcopy(rows[0])
        rows.append({**row, "id": f"outcome-{index}", "todo_ids": [f"todo_{index}"]})
    decision["planning_horizon"]["core_goal"]["objective"] = "Complete the repairs."
    decision["action_portfolio"] = {"suggested_actions": [
        {"todo_id": "todo_work", "text": "Verify current report."},
        {"todo_id": "todo_9", "text": "Retained attempt."},
    ]}
    decision["active_state_next_action"] = "Check the latest evidence."
    return decision


def _choice_payload(root, decision, host="codex-app-server", *, local_member=None):
    from loopx.cli_commands.context_machine import OpeningRetention
    from loopx.cli_commands.turn_action_selection import _choice_prompt

    args = argparse.Namespace(goal_id=decision["goal_id"], agent_id="agent", turn_instance_id="choice", host=host)
    ids = ("todo_work", "todo_8") if host != "codex-cli" else ()
    if local_member is None:
        local_member = host == "codex-app-server"
    prompt = _choice_prompt(args, decision, root / "registry.json", root, None, automatic_ids=ids,
                            opening=OpeningRetention() if local_member else None)
    return json.loads(prompt.split("\n", 1)[1])


@pytest.mark.parametrize("host", ["codex-app-server", "codex-cli", "oar"])
def test_turn_choice_shares_progressive_requirements_and_exact_filtered_readback(tmp_path, monkeypatch, host):
    monkeypatch.setenv("LOOPX_CONTEXT_DELIVERY", "off")
    decision = _choice_fixture(count=40)
    before = copy.deepcopy(decision)
    inline = _choice_payload(tmp_path, decision, host, local_member=host == "codex-app-server")
    assert not (tmp_path / "context-delivery").exists()
    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY")
    view = _choice_payload(tmp_path, decision, host, local_member=host == "codex-app-server")
    assert decision == before
    assert len(json.dumps(inline, separators=(",", ":")).encode()) > 185000
    assert len(json.dumps(view).encode()) < 64000
    assert len(json.dumps(view)) < len(json.dumps(inline)) // 2
    assert {k: view[k] for k in inline if k != "planning_horizon"} == {
        k: v for k, v in inline.items() if k != "planning_horizon"}
    assert view["planning_horizon"]["core_goal"]["objective"] == "Complete the repairs."
    rows = view["planning_horizon"]["core_goal"]["acceptance_contract"]["outcome_requirements"]["outcomes"]
    if host != "codex-cli":
        assert view["automatic_todo_ids"] == ["todo_work", "todo_8"]
        assert [row["todo_id"] for row in view["action_portfolio"]["suggested_actions"]] == ["todo_work"]
        assert "requirements" not in rows[9]
    for index in (0, 8 if host != "codex-cli" else 9):
        requirement = rows[index]["requirements"][0]
        assert requirement["description"] == "Preserve this final requirement."
        assert requirement["agent_review"]["conclusion"] == "unmet"
    assert "requirements" not in rows[4]
    detail = view["context_details"]
    capture = Path(detail["path"])
    assert capture.parent.parent == tmp_path.resolve() / "context-delivery"
    assert json.loads(capture.read_bytes()) == {"ok": True, **inline}
    assert not (capture.stat().st_mode & 0o077)
    assert detail["sha256"] == hashlib.sha256(capture.read_bytes()).hexdigest()
    assert "<pointer>" in shlex.split(detail["command_template"])
    request = argparse.Namespace(capture_file=detail["path"], capture_sha256=detail["sha256"],
        select=[rows[4]["supporting_material_pointer"]], offset=0,
        page_bytes=16000, max_page_output_bytes=20000, format="json")
    page = read_context_capture(request)
    assert page["ok"] and page["eof"]
    restored = json.loads(page["content"])["selections"][0]["value"]
    assert restored == before["planning_horizon"]["core_goal"]["acceptance_contract"]["outcome_requirements"]["outcomes"][4]
    assert not list(tmp_path.rglob("*journal*"))


def test_choice_keeps_full_view_when_transport_is_unavailable_or_unnecessary(tmp_path, monkeypatch):
    from loopx.control_plane.quota import turn_envelope

    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY", raising=False)
    small = payload()
    assert _choice_payload(tmp_path, small)["planning_horizon"] == small["planning_horizon"]
    large = _choice_fixture()
    # OAR supports local pointers without a member selector. Exercise a
    # selector that has no local reader for the inline-only path.
    assert _choice_payload(tmp_path, large, local_member=False)["planning_horizon"] == large["planning_horizon"]
    assert not (tmp_path / "context-delivery").exists()
    monkeypatch.setenv("LOOPX_CONTEXT_DELIVERY", "off")
    inline = _choice_payload(tmp_path, large)
    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY")
    unavailable = tmp_path / "context-delivery"
    unavailable.write_text("unavailable")
    assert _choice_payload(tmp_path, large) == inline
    assert unavailable.read_text() == "unavailable"
    unavailable.unlink()

    def offline(*args, **kwargs):
        raise RuntimeError("unavailable")

    monkeypatch.setattr(turn_envelope, "prepare_progressive_context", offline)
    assert _choice_payload(tmp_path, large) == inline


def test_automatic_choice_indexes_only_unrelated_peer_history(tmp_path, monkeypatch):
    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY", raising=False)
    decision = _choice_fixture(count=40)

    def declaration(document):
        return document["planning_horizon"]["core_goal"]["acceptance_contract"]["outcome_requirements"]

    source = declaration(decision)
    rows = source["outcomes"]
    for row in rows:
        row["owner_agent_id"] = "peer"
        row["work"] = [{"todo_id": row["todo_ids"][0], "status": "completed"}]
    rows[1]["owner_agent_id"] = "agent"
    rows[2]["declaration_owner_agent_id"] = "agent"
    rows[3]["work"][0]["todo_id"] = "todo_work"
    rows[5]["work"][0]["extra"] = "Unknown context"
    rows[6]["todo_ids"] = []
    rows[7]["owner_registration_missing"] = True
    rows[10]["id"] = rows[9]["id"]
    gap = dict(kind="goal_outcome_uncovered", source="goal_acceptance_contract", agent_id="peer",
               outcome_id=rows[4]["id"], requirement_ids=["last"], frontier_revision="r1",
               replan_trigger_summary="Waiting.", acceptance_summary="Outcome remains open.",
               vision_todo_ids=[], resolution_hint="Check conditions before resuming.")
    source["acceptance_gaps"] = [gap, dict(gap, outcome_id=rows[8]["id"]),
        dict(gap, vision_todo_ids=["todo_work"]), dict(gap, agent_id="agent"), dict(gap, extra="Unknown")]

    view = _choice_payload(tmp_path, decision)
    projected = declaration(view)
    index = projected["outcomes"][4]
    assert index["summary_only"] and index["todo_count"] == 1
    assert index["id"] == rows[4]["id"] and index["owner_agent_id"] == "peer"
    assert "work" not in index and "todo_ids" not in index
    for i in (0, 8):  # Eligible, even outside the suggestions.
        assert projected["outcomes"][i]["requirements"][0]["status"] == "unverified"
    for i in (1, 2, 3, 5, 6, 7, 9, 10):
        assert projected["outcomes"][i]["work"] == rows[i]["work"]
    gap_index = projected["acceptance_gaps"][0]
    assert gap_index["outcome_id"] == index["id"] and "resolution_hint" not in gap_index
    assert projected["acceptance_gaps"][1:] == source["acceptance_gaps"][1:]
    detail = view["context_details"]
    pointers = [item["supporting_material_pointer"] for item in (index, gap_index)]
    assert set(pointers) <= set(detail["unread_context_index"]["pointers"])
    page = read_context_capture(argparse.Namespace(capture_file=detail["path"], capture_sha256=detail["sha256"],
        select=pointers, offset=0, page_bytes=16000, max_page_output_bytes=20000, format="json"))
    assert page["ok"] and page["eof"]
    restored = {item["pointer"]: item["value"] for item in json.loads(page["content"])["selections"]}
    assert restored == {pointers[0]: rows[4], pointers[1]: gap}
    discovery = declaration(_choice_payload(tmp_path, decision, host="codex-cli"))
    assert discovery["outcomes"][4]["work"] == rows[4]["work"]
    assert discovery["acceptance_gaps"] == source["acceptance_gaps"]
