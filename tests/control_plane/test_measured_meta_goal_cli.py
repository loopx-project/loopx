"""A bound review promotes evidence for the current question and returns actual verification."""

import json
import shlex
import subprocess
import sys
from copy import deepcopy
from hashlib import sha256

import pytest

from canonical_authority_fixture import isolate_sqlite_runtime
from loopx.control_plane.turn_driver.codex_context import codex_context_hook
from loopx.control_plane.turn_driver.decision_capture import write_decision_capture
from research_comparison_fixture import vision
import test_quota_settlement_cli as fixture


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_yardstick_follows_question_and_settled_candidate(tmp_path, monkeypatch, provider):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    project, state, registry = fixture._write_fixture(tmp_path)
    config = json.loads(registry.read_text())
    goal = config["goals"][0]
    goal.update(status="active", explore_graph={"enabled": True})
    goal["quota"]["allowed_slots"] = 34
    goal.setdefault("execution_profile", {})["yardstick_enabled"] = True
    manifest = project / goal["state_file"]
    manifest.write_text(manifest.read_text().replace("status: active-read-only", "status: active", 1))
    registry.write_text(json.dumps(config))
    fixture._initialize_fixture_authority(project, state, provider=provider)
    g, a, todo = fixture.GOAL_ID, fixture.AGENT_ID, fixture.TODO_ID
    identity = ("--goal-id", g, "--agent-id", a, "--todo-id", todo)
    profile = dict(metric="peak RSS", unit="MiB", higher_is_better=False, comparison_scope="batch",
                   input_revision="batch-v2", evaluation_ref="evaluator:representative")
    basis = dict(authoritative=profile, acceptance_ref="acceptance:batch-memory",
                 verification=dict(evaluation_ref="evaluator:independent", threshold=100))
    criterion = "Peak RSS at most 100 MiB on the independent batch replay."
    definition = dict(todo_id=todo, objective="Which build fits the memory limit?", resolution_criterion=criterion,
                      measurement_basis=basis, evidence_refs=[])

    def cli(*args, expected=0):
        rc, packet = fixture._run_cli(registry, state, *args, cwd=project)
        assert rc == expected, packet.get("error") or packet.get("reason") or packet
        return packet

    def spend(packet):
        rc, receipt = fixture._run_generated_cli(packet["settlement_owed"]["command"], registry_path=registry, cwd=project)
        assert rc == 0, receipt

    def opening(turn, packet):
        capture = tmp_path / f"{turn}.json"
        digest = write_decision_capture(capture, packet)
        page = cli("quota", "context-read", "--capture-file", str(capture), "--capture-sha256", digest,
                   "--initial-read", "--page-bytes", "6200", "--max-page-output-bytes", "12000")
        return capture, page["content"]

    def check_native_comparison(capture, turn, show_comparison):
        journal = tmp_path / f"native-reader-{turn}"
        journal.mkdir(mode=0o700)
        with monkeypatch.context() as host:
            host.setenv("CODEX_THREAD_ID", "fixture-yardstick")
            codex_context_hook(str(journal), {"session_id": "fixture-yardstick", "cwd": str(project),
                "hook_event_name": "SessionStart", "source": "startup"})
            navigation = cli("quota", "context-project", "--codex-app", "--context-delivery", "on", *identity,
                "--codex-context-dir", str(journal), "--turn-instance-id", turn, "--capture-file", str(capture),
                "--capture-sha256", sha256(capture.read_bytes()).hexdigest(), "--max-page-output-bytes", "12000")
            completed = subprocess.run(shlex.split(navigation["first_read_command"]), cwd=project, capture_output=True, text=True)
            assert completed.returncode == 0, completed.stderr
            assert ("proxy_order_reversed" in completed.stdout) is show_comparison

    def review(turn):
        packet = fixture._bind_selected_replan_guard(registry, state, project, turn, goal_id=g, agent_id=a, todo_id=todo)
        capture, page = opening(turn, packet)
        view = cli("quota", "replan-view", "--decision-file", str(capture), "--source-hash",
                   packet["contract_binding"]["content_hash"], "--replan-stage", "review")
        return packet, view, page

    def save(turn, packet, meta, error=None, *, shared_ref=None):
        ctx = packet["autonomous_replan_obligation"]["replan_context"]
        stride = deepcopy(packet["replan_action_packet"]["stride_control"]["minimal_example"])
        stride["action"] = "verify"
        if meta is not None:
            stride["meta_goal"] = meta
        stride["next_probe"].update(scope="Replay the bounded batch.", adoption_criterion=criterion)
        ref = shared_ref or ((meta or {}).get("evidence_refs") or [ctx["evidence"][0]["evidence_ref"]])[0]
        authored = {**vision({"objective": "Qualify one build."}, ref), "stride_decision": stride, "todo_delta": [f"retain:{todo}"]}
        path = tmp_path / "vision.json"
        path.write_text(json.dumps(authored))
        saved = cli("refresh-state", *identity, "--turn-instance-id", turn, "--classification", "review",
                    "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
                    "--agent-vision-json", str(path), "--no-global-sync", "--suppress-external-sinks", expected=int(bool(error)))
        if error:
            assert error in saved["error"]
        else:
            assert saved["autonomous_replan_ack"]["semantic_delta"]["accepted"]
            spend(saved)

    def check_latest(packet, page, previous):
        record = packet["interaction_contract"]["agent_channel"]["work_context"]["stride_meta_goal"]
        assert criterion in page and record["question_ref"] in page
        latest = record.get("latest_verification")
        assert detail().get("latest_verification") == latest
        if previous is None:
            assert latest is None and "latest_verification" not in page
            return
        name, value = previous
        result = latest["verification_result"]
        assert result["result_ref"] == f"result:{name}" and result["value"] == value
        assert result["executed_method_id"] == "method:batch"
        assert result["result_ref"] in page and latest["evidence_ref"] in page
        exact = cli("history", "--goal-id", g, "--agent-id", a, "--evidence-ref", latest["evidence_ref"])["evidence"]
        assert exact["progress_observation"]["evidence_ids"] == [f"check:{name}"]

    def work(turn, attachment, expected_reversal=None, previous_result=None, *, passing=None, check_host=False):
        packet = cli("quota", "should-run", "--codex-app", *identity, "--turn-instance-id", turn)
        if expected_reversal is not None or previous_result is not None:
            assert packet["effective_action"] == "normal_run"
            capture, page = opening(turn, packet)
            check_latest(packet, page, previous_result)
            if passing is not None:
                work_context = packet["interaction_contract"]["agent_channel"]["work_context"]
                assert work_context["stride_meta_goal"]["current_passing_verification"] == passing
            if check_host:
                check_native_comparison(capture, turn, expected_reversal)
        if expected_reversal is not None:
            context = packet["interaction_contract"]["agent_channel"]["work_context"]
            graph = next(row["content"]["graph"] for row in context["sources"] if row.get("kind") == "explore_turn_context")
            [cue] = graph["work_yardsticks"]
            assert cue["todo_id"] == todo and cue["proxy_order_reversed"] is True
            assert ("proxy_order_reversed" in page) is expected_reversal
        path = tmp_path / "observation.json"
        path.write_text(json.dumps(dict(schema_version="explore_result_attachment_v0", status="confirmed",
            question=turn, applicability="Use the declared input and evaluator.", input_revision="batch-v2",
            observation="Recorded the bounded comparison.", interpretation="Apply the original limit.", **attachment)))
        saved = cli("refresh-state", *identity, "--turn-instance-id", turn, "--classification", "measured",
                    "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
                    "--delivery-boundary", "in_flight_continuation", "--progress-result-class", "advanced",
                    "--progress-surface-id", turn, "--progress-probe-kind", "bounded-check", "--progress-evidence-id",
                    f"check:{turn}", "--explore-result-json", str(path), "--no-global-sync", "--suppress-external-sinks")
        assert saved["explore_result_delivery"]["ok"]
        spend(saved)
        return saved["explore_result_delivery"]["finding_id"]

    def choice(turn, target, measured, previous=None, *, leader="candidate:one"):
        proxy = {**measured, "evaluation_ref": "evaluator:screen"}
        rows = [{**p, "candidate_ref": candidate, "value": value, "evidence_ref": f"pair:{turn}"}
                for p, scores in [(proxy, (4, 3)), (measured, (92, 119))]
                for candidate, value in zip((leader, "candidate:two"), scores, strict=True)]
        return work(turn, dict(measurements=rows, evidence_refs=[f"pair:{turn}"],
            work_yardstick_decision=dict(schema_version="work_yardstick_decision_v0", target=dict(
                summary="Choose a build", scope="batch", acceptance_ref=target), authoritative=measured, proxy=proxy,
                prior_finding_id=previous, counterevidence_refs=[], next_action=dict(method_id="method:replay",
                    reason="Confirm on independent input.", cost_bound="One bounded replay."))))

    def build_file(build):
        # The executable identifies the candidate. Repeat runs can observe different samples.
        candidate = tmp_path / f"{build}.py"
        candidate.write_text(f"# Synthetic build {build}\nimport json, sys\n"
                             "print(max(json.loads(line)['rss_mib'] for line in sys.stdin))\n")
        return candidate

    def verified(turn, question_ref, samples, *, build=None, expected_reversal=None, previous_result=None,
                 passing=None, check_host=False):
        candidate = build_file(build or turn)
        replay = subprocess.run([sys.executable, str(candidate)],
            input="\n".join(json.dumps({"rss_mib": n}) for n in samples), text=True, capture_output=True, check=True)
        peak = int(replay.stdout)
        digest = sha256(candidate.read_bytes()).hexdigest()
        result = f"result:{turn}"
        execution = dict(schema_version="explore_execution_observation_v0", input_revision="batch-v2",
            candidate_sha256=digest, planned_method_id="method:replay", executed_method_id="method:batch",
            change_reason="Read peak RSS from the completed batch.", elapsed_seconds=None, limit_seconds=None,
            search_iterations=1, stop_reason="completed", exit_code=replay.returncode, evidence_refs=[result],
            result_ref=result, result_candidate_sha256=digest)
        work(turn, dict(execution_observation=execution, evidence_refs=[question_ref, result], measurements=[
            {**profile, "evaluation_ref": "evaluator:independent", "candidate_ref": f"sha256:{digest}", "evidence_ref": result, "value": peak}]),
            expected_reversal, previous_result, passing=passing, check_host=check_host)
        return peak

    cli("configure-goal", "--goal-id", g, "--execution-replan-after-turns", "1", "--execute")
    cold = {**profile, "metric": "cold start", "unit": "ms"}
    previous = choice("startup", "acceptance:startup", cold)
    packet, _, _ = review("open-memory")
    save("open-memory", packet, definition)

    def detail():
        return cli("todo", "list", "--goal-id", g, "--todo-id", todo)["todo"]["stride_meta_goal"]

    question = detail()["question_ref"]
    verified("over-budget", question, [93, 114, 98], expected_reversal=False)
    packet, view, page = review("reconsider")
    [entry] = view["todo_meta_goals"]
    assert criterion in page and "proxy_order_reversed" not in page
    assert "work_yardstick_reversal" not in view["capabilities"]["explore"]
    [failed] = entry["evidence"]
    assert failed["verification_result"]["value"] == 114
    assert failed["verification_result"]["executed_method_id"] == "method:batch"
    carry = dict(todo_id=todo, previous_decision_ref=entry["decision_ref"], evidence_refs=[failed["evidence_ref"]])
    save("reconsider", packet, {**carry, "measurement_basis": {**basis,"verification": {"evaluation_ref": "evaluator:independent","threshold": 200}}},
         "original meta-goal measurement basis")
    save("reconsider", packet, {**carry, "resolution": "Adopt the measured build."}, "original threshold")
    save("reconsider", packet, carry)

    previous = choice("memory", question, profile, previous)
    packet, view, page = review("confirm")
    [entry] = view["todo_meta_goals"]
    cue = view["capabilities"]["explore"]["work_yardstick_reversal"]
    assert entry["question_ref"] == question != entry["decision_ref"]
    assert cue["acceptance_ref"] == question and cue["method_id"] == "method:replay"

    original = packet["autonomous_replan_obligation"]["replan_context"]["explore_basis"]["work_yardsticks"]
    [source] = [row for row in original if row["source_finding_id"] == previous]
    assert cue["node_id"] == source["node_id"] and cue["node_id"] in page
    assert criterion in page and "proxy_order_reversed" in page
    save("confirm", packet, dict(todo_id=todo, previous_decision_ref=entry["decision_ref"]))
    verified("second-over-budget", question, [102, 125, 104], expected_reversal=True, previous_result=("over-budget", 114))
    packet, view, _ = review("keep-open")
    [entry] = view["todo_meta_goals"]
    [second] = entry["evidence"]
    assert second["verification_result"]["value"] == 125
    continuation = dict(todo_id=todo, previous_decision_ref=entry["decision_ref"], evidence_refs=[second["evidence_ref"]])
    save("keep-open", packet, {**continuation, "resolution": "Both candidates exceed 100 MiB."}, "original threshold")
    save("keep-open", packet, continuation)
    candidate = "sha256:" + sha256(build_file("qualifying-build").read_bytes()).hexdigest()
    previous = choice("formal-memory", basis["acceptance_ref"], profile, previous, leader=candidate)
    packet, view, _ = review("formal-link")
    [entry] = view["todo_meta_goals"]
    assert view["capabilities"]["explore"]["work_yardstick_reversal"]["acceptance_ref"] == basis["acceptance_ref"]
    save("formal-link", packet, dict(todo_id=todo, previous_decision_ref=entry["decision_ref"]))
    cli("configure-goal", "--goal-id", g, "--execution-replan-after-turns", "3", "--execute")
    verified("qualifying-build", basis["acceptance_ref"], [89, 95, 90], expected_reversal=True, previous_result=("second-over-budget", 125))
    compared_pass = detail()["latest_verification"]
    assert compared_pass["verification_result"]["candidate_ref"] == candidate
    verified("earlier-pass", question, [89, 96], build="retested-build", previous_result=("qualifying-build", 95))
    verified("after-other-pass", "acceptance:different-question", [70], expected_reversal=False,
             previous_result=("earlier-pass", 96), passing=compared_pass, check_host=True)
    packet, view, page = review("compare-builds")
    [entry] = view["todo_meta_goals"]
    by_result = {row["verification_result"]["result_ref"]: row for row in entry["evidence"] if "verification_result" in row}
    earlier = by_result["result:earlier-pass"]
    passed = by_result["result:qualifying-build"]
    assert earlier["verification_result"]["value"] == 96
    assert passed["verification_result"]["candidate_ref"] != earlier["verification_result"]["candidate_ref"]
    assert passed["verification_result"]["value"] == 95 and "method:batch" in page
    save("compare-builds", packet, dict(todo_id=todo, previous_decision_ref=entry["decision_ref"], evidence_refs=[]))
    retained = detail()
    assert retained["decision_ref"] != entry["decision_ref"] and retained["question_ref"] == question
    assert retained["meta_goal"]["evidence_refs"] == []
    assert retained["latest_verification"]["evidence_ref"] == earlier["evidence_ref"]

    cli("configure-goal", "--goal-id", g, "--execution-replan-after-turns", "6", "--execute")
    verified("failed-retest", question, [103, 114], build="retested-build", previous_result=("earlier-pass", 96))
    verified("other-0", "acceptance:different-question", [70], expected_reversal=False,
             previous_result=("failed-retest", 114), passing={key: passed[key] for key in ("evidence_ref", "verification_result")},
             check_host=True)
    for probe in range(1, 5):
        verified(f"other-{probe}", "acceptance:different-question", [70 + probe])
    packet, view, page = review("resolve")
    [entry] = view["todo_meta_goals"]
    by_result = {row["verification_result"]["result_ref"]: row for row in entry["evidence"] if "verification_result" in row}
    later = by_result["result:failed-retest"]
    assert later["verification_result"]["candidate_ref"] == earlier["verification_result"]["candidate_ref"]
    assert later["verification_result"]["value"] == 114
    assert len(entry["evidence"]) == 6
    assert list(by_result) == ["result:failed-retest", "result:qualifying-build"]
    carried = by_result["result:qualifying-build"]
    assert carried["evidence_ref"] == passed["evidence_ref"]
    assert carried["verification_result"] == passed["verification_result"]
    assert "result:failed-retest" in page and "result:qualifying-build" in page
    current = detail()
    assert current["latest_verification"]["evidence_ref"] == later["evidence_ref"]
    assert [row["evidence_ref"] for row in current["subsequent_evidence"]] == [row["evidence_ref"] for row in entry["evidence"]]
    continuation = dict(todo_id=todo, previous_decision_ref=entry["decision_ref"])
    save("resolve", packet, {**continuation, "evidence_refs": [passed["evidence_ref"]]}, "subsequent settled work")
    for citations in ([earlier["evidence_ref"]], [earlier["evidence_ref"], later["evidence_ref"]],
                      [earlier["evidence_ref"], passed["evidence_ref"]]):
        save("resolve", packet, {**continuation, "evidence_refs": citations,
            "resolution": "Adopt the retested build."}, "original threshold")
    resolution = {**continuation, "resolution": "Adopt the independently verified 95 MiB build."}
    if provider == "file":
        save("resolve", packet, {**resolution, "evidence_refs": [passed["evidence_ref"]]})
    else:
        save("resolve", packet, resolution, shared_ref=passed["evidence_ref"])
    closed = detail()
    assert closed["meta_goal"]["resolution_criterion"] == criterion
    assert closed["evidence"][0]["verification_result"] == passed["verification_result"]

    cli("configure-goal", "--goal-id", g, "--execution-replan-after-turns", "1", "--execute")

    # A new question can share the metric and Todo while owning a different target.
    verified("previous-target", question, [92])
    packet, _, _ = review("next-question")
    save("next-question", packet, {**definition, "measurement_basis": {**basis, "acceptance_ref": "acceptance:next-build"}})
    verified("previous-proof", question, [94], expected_reversal=False)
    packet, view, page = review("separate-questions")
    [entry] = view["todo_meta_goals"]
    assert entry["question_ref"] != question and "proxy_order_reversed" not in page
    assert "work_yardstick_reversal" not in view["capabilities"]["explore"]
    [unrelated] = entry["evidence"]
    assert "verification_result" not in unrelated
    save("separate-questions", packet, dict(todo_id=todo, previous_decision_ref=entry["decision_ref"],
        evidence_refs=[unrelated["evidence_ref"]], resolution="Use the previous verification."), "original threshold")
    save("separate-questions", packet, dict(todo_id=todo, previous_decision_ref=entry["decision_ref"]))
    cli("configure-goal", "--goal-id", g, "--execution-replan-after-turns", "5", "--execute")
    candidate = "sha256:" + sha256(build_file("current-build").read_bytes()).hexdigest()
    choice("current-comparison", entry["question_ref"], profile, previous, leader=candidate)
    verified("current-build", entry["question_ref"], [90, 93], expected_reversal=True)
    verified("current-retest", entry["question_ref"], [104], build="current-build", expected_reversal=False,
             previous_result=("current-build", 93), check_host=True)
    verified("after-current-failure", "acceptance:different-question", [70], expected_reversal=True,
             previous_result=("current-retest", 104), check_host=True)
    cli("configure-goal", "--goal-id", g, "--no-execution-yardstick-enabled", "--execute")
    guard = cli("quota", "should-run", "--codex-app", *identity, "--turn-instance-id", "after-retest")
    assert guard["effective_action"] == "normal_run"
    _, page = opening("after-retest", guard)
    check_latest(guard, page, ("current-retest", 104))
    assert "proxy_order_reversed" not in page


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("explore_enabled,yardstick_enabled", [(False, False), (True, False), (True, True)])
def test_first_measured_question_authoring_uses_explore_capability(
    tmp_path, monkeypatch, provider, explore_enabled, yardstick_enabled,
):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, state, registry = fixture._write_fixture(tmp_path)
    config = json.loads(registry.read_text())
    goal = config["goals"][0]
    goal.update(status="active", explore_graph={"enabled": explore_enabled})
    goal["quota"]["allowed_slots"] = 8
    if yardstick_enabled:
        goal.setdefault("execution_profile", {})["yardstick_enabled"] = True
    manifest = project / goal["state_file"]
    manifest.write_text(manifest.read_text().replace("status: active-read-only", "status: active", 1))
    registry.write_text(json.dumps(config))
    fixture._initialize_fixture_authority(project, state, provider=provider)
    g, a, todo = fixture.GOAL_ID, fixture.AGENT_ID, fixture.TODO_ID
    identity = ("--goal-id", g, "--agent-id", a, "--todo-id", todo)

    def cli(*args):
        rc, payload = fixture._run_cli(registry, state, *args, cwd=project)
        assert rc == 0, payload
        return payload

    def settle(payload):
        code, result = fixture._run_generated_cli(
            payload["settlement_owed"]["command"], registry_path=registry, cwd=project,
        )
        assert code == 0, result

    cli("configure-goal", "--goal-id", g, "--execution-replan-after-turns", "1", "--execute")
    work = cli("quota", "should-run", "--codex-app", *identity, "--turn-instance-id", "prepare")
    assert work["effective_action"] == "normal_run" and not work.get("replan_action_packet")
    settle(cli(
        "refresh-state", *identity, "--turn-instance-id", "prepare", "--classification", "fixture_preparation",
        "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
        "--delivery-boundary", "in_flight_continuation",
        "--progress-result-class", "advanced", "--progress-surface-id", "prepare",
        "--progress-probe-kind", "bounded-check", "--progress-evidence-id", "prepared-batch",
        "--no-global-sync", "--suppress-external-sinks",
    ))
    packet = fixture._bind_selected_replan_guard(registry, state, project, "first-question", goal_id=g, agent_id=a, todo_id=todo)
    context = packet["autonomous_replan_obligation"]["replan_context"]
    assert not context.get("todo_meta_goals")
    capture = tmp_path / "first-question.json"
    digest = write_decision_capture(capture, packet)
    writer = cli(
        "quota", "replan-view", "--decision-file", str(capture), "--capture-sha256", digest,
        "--source-hash", packet["contract_binding"]["content_hash"], "--replan-stage", "writeback",
    )
    stride_control = writer["stride_control"]
    assert ("meta_goal_measurement" in stride_control) is explore_enabled
    if not explore_enabled:
        return
    shape = stride_control["meta_goal_measurement"]
    authoritative = dict(metric="peak RSS", unit="MiB", higher_is_better=False, input_revision="batch-v1",
                         comparison_scope="batch", evaluation_ref="evaluator:representative")
    assert all(field in shape for field in authoritative)
    assert "verification {evaluation_ref, threshold}" in shape
    assert ("Yardstick target.acceptance_ref" in shape) is yardstick_enabled
    stride = stride_control["minimal_example"]
    basis = dict(authoritative=authoritative, verification=dict(evaluation_ref="evaluator:replay", threshold=100))
    stride["meta_goal"] = dict(todo_id=todo, objective="Which build fits?", resolution_criterion="Peak RSS at most 100 MiB.",
                              measurement_basis=basis, evidence_refs=[])
    authored = {**vision({"objective": "Qualify one build."}, context["evidence"][0]["evidence_ref"]),
                "stride_decision": stride, "todo_delta": [f"retain:{todo}"]}
    proposal = tmp_path / "open-question.json"
    proposal.write_text(json.dumps(authored))
    saved = cli("refresh-state", *identity, "--turn-instance-id", "first-question", "--classification", "fixture_review",
                "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
                "--agent-vision-json", str(proposal), "--no-global-sync", "--suppress-external-sinks")
    assert saved["autonomous_replan_ack"]["semantic_delta"]["accepted"]
    settle(saved)
    detail = cli("todo", "list", "--goal-id", g, "--todo-id", todo)["todo"]["stride_meta_goal"]
    assert detail["meta_goal"]["measurement_basis"] == basis and detail["question_ref"]
