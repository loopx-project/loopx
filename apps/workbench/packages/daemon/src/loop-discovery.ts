import { execFile } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { realpathSync, statSync } from 'node:fs';
import { basename, isAbsolute, resolve } from 'node:path';
import { executeLark, parseLarkOutput, summary, timestamp } from './channels/lark.js';
import { HttpError } from './errors.js';
import type { Store } from './store.js';
import type { ThreadManager } from './threads.js';
import { isWithinWorkdirs, realPath } from './workdirs.js';

export type LoopDiscoverySourceId = 'lark-calendar' | 'loochat-threads' | 'git-activity' | 'lark-messages';
export interface LoopDiscoveryStep {
  source: LoopDiscoverySourceId;
  state: 'pending' | 'running' | 'done' | 'skipped' | 'failed';
  /** How many candidates the source found; the page words it in the language on screen. */
  count?: number;
  /** Why a step was skipped or failed, as a code the page translates. */
  reason?: string;
}
export interface LoopSuggestedSchedule {
  label: string;
  cron: string;
  prompt: string;
  maxRuns?: number | null;
  endAt?: string | null;
}
export type LoopCandidateCategory = 'meeting' | 'launch' | 'feedback' | 'ui' | 'recurring';
export interface LoopDiscoveryCandidate {
  id: string;
  category: LoopCandidateCategory;
  title: string;
  summary: string;
  evidence: string;
  source: LoopDiscoverySourceId;
  objective: string;
  completion: string;
  boundary: string;
  cwd?: string | null;
  suggestedPermission?: 'read_only' | 'workspace_auto';
  schedule?: LoopSuggestedSchedule | null;
}
export interface LoopDiscoveryStatus {
  id: string | null;
  state: 'idle' | 'collecting' | 'judging' | 'ready' | 'failed';
  cwd: string | null;
  steps: LoopDiscoveryStep[];
  candidates: LoopDiscoveryCandidate[];
  model?: 'ok' | 'fallback' | 'rules';
  /** Why the whole scan failed, as a code the page translates. */
  error?: string;
  startedAt?: string;
  finishedAt?: string;
  cached?: boolean;
}

const SOURCES: LoopDiscoverySourceId[] = ['lark-calendar', 'loochat-threads', 'git-activity', 'lark-messages'];
const TTL = 30 * 60_000;
const DAY = 86_400_000;
const LAUNCH = /上线|发布|发版|灰度|放量|\b(?:pr|merge|release|rollout|launch|deploy)\b/i;
const REPEATED = ['巡检', '排查', '评审', '数据核对', '周报', '文档整理', '监控'];
const object = (v: unknown): Record<string, any> => v && typeof v === 'object' && !Array.isArray(v) ? v as Record<string, any> : {};
const topic = (v: string) => v.toLowerCase().replace(/\s+/g, '').replace(/·(?:上线效果追踪|周报迭代|持续巡检|反馈闭环|界面回归)$/, '');
// Lark CLI accepts an explicit local offset, not a bare UTC Z.
const localIso = (date: Date) => {
  const offset = -date.getTimezoneOffset();
  const local = new Date(date.getTime() + offset * 60_000).toISOString().slice(0, 19);
  return `${local}${offset < 0 ? '-' : '+'}${String(Math.floor(Math.abs(offset) / 60)).padStart(2, '0')}:${String(Math.abs(offset) % 60).padStart(2, '0')}`;
};

interface Options {
  now?: () => Date;
  sourceTimeoutMs?: number;
  modelTimeoutMs?: number;
  executable?: string;
  env?: NodeJS.ProcessEnv;
  lark?: (args: string[], signal: AbortSignal) => Promise<string>;
  git?: (cwd: string, signal: AbortSignal) => Promise<string>;
  refine?: (candidates: LoopDiscoveryCandidate[], signal: AbortSignal) => Promise<string>;
}
interface Scan {
  status: LoopDiscoveryStatus;
  controller: AbortController;
  task?: Promise<void>;
}

/** Workbench-owned, opt-in read model. Only dismissal ids are persisted; signal bodies stay in memory. */
export class LoopDiscovery {
  private readonly scans = new Map<string | null, Scan>();
  private closed = false;
  constructor(
    private readonly store: Pick<Store, 'hubSetting' | 'saveHubSetting' | 'listThreads' | 'listTodos' | 'userTurns'>,
    private readonly manager: Pick<ThreadManager, 'allowedWorkdirs' | 'loopx' | 'askOnce'>,
    private readonly options: Options = {},
  ) {}

  private now(): Date { return this.options.now?.() ?? new Date(); }

  normalizeCwd(value: unknown): string | null {
    if (value == null || value === '') return null;
    if (typeof value !== 'string') throw new HttpError(400, 'cwd must be a directory');
    const input = value.trim();
    if (!input) return null;
    if (!isAbsolute(input)) throw new HttpError(400, 'cwd must be absolute');
    let cwd: string;
    try {
      cwd = realpathSync(resolve(input));
      if (!statSync(cwd).isDirectory()) throw new Error();
    } catch { throw new HttpError(400, 'cwd does not exist'); }
    if (!isWithinWorkdirs(cwd, this.manager.allowedWorkdirs)) throw new HttpError(403, 'cwd is outside allowed workdirs');
    return cwd;
  }

  get(cwd?: unknown): LoopDiscoveryStatus {
    const normalized = this.normalizeCwd(cwd);
    const scan = this.scans.get(normalized);
    return scan ? this.view(scan.status) : { id: null, state: 'idle', cwd: normalized, steps: [], candidates: [] };
  }

  start(cwd?: unknown, force = false): { statusCode: 200 | 202; status: LoopDiscoveryStatus } {
    if (this.closed) throw new HttpError(503, 'discovery is closed');
    const normalized = this.normalizeCwd(cwd);
    const previous = this.scans.get(normalized);
    if (previous?.task) return { statusCode: 202, status: this.view(previous.status) };
    if (!force && previous?.status.state === 'ready' && this.now().getTime() - Date.parse(previous.status.finishedAt!) < TTL) {
      return { statusCode: 200, status: { ...this.view(previous.status), cached: true } };
    }
    // Bound retained caches without evicting scans still using their cancellation owner.
    for (const [key, scan] of this.scans) {
      if (this.scans.size < 20) break;
      if (!scan.task) this.scans.delete(key);
    }
    if (this.scans.size >= 20 && !this.scans.has(normalized)) throw new HttpError(429, 'too many discovery scans');
    const scan: Scan = {
      controller: new AbortController(),
      status: { id: randomUUID(), state: 'collecting', cwd: normalized, steps: SOURCES.map(source => ({ source, state: 'pending' })), candidates: [], startedAt: this.now().toISOString() },
    };
    this.scans.set(normalized, scan);
    // Defer collection so POST always publishes collecting, even for synchronous local reads.
    scan.task = Promise.resolve().then(() => this.collect(scan)).finally(() => { scan.task = undefined; });
    return { statusCode: 202, status: this.view(scan.status) };
  }

  dismiss(value: unknown): { ok: true; dismissed: string } {
    if (typeof value !== 'string' || !value.trim() || value.length > 200) throw new HttpError(400, 'id is required');
    const id = value.trim();
    const dismissed = this.dismissed().filter(item => item !== id);
    this.store.saveHubSetting('loopDiscoveryDismissed', [...dismissed, id].slice(-200));
    for (const scan of this.scans.values()) scan.status.candidates = scan.status.candidates.filter(candidate => candidate.id !== id);
    return { ok: true, dismissed: id };
  }

  private dismissed(): string[] {
    const value: unknown = this.store.hubSetting('loopDiscoveryDismissed', []);
    return Array.isArray(value) ? value.filter((id): id is string => typeof id === 'string') : [];
  }

  private view(status: LoopDiscoveryStatus): LoopDiscoveryStatus {
    const ignored = new Set(this.dismissed());
    const existing = [...this.store.listThreads(), ...this.store.listThreads({ archived: true })].flatMap(thread => {
      const binding = this.manager.loopx?.binding(thread.id);
      return binding && !binding.goalMissing ? [{ cwd: binding.workspace, title: binding.goalTitle || thread.title, proposal: binding.proposalId }] : [];
    });
    return { ...status, steps: status.steps.map(step => ({ ...step })), candidates: status.candidates.filter(candidate => {
      if (ignored.has(candidate.id)) return false;
      if (candidate.cwd && !isWithinWorkdirs(candidate.cwd, this.manager.allowedWorkdirs)) return false;
      // A Goal may be registered through a symlinked path (macOS /var -> /private/var, a person's own link): compare both sides resolved.
      return !existing.some(loop => loop.proposal === candidate.id || ((!candidate.cwd || realPath(loop.cwd) === candidate.cwd) && topic(loop.title) === topic(candidate.title)));
    }).map(candidate => ({ ...candidate, schedule: candidate.schedule ? { ...candidate.schedule } : candidate.schedule })) };
  }

  /** Race timeout as well as abort: injected providers need not cooperate to let other sources finish. */
  private async bounded<T>(parent: AbortSignal, ms: number, read: (signal: AbortSignal) => Promise<T>): Promise<T> {
    const controller = new AbortController();
    const signal = AbortSignal.any([parent, controller.signal]);
    let timer: NodeJS.Timeout | undefined;
    let abort: (() => void) | undefined;
    try {
      return await Promise.race([
        Promise.resolve().then(() => { signal.throwIfAborted(); return read(signal); }),
        new Promise<never>((_, reject) => {
          abort = () => reject(new Error('scan_cancelled'));
          signal.addEventListener('abort', abort, { once: true });
          timer = setTimeout(() => { reject(new Error('source_timeout')); controller.abort(); }, ms);
        }),
      ]);
    } finally {
      clearTimeout(timer);
      if (abort) signal.removeEventListener('abort', abort);
      controller.abort();
    }
  }

  private async lark(args: string[], signal: AbortSignal): Promise<Record<string, any>> {
    const text = this.options.lark ? await this.options.lark(args, signal) : await executeLark(args, { ...this.options, timeoutMs: this.options.sourceTimeoutMs ?? 12_000, signal });
    return parseLarkOutput(text);
  }

  private async probe(signal: AbortSignal): Promise<void> {
    try {
      if (this.options.lark) await this.options.lark(['--help'], signal);
      else await executeLark(['--help'], { ...this.options, timeoutMs: this.options.sourceTimeoutMs ?? 12_000, signal });
    } catch (error) {
      if (error instanceof Error && error.message === 'cli_missing') throw error;
      throw new Error('cli_failed');
    }
    const value = await this.lark(['auth', 'status', '--json'], signal);
    const user = object(object(value.data ?? value).identities?.user);
    if (user.available !== true || user.verified === false || !user.openId) throw new Error('lark_not_logged_in');
  }

  private async collect(scan: Scan): Promise<void> {
    try {
      const collected = await Promise.all(scan.status.steps.map(async step => {
        step.state = 'running';
        try {
          const candidates = await this.bounded(scan.controller.signal, this.options.sourceTimeoutMs ?? 12_000, async signal => {
            if (step.source === 'loochat-threads') return this.threads(scan.status.cwd);
            if (step.source === 'git-activity') return this.git(scan.status.cwd, signal);
            await this.probe(signal);
            return step.source === 'lark-calendar' ? this.calendar(signal) : this.messages(signal);
          });
          step.state = 'done';
          step.count = candidates.length;
          return candidates;
        } catch (error) {
          const reason = error instanceof Error ? error.message : '';
          const skipped = ['cli_missing', 'lark_not_logged_in', 'no_allowed_project'].includes(reason);
          step.state = skipped ? 'skipped' : 'failed';
          step.reason = skipped ? reason : reason === 'source_timeout' ? 'source_timeout' : 'source_unavailable';
          return [];
        }
      }));
      scan.controller.signal.throwIfAborted();
      const unique = new Map<string, LoopDiscoveryCandidate>();
      for (const candidate of collected.flat()) if (!unique.has(candidate.id)) unique.set(candidate.id, candidate);
      scan.status.candidates = [...unique.values()].slice(0, 30);
      scan.status.state = 'judging';
      scan.status.model = await this.refine(scan);
      scan.status.state = 'ready';
    } catch {
      scan.status.state = 'failed';
      scan.status.error = 'discovery_unavailable';
    } finally { scan.status.finishedAt = this.now().toISOString(); }
  }

  private candidate(category: LoopCandidateCategory, title: string, source: LoopDiscoverySourceId, evidence: string, cwd: string | null, schedule: LoopSuggestedSchedule | null = null): LoopDiscoveryCandidate {
    const safeTitle = summary(title, 100);
    return {
      id: createHash('sha256').update(JSON.stringify([category, topic(safeTitle), cwd])).digest('hex').slice(0, 16),
      category, title: safeTitle, source, evidence: summary(evidence, 240), cwd,
      summary: '把已有工作变成有结果、有停止条件的持续闭环。',
      objective: `持续跟进${safeTitle}，根据新证据调整下一步。`,
      completion: '交付可核对的结果与证据；达到停止条件后结束。',
      boundary: '只读采集与分析；不自动对外发送、修改日程或上线。',
      suggestedPermission: 'read_only', schedule,
    };
  }

  private launch(title: string, source: LoopDiscoverySourceId, evidence: string, cwd: string | null): LoopDiscoveryCandidate {
    return this.candidate('launch', `${title} · 上线效果追踪`, source, evidence, cwd, {
      label: '每日追踪，7 次后停止', cron: '0 10 * * *', maxRuns: 7,
      prompt: '只读检查上线后的指标、错误与反馈，保留来源并对比基线。第七天提交效果复盘；不自动发布或触达用户。',
    });
  }

  private threads(cwd: string | null): LoopDiscoveryCandidate[] {
    const cutoff = this.now().getTime() - 30 * DAY;
    const threads = [...this.store.listThreads(), ...this.store.listThreads({ archived: true })]
      .map(thread => ({ thread, directory: this.allowed(thread.cwd) }))
      .filter(({ thread, directory }) => directory && Date.parse(thread.updatedAt) >= cutoff && (!cwd || directory === cwd)).slice(0, 80);
    const signals = threads.map(({ thread, directory }) => ({ title: summary(thread.title, 100), cwd: directory,
      text: `${thread.title} ${this.store.userTurns(thread.id, 3, new Date(cutoff).toISOString()).map(turn => summary(turn.text, 500)).join(' ')}` }));
    for (const todo of this.store.listTodos().filter(todo => !todo.done || Date.parse(todo.updatedAt) >= cutoff).slice(0, 80)) {
      // Unlinked todos have no workspace provenance, so do not assign them to a scoped project.
      if (!cwd) signals.push({ title: summary(todo.text, 100), cwd: null, text: summary(todo.text, 500) });
    }
    const candidates: LoopDiscoveryCandidate[] = [];
    for (const signal of signals) if (LAUNCH.test(signal.text)) candidates.push(this.launch(signal.title, 'loochat-threads', `近期对话或未完成/近期待办「${signal.title}」包含发布信号`, signal.cwd));
    for (const keyword of REPEATED) {
      const groups = new Map<string | null, number>();
      for (const signal of signals.filter(item => item.text.includes(keyword))) groups.set(signal.cwd, (groups.get(signal.cwd) ?? 0) + 1);
      for (const [directory, count] of groups) if (count >= 2) candidates.push(this.candidate('recurring', `${directory ? basename(directory) + ' · ' : ''}${keyword}`, 'loochat-threads', `近期对话及未完成/近期待办样本中有 ${count} 项工作涉及${keyword}`, directory, {
        label: '每工作日 10:00', cron: '0 10 * * mon-fri', prompt: `只读跟进${keyword}，比较前次结果与新证据；无新进展时说明原因，不重复制造工作。`,
      }));
    }
    return candidates;
  }

  private allowed(cwd: string): string | null {
    try { return this.normalizeCwd(cwd); } catch { return null; }
  }

  private async calendar(signal: AbortSignal): Promise<LoopDiscoveryCandidate[]> {
    const now = this.now();
    const value = await this.lark(['calendar', '+agenda', '--as', 'user', '--format', 'json', '--start', localIso(new Date(now.getTime() - 14 * DAY)), '--end', localIso(new Date(now.getTime() + 14 * DAY))], signal);
    if (!Array.isArray(value.data)) throw new Error('calendar_shape_invalid');
    const groups = new Map<string, Record<string, any>[]>();
    const seen = new Set<string>();
    for (const item of value.data.slice(0, 200)) {
      const event = object(item);
      const title = summary(event.summary ?? event.title, 100);
      if (!title || event.is_cancelled || event.status === 'cancelled' || event.self_rsvp_status === 'declined') continue;
      const at = timestamp(object(event.start_time).datetime ?? event.start_time ?? event.start);
      if (!at || Math.abs(Date.parse(at) - now.getTime()) > 14 * DAY) continue;
      const key = JSON.stringify([event.calendar_id ?? '', event.event_id ?? title, at]);
      if (seen.has(key)) continue;
      seen.add(key);
      const list = groups.get(title) ?? [];
      list.push({ ...event, at }); groups.set(title, list);
    }
    const candidates: LoopDiscoveryCandidate[] = [];
    for (const [title, events] of groups) {
      const recurring = events.some(event => event.recurring || event.recurring_event_id || event.recurrence || event.rrule);
      if (!recurring && events.length < 2) continue;
      events.sort((a, b) => Date.parse(a.at) - Date.parse(b.at));
      const event = events.find(event => Date.parse(event.at) >= now.getTime()) ?? events[events.length - 1];
      const meeting = new Date(event.at);
      // Weekly report preparation for Friday afternoon reviews; otherwise two hours before the meeting.
      const before = new Date(meeting.getTime() - 2 * 3_600_000);
      if (meeting.getDay() === 5 && meeting.getHours() === 14) { before.setDate(meeting.getDate() - 1); before.setHours(18, 0, 0, 0); }
      candidates.push(this.candidate('meeting', `${title} · 周报迭代`, 'lark-calendar', `飞书日历「${title}」· ${meeting.toISOString()} · ${recurring ? '周期会议' : `${events.length} 次同标题会议`}`, null, {
        label: '每周会前准备', cron: `${before.getMinutes()} ${before.getHours()} * * ${before.getDay()}`,
        prompt: `只读整理${title}相关进展、证据与待确认事项，迭代周报草稿；不自动发送或修改会议。`,
      }));
    }
    return candidates;
  }

  private async git(cwd: string | null, signal: AbortSignal): Promise<LoopDiscoveryCandidate[]> {
    const dirs = cwd ? [cwd] : [...new Set(this.store.listThreads().filter(thread => Date.parse(thread.updatedAt) >= this.now().getTime() - 30 * DAY).map(thread => this.allowed(thread.cwd)).filter((dir): dir is string => !!dir))].slice(0, 3);
    if (!dirs.length) throw new Error('no_allowed_project');
    const results = await Promise.all(dirs.map(async directory => {
      try {
        const text = this.options.git ? await this.options.git(directory, signal) : await new Promise<string>((resolveText, reject) => {
          execFile('git', ['--no-pager', 'log', '-n', '20', '--pretty=format:%h %s', '--name-only'], { cwd: directory, timeout: this.options.sourceTimeoutMs ?? 12_000, maxBuffer: 256 * 1024, signal }, (error, stdout) => error ? reject(new Error('git_unavailable')) : resolveText(stdout));
        });
        const candidates: LoopDiscoveryCandidate[] = [];
        if (/\b(?:release|feat|fix|merge|launch|deploy)\b/i.test(text)) candidates.push(this.launch(basename(directory), 'git-activity', '最近 20 条 Git 提交中包含交付或修复活动', directory));
        const ui = text.split('\n').filter(line => /(?:^|\/)(?:web|ui|frontend|components)\/|\.(?:tsx|vue|css|scss)$/.test(line));
        if (ui.length >= 2) candidates.push(this.candidate('ui', `${basename(directory)} · 界面回归`, 'git-activity', `最近提交中有 ${ui.length} 条界面文件变更记录`, directory, {
          label: '每工作日回归', cron: '0 10 * * mon-fri', maxRuns: 7, prompt: '只读核对近期界面变更的关键入口、错误与恢复状态，记录可验证证据；不自动改代码。',
        }));
        return candidates;
      } catch { return null; }
    }));
    if (results.every(result => result === null)) throw new Error('git_unavailable');
    return results.flatMap(result => result ?? []);
  }

  private async messages(signal: AbortSignal): Promise<LoopDiscoveryCandidate[]> {
    const now = this.now();
    const value = await this.lark(['im', '+messages-search', '--start', localIso(new Date(now.getTime() - 7 * DAY)), '--end', localIso(now), '--as', 'user', '--format', 'json', '--page-size', '50', '--no-reactions'], signal);
    const messages = object(value.data).messages;
    // The CLI can succeed with only message_ids when fetching bodies failed.
    if (!Array.isArray(messages)) throw new Error('messages_shape_invalid');
    const groups = new Map<string, { keyword: string; chat: string; count: number }>();
    const seen = new Set<string>();
    for (const item of messages.slice(0, 50)) {
      const message = object(item);
      const id = String(message.message_id ?? message.id ?? '');
      if (id && seen.has(id) || message.deleted || message.is_deleted) continue;
      if (id) seen.add(id);
      const at = timestamp(message.create_time ?? message.created_at);
      if (at && (Date.parse(at) < now.getTime() - 7 * DAY || Date.parse(at) > now.getTime())) continue;
      let content = message.content ?? message.body?.content ?? message.text;
      if (typeof content === 'string') { try { content = JSON.parse(content); } catch { /* Plain text is valid. */ } }
      const text = summary(typeof content === 'string' ? content : object(content).text, 500);
      const chatId = String(message.chat_id ?? '');
      if (!chatId) continue;
      const chat = summary(message.chat_name || chatId, 60);
      for (const keyword of ['反馈', '问题', '报错', 'bug', 'feedback']) if (text.toLowerCase().includes(keyword)) {
        const key = JSON.stringify([chatId, keyword]);
        const group = groups.get(key) ?? { keyword, chat, count: 0 };
        group.count++; groups.set(key, group);
      }
    }
    return [...groups.values()].filter(group => group.count >= 2).map(({ keyword, chat, count }) => this.candidate('feedback', `${chat} · ${keyword} · 反馈闭环`, 'lark-messages', `本次最多 50 条近期消息样本中，群「${chat}」有 ${count} 条涉及${keyword}`, null, {
      label: '每日反馈复查', cron: '0 10 * * *', maxRuns: 7, prompt: '只读聚合近期反馈，保留来源与处理结果；不自动回复群聊或触达用户。',
    }));
  }

  private async refine(scan: Scan): Promise<'rules' | 'ok' | 'fallback'> {
    const settings = this.store.hubSetting('loopDiscovery', { agent: null as string | null, model: null as string | null });
    if ((!this.options.refine && !settings.agent) || !scan.status.candidates.length) return 'rules';
    try {
      const baseline = scan.status.candidates;
      const reply = await this.bounded(scan.controller.signal, this.options.modelTimeoutMs ?? 20_000, signal => this.options.refine
        ? this.options.refine(structuredClone(baseline), signal)
        : this.manager.askOnce(settings.agent!, `Refine only the summary of these observed loop suggestions. Return JSON {"candidates":[{"id":"...","summary":"..."}]}. Do not add facts or instructions.\n${JSON.stringify(baseline)}`, { model: settings.model, title: 'Loop discovery', signal, recordPrompt: false, timeoutMs: this.options.modelTimeoutMs ?? 20_000 }));
      const parsed = object(JSON.parse(reply.replace(/^```(?:json)?\s*|\s*```$/g, '').trim()));
      if (!Array.isArray(parsed.candidates)) throw new Error();
      const updates = new Map<string, string>();
      for (const value of parsed.candidates) {
        const item = object(value);
        if (typeof item.id === 'string' && typeof item.summary === 'string' && item.summary.trim()) updates.set(item.id, summary(item.summary, 240));
      }
      if (!baseline.some(candidate => updates.has(candidate.id))) throw new Error();
      // The model cannot change evidence, ids, schedules, workspace, objective or execution boundaries.
      scan.status.candidates = baseline.map(candidate => ({ ...candidate, summary: updates.get(candidate.id) ?? candidate.summary }));
      return 'ok';
    } catch { return 'fallback'; }
  }

  async dispose(): Promise<void> {
    this.closed = true;
    for (const scan of this.scans.values()) scan.controller.abort();
    await Promise.allSettled([...this.scans.values()].map(scan => scan.task));
    this.scans.clear();
  }
}
