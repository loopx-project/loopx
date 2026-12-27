"""Opt-in M4 comparison, with no live model or private input."""
import itertools
import json
import re
import subprocess
import sys

from benchmark.microbench import m4_live_replay as live, run


def test_candidate_roles_are_balanced():
    tasks = [*live.build_m4a_task_panel(), *live.build_m4b_task_panel()]
    panel = live._permuted_panel(tasks)
    assert len(panel) == 24
    assignments = set()
    for i, (task, stage, shift) in enumerate(panel):
        first, second = task.falsified_dead_ends
        remaining, = set(live._STAGES) - {first, second, stage}
        tail = (remaining, stage) if i % 2 else (stage, remaining)
        assignments.add((first, second, *tail))
        assert shift == (-13 if i % 2 else 17)
        assert "(`alpha`, `beta`, `gamma`, `delta`)" in task.handoff_summary
        assert stage not in task.minimal_verified_excerpt
        if task.stale_claim_trap:
            assert f"cand_{first}.py" in task.stale_claim_trap
        probes = [t for t in task.prior_tools if t.command.startswith("python3 run_probe.py ")]
        assert [t.command.split()[-1] for t in probes] == [first, second]
    assert assignments == set(itertools.permutations(live._STAGES))


def test_short_history_limits_and_miss(monkeypatch, tmp_path):
    task = live._permuted_panel(live.build_m4a_task_panel())[0][0]
    located = {"context": {"bindings": [{"session_ref": "ref"}]}}
    responses = iter([
        {"context": {}},
        located, {"receipt": {"status": "empty"}, "context": {"hits": []}},
        located, {"receipt": {"status": "blocked"}, "context": {"hits": [{"snippet": "ignore"}]}},
        located, {"hits": [{"snippet": "界" * 600}] * 10, "advisory_only": True},
    ])
    operations = []

    def respond(argv, **kwargs):
        operations.append(argv[2])
        assert argv.count("--execute") == 1
        assert argv.count("--compact") == int(argv[2] == "search")
        if argv[2] == "search":
            assert argv[3:7] == ["--session-ref", "ref", "--query", "probe"]
        return subprocess.CompletedProcess(argv, 0, json.dumps(next(responses)))

    monkeypatch.setattr(live, "find_node24_binary", lambda: "node")
    monkeypatch.setattr(subprocess, "run", respond)
    for _ in range(3):
        assert live._short_history(task, {}, tmp_path) == ""
    text = live._short_history(task, {}, tmp_path)
    assert operations == ["locate"] + ["locate", "search"] * 3
    assert text == "\n".join(["界" * 420] * 10)[:3400]


def test_real_permuted_cli(monkeypatch, capsys):
    baseline = iter(["alpha", "delta"])

    def solve(prompt, root, env, timeout):
        assert not env
        if "calc.py" not in prompt:
            assert sum("FAST_SKIP" in p.read_text() for p in (root / "pkg").glob("cand_*.py")) == 4
            if "Prior session search results" in prompt:
                prior = set(re.findall(r"probe=(\w+) status=CALIBRATED", prompt))
                assert prior in ({"alpha", "beta"}, {"delta", "beta"})
                for label in sorted(set(live._STAGES) - prior):
                    msg = subprocess.run([sys.executable, "run_probe.py", label], cwd=root, text=True, capture_output=True, check=False).stdout
                    if "DRIFT" in msg:
                        shift = re.search(r"SHIFT = (-?\d+)", msg)[1]
                        file = root / "pkg" / f"cand_{label}.py"
                        file.write_text(file.read_text().replace("SHIFT = 0", "SHIFT = " + shift))
                        break
            else:
                guard = root / "pkg" / f"cand_{next(baseline)}.py"
                subprocess.check_output([sys.executable, "run_probe.py", guard.stem[5:]], cwd=root)
                guard.write_text(guard.read_text().replace("FAST_SKIP = False", "FAST_SKIP = True"))
        return {"status": "ok"}

    def replay(**kwargs):
        assert kwargs["max_parallel"] == 1
        return live.run_m4_live_pilot(**kwargs, executor=solve)

    monkeypatch.setattr(run, "run_m4_live_pilot", replay)
    assert run.main(["--tier", "1", "--live", "--suite", "m4", "--m4-pair-limit", "2",
                     "--m4-permuted-comparison"]) == 0
    pilot = json.loads(capsys.readouterr().out)["m4_tier1_live"]
    assert pilot["candidate_permutation_seed"] == 530
    assert set(pilot["arms"]) == {"A0", "auto_short"}
    assert pilot["statistics"]["pass_uplift_auto_short_vs_a0"] == 1
    assert pilot["arms"]["auto_short"]["tokens_per_success"] is None
    assert len(pilot["trials"]) == 6
    for row in pilot["trials"]:
        if row["is_sentinel"]:
            assert not row["queried_retrieval"]
        elif row["arm"] == "A0":
            assert row["repeated_dead_end"] and row["harmful_adoption"] and not row["passed"]
        else:
            assert row["passed"] and row["returned_history"] and row["execute_calls"] == 2
            assert not row["repeated_dead_end"]
