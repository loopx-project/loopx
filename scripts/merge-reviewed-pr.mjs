// Repository maintainer entry point. Run from a trusted LoopX checkout after
// exact-head validation. A readiness packet never grants permission to merge.
import {execFileSync} from "node:child_process";
import {parseArgs} from "node:util";

const repo = "loopx-project/loopx";
const {positionals, values} = parseArgs({
  allowPositionals: true,
  options: {execute: {type: "boolean"}, "goal-id": {type: "string"}},
});
const [target] = positionals;
if (positionals.length !== 1 || !/^[1-9]\d*@[a-f0-9]{40}$/.test(target)) {
  throw Error("Expected one NUMBER@HEAD_OID [--goal-id GOAL] [--execute]");
}
const [number, head] = target.split("@");
const run = (command, args) => execFileSync(command, args, {
  encoding: "utf8", stdio: ["ignore", "pipe", "inherit"], timeout: 90_000,
}).trim();
const gh = (...args) => run("gh", args);
const hold = reason => { throw Error(`Merge held for ${target} (${reason})`); };
const query = `query($number:Int!) {
  repository(owner:"loopx-project", name:"loopx") {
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
if (result.errors?.length || pr?.state !== "OPEN" || pr.isDraft !== false || pr.baseRefName !== "main"
    || pr.headRefOid !== head || !/^[a-f0-9]{40}$/.test(pr.baseRefOid)
    || pr.mergeable !== "MERGEABLE" || !["CLEAN", "HAS_HOOKS"].includes(pr.mergeStateStatus)) {
  hold("verify the open, up-to-date main target and head");
}
if (![pr.changedFiles, pr.additions, pr.deletions].every(n => Number.isSafeInteger(n) && n >= 0)
    || pr.changedFiles > 10 || pr.additions - pr.deletions > 500) hold("split the change");
const reviews = pr.reviews?.nodes;
const author = pr.author?.login?.toLowerCase();
if (!author || pr.reviewDecision !== "APPROVED" || !Array.isArray(reviews)
    || reviews.length !== pr.reviews.totalCount
    || !reviews.some(r => r.state === "APPROVED" && r.author?.login
      && r.author.login.toLowerCase() !== author && r.commit?.oid === head)) {
  hold("independent exact-head approval required");
}

// Follow actual Git parents. A title cannot prove a rebase, and a sign-off
// on a synthetic squash would say nothing about the original commits.
const git = (...args) => run("git", ["--no-replace-objects", ...args]);
git("merge-base", "--is-ancestor", pr.baseRefOid, head);
const range = `${pr.baseRefOid}..${head}`;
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
  "pr-review", "--repo", repo, "--check-merge-readiness", target,
  "--self-merge-authorization", values.execute ? "yes" : "unknown",
  ...(values["goal-id"] ? ["--goal-id", values["goal-id"]] : [])]));
if (ready.ok !== true || ready.source !== "github_cli" || ready.repository !== repo
    || ready.expected_exact_head !== target || ready.observed_exact_head !== target
    || ready.material_state?.base_oid !== pr.baseRefOid || ready.review_decision !== "APPROVED"
    || ready.ready !== true || ready.admin_bypass_required !== false
    || !Array.isArray(ready.blocking_reasons) || ready.blocking_reasons.length
    || ready.review_conclusion?.valid !== true || ready.review_conclusion.verdict !== "APPROVE"
    || ready.review_conclusion.state !== "APPROVED"
    || !["CLEAN", "HAS_HOOKS"].includes(ready.merge_state)) hold("resolve readiness blockers");
if (values.execute) {
  gh("pr", "merge", number, "--repo", repo, "--merge", "--match-head-commit", head);
  const merged = JSON.parse(gh("pr", "view", number, "--repo", repo, "--json", "state,headRefOid,mergeCommit"));
  if (merged.state !== "MERGED" || merged.headRefOid !== head || !/^[a-f0-9]{40}$/.test(merged.mergeCommit?.oid)) {
    throw Error("Merge attempted. Verify the remote result before any retry.");
  }
  const parents = JSON.parse(gh("api", `repos/${repo}/commits/${merged.mergeCommit.oid}`, "--jq", "[.parents[].sha]"));
  if (parents.length !== 2 || parents[0] !== pr.baseRefOid || parents[1] !== head) {
    throw Error("Merged with unexpected parents. Stop and inspect the landed commit.");
  }
  console.log(`Merged ${target} at ${merged.mergeCommit.oid}`);
} else {
  console.log(`Checked ${target} without merging`);
}
