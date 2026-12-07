import { replaceMessageTail, type StoredEvent } from './events.js';
import { userRequest } from './context-history.js';

/**
 * Lightweight 0-token context helpers:
 * - `buildForkAnchor`: paired Q&A progress anchor injected on a lightweight fork's first turn.
 * - `handoverBrief` / `synthesizeBrief`: read-only plain-text brief for the "Copy handover" action.
 */

/** What one diff-carrying tool event changed: paths, in order, without duplicates. */
function changedFiles(events: StoredEvent[]): string[] {
  const seen = new Set<string>();
  const paths: string[] = [];
  for (const ev of events) {
    if (!ev.type.startsWith('tool.')) continue;
    const content = (ev.data.content ?? []) as Array<Record<string, unknown>>;
    for (const item of content) {
      if (item.type !== 'diff' || typeof item.path !== 'string') continue;
      if (!seen.has(item.path)) {
        seen.add(item.path);
        paths.push(item.path);
      }
    }
  }
  return paths;
}

/** The assistant text of a stretch of events, joined from its fragments. */
export function turnMessage(events: StoredEvent[]): string {
  return events.reduce((text, event) => event.type === 'message.replace'
    ? replaceMessageTail(text, event.data)
    : event.type === 'message.delta' && typeof event.data.text === 'string' ? text + event.data.text : text, '');
}

const trunc = (s: string, n: number): string => (s.length > n ? `${s.slice(0, n)}…` : s);

/** What the event log can say about a thread, leaving out hub control turns. */
function logFacts(events: StoredEvent[]) {
  const skippedTurns = new Set(
    events.filter((e) => e.type === 'turn.started' && (e.data.handover || e.data.control)).map((e) => e.turnId as string),
  );
  const asks = events
    .filter((e) => e.type === 'turn.started' && !e.data.handover && !e.data.control)
    .map((e) => String(e.data.displayText ?? e.data.text ?? '').trim())
    .filter(Boolean);
  const turnIds = [...new Set(events.filter((e) => e.turnId && !skippedTurns.has(e.turnId)).map((e) => e.turnId as string))];
  const lastTurnEvents = turnIds.length ? events.filter((e) => e.turnId === turnIds[turnIds.length - 1]) : [];
  const lastError = [...events].reverse().find((e) => e.type === 'turn.error');
  const lastFailed = lastTurnEvents.some((e) => e.type === 'turn.error');
  const plan = [...events].reverse().find((e) => e.type === 'plan.updated');
  return {
    asks,
    lastFailed,
    lastAnswer: turnMessage(lastTurnEvents).trim(),
    why: lastError ? [lastError.data.code, lastError.data.error].filter(Boolean).join('：') : '',
    plan: (plan?.data.entries ?? []) as Array<Record<string, unknown>>,
    files: changedFiles(events),
  };
}

/** Read-only plain-text handover brief for copying to another tool or agent. */
export function handoverBrief(info: {
  threadId: string;
  from: string;
  cwd: string;
  worktree?: { root: string; branch: string | null } | null;
  lead?: boolean;
}): string {
  const place = info.worktree
    ? `${info.cwd}（worktree ${info.worktree.root}，分支 ${info.worktree.branch ?? '游离 HEAD'}）`
    : info.cwd;
  return [
    '# 接手',
    '',
    `你接手 ${info.from} 在 hub 对话 ${info.threadId} 里的任务，看不到原对话。需要时自己读（找不到 loopx-context 就用 "$LOOPX_WORKBENCH_BIN_DIR/loopx-context"）：`,
    `- \`loopx-context history ${info.threadId} --turns 6\`：按轮读成对问答和工具调用`,
    '',
    `工作目录 ${place}。沿用它和未提交的改动，先用 git status、git diff 对齐现状再继续。`,
    ...(info.lead ? ['', '你现在是本次协作的主控：成员的结果会投给你，用 `loopx-context status` 查看成员和未交回的任务。'] : []),
  ].join('\n');
}

/** A few lines of where the thread stood, for the copyable brief. The rest is in `loopx-context history`. */
export function synthesizeBrief(events: StoredEvent[]): string {
  const { asks, lastFailed, lastAnswer, why, plan, files } = logFacts(events);
  const ask = lastFailed ? asks.at(-2) : asks.at(-1);
  const open = plan.filter((en) => en.status !== 'completed').slice(0, 5);
  const lines = [
    ...(ask ? [`- 最近的要求：${trunc(ask.replace(/\s+/g, ' '), 200)}`] : []),
    ...(lastAnswer ? [`- 最后的回答：${trunc(lastAnswer.replace(/\s+/g, ' '), 300)}`] : []),
    ...(open.length ? [`- 未完成的计划：${open.map((en) => trunc(String(en.content ?? ''), 80)).join('；')}`] : []),
    ...(files.length ? [`- 改过的文件：${files.slice(0, 8).join('、')}${files.length > 8 ? ` 等 ${files.length} 个` : ''}`] : []),
    ...(why ? [`- 中断原因：${trunc(why, 160)}`] : []),
  ];
  return lines.length ? ['## 进度（hub 从记录整理，可能不全）', ...lines].join('\n') : '';
}

/** One segment of a thread's lineage, used by read-only history snapshots and references. */
export interface ChainSegment {
  id: string;
  title: string;
  updatedAt: string;
  archived: boolean;
  preview?: string | null;
  lowerSeq?: number;
  upperSeq?: number;
}

/** The mark of the 0-token lightweight fork continuation anchor block. */
export const FORK_ANCHOR_MARK = '<loopx-context kind="fork-anchor">';

/**
 * 0-Token continuation anchor assembled directly from the source thread's hub event log
 * (zero LLM calls). Captures modified files, open plan entries, and the last 3 turns as paired
 * user/assistant Q&A alongside a paired `loopx-context history --turns 6` pointer.
 */
export function buildForkAnchor(
  source: {
    id: string;
    title: string;
    cwd: string;
    worktree?: { root: string; branch: string | null } | null;
  },
  events: StoredEvent[],
): string | null {
  const turns = new Map<string, StoredEvent[]>();
  const turnOrder: string[] = [];
  for (const ev of events) {
    if (!ev.turnId) continue;
    let list = turns.get(ev.turnId);
    if (!list) {
      list = [];
      turns.set(ev.turnId, list);
      turnOrder.push(ev.turnId);
    }
    list.push(ev);
  }
  const realTurns: Array<{ index: number; ask: string; answer: string; error: string }> = [];
  let seqIndex = 0;
  for (const turnId of turnOrder) {
    const evs = turns.get(turnId)!;
    const start = evs.find((e) => e.type === 'turn.started');
    if (!start || start.data.handover || start.data.control || start.data.background) continue;
    const ask = userRequest(start.data).replace(/\s+/g, ' ').trim();
    const answer = turnMessage(evs).replace(/\s+/g, ' ').trim();
    const err = [...evs].reverse().find((e) => e.type === 'turn.error');
    const error = err ? [err.data.code, err.data.message ?? err.data.error].filter(Boolean).join('：') : '';
    if (!ask && !answer && !error) continue;
    seqIndex += 1;
    realTurns.push({ index: seqIndex, ask, answer, error });
  }
  const files = changedFiles(events);
  const plan = [...events].reverse().find((e) => e.type === 'plan.updated');
  const openPlan = ((plan?.data.entries ?? []) as Array<Record<string, unknown>>)
    .filter((en) => en.status !== 'completed')
    .slice(0, 5);
  if (!realTurns.length && !files.length && !openPlan.length) return null;

  const place = source.worktree
    ? `${source.cwd}（worktree ${source.worktree.root}，分支 ${source.worktree.branch ?? '游离 HEAD'}）`
    : source.cwd;
  const recent = realTurns.slice(-3);
  const lines: string[] = [
    FORK_ANCHOR_MARK,
    `# 来源会话最近进度锚点（0-Token 规则整理，共 ${realTurns.length} 轮）`,
    `- 来源会话：${source.title}（id: ${source.id}）`,
    `- 工作目录：${place}`,
    ...(files.length ? [`- 已改动文件（${files.length} 个）：${files.slice(0, 10).join('、')}${files.length > 10 ? ` 等 ${files.length} 个` : ''}`] : []),
    ...(openPlan.length ? [`- 未完成计划：${openPlan.map((en) => trunc(String(en.content ?? ''), 80)).join('；')}`] : []),
  ];
  if (recent.length) {
    lines.push('', `## 最近 ${recent.length} 轮问答要点`);
    for (const item of recent) {
      lines.push(`### 第 ${item.index} 轮`);
      if (item.ask) lines.push(`- 用户：${trunc(item.ask, 400)}`);
      lines.push(`- 助手：${item.answer ? trunc(item.answer, 650) : '（工具执行/无正文）'}`);
      if (item.error) lines.push(`- 中断原因：${trunc(item.error, 160)}`);
    }
  }
  lines.push(
    '',
    `说明：若本轮是接着来源会话继续做，请直接基于以上锚点继续，并按需运行 \`loopx-context history ${source.id} --turns 6\` 读取更早轮次的成对问答（不要只靠 \`--user-inputs\` 猜结论；\`--user-inputs\` 仅作轮次目录用于定位 \`--turn <turnId>\`）。若本轮开启的是全新独立话题，可忽略上述锚点。`,
    '</loopx-context>',
  );
  return lines.join('\n');
}
