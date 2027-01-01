/** An agreed public repository deliverable is a return obligation, never
 * permission to write. Only the host supplies the public readback. */
import {isDeepStrictEqual} from "node:util";
import type {JsonObject} from "../effect_program.ts";
import {BARE_SHA256_PATTERN} from "../content_digest.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {requireJsonObject} from "../runtime_decode.ts";
import {repositoryName, workspaceRef} from "./semantic_request.ts";

function check(condition: unknown): asserts condition {
  if (!condition) throw new EffectRuntimeRequestError("invalid repository delivery evidence");
}

function message(value: unknown): string {
  check(typeof value === "string" && value.trim() && [...value].length <= 600 && !/[\uD800-\uDFFF]/u.test(value));
  return value.trim();
}

function commit(value: unknown): string {
  check(typeof value === "string" && /^[a-f0-9]{40}$/.test(value));
  return value;
}

export function deliveryClaim(value: unknown): JsonObject | null {
  if (value == null) return null;
  const input = requireJsonObject(value, "repository delivery");
  const fields = Object.keys(input).sort().join(",");
  if (fields === "unfinished") return {unfinished: message(input.unfinished)};
  if (fields === "base,blocker,next_action,patch_sha256,paths,tests") {
    const {paths, patch_sha256} = input;
    check(Array.isArray(paths) && paths.length > 0 && paths.length <= 64 &&
      typeof patch_sha256 === "string" && BARE_SHA256_PATTERN.test(patch_sha256));
    return {base: commit(input.base), paths: paths.map(workspaceRef), patch_sha256,
      tests: message(input.tests), blocker: message(input.blocker), next_action: message(input.next_action)};
  }
  check(fields === "head,repository" || fields === "head,pr,repository");
  const {repository, pr} = input;
  repositoryName(repository);
  const head = commit(input.head);
  if (pr === undefined) return {repository, head};
  check(typeof pr === "number" && Number.isSafeInteger(pr) && pr > 0);
  return {repository, head, pr};
}

// Local return display only. Neither an open PR nor main proves runtime adoption.
function readback(repo: string, claim: JsonObject, raw: unknown) {
  const row = raw as JsonObject | null;
  if (!row || row.head !== claim.head || row.ref !== "main") return null;
  const base = "https://github.com/" + repo;
  if (claim.pr === undefined) return row.url === base + "/commit/" + claim.head && row.pr === undefined ? "main" : null;
  if (row.pr !== claim.pr || row.url !== base + "/pull/" + claim.pr) return null;
  if (row.state === "open" && row.draft === false && row.merged === false) return "review";
  return row.state === "closed" && row.merged === true ? "main" : null;
}

export function repositoryReturn(target: unknown, input: unknown, observation: unknown,
    prior: unknown, work: JsonObject | null) {
  if (target === undefined) {
    check(input == null && prior === undefined);
    return {};
  }
  const repo = repositoryName(target);
  const claim = deliveryClaim(input);
  const saved = prior === undefined ? null : requireJsonObject(prior, "saved repository delivery");
  if (saved) check(isDeepStrictEqual(saved.claim, claim));
  const remote = claim && claim.repository === repo;
  if (remote && !saved && observation === undefined) {
    return {lookup: {repository: repo, ...(claim.pr === undefined ? {} : {pr: claim.pr})}};
  }
  // Retain only a matching public observation. Recheck its facts on replay,
  // even if the stored display label claims that the work is complete.
  const observed = saved ? saved.observed : observation;
  const verified = remote ? readback(repo, claim, observed) : null;
  const receipt = {claim, verified, reported_work: work, ...(verified ? {observed} : {})};
  if (verified) return {receipt, work};
  const label = claim?.unfinished ? "修改未完成，完成后仍需提交 PR。" :
    claim?.blocker ? "PR 提交受阻，保留补丁交接。" : "待提交或核验 PR 与准确提交版本。";
  const summary = work ? label + " " + work.summary : label;
  if ([...summary].length > 600) {
    throw new EffectRuntimeRequestError("shorten remaining work to leave room for the pending PR step");
  }
  const resume_when = work?.resume_when ?? claim?.next_action ?? "由承接人核对主线和在途 PR，按已有授权提交或补齐交付证据。";
  return {receipt, work: {summary, resume_when}};
}

export function repositoryNote(value: unknown): string {
  if (value === undefined) return "";
  const {claim, verified} = requireJsonObject(value, "repository receipt");
  const row = claim as JsonObject | null;
  if (!row) return "";
  if (row.unfinished) return "\n\n" + row.unfinished;
  if (row.blocker) return "\n\n" + ["基线 " + row.base, "改动文件 " + (row.paths as string[]).join(", "),
    "补丁 SHA-256 " + row.patch_sha256, "验证 " + row.tests, "阻塞 " + row.blocker, "下一步 " + row.next_action].join("\n");
  if (!verified) return "";
  const link = "https://github.com/" + row.repository + (row.pr ? "/pull/" + row.pr : "/commit/" + row.head);
  return "\n\n" + (verified === "main" ? "主线已采用" : "PR 待评审") + " " + link + " (" + row.head + ")。运行版采用需单独核实。";
}
