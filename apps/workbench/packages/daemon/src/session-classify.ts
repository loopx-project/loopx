import { open } from 'node:fs/promises';

const BOOTSTRAP = /^LoopX managed (?:heartbeat bootstrap(?: v[12])?|host bootstrap v1)(?:\r?\n|$)/;
const TEMP_STATE_FLAG = /--(?:registry|runtime-root)(?:\s+|=)["']?(?:\/private)?(?:\/tmp\/|\/var\/tmp\/|\/var\/folders\/)/;
const TEMP_PATH = /^(?:\/private)?(?:\/tmp\/|\/var\/tmp\/|\/var\/folders\/)/;
const GOAL_ID = /^[A-Za-z0-9][A-Za-z0-9._-]*$/;
const ACTIVATION = /(?:^|\s)heartbeat-prompt(?:\s+[^\x60]*?)?\s+--goal-id(?:\s+|=)["']?([A-Za-z0-9][A-Za-z0-9._-]*)(?=$|[\s"'])/;
const SCHEDULED_MESSAGE = /^\[Message\][^\n]*\bsender=scheduler\b[^\n]*\bcontent=/;

export interface GoalClue {
  goalId: string;
  kind: 'bootstrap' | 'activation';
}

function isTempPath(value: unknown): boolean {
  return typeof value === 'string' && TEMP_PATH.test(value.trim());
}

function guidedPacketGoal(content: string): GoalClue | null {
  if (!content.startsWith('{') || !content.includes('"loopx_start_goal_guided_v0"')) return null;
  try {
    const parsed = record(JSON.parse(content));
    if (parsed?.schema_version !== 'loopx_start_goal_guided_v0') return null;
    if (isTempPath(parsed.registry_path) || isTempPath(parsed.project) || isTempPath(parsed.runtime_root)) return null;
    const goal = record(parsed.goal);
    const goalId = typeof parsed.goal_id === 'string'
      ? parsed.goal_id.trim()
      : typeof goal?.id === 'string'
        ? goal.id.trim()
        : '';
    return GOAL_ID.test(goalId) ? { goalId, kind: 'activation' } : null;
  } catch {
    return null;
  }
}

function promptClues(prompt: string): GoalClue[] {
  const content = prompt.trim().replace(/^<USER_REQUEST>\s*/, '').replace(/\s*<\/USER_REQUEST>$/, '');
  const guided = guidedPacketGoal(content);
  if (guided) return [guided];
  const bootstrap = BOOTSTRAP.test(content);
  const lines = content.split(/\r?\n/);
  if (!bootstrap && lines.length !== 1) return [];
  const clues: GoalClue[] = [];
  for (const line of lines) {
    if (TEMP_STATE_FLAG.test(line)) continue;
    if (!bootstrap) {
      const command = /^\s*(?:'([^']+)'|"([^"]+)"|(\S+))\s/.exec(line);
      const executable = command && (command[1] ?? command[2] ?? command[3]).split(/[\\/]/).at(-1);
      if (executable !== 'loopx' && executable !== 'loopx.exe') continue;
    }
    const match = ACTIVATION.exec(line);
    if (match) clues.push({ goalId: match[1], kind: bootstrap ? 'bootstrap' : 'activation' });
  }
  return clues;
}

function record(value: unknown): Record<string, unknown> | undefined {
  return value !== null && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : undefined;
}

function userText(content: unknown): string[] {
  if (typeof content === 'string') return [content];
  if (!Array.isArray(content)) return [];
  return content.flatMap((item: unknown) => {
    const block = record(item);
    return (block?.type === 'text' || block?.type === 'input_text') && typeof block.text === 'string' ? [block.text] : [];
  });
}

function piToolActivationClues(content: unknown): GoalClue[] {
  if (!Array.isArray(content)) return [];
  const clues: GoalClue[] = [];
  for (const item of content) {
    const block = record(item);
    if (block?.type !== 'toolCall' || block.name !== 'loopx_goal_activate') continue;
    const args = record(block.arguments);
    if (!args || isTempPath(args.registry_path) || isTempPath(args.directory)) continue;
    const goalId = typeof args.goal_id === 'string'
      ? args.goal_id.trim()
      : typeof args.goalId === 'string'
        ? args.goalId.trim()
        : '';
    if (GOAL_ID.test(goalId)) clues.push({ goalId, kind: 'activation' });
  }
  return clues;
}

/** A missing decoder cannot establish that an existing binding is stale. */
function nativePromptTexts(row: Record<string, unknown>): { texts: string[]; clues: GoalClue[] } | undefined {
  if (row.type === 'USER_INPUT' && typeof row.content === 'string') return { texts: [row.content], clues: [] };
  if (row.type === 'SYSTEM_MESSAGE' && typeof row.content === 'string') {
    const message = row.content.trim().replace(/^<SYSTEM_MESSAGE>\s*/, '').replace(/\s*<\/SYSTEM_MESSAGE>$/, '');
    const scheduled = message.replace(SCHEDULED_MESSAGE, '');
    return { texts: BOOTSTRAP.test(scheduled) ? [scheduled] : [], clues: [] };
  }
  // Antigravity tool/assistant records also carry a step index and source.
  if (typeof row.step_index === 'number' && typeof row.source === 'string' &&
      row.source !== 'USER' && row.source !== 'USER_EXPLICIT') return { texts: [], clues: [] };
  if (row.type === 'response_item' || row.type === 'event_msg') {
    const payload = record(row.payload);
    if (typeof payload?.type !== 'string') return undefined;
    if (payload.type === 'message' && payload.role === 'user') return { texts: userText(payload.content), clues: [] };
    return { texts: payload.type === 'user_message' && typeof payload.message === 'string' ? [payload.message] : [], clues: [] };
  }
  if (row.type === 'user' || row.type === 'message') {
    const message = record(row.message);
    if (typeof message?.role !== 'string') return undefined;
    if (message.role === 'assistant') return { texts: [], clues: piToolActivationClues(message.content) };
    return { texts: !row.isMeta && message.role === 'user' ? userText(message.content) : [], clues: [] };
  }
  return undefined;
}

/** Only complete native JSONL records can contribute an activation. */
export function goalClues(text: string): { clues: GoalClue[]; understood: boolean } {
  const clues: GoalClue[] = [];
  let sawNativeRecord = false;
  let undecodedClue = false;
  for (const raw of text.split('\n')) {
    const line = raw.trim();
    if (!line) continue;
    if (!line.startsWith('{') || !line.endsWith('}')) {
      undecodedClue = true;
      continue;
    }
    const mayNameGoal = line.includes('heartbeat-prompt')
      || line.includes('loopx_goal_activate')
      || line.includes('loopx_start_goal_guided_v0')
      || line.includes('\\u');
    if (!mayNameGoal && sawNativeRecord) continue;
    try {
      const row = record(JSON.parse(line));
      const decoded = row && nativePromptTexts(row);
      if (decoded === undefined) {
        if (mayNameGoal) undecodedClue = true;
        continue;
      }
      sawNativeRecord = true;
      clues.push(...decoded.clues);
      for (const prompt of decoded.texts) clues.push(...promptClues(prompt));
    } catch {
      undecodedClue = true;
    }
  }
  return { clues, understood: sawNativeRecord && !undecodedClue };
}

/** The last Goal activated, with every distinct Goal in the order first seen. */
export function lastGoal(clues: GoalClue[]): { goalId: string; kind: GoalClue['kind']; all: string[] } | null {
  const last = clues.at(-1);
  if (!last) return null;
  return { ...last, all: [...new Set(clues.map((clue) => clue.goalId))] };
}

const HEAD_BYTES = 256 * 1024;
const TAIL_BYTES = 4 * 1024 * 1024;

/** Use the whole file when possible, otherwise keep only whole records at both ends. */
export async function readSessionEnds(path: string): Promise<{ firstLine: string; text: string; complete: boolean } | null> {
  const file = await open(path, 'r').catch(() => null);
  if (!file) return null;
  try {
    const before = await file.stat();
    if (!before.isFile()) return null;
    const complete = before.size <= HEAD_BYTES + TAIL_BYTES;
    const read = async (size: number, position: number) => {
      const bytes = Buffer.alloc(size);
      const { bytesRead } = await file.read(bytes, 0, size, position);
      return bytesRead === size ? bytes : null;
    };
    const head = await read(complete ? before.size : HEAD_BYTES, 0);
    if (head === null) return null;
    let text = head.toString('utf8');
    const firstLine = text.split('\n', 1)[0];
    if (!complete) {
      // Read one byte of overlap to tell a line boundary from the middle of a record.
      const tail = await read(TAIL_BYTES + 1, before.size - TAIL_BYTES - 1);
      if (tail === null) return null;
      const headEnd = head.lastIndexOf(10);
      const tailStart = tail.indexOf(10);
      text = (headEnd < 0 ? '' : head.subarray(0, headEnd + 1).toString('utf8')) +
        (tailStart < 0 ? '' : tail.subarray(tailStart + 1).toString('utf8'));
    }
    const after = await file.stat();
    if (after.size !== before.size || after.mtimeMs !== before.mtimeMs || after.ctimeMs !== before.ctimeMs) return null;
    return { firstLine, text, complete };
  } finally {
    await file.close();
  }
}
