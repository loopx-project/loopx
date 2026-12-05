import { closeSync, openSync, readSync, realpathSync, statSync } from 'node:fs';
import { basename } from 'node:path';
import { parseCron } from './cron.js';
import { HttpError } from './errors.js';
import type { Store } from './store.js';
import type { ThreadManager } from './threads.js';
import { isWithinWorkdirs, realPath } from './workdirs.js';

/** The cadence a draft will run with. Bounded: `maxRuns` or `endAt` is always set on the way out. */
export interface GoalDraftSchedule {
  cron: string;
  prompt: string;
  maxRuns: number | null;
  endAt: string | null;
}
/** Where the draft came from: a starter template id, or a discovery candidate with its one evidence line. */
export interface GoalDraftSource {
  template?: string;
  candidate?: { id: string; category?: string; evidence?: string };
}
export interface GoalDraftInput {
  cwd?: string | null;
  draft: { title: string; objective: string; completion: string; boundary: string };
  schedule: { cron: string; prompt: string; maxRuns?: number | null; endAt?: string | null };
  source: GoalDraftSource;
}
type Parsed = Omit<GoalDraftInput, 'cwd' | 'schedule'> & { cwd: string | null; schedule: GoalDraftSchedule };
export interface GoalDraftResult {
  title: string;
  objective: string;
  completion: string;
  boundary: string;
  schedule: GoalDraftSchedule;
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

const LIMITS = { title: 120, text: 1500, prompt: 1500, evidence: 300, maxRuns: 1000, modelMaxRuns: 100 };
/** Runs granted to a cadence that arrives without any stop condition: about a month of daily checks. */
export const DEFAULT_MAX_RUNS = 20;
const ISO = /^(\d{4})-(\d{2})-(\d{2})T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)$/;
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
const isoOrNull = (v: unknown, name: string, required: boolean): string | null => {
  if (v === undefined || v === null) return null;
  // `2027-02-30` parses in JavaScript (it rolls over), so the calendar day is checked explicitly.
  const match = typeof v === 'string' ? ISO.exec(v) : null;
  if (typeof v !== 'string' || !match || !Number.isFinite(Date.parse(v))) throw new HttpError(400, `${name} must be an ISO timestamp`);
  const day = new Date(Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3]))).toISOString().slice(0, 10);
  if (day !== v.slice(0, 10)) throw new HttpError(400, `${name} must be an ISO timestamp`);
  return new Date(v).toISOString();
};
const runsOrNull = (v: unknown, name: string, max: number, required: boolean): number | null => {
  if (v === undefined || v === null) return null;
  if (typeof v !== 'number' || !Number.isSafeInteger(v) || v < 1 || v > max) throw new HttpError(400, `${name} must be a positive integer up to ${max}`);
  return v;
};
/** A model may only move the cadence to whole minutes: never `* * * * *` or a step it cannot explain. */
const wholeMinutes = (cron: string): boolean => /^[0-9]{1,2}(?:,[0-9]{1,2})*$/.test(cron.trim().split(/\s+/)[0] ?? '');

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
    const rules = (): GoalDraftResult => ({ ...input.draft, schedule: this.bounded(input.schedule), generatedBy: 'rules' });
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
    const draft = object(root.draft), schedule = object(root.schedule), source = object(root.source), candidate = object(source.candidate);
    const cron = text(schedule.cron, 100, 'schedule.cron', true);
    try { parseCron(cron); } catch (error) { throw new HttpError(400, error instanceof Error ? error.message : 'invalid cron'); }
    const template = optionalId(source.template, 'source.template');
    const candidateId = optionalId(candidate.id, 'source.candidate.id');
    if (!template && !candidateId) throw new HttpError(400, 'source needs a template id or a candidate id');
    const maxRuns = runsOrNull(schedule.maxRuns, 'schedule.maxRuns', LIMITS.maxRuns, false);
    const endAt = isoOrNull(schedule.endAt, 'schedule.endAt', false);
    return {
      cwd: this.normalizeCwd(root.cwd),
      draft: { title: text(draft.title, LIMITS.title, 'draft.title', true), objective: text(draft.objective, LIMITS.text, 'draft.objective', true),
        completion: text(draft.completion, LIMITS.text, 'draft.completion'), boundary: text(draft.boundary, LIMITS.text, 'draft.boundary') },
      schedule: { cron, prompt: text(schedule.prompt, LIMITS.prompt, 'schedule.prompt', true), maxRuns, endAt },
      source: { ...(template ? { template } : {}), ...(candidateId ? { candidate: { id: candidateId, ...(candidate.category !== undefined ? { category: text(candidate.category, 32, 'source.candidate.category') } : {}),
        ...(candidate.evidence !== undefined ? { evidence: text(candidate.evidence, LIMITS.evidence, 'source.candidate.evidence') } : {}) } } : {}) },
    };
  }

  private bounded(schedule: GoalDraftSchedule): GoalDraftSchedule {
    return schedule.maxRuns != null || schedule.endAt != null ? schedule : { ...schedule, maxRuns: DEFAULT_MAX_RUNS };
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
      'You draft a LoopX Goal that will run unattended on a schedule in a workspace. Rewrite the objective, completion and boundary so they are concrete for this workspace and this evidence: name the project, say where to look, and what counts as done. Keep the language of the draft. Do not invent facts, numbers or sources that are not in the inputs. Keep the boundary at least as conservative as the draft. Keep the title as given.',
      'You may confirm or correct the cadence: keep it when it already fits; otherwise propose a five-field cron on whole minutes, a short per-run prompt, and a stop condition (maxRuns or endAt, never both empty).',
      'Return only JSON: {"objective":"...","completion":"...","boundary":"...","schedule":{"cron":"...","prompt":"...","maxRuns":20,"endAt":null}}',
      JSON.stringify({ draft: input.draft, schedule: input.schedule, source: input.source, workspace: context }),
    ].join('\n');
  }

  /** The model may rewrite the three texts and the cadence; the title, the bounds and the sanity of the cron stay ours. */
  private refined(reply: string, input: Parsed): GoalDraftResult {
    const fallback = { ...input.draft, schedule: this.bounded(input.schedule) };
    const parsed = object(JSON.parse(reply.replace(/^```(?:json)?\s*|\s*```$/g, '').trim()));
    const objective = typeof parsed.objective === 'string' ? parsed.objective.trim() : '';
    if (!objective || objective.length > LIMITS.text) throw new Error('model objective unusable');
    const completion = typeof parsed.completion === 'string' ? parsed.completion.trim() : '';
    const boundary = typeof parsed.boundary === 'string' ? parsed.boundary.trim() : '';
    if (completion.length > LIMITS.text || boundary.length > LIMITS.text) throw new Error('model text too long');
    let schedule = fallback.schedule;
    const proposed = object(parsed.schedule);
    if (Object.keys(proposed).length) {
      try {
        const cron = text(proposed.cron, 100, 'cron', true);
        parseCron(cron);
        if (!wholeMinutes(cron)) throw new Error('cron minutes');
        const prompt = text(proposed.prompt, LIMITS.prompt, 'prompt', true);
        const maxRuns = runsOrNull(proposed.maxRuns, 'maxRuns', LIMITS.modelMaxRuns, false);
        const endAt = isoOrNull(proposed.endAt, 'endAt', false);
        // A proposal with a stop condition is the model's (an end time replaces a run cap). One without any inherits the
        // stop condition that was sent, the cap the page showed: never the daemon's own default, which the page never showed.
        schedule = maxRuns != null || endAt != null ? { cron, prompt, maxRuns, endAt } : { cron, prompt, maxRuns: fallback.schedule.maxRuns, endAt: fallback.schedule.endAt };
      } catch { schedule = fallback.schedule; }
    }
    return { title: input.draft.title, objective, completion, boundary, schedule, generatedBy: 'model' };
  }
}
