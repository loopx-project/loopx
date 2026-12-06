import { open, stat } from 'node:fs/promises';

/** The heading of the loader a LoopX heartbeat saves into a host, v1 and v2. */
const BOOTSTRAP = /LoopX managed heartbeat bootstrap/;
/** `--goal-id <id>`, quoted or not, also inside a JSON-escaped transcript line. */
const GOAL_FLAG = /--goal-id(?:\s+|=)\\?["']?([A-Za-z0-9][A-Za-z0-9._-]*)/g;
/** Ephemeral test registries/runtime roots in /tmp or /var/folders never count as live Goal sessions. */
const TEMP_STATE_FLAG = /--(?:registry|runtime-root)(?:\s+|=)\\?["']?(?:\/private)?(?:\/tmp\/|\/var\/tmp\/|\/var\/folders\/)/;
/** LoopX Chat / Steward manager conversations sit outside any single Goal loop. */
const MANAGER_WORKSPACE_SEGMENT = /(?:^|[\\/])manager-workspaces(?:[\\/]|$)/;
const MANAGER_SESSION_PROMPT = /Serve as the user's global LoopX manager, independent of the currently selected Goal or project|You are the owner's capable assistant inside LoopX Chat\./;
/** Antigravity background command notifications and peer/subagent messages share `SYSTEM_MESSAGE` with scheduled wakeups. */
const AGY_BACKGROUND_TASK_OUTPUT = /\bTask id "[^"]+" (?:finished|was canceled) with result:/;
const AGY_PEER_SENDER = /\[Message\][^\n]*\bsender=[0-9a-f-]{36}\s/i;
/** How far before the flag the command or the bootstrap heading may sit. */
const LOOKBACK = 1500;

export interface GoalClue {
  goalId: string;
  /** `bootstrap`: the heartbeat loader text; `activation`: a `loopx … heartbeat-prompt … --goal-id` command. */
  kind: 'bootstrap' | 'activation';
}

/** Whether `cwd` is a LoopX Chat / Steward manager workspace (`.../manager-workspaces/<id>`), never a Goal loop. */
export function isManagerWorkspaceCwd(cwd: string | null | undefined): boolean {
  return Boolean(cwd && MANAGER_WORKSPACE_SEGMENT.test(cwd));
}

function promptClues(text: string): GoalClue[] {
  const normalized = text.replace(/\\r\\n/g, '\n').replace(/\\n/g, '\n');
  const clues: GoalClue[] = [];
  for (const match of normalized.matchAll(GOAL_FLAG)) {
    const before = normalized.slice(Math.max(0, match.index - LOOKBACK), match.index);
    // The heartbeat command reads `loopx … heartbeat-prompt … --goal-id`; nothing but one command line sits between.
    if (!/heartbeat-prompt[^\n`]*$/.test(before)) continue;
    if (TEMP_STATE_FLAG.test(before)) continue;
    clues.push({ goalId: match[1], kind: BOOTSTRAP.test(before) ? 'bootstrap' : 'activation' });
  }
  return clues;
}

function contentBlockTexts(content: unknown, textTypes: ReadonlySet<string>): string[] {
  if (typeof content === 'string') return [content];
  if (!Array.isArray(content)) return [];
  const out: string[] = [];
  for (const item of content) {
    if (!item || typeof item !== 'object') continue;
    const block = item as Record<string, unknown>;
    if (typeof block.type === 'string' && textTypes.has(block.type) && typeof block.text === 'string') {
      out.push(block.text);
    }
  }
  return out;
}

const USER_BLOCK_TYPES = new Set(['text', 'input_text']);

/**
 * Extracts only genuine user/heartbeat wake-up prompt text from a native session JSONL record.
 * Tool outputs (`GENERIC`, `function_call_output`, `custom_tool_call_output`, `tool_result`,
 * background task results), assistant responses, thinking traces, and file/search tool calls are
 * excluded so reading, grepping, or testing `heartbeat-prompt --goal-id` never turns a plain chat
 * or Steward manager session into a LoopX Goal loop.
 */
function extractRecordPromptTexts(record: Record<string, unknown>): { texts: string[]; isManager: boolean } {
  const type = typeof record.type === 'string' ? record.type : '';
  const source = typeof record.source === 'string' ? record.source : '';
  const check = (texts: string[]) => ({
    texts,
    isManager: texts.some((t) => MANAGER_SESSION_PROMPT.test(t)),
  });

  // Antigravity (`agy`) transcript.jsonl / transcript_full.jsonl
  if (type === 'USER_INPUT' || source === 'USER_EXPLICIT' || source === 'USER') {
    return typeof record.content === 'string' ? check([record.content]) : { texts: [], isManager: false };
  }
  if (type === 'SYSTEM_MESSAGE') {
    const content = typeof record.content === 'string' ? record.content : '';
    if (
      content &&
      BOOTSTRAP.test(content) &&
      !AGY_BACKGROUND_TASK_OUTPUT.test(content) &&
      !AGY_PEER_SENDER.test(content)
    ) {
      return check([content]);
    }
    return { texts: [], isManager: false };
  }

  // Codex / Traex rollout JSONL
  if (type === 'response_item') {
    const payload = record.payload && typeof record.payload === 'object' ? (record.payload as Record<string, unknown>) : null;
    if (payload?.type === 'message' && payload.role === 'user') {
      return check(contentBlockTexts(payload.content, USER_BLOCK_TYPES));
    }
    return { texts: [], isManager: false };
  }
  if (type === 'event_msg') {
    const payload = record.payload && typeof record.payload === 'object' ? (record.payload as Record<string, unknown>) : null;
    if (payload?.type === 'user_message' && typeof payload.message === 'string') {
      return check([payload.message]);
    }
    return { texts: [], isManager: false };
  }

  // Claude Code session JSONL (`type: "user"` also wraps `tool_result` blocks, which must be excluded)
  if (type === 'user') {
    if (record.isMeta) return { texts: [], isManager: false };
    const message = record.message && typeof record.message === 'object' ? (record.message as Record<string, unknown>) : null;
    return check(contentBlockTexts(message?.content, USER_BLOCK_TYPES));
  }

  // Pi session JSONL
  if (type === 'message') {
    const message = record.message && typeof record.message === 'object' ? (record.message as Record<string, unknown>) : null;
    if (message?.role === 'user') {
      return check(contentBlockTexts(message.content, USER_BLOCK_TYPES));
    }
    return { texts: [], isManager: false };
  }

  // Minimal `{ text: "..." }` records (e.g. direct fixtures) with no competing record role/type
  if (!type && !source && typeof record.role !== 'string' && typeof record.text === 'string') {
    return check([record.text]);
  }

  return { texts: [], isManager: false };
}

/**
 * The Goals a session's text names, in the order they appear. Only the two shapes a LoopX heartbeat
 * leaves behind in user/wake-up prompts count: the activation command (`loopx … heartbeat-prompt … --goal-id <id>`),
 * whether it stands alone or sits in the loader text (`LoopX managed heartbeat bootstrap`) a heartbeat saves.
 * Tool outputs, assistant/tool-call payloads, other `loopx --goal-id` commands, and global LoopX
 * manager conversations do not make a session a Goal session.
 */
export function goalClues(text: string): GoalClue[] {
  const clues: GoalClue[] = [];
  const plainLines: string[] = [];
  const flushPlain = (): boolean => {
    if (!plainLines.length) return false;
    const joined = plainLines.join('\n');
    plainLines.length = 0;
    if (MANAGER_SESSION_PROMPT.test(joined)) return true;
    if (joined.includes('heartbeat-prompt')) clues.push(...promptClues(joined));
    return false;
  };

  for (const line of text.split('\n')) {
    const trimmed = line.trim();
    if (trimmed.startsWith('{') && trimmed.endsWith('}')) {
      const relevant =
        trimmed.includes('heartbeat-prompt') ||
        trimmed.includes('global LoopX manager') ||
        trimmed.includes('LoopX Chat.');
      if (!relevant) {
        if (flushPlain()) return [];
        continue;
      }
      let parsed: unknown;
      try {
        parsed = JSON.parse(trimmed);
      } catch {
        plainLines.push(line);
        continue;
      }
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
        if (flushPlain()) return [];
        const { texts, isManager } = extractRecordPromptTexts(parsed as Record<string, unknown>);
        if (isManager) return [];
        for (const entry of texts) {
          if (entry.includes('heartbeat-prompt')) clues.push(...promptClues(entry));
        }
        continue;
      }
    }
    plainLines.push(line);
  }
  if (flushPlain()) return [];
  return clues;
}

/** The Goal a session is on: the last one it activated. `all` lists every distinct Goal, oldest first. */
export function lastGoal(clues: GoalClue[]): { goalId: string; kind: GoalClue['kind']; all: string[] } | null {
  const last = clues.at(-1);
  if (!last) return null;
  const all = [...new Set(clues.map((c) => c.goalId))];
  return { ...last, all };
}

const HEAD_BYTES = 256 * 1024;
const TAIL_BYTES = 4 * 1024 * 1024;

/**
 * What of a session file is worth reading: the start (where the loader is first sent) and the end
 * (where the latest wake-up is), so one enormous transcript costs a bounded read. The first line
 * is returned apart, for the agent to say where the session came from; `complete` records whether
 * the whole file fit without a middle gap.
 */
export async function readSessionEnds(
  path: string,
): Promise<{ firstLine: string; text: string; mtimeMs: number; complete: boolean } | null> {
  let file;
  try {
    file = await open(path, 'r');
  } catch {
    return null;
  }
  try {
    const { size, mtimeMs } = await stat(path);
    if (size <= HEAD_BYTES + TAIL_BYTES) {
      const whole = Buffer.alloc(size);
      await file.read(whole, 0, whole.length, 0);
      const text = whole.toString('utf8');
      const newline = text.indexOf('\n');
      return { firstLine: newline < 0 ? text : text.slice(0, newline), text, mtimeMs, complete: true };
    }
    const head = Buffer.alloc(HEAD_BYTES);
    const tail = Buffer.alloc(TAIL_BYTES);
    await file.read(head, 0, head.length, 0);
    await file.read(tail, 0, tail.length, size - TAIL_BYTES);
    const headRaw = head.toString('utf8');
    const tailRaw = tail.toString('utf8');
    const newline = headRaw.indexOf('\n');
    const firstLine = newline < 0 ? headRaw : headRaw.slice(0, newline);
    // Keep only whole lines across the cut so a torn JSONL tool-output record never masquerades as plain text.
    const headEnd = headRaw.lastIndexOf('\n');
    const tailStart = tailRaw.indexOf('\n');
    const headWhole = headEnd < 0 ? headRaw : headRaw.slice(0, headEnd);
    const tailWhole = tailStart < 0 ? '' : tailRaw.slice(tailStart + 1);
    const text = tailWhole ? `${headWhole}\n${tailWhole}` : headWhole;
    return { firstLine, text, mtimeMs, complete: false };
  } finally {
    await file.close();
  }
}
