"""CI ownership, background cadence and PR/publication concurrency contracts."""
from __future__ import annotations

import json
import re
import shlex
import subprocess
from argparse import ArgumentParser
from functools import cache
from itertools import dropwhile
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


@cache
def workflow(name: str) -> dict:
    return yaml.safe_load((ROOT / f".github/workflows/{name}.yml").read_text())


def event(
    name: str,
    *,
    pr: int = 101,
    tag: str = "",
    backend: bool = True,
    head_repo: str | None = "owner/fixture",
    pr_active: str = "true",
) -> dict:
    return {
        "github": SimpleNamespace(
            event_name=name,
            run_id=1,
            repository="owner/fixture",
            ref=f"refs/pull/{pr}/merge" if name == "pull_request" else "refs/heads/main",
            # Pull-request webhooks expose number at the payload root as well
            # as inside pull_request; the shared concurrency owner uses both.
            event=SimpleNamespace(
                action="opened",
                number=pr,
                pull_request=SimpleNamespace(
                    number=pr,
                    head=SimpleNamespace(
                        repo=SimpleNamespace(full_name=head_repo) if head_repo is not None else None,
                    ),
                ),
                release=SimpleNamespace(tag_name=tag),
            ),
        ),
        "inputs": SimpleNamespace(tag=tag),
        "cancelled": lambda: False,
        "needs": SimpleNamespace(chat_bundle=SimpleNamespace(result="success"), changes=SimpleNamespace(outputs=SimpleNamespace(
            pr_active=pr_active,
            **{
                key: str(backend).lower()
                for key in (
                    "backend_tests",
                    "core_tests",
                    "frontend_tests",
                    "compat_tests",
                    "python_tests",
                    "stage2c_tests",
                    "presentation_tests",
                )
            },
        ))),
    }


def expression(value: str | bool, context: dict) -> str | bool:
    """Evaluate the boolean/string subset used by these CI admission conditions."""
    if isinstance(value, bool):
        return value

    def evaluate(source: str):
        source = source.replace("needs.chat-bundle", "needs.chat_bundle")
        return eval(  # noqa: S307 - repository-owned expressions, no builtins.
            re.sub(r"!(?!=)", " not ", source.strip()).replace("&&", " and ").replace("||", " or "),
            {"__builtins__": {}, "format": lambda template, *args: template.format(*args)},
            context,
        )

    match = re.fullmatch(r"\$\{\{(.*?)\}\}", value)
    if match:
        return evaluate(match[1])
    if "${{" not in value:
        return evaluate(value)
    return re.sub(r"\$\{\{(.*?)\}\}", lambda item: str(evaluate(item[1])), value)


@pytest.mark.parametrize("name", ["dco", "kernel-parity", "release-artifacts", "desktop-release-artifacts", "desktop-updater"])
def test_pr_supersession_is_scoped_to_one_pr_and_never_cancels_publication(name: str) -> None:
    concurrency = workflow(name)["concurrency"]
    first, second = event("pull_request", pr=101), event("pull_request", pr=102)
    assert expression(concurrency["group"], first) != expression(concurrency["group"], second)
    assert expression(concurrency["group"], first) == expression(concurrency["group"], event("pull_request", pr=101))
    assert expression(concurrency["cancel-in-progress"], first) is True
    for name in ("release", "schedule", "workflow_dispatch", "merge_group"):
        context = event(name, tag="v1.2.4")
        assert expression(concurrency["cancel-in-progress"], context) is False
        assert expression(concurrency["group"], first) != expression(concurrency["group"], context)


def test_kernel_parity_supersedes_only_an_earlier_run_of_the_same_pr() -> None:
    group = workflow("kernel-parity")["concurrency"]["group"]
    for name in ("pull_request", "workflow_dispatch"):
        first, second = event(name), event(name)
        second["github"].run_id = 2
        assert (expression(group, first) == expression(group, second)) is (name == "pull_request")


def test_signed_desktop_prs_do_not_share_either_publication_channel() -> None:
    concurrency = workflow("desktop-updater")["concurrency"]
    groups = [expression(concurrency["group"], context) for context in (
        event("pull_request", pr=101), event("pull_request", pr=102),
        event("release", tag="v1.2.4"), event("schedule"),
    )]
    assert len(set(groups)) == 4
    assert expression(concurrency["group"], event("schedule")) == expression(concurrency["group"], event("workflow_dispatch"))


def test_main_finishes_active_qualification_and_keeps_only_the_latest_pending_successor() -> None:
    policy = workflow("python-tests")
    assert "schedule" in policy[True]
    concurrency = policy["concurrency"]
    contexts = [event(name) for name in ("push", "pull_request", "schedule", "workflow_dispatch", "merge_group")]
    for context in contexts:
        if context["github"].event_name != "pull_request":
            del context["github"].event.number
    assert len({expression(concurrency["group"], context) for context in contexts}) == 5
    assert [expression(concurrency["cancel-in-progress"], context) for context in contexts] == [False, True, False, False, False]
    assert concurrency["queue"] == "single"


@pytest.mark.parametrize("job_id", ["checks", "pytest", "stage2c-correctness-e2e", "merge-gate"])
@pytest.mark.parametrize("name", ["push", "pull_request", "pull_request_target", "schedule", "workflow_dispatch", "merge_group"])
@pytest.mark.parametrize("cancelled", [False, True])
@pytest.mark.parametrize("planned", [False, True])
def test_cancelled_prs_keep_only_the_final_gate_and_cancelled_pushes_stop(
    job_id: str, name: str, cancelled: bool, planned: bool,
) -> None:
    context = event(name, backend=planned)
    # An upstream failure alone still requires the planned aggregate.
    context.update(always=lambda: True, cancelled=lambda: cancelled)
    expected = planned if job_id != "merge-gate" else name != "pull_request_target"
    if cancelled and (name == "push" or (name == "pull_request" and job_id != "merge-gate")):
        expected = False
    assert expression(workflow("python-tests")["jobs"][job_id]["if"], context) is expected


@pytest.mark.parametrize("owner,name,prefix", [
    ("python-tests", "pull_request", "python-tests-pull_request"),
    ("ci-maintenance", "pull_request", "ci-maintenance"),
])
def test_python_pr_supersession_uses_the_payload_number(owner: str, name: str, prefix: str) -> None:
    concurrency = workflow(owner)["concurrency"]
    first, second = event(name, pr=101), event(name, pr=102)
    # Closed PR events use the base ref, so the payload number must keep
    # distinct PRs apart even when their refs match.
    first["github"].ref = second["github"].ref = "refs/heads/main"
    assert expression(concurrency["group"], first) == f"{prefix}-pr-101"
    assert expression(concurrency["group"], second) == f"{prefix}-pr-102"
    assert expression(concurrency["cancel-in-progress"], first) is True


def test_cleanup_concurrency_cannot_replace_current_qualification() -> None:
    qualification = expression(workflow("python-tests")["concurrency"]["group"], event("pull_request"))
    cleanup = expression(workflow("ci-maintenance")["concurrency"]["group"], event("pull_request"))
    assert qualification != cleanup


@pytest.mark.parametrize("head_repo", ["owner/fixture", "fork-contributor/fixture", None])
@pytest.mark.parametrize("action", ["opened", "reopened", "edited", "synchronize", "closed"])
def test_diff_inspection_and_cleanup_support_external_fork_prs_safely(
    action: str, head_repo: str | None,
) -> None:
    policy = workflow("ci-maintenance")
    inspect_job = policy["jobs"]["inspect-pr-diff"]
    cleanup_job = policy["jobs"]["cancel-obsolete-pr"]
    context = event("pull_request", head_repo=head_repo)
    context["github"].event.action = action
    assert "pull_request_target" not in policy[True]
    assert action in policy[True]["pull_request"]["types"]
    assert bool(expression(inspect_job["if"], context)) is (action != "closed")
    assert bool(expression(cleanup_job["if"], context)) is (
        action in {"closed", "synchronize"} and head_repo == "owner/fixture"
    )
    assert policy["permissions"] == {"contents": "read"}
    assert inspect_job["permissions"] == {"contents": "read", "pull-requests": "read"}
    assert inspect_job["timeout-minutes"] <= 2
    assert all(step["uses"].startswith("actions/github-script@") for step in inspect_job["steps"])


def _run_pr_freshness(
    *,
    event_name: str = "pull_request",
    pr_state: str = "open",
    pr_head_sha: str = "a" * 40,
    expected_head_sha: str = "a" * 40,
    pr_base_ref: str = "main",
    pr_base_sha: str = "c" * 40,
    pr_head_ref: str = "fork-branch",
    expected_head_ref: str = "fork-branch",
    pr_head_repo_id: int | None = 202,
    expected_head_repo_id: int | None = 202,
    api_error: bool = False,
) -> dict:
    changes = workflow("python-tests")["jobs"]["changes"]
    freshness = next(step for step in changes["steps"] if step.get("id") == "pr_freshness")
    script = freshness["with"]["script"]
    harness = r'''
let input = ''; for await (const chunk of process.stdin) input += chunk;
const cfg = JSON.parse(input);
const outputs = {}, notes = [];
let getCalls = 0;
const context = {
  eventName: cfg.event_name,
  repo: {owner: 'owner', repo: 'fixture'},
  payload: cfg.event_name === 'pull_request' ? {
    number: 101,
    pull_request: {
      base: {ref: 'main', sha: 'c'.repeat(40)},
      head: {
        sha: cfg.expected_head_sha,
        ref: cfg.expected_head_ref,
        repo: cfg.expected_head_repo_id === null ? null : {id: cfg.expected_head_repo_id},
      },
    },
  } : {},
};
const github = {
  rest: {
    pulls: {
      get: async () => {
        getCalls++;
        if (cfg.api_error) throw new Error('github api unavailable');
        return {
          data: {
            state: cfg.pr_state,
            base: {ref: cfg.pr_base_ref, sha: cfg.pr_base_sha},
            head: {
              sha: cfg.pr_head_sha,
              ref: cfg.pr_head_ref,
              repo: cfg.pr_head_repo_id === null ? null : {id: cfg.pr_head_repo_id},
            },
          },
        };
      },
    },
  },
};
let error = null;
try {
  await new (Object.getPrototypeOf(async function(){}).constructor)('github', 'context', 'core', cfg.script)(
    github,
    context,
    {setOutput: (k, v) => { outputs[k] = v; }, info: m => notes.push(m)},
  );
} catch (e) {
  error = e.message;
}
process.stdout.write(JSON.stringify({outputs, notes, getCalls, error}));
'''
    result = subprocess.run(
        ["node", "--input-type=module", "-e", harness],
        input=json.dumps({
            "script": script,
            "event_name": event_name,
            "pr_state": pr_state,
            "pr_head_sha": pr_head_sha,
            "pr_base_ref": pr_base_ref, "pr_base_sha": pr_base_sha,
            "expected_head_sha": expected_head_sha,
            "pr_head_ref": pr_head_ref,
            "expected_head_ref": expected_head_ref,
            "pr_head_repo_id": pr_head_repo_id,
            "expected_head_repo_id": expected_head_repo_id,
            "api_error": api_error,
        }),
        text=True, capture_output=True, check=True, timeout=10,
    )
    return json.loads(result.stdout)


def test_fork_late_synchronize_after_close_skips_qualification_and_merge_gate() -> None:
    pt = workflow("python-tests")
    maint = workflow("ci-maintenance")
    changes = pt["jobs"]["changes"]
    assert changes["permissions"] == {"contents": "read", "pull-requests": "read"}
    assert changes["steps"][0]["id"] == "pr_freshness"
    assert changes["steps"][0]["uses"].startswith("actions/github-script@")
    for later_step in changes["steps"][1:]:
        assert later_step.get("if") == "steps.pr_freshness.outputs.active == 'true'"

    # 1. Fork close event enters concurrency first: skips both changes/merge-gate
    #    and ci-maintenance's write-privileged cancel-obsolete-pr job.
    close_ctx = event("pull_request", head_repo="fork-contributor/fixture")
    close_ctx["github"].event.action = "closed"
    close_ctx["always"] = lambda: True
    assert bool(expression(maint["jobs"]["cancel-obsolete-pr"]["if"], close_ctx)) is False
    assert bool(expression(changes["if"], close_ctx)) is False
    assert bool(expression(pt["jobs"]["merge-gate"]["if"], close_ctx)) is False

    # 2. Delayed older synchronize for the closed fork PR enters the same concurrency
    #    lane afterward: changes job starts, runs read-only pr_freshness, sees closed,
    #    sets active=false, skips checkout/classify, and skips expensive jobs + merge-gate.
    late_sync_ctx = event("pull_request", head_repo="fork-contributor/fixture", backend=False, pr_active="false")
    late_sync_ctx["github"].event.action = "synchronize"
    late_sync_ctx["always"] = lambda: True
    assert expression(pt["concurrency"]["group"], close_ctx) == expression(pt["concurrency"]["group"], late_sync_ctx)
    assert bool(expression(changes["if"], late_sync_ctx)) is True
    closed_result = _run_pr_freshness(pr_state="closed", pr_head_repo_id=None)
    assert closed_result["error"] is None
    assert closed_result["outputs"] == {"active": "false"}
    assert closed_result["getCalls"] == 1
    assert bool(expression(pt["jobs"]["kernel-static-checks"]["if"], late_sync_ctx)) is False
    assert bool(expression(pt["jobs"]["merge-gate"]["if"], late_sync_ctx)) is False

    # 3. Superseded head on an open fork PR also sets active=false and skips downstream.
    stale_result = _run_pr_freshness(pr_state="open", pr_head_sha="b" * 40, expected_head_sha="a" * 40)
    assert stale_result["error"] is None
    assert stale_result["outputs"] == {"active": "false"}

    # 4. Active open fork PR at exact head sets active=true and admits qualification + merge-gate.
    active_result = _run_pr_freshness(pr_state="open", pr_head_sha="a" * 40, expected_head_sha="a" * 40)
    assert active_result["error"] is None
    assert active_result["outputs"] == {"active": "true"}
    active_ctx = event("pull_request", head_repo="fork-contributor/fixture", backend=True, pr_active="true")
    active_ctx["github"].event.action = "synchronize"
    active_ctx["always"] = lambda: True
    assert bool(expression(pt["jobs"]["kernel-static-checks"]["if"], active_ctx)) is True
    assert bool(expression(pt["jobs"]["merge-gate"]["if"], active_ctx)) is True

    # 5. Non-PR events bypass API lookup and remain active.
    push_result = _run_pr_freshness(event_name="push")
    assert push_result["error"] is None
    assert push_result["outputs"] == {"active": "true"}
    assert push_result["getCalls"] == 0

    # 6. API error fails closed: pr_active stays empty (!= 'false') so merge-gate still runs and fails.
    error_result = _run_pr_freshness(api_error=True)
    assert error_result["error"] == "github api unavailable"
    assert error_result["outputs"] == {}
    failed_ctx = event("pull_request", head_repo="fork-contributor/fixture", backend=False, pr_active="")
    failed_ctx["github"].event.action = "synchronize"
    failed_ctx["always"] = lambda: True
    assert bool(expression(pt["jobs"]["merge-gate"]["if"], failed_ctx)) is True


def _run_diff_inspection(mode: str, branch: str = "main") -> dict:
    script = workflow("ci-maintenance")["jobs"]["inspect-pr-diff"]["steps"][0]["with"]["script"]
    harness = r'''
let input = ''; for await (const chunk of process.stdin) input += chunk;
const {script, mode, branch} = JSON.parse(input);
const oldBase = 'a'.repeat(40), head = 'b'.repeat(40), target = 'c'.repeat(40), newer = 'd'.repeat(40);
const pr = {state:'open', head:{sha:head,ref:'work',repo:{id:2}},
  base:{sha:oldBase,ref:branch,repo:{id:1}}, changed_files:9,additions:30,deletions:12};
const expected = structuredClone(pr);
if (mode === 'closed') pr.state = 'closed';
if (mode === 'fresh') pr.base.sha = target;
if (mode === 'old_event_head') expected.head.sha = newer;
if (mode === 'old_event_source') expected.head.repo.id = 3;
if (mode === 'old_event_base') expected.base.ref = 'other';
if (mode === 'missing_source') pr.head.repo = null;
if (mode === 'same_repo') {pr.head.repo.id = 1; expected.head.repo.id = 1;}
let reads = 0, branchReads = 0;
const updates = [], notes = [];
const context = {repo:{owner:'owner',repo:'fixture'}, payload:{number:17,pull_request:expected}};
const github = {rest:{pulls:{get:async()=>{
  reads++;
  if (reads === 2) {
    if (mode === 'head_before_write') pr.head.sha = newer;
    if (mode === 'source_before_write') pr.head.repo.id = 3;
    if (mode === 'base_before_write') pr.base.ref = 'other';
    if (mode === 'refreshed_before_write') pr.base.sha = target;
  }
  const snapshot = structuredClone(pr);
  if (reads === 2 && mode === 'retarget_after_read') pr.base.ref = 'release/stable';
  return {data:snapshot};
}, update:async params=>{
  updates.push(params);
  pr.base.ref = params.base;
  if (mode === 'failed_api') throw new Error('provider rejected update');
  if (mode !== 'not_applied') pr.base.sha = mode === 'target_moves' ? newer : target;
  if (mode === 'head_during_write') pr.head.sha = newer;
  if (mode === 'base_during_write') pr.base.ref = 'other';
  pr.changed_files = 2; pr.additions = 3; pr.deletions = 1;
}}, repos:{getBranch:async params=>{
  if (params.branch !== branch) throw new Error('unverified target');
  branchReads++;
  return {data:{commit:{sha:mode === 'target_moves' && branchReads > 1 ? newer : target}}};
}}}};
let error = null;
try {await new (Object.getPrototypeOf(async function(){}).constructor)('github','context','core',script)
  (github,context,{info:message=>notes.push(message)});} catch(e) {error=e.message;}
process.stdout.write(JSON.stringify({updates,notes,error,pr}));
'''
    result = subprocess.run(
        ["node", "--input-type=module", "-e", harness],
        input=json.dumps({"script": script, "mode": mode, "branch": branch}),
        text=True, capture_output=True, check=True, timeout=10,
    )
    return json.loads(result.stdout)


@pytest.mark.parametrize("branch", ["main", "release/stable"])
@pytest.mark.parametrize("mode", ["stale", "same_repo", "target_moves"])
def test_diff_inspection_reports_evidence_without_mutation(mode: str, branch: str) -> None:
    observed = _run_diff_inspection(mode, branch)
    assert observed["error"] is None
    assert observed["updates"] == []
    assert observed["pr"]["base"]["ref"] == branch
    assert any("Comparison inspection" in note and "read-only" in note for note in observed["notes"])


@pytest.mark.parametrize("mode", [
    "fresh", "closed", "old_event_head", "old_event_source", "old_event_base", "missing_source",
    "head_before_write", "source_before_write", "base_before_write", "refreshed_before_write",
])
def test_diff_inspection_does_not_publish_stale_evidence(mode: str) -> None:
    observed = _run_diff_inspection(mode)
    assert observed["updates"] == []
    assert observed["error"] is None
    assert not any("Comparison inspection" in note for note in observed["notes"])


def test_diff_inspection_cannot_overwrite_a_last_moment_retarget() -> None:
    observed = _run_diff_inspection("retarget_after_read")
    assert observed["pr"]["base"]["ref"] == "release/stable"
    assert observed["updates"] == []


@pytest.mark.parametrize("mode", ["delayed", "never", "changed"])
def test_obsolete_run_cancellation_waits_for_verified_completion(mode: str) -> None:
    script = workflow("ci-maintenance")["jobs"]["cancel-obsolete-pr"]["steps"][0]["with"]["script"]
    harness = r'''
let input = ''; for await (const chunk of process.stdin) input += chunk;
const {script, mode} = JSON.parse(input);
let clock = 0; const calls = [], notes = [];
Date.now = () => clock;
globalThis.setTimeout = callback => {clock += 1000; callback();};
const pr = {state:'open', head:{sha:'current', ref:'fixture', label:'owner:fixture', repo:{id:1}}};
const context = {repo:{owner:'owner', repo:'fixture'}, payload:{number:1, action:'synchronize',
  before:'old', after:'current', pull_request:pr}};
const github = {rest:{pulls:{get:async()=>({data:mode==='changed' && clock>=5000
  ? {...pr,head:{...pr.head,sha:'newer'}} : pr}),list:'pulls'},actions:{listWorkflowRuns:'runs',
  cancelWorkflowRun:async params=>calls.push(['cancel',params.run_id]),
  getWorkflowRun:async()=>({data:{status:mode==='delayed' && clock>=35000?'completed':'in_progress'}})}},
  paginate:async endpoint=>endpoint==='pulls' ? [] : [{id:7,status:'in_progress',head_repository:{id:1},
    head_branch:'fixture',head_sha:'old',created_at:'2026-01-01T00:00:00Z',pull_requests:[{number:1}]}],
  request:async(_route,params)=>calls.push(['force',params.run_id])};
let error = null;
try {await new (Object.getPrototypeOf(async function(){}).constructor)('github','context','core',script)
  (github,context,{info:message=>notes.push(message)});} catch(e) {error=e.message;}
process.stdout.write(JSON.stringify({clock,calls,notes,error}));
'''
    result = subprocess.run(
        ["node", "--input-type=module", "-e", harness],
        input=json.dumps({"script": script, "mode": mode}), text=True,
        capture_output=True, check=True, timeout=10,
    )
    observed = json.loads(result.stdout)
    assert observed["calls"] == [["cancel", 7], ["force", 7]]
    if mode == "delayed":
        assert observed["error"] is None
        assert 35000 <= observed["clock"] <= 61000
        assert any("Retired obsolete" in note for note in observed["notes"])
    elif mode == "never":
        assert "has not completed" in observed["error"]
        assert observed["clock"] <= 62000
    else:
        assert observed["error"] is None
        assert observed["clock"] <= 6000
        assert not any("Retired obsolete" in note for note in observed["notes"])


@pytest.mark.parametrize("name,catalog,shared", [
    ("dashboard-browser", "personal-workspace-browser-smoke.mjs", (
        "test:dashboard:coverage", "check-css-custom-properties.test.mjs",
        "check-css-custom-properties.mjs", "goal-workspace-m2.test.mjs", "server-startup.test.mjs",
    )),
    ("chat-bundle-browser", "smoke:personal-workspace-packaged:browser", (
        "smoke:personal-workspace-packaged:checks", "smoke:chat-turn-acceptance-retry",
        "smoke:personal-workspace-packaged:team", "smoke:personal-workspace-packaged:craft",
        "smoke:task-inspector-route:browser", "zcode-persistent-browser-smoke.mjs",
    )),
])
def test_browser_catalog_runs_on_every_shard_and_shared_checks_run_once(name, catalog, shared) -> None:
    job = workflow("python-tests")["jobs"][name]
    shards = job["strategy"]["matrix"]["shard"]
    assert shards == [1, 2, 3]
    assert job["strategy"]["fail-fast"] is False
    assert "continue-on-error" not in job
    runs = {command: [] for command in (*shared, "shard.test.mjs", catalog, "pip")}
    for step in job["steps"]:
        script = re.sub(r"\\\n\s*", " ", step.get("run", ""))
        for line in script.splitlines():
            argv = shlex.split(line, comments=True)
            if not argv or argv[0] not in ("node", "npm", "python"):
                continue
            for arg in argv:
                key = Path(arg).name
                if key not in runs:
                    continue
                assert "continue-on-error" not in step
                if key == catalog:
                    assert "if" not in step
                    assert step["env"]["LOOPX_PERSONAL_WORKSPACE_SHARD"] == "${{ matrix.shard }}/3"
                runs[key].extend(shard for shard in shards
                    if expression(step.get("if", True), {"matrix": SimpleNamespace(shard=shard)}))
    assert runs[catalog] == runs["pip"] == shards
    for command in (*shared, "shard.test.mjs"):
        assert len(runs[command]) == 1, command
    if name == "dashboard-browser":
        # The merger reads the unit LCOV file from this shard.
        assert runs["test:dashboard:coverage"] == [1]


def test_required_merge_gate_workflow_is_not_suppressed_by_path_filters() -> None:
    # A required workflow omitted by a path filter can leave a PR pending. The
    # stable gate always starts; job-level exemptions handle unrelated changes.
    triggers = workflow("python-tests")[True]
    assert "pull_request" in triggers
    assert "paths" not in triggers["pull_request"]
    assert "paths-ignore" not in triggers["pull_request"]


def test_only_the_bundle_paired_with_full_dashboard_acceptance_can_deduplicate() -> None:
    jobs = workflow("python-tests")["jobs"]
    bundle, dashboard = jobs["chat-bundle-browser"], jobs["dashboard-browser"]
    flag = "LOOPX_PERSONAL_WORKSPACE_PAIRED_BUNDLE"
    assert bundle["env"][flag] == "1"
    assert flag not in dashboard.get("env", {})
    assert bundle["if"] == dashboard["if"]
    assert bundle["needs"] == dashboard["needs"] == ["changes", "chat-bundle"]
    for job in (bundle, dashboard):
        downloads = [step["with"] for step in job["steps"]
                     if step.get("uses", "").startswith("actions/download-artifact@")]
        assert any(item.get("name") == "chat-bundle-${{ github.sha }}" and
                   item.get("path") == "loopx/web/chat/" for item in downloads)
    assert "dashboard-browser" in jobs["dashboard-acceptance"]["needs"]
    assert {"dashboard-acceptance", "chat-bundle-browser"} <= set(jobs["checks"]["needs"])
    assert flag not in json.dumps(workflow("release-artifacts"))


@pytest.mark.parametrize("name,paths,expected", [
    ("release-artifacts", ["loopx/cli.py"], False),
    ("release-artifacts", ["README.md"], False),
    ("release-artifacts", ["docs/development/testing-and-quality.md"], False),
    ("release-artifacts", ["apps/presentation/dashboard/src/App.tsx"], False),
    ("release-artifacts", ["scripts/release_artifacts.py"], True),
    ("release-artifacts", ["pyproject.toml"], True),
    ("package-smoke", ["loopx/cli.py"], False),
    ("package-smoke", ["README.md"], False),
    ("package-smoke", ["packages/loopx-core/prepare.py"], True),
    ("package-smoke", ["apps/presentation/dashboard/src/App.tsx"], True),
    ("package-smoke", ["deprecated/dashboard/src/App.tsx"], True),
    ("package-smoke", ["scripts/chat_bundle.py"], True),
    ("package-smoke", ["tests/test_core_benchmark_distribution.py"], True),
    ("package-smoke", ["loopx/extensions/runtime.py"], True),
    ("package-smoke", ["pyproject.toml"], True),
    ("desktop-release-artifacts", ["loopx/cli.py"], False),
    ("desktop-release-artifacts", ["apps/desktop/loopx-control-plane/src-tauri/src/main.rs"], True),
    ("desktop-release-artifacts", ["apps/presentation/dashboard/src/App.tsx"], True),
    ("desktop-release-artifacts", ["deprecated/dashboard/src/App.tsx"], True),
    ("desktop-updater", ["apps/presentation/dashboard/src/App.tsx"], False),
    ("desktop-updater", ["apps/desktop/loopx-control-plane/src-tauri/src/main.rs"], True),
    ("frontstage-pages", ["docs/guide.md"], True),
    ("frontstage-pages", ["deprecated/dashboard/src/App.tsx"], True),
    ("frontstage-pages", ["loopx/cli.py"], False),
])
def test_specialized_workflows_trigger_for_related_pr_paths(name: str, paths: list[str], expected: bool) -> None:
    patterns = workflow(name)[True]["pull_request"]["paths"]
    # Current filters use only literal paths and */**. In GitHub syntax a
    # single star cannot cross a directory; a double star can.
    assert all(not any(char in pattern for char in "!?+[") for pattern in patterns)
    regexes = [re.escape(pattern).replace(r"\*\*", ".*").replace(r"\*", "[^/]*") for pattern in patterns]
    assert any(re.fullmatch(regex, path) for regex in regexes for path in paths) is expected


@pytest.mark.parametrize("name", ["push", "pull_request", "merge_group", "schedule", "workflow_dispatch"])
@pytest.mark.parametrize("backend", [True, False])
def test_future_node_probe_is_background_only(name: str, backend: bool) -> None:
    probe = workflow("python-tests")["jobs"]["node-forward-compatibility"]
    assert probe["continue-on-error"] is True
    assert expression(probe["if"], event(name, backend=backend)) == (backend and name in {"schedule", "workflow_dispatch"})


def test_daily_smokes_keep_every_shard_and_verify_one_shared_source_artifact() -> None:
    policy = workflow("full-public-smokes")
    assert set(policy[True]) == {"schedule", "workflow_dispatch"}
    jobs = policy["jobs"]
    producer, consumers = jobs["chat-bundle"], jobs["full-public-smokes"]
    assert consumers["needs"] == "chat-bundle"
    assert consumers["strategy"]["max-parallel"] == 2
    assert consumers["strategy"]["fail-fast"] is False
    assert [row["shard"] for row in consumers["strategy"]["matrix"]["include"]] == list(range(5))
    build = [step for step in producer["steps"] if "chat_bundle.py build" in step.get("run", "")]
    assert len(build) == 1
    assert not any("chat_bundle.py build" in step.get("run", "") for step in consumers["steps"])
    upload = next(step for step in producer["steps"] if step.get("uses", "").startswith("actions/upload-artifact@"))
    download = next(step for step in consumers["steps"] if step.get("uses", "").startswith("actions/download-artifact@"))
    assert upload["with"]["name"] == download["with"]["name"] == "full-public-chat-${{ github.sha }}"
    assert upload["with"]["if-no-files-found"] == "error"
    assert upload["with"]["path"] == download["with"]["path"] == "loopx/web/chat/"
    verify = next(step for step in consumers["steps"] if step.get("run") == "python scripts/chat_bundle.py verify --source")
    run = next(step for step in consumers["steps"] if step.get("name") == "Run full-public shard")
    # Demo-readiness skips when the Dashboard compiler is absent. Shared build
    # output must not remove the consumer's local npm runtime preparation.
    dependencies = next(
        step
        for step in consumers["steps"]
        if step.get("run") == 'npm --prefix "${{ steps.legacy-dashboard.outputs.dir }}" ci --ignore-scripts'
    )
    node = next(step for step in consumers["steps"] if step.get("uses", "").startswith("actions/setup-node@"))
    assert consumers["steps"].index(node) < consumers["steps"].index(dependencies) < consumers["steps"].index(run)
    assert "continue-on-error" not in dependencies
    assert consumers["steps"].index(download) < consumers["steps"].index(verify) < consumers["steps"].index(run)
    assert "continue-on-error" not in verify
    assert jobs["smoke-fleet-health"]["needs"] == "full-public-smokes"


def test_nightly_schedules_exist_and_release_publication_never_fires_on_schedule() -> None:
    for name in ("python-tests", "release-artifacts", "package-smoke"):
        triggers = workflow(name)[True]
        assert "schedule" in triggers and triggers["schedule"], name

    release = workflow("release-artifacts")
    for job_name in ("upload-release", "publish-pypi"):
        cond = release["jobs"][job_name]["if"]
        assert "github.event_name == 'release'" in cond
        assert "github.event_name == 'workflow_dispatch'" in cond
        assert "github.event_name != 'pull_request'" not in cond
    build_attest = next(
        step for step in release["jobs"]["build"]["steps"]
        if step.get("name") == "Attest release packages and checksum manifest"
    )
    assert "github.event_name == 'release'" in build_attest["if"]
    assert "github.event_name == 'workflow_dispatch'" in build_attest["if"]

    package_smoke = workflow("package-smoke")
    assert package_smoke["concurrency"]["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"


def package_preparation_outputs(steps: list[dict]) -> list[str]:
    parser = ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--distribution", default="loopx-core")
    parser.add_argument("--output", required=True)
    uv_options = ArgumentParser(add_help=False, allow_abbrev=False)
    uv_options.add_argument("--extra")
    uv_options.add_argument("--no-sync", action="store_true")
    assignment = re.compile(r"[a-zA-Z_]\w*=")
    prepare_script = (ROOT / "packages/loopx-core/prepare.py").resolve()
    outputs: list[str] = []
    distributions: set[str] = set()
    for step in steps:
        normalized = re.sub(r"\\\n\s*", " ", str(step.get("run", "")))
        for line in normalized.splitlines():
            if "prepare.py" not in line:
                continue
            command = shlex.split(line, comments=True)
            script_index = next(
                (
                    index for index, argument in enumerate(command)
                    if (ROOT / argument).resolve() == prepare_script
                ),
                None,
            )
            if script_index is None:
                continue
            # Recognize the script before validating its launcher so an
            # unfamiliar wrapper cannot silently remove it from the count.
            launcher = list(dropwhile(assignment.match, command[:script_index]))
            if launcher[:1] == ["env"]:
                launcher = list(dropwhile(assignment.match, launcher[1:]))
            python_index = next(
                (index for index, argument in enumerate(launcher) if argument in {"python", "python3"}),
                None,
            )
            unsupported = "unsupported package preparation launcher"
            assert python_index is not None, unsupported
            runner = launcher[:python_index]
            if runner[:2] == ["uv", "run"]:
                _, extras = uv_options.parse_known_args(runner[2:])
                assert not extras, unsupported
            else:
                assert not runner, unsupported
            interpreter_options = launcher[python_index + 1:]
            assert all(option == "-u" for option in interpreter_options), (
                f"unsupported Python options before package preparation: {interpreter_options}"
            )
            args = parser.parse_args(command[script_index + 1:])
            assert args.distribution not in distributions, f"duplicate preparation: {args.distribution}"
            distributions.add(args.distribution)
            outputs.append(args.output)
    assert len(outputs) == len(set(outputs)), outputs
    return outputs


def package_smoke_companion_steps() -> list[dict]:
    jobs = workflow("package-smoke")["jobs"]
    core = jobs["core"]
    dependencies = core.get("needs", [])
    if isinstance(dependencies, str):
        dependencies = [dependencies]
    # The combined gate can delegate companion installation to a required job.
    if "core-companions" in dependencies:
        return jobs["core-companions"]["steps"]
    return core["steps"]


@pytest.mark.parametrize(
    "invocation",
    [
        "python packages/loopx-core/prepare.py",
        "uv run python packages/loopx-core/prepare.py",
        "uv run --extra=test python packages/loopx-core/prepare.py",
        "LOOPX_USAGE_PING=0 uv run --extra test python packages/loopx-core/prepare.py",
        "uv run --extra test python ./packages/loopx-core/prepare.py",
        "uv run --extra test python3 -u packages/loopx-core/prepare.py",
    ],
)
def test_package_smoke_rejects_equivalent_duplicate_preparations(invocation: str) -> None:
    duplicate = f'{invocation} --distribution loopx-workspace --output "$RUNNER_TEMP/workspace-source"'
    with pytest.raises(AssertionError, match="duplicate preparation: loopx-workspace"):
        package_preparation_outputs([*package_smoke_companion_steps(), {"run": duplicate}])


@pytest.mark.parametrize(
    "invocation",
    [
        "python3",
        "python3 -u",
        "env LOOPX_USAGE_PING=0 python3 -u",
        "uv run --no-sync --extra test python",
    ],
)
def test_package_smoke_counts_equivalent_workspace_preparation(invocation: str) -> None:
    steps = package_smoke_companion_steps()
    script = "packages/loopx-core/prepare.py --distribution loopx-workspace"
    command = f"uv run --extra test python {script}"
    [workspace_step] = [step for step in steps if command in step.get("run", "")]
    replacement = {
        **workspace_step,
        "run": workspace_step["run"].replace(command, f"{invocation} {script}", 1),
    }
    replaced_steps = [replacement if step is workspace_step else step for step in steps]

    assert package_preparation_outputs(replaced_steps) == package_preparation_outputs(steps)
    with pytest.raises(AssertionError, match="duplicate preparation: loopx-workspace"):
        package_preparation_outputs([*steps, replacement])


@pytest.mark.parametrize("invocation", ["timeout 30 python3", "uv run --unknown-option python"])
def test_package_smoke_rejects_unsupported_prepare_launchers(invocation: str) -> None:
    step = {"run": f"{invocation} ./packages/loopx-core/prepare.py --output core-source"}
    with pytest.raises(AssertionError, match="unsupported package preparation launcher"):
        package_preparation_outputs([step])


def test_package_smoke_rejects_unsupported_prepare_interpreter_options() -> None:
    step = {"run": "python3 -W ignore packages/loopx-core/prepare.py --output core-source"}
    with pytest.raises(AssertionError, match="unsupported Python options before package preparation"):
        package_preparation_outputs([step])


def test_package_smoke_prepares_each_distribution_output_once_before_workspace() -> None:
    prepare_outputs = package_preparation_outputs(package_smoke_companion_steps())
    benchmark_output = "$RUNNER_TEMP/benchmark-source"
    workspace_output = "$RUNNER_TEMP/workspace-source"
    assert prepare_outputs.count(benchmark_output) == 1
    assert prepare_outputs.count(workspace_output) == 1
    assert prepare_outputs.index(benchmark_output) < prepare_outputs.index(workspace_output)


@pytest.mark.parametrize("overrides", [{"pr_base_ref": "release"}, {"pr_base_sha": "d" * 40}])
def test_same_head_different_comparison_does_not_qualify(overrides):
    result = _run_pr_freshness(**overrides)
    assert result["error"] is None
    assert result["outputs"] == {"active": "false"}
    assert _run_pr_freshness(pr_base_sha="")["error"]
