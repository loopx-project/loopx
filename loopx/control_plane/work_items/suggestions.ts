/** Canonical per-Goal SuggestionProposal queue, suppression store, and unified
 * card + Dreaming decision state machine over AuthorityStore (File/SQLite/PG). */
import {createHash} from "node:crypto";
import {isAbsolute} from "node:path";
import type {JsonObject} from "../effect_program.ts";
import type {AuthorityStore, AuthorityStoreHead} from "../coordination/authority_store.ts";
import {AuthorityStoreProtocolError, canonicalAuthorityObject, canonicalAuthoritySha256} from "../coordination/authority_store_codec.ts";
import {CoordinationCommandReceipt, commandReceiptResult} from "../coordination/command_receipt.ts";
import {indexCoordinationProjection, prepareCoordinationProjectionCommit, validateCoordinationTodoReadModel} from "../coordination/coordination_projection.ts";
import {TODO_DOMAIN_ITEM_SCHEMA} from "../coordination/coordination_state_contract.ts";
import {openLocalAuthorityStoreHandle, localAuthorityOpenFailure} from "../coordination/local_authority_provider.ts";
import {withCanonicalWriter, canonicalAuthorityRouteFailure} from "../coordination/local_authority_write.ts";
import {registryAuthoritySourceCheck, uncheckedAuthoritySource, type AuthoritySourceCheck} from "../coordination/authority_source.ts";
import {planCoordinationTodoCreate} from "../coordination/todo_create.ts";
import {INTERNAL_STATE_PRIVATE_TEXT_PATTERNS} from "../goals/vision_checkpoint.ts";

export const GOAL_SUGGESTION_QUEUE_SCHEMA = "goal_suggestion_queue_v0";
export const GOAL_SUGGESTION_RESULT_SCHEMA = "goal_suggestion_result_v0";
export const GOAL_SUGGESTION_OPERATION_SCHEMA = "goal_suggestion_operation_v0";
export const SUGGESTION_SOURCE_KINDS = ["trajectory_friction", "community", "metric", "oss_teardown", "doc_registry", "acceptance"] as const;
export const SUGGESTION_EVIDENCE_LEVELS = ["verified", "observed", "community", "teardown"] as const;
export const SUGGESTION_TARGET_LAYERS = ["root_cause_fix", "product_capability", "automated_check", "lesson_or_rule"] as const;
export const SUGGESTION_DRAFT_KINDS = ["visual_preview", "artifact_draft", "workflow_change", "hybrid"] as const;
export const SUGGESTION_VISUAL_FORMATS = ["inline_svg_safe", "before_after_spec"] as const;
export const SUGGESTION_STATUSES = ["open", "deferred", "adopted", "dismissed"] as const;
export const SUGGESTION_DECISIONS = ["adopt", "defer", "dismiss", "approve", "reject", "reopen"] as const;
export const MAX_ACTIVE_SUGGESTIONS_PER_GOAL = 5;
const LIMITS = {proposals: 64, suppressions: 128, artifacts: 16, svgBytes: 32768, stateBytes: 256 * 1024};
const ID_PUNCT = new Set(["_", ".", ":", "-"]);
const LOCAL_ROOTS = new Set(["users", "home", "private", "tmp", "volumes", "etc", "opt", "root", "mnt", "srv"]);
const FILE_SCHEME = `${"file"}${":"}${"//"}`;
const SAFE_SVG_TAGS = new Set(["svg", "g", "defs", "lineargradient", "radialgradient", "stop", "clippath", "mask", "pattern", "marker", "symbol", "use", "rect", "circle", "ellipse", "line", "polyline", "polygon", "path", "text", "tspan", "title", "desc"]);
const SAFE_SVG_ATTRS = new Set(["xmlns", "xmlns:xlink", "viewbox", "width", "height", "preserveaspectratio", "id", "class", "role", "aria-label", "aria-hidden", "transform", "opacity", "fill", "fill-opacity", "fill-rule", "stroke", "stroke-width", "stroke-opacity", "stroke-linecap", "stroke-linejoin", "stroke-dasharray", "stroke-dashoffset", "color", "x", "y", "x1", "y1", "x2", "y2", "cx", "cy", "r", "rx", "ry", "d", "points", "dx", "dy", "text-anchor", "dominant-baseline", "alignment-baseline", "font-size", "font-weight", "font-family", "font-style", "letter-spacing", "clip-path", "mask", "marker-start", "marker-mid", "marker-end", "offset", "stop-color", "stop-opacity", "gradientunits", "gradienttransform", "patternunits", "orient", "refx", "refy", "markerwidth", "markerheight", "href", "xlink:href", "style"]);
const SVG_ENTITIES: Record<string, string> = {amp: "&", lt: "<", gt: ">", quot: "\"", apos: "'", colon: ":", tab: "\t", newline: "\n", sol: "/"};

const isAlnum = (c: number): boolean => (c >= 48 && c <= 57) || (c >= 65 && c <= 90) || (c >= 97 && c <= 122);
const isAlpha = (c: number): boolean => (c >= 65 && c <= 90) || (c >= 97 && c <= 122);
const isSvgIdent = (c: number): boolean => isAlnum(c) || c === 45 || c === 58 || c === 95;
const isFragRef = (v: string): boolean => v.startsWith("#") && v.length >= 2 && v.length <= 128 && [...v.slice(1)].every(ch => isSvgIdent(ch.charCodeAt(0)) || ch === ".");
function isSafeId(v: string): boolean {
  if (!v || v.length > 128 || !isAlnum(v.charCodeAt(0))) return false;
  for (let i = 1; i < v.length; i += 1) if (!isAlnum(v.charCodeAt(i)) && !ID_PUNCT.has(v[i]!)) return false;
  return true;
}
function isLocalPathToken(rawTok: string): boolean {
  let s = 0, e = rawTok.length;
  while (s < e && "\"'`([".includes(rawTok[s]!)) s += 1;
  while (e > s && "\"'`]),;:.".includes(rawTok[e - 1]!)) e -= 1;
  let tok = rawTok.slice(s, e);
  const eq = tok.indexOf("=");
  if (eq > 0) tok = tok.slice(eq + 1);
  const low = tok.toLowerCase();
  if ((tok.startsWith("~") && tok.indexOf("/") > 0) || (tok.startsWith("\\\\") && tok.indexOf("\\", 2) > 2)) return true;
  if (low.startsWith(FILE_SCHEME) || (tok.length >= 3 && isAlpha(tok.charCodeAt(0)) && tok[1] === ":" && (tok[2] === "\\" || tok[2] === "/"))) return true;
  if (!low.startsWith("/")) return false;
  const parts = low.slice(1).split("/");
  if (parts.length < 2 || !parts[0]) return false;
  return LOCAL_ROOTS.has(parts[0]) || (parts[0] === "var" && parts[1] === "folders")
    || (parts[0].startsWith("data") && [...parts[0].slice(4)].every(ch => ch >= "0" && ch <= "9"));
}
function splitWs(text: string): string[] {
  const out: string[] = [];
  let cur = "";
  for (let i = 0; i <= text.length; i += 1) {
    const ch = i < text.length ? text[i]! : " ";
    if (" \t\n\r".includes(ch)) { if (cur) { out.push(cur); cur = ""; } } else cur += ch;
  }
  return out;
}
const hasPrivateLocalPath = (text: string): boolean => splitWs(text).some(isLocalPathToken);
function decodeSvgEntities(raw: string): string | null {
  let out = "";
  for (let i = 0; i < raw.length;) {
    if (raw[i] !== "&") { out += raw[i]!; i += 1; continue; }
    let end = i + 1;
    while (end < raw.length && end - i <= 12 && raw[end] !== ";" && raw[end] !== "&" && raw.charCodeAt(end) > 32) end += 1;
    const tok = raw.slice(i + 1, end), next = raw[end] === ";" ? end + 1 : end;
    if (!tok) return null;
    if (tok.startsWith("#")) {
      const hex = tok[1] === "x" || tok[1] === "X", digits = hex ? tok.slice(2) : tok.slice(1);
      if (!digits || digits.length > 6) return null;
      let cp = 0;
      for (let j = 0; j < digits.length; j += 1) {
        const c = digits.charCodeAt(j), d = c >= 48 && c <= 57 ? c - 48 : hex && c >= 65 && c <= 70 ? c - 55 : hex && c >= 97 && c <= 102 ? c - 87 : -1;
        if (d < 0) return null;
        cp = cp * (hex ? 16 : 10) + d;
      }
      if (cp <= 0 || cp > 0x10ffff) return null;
      out += String.fromCodePoint(cp); i = next; continue;
    }
    const mapped = SVG_ENTITIES[tok.toLowerCase()];
    if (!mapped) return null;
    out += mapped; i = next;
  }
  return out;
}
function isSafeSvgAttr(attr: string, rawVal: string): boolean {
  const dec = decodeSvgEntities(rawVal);
  if (dec === null || hasPrivateLocalPath(dec)) return false;
  const val = dec.trim();
  if (attr === "xmlns") return val === "http://www.w3.org/2000/svg";
  if (attr === "xmlns:xlink") return val === "http://www.w3.org/1999/xlink";
  if (attr === "href" || attr === "xlink:href") return isFragRef(val);
  let cmp = "";
  for (let i = 0; i < val.length; i += 1) if (val.charCodeAt(i) > 32) cmp += val[i]!.toLowerCase();
  if (["\\", "<", ">", "javascript:", "vbscript:", "data:", "file:", "http://", "https://", "//", "@import", "expression("].some(b => cmp.includes(b))) return false;
  for (let at = 0;;) {
    const idx = cmp.indexOf("url(", at);
    if (idx < 0) break;
    const close = cmp.indexOf(")", idx + 4);
    if (close < 0) return false;
    let ref = cmp.slice(idx + 4, close);
    if ((ref.startsWith("\"") && ref.endsWith("\"")) || (ref.startsWith("'") && ref.endsWith("'"))) ref = ref.slice(1, -1);
    if (!isFragRef(ref)) return false;
    at = close + 1;
  }
  return true;
}
function isSafeInlineSvg(payload: string): boolean {
  if (Buffer.byteLength(payload, "utf8") > LIMITS.svgBytes) return false;
  const t = payload.trim(), low = t.toLowerCase();
  if (!low.startsWith("<svg") || !low.endsWith("</svg>")) return false;
  let pos = 0;
  while (pos < t.length) {
    const lt = t.indexOf("<", pos);
    if (lt < 0) break;
    const txt = decodeSvgEntities(t.slice(pos, lt)), gt = t.indexOf(">", lt + 1);
    if (txt === null || hasPrivateLocalPath(txt) || gt < 0) return false;
    let cur = lt + 1;
    if (t[cur] === "!" || t[cur] === "?") return false;
    const closing = t[cur] === "/";
    if (closing) cur += 1;
    if (cur >= gt || !isAlpha(t.charCodeAt(cur))) return false;
    const ns = cur;
    while (cur < gt && isSvgIdent(t.charCodeAt(cur))) cur += 1;
    if (!SAFE_SVG_TAGS.has(t.slice(ns, cur).toLowerCase())) return false;
    if (closing) {
      while (cur < gt && t.charCodeAt(cur) <= 32) cur += 1;
      if (cur !== gt) return false;
      pos = gt + 1; continue;
    }
    while (cur < gt) {
      const ws = cur;
      while (cur < gt && t.charCodeAt(cur) <= 32) cur += 1;
      if (cur >= gt) break;
      if (t[cur] === "/") { if (cur !== gt - 1) return false; break; }
      if (cur === ws || !isAlpha(t.charCodeAt(cur))) return false;
      const as = cur;
      while (cur < gt && isSvgIdent(t.charCodeAt(cur))) cur += 1;
      const attr = t.slice(as, cur).toLowerCase();
      if (attr.startsWith("on") || !SAFE_SVG_ATTRS.has(attr)) return false;
      while (cur < gt && t.charCodeAt(cur) <= 32) cur += 1;
      if (t[cur] !== "=") return false;
      cur += 1;
      while (cur < gt && t.charCodeAt(cur) <= 32) cur += 1;
      const q = t[cur];
      if (q !== "\"" && q !== "'") return false;
      const eq = t.indexOf(q, cur + 1);
      if (eq < 0 || eq >= gt || !isSafeSvgAttr(attr, t.slice(cur + 1, eq))) return false;
      cur = eq + 1;
    }
    pos = gt + 1;
  }
  const tail = decodeSvgEntities(t.slice(pos));
  return tail !== null && !hasPrivateLocalPath(tail);
}

function need(ok: unknown, reason: string, code = "suggestion_validation_failed"): asserts ok {
  if (!ok) {
    const err = new AuthorityStoreProtocolError(reason);
    (err as AuthorityStoreProtocolError & {reasonCode?: string}).reasonCode = code;
    throw err;
  }
}
const obj = (v: unknown, label: string): JsonObject => canonicalAuthorityObject(v, label);
function id(v: unknown, label: string): string {
  need(typeof v === "string" && isSafeId(v), `${label} must be a safe identifier`);
  return v;
}
function literal<T extends string>(v: unknown, allowed: readonly T[], label: string): T {
  need(typeof v === "string" && allowed.includes(v as T), `${label} must be one of: ${allowed.join(", ")}`);
  return v as T;
}
function safeText(v: unknown, label: string, max = 600): string {
  need(typeof v === "string" && v.trim() === v && v.length > 0 && [...v].length <= max && !v.includes("\0"),
    `${label} must be nonempty bounded text`);
  need(!hasPrivateLocalPath(v) && !INTERNAL_STATE_PRIVATE_TEXT_PATTERNS.some(p => p.test(v)),
    `${label} contains non-redacted local paths or private content`, "suggestion_redaction_violation");
  return v;
}
function posInt(v: unknown, label: string): number | undefined {
  if (v === undefined || v === null) return undefined;
  need(Number.isSafeInteger(v) && Number(v) > 0, `${label} must be a positive integer`);
  return Number(v);
}
function validateDraft(raw: unknown): JsonObject {
  const d = obj(raw, "draft");
  const kind = literal(d.kind, SUGGESTION_DRAFT_KINDS, "draft.kind");
  need(Array.isArray(d.affected_artifacts) && d.affected_artifacts.length <= LIMITS.artifacts, "draft.affected_artifacts must be bounded");
  const artifacts = d.affected_artifacts.map((a, i) => safeText(a, `affected_artifacts[${i}]`, 240));
  let preview: JsonObject | undefined;
  if (d.visual_preview !== undefined && d.visual_preview !== null) {
    const vp = obj(d.visual_preview, "draft.visual_preview");
    const format = literal(vp.format, SUGGESTION_VISUAL_FORMATS, "visual_preview.format");
    const title = safeText(vp.title, "visual_preview.title", 180);
    const payload = safeText(vp.payload, "visual_preview.payload", 16384);
    if (format === "inline_svg_safe") {
      need(isSafeInlineSvg(payload), "inline_svg_safe visual_preview failed SVG sanitization", "suggestion_unsafe_svg");
    }
    preview = {format, title, payload};
  }
  return {
    kind, ...(preview ? {visual_preview: preview} : {}), affected_artifacts: artifacts,
    verification_plan: safeText(d.verification_plan, "draft.verification_plan", 500),
    falsification_criterion: safeText(d.falsification_criterion, "draft.falsification_criterion", 500),
  };
}

interface QueueState extends JsonObject {
  schema_version: typeof GOAL_SUGGESTION_QUEUE_SCHEMA;
  goal_id: string;
  queue_revision: number;
  proposals: JsonObject[];
  suppressions: JsonObject[];
}

function readQueue(head: JsonObject, goalId: string): QueueState {
  if (head.suggestion_queue === undefined) {
    return {schema_version: GOAL_SUGGESTION_QUEUE_SCHEMA, goal_id: goalId, queue_revision: 0, proposals: [], suppressions: []};
  }
  const q = obj(head.suggestion_queue, "suggestion_queue");
  need(q.schema_version === GOAL_SUGGESTION_QUEUE_SCHEMA && q.goal_id === goalId, "suggestion_queue identity mismatch");
  need(Number.isSafeInteger(q.queue_revision) && Number(q.queue_revision) >= 0 && Array.isArray(q.proposals) && Array.isArray(q.suppressions),
    "suggestion_queue corrupt");
  return structuredClone(q) as QueueState;
}

function shouldLiftSuppression(suppressions: readonly JsonObject[], fingerprint: string, freq?: number, turns?: number): boolean {
  const active = [...suppressions].reverse().find(s => s.fingerprint === fingerprint);
  if (!active) return true;
  const baseFreq = typeof active.baseline_frequency_count === "number" ? active.baseline_frequency_count : 0;
  const baseTurns = typeof active.baseline_human_turns === "number" ? active.baseline_human_turns : 0;
  if (!freq || !turns || baseFreq <= 0 || baseTurns <= 0) return false;
  return (freq / turns) >= 2 * (baseFreq / baseTurns);
}

function normalizeCandidate(rawItem: unknown, goalId: string): {normalized: JsonObject; contentDigest: string} {
  const c = obj(rawItem, "candidate");
  const pid = id(c.proposal_id, "proposal_id");
  const fp = id(c.fingerprint, "fingerprint");
  const freq = posInt(c.frequency_count, "frequency_count");
  const turns = posInt(c.sample_human_turns, "sample_human_turns");
  const normalized: JsonObject = {
    proposal_id: pid, goal_id: goalId, fingerprint: fp,
    source_kind: literal(c.source_kind, SUGGESTION_SOURCE_KINDS, "source_kind"),
    evidence_level: literal(c.evidence_level, SUGGESTION_EVIDENCE_LEVELS, "evidence_level"),
    ...(freq !== undefined ? {frequency_count: freq} : {}),
    ...(turns !== undefined ? {sample_human_turns: turns} : {}),
    title: safeText(c.title, "title", 200),
    problem_summary: safeText(c.problem_summary, "problem_summary", 500),
    root_cause: safeText(c.root_cause, "root_cause", 500),
    proposed_solution: safeText(c.proposed_solution, "proposed_solution", 500),
    target_layer: literal(c.target_layer, SUGGESTION_TARGET_LAYERS, "target_layer"),
    draft: validateDraft(c.draft),
  };
  return {normalized, contentDigest: canonicalAuthoritySha256(normalized)};
}

interface ImportedDecisionSummary {
  status: "adopted" | "deferred" | "dismissed";
  promotedTodoId: string | null;
  reason: string | null;
  decidedAt: string;
}

function hasActiveProposalWithFingerprint(queue: QueueState, fingerprint: string, excludeProposalId?: string): boolean {
  return queue.proposals.some(
    p => p.status === "open" && p.fingerprint === fingerprint && (excludeProposalId === undefined || p.proposal_id !== excludeProposalId),
  );
}

function mergeImportedDreaming(queue: QueueState, goalId: string, rawImport: unknown, now: string): boolean {
  if (rawImport === undefined || rawImport === null) return false;
  const imp = obj(rawImport, "imported_dreaming");
  const corruptRows = imp.corrupt_history_rows === undefined || imp.corrupt_history_rows === null ? 0 : Number(imp.corrupt_history_rows);
  need(Number.isSafeInteger(corruptRows) && corruptRows === 0,
    "Dreaming run history contains unreadable rows; blocking ambiguous decision import", "suggestion_ambiguous_dreaming_import");
  const rawProposals = imp.proposals === undefined ? [] : (need(Array.isArray(imp.proposals), "imported_dreaming.proposals must be an array"), imp.proposals);
  const rawDecisions = imp.decisions === undefined ? [] : (need(Array.isArray(imp.decisions), "imported_dreaming.decisions must be an array"), imp.decisions);

  const importedById = new Map<string, {normalized: JsonObject; contentDigest: string; createdAt: string}>();
  for (const item of rawProposals) {
    const rec = obj(item, "imported_dreaming.proposal");
    need(rec.goal_id === undefined || rec.goal_id === null || rec.goal_id === goalId,
      "imported dreaming proposal goal_id mismatch", "suggestion_ambiguous_dreaming_import");
    const {normalized, contentDigest} = normalizeCandidate(rec, goalId);
    const pid = String(normalized.proposal_id);
    const createdAt = typeof rec.created_at === "string" && Number.isFinite(Date.parse(rec.created_at)) ? rec.created_at : now;
    const prev = importedById.get(pid);
    if (prev) {
      need(prev.contentDigest === contentDigest, `ambiguous imported dreaming proposal ${pid}`, "suggestion_ambiguous_dreaming_import");
    } else {
      importedById.set(pid, {normalized, contentDigest, createdAt});
    }
  }

  const decisionsById = new Map<string, ImportedDecisionSummary[]>();
  const fallbackById = new Map<string, {normalized: JsonObject; contentDigest: string; createdAt: string}>();
  for (const item of rawDecisions) {
    const rec = obj(item, "imported_dreaming.decision");
    need(rec.goal_id === undefined || rec.goal_id === null || rec.goal_id === goalId,
      "imported dreaming decision goal_id mismatch", "suggestion_ambiguous_dreaming_import");
    const pid = id(rec.proposal_id, "imported_dreaming.decision.proposal_id");
    const rawDec = literal(rec.decision, ["approve", "defer", "reject"] as const, "imported_dreaming.decision");
    const status = rawDec === "approve" ? "adopted" : rawDec === "defer" ? "deferred" : "dismissed";
    const rawTodo = rec.promoted_todo_id;
    const promotedTodoId = rawTodo !== undefined && rawTodo !== null && String(rawTodo).trim() !== ""
      ? id(String(rawTodo).trim(), "promoted_todo_id")
      : null;
    if (status === "adopted") {
      need(promotedTodoId !== null, `historical dreaming approval for ${pid} lacks promoted_todo_id`, "suggestion_ambiguous_dreaming_import");
    } else {
      need(promotedTodoId === null, `non-approval dreaming decision for ${pid} carries promoted_todo_id`, "suggestion_ambiguous_dreaming_import");
    }
    const reason = rec.reason_summary !== undefined && rec.reason_summary !== null && String(rec.reason_summary).trim() !== ""
      ? safeText(String(rec.reason_summary).trim(), "reason_summary", 260)
      : null;
    const decidedAt = typeof rec.generated_at === "string" && Number.isFinite(Date.parse(rec.generated_at)) ? rec.generated_at : now;
    const seq = decisionsById.get(pid) ?? [];
    seq.push({status, promotedTodoId, reason, decidedAt});
    decisionsById.set(pid, seq);
    if (!importedById.has(pid) && !queue.proposals.some(p => p.proposal_id === pid) && rec.fallback_proposal !== undefined && rec.fallback_proposal !== null) {
      const fb = normalizeCandidate(rec.fallback_proposal, goalId);
      need(String(fb.normalized.proposal_id) === pid, "fallback_proposal id mismatch", "suggestion_ambiguous_dreaming_import");
      if (!fallbackById.has(pid)) fallbackById.set(pid, {...fb, createdAt: decidedAt});
    }
  }

  const resolvedDecisions = new Map<string, ImportedDecisionSummary>();
  for (const [pid, seq] of decisionsById.entries()) {
    let terminal: ImportedDecisionSummary | null = null;
    for (const step of seq) {
      if (terminal) {
        need(step.status === terminal.status && step.promotedTodoId === terminal.promotedTodoId,
          `conflicting historical dreaming decisions for ${pid}`, "suggestion_ambiguous_dreaming_import");
      } else if (step.status === "adopted" || step.status === "dismissed") {
        terminal = step;
      }
    }
    resolvedDecisions.set(pid, terminal ?? seq[seq.length - 1]!);
  }

  const orderedIds = [...new Set([...importedById.keys(), ...resolvedDecisions.keys()])];
  let changed = false;
  for (const pid of orderedIds) {
    const histDec = resolvedDecisions.get(pid);
    const existing = queue.proposals.find(p => p.proposal_id === pid);
    if (existing) {
      if (!histDec) continue;
      const curStatus = String(existing.status), curRev = Number(existing.revision);
      if (curStatus === histDec.status) {
        if (histDec.status === "adopted") need(existing.adopted_todo_id === histDec.promotedTodoId, `conflicting promoted_todo_id for ${pid}`, "suggestion_ambiguous_dreaming_import");
      } else if (curStatus === "open" && curRev === 1) {
        existing.status = histDec.status; existing.adopted_todo_id = histDec.promotedTodoId; existing.revision = 2; existing.updated_at = histDec.decidedAt;
        if (histDec.status === "dismissed" && !queue.suppressions.some(s => s.proposal_id === pid)) {
          need(queue.suppressions.length < LIMITS.suppressions, "suppression capacity exceeded");
          const ef = typeof existing.frequency_count === "number" ? {baseline_frequency_count: existing.frequency_count} : {};
          const et = typeof existing.sample_human_turns === "number" ? {baseline_human_turns: existing.sample_human_turns} : {};
          queue.suppressions.push({fingerprint: existing.fingerprint, proposal_id: pid, reason: histDec.reason, dismissed_at: histDec.decidedAt, ...ef, ...et});
        }
        changed = true;
      } else if (!(histDec.status === "deferred" && curStatus === "open" && curRev >= 3)) {
        need(false, `canonical state (${curStatus}@r${curRev}) conflicts with historical dreaming decision (${histDec.status}) for ${pid}`, "suggestion_ambiguous_dreaming_import");
      }
      continue;
    }
    const src = importedById.get(pid) ?? fallbackById.get(pid);
    need(src !== undefined, `historical dreaming decision for ${pid} has no source proposal metadata`, "suggestion_ambiguous_dreaming_import");
    const fp = String(src.normalized.fingerprint);
    const freq = typeof src.normalized.frequency_count === "number" ? src.normalized.frequency_count : undefined;
    const turns = typeof src.normalized.sample_human_turns === "number" ? src.normalized.sample_human_turns : undefined;
    if (!histDec) {
      if (!shouldLiftSuppression(queue.suppressions, fp, freq, turns) || hasActiveProposalWithFingerprint(queue, fp) || queue.proposals.filter(p => p.status === "open").length >= MAX_ACTIVE_SUGGESTIONS_PER_GOAL) continue;
      need(queue.proposals.length < LIMITS.proposals, "proposal capacity exceeded");
      queue.proposals.push({...src.normalized, content_digest: src.contentDigest, status: "open", adopted_todo_id: null, revision: 1, created_at: src.createdAt, updated_at: src.createdAt, imported_from_dreaming: true});
      changed = true;
    } else {
      need(queue.proposals.length < LIMITS.proposals, "proposal capacity exceeded");
      queue.proposals.push({...src.normalized, content_digest: src.contentDigest, status: histDec.status, adopted_todo_id: histDec.promotedTodoId, revision: 2, created_at: src.createdAt, updated_at: histDec.decidedAt, imported_from_dreaming: true});
      if (histDec.status === "dismissed" && !queue.suppressions.some(s => s.proposal_id === pid)) {
        need(queue.suppressions.length < LIMITS.suppressions, "suppression capacity exceeded");
        queue.suppressions.push({fingerprint: fp, proposal_id: pid, reason: histDec.reason, dismissed_at: histDec.decidedAt, ...(freq !== undefined ? {baseline_frequency_count: freq} : {}), ...(turns !== undefined ? {baseline_human_turns: turns} : {})});
      }
      changed = true;
    }
  }
  return changed;
}

function projectView(queue: QueueState, providerRevision: string): JsonObject {
  const proposals: JsonObject[] = queue.proposals.map(p => ({...p, promoted_todo_id: p.adopted_todo_id ?? null}));
  const active = proposals.filter(p => p.status === "open").slice(0, MAX_ACTIVE_SUGGESTIONS_PER_GOAL);
  const counts = {open: 0, deferred: 0, adopted: 0, dismissed: 0};
  for (const p of proposals) counts[p.status as keyof typeof counts]++;
  const eligible = counts.open + counts.deferred + counts.adopted + counts.dismissed;
  const decided = counts.adopted + counts.dismissed;
  return {
    schema_version: GOAL_SUGGESTION_RESULT_SCHEMA, ok: true, status: "loaded", changed: false,
    goal_id: queue.goal_id, provider_revision: providerRevision, queue_revision: queue.queue_revision,
    active_proposals: active, proposals, suppressions: queue.suppressions,
    reflect_metrics: {
      eligible_count: eligible, decided_count: decided, adopted_count: counts.adopted,
      dismissed_count: counts.dismissed, deferred_count: counts.deferred, open_count: counts.open,
      adoption_rate: decided > 0 ? counts.adopted / decided : null,
      decision_coverage: eligible > 0 ? decided / eligible : null,
    },
    execution_authority_granted: false,
  };
}

function failure(code: string, reason: string, extra: JsonObject = {}): JsonObject & {schema_version: typeof GOAL_SUGGESTION_RESULT_SCHEMA} {
  return {schema_version: GOAL_SUGGESTION_RESULT_SCHEMA, ok: false, status: "failed", changed: false,
    reason_code: code, reason, execution_authority_granted: false, ...extra};
}

function makeReceipt(goalId: string, operationId: string, op: string, requestSha: string) {
  return new CoordinationCommandReceipt({
    result_schema: GOAL_SUGGESTION_RESULT_SCHEMA,
    identity: {schema_version: GOAL_SUGGESTION_OPERATION_SCHEMA, operation_id: operationId, goal_id: goalId, operation: op, request_sha256: requestSha},
    failure: (code, reason) => failure(code, reason),
    decode: original => commandReceiptResult(original),
  });
}

function normalizeDecision(raw: unknown): "adopt" | "defer" | "dismiss" | "reopen" {
  const d = literal(raw, SUGGESTION_DECISIONS, "decision");
  return d === "approve" ? "adopt" : d === "reject" ? "dismiss" : d;
}

export async function executeGoalSuggestions(
  store: AuthorityStore, value: unknown, sourceCurrent: AuthoritySourceCheck = uncheckedAuthoritySource,
  sourceAuthority?: string,
): Promise<JsonObject> {
  try {
    const req = obj(value, "suggestion request");
    const op = literal(req.operation, ["inspect", "propose", "decide", "receipt"] as const, "operation");
    const goalId = id(req.goal_id, "goal_id");
    const dryRun = req.dry_run === true;
    const envelope = sourceAuthority ? {source_authority: sourceAuthority, decision_read_from_provider: true, legacy_fallback_used: false} : {};

    if (op === "receipt") {
      const opId = id(req.receipt_operation_id, "receipt_operation_id");
      const found = await store.readReceipt(opId);
      if (found.status === "found") {
        const entry = found.receipts[0];
        need(found.receipts.length === 1 && entry?.schema_version === GOAL_SUGGESTION_OPERATION_SCHEMA && entry.goal_id === goalId,
          "receipt belongs to another Goal or command", "suggestion_receipt_mismatch");
      }
      return {schema_version: GOAL_SUGGESTION_RESULT_SCHEMA, ok: found.status === "found" || found.status === "missing",
        ...found, historical_only: true, execution_authority_granted: false, ...envelope};
    }

    if (op === "inspect") {
      const loaded = await store.loadAuthority();
      if (loaded.status !== "loaded") return {...failure("suggestion_authority_unavailable", "Canonical Goal authority is unavailable"), ...loaded, ...envelope};
      validateCoordinationTodoReadModel(loaded.head, goalId);
      const now = typeof req.observed_at === "string" && Number.isFinite(Date.parse(req.observed_at)) ? req.observed_at : new Date().toISOString();
      const queue = readQueue(loaded.head, goalId);
      mergeImportedDreaming(queue, goalId, req.imported_dreaming, now);
      return {...projectView(queue, loaded.provider_revision), ...envelope};
    }

    const opId = id(req.operation_id, "operation_id");
    const now = typeof req.observed_at === "string" && Number.isFinite(Date.parse(req.observed_at)) ? req.observed_at : new Date().toISOString();
    const agents = Array.isArray(req.registered_agents) ? req.registered_agents.map((a, i) => id(a, `registered_agents[${i}]`)) : [];
    const reqBasis = op === "propose"
      ? {op, goalId, candidates: req.candidates ?? null}
      : {op, goalId, proposal_id: req.proposal_id ?? null, decision: normalizeDecision(req.decision), claimed_by: req.claimed_by ?? null, todo_text: req.todo_text ?? null};
    const receipt = makeReceipt(goalId, opId, op, canonicalAuthoritySha256(reqBasis));
    if (!dryRun) {
      const replayed = await receipt.read(store);
      if (replayed !== null) return {...replayed, ok: replayed.status !== "failed", historical_only: true, execution_authority_granted: false, ...envelope};
    }
    if (!await sourceCurrent()) return {...failure("authority_source_changed", "Goal registry source changed before commit"), ...envelope};
    const obs = await receipt.observe(store);
    if (obs.kind === "receipt") return {...obs.result, ok: obs.result.status !== "failed", historical_only: true, execution_authority_granted: false, ...envelope};
    const loaded = obs.authority;
    if (loaded.status !== "loaded") return {...failure("suggestion_authority_unavailable", "Canonical Goal authority is unavailable"), ...loaded, ...envelope};
    validateCoordinationTodoReadModel(loaded.head, goalId);
    if (req.expected_provider_revision !== undefined && req.expected_provider_revision !== null) {
      need(req.expected_provider_revision === loaded.provider_revision, "provider_revision changed; reread before retrying", "suggestion_revision_conflict");
    }

    const queue = readQueue(loaded.head, goalId);
    const importedChanged = mergeImportedDreaming(queue, goalId, req.imported_dreaming, now);
    let nextHead: JsonObject = structuredClone(loaded.head);
    let resultFields: JsonObject;

    if (op === "propose") {
      need(Array.isArray(req.candidates) && req.candidates.length >= 1 && req.candidates.length <= MAX_ACTIVE_SUGGESTIONS_PER_GOAL,
        "candidates must contain 1..5 items");
      const acceptedIds: string[] = [], suppressedIds: string[] = [];
      let changed = importedChanged;
      for (const rawItem of req.candidates) {
        const {normalized, contentDigest} = normalizeCandidate(rawItem, goalId);
        const pid = String(normalized.proposal_id);
        const fp = String(normalized.fingerprint);
        const freq = typeof normalized.frequency_count === "number" ? normalized.frequency_count : undefined;
        const turns = typeof normalized.sample_human_turns === "number" ? normalized.sample_human_turns : undefined;
        const existing = queue.proposals.find(p => p.proposal_id === pid);
        if (existing) {
          need(existing.content_digest === contentDigest, `ambiguous proposal_id ${pid} with different content`, "suggestion_ambiguous_identity");
          continue;
        }
        if (!shouldLiftSuppression(queue.suppressions, fp, freq, turns)) {
          suppressedIds.push(pid);
          continue;
        }
        if (hasActiveProposalWithFingerprint(queue, fp)) continue;
        const openCount = queue.proposals.filter(p => p.status === "open").length;
        need(openCount < MAX_ACTIVE_SUGGESTIONS_PER_GOAL && queue.proposals.length < LIMITS.proposals,
          "active SuggestionProposal cap (5) reached for this Goal", "suggestion_active_cap_reached");
        queue.proposals.push({...normalized, content_digest: contentDigest, status: "open", adopted_todo_id: null, revision: 1, created_at: now, updated_at: now});
        acceptedIds.push(pid);
        changed = true;
      }
      if (changed) queue.queue_revision++;
      nextHead.suggestion_queue = queue;
      resultFields = {changed, goal_id: goalId, canonical_effect: "none", accepted_proposal_ids: acceptedIds,
        suppressed_proposal_ids: suppressedIds, queue_revision: queue.queue_revision};
    } else {
      const pid = id(req.proposal_id, "proposal_id");
      const decision = normalizeDecision(req.decision);
      const reason = req.reason !== undefined && req.reason !== null && String(req.reason) !== "" ? safeText(req.reason, "reason", 260) : null;
      const proposal = queue.proposals.find(p => p.proposal_id === pid);
      need(proposal !== undefined, `proposal_id not found: ${pid}`, "suggestion_not_found");
      if (req.expected_proposal_revision !== undefined && req.expected_proposal_revision !== null) {
        need(Number(req.expected_proposal_revision) === proposal.revision, "proposal revision changed", "suggestion_revision_conflict");
      }
      const curStatus = String(proposal.status);
      if (curStatus === "adopted" || curStatus === "dismissed") {
        const sameIdempotent = (curStatus === "adopted" && decision === "adopt") || (curStatus === "dismissed" && decision === "dismiss");
        need(sameIdempotent && req.expected_provider_revision === undefined && req.expected_proposal_revision === undefined,
          `proposal ${pid} is already ${curStatus}`, "suggestion_already_decided");
        if (!importedChanged) {
          return {schema_version: GOAL_SUGGESTION_RESULT_SCHEMA, ok: true, status: "no_change", changed: false,
            goal_id: goalId, proposal_id: pid, decision, proposal_status: curStatus,
            adopted_todo_id: proposal.adopted_todo_id ?? null, promoted_todo_id: proposal.adopted_todo_id ?? null,
            provider_revision: loaded.provider_revision, queue_revision: queue.queue_revision,
            execution_authority_granted: false, ...envelope};
        }
        queue.queue_revision++; nextHead.suggestion_queue = queue;
        resultFields = {changed: true, goal_id: goalId, proposal_id: pid, decision, proposal_status: curStatus,
          adopted_todo_id: proposal.adopted_todo_id ?? null, promoted_todo_id: proposal.adopted_todo_id ?? null,
          todo_added: false, queue_revision: queue.queue_revision};
      } else if (curStatus === "deferred" && decision !== "reopen") {
        need(false, "deferred proposal must be reopened before a new decision", "suggestion_deferred_requires_reopen");
      } else if (decision === "reopen") {
        need(curStatus === "deferred", "only a deferred proposal can be reopened", "suggestion_invalid_transition");
        need(!hasActiveProposalWithFingerprint(queue, String(proposal.fingerprint), pid),
          `active proposal with fingerprint ${proposal.fingerprint} already exists`, "suggestion_active_fingerprint_conflict");
        need(queue.proposals.filter(p => p.status === "open").length < MAX_ACTIVE_SUGGESTIONS_PER_GOAL,
          "active SuggestionProposal cap (5) reached for this Goal", "suggestion_active_cap_reached");
        proposal.status = "open"; proposal.revision = Number(proposal.revision) + 1; proposal.updated_at = now;
        queue.queue_revision++; nextHead.suggestion_queue = queue;
        resultFields = {changed: true, goal_id: goalId, proposal_id: pid, decision, proposal_status: "open",
          adopted_todo_id: null, promoted_todo_id: null, proposal_summary: proposal.problem_summary, queue_revision: queue.queue_revision};
      } else if (decision === "defer") {
        proposal.status = "deferred"; proposal.revision = Number(proposal.revision) + 1; proposal.updated_at = now;
        queue.queue_revision++; nextHead.suggestion_queue = queue;
        resultFields = {changed: true, goal_id: goalId, proposal_id: pid, decision, proposal_status: "deferred",
          adopted_todo_id: null, promoted_todo_id: null, proposal_summary: proposal.problem_summary, queue_revision: queue.queue_revision};
      } else if (decision === "dismiss") {
        need(queue.suppressions.length < LIMITS.suppressions, "suppression capacity exceeded");
        proposal.status = "dismissed"; proposal.revision = Number(proposal.revision) + 1; proposal.updated_at = now;
        queue.suppressions.push({
          fingerprint: proposal.fingerprint, proposal_id: pid, reason, dismissed_at: now,
          ...(proposal.frequency_count !== undefined ? {baseline_frequency_count: proposal.frequency_count} : {}),
          ...(proposal.sample_human_turns !== undefined ? {baseline_human_turns: proposal.sample_human_turns} : {}),
        });
        queue.queue_revision++; nextHead.suggestion_queue = queue;
        resultFields = {changed: true, goal_id: goalId, proposal_id: pid, decision, proposal_status: "dismissed",
          adopted_todo_id: null, promoted_todo_id: null, proposal_summary: proposal.problem_summary,
          suppressed_fingerprint: proposal.fingerprint, queue_revision: queue.queue_revision};
      } else {
        const claimedBy = req.claimed_by !== undefined && req.claimed_by !== null ? id(req.claimed_by, "claimed_by") : undefined;
        if (claimedBy !== undefined) need(agents.includes(claimedBy), "claimed_by is not a registered Goal Agent");
        const draft = obj(proposal.draft, "proposal.draft");
        const customText = req.todo_text !== undefined && req.todo_text !== null ? safeText(req.todo_text, "todo_text", 600) : null;
        const rawText = customText ?? `[P1] ${proposal.title} — 根因：${proposal.root_cause}；方案：${proposal.proposed_solution}（验证：${draft.verification_plan}）`;
        const todoText = [...rawText].slice(0, 600).join("");
        const deterministicId = "todo_sug_" + createHash("sha256").update(`${goalId}:${pid}`).digest("hex").slice(0, 20);
        const index = indexCoordinationProjection(loaded.head, goalId);
        const plan = planCoordinationTodoCreate({
          goal_id: goalId, operation_id: opId, actor_agent_id: null, registered_agents: agents, dry_run: true, now: new Date(now), observed_at: now,
          todo: {schema_version: TODO_DOMAIN_ITEM_SCHEMA, todo_id: deterministicId, role: "agent", task_class: "advancement_task",
            action_kind: "suggestion_proposal_promotion", target_key: `suggestion:${pid}`, status: "open", done: false, archive_state: "active",
            text: todoText, ...(claimedBy ? {claimed_by: claimedBy} : {})},
        }, index.todos, obj(loaded.head.todo_read_model, "todo_read_model").schema_version, "role_target");
        need(plan.status === "planned" || plan.status === "no_change", String(plan.reason ?? "failed to plan canonical Todo"), "suggestion_todo_conflict");
        const todoId = String(plan.todo_id);
        const mutations = plan.status === "planned" ? [{kind: "todo_upsert" as const, todo: obj(plan.todo, "planned Todo")}] : [];
        const commit = mutations.length
          ? prepareCoordinationProjectionCommit({goal_id: goalId, operation_id: opId, expected_provider_revision: loaded.provider_revision, projection: loaded.head, mutations})
          : {next_projection: structuredClone(loaded.head)};
        proposal.status = "adopted"; proposal.adopted_todo_id = todoId; proposal.revision = Number(proposal.revision) + 1; proposal.updated_at = now;
        queue.queue_revision++;
        nextHead = {...commit.next_projection, suggestion_queue: queue};
        resultFields = {changed: true, goal_id: goalId, proposal_id: pid, decision: "adopt", proposal_status: "adopted",
          adopted_todo_id: todoId, promoted_todo_id: todoId, todo_added: plan.status === "planned",
          todo: plan.todo, proposal_summary: proposal.problem_summary, queue_revision: queue.queue_revision};
      }
    }

    need(Buffer.byteLength(JSON.stringify(nextHead.suggestion_queue), "utf8") <= LIMITS.stateBytes, "suggestion_queue byte budget exceeded");
    if (!await sourceCurrent()) return {...failure("authority_source_changed", "Goal registry source changed before commit"), ...envelope};
    if (dryRun) {
      return {schema_version: GOAL_SUGGESTION_RESULT_SCHEMA, ok: true, status: "planned", ...resultFields,
        changed: false, dry_run: true, provider_revision: loaded.provider_revision, execution_authority_granted: false, ...envelope};
    }
    const committed = await receipt.commit(store, {
      expected_provider_revision: loaded.provider_revision, operation_id: opId, next_projection: nextHead,
      events: [{schema_version: GOAL_SUGGESTION_OPERATION_SCHEMA, operation: op, goal_id: goalId, operation_id: opId}],
      receipts: [{...receipt.contract.identity, result: {...resultFields, execution_authority_granted: false}}],
    });
    const ok = ["applied", "recovered", "replayed", "no_change"].includes(String(committed.status));
    return {...committed, ok, execution_authority_granted: false, ...envelope};
  } catch (error) {
    if (error instanceof AuthorityStoreProtocolError) {
      const code = (error as AuthorityStoreProtocolError & {reasonCode?: string}).reasonCode ?? "suggestion_rejected";
      return failure(code, error.message, sourceAuthority ? {source_authority: sourceAuthority, decision_read_from_provider: true, legacy_fallback_used: false} : {});
    }
    throw error;
  }
}

export async function goalSuggestionsLocal(value: unknown): Promise<JsonObject> {
  const req = obj(value, "suggestion request");
  const root = typeof req.runtime_root === "string" ? req.runtime_root.trim() : "";
  need(isAbsolute(root), "runtime_root must be an absolute path");
  const goalId = id(req.goal_id, "goal_id");
  const readOnly = ["inspect", "receipt"].includes(String(req.operation)) || req.dry_run === true;
  try {
    return await withCanonicalWriter(root, goalId, readOnly, async () => {
      const handle = await openLocalAuthorityStoreHandle(root, goalId, {}, {existingOnly: true});
      const check = req.registry_source !== undefined ? registryAuthoritySourceCheck({registry_source: req.registry_source}, true) : uncheckedAuthoritySource;
      return await executeGoalSuggestions(handle.store, req, check, handle.sourceAuthority);
    }, readOnly ? {} : {businessWrite: "todo_create"});
  } catch (error) {
    const route = canonicalAuthorityRouteFailure(error);
    if (Object.keys(route).length) return {...failure(String(route.reason_code ?? "canonical_authority_required"), String(route.reason ?? "Canonical authority required")), ...route};
    const openFail = localAuthorityOpenFailure(error);
    if (Object.keys(openFail).length) return {...failure("suggestion_authority_unavailable", "Canonical Goal authority unavailable"), ...openFail};
    if (error instanceof AuthorityStoreProtocolError) return failure("suggestion_rejected", error.message);
    throw error;
  }
}
