/** Immutable steward presets. The host serializes file access and supplies current bindings. */
import {createHash} from "node:crypto";
import {isDeepStrictEqual} from "node:util";
import {authorityUnicodeCompare, hasExactAuthorityKeys} from "../coordination/authority_store_codec.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {pythonCanonicalJsonDumps} from "../python_canonical_json.ts";
import {requireJsonObject, type JsonObject} from "../runtime_decode.ts";

export function squadDigest(value: unknown): string {
  return createHash("sha256").update(pythonCanonicalJsonDumps(value)).digest("hex");
}

export function check(ok: unknown, message: string): asserts ok {
  if (!ok) throw new EffectRuntimeRequestError(message);
}

function text(value: unknown, limit: number, optional = false): string {
  check(typeof value === "string" && (optional || value.trim()) && !value.includes("\0")
    && Array.from(value).length <= limit, "invalid squad text");
  return value.trim();
}

function snapshot(data: JsonObject) {
  check(Array.isArray(data.members) && data.members.length >= 1 && data.members.length <= 12,
    "a squad requires 1 to 12 members");
  const budget = data.budget;
  check(typeof budget === "number" && Number.isInteger(budget) && budget > 0 && budget <= 2147483647,
    "invalid squad budget");
  const members = data.members.map(raw => {
    const m = requireJsonObject(raw, "squad member");
    check(hasExactAuthorityKeys(m, ["agent_id", "role", "lesson"]), "invalid squad member");
    return {agent_id: text(m.agent_id, 160), role: text(m.role, 160, true), lesson: text(m.lesson, 600, true)};
  });
  check(new Set(members.map(m => m.agent_id)).size === members.length, "duplicate squad member");
  const payload = {name: text(data.name, 60), source_goal: text(data.source_goal, 200),
    coordinator: text(data.coordinator, 160), budget, members};
  return {id: squadDigest(payload), ...payload};
}

type Squad = ReturnType<typeof snapshot>;
const key = (item: Squad, member: Squad["members"][number]) => squadDigest([item.name, member]);
function lessonKeys(items: Squad[]) {
  return new Set(items.flatMap(s => s.members.filter(m => m.lesson).map(m => key(s, m))));
}
function disabled(item: Squad, paused: Set<string>) {
  return item.members.filter(m => m.lesson && paused.has(key(item, m))).map(m => m.agent_id).sort(authorityUnicodeCompare);
}
function roster(item: Squad, agents: unknown) {
  check(Array.isArray(agents) && new Set(agents).size === item.members.length
    && item.members.every(m => agents.includes(m.agent_id)), "squad members differ from authorized Goal members");
}

function decode(raw: unknown) {
  const record = requireJsonObject(raw, "squad library");
  check((record.version === 1 || record.version === 2) && Array.isArray(record.items) && record.items.length <= 20,
    "invalid squad library");
  const items = record.items.map(value => {
    const item = snapshot(requireJsonObject(value, "squad revision"));
    check(isDeepStrictEqual(value, item), "invalid squad revision");
    return item;
  });
  const paused = record.version === 2 ? record.paused : [];
  const known = lessonKeys(items);
  check(Array.isArray(paused) && paused.every(k => known.has(k)), "invalid paused lessons");
  return {items, paused: new Set<string>(paused)};
}

export function planSquadLibrary(input: JsonObject): JsonObject {
  const {items, paused} = decode(input.library);
  const body = requireJsonObject(input.body, "squad operation");
  const settings = requireJsonObject(input.settings, "squad settings");
  const exact = (...keys: string[]) => hasExactAuthorityKeys(body, ["operation", ...keys]);
  const selected = items.find(s => s.id === body.squad_id);
  const present = () => items.map(s => {
    const agents = disabled(s, paused);
    return agents.length ? {...s, paused_agents: agents} : s;
  });

  if (input.intent === "start") {
    const prior = requireJsonObject(input.prior, "prior settings");
    check(selected && selected.coordinator === settings.agent_id, "squad unavailable for this coordinator");
    check(prior.agent_id === settings.agent_id && typeof settings.config_digest === "string"
      && prior.config_digest === settings.config_digest, "execution bindings changed; configure and review the current members");
    roster(selected, input.agents);
    const agents = disabled(selected, paused);
    check(isDeepStrictEqual(agents, body.paused_agents), "lesson selection changed; reload the template before starting");
    return {squad: agents.length ? {...selected, paused_agents: agents,
      members: selected.members.map(m => agents.includes(m.agent_id) ? {...m, lesson: ""} : m)} : selected};
  }

  check(input.intent === "library", "invalid squad operation");
  if (body.operation === "list_squads" && exact()) return {items: present()};
  if (body.operation === "save_squad" && exact("name", "members")) {
    const item = snapshot({...body, source_goal: input.source, coordinator: settings.agent_id, budget: settings.token_budget});
    roster(item, input.agents);
    if (items.some(s => s.id === item.id)) return {items: present()};
    check(items.length < 20, "squad library is full");
    items.unshift(item);
  } else if (body.operation === "set_lesson_paused" && exact("squad_id", "agent_id", "paused")) {
    check(selected && typeof body.paused === "boolean", "invalid squad lesson selection");
    const member = selected.members.find(m => m.agent_id === body.agent_id);
    check(member?.lesson, "no lesson for this member");
    if (body.paused) paused.add(key(selected, member));
    else paused.delete(key(selected, member));
  } else if (body.operation === "delete_squad" && exact("squad_id")) {
    if (selected) items.splice(items.indexOf(selected), 1);
    const known = lessonKeys(items);
    for (const k of paused) if (!known.has(k)) paused.delete(k);
  } else throw new EffectRuntimeRequestError("invalid squad operation");

  return {items: present(), write: paused.size ? {version: 2, items, paused: [...paused].sort()} : {version: 1, items}};
}
