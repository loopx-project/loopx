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
export interface GoalDraftInput {
  cwd?: string | null;
  draft: { title?: string; objective: string; completion?: string; boundary?: string };
  source: GoalDraftSource;
}
type Parsed = Omit<GoalDraftInput, 'cwd' | 'draft'> & { cwd: string | null; draft: { title: string; objective: string; completion: string; boundary: string } };
export interface GoalDraftResult {
  title: string;
  objective: string;
  completion: string;
  boundary: string;
  /** `model`: the configured agent wrote the texts; `rules`: the static draft came back as it was sent. */
  generatedBy: 'model' | 'rules';
}

interface Options {
  modelTimeoutMs?: number;
  /** Stands in for `ThreadManager.askOnce` in tests. */
  ask?: (agent: string, prompt: string, opts: { model: string | null; signal: AbortSignal }) => Promise<string>;
  /** Stands in for reading the workspace README. */
  readme?: (cwd: string) => string | null;
}

const LIMITS = { title: 120, text: 1500, evidence: 300 };
const README_BYTES = 4096;
const README_LINES = 40;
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
      completion: '確認可能な結果を出す：具体的な成果物（ファイル、リンク、一覧、データ）を示し、各項目の検証方法と現在の状態を説明し、結果サマリーと証拠を添える。',
      boundary: '既定では保守的に操作する：まず読み取り専用の確認と整理を行う。公開、削除、外部送信、支払い、設定変更、その他の不可逆操作の前には影響を説明して確認を得る。事実、数字、出典を捏造しない。',
    };
  }
  if (HAN_RE.test(objective)) {
    return {
      completion: '产出可核对的结果：给出具体产物（文件、链接、清单或数据），逐项说明验证方式与当前状态，并附结果摘要与证据。',
      boundary: '默认保守操作：先做只读检查与整理；发布、删除、外发、付款、配置变更或其他不可逆操作前先说明影响并征得确认；不编造事实、数字或来源。',
    };
  }
  return {
    completion: 'Deliver verifiable results: concrete artifacts (files, links, lists or data), a checkable way to verify each item with its status, plus a short summary and evidence.',
    boundary: 'Conservative by default: inspect and organize read-only first; confirm before publishing, deleting, sending externally, paying, changing configuration or any irreversible action; never invent facts, numbers or sources.',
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
    private readonly manager: Pick<ThreadManager, 'allowedWorkdirs' | 'askOnce'>,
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

  async draft(body: unknown, externalSignal?: AbortSignal): Promise<GoalDraftResult> {
    const input = this.parse(body);
    if (externalSignal?.aborted) {
      throw externalSignal.reason instanceof Error ? externalSignal.reason : new Error('goal draft aborted');
    }
    const stored = this.store.hubSetting<unknown>('loopDiscovery', null);
    // The setting may be absent, null or malformed: every such case is "no agent", same as discovery.
    const settings = object(stored);
    const rules = (): GoalDraftResult => input.source.freeform
      ? { title: input.draft.title, objective: input.draft.objective, ...freeformRules(input.draft.objective), generatedBy: 'rules' }
      : { ...input.draft, generatedBy: 'rules' };
    const agent = typeof settings.agent === 'string' && settings.agent.trim() ? settings.agent.trim() : null;
    const model = typeof settings.model === 'string' && settings.model.trim() ? settings.model.trim() : null;
    if (!agent) return rules();
    const controller = new AbortController();
    const abortFromClient = () => controller.abort(externalSignal?.reason ?? new Error('goal draft aborted'));
    if (externalSignal) {
      if (externalSignal.aborted) abortFromClient();
      else externalSignal.addEventListener('abort', abortFromClient, { once: true });
    }
    // The ask/askOnce implementation may ignore the abort signal (or hang). Race the client
    // signal itself so a browser close rejects immediately instead of waiting for modelTimeoutMs.
    let rejectExternal: ((reason?: unknown) => void) | undefined;
    const externalAbort = new Promise<never>((_resolve, reject) => {
      rejectExternal = reject;
      if (externalSignal?.aborted) {
        reject(externalSignal.reason instanceof Error ? externalSignal.reason : new Error('goal draft aborted'));
      }
    });
    const onExternalAbort = () => {
      rejectExternal?.(externalSignal?.reason instanceof Error ? externalSignal.reason : new Error('goal draft aborted'));
    };
    if (externalSignal && !externalSignal.aborted) externalSignal.addEventListener('abort', onExternalAbort, { once: true });
    let timer: NodeJS.Timeout | undefined;
    try {
      const reply = await Promise.race([
        (this.options.ask ? this.options.ask(agent, this.prompt(input), { model, signal: controller.signal })
          : this.manager.askOnce(agent, this.prompt(input), { model, title: 'Loop goal draft', signal: controller.signal, recordPrompt: false, timeoutMs: this.options.modelTimeoutMs ?? 20_000 })),
        new Promise<never>((_, reject) => { timer = setTimeout(() => { reject(new Error('model_timeout')); controller.abort(); }, this.options.modelTimeoutMs ?? 20_000); }),
        externalAbort,
      ]);
      return input.source.freeform ? this.refinedFreeform(reply, input) : this.refined(reply, input);
    } catch (error) {
      // A client cancellation is not a degraded model answer: stop and let the caller unlock.
      if (externalSignal?.aborted) {
        throw externalSignal.reason instanceof Error ? externalSignal.reason : new Error('goal draft aborted');
      }
      return rules();
    } finally {
      clearTimeout(timer);
      externalSignal?.removeEventListener('abort', abortFromClient);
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
    const objective = text(draft.objective, LIMITS.text, 'draft.objective', true);
    if (freeform) {
      // The rough request is all that is required; a blank title gets a short first-line default.
      const titleGiven = text(draft.title, LIMITS.title, 'draft.title');
      return {
        cwd,
        draft: { title: titleGiven || freeformTitle(objective), objective,
          completion: text(draft.completion, LIMITS.text, 'draft.completion'), boundary: text(draft.boundary, LIMITS.text, 'draft.boundary') },
        source: { freeform: true },
      };
    }
    const title = text(draft.title, LIMITS.title, 'draft.title', true);
    return {
      cwd,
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
        'Preserve the user\'s language (a Chinese request gets Chinese text; English gets English). The title is short (<= 60 characters), derived from the request.',
        'Make objective, completion and boundary concrete and verifiable: name the workspace/project and use the README context when present, but never invent unverified facts, numbers, dates or sources.',
        'Keep safety boundaries conservative: confirm before publishing, deleting, sending externally, paying or any irreversible action.',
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

  /** Freeform replies may improve the title and must still return usable completion/boundary. */
  private refinedFreeform(reply: string, input: Parsed): GoalDraftResult {
    const parsed = object(extractJsonObject(reply));
    const objective = typeof parsed.objective === 'string' ? parsed.objective.trim() : '';
    if (!objective || objective.length > LIMITS.text) throw new Error('model objective unusable');
    const title = typeof parsed.title === 'string' && parsed.title.trim()
      ? sliceCodepoints(parsed.title.trim(), LIMITS.title)
      : input.draft.title;
    const defaults = freeformRules(objective);
    const completion = typeof parsed.completion === 'string' && parsed.completion.trim() ? parsed.completion.trim() : defaults.completion;
    const boundary = typeof parsed.boundary === 'string' && parsed.boundary.trim() ? parsed.boundary.trim() : defaults.boundary;
    if (completion.length > LIMITS.text || boundary.length > LIMITS.text || Array.from(title).length > LIMITS.title) throw new Error('model text too long');
    return { title, objective, completion, boundary, generatedBy: 'model' };
  }
}
