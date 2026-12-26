import { t } from '../i18n';
import { shortenPaths } from '../paths';
import { isSubagentSpawnTool } from '../../../daemon/src/subagent-tool';
import {
  STEWARD_NOISE_STATUS_LABELS,
  stripStewardStatusActorPrefix,
} from '../i18n/steward-status-noise';
import type { ManagerTurnState } from './manager';
import type { ManagerWorkStep } from './manager-steps';

export type WorkStepVisualState = 'running' | 'completed' | 'failed' | 'unknown';
export type WorkStepActivityKind = 'read' | 'search' | 'execute' | 'edit' | 'tool';

export interface FormattedWorkStep {
  step: ManagerWorkStep;
  title: string;
  /** Unshortened title kept for tooltip hover when workspace roots shorten `title`. */
  fullTitle?: string;
  /** Activity icon kind shared with ThreadView's ActivityIcon. */
  activityKind: WorkStepActivityKind;
  /** True when rawDetail is a shell command (rendered with `$ ` prefix in StepDetail). */
  isShellCommand: boolean;
  /** Raw command, query or tool detail revealed on click. */
  rawDetail: string | null;
  /** Complete original target when a long filename or file path is shown above rawDetail. */
  fullTarget: string | null;
  /** Shortened display text for `fullTarget` relative to workspace roots. */
  displayTarget?: string | null;
  /** True when `fullTarget` is a concrete file path that can be opened or copied. */
  isFileTarget?: boolean;
  /** Semantic key used to fold consecutive identical read-only / tool steps. */
  groupKey: string;
  mergeable: boolean;
}

export interface StewardWorkStepGroup {
  id: string;
  groupKey: string;
  title: string;
  fullTitle?: string;
  activityKind: WorkStepActivityKind;
  state: WorkStepVisualState;
  exitCode?: number;
  items: FormattedWorkStep[];
  expandable: boolean;
}

function canonicalStatusKey(raw: string): string {
  return raw
    .trim()
    .replace(/\s+/g, ' ')
    .replace(/[.。…]+$/g, '')
    .trim()
    .toLowerCase();
}

/** True when a status label is pure protocol-ack / heartbeat noise with no user-facing delta. */
export function isNoiseStatusLabel(raw: string): boolean {
  const key = canonicalStatusKey(raw);
  return !key || STEWARD_NOISE_STATUS_LABELS.has(key);
}

/** Strips repetitive "Agent " prefixes so single-line progress stays crisp and natural. */
export function normalizeStatusLabel(raw: string): string {
  const clean = raw.trim().replace(/\s+/g, ' ');
  return clean ? stripStewardStatusActorPrefix(clean) : '';
}

/** Drops protocol-ack noise and folds consecutive identical status labels. */
export function filterStewardStatusSteps(steps: readonly string[]): string[] {
  const out: string[] = [];
  for (const raw of steps) {
    if (isNoiseStatusLabel(raw)) continue;
    const label = normalizeStatusLabel(raw);
    if (!label) continue;
    if (out.length === 0 || out[out.length - 1] !== label) {
      out.push(label);
    }
  }
  return out;
}

/** Returns the latest meaningful status label, or null if all labels were protocol-ack noise. */
export function pickLatestStatusLabel(steps: readonly string[]): string | null {
  const filtered = filterStewardStatusSteps(steps);
  return filtered.length > 0 ? filtered[filtered.length - 1]! : null;
}

function runningLabelForStep(step: ManagerWorkStep): string {
  switch (step.kind) {
    case 'command':
      return t('loopx.workSteps.runningCommand');
    case 'tool':
      return t('loopx.workSteps.runningTool');
    case 'search':
      return t('loopx.workSteps.runningSearch');
    case 'file_change':
      return t('loopx.workSteps.runningFileChange');
    default:
      return t('loopx.workSteps.working');
  }
}

/**
 * Resolves the single headline phrase for the unified steward execution progress bar.
 * Never invents live activity when `live` is false.
 */
export function resolveStewardProgressLabel({
  statusSteps = [],
  workSteps = [],
  live,
  stopping = false,
  turnState,
}: {
  statusSteps?: readonly string[];
  workSteps?: readonly ManagerWorkStep[];
  live: boolean;
  stopping?: boolean;
  turnState?: ManagerTurnState;
}): string | null {
  if (stopping || turnState === 'stopping') return t('loopx.stopping');
  if (turnState === 'sending') return t('loopx.stewardSending');
  if (!live) {
    if (workSteps.some(step => step.state === 'running')) {
      return t('loopx.workSteps.unknown');
    }
    return null;
  }
  const latestStatus = pickLatestStatusLabel(statusSteps);
  if (latestStatus) return latestStatus;
  if (workSteps.length > 0) {
    const active = [...workSteps].reverse().find(step => step.state === 'running') ?? workSteps[workSteps.length - 1]!;
    return runningLabelForStep(active);
  }
  if (statusSteps.length > 0) {
    return t('loopx.workSteps.working');
  }
  if (turnState === 'streaming') {
    return t('loopx.stewardThinking');
  }
  return null;
}

function stripQuotes(token: string): string {
  if ((token.startsWith("'") && token.endsWith("'")) || (token.startsWith('"') && token.endsWith('"'))) {
    return token.slice(1, -1);
  }
  return token;
}

/** Lightweight shell tokenizer supporting single/double quotes and backslash escapes. */
function splitShellTokens(input: string): string[] {
  const tokens: string[] = [];
  let current = '';
  let quote: "'" | '"' | null = null;
  let escaped = false;
  for (let i = 0; i < input.length; i++) {
    const ch = input[i]!;
    if (escaped) {
      current += ch;
      escaped = false;
      continue;
    }
    if (ch === '\\' && quote !== "'") {
      escaped = true;
      continue;
    }
    if (quote) {
      if (ch === quote) quote = null;
      else current += ch;
      continue;
    }
    if (ch === "'" || ch === '"') {
      quote = ch;
      continue;
    }
    if (/\s/.test(ch)) {
      if (current) {
        tokens.push(current);
        current = '';
      }
      continue;
    }
    current += ch;
  }
  if (current) tokens.push(current);
  return tokens;
}

/** Strips leading `cd <dir> &&` and inline `VAR=val` prefixes so the actual verb is visible. */
function unwrapShellPrefix(command: string): string {
  let text = command.trim();
  // Unwrap chained `cd ... && ` or `cd ... ; `
  const cdMatch = text.match(/^cd\s+(?:'[^']*'|"[^"]*"|\S+)\s*(?:&&|;)\s*(.+)$/);
  if (cdMatch?.[1]) text = cdMatch[1].trim();
  // Strip leading env vars like `LC_ALL=C ...`
  while (/^[A-Za-z_][A-Za-z0-9_]*=\S*\s+/.test(text)) {
    text = text.replace(/^[A-Za-z_][A-Za-z0-9_]*=\S*\s+/, '').trim();
  }
  return text;
}

function isPlaceholderPath(value: string): boolean {
  const clean = stripQuotes(value).trim();
  return !clean || clean === '.' || clean === '..' || clean === '-' || clean === '[local-path]' || clean === './[local-path]';
}

function extractReadableFilename(raw: string): string | null {
  const clean = stripQuotes(raw).trim().replace(/\/+$/, '');
  if (isPlaceholderPath(clean)) return null;
  const parts = clean.split(/[\\/]/).filter(Boolean);
  const last = parts[parts.length - 1];
  if (!last || isPlaceholderPath(last)) return null;
  return last;
}

const REGEX_META = /[|\\^$*+?()[\]{}]/;

function humanizeSearchQuery(raw: string): string {
  const clean = stripQuotes(raw).trim();
  if (!clean || isPlaceholderPath(clean)) {
    return t('loopx.workSteps.actionSearchGeneric');
  }
  if (REGEX_META.test(clean)) {
    const branches = clean.split('|');
    for (const branch of branches) {
      const candidate = branch
        .replace(/\\[bBsSwWdD]/g, ' ')
        .replace(/[\\^$*+?()[\]{}.,:;'"`]/g, ' ')
        .replace(/\s+/g, ' ')
        .trim();
      if (!candidate) continue;
      const firstToken = candidate.split(' ').find(tok => /[\u4e00-\u9fff\u3040-\u30ff]/.test(tok) || tok.length >= 2);
      if (firstToken) {
        const clipped = firstToken.length > 24 ? `${firstToken.slice(0, 23)}…` : firstToken;
        return t('loopx.workSteps.actionSearchTopic', clipped);
      }
    }
    return t('loopx.workSteps.actionSearchGeneric');
  }
  const clipped = clean.length > 36 ? `${clean.slice(0, 35)}…` : clean;
  return t('loopx.workSteps.actionSearch', clipped);
}

const HEAD_TAIL_VALUE_FLAGS = new Set(['-n', '-c', '--lines', '--bytes']);
const NL_VALUE_FLAGS = new Set(['-b', '-d', '-f', '-h', '-i', '-l', '-n', '-s', '-v', '-w']);
const SED_VALUE_FLAGS = new Set(['-e', '-f']);
const SEARCH_VALUE_FLAGS = new Set(['-g', '--glob', '-t', '--type', '-T', '--type-not', '-A', '-B', '-C', '-m', '--max-count', '-f', '--file', '--max-depth']);

function extractReadOperand(bin: string, args: readonly string[]): string | null {
  let skipNext = false;
  let hasExplicitSedExpr = false;
  let skippedSedExpr = false;
  for (const arg of args) {
    if (skipNext) {
      skipNext = false;
      continue;
    }
    if (arg === '--') continue;
    if (arg === '|' || arg === '&&' || arg === ';' || arg === '2>/dev/null') break;
    if (arg.startsWith('-')) {
      if ((bin === 'head' || bin === 'tail') && HEAD_TAIL_VALUE_FLAGS.has(arg)) {
        skipNext = true;
      } else if (bin === 'nl' && NL_VALUE_FLAGS.has(arg)) {
        skipNext = true;
      } else if (bin === 'sed' && SED_VALUE_FLAGS.has(arg)) {
        hasExplicitSedExpr = true;
        skipNext = true;
      }
      continue;
    }
    if (bin === 'sed' && !hasExplicitSedExpr && !skippedSedExpr) {
      skippedSedExpr = true;
      continue;
    }
    return arg;
  }
  return null;
}

function extractSearchPattern(args: readonly string[]): string | null {
  let skipNext = false;
  let nextIsPattern = false;
  for (const arg of args) {
    if (nextIsPattern) return arg;
    if (skipNext) {
      skipNext = false;
      continue;
    }
    if (arg === '-e' || arg === '--regexp') {
      nextIsPattern = true;
      continue;
    }
    if (arg === '--') continue;
    if (arg === '|' || arg === '&&' || arg === ';') break;
    if (arg.startsWith('-')) {
      if (SEARCH_VALUE_FLAGS.has(arg)) skipNext = true;
      continue;
    }
    return arg;
  }
  return null;
}

function extractFirstPathArg(args: readonly string[]): string | null {
  for (const arg of args) {
    if (arg === '|' || arg === '&&' || arg === ';') break;
    if (arg.startsWith('-')) continue;
    return arg;
  }
  return null;
}

function formatShellCommand(
  rawCommand: string,
): { title: string; activityKind: WorkStepActivityKind; mergeable: boolean; groupKey: string } | null {
  const unwrapped = unwrapShellPrefix(rawCommand);
  const tokens = splitShellTokens(unwrapped);
  if (tokens.length === 0) return null;
  const bin = tokens[0]!.split('/').pop()?.toLowerCase() ?? '';
  const args = tokens.slice(1);

  if (['cat', 'head', 'tail', 'sed', 'nl', 'less', 'more', 'bat', 'wc'].includes(bin)) {
    const operand = extractReadOperand(bin, args);
    const filename = operand ? extractReadableFilename(operand) : null;
    const title = filename ? t('loopx.workSteps.actionRead', filename) : t('loopx.workSteps.actionReadFile');
    return { title, activityKind: 'read', mergeable: true, groupKey: `read:${filename ?? 'file'}` };
  }

  if (['rg', 'grep', 'egrep', 'fgrep', 'ag', 'ack'].includes(bin)) {
    const pattern = extractSearchPattern(args);
    const title = humanizeSearchQuery(pattern ?? '');
    return { title, activityKind: 'search', mergeable: true, groupKey: `search:${title}` };
  }

  if (['ls', 'll', 'tree', 'find', 'fd'].includes(bin)) {
    const dirArg = extractFirstPathArg(args);
    const name = dirArg ? extractReadableFilename(dirArg) : null;
    const title = name ? t('loopx.workSteps.actionList', name) : t('loopx.workSteps.actionListDir');
    return { title, activityKind: 'search', mergeable: true, groupKey: `list:${name ?? 'dir'}` };
  }

  if (bin === 'git') {
    const sub = (args.find(a => !a.startsWith('-')) ?? '').toLowerCase();
    if (sub === 'status') {
      const title = t('loopx.workSteps.actionCheckWorkspace');
      return { title, activityKind: 'execute', mergeable: true, groupKey: 'git:status' };
    }
    if (sub === 'diff') {
      const title = t('loopx.workSteps.actionGitDiff');
      return { title, activityKind: 'execute', mergeable: true, groupKey: 'git:diff' };
    }
    if (sub === 'log' || sub === 'show') {
      const title = t('loopx.workSteps.actionGitLog');
      return { title, activityKind: 'execute', mergeable: true, groupKey: 'git:log' };
    }
    if (sub === 'branch' || sub === 'rev-parse' || sub === 'worktree') {
      const title = t('loopx.workSteps.actionGitBranch');
      return { title, activityKind: 'execute', mergeable: true, groupKey: 'git:branch' };
    }
    if (sub === 'grep') {
      const idx = args.indexOf(sub);
      const pattern = extractSearchPattern(args.slice(idx + 1));
      const title = humanizeSearchQuery(pattern ?? '');
      return { title, activityKind: 'search', mergeable: true, groupKey: `search:${title}` };
    }
  }

  if (bin === 'loopx') {
    const sub = (args.find(a => !a.startsWith('-')) ?? '').toLowerCase();
    if (sub === 'status') {
      const title = t('loopx.workSteps.actionReadLoopxStatus');
      return { title, activityKind: 'read', mergeable: true, groupKey: 'loopx:status' };
    }
  }

  const lower = unwrapped.toLowerCase();
  if (/\b(?:pytest|vitest|jest)\b|\b(?:npm|pnpm|yarn)\s+(?:run\s+)?test\b|\b(?:node|tsx)\s+--test\b|\b(?:cargo|go)\s+test\b/.test(lower)) {
    const title = t('loopx.workSteps.actionRunTests');
    return { title, activityKind: 'execute', mergeable: false, groupKey: 'cmd:test' };
  }
  if (/\b(?:npm|pnpm|yarn)\s+run\s+(?:build|typecheck)\b|\bvite\s+build\b|\btsc\b/.test(lower)) {
    const title = t('loopx.workSteps.actionBuildCheck');
    return { title, activityKind: 'execute', mergeable: false, groupKey: 'cmd:build' };
  }

  return null;
}

const KNOWN_TOOL_KEYS: ReadonlyArray<[RegExp, () => string, string, boolean, WorkStepActivityKind]> = [
  [/(?:^|[_.-])manager[_.-]read$/i, () => t('loopx.workSteps.toolManagerRead'), 'tool:manager_read', true, 'read'],
  [/(?:^|[_.-])manager[_.-]write$/i, () => t('loopx.workSteps.toolManagerWrite'), 'tool:manager_write', false, 'edit'],
  [/(?:^|[_.-])goal[_.-]status$/i, () => t('loopx.workSteps.toolGoalStatus'), 'tool:goal_status', true, 'read'],
  [/(?:^|[_.-])goal[_.-]read$/i, () => t('loopx.workSteps.toolGoalRead'), 'tool:goal_read', true, 'read'],
  [/(?:^|[_.-])sessions?[_.-]find$/i, () => t('loopx.workSteps.toolSessionsFind'), 'tool:sessions_find', true, 'search'],
  [/(?:^|[_.-])sessions?[_.-]read$/i, () => t('loopx.workSteps.toolSessionsRead'), 'tool:sessions_read', true, 'read'],
  [/(?:^|[_.-])todos?[_.-](?:list|read)$/i, () => t('loopx.workSteps.toolTodoRead'), 'tool:todo_read', true, 'read'],
  [/(?:^|[_.-])memory[_.-]recall$/i, () => t('loopx.workSteps.toolMemoryRecall'), 'tool:memory_recall', true, 'search'],
];

export interface FormatWorkStepOptions {
  /** Keep consecutive subagent spawn steps unmerged when rendering inline subagent cards. */
  keepSubagentStepsSeparate?: boolean;
}

function formatToolStep(
  rawTitle: string,
  opts?: FormatWorkStepOptions,
): { title: string; groupKey: string; mergeable: boolean; activityKind: WorkStepActivityKind } {
  const parts = rawTitle.split(/\s*·\s*|\//).map(s => s.trim()).filter(Boolean);
  const toolName = parts[parts.length - 1] ?? rawTitle.trim();
  for (const [pattern, label, groupKey, mergeable, activityKind] of KNOWN_TOOL_KEYS) {
    if (pattern.test(toolName)) {
      return { title: label(), groupKey, mergeable, activityKind };
    }
  }
  if (!toolName) {
    const fallback = t('loopx.workSteps.untitled');
    return { title: fallback, groupKey: `tool:${fallback}`, mergeable: true, activityKind: 'tool' };
  }
  if (opts?.keepSubagentStepsSeparate && isSubagentSpawnTool(toolName)) {
    return {
      title: t('loopx.workSteps.actionToolCall', toolName),
      groupKey: `subagent:${toolName.toLowerCase()}`,
      mergeable: false,
      activityKind: 'tool',
    };
  }
  return {
    title: t('loopx.workSteps.actionToolCall', toolName),
    groupKey: `tool:${toolName.toLowerCase()}`,
    mergeable: true,
    activityKind: 'tool',
  };
}

function isClickableFilePath(step: ManagerWorkStep, target: string): boolean {
  const clean = target.trim();
  if (!clean || clean === '[local-path]' || clean === './[local-path]' || /[\s|;&<>'"`]/.test(clean)) return false;
  if (step.kind === 'file_change' || (step.kind === 'command' && step.verb === 'read')) {
    return /^(?:\/|\.\.?\/|~\/)/.test(clean) || clean.includes('/') || /\.[a-z0-9]{1,10}(?::\d+(?::\d+)?)?$/i.test(clean);
  }
  return /^(?:\/|\.\.?\/|~\/)/.test(clean) || (clean.includes('/') && /\.[a-z0-9]{1,10}(?::\d+(?::\d+)?)?$/i.test(clean));
}

function normalizeRoots(roots?: readonly string[]): string[] {
  if (!roots?.length) return [];
  return roots.map(root => root.trim()).filter(root => root && root !== '/');
}

/** Transforms a raw Core ManagerWorkStep into a scannable single-line label plus expandable detail. */
export function formatWorkStepDisplay(
  step: ManagerWorkStep,
  roots?: readonly string[],
  opts?: FormatWorkStepOptions,
): FormattedWorkStep {
  const rawTitle = step.title.trim();
  const explicitDetail = step.detail?.trim() || null;
  const rootList = normalizeRoots(roots);

  let displayTitle = rawTitle || t('loopx.workSteps.untitled');
  let groupKey = `${step.kind}:${displayTitle}`;
  let mergeable = false;
  let activityKind: WorkStepActivityKind = 'execute';
  const isShellCommand = step.kind === 'command';

  if (step.kind === 'tool') {
    const formatted = formatToolStep(rawTitle, opts);
    displayTitle = formatted.title;
    groupKey = formatted.groupKey;
    mergeable = formatted.mergeable;
    activityKind = formatted.activityKind;
  } else if (step.kind === 'file_change') {
    const filename = extractReadableFilename(rawTitle) ?? (rawTitle || t('loopx.workSteps.untitled'));
    displayTitle = step.count && step.count > 1
      ? t('loopx.workSteps.actionEditFiles', filename, step.count)
      : t('loopx.workSteps.actionEditFile', filename);
    groupKey = `file_change:${filename}`;
    mergeable = false;
    activityKind = 'edit';
  } else if (step.kind === 'search') {
    displayTitle = humanizeSearchQuery(rawTitle);
    groupKey = `web_search:${displayTitle}`;
    mergeable = true;
    activityKind = 'search';
  } else if (step.kind === 'command') {
    if (step.verb === 'read') {
      const fromTitle = extractReadableFilename(rawTitle);
      const fromDetail = !fromTitle && explicitDetail ? formatShellCommand(explicitDetail) : null;
      if (fromTitle) {
        displayTitle = t('loopx.workSteps.actionRead', fromTitle);
        groupKey = `read:${fromTitle}`;
      } else if (fromDetail) {
        displayTitle = fromDetail.title;
        groupKey = fromDetail.groupKey;
      } else {
        displayTitle = t('loopx.workSteps.actionReadFile');
        groupKey = 'read:file';
      }
      mergeable = true;
      activityKind = 'read';
    } else if (step.verb === 'search') {
      displayTitle = humanizeSearchQuery(rawTitle);
      groupKey = `search:${displayTitle}`;
      mergeable = true;
      activityKind = 'search';
    } else if (step.verb === 'list') {
      const name = extractReadableFilename(rawTitle);
      displayTitle = name ? t('loopx.workSteps.actionList', name) : t('loopx.workSteps.actionListDir');
      groupKey = `list:${name ?? 'dir'}`;
      mergeable = true;
      activityKind = 'search';
    } else {
      const shell = formatShellCommand(rawTitle);
      if (shell) {
        displayTitle = shell.title;
        groupKey = shell.groupKey;
        mergeable = shell.mergeable;
        activityKind = shell.activityKind;
      } else {
        // Keep already human-readable non-shell titles intact (e.g. "Read synthetic fixture").
        displayTitle = rawTitle || t('loopx.workSteps.untitled');
        groupKey = `command:${displayTitle}`;
        mergeable = false;
        activityKind = 'execute';
      }
    }
  }

  const shortenedTitle = rootList.length ? shortenPaths(displayTitle, rootList) : displayTitle;

  // Always preserve the original command/tool identity on click when the headline was simplified.
  const rawDetail = explicitDetail ?? (rawTitle && displayTitle !== rawTitle ? rawTitle : null);
  const rawIsFileTarget = isClickableFilePath(step, rawTitle);
  const hasExplicitFileTarget = rawIsFileTarget && (rawTitle.includes('/') || step.kind === 'file_change');
  const fullTarget = (rawTitle.length > 44 && (!rawDetail || !rawDetail.includes(rawTitle))) || hasExplicitFileTarget
    ? rawTitle
    : null;
  const displayTarget = fullTarget
    ? (rootList.length ? shortenPaths(fullTarget, rootList) : fullTarget)
    : null;
  const isFileTarget = Boolean(fullTarget && isClickableFilePath(step, fullTarget));

  return {
    step,
    title: shortenedTitle,
    ...(shortenedTitle !== displayTitle ? { fullTitle: displayTitle } : {}),
    activityKind,
    isShellCommand,
    rawDetail,
    fullTarget,
    displayTarget,
    isFileTarget,
    groupKey,
    mergeable,
  };
}

function visualStateOf(step: ManagerWorkStep, live: boolean): WorkStepVisualState {
  if (step.state === 'running' && !live) return 'unknown';
  return step.state;
}

/**
 * Folds consecutive identical read-only / tool calls (e.g. repeated `loopx_manager_read`) into a
 * single row with a count badge (`×2`), while keeping every failed or unconfirmed step distinct.
 */
export function groupStewardWorkSteps(
  steps: readonly ManagerWorkStep[],
  live: boolean,
  roots?: readonly string[],
  opts?: FormatWorkStepOptions,
): StewardWorkStepGroup[] {
  const groups: StewardWorkStepGroup[] = [];
  for (const step of steps) {
    const formatted = formatWorkStepDisplay(step, roots, opts);
    const state = visualStateOf(step, live);
    const prev = groups[groups.length - 1];
    const canMerge =
      Boolean(prev) &&
      // Timed rows must show each call's elapsed time on the first group click.
      step.duration_ms === undefined && prev!.items[0]!.step.duration_ms === undefined &&
      formatted.mergeable &&
      prev!.items[0]!.mergeable &&
      prev!.groupKey === formatted.groupKey &&
      prev!.state !== 'failed' &&
      prev!.state !== 'unknown' &&
      state !== 'failed' &&
      state !== 'unknown';

    if (canMerge && prev) {
      prev.items.push(formatted);
      if (state === 'running') prev.state = 'running';
      prev.expandable = true;
    } else {
      groups.push({
        id: step.id,
        groupKey: formatted.groupKey,
        title: formatted.title,
        ...(formatted.fullTitle ? { fullTitle: formatted.fullTitle } : {}),
        activityKind: formatted.activityKind,
        state,
        exitCode: step.exit_code,
        items: [formatted],
        expandable: Boolean(formatted.rawDetail || formatted.fullTarget),
      });
    }
  }
  return groups;
}
