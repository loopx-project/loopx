import {compactPythonWhitespace} from "../coordination/python_whitespace.ts";
import {settlementIdentityPayload, type JsonObject, type SettlementIdentity} from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import {jsonObject} from "../runtime_decode.ts";
import { isAcceptedProgressWriteback, isBoundedBlockedRetry } from "../quota/settlement_phase.ts";
import {
  DELIVERY_BOUNDARIES,
  type DeliveryBoundary,
} from "../turn_driver/delivery_continuity.ts";
import {
  decodeOptionalDeliveryOutcome,
  isMaterialDeliveryOutcome,
  type DeliveryOutcome,
} from "../work_items/delivery_outcome.ts";

import {periodicReviewChoice, normalizeStrideDecision, STRIDE_DECISION_SCHEMA, COMPACT_STRIDE_DECISION_SCHEMA, RECORDED_STRIDE_SCHEMA, STRIDE_PROBE_LIMITS, STRIDE_META_GOAL_LIMITS, STRIDE_AXIS_NAMES, STRIDE_PLAN_LIMIT, STRIDE_COMPACT_AXIS_LIMIT, STRIDE_REASON_LIMIT, STRIDE_REVIEW_LIMIT} from "../work_items/stride_policy.ts";
import lifecycle from "../goal_vision_lifecycle.json" with {type: "json"};

export const VISION_REFRESH_REQUEST_SCHEMA = "loopx_vision_refresh_request_v0";
export const VISION_REFRESH_PREPARED_SCHEMA_VERSION =
  "vision_refresh_prepared_v0";
export const VISION_CHECKPOINT_REQUEST_SCHEMA = VISION_REFRESH_REQUEST_SCHEMA;
export const VISION_CHECKPOINT_SCHEMA_VERSION = "vision_checkpoint_v0";

const GOAL_VISION_REPLAN_SCHEMA_VERSION = "goal_vision_replan_contract_v0";
const GOAL_PATH_DELTA_SCHEMA_VERSION = "goal_path_delta_v0";
const GOAL_VISION_BUDGET_ERROR = "vision_budget_exceeded";
// Direction and evidence-linked path changes share one bounded packet.
const GOAL_VISION_TOTAL_LIMIT = 1_800;
const GOAL_VISION_ADVANCEMENT_POLICIES = ["as_needed", "repeat_until_closed"] as const;
const VISION_UNCHANGED_REASON_LIMIT = 240;
export const VISION_TODO_DELTA_ENTRY_LIMIT = 8;
const VISION_TODO_DELTA_TEXT_LIMIT = 80;
const VISION_BUDGET_SUGGESTION_LIMIT = 96;

const GOAL_VISION_FIELD_LIMITS = {
  vision_summary: 420,
  role_scope: 280,
  acceptance_summary: 420,
  advancement_policy: 32,
  replan_trigger_summary: 240,
  dreaming_policy: 240,
  last_patch_summary: 240,
} as const;
export const GOAL_VISION_DURABLE_FIELDS = [
  "vision_summary",
  "role_scope",
  "acceptance_summary",
  "advancement_policy",
] as const;
export const AUTONOMOUS_VISION_CHANGE_RULE =
  `Autonomous review: changing or dropping any of ${GOAL_VISION_DURABLE_FIELDS.join(", ")} ` +
  "requires outcome=replan, even when the Goal objective stays unchanged. Retaining these fields permits continue/no_change.";
const GOAL_PATH_DELTA_OUTCOMES = [
  "ask_human",
  "continue",
  "no_change",
  "replan",
  "stop",
  "wait",
] as const;
const OUTCOME_CHECKPOINT_CONTINUATION_OUTCOMES = [
  "continue",
  "no_change",
  "replan",
] as const;
const GOAL_PATH_DELTA_SCALAR_LIMITS = {
  prior_assumption: 320,
  observed_reality: 320,
  reentry_condition: 180,
} as const;
const GOAL_PATH_DELTA_LIST_LIMITS = {
  retained: [3, 120],
  changed: [3, 120],
  stopped: [3, 120],
  unresolved_questions: [2, 140],
  evidence_refs: [4, 140],
} as const;

// Guidance for the existing material-closeout qualification, not a new gate.
export const VISION_MATERIAL_CLOSEOUT_HINT =
  "Progress semantic_closeout: provide vision_patch.acceptance_summary and path_delta " +
  `(outcome=${OUTCOME_CHECKPOINT_CONTINUATION_OUTCOMES.join("/")}; ` +
  "prior_assumption, observed_reality, retained/changed/stopped, evidence_refs). " +
  "An unchanged reason only reuses a current evidence-linked vision. " +
  "Checkpoint satisfaction alone does not qualify.";

/** Authoring hints share the validator's limits; they grant no transition authority. */
export function visionAuthoringContract(autonomousReplan = false): JsonObject {
  return {
    schema_version: GOAL_VISION_REPLAN_SCHEMA_VERSION,
    fields: {
      state: "lifecycle token",
      vision_patch: {...GOAL_VISION_FIELD_LIMITS},
      todo_delta: {
        max_retained_items: VISION_TODO_DELTA_ENTRY_LIMIT,
        max_item_chars: VISION_TODO_DELTA_TEXT_LIMIT,
        retain_existing: "retain:todo_<id>",
      },
    },
    common_states: [lifecycle.default_state, lifecycle.stage_closed_state, "no_followup"],
    advancement_policies: [...GOAL_VISION_ADVANCEMENT_POLICIES],
    minimal_example: {
      schema_version: GOAL_VISION_REPLAN_SCHEMA_VERSION, state: lifecycle.default_state,
      vision_patch: {acceptance_summary: "Verified result; scoped work remains."},
      path_delta: {
        schema_version: GOAL_PATH_DELTA_SCHEMA_VERSION,
        outcome: autonomousReplan ? "replan" : "continue", prior_assumption: "Viable route.",
        observed_reality: "Evidence supports the route.", retained: ["Route"],
        evidence_refs: ["evidence:verified-result"],
      },
    },
    authoring_hint: "Adapt the example to observed evidence; use public-safe IDs in evidence_refs and keep raw paths with artifacts. " +
      "Follow the live contract and total limit. Use retain:todo_<id> for verified acceptance Todos, including deferred work. " +
      "Valid verbs: activate/create/reopen/resume/retain; IDs require authoring/readback. " +
      "These plans grant no Todo mutation, claim, or execution authority. " +
      "CLI writeback: --agent-vision-json <file>; JSON replaces the complete packet. " +
      (autonomousReplan
        ? "Existing Vision: minimal_example shows syntax. Use the current Agent's complete packet and full vision_patch; " +
          "read canonical status/history if unavailable. Never infer intent from summaries. " +
          "Review edits, supply a fresh path_delta, and keep the current state and other fields. " +
          "path_delta.retained text does not merge omitted fields. "
        : "") +
      "checkpoint-context is only for recovery after the original committed Turn writeback; " +
      "follow its returned same-Turn recovery action, not a fresh-turn preflight.",
    total_text_limit: GOAL_VISION_TOTAL_LIMIT,
    unchanged_reason_limit: VISION_UNCHANGED_REASON_LIMIT,
    path_delta: {
      schema_version: GOAL_PATH_DELTA_SCHEMA_VERSION,
      outcomes: [...GOAL_PATH_DELTA_OUTCOMES],
      open_progress_outcomes: [...OUTCOME_CHECKPOINT_CONTINUATION_OUTCOMES],
      required: ["outcome", "prior_assumption", "observed_reality"],
      require_any: ["retained", "changed", "stopped"],
      scalar_limits: {...GOAL_PATH_DELTA_SCALAR_LIMITS},
      list_limits: Object.fromEntries(Object.entries(GOAL_PATH_DELTA_LIST_LIMITS).map(
        ([field, [maxItems, maxChars]]) => [field, {item_type: "string", max_items: maxItems, max_item_chars: maxChars}],
      )),
    },
    rule: "Material closeout: acceptance_summary + evidence-linked path_delta. " +
      "Progress wait: set resume_when and path_delta.reentry_condition; blocked gap allows wait. " +
      (autonomousReplan
        ? AUTONOMOUS_VISION_CHANGE_RULE + " "
        : "Changed mainline: outcome=replan. ") +
      "vision_closed closes a stage, not Goal; no_followup: no scoped work.",
    // Autonomous planning/Stride and settlement-only recovery carry their own
    // decision guidance. Keep this reminder at the ordinary checkpoint entry.
    ...(autonomousReplan ? {} : {
      continuation_review: "For explicitly continuing/optimization objectives, candidate usability alone is not completion: before stop/no_followup, " +
        "weigh acceptance gaps, plausible headroom and feasible next work's full marginal cost against accepted stops in an evidence-linked path_delta; " +
        "continue/replan useful authorized work, preserve Stop, budget/permission limits and genuine waits, " +
        "and never infer completion or invent work/pivots/successors from submission or unused budget alone.",
    }),
  };
}
// Bounded typed fallback declarations survive prepare unchanged so the
// declared direction cannot disappear behind later read-model compaction.
const VISION_FALLBACK_DECLARATION_ENTRY_LIMIT = 4;
const VISION_FALLBACK_DECLARATION_ID_LIMIT = 120;
const VISION_FALLBACK_DECLARATION_FIELDS = [
  "target_todo_id",
  "successor_todo_id",
] as const;
const GOAL_VISION_STATE_ALIASES = new Map(Object.entries(lifecycle.aliases));
// Mirrors loopx/public_safe_text.py. Both runtimes are pinned to the shared
// corpus in tests/fixtures/public_safe_text_corpus.json: ordinary governance
// prose such as "needs owner authorization" must pass, while the header,
// assignment, and quoted-JSON key credential shapes must be rejected.
// Refs #5136, direction 2 adds the second tier: a bare credential word is
// recognized but no longer rejected by this owner, because a checkpoint reason
// that says the bearer token expired describes a credential rather than carrying
// one. The value and assignment arms below are what keep a real credential out.
// The credential-value contract, mirrored from loopx/public_safe_text.py: four
// independent signals, of which this file owns the two connector arms. A label
// plus `:` or `=` carries whatever follows, including when the label is a quoted
// object key (LABELED_CREDENTIAL_ASSIGNMENT below);
// a label reached through a comma, dash, whitespace or copula carries a value only
// when the next token looks assembled -- it holds a digit or a base64-only
// character, or it is a quoted run, or it is an unbroken letter run at or above
// OPAQUE_VALUE_MIN_LENGTH. An ordinary English word beside the label is prose.
export const OPAQUE_VALUE_MIN_LENGTH = 16;
const AUTHORIZATION_CREDENTIAL_SHAPE = /\bAuthorization["']?\s*[:=]/i;
const BASIC_CREDENTIAL_VALUE =
  /[Bb]asic\s+(?=[A-Za-z0-9+/=]*[a-z])(?=[A-Za-z0-9+/=]*[A-Z])[A-Za-z0-9+/=]{16,}/;
// Literals, not `new RegExp` with interpolated parts: the digest guard
// (`tests/control_plane_ts/content_digest_single_owner.test.ts`) requires every
// construction whose pattern it cannot fold to be declared as a second owner of a
// value shape. The tie between the quantifier and OPAQUE_VALUE_MIN_LENGTH is
// asserted in the corpus test instead of built into the pattern here.
export const CONNECTED_CREDENTIAL_VALUE_SHAPE =
  /\b(?!(?:Bearer|token)\s+[1-5][0-9]{2}(?![A-Za-z0-9._~+\/=-]))(?:Bearer|token|password|secret)(?:\s*[,;-]|\s+(?:set\s+to|is|are|was|were|set|to|of|with)\b|\s)\s*(?:(?=[A-Za-z0-9._~+\/=-]*[0-9+\/=])[A-Za-z0-9._~+\/=-]+|[A-Za-z]{16,})/i;
export const QUOTED_CREDENTIAL_VALUE_SHAPE =
  /\b(?:Bearer|token|password|secret)(?:\s*[,;-]|\s+(?:set\s+to|is|are|was|were|set|to|of|with)\b|\s)\s*["'][^"'\n]+["']/i;
const LABELED_CREDENTIAL_ASSIGNMENT = /\b(?:Bearer|token|password|secret)["']?\s*[:=]/i;
// Ported from the Python owner's two in-policy shape detectors, so one corpus
// yields one verdict in both runtimes (Refs #5136, direction 4). The third
// Python detector -- a raw remote location -- is deliberately not ported: it is
// outside the internal-state policy, and the per-face URL decision is the
// caller-migration work still open in #5136.
const SECRET_LIKE_SHAPE = new RegExp("(?:\\bbearer\\s+[a-z0-9._~+/=-]{16,}|(?<![a-z0-9+.-])(?:(?:(?<=\\w)[a-z][a-z0-9]*|[0-9][a-z0-9]*)?[+.-]+(?:[0-9][a-z0-9]*[+.-]+)*)?\\b[a-z][a-z0-9+.-]*://[^/\\s:@`'\\\"<>]+:[^/\\s@`'\\\"<>]+@[^\\s`'\\\"<>]*|\\b(?:(?:aws[_-]?)?secret[_-]?access[_-]?key|(?:access|api|secret)[_-]?key)[\\\"']?\\s*[=:]\\s*[\\\"']?[^\\s`'\\\"<>]+|\\b(?:ak|sk)[\\\"']?\\s*[=:]\\s*[\\\"']?[^\\s`'\\\"<>]+|(?<![a-z0-9_])(?:ak|sk)[-_=:][a-z0-9_=-]{10,}|\\bgh[pousr]_[a-z0-9]{16,}\\b|\\bgithub_pat_[a-z0-9_]{20,}|\\b(?:akia|asia)[a-z0-9]{16}\\b|\\bxox[baprs]-[a-z0-9-]{10,}|\\baiza[a-z0-9_-]{20,}|\\b(?:sk|rk)_(?:live|test)_[a-z0-9]{12,}|\\bsk-(?:proj|svcacct|admin)-[a-z0-9_-]{20,}|\\bsk-ant-[a-z0-9_-]{20,}|\\bnpm_[a-z0-9]{20,}|\\bpypi-[a-z0-9_-]{20,}|\\beyj[a-z0-9_-]{10,}\\.[a-z0-9_-]{10,}\\.[a-z0-9_-]{10,}\\b|\\b(?:access|refresh)[_-]?token[\\\"']?\\s*[=:]\\s*[\\\"']?[^\\s`'\\\"<>]{12,}|\\b(?:password|secret)[\\\"']?\\s*[=:]\\s*[\\\"']?[^\\s`'\\\"<>]{12,}|-{3,}\\s*BEGIN (?:[A-Z]+ )?PRIVATE KEY[\\s\\S]*?(?:-{3,}\\s*END (?:[A-Z]+ )?PRIVATE KEY-{3,}|$)|\\btoken[\\\"']?\\s*[=:]\\s*[\\\"']?[^\\s`'\\\"<>]{12,})", "i");
const LOCAL_PATH_SHAPE = new RegExp("(?<![:/A-Za-z0-9])(?:/{1,}(?:Users|home|Volumes|private|tmp|var|etc|opt|srv|mnt|root|data|workspace|workspaces)/(?:[^\\s`'\\\"<>]+)?|[A-Za-z]:[\\\\/](?:[^\\s`'\\\"<>]+)?|\\\\\\\\[A-Za-z0-9_.-]+\\\\[^\\s`'\\\"<>]+)", "i");
const HTTP_URL_SURFACE = /\bhttps?:\/\/[^\s`'"<>]+/giu;
const maskHttpUrlPaths = (value: string): string =>
  value.replace(HTTP_URL_SURFACE, match => " ".repeat(match.length));
export function publicSafeCompactText(value: unknown, limit = 220): string | null {
  if (!pythonTruthyJsonValue(value)) return null;
  const raw = typeof value === "string" ? value : pythonJsonRepr(value);
  const compact = compactPythonWhitespace(raw);
  if (!compact) return null;
  const chars = Array.from(compact);
  const text = chars.length <= limit
    ? compact
    : `${chars.slice(0, Math.max(0, limit - 1)).join("").replace(/[\s\u0085\u001c-\u001f]+$/u, "")}…`;
  if (!text) return null;
  if (LOCAL_PATH_SHAPE.test(maskHttpUrlPaths(text)) || SECRET_LIKE_SHAPE.test(text)) {
    return null;
  }
  return text;
}
export const CREDENTIAL_WORD_PATTERNS: RegExp[] = [/\bBearer\b/i, /\bpassword\b/i, /\bsecret\b/i];
const HOME_DIRECTORY_TEXT_PATTERN = /\/Users\//;
export const PRIVATE_TEXT_PATTERNS: RegExp[] = [
  HOME_DIRECTORY_TEXT_PATTERN,
  /\/ext[_]data\//, // Preserve the matcher without matching its own policy source.
  /lark[o]ffice/i, // Equivalent matcher avoids matching its own policy source.
  /docs\.internal/i,
  /\bt-20\d{12}-[a-z0-9]+\b/,
  CONNECTED_CREDENTIAL_VALUE_SHAPE,
  QUOTED_CREDENTIAL_VALUE_SHAPE,
  AUTHORIZATION_CREDENTIAL_SHAPE,
  BASIC_CREDENTIAL_VALUE,
  LABELED_CREDENTIAL_ASSIGNMENT,
  ...CREDENTIAL_WORD_PATTERNS,
];
// This owner validates LoopX's own state, so it rejects every arm except the
// words. The full PRIVATE_TEXT_PATTERNS list stays the publication-tier mirror of
// the Python owner's ALL_CATEGORIES, and the corpus test asserts the two lists
// differ by exactly these three arms so the tiers cannot drift apart silently.
export const INTERNAL_STATE_SHAPE_PATTERNS: RegExp[] = [SECRET_LIKE_SHAPE, LOCAL_PATH_SHAPE];
export const INTERNAL_STATE_PRIVATE_TEXT_PATTERNS: RegExp[] = [
  ...PRIVATE_TEXT_PATTERNS.filter((pattern) => !CREDENTIAL_WORD_PATTERNS.includes(pattern)),
  ...INTERNAL_STATE_SHAPE_PATTERNS,
];

interface VisionRefreshPrepareRequest {
  phase: "prepare";
  goal_id: string;
  agent_id: string | null;
  agent_vision_packet: JsonObject;
  existing_agent_vision: JsonObject | null;
  merge_patch: boolean;
  require_path_delta_for_durable_change: boolean;
}

interface VisionRefreshFinalizeRequest {
  phase: "finalize";
  agent_id: string | null;
  agent_vision: JsonObject | null;
  existing_agent_vision: JsonObject | null;
  vision_unchanged_reason: string | null;
  delivery_outcome: DeliveryOutcome | null;
  active_state_next_action_would_update: boolean;
  delivery_boundary: DeliveryBoundary;
  todo_id: string | null;
  completion_todo_id: string | null;
  autonomous_replan_recorded: boolean;
  blocked_retry: JsonObject | null;
}

export type VisionCheckpointDecision =
  | "patched"
  | "unchanged_with_reason"
  | "missing_required"
  | "not_required";

interface ExistingVisionContinuityBasis extends JsonObject {
  kind: "existing_vision_unchanged";
  vision_generated_at: string;
}

function requiredObject(value: unknown, label: string): JsonObject {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    throw new EffectRuntimeRequestError(`${label} must be an object`);
  }
  return value as JsonObject;
}

function optionalObject(value: unknown, label: string): JsonObject | null {
  if (value === null || value === undefined) return null;
  return requiredObject(value, label);
}

function optionalString(value: unknown, label: string): string | null {
  if (value === null || value === undefined || value === "") return null;
  if (typeof value !== "string" || !value.trim()) {
    throw new EffectRuntimeRequestError(`${label} must be a non-empty string or null`);
  }
  return value.trim();
}

function requiredBoolean(value: unknown, label: string): boolean {
  if (typeof value !== "boolean") {
    throw new EffectRuntimeRequestError(`${label} must be a boolean`);
  }
  return value;
}

function requiredString(value: unknown, label: string): string {
  const decoded = optionalString(value, label);
  if (decoded === null) {
    throw new EffectRuntimeRequestError(`${label} must be a non-empty string`);
  }
  return decoded;
}

// v0 accepted JSON values through Python's str(value or ""). Preserve that
// compatibility while the existing protocol remains versioned as v0.
function pythonStringLiteral(value: string): string {
  const doubleQuoted = JSON.stringify(value);
  if (value.includes("'") && !value.includes('"')) return doubleQuoted;
  const content = doubleQuoted
    .slice(1, -1)
    .replaceAll('\\"', '"')
    .replaceAll("'", "\\'")
    .replaceAll("\\b", "\\x08")
    .replaceAll("\\f", "\\x0c");
  return `'${content}'`;
}

function pythonJsonRepr(value: unknown): string {
  if (value === null || value === undefined) return "None";
  if (typeof value === "string") return pythonStringLiteral(value);
  if (typeof value === "boolean") return value ? "True" : "False";
  if (typeof value === "number") return String(value);
  if (Array.isArray(value)) {
    return `[${value.map(pythonJsonRepr).join(", ")}]`;
  }
  if (typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>).map(
      ([key, item]) => `${pythonStringLiteral(key)}: ${pythonJsonRepr(item)}`,
    );
    return `{${entries.join(", ")}}`;
  }
  return String(value);
}

function pythonTruthyJsonValue(value: unknown): boolean {
  if (value === null || value === undefined || value === false || value === "") {
    return false;
  }
  if (typeof value === "number") return value !== 0 && !Number.isNaN(value);
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "object") return Object.keys(value).length > 0;
  return true;
}

function compactText(value: unknown): string {
  const compatible = pythonTruthyJsonValue(value) ? pythonJsonRepr(value) : "";
  const text = typeof value === "string" ? value : compatible;
  return text.trim().split(/\s+/).filter(Boolean).join(" ");
}

function publicSafeTextGuidance(label: string): string {
  const normalized = label.toLowerCase().replaceAll("-", "_");
  if (normalized.includes("next_action") || normalized.includes("recommended_action")) {
    return "this field is usually local-control state; use validate_local_control_text for private project routing, or a public-safe alias only on exported surfaces";
  }
  if (normalized.includes("todo")) {
    return "use a compact public-safe todo alias or summary here; keep raw local paths, private URLs, task bodies, and logs in evidence/private payloads";
  }
  if (normalized.includes("evidence")) {
    return "use a compact public-safe evidence pointer here; keep raw logs, local paths, and private URLs in private payloads";
  }
  return "use a public-safe summary or alias here; keep raw local paths, private URLs, and raw evidence in private payloads";
}

function validatePublicSafeText(label: string, value: string): void {
  for (const pattern of INTERNAL_STATE_PRIVATE_TEXT_PATTERNS) {
    // The local-path arms read the URL-masked text: an ordinary http(s) link
    // may legitimately carry a /Users/ or /home/ segment, which is URL syntax
    // rather than a home-directory reference. Publication-tier callers keep
    // reading the raw value.
    const candidate =
      pattern === LOCAL_PATH_SHAPE || pattern === HOME_DIRECTORY_TEXT_PATTERN
        ? maskHttpUrlPaths(value)
        : value;
    if (pattern.test(candidate)) {
      throw new EffectRuntimeRequestError(
        `${label} contains a private-looking value; ${publicSafeTextGuidance(label)}`,
      );
    }
  }
}

function suggestedCompactText(text: string, limit: number): string {
  if (text.length <= limit) return text;
  if (limit <= 3) return text.slice(0, limit);
  return `${text.slice(0, limit - 3).trimEnd()}...`;
}

function visionBudgetError(
  field: string,
  used: number,
  limit: number,
  suggestion: string | null = null,
): EffectRuntimeRequestError {
  let message = `${GOAL_VISION_BUDGET_ERROR}: ${field} uses ${used} chars; limit is ${limit}`;
  message += suggestion === null
    ? "; shorten one or more vision fields before retrying"
    : `; suggested compact value: ${JSON.stringify(suggestion)}`;
  return new EffectRuntimeRequestError(message, GOAL_VISION_BUDGET_ERROR);
}

// Only prepare collects recoverable budget failures. Other normalizer callers
// retain fail-fast behavior, and malformed/private input still rejects directly.
class VisionBudgetDiagnostics {
  private failures: {error: EffectRuntimeRequestError; summary: string}[] = [];
  completeUsage = true;

  add(error: EffectRuntimeRequestError, summary = error.message): void {
    this.failures.push({error, summary});
  }

  items<T>(field: string, items: T[], limit: number): T[] | null {
    if (items.length <= limit) return items;
    this.add(new EffectRuntimeRequestError(`${field} has ${items.length} items; limit is ${limit}`));
    this.completeUsage = false;
    // Preserve count-before-content rejection, without traversing unbounded
    // input. finish() rejects before a diagnostic-only placeholder is used.
    return null;
  }

  finish(): void {
    const [first, ...rest] = this.failures;
    if (!first) return;
    if (!rest.length) throw first.error;
    throw new EffectRuntimeRequestError(first.error.message, first.error.code,
      rest.map(item => item.summary));
  }
}

function boundedPublicText(field: string, value: unknown, limit: number,
  diagnostics?: VisionBudgetDiagnostics): string {
  const text = compactText(value);
  validatePublicSafeText(`agent_vision.${field}`, text);
  if (text.length > limit) {
    const error = visionBudgetError(
      field,
      text.length,
      limit,
      suggestedCompactText(
        text,
        Math.min(limit, VISION_BUDGET_SUGGESTION_LIMIT),
      ),
    );
    if (!diagnostics) throw error;
    diagnostics.add(error, `${field} uses ${text.length} chars; limit is ${limit}`);
  }
  return text;
}

function packetText(
  packet: JsonObject,
  field: string,
  limit: number,
  diagnostics?: VisionBudgetDiagnostics,
): string | null {
  const value = packet[field];
  if (value === null || value === undefined) return null;
  return boundedPublicText(field, value, limit, diagnostics) || null;
}

function normalizeGoalVisionState(value: unknown): string {
  const state = compactText(value || lifecycle.default_state)
    .toLowerCase()
    .replaceAll("-", "_");
  if (!/^[a-z][a-z0-9_]{0,79}$/.test(state)) {
    throw new EffectRuntimeRequestError(
      "agent_vision.state must be a lower snake_case lifecycle token such as vision_patch_proposed or vision_closed",
    );
  }
  return GOAL_VISION_STATE_ALIASES.get(state) ?? state;
}

/** The existing lifecycle vocabulary is shared with the Python read model. */
export function goalVisionStateIsClosed(value: unknown): boolean {
  try { return lifecycle.closed_states.includes(normalizeGoalVisionState(value)); }
  catch { return false; }
}

export function goalVisionStateIsOpen(value: unknown): boolean {
  try { return !lifecycle.closed_states.includes(normalizeGoalVisionState(value)); }
  catch { return false; }
}

/** Return whether the state closes one stage but not the active goal lane. */
export function goalVisionStateRequiresSuccessor(value: unknown): boolean {
  try { return normalizeGoalVisionState(value) === "vision_closed"; }
  catch { return false; }
}

/** Qualify an open Todo's evidence checkpoint without accepting its deliverable.
 * Write-time callers supply the admitted identity and prepared Vision; spend
 * callers first verify the exact durable receipt. Terminal validation remains
 * with Todo completion. An unchanged reason alone is not new decision evidence. */
export function qualifiesOpenTodoSemanticCheckpoint(value: unknown, identity: SettlementIdentity): boolean {
  const run = jsonObject(value), checkpoint = jsonObject(run?.vision_checkpoint);
  const persisted = jsonObject(run?.settlement_identity), vision = jsonObject(run?.agent_vision);
  if (!isAcceptedProgressWriteback(run, identity) || run?.completion_todo_id != null ||
      checkpoint?.delivery_boundary !== "semantic_closeout" || checkpoint.required !== true ||
      checkpoint.decision !== "patched" || !persisted ||
      Object.entries(settlementIdentityPayload(identity)).some(([key, value]) => persisted[key] !== value) ||
      vision?.schema_version !== "goal_vision_replan_contract_v0" ||
      // Compact run history omits this redundant Goal field; the exact run
      // and settlement identity above still bind it. Present conflicts fail.
      (vision.goal_id != null && vision.goal_id !== identity.goal_id) ||
      vision.agent_id !== identity.agent_id || typeof vision.state !== "string" || !vision.state.trim() ||
      !goalVisionStateIsOpen(vision.state)) return false;
  const acceptance = jsonObject(vision.vision_patch)?.acceptance_summary;
  let path;
  try { [path] = normalizeGoalPathDelta(vision.path_delta); } catch { return false; }
  return typeof acceptance === "string" && !!acceptance.trim() && !!path &&
    (path.outcome === "continue" || path.outcome === "no_change") &&
    Array.isArray(path.evidence_refs) && path.evidence_refs.length > 0;
}

function normalizeAdvancementPolicy(value: unknown): string {
  const candidate = compactText(value).toLowerCase().replaceAll("-", "_");
  if (!GOAL_VISION_ADVANCEMENT_POLICIES.some(policy => policy === candidate)) {
    throw new EffectRuntimeRequestError(
      "agent_vision.advancement_policy must be one of: as_needed, repeat_until_closed",
    );
  }
  return candidate;
}

// Reuse the same authoring rule when an optional capability references this
// explicit packet; callers never recreate its validation or state vocabulary.
export function normalizeGoalPathDeltaOutcome(value: unknown): string {
  const outcome = compactText(value).toLowerCase().replaceAll("-", "_");
  if (!(GOAL_PATH_DELTA_OUTCOMES as readonly string[]).includes(outcome)) {
    throw new EffectRuntimeRequestError(
      `agent_vision.path_delta.outcome must be one of: ${GOAL_PATH_DELTA_OUTCOMES.join(", ")}`,
    );
  }
  return outcome;
}

export function normalizeGoalPathDelta(
  value: unknown,
  diagnostics?: VisionBudgetDiagnostics,
): [JsonObject | null, Record<string, number>] {
  if (value === null || value === undefined) return [null, {}];
  const source = requiredObject(value, "agent_vision.path_delta");
  if (source.schema_version !== undefined && source.schema_version !== GOAL_PATH_DELTA_SCHEMA_VERSION) {
    throw new EffectRuntimeRequestError(
      `agent_vision.path_delta.schema_version must be ${GOAL_PATH_DELTA_SCHEMA_VERSION}`,
    );
  }
  const outcome = normalizeGoalPathDeltaOutcome(source.outcome);

  const normalized: JsonObject = {
    schema_version: GOAL_PATH_DELTA_SCHEMA_VERSION,
    outcome,
  };
  const fieldUsage: Record<string, number> = {
    "path_delta.outcome": outcome.length,
  };
  for (const [field, limit] of Object.entries(GOAL_PATH_DELTA_SCALAR_LIMITS)) {
    const rawValue = source[field];
    if (rawValue === null || rawValue === undefined) continue;
    const text = boundedPublicText(`path_delta.${field}`, rawValue, limit, diagnostics);
    if (!text) continue;
    normalized[field] = text;
    fieldUsage[`path_delta.${field}`] = text.length;
  }

  for (const [field, limits] of Object.entries(GOAL_PATH_DELTA_LIST_LIMITS)) {
    const rawItems = source[field];
    if (rawItems === null || rawItems === undefined) continue;
    if (!Array.isArray(rawItems)) {
      throw new EffectRuntimeRequestError(
        `agent_vision.path_delta.${field} must be a JSON array`,
      );
    }
    const [maxItems, itemLimit] = limits;
    if (rawItems.length > maxItems && !diagnostics) {
      throw new EffectRuntimeRequestError(
        `agent_vision.path_delta.${field} has ${rawItems.length} items; limit is ${maxItems}`,
      );
    }
    const items: string[] = [];
    const checkedItems = diagnostics ? diagnostics.items(`agent_vision.path_delta.${field}`, rawItems, maxItems) : rawItems;
    if (checkedItems === null) {
      normalized[field] = [];
      continue;
    }
    checkedItems.forEach((item, index) => {
      const text = boundedPublicText(
        `path_delta.${field}[${index}]`,
        item,
        itemLimit,
        diagnostics,
      );
      if (!text) return;
      items.push(text);
      fieldUsage[`path_delta.${field}[${index}]`] = text.length;
    });
    if (items.length > 0) normalized[field] = items;
  }

  if (!("prior_assumption" in normalized) || !("observed_reality" in normalized)) {
    throw new EffectRuntimeRequestError(
      "agent_vision.path_delta requires prior_assumption and observed_reality",
    );
  }
  if (!["retained", "changed", "stopped"].some((field) => normalized[field])) {
    throw new EffectRuntimeRequestError(
      "agent_vision.path_delta requires at least one retained, changed, or stopped item",
    );
  }
  return [normalized, fieldUsage];
}

function normalizeFallbackDeclarations(
  value: unknown,
  diagnostics?: VisionBudgetDiagnostics,
): [JsonObject[], Record<string, number>] | null {
  if (value === null || value === undefined) return null;
  if (!Array.isArray(value)) {
    throw new EffectRuntimeRequestError(
      "agent_vision.fallback_declarations must be a JSON array",
    );
  }
  if (value.length === 0) return null;
  if (value.length > VISION_FALLBACK_DECLARATION_ENTRY_LIMIT && !diagnostics) {
    throw new EffectRuntimeRequestError(
      `agent_vision.fallback_declarations has ${value.length} items; limit is ${VISION_FALLBACK_DECLARATION_ENTRY_LIMIT}`,
    );
  }
  const declarations: JsonObject[] = [];
  const seenIds = new Set<string>();
  const fieldUsage: Record<string, number> = {};
  const checkedItems = diagnostics ? diagnostics.items("agent_vision.fallback_declarations", value,
    VISION_FALLBACK_DECLARATION_ENTRY_LIMIT) : value;
  if (checkedItems === null) return [[], {}];
  checkedItems.forEach((raw, index) => {
    const entry = requiredObject(
      raw,
      `agent_vision.fallback_declarations[${index}]`,
    );
    const declarationId = boundedPublicText(
      `fallback_declarations[${index}].declaration_id`,
      entry.declaration_id ?? null,
      VISION_FALLBACK_DECLARATION_ID_LIMIT,
      diagnostics,
    );
    if (!declarationId) {
      throw new EffectRuntimeRequestError(
        `agent_vision.fallback_declarations[${index}] requires a non-empty declaration_id`,
      );
    }
    if (seenIds.has(declarationId)) {
      throw new EffectRuntimeRequestError(
        `agent_vision.fallback_declarations repeats declaration_id ${JSON.stringify(declarationId)}`,
      );
    }
    seenIds.add(declarationId);
    const declaration: JsonObject = { declaration_id: declarationId };
    fieldUsage[`fallback_declarations[${index}].declaration_id`] =
      declarationId.length;
    for (const field of VISION_FALLBACK_DECLARATION_FIELDS) {
      const text = boundedPublicText(
        `fallback_declarations[${index}].${field}`,
        entry[field],
        VISION_FALLBACK_DECLARATION_ID_LIMIT,
        diagnostics,
      );
      if (!text) continue;
      declaration[field] = text;
      fieldUsage[`fallback_declarations[${index}].${field}`] = text.length;
    }
    declarations.push(declaration);
  });
  return [declarations, fieldUsage];
}

function decodePrepareRequest(request: JsonObject): VisionRefreshPrepareRequest {
  return {
    phase: "prepare",
    goal_id: requiredString(request.goal_id, "goal_id"),
    agent_id: optionalString(request.agent_id, "agent_id"),
    agent_vision_packet: requiredObject(
      request.agent_vision_packet,
      "agent_vision_packet",
    ),
    existing_agent_vision: optionalObject(
      request.existing_agent_vision,
      "existing_agent_vision",
    ),
    merge_patch: requiredBoolean(request.merge_patch, "merge_patch"),
    require_path_delta_for_durable_change: requiredBoolean(
      request.require_path_delta_for_durable_change,
      "require_path_delta_for_durable_change",
    ),
  };
}

function prepareVisionRefresh(request: VisionRefreshPrepareRequest): JsonObject {
  const packet = request.agent_vision_packet;
  // Validate authoring before merge/compaction can silently discard a declared
  // protocol. Ordinary extension metadata is not classified by overlapping keys.
  for (const [container, prefix] of [[packet, "agent_vision"], [packet.vision_patch, "agent_vision.vision_patch"]] as const) {
    if (typeof container !== "object" || container === null || Array.isArray(container)) continue;
    for (const [field, value] of Object.entries(container)) {
      if (prefix === "agent_vision" && field === "path_delta") continue;
      if (prefix === "agent_vision" && field === "stride_decision") continue;
      if (field === STRIDE_DECISION_SCHEMA || field === COMPACT_STRIDE_DECISION_SCHEMA || field === RECORDED_STRIDE_SCHEMA ||
          (prefix === "agent_vision.vision_patch" && field === "stride_decision") ||
          (typeof value === "object" && value !== null && !Array.isArray(value) &&
           [STRIDE_DECISION_SCHEMA, COMPACT_STRIDE_DECISION_SCHEMA, RECORDED_STRIDE_SCHEMA].includes(String((value as JsonObject).schema_version)))) {
        throw new EffectRuntimeRequestError(`${prefix}.${field} must be supplied as agent_vision.stride_decision`);
      }
      if (field === GOAL_PATH_DELTA_SCHEMA_VERSION ||
          (prefix === "agent_vision.vision_patch" && field === "path_delta") ||
          (typeof value === "object" && value !== null && !Array.isArray(value) &&
           (value as JsonObject).schema_version === GOAL_PATH_DELTA_SCHEMA_VERSION)) {
        throw new EffectRuntimeRequestError(
          `${prefix}.${field} must be supplied as agent_vision.path_delta; ${GOAL_PATH_DELTA_SCHEMA_VERSION} is the schema_version, not the enclosing field`,
        );
      }
    }
  }
  const existing = request.existing_agent_vision ?? {};
  const updatePacket: JsonObject = { ...packet };
  if (request.merge_patch && Object.keys(existing).length > 0) {
    const existingPatch = typeof existing.vision_patch === "object" &&
        existing.vision_patch !== null && !Array.isArray(existing.vision_patch)
      ? existing.vision_patch as JsonObject
      : {};
    const incomingPatch = typeof packet.vision_patch === "object" &&
        packet.vision_patch !== null && !Array.isArray(packet.vision_patch)
      ? packet.vision_patch as JsonObject
      : packet;
    updatePacket.vision_patch = { ...existingPatch, ...incomingPatch };
    if (!compactText(packet.state)) updatePacket.state = existing.state;
  }

  const source = typeof updatePacket.vision_patch === "object" &&
      updatePacket.vision_patch !== null && !Array.isArray(updatePacket.vision_patch)
    ? updatePacket.vision_patch as JsonObject
    : updatePacket;
  const packetGoalId = compactText(updatePacket.goal_id);
  if (packetGoalId && packetGoalId !== request.goal_id) {
    throw new EffectRuntimeRequestError(
      `agent_vision goal_id ${JSON.stringify(packetGoalId)} does not match ${JSON.stringify(request.goal_id)}`,
    );
  }
  const packetAgentId = compactText(updatePacket.agent_id);
  if (request.agent_id !== null && packetAgentId && packetAgentId !== request.agent_id) {
    throw new EffectRuntimeRequestError(
      `agent_vision agent_id ${JSON.stringify(packetAgentId)} does not match ${JSON.stringify(request.agent_id)}`,
    );
  }
  const resolvedAgentId = request.agent_id ?? (packetAgentId || null);
  if (resolvedAgentId === null) {
    throw new EffectRuntimeRequestError(
      "agent_vision requires agent_id from packet or --agent-id",
    );
  }
  validatePublicSafeText("agent_vision.agent_id", resolvedAgentId);

  const visionPatch: JsonObject = {};
  const fieldUsage: Record<string, number> = {};
  const diagnostics = new VisionBudgetDiagnostics();
  for (const [field, limit] of Object.entries(GOAL_VISION_FIELD_LIMITS)) {
    let text = packetText(source, field, limit, diagnostics);
    if (text === null) continue;
    // An over-budget enum already has its original field-level rejection.
    // Decoding that same invalid value must not replace it with invalid_request;
    // unrelated structural/privacy checks below still run normally.
    if (field === "advancement_policy" && text.length <= limit) text = normalizeAdvancementPolicy(text);
    visionPatch[field] = text;
    fieldUsage[field] = text.length;
  }
  if (Object.keys(visionPatch).length === 0) {
    throw new EffectRuntimeRequestError(
      "agent_vision must include at least one bounded vision field",
    );
  }

  const [pathDelta, pathDeltaUsage] = normalizeGoalPathDelta(updatePacket.path_delta, diagnostics);
  const visionUsage = Object.values(fieldUsage).reduce((total, used) => total + used, 0);
  Object.assign(fieldUsage, pathDeltaUsage);
  const [strideDecision, strideUsage] = normalizeStrideDecision(updatePacket.stride_decision,
    (field, value, limit) => boundedPublicText(field, value, limit, diagnostics));
  // The live stride strategy always admits a supported terminal stop path.
  const allowedStridePaths = ["continue", "no_change", "replan", "stop"];
  // An oversized list has not supplied a validated evidence set yet; report its
  // count first rather than diagnosing the temporary placeholder as missing.
  if (diagnostics.completeUsage && strideDecision && (!pathDelta || !allowedStridePaths.includes(String(pathDelta.outcome)) ||
      !Array.isArray(pathDelta.evidence_refs) || !pathDelta.evidence_refs.length)) {
    throw new EffectRuntimeRequestError("stride_decision requires an evidence-linked path decision");
  }
  const review = periodicReviewChoice(updatePacket.periodic_review);
  if (review) {
    for (const [name, value] of Object.entries(review)) {
      strideUsage[`periodic_review.${name}`] = String(value).length;
    }
  }
  Object.assign(fieldUsage, strideUsage);
  const [fallbackDeclarations, fallbackUsage] = normalizeFallbackDeclarations(
    updatePacket.fallback_declarations,
    diagnostics,
  ) ?? [null, {}];
  Object.assign(fieldUsage, fallbackUsage);
  const totalUsage = Object.values(fieldUsage).reduce((total, used) => total + used, 0);
  if (diagnostics.completeUsage && totalUsage > GOAL_VISION_TOTAL_LIMIT) {
    const sections = {vision_patch: visionUsage, path_delta: pathDeltaUsage,
      stride_decision: strideUsage, fallback_declarations: fallbackUsage};
    const usage = Object.entries(sections).map(([name, fields]) => name + "=" +
      (typeof fields === "number" ? fields : Object.values(fields).reduce((total, used) => total + used, 0))).join(", ");
    diagnostics.add(new EffectRuntimeRequestError(`${GOAL_VISION_BUDGET_ERROR}: total_agent_vision uses ${totalUsage} chars; ` +
      `limit is ${GOAL_VISION_TOTAL_LIMIT}; usage: ${usage}; shorten counted text`, GOAL_VISION_BUDGET_ERROR));
  }

  const todoDelta: string[] = [];
  if (Array.isArray(updatePacket.todo_delta)) {
    for (const item of updatePacket.todo_delta.slice(0, VISION_TODO_DELTA_ENTRY_LIMIT)) {
      const text = boundedPublicText("todo_delta", item, VISION_TODO_DELTA_TEXT_LIMIT, diagnostics);
      if (text) todoDelta.push(text);
    }
  }
  diagnostics.finish();
  const rawValidation = typeof updatePacket.validation === "object" &&
      updatePacket.validation !== null && !Array.isArray(updatePacket.validation)
    ? updatePacket.validation as JsonObject
    : {};
  const validation: JsonObject = {
    ...rawValidation,
    budget_checked: true,
    budget_status: "ok",
    write_correctness_checked: Boolean(rawValidation.write_correctness_checked),
  };

  const fieldLimits: JsonObject = {
    ...GOAL_VISION_FIELD_LIMITS,
    "path_delta.outcome": 32,
  };
  for (const [field, limit] of Object.entries(GOAL_PATH_DELTA_SCALAR_LIMITS)) {
    fieldLimits[`path_delta.${field}`] = limit;
  }
  for (const [field, [, itemLimit]] of Object.entries(GOAL_PATH_DELTA_LIST_LIMITS)) {
    fieldLimits[`path_delta.${field}[]`] = itemLimit;
  }
  if (strideDecision) {
    for (const [field, limit] of Object.entries(STRIDE_PROBE_LIMITS)) {
      if (Object.hasOwn(strideDecision.next_probe as JsonObject, field)) fieldLimits[`stride_decision.next_probe.${field}`] = limit;
    }
    if (strideDecision.axis_reasons) for (const axis of STRIDE_AXIS_NAMES) fieldLimits[`stride_decision.axis_reasons.${axis}`] = STRIDE_REASON_LIMIT;
    if (strideDecision.schema_version === STRIDE_DECISION_SCHEMA) for (const axis of STRIDE_AXIS_NAMES) {
      fieldLimits[`stride_decision.axes.${axis}.plan`] = STRIDE_PLAN_LIMIT;
      fieldLimits[`stride_decision.axes.${axis}.reason`] = STRIDE_REASON_LIMIT;
    }
    if (strideDecision.schema_version === COMPACT_STRIDE_DECISION_SCHEMA) {
      const axesObj = (strideDecision.axes ?? {}) as JsonObject;
      for (const axis of STRIDE_AXIS_NAMES) {
        if (typeof axesObj[axis] === "string") {
          fieldLimits[`stride_decision.axes.${axis}`] = STRIDE_COMPACT_AXIS_LIMIT;
        } else {
          fieldLimits[`stride_decision.axes.${axis}.plan`] = STRIDE_PLAN_LIMIT;
          fieldLimits[`stride_decision.axes.${axis}.reason`] = STRIDE_REASON_LIMIT;
        }
      }
    }
    if (strideDecision.previous_review) fieldLimits["stride_decision.previous_review.lesson"] = STRIDE_REVIEW_LIMIT;
    if (strideDecision.meta_goal) for (const [field, limit] of Object.entries(STRIDE_META_GOAL_LIMITS)) {
      if (Object.hasOwn(strideDecision.meta_goal as JsonObject, field)) fieldLimits[`stride_decision.meta_goal.${field}`] = limit;
    }
    if (strideDecision.explore_review) fieldLimits["stride_decision.explore_review.reason"] = STRIDE_REVIEW_LIMIT;
  }
  fieldLimits["fallback_declarations"] = VISION_FALLBACK_DECLARATION_ENTRY_LIMIT;
  fieldLimits["fallback_declarations[]"] = VISION_FALLBACK_DECLARATION_ID_LIMIT;

  const agentVision: JsonObject = {
    schema_version: GOAL_VISION_REPLAN_SCHEMA_VERSION,
    goal_id: request.goal_id,
    agent_id: resolvedAgentId,
    state: normalizeGoalVisionState(updatePacket.state),
    vision_patch: visionPatch,
    todo_delta: todoDelta,
    vision_budget: {
      schema_version: "goal_vision_budget_v0",
      status: "ok",
      field_limits: fieldLimits,
      field_usage: fieldUsage,
      total_limit: GOAL_VISION_TOTAL_LIMIT,
      total_usage: totalUsage,
    },
    validation,
  };
  if (pathDelta !== null) agentVision.path_delta = pathDelta;
  if (review) agentVision.periodic_review = review;
  if (strideDecision !== null) agentVision.stride_decision = strideDecision;
  if (fallbackDeclarations !== null) {
    agentVision.fallback_declarations = fallbackDeclarations;
  }

  if (request.require_path_delta_for_durable_change) {
    requireExplicitVisionReplan(existing, agentVision);
  }

  return {
    schema_version: VISION_REFRESH_PREPARED_SCHEMA_VERSION,
    agent_vision: agentVision,
  };
}

function requireExplicitVisionReplan(existing: JsonObject | null, vision: JsonObject | null): void {
  if (!existing || !Object.keys(existing).length || !vision || jsonObject(vision.path_delta)?.outcome === "replan") return;
  const previous = jsonObject(existing.vision_patch);
  const current = jsonObject(vision.vision_patch);
  const changedFields = GOAL_VISION_DURABLE_FIELDS.filter(field => previous?.[field] !== current?.[field]);
  if (changedFields.length) {
    throw new EffectRuntimeRequestError(
      `autonomous agent vision replan changes durable fields ${changedFields.join(", ")}; provide path_delta with schema_version=goal_path_delta_v0 and outcome=replan so the mainline change is explicit`,
    );
  }
}

function existingVisionContinuityBasis(
  vision: JsonObject | null,
): ExistingVisionContinuityBasis | null {
  if (vision === null) return null;
  const generatedAt = vision.generated_at;
  if (typeof generatedAt !== "string" || !generatedAt.trim()) return null;
  return {
    kind: "existing_vision_unchanged",
    vision_generated_at: generatedAt.trim(),
  };
}

function materialOutcomeCheckpointFailures(
  vision: JsonObject,
): string[] {
  let closed = false;
  try {
    closed = lifecycle.closed_states.includes(normalizeGoalVisionState(vision.state));
  } catch {
    // Invalid lifecycle state is not evidence of a closed frontier.
  }
  if (closed) return [];

  const path = optionalObject(vision.path_delta, "agent_vision.path_delta");
  if (path === null) return [];
  const outcome = compactText(path.outcome);
  return (OUTCOME_CHECKPOINT_CONTINUATION_OUTCOMES as readonly string[]).includes(outcome)
    ? []
    : ["path_outcome_valid"];
}

function deliveryBoundary(value: unknown): DeliveryBoundary {
  if (value === null || value === undefined || value === "") {
    return "semantic_closeout";
  }
  if (DELIVERY_BOUNDARIES.some((candidate) => candidate === value)) {
    return value as DeliveryBoundary;
  }
  throw new EffectRuntimeRequestError("delivery_boundary is unsupported");
}

export function normalizeVisionUnchangedReason(value: unknown): string | null {
  const unchanged = compactText(value);
  if (!unchanged) return null;
  validatePublicSafeText("vision_unchanged_reason", unchanged);
  if (unchanged.length > VISION_UNCHANGED_REASON_LIMIT) {
    throw new EffectRuntimeRequestError(
      `vision_unchanged_reason exceeds ${VISION_UNCHANGED_REASON_LIMIT} chars`,
    );
  }
  return unchanged;
}

export function decodeVisionCheckpointRequest(
  value: unknown,
): VisionRefreshFinalizeRequest {
  const request = requiredObject(value, "goal.vision_checkpoint params");
  if (request.schema_version !== VISION_REFRESH_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError("Vision refresh request schema mismatch");
  }
  if (request.phase !== "finalize") {
    throw new EffectRuntimeRequestError("Vision refresh phase is unsupported");
  }
  return {
    phase: "finalize",
    agent_id: optionalString(request.agent_id, "agent_id"),
    agent_vision: optionalObject(request.agent_vision, "agent_vision"),
    existing_agent_vision: optionalObject(
      request.existing_agent_vision,
      "existing_agent_vision",
    ),
    vision_unchanged_reason: normalizeVisionUnchangedReason(
      request.vision_unchanged_reason,
    ),
    delivery_outcome: decodeOptionalDeliveryOutcome(request.delivery_outcome),
    active_state_next_action_would_update: requiredBoolean(
      request.active_state_next_action_would_update,
      "active_state_next_action_would_update",
    ),
    delivery_boundary: deliveryBoundary(request.delivery_boundary),
    todo_id: optionalString(request.todo_id, "todo_id"),
    completion_todo_id: optionalString(
      request.completion_todo_id,
      "completion_todo_id",
    ),
    autonomous_replan_recorded: requiredBoolean(
      request.autonomous_replan_recorded,
      "autonomous_replan_recorded",
    ),
    blocked_retry: optionalObject(request.blocked_retry, "blocked_retry"),
  };
}

function validateInFlightBoundary(request: VisionRefreshFinalizeRequest): void {
  if (request.delivery_boundary !== "in_flight_continuation") return;
  if (request.delivery_outcome !== "outcome_progress") {
    throw new EffectRuntimeRequestError(
      "in_flight_continuation requires delivery_outcome=outcome_progress",
    );
  }
  if (request.agent_id === null || request.todo_id === null) {
    throw new EffectRuntimeRequestError(
      "in_flight_continuation requires an agent-bound Todo settlement",
    );
  }
  if (request.completion_todo_id !== null) {
    throw new EffectRuntimeRequestError(
      "in_flight_continuation conflicts with Todo completion closeout",
    );
  }
  if (request.active_state_next_action_would_update) {
    throw new EffectRuntimeRequestError(
      "in_flight_continuation conflicts with a durable Next Action update",
    );
  }
  if (request.autonomous_replan_recorded) {
    throw new EffectRuntimeRequestError(
      "in_flight_continuation conflicts with autonomous replan writeback",
    );
  }
}

export function buildVisionCheckpoint(value: unknown): JsonObject {
  const envelope = requiredObject(value, "goal.vision_checkpoint params");
  if (envelope.schema_version !== VISION_REFRESH_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError("Vision refresh request schema mismatch");
  }
  if (envelope.phase === "prepare") {
    return prepareVisionRefresh(decodePrepareRequest(envelope));
  }
  const request = decodeVisionCheckpointRequest(value);
  validateInFlightBoundary(request);
  // Combined work is qualified after prepare. The effective review also covers
  // older callers that send a full stride without an explicit periodic choice.
  if (request.autonomous_replan_recorded) {
    requireExplicitVisionReplan(request.existing_agent_vision, request.agent_vision);
  }
  if (request.blocked_retry !== null && (
    request.delivery_outcome !== "outcome_gap" ||
    request.delivery_boundary !== "semantic_closeout" ||
    request.todo_id === null ||
    request.completion_todo_id !== null ||
    !isBoundedBlockedRetry(request.blocked_retry, request.todo_id)
  )) {
    throw new EffectRuntimeRequestError("blocked retry does not bind a typed outcome-gap Todo closeout");
  }
  const triggers: JsonObject[] = [];
  if (
    isMaterialDeliveryOutcome(request.delivery_outcome) &&
    request.delivery_boundary === "semantic_closeout" &&
    request.blocked_retry === null
  ) {
    triggers.push({
      kind: "material_delivery_outcome",
      delivery_outcome: request.delivery_outcome,
    });
  } else if (request.delivery_boundary === "in_flight_continuation") {
    triggers.push({
      kind: "in_flight_continuation",
      todo_id: request.todo_id,
    });
  }
  if (request.active_state_next_action_would_update) {
    triggers.push({ kind: "durable_next_action_update" });
  }

  const unchanged = request.vision_unchanged_reason;
  const requiredTriggers = triggers.filter((trigger) =>
    trigger.kind !== "in_flight_continuation"
  );
  const required = requiredTriggers.length > 0 || unchanged !== null;
  const materialCloseout = request.delivery_outcome !== "outcome_gap" && triggers.some((trigger) =>
    trigger.kind === "material_delivery_outcome"
  );
  const patchedFailures = request.agent_vision !== null && materialCloseout
    ? materialOutcomeCheckpointFailures(
      request.agent_vision,
    )
    : [];
  const unchangedBasis = unchanged !== null
    ? existingVisionContinuityBasis(request.existing_agent_vision)
    : null;
  const unchangedFailures =
    unchanged !== null && request.existing_agent_vision !== null && materialCloseout
      ? materialOutcomeCheckpointFailures(
        request.existing_agent_vision,
      )
      : [];
  let decision: VisionCheckpointDecision;
  let satisfied: boolean;
  let unqualifiedComponents: string[] = [];
  if (request.agent_vision !== null && patchedFailures.length === 0) {
    decision = "patched";
    satisfied = true;
  } else if (unchanged !== null && request.existing_agent_vision !== null && unchangedFailures.length === 0) {
    decision = "unchanged_with_reason";
    satisfied = true;
  } else if (unchanged !== null || required) {
    decision = "missing_required";
    satisfied = false;
    unqualifiedComponents = patchedFailures.length > 0
      ? patchedFailures
      : unchangedFailures;
  } else {
    decision = "not_required";
    satisfied = true;
  }

  const checkpoint: JsonObject = {
    schema_version: VISION_CHECKPOINT_SCHEMA_VERSION,
    agent_id: request.agent_id,
    required,
    satisfied,
    decision,
    triggers,
    delivery_boundary: request.delivery_boundary,
  };
  if (request.agent_vision !== null) {
    checkpoint.agent_vision_state = request.agent_vision.state;
  }
  if (unqualifiedComponents.length > 0) {
    checkpoint.unqualified_components = unqualifiedComponents;
  }
  if (unchanged !== null && request.existing_agent_vision !== null) {
    checkpoint.unchanged_reason = unchanged;
    checkpoint.agent_vision_state = request.existing_agent_vision.state;
    if (unchangedBasis !== null) {
      checkpoint.continuity_basis = unchangedBasis;
    }
  } else if (unchanged !== null) {
    checkpoint.missing_baseline = true;
    checkpoint.rejected_unchanged_reason = unchanged;
  }
  if (!satisfied) {
    checkpoint.required_resolution = ["write_vision_patch"];
    if (request.existing_agent_vision === null) {
      checkpoint.missing_baseline = true;
    } else {
      (checkpoint.required_resolution as string[]).push(
        "record_unchanged_reason",
      );
    }
  }
  return checkpoint;
}
