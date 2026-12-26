"""Scoped pack-to-process journey with actual files and a disposable child."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest
from loopx.control_plane.collaboration.action_store import (
    AUTHENTICATED_LARK_CARD_CALLBACK,
    HUMAN_ACTOR_CLASS,
    ChatActionStore,
)
from loopx.control_plane.effect_runtime import EffectRuntimeRejected

from loopx.capabilities.benchmark_toolkit.trajectory_assessment_store import (
    PackUnavailable,
    cancel_pack,
    discover,
    execute_pack,
    inspect_pack,
    read_citation,
    register_pack,
)


def _write_synthetic_codex(directory, stem: str, script_body: str) -> str:
    """Create a directly spawnable synthetic codex executable on POSIX and Windows."""
    from tests.control_plane.host_process_fixture import write_python_host_fixture

    shebang = "#!python" if os.name == "nt" else f"#!{sys.executable}"
    return str(write_python_host_fixture(directory / stem, f"{shebang}\n{script_body}"))


@pytest.fixture
def pack(tmp_path):
    sources = tmp_path / "sources"
    sources.mkdir()
    evidence = "Prior question\nThe native measurement did not improve utility · 原始测量。\n".encode(
        "utf-8"
    )
    (sources / "result.txt").write_bytes(evidence)
    data = {
        "schema_version": "trajectory_assessment_input_v1",
        "scope": dict(
            goal_id="solver",
            case_id="case",
            run_id="run",
            revision="fixed",
            window="one episode · 观察窗口",
        ),
        "objective": "Improve native utility · 原始目标",
        "selection": dict(
            rule="synthetic complete population", population_episodes=1, exhaustive=True
        ),
        "sources": [
            dict(
                id="source",
                artifact="result.txt",
                artifact_sha256=hashlib.sha256(evidence).hexdigest(),
                first_line=2,
                text=evidence.decode().split("\n")[1],
            )
        ],
        "episodes": [
            dict(
                id="episode",
                question="Does it help?",
                source_ids=["source"],
                eligible_metrics=["benefit_test"],
            )
        ],
    }
    input_path = tmp_path / "input.json"
    input_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    scope = dict(runtime_root=tmp_path / "runtime", owner_goal_id="research-owner")
    registered = register_pack(
        **scope, input_path=input_path, source_root=sources, title="Case · 原始目标"
    )
    operation = {
        **scope,
        "pack_id": registered["pack_id"],
        "analysis_key": registered["analysis_key"],
    }
    output = {
        "assessments": [
            dict(
                episode_id="episode",
                metric="benefit_test",
                verdict="yes",
                reason="A negative native test still tests benefit · 负向测量。",
                citations=[dict(source_id="source", first_line=2, last_line=2)],
            )
        ],
        "limitations": ["Synthetic process; not model quality evidence"],
        "synthesis": {
            "summary": {"text": "A valid negative result narrows the next investigation.", "episode_ids": ["episode"],
                        "citations": [dict(source_id="source", first_line=2, last_line=2)]},
            "findings": [], "next_experiments": [],
        },
    }
    executable = _write_synthetic_codex(
        tmp_path,
        "codex-fixture",
        f"""import json,sys
from pathlib import Path
assert "\\u539f\\u59cb\\u76ee\\u6807" in sys.stdin.buffer.read().decode("utf-8")
Path(sys.argv[sys.argv.index('-o')+1]).write_bytes({json.dumps(output, ensure_ascii=False).encode("utf-8")!r})
sys.stderr.buffer.write("\\u5408\\u6210\\u8bca\\u65ad".encode("utf-8"))
sys.stdout.buffer.write((json.dumps({{'type':'turn.completed','message':'\\u5206\\u6790\\u5b8c\\u6210','usage':{{'input_tokens':10,'output_tokens':2}}}},ensure_ascii=False)+'\\n').encode("utf-8"))
""",
    )
    return scope, operation, registered, input_path, sources, executable


def test_scope_discovery_execute_read_citation_and_changed_source_history(pack):
    scope, operation, registered, _, sources, provider = pack
    listing = discover(**scope)
    assert listing["default_pack_id"] == registered["pack_id"]
    assert listing["packs"][0]["owner_goal_id"] == "research-owner"
    assert (
        listing["packs"][0]["scope"]["goal_id"] == "solver"
    )  # never relabel owner as analyzed solver
    assert "sources" not in listing["packs"][0]
    before = inspect_pack(**scope)
    assert before["owner_goal_id"] == "research-owner" and before["scope"]["goal_id"] == "solver"
    assert before["job"] is None and before["result"] is None
    assert not list(
        (scope["runtime_root"] / "benchmark" / "trajectory-assessments").glob(
            "*/jobs/*"
        )
    )
    assert execute_pack(**operation, codex=provider)["status"] == "succeeded"
    view = inspect_pack(**scope)
    assert view["result"]["metrics"][1]["yes"] == 1
    assert "directory" not in view["job"] and "process_id" not in view["job"]
    assert execute_pack(**operation, codex="must-not-run")["reused"] is True
    citation = read_citation(**operation, source_id="source", first_line=2, last_line=2)
    assert (
        citation["text"]
        == "The native measurement did not improve utility · 原始测量。"
    )
    with pytest.raises(PackUnavailable, match="citation_not_in_result"):
        read_citation(**operation, source_id="source", first_line=1, last_line=2)

    (sources / "result.txt").write_text("changed", encoding="utf-8")
    assert discover(**scope)["packs"][0]["reason_code"] == "source_changed"
    with pytest.raises(PackUnavailable, match="source_changed"):
        execute_pack(**operation, codex="must-not-run")
    historical = inspect_pack(**scope)
    assert (
        historical["applicability"] == "historical"
        and historical["result"] == view["result"]
    )
    assert (
        read_citation(**operation, source_id="source", first_line=2, last_line=2)[
            "text"
        ]
        == citation["text"]
    )


def test_repeated_artifact_excerpts_share_one_fresh_read(pack, monkeypatch):
    scope, _, _, input_path, sources, _ = pack
    data = json.loads(input_path.read_text())
    data["sources"].append({**data["sources"][0], "id": "prior", "first_line": 1, "text": "Prior question"})
    data["episodes"][0]["source_ids"].append("prior")
    input_path.write_text(json.dumps(data))
    from loopx.capabilities.benchmark_toolkit import trajectory_assessment_store as store

    calls = []
    original = store.read_regular_bytes

    def observed(path, **kwargs):
        if path == sources / "result.txt":
            calls.append(path)
        return original(path, **kwargs)

    monkeypatch.setattr(store, "read_regular_bytes", observed)
    registered = register_pack(**scope, input_path=input_path, source_root=sources, title="Multiple excerpts")
    assert len(calls) == 1
    calls.clear()
    before = inspect_pack(**scope, pack_id=registered["pack_id"])
    assert before["availability"] == "available" and len(calls) == 1
    # No cross-request cache: same-length replacement with restored timestamps
    # must still invalidate the pack, rather than trusting path/size/mtime.
    path = sources / "result.txt"
    stat = path.stat()
    original_bytes = original(path, reject_hardlinks=False)
    path.write_bytes(original_bytes.replace(b"Prior", b"Other"))
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    calls.clear()
    after = inspect_pack(**scope, pack_id=registered["pack_id"])
    assert after["reason_code"] == "source_changed" and len(calls) == 1


@pytest.mark.parametrize("correction,reason", [
    ({"artifact_sha256": "0" * 64}, "source_changed"),
    ({"text": "An unsupported second excerpt"}, "excerpt_mismatch"),
])
def test_shared_artifact_does_not_skip_later_digest_or_excerpt(pack, correction, reason):
    scope, _, _, input_path, sources, _ = pack
    data = json.loads(input_path.read_text())
    data["sources"].append({**data["sources"][0], "id": "later", **correction})
    data["episodes"][0]["source_ids"].append("later")
    input_path.write_text(json.dumps(data))
    with pytest.raises(PackUnavailable, match=reason):
        register_pack(**scope, input_path=input_path, source_root=sources, title="Invalid later excerpt")


def test_continuation_reuses_identical_excerpts_despite_other_capture_bytes(pack):
    scope, operation, registered, path, sources, provider = pack
    assert execute_pack(**operation, codex=provider)["status"] == "succeeded"
    original = inspect_pack(**scope, pack_id=registered["pack_id"])["result"]
    old_directory = next((scope["runtime_root"] / "benchmark" / "trajectory-assessments").glob("*/jobs")) / operation["analysis_key"]
    old_bytes = {p.name: p.read_bytes() for p in old_directory.iterdir() if p.is_file()}
    evidence = (sources / "result.txt").read_bytes() + b"Unselected capture metadata changed\n"
    (sources / "result.txt").write_bytes(evidence)
    data = json.loads(path.read_text())
    data["scope"]["revision"] = "capture-2"
    data["sources"][0]["artifact_sha256"] = hashlib.sha256(evidence).hexdigest()
    path.write_text(json.dumps(data))
    successor = register_pack(**scope, input_path=path, source_root=sources, title="Updated capture", base_pack_id=registered["pack_id"])
    assert register_pack(**scope, input_path=path, source_root=sources, title="Updated capture", base_pack_id=registered["pack_id"])["pack_id"] == successor["pack_id"]
    before = inspect_pack(**scope)
    assert before["job"] is None and before["result"] is None
    assert before["continuation"]["can_reuse"] is True
    assert before["continuation"]["sources"] == dict(added=[], revised=[], removed=[])
    new_operation = {**scope, "pack_id": successor["pack_id"], "analysis_key": successor["analysis_key"]}
    completed = execute_pack(**new_operation, codex="must-not-run")
    assert completed["reused"] and completed["reused_from_analysis_key"] == operation["analysis_key"]
    reused_output = json.loads((old_directory.parent / successor["analysis_key"] / "model-output.json").read_text())
    assert set(reused_output) == {"assessments", "limitations", "synthesis"}
    assert reused_output["synthesis"] == original["synthesis"]
    view = inspect_pack(**scope)
    assert view["result"]["scope"]["revision"] == "capture-2"
    assert view["result"]["metrics"] == original["metrics"]
    assert view["result"]["evidence_manifest"][0]["artifact_sha256"] == data["sources"][0]["artifact_sha256"]
    assert read_citation(**new_operation, source_id="source", first_line=2, last_line=2)["applicability"] == "current"
    assert all((old_directory / name).read_bytes() == contents for name, contents in old_bytes.items())


def test_new_evidence_reassesses_old_judgments_and_complete_denominator(pack, tmp_path):
    scope, operation, registered, path, sources, provider = pack
    execute_pack(**operation, codex=provider)
    previous = inspect_pack(**scope)["result"]
    data = json.loads(path.read_text())
    later = b"The earlier proxy was not representative; no native test occurred.\n"
    (sources / "later.txt").write_bytes(later)
    data["sources"].append(dict(id="later", artifact="later.txt", artifact_sha256=hashlib.sha256(later).hexdigest(), first_line=1, text=later.decode().strip()))
    data["episodes"][0]["source_ids"].append("later")
    data["episodes"].append(dict(id="follow-up", question="Did follow-up test utility?", source_ids=["later"], eligible_metrics=["benefit_test"]))
    data["selection"]["population_episodes"] = 2
    data["scope"].update(revision="corrected", window="original and later evidence")
    path.write_text(json.dumps(data))
    successor = register_pack(**scope, input_path=path, source_root=sources, title="Later evidence", base_pack_id=registered["pack_id"])
    before = inspect_pack(**scope)
    assert before["continuation"]["can_reuse"] is False
    assert before["continuation"]["reassessed_episode_ids"] == ["episode", "follow-up"]
    assert before["continuation"]["new_pair_count"] == 1
    assert before["continuation"]["compared_pair_count"] is None
    revised = {"assessments": [dict(episode_id=e, metric="benefit_test", verdict=v, reason="Later evidence corrects the earlier interpretation", citations=[dict(source_id="later", first_line=1, last_line=1)] if v != "unknown" else []) for e, v in [("episode", "no"), ("follow-up", "unknown")]], "limitations": ["Synthetic counterevidence"]}
    revised["synthesis"] = {"summary": {"text": "The earlier interpretation was refuted by later evidence.", "episode_ids": ["episode"],
                                      "citations": [dict(source_id="later", first_line=1, last_line=1)]}, "findings": [], "next_experiments": []}
    executable = tmp_path / "reassessment"
    executable.write_text(f"#!{sys.executable}\nimport sys\nfrom pathlib import Path\nprompt=sys.stdin.read()\nassert 'The earlier proxy' in prompt and '原始测量' in prompt\nPath(sys.argv[sys.argv.index('-o')+1]).write_text({json.dumps(revised)!r})\n")
    executable.chmod(0o700)
    new_operation = {**scope, "pack_id": successor["pack_id"], "analysis_key": successor["analysis_key"]}
    execute_pack(**new_operation, codex=str(executable))
    view = inspect_pack(**scope)
    benefit = next(row for row in view["result"]["metrics"] if row["metric"] == "benefit_test")
    assert (benefit["yes"], benefit["no"], benefit["unknown"], benefit["eligible"]) == (0, 1, 1, 2)
    assert view["continuation"]["verdict_changes"] == [dict(episode_id="episode", metric="benefit_test", before="yes", after="no")]
    assert view["continuation"]["compared_pair_count"] == 1
    assert inspect_pack(**scope, pack_id=registered["pack_id"])["result"] == previous


def test_disjoint_research_units_have_zero_comparisons_without_overwriting_prior_result(pack, tmp_path):
    scope, operation, registered, path, sources, provider = pack
    execute_pack(**operation, codex=provider)
    previous = inspect_pack(**scope)["result"]
    old_files = {p: p.read_bytes() for p in scope["runtime_root"].glob("benchmark/trajectory-assessments/*/jobs/*/*") if p.is_file()}
    raw = json.loads(next(p for p in old_files if p.name == "model-output.json").read_text())
    data = json.loads(path.read_text())
    data["scope"]["revision"] = "different-research-unit"
    data["episodes"][0]["id"] = "new-question"
    raw["assessments"][0]["episode_id"] = "new-question"
    raw["synthesis"]["summary"]["episode_ids"] = ["new-question"]
    path.write_text(json.dumps(data))
    successor = register_pack(**scope, input_path=path, source_root=sources, title="Different research unit", base_pack_id=registered["pack_id"])
    assert inspect_pack(**scope)["continuation"]["compared_pair_count"] is None
    executable = tmp_path / "disjoint-output-fixture"
    executable.write_text(f"#!{sys.executable}\nimport sys\nfrom pathlib import Path\nsys.stdin.read()\nPath(sys.argv[sys.argv.index('-o')+1]).write_text({json.dumps(raw)!r})\n")
    executable.chmod(0o700)
    execute_pack(**scope, pack_id=successor["pack_id"], analysis_key=successor["analysis_key"], codex=str(executable))
    delta = inspect_pack(**scope)["continuation"]
    assert (delta["compared_pair_count"], delta["new_pair_count"], delta["removed_pair_count"]) == (0, 1, 1)
    assert delta["verdict_changes"] == []
    assert inspect_pack(**scope, pack_id=registered["pack_id"])["result"] == previous
    assert all(p.read_bytes() == content for p, content in old_files.items())


def test_continuation_does_not_cross_owner_run_or_revoked_source(pack, tmp_path):
    scope, operation, registered, path, sources, provider = pack
    execute_pack(**operation, codex=provider)
    data = json.loads(path.read_text())
    data["scope"]["run_id"] = "unrelated"
    path.write_text(json.dumps(data))
    with pytest.raises(EffectRuntimeRejected, match="different Goal/case/run"):
        register_pack(**scope, input_path=path, source_root=sources, title="Wrong run", base_pack_id=registered["pack_id"])
    with pytest.raises(PackUnavailable, match="pack_not_registered"):
        register_pack(**{**scope, "owner_goal_id": "other-owner"}, input_path=path, source_root=sources, title="Wrong owner", base_pack_id=registered["pack_id"])
    data["scope"].update(run_id="run", revision="current")
    path.write_text(json.dumps(data))
    copied = tmp_path / "current-sources"
    copied.mkdir()
    (copied / "result.txt").write_bytes((sources / "result.txt").read_bytes())
    successor = register_pack(**scope, input_path=path, source_root=copied, title="Current snapshot", base_pack_id=registered["pack_id"])
    (sources / "result.txt").unlink()
    view = inspect_pack(**scope)
    assert view["availability"] == "available"
    assert not view["continuation"]["base_available"] and not view["continuation"]["can_reuse"]
    assert view["continuation"]["compared_pair_count"] is None
    assert view["continuation"]["reassessed_episode_ids"] == ["episode"]
    result = execute_pack(**scope, pack_id=successor["pack_id"], analysis_key=successor["analysis_key"], codex=provider)
    assert result["status"] == "succeeded" and not result["reused"]


def test_display_usage_captures_bind_registered_successor_versions():
    from pathlib import Path

    from loopx.capabilities.benchmark_toolkit.trajectory_assessment_store import _pack_id
    from tests.legacy_dashboard_paths import legacy_dashboard_dir

    fixture = legacy_dashboard_dir(Path(__file__).resolve().parents[2]) / "src/data/fixtures/research-usage-real-captures.json"
    data = json.loads(fixture.read_text())
    lineage = {row["registered_pack_id"]: row for row in data["lineage"]}
    for captured in data["packs"]:
        source = lineage[captured["pack_id"]]
        assert captured["continuation"]["base_pack_id"] == source["original_pack_id"]
        usage = {key: value for key, value in captured["solver_usage"].items()
                 if key not in {"applicability", "reason_code"}}
        assert usage["artifact_sha256"] == source["source_sha256"]
        record = {"owner_goal_id": data["owner_goal_id"], "title": captured["title"],
                  "analysis_key": captured["analysis_key"], "solver_usage": usage,
                  "base_pack_id": source["original_pack_id"]}
        assert _pack_id(data["owner_goal_id"], record) == captured["pack_id"]


def test_registration_can_preserve_the_current_selection(pack):
    scope, _, original, input_path, sources, _ = pack
    args = dict(**scope, input_path=input_path, source_root=sources,
                title="Another captured version", base_pack_id=original["pack_id"])
    alternate = register_pack(**args, select_default=False)
    catalog = discover(**scope)
    assert catalog["default_pack_id"] == original["pack_id"]
    assert {p["pack_id"] for p in catalog["packs"]} == {original["pack_id"], alternate["pack_id"]}
    assert inspect_pack(**scope, pack_id=alternate["pack_id"])["job"] is None
    # Selection is not part of frozen evidence identity; legacy callers still
    # select their registration without mutating either captured version.
    assert register_pack(**args)["pack_id"] == alternate["pack_id"]
    assert discover(**scope)["default_pack_id"] == alternate["pack_id"]
    empty = {**scope, "runtime_root": scope["runtime_root"] / "empty"}
    first = register_pack(**{**args, **empty, "base_pack_id": None}, select_default=False)
    assert discover(**empty)["default_pack_id"] == first["pack_id"]


def test_native_results_register_through_real_cli_and_read_without_analysis(pack, tmp_path):
    scope, _, original, input_path, sources, _ = pack
    native = {
        "schema_version": "trajectory_native_outcomes_v1",
        "scope": json.loads(input_path.read_text())["scope"],
        "start": "2026-01-01T00:00:00Z", "end": "2026-01-01T00:10:00Z",
        "complete": True, "metric": {"name": "error", "unit": "points", "higher_is_better": False},
        "retained_result_id": "native-1",
        "samples": [{"submission_index": 1, "result_id": "native-1", "candidate_ref": "candidate-a",
            "submitted_at": "2026-01-01T00:01:00Z", "observed_at": "2026-01-01T00:02:00Z",
            "valid": True, "value": 2, "citation": {"source_id": "source", "first_line": 2, "last_line": 2}}],
    }
    native_path = sources / "native-outcomes.json"
    native_path.write_text(json.dumps(native))
    registry = tmp_path / "native-registry.json"
    registry.write_text(json.dumps({"goals": []}))
    result = subprocess.run([sys.executable, "-m", "loopx.cli", "--registry", str(registry),
        "--runtime-root", str(scope["runtime_root"]), "--format", "json", "benchmark", "trajectory-pack-register",
        "--goal-id", scope["owner_goal_id"], "--input-json", str(input_path), "--source-root", str(sources),
        "--title", "Native outcome window", "--native-outcomes-json", native_path.name,
        "--base-pack-id", original["pack_id"], "--preserve-default"],
        capture_output=True, text=True, check=True)
    registered = json.loads(result.stdout)
    assert discover(**scope)["default_pack_id"] == original["pack_id"]
    assert registered["analysis_key"] == original["analysis_key"]
    assert "native_outcomes" not in original
    assert registered["native_outcomes"]["projection"]["initial"]["value"] == 2
    view = inspect_pack(**scope, pack_id=registered["pack_id"])
    assert view["job"] is None and view["result"] is None
    assert view["continuation"]["base_pack_id"] == original["pack_id"]
    assert not view["continuation"]["base_available"]
    assert view["native_outcomes"]["projection"]["retained"]["candidate_ref"] == "candidate-a"
    citation = read_citation(**scope, pack_id=registered["pack_id"], analysis_key=registered["analysis_key"],
        source_id="source", first_line=2, last_line=2)
    assert citation["text"] == "The native measurement did not improve utility · 原始测量。"
    with pytest.raises(PackUnavailable, match="citation_not_in_result"):
        read_citation(**scope, pack_id=registered["pack_id"], analysis_key=registered["analysis_key"],
            source_id="source", first_line=1, last_line=2)
    native["samples"][0]["value"] = 3
    native_path.write_text(json.dumps(native))
    old = inspect_pack(**scope, pack_id=registered["pack_id"])
    assert old["native_outcomes"]["applicability"] == "historical"
    assert old["native_outcomes"]["projection"]["initial"]["value"] == 2
    assert read_citation(**scope, pack_id=registered["pack_id"], analysis_key=registered["analysis_key"],
        source_id="source", first_line=2, last_line=2)["applicability"] == "historical"
    assert not list((scope["runtime_root"] / "benchmark" / "trajectory-assessments").glob("*/jobs/*"))


def test_native_improvement_citations_are_readable_without_model_execution(pack):
    scope, _, _, input_path, sources, _ = pack
    evidence = "Native results\nolder best: 100\nbaseline: 12\nretained: 15\nApplied retained source; verified hash\n"
    (sources / "result.txt").write_text(evidence)
    data = json.loads(input_path.read_text())
    data["sources"][0].update(first_line=1, text=evidence,
        artifact_sha256=hashlib.sha256(evidence.encode()).hexdigest())
    input_path.write_text(json.dumps(data))
    native = {
        "schema_version": "trajectory_native_outcomes_v1", "scope": data["scope"],
        "start": "2026-01-01T00:00:00Z", "end": "2026-01-01T00:10:00Z", "complete": False,
        "metric": {"name": "utility", "unit": "points", "higher_is_better": True},
        "retained_result_id": "result-9",
        "comparison": {"baseline_result_id": "result-7",
            "retention_citation": {"source_id": "source", "first_line": 5, "last_line": 5}},
        "samples": [{"submission_index": index, "result_id": f"result-{index}", "candidate_ref": f"candidate-{index}",
            "submitted_at": "2026-01-01T00:01:00Z", "observed_at": "2026-01-01T00:02:00Z",
            "valid": True, "value": value, "citation": {"source_id": "source", "first_line": line, "last_line": line}}
            for index, value, line in [(2, 100, 2), (7, 12, 3), (9, 15, 4)]],
    }
    path = sources / "comparison.json"
    path.write_text(json.dumps(native))
    registered = register_pack(**scope, input_path=input_path, source_root=sources,
        title="Source-bound retained improvement", native_outcomes_json=path.name)
    operation = {**scope, "pack_id": registered["pack_id"], "analysis_key": registered["analysis_key"]}
    view = inspect_pack(**scope, pack_id=registered["pack_id"])
    assert view["native_outcomes"]["projection"]["retained_improvement"]["value"] == 3
    assert view["native_outcomes"]["projection"]["initial"] is None
    assert view["result"] is None and view["job"] is None
    assert read_citation(**operation, source_id="source", first_line=3, last_line=3)["text"] == "baseline: 12"
    assert read_citation(**operation, source_id="source", first_line=5, last_line=5)["text"] == "Applied retained source; verified hash"
    with pytest.raises(PackUnavailable, match="citation_not_in_result"):
        read_citation(**operation, source_id="source", first_line=1, last_line=1)
    path.write_text("{}")
    old = inspect_pack(**scope, pack_id=registered["pack_id"])
    assert old["native_outcomes"]["applicability"] == "historical"
    assert old["native_outcomes"]["projection"]["retained_improvement"]["value"] == 3
    assert read_citation(**operation, source_id="source", first_line=5, last_line=5)["applicability"] == "historical"


def test_native_capture_cannot_borrow_another_run_or_escape_source_root(pack):
    scope, _, _, input_path, sources, _ = pack
    path = sources / "wrong-native.json"
    raw = {"schema_version": "trajectory_native_outcomes_v1", "scope": {
        **json.loads(input_path.read_text())["scope"], "run_id": "foreign"}}
    path.write_text(json.dumps(raw))
    with pytest.raises(EffectRuntimeRejected, match="scope differs"):
        register_pack(**scope, input_path=input_path, source_root=sources, title="wrong", native_outcomes_json=path.name)
    with pytest.raises(PackUnavailable, match="invalid_source_path"):
        register_pack(**scope, input_path=input_path, source_root=sources, title="wrong", native_outcomes_json="../input.json")


@pytest.mark.skipif(
    os.name != "posix", reason="C locale coercion is a POSIX regression"
)
def test_utf8_pack_and_child_roundtrip_with_ascii_default_locale(pack):
    scope, _, registered, input_path, sources, executable = pack
    script = r"""
import codecs, locale, sys
from pathlib import Path
from loopx.capabilities.benchmark_toolkit.trajectory_assessment import prepare, read_job
from loopx.capabilities.benchmark_toolkit.trajectory_assessment_store import (
    PackUnavailable, discover, execute_pack, inspect_pack, read_citation, register_pack,
)
assert sys.flags.utf8_mode == 0
assert codecs.lookup(locale.getencoding()).name == "ascii"
input_path, sources, runtime = map(Path, sys.argv[1:4])
scope = dict(runtime_root=runtime, owner_goal_id="research-owner")
prepared = prepare(input_path, model="gpt-6.1-sol", effort="max", service_tier="fast")
assert prepared["input"]["objective"] == "Improve native utility · 原始目标"
registered = register_pack(**scope, input_path=input_path, source_root=sources, title="Case · 原始目标")
assert registered["pack_id"] == sys.argv[4]
assert registered["analysis_key"] == prepared["analysis_key"]
assert discover(**scope)["packs"][0]["title"] == "Case · 原始目标"
assert inspect_pack(**scope)["job"] is None
operation = dict(**scope, pack_id=registered["pack_id"], analysis_key=registered["analysis_key"])
first = execute_pack(**operation, codex=sys.argv[5])
assert first["status"] == "succeeded" and first["usage"] == dict(input_tokens=10, output_tokens=2)
view = inspect_pack(**scope)
assert view["result"]["assessments"][0]["reason"] == "A negative native test still tests benefit · 负向测量。"
assert view["result"]["metrics"][1]["yes"] == 1
assert "directory" not in view["job"] and "process_id" not in view["job"]
assert execute_pack(**operation, codex="must-not-run")["reused"] is True
directory = next(runtime.glob("benchmark/trajectory-assessments/*/jobs/*"))
assert read_job(directory)["scope"]["window"] == "one episode · 观察窗口"
assert "原始目标" in (directory / "prompt.txt").read_text(encoding="utf-8")
assert "分析完成" in (directory / "events.jsonl").read_text(encoding="utf-8")
assert (directory / "stderr.txt").read_text(encoding="utf-8") == "合成诊断"
citation = dict(source_id="source", first_line=2, last_line=2)
assert read_citation(**operation, **citation)["text"] == "The native measurement did not improve utility · 原始测量。"
(sources / "result.txt").write_bytes(b"changed")
assert discover(**scope)["packs"][0]["reason_code"] == "source_changed"
try:
    execute_pack(**operation, codex="must-not-run")
except PackUnavailable as error:
    assert str(error) == "source_changed"
else:
    raise AssertionError("Changed sources must not run a new analysis")
assert inspect_pack(**scope)["result"] == view["result"]
assert read_citation(**operation, **citation)["applicability"] == "historical"
"""
    result = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8=0",
            "-c",
            script.encode("ascii", "backslashreplace").decode("ascii"),
            str(input_path),
            str(sources),
            str(scope["runtime_root"]),
            registered["pack_id"],
            executable,
        ],
        env={
            **os.environ,
            "LC_ALL": "C",
            "LANG": "C",
            "PYTHONUTF8": "0",
            "PYTHONCOERCECLOCALE": "0",
            "PYTHONIOENCODING": "ascii",
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_owner_isolation_unknown_ids_and_keys_are_rejected(pack):
    scope, operation, _, _, _, _ = pack
    other = {**scope, "owner_goal_id": "other-owner"}
    assert discover(**other)["packs"] == []
    with pytest.raises(PackUnavailable, match="pack_not_registered"):
        inspect_pack(**other, pack_id=operation["pack_id"])
    for value in ("../escape", "/tmp/arbitrary", "a" * 64):
        with pytest.raises(PackUnavailable):
            inspect_pack(**scope, pack_id=value)
    with pytest.raises(PackUnavailable, match="analysis_key_mismatch"):
        execute_pack(**{**operation, "analysis_key": "a" * 64}, codex="must-not-run")
    with pytest.raises(PackUnavailable, match="analysis_key_mismatch"):
        cancel_pack(**{**operation, "analysis_key": "a" * 64})


def test_digest_rejections_preserve_registration_and_create_no_job(pack):
    scope, operation, _, _, _, _ = pack
    root = scope["runtime_root"]
    before = {
        p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()
    }
    malformed = (
        "a" * 63,
        "a" * 65,
        "A" * 64,
        "g" * 64,
        "sha256:" + "a" * 64,
        " " + "a" * 64,
        "a" * 64 + " ",
        "\n" + "a" * 64,
        "a" * 64 + "\n",
        "a" * 64 + "\r\n",
        "a" * 64 + "\0",
        True,
        64,
        {"id": "a" * 64},
        ["a" * 64],
    )
    for value in malformed:
        with pytest.raises(PackUnavailable, match="^invalid_identifier$"):
            inspect_pack(**scope, pack_id=value)
    for value in (*malformed, "", None, False, 0, {}, []):
        with pytest.raises(PackUnavailable, match="^invalid_identifier$"):
            execute_pack(**{**operation, "analysis_key": value}, codex="must-not-run")
    for value in ("0" * 64, "0123456789abcdef" * 4, "f" * 64):
        with pytest.raises(PackUnavailable, match="^pack_not_registered$"):
            inspect_pack(**scope, pack_id=value)
    assert {
        p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()
    } == before


def test_registration_requires_real_hash_literal_excerpt_and_contained_path(
    pack, tmp_path
):
    scope, _, _, input_path, sources, _ = pack
    original = json.loads(input_path.read_text(encoding="utf-8"))
    for change, message in (
        ({"text": "invented"}, "excerpt_mismatch"),
        ({"artifact_sha256": "a" * 64}, "source_changed"),
        ({"artifact": "../outside.txt"}, "invalid_source_path"),
    ):
        data = json.loads(json.dumps(original))
        data["sources"][0].update(change)
        input_path.write_text(json.dumps(data), encoding="utf-8")
        with pytest.raises(PackUnavailable, match=message):
            register_pack(
                **scope, input_path=input_path, source_root=sources, title="bad"
            )
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    (sources / "link.txt").symlink_to(outside)
    original["sources"][0]["artifact"] = "link.txt"
    input_path.write_text(json.dumps(original), encoding="utf-8")
    with pytest.raises(PackUnavailable, match="invalid_source_path"):
        register_pack(**scope, input_path=input_path, source_root=sources, title="bad")
    assert len(discover(**scope)["packs"]) == 1


def test_missing_source_blocks_new_execution_and_leaves_registration_visible(pack):
    scope, operation, _, _, sources, _ = pack
    (sources / "result.txt").unlink()
    view = inspect_pack(**scope)
    assert (
        view["reason_code"] == "source_unavailable"
        and view["availability"] == "unavailable"
    )
    with pytest.raises(PackUnavailable, match="source_unavailable"):
        execute_pack(**operation, codex="must-not-run")


@pytest.mark.parametrize("encoding", ["default", None, "source_text_aliases_v1", "source_text_aliases_with_literals_v1", "source_text_aliases_with_literal_values_v1", "source_text_aliases_with_literal_values_v2", "source_text_aliases_with_literal_values_v3", "source_text_aliases_with_literal_values_v4"])
@pytest.mark.parametrize("context", [False, True])
def test_full_history_display_uses_the_same_job_and_preserves_original_versions(pack, tmp_path, encoding, context):
    from loopx.capabilities.benchmark_toolkit.trajectory_assessment import prepare

    scope, _, initial, input_path, sources, _ = pack
    data = json.loads(input_path.read_text())
    history = {"ok": True, "goal_id": "solver", "total": 2, "next_cursor": None, "items": [
        dict(schema_version="loopx_explore_result_event_v0", event_id="question-old", result_id="question", goal_id="solver", event_kind="node",
             node_kind="question", recorded_at="2026-01-01T00:00:00Z", title="Does V18 help?", summary="Not established.", status="open"),
        dict(schema_version="loopx_explore_result_event_v0", event_id="question-new", result_id="question", goal_id="solver", event_kind="node",
             node_kind="question", recorded_at="2026-01-02T00:00:00Z", title="Does V19 help?", summary="Still unknown.", status="blocked"),
    ]}
    if encoding in {"default", "source_text_aliases_with_literal_values_v1", "source_text_aliases_with_literal_values_v2", "source_text_aliases_with_literal_values_v3", "source_text_aliases_with_literal_values_v4"}:
        history["items"][0]["summary"] = "Trial4failed2checks"
    text = json.dumps(history, ensure_ascii=False)
    (sources / "history.json").write_text(text)
    data["sources"].append(dict(id="history", artifact="history.json", artifact_sha256=hashlib.sha256(text.encode()).hexdigest(), first_line=1, text=text))
    data["display_snapshot"] = dict(schema_version="research_display_snapshot_v1", source_id="history", source_namespace="source-a")
    if encoding is not None and encoding != "default":
        data["display_snapshot"]["translation_encoding"] = encoding
    context_citation = dict(source_id="source", first_line=2, last_line=2)
    if context:
        data["display_snapshot"]["contexts"] = [dict(event_id="question-old", field="summary", citations=[context_citation])]
    input_path.write_text(json.dumps(data))
    registered = register_pack(**scope, input_path=input_path, source_root=sources, title="Whole history · synthetic",
                               config=None if encoding == "default" else initial["config"])
    if encoding == "default":
        prepared = prepare(input_path, model="gpt-6.1-sol", effort="max", service_tier="fast")
        assert prepared["input"]["display_snapshot"]["translation_encoding"] == "source_text_aliases_with_literal_values_v4"
        assert prepared["analysis_key"] == registered["analysis_key"]
        assert json.loads(input_path.read_text()) == data
    current = inspect_pack(**scope, pack_id=registered["pack_id"], output_language="zh")
    assert current["display_request"]["eligible"] == 4 and current["job"] is None
    provider = tmp_path / "display-provider"
    provider.write_text(f"#!{sys.executable}\n" + '''
import json,sys
from pathlib import Path
prompt = sys.stdin.read()
fields = json.loads(prompt.split("\\n\\ndisplay_fields:\\n")[1])
def translation(field):
    if field.get("literals") == ["Trial4failed2checks"]:
        assert field["explanation_numbers"] == ["4", "2"]
        return "第4次尝试有2项检查未通过（" + field["text"] + "）。"
    return "译文：" + field["text"]
output = {"assessments":[{"episode_id":"episode","metric":"benefit_test","verdict":"unknown","reason":"合成过程测试，未验证实际收益。","citations":[]}],
          "limitations":["合成译文，非模型质量验收。"], "episode_questions":[{"episode_id":"episode","question":"是否有帮助？"}],
          "synthesis":{"summary":{"text":"原生测量为负，不能推断更广泛的收益。","episode_ids":["episode"],"citations":[{"source_id":"source","first_line":2,"last_line":2}]},"findings":[],"next_experiments":[]},
          "display_translations":[{"field_id":f["field_id"], "text":translation(f)} for f in fields[:-1]]}
Path(sys.argv[sys.argv.index('-o')+1]).write_text(json.dumps(output))
print(json.dumps({"type":"turn.completed", "usage":{"input_tokens":19,"output_tokens":7}}))
''')
    provider.chmod(0o700)
    operation = dict(**scope, pack_id=registered["pack_id"], analysis_key=current["analysis_key"], output_language="zh")
    assert execute_pack(**operation, codex=str(provider))["status"] == "succeeded"
    result = inspect_pack(**scope, pack_id=registered["pack_id"], output_language="zh")
    assert result["result"]["display"]["coverage"] == dict(eligible=4, translated=3, missing=1, invalid=0)
    if context:
        field = next(field for field in result["result"]["display"]["fields"] if field["field"] == "summary")
        assert field["context_citations"] == [context_citation]
        assert read_citation(**operation, **context_citation)["text"] == data["sources"][0]["text"]
        with pytest.raises(PackUnavailable, match="citation_not_in_result"):
            read_citation(**operation, source_id="history", first_line=1, last_line=1)
    else:
        assert not any("context_citations" in field for field in result["result"]["display"]["fields"])
    if encoding in {"default", "source_text_aliases_with_literal_values_v1", "source_text_aliases_with_literal_values_v2", "source_text_aliases_with_literal_values_v3", "source_text_aliases_with_literal_values_v4"}:
        assert any(field["text"] == "第4次尝试有2项检查未通过（Trial4failed2checks）。"
                   for field in result["result"]["display"]["fields"])
    assert result["job"]["usage"]["input_tokens"] == 19  # one shared attempt, not four new jobs
    assert len(result["result"]["metrics"]) == 6 and result["result"]["metrics"][1]["unknown"] == 1
    assert execute_pack(**operation, codex="must-not-run")["reused"] is True
    assert inspect_pack(**scope, pack_id=registered["pack_id"], output_language="en")["result"] is None
    with pytest.raises(PackUnavailable, match="analysis_key"):
        execute_pack(**{**operation, "output_language": "en"}, codex="must-not-run")
    successful_provider = provider.read_text().replace("for f in fields[:-1]", "for f in fields")
    provider.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(9)\n")
    with pytest.raises(ValueError, match="Codex exited 9"):
        execute_pack(**operation, codex=str(provider), retry=True)
    prior = inspect_pack(**scope, pack_id=registered["pack_id"], output_language="zh")
    assert prior["job"]["status"] == "failed" and prior["job"]["attempt"] == 2
    assert prior["result_attempt"] == 1 and prior["result_job"]["usage"]["input_tokens"] == 19
    assert prior["result"] == result["result"]
    if encoding == "default":
        # A failed retry keeps the prior successful response reusable. Readback
        # contains restored literals, so it cannot substitute for raw output.
        successor_input = json.loads(input_path.read_text())
        successor_input["scope"]["revision"] = "successor-capture"
        successor_path = tmp_path / "successor.json"
        successor_path.write_text(json.dumps(successor_input))
        successor = register_pack(**scope, input_path=successor_path, source_root=sources,
                                  title="Same evidence, new capture", base_pack_id=registered["pack_id"])
        successor_view = inspect_pack(**scope, pack_id=successor["pack_id"], output_language="zh")
        assert successor_view["continuation"]["base_available"] and successor_view["continuation"]["can_reuse"]
        assert successor_view["job"] is None
        reuse = execute_pack(**scope, pack_id=successor["pack_id"], analysis_key=successor_view["analysis_key"],
                             output_language="zh", codex="must-not-run")
        assert reuse["status"] == "succeeded" and reuse["reused"]
        reused = inspect_pack(**scope, pack_id=successor["pack_id"], output_language="zh")
        assert reused["result"]["display"] == prior["result"]["display"]
        assert reused["result"]["metrics"] == prior["result"]["metrics"]
        assert reused["continuation"]["verdict_changes"] == []
    provider.write_text(successful_provider)
    assert execute_pack(**operation, codex=str(provider), retry=True)["status"] == "succeeded"
    result = inspect_pack(**scope, pack_id=registered["pack_id"], output_language="zh")
    assert result["result"]["display"]["coverage"]["missing"] == 0 and result["result_attempt"] == 3
    assert execute_pack(**operation, codex="must-not-run", retry=True)["reused"] is True
    old = result["result"]["display"]
    (sources / "history.json").write_text(text + " ")
    changed = inspect_pack(**scope, pack_id=registered["pack_id"], output_language="zh")
    assert changed["applicability"] == "historical" and changed["result"]["display"] == old
    with pytest.raises(PackUnavailable, match="source_changed"):
        execute_pack(**operation, codex="must-not-run")
    assert json.loads(input_path.read_text()) == data


def test_method_upgrade_reads_verified_old_result_without_rejudging(pack, monkeypatch):
    from loopx.capabilities.benchmark_toolkit import (
        trajectory_assessment_store as store,
    )

    scope, operation, _, _, _, provider = pack
    execute_pack(**operation, codex=provider)
    current = inspect_pack(**scope)
    original_prepare = store._prepared

    def upgraded_method(record, output_language=None):
        # Simulate a new method identity at the typed-owner boundary. The real
        # old method, child process and stored receipt were exercised above.
        return {
            **original_prepare(record, output_language),
            "analysis_key": "b" * 64,
            "method_version": "future-method",
        }

    monkeypatch.setattr(store, "_prepared", upgraded_method)
    historical = inspect_pack(**scope)
    assert historical["reason_code"] == "method_changed"
    assert historical["applicability"] == "historical"
    assert historical["result"] == current["result"]
    assert historical["result"]["method_version"] != "future-method"
    assert (
        read_citation(**operation, source_id="source", first_line=2, last_line=2)[
            "applicability"
        ]
        == "historical"
    )
    with pytest.raises(PackUnavailable, match="method_changed"):
        execute_pack(**operation, codex="must-not-run")
    result_file = next(
        scope["runtime_root"].glob(
            "benchmark/trajectory-assessments/*/jobs/*/assessment.json"
        )
    )
    result_file.write_text("{}", encoding="utf-8")
    with pytest.raises(PackUnavailable, match="historical_result_unverified"):
        inspect_pack(**scope)


def test_revised_producer_preserves_frozen_legacy_job_and_requires_new_execution(pack):
    from loopx.capabilities.benchmark_toolkit.trajectory_assessment import prepare

    scope, operation, current, input_path, sources, provider = pack
    assert current["config"]["research_synthesis_revision"] == 2
    prepared = prepare(input_path, model="gpt-6.1-sol", effort="max", service_tier="fast")
    assert prepared["analysis_key"] == current["analysis_key"]
    legacy = register_pack(**scope, input_path=input_path, source_root=sources,
        title="Frozen legacy analysis", config={key: value for key, value in current["config"].items()
                                              if key != "research_synthesis_revision"})
    legacy_operation = {**scope, "pack_id": legacy["pack_id"], "analysis_key": legacy["analysis_key"]}
    execute_pack(**legacy_operation, codex=provider)
    old = inspect_pack(**scope, pack_id=legacy["pack_id"])
    before = {path: path.read_bytes() for path in scope["runtime_root"].glob("**/jobs/*/*") if path.is_file()}
    assert current["analysis_key"] != legacy["analysis_key"]
    pending = inspect_pack(**scope, pack_id=current["pack_id"])
    assert pending["job"] is None and pending["result"] is None
    execute_pack(**operation, codex=provider)
    new = inspect_pack(**scope, pack_id=current["pack_id"])
    assert new["result"]["method_version"] == "research-episodes-synthesis-v2"
    assert new["result"]["metrics"] == old["result"]["metrics"]
    assert inspect_pack(**scope, pack_id=legacy["pack_id"]) == old
    assert all(path.read_bytes() == content for path, content in before.items())
    retained = {path: path.read_bytes() for path in scope["runtime_root"].glob("**/jobs/*/*") if path.is_file()}
    selection = register_pack(**scope, input_path=input_path, source_root=sources,
        title="Case-selection analysis", config={**current["config"], "research_synthesis_revision": 3},
        base_pack_id=current["pack_id"])
    selection_operation = {**scope, "pack_id": selection["pack_id"], "analysis_key": selection["analysis_key"]}
    assert selection["analysis_key"] != current["analysis_key"]
    assert inspect_pack(**scope, pack_id=selection["pack_id"])["job"] is None
    execute_pack(**selection_operation, codex=provider)
    selected = inspect_pack(**scope, pack_id=selection["pack_id"])
    assert selected["result"]["method_version"] == "research-episodes-synthesis-v3"
    assert selected["result"]["metrics"] == new["result"]["metrics"]
    assert inspect_pack(**scope, pack_id=current["pack_id"]) == new
    assert all(path.read_bytes() == content for path, content in retained.items())
    retained = {path: path.read_bytes() for path in scope["runtime_root"].glob("**/jobs/*/*") if path.is_file()}
    decision = register_pack(**scope, input_path=input_path, source_root=sources,
        title="Decision-scoped analysis", config={**current["config"], "research_synthesis_revision": 4},
        base_pack_id=selection["pack_id"])
    decision_operation = {**scope, "pack_id": decision["pack_id"], "analysis_key": decision["analysis_key"]}
    assert decision["analysis_key"] != selection["analysis_key"]
    pending = inspect_pack(**scope, pack_id=decision["pack_id"])
    assert pending["job"] is None and pending["result"] is None
    execute_pack(**decision_operation, codex=provider)
    decided = inspect_pack(**scope, pack_id=decision["pack_id"])
    assert decided["result"]["method_version"] == "research-episodes-synthesis-v4"
    assert decided["result"]["metrics"] == selected["result"]["metrics"]
    assert inspect_pack(**scope, pack_id=selection["pack_id"]) == selected
    assert all(path.read_bytes() == content for path, content in retained.items())
    # Every version uses the same literal, source-qualified reader.
    for op in [legacy_operation, operation, selection_operation, decision_operation]:
        assert read_citation(**op, source_id="source", first_line=2, last_line=2)["text"] == (
            "The native measurement did not improve utility · 原始测量。")


def _usage_fixture():
    def counts(i, c, o):
        return dict(input_tokens=i, cached_input_tokens=c, output_tokens=o)

    events = [
        dict(type="session_meta", payload=dict(id="solver-session")),
        dict(type="event_msg", payload=dict(type="task_started", turn_id="a")),
        dict(
            type="event_msg",
            payload=dict(
                type="token_count",
                info=dict(
                    total_token_usage=counts(100, 60, 10),
                    last_token_usage=counts(100, 60, 10),
                ),
            ),
        ),
        dict(type="event_msg", payload=dict(type="task_complete", turn_id="a")),
        dict(type="event_msg", payload=dict(type="task_started", turn_id="b")),
        dict(
            type="event_msg",
            payload=dict(
                type="token_count",
                info=dict(
                    total_token_usage=counts(140, 80, 15),
                    last_token_usage=counts(40, 20, 5),
                ),
            ),
        ),
        dict(type="event_msg", payload=dict(type="task_complete", turn_id="b")),
    ]
    for i, event in enumerate(events):
        event["timestamp"] = f"2026-01-01T00:00:0{i}Z"
    return "\n".join(json.dumps(e) for e in events) + "\n"


def _request_usage_fixture():
    """Two Turns; one compaction request absent from the legacy counters."""

    def tokens(i, c, o):
        return dict(
            input_tokens=i,
            cached_input_tokens=c,
            output_tokens=o,
            cache_write_input_tokens=0,
            reasoning_output_tokens=0,
            total_tokens=i + o,
        )

    def request(response, turn, usage, thread, turn_usage=None):
        return dict(
            type="token_usage_record",
            payload=dict(
                thread_id="solver-session",
                session_id="solver-session",
                turn_id=turn,
                root_turn_id=turn,
                response_id=response,
                usage=usage,
                thread_token_usage=thread,
                turn_token_usage=turn_usage or usage,
                private_response_text="SYNTHETIC-PRIVATE-DO-NOT-TRANSPORT",
            ),
        )

    rows = [json.loads(line) for line in _usage_fixture().splitlines()]
    compact = request(
        "compact", "a", tokens(20, 10, 7), tokens(120, 70, 17), tokens(120, 70, 17)
    )
    rows[2:2] = [request("one", "a", tokens(100, 60, 10), tokens(100, 60, 10))]
    rows[4:4] = [
        compact,
        dict(
            type="compacted",
            payload=dict(
                compaction_response_id="compact",
                latest_token_usage_record=compact["payload"],
                replacement_history="SYNTHETIC-PRIVATE-DO-NOT-TRANSPORT",
            ),
        ),
    ]
    rows[8:8] = [request("two", "b", tokens(40, 20, 5), tokens(160, 90, 22))]
    for i, row in enumerate(rows):
        row["timestamp"] = (
            datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=i)
        ).isoformat()
    return "\n".join(json.dumps(row) for row in rows) + "\n"

@pytest.mark.parametrize("counter_basis", ["ordinary_requests", "all_requests"])
def test_request_usage_native_cli_replay_privacy_and_historical_readback(
    pack, monkeypatch, counter_basis
):
    import loopx.capabilities.benchmark_toolkit.trajectory_assessment_store as store

    scope, _, old, input_path, sources, _ = pack
    capture = sources / "usage.jsonl"
    rows = _request_usage_fixture().splitlines()
    if counter_basis == "all_requests":
        data = [json.loads(row) for row in rows]
        counter = data[9]["payload"]["info"]
        counter["total_token_usage"].update(input_tokens=160, cached_input_tokens=90, output_tokens=22, total_tokens=182)
        counter["last_token_usage"].update(input_tokens=60, cached_input_tokens=30, output_tokens=12, total_tokens=72)
        rows = [json.dumps(row) for row in data]
    # Exercise the real large-snapshot transport with repeated observations,
    # while the independent three-request total remains 160 input / 22 output.
    rows[3:3] = [rows[2]] * 2500
    capture.write_text("\n".join(rows) + "\n")
    args = dict(
        **scope,
        input_path=input_path,
        source_root=sources,
        title=old["title"],
        usage_jsonl="usage.jsonl",
        usage_session_id="solver-session",
    )
    actual = store.effect_runtime_result
    transported = []

    def observe(command, params, **kwargs):
        if command == "benchmark.trajectory.codex-usage":
            transported.append(params)
        return actual(command, params, **kwargs)

    monkeypatch.setattr(store, "effect_runtime_result", observe)
    registered = register_pack(**args)
    view = inspect_pack(**scope)
    facts = view["solver_usage"]["projection"]
    assert facts["input_tokens"] == (160 if counter_basis == "all_requests" else 140)
    assert facts["output_tokens"] == (22 if counter_basis == "all_requests" else 15)
    coverage = facts["request_coverage"]
    assert coverage["status"] == "verified"
    assert coverage["counter_basis"] == counter_basis
    assert coverage["all_requests"]["output_tokens"] == 22
    assert coverage["compaction"]["output_tokens"] == 7
    assert coverage["unique_requests"] == 3 and coverage["compaction_requests"] == 1
    assert coverage["duplicate_records"] == 2500
    assert len(json.dumps(transported).encode()) > 1024 * 1024
    assert transported and "SYNTHETIC-PRIVATE" not in json.dumps(transported)
    assert "SYNTHETIC-PRIVATE" not in json.dumps(view)
    registry = sources.parent / "request-registry.json"
    registry.write_text('{"projects":{}}')
    prefix = [
        sys.executable,
        "-m",
        "loopx.entrypoint",
        "--registry",
        str(registry),
        "--runtime-root",
        str(scope["runtime_root"]),
        "--format",
        "json",
        "benchmark",
    ]
    cli_args = [
        "trajectory-pack-register",
        "--goal-id",
        scope["owner_goal_id"],
        "--input-json",
        str(input_path),
        "--source-root",
        str(sources),
        "--title",
        old["title"],
        "--usage-jsonl",
        "usage.jsonl",
        "--usage-session-id",
        "solver-session",
    ]
    replay = subprocess.run([*prefix, *cli_args], capture_output=True, text=True)
    assert replay.returncode == 0, replay.stdout + replay.stderr
    assert json.loads(replay.stdout)["pack_id"] == registered["pack_id"]
    read = subprocess.run(
        [*prefix, "trajectory-packs", "--goal-id", scope["owner_goal_id"]],
        capture_output=True,
        text=True,
    )
    assert read.returncode == 0
    current = next(
        p
        for p in json.loads(read.stdout)["packs"]
        if p["pack_id"] == registered["pack_id"]
    )
    assert current["solver_usage"] == view["solver_usage"]
    assert inspect_pack(**scope, pack_id=registered["pack_id"])["job"] is None
    # A partial serialized record is not silently promoted into complete coverage.
    capture.write_text(capture.read_text() + '{"type":"token_usage_record"')
    with pytest.raises(ValueError):
        register_pack(**args)
    stale = inspect_pack(**scope, pack_id=registered["pack_id"])["solver_usage"]
    assert stale["reason_code"] == "source_changed" and stale["projection"] == facts
    # A valid counter capture with inconsistent optional evidence remains readable.
    capture.write_text(
        _request_usage_fixture().replace('"response_id": "two"', '"response_id": "one"')
    )
    invalid = register_pack(**args)
    failed = inspect_pack(**scope, pack_id=invalid["pack_id"])["solver_usage"][
        "projection"
    ]
    assert failed["request_coverage"]["status"] == "unavailable"
    assert (
        failed["input_tokens"] == 140
        and "all_requests" not in failed["request_coverage"]
    )
    assert (
        inspect_pack(**scope, pack_id=registered["pack_id"])["solver_usage"][
            "projection"
        ]
        == facts
    )
    assert not list(scope["runtime_root"].rglob("receipt.json"))


def test_legacy_saved_request_coverage_is_read_without_inventing_counter_basis(pack):
    import loopx.capabilities.benchmark_toolkit.trajectory_assessment_store as store

    scope, _, old, input_path, sources, _ = pack
    (sources / "usage.jsonl").write_text(_request_usage_fixture())
    current = register_pack(**scope, input_path=input_path, source_root=sources,
        title=old["title"], usage_jsonl="usage.jsonl", usage_session_id="solver-session")
    owner, record = store._resolve(**scope, pack_id=current["pack_id"])
    # A separately registered synthetic historical record, never an active Goal
    # migration or a rewrite of the new capture's identity.
    del record["solver_usage"]["projection"]["request_coverage"]["counter_basis"]
    legacy_id = store._pack_id(scope["owner_goal_id"], record)
    path = owner / "packs" / f"{legacy_id}.json"
    path.write_text(json.dumps(record))
    index = json.loads((owner / "packs.json").read_text())
    index["pack_ids"].append(legacy_id)
    (owner / "packs.json").write_text(json.dumps(index))
    before = path.read_bytes()
    coverage = inspect_pack(**scope, pack_id=legacy_id)["solver_usage"]["projection"]["request_coverage"]
    assert coverage["status"] == "verified" and "counter_basis" not in coverage
    assert coverage["all_requests"]["input_tokens"] == 160
    assert path.read_bytes() == before


def test_optional_solver_usage_is_read_only_scoped_and_separate_from_model(pack):
    scope, _, old, input_path, sources, _ = pack
    assert "solver_usage" not in inspect_pack(**scope)
    (sources / "usage.jsonl").write_text(_usage_fixture())
    args = dict(
        **scope,
        input_path=input_path,
        source_root=sources,
        title=old["title"],
        usage_jsonl="usage.jsonl",
        usage_session_id="solver-session",
    )
    registered = register_pack(**args)
    assert registered["pack_id"] != old["pack_id"]
    assert registered["analysis_key"] == old["analysis_key"]
    assert register_pack(**args) == registered
    view = inspect_pack(**scope)
    cost = view["solver_usage"]
    assert cost["projection"]["input_tokens"] == 140
    assert cost["projection"]["uncached_input_tokens"] == 60
    assert cost["projection"]["turns"][1]["usage"]["input_tokens"] == 40
    assert view["job"] is None and view["result"] is None
    assert discover(**scope)["packs"][-1]["solver_usage"] == cost
    assert not list(scope["runtime_root"].rglob("receipt.json"))
    (sources / "usage.jsonl").write_text("changed capture")
    stale = inspect_pack(**scope)["solver_usage"]
    assert stale["applicability"] == "historical"
    assert stale["reason_code"] == "source_changed"
    assert stale["projection"] == cost["projection"]
    (sources / "usage.jsonl").unlink()
    assert inspect_pack(**scope)["solver_usage"]["reason_code"] == "source_unavailable"
    assert "solver_usage" not in inspect_pack(**scope, pack_id=old["pack_id"])


def test_usage_registration_rejects_wrong_identity_paths_gaps_and_tampering(pack):
    from loopx.control_plane.effect_runtime import EffectRuntimeRejected

    scope, _, old, input_path, sources, _ = pack
    args = dict(
        **scope,
        input_path=input_path,
        source_root=sources,
        title=old["title"],
        usage_jsonl="usage.jsonl",
        usage_session_id="solver-session",
    )
    path = sources / "usage.jsonl"
    path.write_text(_usage_fixture())
    with pytest.raises(ValueError, match="supplied together"):
        register_pack(**{**args, "usage_session_id": None})
    with pytest.raises(EffectRuntimeRejected, match="session"):
        register_pack(**{**args, "usage_session_id": "wrong-session"})
    with pytest.raises(PackUnavailable, match="invalid_source_path"):
        register_pack(**{**args, "usage_jsonl": "../usage.jsonl"})
    outside = sources.parent / "outside.jsonl"
    outside.write_text(_usage_fixture())
    (sources / "escaping.jsonl").symlink_to(outside)
    with pytest.raises(PackUnavailable, match="invalid_source_path"):
        register_pack(**{**args, "usage_jsonl": "escaping.jsonl"})
    path.write_text(
        _usage_fixture().replace('"input_tokens": 140', '"input_tokens": 240')
    )
    with pytest.raises(EffectRuntimeRejected, match="gap"):
        register_pack(**args)
    path.write_text(_usage_fixture())
    registered = register_pack(**args)
    stored = next(scope["runtime_root"].rglob(registered["pack_id"] + ".json"))
    row = json.loads(stored.read_text())
    row["solver_usage"]["projection"]["input_tokens"] = 0
    stored.write_text(json.dumps(row))
    with pytest.raises(PackUnavailable, match="invalid_registration"):
        inspect_pack(**scope)


def test_large_usage_real_cli_register_readback_and_replay(pack, monkeypatch):
    from loopx.control_plane import effect_runtime

    scope, _, old, input_path, sources, _ = pack
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rows = [dict(type="session_meta", payload=dict(id="solver-session"))]
    for turn in range(1, 4501):
        payloads = [
            dict(type="task_started", turn_id=str(turn)),
            dict(
                type="token_count",
                info=dict(
                    total_token_usage=dict(
                        input_tokens=100 * turn,
                        cached_input_tokens=60 * turn,
                        output_tokens=10 * turn,
                    ),
                    last_token_usage=dict(
                        input_tokens=100, cached_input_tokens=60, output_tokens=10
                    ),
                ),
            ),
            dict(type="task_complete", turn_id=str(turn)),
        ]
        for offset, payload in enumerate(payloads):
            rows.append(
                dict(
                    type="event_msg",
                    payload=payload,
                    timestamp=(
                        start + timedelta(seconds=3 * turn + offset)
                    ).isoformat(),
                )
            )
    capture = sources / "usage.jsonl"
    capture.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    # This is larger even after the adapter's content reduction, not merely a
    # large raw transcript made small by discarding model messages.
    params = dict(
        session_id="solver-session",
        events=[
            dict(line=i + 1, timestamp=None, **row)
            if "timestamp" not in row
            else dict(line=i + 1, **row)
            for i, row in enumerate(rows)
        ],
    )
    assert (
        len(json.dumps(params, separators=(",", ":")).encode())
        > 2 * 1024 * 1024  # Keep the original complete 4,500-Turn counter history.
    )
    registry = sources.parent / "registry.json"
    registry.write_text('{"projects":{}}')
    prefix = [
        sys.executable,
        "-m",
        "loopx.entrypoint",
        "--registry",
        str(registry),
        "--runtime-root",
        str(scope["runtime_root"]),
        "--format",
        "json",
        "benchmark",
    ]

    def cli(*args):
        result = subprocess.run([*prefix, *args], text=True, capture_output=True)
        assert result.returncode == 0, result.stdout + result.stderr
        return json.loads(result.stdout)

    args = [
        "trajectory-pack-register",
        "--goal-id",
        scope["owner_goal_id"],
        "--input-json",
        str(input_path),
        "--source-root",
        str(sources),
        "--title",
        old["title"],
        "--usage-jsonl",
        "usage.jsonl",
        "--usage-session-id",
        "solver-session",
    ]
    registered = cli(*args)
    assert cli(*args) == registered
    view = inspect_pack(**scope, pack_id=registered["pack_id"])
    cost = view["solver_usage"]
    assert cost["artifact_sha256"] == hashlib.sha256(capture.read_bytes()).hexdigest()
    facts = cost["projection"]
    assert facts["completed_turns"] == 4500
    assert facts["input_tokens"] == 450000
    assert facts["cached_input_tokens"] == 270000
    assert facts["uncached_input_tokens"] == 180000
    assert facts["output_tokens"] == 45000
    assert facts["turns"][0]["first_line"] == 2
    assert facts["turns"][-1]["last_line"] == 13501
    assert all(t["usage"]["input_tokens"] == 100 for t in facts["turns"])
    listing = cli("trajectory-packs", "--goal-id", scope["owner_goal_id"])
    assert (
        len(listing["packs"]) == 2
    )  # original optional-off pack plus one replayed pack
    assert (
        next(p for p in listing["packs"] if p["pack_id"] == registered["pack_id"])[
            "solver_usage"
        ]
        == cost
    )
    assert "solver_usage" not in inspect_pack(**scope, pack_id=old["pack_id"])
    assert view["job"] is None and view["result"] is None

    # Keep the original 2 MiB refusal and reduced private-channel negative.
    # The complete counter history above qualifies the current default wire.
    monkeypatch.setattr(effect_runtime, "MAX_REQUEST_BYTES", 2 * 1024 * 1024)
    with pytest.raises(
        effect_runtime.EffectRuntimeRejected, match="request is oversized"
    ):
        effect_runtime.effect_runtime_result("benchmark.trajectory.codex-usage", params)
    monkeypatch.setattr(
        effect_runtime, "MAX_LOCAL_SNAPSHOT_BYTES", effect_runtime.MAX_REQUEST_BYTES
    )
    with pytest.raises(
        effect_runtime.EffectRuntimeRejected, match="local snapshot is oversized"
    ):
        register_pack(
            **scope,
            input_path=input_path,
            source_root=sources,
            title="over limit",
            usage_jsonl="usage.jsonl",
            usage_session_id="solver-session",
        )
    assert len(discover(**scope)["packs"]) == 2


def test_observed_usage_preserves_incomplete_cost_and_default_gate(pack):
    from loopx.control_plane.effect_runtime import EffectRuntimeRejected

    scope, _, old, input_path, sources, _ = pack
    args = dict(
        **scope,
        input_path=input_path,
        source_root=sources,
        title=old["title"],
        usage_jsonl="usage.jsonl",
        usage_session_id="solver-session",
    )
    path = sources / "usage.jsonl"
    path.write_text("\n".join(_usage_fixture().splitlines()[:-1]) + "\n")
    before = path.read_bytes()
    with pytest.raises(EffectRuntimeRejected, match="completed Turn"):
        register_pack(**args)
    registered = register_pack(**args, include_incomplete_usage=True)
    assert registered["analysis_key"] == old["analysis_key"]
    view = inspect_pack(**scope)["solver_usage"]
    assert view["projection"]["method"] == "codex_observed_session_counters_v1"
    assert view["projection"]["input_tokens"] == 140
    assert view["projection"]["incomplete_turn"]["usage"]["input_tokens"] == 40
    assert view["projection"]["completed_turns"] == 1
    assert register_pack(**args, include_incomplete_usage=True) == registered
    assert path.read_bytes() == before
    assert inspect_pack(**scope)["job"] is None
    with pytest.raises(ValueError, match="requires a usage capture"):
        register_pack(
            **{**args, "usage_jsonl": None, "usage_session_id": None},
            include_incomplete_usage=True,
        )
    path.write_bytes(before + b'{"broken":')
    with pytest.raises(ValueError):
        register_pack(**args, include_incomplete_usage=True)
    assert inspect_pack(**scope)["solver_usage"]["applicability"] == "historical"
    path.unlink()
    assert inspect_pack(**scope)["solver_usage"]["reason_code"] == "source_unavailable"


@pytest.mark.parametrize("resumed", [False, True])
def test_observed_usage_real_cli_without_model_dispatch(pack, resumed):
    from loopx.capabilities.benchmark_toolkit.trajectory_assessment_store import read_usage_turn

    scope, _, old, input_path, sources, _ = pack
    rows = [json.loads(line) for line in (_request_usage_fixture() if resumed else _usage_fixture()).splitlines()]
    if resumed:
        first_end = next(row for row in rows if row["payload"].get("type") == "task_complete")
        first_end["payload"].update(type="turn_aborted", reason="SYNTHETIC-PRIVATE-ABORT-REASON")
    else:
        rows[-1]["payload"] = {"type": "turn_aborted", "reason": "SYNTHETIC-PRIVATE-ABORT-REASON"}
        rows.append({"type": "event_msg", "timestamp": "2026-01-01T00:00:07Z",
                     "payload": {"type": "token_count", "info": None}})
    path = sources / "usage.jsonl"
    path.write_text("\n".join(map(json.dumps, rows)) + "\n")
    original = path.read_bytes()
    registry = sources.parent / 'registry-observed.json'
    registry.write_text('{"projects":{}}')
    prefix = [sys.executable, '-m', 'loopx.entrypoint', '--registry', str(registry),
              '--runtime-root', str(scope['runtime_root']), '--format', 'json', 'benchmark']
    args = ['trajectory-pack-register', '--goal-id', scope['owner_goal_id'],
            '--input-json', str(input_path), '--source-root', str(sources), '--title', old['title'],
            '--usage-jsonl', 'usage.jsonl', '--usage-session-id', 'solver-session']
    default = subprocess.run([*prefix, *args], text=True, capture_output=True)
    reason = 'aborted Turn' if resumed else 'completed Turn'
    assert default.returncode != 0 and reason in default.stdout + default.stderr
    observed = subprocess.run([*prefix, *args, '--include-incomplete-usage'], text=True, capture_output=True)
    assert observed.returncode == 0, observed.stdout + observed.stderr
    record = json.loads(observed.stdout)
    discovery = subprocess.run([*prefix, 'trajectory-packs', '--goal-id', scope['owner_goal_id']], text=True, capture_output=True)
    assert discovery.returncode == 0
    view = next(x for x in json.loads(discovery.stdout)['packs'] if x['pack_id'] == record['pack_id'])
    projection = view['solver_usage']['projection']
    assert projection['input_tokens'] == 140 and projection['completed_turns'] == 1
    if resumed:
        assert projection['incomplete_turn'] is None
        [interrupted] = projection['interrupted_turns']
        assert interrupted['turn_id'] == 'a' and interrupted['usage']['input_tokens'] == 100
        assert projection['request_coverage']['compaction_requests'] == 1
        assert projection['request_coverage']['all_requests']['input_tokens'] == 160
        evidence = read_usage_turn(**scope, pack_id=record['pack_id'],
                                   analysis_key=record['analysis_key'], turn_id='a')
        boundary = json.loads(evidence['text'])['events'][-1]['payload']
        assert boundary == {'type': 'turn_aborted', 'turn_id': 'a'}
        assert 'SYNTHETIC-PRIVATE-ABORT-REASON' not in evidence['text']
    else:
        assert projection['incomplete_turn']['usage']['input_tokens'] == 40
        assert projection['incomplete_turn']['last_line'] == len(rows)
        evidence = read_usage_turn(**scope, pack_id=record['pack_id'],
                                   analysis_key=record['analysis_key'], turn_id='b')
        events = json.loads(evidence['text'])['events']
        assert [event['line'] for event in events] == [3, 5, 6]
        assert 'SYNTHETIC-PRIVATE-ABORT-REASON' not in evidence['text']
    assert path.read_bytes() == original
    assert inspect_pack(**scope, pack_id=record['pack_id'])['job'] is None
    assert not list(scope['runtime_root'].rglob('receipt.json'))


@pytest.mark.parametrize("coverage", ["complete", "partial", "conflicting", "invalid_cache"])
def test_loopx_input_attribution_real_transport_and_privacy(pack, monkeypatch, coverage):
    import loopx.capabilities.benchmark_toolkit.trajectory_assessment_store as store

    scope, _, old, input_path, sources, _ = pack
    rows = [json.loads(line) for line in _request_usage_fixture().splitlines()]
    annotations = []
    for response, turn, total, loopx, cached in [
        ("one", "a", 100, 20, 12), ("compact", "a", 20, 5, 4),
        ("two", "b", 40, 15, 10),
    ]:
        annotations.append(dict(type="loopx_input_token_attribution", payload=dict(
            method="provider_input_token_attribution_v1", response_id=response,
            session_id="solver-session", thread_id="solver-session", turn_id=turn,
            root_turn_id=turn, input_tokens=total, loopx_input_tokens=loopx,
            loopx_cached_input_tokens=cached,
            raw_packet="SYNTHETIC-PRIVATE-PACKET-DO-NOT-TRANSPORT")))
    if coverage == "partial":
        annotations = annotations[:1]
    if coverage == "conflicting":
        conflict = json.loads(json.dumps(annotations[0]))
        conflict["payload"]["loopx_input_tokens"] = 21
        annotations.append(conflict)
    if coverage == "invalid_cache":
        annotations[0]["payload"]["loopx_cached_input_tokens"] = True
    path = sources / "usage.jsonl"
    path.write_text("\n".join(json.dumps(row) for row in [*rows, *annotations]) + "\n")
    original = path.read_bytes()
    actual = store.effect_runtime_result
    transported = []

    def observe(command, params, **kwargs):
        if command == "benchmark.trajectory.codex-usage":
            transported.append(params)
        return actual(command, params, **kwargs)

    monkeypatch.setattr(store, "effect_runtime_result", observe)
    registered = register_pack(**scope, input_path=input_path, source_root=sources,
        title="Synthetic attributed input", usage_jsonl="usage.jsonl", usage_session_id="solver-session")
    assert registered["analysis_key"] == old["analysis_key"]
    view = inspect_pack(**scope, pack_id=registered["pack_id"])
    usage = view["solver_usage"]["projection"]
    assert usage["input_tokens"] == 140
    assert usage["request_coverage"]["status"] == "verified"
    attribution = usage["loopx_input"]
    assert attribution["status"] == ("unavailable" if coverage in {"conflicting", "invalid_cache"} else coverage)
    if coverage == "complete":
        assert attribution["loopx_input_tokens"] == 40
        assert attribution["total_input_tokens"] == 160
        assert attribution["input_fraction"] == 0.25
        assert attribution["uncached_input_fraction"] == 0.2
    elif coverage == "partial":
        assert attribution["input_fraction"] is None
        assert attribution["input_fraction_bounds"] == [0.125, 0.5]
    else:
        assert "input_fraction" not in attribution
    assert transported and "SYNTHETIC-PRIVATE-PACKET" not in json.dumps(transported)
    assert path.read_bytes() == original
    assert view["job"] is None and view["result"] is None
    assert "loopx_input" not in inspect_pack(**scope, pack_id=old["pack_id"]).get("solver_usage", {}).get("projection", {})


@pytest.mark.parametrize("incomplete", [False, True])
def test_turn_counter_evidence_preserves_baseline_and_excludes_content(pack, incomplete):
    from loopx.capabilities.benchmark_toolkit.trajectory_assessment_store import read_usage_turn

    scope, _, old, input_path, sources, _ = pack
    rows = [json.loads(line) for line in _usage_fixture().splitlines()]
    for row in rows:
        row["payload"]["private_prompt"] = "MUST_NOT_REACH_BROWSER"
    if incomplete:
        rows.pop()
    capture = sources / "usage.jsonl"
    capture.write_text("\n".join(map(json.dumps, rows)) + "\n")
    registered = register_pack(**scope, input_path=input_path, source_root=sources,
        title=old["title"], usage_jsonl="usage.jsonl", usage_session_id="solver-session",
        include_incomplete_usage=incomplete)
    operation = dict(**scope, pack_id=registered["pack_id"], analysis_key=registered["analysis_key"])
    before = {path: path.read_bytes() for path in scope["runtime_root"].rglob("*") if path.is_file()}
    evidence = read_usage_turn(**operation, turn_id="b")
    events = json.loads(evidence["text"])["events"]
    assert [event["line"] for event in events] == ([3, 5, 6] if incomplete else [3, 5, 6, 7])
    assert events[0]["payload"]["info"]["total_token_usage"]["input_tokens"] == 100
    assert events[2]["payload"]["info"]["total_token_usage"]["input_tokens"] == 140
    assert "MUST_NOT_REACH_BROWSER" not in json.dumps(evidence)
    assert evidence["evidence_kind"] == "usage_counters"
    assert not list(scope["runtime_root"].rglob("receipt.json"))
    assert all(path.read_bytes() == content for path, content in before.items())
    for changes, reason in [({"turn_id": "other"}, "usage_turn_not_captured"),
                            ({"analysis_key": "0" * 64}, "analysis_key_mismatch"),
                            ({"owner_goal_id": "other-owner"}, "pack_not_registered")]:
        with pytest.raises(PackUnavailable, match=reason):
            read_usage_turn(**(operation | {"turn_id": "b"} | changes))
    capture.write_text(capture.read_text() + "{}\n")
    with pytest.raises(PackUnavailable, match="source_changed"):
        read_usage_turn(**operation, turn_id="b")
    capture.unlink()
    with pytest.raises(PackUnavailable, match="source_unavailable"):
        read_usage_turn(**operation, turn_id="b")


def test_authored_case_survives_source_change_and_revises_without_model_job(pack, tmp_path):
    scope, _, original, input_path, sources, _ = pack
    citation = dict(source_id="source", first_line=2, last_line=2)
    study = dict(title="Observed negative result", language="en", summary="No gain was measured.",
                 citations=[citation], sections=[dict(id="background", title="What was measured",
                 text="Utility remained unchanged. The mechanism is unresolved.", citations=[citation])],
                 limitations=["Synthetic illustration, not a benchmark finding."])
    document = tmp_path / "case-study.json"
    document.write_text(json.dumps(study), encoding="utf-8")
    registered = register_pack(**scope, input_path=input_path, source_root=sources,
                               title="Case reading", case_study_json=document)
    op = {**scope, "pack_id": registered["pack_id"], "analysis_key": registered["analysis_key"]}
    assert registered["pack_id"] != original["pack_id"]
    assert registered["analysis_key"] == original["analysis_key"]
    view = inspect_pack(**scope, pack_id=registered["pack_id"])
    assert view["case_study"] == study and view["result"] is None and view["job"] is None
    assert read_citation(**op, **citation)["text"].startswith("The native measurement")
    with pytest.raises(PackUnavailable, match="citation_not_in_result"):
        read_citation(**op, source_id="source", first_line=1, last_line=2)
    assert register_pack(**scope, input_path=input_path, source_root=sources,
                         title="Case reading", case_study_json=document)["pack_id"] == registered["pack_id"]
    study["summary"] = "The evidence does not establish a treatment effect."
    document.write_text(json.dumps(study), encoding="utf-8")
    revised = register_pack(**scope, input_path=input_path, source_root=sources,
                            title="Revised reading", case_study_json=document)
    assert revised["pack_id"] != registered["pack_id"]
    assert inspect_pack(**scope, pack_id=registered["pack_id"])["case_study"]["summary"] == "No gain was measured."
    (sources / "result.txt").write_text("source replaced", encoding="utf-8")
    historical = inspect_pack(**scope, pack_id=registered["pack_id"])
    assert historical["applicability"] == "historical"
    assert historical["case_study"] == view["case_study"]
    assert read_citation(**op, **citation)["text"].startswith("The native measurement")
    assert not list(scope["runtime_root"].glob("benchmark/trajectory-assessments/*/jobs/*"))
    assert "case_study" not in inspect_pack(**scope, pack_id=original["pack_id"])


def test_human_attention_registration_discovery_and_evidence_need_no_analysis(pack):
    scope, _, original, input_path, sources, _ = pack
    data = json.loads(input_path.read_text())
    citation = {"source_id": "source", "first_line": 2, "last_line": 2}
    event = {"event_id": "human-input-1", "episode_id": "episode", "kind": "correction",
             "necessity": "avoidable", "occurred_at": "2026-01-01T00:10:00Z",
             "active": None, "request": None, "citation": citation}
    text = json.dumps({"schema_version": "trajectory_human_attention_v1", "scope": data["scope"],
                       "start": "2026-01-01T00:00:00Z", "end": "2026-01-01T01:00:00Z",
                       "complete": False, "events": [event, event]})
    (sources / "attention.json").write_text(text)
    data["human_attention_source_id"] = "attention"
    data["sources"].append({"id": "attention", "artifact": "attention.json",
                            "artifact_sha256": hashlib.sha256(text.encode()).hexdigest(), "first_line": 1, "text": text})
    input_path.write_text(json.dumps(data))
    registered = register_pack(**scope, input_path=input_path, source_root=sources, title="Human observations")
    assert registered["human_attention"]["projection"]["total"] == 1
    view = inspect_pack(**scope)
    assert view["job"] is None and view["result"] is None
    projection = view["human_attention"]["projection"]
    assert projection["active_ms"] is None and projection["wait_ms"] is None
    assert projection["optimization_points"] == [{"kind": "correction", "event_ids": [event["event_id"]]}]
    assert discover(**scope)["packs"][-1]["human_attention"] == view["human_attention"]
    op = {**scope, "pack_id": registered["pack_id"], "analysis_key": registered["analysis_key"]}
    observed = read_citation(**op, **citation)
    assert observed["text"].startswith("The native measurement")
    with pytest.raises(PackUnavailable, match="analysis_key_mismatch"):
        read_citation(**{**op, "analysis_key": original["analysis_key"]}, **citation)
    assert "human_attention" not in inspect_pack(**scope, pack_id=original["pack_id"])
    (sources / "attention.json").write_text("source replaced")
    historical = inspect_pack(**scope)
    assert historical["human_attention"]["applicability"] == "historical"
    assert historical["human_attention"]["projection"] == projection
    assert read_citation(**op, **citation)["applicability"] == "historical"
    assert not list(scope["runtime_root"].glob("benchmark/trajectory-assessments/*/jobs/*"))


@pytest.mark.skipif(os.name != "posix", reason="POSIX receipt permissions and links")
@pytest.mark.parametrize("redirect", [False, True])
def test_attention_read_never_initializes_or_reprotects_chat_store(tmp_path, redirect):
    from loopx.capabilities.benchmark_toolkit.trajectory_human_attention_capture import (
        prepare_verified_loopx_human_attention,
    )

    store = ChatActionStore(tmp_path / "chat" / "actions")
    original = store.path
    if redirect:
        original = store.path.with_name("other.json")
        store.path.rename(original)
        store.path.symlink_to(original)
    original.chmod(0o400)
    before = original.stat()
    args = dict(runtime_root=tmp_path, source_root=tmp_path,
                input_value={"scope": {"goal_id": "solver"}, "sources": []},
                start="2026-01-01T00:00:00Z", end="2026-01-01T01:00:00Z")
    if redirect:
        with pytest.raises(ValueError, match="unavailable"):
            prepare_verified_loopx_human_attention(**args)
    else:
        prepare_verified_loopx_human_attention(**args)
    assert original.stat().st_mode == before.st_mode
    assert original.stat().st_ctime_ns == before.st_ctime_ns
    assert store.path.is_symlink() == redirect


def test_authenticated_loopx_card_decisions_capture_through_registration_cli(
    pack, tmp_path
):
    scope, _, original, input_path, sources, _ = pack
    store = ChatActionStore(scope["runtime_root"] / "chat" / "actions")
    now = datetime.now(timezone.utc).replace(microsecond=0)
    start = now - timedelta(minutes=10)
    operation_delivered = now - timedelta(minutes=8)
    operation_confirmed = now - timedelta(minutes=3)
    review_delivered = now - timedelta(minutes=6)
    review_confirmed = now - timedelta(minutes=2)
    end = now + timedelta(minutes=1)

    operation = store.create_preview(
        action_kind="operation.execute",
        summary="Confirm one bounded synthetic operation",
        normalized_parameters={
            "goal_id": "solver",
            "payload_digest": "a" * 64,
            "projection_digest": "b" * 64,
            "destination_account_ref": "account:synthetic",
            "expires_at": (now + timedelta(hours=1)).isoformat(),
            "authorized_principals": ["lark:ou_attention_fixture"],
            "executor": {"revision": "fixture-v1"},
        },
        context={"kind": "goal", "goal_id": "solver"},
        expected_state_fingerprint="operation-state",
        permission_classification="protected",
        validation_evidence=[],
        available_transitions=["cancel"],
        idempotency_key="attention-operation-fixture",
    )
    operation = store.arm_operation(operation["proposal_id"])
    operation = store.record_operation_delivery(
        operation["proposal_id"],
        delivery={
            "provider": "lark",
            "message_id": "om_attention_operation",
            "chat_id": "oc_attention_fixture",
            "app_id": "cli_attention_fixture",
            "binding_digest": "c" * 64,
            "card_digest": "d" * 64,
            "delivered_at": operation_delivered.isoformat(),
        },
    )
    with pytest.raises(ValueError, match="human actor"):
        store.decide_operation(
            operation["proposal_id"],
            decision="confirm",
            confirmation={
                "provider": "lark",
                "event_id": "evt_attention_operation",
                "principal": "lark:ou_attention_fixture",
                "message_id": "om_attention_operation",
                "chat_id": "oc_attention_fixture",
                "app_id": "cli_attention_fixture",
                "surface_kind": "group_message_card",
                "interaction_kind": "button_callback",
                "confirmation_digest": operation["operation"]["confirmation_digest"],
                "card_digest": "d" * 64,
                "confirmed_at": operation_confirmed.isoformat(),
                "actor_class": "system",
                "verification_kind": AUTHENTICATED_LARK_CARD_CALLBACK,
            },
        )
    store.decide_operation(
        operation["proposal_id"],
        decision="confirm",
        confirmation={
            "provider": "lark",
            "event_id": "evt_attention_operation",
            "principal": "lark:ou_attention_fixture",
            "message_id": "om_attention_operation",
            "chat_id": "oc_attention_fixture",
            "app_id": "cli_attention_fixture",
            "surface_kind": "group_message_card",
            "interaction_kind": "button_callback",
            "confirmation_digest": operation["operation"]["confirmation_digest"],
            "card_digest": "d" * 64,
            "confirmed_at": operation_confirmed.isoformat(),
            "actor_class": HUMAN_ACTOR_CLASS,
            "verification_kind": AUTHENTICATED_LARK_CARD_CALLBACK,
        },
    )

    review = store.create_preview(
        action_kind="team.plan",
        summary="Review one bounded synthetic team plan",
        normalized_parameters={"goal_id": "solver"},
        context={"kind": "goal", "goal_id": "solver"},
        expected_state_fingerprint="review-state",
        permission_classification="durable_write",
        validation_evidence=[],
        available_transitions=["apply", "cancel"],
        idempotency_key="attention-review-fixture",
    )
    store.prepare_review_card_delivery(
        review["proposal_id"],
        audience_ids=["goal:solver"],
        authorized_principal="lark:ou_attention_fixture",
    )
    submitted_card = {"schema": "2.0", "body": {"elements": []}}
    card_digest = hashlib.sha256(
        json.dumps(
            submitted_card,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    store.record_review_card_delivery(
        review["proposal_id"],
        audience_id="goal:solver",
        delivery={
            "provider": "lark",
            "message_id": "om_attention_review",
            "chat_id": "oc_attention_fixture",
            "app_id": "cli_attention_fixture",
            "cli_bin": "lark-cli",
            "sender_profile": "attention-fixture",
            "binding_digest": "e" * 64,
            "card_digest": card_digest,
            "submitted_card": submitted_card,
            "delivered_at": review_delivered.isoformat(),
            "authorized_principal": "lark:ou_attention_fixture",
        },
    )
    store.decide_review_card(
        review["proposal_id"],
        decision="reject",
        confirmation={
            "provider": "lark",
            "event_id": "evt_attention_review",
            "principal": "lark:ou_attention_fixture",
            "message_id": "om_attention_review",
            "chat_id": "oc_attention_fixture",
            "app_id": "cli_attention_fixture",
            "audience_id": "goal:solver",
            "state_fingerprint": "review-state",
            "card_digest": card_digest,
            "confirmed_at": review_confirmed.isoformat(),
            "actor_class": HUMAN_ACTOR_CLASS,
            "verification_kind": AUTHENTICATED_LARK_CARD_CALLBACK,
        },
    )
    # Model a receipt written before explicit human markers were introduced.
    # Only the complete historical authenticated-card shape is eligible for
    # conservative backfill; the source projection labels it as legacy.
    stored_actions = json.loads(store.path.read_text(encoding="utf-8"))
    legacy_confirmation = stored_actions["proposals"][review["proposal_id"]][
        "review_card"
    ]["confirmation"]
    legacy_confirmation.pop("actor_class")
    legacy_confirmation.pop("verification_kind")

    spoofed_operation = json.loads(
        json.dumps(stored_actions["proposals"][operation["proposal_id"]])
    )
    spoofed_operation["proposal_id"] = "proposal-spoofed-surface"
    spoofed_operation["operation"]["confirmation"].update(
        event_id="evt_spoofed_surface", surface_kind="dashboard"
    )
    stored_actions["proposals"][spoofed_operation["proposal_id"]] = spoofed_operation

    # Absence on both sides is not evidence of matching deliveries.
    incomplete = json.loads(json.dumps(stored_actions["proposals"][operation["proposal_id"]]))
    incomplete["proposal_id"] = "proposal-missing-message"
    incomplete["operation"]["confirmation"]["event_id"] = "evt_missing_message"
    for side in ("confirmation", "delivery"):
        del incomplete["operation"][side]["message_id"]
    stored_actions["proposals"][incomplete["proposal_id"]] = incomplete

    incomplete_legacy = json.loads(
        json.dumps(stored_actions["proposals"][review["proposal_id"]])
    )
    incomplete_legacy["proposal_id"] = "proposal-incomplete-legacy"
    incomplete_legacy["review_card"]["confirmation"].pop("event_id")
    stored_actions["proposals"][incomplete_legacy["proposal_id"]] = incomplete_legacy

    cross_goal = json.loads(
        json.dumps(stored_actions["proposals"][operation["proposal_id"]])
    )
    cross_goal["proposal_id"] = "proposal-cross-goal"
    cross_goal["normalized_parameters"]["goal_id"] = "other-goal"
    cross_goal["operation"]["confirmation"]["event_id"] = "evt_cross_goal"
    stored_actions["proposals"][cross_goal["proposal_id"]] = cross_goal
    store.path.write_text(
        json.dumps(stored_actions, ensure_ascii=False), encoding="utf-8"
    )

    unchanged_input = input_path.read_bytes()
    registry = tmp_path / "attention-registry.json"
    registry.write_text(json.dumps({"goals": []}), encoding="utf-8")
    command = [
        sys.executable,
        "-m",
        "loopx.cli",
        "--registry",
        str(registry),
        "--runtime-root",
        str(scope["runtime_root"]),
        "--format",
        "json",
        "benchmark",
        "trajectory-pack-register",
        "--goal-id",
        scope["owner_goal_id"],
        "--input-json",
        str(input_path),
        "--source-root",
        str(sources),
        "--title",
        "Authenticated LoopX attention",
        "--loopx-human-attention-start",
        start.isoformat().replace("+00:00", "Z"),
        "--loopx-human-attention-end",
        end.isoformat().replace("+00:00", "Z"),
        "--preserve-default",
    ]
    source_before = {
        path.relative_to(sources): path.read_bytes()
        for path in sources.rglob("*")
        if path.is_file()
    }
    runtime_before = {
        path.relative_to(scope["runtime_root"]): path.read_bytes()
        for path in scope["runtime_root"].rglob("*")
        if path.is_file()
    }
    invalid_data = json.loads(unchanged_input)
    invalid_data["sources"][0]["artifact_sha256"] = "0" * 64
    invalid_input = tmp_path / "attention-input-with-changed-source.json"
    invalid_input.write_text(json.dumps(invalid_data), encoding="utf-8")
    invalid_command = [
        str(invalid_input) if argument == str(input_path) else argument
        for argument in command
    ]
    invalid = subprocess.run(
        invalid_command, capture_output=True, text=True, check=False
    )
    assert invalid.returncode == 1
    assert json.loads(invalid.stdout)["error"] == "source_changed"
    assert {
        path.relative_to(sources): path.read_bytes()
        for path in sources.rglob("*")
        if path.is_file()
    } == source_before
    assert {
        path.relative_to(scope["runtime_root"]): path.read_bytes()
        for path in scope["runtime_root"].rglob("*")
        if path.is_file()
    } == runtime_before
    completed = subprocess.run(command, capture_output=True, text=True, check=True)
    registered = json.loads(completed.stdout)
    projection = registered["human_attention"]["projection"]
    assert projection["complete"] is False
    assert projection["total"] == 2
    assert projection["counts"]["approval"] == 1
    assert projection["counts"]["review"] == 1
    assert projection["required"] == 0
    assert projection["unknown"] == 2
    assert projection["active_ms"] is None
    assert projection["wait_ms"] == 6 * 60 * 1000
    assert projection["optimization_points"] == []
    assert input_path.read_bytes() == unchanged_input
    assert inspect_pack(**scope, pack_id=original["pack_id"]).get("human_attention") is None

    view = inspect_pack(**scope, pack_id=registered["pack_id"])
    assert view["job"] is None and view["result"] is None
    assert view["human_attention"]["projection"] == projection
    first_event = projection["events"][0]
    observed = read_citation(
        **scope,
        pack_id=registered["pack_id"],
        analysis_key=registered["analysis_key"],
        **first_event["citation"],
    )
    assert '"actor_class":"human"' in observed["text"]
    assert '"verification_kind":"lark_authenticated_card_callback_v1"' in observed["text"]
    assert "ou_attention_fixture" not in observed["text"]
    assert "payload" not in observed["text"]
    legacy_event = projection["events"][1]
    legacy_observed = read_citation(
        **scope,
        pack_id=registered["pack_id"],
        analysis_key=registered["analysis_key"],
        **legacy_event["citation"],
    )
    assert '"actor_class":"human"' in legacy_observed["text"]
    assert (
        '"verification_kind":"legacy_lark_authenticated_card_callback_v0"'
        in legacy_observed["text"]
    )
    assert "ou_attention_fixture" not in legacy_observed["text"]
    receipt_artifact = next(sources.glob("loopx-human-attention-receipts-*.jsonl"))
    assert "evt_cross_goal" not in receipt_artifact.read_text(encoding="utf-8")
    assert len(list(sources.glob("loopx-human-attention-*.json*"))) == 2
    replay = subprocess.run(command, capture_output=True, text=True, check=True)
    assert json.loads(replay.stdout)["pack_id"] == registered["pack_id"]

    other_principal = json.loads(
        json.dumps(stored_actions["proposals"][operation["proposal_id"]])
    )
    other_principal["proposal_id"] = "proposal-other-principal"
    other_principal["normalized_parameters"]["authorized_principals"] = [
        "lark:ou_other_fixture"
    ]
    other_principal["operation"]["confirmation"].update(
        event_id="evt_other_principal", principal="lark:ou_other_fixture"
    )
    stored_actions["proposals"][other_principal["proposal_id"]] = other_principal
    store.path.write_text(
        json.dumps(stored_actions, ensure_ascii=False), encoding="utf-8"
    )
    mixed = subprocess.run(command, capture_output=True, text=True, check=False)
    assert mixed.returncode == 1
    assert json.loads(mixed.stdout)["error"] == (
        "LoopX attention capture requires one human principal"
    )
    assert len(list(sources.glob("loopx-human-attention-*.json*"))) == 2


def test_trajectory_assessment_store_reuses_effect_runtime_request_scope(pack, monkeypatch):
    from loopx.control_plane import effect_runtime

    scope, _, first, input_path, sources, _ = pack
    second_data = json.loads(input_path.read_text(encoding="utf-8"))
    second_data["scope"] = {**second_data["scope"], "revision": "fixed-2"}
    second_input = input_path.parent / "input-2.json"
    second_input.write_text(json.dumps(second_data, ensure_ascii=False), encoding="utf-8")

    fingerprints: list[str] = []
    original_fp = effect_runtime._runtime_fingerprint

    def counting_fp(*args, **kwargs):
        value = original_fp(*args, **kwargs)
        fingerprints.append(value)
        return value

    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint", counting_fp)

    second = register_pack(
        **scope,
        input_path=second_input,
        source_root=sources,
        title="Case 2 · 续作",
        base_pack_id=first["pack_id"],
    )
    assert second["ok"] is True
    assert len(fingerprints) == 1

    fingerprints.clear()
    catalog = discover(**scope, output_language="zh")
    assert len(catalog["packs"]) == 2
    assert len(fingerprints) == 1

    fingerprints.clear()
    detail = inspect_pack(**scope, pack_id=second["pack_id"], output_language="zh")
    assert detail["ok"] is True
    assert "continuation" in detail
    assert len(fingerprints) == 1


def test_source_scoped_deep_namespace_uses_windows_extended_path_without_shortening_hashes(
    tmp_path, monkeypatch
):
    """Issue #7363: deep source-scoped research paths route through windows_extended_path."""
    import hashlib
    import shutil
    from pathlib import Path
    from loopx.capabilities.benchmark_toolkit import (
        trajectory_assessment as ta,
        trajectory_assessment_store as store,
    )
    from loopx.control_plane.runtime.file_paths import windows_extended_path

    seen_paths: list[str] = []

    def tracking_extended_path(path: Path) -> Path:
        seen_paths.append(str(path))
        return windows_extended_path(path)

    monkeypatch.setattr(ta, "windows_extended_path", tracking_extended_path)
    monkeypatch.setattr(store, "windows_extended_path", tracking_extended_path)

    # Mirror RuntimeWorkspaceServer's goal-sources/<64-char namespace> layout.
    namespace = "a" * 64
    analysis_anchor = tmp_path / "source-analysis"
    deep_runtime_root = analysis_anchor / "goal-sources" / namespace
    sources = tmp_path / "sources"
    try:
        sources.mkdir()
        evidence = b"line one\nObserved measurement without utility test.\n"
        (sources / "facts.txt").write_bytes(evidence)
        input_path = tmp_path / "input.json"
        input_path.write_text(
            json.dumps(
                {
                    "schema_version": "trajectory_assessment_input_v1",
                    "scope": {
                        "goal_id": "owner-goal",
                        "case_id": "deep-source",
                        "run_id": "run-1",
                        "revision": "rev-1",
                        "window": "one episode",
                    },
                    "objective": "Verify source-scoped long-path handling",
                    "selection": {
                        "rule": "fixed synthetic episode",
                        "population_episodes": 1,
                        "exhaustive": True,
                    },
                    "sources": [
                        {
                            "id": "facts",
                            "artifact": "facts.txt",
                            "artifact_sha256": hashlib.sha256(evidence).hexdigest(),
                            "first_line": 2,
                            "text": "Observed measurement without utility test.",
                        }
                    ],
                    "episodes": [
                        {
                            "id": "ep-1",
                            "question": "Was native utility tested?",
                            "source_ids": ["facts"],
                            "eligible_metrics": ["benefit_test"],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

        registered = register_pack(
            runtime_root=deep_runtime_root,
            owner_goal_id="owner-goal",
            input_path=input_path,
            source_root=sources,
            title="Deep source-scoped pack",
        )
        assert registered["ok"] is True
        # Full 64-char SHA-256 hashes and namespace isolation must stay intact.
        assert len(registered["pack_id"]) == 64
        assert len(registered["analysis_key"]) == 64

        owner_dir = store._owner(deep_runtime_root, "owner-goal")
        pack_manifest = owner_dir / "packs" / f"{registered['pack_id']}.json"
        assert len(str(pack_manifest)) > 260
        assert windows_extended_path(pack_manifest).is_file()
        assert any(
            f".{registered['pack_id']}.json." in p and p.endswith(".tmp")
            for p in seen_paths
        ), "_write must pass pack manifest unique .tmp path through windows_extended_path"
        assert any(
            namespace in p and "trajectory-assessments" in p for p in seen_paths
        ), "_owner must preserve the full source namespace and route through windows_extended_path"

        catalog = discover(runtime_root=deep_runtime_root, owner_goal_id="owner-goal")
        assert catalog["ok"] is True and len(catalog["packs"]) == 1
        detail = inspect_pack(
            runtime_root=deep_runtime_root,
            owner_goal_id="owner-goal",
            pack_id=registered["pack_id"],
        )
        assert detail["ok"] is True and detail["pack_id"] == registered["pack_id"]
    finally:
        shutil.rmtree(windows_extended_path(analysis_anchor), ignore_errors=True)


def test_source_scoped_deep_namespace_register_execute_and_readback_end_to_end(
    tmp_path, monkeypatch
):
    """Issue #7363 end-to-end: register deep source pack, cancel/reject controls, execute synthetic provider, read back raw output & hashes."""
    import shutil
    import tempfile
    import threading
    import time
    from pathlib import Path
    from loopx.capabilities.benchmark_toolkit import (
        trajectory_assessment as ta,
        trajectory_assessment_store as store,
    )
    from loopx.control_plane.runtime.file_paths import windows_extended_path

    short_temp = Path(tempfile.mkdtemp(prefix="lx-"))
    original_provider_paths = ta._provider_process_paths

    def forced_windows_paths(directory: Path):
        return original_provider_paths(directory, platform_name="nt")

    monkeypatch.setattr(tempfile, "tempdir", str(short_temp))
    if os.name != "nt":
        monkeypatch.setattr(ta, "_provider_process_paths", forced_windows_paths)

    analysis_anchor = tmp_path / "source-analysis"
    source_anchor = tmp_path / "deep-evidence"
    overlong_temp_anchor = tmp_path / ("t" * 80)
    try:
        namespace = "c" * 64
        deep_runtime_root = analysis_anchor / "goal-sources" / namespace
        deep_source_root = (
            source_anchor
            / ("s" * 70)
            / ("r" * 70)
            / ("e" * 70)
            / "artifacts"
        )
        windows_extended_path(deep_source_root).mkdir(parents=True)
        evidence_line = "Native long-path evidence verified without truncating hashes."
        evidence = f"header line\n{evidence_line}\n".encode("utf-8")
        evidence_sha256 = hashlib.sha256(evidence).hexdigest()
        windows_extended_path(deep_source_root / "facts.txt").write_bytes(evidence)
        assert len(str(deep_source_root / "facts.txt")) > 260

        input_path = deep_source_root / "input.json"
        windows_extended_path(input_path).write_text(
            json.dumps(
                {
                    "schema_version": "trajectory_assessment_input_v1",
                    "scope": {
                        "goal_id": "owner-goal",
                        "case_id": "deep-e2e",
                        "run_id": "run-e2e",
                        "revision": "rev-e2e",
                        "window": "one episode",
                    },
                    "objective": "Verify end-to-end default-Windows long-path execution",
                    "selection": {
                        "rule": "fixed synthetic episode",
                        "population_episodes": 1,
                        "exhaustive": True,
                    },
                    "sources": [
                        {
                            "id": "facts",
                            "artifact": "facts.txt",
                            "artifact_sha256": evidence_sha256,
                            "first_line": 2,
                            "text": evidence_line,
                        }
                    ],
                    "episodes": [
                        {
                            "id": "ep-1",
                            "question": "Was native utility tested?",
                            "source_ids": ["facts"],
                            "eligible_metrics": ["benefit_test"],
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        # 1. Register using plain long paths (production API owns extended-path IO).
        registered = register_pack(
            runtime_root=deep_runtime_root,
            owner_goal_id="owner-goal",
            input_path=input_path,
            source_root=deep_source_root,
            title="Deep source-scoped end-to-end pack",
        )
        assert registered["ok"] is True
        assert len(registered["pack_id"]) == 64
        assert len(registered["analysis_key"]) == 64

        owner_dir = store._owner(deep_runtime_root, "owner-goal")
        pack_manifest_path = owner_dir / "packs" / f"{registered['pack_id']}.json"
        assert len(str(pack_manifest_path)) > 260
        persisted_manifest = json.loads(
            windows_extended_path(pack_manifest_path).read_text(encoding="utf-8")
        )
        expected_plain_source_root = ta._windows_plain_path(
            windows_extended_path(deep_source_root).resolve(strict=True)
        )
        assert persisted_manifest["source_root"] == expected_plain_source_root
        assert not persisted_manifest["source_root"].startswith("\\\\?\\")
        assert persisted_manifest["analysis_key"] == registered["analysis_key"]
        assert (
            persisted_manifest["input"]["sources"][0]["artifact_sha256"]
            == evidence_sha256
        )

        operation = dict(
            runtime_root=deep_runtime_root,
            owner_goal_id="owner-goal",
            pack_id=registered["pack_id"],
            analysis_key=registered["analysis_key"],
        )
        deep_job_dir = owner_dir / "jobs" / registered["analysis_key"]
        assert len(str(deep_job_dir)) > 260

        # 2. Cancel control via store entrypoints: child launches in short staged cwd,
        # cancel_pack stops it, receipt persists cancelled state, and staging dir is removed.
        cancel_cwd_log = short_temp / "cancel-cwd.txt"
        cancel_codex = _write_synthetic_codex(
            short_temp,
            "codex-e2e-cancel",
            f"""import os, time
from pathlib import Path
cwd = os.getcwd()
assert len(cwd) <= 240, f"cwd too long: {{len(cwd)}}"
Path({str(cancel_cwd_log)!r}).write_text(cwd, encoding="utf-8")
time.sleep(30)
""",
        )
        cancel_results: list[dict] = []
        cancel_errors: list[BaseException] = []

        def run_cancel_job() -> None:
            try:
                cancel_results.append(execute_pack(**operation, codex=cancel_codex))
            except BaseException as exc:  # pragma: no cover - surfaced by assertion below
                cancel_errors.append(exc)

        worker = threading.Thread(target=run_cancel_job)
        worker.start()
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if (
                cancel_cwd_log.is_file()
                and windows_extended_path(deep_job_dir / "receipt.json").is_file()
                and ta.read_job(deep_job_dir)["status"] == "running"
            ):
                break
            time.sleep(0.02)
        try:
            cancel_ack = cancel_pack(**operation)
            assert cancel_ack["cancel_requested"] is True
        finally:
            windows_extended_path(deep_job_dir / "cancel.request").touch()
            worker.join(15)
        assert not worker.is_alive()
        assert cancel_errors == []
        assert cancel_results[0]["status"] == "cancelled"
        assert ta.read_job(deep_job_dir)["status"] == "cancelled"
        assert not windows_extended_path(deep_job_dir / "assessment.json").exists()
        cancel_cwd = Path(cancel_cwd_log.read_text(encoding="utf-8"))
        assert len(str(cancel_cwd)) <= 240
        assert not str(cancel_cwd).startswith("\\\\?\\")
        assert not cancel_cwd.exists(), "cancelled staged provider cwd must be removed"
        assert [p for p in short_temp.iterdir() if p.name.startswith("lxta-")] == []

        # 3. Reject control via store entrypoint: overlong TEMP fails closed before staging
        # and persists terminal failed status without leaving any staging directory behind.
        # Keep the already-running TypeScript Effect runtime pinned to short_temp so its
        # locator lookup does not try to re-spawn Node with cwd=overlong_temp on native Windows.
        from loopx.control_plane import effect_runtime as er

        live_runtime_dir = er._runtime_dir()
        overlong_temp = overlong_temp_anchor / ("u" * 80) / ("v" * 85)
        windows_extended_path(overlong_temp).mkdir(parents=True)
        with monkeypatch.context() as reject_patch:
            reject_patch.setattr(er, "_runtime_dir", lambda: live_runtime_dir)
            reject_patch.setattr(tempfile, "tempdir", str(overlong_temp))
            with pytest.raises(OSError, match="Windows process path limit"):
                execute_pack(**operation, retry=True, codex=cancel_codex)
        rejected_receipt = ta.read_job(deep_job_dir)
        assert rejected_receipt["status"] == "failed"
        assert "Windows process path limit" in rejected_receipt["error"]
        assert not windows_extended_path(deep_job_dir / "assessment.json").exists()
        assert [
            p
            for p in windows_extended_path(overlong_temp).iterdir()
            if p.name.startswith("lxta-")
        ] == []
        assert [p for p in short_temp.iterdir() if p.name.startswith("lxta-")] == []

        # 4. Succeeding retry: synthetic provider runs in short staging dir, raw output bytes
        # and terminal receipt persist in canonical >260-char job dir, and staging dir is cleaned.
        cwd_log = short_temp / "child-cwd.txt"
        output_payload = json.dumps(
            {
                "assessments": [
                    dict(
                        episode_id="ep-1",
                        metric="benefit_test",
                        verdict="yes",
                        reason="Verified cited native long-path evidence.",
                        citations=[dict(source_id="facts", first_line=2, last_line=2)],
                    )
                ],
                "limitations": ["Synthetic process; not model quality evidence"],
                "synthesis": {
                    "summary": {
                        "text": "End-to-end long-path execution succeeded.",
                        "episode_ids": ["ep-1"],
                        "citations": [dict(source_id="facts", first_line=2, last_line=2)],
                    },
                    "findings": [],
                    "next_experiments": [],
                },
            },
            ensure_ascii=False,
        )
        script_body = f"""import json, os, sys
from pathlib import Path
cwd = os.getcwd()
assert len(cwd) <= 240, f"cwd too long: {{len(cwd)}}"
Path({str(cwd_log)!r}).write_text(cwd, encoding="utf-8")
schema_arg = Path(sys.argv[sys.argv.index("--output-schema") + 1])
assert schema_arg.is_file() and len(str(schema_arg)) <= 250
out_arg = Path(sys.argv[sys.argv.index("-o") + 1])
assert len(str(out_arg)) <= 250
out_arg.write_bytes({output_payload.encode("utf-8")!r})
sys.stdout.buffer.write((json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 9, "output_tokens": 4}}}}) + "\\n").encode("utf-8"))
"""
        codex_bin = _write_synthetic_codex(short_temp, "codex-e2e", script_body)

        job = execute_pack(**operation, retry=True, codex=codex_bin)
        assert job["status"] == "succeeded"
        assert job["attempt"] == 3
        assert job["analysis_key"] == registered["analysis_key"]

        child_cwd = Path(cwd_log.read_text(encoding="utf-8"))
        assert len(str(child_cwd)) <= 240
        assert not str(child_cwd).startswith("\\\\?\\")
        assert not child_cwd.exists(), "staged provider cwd must be removed after exit"
        assert [p for p in short_temp.iterdir() if p.name.startswith("lxta-")] == []

        raw_model_output = windows_extended_path(
            deep_job_dir / "model-output.json"
        ).read_bytes()
        assert raw_model_output == output_payload.encode("utf-8")

        persisted_receipt = json.loads(
            windows_extended_path(deep_job_dir / "receipt.json").read_text(
                encoding="utf-8"
            )
        )
        assert persisted_receipt["status"] == "succeeded"
        assert persisted_receipt["analysis_key"] == registered["analysis_key"]
        assert len(persisted_receipt["input_sha256"]) == 64
        assert len(persisted_receipt["assessment_sha256"]) == 64

        detail = inspect_pack(
            runtime_root=deep_runtime_root,
            owner_goal_id="owner-goal",
            pack_id=registered["pack_id"],
        )
        assert detail["ok"] is True
        assert detail["pack_id"] == registered["pack_id"]
        assert detail["analysis_key"] == registered["analysis_key"]
        assert detail["result"]["metrics"][1]["yes"] == 1

        citation = read_citation(
            **operation, source_id="facts", first_line=2, last_line=2
        )
        assert citation["text"] == evidence_line
        assert windows_extended_path(deep_source_root / "facts.txt").read_bytes() == evidence
    finally:
        shutil.rmtree(windows_extended_path(analysis_anchor), ignore_errors=True)
        shutil.rmtree(windows_extended_path(source_anchor), ignore_errors=True)
        shutil.rmtree(windows_extended_path(overlong_temp_anchor), ignore_errors=True)
        shutil.rmtree(windows_extended_path(short_temp), ignore_errors=True)
