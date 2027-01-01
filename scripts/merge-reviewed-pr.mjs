// Repository maintainer entry point. Run from a trusted LoopX checkout after
// exact-head validation. A readiness packet never grants permission to merge.
import {execFileSync} from "node:child_process";
import {parseArgs} from "node:util";

const repo = "loopx-project/loopx";
const {positionals, values} = parseArgs({
  allowPositionals: true,
  options: {
    execute: {type: "boolean"}, "goal-id": {type: "string"}, registry: {type: "string"},
    "self-merge-authorization": {type: "string"}, admin: {type: "boolean"},
    "validated-merge-tree": {type: "string"},
  },
});
const [target] = positionals;
if (positionals.length !== 1 || !/^[1-9]\d*@[a-f0-9]{40}$/.test(target)) {
  throw Error("Expected one NUMBER@HEAD_OID [--goal-id GOAL] [--self-merge-authorization yes [--admin]] [--execute]");
}
const [number, head] = target.split("@");
const run = (command, args) => execFileSync(command, args, {
  encoding: "utf8", stdio: ["ignore", "pipe", "inherit"], timeout: 90_000,
}).trim();
const gh = (...args) => run("gh", args);
const hold = reason => { throw Error(`Merge held for ${target} (${reason})`); };
const authorization = values["self-merge-authorization"] ?? "unknown";
const delegated = authorization === "yes";
if (!["yes", "no", "unknown"].includes(authorization) || (values.admin && !delegated)) {
  hold("admin requires explicit self-merge authorization");
}
const query = `query($number:Int!) {
  repository(owner:"loopx-project", name:"loopx") {
    ref(qualifiedName:"refs/heads/main") { target { oid } }
    pullRequest(number:$number) {
      state isDraft baseRefName baseRefOid headRefOid author { login }
      reviewDecision mergeable mergeStateStatus changedFiles additions deletions
      commits { totalCount }
      reviews(last:100) { totalCount nodes { state author { login } commit { oid } } }
    }
  }
}`;
const result = JSON.parse(gh("api", "graphql", "-f", `query=${query}`, "-F", `number=${number}`));
const pr = result.data?.repository?.pullRequest;
const base = result.data?.repository?.ref?.target?.oid;
if (!/^[a-f0-9]{40}$/.test(base) || result.errors?.length || pr?.state !== "OPEN" || pr.isDraft !== false || pr.baseRefName !== "main"
    || pr.headRefOid !== head || !/^[a-f0-9]{40}$/.test(pr.baseRefOid)
    || pr.mergeable !== "MERGEABLE" || (!["CLEAN", "HAS_HOOKS"].includes(pr.mergeStateStatus)
      && !(values.admin && ["BEHIND", "BLOCKED"].includes(pr.mergeStateStatus)))) {
  hold("verify the open, up-to-date main target and head");
}
if (![pr.changedFiles, pr.additions, pr.deletions].every(n => Number.isSafeInteger(n) && n >= 0)
    || pr.changedFiles > 10 || pr.additions - pr.deletions > 500) hold("split the change");
const reviews = pr.reviews?.nodes;
const author = pr.author?.login?.toLowerCase();
if (!author || !Array.isArray(reviews) || reviews.length !== pr.reviews.totalCount) hold("incomplete review history");
const independent = reviews.some(r => r.state === "APPROVED" && r.author?.login
  && r.author.login.toLowerCase() !== author && r.commit?.oid === head);
if (!delegated && (pr.reviewDecision !== "APPROVED" || !independent)) {
  hold("independent exact-head approval required");
}

// Follow actual Git parents. A title cannot prove a rebase, and a sign-off
// on a synthetic squash would say nothing about the original commits.
const git = (...args) => run("git", ["--no-replace-objects", ...args]);
const range = `${base}..${head}`;
const behind = git("merge-base", base, head) !== base;
if (behind && (!values.admin || !values["validated-merge-tree"])) hold("validate the current merge tree or rebase");
if (values["validated-merge-tree"] && git("merge-tree", "--write-tree", base, head) !== values["validated-merge-tree"]) {
  hold("validated merge tree changed");
}
const commits = git("rev-list", "--parents", range).split("\n");
if (commits.length !== pr.commits.totalCount || commits.some(line => line.split(" ").length !== 2)) {
  hold("fetch the full history and rebase on upstream/main");
}
for (const line of commits) {
  const [oid] = line.split(" ");
  const trailers = git("show", "-s", "--format=%(trailers:key=Signed-off-by,valueonly)", oid);
  if (!/^[^<\n]+ <[^<>\s]+@[^<>\s]+>$/m.test(trailers)) hold(`missing DCO on ${oid}`);
}

// Readiness is always a new live observation, including in batch use. Check
// both the command status and its typed result immediately before the write.
const ready = JSON.parse(run("uv", ["run", "--extra", "test", "loopx", "--format", "json",
  ...(values.registry ? ["--registry", values.registry] : []),
  "pr-review", "--repo", repo, "--check-merge-readiness", target,
  "--self-merge-authorization", authorization,
  ...(values["goal-id"] ? ["--goal-id", values["goal-id"]] : [])]));
const admin = ready.admin_bypass_required === true;
const approved = ready.review_decision === "APPROVED" && ready.review_conclusion?.state === "APPROVED";
const selfReviewed = delegated && ready.author_owned_commented_approval === true
  && (ready.review_conclusion?.state === "COMMENTED"
    || (admin && independent && pr.reviewDecision === "REVIEW_REQUIRED" && ready.review_conclusion?.state === "APPROVED"
      && reviews.some(r => r.state === "COMMENTED" && r.author?.login?.toLowerCase() === author && r.commit?.oid === head)));
if (ready.ok !== true || ready.source !== "github_cli" || ready.repository !== repo
    || ready.expected_exact_head !== target || ready.observed_exact_head !== target
    || ready.self_merge_delegation !== authorization || ready.material_state?.base_oid !== pr.baseRefOid
    || ready.mergeability !== "MERGEABLE" || ready.merge_state !== pr.mergeStateStatus
    || ready.review_decision !== pr.reviewDecision || ["CHANGES_REQUESTED", "DISMISSED"].includes(pr.reviewDecision)
    || ready.ready !== true || !(approved || selfReviewed)
    || ready.review_threads?.complete !== true || ready.review_threads.unresolved_count !== 0
    || !Array.isArray(ready.blocking_reasons) || ready.blocking_reasons.length
    || ready.review_conclusion?.valid !== true || ready.review_conclusion.verdict !== "APPROVE"
    || ready.review_conclusion.reapproval_required === true
    || (admin ? !values.admin || ready.authority?.admin_bypass_overrides_this_gate !== true
              : ready.admin_bypass_required !== false || !["CLEAN", "HAS_HOOKS"].includes(ready.merge_state))) {
  hold("resolve readiness blockers");
}
if (values.execute) {
  if (gh("api", `repos/${repo}/git/ref/heads/main`, "--jq", ".object.sha") !== base) hold("main moved");
  gh("pr", "merge", number, "--repo", repo, "--merge", "--match-head-commit", head, ...(admin ? ["--admin"] : []));
  const merged = JSON.parse(gh("pr", "view", number, "--repo", repo, "--json", "state,headRefOid,mergeCommit"));
  if (merged.state !== "MERGED" || merged.headRefOid !== head || !/^[a-f0-9]{40}$/.test(merged.mergeCommit?.oid)) {
    throw Error("Merge attempted. Verify the remote result before any retry.");
  }
  const parents = JSON.parse(gh("api", `repos/${repo}/commits/${merged.mergeCommit.oid}`, "--jq", "[.parents[].sha]"));
  if (parents.length !== 2 || parents[0] !== base || parents[1] !== head) {
    throw Error("Merged with unexpected parents. Stop and inspect the landed commit.");
  }
  console.log(`Merged ${target} at ${merged.mergeCommit.oid}`);
} else {
  console.log(`Checked ${target} without merging`);
}
