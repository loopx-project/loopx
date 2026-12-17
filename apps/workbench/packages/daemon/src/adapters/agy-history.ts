import { createReadStream } from 'node:fs';
import { access, cp, lstat, mkdir, readFile, realpath, rm } from 'node:fs/promises';
import { homedir } from 'node:os';
import { isAbsolute, join, resolve, sep } from 'node:path';
import { createInterface } from 'node:readline';
import { DatabaseSync } from 'node:sqlite';
import { fileURLToPath } from 'node:url';
import type { ImageInput } from '../attachments.js';
import type { EmittedEvent } from '../events.js';
import { configDirectory } from './session-location.js';
import type { AgentSessionSummary, HistoryTurn } from './types.js';
import { sanitizeSessionTitle } from '../session-title.js';

export const AGY_SESSION_ID = /^[a-z0-9_-]{1,128}$/i;
const MAX_ANNOTATION_BYTES = 256 * 1024;
const MAX_IMAGE_BYTES = 20 * 1024 * 1024;
const MAX_SUMMARY_ROWS = 2000;

export type CopySnapshotFn = (from: string, to: string) => Promise<void>;

/**
 * Resolves Antigravity store directories for an instance. Explicit `LOOPX_WORKBENCH_AGY_HOME` isolates the
 * instance to that single directory; the default host profile scans `~/.gemini/antigravity-cli`
 * first and `~/.gemini/antigravity` (Antigravity App) second, matching `agy` `/resume` -> `Other`.
 */
export function agyStoreDirs(env: Record<string, string>, cwd: string): string[] {
  const cliDir = configDirectory(env, ['LOOPX_WORKBENCH_AGY_HOME', 'LOOCHAT_AGY_HOME'], ['.gemini', 'antigravity-cli'], cwd);
  if (env.LOOPX_WORKBENCH_AGY_HOME ?? env.LOOCHAT_AGY_HOME ?? process.env.LOOPX_WORKBENCH_AGY_HOME ?? process.env.LOOCHAT_AGY_HOME) return [cliDir];
  const home = resolve(env.HOME ?? process.env.HOME ?? homedir());
  const appDir = join(home, '.gemini', 'antigravity');
  return appDir === cliDir ? [cliDir] : [cliDir, appDir];
}

/** True when `storeDir` is the Antigravity desktop App store (`~/.gemini/antigravity`) rather than the CLI store. */
export function isAgyAppStoreDir(storeDir: string, env: Record<string, string>, cwd = process.cwd()): boolean {
  const cliDir = configDirectory(env, ['LOOPX_WORKBENCH_AGY_HOME', 'LOOCHAT_AGY_HOME'], ['.gemini', 'antigravity-cli'], cwd);
  const home = resolve(env.HOME ?? process.env.HOME ?? homedir());
  const appDir = join(home, '.gemini', 'antigravity');
  return resolve(storeDir) === resolve(appDir) && resolve(appDir) !== resolve(cliDir);
}

/** Non-blocking check for a local Antigravity desktop App conversation store on this host. */
export async function hasAgyAppStore(env: Record<string, string>): Promise<boolean> {
  if (env.LOOPX_WORKBENCH_AGY_HOME ?? env.LOOCHAT_AGY_HOME ?? process.env.LOOPX_WORKBENCH_AGY_HOME ?? process.env.LOOCHAT_AGY_HOME) {
    return false;
  }
  const home = resolve(env.HOME ?? process.env.HOME ?? homedir());
  try {
    await access(join(home, '.gemini', 'antigravity', 'conversation_summaries.db'));
    return true;
  } catch {
    return false;
  }
}

function unescapeProtoString(escaped: string): string {
  const bytes: number[] = [];
  let out = '';
  const flushBytes = () => {
    if (!bytes.length) return;
    out += Buffer.from(bytes).toString('utf8');
    bytes.length = 0;
  };
  for (let i = 0; i < escaped.length; i++) {
    const ch = escaped[i]!;
    if (ch !== '\\' || i + 1 >= escaped.length) {
      flushBytes();
      out += ch;
      continue;
    }
    const next = escaped[++i]!;
    if (next >= '0' && next <= '7') {
      let oct = next;
      for (let k = 0; k < 2 && i + 1 < escaped.length && escaped[i + 1]! >= '0' && escaped[i + 1]! <= '7'; k++) {
        oct += escaped[++i]!;
      }
      bytes.push(Number.parseInt(oct, 8) & 0xff);
      continue;
    }
    if (next === 'x' && i + 2 < escaped.length && /^[0-9a-fA-F]{2}$/.test(escaped.slice(i + 1, i + 3))) {
      bytes.push(Number.parseInt(escaped.slice(i + 1, i + 3), 16));
      i += 2;
      continue;
    }
    flushBytes();
    switch (next) {
      case 'n': out += '\n'; break;
      case 'r': out += '\r'; break;
      case 't': out += '\t'; break;
      case '"': out += '"'; break;
      case "'": out += "'"; break;
      case '\\': out += '\\'; break;
      default: out += next; break;
    }
  }
  flushBytes();
  return out;
}

export async function readAgyAnnotation(storeDir: string, id: string): Promise<{ title: string | null; archived: boolean }> {
  const path = join(storeDir, 'annotations', `${id}.pbtxt`);
  try {
    const st = await lstat(path);
    if (!st.isFile() || st.size > MAX_ANNOTATION_BYTES) return { title: null, archived: false };
    const raw = await readFile(path, 'utf8');
    const archived = /(?:^|[\s}])archived\s*:\s*true(?=$|[\s{])/m.test(raw);
    const titleMatch = /(?:^|[\s}])title\s*:\s*"((?:\\.|[^"\\])*)"/m.exec(raw);
    const title = titleMatch ? unescapeProtoString(titleMatch[1]!).trim() : '';
    return { title: title || null, archived };
  } catch {
    return { title: null, archived: false };
  }
}

export function parseAgyWorkspaceCwd(rawUris: unknown): string | null {
  if (typeof rawUris !== 'string' || !rawUris.trim()) return null;
  let parsed: unknown;
  try {
    parsed = JSON.parse(rawUris);
  } catch {
    return null;
  }
  if (!Array.isArray(parsed)) return null;
  for (const entry of parsed) {
    if (typeof entry !== 'string' || !entry.trim()) continue;
    const value = entry.trim();
    if (value.startsWith('file://')) {
      try {
        const dir = fileURLToPath(value);
        if (dir) return dir;
      } catch {
        continue;
      }
    } else if (isAbsolute(value)) {
      return resolve(value);
    }
  }
  return null;
}

export function parseAgyTimestamp(raw: unknown): string | null {
  if (typeof raw !== 'string' || !raw.trim()) return null;
  let normalized = raw.trim().replace(/^(\d{4}-\d{2}-\d{2})\s+/, '$1T');
  if (/^\d{4}-\d{2}-\d{2}T/.test(normalized) && !/(?:Z|[+-]\d{2}:?\d{2})$/i.test(normalized)) {
    normalized += 'Z';
  }
  const ms = Date.parse(normalized);
  return Number.isFinite(ms) ? new Date(ms).toISOString() : null;
}

interface SummaryRow {
  conversation_id?: unknown;
  title?: unknown;
  preview?: unknown;
  last_modified_time?: unknown;
  workspace_uris?: unknown;
}

async function querySummaryRows(storeDir: string, sessionId?: string): Promise<SummaryRow[]> {
  const dbPath = join(storeDir, 'conversation_summaries.db');
  try {
    const st = await lstat(dbPath);
    if (!st.isFile()) return [];
  } catch {
    return [];
  }
  let db: DatabaseSync | null = null;
  try {
    db = new DatabaseSync(dbPath, { readOnly: true });
    const table = db.prepare("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'conversation_summaries'").get();
    if (!table) return [];
    if (sessionId !== undefined) {
      const row = db.prepare(`
        SELECT conversation_id, title, preview, last_modified_time, workspace_uris
        FROM conversation_summaries
        WHERE conversation_id = ? AND parent_conversation_id = '' AND nesting_depth = 0 AND step_count > 0 AND killed = 0
        LIMIT 1
      `).get(sessionId) as SummaryRow | undefined;
      return row ? [row] : [];
    }
    return db.prepare(`
      SELECT conversation_id, title, preview, last_modified_time, workspace_uris
      FROM conversation_summaries
      WHERE parent_conversation_id = '' AND nesting_depth = 0 AND step_count > 0 AND killed = 0
      ORDER BY last_modified_time DESC
      LIMIT ?
    `).all(MAX_SUMMARY_ROWS) as SummaryRow[];
  } catch {
    return [];
  } finally {
    try { db?.close(); } catch { /* ignore close errors */ }
  }
}

function resolveAgyTitle(annTitle: string | null, row: SummaryRow): string {
  const candidates = [
    annTitle,
    typeof row.title === 'string' ? row.title : null,
    typeof row.preview === 'string' ? row.preview : null,
  ];
  for (const raw of candidates) {
    if (!raw || !raw.trim()) continue;
    const clean = sanitizeSessionTitle(raw);
    if (clean) return clean;
  }
  return '';
}

export async function listAgySessions(storeDirs: readonly string[]): Promise<AgentSessionSummary[]> {
  const seen = new Set<string>();
  const out: AgentSessionSummary[] = [];
  for (const storeDir of storeDirs) {
    const rows = await querySummaryRows(storeDir);
    let processed = 0;
    for (const row of rows) {
      if (++processed % 25 === 0) await new Promise<void>((r) => setImmediate(r));
      const id = typeof row.conversation_id === 'string' ? row.conversation_id.trim() : '';
      if (!id || id === '.' || id === '..' || !AGY_SESSION_ID.test(id) || seen.has(id)) continue;
      const cwd = parseAgyWorkspaceCwd(row.workspace_uris);
      if (!cwd) continue;
      const ann = await readAgyAnnotation(storeDir, id);
      seen.add(id);
      if (ann.archived) continue;
      out.push({
        id,
        cwd,
        title: resolveAgyTitle(ann.title, row),
        updatedAt: parseAgyTimestamp(row.last_modified_time),
      });
    }
  }
  return out.sort((a, b) => (b.updatedAt ?? '').localeCompare(a.updatedAt ?? ''));
}

export async function getAgySession(storeDirs: readonly string[], sessionId: string): Promise<AgentSessionSummary | null> {
  if (!sessionId || sessionId === '.' || sessionId === '..' || !AGY_SESSION_ID.test(sessionId)) return null;
  for (const storeDir of storeDirs) {
    const rows = await querySummaryRows(storeDir, sessionId);
    for (const row of rows) {
      const cwd = parseAgyWorkspaceCwd(row.workspace_uris);
      if (!cwd) continue;
      const ann = await readAgyAnnotation(storeDir, sessionId);
      return {
        id: sessionId,
        cwd,
        title: resolveAgyTitle(ann.title, row),
        updatedAt: parseAgyTimestamp(row.last_modified_time),
      };
    }
  }
  return null;
}

async function safeBrainDir(storeDir: string, sessionId: string): Promise<string | null> {
  if (!sessionId || sessionId === '.' || sessionId === '..' || !AGY_SESSION_ID.test(sessionId)) return null;
  const brainParent = join(storeDir, 'brain');
  const candidate = join(brainParent, sessionId);
  try {
    const [parentReal, st] = await Promise.all([realpath(brainParent), lstat(candidate)]);
    if (!st.isDirectory()) return null;
    const candidateReal = await realpath(candidate);
    if (!candidateReal.startsWith(parentReal + sep)) return null;
    return candidateReal;
  } catch {
    return null;
  }
}

export async function findAgyTranscript(
  storeDirs: readonly string[],
  sessionId: string,
  preferFull: boolean,
): Promise<{ storeDir: string; brainDir: string; transcriptPath: string } | null> {
  const names = preferFull ? ['transcript_full.jsonl', 'transcript.jsonl'] : ['transcript.jsonl', 'transcript_full.jsonl'];
  for (const storeDir of storeDirs) {
    const brainDir = await safeBrainDir(storeDir, sessionId);
    if (!brainDir) continue;
    for (const name of names) {
      const candidate = join(brainDir, '.system_generated', 'logs', name);
      try {
        const st = await lstat(candidate);
        if (!st.isFile()) continue;
        const real = await realpath(candidate);
        if (!real.startsWith(brainDir + sep)) continue;
        return { storeDir, brainDir, transcriptPath: real };
      } catch {
        continue;
      }
    }
  }
  return null;
}

export function extractAgyUserText(raw: string): string {
  const wrapped = /<USER_REQUEST>\r?\n?([\s\S]*?)\r?\n?<\/USER_REQUEST>/.exec(raw);
  if (wrapped) return wrapped[1]!;
  return raw
    .replace(/\r?\n?<ADDITIONAL_METADATA>[\s\S]*$/, '')
    .replace(/\r?\n?<USER_SETTINGS_CHANGE>[\s\S]*$/, '');
}

export function stripAgyToolTimestamps(raw: string): string {
  let text = raw;
  for (let i = 0; i < 4; i++) {
    const next = text.replace(/^(?:Created At|Completed At):\s*[^\r\n]*\r?\n/, '');
    if (next === text) break;
    text = next;
  }
  return text;
}

export function unquoteJsonScalar(value: unknown): string {
  if (typeof value !== 'string') return '';
  const trimmed = value.trim();
  if (trimmed.length >= 2 && trimmed.startsWith('"') && trimmed.endsWith('"')) {
    try {
      const parsed = JSON.parse(trimmed);
      if (typeof parsed === 'string') return parsed;
    } catch { /* keep literal */ }
  }
  return value;
}

export function agyToolKind(name: string): string {
  switch (name) {
    case 'run_command':
    case 'manage_task':
      return 'execute';
    case 'read_file':
    case 'list_dir':
      return 'read';
    case 'edit_file':
    case 'write_file':
      return 'edit';
    case 'grep_search':
    case 'find_by_name':
    case 'search_web':
    case 'search_marketplace':
      return 'search';
    default:
      return 'other';
  }
}

export function agyToolTitle(name: string, args: Record<string, unknown>): string {
  for (const key of ['CommandLine', 'Path', 'Query', 'Pattern', 'query', 'Role', 'toolSummary']) {
    const val = unquoteJsonScalar(args[key]);
    if (val.trim()) return val.trim();
  }
  return name;
}

async function loadAgyMediaImages(media: unknown, brainDir: string): Promise<ImageInput[]> {
  if (!Array.isArray(media) || !media.length) return [];
  const out: ImageInput[] = [];
  for (const item of media) {
    if (!item || typeof item !== 'object') continue;
    const entry = item as { mime_type?: unknown; mimeType?: unknown; data?: unknown; uri?: unknown };
    const mimeType = typeof entry.mimeType === 'string' && entry.mimeType.startsWith('image/')
      ? entry.mimeType
      : typeof entry.mime_type === 'string' && entry.mime_type.startsWith('image/')
        ? entry.mime_type
        : 'image/png';
    if (typeof entry.data === 'string' && entry.data) {
      out.push({ data: entry.data, mimeType });
      continue;
    }
    if (typeof entry.uri !== 'string' || !entry.uri.trim()) continue;
    let filePath = entry.uri.trim();
    if (filePath.startsWith('file://')) {
      try { filePath = fileURLToPath(filePath); } catch { continue; }
    }
    if (!isAbsolute(filePath)) continue;
    try {
      const st = await lstat(filePath);
      if (!st.isFile() || st.size <= 0 || st.size > MAX_IMAGE_BYTES) continue;
      const real = await realpath(filePath);
      if (!real.startsWith(brainDir + sep)) continue;
      const bytes = await readFile(real);
      out.push({ data: bytes.toString('base64'), mimeType });
    } catch {
      continue;
    }
  }
  return out;
}

interface PendingToolCall {
  silent: boolean;
  id?: string;
  title?: string;
  kind?: string;
}

export function extractAgySubagentSystemPrompt(raw: string): string {
  if (!raw || !raw.trim()) return '';
  const blocks = [...raw.matchAll(/<SYSTEM_MESSAGE>\r?\n?([\s\S]*?)\r?\n?<\/SYSTEM_MESSAGE>/g)].map((m) => m[1]!.trim());
  const candidates = blocks.length ? blocks : [raw.trim()];
  const out: string[] = [];
  for (const block of candidates) {
    if (!block || /^\[board\]\s+the latest message is\b/i.test(block)) continue;
    const messages = [...block.matchAll(/\[Message\]\s+timestamp=[^\s]+\s+sender=([^\s]+)\s+priority=[^\s]+\s+content=([\s\S]*?)(?=\s*\[Message\]\s+timestamp=|$)/g)];
    if (messages.length) {
      for (const match of messages) {
        const sender = match[1]!.trim();
        const body = match[2]!.trim();
        if (!body) continue;
        if (sender === 'system' && /^\[(?:swarm|board)\]/i.test(body)) continue;
        out.push(body);
      }
    } else {
      out.push(block);
    }
  }
  return out.join('\n\n').trim();
}

/**
 * Streams an Antigravity `transcript_full.jsonl` (or `transcript.jsonl`) into Workbench `HistoryTurn[]`
 * without starting a subprocess or mutating native state.
 */
export async function readAgyHistory(
  transcriptPath: string,
  brainDir: string,
  options?: { includeSystemTurns?: boolean },
): Promise<HistoryTurn[]> {
  const turns: HistoryTurn[] = [];
  let current: HistoryTurn | null = null;
  let pendingTools: PendingToolCall[] = [];
  let pendingSystemPrompts: string[] = [];
  const stream = createReadStream(transcriptPath, { encoding: 'utf8' });
  const rl = createInterface({ input: stream, crlfDelay: Infinity });
  try {
    for await (const line of rl) {
      if (!line.trim()) continue;
      let record: any;
      try {
        record = JSON.parse(line);
      } catch {
        continue;
      }
      if (!record || typeof record !== 'object') continue;
      const type = typeof record.type === 'string' ? record.type : '';
      const source = typeof record.source === 'string' ? record.source : '';

      if (type === 'USER_INPUT' || source === 'USER_EXPLICIT' || source === 'USER') {
        pendingTools = [];
        pendingSystemPrompts = [];
        const text = extractAgyUserText(typeof record.content === 'string' ? record.content : '');
        const images = await loadAgyMediaImages(record.media, brainDir);
        current = { text, images, events: [] };
        turns.push(current);
        continue;
      }

      if (options?.includeSystemTurns && type === 'SYSTEM_MESSAGE') {
        const sysText = extractAgySubagentSystemPrompt(typeof record.content === 'string' ? record.content : '');
        if (sysText) pendingSystemPrompts.push(sysText);
        continue;
      }

      if (options?.includeSystemTurns && type === 'PLANNER_RESPONSE') {
        if (!current || (pendingSystemPrompts.length > 0 && current.events.length > 0)) {
          pendingTools = [];
          current = { text: pendingSystemPrompts.join('\n\n'), images: [], events: [] };
          pendingSystemPrompts = [];
          turns.push(current);
        } else if (pendingSystemPrompts.length > 0 && !current.text) {
          current.text = pendingSystemPrompts.join('\n\n');
          pendingSystemPrompts = [];
        }
      }

      if (!current) continue;

      if (type === 'PLANNER_RESPONSE') {
        pendingTools = [];
        if (typeof record.thinking === 'string' && record.thinking.trim()) {
          current.events.push({ type: 'reasoning.delta', data: { text: record.thinking } });
        }
        if (typeof record.content === 'string' && record.content) {
          current.events.push({ type: 'message.delta', data: { text: record.content } });
        }
        if (Array.isArray(record.tool_calls)) {
          const stepIndex = Number.isInteger(record.step_index) ? record.step_index : 0;
          record.tool_calls.forEach((call: any, callIndex: number) => {
            const name = typeof call?.name === 'string' && call.name ? call.name : 'tool';
            const args = call?.args && typeof call.args === 'object' && !Array.isArray(call.args)
              ? (call.args as Record<string, unknown>)
              : {};
            if (name === 'update_focus') {
              pendingTools.push({ silent: true });
              return;
            }
            if (name === 'update_steps') {
              if (Array.isArray(args.steps)) {
                current!.events.push({
                  type: 'plan.updated',
                  data: {
                    entries: args.steps.map((s: any) => ({
                      content: unquoteJsonScalar(s?.title) || String(s?.title ?? ''),
                      status: unquoteJsonScalar(s?.status) || String(s?.status ?? 'pending'),
                    })),
                  },
                });
              }
              pendingTools.push({ silent: true });
              return;
            }
            const id = `agy-step-${stepIndex}-${callIndex}`;
            const kind = agyToolKind(name);
            const title = agyToolTitle(name, args);
            const event: EmittedEvent = {
              type: 'tool.start',
              data: { id, title, kind, status: 'in_progress', tool: name, input: args, content: [] },
            };
            current!.events.push(event);
            pendingTools.push({ silent: false, id, title, kind });
          });
        }
        continue;
      }

      if (type === 'GENERIC' && source === 'MODEL') {
        const pending = pendingTools.shift();
        if (!pending || pending.silent || !pending.id) continue;
        const cleaned = typeof record.content === 'string' ? stripAgyToolTimestamps(record.content) : '';
        const errMsg = typeof record.error === 'string'
          ? record.error
          : typeof record.error?.message === 'string'
            ? record.error.message
            : '';
        const output = cleaned || errMsg;
        const rawStatus = typeof record.status === 'string' ? record.status.toUpperCase() : '';
        const status = errMsg || rawStatus === 'ERROR' || rawStatus === 'FAILED'
          ? 'failed'
          : rawStatus === 'CANCELLED' || rawStatus === 'CANCELED'
            ? 'cancelled'
            : 'completed';
        current.events.push({
          type: 'tool.end',
          data: {
            id: pending.id,
            title: pending.title,
            kind: pending.kind,
            status,
            ...(output ? { output } : {}),
          },
        });
        continue;
      }

      if (type === 'CHECKPOINT') {
        const stepIndex = Number.isInteger(record.step_index) ? record.step_index : 0;
        current.events.push({
          type: 'context.compaction',
          data: { id: `agy-checkpoint-${stepIndex}`, status: 'completed', automatic: true },
        });
      }
    }
  } finally {
    rl.close();
    stream.destroy();
  }
  return turns;
}

export async function findAgyConversationDbStore(storeDirs: readonly string[], sessionId: string): Promise<string | null> {
  if (!sessionId || sessionId === '.' || sessionId === '..' || !AGY_SESSION_ID.test(sessionId)) return null;
  for (const storeDir of storeDirs) {
    const dbPath = join(storeDir, 'conversations', `${sessionId}.db`);
    if (await access(dbPath).then(() => true, () => false)) return storeDir;
  }
  return null;
}

/**
 * Stages an Antigravity App conversation (`~/.gemini/antigravity`) into the CLI store
 * (`~/.gemini/antigravity-cli`) under the same conversation id using `VACUUM INTO` so `agy acp`
 * `session/resume` can open it without mutating or locking the App's live WAL database.
 */
export async function stageAgySessionToCli(
  sourceDir: string,
  targetDir: string,
  sessionId: string,
  copySnapshot: CopySnapshotFn,
): Promise<void> {
  if (sourceDir === targetDir) return;
  if (!AGY_SESSION_ID.test(sessionId)) throw new Error('invalid Antigravity conversation id');
  const targetDb = join(targetDir, 'conversations', `${sessionId}.db`);
  if (await access(targetDb).then(() => true, () => false)) return;
  const sourceDb = join(sourceDir, 'conversations', `${sessionId}.db`);
  if (!(await access(sourceDb).then(() => true, () => false))) return;
  const targetBrain = join(targetDir, 'brain', sessionId);
  const targetAnn = join(targetDir, 'annotations', `${sessionId}.pbtxt`);
  for (const dir of ['conversations', 'brain', 'annotations']) await mkdir(join(targetDir, dir), { recursive: true });
  try {
    const src = new DatabaseSync(sourceDb, { readOnly: true });
    try {
      src.exec(`VACUUM INTO '${targetDb.replace(/'/g, "''")}'`);
    } finally {
      src.close();
    }
    const sourceBrain = join(sourceDir, 'brain', sessionId);
    if (await access(sourceBrain).then(() => true, () => false)) {
      await copySnapshot(sourceBrain, targetBrain);
    }
    await cp(join(sourceDir, 'annotations', `${sessionId}.pbtxt`), targetAnn, { errorOnExist: true, force: false }).catch((err) => {
      if (err?.code !== 'ENOENT') throw err;
    });
  } catch (err) {
    await Promise.all([
      ...['', '-wal', '-shm'].map((s) => rm(targetDb + s, { force: true }).catch(() => undefined)),
      rm(targetBrain, { recursive: true, force: true }).catch(() => undefined),
      rm(targetAnn, { force: true }).catch(() => undefined),
    ]);
    throw err;
  }
}
