"""A bound review promotes evidence for the current question and returns actual verification."""

import json
import shlex
import subprocess
import sys
from copy import deepcopy
from hashlib import sha256

import pytest

from canonical_authority_fixture import managed_module_sqlite_runtime
from loopx.control_plane.turn_driver.codex_context import _context_pages, _verified_context_pages, codex_context_hook
from loopx.control_plane.turn_driver.decision_capture import (
    read_context_read_reference, write_decision_capture, write_initial_context_read_reference,
)
from research_comparison_fixture import vision
import test_quota_settlement_cli as fixture


@pytest.fixture(autouse=True, scope="module")
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="meas-meta-cli-rt-"):
        yield


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_yardstick_follows_question_and_settled_candidate(tmp_path, monkeypatch, provider):
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    # Share the real CLI entry point for the repeated local settlement calls.
    # Rendered commands and the independent verification still run as children.
    monkeypatch.setattr(fixture, "_INPROCESS_CLI_ENABLED", True)
    project, state, registry = fixture._write_fixture(tmp_path)
    config = json.loads(registry.read_text())
    goal = config["goals"][0]
    goal.update(status="active", explore_graph={"enabled": True})
    goal["quota"]["allowed_slots"] = 46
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
        return capture, page

    def check_native_probe(capture, turn, digest, advice):
        journal = tmp_path / f"native-reader-{turn}"
        journal.mkdir(mode=0o700)
        with monkeypatch.context() as host:
            host.setenv("CODEX_THREAD_ID", "fixture-yardstick")
            codex_context_hook(str(journal), {"session_id": "fixture-yardstick", "cwd": str(project),
                "hook_event_name": "SessionStart", "source": "startup"})
            navigation = cli("quota", "context-project", "--codex-app", "--context-delivery", "on", *identity,
                "--codex-context-dir", str(journal), "--turn-instance-id", turn,
                "--capture-file", str(capture), "--capture-sha256", digest, "--max-page-output-bytes", "12000")
            argv = shlex.split(navigation["first_read_command"])
            fmt = argv.index("--format") + 1
            assert argv[fmt] == "markdown" and "--reference-file" in argv
            rendered = subprocess.run(argv, cwd=project, capture_output=True, text=True)
            assert rendered.returncode == 0, rendered.stderr
            assert len(rendered.stdout.encode()) <= 12000 and rendered.stdout.splitlines()[1:] == ["", advice]
            [page] = _context_pages(rendered.stdout)
            assert "next_probe_instruction" not in page
            argv[fmt] = "json"
            machine = json.loads(subprocess.check_output(argv, cwd=project, text=True))
            assert machine.pop("next_probe_instruction") == advice and machine == page
            _, source = read_context_read_reference(navigation["recovery"]["reference_file"])
            assert _verified_context_pages({"recovery": source, "source_recovery": source}, [page], selected_only=True)
            if not page["eof"]:
                continuation = shlex.split(page["next_command"])
                assert continuation[continuation.index("--format") + 1] == "json"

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
        return packet, view, page["content"]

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

    def check_latest(packet, page, previous, passing=None):
        record = packet["interaction_contract"]["agent_channel"]["work_context"]["stride_meta_goal"]
        assert criterion in page and record["question_ref"] in page
        if passing is None:
            assert "current_passing_verification" not in record
        else:
            assert record["current_passing_verification"] == {
                "evidence_ref": passing["evidence_ref"],
                "verification_result": passing["verification_result"],
            }
            assert passing["evidence_ref"] in page and passing["verification_result"]["result_ref"] in page
        latest = record.get("latest_verification")
        assert detail().get("latest_verification") == latest
        if previous is None:
            assert latest is None and "latest_verification" not in page
            return
        name, value, *result_names = previous
        result_name = result_names[0] if result_names else name
        result = latest["verification_result"]
        assert result["result_ref"] == f"result:{result_name}" and result["value"] == value
        assert result["executed_method_id"] == "method:batch"
        assert result["result_ref"] in page and latest["evidence_ref"] in page
        exact = cli("history", "--goal-id", g, "--agent-id", a, "--evidence-ref", latest["evidence_ref"])["evidence"]
        assert exact["progress_observation"]["evidence_ids"] == [f"check:{name}"]

    def work_yardstick(packet):
        sources = packet["interaction_contract"]["agent_channel"]["work_context"]["sources"]
        [graph] = [source["content"]["graph"] for source in sources if source.get("kind") == "explore_turn_context"]
        [cue] = graph["work_yardsticks"]
        assert cue["todo_id"] == todo and "labeled_comparison_points" not in cue
        return cue

    def work(turn, attachment, expected_reversal=None, previous_result=None, passing=None, expected_cue=None,
             *, check_host=False):
        packet = cli("quota", "should-run", "--codex-app", *identity, "--turn-instance-id", turn)
        if expected_reversal is not None or previous_result is not None:
            assert packet["effective_action"] == "normal_run"
            capture, read = opening(turn, packet)
            page = read["content"]
            check_latest(packet, page, previous_result, passing)
            if passing is not None:
                assert "proxy_order_reversed" not in page
            if check_host:
                check_native_comparison(capture, turn, expected_reversal)
        if expected_reversal is not None:
            context = packet["interaction_contract"]["agent_channel"]["work_context"]
            cue = work_yardstick(packet)
            assert ("proxy_order_reversed" in page) is expected_reversal
            if expected_cue:
                assert {field: cue.get(field) for field in expected_cue} == expected_cue
                if expected_cue.get("rejected_candidate"):
                    assert expected_cue["rejected_candidate"]["evidence_ref"] in page
                if expected_cue.get("next_probe_candidate"):
                    label = expected_cue["next_probe_candidate"]["label"]
                    assert label in page and label in read["next_probe_instruction"]
                    attempt = expected_cue["next_probe_candidate"].get("latest_verification")
                    if attempt:
                        assert attempt["evidence_ref"] in page and "settled receipt" in read["next_probe_instruction"]
                    assert list(read)[-1] == "next_probe_instruction" and "comparison_cue" not in cue
                    if turn == "second-over-budget":
                        flags = ("--capture-file", str(capture), "--capture-sha256", read["sha256"],
                                 "--initial-read", "--page-bytes", "6200")
                        tight = cli("quota", "context-read", *flags, "--max-page-output-bytes", "3000")
                        assert "next_probe_instruction" not in tight
                        short = cli("quota", "context-read", *flags[:-2],
                                    "--page-bytes", "300", "--max-page-output-bytes", "12000")
                        assert "next_probe_instruction" not in short
                        follow = cli("quota", "context-read", *flags,
                            "--offset", str(read["next_offset"]), "--selection-sha256", read["selection_sha256"])
                        assert "next_probe_instruction" not in follow and follow["offset"] == read["next_offset"]
                        assert read["selection_sha256"] == tight["selection_sha256"] == follow["selection_sha256"]
                        source = context["next_probe_instruction"]["source_pointer"]
                        pointers = ["/normal_delivery_allowed", source]
                        pinned, _ = write_initial_context_read_reference(capture, read["sha256"], packet, [
                            {"pointer": pointer, "path": [int(token) if token.isdigit() else token
                                for token in pointer[1:].split("/")]} for pointer in pointers])
                        pinned_page = cli("quota", "context-read", "--reference-file", str(pinned),
                                          "--page-bytes", "6200", "--max-page-output-bytes", "12000")
                        assert pinned_page["next_probe_instruction"] == read["next_probe_instruction"]
                        check_native_probe(capture, turn, read["sha256"], read["next_probe_instruction"])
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

    def build_file(name):
        path = tmp_path / f"{name}.py"
        path.write_text(f"# Synthetic build {name}\nimport json, sys\n"
                        "print(max(json.loads(line)['rss_mib'] for line in sys.stdin))\n")
        return path

    def build_ref(name):
        return "sha256:" + sha256(build_file(name).read_bytes()).hexdigest()

    def choice(turn, target, measured, previous=None, first_candidate="candidate:one", *,
               reverse=True, sampled_values=None, sample_first=True, sample_last=True):
        proxy = {**measured, "evaluation_ref": "evaluator:screen"}
        candidates = [first_candidate, "candidate:two"]
        labels = {}
        sampled, screened = (92, 119), (4, 3)
        if first_candidate.startswith("sha256:"):
            candidates = [first_candidate, build_ref("second-over-budget"), build_ref("another-build")]
            labels["candidate_labels"] = [dict(candidate_ref=ref, label=label) for ref, label in
                zip(candidates, ("initial-build", "second-build", "another-build"), strict=True)]
            # The lowest eligible value is neither the overall best nor the last sample.
            sampled, screened = (92, 97, 119), (4, 2, 3) if reverse else (2, 4, 3)
        if sampled_values is not None:
            sampled = sampled_values
        start, stop = int(not sample_first), len(candidates) - int(not sample_last)
        rows = [{**p, "candidate_ref": candidate, "value": value, "evidence_ref": f"pair:{turn}"}
                for p, scores in [(proxy, screened), (measured, sampled)]
                for candidate, value in zip(candidates[start:stop], scores[start:stop], strict=True)]
        return work(turn, dict(measurements=rows, evidence_refs=[f"pair:{turn}"],
            work_yardstick_decision=dict(schema_version="work_yardstick_decision_v0", target=dict(
                summary="Choose a build", scope="batch", acceptance_ref=target), authoritative=measured, proxy=proxy,
                prior_finding_id=previous, counterevidence_refs=[], next_action=dict(method_id="method:replay",
                    reason="Confirm on independent input.", cost_bound="One bounded replay."), **labels)))

    def verified(turn, question_ref, samples, *, build=None, expected_reversal=None, previous_result=None, passing=None,
                 expected_cue=None, result_name=None, check_host=False):
        # The executable identifies the candidate. Repeat runs can observe different samples.
        build = build or turn
        candidate = build_file(build)
        replay = subprocess.run([sys.executable, str(candidate)],
            input="\n".join(json.dumps({"rss_mib": n}) for n in samples), text=True, capture_output=True, check=bool(samples))
        assert bool(replay.returncode) == (not samples)
        peak = None if replay.returncode else int(replay.stdout)
        digest = sha256(candidate.read_bytes()).hexdigest()
        result = f"result:{result_name or turn}"
        source_ref = f"check:{turn}"
        report_bytes = json.dumps([digest, samples, peak, replay.returncode]).encode()
        execution = dict(schema_version="explore_execution_observation_v0", input_revision="batch-v2",
            candidate_sha256=digest, planned_method_id="method:replay", executed_method_id="method:batch",
            change_reason="Read peak RSS from the batch.", elapsed_seconds=None, limit_seconds=None,
            search_iterations=1, stop_reason="completed", exit_code=replay.returncode, evidence_refs=[result, source_ref],
            result_ref=result, result_candidate_sha256=digest,
            verification_evidence={"source": {"ref": source_ref, "sha256": sha256(report_bytes).hexdigest()}})
        attachment = dict(execution_observation=execution, evidence_refs=[question_ref, result, source_ref], measurements=[
            {**profile, "evaluation_ref": "evaluator:independent", "candidate_ref": f"sha256:{digest}", "evidence_ref": result, "value": peak}])
        work(turn, attachment, expected_reversal, previous_result, passing, expected_cue, check_host=check_host)
        return attachment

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
    # Periodic review and selected work share this Turn. The review must still
    # expose the captured result before the next candidate is chosen.
    assert packet["effective_action"] == "normal_run" and packet["normal_delivery_allowed"]
    assert packet["autonomous_replan_obligation"]["required"]
    assert view["todo_meta_goals"] == packet["autonomous_replan_obligation"]["replan_context"]["todo_meta_goals"]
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

    rejected = {"candidate_ref": failed["verification_result"]["candidate_ref"], "evidence_ref": failed["evidence_ref"]}
    previous = choice("pending-tie", basis["acceptance_ref"], profile, previous, rejected["candidate_ref"],
                      reverse=False, sampled_values=(92, 119, 119), sample_first=False)
    packet, view, page = review("tied-samples")
    [entry] = view["todo_meta_goals"]
    assert "work_yardstick_next_probe" not in view["capabilities"]["explore"]
    assert "next_probe_candidate" not in work_yardstick(packet)
    assert failed["evidence_ref"] in page
    save("tied-samples", packet, dict(todo_id=todo, previous_decision_ref=entry["decision_ref"]))

    previous = choice("only-pending-sample", question, profile, previous, rejected["candidate_ref"],
                      reverse=False, sample_first=False, sample_last=False)
    packet, view, page = review("one-candidate-left")
    [entry] = view["todo_meta_goals"]
    probe = dict(candidate_ref=build_ref("second-over-budget"), label="second-build",
                 finding_id=previous, evidence_ref="pair:only-pending-sample", value=97)
    for cue in (view["capabilities"]["explore"]["work_yardstick_next_probe"], work_yardstick(packet)):
        assert cue["next_probe_candidate"] == probe and cue["rejected_candidate"] == rejected
        assert "comparison_candidate_ref" not in cue and "proxy_order_reversed" not in cue
    assert failed["evidence_ref"] in page and "second-build" in page
    save("one-candidate-left", packet, dict(todo_id=todo, previous_decision_ref=entry["decision_ref"]))

    guard = cli("quota", "should-run", "--codex-app", *identity, "--turn-instance-id", "memory")
    capture, read = opening("memory", guard)
    assert guard["effective_action"] == "normal_run"
    check_latest(guard, read["content"], ("over-budget", 114))
    ordinary = work_yardstick(guard)
    assert ordinary["next_probe_candidate"] == probe and ordinary["rejected_candidate"] == rejected
    assert "comparison_candidate_ref" not in ordinary and "proxy_order_reversed" not in ordinary
    assert "second-build" in read["next_probe_instruction"]
    check_native_probe(capture, "memory", read["sha256"], read["next_probe_instruction"])

    previous = choice("memory", question, profile, previous, rejected["candidate_ref"])
    packet, view, page = review("confirm")
    [entry] = view["todo_meta_goals"]
    cue = view["capabilities"]["explore"]["work_yardstick_reversal"]
    assert entry["question_ref"] == question != entry["decision_ref"]
    assert cue["acceptance_ref"] == question and cue["method_id"] == "method:replay"
    assert cue["rejected_candidate"] == rejected and "comparison_candidate_ref" not in cue
    next_build = dict(candidate_ref=build_ref("second-over-budget"), label="second-build",
                      finding_id=previous, evidence_ref="pair:memory", value=97)
    assert cue["proxy_order_reversed"] is True and cue["next_probe_candidate"] == next_build
    expanded = work_yardstick(packet)
    assert expanded["rejected_candidate"] == rejected and "comparison_candidate_ref" not in expanded
    assert expanded["next_probe_candidate"] == next_build
    assert criterion in page and "second-build" in page

    original = packet["autonomous_replan_obligation"]["replan_context"]["explore_basis"]["work_yardsticks"]
    [source] = [row for row in original if row["source_finding_id"] == previous]
    assert cue["node_id"] == source["node_id"] and cue["node_id"] in page
    assert criterion in page and "proxy_order_reversed" in page
    save("confirm", packet, dict(todo_id=todo, previous_decision_ref=entry["decision_ref"]))
    cli("configure-goal", "--goal-id", g, "--execution-replan-after-turns", "2", "--execute")
    verified("interrupted-second", question, [], build="second-over-budget")
    attempt = detail()["latest_verification"]
    assert attempt["verification_result"]["candidate_ref"] == next_build["candidate_ref"]
    assert attempt["verification_result"]["value"] is None and attempt["verification_result"]["exit_code"] != 0
    verified("independent-fails", question, [107, 110])
    assert detail()["latest_verification"]["verification_result"]["result_ref"] == "result:independent-fails"

    packet, view, page = review("resume-second")
    [entry] = view["todo_meta_goals"]
    [visible] = [row for row in entry["evidence"] if row["evidence_ref"] == attempt["evidence_ref"]]
    assert visible["verification_result"] == attempt["verification_result"]
    staged = view["capabilities"]["explore"]["work_yardstick_reversal"]["next_probe_candidate"]
    assert staged == {**next_build, "latest_verification_ref": attempt["evidence_ref"]}
    next_build = {**next_build, "latest_verification": attempt}
    assert work_yardstick(packet)["next_probe_candidate"] == next_build
    assert attempt["evidence_ref"] in page and "result:interrupted-second" in page
    capture = tmp_path / "resume-second.json"
    pointer = "/autonomous_replan_obligation/replan_context/explore_basis/work_yardsticks/0/next_probe_candidate"
    raw = cli("quota", "context-read", "--capture-file", str(capture), "--capture-sha256",
              sha256(capture.read_bytes()).hexdigest(), "--select", pointer, "--page-bytes", "6200")
    [selected] = json.loads(raw["content"])["selections"]
    assert selected["value"] == next_build
    history = cli("history", "--goal-id", g, "--agent-id", a, "--evidence-ref", attempt["evidence_ref"])["evidence"]
    assert history["progress_observation"]["evidence_ids"] == ["check:interrupted-second"]
    continuation = dict(todo_id=todo, previous_decision_ref=entry["decision_ref"])
    save("resume-second", packet, {**continuation, "evidence_refs": [attempt["evidence_ref"]],
                                  "resolution": "Adopt the interrupted build."}, "original threshold")
    save("resume-second", packet, continuation)
    cli("configure-goal", "--goal-id", g, "--execution-replan-after-turns", "1", "--execute")
    verified("second-over-budget", question, [102, 125, 104], expected_reversal=True,
             previous_result=("independent-fails", 110),
             expected_cue={"rejected_candidate": rejected, "comparison_candidate_ref": None, "next_probe_candidate": next_build})
    packet, view, _ = review("keep-open")
    [entry] = view["todo_meta_goals"]
    [second] = entry["evidence"]
    assert second["verification_result"]["value"] == 125
    continuation = dict(todo_id=todo, previous_decision_ref=entry["decision_ref"], evidence_refs=[second["evidence_ref"]])
    save("keep-open", packet, {**continuation, "resolution": "Both candidates exceed 100 MiB."}, "original threshold")
    save("keep-open", packet, continuation)
    previous = choice("formal-memory", basis["acceptance_ref"], profile, previous, rejected["candidate_ref"], reverse=False)
    packet, view, page = review("formal-link")
    [entry] = view["todo_meta_goals"]
    cue = view["capabilities"]["explore"]["work_yardstick_next_probe"]
    assert cue["acceptance_ref"] == basis["acceptance_ref"]
    assert cue["rejected_candidate"] == rejected and "comparison_candidate_ref" not in cue
    remaining = dict(candidate_ref=build_ref("another-build"), label="another-build",
                     finding_id=previous, evidence_ref="pair:formal-memory", value=119)
    assert cue["proxy_order_reversed"] is False and cue["next_probe_candidate"] == remaining
    assert "another-build" in page
    save("formal-link", packet, dict(todo_id=todo, previous_decision_ref=entry["decision_ref"]))
    cli("configure-goal", "--goal-id", g, "--execution-replan-after-turns", "4", "--execute")
    verified("no-measurement", question, [], build="over-budget", expected_reversal=True,
             previous_result=("second-over-budget", 125),
             expected_cue={"rejected_candidate": rejected, "comparison_candidate_ref": None, "next_probe_candidate": remaining})
    verified("qualifying-build", basis["acceptance_ref"], [89, 95, 90], build="over-budget", expected_reversal=True,
             previous_result=("no-measurement", None),
             expected_cue={"rejected_candidate": rejected, "comparison_candidate_ref": None})
    earlier_proof = verified("earlier-pass", question, [89, 96], build="retested-build",
                             expected_reversal=False, previous_result=("qualifying-build", 95),
                             expected_cue={"rejected_candidate": None, "comparison_candidate_ref": rejected["candidate_ref"],
                                           "next_probe_candidate": None})
    sample_leader = build_ref("unverified-build")
    previous = choice("competing-sample", question, profile, previous, sample_leader)
    packet, view, page = review("compare-builds")
    [entry] = view["todo_meta_goals"]
    by_result = {row["verification_result"]["result_ref"]: row for row in entry["evidence"] if "verification_result" in row}
    earlier = by_result["result:earlier-pass"]
    passed = by_result["result:qualifying-build"]
    assert earlier["verification_result"]["value"] == 96
    assert passed["verification_result"]["candidate_ref"] != earlier["verification_result"]["candidate_ref"]
    assert passed["verification_result"]["value"] == 95 and "method:batch" in page
    assert entry["current_passing_verification_ref"] == earlier["evidence_ref"]
    assert "current_passing_verification_ref" in page and "proxy_order_reversed" not in page
    assert "work_yardstick_reversal" not in view["capabilities"]["explore"]
    capture = tmp_path / "compare-builds.json"
    comparison = "/autonomous_replan_obligation/replan_context/explore_basis/work_yardsticks/0"
    raw = cli("quota", "context-read", "--capture-file", str(capture), "--capture-sha256",
              sha256(capture.read_bytes()).hexdigest(), "--select", comparison, "--page-bytes", "6200")
    [selected] = json.loads(raw["content"])["selections"]
    raw_cue = selected["value"]
    assert raw_cue["source_finding_id"] == previous and raw_cue["proxy_order_reversed"] is True
    assert raw_cue["comparison_candidate_ref"] == sample_leader
    save("compare-builds", packet, dict(todo_id=todo, previous_decision_ref=entry["decision_ref"], evidence_refs=[]))
    retained = detail()
    assert retained["decision_ref"] != entry["decision_ref"] and retained["question_ref"] == question
    assert retained["meta_goal"]["evidence_refs"] == []
    assert retained["latest_verification"]["evidence_ref"] == earlier["evidence_ref"]

    cli("configure-goal", "--goal-id", g, "--execution-replan-after-turns", "6", "--execute")
    verified("failed-retest", question, [103, 114], build="retested-build", expected_reversal=False,
             previous_result=("earlier-pass", 96), result_name="earlier-pass", check_host=True)
    failed_receipt = detail()["latest_verification"]
    assert failed_receipt["verification_result"]["value"] == 114
    verified("other-0", "acceptance:different-question", [70], expected_reversal=False,
             previous_result=("failed-retest", 114, "earlier-pass"), passing=passed, check_host=True)
    verified("other-1", "acceptance:different-question", [71])
    # A later, settled writeback can carry the exact old proof without executing the candidate.
    work("repeat-earlier-pass", earlier_proof)
    with_supplement = deepcopy(earlier_proof)
    supplement = "check:supplemental-memory-evidence"
    with_supplement["execution_observation"]["evidence_refs"].append(supplement)
    with_supplement["evidence_refs"].append(supplement)
    supplemented_finding = work("repeat-earlier-pass-with-supplement", with_supplement)
    assert detail()["latest_verification"] == failed_receipt
    explore = cli("explore", "turn-context", "--goal-id", g, "--agent-id", a, "--todo-id", todo)
    [supplemented] = [row for row in explore["graph"]["writeback_results"] if row["finding_id"] == supplemented_finding]
    assert supplement in supplemented["evidence_refs"]
    cli("configure-goal", "--goal-id", g, "--no-execution-yardstick-enabled", "--execute")
    verified("other-3", "acceptance:different-question", [73],
             previous_result=("failed-retest", 114, "earlier-pass"), passing=passed)
    cli("configure-goal", "--goal-id", g, "--execution-yardstick-enabled", "--execute")
    packet, view, page = review("resolve")
    [entry] = view["todo_meta_goals"]
    supplemented_work, repeated = entry["evidence"][1:3]
    for replay, source in ((supplemented_work, "repeat-earlier-pass-with-supplement"), (repeated, "repeat-earlier-pass")):
        readback = cli("history", "--goal-id", g, "--agent-id", a, "--evidence-ref", replay["evidence_ref"])
        assert readback["evidence"]["progress_observation"]["evidence_ids"] == [f"check:{source}"]
        assert "verification_result" not in replay
    by_result = {row["verification_result"]["result_ref"]: row for row in entry["evidence"] if "verification_result" in row}
    later = by_result["result:earlier-pass"]
    assert later["verification_result"]["candidate_ref"] == earlier["verification_result"]["candidate_ref"]
    assert later["verification_result"]["value"] == 114
    assert len(entry["evidence"]) == 6
    assert list(by_result) == ["result:earlier-pass", "result:qualifying-build"]
    carried = by_result["result:qualifying-build"]
    assert carried["evidence_ref"] == passed["evidence_ref"]
    assert carried["verification_result"] == passed["verification_result"]
    assert "result:earlier-pass" in page and "result:qualifying-build" in page
    proof_ref = entry["current_passing_verification_ref"]
    assert proof_ref == carried["evidence_ref"] and "work_yardstick_reversal" not in view["capabilities"]["explore"]
    current = detail()
    assert current["latest_verification"]["evidence_ref"] == later["evidence_ref"]
    assert [row["evidence_ref"] for row in current["subsequent_evidence"]] == [row["evidence_ref"] for row in entry["evidence"]]
    continuation = dict(todo_id=todo, previous_decision_ref=entry["decision_ref"])
    save("resolve", packet, {**continuation, "evidence_refs": [passed["evidence_ref"]]}, "subsequent settled work")
    for citations in ([supplemented_work["evidence_ref"]], [repeated["evidence_ref"]], [earlier["evidence_ref"]],
                      [earlier["evidence_ref"], later["evidence_ref"]],
                      [earlier["evidence_ref"], passed["evidence_ref"]]):
        save("resolve", packet, {**continuation, "evidence_refs": citations,
            "resolution": "Adopt the retested build."}, "original threshold")
    resolution = {**continuation, "resolution": "Adopt the independently verified 95 MiB build."}
    if provider == "file":
        save("resolve", packet, {**resolution, "evidence_refs": [proof_ref]})
    else:
        save("resolve", packet, resolution, shared_ref=proof_ref)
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
    assert "current_passing_verification_ref" not in entry
    assert "work_yardstick_reversal" not in view["capabilities"]["explore"]
    [unrelated] = entry["evidence"]
    assert "verification_result" not in unrelated
    save("separate-questions", packet, dict(todo_id=todo, previous_decision_ref=entry["decision_ref"],
        evidence_refs=[unrelated["evidence_ref"]], resolution="Use the previous verification."), "original threshold")
    save("separate-questions", packet, dict(todo_id=todo, previous_decision_ref=entry["decision_ref"]))
    cli("configure-goal", "--goal-id", g, "--execution-replan-after-turns", "4", "--execute")
    current_proof = verified("current-build", entry["question_ref"], [90, 93], expected_reversal=False)
    verified("current-retest", entry["question_ref"], [104], build="current-build", expected_reversal=False, previous_result=("current-build", 93))
    cli("configure-goal", "--goal-id", g, "--no-execution-yardstick-enabled", "--execute")
    work("repeat-current-build", current_proof)
    guard = cli("quota", "should-run", "--codex-app", *identity, "--turn-instance-id", "after-retest")
    assert guard["effective_action"] == "normal_run"
    _, read = opening("after-retest", guard)
    check_latest(guard, read["content"], ("current-retest", 104))
    assert "proxy_order_reversed" not in read["content"] and "next_probe_instruction" not in read
    prior = detail()["latest_verification"]
    work("after-retest", {"evidence_refs": ["check:current-opening"]})

    cli("configure-goal", "--goal-id", g, "--execution-yardstick-enabled", "--execution-replan-after-turns", "6", "--execute")
    failed_build = prior["verification_result"]["candidate_ref"]
    finding = choice("fresh-comparison", entry["question_ref"], profile, previous, first_candidate=failed_build,
                     sampled_values=(97, 83, 119), sample_first=False)
    leader = build_ref("second-over-budget")
    next_probe = dict(candidate_ref=leader, label="second-build", finding_id=finding,
                      evidence_ref="pair:fresh-comparison", value=83)
    excluded = dict(candidate_ref=failed_build, evidence_ref=prior["evidence_ref"])
    guard = cli("quota", "should-run", "--codex-app", *identity, "--turn-instance-id", "retain-leader")
    assert guard["effective_action"] == "normal_run"
    capture, read = opening("retain-leader", guard)
    check_latest(guard, read["content"], ("current-retest", 104))
    sources = guard["interaction_contract"]["agent_channel"]["work_context"]["sources"]
    [graph] = [source["content"]["graph"] for source in sources if source.get("kind") == "explore_turn_context"]
    [cue] = graph["work_yardsticks"]
    assert cue["comparison_candidate_ref"] == leader and cue["rejected_candidate"] == excluded
    assert cue["next_probe_candidate"] == next_probe and "second-build" in read["next_probe_instruction"]
    assert "candidate_labels" not in cue and "labeled_comparison_points" not in cue
    check_native_probe(capture, "retain-leader", read["sha256"], read["next_probe_instruction"])
    work("retain-leader", {"evidence_refs": ["check:eligible-opening"]})

    cli("configure-goal", "--goal-id", g, "--execution-replan-after-turns", "1", "--execute")
    packet, view, _ = review("retained-leader-review")
    cue = view["capabilities"]["explore"]["work_yardstick_next_probe"]
    assert cue["comparison_candidate_ref"] == leader and cue["rejected_candidate"] == excluded
    assert cue["next_probe_candidate"] == next_probe
    sources = packet["interaction_contract"]["agent_channel"]["work_context"]["sources"]
    [graph] = [source["content"]["graph"] for source in sources if source.get("kind") == "explore_turn_context"]
    [expanded] = graph["work_yardsticks"]
    assert expanded["comparison_candidate_ref"] == leader and expanded["next_probe_candidate"] == next_probe
    assert expanded["rejected_candidate"] == excluded and "labeled_comparison_points" not in expanded
    assert "candidate_labels" not in expanded

    [measured_question] = view["todo_meta_goals"]
    assert "current_passing_verification_ref" not in measured_question
    save("retained-leader-review", packet,
         dict(todo_id=todo, previous_decision_ref=measured_question["decision_ref"]))
    cli("configure-goal", "--goal-id", g, "--no-execution-yardstick-enabled",
        "--execution-replan-after-turns", "6", "--execute")
    independent = verified("independent-same-report", measured_question["question_ref"], [90, 93],
                           build="current-build", result_name="current-build")
    original_source = current_proof["execution_observation"]["verification_evidence"]["source"]
    independent_source = independent["execution_observation"]["verification_evidence"]["source"]
    assert independent_source["ref"] != original_source["ref"]
    assert independent_source["sha256"] == original_source["sha256"]
    current = detail()["latest_verification"]
    assert current["verification_result"]["value"] == 93

    guard = cli("quota", "should-run", "--codex-app", *identity, "--turn-instance-id", "same-report-opening")
    assert guard["effective_action"] == "normal_run"
    _, read = opening("same-report-opening", guard)
    check_latest(guard, read["content"], ("independent-same-report", 93, "current-build"))
    work("same-report-opening", {"evidence_refs": ["check:independent-opening"]})

    cli("configure-goal", "--goal-id", g, "--execution-replan-after-turns", "1", "--execute")
    packet, view, _ = review("resolve-independent-retest")
    [measured_question] = view["todo_meta_goals"]
    assert measured_question["current_passing_verification_ref"] == current["evidence_ref"]
    save("resolve-independent-retest", packet, dict(todo_id=todo, previous_decision_ref=measured_question["decision_ref"],
        evidence_refs=[current["evidence_ref"]], resolution="The independent retest meets the original memory limit."))
    assert detail()["meta_goal"]["resolution"] == "The independent retest meets the original memory limit."


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("explore_enabled,yardstick_enabled", [(False, False), (True, False), (True, True)])
def test_first_measured_question_authoring_uses_explore_capability(
    tmp_path, monkeypatch, provider, explore_enabled, yardstick_enabled,
):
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
