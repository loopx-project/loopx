"""An intentionally exempt job must be skipped; all required jobs must pass."""
from __future__ import annotations
import copy
from itertools import product
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
import yaml
from review_gate import CHECK_OUTPUT, JOB_OUTPUT, requires_core_tests, verify, verify_checks

# Independent acceptance: client-only work retains compiled frontend/browser
# qualification but does not claim backend conformance or coverage.
PROFILE_FLAGS = {
    "docs": dict(core_tests=False, backend_tests=False, frontend_tests=False, compat_tests=False, python_tests=False, stage2c_tests=False, presentation_tests=False),
    "presentation": dict(core_tests=True, backend_tests=False, frontend_tests=True, compat_tests=False, python_tests=False, stage2c_tests=False, presentation_tests=True),
    "backend": dict(core_tests=True, backend_tests=True, frontend_tests=False, compat_tests=False, python_tests=False, stage2c_tests=False, presentation_tests=False),
    "mixed": dict(core_tests=True, backend_tests=True, frontend_tests=True, compat_tests=False, python_tests=False, stage2c_tests=False, presentation_tests=True),
    "full": dict(core_tests=True, backend_tests=True, frontend_tests=True, compat_tests=True, python_tests=True, stage2c_tests=True, presentation_tests=False),
}
PROFILE_JOBS = {
    "docs": set(),
    "presentation": {"checks", "presentation", "dashboard-acceptance", "chat-bundle-browser"},
    "backend": {"checks", "kernel-static-checks", "kernel-contracts", "typescript-coverage"},
    "mixed": {"checks", "presentation", "kernel-static-checks", "kernel-contracts", "typescript-coverage", "dashboard-acceptance", "chat-bundle-browser"},
    "full": {"checks", "pytest", "node-minimum-compatibility", "stage2c-correctness-e2e",
             "windows-powershell", "kernel-static-checks", "kernel-contracts", "typescript-coverage",
             "dashboard-acceptance", "chat-bundle-browser"},
}


def needs(kind="full", *, presentation=False, jobs=JOB_OUTPUT):
    flags = {**PROFILE_FLAGS[kind], "presentation_tests": kind in {"presentation", "mixed"} or presentation}
    required = PROFILE_JOBS[kind] | ({"presentation"} if presentation else set())
    return {"changes": {"result": "success", "outputs": {"change_kind": kind,
        **{key: str(value).lower() for key, value in flags.items()}}},
        **{job: {"result": "success" if job in required else "skipped"} for job in jobs}}


class GateTests(unittest.TestCase):
    def test_real_aggregate_entrypoints_do_not_need_the_classification_yaml_parser(self):
        script = Path(__file__).with_name("review_gate.py")
        for command, jobs in (("verify", JOB_OUTPUT), ("verify-core", CHECK_OUTPUT)):
            with self.subTest(command=command):
                result = subprocess.run([sys.executable, "-S", str(script), command],
                    env={**os.environ, "PYTHONPATH": "", "NEEDS_JSON": json.dumps(needs(jobs=jobs))},
                    capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("qualification complete", result.stdout)

    def test_workflow_core_gate_exit_code_tracks_required_lanes(self):
        root = Path(__file__).resolve().parents[2]
        workflow = yaml.safe_load((root / ".github/workflows/python-tests.yml").read_text())
        step = next(step for step in workflow["jobs"]["checks"]["steps"]
                    if step.get("name") == "Require the planned backend and Dashboard qualification")
        interpreter, *arguments = shlex.split(step["run"])
        self.assertEqual(interpreter, "python")

        for state in ("success", "failure"):
            with self.subTest(state=state):
                packet = needs(jobs=CHECK_OUTPUT)
                packet["dashboard-acceptance"]["result"] = state
                result = subprocess.run(
                    [sys.executable, *arguments], cwd=root,
                    env={**os.environ, "NEEDS_JSON": json.dumps(packet)},
                    capture_output=True, text=True,
                )
                if state == "success":
                    self.assertEqual(result.returncode, 0, result.stderr)
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("dashboard-acceptance must be success", result.stderr)

    def test_core_gate_requires_every_planned_parallel_lane(self):
        jobs = ("kernel-static-checks", "kernel-contracts", "typescript-coverage",
                "dashboard-acceptance", "chat-bundle-browser")
        for kind in ("full", "mixed", "backend", "presentation"):
            packet = needs(kind, jobs=jobs)
            expected = tuple(packet[job]["result"] for job in jobs)
            for states in product(("success", "failure", "cancelled", "skipped"), repeat=len(jobs)):
                for job, state in zip(jobs, states):
                    packet[job]["result"] = state
                with self.subTest(kind=kind, states=states):
                    if states == expected:
                        verify_checks(packet)
                    else:
                        with self.assertRaises(ValueError):
                            verify_checks(packet)

    def test_closed_pr_cancels_same_lane_and_skips_qualification(self):
        workflow = yaml.load(
            (Path(__file__).resolve().parents[2] / ".github/workflows/python-tests.yml").read_text(),
            Loader=yaml.BaseLoader,
        )
        maintenance = yaml.load(
            (Path(__file__).resolve().parents[2] / ".github/workflows/ci-maintenance.yml").read_text(),
            Loader=yaml.BaseLoader,
        )
        self.assertIn("closed", workflow["on"]["pull_request"]["types"])
        self.assertNotIn("pull_request_target", workflow["on"])
        self.assertNotIn("pull_request_target", maintenance["on"])
        self.assertEqual(set(maintenance["on"]), {"pull_request"})
        self.assertEqual(set(maintenance["on"]["pull_request"]["types"]),
                         {"closed", "synchronize", "opened", "reopened", "edited"})
        self.assertNotEqual(workflow["name"], maintenance["name"])
        concurrency = workflow["concurrency"]
        jobs = workflow["jobs"]

        # These workflow clauses use only string comparisons and Boolean logic.
        # Exercise the configured clauses against GitHub's documented ref change.
        def expression(
            value,
            action,
            *,
            number=17,
            event="pull_request",
            head_repo="owner/repo",
            pr_active="true",
        ):
            ref = "refs/heads/main" if action == "closed" or event != "pull_request" else f"refs/pull/{number}/merge"
            github = SimpleNamespace(
                event_name=event,
                repository="owner/repo",
                ref=ref,
                event=SimpleNamespace(
                    action=action,
                    number=number,
                    pull_request=SimpleNamespace(
                        number=number,
                        head=SimpleNamespace(
                            repo=SimpleNamespace(full_name=head_repo) if head_repo is not None else None,
                        ),
                    ),
                ),
            )
            needs_ctx = SimpleNamespace(
                changes=SimpleNamespace(outputs=SimpleNamespace(pr_active=pr_active)),
            )
            return eval(value.strip().removeprefix("${{").removesuffix("}}").strip()
                        .replace("&&", "and").replace("||", "or").replace("!cancelled()", "not cancelled()"),
                        {"__builtins__": {}}, {"github": github, "needs": needs_ctx, "always": lambda: True,
                            "cancelled": lambda: False,
                            "format": lambda template, number: template.format(number)})

        def lane(action, **kwargs):
            return re.sub(r"\$\{\{(.*?)\}\}", lambda match: str(expression(match[0], action, **kwargs)),
                          concurrency["group"])

        self.assertEqual(lane("synchronize"), lane("closed"))
        self.assertNotEqual(lane("closed"), lane("closed", number=18))
        self.assertNotEqual(lane("closed"), lane("closed", event="push"))
        for action in ("opened", "synchronize", "reopened", "closed"):
            self.assertTrue(expression(concurrency["cancel-in-progress"], action))
            for name in ("changes", "merge-gate"):
                self.assertEqual(bool(expression(jobs[name]["if"], action)), action != "closed")
        self.assertFalse(bool(expression(jobs["merge-gate"]["if"], "synchronize",
                                         head_repo="contributor/repo", pr_active="false")))
        self.assertTrue(bool(expression(jobs["merge-gate"]["if"], "synchronize",
                                        head_repo="contributor/repo", pr_active="")))
        self.assertEqual(jobs["changes"]["permissions"], {"contents": "read", "pull-requests": "read"})
        self.assertEqual(jobs["changes"]["outputs"]["pr_active"], "${{ steps.pr_freshness.outputs.active }}")
        self.assertEqual(jobs["changes"]["steps"][0]["id"], "pr_freshness")
        for step in jobs["changes"]["steps"][1:]:
            self.assertEqual(step.get("if"), "steps.pr_freshness.outputs.active == 'true'")
        for event in ("push", "schedule", "workflow_dispatch", "merge_group"):
            self.assertFalse(expression(concurrency["cancel-in-progress"], "", event=event))
            for name in ("changes", "merge-gate"):
                self.assertTrue(expression(jobs[name]["if"], "", event=event))
        self.assertEqual(concurrency["queue"], "single")
        self.assertEqual([name for name, job in jobs.items() if not job.get("needs")],
                         ["changes"])
        for name in ("changes", "merge-gate"):
            self.assertFalse(expression(jobs[name]["if"], "closed", event="pull_request_target"))
        self.assertEqual(set(maintenance["jobs"]), {"inspect-pr-diff", "cancel-obsolete-pr"})
        inspection = maintenance["jobs"]["inspect-pr-diff"]
        self.assertEqual(inspection["permissions"], {"contents": "read", "pull-requests": "read"})
        for action in ("opened", "reopened", "edited", "synchronize", "closed"):
            for head_repo in ("owner/repo", "contributor/repo", None):
                self.assertEqual(bool(expression(inspection["if"], action, head_repo=head_repo)),
                                 action != "closed")
            self.assertFalse(bool(expression(inspection["if"], action, event="pull_request_target")))
        cleanup = maintenance["jobs"]["cancel-obsolete-pr"]
        self.assertTrue(bool(expression(cleanup["if"], "closed")))
        self.assertTrue(bool(expression(cleanup["if"], "synchronize")))
        self.assertFalse(bool(expression(cleanup["if"], "closed", head_repo="contributor/repo")))
        self.assertFalse(bool(expression(cleanup["if"], "synchronize", head_repo="contributor/repo")))
        self.assertFalse(bool(expression(cleanup["if"], "closed", head_repo=None)))
        self.assertFalse(bool(expression(cleanup["if"], "closed", event="pull_request_target")))
        self.assertFalse(bool(expression(cleanup["if"], "reopened")))
        self.assertNotEqual(lane("closed", event="pull_request_target"),
                            lane("closed", number=18, event="pull_request_target"))
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        self.assertEqual(maintenance["permissions"], {"contents": "read"})
        self.assertEqual(cleanup["permissions"],
                         {"actions": "write", "contents": "read", "pull-requests": "read"})
        self.assertEqual(len(cleanup["steps"]), 1)
        self.assertEqual(cleanup["steps"][0]["uses"], "actions/github-script@v8")
        for name, job in jobs.items():
            if "always()" in job.get("if", "") and name != "merge-gate":
                self.assertIn("needs.changes.outputs.", job["if"])
                self.assertIn("== 'true'", job["if"])

    def test_trusted_cleanup_retires_obsolete_heads_without_skipping_required_gates(self):
        workflow = yaml.load(
            (Path(__file__).resolve().parents[2] / ".github/workflows/ci-maintenance.yml").read_text(),
            Loader=yaml.BaseLoader,
        )
        script = workflow["jobs"]["cancel-obsolete-pr"]["steps"][0]["with"]["script"]
        # Execute the shipped transport script, independently supplying legal and
        # illegal lifecycle fixtures. No token or untrusted PR code is involved.
        harness = r"""
import assert from 'node:assert/strict';
const script = JSON.parse(process.argv[1]);
const execute = new (Object.getPrototypeOf(async function(){}).constructor)(
  'github', 'context', 'core', 'setTimeout', 'Date', script);
const pr = {state:'closed', closed_at:'2026-01-02T00:00:00Z',
  head:{repo:{id:7}, ref:'fix', label:'contributor:fix', sha:'head'}};
const old = {id:1, status:'queued', head_repository:{id:7}, head_branch:'fix',
  head_sha:'head', created_at:'2026-01-01T00:00:00Z', pull_requests:[]};
async function run({first=pr, current=first, open=[], runs=[old], ordinaryDone=false,
                    conflict=false, stuck=false, failure=false, action='closed',
                    eventHead=first.head.sha, eventBefore, eventAfter=eventHead,
                    eventSource=first.head, beforeForce=current,
                    beforeCancelOpen=open, beforeForceOpen=beforeCancelOpen,
                    refreshFailure=false}={}) {
  const cancelled=[], forced=[], queries=[]; let reads=0, clock=0;
  // Advancing the fake timer must also advance deadline-based readback.
  class Clock extends Date {static now() {return clock;}}
  let branchScope=open, openReads=0;
  const github = {rest:{pulls:{get:async()=>({data:reads++ ? (reads > 2 ? beforeForce : current) : first}), list:'pulls'},
    actions:{listWorkflowRuns:'runs',
      cancelWorkflowRun:async p=>{cancelled.push(p.run_id); if(conflict || failure)
        throw Object.assign(new Error('provider failure'), {status:conflict ? 409 : 403});
        branchScope=beforeForceOpen;},
      getWorkflowRun:async p=>({data:{status:(conflict || ordinaryDone ||
        (forced.includes(p.run_id) && !stuck)) ? 'completed' : 'queued'}})}},
    paginate:async (method,params)=>{queries.push([method,params]);
      if(method==='pulls') {
        if(openReads++ && refreshFailure) throw new Error('branch read unavailable');
        return branchScope;
      }
      branchScope=beforeCancelOpen; return runs;},
    request:async (route,p)=>{assert.equal(route,
      'POST /repos/{owner}/{repo}/actions/runs/{run_id}/force-cancel'); forced.push(p.run_id);}};
  await execute(github, {repo:{owner:'owner',repo:'repo'},payload:{number:17,action,
    before:eventBefore,after:eventAfter,pull_request:{head:{...eventSource,sha:eventHead}}}},
    {info:()=>{}}, (fn, delay)=>{clock+=delay; fn();}, Clock);
  return {cancelled,forced,queries};
}
const selected = await run({runs:[old,
  {...old,id:2,pull_requests:[{number:17}],head_sha:'previous'},
  {...old,id:3,status:'completed'}, {...old,id:4,head_repository:{id:8}},
  {...old,id:5,created_at:'2026-01-03T00:00:00Z'},
  {...old,id:6,pull_requests:[{number:18}]}, {...old,id:7,head_sha:'unknown'},
  {...old,id:8,head_branch:'another'}, {...old,id:9,created_at:'invalid'},
  {...old,id:10,head_sha:'previous',created_at:'2026-01-03T00:00:00Z',pull_requests:[{number:17}]}]});
// A delayed webhook can create qualification after the PR has closed. Only
// its exact closed head may cross the close-time cutoff, never an older head.
assert.deepEqual(selected.cancelled,[1,2,5]); assert.deepEqual(selected.forced,[1,2,5]);
assert.equal(selected.queries[1][1].workflow_id,'python-tests.yml');
assert.equal(selected.queries[1][1].event,'pull_request');
assert.equal(selected.queries[1][1].branch,'fix');
for (const fixture of [{first:{...pr,state:'open'}}, {current:{...pr,state:'open'}},
  {current:{...pr,closed_at:'2026-01-04T00:00:00Z'}},
  {current:{...pr,head:{...pr.head,sha:'new'}}}, {open:[{number:18}]}]) {
  assert.deepEqual((await run(fixture)).cancelled,[]);
}
const active = {...pr,state:'open',closed_at:null};
const associatedOld = {...old,head_sha:'previous',pull_requests:[{number:17}]};
const updated = await run({action:'synchronize',first:active,open:[{number:17}],
  runs:[associatedOld, {...associatedOld,id:2,head_sha:'head'},
    {...associatedOld,id:3,pull_requests:[]}, {...associatedOld,id:4,pull_requests:[{number:18}]},
    {...associatedOld,id:5,head_repository:{id:8}}, {...associatedOld,id:6,head_branch:'another'},
    {...associatedOld,id:7,head_sha:''}, {...associatedOld,id:8,status:'completed'}]});
assert.deepEqual(updated.cancelled,[1]); assert.deepEqual(updated.forced,[1]);
const unassociatedOld = {...associatedOld,pull_requests:[]};
const previous = await run({action:'synchronize',first:active,eventBefore:'previous',
  runs:[unassociatedOld,{...unassociatedOld,id:2,head_sha:'unrelated'},
    {...unassociatedOld,id:3,pull_requests:[{number:18}]}]});
assert.deepEqual(previous.cancelled,[1]); assert.deepEqual(previous.forced,[1]);
for (const fixture of [{eventBefore:undefined}, {eventAfter:'stale'},
  {eventSource:{...active.head,ref:'another'}}, {eventSource:{...active.head,repo:{id:8}}},
  {open:[{number:18}]}]) {
  assert.deepEqual((await run({action:'synchronize',first:active,eventBefore:'previous',
    runs:[unassociatedOld],...fixture})).cancelled,[]);
}
for (const fixture of [{eventHead:'stale'}, {current:pr},
  {current:{...active,head:{...active.head,sha:'new'}}}, {open:[{number:18}]},
  {current:{...active,head:{...active.head,repo:{id:8}}}},
  {current:{...active,head:{...active.head,ref:'another'}}}]) {
  assert.deepEqual((await run({action:'synchronize',first:active,runs:[associatedOld],...fixture})).cancelled,[]);
}
const changedDuringCancel = await run({action:'synchronize',first:active,runs:[associatedOld],
  beforeForce:{...active,head:{...active.head,sha:'previous'}}});
assert.deepEqual(changedDuringCancel.cancelled,[1]); assert.deepEqual(changedDuringCancel.forced,[]);
for (const fixture of [{beforeCancelOpen:[{number:18}]},
  {action:'synchronize',first:active,open:[{number:17}],runs:[associatedOld],
   beforeCancelOpen:[{number:17},{number:18}]}]) {
  assert.deepEqual((await run(fixture)).cancelled,[]);
}
for (const fixture of [{beforeForceOpen:[{number:18}]},
  {action:'synchronize',first:active,open:[{number:17}],runs:[associatedOld],
   beforeForceOpen:[{number:17},{number:18}]}]) {
  const changedBranch = await run(fixture);
  assert.deepEqual(changedBranch.cancelled,[1]);
  assert.deepEqual(changedBranch.forced,[]);
}
await assert.rejects(run({refreshFailure:true}),/branch read unavailable/);
// A fresh retry after the sibling closes can retire the original run.
assert.deepEqual((await run()).forced,[1]);
const movedOwner = await run({current:{...pr,head:{...pr.head,label:'moved:fix'}}});
assert.deepEqual(movedOwner.forced,[1]);
assert.ok(movedOwner.queries.filter(([method])=>method==='pulls').slice(1)
  .every(([,params])=>params.head==='moved:fix'));
assert.deepEqual((await run({action:'reopened',first:active})).cancelled,[]);
assert.deepEqual((await run({ordinaryDone:true})).forced,[]);
assert.deepEqual((await run({conflict:true})).forced,[]);
await assert.rejects(run({stuck:true}),/has not completed/);
await assert.rejects(run({failure:true}),/provider failure/);
await assert.rejects(run({first:{...pr,head:{...pr.head,repo:null}}}),/no verifiable source/);
"""
        subprocess.run(["node", "--input-type=module", "-e", harness, json.dumps(script)],
                       check=True, timeout=15)

    def test_summary_runs_the_real_renderer_without_changing_the_gate_verdict(self):
        root = Path(__file__).resolve().parents[2]
        workflow = yaml.load((root / ".github/workflows/python-tests.yml").read_text(), Loader=yaml.BaseLoader)
        gate = workflow["jobs"]["merge-gate"]
        verdict = next(step for step in gate["steps"] if step.get("id") == "verdict")
        report = gate["steps"][-1]
        self.assertEqual(gate["permissions"], {"contents": "read", "actions": "read"})
        self.assertNotIn("continue-on-error", gate)
        self.assertNotIn("continue-on-error", verdict)
        self.assertEqual(verdict["run"], "python scripts/ci/review_gate.py verify")
        self.assertEqual(report["if"], "always()")
        self.assertEqual(report["continue-on-error"], "true")
        self.assertEqual(report["timeout-minutes"], "1")
        self.assertEqual(report["env"]["GATE_RESULT"], "${{ steps.verdict.outcome }}")
        # Execute the workflow adapter and real TS renderer. Stub only the
        # GitHub transport, including unavailable evidence, never the verdict.
        harness = r"""
import assert from 'node:assert/strict';
const execute = new (Object.getPrototypeOf(async function(){}).constructor)(
  'github', 'context', 'core', JSON.parse(process.argv[1]));
for (const unavailable of [false, true]) {
  let markdown='', writes=0; const warnings=[];
  const github={rest:{actions:{listJobsForWorkflowRunAttempt:'attempt-jobs'}},
    paginate:async(method,params)=>{
      assert.equal(method,'attempt-jobs');
      const {request,...identity}=params;
      assert.ok(request.signal instanceof AbortSignal);
      assert.deepEqual(identity,{owner:'example',repo:'project',run_id:42,attempt_number:2,per_page:100});
      if(unavailable) throw new Error('provider detail must not leak');
      return [{id:10,run_id:42,run_attempt:2,name:'test-shard (1)',status:'completed',conclusion:'failure',
        steps:[{name:'Run tests',conclusion:'failure'}]}];
    }};
  const summary={addRaw:value=>{markdown+=value;return summary;},write:async()=>{writes++;}};
  await execute(github,{repo:{owner:'example',repo:'project'},runId:42,sha:'merge-sha',
    payload:{pull_request:{head:{sha:'source-sha'},base:{sha:'base-sha'}}}},
    {summary,warning:value=>warnings.push(value)});
  assert.equal(writes,1); assert.equal(warnings.length,unavailable?1:0);
  assert.match(markdown,/Gate step: failure/);
  assert.match(markdown,/Source head: source-sha/);
  assert.match(markdown,/Workflow checkout: merge-sha/);
  assert.match(markdown,/Event base: base-sha/);
  assert.match(markdown,unavailable?/Job evidence unavailable/:/Failing jobs[\s\S]*Run tests/);
  assert.doesNotMatch(markdown,/provider detail|safe to merge/);
}
"""
        subprocess.run(["node", "--input-type=module", "-e", harness, json.dumps(report["with"]["script"])],
                       cwd=root, check=True, env={**os.environ, "GITHUB_WORKSPACE": str(root),
                           "GITHUB_SERVER_URL": "https://github.com", "GITHUB_RUN_ATTEMPT": "2",
                           "GATE_RESULT": "failure", "NEEDS_JSON": json.dumps(needs())})

    def test_legal_profiles_and_policy_rehearsal(self):
        for kind in ("docs", "presentation", "backend", "mixed", "full"):
            verify(needs(kind))
            verify_checks(needs(kind, jobs=CHECK_OUTPUT))
        verify(needs("full", presentation=True))
        self.assertFalse(requires_core_tests(["README.md", "docs/guide.md"]))
        self.assertTrue(requires_core_tests(["loopx/prompt.md"]))
        self.assertTrue(requires_core_tests([]))

    def test_every_missing_failure_cancel_or_unexpected_skip_is_rejected(self):
        self.check_results(JOB_OUTPUT, verify)
        self.check_results(CHECK_OUTPUT, verify_checks)

    def check_results(self, jobs, verifier):
        for kind in ("docs", "presentation", "backend", "mixed", "full"):
            good = needs(kind, jobs=jobs)
            for job in jobs:
                for state in ("success", "skipped", "failure", "cancelled", "neutral", None):
                    if state == good[job]["result"]:
                        continue
                    value = copy.deepcopy(good)
                    value[job]["result"] = state
                    with self.subTest(kind=kind, job=job, state=state), self.assertRaises(ValueError):
                        verifier(value)
            for job in ("changes", *jobs):
                value = copy.deepcopy(good)
                del value[job]
                with self.assertRaises(ValueError):
                    verifier(value)

    def test_bad_and_contradictory_classification_cannot_skip_work(self):
        for kind in ("docs", "presentation", "backend", "mixed", "full"):
            for field in ("change_kind", "core_tests", "backend_tests", "frontend_tests", "compat_tests", "python_tests", "stage2c_tests", "presentation_tests"):
                for replacement in (None, "", True, "unknown"):
                    value = needs(kind)
                    value["changes"]["outputs"][field] = replacement
                    with self.assertRaises((ValueError, TypeError)):
                        verify(value)
        value = needs("full")
        value["changes"]["outputs"]["stage2c_tests"] = "false"
        with self.assertRaises(ValueError):
            verify(value)
        for state in ("failure", "skipped", "cancelled"):
            value = needs()
            value["changes"]["result"] = state
            with self.assertRaises(ValueError):
                verify(value)
        with self.assertRaises(ValueError):
            verify({**needs(), "extra": {"result": "success"}})

    def test_backend_flag_cannot_waive_a_full_pr_or_create_client_coverage(self):
        for kind in ("docs", "presentation", "backend", "mixed", "full"):
            for jobs, verifier in ((JOB_OUTPUT, verify), (CHECK_OUTPUT, verify_checks)):
                value = needs(kind, jobs=jobs)
                outputs = value["changes"]["outputs"]
                outputs["backend_tests"] = "false" if outputs["backend_tests"] == "true" else "true"
                with self.assertRaisesRegex(ValueError, "contradictory"):
                    verifier(value)


class PythonShardAdmissionTests(unittest.TestCase):
    """Check the shipped workflow's admission scope and executable gate."""

    @classmethod
    def setUpClass(cls):
        cls.workflow = yaml.load(
            (Path(__file__).resolve().parents[2] / ".github/workflows/python-tests.yml").read_text(),
            Loader=yaml.BaseLoader,
        )

    def script(self, job, step):
        return next(row["run"] for row in self.workflow["jobs"][job]["steps"]
                    if row.get("name") == step)

    def admitted(self, name, event, results, *, kind="full", cancelled=False, classification="success"):
        job = self.workflow["jobs"][name]
        dependencies = job.get("needs", [])
        if isinstance(dependencies, str):
            dependencies = [dependencies]
        values = {dep: SimpleNamespace(result=results.get(dep, "skipped")) for dep in dependencies}
        values["changes"] = SimpleNamespace(result=classification, outputs=SimpleNamespace(
            **{key: str(value).lower() for key, value in PROFILE_FLAGS[kind].items()}))
        source = job["if"].strip().removeprefix("${{").removesuffix("}}")
        # A status predicate is necessary to traverse a failed ancestor during
        # explicit diagnostics. Do not silently model GitHub's success() default
        # as always(): ordinary missing/failed direct prerequisites must block.
        successful = all(value.result == "success" for value in values.values())
        if not any(function in source for function in ("always()", "success()", "failure()", "cancelled()")) and not successful:
            return False
        source = re.sub(r"needs\.([\w-]+)", lambda match: f"needs[{match[1]!r}]", source)
        source = re.sub(r"!(?!=)", " not ", source).replace("&&", " and ").replace("||", " or ")
        context = {"github": SimpleNamespace(event_name=event), "needs": values,
                   "cancelled": lambda: cancelled, "always": lambda: True,
                   "success": lambda: successful, "failure": lambda: not successful}
        return bool(eval(" ".join(source.split()), {"__builtins__": {}}, context))  # noqa: S307

    def test_only_explicit_diagnostics_can_admit_a_failed_static_candidate(self):
        bundle = self.workflow["jobs"]["chat-bundle"]
        self.assertEqual(bundle["needs"], ["changes", "kernel-static-checks"])
        self.assertIn("!cancelled()", bundle["if"])
        for event in ("pull_request", "push", "merge_group", "schedule", "workflow_dispatch"):
            for kind, flags in PROFILE_FLAGS.items():
                for state in ("success", "failure", "cancelled", "skipped", ""):
                    for cancelled in (False, True):
                        static_ok = (not flags["backend_tests"] and state == "skipped") or (
                            flags["backend_tests"]
                            and (state == "success" or (state == "failure" and event in {"schedule", "workflow_dispatch"}))
                        )
                        expected = not cancelled and flags["core_tests"] and static_ok
                        with self.subTest(event=event, kind=kind, state=state, cancelled=cancelled):
                            self.assertEqual(self.admitted("chat-bundle", event,
                                {"kernel-static-checks": state}, kind=kind, cancelled=cancelled), expected)
                        for classification in ("failure", "cancelled", "skipped", ""):
                            self.assertFalse(self.admitted("chat-bundle", event,
                                {"kernel-static-checks": state}, kind=kind, classification=classification))
        # Diagnostics still fail qualification even when every later job passed.
        diagnosed = needs(jobs=CHECK_OUTPUT)
        diagnosed["kernel-static-checks"]["result"] = "failure"
        with self.assertRaisesRegex(ValueError, "kernel-static-checks must be success"):
            verify_checks(diagnosed)

    def test_every_heavy_lane_uses_the_admitted_bundle_and_retains_its_scope(self):
        lanes = {"kernel-contracts": "backend_tests", "typescript-core": "backend_tests",
            "chat-bundle-browser": "frontend_tests", "dashboard-browser": "frontend_tests",
            "test-shard": "python_tests", "stage2c-suite": "stage2c_tests",
            "windows-powershell": "python_tests", "presentation": "presentation_tests",
            "node-minimum-compatibility": "compat_tests", "node-forward-compatibility": "compat_tests"}
        for name, output in lanes.items():
            job = self.workflow["jobs"][name]
            self.assertEqual(job["needs"][:2], ["changes", "chat-bundle"])
            # A lane may also wait on data it has to split from (test-shard waits
            # for the pinned duration snapshot), but that prerequisite must stay
            # out of the admission predicate: the lane's `if` may not read it.
            for prerequisite in job["needs"][2:]:
                self.assertNotIn(f"needs.{prerequisite}", job["if"])
            # Keep diagnostic traversal after the failed static ancestor; a
            # default success() would silently discard that requested evidence.
            self.assertIn("!cancelled()", job["if"])
            for event in ("pull_request", "push", "merge_group", "schedule", "workflow_dispatch"):
                for kind, flags in PROFILE_FLAGS.items():
                    for state in ("success", "failure", "cancelled", "skipped", ""):
                        for cancelled in (False, True):
                            expected = flags[output] and state == "success" and not cancelled
                            if name == "node-forward-compatibility":
                                expected = expected and event in {"schedule", "workflow_dispatch"}
                            with self.subTest(job=name, event=event, kind=kind, state=state, cancelled=cancelled):
                                self.assertEqual(self.admitted(name, event, {"chat-bundle": state},
                                    kind=kind, cancelled=cancelled), expected)
        for name, prerequisite in (("typescript-coverage", "typescript-core"),
                                   ("dashboard-acceptance", "dashboard-browser")):
            self.assertIn("!cancelled()", self.workflow["jobs"][name]["if"])
            for state in ("success", "failure", "cancelled", "skipped", ""):
                self.assertEqual(self.admitted(name, "schedule", {prerequisite: state}), state == "success")

    def test_static_admission_precedes_builds_without_serializing_python_on_browser_checks(self):
        static = self.workflow["jobs"]["kernel-static-checks"]
        self.assertEqual(static["needs"], "changes")
        self.assertNotIn("download-artifact", json.dumps(static))
        invariants = self.script("kernel-static-checks", "Check repository invariants before long tests")
        for test in ("tests/test_stage2c_dependency_lock.py", "tests/architecture/test_top_level_module_budget.py"):
            self.assertIn(test, invariants)
        self.assertIn("python -m ruff check", self.script("kernel-static-checks", "Lint test suite"))
        self.assertEqual(CHECK_OUTPUT["kernel-static-checks"], "backend_tests")
        self.assertEqual(CHECK_OUTPUT["kernel-contracts"], "backend_tests")
        for step in ("Verify file authority on the core runtime", "Type-check kernel contracts", "Qualify agent-facing CLI output"):
            self.assertTrue(self.script("kernel-contracts", step))

        def ancestors(name):
            dependencies = self.workflow["jobs"][name].get("needs", [])
            if isinstance(dependencies, str):
                dependencies = [dependencies]
            return set(dependencies).union(*(ancestors(dep) for dep in dependencies))
        # The shard also waits on the pinned duration snapshot, which carries
        # no admission signal — it only pins the weights every shard splits from.
        self.assertEqual(
            ancestors("test-shard"),
            {"changes", "kernel-static-checks", "chat-bundle", "test-durations-snapshot"},
        )
        self.assertNotIn("test-shard", ancestors("checks"))
        self.assertEqual(self.workflow["jobs"]["pytest"]["needs"], ["changes", "checks", "test-shard"])

    def test_required_python_gate_rejects_cancelled_overflow_and_missing_shards(self):
        script = self.script("pytest", "Require every upstream check")
        for checks in ("success", "failure", "cancelled", "skipped", ""):
            for shards in ("success", "failure", "cancelled", "skipped", ""):
                result = subprocess.run(
                    ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
                    env={**os.environ, "CHECKS_RESULT": checks, "SHARDS_RESULT": shards},
                    capture_output=True,
                )
                with self.subTest(checks=checks, shards=shards):
                    self.assertEqual(result.returncode == 0,
                                     checks == shards == "success")
                    results = {"checks": checks, "test-shard": shards}
                    self.assertTrue(self.admitted("pytest", "pull_request", results))
                    self.assertFalse(self.admitted("pytest", "pull_request", results, cancelled=True))
        gate = self.workflow["jobs"]["pytest"]
        self.assertEqual(gate["needs"], ["changes", "checks", "test-shard"])

    def test_required_python_gate_reads_every_nonempty_coverage_partition(self):
        script = self.script("pytest", "Combine complete coverage and enforce the existing floor")
        # Execute the workflow's file guard, before the coverage tool itself.
        guard = script.split("python -m coverage combine", 1)[0]
        for absent in (None, 1, 2, 3, 4, 5, 6, 7, 8):
            for empty in (False, True):
                with tempfile.TemporaryDirectory() as directory:
                    for shard in range(1, 9):
                        path = Path(directory) / f"coverage-shards/python-coverage-{shard}/.coverage"
                        path.parent.mkdir(parents=True)
                        if shard != absent or empty:
                            path.write_bytes(b"" if shard == absent else b"partition")
                    result = subprocess.run(
                        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", guard],
                        cwd=directory, capture_output=True,
                    )
                    with self.subTest(absent=absent, empty=empty):
                        self.assertEqual(result.returncode == 0, absent is None)

    def test_long_shards_share_groups_across_current_heads_without_replacement(self):
        job = self.workflow["jobs"]["test-shard"]
        fields = job.get("concurrency", {})
        self.assertEqual(fields.get("queue"), "max")
        self.assertEqual(fields.get("cancel-in-progress"), "false")
        template = fields["group"]
        # A ref/run/PR component would silently restore per-run admission.
        self.assertEqual(re.findall(r"\$\{\{\s*(.*?)\s*\}\}", template), ["matrix.shard"])
        groups = {re.sub(r"\$\{\{.*?\}\}", str(shard), template).casefold()
                  for shard in range(1, 9)}
        self.assertEqual(len(groups), 8)
        self.assertEqual(job["strategy"]["matrix"]["shard"], ["1", "2", "3", "4", "5", "6", "7", "8"])
        self.assertEqual(job["strategy"]["fail-fast"], "false")
        # GateTests executes the current workflow's PR lifecycle expressions,
        # including closed events whose ref changes to main. Keep that semantic
        # qualification instead of requiring the superseded ref-only spelling.
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})
        self.assertNotIn("secrets.", json.dumps(job))


if __name__ == "__main__":
    unittest.main()
