/**
 * With the board's `progress.report` granted, agents say where their thread stands in one
 * protocol line at the end of a turn: `[进度] 待验收：说明`. The line stays in the reply the person
 * reads; the hub only reads it back. Agents can say the work needs more time, needs the person,
 * or is ready to check — never that it is done: the person marks that.
 */

import type { InjectionGate } from './injections.js';

/** `backlog` is the person's alone: agents cannot report it (see STAGES). */
export type ProgressStage = 'doing' | 'review' | 'blocked' | 'backlog';
export const PROGRESS_STAGES: readonly ProgressStage[] = ['backlog', 'doing', 'review', 'blocked'];

export interface ProgressReport {
  stage: ProgressStage;
  note: string;
  at: string;
  /** Set when the person placed the thread from its menu rather than the agent reporting. */
  by?: 'user';
}

/** Protocol words agents write; not translated. */
const STAGES = { 进行中: 'doing', 待验收: 'review', 需要你: 'blocked' } as const satisfies Record<string, ProgressStage>;
type ProgressWord = keyof typeof STAGES;
const LINE = /^\s*[*_`>-]*\s*\[进度\]\s*(进行中|待验收|需要你)\s*(?:[:：\-—]\s*)?(.*?)[*_`\s]*$/;
const MAX_NOTE = 200;
const MARK = '<loopx-context kind="progress">';
/** Marks from before the rename to loopx-context, still in older messages. */
const LEGACY_MARKS = ['<loochat-progress>', '<limi-progress>'];

/** Last protocol line, keeping the speaker's stage word for text-only surfaces. */
export function lastProgressLine(answer: string): { word: ProgressWord; note: string } | null {
  // Skip prose without allocating a line array for a long transcript.
  for (let end = answer.length; end > 0;) {
    const marker = answer.lastIndexOf('[进度]', end - 1);
    if (marker < 0) break;
    const start = answer.lastIndexOf('\n', marker) + 1;
    const next = answer.indexOf('\n', marker);
    const match = LINE.exec(answer.slice(start, next < 0 ? undefined : next));
    if (match) return { word: match[1] as ProgressWord, note: match[2].trim() };
    end = start;
  }
  return null;
}

export function parseProgress(answer: string): { stage: ProgressStage; note: string } | null {
  const line = lastProgressLine(answer);
  return line && { stage: STAGES[line.word], note: line.note.slice(0, MAX_NOTE) };
}

/** Appended to what the person sent, the way collaboration appends its own; never shown to them. */
const BLOCK = `${MARK}\n本轮结束时，在回复最后单独写一行进度：\n[进度] 进行中|待验收|需要你：一句话说明\n进行中：还有工作要做；待验收：你认为已经做完，请用户检查；需要你：没有用户就无法继续。是否完成由用户确认，不要说已完成。\n</loopx-context>`;

/** `gate` leaves the block out when the agent has it in view already. */
export function progressInstructions(text: string, gate?: InjectionGate): string {
  if (text.includes(MARK) || LEGACY_MARKS.some((mark) => text.includes(mark)) || gate?.('progress', BLOCK) === false) return text;
  return `${text}\n\n${BLOCK}`;
}
