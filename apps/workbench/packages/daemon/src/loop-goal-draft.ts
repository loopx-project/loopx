import { closeSync, openSync, readSync, realpathSync, statSync } from 'node:fs';
import { basename } from 'node:path';
import { HttpError } from './errors.js';
import type { Store } from './store.js';
import type { ThreadManager } from './threads.js';
import { isWithinWorkdirs, realPath } from './workdirs.js';

/** Where the draft came from: a starter template id, a discovery candidate with its one evidence line, or a freeform rough request. */
export interface GoalDraftSource {
  template?: string;
  candidate?: { id: string; category?: string; evidence?: string };
  /** The user's own rough text (the composer ✨ action): only `objective` is required. */
  freeform?: boolean;
}
export type GoalDraftFallbackReason = 'no_agent' | 'timeout' | 'error';
export interface GoalDraftInput {
  cwd?: string | null;
  /** Currently selected agent in the composer; validated against available installed agents. */
  agent?: string | null;
  /** Optional model selected alongside `agent`. */
  model?: string | null;
  draft: { title?: string; objective: string; completion?: string; boundary?: string };
  source: GoalDraftSource;
}
type Parsed = Omit<GoalDraftInput, 'cwd' | 'agent' | 'model' | 'draft'> & {
  cwd: string | null;
  agent: string | null;
  model: string | null;
  draft: { title: string; objective: string; completion: string; boundary: string };
};
export interface GoalDraftResult {
  title: string;
  objective: string;
  completion: string;
  boundary: string;
  /** `model`: an available agent wrote the texts; `rules`: the static/rule draft came back. */
  generatedBy: 'model' | 'rules';
  /** The actual agent/model used when `generatedBy === 'model'`. */
  agent?: string | null;
  model?: string | null;
  /** Public-safe reason when `generatedBy === 'rules'`. */
  fallbackReason?: GoalDraftFallbackReason;
}

type AgentCandidate = { agent: string; model: string | null };
type CandidateResolution =
  | { kind: 'selected'; candidate: AgentCandidate }
  | { kind: 'no_agent' }
  | { kind: 'error' };
type DraftManager = Pick<ThreadManager, 'allowedWorkdirs' | 'askOnce'> & {
  listAgents?: ThreadManager['listAgents'];
  personal?: Pick<ThreadManager['personal'], 'settings'>;
};

interface Options {
  modelTimeoutMs?: number;
  /** Stands in for `ThreadManager.askOnce` in tests. */
  ask?: (agent: string, prompt: string, opts: { model: string | null; signal: AbortSignal }) => Promise<string>;
  /** Stands in for reading the workspace README. */
  readme?: (cwd: string) => string | null;
}

const LIMITS = { title: 120, text: 1500, evidence: 300, agent: 64, model: 128 };
const DEFAULT_TIMEOUT_MS = 20_000;
const FREEFORM_DEFAULT_TIMEOUT_MS = 30_000;
const README_BYTES = 4096;
const README_LINES = 40;
const PREFERRED_AGENT_MATCHERS: ReadonlyArray<(id: string) => boolean> = [
  id => id.startsWith('agy'),
  id => id === 'codex',
  id => id.startsWith('claude'),
];
const object = (v: unknown): Record<string, any> => v && typeof v === 'object' && !Array.isArray(v) ? v as Record<string, any> : {};
/**
 * Truncate to at most `max` Unicode codepoints (not UTF-16 code units) so an emoji spanning two
 * code units is never cut in half and no lone surrogate is produced.
 */
function sliceCodepoints(text: string, max: number): string {
  const chars = Array.from(text);
  return chars.length > max ? chars.slice(0, max).join('') : text;
}
const text = (v: unknown, max: number, name: string, required = false): string => {
  if (v === undefined && !required) return '';
  if (typeof v !== 'string') throw new HttpError(400, `${name} must be a string`);
  const value = v.trim();
  if (required && !value) throw new HttpError(400, `${name} is required`);
  if (value.length > max) throw new HttpError(400, `${name} is too long`);
  return value;
};
const optionalId = (v: unknown, name: string): string | undefined => v === undefined || v === null ? undefined : text(v, 64, name, true);
const optionalParam = (v: unknown, max: number, name: string): string | null => {
  if (v === undefined || v === null) return null;
  if (typeof v !== 'string') throw new HttpError(400, `${name} must be a string`);
  const value = v.trim();
  if (!value) return null;
  if (value.length > max) throw new HttpError(400, `${name} is too long`);
  return value;
};
const optionalString = (v: unknown, max: number): string | null => {
  if (typeof v !== 'string') return null;
  const value = v.trim();
  return value && value.length <= max ? value : null;
};
const normalizeModel = (model: string | null): string | null => model && model !== 'default' ? model : null;
// Strict Han: CJK unified ideographs (incl. Ext A and compatibility ideographs). Kana and CJK
// punctuation / full-width space are deliberately excluded so Japanese kana-only text is not
// misclassified as Chinese and U+3000 / CJK quotes alone do not trigger the Chinese rules.
const HAN_RE = /[\u4E00-\u9FFF\u3400-\u4DBF\uF900-\uFAFF]/;
const KANA_RE = /[\u3040-\u30FF]/;
/** A short title from the first non-empty line of the request, capped at 60 Unicode codepoints. */
export function freeformTitle(objective: string): string {
  const firstLine = objective.split(/\r?\n/).map(line => line.trim()).find(Boolean) ?? objective.trim();
  const compact = firstLine.replace(/\s+/g, ' ').trim();
  if (Array.from(compact).length <= 60) return compact;
  return `${sliceCodepoints(compact, 59).trimEnd()}…`;
}
/** Rules fallback keeps the user's language: Japanese kana, Chinese Han, otherwise English. */
export function freeformRules(objective: string): Pick<GoalDraftResult, 'completion' | 'boundary'> {
  if (KANA_RE.test(objective)) {
    return {
      completion: '確認可能な結果を出す：具体的な成果物、各項目の検証方法と状態、完了・停止条件を示す。定量最適化なら先に実測ベースラインを取り、主指標と正しさのガードレールを明記し、テスト削除や指標のすり替えをせず架空の数値も作らない。',
      boundary: '対象外を明確にし、既定では読み取り専用の確認と整理から始める。公開、削除、外部送信、支払い、設定変更、その他の不可逆操作の前には影響を説明して確認を得る。事実、数字、出典を捏造しない。',
    };
  }
  if (HAN_RE.test(objective)) {
    return {
      completion: '产出可核对的结果：给出具体产物、逐项验证方式与当前状态，以及明确的停止条件。若是量化优化，先测真实基线，写清主指标与正确性护栏，禁止靠删测试、藏复杂度或改口径凑数，也不编造数字。',
      boundary: '明确不做的范围，默认先做只读检查与整理；发布、删除、外发、付款、配置或线上变更等不可逆操作前先说明影响并征得确认；不编造事实、数字或来源。',
    };
  }
  return {
    completion: 'Deliver verifiable results: concrete artifacts, a checkable way to verify each item with its status, and a clear stop condition. For quantitative optimization, measure a real baseline first with one primary metric and correctness guardrails; never game metrics or invent numbers.',
    boundary: 'State clear out-of-scope limits and inspect read-only first; confirm before publishing, deleting, sending externally, paying, changing configuration/production or any irreversible action; never invent facts, numbers or sources.',
  };
}

/**
 * Parse the first usable JSON object in a model reply. Models may wrap JSON in ```json / ```JSON
 * fences (with leading newlines), emit several fences (a non-JSON example before the real one), or
 * add a brief prose preamble / trailing commentary. Every fenced block is tried (an explicit json
 * fence first), and a balanced-brace scan (string-aware) keeps extraction robust without relying on
 * a greedy first-{…last-} match. Throws SyntaxError when no object can be found, so callers
 * degrade to the rules draft.
 */
export function extractJsonObject(reply: string): unknown {
  const trimmed = reply.trim();
  if (!trimmed) throw new SyntaxError('empty model reply');
  // Fast path: the whole reply is JSON (possibly a fenced block with no prose).
  try { return JSON.parse(trimmed); } catch { /* keep looking */ }
  // Every fenced block anywhere in the reply. Prefer an explicit json-tagged fence, then try the
  // rest in document order so a decoy non-JSON fence never hides the real JSON fence.
  const fences = [...trimmed.matchAll(/```([^\n`]*)\r?\n?([\s\S]*?)```/g)]
    .map(match => ({ tag: (match[1] ?? '').trim().toLowerCase(), body: (match[2] ?? '').trim() }))
    .filter(fence => fence.body.length > 0);
  fences.sort((a, b) => Number(b.tag.includes('json')) - Number(a.tag.includes('json')));
  for (const fence of fences) {
    try { return JSON.parse(fence.body); } catch { /* try brace scan inside this fence */ }
    const fromFence = scanJsonObject(fence.body);
    if (fromFence !== undefined) return fromFence;
  }
  const scanned = scanJsonObject(trimmed);
  if (scanned === undefined) throw new SyntaxError('no JSON object in model reply');
  return scanned;
}

/**
 * Locate the first balanced `{…}` object that parses, honoring JSON strings and escapes. A brace
 * block that is balanced but not valid JSON (e.g. a `{my-repo}` placeholder in a prose preamble)
 * is skipped and scanning resumes at the next `{`, rather than aborting the whole extraction.
 */
function scanJsonObject(text: string): unknown {
  let start = text.indexOf('{');
  while (start >= 0) {
    let depth = 0;
    let inString = false;
    let escaped = false;
    let end = -1;
    for (let i = start; i < text.length; i += 1) {
      const ch = text[i];
      if (inString) {
        if (escaped) escaped = false;
        else if (ch === '\\') escaped = true;
        else if (ch === '"') inString = false;
        continue;
      }
      if (ch === '"') inString = true;
      else if (ch === '{') depth += 1;
      else if (ch === '}') {
        depth -= 1;
        if (depth === 0) { end = i; break; }
      }
    }
    if (end >= 0) {
      const candidate = text.slice(start, end + 1);
      try { return JSON.parse(candidate); } catch { /* malformed block: try the next brace */ }
    }
    start = text.indexOf('{', start + 1);
  }
  return undefined;
}
/**
 * Read-only: one starter or candidate, made concrete for its workspace by the agent configured for
 * loop discovery. Nothing is written anywhere: the question is not recorded in hub history and the
 * answer is returned, not stored. When no agent is configured, or the answer is unusable, the
 * static draft comes back unchanged (`generatedBy: 'rules'`), so the caller can always create.
 */
export class LoopGoalDraft {
  constructor(
    private readonly store: Pick<Store, 'hubSetting'>,
    private readonly manager: DraftManager,
    private readonly options: Options = {},
  ) {}

  /** Same guard as discovery: an existing directory inside the allowed workdirs, spelled canonically. */
  normalizeCwd(value: unknown): string | null {
    if (value === undefined || value === null || value === '') return null;
    if (typeof value !== 'string') throw new HttpError(400, 'cwd must be a directory');
    const input = value.trim();
    if (!input) return null;
    let cwd: string;
    try {
      cwd = realpathSync(input);
      if (!statSync(cwd).isDirectory()) throw new Error();
    } catch { throw new HttpError(400, 'cwd does not exist'); }
    if (!isWithinWorkdirs(cwd, this.manager.allowedWorkdirs)) throw new HttpError(403, 'cwd is outside allowed workdirs');
    return cwd;
  }

  private readPersonalCandidate(): AgentCandidate | null {
    try {
      const fromManager = this.manager.personal?.settings?.();
      if (fromManager && typeof fromManager === 'object') {
        const agent = optionalString(fromManager.agent, LIMITS.agent);
        if (agent) return { agent, model: normalizeModel(optionalString(fromManager.model, LIMITS.model)) };
      }
    } catch {
      // Personal directory may be unavailable or unconfigured; fall back to read-only hub setting.
    }
    const stored = object(this.store.hubSetting<unknown>('personal', null));
    const agent = optionalString(stored.agent, LIMITS.agent);
    return agent ? { agent, model: normalizeModel(optionalString(stored.model, LIMITS.model)) } : null;
  }

  private async resolveCandidate(input: Parsed): Promise<CandidateResolution> {
    const discovery = object(this.store.hubSetting<unknown>('loopDiscovery', null));
    const discoveryAgent = optionalString(discovery.agent, LIMITS.agent);
    const discoveryModel = normalizeModel(optionalString(discovery.model, LIMITS.model));
    const personal = this.readPersonalCandidate();

    const ordered: AgentCandidate[] = [];
    if (input.agent) ordered.push({ agent: input.agent, model: normalizeModel(input.model) });
    if (discoveryAgent) ordered.push({ agent: discoveryAgent, model: discoveryModel });
    if (personal) ordered.push(personal);

    if (typeof this.manager.listAgents !== 'function') {
      // Minimal mock manager without listAgents: honor explicit/configured agent directly.
      return ordered[0] ? { kind: 'selected', candidate: ordered[0] } : { kind: 'no_agent' };
    }

    let availableList: Array<{ id: string; available: boolean; hidden?: boolean }>;
    try {
      availableList = (await this.manager.listAgents()).filter(item => item.available && !item.hidden);
    } catch {
      return { kind: 'error' };
    }
    const availableIds = new Set(availableList.map(item => item.id));
    for (const candidate of ordered) {
      if (availableIds.has(candidate.agent)) return { kind: 'selected', candidate };
    }
    for (const matches of PREFERRED_AGENT_MATCHERS) {
      const preferred = availableList.find(item => matches(item.id));
      if (preferred) return { kind: 'selected', candidate: { agent: preferred.id, model: null } };
    }
    const fallback = availableList[0];
    return fallback ? { kind: 'selected', candidate: { agent: fallback.id, model: null } } : { kind: 'no_agent' };
  }

  async draft(body: unknown, externalSignal?: AbortSignal): Promise<GoalDraftResult> {
    const input = this.parse(body);
    const abortError = () => externalSignal?.reason instanceof Error ? externalSignal.reason : new Error('goal draft aborted');
    if (externalSignal?.aborted) throw abortError();
    const rules = (fallbackReason: GoalDraftFallbackReason): GoalDraftResult => input.source.freeform
      ? { title: input.draft.title, objective: input.draft.objective, ...freeformRules(input.draft.objective), generatedBy: 'rules', fallbackReason }
      : { ...input.draft, generatedBy: 'rules', fallbackReason };

    const controller = new AbortController();
    // listAgents() or ask/askOnce may ignore the abort signal (or hang). Race the client signal
    // itself from the start so a browser close rejects immediately instead of waiting.
    let rejectExternal: ((reason?: unknown) => void) | undefined;
    const externalAbort = new Promise<never>((_resolve, reject) => {
      rejectExternal = reject;
    });
    externalAbort.catch(() => {});
    const onExternalAbort = () => {
      const error = abortError();
      controller.abort(error);
      rejectExternal?.(error);
    };
    if (externalSignal) externalSignal.addEventListener('abort', onExternalAbort, { once: true });

    const timeoutMs = this.options.modelTimeoutMs ?? (input.source.freeform ? FREEFORM_DEFAULT_TIMEOUT_MS : DEFAULT_TIMEOUT_MS);
    const deadlineAt = Date.now() + timeoutMs;
    let timer: NodeJS.Timeout | undefined;
    let timedOut = false;
    // One deadline covers both adapter discovery and the model call. Starting it only after
    // listAgents() would let one unrelated hanging adapter consume the whole request indefinitely.
    const timeoutPromise = new Promise<never>((_resolve, reject) => {
      timer = setTimeout(() => {
        timedOut = true;
        controller.abort();
        reject(new Error('model_timeout'));
      }, timeoutMs);
    });
    timeoutPromise.catch(() => {});
    try {
      const candidatePromise = this.resolveCandidate(input);
      candidatePromise.catch(() => {});
      const resolution = await Promise.race([candidatePromise, timeoutPromise, externalAbort]);
      if (externalSignal?.aborted) throw abortError();
      const remainingMs = deadlineAt - Date.now();
      if (remainingMs <= 0) {
        timedOut = true;
        controller.abort();
        return rules('timeout');
      }
      if (resolution.kind === 'error') return rules('error');
      if (resolution.kind === 'no_agent') return rules('no_agent');

      const { agent, model } = resolution.candidate;
      const prompt = this.prompt(input);
      const askPromise = this.options.ask
        ? this.options.ask(agent, prompt, { model, signal: controller.signal })
        : this.manager.askOnce(agent, prompt, { model, title: 'Loop goal draft', signal: controller.signal, recordPrompt: false, timeoutMs: remainingMs });
      askPromise.catch(() => {});
      const reply = await Promise.race([askPromise, timeoutPromise, externalAbort]);
      const result = input.source.freeform ? this.refinedFreeform(reply) : this.refined(reply, input);
      return { ...result, agent, model };
    } catch (error) {
      // A client cancellation is not a degraded model answer: stop and let the caller unlock.
      if (externalSignal?.aborted) throw abortError();
      return rules(timedOut ? 'timeout' : 'error');
    } finally {
      clearTimeout(timer);
      externalSignal?.removeEventListener('abort', onExternalAbort);
    }
  }

  private parse(body: unknown): Parsed {
    if (!body || typeof body !== 'object' || Array.isArray(body)) throw new HttpError(400, 'invalid goal draft body');
    const root = body as Record<string, unknown>;
    const draft = object(root.draft), source = object(root.source), candidate = object(source.candidate);
    const template = optionalId(source.template, 'source.template');
    const candidateId = optionalId(candidate.id, 'source.candidate.id');
    const freeform = source.freeform === true;
    if (!template && !candidateId && !freeform) throw new HttpError(400, 'source needs a template id, a candidate id or freeform');
    const cwd = this.normalizeCwd(root.cwd);
    const agent = optionalParam(root.agent, LIMITS.agent, 'agent');
    const model = optionalParam(root.model, LIMITS.model, 'model');
    const objective = text(draft.objective, LIMITS.text, 'draft.objective', true);
    if (freeform) {
      // The rough request is all that is required; a blank title gets a short first-line default.
      const titleGiven = text(draft.title, LIMITS.title, 'draft.title');
      return {
        cwd,
        agent,
        model,
        draft: { title: titleGiven || freeformTitle(objective), objective,
          completion: text(draft.completion, LIMITS.text, 'draft.completion'), boundary: text(draft.boundary, LIMITS.text, 'draft.boundary') },
        source: { freeform: true },
      };
    }
    const title = text(draft.title, LIMITS.title, 'draft.title', true);
    return {
      cwd,
      agent,
      model,
      draft: { title, objective, completion: text(draft.completion, LIMITS.text, 'draft.completion'), boundary: text(draft.boundary, LIMITS.text, 'draft.boundary') },
      source: { ...(template ? { template } : {}), ...(candidateId ? { candidate: { id: candidateId, ...(candidate.category !== undefined ? { category: text(candidate.category, 32, 'source.candidate.category') } : {}),
        ...(candidate.evidence !== undefined ? { evidence: text(candidate.evidence, LIMITS.evidence, 'source.candidate.evidence') } : {}) } } : {}) },
    };
  }

  private readme(cwd: string | null): string | null {
    if (!cwd) return null;
    if (this.options.readme) return this.options.readme(cwd);
    for (const name of ['README.md', 'readme.md', 'README', 'Readme.md']) {
      let fd: number | undefined;
      try {
        // Only the file itself, where it really is: a README that is a symlink leading out of the allowed
        // workdirs is not this project's, and is neither read nor handed to the model.
        const path = realPath(`${cwd}/${name}`);
        if (!isWithinWorkdirs(path, this.manager.allowedWorkdirs)) continue;
        if (!statSync(path).isFile()) continue;
        fd = openSync(path, 'r');
        const buffer = Buffer.alloc(README_BYTES);
        const length = readSync(fd, buffer, 0, README_BYTES, 0);
        return buffer.subarray(0, length).toString('utf8').split('\n').slice(0, README_LINES).join('\n').trim() || null;
      } catch { continue; } finally { if (fd !== undefined) closeSync(fd); }
    }
    return null;
  }

  private prompt(input: Parsed): string {
    const context = { project: input.cwd ? basename(input.cwd) : null, readme: this.readme(input.cwd) };
    if (input.source.freeform) {
      return [
        'You turn the user\'s rough request into a concrete, verifiable LoopX Goal. Rewrite it as strict JSON with exactly these keys: {"title":"...","objective":"...","completion":"...","boundary":"..."}.',
        '1. Language & clarity: Match the user\'s language (Chinese, Japanese, or English). Keep title short (<= 60 characters). Write plain, readable prose inside each field—never output CLI commands, raw JSON, or internal schema jargon.',
        '2. Objective: State the verifiable end outcome (what succeeds and why). Use the workspace/project name and README context when present, and never invent unverified facts, files, dates, or numbers.',
        '3. Completion (type-aware): If the request is a quantitative optimization (speed, cost, accuracy, latency, complexity, coverage), require measuring a real baseline first, name one primary metric plus correctness guardrails and an explicit stop condition (target met or marginal gain no longer justifies cost), and forbid gaming (deleting tests, hiding complexity, redefining the metric) or inventing baseline/target numbers. If it is an engineering delivery, research, or non-quantitative task, give concrete verifiable milestones, deliverables, and how each item is verified—do not fabricate artificial metrics.',
        '4. Boundary (non-goals & gates): State clear out-of-scope non-goals, inspect read-only first, require explicit user confirmation before irreversible actions (publishing, deleting, sending externally, paying, or changing config/production), and never fabricate facts, numbers, or sources.',
        'Return only the JSON object, no markdown fences.',
        JSON.stringify({ request: input.draft.objective, workspace: context }),
      ].join('\n');
    }
    return [
      'You draft a LoopX Goal in a workspace. Rewrite the objective, completion and boundary so they are concrete for this workspace and this evidence: name the project, say where to look, and what counts as done. Keep the language of the draft. Do not invent facts, numbers or sources that are not in the inputs. Keep the boundary at least as conservative as the draft. Keep the title as given.',
      'Return only JSON: {"objective":"...","completion":"...","boundary":"..."}',
      JSON.stringify({ draft: input.draft, source: input.source, workspace: context }),
    ].join('\n');
  }

  /** The model may refine the draft text. It cannot authorize execution. */
  private refined(reply: string, input: Parsed): GoalDraftResult {
    const parsed = object(extractJsonObject(reply));
    const objective = typeof parsed.objective === 'string' ? parsed.objective.trim() : '';
    if (!objective || objective.length > LIMITS.text) throw new Error('model objective unusable');
    const completion = typeof parsed.completion === 'string' ? parsed.completion.trim() : '';
    const boundary = typeof parsed.boundary === 'string' ? parsed.boundary.trim() : '';
    if (completion.length > LIMITS.text || boundary.length > LIMITS.text) throw new Error('model text too long');
    return { title: input.draft.title, objective, completion, boundary, generatedBy: 'model' };
  }

  /** Freeform replies must include all four non-empty fields; partial replies fall back to rules. */
  private refinedFreeform(reply: string): GoalDraftResult {
    const parsed = object(extractJsonObject(reply));
    const title = typeof parsed.title === 'string' ? sliceCodepoints(parsed.title.trim(), LIMITS.title).trim() : '';
    const objective = typeof parsed.objective === 'string' ? parsed.objective.trim() : '';
    const completion = typeof parsed.completion === 'string' ? parsed.completion.trim() : '';
    const boundary = typeof parsed.boundary === 'string' ? parsed.boundary.trim() : '';
    if (!title || !objective || !completion || !boundary) throw new Error('model draft incomplete');
    if (objective.length > LIMITS.text || completion.length > LIMITS.text || boundary.length > LIMITS.text || Array.from(title).length > LIMITS.title) {
      throw new Error('model text too long');
    }
    return { title, objective, completion, boundary, generatedBy: 'model' };
  }
}
