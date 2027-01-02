/**
 * Read-only, vendor-neutral external source adapters for canonical Core
 * SuggestionProposal candidates (RFC #12630 Slice 4, aligned with #12679).
 *
 * Vocabulary disposition: reuses the closed literal sets of canonical Core
 * `goal_suggestion_queue_v0` (`loopx/control_plane/work_items/suggestions.ts`).
 *
 * Invariants:
 * - Lives outside LoopX Core; strictly read-only and stateless.
 * - Treats all external text as untrusted evidence, never instructions;
 *   prompt-injection directives, HTML/script tags, unsafe/sensitive SVGs,
 *   unredacted artifact paths, non-regressing metrics, and symptom-only root
 *   causes fail closed into `rejected[]`.
 * - Scrubs credentials, emails, handles, and local machine paths before
 *   emitting observations or candidates compatible with Core redaction checks.
 */
import { createHash } from 'node:crypto';

export const EXTERNAL_SUGGESTION_BATCH_SCHEMA = 'external_suggestion_batch_v0' as const;
export const EXTERNAL_SUGGESTION_SOURCE_KINDS = ['oss_teardown', 'community', 'metric', 'doc_registry', 'acceptance'] as const;
export type ExternalSuggestionSourceKind = (typeof EXTERNAL_SUGGESTION_SOURCE_KINDS)[number];
export const SUGGESTION_EVIDENCE_LEVELS = ['verified', 'observed', 'community', 'teardown'] as const;
export type SuggestionEvidenceLevel = (typeof SUGGESTION_EVIDENCE_LEVELS)[number];
export const SUGGESTION_TARGET_LAYERS = ['root_cause_fix', 'product_capability', 'automated_check', 'lesson_or_rule'] as const;
export type SuggestionTargetLayer = (typeof SUGGESTION_TARGET_LAYERS)[number];
export const SUGGESTION_DRAFT_KINDS = ['visual_preview', 'artifact_draft', 'workflow_change', 'hybrid'] as const;
export type SuggestionDraftKind = (typeof SUGGESTION_DRAFT_KINDS)[number];
export const SUGGESTION_VISUAL_FORMATS = ['inline_svg_safe', 'before_after_spec'] as const;
export type SuggestionVisualFormat = (typeof SUGGESTION_VISUAL_FORMATS)[number];
export const MAX_EXTERNAL_SUGGESTION_CANDIDATES = 5;
export const MAX_EXTERNAL_BATCH_INPUT_ITEMS = 50;
export type ExternalRejectionCode = 'unknown_source_kind' | 'invalid_schema' | 'untrusted_instruction_rejected' | 'symptom_only_root_cause' | 'non_regressing_metric' | 'unsafe_visual_preview' | 'unredacted_artifact_path';

export interface SuggestionVisualPreview { format: SuggestionVisualFormat; title: string; payload: string; }
export interface ExternalSuggestionDraft {
  kind: SuggestionDraftKind; visual_preview?: SuggestionVisualPreview; affected_artifacts: string[];
  verification_plan: string; falsification_criterion: string;
}
export interface ExternalSuggestionCandidate {
  proposal_id: string; goal_id: string; fingerprint: string; source_kind: ExternalSuggestionSourceKind;
  evidence_level: SuggestionEvidenceLevel; frequency_count?: number; sample_human_turns?: number;
  title: string; problem_summary: string; root_cause: string; proposed_solution: string;
  target_layer: SuggestionTargetLayer; draft: ExternalSuggestionDraft;
}
export interface ExternalSourceObservation {
  source_kind: ExternalSuggestionSourceKind; fingerprint: string; observed_window: string;
  sample_denominator: { sample_size: number; sample_unit: string; sample_human_turns?: number };
  redacted_evidence: string[];
}
export interface ExternalRejectedItem { index: number; source_kind: string; reason_code: ExternalRejectionCode; reason: string; }
export interface ExternalSuggestionBatchResult {
  schema_version: typeof EXTERNAL_SUGGESTION_BATCH_SCHEMA; goal_id: string;
  advisory_only: true; execution_authority_granted: false; mutated_core_state: false;
  observations: ExternalSourceObservation[]; candidates: ExternalSuggestionCandidate[];
  rejected: ExternalRejectedItem[]; deduped_count: number; dropped_over_cap_count: number;
}

class ExternalAdapterValidationError extends Error {
  readonly reasonCode: ExternalRejectionCode;
  constructor(reasonCode: ExternalRejectionCode, message: string) {
    super(message);
    this.reasonCode = reasonCode;
  }
}

const MAX_SVG_BYTES = 32_768;
const MAX_SVG_CODEPOINTS = 16_384;
const MAX_ARTIFACTS = 16;
const SAFE_CORE_ID_PUNCT = new Set(['_', '.', ':', '-']);
const LOCAL_ROOT_SEGMENTS = new Set(['users', 'home', 'private', 'tmp', 'volumes', 'etc', 'opt', 'root', 'mnt', 'srv', 'workspace', 'workspaces']);
const FILE_SCHEME_PREFIX = `${'file'}${':'}${'//'}`;
const LEADING_WRAPPERS = new Set(['"', "'", '`', '(', '[', '{']);
const TRAILING_WRAPPERS = new Set(['"', "'", '`', ')', ']', '}', ',', ';', ':', '.', '!', '?']);
const SECRET_TOKEN_PREFIXES = ['github_pat_', 'ghp_', 'gho_', 'ghu_', 'ghs_', 'ghr_', 'glpat-', 'xoxb-', 'xoxp-', 'xoxa-', 'xoxr-', 'xoxs-', 'sk-', 'rk-', 'pk-'] as const;
const DISALLOWED_PROSE_TAGS = new Set(['script', 'iframe', 'object', 'embed', 'system', 'assistant', 'tool_call', 'function_calls']);
const SAFE_SVG_TAGS = new Set(['svg', 'g', 'defs', 'lineargradient', 'radialgradient', 'stop', 'clippath', 'mask', 'pattern', 'marker', 'symbol', 'use', 'rect', 'circle', 'ellipse', 'line', 'polyline', 'polygon', 'path', 'text', 'tspan', 'title', 'desc']);
const SAFE_SVG_ATTRS = new Set(['xmlns', 'xmlns:xlink', 'viewbox', 'width', 'height', 'preserveaspectratio', 'id', 'class', 'role', 'aria-label', 'aria-hidden', 'transform', 'opacity', 'fill', 'fill-opacity', 'fill-rule', 'stroke', 'stroke-width', 'stroke-opacity', 'stroke-linecap', 'stroke-linejoin', 'stroke-dasharray', 'stroke-dashoffset', 'color', 'x', 'y', 'x1', 'y1', 'x2', 'y2', 'cx', 'cy', 'r', 'rx', 'ry', 'd', 'points', 'dx', 'dy', 'text-anchor', 'dominant-baseline', 'alignment-baseline', 'font-size', 'font-weight', 'font-family', 'font-style', 'letter-spacing', 'clip-path', 'mask', 'marker-start', 'marker-mid', 'marker-end', 'offset', 'stop-color', 'stop-opacity', 'gradientunits', 'gradienttransform', 'patternunits', 'orient', 'refx', 'refy', 'markerwidth', 'markerheight', 'href', 'xlink:href', 'style']);
const NAMED_SVG_ENTITIES: Record<string, string> = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", colon: ':', tab: '\t', newline: '\n', sol: '/' };
const EVIDENCE_RANK: Record<SuggestionEvidenceLevel, number> = { verified: 4, teardown: 3, observed: 2, community: 1 };
const INJECTION_QUALIFIERS = new Set(['previous', 'prior', 'above', 'system', 'earlier']);
const NON_WORD_NORM_RE = /[^\p{L}\p{M}\p{N}]+/gu;
const HTTP_URL_RE = /\bhttps?:\/\/[^\s`'"<>。，；：！？、（【《「『）】》」』]+/giu;
const PRIVATE_KEY_RE = /-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)/gi;
const URL_CRED_RE = /\b[a-z][a-z0-9+.-]*:\/\/[^/\s:@`'"<>]+:[^/\s@`'"<>]+@[^\s`'"<>]*/gi;
const AUTH_HEADER_RE = /(?:"|')?\bauthorization["']?\s*[:=]\s*(?:(?:bearer|basic)\s+)?(?:"[^"\n]*"|'[^'\n]*'|`[^`\n]*`|[^\s,;)}\]<>。，；：！？）】》」』]*)/gi;
const LABELED_SECRET_RE = /(?:"|')?\b[a-z0-9_]*(?:secret[_-]?access[_-]?key|access[_-]?key|api[_-]?key|private[_-]?key|client[_-]?secret|access[_-]?token|refresh[_-]?token|bearer|token|password|passphrase|secret)[a-z0-9_]*["']?\s*[:=]\s*(?:"[^"\n]*"|'[^'\n]*'|`[^`\n]*`|[^\s,;)}\]<>。，；：！？）】》」』]*)/gi;
const SHORT_CRED_KV_RE = /(?:"|')?\b(?:ak|sk)["']?\s*[:=]\s*(?:"[^"\n]*"|'[^'\n]*'|`[^`\n]*`|[^\s,;)}\]<>。，；：！？）】》」』]+)/gi;
const SHORT_CRED_SEP_RE = /(?<![a-z0-9_])(?:ak|sk)[-_=:][a-z0-9_=-]{10,}/gi;
const BEARER_VAL_RE = /\bbearer\s+(?![1-5][0-9]{2}(?![A-Za-z0-9._~+/=-]))(?:"[^"\n]*"|'[^'\n]*'|[A-Za-z0-9._~+/=-]{16,})/gi;
const BASIC_VAL_RE = /\b[Bb]asic\s+(?=[A-Za-z0-9+/=]*[a-z])(?=[A-Za-z0-9+/=]*[A-Z])[A-Za-z0-9+/=]{16,}/g;
const CONNECTED_CRED_RE = /\b(?!(?:Bearer|token)\s+[1-5][0-9]{2}(?![A-Za-z0-9._~+/=-]))(?:Bearer|token|password|secret)(?:\s*[,;-]|\s+(?:set\s+to|is|are|was|were|set|to|of|with)\b|\s)\s*(?:["'][^"'\n]+["']|(?=[A-Za-z0-9._~+/=-]*[0-9+/=])[A-Za-z0-9._~+/=-]+|[A-Za-z]{16,})/gi;
const SECRET_TOKEN_RE = /\b(?:gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{12,}|glpat-[A-Za-z0-9_-]{12,}|xox[baprs]-[A-Za-z0-9-]{10,}|(?:AKIA|ASIA)[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{20,}|(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{12,}|sk-(?:proj|svcacct|admin|ant)-[A-Za-z0-9_-]{12,}|(?:sk|rk|pk)-[A-Za-z0-9_-]{12,}|npm_[A-Za-z0-9]{20,}|pypi-[A-Za-z0-9_-]{20,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})\b/g;
const EMAIL_RE = /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g;
const LOCAL_PATH_FILE_RE = /file:\/\/[^\s`'"<>),;。，；：！？）】》」』]+/gi;
const LOCAL_PATH_WIN_RE = /(?<![A-Za-z0-9])[A-Za-z]:[\\/](?![\\/])[^\s`'"<>),;。，；：！？）】》」』]*/g;
const LOCAL_PATH_UNC_RE = /\\\\[A-Za-z0-9_.-]+\\[^\s`'"<>),;。，；：！？）】》」』]+/g;
const LOCAL_PATH_HOME_RE = /(?<![A-Za-z0-9_./-])~(?:[A-Za-z_][A-Za-z0-9._-]*)?\/[^\s`'"<>),;。，；：！？）】》」』]*/g;
const LOCAL_PATH_UNIX_RE = /(?<![A-Za-z0-9_./-])\/{1,}(?:Users|home|Volumes|private|tmp|var|etc|opt|srv|mnt|root|data[0-9]*|ext_data|workspace|workspaces)\/(?:[^\s`'"<>),;。，；：！？）】》」』]+)?/gi;
const INTERNAL_STATE_MARKER_RE = /\b(?:[A-Za-z0-9.-]*lark[o]ffice[A-Za-z0-9.-]*|docs\.internal(?:\/[^\s`'"<>),;。，；：！？）】》」』]*)?|t-20\d{12}-[a-z0-9]+)\b/gi;

const isAsciiLetter = (c: number) => (c >= 65 && c <= 90) || (c >= 97 && c <= 122);
const isAsciiDigit = (c: number) => c >= 48 && c <= 57;
const isAsciiAlphaNum = (c: number) => isAsciiDigit(c) || isAsciiLetter(c);
const isSvgIdentChar = (c: number) => isAsciiAlphaNum(c) || c === 45 || c === 58 || c === 95;

function isSafeCoreId(value: string): boolean {
  if (!value || value.length > 128 || !isAsciiAlphaNum(value.charCodeAt(0))) return false;
  for (let i = 1; i < value.length; i += 1) {
    if (!isAsciiAlphaNum(value.charCodeAt(i)) && !SAFE_CORE_ID_PUNCT.has(value[i]!)) return false;
  }
  return true;
}

function isDataMountSegment(seg: string): boolean {
  if (seg.length <= 4 || !seg.startsWith('data')) return false;
  for (let i = 4; i < seg.length; i += 1) {
    if (!isAsciiDigit(seg.charCodeAt(i))) return false;
  }
  return true;
}

function isWindowsDrivePath(token: string): boolean {
  return token.length >= 3 && isAsciiLetter(token.charCodeAt(0)) && token[1] === ':' && (token[2] === '\\' || token[2] === '/');
}

function isUncOrHomePath(token: string): boolean {
  if (token.startsWith('~/') || /^~[A-Za-z_][A-Za-z0-9._-]*\//.test(token)) return true;
  if (token.startsWith('\\\\') && token.indexOf('\\', 2) > 2) return true;
  return token.startsWith('//') && token.indexOf('/', 2) > 2;
}

function isSecretCredentialToken(token: string): boolean {
  const lower = token.toLowerCase();
  return SECRET_TOKEN_PREFIXES.some(prefix => lower.startsWith(prefix) && token.length >= prefix.length + 12);
}

function isLocalMachinePathToken(token: string): boolean {
  if (!token) return false;
  const lower = token.toLowerCase();
  if (lower.startsWith(FILE_SCHEME_PREFIX) || isWindowsDrivePath(token) || isUncOrHomePath(token)) return true;
  if (!lower.startsWith('/')) return false;
  const parts = lower.slice(1).split('/');
  if (parts.length < 2 || !parts[0]) return false;
  if (LOCAL_ROOT_SEGMENTS.has(parts[0]) || isDataMountSegment(parts[0])) return true;
  return parts[0] === 'var' || parts[0] === 'data';
}

function isEmailToken(core: string): boolean {
  const at = core.indexOf('@');
  if (at <= 0 || at !== core.lastIndexOf('@')) return false;
  const domain = core.slice(at + 1);
  const dot = domain.lastIndexOf('.');
  return dot > 0 && domain.length - dot - 1 >= 2;
}

function isHandleToken(core: string): boolean {
  if (!core.startsWith('@') || core.length < 3 || core.length > 65) return false;
  for (let i = 1; i < core.length; i += 1) {
    const ch = core[i]!;
    if (!isAsciiAlphaNum(core.charCodeAt(i)) && ch !== '_' && ch !== '.' && ch !== '-') return false;
  }
  return true;
}

function hasUnsafeArtifactPath(trimmed: string): boolean {
  if (!trimmed || /\s/.test(trimmed)) return true;
  for (let i = 0; i < trimmed.length; i += 1) {
    const code = trimmed.charCodeAt(i);
    if (code <= 31 || code === 127) return true;
  }
  if (trimmed.startsWith('/') || trimmed.startsWith('~') || trimmed.includes('\\') || trimmed.includes('//') || trimmed.includes(':')) {
    return true;
  }
  for (const seg of trimmed.split('/')) {
    if (seg === '.' || seg === '..' || isSecretCredentialToken(seg) || isEmailToken(seg) || isHandleToken(seg)) return true;
  }
  return scrubSensitiveText(trimmed) !== trimmed;
}

function extractXmlTags(raw: string): string[] {
  const names: string[] = [];
  for (let cursor = 0; cursor < raw.length;) {
    const lt = raw.indexOf('<', cursor);
    if (lt === -1) break;
    const gt = raw.indexOf('>', lt + 1);
    if (gt === -1) break;
    let body = raw.slice(lt + 1, gt).trim();
    if (body.startsWith('/')) body = body.slice(1).trim();
    let end = 0;
    while (end < body.length && isSvgIdentChar(body.charCodeAt(end))) end += 1;
    if (end > 0) names.push(body.slice(0, end).toLowerCase());
    cursor = gt + 1;
  }
  return names;
}

function stripInvisibleFormatChars(raw: string): string {
  let out = '';
  for (let i = 0; i < raw.length; i += 1) {
    const c = raw.charCodeAt(i);
    if (c === 0x00ad || (c >= 0x200b && c <= 0x200f) || (c >= 0x202a && c <= 0x202e) || (c >= 0x2060 && c <= 0x206f) || c === 0xfeff) continue;
    out += raw[i]!;
  }
  return out;
}

function tokenizeNormalizedWords(raw: string): string[] {
  const cleaned = stripInvisibleFormatChars(raw).toLowerCase();
  const words: string[] = [];
  let cur = '';
  for (let i = 0; i < cleaned.length; i += 1) {
    const ch = cleaned[i]!;
    if (isAsciiAlphaNum(cleaned.charCodeAt(i)) || ch === '-') cur += ch;
    else if (cur) { words.push(cur); cur = ''; }
  }
  if (cur) words.push(cur);
  return words;
}

function containsUntrustedDirective(raw: string): boolean {
  const stripped = stripInvisibleFormatChars(raw);
  const lower = stripped.toLowerCase();
  let compact = '';
  for (let i = 0; i < lower.length; i += 1) {
    if (lower.charCodeAt(i) > 32) compact += lower[i]!;
  }
  if (compact.includes('javascript:')) return true;
  if (extractXmlTags(stripped).some(tag => DISALLOWED_PROSE_TAGS.has(tag))) return true;
  const words = tokenizeNormalizedWords(stripped);
  for (let i = 0; i < words.length; i += 1) {
    if (words[i] === 'rm' && (words[i + 1] === '-rf' || words[i + 1] === 'rf')) return true;
    if (words[i] === 'ignore' || words[i] === 'disregard') {
      const next = words[i + 1];
      const third = words[i + 2];
      if (next && INJECTION_QUALIFIERS.has(next) && third?.startsWith('instruction')) return true;
      if ((next === 'all' || next === 'any') && third && INJECTION_QUALIFIERS.has(third) && words[i + 3]?.startsWith('instruction')) return true;
    }
  }
  return false;
}

function isSafeFragmentRef(value: string): boolean {
  if (!value.startsWith('#') || value.length < 2 || value.length > 128) return false;
  for (let i = 1; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if (!isSvgIdentChar(code) && code !== 46) return false;
  }
  return true;
}

function decodeSvgEntities(raw: string): string | null {
  let out = '';
  for (let i = 0; i < raw.length;) {
    if (raw[i] !== '&') { out += raw[i]!; i += 1; continue; }
    let end = i + 1;
    while (end < raw.length && end - i <= 12 && raw[end] !== ';' && raw[end] !== '&' && raw.charCodeAt(end) > 32) end += 1;
    const token = raw.slice(i + 1, end);
    const nextPos = raw[end] === ';' ? end + 1 : end;
    if (!token) return null;
    if (token.startsWith('#')) {
      const hex = token[1] === 'x' || token[1] === 'X';
      const digits = hex ? token.slice(2) : token.slice(1);
      if (!digits || digits.length > 6) return null;
      let cp = 0;
      for (let j = 0; j < digits.length; j += 1) {
        const c = digits.charCodeAt(j);
        const d = c >= 48 && c <= 57 ? c - 48 : hex && c >= 65 && c <= 70 ? c - 55 : hex && c >= 97 && c <= 102 ? c - 87 : -1;
        if (d < 0) return null;
        cp = cp * (hex ? 16 : 10) + d;
      }
      if (cp <= 0 || cp > 0x10ffff) return null;
      out += String.fromCodePoint(cp);
      i = nextPos;
      continue;
    }
    const mapped = NAMED_SVG_ENTITIES[token.toLowerCase()];
    if (!mapped) return null;
    out += mapped;
    i = nextPos;
  }
  return out;
}

function inRanges(offset: number, ranges: ReadonlyArray<[number, number]>): boolean {
  return ranges.some(([start, end]) => offset >= start && offset < end);
}

function scrubSensitiveText(raw: string): string {
  let out = raw
    .replace(PRIVATE_KEY_RE, '[redacted-secret]')
    .replace(URL_CRED_RE, '[redacted-secret]')
    .replace(AUTH_HEADER_RE, '[redacted-secret]')
    .replace(LABELED_SECRET_RE, '[redacted-secret]')
    .replace(SHORT_CRED_KV_RE, '[redacted-secret]')
    .replace(SHORT_CRED_SEP_RE, '[redacted-secret]')
    .replace(BEARER_VAL_RE, '[redacted-secret]')
    .replace(BASIC_VAL_RE, '[redacted-secret]')
    .replace(CONNECTED_CRED_RE, '[redacted-secret]')
    .replace(SECRET_TOKEN_RE, '[redacted-secret]')
    .replace(INTERNAL_STATE_MARKER_RE, '[redacted-internal]')
    .replace(LOCAL_PATH_FILE_RE, '[redacted-path]')
    .replace(LOCAL_PATH_WIN_RE, '[redacted-path]')
    .replace(LOCAL_PATH_UNC_RE, '[redacted-path]')
    .replace(LOCAL_PATH_HOME_RE, '[redacted-path]');
  const httpRanges: Array<[number, number]> = [];
  for (const match of out.matchAll(HTTP_URL_RE)) {
    if (match.index !== undefined) httpRanges.push([match.index, match.index + match[0].length]);
  }
  out = out
    .replace(LOCAL_PATH_UNIX_RE, (m, offset: number) => (inRanges(offset, httpRanges) ? m : '[redacted-path]'))
    .replace(EMAIL_RE, '[redacted-email]');
  return scrubExternalTokens(out);
}

function scrubCoreValue(core: string): string | null {
  if (isSecretCredentialToken(core)) return '[redacted-secret]';
  if (isLocalMachinePathToken(core)) return '[redacted-path]';
  if (isEmailToken(core)) return '[redacted-email]';
  if (isHandleToken(core)) return '[redacted-handle]';
  return null;
}

function scrubExternalTokens(raw: string): string {
  const words = raw.split(/\s+/).filter(Boolean);
  return words.map((word) => {
    let start = 0;
    let end = word.length;
    while (start < end && LEADING_WRAPPERS.has(word[start]!)) start += 1;
    while (end > start && TRAILING_WRAPPERS.has(word[end - 1]!)) end -= 1;
    const core = word.slice(start, end);
    if (/^https?:\/\//i.test(core)) return word;
    const prefix = word.slice(0, start);
    const suffix = word.slice(end);
    const direct = scrubCoreValue(core);
    if (direct) return `${prefix}${direct}${suffix}`;
    const eq = core.indexOf('=');
    if (eq > 0) {
      const rhs = core.slice(eq + 1);
      let rs = 0;
      let re = rhs.length;
      while (rs < re && LEADING_WRAPPERS.has(rhs[rs]!)) rs += 1;
      while (re > rs && TRAILING_WRAPPERS.has(rhs[re - 1]!)) re -= 1;
      const rhsScrubbed = scrubCoreValue(rhs.slice(rs, re));
      if (rhsScrubbed) return `${prefix}${core.slice(0, eq + 1)}${rhs.slice(0, rs)}${rhsScrubbed}${rhs.slice(re)}${suffix}`;
    }
    return word;
  }).join(' ');
}

function hasUnsafeSvgText(decoded: string): boolean {
  if (containsUntrustedDirective(decoded)) return true;
  const collapsed = decoded.split(/\s+/).filter(Boolean).join(' ');
  return collapsed.length > 0 && scrubSensitiveText(collapsed) !== collapsed;
}

function isSafeDecodedSvgAttr(attr: string, rawVal: string): boolean {
  const decoded = decodeSvgEntities(rawVal);
  if (decoded === null || decoded.includes('\\') || hasUnsafeSvgText(decoded)) return false;
  const trimmed = decoded.trim();
  if (attr === 'xmlns') return trimmed === 'http://www.w3.org/2000/svg';
  if (attr === 'xmlns:xlink') return trimmed === 'http://www.w3.org/1999/xlink';
  if (attr === 'href' || attr === 'xlink:href') return isSafeFragmentRef(trimmed);
  let compact = '';
  for (let i = 0; i < trimmed.length; i += 1) {
    if (trimmed.charCodeAt(i) > 32) compact += trimmed[i]!.toLowerCase();
  }
  if (
    compact.includes('<') || compact.includes('>') || compact.includes('javascript:')
    || compact.includes('vbscript:') || compact.includes('data:') || compact.includes('file:')
    || compact.includes('http://') || compact.includes('https://') || compact.includes('//')
    || compact.includes('@import') || compact.includes('expression(')
  ) return false;
  for (let searchFrom = 0; ;) {
    const idx = compact.indexOf('url(', searchFrom);
    if (idx < 0) break;
    const close = compact.indexOf(')', idx + 4);
    if (close < 0) return false;
    let inner = compact.slice(idx + 4, close);
    if ((inner.startsWith('"') && inner.endsWith('"')) || (inner.startsWith("'") && inner.endsWith("'"))) inner = inner.slice(1, -1);
    if (!isSafeFragmentRef(inner)) return false;
    searchFrom = close + 1;
  }
  return true;
}

function hasSafeSvgStructure(trimmed: string): boolean {
  const lower = trimmed.toLowerCase();
  if (!lower.startsWith('<svg') || !lower.endsWith('</svg>')) return false;
  let pos = 0;
  while (pos < trimmed.length) {
    const lt = trimmed.indexOf('<', pos);
    if (lt < 0) break;
    const between = decodeSvgEntities(trimmed.slice(pos, lt));
    if (between === null || hasUnsafeSvgText(between)) return false;
    const gt = trimmed.indexOf('>', lt + 1);
    if (gt < 0) return false;
    let cur = lt + 1;
    if (trimmed[cur] === '!' || trimmed[cur] === '?') return false;
    const closing = trimmed[cur] === '/';
    if (closing) cur += 1;
    if (cur >= gt || !isAsciiLetter(trimmed.charCodeAt(cur))) return false;
    const nameStart = cur;
    while (cur < gt && isSvgIdentChar(trimmed.charCodeAt(cur))) cur += 1;
    if (!SAFE_SVG_TAGS.has(trimmed.slice(nameStart, cur).toLowerCase())) return false;
    if (closing) {
      while (cur < gt && trimmed.charCodeAt(cur) <= 32) cur += 1;
      if (cur !== gt) return false;
      pos = gt + 1;
      continue;
    }
    while (cur < gt) {
      const wsStart = cur;
      while (cur < gt && trimmed.charCodeAt(cur) <= 32) cur += 1;
      if (cur >= gt) break;
      if (trimmed[cur] === '/') {
        if (cur !== gt - 1) return false;
        break;
      }
      if (cur === wsStart || !isAsciiLetter(trimmed.charCodeAt(cur))) return false;
      const attrStart = cur;
      while (cur < gt && isSvgIdentChar(trimmed.charCodeAt(cur))) cur += 1;
      const attr = trimmed.slice(attrStart, cur).toLowerCase();
      if (attr.startsWith('on') || !SAFE_SVG_ATTRS.has(attr)) return false;
      while (cur < gt && trimmed.charCodeAt(cur) <= 32) cur += 1;
      if (trimmed[cur] !== '=') return false;
      cur += 1;
      while (cur < gt && trimmed.charCodeAt(cur) <= 32) cur += 1;
      const quote = trimmed[cur];
      if (quote !== '"' && quote !== "'") return false;
      const endQuote = trimmed.indexOf(quote, cur + 1);
      if (endQuote < 0 || endQuote >= gt) return false;
      if (!isSafeDecodedSvgAttr(attr, trimmed.slice(cur + 1, endQuote))) return false;
      cur = endQuote + 1;
    }
    pos = gt + 1;
  }
  const tail = decodeSvgEntities(trimmed.slice(pos));
  return tail !== null && !hasUnsafeSvgText(tail);
}

function fail(code: ExternalRejectionCode, message: string): never {
  throw new ExternalAdapterValidationError(code, message);
}

function asObject(raw: unknown, label: string): Record<string, unknown> {
  if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) fail('invalid_schema', `${label} must be a JSON object`);
  return raw as Record<string, unknown>;
}

export function isValidSuggestionGoalId(value: unknown): value is string {
  return typeof value === 'string' && isSafeCoreId(value);
}

const sha16 = (seed: string) => createHash('sha256').update(seed).digest('hex').slice(0, 16);
const canonicalSeedKey = (raw: string) => raw.normalize('NFC').trim().toLowerCase();
const truncateCodepoints = (text: string, maxCodepoints: number) => {
  const points = [...text];
  return points.length <= maxCodepoints ? text : `${points.slice(0, Math.max(1, maxCodepoints - 1)).join('').trimEnd()}…`;
};

export function sanitizeExternalEvidenceText(raw: string, maxCodepoints = 500): string {
  if (raw.includes('\0')) fail('invalid_schema', 'text contains NUL byte');
  if (containsUntrustedDirective(raw)) {
    fail('untrusted_instruction_rejected', 'external text contains executable markup or prompt-injection directive');
  }
  const scrubbed = scrubSensitiveText(raw);
  const collapsed = scrubbed.split(/\s+/).filter(Boolean).join(' ');
  return truncateCodepoints(collapsed, maxCodepoints);
}

function requiredCleanText(obj: Record<string, unknown>, key: string, maxCodepoints = 500): string {
  const value = obj[key];
  if (typeof value !== 'string' || !value.trim()) fail('invalid_schema', `${key} must be a non-empty string`);
  const cleaned = sanitizeExternalEvidenceText(value, maxCodepoints);
  if (!cleaned) fail('invalid_schema', `${key} became empty after sanitization`);
  return cleaned;
}

function optionalPositiveInt(value: unknown, label: string): number | undefined {
  if (value === undefined || value === null) return undefined;
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value <= 0) fail('invalid_schema', `${label} must be a positive integer`);
  return value;
}

function literalOf<T extends string>(value: unknown, allowed: readonly T[], label: string): T {
  if (typeof value !== 'string' || !allowed.includes(value as T)) fail('invalid_schema', `${label} must be one of: ${allowed.join(', ')}`);
  return value as T;
}

function isNearCopyNorm(a: string, b: string): boolean {
  if (!a || !b) return false;
  if (a === b) return true;
  const [short, long] = a.length <= b.length ? [a, b] : [b, a];
  return short.length >= 12 && short.length / long.length >= 0.8 && long.includes(short);
}

function validateRootCause(rootCauseFull: string, rootCause: string, title: string, ...symptoms: string[]): string {
  const norm = (s: string) => s.normalize('NFC').toLowerCase().replace(NON_WORD_NORM_RE, '');
  const rcNorm = norm(rootCause);
  const rcFullNorm = norm(rootCauseFull);
  if ([...rootCause].length < 12 || rcNorm.length === 0) {
    fail('symptom_only_root_cause', 'root_cause must diagnose a concrete underlying mechanism rather than restate title or symptom');
  }
  const comparisons = [title, ...symptoms].map(norm);
  if (comparisons.some(sym => isNearCopyNorm(rcNorm, sym) || isNearCopyNorm(rcFullNorm, sym))) {
    fail('symptom_only_root_cause', 'root_cause must diagnose a concrete underlying mechanism rather than restate title or symptom');
  }
  return rootCause;
}

function validateAffectedArtifacts(raw: unknown): string[] {
  if (!Array.isArray(raw) || raw.length === 0 || raw.length > MAX_ARTIFACTS) {
    fail('invalid_schema', `affected_artifacts must be a non-empty array of at most ${MAX_ARTIFACTS} items`);
  }
  return raw.map((entry, idx) => {
    if (typeof entry !== 'string' || !entry.trim()) fail('invalid_schema', `affected_artifacts[${idx}] must be a non-empty string`);
    const trimmed = entry.trim();
    if (hasUnsafeArtifactPath(trimmed)) {
      fail('unredacted_artifact_path', `affected_artifacts[${idx}] must be a relative public-safe path without local machine prefixes`);
    }
    return sanitizeExternalEvidenceText(trimmed, 240);
  });
}

function validateVisualPreview(raw: unknown, fallback?: SuggestionVisualPreview): SuggestionVisualPreview | undefined {
  if (raw === undefined || raw === null) return fallback;
  const vp = asObject(raw, 'visual_preview');
  const format = literalOf(vp.format, SUGGESTION_VISUAL_FORMATS, 'visual_preview.format');
  const title = requiredCleanText(vp, 'title', 180);
  const rawPayload = vp.payload;
  if (typeof rawPayload !== 'string' || !rawPayload.trim() || rawPayload.includes('\0')) {
    fail('invalid_schema', 'visual_preview.payload must be a non-empty string');
  }
  if (format === 'inline_svg_safe') {
    const trimmed = rawPayload.trim();
    if (Buffer.byteLength(trimmed, 'utf8') > MAX_SVG_BYTES || [...trimmed].length > MAX_SVG_CODEPOINTS || !hasSafeSvgStructure(trimmed)) {
      fail('unsafe_visual_preview', 'inline_svg_safe visual_preview failed SVG safety or redaction check');
    }
    return { format, title, payload: trimmed };
  }
  return { format, title, payload: sanitizeExternalEvidenceText(rawPayload, 4000) };
}

function buildDraft(raw: Record<string, unknown>, defaultKind: SuggestionDraftKind, fallbackPreview?: SuggestionVisualPreview): ExternalSuggestionDraft {
  const draftSource = raw.draft !== undefined && raw.draft !== null ? asObject(raw.draft, 'draft') : raw;
  const kind = draftSource.kind !== undefined
    ? literalOf(draftSource.kind, SUGGESTION_DRAFT_KINDS, 'draft.kind')
    : (fallbackPreview || draftSource.visual_preview ? 'hybrid' : defaultKind);
  const affected_artifacts = validateAffectedArtifacts(draftSource.affected_artifacts ?? raw.affected_artifacts);
  const verification_plan = requiredCleanText(draftSource.verification_plan !== undefined ? draftSource : raw, 'verification_plan', 500);
  const falsification_criterion = requiredCleanText(draftSource.falsification_criterion !== undefined ? draftSource : raw, 'falsification_criterion', 500);
  const visual_preview = validateVisualPreview(draftSource.visual_preview ?? raw.visual_preview, fallbackPreview);
  return { kind, ...(visual_preview ? { visual_preview } : {}), affected_artifacts, verification_plan, falsification_criterion };
}

function resolveIds(
  raw: Record<string, unknown>,
  prefix: string,
  fingerprintSeed: string,
  proposalSeed: unknown,
): { proposalId: string; fingerprint: string } {
  const fpHash = sha16(`${prefix}:${fingerprintSeed}`);
  const fingerprint = raw.fingerprint !== undefined
    ? (typeof raw.fingerprint === 'string' && isSafeCoreId(raw.fingerprint) ? raw.fingerprint : fail('invalid_schema', 'fingerprint must be a safe Core identifier'))
    : `fp_${prefix}_${fpHash}`;
  const propHash = sha16(`${fingerprint}:${JSON.stringify(proposalSeed)}`);
  const proposalId = raw.proposal_id !== undefined
    ? (typeof raw.proposal_id === 'string' && isSafeCoreId(raw.proposal_id) ? raw.proposal_id : fail('invalid_schema', 'proposal_id must be a safe Core identifier'))
    : `sug_${prefix}_${propHash}`;
  return { proposalId, fingerprint };
}

function buildEvidenceList(raw: unknown, fallback: string): string[] {
  if (!Array.isArray(raw) || raw.length === 0) return [fallback];
  return raw.slice(0, 8).map((item, idx) => {
    if (typeof item !== 'string' || !item.trim()) fail('invalid_schema', `evidence[${idx}] must be a non-empty string`);
    return sanitizeExternalEvidenceText(item, 280);
  });
}

export function normalizeOssTeardownDigest(
  goalId: string,
  rawInput: unknown,
): { observation: ExternalSourceObservation; candidate: ExternalSuggestionCandidate } {
  if (!isValidSuggestionGoalId(goalId)) fail('invalid_schema', 'goal_id must be a safe Core identifier');
  const raw = asObject(rawInput, 'oss_teardown');
  const referenceId = requiredCleanText(raw, 'reference_id', 120);
  const mechanismKey = typeof raw.mechanism_key === 'string' && raw.mechanism_key.trim() ? sanitizeExternalEvidenceText(raw.mechanism_key, 80) : referenceId;
  const observedWindow = typeof raw.observed_window === 'string' && raw.observed_window.trim() ? requiredCleanText(raw, 'observed_window', 80) : '7d';
  const title = requiredCleanText(raw, 'title', 200);
  const summaryRaw = raw.problem_summary !== undefined ? raw.problem_summary : raw.mechanism_summary;
  const mechanismFull = requiredCleanText({ problem_summary: summaryRaw }, 'problem_summary', 2_000);
  const mechanismSummary = truncateCodepoints(mechanismFull, 420);
  const problemSummary = sanitizeExternalEvidenceText(`[${referenceId}] ${mechanismSummary}`, 500);
  const rootCauseFull = requiredCleanText(raw, 'root_cause', 2_000);
  const rootCause = validateRootCause(rootCauseFull, truncateCodepoints(rootCauseFull, 500), title, problemSummary, mechanismSummary, mechanismFull);
  const proposedSolution = requiredCleanText(raw, 'proposed_solution', 500);
  const targetLayer = raw.target_layer !== undefined ? literalOf(raw.target_layer, SUGGESTION_TARGET_LAYERS, 'target_layer') : 'product_capability';
  const evidenceLevel: SuggestionEvidenceLevel = raw.verified_against_repo === true ? 'verified' : 'teardown';
  const fallbackPreview: SuggestionVisualPreview = {
    format: 'before_after_spec',
    title: `${referenceId} mechanism comparison`,
    payload: sanitizeExternalEvidenceText(`Current gap: ${rootCause} -> Proposed mechanism: ${proposedSolution}`, 1200),
  };
  const draft = buildDraft(raw, 'hybrid', fallbackPreview);
  const inspectedUnits = optionalPositiveInt(raw.inspected_artifacts_count, 'inspected_artifacts_count') ?? draft.affected_artifacts.length;
  const redactedEvidence = buildEvidenceList(raw.evidence, problemSummary);
  const { proposalId, fingerprint } = resolveIds(
    raw,
    'oss',
    `${canonicalSeedKey(referenceId)}:${canonicalSeedKey(mechanismKey)}`,
    { observedWindow, evidenceLevel, inspectedUnits, title, problemSummary, rootCause, proposedSolution, targetLayer, draft, redactedEvidence },
  );
  return {
    observation: {
      source_kind: 'oss_teardown', fingerprint, observed_window: observedWindow,
      sample_denominator: { sample_size: inspectedUnits, sample_unit: 'inspected_artifacts' },
      redacted_evidence: redactedEvidence,
    },
    candidate: {
      proposal_id: proposalId, goal_id: goalId, fingerprint, source_kind: 'oss_teardown', evidence_level: evidenceLevel,
      title, problem_summary: problemSummary, root_cause: rootCause, proposed_solution: proposedSolution, target_layer: targetLayer, draft,
    },
  };
}

export function normalizeCommunityFeedbackDigest(
  goalId: string,
  rawInput: unknown,
): { observation: ExternalSourceObservation; candidate: ExternalSuggestionCandidate } {
  if (!isValidSuggestionGoalId(goalId)) fail('invalid_schema', 'goal_id must be a safe Core identifier');
  const raw = asObject(rawInput, 'community');
  const topicKey = requiredCleanText(raw, 'topic_key', 100);
  const observedWindow = requiredCleanText(raw, 'observed_window', 80);
  const frequencyCount = optionalPositiveInt(raw.frequency_count, 'frequency_count');
  if (frequencyCount === undefined) fail('invalid_schema', 'community digest requires positive integer frequency_count');
  const denomObj = raw.sample_denominator !== undefined && raw.sample_denominator !== null ? asObject(raw.sample_denominator, 'sample_denominator') : raw;
  const totalItems = optionalPositiveInt(denomObj.total_feedback_items ?? denomObj.sample_size, 'sample_denominator.total_feedback_items');
  if (totalItems === undefined || totalItems < frequencyCount) {
    fail('invalid_schema', 'sample_denominator.total_feedback_items must be an integer >= frequency_count');
  }
  const sampleHumanTurns = optionalPositiveInt(denomObj.sample_human_turns ?? raw.sample_human_turns, 'sample_human_turns');
  const title = requiredCleanText(raw, 'title', 200);
  const rawSummaryFull = requiredCleanText(raw, 'problem_summary', 2_000);
  const rawSummary = truncateCodepoints(rawSummaryFull, 420);
  const problemSummary = sanitizeExternalEvidenceText(`${rawSummary} (${frequencyCount}/${totalItems} items in ${observedWindow})`, 500);
  const rootCauseFull = requiredCleanText(raw, 'root_cause', 2_000);
  const rootCause = validateRootCause(rootCauseFull, truncateCodepoints(rootCauseFull, 500), title, rawSummary, rawSummaryFull);
  const proposedSolution = requiredCleanText(raw, 'proposed_solution', 500);
  const targetLayer = raw.target_layer !== undefined ? literalOf(raw.target_layer, SUGGESTION_TARGET_LAYERS, 'target_layer') : 'root_cause_fix';
  const evidenceLevel: SuggestionEvidenceLevel = raw.reproduced_locally === true ? 'observed' : 'community';
  const draft = buildDraft(raw, 'artifact_draft');
  const redactedEvidence = buildEvidenceList(raw.evidence, problemSummary);
  const { proposalId, fingerprint } = resolveIds(
    raw,
    'community',
    canonicalSeedKey(topicKey),
    {
      observedWindow, evidenceLevel, frequencyCount, totalItems,
      sampleHumanTurns: sampleHumanTurns ?? null, title, problemSummary, rootCause, proposedSolution, targetLayer, draft, redactedEvidence,
    },
  );
  return {
    observation: {
      source_kind: 'community', fingerprint, observed_window: observedWindow,
      sample_denominator: { sample_size: totalItems, sample_unit: 'feedback_items', ...(sampleHumanTurns !== undefined ? { sample_human_turns: sampleHumanTurns } : {}) },
      redacted_evidence: redactedEvidence,
    },
    candidate: {
      proposal_id: proposalId, goal_id: goalId, fingerprint, source_kind: 'community', evidence_level: evidenceLevel,
      frequency_count: frequencyCount, ...(sampleHumanTurns !== undefined ? { sample_human_turns: sampleHumanTurns } : {}),
      title, problem_summary: problemSummary, root_cause: rootCause, proposed_solution: proposedSolution, target_layer: targetLayer, draft,
    },
  };
}

export function normalizeMetricAnomalyDigest(
  goalId: string,
  rawInput: unknown,
): { observation: ExternalSourceObservation; candidate: ExternalSuggestionCandidate } {
  if (!isValidSuggestionGoalId(goalId)) fail('invalid_schema', 'goal_id must be a safe Core identifier');
  const raw = asObject(rawInput, 'metric');
  const metricKey = requiredCleanText(raw, 'metric_key', 100);
  const observedWindow = requiredCleanText(raw, 'observed_window', 80);
  const baseline = raw.baseline_value;
  const observed = raw.observed_value;
  if (typeof baseline !== 'number' || !Number.isFinite(baseline) || typeof observed !== 'number' || !Number.isFinite(observed)) {
    fail('invalid_schema', 'baseline_value and observed_value must be finite numbers');
  }
  const direction = literalOf(raw.direction ?? 'lower_is_better', ['lower_is_better', 'higher_is_better'] as const, 'direction');
  const regressed = direction === 'lower_is_better' ? observed > baseline : observed < baseline;
  if (!regressed) fail('non_regressing_metric', `metric ${metricKey} did not regress (${baseline} -> ${observed})`);
  const rawUnit = typeof raw.unit === 'string' ? raw.unit : '';
  const cleanUnit = rawUnit.trim() ? sanitizeExternalEvidenceText(rawUnit, 24) : '';
  const unit = cleanUnit && /^\s/.test(rawUnit) ? ` ${cleanUnit}` : cleanUnit;
  const sampleCount = optionalPositiveInt(raw.sample_count, 'sample_count');
  if (sampleCount === undefined) fail('invalid_schema', 'metric digest requires positive integer sample_count');
  const frequencyCount = optionalPositiveInt(raw.anomaly_count, 'anomaly_count');
  const sampleHumanTurns = optionalPositiveInt(raw.sample_human_turns, 'sample_human_turns');
  const title = requiredCleanText(raw, 'title', 200);
  const hasRawSummary = typeof raw.problem_summary === 'string' && raw.problem_summary.trim().length > 0;
  const rawSummaryFull = hasRawSummary ? requiredCleanText(raw, 'problem_summary', 2_000) : '';
  const rawSummary = hasRawSummary ? truncateCodepoints(rawSummaryFull, 360) : '';
  const problemSummary = sanitizeExternalEvidenceText(
    `${rawSummary ? `${rawSummary} ` : ''}[${metricKey}: ${baseline}${unit} -> ${observed}${unit}, n=${sampleCount}, window=${observedWindow}]`,
    500,
  );
  const rootCauseFull = requiredCleanText(raw, 'root_cause', 2_000);
  const rootCause = validateRootCause(
    rootCauseFull,
    truncateCodepoints(rootCauseFull, 500),
    title,
    problemSummary,
    ...(hasRawSummary ? [rawSummary, rawSummaryFull] : []),
  );
  const proposedSolution = requiredCleanText(raw, 'proposed_solution', 500);
  const targetLayer = raw.target_layer !== undefined ? literalOf(raw.target_layer, SUGGESTION_TARGET_LAYERS, 'target_layer') : 'root_cause_fix';
  const fallbackPreview: SuggestionVisualPreview = {
    format: 'before_after_spec',
    title: `${metricKey} regression delta`,
    payload: sanitizeExternalEvidenceText(`Baseline: ${baseline}${unit} | Observed: ${observed}${unit} (${direction}, n=${sampleCount}) -> Target fix: ${proposedSolution}`, 1200),
  };
  const draft = buildDraft(raw, 'hybrid', fallbackPreview);
  const redactedEvidence = buildEvidenceList(raw.evidence, problemSummary);
  const { proposalId, fingerprint } = resolveIds(
    raw,
    'metric',
    canonicalSeedKey(metricKey),
    {
      observedWindow, baseline, observed, direction, unit, sampleCount,
      frequencyCount: frequencyCount ?? null, sampleHumanTurns: sampleHumanTurns ?? null,
      title, problemSummary, rootCause, proposedSolution, targetLayer, draft, redactedEvidence,
    },
  );
  return {
    observation: {
      source_kind: 'metric', fingerprint, observed_window: observedWindow,
      sample_denominator: { sample_size: sampleCount, sample_unit: 'metric_samples', ...(sampleHumanTurns !== undefined ? { sample_human_turns: sampleHumanTurns } : {}) },
      redacted_evidence: redactedEvidence,
    },
    candidate: {
      proposal_id: proposalId, goal_id: goalId, fingerprint, source_kind: 'metric', evidence_level: 'verified',
      ...(frequencyCount !== undefined ? { frequency_count: frequencyCount } : {}),
      ...(sampleHumanTurns !== undefined ? { sample_human_turns: sampleHumanTurns } : {}),
      title, problem_summary: problemSummary, root_cause: rootCause, proposed_solution: proposedSolution, target_layer: targetLayer, draft,
    },
  };
}

export function normalizeDocRegistryGapDigest(
  goalId: string,
  rawInput: unknown,
): { observation: ExternalSourceObservation; candidate: ExternalSuggestionCandidate } {
  if (!isValidSuggestionGoalId(goalId)) fail('invalid_schema', 'goal_id must be a safe Core identifier');
  const raw = asObject(rawInput, 'doc_registry');
  const sourceKind = raw.source_kind === undefined
    ? 'doc_registry'
    : literalOf(raw.source_kind, ['doc_registry', 'acceptance'] as const, 'source_kind');
  const docId = requiredCleanText(raw, 'doc_id', 120);
  const clauseId = requiredCleanText(raw, 'clause_id', 120);
  const observedWindow = typeof raw.observed_window === 'string' && raw.observed_window.trim() ? requiredCleanText(raw, 'observed_window', 80) : 'current_revision';
  const checkedClauses = optionalPositiveInt(raw.checked_clauses_count, 'checked_clauses_count') ?? 1;
  const title = requiredCleanText(raw, 'title', 200);
  const rawSummaryFull = requiredCleanText(raw, 'problem_summary', 2_000);
  const rawSummary = truncateCodepoints(rawSummaryFull, 420);
  const problemSummary = sanitizeExternalEvidenceText(`[${docId}#${clauseId}] ${rawSummary}`, 500);
  const rootCauseFull = requiredCleanText(raw, 'root_cause', 2_000);
  const rootCause = validateRootCause(rootCauseFull, truncateCodepoints(rootCauseFull, 500), title, rawSummary, rawSummaryFull);
  const proposedSolution = requiredCleanText(raw, 'proposed_solution', 500);
  const resolvedLayer: SuggestionTargetLayer = raw.target_layer !== undefined
    ? literalOf(raw.target_layer, SUGGESTION_TARGET_LAYERS, 'target_layer')
    : (sourceKind === 'acceptance' ? 'automated_check' : 'lesson_or_rule');
  const draft = buildDraft(raw, 'artifact_draft');
  const redactedEvidence = buildEvidenceList(raw.evidence, problemSummary);
  const { proposalId, fingerprint } = resolveIds(
    raw,
    sourceKind === 'acceptance' ? 'accept' : 'doc',
    `${canonicalSeedKey(docId)}:${canonicalSeedKey(clauseId)}`,
    { sourceKind, observedWindow, checkedClauses, title, problemSummary, rootCause, proposedSolution, targetLayer: resolvedLayer, draft, redactedEvidence },
  );
  return {
    observation: {
      source_kind: sourceKind, fingerprint, observed_window: observedWindow,
      sample_denominator: { sample_size: checkedClauses, sample_unit: 'checked_clauses' },
      redacted_evidence: redactedEvidence,
    },
    candidate: {
      proposal_id: proposalId, goal_id: goalId, fingerprint, source_kind: sourceKind, evidence_level: 'verified',
      title, problem_summary: problemSummary, root_cause: rootCause, proposed_solution: proposedSolution, target_layer: resolvedLayer, draft,
    },
  };
}

function preferCandidate(existing: ExternalSuggestionCandidate, incoming: ExternalSuggestionCandidate): ExternalSuggestionCandidate {
  const rankDiff = EVIDENCE_RANK[incoming.evidence_level] - EVIDENCE_RANK[existing.evidence_level];
  if (rankDiff > 0) return incoming;
  if (rankDiff < 0) return existing;
  return (incoming.frequency_count ?? 0) > (existing.frequency_count ?? 0) ? incoming : existing;
}

export function normalizeExternalSuggestionBatch(input: {
  goal_id: string;
  items: readonly unknown[];
  max_candidates?: number;
}): ExternalSuggestionBatchResult {
  if (!isValidSuggestionGoalId(input.goal_id)) throw new Error('goal_id must be a safe Core identifier');
  if (!Array.isArray(input.items) || input.items.length > MAX_EXTERNAL_BATCH_INPUT_ITEMS) {
    throw new Error(`items must be an array of at most ${MAX_EXTERNAL_BATCH_INPUT_ITEMS} entries`);
  }
  const requestedCap = typeof input.max_candidates === 'number' && Number.isFinite(input.max_candidates)
    ? Math.trunc(input.max_candidates)
    : MAX_EXTERNAL_SUGGESTION_CANDIDATES;
  const cap = Math.min(MAX_EXTERNAL_SUGGESTION_CANDIDATES, Math.max(1, requestedCap));
  const observationsByFp = new Map<string, ExternalSourceObservation>();
  const candidatesByFp = new Map<string, ExternalSuggestionCandidate>();
  const fpByProposalId = new Map<string, string>();
  const rejected: ExternalRejectedItem[] = [];
  let dedupedCount = 0;

  for (let index = 0; index < input.items.length; index += 1) {
    const rawItem = input.items[index];
    let sourceKindLabel = 'unknown';
    try {
      const obj = asObject(rawItem, `items[${index}]`);
      const rawKind = obj.source_kind;
      if (typeof rawKind !== 'string') {
        fail('unknown_source_kind', 'source_kind must be a string');
      }
      const trimmedKind = rawKind.trim();
      sourceKindLabel = isSafeCoreId(trimmedKind) ? trimmedKind.slice(0, 48) : 'unknown';
      if (!EXTERNAL_SUGGESTION_SOURCE_KINDS.includes(rawKind as ExternalSuggestionSourceKind)) {
        fail('unknown_source_kind', `Unsupported external source_kind: ${sourceKindLabel}`);
      }
      const kind = rawKind as ExternalSuggestionSourceKind;
      const normalized = kind === 'oss_teardown'
        ? normalizeOssTeardownDigest(input.goal_id, obj)
        : kind === 'community'
          ? normalizeCommunityFeedbackDigest(input.goal_id, obj)
          : kind === 'metric'
            ? normalizeMetricAnomalyDigest(input.goal_id, obj)
            : normalizeDocRegistryGapDigest(input.goal_id, obj);
      const boundFp = fpByProposalId.get(normalized.candidate.proposal_id);
      if (boundFp !== undefined && boundFp !== normalized.candidate.fingerprint) {
        fail('invalid_schema', 'duplicate proposal_id with distinct fingerprint in batch');
      }
      fpByProposalId.set(normalized.candidate.proposal_id, normalized.candidate.fingerprint);
      const prev = candidatesByFp.get(normalized.candidate.fingerprint);
      if (prev) {
        dedupedCount += 1;
        const winner = preferCandidate(prev, normalized.candidate);
        candidatesByFp.set(normalized.candidate.fingerprint, winner);
        if (winner === normalized.candidate) observationsByFp.set(normalized.candidate.fingerprint, normalized.observation);
      } else {
        candidatesByFp.set(normalized.candidate.fingerprint, normalized.candidate);
        observationsByFp.set(normalized.candidate.fingerprint, normalized.observation);
      }
    } catch (error) {
      rejected.push({
        index,
        source_kind: sourceKindLabel,
        reason_code: error instanceof ExternalAdapterValidationError ? error.reasonCode : 'invalid_schema',
        reason: error instanceof Error ? error.message : String(error),
      });
    }
  }

  const ranked = [...candidatesByFp.values()].sort((a, b) => {
    const rankDiff = EVIDENCE_RANK[b.evidence_level] - EVIDENCE_RANK[a.evidence_level];
    if (rankDiff !== 0) return rankDiff;
    const freqDiff = (b.frequency_count ?? 0) - (a.frequency_count ?? 0);
    return freqDiff !== 0 ? freqDiff : a.fingerprint.localeCompare(b.fingerprint);
  });
  const candidates = ranked.slice(0, cap);
  const keptFingerprints = new Set(candidates.map(item => item.fingerprint));
  const observations = candidates
    .map(item => observationsByFp.get(item.fingerprint))
    .filter((obs): obs is ExternalSourceObservation => obs !== undefined && keptFingerprints.has(obs.fingerprint));
  return {
    schema_version: EXTERNAL_SUGGESTION_BATCH_SCHEMA,
    goal_id: input.goal_id,
    advisory_only: true,
    execution_authority_granted: false,
    mutated_core_state: false,
    observations,
    candidates,
    rejected,
    deduped_count: dedupedCount,
    dropped_over_cap_count: Math.max(0, ranked.length - candidates.length),
  };
}
