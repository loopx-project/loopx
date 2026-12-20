import { closeSync, openSync, readSync, realpathSync, statSync } from 'node:fs';
import { basename } from 'node:path';
import { HttpError } from './errors.js';
import type { Store } from './store.js';
import type { ThreadManager } from './threads.js';
import { isWithinWorkdirs, realPath } from './workdirs.js';

/** Where the draft came from: a starter template id, or a discovery candidate with its one evidence line. */
export interface GoalDraftSource {
  template?: string;
  candidate?: { id: string; category?: string; evidence?: string };
}
export interface GoalDraftInput {
  cwd?: string | null;
  draft: { title: string; objective: string; completion: string; boundary: string };
  source: GoalDraftSource;
}
type Parsed = GoalDraftInput & { cwd: string | null };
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
const text = (v: unknown, max: number, name: string, required = false): string => {
  if (v === undefined && !required) return '';
  if (typeof v !== 'string') throw new HttpError(400, `${name} must be a string`);
  const value = v.trim();
  if (required && !value) throw new HttpError(400, `${name} is required`);
  if (value.length > max) throw new HttpError(400, `${name} is too long`);
  return value;
};
const optionalId = (v: unknown, name: string): string | undefined => v === undefined || v === null ? undefined : text(v, 64, name, true);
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

  async draft(body: unknown): Promise<GoalDraftResult> {
    const input = this.parse(body);
    const stored = this.store.hubSetting<unknown>('loopDiscovery', null);
    // The setting may be absent, null or malformed: every such case is "no agent", same as discovery.
    const settings = object(stored);
    const rules = (): GoalDraftResult => ({ ...input.draft, generatedBy: 'rules' });
    const agent = typeof settings.agent === 'string' && settings.agent.trim() ? settings.agent.trim() : null;
    const model = typeof settings.model === 'string' && settings.model.trim() ? settings.model.trim() : null;
    if (!agent) return rules();
    const controller = new AbortController();
    let timer: NodeJS.Timeout | undefined;
    try {
      const reply = await Promise.race([
        (this.options.ask ? this.options.ask(agent, this.prompt(input), { model, signal: controller.signal })
          : this.manager.askOnce(agent, this.prompt(input), { model, title: 'Loop goal draft', signal: controller.signal, recordPrompt: false, timeoutMs: this.options.modelTimeoutMs ?? 20_000 })),
        new Promise<never>((_, reject) => { timer = setTimeout(() => { reject(new Error('model_timeout')); controller.abort(); }, this.options.modelTimeoutMs ?? 20_000); }),
      ]);
      return this.refined(reply, input);
    } catch {
      return rules();
    } finally { clearTimeout(timer); }
  }

  private parse(body: unknown): Parsed {
    if (!body || typeof body !== 'object' || Array.isArray(body)) throw new HttpError(400, 'invalid goal draft body');
    const root = body as Record<string, unknown>;
    const draft = object(root.draft), source = object(root.source), candidate = object(source.candidate);
    const template = optionalId(source.template, 'source.template');
    const candidateId = optionalId(candidate.id, 'source.candidate.id');
    if (!template && !candidateId) throw new HttpError(400, 'source needs a template id or a candidate id');
    return {
      cwd: this.normalizeCwd(root.cwd),
      draft: { title: text(draft.title, LIMITS.title, 'draft.title', true), objective: text(draft.objective, LIMITS.text, 'draft.objective', true),
        completion: text(draft.completion, LIMITS.text, 'draft.completion'), boundary: text(draft.boundary, LIMITS.text, 'draft.boundary') },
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
    return [
      'You draft a LoopX Goal in a workspace. Rewrite the objective, completion and boundary so they are concrete for this workspace and this evidence: name the project, say where to look, and what counts as done. Keep the language of the draft. Do not invent facts, numbers or sources that are not in the inputs. Keep the boundary at least as conservative as the draft. Keep the title as given.',
      'Return only JSON: {"objective":"...","completion":"...","boundary":"..."}',
      JSON.stringify({ draft: input.draft, source: input.source, workspace: context }),
    ].join('\n');
  }

  /** The model may refine the draft text. It cannot authorize execution. */
  private refined(reply: string, input: Parsed): GoalDraftResult {
    const parsed = object(JSON.parse(reply.replace(/^```(?:json)?\s*|\s*```$/g, '').trim()));
    const objective = typeof parsed.objective === 'string' ? parsed.objective.trim() : '';
    if (!objective || objective.length > LIMITS.text) throw new Error('model objective unusable');
    const completion = typeof parsed.completion === 'string' ? parsed.completion.trim() : '';
    const boundary = typeof parsed.boundary === 'string' ? parsed.boundary.trim() : '';
    if (completion.length > LIMITS.text || boundary.length > LIMITS.text) throw new Error('model text too long');
    return { title: input.draft.title, objective, completion, boundary, generatedBy: 'model' };
  }
}
