/** Turn-level projection. Only receipt-bound observations reach this boundary.
 * Return opaque identities, never objectives, lesson text or evaluation names. */
import {authorityUnicodeCompare} from "../coordination/authority_store_codec.ts";
import {jsonObject, requireJsonObject, requireNonEmptyString, type JsonObject} from "../runtime_decode.ts";
import {check, reviewDigest} from "./review_identity.ts";
import {isSquadRun} from "./squad_performance.ts";

function coverage(reports: unknown) {
  if (!Array.isArray(reports) || reports.length !== 1) return null;
  const report = jsonObject(reports[0]);
  const suite = report?.suite;
  const checks = jsonObject(report?.checks);
  if (!checks || typeof suite !== "string" || !suite.trim() || Array.from(suite).length > 160) return null;
  const names = Object.keys(checks);
  if (!names.length || names.length > 256 || names.some(name =>
    !name.trim() || Array.from(name).length > 160 || typeof checks[name] !== "boolean")) return null;
  return {basis: reviewDigest([suite, names.sort(authorityUnicodeCompare)]),
    covered: names.filter(name => checks[name]).length, possible: names.length};
}

function leadSettings(observations: unknown) {
  if (!Array.isArray(observations) || !observations.length) return null;
  const first = observations[0];
  if (!Array.isArray(first) || first.length !== 2 || first.some(v => typeof v !== "string" || !v.trim())) return null;
  return observations.every(pair => Array.isArray(pair) && pair[0] === first[0] && pair[1] === first[1]) ? first : null;
}

export function projectSquadRun(input: JsonObject): JsonObject {
  const {members, agents, deliveries, start, end} = input;
  check(typeof start === "number" && typeof end === "number" && start <= end, "invalid interval");
  check(input.status === "complete" && Array.isArray(deliveries) && deliveries.length <= 32, "incomplete run");
  check(Array.isArray(members) && members.length && members.length <= 12 && Array.isArray(agents), "roster changed");
  const roster = members.map(raw => {
    const m = requireJsonObject(raw, "squad member");
    const agent = requireNonEmptyString(m.agent_id, "squad member");
    check(agents.includes(agent) && typeof m.role === "string" && typeof m.lesson === "string", "roster changed");
    return {agent, role: m.role, lesson: m.lesson};
  });
  check(new Set(agents).size === roster.length && new Set(roster.map(m => m.agent)).size === roster.length,
    "roster changed");
  const evidence = deliveries.map(raw => requireJsonObject(raw, "member evidence"));
  check(evidence.every(d => agents.includes(d.agent)), "unrelated delivery");
  const session = requireNonEmptyString(input.session_id, "session");
  const turn = requireNonEmptyString(input.turn_id, "turn");
  const message = requireNonEmptyString(input.message, "launch");
  const coordinator = requireNonEmptyString(input.coordinator, "coordinator");
  const lead = leadSettings(input.observations);
  const roles = roster.map(m => [m.agent, m.role]).sort(([a], [b]) => authorityUnicodeCompare(a, b));
  const run: JsonObject = {
    task: reviewDigest(requireNonEmptyString(input.objective, "objective")),
    id: reviewDigest([session, turn]), goal: input.goal, started: input.started,
    seconds: Math.round((end - start) * 100) / 100, version: input.version, lead: input.lead,
    budget_used: input.budget_used,
    basis: lead ? reviewDigest([message, coordinator, ...lead, roles]) : null,
    members: roster.map(({agent, role, lesson}) => {
      const rows = evidence.filter(d => d.agent === agent);
      const receipt = rows.length === 1 ? rows[0] : undefined;
      const accepted = receipt?.status === "accepted" && receipt.row_status === "accepted";
      return {agent, role, operations: rows.length, accepted, lesson: lesson ? reviewDigest(lesson) : null,
        forwarded: lesson && typeof receipt?.context === "string" ? receipt.context.includes(lesson) : null,
        coverage: accepted ? coverage(receipt.reports) : null,
        usage: accepted ? receipt.usage ?? null : null};
    }),
  };
  check(isSquadRun(run), "invalid squad observation");
  return run;
}
