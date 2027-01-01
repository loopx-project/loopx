"""Current requirements stay usable independently of native Delta continuity."""
from argparse import Namespace
from copy import deepcopy
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

import pytest

from loopx.cli_commands.quota_capture import read_context_capture
from loopx.control_plane.turn_driver import codex_context as native, native_context_profile as profile_owner
from loopx.control_plane.turn_driver.decision_capture import read_context_read_reference, write_context_read_reference
from test_codex_context_lifecycle import setup, project, deliver, read_pages
from test_goal_acceptance_cli import acceptance_goal as acceptance_goal
from test_progressive_native_context import payload, outcome


def required_document(packet):
    _, reference = read_context_read_reference(packet["recovery"]["reference_file"])
    return json.loads(Path(reference["path"]).read_bytes())


def pi_decision(packet, *, probe=False):
    """Run the shipped Pi probe reader against a real CLI response."""
    reader = """
        import {readFileSync} from "node:fs";
        import {resolveQuotaDecisionEnvelope} from "./loopx/hosts/pi/pi-goal-loop-runtime.mjs";
        const {packet, probe} = JSON.parse(readFileSync(0, "utf8"));
        const result = await resolveQuotaDecisionEnvelope(packet,
            probe ? {goalId: "goal-acceptance", agentId: "agent-a"} : undefined);
        process.stdout.write(JSON.stringify(result));
    """
    result = subprocess.run(["node", "--input-type=module", "-e", reader],
        input=json.dumps({"packet": packet, "probe": probe}),
        cwd=Path(__file__).resolve().parents[2], capture_output=True, text=True, check=True, timeout=15)
    return json.loads(result.stdout)


def selected_pages(reference, pointer, *, page_bytes=1024):
    reference_file = write_context_read_reference(Path(reference["path"]), reference["sha256"])
    request = Namespace(format="json", reference_file=str(reference_file), select=[pointer],
        offset=0, page_bytes=page_bytes, max_page_output_bytes=6000)
    pages = []
    while True:
        page = read_context_capture(request)
        assert page["ok"], page
        pages.append(page)
        if page["eof"]:
            return pages
        request.reference_file = page["reference_file"]
        request.select = None
        request.offset = page["next_offset"]


@pytest.mark.parametrize("profile", [None, "generic_cli", "trae_app", "antigravity_app", "codex_app_heartbeat"])
def test_progressive_activation_does_not_require_native_continuity(profile):
    result = profile_owner.context_delivery_activation("auto", runtime_profile=profile, delta_delivery="off")
    assert result["progressive_enabled"] is True
    assert result["enabled"] is False
    assert result["scenario"] is None
    if profile in (None, "generic_cli", "trae_app", "antigravity_app"):
        assert profile_owner.context_delivery_activation("auto", runtime_profile=profile)["enabled"] is False
    else:
        assert profile_owner.context_delivery_activation("auto", runtime_profile=profile)["enabled"] is True
    assert profile_owner.context_delivery_activation("off", runtime_profile=profile)["progressive_enabled"] is False


def test_file_activation_needs_no_codex_hook_import():
    script = """
import sys
sys.modules["loopx.control_plane.turn_driver.codex_context"] = None
from loopx.cli_commands.quota_capture import native_context_activation
from argparse import Namespace
def select(profile, setting):
    return native_context_activation(Namespace(quota_command="should-run", runtime_profile=profile,
                                               context_delivery=setting))
assert select("antigravity_app", "on")["captured_file_host"] == "antigravity-app"
assert select("generic_cli", "auto")["enabled"] is False
"""
    subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[2],
                   check=True, timeout=15)


def test_antigravity_explicit_context_delivery_uses_a_file_session():
    result = profile_owner.context_delivery_activation("on", runtime_profile="antigravity_app")
    assert result["enabled"] is True
    assert result["captured_file_host"] == "antigravity-app"
    assert profile_owner.context_delivery_activation(
        "on", runtime_profile="antigravity_app", delta_delivery="off",
    )["enabled"] is False
    assert profile_owner.context_delivery_activation(
        "auto", runtime_profile="antigravity_app", codex_machine_preference=True,
    )["enabled"] is False


@pytest.mark.parametrize("missing", ["session_identity_binding", "local_file_pointer_read", "delta_captured_file"])
def test_file_delivery_requires_each_builtin_capability(monkeypatch, missing):
    from dataclasses import replace
    from loopx.hosts import capabilities

    descriptor = capabilities.get_builtin_host_capabilities("antigravity-app")
    partial = replace(descriptor, supported_capabilities=tuple(
        flag for flag in descriptor.supported_capabilities if flag != missing))
    monkeypatch.setattr(capabilities, "get_builtin_host_capabilities", lambda _host: partial)
    with pytest.raises(ValueError, match="supported declared run mode"):
        profile_owner.context_delivery_activation("on", runtime_profile="antigravity_app")


def test_display_override_cannot_enable_trae_file_delivery(monkeypatch):
    from dataclasses import replace
    from loopx.hosts import capabilities

    registry = capabilities.HostCapabilitiesRegistry()
    descriptor = capabilities.get_builtin_host_capabilities("trae-app")
    override = replace(descriptor, supported_capabilities=(
        "local_file_pointer_read", "session_identity_binding", "delta_captured_file"))
    registry.register(override)
    monkeypatch.setattr(capabilities, "DEFAULT_HOST_CAPABILITIES_REGISTRY", registry)
    assert capabilities.get_host_capabilities("trae_app") is override
    with pytest.raises(ValueError, match="supported declared run mode"):
        profile_owner.context_delivery_activation("on", runtime_profile="trae_app")


@pytest.mark.skipif(os.name != "posix", reason="private context capture requires POSIX file ownership")
def test_antigravity_goal_reads_and_reuses_a_capture_without_hooks(acceptance_goal, tmp_path, monkeypatch, record_property):
    import fcntl

    from loopx import paths
    from loopx.control_plane.quota.turn_envelope import restore_context_delivery
    from tests.source_cli import run_source_cli

    fake_home = tmp_path / "isolated-home"
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))
    monkeypatch.setattr(paths, "DEFAULT_RUNTIME_ROOT", fake_home / ".loopx")
    monkeypatch.setattr(paths, "LEGACY_RUNTIME_ROOT", fake_home / ".codex" / "loopx")

    project, document, cli, _ = acceptance_goal
    source_registry = project.parent / "registry.json"
    runtime = project.parent / "runtime"
    capture_root = project.parent / "captures"
    capture_root.mkdir(mode=0o700)
    requirement = ("Keep the existing export authorization and the original validation plan. " * 12).strip()
    document.write_text(json.dumps({
        "outcome_id": "antigravity-continuation", "objective": "Continue the export.",
        "owner_agent_id": "agent-a", "todo_ids": ["todo_export"],
        "source": {"ref": "fixture:goal-continuation", "summary": "Exercise unchanged requirements across Turns."},
        "requirements": [{"id": f"checkpoint-{i}", "description": f"{i}. {requirement}"} for i in range(32)],
    }))
    code, result = cli("refine", "--agent-id", "agent-a", "--document", str(document),
        "--expected-provider-revision", cli("inspect")[1]["provider_revision"],
        "--operation-id", "antigravity-continuation-fixture", "--execute")
    assert code == 0, result
    subprocess.run(["git", "init", "--quiet", str(project.parent)], check=True, capture_output=True)
    registry = project / ".loopx" / "registry.json"
    registry.parent.mkdir(exist_ok=True)
    registry.write_bytes(source_registry.read_bytes())
    monkeypatch.delenv("LOOPX_REGISTRY", raising=False)
    monkeypatch.delenv("LOOPX_RUNTIME_ROOT", raising=False)
    for root in (paths.DEFAULT_RUNTIME_ROOT, paths.LEGACY_RUNTIME_ROOT):
        destination = paths.global_registry_path(root)
        assert destination.resolve().is_relative_to(tmp_path.resolve())
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text('{"goals": []}', encoding="utf-8")
    monkeypatch.setenv("LOOPX_PYTHON", sys.executable)
    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY", raising=False)
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", "conversation-one")
    monkeypatch.setenv("CODEX_THREAD_ID", "unrelated-codex-conversation")
    prefix = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]
    route = ["--goal-id", "goal-acceptance", "--agent-id", "agent-a", "--antigravity_app"]
    transport = ["--context-delivery", "on", "--decision-output-root", str(capture_root)]

    def invoke(*arguments, global_args=prefix):
        response = run_source_cli([*global_args, *arguments], cwd=project, check=False, timeout=45)
        result = json.loads(response.stdout)
        assert response.returncode == 0 and result["ok"] is True, result
        return result

    def guard(turn, *options):
        return invoke("quota", "should-run", *route, *transport, "--turn-instance-id", turn, *options)

    def read(command, *, output_limit=10000):
        parts, offset = [], 0
        while True:
            response = subprocess.run(shlex.split(command), cwd=project, check=True,
                capture_output=True, encoding="utf-8", timeout=12)
            assert len(response.stdout.encode()) <= output_limit
            page = json.loads(response.stdout)
            assert page["ok"] and page["offset"] == offset
            parts.append(page["content"])
            if page["eof"]:
                content = "".join(parts)
                assert len(content.encode()) == page["total_bytes"]
                return json.loads(content)
            offset, command = page["next_offset"], page["next_command"]

    # The shell output limit also applies to stateless reads. Disabling Delta
    # must not require a conversation cursor or admit a work Turn.
    stateless = invoke("quota", "should-run", *route, "--context-delivery", "auto", "--delta-delivery", "off")
    stateless_current = read(stateless["recovery"]["command"])
    assert stateless_current["goal_id"] == "goal-acceptance"
    assert "heartbeat_receipt" not in stateless_current
    assert "baseline_reference" not in stateless

    bootstrap = invoke("bootstrap-command-pack", "--project", str(project),
        "--host-surface", "antigravity-app", "--goal-id", "goal-acceptance",
        "--agent-id", "agent-a", global_args=["--format", "json"])
    activation = shlex.split(bootstrap["host_loop_activation"]["activation_input_command"])[1:]
    assert registry == Path(bootstrap["project_connection"]["registry"])
    command_index = activation.index("heartbeat-prompt")
    prompt = invoke(*activation[command_index:], *transport, "--turn-instance-id", "capture-first",
        global_args=activation[:command_index])
    assert "--context-delivery on" in prompt["task_body"]
    assert "--decision-output-root" in prompt["task_body"]
    assert "--codex-context-" not in prompt["task_body"]
    emitted_guard = shlex.split(next(line for line in prompt["task_body"].splitlines()
        if " quota should-run " in line and "--context-delivery on" in line))
    assert str(registry) in emitted_guard
    turn_arg = emitted_guard.index("--turn-instance-id") + 1
    assert emitted_guard[turn_arg] == "${LOOPX_TURN:?}"
    emitted_guard[turn_arg] = "capture-first"
    quota_index = emitted_guard.index("quota")
    first = invoke(*emitted_guard[quota_index:], global_args=emitted_guard[1:quota_index])
    assert first["mode"] == "full"
    assert first["first_read_command"].endswith("--max-page-output-bytes 10000")
    from tests.control_plane.codex_checkpoint_fixture import selected_context_rows

    opening = read(first["first_read_command"])
    assert opening["schema_version"] == "context_capture_selection_v2"
    assert "pointer_prefixes" in first["instruction"]
    values = {row["pointer"]: row["value"] for row in selected_context_rows(json.dumps(opening))}
    assert values["/heartbeat_receipt"]["turn_instance_id"] == "capture-first"
    second = guard("capture-next")
    assert second["mode"] == "delta" and second["continuity_basis"] == "captured_file", second
    assert second["baseline_reference"]["reference_file"] == first["recovery"]["reference_file"]

    # An active writer lock cannot interfere with reading either immutable file.
    (lock_file,) = capture_root.glob("*/lock")
    cursor = json.loads((lock_file.parent / "session.json").read_text())
    assert "execution_preparation" not in cursor["recovery"]
    assert "candidate" not in cursor
    with lock_file.open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        previous = read(second["baseline_reference"]["command"])
        delivery = read(second["command"])
        current = read(second["recovery"]["command"])
    assert "capture-first" == previous["heartbeat_receipt"]["turn_instance_id"]
    assert "capture-next" == current["heartbeat_receipt"]["turn_instance_id"]
    assert delivery["target"]["session_id"] == "conversation-one"
    # Feed the same file transport to the Pi reader. It must observe the
    # current decision, without reconstructing a delta or probing quota again.
    assert pi_decision(first) == previous
    assert pi_decision(second) == current
    with pytest.raises(subprocess.CalledProcessError) as admitted:
        pi_decision(second, probe=True)
    assert "does not match the Pi probe" in admitted.value.stderr
    with pytest.raises(subprocess.CalledProcessError) as wrong:
        pi_decision({**second, "recovery": second["baseline_reference"]})
    assert "recovery mismatch" in wrong.value.stderr
    assert requirement in json.dumps(current)
    detail = second["recovery"]["command"] + " --select /goal_id"
    assert read(detail)["selections"] == [{"pointer": "/goal_id", "value": "goal-acceptance"}]

    for key in ("recovery", "baseline_reference"):
        _, published_reference = read_context_read_reference(second[key]["reference_file"])
        assert delivery[key]["path"] == published_reference["path"]
        assert delivery[key]["sha256"] == published_reference["sha256"]
        assert "command" not in delivery[key]
        assert "instruction" not in delivery[key]
        assert second[key]["command"]

    def full(target, source):
        return {"schema_version": "context_delivery_v1", "mode": "full",
            "target": target, "context": source, "ancestry": 0}

    restored = restore_context_delivery(delivery, baseline=full(delivery["base"], previous),
        current=full(delivery["target"], current))
    assert restored["mode"] == "delta" and restored["context"] == current

    _, reference = read_context_read_reference(second["recovery"]["reference_file"])
    baseline_path = Path(reference["path"])
    full_bytes = baseline_path.stat().st_size
    delta_bytes = second["total_bytes"]
    record_property("warm_full_bytes", full_bytes)
    record_property("warm_delta_bytes", delta_bytes)
    assert delta_bytes * 10 <= full_bytes * 3, (delta_bytes, full_bytes)
    baseline_path.unlink()  # The prior capture has aged out of the cursor.
    expired = guard("capture-expired")
    assert expired["mode"] == "full" and "baseline_reference" not in expired
    assert read(expired["command"])["heartbeat_receipt"]["turn_instance_id"] == "capture-expired"

    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", "conversation-two")
    switched = guard("capture-switch")
    assert switched["mode"] == "full" and "baseline_reference" not in switched
    assert read(switched["command"])["heartbeat_receipt"]["turn_instance_id"] == "capture-switch"
    monkeypatch.delenv("ANTIGRAVITY_CONVERSATION_ID")
    missing = guard("capture-missing", "--max-page-output-bytes", "7000")
    assert missing["mode"] == "full" and "baseline_reference" not in missing
    assert read(missing["command"], output_limit=7000)["heartbeat_receipt"]["turn_instance_id"] == "capture-missing"
    detail = missing["recovery"]["command"] + " --select /goal_id"
    assert shlex.split(missing["recovery"]["command"])[-2:] == ["--max-page-output-bytes", "7000"]
    assert read(detail, output_limit=7000)["selections"][0]["value"] == "goal-acceptance"


@pytest.mark.skipif(os.name != "posix", reason="private context capture requires POSIX file ownership")
def test_antigravity_progressive_auto_selection_command_reentry_succeeds(acceptance_goal, tmp_path, monkeypatch):
    from loopx import paths
    from tests.source_cli import run_source_cli

    fake_home = tmp_path / "isolated-home"
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))
    monkeypatch.setattr(paths, "DEFAULT_RUNTIME_ROOT", fake_home / ".loopx")
    monkeypatch.setattr(paths, "LEGACY_RUNTIME_ROOT", fake_home / ".codex" / "loopx")

    project, _, _, _ = acceptance_goal
    registry = project.parent / "registry.json"
    runtime = project.parent / "runtime"
    capture_root = project.parent / "captures"
    capture_root.mkdir(mode=0o700)
    monkeypatch.delenv("LOOPX_REGISTRY", raising=False)
    monkeypatch.delenv("LOOPX_RUNTIME_ROOT", raising=False)
    for root in (paths.DEFAULT_RUNTIME_ROOT, paths.LEGACY_RUNTIME_ROOT):
        destination = paths.global_registry_path(root)
        assert destination.resolve().is_relative_to(tmp_path.resolve())
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text('{"goals": []}', encoding="utf-8")
    monkeypatch.setenv("LOOPX_PYTHON", sys.executable)
    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY", raising=False)
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", "conversation-selection")

    prefix = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]
    added = run_source_cli(
        [
            *prefix, "todo", "add", "--goal-id", "goal-acceptance", "--role", "agent",
            "--claimed-by", "agent-a",
            "--action-kind", "verify", "--text", "Verify export artifact",
        ],
        cwd=project, check=False, timeout=30,
    )
    assert added.returncode == 0, added.stdout or added.stderr

    def read(command, *, output_limit=10000):
        parts, offset = [], 0
        while True:
            response = subprocess.run(
                shlex.split(command), cwd=project, check=True,
                capture_output=True, encoding="utf-8", timeout=12,
            )
            assert len(response.stdout.encode()) <= output_limit
            page = json.loads(response.stdout)
            assert page["ok"] and page["offset"] == offset
            parts.append(page["content"])
            if page["eof"]:
                content = "".join(parts)
                assert len(content.encode()) == page["total_bytes"]
                return json.loads(content)
            offset, command = page["next_offset"], page["next_command"]

    initial_resp = run_source_cli(
        [
            *prefix, "quota", "should-run", "--goal-id", "goal-acceptance", "--agent-id", "agent-a",
            "--antigravity_app", "--turn-instance-id", "progressive-auto-turn",
            "--decision-output-root", str(capture_root), "--context-delivery", "auto",
        ],
        cwd=project, check=False, timeout=45,
    )
    assert initial_resp.returncode == 0, initial_resp.stdout or initial_resp.stderr
    initial = json.loads(initial_resp.stdout)
    assert initial["ok"] is True, initial
    assert initial["first_read_command"].endswith("--max-page-output-bytes 10000")
    assert initial["recovery"]["command"].endswith("--max-page-output-bytes 10000")

    initial_doc = read(initial["recovery"]["command"])
    selection_cmd = initial_doc["interaction_contract"]["cli_channel"]["selection_command"]
    assert "--max-page-output-bytes" not in shlex.split(selection_cmd["command_args_template"])

    reentry_argv = shlex.split(
        f"{selection_cmd['route_prefix']} "
        f"{selection_cmd['command_args_template'].replace('{todo_id}', 'todo_export')}"
    )
    reentry_resp = subprocess.run(
        reentry_argv, cwd=project, check=False, capture_output=True, encoding="utf-8", timeout=45,
    )
    assert reentry_resp.returncode == 0, reentry_resp.stdout or reentry_resp.stderr
    reentry = json.loads(reentry_resp.stdout)
    assert reentry["ok"] is True, reentry
    assert reentry["first_read_command"].endswith("--max-page-output-bytes 10000")
    assert reentry["recovery"]["command"].endswith("--max-page-output-bytes 10000")
    reentry_doc = read(reentry["recovery"]["command"])
    assert reentry_doc["heartbeat_receipt"]["settlement_identity"]["todo_id"] == "todo_export"
    assert reentry_doc["interaction_contract"]["cli_channel"]["settlement_plan"]["identity"]["todo_id"] == "todo_export"


@pytest.mark.parametrize("host", [(), ("--runtime-profile", "generic_cli"), ("--trae_app",), ("--antigravity_app",)])
def test_generic_read_only_cli_defaults_progressive_without_admitting_a_turn(acceptance_goal, host):
    import os
    import sys

    from tests.source_cli import run_source_cli

    workspace, document, cli, _ = acceptance_goal
    registry, runtime = workspace.parent / "registry.json", workspace.parent / "runtime"
    environment = {**os.environ, "LOOPX_PYTHON": sys.executable}
    environment.pop("LOOPX_CONTEXT_DELIVERY", None)

    def guard(*arguments):
        # The generic acceptance fixture runs machine-facing raw CLI reads.
        # This case exercises the omitted model-facing option instead.
        response = run_source_cli(["--registry", str(registry), "--runtime-root", str(runtime),
            "--format", "json", *arguments], env=environment, check=False, timeout=30)
        return response.returncode, json.loads(response.stdout)

    for i in range(8):
        document.write_text(json.dumps({"outcome_id": "export", "owner_agent_id": "agent-a",
            "todo_ids": ["todo_export"], "objective": "Deliver the export.",
            "requirements": [{"id": "tail", "description": "Stop before publication."}],
            "source": {"ref": f"source:{i}", "summary": ("Prior supporting observation. " * 16).strip()}}))
        code, result = cli("refine", "--agent-id", "agent-a", "--document", str(document),
            "--expected-provider-revision", cli("inspect")[1]["provider_revision"],
            "--operation-id", f"observation-{i}", "--execute")
        assert code == 0, result
    before = cli("inspect")[1]
    args = ("quota", "should-run", "--goal-id", "goal-acceptance", "--agent-id", "agent-a", *host)
    code, packet = guard(*args)
    assert code == 0, packet
    required = required_document(packet)
    if host == ("--runtime-profile", "generic_cli"):
        assert pi_decision(packet, probe=True) == required
        # Probe with the installed extension's arguments, including scheduler
        # details. Only the test registry and runtime come from the fixture.
        script = """
            import {buildQuotaArgs} from "./loopx/hosts/pi/pi-goal-loop-runtime.mjs";
            console.log(JSON.stringify(buildQuotaArgs({goalId: "goal-acceptance", agentId: "agent-a"})));
        """
        command = subprocess.run(["node", "--input-type=module", "-e", script], check=True,
            cwd=Path(__file__).resolve().parents[2], timeout=15, text=True, capture_output=True)
        response = run_source_cli(["--registry", str(registry), "--runtime-root", str(runtime),
            *json.loads(command.stdout)], env=environment, check=False, timeout=30)
        assert response.returncode == 0
        probe = pi_decision(json.loads(response.stdout), probe=True)
        assert probe["goal_id"] == "goal-acceptance" and probe["agent_identity"]["agent_id"] == "agent-a"
        assert "heartbeat_receipt" not in probe and "scheduler_hint" in probe
    assert "heartbeat_receipt" not in required, "plain observation must not invent a work Turn"
    assert "target" not in packet, "stateless presentation must not invent native continuity"
    assert "context_details" in required
    details = required["context_details"]
    assert details["source_path"] == details["path"]
    source = json.loads(Path(details["source_path"]).read_bytes())
    assert "Stop before publication." in json.dumps(required)
    assert "Prior supporting observation" not in json.dumps(required)
    assert "Prior supporting observation" in json.dumps(source)
    code, off = guard(*args, "--context-delivery", "off")
    assert code == 0 and "context_details" not in off and "reference_file" not in off
    assert "Prior supporting observation" in json.dumps(off)
    assert cli("inspect")[1] == before, "presentation must not mutate acceptance or its provider revision"


def test_observed_selected_reads_survive_delta_but_not_change_or_compaction(tmp_path, monkeypatch):
    event = setup(tmp_path, monkeypatch)
    original = payload()
    _, first = project(tmp_path, payload=original)
    supporting = outcome(first["context"])["supporting_material_pointer"] + "/sources"
    pages = selected_pages(first["context"]["context_details"], supporting)
    assert len(pages) > 1
    deliver(tmp_path, event, pages[1:])
    assert supporting not in native._state(tmp_path).get("consumed_pointers", {}), "EOF alone is not full selection coverage"
    deliver(tmp_path, event, pages[:1])
    state = native._state(tmp_path)
    assert supporting in state["consumed_pointers"]
    assert supporting in state["confirmed_read_sections"]
    assert "candidate" not in state, "selection coverage is not native full-input retention"
    _, warm = project(tmp_path, "warm", payload=original)
    current = json.loads(Path(warm["recovery"]["path"]).read_bytes())
    assert warm["mode"] == "delta"
    assert supporting not in current["context_details"]["unread_context_index"]["pointers"]
    # The current full source always contains the previously unread review.
    source = json.loads(Path(current["context_details"]["source_path"]).read_bytes())
    assert outcome(source)["requirements"][0]["agent_review"]["note"].startswith("Previous failure")
    changed = deepcopy(original)
    outcome(changed)["sources"][0]["summary"] += " A new contrary observation."
    _, update = project(tmp_path, "changed", payload=changed)
    updated = json.loads(Path(update["recovery"]["path"]).read_bytes())
    assert supporting in updated["context_details"]["unread_context_index"]["pointers"]
    native.codex_context_hook(str(tmp_path), {**event, "hook_event_name": "PreCompact"})
    assert not native._state(tmp_path).get("consumed_pointers")
    _, fresh = project(tmp_path, "fresh", payload=original)
    assert fresh["mode"] == "full"
    assert supporting in fresh["context"]["context_details"]["unread_context_index"]["pointers"]


def test_damaged_or_forged_selected_delivery_never_acknowledges_a_section(tmp_path, monkeypatch):
    event = setup(tmp_path, monkeypatch)
    _, first = project(tmp_path, payload=payload())
    supporting = outcome(first["context"])["supporting_material_pointer"] + "/sources"
    pages = selected_pages(first["context"]["context_details"], supporting)
    broken = deepcopy(pages)
    broken[-1]["content"] = broken[-1]["content"][:-1] + "!"
    deliver(tmp_path, event, broken)
    assert supporting not in native._state(tmp_path).get("consumed_pointers", {})
    # Extra output fields cannot smuggle an observed-read assertion through a
    # legitimate full page's ordinary body verification.
    full = read_pages(tmp_path, first)
    forged = [{**page, "read_sections": {"/forged": "a" * 64},
        "source_sha256": native._state(tmp_path)["source_recovery"]["sha256"]} for page in full]
    deliver(tmp_path, event, forged)
    assert "/forged" not in native._state(tmp_path).get("consumed_pointers", {})
    assert supporting not in native._state(tmp_path).get("consumed_pointers", {}), "required input omits supporting material"
    deliver(tmp_path, event, pages)
    assert supporting in native._state(tmp_path)["consumed_pointers"]


@pytest.mark.parametrize("address", ["/numbers", "/numbers/0", "/object/0"])
def test_selected_read_observation_preserves_exact_source_number_identity(tmp_path, monkeypatch, address):
    event = setup(tmp_path, monkeypatch)
    source = payload()
    source["numbers"] = [1.0, -0.0, 2**60 + 1]
    source["object"] = {"0": 1.0}
    _, first = project(tmp_path, payload=source)
    deliver(tmp_path, event, selected_pages(first["context"]["context_details"], address))
    observed = native._state(tmp_path)["consumed_pointers"][address]
    changed = deepcopy(source)
    changed["numbers"][0] = changed["object"]["0"] = 1
    _, second = project(tmp_path, "second", payload=changed)
    deliver(tmp_path, event, selected_pages(second["context"]["context_details"], address))
    assert native._state(tmp_path)["consumed_pointers"][address] != observed


def test_default_progressive_does_not_admit_conflicting_host_declarations(acceptance_goal):
    _, _, cli, run = acceptance_goal
    before = cli("inspect")[1]
    code, rejected = run("quota", "should-run", "--goal-id", "goal-acceptance", "--agent-id", "agent-a",
        "--codex-app", "--runtime-profile", "generic_cli")
    assert code != 0 and rejected["ok"] is False
    assert "cannot be combined" in str(rejected)
    assert "heartbeat_receipt" not in rejected
    assert cli("inspect")[1] == before


def test_saved_context_progressive_recovery_keeps_original_turn_without_native_setup(tmp_path, monkeypatch):
    from loopx.cli import build_parser
    from loopx.cli_commands.quota_capture import handle_native_context_command
    from loopx.control_plane.turn_driver.decision_capture import write_decision_capture
    import hashlib

    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    original = {**payload(), "agent_identity": {"agent_id": "agent"},
        "heartbeat_receipt": {"turn_instance_id": "original-work"}}
    path = tmp_path / "captured.json"
    write_decision_capture(path, original)
    saved = path.read_bytes()
    args = build_parser().parse_args(["--format", "json", "quota", "context-project",
        "--goal-id", "fixture", "--agent-id", "agent", "--turn-instance-id", "original-work",
        "--capture-file", str(path), "--capture-sha256", hashlib.sha256(saved).hexdigest(),
        "--context-delivery", "auto", "--delta-delivery", "off"])
    result = []
    code = handle_native_context_command(args, print_payload=lambda value, *_: result.append(value))
    assert code == 0
    current = required_document(result[0])
    assert current["heartbeat_receipt"] == original["heartbeat_receipt"]
    assert "sources" not in outcome(current)
    assert path.read_bytes() == saved and not list(tmp_path.rglob("session.json"))


def test_heartbeat_keeps_layer_choices_in_the_generated_guard():
    from loopx.control_plane.heartbeat.builder import build_heartbeat_prompt

    for mode, delta in [("auto", "off"), ("off", "auto")]:
        prompt = build_heartbeat_prompt(goal_id="fixture", agent_id="agent", active_state=Path("state.md"),
            thin=True, context_delivery=mode, delta_delivery=delta)
        guard = prompt["quota_guard_command"]
        assert f"--context-delivery {mode}" in guard
        if delta == "off":
            assert "--delta-delivery off" in guard
