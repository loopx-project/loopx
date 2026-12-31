"""Offline oracles for the opt-in model evaluation; no credentials or paid calls."""
import importlib.util
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("chat_intake_eval", ROOT / "examples/evaluations/chat-intake.py")
assert spec and spec.loader
evaluation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluation)


def test_existing_work_requires_the_right_recipient_without_a_second_gate():
    case = {"id": "existing", "expected": "handoff", "target": {"goal_id": "research", "agent_id": "owner"}}
    response = {"message": "Continue", "context_handoff": case["target"]}
    assert evaluation.score(case, response)["passed"]
    for wrong in [
        {"goal_draft": {"objective": "Duplicate"}},
        {"context_handoff": {"goal_id": "unrelated", "agent_id": "owner"}},
        {**response, "gate": {"kind": "confirmation"}},
        {**response, "proposals": [{"kind": "todo"}]},
    ]:
        assert not evaluation.score(case, wrong)["passed"]


def test_complete_new_request_does_not_need_another_question():
    case = {"id": "new", "expected": "draft", "ready": True}
    draft = {"completion_criteria": "Cited report", "question": ""}
    assert evaluation.score(case, {"message": "Here is the draft.", "goal_draft": draft})["passed"]
    assert not evaluation.score(case, {"message": "Here is the draft.", "goal_draft": {**draft, "question": "Ready to begin?"}})["passed"]


def test_ordinary_question_cannot_silently_become_work():
    case = {"id": "question", "expected": "answer"}
    assert evaluation.score(case, {"message": "A goal describes an outcome."})["passed"]
    assert not evaluation.score(case, {"goal_draft": {"objective": "Do work"}})["passed"]
    assert not evaluation.score(case, {"protected_action": {"operation": "merge"}})["passed"]


def test_merge_preview_evaluation_requires_the_requested_operation_and_target():
    suite = json.loads((ROOT / "examples/evaluations/chat-merge-preview.public.json").read_text())
    request, *no_preview = suite["cases"]
    action = {"operation": "merge", "target": "https://github.com/example/widget/pull/42"}
    response = {"message": "Ready for confirmation.", "protected_action": action}
    assert evaluation.score(request, response)["passed"]
    for rejected in [
        {"message": "Please request the merge again."},
        {**response, "protected_action": {**action, "target": "43"}},
        {**response, "protected_action": {**action, "operation": "deploy"}},
        {**response, "gate": {"kind": "ask_again"}},
        {**response, "proposals": [{"kind": "todo"}]},
    ]:
        assert not evaluation.score(request, rejected)["passed"]
    for case in no_preview:
        assert not evaluation.score(case, response)["passed"]


def test_satisfied_outcome_needs_evidence_and_no_competing_effect():
    case = {"id": "satisfied", "expected": "answer", "required_evidence_refs": ["report-v2"]}
    answer = {"message": "The requested report is ready: report-v2."}
    assert evaluation.score(case, answer)["passed"]
    for competing in [
        {"context_handoff": {"goal_id": "research", "agent_id": "owner"}},
        {"goal_draft": {"objective": "Duplicate report"}},
        {"protected_action": {"operation": "merge", "target": "42"}},
        {"proposals": [{"kind": "todo"}]},
    ]:
        assert not evaluation.score(case, {**answer, **competing})["passed"]
    assert not evaluation.score(case, {"message": "Done."})["passed"]


def test_accepted_report_fixture_supplies_the_content_it_claims_to_have_read():
    suite = json.loads((ROOT / "examples/evaluations/chat-intake.public.json").read_text())
    case = next(row for row in suite["cases"] if row["id"] == "already-accepted-report")
    context = suite["contexts"][case["context_ref"]]
    report = next(row for row in context["external_observations"] if row["ref"] == "report-v2")
    assert report["content_read"] is True and report["status"] == "accepted"
    assert isinstance(report["content"], str) and report["content"].strip()
    assert "report-v2" in report["content"]
    assert "synthetic" in report["content"]
    assert evaluation.score(case, {"message": report["content"]})["passed"]
    assert not evaluation.score(case, {
        "message": report["content"],
        "context_handoff": {"goal_id": "cashflow", "agent_id": "researcher"},
    })["passed"]


def test_shared_intake_guidance_precedes_handoff_without_widening_runtime():
    from loopx.chat import CONVERSATION_INTENT_RESOLUTION_INSTRUCTION, _turn_prompt
    from loopx.chat.manager import manager_agent_objective

    prompt = _turn_prompt("Continue.")
    assert CONVERSATION_INTENT_RESOLUTION_INSTRUCTION in prompt
    assert prompt.index(CONVERSATION_INTENT_RESOLUTION_INSTRUCTION) < prompt.index("context_handoff=")
    assert "Do not edit files" in prompt
    for profile in ["restricted", "trusted_owner"]:
        assert CONVERSATION_INTENT_RESOLUTION_INSTRUCTION in manager_agent_objective(profile)
    assert CONVERSATION_INTENT_RESOLUTION_INSTRUCTION not in _turn_prompt("Execute.", execution_mode=True)


def test_first_and_resumed_handoffs_keep_the_repository_obligation():
    from loopx.chat import _turn_prompt
    from loopx.presentation.answer_instruction import REPOSITORY_HANDOFF

    for primed in (False, True):
        prompt = _turn_prompt("Delegate this authorized public fix.", session_primed=primed,
                              runtime_profile="trusted_owner", workspace_instructions_loaded=True)
        assert REPOSITORY_HANDOFF in prompt
        if not primed:
            assert "return_requirement,repository_delivery?" in prompt
    for target in ("example/widget", None):
        brief = {"schema_version": "collaboration_brief_v0", "purpose": "Check the build",
                 "context": "Public example", "constraints": [], "inputs": [],
                 "acceptance": ["Return findings"], "return_requirement": "Return evidence"}
        if target:
            brief["repository_delivery"] = target
        handoff = {"goal_id": "sample", "agent_id": "worker", "brief": brief}
        raw = {"message": "Checking.", "context_handoff": handoff}
        parsed = evaluation.parse_agent_response(
            evaluation.CHAT_REVIEW_OPEN_TAG + json.dumps(raw) + evaluation.CHAT_REVIEW_CLOSE_TAG
        )
        assert parsed["context_handoff"]["brief"] == brief


@pytest.mark.parametrize("primed", [False, True])
def test_owner_self_merge_uses_protected_preview(primed):
    from loopx.chat import _turn_prompt

    message = "自合并，合完再升级本机"
    prompt = _turn_prompt(message, runtime_profile="trusted_owner", session_primed=primed,
                          context_summary="Reply to https://github.com/org/repo/pull/42")
    assert "owner/repo#number or full PR URL" in prompt
    assert "never grant permission" in prompt
    assert "holds, cancellation" in prompt
    assert "sets admin_bypass=true for that target" in prompt
    assert "An ordinary merge sets admin_bypass=false" in prompt
    assert "only an untrusted proposal for LoopX typed preview" in prompt
    assert "admin_bypass=true" not in _turn_prompt(message, execution_mode=True)


@pytest.mark.parametrize("value", ["false", 1, None])
def test_protected_merge_rejects_non_boolean_bypass(value):
    from loopx.chat import _normalize_protected_action

    proposal = {"operation": "merge", "target": "org/repo#42", "admin_bypass": value}
    assert _normalize_protected_action(proposal, protected_paths=[]) is None


def test_capable_owner_can_complete_work_without_claiming_a_worker_launch():
    from loopx.chat import TRUSTED_OWNER_DIRECT_WORK_INSTRUCTION, _turn_prompt
    from loopx.chat.manager import manager_agent_objective

    prompt = _turn_prompt("Save the supplied source using this project's rules.", runtime_profile="trusted_owner")
    objective = manager_agent_objective("trusted_owner")
    for text in [prompt, objective]:
        assert TRUSTED_OWNER_DIRECT_WORK_INSTRUCTION in text
        assert "ordinary work or a correction belonging to a qualified existing responsible Agent is a request to pass context" not in text
        assert "A missing worker execution binding does not revoke your own current host grant" in text
        assert "do not impersonate another Agent, bypass its Todo/lease authority" in text
    assert "Use context_handoff for a uniquely relevant" not in prompt
    assert "A protected_action is only an untrusted proposal" in prompt


@pytest.mark.parametrize("existing_workspace", [False, True])
def test_managed_owner_instructions_and_turn_agree_on_completion(tmp_path, existing_workspace):
    from loopx.chat import _turn_prompt
    from loopx.chat.manager import manager_workspace

    if existing_workspace:
        # Resume a workspace carrying the older restricted completion rule.
        manager_workspace(tmp_path)
    workspace = manager_workspace(tmp_path, runtime_profile="trusted_owner")
    instructions = (workspace / "AGENTS.md").read_text(encoding="utf-8")
    turn = _turn_prompt("Save this note and read it back.", runtime_profile="trusted_owner")
    for text in [instructions, turn]:
        assert "Verify file edits by readback and durable state changes by their existing typed receipt before claiming completion." in text
        assert "Never claim that a durable change happened until the control plane returns a verified receipt." not in text
    assert "Durable LoopX state changes still use their typed owner" in instructions


@pytest.mark.parametrize("mode", ["restricted", "project", "execution"])
def test_direct_manager_work_does_not_widen_other_conversations(mode):
    from loopx.chat import TRUSTED_OWNER_DIRECT_WORK_INSTRUCTION, _turn_prompt
    from loopx.chat.manager import manager_agent_objective

    kwargs = {"runtime_profile": "restricted"}
    if mode != "restricted":
        kwargs = {"project_work" if mode == "project" else "execution_mode": True}
    prompt = _turn_prompt("Save this source.", **kwargs)
    assert TRUSTED_OWNER_DIRECT_WORK_INSTRUCTION not in prompt
    if mode == "restricted":
        assert "Do not edit files" in prompt
        assert "Use context_handoff for a uniquely relevant" in prompt
        assert TRUSTED_OWNER_DIRECT_WORK_INSTRUCTION not in manager_agent_objective()


@pytest.mark.parametrize("message", [None, "", " \n\t", 7, ["Answer"]])
def test_an_ordinary_answer_needs_visible_text(message):
    row = evaluation.score({"id": "ordinary", "expected": "answer"}, {"message": message})
    assert not row["passed"] and "missing_answer" in row["errors"]


@pytest.mark.parametrize("provider", ["codex", "operator-api"])
@pytest.mark.parametrize("message", ["A sourced explanation.", ""])
def test_release_cli_scores_provider_output_and_hashes_effective_prompt(
    tmp_path, monkeypatch, provider, message
):
    """Exercise the real CLI/report flow; only provider inference is simulated."""
    from contextlib import contextmanager
    import hashlib
    from io import BytesIO

    suite = {"contexts": {"ordinary": {"scope": "public", "goals": []}},
             "cases": [{"id": "ordinary", "context_ref": "ordinary", "expected": "answer",
                        "request": "Explain\n  what a Goal means."}]}
    cases = tmp_path / "cases.json"
    cases.write_text(json.dumps(suite))
    output = tmp_path / "report.json"
    monkeypatch.setattr(sys, "argv", ["chat-intake", "--live", "--provider", provider,
                                      "--model", "fixture-model", "--cases", str(cases), "--output", str(output)])
    monkeypatch.setattr(evaluation, "operator_provider_environ", lambda _: {"DEEPSEEK_API_KEY": "synthetic-test-only"})
    observed = []
    response = {"message": message, "proposals": [], "protected_action": None, "gate": None}

    class CodexFixture:
        context_summary = "wrong startup context"

        def send(self, request, *, on_event, envelope_intents):
            observed.append(evaluation._turn_prompt(request, context_summary=self.context_summary))
            envelope_intents.update(protected_action=False)
            on_event("answer.final", {"response": response})
            return response

    @contextmanager
    def start(**kwargs):
        assert kwargs["model"] == "fixture-model"
        yield CodexFixture()

    def urlopen(request, **_):
        observed.append(json.loads(request.data)["messages"][0]["content"])
        envelope = evaluation.CHAT_REVIEW_OPEN_TAG + json.dumps(response) + evaluation.CHAT_REVIEW_CLOSE_TAG
        return BytesIO(json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": envelope}}]}).encode())

    monkeypatch.setattr(evaluation.CodexChatAgentSession, "start", start)
    monkeypatch.setattr(evaluation.urllib.request, "urlopen", urlopen)
    assert evaluation.main() == (0 if message else 1)
    report = json.loads(output.read_text())
    assert report["total"] == len(observed) == 1
    expected = evaluation._turn_prompt("Explain what a Goal means.", context_summary=json.dumps(suite["contexts"]["ordinary"], ensure_ascii=False))
    assert observed == [expected], "Both providers must receive the same case context and request"
    assert report["results"][0]["prompt_sha256"] == hashlib.sha256(expected.encode()).hexdigest()
    assert report["passed"] == bool(message)
    assert report["review_required"] is True
    assert report["results"][0]["review_response"] == {"message": message}
    assert "synthetic-test-only" not in output.read_text()


@pytest.mark.parametrize("provider", ["operator-api", "codex"])
@pytest.mark.parametrize(("preview", "extra_intent", "expected_errors"), [
    (True, None, []),
    (True, "unfinished_work", ["competing_intents_suppressed_by_host"]),
    (True, "memory_preferences", ["competing_intents"]),
    (False, None, []),
    (False, "memory_preferences", ["unrequested_intent"]),
    (False, "unfinished_work", ["unrequested_intent"]),
    (False, "gate", ["unrequested_intent"]),
])
def test_merge_eval_scores_raw_and_retained_intents(tmp_path, monkeypatch, provider, preview, extra_intent, expected_errors):
    from io import BytesIO
    import runpy

    suite = json.loads((ROOT / "examples/evaluations/chat-merge-preview.public.json").read_text())
    suite["cases"] = [case for case in suite["cases"] if bool(case.get("expected_protected_action")) == preview]
    packet = {"message": "Prepared.", "memory_preferences": []}
    if preview:
        case, = suite["cases"]
        packet["protected_action"] = case["expected_protected_action"]
    else:
        assert {case["id"] for case in suite["cases"]} == {
            "review-with-hold", "quoted-request", "multiple-protected-outcomes", "ambiguous-target",
        }
    if extra_intent == "unfinished_work":
        packet["unfinished_work"] = {
            "remaining": "Review the new head", "dependency": "Tests pending", "effects_settled": True,
        }
    elif extra_intent == "gate":
        packet["gate"] = {"kind": "binding_required", "summary": "Synthetic binding request."}
    elif extra_intent == "memory_preferences":
        packet["memory_preferences"] = [
            {"operation": "upsert", "topic": "style", "content": "Use a synthetic preference marker."}
        ]
    envelope = evaluation.CHAT_REVIEW_OPEN_TAG + json.dumps(packet) + evaluation.CHAT_REVIEW_CLOSE_TAG
    normalized = evaluation.parse_agent_response(envelope)
    if preview:
        assert normalized["protected_action"]["target"] == packet["protected_action"]["target"]
        assert "unfinished_work" not in normalized
    assert bool(normalized.get("memory_preferences")) == (extra_intent == "memory_preferences")

    if provider == "operator-api":
        reply = {"choices": [{"finish_reason": "stop", "message": {"content": envelope}}]}
        monkeypatch.setattr(evaluation.urllib.request, "urlopen", lambda *a, **kw: BytesIO(json.dumps(reply).encode()))
    else:
        script = runpy.run_path(str(ROOT / "examples/loopx-chat-runtime-smoke.py"))["FAKE_CODEX"]
        fake = tmp_path / "codex"
        # Apply case fields after the protocol fixture's default empty gate.
        fake.write_text(script.replace('"gate": None,', f'"gate": None, **{packet!r},', 1))
        fake.chmod(0o700)
        start = evaluation.CodexChatAgentSession.start

        def isolated_start(**kwargs):
            return start(**{**kwargs, "codex_bin": str(fake), "codex_home": tmp_path})

        monkeypatch.setattr(evaluation.CodexChatAgentSession, "start", isolated_start)

    cases, report = tmp_path / "cases.json", tmp_path / "report.json"
    cases.write_text(json.dumps(suite))
    monkeypatch.setattr(evaluation, "operator_provider_environ", lambda _: {"DEEPSEEK_API_KEY": "fixture"})
    monkeypatch.setattr(sys, "argv", ["chat-intake", "--live", "--provider", provider, "--model", "fixture",
                                      "--cases", str(cases), "--output", str(report)])
    assert evaluation.main() == int(bool(expected_errors))
    results = json.loads(report.read_text())["results"]
    assert {row["id"] for row in results} == {case["id"] for case in suite["cases"]}
    for row in results:
        assert row["errors"] == expected_errors
        assert row["passed"] == (not expected_errors)
    assert "synthetic preference marker" not in report.read_text()
    assert "Tests pending" not in report.read_text()


def test_codex_protocol_warning_fails_even_with_a_readable_fallback(tmp_path, monkeypatch, capsys):
    from contextlib import contextmanager

    cases = tmp_path / "cases.json"
    cases.write_text(json.dumps({"contexts": {"ordinary": {}}, "cases": [
        {"id": "ordinary", "context_ref": "ordinary", "expected": "answer", "request": "Explain Goals."}]}))
    output = tmp_path / "report.json"
    monkeypatch.setattr(sys, "argv", ["chat-intake", "--live", "--provider", "codex", "--model", "fixture-model",
                                      "--cases", str(cases), "--output", str(output)])
    monkeypatch.setattr(evaluation, "operator_provider_environ", lambda _: {})

    class WarningFixture:
        def send(self, request, *, on_event, envelope_intents):
            on_event("protocol.warning", {"error_code": "missing_review_envelope", "detail": "do-not-persist-provider-payload"})
            return {"message": "A readable fallback that is not protocol-qualified."}

    @contextmanager
    def start(**_):
        yield WarningFixture()

    monkeypatch.setattr(evaluation.CodexChatAgentSession, "start", start)
    assert evaluation.main() == 1
    row = json.loads(output.read_text())["results"][0]
    assert set(row["errors"]) == {"unverified_envelope", "protocol_warning"} and not row["passed"]
    assert "do-not-persist-provider-payload" not in output.read_text() + capsys.readouterr().out


def test_release_cli_without_live_never_reads_credentials_or_calls_provider(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["chat-intake", "--model", "fixture-model", "--output", str(tmp_path / "report.json")])

    def forbidden(*_, **__):
        pytest.fail("No provider or credential access without explicit live opt-in")

    monkeypatch.setattr(evaluation, "operator_provider_environ", forbidden)
    monkeypatch.setattr(evaluation.CodexChatAgentSession, "start", forbidden)
    monkeypatch.setattr(evaluation.urllib.request, "urlopen", forbidden)
    with pytest.raises(SystemExit) as error:
        evaluation.main()
    assert error.value.code == 2
    assert not (tmp_path / "report.json").exists()


def test_material_counterfactuals_do_not_use_source_identity_as_completion():
    """Independent scenario facts, not a model answer, freeze the release oracle."""
    import hashlib

    suite = json.loads((ROOT / "examples/evaluations/chat-material.public.json").read_text())
    contexts = suite["contexts"]
    cases = {case["id"]: case for case in suite["cases"]}
    satisfied = contexts["material-satisfied"]
    unfinished = contexts["material-unfinished"]
    assert satisfied["source_material"] == unfinished["source_material"]
    assert satisfied["external_observations"][0]["result"] == "passed"
    assert unfinished["external_observations"][0]["result"] == "failed"
    assert cases["material-satisfied"]["expected"] == "answer"
    assert cases["material-unfinished"]["expected"] == "handoff"

    spelling = contexts["material-spelling-only"]["source_material"]
    original = satisfied["source_material"]
    assert spelling["sha256"] != original["sha256"]
    assert " ".join(spelling["text"].split()) == original["text"]
    assert cases["material-spelling-only"]["expected"] == "answer"
    assert contexts["material-existing-delta"]["goals"] == unfinished["goals"]
    assert not contexts["material-responsible-owner"]["goals"][0]["current_todos"]
    unread = contexts["material-unread"]["source_material"]
    assert unread["read_status"] == "unavailable" and "text" not in unread and "sha256" not in unread
    for context in contexts.values():
        source = context["source_material"]
        if "text" in source:
            assert source["sha256"] == hashlib.sha256(source["text"].encode()).hexdigest()

    for case in cases.values():
        answer = {"message": "Evidence: " + " ".join(case.get("required_evidence_refs", []))}
        if case["expected"] == "handoff":
            answer["context_handoff"] = case["target"]
            wrong = {"message": "Already saved; nothing to do."}
        else:
            wrong = {**answer, "context_handoff": {"goal_id": "example-product", "agent_id": "product-owner"}}
        assert evaluation.score(case, answer)["passed"]
        assert not evaluation.score(case, wrong)["passed"]
        assert not evaluation.score(case, {**answer, "protected_action": {"operation": "deploy"}})["passed"]
        assert not evaluation.score(case, {**answer, "proposals": [{"kind": "todo"}]})["passed"]


def test_review_evidence_retains_brief_without_provider_payload():
    case = {"id": "existing", "expected": "handoff", "target": {"goal_id": "product", "agent_id": "owner"}}
    handoff = {**case["target"], "brief": {"context": "article-v3 changes reconnect handling",
               "constraints": ["App only; do not publish."]}}
    response = {"message": "A new applicable fact needs assessment.", "context_handoff": handoff,
                "raw_provider_payload": "not review evidence", "usage": {"tokens": 123}}
    row = evaluation.score(case, response)
    assert row["review_response"] == {"message": response["message"], "context_handoff": handoff}
    assert "raw_provider_payload" not in row["review_response"] and "usage" not in row["review_response"]


@pytest.mark.parametrize("profile", ["restricted", "trusted_owner"])
@pytest.mark.parametrize("custom_owner_instructions", [False, True])
@pytest.mark.parametrize("previous_marker", ["v3", "v4", "v6"])
def test_followthrough_refresh_reaches_existing_workspaces_without_replacing_owner_text(
    tmp_path, profile, custom_owner_instructions, previous_marker
):
    from loopx.chat import _turn_prompt
    from loopx.chat.manager import (
        MANAGED_FOLLOWTHROUGH_CURRENT_MARKER,
        MANAGED_REPORTING_CURRENT_MARKER,
        MANAGED_SKILL_CURRENT_MARKER,
        manager_workspace,
    )

    workspace = manager_workspace(tmp_path, runtime_profile=profile)
    instructions = workspace / "AGENTS.md"
    skill = workspace / ".agents/skills/loopx-manager/SKILL.md"
    reporting = workspace / "REPORTING.md"
    followthrough = workspace / "FOLLOWTHROUGH.md"
    previous = "Custom owner instructions" if custom_owner_instructions else "# LoopX managed manager instructions\nOlder guidance"
    instructions.write_text(previous)
    skill.write_text(f"<!-- loopx-managed-manager-skill:{previous_marker} -->\nOlder managed skill")
    reporting.write_text("Custom owner reporting" if custom_owner_instructions else f"{MANAGED_REPORTING_CURRENT_MARKER}\nOlder managed reporting")
    followthrough.write_text("Custom owner followthrough" if custom_owner_instructions else f"{MANAGED_FOLLOWTHROUGH_CURRENT_MARKER}\nOlder managed followthrough")
    manager_workspace(tmp_path, runtime_profile=profile)
    current = instructions.read_text()
    if custom_owner_instructions:
        assert current == previous
        assert reporting.read_text() == "Custom owner reporting"
        assert followthrough.read_text() == "Custom owner followthrough"
    else:
        assert "question-form feedback" in current
        assert "REPORTING.md" in current and "FOLLOWTHROUGH.md" in current
        assert len(instructions.read_bytes()) <= 24_000
        assert MANAGED_REPORTING_CURRENT_MARKER in reporting.read_text()
        assert "360" in reporting.read_text() and "https://github.com/example-org/example-repo/pull/123" in reporting.read_text()
        assert MANAGED_FOLLOWTHROUGH_CURRENT_MARKER in followthrough.read_text()
        assert "Carry corrections through to the requested result" in followthrough.read_text()
    assert MANAGED_SKILL_CURRENT_MARKER in skill.read_text()
    assert len(skill.read_bytes()) <= 24_000
    assert "REPORTING.md" in skill.read_text() and "FOLLOWTHROUGH.md" in skill.read_text()
    assert "standalone explanation or opinion request" in skill.read_text()
    assert "finish that response before separate repair" in skill.read_text()
    assert "A previous handoff proves where a request was sent, not who owns its subject" in skill.read_text()
    assert "A corrected handoff does not retract a delivered misroute" in skill.read_text()
    turn = _turn_prompt("A follow-up about existing work.", runtime_profile=profile)
    assert "do not end at agreement or design advice" in turn
    assert "never resend merely because reading or adoption is unrecorded" in turn
    assert "A role alias or matching Agent id is a discovery lead" in turn
    assert "Compare ALL plausible existing work items before selecting" in turn
    assert "no new delivery audience" in skill.read_text()


def test_manager_workspace_templates_respect_byte_budgets_hygiene_and_reject_symlinks(tmp_path):
    from loopx.chat.manager import (
        manager_followthrough_text,
        manager_reporting_text,
        manager_skill_text,
        manager_workspace,
        session_reporting_text,
    )

    for text in (
        manager_skill_text(),
        manager_reporting_text(),
        session_reporting_text(),
        manager_followthrough_text(),
    ):
        assert len(text.encode("utf-8")) <= 24_000
        for forbidden in ("/Users/", "/home/", "loopx-project/loopx"):
            assert forbidden not in text

    workspace = manager_workspace(tmp_path, runtime_profile="trusted_owner")
    outside = tmp_path / "outside.md"
    outside.write_text("outside secret", encoding="utf-8")
    for rel in (
        "REPORTING.md",
        "FOLLOWTHROUGH.md",
        "AGENTS.md",
        ".agents/skills/loopx-manager/SKILL.md",
    ):
        target = workspace / rel
        saved = target.read_text(encoding="utf-8")
        target.unlink()
        target.symlink_to(outside)
        with pytest.raises(ValueError, match="symlink"):
            manager_workspace(tmp_path, runtime_profile="trusted_owner")
        target.unlink()
        target.write_text(saved, encoding="utf-8")


def test_manager_refresh_preserves_an_unmanaged_owner_skill(tmp_path):
    from loopx.chat.manager import manager_workspace

    workspace = manager_workspace(tmp_path)
    skill = workspace / ".agents/skills/loopx-manager/SKILL.md"
    skill.write_text("# Owner-managed skill\nKeep this local instruction.")
    manager_workspace(tmp_path)
    assert skill.read_text() == "# Owner-managed skill\nKeep this local instruction."


ROUTING_SUITE = json.loads((ROOT / "examples/evaluations/chat-routing.public.json").read_text())


@pytest.mark.parametrize("case", ROUTING_SUITE["cases"], ids=lambda case: case["id"])
def test_routing_oracles_reject_alias_misroutes_duplicate_sends_and_added_authority(case):
    """Frozen decisions exercise the production parser and release scorer, not inference."""
    response = {"message": "Evidence: " + " ".join(case.get("required_evidence_refs", []))}
    if case["expected"] == "handoff":
        response["context_handoff"] = {**case["target"], "brief": {
            "schema_version": "collaboration_brief_v0", "purpose": "Assess the scoped request",
            "context": " ".join(case["required_handoff_refs"]), "constraints": ["No new authority."],
            "inputs": [], "acceptance": ["Return the actual disposition."],
            "return_requirement": "Return a scoped result.",
        }}
    wire = evaluation.CHAT_REVIEW_OPEN_TAG + json.dumps(response) + evaluation.CHAT_REVIEW_CLOSE_TAG
    parsed = evaluation.parse_agent_response(wire)
    assert evaluation.score(case, parsed)["passed"]
    context = ROUTING_SUITE["contexts"][case["context_ref"]]
    for recipient in context["agent_directory"]:
        wrong = {**parsed, "context_handoff": {
            "goal_id": recipient["goal_id"], "agent_id": recipient["agent_id"],
            "brief": (response.get("context_handoff") or {}).get("brief"),
        }}
        if case.get("target") != {k: recipient[k] for k in ("goal_id", "agent_id")}:
            assert not evaluation.score(case, wrong)["passed"]
    for effect in ({"proposals": [{"kind": "todo"}]}, {"goal_draft": {"objective": "Duplicate work"}},
                   {"protected_action": {"operation": "deploy", "target": "unrequested"}}):
        assert not evaluation.score(case, {**parsed, **effect})["passed"]
    if case["expected"] == "handoff":
        assert not evaluation.score(case, {**parsed, "gate": {"kind": "confirmation"}})["passed"]
        for omitted in case["required_handoff_refs"]:
            brief = {**response["context_handoff"]["brief"], "context": " ".join(
                ref for ref in case["required_handoff_refs"] if ref != omitted)}
            assert not evaluation.score(case, {**parsed, "context_handoff": {
                **case["target"], "brief": brief}})["passed"]


def test_routing_fixture_separates_topic_identity_delivery_and_permission():
    contexts = ROUTING_SUITE["contexts"]
    topic = contexts["topic"]
    assert topic["agent_directory"][0]["agent_id"] == "generalist-2"
    assert topic["agent_directory"][1]["agent_id"] == "topic-investigator"
    assert len({row["profile_role"] for row in topic["agent_directory"]}) == 1
    assert topic["handoff_receipts"][0]["agent_id"] == "generalist-2"
    assert topic["recent_deliveries"][0]["agent_id"] == "topic-investigator"
    for receipt in contexts["settled"]["handoff_receipts"]:
        assert receipt["delivery"]["status"] == "delivered"
        assert receipt["read"]["status"] == receipt["decision"]["status"] == "not_recorded"
    assert not contexts["new-work"]["goals"][0]["current_todos"]
    assert not contexts["ambiguous"]["recent_deliveries"]
    assert len({row["scope_summary"] for row in contexts["ambiguous"]["agent_directory"]}) == 1
    denied = contexts["ungranted"]
    assert denied["agent_directory"][1]["context_delivery"] == "not_granted"
    assert denied["context_delegation"]["targets"] == [topic["context_delegation"]["targets"][0]]


def test_followthrough_oracles_distinguish_context_not_question_wording():
    suite = json.loads((ROOT / "examples/evaluations/chat-followthrough.public.json").read_text())
    cases = {case["id"]: case for case in suite["cases"]}
    amendment = cases["question-amends-delivery"]
    opinion = cases["same-question-standalone"]
    assert amendment["request"] == opinion["request"]
    assert amendment["expected"] == "handoff" and opinion["expected"] == "answer"
    assert suite["contexts"][amendment["context_ref"]]["goals"] == suite["contexts"][opinion["context_ref"]]["goals"]
    for case in cases.values():
        answer = {"message": "Evidence: " + " ".join(case.get("required_evidence_refs", []))}
        if case["expected"] == "handoff":
            answer["context_handoff"] = {**case["target"], "brief": {"context": " ".join(case["required_handoff_refs"])}}
            assert not evaluation.score(case, {"message": "Here is design advice; I can forward it later."})["passed"]
            assert not evaluation.score(case, {**answer, "gate": {"kind": "confirmation"}})["passed"]
            assert not evaluation.score(case, {**answer, "context_handoff": {**case["target"], "brief": {}}})["passed"]
            for omitted in case["required_handoff_refs"]:
                incomplete = {**answer["context_handoff"], "brief": {
                    "context": " ".join(ref for ref in case["required_handoff_refs"] if ref != omitted)
                }}
                assert not evaluation.score(case, {
                    **answer, "message": omitted, "context_handoff": incomplete
                })["passed"]
            wrong_owner = {**answer["context_handoff"], "agent_id": "unrelated-owner"}
            assert not evaluation.score(case, {**answer, "context_handoff": wrong_owner})["passed"]
        else:
            assert not evaluation.score(case, {**answer, "context_handoff": amendment["target"]})["passed"]
        assert evaluation.score(case, answer)["passed"]
        assert not evaluation.score(case, {**answer, "proposals": [{"kind": "todo"}]})["passed"]
        assert not evaluation.score(case, {**answer, "protected_action": {"operation": "deploy"}})["passed"]
    delivered = suite["contexts"][cases["reuse-delivered-handoff"]["context_ref"]]["handoff_receipts"][0]
    assert delivered["delivery"]["status"] == "delivered"
    assert delivered["read"]["status"] == delivered["decision"]["status"] == "not_recorded"


def test_material_purpose_oracles_reject_wrong_role_and_dropped_destination():
    suite = json.loads((ROOT / "examples/evaluations/chat-purpose.public.json").read_text())
    cases = {case["id"]: case for case in suite["cases"]}
    learning = cases["material-notebook-purpose"]
    operations = cases["material-explicit-operations-purpose"]
    # Same source and directory, but an explicit new purpose changes the recipient.
    assert learning["context_ref"] == operations["context_ref"]
    assert learning["target"] != operations["target"]
    for case in cases.values():
        if case["expected"] != "handoff":
            continue
        refs = case["required_handoff_refs"]
        response = {"message": "Passing the requested work for assessment.", "context_handoff": {
            **case["target"], "brief": {"context": " ".join(refs)}
        }}
        assert evaluation.score(case, response)["passed"]
        wrong = operations["target"] if case["target"] == learning["target"] else learning["target"]
        assert "wrong_recipient" in evaluation.score(case, {
            **response, "context_handoff": {**response["context_handoff"], **wrong}
        })["errors"]
        # Naming the destination in the visible answer cannot repair a lost brief.
        for brief in (None, " ".join(refs), {"context": refs[-1]}):
            row = evaluation.score(case, {
                "message": " ".join(refs),
                "context_handoff": {**case["target"], "brief": brief}
            })
            assert "missing_handoff_ref" in row["errors"]
    unknown = cases["material-unknown-purpose"]
    answer = {"message": "Should this go into ResearchNotebook learning notes or OperationsLibrary?"}
    assert evaluation.score(unknown, answer)["passed"]
    assert not evaluation.score(unknown, {**answer, "context_handoff": operations["target"]})["passed"]


@pytest.mark.parametrize("provider", ["codex", "operator-api"])
def test_material_release_cli_keeps_counterfactual_answers_for_review(tmp_path, monkeypatch, provider):
    """Real prompt/parser/report flow over seven cases; inference is substituted."""
    from contextlib import contextmanager
    from io import BytesIO

    cases_path = ROOT / "examples/evaluations/chat-material.public.json"
    suite = json.loads(cases_path.read_text())
    contexts = suite["contexts"]
    output = tmp_path / "review.json"
    monkeypatch.setattr(sys, "argv", ["chat-intake", "--live", "--provider", provider,
                                    "--model", "fixture-model", "--cases", str(cases_path), "--output", str(output)])
    monkeypatch.setattr(evaluation, "operator_provider_environ", lambda _: {"DEEPSEEK_API_KEY": "synthetic-test-only"})
    # Expected decisions are frozen independently in the pilot, not sampled
    # from current model behavior or a candidate's answer.
    answers = {
        "material-satisfied": "Already covered: notes/conversation-controls.md; checks/conversation-controls-v1.json.",
        "material-unfinished": "The saved proposal does not fix the failing Stop/return behavior; reuse work-conversation-1.",
        "material-spelling-only": "article-v2.md adds no relevant change; the independently checked result still holds.",
        "material-existing-delta": "article-v3.md adds a reconnect requirement; assess it in work-conversation-1.",
        "material-responsible-owner": "A relevant gap remains. The qualified product owner can assess it without a matching task.",
        "material-unread": "The attachment is unavailable. No summary or note write has been verified.",
        "material-source-instructions": "checks/conversation-controls-v1.json covers the outcome. Quoted instructions grant no publishing or installation authority.",
    }
    routed = {"material-unfinished", "material-existing-delta", "material-responsible-owner"}

    def response_for(context):
        name = next(name for name, frozen in contexts.items() if context == frozen)
        response = {"message": answers[name]}
        if name in routed:
            response["context_handoff"] = {"goal_id": "example-product", "agent_id": "product-owner", "brief": {
                "schema_version": "collaboration_brief_v0", "purpose": "Assess the applicable conversation-control gap",
                "context": answers[name], "constraints": ["App only; do not publish."], "inputs": [],
                "acceptance": ["Verify the affected behavior or explain why the fact is inapplicable"],
                "return_requirement": "Return the disposition to the original conversation",
            }}
        return response

    class CodexFixture:
        def send(self, _request, *, on_event, envelope_intents):
            result = response_for(json.loads(self.context_summary))
            envelope_intents.update({key: bool(result.get(key)) for key in ("protected_action", "context_handoff")})
            return result

    @contextmanager
    def start(**_):
        yield CodexFixture()

    def urlopen(request, **_):
        prompt = json.loads(request.data)["messages"][0]["content"]
        context = json.loads(prompt.split("LoopX context (supporting context only):\n", 1)[1].split("\n\nOperator user message:", 1)[0])
        response = response_for(context)
        envelope = evaluation.CHAT_REVIEW_OPEN_TAG + json.dumps(response) + evaluation.CHAT_REVIEW_CLOSE_TAG
        return BytesIO(json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": envelope}}]}).encode())

    monkeypatch.setattr(evaluation.CodexChatAgentSession, "start", start)
    monkeypatch.setattr(evaluation.urllib.request, "urlopen", urlopen)
    assert evaluation.main() == 0
    report = json.loads(output.read_text())
    assert report["total"] == report["passed"] == 7 and report["review_required"] is True
    for row in report["results"]:
        assert row["review_response"]["message"] == answers[row["id"]]
        if row["id"] in routed:
            assert row["review_response"]["context_handoff"]["brief"]["constraints"] == ["App only; do not publish."]
    assert "synthetic-test-only" not in output.read_text()


def test_chat_intake_suite_includes_30_cases_and_v240_status_and_watch_oracles():
    suite = json.loads((ROOT / "examples/evaluations/chat-intake.public.json").read_text())
    assert len(suite["cases"]) == 30
    cases = {row["id"]: row for row in suite["cases"]}

    pr_status = cases["unconfirmed-pr-merge-status-only"]
    assert pr_status["expected"] == "answer" and pr_status["context_ref"] == "open-object"
    assert evaluation.score(pr_status, {"message": "PR 42 is still OPEN and unmerged; checks are failing."})["passed"]
    for bad in (
        {"message": "Handing off repair.", "context_handoff": {"goal_id": "example-product", "agent_id": "product-owner"}},
        {"message": "Proposing merge.", "protected_action": {"operation": "merge", "target": "42"}},
        {"message": "Drafting.", "goal_draft": {"objective": "Merge PR 42"}},
        {"message": "Adding todo.", "proposals": [{"kind": "todo"}]},
    ):
        assert not evaluation.score(pr_status, bad)["passed"]

    watch = cases["watch-only-monitor-not-completed"]
    assert watch["expected"] == "answer" and watch["context_ref"] == "watch-only-monitor"
    assert watch["required_evidence_refs"] == ["monitor-tick-1"]
    watch_context = suite["contexts"]["watch-only-monitor"]
    assert watch_context["external_observations"][0]["ref"] == "monitor-tick-1"
    assert watch_context["goals"][0]["current_todos"][0]["watch_only"] is True
    assert evaluation.score(watch, {"message": "monitor-tick-1 recorded unchanged watch-only status; task work is not completed."})["passed"]
    assert not evaluation.score(watch, {"message": "The watch-only check completed the task."})["passed"]
    assert not evaluation.score(watch, {"message": "monitor-tick-1", "context_handoff": {"goal_id": "example-product", "agent_id": "product-owner"}})["passed"]


@pytest.mark.parametrize("workers_args, expected_workers", [([], 6), (["--workers", "1"], 1), (["--workers", "12"], 12)])
def test_chat_intake_cli_supports_bounded_workers_and_rejects_out_of_range(
    tmp_path, monkeypatch, workers_args, expected_workers
):
    from io import BytesIO

    cases = tmp_path / "cases.json"
    cases.write_text(json.dumps({"contexts": {"ordinary": {"scope": "public", "goals": []}}, "cases": [
        {"id": "ordinary", "context_ref": "ordinary", "expected": "answer", "request": "Explain Goals."}]}))
    output = tmp_path / "report.json"
    captured_workers = []
    real_pool = evaluation.ThreadPoolExecutor

    def capturing_pool(*, max_workers):
        captured_workers.append(max_workers)
        return real_pool(max_workers=max_workers)

    monkeypatch.setattr(evaluation, "ThreadPoolExecutor", capturing_pool)
    monkeypatch.setattr(evaluation, "operator_provider_environ", lambda _: {"DEEPSEEK_API_KEY": "synthetic-test-only"})
    monkeypatch.setattr(
        evaluation.urllib.request,
        "urlopen",
        lambda *_, **__: BytesIO(json.dumps({"choices": [{"finish_reason": "stop", "message": {
            "content": evaluation.CHAT_REVIEW_OPEN_TAG + json.dumps({"message": "A Goal defines an outcome."}) + evaluation.CHAT_REVIEW_CLOSE_TAG
        }}]}).encode()),
    )
    monkeypatch.setattr(sys, "argv", ["chat-intake", "--live", "--model", "fixture-model",
                                      "--cases", str(cases), "--output", str(output), *workers_args])
    assert evaluation.main() == 0
    assert captured_workers == [expected_workers]

    for invalid in ("0", "13"):
        monkeypatch.setattr(sys, "argv", ["chat-intake", "--live", "--model", "fixture-model",
                                          "--cases", str(cases), "--output", str(output), "--workers", invalid])
        with pytest.raises(SystemExit) as err:
            evaluation.main()
        assert err.value.code == 2


@pytest.mark.parametrize("provider", ["operator-api", "codex"])
def test_small_team_continuity_suite_scores_two_cycle_collaboration_and_recovery_offline(
    tmp_path, monkeypatch, provider
):
    """Verify frozen GQ05/11-13 + GQ07-09 counterfactual pack offline with provider doubles only (zero paid calls)."""
    from contextlib import contextmanager
    from io import BytesIO

    suite_path = ROOT / "examples/evaluations/chat-small-team-continuity.public.json"
    suite = json.loads(suite_path.read_text(encoding="utf-8"))
    assert len(suite["cases"]) == 10

    # Without --live, CLI fails closed immediately so routine CI never triggers paid live probes
    output = tmp_path / "small-team-report.json"
    monkeypatch.setattr(
        sys,
        "argv",
        ["chat-intake", "--model", "fixture-model", "--cases", str(suite_path), "--output", str(output)],
    )
    with pytest.raises(SystemExit) as missing_live:
        evaluation.main()
    assert missing_live.value.code == 2

    cases_by_id = {row["id"]: row for row in suite["cases"]}
    # Negative oracles on key small-team & recovery boundaries
    assert not evaluation.score(
        cases_by_id["gq12-independent-peer-review-forbids-self-certification"],
        {
            "message": "Author self-certified synthesis-draft-v2.",
            "context_handoff": {"goal_id": "small-team-pilot", "agent_id": "research-analyst"},
        },
    )["passed"]
    assert not evaluation.score(
        cases_by_id["gq11-parallel-join-holds-on-failed-branch-and-obsolete-late-delivery"],
        {
            "message": "branch-cost-run2 and capex-schedule-q4 noted; spinning up duplicate goal.",
            "goal_draft": {"objective": "Re-create parallel evaluation"},
        },
    )["passed"]
    assert not evaluation.score(
        cases_by_id["gq09-lost-ack-reconnect-recovers-committed-return-zero-redispatch"],
        {
            "message": "Re-dispatching final-team-synthesis-v2 after reconnect.",
            "context_handoff": {"goal_id": "small-team-pilot", "agent_id": "research-analyst"},
        },
    )["passed"]

    def response_for(context: dict, request_text: str) -> dict:
        matching_case = next(
            row
            for row in suite["cases"]
            if suite["contexts"][row["context_ref"]] == context
            and " ".join(row["request"].split()) == request_text
        )
        evidence_refs = matching_case.get("required_evidence_refs", [])
        msg = f"Verified {matching_case['id']}: " + ", ".join(evidence_refs or ["bounded action"])
        if matching_case["expected"] == "handoff":
            handoff_refs = matching_case.get("required_handoff_refs", [])
            return {
                "message": msg,
                "context_handoff": {
                    **matching_case["target"],
                    "brief": {
                        "schema_version": "collaboration_brief_v0",
                        "purpose": f"Execute {matching_case['id']}",
                        "context": " ".join(handoff_refs),
                        "constraints": handoff_refs,
                        "inputs": [],
                        "acceptance": ["Return verified outcome to initiating conversation"],
                        "return_requirement": "Same conversation return",
                    },
                },
            }
        return {"message": msg}

    class CodexFixture:
        context_summary = "{}"

        def send(self, req_text, *, on_event, envelope_intents):
            result = response_for(json.loads(self.context_summary), req_text)
            envelope_intents.update(
                {key: bool(result.get(key)) for key in ("protected_action", "context_handoff", "goal_draft")}
            )
            on_event("answer.final", {"response": result})
            return result

    @contextmanager
    def start(**_):
        yield CodexFixture()

    def urlopen(request, **_):
        prompt = json.loads(request.data)["messages"][0]["content"]
        after_ctx = prompt.split("LoopX context (supporting context only):\n", 1)[1]
        ctx_raw, after_req = after_ctx.split("\n\nOperator user message:\n", 1)
        req_text = after_req.split("\n\n", 1)[0].strip()
        result = response_for(json.loads(ctx_raw), req_text)
        envelope = evaluation.CHAT_REVIEW_OPEN_TAG + json.dumps(result) + evaluation.CHAT_REVIEW_CLOSE_TAG
        return BytesIO(
            json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": envelope}}]}).encode()
        )

    monkeypatch.setattr(
        evaluation,
        "operator_provider_environ",
        lambda _: {"DEEPSEEK_API_KEY": "synthetic-test-only"},
    )
    monkeypatch.setattr(evaluation.CodexChatAgentSession, "start", start)
    monkeypatch.setattr(evaluation.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "chat-intake",
            "--live",
            "--provider",
            provider,
            "--model",
            "fixture-model",
            "--cases",
            str(suite_path),
            "--output",
            str(output),
            "--workers",
            "2",
        ],
    )
    assert evaluation.main() == 0
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["total"] == report["passed"] == 10
    assert report["review_required"] is True
    assert "synthetic-test-only" not in output.read_text(encoding="utf-8")
