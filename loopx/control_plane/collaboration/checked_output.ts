/** A peer may cite one checked version on one immutable return. This is
 * historical provenance, never a file grant, live verdict or adoption. */
import {isDeepStrictEqual} from "node:util";
import type {JsonObject} from "../effect_program.ts";
import {BARE_SHA256_PATTERN} from "../content_digest.ts";
import {canonicalAuthoritySha256} from "../coordination/authority_store_codec.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {requireJsonObject} from "../runtime_decode.ts";
import {isCanonicalTodoId} from "../todos/identity.ts";
import {workspaceRef} from "./semantic_request.ts";

/** Consume only the acceptance owner's current exact-source observation. */
export function currentOracleChecks(basis: JsonObject, effects: JsonObject[]): JsonObject {
  const contract = basis.goal_acceptance_contract as JsonObject | undefined;
  if (!contract || !Array.isArray(contract.criteria) || !contract.criteria.some(raw => (raw as JsonObject).oracle)) return {};
  const receipt = contract.verification as JsonObject | null;
  const checks = (contract.criteria as JsonObject[]).flatMap(criterion => {
    const oracle = criterion.oracle as JsonObject | undefined;
    const result = (receipt?.results as JsonObject[] | undefined)?.find(row => row.criterion_id === criterion.id);
    return oracle?.state === "current" && effects.some(effect => effect.criterion_id === criterion.id)
      && result?.oracle_evidence ? [{criterion_id: criterion.id, ...result.oracle_evidence as JsonObject}] : [];
  });
  return {oracle_checks: checks};
}

function requireOutput(ok: unknown): asserts ok {
  if (!ok) throw new EffectRuntimeRequestError(
    "checked output mismatch; verify the linked completion, operation, criterion and exact output version");
}

function selection(raw: unknown) {
  const {todo_id, operation_id, criterion_id, ref, sha256} = requireJsonObject(raw, "checked output");
  requireOutput(typeof todo_id === "string" && isCanonicalTodoId(todo_id)
    && typeof operation_id === "string" && /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$/.test(operation_id)
    && typeof criterion_id === "string" && /^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$/.test(criterion_id)
    && workspaceRef(ref) === ref && typeof sha256 === "string" && BARE_SHA256_PATTERN.test(sha256));
  return {todo_id, operation_id, criterion_id, ref, sha256};
}

function binding(request: JsonObject, key: string, reply: JsonObject, textDigest: string, output: JsonObject) {
  requireOutput(request.source_kind === "peer" && request.recipient === undefined
    && typeof request.source_agent_id === "string" && reply.phase === "conclusion" && reply.decision === "adopt"
    && reply.remaining_work == null && reply.attachments == null);
  return canonicalAuthoritySha256({request_id: request.request_id, source_id: request.source_id, goal_id: request.goal_id,
    goal_ref: request.goal_ref ?? null, requester: request.source_agent_id, producer: request.agent_id,
    revision: reply.request_revision ?? 1, revision_digest: reply.request_revision_digest ?? null,
    key, update_id: reply.update_id ?? null, text_sha256: textDigest, output});
}

/** A read validates the saved association without borrowing today's verifier. */
export function storedCheckedOutput(request: JsonObject, key: string, reply: JsonObject, textDigest: string) {
  const saved = requireJsonObject(reply.checked_output, "saved checked output");
  const {source_digest, checked_at, binding_sha256} = saved;
  const output = {...selection(saved), source_digest, checked_at};
  requireOutput(Object.keys(saved).length === Object.keys(output).length + 1
    && typeof source_digest === "string" && BARE_SHA256_PATTERN.test(source_digest)
    && typeof checked_at === "string" && checked_at.length <= 32 && Number.isFinite(Date.parse(checked_at))
    && binding_sha256 === binding(request, key, reply, textDigest, output));
  return {...output, binding_sha256};
}

export function bindCheckedOutput(request: JsonObject, key: string, reply: JsonObject, textDigest: string,
    raw: unknown, basisValue: unknown, old?: {checkedOutput?: JsonObject}): JsonObject {
  const selected = selection(raw);
  if (old) {
    requireOutput(old.checkedOutput && isDeepStrictEqual(selected, selection(old.checkedOutput)));
    return old.checkedOutput;
  }
  const basis = requireJsonObject(basisValue, "checked output observations");
  const todo = requireJsonObject(basis.todo, "linked Todo");
  const report = requireJsonObject(todo.completion_result, "completion result");
  const contract = requireJsonObject(basis.goal_acceptance_contract, "acceptance checks");
  const receipt = requireJsonObject(contract.verification, "acceptance receipt");
  requireOutput(todo.todo_id === selected.todo_id && todo.status === "done" && todo.done === true
    && todo.claimed_by === request.agent_id && todo.last_actor_agent_id === request.agent_id
    && report.schema_version === "loopx_completion_result_v0" && report.todo_id === selected.todo_id
    && report.producer_agent_id === request.agent_id && report.completion_operation_id === selected.operation_id
    && report.sha256 === selected.sha256 && contract.status === "accepted"
    && receipt.operation_id === selected.operation_id && (receipt.todo_id === null || receipt.todo_id === selected.todo_id)
    && typeof contract.digest === "string" && BARE_SHA256_PATTERN.test(contract.digest) && Number.isSafeInteger(contract.revision)
    && report.acceptance_contract_digest === contract.digest && receipt.contract_digest === contract.digest
    && report.acceptance_contract_revision === contract.revision && receipt.contract_revision === contract.revision
    && Array.isArray(basis.criterion_ids) && basis.criterion_ids.includes(selected.criterion_id));
  const {oracle_checks} = currentOracleChecks(basis, [{criterion_id: selected.criterion_id}]);
  const check = requireJsonObject(Array.isArray(oracle_checks) && oracle_checks[0], "current output check");
  requireOutput(Array.isArray(check.output_versions) && check.output_versions.some(row =>
    row.ref === selected.ref && row.sha256 === selected.sha256));
  const output = {...selected, source_digest: check.source_digest, checked_at: check.checked_at};
  const checked_output = {...output, binding_sha256: binding(request, key, reply, textDigest, output)};
  return storedCheckedOutput(request, key, {...reply, checked_output}, textDigest);
}
