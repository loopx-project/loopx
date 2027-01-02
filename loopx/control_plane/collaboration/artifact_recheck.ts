/** A replacement can only be dispatched to a new task of the original reviewer.
 * Host receipts and active bindings are observations, never model-supplied links. */
import {isDeepStrictEqual} from "node:util";
import {hasExactAuthorityKeys} from "../coordination/authority_store_codec.ts";
import {BARE_SHA256_PATTERN} from "../content_digest.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {jsonObject, requireJsonObject, requireNonEmptyString, type JsonObject} from "../runtime_decode.ts";
import {createHash} from "node:crypto";
import {pythonCanonicalJsonDumps} from "../python_canonical_json.ts";

function reviewDigest(value: unknown): string {
  return createHash("sha256").update(pythonCanonicalJsonDumps(value)).digest("hex");
}

function check(ok: unknown, message: string): asserts ok {
  if (!ok) throw new EffectRuntimeRequestError(message);
}

function rows(value: unknown): JsonObject[] {
  check(Array.isArray(value), "missing recheck evidence");
  return value.map(v => requireJsonObject(v, "recheck evidence"));
}

function one(items: JsonObject[]) {
  check(items.length === 1, "select one unambiguous artifact revision and one direct consumer");
  return items[0];
}

function link(operation_id: string, file: JsonObject, relation: "uses" | "revises") {
  const {ref, sha256} = file;
  return {ref, sha256, description: relation === "uses" ? "Checked replacement" : "Previous report for this revision",
    delegation: {operation_id, ref, relation}};
}

function isArtifact(item: JsonObject): boolean {
  return typeof item.ref === "string" && item.ref.length > 0
    && typeof item.sha256 === "string" && BARE_SHA256_PATTERN.test(item.sha256);
}

function freshReviewTarget(target: JsonObject, consumer: JsonObject, deliveries: JsonObject[]): boolean {
  return typeof target.agent_id === "string" && target.agent_id === consumer.agent_id
    && typeof target.todo_id === "string" && target.todo_id.length > 0 && target.todo_id !== consumer.todo_id
    && !deliveries.some(delivery => delivery.todo_id === target.todo_id);
}

function prepare(input: JsonObject) {
  const selection = requireJsonObject(input.selection, "recheck selection");
  check(hasExactAuthorityKeys(selection, ["source", "revision", "consumer", "binding"]), "invalid recheck selection");
  const deliveries = rows(input.visible);
  const results = rows(input.results);
  const ids = [selection.source, selection.revision, selection.consumer].map(id => requireNonEmptyString(id, "delivery"));
  check(new Set(ids).size === 3 && results.length === 3, "select distinct deliveries from the current conversation");
  const [source, revision, consumer] = ids.map(id => {
    const result = one(results.filter(r => r.operation_id === id));
    const original = one(deliveries.filter(r => r.operation_id === id));
    check(original.agent_id === result.agent_id && result.status === "accepted"
      && (result.current_use === undefined || jsonObject(result.current_use)?.state === "current"),
    "original deliveries must still be usable in this session");
    return result;
  });
  const edge = one(rows(consumer.dependencies).filter(d =>
    d.operation_id === ids[0] && d.relation === "uses" && d.state === "current"));
  one(rows(revision.dependencies).filter(d => d.operation_id === ids[0] && d.relation === "revises"
    && d.ref === edge.ref && d.sha256 === edge.sha256 && d.state === "current"));
  one(rows(source.artifacts).filter(a => a.ref === edge.ref && a.sha256 === edge.sha256));
  const replacement = one(rows(revision.artifacts));
  const report = one(rows(consumer.artifacts));
  check(replacement.sha256 !== edge.sha256, "the replacement has identical content");
  const target = requireJsonObject(input.target, "recheck binding");
  check(target.id === selection.binding && freshReviewTarget(target, consumer, deliveries),
  "select a fresh authorized task for the same reviewer");
  const original = rows(input.inputs);
  const replaced = one(original.filter(i => i.sha256 === edge.sha256 &&
    isDeepStrictEqual(i.delegation, {operation_id: ids[0], ref: edge.ref, relation: "uses"})));
  const inputs: JsonObject[] = original.map(item => item === replaced ? link(ids[1], replacement, "uses") : item);
  inputs.push(link(ids[2], report, "revises"));
  const refs = new Set(inputs.map(i => i.ref));
  check(inputs.length <= 12 && refs.size === inputs.length && inputs.every(isArtifact)
    && Array.isArray(target.output_refs) && !target.output_refs.some(ref => refs.has(ref)),
  "keep distinct, versioned inputs and new outputs");
  const plan = {selection, inputs, agent_id: target.agent_id, todo_id: target.todo_id,
    previous: {ref: edge.ref, sha256: edge.sha256}};
  return {...plan, operation_id: "recheck-" + reviewDigest([input.session_id, target, plan]).slice(0, 32)};
}

function guard(plan: JsonObject, args: JsonObject) {
  const selection = requireJsonObject(plan.selection, "recheck selection");
  const op = requireNonEmptyString(plan.operation_id, "recheck operation");
  switch (args.action) {
    case "start":
      check(args.binding_id === selection.binding && args.operation_id === op && jsonObject(args.brief),
        "only the confirmed recheck binding and operation may start");
      return {...args, brief: {...jsonObject(args.brief), inputs: plan.inputs}};
    case "read": case "bindings": case "inspect": case "operations": case "wait": case "messages": case "outcomes":
      return args;
    case "resume": case "revalidate":
      if (args.operation_id === op) return args;
      break;
    case "adopt":
      if (args.consumer_operation_id === op && args.operation_id === selection.revision) return args;
  }
  throw new EffectRuntimeRequestError("action is outside the confirmed artifact recheck");
}

export function planArtifactRecheck(input: JsonObject): JsonObject {
  if (input.action === "preview") {
    check(input.coordinator && !input.active && (input.status === "complete" || input.status === "blocked"),
      "finish the active execution before planning another");
    return {ready: true};
  }
  if (input.action === "confirm") {
    check((input.operation === "resume" && input.status === "blocked")
      || (input.operation === "start" && input.status === "complete"),
      "review the current execution before rechecking");
    check(isDeepStrictEqual(input.prior, input.settings), "recheck requires the reviewed coordinator and bindings");
    return {ready: true};
  }
  if (input.action === "prepare") return prepare(input);
  if (input.action === "guard") return guard(requireJsonObject(input.plan, "plan"), requireJsonObject(input.args, "tool arguments"));
  if (input.action === "unavailable") {
    return {operation_id: input.operation_id, agent_id: input.agent_id, status: "unavailable",
      historical: rows(input.artifacts).map(({ref, sha256}) => ({ref, sha256})),
      dependencies: rows(input.inputs).flatMap(item => {
        const d = jsonObject(item.delegation);
        return d ? [{operation_id: d.operation_id, ref: d.ref, relation: d.relation, sha256: item.sha256, state: "unavailable"}] : [];
      }), current_use: {state: "unavailable"}};
  }
  throw new EffectRuntimeRequestError("invalid artifact recheck operation");
}
